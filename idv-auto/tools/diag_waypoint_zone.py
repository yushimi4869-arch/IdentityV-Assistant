# -*- coding: utf-8 -*-
"""**决定性测量**：153 个路点在真机帧上分别落在哪一类，各自能否被判可达。

为什么这个测量才是关键（而不是"可走面占比"）：
  路点来自 `路线指引V2.png`（**整张地图已探明**时抠的），而真机开局只探明 ~10%
  ⇒ 若路点在**未探明黑区**里，`legal_target` 会返回 None ⇒ 判"不可达 → 跳过"
  ⇒ **153 点里绝大多数一进室内就被跳过**（真机 293/48/57 次就是这个）。

本脚本逐点分类（已知可走 / 未探明黑 / 亮描边），并给出各语义下的可达数。

用法：
    python tools/diag_waypoint_zone.py logs/calib_20261002
    python tools/diag_waypoint_zone.py logs/_p0_live3_frames --every 5
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud, indoor_route  # noqa: E402


def classify(img, wps):
    """返回每点的类别 + 各语义下的可达数。

    类别：known=已探明可走 / black=未探明 / bright=亮描边(墙线) / out=面板外
    """
    x1, y1, x2, y2 = hud.MAP_PANEL
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    b = hud.MAP_ROOM_BAND
    warm = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) &
            (S <= b["sat_max"]) & (V >= b["val_min"]) & (V <= b["val_max"]))
    cool = ((H >= 90) & (H <= 135) & (S <= 90) & (V >= 80) & (V <= 200))
    known = (warm | cool)
    bright = (V >= 200)
    h, w = known.shape

    def px(pt):
        """路点（真机坐标=面板系 + 原点？）→ 面板内像素。

        ⚠️ `v2_waypoints.json` 的坐标是**面板系**（抠自参考图），
           真机读数 `player` 是**屏幕系**。两者差一个 `MAP_PANEL` 原点。
        """
        return int(round(pt[0] - x1)), int(round(pt[1] - y1))

    cat = []
    for pt in wps:
        x, y = px(pt)
        if not (0 <= x < w and 0 <= y < h):
            cat.append("out")
        elif known[y, x]:
            cat.append("known")
        elif bright[y, x]:
            cat.append("bright")
        else:
            cat.append("black")
    return cat


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--every", type=int, default=10)
    a = ap.parse_args()
    files = []
    for d in a.dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    files = files[::max(1, a.every)]
    if not files:
        print("没有可测帧")
        return 1
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()
    print("路点 %d 个 ｜ 面板 %s（%dx%d）｜ 测 %d 帧"
          % (len(wps), hud.MAP_PANEL, hud.MAP_PANEL[2] - hud.MAP_PANEL[0],
             hud.MAP_PANEL[3] - hud.MAP_PANEL[1], len(files)))

    from collections import Counter
    print("\n%-22s %6s %6s %6s %6s   %s"
          % ("帧", "known", "black", "bright", "out", "视图"))
    print("-" * 72)
    tot = Counter()
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        try:
            d = mr.read(img)
        except Exception:
            d = {}
        if not d.get("found"):
            continue
        cat = Counter(classify(img, wps))
        for k, v in cat.items():
            tot[k] += v
        print("%-22s %6d %6d %6d %6d   %s"
              % (os.path.basename(p), cat["known"], cat["black"],
                 cat["bright"], cat["out"], d.get("view")))

    n = sum(tot.values())
    if not n:
        print("没有开图帧")
        return 1
    print("\n=== 路点落点分类（全部开图帧累计）===")
    for k in ("known", "black", "bright", "out"):
        print("  %-7s %7d  (%.1f%%)" % (k, tot[k], 100.0 * tot[k] / n))
    print("\n判读：")
    print("  · `black` 占比就是「路点落在未探明区」的比例 —— 现语义下这些点**一律被判不可达**。")
    print("  · `bright` 才是真墙线；`out` 是坐标口径问题（面板系 vs 屏幕系）。")
    print("  · 若 `black` 占大头 ⇒ 修法必须是「**未探明 ≠ 不可达**」，")
    print("    而不是调 `min_clear` 之类的阈值。")


if __name__ == "__main__":
    sys.exit(main())
