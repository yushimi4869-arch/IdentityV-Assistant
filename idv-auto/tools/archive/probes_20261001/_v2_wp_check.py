# -*- coding: utf-8 -*-
"""检查 v2_waypoints.json 的质量：步长分布、跳变、是否真闭环、与金盘锚点距离。"""
import json, math, sys, os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
P = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                 "logs", "route_guide", "v2_waypoints.json")
d = json.load(open(P, encoding="utf-8"))
print("type:", type(d).__name__)
if isinstance(d, dict):
    print("keys:", list(d.keys()))
    for k, v in d.items():
        if not isinstance(v, (list, dict)):
            print("  meta:", k, "=", v)
    pts = d.get("waypoints") or d.get("points") or []
else:
    pts = d
print("n =", len(pts))
print("first 5:", pts[:5])
print("last 5:", pts[-5:])

def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])

steps = [dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
steps.append(dist(pts[-1], pts[0]))
import statistics
print("step  min/med/max = %.1f / %.1f / %.1f" % (min(steps), statistics.median(steps), max(steps)))
big = [(i, round(s, 1), pts[i], pts[i + 1]) for i, s in enumerate(steps) if s > 45]
print("jumps >45px:", len(big))
for j in big[:20]:
    print("   idx", j[0], "step", j[1], j[2], "->", j[3])

total = sum(steps)
print("closed perimeter = %.1f px" % total)

# 金盘
GOLD = (1261, 588)
near = min(range(len(pts)), key=lambda i: dist(pts[i], GOLD))
print("nearest wp idx=%d %s d=%.1f" % (near, pts[near], dist(pts[near], GOLD)))
# 方位角序列（从金盘看每个 waypoint）
ang = [math.degrees(math.atan2(p[1] - GOLD[1], p[0] - GOLD[0])) for p in pts]
print("angle of nearest:", round(ang[near], 1))
