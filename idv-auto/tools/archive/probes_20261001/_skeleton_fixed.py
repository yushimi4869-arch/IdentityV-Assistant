# -*- coding: utf-8 -*-
"""临时探针 L：**地图骨架逐局是否固定** —— 决定用户路线能否硬编码。

背景：
  · 用户已确认「箱子位置每局随机刷新」。
  · 已确认：用户「路线指引图」= 09-28 11:25:10 那张 `map_overview.png`
    （全览视图）+ 手绘红线（逐像素平均差 1.27，差异>15 只占 1.7%）。
  ⇒ 现在必须回答：**除暖棕房间（=有宝箱的房间）以外，墙/走廊骨架是否逐局一致？**

方法：只取**过闸**的地图帧 → 亮度通道 → 多尺度(缩放×平移)对齐 → 报最佳 NCC。
      同骨架应达到 0.85+，异骨架应 <0.6（用空档判定，不看绝对值）。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
"""
import glob
import itertools
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
PW, PH = X2 - X1, Y2 - Y1
mr = hud.MapReader()


def panel_gray(img):
    """亮度通道 + 面板遮罩外置零（只保留地图内容，去掉面板内透出的 3D 世界）。"""
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    return hsv[:, :, 2].astype(np.float32)


def ncc(a, b):
    """同尺寸全局零均值归一化相关（= 单点 TM_CCOEFF_NORMED）。"""
    if a.shape != b.shape:
        return -1.0
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0])


def align(a, b, scales, rounds=2):
    """把 a 缩放到 b 的坐标系对齐（缩放扫描 + 相位相关平移，迭代 rounds 轮）。"""
    cur = a.copy()
    total_scale, total_off = 1.0, np.array([0.0, 0.0])
    best = ncc(b, cur)
    for _ in range(rounds):
        step = (0.0, None)
        for s in scales:
            h, w = max(8, int(cur.shape[0] * s)), max(8, int(cur.shape[1] * s))
            try:
                c = cv2.resize(cur, (w, h), interpolation=cv2.INTER_AREA)
            except Exception:                                # noqa: BLE001
                continue
            (dx, dy), _ = cv2.phaseCorrelate(np.float32(c), np.float32(b))
            M = np.float32([[1, 0, -dx], [0, 1, -dy]])
            c2 = cv2.warpAffine(c, M, (b.shape[1], b.shape[0]))
            v = ncc(b, c2)
            if v > step[0]:
                step = (v, (s, (float(dx), float(dy)), c2))
        if step[1] is None:
            break
        s, off, c2 = step[1]
        total_scale *= s
        total_off = total_off * s + np.array(off)
        cur = c2
        best = step[0]
    return best, total_scale, tuple(round(v, 1) for v in total_off)


def collect():
    """所有过闸帧，按局分组。"""
    groups = {
        "0928_1125全览": ["pngshots/map_f9/map_overview.png"],
        "★指引图": [os.path.join(OUT, "guide_original.png")],
        "0927_evac1": ["pngshots/evac1/s02_011907.png", "pngshots/evac1/s03_011911.png"],
        "0928_1741全览": ["pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png"],
        "0929_f11": sorted(glob.glob("logs/_f11_frames/*.png")),
        "0929_f10": sorted(glob.glob("logs/_f10_frames/*.png")),
        "1001_f12": sorted(glob.glob("logs/_f12_frames/*.png")),
    }
    out = {}
    for name, files in groups.items():
        rows = []
        for f in files:
            img = cv2.imread(f)
            if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
                continue
            s, _ = mr.bank.best_score(img, hud.MAP_OPEN_GATE["tpl"],
                                      roi=hud.MAP_OPEN_GATE["roi"])
            if s < hud.MAP_OPEN_GATE["threshold"]:
                continue
            d = mr.read(img)
            rows.append(dict(f=f, gate=float(s), g=panel_gray(img),
                             view="全览" if d["player"] is None else "我的位置",
                             warm=sum(r["area"] for r in d["rooms"]),
                             chests=len(d["chests"])))
        out[name] = rows
        ov = [r for r in rows if r["view"] == "全览"]
        my = [r for r in rows if r["view"] == "我的位置"]
        print("%-16s 过闸 %-4d ｜ 全览 %-3d 我的位置 %-3d"
              % (name, len(rows), len(ov), len(my)))
        for r in ov[:8]:
            print("      全览 %-44s gate=%.4f 暖棕%6d"
                  % (os.path.basename(r["f"]), r["gate"], r["warm"]))
    return out


G = collect()

# ---------- 代表帧：优先全览，其次暖棕最多的"我的位置" ----------
reps = {}
for name, rows in G.items():
    ov = [r for r in rows if r["view"] == "全览"]
    pool = ov or rows
    if pool:
        reps[name] = max(pool, key=lambda r: (len(r["g"]) and r["warm"]))
print("\n代表帧：")
for n, r in reps.items():
    print("  %-16s %-46s [%s] 暖棕 %d"
          % (n, os.path.basename(r["f"]), r["view"], r["warm"]))

SCALES = [round(0.70 + 0.02 * i, 2) for i in range(36)]      # 0.70~1.40
print("\n==== 多尺度对齐后的最佳 NCC（同骨架应成簇）====")
names = list(reps)
print("%-16s | %s" % ("", " ".join("%-7s" % n[:7] for n in names)))
M = {}
for a, b in itertools.product(names, names):
    if a == b:
        M[(a, b)] = (1.0, 1.0)
        continue
    if (b, a) in M:
        M[(a, b)] = M[(b, a)]
        continue
    if a > b:
        continue
    v, sc, off = align(reps[a]["g"], reps[b]["g"], SCALES)
    M[(a, b)] = (v, sc)
    M[(b, a)] = (v, sc)
for a in names:
    print("%-16s | %s" % (a, " ".join("%-7.3f" % M[(a, b)][0] for b in names)))
print("\n各对的最佳缩放比：")
for a, b in itertools.combinations(names, 2):
    print("  %-16s ↔ %-16s  NCC %.3f ｜ scale %.2f"
          % (a, b, M[(a, b)][0], M[(a, b)][1]))

# ---------- 目视：把最像的两张叠一起 ----------
v, sc, off = align(reps["★指引图"]["g"], reps["0928_1125全览"]["g"], SCALES)
print("\n指引图 → 0928全览：NCC %.3f scale %.2f off %s" % (v, sc, off))
print("（对照：未对齐的单点 NCC = %.3f）"
      % ncc(reps["0928_1125全览"]["g"], reps["★指引图"]["g"]))
