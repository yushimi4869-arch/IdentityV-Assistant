# -*- coding: utf-8 -*-
"""Q 扫描名牌的**青蓝色字体色域**定标（比「近白像素」更抗场景干扰）。

来自 `probe_scan_label_color.py` 的实测：名牌文字的 H 中位数稳定落在
**104~106**（「上锁的古董柜子」为 135，蓝紫底），而场景背景的 H 中位
普遍在 20~60 或 90+ 但 V 很低。⇒ 用「H 窄带 + V 高」比「近白」稳得多。

本脚本在**世界区**统计 H∈[95,120]、S>=25、V>=185 的像素数，
要求形成宽>=120、高>=16 的连通块才算「名牌」。
正样本 11 张、负样本仅 1 张（`未扫描状态.png`）。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_W, MIN_H, MIN_AREA = 100, 14, 260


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
    print(f"{'file':<34}{'青蓝px':>8}{'块数':>6}  主块")
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        x0, y0, x1, y1 = WORLD
        sub = img[y0:y1, x0:x1]
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
             & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
        n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
        blobs = []
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if a < MIN_AREA or w < MIN_W or h < MIN_H:
                continue
            blobs.append(dict(x=int(x + x0), y=int(y + y0), w=int(w), h=int(h),
                              area=int(a), fill=round(a / float(w * h), 3),
                              cx=int(ce[i][0] + x0), cy=int(ce[i][1] + y0)))
        blobs.sort(key=lambda t: -t["area"])
        rows.append(dict(file=f, cyan_px=int((m > 0).sum()), blobs=blobs))
        top = blobs[0] if blobs else None
        print(f"{f:<34}{int((m>0).sum()):>8}{len(blobs):>6}  "
              + (f"({top['x']},{top['y']}){top['w']}x{top['h']} a={top['area']} f={top['fill']}"
                 if top else "-"))

    pos = [r for r in rows if r["blobs"]]
    neg = [r for r in rows if not r["blobs"]]
    print(f"\n命中 {len(pos)}/{len(rows)}")
    if neg:
        print("未命中：")
        for r in neg:
            print(f"  {r['file']}  cyan_px={r['cyan_px']}")
    if pos:
        print(f"命中样本 cyan_px 最小 = {min(r['cyan_px'] for r in pos)}")
    json.dump(rows, open(os.path.join(OUT, "scan_cyan_label.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_cyan_label.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
