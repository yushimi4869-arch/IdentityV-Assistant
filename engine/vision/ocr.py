from abc import ABC, abstractmethod
from dataclasses import dataclass
import os
import threading
from typing import Any

from core.models import Rect


_SHARED_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()
_SHARED_RAPID_OCR: Any | None = None
_SHARED_CPU_RAPID_OCR: Any | None = None


def reset_shared_ocr() -> None:
    global _SHARED_RAPID_OCR, _SHARED_CPU_RAPID_OCR
    with _SHARED_LOCK:
        _SHARED_RAPID_OCR = None
        _SHARED_CPU_RAPID_OCR = None


def _dml_enabled() -> bool:
    raw = os.environ.get("IVA_OCR_USE_DML", "").strip().lower()
    return raw not in {"0", "false", "off"}


def _dml_provider_listed() -> bool:
    try:
        import onnxruntime as ort
        return "DmlExecutionProvider" in ort.get_available_providers()
    except Exception:
        return False


def _create_rapid_ocr(*, use_dml: bool | None = None) -> Any:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as error:
        raise RuntimeError(
            "RapidOCR support requires the optional 'rapidocr-onnxruntime' dependency. "
            "Install it with: pip install identityv-assistant-engine[ocr]"
        ) from error
    want_dml = _dml_enabled() if use_dml is None else bool(use_dml)
    if want_dml and _dml_provider_listed():
        try:
            return RapidOCR(
                det_model_path=None,
                cls_model_path=None,
                rec_model_path=None,
                det_use_dml=True,
                cls_use_dml=True,
                rec_use_dml=True,
            )
        except Exception:
            pass
    return RapidOCR()


@dataclass(frozen=True)
class OcrResult:
    text: str
    confidence: float
    bbox: Rect


class OcrEngine(ABC):
    @abstractmethod
    def read_text(self, image: Any) -> list[OcrResult]: ...


class RapidOcrEngine(OcrEngine):
    def __init__(self, *, shared: bool = True, use_dml: bool | None = None) -> None:
        self._shared = shared
        self._use_dml = use_dml
        self._engine: Any | None = None

    def read_text(self, image: Any) -> list[OcrResult]:
        if self._engine is None:
            if self._shared:
                global _SHARED_RAPID_OCR, _SHARED_CPU_RAPID_OCR
                with _SHARED_LOCK:
                    if self._use_dml is False:
                        if _SHARED_CPU_RAPID_OCR is None:
                            _SHARED_CPU_RAPID_OCR = _create_rapid_ocr(use_dml=False)
                        self._engine = _SHARED_CPU_RAPID_OCR
                    else:
                        if _SHARED_RAPID_OCR is None:
                            _SHARED_RAPID_OCR = _create_rapid_ocr(use_dml=self._use_dml)
                        self._engine = _SHARED_RAPID_OCR
            else:
                self._engine = _create_rapid_ocr(use_dml=self._use_dml)

        with _INFER_LOCK:
            detected, _ = self._engine(image)
        if detected is None:
            return []
        results: list[OcrResult] = []
        for bbox, text, confidence in detected:
            xs = [round(float(point[0])) for point in bbox]
            ys = [round(float(point[1])) for point in bbox]
            left, top = min(xs), min(ys)
            results.append(OcrResult(str(text), float(confidence), Rect(left, top, max(xs) - left, max(ys) - top)))
        return results

