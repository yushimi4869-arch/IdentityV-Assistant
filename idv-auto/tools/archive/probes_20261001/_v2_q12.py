# -*- coding: utf-8 -*-
"""两个问题：
Q1 f11 的「全览」帧里，金盘标记(放宽 min_area)是否随玩家移动 ⇒ 全览能否当绝对坐标读数器
Q2 S4 异常（phaseCorrelate resp 0.169 / Dice 0.36）到底是「不同楼」还是「同一楼多画了一块」
"""
import cv2, numpy as np, os, sys, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud
from core.vision import TemplateBank

P = hud.MAP_PANEL
bank = TemplateBank()
log = []
def say(s):
    print(s); log.append(s)

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

# ---------- Q1 ----------
say("=" * 70)
say("Q1  f11 全览帧金盘检测（min_area 放宽到 30）")
FR = os.path.join(ROOT, "logs", "_f11_frames")
names = sorted(os.listdir(FR))
ov_names = ["frame_00115.png", "frame_00116.png", "frame_00117.png", "frame_00118.png",
            "frame_00119.png", "frame_00137.png", "frame_00138.png", "frame_00146.png",
            "frame_00147.png", "frame_00216.png", "frame_00217.png", "frame_00225.png",
            "frame_00226.png", "frame_00227.png", "frame_00228.png", "frame_00229.png",
            "frame_00084.png", "frame_00087.png", "frame_00020.png", "frame_00060.png"]
for nm in ov_names:
    f = os.path.join(FR, nm)
    if not os.path.exists(f):
        say("  %s MISSING" % nm); continue
    img = load(f)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    cand = [(int(st[i][4]), [int(v) for v in st[i][:4]], (round(float(ce[i][0]), 1), round(float(ce[i][1]), 1)))
            for i in range(1, n) if st[i][4] >= 30]
    cand.sort(key=lambda t: -t[0])
    say("  %s  候选(>=30px)=%d  %s" % (nm, len(cand), cand[:3]))

# ---------- Q2 ----------
say("")
say("=" * 70)
say("Q2  S4 与 V2 的地图楼层轮廓对比")
def edge_norm(img):
    p = img[P[1]:P[3], P[0]:P[2]]
    g = cv2.medianBlur(cv2.cvtColor(p, cv2.COLOR_BGR2GRAY), 3)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, 3); gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, 3)
    e = np.sqrt(gx * gx + gy * gy)
    return e

A = edge_norm(load(os.path.join(DIR, "路线指引V2.png")))
B = edge_norm(load(os.path.join(DIR, "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png")))

def n01(a):
    a = a - a.mean(); s = a.std(); return (a / (s if s > 1e-6 else 1)).astype(np.float32)

# 全平移扫描搜最优（不只看相位相关）
best = None
for dy in range(-120, 121, 4):
    for dx in range(-120, 121, 4):
        Bs = np.roll(np.roll(B, dy, 0), dx, 1)
        ta, tb = np.percentile(A, 90), np.percentile(Bs, 90)
        A2, B2 = A > ta, Bs > tb
        d = 2.0 * (A2 & B2).sum() / max(1, A2.sum() + B2.sum())
        if best is None or d > best[0]:
            best = (d, dx, dy)
say("  V2 vs S4 粗扫最优: Dice=%.3f @dx=%d dy=%d" % best)
d0, dx0, dy0 = best
for dy in range(dy0 - 6, dy0 + 7, 2):
    for dx in range(dx0 - 6, dx0 + 7, 2):
        Bs = np.roll(np.roll(B, dy, 0), dx, 1)
        ta, tb = np.percentile(A, 90), np.percentile(Bs, 90)
        A2, B2 = A > ta, Bs > tb
        d = 2.0 * (A2 & B2).sum() / max(1, A2.sum() + B2.sum())
        if d > best[0]:
            best = (d, dx, dy)
say("  精扫最优: Dice=%.3f @dx=%d dy=%d" % best)
say("  （对照：V2 vs S1 Dice=0.914）")

# 缩放扫描：S4 是不是换个 zoom
say("")
say("  S4 缩放扫描（在 0.8~1.25 之间找最优）")
for sc in [0.80, 0.85, 0.90, 0.95, 1.00, 1.05, 1.10, 1.15, 1.20, 1.25]:
    h, w = B.shape
    Bs = cv2.resize(B, (int(w * sc), int(h * sc)))
    # 居中裁到 (h,w)
    if Bs.shape[0] >= h:
        y0 = (Bs.shape[0] - h) // 2; Bs = Bs[y0:y0 + h]
    else:
        pad = h - Bs.shape[0]; Bs = np.pad(Bs, ((pad // 2, pad - pad // 2), (0, 0)))
    if Bs.shape[1] >= w:
        x0 = (Bs.shape[1] - w) // 2; Bs = Bs[:, x0:x0 + w]
    else:
        pad = w - Bs.shape[1]; Bs = np.pad(Bs, ((0, 0), (pad // 2, pad - pad // 2)))
    ta, tb = np.percentile(A, 90), np.percentile(Bs, 90)
    A2, B2 = A > ta, Bs > tb
    d = 2.0 * (A2 & B2).sum() / max(1, A2.sum() + B2.sum())
    say("    scale=%.2f  Dice=%.3f" % (sc, d))

# S4 的暖棕连通域 bbox 与 V2 对比
say("")
def warm_bbox(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    r = hud.MAP_ROOM_BAND
    m = ((H >= r["hue"][0]) & (H <= r["hue"][1]) & (S >= r["sat_min"]) & (S <= r["sat_max"]) &
         (V >= r["val_min"]) & (V <= r["val_max"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = sorted([(int(st[i][4]), [int(v) for v in st[i][:4]]) for i in range(1, n)], reverse=True)
    return out[:10]

for nm in ["路线指引V2.png", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"]:
    say("  %s" % nm[:40])
    for a, bb in warm_bbox(load(os.path.join(DIR, nm))):
        if a < 800: continue
        say("     a=%6d bbox=%s" % (a, bb))

open(os.path.join(OUT, "v2_q12.txt"), "w", encoding="utf-8").write("\n".join(log))
say("")
say("saved v2_q12.txt")
