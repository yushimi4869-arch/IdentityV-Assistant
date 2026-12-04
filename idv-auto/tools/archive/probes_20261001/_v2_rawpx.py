# -*- coding: utf-8 -*-
"""沿穿过盘心的垂直线/水平线，逐像素打原始 HSV —— 定位"白扇形"的真实色值。

矛盾：目视（marker_zoom.png）扇形在盘**上方**，但 W/V 剖面都说**下方**更亮。
⇒ 我对"扇形长什么样/在哪"的判断必然有一处错。不再猜参数，直接读像素。

输出：
  ① 沿 x=cx, y 从 cy-56 到 cy+56 的逐行 HSV + BGR（每 2px）
  ② 沿 y=cy, x 从 cx-56 到 cx+56 的逐列
  ③ 邻域原图放大 8x（BGR 原色，不改任何通道）供人眼定位

⚠️ 只读。
"""
import cv2
import numpy as np
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


MARK = {"N1": (1069, 759), "X4": (1157, 800)}
FILES = {"N1": "MuMu-20261001-191358-359.png",
         "X4": "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"}

R = 56
for tag in ["N1", "X4"]:
    img = load(os.path.join(DIR, FILES[tag]))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    cx, cy = MARK[tag]
    print("=" * 104)
    print("### %s  盘心 (%d,%d)" % (tag, cx, cy))
    print("--- ① 垂直线 x=%d, y = cy-56 .. cy+56（每 2px） ---" % cx)
    print("   dy    B    G    R  |   H    S    V   |  W=V(255-S)/255")
    for dy in range(-R, R + 1, 2):
        y = cy + dy
        b, g, r = (int(v) for v in img[y, cx])
        h, s, v = (int(v) for v in hsv[y, cx])
        w = v * (255 - s) / 255.0
        mark = " <== 盘" if abs(dy) <= 8 else ""
        print("  %+4d  %3d  %3d  %3d  | %3d  %3d  %3d   | %6.1f%s" % (dy, b, g, r, h, s, v, w, mark))

    print("--- ② 水平线 y=%d, x = cx-56 .. cx+56（每 4px） ---" % cy)
    print("   dx    B    G    R  |   H    S    V   |  W")
    for dx in range(-R, R + 1, 4):
        x = cx + dx
        b, g, r = (int(v) for v in img[cy, x])
        h, s, v = (int(v) for v in hsv[cy, x])
        w = v * (255 - s) / 255.0
        print("  %+4d  %3d  %3d  %3d  | %3d  %3d  %3d   | %6.1f" % (dx, b, g, r, h, s, v, w))

    # ③ 放大原图
    sub = img[cy - R:cy + R, cx - R:cx + R]
    big = cv2.resize(sub, (R * 16, R * 16), interpolation=cv2.INTER_NEAREST)
    # 画网格（每 8px 一格）
    for k in range(0, R * 2, 8):
        cv2.line(big, (k * 8, 0), (k * 8, R * 16), (0, 90, 0), 1)
        cv2.line(big, (0, k * 8), (R * 16, k * 8), (0, 90, 0), 1)
        if k % 16 == 0:
            cv2.putText(big, str(k - R), (k * 8 + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 0), 1)
    cv2.drawMarker(big, (R * 8, R * 8), (0, 0, 255), cv2.MARKER_CROSS, 41, 2)
    cv2.putText(big, "%s 8x grid8" % tag, (8, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    imwrite_u(os.path.join(OUT, "px8_%s.png" % tag), big)
    print("  saved px8_%s.png\n" % tag)
