# -*- coding: utf-8 -*-
"""把每个「青蓝名牌块」的**左端 60px** 抠出来拼图，判定名牌左侧徽标是否同一精灵。

背景：`probe_scan_icon2.py` 显示——以「扫描完成小木箱轮廓」的相机徽标为模板，
9/11 个真名牌匹配 ≥0.943，但 192452-663 / 192519-470 两张只有 0.702。
必须查清这两张的左端**到底长什么样**（徽标不同？被遮挡？根本不是名牌？），
否则不能说这条通道可用。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")
SRC = os.path.join(OUT, "cyan_crossdir.json")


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
    data = json.load(open(SRC, encoding="utf-8"))
    tiles = []
    meta = []
    for d, r in data.items():
        for row in r["rows"]:
            for b in row["blobs"]:
                img = imread_u(os.path.join(ROOT, d, row["file"]))
                x, y, w, h = b["x"], b["y"], b["w"], b["h"]
                x0, y0 = max(0, x - 46), max(0, y - 14)
                x1, y1 = min(1920, x + 60), min(1080, y + h + 14)
                crop = img[y0:y1, x0:x1]
                big = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
                bar = np.zeros((30, big.shape[1], 3), np.uint8)
                cv2.putText(bar, f"{row['file'][:22]} ({x},{y})", (3, 21),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
                tiles.append(np.vstack([bar, big]))
                meta.append(dict(dir=d, file=row["file"], box=[x, y, w, h]))

    if not tiles:
        print("无样本")
        return 0
    h = max(t.shape[0] for t in tiles)
    tiles = [np.vstack([t, np.zeros((h - t.shape[0], t.shape[1], 3), np.uint8)])
             for t in tiles]
    per_row = 3
    rows = []
    for i in range(0, len(tiles), per_row):
        chunk = tiles[i:i + per_row]
        wsum = sum(c.shape[1] for c in chunk)
        row = np.zeros((h, wsum, 3), np.uint8)
        x = 0
        for c in chunk:
            row[:, x:x + c.shape[1]] = c
            x += c.shape[1]
        rows.append(row)
    wtot = max(r.shape[1] for r in rows)
    rows = [np.hstack([r, np.zeros((r.shape[0], wtot - r.shape[1], 3), np.uint8)])
            for r in rows]
    sheet = np.vstack(rows)
    imwrite_u(os.path.join(OUT, "label_left_sheet.png"), sheet)
    print(f"共 {len(tiles)} 块 → {os.path.join(OUT, 'label_left_sheet.png')} "
          f"{sheet.shape[1]}x{sheet.shape[0]}")
    for m in meta:
        print(f"  {m['dir'][:12]:<14} {m['file'][:40]:<42} {m['box']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
