# -*- coding: utf-8 -*-
"""路线执行可行性量化：
Q1 全览图上 1px = 世界多少距离？用「同一段路，全览 vs 我的位置」的尺度比 + 已知移动量反推。
Q2 视野扇形（朝向）在真机帧里能不能测出角度？用灰锥 PCA 主方向。
Q3 153 个 waypoint 里，相邻点的方位角变化分布 —— 决定"转多少度"是否有足够辨识度。
"""
import cv2, numpy as np, os, sys, json, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL
W = json.load(open(os.path.join(OUT, "v2_waypoints.json"), encoding="utf-8"))
pts = W["waypoints"]
print("waypoints =", len(pts), " total = %.1f px" % W["total_len_px"])

# ---------- Q3 方位角变化分布 ----------
def ang(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))

turns = []
for i in range(1, len(pts) - 1):
    d = (ang(pts[i], pts[i + 1]) - ang(pts[i - 1], pts[i]) + 540) % 360 - 180
    turns.append(d)
turns = np.array(turns)
print("\nQ3 相邻转折角（度）: p10=%.0f p50=%.0f p90=%.0f  绝对值p90=%.0f  max=%.0f"
      % (np.percentile(turns, 10), np.percentile(turns, 50), np.percentile(turns, 90),
         np.percentile(abs(turns), 90), abs(turns).max()))
big = (abs(turns) > 60).sum()
print("    |转折|>60° 的数量 = %d / %d (%.0f%%)" % (big, len(turns), 100.0 * big / len(turns)))

# 直线段长度分布（连续同向）
lens = []
cur = 1
for i in range(1, len(turns)):
    if abs(turns[i]) < 12:
        cur += 1
    else:
        lens.append(cur + 1)
        cur = 1
lens.append(cur + 1)
print("    直线段步数分布: p50=%.0f p90=%.0f max=%d  段数=%d"
      % (np.percentile(lens, 50), np.percentile(lens, 90), max(lens), len(lens)))
print("    ⇒ 每段直线中位 %.0f 步 ≈ %.0f px（步长30）" % (np.percentile(lens, 50), np.percentile(lens, 50) * 30))

# ---------- Q1 尺度比 ----------
print("\nQ1 全览 vs 我的位置 的尺度比（用同一位置的同一房间 bbox）")
def room_boxes(nm):
    img = cv2.imdecode(np.fromfile(os.path.join(DIR, nm), dtype=np.uint8), cv2.IMREAD_COLOR)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    r = hud.MAP_ROOM_BAND
    m = ((H >= r["hue"][0]) & (H <= r["hue"][1]) & (S >= r["sat_min"]) & (S <= r["sat_max"]) &
         (V >= r["val_min"]) & (V <= r["val_max"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    return sorted([(int(st[i][4]), [int(v) for v in st[i][:4]]) for i in range(1, n)], reverse=True)[:5]

for nm in ["附加：特殊区域雕像交互位置(全览模式）.png", "附加：特殊区域雕像交互位置.png"]:
    print("  %s" % nm[:40])
    for a, bb in room_boxes(nm):
        print("     a=%6d bbox=%s  → 边长 %.0f x %.0f  等效边长 %.1f"
              % (a, bb, bb[2], bb[3], math.sqrt(a)))

# ---------- Q2 视野锥朝向 ----------
print("\nQ2 视野扇形朝向（灰锥 PCA）")
def cone_dir(img, cx, cy, rad=110):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    # 灰锥：低饱和、中等亮度（未探索的灰）
    m = ((S <= 60) & (V >= 70) & (V <= 190)).astype(np.uint8)
    yy, xx = np.mgrid[0:img.shape[0], 0:img.shape[1]]
    disc = ((xx - cx) ** 2 + (yy - cy) ** 2) <= rad * rad
    inner = ((xx - cx) ** 2 + (yy - cy) ** 2) >= 16 ** 2
    m = (m.astype(bool) & disc & inner)
    # 只取「锥尖以外」的、且与背景明显不同
    ys, xs = np.nonzero(m)
    if len(xs) < 50:
        return None, 0
    p = np.stack([xs - cx, ys - cy], 1).astype(np.float32)
    mu = p.mean(0)
    cov = np.cov((p - mu).T)
    w, v = np.linalg.eigh(cov)
    d = v[:, -1]
    a = math.degrees(math.atan2(d[1], d[0])) % 180
    return a, len(xs)

for tag, fr, nm in [("f11", "logs/_f11_frames", "frame_00124.png"),
                    ("f11", "logs/_f11_frames", "frame_00158.png"),
                    ("f11", "logs/_f11_frames", "frame_00084.png"),
                    ("f11", "logs/_f11_frames", "frame_00194.png"),
                    ("f12", "logs/_f12_frames", "frame_00098.png"),
                    ("f12", "logs/_f12_frames", "frame_00163.png")]:
    img = cv2.imdecode(np.fromfile(os.path.join(ROOT, fr, nm), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        continue
    # 先用两档找金盘
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    if n < 2:
        continue
    k = 1 + int(np.argmax(st[1:, 4]))
    cx, cy = int(ce[k][0]), int(ce[k][1])
    a, npix = cone_dir(img, cx, cy)
    print("  %s %s 金盘@(%d,%d) a=%.1f°  锥像素=%d" % (tag, nm, cx, cy, a if a is not None else -1, npix))

print("\nsaved nothing; 见 stdout")
