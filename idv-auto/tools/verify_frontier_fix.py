# -*- coding: utf-8 -*-
"""「黑区当墙」修复的**效果验证**：同一批真机全览帧，对比前后「不可达」路点数。

用法：
    python tools/verify_frontier_fix.py logs/_p0_live3_frames logs/_p0_live2_frames

判据（用户的第 1 步验收）：
  · 旧语义（frontier=0）下"不可达"的路点数 → 新语义（frontier=14）下应**大幅下降**；
  · 同时**不许**把所有点都放行为可走（否则等于"黑区全可走"= 走出地图）；
  · 吸附距离的分布不许恶化（吸附太远说明判据在瞎救）。
"""
import argparse
import glob
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import capture, hud, indoor_route, indoormap  # noqa: E402


def reach_stats(img, wps, frontier, min_clear=12.0):
    """返回 (可达数, 不可达数, 吸附距离列表)。"""
    mask, origin = indoormap.walkable(img, frontier=frontier)
    if mask is None:
        return None
    ox, oy = origin
    ok = bad = 0
    snaps = []
    for pt in wps:
        want = (pt[0] - ox, pt[1] - oy)
        p, info = indoormap.legal_target(mask, want, min_clear=min_clear)
        if p is None:
            bad += 1
        else:
            ok += 1
            s = (info or {}).get("snapped")
            if s is not None:
                snaps.append(float(s))
    return ok, bad, snaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--frontier", type=int, default=indoormap.FRONTIER_PX)
    ap.add_argument("--every", type=int, default=3)
    a = ap.parse_args()

    files = []
    for d in a.dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    files = files[::max(1, a.every)]
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()
    print("路点 %d ｜ frontier 新=%d 旧=0 ｜ 候选帧 %d（只统计**全览**开图帧）\n"
          % (len(wps), a.frontier, len(files)))

    rows = []
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        try:
            d = mr.read(img)
        except Exception:
            continue
        if not (d.get("found") and d.get("view") == "fullview"):
            continue
        old = reach_stats(img, wps, 0)
        new = reach_stats(img, wps, a.frontier)
        if old is None or new is None:
            continue
        rows.append((os.path.basename(p), old, new))

    if not rows:
        print("没有全览开图帧 —— 换目录或确认抓帧里有全览帧")
        return 1

    print("%-22s %14s %14s %10s" % ("帧", "旧:可达/不可达", "新:可达/不可达", "净增可达"))
    print("-" * 68)
    so = Counter()
    for name, old, new in rows:
        print("%-22s %6d / %-7d %6d / %-7d %+10d"
              % (name, old[0], old[1], new[0], new[1], new[0] - old[0]))
        so["old_ok"] += old[0]; so["old_bad"] += old[1]
        so["new_ok"] += new[0]; so["new_bad"] += new[1]

    n = so["old_ok"] + so["old_bad"]
    print("\n=== 汇总（%d 帧 × %d 点 = %d 次判定）===" % (len(rows), len(wps), n))
    print("旧语义：可达 %d (%.1f%%) ｜ 不可达 %d (%.1f%%)"
          % (so["old_ok"], 100.0 * so["old_ok"] / n, so["old_bad"], 100.0 * so["old_bad"] / n))
    print("新语义：可达 %d (%.1f%%) ｜ 不可达 %d (%.1f%%)"
          % (so["new_ok"], 100.0 * so["new_ok"] / n, so["new_bad"], 100.0 * so["new_bad"] / n))
    print("⇒ 不可达下降 %.1f 个百分点（相对下降 %.0f%%）"
          % (100.0 * (so["old_bad"] - so["new_bad"]) / n,
             100.0 * (so["old_bad"] - so["new_bad"]) / max(1, so["old_bad"])))
    print("\n判读：")
    print("  · 不可达大幅下降 ⇒ 修复生效（第 1 步达成）。")
    print("  · 若新语义**可达 = 100%**（连墙里的点都放行）⇒ 前沿带太宽，是过度放行，要收窄。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
