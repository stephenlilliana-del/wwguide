"""全局热键：游戏中也能用的「开始/暂停自动打出」按键。

用 Windows RegisterHotKey 注册到独立消息线程；被注册的按键不会再传给游戏，
避免按切换键时游戏也跟着做动作。
"""

from __future__ import annotations

import ctypes
import json
import sys
import threading
from ctypes import wintypes
from pathlib import Path

from wwguide.file_io import atomic_output

DEFAULT_TOGGLE_KEY = "F10"
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
HOTKEY_ID = 0x5757

# 规范名 -> 虚拟键码（不含 Esc：留给退出提示条用）
KEY_VK: dict[str, int] = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): 0x41 + (c - 65) for c in range(65, 91)},
    **{str(d): 0x30 + d for d in range(10)},
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF,
    "Insert": 0x2D, "Delete": 0x2E, "Home": 0x24, "End": 0x23,
    "PageUp": 0x21, "PageDown": 0x22, "Pause": 0x13, "ScrollLock": 0x91,
    "NumLock": 0x90,
}
VK_KEY = {vk: name for name, vk in KEY_VK.items()}

_ALIASES = {
    "insert": "Insert", "ins": "Insert",
    "delete": "Delete", "del": "Delete",
    "home": "Home", "end": "End",
    "pageup": "PageUp", "pgup": "PageUp",
    "pagedown": "PageDown", "pgdn": "PageDown",
    "pause": "Pause", "scrolllock": "ScrollLock", "numlock": "NumLock",
}


def normalize_key(name: str | None) -> str | None:
    """把用户输入/配置里的键名规范成 KEY_VK 里的名字；不认识返回 None。"""
    if not name:
        return None
    text = str(name).strip()
    if not text:
        return None
    key = _ALIASES.get(text.lower(), text)
    if key in KEY_VK:
        return key
    if len(key) == 1 and key.isalpha():
        key = key.upper()
        return key if key in KEY_VK else None
    if len(key) == 1 and key.isdigit():
        return key if key in KEY_VK else None
    upper = key.upper()
    if upper in KEY_VK:
        return upper
    lowered = key.lower()
    for candidate in KEY_VK:
        if candidate.lower() == lowered:
            return candidate
    return None


def key_vk(name: str | None) -> int | None:
    key = normalize_key(name)
    return KEY_VK[key] if key else None


def key_from_vk(vk: int) -> str | None:
    return VK_KEY.get(int(vk))


def load_toggle_key(path: str | Path) -> str:
    """从设置文件读切换键；没有/坏了/不认识就用默认值。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return DEFAULT_TOGGLE_KEY
    if not isinstance(data, dict):
        return DEFAULT_TOGGLE_KEY
    return normalize_key(data.get("toggle_key")) or DEFAULT_TOGGLE_KEY


def save_toggle_key(path: str | Path, key: str) -> bool:
    target = Path(path)
    try:
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, TypeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data["toggle_key"] = normalize_key(key) or DEFAULT_TOGGLE_KEY
        with atomic_output(target) as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


class GlobalHotkey:
    """在独立线程里注册/监听一个全局热键；主线程用 poll() 取按键事件。"""

    def __init__(self, key: str):
        self.name = normalize_key(key) or DEFAULT_TOGGLE_KEY
        self.vk = KEY_VK[self.name]
        self._pressed = threading.Event()
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.registered = False
        self.error = ""

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "全局热键只支持 Windows"
            return False
        self._thread = threading.Thread(target=self._run, name="wwguide-hotkey",
                                        daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.0)
        return self.registered

    def _run(self) -> None:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._thread_id = int(kernel32.GetCurrentThreadId())
            ok = user32.RegisterHotKey(None, HOTKEY_ID, MOD_NOREPEAT, self.vk)
            if not ok:
                code = ctypes.get_last_error()
                self.error = f"注册热键失败（错误码 {code}）"
                self._ready.set()
                return
            self.registered = True
            self._ready.set()
            msg = wintypes.MSG()
            while not self._stopping.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                    self._pressed.set()
            user32.UnregisterHotKey(None, HOTKEY_ID)
        except Exception as exc:  # pragma: no cover - 取决于系统
            self.error = f"注册热键出错：{exc}"
            self._ready.set()
        finally:
            self.registered = False
            self._ready.set()

    def poll(self) -> bool:
        """主线程每帧调用：这一帧有没有按下切换键（取完即清）。"""
        if self._pressed.is_set():
            self._pressed.clear()
            return True
        return False

    def stop(self) -> None:
        self._stopping.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                if self._thread_id:
                    user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
            thread.join(timeout=0.6)
