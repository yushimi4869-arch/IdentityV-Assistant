# -*- coding: utf-8 -*-
"""临时探测：从 V2 指引图提取红色闭环 + 绿色收尾段，生成航点表。

主人澄清：绿色**不是起点**，是逆时针绕一圈回来后的收尾段（与红色去程区分）。
⇒ 闭环 = 红色主体 + 绿色收尾。起点在金盘处（图上底部）。

方法：HSV 取红（两段 hue 合并）+ 绿 → 骨架 → BFS 按连通顺序排 → 等距重采样。
⚠️ 先出图人眼核对再落 JSON。
"""
import os
import sys
import json
import numpy as np
import cv2
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
V2 = os.path.join(SRC, "路线指引V2.png")


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


img = imread_u(V2)
hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]

# 红：hue 0-10 或 168-180，饱和足够
red = (((H <= 10) | (H >= 168)) & (S >= 120) & (V >= 110))
# 绿：hue 45-90
green = ((H >= 45) & (H <= 90) & (S >= 100) & (V >= 100))

print(f"红 {red.sum()} px   绿 {green.sum()} px")

# 只保留最大连通域（去 UI 噪点）
def biggest(mask):
    m = mask.astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    if n < 2:
        return mask
    k = 1 + int(np.argmax(st[1:, 4]))
    return (lab == k)


red_b, green_b = biggest(red), biggest(green)
print(f"红主体 {red_b.sum()} px   绿主体 {green_b.sum()} px")

# 连通（红+绿）后取整条闭环骨架
allm = (red_b | green_b).astype(np.uint8)
# 形态学闭运算补齐接缝
k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
allc = cv2.morphologyEx(allm, cv2.MORPH_CLOSE, k)
n, lab, st, _ = cv2.connectedComponentsWithStats(allc, 8)
comps = sorted(range(1, n), key=lambda i: -st[i, 4])
print(f"闭环连通域 {n-1} 个，最大 {st[comps[0],4]} px，其余 "
      + str([int(st[i, 4]) for i in comps[1:6]]))
loop = (lab == comps[0])

ys, xs = np.where(loop)
print(f"闭环 bbox x[{xs.min()},{xs.max()}] y[{ys.min()},{ys.max()}]")

# 骨架化（无 ximgproc，用连通序 + 贪心最近邻路径近似中线）
# 先用距离变换取中线候选，再沿路径行走
sk = np.zeros_like(loop, np.uint8)
dist = cv2.distanceTransform((~loop).astype(np.uint8), cv2.DIST_L2, 3)
# 局部极大
dil = cv2.dilate(dist, np.ones((7, 7), np.uint8))
ridge = (dist >= dil - 1e-6) & loop
if ridge.sum() < 20:
    # 退化：直接用 mask 质心路径
    ridge = loop

# BFS 从底部最靠下的脊点出发，走出一条覆盖整环的顺序（贪心最近邻 + 已访半径）
pts = np.column_stack(np.where(ridge))[:, ::-1]  # (x,y)
start_i = int(np.argmax(pts[:, 1]))
order = [start_i]
visited = np.zeros(len(pts), bool)
visited[start_i] = True
cur = pts[start_i]
import math
for _ in range(len(pts)):
    d = np.linalg.norm(pts - cur, axis=1)
    d[visited] = 1e9
    j = int(np.argmin(d))
    if d[j] > 120:      # 断开（环的两端），停
        break
    visited[j] = True
    order.append(j)
    cur = pts[j]
path = pts[order]
print(f"骨架点 {len(pts)}  走出 {len(path)} 点，起 ({path[0][0]},{path[0][1]}) "
      f"终 ({path[-1][0]},{path[-1][1]})")

# 等距重采样
def resample(p, step):
    out = [p[0]]
    acc = 0.0
    for i in range(1, len(p)):
        seg = np.linalg.norm(p[i] - p[i - 1])
        acc += seg
        while acc >= step:
            acc -= step
            t = 1.0 - acc / max(seg, 1e-9)
            out.append(p[i - 1] + (p[i] - p[i - 1]) * t)
    if np.linalg.norm(out[-1] - p[-1]) > step * 0.4:
        out.append(p[-1])
    return np.array(out, float)


ws = resample(path, 30.0)
print(f"重采样 {len(ws)} 航点")

# 起点吸附到玩家金盘（图上底部）
gold = ((H >= 14) & (H <= 34) & (S >= 110) & (V >= 140))
gold[:, :470] = False
gold[:, 1520:] = False
gold[:60, :] = False
gold[1000:, :] = False
n2, lab2, st2, _ = cv2.connectedComponentsWithStats(gold.astype(np.uint8), 8)
k2 = 1 + int(np.argmax(st2[1:, 4]))
gx = st2[k2, 0] + st2[k2, 2] // 2
gy = st2[k2, 1] + st2[k2, 3] // 2
print(f"玩家金盘 ({gx},{gy}) 面积 {st2[k2,4]}")
d2g = np.linalg.norm(ws - np.array([gx, gy]), axis=1)
print(f"航点距金盘最近 {d2g.min():.1f} px @ 序号 {int(np.argmin(d2g))}")

# 出核对图
vis = img.copy()
for i in range(len(ws) - 1):
    cv2.line(vis, tuple(np.int32(ws[i])), tuple(np.int32(ws[i + 1])), (255, 0, 255), 3)
for i, p in enumerate(ws):
    if i % 3 == 0:
        cv2.circle(vis, tuple(np.int32(p)), 4, (0, 255, 255), -1)
cv2.circle(vis, (gx, gy), 16, (0, 255, 0), 3)
cv2.putText(vis, "START", (gx + 20, gy + 6), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
imwrite_u(os.path.join(OUT, "v2_waypoints.png"), vis)

# 距离表
seg = np.linalg.norm(np.diff(ws, axis=0), axis=1)
print(f"总长 {seg.sum():.0f} px   段长 min/max {seg.min():.1f}/{seg.max():.1f}")

json.dump(dict(
    source=os.path.basename(V2),
    note="绿色=逆时针绕行后的收尾段（主人澄清，非起点）；红色=去程。闭环。",
    start_map=[int(gx), int(gy)],
    step_px=30, n=len(ws),
    waypoints=[[round(float(x), 1), round(float(y), 1)] for x, y in ws],
    total_len_px=round(float(seg.sum()), 1),
), open(os.path.join(OUT, "v2_waypoints.json"), "w", encoding="utf-8"),
    ensure_ascii=False, indent=1)
print("→ logs/route_guide/v2_waypoints.json / v2_waypoints.png")
