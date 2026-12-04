# -*- coding: utf-8 -*-
"""临时探针 I：把「疑似同构」的帧并排看，排除判据假象。

疑点：内容 mask 覆盖率 f11/f12 = 0.696，但 V≥62 的分位只该占 ~0.40。
     若 mask 抓的是「面板外溢光晕」而非地图，0.997 就是假的。

只读 + 只写 `logs/route_guide/`。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
PW, PH = X2 - X1, Y2 - Y1
mr = hud.MapReader()

FRAMES = [
    ("guide", os.path.join(OUT, "guide_original.png")),
    ("f11_overview", "logs/_f11_frames/frame_00115.png"),
    ("f11_mypos", "logs/_f11_frames/frame_00114.png"),
    ("f11_mypos2", "logs/_f11_frames/frame_00223.png"),
    ("f12_mypos", "logs/_f12_frames/frame_00102.png"),
    ("f12_mypos2", "logs/_f12_frames/frame_00163.png"),
    ("f10_mypos", "logs/_f10_frames/frame_00043.png"),
    ("s66_0928", "pngshots/map_f9/map_overview.png"),
]
H = 470
tiles = []
for name, path in FRAMES:
    if not os.path.exists(path):
        print("缺", path)
        continue
    img = cv2.imread(path)
    if img is None:
        continue
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2]
    cover = float((v >= 62).sum()) / (PW * PH)
    d = mr.read(img)
    kind = "OV" if d["player"] is None else "MY"
    print("%-14s %-4s 覆盖(V>=62)=%.3f  V分位 p50=%d p90=%d  rows=%d"
          % (name, kind, cover, np.percentile(v, 50), np.percentile(v, 90),
             len(cv2.imread(path)[Y1:Y2, X1:X2])))
    k = H / float(PH)
    tile = cv2.resize(p, (int(PW * k), H), interpolation=cv2.INTER_AREA)
    cv2.putText(tile, "%s %s c=%.2f" % (name, kind, cover), (6, 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
    # 在 tile 上也画 V>=62 的 mask 轮廓，看它抓了什么
    small = cv2.resize((v >= 62).astype(np.uint8) * 255,
                       (tile.shape[1], tile.shape[0]), interpolation=cv2.INTER_NEAREST)
    tile[small > 0] = (tile[small > 0] * 0.35 + np.array([0, 0, 255]) * 0.65).astype(np.uint8)
    tiles.append(tile)

S = 3
rows = []
for i in range(0, len(tiles), S):
    grp = tiles[i:i + S]
    while len(grp) < S:
        grp.append(np.zeros_like(tiles[0]))
    rows.append(np.hstack(grp))
sheet = np.vstack(rows)
cv2.imwrite(os.path.join(OUT, "sheet_views.png"), sheet)
print("\n联系表 logs/route_guide/sheet_views.png  %s（红色 = V>=62 的 mask）"
      % (sheet.shape,))
