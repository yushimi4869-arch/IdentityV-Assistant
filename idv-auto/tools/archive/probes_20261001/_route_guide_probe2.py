# -*- coding: utf-8 -*-
"""临时探针 2：裁放大 + MapReader 读数 + 视图判定。只读，不改任何东西。"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2           # noqa: E402
import numpy as np   # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
SRC = os.path.join(OUT, "guide_original.png")
ROUTE = os.path.join(OUT, "guide_route.webp")

img = cv2.imread(SRC)
route = cv2.imread(ROUTE)
print("原图", img.shape, "指引图", route.shape)
X1, Y1, X2, Y2 = hud.MAP_PANEL
print("MAP_PANEL =", hud.MAP_PANEL)

# ---------- ① MapReader 用生产判据读这张图 ----------
mr = hud.MapReader()
d = mr.read(img)
print("\n[MapReader.read]")
print("  found =", d["found"], " score = %.4f" % d["score"])
print("  player =", d["player"])
print("  chests =", d["chests"])
print("  rooms  =", d["rooms"])

# ---------- ② 面板内金黄像素数（判「我的位置」/「全览」）----------
hsv = cv2.cvtColor(hud_roi := img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
gold = cv2.inRange(hsv, np.array([14, 110, 140], np.uint8),
                   np.array([34, 255, 255], np.uint8))
print("\n[面板内金黄像素] =", int(gold.sum() // 255),
      "（=0 且能读到图 ⇒ 全览视图；>400 ⇒ 我的位置视图）")

# ---------- ③ 红线 / 绿线 mask（画在 route 图上）----------
b, g, r = (route[:, :, i].astype(int) for i in range(3))
red = ((r > 130) & (g < 110) & (b < 110)).astype(np.uint8)
green = ((g > 130) & (r < 110) & (b < 110)).astype(np.uint8)
red_panel = red[Y1:Y2, X1:X2]
print("\n[红线] 全图 %d px，其中面板内 %d px" % (int(red.sum()), int(red_panel.sum())))
print("[绿线] 全图 %d px" % int(green.sum()))

# 红线在面板内的 bbox（= 路线覆盖范围）
ys, xs = np.where(red_panel > 0)
if len(xs):
    print("  面板内红线 bbox = x %d..%d  y %d..%d（面板坐标）"
          % (xs.min(), xs.max(), ys.min(), ys.max()))
    print("  对应屏幕坐标 = x %d..%d  y %d..%d"
          % (xs.min() + X1, xs.max() + X1, ys.min() + Y1, ys.max() + Y1))

# ---------- ④ 裁放大 ----------
crops = {
    "zoom_whole_map": (750, 190, 1450, 850, 2),
    "zoom_top_room": (1020, 200, 1300, 400, 4),
    "zoom_big_room": (1030, 450, 1310, 680, 4),
    "zoom_start_green": (870, 720, 1130, 840, 4),
    "zoom_left_stairs": (760, 610, 1060, 730, 4),
    "zoom_view_btns": (1560, 900, 1919, 1080, 4),
}
for name, (x1, y1, x2, y2, k) in crops.items():
    for tag, source in (("", img), ("_r", route)):
        sub = source[y1:y2, x1:x2]
        if sub.size == 0:
            continue
        big = cv2.resize(sub, None, fx=k, fy=k, interpolation=cv2.INTER_NEAREST)
        cv2.imwrite(os.path.join(OUT, name + tag + ".png"), big)
print("\n裁剪已写入", OUT)
