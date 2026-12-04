# -*- coding: utf-8 -*-
"""把一张开图帧的关键区域放大 + 打印 MapReader 细粒度诊断。**只读、只存图。**

用途：`MapReader` 读不到 player / 宝箱时，别靠肉眼猜 —— 用它把
      · 地图面板整体
      · 同心圆靶环区域
      · 左上雷达（对照：那儿的金黄标记一定是"雷达上的东西"）
      · 右下图标签（「全览」/「我的位置」图标落点）
    逐块放大，并列出**金黄候选**与**亮白候选**的（面积, 质心, bbox）。

用法：
    python tools/map_frame_inspect.py logs/nav_probe/nav_01_found1.png
    python tools/map_frame_inspect.py pngshots/map_f9/map_room_chests.png
输出：logs/nav_probe/zoom/*.png + stdout 诊断
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402


def save(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "logs/nav_probe/nav_03_found1.png"
    outdir = "logs/nav_probe/zoom"
    os.makedirs(outdir, exist_ok=True)

    img = capture.imread_true(src)   # ★ 走真彩通道
    print("shape", img.shape, "dtype", img.dtype)

    h, w = img.shape[:2]

    # 1) 地图面板整体（实测边界 ≈ x 580..1650, y 145..945）
    panel = img[145:945, 580:1650]
    save(os.path.join(outdir, "panel.png"), panel)

    # 2) 同心圆靶环区域（中心 ≈ (1164, 524)）
    ring = img[304:744, 944:1384]
    save(os.path.join(outdir, "ring_x2.png"),
         cv2.resize(ring, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))

    # 3) 左上雷达（对照：那儿的金黄标记一定是"雷达上的东西"）
    radar = img[60:260, 60:260]
    save(os.path.join(outdir, "radar_x3.png"),
         cv2.resize(radar, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST))

    # 4) 右下两个按钮（全览 / 我的位置）—— 4 倍看清图标落点
    btns = img[930:1025, 1630:1920]
    save(os.path.join(outdir, "btns_x4.png"),
         cv2.resize(btns, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST))
    # 图标亮斑质心（在两个按钮的图标带 y 945..1015 里找）
    band = img[945:1015, 1630:1920]
    g = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    m = cv2.inRange(g, 120, 255)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    nn, ll, ss, cc = cv2.connectedComponentsWithStats(m, 8)
    cand = sorted([(int(ss[i, 4]), (round(cc[i][0] + 1630, 1), round(cc[i][1] + 945, 1)),
                    (int(ss[i, 0] + 1630), int(ss[i, 1] + 945),
                     int(ss[i, 2]), int(ss[i, 3])))
                   for i in range(1, nn) if ss[i, 4] > 200], reverse=True)
    print("右下图标签亮斑（面积, 质心, bbox）:")
    for c in cand[:8]:
        print("   ", c)

    # ---- MapReader 细粒度诊断 ----
    r = hud.MapReader()
    d = r.read(img)
    print("MapReader:", {k: v for k, v in d.items() if k != "rooms" and k != "chests"})

    # 玩家标记：金黄 H∈[14,34] S≥110 V≥140
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, np.array([14, 110, 140]), np.array([34, 255, 255]))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(m, 8)
    blobs = sorted([(int(stats[i, 4]), tuple(np.round(cent[i], 1)))
                    for i in range(1, n)], reverse=True)[:12]
    print("金黄候选（面积, 质心）:", blobs)

    # 亮白小圆点（可能是玩家）
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bright = cv2.inRange(gray, 235, 255)
    n2, lab2, st2, ce2 = cv2.connectedComponentsWithStats(bright, 8)
    blobs2 = sorted([(int(st2[i, 4]), tuple(np.round(ce2[i], 1)),
                      (int(st2[i, 0]), int(st2[i, 1]),
                       int(st2[i, 2]), int(st2[i, 3])))
                     for i in range(1, n2)], reverse=True)[:15]
    print("亮白候选（面积, 质心, bbox）:")
    for b in blobs2:
        print("   ", b)


if __name__ == "__main__":
    main()
