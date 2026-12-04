# -*- coding: utf-8 -*-
"""直接把玩家标记邻域的 V 值打成 ASCII 图 —— 不再猜任何阈值。

动机：`marker_zoom.png` 里扇形明明在盘**上方**，但 `cone_profile` 的 V 剖面
说「下方更亮」（N1: 上=85.3 下=88.9）。两者矛盾 ⇒ 我对「扇形是什么颜色」
的假设可能就是错的。唯一可靠做法：把 V 矩阵打出来自己看。

同时打 S 与「V-同行中位」，因为扇形是半透明叠加，真正的信号可能是
**相对同行的局部增亮**，而不是绝对 V。

⚠️ 只读。输出纯文本 + 一张灰度放大图。
"""
import cv2
import numpy as np
import os
import sys
import math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud                                   # noqa: E402


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


MARK = {"N1": (1069, 759), "N2": (1070, 762), "S1": (1071, 772),
        "S2": (1066, 774), "S3": (1067, 750), "S5": (1071, 759),
        "X4": (1157, 800), "X1": (1130, 317)}

FILES = {"N1": "MuMu-20261001-191358-359.png", "N2": "MuMu-20261001-191811-731.png",
         "S1": "路线指引原图&随机箱子样本1.png",
         "S2": "随机箱子样本2（新手局只会刷两个大箱子）.png",
         "S3": "随机箱子样本3.png", "S5": "随机箱子样本5.png",
         "X4": "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png",
         "X1": "附加：特殊区域雕像交互位置(全览模式）.png"}

RAMP = " .:-=+*#%@"
STEP = 4        # 每 4px 采一格
RAD = 56

for tag in ["N1", "S1", "X4"]:
    img = load(os.path.join(DIR, FILES[tag]))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    cx, cy = MARK[tag]
    print("=" * 96)
    print("### %s  盘心(%d,%d)  V 矩阵（每 %dpx 一格，'@'=亮）" % (tag, cx, cy, STEP))
    sub_v = hsv[cy - RAD:cy + RAD, cx - RAD:cx + RAD, 2]
    sub_s = hsv[cy - RAD:cy + RAD, cx - RAD:cx + RAD, 1]
    sub_h = hsv[cy - RAD:cy + RAD, cx - RAD:cx + RAD, 0]
    lo, hi = int(sub_v.min()), int(sub_v.max())
    print("  该窗 V 范围 [%d, %d]   S 中位 %d   H 中位 %d" % (lo, hi, int(np.median(sub_s)), int(np.median(sub_h))))
    n = RAD * 2 // STEP
    for iy in range(n):
        y = iy * STEP
        row = ""
        for ix in range(n):
            x = ix * STEP
            v = int(sub_v[y, x])
            k = int((v - lo) / max(1, hi - lo) * (len(RAMP) - 1))
            row += RAMP[k]
        mid = n // 2
        row = row[:mid] + "|" + row[mid:]
        print("  " + row)

    print("\n  同一窗的 S 矩阵（每 %dpx，'@'=高饱和）" % STEP)
    lo2, hi2 = int(sub_s.min()), int(sub_s.max())
    for iy in range(n):
        y = iy * STEP
        row = "".join(RAMP[int((int(sub_s[y, ix * STEP]) - lo2) / max(1, hi2 - lo2) * 9)] for ix in range(n))
        print("  " + row[:n // 2] + "|" + row[n // 2:])

    # 放大灰度图（只 V 通道）
    g = np.clip((sub_v.astype(np.float32) - lo) / max(1, hi - lo) * 255, 0, 255).astype(np.uint8)
    g = cv2.resize(g, (RAD * 8, RAD * 8), interpolation=cv2.INTER_NEAREST)
    g = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    cv2.drawMarker(g, (RAD * 4, RAD * 4), (0, 0, 255), cv2.MARKER_CROSS, 31, 2)
    cv2.putText(g, tag + " V only", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
    imwrite_u(os.path.join(OUT, "vgrid_%s.png" % tag), g)
    print("  saved vgrid_%s.png\n" % tag)
