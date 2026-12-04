# -*- coding: utf-8 -*-
"""把 153 点闭环抽稀成「可执行的拐点序列」：
 1. Douglas-Peucker 简化（保留拐角）
 2. 合并过短段（< MIN_SEG px 并入相邻）
 3. 输出「从当前点走到该拐点」的直线段列表，人眼在图上核对
"""
import cv2, numpy as np, os, sys, json, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
W = json.load(open(os.path.join(OUT, "v2_waypoints.json"), encoding="utf-8"))
pts = [tuple(p) for p in W["waypoints"]]
n = len(pts)
print("原始 waypoints =", n)

def dist(p, a, b):
    p, a, b = np.array(p, float), np.array(a, float), np.array(b, float)
    ab = b - a
    L = np.dot(ab, ab)
    if L < 1e-9:
        return float(np.linalg.norm(p - a))
    t = np.clip(np.dot(p - a, ab) / L, 0, 1)
    return float(np.linalg.norm(p - (a + t * ab)))

def rdp(P, eps):
    if len(P) < 3:
        return P
    a, b = P[0], P[-1]
    d = [dist(p, a, b) for p in P[1:-1]]
    k = int(np.argmax(d)) + 1
    if d[k - 1] > eps:
        return rdp(P[:k + 1], eps)[:-1] + rdp(P[k:], eps)
    return [a, b]

# 闭环：以最远两点切开成两段分别简化，再拼回
best = (0, 0, 0)
for i in range(n):
    for j in range(i + 1, n):
        d = math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
        if d > best[0]:
            best = (d, i, j)
print("直径两端: idx%d %s  idx%d %s  d=%.1f" % (best[1], pts[best[1]], best[2], pts[best[2]], best[0]))
i, j = sorted([best[1], best[2]])
seg1 = pts[i:j + 1]
seg2 = pts[j:] + pts[:i + 1]

print("\n简化（Douglas-Peucker，闭环切两段）")
for eps in [6, 9, 12, 15, 20, 25]:
    s1 = rdp(seg1, eps)
    s2 = rdp(seg2, eps)
    simple = s1[:-1] + s2[:-1]
    # 统计段长与转折
    L = [math.hypot(simple[k][0] - simple[(k + 1) % len(simple)][0],
                    simple[k][1] - simple[(k + 1) % len(simple)][1]) for k in range(len(simple))]
    turns = []
    for k in range(len(simple)):
        a = simple[(k - 1) % len(simple)]; b = simple[k]; c = simple[(k + 1) % len(simple)]
        v1 = math.atan2(b[1] - a[1], b[0] - a[0]); v2 = math.atan2(c[1] - b[1], c[0] - b[0])
        turns.append(abs((math.degrees(v2 - v1) + 540) % 360 - 180))
    print("  eps=%2d → %3d 点  段长 min/med/max = %.0f/%.0f/%.0f  转折 med=%.0f p90=%.0f max=%.0f"
          % (eps, len(simple), min(L), np.median(L), max(L),
             np.median(turns), np.percentile(turns, 90), max(turns)))

# 取 eps=15 落地
EPS = 15
s1 = rdp(seg1, EPS); s2 = rdp(seg2, EPS)
simple = s1[:-1] + s2[:-1]
print("\n选定 eps=%d ⇒ %d 个拐点" % (EPS, len(simple)))
for k, p in enumerate(simple):
    nx = simple[(k + 1) % len(simple)]
    d = math.hypot(nx[0] - p[0], nx[1] - p[1])
    ang = math.degrees(math.atan2(nx[1] - p[1], nx[0] - p[0]))
    print("   #%02d (%4.0f,%4.0f) → 下一段 %.0fpx  方位 %6.1f°" % (k, p[0], p[1], d, ang))

json.dump(dict(eps=EPS, n=len(simple), points=[[round(a, 1), round(b, 1)] for a, b in simple]),
          open(os.path.join(OUT, "v2_corners.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# 出图
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
img = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)
vis = img.copy()
for k in range(len(simple)):
    a = tuple(int(v) for v in simple[k])
    b = tuple(int(v) for v in simple[(k + 1) % len(simple)])
    cv2.line(vis, a, b, (0, 255, 0), 3)
for k, p in enumerate(simple):
    cv2.circle(vis, tuple(int(v) for v in p), 5, (0, 0, 255), -1)
    cv2.putText(vis, str(k), (int(p[0]) + 6, int(p[1]) - 6), cv2.FONT_HERSHEY_SIMPLEX,
                0.5, (255, 255, 0), 2)
cv2.drawMarker(vis, (1072, 772), (255, 0, 255), cv2.MARKER_CROSS, 25, 2)
crop = vis[280:860, 780:1450]
cv2.imwrite(os.path.join(OUT, "v2_corners.png"), crop)
print("\nsaved v2_corners.json / v2_corners.png")
