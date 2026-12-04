# -*- coding: utf-8 -*-
"""所有「会按键」的扫描探针共用的**安全闸**：不在局内就一个键都不发。

为什么必须抽成公共模块（2026-10-01 真机事故）：
    我先在 `tools/scan_probe.py` 里加了这道闸，接着为了赶进度连写了
    `scan_ui_diff.py` / `scan_result_probe.py` / `scan_ui_probe.py` /
    `scan_fulltext_probe.py` / `scan_timeline_probe.py` —— **全都没加**。
    结果主人打完一局回到大厅时，`scan_timeline_probe.py` 在**大厅**按了 3 轮 Q，
    那 3 轮数据全废（读到的「厄运之女 / 新手 / 智者」都是大厅 UI）。
    **教训：安全闸不能"每个脚本自己记得加" —— 那是必然漏的，要抽成一处。**

用法（3 行）：
    from scan_guard import require_in_raid
    if not require_in_raid(cap, force=args.force, wait=args.wait_entry,
                           log=print):
        return 2

设计取舍：
    · 判据用 `hud.UiModeReader`（全屏 OCR，≈1~4s）—— 它读「开始推演 / 准备倒计时 /
      探索目标」，是现成的、已标定过的"我在哪"真判据，不另造轮子。
    · **只认 `in_raid`**。`prepare`（整备房间）也**不算**：那里 Q 的语义没验证过。
    · 失败方向是**安全**的：误判 → 不发键（只是白跑一次），不会误按。
"""
from __future__ import annotations

import time


def in_raid(cap):
    """读一次界面模式，返回 (mode, detail)。"""
    from core import hud
    r = hud.UiModeReader().read(cap.grab())
    return r["mode"], r


def require_in_raid(cap, force=False, wait=0.0, log=print):
    """确认在局内。返回 True 才可以按键。

    force=True  → 跳过检查（明确知情时才用）
    wait>0      → 不在局内时轮询等待，最多等这么久（供"你先手动进局"的场景）
    """
    mode, r = in_raid(cap)
    if mode == "in_raid":
        log(f"界面: in_raid ｜ 命中 {[k for k, v in r['hit'].items() if v]}")
        return True
    if force:
        log(f"界面: {mode}（--force 跳过检查，后果自负）")
        return True
    if wait > 0:
        t0 = time.perf_counter()
        log(f"界面: {mode} → 还没进局，最多等 {wait:.0f}s…")
        while time.perf_counter() - t0 < wait and mode != "in_raid":
            time.sleep(2.0)
            mode, r = in_raid(cap)
            log(f"  [{time.perf_counter()-t0:6.1f}s] 界面: {mode}")
    if mode != "in_raid":
        log(f"⛔ 当前界面 `{mode}` ≠ 局内 → **一个键都不发**"
            f"（Q 在大厅/整备房间的语义未验证）。进局后重跑，或加 --force。")
        return False
    log(f"界面: in_raid ｜ 命中 {[k for k, v in r['hit'].items() if v]}")
    return True


def add_guard_args(ap):
    """给 argparse 加统一的 `--force` / `--wait-entry` 两个开关。"""
    ap.add_argument("--force", action="store_true",
                    help="跳过「确认在局内」检查（默认检查；大厅按 Q 的语义未验证）")
    ap.add_argument("--wait-entry", type=float, default=0.0,
                    help="不在局内时最多等多少秒（轮询直到判为 in_raid）")
    return ap
