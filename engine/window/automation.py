"""Reversible automation window layout using ordinary Win32 window APIs."""

import ctypes
import logging
import time
from dataclasses import dataclass


logger = logging.getLogger(__name__)

# Windows rejects window changes aimed at a process with a higher integrity
# level, and it does so inconsistently: ``SetWindowLong`` silently returns 0
# while ``SetWindowPos`` raises ``pywintypes.error: (5, 'SetWindowPos', ...)``.
# A game that ships a ``requireAdministrator`` manifest (第五人格's dwrg.exe does)
# therefore ignores every borderless/geometry request coming from an unelevated
# helper. Repeating that warning on every heartbeat produced >23k log lines in a
# single session, so refusals are reported once per window per minute and the
# layout keeps working whenever the requested state is already in place.
_WARNING_INTERVAL_SECONDS = 60.0
_last_warnings: dict[str, float] = {}

_SWP_ASYNCWINDOWPOS = 0x4000
_TOKEN_QUERY = 0x0008
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_INTEGRITY_LEVEL = 25


def _rate_limited(key: str) -> bool:
    """Return True when this key may log again, and remember the attempt."""

    now = time.monotonic()
    previous = _last_warnings.get(key)
    if previous is not None and now - previous < _WARNING_INTERVAL_SECONDS:
        return False
    _last_warnings[key] = now
    return True


def _is_access_denied(error: BaseException) -> bool:
    """Access denied is the only refusal worth retrying with other flags."""

    if getattr(error, "winerror", None) == 5:
        return True
    text = str(error)
    return "Access is denied" in text or "拒绝访问" in text


def _integrity_level(pid: int | None = None) -> str:
    """Describe a token's integrity SID (0x2000 medium, 0x3000 high, 0x4000 system)."""

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        # A truncated 64-bit pseudo handle made every self-report read
        # "unreadable(err=6)", so pin every signature involved.
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)
        ]
        advapi32.OpenProcessToken.restype = ctypes.c_int
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        advapi32.GetTokenInformation.restype = ctypes.c_int
        if pid is None:
            process = kernel32.GetCurrentProcess()
            owns_process = False
        else:
            process = kernel32.OpenProcess(
                _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not process:
                return f"unreadable(err={ctypes.get_last_error()})"
            owns_process = True
        token = ctypes.c_void_p()
        try:
            if not advapi32.OpenProcessToken(
                process, _TOKEN_QUERY, ctypes.byref(token)
            ):
                return f"unreadable(err={ctypes.get_last_error()})"
            size = ctypes.c_ulong(0)
            advapi32.GetTokenInformation(
                token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size)
            )
            if not size.value:
                return "unknown"
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                token, _TOKEN_INTEGRITY_LEVEL, buffer, size.value, ctypes.byref(size)
            ):
                return "unknown"
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            if not sid:
                return "unknown"
            count = ctypes.cast(
                ctypes.c_void_p(sid), ctypes.POINTER(ctypes.c_ubyte)
            )[1]
            if count < 1:
                return "unknown"
            last = ctypes.cast(
                ctypes.c_void_p(sid + 8 + (count - 1) * 4),
                ctypes.POINTER(ctypes.c_ulong),
            )[0]
            return hex(last)
        finally:
            if token:
                kernel32.CloseHandle(token)
            if owns_process and process:
                kernel32.CloseHandle(process)
    except Exception:
        return "unknown"


@dataclass(frozen=True)
class _WindowSnapshot:
    hwnd: int
    style: int
    exstyle: int
    rect: tuple[int, int, int, int]


class WindowStyleController:
    """Keep the original window state until it has been restored successfully.

    The optional module arguments provide the same API as pywin32 and permit
    offline tests without opening or changing a real window.
    """

    def __init__(self, *, gui=None, api=None, constants=None):
        self._gui = gui
        self._api = api
        self._constants = constants
        self._snapshot: _WindowSnapshot | None = None
        self._applied: tuple[int, str, str, bool, bool] | None = None

    def _load_modules(self) -> None:
        if self._gui is None:
            import win32gui

            self._gui = win32gui
        if self._api is None:
            import win32api

            self._api = win32api
        if self._constants is None:
            import win32con

            self._constants = win32con

    def _set_window_pos(self, hwnd, insert_after, left, top, width, height, flags) -> bool:
        """Call SetWindowPos, retrying the flag variants Windows does allow.

        ``SWP_FRAMECHANGED`` and a synchronous call both need the target window's
        thread to cooperate. When the first attempt is refused, an asynchronous
        request and a frame-less move are tried before giving up; anything that
        is not an access-denied failure keeps propagating so real bugs stay loud.
        """

        gui, c = self._gui, self._constants
        attempts: list[int] = [flags]
        asynchronous = getattr(c, "SWP_ASYNCWINDOWPOS", _SWP_ASYNCWINDOWPOS)
        attempts.append(flags | asynchronous)
        without_frame = flags & ~c.SWP_FRAMECHANGED
        if without_frame not in attempts:
            attempts.append(without_frame)
        for attempt in attempts:
            try:
                gui.SetWindowPos(hwnd, insert_after, left, top, width, height, attempt)
                return True
            except Exception as error:
                if not _is_access_denied(error):
                    raise
                last_error = error
        self._report_blocked(hwnd, "move", last_error)
        return False

    def _report_blocked(self, hwnd, purpose: str, error=None) -> None:
        """Log one actionable refusal report instead of a traceback per beat."""

        if not _rate_limited(f"blocked:{purpose}:{hwnd}"):
            return
        gui, c = self._gui, self._constants
        process_id = None
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetWindowThreadProcessId.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)
            ]
            user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
            owner = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(owner))
            process_id = int(owner.value) or None
        except Exception:
            process_id = None
        try:
            style = gui.GetWindowLong(hwnd, c.GWL_STYLE)
            exstyle = gui.GetWindowLong(hwnd, c.GWL_EXSTYLE)
        except Exception:
            style = exstyle = None
        logger.warning(
            "Windows refused to %s the game window (hwnd=%s, %s): self integrity=%s, "
            "target pid=%s integrity=%s, style=%s, exstyle=%s. The game runs with a "
            "higher integrity level than this helper, so only the game's own launch "
            "arguments can shape its window.",
            purpose, hwnd, error,
            _integrity_level(), process_id,
            _integrity_level(process_id) if process_id else "unknown",
            hex(style) if isinstance(style, int) else style,
            hex(exstyle) if isinstance(exstyle, int) else exstyle,
        )

    def apply(self, hwnd: int, resolution: str, position: str, borderless: bool = True,
              always_on_top: bool = True) -> bool:
        """Apply the requested client size, optionally raising and framing the window.

        ``borderless=True`` removes the frame and edge styles. ``False`` keeps
        the original frame untouched and only resizes and positions the client
        area while the task runs. ``always_on_top=False`` skips HWND_TOPMOST and
        uses HWND_NOTOPMOST once so an earlier raise is revoked.
        """
        try:
            if resolution.strip().lower() in {"auto", "native", "detect"}:
                # "auto" keeps whatever client size the game chose (windowed or
                # maximized). The login pipeline maps its 1920x1080 reference grid
                # onto the measured client rect, so no resize is required.
                return True
            width, height = (int(value) for value in resolution.split("x"))
            if width <= 0 or height <= 0 or position not in {
                "center", "unrestricted", "top_left", "top_right", "bottom_left", "bottom_right"
            }:
                return False
            self._load_modules()
            gui, api, c = self._gui, self._api, self._constants
            if not gui.IsWindow(hwnd):
                return False
            if self._snapshot is not None and self._snapshot.hwnd != hwnd:
                if not self.restore():
                    return False
            if self._applied is not None and self._applied[3] != borderless:
                if not self.restore():
                    return False
            key = (hwnd, resolution, position, borderless, always_on_top)
            if self._applied == key and not gui.IsIconic(hwnd):
                return True
            if self._snapshot is None:
                self._snapshot = _WindowSnapshot(
                    hwnd,
                    gui.GetWindowLong(hwnd, c.GWL_STYLE),
                    gui.GetWindowLong(hwnd, c.GWL_EXSTYLE),
                    tuple(gui.GetWindowRect(hwnd)),
                )
            self._applied = None
            snapshot = self._snapshot
            if gui.IsIconic(hwnd) or gui.GetWindowLong(hwnd, c.GWL_STYLE) & c.WS_MAXIMIZE:
                gui.ShowWindow(hwnd, c.SW_RESTORE)

            frame_mask = (
                c.WS_CAPTION | c.WS_THICKFRAME | c.WS_BORDER | c.WS_MAXIMIZEBOX
                | c.WS_MINIMIZE | c.WS_MAXIMIZE
            )
            edge_mask = (
                c.WS_EX_CLIENTEDGE | c.WS_EX_WINDOWEDGE | c.WS_EX_DLGMODALFRAME
                | c.WS_EX_STATICEDGE
            )
            if borderless:
                current_style = gui.GetWindowLong(hwnd, c.GWL_STYLE)
                current_exstyle = gui.GetWindowLong(hwnd, c.GWL_EXSTYLE)
                if current_style & frame_mask or current_exstyle & edge_mask:
                    gui.SetWindowLong(hwnd, c.GWL_STYLE, snapshot.style & ~frame_mask)
                    gui.SetWindowLong(hwnd, c.GWL_EXSTYLE, snapshot.exstyle & ~edge_mask)
                    # Commit the frame change before measuring its actual client area.
                    # A refusal here is not fatal: the geometry below is measured from
                    # whatever styles the window really kept.
                    try:
                        gui.SetWindowPos(
                            hwnd, 0, 0, 0, 0, 0,
                            c.SWP_FRAMECHANGED | c.SWP_NOMOVE | c.SWP_NOSIZE
                            | c.SWP_NOZORDER | c.SWP_NOACTIVATE,
                        )
                    except Exception as error:
                        if not _is_access_denied(error):
                            raise
                        self._report_blocked(hwnd, "restyle", error)
            left, top, right, bottom = gui.GetWindowRect(hwnd)
            client_left, client_top, client_right, client_bottom = gui.GetClientRect(hwnd)
            client_width = client_right - client_left
            client_height = client_bottom - client_top
            # A game launched with -popupwindow reaches us already at the exact
            # client size. Never resize such a window: some games restore a
            # caption in response to a redundant SetWindowPos, which shrinks the
            # client area by the title-bar height (observed as 1920x1061).
            if not borderless and (client_width, client_height) == (width, height):
                if position != "unrestricted":
                    outer_width, outer_height = right - left, bottom - top
                    work_left, work_top, work_right, work_bottom = api.GetMonitorInfo(
                        api.MonitorFromWindow(hwnd, c.MONITOR_DEFAULTTONEAREST)
                    )["Work"]
                    max_left = max(work_left, work_right - outer_width)
                    max_top = max(work_top, work_bottom - outer_height)
                    if position == "center":
                        left = (work_left + work_right - outer_width) // 2
                        top = (work_top + work_bottom - outer_height) // 2
                    elif position != "unrestricted":
                        left = max_left if position.endswith("right") else work_left
                        top = max_top if position.startswith("bottom") else work_top
                    left = max(work_left, min(left, max_left))
                    top = max(work_top, min(top, max_top))
                    if not self._set_window_pos(
                        hwnd,
                        c.HWND_TOPMOST if always_on_top else c.HWND_NOTOPMOST,
                        left, top, outer_width, outer_height,
                        c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW,
                    ):
                        return False
                elif always_on_top or bool(gui.GetWindowLong(hwnd, c.GWL_EXSTYLE) & c.WS_EX_TOPMOST):
                    if not self._set_window_pos(
                        hwnd,
                        c.HWND_TOPMOST if always_on_top else c.HWND_NOTOPMOST,
                        0, 0, 0, 0,
                        c.SWP_NOMOVE | c.SWP_NOSIZE | c.SWP_NOACTIVATE,
                    ):
                        return False
                try:
                    gui.SetForegroundWindow(hwnd)
                except Exception:
                    logger.debug("Windows declined foreground activation for %s", hwnd, exc_info=True)
                self._applied = key
                return True
            outer_width = width + (right - left) - client_width
            outer_height = height + (bottom - top) - client_height
            monitor = api.MonitorFromWindow(hwnd, c.MONITOR_DEFAULTTONEAREST)
            work_left, work_top, work_right, work_bottom = api.GetMonitorInfo(monitor)["Work"]
            work_width = work_right - work_left
            work_height = work_bottom - work_top
            if (
                not borderless
                and (client_width, client_height) != (width, height)
                and (outer_width > work_width or outer_height > work_height)
            ):
                if _rate_limited(f"oversized_framed:{hwnd}"):
                    style = gui.GetWindowLong(hwnd, c.GWL_STYLE)
                    exstyle = gui.GetWindowLong(hwnd, c.GWL_EXSTYLE)
                    logger.warning(
                        "Skipping framed resize %sx%s (outer %sx%s > work %sx%s, "
                        "client=%sx%s, style=%s, exstyle=%s); borderless mode is required",
                        width, height, outer_width, outer_height, work_width, work_height,
                        client_width, client_height, hex(style), hex(exstyle),
                    )
                return False
            orig_left, orig_top = left, top
            max_left = max(work_left, work_right - outer_width)
            max_top = max(work_top, work_bottom - outer_height)
            if position == "center":
                left = (work_left + work_right - outer_width) // 2
                top = (work_top + work_bottom - outer_height) // 2
            elif position != "unrestricted":
                left = max_left if position.endswith("right") else work_left
                top = max_top if position.startswith("bottom") else work_top
            if position != "unrestricted":
                left = max(work_left, min(left, max_left))
                top = max(work_top, min(top, max_top))
            topmost = bool(gui.GetWindowLong(hwnd, c.GWL_EXSTYLE) & c.WS_EX_TOPMOST)
            already_placed = (
                (client_width, client_height) == (width, height)
                and (right - orig_left, bottom - orig_top) == (outer_width, outer_height)
                and topmost == bool(always_on_top)
            )
            if position != "unrestricted" and already_placed:
                already_placed = (left, top) == (tuple(gui.GetWindowRect(hwnd))[0:2])
            if already_placed:
                # Nothing to change; asking Windows again is what some games answer
                # by restoring a caption, and it is refused across integrity levels.
                self._applied = key
                return True
            insert_after = c.HWND_TOPMOST if always_on_top else c.HWND_NOTOPMOST
            if not self._set_window_pos(
                hwnd, insert_after, left, top, outer_width, outer_height,
                c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW,
            ):
                return False
            # The first SetWindowPos can land one frame short when Windows
            # re-applies a caption after the style change. Correct against the
            # measured client area instead of trusting the initial border delta.
            for _ in range(3):
                client_left, client_top, client_right, client_bottom = gui.GetClientRect(hwnd)
                client_width = client_right - client_left
                client_height = client_bottom - client_top
                if (client_width, client_height) == (width, height):
                    break
                left, top, right, bottom = gui.GetWindowRect(hwnd)
                outer_width = max(1, (right - left) + (width - client_width))
                outer_height = max(1, (bottom - top) + (height - client_height))
                if not self._set_window_pos(
                    hwnd, insert_after, left, top, outer_width, outer_height,
                    c.SWP_NOACTIVATE | c.SWP_SHOWWINDOW,
                ):
                    return False
            else:
                if _rate_limited(f"size:{hwnd}"):
                    style = gui.GetWindowLong(hwnd, c.GWL_STYLE)
                    exstyle = gui.GetWindowLong(hwnd, c.GWL_EXSTYLE)
                    rect = tuple(gui.GetWindowRect(hwnd))
                    logger.warning(
                        "Automation layout could not reach %sx%s (actual %sx%s, "
                        "rect=%s, work=%sx%s, borderless=%s, style=%s, exstyle=%s)",
                        width, height, client_width, client_height,
                        rect, work_width, work_height, borderless, hex(style), hex(exstyle),
                    )
                return False
            # Windows can deny foreground permission; the input layer retries it.
            try:
                gui.SetForegroundWindow(hwnd)
            except Exception:
                logger.debug("Windows declined foreground activation for %s", hwnd, exc_info=True)
            self._applied = key
            return True
        except Exception:
            if _rate_limited("apply"):
                logger.warning("Could not apply automation window layout", exc_info=True)
            return False

    def restore(self) -> bool:
        """Restore the saved style, extended style, rectangle and topmost state."""
        snapshot = self._snapshot
        if snapshot is None:
            return True
        self._applied = None
        try:
            self._load_modules()
            gui, c = self._gui, self._constants
            if not gui.IsWindow(snapshot.hwnd):
                # A destroyed window has no remaining state to restore.
                self._snapshot = None
                return True
            gui.SetWindowLong(snapshot.hwnd, c.GWL_STYLE, snapshot.style)
            gui.SetWindowLong(snapshot.hwnd, c.GWL_EXSTYLE, snapshot.exstyle)
            left, top, right, bottom = snapshot.rect
            insert_after = c.HWND_TOPMOST if snapshot.exstyle & c.WS_EX_TOPMOST else c.HWND_NOTOPMOST
            if not self._set_window_pos(
                snapshot.hwnd, insert_after, left, top, right - left, bottom - top,
                c.SWP_FRAMECHANGED | c.SWP_NOACTIVATE,
            ):
                return False
        except Exception:
            if _rate_limited("restore"):
                logger.warning("Could not restore automation window layout", exc_info=True)
            return False
        self._snapshot = None
        return True
