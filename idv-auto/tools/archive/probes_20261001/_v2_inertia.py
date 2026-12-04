# -*- coding: utf-8 -*-
"""重排闭环：先剪骨架毛刺，再用「惯性走法」（每步选与前进方向偏转最小的未访问邻居）
沿骨架走一圈。这是替代上一轮「贪心最近邻」的正确做法。
出图人眼核对后再落 waypoints。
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

# 各自取主体连通域（排除黄色标注里混进来的碎片）
def main_comp(mask):
    m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    if n <= 1:
        return None
    k = 1 + int(np.argmax(st[1:, 4]))
    return (lab == k)

rm, gm = main_comp(RED), main_comp(GRN)
print("red main=%d  green main=%d" % (rm.sum(), gm.sum()))

# 闭合：把红绿合并，并对相邻 8px 内做膨胀桥接
both = (rm | gm).astype(np.uint8)
both = cv2.morphologyEx(both, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
n, lab, st, ce = cv2.connectedComponentsWithStats(both, 8)
k = 1 + int(np.argmax(st[1:, 4]))
loop = (lab == k)
print("合并后最大连通域 = %d px（总 %d）" % (loop.sum(), both.sum()))

# 骨架
def skeleton(mask):
    m = (mask.astype(np.uint8) * 255)
    sk = np.zeros_like(m)
    el = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    tmp = m.copy()
    while cv2.countNonZero(tmp) > 0:
        er = cv2.erode(tmp, el)
        op = cv2.dilate(er, el)
        sk = cv2.bitwise_or(sk, cv2.subtract(tmp, op))
        tmp = er
    return sk > 0

sk = skeleton(loop)
print("骨架 = %d px" % sk.sum())

# 剪毛刺：反复移除只有 1 个邻居的点
K = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], np.uint8)
def neighbors_count(m):
    return cv2.filter2D(m.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT)

cur = sk.copy()
for it in range(200):
    nc = neighbors_count(cur)
    ends = cur & (nc <= 1)
    if not ends.any():
        break
    cur = cur & ~ends
print("剪毛刺 %d 轮后 = %d px" % (it, cur.sum()))

pts = set(zip(*np.nonzero(cur.T)))   # (x, y)
print("点集 =", len(pts))

# 起点：距金盘最近的骨架点
start = min(pts, key=lambda p: (p[0] - GOLD[0]) ** 2 + (p[1] - GOLD[1]) ** 2)
print("起点 =", start, " 距金盘 %.1f" % math.hypot(start[0] - GOLD[0], start[1] - GOLD[1]))

NB = [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dx, dy) != (0, 0)]

def walk(start, pts, max_steps=60000):
    order = [start]
    nxt = None
    # 第一步：任选一个邻居
    for d in NB:
        q = (start[0] + d[0], start[1] + d[1])
        if q in pts:
            nxt = q; break
    if nxt is None:
        return order, 0
    order.append(nxt)
    prev, curt = start, nxt
    used = {start}
    stall = 0
    while len(order) < max_steps:
        dx, dy = curt[0] - prev[0], curt[1] - prev[1]
        best, best_ang, best_d = None, 9e9, 9e9
        for d in NB:
            q = (curt[0] + d[0], curt[1] + d[1])
            if q not in pts or q in used:
                continue
            ang = math.atan2(d[1], d[0]) - math.atan2(dy, dx)
            ang = abs((ang + math.pi) % (2 * math.pi) - math.pi)
            dd = d[0] * d[0] + d[1] * d[1]
            if ang < best_ang - 1e-9 or (abs(ang - best_ang) < 1e-9 and dd < best_d):
                best, best_ang, best_d = q, ang, dd
        if best is None:
            stall += 1
            # 死路：允许回溯一步重试（跳过该点的 visited 标记）
            if len(order) >= 2:
                order.pop()
                prev, curt = order[-2] if len(order) >= 2 else start, order[-1]
                used.discard(curt)
                if stall > 50:
                    break
                continue
            break
        used.add(best)
        order.append(best)
        prev, curt = curt, best
    return order, len(used)

order, used_n = walk(start, pts)
print("走到 %d 点（骨架 %d 点，覆盖 %.1f%%）" % (len(order), len(pts), 100.0 * used_n / len(pts)))
if len(order) > 3:
    d = math.hypot(order[-1][0] - start[0], order[-1][1] - start[1])
    print("末点 %s 距起点 %.1f px ⇒ %s" % (order[-1], d, "闭环" if d < 30 else "未闭合"))

# 出图
vis = img.copy()
for i in range(len(order) - 1):
    cv2.line(vis, order[i], order[i + 1], (255, 0, 255), 2)
cv2.circle(vis, start, 8, (0, 255, 255), -1)
cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 21, 2)
cv2.imwrite(os.path.join(OUT, "v2_inertia.png"), vis[280:860, 780:1450])
print("saved v2_inertia.png")

json.dump([[int(a), int(b)] for a, b in order],
          open(os.path.join(OUT, "v2_order_raw.json"), "w", encoding="utf-8"))
print("saved v2_order_raw.json  n=%d" % len(order))
