# -*- coding: utf-8 -*-
"""只读：量出「铁门卡点」的真实几何 —— 玩家 base 坐标 + 周围墙线（base 坐标）。

为什么要它：run 2 与 run 8 都卡在 base(948,565) 同一个点，主人说是"铁门"，
而 STATE 里只写着"南北向墙"。**不许凭看图猜墙的位置** —— 本脚本把墙线换算到
与 `waypoints_base` / `gate_outside_base` **同一个 base 坐标系**。

base 坐标定义：`offset = 锚点屏坐标 − 锚点 base_xy`，`base = 屏坐标 − offset`。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2
import numpy as np

import config
from core.hud import MapReader, MAP_PANEL
from core.map_landmark import MapLandmarkReader


def imreadp(p):
    a = np.fromfile(p, dtype=np.uint8)
    return cv2.imdecode(a, cv2.IMREAD_COLOR)


def main(path):
    img = imreadp(path)
    mr = MapReader()
    data = mr.read(img)
    print("地图 found=%s player=%s" % (data.get("found"), data.get("player")))
    if not data.get("found") or not data.get("player"):
        print("!! 这帧不是开图帧 / 读不到玩家")
        return 1
    lm = MapLandmarkReader(config.ENTRY_NODE)
    l = lm.read(img, data)
    print("地标 found=%s offset=%s pinned=%s solo=%s reason=%s"
          % (l.get("found"), l.get("offset"), l.get("pinned"), l.get("solo"),
             str(l.get("reason"))[:120]))
    if not l.get("found"):
        return 1
    dx, dy = l["offset"]
    cx, cy = data["player"]["center"]
    pbase = (cx - dx, cy - dy)
    print("玩家 屏=(%.0f,%.0f)  base=(%.0f,%.0f)" % (cx, cy, pbase[0], pbase[1]))

    print("\n=== 本次要走的航点（base） ===")
    for i, wp in enumerate(config.ENTRY_NODE["waypoints_base"]):
        print("   [%d] %s" % (i, wp))
    print("   gate_outside_base =", config.ENTRY_NODE["gate_outside_base"])

    # ---- 在玩家周围找墙线，并换算到 base ----
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mask = (g >= 100).astype(np.uint8)
    # 竖墙：竖直长核
    kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 60))
    vv = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kv)
    n, _, st, _ = cv2.connectedComponentsWithStats(vv, 8)
    px, py = int(cx), int(cy)
    print("\n=== 玩家附近 ±160px 内的竖墙段（换算成 base）===")
    rows = []
    for i in range(1, n):
        x, y, w, h, ar = (int(v) for v in st[i])
        if x + w < px - 160 or x > px + 160:
            continue
        if y + h < py - 160 or y > py + 160:
            continue
        rows.append((x, y, w, h))
    for x, y, w, h in sorted(rows):
        print("   屏 x=%4d~%4d y=%4d~%4d  →  base x=%4.0f~%4.0f y=%4.0f~%4.0f"
              % (x, x + w, y, y + h,
                 x - dx, x + w - dx, y - dy, y + h - dy))

    kh = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    hh = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kh)
    n2, _, st2, _ = cv2.connectedComponentsWithStats(hh, 8)
    print("\n=== 玩家附近 ±160px 内的横墙段（换算成 base）===")
    for i in range(1, n2):
        x, y, w, h, ar = (int(v) for v in st2[i])
        if x + w < px - 160 or x > px + 160:
            continue
        if y + h < py - 160 or y > py + 160:
            continue
        print("   屏 y=%4d~%4d x=%4d~%4d  →  base y=%4.0f~%4.0f x=%4.0f~%4.0f"
              % (y, y + h, x, x + w, y - dy, y + h - dy, x - dx, x + w - dx))
    return 0


if __name__ == "__main__":
    p = sys.argv[1] if len(sys.argv) > 1 else \
        r"D:\IDV-auto\logs\_stuck.png"
    sys.exit(main(p))
