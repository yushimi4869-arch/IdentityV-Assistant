# -*- coding: utf-8 -*-
"""一次性诊断：`MapReader.view()` 的面积带判据**覆盖范围到底有多大**。

背景（2026-10-02 本班重跑 `probe_view_btn.py --cycle`）：
  · 双向点两个**图标**中心，帧呈**确定二态**且可复现：
        A（点「全览」后）  = 玩家盘 area=81  short=11 @(1066,799)
        B（点「我的位置」后）= 玩家盘 area=87  short=11 @(1086,539)
    A 与 B 逐像素差异 18205px（稳定复现）⇒ **按钮真的在切视图**。
  · 但 `view()` 对 **A 和 B 都返回 `fullview`** ⇒ B（「我的位置」）**判据失效**。
  · A/B 的盘面积只差 81→87 —— 面积带**根本分不开**这两个状态。

  ⇒ 怀疑 `MAP_PLAYER_BANDS` 测的其实是**地图缩放倍率**，不是**视图模式**。
    历史 myloc 样本盘 area≈500（`logs/evac_probe/map_00.png`），本次只有 87
    —— 若同一视图的面积能差 6 倍，这条判据在「我的位置缩到最小」时必然失效。

本脚本**只读已存帧**，不发输入、不改生产代码。用法：
    python tools/diag_view_bands_once.py                     # 默认扫 calib 目录
    python tools/diag_view_bands_once.py 目录A 目录B ...      # 指定若干目录
"""
import glob
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

import config
from core import hud

DEFAULT_DIRS = [
    os.path.join(config.LOG_DIR, "calib_20261002"),
    os.path.join(config.LOG_DIR, "_viewfix3_frames"),
    os.path.join(config.LOG_DIR, "viewbtn_probe"),
]


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def pick(reader, img):
    """按 `view()` 的排序规则取最佳金盘候选，返回 (band, rec, 是否面板内)。"""
    best, best_band, best_inside = None, None, None
    for rec in reader._gold_blobs(img):
        band = None
        for name, b in hud.MAP_PLAYER_BANDS.items():
            if reader._in_band(rec, b):
                band = name
                break
        if band is None:
            continue
        key = (rec["white"], rec["area"])
        if best is None or key > best:
            cx, cy = rec["center"]
            inside = (hud.MAP_PANEL[0] <= cx <= hud.MAP_PANEL[2] and
                      hud.MAP_PANEL[1] <= cy <= hud.MAP_PANEL[3])
            best, best_band, best_inside = key, band, (rec, inside)
    return best_band, (best_inside[0] if best_inside else None), \
        (best_inside[1] if best_inside else None)


def scan(d):
    fs = sorted(glob.glob(os.path.join(d, "*.png")))
    if not fs:
        print("── %s：无 png，跳过" % d)
        return
    print("── %s：%d 帧" % (d, len(fs)))
    reader = hud.MapReader()
    bands, rows = {}, []
    for f in fs:
        img = load(f)
        if img is None:
            continue
        v = reader.view(img)
        bands[v] = bands.get(v, 0) + 1
        band, rec, inside = pick(reader, img)
        if rec is not None:
            rows.append((rec["area"], rec["short"], rec["long"],
                         rec["center"][0], rec["center"][1], inside))
    print("   view() 分布: %s" % bands)
    if rows:
        a = [r[0] for r in rows]
        print("   最佳候选面积 area: min=%d  中位=%s  max=%d  (n=%d)"
              % (min(a), statistics.median(a), max(a), len(a)))
        print("   盘心 x 范围 %d..%d    y 范围 %d..%d"
              % (min(r[3] for r in rows), max(r[3] for r in rows),
                 min(r[4] for r in rows), max(r[4] for r in rows)))
    else:
        print("   没有任何候选落进两条带 ⇒ 全部返回 None（或本目录无地图帧）")


def main():
    print("MAP_PANEL=%s" % (hud.MAP_PANEL,))
    for n, b in hud.MAP_PLAYER_BANDS.items():
        print("  %-8s area=%-10s short=%-8s long=%-8s" % (n, b["area"], b["short"], b["long"]))
    print()
    dirs = sys.argv[1:] or DEFAULT_DIRS
    for d in dirs:
        scan(d)
        print()


if __name__ == "__main__":
    main()
