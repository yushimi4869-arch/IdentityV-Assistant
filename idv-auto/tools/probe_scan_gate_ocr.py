# -*- coding: utf-8 -*-
"""验证「青蓝名牌块定位 → 局部 OCR 读物品名」这条链的准确率与耗时。

为什么这样设计：
  * 全屏 OCR ~1000ms/次（与本项目 4.6ms/帧 的采集节奏差 200 倍）⇒ 不能每帧用；
  * 青蓝色域统计是 **O(像素)**，实测 12 张 `扫描（Q键）样本` 里 11 张命中、
    唯一的未扫描帧 0 像素 ⇒ 可当**闸**；
  * 闸开之后只在块邻域跑 OCR（~200x50 的窄 ROI，`OCR_PANEL` ≈ 30~90ms）
    ⇒ 平均成本被闸挡住，只在真有目标时付出。

本脚本对样本目录逐帧打印：闸是否开、OCR 读到什么、耗时。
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
DIRS = ["扫描（Q键）样本", "多次试验总结出的固定刷新点",
        "随机箱子位置样本&总路线指引样本"]
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
EXCL_X, EXCL_Y = 1300, 845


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
    os.makedirs(OUT, exist_ok=True)
    ocr = hud.get_ocr(hud.OCR_PANEL)
    rows = []
    for d in DIRS:
        print(f"\n===== {d}")
        files = sorted(f for f in os.listdir(os.path.join(ROOT, d))
                       if f.lower().endswith(".png"))
        for f in files:
            img = imread_u(os.path.join(ROOT, d, f))
            t0 = time.perf_counter()
            blobs = gate(img)
            t_gate = (time.perf_counter() - t0) * 1000
            texts = []
            if blobs:
                x, y, w, h, _ = blobs[0]
                # 块向左右各外扩 20px，上下各 8px（图标可能在左侧）
                bx0, by0 = max(0, x - 26), max(0, y - 8)
                bx1, by1 = min(1920, x + w + 12), min(1080, y + h + 8)
                crop = np.ascontiguousarray(img[by0:by1, bx0:bx1])
                t1 = time.perf_counter()
                res, _ = ocr(crop)
                t_ocr = (time.perf_counter() - t1) * 1000
                texts = [t for _, t, _ in (res or [])]
            else:
                t_ocr = 0.0
            rows.append(dict(dir=d, file=f, n=len(blobs), gate_ms=round(t_gate, 1),
                             ocr_ms=round(t_ocr, 1), texts=texts))
            tag = "闸开" if blobs else "闸关"
            print(f"  {tag} {f[:46]:<46} gate={t_gate:.0f}ms ocr={t_ocr:.0f}ms "
                  f"{texts}")

    hs = [r["gate_ms"] for r in rows]
    ho = [r["ocr_ms"] for r in rows if r["ocr_ms"]]
    print(f"\n闸耗时: 中位 {np.median(hs):.1f}ms 最大 {max(hs):.1f}ms  ({len(hs)} 帧)")
    if ho:
        print(f"块 OCR: 中位 {np.median(ho):.1f}ms 最大 {max(ho):.1f}ms  ({len(ho)} 次)")
    json.dump(rows, open(os.path.join(OUT, "scan_gate_ocr.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_gate_ocr.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
