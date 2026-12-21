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

import numpy as np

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
    全试过），整局停在结算页。用户点破：进对局是「无鼠标模式」，UI 点击全被吞，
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


class B25PollSettleSkipMapOpenTests(unittest.TestCase):
    """★ 2026-12-06 b25（D006 可回退）：`Context.poll_settle` 开图态毫秒级预筛。

    事故（`journal_20261206_155415.log`，IVA 纯 CPU-ORT）：开全览地图时
    `hud_alive=False` ⇒ 每 3.0s 强跑 1920×1080 全屏结算 OCR（1.70~4.63s/次），
    与单步 WASD 形成「≥3.8s > 3.0s」正反馈死循环。`MapReader.is_open` 实测 1.79ms，
    且 7/7 真实结算图全返 False ⇒ 用它先筛、开图直接短路；绝不误跳过任何真结算画面。
    """

    ROOT = Path(__file__).resolve().parents[1]

    class _TrapPercept:
        """`settle` 是**会记账的属性**：访问一次 = 真跑了一次全屏 OCR。"""

        def __init__(self, found=True):
            self.hud_alive = False
            self._found = found
            self.settle_reads = 0

        @property
        def settle(self):
            self.settle_reads += 1
            return {"found": self._found}

    def _ctx(self, frame):
        c = state.Context(None)          # 真 Context（cap=None 也构得出来）
        c.frame = frame
        c._settle_t = 0.0                # 绕开 3.0s 节流（时间由测试控制）
        return c

    @staticmethod
    def _img(path):
        from core import capture
        return capture.imread_true(str(path))

    def _settle_frames(self):
        frames = (sorted(self.ROOT.glob("pngshots/settle*/*.png"))
                  + sorted(self.ROOT.glob("pngshots/evac1/s14*.png")))
        return frames

    def test_real_map_frame_short_circuits_without_settle_ocr(self):
        """实拍开图帧：poll_settle 返回 False 且**完全不访问 p.settle**。"""
        from core.hud import MapReader
        path = self.ROOT / "pngshots" / "map_f9" / "map_room_chests.png"
        if not path.exists():
            self.skipTest("实拍开图帧缺失：%s" % path)
        frame = self._img(path)
        self.assertTrue(MapReader().is_open(frame), "该实拍帧必须是开图态")
        c = self._ctx(frame)
        trap = self._TrapPercept()
        c.perceive = lambda: trap
        self.assertFalse(c.poll_settle())
        self.assertEqual(trap.settle_reads, 0,
                         "开图态绝不访问 p.settle（1.7~4.6s 全屏 OCR）")
        self.assertIsInstance(c._map_open_reader, MapReader,
                              "MapReader 必须惰性构造并缓存")
        # 节流窗过后第二拍：仍短路，且复用同一个缓存 reader。
        c._settle_t = 0.0
        reader = c._map_open_reader
        self.assertFalse(c.poll_settle())
        self.assertEqual(trap.settle_reads, 0)
        self.assertIs(c._map_open_reader, reader)

    def test_mock_map_reader_true_skips_even_on_stub_frame(self):
        """不依赖样本的接线钉子：`MapReader.is_open=True` ⇒ 不跑 OCR。"""
        class _StubReader:
            def is_open(self, _frame):
                return True

        frame = SimpleNamespace(shape=(1080, 1920, 3), ndim=3)
        c = self._ctx(frame)
        trap = self._TrapPercept()
        c.perceive = lambda: trap
        with patch("core.hud.MapReader", _StubReader):
            self.assertFalse(c.poll_settle())
        self.assertEqual(trap.settle_reads, 0)

    def test_real_settle_frames_are_never_skipped(self):
        """真实结算图钉子：7 张全部 `is_open=False`（预筛绝不误跳真结算）。"""
        from core.hud import MapReader
        frames = self._settle_frames()
        if len(frames) < 7:
            self.skipTest("真实结算图不足 7 张（当前 %d）：%s"
                          % (len(frames), [p.name for p in frames]))
        reader = MapReader()
        for p in frames:
            with self.subTest(frame=p.name):
                self.assertFalse(reader.is_open(self._img(p)),
                                 "真结算图被误判为开图：%s" % p)
        # 其中一张真结算帧走 poll_settle：必须落到 `p.settle`（证明没被预筛短路）。
        c = self._ctx(self._img(frames[0]))
        trap = self._TrapPercept(found=False)
        c.perceive = lambda: trap
        self.assertFalse(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1,
                         "真结算帧必须照旧访问 p.settle（宁可不跳过也不漏结算）")

    def test_d006_off_runs_settle_ocr_even_when_map_open(self):
        """D006：`poll_skip_map_open=False` ⇒ 即使 is_open=True 也照旧访问 p.settle。"""
        path = self.ROOT / "pngshots" / "map_f9" / "map_room_chests.png"
        if not path.exists():
            self.skipTest("实拍开图帧缺失：%s" % path)
        c = self._ctx(self._img(path))
        trap = self._TrapPercept()
        c.perceive = lambda: trap
        with patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                       # b29：同时关小雷达金盘预筛，隔离本项旧行为。
                                       "poll_skip_radar_disc": False}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)

    def test_non_image_stub_frame_is_safe_and_falls_through(self):
        """非图像桩帧（`object()`）：安全不崩，并正常走 p.settle 全屏 OCR。"""
        c = self._ctx(object())
        trap = self._TrapPercept()
        c.perceive = lambda: trap
        self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)
        self.assertIsNone(c._map_open_reader, "非图像帧不得构造 MapReader")


class FixB29PollSettleRadarDiscTests(unittest.TestCase):
    """★ 2026-12-06 b29（D006 可回退）：`poll_settle` 小雷达金盘毫秒级预筛。

    全览/3D 帧 `hud_alive=False` 时，若小雷达金黄圆盘还在 ⇒ 只是 HUD 被挡（局内），
    绝不可能是结算页 ⇒ 见盘直接短路，不跑 1.7~4.6s 全屏 OCR。每拍强制清 `_last_disc`，
    绝不用上一帧陈旧盘心放行/误跳；预筛异常一律回落 OCR（宁可不跳也不漏结算）。
    """

    ROOT = Path(__file__).resolve().parents[1]

    class _TrapPercept:
        def __init__(self, found=True):
            self.hud_alive = False
            self._found = found
            self.settle_reads = 0

        @property
        def settle(self):
            self.settle_reads += 1
            return {"found": self._found}

    class _StubReader:
        """`disc_center` 记录入口时的 `_last_disc`，用于证明每拍确实清了缓存。"""

        def __init__(self, discs):
            self._last_disc = ("stale-ctor",)
            self._discs = list(discs)
            self.calls = 0
            self.seen_last = []

        def disc_center(self, _frame):
            self.calls += 1
            self.seen_last.append(self._last_disc)
            return self._discs[self.calls - 1]

    class _RaisingReader:
        def __init__(self):
            self._last_disc = None

        def disc_center(self, _frame):
            raise RuntimeError("boom")

    def _ctx(self, frame):
        c = state.Context(None)
        c.frame = frame
        c._settle_t = 0.0
        return c

    @staticmethod
    def _stub_frame():
        return SimpleNamespace(shape=(1080, 1920, 3), ndim=3)

    def test_disc_present_skips_settle_when_enabled(self):
        """见盘 → 返回 False 且完全不访问 p.settle；惰性构造并缓存 reader。"""
        c = self._ctx(self._stub_frame())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch("core.hud.RadarReader",
                   lambda: self._StubReader([(129.0, 171.0)])), \
                patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                           "poll_skip_radar_disc": True}):
            self.assertFalse(c.poll_settle())
        self.assertEqual(trap.settle_reads, 0,
                         "见金盘 ⇒ 局内帧，绝不访问 p.settle（1.7~4.6s OCR）")
        self.assertIsNotNone(c._radar_disc_reader, "RadarReader 必须惰性构造并缓存")
        self.assertIsNone(c._radar_disc_reader.seen_last[0],
                          "调用 disc_center 前必须强制清 _last_disc（防陈旧盘心）")

    def test_d006_off_runs_settle_even_with_disc(self):
        """D006：`poll_skip_radar_disc=False` ⇒ 即使见盘也照旧跑全屏 OCR。"""
        c = self._ctx(self._stub_frame())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch("core.hud.RadarReader",
                   lambda: self._StubReader([(129.0, 171.0)])), \
                patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                           "poll_skip_radar_disc": False}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)

    def test_no_disc_runs_settle(self):
        """无盘（结算/大厅）⇒ 不短路，照旧访问 p.settle。"""
        c = self._ctx(self._stub_frame())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch("core.hud.RadarReader",
                   lambda: self._StubReader([None])), \
                patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                           "poll_skip_radar_disc": True}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)

    def test_consecutive_disc_then_no_disc_clears_cache(self):
        """盘→无盘两连拍：第二拍仍先清 `_last_disc`，不得靠缓存误跳结算。"""
        c = self._ctx(self._stub_frame())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        reader = self._StubReader([(129.0, 171.0), None])
        with patch("core.hud.RadarReader", lambda: reader), \
                patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                           "poll_skip_radar_disc": True}):
            self.assertFalse(c.poll_settle())          # 第一拍：见盘跳过
            reader._last_disc = ("stale",)             # 模拟上一帧残留
            c._settle_t = 0.0
            self.assertTrue(c.poll_settle())           # 第二拍：无盘 → 照旧 OCR
        self.assertEqual(reader.calls, 2)
        self.assertIsNone(reader.seen_last[1],
                          "第二拍调用前必须再次强制清 _last_disc")
        self.assertEqual(trap.settle_reads, 1)

    def test_real_fixture_jpg_without_disc_runs_settle(self):
        """固定实拍帧（无金盘）⇒ 绝不短路，照旧访问 p.settle。

        原测试读 `.../live_snaps/latest.jpg`，但每局结束都会覆盖 latest，若刚好处在
        封缄柜/金盘画面就会被小雷达预筛合法短路，导致离线自测随跑局状态漂移。
        这里固定到仓库内已归档的无金盘实拍帧，保证可重复。
        """
        import cv2
        p = self.ROOT / "logs" / "live_snaps_20261204_150928" / "latest.jpg"
        if not p.exists():
            self.skipTest("归档实拍帧缺失：%s" % p)
        img = cv2.imread(str(p))
        self.assertIsNotNone(img)
        c = self._ctx(img)
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                       "poll_skip_radar_disc": True}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)
        self.assertIsNotNone(c._radar_disc_reader)

    def test_reader_exception_falls_closed_to_settle_ocr(self):
        """预筛异常（disc_center 抛错）⇒ 不得吞掉结算判定，必须照旧 OCR。"""
        c = self._ctx(self._stub_frame())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch("core.hud.RadarReader", self._RaisingReader), \
                patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                           "poll_skip_radar_disc": True}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)

    def test_non_image_stub_frame_never_builds_radar_reader(self):
        """非图像桩帧（`object()`）：安全不崩，不构造 RadarReader，正常走 OCR。"""
        c = self._ctx(object())
        trap = self._TrapPercept(found=True)
        c.perceive = lambda: trap
        with patch.dict(config.SETTLE, {"poll_skip_map_open": False,
                                       "poll_skip_radar_disc": True}):
            self.assertTrue(c.poll_settle())
        self.assertEqual(trap.settle_reads, 1)
        self.assertIsNone(c._radar_disc_reader, "非图像帧不得构造 RadarReader")


class FixB31BagValueSpikeGuardTests(unittest.TestCase):
    """★ 2026-12-07 b31（D006 可回退）：背包价值单帧 OCR 毛刺闸。

    事故：单帧 OCR 把 17000 误读成 617000，`Explore.update()` 立刻
    `_peak = 617000` 且写 `ctx.backpack_peak` ⇒ 早局直接污染阈值撤离与开箱确认。
    新行为：超阈跳变先挂起（不拉峰值），下一拍读数与挂起值相差 ≤ 阈才双拍复核
    确认；`bag_value_spike_guard_enabled=False` ⇒ 逐字节旧行为（立即 max）。
    """

    EXP_DEFAULTS = {"bag_value_spike_guard_enabled": True,
                    "bag_value_max_single_jump": 80000}

    class _TrapPercept:
        """`backpack_value` 可逐拍改值（模拟单帧 OCR 毛刺的真机帧）。"""

        def __init__(self):
            self.hud_alive = True
            self._backpack = 0
            self.prep_reads = 0
            self.backpack_reads = 0
            self.settings_reads = 0
            self.threats = None
            self.door = {}
            self.nav_button = {"found": False}
            self.submit = {"found": False}
            self.settle = {"found": False}
            self.radar_present = False
            self.guides = ()
            self.eye = {"found": False}

        def set_bag(self, v):
            self._backpack = v

        @property
        def prep(self):
            self.prep_reads += 1
            return {"prep": False, "cur": 0, "tot": 15000}

        @property
        def backpack_value(self):
            self.backpack_reads += 1
            return self._backpack

        @property
        def settings_page(self):
            self.settings_reads += 1
            return {"found": False}

    class _FakeGR:
        """零设备桩：`tick` 只记账并占用本拍（让 update 在 GR 分支安全返回）。"""

        def __init__(self):
            self.map_open = False
            self.ticks = 0

        def should_exempt_stall(self):
            return False

        def tick(self, ctx, now, act, percept=None, ready=None):
            self.ticks += 1
            return True, None

    class _Pol:
        def __init__(self):
            self.polls = 0

        def poll_pickup(self, *_a, **_k):
            self.polls += 1
            return None

    class _StubBackpack:
        def __init__(self, val):
            self.val = val

        def read(self, _frame):
            return self.val

    # ------------------------------------------------ 桩
    def _explore(self):
        from tasks import states as _states
        exp = _states.Explore()
        exp._prep_hold = False
        exp._last_prep = 0.0
        exp._last_check = 0.0
        exp._last_settings = None
        exp._last_hp = None
        exp._peak = None
        exp._bag_spike_pending = None
        exp._evac_step = lambda ctx, p: None
        # 撤离判据另行测试：本类只验峰值/毛刺，屏蔽 Extract 抢跳，
        # 保证每拍都真正走完背包块再落到 GR 桩返回。
        exp._try_extract = lambda ctx: None
        return exp

    def _run_explore(self, exp, trap, ctx, exp_cfg=None):
        """跑一拍 `Explore.update()`（关图态：背包 OCR 必读）。"""
        cfg = dict(self.EXP_DEFAULTS)
        cfg.update(exp_cfg or {})
        gr, pol = self._FakeGR(), self._Pol()
        ctx.perceive = lambda: trap
        # P4 只在「已进楼确认」后接管；置 True 让 GR 桩稳定占用本拍。
        ctx.entry_node_done = True
        # 每拍重置节流：让背包读取必定发生（本类只关心背包块逻辑）。
        exp._last_check = 0.0
        with patch.dict(config.GLOBAL_ROUTE,
                             {"enabled": True,
                              "explore_skip_map_ocr_enabled": False,
                              "explore_skip_fight_ocr_enabled": False,
                              "explore_skip_exit_submit_ocr_enabled": False}), \
                patch.dict(config.EXPLORE, cfg), \
                patch("core.global_route.controller", return_value=gr), \
                patch("tasks.states._policy", return_value=pol), \
                patch("tasks.states._sniff_tick", return_value=False):
            self.assertIsNone(exp.update(ctx),
                              "GR 桩占用本拍 ⇒ update 必须返回 None")
        return ctx

    # ------------------------------------------------ ① 配置默认
    def test_config_defaults(self):
        self.assertIs(config.EXPLORE["bag_value_spike_guard_enabled"], True)
        self.assertEqual(int(config.EXPLORE["bag_value_max_single_jump"]), 80000)

    # ------------------------------------------------ ② Explore 单帧毛刺
    def test_single_frame_spike_does_not_raise_peak(self):
        exp, trap, ctx = self._explore(), self._TrapPercept(), FakeContext()
        trap.set_bag(17000)
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 17000)
        trap.set_bag(617000)                       # 单帧 OCR 毛刺
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 17000, "单帧 617000 绝不能拉高峰值")
        self.assertEqual(exp._bag_spike_pending, 617000, "必须先挂起待复核")
        self.assertIsNone(getattr(ctx, "backpack_peak", None),
                          "毛刺不得写 ctx.backpack_peak")
        trap.set_bag(17000)                        # 下一拍回归真值
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 17000)
        self.assertIsNone(exp._bag_spike_pending, "回落后必须清挂起")
        self.assertIsNone(getattr(ctx, "backpack_peak", None))

    def test_two_consecutive_readings_confirm_peak(self):
        exp, trap, ctx = self._explore(), self._TrapPercept(), FakeContext()
        trap.set_bag(0)
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 0)
        trap.set_bag(95000)
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 0, "首拍超阈只挂起，不拉峰值")
        self.assertEqual(exp._bag_spike_pending, 95000)
        trap.set_bag(95000)                        # 第二拍一致 ⇒ 复核通过
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 95000)
        self.assertIsNone(exp._bag_spike_pending)
        self.assertIn("双拍复核通过", "\n".join(ctx.logs))

    def test_normal_jump_updates_immediately(self):
        exp, trap, ctx = self._explore(), self._TrapPercept(), FakeContext()
        trap.set_bag(10000)
        self._run_explore(exp, trap, ctx)
        trap.set_bag(25000)                        # +15000 ≤ 80000
        self._run_explore(exp, trap, ctx)
        self.assertEqual(exp._peak, 25000, "阈内增量必须立即生效")
        self.assertIsNone(exp._bag_spike_pending)

    def test_d006_off_accepts_spike_immediately(self):
        exp, trap, ctx = self._explore(), self._TrapPercept(), FakeContext()
        off = {"bag_value_spike_guard_enabled": False}
        trap.set_bag(17000)
        self._run_explore(exp, trap, ctx, exp_cfg=off)
        trap.set_bag(617000)
        self._run_explore(exp, trap, ctx, exp_cfg=off)
        self.assertEqual(exp._peak, 617000,
                         "D006 关 ⇒ 逐字节旧行为：立即 max")
        self.assertIsNone(exp._bag_spike_pending)

    # ------------------------------------------------ ③ Loot 单帧毛刺
    def _loot_increased(self, val, base=17000, peak=17000, exp_cfg=None):
        from tasks import states as _states
        loot = _states.Loot()
        loot._bag_val_enter = base
        ctx = FakeContext()
        ctx.frame = np.zeros((4, 4, 3), dtype=np.uint8)
        ctx.backpack_peak = peak
        cfg = dict(self.EXP_DEFAULTS)
        cfg.update(exp_cfg or {})
        with patch("core.hud.BackpackReader",
                        lambda: self._StubBackpack(val)), \
                patch.dict(config.EXPLORE, cfg):
            pair = loot._bag_value_increased(ctx)
        return pair, ctx

    def test_loot_rejects_single_frame_spike(self):
        (inc, base, now), ctx = self._loot_increased(617000)
        self.assertFalse(inc, "单帧 17000→617000 不得判「已捡进背包」")
        self.assertEqual(base, 17000)
        self.assertIsNone(now)
        self.assertEqual(ctx.backpack_peak, 17000,
                         "毛刺不得写 ctx.backpack_peak")
        self.assertIn("忽略毛刺", "\n".join(ctx.logs))

    def test_loot_d006_off_accepts_spike(self):
        (inc, base, now), ctx = self._loot_increased(
            617000, exp_cfg={"bag_value_spike_guard_enabled": False})
        self.assertTrue(inc, "D006 关 ⇒ 旧行为：直接判已捡进背包")
        self.assertEqual(base, 17000)
        self.assertEqual(now, 617000)
        self.assertEqual(ctx.backpack_peak, 617000)

    def test_loot_normal_increase_still_accepts(self):
        (inc, base, now), ctx = self._loot_increased(25000)
        self.assertTrue(inc)
        self.assertEqual(now, 25000)
        self.assertEqual(ctx.backpack_peak, 25000)


if __name__ == "__main__":
    unittest.main(verbosity=2)
