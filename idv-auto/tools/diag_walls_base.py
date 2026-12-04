# -*- coding: utf-8 -*-
"""只读：把开图帧里的**墙线**换算到 base 坐标 —— 屏蔽玩家/标记，只留灰白墙。

★ 为什么必须屏蔽（本脚本第一版踩到的坑）：
  玩家黄盘（box ≈ 27x27）与视野扇形都是**亮**的，`g>=100` 会把它们当墙提出来，
  于是"卡点下方 8px 有一条横墙"这种结论**是玩家自己**。
  ⇒ 墙 = 亮度≥100 **且** HSV 饱和度 ≤ WALL_SAT（灰白）；玩家区域再整块挖掉。

用法：python tools/diag_walls_base.py <帧...>
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2
import numpy as np

import config
from core.hud import MapReader
from core.map_landmark import MapLandmarkReader

# ★ 阈值是**采样出来的，不是拍的**（实测像素）：
#   墙线     屏(1071,700) gray=126 sat=44
#   玩家黄盘  屏(1040,544) gray=202 sat=166   ← 亮且高饱和，靠 sat 滤掉
#   地图底色  屏(1200,300) gray= 81 sat=62    ← 靠 val 滤掉
WALL_SAT = 55          # 墙实测 sat=44；底色 sat=62 ⇒ 取 55 把两者分开
WALL_VAL = 100         # 墙实测 val=126；底色 val=81
PAD = 22               # 玩家 box 外扩，连扇形边缘一起去掉


def imreadp(p):
    a = np.fromfile(p, dtype=np.uint8)
    return cv2.imdecode(a, cv2.IMREAD_COLOR)


def wall_mask(img, player_box=None):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = ((g >= WALL_VAL) & (hsv[:, :, 1] <= WALL_SAT)).astype(np.uint8)
    # 左侧列表/底部按键提示等 UI 文字也在 MAP_PANEL 附近，但本脚本只关心
    # 玩家邻域，直接靠 ROI 排除；这里只挖玩家自身。
    if player_box is not None:
        # ⚠️⚠️ 实测确认：`MapReader.player["box"]` 是 **(x1,y1,x2,y2)**，
        #   不是 (x,y,w,h)（构造见 `core/hud.py:597/631`）。
        #   证据：本班帧 box=(1013,520,1040,548) 而 center=(1026,534)
        #        = ( (1013+1040)/2, (520+548)/2 ) ⇒ 端点式。
        #   当 (x,y,w,h) 用会把**右半张图**挖空（横墙全报"无"），本班已踩过一次。
        x1, y1, x2, y2 = player_box
        m[max(0, y1 - PAD):y2 + PAD, max(0, x1 - PAD):x2 + PAD] = 0
    return m


def segs(mask, minlen, axis):
    kern = (1, minlen) if axis == "v" else (minlen, 1)
    op = cv2.morphologyEx(mask, cv2.MORPH_OPEN,
                          cv2.getStructuringElement(cv2.MORPH_RECT, kern))
    n, _, st, _ = cv2.connectedComponentsWithStats(op, 8)
    return [(int(st[i][0]), int(st[i][1]), int(st[i][2]), int(st[i][3]))
            for i in range(1, n)]


def main(paths, minlen=40, radius=170):
    for p in paths:
        img = imreadp(p)
        data = MapReader().read(img)
        l = MapLandmarkReader(config.ENTRY_NODE).read(img, data)
        if not (data.get("found") and l.get("found") and data.get("player")):
            print("== %s 跳过（地图 found=%s 地标 found=%s 玩家=%s）"
                  % (os.path.basename(p), data.get("found"), l.get("found"),
                     bool(data.get("player"))))
            continue
        dx, dy = l["offset"]
        box = data["player"]["box"]
        cx, cy = data["player"]["center"]
        pbase = (cx - dx, cy - dy)
        m = wall_mask(img, box)
        print("\n===== %s" % os.path.basename(p))
        print("  offset=(%.0f,%.0f)  玩家屏=(%.0f,%.0f)  base=(%.0f,%.0f)"
              % (dx, dy, cx, cy, pbase[0], pbase[1]))
        print("  航点 base:", config.ENTRY_NODE["waypoints_base"])
        for axis, label in (("v", "竖墙"), ("h", "横墙")):
            rows = []
            for x, y, w, h in segs(m, minlen, axis):
                if x + w < cx - radius or x > cx + radius:
                    continue
                if y + h < cy - radius or y > cy + radius:
                    continue
                rows.append((x, y, w, h))
            print("  ── %s（base 坐标，玩家 ±%dpx 内）──" % (label, radius))
            if not rows:
                print("     （无）")
            for x, y, w, h in sorted(rows):
                bx1, bx2 = x - dx, x + w - dx
                by1, by2 = y - dy, y + h - dy
                # 与玩家的相对关系
                rel = ""
                if axis == "v":
                    rel = "玩家在墙%s %.0fpx" % ("西" if pbase[0] < bx1 else "东",
                                              abs(pbase[0] - (bx1 if pbase[0] < bx1 else bx2)))
                else:
                    rel = "玩家在墙%s %.0fpx" % ("北" if pbase[1] < by1 else "南",
                                              abs(pbase[1] - (by1 if pbase[1] < by1 else by2)))
                print("     %s x %5.0f~%5.0f  y %5.0f~%5.0f  ｜%s"
                      % ("‖" if axis == "v" else "＝", bx1, bx2, by1, by2, rel))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
