from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from threading import Condition
from typing import Any

from capture.base import CaptureBackend, Frame
from core.models import Rect


class WindowsGraphicsCapture(CaptureBackend):
    """Capture a window surface even when another window covers it."""

    def __init__(self, timeout: float = 3.0) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows Graphics Capture is only available on Windows")
        from windows_capture import WindowsCapture

        self._capture_type = WindowsCapture
        self._timeout = float(timeout)
        self._condition = Condition()
        self._capture: Any | None = None
        self._control: Any | None = None
        self._hwnd: int | None = None
        self._latest: Any | None = None
        self._sequence = 0
        self._error: Exception | None = None
        self._closed = False
        # Load dwmapi once instead of per frame; the crop path runs on every grab.
        self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        self._dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    def _start(self, hwnd: int) -> None:
        capture = self._capture_type(
            cursor_capture=False,
            draw_border=False,
            secondary_window=False,
            window_hwnd=hwnd,
        )

        @capture.event
        def on_frame_arrived(frame: Any, _control: Any) -> None:
            # The resident stream must never stop itself; only close() ends it.
            try:
                image = frame.convert_to_bgr().frame_buffer.copy()
            except Exception as error:
                with self._condition:
                    self._error = error
                    self._condition.notify_all()
                return
            with self._condition:
                self._latest = image
                self._error = None
                self._sequence += 1
                self._condition.notify_all()

        @capture.event
        def on_closed() -> None:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

        with self._condition:
            self._capture = capture
            self._hwnd = hwnd
            self._latest = None
            self._error = None
            self._closed = False
        try:
            self._control = capture.start_free_threaded()
        except Exception:
            self.close()
            raise

    def capture(self, region: Rect | None = None, hwnd: int | None = None) -> Frame:
        if not hwnd:
            raise ValueError("Windows Graphics Capture requires a window handle")
        if self._capture is None or self._hwnd != hwnd or self._closed:
            self.close()
            self._start(hwnd)
        deadline = time.monotonic() + self._timeout
        with self._condition:
            # A live session that already delivered a frame returns it with zero
            # wait; a static picture never produces a new frame to wait for.
            while self._latest is None and not self._closed and self._error is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            error = self._error
            closed = self._closed
            image = self._latest.copy() if self._latest is not None else None
        if error is not None:
            self.close()
            raise RuntimeError(f"Windows Graphics Capture failed: {error}")
        if closed:
            self.close()
            raise RuntimeError("Windows Graphics Capture closed without a frame")
        if image is None:
            self.close()
            raise RuntimeError("Windows Graphics Capture timed out")
        if region is not None:
            image = self._crop_client(hwnd, image, region)
        return Frame.from_image(image, "wgc")

    def close(self) -> None:
        with self._condition:
            control = self._control
            self._capture = None
            self._control = None
            self._hwnd = None
            self._latest = None
            self._error = None
            self._closed = True
            self._condition.notify_all()
        if control is not None:
            try:
                control.stop()
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _crop_client(self, hwnd: int, image: Any, client: Rect) -> Any:
        bounds = wintypes.RECT()
        result = self._dwmapi.DwmGetWindowAttribute(
            hwnd,
            9,
            ctypes.byref(bounds),
            ctypes.sizeof(bounds),
        )
        if result != 0:
            raise OSError(f"DwmGetWindowAttribute failed with HRESULT 0x{result & 0xFFFFFFFF:08X}")
        left = client.left - bounds.left
        top = client.top - bounds.top
        right = left + client.width
        bottom = top + client.height
        height, width = image.shape[:2]
        if left < 0 or top < 0 or right > width or bottom > height:
            raise RuntimeError(
                f"client crop {left},{top},{right},{bottom} exceeds captured frame {width}x{height}"
            )
        return image[top:bottom, left:right]

