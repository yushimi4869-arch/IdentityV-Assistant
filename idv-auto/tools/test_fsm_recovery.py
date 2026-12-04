"""停止、结算出口、对局台账的离线回归。全部输入均为记录桩，不连接模拟器。

运行：python tools/test_fsm_recovery.py
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config
from core import guard, nav, state
from tasks import states


class FakeMotion:
    def __init__(self):
        self.events = []
        self.held = set()

    def stop(self):
        self.events.append(("stop",))
        self.held.clear()

    def move(self, forward=1, run=False):
        self.events.append(("move", forward, run))
        self.held = {"w"} if forward else set()

    def turn_deg(self, degree):
        self.events.append(("turn", degree))


class FakeInput:
    def __init__(self):
        self.events = []

    def tap(self, *args):
        self.events.append(("tap", *args))

    def key_tap(self, *args):
        self.events.append(("key_tap", *args))


class FakeContext:
    def __init__(self, quota=None, strict=False):
        self.quota, self.strict = quota, strict
        self.motion, self.inp = FakeMotion(), FakeInput()
        self.logs, self.intents = [], []
        self.rounds = 0
        self.stall = None
        self.frame = None
        self.mode("unknown")

    def mode(self, mode, *, settle=False, verdict=None, value=None):
        self.p = SimpleNamespace(
            ui_mode={"mode": mode},
            settle={"found": settle, "keys": ["点击继续"] if settle else [],
                    "value": value, "verdict": verdict,
                    "anchors": {"点击继续": (965, 954)} if settle else {}})

    def perceive(self):
        return self.p

    def poll_settle(self):
        return False

    def log(self, message):
        self.logs.append(message)

    def record_intent(self, name, what, why):
        self.intents.append((name, what, why))


class PassivePrepare(states.Prepare):
    def update(self, ctx):
        return None


class PassiveExplore(state.State):
    name = "Explore"


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = os.path.join(self.tmp.name, "rounds.jsonl")

    def quota(self, **kwargs):
        return guard.Quota(stage="short", log_path=self.ledger, **kwargs)

    def fsm(self, ctx):
        sm = state.StateMachine(ctx, "Settle")
        return sm.register(states.Settle()).register(PassivePrepare()).register(PassiveExplore())

    def test_lobby_first_tick_after_timeout_stays_settle(self):
        c = FakeContext(self.quota())
        c.mode("lobby")
        sm = self.fsm(c)
        clock = [time.time()]
        with patch.object(states.time, "time", side_effect=lambda: clock[0]):
            sm.run_once()                 # enter + 第一个新鲜大厅读数
            sm.states["Settle"]._t0 = clock[0] - 100
            sm.states["Settle"]._gone = 0
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Settle")
            self.assertEqual(sm.history, [])
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Prepare")
        self.assertEqual(c.inp.events, [])
        self.assertEqual(c.quota.rounds_today, 0)    # 错入 Settle 不造一局

    def test_true_settle_last_round_finishes_then_counts_once(self):
        c = FakeContext(self.quota())
        c.quota.rounds_today = 2
        states._begin_round(c, "explore")
        rid = c.quota._active_round["round_id"]
        c._idv_repair_done = c._idv_loadout_done = True
        c.mode("unknown", settle=True, verdict="success", value=39700)
        sm = self.fsm(c)
        clock = [time.time()]
        with patch.object(states.time, "time", side_effect=lambda: clock[0]):
            self.assertEqual(sm.run_once(), "Settle")
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Settle")     # 结算第二页继续仍能点击
            self.assertEqual(len(c.inp.events), 2)
            self.assertEqual(c.quota.rounds_today, 2)
            c.mode("lobby")
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Settle")
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Prepare")
            self.assertEqual(c.quota.rounds_today, 3)
            self.assertFalse(c._idv_repair_done)
            self.assertFalse(c._idv_loadout_done)
            self.assertFalse(c.quota.can_act()[0])
            # 结算缓存/多页造成重复转入，不能另记一局。
            sm.transition("Settle")
            c.mode("unknown", settle=True, verdict="success", value=39700)
            sm.run_once()
            c.mode("lobby")
            clock[0] += 2.1
            sm.run_once()
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Prepare")
        rows = [json.loads(line) for line in Path(self.ledger).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["round_id"], rid)
        self.assertEqual(rows[0]["outcome"], "success")
        self.assertEqual(rows[0]["value"], 39700)
        self.assertEqual(c.quota.rounds_today, 3)

    def test_unknown_timeout_does_not_finish_active_round(self):
        c = FakeContext(self.quota())
        states._begin_round(c, "explore")
        sm = self.fsm(c)
        clock = [time.time()]
        with patch.object(states.time, "time", side_effect=lambda: clock[0]):
            sm.run_once()
            sm.states["Settle"]._t0 = clock[0] - 100
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Explore")
        self.assertTrue(c.quota.round_active)
        self.assertEqual(c.quota.rounds_today, 0)
        self.assertFalse(os.path.exists(self.ledger))

    def test_action_denial_releases_held_keys_without_strict(self):
        c = FakeContext(self.quota(), strict=False)
        c.motion.held = {"w"}
        c.quota.rounds_today = 3
        self.assertFalse(states._Base().act(c, "move", True, c.motion.move, 1))
        self.assertEqual(c.motion.events, [("stop",)])
        self.assertFalse(c.motion.held)
        self.assertEqual(len(c.intents), 1)

    def test_ready_denial_releases_before_strict_exception(self):
        c = FakeContext(self.quota(), strict=True)
        c.motion.held = {"w"}
        with self.assertRaises(states.ActionBlocked):
            states._Base().act(c, "move", False, c.motion.move, 1)
        self.assertFalse(c.motion.held)
        self.assertEqual(c.motion.events, [("stop",)])

    def test_failed_release_is_not_silently_ignored(self):
        c = FakeContext(self.quota())
        c.motion.held = {"w"}
        with patch.object(c.motion, "stop", side_effect=RuntimeError("key_up failed")):
            with self.assertRaisesRegex(RuntimeError, "key_up failed"):
                states._Base().act(c, "move", False, c.motion.move, 1)
        self.assertTrue(any("停止失败" in line for line in c.logs))

    def test_nav_motion_gate_blocks_every_motion_phase(self):
        for phase in (nav.NavBrain.CALIB, nav.NavBrain.TURN, nav.NavBrain.WALK, nav.NavBrain.BREAKOUT):
            with self.subTest(phase=phase), patch.dict(states.READY, motion=False):
                c = FakeContext()
                c.motion.held = {"w"}
                b = nav.NavBrain()
                b.phase, b.phase_tick = phase, 3   # 还要覆盖持续走路中途关闸
                handled, _ = b.tick(c, 1000, states._Base().act)
                self.assertTrue(handled)
                self.assertEqual(b.phase, b.IDLE)
                self.assertEqual(c.motion.events, [("stop",)])
                self.assertFalse(c.motion.held)

    def test_nav_gate_closes_after_real_calibration_start(self):
        c = FakeContext()
        b = nav.NavBrain({"calib_move_ticks": 12})
        b.phase = b.CALIB
        with patch.dict(states.READY, motion=True):
            b.tick(c, 1000, states._Base().act)
        self.assertEqual(c.motion.held, {"w"})
        with patch.dict(states.READY, motion=False):
            b.tick(c, 1000.1, states._Base().act)
        self.assertEqual(c.motion.events, [("move", 1, False), ("stop",)])
        self.assertFalse(c.motion.held)

    def test_round_begin_is_idempotent_and_cancel_does_not_count(self):
        c = FakeContext(self.quota())
        states.LobbyWait().enter(c)
        rid = c.quota._active_round["round_id"]
        states.Explore().enter(c)
        states.Explore().enter(c)
        self.assertEqual(c.quota._active_round["round_id"], rid)
        self.assertEqual(c.quota.rounds_today, 0)
        waiter = states.LobbyWait()
        waiter.enter(c)
        c.mode("lobby")
        c.p.prep = {"prep": False, "raid": False, "texts": []}
        self.assertEqual(waiter.update(c), "Prepare")
        self.assertFalse(c.quota.round_active)    # 真状态出口取消，匹配退回不计局
        states.LobbyWait().enter(c)
        self.assertNotEqual(c.quota._active_round["round_id"], rid)
        self.assertEqual(c.quota.rounds_today, 0)
        self.assertFalse(os.path.exists(self.ledger))

    def test_later_settle_page_adds_outcome_and_value(self):
        c = FakeContext(self.quota())
        c.mode("unknown", settle=True)           # 死亡镜头只有「点击继续」
        sm = self.fsm(c)
        clock = [time.time()]
        with patch.object(states.time, "time", side_effect=lambda: clock[0]):
            sm.run_once()
            c.mode("unknown", settle=True, verdict="fail", value=0)
            clock[0] += 2.1
            sm.run_once()
            c.mode("lobby")
            clock[0] += 2.1
            sm.run_once()
            clock[0] += 2.1
            self.assertEqual(sm.run_once(), "Prepare")
        row = json.loads(Path(self.ledger).read_text(encoding="utf-8"))
        self.assertEqual(row["outcome"], "fail")
        self.assertEqual(row["value"], 0)

    def test_restart_restores_today_and_ignores_other_days(self):
        today = guard.date.today().isoformat()
        records = [{"t": f"{today}T01:00:00", "index": 1},
                   {"t": f"{today}T02:00:00", "index": 2, "round_id": "r2"},
                   {"t": f"{today}T02:00:00", "index": 2, "round_id": "r2"},
                   {"t": "2000-01-01T02:00:00", "index": 12}]
        Path(self.ledger).write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        q = self.quota()
        self.assertEqual(q.rounds_today, 2)
        self.assertTrue(q.can_act()[0])
        q.start_round()
        q.end_round(outcome="fail", value=0)
        self.assertIsNone(q.end_round(outcome="fail"))
        restarted = self.quota()
        self.assertEqual(restarted.rounds_today, 3)
        self.assertFalse(restarted.can_act()[0])

    def test_corrupt_ledger_blocks_inputs(self):
        Path(self.ledger).write_text("{broken\n", encoding="utf-8")
        ok, why = self.quota().can_act()
        self.assertFalse(ok)
        self.assertIn("台账", why)

    def test_observe_does_not_open_or_record_rounds(self):
        c = FakeContext(guard.Quota(stage="observe", log_path=self.ledger))
        states._begin_round(c, "explore")
        states._finish_round(c)
        self.assertFalse(c.quota.round_active)
        self.assertFalse(os.path.exists(self.ledger))


class SettleTildeTests(unittest.TestCase):
    """★★★★ 2026-10-19（_s19 实锤）：**无鼠标模式吞 UI 点击 → ~ 键兜底**。

    现场：迷失详情页「点击继续」点了 5 分钟纹丝不动（IPC/长按/拖动/中央/adb
    全试过），整局停在结算页。主人点破：进对局是「无鼠标模式」，UI 点击全被吞，
    按 ~ 呼出鼠标才能点（SCANCODE["~"]=41 09-27 就标了，但没接进流程）。
    ⇒ 同一页（指纹不变）点满 STUCK_TAPS 次没翻页 ⇒ 按一次 ~；~ 是 toggle，
      每页最多按一次；翻页（指纹变）⇒ 计数重置。
    """

    def _drive(self, n, settle_frame=None):
        """跑 n 拍 Settle（绕过 CHECK_EVERY 节流），返回 (ctx, state, fsm)。"""
        c = FakeContext()
        c.mode("unknown", **(settle_frame or {"settle": True, "verdict": "fail",
                                              "value": 0}))
        sm = state.StateMachine(c, "Settle")
        sm.register(states.Settle())
        st = sm.states["Settle"]
        st.enter(c)
        for _ in range(n):
            st._last_check = 0.0            # 绕过节流（时间由测试拍数控制）
            sm.run_once()
        return c, st, sm

    def test_tilde_fires_after_stuck_taps(self):
        """★★ 同一页连点 STUCK_TAPS 次无进展 ⇒ 第 STUCK_TAPS+1 拍按 ~。"""
        c, st, _ = self._drive(states.Settle.STUCK_TAPS + 1)
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        taps = [e for e in c.inp.events if e[0] == "tap"]
        self.assertEqual(len(taps), states.Settle.STUCK_TAPS,
                         "前 %d 拍应该都在点「继续」" % states.Settle.STUCK_TAPS)
        self.assertEqual(keys, [("key_tap", "~")],
                         "点满 %d 次没翻页 ⇒ 必须按一次 ~ 呼出鼠标"
                         % states.Settle.STUCK_TAPS)

    def test_tilde_only_once_per_page(self):
        """★ ~ 是 toggle：同页累计最多按 `TILDE_MAX`(2) 次，绝不无限连按。

        2026-10-20 语义更新（_s23）：~ 后 tap 仍无效 ⇒ 允许**补救第二次**
        （防 ~ 误把已显示的鼠标收起）；2 次后停手。
        """
        c, st, _ = self._drive(states.Settle.STUCK_TAPS * 2 + 2)   # 8 拍
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys, [("key_tap", "~")] * 2,
                         "同页 ~ 上限 %d 次：第 4 拍 + 第 8 拍，实测 %r"
                         % (states.Settle.TILDE_MAX, keys))
        self.assertTrue(any(e[0] == "tap" for e in c.inp.events),
                         "按 ~ 之后必须继续点「继续」")

    def test_tilde_hard_cap(self):
        """★ 12 拍（3 轮点满）~ 仍只有 2 次 —— toggle 防疯狂翻转的硬上限。"""
        c, st, _ = self._drive(states.Settle.STUCK_TAPS * 3 + 3)   # 12 拍
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys, [("key_tap", "~")] * 2, "硬上限 2 次，实测 %r" % (keys,))

    def test_anchor_jitter_does_not_reset_counter(self):
        """★★★ 2026-10-20（_s23 实锤·旧指纹判据永不触发的真因）：
        OCR 锚点逐拍 ±4px 抖（「迷失」x=598↔603 跨 //40 桶）⇒ 旧指纹每拍变
        ⇒ ~ 14 分钟没触发。容差判据下抖动必须**不清零**、~ 照常触发。"""
        c, st, sm = self._drive(1)                    # 首拍建基准
        import random
        rng = random.Random(7)
        for i in range(states.Settle.STUCK_TAPS + 1):
            jx, jy = rng.randint(-4, 4), rng.randint(-4, 4)   # 有界抖动
            c.p.settle["anchors"] = {"点击继续": (965 + jx, 954 + jy)}
            st._last_check = 0.0
            sm.run_once()
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys, [("key_tap", "~")],
                         "锚点抖动 ≤6px 不得清零计数，~ 必须照常触发")

    def test_anchor_jump_is_new_page(self):
        """锚点大跳（>6px，如真翻页/换布局）⇒ 计数重置，重新累计。"""
        c, st, sm = self._drive(1)
        c.p.settle["anchors"] = {"点击继续": (965 + 30, 954 + 30)}   # 大跳 42px
        st._last_check = 0.0
        sm.run_once()                          # 新页第 1 拍
        c.p.settle["anchors"] = {"点击继续": (965 + 30, 954 + 30)}   # 新页位置稳定
        for _ in range(states.Settle.STUCK_TAPS - 1):                # 新页累计到 3 拍
            st._last_check = 0.0
            sm.run_once()
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys, [], "大跳后计数已重置，点满 %d 次前不得按 ~"
                         % states.Settle.STUCK_TAPS)

    def test_page_change_resets_counter(self):
        """★ 翻页（指纹变）⇒ 计数重置，新页重新计满才按 ~。"""
        c, st, _ = self._drive(states.Settle.STUCK_TAPS)      # 第一页点满（不触发，正好差一拍）
        keys_before = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys_before, [], "只点满没超 ⇒ 还不该按 ~")
        # 翻到第二页：anchors 位置全变（容差判据必判新页）
        for _ in range(states.Settle.STUCK_TAPS):
            st._last_check = 0.0
            st._page_anchors = None                # 强制视为新页（模拟翻页后的首拍）
            sm = state.StateMachine(c, "Settle")
            sm.register(st)
            sm.run_once()
        keys = [e for e in c.inp.events if e[0] == "key_tap"]
        self.assertEqual(keys, [], "翻页后计数必须重置（不因旧页的累计而立刻按 ~）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
