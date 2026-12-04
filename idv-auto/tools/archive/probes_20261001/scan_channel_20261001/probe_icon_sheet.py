# -*- coding: utf-8 -*-
"""把「青蓝名牌块左侧徽标」逐个抠图拼表，判定名牌左端的图标是不是**同一个精灵**。

必须查清的两件事：
  ① `probe_scan_icon2.py` 里 192452-663 / 192519-470 两张为何只有 0.702；
  ② 非扫描场景（背包 TAB、按下 L、结算）里那些青蓝块左侧有没有同样的图标
     —— 没有 ⇒ 「青蓝块 + 相机徽标」才是扫描专属判据，而不是「青蓝块」。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HERE, "logs", "scan")
SRC = os.path.join(OUT, "cyan_crossdir.json")

# 只挑「名牌形状」的块：h 16~46、fill>=0.45、w>=36
SEL = [(300, 150, 1700, 880)]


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
    # 参照模板 = 扫描完成小木箱轮廓 的左端 44px
    ref_img = imread_u(os.path.join(ROOT, "扫描（Q键）样本", "扫描完成小木箱轮廓.png"))
    ref = ref_img[573:617, 1032 + 6:1032 + 6 + 44]
    ref_g = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)

    tiles, meta = [], []
    for d, r in data.items():
        for row in r["rows"]:
            for b in row["blobs"]:
                x, y, w, h = b["x"], b["y"], b["w"], b["h"]
                if not (16 <= h <= 46 and b["fill"] >= 0.45 and w >= 36):
                    continue
                img = imread_u(os.path.join(ROOT, d, row["file"]))
                x0, y0 = max(0, x - 8), max(0, y - 8)
                x1, y1 = min(1920, x + 56), min(1080, y + h + 8)
                crop = img[y0:y1, x0:x1]
                if crop.shape[0] < ref.shape[0] or crop.shape[1] < ref.shape[1]:
                    score = float("nan")
                else:
                    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                    rr = cv2.matchTemplate(g, ref_g, cv2.TM_CCOEFF_NORMED)
                    score = float(rr.max())
                big = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
                bar = np.zeros((30, big.shape[1], 3), np.uint8)
                col = (0, 255, 0) if score >= 0.9 else (0, 0, 255)
                cv2.putText(bar, f"{score:.3f} {row['file'][:18]}", (3, 21),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1, cv2.LINE_AA)
                tiles.append(np.vstack([bar, big]))
                meta.append((score, d, row["file"], (x, y, w, h)))

    meta.sort(reverse=True, key=lambda t: (t[0] if t[0] == t[0] else -1))
    print(f"{'分数':>7}  {'目录':<14}{'文件':<40}框")
    for s, d, f, bx in meta:
        print(f"{s:>7.3f}  {d[:12]:<14}{f[:38]:<40}{bx}")

    if tiles:
        hh = max(t.shape[0] for t in tiles)
        tiles = [np.vstack([t, np.zeros((hh - t.shape[0], t.shape[1], 3), np.uint8)])
                 for t in tiles]
        per = 4
        rows = []
        for i in range(0, len(tiles), per):
            chunk = tiles[i:i + per]
            wsum = sum(c.shape[1] for c in chunk)
            row = np.zeros((hh, wsum, 3), np.uint8)
            x = 0
            for c in chunk:
                row[:, x:x + c.shape[1]] = c
                x += c.shape[1]
            rows.append(row)
        wtot = max(r.shape[1] for r in rows)
        rows = [np.hstack([r, np.zeros((r.shape[0], wtot - r.shape[1], 3), np.uint8)])
                for r in rows]
        sheet = np.vstack(rows)
        imwrite_u(os.path.join(OUT, "icon_sheet.png"), sheet)
        print(f"\n→ {os.path.join(OUT, 'icon_sheet.png')} {sheet.shape[1]}x{sheet.shape[0]}"
              f"  （绿=≥0.90，红=<0.90）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
