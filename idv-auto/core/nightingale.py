"""Nightingale (夜莺随从 Y 键) emergency settlement module (D006).

Calibrated from 7 real 1924x1126 framed captures (titlebar=45px, left=2px -> 1920x1080 client):
- Left Y badge template ``templates/nightingale_y_pc.png`` (client 92,469..109,496):
  visible 0.9926..1.0000 vs gone 0.4659..0.5457 (threshold 0.78).
- Empty toast: ``当前无可提交辞章``
- Modal: ``提交辞章`` / ``选择一件辞章运送到仓库`` (items strictly sorted descending by value)
  - 1st slot card center (both 1-item and 6-item layouts): client ``(815, 445)``
  - ``确认`` button: client ``(966, 770)``
- Success toast: ``提交成功`` (and left Y icon disappears afterwards; one-shot per match).
"""
from __future__ import annotations

import os
import time
from typing import Any, Callable

import cv2
import numpy as np

NIGHTINGALE_ICON_ROI = (30, 360, 200, 560)  # x0, y0, x1, y1 in 1920x1080 client
NIGHTINGALE_ICON_THRESHOLD = 0.78
NIGHTINGALE_FIRST_SLOT_POINT = (815, 445)
NIGHTINGALE_CONFIRM_POINT = (966, 770)
NIGHTINGALE_CLOSE_POINT = (1186, 265)
NIGHTINGALE_TEMPLATE_REL = os.path.join("templates", "nightingale_y_pc.png")

_TPL_CACHE: dict[str, np.ndarray | None] = {}


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_nightingale_template(path: str | None = None) -> np.ndarray | None:
    target = path or os.path.join(_project_root(), NIGHTINGALE_TEMPLATE_REL)
    if target in _TPL_CACHE:
        return _TPL_CACHE[target]
    tpl = None
    try:
        if os.path.isfile(target):
            raw = np.fromfile(target, dtype=np.uint8)
            img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
            if img is not None and img.size > 0:
                tpl = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    except Exception:
        tpl = None
    _TPL_CACHE[target] = tpl
    return tpl


def has_nightingale_icon(
    frame: Any,
    template: np.ndarray | None = None,
    threshold: float = NIGHTINGALE_ICON_THRESHOLD,
) -> tuple[bool, float]:
    """Return (visible, max_score) for the left-side Nightingale Y keycap badge."""
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) < 2:
        return False, 0.0
    tpl = template if template is not None else load_nightingale_template()
    if tpl is None or tpl.size == 0:
        return False, 0.0
    h, w = int(frame.shape[0]), int(frame.shape[1])
    if w <= 0 or h <= 0:
        return False, 0.0
    sx, sy = w / 1920.0, h / 1080.0
    x0 = max(0, int(round(NIGHTINGALE_ICON_ROI[0] * sx)))
    y0 = max(0, int(round(NIGHTINGALE_ICON_ROI[1] * sy)))
    x1 = min(w, int(round(NIGHTINGALE_ICON_ROI[2] * sx)))
    y1 = min(h, int(round(NIGHTINGALE_ICON_ROI[3] * sy)))
    crop = frame[y0:y1, x0:x1]
    if crop.size == 0:
        return False, 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    if abs(sx - 1.0) > 0.02 or abs(sy - 1.0) > 0.02:
        tw = max(4, int(round(tpl.shape[1] * sx)))
        th = max(4, int(round(tpl.shape[0] * sy)))
        tpl_use = cv2.resize(tpl, (tw, th), interpolation=cv2.INTER_AREA if sx < 1 else cv2.INTER_CUBIC)
    else:
        tpl_use = tpl
    if gray.shape[0] < tpl_use.shape[0] or gray.shape[1] < tpl_use.shape[1]:
        return False, 0.0
    res = cv2.matchTemplate(gray, tpl_use, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(res)
    score = float(max_val)
    return score >= float(threshold), score


def _ocr_texts(ocr_result: Any) -> list[tuple[str, tuple[float, float] | None]]:
    out: list[tuple[str, tuple[float, float] | None]] = []
    for item in (ocr_result or ()):
        if isinstance(item, dict):
            txt = str(item.get("text", "")).strip()
            box = item.get("box") or item.get("bbox")
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            if isinstance(item[1], str):
                box, txt = item[0], item[1].strip()
            else:
                txt, box = str(item[0]).strip(), None
        else:
            txt = str(getattr(item, "text", "")).strip()
            box = getattr(item, "bbox", None)
        center = None
        if box is not None:
            try:
                if hasattr(box, "left"):
                    center = (box.left + box.width / 2.0, box.top + box.height / 2.0)
                elif isinstance(box, (list, tuple)) and len(box) >= 4:
                    if isinstance(box[0], (list, tuple)):
                        xs = [float(p[0]) for p in box]
                        ys = [float(p[1]) for p in box]
                        center = ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
            except Exception:
                center = None
        if txt:
            out.append((txt, center))
    return out


def classify_nightingale_text(ocr_result: Any) -> tuple[str, tuple[float, float] | None]:
    """Classify Nightingale popup/toast state and return optional confirm button point."""
    rows = _ocr_texts(ocr_result)
    joined = "".join(txt for txt, _ in rows)
    if "提交成功" in joined:
        return "submitted", None
    if "当前无可提交" in joined or "无可提交辞章" in joined or "无可提交" in joined:
        return "empty", None
    if "提交辞章" in joined or "选择一件辞章" in joined or "运送到仓库" in joined:
        confirm_pt = None
        for txt, pt in rows:
            if txt == "确认" and pt is not None:
                confirm_pt = pt
                break
        if confirm_pt is None:
            for txt, pt in rows:
                if "确认" in txt and pt is not None:
                    confirm_pt = pt
                    break
        return "modal", confirm_pt
    return "none", None


def _scale_pt(pt: tuple[float, float], frame: Any) -> tuple[int, int]:
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) < 2:
        return int(round(pt[0])), int(round(pt[1]))
    h, w = int(frame.shape[0]), int(frame.shape[1])
    return int(round(pt[0] * w / 1920.0)), int(round(pt[1] * h / 1080.0))


def _default_read_ocr(frame: Any) -> Any:
    if frame is None:
        return ()
    try:
        import core.vision as _vision
        fn = getattr(_vision, "ocr_read", None)
        if callable(fn):
            return fn(frame) or ()
    except Exception:
        pass
    try:
        from rapidocr_onnxruntime import RapidOCR
        engine = _TPL_CACHE.get("__rapidocr__")
        if engine is None:
            engine = RapidOCR()
            _TPL_CACHE["__rapidocr__"] = engine  # type: ignore[assignment]
        res, _ = engine(frame)
        return res or ()
    except Exception:
        return ()


def try_nightingale_emergency_submit(
    ctx: Any,
    act: Any,
    *,
    gate: bool = True,
    threshold: float = NIGHTINGALE_ICON_THRESHOLD,
    read_ocr_fn: Callable[[Any], Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    template: np.ndarray | None = None,
) -> dict[str, Any]:
    """One-shot emergency submit via Nightingale (Y -> slot 1 -> 确认 -> verify)."""
    grab = getattr(ctx, "grab", None)
    ocr_fn = read_ocr_fn or _default_read_ocr
    frame = getattr(ctx, "frame", None)
    visible, score = has_nightingale_icon(frame, template=template, threshold=threshold)
    if not visible:
        return {"status": "no_icon", "score": round(score, 4)}
    act(ctx, "夜莺应急：按Y打开提交辞章", gate, ctx.inp.key_tap, "y")
    sleep_fn(0.6)
    if callable(grab):
        grab()
    frame = getattr(ctx, "frame", None)
    state, confirm_pt = classify_nightingale_text(ocr_fn(frame))
    if state == "empty":
        return {"status": "empty", "score": round(score, 4)}
    if state != "modal":
        return {"status": "modal_missing", "score": round(score, 4)}

    slot_x, slot_y = _scale_pt(NIGHTINGALE_FIRST_SLOT_POINT, frame)
    act(ctx, "夜莺应急：选中最高价值辞章(第1格)", gate, ctx.inp.tap, slot_x, slot_y, hold_ms=70, human=False)
    sleep_fn(0.35)
    if confirm_pt is not None:
        cx, cy = int(round(confirm_pt[0])), int(round(confirm_pt[1]))
    else:
        cx, cy = _scale_pt(NIGHTINGALE_CONFIRM_POINT, frame)
    act(ctx, "夜莺应急：点击确认提交", gate, ctx.inp.tap, cx, cy, hold_ms=70, human=False)
    sleep_fn(0.6)
    for _ in range(3):
        if callable(grab):
            grab()
        after = getattr(ctx, "frame", None)
        after_state, _ = classify_nightingale_text(ocr_fn(after))
        if after_state == "submitted":
            return {"status": "submitted", "verified": "toast", "score": round(score, 4)}
        still_visible, after_score = has_nightingale_icon(after, template=template, threshold=threshold)
        if not still_visible:
            return {"status": "submitted", "verified": "icon_gone", "score": round(after_score, 4)}
        sleep_fn(0.4)
    return {"status": "unverified", "score": round(score, 4)}
