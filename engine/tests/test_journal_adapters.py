import numpy as np
import pytest

from app.journal_adapters import (
    CaptureAdapter,
    InputAdapter,
    JournalAborted,
    JournalResolutionError,
    JournalWindowLost,
)
from capture.base import Frame
from core.models import Point, Rect
from input.windows_sendinput import ForegroundLostError
from window.base import WindowInfo


def make_window(*, hwnd: int = 42, minimized: bool = False) -> WindowInfo:
    return WindowInfo(
        hwnd=hwnd, title="第五人格", class_name="UnityHWND", process_id=123,
        client_rect=Rect(0, 0, 1920, 1080), dpi_scale=1.0,
        process_name="dwrg.exe", is_minimized=minimized, is_foreground=True,
    )


class FakeWindowManager:
    def __init__(self, window: WindowInfo | None = None) -> None:
        self.window = window
        self.front_calls = 0

    def find_window(self) -> WindowInfo | None:
        return self.window

    def bring_to_front(self) -> None:
        self.front_calls += 1


class FakeCapture:
    backend_name = "fake"

    def __init__(self, image: np.ndarray) -> None:
        self.image = image
        self.calls: list[tuple[Rect, int]] = []

    def capture(self, rect: Rect, hwnd: int) -> Frame:
        self.calls.append((rect, hwnd))
        return Frame.from_image(self.image, "fake")


class FakeBackend:
    _expected_hwnd = 42

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def client_to_screen(self, point: Point) -> Point:
        return Point(point.x + 100, point.y + 50)

    def move_mouse(self, point: Point) -> None:
        self.events.append(("move", point.x, point.y))

    def move_relative(self, dx: int, dy: int) -> None:
        self.events.append(("move_relative", dx, dy))

    def cursor_position(self) -> Point:
        return Point(0, 0)


class FakeController:
    def __init__(self) -> None:
        self.backend = FakeBackend()
        self.pressed_keys: set[str] = set()
        self.mouse_buttons_down: set[str] = set()
        self.release_calls = 0

    def key_down(self, key: str) -> None:
        self.pressed_keys.add(key)
        self.backend.events.append(("key_down", key))

    def key_up(self, key: str) -> None:
        self.pressed_keys.discard(key)
        self.backend.events.append(("key_up", key))

    def mouse_down(self, button: str = "left") -> None:
        self.mouse_buttons_down.add(button)
        self.backend.events.append(("mouse_down", button))

    def mouse_up(self, button: str = "left") -> None:
        self.mouse_buttons_down.discard(button)
        self.backend.events.append(("mouse_up", button))

    def release_all(self) -> None:
        self.release_calls += 1
        self.backend.events.append(("release_all",))
        self.pressed_keys.clear()
        self.mouse_buttons_down.clear()


def make_input(**kwargs) -> tuple[InputAdapter, FakeController, FakeWindowManager]:
    controller = FakeController()
    window = FakeWindowManager(make_window())
    adapter = InputAdapter(controller, window, **kwargs)
    return adapter, controller, window


# ---------------------------------------------------------------- capture

def test_capture_returns_independent_bgr_frame_and_records_size() -> None:
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    capture = FakeCapture(image)
    window = FakeWindowManager(make_window())
    adapter = CaptureAdapter(capture, window)
    frame = adapter.grab(copy=True)
    assert frame.shape == (1080, 1920, 3)
    assert not np.shares_memory(frame, image)
    frame[0, 0] = 255
    assert image[0, 0, 0] == 0
    assert capture.calls[0][1] == 42
    assert adapter.width == 1920 and adapter.height == 1080


def test_capture_drops_alpha_channel() -> None:
    image = np.zeros((1080, 1920, 4), dtype=np.uint8)
    image[..., 3] = 255
    adapter = CaptureAdapter(FakeCapture(image), FakeWindowManager(make_window()))
    frame = adapter.grab()
    assert frame.shape == (1080, 1920, 3)


@pytest.mark.parametrize("shape", [(900, 1600, 3), (1080, 1920, 3)])
def test_capture_resolution_guard_is_loud(shape) -> None:
    image = np.zeros(shape, dtype=np.uint8)
    adapter = CaptureAdapter(FakeCapture(image), FakeWindowManager(make_window()))
    if shape[:2] == (1080, 1920):
        assert adapter.grab().shape == shape
        return
    with pytest.raises(JournalResolutionError) as caught:
        adapter.grab()
    assert "1920x1080" in str(caught.value)
    assert "1600x900" in str(caught.value)


def test_capture_reports_missing_or_minimized_window() -> None:
    adapter = CaptureAdapter(FakeCapture(np.zeros((1080, 1920, 3), np.uint8)),
                             FakeWindowManager(None))
    with pytest.raises(JournalWindowLost):
        adapter.grab()
    adapter = CaptureAdapter(FakeCapture(np.zeros((1080, 1920, 3), np.uint8)),
                             FakeWindowManager(make_window(minimized=True)))
    with pytest.raises(JournalWindowLost):
        adapter.grab()


def test_capture_stop_flag_aborts_before_touching_the_backend() -> None:
    capture = FakeCapture(np.zeros((1080, 1920, 3), np.uint8))
    adapter = CaptureAdapter(capture, FakeWindowManager(make_window()),
                             should_stop=lambda: True)
    with pytest.raises(JournalAborted):
        adapter.grab()
    assert capture.calls == []


# ------------------------------------------------------------------ input

def test_input_key_aliases_and_release_paths() -> None:
    adapter, controller, _ = make_input(sleep=lambda _s: None)
    adapter.key_down("W")
    adapter.key_down("shift")
    adapter.key_up("~")
    adapter.key_tap("~", hold_ms=30)
    assert "w" in controller.pressed_keys and "shift" in controller.pressed_keys
    assert "`" not in controller.pressed_keys
    assert ("key_down", "w") in controller.backend.events
    assert ("key_down", "shift") in controller.backend.events
    assert ("key_up", "`") in controller.backend.events
    assert InputAdapter.map_key("ESCAPE") == "esc"
    adapter.release_all()
    assert controller.release_calls == 1


def test_input_tap_and_right_click_convert_to_screen_and_use_buttons() -> None:
    adapter, controller, _ = make_input(sleep=lambda _s: None)
    adapter.tap(100, 200, hold_ms=20)
    adapter.right_click(300, 400, hold_ms=20)
    adapter.left_click(hold_ms=20)
    events = controller.backend.events
    assert events[0] == ("move", 200, 250)
    assert ("mouse_down", "left") in events
    assert ("mouse_up", "left") in events
    assert ("move", 400, 450) in events
    assert ("mouse_down", "right") in events
    assert ("mouse_up", "right") in events
    assert controller.mouse_buttons_down == set()


def test_input_rejects_coordinates_outside_the_1920x1080_grid() -> None:
    adapter, _, _ = make_input(sleep=lambda _s: None)
    with pytest.raises(ValueError):
        adapter.tap(1920, 10)
    with pytest.raises(ValueError):
        adapter.tap(10, -1)


def test_input_move_relative_goes_through_engine_backend() -> None:
    adapter, controller, _ = make_input(sleep=lambda _s: None)
    adapter.move_relative(dx=-12.6, dy=3.4)
    assert ("move_relative", -13, 3) in controller.backend.events


def test_input_blocks_new_input_after_stop_but_allows_key_up() -> None:
    adapter, controller, _ = make_input(should_stop=lambda: True, sleep=lambda _s: None)
    with pytest.raises(JournalAborted):
        adapter.key_down("w")
    with pytest.raises(JournalAborted):
        adapter.tap(100, 100)
    adapter.key_up("w")              # cleanup must stay callable
    adapter.release_all()
    assert controller.release_calls == 1


def test_input_ensure_foreground_restores_and_fails_loudly() -> None:
    adapter, _, window = make_input(
        sleep=lambda _s: None,
        foreground_provider=lambda: window.window.hwnd if window.front_calls else 0,
        guard={"enabled": True, "attempts": 2, "wait_sec": 0.0, "restore_window": True})
    assert adapter.ensure_foreground() is True
    assert window.front_calls == 1

    always_lost, _, _ = make_input(
        sleep=lambda _s: None, foreground_provider=lambda: 7,
        guard={"enabled": True, "attempts": 2, "wait_sec": 0.0, "restore_window": True})
    with pytest.raises(ForegroundLostError):
        always_lost.ensure_foreground()

    disabled, _, _ = make_input(
        sleep=lambda _s: None, foreground_provider=lambda: 7,
        guard={"enabled": False})
    with pytest.raises(ForegroundLostError):
        disabled.ensure_foreground()


def test_recenter_cursor_reads_idv_auto_config_when_engine_config_shadows(monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    fake_engine_cfg = SimpleNamespace()  # no PC_MOTION, mirrors IVA engine config package
    fake_idv_cfg = SimpleNamespace(
        PC_MOTION={
            "cursor_park_enabled": False,
            "cursor_recenter_enabled": True,
            "cursor_recenter_allow_sendinput_fallback": True,
            "cursor_park_x": 960,
            "cursor_park_y": 540,
        }
    )
    monkeypatch.setitem(sys.modules, "config", fake_engine_cfg)
    monkeypatch.setitem(sys.modules, "idv_auto.config", fake_idv_cfg)

    adapter, controller, _ = make_input(sleep=lambda _s: None)
    called: list[tuple[int, int, bool]] = []

    def fake_recenter(point, allow_synthetic=True):
        called.append((point.x, point.y, allow_synthetic))
        return "clip"

    controller.backend.recenter_cursor = fake_recenter
    assert adapter.recenter_cursor(allow_synthetic=False) is True
    assert adapter.last_recenter_method == "clip"
    assert called == [(1060, 590, False)]
