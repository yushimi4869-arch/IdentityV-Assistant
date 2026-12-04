# -*- coding: utf-8 -*-
"""临时探针 N：钉死最后三件事。

N1 **骨架逐局固定**：抹掉暖棕（=有宝箱的房间）后，比较「墙+走廊」是否逐局一致。
   —— 这决定主人手绘的环线能否直接当地图坐标路线用。
N2 **红线是闭环**：用 `A - C` 差分精确取出主人画的红线（不靠颜色阈值），
   再判连通性 / 是否成环。
N3 **红线 → 有序航点**：输出可直接喂给路线的坐标序列。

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

A = cv2.imread(os.path.join(OUT, "guide_original.png"))      # 主人指引图
C = cv2.imread("pngshots/map_f9/map_overview.png")           # 09-28 11:25 原图
D = cv2.imread("pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png")
B = cv2.imread("pngshots/evac1/s02_011907.png")


# ==================================================== N1 骨架（抹掉暖棕）
def skeleton_mask(img):
    """「墙+走廊」：面板内亮于背景的像素，**减去暖棕房间**。"""
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm = (h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) & (v >= 85) & (v <= 165)
    light = v >= 62
    m = (light & ~warm).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8), iterations=2)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    keep = np.zeros_like(m)
    for i in range(1, n):
        if st[i, 4] >= 2000:
            keep[lab == i] = 1
    return keep


def bbox_crop(m, pad=6):
    ys, xs = np.where(m > 0)
    if not len(xs):
        return None, None
    a, b = max(0, xs.min() - pad), min(m.shape[1], xs.max() + 1 + pad)
    c, d = max(0, ys.min() - pad), min(m.shape[0], ys.max() + 1 + pad)
    return m[c:d, a:b], (int(a), int(c), int(b), int(d))


print("==== N1 骨架（已抹掉暖棕房间）逐局一致性 ====")
mats = {}
for name, img in (("C_0928_1125", C), ("D_0928_1741", D), ("B_0927_evac1", B),
                  ("A_主人指引图", A)):
    m = skeleton_mask(img)
    crop, bx = bbox_crop(m)
    if crop is None:
        continue
    mats[name] = crop
    print("  %-14s 骨架 %7d px ｜ bbox %s ｜ 裁后尺寸 %s"
          % (name, int(m.sum()), bx, crop.shape))

SIZE = (520, 520)
norm = {}
for name, m in mats.items():
    norm[name] = cv2.resize(m, SIZE, interpolation=cv2.INTER_NEAREST) > 0


def iou(a, b):
    return float((a & b).sum()) / max(1, (a | b).sum())


def dice(a, b):
    s = a.sum() + b.sum()
    return float(2 * (a & b).sum() / s) if s else 0.0


names = list(norm)
print("\n  归一化到 %s 后：" % (SIZE,))
print("  %-14s | %s" % ("", " ".join("%-14s" % n[:14] for n in names)))
for a in names:
    print("  %-14s | %s" % (a, " ".join("%-14.3f" % dice(norm[a], norm[b])
                                        for b in names)))
print("  （上行 = Dice；IoU 见下）")
print("  %-14s | %s" % ("", " ".join("%-14s" % n[:14] for n in names)))
for a in names:
    print("  %-14s | %s" % (a, " ".join("%-14.3f" % iou(norm[a], norm[b])
                                        for b in names)))

# 叠合可视化
for a in names:
    if a == "C_0928_1125":
        continue
    vis = np.zeros((SIZE[1], SIZE[0], 3), np.uint8)
    vis[:, :, 2] = (norm["C_0928_1125"] * 255)
    vis[:, :, 1] = (norm[a] * 255)
    cv2.putText(vis, "R=C0928 G=%s Y=both" % a, (6, 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1)
    cv2.imwrite(os.path.join(OUT, "skel_overlay_%s.png" % a), vis)
print("  叠合图 logs/route_guide/skel_overlay_*.png")

# ==================================================== N2 红线（A - C 差分）
print("\n==== N2 用 A-C 差分精确取出主人画的标注 ====")
diff = cv2.absdiff(A, C).max(axis=2)
mark = (diff > 40).astype(np.uint8)
mark = cv2.morphologyEx(mark, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
print("  标注像素合计 %d（全图）" % int(mark.sum()))
band = mark[Y1:Y2, X1:X2]
n, lab, st, cen = cv2.connectedComponentsWithStats(band, 8)
big = sorted([(int(st[i, 4]), tuple(int(v) for v in st[i, :4]),
               (int(cen[i][0] + X1), int(cen[i][1] + Y1)))
              for i in range(1, n)], key=lambda t: -t[0])
print("  面板内连通域 top10（屏幕坐标）：")
for a, bx, c in big[:10]:
    print("    %-7d bbox屏幕%s 中心%s" % (a, bx, c))

red_line = np.zeros_like(band)
for i in range(1, n):
    if st[i, 4] >= 500:                        # 红线是一大块
        x, y, w, h = st[i, :4]
        if max(w, h) > 200:
            red_line[lab == i] = 1
print("  判为「红线」的像素 = %d" % int(red_line.sum()))

# 红线闭环判定
ys, xs = np.where(red_line > 0)
print("  红线 bbox（面板系）= (%d,%d)-(%d,%d)" % (xs.min(), ys.min(), xs.max(), ys.max()))

# ==================================================== N3 有序航点
print("\n==== N3 红线 → 有序航点 ====")
line = cv2.morphologyEx(red_line * 255, cv2.MORPH_CLOSE,
                        np.ones((5, 5), np.uint8), iterations=2)
pts = {(int(x), int(y)) for y, x in zip(*np.where(line > 0))}
print("  红线二值化后 %d px" % len(pts))

# 起点：离底部金黄圆盘（屏幕 (1072,771)）最近
SEED = (1072 - X1, 771 - Y1)
start = min(pts, key=lambda p: (p[0] - SEED[0]) ** 2 + (p[1] - SEED[1]) ** 2)
print("  起点（面板系）%s ｜ 距金黄圆盘 %.0f px"
      % (start, ((start[0] - SEED[0]) ** 2 + (start[1] - SEED[1]) ** 2) ** 0.5))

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

print("  从起点可达 %d / %d px（%.1f%%）" % (len(dist), len(pts),
                                        100.0 * len(dist) / len(pts)))
far = max(dist, key=lambda p: dist[p])
print("  最远点 %s ｜ 测地 %0.f px（≈ 路线单程长度）" % (far, dist[far]))

STEP = 30.0
buckets = collections.defaultdict(list)
for p, dv in dist.items():
    buckets[int(dv // STEP)].append((p, dv))
path = []
for k in sorted(buckets):
    grp = buckets[k]
    mid = sum(d for _, d in grp) / len(grp)
    p = min(grp, key=lambda t: abs(t[1] - mid))[0]
    path.append(p)
print("  等距航点 %d 个（每 %.0f px ≈ %.2f 秒 @ 走路速度待标）" % (len(path), STEP, STEP / 150))

seq = [(int(x + X1), int(y + Y1)) for x, y in path]
json.dump({"map_panel": [X1, Y1, X2, Y2],
           "start_screen": [start[0] + X1, start[1] + Y1],
           "waypoints_screen": seq},
          open(os.path.join(OUT, "route_wp.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("  前 12 个航点（屏幕坐标）：", seq[:12])
print("  后 6 个：", seq[-6:])
print("  → logs/route_guide/route_wp.json")

vis = cv2.resize(A[Y1:Y2, X1:X2], None, fx=1.6, fy=1.6, interpolation=cv2.INTER_LANCZOS4)
for i, (x, y) in enumerate(seq):
    px, py = int(x * 1.6), int(y * 1.6)
    cv2.circle(vis, (px, py), 4, (0, 255, 255), -1)
    if i % 4 == 0:
        cv2.putText(vis, str(i), (px + 5, py - 5), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, (0, 255, 255), 2)
cv2.circle(vis, (int(start[0] * 1.6), int(start[1] * 1.6)), 11, (255, 0, 255), 3)
cv2.circle(vis, (int(far[0] * 1.6), int(far[1] * 1.6)), 11, (0, 0, 255), 3)
cv2.imwrite(os.path.join(OUT, "route_ordered.png"), vis)
print("  可视化 logs/route_guide/route_ordered.png")
