# -*- coding: utf-8 -*-
"""临时探测：**楼层骨架跨局固定性** —— 决定指引图红线能否当「永久像素航点表」。

命题（能改变整个方案）：
  P1 地图面板内容跨帧、跨玩家位置**固定同一坐标**？
     → 若成立，用户指引图的红线可直接当永久航点表。
  P2 玩家标记独立浮动在固定底图上？

判据设计（避开以往三个坑）：
  ✗ 不用 V>=62 亮度 mask（会吃掉 3D 世界透出）
  ✗ 不用裸 NCC 单点（大片均匀背景会把它顶到 1.000）
  ✓ 用**固定坐标差分图** + 骨架 mask + 多尺度暴力搜索（带人眼核对）

输出：
  raw_sheet.png        三张原始面板并排（缩 0.55）
  diff_A_all.png       A 与各张的逐像素绝对差热力图
  skel_sheet.png       骨架 mask 并排 + 差分
  btns.png             右下角按钮区（人眼判视图）

⚠️ 结论以人眼核对为准，数字只作辅助。
"""
import os
import sys
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
PANEL = (470, 60, 1520, 1000)          # (x1,y1,x2,y2)
BTN = (1560, 900, 1919, 1050)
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


def put(im, txt, y=26, scale=0.7):
    cv2.putText(im, txt, (8, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 4)
    cv2.putText(im, txt, (8, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 255, 255), 2)


def skeleton_mask(sub):
    """楼层骨架 mask：**排掉暖棕房间**，只留冷灰走廊 / 墙面轮廓。

    只用色相分离（不靠亮度阈值）：
      warm (排掉): H 6-20,  S 30-90, V 80-175
      cool (保留): H 88-132, S 0-120, V 60-215
    """
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    cool = cv2.inRange(hsv, (88, 0, 60), (132, 120, 215))
    return cool > 0


imgs, subs, btns = {}, {}, {}
for tag, p in FRAMES:
    im = imread_u(p)
    if im is None or im.shape[:2] != (1080, 1920):
        print("跳过", tag, os.path.relpath(p, ROOT))
        continue
    imgs[tag] = im
    subs[tag] = im[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]].copy()
    btns[tag] = im[BTN[1]:BTN[3], BTN[0]:BTN[2]].copy()

tags = list(subs)
H, W = PANEL[3] - PANEL[1], PANEL[2] - PANEL[0]
print(f"面板 {W}x{H}，帧数 {len(tags)}")

skel = {t: skeleton_mask(subs[t]) for t in tags}
for t in tags:
    ys, xs = np.where(skel[t])
    bb = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())) if len(xs) else None
    print(f"  {t:14s} 骨架 {int(skel[t].sum()):7d} px  bbox={bb}")

# ---------- 骨架 Dice（同坐标） ----------
print("\n骨架 Dice（同坐标，不减背景）")
print("        " + "".join(f"{t[:11]:>13s}" for t in tags))
for t1 in tags:
    row = f"{t1[:8]:8s}"
    for t2 in tags:
        i = int((skel[t1] & skel[t2]).sum())
        u = int((skel[t1] | skel[t2]).sum())
        row += f"{(i/u if u else float('nan')):13.4f}"
    print(row)

# ---------- 多尺度暴力搜索：C/D/E 是不是 A 的缩放/平移子视图 ----------
def best_shift_iou(a, b, scales, max_shift=60):
    """b 相对 a：允许缩放 s 与平移 (dx,dy)，返回最大 IoU。"""
    best = (0.0, None)
    for s in scales:
        if s == 1.0:
            bs = b
        else:
            ns = (max(1, int(b.shape[1] * s)), max(1, int(b.shape[0] * s)))
            bs = cv2.resize(b.astype(np.uint8), ns, interpolation=cv2.INTER_NEAREST) > 0
        # 把 b 放到与 a 同尺寸的画布上，只扫小范围位移
        for dy in range(-max_shift, max_shift + 1, 4):
            for dx in range(-max_shift, max_shift + 1, 4):
                canvas = np.zeros_like(a, bool)
                y0, x0 = max(0, dy), max(0, dx)
                ys, xs = max(0, -dy), max(0, -dx)
                hh = min(bs.shape[0] - ys, a.shape[0] - y0)
                ww = min(bs.shape[1] - xs, a.shape[1] - x0)
                if hh <= 0 or ww <= 0:
                    continue
                canvas[y0:y0 + hh, x0:x0 + ww] = bs[ys:ys + hh, xs:xs + ww]
                i = int((a & canvas).sum())
                u = int((a | canvas).sum())
                if u and i / u > best[0]:
                    best = (i / u, (s, dx, dy))
    return best


print("\n多尺度 + 平移 暴力搜索（基准 A_guide）。若最优仍是 s=1.00/dx=dy=0 ⇒ 同视图同坐标")
for t in tags:
    if t == "A_guide":
        continue
    iou, par = best_shift_iou(skel["A_guide"], skel[t], [0.4, 0.5, 0.7, 1.0, 1.4, 2.0])
    print(f"  A vs {t:14s}  IoU={iou:.4f}  (scale,dx,dy)={par}")

# ---------- 出图 1：原始面板 ----------
sc = 0.55
w2, h2 = int(W * sc), int(H * sc)
cols = 3
rows_n = (len(tags) + cols - 1) // cols
sheet = np.full((rows_n * (h2 + 30), cols * w2, 3), 30, np.uint8)
for i, t in enumerate(tags):
    r, c = divmod(i, cols)
    y0 = r * (h2 + 30)
    sheet[y0 + 30:y0 + 30 + h2, c * w2:(c + 1) * w2] = cv2.resize(
        subs[t], (w2, h2), interpolation=cv2.INTER_AREA)
    put(sheet[y0:y0 + 30, c * w2:(c + 1) * w2], t, y=22, scale=0.7)
imwrite_u(os.path.join(OUT, "raw_sheet.png"), sheet)
print("\n→ raw_sheet.png")

# ---------- 出图 2：骨架 mask 并排 ----------
tiles = []
for t in tags:
    v = np.zeros((H, W, 3), np.uint8)
    v[skel[t]] = (255, 255, 255)
    v2 = cv2.resize(v, (w2, h2), interpolation=cv2.INTER_AREA)
    tile = np.full((h2 + 30, w2, 3), 30, np.uint8)
    tile[30:30 + h2] = v2
    put(tile[0:30], f"{t}  {int(skel[t].sum())}px", y=22, scale=0.65)
    tiles.append(tile)
sh = np.full((rows_n * (h2 + 30), cols * w2, 3), 30, np.uint8)
for i, tl in enumerate(tiles):
    r, c = divmod(i, cols)
    sh[r * (h2 + 30):(r + 1) * (h2 + 30), c * w2:(c + 1) * w2] = tl
imwrite_u(os.path.join(OUT, "skel_sheet.png"), sh)
print("→ skel_sheet.png")

# ---------- 出图 3：逐像素差热力 ----------
base = subs["A_guide"].astype(np.int16)
diffs = []
for t in tags:
    if t == "A_guide":
        continue
    d = np.abs(subs[t].astype(np.int16) - base).max(axis=2).astype(np.uint8)
    hm = cv2.applyColorMap(np.clip(d * 2, 0, 255).astype(np.uint8), cv2.COLORMAP_JET)
    tile = np.full((h2 + 30, w2, 3), 30, np.uint8)
    tile[30:30 + h2] = cv2.resize(hm, (w2, h2), interpolation=cv2.INTER_AREA)
    put(tile[0:30], f"A vs {t}  >15:{100*(d>15).mean():.1f}%  mean {d.mean():.1f}", y=22, scale=0.55)
    diffs.append(tile)
r2 = (len(diffs) + 1) // 2
sh2 = np.full((r2 * (h2 + 30), 2 * w2, 3), 30, np.uint8)
for i, tl in enumerate(diffs):
    r, c = divmod(i, 2)
    sh2[r * (h2 + 30):(r + 1) * (h2 + 30), c * w2:(c + 1) * w2] = tl
imwrite_u(os.path.join(OUT, "diff_A_all.png"), sh2)
print("→ diff_A_all.png")

print("\n同坐标差分（A 为基准）")
for t in tags:
    if t == "A_guide":
        continue
    d = np.abs(subs[t].astype(np.int16) - base).max(axis=2)
    print(f"  A vs {t:14s} mean={d.mean():6.2f}  >15:{100*(d>15).mean():5.1f}%  >60:{100*(d>60).mean():5.1f}%")
