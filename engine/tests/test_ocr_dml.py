from __future__ import annotations

import sys
from types import SimpleNamespace

from vision import ocr as ocr_module
from vision.ocr import RapidOcrEngine, reset_shared_ocr


def test_shared_ocr_instances_reuse_single_dml_backend(monkeypatch) -> None:
    reset_shared_ocr()
    monkeypatch.delenv("IVA_OCR_USE_DML", raising=False)
    calls: list[dict[str, object]] = []

    class FakeRapidOCR:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def __call__(self, _image):
            return [], None

    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=FakeRapidOCR))
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"]),
    )

    first = RapidOcrEngine()
    second = RapidOcrEngine()
    assert first.read_text(object()) == []
    assert second.read_text(object()) == []
    assert len(calls) == 1
    assert first._engine is second._engine
    assert calls[0] == {
        "det_model_path": None,
        "cls_model_path": None,
        "rec_model_path": None,
        "det_use_dml": True,
        "cls_use_dml": True,
        "rec_use_dml": True,
    }
    reset_shared_ocr()


def test_dml_fallback_when_provider_init_fails_or_disabled(monkeypatch) -> None:
    reset_shared_ocr()
    calls: list[dict[str, object]] = []

    class FlakyRapidOCR:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("det_use_dml"):
                raise RuntimeError("DML init failed")

        def __call__(self, _image):
            return [], None

    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=FlakyRapidOCR))
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"]),
    )

    engine = RapidOcrEngine(shared=False)
    assert engine.read_text(object()) == []
    assert len(calls) == 2
    assert calls[1] == {}

    monkeypatch.setenv("IVA_OCR_USE_DML", "0")
    calls.clear()
    disabled_engine = RapidOcrEngine(shared=False)
    assert disabled_engine.read_text(object()) == []
    assert calls == [{}]

    # Explicit use_dml=False bypasses DML even when env enables it and uses a separate CPU cache.
    monkeypatch.delenv("IVA_OCR_USE_DML", raising=False)
    calls.clear()
    cpu_a = RapidOcrEngine(shared=True, use_dml=False)
    cpu_b = RapidOcrEngine(shared=True, use_dml=False)
    assert cpu_a.read_text(object()) == []
    assert cpu_b.read_text(object()) == []
    assert calls == [{}]
    assert cpu_a._engine is cpu_b._engine
    reset_shared_ocr()
