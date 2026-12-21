# -*- coding: utf-8 -*-
"""`open_map_failed` 专用恢复链契约测试（2026-12-13 P0，D006 可回退）。

事故现场：`2026-12-13.jsonl` 11:12:43~45，当日 63 局 57 成 6 败**全部**是
「按 G 开不出图 → 只按次数退避 → 醒来同姿势再失败 → 40px 带内打转 → 背包 0 → 判迷失」。

这里守四件事：
  1. 三次失败**分级**处置：清 UI / 换开图方式 / 降级盲走，且日志能一眼看出当前打到第几级；
  2. 盲走有**上限**，用完只退避，绝不无限自己挪窝；
  3. 盲走前**必须**确认地图已关（全览图上按 WASD 会把镜头拖飞）；
  4. 开关关掉 ⇒ 逐字节旧行为（streak 不动、不发任何动作）。

断言方式：用假 ctx/act 记录 `act()` 被调用的次数与参数，不接真实输入。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.global_route as GR  # noqa: E402
import core.node_nav as nn  # noqa: E402


class _Recorder:
    """假 act：只记账，不真发输入。"""

    def __init__(self):
        self.calls = []

    def __call__(self, ctx, label, gate, fn, *args, **kwargs):
        self.calls.append({"label": label, "gate": gate, "fn": fn,
                           "args": args, "kwargs": kwargs})
        return True

    def labels(self):
        return [c["label"] for c in self.calls]


def _make_nav(cfg=None, *, map_open=False):
    """构造一个能跑恢复链的最小 GlobalNavigator。"""
    base = {
        "calib_min_px": 6.0,
        "calib_walk_fallback_min_px": 5.5,
        "open_map_recovery_enabled": True,
        "open_map_recovery_clear_ui_enabled": True,
        "open_map_recovery_alt_method_enabled": True,
        "open_map_recovery_blind_walk_enabled": True,
        "open_map_recovery_guard_sec": 0.0,   # 测试里别真睡
        "open_map_recovery_alt_turn_deg": 25.0,
        "open_map_recovery_alt_hold_ms": 180,
        "open_map_recovery_blind_sec": 0.85,
        "open_map_recovery_blind_steps": 3,
        # 退避分支还会摸这个开关（真实实例由 __init__ 注入）
        "approx_prior_reset_on_cooldown_enabled": False,
    }
    if cfg:
        base.update(cfg)
    nav = GR.GlobalRouteController.__new__(GR.GlobalRouteController)
    # 只装恢复链用到的字段，避免跑整套 __init__
    for k, v in base.items():
        setattr(nav, k, v)
    nav.log = None
    nav._open_map_fail_streak = 0
    nav._open_map_blind_used = 0
    nav._map_open = bool(map_open)
    nav._needs_reopen = False
    nav._opened_at = 0.0
    nav._need_goal = False
    nav._target_t0 = 0.0
    nav._open_map_blind_key = lambda: ["w", "d", "s", "a"][
        int(nav._open_map_blind_used) % 4]
    nav._recovery_esc_key = lambda: "escape"
    nav._close_map = lambda ctx, act: True
    nav.mark_camera_turned = lambda tag: None
    nav.clock = lambda: 0.0
    nav.cursor_safe_xy = (960, 500)
    # 状态机常量（真实类里是模块级/实例级）
    nav.phase = getattr(GR, "NAV_OPEN", "NAV_OPEN")
    return nav


def _fake_ctx():
    ctx = mock.MagicMock(name="ctx")
    ctx.inp.key_tap = mock.MagicMock(name="key_tap")
    ctx.inp.tap = mock.MagicMock(name="tap")
    return ctx


class OpenMapRecoveryTests(unittest.TestCase):
    """分级恢复链 + 盲走上限 + 开关回退。"""

    def test_streak_increments_per_failure(self):
        nav = _make_nav()
        act = _Recorder()
        ctx = _fake_ctx()
        for _ in range(3):
            nav._open_map_recovery(ctx, 0.0, act, {})
        self.assertEqual(nav._open_map_fail_streak, 3)

    def test_non_open_map_reason_resets_streak(self):
        """别的定位错误说明 G 有效 ⇒ 连续计数作废（`_after_locate_failure` 里）。"""
        nav = _make_nav()
        nav._open_map_fail_streak = 4
        nav.fail_counts = {"locate": 1}
        nav.phase = "NAV_OPEN"
        nav._fallback_until = 0.0
        nav.locate_fallback_sec = 6.0
        nav._locate_cooldown_streak = 0
        nav._screen_fallback_count = 0
        nav._open_map_recovery = mock.MagicMock()
        nav._after_locate_failure(0.0, "locate_failed",
                                 ctx=_fake_ctx(), act=_Recorder(), ready={})
        self.assertEqual(nav._open_map_fail_streak, 0,
                         "非 open_map_failed 必须清零连续计数")
        nav._open_map_recovery.assert_not_called()

    def test_first_failure_clears_ui_with_blank_tap(self):
        nav = _make_nav()
        act = _Recorder()
        done = nav._open_map_recovery(_fake_ctx(), 0.0, act, {})
        self.assertIn("blank_tap", done)
        self.assertTrue(any("清 UI" in s for s in act.labels()),
                        "第 1 次必须是清 UI（点空白）")

    def test_first_failure_esc_when_map_never_closes(self):
        """闭环关不掉 ⇒ 补一次 esc（残留界面最常见出口）。"""
        nav = _make_nav(map_open=True)
        nav._close_map = lambda ctx, act: False
        act = _Recorder()
        done = nav._open_map_recovery(_fake_ctx(), 0.0, act, {})
        self.assertEqual(done.get("esc"), "escape")
        self.assertTrue(any("清 UI 按" in s for s in act.labels()))

    def test_second_failure_turns_then_holds_key(self):
        nav = _make_nav()
        nav._open_map_fail_streak = 1
        act = _Recorder()
        done = nav._open_map_recovery(_fake_ctx(), 0.0, act, {})
        self.assertEqual(done.get("alt_hold"), 180)
        labels = act.labels()
        self.assertTrue(any("预转镜头" in s for s in labels), "第 2 次要先转镜头")
        self.assertTrue(any("长按开图" in s for s in labels), "第 2 次要改长按")

    def test_third_failure_degrades_to_blind_walk(self):
        nav = _make_nav()
        nav._open_map_fail_streak = 2
        act = _Recorder()
        done = nav._open_map_recovery(_fake_ctx(), 0.0, act, {"motion": False})
        self.assertIn(done.get("blind"), ("w", "d", "s", "a"))
        self.assertEqual(nav._open_map_blind_used, 1)
        self.assertTrue(any("降级盲走" in s for s in act.labels()),
                        "第 3 次必须走降级盲走，并在日志里写明")

    def test_blind_walk_budget_is_bounded(self):
        """盲走步数用完 ⇒ 只打日志，不再自己挪窝（不许无限跑）。"""
        nav = _make_nav()
        nav._open_map_fail_streak = 2
        act = _Recorder()
        for _ in range(5):
            nav._open_map_recovery(_fake_ctx(), 0.0, act, {"motion": False})
        self.assertEqual(nav._open_map_blind_used, 3, "盲走上限 = blind_steps")
        self.assertEqual(len(act.calls), 3, "用完预算后不应再发动作")

    def test_blind_walk_refuses_when_map_cannot_close(self):
        """图关不掉时**跳过**盲走（绝不在全览图上按 WASD 拖镜头）。"""
        nav = _make_nav(map_open=True)
        nav._close_map = lambda ctx, act: False
        nav._open_map_fail_streak = 2
        act = _Recorder()
        done = nav._open_map_recovery(_fake_ctx(), 0.0, act, {})
        self.assertEqual(done, {})
        self.assertEqual(nav._open_map_blind_used, 0)
        self.assertFalse(any("盲走" in s and "跳过" not in s
                             for s in act.labels()))

    def test_switch_off_restores_old_behavior(self):
        """`open_map_recovery_enabled=False` ⇒ 不发任何动作、不动 streak。"""
        nav = _make_nav({"open_map_recovery_enabled": False})
        nav.fail_counts = {"locate": 1}
        nav.phase = "NAV_OPEN"
        nav._fallback_until = 0.0
        nav.locate_fallback_sec = 6.0
        nav._locate_cooldown_streak = 0
        nav._screen_fallback_count = 0
        act = _Recorder()
        nav._after_locate_failure(0.0, "open_map_failed",
                                  ctx=_fake_ctx(), act=act, ready={})
        self.assertEqual(nav._open_map_fail_streak, 0)
        self.assertEqual(act.calls, [], "开关关掉时不得发任何输入")

    def test_generic_backoff_still_runs(self):
        """恢复链不替代通用退避：3 次后照旧进 FALLBACK_COOLDOWN。"""
        nav = _make_nav()
        nav.fail_counts = {"locate": 3}
        nav.phase = "NAV_OPEN"
        nav._fallback_until = 0.0
        nav.locate_fallback_sec = 6.0
        nav._locate_cooldown_streak = 0
        nav._screen_fallback_count = 0
        nav._after_locate_failure(10.0, "open_map_failed",
                                  ctx=_fake_ctx(), act=_Recorder(), ready={})
        self.assertEqual(nav.phase, GR.FALLBACK_COOLDOWN)
        self.assertAlmostEqual(nav._fallback_until, 16.0)



if __name__ == "__main__":
    unittest.main()
