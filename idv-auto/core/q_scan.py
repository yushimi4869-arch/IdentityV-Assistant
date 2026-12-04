# -*- coding: utf-8 -*-
"""Q 扫描 3D 搜刮读取器（Step 5 / P4）。

职责边界：
  · 只做**读**：Q 是否生效、价值窄带、世界区名称标签、紫/白蓝分类、价签关联；
  · **不**发 Q、不转向、不移动。动作全部由 `core/global_route.py` 经
    `tasks/states.py::_Base.act()` 发出（守护层 + READY 闸唯一出口）。

与 `tools/scan_dataset.py` 的关系：
  判据取自该工具真机标定的规则（世界 ROI、HSV 空档、close(5,21)、2× OCR），
  但本文件**完全自包含**，不 import `tools.*`（生产模块不能依赖采集脚本）。
"""
from __future__ import annotations

import re

import cv2
import numpy as np

import config
from core import hud

# 与 tools/scan_dataset.py 同源的实测判据（2026-10-01 8/8 分类、2026-11-23 PC 帧复验）
NAME_ROI = (300, 150, 1700, 820)
LABEL_H = (92, 155)
LABEL_S = (0, 145)
LABEL_V_MIN = 165
LABEL_MIN_AREA = 260
LABEL_MIN_W, LABEL_MIN_H, LABEL_MAX_H = 30, 12, 60

TEXT_PURPLE = dict(h=(125, 155), s=(35, 130), v=(200, 255))
TEXT_BLUE = dict(h=(98, 118), s=(55, 130), v=(190, 255))

# OCR 黑名单：UI 文案不是物件名（与 scan_dataset 同口径，略去纯采集提示）
UI_NEG = ("拾取列表", "拾取全部", "本局提交", "已提交", "背包已满", "可拾取",
          "合计金额", "辞章", "剩余数量", "探索目标", "倒计时", "ESC", "取消",
          "背包内道具数量已达上限", "快捷替换", "总价值")
PICKUP_KEYS = ("可拾取", "拾取全部", "H拾取", "背包内道具数量已达上限", "快捷替换")

_DIGITS = re.compile(r"(\d[\d,]*)")
_BIG_WORDS = ("古董柜", "大箱", "精致柜", "秘言箱")
_CONTAINER_WORDS = ("木箱", "柜", "箱")


def _mask(hsv, spec):
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lo, hi = spec["h"]
    hm = ((H >= lo) & (H <= hi)) if lo <= hi else ((H >= lo) | (H <= hi))
    return (hm & (S >= spec["s"][0]) & (S <= spec["s"][1])
            & (V >= spec["v"][0]) & (V <= spec["v"][1]))


def _as_int(text):
    """从 OCR 文本中取价值整数；`2000` / `2,000` / `总价值：5000` 均可。"""
    if not text:
        return None
    m = _DIGITS.search(str(text).replace("，", ","))
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


class QScanReader:
    """Q 扫描读数的唯一入口；`ocr` 可注入假函数做零设备单测。"""

    def __init__(self, ocr=None, value_band=None, sniff_reader=None,
                 slot_reader=None, log=None):
        self._ocr = ocr
        self.value_band = tuple(value_band or getattr(
            config, "Q_SCAN_VALUE_BAND", (830, 825, 1150, 880)))
        self._sniff_reader = sniff_reader
        self._slot_reader = slot_reader
        self.log = log

    # ------------------------------------------------------------------ OCR
    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = hud.get_ocr(hud.OCR_PANEL, log=self.log)
        return self._ocr

    def _ocr_lines(self, crop, scale=2, box=None):
        """对一张裁剪图做 OCR，返回 `(text, score, box_in_frame)` 列表。"""
        if crop is None or getattr(crop, "size", 0) == 0:
            return []
        img = np.ascontiguousarray(crop)
        if scale and scale != 1:
            img = cv2.resize(img, None, fx=scale, fy=scale,
                             interpolation=cv2.INTER_CUBIC)
        try:
            res, _ = self.ocr(img)
        except Exception as e:                       # 无 OCR 引擎/空帧：安全失败
            if self.log:
                self.log("[QScan] OCR 失败：%r" % (e,))
            return []
        out = []
        ox, oy = (box[0], box[1]) if box else (0, 0)
        for item in (res or []):
            if not isinstance(item, (tuple, list)) or len(item) < 2:
                continue
            rbox, text = item[0], str(item[1])
            score = float(item[2]) if len(item) > 2 else 0.0
            try:
                x0, y0 = int(rbox[0][0]), int(rbox[0][1])
                x1, y1 = int(rbox[2][0]), int(rbox[2][1])
            except Exception:                        # noqa: BLE001
                continue
            if scale and scale != 1:
                x0 /= float(scale); x1 /= float(scale)
                y0 /= float(scale); y1 /= float(scale)
            out.append((text.strip(), score,
                        [x0 + ox, y0 + oy, x1 + ox, y1 + oy]))
        return out

    # ------------------------------------------------------------- 嗅盒/价值
    def is_sniff_active(self, frame):
        """嗅盒启用时 Q 无效；任何异常/空帧都返回 False（不让扫描被误锁死）。

        关键：不能再用写死的 1/2/3 槽判嗅盒。真机 loadout 槽1=武器、槽2/3=夜视时，
        旧判据会把武器/夜视耐久条误报成嗅盒启用，导致整局 Q 扫描被跳过。
        """
        if frame is None or getattr(frame, "size", 0) == 0:
            return False
        try:
            if self._sniff_reader is not None:
                data = self._sniff_reader.read(frame)
                return bool((data or {}).get("sniff", {}).get("active", False))
            if self._slot_reader is None:
                from core.inventory import SlotItemReader
                self._slot_reader = SlotItemReader(log=self.log)
            slots = self._slot_reader.read(frame)
            return bool(self._slot_reader.is_sniff_active(frame, slots))
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[QScan] 嗅盒读数异常，按未启用处理：%r" % (e,))
            return False

    def read_value_band(self, frame):
        """读「总价值」窄带：`(active, total_value, texts)`。"""
        if frame is None or getattr(frame, "size", 0) == 0:
            return False, None, []
        x0, y0, x1, y1 = self.value_band
        crop = frame[max(0, y0):y1, max(0, x0):x1]
        lines = self._ocr_lines(crop, scale=2, box=(x0, y0, x1, y1))
        texts = [t for t, _s, _b in lines if t]
        active = any(("总价值" in t) for t in texts)
        value = None
        for t in texts:
            if "总价值" in t:
                value = _as_int(t)
                if value is not None:
                    break
        if value is None:
            for t in texts:
                value = _as_int(t)
                if value is not None:
                    break
        return bool(active), value, texts

    # ------------------------------------------------------------- 标签/颜色
    def find_label_blobs(self, frame):
        """世界区白蓝名称标签候选块：`[(x, y, w, h, area)]`（全屏坐标）。"""
        if frame is None or getattr(frame, "size", 0) == 0:
            return []
        x0, y0, x1, y1 = NAME_ROI
        y1 = min(y1, frame.shape[0]); x1 = min(x1, frame.shape[1])
        sub = frame[y0:y1, x0:x1]
        if sub.size == 0:
            return []
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        m = ((hsv[..., 0] >= LABEL_H[0]) & (hsv[..., 0] <= LABEL_H[1])
             & (hsv[..., 1] >= LABEL_S[0]) & (hsv[..., 1] <= LABEL_S[1])
             & (hsv[..., 2] >= LABEL_V_MIN)).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
        out = []
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if a < LABEL_MIN_AREA or w < LABEL_MIN_W:
                continue
            if not (LABEL_MIN_H <= h <= LABEL_MAX_H):
                continue
            out.append((x + x0, y + y0, w, h, a))
        out.sort(key=lambda t: -t[4])
        return out

    def classify_text_color(self, frame, box):
        """按文字本身的亮像素判紫（大箱子）/白蓝（普通物品）。"""
        empty = {"purple": False, "blue": False, "purple_ratio": 0.0,
                 "blue_ratio": 0.0, "hue_med": -1}
        if frame is None or not box:
            return empty
        x0, y0, x1, y1 = (int(v) for v in box)
        pad = 3
        c = frame[max(0, y0 + pad):y1 - pad, max(0, x0 + pad):x1 - pad]
        if c.size < 12:
            return empty
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        V = hsv[..., 2]
        lit = V >= max(150, int(np.percentile(V, 80)))
        n = int(lit.sum())
        if n < 6:
            return empty
        hmed = int(np.median(hsv[..., 0][lit]))
        pur = float(_mask(hsv, TEXT_PURPLE)[lit].sum()) / n
        blu = float(_mask(hsv, TEXT_BLUE)[lit].sum()) / n
        return {"purple": bool(pur > 0.5), "blue": bool(blu > 0.5),
                "purple_ratio": round(pur, 3), "blue_ratio": round(blu, 3),
                "hue_med": hmed}

    # ------------------------------------------------------------------ read
    def read(self, frame, *, skip_vase=True, max_blobs=8):
        """一次读全 Q 扫描结果（名称标签 + 价签 + 分类 + 优先级）。

        返回：
          active        Q 价值窄带命中「总价值」
          total_value   窄带总值（读不出 None）
          value_texts   窄带 OCR 全部文本
          pickup_panel  拾取面板可见（此时标签可能被 UI 污染）
          targets       物件列表，按 priority/value 降序
          best_target   第一个 target / None
        """
        active, total_value, value_texts = self.read_value_band(frame)
        out = {"active": active, "total_value": total_value,
               "value_texts": list(value_texts), "pickup_panel": False,
               "targets": [], "best_target": None}
        blobs = self.find_label_blobs(frame)
        if not blobs:
            return out
        blobs = blobs[:max(1, int(max_blobs))]

        entries = []
        all_text = []
        for (x, y, w, h, _a) in blobs:
            box = (x, y, x + w, y + h)
            # 标签块边界常常刚好切掉抗锯齿边缘 → OCR 必须外扩 10px（实测：紧贴裁
            # 会读成空，外扩后 `相框/3000` 均稳定命中）。
            pad = 10
            ex0, ey0 = max(0, x - pad), max(0, y - pad)
            ex1, ey1 = min(frame.shape[1], x + w + pad), min(frame.shape[0], y + h + pad)
            crop = frame[ey0:ey1, ex0:ex1]
            lines = self._ocr_lines(crop, scale=2, box=(ex0, ey0, ex1, ey1))
            texts = [t for t, _s, _b in lines if t]
            all_text.extend(texts)
            num = None
            name = None
            for t in texts:
                n = _as_int(t)
                if num is None and n is not None and not any(
                        k in t for k in UI_NEG):
                    num = n
                    continue
                if name is None and not any(k in t for k in UI_NEG) \
                        and _as_int(t) is None:
                    name = t
            if name is None and not texts:
                continue
            entries.append(dict(box=box, texts=texts, name=name, own_value=num,
                                center=((x + x + w) // 2, (y + y + h) // 2),
                                width=w, height=h))
        blob_text = " ".join(all_text)
        out["pickup_panel"] = any(k in blob_text for k in PICKUP_KEYS)

        # 价签关联：名称框下方、水平中心距 ≤120px、垂直 0<dy≤85px
        for e in entries:
            if e["own_value"] is not None:
                continue
            cx, cy = e["center"]
            best = None
            for q in entries:
                if q is e or q["own_value"] is None:
                    continue
                qx, qy = q["center"]
                dx, dy = abs(qx - cx), qy - cy
                if dx <= 120 and 0 < dy <= 85:
                    if best is None or dy < best[0]:
                        best = (dy, q["own_value"])
            if best is not None:
                e["own_value"] = best[1]

        targets = []
        for e in entries:
            name = (e["name"] or "").strip()
            if not name:
                continue
            if any(k in name for k in UI_NEG):
                continue
            is_vase = ("瓷瓶" in name and not any(k in name for k in ("柜", "箱")))
            if skip_vase and is_vase:
                continue
            col = self.classify_text_color(frame, e["box"])
            kind, priority = "item", 1
            if col["purple"] or any(k in name for k in _BIG_WORDS):
                kind, priority = "big_chest", 3
            elif any(k in name for k in _CONTAINER_WORDS):
                kind, priority = "container", 2
            fw = float(frame.shape[1]) if frame is not None else 1920.0
            fh = float(frame.shape[0]) if frame is not None else 1080.0
            cx = e["center"][0]
            cy = e["center"][1]
            targets.append(dict(
                name=name, kind=kind, priority=priority,
                value=e["own_value"], center=e["center"], box=e["box"],
                dx_px=int(cx - fw / 2.0),
                dx_norm=round((cx - fw / 2.0) / max(1.0, fw / 2.0), 4),
                dy_px=int(cy - fh / 2.0),
                dy_norm=round((cy - fh / 2.0) / max(1.0, fh / 2.0), 4),
                is_purple=bool(col["purple"]),
                color=col))
        targets.sort(key=lambda t: (-int(t["priority"]),
                                    -(t["value"] or 0), abs(t["dx_px"])))
        out["targets"] = targets
        out["best_target"] = targets[0] if targets else None
        return out
