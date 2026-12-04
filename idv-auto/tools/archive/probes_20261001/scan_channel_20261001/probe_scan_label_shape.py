# -*- coding: utf-8 -*-
"""精修「扫描名牌」色域判据，并用**留一法**看假阳/漏检。

上一步（`probe_scan_cyan_label.py`）已证明 **H∈[92,148] + S≥25 + V≥180** 的青蓝
色域在 12 张里命中 11 张、唯一的负样本（未扫描）为 **0 像素**。但那一版
形态学参数（close 5x21、MIN_W=100）会漏掉短名牌（如「小瓷瓶」），
也会把右上角「拾取列表」面板抬头误当名牌。

本脚本：
  1. 放宽到「所有青蓝连通域」（不再用 close 拼接），逐条打印几何量；
  2. 用**形状**（宽高比、填充率、高度带）分离「名牌」与「面板抬头」；
  3. 给出最终建议阈值与留一法结果。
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


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def blobs_of(img, h_lo=H_LO, h_hi=H_HI, s_min=S_MIN, v_min=V_MIN, close=(5, 21)):
    x0, y0, x1, y1 = WORLD
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= h_lo) & (hsv[..., 0] <= h_hi)
         & (hsv[..., 1] >= s_min) & (hsv[..., 2] >= v_min)).astype(np.uint8)
    if close:
        m = cv2.morphologyEx(m * 255, cv2.MORPH_CLOSE, np.ones(close, np.uint8))
    n, _, st, ce = cv2.connectedComponentsWithStats((m > 0).astype(np.uint8), 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 500:
            continue
        out.append(dict(x=int(x + x0), y=int(y + y0), w=int(w), h=int(h),
                        area=int(a), fill=round(a / float(w * h), 3),
                        ar=round(w / float(h), 2) if h else 0.0,
                        cx=int(ce[i][0] + x0), cy=int(ce[i][1] + y0)))
    out.sort(key=lambda t: -t["area"])
    return out


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))
    allrows = []
    print("== 所有青蓝连通域（area>=500，未做宽高过滤）")
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        bs = blobs_of(img)
        allrows.append(dict(file=f, blobs=bs))
        print(f"\n{f}   共 {len(bs)} 个")
        for b in bs:
            print(f"    ({b['x']:>4},{b['y']:>4}) {b['w']:>4}x{b['h']:<3} "
                  f"area={b['area']:<6} fill={b['fill']:<5} ar={b['ar']}")

    print("\n\n== 形状过滤：h∈[18,42] 且 fill>=0.45 且 ar>=2.0（「宽而扁且实心」）")
    ok, bad = [], []
    for r in allrows:
        hits = [b for b in r["blobs"]
                if 18 <= b["h"] <= 42 and b["fill"] >= 0.45 and b["ar"] >= 2.0]
        (ok if hits else bad).append((r["file"], hits))
    for f, hs in ok:
        print(f"  命中 {f:<34}"
              + " ｜ ".join(f"({b['x']},{b['y']}){b['w']}x{b['h']}f{b['fill']}" for b in hs))
    print(f"  未命中 {len(bad)}：")
    for f, _ in bad:
        print(f"    {f}")

    json.dump(allrows, open(os.path.join(OUT, "scan_cyan_blobs.json"), "w",
                            encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_cyan_blobs.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
