# -*- coding: utf-8 -*-
"""**离线推演**：室内路线的尺度/推进逻辑是否自洽（不碰真机）。

为什么必须离线（2026-10-02 教训）：我连跑 5 局真机、每局发现一层新问题
（尺度不匹配 → 前瞻 → 卡死判据…），**每局 15 分钟**。
而这些问题**本可以在样本上先算清楚** —— 这正是项目铁律
「**拿到样本前不许凭猜写判据**」要防的事。

本脚本在**主人样本的室内地图帧**上，用真实资产做三件事：
 ① 量「路点间距 vs 每步脉冲位移」的比值 ⇒ 判断是否需要前瞻（pure pursuit）
 ② 用 `MapWalker.plan` 在真实路点序列上算"按键序列"，看**方向是否反复横跳**
    （横跳 = 一步跨过目标 = 振荡的离线指纹）
 ③ 量 `arrive_px` 相对路点间距是否过大（过大 ⇒ 一次"到位"跨多个点）
"""
import glob
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud, indoormap as im, indoor_route as ir
from core.node_nav import MapWalker, resolve_vectors

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
SAMPLE = os.path.join(ROOT, "随机箱子位置样本&总路线指引样本", "路线指引原图&随机箱子样本1.png")


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


wps = ir.load_waypoints()
gaps = [math.dist(wps[i], wps[i + 1]) for i in range(len(wps) - 1)]
gaps_sorted = sorted(gaps)
print("== ① 路线几何 ==")
print(f"  点数 {len(wps)} ｜ 间距 中位 {gaps_sorted[len(gaps)//2]:.1f} "
      f"最小 {min(gaps):.1f} 最大 {max(gaps):.1f} ｜ 总长 {sum(gaps):.0f}px")

# 每步脉冲位移：EntryNode 真机实测 39px/步（面板尺度，室外全览）
STEP_PX = 39.0
ratio = STEP_PX / (sum(gaps) / len(gaps))
print(f"  每步脉冲 {STEP_PX:.0f}px ÷ 平均点距 {sum(gaps)/len(gaps):.1f}px = "
      f"**{ratio:.1f} 个点/步** ⇒ {'★ 必须前瞻，否则一步跨过目标（振荡）' if ratio > 0.5 else '逐点走可行'}")

print("\n== ② 用真实路点序列推演『按键横跳』（振荡的离线指纹）==")
for lookahead in (1, 4):
    w = MapWalker()
    seq = []
    # 模拟：从第 0 点出发，每"步"按 plan 走 STEP_PX（沿该方向），推进 idx
    px, py = wps[0]
    idx = 0
    flips = 0
    prev_keys = None
    steps = 0
    while idx < len(wps) - 1 and steps < 400:
        tgt_i = min(idx + lookahead - 1, len(wps) - 1)
        tx, ty = wps[tgt_i]
        ex, ey = tx - px, ty - py
        keys = tuple(w.plan(ex, ey, 9.0))
        if prev_keys is not None and keys and prev_keys and keys != prev_keys:
            # 只看"反向"（w↔s / a↔d）算横跳
            if (("w" in prev_keys) != ("w" in keys)) or \
               (("a" in prev_keys) != ("a" in keys)):
                flips += 1
        prev_keys = keys or prev_keys
        if not keys:
            idx += 1
            continue
        # 沿方向走一步
        dx = (1 if "d" in keys else 0) - (1 if "a" in keys else 0)
        dy = (1 if "s" in keys else 0) - (1 if "w" in keys else 0)
        norm = math.hypot(dx, dy) or 1
        px += dx / norm * STEP_PX
        py += dy / norm * STEP_PX
        steps += 1
        # 推进 idx：走过当前点就前进
        while idx < len(wps) - 1 and \
                math.dist((px, py), wps[idx]) < math.dist((px, py), wps[idx + 1]):
            idx += 1
    print(f"  lookahead={lookahead}: 走 {steps} 步到终点 ｜ **方向反转 {flips} 次**"
          f"（越少越好）")

print("\n== ③ arrive_px 相对点距 ==")
for ap in (55, 25, 10):
    span = ap / (sum(gaps) / len(gaps))
    print(f"  arrive_px={ap:>3} ⇒ 一次'到位'跨越 **{span:.1f} 个点**"
          f"{'  ← 过大，会连推/跳点' if span > 1.0 else ''}")
