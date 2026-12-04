# -*- coding: utf-8 -*-
"""双档玩家标记检测：把「全览 / 我的位置」的判别器做成互斥的两档。
假设（待本脚本验证）：
  全览档   面积 60~330，bbox 短边 6~22，长边 <=32，ar 0.5~2.0
  我的位置档 面积 350~1400，bbox 短边 18~48，长边 <=60，ar 0.5~2.0
两档若同时只命中一档 ⇒ 判别器成立。
样本：用户 16 张 + f11/f12 开图帧 + 历史全览帧。
"""
import cv2, numpy as np, os, sys, json, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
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

def blobs(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    roi = np.zeros_like(m)
    roi[P[1]:P[3], P[0]:P[2]] = 1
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

def pick(bl, cfg, need_white=0):
    hits = [b for b in bl if cfg["area"][0] <= b["area"] <= cfg["area"][1]
            and cfg["short"][0] <= b["short"] <= cfg["short"][1]
            and cfg["long"][0] <= b["long"] <= cfg["long"][1]
            and b["white"] >= need_white]
    if not hits:
        return None
    hits.sort(key=lambda b: (-b["white"], -b["area"]))
    return hits[0]

def gate(img):
    s, _ = bank.best_score(img, hud.MAP_OPEN_GATE["tpl"], roi=hud.MAP_OPEN_GATE["roi"])
    return float(s)

def classify(img):
    g = gate(img)
    if g < 0.60:
        return "非地图", g, None, None
    bl = blobs(img)
    f, l = pick(bl, FULL), pick(bl, LOC)
    if f and not l:
        return "全览", g, f, None
    if l and not f:
        return "我的位置", g, None, l
    if f and l:
        return "两档同中", g, f, l
    return "两档都不中", g, None, None

rows = []
print("=" * 100)
print("A) 用户 16 张样本（含 6 张非地图）")
for f in sorted(glob.glob(os.path.join(DIR, "*.png"))):
    img = load(f)
    v, g, ff, ll = classify(img)
    who = ff or ll
    print("  %-52s %-10s gate=%.3f  %s" % (
        os.path.basename(f)[:52], v, g,
        ("@(%d,%d) a=%d w=%d 短%d长%d" % (who["cx"], who["cy"], who["area"], who["white"],
                                          who["short"], who["long"])) if who else "—"))
    rows.append((os.path.basename(f), v, g, who))

print()
print("=" * 100)
print("B) f11 / f12 开图帧")
for tag in ["f11", "f12"]:
    d = os.path.join(ROOT, "logs", "_%s_frames" % tag)
    cnt = {}
    detail = []
    for nm in sorted(os.listdir(d)):
        img = load(os.path.join(d, nm))
        if img is None:
            continue
        if gate(img) < 0.60:
            continue
        v, g, ff, ll = classify(img)
        who = ff or ll
        cnt[v] = cnt.get(v, 0) + 1
        detail.append((nm, v, g, who))
    print("  %s 开图帧 = %d  →  %s" % (tag, len(detail), cnt))
    for nm, v, g, who in detail:
        print("     %-18s %-10s gate=%.3f %s" % (
            nm, v, g, ("@(%d,%d) a=%d w=%d" % (who["cx"], who["cy"], who["area"], who["white"]))
            if who else "—"))

print()
print("=" * 100)
print("C) 历史「全览」帧（guides/probe 目录）")
for d in ["logs/_f10_frames", "logs/map_zoom", "logs/_mapref"]:
    dd = os.path.join(ROOT, d)
    if not os.path.isdir(dd):
        continue
    n_open = 0
    cnt = {}
    for nm in sorted(os.listdir(dd)):
        if not nm.lower().endswith(".png"):
            continue
        img = load(os.path.join(dd, nm))
        if img is None or gate(img) < 0.60:
            continue
        n_open += 1
        v, g, ff, ll = classify(img)
        cnt[v] = cnt.get(v, 0) + 1
    print("  %-24s 开图帧=%d  %s" % (d, n_open, cnt))
