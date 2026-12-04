# -*- coding: utf-8 -*-
"""把三份路线放在同一张图上对比，颜色渐变表示「走的先后」：
 A route_wp.json        (61 点 @30px，上一轮从未标注原图提取)
 B v2_waypoints.json    (153 点，本轮从 V2 提取，已知顺序有往复)
 C v2_zs_order.json     (1211 点，Zhang-Suen 有序曲线，覆盖 95%)
另画每份的「起点(黄圈)/终点(蓝圈)」与真金盘(红十字)。
"""
import cv2, numpy as np, os, sys, json, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
GOLD = (1072, 772)

base = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)

def loadjson(p):
    if not os.path.exists(p):
        return None
    d = json.load(open(p, encoding="utf-8"))
    if isinstance(d, dict):
        d = d.get("waypoints") or d.get("points") or []
    return [(float(a), float(b)) for a, b in d]

SETS = [
    ("A_route_wp", loadjson(os.path.join(OUT, "route_wp.json"))),
    ("B_v2_waypoints", loadjson(os.path.join(OUT, "v2_waypoints.json"))),
    ("C_zs_order", loadjson(os.path.join(OUT, "v2_zs_order.json"))),
]

tiles = []
for name, pts in SETS:
    if not pts:
        print(name, "缺失"); continue
    vis = base.copy()
    n = len(pts)
    col = np.linspace(0, 255, max(1, n - 1)).astype(np.uint8)
    for i in range(n - 1):
        cv2.line(vis, (int(pts[i][0]), int(pts[i][1])),
                 (int(pts[i + 1][0]), int(pts[i + 1][1])),
                 (int(col[i]), 40, int(255 - col[i])), 3)
    cv2.circle(vis, (int(pts[0][0]), int(pts[0][1])), 11, (0, 255, 255), 3)      # 起点 黄
    cv2.circle(vis, (int(pts[-1][0]), int(pts[-1][1])), 11, (255, 255, 0), 3)     # 终点 青
    cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 31, 3)               # 金盘 红
    # 统计
    L = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(n - 1))
    d_start = math.hypot(pts[0][0] - GOLD[0], pts[0][1] - GOLD[1])
    d_end = math.hypot(pts[-1][0] - GOLD[0], pts[-1][1] - GOLD[1])
    d_close = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
    # 顺序「往复度」：相邻段方向反转的比例
    rev = 0
    for i in range(1, n - 1):
        a = math.atan2(pts[i][1] - pts[i - 1][1], pts[i][0] - pts[i - 1][0])
        b = math.atan2(pts[i + 1][1] - pts[i][1], pts[i + 1][0] - pts[i][0])
        t = abs((math.degrees(b - a) + 540) % 360 - 180)
        if t > 120:
            rev += 1
    print("%-16s n=%4d 总长=%6.0f 起距金盘=%5.1f 终距金盘=%5.1f 首尾距=%5.1f 反转角>120°占比=%4.0f%%"
          % (name, n, L, d_start, d_end, d_close, 100.0 * rev / max(1, n - 2)))
    crop = vis[300:840, 800:1440]
    crop = cv2.resize(crop, (640, 540))
    cv2.putText(crop, name, (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    cv2.putText(crop, "n=%d L=%.0f" % (n, L), (8, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                (255, 255, 255), 1)
    tiles.append(crop)

sheet = np.hstack(tiles)
cv2.imwrite(os.path.join(OUT, "v2_route_cmp.png"), sheet)
print("\nsaved v2_route_cmp.png", sheet.shape)
