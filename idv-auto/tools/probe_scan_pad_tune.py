# -*- coding: utf-8 -*-
"""闸块 + 合理 padding 的**局部 OCR 读出率**标定（找出最小可靠裁带）。

问题：`MuMu-20261001-192354-666.png` 的「小瓷瓶」闸块只有 (1115,595) 40x28
（名牌 3 个字里只被色域抓到一段），上一版裁 ±(30,14) ⇒ OCR 空。

本脚本对**所有闸开帧**扫一组 padding，给出「读出物件名」的成功率与耗时，
用来选一个既省又稳的默认值。
"""
from __future__ import annotations

import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import hud  # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
EXCL_X, EXCL_Y = 1300, 845

PADS = [(30, 14), (60, 25), (90, 30), (120, 40), (160, 48)]


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def gate(img):
    x0, y0, x1, y1 = WORLD
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        X, Y = x + x0, y + y0
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H) or a / float(w * h) < MIN_FILL:
            continue
        if w < MIN_W or X >= EXCL_X or Y >= EXCL_Y:
            continue
        out.append((int(X), int(Y), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def main() -> int:
    ocr = hud.get_ocr(hud.OCR_PANEL)
    dirs = ["扫描（Q键）样本", "多次试验总结出的固定刷新点",
            "随机箱子位置样本&总路线指引样本", "按下L揭示真相后的样本画面"]
    rows = []
    stat = {p: dict(read=0, open=0, ms=0.0) for p in PADS}

    for d in dirs:
        print(f"\n===== {d}")
        for f in sorted(os.listdir(os.path.join(ROOT, d))):
            if not f.lower().endswith(".png"):
                continue
            img = imread_u(os.path.join(ROOT, d, f))
            blobs = gate(img)
            if not blobs:
                continue
            x, y, w, h, _ = blobs[0]
            line = [f"  {f[:44]:<44} 块=({x},{y}){w}x{h}"]
            for padl, padu in PADS:
                x0, y0 = max(0, x - padl), max(0, y - padu)
                x1, y1 = min(1920, x + w + padl), min(1080, y + h + padu)
                crop = np.ascontiguousarray(img[y0:y1, x0:x1])
                t = time.perf_counter()
                res, _ = ocr(crop)
                dt = (time.perf_counter() - t) * 1000
                texts = [tt for _, tt, _ in (res or [])]
                st = stat[(padl, padu)]
                st["open"] += 1
                st["ms"] += dt
                if texts:
                    st["read"] += 1
                line.append(f"±{padl}:{texts if texts else '-'}({dt:.0f}ms)")
                rows.append(dict(dir=d, file=f, padl=padl, padu=padu,
                                 crop=[x0, y0, x1, y1], texts=texts,
                                 ms=round(dt, 1)))
            print("  ".join(line))

    print("\n\n======= padding 汇总 =======")
    print(f"{'padl':>6}{'padu':>6}{'闸开帧':>8}{'读出':>6}{'读出率':>8}{'均耗时ms':>10}")
    for p in PADS:
        st = stat[p]
        if not st["open"]:
            continue
        print(f"{p[0]:>6}{p[1]:>6}{st['open']:>8}{st['read']:>6}"
              f"{st['read']/st['open']*100:>7.0f}%{st['ms']/st['open']:>10.1f}")

    json.dump(rows, open(os.path.join(OUT, "scan_pad_tune.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_pad_tune.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
