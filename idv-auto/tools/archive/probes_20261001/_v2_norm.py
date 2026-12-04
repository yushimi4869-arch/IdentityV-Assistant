# -*- coding: utf-8 -*-
"""全览视图跨局同构性 + 归一化实验。
Q1 各样本「房间+走廊」mask 并集 bbox 是否一致（决定能否用像素当绝对坐标）
Q2 用并集 bbox 归一化到同一尺寸后，两两 Dice 是否升高
Q3 已探索（暖棕）区域在各样本中的差异有多大（=箱子随机性的间接证据）
"""
import cv2, numpy as np, os, sys, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL

FILES = [
    ("V2", "路线指引V2.png"),
    ("S1", "路线指引原图&随机箱子样本1.png"),
    ("S2", "随机箱子样本2（新手局只会刷两个大箱子）.png"),
    ("S3", "随机箱子样本3.png"),
    ("S4", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"),
    ("S5", "随机箱子样本5.png"),
    ("G0", "路线指引.png"),
]

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def masks(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    roi = np.zeros(H.shape, np.uint8)
    roi[P[1]:P[3], P[0]:P[2]] = 1
    r = hud.MAP_ROOM_BAND
    warm = (((H >= r["hue"][0]) & (H <= r["hue"][1]) & (S >= r["sat_min"]) &
             (S <= r["sat_max"]) & (V >= r["val_min"]) & (V <= r["val_max"])) & (roi > 0))
    warm = cv2.morphologyEx(warm.astype(np.uint8), cv2.MORPH_CLOSE,
                            np.ones((9, 9), np.uint8)) > 0
    return warm

# 「地图内容」= 面板内**非背景**：背景是深蓝黑，地图（路+墙）明显更亮
def content(img):
    p = img[P[1]:P[3], P[0]:P[2]].astype(np.float32)
    g = p.mean(2)
    # Otsu
    u8 = np.clip(g, 0, 255).astype(np.uint8)
    _, m = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return m > 0

data = {}
for tag, nm in FILES:
    f = os.path.join(DIR, nm)
    img = load(f)
    w = masks(img)
    c = content(img)
    ys, xs = np.nonzero(w)
    bb_w = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
    ys2, xs2 = np.nonzero(c)
    bb_c = [int(xs2.min()), int(ys2.min()), int(xs2.max()), int(xs2.max())]
    data[tag] = dict(warm=w, content=c, bb_warm=bb_w,
                     bb_content=[int(xs2.min()), int(ys2.min()), int(xs2.max()), int(ys2.max())])
    print("%-3s %-42s warm px=%7d bboxw=%s  content px=%7d bboxc=%s"
          % (tag, nm[:42], w.sum(), bb_w, c.sum(), data[tag]["bb_content"]))

print("\n---- Q3 已探索（暖棕）两两 Dice（原始坐标，仅面板内）----")
tags = [t for t, _ in FILES]
print("     " + "".join("%8s" % t for t in tags))
for a in tags:
    row = []
    for b in tags:
        A, B = data[a]["warm"], data[b]["warm"]
        inter = (A & B).sum()
        row.append(2.0 * inter / max(1, A.sum() + B.sum()))
    print("%-4s " % a + "".join("%8.3f" % v for v in row))

print("\n---- Q1/Q2 用 warm 并集 bbox 归一化后 Dice ----")
REF_W, REF_H = 700, 700
def norm(mask, bb, size=(REF_W, REF_H)):
    x1, y1, x2, y2 = bb
    sub = mask[y1:y2 + 1, x1:x2 + 1].astype(np.uint8) * 255
    return cv2.resize(sub, size, interpolation=cv2.INTER_NEAREST) > 127
N = {t: norm(data[t]["warm"], data[t]["bb_warm"]) for t in tags}
print("     " + "".join("%8s" % t for t in tags))
for a in tags:
    row = []
    for b in tags:
        A, B = N[a], N[b]
        inter = (A & B).sum()
        row.append(2.0 * inter / max(1, A.sum() + B.sum()))
    print("%-4s " % a + "".join("%8.3f" % v for v in row))

# 出图：归一化后的暖棕 mask 联络表
tiles = []
for t in tags:
    m = (N[t].astype(np.uint8) * 255)
    v = cv2.cvtColor(m, cv2.COLOR_GRAY2BGR)
    v = cv2.resize(v, (200, 200), interpolation=cv2.INTER_NEAREST)
    cv2.putText(v, t, (4, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    cv2.rectangle(v, (0, 0), (199, 199), (80, 80, 80), 1)
    tiles.append(v)
sheet = np.hstack(tiles)
cv2.imwrite(os.path.join(OUT, "v2_norm_sheet.png"), sheet)
print("\nsaved v2_norm_sheet.png")

json.dump({t: dict(bb_warm=data[t]["bb_warm"], bb_content=data[t]["bb_content"],
                   warm_px=int(data[t]["warm"].sum())) for t in tags},
          open(os.path.join(OUT, "v2_norm.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
