# -*- coding: utf-8 -*-
"""取样「扫描名牌」区域的真实像素分布，为色域常量定标。

已知 4 张图上名牌的 OCR 框（全屏坐标，来自 `scan_ocr_probe.json`）：
  扫描完成小木箱轮廓.png   (1041,578) 231x36
  扫描技能按下的一瞬间.png  (1088,584) 179x29
  未扫描状态.png         —— 无
  有些陈旧的木箱/MuMu-192601-678  (802,448) 231x40

对每张图取「名牌框」与「同尺寸的背景框（其上方 120px）」做对照，
输出 HSV 直方图的关键分位，找出**能把文字与背景分开**的阈值。
"""
from __future__ import annotations

import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

CASES = [
    ("扫描完成小木箱轮廓.png", (1041, 578, 231, 36), "有些陈旧的木箱"),
    ("扫描技能按下的一瞬间.png", (1088, 584, 179, 29), "有些陈旧的木箱"),
    ("MuMu-20261001-192601-678.png", (802, 448, 231, 40), "有些陈[旧]的木箱"),
    ("MuMu-20261001-194703-474.png", (854, 484, 183, 34), "上锁的古董柜子"),
    ("MuMu-20261001-192354-666.png", (1110, 587, 57, 27), "小瓷瓶"),
]


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def stats(tag, sub):
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    v = hsv[..., 2].ravel()
    s = hsv[..., 1].ravel()
    print(f"  {tag}: V p50={np.percentile(v,50):.0f} p90={np.percentile(v,90):.0f} "
          f"p97={np.percentile(v,97):.0f} max={v.max()}  |  "
          f"S p50={np.percentile(s,50):.0f} p10={np.percentile(s,10):.0f}")
    return v, s


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    for f, (x, y, w, h), txt in CASES:
        img = imread_u(os.path.join(SAMPLE, f))
        pad = 4
        x0, y0 = max(0, x - pad), max(0, y - pad)
        x1, y1 = min(1920, x + w + pad), min(1080, y + h + pad)
        sub = img[y0:y1, x0:x1]
        print(f"\n== {f}  名牌「{txt}」  框=({x0},{y0})-({x1},{y1}) {sub.shape[1]}x{sub.shape[0]}")
        v, s = stats("名牌", sub)

        # 同尺寸对照：正上方 140px（一般是墙面/地板背景）
        by0 = max(0, y0 - 140)
        bg = img[by0:by0 + sub.shape[0], x0:x1]
        stats("背景", bg)

        # 名牌下方 90px（地面）
        dy0 = min(1080 - sub.shape[0], y1 + 90)
        dn = img[dy0:dy0 + sub.shape[0], x0:x1]
        stats("下方", dn)

        # 找出「比背景明显更亮」的像素，给出其 HSV 范围
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        hh, ss, vv = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        for vt in (150, 170, 190, 210):
            for smax in (200, 160, 120):
                m = (vv >= vt) & (ss <= smax)
                if m.sum() == 0:
                    continue
                print(f"    阈值 V>={vt} S<={smax}: {int(m.sum()):>6}px "
                      f"({m.mean()*100:5.2f}%)  H中位={np.median(hh[m]):.0f}")

        big = cv2.resize(sub, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
        ok, buf = cv2.imencode(".png", big)
        buf.tofile(os.path.join(OUT, f"lblsample_{os.path.splitext(f)[0]}.png"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
