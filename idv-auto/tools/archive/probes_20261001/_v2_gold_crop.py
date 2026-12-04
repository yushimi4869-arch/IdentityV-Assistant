# -*- coding: utf-8 -*-
"""裁切 V2 局部放大，人眼确认金盘（玩家标记）到底在哪个像素。
同时把 hue14-34/sat>=110/val>=140 命中的连通域全部列出，看是否被金色文字/箭头污染。"""
import cv2, numpy as np, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
OUT = os.path.join(ROOT, "logs", "route_guide")

# 中文路径，用 imdecode
buf = np.fromfile(SRC, dtype=np.uint8)
img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
print("shape", img.shape)

hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]

# 当前 hud.MAP_PLAYER_BAND 用的波段
m = ((H >= 14) & (H <= 34) & (S >= 110) & (V >= 140)).astype(np.uint8)
m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
n, lab, stats, cent = cv2.connectedComponentsWithStats(m, 8)
print("raw gold-band blobs:", n - 1)
rows = []
for i in range(1, n):
    x, y, w, h, a = stats[i]
    rows.append((a, x, y, w, h, cent[i]))
rows.sort(reverse=True)
for a, x, y, w, h, c in rows[:25]:
    print("  area=%6d bbox=(%4d,%4d,%3d,%3d) fill=%.2f cx,cy=(%.0f,%.0f)"
          % (a, x, y, w, h, a / (w * h), c[0], c[1]))

# 裁切热点
crops = {
    "mid": (1125, 592, 130),
    "text": (1261, 588, 130),
    "bot": (1072, 772, 130),
}
tiles = []
for k, (cx, cy, r) in crops.items():
    x1, y1 = max(0, cx - r), max(0, cy - r)
    x2, y2 = min(img.shape[1], cx + r), min(img.shape[0], cy + r)
    c = img[y1:y2, x1:x2].copy()
    cv2.putText(c, "%s (%d,%d)" % (k, cx, cy), (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255), 1)
    c = cv2.resize(c, (c.shape[1] * 3, c.shape[0] * 3), interpolation=cv2.INTER_NEAREST)
    tiles.append(c)
h = max(t.shape[0] for t in tiles)
tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 10, cv2.BORDER_CONSTANT, value=(40, 40, 40))
         for t in tiles]
cv2.imwrite(os.path.join(OUT, "v2_gold_crop.png"), np.hstack(tiles))
print("saved v2_gold_crop.png")
