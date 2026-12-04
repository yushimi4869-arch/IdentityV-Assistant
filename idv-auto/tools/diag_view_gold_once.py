# -*- coding: utf-8 -*-
"""一次性诊断：为什么「我的位置」实拍帧被 `view()` 读成 `fullview`。

背景（2026-10-02）：
  `tools/probe_view_btn.py --cycle 2` 真机双向点两个图标，结果：
    · 点「全览」图标 (1657,975) → 帧与初始**逐像素相同**（本来就全览，合理）
    · 点「我的位置」图标 (1820,980) → 帧变化 **18205 px**（cyc_02 与 cyc_04 完全一致，
      可复现）⇒ **按钮真的生效了**
    · 但 `view()` 两次都返回 **fullview** ⇒ **判据失效**，不是按钮失效。

  差异 bbox = x[227..1140] y[164..852]，**下界 227 < `MAP_PANEL` 左界 470**
  ⇒ 切到「我的位置」后地图放大平移，内容溢出面板。而 `_gold_blobs()` 只在
  `MAP_PANEL` 内找金黄连通域 ⇒ 怀疑玩家金盘跑出面板 / 形状量落出 `MAP_PLAYER_BANDS`。

本脚本**只读已存帧**，不发任何输入，不改任何生产代码。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

import config
from core import hud

FRAMES = [
    ("初始(fullview?)", "logs/viewbtn_probe/00_initial.png"),
    ("点全览图标后", "logs/viewbtn_probe/cyc_01_全览图标.png"),
    ("点我的位置后#1", "logs/viewbtn_probe/cyc_02_我的位置图标.png"),
    ("点全览图标后#2", "logs/viewbtn_probe/cyc_03_全览图标.png"),
    ("点我的位置后#2", "logs/viewbtn_probe/cyc_04_我的位置图标.png"),
    ("--tap 首测·全览图标", "logs/viewbtn_probe/tap_fullview_icon.png"),
]


def load(p):
    if not os.path.exists(p):
        return None
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def describe(reader, img):
    """列出全部金盘候选 + 落带判定，比 `view()` 多给中间量。"""
    blobs = reader._gold_blobs(img)
    print("      候选 %d 个：" % len(blobs))
    hit = []
    for rec in blobs:
        bands = [n for n, b in hud.MAP_PLAYER_BANDS.items()
                 if reader._in_band(rec, b)]
        cx, cy = rec["center"]
        inside = (hud.MAP_PANEL[0] <= cx <= hud.MAP_PANEL[2] and
                  hud.MAP_PANEL[1] <= cy <= hud.MAP_PANEL[3])
        print("        area=%-5d w=%-4d h=%-4d short=%-3d long=%-3d ar=%.2f "
              "white=%-4d center=(%d,%d)%s band=%s"
              % (rec["area"], rec["w"], rec["h"], rec["short"], rec["long"],
                 rec["ar"], rec["white"], cx, cy,
                 "" if inside else " ⚠面板外", bands or "—"))
        if bands:
            hit.append((rec, bands))
    return hit


def main():
    print("MAP_PANEL = %s" % (hud.MAP_PANEL,))
    print("bands:")
    for n, b in hud.MAP_PLAYER_BANDS.items():
        print("  %-8s area=%s short=%s long=%s ar=%s"
              % (n, b["area"], b["short"], b["long"], b["ar"]))
    print()

    reader = hud.MapReader()
    for tag, p in FRAMES:
        img = load(p)
        print("=== %s  (%s)" % (tag, p))
        if img is None:
            print("      ✗ 帧不存在")
            continue
        h, w = img.shape[:2]
        print("      尺寸 %dx%d" % (w, h))
        try:
            v = reader.view(img)
        except Exception as e:                                  # noqa: BLE001
            print("      view() 异常: %s" % e)
            v = "ERR"
        print("      view() = %s" % v)
        describe(reader, img)
        print()


if __name__ == "__main__":
    main()
