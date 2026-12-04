# -*- coding: utf-8 -*-
"""全览视图坐标系固定性 —— 用相位相关直接测平移。
方法：取面板 ROI，两两 phaseCorrelate 求 (dx,dy)，再把 B 平移后算 Dice。
      若 Dice 在平移后趋近 1.0 ⇒ 坐标系只差一个平移 ⇒ 地图像素可作绝对坐标。
输出克制：只打平移量与 Dice。
"""
import cv2, numpy as np, os, sys, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL
PW, PH = P[2] - P[0], P[3] - P[1]

FILES = [
    ("G0", "路线指引.png"),
    ("V2", "路线指引V2.png"),
    ("S1", "路线指引原图&随机箱子样本1.png"),
    ("S2", "随机箱子样本2（新手局只会刷两个大箱子）.png"),
    ("S3", "随机箱子样本3.png"),
    ("S4", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"),
    ("S5", "随机箱子样本5.png"),
]

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def panel_gray(img):
    p = img[P[1]:P[3], P[0]:P[2]]
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return g

# 用 3D 世界会污染，改为先用 HSV 的「结构清晰度」：Sobel 边缘
def panel_edge(img):
    g = panel_gray(img)
    g = cv2.medianBlur(g.astype(np.uint8), 3)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return np.sqrt(gx * gx + gy * gy)

E = {}
for tag, nm in FILES:
    img = load(os.path.join(DIR, nm))
    E[tag] = panel_edge(img)
    print("%-3s edge mean=%.2f p99=%.1f max=%.1f" % (tag, E[tag].mean(), np.percentile(E[tag], 99), E[tag].max()))

def norm01(a):
    a = a - a.mean()
    s = a.std()
    return a / (s if s > 1e-6 else 1.0)

tags = [t for t, _ in FILES]
print("\n---- 相位相关平移 (dx,dy) 与平移后边缘图 Dice ----")
res = {}
for i in range(len(tags)):
    for j in range(i + 1, len(tags)):
        A, B = tags[i], tags[j]
        a = norm01(E[A]).astype(np.float32)
        b = norm01(E[B]).astype(np.float32)
        try:
            (dx, dy), resp = cv2.phaseCorrelate(a, b)
        except Exception as e:
            print("  %s vs %s : phaseCorrelate 失败 %s" % (A, B, e)); continue
        # 把 B 反向平移 dx,dy 后与 A 比
        M = np.float32([[1, 0, -dx], [0, 1, -dy]])
        Bs = cv2.warpAffine(E[B], M, (PW, PH))
        ta = np.percentile(E[A], 90)
        tb = np.percentile(E[B], 90)
        A2, B2 = E[A] > ta, Bs > tb
        inter = (A2 & B2).sum()
        d = 2.0 * inter / max(1, A2.sum() + B2.sum())
        res["%s|%s" % (A, B)] = dict(dx=round(float(dx), 2), dy=round(float(dy), 2),
                                     resp=round(float(resp), 3), dice=round(float(d), 3))
        print("  %s vs %s : dx=%7.2f dy=%7.2f resp=%.3f  对齐后Dice=%.3f" % (A, B, dx, dy, resp, d))

json.dump(res, open(os.path.join(OUT, "v2_phase.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# 出图：G0 / V2 / S4 的边缘图并排 + 各自归一化
tiles = []
for t in ["G0", "V2", "S1", "S2", "S3", "S4", "S5"]:
    e = E[t]
    v = np.clip(e / max(1.0, np.percentile(e, 99.5)) * 255, 0, 255).astype(np.uint8)
    v = cv2.applyColorMap(v, cv2.COLORMAP_INFERNO)
    v = cv2.resize(v, (350, int(PH * 350 / PW)))
    cv2.putText(v, t, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    tiles.append(v)
sheet = np.hstack(tiles)
cv2.imwrite(os.path.join(OUT, "v2_edge_sheet.png"), sheet)
print("\nsaved v2_phase.json / v2_edge_sheet.png")
