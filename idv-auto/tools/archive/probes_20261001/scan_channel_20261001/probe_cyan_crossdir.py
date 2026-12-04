# -*- coding: utf-8 -*-
"""跨目录**假阳率**检验：青蓝名牌判据到底是不是「扫描」独有。

`probe_scan_label_shape.py` 只在 `扫描（Q键）样本` 内验证过（11/12 命中、
未扫描那一张 0 像素）。但要判断这条通道**是不是扫描专属**，必须看
**没按过 Q 的样本目录**里会不会也出现青蓝名牌。

判据（来自上一步实测，固化在这里）：
    世界区 (300,150)-(1700,880) 内
    HSV  H∈[92,148]  S≥25  V≥180
    close 5x21 形态学 → 连通域 area≥700 且 h∈[18,42] 且 fill≥0.45
    **再排除** x≥1300（右上「拾取列表」面板抬头）与 y≥845（底部总价值条）

输出每个目录的命中率与命中框，人工核对是真名牌还是误报。
"""
from __future__ import annotations

import json
import os
import sys

import cv2
import numpy as np

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL = 700, 18, 42, 0.45
EXCL_X = 1300        # 右上「拾取列表」面板抬头
EXCL_Y = 845         # 底部「总价值」条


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


def detect(img):
    x0, y0, x1, y1 = WORLD
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        X, Y = x + x0, y + y0
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H) or a / float(w * h) < MIN_FILL:
            continue
        if X >= EXCL_X or Y >= EXCL_Y:
            continue
        out.append(dict(x=int(X), y=int(Y), w=int(w), h=int(h), area=int(a),
                        fill=round(a / float(w * h), 3)))
    out.sort(key=lambda t: -t["area"])
    return out


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    report = {}
    for d in dirs:
        files = sorted(f for f in os.listdir(os.path.join(ROOT, d))
                       if f.lower().endswith((".png", ".jpg")))
        if not files:
            continue
        hits, rows = 0, []
        for f in files:
            try:
                img = imread_u(os.path.join(ROOT, d, f))
            except Exception as e:      # noqa: BLE001
                print(f"  跳过 {f}: {e}")
                continue
            bs = detect(img)
            rows.append(dict(file=f, n=len(bs), blobs=bs))
            if bs:
                hits += 1
                vis = img.copy()
                for b in bs:
                    cv2.rectangle(vis, (b["x"], b["y"]),
                                  (b["x"] + b["w"], b["y"] + b["h"]), (0, 0, 255), 3)
                safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in f)
                imwrite_u(os.path.join(OUT, f"cyanhit_{safe}"), vis)
        report[d] = dict(total=len(rows), hits=hits, rows=rows)
        print(f"\n=== {d}   {hits}/{len(rows)} 帧检出青蓝名牌")
        for r in rows:
            if r["blobs"]:
                print(f"  {r['file']}")
                for b in r["blobs"][:3]:
                    print(f"      ({b['x']},{b['y']}) {b['w']}x{b['h']} "
                          f"area={b['area']} fill={b['fill']}")

    json.dump(report, open(os.path.join(OUT, "cyan_crossdir.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'cyan_crossdir.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
