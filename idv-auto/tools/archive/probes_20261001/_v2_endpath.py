# -*- coding: utf-8 -*-
"""修正版：不无脑剪毛刺（会剪穿闭环），改用「连通域分析找最长路径」的稳健方案。
思路：把骨架当成图，找一条覆盖尽量多边的路径 —— 用「Hierholzer 类」的
     最长简单路径近似：从起点做 BFS 求最远点，再从最远点做「尽量回起点」的 DFS。
更稳的做法：既然红+绿本身就是一条从起点出发绕一圈回到起点的**开放曲线**，
直接对骨架做**端点对**（度=1 的点）分析：
   - 若端点=2 ⇒ 就是一条开放曲线，从一个端点到另一个端点走一遍即可（最简单！）
   - 若端点=0 ⇒ 纯环
先看端点数。
"""
import cv2, numpy as np, os, sys, json, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
GOLD = (1072, 772)

img = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)
hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
x1, y1, x2, y2 = 470, 60, 1520, 1000
inpanel = np.zeros(H.shape, bool); inpanel[y1:y2, x1:x2] = True
RED = (((H <= 6) | (H >= 173)) & (S >= 110) & (V >= 110) & inpanel)
GRN = ((H >= 50) & (H <= 90) & (S >= 90) & (V >= 90) & inpanel)

def main_comp(mask):
    m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(st[1:, 4]))
    return (lab == k)

rm, gm = main_comp(RED), main_comp(GRN)
both = (rm | gm).astype(np.uint8)
both = cv2.morphologyEx(both, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
n, lab, st, _ = cv2.connectedComponentsWithStats(both, 8)
k = 1 + int(np.argmax(st[1:, 4]))
loop = (lab == k)

def skeleton(mask):
    m = (mask.astype(np.uint8) * 255)
    sk = np.zeros_like(m)
    el = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    tmp = m.copy()
    while cv2.countNonZero(tmp) > 0:
        er = cv2.erode(tmp, el); op = cv2.dilate(er, el)
        sk = cv2.bitwise_or(sk, cv2.subtract(tmp, op)); tmp = er
    return sk > 0

sk = skeleton(loop)
K = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], np.uint8)
nc = cv2.filter2D(sk.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT)
nc = nc * sk
ends = np.argwhere(sk & (nc == 1))
branch = np.argwhere(sk & (nc >= 3))
print("骨架 %d px   端点(度1)=%d   分叉(度>=3)=%d" % (sk.sum(), len(ends), len(branch)))
for e in ends[:20]:
    print("   端点 yx=(%d,%d)" % (e[0], e[1]))
for b in branch[:20]:
    print("   分叉 yx=(%d,%d) 度=%d" % (b[0], b[1], nc[b[0], b[1]]))

# 直接按「端点对最短路」走：若端点=2，最短路就是整条曲线
pts = set((int(x), int(y)) for y, x in np.argwhere(sk))
print("骨架点集 =", len(pts))

import heapq
def bfs_path(pts, s, t):
    import collections
    prev = {s: None}
    dq = collections.deque([s])
    while dq:
        c = dq.popleft()
        if c == t:
            break
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                q = (c[0] + dx, c[1] + dy)
                if q in pts and q not in prev:
                    prev[q] = c; dq.append(q)
    if t not in prev:
        return None
    p = [t]
    while prev[p[-1]] is not None:
        p.append(prev[p[-1]])
    return p[::-1]

if len(ends) >= 2:
    e_list = [(int(e[1]), int(e[0])) for e in ends]
    best = None
    for i in range(len(e_list)):
        for j in range(i + 1, len(e_list)):
            p = bfs_path(pts, e_list[i], e_list[j])
            if p and (best is None or len(p) > len(best[0])):
                best = (p, e_list[i], e_list[j])
    if best:
        p, a, b = best
        print("\n端点对最长最短路: %s → %s  长度 %d 点" % (a, b, len(p)))
        print("  覆盖 %.1f%% 的骨架点" % (100.0 * len(p) / len(pts)))
        d0 = math.hypot(p[-1][0] - p[0][0], p[-1][1] - p[0][1])
        dg = min(math.hypot(q[0] - GOLD[0], q[1] - GOLD[1]) for q in [p[0], p[-1]])
        print("  两端相距 %.1f px，距金盘最近 %.1f px" % (d0, dg))
        vis = img.copy()
        for i in range(len(p) - 1):
            cv2.line(vis, p[i], p[i + 1], (255, 0, 255), 2)
        cv2.circle(vis, p[0], 8, (0, 255, 255), -1)
        cv2.circle(vis, p[-1], 8, (255, 255, 0), -1)
        cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 21, 2)
        cv2.imwrite(os.path.join(OUT, "v2_endpath.png"), vis[280:860, 780:1450])
        json.dump(p, open(os.path.join(OUT, "v2_endpath.json"), "w", encoding="utf-8"))
        print("saved v2_endpath.png / v2_endpath.json")
