"""b39 六项 99% 稳定与满目标修复离线回归集（全 D006 可回退）。

覆盖：
① Loot 退出实检「取消 ESC」强按 ESC + 标定死锁 ESC 解冻（含误开设置页二次 ESC 关闭）；
② 准备房确认有产出（背包 >= exit_safebox_loot_min_bag）重寻封缄柜 + Submit 周期重试按 L；
③ 打怪连续/恒半径放弃贴脸硬抑制（血量下跌打破）+ 大地图零命中红标（含 <=22px）冷却；
④ 撤离西侧死房玻璃隔墙防穿墙 + 首轮保留最近 2 个动态阻塞圆；
⑤ 背包水滴反光 <100 归零 + glitch->5000 确认紫箱（保留 60->2000 木箱）+ 低增量不永久拉黑补猎；
⑥ Prepare 采购拦截节流日志 + 超时自愈重购。
"""
import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import config
from core import global_route as gr
from core import hud
from core.map_graph import MapGraph
from tasks import states as ts


class _DummyInp:
    def __init__(self):
        self.taps = []

    def key_tap(self, k):
        self.taps.append(k)

    def tap(self, x, y):
        self.taps.append(("tap", x, y))


class _DummyMotion:
    def __init__(self):
        self.turns = []
        self.pitches = []
        self.moves = []

    def turn_deg(self, deg):
        self.turns.append(deg)

    def pitch_deg(self, deg):
        self.pitches.append(deg)

    def move(self, forward=0, strafe=0):
        self.moves.append((forward, strafe))

    def stop(self):
        self.moves.append(("stop", 0))


class _DummyCtx:
    def __init__(self):
        self.inp = _DummyInp()
        self.motion = _DummyMotion()
        self.logs = []
        self.frame = None
        self.quota = None
        self.strict = False
        self.record_intent = lambda *a, **kw: None
        self._percept = types.SimpleNamespace(
            submit={"found": False, "keys": [], "carry": (None, None)},
            submit_btn={"found": False},
            settle={"found": False},
            door={"found": False, "present": False},
            panel={"found": False},
            nav_button={"found": False},
            threats=None,
            backpack_value=None,
        )

    def log(self, msg):
        self.logs.append(str(msg))

    def perceive(self):
        return self._percept

    def grab(self):
        return self.frame


class _FakeOcr:
    def __init__(self, texts):
        self._texts = list(texts)

    def __call__(self, _img):
        return [([[0, 0], [10, 0], [10, 10], [0, 10]], t, 0.99)
                for t in self._texts], None


def _mk_ctl(**overrides):
    cfg = dict(getattr(config, "GLOBAL_ROUTE", {}) or {})
    cfg.update(getattr(config, "FIGHT", {}) or {})
    cfg.update(settle_sec=0.0, log=None)
    cfg.update(overrides)
    ctl = gr.GlobalRouteController(cfg=cfg)
    ctx = _DummyCtx()
    return ctl, ctx


class Fix1CancelEscAndCalibBreakoutTests(unittest.TestCase):
    def test_pickup_has_cancel_esc_helper_preserves_read_keys(self):
        img = np.zeros((600, 2000, 3), dtype=np.uint8)
        r = hud.PickupReader(ocr=_FakeOcr(["取消", "ESC"])).read(img)
        self.assertEqual(set(r.keys()), {"found", "keys", "texts", "folded"})
        self.assertTrue(hud.pickup_has_cancel_esc(r))
        r_pick = hud.PickupReader(ocr=_FakeOcr(["可拾取", "取消", "ESC"])).read(img)
        self.assertFalse(hud.pickup_has_cancel_esc(r_pick))

    def test_loot_leave_explore_overrides_false_pickup_on_cancel_esc(self):
        st = ts.Loot()
        ctx = _DummyCtx()
        st.enter(ctx)
        st._acts = 2
        st._pickup_seen_after_chest = True
        st._esc_sent = False
        ctx.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        old_ready = ts.READY.get("interact", False)
        old_sw = config.INTERACT.get("chest_cancel_esc_prompt_override_enabled")
        try:
            ts.READY["interact"] = True
            config.INTERACT["chest_cancel_esc_prompt_override_enabled"] = True
            fake_pr = mock.MagicMock()
            fake_pr.read.return_value = {
                "found": False, "keys": [], "texts": ["取消", "ESC"], "folded": False
            }
            with mock.patch.object(hud, "PickupReader", return_value=fake_pr):
                nxt = st._leave_explore(ctx, why="chest_give_up")
            self.assertEqual(nxt, "Explore")
            self.assertEqual(ctx.inp.taps, ["esc"])
            self.assertTrue(st._esc_sent)
            self.assertFalse(st._pickup_seen_after_chest)
        finally:
            ts.READY["interact"] = old_ready
            config.INTERACT["chest_cancel_esc_prompt_override_enabled"] = old_sw

    def test_loot_leave_explore_d006_off_keeps_old_behavior(self):
        st = ts.Loot()
        ctx = _DummyCtx()
        st.enter(ctx)
        st._acts = 2
        st._pickup_seen_after_chest = True
        ctx.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        old_sw = config.INTERACT.get("chest_cancel_esc_prompt_override_enabled")
        try:
            config.INTERACT["chest_cancel_esc_prompt_override_enabled"] = False
            nxt = st._leave_explore(ctx, why="chest_give_up")
            self.assertEqual(nxt, "Explore")
            self.assertEqual(ctx.inp.taps, [])
        finally:
            config.INTERACT["chest_cancel_esc_prompt_override_enabled"] = old_sw

    def test_calib_breakout_presses_esc_on_cancel_prompt_and_closes_settings(self):
        c, ctx = _mk_ctl(calib_deadlock_esc_enabled=True, calib_deadlock_esc_max=2,
                         calib_breakout_sec=0.0, calib_deadlock_breakout_enabled=True)
        c._target = {"id": "chest_1", "kind": "xy", "xy": (200.0, 200.0)}
        ctx.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        act = lambda _c, _d, ok, fn=None, *a, **kw: (fn(*a, **kw), True)[1] if ok and fn else False
        fake_pr = mock.MagicMock()
        fake_pr.read.return_value = {"found": False, "keys": [], "texts": ["取消", "ESC"], "folded": False}
        fake_sr = mock.MagicMock()
        fake_sr.read.return_value = {"found": True, "anchors": ["退出战斗", "退出游戏"], "texts": []}
        with mock.patch.object(gr, "_hold_keys"), \
             mock.patch.object(hud, "PickupReader", return_value=fake_pr), \
             mock.patch.object(hud, "SettingsPageReader", return_value=fake_sr):
            c._calib_breakout(10.0, ctx, act, {"motion": True, "interact": True}, None, "calibration_failed")
            self.assertTrue(c._calib_breakout(
                11.0, ctx, act, {"motion": True, "interact": True}, None, "calibration_failed"))
        self.assertEqual(ctx.inp.taps, ["esc", "esc"])
        self.assertEqual(c._calib_dead["esc_tries"], 1)


class Fix2PrepSafeboxAndSubmitRetryTests(unittest.TestCase):
    def test_evac_handoff_with_loot_walks_and_rearms_safebox(self):
        c, ctx = _mk_ctl(exit_safebox_loot_keep_trying_enabled=True,
                         exit_safebox_loot_min_bag=1000.0,
                         exit_safebox_loot_rearm_sec=10.0)
        c._evac_mode = True
        c._exit_submit_stuck_done = True
        c._prep_room_confirmed = True
        c._safebox_loot_rearm_t = 100.0
        ctx._percept.backpack_value = 5000
        c.phase = gr.EVAC_HANDOFF
        held = []
        act = lambda _c, _d, ok, fn=None, *a, **kw: (fn(*a, **kw), True)[1] if ok and fn else False
        with mock.patch.object(gr, "_hold_keys", side_effect=lambda _c, k, d: held.append(list(k))):
            handled, nxt = c.tick(ctx, 111.0, act, {"motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, gr.EXIT_SUBMIT_WAIT)
        self.assertFalse(c._exit_submit_stuck_done)
        self.assertEqual(held, [["s"]])
        self.assertEqual(c._safebox_loot_cycle, 1)

    def test_evac_handoff_zero_bag_or_d006_off_stays_in_handoff(self):
        for off_kw in ({"exit_safebox_loot_keep_trying_enabled": True}, {"exit_safebox_loot_keep_trying_enabled": False}):
            c, ctx = _mk_ctl(**off_kw)
            c._evac_mode = True
            c._exit_submit_stuck_done = True
            c._prep_room_confirmed = True
            c._safebox_loot_rearm_t = 100.0
            ctx._percept.backpack_value = 5000 if not off_kw["exit_safebox_loot_keep_trying_enabled"] else 0
            c.phase = gr.EVAC_HANDOFF
            act = lambda *_a, **_kw: True
            c.tick(ctx, 115.0, act, {"motion": True})
            self.assertEqual(c.phase, gr.EVAC_HANDOFF)

    def test_submit_periodic_l_retry_and_d006_off(self):
        sb = ts.Submit()
        ctx = _DummyCtx()
        ctx._percept.submit = {"found": True, "keys": ["一键提交"], "carry": (6, 6)}
        old_ready = dict(ts.READY)
        old_scfg = dict(config.SETTLE)
        t = [100.0]
        try:
            ts.READY["submit_click"] = True
            ts.READY["reveal_truth"] = True
            config.SETTLE.update(submit_l_retry_enabled=True, submit_l_retry_sec=8.0, submit_l_retry_max=3)
            with mock.patch.object(ts.time, "time", side_effect=lambda: t[0]):
                sb.enter(ctx)
                sb._clicks = 1
                sb._gone = sb.GONE_CONFIRM - 1
                sb.update(ctx)
                self.assertEqual(ctx.inp.taps, ["l"])
                t[0] = 109.0
                sb.update(ctx)
                t[0] = 117.5
                sb.update(ctx)
                t[0] = 126.0
                sb.update(ctx)
            self.assertEqual(ctx.inp.taps, ["l", "l", "l"])
        finally:
            ts.READY.clear()
            ts.READY.update(old_ready)
            config.SETTLE.clear()
            config.SETTLE.update(old_scfg)

    def test_submit_l_stops_retrying_when_goal_short_of_15000(self):
        sb = ts.Submit()
        ctx = _DummyCtx()
        ctx._percept.submit = {
            "found": True, "keys": ["一键提交"], "carry": (1, 6),
            "texts": ["探索目标 12000/15000", "可带出辞章 1/6"],
        }
        old_ready = dict(ts.READY)
        old_scfg = dict(config.SETTLE)
        t = [100.0]
        try:
            ts.READY["submit_click"] = True
            ts.READY["reveal_truth"] = True
            config.SETTLE.update(
                submit_l_retry_enabled=True, submit_l_retry_sec=8.0,
                submit_l_retry_max=3, submit_l_goal_check_enabled=True,
            )
            with mock.patch.object(ts.time, "time", side_effect=lambda: t[0]):
                sb.enter(ctx)
                sb._clicks = 1
                sb._gone = sb.GONE_CONFIRM - 1
                sb.update(ctx)
                self.assertEqual(ctx.inp.taps, ["l"])
                t[0] = 109.0
                sb.update(ctx)
                t[0] = 117.5
                sb.update(ctx)
            self.assertEqual(ctx.inp.taps, ["l"])
            self.assertTrue(any("未达标" in m for m in ctx.logs))
        finally:
            ts.READY.clear()
            ts.READY.update(old_ready)
            config.SETTLE.clear()
            config.SETTLE.update(old_scfg)


class Fix3FightHardSuppressAndMapNoHitTests(unittest.TestCase):
    def test_giveup_streak_blocks_close_radar_until_hp_drops(self):
        c, ctx = _mk_ctl(
            fight_on=True, fight_giveup_block_close_enabled=True,
            fight_giveup_close_suppress_sec=18.0,
            fight_giveup_suppress_sec=12.0, fight_giveup_emergency_r_px=28.0,
        )
        c._last_hp_val = 100
        c._end_fight_pending(now=100.0, giveup=True)
        self.assertEqual(c._fight_giveup_streak, 1)
        c._end_fight_pending(now=115.0, giveup=True)
        self.assertEqual(c._fight_giveup_streak, 2)
        self.assertAlmostEqual(c._fight_hard_suppress_until, 133.0)
        act = lambda *_a, **_kw: True
        p_close = types.SimpleNamespace(threats={"radius": 10.0, "center": (150, 150)})
        self.assertFalse(c._maybe_fight(ctx, 118.0, act, {"motion": True}, p_close))
        c._last_hp_val = 75
        with mock.patch.object(c, "_fight_now", return_value=True), \
             mock.patch.object(c, "_sync_actual_map", return_value=False):
            self.assertTrue(c._maybe_fight(ctx, 119.0, act, {"motion": True}, p_close))
            self.assertEqual(c._fight_giveup_streak, 0)

    def test_const_radius_6_hits_triggers_hard_suppress(self):
        c, _ = _mk_ctl(fight_giveup_block_close_enabled=True,
                       fight_giveup_close_suppress_sec=18.0)
        c._fight_hit_radii = [24.0, 24.5, 25.0, 24.0, 24.5, 24.0]
        c._end_fight_pending(now=200.0, giveup=True)
        self.assertAlmostEqual(c._fight_hard_suppress_until, 218.0)

    def test_map_threat_nohit_suppresses_even_close_red_blob_and_d006(self):
        import cv2
        c, ctx = _mk_ctl(
            map_threat_enabled=True, map_threat_require_map_open=False,
            map_threat_require_player=True, map_threat_nohit_suppress_enabled=True,
            map_threat_nohit_cd_sec=15.0,
        )
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.circle(frame, (1113, 340), 6, (0, 0, 255), -1)
        c._map_reader = types.SimpleNamespace(
            read_location=lambda _f: {"found": True, "view": "fullview",
                                      "player": {"center": (1113.0, 354.0)}})
        c._map_threat_triggered = ((1113.0, 340.0), 14.0)
        c._fight_radar_hits = 0
        c._fight_map_red_hits = 0
        c._end_fight_pending(now=300.0, giveup=False)
        self.assertIsNone(c._detect_map_threat(ctx, frame, now=305.0))
        self.assertIsNotNone(c._detect_map_threat(ctx, frame, now=316.0))
        c.map_threat_nohit_suppress_enabled = False
        self.assertIsNotNone(c._detect_map_threat(ctx, frame, now=305.0))


class Fix4WestWallAndEvacObstaclesTests(unittest.TestCase):
    def test_west_room_wall_blocks_clip_while_all_nodes_reachable(self):
        mg = MapGraph.load()
        self.assertFalse(bool(mg.walkable[320:361, 89:93].any()))
        self.assertTrue(bool(mg.walkable[314, 90]))
        res = mg.plan((88.0, 342.0), (98.0, 342.0))
        self.assertTrue(res["ok"], res.get("reason"))
        self.assertEqual(res["wall_clips"], 0)
        self.assertTrue(mg.verify_path_clear(res["waypoints"])["ok"])
        for wx, wy in res["waypoints"]:
            if 89.0 <= wx <= 92.0:
                self.assertLess(wy, 320.0)
        nodes = mg.list_nodes()
        self.assertEqual(len(nodes), 17)
        start_xy = mg.get_node("route_start")["xy"]
        for node in nodes:
            self.assertTrue(mg.plan(start_xy, node["xy"])["ok"], node.get("id"))
        mg_off = MapGraph.load(cfg={"west_room_wall_rects": ()})
        self.assertTrue(bool(mg_off.walkable[320:361, 89:93].any()))

    def test_evac_stuck_keeps_recent_obstacles_on_round_1_only(self):
        class _Nav:
            def __init__(self):
                self.dynamic_blocked = [(1, 1, 10), (2, 2, 10), (3, 3, 10)]
                self.obstacles = []
        nav = _Nav()
        c, ctx = _mk_ctl(
            pc_exit_return_enabled=True, evac_pc_no_legacy_handoff=True,
            evac_stuck_keep_obstacles_first_round_enabled=True,
            stuck_side_step_sec=0.0,
        )
        c._navigator = nav
        act = lambda *_a, **_kw: True
        with mock.patch.object(gr, "_hold_keys"):
            c._handle_evac_stuck(ctx, 100.0, act, {"motion": True}, None, "stuck")
            self.assertEqual(nav.dynamic_blocked, [(2, 2, 10), (3, 3, 10)])
            c._handle_evac_stuck(ctx, 105.0, act, {"motion": True}, None, "stuck")
            self.assertEqual(nav.dynamic_blocked, [])


class Fix5BagGlitchAndChestConfirmTests(unittest.TestCase):
    def test_backpack_reader_zeroes_sub_threshold_droplet_glitch(self):
        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        old_min = config.EXPLORE.get("bag_value_min_valid")
        try:
            config.EXPLORE["bag_value_min_valid"] = 100
            self.assertEqual(hud.BackpackReader(ocr=_FakeOcr(["60"])).read(img), 0)
            self.assertEqual(hud.BackpackReader(ocr=_FakeOcr(["1"])).read(img), 0)
            self.assertEqual(hud.BackpackReader(ocr=_FakeOcr(["5000"])).read(img), 5000)
            config.EXPLORE["bag_value_min_valid"] = 0
            self.assertEqual(hud.BackpackReader(ocr=_FakeOcr(["60"])).read(img), 60)
        finally:
            config.EXPLORE["bag_value_min_valid"] = old_min

    def test_mark_chest_confirmed_glitch_60_vs_wood_box_and_hunt_eligible(self):
        c, _ = _mk_ctl(chest_confirm_min_purple_delta=5000.0,
                       chest_confirm_bag_glitch_tol=100.0,
                       chest_low_delta_keep_hunt_eligible_enabled=True,
                       chest_hunt_icon_first=True)
        # 60->5000: water-droplet glitch overridden to 0->5000 (+1 purple)
        c._mark_chest_looted_confirmed((300.0, 200.0), 60, 5000)
        self.assertEqual(c._purple_looted, 1)
        # 60->2000: real wood box remains below 5000 threshold, NOT confirmed & NOT blacklisted from hunt
        c._mark_chest_looted_confirmed((450.0, 350.0), 60, 2000)
        self.assertEqual(c._purple_looted, 1)
        self.assertFalse(any(p == (450.0, 350.0) for p in c._looted_chest_coords))
        # D006 rollback restores legacy blacklisting
        c2, _ = _mk_ctl(chest_confirm_min_purple_delta=5000.0,
                        chest_confirm_bag_glitch_tol=0.0,
                        chest_low_delta_keep_hunt_eligible_enabled=False,
                        chest_hunt_icon_first=True)
        c2._mark_chest_looted_confirmed((300.0, 200.0), 60, 5000)
        self.assertEqual(c2._purple_looted, 0)
        self.assertIn((300.0, 200.0), c2._looted_chest_coords)


class Fix6PrepareLoadoutRecoveryTests(unittest.TestCase):
    def test_loadout_block_throttles_logs_and_recovers_after_timeout(self):
        st = ts.Prepare()
        ctx = _DummyCtx()
        ctx._percept.ui_mode = {"mode": "lobby"}
        old_lcfg = dict(config.LOADOUT)
        old_ready = dict(ts.READY)
        t = [100.0]
        try:
            ts.READY["repair"] = False
            config.LOADOUT.update(
                enabled=True, require_success=True,
                fail_block_log_interval_sec=15.0,
                fail_recover_retry_sec=30.0, fail_recover_max_rounds=2,
            )
            with mock.patch.object(ts.time, "time", side_effect=lambda: t[0]), \
                 mock.patch.object(st, "_confirm_empty_bag", return_value=False), \
                 mock.patch.object(st, "_run_loadout", return_value={"ok": True}):
                st.enter(ctx)
                ctx._idv_loadout_done = True
                ctx._idv_loadout_ok = False
                st.update(ctx)
                t[0] = 105.0
                st.update(ctx)
                t[0] = 116.0
                st.update(ctx)
                block_logs = [m for m in ctx.logs if "拦截「开始推演」" in m]
                self.assertEqual(len(block_logs), 2)
                t[0] = 131.0
                st.update(ctx)
                self.assertFalse(ctx._idv_loadout_done)
                self.assertIsNone(ctx._idv_loadout_ok)
                self.assertEqual(ctx._idv_loadout_attempts, 0)
                self.assertTrue(any("触发自愈重购" in m for m in ctx.logs))
        finally:
            config.LOADOUT.clear()
            config.LOADOUT.update(old_lcfg)
            ts.READY.clear()
            ts.READY.update(old_ready)

    def test_production_config_defaults_enabled(self):
        self.assertIs(config.GLOBAL_ROUTE["calib_deadlock_esc_enabled"], True)
        self.assertIs(config.GLOBAL_ROUTE["exit_safebox_loot_keep_trying_enabled"], True)
        self.assertEqual(config.GLOBAL_ROUTE["west_room_wall_rects"], ((89, 320, 92, 360),))
        self.assertIs(config.GLOBAL_ROUTE["exit_safebox_pitch_cap_enabled"], True)
        self.assertEqual(int(config.GLOBAL_ROUTE["exit_safebox_aim_recheck_max"]), 2)
        self.assertEqual(float(config.GLOBAL_ROUTE["chest_quota_hunt_abundant_extend_sec"]), 90.0)
        self.assertIs(config.GLOBAL_ROUTE["view_unknown_loop_recovery_enabled"], True)
        self.assertIs(config.FIGHT["fight_giveup_block_close_enabled"], True)
        self.assertIs(config.FIGHT["map_threat_nohit_suppress_enabled"], True)
        self.assertIs(config.INTERACT["chest_cancel_esc_prompt_override_enabled"], True)
        self.assertIs(config.SETTLE["submit_l_retry_enabled"], True)
        self.assertEqual(config.EXPLORE["bag_value_min_valid"], 100)


class Wave2CDec17ReliabilityTests(unittest.TestCase):
    """2026-12-17 Wave 2C：封缄柜仰角封顶、对准稳帧微调、充足预算补猎与 view_unknown 恢复链。"""

    def test_safebox_pitch_cap_prevents_sky_stacking_across_rearm_cycles(self):
        c, ctx = _mk_ctl(exit_prep_safebox_enabled=True, exit_safebox_sweep_max=1,
                         exit_safebox_retry_max=1, exit_safebox_retry_nudge_sec=0.0,
                         exit_safebox_retry_pitch_deg=-10.0, exit_safebox_pitch_cap_enabled=True,
                         exit_safebox_aim_recheck_max=0)
        c._safebox_probe = lambda _f: {"found": False}
        act = lambda _ctx, _lbl, _r, fn, *a, **kw: (fn(*a, **kw), True)[1]
        for cyc in range(5):
            c._begin_exit_submit_wait(ctx, 100.0 + cyc * 10, prep_room_confirmed=(cyc == 0))
            c._step_prep_safebox(ctx, 101.0 + cyc * 10, act, {"motion": True})
            c._step_prep_safebox(ctx, 102.0 + cyc * 10, act, {"motion": True})
        cum = 0.0
        for p in ctx.motion.pitches:
            cum += p
            self.assertGreaterEqual(cum, -10.5)
            self.assertLessEqual(cum, 0.5)
        # D006 rollback: exit_safebox_pitch_cap_enabled=False repeats -10.0 every cycle
        c2, ctx2 = _mk_ctl(exit_prep_safebox_enabled=True, exit_safebox_sweep_max=1,
                           exit_safebox_retry_max=1, exit_safebox_retry_nudge_sec=0.0,
                           exit_safebox_retry_pitch_deg=-10.0, exit_safebox_pitch_cap_enabled=False,
                           exit_safebox_aim_recheck_max=0)
        c2._safebox_probe = lambda _f: {"found": False}
        for cyc in range(3):
            c2._begin_exit_submit_wait(ctx2, 100.0 + cyc * 10, prep_room_confirmed=(cyc == 0))
            c2._step_prep_safebox(ctx2, 101.0 + cyc * 10, act, {"motion": True})
            c2._step_prep_safebox(ctx2, 102.0 + cyc * 10, act, {"motion": True})
        self.assertEqual(ctx2.motion.pitches, [-10.0, -10.0, -10.0])

    def test_safebox_aim_recheck_settles_and_nudges_before_resuming_sweep(self):
        c, ctx = _mk_ctl(exit_prep_safebox_enabled=True, exit_safebox_sweep_max=8,
                         exit_safebox_align_px=120.0, exit_safebox_aim_recheck_max=2,
                         settle_sec=0.0)
        probes = [
            {"found": True, "text": "封缄柜", "center": (30.0, 420.0), "pressable": False},
            {"found": False},
            {"found": False},
            {"found": True, "text": "封缄柜", "center": (950.0, 420.0), "pressable": False},
        ]
        c._safebox_probe = lambda _f: probes.pop(0) if probes else {"found": False}
        c._begin_exit_submit_wait(ctx, 100.0, prep_room_confirmed=True)
        act = lambda _ctx, _lbl, _r, fn, *a, **kw: (fn(*a, **kw), True)[1]
        c._step_prep_safebox(ctx, 101.0, act, {"motion": True})
        turns_after_aim = len(ctx.motion.turns)
        c._step_prep_safebox(ctx, 102.0, act, {"motion": True})
        self.assertEqual(len(ctx.motion.turns), turns_after_aim, "miss #1 must settle without +45 sweep")
        c._step_prep_safebox(ctx, 103.0, act, {"motion": True})
        self.assertAlmostEqual(ctx.motion.turns[-1], -18.0, places=1)
        c._step_prep_safebox(ctx, 104.0, act, {"motion": True})
        self.assertEqual(c._safebox_steps, 1)

    def test_hunt_abundant_remain_extends_budget_while_respecting_low_remain_guard(self):
        c, _ = _mk_ctl(chest_quota_hunt_budget_sec=90.0,
                       chest_quota_hunt_min_remain_sec=240.0,
                       chest_quota_hunt_abundant_extend_sec=90.0)
        c._hunt_active = True
        c._hunt_t0 = 100.0
        c._raid_deadline_at = 550.0
        c._queue = [{"id": "map_chest_h2", "kind": "xy", "xy": (369.0, 277.0), "hunt": True}]
        self.assertFalse(c._maybe_expire_chest_hunt(200.0), "elapsed=100s with remain=350s should continue")
        self.assertTrue(c._maybe_expire_chest_hunt(285.0), "elapsed=185s >= 180s extended cap must expire")
        c2, _ = _mk_ctl(chest_quota_hunt_budget_sec=90.0,
                        chest_quota_hunt_min_remain_sec=240.0,
                        chest_quota_hunt_abundant_extend_sec=90.0)
        c2._hunt_active = True
        c2._hunt_t0 = 100.0
        c2._raid_deadline_at = 330.0
        self.assertTrue(c2._maybe_expire_chest_hunt(195.0), "remain=135s < 150s must expire immediately")

    def test_view_unknown_loop_triggers_open_map_recovery_and_d006_off(self):
        c, ctx = _mk_ctl(open_map_recovery_enabled=True, view_unknown_loop_recovery_enabled=True,
                         open_map_recovery_guard_sec=0.0)
        act = lambda _ctx, _lbl, _r, fn, *a, **kw: True
        called = []
        c._open_map_recovery = lambda _c, _n, _a, _rd: (called.append(True), {})[1]
        c._after_locate_failure(100.0, "view_unknown_loop", ctx=ctx, act=act, ready={"nav_map": True})
        self.assertEqual(len(called), 1)
        c2, ctx2 = _mk_ctl(open_map_recovery_enabled=True, view_unknown_loop_recovery_enabled=False)
        called2 = []
        c2._open_map_recovery = lambda _c, _n, _a, _rd: (called2.append(True), {})[1]
        c2._after_locate_failure(100.0, "view_unknown_loop", ctx=ctx2, act=act, ready={"nav_map": True})
        self.assertEqual(called2, [])

    def test_prepare_post_round_ignores_unknown_in_match_handoff(self):
        from types import SimpleNamespace
        from unittest import mock
        import config as cfg
        import tasks.states as ts

        def _make_ctx(rounds):
            p = SimpleNamespace(
                ui_mode={"mode": "unknown"},
                settle={"found": False, "keys": []},
                radar_present=True, guides=[], arrow=None, eye=None, hud_alive=False,
            )
            return SimpleNamespace(
                rounds=rounds, frame=None, quota=None,
                perceive=lambda: p, log=lambda _m: None,
            )

        new_settle = dict(cfg.SETTLE, post_round_skip_unknown_in_match_enabled=True)
        with mock.patch.object(ts.config, "SETTLE", new_settle), \
                mock.patch.object(ts, "in_match", return_value=True):
            st = ts.Prepare()
            st._entered_at = 0.0
            self.assertIsNone(st.update(_make_ctx(rounds=1)))
            self.assertEqual(st.update(_make_ctx(rounds=0)), "Explore")

        old_settle = dict(cfg.SETTLE, post_round_skip_unknown_in_match_enabled=False)
        with mock.patch.object(ts.config, "SETTLE", old_settle), \
                mock.patch.object(ts, "in_match", return_value=True):
            self.assertEqual(ts.Prepare().update(_make_ctx(rounds=1)), "Explore")


if __name__ == "__main__":
    unittest.main()
