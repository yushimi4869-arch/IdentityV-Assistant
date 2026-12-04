# -*- coding: utf-8 -*-
"""临时探针 T：同一局内，「无玩家标记帧」与「有玩家标记帧」的关系。

f11（0929 局）里同时有 6 帧 player=None 和 50 帧 player=有标记，且时间相邻。
若前者是「全览」、后者是「我的位置」，那么两者应是**同一张图的不同缩放**。

⚠️ 已踩教训：面板是半透明覆盖层，背后 3D 世界会透进来 ⇒ 只用亮度判"地图内容"是错的。
   本版只做**放大目视**，不做任何自动判据。

只读，只写 `logs/route_guide/`。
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
PW, PH = X2 - X1, Y2 - Y1
mr = hud.MapReader()

files = sorted(glob.glob("logs/_f11_frames/*.png"))
rows = []
for f in files:
    img = cv2.imread(f)
    if img is None:
        continue
    s, _ = mr.bank.best_score(img, hud.MAP_OPEN_GATE["tpl"],
                              roi=hud.MAP_OPEN_GATE["roi"])
    if s < hud.MAP_OPEN_GATE["threshold"]:
        continue
    d = mr.read(img)
    rows.append((f, d, img))

print("f11 过闸帧 %d 张，时间顺序打印前 24 张：" % len(rows))
for f, d, _ in rows[:24]:
    print("  %-22s player=%-14s chests=%d rooms=%d 暖棕=%d"
          % (os.path.basename(f),
             str((d["player"] or {}).get("center")),
             len(d["chests"]), len(d["rooms"]),
             sum(r["area"] for r in d["rooms"])))

# 取相邻的 00013~00018（含 00115 附近）放大并排
PICK = []
for f, d, img in rows:
    b = os.path.basename(f)
    if b in ("frame_00113.png", "frame_00114.png", "frame_00115.png",
             "frame_00116.png"):
        PICK.append((b, d, img))
for extra in ("frame_00216.png", "frame_00217.png", "frame_00223.png"):
    for f, d, img in rows:
        if os.path.basename(f) == extra:
            PICK.append((extra, d, img))

print("\n放大帧：%s" % [p[0] for p in PICK])
K = 1.35
tiles = []
for name, d, img in PICK:
    p = img[Y1:Y2, X1:X2]
    t = cv2.resize(p, (int(PW * K), int(PH * K)), interpolation=cv2.INTER_LANCZOS4)
    kind = "NO-PLAYER" if d["player"] is None else "HAS-PLAYER %s" % (d["player"]["center"],)
    cv2.putText(t, "%s  %s" % (name, kind), (8, 28),
                cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)
    cv2.putText(t, "rooms=%d warm=%d" % (len(d["rooms"]),
                                         sum(r["area"] for r in d["rooms"])),
                (8, 56), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    if d["player"]:
        px, py = d["player"]["center"]
        cv2.circle(t, (int((px - X1) * K), int((py - Y1) * K)), 14, (0, 0, 255), 3)
    tiles.append(t)

if tiles:
    W = max(t.shape[1] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, 8, 0, W - t.shape[1], cv2.BORDER_CONSTANT,
                                value=(40, 40, 40)) for t in tiles]
    cv2.imwrite(os.path.join(OUT, "f11_view_pair.png"), np.vstack(tiles))
    print("写入 logs/route_guide/f11_view_pair.png")
