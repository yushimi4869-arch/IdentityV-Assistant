# -*- coding: utf-8 -*-
"""临时探针 M：**只靠目视**回答「地图骨架逐局是否固定」。

教训（本轮已踩三次）：自动度量在这批图上会造假象 ——
  ① `V>=62` 抓到的是面板里透出的 3D 世界；
  ② `phaseCorrelate` 尺寸不匹配会静默失败；
  ③ NCC 被大面积相同背景顶到 1.000（无区分度）。
⇒ 本次只做两件客观事：**裁掉背景** + **并排放大**，结论靠眼睛。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
mr = hud.MapReader()

FRAMES = [
    ("A", "★主人指引图", os.path.join(OUT, "guide_original.png")),
    ("B", "0927_evac1", "pngshots/evac1/s02_011907.png"),
    ("C", "0928_1125", "pngshots/map_f9/map_overview.png"),
    ("D", "0928_1741", "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png"),
    ("E", "0929_f11_OV", "logs/_f11_frames/frame_00115.png"),
]

rows = []
for tag, name, path in FRAMES:
    if not os.path.exists(path):
        print("缺 %s" % path)
        continue
    img = cv2.imread(path)
    p = img[Y1:Y2, X1:X2].copy()
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    warm = ((h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) &
            (v >= 85) & (v <= 165)).astype(np.uint8)
    # 地图内容 = 暖棕房间 ∪ 走廊（亮蓝灰，V 明显高于背景 ~49）
    cool = ((h >= 95) & (h <= 135) & (v >= 62) & (v <= 150)).astype(np.uint8)
    content = cv2.bitwise_or(warm, cool)
    content = cv2.morphologyEx(content, cv2.MORPH_CLOSE,
                               np.ones((7, 7), np.uint8), iterations=2)
    n, lab, st, _ = cv2.connectedComponentsWithStats(content, 8)
    keep = np.zeros_like(content)
    for i in range(1, n):
        if st[i, 4] >= 3000:
            keep[lab == i] = 1
    ys, xs = np.where(keep > 0)
    info = dict(tag=tag, name=name, path=path, warm=int(warm.sum()), content=int(keep.sum()))
    if len(xs) == 0:
        print("%s %-14s 找不到内容区" % (tag, name))
        continue
    bx1, bx2, by1, by2 = xs.min(), xs.max(), ys.min(), ys.max()
    info.update(bbox=(int(bx1), int(by1), int(bx2), int(by2)),
                size=(int(bx2 - bx1 + 1), int(by2 - by1 + 1)))
    rows.append((info, p, warm, cool, keep))

print("%-3s %-14s %-8s %-10s %-18s %s" % ("", "局", "暖棕px", "内容px", "内容bbox(面板系)", "内容尺寸"))
for info, *_ in rows:
    print("%-3s %-14s %-8d %-10d %-18s %s"
          % (info["tag"], info["name"], info["warm"], info["content"],
             str(info.get("bbox")), str(info.get("size"))))

H = 620
tiles = []
for info, p, warm, cool, keep in rows:
    bx1, by1, bx2, by2 = info["bbox"]
    pad = 8
    a = max(0, bx1 - pad)
    b = max(0, by1 - pad)
    c = min(p.shape[1], bx2 + pad)
    d = min(p.shape[0], by2 + pad)
    crop = p[b:d, a:c]
    crop = crop.copy()
    # 用绿框标出"内容区"，方便对照骨架
    cv2.rectangle(crop, (bx1 - a, by1 - b), (bx2 - a, by2 - b), (0, 255, 0), 1)
    k = H / float(crop.shape[0])
    t = cv2.resize(crop, (max(1, int(crop.shape[1] * k)), H),
                   interpolation=cv2.INTER_LANCZOS4)
    cv2.putText(t, "%s %s" % (info["tag"], info["name"]), (8, 26),
                cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)
    cv2.putText(t, "warm=%d content=%d %s" % (info["warm"], info["content"],
                                              info["size"]),
                (8, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
    tiles.append(t)

if tiles:
    W = max(t.shape[1] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, 0, 0, W - t.shape[1],
                                cv2.BORDER_CONSTANT, value=(0, 0, 0)) for t in tiles]
    cv2.imwrite(os.path.join(OUT, "sheet_skeleton.png"), np.vstack(tiles))
    print("\n写入 logs/route_guide/sheet_skeleton.png（已裁掉背景，按内容 bbox 放大）")

# ---- 叠合：把各图内容区归一化到同一尺寸后求暖棕重合度 ----
print("\n---- 归一化到 600x600 后，暖棕房间的相对位置重合度 ----")
norm = {}
for info, p, warm, cool, keep in rows:
    bx1, by1, bx2, by2 = info["bbox"]
    w = cv2.resize(warm[by1:by2 + 1, bx1:bx2 + 1], (600, 600),
                   interpolation=cv2.INTER_NEAREST)
    norm[info["tag"]] = (w > 0)

tags = list(norm)
print("%-4s | %s" % ("", " ".join("%-8s" % t for t in tags)))
for a in tags:
    cells = []
    for b in tags:
        A, B = norm[a], norm[b]
        s = A.sum() + B.sum()
        cells.append("%-8.3f" % (2 * (A & B).sum() / s if s else 0.0))
    print("%-4s | %s" % (a, " ".join(cells)))
print("（这是暖棕房间的 Dice，会因箱子随机而变低 —— 但不变的是骨架，看上面的图）")
