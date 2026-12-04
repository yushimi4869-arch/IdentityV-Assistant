# -*- coding: utf-8 -*-
"""按「进楼前 / 室内 / 出楼后」三阶段重算 `logs/_f12_frames` 的色段统计。

起因（`docs/室内地图色段测量.md` 第四节的自我更正）：
    初版把这局 35 张地图帧当成**全是室内**，实测混了 16 帧**进楼前**的室外帧
    与 6 帧**出楼后**的室外帧（角色中途走出了建筑，见 `logs/diag_warm_rooms/f174_world.png`）。
    分界点来自日志：`[14:52:24] 独立进楼确认成立` / `f174` 起在户外。
    本脚本把三个阶段分开统计，给出**真正室内**的读数。

用法：python tools/stat_f12_phases.py
"""
import datetime
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

X1, Y1, X2, Y2 = hud.MAP_PANEL
IN0, IN1 = "14:52:24", "14:59:13"       # 进楼确认 → 出楼（f174，见下）


def main():
    mr = hud.MapReader()
    phases = {"进楼前(室外)": [], "室内": [], "出楼后(室外)": []}
    for p in sorted(glob.glob(os.path.join("logs", "_f12_frames", "*.png"))):
        img = cv2.imread(p)
        if img is None:
            continue
        try:
            if not mr.is_open(img):
                continue
            rooms = len(mr.rooms(img) or [])
            chests = len(mr.chests(img) or [])
        except Exception:                                # noqa: BLE001
            continue
        t = datetime.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%H:%M:%S")
        roi = cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
        H, S, V = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        cool = int(((H >= 90) & (H <= 135) & (S <= 90) & (V >= 80) & (V <= 200)).sum())
        warm = int(((H >= 6) & (H <= 20) & (S >= 30) & (S <= 80) & (V >= 85) & (V <= 165)).sum())
        dark = int((V <= 55).sum())
        bright = int((V >= 200).sum())
        rec = dict(t=t, cool=cool, warm=warm, dark=dark, bright=bright,
                   rooms=rooms, chests=chests, f=os.path.basename(p))
        key = "进楼前(室外)" if t < IN0 else ("室内" if t <= IN1 else "出楼后(室外)")
        phases[key].append(rec)

    print(f"MAP_PANEL={hud.MAP_PANEL} → {X2 - X1}×{Y2 - Y1} = {(X2 - X1) * (Y2 - Y1)} px")
    print(f"阶段划分：进楼前 <{IN0} ｜ 室内 {IN0}~{IN1} ｜ 出楼后 >{IN1}\n")
    hdr = (f"{'阶段':16s}{'帧数':>5s}{'灰蓝中位':>10s}{'灰蓝最大':>10s}{'暖棕中位':>10s}"
           f"{'暖棕最大':>10s}{'黑中位':>9s}{'亮中位':>9s}{'rooms帧':>9s}")
    print(hdr)
    print("-" * len(hdr))
    for k in ("进楼前(室外)", "室内", "出楼后(室外)"):
        rows = phases[k]
        if not rows:
            continue
        print(f"{k:16s}{len(rows):5d}"
              f"{np.median([r['cool'] for r in rows]):10.0f}"
              f"{max(r['cool'] for r in rows):10d}"
              f"{np.median([r['warm'] for r in rows]):10.0f}"
              f"{max(r['warm'] for r in rows):10d}"
              f"{np.median([r['dark'] for r in rows]):9.0f}"
              f"{np.median([r['bright'] for r in rows]):9.0f}"
              f"{sum(1 for r in rows if r['rooms'] > 0):6d}/{len(rows)}")

    print("\n【室内帧明细】")
    print(f"{'time':10s}{'灰蓝':>9s}{'暖棕':>8s}{'黑':>9s}{'亮':>7s}{'rooms':>7s}{'chests':>8s}  帧")
    for r in phases["室内"]:
        print(f"{r['t']:10s}{r['cool']:9d}{r['warm']:8d}{r['dark']:9d}{r['bright']:7d}"
              f"{r['rooms']:7d}{r['chests']:8d}  {r['f']}")

    print("\n【进楼前 / 出楼后 明细】（用于确认它们确实同类）")
    for k in ("进楼前(室外)", "出楼后(室外)"):
        for r in phases[k][:8]:
            print(f"  {k} {r['t']} 灰蓝={r['cool']:7d} 暖棕={r['warm']:6d} "
                  f"rooms={r['rooms']} {r['f']}")


if __name__ == "__main__":
    main()
