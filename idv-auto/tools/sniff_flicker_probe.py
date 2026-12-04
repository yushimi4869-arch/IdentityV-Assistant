# -*- coding: utf-8 -*-
"""嗅盒读数抖动 —— 离线根因探针（移动 vs 静止 对 ROI 黄像素的污染）。

背景（2026-09-29 真机日志 `logs/live/run_breakout.log`）：
    [10:32:11] 基线：没有嗅盒开着｜可用槽 ['1','2','3']
    [10:32:20] ★ buff 没了 → 在      ← 期间**除了移动键没有任何按键**
    [10:32:20] ★ buff 在 → 没了
    ...（1~2 秒翻一次，贯穿 10:32:20~10:32:42 的连续行走阶段）
    而 `tools/sniff_probe.py` 在**静止**下连抓 12 帧 → `active` 稳定 False。

⇒ 假设：`ItemSlotReader._bar` 的 ROI（y=1038..1043，槽心 ±76）在**角色移动**时
   被**世界画面**污染 —— 底部 HUD 面板是半透明的，暖色高亮像素（地面/灯光）扫过
   ROI 就会被 `m_yel` 判成"黄条" ⇒ `state="active"` ⇒ 状态机以为 buff 在。

本探针**离线**验证（拿 `shots/route_0928/` 的 2068 帧 + `keys.jsonl` 对齐）：
    ① 把每帧标成「移动 / 静止」（W/A/S/D 任一按住 = 移动）；
    ② 对每帧跑 `ItemSlotReader.read()`，取三槽的 `yellow_px` 最大值；
    ③ 比较两组的分布：若移动组的黄像素显著更高 → 污染假设成立。

⚠️ `route_0928` 录于 **2026-09-28 11:31~12:01**，在 `core/capture.py` 修
   `COLOR_RGBA2BGR`（12:35）**之前** ⇒ 帧里 **R/B 是互换的**
   ⇒ 离线读**必须**过 `capture.to_true()`，否则"蓝条"会被读成"黄条"（正好造假 active）。

用法:
    python tools/sniff_flicker_probe.py --dir shots/route_0928 --every 8
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

from core import capture
from core import hud

MOVE_KEYS = ("W", "A", "S", "D", "SHIFT", "SPACE")


def load_manifest(d):
    rows = []
    p = os.path.join(d, "manifest.jsonl")
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_keys(d):
    rows = []
    p = os.path.join(d, "keys.jsonl")
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    rows.sort(key=lambda r: r["t"])
    return rows


def make_moving(keys):
    """返回 moving(t) -> bool：用事件流重建任意时刻按住的方向键集合。"""
    times = [r["t"] for r in keys]
    # 预扫：对每个事件时间点算出当时按住的集合
    held = set()
    snapshots = []          # (t, frozenset)
    for r in keys:
        k = r["key"].upper()
        if r["state"] == "down":
            held.add(k)
        elif r["state"] == "up":
            held.discard(k)
        snapshots.append((r["t"], frozenset(held)))
    import bisect

    def moving(t):
        i = bisect.bisect_right(times, t) - 1
        if i < 0:
            return False
        return bool(snapshots[i][1] & set(MOVE_KEYS))
    return moving


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="shots/route_0928")
    ap.add_argument("--every", type=int, default=8, help="每 N 帧取一帧（默认 8）")
    ap.add_argument("--no-swap", action="store_true",
                    help="不要做 to_true()（若帧已是真彩）")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = args.dir if os.path.isabs(args.dir) else os.path.join(root, args.dir)

    man = load_manifest(d)
    keys = load_keys(d)
    moving = make_moving(keys)
    print("manifest %d 帧｜keys %d 条｜t 范围 [%.1f, %.1f]"
          % (len(man), len(keys), man[0]["t"], man[-1]["t"]))
    print("to_true(): %s" % ("关闭" if args.no_swap else "开启（route_0928 录于通道修复前）"))

    reader = hud.ItemSlotReader()
    rows = []
    n = 0
    for r in man:
        n += 1
        if n % args.every:
            continue
        fp = os.path.join(d, r["file"])
        if not os.path.exists(fp):
            continue
        img = cv2.imdecode(np.fromfile(fp, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        if not args.no_swap:
            img = capture.to_true(img)
        st = reader.read(img)
        bars = st["bars"]
        ymax = max(bars[k]["yellow_px"] for k in ("1", "2", "3"))
        bmax = max(bars[k]["blue_px"] for k in ("1", "2", "3"))
        act = bool(st["sniff"]["active"])
        rows.append({"t": r["t"], "mv": moving(r["t"]), "y": ymax, "b": bmax, "act": act})

    mv = [r for r in rows if r["mv"]]
    idl = [r for r in rows if not r["mv"]]
    print("\n采样 %d 帧：移动 %d / 静止 %d" % (len(rows), len(mv), len(idl)))

    def stat(g, name):
        if not g:
            print("  %-6s 无样本" % name)
            return
        ys = np.array([r["y"] for r in g], dtype=float)
        bs = np.array([r["b"] for r in g], dtype=float)
        acts = sum(r["act"] for r in g)
        print("  %-6s n=%4d｜黄px 中位 %6.1f  P90 %6.1f  max %6d｜蓝px 中位 %6.1f｜"
              "判 active 的帧 %d（%.1f%%）"
              % (name, len(g), np.median(ys), np.percentile(ys, 90), int(ys.max()),
                 np.median(bs), acts, 100.0 * acts / len(g)))

    stat(rows, "全部")
    stat(mv, "移动")
    stat(idl, "静止")

    # 黄像素直方图（两组的形状差异）
    print("\n黄px 分档占比（行=档，列=移动/静止）:")
    bins = [0, 20, 40, 60, 100, 1 << 30]
    labels = ["0-19", "20-39", "40-59", "60-99", ">=100"]
    for i in range(len(bins) - 1):
        lo, hi = bins[i], bins[i + 1]
        fm = sum(1 for r in mv if lo <= r["y"] < hi)
        fi = sum(1 for r in idl if lo <= r["y"] < hi)
        print("  %-7s 移动 %5.1f%%   静止 %5.1f%%"
              % (labels[i], 100.0 * fm / max(1, len(mv)), 100.0 * fi / max(1, len(idl))))

    print("\n阈值 ITEM_BAR_MIN_PX=%d（黄≥它 → 判 active）" % hud.ITEM_BAR_MIN_PX)
    over_m = [r for r in mv if r["y"] >= hud.ITEM_BAR_MIN_PX]
    over_i = [r for r in idl if r["y"] >= hud.ITEM_BAR_MIN_PX]
    print("  移动组越阈 %d/%d = %.1f%%｜静止组越阈 %d/%d = %.1f%%"
          % (len(over_m), len(mv), 100.0 * len(over_m) / max(1, len(mv)),
             len(over_i), len(idl), 100.0 * len(over_i) / max(1, len(idl))))
    if over_m:
        print("  移动组越阈样例(t, 黄px, 蓝px):",
              [(round(r["t"], 1), r["y"], r["b"]) for r in over_m[:10]])


if __name__ == "__main__":
    main()
