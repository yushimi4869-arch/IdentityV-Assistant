# -*- coding: utf-8 -*-
"""临时探测：**全览视图的楼层平面图，跨局是不是同一张**？

为什么这是决定性的：
  若「全览图内容跨局固定」⇒ 主人指引图上的红线可以直接变成**永久像素航点表**，
  `core/route.py` 只需「开图 → 读玩家标记 → 查航点 → 转向 → 走」。
  若「每局布局不同」⇒ 像素航点表作废，只能回到「航位推算 + 实时路标」。

候选全览帧（由 _gold_census 筛出，gold 标记 84–99px，与放大视图 494–509px 有明显空档）：
  A guide_original.png          (84px @1067,767)  warm 17.1M
  B map_f9/map_overview.png     (99px @1288,640)  warm 15.9M   ← 与 s66 同帧
  C _misc_0928b/s11_174101      (94px @1151,794)  warm 19.0M
  D evac1/s02_011907            (94px @1277,472)  warm 11.3M
  E evac1/s03_011911            (94px @1277,472)  warm 11.2M   ← 与 D 连续帧

⚠️ 只测量 + 出图，结论以人眼核对为准。
"""
import os
import sys
import json
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
PANEL = (470, 60, 1520, 1000)          # (x1,y1,x2,y2)
os.makedirs(OUT, exist_ok=True)

FRAMES = [
    ("A_guide", os.path.join(OUT, "guide_original.png")),
    ("B_overview", os.path.join(ROOT, "pngshots/map_f9/map_overview.png")),
    ("C_s11_1741", os.path.join(ROOT, "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png")),
    ("D_evac1_s02", os.path.join(ROOT, "pngshots/evac1/s02_011907.png")),
    ("E_evac1_s03", os.path.join(ROOT, "pngshots/evac1/s03_011911.png")),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


def content_mask(sub):
    """地图内容 mask —— **不用 V>=62 那种会吃掉 3D 世界透出的写法**。

    只用两条**色相**带（暖棕房间 / 冷灰走廊），都不带亮度阈值以外的假设：
      warm: H 6-20,  S 30-90,  V 80-175
      cool: H 92-128, S 0-110, V 70-200
    """
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    warm = cv2.inRange(hsv, (6, 30, 80), (20, 90, 175))
    cool = cv2.inRange(hsv, (92, 0, 70), (128, 110, 200))
    return ((warm > 0) | (cool > 0)), warm, cool


def panel_of(path):
    img = imread_u(path)
    if img is None or img.shape[:2] != (1080, 1920):
        return None, None
    return img, img[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]].copy()


def ncc(a, b, mask=None):
    a = a.astype(np.float32)
    b = b.astype(np.float32)
    if mask is not None:
        m = mask.astype(bool)
        if m.sum() < 500:
            return float("nan")
        a = a[m]
        b = b[m]
    a = a - a.mean()
    b = b - b.mean()
    d = (np.sqrt((a * a).sum()) * np.sqrt((b * b).sum()))
    return float((a * b).sum() / d) if d > 0 else float("nan")


def dice(m1, m2):
    i = int((m1 & m2).sum())
    u = int((m1 | m2).sum())
    return i / u if u else float("nan")


print("=" * 78)
panels = {}
masks = {}
for tag, p in FRAMES:
    img, sub = panel_of(p)
    if sub is None:
        print(f"[{tag}] 缺/尺寸不符: {os.path.relpath(p, ROOT)}")
        continue
    m, warm, cool = content_mask(sub)
    panels[tag] = (img, sub)
    masks[tag] = m
    print(f"[{tag:12s}] warm={int((warm>0).sum()):7d}  cool={int((cool>0).sum()):7d}  "
          f"union={int(m.sum()):7d} ({m.mean()*100:.1f}% of panel)  "
          f"content V p50/p90 = {np.percentile(cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)[:,:,2], 50):.0f}"
          f"/{np.percentile(cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)[:,:,2], 90):.0f}")

tags = [t for t, _ in FRAMES if t in panels]
print("\n" + "=" * 78)
print("灰度 NCC（面板全图）")
print("        " + "".join(f"{t[:10]:>12s}" for t in tags))
for t1 in tags:
    row = f"{t1[:8]:8s}"
    for t2 in tags:
        g1 = cv2.cvtColor(panels[t1][1], cv2.COLOR_BGR2GRAY)
        g2 = cv2.cvtColor(panels[t2][1], cv2.COLOR_BGR2GRAY)
        row += f"{ncc(g1, g2):12.4f}"
    print(row)

print("\n内容 mask Dice（两张都算 mask 的并集区域里比）")
print("        " + "".join(f"{t[:10]:>12s}" for t in tags))
for t1 in tags:
    row = f"{t1[:8]:8s}"
    for t2 in tags:
        row += f"{dice(masks[t1], masks[t2]):12.4f}"
    print(row)

print("\n灰度 NCC（只在两者内容 mask 交集内比 —— 压掉背景与雾差）")
print("        " + "".join(f"{t[:10]:>12s}" for t in tags))
for t1 in tags:
    row = f"{t1[:8]:8s}"
    for t2 in tags:
        m = masks[t1] & masks[t2]
        g1 = cv2.cvtColor(panels[t1][1], cv2.COLOR_BGR2GRAY)
        g2 = cv2.cvtColor(panels[t2][1], cv2.COLOR_BGR2GRAY)
        row += f"{ncc(g1, g2, m):12.4f}"
    print(row)

# ---------- 出图：每张的 mask 可视化 + 内容 bbox ----------
H, W = PANEL[3] - PANEL[1], PANEL[2] - PANEL[0]
tiles = []
meta = {}
for t in tags:
    img, sub = panels[t]
    m = masks[t]
    vis = sub.copy()
    vis[~m] = (vis[~m] * 0.25).astype(np.uint8)
    ys, xs = np.where(m)
    bbox = None
    if len(xs):
        bbox = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))
        cv2.rectangle(vis, (bbox[0], bbox[1]), (bbox[2], bbox[3]), (0, 0, 255), 3)
    meta[t] = dict(bbox=bbox, area=int(m.sum()))
    t2 = cv2.resize(vis, (W // 2, H // 2), interpolation=cv2.INTER_AREA)
    cv2.putText(t2, t, (6, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    tiles.append(t2)

cols = 3
rows_n = (len(tiles) + cols - 1) // cols
sheet = np.zeros((rows_n * (H // 2), cols * (W // 2), 3), np.uint8)
for i, t in enumerate(tiles):
    r, c = divmod(i, cols)
    sheet[r * (H // 2):(r + 1) * (H // 2), c * (W // 2):(c + 1) * (W // 2)] = t
p = os.path.join(OUT, "overview_content_sheet.png")
imwrite_u(p, sheet)
print(f"\n→ 内容 mask 核对图 {p}")
print("\n内容 bbox（面板内坐标）:")
for t in tags:
    print(f"    {t:12s} bbox={meta[t]['bbox']}  area={meta[t]['area']}")
with open(os.path.join(OUT, "overview_content.json"), "w", encoding="utf-8") as fh:
    json.dump(meta, fh, ensure_ascii=False, indent=1)
