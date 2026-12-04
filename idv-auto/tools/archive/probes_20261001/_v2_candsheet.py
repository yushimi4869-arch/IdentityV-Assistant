# -*- coding: utf-8 -*-
"""候选裁图联络表：把每个金黄候选裁出来放大看，人眼判定哪些是真玩家标记。
这是"先出图再上数字"纪律的执行。
"""
import cv2, numpy as np, os, sys, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def cands(img, min_area=8):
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
        if a < min_area:
            continue
        sub = (lab[y:y + h, x:x + w] == i)
        white = int(((S[y:y + h, x:x + w] < 70) & (V[y:y + h, x:x + w] > 170) & sub).sum())
        out.append(dict(area=a, bbox=[x, y, w, h], white=white,
                        cx=int(ce[i][0]), cy=int(ce[i][1])))
    out.sort(key=lambda d: -d["area"])
    return out

FILES = ["路线指引V2.png", "路线指引.png", "路线指引原图&随机箱子样本1.png",
         "附加：特殊区域雕像交互位置(全览模式）.png", "附加：特殊区域雕像交互位置.png"]

T = 200
for nm in FILES:
    img = load(os.path.join(DIR, nm))
    cs = cands(img, min_area=30)[:4]
    row = []
    for c in cs:
        cx, cy = c["cx"], c["cy"]
        r = 55
        x1, y1 = max(0, cx - r), max(0, cy - r)
        t = img[y1:y1 + 2 * r, x1:x1 + 2 * r].copy()
        t = cv2.resize(t, (T, T), interpolation=cv2.INTER_NEAREST)
        cv2.drawMarker(t, (int((cx - x1) * T / (2.0 * r)), int((cy - y1) * T / (2.0 * r))),
                       (0, 0, 255), cv2.MARKER_CROSS, 25, 1)
        cv2.putText(t, "a%d w%d" % (c["area"], c["white"]), (4, 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        cv2.putText(t, "(%d,%d)" % (cx, cy), (4, T - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
        row.append(t)
    while len(row) < 4:
        row.append(np.zeros((T, T, 3), np.uint8))
    strip = np.hstack(row)
    cv2.putText(strip, nm[:30], (4, 190), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
    p = os.path.join(OUT, "cand_%02d.png" % FILES.index(nm))
    cv2.imwrite(p, strip)
    print("saved", os.path.basename(p), "src=", nm[:26],
          [(c["area"], c["cx"], c["cy"], c["white"]) for c in cs])
