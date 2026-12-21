# -*- coding: utf-8 -*-
"""临时探针 F：坐实「指引图 = 全览视图」并查它的底图是否逐局固定。

如果室内**全览视图**的底图逐局一致 ⇒ 用户手绘路线可直接硬编码成地图坐标。
这是"路线能不能落地"的分水岭，必须用客观证据回答。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/**`。
"""
import glob
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
REF = os.path.join(OUT, "guide_original.png")
ref_room = cv2.inRange(cv2.cvtColor(cv2.imread(REF)[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV),
                       np.array([6, 30, 85], np.uint8), np.array([20, 80, 165], np.uint8))
ref_room_b = ref_room > 0


def dice(m):
    b = m > 0
    s = ref_room_b.sum() + b.sum()
    return float(2 * (ref_room_b & b).sum() / s) if s else 0.0


mr = hud.MapReader()
files = sorted(set(glob.glob("logs/**/*.png", recursive=True) +
                   glob.glob("logs/**/*.jpg", recursive=True) +
                   glob.glob("pngshots/**/*.png", recursive=True) +
                   glob.glob("pngshots/**/*.jpg", recursive=True)))

rows = []
for f in files:
    img = cv2.imread(f)
    if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
        continue
    p = img[Y1:Y2, X1:X2]
    try:
        if not mr.is_open(img):
            continue
    except Exception:                                        # noqa: BLE001
        continue
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    rm = cv2.inRange(hsv, np.array([6, 30, 85], np.uint8),
                     np.array([20, 80, 165], np.uint8))
    # 冷蓝灰内容区（= 地图实际画出的地方）bbox → 判断是固定视窗还是滚动
    cool = cv2.inRange(hsv, np.array([95, 20, 40], np.uint8),
                       np.array([135, 120, 200], np.uint8))
    both = cv2.bitwise_or(rm, cool)
    ys, xs = np.where(both > 0)
    bbox = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())) if len(xs) else None
    d = mr.read(img)
    rows.append(dict(f=f, dice=dice(rm), warm=int(rm.sum() // 255),
                     cool=int(cool.sum() // 255), bbox=bbox,
                     player=(d["player"] or {}).get("center"),
                     chests=len(d["chests"]), rooms=len(d["rooms"])))

rows.sort(key=lambda r: -r["dice"])
print("全历史「地图开着」的帧共 %d 张\n" % len(rows))
print("%-7s %-7s %-8s %-26s %-14s %s"
      % ("Dice", "暖棕", "冷蓝灰", "内容bbox(面板系)", "player", "文件"))
for r in rows[:40]:
    print("%-7.4f %-7d %-8d %-26s %-14s %s"
          % (r["dice"], r["warm"], r["cool"], str(r["bbox"]), str(r["player"]),
             r["f"]))

print("\n---- Dice 分档 ----")
for lo, hi in ((0.95, 1.01), (0.85, 0.95), (0.6, 0.85), (0.3, 0.6), (0.05, 0.3), (0.0, 0.05)):
    n = [r for r in rows if lo <= r["dice"] < hi]
    print("  [%.2f,%.2f) : %d 张" % (lo, hi, len(n)))
