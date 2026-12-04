# -*- coding: utf-8 -*-
"""临时探测：宝箱图标双尺度定位验证（全览 0.40 / 我的位置 1.00）。

_Q2 已证明峰值分数可分（全览 0.40→0.85~0.97，1.00→0.40~0.48）。
本脚本回答更关键的问题：**检出点对不对**——把检出框画回原图，人眼核对。

判定成功的标准（人眼）：
  - 全览帧检出点应落在图上的淡紫立体小箱图标上（顶部房间/右侧房间/中部房间/宝藏房）；
  - 我的位置帧检出点应落在放大视图里的小箱图标上；
  - 不应在纯地板/墙壁/文字上出现高分框。
"""
import os
import sys
import glob
import json
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "logs", "route_guide")
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
PANEL = (470, 60, 1520, 1000)

from core import hud  # noqa: E402


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


SCALES = [0.40, 1.00]
THR = 0.70
NMS = 45


def detect(img, tpl, scale):
    sub = img[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]]
    t = cv2.resize(tpl, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    res = cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= THR)
    keep = []
    for y, x in sorted(zip(ys, xs), key=lambda p: -res[p[0], p[1]]):
        if all(abs(int(x) - px) > NMS or abs(int(y) - py) > NMS for px, py in keep):
            keep.append((int(x), int(y)))
    tw, th = t.shape[1], t.shape[0]
    return [dict(score=float(res[y, x]),
                 cx=x + tw // 2 + PANEL[0], cy=y + th // 2 + PANEL[1],
                 box=(x + PANEL[0], y + PANEL[1], tw, th)) for x, y in keep]


def main():
    reader = hud.MapReader()
    tpl = reader.bank.load("map_bigchest.png")
    files = sorted(glob.glob(os.path.join(SRC, "路线指引V2.png"))) + \
        sorted(glob.glob(os.path.join(SRC, "随机箱子样本*.png"))) + \
        sorted(glob.glob(os.path.join(SRC, "*全览模式*.png"))) + \
        sorted(glob.glob(os.path.join(SRC, "附加：特殊区域雕像交互位置.png")))
    print(f"待检 {len(files)} 张\n")

    report = {}
    tiles = []
    for f in files:
        img = imread_u(f)
        name = os.path.basename(f)
        hits = {}
        for sc in SCALES:
            d = detect(img, tpl, sc)
            hits[str(sc)] = d
            print(f"{name[:40]:40s} sc={sc:.2f}  n={len(d):2d}  "
                  + "  ".join(f"{p['score']:.3f}@({p['cx']},{p['cy']})" for p in d[:8]))
        report[name] = hits

        # 人工核对图：只画 0.40 档（全览）或 1.00 档（我的位置）的分高的
        small, big = hits["0.4"], hits["1.0"]
        best_scale = 0.4 if small and (not big or
                                      max(p["score"] for p in small) >
                                      max(p["score"] for p in big)) else 1.0
        vis = img.copy()
        cv2.rectangle(vis, (PANEL[0], PANEL[1]), (PANEL[2], PANEL[3]), (0, 255, 255), 2)
        for p in hits[str(best_scale)]:
            x, y, w, h = p["box"]
            cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 0, 255), 2)
            cv2.putText(vis, f"{p['score']:.2f}", (x, y - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        crop = vis[60:1000, 470:1520]
        crop = cv2.resize(crop, (1050 // 2, 940 // 2))
        cv2.putText(crop, f"{name[:30]} sc={best_scale}", (6, 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 0, 255), 2)
        tiles.append(crop)

    with open(os.path.join(OUT, "chest_multiscale.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)

    if tiles:
        cols = 2
        rows_n = (len(tiles) + cols - 1) // cols
        h, w = tiles[0].shape[:2]
        sheet = np.zeros((rows_n * h, cols * w, 3), np.uint8)
        for i, t in enumerate(tiles):
            rr, cc = divmod(i, cols)
            sheet[rr * h:(rr + 1) * h, cc * w:(cc + 1) * w] = t
        p = os.path.join(OUT, "chest_multiscale_sheet.png")
        imwrite_u(p, sheet)
        print(f"\n→ 检出核对图 {p}  ({len(tiles)} 块)")


main()
