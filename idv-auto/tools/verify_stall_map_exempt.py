# -*- coding: utf-8 -*-
"""离线验证：**地图开着时看门狗被豁免**（真因 A 的修复）。

════════════════════════════════════════════════════════════════
背景（真机实锤 `logs/run_viewfix4.log` 第 7 局）
════════════════════════════════════════════════════════════════
看门狗量**全屏帧差**，而**地图是全覆盖层** + 室内路线**跨拍保持地图开着**
⇒ 全览视图固定不滚，角色走动时只有玩家标记动几像素
⇒ 帧差 0.00~0.05 < th_frac=0.060 ⇒ **必然误判僵死**（该局 16 次全是这个）
⇒ 每次误判就转身 90°/180° + 盲走，把角色带偏（余距 62→327px）。

本脚本钉三件事：
  ① 地图**开着** + 画面连续不动 ⇒ `stall_step` **不自救**（返回 False），
     且看门狗阶梯被清（`exempt()` 而非 `reset()`，`fires` 保留）；
  ② 地图**关着** + 画面连续不动 ⇒ **照旧自救**（真卡死不能漏，D006 语义保住）；
  ③ 地图闸**读不出来**（None）⇒ **照旧自救**（"不知道"≠"不适用"）；
  ④ 开关 `STALL["exempt_when_map_open"]=False` ⇒ 一个字节不变（可回退）。

用法：工作区 Python tools/verify_stall_map_exempt.py
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import numpy as np

import config
from core import hud, watchdog as wdmod
from tasks import states as st

FAILS = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  -- %s" % detail) if detail else ""))
    if not cond:
        FAILS.append(name)


class _Motion:
    def __init__(self):
        self.moves, self.turns, self.stops = [], [], 0

    def move(self, **kw):
        self.moves.append(kw)
        return True

    def turn(self, px):
        self.turns.append(px)
        return True

    def turn_deg(self, deg):
        self.turns.append(("deg", deg))
        return True

    def stop(self):
        self.stops += 1


class _Percept:
    guide = None
    radar = {}
    eye = {"found": False}
    arrow = {"found": False}
    prep = {"prep": False, "raid": True, "texts": []}
    settle = {"found": False}

    def summary(self):
        return "stub"


class _Ctx:
    """最小 ctx：让 `stall_step` 能跑，且 `nav.map_is_open` 可由测试指定。"""

    def __init__(self, frame, map_state, motion):
        self.frame = frame
        self.motion = motion
        self._map_state = map_state        # True / False / None
        self.grabs = 0
        self.logs = []
        self.strict = False
        self.intents = []
        # `act()` 走守护层：`q.can_act()` 返回 (ok, why)。放行即可。
        self.quota = types.SimpleNamespace(
            stage="short",
            can_act=lambda: (True, ""),
        )

    def grab(self):
        self.grabs += 1

    def log(self, m):
        self.logs.append(m)

    def record_intent(self, *a, **k):
        self.intents.append((a, k))

    def perceive(self):
        return _Percept()


def make_wd():
    """真看门狗，参数调快（dead_sec 小）以便离线快速触发。"""
    return wdmod.StallWatchdog(dead_sec=0.5, th_frac=0.06, diff_px=40.0,
                               cool_sec=0.1, clear_sec=5.0, max_level=3,
                               lock_level=2)


def prime(w, img, t0=0.0, n=4, step=0.25):
    """喂同一帧 n 次（画面一直不动），直到看门狗要触发（返回触发等级列表）。"""
    got = []
    for i in range(n):
        v = w.tick(img, t0 + i * step)
        if v:
            got.append(v)
    return got


def patch_map_is_open(state):
    """把 `core.nav.map_is_open` 打桩成固定三态。"""
    from core import nav as _navmod
    orig = getattr(_navmod, "map_is_open", None)
    _navmod.map_is_open = lambda ctx: state
    return orig


def restore(orig):
    from core import nav as _navmod
    if orig is None:
        try:
            del _navmod.map_is_open
        except Exception:
            pass
    else:
        _navmod.map_is_open = orig


def run_case(state, *, switch=True, label=""):
    """跑一条：画面连续不动 N 拍，返回 (是否自救过, 看门狗, ctx, 状态实例)。"""
    img = np.zeros((48, 64, 3), np.uint8)
    mo = _Motion()
    ctx = _Ctx(img, state, mo)
    w = make_wd()
    ctx.stall = w
    s = st.Explore()
    s._prep_hold = False           # 跳过"整备房间原地等"分支（那是另一条豁免路径）
    s._map_exempt_said = False
    printed = []

    # 打桩：让 `_prep_hold` 判定不成立、别被别的分支截走
    s._prep_hold = False
    orig_sw = config.STALL.get("exempt_when_map_open")
    orig = patch_map_is_open(state)
    config.STALL["exempt_when_map_open"] = switch
    try:
        handled = []
        for i in range(6):
            r = s.stall_step(ctx, 1.0 + i * 0.3)     # ★ 直接测 stall_step，绕开 Explore 分支
            handled.append(r)
            if r:
                break
        return handled, w, ctx, mo
    finally:
        config.STALL["exempt_when_map_open"] = orig_sw
        restore(orig)


def main():
    print("=" * 62)
    print("地图开着 ⇒ 看门狗豁免：离线验证")
    print("  config.STALL['exempt_when_map_open'] = %r"
          % (config.STALL.get("exempt_when_map_open"),))
    print("=" * 62)

    # ---------- ① 地图开着 → 豁免 ----------
    print()
    print("① 地图**开着** + 画面连续不动 ⇒ 不该自救（真机误判现场）")
    handled, w, ctx, mo = run_case(True)
    check("地图开着：stall_step 全程返回 False（零自救）", not any(handled),
          f"handled={handled}")
    check("地图开着：看门狗阶梯被清（没有堆到 lock_level ⇒ 不会锁死前进）",
          w.level == 0 and not w.push_locked, f"level={w.level} locked={w.push_locked}")
    check("地图开着：发过一条解释日志（不是静默）",
          any("地图开着" in m for m in ctx.logs), f"logs={ctx.logs[:2]}")
    check("地图开着：一个自救动作都没发（关键！）",
          not mo.moves and not mo.turns, f"moves={mo.moves} turns={mo.turns}")

    # ---------- ② 地图关着 → 照旧自救 ----------
    print()
    print("② 地图**关着** + 画面连续不动 ⇒ **照旧自救**（真卡死不能漏）")
    handled2, w2, ctx2, mo2 = run_case(False)
    check("地图关着：真的触发了自救（返回 True）", any(handled2),
          f"handled={handled2}")
    check("地图关着：发了动作（退开/转向）", bool(mo2.moves or mo2.turns),
          f"moves={mo2.moves} turns={mo2.turns}")

    # ---------- ③ 闸读不出来（None）→ 照旧自救 ----------
    print()
    print("③ 地图闸**读不出来**（None）⇒ 照旧自救（'不知道' ≠ '不适用'）")
    handled3, w3, ctx3, mo3 = run_case(None)
    check("闸 None：真的触发了自救（宁可误判也别漏真卡死）", any(handled3),
          f"handled={handled3}")

    # ---------- ④ 开关关掉 → 一个字节不变 ----------
    print()
    print("④ 可回退：exempt_when_map_open=False ⇒ 旧行为（地图开着也照旧自救）")
    handled4, w4, ctx4, mo4 = run_case(True, switch=False)
    check("开关关掉：地图开着**也**触发自救（旧行为，D006）", any(handled4),
          f"handled={handled4}")

    # ---------- ⑤ 豁免用 exempt 而非 reset ----------
    print()
    print("⑤ 豁免必须用 `exempt()`（清阶梯但**保留** fires 观测计数），不是 `reset()`")
    img = np.zeros((48, 64, 3), np.uint8)
    w5 = make_wd()
    # 先让它真触发 2 次（堆到 lock_level=2）
    for i in range(6):
        if w5.tick(img, i * 0.3):
            pass
    fires_before = getattr(w5, "fires", None)
    w5.exempt()
    check("exempt 保留 fires（复盘要用的累计量不被抹掉）",
          getattr(w5, "fires", None) == fires_before and fires_before,
          f"before={fires_before} after={getattr(w5, 'fires', None)}")
    w5b = make_wd()
    for i in range(6):
        w5b.tick(img, i * 0.3)
    w5b.reset()
    check("对照：reset() 会把 fires 抹成 0（所以豁免不能用 reset）",
          getattr(w5b, "fires", 0) == 0, f"fires={getattr(w5b, 'fires', None)}")

    print()
    print("=" * 62)
    if FAILS:
        print("失败 %d 项：%s" % (len(FAILS), FAILS))
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
