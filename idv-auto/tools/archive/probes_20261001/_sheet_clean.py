# -*- coding: utf-8 -*-
"""临时探针 J：干净目视对照 —— 不带任何 mask，只把面板放大并排。

目的：目视回答「走廊/房间骨架逐局是否固定」，并看清「全览」与「我的位置」的关系。
⚠️ 上一版 `V>=62` 的 mask 抓到的是**面板里透出的 3D 世界画面**（大团块），
   所以 `f11->f12 Dice 0.997` 是假象，该判据已作废（教训：先目视再定量）。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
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
    ("A_guide_1001", os.path.join(OUT, "guide_original.png")),
    ("B_evac1_0927", "pngshots/evac1/s02_011907.png"),
    ("C_route0928_1125", "pngshots/map_f9/map_overview.png"),
    ("D_f11_0929_OV", "logs/_f11_frames/frame_00115.png"),
    ("E_f11_0929_MY", "logs/_f11_frames/frame_00114.png"),
    ("F_misc0928_1741", "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png"),
    ("G_f10_MY", "logs/_f10_frames/frame_00043.png"),
    ("H_f12_1001_102", "logs/_f12_frames/frame_00102.png"),
    ("I_f12_1001_163", "logs/_f12_frames/frame_00163.png"),
]

COLS, W = 3, 700
rows_of_tiles = []
tiles = []
for name, path in FRAMES:
    if not os.path.exists(path):
        print("缺 %s" % path)
        continue
    img = cv2.imread(path)
    if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
        print("读不了 %s" % path)
        continue
    p = img[Y1:Y2, X1:X2]
    d = mr.read(img)
    kind = "OV" if d["player"] is None else "MY"
    h = int(PH * (W / float(PW)))
    tile = cv2.resize(p, (W, h), interpolation=cv2.INTER_LANCZOS4)
    cv2.rectangle(tile, (0, 0), (W - 1, h - 1), (0, 255, 255), 2)
    cv2.putText(tile, "%s [%s] chests=%d rooms=%d" % (name, kind, len(d["chests"]),
                                                      len(d["rooms"])),
                (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 255), 2)
    if d["player"]:
        px, py = d["player"]["center"]
        sx, sy = W / float(PW), h / float(PH)
        cv2.circle(tile, (int((px - X1) * sx), int((py - Y1) * sy)), 12,
                   (0, 0, 255), 2)
    tiles.append(tile)
    print("%-20s %-3s chests=%d rooms=%d 暖棕面积=%s"
          % (name, kind, len(d["chests"]), len(d["rooms"]),
             [r["area"] for r in d["rooms"]][:3]))

for i in range(0, len(tiles), COLS):
    grp = tiles[i:i + COLS]
    while len(grp) < COLS:
        grp.append(np.zeros_like(tiles[0]))
    rows_of_tiles.append(np.hstack(grp))
sheet = np.vstack(rows_of_tiles)
cv2.imwrite(os.path.join(OUT, "sheet_clean.png"), sheet)
print("\n写入 logs/route_guide/sheet_clean.png  %s" % (sheet.shape,))
