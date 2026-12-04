# -*- coding: utf-8 -*-
"""重建 V2 闭环航点：**沿骨架走**，而不是「贪心最近邻 + 距离阈值」。

为什么要重做（2026-10-01）：
  `_v2_route.py` 用的是「从最下方脊点出发，每步跳最近未访点，距离 > 120px 就停」。
  真机帧上把它的 153 个点画出来，**只覆盖了左半圈 + 顶部**，右侧整段红线零点
  （`logs/route_guide/real_N1_wp.png` 肉眼可证）。
  而且它报的 2735px 里含约 1100px 的**往复抖动**（顶部那块来回画），
  因为脊点密集、贪心会在同一段上反复横跳。

新做法：
  ① 红（两段 hue）+ 绿 → 闭运算合成一个连通域；
  ② **Zhang-Suen** 细化成 1px 骨架（形态学细化已证会产生 400+ 假分叉，弃用）；
  ③ 在骨架上**按 8 邻域走**：每步只看邻居，不设距离阈值 ⇒ 不会中途停；
     遇到分叉（度≥3）时选「与来时方向最接近」的邻居 ⇒ 不会横跳；
  ④ 走完得到有序曲线，报告覆盖率 / 长度 / 首尾是否闭合 / 与金盘距离；
  ⑤ 等距重采样成航点表。

⚠️ 只读 + 只写 `logs/route_guide/`。先出图人眼核对，再谈落地。
"""
import cv2
import numpy as np
import os
import sys
import json
import math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
GOLD = (1072, 772)          # 真机交叉验证过的金盘位置（S1/S2/S3/S5/N1/N2 同簇）

sys.path.insert(0, ROOT)
from core import hud                                   # noqa: E402


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


img = imread_u(SRC)
hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
P = hud.MAP_PANEL
inpanel = np.zeros(H.shape, bool)
inpanel[P[1]:P[3], P[0]:P[2]] = True

RED = (((H <= 6) | (H >= 173)) & (S >= 110) & (V >= 110) & inpanel)
GRN = ((H >= 50) & (H <= 90) & (S >= 90) & (V >= 90) & inpanel)

print("原始 红=%d 绿=%d px" % (RED.sum(), GRN.sum()))

# ---- 红组件普查：把「路线红线」与「红色标注字」分开 ----
n, lab, st, _ = cv2.connectedComponentsWithStats(RED.astype(np.uint8), 8)
print("\n红组件（area >= 100）：")
reds = []
for i in range(1, n):
    if st[i, 4] < 100:
        continue
    x, y, w, h, a = st[i]
    reds.append((int(a), int(x), int(y), int(w), int(h), i))
for a, x, y, w, h, i in sorted(reds, reverse=True):
    print("   area=%5d bbox=(%4d,%4d,%3d,%3d)" % (a, x, y, w, h))

# ⚠️ 2026-10-01 修正：**不能只取最大一个红组件**。
#   实测：路线红线被断成两个 —— area=7425 bbox=(884,320,495,451)（左半圈+顶部）
#   与 area=2254 bbox=(1070,591,218,217)（右半圈）。只取最大者 ⇒ 右半圈直接丢失，
#   这正是旧 `v2_waypoints` 只有左半圈的原因。
#   而**红色标注字**有共同形状特征：h == 14 且宽高比大（486/380/322/223/130 px 全是）。
#   ⇒ 判据 = 保留 min(w,h) >= 40 的红组件（真路线段的 min 维是 217/451）。
red_main = np.zeros_like(RED)
kept = []
for a, x, y, w, h, i in reds:
    if min(w, h) >= 40:
        red_main |= (lab == i)
        kept.append((a, x, y, w, h))
print("路线红组件（min(w,h)>=40）保留 %d 个，合计 %d px：%s"
      % (len(kept), red_main.sum(), kept))
if not kept:
    raise SystemExit("没找到路线红组件")

# 绿色同理：路线段与绿色文字分开。真路线段在底部横贯，min 维大。
n2, lab2, st2, _ = cv2.connectedComponentsWithStats(GRN.astype(np.uint8), 8)
grns = []
for i in range(1, n2):
    a = int(st2[i, 4])
    if a < 30:
        continue
    x, y, w, h = (int(v) for v in st2[i, :4])
    grns.append((a, x, y, w, h, i))
    print("   绿组件 area=%5d bbox=(%4d,%4d,%3d,%3d) min=%d" % (a, x, y, w, h, min(w, h)))
grns.sort(reverse=True)
grn_main = np.zeros_like(RED)
gkept = []
for a, x, y, w, h, i in grns:
    if min(w, h) >= 12 and a >= 60:          # 绿色文字笔画 min 维也小，先宽松取，后面靠闭运算连
        grn_main |= (lab2 == i)
        gkept.append((a, x, y, w, h))
print("绿色候选保留 %d 个，合计 %d px：%s" % (len(gkept), grn_main.sum(), gkept))

allm = (red_main | grn_main).astype(np.uint8)
allc = cv2.morphologyEx(allm, cv2.MORPH_CLOSE,
                        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)))
nc, lac, stc, _ = cv2.connectedComponentsWithStats(allc, 8)
comps = sorted(range(1, nc), key=lambda q: -stc[q, 4])
print("\n闭合后连通域：%d 个，面积 %s"
      % (nc - 1, [int(stc[q, 4]) for q in comps[:6]]))
loop = (lac == comps[0])
ys, xs = np.where(loop)
print("主闭环 area=%d bbox x[%d,%d] y[%d,%d]"
      % (loop.sum(), xs.min(), xs.max(), ys.min(), ys.max()))
# 线宽估计（面积 / 骨架长度，骨架长度后面算）

# ---- Zhang-Suen ----
def zhang_suen(m):
    I = (m > 0).astype(np.uint8)
    while True:
        changed = False
        for step in (0, 1):
            Pp = np.pad(I, 1)
            p2 = Pp[:-2, 1:-1]; p3 = Pp[:-2, 2:];  p4 = Pp[1:-1, 2:]
            p5 = Pp[2:, 2:];   p6 = Pp[2:, 1:-1];  p7 = Pp[2:, :-2]
            p8 = Pp[1:-1, :-2]; p9 = Pp[:-2, :-2]
            B = p2 + p3 + p4 + p5 + p6 + p7 + p8 + p9
            seq = [p2, p3, p4, p5, p6, p7, p8, p9, p2]
            A = sum(((seq[q] == 0) & (seq[q + 1] == 1)).astype(np.uint8) for q in range(8))
            if step == 0:
                cond = ((I == 1) & (B >= 2) & (B <= 6) & (A == 1) &
                        ((p2 * p4 * p6) == 0) & ((p4 * p6 * p8) == 0))
            else:
                cond = ((I == 1) & (B >= 2) & (B <= 6) & (A == 1) &
                        ((p2 * p4 * p8) == 0) & ((p2 * p6 * p8) == 0))
            if cond.any():
                I[cond] = 0
                changed = True
        if not changed:
            return I > 0


sk = zhang_suen(cv2.morphologyEx(loop.astype(np.uint8), cv2.MORPH_CLOSE,
                                 np.ones((5, 5), np.uint8)))
K = np.array([[1, 1, 1], [1, 0, 1], [1, 1, 1]], np.uint8)
deg = cv2.filter2D(sk.astype(np.uint8), -1, K, borderType=cv2.BORDER_CONSTANT) * sk
print("\n骨架 %d px  端点(度=1) %d  分叉(度>=3) %d"
      % (sk.sum(), int((deg == 1).sum()), int((deg >= 3).sum())))
print("→ 线宽估计 = area/骨架 = %.1f px" % (loop.sum() / max(1, sk.sum())))

# ---- 沿骨架行走（8 邻域，分叉选「最顺直」的邻居）----
NB = [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)]
pts = set((int(x), int(y)) for y, x in np.argwhere(sk))


def nbrs(p):
    return [(p[0] + dx, p[1] + dy) for dx, dy in NB if (p[0] + dx, p[1] + dy) in pts]


ends = [p for p in pts if len(nbrs(p)) == 1]
start = min(pts, key=lambda p: (p[0] - GOLD[0]) ** 2 + (p[1] - GOLD[1]) ** 2)
print("端点 %d 个；离金盘最近的骨架点 %s（%.1f px）"
      % (len(ends), start, math.hypot(start[0] - GOLD[0], start[1] - GOLD[1])))

# 起点优先取端点（若链条两端不闭合），否则任取
cur = min(ends, key=lambda p: (p[0] - start[0]) ** 2 + (p[1] - start[1]) ** 2) if ends else start
path = [cur]
visited = {cur}
prev_dir = None
while True:
    cand = [q for q in nbrs(cur) if q not in visited]
    if not cand:
        break
    if prev_dir is None or len(cand) == 1:
        nxt = cand[0]
    else:
        # 选与来时方向最接近的（点积最大）
        nxt = max(cand, key=lambda q: (q[0] - cur[0]) * prev_dir[0] + (q[1] - cur[1]) * prev_dir[1])
    prev_dir = (nxt[0] - cur[0], nxt[1] - cur[1])
    visited.add(nxt)
    path.append(nxt)
    cur = nxt

pl = np.array(path, float)
seg = np.linalg.norm(np.diff(pl, axis=0), axis=1)
print("\n走出 %d 点 / 骨架 %d 点  = **覆盖 %.1f%%**"
      % (len(path), sk.sum(), 100.0 * len(path) / sk.sum()))
print("路径长度 %.1f px（骨架点直连长度；45° 步算 1.414）" % seg.sum())
print("起点 %s 距金盘 %.1f px" % (path[0], math.hypot(path[0][0] - GOLD[0], path[0][1] - GOLD[1])))
print("终点 %s 距金盘 %.1f px" % (path[-1], math.hypot(path[-1][0] - GOLD[0], path[-1][1] - GOLD[1])))
print("首尾相距 %.1f px  （=闭环缝隙）" % np.linalg.norm(pl[0] - pl[-1]))

# 转向统计
if len(pl) > 3:
    d = np.diff(pl, axis=0)
    ang = np.degrees(np.arctan2(d[:, 1], d[:, 0]))
    turn = np.abs((np.diff(ang) + 180) % 360 - 180)
    print("单步转向: 中位 %.1f°  p90 %.1f°  最大 %.1f°  >120° 占比 %.1f%%"
          % (np.median(turn), np.percentile(turn, 90), turn.max(),
             100.0 * (turn > 120).mean()))

# ---- 等距重采样 ----
def resample(p, step):
    out = [p[0]]
    acc = 0.0
    for i in range(1, len(p)):
        s = np.linalg.norm(p[i] - p[i - 1])
        acc += s
        while acc >= step:
            acc -= step
            t = 1.0 - acc / max(s, 1e-9)
            out.append(p[i - 1] + (p[i] - p[i - 1]) * t)
    if np.linalg.norm(out[-1] - p[-1]) > step * 0.4:
        out.append(p[-1])
    return np.array(out, float)


ws = resample(pl, 20.0)
print("重采样 step=20px → %d 航点" % len(ws))

# ---- 出图 ----
vis = img.copy()
col = np.linspace(0, 255, max(1, len(path) - 1)).astype(np.uint8)
for i in range(len(path) - 1):
    cv2.line(vis, path[i], path[i + 1], (255, int(col[i]) // 2, 0), 2)
for i, p in enumerate(ws):
    cv2.circle(vis, (int(p[0]), int(p[1])), 3, (0, 255, 255), -1)
    if i % 10 == 0:
        cv2.putText(vis, str(i), (int(p[0]) + 4, int(p[1]) - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
cv2.circle(vis, (int(ws[0][0]), int(ws[0][1])), 9, (0, 255, 0), 2)
cv2.circle(vis, (int(ws[-1][0]), int(ws[-1][1])), 9, (255, 0, 0), 2)
cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 21, 2)
cv2.putText(vis, "LEN=%.0f n=%d cov=%.0f%%" % (seg.sum(), len(ws),
                                                100.0 * len(path) / sk.sum()),
            (760, 1050), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
imwrite_u(os.path.join(OUT, "v2_loop.png"), vis)
imwrite_u(os.path.join(OUT, "v2_loop_crop.png"), vis[300:840, 780:1460])

json.dump(dict(source=os.path.basename(SRC),
               method="zhang_suen_skeleton_walk_straightest",
               gold=GOLD,
               skel_px=int(sk.sum()), curve_len_px=round(float(seg.sum()), 1),
               coverage=round(100.0 * len(path) / sk.sum(), 2),
               start=list(path[0]), end=list(path[-1]),
               step_px=20.0, n=len(ws),
               waypoints=[[round(float(x), 1), round(float(y), 1)] for x, y in ws],
               full_path=[[int(x), int(y)] for x, y in path]),
          open(os.path.join(OUT, "v2_loop.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("\nsaved v2_loop.png / v2_loop_crop.png / v2_loop.json")
