from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import replace
from ctypes import wintypes
from pathlib import Path
from time import monotonic
from typing import Any

from config.schema import WindowConfig
from core.models import Rect
from window.base import WindowInfo, WindowManager
from window.automation import WindowStyleController


_window_enum_proc = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.LPARAM,
)


class WindowsWindowManager(WindowManager):
    """Win32 implementation using only visible top-level windows."""

    # Assistant top-level windows share this title prefix (main window, live log).
    _OWN_WINDOW_TITLES = ("Identity V Assistant",)

    def __init__(self, config: WindowConfig) -> None:
        self.config = config
        self._window: WindowInfo | None = None
        self._user32: Any | None = None
        self._kernel32: Any | None = None
        self._style_controller = WindowStyleController()
        self._last_scan_at = float("-inf")
        self._scan_config = None
        self._response_cache: dict[int, tuple[int, float, bool]] = {}
        if sys.platform == "win32":
            self._configure_winapi()

    def _configure_winapi(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32, kernel32 = self._user32, self._kernel32

        user32.EnumWindows.argtypes = [_window_enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetClientRect.restype = wintypes.BOOL
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.SwitchToThisWindow.restype = None
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_size_t

        get_dpi = getattr(user32, "GetDpiForWindow", None)
        if get_dpi:
            get_dpi.argtypes = [wintypes.HWND]
            get_dpi.restype = wintypes.UINT
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_context:
            set_context.argtypes = [ctypes.c_void_p]
            set_context.restype = wintypes.BOOL

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

    def find_window(self) -> WindowInfo | None:
        if sys.platform != "win32" or self._user32 is None:
            return None
        user32 = self._user32
        now = monotonic()
        configured = (tuple(self.config.title_contains), tuple(self.config.class_names), tuple(self.config.process_names))
        if configured == self._scan_config and now - self._last_scan_at < 1:
            cached = self._window
            if cached is None:
                return None
            if user32.IsWindow(cached.hwnd) and user32.IsWindowVisible(cached.hwnd):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(cached.hwnd, ctypes.byref(pid))
                if pid.value == cached.process_id:
                    rect = self._client_rect(cached.hwnd)
                    if rect is not None and rect.width > 0 and rect.height > 0:
                        self._window = replace(
                            cached,
                            client_rect=rect,
                            dpi_scale=self._dpi_scale(cached.hwnd),
                            is_minimized=bool(user32.IsIconic(cached.hwnd)),
                            is_foreground=user32.GetForegroundWindow() == cached.hwnd,
                            is_responding=self._is_responding(cached.hwnd, pid.value),
                        )
                        return self._window
            self._response_cache.pop(cached.hwnd, None)
        self._last_scan_at = now
        self._scan_config = configured
        self._response_cache = {
            hwnd: observed for hwnd, observed in self._response_cache.items() if now - observed[1] < 1
        }
        self._enable_dpi_awareness()
        matches: list[WindowInfo] = []

        @_window_enum_proc
        def callback(hwnd: int, _: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            title_buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
            class_buffer = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buffer, len(class_buffer))
            title, class_name = title_buffer.value, class_buffer.value
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            process_name = self._process_name(pid.value)
            reasons = self._match_reasons(title, class_name, process_name)
            if not self._is_configured_match(reasons):
                return True
            rect = self._client_rect(hwnd)
            if rect is not None and rect.width > 0 and rect.height > 0:
                matches.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        class_name=class_name,
                        process_id=pid.value,
                        client_rect=rect,
                        dpi_scale=self._dpi_scale(hwnd),
                        process_name=process_name,
                        is_minimized=bool(user32.IsIconic(hwnd)),
                        is_foreground=user32.GetForegroundWindow() == hwnd,
                        is_responding=self._is_responding(hwnd, pid.value),
                        match_reasons=reasons,
                    )
                )
            return True

        if not user32.EnumWindows(callback, 0):
            self._window = None
            return None
        matches.sort(key=self._window_rank)
        self._window = matches[0] if matches else None
        return self._window

    def _match_reasons(self, title: str, class_name: str, process_name: str) -> tuple[str, ...]:
        reasons: list[str] = []
        if any(needle.casefold() in title.casefold() for needle in self.config.title_contains):
            reasons.append("title")
        if self.config.class_names and class_name.casefold() in {
            name.casefold() for name in self.config.class_names
        }:
            reasons.append("class")
        if process_name.casefold() in {name.casefold() for name in self.config.process_names}:
            reasons.append("process")
        return tuple(reasons)

    def _is_configured_match(self, reasons: tuple[str, ...]) -> bool:
        if self.config.process_names:
            return "process" in reasons
        return bool(reasons)

    @staticmethod
    def _window_rank(window: WindowInfo) -> tuple[bool, int, bool, int, int]:
        area = window.client_rect.width * window.client_rect.height
        return (
            window.is_minimized,
            -len(window.match_reasons),
            not window.is_foreground,
            -area,
            window.hwnd,
        )

    def _enable_dpi_awareness(self) -> None:
        if self._user32 is None:
            return
        set_context = getattr(self._user32, "SetProcessDpiAwarenessContext", None)
        if set_context:
            try:
                set_context(ctypes.c_void_p(-4))
            except OSError:
                pass

    def _process_name(self, pid: int) -> str:
        if sys.platform != "win32" or self._kernel32 is None:
            return ""
        process = self._kernel32.OpenProcess(0x1000, False, pid)
        if not process:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buffer))
            if self._kernel32.QueryFullProcessImageNameW(
                process,
                0,
                buffer,
                ctypes.byref(length),
            ):
                return Path(buffer.value).name
            return ""
        finally:
            self._kernel32.CloseHandle(process)

    def _client_rect(self, hwnd: int) -> Rect | None:
        if sys.platform != "win32" or self._user32 is None:
            return None
        rect = wintypes.RECT()
        if not self._user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return None
        point = wintypes.POINT(rect.left, rect.top)
        if not self._user32.ClientToScreen(hwnd, ctypes.byref(point)):
            return None
        return Rect(point.x, point.y, rect.right - rect.left, rect.bottom - rect.top)

    def _dpi_scale(self, hwnd: int) -> float:
        if self._user32 is None:
            return 1.0
        get_dpi = getattr(self._user32, "GetDpiForWindow", None)
        return (get_dpi(hwnd) / 96.0) if get_dpi else 1.0

    def get_client_rect(self) -> Rect | None:
        return self._client_rect(self._window.hwnd) if self._window else None

    def is_alive(self) -> bool:
        return bool(self._window and self._user32 and self._user32.IsWindow(self._window.hwnd))

    def current_hwnd(self) -> int | None:
        if not self.is_alive():
            self.find_window()
        return self._window.hwnd if self._window else None

    def is_minimized(self) -> bool:
        return bool(self._window and self._user32 and self._user32.IsIconic(self._window.hwnd))

    def is_responding(self) -> bool:
        return bool(self._window and self._is_responding(self._window.hwnd))

    def _is_responding(self, hwnd: int, process_id: int | None = None) -> bool:
        if self._user32 is None:
            return False
        if process_id is None:
            pid = wintypes.DWORD()
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            process_id = pid.value
        now = monotonic()
        cached = self._response_cache.get(hwnd)
        if cached is not None and cached[0] == process_id and now - cached[1] < 1:
            return cached[2]
        result = ctypes.c_size_t()
        responding = bool(
            self._user32.SendMessageTimeoutW(
                hwnd,
                0,
                0,
                0,
                0x0001 | 0x0002,
                250,
                ctypes.byref(result),
            )
        )
        self._response_cache[hwnd] = (process_id, now, responding)
        return responding

    def _window_title(self, hwnd: int) -> str:
        user32 = self._user32
        if not user32:
            return ""
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value

    def _is_own_window(self, hwnd: int) -> bool:
        try:
            title = self._window_title(hwnd)
        except Exception:
            return False
        return any(title.startswith(prefix) for prefix in self._OWN_WINDOW_TITLES)

    def bring_to_front(self) -> None:
        """Restore and activate the game window, with the standard Win32 fallbacks.

        ``SetForegroundWindow`` is refused when the caller is a background
        process (the engine runs under the shell).  The AttachThreadInput dance
        temporarily shares the foreground thread's input state, which is the
        documented way for a background helper to activate its target.  If even
        that is refused, ``SwitchToThisWindow`` is the last-resort legacy path.
        """
        if not (self._window and self._user32):
            return
        user32 = self._user32
        hwnd = self._window.hwnd
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)      # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        if user32.SetForegroundWindow(hwnd):
            return

        foreground = user32.GetForegroundWindow()
        minimized_own: list[int] = []
        try:
            if foreground and foreground != hwnd:
                # A child-session shell may leave several console/terminal windows
                # stacked above the game.  Minimize the foreground blockers in a
                # short loop instead of only the first one; SetForegroundWindow is
                # refused while any of them owns the foreground lock.
                #
                # D006: the assistant's own window is put aside only once and is
                # restored without activation right afterwards.  Leaving it
                # minimized pushed its rect to (-32000, -32000) and broke every
                # UIA rectangle the shell matched by screen coordinates.
                restore_own = bool(
                    getattr(getattr(self, "config", None), "focus_restore_own_windows", True)
                )
                for _ in range(8):
                    own = restore_own and self._is_own_window(foreground)
                    try:
                        user32.ShowWindow(foreground, 6)  # SW_MINIMIZE
                    except Exception:
                        break
                    if own:
                        minimized_own.append(foreground)
                        break
                    foreground = user32.GetForegroundWindow()
                    if not foreground or foreground == hwnd:
                        break
                self._restore_own_windows(minimized_own)
                if user32.SetForegroundWindow(hwnd):
                    return
            current_thread = (
                int(self._kernel32.GetCurrentThreadId()) if self._kernel32 else 0
            )
            foreground_thread = 0
            if foreground:
                foreground_thread = int(
                    user32.GetWindowThreadProcessId(foreground, None) or 0
                )
            attached = False
            if current_thread and foreground_thread and current_thread != foreground_thread:
                attached = bool(
                    user32.AttachThreadInput(current_thread, foreground_thread, True)
                )
            try:
                if user32.SetForegroundWindow(hwnd):
                    return
            finally:
                if attached:
                    user32.AttachThreadInput(current_thread, foreground_thread, False)
            user32.SwitchToThisWindow(hwnd, True)
        finally:
            self._restore_own_windows(minimized_own)

    def _restore_own_windows(self, hwnds: list[int]) -> None:
        if not hwnds or not self._user32:
            return
        for hwnd in hwnds:
            try:
                self._user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
            except Exception:
                pass
        hwnds.clear()

    def apply_automation_style(self, always_on_top: bool | None = None) -> bool:
        hwnd = self.current_hwnd()
        if not hwnd:
            return False
        topmost = self.config.always_on_top if always_on_top is None else always_on_top
        resolution = self.config.resolution
        position = self.config.position
        borderless = self.config.borderless_layout
        # Mirror launcher.rs::effective_window_geometry inside the 1920x1080
        # desktop clone: a framed 1920x1080 window clamps to 1920x1061@(8,31)
        # and races settle_game_window, which leaves dwrg.exe spinning in 3D.
        if (
            os.environ.get("IVA_IN_CHILD_SESSION") == "1"
            and os.environ.get("IVA_CHILD_SESSION_FORCE_BORDERLESS", "1") != "0"
        ):
            resolution = "1920x1080"
            position = "top_left"
            borderless = True
        return self._style_controller.apply(
            hwnd,
            resolution,
            position,
            borderless=borderless,
            always_on_top=topmost,
        )

    def restore_automation_style(self) -> bool:
        return self._style_controller.restore()

    def get_dpi_scale(self) -> float:
        return self._dpi_scale(self._window.hwnd) if self._window else 1.0


