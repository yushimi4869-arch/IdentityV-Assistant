# -*- coding: utf-8 -*-
"""V2 红/绿分离 + 骨架端点分析 + 从真金盘出发的有序闭环。
目标：确认 (a) 红线是开放弧还是闭环 (b) 弧端点是否靠近金盘 (c) 方向。
"""
import cv2, numpy as np, os, sys, json, math
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
OUT = os.path.join(ROOT, "logs", "route_guide")
GOLD = (1072, 772)   # 真金盘（修正）

img = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)
hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)

# 面板内
x1, y1, x2, y2 = 470, 60, 1520, 1000
inpanel = np.zeros(H.shape, bool)
inpanel[y1:y2, x1:x2] = True

RED = (((H <= 6) | (H >= 173)) & (S >= 110) & (V >= 110) & inpanel)
GRN = ((H >= 50) & (H <= 90) & (S >= 90) & (V >= 90) & inpanel)
print("red px=%d  green px=%d" % (RED.sum(), GRN.sum()))

def biggest(mask, min_area=60):
    m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None, None, []
    order = sorted(range(1, n), key=lambda i: -st[i][4])
    best = order[0]
    keep = np.isin(lab, [i for i in order if st[i][4] >= min_area])
    return keep, st[best], [(int(st[i][4]), [int(v) for v in st[i][:4]]) for i in order[:6]]

redm, redst, redall = biggest(RED)
grnm, grnst, grnall = biggest(GRN)
print("red  largest", redst, "comps", redall[:4])
print("green largest", grnst, "comps", grnall[:4])

# 骨架（形态学细化替身：用 distance ridge）
def skeleton(mask):
    m = mask.astype(np.uint8) * 255
    sk = np.zeros_like(m)
    el = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    tmp = m.copy()
    while cv2.countNonZero(tmp) > 0:
        er = cv2.erode(tmp, el)
        op = cv2.dilate(er, el)
        sk = cv2.bitwise_or(sk, cv2.subtract(tmp, op))
        tmp = er
    return sk > 0

def endpoints(sk):
    k = np.array([[1, 1, 1], [1, 10, 1], [1, 1, 1]], np.uint8)
    nb = cv2.filter2D(sk.astype(np.uint8), -1, k, borderType=cv2.BORDER_CONSTANT)
    ends = (sk & (nb == 11))
    ys, xs = np.nonzero(ends)
    return list(zip(xs.tolist(), ys.tolist()))

skR = skeleton(redm)
skG = skeleton(grnm)
print("red skeleton px=%d  green skeleton px=%d" % (skR.sum(), skG.sum()))
eR, eG = endpoints(skR), endpoints(skG)
print("red endpoints=%d %s" % (len(eR), eR[:12]))
print("green endpoints=%d %s" % (len(eG), eG[:12]))

def dd(p, q):
    return math.hypot(p[0] - q[0], p[1] - q[1])

print("\n-- 各端点到真金盘 %s 的距离 --" % (GOLD,))
for tag, e in (("R", eR), ("G", eG)):
    for p in e[:12]:
        print("  %s %s  d=%.1f" % (tag, p, dd(p, GOLD)))

# 红绿最近点对（= 用户红绿交界，即起点/终点）
ysR, xsR = np.nonzero(skR)
ysG, xsG = np.nonzero(skG)
pR = np.stack([xsR, ysR], 1).astype(np.float32)
pG = np.stack([xsG, ysG], 1).astype(np.float32)
# 用网格加速
from scipy.spatial import cKDTree  # noqa
tree = cKDTree(pG)
d, idx = tree.query(pR, k=1)
i0 = int(np.argmin(d))
joinR = tuple(pR[i0].astype(int).tolist())
joinG = tuple(pG[idx[i0]].astype(int).tolist())
print("\n红绿最近点: R%s  G%s  d=%.1f  (距金盘 R %.1f / G %.1f)"
      % (joinR, joinG, d[i0], dd(joinR, GOLD), dd(joinG, GOLD)))

out = dict(gold=list(GOLD), red_px=int(RED.sum()), green_px=int(GRN.sum()),
           red_bbox=[int(v) for v in redst[:4]], green_bbox=[int(v) for v in grnst[:4]],
           red_endpoints=eR[:20], green_endpoints=eG[:20],
           join_R=list(joinR), join_G=list(joinG))
json.dump(out, open(os.path.join(OUT, "v2_rg_split.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# 出图：骨架 + 端点 + 金盘
vis = img.copy()
vis[skR] = (255, 255, 255)
vis[skG] = (0, 255, 255)
for p in eR:
    cv2.circle(vis, p, 7, (255, 0, 255), 2)
for p in eG:
    cv2.circle(vis, p, 7, (255, 255, 0), 2)
cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 31, 2)
cv2.circle(vis, joinR, 9, (0, 140, 255), 2)
crop = vis[280:840, 850:1420]
cv2.imwrite(os.path.join(OUT, "v2_rg_split.png"), crop)
print("saved v2_rg_split.png / v2_rg_split.json")
