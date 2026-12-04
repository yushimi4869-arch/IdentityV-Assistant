# -*- coding: utf-8 -*-
"""f11 关键帧目视联络表：肉眼确认「全览 / 我的位置」两种视图长什么样。
同时把 (1086,540) 与 x>1440 的候选区域一起画框，看它们到底是什么。
"""
import cv2, numpy as np, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
FR = os.path.join(ROOT, "logs", "_f11_frames")
P = (470, 60, 1520, 1000)

PICKS = ["frame_00020.png", "frame_00060.png", "frame_00084.png",
         "frame_00115.png", "frame_00147.png", "frame_00228.png"]

tiles = []
for nm in PICKS:
    f = os.path.join(FR, nm)
    img = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        print("missing", nm); continue
    v = cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA)
    cv2.putText(v, nm.replace("frame_", "").replace(".png", ""), (6, 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    # 标出地图面板框
    sx, sy = 640 / 1920.0, 360 / 1080.0
    cv2.rectangle(v, (int(P[0] * sx), int(P[1] * sy)), (int(P[2] * sx), int(P[3] * sy)),
                  (0, 255, 0), 1)
    tiles.append(v)

rows = []
for i in range(0, len(tiles), 2):
    a = tiles[i]
    b = tiles[i + 1] if i + 1 < len(tiles) else np.zeros_like(a)
    rows.append(np.hstack([a, b]))
sheet = np.vstack(rows)
cv2.imwrite(os.path.join(OUT, "f11_view_sheet.png"), sheet)
print("saved f11_view_sheet.png", sheet.shape)
