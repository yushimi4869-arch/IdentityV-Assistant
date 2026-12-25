"""Adapters from the engine's capture/input back ends to IDV-auto's PC contract.

IDV-auto (``idv-auto/core/pc_platform.py``) expects a capture object with
``width/height/fps/grab(copy=True)/close()/stats()`` returning **BGR** frames
sized exactly 1920x1080, and an input object with the ``WindowsInput`` method
surface: ``key_down/key_up/key_tap/tap/down/up/left_click/right_down/right_up/
right_click/move_cursor/move_relative/drag/combo/release_all/ensure_foreground/
sleep_or_wait`` plus ``name``, ``max_contacts`` and ``pending_keys``.

The engine backend supplies different primitives:

* ``CaptureManager.capture(window.client_rect, hwnd) -> Frame`` (BGR, window
  client only) -- no frame-size negotiation, and the engine window may be
  configured at another resolution.
* ``InputController`` in **client coordinates** for ``click`` and in engine
  key names for ``key_down``; the foreground transport is
  ``WindowsSendInput`` whose ``move_mouse``/``client_to_screen`` work in
  **screen coordinates**.

This module converts between the two without touching either side's public
API.  It deliberately hard-fails when the frame is not 1920x1080: IDV-auto's
coordinates and templates are calibrated for that grid and stretching would
silently send every tap to the wrong place (``core/pc_platform.py`` makes the
same choice for ``PC_CLIENT_SIZE``).
"""
from __future__ import annotations

import ctypes
import time
from collections import deque
from typing import Any, Callable

import numpy as np

from core.models import Point
from input.windows_sendinput import ForegroundLostError, WindowsSendInput
from window.base import WindowInfo, WindowManager

EXPECTED_WIDTH = 1920
EXPECTED_HEIGHT = 1080


class JournalAborted(RuntimeError):
    """Raised before the adapter would send input after a stop request."""


class JournalWindowLost(RuntimeError):
    """The configured game window disappeared or became unusable."""


class JournalResolutionError(RuntimeError):
    """A capture frame is not on IDV-auto's 1920x1080 calibration grid."""


def _now() -> float:
    return time.monotonic()


class CaptureAdapter:
    """Expose the engine capture manager as IDV-auto's ``cap`` object."""

    quarantined = False

    def __init__(self, capture: Any, window: WindowManager,
                 expected_size: tuple[int, int] = (EXPECTED_WIDTH, EXPECTED_HEIGHT),
                 should_stop: Callable[[], bool] | None = None) -> None:
        self._capture = capture
        self._window = window
        self.width, self.height = expected_size
        self.hwnd: int | None = None
        self._should_stop = should_stop or (lambda: False)
        self._frames: deque[float] = deque(maxlen=30)
        self._last_ms = 0.0

    @property
    def fps(self) -> float:
        if len(self._frames) < 2:
            return 0.0
        span = self._frames[-1] - self._frames[0]
        return (len(self._frames) - 1) / span if span > 0 else 0.0

    def _check_stop(self) -> None:
        if self._should_stop():
            raise JournalAborted("journal task stopped")

    def grab(self, copy: bool = True):
        """Return one BGR frame, or fail loudly outside the 1920x1080 grid."""
        self._check_stop()
        window = self._window.find_window()
        if window is None:
            raise JournalWindowLost("configured game window was not found")
        if window.is_minimized:
            raise JournalWindowLost("game window is minimized")
        started = _now()
        frame = self._capture.capture(window.client_rect, window.hwnd)
        image = frame.image
        height, width = image.shape[:2]
        if (width, height) != (self.width, self.height):
            raise JournalResolutionError(
                f"journal requires a {self.width}x{self.height} game client, "
                f"captured {width}x{height}; set the game/window resolution to "
                f"1920x1080 (IDV-auto coordinates are calibrated for it)")
        if image.ndim == 2:
            image = np.repeat(image[:, :, None], 3, axis=2)
        elif image.shape[2] == 4:
            image = image[:, :, :3]
        if copy:
            image = image.copy()
        if not image.flags.c_contiguous:
            image = np.ascontiguousarray(image)
        self.hwnd = window.hwnd
        self._last_ms = (_now() - started) * 1000.0
        self._frames.append(_now())
        return image

    def close(self) -> bool:
        # The engine owns the capture session for all tasks; never close it here.
        return True

    def stats(self) -> dict[str, Any]:
        return {"avg_ms": round(self._last_ms, 2), "fps": round(self.fps, 1),
                "backend": getattr(self._capture, "backend_name", "engine")}


def _foreground_hwnd() -> int:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    return int(user32.GetForegroundWindow() or 0)


_KEY_ALIASES = {
    "~": "`", "grave": "`", "backtick": "`",
    "escape": "esc", "return": "enter", "control": "ctrl",
    "lshift": "shift", "rshift": "shift",
}


class InputAdapter:
    """Expose the engine ``InputController`` as IDV-auto's PC ``WindowsInput``."""

    name = "engine-sendinput"
    max_contacts = 1

    def __init__(self, controller: Any, window: WindowManager,
                 should_stop: Callable[[], bool] | None = None,
                 foreground_provider: Callable[[], int] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 guard: dict[str, Any] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.controller = controller
        self._window = window
        self._should_stop = should_stop or (lambda: False)
        self._foreground = foreground_provider or _foreground_hwnd
        self._sleep = sleep
        self._guard = dict(guard or {"enabled": True, "attempts": 4, "wait_sec": 0.35, "restore_window": True})
        self._log = log
        self.last_recenter_method = "none"

    # ---------------- plumbing ----------------
    def _check_stop(self) -> None:
        if self._should_stop():
            raise JournalAborted("journal task stopped")

    def _window_info(self) -> WindowInfo:
        window = self._window.find_window()
        if window is None:
            raise JournalWindowLost("configured game window was not found")
        return window

    def _backend(self) -> Any:
        """Return a screen-coordinate backend, recreating it if the hwnd moved."""
        window = self._window_info()
        backend = self.controller.backend
        current = getattr(backend, "_expected_hwnd", None)
        if not hasattr(backend, "client_to_screen") or not hasattr(backend, "move_relative"):
            backend = WindowsSendInput(window.hwnd)
            self.controller.backend = backend
        elif current is not None and current != window.hwnd:
            backend = WindowsSendInput(window.hwnd)
            self.controller.backend = backend
        return backend

    def _to_screen(self, x: float, y: float) -> Point:
        px, py = int(round(float(x))), int(round(float(y)))
        if not (0 <= px < EXPECTED_WIDTH and 0 <= py < EXPECTED_HEIGHT):
            raise ValueError(
                f"IDV-auto client coordinate out of range: {(px, py)} "
                f"(must be inside {EXPECTED_WIDTH}x{EXPECTED_HEIGHT})")
        return self._backend().client_to_screen(Point(px, py))

    @staticmethod
    def map_key(key: str) -> str:
        normalized = str(key).strip().lower()
        return _KEY_ALIASES.get(normalized, normalized)

    def _hold(self, key: str, hold_ms: float) -> None:
        self.controller.key_down(key)
        try:
            self._sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.controller.key_up(key)

    # ---------------- keyboard ----------------
    def key_down(self, key: str) -> None:
        self._check_stop()
        self.controller.key_down(self.map_key(key))

    def key_up(self, key: str) -> None:
        # Must stay callable after a stop/foreground loss so cleanup can finish.
        self.controller.key_up(self.map_key(key))

    def key_tap(self, key: str, hold_ms: float = 90, human: bool = True) -> None:
        self._check_stop()
        self._hold(self.map_key(key), hold_ms)

    hold = key_tap

    def combo(self, keys, hold_ms: float = 100, human: bool = True) -> None:
        self._check_stop()
        pressed: list[str] = []
        try:
            for key in keys:
                mapped = self.map_key(key)
                self.controller.key_down(mapped)
                pressed.append(mapped)
            self._sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            for key in reversed(pressed):
                self.controller.key_up(key)

    @property
    def pending_keys(self) -> set[str]:
        return set(self.controller.pressed_keys)

    # ---------------- mouse ----------------
    def tap(self, x: float, y: float, hold_ms: float = 70, human: bool = True) -> None:
        self._check_stop()
        self._backend().move_mouse(self._to_screen(x, y))
        self.controller.mouse_down("left")
        try:
            self._sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.controller.mouse_up("left")
        self.park_cursor()

    click = tap

    def down(self, x: float, y: float, human: bool = True) -> None:
        self._check_stop()
        self._backend().move_mouse(self._to_screen(x, y))
        self.controller.mouse_down("left")

    def up(self) -> None:
        self.controller.mouse_up("left")

    def left_click(self, hold_ms: float = 70) -> None:
        """Stationary left click (PC 3D lock-cursor attack); never moves the mouse."""
        self._check_stop()
        self.controller.mouse_down("left")
        try:
            self._sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.controller.mouse_up("left")

    def right_down(self, x: float | None = None, y: float | None = None,
                   human: bool = False) -> None:
        self._check_stop()
        if x is not None and y is not None:
            self._backend().move_mouse(self._to_screen(x, y))
        self.controller.mouse_down("right")

    def right_up(self) -> None:
        self.controller.mouse_up("right")

    def mouse_click(self, button: str = "right", x: float | None = None,
                    y: float | None = None, hold_ms: float = 70) -> bool:
        """Click any supported mouse button; keeps the right-click path identical."""
        self._check_stop()
        if button not in ("left", "right", "middle", "x1", "x2"):
            raise ValueError(f"unsupported mouse button: {button}")
        if x is not None and y is not None:
            self._backend().move_mouse(self._to_screen(x, y))
        self.controller.mouse_down(button)
        try:
            self._sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.controller.mouse_up(button)
        if x is not None and y is not None:
            self.park_cursor()
        return True

    def right_click(self, x: float | None = None, y: float | None = None,
                    hold_ms: float = 70) -> None:
        self.mouse_click("right", x, y, hold_ms)

    @property
    def touch_pending(self) -> bool:
        return bool(self.controller.mouse_buttons_down)

    def move_cursor(self, x: float, y: float, human: bool = False) -> None:
        self._check_stop()
        self._backend().move_mouse(self._to_screen(x, y))

    def move_relative(self, dx: float, dy: float) -> None:
        self._check_stop()
        backend = self._backend()
        backend.move_relative(int(round(dx)), int(round(dy)))

    def recenter_cursor(self, allow_synthetic: bool = False) -> bool:
        """b59: return the cursor to the client centre (child-session safe).

        ``allow_synthetic`` controls whether the SendInput absolute fallback may
        be used.  UI taps/drags enable it (cursor moves while a panel/map is
        open); after-turn recentring leaves it off so a large synthetic delta
        cannot cancel the turn that was just issued.
        """
        cfg: dict[str, Any] = {}
        try:
            import sys
            mod = sys.modules.get("idv_auto.config")
            if mod is not None and hasattr(mod, "PC_MOTION"):
                cfg = dict(getattr(mod, "PC_MOTION", {}) or {})
            else:
                import config  # fallback for standalone tests with IDV-auto on sys.path
                if hasattr(config, "PC_MOTION"):
                    cfg = dict(getattr(config, "PC_MOTION", {}) or {})
        except Exception:
            cfg = {}
        park_enabled = bool(cfg.get("cursor_park_enabled", False))
        recenter_enabled = bool(cfg.get("cursor_recenter_enabled", False))
        if not (park_enabled or recenter_enabled):
            self.last_recenter_method = "disabled"
            return False
        cx = float(cfg.get("cursor_park_x", EXPECTED_WIDTH / 2.0))
        cy = float(cfg.get("cursor_park_y", EXPECTED_HEIGHT / 2.0))
        try:
            point = self._to_screen(cx, cy)
            backend = self._backend()
            if park_enabled:
                warp = getattr(backend, "warp_mouse", None)
                if callable(warp) and bool(warp(point)):
                    self.last_recenter_method = "setcursorpos"
                    return True
            if recenter_enabled:
                fn = getattr(backend, "recenter_cursor", None)
                if callable(fn):
                    allow = allow_synthetic and bool(
                        cfg.get("cursor_recenter_allow_sendinput_fallback", True))
                    method = str(fn(point, allow_synthetic=allow) or "failed")
                    self.last_recenter_method = method
                    return method != "failed"
                warp = getattr(backend, "warp_mouse", None)
                if callable(warp) and bool(warp(point)):
                    self.last_recenter_method = "setcursorpos"
                    return True
        except Exception:
            pass
        self.last_recenter_method = "failed"
        return False

    def park_cursor(self) -> bool:
        """b55/b59: silently move the OS cursor back to the game client centre.

        SetCursorPos does not synthesise raw mouse deltas, so this stops the
        cursor-offset camera drift without turning the view.  In the child RDP
        session SetCursorPos is denied, so b59 falls back to a temporary
        ClipCursor snap and (for UI taps only) a SendInput absolute move.
        Failures are swallowed (the caller only logs them for diagnosis).
        """
        return self.recenter_cursor(allow_synthetic=True)

    def drag(self, start: tuple[float, float], end: tuple[float, float],
             total_ms: float | None = None, human: bool = True) -> None:
        """Simple left-button drag; IDV-auto uses it only on legacy UI paths."""
        self._check_stop()
        backend = self._backend()
        backend.move_mouse(self._to_screen(*start))
        self.controller.mouse_down("left")
        try:
            steps = 8
            sleep_s = max(0.0, float(total_ms or 0)) / 1000.0 / steps
            x0, y0 = start
            x1, y1 = end
            for index in range(1, steps + 1):
                self._check_stop()
                if sleep_s:
                    self._sleep(sleep_s)
                backend.move_mouse(self._to_screen(
                    x0 + (x1 - x0) * index / steps,
                    y0 + (y1 - y0) * index / steps))
        finally:
            self.controller.mouse_up("left")
        self.park_cursor()

    def sleep_or_wait(self, seconds: float) -> None:
        self._sleep(max(0.0, float(seconds)))

    # ---------------- foreground ----------------
    def ensure_foreground(self, log: Callable[[str], None] | None = None) -> bool:
        """Match IDV-auto ``WindowsInput.ensure_foreground`` semantics."""
        if self._should_stop():
            raise JournalAborted("journal task stopped")
        window = self._window_info()
        emit = log or self._log
        if self._foreground() == window.hwnd:
            return True
        if not self._guard.get("enabled", True):
            raise ForegroundLostError("目标游戏窗口不在前台，已阻止按下/移动输入")
        attempts = max(1, int(self._guard.get("attempts", 4) or 4))
        wait_s = max(0.0, float(self._guard.get("wait_sec", 0.35) or 0.35))
        for index in range(attempts):
            if self._should_stop():
                raise JournalAborted("journal task stopped")
            if not self._guard.get("restore_window", True):
                break
            try:
                self._window.bring_to_front()
            except Exception:
                pass
            self._sleep(wait_s)
            if self._should_stop():
                raise JournalAborted("journal task stopped")
            if self._foreground() == window.hwnd:
                if emit:
                    emit(f"[前台守护] 目标窗口失焦 → 已切回前台（第 {index + 1}/{attempts} 次）")
                return True
        raise ForegroundLostError(
            f"目标游戏窗口不在前台；已尝试 {attempts} 次切回，仍失败")

    def release_all(self) -> None:
        """Idempotent and safe after cancellation; never checks the stop flag."""
        self.controller.release_all()

    def close(self) -> None:
        self.release_all()

    # ---------------- diagnostics ----------------
    def held(self) -> set[str]:
        return set(self.controller.pressed_keys)
