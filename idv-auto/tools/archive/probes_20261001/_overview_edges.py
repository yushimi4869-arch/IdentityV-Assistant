# -*- coding: utf-8 -*-
"""临时探测：**楼层骨架**跨局稳定性 —— 用边缘（不靠亮度/色相，避开雾晕污染）。

前一轮教训：`cool` 色相带（H 88-132）在面板内抓到的是**雾晕**（平滑冷灰渐变），
骨架 Dice 全被雾晕主导 → 0.47~0.88 全是噪声，不可信。

改用**边缘**：
  · 地图墙线是**锐边**（楼梯、房间轮廓、走廊边界）
  · 雾晕是**平滑渐变**（Sobel 幅值低）
  ⇒ Sobel 幅值 > 阈值的像素 ≈ 结构线
  再做 3~5px 膨胀（容忍亚像素/抗锯齿差），然后比 Dice。

这是「先出图人眼核对，再上数字」的老规矩。输出：
  edge_sheet.png   5 张边缘图并排
  edge_diff.png    A 与各张边缘的交叠可视化（红=A独有 绿=对方独有 白=共有）
"""
import os
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
PANEL = (470, 60, 1520, 1000)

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


def edges(sub, lo=40, hi=110):
    """结构性边缘：先中值去噪（杀掉 3D 世界的高频纹理），再 Sobel。"""
    g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    g = cv2.medianBlur(g, 5)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    mag = np.clip(mag * 0.25, 0, 255).astype(np.uint8)
    e = cv2.Canny(mag, lo, hi) > 0
    return e, mag


subs, edges_ = {}, {}
for tag, p in FRAMES:
    im = imread_u(p)
    if im is None or im.shape[:2] != (1080, 1920):
        print("跳过", tag)
        continue
    subs[tag] = im[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]].copy()
    edges_[tag] = edges(subs[tag])[0]

tags = list(subs)
H, W = PANEL[3] - PANEL[1], PANEL[2] - PANEL[0]
sc = 0.55
w2, h2 = int(W * sc), int(H * sc)
cols = 3
rows_n = (len(tags) + cols - 1) // cols


def put(im, txt, y=26, s=0.7):
    cv2.putText(im, txt, (8, y), cv2.FONT_HERSHEY_SIMPLEX, s, (0, 0, 0), 4)
    cv2.putText(im, txt, (8, y), cv2.FONT_HERSHEY_SIMPLEX, s, (0, 255, 255), 2)


# ---------- 边缘并排 ----------
tiles = []
for t in tags:
    v = np.zeros((H, W, 3), np.uint8)
    v[edges_[t]] = (255, 255, 255)
    tile = np.full((h2 + 30, w2, 3), 30, np.uint8)
    tile[30:30 + h2] = cv2.resize(v, (w2, h2), interpolation=cv2.INTER_AREA)
    put(tile[0:30], f"{t}  {int(edges_[t].sum())}px", y=22, s=0.65)
    tiles.append(tile)
sh = np.full((rows_n * (h2 + 30), cols * w2, 3), 30, np.uint8)
for i, tl in enumerate(tiles):
    r, c = divmod(i, cols)
    sh[r * (h2 + 30):(r + 1) * (h2 + 30), c * w2:(c + 1) * w2] = tl
imwrite_u(os.path.join(OUT, "edge_sheet.png"), sh)
print("→ edge_sheet.png")

# ---------- 边缘 Dice（含膨胀容差） ----------
K = np.ones((5, 5), np.uint8)
print("\n边缘 Dice（未膨胀 / 膨胀5px 容差）")
print("        " + "".join(f"{t[:11]:>15s}" for t in tags))
for t1 in tags:
    row = f"{t1[:8]:8s}"
    for t2 in tags:
        a, b = edges_[t1], edges_[t2]
        i = (a & b).sum(); u = (a | b).sum()
        d1 = i / u if u else float("nan")
        ad = cv2.dilate(a.astype(np.uint8), K) > 0
        bd = cv2.dilate(b.astype(np.uint8), K) > 0
        # 双向覆盖率：a 有多少落在 b 附近，b 有多少落在 a 附近
        cov_ab = (a & bd).sum() / max(1, a.sum())
        cov_ba = (b & ad).sum() / max(1, b.sum())
        row += f"  {d1:.3f}/{min(cov_ab,cov_ba):.3f}"
    print(row)

# ---------- 交叠可视化 ----------
tiles2 = []
for t in tags:
    if t == "A_guide":
        continue
    a, b = edges_["A_guide"], edges_[t]
    ad = cv2.dilate(a.astype(np.uint8), K) > 0
    bd = cv2.dilate(b.astype(np.uint8), K) > 0
    v = np.zeros((H, W, 3), np.uint8)
    only_a = a & ~bd
    only_b = b & ~ad
    both = a & bd
    v[only_a] = (0, 0, 255)      # 红：A 独有
    v[only_b] = (0, 255, 0)      # 绿：对方独有
    v[both] = (255, 255, 255)    # 白：重合
    tile = np.full((h2 + 30, w2, 3), 30, np.uint8)
    tile[30:30 + h2] = cv2.resize(v, (w2, h2), interpolation=cv2.INTER_AREA)
    put(tile[0:30], f"A vs {t}  红=A独有 绿=对方独有 白=重合", y=22, s=0.5)
    tiles2.append(tile)
r2 = (len(tiles2) + 1) // 2
sh2 = np.full((r2 * (h2 + 30), 2 * w2, 3), 30, np.uint8)
for i, tl in enumerate(tiles2):
    r, c = divmod(i, 2)
    sh2[r * (h2 + 30):(r + 1) * (h2 + 30), c * w2:(c + 1) * w2] = tl
imwrite_u(os.path.join(OUT, "edge_diff.png"), sh2)
print("→ edge_diff.png")
