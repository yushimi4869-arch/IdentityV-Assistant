# -*- coding: utf-8 -*-
"""全览帧 → 主图全局玩家坐标；只读视觉，不发送任何输入。

坐标链：屏幕玩家盘心 → 全览面板 → 主图裁剪原点 → 尺度/平移 → 主图。
低分、非 fullview、钉位假阳均不猜；连续 3 次失败仅声明 same_frame_relative，
供后续 MapWalker 回退消费，本模块自身不驱动导航。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np

import config
from core.hud import MAP_PANEL, MapReader, ViewPinGate

ROOT = Path(__file__).resolve().parents[1]


def floor_mask(panel, crop_ui=True, fog_suppress=None):
    """提取真实地板；默认以低频背景残差和强墙线支撑抑制径向空雾。

    色段只生成宽松候选，不再单凭固定 V 下限认定地板。D006：
    ``MAP_ALIGN['fog_suppress']=False`` 时完整走旧色段连通域逻辑。
    """
    hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    warm = ((h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) &
            (v >= 70) & (v <= 180))
    cool = ((h >= 90) & (h <= 135) & (s >= 12) & (s <= 95) &
            (v >= 70) & (v <= 180))
    candidate = (warm | cool).astype(np.uint8)
    if crop_ui:
        candidate[:, :300] = 0
        candidate[:100, :] = 0
        candidate[860:, :] = 0
    if fog_suppress is None:
        fog_suppress = bool(getattr(config, "MAP_ALIGN", {}).get("fog_suppress", True))
    if not fog_suppress:
        legacy = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        legacy = cv2.morphologyEx(legacy, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(legacy, 8)
        keep = np.zeros_like(legacy)
        for i in range(1, n):
            if int(stats[i, cv2.CC_STAT_AREA]) >= 180:
                keep[labels == i] = 1
        return keep

    # 1/4 分辨率估计 sigma=25 的低频背景，避免全尺寸 ~151×151 高斯核拖慢每拍。
    height, width = v.shape
    small_size = (max(1, (width + 3) // 4), max(1, (height + 3) // 4))
    small_v = cv2.resize(v, small_size, interpolation=cv2.INTER_AREA)
    small_background = cv2.GaussianBlur(small_v, (0, 0), 6.25)
    background = cv2.resize(small_background, (width, height), interpolation=cv2.INTER_LINEAR)
    residual = cv2.absdiff(v, background)
    strong_edges = cv2.dilate(cv2.Canny(v, 15, 35), np.ones((3, 3), np.uint8))
    regions = candidate.copy()
    regions[strong_edges > 0] = 0
    n, labels, stats, _ = cv2.connectedComponentsWithStats(regions, 8)
    keep = np.zeros_like(candidate)
    for i in range(1, n):
        x, y, w, h, area = (int(value) for value in stats[i])
        if area < 80:
            continue
        # 只在连通域 bbox（含 3px 边缘余量）统计，避免每个区域都对整幅面板做形态学。
        x0, y0 = max(0, x - 3), max(0, y - 3)
        x1, y1 = min(candidate.shape[1], x + w + 3), min(candidate.shape[0], y + h + 3)
        component = (labels[y0:y1, x0:x1] == i).astype(np.uint8)
        pixels = component > 0
        perimeter = (cv2.dilate(component, np.ones((5, 5), np.uint8)) -
                     cv2.erode(component, np.ones((3, 3), np.uint8)))
        edge_support = float((perimeter & (strong_edges[y0:y1, x0:x1] > 0).astype(np.uint8)).sum() /
                             max(1, int(perimeter.sum())))
        mean_v = float(v[y0:y1, x0:x1][pixels].mean())
        mean_residual = float(residual[y0:y1, x0:x1][pixels].mean())
        # 空雾 = 暗、光滑、且没有足够真实墙线支撑；暗色地板有墙线/纹理，不误删。
        if mean_v < 82.0 and mean_residual < 6.0 and edge_support < 0.35:
            continue
        keep[y0:y1, x0:x1][pixels] = 1

    # 只回收到原色段候选内，不把黑墙/虚空膨胀成可走面。
    keep = cv2.dilate(keep, np.ones((7, 7), np.uint8)) & candidate
    keep = cv2.morphologyEx(keep, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    keep = cv2.morphologyEx(keep, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(keep, 8)
    result = np.zeros_like(keep)
    for i in range(1, n):
        if int(stats[i, cv2.CC_STAT_AREA]) >= 180:
            result[labels == i] = 1
    return result


def estimate_translation(reference, frame, reference_mask=None, frame_mask=None, refine=True):
    """相位相关粗估 + ECC 精修；返回内容应移动的 dx/dy（默认正向 warp）。"""
    ref_m = reference_mask if reference_mask is not None else floor_mask(reference)
    frm_m = frame_mask if frame_mask is not None else floor_mask(frame)
    ref = ref_m.astype(np.float32)
    src = frm_m.astype(np.float32)
    if ref.sum() < 100 or src.sum() < 100:
        return dict(dx=0.0, dy=0.0, score=0.0, method="empty", overlap=0.0)
    win = cv2.createHanningWindow((ref.shape[1], ref.shape[0]), cv2.CV_32F)
    (dx, dy), response = cv2.phaseCorrelate(src * win, ref * win)
    best = dict(dx=float(dx), dy=float(dy), score=float(response),
                method="phase", overlap=0.0)
    if refine:
        warp = np.float32([[1, 0, dx], [0, 1, dy]])
        try:
            _, warp = cv2.findTransformECC(
                ref, src, warp, cv2.MOTION_TRANSLATION,
                (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5),
                None, 5)
            edx, edy = float(warp[0, 2]), float(warp[1, 2])
            if np.isfinite(edx) and np.isfinite(edy) and abs(edx - dx) < 35 and abs(edy - dy) < 35:
                aligned = cv2.warpAffine(src, warp, (ref.shape[1], ref.shape[0]))
                denom = float(np.linalg.norm(ref) * np.linalg.norm(aligned))
                corr = float(np.sum(ref * aligned) / denom) if denom > 1e-9 else 0.0
                if corr >= best["score"] * 0.90:
                    best.update(dx=edx, dy=edy, score=corr, method="phase+ecc")
        except cv2.error:
            pass
    moved = warp_to_reference(frm_m, ref.shape[1], ref.shape[0], best["dx"], best["dy"])
    overlap = float((moved & ref_m.astype(bool)).sum() / max(1, moved.sum()))
    best["overlap"] = overlap
    return best


def warp_to_reference(img, width, height, dx, dy):
    """OpenCV 默认正向仿射：输出(x,y)=输入(x−dx,y−dy)。"""
    M = np.float32([[1, 0, float(dx)], [0, 1, float(dy)]])
    return cv2.warpAffine(img, M, (width, height), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def _scale_about_center(img, scale):
    h, w = img.shape[:2]
    M = np.float32([[scale, 0, (1.0 - scale) * w / 2.0],
                    [0, scale, (1.0 - scale) * h / 2.0]])
    return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


class MapAlign:
    def __init__(self, maps_root=None, reader=None, scales=(1.0, 0.96, 1.04),
                 min_score=0.20, min_containment=0.65, min_iou=0.20,
                 static_min_run=3, alignment_scale=0.25):
        self.maps_root = Path(maps_root) if maps_root else ROOT / "maps" / "emo_novice"
        self.reader = reader or MapReader()
        self.scales = tuple(float(s) for s in scales)
        self.alignment_scale = float(alignment_scale)
        if not 0.1 <= self.alignment_scale <= 1.0:
            raise ValueError("alignment_scale 必须在 0.1~1.0")
        self.min_score = float(min_score)
        self.min_containment = float(min_containment)
        self.min_iou = float(min_iou)
        self.gate = ViewPinGate({"static_min_run": int(static_min_run)})
        self.failure_streak = 0
        self._cache = {}
        self._template_cache = {}

    def reset(self):
        self.gate.reset()
        self.failure_streak = 0

    def _load(self, floor):
        if floor in self._cache:
            return self._cache[floor]
        stem = self.maps_root / floor
        master = cv2.imread(str(stem.with_name(stem.name + "_master.png")), cv2.IMREAD_COLOR)
        meta_path = stem.with_name(stem.name + "_master.json")
        if master is None or not meta_path.is_file():
            raise FileNotFoundError(f"主图或元数据缺失：{stem}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        walkable_path = stem.with_name(stem.name + "_walkable.png")
        if walkable_path.is_file():
            walkable = cv2.imread(str(walkable_path), cv2.IMREAD_GRAYSCALE)
            if walkable is None:
                raise FileNotFoundError(f"walkable 掩码损坏：{walkable_path}")
            if walkable.shape != master.shape[:2]:
                raise ValueError(
                    f"walkable 尺寸 {walkable.shape} 与主图 {master.shape[:2]} 不一致")
            floor_mask_asset = walkable > 0
        else:
            # D006：没有独立 walkable 资产时才回退旧掩码；有则只认 build_master 真值。
            floor_mask_asset = floor_mask(master, crop_ui=False).astype(bool)
        loaded = (master, meta, floor_mask_asset)
        self._cache[floor] = loaded
        return loaded

    def _failure(self, reason, started, score=0.0, **extra):
        self.failure_streak += 1
        result = {
            "ok": False, "x": None, "y": None, "scale": None,
            "score": float(score), "reason": reason,
            "mode": "same_frame_relative" if self.failure_streak >= 3 else "unavailable",
            "failure_streak": self.failure_streak,
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }
        result.update(extra)
        return result

    @staticmethod
    def _subpixel_offset(values, index):
        if index <= 0 or index >= len(values) - 1:
            return 0.0
        left, center, right = (float(values[index - 1]), float(values[index]), float(values[index + 1]))
        denominator = left - 2.0 * center + right
        if abs(denominator) < 1e-9:
            return 0.0
        return float(np.clip(0.5 * (left - right) / denominator, -1.0, 1.0))

    def _coarse_panel_candidate(self, panel_mask, master_mask, origin, scale, pad):
        """在缩小面板上做带填充 CCORR；模板可越出右/下边界，不截断大平移。"""
        cfg = config.MAP_ALIGN
        radius = int(cfg.get("search_radius_px", 150))
        a = self.alignment_scale
        ph, pw = panel_mask.shape
        mh, mw = master_mask.shape
        ox, oy = origin
        center_x, center_y = ox + (mw - 1) / 2.0, oy + (mh - 1) / 2.0
        output_size = (max(1, int(round((pw + pad) * a))),
                       max(1, int(round((ph + pad) * a))))
        matrix = np.float32([
            [a * scale, 0, a * (1.0 - scale) * center_x],
            [0, a * scale, a * (1.0 - scale) * center_y],
        ])
        small = cv2.warpAffine(panel_mask.astype(np.float32), matrix, output_size,
                               flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        template_key = (id(master_mask), a)
        template = self._template_cache.get(template_key)
        if template is None:
            template = cv2.resize(master_mask.astype(np.float32),
                                  (max(1, int(round(mw * a))), max(1, int(round(mh * a)))),
                                  interpolation=cv2.INTER_AREA)
            self._template_cache[template_key] = template
        if small.shape[0] <= template.shape[0] or small.shape[1] <= template.shape[1]:
            return None
        response = cv2.matchTemplate(small, template, cv2.TM_CCORR_NORMED)
        response = np.nan_to_num(response, nan=0.0, posinf=0.0, neginf=0.0)
        rh, rw = response.shape
        xmin = max(0, int(np.floor((ox - radius) * a)))
        xmax = min(rw - 1, int(np.ceil((ox + radius) * a)))
        ymin = max(0, int(np.floor((oy - radius) * a)))
        ymax = min(rh - 1, int(np.ceil((oy + radius) * a)))
        if xmin > xmax or ymin > ymax:
            return None
        window = response[ymin:ymax + 1, xmin:xmax + 1]
        _min_value, best_score, _min_location, location = cv2.minMaxLoc(window)
        exclusion = max(2, int(round(32 * a)))

        def make_candidate(bx, by, score):
            return {
                "scale": float(scale), "coarse_score": float(score), "score": float(score),
                "tx": bx / a, "ty": by / a, "method": "panel_ccorr",
                "_small": small, "_template": template, "_alignment_scale": a,
            }

        bx, by = xmin + int(location[0]), ymin + int(location[1])
        base = make_candidate(bx, by, best_score)
        verified = self._verify_panel_candidate(None, None, None, None, base)
        yy, xx = np.mgrid[ymin:ymax + 1, xmin:xmax + 1]
        secondary = window[(np.abs(xx - bx) > exclusion) | (np.abs(yy - by) > exclusion)]
        second_score = float(secondary.max()) if secondary.size else 0.0
        raw_margin = float(best_score - second_score)
        if raw_margin >= 0.05 and verified["edge_consistency"] >= 0.75 and verified["containment"] >= 0.80:
            candidate = dict(verified, peak_margin=raw_margin,
                             peak_ratio=float(best_score / max(second_score, 1e-6)),
                             rank_score=float(best_score * (0.20 + 0.80 * verified["edge_consistency"])))
        else:
            # 孤立房/矩形房不能只信最大 CCORR：复核前 4 个独立峰的边缘证据。
            work = window.copy()
            ranked = []
            for _ in range(4):
                _min_value, peak_score, _min_location, peak_location = cv2.minMaxLoc(work)
                if not np.isfinite(peak_score) or peak_score <= 0:
                    break
                local_x, local_y = int(peak_location[0]), int(peak_location[1])
                peak_x, peak_y = xmin + local_x, ymin + local_y
                trial = make_candidate(peak_x, peak_y, peak_score)
                checked = self._verify_panel_candidate(None, None, None, None, trial)
                checked["rank_score"] = float(peak_score * (0.20 + 0.80 * checked["edge_consistency"]))
                ranked.append(checked)
                x_start, x_end = max(0, local_x - exclusion), min(work.shape[1], local_x + exclusion + 1)
                y_start, y_end = max(0, local_y - exclusion), min(work.shape[0], local_y + exclusion + 1)
                work[y_start:y_end, x_start:x_end] = -1.0
            ranked.sort(key=lambda item: item["rank_score"], reverse=True)
            if not ranked:
                return None
            candidate = ranked[0]
            second_rank = ranked[1]["rank_score"] if len(ranked) > 1 else 0.0
            candidate["peak_margin"] = float(candidate["rank_score"] - second_rank)
            candidate["peak_ratio"] = float(candidate["rank_score"] / max(second_rank, 1e-6))
        # 小图 ECC 只精修边缘复核后的主峰；拒绝跳峰或过大修正。
        bx = int(round(candidate["tx"] * a))
        by = int(round(candidate["ty"] * a))
        patch = small[by:by + template.shape[0], bx:bx + template.shape[1]]
        if patch.shape == template.shape:
            ecc_factor = float(config.MAP_ALIGN.get("ecc_downscale", 0.5))
            if not 0.25 <= ecc_factor <= 1.0:
                raise ValueError("ecc_downscale 必须在 [0.25,1.0]")
            ecc_patch, ecc_template = patch, template
            if ecc_factor != 1.0:
                ecc_patch = cv2.resize(patch, None, fx=ecc_factor, fy=ecc_factor,
                                       interpolation=cv2.INTER_AREA)
                ecc_template = cv2.resize(template, None, fx=ecc_factor, fy=ecc_factor,
                                          interpolation=cv2.INTER_AREA)
            scale_back = 1.0 / ecc_factor
            warp = np.float32([[1, 0, 0], [0, 1, 0]])
            try:
                _corr, refined = cv2.findTransformECC(
                    ecc_template, ecc_patch, warp, cv2.MOTION_TRANSLATION,
                    (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 15, 1e-4), None, 5)
                dx, dy = float(refined[0, 2]), float(refined[1, 2])
                max_shift = 1.5 * ecc_factor
                if (np.isfinite(dx) and np.isfinite(dy) and
                        abs(dx) <= max_shift and abs(dy) <= max_shift):
                    dx *= scale_back
                    dy *= scale_back
                    candidate["tx"] += dx / a
                    candidate["ty"] += dy / a
                    candidate["_ecc_delta"] = float(np.hypot(dx, dy))
                    candidate["method"] = "panel_ccorr+ecc"
            except cv2.error:
                pass
        candidate["_small"] = small
        candidate["_template"] = template
        candidate["_alignment_scale"] = a
        return candidate

    def _verify_panel_candidate(self, panel_mask, master_mask, origin, pad, candidate):
        """在 coarse 同分辨率验证包含度和墙线边缘，避免重复全图匹配。"""
        del panel_mask, master_mask, origin, pad
        small = candidate["_small"]
        template = candidate["_template"]
        a = candidate["_alignment_scale"]
        placed = cv2.warpAffine(
            template, np.float32([[1, 0, candidate["tx"] * a], [0, 1, candidate["ty"] * a]]),
            (small.shape[1], small.shape[0]), flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        input_bin = small > 0.5
        placed_bin = placed > 0.5
        inter = int((input_bin & placed_bin).sum())
        union = int((input_bin | placed_bin).sum())
        containment = float(inter / max(1, int(input_bin.sum())))
        iou = float(inter / max(1, union))
        # 局部揭示帧只在输入地板 bbox 附近验证墙线；避免每个候选都对整幅面板做距离变换。
        ys, xs = np.where(input_bin)
        if not len(xs):
            edge_consistency = 0.0
        else:
            margin = max(4, int(round(8 * a)))
            x0, x1 = max(0, int(xs.min()) - margin), min(small.shape[1], int(xs.max()) + margin + 1)
            y0, y1 = max(0, int(ys.min()) - margin), min(small.shape[0], int(ys.max()) + margin + 1)
            input_crop = input_bin[y0:y1, x0:x1]
            placed_crop = placed_bin[y0:y1, x0:x1]
            input_edges = cv2.Canny((input_crop * 255).astype(np.uint8), 50, 150) > 0
            master_edges = cv2.Canny((placed_crop * 255).astype(np.uint8), 50, 150) > 0
            distance = cv2.distanceTransform((~master_edges).astype(np.uint8), cv2.DIST_L2, 3)
            edge_consistency = (float((distance[input_edges] <= max(1.0, 3.0 * a)).mean())
                                if int(input_edges.sum()) else 0.0)
        clean = {key: value for key, value in candidate.items() if not key.startswith("_")}
        return dict(clean, containment=containment, iou=iou, edge_consistency=edge_consistency)


    def locate(self, frame, floor="f1", moving=False, prior_xy=None, prior_radius_px=0.0):
        if not config.MAP_ALIGN.get("panel_search", True):
            return self._locate_tight(frame, floor, moving)
        started = time.perf_counter()
        if frame is None:
            return self._failure("frame_missing", started)
        master, meta, master_mask = self._load(floor)
        ox, oy = (int(v) for v in meta["canvas_origin_in_reference_panel"])
        px, py, px1, py1 = MAP_PANEL
        read_location = getattr(self.reader, "read_location", None)
        data = (read_location(frame, roi=(px + 300, py + 100, px1, py + 860))
                if callable(read_location) else self.reader.read(frame))
        if not data.get("found"):
            return self._failure("map_not_open", started)
        view = data.get("view")
        if view != "fullview":
            return self._failure(f"view_{view or 'unknown'}", started)
        player = data.get("player") or {}
        center = player.get("center")
        if not center:
            return self._failure("player_missing", started)
        panel = frame[py:py1, px:px1]
        if panel.shape[:2] != (py1 - py, px1 - px):
            return self._failure("panel_size_mismatch", started)
        mask_scale = float(config.MAP_ALIGN.get("panel_mask_scale", 0.5))
        if mask_scale != 1.0:
            if not 0.25 <= mask_scale < 1.0:
                raise ValueError("panel_mask_scale 必须为 1.0 或 [0.25,1.0) 内数值")
            if config.MAP_ALIGN.get("panel_content_precrop", True):
                content = panel[100:860, 300:]
                small_panel = cv2.resize(content, None, fx=mask_scale, fy=mask_scale,
                                         interpolation=cv2.INTER_AREA)
                small_mask = floor_mask(small_panel, crop_ui=False)
                panel_mask = np.zeros(panel.shape[:2], dtype=bool)
                panel_mask[100:860, 300:] = cv2.resize(
                    small_mask, (content.shape[1], content.shape[0]),
                    interpolation=cv2.INTER_NEAREST).astype(bool)
            else:
                small_panel = cv2.resize(panel, None, fx=mask_scale, fy=mask_scale, interpolation=cv2.INTER_AREA)
                small_mask = floor_mask(small_panel, crop_ui=False)
                small_mask[:, :int(300 * mask_scale)] = 0
                small_mask[:int(100 * mask_scale), :] = 0
                small_mask[int(np.ceil(860 * mask_scale)):, :] = 0
                panel_mask = cv2.resize(small_mask, (panel.shape[1], panel.shape[0]),
                                        interpolation=cv2.INTER_NEAREST).astype(bool)
        else:
            panel_mask = floor_mask(panel, crop_ui=True).astype(bool)
        if int(panel_mask.sum()) < int(config.MAP_ALIGN.get("min_input_mask_px", 800)):
            return self._failure("empty_mask", started)
        gate_verdict = self.gate.observe(center, moving=moving)
        pin_distance = float(np.hypot(center[0] - 1086.0, center[1] - 539.0))
        pin_suspect = pin_distance <= 8.0
        pad = int(config.MAP_ALIGN.get("search_radius_px", 150)) + 8
        candidates = []
        cfg = config.MAP_ALIGN
        for scale in self.scales:
            coarse = self._coarse_panel_candidate(panel_mask, master_mask, (ox, oy), scale, pad)
            if coarse is None:
                continue
            # ECC 几乎未移动时可复用 coarse 质量；明显修正必须重算，防止缩放帧误停。
            candidate = (coarse if coarse.get("_ecc_delta", 0.0) <= 0.25 else
                         self._verify_panel_candidate(panel_mask, master_mask, (ox, oy), pad, coarse))
            candidates.append(candidate)
            strong_unique_scale = (
                candidate["score"] >= 0.75 and candidate["containment"] >= 0.80 and
                candidate["peak_margin"] >= 0.015 and candidate["peak_ratio"] >= 1.005 and
                candidate["edge_consistency"] >= 0.75)
            strong_local_scale = (
                candidate["score"] >= 0.08 and candidate["containment"] >= 0.80 and
                candidate["peak_margin"] >= 0.03 and candidate["peak_ratio"] >= 1.05 and
                candidate["edge_consistency"] >= 0.65)
            if strong_unique_scale or strong_local_scale:
                break
        if not candidates:
            return self._failure("empty_mask", started)
        candidates.sort(key=lambda c: c.get("rank_score", c["coarse_score"]) + 0.1 * min(c["peak_margin"], 0.2), reverse=True)
        prior = None
        if prior_xy is not None:
            try:
                prior = (float(prior_xy[0]), float(prior_xy[1]))
            except (TypeError, ValueError, IndexError):
                prior = None
        prior_radius = max(0.0, float(prior_radius_px or 0.0))
        mh, mw = master_mask.shape
        center_x, center_y = ox + (mw - 1) / 2.0, oy + (mh - 1) / 2.0
        player_panel = (float(center[0]) - px, float(center[1]) - py)
        if prior is not None and prior_radius > 0.0:
            def _prior_distance(candidate):
                s = candidate["scale"]
                gx = center_x + s * (player_panel[0] - center_x) - candidate["tx"]
                gy = center_y + s * (player_panel[1] - center_y) - candidate["ty"]
                return float(np.hypot(gx - prior[0], gy - prior[1]))
            candidates.sort(key=_prior_distance)
        best_failure = None
        prior_filtered = False
        prior_any_match = False
        for candidate in candidates:
            if best_failure is None or candidate["containment"] * candidate["score"] > best_failure["containment"] * best_failure["score"]:
                best_failure = candidate
            scale = candidate["scale"]
            mh, mw = master_mask.shape
            center_x, center_y = ox + (mw - 1) / 2.0, oy + (mh - 1) / 2.0
            player_panel = (float(center[0]) - px, float(center[1]) - py)
            global_x = center_x + scale * (player_panel[0] - center_x) - candidate["tx"]
            global_y = center_y + scale * (player_panel[1] - center_y) - candidate["ty"]
            outside = not (0 <= global_x < mw and 0 <= global_y < mh)
            prior_match = False
            if prior is not None and prior_radius > 0.0:
                if outside:
                    prior_filtered = True
                    continue
                distance = float(np.hypot(global_x - prior[0], global_y - prior[1]))
                if distance > prior_radius:
                    prior_filtered = True
                    continue
                prior_any_match = True
                # 早局只揭示 1~4 间房时，模板会有多个同分峰（真机 21:50 实测
                # non_unique_peak score=0.233）。先验位置是唯一能消歧的独立证据：
                # 落在先验半径内即视为唯一，只保留最基本的几何质量。
                prior_match = True
            unique = (candidate["peak_margin"] >= cfg.get("min_peak_margin", 0.025) and
                      candidate["peak_ratio"] >= cfg.get("min_peak_ratio", 1.005))
            quality = (candidate["score"] >= cfg.get("panel_min_score", 0.03) and
                       candidate["containment"] >= cfg.get("min_containment", 0.80) and
                       candidate["edge_consistency"] >= cfg.get("min_edge_consistency", 0.45))
            if prior_match:
                unique = True
                quality = (candidate["score"] >= cfg.get("panel_min_score", 0.03) and
                           candidate["containment"] >= cfg.get("prior_min_containment", 0.45))
            if not unique or not quality:
                continue
            # 钉位不是单帧判决；只有足够强的全图几何证据才能解除嫌疑。
            proof = (candidate["score"] >= 0.12 and candidate["containment"] >= 0.90 and
                     candidate["peak_margin"] >= 0.015 and candidate["edge_consistency"] >= 0.05)
            if config.MAP_ALIGN.get("strict_single_frame", True):
                if (pin_suspect or gate_verdict == "myloc") and not proof:
                    return self._failure("view_myloc_unconfirmed", started, score=candidate["score"],
                                         containment=candidate["containment"], iou=candidate["iou"],
                                         peak_margin=candidate["peak_margin"])
            elif gate_verdict == "myloc":
                return self._failure("view_myloc", started)
            if outside:
                return self._failure("player_outside_master", started, score=candidate["score"])
            self.failure_streak = 0
            return {
                "ok": True, "x": float(global_x), "y": float(global_y),
                "scale": float(scale), "score": float(candidate["score"]),
                "reason": None, "mode": "global", "failure_streak": 0,
                "containment": float(candidate["containment"]), "iou": float(candidate["iou"]),
                "edge_consistency": float(candidate["edge_consistency"]),
                "peak_margin": float(candidate["peak_margin"]), "peak_ratio": float(candidate["peak_ratio"]),
                "alignment": candidate["method"],
                "view_evidence": "panel_geometry" if pin_suspect else "reader_fullview",
                "panel_origin": [float(candidate["tx"]), float(candidate["ty"])],
                "player_screen": [float(center[0]), float(center[1])],
                "player_area": float(player.get("area") or 0.0),
                "prior_match": bool(prior_match),
                "elapsed_ms": (time.perf_counter() - started) * 1000.0,
            }
        reason = "non_unique_peak" if best_failure and best_failure["peak_margin"] < cfg.get("min_peak_margin", 0.025) else "low_score"
        if prior_filtered and not prior_any_match:
            reason = "prior_mismatch"
        return self._failure(reason, started, score=best_failure["score"] if best_failure else 0.0,
                             containment=best_failure["containment"] if best_failure else 0.0,
                             iou=best_failure["iou"] if best_failure else 0.0,
                             peak_margin=best_failure["peak_margin"] if best_failure else 0.0,
                             edge_consistency=best_failure["edge_consistency"] if best_failure else 0.0)

    def _locate_tight(self, frame, floor="f1", moving=False):
        started = time.perf_counter()
        if frame is None:
            return self._failure("frame_missing", started)
        master, meta, master_mask = self._load(floor)
        height, width = master.shape[:2]
        ox, oy = (int(v) for v in meta["canvas_origin_in_reference_panel"])
        px, py = MAP_PANEL[:2]
        x0, y0 = px + ox, py + oy
        read_location = getattr(self.reader, "read_location", None)
        data = (read_location(frame, roi=(x0, y0, x0 + width, y0 + height))
                if callable(read_location) else self.reader.read(frame))
        if not data.get("found"):
            return self._failure("map_not_open", started)
        view = data.get("view")
        if view != "fullview":
            return self._failure(f"view_{view or 'unknown'}", started)
        player = data.get("player") or {}
        center = player.get("center")
        if not center:
            return self._failure("player_missing", started)
        if self.gate.observe(center, moving=moving) == "myloc":
            return self._failure("view_myloc", started)

        crop = frame[y0:y0 + height, x0:x0 + width]
        crop_mask = floor_mask(crop, crop_ui=False)
        if crop.shape[:2] != (height, width) or crop_mask.shape != (height, width):
            return self._failure("panel_size_mismatch", started)
        if int(crop_mask.sum()) < 100:
            return self._failure("empty_mask", started)

        best = None
        small_size = (max(1, int(round(width * self.alignment_scale))),
                      max(1, int(round(height * self.alignment_scale))))
        small_master = cv2.resize(master_mask.astype(np.uint8), small_size,
                                  interpolation=cv2.INTER_NEAREST)
        for scale in self.scales:
            scaled_mask = _scale_about_center(crop_mask.astype(np.float32), scale) > 0.5
            if int(scaled_mask.sum()) < 100:
                continue
            small_scaled = cv2.resize(scaled_mask.astype(np.uint8), small_size,
                                      interpolation=cv2.INTER_NEAREST)
            transform = estimate_translation(small_master, small_scaled,
                                             small_master, small_scaled, refine=False)
            transform["dx"] /= self.alignment_scale
            transform["dy"] /= self.alignment_scale
            moved = warp_to_reference(scaled_mask.astype(np.uint8), width, height,
                                      transform["dx"], transform["dy"]) > 0
            inter = int((moved & master_mask).sum())
            union = int((moved | master_mask).sum())
            containment = float(inter / max(1, moved.sum()))
            iou = float(inter / max(1, union))
            candidate = dict(transform, scale=scale, containment=containment, iou=iou,
                             _scaled_mask=scaled_mask, _small_scaled=small_scaled)
            rank = candidate["score"] * candidate["iou"] * candidate["containment"]
            if best is None or rank > best[0]:
                best = (rank, candidate)
        if best is None:
            return self._failure("empty_mask", started)
        candidate = best[1]
        transform = estimate_translation(small_master, candidate["_small_scaled"],
                                         small_master, candidate["_small_scaled"], refine=True)
        transform["dx"] /= self.alignment_scale
        transform["dy"] /= self.alignment_scale
        moved = warp_to_reference(candidate["_scaled_mask"].astype(np.uint8), width, height,
                                  transform["dx"], transform["dy"]) > 0
        inter = int((moved & master_mask).sum())
        union = int((moved | master_mask).sum())
        containment = float(inter / max(1, moved.sum()))
        iou = float(inter / max(1, union))
        candidate = dict(transform, scale=candidate["scale"],
                         containment=containment, iou=iou)
        if (candidate["score"] < self.min_score or
                candidate["containment"] < self.min_containment or
                candidate["iou"] < self.min_iou):
            return self._failure("low_score", started, score=candidate["score"],
                                 containment=candidate["containment"], iou=candidate["iou"])

        scale = candidate["scale"]
        cx, cy = (width - 1) / 2.0, (height - 1) / 2.0
        local_x = float(center[0]) - x0
        local_y = float(center[1]) - y0
        global_x = cx + scale * (local_x - cx) + candidate["dx"]
        global_y = cy + scale * (local_y - cy) + candidate["dy"]
        if not (0 <= global_x < width and 0 <= global_y < height):
            return self._failure("player_outside_master", started, score=candidate["score"])
        self.failure_streak = 0
        return {
            "ok": True, "x": float(global_x), "y": float(global_y),
            "scale": float(scale), "score": float(candidate["score"]),
            "reason": None, "mode": "global", "failure_streak": 0,
            "containment": float(candidate["containment"]), "iou": float(candidate["iou"]),
            "alignment": candidate["method"],
            "player_screen": [float(center[0]), float(center[1])],
            "player_area": float(player.get("area") or 0.0),
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }
