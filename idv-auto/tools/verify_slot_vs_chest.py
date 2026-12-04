# -*- coding: utf-8 -*-
"""★ 决定性叠图：把「4 个固定槽位」与「MAP_BIGCHEST 检出的容器图标」画在一起。

要点（这一步就是为了消除一个歧义）：
  * master 手绘红点 = **木箱 / 瓷瓶** 的固定刷新点（不进图例、游戏不在地图上画）；
  * `MAP_BIGCHEST` 模板检的是**淡紫立体小箱** = 图例里的「容器」（游戏自动画）；
  * 两者是**两类不同物件**，坐标不必重合 —— 本图用来确认这一点，
    并统计「容器」图标自身的重复位置（那才是可直接当靶子先验的部分）。

输出：`logs/route_guide/slot_vs_chest.png`（左=干净参考图叠全部证据，右=放大）。
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import hud  # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "route_guide")
MAP_PANEL = (470, 60, 1520, 1000)
REF = os.path.join(ROOT, "多次试验总结出的固定刷新点",
                   "全览图-各个固定刷新点参照标记.png")

# master 手绘红点（全屏坐标）
RED_DOTS = [("木箱点1", (1225, 521)), ("木箱点2", (1185, 504)),
            ("木箱&瓷瓶点1", (1352, 474)), ("木箱&瓷瓶点2", (1366, 435))]
# 由「玩家标记」独立推出的同一批槽位（全屏坐标）
PLAYER_DOTS = [("木箱点1", (1225, 533)), ("木箱点2", (1186, 507)),
               ("木箱&瓷瓶点1", (1351, 476)), ("木箱&瓷瓶点2", (1366, 431))]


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
    mr = hud.MapReader()

    # 收集全部全览样本的容器图标检出（**按文件去重**，同一文件同一位置只算一次）
    per_file = {}
    for d in sorted(os.listdir(ROOT)):
        p = os.path.join(ROOT, d)
        if not os.path.isdir(p):
            continue
        for f in sorted(os.listdir(p)):
            if not f.lower().endswith(".png"):
                continue
            img = imread_u(os.path.join(p, f))
            r = mr.read(img)
            if not r["found"] or r["view"] != "fullview":
                continue
            per_file[f"{d}/{f}"] = [(c["center"][0], c["center"][1], round(c["score"], 3))
                                    for c in r["chests"]]

    allpts = [pt for v in per_file.values() for pt in v]
    cnt = Counter((int(x), int(y)) for x, y, _ in allpts)
    print(f"全览样本 {len(per_file)} 张，容器图标检出 {len(allpts)} 处，"
          f"去重位置 {len(cnt)} 个")
    print("\n重复出现的位置（≥3 次）：")
    for (x, y), n in cnt.most_common():
        if n >= 3:
            print(f"  全屏({x},{y})  面板({x-MAP_PANEL[0]},{y-MAP_PANEL[1]})  ×{n}")

    # 叠图
    ref = imread_u(REF)
    vis = ref.copy()
    sx, sy = MAP_PANEL[0], MAP_PANEL[1]
    for (x, y), n in cnt.items():
        col = (255, 255, 0) if n >= 3 else (0, 200, 0)
        cv2.circle(vis, (x, y), 10, col, -1 if n >= 3 else 1)
        if n >= 3:
            cv2.putText(vis, str(n), (x + 12, y - 10), cv2.FONT_HERSHEY_SIMPLEX,
                        0.55, (255, 255, 0), 2, cv2.LINE_AA)
    for name, (x, y) in RED_DOTS:
        cv2.circle(vis, (x, y), 16, (0, 0, 255), 3)
    for name, (x, y) in PLAYER_DOTS:
        cv2.drawMarker(vis, (x, y), (255, 0, 255), cv2.MARKER_CROSS, 26, 2)
    cv2.rectangle(vis, (sx, sy), (MAP_PANEL[2], MAP_PANEL[3]), (0, 255, 0), 2)
    imwrite_u(os.path.join(OUT, "slot_vs_chest.png"), vis)

    # 放大：把红点与容器检出都圈进去
    xs = [p[0] for _, p in RED_DOTS] + [x for x, _ in cnt]
    ys = [p[1] for _, p in RED_DOTS] + [y for _, y in cnt]
    x0, y0 = max(0, min(xs) - 90), max(0, min(ys) - 90)
    x1, y1 = min(1920, max(xs) + 90), min(1080, max(ys) + 90)
    crop = vis[y0:y1, x0:x1]
    f = min(3.0, 1500.0 / max(1, crop.shape[1]))
    big = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    imwrite_u(os.path.join(OUT, "slot_vs_chest_zoom.png"), big)
    print(f"\n红点(木箱/瓷瓶槽位) 全屏 x∈[{min(p[0] for _,p in RED_DOTS)},"
          f"{max(p[0] for _,p in RED_DOTS)}] y∈[{min(p[1] for _,p in RED_DOTS)},"
          f"{max(p[1] for _,p in RED_DOTS)}]")
    print(f"容器图标 全屏 x∈[{min(x for x,_ in cnt)},{max(x for x,_ in cnt)}] "
          f"y∈[{min(y for _,y in cnt)},{max(y for _,y in cnt)}]")
    print(f"\n→ {os.path.join(OUT, 'slot_vs_chest.png')} / slot_vs_chest_zoom.png")
    json.dump({"repeated": {f"{x},{y}": n for (x, y), n in cnt.items()},
               "per_file": {k: v for k, v in per_file.items()},
               "red_dots": {n: p for n, p in RED_DOTS}},
              open(os.path.join(OUT, "slot_vs_chest.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
