import numpy as np
import pytest

from capture.base import Frame
from capture.manager import CaptureManager
from config.schema import CaptureConfig
from core.models import Rect


class FailingCapture:
    def capture(self, region: Rect | None = None, hwnd: int | None = None) -> Frame:
        raise RuntimeError("device unavailable")


class FailingValueCapture:
    def capture(self, region: Rect | None = None, hwnd: int | None = None) -> Frame:
        raise ValueError("region is outside the selected output")


class WorkingCapture:
    def capture(self, region: Rect | None = None, hwnd: int | None = None) -> Frame:
        assert region == Rect(10, 20, 30, 40)
        return Frame.from_image(np.zeros((40, 30, 3), dtype=np.uint8), "mss")


class ClosingCapture:
    def __init__(self) -> None:
        self.closed = 0

    def capture(self, region: Rect | None = None, hwnd: int | None = None) -> Frame:
        raise RuntimeError("device unavailable")

    def close(self) -> None:
        self.closed += 1


class BrokenCloseCapture(WorkingCapture):
    def close(self) -> None:
        raise RuntimeError("close failed")


def test_close_releases_the_backend_and_resets_manager_state() -> None:
    manager = CaptureManager(CaptureConfig(backend="wgc"))
    backend = ClosingCapture()
    manager.backend = backend
    manager.backend_name = "wgc"

    manager.close()

    assert backend.closed == 1
    assert manager.backend is None
    assert manager.backend_name == "not_initialized"
    manager.close()
    assert backend.closed == 1


def test_close_is_safe_without_a_backend_or_with_a_failing_close() -> None:
    manager = CaptureManager(CaptureConfig())
    manager.close()
    assert manager.backend_name == "not_initialized"

    manager.backend = BrokenCloseCapture()
    manager.backend_name = "mss"
    manager.close()
    assert manager.backend is None
    assert manager.backend_name == "not_initialized"


def test_auto_fallback_releases_the_failed_backend_before_replacing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = CaptureManager(CaptureConfig(backend="auto"))
    failed = ClosingCapture()
    manager.backend = failed
    manager.backend_name = "dxcam"
    monkeypatch.setattr(manager, "_create_backend", lambda name: WorkingCapture())

    frame = manager.capture(Rect(10, 20, 30, 40))

    assert frame.source == "mss"
    assert manager.backend_name == "mss"
    assert manager.backend is not failed
    assert failed.closed == 1


def test_auto_backend_falls_back_to_mss_after_dxcam_capture_error(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = CaptureManager(CaptureConfig(backend="auto"))
    manager.backend = FailingCapture()
    manager.backend_name = "dxcam"
    monkeypatch.setattr(manager, "_create_backend", lambda name: WorkingCapture())

    frame = manager.capture(Rect(10, 20, 30, 40))

    assert frame.source == "mss"
    assert manager.backend_name == "mss"
    assert manager.last_error is None


def test_corner_overlay_explicit_backend_falls_back_after_wgc_capture_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = CaptureManager(CaptureConfig(backend="mss"), overlay_mode="corner")
    failed = ClosingCapture()
    manager.backend = failed
    manager.backend_name = "wgc"
    monkeypatch.setattr(manager, "_create_backend", lambda name: WorkingCapture())

    frame = manager.capture(Rect(10, 20, 30, 40))

    assert frame.source == "mss"
    assert manager.backend_name == "mss"
    assert manager.backend is not failed
    assert failed.closed == 1
    assert manager.last_error is None


def test_capture_rejects_empty_region() -> None:
    manager = CaptureManager(CaptureConfig())
    with pytest.raises(ValueError, match="positive width and height"):
        manager.capture(Rect(0, 0, 0, 100))


def test_auto_backend_falls_back_for_backend_specific_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = CaptureManager(CaptureConfig(backend="auto"))
    manager.backend = FailingValueCapture()
    manager.backend_name = "dxcam"
    monkeypatch.setattr(manager, "_create_backend", lambda name: WorkingCapture())

    frame = manager.capture(Rect(10, 20, 30, 40))

    assert frame.source == "mss"
    assert manager.backend_name == "mss"
    assert manager.last_error is None


def test_backend_starts_uninitialized() -> None:
    manager = CaptureManager(CaptureConfig())

    assert manager.backend_name == "not_initialized"


def test_corner_overlay_prefers_wgc_before_any_configured_backend() -> None:
    auto = CaptureManager(CaptureConfig(backend="auto"), overlay_mode="corner")
    explicit = CaptureManager(CaptureConfig(backend="mss"), overlay_mode="corner")

    assert auto._choices() == ("wgc", "dxcam", "mss")
    assert explicit._choices() == ("wgc", "mss")


def test_off_and_sidebar_overlays_keep_the_configured_order() -> None:
    for mode in ("off", "sidebar"):
        auto = CaptureManager(CaptureConfig(backend="auto"), overlay_mode=mode)
        explicit = CaptureManager(CaptureConfig(backend="dxcam"), overlay_mode=mode)
        assert auto._choices() == ("wgc", "dxcam", "mss")
        assert explicit._choices() == ("dxcam",)


def test_corner_overlay_warns_once_when_wgc_falls_back_to_desktop_capture(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    manager = CaptureManager(CaptureConfig(backend="auto"), overlay_mode="corner")

    def fake_create(name: str):
        if name == "wgc":
            raise RuntimeError("WGC unavailable in this session")
        return WorkingCapture()

    monkeypatch.setattr(manager, "_create_backend", fake_create)
    with caplog.at_level(logging.WARNING, logger="window.automation"):
        manager.capture(Rect(10, 20, 30, 40))
        assert manager.backend_name == "dxcam"
        manager.backend = FailingCapture()
        manager.backend_name = "dxcam"
        manager.capture(Rect(10, 20, 30, 40))
        assert manager.backend_name == "mss"

    warnings = [record for record in caplog.records if "Corner overlay mode" in record.message]
    assert len(warnings) == 1
    assert "may include the overlay" in warnings[0].message


