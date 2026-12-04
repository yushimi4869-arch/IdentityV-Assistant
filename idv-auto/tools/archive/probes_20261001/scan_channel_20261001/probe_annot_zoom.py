# -*- coding: utf-8 -*-
"""把「全览图-各个固定刷新点详细标注/参照标记」放大切块导出，供人眼精确读数。

OpenCV 在 Windows 读不了中文路径 ⇒ 统一走 imdecode/imencode。
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
          r"\多次试验总结出的固定刷新点")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "route_guide")


def imread_u(path: str) -> np.ndarray:
    buf = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"解码失败: {path}")
    return img


def imwrite_u(path: str, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"编码失败: {path}")
    buf.tofile(path)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    for name in ("全览图-各个固定刷新点详细标注.png", "全览图-各个固定刷新点参照标记.png"):
        img = imread_u(os.path.join(SAMPLE, name))
        h, w = img.shape[:2]
        stem = name.replace(".png", "")
        print(f"{name}: {w}x{h}")
        # 3x3 切块，每块放大 2 倍，便于肉眼看清标注与红点
        for r in range(3):
            for c in range(3):
                y0, y1 = h * r // 3, h * (r + 1) // 3
                x0, x1 = w * c // 3, w * (c + 1) // 3
                crop = img[y0:y1, x0:x1]
                big = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                imwrite_u(os.path.join(OUT, f"annot_{stem}_r{r}c{c}.png"), big)
        # 顺带找标注锚点：深红圆盘（含黄色内芯），放宽阈值分两档统计
        b, g, rr = img[..., 0].astype(int), img[..., 1].astype(int), img[..., 2].astype(int)
        red = ((rr > 110) & (g < 110) & (b < 110) & ((rr - g) > 45)).astype(np.uint8) * 255
        red = cv2.morphologyEx(red, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        n, _, stats, cents = cv2.connectedComponentsWithStats(red, 8)
        dots = []
        for i in range(1, n):
            x, y, bw, bh, area = stats[i]
            if area < 60 or bw > 60 or bh > 60:
                continue
            dots.append((int(cents[i][0]), int(cents[i][1]), int(area), int(bw), int(bh)))
        dots.sort(key=lambda d: (d[1], d[0]))
        print(f"  红点候选 {len(dots)} 个（按 y,x 排序）：")
        for d in dots:
            print(f"    center=({d[0]},{d[1]}) area={d[2]} box={d[3]}x{d[4]}")
        # 每个红点各裁一块 200x160（放大 4 倍），带上箭头顶端的标签文字
        for i, d in enumerate(dots):
            x, y = d[0], d[1]
            y0, y1 = max(0, y - 60), min(h, y + 100)
            x0, x1 = max(0, x - 40), min(w, x + 260)
            crop = img[y0:y1, x0:x1]
            big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            imwrite_u(os.path.join(OUT, f"dot_{stem}_{i}_{x}_{y}.png"), big)
    print(f"\n→ 切块写到 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
