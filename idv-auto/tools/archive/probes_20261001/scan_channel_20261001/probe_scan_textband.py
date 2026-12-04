# -*- coding: utf-8 -*-
"""Q 扫描的**唯一稳健信号**验证：「世界区内是否存在亮白 UI 字带」。

为什么盯这个：
  * 名牌**文字位置浮动很大**（x 467~1344 / y 280~787），固定窄带 OCR 覆盖不全；
  * 相机图标模板匹配**区分度不足**（12 张峰值全在 0.62~0.72 的平谱里，
    正样本自身 0.80 门槛下会命中 20 处 ⇒ 不能用）；
  * 但「屏幕中部世界区出现**成片高亮近白像素**」这件事，自然场景几乎不可能发生
    ⇒ 只需一个 O(像素) 的统计，比 OCR 便宜 200 倍。

本脚本把「世界区」定死为全屏 (300,150)-(1700,880)，
统计 v>=185 且 s<=120（近白）的像素数，并按**行投影**找连续字带，
要求带高 20~60px、带宽 >=120px、带内近白占比 >=8%。

同时给出未扫描对照，量出分离度。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WORLD = (300, 150, 1700, 880)      # x0,y0,x1,y1 —— 排除顶栏/底栏/左右按钮列
V_MIN, S_MAX = 185, 120
MIN_RUN_W, MIN_RUN_H, MIN_FILL = 120, 16, 0.06


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def bands(img):
    x0, y0, x1, y1 = WORLD
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = (hsv[..., 2] >= V_MIN) & (hsv[..., 1] <= S_MAX)
    rows = m.sum(axis=1)
    out, y = [], 0
    H = m.shape[0]
    while y < H:
        if rows[y] >= MIN_RUN_W * MIN_FILL:
            ys = y
            while y < H and rows[y] >= MIN_RUN_W * MIN_FILL:
                y += 1
            ye = y
            if ye - ys < MIN_RUN_H:
                continue
            band = m[ys:ye]
            cols = band.sum(axis=0)
            xs = 0
            W = band.shape[1]
            while xs < W:
                if cols[xs] > 0:
                    xa = xs
                    while xs < W and cols[xs] > 0:
                        xs += 1
                    xb = xs
                    if xb - xa < MIN_RUN_W:
                        continue
                    cell = band[:, xa:xb]
                    fill = float(cell.mean())
                    if fill >= MIN_FILL:
                        out.append(dict(x=int(xa + x0), y=int(ys + y0),
                                        w=int(xb - xa), h=int(ye - ys),
                                        fill=round(fill, 3),
                                        px=int(cell.sum())))
                else:
                    xs += 1
        else:
            y += 1
    return out, m


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))
    rows = []
    print(f"{'file':<34}{'近白px':>8}{'占比%':>7}{'字带数':>7}  字带")
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        bs, m = bands(img)
        px, tot = int(m.sum()), m.size
        rows.append(dict(file=f, nearwhite_px=px, ratio=round(px / tot * 100, 3),
                         bands=bs))
        print(f"{f:<34}{px:>8}{px/tot*100:>7.2f}{len(bs):>7}  "
              + " ｜ ".join(f"({b['x']},{b['y']}){b['w']}x{b['h']}f{b['fill']}"
                            for b in bs[:3]))

    pos = [r for r in rows if r["bands"]]
    neg = [r for r in rows if not r["bands"]]
    print(f"\n有字带 {len(pos)}/{len(rows)}；无字带 {len(neg)}/{len(rows)}")
    if pos:
        print(f"有字带样本的近白px 最小 = {min(r['nearwhite_px'] for r in pos)}")
    if neg:
        print(f"无字带样本的近白px 最大 = {max(r['nearwhite_px'] for r in neg)}")
        for r in neg:
            print(f"    {r['file']}  {r['nearwhite_px']}px")
    json.dump(rows, open(os.path.join(OUT, "scan_textband.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_textband.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
