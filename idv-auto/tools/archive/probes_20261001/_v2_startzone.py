# -*- coding: utf-8 -*-
"""放大 V2 的 START 标注区与红绿交界区，确认起点定义。"""
import cv2, numpy as np, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
OUT = os.path.join(ROOT, "logs", "route_guide")
img = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)

regions = {
    "start_zone": (1180, 700, 1500, 950),   # START 白字 + 黄线右端
    "join_zone":  (880, 700, 1150, 900),    # 红绿交界 + 真金盘
}
tiles = []
for k, (x1, y1, x2, y2) in regions.items():
    c = img[y1:y2, x1:x2].copy()
    s = 3 if (x2 - x1) < 320 else 2
    c = cv2.resize(c, ((x2 - x1) * s, (y2 - y1) * s), interpolation=cv2.INTER_NEAREST)
    cv2.putText(c, "%s (%d,%d)-(%d,%d) x%d" % (k, x1, y1, x2, y2, s),
                (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
    tiles.append(c)
h = max(t.shape[0] for t in tiles)
tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 14, cv2.BORDER_CONSTANT, value=(40, 40, 40))
         for t in tiles]
cv2.imwrite(os.path.join(OUT, "v2_start_zone.png"), np.hstack(tiles))
print("saved v2_start_zone.png", [t.shape for t in tiles])
