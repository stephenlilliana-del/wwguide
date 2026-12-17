"""自动打出：按当前排的轴发送模拟键盘/鼠标输入（默认关闭，需用户显式开启）。

只做"按当前步骤对应的键"这一件事，不读游戏内存、不改游戏文件。
发送前要求游戏窗口在前台；游戏不在前台或画面里没有 HUD 时暂停，不会把按键发到别的窗口。
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

from wwguide.engine.policy import (TAP_HOLD,
                                   policy_for as default_policy_for)
from wwguide.planner.rotation import PlanStep

GAME_TITLES = ("鸣潮", "Wuthering Waves")

KEY_VK = {
    "space": 0x20, "shift": 0xA0, "lshift": 0xA0,
    "a": 0x41,
    "e": 0x45, "q": 0x51, "r": 0x52,
    "1": 0x31, "2": 0x32, "3": 0x33,
    "esc": 0x1B, "tab": 0x09, "enter": 0x0D,
}
MOUSE_FLAGS = {"lmb": (0x0002, 0x0004), "rmb": (0x0008, 0x0010)}
KEYEVENTF_KEYUP = 0x0002
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
_SENDER_PREFIXES = ("系统拒绝", "发送按键", "不支持", "自动打出出错")
SEND_RETRY_BASE = 0.1
SEND_RETRY_MAX = 1.0
_SEND_RETRY_MAX_SHIFT = 6

# 输入节奏常量在 wwguide.engine.policy 里定义，这里沿用导入的名字

if sys.platform == "win32":
    _ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", _ULONG_PTR)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class InputSender:
    """向当前前台窗口发送键盘/鼠标按键（SendInput）。"""

    def __init__(self):
        if sys.platform != "win32":
            raise RuntimeError("自动打出只支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self._user32.MapVirtualKeyW.restype = wintypes.UINT
        self._lock = threading.RLock()
        self.pressed: set[str] = set()
        self.last_error = ""

    def _scan(self, vk: int) -> int:
        """虚拟键对应的硬件扫描码：有些游戏只认扫描码。"""
        return int(self._user32.MapVirtualKeyW(vk, 0)) & 0xFF

    def _send(self, inp) -> bool:
        with self._lock:
            count = self._user32.SendInput(1, ctypes.byref(inp),
                                           ctypes.sizeof(inp))
            if count != 1:
                code = ctypes.get_last_error()
                self.last_error = f"系统拒绝发送模拟输入（错误码 {code}）"
                return False
            return True

    def down(self, name: str) -> bool:
        name = name.strip().lower()
        if name in MOUSE_FLAGS:
            inp = _INPUT(type=INPUT_MOUSE,
                         mi=_MOUSEINPUT(dwFlags=MOUSE_FLAGS[name][0]))
        elif name in KEY_VK:
            vk = KEY_VK[name]
            inp = _INPUT(type=INPUT_KEYBOARD,
                         ki=_KEYBDINPUT(wVk=vk, wScan=self._scan(vk)))
        else:
            self.last_error = f"不支持的按键 {name!r}"
            return False
        with self._lock:
            ok = self._send(inp)
            if ok:
                self.pressed.add(name)
        return ok

    def up(self, name: str) -> bool:
        name = name.strip().lower()
        if name in MOUSE_FLAGS:
            inp = _INPUT(type=INPUT_MOUSE,
                         mi=_MOUSEINPUT(dwFlags=MOUSE_FLAGS[name][1]))
        elif name in KEY_VK:
            vk = KEY_VK[name]
            inp = _INPUT(type=INPUT_KEYBOARD,
                         ki=_KEYBDINPUT(wVk=vk, wScan=self._scan(vk),
                                        dwFlags=KEYEVENTF_KEYUP))
        else:
            return False
        with self._lock:
            ok = self._send(inp)
            if ok:
                self.pressed.discard(name)
        return ok

    def release_all(self) -> None:
        with self._lock:
            for name in tuple(self.pressed):
                for _ in range(3):
                    try:
                        if self.up(name):
                            break
                    except Exception as exc:
                        self.last_error = f"释放按键失败：{exc}"


class GameFocusGuard:
    """确认游戏窗口在前台，并在开始时把它提到前台。"""

    def __init__(self, titles: tuple[str, ...] = GAME_TITLES):
        if sys.platform != "win32":
            raise RuntimeError("自动打出只支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self.titles = titles
        self.hwnd = 0

    def _matches(self, hwnd) -> bool:
        api = self._user32
        if not hwnd or not api.IsWindowVisible(hwnd):
            return False
        pid = wintypes.DWORD()
        if not api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return False
        if pid.value in (0, os.getpid()):
            return False
        class_name = ctypes.create_unicode_buffer(128)
        if not api.GetClassNameW(hwnd, class_name, len(class_name)):
            return False
        if class_name.value != "UnrealWindow":
            return False
        title = ctypes.create_unicode_buffer(512)
        if not api.GetWindowTextW(hwnd, title, len(title)):
            return False
        actual = title.value.strip().casefold()
        return any(actual == t.casefold() or actual.startswith(
            tuple(t.casefold() + suffix for suffix in (" ", "(", "（", "[", "【")))
                   for t in self.titles if t)

    def _find(self) -> int:
        user32 = self._user32
        found: list[int] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                       wintypes.LPARAM)

        def callback(hwnd, _lparam):
            if self._matches(hwnd):
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(callback), 0)
        if not found:
            return 0
        foreground = user32.GetForegroundWindow()
        if foreground in found:
            return foreground
        best, best_area = 0, -1
        for hwnd in found:
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            area = (rect.right - rect.left) * (rect.bottom - rect.top)
            if area > best_area:
                best, best_area = hwnd, area
        return best

    def check(self) -> tuple[bool, str]:
        foreground = self._user32.GetForegroundWindow()
        if self._matches(foreground):
            self.hwnd = foreground
            return True, ""
        if not self._matches(self.hwnd):
            self.hwnd = self._find()
        if not self.hwnd:
            return False, "没有找到游戏窗口（请先打开游戏）"
        return False, "游戏窗口不在前台"

    def focus(self) -> bool:
        if not self._matches(self.hwnd):
            self.hwnd = self._find()
        hwnd = self.hwnd
        if not hwnd:
            return False
        user32 = self._user32
        if user32.GetForegroundWindow() == hwnd:
            return True
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)   # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)   # SW_SHOW
        user32.BringWindowToTop(hwnd)
        if user32.SetForegroundWindow(hwnd):
            time.sleep(0.05)
            if user32.GetForegroundWindow() == hwnd:
                return True
        target_thread = user32.GetWindowThreadProcessId(hwnd, None)
        current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
        attached = user32.AttachThreadInput(current_thread, target_thread, True)
        try:
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(current_thread, target_thread, False)
        time.sleep(0.05)
        return user32.GetForegroundWindow() == hwnd and self._matches(hwnd)


class AutoPlayer:
    """按当前步骤发送输入的常驻工作线程。

    主线程每帧调用 set_context(当前步骤标识, 步骤, 画面里 HUD 是否可见)；
    工作线程只在步骤标识变化时执行该步骤的按键，步骤推进由教练引擎判定。
    """

    def __init__(self, sender=None, guard=None, stop_event=None, policy_for=None,
                 on_event=None):
        self._sender = sender if sender is not None else InputSender()
        self._guard = guard if guard is not None else GameFocusGuard()
        self._policy_for = policy_for or default_policy_for
        self._on_event = on_event
        self._stop = stop_event or threading.Event()
        self._lock = threading.Condition()
        self._token = None
        self._step: PlanStep | None = None
        self._hud_visible = False
        self._char_ok = True
        self._thread: threading.Thread | None = None
        self._active = True
        self._generation = 0
        self._send_failures = 0
        self._send_retry_key: tuple | None = None
        self._send_retry_at = 0.0
        self._context_revision = 0
        self._context_at = 0.0
        self._ready_revision = 0
        self._ready_at = 0.0
        self._down_revision = 0
        self._ready_key: tuple | None = None
        self._down_key: tuple | None = None
        self.pause_reason = ""

    # ---- 开关（可被全局热键切换）----

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def set_active(self, active: bool) -> None:
        with self._lock:
            next_active = bool(active)
            if next_active != self._active:
                self._generation += 1
            self._active = next_active
            self._lock.notify_all()

    def toggle_active(self) -> bool:
        with self._lock:
            self._active = not self._active
            self._generation += 1
            active = self._active
            self._lock.notify_all()
            return active

    # ---- 生命周期 ----

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="wwguide-auto",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._lock.notify_all()
        self.clear_context()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.2)
        if thread is not None and thread.is_alive():
            try:
                self._sender.release_all()
            except Exception:
                pass
            thread.join(timeout=0.5)

    def focus_game(self) -> bool:
        try:
            return bool(self._guard.focus())
        except Exception:
            return False

    # ---- 主线程喂状态 ----

    def _notify_event(self, kind: str, **data) -> None:
        """向可选观测器报告输入链路事件；观测失败不能影响实际发键。"""
        if self._on_event is None:
            return
        try:
            self._on_event(kind, **data)
        except Exception:
            pass

    def set_context(self, token, step: PlanStep | None,
                    hud_visible: bool, char_ok: bool = True) -> None:
        hud_visible = bool(hud_visible)
        char_ok = bool(char_ok)
        changed = False
        revision = 0
        with self._lock:
            changed = (token != self._token or step is not self._step
                       or hud_visible != self._hud_visible
                       or char_ok != self._char_ok)
            self._token = token
            self._step = step
            self._hud_visible = hud_visible
            self._char_ok = char_ok
            if changed:
                self._context_revision += 1
                revision = self._context_revision
                self._context_at = time.perf_counter()
                self._lock.notify_all()
        if changed:
            self._notify_event("context", revision=revision)

    def clear_context(self) -> None:
        with self._lock:
            self._token = None
            self._step = None
            self._hud_visible = False
            self._char_ok = True
            self._lock.notify_all()

    # ---- 工作线程 ----

    def _snapshot(self):
        with self._lock:
            return (self._token, self._step, self._hud_visible,
                    self._active, self._char_ok, self._generation)

    def _same(self, token, generation) -> bool:
        with self._lock:
            return self._same_locked(token, generation)

    def _same_locked(self, token, generation) -> bool:
        return (self._token is not None and self._token == token
                and self._generation == generation)

    def _wait(self, seconds: float) -> None:
        with self._lock:
            self._lock.wait(max(0.0, seconds))

    def _wait_until(self, token, generation, deadline: float) -> bool:
        """等同一个步骤到 deadline；步骤/代次变化或停止时立即返回 False。"""
        with self._lock:
            while not self._stop.is_set() and self._same_locked(token, generation):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return True
                self._lock.wait(min(remaining, 0.05))
        return False

    def _wait_send_retry(self, token, generation) -> bool:
        """等待发送失败后的退避结束；步骤/代次变化或停止时立即返回 False。"""
        key = (token, generation)
        with self._lock:
            while not self._stop.is_set() and self._same_locked(token, generation):
                if self._send_retry_key != key:
                    return True
                remaining = self._send_retry_at - time.monotonic()
                if remaining <= 0:
                    return True
                self._lock.wait(remaining)
        return False

    def _run(self) -> None:
        current = None
        try:
            while not self._stop.is_set():
                with self._lock:
                    while not self._stop.is_set():
                        (token, step, _hud, active, char_ok,
                         generation) = self._snapshot_locked()
                        key = (token, generation)
                        if (token is not None and step is not None
                                and active and char_ok and key != current):
                            break
                        self._lock.wait(0.1)
                    else:
                        break
                if not self._wait_send_retry(token, generation):
                    continue
                try:
                    completed = self._execute(token, generation, step)
                except Exception as exc:  # 自动打出出错不能拖垮界面
                    current = key
                    self.pause_reason = f"自动打出出错：{type(exc).__name__}"
                    continue
                if completed:
                    current = key
        finally:
            try:
                self._sender.release_all()
            except Exception:
                pass

    def _snapshot_locked(self):
        return (self._token, self._step, self._hud_visible,
                self._active, self._char_ok, self._generation)

    def _check_guard(self) -> tuple[bool, str]:
        try:
            return self._guard.check()
        except Exception as exc:
            return False, f"检查游戏窗口失败：{exc}"

    def _wait_ready(self, token, generation) -> bool:
        """等到这个步骤可以输入：步骤没变、游戏在前台、画面里有 HUD。"""
        while not self._stop.is_set():
            with self._lock:
                if not self._same_locked(token, generation):
                    return False
                ready = (self._active and self._char_ok
                         and self._hud_visible and self._step is not None)
                if not ready:
                    self._lock.wait(0.1)
                    continue
            ok, reason = self._check_guard()
            if not ok:
                self.pause_reason = reason
                with self._lock:
                    if not self._same_locked(token, generation):
                        return False
                    ready = (self._active and self._char_ok
                             and self._hud_visible and self._step is not None)
                    if not ready:
                        self._lock.notify_all()
                        continue
                    self._lock.wait(0.05)
                continue
            with self._lock:
                if self._stop.is_set() or not self._same_locked(token, generation):
                    return False
                if (not self._active or not self._char_ok
                        or not self._hud_visible or self._step is None):
                    continue
                ready_key = (self._context_revision, generation)
                notify_ready = ready_key != self._ready_key
                if notify_ready:
                    self._ready_key = ready_key
                revision = self._context_revision
                if notify_ready and self._ready_revision != revision:
                    self._ready_revision = revision
                    self._ready_at = time.perf_counter()
                context_at = self._context_at
                ready_at = self._ready_at
            if self.pause_reason and not self.pause_reason.startswith(_SENDER_PREFIXES):
                self.pause_reason = ""
            if notify_ready:
                self._notify_event(
                    "ready", revision=revision,
                    context_to_ready_ms=(ready_at - context_at) * 1000.0)
            return True
        return False

    def _wait_between(self, token, generation, seconds: float) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        return self._wait_until(token, generation, deadline)

    def _send_down(self, token, generation, key: str) -> bool:
        revision = 0
        notify_down = False
        with self._lock:
            if not self._can_send_locked(token, generation):
                return False
            revision = self._context_revision
        ok = self._sender.down(key)
        if ok:
            with self._lock:
                still_valid = (
                    not self._stop.is_set()
                    and self._can_send_locked(token, generation)
                    and self._context_revision == revision)
                if still_valid:
                    down_key = (revision, generation)
                    if down_key != self._down_key:
                        self._down_key = down_key
                        notify_down = True
                    if notify_down and self._down_revision != revision:
                        self._down_revision = revision
                        down_at = time.perf_counter()
                        context_to_down_ms = (
                            (down_at - self._context_at) * 1000.0)
                        ready_to_down_ms = (
                            (down_at - self._ready_at) * 1000.0
                            if self._ready_revision == revision else None)
                    else:
                        notify_down = False
                    self._send_failures = 0
                    self._send_retry_key = None
                    self._send_retry_at = 0.0
            if not still_valid:
                self._send_up(key)
                return False
            if self.pause_reason.startswith(_SENDER_PREFIXES):
                self.pause_reason = ""
            if notify_down:
                self._notify_event(
                    "down", revision=revision,
                    context_to_down_ms=context_to_down_ms,
                    ready_to_down_ms=ready_to_down_ms)
            return True

        with self._lock:
            current_failure = (
                not self._stop.is_set()
                and self._same_locked(token, generation))
            if current_failure:
                retry_key = (token, generation)
                if self._send_retry_key != retry_key:
                    self._send_failures = 0
                    self._send_retry_key = retry_key
                self._send_failures += 1
                shift = min(self._send_failures - 1, _SEND_RETRY_MAX_SHIFT)
                delay = min(SEND_RETRY_BASE * (2 ** shift), SEND_RETRY_MAX)
                self._send_retry_at = time.monotonic() + max(0.0, delay)
                failures = self._send_failures
        if current_failure:
            self.pause_reason = getattr(self._sender, "last_error", "") or "发送按键失败"
            self._notify_event("send_failure", failures=failures, delay=delay)
        return False

    def _can_send_locked(self, token, generation) -> bool:
        return (not self._stop.is_set()
                and self._same_locked(token, generation)
                and self._active and self._char_ok
                and self._hud_visible and self._step is not None)

    def _send_up(self, key: str) -> None:
        try:
            self._sender.up(key)
        except Exception:
            pass

    def _tap(self, token, generation, key: str,
             hold: float = TAP_HOLD) -> bool:
        if not self._wait_ready(token, generation):
            return False
        if not self._send_down(token, generation, key):
            return False
        completed = False
        try:
            completed = self._wait_until(
                token, generation, time.monotonic() + max(0.0, hold))
        finally:
            self._send_up(key)
        return completed

    def _stream_tap(self, token, generation, key: str, duration: float,
                    interval: float, land: bool = False) -> bool:
        """在一个时间窗口里按固定间隔反复短按 key（ok-ww 的连点/补按节奏）。

        land=True 用于解放：角色滞空时 R 按不出来，等一小会儿还没确认就穿插
        一次左键下落攻击（落地）再继续按 R，避免空按到超时被跳过。
        """
        started = None
        deadline = 0.0
        next_land = 0.0
        while (not self._stop.is_set()
               and self._same(token, generation)):
            wait_started = time.monotonic()
            if not self._wait_ready(token, generation):
                return False
            now = time.monotonic()
            waited = now - wait_started
            if started is None:
                started = now
                deadline = started + max(0.0, duration)
                next_land = started + 0.3
            else:
                deadline += waited
                next_land += waited
            if now >= deadline:
                return True
            if land and now >= next_land:
                # 先按左键下落攻击把角色带回地面
                if not self._send_down(token, generation, "lmb"):
                    return False
                completed = False
                try:
                    completed = self._wait_until(
                        token, generation, time.monotonic() + 0.035)
                finally:
                    self._send_up("lmb")
                if not completed:
                    return False
                next_land = time.monotonic() + 0.45
                if not self._wait_between(token, generation, 0.12):
                    return False
                continue
            if not self._send_down(token, generation, key):
                return False
            completed = False
            try:
                completed = self._wait_until(
                    token, generation, time.monotonic() + TAP_HOLD)
            finally:
                self._send_up(key)
            if not completed:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            gap = max(0.0, min(interval - TAP_HOLD, remaining))
            if not self._wait_between(token, generation, gap):
                return False
        return False

    def _execute(self, token, generation, step: PlanStep) -> bool:
        """按角色策略层给出的输入模式执行；方向 B 可在这里接角色专属执行器。"""
        policy = self._policy_for(step.char_id)
        pattern = policy.pattern_for(step)
        kind = pattern.kind
        if kind == "none" or not pattern.key:
            return True
        if kind == "stream":
            return self._stream_tap(
                token, generation, pattern.key, pattern.duration,
                pattern.interval, land=pattern.land)
        if kind == "hold":
            return self._hold(
                token, generation, pattern.key, pattern.duration)
        if kind == "tap":
            return self._tap(token, generation, pattern.key)
        if kind == "taps":
            for index in range(max(1, pattern.count)):
                if index > 0 and not self._wait_between(token, generation,
                                                        pattern.interval):
                    return False
                if not self._tap(token, generation, pattern.key):
                    return False
            return True
        return True

    def _hold(self, token, generation, key: str,
              duration: float) -> bool:
        if not self._wait_ready(token, generation):
            return False
        if not self._send_down(token, generation, key):
            return False
        completed = False
        try:
            end = time.monotonic() + max(0.0, duration)
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= end:
                    completed = True
                    break
                with self._lock:
                    if (self._token != token
                            or self._generation != generation
                            or not self._active
                            or not self._char_ok
                            or not self._hud_visible
                            or self._step is None):
                        break
                ok, reason = self._check_guard()
                if not ok:
                    self.pause_reason = reason
                    break
                with self._lock:
                    if (self._stop.is_set() or self._token != token
                            or self._generation != generation
                            or not self._active or not self._char_ok
                            or not self._hud_visible or self._step is None):
                        break
                if (self.pause_reason
                        and not self.pause_reason.startswith(_SENDER_PREFIXES)):
                    self.pause_reason = ""
                if time.monotonic() >= end:
                    completed = True
                    break
                with self._lock:
                    if (self._stop.is_set() or self._token != token
                            or self._generation != generation
                            or not self._active or not self._char_ok
                            or not self._hud_visible or self._step is None):
                        break
                    self._lock.wait(min(end - now, 0.02))
        finally:
            self._send_up(key)
        return completed
