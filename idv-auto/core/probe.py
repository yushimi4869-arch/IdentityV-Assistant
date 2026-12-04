# -*- coding: utf-8 -*-
"""主动探针：那些"看"不出来、只能"试"出来的状态。

目前只有一个：**鼠标模式**。

为什么必须"试"：
    MuMu 的鼠标指针是 **Windows 窗口层的光标**（宿主绘制），
    **不渲染进 guest 帧**，而 IPC 抓的正是 guest 帧
    → 画面里根本没有指针，任何"找指针"的视觉方案都是死路。
    （已实测：拿"无鼠标/有鼠标"两张样本做全屏白色结构比对，候选数 **0**。）

为什么这件事很重要：
    只有在**无鼠标模式**下，IPC 触摸点击才等于"鼠标左键"→ 才等于游戏内攻击。
    在有鼠标模式点击**什么都不发生**（且不报错）——
    状态机会以为自己打了怪，实际站着发呆。这是最危险的一类失败：**静默失效**。
"""
import time

import numpy as np
import cv2

# 判据阈值（实测分野见下），空档两侧余量都很大
ATTACK_PEAK_MIN = 0.03     # B 段峰值变化占比下限
ATTACK_RATIO_MIN = 2.5     # B 段峰值 / A 段峰值 的比值下限
PROBE_HOLD_MS = 60         # 探测点击的按住时长（与真实攻击一致）


def _burst(cap, n, tmax):
    """连抓 n 帧。**必须 copy**：IPC 复用同一块 buffer，不复制会全成最后一帧。"""
    out, t0 = [], time.perf_counter()
    while len(out) < n and (time.perf_counter() - t0) < tmax:
        f = cap.grab()
        if f is not None:
            out.append(f.copy())
    return out


def _median(frames):
    return np.median(np.stack([f.astype(np.float32) for f in frames]),
                     axis=0).astype(np.uint8)


def _curve(frames, base):
    return np.array([float((cv2.absdiff(f, base).max(axis=2) > 30).mean())
                     for f in frames])


def probe_mouse_mode(cap, inp, x=960, y=450, n=20, log=None):
    """探测当前是不是「无鼠标模式」（= 点击能不能触发攻击）。

    用法（**每局开始前探一次就够，不要每帧探**）：
        mode = probe_mouse_mode(cap, inp)
        if mode != "nomouse": 拒绝执行攻击类动作

    返回 'nomouse' | 'withmouse' | 'unknown'

    实测分野（2026-09-27，同机同场景）：
        无鼠标模式：点击触发攻击 → B 峰值 **8.07~9.19%**，A 峰值 0.88%   → B/A = 10.4
        有鼠标模式：点击无效     → B 峰值 **0.98~1.25%**，A 峰值 0.75~0.88% → B/A = 1.2~1.6

    ⚠️ **代价**：无鼠标模式下这次探测会**真的挥一刀**（无害，但要知道）。
    ⚠️ 探测点默认取屏幕中央 (960,450) —— 避开底部技能栏与右侧 UI。
        若那里正好有 UI（例如地图开着），结果会变成 unknown。
    """
    def say(m):
        if log:
            log(m)

    fa = _burst(cap, n, 2.0)
    if len(fa) < 5:
        say("[probe] 采帧不足，无法探测鼠标模式")
        return "unknown"
    base0 = _median(fa[:5])
    ca = _curve(fa, base0)

    base1 = _median(fa[-5:])           # ★ 用 A 段末尾做 B 段基线，抵消场景漂移
    inp.tap(x, y, hold_ms=PROBE_HOLD_MS, human=False)
    fb = _burst(cap, n, 2.0)
    cb = _curve(fb, base1)

    a_max = float(ca.max()) if len(ca) else 0.0
    b_max = float(cb.max()) if len(cb) else 0.0
    ratio = b_max / max(a_max, 1e-9)
    say(f"[probe] 鼠标模式探测: A峰值={a_max * 100:.2f}%  B峰值={b_max * 100:.2f}%  "
        f"比={ratio:.2f}")

    if b_max >= ATTACK_PEAK_MIN and ratio >= ATTACK_RATIO_MIN:
        say("[probe] → **无鼠标模式** ✔ 点击=攻击，触摸操作正常")
        return "nomouse"
    say("[probe] → **有鼠标模式**（或点击未生效）✗ 攻击类动作会静默失效")
    say("[probe]    请到 MuMu 窗口按 `/~ 键切到无鼠标模式（IPC 切不了这个）")
    return "withmouse"
