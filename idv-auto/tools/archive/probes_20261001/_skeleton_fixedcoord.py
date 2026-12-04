# -*- coding: utf-8 -*-
"""临时探针 P：**在固定面板坐标下**比较骨架（不做任何归一化/缩放）。

教训：上一版把各图裁到内容 bbox 再缩放到 520x520，D 的内容高 697 vs C 的 758
     ⇒ 缩放系数不同 ⇒ Dice 被压到 0.676，是**归一化 artefact**。
     全览视图的视窗是固定的 ⇒ 正确做法是**直接用面板坐标逐像素比**。

同时修正：红线要从 `guide_route.webp`（带红线那张）取，不是 `guide_original.png`。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
"""
import collections
import json
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
PW, PH = X2 - X1, Y2 - Y1

IMGS = {
    "A_主人指引图": os.path.join(OUT, "guide_original.png"),
    "C_0928_1125": "pngshots/map_f9/map_overview.png",
    "D_0928_1741": "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png",
    "B_0927_evac1": "pngshots/evac1/s02_011907.png",
    "F_0928_evac1b": "pngshots/evac1/s03_011911.png",
}


def masks(img):
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm = ((h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) & (v >= 85) & (v <= 165))
    light = v >= 62
    return warm.astype(np.uint8), (light & ~warm).astype(np.uint8)


print("==== P1 固定面板坐标下的骨架（= V>=62 且非暖棕）====")
data = {}
for name, path in IMGS.items():
    if not os.path.exists(path):
        print("  缺 %s" % path)
        continue
    img = cv2.imread(path)
    warm, skel = masks(img)
    skel = cv2.morphologyEx(skel, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    data[name] = dict(warm=warm > 0, skel=skel > 0, img=img)
    print("  %-14s 骨架 %7d ｜ 暖棕 %7d ｜ 骨架bbox %s"
          % (name, int(skel.sum()), int(warm.sum()), bbox_of(skel) if False else
             (lambda ys, xs: (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())))
             (*np.where(skel > 0))))


def dice(a, b):
    s = a.sum() + b.sum()
    return float(2 * (a & b).sum() / s) if s else 0.0


def iou(a, b):
    return float((a & b).sum()) / max(1, (a | b).sum())


names = list(data)
print("\n  骨架 Dice（固定坐标，无归一化）：")
print("  %-14s | %s" % ("", " ".join("%-14s" % n[:14] for n in names)))
for a in names:
    print("  %-14s | %s" % (a, " ".join("%-14.3f" % dice(data[a]["skel"], data[b]["skel"])
                                        for b in names)))
print("\n  骨架 IoU：")
print("  %-14s | %s" % ("", " ".join("%-14s" % n[:14] for n in names)))
for a in names:
    print("  %-14s | %s" % (a, " ".join("%-14.3f" % iou(data[a]["skel"], data[b]["skel"])
                                        for b in names)))
print("\n  暖棕 Dice（对照：应因箱子随机而低）：")
for a in names:
    print("  %-14s | %s" % (a, " ".join("%-14.3f" % dice(data[a]["warm"], data[b]["warm"])
                                        for b in names)))

# ---- 叠合放大图 ----
for a in names:
    if a == "C_0928_1125":
        continue
    vis = np.zeros((PH, PW, 3), np.uint8)
    vis[:, :, 2] = data["C_0928_1125"]["skel"] * 255        # 红 = C
    vis[:, :, 1] = data[a]["skel"] * 255                    # 绿 = 对方  → 黄 = 重合
    big = cv2.resize(vis, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_NEAREST)
    cv2.putText(big, "R=C_0928_1125  G=%s  Y=both" % a, (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    cv2.imwrite(os.path.join(OUT, "skelP_%s.png" % a), big)
print("\n  叠合放大图 logs/route_guide/skelP_*.png（红=C 绿=对方 黄=重合）")

# ============================================================ P2 红线
print("\n==== P2 红线（取自带红线的 guide_route.webp）====")
route = cv2.imread(os.path.join(OUT, "guide_route.webp"))
b, g, r = (route[:, :, i].astype(int) for i in range(3))
redall = ((r > 120) & (g < 120) & (b < 120)).astype(np.uint8)
print("  全图红像素 %d" % int(redall.sum()))
band = np.zeros((PH, PW), np.uint8)
band[:] = redall[Y1:Y2, X1:X2]
n, lab, st, cen = cv2.connectedComponentsWithStats(band, 8)
rows = sorted([(int(st[i, 4]), tuple(int(v) for v in st[i, :4])) for i in range(1, n)],
              key=lambda t: -t[0])
print("  面板内红块 top6：%s" % rows[:6])
main = sorted(range(1, n), key=lambda q: -st[q, 4])[0]
line = np.zeros_like(band)
line[lab == main] = 1
print("  主线像素 %d ｜ bbox %s" % (int(line.sum()), rows[0][1]))

ys, xs = np.where(line > 0)
SEED = (1072 - X1, 771 - Y1)
start = min(zip(xs.tolist(), ys.tolist()),
            key=lambda p: (p[0] - SEED[0]) ** 2 + (p[1] - SEED[1]) ** 2)
print("  起点 %s（屏幕 %s）" % (start, (start[0] + X1, start[1] + Y1)))

line2 = cv2.morphologyEx(line * 255, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8),
                         iterations=2)
pts = {(int(x), int(y)) for y, x in zip(*np.where(line2 > 0))}
dist = {start: 0.0}
q = collections.deque([start])
while q:
    x, y = q.popleft()
    d0 = dist[(x, y)]
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
        nx, ny = x + dx, y + dy
        if (nx, ny) not in pts:
            continue
        nd = d0 + (1.41421 if dx and dy else 1.0)
        if nd < dist.get((nx, ny), float("inf")):
            dist[(nx, ny)] = nd
            q.append((nx, ny))
print("  起点可达 %d / %d px（%.1f%%）" % (len(dist), len(pts), 100.0 * len(dist) / len(pts)))
far = max(dist, key=lambda p: dist[p])
print("  最远点屏幕 %s ｜ 测地 %.0f px（≈ 单程路线长）"
      % ((far[0] + X1, far[1] + Y1), dist[far]))

STEP = 30.0
bk = collections.defaultdict(list)
for p, dv in dist.items():
    bk[int(dv // STEP)].append((p, dv))
path = []
for k in sorted(bk):
    grp = bk[k]
    mid = sum(d for _, d in grp) / len(grp)
    path.append(min(grp, key=lambda t: abs(t[1] - mid))[0])
seq = [[int(x + X1), int(y + Y1)] for x, y in path]
print("  等距航点 %d 个（每 %.0f px）" % (len(seq), STEP))
json.dump({"map_panel": [X1, Y1, X2, Y2],
           "start_screen": [start[0] + X1, start[1] + Y1],
           "waypoints_screen": seq},
          open(os.path.join(OUT, "route_wp.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("  → logs/route_guide/route_wp.json")

vis = cv2.resize(route[Y1:Y2, X1:X2], None, fx=1.6, fy=1.6,
                 interpolation=cv2.INTER_LANCZOS4)
for i, (x, y) in enumerate(seq):
    px, py = int((x - X1) * 1.6), int((y - Y1) * 1.6)
    cv2.circle(vis, (px, py), 4, (0, 255, 255), -1)
    if i % 4 == 0:
        cv2.putText(vis, str(i), (px + 6, py - 6), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (0, 255, 255), 2)
cv2.circle(vis, (int((start[0]) * 1.6), int((start[1]) * 1.6)), 12, (255, 0, 255), 3)
cv2.imwrite(os.path.join(OUT, "route_ordered.png"), vis)
print("  → logs/route_guide/route_ordered.png")
