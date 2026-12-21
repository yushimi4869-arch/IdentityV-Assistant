# -*- coding: utf-8 -*-
"""临时探针 D：从用户手绘指引图里把路线变成数据。

① 红线 → 测地距离 BFS → 有序航点（等距重采样 + 拐点）；
② 指引图（全览？）与真机「全览」帧的房间布局是否同构；
③ 定位底部那 84px 金黄圆盘到底是不是玩家标记。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/**`。不改任何生产判据。
"""
import collections
import glob
import json
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
orig = cv2.imread(os.path.join(OUT, "guide_original.png"))
route = cv2.imread(os.path.join(OUT, "guide_route.webp"))
PW, PH = X2 - X1, Y2 - Y1

# ============================================================ ① 红线 → 航点
b, g, r = (route[:, :, i].astype(int) for i in range(3))
red = ((r > 130) & (g < 110) & (b < 110)).astype(np.uint8)
red[:Y1] = 0
red[Y2:] = 0
red[:, :X1] = 0
red[:, X2:] = 0
red = cv2.morphologyEx(red, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8), iterations=2)

ys, xs = np.where(red > 0)
pts = set(zip(xs.tolist(), ys.tolist()))
print("① 红线面板内 %d px" % len(pts))

# 起点：红线里离底部金黄圆盘 (1072,771) 最近的那个像素
SEED = (1072, 771)
start = min(pts, key=lambda p: (p[0] - SEED[0]) ** 2 + (p[1] - SEED[1]) ** 2)
print("   起点像素 %s（距金黄圆盘 %.1f px）"
      % (start, ((start[0] - SEED[0]) ** 2 + (start[1] - SEED[1]) ** 2) ** 0.5))

# 测地 BFS（8 邻域，步长 1 / √2）
INF = float("inf")
dist = {start: 0.0}
q = collections.deque([start])
while q:
    x, y = q.popleft()
    d0 = dist[(x, y)]
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                   (1, 1), (1, -1), (-1, 1), (-1, -1)):
        nx, ny = x + dx, y + dy
        if (nx, ny) not in pts:
            continue
        nd = d0 + (1.41421 if dx and dy else 1.0)
        if nd < dist.get((nx, ny), INF):
            dist[(nx, ny)] = nd
            q.append((nx, ny))

far = max(dist, key=lambda p: dist[p])
print("   连通 %d / %d px（断成 %d 块）；最远点 %s @ 测地 %.0f px"
      % (len(dist), len(pts), len(pts) - len(dist), far, dist[far]))

# 等距重采样：每 STEP px 测地距离取一个代表点（该桶内离桶中线最近的）
STEP = 24.0
buckets = collections.defaultdict(list)
for p, dv in dist.items():
    buckets[int(dv // STEP)].append((p, dv))
waypoints = []
for k in sorted(buckets):
    grp = buckets[k]
    mid = sum(dv for _, dv in grp) / len(grp)
    p = min(grp, key=lambda t: abs(t[1] - mid))[0]
    waypoints.append((p[0], p[1], dist[p]))

# 拐点：三点夹角 < 150° 保留
def angle(a, bb, c):
    v1 = (bb[0] - a[0], bb[1] - a[1])
    v2 = (c[0] - bb[0], c[1] - bb[1])
    n1 = (v1[0] ** 2 + v1[1] ** 2) ** 0.5 or 1
    n2 = (v2[0] ** 2 + v2[1] ** 2) ** 0.5 or 1
    cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
    return np.degrees(np.arccos(max(-1.0, min(1.0, cos))))


corners = []
for i in range(len(waypoints)):
    a = waypoints[i - 1][:2] if i else waypoints[i][:2]
    c = waypoints[i + 1][:2] if i + 1 < len(waypoints) else waypoints[i][:2]
    ang = angle(a, waypoints[i][:2], c)
    if ang < 150 or i in (0, len(waypoints) - 1):
        corners.append((waypoints[i][:2], round(ang, 1)))

print("   等距航点 %d 个（每 %.0f px）；拐点 %d 个" % (len(waypoints), STEP, len(corners)))
for p, a in corners:
    print("      屏幕(%d,%d) 转角%s°" % (p[0] + X1, p[1] + Y1, a))

json.dump({"panel": [X1, Y1, X2, Y2],
           "waypoints_panel": [[int(a), int(bb), round(float(c), 1)]
                               for a, bb, c in waypoints],
           "corners_panel": [[[int(a), int(bb)], ang] for (a, bb), ang in corners]},
          open(os.path.join(OUT, "route_waypoints.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# 可视化
vis = cv2.resize(orig[Y1:Y2, X1:X2], None, fx=1.5, fy=1.5,
                 interpolation=cv2.INTER_LANCZOS4)
for i, (x, y, _) in enumerate(waypoints):
    cv2.circle(vis, (int(x * 1.5), int(y * 1.5)), 4, (0, 255, 255), -1)
    if i % 3 == 0:
        cv2.putText(vis, str(i), (int(x * 1.5) + 6, int(y * 1.5) - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
cv2.circle(vis, (int(start[0] * 1.5), int(start[1] * 1.5)), 10, (255, 0, 255), 3)
cv2.circle(vis, (int(far[0] * 1.5), int(far[1] * 1.5)), 10, (0, 0, 255), 3)
cv2.imwrite(os.path.join(OUT, "route_waypoints.png"), vis)
print("   写出 route_waypoints.json / route_waypoints.png")

# ============================================================ ② 全览帧对照
print("\n② 指引图 vs 真机「全览」帧：")
mr = hud.MapReader()
for f in ["pngshots/map_f9/map_overview.png",
          "logs/diag_indoor/map_overview_rooms.png",
          "logs/diag/mapframe_f_00080.png",
          "logs/diag/mapframe_f_00117.png",
          "logs/diag/mapframe_f_00915.png"]:
    if not os.path.exists(f):
        print("   (缺) %s" % f)
        continue
    img = cv2.imread(f)
    if img is None:
        print("   (读不了) %s" % f)
        continue
    d = mr.read(img)
    hsv = cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, np.array([14, 110, 140], np.uint8),
                       np.array([34, 255, 255], np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(gold, 8)
    golds = sorted([(int(st[i, 4]), (int(cen[i][0] + X1), int(cen[i][1] + Y1)))
                    for i in range(1, n)], key=lambda t: -t[0])[:3]
    print("   %-44s open=%s player=%s chests=%d rooms=%d 金黄top3=%s"
          % (os.path.basename(f), d["found"],
             (d["player"] or {}).get("center"), len(d["chests"]),
             len(d["rooms"]), golds))

# ============================================================ ③ 金黄圆盘是什么
print("\n③ 底部金黄圆盘 (1072,771) 放大 & 与玩家标记模板比对")
sub = orig[735:805, 1040:1110]
cv2.imwrite(os.path.join(OUT, "zoom_seed_mark.png"),
            cv2.resize(sub, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))

# 找历史帧里干净玩家标记的尺寸做参考
for f in ["pngshots/route_0928/s66_*.png"] + ["logs/evac_probe/map_00.png"]:
    for path in glob.glob(f):
        img = cv2.imread(path)
        if img is None:
            continue
        p = mr.player(img)
        print("   %s → player=%s" % (os.path.basename(path), p))
