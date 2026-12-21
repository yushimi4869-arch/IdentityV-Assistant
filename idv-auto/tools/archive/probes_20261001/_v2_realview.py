# -*- coding: utf-8 -*-
"""真机全览帧 vs 离线路线指引：是不是同一个坐标系？

背景：`v2_phase.json` 已在 7 张「用户给的」全览图上测出 |dx|,|dy| <= 0.11px
（S4 例外），结论是「全览地图像素可作绝对坐标」。但那些图**同源**（都是用户
在同一批会话里截的）。现在用户新放了 2 张**真机**全览帧（MuMu-20261001-*），
这是**独立来源** ⇒ 正好做交叉验证：

  Q1 这两帧按两段色带判别器是哪一视图？（预期：全览）
  Q2 与路线指引/V2/样本 1/3/5 相位相关 → 平移量还接近 0 吗？
  Q3 平移对齐后 Dice 多少？（高 ⇒ 同一坐标系；低 ⇒ 另有偏移/楼层不同）

⚠️ 只读，不改任何生产常量。输出图 + JSON 供人眼核对。
"""
import cv2
import numpy as np
import os
import sys
import json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL
PW, PH = P[2] - P[0], P[3] - P[1]

# 两段色带（已验证 16/16 用户样本 + 91 真机帧，零跨带误判）
FULL = dict(a=(60, 340), short=(6, 18), long=(6, 22), ar=(0.45, 2.2))
LOC = dict(a=(400, 1400), short=(20, 48), long=(20, 60), ar=(0.45, 2.2))

FILES = [
    ("N1", "MuMu-20261001-191358-359.png"),
    ("N2", "MuMu-20261001-191811-731.png"),
    ("G0", "路线指引.png"),
    ("V2", "路线指引V2.png"),
    ("S1", "路线指引原图&随机箱子样本1.png"),
    ("S2", "随机箱子样本2（新手局只会刷两个大箱子）.png"),
    ("S3", "随机箱子样本3.png"),
    ("S5", "随机箱子样本5.png"),
    ("X4", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"),
]
REAL = ["N1", "N2"]          # 真机来源
REF = ["G0", "V2", "S1", "S2", "S3", "S5"]


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def panel_edge(img):
    p = img[P[1]:P[3], P[0]:P[2]]
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY).astype(np.uint8)
    g = cv2.medianBlur(g, 3)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return np.sqrt(gx * gx + gy * gy)


def gate(img):
    bank = hud.vision.TemplateBank(os.path.join(ROOT, "templates"))
    s, _ = bank.best_score(img, hud.MAP_OPEN_GATE["tpl"], roi=hud.MAP_OPEN_GATE["roi"])
    return float(s)


def band_cands(img):
    """按两段色带找金盘候选，返回 [(band, dict)]。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) &
         (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if not (x >= P[0] and y >= P[1] and x + w <= P[2] and y + h <= P[3]):
            continue                     # 必须在面板内（排除雷达盘 / 顶部金币）
        short, long_ = min(w, h), max(w, h)
        ar = w / float(h)
        white = int(((S[y:y + h, x:x + w] < 70) & (V[y:y + h, x:x + w] > 170)).sum())
        rec = dict(area=int(a), bbox=[int(x), int(y), int(w), int(h)], ar=round(ar, 2),
                   cx=float(ce[i][0]), cy=float(ce[i][1]), white=white)
        for name, bd in (("全览", FULL), ("我的位置", LOC)):
            if (bd["a"][0] <= a <= bd["a"][1] and bd["short"][0] <= short <= bd["short"][1]
                    and bd["long"][0] <= long_ <= bd["long"][1] and bd["ar"][0] <= ar <= bd["ar"][1]):
                out.append((name, rec))
    return out


def norm01(a):
    a = a - a.mean()
    s = a.std()
    return a / (s if s > 1e-6 else 1.0)


img = {}
E = {}
for tag, nm in FILES:
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        print("MISSING", nm)
        continue
    img[tag] = load(p)
    E[tag] = panel_edge(img[tag])

print("=" * 78)
print("① 闸 + 两段色带视图判别")
views = {}
for tag in img:
    g = gate(img[tag])
    cands = band_cands(img[tag])
    have = sorted(set(n for n, _ in cands))
    v = have[0] if len(have) == 1 else ("未知" if not have else "冲突:" + ",".join(have))
    views[tag] = v
    best = None
    for n, r in cands:
        if best is None or (r["white"], r["area"]) > (best[1]["white"], best[1]["area"]):
            best = (n, r)
    print("  %-3s gate=%.3f  band=%-6s  n_cand=%d  best=%s" %
          (tag, g, v, len(cands), (best[1]["cx"], best[1]["cy"], best[1]["area"], best[1]["white"]) if best else None))

print("=" * 78)
print("② 真机全览 vs 离线全览：相位相关 + 对齐后 Dice")
res = {}
for A in REAL:
    if A not in E:
        continue
    for B in REF:
        if B not in E:
            continue
        a = norm01(E[A]).astype(np.float32)
        b = norm01(E[B]).astype(np.float32)
        try:
            (dx, dy), resp = cv2.phaseCorrelate(a, b)
        except Exception as e:
            print("  %s vs %s phaseCorrelate 失败 %s" % (A, B, e))
            continue
        M = np.float32([[1, 0, -dx], [0, 1, -dy]])
        Bs = cv2.warpAffine(E[B], M, (PW, PH))
        ta, tb = np.percentile(E[A], 90), np.percentile(E[B], 90)
        A2, B2 = E[A] > ta, Bs > tb
        d = 2.0 * (A2 & B2).sum() / max(1, A2.sum() + B2.sum())
        res["%s|%s" % (A, B)] = dict(dx=round(float(dx), 2), dy=round(float(dy), 2),
                                     resp=round(float(resp), 3), dice=round(float(d), 3))
        print("  %s vs %-3s : dx=%7.2f dy=%7.2f resp=%.3f  对齐后Dice=%.3f" % (A, B, dx, dy, resp, d))

# 真机两帧互比
if "N1" in E and "N2" in E:
    a = norm01(E["N1"]).astype(np.float32)
    b = norm01(E["N2"]).astype(np.float32)
    (dx, dy), resp = cv2.phaseCorrelate(a, b)
    M = np.float32([[1, 0, -dx], [0, 1, -dy]])
    Bs = cv2.warpAffine(E["N2"], M, (PW, PH))
    ta, tb = np.percentile(E["N1"], 90), np.percentile(E["N2"], 90)
    A2, B2 = E["N1"] > ta, Bs > tb
    d = 2.0 * (A2 & B2).sum() / max(1, A2.sum() + B2.sum())
    res["N1|N2"] = dict(dx=round(float(dx), 2), dy=round(float(dy), 2),
                        resp=round(float(resp), 3), dice=round(float(d), 3))
    print("  N1 vs N2  : dx=%7.2f dy=%7.2f resp=%.3f  对齐后Dice=%.3f" % (dx, dy, resp, d))

json.dump(dict(views=views, phase=res), open(os.path.join(OUT, "v2_realview.json"), "w",
                                             encoding="utf-8"), ensure_ascii=False, indent=1)

# ---- 出图：红=真机N1 结构，绿=路线指引V2 结构，叠加 ----
T = 0.90
n1 = (E["N1"] > np.percentile(E["N1"], 90 * 255 / 255)).astype(np.uint8) if "N1" in E else None
ov = np.zeros((PH, PW, 3), np.uint8)
if "N1" in E:
    ov[..., 2] = (np.clip(E["N1"] / max(1.0, np.percentile(E["N1"], 99)) * 255, 0, 255)).astype(np.uint8)
if "V2" in E:
    ov[..., 1] = (np.clip(E["V2"] / max(1.0, np.percentile(E["V2"], 99)) * 255, 0, 255)).astype(np.uint8)
ov = cv2.resize(ov, (PW * 3 // 4, PH * 3 // 4))
cv2.imwrite(os.path.join(OUT, "v2_realview_ov.png"), ov)
print("\nsaved v2_realview.json / v2_realview_ov.png (红=N1真机 绿=V2指引)")
