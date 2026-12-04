# -*- coding: utf-8 -*-
"""临时探针 C：定量核实指引图上的三件事。

① 面板内那 153 px「金黄」到底是什么、在哪（决定这图是「全览」还是「我的位置」）；
② 肉眼可见的淡紫小箱图标（2 个）精确位置与尺寸 → 多尺度 NCC 标定 `MAP_BIGCHEST`；
③ 红线路径 → 骨架 → 航点序列（主人路线能否表示成地图坐标）。

只读 `logs/route_guide/**` + `templates/**`，只写 `logs/route_guide/**`。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud      # noqa: E402
from core import vision   # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
orig = cv2.imread(os.path.join(OUT, "guide_original.png"))
route = cv2.imread(os.path.join(OUT, "guide_route.webp"))
panel = orig[Y1:Y2, X1:X2]
hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)

# ---------------- ① 金黄块 ----------------
gold = cv2.inRange(hsv, np.array([14, 110, 140], np.uint8),
                   np.array([34, 255, 255], np.uint8))
n, lab, st, cen = cv2.connectedComponentsWithStats(gold, 8)
print("① 面板内金黄块（屏幕坐标）：")
for i in sorted(range(1, n), key=lambda q: -st[q, 4])[:8]:
    bx, by, bw, bh = (int(v) for v in st[i, :4])
    if st[i, 4] < 5:
        continue
    print("   px=%-5d box 屏幕(%d,%d,%d,%d) 中心(%d,%d)"
          % (st[i, 4], bx + X1, by + Y1, bw, bh, cen[i][0] + X1, cen[i][1] + Y1))

# 更宽的「金黄家族」（含暗一点的玩家盘）
wide = cv2.inRange(hsv, np.array([10, 90, 110], np.uint8),
                   np.array([40, 255, 255], np.uint8))
n2, _, st2, cen2 = cv2.connectedComponentsWithStats(wide, 8)
print("   放宽色段后 top6：%s"
      % [(int(st2[i, 4]), (int(cen2[i][0] + X1), int(cen2[i][1] + Y1)))
         for i in sorted(range(1, n2), key=lambda q: -st2[q, 4])[:6]])

# ---------------- ② 淡紫小箱图标 ----------------
# 从图例「秘言箱」附近取色段线索：亮、低-中饱和、偏紫
print("\n② 淡紫/亮灰小图标候选（V 高 + S 低 + 面积 40~900）：")
vv, ss = hsv[:, :, 2], hsv[:, :, 1]
cand = ((vv > 120) & (ss < 90)).astype(np.uint8)
n3, _, st3, cen3 = cv2.connectedComponentsWithStats(cand, 8)
rows = []
for i in range(1, n3):
    a = int(st3[i, 4])
    if 40 <= a <= 900:
        bx, by, bw, bh = (int(v) for v in st3[i, :4])
        rows.append((a, bx, by, bw, bh, int(cen3[i][0] + X1), int(cen3[i][1] + Y1)))
for r in sorted(rows, key=lambda t: -t[0])[:20]:
    print("   px=%-4d %2dx%-2d 面板(%d,%d) 屏幕(%d,%d)" % (r[0], r[3], r[4], r[1], r[2],
                                                        r[5], r[6]))

# ---------------- ③ MAP_BIGCHEST 多尺度标定 ----------------
tpl = cv2.imread(os.path.join("templates", "map_bigchest.png"))
print("\n③ 模板 templates/map_bigchest.png = %s" % (tpl.shape,))

# 手工标出肉眼所见两个图标的中心（屏幕坐标，后面用自相关峰值核对）
GUESS = [(1286, 316), (1218, 585)]
g = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
t = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)
print("   多尺度 NCC（面板内）：")
for s in (0.30, 0.35, 0.40, 0.45, 0.50, 0.60, 0.70, 0.80, 0.90, 1.00):
    h, w = int(t.shape[0] * s), int(t.shape[1] * s)
    if h < 6 or w < 6:
        continue
    tt = cv2.resize(t, (w, h), interpolation=cv2.INTER_AREA)
    res = cv2.matchTemplate(g, tt, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(res)
    cx, cy = loc[0] + w // 2 + X1, loc[1] + h // 2 + Y1
    near = min((abs(cx - a) + abs(cy - b), a, b) for a, b in GUESS)[0]
    print("     scale %.2f (%2dx%-2d)  NCC=%.4f 峰值屏幕(%d,%d)  距手工点 %d"
          % (s, w, h, mx, cx, cy, near))

# ---------------- ④ 红线 → 骨架 → 航点 ----------------
b, gg, r = (route[:, :, i].astype(int) for i in range(3))
red = ((r > 130) & (gg < 110) & (b < 110)).astype(np.uint8)
red[:Y1] = 0
red[Y2:] = 0
red[:, :X1] = 0
red[:, X2:] = 0
print("\n④ 红线（仅面板内）= %d px" % int(red.sum()))

kernel = np.ones((3, 3), np.uint8)
line = cv2.morphologyEx(red, cv2.MORPH_CLOSE, kernel, iterations=2)
try:
    thin = cv2.ximgproc.thinning(line * 255)
    print("   骨架像素 = %d" % int((thin > 0).sum()))
    cv2.imwrite(os.path.join(OUT, "route_skeleton.png"), thin)
except Exception as e:                                     # noqa: BLE001
    print("   骨架失败：%s" % e)

# 用「按角度扫一圈找最远点」的朴素法提取有序航点：先取骨架所有点
ys, xs = np.where(line > 0)
print("   红线 bbox 屏幕 = x %d..%d  y %d..%d" % (xs.min(), xs.max(), ys.min(), ys.max()))

# 红线「覆盖到的暖棕房间」——判断主人是否走进房间内部
room_mask = cv2.inRange(hsv,
                        np.array([hud.MAP_ROOM_BAND["hue"][0], hud.MAP_ROOM_BAND["sat_min"],
                                  hud.MAP_ROOM_BAND["val_min"]], np.uint8),
                        np.array([hud.MAP_ROOM_BAND["hue"][1], hud.MAP_ROOM_BAND["sat_max"],
                                  hud.MAP_ROOM_BAND["val_max"]], np.uint8))
mr = hud.MapReader()
d = mr.read(orig)
for rr in d["rooms"]:
    x1, y1, x2, y2 = rr["box"]
    sub = red[y1:y2, x1:x2]
    subroom = room_mask[y1 - Y1:y2 - Y1, x1 - X1:x2 - X1]
    inter = int(sub.sum())
    print("   房间屏幕框(%d,%d,%d,%d) area=%-6d 红线穿过 %-5d px ｜ 框内暖棕 %d px"
          % (x1, y1, x2, y2, rr["area"], inter, int(subroom.sum() // 255)))
print("\n输出目录", OUT)
