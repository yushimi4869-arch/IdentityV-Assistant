from __future__ import annotations

import sys
import threading
import time
import types
from typing import Any

import numpy as np
import pytest

from capture.wgc_capture import WindowsGraphicsCapture


class FakeFrame:
    def __init__(self, image: np.ndarray) -> None:
        self._image = image

    def convert_to_bgr(self) -> "FakeFrame":
        return self

    @property
    def frame_buffer(self) -> np.ndarray:
        return self._image


class FailingFrame:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def convert_to_bgr(self) -> "FailingFrame":
        raise self._error


class FakeControl:
    def __init__(self, capture: "FakeWindowsCapture") -> None:
        self._capture = capture
        self.stops = 0

    def stop(self) -> None:
        self.stops += 1
        self._capture.stop_count += 1


class FakeWindowsCapture:
    """In-memory stand-in for windows_capture.WindowsCapture (no real window)."""

    instances: list["FakeWindowsCapture"] = []
    auto_frame: np.ndarray | None = None
    start_error: Exception | None = None

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.handlers: dict[str, Any] = {}
        self.control = FakeControl(self)
        self.started = threading.Event()
        self.start_count = 0
        self.stop_count = 0
        type(self).instances.append(self)

    def event(self, handler: Any) -> Any:
        self.handlers[handler.__name__] = handler
        return handler

    def start_free_threaded(self) -> FakeControl:
        self.start_count += 1
        self.started.set()
        if type(self).start_error is not None:
            self.push_error(type(self).start_error)
        elif type(self).auto_frame is not None:
            self.push(type(self).auto_frame)
        return self.control

    def push(self, image: np.ndarray) -> None:
        self.handlers["on_frame_arrived"](FakeFrame(image), self.control)

    def push_error(self, error: Exception) -> None:
        self.handlers["on_frame_arrived"](FailingFrame(error), self.control)

    def notify_closed(self) -> None:
        self.handlers["on_closed"]()


@pytest.fixture
def fake_windows_capture(monkeypatch: pytest.MonkeyPatch) -> type[FakeWindowsCapture]:
    module = types.ModuleType("windows_capture")
    module.WindowsCapture = FakeWindowsCapture  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "windows_capture", module)
    FakeWindowsCapture.instances.clear()
    FakeWindowsCapture.auto_frame = np.zeros((6, 8, 3), dtype=np.uint8)
    FakeWindowsCapture.start_error = None
    yield FakeWindowsCapture
    FakeWindowsCapture.instances.clear()
    FakeWindowsCapture.auto_frame = None
    FakeWindowsCapture.start_error = None


def test_same_window_reuses_one_resident_session(fake_windows_capture: type[FakeWindowsCapture]) -> None:
    capture = WindowsGraphicsCapture()

    first = capture.capture(hwnd=101)

    assert first.source == "wgc"
    assert len(fake_windows_capture.instances) == 1
    session = fake_windows_capture.instances[0]
    assert session.kwargs["window_hwnd"] == 101
    for _ in range(4):
        np.testing.assert_array_equal(capture.capture(hwnd=101).image, first.image)
    assert len(fake_windows_capture.instances) == 1
    assert session.start_count == 1
    assert session.stop_count == 0

    newer = np.full((6, 8, 3), 9, dtype=np.uint8)
    session.push(newer)
    np.testing.assert_array_equal(capture.capture(hwnd=101).image, newer)
    assert session.start_count == 1
    assert session.stop_count == 0


def test_switching_window_stops_the_old_session_before_starting_a_new_one(
    fake_windows_capture: type[FakeWindowsCapture],
) -> None:
    capture = WindowsGraphicsCapture()
    capture.capture(hwnd=11)
    old = fake_windows_capture.instances[0]

    capture.capture(hwnd=22)

    assert old.stop_count == 1
    assert len(fake_windows_capture.instances) == 2
    assert fake_windows_capture.instances[1].kwargs["window_hwnd"] == 22
    assert fake_windows_capture.instances[1].start_count == 1


def test_closed_event_fails_the_current_grab_and_the_next_grab_rebuilds(
    fake_windows_capture: type[FakeWindowsCapture],
) -> None:
    fake_windows_capture.auto_frame = None
    capture = WindowsGraphicsCapture(timeout=1.0)
    outcome: dict[str, Any] = {}

    def grab() -> None:
        try:
            outcome["frame"] = capture.capture(hwnd=777)
        except Exception as error:
            outcome["error"] = error

    worker = threading.Thread(target=grab, daemon=True)
    worker.start()
    deadline = time.monotonic() + 1
    while not fake_windows_capture.instances and time.monotonic() < deadline:
        time.sleep(0.002)
    assert fake_windows_capture.instances
    session = fake_windows_capture.instances[0]
    assert session.started.wait(0.5)
    session.notify_closed()
    worker.join(1.0)

    assert not worker.is_alive()
    assert isinstance(outcome.get("error"), RuntimeError)
    assert "closed without a frame" in str(outcome["error"])
    assert session.stop_count == 1

    restored = np.full((6, 8, 3), 5, dtype=np.uint8)
    fake_windows_capture.auto_frame = restored
    frame = capture.capture(hwnd=777)
    assert len(fake_windows_capture.instances) == 2
    np.testing.assert_array_equal(frame.image, restored)


def test_frame_conversion_error_raises_and_closes_then_recovers(
    fake_windows_capture: type[FakeWindowsCapture],
) -> None:
    fake_windows_capture.start_error = RuntimeError("boom")
    capture = WindowsGraphicsCapture()

    with pytest.raises(RuntimeError, match="failed: boom"):
        capture.capture(hwnd=9)
    assert fake_windows_capture.instances[0].stop_count == 1

    fake_windows_capture.start_error = None
    fake_windows_capture.auto_frame = np.full((6, 8, 3), 3, dtype=np.uint8)
    frame = capture.capture(hwnd=9)
    assert len(fake_windows_capture.instances) == 2
    np.testing.assert_array_equal(frame.image, fake_windows_capture.auto_frame)


def test_close_is_idempotent_and_stops_the_control(fake_windows_capture: type[FakeWindowsCapture]) -> None:
    capture = WindowsGraphicsCapture()
    capture.capture(hwnd=55)
    session = fake_windows_capture.instances[0]

    capture.close()
    capture.close()

    assert session.stop_count == 1
    frame = capture.capture(hwnd=55)
    assert len(fake_windows_capture.instances) == 2
    assert frame.source == "wgc"
    capture.close()

    with pytest.raises(ValueError, match="window handle"):
        capture.capture(hwnd=None)


def test_missing_frames_time_out_and_stop_the_session(
    fake_windows_capture: type[FakeWindowsCapture],
) -> None:
    fake_windows_capture.auto_frame = None
    capture = WindowsGraphicsCapture(timeout=0.1)

    with pytest.raises(RuntimeError, match="timed out"):
        capture.capture(hwnd=1)

    assert fake_windows_capture.instances[0].stop_count == 1
