# -*- coding: utf-8 -*-
"""端到端验收：用**真机 4 帧**驱动真实 `indoor_route.tick`，看它到底点不点按钮。

════════════════════════════════════════════════════════════════
为什么要这个脚本（离线断言钉不住的东西）
════════════════════════════════════════════════════════════════
`tools/probe_viewfix4.py` 已真机证实：
  · 开图首拍 `view()=myloc`（area=502）—— 与 `logs/calib_20261002` 205 帧同值；
  · 点图标 (1656,975) ⇒ 一次切成 fullview（修复有效）；
  · 但从全览切回「我的位置」后 `view()` **假阳报 fullview**（area=87）。

**`view()` 读数** ≠ **`tick` 行为**。本脚本把两者接起来，回答：

  ★ 真实读数序列喂进 `tick`，它**第几拍会点按钮**？会不会被假阳骗过去？

════════════════════════════════════════════════════════════════
两个场景（脚本都会跑，结果对照着看）
════════════════════════════════════════════════════════════════
场景 A（**正常路径**，开图首拍 myloc）
    帧序 01(myloc,502) → 02(fullview,81) → 02 → 02
    期望：第 1 拍发**一次**点击 (1656,975) 并占用本拍；之后因 view==expect 不再点。

场景 B（**假阳风险**，首拍就是被继承缩放的 myloc）
    帧序 03(实为 myloc 但 view()=fullview) → 03 → 03
    期望：**一次都不点**（`view == expect_view` ⇒ 不触发），
          然后拿 (1086,539) 当玩家坐标去走**全览口径**的路点
          ⇒ 跨坐标系、走位乱、**且日志不报错**。这就是本班要钉的风险。

用法：工作区 Python tools/simulate_viewfix4.py
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

import config
from core import hud, indoor_route as ir
from core import nav as _nav

DIR = os.path.join(config.LOG_DIR, "viewfix4")
EXPECT = config.INDOOR_ROUTE["expect_view"]
BTN = tuple(config.MAP_UI["fullview"])


def load(tag):
    p = os.path.join(DIR, "%s.png" % tag)
    if not os.path.exists(p):
        return None
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


class Ctx:
    """最小 ctx 桩：让 `tick` 能走到视图段。`frame` 随"拍"变化。"""

    def __init__(self, frames, taps):
        self.motion = types.SimpleNamespace(move=lambda **k: None)
        self.inp = types.SimpleNamespace(tap=lambda x, y: taps.append((x, y)))
        self.frame = frames[0]
        self._frames = frames
        self._i = 0
        self.route_min_clear = 12
        self.grabs = 0

    def grab(self):
        self.grabs += 1

    def perceive(self):
        return {"guide": None, "radar": {}}

    def advance(self):
        self._i = min(self._i + 1, len(self._frames) - 1)
        self.frame = self._frames[self._i]

    def log(self, m):
        pass


def run(tag, frames, ticks):
    print("─" * 62)
    print("场景 %s" % tag)
    taps = []
    logs = []
    r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": EXPECT,
                            "view_switch": True, "view_switch_wait": 0.0,
                            "calib": False},
                       log=logs.append)
    r._map_open = True                    # 地图已开（跳过 open_map 分支）
    ctx = Ctx(frames, taps)
    ctx.log = logs.append

    def act(c, label, ready, fn, *a):
        assert ready, "切视图动作必须过 READY 闸"
        fn(*a)

    rd = hud.MapReader()
    old = getattr(_nav, "_READER", None)
    _nav._READER = rd
    try:
        for i in range(ticks):
            v = rd.view(ctx.frame)
            held = r.tick(ctx, now=float(i), act=act)
            print("  第 %d 拍: frame_view=%-9s tick占用=%-5s taps累计=%d"
                  % (i + 1, v, held, len(taps)))
            ctx.advance()
    finally:
        if old is None:
            del _nav._READER
        else:
            _nav._READER = old

    print("  → 总点击 %d 次: %s" % (len(taps), taps))
    return taps, logs


def main():
    print("=" * 62)
    print("真机帧驱动 indoor_route.tick 端到端验收")
    print("  expect_view = %s   期望点击落点 = %s" % (EXPECT, BTN))
    print("=" * 62)

    f01 = load("01_initial")
    f02 = load("02_tap_fullview")
    f03 = load("03_tap_mylocation")
    if f01 is None or f02 is None or f03 is None:
        print("!! 缺真机帧 —— 先跑 tools/probe_viewfix4.py --tap")
        return 1

    print()
    print("【场景 A】正常路径：开图首拍 myloc → 应点一次「全览」")
    tapsA, _ = run("A（正常）", [f01, f02, f02, f02], 4)
    okA = tapsA == [BTN]
    print("  验收: %s" % ("✅ 第 1 拍恰好点一次 %s" % (BTN,)
                        if okA else "❌ 期望 [%s]，实得 %s" % (BTN, tapsA)))

    print()
    print("【场景 B】假阳风险：首拍实为 myloc 但 view() 报 fullview")
    print("        （模拟「从全览切回我的位置、缩放被继承」后的状态）")
    tapsB, logsB = run("B（假阳）", [f03, f03, f03], 3)
    okB = tapsB == []
    print("  验收: %s" % ("⚠️ 一次都没点 —— 假阳确实会让修复被**静默跳过**"
                        if okB else "（意外：假阳下居然点了 %s）" % (tapsB,)))
    if okB:
        hit = [m for m in logsB if "视图" in m or "全览" in m]
        print("  日志里关于视图的条目: %s" % (hit or "（无 ⇒ 完全静默，这是最坏的）"))

    print()
    print("=" * 62)
    print("结论")
    print("  · 场景 A %s ⇒ D 班「自动切全览」修复在真实读数下**会触发**" % ("通过" if okA else "失败"))
    print("  · 场景 B %s ⇒ `view()` 假阳时修复被**静默绕过**（本班已记账，未改判据）"
          % ("复现" if okB else "未复现"))
    print("=" * 62)
    return 0 if okA else 2


if __name__ == "__main__":
    sys.exit(main())
