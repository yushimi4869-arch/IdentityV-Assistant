# -*- coding: utf-8 -*-
"""Zhang-Suen 细化（标准算法）得到干净 1px 骨架，再按端点对求最短路得到有序闭环。
替代前两轮的「形态学细化」（会产生 400+ 假分叉）。
"""
import cv2, numpy as np, os, sys, json, math, collections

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
print("red=%d green=%d" % (rm.sum(), gm.sum()))

# ---- Zhang-Suen 细化 ----
def zhang_suen(img):
    I = (img > 0).astype(np.uint8)
    changed = True
    while changed:
        changed = False
        for step in (0, 1):
            P = np.pad(I, 1)
            p2 = P[:-2, 1:-1]; p3 = P[:-2, 2:]; p4 = P[1:-1, 2:]
            p5 = P[2:, 2:];   p6 = P[2:, 1:-1]; p7 = P[2:, :-2]
            p8 = P[1:-1, :-2]; p9 = P[:-2, :-2]
            B = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
            seq = [p2, p3, p4, p5, p6, p7, p8, p9, p2]
            A = sum(((seq[k] == 0) & (seq[k + 1] == 1)).astype(np.uint8) for k in range(8))
            if step == 0:
                cond = (I == 1) & (B >= 2) & (B <= 6) & (A == 1) & \
                       ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0)
            else:
                cond = (I == 1) & (B >= 2) & (B <= 6) & (A == 1) & \
                       ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0)
            if cond.any():
                I[cond] = 0
                changed = True
    return I > 0

def skel(mask):
    m = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return zhang_suen(m)

K = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], np.uint8)

def stats(sk):
    nc = cv2.filter2D(sk.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT) * sk
    return int(sk.sum()), int((nc == 1).sum()), int((nc >= 3).sum())

skR, skG = skel(rm), skel(gm)
print("red  骨架: %d px  端点=%d 分叉=%d" % stats(skR))
print("green 骨架: %d px  端点=%d 分叉=%d" % stats(skG))
skAll = skR | skG
print("合并骨架: %d px  端点=%d 分叉=%d" % stats(skAll))

# ---- 修分叉：把「度>=3」的集群收缩掉（用 3x3 闭运算后取最大连通路径）----
def prune_to_curve(sk, max_iter=400):
    """反复删除度=1 且不属于最长路径的短枝：简单做法 = 反复删端点，直到只剩主曲线。
    对「一条带稀疏小枝的曲线」有效：小枝先被吃光。"""
    cur = sk.copy()
    for it in range(max_iter):
        nc = cv2.filter2D(cur.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT) * cur
        ends = cur & (nc == 1)
        if ends.sum() <= 2:
            break
        cur = cur & ~ends
    return cur, it

pruned, iters = prune_to_curve(skAll)
print("剪枝 %d 轮 → %d px  端点=%d 分叉=%d" % (iters, *stats(pruned)))

def build(pts):
    return pts

def bfs(pts, s, t, cap=20000):
    prev = {s: None}
    dq = collections.deque([s])
    while dq and len(prev) < cap:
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

def order_curve(sk, gold):
    pts = set((int(x), int(y)) for y, x in np.argwhere(sk))
    nc = cv2.filter2D(sk.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT) * sk
    ends = [(int(e[1]), int(e[0])) for e in np.argwhere(sk & (nc == 1))]
    start = min(pts, key=lambda p: (p[0] - gold[0]) ** 2 + (p[1] - gold[1]) ** 2)
    if len(ends) >= 2:
        # 取距起点最近的端点作为一端，另一端取路径最长者
        e0 = min(ends, key=lambda p: (p[0] - start[0]) ** 2 + (p[1] - start[1]) ** 2)
        best = None
        for e in ends:
            p = bfs(pts, e0, e)
            if p and (best is None or len(p) > len(best)):
                best = p
        if best:
            return best, len(pts), start, e0
    # 纯环：从 start 出发，贪心沿环路走（每步不回头）
    return None, len(pts), start, None

p, n_pts, start, e0 = order_curve(pruned, GOLD)
if p:
    print("\n有序曲线: %d 点 / 骨架 %d 点（覆盖 %.1f%%）" % (len(p), n_pts, 100.0 * len(p) / n_pts))
    print("  起点 %s  另一端 %s" % (p[0], p[-1]))
    print("  起点距金盘 %.1f  终点距金盘 %.1f"
          % (math.hypot(p[0][0] - GOLD[0], p[0][1] - GOLD[1]),
             math.hypot(p[-1][0] - GOLD[0], p[-1][1] - GOLD[1])))
    vis = img.copy()
    col = np.linspace(0, 255, len(p) - 1).astype(np.uint8)
    for i in range(len(p) - 1):
        cv2.line(vis, p[i], p[i + 1], (int(col[i]), 60, 255 - int(col[i])), 2)
    cv2.circle(vis, p[0], 9, (0, 255, 255), 2)
    cv2.circle(vis, p[-1], 9, (255, 255, 0), 2)
    cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 21, 2)
    cv2.imwrite(os.path.join(OUT, "v2_zs_order.png"), vis[280:860, 780:1450])
    json.dump(p, open(os.path.join(OUT, "v2_zs_order.json"), "w", encoding="utf-8"))
    print("saved v2_zs_order.png / v2_zs_order.json")
else:
    print("\n未得到有序曲线")
    vis = img.copy()
    vis[pruned] = (255, 0, 255)
    cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 21, 2)
    cv2.imwrite(os.path.join(OUT, "v2_zs_skel.png"), vis[280:860, 780:1450])
    print("saved v2_zs_skel.png")
