# -*- coding: utf-8 -*-
"""f11 全览帧：地图结构坐标系是否固定（跨帧）。
若全览视图坐标系固定 ⇒ 地图像素 = 绝对坐标 ⇒ 153 waypoints 可直接当目标点用。
"""
import cv2, numpy as np, os, sys, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud
from core.vision import TemplateBank

FR = os.path.join(ROOT, "logs", "_f11_frames")
P = hud.MAP_PANEL
bank = TemplateBank()

def load(f):
    return cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)

rows = []
for nm in sorted(os.listdir(FR)):
    f = os.path.join(FR, nm)
    img = load(f)
    if img is None:
        continue
    s, _ = bank.best_score(img, hud.MAP_OPEN_GATE["tpl"], roi=hud.MAP_OPEN_GATE["roi"])
    if s < 0.60:
        continue
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    roi = np.zeros(H.shape, np.uint8)
    roi[P[1]:P[3], P[0]:P[2]] = 1
    r = hud.MAP_ROOM_BAND
    warm = (((H >= r["hue"][0]) & (H <= r["hue"][1]) & (S >= r["sat_min"]) & (S <= r["sat_max"])
             & (V >= r["val_min"]) & (V <= r["val_max"])) & (roi > 0))
    warm = cv2.morphologyEx(warm.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)) > 0
    # 结构：面板内亮度 > 阈值（地图路/墙比背景亮）
    g = img[P[1]:P[3], P[0]:P[2]].astype(np.float32).mean(2)
    struct = g > 62
    ys, xs = np.nonzero(struct)
    bb = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())] if struct.any() else None
    rows.append(dict(f=nm, gate=float(s), warm=int(warm.sum()), struct=struct,
                     struct_px=int(struct.sum()), bb=bb))

print("开图帧 =", len(rows))
warm_vals = sorted(r["warm"] for r in rows)
print("warm px 分布:", warm_vals[:8], "...", warm_vals[-8:])
ov = [r for r in rows if r["warm"] < 30000]
print("全览候选（warm<30000）=", len(ov))
for r in ov:
    print("   %s gate=%.3f warm=%d struct=%d bb=%s" % (r["f"], r["gate"], r["warm"], r["struct_px"], r["bb"]))

if len(ov) >= 2:
    print("\n---- 全览帧结构 mask 两两 Dice（固定坐标，不配准）----")
    for i in range(len(ov)):
        for j in range(i + 1, len(ov)):
            A, B = ov[i]["struct"], ov[j]["struct"]
            inter = (A & B).sum()
            print("   %s vs %s : Dice=%.3f (A=%d B=%d)"
                  % (ov[i]["f"][-8:], ov[j]["f"][-8:], 2.0 * inter / max(1, A.sum() + B.sum()),
                     A.sum(), B.sum()))

# 与主人指引图比
GUIDE = os.path.join(ROOT, "logs", "route_guide", "route_waypoints.png")
gi = load(r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引原图&随机箱子样本1.png")
g = gi[P[1]:P[3], P[0]:P[2]].astype(np.float32).mean(2)
gs = g > 62
print("\n主人指引图(样本1) struct px =", int(gs.sum()))
for r in ov[:8]:
    A, B = r["struct"], gs
    inter = (A & B).sum()
    print("   样本1 vs %s : Dice=%.3f" % (r["f"][-8:], 2.0 * inter / max(1, A.sum() + B.sum())))
