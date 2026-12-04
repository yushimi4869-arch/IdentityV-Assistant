# -*- coding: utf-8 -*-
"""探「新手难度这个黄色区域不刷宝箱」——地图上是否存在与暖棕不同的「黄色区域」。
做法：在面板内按 MAP_ROOM_BAND 取连通域，逐块打印原始 BGR/HSV 均值，
看是否有一块明显偏黄、且与「不刷箱子」的注记位置吻合。
"""
import cv2, numpy as np, os, sys, json, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL
print("MAP_PANEL =", P)

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

FILES = ["路线指引原图&随机箱子样本1.png", "路线指引V2.png",
         "随机箱子样本2（新手局只会刷两个大箱子）.png", "随机箱子样本3.png",
         "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png", "随机箱子样本5.png"]

for nm in FILES:
    f = os.path.join(DIR, nm)
    if not os.path.exists(f):
        print("missing", nm); continue
    img = load(f)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    b = hud.MAP_ROOM_BAND
    m = ((hsv[..., 0] >= b["hue"][0]) & (hsv[..., 0] <= b["hue"][1]) &
         (hsv[..., 1] >= b["sat_min"]) & (hsv[..., 1] <= b["sat_max"]) &
         (hsv[..., 2] >= b["val_min"]) & (hsv[..., 2] <= b["val_max"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    blobs = sorted([i for i in range(1, n) if st[i][4] >= 800], key=lambda i: -st[i][4])
    print("=" * 84)
    print(nm[:60], "  room blobs(>=800px) =", len(blobs))
    for i in blobs:
        x, y, w, h, a = st[i]
        comp = lab[y:y + h, x:x + w] == i
        px = img[y:y + h, x:x + w][comp]
        bgr = px.mean(0)
        hh = hsv[y:y + h, x:x + w][comp]
        print("   a=%6d bbox=(%4d,%4d,%4d,%4d) fill=%.2f  BGR=(%3.0f,%3.0f,%3.0f)  HSVmed=(%3.0f,%3.0f,%3.0f)  c=(%4d,%4d)"
              % (a, x, y, w, h, a / (w * h), bgr[0], bgr[1], bgr[2],
                 np.median(hh[:, 0]), np.median(hh[:, 1]), np.median(hh[:, 2]), ce[i][0], ce[i][1]))
