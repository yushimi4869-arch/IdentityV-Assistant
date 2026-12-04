# -*- coding: utf-8 -*-
"""为什么 `固定刷木箱点1.png` 闸关？—— 把标签连通域**逐档**打出来。

已知闸门判据是「**单个**连通域 area≥500 且 h∈[16,46] 且 fill≥0.45 且 w≥36」。
本脚本对 3 张真阳帧（1 张漏检 + 2 张对照）打印：

  * raw 蒙版 / close(5x21) 后的全部连通域（面积 ≥60 就报）
  * 每个 blob 的 (x,y,w,h,area,fill)，标出"过闸/被哪一条滤掉"
  * 把标签带裁出来落盘供肉眼复核

目的：判断该修**面积阈值**、**高度阈值**，还是改成**多碎片联合**判据。
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan", "gate_tune_crops")

H_LO, H_HI, S_MIN, V_MIN = 92, 148, 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
WX0, WY0, WX1, WY1 = 300, 150, 1700, 1080

CASES = [
    ("多次试验总结出的固定刷新点", "固定刷木箱点1.png", "漏检"),
    ("多次试验总结出的固定刷新点", "固定刷木箱点2.png", "真阳(闸开)"),
    ("多次试验总结出的固定刷新点", "固定刷木箱&瓷瓶点1.png", "真阳(闸开?)"),
    ("多次试验总结出的固定刷新点", "固定刷木箱&瓷瓶点2.png", "真阳(闸开)"),
    ("扫描（Q键）样本", "MuMu-20261001-192354-666.png", "闸开但 OCR 空"),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(p)


def why(a, w, h, fill):
    bad = []
    if a < MIN_AREA:
        bad.append(f"area<{MIN_AREA}")
    if not (MIN_H <= h <= MAX_H):
        bad.append(f"h∉[{MIN_H},{MAX_H}]")
    if fill < MIN_FILL:
        bad.append(f"fill<{MIN_FILL}")
    if w < MIN_W:
        bad.append(f"w<{MIN_W}")
    return "过闸" if not bad else "滤:" + "&".join(bad)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    for d, f, tag in CASES:
        img = imread_u(os.path.join(ROOT, d, f))
        sub = img[WY0:WY1, WX0:WX1]
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
             & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
        print(f"\n===== [{tag}] {f}")
        for kname, ke in (("raw", None), ("close5x21", (5, 21)),
                          ("close9x41", (9, 41)), ("close13x61", (13, 61))):
            mm = m if ke is None else cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                                                       np.ones(ke, np.uint8))
            n, _, st, _ = cv2.connectedComponentsWithStats(mm, 8)
            print(f"  -- {kname}:")
            boxes = []
            for i in range(1, n):
                x, y, w, h, a = st[i]
                if a < 60:
                    continue
                X, Y = x + WX0, y + WY0
                fill = a / float(w * h)
                print(f"       ({X:>4},{Y:>4}) {w:>4}x{h:<3} area={a:>5} fill={fill:.2f}"
                      f"  {why(a, w, h, fill)}")
                boxes.append((X, Y, w, h))
            if ke == (5, 21):
                for j, (X, Y, w, h) in enumerate(boxes[:4]):
                    cy0, cy1 = max(0, Y - 20), min(1080, Y + h + 20)
                    cx0, cx1 = max(0, X - 60), min(1920, X + w + 60)
                    imwrite_u(os.path.join(OUT, f"_blob_{f[:-4][:20]}_{j}_"
                                                  f"{X}_{Y}.png"),
                              img[cy0:cy1, cx0:cx1])
    print(f"\n→ 裁剪图在 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
