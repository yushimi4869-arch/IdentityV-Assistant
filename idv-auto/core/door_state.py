# -*- coding: utf-8 -*-
"""★★ 全览图「黄色竖线」门状态读取 —— ③ 主动开门的眼睛（2026-10-19 深夜）。

主人拍板（23:08）："门的最终效果确实是从全览图读「黄色竖线」门状态提前主动开门"。

证据（`pngshots/regions/黄色竖线*.png`，1920x1080 全览图，探测脚本 `.tmp_door_probe.py`）：
  · 未开启（直）：竖直黄条 质心(1055,577) 面积 259 细长度 5.34 主轴 90.0°
  · 已开启（斜）：斜黄条(≈45°)  质心(1161,589) 面积 274 细长度 4.99 主轴 50.0°
  · 门推一次永久开 ⇒ 状态只会 直→斜 单向翻转。

干扰排除（同帧实测，全部被下述判据滤掉）：
  · 玩家圆环标记：面积 1215~1283、细长度 1.06（圆）→ 面积上限 + 细长度下限滤
  · 左上角头像圈 (130,170)：面积 ~540、细长度 ~1.10 → 同上
  · 右上金币 (453,80)：面积 355、细长度 1.11 → 同上
  · 圆环边缘碎块：面积 63~189、细长度 ≤2.05 → 细长度下限滤

判据链（顺序）：HSV 黄带 → 连通域 → 面积窗 → 细长度（moments 协方差特征值比）
→ 主轴角度：**轴对齐（mod 90° 距 0/90 ≤ 18°）＝直＝未开启；斜（≈45°）＝已开启**。

⚠️ 帧口径：**BGR**（`core/capture.py` 通道，与 `hud.MapReader` 一致）。
⚠️ 全览图**会随玩家平移**（两样本同扇门坐标差 ~106px ⇒ 门坐标只在**当帧**内有效，
   跨拍比较必须连同当帧玩家位置一起读，本模块只报当帧读数，不做跨帧关联）。
"""
from __future__ import annotations

import math

import cv2
import numpy as np

# ---- 判据阈值（证据见模块 docstring；改动前先跑 tools/test_door_state.py）----
# ★★ 2026-10-20 中午（_s25 实锤·缩放档真相）：门/玩家标记随**地图缩放档**等比
#    缩放——门样本档（玩家标记 1215px）vs 路点档（玩家标记 98px）差 ~12 倍。
#    旧绝对面积窗在路点档全部漏检（门标记只有 ~21px²）⇒ 主动开门 0 触发的真因。
#    ⇒ 面积窗 × `scale`（=当帧玩家标记面积 / REF_PLAYER_AREA）；细长度/角度是
#      **形状量**不随缩放变，HSV 是颜色量也不变。
REF_PLAYER_AREA = 1215.0   # 门样本档的玩家标记面积（pngshots 黄色竖线样本实测）
AREA_MIN = 120          # 门条实测 259/274（样本档）；低于此多为碎块/反光
AREA_MAX = 700          # 玩家圆环 1215+ 被此挡住
ELONG_MIN = 3.0         # 门条 5.0+；干扰最高 2.05（形状不随缩放变）
ALIGN_TOL = 18.0        # 轴对齐容差：直=0°/90°，斜≈45~50°
HSV_LO = (15, 100, 140)   # 黄带下限（门条 HSV≈(21,149,246)，玩家标记同色系）
HSV_HI = (35, 255, 255)
SCALE_MIN, SCALE_MAX = 0.04, 3.0   # 比例尺护栏：防异常玩家面积把窗炸开
# ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：PC 全览「大地图面板」ROI（1920x1080）；
#   只扫面板内以排除左下小地图 / 左侧背景黄条假门。调用方传 None = 旧全屏扫（D006）。
MAP_PANEL_ROI = (470, 60, 1520, 1000)
# 全览缩到最小档（scale <= 0.15）时门黄线细且偏暗（PC 全览实测 S≈80 / V≈130），
# 旧 HSV_LO(S>=100, V>=140) 漏检；small_scale_relax=True 时改用下述低饱和下限补检。
SMALL_SCALE_MAX = 0.15
SMALL_SCALE_HSV_LO = (15, 75, 120)


def _axis_stats(sub_mask):
    """小窗二值图的 (质心xy, 面积, 细长度, 主轴角度deg[数学惯例,0=水平,90=竖直])。"""
    mom = cv2.moments(sub_mask, binaryImage=True)
    m00 = mom["m00"]
    if m00 <= 0:
        return None
    cx = mom["m10"] / m00
    cy = mom["m01"] / m00
    a = mom["mu20"] / m00          # x 方向方差
    b = mom["mu11"] / m00          # xy 协方差
    c = mom["mu02"] / m00          # y 方向方差
    tr = a + c
    disc = max((tr * tr) / 4.0 - (a * c - b * b), 0.0)
    root = math.sqrt(disc)
    l2 = max(tr / 2.0 - root, 1e-6)
    elong = math.sqrt((tr / 2.0 + root) / l2)
    # 长轴方向；mu11 取负 = 屏幕坐标(y向下) → 数学坐标(y向上)
    theta = 0.5 * math.atan2(-2.0 * b, a - c)      # (-90, 90]
    ang = math.degrees(theta) % 180.0
    return (cx, cy), int(m00), elong, ang


def read_doors(img_bgr, scale=1.0, *, map_roi=None, small_scale_relax=False):
    """从全览图 BGR 帧读门标记。返回 list[dict]：
        {"xy": (cx, cy), "open": bool, "angle": deg, "elong": float, "area": int}
    `scale` = 当帧玩家标记面积 / REF_PLAYER_AREA（缩放档比例尺；1.0 = 门样本档，
    路点档 ≈0.08）。面积窗按比例缩放；调用方（IndoorRoute._scan_doors）从
    `d["player"]["area"]` 取。缺省 1.0 = 旧行为（样本档校准）。
    `map_roi`：4 元组 `(x1, y1, x2, y2)` 画布像素，按图像宽高 clamp 后把 ROI 外的
    掩码像素置 0（输出坐标原点**不变**）；None = 旧全屏扫（D006 逐字节兼容）。
    `small_scale_relax`：仅当（夹紧后）`scale <= SMALL_SCALE_MAX` 时改用
    `SMALL_SCALE_HSV_LO` 补检 PC 全览小尺度细黄线门；False = 旧 HSV_LO（D006）。
    不在地图上 / 无门 / 非全览帧 ⇒ 返回 []（调用方自行门控 view 口径）。
    """
    if img_bgr is None:
        return []
    scale = max(SCALE_MIN, min(SCALE_MAX, float(scale or 1.0)))
    a_min = AREA_MIN * scale
    a_max = AREA_MAX * scale
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    lo = (SMALL_SCALE_HSV_LO
          if (small_scale_relax and scale <= SMALL_SCALE_MAX) else HSV_LO)
    m = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(HSV_HI, np.uint8))
    if map_roi:
        try:
            x1, y1, x2, y2 = (float(v) for v in map_roi)
            mh, mw = int(m.shape[0]), int(m.shape[1])
            xa, xb = int(min(x1, x2)), int(max(x1, x2))
            ya, yb = int(min(y1, y2)), int(max(y1, y2))
            xa, xb = max(0, xa), min(mw - 1, xb)
            ya, yb = max(0, ya), min(mh - 1, yb)
            keep = np.zeros_like(m)
            if xa <= xb and ya <= yb:
                keep[ya:yb + 1, xa:xb + 1] = m[ya:yb + 1, xa:xb + 1]
            m = keep
        except (TypeError, ValueError):
            pass
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    doors = []
    for i in range(1, n):
        x, y, w, h, area = st[i]
        if area < a_min or area > a_max:
            continue
        sub = (lab[y:y + h, x:x + w] == i).astype(np.uint8)
        stats = _axis_stats(sub)
        if stats is None:
            continue
        (cx, cy), n_px, elong, ang = stats
        if n_px < a_min or n_px > a_max:
            continue
        if elong < ELONG_MIN:
            continue
        off = min(ang % 90.0, 90.0 - (ang % 90.0))   # 距最近轴对齐角(0/90)的偏差
        doors.append({
            "xy": (x + cx, y + cy),
            "open": bool(off > ALIGN_TOL),           # 轴对齐=直=未开启
            "angle": round(ang, 1),
            "elong": round(elong, 2),
            "area": n_px,
        })
    return doors
