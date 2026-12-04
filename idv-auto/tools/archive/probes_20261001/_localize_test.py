# -*- coding: utf-8 -*-
"""临时探针 R：**能否把「我的位置」帧定位到固定全览底图上？**

这是路线方案的生死题：
  · 「全览」视图 = 整层平面图，但**不画玩家标记**（已核实：金黄像素 0）；
  · 「我的位置」视图 = 相机跟随，玩家标记钉死，但只有局部。
  ⇒ 若能用「我的位置」帧的内容在**固定全览图**上找到匹配位置，
     就等于拿到了**绝对坐标**（不必累计位移、不怕漂移）。

方法：把「我的位置」帧的地图内容做成 mask/灰度小模板，
      在主人指引图（= 固定全览底图）上做**多尺度**模板匹配，看峰值是否突出。

只读 `logs/**` + `pngshots/**` + `logs/route_guide/**`，只写 `logs/route_guide/`。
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
FULL = cv2.imread(os.path.join(OUT, "guide_original.png"))[Y1:Y2, X1:X2]


def gray_map(img):
    """面板亮度通道（地图内容比背景亮）。"""
    return cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)[:, :, 2].astype(np.float32)


FG = gray_map(FULL)
# 归一化（零均值单位方差）便于跨帧比较
FGn = (FG - FG.mean()) / (FG.std() + 1e-6)

# 拿几张不同的「我的位置」帧
CAND = [
    ("f11_00114", "logs/_f11_frames/frame_00114.png"),
    ("f11_00223", "logs/_f11_frames/frame_00223.png"),
    ("f11_00136", "logs/_f11_frames/frame_00136.png"),
    ("f10_00043", "logs/_f10_frames/frame_00043.png"),
    ("f12_00163", "logs/_f12_frames/frame_00163.png"),
    ("f12_00158", "logs/_f12_frames/frame_00158.png"),
    ("evac1_s02", "pngshots/evac1/s02_011907.png"),
]

print("==== 用「我的位置」帧的全部内容作模板，在固定全览图上找位置 ====")
print("（若方案可行，峰值应显著高于次峰；否则本方案死）")
print()
print("%-12s %-6s %-9s %-9s %-8s %-16s %s"
      % ("帧", "视图", "峰值NCC", "次峰NCC", "峰/次", "峰值位置(面板)", "备注"))

for name, path in CAND:
    if not os.path.exists(path):
        print("缺 %s" % path)
        continue
    img = cv2.imread(path)
    d = mr.read(img)
    view = "全览" if d["player"] is None else "我的位置"
    G = gray_map(img)
    # 只取"比背景亮"的区域做模板（地图内容），并收紧到 bbox
    m = (G >= 62).astype(np.uint8)
    ys, xs = np.where(m > 0)
    if len(xs) < 500:
        print("%-12s %-6s 内容太少，跳过" % (name, view))
        continue
    bx1, bx2, by1, by2 = xs.min(), xs.max(), ys.min(), ys.max()
    if (bx2 - bx1) < 40 or (by2 - by1) < 40:
        print("%-12s %-6s 内容太窄，跳过" % (name, view))
        continue
    tpl = G[by1:by2 + 1, bx1:bx2 + 1]
    tw, th = tpl.shape[1], tpl.shape[0]
    tpln = (tpl - tpl.mean()) / (tpl.std() + 1e-6)

    best = []
    for s in [round(0.30 + 0.02 * i, 2) for i in range(61)]:      # 0.30~1.50
        w, h = int(tw * s), int(th * s)
        if h < 20 or w < 20 or h >= FG.shape[0] or w >= FG.shape[1]:
            continue
        t = cv2.resize(tpln, (w, h), interpolation=cv2.INTER_AREA)
        # 归一化互相关
        res = cv2.matchTemplate(FGn, t, cv2.TM_CCOEFF_NORMED)
        mx = float(res.max())
        yy, xx = np.unravel_index(int(res.argmax()), res.shape)
        best.append((mx, s, int(xx + w // 2), int(yy + h // 2)))
    if not best:
        print("%-12s %-6s 无有效尺度" % (name, view))
        continue
    best.sort(key=lambda t: -t[0])
    top = best[0]
    # 次峰：峰值位置 60px 之外的最大值 —— 用重算来近似
    second = 0.0
    for mx, s, cx, cy in best[1:]:
        if abs(cx - top[2]) > 60 or abs(cy - top[3]) > 60:
            second = max(second, mx)
            break
    ratio = top[0] / second if second > 0 else float("inf")
    note = "★可用" if ratio > 1.15 and top[0] > 0.55 else "✗不显著"
    print("%-12s %-6s %-9.4f %-9.4f %-8.3f %-16s %s"
          % (name, view, top[0], second, ratio,
             "(%d,%d) s=%.2f" % (top[2], top[3], top[1]), note))

print("\n结论读法：峰值 NCC 高 **且** 峰/次比大 ⇒ 能唯一定位 ⇒ 绝对坐标可得。")
print("          峰值到处都差不多高 ⇒ 地图太自相似 ⇒ 单帧定位不可行。")
