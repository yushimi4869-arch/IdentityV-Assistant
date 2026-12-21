# -*- coding: utf-8 -*-
"""相对亮度 (下限, 上限) 的**参数扫描** —— 用四个互斥指标找帕累托点。

四个指标（全部在 67 张真机全览帧 × 153 路点上量）：
  真可达%   —— 路点吸附 ≤12px（越高越好）
  连线%     —— 相邻路点连线中点可走（越高越好，用户画的路线是连通的）
  可走面%   —— mask 占面板比（过大 = 未探明当可走）
  远景%     —— 离路点 >60px 的像素被判可走（过大 = 同上）

理想解：真可达/连线高、可走面/远景不失控。
"""
import glob
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud, indoor_route, indoormap  # noqa: E402


def main():
    dirs = sys.argv[1:] or ["logs/_p0_live3_frames", "logs/_p0_live2_frames"]
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    frames = []
    mr = hud.MapReader()
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        try:
            d = mr.read(img)
        except Exception:
            continue
        if d.get("found") and d.get("view") == "fullview":
            frames.append(img)
    wps = indoor_route.load_waypoints()
    x1, y1 = hud.MAP_PANEL[0], hud.MAP_PANEL[1]
    print("全览帧 %d ｜ 路点 %d" % (len(frames), len(wps)))

    combos = [(0, 45), (0, 40), (0, 35), (0, 30), (0, 25),
              (2, 40), (2, 35), (2, 30), (2, 25),
              (4, 40), (4, 35), (4, 30), (4, 25),
              (6, 40), (6, 35), (8, 40), (10, 40), (14, 45)]
    print("%-8s %-6s | %8s %8s %8s %8s" % ("下限", "上限", "真可达%", "连线%", "可走面%", "远景%"))
    print("-" * 56)
    for lo, hi in combos:
        indoormap.WALK_V_REL = float(lo)
        indoormap.WALK_V_CEIL_REL = float(hi)
        cnt = Counter()
        cover = []
        farhit = fartot = 0
        linkhit = linktot = 0
        for img in frames:
            mask, org = indoormap.walkable(img, frontier=indoormap.FRONTIER_PX)
            if mask is None:
                continue
            cover.append(100.0 * mask.sum() / mask.size)
            ox, oy = org
            h, w = mask.shape
            for wp in wps:
                pt, info = indoormap.legal_target(mask, (wp[0] - ox, wp[1] - oy),
                                                  min_clear=12)
                if pt is None:
                    cnt["unreach"] += 1
                    continue
                s = float((info or {}).get("snapped") or 0.0)
                cnt["true" if s <= 12 else ("near" if s <= 60 else "fake")] += 1
            # 连线中点
            for i in range(len(wps) - 1):
                x0, y0 = wps[i][0] - x1, wps[i][1] - y1
                x3, y3 = wps[i + 1][0] - x1, wps[i + 1][1] - y1
                xx, yy = int((x0 + x3) / 2), int((y0 + y3) / 2)
                if 0 <= xx < w and 0 <= yy < h:
                    linktot += 1
                    linkhit += int(mask[yy, xx] > 0)
            # 远景
            near = np.zeros_like(mask)
            for wp in wps:
                xx, yy = int(wp[0] - x1), int(wp[1] - y1)
                if 0 <= xx < w and 0 <= yy < h:
                    cv2.circle(near, (xx, yy), 60, 1, -1)
            ys, xs = np.where(near == 0)
            if xs.size:
                k = min(60, xs.size)
                for i in np.linspace(0, xs.size - 1, k).astype(int):
                    fartot += 1
                    farhit += int(mask[ys[i], xs[i]] > 0)
        n = len(wps) * len(frames)
        print("%-8s %-6s | %8.1f %8.1f %8.1f %8.1f"
              % (lo, hi, 100.0 * cnt["true"] / n,
                 100.0 * linkhit / max(1, linktot),
                 float(np.median(cover)) if cover else 0,
                 100.0 * farhit / max(1, fartot)))
    indoormap.WALK_V_REL = 0.0
    indoormap.WALK_V_CEIL_REL = 45.0
    return 0


if __name__ == "__main__":
    sys.exit(main())
