# -*- coding: utf-8 -*-
"""门口视觉判定：棕色大门面积 → 近/远（2026-12-06 b18，D006 可回退）。

真机事故（`journal_20261206_002557.log` 00:29:05~00:29:47）：
  点3「地图门外点」到位（玩家 (1476,558) 距目标 25px ≤ `gate_arrive_px=30`），
  但门提示 4s 不弹 → 旧逻辑连做 3 轮「对点逼近」：目标 `base+16n`、到达半径 4px、
  脉冲 0.5s；0.5s 在门口实际走 ~54px，永远落不进 4px（三轮末距 31.1/28.6/21.6px），
  白跑 40 秒，最后按 F 时其实已经贴门。
用户判据：**光标贴着门中心就行，不必一直对着门奔跑；开图贴门看一次，关图用棕色
大门颜色面积判断远近即可。**

本模块只负责「量面积」，不做决策；阈值来自 `pngshots/p1_door2` 实测（中心 ROI
`(360,180,1560,900)`）：
  · s01 进入大门（交互气泡）  棕色占比 **88.4%**
  · s10 出门（交互气泡）      **64.0%**
  · s03 进楼后（门在身后）    **8.3%**
  · s12 已出楼                **1.2%**
⇒ `near_ratio=0.45` / `far_ratio=0.20` 有足够间隔。

⚠️ 这是**颜色面积**判据，不是门模板匹配；门开着/门在身后/画面被人物挡住时面积会
掉到 10% 以下，正好用于「别在门口反复奔跑」的远近闸。
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

#: 默认中心 ROI（1920x1080 局内画面；避开左上角小地图、左下角雷达和右侧 HUD）。
DEFAULT_ROI = (360, 180, 1560, 900)
#: 棕色木门 HSV 带（OpenCV H∈[0,180]）。
DEFAULT_HUE = (5, 22)
DEFAULT_SAT_MIN = 70.0
DEFAULT_VAL_MIN = 35.0
DEFAULT_VAL_MAX = 210.0
DEFAULT_NEAR_RATIO = 0.45
DEFAULT_FAR_RATIO = 0.20


def _as_frame(frame: Any):
    """接受 numpy 帧 / 带 `.shape` 的 ndarray；其它一律 None。"""
    if frame is None:
        return None
    arr = frame
    if hasattr(arr, "shape") and getattr(arr, "ndim", 0) == 3:
        return arr
    return None


def measure_brown_gate(frame, roi=DEFAULT_ROI, hue=DEFAULT_HUE,
                       sat_min=DEFAULT_SAT_MIN, val_min=DEFAULT_VAL_MIN,
                       val_max=DEFAULT_VAL_MAX,
                       near_ratio=DEFAULT_NEAR_RATIO,
                       far_ratio=DEFAULT_FAR_RATIO) -> dict:
    """量中心 ROI 内棕色木门像素占比，给出 near / mid / far 三态。

    返回：`{ok, ratio, area, roi_area, near, far, mid, reason?}`
      · `ratio` = 棕色像素 / ROI 像素（0~1，便于日志直接 ×100）
      · `near`  = ratio ≥ near_ratio（贴门）
      · `far`   = ratio ≤ far_ratio（还没到门口/门在身后）
      · `mid`   = 介于两者之间（可补一小步再量）
    """
    img = _as_frame(frame)
    if img is None:
        return {"ok": False, "reason": "no_frame"}
    h, w = img.shape[:2]
    try:
        x1, y1, x2, y2 = (int(round(float(v))) for v in tuple(roi))
    except (TypeError, ValueError):
        return {"ok": False, "reason": "bad_roi"}
    x1 = max(0, min(x1, w - 1))
    y1 = max(0, min(y1, h - 1))
    x2 = max(x1 + 1, min(x2, w))
    y2 = max(y1 + 1, min(y2, h))
    sub = img[y1:y2, x1:x2]
    if sub.size <= 0:
        return {"ok": False, "reason": "empty_roi"}
    try:
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    except cv2.error:
        return {"ok": False, "reason": "cvt_color"}
    h1, h2 = int(hue[0]), int(hue[1])
    lo = np.array([h1, int(round(sat_min)), int(round(val_min))], dtype=np.uint8)
    hi = np.array([h2, 255, int(round(val_max))], dtype=np.uint8)
    mask = cv2.inRange(hsv, lo, hi)
    area = int(cv2.countNonZero(mask))
    roi_area = int(mask.shape[0] * mask.shape[1])
    ratio = float(area) / float(roi_area) if roi_area else 0.0
    near_r = float(near_ratio)
    far_r = float(far_ratio)
    return {
        "ok": True,
        "ratio": ratio,
        "area": area,
        "roi_area": roi_area,
        "near": bool(ratio >= near_r),
        "far": bool(ratio <= far_r),
        "mid": bool(far_r < ratio < near_r),
        "roi": (x1, y1, x2, y2),
    }


def gate_visual_from_cfg(frame, cfg) -> dict:
    """按 `ENTRY_NODE` 配置键量一次（供 EntryNode 直接用；缺键走默认）。"""
    cfg = cfg or {}

    def _t(key, default):
        v = cfg.get(key, default)
        try:
            return tuple(v)
        except TypeError:
            return default

    return measure_brown_gate(
        frame,
        roi=_t("gate_visual_roi", DEFAULT_ROI),
        hue=_t("gate_visual_hue", DEFAULT_HUE),
        sat_min=float(cfg.get("gate_visual_sat_min", DEFAULT_SAT_MIN)),
        val_min=float(cfg.get("gate_visual_val_min", DEFAULT_VAL_MIN)),
        val_max=float(cfg.get("gate_visual_val_max", DEFAULT_VAL_MAX)),
        near_ratio=float(cfg.get("gate_visual_near_ratio", DEFAULT_NEAR_RATIO)),
        far_ratio=float(cfg.get("gate_visual_far_ratio", DEFAULT_FAR_RATIO)),
    )
