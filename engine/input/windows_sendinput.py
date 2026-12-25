from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from time import sleep

from core.models import Point
from input.base import InputBackend


_MOUSE_MOVE = 0x0001
_MOUSE_LEFT_DOWN = 0x0002
_MOUSE_LEFT_UP = 0x0004
_MOUSE_RIGHT_DOWN = 0x0008
_MOUSE_RIGHT_UP = 0x0010
_MOUSE_MIDDLE_DOWN = 0x0020
_MOUSE_MIDDLE_UP = 0x0040
_MOUSE_X_DOWN = 0x0080
_MOUSE_X_UP = 0x0100
_XBUTTON1 = 0x0001
_XBUTTON2 = 0x0002
_MOUSE_ABSOLUTE = 0x8000
_MOUSE_VIRTUAL_DESKTOP = 0x4000
_KEY_UP = 0x0002
_KEY_SCANCODE = 0x0008


class ForegroundLostError(RuntimeError):
    """Foreground changed between task validation and an input event."""


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeyboardInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", _InputUnion)]


def window_at_screen_point(point: Point) -> dict[str, object]:
    """Describe the top-level window and cursor at an absolute screen point."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.RealChildWindowFromPoint.argtypes = [wintypes.HWND, wintypes.POINT]
    user32.RealChildWindowFromPoint.restype = wintypes.HWND
    user32.EnumChildWindows.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM, wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    hwnd = user32.WindowFromPoint(wintypes.POINT(int(point.x), int(point.y)))
    pid = wintypes.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title_len = user32.GetWindowTextLengthW(hwnd) if hwnd else 0
    title = ctypes.create_unicode_buffer(title_len + 1)
    if hwnd:
        user32.GetWindowTextW(hwnd, title, len(title))
    class_name = ctypes.create_unicode_buffer(256)
    if hwnd:
        user32.GetClassNameW(hwnd, class_name, len(class_name))
    rect = wintypes.RECT()
    if hwnd:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
    cursor = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(cursor))
    client = wintypes.POINT(int(point.x), int(point.y))
    child = 0
    if hwnd and user32.ScreenToClient(hwnd, ctypes.byref(client)):
        child = int(user32.RealChildWindowFromPoint(hwnd, client) or 0)

    children: list[dict[str, object]] = []
    if hwnd:
        def collect(child_hwnd: int, _param: int) -> bool:
            class_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(child_hwnd, class_buf, len(class_buf))
            child_rect = wintypes.RECT()
            user32.GetWindowRect(child_hwnd, ctypes.byref(child_rect))
            children.append(
                {
                    "hwnd": int(child_hwnd),
                    "class_name": class_buf.value,
                    "rect": [
                        int(child_rect.left),
                        int(child_rect.top),
                        int(child_rect.right),
                        int(child_rect.bottom),
                    ],
                    "style": int(user32.GetWindowLongPtrW(child_hwnd, -16)),
                    "exstyle": int(user32.GetWindowLongPtrW(child_hwnd, -20)),
                }
            )
            return True

        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(collect)
        user32.EnumChildWindows(hwnd, callback, 0)
    foreground = int(user32.GetForegroundWindow() or 0)
    hit_test = None
    mouse_activate = None
    if hwnd:
        hit_point = wintypes.POINT(int(point.x), int(point.y))
        hit_lparam = (hit_point.y << 16) | (hit_point.x & 0xFFFF)
        result = ctypes.c_size_t()
        try:
            sent = user32.SendMessageTimeoutW(
                hwnd, 0x0084, 0, hit_lparam, 0x0002, 250, ctypes.byref(result)
            )
            if sent:
                hit_test = int(result.value)
        except Exception:
            pass
        try:
            sent = user32.SendMessageTimeoutW(
                hwnd, 0x0022, hwnd, hit_lparam, 0x0002, 250, ctypes.byref(result)
            )
            if sent:
                mouse_activate = int(result.value)
        except Exception:
            pass
    return {
        "hwnd": int(hwnd or 0),
        "title": title.value,
        "class_name": class_name.value,
        "pid": int(pid.value),
        "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
        "cursor": [int(cursor.x), int(cursor.y)],
        "foreground": foreground,
        "child": child,
        "enabled": bool(user32.IsWindowEnabled(hwnd)) if hwnd else False,
        "visible": bool(user32.IsWindowVisible(hwnd)) if hwnd else False,
        "owner": int(user32.GetWindow(hwnd, 4) or 0) if hwnd else 0,
        "parent": int(user32.GetWindow(hwnd, 3) or 0) if hwnd else 0,
        "hit_test": hit_test,
        "mouse_activate": mouse_activate,
        "style": int(user32.GetWindowLongPtrW(hwnd, -16)) if hwnd else 0,
        "exstyle": int(user32.GetWindowLongPtrW(hwnd, -20)) if hwnd else 0,
        "children": children[:80],
    }



class WindowsSendInput(InputBackend):
    """Send normal foreground mouse and keyboard input through Win32 SendInput."""
    def __init__(self, expected_hwnd: int | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("SendInput is only available on Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._expected_hwnd = expected_hwnd
        self._gate = None
        self._user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
        self._user32.SendInput.restype = wintypes.UINT
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        self._user32.GetCursorPos.restype = wintypes.BOOL
        self._user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self._user32.SetCursorPos.restype = wintypes.BOOL
        self._user32.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
        self._user32.mouse_event.restype = None
        self._user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self._user32.GetSystemMetrics.restype = ctypes.c_int
        self._user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        self._user32.ClientToScreen.restype = wintypes.BOOL
        self._user32.ClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
        self._user32.ClipCursor.restype = wintypes.BOOL
        self.last_recenter_method = "none"

    def _send(self, item: _Input, require_foreground: bool = True) -> None:
        if require_foreground and self._expected_hwnd is not None:
            if self._user32.GetForegroundWindow() != self._expected_hwnd:
                raise ForegroundLostError("Game window lost foreground before input")
        ctypes.set_last_error(0)
        inserted = self._user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_Input))
        if inserted != 1:
            raise OSError(ctypes.get_last_error(), f"前台输入发送失败（SendInput {inserted}/1）；请确认游戏与助手权限一致，且游戏未处于锁屏桌面。")

    def _mouse(self, flags: int, x: int = 0, y: int = 0, require_foreground: bool = True,
               mouse_data: int = 0) -> None:
        self._send(_Input(0, _InputUnion(mi=_MouseInput(x, y, mouse_data, flags, 0, 0))),
                   require_foreground)

    def attach_gate(self, gate: object) -> None:
        self._gate = gate

    def _blocked(self, channel: str) -> bool:
        gate = getattr(self, "_gate", None)
        if gate is None:
            return False
        admissible, reason = gate.admissible()
        if admissible:
            return False
        gate.reject(channel)
        return True

    def move_mouse(self, point: Point) -> None:
        if self._blocked("move_mouse"):
            return
        left = self._user32.GetSystemMetrics(76)
        top = self._user32.GetSystemMetrics(77)
        width = self._user32.GetSystemMetrics(78)
        height = self._user32.GetSystemMetrics(79)
        if width <= 0 or height <= 0:
            raise RuntimeError("无法读取桌面尺寸，已阻止鼠标输入")
        x = max(0, min(65535, round((point.x - left) * 65535 / max(width - 1, 1))))
        y = max(0, min(65535, round((point.y - top) * 65535 / max(height - 1, 1))))
        self._mouse(_MOUSE_MOVE | _MOUSE_ABSOLUTE | _MOUSE_VIRTUAL_DESKTOP, x, y)

    def move_relative(self, dx: int, dy: int) -> None:
        if self._blocked("move_relative"):
            return
        gate = getattr(self, "_gate", None)
        if gate is not None:
            trimmed_x, trimmed_y, clamped = gate.clamp_relative(dx, dy)
            if clamped:
                gate.record_turn_cap((dx, dy), (trimmed_x, trimmed_y))
                dx, dy = trimmed_x, trimmed_y
        self._mouse(_MOUSE_MOVE, dx, dy)

    def warp_mouse(self, point: Point) -> bool:
        """Silently park the hardware cursor (SetCursorPos, no SendInput delta).

        b55: the child RDP session leaves the game cursor free; when it sits away
        from the client centre the game keeps steering the camera. SetCursorPos
        does not synthesise raw mouse input, so recentring does not move the view.
        """
        try:
            return bool(self._user32.SetCursorPos(int(point.x), int(point.y)))
        except Exception:
            return False

    def recenter_cursor(self, point: Point, allow_synthetic: bool = True) -> str:
        """b59: bring the OS cursor back to the client centre in a child RDP session.

        Order:
        1. ``SetCursorPos`` (silent, no raw delta);
        2. temporary ``ClipCursor`` around ``point`` + a tiny relative wiggle
           (the clamp snaps the cursor into the clip rect; only ~4px of raw
           motion, far below the 20px turn step, so the camera barely moves);
        3. optional ``SendInput`` absolute move (works in the child session for
           UI clicks, but produces a large raw delta, so callers must opt in).
        """
        self.last_recenter_method = "failed"
        px, py = int(point.x), int(point.y)
        if self.warp_mouse(point):
            self.last_recenter_method = "setcursorpos"
            return "setcursorpos"
        try:
            rect = wintypes.RECT(px - 2, py - 2, px + 2, py + 2)
            if self._user32.ClipCursor(ctypes.byref(rect)):
                try:
                    self._mouse(_MOUSE_MOVE, 1, 1, require_foreground=False)
                    self._mouse(_MOUSE_MOVE, -1, -1, require_foreground=False)
                finally:
                    try:
                        self._user32.ClipCursor(None)
                    except Exception:
                        pass
                try:
                    position = self.cursor_position()
                    if abs(int(position.x) - px) <= 8 and abs(int(position.y) - py) <= 8:
                        self.last_recenter_method = "clip"
                        return "clip"
                except Exception:
                    pass
        except Exception:
            try:
                self._user32.ClipCursor(None)
            except Exception:
                pass
        if allow_synthetic:
            try:
                self.move_mouse(point)
                position = self.cursor_position()
                if abs(int(position.x) - px) <= 8 and abs(int(position.y) - py) <= 8:
                    self.last_recenter_method = "sendinput_abs"
                    return "sendinput_abs"
            except Exception:
                pass
        return "failed"

    def cursor_position(self) -> Point:
        position = wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(position)):
            raise OSError(ctypes.get_last_error(), "GetCursorPos failed")
        return Point(position.x, position.y)

    def client_to_screen(self, point: Point) -> Point:
        position = wintypes.POINT(point.x, point.y)
        if not self._expected_hwnd or not self._user32.ClientToScreen(self._expected_hwnd, ctypes.byref(position)):
            raise OSError(ctypes.get_last_error(), "无法转换游戏窗口点击坐标")
        return Point(position.x, position.y)

    def mouse_down(self, button: str = "left") -> None:
        if self._blocked("mouse_down"):
            return
        flags = {
            "left": (_MOUSE_LEFT_DOWN, 0),
            "right": (_MOUSE_RIGHT_DOWN, 0),
            "middle": (_MOUSE_MIDDLE_DOWN, 0),
            "x1": (_MOUSE_X_DOWN, _XBUTTON1),
            "x2": (_MOUSE_X_DOWN, _XBUTTON2),
        }
        if button not in flags:
            raise ValueError(f"unsupported mouse button: {button}")
        flag, mouse_data = flags[button]
        self._mouse(flag, mouse_data=mouse_data)

    def mouse_up(self, button: str = "left") -> None:
        flags = {
            "left": (_MOUSE_LEFT_UP, 0),
            "right": (_MOUSE_RIGHT_UP, 0),
            "middle": (_MOUSE_MIDDLE_UP, 0),
            "x1": (_MOUSE_X_UP, _XBUTTON1),
            "x2": (_MOUSE_X_UP, _XBUTTON2),
        }
        if button not in flags:
            raise ValueError(f"unsupported mouse button: {button}")
        flag, mouse_data = flags[button]
        self._mouse(flag, require_foreground=False, mouse_data=mouse_data)

    def key_down(self, key: str) -> None:
        if self._blocked("key_down"):
            return
        self._send(self._keyboard_event(key, up=False))

    def click_screen(self, point: Point, button: str = "left") -> None:
        if self._blocked("click_screen"):
            return
        """Click the window at an absolute screen point without HWND checks.

        ``SendInput``'s virtual-desktop normalization can round a dialog button
        away from its centre on scaled child desktops. SetCursorPos works in
        physical screen pixels, then mouse_event presses at that cursor.
        """
        user32 = self._user32
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ScreenToClient.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.RealChildWindowFromPoint.argtypes = [wintypes.HWND, wintypes.POINT]
        user32.RealChildWindowFromPoint.restype = wintypes.HWND
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(point.x), int(point.y)))
        child = 0
        if hwnd:
            # The login dialog is a separate top-level window. Activate the
            # actual window under the cursor so its button receives the click.
            user32.SetForegroundWindow(hwnd)
            sleep(0.08)
            client = wintypes.POINT(int(point.x), int(point.y))
            if user32.ScreenToClient(hwnd, ctypes.byref(client)):
                child = int(user32.RealChildWindowFromPoint(hwnd, client) or 0)
            # The MPAY_LOGIN window is the target. Even when the child session
            # denies SetCursorPos, normal window messages still reach its
            # message loop and activate the default button.
            for target in (child, hwnd):
                if not target:
                    continue
                try:
                    local = wintypes.POINT(int(point.x), int(point.y))
                    if not user32.ScreenToClient(target, ctypes.byref(local)):
                        continue
                    lparam = (local.y << 16) | (local.x & 0xFFFF)
                    user32.PostMessageW(target, 0x0200, 0, lparam)  # WM_MOUSEMOVE
                    user32.PostMessageW(target, 0x0201, 0x0001, lparam)  # WM_LBUTTONDOWN
                    sleep(0.05)
                    user32.PostMessageW(target, 0x0202, 0, lparam)  # WM_LBUTTONUP
                    user32.PostMessageW(target, 0x0100, 0x0D, 0)  # WM_KEYDOWN VK_RETURN
                    user32.PostMessageW(target, 0x0101, 0x0D, 0)  # WM_KEYUP VK_RETURN
                    sleep(0.08)
                except Exception:
                    continue
            # MPAY_LOGIN is an owned window of the game. Some custom owned
            # dialogs are hit-test transparent even though WindowFromPoint
            # returns them; mirror the click to the owner as a safe fallback.
            owner = int(user32.GetWindow(hwnd, 4) or 0)
            if owner:
                try:
                    local = wintypes.POINT(int(point.x), int(point.y))
                    if user32.ScreenToClient(owner, ctypes.byref(local)):
                        lparam = (local.y << 16) | (local.x & 0xFFFF)
                        user32.PostMessageW(owner, 0x0200, 0, lparam)
                        user32.PostMessageW(owner, 0x0201, 0x0001, lparam)
                        sleep(0.05)
                        user32.PostMessageW(owner, 0x0202, 0, lparam)
                        sleep(0.08)
                except Exception:
                    pass
        # Try SendInput's virtual-desktop absolute path. It does not depend on
        # SetCursorPos and may be permitted even when the child session denies
        # cursor positioning.
        try:
            WindowsSendInput(None).click(point, button)
        except Exception:
            pass
        # Try physical mouse injection as an additional path. In child RDP
        # sessions SetCursorPos can be denied (WinError 5); in that case the
        # window messages above are the primary path and must not abort.
        cursor_ok = bool(self._user32.SetCursorPos(int(point.x), int(point.y)))
        if not cursor_ok:
            return
        sleep(0.12)
        down, up = {
            "left": (_MOUSE_LEFT_DOWN, _MOUSE_LEFT_UP),
            "right": (_MOUSE_RIGHT_DOWN, _MOUSE_RIGHT_UP),
            "middle": (_MOUSE_MIDDLE_DOWN, _MOUSE_MIDDLE_UP),
        }.get(button, (None, None))
        if down is None:
            raise ValueError(f"unsupported mouse button: {button}")
        # SendInput is a separate injection path from the legacy mouse_event
        # call below. Some anti-cheat/CEF dialogs accept one and ignore the
        # other; try both only after the cursor is at the exact screen pixel.
        try:
            inject = WindowsSendInput(None)
            inject.mouse_down(button)
            sleep(0.06)
            inject.mouse_up(button)
            sleep(0.06)
            inject.key_down("ENTER")
            sleep(0.03)
            inject.key_up("ENTER")
        except Exception:
            pass
        user32.mouse_event(down, 0, 0, 0, 0)
        sleep(0.08)
        user32.mouse_event(up, 0, 0, 0, 0)

    def key_up(self, key: str) -> None:
        self._send(self._keyboard_event(key, up=True), False)

    @staticmethod
    def _keyboard_event(key: str, up: bool) -> _Input:
        # Physical scan codes are used for every supported gameplay key, not
        # only modifiers. Games polling physical keys can miss virtual-key-only input.
        scan = _scan_code(key)
        flags = _KEY_UP if up else 0
        return _Input(1, _InputUnion(ki=_KeyboardInput(0, scan, flags | _KEY_SCANCODE, 0, 0)))


class WindowsClientInput(InputBackend):
    """Client-coordinate input for login/diagnostics, using the same foreground transport."""

    def __init__(self, hwnd_provider: Callable[[], int | None]) -> None:
        self._hwnd_provider = hwnd_provider
        self._backend: WindowsSendInput | None = None
        self._gate = None

    def attach_gate(self, gate: object) -> None:
        self._gate = gate
        if self._backend is not None:
            self._backend.attach_gate(gate)

    def _target(self) -> WindowsSendInput:
        hwnd = self._hwnd_provider()
        if not hwnd:
            raise ForegroundLostError("游戏窗口不存在，已阻止输入")
        if self._backend is None or self._backend._expected_hwnd != hwnd:
            self._backend = WindowsSendInput(hwnd)
            if self._gate is not None:
                self._backend.attach_gate(self._gate)
        return self._backend

    def _blocked(self, channel: str) -> bool:
        gate = getattr(self, "_gate", None)
        if gate is None:
            return False
        admissible, reason = gate.admissible()
        if admissible:
            return False
        gate.reject(channel)
        return True

    def move_mouse(self, point: Point) -> None:
        if self._blocked("move_mouse"):
            return
        backend = self._target()
        end = backend.client_to_screen(point)
        # 直接跳到目标坐标：登录/日常是固定坐标点击，不需要先画一条
        # 可见的鼠标轨迹，曲线路径会让 OCR 点击明显变慢。
        backend.move_mouse(end)

    def mouse_down(self, button: str = "left") -> None:
        if self._blocked("mouse_down"):
            return
        self._target().mouse_down(button)

    def mouse_up(self, button: str = "left") -> None:
        if self._backend is not None:
            self._backend.mouse_up(button)

    def key_down(self, key: str) -> None:
        if self._blocked("key_down"):
            return
        self._target().key_down(key)

    def key_up(self, key: str) -> None:
        if self._backend is not None:
            self._backend.key_up(key)

    def click_screen(self, point: Point, button: str = "left") -> None:
        """Click an absolute screen point for a separate top-level dialog.

        The account popup is not a child of the game window and can own
        foreground itself, so the normal client-coordinate foreground transport
        would reject the click. A temporary SendInput backend with no expected
        HWND sends the click to the current topmost window at the screen point.
        """
        WindowsSendInput(None).click_screen(point, button)


def _scan_code(key: str) -> int:
    codes = {
        "ESC": 0x01, "TAB": 0x0F, "ENTER": 0x1C, "ALT": 0x38, "SPACE": 0x39,
        "SHIFT": 0x2A, "CTRL": 0x1D, "CONTROL": 0x1D, "BACKSPACE": 0x0E,
        "CAPSLOCK": 0x3A,
        "~": 0x29, "`": 0x29,
        "-": 0x0C, "=": 0x0D, "[": 0x1A, "]": 0x1B, "\\": 0x2B,
        ";": 0x27, "'": 0x28, ",": 0x33, ".": 0x34, "/": 0x35,
    }
    for index in range(1, 11):
        codes[f"F{index}"] = 0x3A + index
    codes["F11"] = 0x57
    codes["F12"] = 0x58
    for row, start in (("1234567890", 0x02), ("QWERTYUIOP", 0x10), ("ASDFGHJKL", 0x1E), ("ZXCVBNM", 0x2C)):
        codes.update({letter: start + index for index, letter in enumerate(row)})
    try:
        return codes[key.upper()]
    except KeyError as error:
        raise ValueError(f"unsupported key: {key}") from error


def _virtual_key(key: str) -> int:
    normalized = key.upper()
    named = {"ENTER": 0x0D, "ESC": 0x1B, "SPACE": 0x20, "TAB": 0x09, "ALT": 0x12,
             "SHIFT": 0x10, "CTRL": 0x11, "CONTROL": 0x11, "BACKSPACE": 0x08,
             "CAPSLOCK": 0x14}
    if normalized in named:
        return named[normalized]
    if len(normalized) == 1 and normalized in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        return ord(normalized)
    raise ValueError(f"unsupported key: {key}")

