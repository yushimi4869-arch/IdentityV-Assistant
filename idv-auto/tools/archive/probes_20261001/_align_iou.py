# -*- coding: utf-8 -*-
"""临时探针 Q：用 mask 互相关做**缩放+平移搜索**，判定各局地图是否同一张底图。

为什么不用 NCC：NCC 被大面积相同背景顶到 1.000（无区分度，已踩）。
为什么不用 phaseCorrelate：要求同尺寸，跨尺度会静默失败（已踩）。
本版：在 1/4 分辨率上暴力搜索 (scale, dx, dy)，用 **IoU** 打分（只对 mask，背景为 0）。

判据只看「地图内容」mask = 走廊蓝灰(H95-135,V62-150) ∪ 暖棕房间 —— 不含 3D 世界画面。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
"""
import itertools
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
PW, PH = X2 - X1, Y2 - Y1
K = 4                                    # 降采样倍数
W4, H4 = PW // K, PH // K

IMGS = {
    "A_指引图": os.path.join(OUT, "guide_original.png"),
    "B_0927_evac1": "pngshots/evac1/s02_011907.png",
    "C_0928_1125": "pngshots/map_f9/map_overview.png",
    "D_0928_1741": "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png",
    "E_0929_f11": "logs/_f11_frames/frame_00115.png",
}


def content_mask(img):
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm = (h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) & (v >= 85) & (v <= 165)
    cool = (h >= 95) & (h <= 135) & (v >= 62) & (v <= 150)
    m = (warm | cool).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return m


def ds(m):
    return cv2.resize(m, (W4, H4), interpolation=cv2.INTER_AREA) > 0.35


M = {}
for name, path in IMGS.items():
    if not os.path.exists(path):
        print("缺 %s" % path)
        continue
    img = cv2.imread(path)
    m = content_mask(img)
    M[name] = ds(m)
    print("%-14s 内容 %7d px ｜ 1/4 后 %6d px ｜ 占比 %.3f"
          % (name, int(m.sum()), int(M[name].sum()),
             M[name].sum() / float(W4 * H4)))

names = list(M)


def search(a, b, scales, rng=14, step=2):
    """在 b 的坐标系里找 a 的最佳 (scale, dx, dy)，返回 (IoU, scale, (dx,dy))。"""
    best = (0.0, 1.0, (0, 0))
    for sc in scales:
        w, h = max(8, int(W4 * sc)), max(8, int(H4 * sc))
        aa = cv2.resize(M[a].astype(np.uint8), (w, h),
                        interpolation=cv2.INTER_AREA) > 0
        pad = rng + 2
        canvas = np.zeros((H4 + 2 * pad + h, W4 + 2 * pad + w), bool)
        canvas[pad:pad + h, pad:pad + w] = aa
        for dy in range(-rng, rng + 1, step):
            for dx in range(-rng, rng + 1, step):
                y0, x0 = pad + dy, pad + dx
                if y0 < 0 or x0 < 0 or y0 + H4 > canvas.shape[0] or x0 + W4 > canvas.shape[1]:
                    continue
                sub = canvas[y0:y0 + H4, x0:x0 + W4]
                u = np.logical_or(sub, M[b]).sum()
                if u == 0:
                    continue
                v = np.logical_and(sub, M[b]).sum() / float(u)
                if v > best[0]:
                    best = (float(v), float(sc), (int(dx), int(dy)))
    return best


SC = [round(0.80 + 0.05 * i, 2) for i in range(13)]        # 0.80 ~ 1.40
print("\n==== 对齐后 IoU（同底图应显著高于异底图）====")
print("%-14s | %s" % ("", " ".join("%-20s" % n for n in names)))
for a in names:
    cells = []
    for b in names:
        if a == b:
            cells.append("%-20s" % "1.000 @1.00")
            continue
        v, sc, off = search(a, b, SC)
        cells.append("%-20s" % ("%.3f @%.2f" % (v, sc)))
    print("%-14s | %s" % (a, " ".join(cells)))

print("\n==== 未对齐 IoU（对照）====")
for a, b in itertools.combinations(names, 2):
    u = np.logical_or(M[a], M[b]).sum()
    print("  %-14s ↔ %-14s %.3f" % (a, b, np.logical_and(M[a], M[b]).sum() / u))

print("\n==== 各对最佳细节 ====")
for a, b in itertools.combinations(names, 2):
    v, sc, off = search(a, b, SC)
    print("  %-14s → %-14s IoU %.3f ｜ scale %.2f ｜ 平移 %s（1/4 尺度像素）"
          % (a, b, v, sc, off))
