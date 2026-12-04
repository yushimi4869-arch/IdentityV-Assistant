# -*- coding: utf-8 -*-
"""「吸附距离」诚实性检验 —— 判断"可达"是真可达还是被吸附硬救回来的。

背景：`legal_target` 会把靶**吸附**到最近的合法可走点（搜索窗 220px）。
若路点落在墙里/地图外，它也会被"救"到几十甚至上百 px 外的可走点上
⇒ 报"可达"但实际**走不到那儿**（靶不对）——这正是"被吸附掩盖的假可达"。

判据（本脚本要给的）：
  · 吸附距离 **≤ `--ok-px`（默认 12）** ⇒ **真可达**（路点本身就在可走面上）；
  · 吸附距离 `12 ~ 60` ⇒ **近似可达**（路点贴边，可接受）；
  · 吸附距离 **> 60** ⇒ **假可达**（靠吸附硬救，靶已经不是路点了）。
"""
import argparse
import glob
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import capture, hud, indoor_route, indoormap  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--ok-px", type=float, default=12.0)
    ap.add_argument("--near-px", type=float, default=60.0)
    ap.add_argument("--every", type=int, default=4)
    ap.add_argument("--modes", default="absolute,relative")
    a = ap.parse_args()

    files = []
    for d in a.dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    files = files[::max(1, a.every)]
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()
    x1, y1 = hud.MAP_PANEL[0], hud.MAP_PANEL[1]

    frames = []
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
    if not frames:
        print("没有全览开图帧")
        return 1
    print("全览帧 %d 张 ｜ 路点 %d ｜ 判据 真可达≤%.0fpx / 近似≤%.0fpx"
          % (len(frames), len(wps), a.ok_px, a.near_px))

    for mode in a.modes.split(","):
        indoormap.WALK_MODE = mode.strip()
        cnt = Counter()
        cover = []
        snaps = []
        for img in frames:
            mask, org = indoormap.walkable(img, frontier=indoormap.FRONTIER_PX)
            if mask is None:
                continue
            cover.append(100.0 * mask.sum() / mask.size)
            ox, oy = org
            for w in wps:
                pt, info = indoormap.legal_target(mask, (w[0] - ox, w[1] - oy),
                                                 min_clear=12)
                if pt is None:
                    cnt["不可达"] += 1
                    continue
                s = float((info or {}).get("snapped") or 0.0)
                snaps.append(s)
                if s <= a.ok_px:
                    cnt["真可达"] += 1
                elif s <= a.near_px:
                    cnt["近似可达"] += 1
                else:
                    cnt["假可达"] += 1
        n = sum(cnt.values())
        print("\n=== WALK_MODE=%s ===" % mode.strip())
        print("  可走面中位 %.1f%%" % (np.median(cover) if cover else 0))
        for k in ("真可达", "近似可达", "假可达", "不可达"):
            print("  %-6s %6d  (%.1f%%)" % (k, cnt[k], 100.0 * cnt[k] / max(1, n)))
        if snaps:
            print("  吸附距离分位 25/50/75/95: %s"
                  % np.percentile(snaps, [25, 50, 75, 95]).round(1))
    print("\n判读：")
    print("  · **真可达**占比越高越好；**假可达**说明路点落在走不到的地方（靶是错的）。")
    print("  · 若 '真可达+近似' 大幅上升而 '假可达' 不涨 ⇒ 修复是真的，不是吸附掩盖的。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
