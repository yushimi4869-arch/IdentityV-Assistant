# -*- coding: utf-8 -*-
"""把「详细标注」图上的 4 个红点（固定槽位锚点）叠到干净全览参考图上，
并单独裁出 (376,904) 那个大红块以确认它是 UI 而非第 5 个槽位。
"""
from __future__ import annotations

import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\多次试验总结出的固定刷新点")
REF = "全览图-各个固定刷新点参照标记.png"
ANN = "全览图-各个固定刷新点详细标注.png"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "route_guide")

# 生产常量（core/hud.py）
MAP_PANEL = (470, 60, 1520, 1000)

DOTS = [
    ("木箱固定刷新点1", (1225, 521)),
    ("木箱固定刷新点2", (1185, 504)),
    ("木箱&瓷瓶固定刷新点1", (1352, 474)),
    ("木箱&瓷瓶固定刷新点2", (1366, 435)),
]
# 本轮由「玩家标记」独立推出的同一批槽位（全屏坐标）
PLAYER_DERIVED = [
    ("木箱固定刷新点1", (1225, 533)),
    ("木箱固定刷新点2", (1186, 507)),
    ("木箱&瓷瓶固定刷新点1", (1351, 476)),
    ("木箱&瓷瓶固定刷新点2", (1366, 431)),
]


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
    ref = imread_u(os.path.join(SAMPLE, REF))
    ann = imread_u(os.path.join(SAMPLE, ANN))

    print("== 两路独立证据交叉验证（全屏坐标）")
    print(f"{'槽位':<22}{'标注红点':>14}{'玩家标记推出':>16}{'Δ(px)':>10}"
          f"{'red→panel':>14}")
    for (n1, p1), (n2, p2) in zip(DOTS, PLAYER_DERIVED):
        assert n1 == n2
        d = ((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2) ** 0.5
        pan = (p1[0] - MAP_PANEL[0], p1[1] - MAP_PANEL[1])
        print(f"{n1:<22}{str(p1):>14}{str(p2):>16}{d:>10.1f}{str(pan):>14}")

    # 叠图（在参照标记图上画）
    vis = ref.copy()
    for name, (x, y) in DOTS:
        cv2.circle(vis, (x, y), 14, (0, 0, 255), 3)
        cv2.circle(vis, (x, y), 4, (0, 255, 255), -1)
    for name, (x, y) in PLAYER_DERIVED:
        cv2.drawMarker(vis, (x, y), (255, 0, 255), cv2.MARKER_CROSS, 22, 2)
    x0, y0, x1, y1 = MAP_PANEL
    cv2.rectangle(vis, (x0, y0), (x1, y1), (0, 255, 0), 2)
    imwrite_u(os.path.join(OUT, "slot_dot_verify.png"), vis)

    # 槽位局部特写：把 4 个槽位一起框进去
    xs = [p[0] for _, p in DOTS]
    ys = [p[1] for _, p in DOTS]
    cx0, cy0 = min(xs) - 130, min(ys) - 110
    cx1, cy1 = max(xs) + 130, max(ys) + 110
    crop = vis[cy0:cy1, cx0:cx1]
    big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    imwrite_u(os.path.join(OUT, "slot_dot_verify_zoom.png"), big)
    print(f"\n槽位局部特写区域 = ({cx0},{cy0})-({cx1},{cy1})")

    # 独裁大红块
    b, g, r = ann[..., 0].astype(int), ann[..., 1].astype(int), ann[..., 2].astype(int)
    red = ((r > 110) & (g < 110) & (b < 110) & ((r - g) > 45)).astype(np.uint8) * 255
    n, _, st, ce = cv2.connectedComponentsWithStats(red, 8)
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 500:
            continue
        print(f"\n大红块 @({int(ce[i][0])},{int(ce[i][1])}) box={w}x{h} area={a}")
        crop2 = ann[max(0, y - 90):y + h + 90, max(0, x - 90):x + w + 90]
        imwrite_u(os.path.join(OUT, f"bigred_{x}_{y}.png"),
                  cv2.resize(crop2, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
        # 同样位置在参照图上取一次
        crop3 = ref[max(0, y - 90):y + h + 90, max(0, x - 90):x + w + 90]
        imwrite_u(os.path.join(OUT, f"bigred_ref_{x}_{y}.png"),
                  cv2.resize(crop3, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC))
    print(f"\n→ {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
