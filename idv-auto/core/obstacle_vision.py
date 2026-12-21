# -*- coding: utf-8 -*-
"""201209 三层避障升级 Batch 1：纯 OpenCV 3D 地板 / 障碍物快通道打分。

设计目标
--------
在 320x180 的 BGR 帧上以 <10ms（CPU 单线程）给出三类可直接消费的观测量：

1. 5 个水平扇区的"可行走地面"分数（0~1）与最佳转向角（`analyze_free_space`）；
2. 相邻两帧的光流步进验证，判断"按键是否真的推动了角色"（`measure_step_motion`）；
3. 2D 净空地图上的逃生方向，以及世界向量到 yaw 转角的换算
   （`compute_map_open_direction` / `yaw_delta_deg`）。

零外部模型依赖：只用 OpenCV + NumPy。接口预留可插拔估算器
`FreeSpaceEstimator`，后续可整体替换为 ONNX 单目深度 / 地面分割模型，
调用方（`core/node_nav` / `tasks/states`）不需要改任何一行。

坐标约定（与项目已验证的正交模型一致）
------------------------------------
* 画布系 y 向下；`right_of(vec_w) = (-wy, wx)`。
* 顺时针右转 = `atan2` 角度增大 = `+deg`。
* `SECTOR_ANGLES_DEG` 以正前方 0° 为基准，左负右正。

多线索打分（每个扇区独立）
------------------------
* `vert_bar`  竖直边缘占比（立柱 / 墙板 / 柜门）→ 扣分；
* `horiz_bar` 水平边缘占比（踢脚线 / 桌沿贴脸）→ 扣分；
* `diag_flr`  斜向边缘占比（地砖 / 木地板纹理）→ 加分；
* `reach`     自下而上首个强水平边缘距画面底部的归一化高度（地面纵深）→ 加分；
* `flat_pen`  中部低纹理惩罚（贴脸纯色墙）→ 扣分。

红线：本模块只读帧、只算数，不读游戏内存、不发任何真机输入。
"""
from __future__ import annotations

import math

import cv2
import numpy as np

# 5 个水平扇区中心角（左负右正，单位：度）
SECTOR_ANGLES_DEG = (-36.0, -18.0, 0.0, 18.0, 36.0)
# 打分帧尺寸（width, height）
DEFAULT_FRAME_SIZE = (320, 180)
# 光流帧尺寸（width, height）
DEFAULT_FLOW_SIZE = (160, 90)

# 扇区 x 边界（跳过左右 HUD 区），与 DEFAULT_FRAME_SIZE 绑定
_SECTOR_BOUNDS = ((20, 76), (76, 132), (132, 188), (188, 244), (244, 300))
# 中部判据带 y=38..112
_MID_BAND = (38, 112)
# 斜向地板判据带 y=52..148
_FLOOR_BAND = (52, 148)
# reach 判据带 y=44..144
_REACH_BAND = (44, 144)
# 角色轮廓屏蔽区（打分帧 180x320 固定像素）
_CHAR_MASK_Y = (86, 172)
_CHAR_MASK_X = (114, 174)
# 光流有效区 y=18..76, x=12..148；角色区 y=42..86, x=56..90 剔除
_FLOW_Y = (18, 76)
_FLOW_X = (12, 148)
_FLOW_CHAR_Y = (42, 86)
_FLOW_CHAR_X = (56, 90)

_EPS = 1e-6


def _invalid_free_space(reason="invalid_frame"):
    """无效帧的统一返回（字段与下游约定一致，禁止缺键）。"""
    return {
        "valid": False,
        "sectors": [],
        "center_score": 0.0,
        "center_blocked": False,
        "best_idx": 2,
        "best_score": 0.0,
        "best_turn_deg": 0.0,
        "ranked_turns": [],
        "reason": reason,
    }


def _as_bgr_frame(frame_bgr, *, min_h=2, min_w=2):
    """None / 非 ndarray / 非 3 通道 / 尺寸不足 → None。"""
    if frame_bgr is None or not isinstance(frame_bgr, np.ndarray):
        return None
    if frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
        return None
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    if h < min_h or w < min_w:
        return None
    return frame_bgr


def _as_vec2(value):
    """把 `(x, y)` / `[x, y]` / `{"x":..,"y":..}` 归一成有限浮点二元组。"""
    if value is None:
        return None
    if isinstance(value, dict):
        value = (value.get("x"), value.get("y"))
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, IndexError, ValueError, KeyError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return x, y


def _gray_resized(frame_bgr, size):
    """BGR → 灰度 uint8，并缩放到 `size=(w, h)`。"""
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    tw, th = int(size[0]), int(size[1])
    if (w, h) != (tw, th):
        interp = cv2.INTER_AREA if tw * th < w * h else cv2.INTER_LINEAR
        frame_bgr = cv2.resize(frame_bgr, (tw, th), interpolation=interp)
    return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)


def _masked_frac(hit_mask, valid_mask):
    """`hit_mask` 在 `valid_mask` 内的占比；无有效像素返回 0.0。"""
    n_valid = int(np.count_nonzero(valid_mask))
    if n_valid <= 0:
        return 0.0
    return float(np.count_nonzero(hit_mask & valid_mask)) / float(n_valid)


def _reach_score(gy, char_mask, x0, x1, diag_flr):
    """自下而上首个强水平边缘距画面底部的归一化高度（0~1）。

    仅统计有效像素数 >= max(4, int(0.25*(x1-x0))) 的行，阈值
    `thr = max(24.0, percentile(row_h[ok_rows], 80))`。无命中时，
    斜向地板纹理 >= 0.22 给 0.65（贴脸纯色墙没有斜纹则给 0.0，
    避免把纯色墙误判成开阔地面）。
    """
    y0, y1 = _REACH_BAND
    sub_gy = gy[y0:y1, x0:x1]
    sub_valid = ~char_mask[y0:y1, x0:x1]
    n_rows = y1 - y0
    min_px = max(4, int(0.25 * (x1 - x0)))
    counts = sub_valid.sum(axis=1)
    ok_rows = counts >= min_px
    if not bool(ok_rows.any()):
        return 0.65 if diag_flr >= 0.22 else 0.0
    # 按行向量化求有效像素 gy 均值（等价于逐行 row.mean()，但避免
    # 100 行 × 5 扇区的 Python 循环开销）
    sums = sub_gy.sum(axis=1, where=sub_valid, dtype=np.float64)
    row_h = np.divide(sums, counts, out=np.zeros(n_rows, np.float64),
                      where=counts > 0)
    thr = max(24.0, float(np.percentile(row_h[ok_rows], 80)))
    for i in range(n_rows - 1, -1, -1):
        if bool(ok_rows[i]) and float(row_h[i]) > thr:
            # 自下而上的首个命中：距底部的高度归一化
            return float(n_rows - 1 - i) / float(n_rows)
    return 0.65 if diag_flr >= 0.22 else 0.0


class FreeSpaceEstimator:
    """可行走空间估算器接口。

    默认实现 `OpenCVFreeSpaceEstimator` 用纯 OpenCV 多线索打分；后续可
    新增 `OnnxDepthEstimator(FreeSpaceEstimator)` 之类子类，只需覆写
    `_analyze_gray`（帧尺寸归一与无效帧守卫由基类 `analyze` 统一处理），
    `analyze_free_space(..., estimator=...)` 即可无缝切换。

    子类也可以直接覆写 `analyze`，但此时必须自行保证返回字段完整。
    """

    def analyze(self, frame_bgr, *, center_blocked_th=0.34, sector_margin=0.08):
        """返回 5 扇区地板分数、最佳转向角等；无效帧返回固定字典。"""
        frame = _as_bgr_frame(frame_bgr, min_h=40, min_w=60)
        if frame is None:
            return _invalid_free_space()
        gray = _gray_resized(frame, DEFAULT_FRAME_SIZE).astype(np.float32)
        return self._analyze_gray(
            gray,
            center_blocked_th=float(center_blocked_th),
            sector_margin=float(sector_margin),
        )

    def _analyze_gray(self, gray, *, center_blocked_th, sector_margin):
        raise NotImplementedError(
            "FreeSpaceEstimator 子类必须实现 _analyze_gray 或覆写 analyze"
        )


class OpenCVFreeSpaceEstimator(FreeSpaceEstimator):
    """默认纯 OpenCV 实现：Sobel 边缘分向 + 地面纵深 + 纹理平坦度惩罚。"""

    def _analyze_gray(self, gray, *, center_blocked_th=0.34, sector_margin=0.08):
        gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
        gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
        mag = np.hypot(gx, gy)
        ang = np.degrees(np.arctan2(gy, gx + _EPS))

        char_mask = np.zeros(gray.shape[:2], dtype=bool)
        char_mask[_CHAR_MASK_Y[0]:_CHAR_MASK_Y[1],
                  _CHAR_MASK_X[0]:_CHAR_MASK_X[1]] = True

        sectors = []
        details = []
        for x0, x1 in _SECTOR_BOUNDS:
            mid = (slice(_MID_BAND[0], _MID_BAND[1]), slice(x0, x1))
            mid_valid = ~char_mask[mid]
            gx_mid = gx[mid]
            gy_mid = gy[mid]
            mag_mid = mag[mid]
            vert_bar = _masked_frac(
                (gx_mid > 1.7 * gy_mid) & (mag_mid > 40.0), mid_valid)
            horiz_bar = _masked_frac(
                (gy_mid > 1.7 * gx_mid) & (mag_mid > 40.0), mid_valid)

            flr = (slice(_FLOOR_BAND[0], _FLOOR_BAND[1]), slice(x0, x1))
            flr_valid = ~char_mask[flr]
            ang_flr = ang[flr]
            mag_flr = mag[flr]
            diag_flr = _masked_frac(
                (ang_flr >= 18.0) & (ang_flr <= 72.0) & (mag_flr > 18.0),
                flr_valid)

            reach = _reach_score(gy, char_mask, x0, x1, diag_flr)

            mid_vals = gray[mid][mid_valid]
            std_mid = float(mid_vals.std()) if mid_vals.size else 0.0
            flat_pen = max(0.0, (16.0 - std_mid) / 16.0) * 0.30

            score = (0.35 * min(1.0, diag_flr * 3.8)
                     + 0.30 * reach
                     + 0.35 * (1.0 - min(1.0, vert_bar * 5.0 + horiz_bar * 2.5))
                     - flat_pen)
            score = float(np.clip(score, 0.0, 1.0))

            sectors.append(score)
            details.append({
                "x0": x0,
                "x1": x1,
                "vert_bar": vert_bar,
                "horiz_bar": horiz_bar,
                "diag_flr": diag_flr,
                "reach": float(reach),
                "std_mid": std_mid,
                "flat_pen": float(flat_pen),
                "score": score,
            })

        best_idx = int(np.argmax(sectors))
        best_score = float(sectors[best_idx])
        center_score = float(sectors[2])
        center_blocked = bool(
            center_score < center_blocked_th
            or (best_score - center_score) >= sector_margin)
        best_turn_deg = float(SECTOR_ANGLES_DEG[best_idx]) if center_blocked else 0.0
        ranked_turns = sorted(
            [(float(angle), float(score))
             for angle, score in zip(SECTOR_ANGLES_DEG, sectors)],
            key=lambda item: item[1], reverse=True)

        return {
            "valid": True,
            "sectors": [float(score) for score in sectors],
            "center_score": center_score,
            "center_blocked": center_blocked,
            "best_idx": best_idx,
            "best_score": best_score,
            "best_turn_deg": best_turn_deg,
            "ranked_turns": ranked_turns,
            "details": details,
            "reason": "ok",
        }


def _coerce_free_space_result(result):
    """插件返回结果的最小字段兜底（不改变有效结果）。"""
    if not isinstance(result, dict):
        return _invalid_free_space("estimator_error")
    out = dict(result)
    sectors = out.get("sectors")
    try:
        sectors = [float(score) for score in (sectors or [])]
    except (TypeError, ValueError):
        sectors = []
    out["sectors"] = sectors
    out.setdefault("valid", bool(sectors))
    out.setdefault("center_score", float(sectors[2]) if len(sectors) >= 5 else 0.0)
    out.setdefault("center_blocked", False)
    out.setdefault("best_idx", 2)
    out.setdefault("best_score", 0.0)
    out.setdefault("best_turn_deg", 0.0)
    if "ranked_turns" not in out:
        ranked = sorted(
            [(float(angle), score)
             for angle, score in zip(SECTOR_ANGLES_DEG, sectors)],
            key=lambda item: item[1], reverse=True)
        out["ranked_turns"] = ranked
    return out


def analyze_free_space(frame_bgr, *, center_blocked_th=0.34,
                       sector_margin=0.08, estimator=None):
    """5 扇区地板/障碍物打分入口。

    参数
    ----
    frame_bgr : np.ndarray | None
        任意分辨率 3 通道 BGR 帧；None / 非 3 通道 / 高<40 或宽<60 返回无效字典。
    center_blocked_th : float
        正前方扇区（index=2）低于该分数即视为被挡。
    sector_margin : float
        最佳扇区比正前方高出该差值时，同样视为需要转向。
    estimator : FreeSpaceEstimator | None
        可插拔估算器；None 时使用默认 `OpenCVFreeSpaceEstimator`。
    """
    est = estimator
    if est is None or not callable(getattr(est, "analyze", None)):
        est = OpenCVFreeSpaceEstimator()
    result = est.analyze(
        frame_bgr,
        center_blocked_th=float(center_blocked_th),
        sector_margin=float(sector_margin),
    )
    return _coerce_free_space_result(result)


def measure_step_motion(prev_bgr, curr_bgr, *,
                        min_flow_px=1.2, min_diff_frac=0.04):
    """双帧光流步进验证：区分"真走了"与"按键空转/画面静止"。

    返回字段：`valid`, `moved`, `flow_mag`（有效区 75 分位光流模长）,
    `floor_flow_y`（下半区 y 向中位光流）, `diff_frac`（灰度差 >20 的占比）。
    """
    empty = {
        "valid": False,
        "moved": False,
        "flow_mag": 0.0,
        "floor_flow_y": 0.0,
        "diff_frac": 0.0,
    }
    prev = _as_bgr_frame(prev_bgr)
    curr = _as_bgr_frame(curr_bgr)
    if prev is None or curr is None:
        return dict(empty)
    if tuple(prev.shape) != tuple(curr.shape):
        return dict(empty)

    g0 = _gray_resized(prev, DEFAULT_FLOW_SIZE)
    g1 = _gray_resized(curr, DEFAULT_FLOW_SIZE)

    flow = cv2.calcOpticalFlowFarneback(
        g0, g1, None, 0.5, 2, 9, 2, 5, 1.1, 0)
    fx = flow[..., 0]
    fy = flow[..., 1]

    h, w = int(g0.shape[0]), int(g0.shape[1])
    valid = np.zeros((h, w), dtype=bool)
    valid[_FLOW_Y[0]:_FLOW_Y[1], _FLOW_X[0]:_FLOW_X[1]] = True
    valid[_FLOW_CHAR_Y[0]:_FLOW_CHAR_Y[1],
          _FLOW_CHAR_X[0]:_FLOW_CHAR_X[1]] = False
    if not bool(valid.any()):
        return dict(empty)

    flow_mag = float(np.percentile(np.hypot(fx, fy)[valid], 75))
    lower = valid[45:76, :]
    if bool(lower.any()):
        floor_flow_y = float(np.median(fy[45:76, :][lower]))
    else:
        floor_flow_y = 0.0
    diff = np.abs(g1.astype(np.float32) - g0.astype(np.float32))
    diff_frac = float(np.mean(diff[valid] > 20.0))

    moved = bool(flow_mag >= float(min_flow_px)
                 and diff_frac >= float(min_diff_frac))
    return {
        "valid": True,
        "moved": moved,
        "flow_mag": flow_mag,
        "floor_flow_y": floor_flow_y,
        "diff_frac": diff_frac,
    }


def _map_fail(reason):
    return {
        "ok": False,
        "best_deg": 0.0,
        "best_vec": (0.0, 0.0),
        "ranked_dirs": [],
        "reason": reason,
    }


def compute_map_open_direction(graph, xy, *, radii=(12.0, 20.0, 28.0, 36.0),
                               blocked_dir=None):
    """在 2D 净空地图上找逃生方向（8 方向、多半径采样）。

    y 向下画布系：0°=东、90°=南、135°=西南、180°=西、225°=西北……
    评分 = Σ 半径点 `clearance`，出界或不可走扣 20.0；若给出单位向量
    `blocked_dir=(ux, uy)`（例如刚撞墙的来向），同向再扣 15.0。
    """
    walkable = getattr(graph, "walkable", None)
    clearance = getattr(graph, "clearance", None)
    if (not isinstance(walkable, np.ndarray)
            or not isinstance(clearance, np.ndarray)):
        return _map_fail("graph_invalid")
    h, w = int(walkable.shape[0]), int(walkable.shape[1])
    if tuple(clearance.shape[:2]) != (h, w):
        return _map_fail("graph_invalid")

    pos = _as_vec2(xy)
    if pos is None:
        return _map_fail("xy_invalid")

    rs = []
    for radius in radii or ():
        try:
            radius = float(radius)
        except (TypeError, ValueError):
            continue
        if math.isfinite(radius) and radius > 0.0:
            rs.append(radius)
    if not rs:
        return _map_fail("radii_invalid")

    blk = _as_vec2(blocked_dir) if blocked_dir is not None else None
    if blk is not None:
        norm = math.hypot(blk[0], blk[1])
        blk = (blk[0] / norm, blk[1] / norm) if norm > 1e-9 else None

    ranked_dirs = []
    for deg in (0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0):
        rad = math.radians(deg)
        dx, dy = math.cos(rad), math.sin(rad)
        score = 0.0
        for radius in rs:
            xi = int(round(pos[0] + dx * radius))
            yi = int(round(pos[1] + dy * radius))
            if 0 <= xi < w and 0 <= yi < h and bool(walkable[yi, xi]):
                score += float(clearance[yi, xi])
            else:
                score -= 20.0
        if blk is not None:
            score -= 15.0 * max(0.0, dx * blk[0] + dy * blk[1])
        ranked_dirs.append((float(deg), float(score)))

    ranked_dirs.sort(key=lambda item: item[1], reverse=True)
    best_deg = float(ranked_dirs[0][0])
    rad = math.radians(best_deg)
    return {
        "ok": True,
        "best_deg": best_deg,
        "best_vec": (float(math.cos(rad)), float(math.sin(rad))),
        "ranked_dirs": ranked_dirs,
    }


def yaw_delta_deg(vec_w, target_vec):
    """把世界向量 `vec_w` 旋向 `target_vec` 的最小有符号转角，范围 (-180, 180]。

    与 `right_of(vec_w) = (-wy, wx)` 的正交模型一致：y 向下画布系中，
    顺时针右转 = `atan2` 角度增大 = `+deg`。任一向量非法/零长返回 0.0。
    """
    current = _as_vec2(vec_w)
    target = _as_vec2(target_vec)
    if current is None or target is None:
        return 0.0
    if math.hypot(current[0], current[1]) <= 1e-9:
        return 0.0
    if math.hypot(target[0], target[1]) <= 1e-9:
        return 0.0
    cur_deg = math.degrees(math.atan2(current[1], current[0]))
    tgt_deg = math.degrees(math.atan2(target[1], target[0]))
    delta = (tgt_deg - cur_deg + 180.0) % 360.0 - 180.0
    if delta <= -180.0:
        delta += 360.0
    return float(delta)


# ★ 2026-12-07 b36 P0-1：低矮障碍（桌椅/沙发/低栏/门前杂物）判据带（320x180 坐标系）
_LOW_OBS_X = (80, 240)
_LOW_OBS_UPPER_Y = (32, 82)
_LOW_OBS_LOWER_Y = (92, 162)


def detect_low_obstacle(frame_bgr, *, lower_blocked_th=0.42,
                        upper_open_th=0.38):
    """纯 OpenCV 识别正前方「低矮障碍」（下半屏受阻、上半屏通透）。

    用途：区分「可跳跃越过的桌椅/沙发/矮柜」与「不可跳跃的满高墙壁/纯色贴脸/空旷地面」。
    * 空白或纯色测试帧：`std_upper≈0` 且无下半边缘 → `is_low_obstacle=False`（零误触发）。
    * 满高墙/贴脸立柱：上半屏低纹理或高竖直墙边 → `upper_open < upper_open_th` → False。
    * 桌椅/沙发等低矮家具：下半屏存在明显横边/结构边缘且地板纵深短、上半屏可见房间纵深
      → `lower_blocked >= lower_blocked_th` 且 `upper_open >= upper_open_th` → True。
    红线：只读帧、只算数，不发输入。
    """
    invalid = {
        "valid": False,
        "is_low_obstacle": False,
        "lower_blocked": 0.0,
        "upper_open": 0.0,
        "lower_reach": 0.0,
        "upper_vert_bar": 0.0,
        "reason": "invalid_frame",
    }
    frame = _as_bgr_frame(frame_bgr, min_h=40, min_w=60)
    if frame is None:
        return dict(invalid)
    gray = _gray_resized(frame, DEFAULT_FRAME_SIZE).astype(np.float32)
    gx = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    gy = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    mag = np.hypot(gx, gy)

    char_mask = np.zeros(gray.shape[:2], dtype=bool)
    char_mask[_CHAR_MASK_Y[0]:_CHAR_MASK_Y[1],
              _CHAR_MASK_X[0]:_CHAR_MASK_X[1]] = True

    x0, x1 = _LOW_OBS_X
    uy0, uy1 = _LOW_OBS_UPPER_Y
    ly0, ly1 = _LOW_OBS_LOWER_Y

    # 上半视野（越过低矮家具看房间纵深）：纯色贴脸墙、密集竖直墙边或满屏杂乱纹理 → 不可跳越
    up = (slice(uy0, uy1), slice(x0, x1))
    std_upper = float(gray[up].std())
    gx_u, gy_u, mag_u = gx[up], gy[up], mag[up]
    upper_vert_bar = float(np.mean((gx_u > 1.7 * gy_u) & (mag_u > 40.0)))
    upper_horiz_bar = float(np.mean((gy_u > 1.5 * gx_u) & (mag_u > 35.0)))
    flat_scale = min(1.0, max(0.0, (std_upper - 4.0) / 12.0))
    upper_open = float(np.clip(
        (1.0 - min(1.0, upper_vert_bar * 4.2 + upper_horiz_bar * 1.8))
        * flat_scale,
        0.0, 1.0))

    # 下半近景（剔除角色轮廓）：存在明显高于上半屏的水平障碍边且地板纵深短 → 低矮障碍
    low = (slice(ly0, ly1), slice(x0, x1))
    low_valid = ~char_mask[low]
    gx_l, gy_l, mag_l = gx[low], gy[low], mag[low]
    lower_horiz = _masked_frac(
        (gy_l > 1.5 * gx_l) & (mag_l > 35.0), low_valid)
    lower_edge = _masked_frac(mag_l > 35.0, low_valid)
    lower_reach = float(_reach_score(gy, char_mask, 112, 208, 0.0))

    asym_ok = bool(lower_horiz >= max(0.035, upper_horiz_bar * 1.35 + 0.015))
    if asym_ok and lower_reach <= 0.35:
        lower_blocked = float(np.clip(
            0.45 * (1.0 - lower_reach)
            + 0.35 * min(1.0, lower_horiz * 4.0)
            + 0.20 * min(1.0, lower_edge * 2.5),
            0.0, 1.0))
    else:
        lower_blocked = 0.0

    is_low = bool(
        asym_ok
        and lower_blocked >= float(lower_blocked_th)
        and upper_open >= float(upper_open_th))
    return {
        "valid": True,
        "is_low_obstacle": is_low,
        "lower_blocked": lower_blocked,
        "upper_open": upper_open,
        "lower_reach": lower_reach,
        "lower_horiz": lower_horiz,
        "upper_horiz": upper_horiz_bar,
        "upper_vert_bar": upper_vert_bar,
        "reason": "ok",
    }
