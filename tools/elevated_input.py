"""常驻提权输入代理（独立脚本，不属于 wwguide 包）。

为什么需要它：
    TRAE 进程是普通权限，游戏进程（Client-Win64-Shipping）完整性级别更高，
    普通进程发按键会被 Windows 拒绝（PERMISSION_DENIED）。本脚本用
    Start-Process ... -Verb RunAs 提权常驻，循环读取命令文件（JSON 行），
    按命令执行按键 / 点击 / 滚轮 / 抓屏，并把结果写回状态文件。

wwguide 应用本身仍然"不向游戏发送任何输入"，本脚本只是把"等价于手动操作"的
模拟输入通道单独放在 tools/ 下，供验证轴时使用。

启动（会弹一次 UAC）：
    powershell -NoProfile -Command "Start-Process python -ArgumentList 'tools\\elevated_input.py' -Verb RunAs"

命令文件：<runtime>/commands.jsonl   每行一个 JSON：
    {"id": 1, "op": "ping"}
    {"id": 2, "op": "focus"}
    {"id": 3, "op": "window"}
    {"id": 4, "op": "key", "key": "e", "hold": 0.05}
    {"id": 5, "op": "keydown", "key": "w"}   {"id": 6, "op": "keyup", "key": "w"}
    {"id": 7, "op": "click", "x": 960, "y": 540, "button": "left", "hold": 0.08}
    {"id": 8, "op": "move", "x": 960, "y": 540}
    {"id": 9, "op": "scroll", "clicks": 1, "interval": 0.25}
    {"id": 10, "op": "shot", "path": "...png", "window": true}
    {"id": 11, "op": "sleep", "seconds": 0.5}
    {"id": 12, "op": "seq", "steps": [ {...}, {...} ]}
    {"id": 13, "op": "quit"}

结果：<runtime>/results.jsonl 每行一个结果；<runtime>/status.json 是心跳状态。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
import traceback
from ctypes import wintypes
from pathlib import Path

DEFAULT_RUNTIME = Path(__file__).resolve().parent / ".runtime"
GAME_TITLE = "鸣潮"

# ---------------------------------------------------------------- Win32 基础

user32 = ctypes.WinDLL("user32", use_last_error=True)

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

SW_RESTORE = 9
SW_SHOW = 5

VK_NAMES = {
    "space": 0x20, "shift": 0xA0, "lshift": 0xA0, "rshift": 0xA1,
    "ctrl": 0x11, "lctrl": 0xA2, "alt": 0x12, "lalt": 0xA4,
    "esc": 0x1B, "tab": 0x09, "enter": 0x0D, "backspace": 0x08,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "numlock": 0x90,
}
EXTENDED_NAMES = {"up", "down", "left", "right", "insert", "delete",
                  "home", "end", "pageup", "pagedown", "numlock"}

MOUSE_BUTTONS = {
    "lmb": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "rmb": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "mmb": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def virtual_screen() -> tuple[int, int, int, int]:
    return (user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
            user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))


def find_window(title_part: str = GAME_TITLE) -> int:
    """找标题包含 title_part 的可见顶层窗口，返回 hwnd（找不到返回 0）。"""
    found: list[int] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                   wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if title_part in buffer.value:
            found.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    if not found:
        return 0
    # 取面积最大的那个（游戏主窗口，不是小工具窗）
    best, best_area = 0, -1
    for hwnd in found:
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        area = (rect.right - rect.left) * (rect.bottom - rect.top)
        if area > best_area:
            best, best_area = hwnd, area
    return best


def window_info(hwnd: int) -> dict:
    if not hwnd:
        return {"hwnd": 0}
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return {
        "hwnd": int(hwnd),
        "title": buffer.value,
        "rect": [int(rect.left), int(rect.top),
                 int(rect.right - rect.left), int(rect.bottom - rect.top)],
        "foreground": int(user32.GetForegroundWindow()) == int(hwnd),
    }


def focus_window(hwnd: int) -> bool:
    """把游戏窗口提到前台。"""
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.BringWindowToTop(hwnd)
    if user32.SetForegroundWindow(hwnd):
        time.sleep(0.05)
        if int(user32.GetForegroundWindow()) == int(hwnd):
            return True
    # 备用手法：AttachThreadInput 借前台线程的输入队列
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)
    current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(current_thread, target_thread, True)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(current_thread, target_thread, False)
    time.sleep(0.05)
    return int(user32.GetForegroundWindow()) == int(hwnd)


def _key_vk(name: str) -> tuple[int, bool]:
    key = name.strip().lower()
    if key in VK_NAMES:
        return VK_NAMES[key], key in EXTENDED_NAMES
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        return ord(key.upper()), False
    if key.startswith("f") and key[1:].isdigit():
        index = int(key[1:])
        if 1 <= index <= 24:
            return 0x6F + index, False
    raise ValueError(f"未知按键 {name!r}")


def _send_key(name: str, down: bool) -> None:
    if name.strip().lower() in MOUSE_BUTTONS:
        flags = MOUSE_BUTTONS[name.strip().lower()]
        user32.mouse_event(flags[0] if down else flags[1], 0, 0, 0, 0)
        return
    vk, extended = _key_vk(name)
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if not down:
        flags |= KEYEVENTF_KEYUP
    user32.keybd_event(vk, 0, flags, 0)


def move_abs(x: int, y: int) -> None:
    left, top, width, height = virtual_screen()
    if width <= 1 or height <= 1:
        raise RuntimeError("取不到虚拟屏幕尺寸")
    nx = int((x - left) * 65535 / (width - 1))
    ny = int((y - top) * 65535 / (height - 1))
    user32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
                       | MOUSEEVENTF_VIRTUALDESK,
                       max(0, min(65535, nx)), max(0, min(65535, ny)), 0, 0)


def grab_screen(region: tuple[int, int, int, int] | None = None):
    """抓屏，返回 BGR ndarray。"""
    import numpy as np

    try:
        import mss

        with mss.mss() as sct:
            if region is None:
                mon = sct.monitors[1]
            else:
                left, top, width, height = region
                mon = {"left": int(left), "top": int(top),
                       "width": int(width), "height": int(height)}
            shot = sct.grab(mon)
            bgra = np.asarray(shot, dtype=np.uint8)
            return np.ascontiguousarray(bgra[..., :3])
    except ImportError:
        from PIL import ImageGrab

        image = ImageGrab.grab(bbox=region)
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        return np.ascontiguousarray(rgb[..., ::-1])


def save_image(path: str, image) -> bool:
    """写图：走 imencode + write_bytes，绕开 OpenCV 不认中文路径的问题。"""
    import cv2

    target = Path(path)
    ok, buffer = cv2.imencode(target.suffix or ".png", image)
    if not ok:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(buffer.tobytes())
    return True


# ---------------------------------------------------------------- 命令执行

class Agent:
    def __init__(self, runtime: Path, title: str):
        self.runtime = runtime
        self.title = title
        self.runtime.mkdir(parents=True, exist_ok=True)
        self.cmd_path = self.runtime / "commands.jsonl"
        self.res_path = self.runtime / "results.jsonl"
        self.status_path = self.runtime / "status.json"
        self.cmd_path.touch(exist_ok=True)
        self.offset = self.cmd_path.stat().st_size
        self.started = time.time()
        self.running = True
        self.count = 0
        self.last_error = ""

    # ---- 状态
    def write_status(self, extra: dict | None = None) -> None:
        payload = {
            "alive": True,
            "pid": os.getpid(),
            "admin": is_admin(),
            "python": sys.executable,
            "started": self.started,
            "now": time.time(),
            "commands_done": self.count,
            "last_error": self.last_error,
            "runtime": str(self.runtime),
        }
        if extra:
            payload.update(extra)
        tmp = self.status_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.status_path)
        except OSError:
            pass

    def write_result(self, result: dict) -> None:
        result.setdefault("ts", time.time())
        with self.res_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result, ensure_ascii=False) + "\n")

    # ---- 单条命令
    def run_one(self, cmd: dict) -> dict:
        op = str(cmd.get("op", "")).lower()
        if op == "ping":
            return {"ok": True, "detail": {"admin": is_admin(),
                                           "window": window_info(find_window(self.title))}}
        if op == "focus":
            hwnd = find_window(cmd.get("title", self.title))
            return {"ok": bool(hwnd) and focus_window(hwnd),
                    "detail": window_info(hwnd)}
        if op == "window":
            return {"ok": True, "detail": window_info(find_window(cmd.get("title", self.title)))}
        if op in ("key", "tap"):
            name = str(cmd["key"])
            hold = float(cmd.get("hold", 0.06))
            _send_key(name, True)
            time.sleep(max(0.0, hold))
            _send_key(name, False)
            return {"ok": True, "detail": {"key": name, "hold": hold}}
        if op == "keydown":
            _send_key(str(cmd["key"]), True)
            return {"ok": True, "detail": {"keydown": cmd["key"]}}
        if op == "keyup":
            _send_key(str(cmd["key"]), False)
            return {"ok": True, "detail": {"keyup": cmd["key"]}}
        if op == "move":
            move_abs(int(cmd["x"]), int(cmd["y"]))
            return {"ok": True, "detail": {"move": [int(cmd["x"]), int(cmd["y"])]}}
        if op == "click":
            x, y = int(cmd["x"]), int(cmd["y"])
            button = str(cmd.get("button", "left")).lower()
            hold = float(cmd.get("hold", 0.08))
            move_abs(x, y)
            time.sleep(float(cmd.get("settle", 0.05)))
            _send_key(button, True)
            time.sleep(max(0.0, hold))
            _send_key(button, False)
            return {"ok": True, "detail": {"click": [x, y], "button": button,
                                           "hold": hold}}
        if op == "scroll":
            clicks = int(cmd.get("clicks", 1))
            interval = float(cmd.get("interval", 0.25))
            direction = 1 if int(cmd.get("direction", -1)) < 0 else -1
            done = 0
            for _ in range(abs(clicks)):
                user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0,
                                   120 * (1 if direction > 0 else -1), 0)
                done += 1
                time.sleep(max(0.2, interval))   # 连发滚轮会被游戏加速
            return {"ok": True, "detail": {"scroll": done, "interval": interval}}
        if op == "sleep":
            time.sleep(float(cmd.get("seconds", 0.5)))
            return {"ok": True, "detail": {"slept": float(cmd.get("seconds", 0.5))}}
        if op == "shot":
            region = cmd.get("region")
            if region is None and cmd.get("window"):
                info = window_info(find_window(cmd.get("title", self.title)))
                if not info.get("hwnd"):
                    return {"ok": False, "error": "找不到游戏窗口"}
                region = info["rect"]
            if region is not None:
                region = tuple(int(v) for v in region)  # type: ignore[assignment]
            image = grab_screen(region)
            path = str(cmd["path"])
            ok = save_image(path, image)
            return {"ok": ok, "detail": {"path": path,
                                          "size": [int(image.shape[1]),
                                                   int(image.shape[0])],
                                          "region": region}}
        if op == "seq":
            steps = cmd.get("steps") or []
            details = []
            for index, sub in enumerate(steps):
                sub_result = self.run_one(sub)
                details.append({"i": index, **sub_result})
                if not sub_result.get("ok"):
                    return {"ok": False, "error": f"seq[{index}] 失败",
                            "detail": details}
            return {"ok": True, "detail": details}
        if op == "quit":
            self.running = False
            return {"ok": True, "detail": {"bye": True}}
        return {"ok": False, "error": f"未知 op {op!r}"}

    # ---- 主循环
    def poll(self) -> None:
        try:
            size = self.cmd_path.stat().st_size
        except OSError:
            return
        if size < self.offset:
            self.offset = 0
        if size == self.offset:
            return
        with self.cmd_path.open("r", encoding="utf-8") as handle:
            handle.seek(self.offset)
            data = handle.read()
            consumed = len(data.encode("utf-8"))
        if not data.endswith("\n"):
            cut = data.rfind("\n")
            if cut < 0:
                return
            data = data[:cut + 1]
            consumed = len(data.encode("utf-8"))
        self.offset += consumed
        for line in data.splitlines():
            line = line.strip()
            if not line:
                continue
            result: dict = {"id": None, "op": None}
            try:
                cmd = json.loads(line)
                result["id"] = cmd.get("id")
                result["op"] = cmd.get("op")
                result.update(self.run_one(cmd))
            except Exception as exc:  # 单条命令失败不影响常驻
                self.last_error = f"{type(exc).__name__}: {exc}"
                result.update({"ok": False, "error": self.last_error,
                               "trace": traceback.format_exc(limit=3)})
            self.count += 1
            self.write_result(result)
            self.write_status({"last_op": result.get("op"),
                               "last_ok": bool(result.get("ok"))})

    def loop(self) -> None:
        self.write_status({"state": "started"})
        while self.running:
            try:
                self.poll()
            except Exception as exc:  # 读命令文件出错也继续
                self.last_error = f"{type(exc).__name__}: {exc}"
            self.write_status()
            time.sleep(0.12)
        self.write_status({"alive": False, "state": "stopped"})


def main() -> int:
    parser = argparse.ArgumentParser(description="常驻提权输入代理")
    parser.add_argument("--runtime", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--title", default=GAME_TITLE)
    args = parser.parse_args()
    agent = Agent(Path(args.runtime), args.title)
    agent.loop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
