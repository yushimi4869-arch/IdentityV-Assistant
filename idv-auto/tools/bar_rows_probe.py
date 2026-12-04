# -*- coding: utf-8 -*-
"""耐久条纵向定位探针 —— 钉死 `hud.ITEM_BAR_Y` 到底取对没取对。

背景（2026-09-29）：
    `tools/sniff_probe.py` 真机连抓 12 帧，`ItemSlotReader` **全报 0 像素 / none / depleted**，
    但存帧画面**完全正常**（森林 + 道具槽下方蓝条清晰可见）。
    逐行扫描发现：`ITEM_BAR_Y=(1038,1043)` 区间内**一个蓝/黄像素都没有**，
    蓝/黄实际集中在 **y≈960~1030**。⇒ 疑似常量偏低。

本探针做的是**对照扫描**（不是改代码）：
    ① 对每一槽的 x 窗口，从 y=860 到 1090 逐行统计"蓝/黄"像素数；
    ② 打印**每行的计数**，找出真实条所在的行段；
    ③ 同时给出 `ITEM_BAR_Y` 当前取值下的读数，和"按真实行段"的读数对照。

用法:
    python tools/bar_rows_probe.py                       # 扫 logs/sniff_probe/base_00.png
    python tools/bar_rows_probe.py --img <路径> [--img <路径> ...]
    python tools/bar_rows_probe.py --row 5               # 每 5 行聚合一次（默认 5）
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

from core import hud


def load(path):
    """中文路径也必须能读 —— imdecode 兜底。"""
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(path)
    return img


def counts(img, cx, y1, y2, half=None):
    half = hud.ITEM_BAR_HALF if half is None else half
    a = img[y1:y2, max(0, cx - half):cx + half].astype(np.int16)
    if a.size == 0:
        return 0, 0
    b, g, r = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    v = a.max(axis=2)
    m_blue = (b > g + 10) & (b > r + 10) & (v > 80)
    m_yel = (r > g + 10) & (g > b + 10) & (v > 130)
    return int(m_blue.any(0).sum()), int(m_yel.any(0).sum())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--img", action="append", default=None,
                    help="要扫的帧（可多次）。默认 logs/sniff_probe/base_00.png")
    ap.add_argument("--row", type=int, default=5, help="纵向聚合行数（默认 5）")
    ap.add_argument("--y0", type=int, default=860)
    ap.add_argument("--y1", type=int, default=1095)
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    imgs = args.img or [os.path.join(root, "logs", "sniff_probe", "base_00.png")]

    print("ITEM_SLOT_CX  = %s" % {k: hud.ITEM_SLOT_CX[k] for k in hud.ITEM_SLOT_CX})
    print("ITEM_BAR_Y    = %s   ITEM_BAR_HALF=%d  ITEM_BAR_MIN_PX=%d"
          % (hud.ITEM_BAR_Y, hud.ITEM_BAR_HALF, hud.ITEM_BAR_MIN_PX))
    print()

    for path in imgs:
        img = load(path)
        h, w = img.shape[:2]
        print("=" * 78)
        print("帧: %s   %dx%d" % (os.path.relpath(path, root), w, h))
        reader = hud.ItemSlotReader()
        d = reader.read(img)
        for k in ("1", "2", "3", "4", "alt", "e"):
            bb = d["bars"].get(k) or {}
            print("  当前常量读数 %-4s -> %-6s 蓝%3d 黄%3d len%3d"
                  % (k, bb.get("state"), bb.get("blue_px", 0),
                     bb.get("yellow_px", 0), bb.get("len_px", 0)))
        print("  sniff -> %s" % d["sniff"])

        for k in ("1", "2", "3", "4"):
            cx = hud.ITEM_SLOT_CX[k]
            print("\n  --- 槽%s (cx=%d) 纵向扫描 x∈[%d,%d) ---"
                  % (k, cx, cx - hud.ITEM_BAR_HALF, cx + hud.ITEM_BAR_HALF))
            hits = []
            for y in range(args.y0, args.y1, args.row):
                nb, ny = counts(img, cx, y, min(y + args.row, args.y1))
                hits.append((y, nb, ny))
            # 只打印有货的行 + 前后一行，避免刷屏
            for i, (y, nb, ny) in enumerate(hits):
                mark = ""
                if nb >= hud.ITEM_BAR_MIN_PX or ny >= hud.ITEM_BAR_MIN_PX:
                    mark = "  <== 有条!"
                if mark or (0 < nb + ny):
                    print("    y=%4d..%4d  蓝%3d 黄%3d%s" % (y, min(y + args.row, args.y1), nb, ny, mark))
            # 汇总：真实条所在的 y 段
            band = [y for (y, nb, ny) in hits if nb >= hud.ITEM_BAR_MIN_PX]
            bandy = [y for (y, nb, ny) in hits if ny >= hud.ITEM_BAR_MIN_PX]
            if band:
                print("    ⇒ 蓝条段: y %d..%d（命中 %d 个扫描点）" % (min(band), max(band) + args.row, len(band)))
            else:
                print("    ⇒ 蓝条段: 无（整段扫描没有 ≥%d 蓝像素的行）" % hud.ITEM_BAR_MIN_PX)
            if bandy:
                print("    ⇒ 黄条段: y %d..%d（命中 %d 个扫描点）" % (min(bandy), max(bandy) + args.row, len(bandy)))

            # 对照：把 ITEM_BAR_Y 换成扫描出的真实段，看读数
            if band:
                y1t, y2t = min(band) + 1, max(band) + args.row + 1
                nb2, ny2 = counts(img, cx, y1t, y2t)
                print("    对照(真实段 y=%d..%d): 蓝%d 黄%d → %s"
                      % (y1t, y2t, nb2, ny2,
                         "active" if ny2 >= hud.ITEM_BAR_MIN_PX
                         else ("idle" if nb2 >= hud.ITEM_BAR_MIN_PX else "none")))
        print()


if __name__ == "__main__":
    main()
