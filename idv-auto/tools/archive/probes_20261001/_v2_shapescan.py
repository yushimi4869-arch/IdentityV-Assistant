# -*- coding: utf-8 -*-
"""按收紧后的两档重跑，并把「我的位置」档里 short<=20 的边缘样本列出来查重叠。
同时做白竖条（white）作为首选判据的效果评估。
"""
import cv2, numpy as np, os, sys, json, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud
from core.vision import TemplateBank

P = hud.MAP_PANEL
bank = TemplateBank()
FULL = dict(area=(60, 340), short=(6, 18), long=(6, 22))
LOC = dict(area=(400, 1400), short=(20, 48), long=(20, 60))

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def gated(img):
    s, _ = bank.best_score(img, hud.MAP_OPEN_GATE["tpl"], roi=hud.MAP_OPEN_GATE["roi"])
    return float(s) >= 0.60

def blobs(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        ar = w / float(h)
        if not (0.45 <= ar <= 2.2):
            continue
        sub = (lab[y:y + h, x:x + w] == i)
        white = int(((S[y:y + h, x:x + w] < 70) & (V[y:y + h, x:x + w] > 170) & sub).sum())
        out.append(dict(area=int(a), bbox=[x, y, w, h], ar=round(ar, 2),
                        short=min(w, h), long=max(w, h), white=white,
                        cx=float(ce[i][0]), cy=float(ce[i][1])))
    return out

def match(bl, cfg):
    return [b for b in bl if cfg["area"][0] <= b["area"] <= cfg["area"][1]
            and cfg["short"][0] <= b["short"] <= cfg["short"][1]
            and cfg["long"][0] <= b["long"] <= cfg["long"][1]]

# 先扫所有开图帧，统计每个候选的形状分布，看两档是否真有重叠
print("=== 用户样本（8 张真地图）的候选全集 ===")
for f in sorted(glob.glob(os.path.join(DIR, "*.png"))):
    img = load(f)
    if not gated(img):
        continue
    bl = blobs(img)
    nm = os.path.basename(f)[:44]
    print("  %-46s 候选=%d" % (nm, len(bl)))
    for b in sorted(bl, key=lambda d: -d["area"])[:6]:
        F = match([b], FULL); L = match([b], LOC)
        tag = "全览档" if F else ("我的位置档" if L else "两档都不中")
        print("      a=%4d short=%2d long=%2d ar=%.2f white=%3d @(%4d,%4d)  → %s"
              % (b["area"], b["short"], b["long"], b["ar"], b["white"], b["cx"], b["cy"], tag))

print()
print("=== 真机帧：统计 ar 被剔除但明显是标记的（查形状过滤是否过严）===")
for tag in ["f11", "f12", "f10"]:
    d = os.path.join(ROOT, "logs", "_%s_frames" % tag)
    if not os.path.isdir(d):
        continue
    noar = 0
    tot = 0
    for nm in sorted(os.listdir(d)):
        if not nm.endswith(".png"):
            continue
        img = load(os.path.join(d, nm))
        if img is None or not gated(img):
            continue
        tot += 1
        # 不做 ar 过滤
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        b = hud.MAP_PLAYER_BAND
        m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
        roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
        m &= roi
        n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
        if n < 2:
            noar += 1; continue
        k = 1 + int(np.argmax(st[1:, 4]))
        x, y, w, h, a = (int(v) for v in st[k])
        ar = w / float(h)
        if not (0.45 <= ar <= 2.2):
            noar += 1
            print("    %s/%s 最大块 a=%d %dx%d ar=%.2f @(%d,%d) 被 ar 剔除"
                  % (tag, nm, a, w, h, ar, ce[k][0], ce[k][1]))
    print("  %s: 开图帧=%d  最大块被 ar 剔除=%d" % (tag, tot, noar))
