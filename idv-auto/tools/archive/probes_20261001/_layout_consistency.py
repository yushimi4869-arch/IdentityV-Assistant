# -*- coding: utf-8 -*-
"""临时探针 G：**地图布局逐局是否固定** —— 主人路线能否硬编码的分水岭。

主人的话：「箱子位置每局随机刷新」（= 暖棕房间会变）。
但**墙/走廊骨架**有没有变？若骨架固定 ⇒ 主人手绘的红线可直接当地图坐标路线用，
箱子靠地图标记动态找（这正是 `MAP_BIGCHEST` 该干的活）。

方法：把每张「开图帧」判成 全览 / 我的位置，再把**不同局的同一视图帧**做
相位相关对齐，比较对齐后的结构相似度（冷蓝灰走廊 mask 的 Dice）。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/**`。
"""
import glob
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
mr = hud.MapReader()


def view_of(img):
    """(视图种类, 暖棕mask, 走廊mask, 暖棕面积)"""
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    warm = cv2.inRange(hsv, np.array([6, 30, 85], np.uint8),
                       np.array([20, 80, 165], np.uint8))
    # 走廊 = 亮蓝灰（比背景亮），背景 V≈49，走廊更亮
    corr = cv2.inRange(hsv, np.array([95, 10, 62], np.uint8),
                       np.array([135, 110, 135], np.uint8))
    d = mr.read(img)
    kind = "全览" if d["player"] is None else "我的位置"
    return kind, warm, corr, int(warm.sum() // 255), d


def dice(a, b):
    a, b = a > 0, b > 0
    s = a.sum() + b.sum()
    return float(2 * (a & b).sum() / s) if s else 0.0


def align_and_dice(ma, mb):
    """相位相关对齐 mb → ma，返回 (偏移, 对齐后 Dice, 未对齐 Dice)。"""
    fa = np.float32(ma) / 255.0
    fb = np.float32(mb) / 255.0
    if fa.shape != fb.shape:
        return None, 0.0, 0.0
    (dx, dy), _ = cv2.phaseCorrelate(fa, fb)
    M = np.float32([[1, 0, -dx], [0, 1, -dy]])
    mb2 = cv2.warpAffine(mb, M, (mb.shape[1], mb.shape[0]))
    return (round(dx, 1), round(dy, 1)), dice(ma, mb2), dice(ma, mb)


# ---------------- 收集开图帧，按「局」分组 ----------------
GROUPS = {
    "evac1_0927": "pngshots/evac1/*.png",
    "route0928_1125": "pngshots/route_0928/*.png",
    "misc0928_1741": "pngshots/_misc_0928b/*.png",
    "mapf9": "pngshots/map_f9/*.png",
    "f11": "logs/_f11_frames/*.png",
    "f12": "logs/_f12_frames/*.png",
    "f10": "logs/_f10_frames/*.png",
}
picked = {}
for name, pat in GROUPS.items():
    rows = []
    for f in sorted(glob.glob(pat)):
        img = cv2.imread(f)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        try:
            if not mr.is_open(img):
                continue
        except Exception:                                    # noqa: BLE001
            continue
        kind, warm, corr, wa, d = view_of(img)
        rows.append(dict(f=f, kind=kind, warm=warm, corr=corr, wa=wa,
                         player=(d["player"] or {}).get("center"),
                         chests=len(d["chests"])))
    picked[name] = rows
    ov = [r for r in rows if r["kind"] == "全览"]
    lo = [r for r in rows if r["kind"] == "我的位置"]
    print("%-16s 开图帧 %-4d ｜ 全览 %-3d 我的位置 %-4d ｜ 暖棕面积 %s"
          % (name, len(rows), len(ov), len(lo),
             sorted(set(r["wa"] for r in rows))[:6]))

# ---------------- 组内一致性：暖棕 mask 两两 Dice ----------------
print("\n---- 组内一致性（暖棕 mask，前 8 张两两 Dice 均值）----")
for name, rows in picked.items():
    if len(rows) < 2:
        continue
    sel = rows[:8]
    vals = [dice(sel[i]["warm"], sel[j]["warm"])
            for i in range(len(sel)) for j in range(i + 1, len(sel))]
    print("  %-16s n=%d  Dice 均值 %.4f  范围 %.4f~%.4f"
          % (name, len(sel), np.mean(vals), min(vals), max(vals)))

# ---------------- 跨组一致性：全览帧之间 ----------------
print("\n---- 跨组：全览视图的代表帧之间 ----")
ov_reps = {}
for name, rows in picked.items():
    ov = [r for r in rows if r["kind"] == "全览"]
    if ov:
        ov_reps[name] = max(ov, key=lambda r: r["wa"])
guide = cv2.imread(os.path.join(OUT, "guide_original.png"))
_, g_warm, g_corr, g_wa, _ = view_of(guide)
ov_reps["★主人指引图"] = dict(f="(指引图)", kind="全览", warm=g_warm, corr=g_corr, wa=g_wa)

names = list(ov_reps)
print("%-16s %-8s | %s" % ("", "暖棕px", " ".join("%-16s" % n for n in names)))
for a in names:
    line = []
    for b in names:
        off, d2, d1 = align_and_dice(ov_reps[a]["warm"], ov_reps[b]["warm"])
        line.append("%-6.3f/%-6.3f " % (d1, d2))
    print("%-16s %-8d | %s" % (a, ov_reps[a]["wa"], " ".join(line)))
print("（每格 = 未对齐Dice / 相位对齐后Dice）")

# ---------------- 走廊骨架跨局一致性 ----------------
print("\n---- 跨组：走廊 mask 对齐后 Dice（骨架是否固定）----")
for a in names:
    line = []
    for b in names:
        off, d2, d1 = align_and_dice(ov_reps[a]["corr"], ov_reps[b]["corr"])
        line.append("%-8s" % ("%.3f" % d2))
    print("%-16s | %s" % (a, " ".join(line)))

# ---------------- 存图目视 ----------------
for n, r in ov_reps.items():
    safe = n.replace("★", "").replace(" ", "_")
    cv2.imwrite(os.path.join(OUT, "ovw_%s_warm.png" % safe), r["warm"])
    cv2.imwrite(os.path.join(OUT, "ovw_%s_corr.png" % safe), r["corr"])
print("\n输出", OUT)
