# -*- coding: utf-8 -*-
"""Q 扫描的**全局视觉模式**判定：扫描激活时全屏去饱和？

观察：`扫描技能按下的一瞬间.png` 整个场景发灰（像夜视/透视模式），
只有被标中的物件保留金色描边与彩色名牌。
若成立，这是一条**极便宜**（一个全屏 S 通道均值即可）的扫描态信号。

本脚本对 12 张样本统计：
  * 全屏 HSV 的 S 均值 / V 均值 / 低饱和像素占比；
  * 名牌带（第 3 步给的 BAND）的亮蓝白像素数；
  * 金色描边连通域（HSV 15~40 且高饱和高亮）；
  * 左上「已扫到物件」图标区（40..260 x 95..300）的彩色像素数。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")
LABEL_BAND = (900, 420, 1500, 640)
LEFT_BOX = (40, 95, 260, 300)
# 排除 HUD：只看「世界」区域（中间大半屏）
WORLD = (300, 100, 1700, 900)


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))
    rows = []
    print(f"{'file':<34}{'世界S均值':>9}{'世界S中位':>9}{'低饱和%':>8}"
          f"{'金描边px':>9}{'名牌px':>8}{'左图标彩px':>10}")
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]

        x0, y0, x1, y1 = WORLD
        ws = s[y0:y1, x0:x1]
        lowsat = float((ws < 40).mean() * 100)

        gold = ((h >= 15) & (h <= 40) & (s >= 120) & (v >= 165))
        gx0, gy0, gx1, gy1 = WORLD
        gold_px = int(gold[gy0:gy1, gx0:gx1].sum())

        lx0, ly0, lx1, ly1 = LABEL_BAND
        sub = img[ly0:ly1, lx0:lx1]
        shsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        bright = shsv[..., 2] >= 185
        label_px = int((bright & (shsv[..., 1] <= 110)).sum())

        ax0, ay0, ax1, ay1 = LEFT_BOX
        a = img[ay0:ay1, ax0:ax1]
        ahsv = cv2.cvtColor(a, cv2.COLOR_BGR2HSV)
        left_col = int((ahsv[..., 1] > 70).sum())

        rows.append(dict(file=f, s_mean=round(float(ws.mean()), 1),
                         s_med=float(np.median(ws)), lowsat=round(lowsat, 1),
                         gold_px=gold_px, label_px=label_px, left_col=left_col))
        print(f"{f:<34}{ws.mean():>9.1f}{np.median(ws):>9.0f}{lowsat:>8.1f}"
              f"{gold_px:>9}{label_px:>8}{left_col:>10}")

    rows.sort(key=lambda r: r["s_mean"])
    print("\n按世界区 S 均值升序（越低越可能处于扫描态）：")
    for r in rows:
        print(f"  {r['s_mean']:>6.1f}  {r['file']}")

    json.dump(rows, open(os.path.join(OUT, "scan_mode_probe.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_mode_probe.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
