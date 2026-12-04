# -*- coding: utf-8 -*-
"""把 12 张扫描样本的**左上角状态区**拼成一张对照图，肉眼判别
「扫描结果常驻图标」到底是不是固定位置、长什么样。

左上角区固定取 (40,140)-(210,300)，放大 3 倍后横向拼接。
"""
from __future__ import annotations

import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")
BOX = (40, 140, 215, 305)   # x0,y0,x1,y1


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def imwrite_u(p, img):
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(p)
    buf.tofile(p)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))

    tiles, names = [], []
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        x0, y0, x1, y1 = BOX
        crop = img[y0:y1, x0:x1]
        big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        # 标签条
        bar = np.zeros((34, big.shape[1], 3), np.uint8)
        cv2.putText(bar, f[:26], (4, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (255, 255, 255), 1, cv2.LINE_AA)
        tiles.append(np.vstack([bar, big]))
        names.append(f)

    h = max(t.shape[0] for t in tiles)
    tiles = [np.vstack([t, np.zeros((h - t.shape[0], t.shape[1], 3), np.uint8)])
             if t.shape[0] < h else t for t in tiles]

    # 分成 2 行 × 6 列
    per_row = 6
    rows = []
    for i in range(0, len(tiles), per_row):
        chunk = tiles[i:i + per_row]
        w = sum(c.shape[1] for c in chunk)
        row = np.zeros((h, w, 3), np.uint8)
        x = 0
        for c in chunk:
            row[:, x:x + c.shape[1]] = c
            x += c.shape[1]
        rows.append(row)
    wtot = max(r.shape[1] for r in rows)
    rows = [np.hstack([r, np.zeros((r.shape[0], wtot - r.shape[1], 3), np.uint8)])
            if r.shape[1] < wtot else r for r in rows]
    sheet = np.vstack(rows)
    imwrite_u(os.path.join(OUT, "lefticon_sheet.png"), sheet)
    print(f"→ {os.path.join(OUT, 'lefticon_sheet.png')}  {sheet.shape[1]}x{sheet.shape[0]}")

    # 量化：(55,195)-(175,265) 区间内「非灰彩像素」数（紫箱子图标是灰紫低饱和）
    print(f"\n{'file':<34}{'彩色px(S>60)':>13}{'均值BGR':>20}")
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        sub = img[195:265, 55:175]
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        m = hsv[..., 1] > 60
        print(f"{f:<34}{int(m.sum()):>13}"
              f"{str(np.round(sub[m].mean(axis=0), 1) if m.sum() else '-')::>20}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
