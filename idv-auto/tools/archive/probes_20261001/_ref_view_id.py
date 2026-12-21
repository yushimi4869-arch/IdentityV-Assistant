# -*- coding: utf-8 -*-
"""临时探针 E：判定用户指引图的**视图种类**。

做法：把指引图与手上所有「确定带地图」的真机帧做同尺度 NCC + 房间框 IoU 比对。
若与某张「全览」帧几乎像素级吻合 ⇒ 指引图就是全览视图。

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
ref = cv2.imread(os.path.join(OUT, "guide_original.png"))
ref_panel = ref[Y1:Y2, X1:X2]
ref_gray = cv2.cvtColor(ref_panel, cv2.COLOR_BGR2GRAY)
ref_room = cv2.inRange(cv2.cvtColor(ref_panel, cv2.COLOR_BGR2HSV),
                       np.array([6, 30, 85], np.uint8),
                       np.array([20, 80, 165], np.uint8))
print("指引图：暖棕 %d px" % int(ref_room.sum() // 255))


def ncc(a, b):
    if a.shape != b.shape:
        return None
    res = cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)
    return float(res[0, 0])


def room_iou(m1, m2):
    """两张暖棕 mask 的 Dice 相似度（同一坐标下）。"""
    a = m1 > 0
    b = m2 > 0
    s = a.sum() + b.sum()
    return float(2 * (a & b).sum() / s) if s else 0.0


cands = []
for root in ("logs", "pngshots"):
    for e in (".png", ".jpg"):
        cands += glob.glob(os.path.join(root, "**", "*" + e), recursive=True)
cands = sorted(set(cands))
print("候选帧 %d 张，先过闸…" % len(cands))

mr = hud.MapReader()
rows = []
for f in cands:
    img = cv2.imread(f)
    if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
        continue
    try:
        if not mr.is_open(img):
            continue
    except Exception:                                        # noqa: BLE001
        continue
    p = img[Y1:Y2, X1:X2]
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    s = ncc(g, ref_gray)
    rm = cv2.inRange(cv2.cvtColor(p, cv2.COLOR_BGR2HSV),
                     np.array([6, 30, 85], np.uint8),
                     np.array([20, 80, 165], np.uint8))
    rows.append((s or -1.0, room_iou(ref_room, rm), int(rm.sum() // 255), f))

rows.sort(key=lambda t: (-t[0], -t[1]))
print("\n%-8s %-8s %-9s %s" % ("NCC", "roomDice", "暖棕px", "文件"))
for s, iou, area, f in rows[:25]:
    print("%-8.4f %-8.4f %-9d %s" % (s, iou, area, f))

print("\n按 roomDice 排序：")
rows.sort(key=lambda t: (-t[1], -t[0]))
for s, iou, area, f in rows[:15]:
    print("  Dice=%.4f  NCC=%.4f  暖棕%6d  %s" % (iou, s, area, f))
