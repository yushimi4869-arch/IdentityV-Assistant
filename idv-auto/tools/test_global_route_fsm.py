# -*- coding: utf-8 -*-
"""P4 全局路线控制器离线回归（零设备、零睡眠注入）。"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from core import hud
from core.map_graph import MapGraph

from core.global_route import (GlobalRouteController, DOOR_OPEN, NAV_CLOSE, NAV_OPEN,
                               NAV_OPEN_WAIT, NAV_WALK, STUCK_3D_ESCAPE,
                               CHEST_NATIVE,
                               Q_APPROACH, Q_AIM,
                               Q_LOOT, Q_START, Q_TRIGGER, Q_WAIT, Q_SWEEP,
                               EVAC_HANDOFF, FALLBACK_COOLDOWN, controller, reset,
                               EXIT_DOOR, EXIT_OUTDOOR_CONFIRM, EXIT_OUTDOOR_WALK,
                               EXIT_SUBMIT_WAIT, EVAC_NATIVE, _hold_keys)


class FakeMotion:
    def __init__(self):
        self.events = []

    def move(self, forward=0, strafe=0, run=False):
        self.events.append(("move", forward, strafe, run))

    def stop(self):
        self.events.append(("stop",))

    def turn_deg(self, deg, human=False):
        self.events.append(("turn_deg", deg))


class FakeInput:
    def __init__(self):
        self.events = []
        self.right_clicks = []
        # ★ 2026-12-07 b33：统一奔跑切换键 —— 中键/侧键实参记录。
        self.mouse_clicks = []

    def key_tap(self, key, **kw):
        self.events.append(("key_tap", key))

    def tap(self, x, y, **kw):
        self.events.append(("tap", (x, y)))

    def right_click(self, *a, **kw):
        # ★ 2026-12-05 fix_b8：开图期自愈要带中心坐标/hold_ms，记录实参供断言。
        self.events.append(("right_click",))
        self.right_clicks.append((tuple(a), dict(kw)))

    def mouse_click(self, button="right", x=None, y=None, hold_ms=70):
        self.events.append(("mouse_click", button))
        self.mouse_clicks.append((button, x, y, hold_ms))

    def move_cursor(self, x, y, human=False):
        self.events.append(("move_cursor", (x, y)))


class FakeCtx:
    def __init__(self, frame=None, door=None, nav_button=None, badge=None,
                 submit=None, settle=None):
        self.frame = frame if frame is not None else object()
        self.motion = FakeMotion()
        self.inp = FakeInput()
        self.logs = []
        self.entry_node_done = True
        self._door = door or {}
        self._nav_button = nav_button or {"found": False}
        self._submit = submit or {"found": False}
        self._settle = settle or {"found": False}
        self._badge = badge
        self.grabs = 0

    def log(self, msg):
        self.logs.append(msg)

    def grab(self):
        self.grabs += 1

    def badge(self):
        return self._badge

    def perceive(self):
        return types.SimpleNamespace(door=self._door, nav_button=self._nav_button,
                                     submit=self._submit, settle=self._settle,
                                     backpack_value=None)


class FakeMapReader:
    def __init__(self, found=True, chests=None, view="fullview",
                 center=(1068, 746), area=None, player_on=True):
        self.found = found
        self.view = view
        self.center = center
        self.area = area
        self.player_on = player_on
        self._chests = chests or []

    def read_location(self, _frame, roi=None):
        player = None
        if self.player_on:
            player = {"center": self.center}
            if self.area is not None:
                player["area"] = self.area
        return {"found": self.found, "view": self.view, "player": player}

    def chests(self, _frame, view=None):
        return list(self._chests)


class _RatioMask:
    """只实现生产纹理闸用到的 sum()/size，避免 unittest 依赖 numpy。"""

    def __init__(self, ratio, size=10000):
        self._ratio = float(ratio)
        self.size = int(size)

    def sum(self):
        return self._ratio * self.size


class _FullviewTextureMapReader(FakeMapReader):
    def __init__(self, room_sum=0.0, floor_ratio=0.003, **kw):
        super().__init__(**kw)
        self.room_sum = float(room_sum)
        self.floor_ratio = float(floor_ratio)
        self.rooms_calls = 0
        self.mask_calls = 0

    def rooms(self, _frame):
        self.rooms_calls += 1
        if self.room_sum <= 0:
            return []
        return [{"area": self.room_sum}]

    def mask(self, _frame):
        self.mask_calls += 1
        return _RatioMask(self.floor_ratio)


class FakePanelReader:
    """「导航至出口」按钮存在性：室外 False，室内 True。"""

    def __init__(self, found=False):
        self.found = bool(found)

    def read(self, _frame):
        return {"found": self.found, "score": 1.0 if self.found else 0.0}


class FakeLandmarkReader:
    """室外地图锚点：offset = 屏幕 − base（测试里默认 0，base 与屏幕同坐标）。"""

    def __init__(self, offset=(0.0, 0.0), found=True):
        self.offset = tuple(offset)
        self.found = bool(found)
        self.calls = []

    def read(self, _frame, map_view=None, pin=None):
        self.calls.append(pin)
        return {"found": self.found, "offset": self.offset,
                "pinned": False, "solo": False, "reason": "test"}


class ExitWalkAct:
    """零睡眠动作桩：`_hold_keys` 按实测向量平移假地图玩家标记，其余只记录。"""

    VEC = {"w": (24.0, -6.0), "s": (-24.0, 6.0),
           "a": (-6.0, -24.0), "d": (6.0, 24.0)}

    def __init__(self, reader, hide_below_x=None):
        self.reader = reader
        self.hide_below_x = hide_below_x
        self.calls = []
        self.walk_labels = []

    def __call__(self, ctx, label, ready, fn=None, *args, **kwargs):
        self.calls.append((label, getattr(fn, "__name__", ""), args))
        if fn is _hold_keys:
            keys, dur = list(args[1]), float(args[2])
            dx = dy = 0.0
            for k in keys:
                v = self.VEC.get(k, (0.0, 0.0))
                dx += v[0] * (dur / 0.6)
                dy += v[1] * (dur / 0.6)
            self.reader.center = (float(self.reader.center[0]) + dx,
                                  float(self.reader.center[1]) + dy)
            self.walk_labels.append(label)
            if self.hide_below_x is not None \
                    and self.reader.center[0] <= self.hide_below_x:
                self.reader.player_on = False
        elif fn is not None:
            # key_tap / turn_deg / move_cursor 等零睡眠动作照常执行（便于断言）。
            fn(*args, **kwargs)
        return True

    def chests(self, _frame, view=None):
        return list(self._chests)


class FakeAligner:
    def __init__(self, fail=False, obs=None, reason="test_fail"):
        self.fail = fail
        self.reason = reason
        self.obs = obs or {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                           "player_screen": (960.0, 540.0)}
        self.calls = []

    def locate(self, _frame, moving=True, **kw):
        self.calls.append(kw)
        if self.fail:
            return {"ok": False, "reason": self.reason}
        return dict(self.obs)


class FakeNavigator:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.goals = []

    def set_goal(self, start, spec):
        self.goals.append((start, spec))
        return {"ok": True}

    def step(self, _obs):
        if self.results:
            return self.results.pop(0)
        return {"status": "hold_stop", "keys": []}


class FakeQ:
    def __init__(self, target=None, sniff=False):
        self.target = target
        self.sniff = sniff

    def is_sniff_active(self, _frame):
        return self.sniff

    def read(self, _frame, skip_vase=True):
        return {"active": True, "total_value": 5000,
                "targets": [self.target] if self.target else [],
                "best_target": self.target, "pickup_panel": False}


class FakeGraph:
    def __init__(self, nodes=None):
        self.nodes = nodes or {}

    def get_node(self, node_id):
        return self.nodes.get(node_id)

    def list_nodes(self, kind=None):
        return [n for n in self.nodes.values() if kind is None or n.get("kind") == kind]


def _cfg(**kw):
    c = dict(config_overrides)
    c.update(kw)
    return c


# 基础配置：把所有等待都归零，保证离线测试不睡眠
config_overrides = dict(
    open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
    step_sec=0.0, settle_sec=0.0,
    cursor_safe_xy=(960, 120), map_chest_intercept=False,
    map_chest_dedup_px=35.0, door_check_radius_px=35.0, door_check_cd_sec=0.0,
    q_scan_enabled=True, q_scan_cd_sec=0.0, q_scan_settle_sec=0.0,
    q_scan_check_sniff=True, q_skip_vase=True, q_align_dead_px=110.0,
    q_px_per_deg=35.0, q_max_turn_deg=35.0, q_approach_sec=0.0,
    q_approach_max_steps=2, q_sweep_deg=90.0, q_sweep_views=2,
    room_loot_budget_sec=0.0, max_target_retries=3,
    locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
    evac_open_gate=True, time_budget_sec=0.0, loot_targets=(("room", (100, 100)),),
    # 绿3.5 默认只在 Green35SubrouteTests 显式开启；旧 FSM 用例保持旧行为（D006）。
    green35_subroute_enabled=False, chest_unlooted_reopen_map_enabled=False,
    # ★ 2026-12-04 215651 D006：旧用例保持旧行为（增量只认 1000 / exit 卡死直接放弃 /
    #   同点连环跳过不熔断）。新行为只在 Fix215651Green35TrapTests 显式开启。
    chest_confirm_min_purple_delta=0.0,
    green35_exit_recovery_enabled=False,
    green35_exit_recovery_max=3,
    same_spot_cascade_break_enabled=False,
    # ★ 2026-12-04 150928 D006：旧用例保持旧行为（pri>=2 放行/照记交接），
    #   新行为只在 Fix150928QMapChestPriorityTests 显式开启两开关。
    q_map_chest_require_big_chest=False,
    q_chest_handoff_require_big_chest=False,
    # ★ 2026-12-04 174549 D006：旧用例保持旧行为（锚点队列空即 loot_done 直撤）。
    #   新行为只在 Fix174549R2QuotaHuntTests 显式开启 chest_quota_hunt_enabled。
    chest_quota_hunt_enabled=False,
    chest_quota_hunt_min_remain_sec=240.0,
    chest_quota_hunt_budget_sec=90.0,
    chest_quota_hunt_max_rooms=4,
    # ★ 2026-12-04 194501 D006：旧用例保持旧行为（同坐标照记 / 4.5s 旧节奏 / 旧开门上限）。
    #   新行为只在 Fix194501EvacPressureAndDedupTests 显式开启三开关。
    chest_handoff_dedup_enabled=False,
    evac_time_pressure_enabled=False,
    evac_time_pressure_remain_sec=240.0,
    evac_pressure_stuck_sec=2.5,
    evac_pressure_replan_max=1,
    evac_pressure_door_max=1,
    stuck_tuning_enabled=False,
    # ★ 2026-12-04 210844 D006：旧用例保持旧行为（不重断言奔跑 / 不开净进展看门狗 /
    #   stall 不要求全览图标证据）。新行为只在 Fix210844SpeedBatchTests 显式开启三开关。
    outdoor_run_reassert_enabled=False,
    stuck_net_progress_enabled=False,
    door_stall_require_icon_enabled=False,
    stuck_net_progress_sec=12.0,
    stuck_net_progress_px=15.0,
    # ★ 2026-12-04 223804 D006：旧用例保持旧行为（门框角侧滑关 / 窗外盲 F 不抑制 /
    #   same_spot 仍深退）。新行为只在 Fix223804DoorCornerTests 显式开启。
    door_corner_slide_enabled=False,
    door_corner_slide_steps=3,
    door_corner_slide_rounds=2,
    door_blind_f_require_window=False,
    same_spot_turn_escape_enabled=False,
    # ★ 2026-12-05 fix012126 D006：旧用例保持旧行为（箱点口袋不清圆 / 名额按插队
    #   次数消耗 / 补猎纯锚点候选）。新行为只在 Fix012126ChestPocketTests 显式开启。
    chest_pocket_clear_enabled=False,
    chest_pocket_clear_radius_px=45.0,
    chest_pocket_clear_min_gate=2,
    chest_intercept_quota_counts_confirmed=False,
    chest_hunt_icon_first=False,
    # ★ 2026-12-05 fix_b8 D006：旧用例保持旧行为（开图期直接 return，不补右键）。
    #   新行为只在 FixB8RunRefreshMapCycleTests 显式开启。
    run_refresh_map_close_enabled=False,
    run_refresh_walk_sec=6.0,
    run_refresh_cooldown_sec=20.0,
    # ★ 2026-12-05 idv_b13_stability D006：旧用例保持旧行为（18s 硬超时按逼近全程 /
    #   同门不额外长冷却 / 无威胁一拍即解除）。新行为只在 FixB13StabilityTests 显式开启。
    door_sweep_budget_sec=0.0,
    door_timeout_block_count=0,
    door_timeout_block_ttl_sec=0.0,
    fight_clear_confirm_ticks=1,
    # ★ 2026-12-05 fix_b8v2 D006：旧用例保持 b8 行为（关图后不读图标直接点右键）。
    #   图标权威只在 FixB8RunRefreshMapCycleTests 显式开启。
    run_refresh_icon_check_enabled=False,
    # ★ 2026-12-05 idv_b14_mapview_alignment D006：旧用例保持旧行为
    #   （不锁全览 / 不压粗定位步长 / 不前进路点）；新行为只在
    #   MapViewAlignmentGateTests / ApproxPriorStepCapTests / WaypointAdvanceTests 开启。
    locate_require_fullview=False,
    approx_prior_max_step_sec=0.0,
    approx_prior_reopen_next=False,
    approx_prior_max_consecutive=2,
    wp_advance_when_blocked=False,
    wp_advance_max_per_goal=3,
    wp_advance_stall_ticks=2,
    wp_advance_near_px=16.0,
    # ★ 2026-12-05 idv_b15_stall_door_icon D006：旧用例保持旧行为（卡死点旁无图节点
    #   的关门图标不参与开门）；新行为只在 FixB15StallDoorIconTests 显式开启。
    door_stall_icon_enabled=False,
    # ★ 2026-12-07 b34 D006：旧用例保持旧行为（unknown 视图无限重开 / 扫视预算
    #   用 tick 入口 now / 逼近门前不转向）。新行为只在 FixB34DoorDebridgeFaceTests
    #   显式开启；金盘 2x2 去桥接由 hud 直读全局配置，同类内 patch.dict 回退。
    fullview_unknown_max_retries=0,
    door_sweep_clock_fresh_enabled=False,
    door_face_before_approach_enabled=False,
    door_face_min_deg=35.0,
    # ★ 2026-12-07 b31 D006：旧用例保持旧行为（迎战不顺延目标超时 / 补猎纯旧候选
    #   且锚点补猎仍重试）。新行为只在 FixB31FightTimeoutAndHuntTests 显式开启。
    target_timeout_pause_on_fight_enabled=False,
    chest_hunt_filter_smart_enabled=False,
    chest_hunt_looted_room_deprioritize_enabled=False,
    chest_hunt_no_retry_enabled=False,
    # ★ 2026-12-16 b39 D006：旧用例保持旧行为；六修专项覆盖见 tools/test_reliability_99.py。
    calib_deadlock_esc_enabled=False,
    exit_safebox_loot_keep_trying_enabled=False,
    evac_stuck_keep_obstacles_first_round_enabled=False,
    west_room_wall_rects=(),
    chest_confirm_bag_glitch_tol=0.0,
    chest_low_delta_keep_hunt_eligible_enabled=False,
    fight_giveup_block_close_enabled=False,
    map_threat_nohit_suppress_enabled=False,
    # ★ 2026-12-20 b49 D006：旧用例保持旧行为（不开盲扫脱困，直接走旧 STUCK_3D_ESCAPE）。
    #   新行为只在 B49IndoorBlindSweepTests 显式开启。
    stuck_blind_sweep_enabled=False,
)

# ★ 2026-12-01 lead（210342 三问题 · D006）：旧 FSM 用例保持旧行为的开关键集合。
#   新行为只在 ThreeIssue210342Tests 显式开启；其余旧用例逐项回退等价。
LEGACY_210342 = dict(
    door_approach_verify_no_progress_break=False,
    door_stuck_inject_enabled=True,
    q_loot_mark_looted_enabled=True,
    map_threat_require_map_open=False,
    map_threat_require_player=False,
    map_threat_min_dist_px=0.0,
    p4_force_on_map_red_require_radar=False,
    # ★ 143153 B1/C：旧 FSM 用例保持旧行为（预转向关 / 左前绕行退避关）。
    pre_turn_on_right_enabled=False,
    stuck_prefer_left_forward_enabled=False,
    # ★ 223804 D006：旧门/卡死用例显式关新开关（侧滑/窗外盲F/同点转角），逐项旧行为。
    door_corner_slide_enabled=False,
    door_blind_f_require_window=False,
    same_spot_turn_escape_enabled=False,
    # ★ 2026-12-05 idv_b13_stability D006：旧用例显式关新开关（扫视独立预算 /
    #   同门连续超时冷却 / 无威胁解除滞回），逐项旧行为。
    door_sweep_budget_sec=0.0,
    door_timeout_block_count=0,
    door_timeout_block_ttl_sec=0.0,
    fight_clear_confirm_ticks=1,
    # ★ 2026-12-16 b39 D006：同步合入 LEGACY_210342，隔离自建 dict 的历史测试类。
    calib_deadlock_esc_enabled=False,
    exit_safebox_loot_keep_trying_enabled=False,
    evac_stuck_keep_obstacles_first_round_enabled=False,
    west_room_wall_rects=(),
    chest_confirm_bag_glitch_tol=0.0,
    chest_low_delta_keep_hunt_eligible_enabled=False,
    fight_giveup_block_close_enabled=False,
    map_threat_nohit_suppress_enabled=False,
    # ★ 2026-12-20 b49 D006：旧用例保持旧行为（不开盲扫脱困，直接走旧 STUCK_3D_ESCAPE）。
    #   新行为只在 B49IndoorBlindSweepTests 显式开启。
    stuck_blind_sweep_enabled=False,
)
config_overrides.update(LEGACY_210342)


class GlobalRouteFSMTests(unittest.TestCase):
    def _ctl(self, *, map_found=True, nav=None, q=None, locate_fail=False,
             locate_reason="test_fail", nodes=None, **cfg):
        ctx = FakeCtx()
        opened = []
        closed = []

        def open_fn(_ctx, _act):
            opened.append(True)
            return True

        def close_fn(_ctx, _act):
            closed.append(True)
            return True

        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(nodes or {"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(fail=locate_fail, reason=locate_reason),
            map_reader=FakeMapReader(found=map_found),
            q_reader=q or FakeQ(), navigator=nav or FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn, clock=lambda: 100.0,
            log=ctx.log)
        c._open_calls = opened
        c._close_calls = closed
        return c, ctx

    def test_open_clicks_fullview_and_parks_cursor(self):
        c, ctx = self._ctl()
        # 模拟“开图默认 myloc”：第一次点击后钉位仍在 → 冷却后必须补切一次
        c.map_reader.center = (1086, 539)
        c.map_reader.area = 87
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        c.tick(ctx, 1.0, act, ready={"nav_map": True, "motion": True, "q_scan": True})
        self.assertTrue(c._open_calls)
        names = [e[0] for e in ctx.inp.events]
        self.assertGreaterEqual(names.count("tap"), 2)  # 全览 + 疑似 myloc 复核补切
        self.assertIn("move_cursor", names)
        self.assertGreaterEqual(ctx.grabs, 1)  # 点全览后必须重抓，否则读到旧 myloc
        self.assertTrue(c.map_open)

    def test_open_map_regrabs_after_fullview_so_old_myloc_not_read(self):
        """真机第二轮死循环：open_map 闭环停在 myloc，点全览后不重抓 ⇒ 3 次退避。"""
        class _Frame:
            def __init__(self, view):
                self.view = view

        class _ViewReader:
            def read_location(self, frame, roi=None):
                return {"found": True, "view": frame.view,
                        "player": {"center": (960, 540)}}

        ctx = FakeCtx()
        ctx.frame = _Frame("myloc")

        def _grab():
            ctx.grabs += 1
            ctx.frame = _Frame("fullview")

        ctx.grab = _grab
        c = GlobalRouteController(
            cfg=_cfg(), graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=_ViewReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda _ctx, _act: True,
            close_map_fn=lambda _ctx, _act: True, clock=lambda: 100.0)
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 1.0, act, ready=ready)          # NAV_OPEN：开图 + 点全览 + 重抓
        self.assertEqual(ctx.frame.view, "fullview")
        self.assertEqual(c.phase, NAV_OPEN_WAIT)
        c.tick(ctx, 1.0, act, ready=ready)          # 旧代码这里必读 myloc → 连续 3 次退避
        self.assertEqual(c.phase, NAV_WALK)

    def test_view_pin_small_marker_is_rejected_as_myloc(self):
        """03_tap_mylocation 实锤：view 假阳 fullview，但玩家钉位、小面积。"""
        nodes = {"route_start": {"id": "route_start", "kind": "start",
                                 "source_xy": (1068.0, 746.0),
                                 "xy": (285.0, 509.0)}}
        c, ctx = self._ctl(nodes=nodes)
        c.map_reader.view = "fullview"
        c.map_reader.center = (1086, 539)
        c.map_reader.area = 87
        data = c._read_location(ctx)
        self.assertFalse(data["found"])
        self.assertEqual(data["view"], "myloc_pin")
        self.assertIsNone(c._screen_prior(ctx.frame))
        # 正常全览玩家（非钉位）不被误杀
        c.map_reader.center = (1066, 799)
        c.map_reader.area = 81
        self.assertTrue(c._read_location(ctx)["found"])
        self.assertEqual(c._screen_prior(ctx.frame), (283.0, 562.0))

    def test_locate_prior_seeds_route_start_then_tracks_last_obs(self):
        nodes = {"route_start": {"id": "route_start", "kind": "start",
                                 "source_xy": (1068.0, 746.0),
                                 "xy": (285.0, 509.0)},
                 "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}
        c, ctx = self._ctl(nodes=nodes)
        act = lambda *a, **kw: True
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        c.tick(ctx, 10.0, act)
        self.assertEqual(c._aligner.calls[0]["prior_xy"], (285.0, 509.0))
        self.assertEqual(c._aligner.calls[0]["prior_radius_px"], 100.0)
        # 玩家标记可用时，先验直接由屏幕坐标换算；标记缺失才回落到上一拍定位
        c.map_reader.found = False
        c._need_goal = False
        c.tick(ctx, 11.0, act)
        self.assertEqual(c._aligner.calls[1]["prior_xy"], (285.0, 509.0))
        c._need_goal = False
        c.tick(ctx, 12.0, act)
        self.assertEqual(c._aligner.calls[2]["prior_xy"], (300.0, 400.0))

    def test_prior_mismatch_falls_back_to_screen_prior(self):
        # 2026-11-25 真机：早局全览只揭示入口，MapAlign 报 prior_mismatch，
        # 但全览盘心+固定平移量仍可用；必须继续走而不是门口开关图死循环。
        c, ctx = self._ctl(locate_fail=True, locate_reason="prior_mismatch",
                           nodes={"route_start": {"id": "route_start", "kind": "start",
                                                  "source_xy": (1068.0, 746.0),
                                                  "xy": (285.0, 509.0)},
                                  "exit": {"id": "exit", "kind": "exit",
                                           "xy": (296.0, 562.0)}})
        obs = c._locate(ctx)
        self.assertTrue(obs["ok"])
        self.assertEqual(obs["mode"], "screen_prior")
        self.assertAlmostEqual(obs["x"], 285.0)
        self.assertAlmostEqual(obs["y"], 509.0)
        self.assertEqual(c._prior_xy, (285.0, 509.0))

    def test_d006_switch_short_circuits(self):
        c, ctx = self._ctl(evac_via_astar=False)
        act = lambda *a, **kw: True
        handled, nxt = c.tick(ctx, 1.0, act)
        self.assertFalse(handled)
        self.assertIsNone(nxt)

    def test_locate_failure_backs_off_to_fallback(self):
        c, ctx = self._ctl(locate_fail=True)
        act = lambda *a, **kw: True
        for i in range(3):
            c.phase = NAV_WALK
            c._map_open = True
            c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
            c._need_goal = False
            c.tick(ctx, 10.0 + i, act)
        self.assertEqual(c.phase, FALLBACK_COOLDOWN)
        # 退避期间不接管，交 Explore 走安全兜底
        handled, _ = c.tick(ctx, 10.5, act)
        self.assertFalse(handled)

    def test_map_chest_interception_queues_before_target(self):
        c, ctx = self._ctl(map_chest_intercept=True,
                           nodes={"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}})
        c.phase = NAV_CLOSE
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._map_reader = FakeMapReader(chests=[{"center": (1200, 600), "score": 0.9}])
        act = lambda *a, **kw: True
        c.tick(ctx, 20.0, act)
        self.assertTrue(c._target["id"].startswith("map_chest_"),
                        "紫箱必须立即成为当前目标，而不是只塞进队列等原目标跑完")

    def test_map_chest_cap_is_two(self):
        """一局最多 2 个紫箱；超过的检出点不再插队。"""
        c, ctx = self._ctl(map_chest_intercept=True, purple_chest_max=2)
        c.phase = NAV_CLOSE
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._map_reader = FakeMapReader(chests=[
            {"center": (1100, 500), "score": 0.9},
            {"center": (1300, 500), "score": 0.8},
            {"center": (1500, 500), "score": 0.7},
        ])
        c._purple_added = 1
        c._intercept_chests(ctx)
        self.assertEqual(c._purple_added, 2, "cap=2：已有 1 个时只许再加 1 个")
        self.assertTrue(c._target["id"].startswith("map_chest_"))

    def test_statue_arrival_marks_muse_pending(self):
        """绿4雕像到达 ⇒ 关图后走 statue.interact_statue，不交给 Q/Loot。"""
        c, ctx = self._ctl()
        c._target = {"id": "statue", "kind": "node"}
        c._phase_after_arrival(ctx, None, {}, None)
        self.assertTrue(c._muse_pending)
        self.assertEqual(c.phase, NAV_CLOSE)

    def test_q_scan_then_loot_handoff(self):
        target = {"name": "古董柜", "kind": "big_chest", "priority": 3,
                  "value": 5000, "center": (960, 400), "box": (860, 360, 1060, 440),
                  "dx_px": 0, "dx_norm": 0.0, "is_purple": True}
        c, ctx = self._ctl(q=FakeQ(target=target), q_badge_early_loot=False)
        ctx._badge = {"found": True, "center": (960, 500)}
        c.phase = Q_START
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_t0 = 0.0
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        # Q_TRIGGER → Q_WAIT
        c.tick(ctx, 1.0, act)
        # Q_WAIT → Q_AIM
        c.tick(ctx, 2.0, act)
        # Q_AIM（dx 落在死区）→ Q_APPROACH
        c.tick(ctx, 3.0, act)
        # Q_APPROACH 看到 F 徽章 → 交 Loot
        handled, nxt = c.tick(ctx, 4.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot")
        self.assertEqual(c.phase, Q_LOOT)
        self.assertTrue(getattr(ctx, "q_loot_badge", None),
                        "Q_APPROACH 必须把当拍徽章作为一次性票据交给 Loot")

    def test_q_scan_ignores_plain_item(self):
        """★ 2026-11-25 真机：QScan 的 generic item（沙漏/深索）不该占用对准预算。"""
        target = {"name": "沙漏", "kind": "item", "priority": 1, "value": None,
                  "center": (960, 400), "box": (900, 380, 1020, 420),
                  "dx_px": 0, "dx_norm": 0.0, "is_purple": False}
        c, ctx = self._ctl(q=FakeQ(target=target), q_badge_early_loot=False)
        c.phase = Q_START
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_t0 = 0.0
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        for t in (1.0, 2.0, 3.0, 4.0):
            c.tick(ctx, t, act)
        self.assertIsNone(c._q_target, "普通 item 不能被选为 Q 目标")
        self.assertNotEqual(c.phase, Q_AIM)

    def test_q_approach_false_badge_does_not_handoff(self):
        """★ 2026-11-25 真机：badge found=False 但 center 非空时，
        Q_APPROACH 不能把它当有效徽章交 Loot（否则 Loot 一次 F 都不按）。"""
        target = {"name": "古董柜", "kind": "big_chest", "priority": 3,
                  "value": 5000, "center": (960, 400), "box": (860, 360, 1060, 440),
                  "dx_px": 0, "dx_norm": 0.0, "is_purple": True}
        c, ctx = self._ctl(q=FakeQ(target=target), q_badge_early_loot=False)
        ctx._badge = {"found": False, "score": 0.51, "center": (960, 500)}
        c.phase = Q_START
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_t0 = 0.0
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        c.tick(ctx, 1.0, act)
        c.tick(ctx, 2.0, act)
        c.tick(ctx, 3.0, act)
        c.tick(ctx, 4.0, act)
        for t in (5.0, 6.0, 7.0, 8.0):
            handled, nxt = c.tick(ctx, t, act)
            self.assertTrue(handled)
            self.assertIsNone(nxt, "found=False 的徽章不能进入 Loot 交接")
        self.assertFalse(getattr(ctx, "q_loot_badge", None),
                         "found=False 的徽章不能进入 Loot 交接")

    def test_q_wait_badge_after_approach_hands_loot_without_dropping_target(self):
        """★ 2026-11-29 真机缺陷 2：Q_APPROACH 迈步后回 Q_WAIT，已出 F 徽章必须
        先交 Loot —— 即使 QScan 这一拍已读不到高亮目标（best_target=None）。"""
        c, ctx = self._ctl(q=FakeQ(target=None), inventory_enabled=False,
                           q_approach_sec=0.8, q_scan_settle_sec=0.0,
                           q_aim_settle_sec=0.0)
        ctx._badge = {"found": True, "center": (960, 500)}
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = {"name": "有些陈旧的本箱", "kind": "big_chest",
                       "priority": 3, "dx_px": 0}
        c._q_steps = 1
        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c.phase = Q_WAIT
        act = lambda *a, **kw: True
        handled, nxt = c._tick_q(ctx, 10.0, act, {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot", "已贴近出徽章 → 必须直接交 Loot")
        self.assertEqual(c.phase, Q_LOOT)
        self.assertTrue(getattr(ctx, "q_loot_badge", None),
                        "Q_WAIT 的当拍徽章必须作为一次性票据交给 Loot")

    def test_q_wait_reacquires_in_place_then_sweeps_and_d006_rollback(self):
        """★ 2026-11-29 真机缺陷 2：高亮消退先原地保持朝向重按 Q（不转向），
        重按后仍无目标才切 Q_SWEEP；q_reacquire_max=0（D006）直接切 Q_SWEEP。"""
        c, ctx = self._ctl(q=FakeQ(target=None), inventory_enabled=False,
                           q_reacquire_max=1, q_scan_cd_sec=0.0,
                           q_scan_settle_sec=0.0, q_aim_settle_sec=0.0,
                           q_approach_sec=0.8)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = {"name": "有些陈旧的本箱", "kind": "big_chest", "priority": 3}
        c._q_steps = 1
        c._q_key_at = 8.0
        c._q_last_scan = 8.0
        c._q_wait_need = 0.0
        c.phase = Q_WAIT

        def act(ctx_, label, ready, fn=None, *a, **kw):
            return fn(*a, **kw) if fn is not None else True

        c._tick_q(ctx, 10.0, act, {"motion": True, "q_scan": True}, None)
        self.assertEqual(c.phase, Q_TRIGGER, "无徽章 + 高亮消退 → 先回 Q_TRIGGER 重按")
        self.assertEqual(c._q_reacquire_used, 1)
        self.assertIn("原地重按 Q", "\n".join(ctx.logs))
        self.assertFalse(any(e[0] == "turn_deg" for e in ctx.motion.events),
                         "原地重按 Q 绝不允许转向（否则目标直接看丢）")
        self.assertEqual(c._q_last_scan, 8.0,
                         "冷却基准应沿用上次真实按 Q 的时间，避免再空等 q_scan_cd_sec")

        c._tick_q(ctx, 10.2, act, {"motion": True, "q_scan": True}, None)
        self.assertEqual(c.phase, Q_WAIT)
        self.assertIn(("key_tap", "q"), ctx.inp.events)

        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c._tick_q(ctx, 10.4, act, {"motion": True, "q_scan": True}, None)
        self.assertEqual(c.phase, Q_SWEEP, "重按后仍无目标 → 才切 Q_SWEEP")
        self.assertIsNone(c._q_target)

        # D006 回退：q_reacquire_max=0 → 高亮消退直接切 Q_SWEEP（不重按）
        c0, ctx0 = self._ctl(q=FakeQ(target=None), inventory_enabled=False,
                             q_reacquire_max=0, q_scan_settle_sec=0.0,
                             q_aim_settle_sec=0.0)
        c0._q_target = {"name": "箱", "priority": 3}
        c0._q_steps = 1
        c0._q_last_scan = 0.0
        c0._q_wait_need = 0.0
        c0.phase = Q_WAIT
        c0._tick_q(ctx0, 10.0, act, {"motion": True, "q_scan": True}, None)
        self.assertEqual(c0.phase, Q_SWEEP)
        self.assertNotIn(("key_tap", "q"), ctx0.inp.events)

    def test_time_budget_requests_evac(self):
        c, ctx = self._ctl(time_budget_sec=1.0, evac_on_timeout=True)
        c._started_at = 0.0
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c.phase = NAV_WALK
        c._map_open = True
        act = lambda *a, **kw: True
        c.tick(ctx, 10.0, act)
        self.assertTrue(c.evac_mode)
        self.assertEqual(c._target["id"], "exit")

    def test_target_timeout_skips_stuck_target(self):
        """★ 2026-11-25 真机：雕像跑了 178s 没到，单目标超时必须换下一个。"""
        c, ctx = self._ctl(target_timeout_sec=1.0,
                           nodes={"room": {"id": "room", "kind": "xy",
                                          "xy": (100.0, 100.0)},
                                  "exit": {"id": "exit", "kind": "exit",
                                           "xy": (296.0, 562.0)}})
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._target_t0 = 1.0
        c._need_goal = False
        c._aligner.obs = {"ok": True, "x": 90.0, "y": 90.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c._last_obs = {"ok": True, "x": 90.0, "y": 90.0, "scale": 1.0}
        c._navigator = FakeNavigator([{"status": "navigating", "keys": []}])
        c.tick(ctx, 10.0, lambda *a, **kw: True)
        self.assertEqual(c._failed.get("room"), "target_timeout")
        self.assertIn("目标 room 跳过(target_timeout)", "\n".join(ctx.logs))

    def test_door_check_returns_loot(self):
        c, ctx = self._ctl(
            nodes={"door_mid_w": {"id": "door_mid_w", "kind": "door", "xy": (239.0, 379.0)},
                   "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}})
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False}
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "door_mid_w", "kind": "node", "xy": None}
        c._aligner.obs = {"ok": True, "x": 239.0, "y": 379.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c._last_obs = {"ok": True, "x": 239.0, "y": 379.0, "scale": 1.0}
        c._navigator = FakeNavigator([{"status": "failed", "keys": [],
                                       "reason": "stuck"}])
        act = lambda *a, **kw: True
        c.tick(ctx, 5.0, act)   # fails near door → close + DOOR_CHECK
        self.assertEqual(c.phase, "DOOR_CHECK")
        handled, nxt = c.tick(ctx, 6.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot")

    def test_proactive_map_door_closes_map_and_presses_f(self):
        """全览关门图标在触发带内 → 不等 navigator failed，直接关图按 F。

        用户 2026-11-24 真机原话：门在路线里，但 P4 不知道「得关掉地图交互」。
        """
        c, ctx = self._ctl(nodes={"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}})
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (350.0, 400.0)}
        c._need_goal = False
        c._navigator = FakeNavigator([{"status": "navigating", "keys": ["w"]}])
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0),
                          "player_area": 82.0}
        raw_door = {"xy": (1010.0, 540.0), "open": False,
                    "angle": 90.0, "elong": 5.0, "area": 21}
        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn:
                fn(*a, **kw)
            return True
        with mock.patch("core.door_state.read_doors", return_value=[raw_door]):
            c.tick(ctx, 10.0, act)
        self.assertEqual(c.phase, DOOR_OPEN)
        self.assertFalse(c.map_open)
        self.assertIn("关门挡路", "\n".join(ctx.logs))
        self.assertTrue(c._close_calls)

        # 下一拍（越过 prompt_wait）读「室内门·未开」气泡 → 只按一次 F
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False,
                     "icon_bright": 0.8, "ring_bright": 0.1, "kind_score": 0.9}
        c.tick(ctx, 10.5, act)
        self.assertTrue(c._door_pressed)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertEqual(c._door_open_count, 1)

        # 再越过门动画等待 → 重开图继续原目标（不交 Loot）
        c.tick(ctx, 11.5, act)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertFalse(c._need_goal)

    def test_proactive_door_skips_already_open_icon(self):
        """全览图标是斜的（已开）时绝不能按 F —— 会把刚开的门关回去。"""
        c, ctx = self._ctl()
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (350.0, 400.0)}
        c._need_goal = False
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0), "player_area": 82.0}
        raw_door = {"xy": (1010.0, 540.0), "open": True,
                    "angle": 45.0, "elong": 5.0, "area": 21}
        act = lambda *a, **kw: True
        with mock.patch("core.door_state.read_doors", return_value=[raw_door]):
            c.tick(ctx, 10.0, act)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertNotIn(("key_tap", "f"), ctx.inp.events)

    def test_stall_near_graph_door_triggers_even_without_map_icon(self):
        """run5 形状：地图一直开着、连续两拍不动、navigator 仍报 navigating。"""
        c, ctx = self._ctl(
            nodes={"door_mid_w": {"id": "door_mid_w", "kind": "door", "xy": (300.0, 400.0)},
                   "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}})
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "door_mid_w", "kind": "node", "xy": None}
        c._need_goal = False
        c._navigator = FakeNavigator([
            {"status": "navigating", "keys": ["w"]},
            {"status": "navigating", "keys": ["w"]},
            {"status": "navigating", "keys": ["w"]},
        ])
        c._aligner.obs = {"ok": True, "x": 310.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0), "player_area": 82.0}
        act = lambda *a, **kw: True
        for t in (10.0, 11.0, 12.0):
            c.tick(ctx, t, act)
        self.assertEqual(c.phase, DOOR_OPEN)
        self.assertEqual(c._door_source, "stall")

    def _door_state(self, c):
        c.phase = DOOR_OPEN
        c._target = {"id": "room", "kind": "xy", "xy": (400.0, 400.0)}
        c._map_open = False
        c._door_source = "stall"
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (300.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_t0 = 0.0
        c._door_next_at = 0.0

    def test_door_sweep_turns_then_uses_prompt(self):
        """无提示时先转镜头；转到正面看到「室内门·未开」才按 F。"""
        c, ctx = self._ctl(
            door_sweep_enabled=True, door_sweep_views=2, door_sweep_deg=45.0,
            door_sweep_settle_sec=0.0, door_blind_f_enabled=False,
            door_phase_timeout_sec=0.0, door_approach_verify=False)
        self._door_state(c)

        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        c.tick(ctx, 10.0, act)
        self.assertEqual(ctx.motion.events, [("turn_deg", 45.0)])
        # 转到第二拍时门在正面：提示出现，应走正常 F 分支，而不是盲按
        ctx._door = {"present": True, "kind": "indoor_shut",
                     "kind_score": 0.95, "icon_bright": 0.4,
                     "ring_bright": 0.1, "active": False}
        c.tick(ctx, 10.5, act)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertTrue(c._door_pressed)

    def test_stall_door_without_prompt_does_not_blind_f(self):
        """★ 21:40 真机：stall 只说明附近有门节点，没有全览关门图标时门可能
        本来就是开的；盲按 F 会把它关回去，默认禁止。"""
        c, ctx = self._ctl(door_sweep_enabled=False, door_blind_f_enabled=True,
                           door_blind_f_stall_enabled=False,
                           door_phase_timeout_sec=0.0)
        self._door_state(c)
        act = lambda *a, **kw: True
        c.tick(ctx, 10.0, act)
        self.assertNotIn(("key_tap", "f"), ctx.inp.events)
        self.assertEqual(c.phase, NAV_OPEN)

    def test_map_door_without_prompt_still_blind_f_once(self):
        """全览图标明确是关门（source=map）时，提示读不到才允许盲按一次。"""
        c, ctx = self._ctl(door_sweep_enabled=False, door_blind_f_enabled=True,
                           door_blind_f_stall_enabled=False,
                           door_phase_timeout_sec=0.0)
        self._door_state(c)
        c._door_source = "map"

        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        c.tick(ctx, 10.0, act)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertTrue(c._door_pressed)

    def test_door_sweep_exhausted_does_not_blind_f(self):
        """扫完 360° 仍无提示 → 记跳过、回导航，不再把门关回去。"""
        c, ctx = self._ctl(door_sweep_enabled=True, door_sweep_views=2,
                           door_sweep_deg=45.0, door_sweep_settle_sec=0.0,
                           door_blind_f_enabled=True,
                           door_blind_f_stall_enabled=False,
                           door_phase_timeout_sec=0.0,
                           door_approach_verify=False)
        self._door_state(c)
        act = lambda *a, **kw: True
        for t in (10.0, 10.5, 11.0):
            c.tick(ctx, t, act)
        self.assertNotIn(("key_tap", "f"), ctx.inp.events)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._need_goal)  # 扫视改变朝向，必须重新标定

    def test_side_door_off_route_is_not_opened(self):
        """全览档玩家周围常有侧门；门到「玩家→下一路点」垂距 >30 就不去开。"""
        c, ctx = self._ctl()
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (400.0, 400.0)}
        c._need_goal = False
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0), "player_area": 82.0}
        # 屏幕 (1010,590) → 画布 (350,450)，距玩家 50px 但垂距 50px（侧门）
        raw_door = {"xy": (1010.0, 590.0), "open": False,
                    "angle": 90.0, "elong": 5.0, "area": 21}
        act = lambda *a, **kw: True
        with mock.patch("core.door_state.read_doors", return_value=[raw_door]):
            c.tick(ctx, 10.0, act)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertNotIn(("key_tap", "f"), ctx.inp.events)

    def test_move_state_logs_walk_vs_run(self):
        """速度差是主判据：11 px/s=走路、25 px/s=奔跑，只写日志不抢键。

        D006 钉子：`FakeNavigator` 不发键（无 `_last_nav_hold_sec`），
        显式 `move_state_use_hold_sec=False` 保留旧壁钟 dt 口径回归。
        """
        c, ctx = self._ctl(move_state_use_hold_sec=False)
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        act = lambda *a, **kw: True
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0), "player_area": 82.0}
        c._navigator = FakeNavigator([{"status": "hold_stop", "keys": []}])
        c.tick(ctx, 10.0, act)
        c._aligner.obs = {"ok": True, "x": 311.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (952.0, 540.0), "player_area": 82.0}
        c.tick(ctx, 11.0, act)
        self.assertEqual(c._move_state, "walk")
        c._aligner.obs = {"ok": True, "x": 336.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (927.0, 540.0), "player_area": 82.0}
        c.tick(ctx, 12.0, act)
        self.assertEqual(c._move_state, "run")
        log = "\n".join(ctx.logs)
        self.assertIn("移动态=走路", log)
        self.assertIn("移动态=奔跑", log)

    def test_second_door_rearms_edge_state_after_first_press(self):
        """run6 真机：第一扇门按过后 `_door_armed` 未复位 → 后两扇拒绝按 F。"""
        c, ctx = self._ctl()
        c._target = {"id": "room", "kind": "xy", "xy": (350.0, 400.0)}
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
               "player_screen": (960.0, 540.0)}
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False,
                     "icon_bright": 0.8, "ring_bright": 0.1, "kind_score": 0.9}
        taps = []
        def act(_ctx, _what, _ready, fn=None, *a, **kw):
            if fn:
                fn(*a, **kw)
            taps.append(_what)
            return True
        self.assertTrue(c._begin_door(ctx, act, 10.0, obs, (350.0, 400.0), "map"))
        c._door_next_at = 10.0
        c.tick(ctx, 10.5, act)
        self.assertEqual(c._door_open_count, 1)
        c.tick(ctx, 11.5, act)              # 按后等待窗 → 结束本门
        self.assertEqual(c.phase, NAV_OPEN)
        # 第二扇门：全新坐标、全新边沿状态，必须还能按 F
        self.assertTrue(c._begin_door(ctx, act, 12.0, obs, (400.0, 300.0), "map"))
        c._door_next_at = 12.0
        c.tick(ctx, 12.5, act)
        self.assertEqual(c._door_open_count, 2)
        self.assertIn(("key_tap", "f"), ctx.inp.events)

    def test_pressed_door_prompt_disappearing_does_not_keep_approaching(self):
        """按 F 后门动画让提示消失一拍，旧代码会继续朝门走；必须无条件等结束。"""
        c, ctx = self._ctl()
        c._target = {"id": "room", "kind": "xy", "xy": (350.0, 400.0)}
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
               "player_screen": (960.0, 540.0)}
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False,
                     "icon_bright": 0.8, "ring_bright": 0.1, "kind_score": 0.9}
        def act(_ctx, _what, _ready, fn=None, *a, **kw):
            if fn:
                fn(*a, **kw)
            return True
        c._begin_door(ctx, act, 10.0, obs, (350.0, 400.0), "map")
        c._door_next_at = 10.0
        c.tick(ctx, 10.5, act)
        self.assertTrue(c._door_pressed)
        ctx._door = {}
        before = len(ctx.motion.events)
        c.tick(ctx, 11.5, act)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertEqual(len(ctx.motion.events), before)

    def test_stable_walk_refreshes_run_with_right_click(self):
        # D006 钉子：FakeNavigator 不发键 → 显式回到旧壁钟 dt 口径。
        c, ctx = self._ctl(run_retry_after_walk_sec=0.5, run_retry_cd_sec=0.0,
                           run_state_window=3, move_state_use_hold_sec=False)
        c.phase = NAV_WALK
        c._map_open = False
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        c._navigator = FakeNavigator([{"status": "hold_stop", "keys": []}])
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0), "player_area": 82.0}
        act = lambda _ctx, _what, _ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        for i, x in enumerate((300.0, 310.0, 320.0, 330.0, 340.0)):
            c._aligner.obs["x"] = x
            c.tick(ctx, 10.0 + i, act)
        self.assertIn(("right_click",), ctx.inp.events)

    def test_p4_fight_preempts_navigation_when_threat_close(self):
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_trigger_px = 120.0
        c.fight_cooldown_sec = 0.0
        c.phase = NAV_WALK
        c._map_open = False
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        percept = types.SimpleNamespace(
            door={}, nav_button={"found": False},
            threats={"radius": 80.0, "bearing_deg": 0.0})
        called = {}
        def fake_fight(ctx_, act_, threats, **kw):
            called["threats"] = threats
            called["slot"] = kw.get("weapon_slot")
            return "hit", "test"
        act = lambda *a, **kw: True
        with mock.patch("core.fight.fight_threat", side_effect=fake_fight):
            handled, _ = c.tick(ctx, 20.0, act, percept=percept)
        self.assertTrue(handled)
        self.assertEqual(called["threats"]["radius"], 80.0)

    def test_p4_force_closes_map_when_gate_blind_but_brain_says_open(self):
        """★ run10 真机：地图开在脸上，模板闸却读 false，不能再直接出刀。

        13:47:52 开图 → 13:50:00 无 `导航：关地图(g)` 直接切武器；用 NavBrain
        记着的 map_open 兜底，在 NAV_WALK 相位强制补按一次 G，下一拍才打。
        """
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_trigger_px = 120.0
        c.fight_cooldown_sec = 0.0
        c.fight_interrupt_map = True
        c.phase = NAV_WALK
        c._map_open = False
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        percept = types.SimpleNamespace(
            door={}, nav_button={"found": False},
            threats={"radius": 80.0, "bearing_deg": 0.0})
        calls = []
        def fake_fight(ctx_, act_, threats, **kw):
            calls.append(threats)
            return "hit", "test"
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (
            fn(*a, **kw) if fn else True)
        brain = types.SimpleNamespace(map_open=True)
        with mock.patch("core.nav.brain", return_value=brain), \
                mock.patch("core.fight.fight_threat", side_effect=fake_fight):
            # 第一拍：闸读不出，但 brain 记着开过 → 只补按 G，绝不出刀
            handled, _ = c.tick(ctx, 20.0, act, percept=percept)
            self.assertTrue(handled)
            self.assertFalse(calls, "地图没确认关闭前不能出刀")
            self.assertIn(("key_tap", "g"), ctx.inp.events)
            self.assertTrue(c._map_close_forced)
            self.assertTrue(any("强制补按 G" in s for s in ctx.logs))
            # 第二拍：补按过 G → 消费 forced 标志，威胁还在就直接迎战
            handled, _ = c.tick(ctx, 21.0, act, percept=percept)
            self.assertTrue(handled)
            self.assertEqual(len(calls), 1, "补按 G 后下一拍必须真正出刀")
            self.assertFalse(c._map_close_forced)

    def test_p4_force_closes_map_when_cache_open_but_gate_blind(self):
        """★ run10 精确形状：NAV_WALK 缓存 `_map_open=True`，真实闸读 false。

        `_sync_actual_map` 以前会把缓存清成 False，随后 `_maybe_fight` 以为地图
        关着 → 13:50:00 直接在全览上切武器/出刀。现在保留导航相位的缓存 true，
        并强制补按 G，下一拍才打。
        """
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_trigger_px = 120.0
        c.fight_cooldown_sec = 0.0
        c.fight_interrupt_map = True
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        percept = types.SimpleNamespace(
            door={}, nav_button={"found": False},
            threats={"radius": 80.0, "bearing_deg": 0.0})
        calls = []
        def fake_fight(ctx_, act_, threats, **kw):
            calls.append(threats)
            return "hit", "test"
        act = lambda ctx_, what, ready, fn=None, *a, **kw: (
            fn(*a, **kw) if fn else True)
        with mock.patch("core.nav.map_is_open", return_value=False), \
                mock.patch("core.fight.fight_threat", side_effect=fake_fight):
            handled, _ = c.tick(ctx, 20.0, act, percept=percept)
            self.assertTrue(handled)
            self.assertFalse(calls, "缓存说图开着 + 闸盲 → 先关图，不能出刀")
            self.assertIn(("key_tap", "g"), ctx.inp.events)
            self.assertTrue(c._map_close_forced)
            handled, _ = c.tick(ctx, 21.0, act, percept=percept)
            self.assertTrue(handled)
            self.assertEqual(len(calls), 1, "补按 G 后下一拍必须真正出刀")

    def test_p4_fight_closes_map_before_engaging(self):
        """怪会追打：全览开着也不能站着挨打，先关图再迎战。"""
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_trigger_px = 120.0
        c.fight_interrupt_map = True
        c.phase = NAV_WALK
        c._map_open = True
        c._close_map_fn = lambda _ctx, _act: True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        percept = types.SimpleNamespace(
            door={}, nav_button={"found": False},
            threats={"radius": 80.0, "bearing_deg": 0.0})
        handled, _ = c.tick(ctx, 20.0, lambda *a, **kw: True, percept=percept)
        self.assertTrue(handled)
        self.assertFalse(c._map_open)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._fight_pending,
                        "关图后必须进入迎战锁，不能把相位直接放回 NAV_OPEN 就重开图")

        # ★ 2026-11-25 真机事故回归：关图后下一拍仍不能开图；威胁还在时应直接出刀。
        calls = []
        def fake_fight(ctx_, act_, threats, **kw):
            calls.append(threats)
            return "hit", "test"
        with mock.patch("core.fight.fight_threat", side_effect=fake_fight):
            handled, _ = c.tick(ctx, 21.0, lambda *a, **kw: True, percept=percept)
        self.assertTrue(handled)
        self.assertFalse(c._open_calls, "迎战锁未解除前绝不能重开地图")
        self.assertFalse(c._map_open)
        self.assertTrue(calls, "威胁仍在时必须继续迎战")
        self.assertTrue(c._fight_pending)


        """体力弧：满时隐藏 → present=False；可见少量像素 → ratio 低。

        真机证据 `pngshots/p1_door/*`：跑动帧 623~692 px、不跑帧 0 px。
        """
        import numpy as np
        from core.hud import StaminaReader
        r = StaminaReader()
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        out = r.read(frame)
        self.assertFalse(out["present"])
        self.assertTrue(out["hidden"])
        self.assertEqual(out["ratio"], 1.0)
        frame[720:740, 1018:1033] = 255      # 300 px，低体力
        out = r.read(frame)
        self.assertTrue(out["present"])
        self.assertLess(out["ratio"], 0.60)

    def test_stamina_is_not_read_on_open_map(self):
        """NAV_WALK 地图全开时 ROI 被覆盖层挡住，绝不能把地图帧当体力读数。"""
        class _Reader:
            calls = 0
            def read(self, frame):
                self.calls += 1
                return {"present": True, "ratio": 0.5, "raw_px": 350}
        c, ctx = self._ctl()
        c._stamina_reader = _Reader()
        c._map_open = True
        self.assertIsNone(c._read_stamina(ctx, "map"))
        self.assertEqual(c._stamina_reader.calls, 0)
        c._map_open = False
        out = c._read_stamina(ctx, "closed")
        self.assertEqual(c._stamina_reader.calls, 1)
        self.assertTrue(out["present"])

    def test_room_loop_default_off(self):
        c, _ = self._ctl()
        self.assertFalse(c.room_loop)
        from config import GLOBAL_ROUTE
        self.assertFalse(bool(GLOBAL_ROUTE.get("room_loop_enabled")))

    def test_room_loop_ordinary_anchor_advances_without_closing_map(self):
        nodes = {"roomA": {"id": "roomA", "kind": "room", "xy": (100.0, 100.0)},
                 "roomB": {"id": "roomB", "kind": "room", "xy": (200.0, 100.0)},
                 "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}
        c, ctx = self._ctl(room_loop_enabled=True,
                           room_loop_q_targets=("wood_1",),
                           loot_targets=("roomA", "roomB"), nodes=nodes)
        c._map_open = True
        c._target = {"id": "roomA", "kind": "node", "xy": (100.0, 100.0)}
        c._queue = [{"id": "roomB", "kind": "node"}]
        c.phase = NAV_WALK
        c._phase_after_arrival(ctx, None, {}, None)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertEqual(c._target["id"], "roomB")
        self.assertFalse(c._close_calls)
        self.assertFalse(c._muse_pending)

    def test_room_loop_q_anchor_and_statue_still_close_map(self):
        nodes = {"wood_1": {"id": "wood_1", "kind": "fixed_slot", "xy": (442.0, 284.0)},
                 "statue": {"id": "statue", "kind": "statue", "xy": (349.5, 80.2)},
                 "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}
        c, ctx = self._ctl(room_loop_enabled=True,
                           room_loop_q_targets=("wood_1",),
                           loot_targets=("wood_1", "statue"), nodes=nodes)
        c._map_open = True
        c._target = {"id": "wood_1", "kind": "node", "xy": (442.0, 284.0)}
        c._phase_after_arrival(ctx, None, {}, None)
        self.assertEqual(c.phase, NAV_CLOSE)
        self.assertFalse(c._muse_pending)

        c.phase = NAV_WALK
        c._target = {"id": "statue", "kind": "node", "xy": (349.5, 80.2)}
        c._phase_after_arrival(ctx, None, {}, None)
        self.assertEqual(c.phase, NAV_CLOSE)
        self.assertTrue(c._muse_pending)

    def test_room_loop_timeout_and_early_evac(self):
        nodes = {"roomA": {"id": "roomA", "kind": "room", "xy": (100.0, 100.0)},
                 "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}
        c, _ = self._ctl(room_loop_enabled=True,
                         room_loop_anchor_timeout_sec=15.0,
                         room_loop_q_timeout_sec=90.0,
                         room_loop_chest_timeout_sec=90.0,
                         room_loop_q_targets=("wood_1",),
                         loot_targets=("roomA",), nodes=nodes)
        c._target = {"id": "roomA", "kind": "node"}
        self.assertEqual(c._target_timeout_sec(), 15.0)
        c._target = {"id": "wood_1", "kind": "node"}
        self.assertEqual(c._target_timeout_sec(), 90.0)
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (10.0, 10.0)}
        self.assertEqual(c._target_timeout_sec(), 90.0)
        c._purple_added = 2
        c._muse_done = True
        self.assertTrue(c._room_loop_maybe_evac(1.0))
        self.assertTrue(c.evac_mode)

    def test_room_loop_route_length_is_time_feasible(self):
        import json
        import math
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        d = json.load(open(os.path.join(root, "maps", "emo_novice", "f1_nodes.json"),
                           encoding="utf-8"))
        pts = [w["canvas_xy"] for w in d["route"]["waypoints"]]
        length = sum(math.hypot(pts[i][0] - pts[i - 1][0],
                                pts[i][1] - pts[i - 1][1])
                     for i in range(1, len(pts)))
        length += math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
        self.assertGreater(length, 2500.0)
        self.assertLess(length, 3200.0)
        self.assertLess(length / 12.0, 300.0)       # 走速 12px/s 也要留在 5 分钟内
        from config import GLOBAL_ROUTE
        ids = {t[0] if isinstance(t, tuple) else t for t in GLOBAL_ROUTE["loot_targets"]}
        self.assertTrue(set(GLOBAL_ROUTE["room_loop_q_targets"]).issubset(ids))


        """防止注入桩掩盖生产构造器签名（真机曾因此连续退避）。"""
        from core.map_align import MapAlign
        c = GlobalRouteController(cfg=_cfg(), log=None)
        self.assertIsInstance(c.aligner, MapAlign)

    def test_entry_gate_prompt_presses_f(self):
        """入口厅等待房间门也用 gate 提示；在入口区必须按 F 推开。"""
        c, ctx = self._ctl(door_gate_press_entry=True,
                           door_entry_gate_y_min=460.0,
                           door_phase_timeout_sec=0.0)
        self._door_state(c)
        c._door_target_canvas = (366.0, 527.0)
        c._door_from_xy = (330.0, 500.0)
        ctx._door = {"present": True, "kind": "gate", "active": False,
                     "center": (366, 527)}
        calls = []

        def act(_ctx, what, ready, fn=None, *a, **kw):
            calls.append(what)
            if fn:
                fn(*a, **kw)
            return True

        c._tick_door_open(ctx, 100.0, act, ready={"motion": True}, percept=None)
        self.assertTrue(c._door_pressed)
        self.assertIn(("key_tap", "f"), ctx.inp.events)

    def test_deep_gate_prompt_still_not_pressed(self):
        """深处的大门票仍是离场门；gate 提示不能按 F。"""
        c, ctx = self._ctl(door_gate_press_entry=True,
                           door_entry_gate_y_min=460.0,
                           door_phase_timeout_sec=0.0)
        self._door_state(c)
        c._door_target_canvas = (200.0, 300.0)
        c._door_from_xy = (220.0, 300.0)
        ctx._door = {"present": True, "kind": "gate", "active": False,
                     "center": (200, 300)}

        def act(_ctx, what, ready, fn=None, *a, **kw):
            return fn(*a, **kw) if fn else True

        c._tick_door_open(ctx, 100.0, act, ready={"motion": True}, percept=None)
        self.assertFalse(c._door_pressed)

    def test_stuck_watchdog_side_steps_then_replans(self):
        c, ctx = self._ctl(stuck_replan_sec=4.0, stuck_replan_px=5.0,
                           stuck_side_step_sec=0.0, stuck_replan_max=3,
                           target_timeout_sec=0.0)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        calls = []

        def act(_ctx, what, ready, fn=None, *a, **kw):
            calls.append(what)
            return fn(*a, **kw) if fn else True

        obs = {"ok": True, "x": 60.0, "y": 60.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act,
                                               {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(ctx, 104.1, obs, act,
                                              {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        self.assertTrue(c._need_goal)
        self.assertTrue(any("后退" in x for x in calls))
        self.assertTrue(any("侧移" in x for x in calls))

    def test_door_sweep_forces_vector_recalibration(self):
        """门相位扫过 360° 后必须 reset_vectors，不能沿用旧 vec_w/vec_d。"""
        class _Nav:
            def __init__(self):
                self.resets = []

            def set_goal(self, start, spec, reset_vectors=False):
                self.resets.append(bool(reset_vectors))
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        nav = _Nav()
        c, _ = self._ctl(nav=nav, nodes={
            "wood_1": {"id": "wood_1", "kind": "fixed_slot", "xy": (442.0, 284.0)}})
        c._target = {"id": "wood_1", "kind": "node", "xy": None}
        c._need_recalib = True
        self.assertTrue(c._set_goal({"ok": True, "x": 300.0, "y": 400.0}))
        self.assertEqual(nav.resets, [True])
        self.assertFalse(c._need_recalib)

    def test_simple_route_uses_only_three_known_chests(self):
        c, _ = self._ctl(simple_route_enabled=True,
                         simple_loot_targets=("random_chest_green1", "wood_1", "wood_2"),
                         loot_targets=(("room", (100, 100)),))
        ids = [t["id"] for t in c._parse_targets()]
        self.assertEqual(ids, ["random_chest_green1", "wood_1", "wood_2"])

    def test_simple_route_q_anchor_is_true(self):
        c, _ = self._ctl(simple_route_enabled=True,
                         simple_loot_targets=("wood_1",))
        c._target = {"id": "wood_1", "kind": "node", "xy": None}
        self.assertTrue(c._room_loop_q_anchor())

    def test_default_loot_order_matches_counterclockwise_route(self):
        """★ run9 真机：雕像排第一会让 A* 先走左圈、卡左房；默认必须先右后左。"""
        from config import GLOBAL_ROUTE
        order = [t[0] if isinstance(t, tuple) else t for t in GLOBAL_ROUTE["loot_targets"]]
        self.assertEqual(order[0], "random_chest_green1")
        self.assertLess(order.index("random_chest_green1"), order.index("wood_1"))
        self.assertLess(order.index("mixed_2"), order.index("random_chest_green3"))
        self.assertGreater(order.index("statue"), order.index("random_chest_green3"))

    def test_singleton_reset(self):
        first = controller(cfg=_cfg())
        first.phase = NAV_WALK
        reset()
        second = controller(cfg=_cfg())
        self.assertIs(first, second)
        self.assertEqual(second.phase, "idle")

    # ------------------------------------------------------------------
    # 2026-11-28 五项真机缺陷的离线钉子（零设备、零睡眠、覆盖 D006 回退）
    # ------------------------------------------------------------------
    def test_stall_exempt_during_q_and_door_but_not_fallback(self):
        """★ 缺陷 1：P4 的 Q / 门交互相位豁免旧画面僵死看门狗，兜底相位不豁免。"""
        c, _ = self._ctl(stall_exempt_interactive=True)
        for ph in (Q_AIM, DOOR_OPEN, NAV_WALK):
            c.phase = ph
            self.assertTrue(c.should_exempt_stall(), "%s 应交互相位豁免" % ph)
        for ph in (FALLBACK_COOLDOWN, "idle", EVAC_HANDOFF):
            c.phase = ph
            self.assertFalse(c.should_exempt_stall(), "%s 不得豁免" % ph)
        # D006 回退：开关关掉恒 False（一个字节回到旧行为）
        c2, _ = self._ctl(stall_exempt_interactive=False)
        for ph in (Q_AIM, DOOR_OPEN, NAV_WALK):
            c2.phase = ph
            self.assertFalse(c2.should_exempt_stall(),
                             "stall_exempt_interactive=False 必须恒 False：%s" % ph)

        # 用真实的 Explore 走一遍分支：Q_AIM 时 stall_step 一次都不许被调用。
        import config as _config
        from tasks import states as _states
        from core import global_route as _gr

        class _Wd:
            def __init__(self):
                self.maneuver_left = 1
                self.exempt_calls = 0
                self.tick_calls = 0
                self.reset_calls = 0

            def exempt(self):
                self.exempt_calls += 1

            def tick(self, _frame, _now):
                self.tick_calls += 1
                return 0

            def reset(self):
                self.reset_calls += 1

        def _make_explore():
            exp = _states.Explore()
            exp._prep_hold = False
            exp._evac_step = lambda ctx, p: "HOLD"      # 走到分支后立刻收工
            return exp

        wd = _Wd()
        ctx = FakeCtx()
        ctx.stall = wd
        ctx.entry_node_done = True
        exp = _make_explore()
        _gr.reset()
        ctl = _gr.controller(cfg=dict(_config.GLOBAL_ROUTE))
        ctl.phase = Q_AIM
        with mock.patch.dict(_config.GLOBAL_ROUTE, {"enabled": True,
                                                    "stall_exempt_interactive": True}), \
                mock.patch.dict(_config.EXPLORE, {"initial_walk_sec": 0.0}), \
                mock.patch("tasks.states._nv_enabled", return_value=False), \
                mock.patch("tasks.states._sniff_tick", return_value=False), \
                mock.patch.object(_states._Base, "stall_step",
                                  autospec=True, return_value=True) as stall_mock:
            exp.update(ctx)
            stall_mock.assert_not_called()
        self.assertEqual(wd.exempt_calls, 1, "豁免必须清看门狗窗口（exempt）")
        self.assertEqual(wd.maneuver_left, 0, "进行中的自救动作必须先松键再清掉")
        self.assertIn(("stop",), ctx.motion.events, "清 maneuver 前必须 release 松键")

        # 对照：控制器落到 FALLBACK_COOLDOWN（非交互相位）→ 看门狗照旧接管
        wd2 = _Wd()
        wd2.maneuver_left = 0
        ctx2 = FakeCtx()
        ctx2.stall = wd2
        exp2 = _make_explore()
        ctl.phase = FALLBACK_COOLDOWN
        with mock.patch.dict(_config.GLOBAL_ROUTE, {"enabled": True}), \
                mock.patch.dict(_config.EXPLORE, {"initial_walk_sec": 0.0}), \
                mock.patch("tasks.states._nv_enabled", return_value=False), \
                mock.patch("tasks.states._sniff_tick", return_value=False), \
                mock.patch.object(_states._Base, "stall_step",
                                  autospec=True, return_value=True) as stall_mock2:
            exp2.update(ctx2)
            stall_mock2.assert_called_once()
        self.assertEqual(wd2.exempt_calls, 0, "非交互相位不得豁免")
        _gr.controller(cfg=dict(_config.GLOBAL_ROUTE))   # 还原单例 cfg（enabled=False）
        _gr.reset()

    def test_q_sweep_is_unidirectional_360_by_default_and_d006_rollback(self):
        """★ 缺陷 2：默认 4×+90° 单向覆盖真 360°；D006 回退成交替 ±90°。"""
        from config import GLOBAL_ROUTE
        self.assertTrue(bool(GLOBAL_ROUTE.get("q_sweep_unidirectional", False)))

        def _sweep_events(unidirectional):
            c, ctx = self._ctl(q_sweep_unidirectional=unidirectional,
                               q_sweep_views=4, q_sweep_deg=90.0,
                               q_sweep_step_back_enabled=False,
                               inventory_enabled=False)
            c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
            act = lambda ctx_, what, ready, fn=None, *a, **kw: (
                fn(*a, **kw) if fn else True)
            for i in range(4):
                c.phase = Q_SWEEP          # Q_SWEEP 结束会进 Q_TRIGGER，这里强制续扫
                c.tick(ctx, 10.0 + i, act)
            return c, list(ctx.motion.events)

        c_new, events_new = _sweep_events(True)
        self.assertEqual(events_new, [("turn_deg", 90.0)] * 4,
                         "单向 4×+90° 才是真 360°；旧的交替摇头只覆盖 ±90°")
        self.assertTrue(c_new._need_recalib, "扫视改变了镜头朝向 → 必须重标定")

        c_old, events_old = _sweep_events(False)
        self.assertEqual([e[1] for e in events_old],
                         [90.0, -90.0, 90.0, -90.0],
                         "D006 回退必须恢复旧的交替摇头")

    def test_q_aim_uses_calibrated_px_per_deg_marks_recalib_and_regrabs(self):
        """★ 缺陷 2：Q_AIM 用 15 px/deg；转向后置重标定；Q_WAIT 前重抓帧。"""
        from config import GLOBAL_ROUTE
        self.assertEqual(float(GLOBAL_ROUTE["q_px_per_deg"]), 15.0)

        target = {"name": "上锁的古董柜子", "kind": "big_chest", "priority": 3,
                  "value": 5000, "center": (700, 400), "box": (620, 360, 780, 440),
                  "dx_px": -300, "dx_norm": -0.8, "is_purple": False}
        c, ctx = self._ctl(q=FakeQ(target=target), q_px_per_deg=15.0,
                           q_max_turn_deg=35.0, q_aim_settle_sec=0.25,
                           q_scan_settle_sec=0.0, inventory_enabled=False)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = dict(target)
        c.phase = Q_AIM

        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        c.tick(ctx, 10.0, act)
        self.assertEqual(ctx.motion.events, [("turn_deg", -20.0)],
                         "-300px / 15px·deg⁻¹ 必须解成 -20°（旧 35 只给 -8.57°）")
        self.assertTrue(c._need_recalib, "转向后必须标记重标定")
        self.assertEqual(c.phase, Q_WAIT)
        self.assertAlmostEqual(c._q_wait_need, 0.25, msg="Q_AIM 后等 q_aim_settle_sec")

        grabs_before = ctx.grabs
        c.tick(ctx, 10.5, act)           # Q_WAIT：先 grab 再读，不能吃同一张旧帧
        self.assertGreater(ctx.grabs, grabs_before,
                           "Q_WAIT 进 _q_read 前必须重抓一帧")

        # Q_APPROACH：距上次按 Q 超过 q_refresh_sec → 回 Q_TRIGGER 刷新高亮
        c.phase = Q_APPROACH
        c._q_steps = 0
        c._q_key_at = 10.0
        c.tick(ctx, 14.0, act)
        self.assertEqual(c.phase, Q_TRIGGER)

        # 没过期 → 照常 Q_WAIT（动作后按 q_aim_settle_sec 等待）
        c.phase = Q_APPROACH
        c._q_steps = 0
        c._q_key_at = 13.0
        c.tick(ctx, 14.0, act)
        self.assertEqual(c.phase, Q_WAIT)
        self.assertAlmostEqual(c._q_wait_need, 0.25)

    def test_camera_turn_in_q_forces_reset_vectors_for_evac(self):
        """★ 缺陷 3：Q 转向后撤离，`_set_goal` 必须 reset_vectors=True（单拍重标定）。"""
        class _Walker:
            def __init__(self):
                self.invalidated = []

            def invalidate_vectors(self, reason=""):
                self.invalidated.append(reason)

        class _Nav:
            def __init__(self, walker):
                self.walker = walker
                self.resets = []

            def set_goal(self, start, spec, *, reset_vectors=True):
                self.resets.append(bool(reset_vectors))
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        walker = _Walker()
        nav = _Nav(walker)
        target = {"name": "柜", "kind": "big_chest", "priority": 3, "value": 5000,
                  "center": (700, 400), "box": (620, 360, 780, 440),
                  "dx_px": 150, "dx_norm": 0.4, "is_purple": False}
        c, ctx = self._ctl(q=FakeQ(target=target), nav=nav,
                           inventory_enabled=False)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = dict(target)
        c.phase = Q_AIM

        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        c.tick(ctx, 10.0, act)
        self.assertIn("q_aim", walker.invalidated,
                      "Q_AIM 转向后必须作废旧 WASD 向量")
        self.assertTrue(c._need_recalib)

        c.request_evac("loot_done")
        self.assertTrue(c._need_recalib, "request_evac 不得清除重标定标记")
        c.phase = NAV_WALK
        c._map_open = True
        c._need_goal = True
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c.tick(ctx, 20.0, act)
        self.assertEqual(nav.resets[-1], True,
                         "撤离目标 set_goal 必须 reset_vectors=True 重标定")

    def test_does_not_inherit_outdoor_entry_walker_by_default(self):
        """★ 缺陷 4：红线 4 —— 默认绝不继承室外 EntryNode 向量；D006 才继承。"""
        from config import GLOBAL_ROUTE
        self.assertFalse(bool(GLOBAL_ROUTE.get("reuse_entry_walker", True)))

        class _Walker:
            def __init__(self):
                self.vec_w = (36.0, -9.0)      # 室外 EntryNode 真机标定向量
                self.vec_d = (9.0, 36.0)

        class _Nav:
            def __init__(self):
                self.walker = None

            def set_goal(self, *a, **kw):
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        walker = _Walker()
        nav = _Nav()
        c, ctx = self._ctl(nav=nav)
        ctx.entry_walker = walker
        c._attach_entry_walker(ctx)
        self.assertIsNone(nav.walker, "默认不得把室外向量带进室内")

        nav2 = _Nav()
        c2, ctx2 = self._ctl(nav=nav2, reuse_entry_walker=True)
        ctx2.entry_walker = walker
        c2._attach_entry_walker(ctx2)
        self.assertIs(nav2.walker, walker, "D006 回退：显式打开才继承")

    def test_evac_exit_stuck_never_requeues_loot_and_hands_off(self):
        """★ 缺陷 5：撤离期 exit 卡死绝不回搜刮队列；第 2 轮交 MapNav/Extract。"""
        nodes = {"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                 "room": {"id": "room", "kind": "room", "xy": (100.0, 100.0)}}
        c, ctx = self._ctl(nodes=nodes, max_target_retries=3,
                           loot_targets=("room", "exit"),
                           evac_pc_no_legacy_handoff=False)
        act = lambda *a, **kw: True
        ready = {"motion": True, "nav_map": True, "q_scan": True}

        # ① 撤离期队列/目标都空 → tick 必须重新挂 exit，绝不解析 loot_targets
        c._evac_mode = True
        c._queue = []
        c._target = None
        c.phase = NAV_OPEN
        c.tick(ctx, 5.0, act, ready=ready)
        self.assertEqual(c._target["id"], "exit")
        self.assertEqual(c._queue, [], "撤离期绝不许回填搜刮队列")
        self.assertNotIn("exit", c._failed)

        # ② exit 连续 3 次卡死脱困失败 → 第 1 轮：作废旧朝向重标定，目标仍是 exit
        c._map_open = False
        c.phase = NAV_WALK
        for i in range(3):
            c._target_failed(10.0 + i, "walk", ctx=ctx, act=act, ready=ready,
                             percept=None)
        self.assertEqual(c._evac_stuck_rounds, 1)
        self.assertTrue(c._need_recalib, "第 1 轮必须标重标定再走")
        self.assertEqual(c._target["id"], "exit")
        self.assertEqual(c._queue, [])
        self.assertNotIn("exit", c._failed, "exit 绝不能写进失败表被丢回搜刮")

        # ③ 第 2 轮：已见「导航至出口」→ 交 MapNav
        ctx._nav_button = {"found": True}
        for i in range(3):
            c._target_failed(20.0 + i, "walk", ctx=ctx, act=act, ready=ready,
                             percept=None)
        self.assertEqual(c._evac_stuck_rounds, 2)
        self.assertEqual(c.phase, EVAC_HANDOFF)
        self.assertTrue(c._evac_handoff_ready)
        self.assertEqual(c._target["id"], "exit")

        # ④ 第 2 轮对照：没有导航按钮 → 先关图再交 Extract（D006 回退开关）
        c3, ctx3 = self._ctl(nodes=nodes, evac_pc_no_legacy_handoff=False)
        act3 = lambda *a, **kw: True
        c3._evac_mode = True
        c3._target = {"id": "exit", "kind": "node", "xy": None}
        c3._map_open = True
        c3._evac_stuck_rounds = 1          # 直接进第 2 轮
        handled, nxt = c3._skip_target(30.0, "stuck", ctx=ctx3, act=act3,
                                       ready=ready, percept=None)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Extract")
        self.assertEqual(c3.phase, EVAC_HANDOFF)
        self.assertTrue(c3._close_calls, "无导航按钮时必须先关图再交 Extract")
        self.assertNotIn("exit", c3._failed)


class Step5P4PrecisionTests(unittest.TestCase):
    """Step5/P4 2026-11-29：道具槽 KeyError、LOS 视线门禁、分目标半径、自适应步长。"""

    def test_item_slot_reader_slots_subset_never_keyerror_on_sniff_slots(self):
        # 真机 `KeyError('3')`：core/inventory.py 只读 ("1","2")，旧代码却无条件遍历
        # SNIFF_SLOTS=("1","2","3")。这里用全零 1080p 帧复现旧崩溃入口。
        import numpy as np
        from core import hud

        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        r = hud.ItemSlotReader().read(img, slots=("1", "2"))
        self.assertEqual(set(r["bars"]), {"1", "2"})
        self.assertFalse(r["sniff"]["active"])
        # slots=None 时覆盖全部槽，与原逻辑等价（D006）
        full = hud.ItemSlotReader().read(img)
        self.assertIn("3", full["bars"])
        self.assertEqual(set(full["bars"]), set(hud.ITEM_SLOT_CX))

    def test_global_nav_los_blocks_arrive_behind_wall_and_d006_rollback(self):
        from core.node_nav import GlobalNavigator

        class _WallGraph:
            def __init__(self):
                self.wall = True

            def line_of_sight(self, _a, _b, min_clearance_px=0.0):
                return not self.wall

        def _nav(required):
            nav = GlobalNavigator(
                _WallGraph(),
                cfg=dict(config.GLOBAL_ROUTE, goal_los_required=required,
                         goal_arrive_px=24.0, step_sec=0.0))
            nav.status = "navigating"
            nav.goal_xy = (300.0, 400.0)
            nav._active_goal_arrive_px = 24.0
            nav.waypoints = [(300.0, 400.0)]
            nav.wp_idx = 0
            return nav

        nav = _nav(True)
        res = nav.step({"ok": True, "x": 300.0, "y": 390.0})   # 10px 但隔墙
        self.assertNotEqual(res["status"], "arrived",
                            "goal_los_required=True 时隔墙 10px 不得判 arrived")
        nav.graph.wall = False                                  # 绕到有视线
        res = nav.step({"ok": True, "x": 300.0, "y": 390.0})
        self.assertEqual(res["status"], "arrived")
        self.assertEqual(nav.arrive_reason, "goal_within_arrive")

        nav_old = _nav(False)                                   # D006 回退
        res = nav_old.step({"ok": True, "x": 300.0, "y": 390.0})
        self.assertEqual(res["status"], "arrived",
                         "goal_los_required=False 必须只看欧氏距离（旧行为）")

    def _radius_ctl(self, nav=None, **cfg):
        class _CaptureNav:
            def __init__(self):
                self.kw = []

            def set_goal(self, start, spec, *, reset_vectors=True,
                         goal_arrive_px=None):
                self.kw.append(dict(reset_vectors=reset_vectors,
                                    goal_arrive_px=goal_arrive_px))
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        ctx = FakeCtx()
        nav = nav or _CaptureNav()
        c = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav, open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True, clock=lambda: 10.0, log=ctx.log)
        return c, nav

    def _set_target_and_plan(self, c, target, *, evac=False):
        c._evac_mode = bool(evac)
        c._target = dict(target)
        c._target_spec = target
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
               "player_screen": (960.0, 540.0)}
        c._set_goal(obs)
        return c.navigator.kw[-1]["goal_arrive_px"]

    def test_per_target_arrive_radius_exit_center10_wood24_room45(self):
        # ★ 2026-12-04 fix_140751：出口对齐开启时 exit 收紧到 10px；D006 关 → 旧 20px。
        c, _nav = self._radius_ctl()
        self.assertAlmostEqual(
            self._set_target_and_plan(c, {"id": "exit", "kind": "node", "xy": None},
                                      evac=True), 10.0)
        c_off, _nav_off = self._radius_ctl(exit_door_center_align_enabled=False)
        self.assertAlmostEqual(
            self._set_target_and_plan(c_off, {"id": "exit", "kind": "node",
                                             "xy": None}, evac=True), 20.0)
        self.assertAlmostEqual(
            self._set_target_and_plan(c, {"id": "wood_1", "kind": "xy",
                                          "xy": (120.0, 120.0)}), 24.0)
        c.room_loop = True
        c._target = {"id": "room_anchor", "kind": "xy", "xy": (200.0, 200.0)}
        self.assertAlmostEqual(c._goal_arrive_radius(), 45.0,
                                "room_loop 普通路过房间锚点保留宽松 45px")
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (200.0, 200.0)}
        self.assertAlmostEqual(c._goal_arrive_radius(), 8.0,
                               msg="★ bug② 紫箱紧到达 8px（保证最后2m真走过去，不受 room_loop 放宽）")
        c.map_chest_arrive_px = 0.0
        self.assertAlmostEqual(c._goal_arrive_radius(), 24.0,
                               msg="D006 回退 map_chest_arrive_px=0 → 旧 goal_arrive_px 24")

    def test_adaptive_step_shrinks_near_and_keeps_full_for_calibrating(self):
        class _MetaNav:
            def __init__(self):
                self.waypoints = [(100.0, 100.0)]
                self.wp_idx = 0
                self.goal_xy = (100.0, 100.0)

            def set_goal(self, *_a, **_k):
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        c, _ = self._radius_ctl(nav=_MetaNav(), step_sec=1.0, step_min_sec=0.28,
                                step_slowdown_px=48.0,
                                adaptive_step_enabled=True)
        c._last_obs = {"x": 70.0, "y": 100.0}       # 距路点 30px
        self.assertAlmostEqual(
            c._adaptive_step_sec({"status": "navigating"}), 0.625,
            msg="30/48 × 1.0s = 0.625s，必须落在 [0.28, 1.0)")
        c._last_obs = {"x": 20.0, "y": 100.0}       # 80px > 48
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "navigating"}), 1.0)
        c._last_obs = {"x": 70.0, "y": 100.0}
        self.assertAlmostEqual(
            c._adaptive_step_sec({"status": "calibrating"}), 1.0,
            msg="标定拍必须保持完整 step_sec")
        c.adaptive_step_enabled = False              # D006 回退
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "navigating"}), 1.0)

    def test_q_trigger_unarms_sniff_via_known_weapon_slot_then_rechecks(self):
        ctx = FakeCtx()
        ctx._q = FakeQ(sniff=True)
        c, _ = self._radius_ctl(q_unarm_sniff_via_weapon=True,
                                inventory_enabled=False)
        c._q_reader = FakeQ(sniff=True)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._weapon_slot = "4"
        c._q_sniff_unarm_tried = False
        c.phase = Q_TRIGGER

        def act(ctx_, what, ready, fn=None, *a, **kw):
            return fn(*a, **kw) if fn is not None else True

        c.tick(ctx, 10.0, act)
        self.assertEqual(ctx.inp.events, [("key_tap", "4")],
                         "嗅盒启用 + 已知武器槽 4 → 必须先点 4 关嗅盒")
        self.assertEqual(c.phase, Q_TRIGGER, "点完武器槽必须留到下一拍再重检")

        c.q_reader.sniff = False
        ctx._q.sniff = False
        c.tick(ctx, 10.5, act)
        self.assertNotEqual(c.phase, Q_TRIGGER, "嗅盒关掉后应继续 Q 流程")

        # D006 回退：开关 False → 遇嗅盒直接跳过，绝不按武器槽
        ctx2 = FakeCtx()
        ctx2._q = FakeQ(sniff=True)
        c2, _ = self._radius_ctl(q_unarm_sniff_via_weapon=False,
                                 inventory_enabled=False)
        c2._q_reader = FakeQ(sniff=True)
        c2._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c2._weapon_slot = "4"
        c2.phase = Q_TRIGGER
        c2.tick(ctx2, 10.0, act)
        self.assertEqual(ctx2.inp.events, [],
                         "q_unarm_sniff_via_weapon=False 必须保持旧行为（不切槽）")


class ExitReturnPCTests(unittest.TestCase):
    """Step5/P4 2026-11-29：PC 出口门 → 室外返程 → Submit 闭环 + 踩坑防线。"""

    EXIT_CFG = dict(
        pc_exit_return_enabled=True,
        exit_door_timeout_sec=25.0,
        exit_door_wait_sec=2.0,
        exit_door_max_retries=2,
        exit_outdoor_waypoints_base=((1270, 508), (1130, 508), (1050, 508),
                                     (940, 508), (740, 508), (660, 508)),
        exit_outdoor_arrive_px=28.0,
        exit_outdoor_max_steps=80,
        exit_outdoor_max_sec=90.0,
        exit_outdoor_room_x_max=900.0,
        exit_outdoor_gone_confirm=2,
        exit_submit_wait_sec=12.0,
    )

    def _ctl(self, *, panel_found=False, player_on=True, center=(1270, 508),
             submit=None, **cfg):
        ctx = FakeCtx(submit=submit)
        reader = FakeMapReader(found=True, center=center, player_on=player_on)
        panel = FakePanelReader(panel_found)
        landmark = FakeLandmarkReader()
        opened, closed = [], []

        def open_fn(_ctx, _act):
            opened.append(True)
            return True

        def close_fn(_ctx, _act):
            closed.append(True)
            return True

        c = GlobalRouteController(
            cfg=_cfg(**dict(self.EXIT_CFG, **cfg)),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=reader, q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=open_fn, close_map_fn=close_fn,
            landmark_reader=landmark, panel_reader=panel,
            clock=lambda: 100.0, log=ctx.log)
        c._open_calls = opened
        c._close_calls = closed
        c._reader = reader
        c._panel = panel
        c._landmark = landmark
        return c, ctx

    def test_exit_return_end_to_end_reaches_submit(self):
        c, ctx = self._ctl()
        act = ExitWalkAct(c._reader, hide_below_x=700.0)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c.phase = NAV_CLOSE
        c._map_open = True

        # ① NAV_CLOSE(evac) → 关图 → EXIT_DOOR（旧移动端 MapNav 不再介入）
        c.tick(ctx, 100.0, act)
        self.assertEqual(c.phase, EXIT_DOOR)
        self.assertTrue(c._close_calls)
        self.assertFalse(c.map_open)

        # ② EXIT_DOOR：门提示（含 kind=gate）→ 按 F；进度环出现→消失 → 确认相位
        ctx._door = {"present": True, "kind": "gate", "active": False}
        c.tick(ctx, 100.2, act)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertTrue(c._exit_door_pressed)
        ctx._door = {"present": True, "kind": "gate", "active": True}
        c.tick(ctx, 100.4, act)
        self.assertTrue(c._exit_door_ring_seen)
        ctx._door = {"present": False, "kind": "gate", "active": False}
        c.tick(ctx, 100.6, act)
        self.assertEqual(c.phase, EXIT_OUTDOOR_CONFIRM)

        # ③ 室外确认：无「导航至出口」+ 有玩家圆形标记 → 开始室外返程（保持开图）
        c.tick(ctx, 101.0, act)
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK)
        self.assertTrue(c.map_open, "室外返程必须保持地图打开")
        self.assertIn(True, c._open_calls)
        self.assertEqual(c._exit_calib_stage, 0)

        # ④ 沿 y=508 向左走到玩家圆形标记连续 2 帧消失 → 关图 → Submit 等待
        t = 101.5
        for _ in range(80):
            if c.phase != EXIT_OUTDOOR_WALK:
                break
            c.tick(ctx, t, act)
            t += 0.5
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT)
        self.assertLessEqual(c._exit_outdoor_min_x, 900.0)
        self.assertGreaterEqual(c._exit_wp_idx, len(c.exit_outdoor_waypoints) - 1)
        self.assertFalse(c.map_open, "进准备房间后必须关图")
        self.assertTrue(any("室外返程" in s for s in act.walk_labels))

        # ⑤ 关图后检出 Submit → 交 FSM
        ctx._submit = {"found": True}
        handled, nxt = c.tick(ctx, t + 0.5, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Submit")

    def test_outdoor_confirm_indoor_panel_triggers_exit_retry(self):
        c, ctx = self._ctl(panel_found=True)
        act = ExitWalkAct(c._reader, hide_below_x=None)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._target_spec = "exit"
        c.phase = EXIT_OUTDOOR_CONFIRM
        c._map_open = False
        c._exit_confirm_t0 = 100.0
        c.tick(ctx, 100.5, act)
        self.assertEqual(c.phase, NAV_OPEN, "仍看得到「导航至出口」= 还在室内")
        self.assertEqual(c._target["id"], "exit")
        self.assertEqual(c._exit_door_retries, 1)
        self.assertTrue(c._close_calls, "重开室内图前必须先关图")

    def test_outdoor_confirm_prep_room_without_player_goes_submit_without_blind_walk(self):
        c, ctx = self._ctl(panel_found=False, player_on=False)
        act = ExitWalkAct(c._reader, hide_below_x=None)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._target_spec = "exit"
        c.phase = EXIT_OUTDOOR_CONFIRM
        c._map_open = False
        c._exit_confirm_t0 = 100.0
        c.tick(ctx, 100.5, act)
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT,
                         "室外图但无玩家圆形标记 = 已在准备房间，直接查 Submit")
        self.assertFalse(any("WASD" in s for s in act.walk_labels),
                         "准备房间分支绝不允许盲走")

    def test_pc_exit_return_disabled_restores_mapnav_handoff(self):
        c, ctx = self._ctl(pc_exit_return_enabled=False, submit=None)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c.phase = NAV_CLOSE
        c._map_open = True
        ctx._nav_button = {"found": True}
        act = ExitWalkAct(c._reader)
        handled, nxt = c.tick(ctx, 100.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "MapNav", "D006 回退：恢复旧版 MapNav 交接")
        self.assertEqual(c.phase, EVAC_HANDOFF)
        self.assertTrue(c._evac_handoff_ready)

    def test_exit_phases_preserve_state_on_explore_exit_and_exempt_watchdog(self):
        c, ctx = self._ctl(stall_exempt_interactive=True)
        for ph in (EXIT_DOOR, EXIT_OUTDOOR_CONFIRM, EXIT_OUTDOOR_WALK,
                   EXIT_SUBMIT_WAIT):
            c.phase = ph
            c._map_open = True
            c.on_state_exit(ctx)
            self.assertEqual(c.phase, ph, "%s 被 Explore⇄Fight/Loot 打断后不得丢进度" % ph)
            self.assertFalse(c.map_open)
            self.assertTrue(c._needs_reopen)
            self.assertTrue(c.should_exempt_stall(), "%s 必须豁免 4s 画面僵死看门狗" % ph)

    def test_explore_passes_submit_settle_and_skips_stall_for_exit_phases(self):
        import config as _config
        from tasks import states as _states
        from core import global_route as _gr

        class _Wd:
            def __init__(self):
                self.maneuver_left = 1
                self.exempt_calls = 0
                self.tick_calls = 0

            def exempt(self):
                self.exempt_calls += 1

            def tick(self, _frame, _now):
                self.tick_calls += 1
                return 0

            def reset(self):
                pass

        def _exp():
            exp = _states.Explore()
            exp._prep_hold = False
            exp._evac_step = lambda ctx, p: "HOLD"
            return exp

        _gr.reset()
        ctl = _gr.controller(cfg=dict(_config.GLOBAL_ROUTE))
        ctx = FakeCtx()
        ctx.stall = _Wd()
        exp = _exp()
        ctl.phase = EXIT_OUTDOOR_WALK
        with mock.patch.dict(_config.GLOBAL_ROUTE, {"enabled": True,
                                                    "stall_exempt_interactive": True}), \
                mock.patch.dict(_config.EXPLORE, {"initial_walk_sec": 0.0}), \
                mock.patch("tasks.states._nv_enabled", return_value=False), \
                mock.patch("tasks.states._sniff_tick", return_value=False), \
                mock.patch.object(_states._Base, "stall_step",
                                  autospec=True, return_value=True) as stall_mock:
            exp.update(ctx)
            stall_mock.assert_not_called()
        self.assertEqual(ctx.stall.exempt_calls, 1)

        # 透传：控制器返回 Submit / Settle 必须原样交给 FSM（旧白名单会吞掉）
        class _Pol:
            def poll_pickup(self, *_a, **_k):
                return None

        for nxt in ("Submit", "Settle"):
            _gr.reset()
            ctl2 = _gr.controller(cfg=dict(_config.GLOBAL_ROUTE))
            ctl2.phase = NAV_WALK
            exp2 = _exp()
            exp2._evac_step = lambda ctx, p: None
            ctx2 = FakeCtx()
            with mock.patch.dict(_config.GLOBAL_ROUTE, {"enabled": True}), \
                    mock.patch.dict(_config.EXPLORE, {"initial_walk_sec": 0.0}), \
                    mock.patch("tasks.states._nv_enabled", return_value=False), \
                    mock.patch("tasks.states._sniff_tick", return_value=False), \
                    mock.patch("tasks.states._policy", return_value=_Pol()), \
                    mock.patch.object(_states.Explore, "_try_extract",
                                      return_value=None), \
                    mock.patch.object(_gr.GlobalRouteController, "tick",
                                      return_value=(True, nxt)):
                self.assertEqual(exp2.update(ctx2), nxt)
        _gr.reset()

    def test_outdoor_walk_single_axis_blocked_still_resolves_orthogonal_vectors(self):
        """室外返程标定 W 被出口外墙挡住（<4px）、仅 D 有效时，必须由 resolve_vectors 推出正交 vec_w。"""
        c, ctx = self._ctl()
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_exit_outdoor_walk(100.0, {"center": (1270, 508)})
        c.phase = EXIT_OUTDOOR_WALK
        c._map_open = True

        act = ExitWalkAct(c._reader)
        orig_vec = dict(act.VEC)
        act.VEC = dict(orig_vec, w=(0.0, 0.0), d=(0.0, 24.0))
        try:
            c.tick(ctx, 100.2, act)   # stage 0: tap w (blocked -> 0px)
            c.tick(ctx, 100.4, act)   # stage 1: tap d ((0, +24))
            c.tick(ctx, 100.6, act)   # stage 2: resolve_vectors
        finally:
            act.VEC = orig_vec

        self.assertEqual(c._exit_calib_stage, 3)
        self.assertIsNotNone(c._exit_walker.vec_w)
        self.assertIsNotNone(c._exit_walker.vec_d)
        self.assertAlmostEqual(c._exit_walker.vec_w[0], 24.0)
        self.assertAlmostEqual(c._exit_walker.vec_w[1], 0.0)

    def test_submit_wait_recheck_initializes_walker_when_entered_without_prior_walk(self):
        """EXIT_OUTDOOR_CONFIRM 分支 3 直接进 SUBMIT_WAIT 时，超时复核回室外必须初始化 _exit_walker。"""
        c, ctx = self._ctl(panel_found=False, player_on=True, center=(1150, 508))
        act = ExitWalkAct(c._reader)
        c._evac_mode = True
        c.phase = EXIT_SUBMIT_WAIT
        c._map_open = False
        c._exit_walker = None
        c._exit_submit_t0 = 80.0
        c._exit_submit_rechecks = 0

        c.tick(ctx, 100.0, act)
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK)
        self.assertIsNotNone(c._exit_walker, "必须初始化室外 walker，否则后续标定向量会被丢弃")
        self.assertEqual(c._exit_calib_stage, 0)


class ExitOutdoorBlindSpotTests(unittest.TestCase):
    """★ 2026-11-29 真机缺陷 A：室外确认盲区 / Submit 死循环 / 抓帧 / 临时阻塞圆。"""

    CFG = dict(ExitReturnPCTests.EXIT_CFG)

    def _ctl(self, *, reader=None, panel_found=False, player_on=True,
             center=(1270, 508), nav=None, **cfg):
        ctx = FakeCtx()
        reader = reader if reader is not None else FakeMapReader(
            found=True, center=center, player_on=player_on)
        panel = FakePanelReader(panel_found)
        opened, closed = [], []

        def open_fn(_ctx, _act):
            opened.append(True)
            return True

        def close_fn(_ctx, _act):
            closed.append(True)
            return True

        nodes = {"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                 "wood_1": {"id": "wood_1", "kind": "chest",
                            "xy": (441.0, 334.0)}}
        c = GlobalRouteController(
            cfg=_cfg(**dict(self.CFG, **cfg)), graph=FakeGraph(nodes),
            aligner=FakeAligner(), map_reader=reader, q_reader=FakeQ(),
            navigator=nav or FakeNavigator(), open_map_fn=open_fn,
            close_map_fn=close_fn, landmark_reader=FakeLandmarkReader(),
            panel_reader=panel, clock=lambda: 100.0, log=ctx.log)
        c._open_calls = opened
        c._close_calls = closed
        c._reader = reader
        c._panel = panel
        return c, ctx

    @staticmethod
    def _quiet_act():
        def act(ctx_, label, ready, fn=None, *a, **kw):
            return fn(*a, **kw) if fn is not None else True
        return act

    @staticmethod
    def _arm_exit(c):
        """撤离期才走 EXIT_* 相位；否则首拍会被“无目标 → request_evac”重置。"""
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._target_spec = "exit"

    def test_outdoor_confirm_myloc_retry_recovers_player_then_walks_and_d006(self):
        """player 首读 None → 点 (1820,980)+安全光标 → 复读检出玩家 → 直接室外返程。"""
        reader = FakeMapReader(found=True, center=(1086, 540), player_on=False)
        c, ctx = self._ctl(reader=reader)
        taps = []

        def act(ctx_, label, ready, fn=None, *a, **kw):
            res = fn(*a, **kw) if fn is not None else True
            if "点我的位置" in str(label):
                taps.append((label, a, kw))
                reader.player_on = True
            return res

        c.phase = EXIT_OUTDOOR_CONFIRM
        c._exit_confirm_t0 = 100.0
        c._map_open = False
        self._arm_exit(c)
        handled, nxt = c.tick(ctx, 100.5, act,
                              ready={"nav_map": True, "motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK,
                         "复读出玩家圆形标记后必须进室外返程，不许跳准备房间")
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][1], (1820, 980))
        self.assertIn(("tap", (1820, 980)), ctx.inp.events)
        self.assertIn(("move_cursor", (960, 120)), ctx.inp.events,
                      "点完我的位置必须立刻移开光标")
        self.assertTrue(c._exit_confirm_myloc_tried)

        # D006：exit_outdoor_myloc_retry=False → 不点，直接按“无玩家=准备房间”进 Submit 等待。
        reader2 = FakeMapReader(found=True, center=(1086, 540), player_on=False)
        c2, ctx2 = self._ctl(reader=reader2, exit_outdoor_myloc_retry=False)
        c2.phase = EXIT_OUTDOOR_CONFIRM
        c2._exit_confirm_t0 = 100.0
        c2._map_open = False
        self._arm_exit(c2)
        c2.tick(ctx2, 100.5, self._quiet_act(),
                ready={"nav_map": True, "motion": True})
        self.assertEqual(c2.phase, EXIT_SUBMIT_WAIT)
        self.assertNotIn("tap", [e[0] for e in ctx2.inp.events])

    def test_outdoor_confirm_wide_roi_recovers_player_near_right_edge_and_d006(self):
        """标准 MAP_PANEL 漏检玩家（x≈1540 超出右界 1520）→ 宽 ROI 补扫救回。"""
        import numpy as np
        blobs = [dict(center=(1540, 600), box=(1530, 590, 1550, 610),
                      area=600, short=20, long=30, ar=0.6667, white=120)]

        class _BlobReader(FakeMapReader):
            def __init__(self, payload):
                super().__init__(found=True, player_on=False)
                self.payload = list(payload)
                self.rois = []

            def _gold_blobs(self, _frame, roi=None):
                self.rois.append(roi)
                return [dict(b) for b in self.payload]

        reader = _BlobReader(blobs)
        c, ctx = self._ctl(reader=reader, exit_outdoor_myloc_retry=False)
        ctx.frame = np.zeros((60, 80, 3), np.uint8)
        c.phase = EXIT_OUTDOOR_CONFIRM
        c._exit_confirm_t0 = 100.0
        c._map_open = False
        self._arm_exit(c)
        c.tick(ctx, 100.5, self._quiet_act(),
               ready={"nav_map": True, "motion": True})
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK)
        self.assertEqual(reader.rois, [(470, 60, 1660, 900)],
                         "宽 ROI 必须覆盖右墙出口 x≈1538 并避开缩放条/右下按钮")

        # D006：宽 ROI 关闭 → 走原 _read_map_frame（player=None → 准备房间）。
        reader2 = _BlobReader(blobs)
        c2, ctx2 = self._ctl(reader=reader2, exit_outdoor_myloc_retry=False,
                             exit_outdoor_wide_roi_enabled=False)
        ctx2.frame = np.zeros((60, 80, 3), np.uint8)
        c2.phase = EXIT_OUTDOOR_CONFIRM
        c2._exit_confirm_t0 = 100.0
        c2._map_open = False
        self._arm_exit(c2)
        c2.tick(ctx2, 100.5, self._quiet_act(),
                ready={"nav_map": True, "motion": True})
        self.assertEqual(c2.phase, EXIT_SUBMIT_WAIT)
        self.assertEqual(reader2.rois, [])

    def test_exit_submit_wait_outdoor_stops_extract_bounce_loop(self):
        """室外无按钮无玩家 + Submit=False：2 轮复核后停 EVAC_HANDOFF，绝不重弹 Extract。"""
        c, ctx = self._ctl(player_on=False)
        act = self._quiet_act()
        c._evac_mode = True
        c.phase = EXIT_SUBMIT_WAIT
        c._map_open = False
        c._exit_submit_t0 = 80.0
        c._exit_submit_rechecks = 0

        handled, nxt = c.tick(ctx, 100.0, act,
                              ready={"nav_map": True, "motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT, "第 1 轮复核后还要再等一轮 Submit")
        self.assertEqual(c._exit_submit_rechecks, 1)
        self.assertFalse(c._exit_submit_stuck_done)

        handled, nxt = c.tick(ctx, 113.0, act,
                              ready={"nav_map": True, "motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, EVAC_HANDOFF)
        self.assertTrue(c._exit_submit_stuck_done)
        self.assertFalse(c._evac_handoff_ready)

        for i in range(6):
            handled, nxt = c.tick(ctx, 113.5 + i, act,
                                  ready={"nav_map": True, "motion": True})
            self.assertTrue(handled)
            self.assertIsNone(nxt, "已确认在室外无导航时绝不能再交 Extract")

        ctx._submit = {"found": True}
        handled, nxt = c.tick(ctx, 120.0, act,
                              ready={"nav_map": True, "motion": True})
        self.assertTrue(handled)
        self.assertEqual(nxt, "Submit", "停留期间一旦弹出 Submit 必须照常交 FSM")

    def test_stuck_replan_injects_obstacle_and_live_snap_saves_and_d006(self):
        """卡死重规划注入临时家具圆并跨 set_goal 保留；live snap 落盘/D006 零文件。"""
        import numpy as np

        class _ObsNav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.obstacles = []
                self.preserves = []

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                self.obstacles.append(
                    (tuple(float(v) for v in xy), float(radius_px)))
                return True

            def set_goal(self, start, spec, **kw):
                self.preserves.append(
                    bool(kw.get("preserve_dynamic_blocked")))
                self.goals.append((start, spec, kw))
                return {"ok": True}

        nav = _ObsNav()
        with tempfile.TemporaryDirectory() as d:
            c, ctx = self._ctl(nav=nav, live_snap_enabled=True,
                               live_snap_dir=d, live_snap_interval_sec=10.0,
                               live_snap_max_files=120,
                               stuck_obstacle_radius_px=14.0,
                               stuck_side_step_sec=0.85)
            ctx.frame = np.zeros((60, 80, 3), np.uint8)
            c._target = {"id": "wood_1", "kind": "node", "xy": None}
            c._stuck_anchor = (400.0, 400.0)
            c._stuck_since = 0.0
            c._stuck_replans = 0
            holds = []

            def act(ctx_, label, ready, fn=None, *a, **kw):
                if fn is _hold_keys:
                    holds.append((label, list(a[1]), float(a[2])))
                elif fn is not None:
                    fn(*a, **kw)
                return True

            handled = c._maybe_replan_stuck(
                ctx, 10.0, {"ok": True, "x": 400.0, "y": 400.0}, act,
                {"motion": True})
            self.assertTrue(handled)
            self.assertEqual(len(nav.obstacles), 1,
                             "卡死重规划必须向导航器注入临时家具阻塞圆")
            xy, r = nav.obstacles[0]
            self.assertAlmostEqual(r, 14.0)
            self.assertGreater(xy[0], 400.0, "注入点必须朝 wood_1 前方偏移")
            self.assertLess(xy[1], 400.0)
            self.assertLess(math.hypot(xy[0] - 400.0, xy[1] - 400.0), 13.0)
            self.assertTrue(c._preserve_obstacles_next)
            self.assertAlmostEqual(holds[-1][2], 0.85,
                                   "侧移时长必须升到 0.85s 才能滑出家具边沿")
            self.assertTrue(c._set_goal({"x": 400.0, "y": 400.0}))
            self.assertEqual(nav.preserves, [True],
                             "紧接着的 set_goal 必须 preserve_dynamic_blocked=True")
            self.assertFalse(c._preserve_obstacles_next,
                             "一次性消费后不得遗留脏标志")

            files = sorted(os.listdir(d))
            self.assertIn("latest.jpg", files)
            self.assertTrue(any("stuck_replan" in f for f in files), files)

        # D006：live_snap_enabled=False → 一张都不写。
        with tempfile.TemporaryDirectory() as d2:
            c2, ctx2 = self._ctl(live_snap_enabled=False, live_snap_dir=d2)
            ctx2.frame = np.zeros((60, 80, 3), np.uint8)
            self.assertFalse(c2._save_live_snap(ctx2, "unit", 10.0, force=True))
            self.assertEqual(os.listdir(d2), [])


class VecWalker:
    """最小 walker：带正交标定向量，`plan` 直接走 `core.node_nav.plan_keys`。"""

    def __init__(self, vec_w, vec_d):
        self.vec_w = tuple(vec_w)
        self.vec_d = tuple(vec_d)

    def plan(self, dx, dy, dead_px=None):
        from core.node_nav import plan_keys
        return list(plan_keys(dx, dy, self.vec_w, self.vec_d, dead_px=0.0) or [])


class CountingPercept:
    """带访问计数的感知桩：验证快读模式绝不对 `submit`/`settle` 求值。"""

    def __init__(self, door=None):
        self._door = door or {"present": False}
        self.submit_reads = 0
        self.settle_reads = 0

    @property
    def door(self):
        return self._door

    @property
    def submit(self):
        self.submit_reads += 1
        return {"found": False}

    @property
    def settle(self):
        self.settle_reads += 1
        return {"found": False}


class ExitDoorSouthApproachTests(unittest.TestCase):
    """2026-11-29 真机缺陷 1：exit 节点在 y=562、南墙在 y≈575 —— 绝不朝北走离门墙。"""

    # 画布坐标 y 向下 = 南；本测试给的标准正交标定：W=北、D=东。
    VEC = {"w": (0.0, -24.0), "s": (0.0, 24.0),
           "a": (-24.0, 0.0), "d": (24.0, 0.0)}

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        nav = FakeNavigator()
        nav.walker = VecWalker((0.0, -24.0), (24.0, 0.0))
        base = dict(exit_door_timeout_sec=25.0, exit_door_wait_sec=2.0,
                    exit_door_max_retries=0,
                    exit_door_wall_xy=(292.0, 575.0),
                    exit_door_approach_steps=8, exit_door_approach_sec=0.35,
                    exit_door_fast_door_read=True,
                    exit_door_ocr_interval_sec=6.0)
        base.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav, open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, clock=lambda: 100.0, log=ctx.log)
        # 真机：人物在 (304,568)，已在 exit 节点 y=562 以南。
        c._last_obs = {"ok": True, "x": 304.0, "y": 568.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._begin_exit_door(100.0)
        c.phase = EXIT_DOOR
        return c, ctx

    def _act(self, holds):
        def act(ctx_, label, ready, fn=None, *args):
            if fn is _hold_keys:
                holds.append((label, list(args[1]), float(args[2])))
            elif fn is not None:
                fn(*args)
            return True
        return act

    def test_south_approach_never_walks_north_and_presses_f_on_prompt(self):
        c, ctx = self._ctl()
        holds = []
        act = self._act(holds)
        for i in range(8):
            handled, nxt = c._tick_exit_door(
                ctx, 100.1 + i * 0.1, act, {"motion": True, "interact": True}, None)
            self.assertTrue(handled)
            self.assertIsNone(nxt)
        self.assertEqual(len(holds), 8, "必须先走满 8 步南向贴门逼近")
        for label, keys, sec in holds:
            self.assertIn("南向贴门逼近", label)
            dy = sum(self.VEC.get(k, (0.0, 0.0))[1] for k in keys)
            self.assertGreater(dy, 0.0,
                               "画布 y 向下=南：任一步都不许朝北走离门墙")
            self.assertAlmostEqual(sec, 0.35)
        # 任一拍门提示 present=True → 立即按 F
        ctx._door = {"present": True, "kind": "gate", "active": False}
        c._tick_exit_door(ctx, 101.0, act, {"motion": True, "interact": True}, None)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertTrue(c._exit_door_pressed)

    def test_fast_door_read_skips_submit_settle_ocr_until_interval_or_d006(self):
        c, ctx = self._ctl()
        holds = []
        act = self._act(holds)
        p = CountingPercept(door={"present": False})
        c._tick_exit_door(ctx, 101.0, act, {"motion": True}, p)
        self.assertEqual(p.submit_reads, 0, "未按 F 且未满复查间隔 → 绝不跑全屏 OCR")
        self.assertEqual(p.settle_reads, 0, "未按 F 且未满复查间隔 → 绝不跑全屏 OCR")
        # 满 exit_door_ocr_interval_sec（默认 6s）→ 复查一次兜底
        c._tick_exit_door(ctx, 107.0, act, {"motion": True}, p)
        self.assertEqual(p.submit_reads, 1)
        self.assertEqual(p.settle_reads, 1)
        # D006 回退：exit_door_fast_door_read=False → 每拍照常读 submit/settle
        c2, ctx2 = self._ctl(exit_door_fast_door_read=False)
        p2 = CountingPercept(door={"present": False})
        c2._tick_exit_door(ctx2, 101.0, self._act([]), {"motion": True}, p2)
        self.assertEqual(p2.submit_reads, 1)
        self.assertEqual(p2.settle_reads, 1)


class OutdoorRecoveryAndObstacleSnapTests(unittest.TestCase):
    """2026-11-29 室外宽ROI/我的位置复读、防重弹 Extract、障碍圆注入与实时抓帧。"""

    def _ctl(self, *, reader=None, panel_found=False, nav=None, **cfg):
        ctx = FakeCtx()
        reader = reader or FakeMapReader(found=True, center=(1270, 508),
                                         player_on=True)
        panel = FakePanelReader(panel_found)
        landmark = FakeLandmarkReader()
        opened, closed = [], []

        def open_fn(_ctx, _act):
            opened.append(True)
            return True

        def close_fn(_ctx, _act):
            closed.append(True)
            return True

        base = dict(ExitReturnPCTests.EXIT_CFG)
        base.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)},
                             "room": {"id": "room", "kind": "room",
                                      "xy": (180.0, 200.0)}}),
            aligner=FakeAligner(), map_reader=reader, q_reader=FakeQ(),
            navigator=nav or FakeNavigator(), open_map_fn=open_fn,
            close_map_fn=close_fn, landmark_reader=landmark,
            panel_reader=panel, clock=lambda: 100.0, log=ctx.log)
        c._open_calls = opened
        c._close_calls = closed
        c._reader = reader
        return c, ctx

    def test_outdoor_confirm_myloc_retry_recovers_player_then_walks_and_d006(self):
        class _RetryReader:
            def __init__(self):
                self.calls = 0

            def read(self, _frame):
                self.calls += 1
                player = None if self.calls == 1 else {"center": (1086, 540)}
                return {"found": True, "view": "myloc" if player else None,
                        "player": player}

        c = self._ctl(reader=_RetryReader(), exit_outdoor_myloc_retry=True,
                      exit_outdoor_wide_roi_enabled=False)
        c, ctx = c
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._target_spec = "exit"
        c.phase = EXIT_OUTDOOR_CONFIRM
        c._map_open = True
        c._exit_confirm_t0 = 100.0
        act = ExitWalkAct(FakeMapReader())
        c.tick(ctx, 100.5, act)
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK,
                         "点我的位置复读检出玩家标记后必须直接进室外返程")
        self.assertIn(("tap", tuple(config.MAP_UI.get("my_location", (1820, 980)))),
                      ctx.inp.events)

        # D006 回退：exit_outdoor_myloc_retry=False → 不点击，直接进 Submit 等待
        c2, ctx2 = self._ctl(reader=_RetryReader(), exit_outdoor_myloc_retry=False,
                             exit_outdoor_wide_roi_enabled=False)
        c2._evac_mode = True
        c2._target = {"id": "exit", "kind": "node", "xy": None}
        c2._target_spec = "exit"
        c2.phase = EXIT_OUTDOOR_CONFIRM
        c2._map_open = True
        c2._exit_confirm_t0 = 100.0
        c2.tick(ctx2, 100.5, ExitWalkAct(FakeMapReader()))
        self.assertEqual(c2.phase, EXIT_SUBMIT_WAIT)
        self.assertFalse(any(e[0] == "tap" for e in ctx2.inp.events))

    def test_outdoor_confirm_wide_roi_recovers_player_near_right_edge_and_d006(self):
        import numpy as np

        class _WideReader:
            def __init__(self):
                self.rois = []

            def read(self, _frame):
                return {"found": True, "view": None, "player": None}

            def _gold_blobs(self, _frame, roi=None):
                self.rois.append(tuple(roi) if roi is not None else None)
                return [{"area": 100, "short": 10, "long": 14, "ar": 1.4,
                         "white": 12, "center": (1540, 508),
                         "box": (1533, 503, 1547, 513)}]

        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        reader = _WideReader()
        c, ctx = self._ctl(reader=reader, exit_outdoor_wide_roi_enabled=True,
                           exit_outdoor_map_roi=(470, 60, 1660, 900),
                           exit_outdoor_myloc_retry=False)
        ctx.frame = img
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._target_spec = "exit"
        c.phase = EXIT_OUTDOOR_CONFIRM
        c._map_open = True
        c._exit_confirm_t0 = 100.0
        c.tick(ctx, 100.5, ExitWalkAct(FakeMapReader()))
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK,
                         "宽 ROI 检出 x=1540 玩家圆标后必须进入室外返程")
        self.assertEqual(reader.rois, [(470, 60, 1660, 900)])

        # D006 回退：关闭宽 ROI 时不补扫
        reader2 = _WideReader()
        c2, ctx2 = self._ctl(reader=reader2, exit_outdoor_wide_roi_enabled=False,
                             exit_outdoor_myloc_retry=False)
        ctx2.frame = img
        c2._evac_mode = True
        c2._target = {"id": "exit", "kind": "node", "xy": None}
        c2._target_spec = "exit"
        c2.phase = EXIT_OUTDOOR_CONFIRM
        c2._map_open = True
        c2._exit_confirm_t0 = 100.0
        c2.tick(ctx2, 100.5, ExitWalkAct(FakeMapReader()))
        self.assertEqual(c2.phase, EXIT_SUBMIT_WAIT)
        self.assertEqual(reader2.rois, [])

    def test_exit_submit_wait_outdoor_stops_extract_bounce_loop(self):
        c, ctx = self._ctl(
            reader=FakeMapReader(found=True, player_on=False),
            panel_found=False, exit_submit_wait_sec=5.0,
            exit_outdoor_wide_roi_enabled=False,
            exit_outdoor_myloc_retry=False)
        c._evac_mode = True
        c.phase = EXIT_SUBMIT_WAIT
        c._map_open = False
        c._exit_submit_t0 = 100.0
        c._exit_submit_rechecks = 0
        act = ExitWalkAct(c._reader)

        # 第 1 次超时复核：仍在室外无按钮无玩家 → 重置计时再等（不交 Extract）
        handled, nxt = c.tick(ctx, 106.0, act)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT)
        self.assertEqual(c._exit_submit_rechecks, 1)

        # 第 2 次超时复核：2 轮耗尽仍无 Submit → 转 EVAC_HANDOFF 并停住（不交 Extract）
        handled, nxt = c.tick(ctx, 112.0, act)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, EVAC_HANDOFF)
        self.assertTrue(c._exit_submit_stuck_done)

        # 后续在 EVAC_HANDOFF 上下拍绝不能返回 "Extract"，只有见 Submit 才交 Submit
        handled, nxt = c.tick(ctx, 113.0, act)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        ctx._submit = {"found": True}
        handled, nxt = c.tick(ctx, 114.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Submit")

    def test_stuck_replan_injects_obstacle_and_live_snap_saves_and_d006(self):
        import os
        import tempfile
        import numpy as np

        class _ObsNav:
            def __init__(self):
                self.obstacles = []
                self.goals = []
                self.waypoints = [(180.0, 200.0)]
                self.wp_idx = 0
                self.goal_xy = (180.0, 200.0)
                self.walker = None

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                self.obstacles.append((tuple(xy), float(radius_px)))
                return True

            def set_goal(self, start, spec, *, reset_vectors=True,
                         goal_arrive_px=None, preserve_dynamic_blocked=False):
                self.goals.append((start, spec, preserve_dynamic_blocked))
                return {"ok": True}

            def step(self, _obs):
                return {"status": "hold_stop", "keys": []}

        nav = _ObsNav()
        with tempfile.TemporaryDirectory() as tmpdir:
            c, ctx = self._ctl(
                nav=nav, stuck_replan_sec=4.5, stuck_replan_max=3,
                stuck_side_step_sec=0.85, stuck_obstacle_radius_px=14.0,
                live_snap_enabled=True, live_snap_dir=tmpdir,
                live_snap_interval_sec=10.0, live_snap_max_files=10)
            ctx.frame = np.zeros((60, 80, 3), dtype=np.uint8)
            c._target = {"id": "room", "kind": "xy", "xy": (180.0, 200.0)}
            c.phase = NAV_WALK
            c._map_open = True
            act = lambda *a, **kw: True
            obs = {"ok": True, "x": 100.0, "y": 200.0, "scale": 1.0,
                   "player_screen": (960.0, 540.0)}

            # 第 1 拍建立锚点；>= 4.5s 不动 → 侧移并注入 14px 临时阻塞圆
            self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act,
                                                   {"motion": True}))
            self.assertTrue(c._maybe_replan_stuck(ctx, 105.0, obs, act,
                                                  {"motion": True}))
            self.assertEqual(len(nav.obstacles), 1)
            self.assertAlmostEqual(nav.obstacles[0][1], 14.0)
            self.assertTrue(c._preserve_obstacles_next)
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "latest.jpg")))
            files_after = [f for f in os.listdir(tmpdir) if f.endswith(".jpg")]
            self.assertGreaterEqual(len(files_after), 2)

            # 下一次 _set_goal 消费 _preserve_obstacles_next 并传 preserve=True
            self.assertTrue(c._set_goal(obs))
            self.assertTrue(nav.goals[-1][2])
            self.assertFalse(c._preserve_obstacles_next)

        # D006 回退：live_snap_enabled=False 时零文件落盘
        with tempfile.TemporaryDirectory() as tmpdir2:
            c2, ctx2 = self._ctl(live_snap_enabled=False, live_snap_dir=tmpdir2)
            ctx2.frame = np.zeros((60, 80, 3), dtype=np.uint8)
            self.assertFalse(c2._save_live_snap(ctx2, "test", 100.0, force=True))
            self.assertEqual(os.listdir(tmpdir2), [])

    def test_outdoor_confirm_direct_hsv_recovers_dead_hole_341_to_399_blob(self):
        """室外圆标压白墙面积落入 [341, 399] 死洞（MapReader.read 漏检）→ 直扫直连找回，准备房 0 误检。"""
        import cv2
        import numpy as np

        class _DeadHoleMap:
            def read(self, _frame):
                return {"found": True, "view": "myloc", "player": None}

            def _gold_blobs(self, _frame, roi=None):
                return []

        c, ctx = self._ctl(exit_outdoor_wide_roi_enabled=True,
                           exit_outdoor_map_roi=(470, 60, 1660, 900),
                           exit_outdoor_sat_min=95, exit_outdoor_val_min=130)
        c._map_reader = _DeadHoleMap()

        # 1) 构造 1080p 帧，在 (1365, 540) 画面积 ~370 px（落入 [341, 399] 死洞）的金黄块
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame, (1355, 530), (1374, 548), (60, 200, 220), -1)  # 20x19=380px, BGR→HSV H≈25 S≈186 V≈220
        data = c._read_outdoor_map_frame(frame)
        self.assertIsNotNone(data.get("player"), "直扫连续面积带应找回 [341,399] 死洞圆标")
        px, py = data["player"]["center"]
        self.assertLess(abs(px - 1365), 6)
        self.assertLess(abs(py - 540), 6)

        # 2) 纯暗准备房帧（无金色圆标）→ 不误检
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        data_blank = c._read_outdoor_map_frame(blank)
        self.assertIsNone(data_blank.get("player"))

    def test_map_red_anomaly_closes_map_and_triggers_fight_and_d006(self):
        """开图期间地图红标异象（近身/压人）→ 立即关图并进入迎战，忽略图例与远怪（D006 可关）。"""
        import cv2
        import numpy as np

        class _LocMap:
            def __init__(self, pcenter):
                self._p = pcenter

            def is_open(self, _frame):
                return True

            def read_location(self, _frame):
                return {"found": True, "view": "fullview",
                        "player": {"center": self._p} if self._p else None}

        frame_close = np.zeros((1080, 1920, 3), dtype=np.uint8)
        # 左下角图例红标 (475, 808) —— 在 ROI x>=600 外，绝不能误触发
        cv2.rectangle(frame_close, (470, 803), (480, 813), (20, 20, 230), -1)
        # 大地图近身红色异象 (1220, 580)，距玩家 (1210, 595) 约 18px < 95px
        cv2.rectangle(frame_close, (1215, 575), (1224, 584), (20, 20, 230), -1)

        c, ctx = self._ctl(map_threat_enabled=True,
                           map_threat_roi=(600, 120, 1520, 900),
                           map_threat_dist_px=95.0)
        c.fight_on = True
        c.fight_interrupt_map = True
        c.fight_cooldown_sec = 0.0
        c._map_reader = _LocMap((1210, 595))
        c._map_open = True
        c.phase = NAV_WALK
        ctx.frame = frame_close

        p = types.SimpleNamespace(door={"present": False}, threats=None)
        act = lambda *a, **kw: True
        with mock.patch("core.nav.map_is_open", return_value=True), \
                mock.patch.object(c, "_close_map", return_value=True) as m_close:
            handled = c._maybe_fight(ctx, 100.0, act, {"nav_map": True}, p)
        self.assertTrue(handled)
        self.assertTrue(c._fight_pending)
        m_close.assert_called_once()

        # 仅含左下角图例红标 / 远怪 (> 95px) 时不打断导航
        frame_safe = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame_safe, (470, 803), (480, 813), (20, 20, 230), -1)
        cv2.rectangle(frame_safe, (900, 200), (910, 210), (20, 20, 230), -1)  # 远怪 > 400px
        c2, ctx2 = self._ctl(map_threat_enabled=True,
                             map_threat_roi=(600, 120, 1520, 900),
                             map_threat_dist_px=95.0)
        c2.fight_on = True
        c2.fight_cooldown_sec = 0.0
        c2._map_reader = _LocMap((1210, 595))
        c2._map_open = True
        c2.phase = NAV_WALK
        ctx2.frame = frame_safe
        self.assertFalse(c2._maybe_fight(ctx2, 100.0, act, {"nav_map": True}, p))
        self.assertFalse(c2._fight_pending)

        # D006 回退：map_threat_enabled=False 不检测地图红标
        c3, ctx3 = self._ctl(map_threat_enabled=False)
        c3.fight_on = True
        c3.fight_cooldown_sec = 0.0
        c3._map_reader = _LocMap((1210, 595))
        c3._map_open = True
        c3.phase = NAV_WALK
        ctx3.frame = frame_close
        self.assertFalse(c3._maybe_fight(ctx3, 100.0, act, {"nav_map": True}, p))
        self.assertFalse(c3._fight_pending)

    def test_fight_aim_uses_pc_motion_turn_deg_when_platform_pc(self):
        """config.PLATFORM='pc' 时 _aim_at_threat 走 ctx.motion.turn_deg 而非 inp.drag。"""
        import config
        import numpy as np
        from core import fight as _fight

        class _Motion:
            def __init__(self):
                self.turns = []

            def turn_deg(self, deg):
                self.turns.append(float(deg))
                return True

        class _Inp:
            def drag(self, *a, **kw):
                raise AssertionError("PC 模式不应调用 inp.drag")

        motion = _Motion()
        ctx = types.SimpleNamespace(inp=_Inp(), motion=motion,
                                    frame=np.zeros((60, 80, 3), dtype=np.uint8),
                                    grab=lambda: None)
        fake_radar = mock.Mock()
        fake_radar.detect_threat.side_effect = [
            {"bearing_deg": 30.0, "radius": 30.0},
            {"bearing_deg": 30.0, "radius": 30.0},
        ]
        with mock.patch.object(config, "PLATFORM", "pc"), \
                mock.patch.object(_fight, "_radar", return_value=fake_radar), \
                mock.patch.object(_fight, "cone_angle",
                                  side_effect=[(0.0, 0.90), (29.0, 0.90)]):
            st, _th = _fight._aim_at_threat(ctx, ctx.frame)
        self.assertEqual(st, "aligned")
        self.assertEqual(len(motion.turns), 1)
        self.assertAlmostEqual(motion.turns[0], 30.0, places=1)

    def test_is_in_prep_room_and_safebox_real_snapshots(self):
        """实拍回归：G 图无玩家圆点判定准备房间，并严格区分 s13(不可交互·排除召回F)/s14(封缄柜F)/191929_033。"""
        import os
        import cv2
        import numpy as np

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        c = GlobalRouteController(cfg=_cfg())

        p_prep = os.path.join(root, "logs", "wasd_map_gt", "01_prep_no_player.png")
        p_out = os.path.join(root, "logs", "live_snaps_20261129_182231",
                             "182737_022_exit_outdoor_no_player.jpg")
        p_s13 = os.path.join(root, "pngshots", "p1_door2",
                             "s13_183412__准备提交物品结算（封缄柜不可交互图标）.png")
        p_s14 = os.path.join(root, "pngshots", "p1_door2",
                             "s14_183414__准备提交物品结算（封缄柜可交互气泡）.png")
        p_live = os.path.join(root, "logs", "live_snaps_20261129_191311",
                              "191929_033_tick_EXIT_SUBMIT_WAIT.jpg")
        for p in (p_prep, p_out, p_s13, p_s14, p_live):
            self.assertTrue(os.path.isfile(p), p)

        def _imread(p):
            return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

        im_prep = _imread(p_prep)
        self.assertTrue(c.is_in_prep_room(
            c._read_outdoor_map_frame(im_prep), c._read_panel(im_prep)))
        im_out = _imread(p_out)
        self.assertFalse(c.is_in_prep_room(
            c._read_outdoor_map_frame(im_out), c._read_panel(im_out)))

        sb13 = c._read_safebox_prompt(_imread(p_s13))
        self.assertTrue(sb13["found"], sb13)
        self.assertFalse(sb13["pressable"], "s13 的 F 徽章属于右侧召回，绝不能误按")

        sb14 = c._read_safebox_prompt(_imread(p_s14))
        self.assertTrue(sb14["found"], sb14)
        self.assertTrue(sb14["pressable"], "s14 封缄柜右侧局部 ROI 必须检出 F 徽章")

        sb_live = c._read_safebox_prompt(_imread(p_live))
        self.assertTrue(sb_live["found"], sb_live)
        self.assertFalse(sb_live["pressable"], sb_live)
        self.assertGreater(sb_live["center"][0], 1600.0)

    def test_prep_room_safebox_sweep_aim_approach_press_f_reaches_submit_and_d006(self):
        """准备房间闭环：扫视找「封缄柜」→ 右转对准 → 按 W 走近 → 局部 F 徽章亮后按 F 进 Submit；兼测 NAV_OPEN_WAIT 检出与 D006。"""
        import numpy as np

        ctx = FakeCtx(frame=np.zeros((1080, 1920, 3), dtype=np.uint8))
        reader = FakeMapReader(found=True, player_on=False)
        panel = FakePanelReader(False)
        c = GlobalRouteController(
            cfg=_cfg(pc_exit_return_enabled=True, exit_prep_safebox_enabled=True,
                     exit_submit_wait_sec=12.0, q_px_per_deg=15.0,
                     exit_safebox_align_px=120.0),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=reader, q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            landmark_reader=FakeLandmarkReader(), panel_reader=panel,
            clock=lambda: 100.0)
        act = ExitWalkAct(reader)

        # ① NAV_OPEN_WAIT 且已在准备房间（开图无导航+无圆点）→ 自动转 EXIT_SUBMIT_WAIT 并激活封缄柜交互
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c.phase = NAV_OPEN_WAIT
        c._map_open = True
        c.tick(ctx, 100.0, act)
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT)
        self.assertTrue(c._prep_room_confirmed)
        self.assertFalse(c.map_open)

        # ② 准备房间四步交互：未见柜 → 扫视；右偏 300px → 对准；正对未亮 F → 走近；亮 F → 按 F 进 Submit
        probes = [
            {"found": False, "text": None, "center": None, "pressable": False},
            {"found": True, "text": "封柜", "center": (1260.0, 390.0), "pressable": False},
            {"found": True, "text": "封柜", "center": (980.0, 390.0), "pressable": False},
            {"found": True, "text": "封柜", "center": (997.0, 406.5), "pressable": True},
        ]
        c._safebox_probe = lambda _f: probes.pop(0)
        c.settle_sec = 0.0

        c.tick(ctx, 101.0, act)
        self.assertEqual(c._safebox_sweeps, 1)
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"][-1], ("turn_deg", 45.0))

        c.tick(ctx, 102.0, act)
        turns = [e[1] for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertAlmostEqual(turns[-1], 20.0, places=1)

        c.tick(ctx, 103.0, act)
        self.assertEqual(c._safebox_steps, 1)
        self.assertTrue(any("走向封缄柜" in s for s, _, _ in act.calls))

        orig_grab = ctx.grab

        def _grab_after_f():
            orig_grab()
            if ("key_tap", "f") in ctx.inp.events:
                ctx._submit = {"found": True}

        ctx.grab = _grab_after_f
        handled, nxt = c.tick(ctx, 104.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Submit")
        self.assertIn(("key_tap", "f"), ctx.inp.events)

        # ③ D006 回退：exit_prep_safebox_enabled=False → 不扫视、不转身、不按 F
        ctx2 = FakeCtx(frame=np.zeros((1080, 1920, 3), dtype=np.uint8))
        c2 = GlobalRouteController(
            cfg=_cfg(pc_exit_return_enabled=True, exit_prep_safebox_enabled=False),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(found=True, player_on=False),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            landmark_reader=FakeLandmarkReader(), panel_reader=FakePanelReader(False),
            clock=lambda: 100.0)
        c2._evac_mode = True
        c2._target = {"id": "exit", "kind": "node", "xy": None}
        c2._begin_exit_submit_wait(ctx2, 100.0, prep_room_confirmed=True)
        c2._safebox_probe = lambda _f: (_ for _ in ()).throw(AssertionError("D006 关闭不应调用探针"))
        c2.tick(ctx2, 102.0, ExitWalkAct(c2.map_reader))
        self.assertEqual(ctx2.inp.events, [])
        self.assertEqual(ctx2.motion.events, [])


class Live201403StuckAndEvacFixesTests(unittest.TestCase):
    """★ 2026-11-29 真机 201403.log 缺陷 2/3 回归：进度清零、路点脱困去重、PC 撤离禁回退旧链。"""

    def _ctl(self, *, nav=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            green35_subroute_enabled=False, chest_unlooted_reopen_map_enabled=False,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(),
            map_reader=FakeMapReader(),
            q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0,
            log=ctx.log,
        )
        ctrl._close_calls = closed
        return ctrl, ctx

    def test_stuck_replans_resets_after_moving_away_from_origin_not_local_osc(self):
        c, ctx = self._ctl(
            stuck_replan_sec=4.0, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=25.0,
        )
        c._target = {"id": "room", "kind": "xy", "xy": (200.0, 200.0)}
        act = lambda *a, **kw: True
        obs0 = {"ok": True, "x": 100.0, "y": 100.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs0, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(ctx, 104.5, obs0, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        self.assertEqual(c._stuck_origin, (100.0, 100.0))

        # 局部 12px 震荡 < 25px → 不清零
        obs_near = {"ok": True, "x": 112.0, "y": 100.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 105.0, obs_near, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1, "局部小幅挪动不得误清零脱困计数")

        # 真正离开卡死原点 30px ≥ 25px → 清零计数
        obs_far = {"ok": True, "x": 130.0, "y": 100.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 106.0, obs_far, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 0)
        self.assertIsNone(c._stuck_origin)

        # D006 回退：stuck_reset_move_px=0.0 → 永不按位移清零
        c2, ctx2 = self._ctl(
            stuck_replan_sec=4.0, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0,
        )
        c2._target = {"id": "room", "kind": "xy", "xy": (200.0, 200.0)}
        self.assertFalse(c2._maybe_replan_stuck(ctx2, 100.0, obs0, act, {"motion": True}))
        self.assertTrue(c2._maybe_replan_stuck(ctx2, 104.5, obs0, act, {"motion": True}))
        self.assertFalse(c2._maybe_replan_stuck(
            ctx2, 106.0, {"ok": True, "x": 200.0, "y": 100.0}, act, {"motion": True}))
        self.assertEqual(c2._stuck_replans, 1, "D006=0 时不得按位移清零")

    def test_end_fight_pending_and_finish_door_clear_stale_stuck_state(self):
        c, ctx = self._ctl()
        c._stuck_anchor = (420.0, 330.0)
        c._stuck_since = 100.0
        c._stuck_replans = 3
        c._stuck_origin = (300.0, 490.0)
        c._end_fight_pending()
        self.assertIsNone(c._stuck_anchor)
        self.assertEqual(c._stuck_since, 0.0)
        self.assertEqual(c._stuck_replans, 0)
        self.assertIsNone(c._stuck_origin)

        # 打完怪恢复首拍不得立刻判卡死跳过目标
        c._target = {"id": "random_chest_green1", "kind": "xy", "xy": (420.0, 330.0)}
        self.assertFalse(
            c._maybe_replan_stuck(
                ctx, 200.0, {"ok": True, "x": 420.0, "y": 330.0},
                lambda *a, **kw: True, {"motion": True}))

        # 开门结束必须重置 _stuck_anchor/_stuck_since（门前耗时不算导航卡死）
        c._stuck_anchor = (420.0, 330.0)
        c._stuck_since = 100.0
        c._stuck_replans = 2
        c._finish_door(ctx, "opened")
        self.assertIsNone(c._stuck_anchor)
        self.assertEqual(c._stuck_since, 0.0)
        self.assertEqual(c._stuck_replans, 2)

    def test_stuck_replan_places_obstacle_along_active_waypoint_and_deduplicates(self):
        class _WpNav:
            def __init__(self):
                self.dynamic_blocked = []
                self.waypoints = [(428.4, 327.8), (430.0, 326.0), (435.3, 351.3)]
                self.wp_idx = 0
                self.goal_xy = (296.0, 562.0)
                self.walker = None

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                self.dynamic_blocked.append((float(xy[0]), float(xy[1]), float(radius_px)))
                return True

        nav = _WpNav()
        c, ctx = self._ctl(
            nav=nav, stuck_replan_sec=4.5, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=5,
            stuck_obstacle_radius_px=14.0,
            evac_stuck_inject_enabled=True,
        )
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        obs = {"ok": True, "x": 428.4, "y": 327.8}

        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(ctx, 105.0, obs, act, {"motion": True}))
        self.assertEqual(len(nav.dynamic_blocked), 1)
        ox1, oy1, _ = nav.dynamic_blocked[0]
        # 应落在沿当前南向路点 (435.3,351.3) 前方 (431.8,339.3)，而非西南 exit 方向 (422.5,338.2)
        self.assertLess(math.hypot(ox1 - 431.8, oy1 - 339.3), 1.5, nav.dynamic_blocked)

        # 同点第 2 次卡死 → 侧偏去重，不得原地叠同一个圆
        self.assertTrue(c._maybe_replan_stuck(ctx, 110.0, obs, act, {"motion": True}))
        self.assertEqual(len(nav.dynamic_blocked), 2)
        ox2, oy2, _ = nav.dynamic_blocked[1]
        self.assertGreaterEqual(math.hypot(ox2 - ox1, oy2 - oy1), 8.0, nav.dynamic_blocked)

    def test_target_failed_exit_uses_max_target_retries_under_room_loop(self):
        c, ctx = self._ctl(
            room_loop_enabled=True, room_loop_max_target_retries=1,
            max_target_retries=3, evac_pc_no_legacy_handoff=True,
            pc_exit_return_enabled=True, stuck_side_step_sec=0.0,
        )
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        c._target_failed(10.0, "walk", ctx=ctx, act=act, ready={"motion": True})
        self.assertEqual(c._evac_stuck_rounds, 0, "room_loop_max_target_retries=1 不得限制 exit")
        c._target_failed(11.0, "walk", ctx=ctx, act=act, ready={"motion": True})
        self.assertEqual(c._evac_stuck_rounds, 0)
        c._target_failed(12.0, "walk", ctx=ctx, act=act, ready={"motion": True})
        self.assertEqual(c._evac_stuck_rounds, 1, "达到 max_target_retries=3 才转撤离脱困")

    def test_calib_deadlock_breaks_out_before_retry_exhaust(self):
        """b18：同点连续 2 次 calibration_failed → 长后退/转身前移，且不计 retry。

        真机 `journal_20261206_002557.log` 00:38:39~00:39:59：四探针 0.35s 位移 4~9px
        ＜ calib_min_px=6 ⇒ 原地重试两次仍死 → 6 轮撤离脱困无效 → 未撤离收工。
        """
        c, ctx = self._ctl(calib_deadlock_breakout_enabled=True,
                           calib_breakout_sec=0.01, calib_breakout_max=3,
                           calib_deadlock_px=12.0, max_target_retries=9)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        labels = []
        held = []

        def act(_ctx, label, _ready, fn=None, *a, **kw):
            labels.append(label)
            if fn is _hold_keys:
                held.append(tuple(a[1]))
                fn(*a, **kw)
            elif fn is not None:
                fn(*a, **kw)
            return True

        # 第 1 次失败：只记账，落回原链（retry+1）
        c._target_failed(10.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        self.assertEqual(c._retry.get("exit"), 1)
        self.assertEqual(c._calib_dead["n"], 1)
        self.assertEqual(c._calib_dead["breaks"], 0)

        # 第 2 次同点失败：强脱离（奇数轮长后退 s），**retry 不再增加**
        c._target_failed(11.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        self.assertEqual(c._retry.get("exit"), 1, "强脱离不得消耗 retry")
        self.assertEqual(c._calib_dead["breaks"], 1)
        self.assertIn(("s",), held)
        self.assertTrue(any("标定死锁长后退" in s for s in labels), labels)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._need_goal)

        # 再两拍：偶数轮 = 转身 ±90° + 前移 w
        c._target_failed(12.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        c._target_failed(13.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        self.assertEqual(c._calib_dead["breaks"], 2)
        self.assertIn(("w",), held)
        self.assertTrue(any("标定死锁转身" in s for s in labels), labels)
        self.assertEqual(c._retry.get("exit"), 2)

    def test_calib_deadlock_switch_off_keeps_old_retry_chain(self):
        """D006：开关 False ⇒ 逐字节旧行为（原地 _need_goal 重试，无脱离动作）。"""
        c, ctx = self._ctl(calib_deadlock_breakout_enabled=False,
                           max_target_retries=3)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        c._target_failed(10.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        c._target_failed(11.0, "calibration_failed", ctx=ctx, act=act,
                         ready={"motion": True})
        self.assertIsNone(c._calib_dead)
        self.assertEqual(c._retry.get("exit"), 2)
        self.assertEqual(ctx.motion.events, [])

    def test_calib_deadlock_respects_breakout_max(self):
        """每目标最多 calib_breakout_max 次强脱离；超限落回原失败链。"""
        c, ctx = self._ctl(calib_deadlock_breakout_enabled=True,
                           calib_breakout_sec=0.01, calib_breakout_max=1,
                           max_target_retries=9)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        for t in (10.0, 11.0):
            c._target_failed(t, "calibration_failed", ctx=ctx, act=act,
                             ready={"motion": True})
        self.assertEqual(c._calib_dead["breaks"], 1)
        retry_after_break = c._retry.get("exit")
        for t in (12.0, 13.0):
            c._target_failed(t, "calibration_failed", ctx=ctx, act=act,
                             ready={"motion": True})
        self.assertEqual(c._calib_dead["breaks"], 1, "不得超过上限")
        self.assertGreater(c._retry.get("exit"), retry_after_break,
                           "超限后必须回到原失败链（retry 递增）")

    def test_pc_evac_stuck_escapes_without_legacy_mapnav_handoff(self):
        class _EvacNav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.dynamic_blocked = [(431.8, 339.3, 14.0)]

        nav = _EvacNav()
        c, ctx = self._ctl(
            nav=nav, pc_exit_return_enabled=True,
            evac_pc_no_legacy_handoff=True, evac_pc_stuck_max_rounds=4,
            stuck_side_step_sec=0.0,
        )
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        ctx._nav_button = {"found": True}

        labels = []
        esc_key_seqs = []

        def act(_ctx, label, _ready, fn=None, *a, **kw):
            labels.append(label)
            if fn is _hold_keys and "撤离脱困位移" in label:
                esc_key_seqs.append(tuple(a[1]))
            elif fn is not None:
                fn(*a, **kw)
            return True

        nxt_history = []
        round_counter_after = []
        for idx in range(5):
            c._map_open = True
            handled, nxt = c._skip_target(
                100.0 + idx * 5.0, "stuck", ctx=ctx, act=act,
                ready={"motion": True, "nav_map": True},
            )
            self.assertTrue(handled)
            nxt_history.append(nxt)
            round_counter_after.append(c._evac_stuck_rounds)
            self.assertEqual(nav.dynamic_blocked, [], "每轮撤离脱困必须清空残留局部阻塞圆")
            self.assertEqual(c._target["id"], "exit")
            self.assertNotEqual(c.phase, EVAC_HANDOFF)

        self.assertEqual(nxt_history, [None, None, None, None, None],
                         "PC 撤离卡死绝不许回退交 MapNav/Extract")
        self.assertEqual(round_counter_after, [1, 2, 3, 0, 1],
                         "满 evac_pc_stuck_max_rounds=4 轮应重置计数继续 A*")
        self.assertTrue(len(c._close_calls) >= 2, "偶数轮必须关图转身防视野遮挡/触发遇怪检测")
        turns = [e[1] for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(turns, [90.0, -90.0], "偶数轮应交替 ±90° 转身脱困")
        self.assertEqual(esc_key_seqs, [("s", "a"), ("s", "d"), ("s", "a")],
                         f"同轮周期内应轮换脱困方向、满 4 轮重置后再从头轮换: {esc_key_seqs}")
        self.assertTrue(any("撤离脱困位移" in s for s in labels))
        self.assertTrue(any("撤离脱困转身" in s for s in labels))

    def test_q_wait_and_q_aim_early_badge_handoff_and_d006(self):
        target = {
            "name": "有些陈旧的木箱", "kind": "container", "priority": 2,
            "value": None, "center": (784, 734), "box": (670, 712, 898, 756),
            "dx_px": -176, "dx_norm": -0.18, "is_purple": False,
        }
        act = lambda _c, _w, _r, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)

        # ① Q_WAIT 已有清晰 F 徽章（_q_steps==0）→ 直接交 Loot
        c, ctx = self._ctl(q=FakeQ(target=target), q_badge_early_loot=True)
        ctx._badge = {"found": True, "score": 0.812, "center": (791.0, 666.0)}
        c._target = {"id": "wood_1", "kind": "node", "xy": None}
        c._q_t0 = 0.0
        c._q_steps = 0
        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c.phase = Q_WAIT
        handled, nxt = c.tick(ctx, 10.0, act)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot")
        self.assertEqual(c.phase, Q_LOOT)
        self.assertEqual(ctx.q_loot_badge["badge"]["center"], (791.0, 666.0))

        # ② Q_AIM 在未进死区（dx=-176）时见到 F 徽章 → 不转视角，直接交 Loot
        c1, ctx1 = self._ctl(q=FakeQ(target=target), q_badge_early_loot=True)
        ctx1._badge = {"found": True, "score": 0.835, "center": (867.0, 666.0)}
        c1._target = {"id": "wood_1", "kind": "node", "xy": None}
        c1._q_t0 = 0.0
        c1._q_target = target
        c1.phase = Q_AIM
        handled1, nxt1 = c1.tick(ctx1, 20.0, act)
        self.assertTrue(handled1)
        self.assertEqual(nxt1, "Loot")
        self.assertEqual([e for e in ctx1.motion.events if e[0] == "turn_deg"], [])

        # ③ D006 回退：q_badge_early_loot=False → Q_AIM 仍按旧逻辑转向
        c2, ctx2 = self._ctl(q=FakeQ(target=target), q_badge_early_loot=False)
        ctx2._badge = {"found": True, "score": 0.835, "center": (867.0, 666.0)}
        c2._target = {"id": "wood_1", "kind": "node", "xy": None}
        c2._q_t0 = 0.0
        c2._q_target = target
        c2.phase = Q_AIM
        handled2, nxt2 = c2.tick(ctx2, 20.0, act)
        self.assertTrue(handled2)
        self.assertIsNone(nxt2)
        self.assertTrue(any(e[0] == "turn_deg" for e in ctx2.motion.events))

    def test_stuck_box_watchdog_catches_pingpong_oscillation_and_d006(self):
        c, ctx = self._ctl(
            stuck_replan_sec=4.5, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_box_sec=10.0, stuck_box_px=20.0,
        )
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        seq = [(100.0, 428.0), (102.0, 440.0), (104.0, 428.0),
               (106.0, 440.0), (108.0, 428.0)]
        for ts, px in seq:
            self.assertFalse(
                c._maybe_replan_stuck(ctx, ts, {"ok": True, "x": px, "y": 327.0},
                                      act, {"motion": True}),
                f"未满 10s 窗前不应误触发 t={ts}",
            )
        # 第 10s 仍滞留在 12px×0px 框内（尽管每步 12px > stuck_replan_px）→ 判卡死脱困
        self.assertTrue(
            c._maybe_replan_stuck(ctx, 110.0, {"ok": True, "x": 440.0, "y": 327.0},
                                  act, {"motion": True}),
        )
        self.assertEqual(c._stuck_replans, 1)
        self.assertEqual(c._stuck_box_hist, [])
        self.assertTrue(any("窗口 10.0s" in m for m in ctx.logs))

        # D006 回退：stuck_box_sec=0.0 → 每步 12px>5px 永远清零 _stuck_since，不触发
        c2, ctx2 = self._ctl(
            stuck_replan_sec=4.5, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_box_sec=0.0, stuck_box_px=20.0,
        )
        c2._target = {"id": "exit", "kind": "node", "xy": None}
        for ts, px in seq + [(110.0, 440.0), (112.0, 428.0)]:
            self.assertFalse(
                c2._maybe_replan_stuck(ctx2, ts, {"ok": True, "x": px, "y": 327.0},
                                       act, {"motion": True}),
            )
        self.assertEqual(c2._stuck_replans, 0)

    def test_purple_chest_exclude_rects_ignores_red6_and_red1_treasure_rooms(self):
        rects = tuple(config.GLOBAL_ROUTE["purple_chest_exclude_rects"])
        c, ctx = self._ctl(
            map_chest_intercept=True, purple_chest_max=2,
            purple_chest_exclude_rects=rects,
            map_chest_anchor_snap_enabled=False,
        )
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green1_chest_sw", "kind": "xy", "xy": (341.0, 350.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        # screen = canvas + (660, 140)
        c._map_reader = FakeMapReader(chests=[
            {"center": (930, 360), "score": 0.92},   # canvas (270, 220) 红6下方宝藏房 → 屏蔽
            {"center": (980, 757), "score": 0.91},   # canvas (320, 617) 红1下方稀有房 → 屏蔽
            {"center": (1001, 490), "score": 0.89},  # canvas (341, 350) 绿1 → 保留
            {"center": (1150, 255), "score": 0.85},  # canvas (490, 115) 绿3 → 保留
        ])
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 2)
        self.assertEqual(c._target["xy"], (341.0, 350.0))
        self.assertEqual([t["xy"] for t in c._queue[:2]], [(490.0, 115.0), (341.0, 350.0)])

        # D006 回退：purple_chest_exclude_rects=() → 不过滤
        c2, ctx2 = self._ctl(
            map_chest_intercept=True, purple_chest_max=2,
            purple_chest_exclude_rects=(),
            map_chest_anchor_snap_enabled=False,
        )
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "green1_chest_sw", "kind": "xy", "xy": (341.0, 350.0)}
        c2._last_obs = dict(c._last_obs)
        c2._map_reader = FakeMapReader(chests=[{"center": (930, 360), "score": 0.92}])
        c2._intercept_chests(ctx2, switch=True)
        self.assertEqual(c2._purple_added, 1)
        self.assertEqual(c2._target["xy"], (270.0, 220.0))

    def test_purple_patrol_route_order_periodic_scan_and_arrival_intercept(self):
        targets = tuple(config.GLOBAL_ROUTE["purple_patrol_targets"])
        nav_obs = {"ok": True, "x": 341.0, "y": 350.0, "scale": 1.0,
                   "player_screen": (960.0, 540.0)}

        class _WalkNav(FakeNavigator):
            def step(self, _obs):
                return {"status": "navigating", "keys": []}

        c = GlobalRouteController(
            cfg=dict(
                open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
                step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
                locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
                room_loop_enabled=True, purple_patrol_route_enabled=True,
                purple_patrol_targets=targets, map_chest_intercept=True,
                chest_scan_interval_sec=1.5, purple_chest_max=2,
                map_chest_anchor_snap_enabled=False,
                green35_subroute_enabled=False,
                chest_unlooted_reopen_map_enabled=False,
                **LEGACY_210342,
            ),
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "statue": {"id": "statue", "kind": "statue", "xy": (349.5, 80.2)},
            }),
            aligner=FakeAligner(obs=nav_obs),
            map_reader=FakeMapReader(chests=[]),
            q_reader=FakeQ(),
            navigator=_WalkNav(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0,
        )
        ctx = FakeCtx()
        parsed_ids = [t["id"] for t in c._parse_targets()]
        self.assertEqual(parsed_ids[0], "green1_chest_sw")
        self.assertEqual(parsed_ids[-1], "green4_north")
        self.assertLess(parsed_ids.index("green3_chest_se"), parsed_ids.index("statue"))
        self.assertLess(parsed_ids.index("statue"), parsed_ids.index("green4_north"))

        c._target = {"id": "green1_chest_sw", "kind": "xy", "xy": (341.0, 350.0)}
        self.assertFalse(c._room_loop_q_anchor(), "紫箱巡检普通点位不关图Q扫描")

        # 周期扫箱：t=100.0 首扫无箱；t=100.5 未满 1.5s 不重扫；t=102.0 满间隔立即截获新揭示紫箱
        c._map_open = True
        c.phase = NAV_WALK
        act = lambda *a, **kw: True
        c.tick(ctx, 100.0, act)
        self.assertEqual(c._target["id"], "green1_chest_sw")
        c._map_reader._chests = [{"center": (1109, 305), "score": 0.85}]  # (490, 115)
        c.tick(ctx, 100.5, act)
        self.assertEqual(c._target["id"], "green1_chest_sw", "未满 chest_scan_interval_sec 不重扫")
        c.tick(ctx, 102.0, act)
        self.assertTrue(c._target["id"].startswith("map_chest_"), "满间隔重扫应立即切向紫箱")
        self.assertEqual(c._target["xy"], (490.0, 115.0))

        # 到达末点 green4_north 时：先扫一次紫箱，若刷出则先切去开箱再撤离
        c._purple_added = 0
        c._queue = []
        c._evac_mode = False
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        c._last_obs = nav_obs
        c._map_reader._chests = [{"center": (988, 230), "score": 0.86}]   # (369, 40) 绿4内宝箱
        c._phase_after_arrival(ctx, act, {"motion": True}, None)
        self.assertTrue(c._is_map_chest_target(), "到锚点推进前发现紫箱必须先去开")
        self.assertFalse(c._evac_mode)


class Phase1EvacNativeProgressTests(unittest.TestCase):
    """★ 2026-11-30 阶段1：Fix A 目标进展闸（防 exit 家具震荡误清零）+ Fix B 原生
    「导航至出口」EVAC_NATIVE 伺服/到门/超时回退 + D006 回退验证。"""

    def _ctl(self, *, nav=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_side_step_sec=0.0,
            stuck_replan_max=3, stuck_reset_move_px=25.0,
            evac_native_nav_enabled=True, evac_native_turn_deg=28.0,
            evac_native_step_sec=0.0, evac_native_timeout_sec=30.0,
            evac_native_signal_grace_sec=3.0, evac_native_arrive_door_px=40.0,
            pc_exit_return_enabled=True,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    # ---------------- Fix A：目标进展闸 ----------------
    def test_progress_gate_blocks_false_reset_when_no_goal_progress(self):
        c, ctx = self._ctl()
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        obs0 = {"ok": True, "x": 200.0, "y": 450.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs0, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(ctx, 105.0, obs0, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        # 位移 30px≥25 但朝北远离 exit(296,562) → 进展闸拦截清零，续保阻塞圆。
        obs_away = {"ok": True, "x": 200.0, "y": 420.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 106.0, obs_away, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1, "脱困空转不得误清零")
        self.assertEqual(c._stuck_origin, (200.0, 450.0))
        self.assertTrue(c._preserve_obstacles_next, "无进展须续保家具阻塞圆")

    def test_progress_gate_allows_reset_when_real_progress(self):
        c, ctx = self._ctl()
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        obs0 = {"ok": True, "x": 200.0, "y": 450.0}
        c._maybe_replan_stuck(ctx, 100.0, obs0, act, {"motion": True})
        c._maybe_replan_stuck(ctx, 105.0, obs0, act, {"motion": True})
        # 位移 42px≥25 且确实更接近 exit → 真脱困清零。
        obs_close = {"ok": True, "x": 230.0, "y": 480.0}
        self.assertFalse(c._maybe_replan_stuck(ctx, 106.0, obs_close, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 0)
        self.assertIsNone(c._stuck_origin)
        self.assertFalse(c._preserve_obstacles_next)

    def test_progress_gate_d006_off_restores_pure_distance_reset(self):
        c, ctx = self._ctl(stuck_reset_requires_progress=False)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        obs0 = {"ok": True, "x": 200.0, "y": 450.0}
        c._maybe_replan_stuck(ctx, 100.0, obs0, act, {"motion": True})
        c._maybe_replan_stuck(ctx, 105.0, obs0, act, {"motion": True})
        obs_away = {"ok": True, "x": 200.0, "y": 420.0}
        c._maybe_replan_stuck(ctx, 106.0, obs_away, act, {"motion": True})
        self.assertEqual(c._stuck_replans, 0, "D006 关闸恢复旧版纯位移清零")

    # ---------------- Fix B：原生导航拦截 ----------------
    def test_evac_native_intercept_clicks_button_and_closes_map(self):
        c, ctx = self._ctl()
        ctx._nav_button = {"found": True, "click": (1820, 222)}
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c.phase = NAV_OPEN_WAIT
        c._map_open = True
        c.tick(ctx, 100.0, self._act)
        self.assertEqual(c.phase, EVAC_NATIVE)
        self.assertTrue(c._evac_native_tried)
        self.assertFalse(c._map_open)
        self.assertIn(("tap", (1820, 222)), ctx.inp.events)
        self.assertTrue(c._close_calls)

    def test_evac_native_d006_off_skips_intercept_to_nav_walk(self):
        c, ctx = self._ctl(evac_native_nav_enabled=False)
        ctx._nav_button = {"found": True, "click": (1820, 222)}
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c.phase = NAV_OPEN_WAIT
        c._map_open = True
        c.tick(ctx, 100.0, self._act)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertFalse(c._evac_native_tried)
        self.assertNotIn(("tap", (1820, 222)), ctx.inp.events)

    def test_evac_native_only_tries_once_per_evac(self):
        c, ctx = self._ctl()
        ctx._nav_button = {"found": True, "click": (1820, 222)}
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._evac_native_tried = True
        c.phase = NAV_OPEN_WAIT
        c._map_open = True
        c.tick(ctx, 100.0, self._act)
        self.assertEqual(c.phase, NAV_WALK, "已试过原生导航则回退 A*，不重复点按钮")

    # ---------------- Fix B：EVAC_NATIVE 伺服 ----------------
    def test_evac_native_door_present_hands_to_exit_door(self):
        c, ctx = self._ctl()
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_evac_native(100.0)
        percept = types.SimpleNamespace(door={"present": True, "kind": "gate"},
                                        arrow={"found": False}, eye={"found": False})
        handled, nxt = c._tick_evac_native(ctx, 100.5, self._act, {"motion": True}, percept)
        self.assertTrue(handled)
        self.assertEqual(c.phase, EXIT_DOOR)

    def test_evac_native_servo_turns_toward_arrow_bearing(self):
        c, ctx = self._ctl()
        c._begin_evac_native(100.0)
        # bearing=0（目标正右）→ cmd=cos0=1 → deg=+28（右转）。
        percept = types.SimpleNamespace(door={"present": False},
                                        arrow={"found": True, "bearing": 0.0},
                                        eye={"found": False})
        c._tick_evac_native(ctx, 100.1, self._act, {"motion": True}, percept)
        self.assertIn(("turn_deg", 28.0), ctx.motion.events)
        # bearing=90（目标正前）→ cmd≈0 → 不转向。
        ctx.motion.events.clear()
        percept.arrow = {"found": True, "bearing": 90.0}
        c._tick_evac_native(ctx, 100.2, self._act, {"motion": True}, percept)
        self.assertFalse(any(e[0] == "turn_deg" for e in ctx.motion.events))

    def test_evac_native_eye_priority_over_arrow(self):
        c, ctx = self._ctl()
        c._begin_evac_native(100.0)
        percept = types.SimpleNamespace(door={"present": False},
                                        arrow={"found": True, "bearing": 0.0},
                                        eye={"found": True, "dx_norm": -0.5})
        c._tick_evac_native(ctx, 100.1, self._act, {"motion": True}, percept)
        # 眼睛优先：dx_norm=-0.5 → deg=-14（左转），而非箭头的 +28。
        self.assertIn(("turn_deg", -14.0), ctx.motion.events)

    def test_evac_native_timeout_falls_back_to_astar(self):
        c, ctx = self._ctl(evac_native_signal_grace_sec=100.0)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_evac_native(100.0)
        percept = types.SimpleNamespace(door={"present": False},
                                        arrow={"found": False}, eye={"found": False})
        c._tick_evac_native(ctx, 131.0, self._act, {"motion": True}, percept)
        self.assertEqual(c.phase, NAV_OPEN, "硬超时回退 A*")
        self.assertTrue(c._need_goal)

    def test_evac_native_signal_lost_grace_then_fallback(self):
        c, ctx = self._ctl()
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_evac_native(100.0)
        percept = types.SimpleNamespace(door={"present": False},
                                        arrow={"found": False}, eye={"found": False})
        c._tick_evac_native(ctx, 100.0, self._act, {"motion": True}, percept)
        self.assertEqual(c.phase, EVAC_NATIVE, "宽限内停步等信号恢复")
        c._tick_evac_native(ctx, 104.0, self._act, {"motion": True}, percept)
        self.assertEqual(c.phase, NAV_OPEN, "超宽限回退 A*")


class Bug24ChestRouteFixesTests(unittest.TestCase):
    """★ 2026-11-30 lead：bug② 紫箱圆点假阳/零走位/未开箱重试/patrol 兜底 +
    bug④ 中央死路口袋静态不可走带/撤离段禁动态落圆，逐项 D006 回退验证。"""

    def _ctl(self, *, nav=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_side_step_sec=0.0,
            stuck_replan_max=3, stuck_reset_move_px=25.0,
            map_chest_intercept=True, purple_chest_max=2,
            map_chest_dot_guard_enabled=True, map_chest_dot_exclude_px=14.0,
            map_chest_min_dist_px=6.0, map_chest_anchor_snap_enabled=True,
            map_chest_anchor_snap_px=25.0, map_chest_arrive_px=8.0,
            chest_unlooted_retry_enabled=True, chest_q_fail_retry_max=1,
            patrol_anchor_q_fallback_enabled=True,
            green35_subroute_enabled=False, chest_unlooted_reopen_map_enabled=False,
            pc_exit_return_enabled=True,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def _chest_ctl(self, chests, **cfg):
        c, ctx = self._ctl(**cfg)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green1_chest_sw", "kind": "xy", "xy": (341.0, 350.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._map_reader = FakeMapReader(chests=chests)
        return c, ctx

    # ---------------- bug② 圆点假阳排除 ----------------
    def test_dot_guard_skips_player_dot_false_positive(self):
        # 屏幕中心 (965,545) 距玩家屏幕点 (960,540) 仅 7.07px ≤14 → 判圆点假阳跳过。
        c, ctx = self._chest_ctl([{"center": (965, 545), "score": 0.95}])
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 0, "玩家圆点假阳必须排除")

    def test_dot_guard_d006_off_keeps_false_positive(self):
        c, ctx = self._chest_ctl([{"center": (965, 545), "score": 0.95}],
                                 map_chest_dot_guard_enabled=False,
                                 map_chest_min_dist_px=0.0,
                                 map_chest_anchor_snap_enabled=False)
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 1, "D006 关圆点闸恢复旧行为")

    def test_min_dist_skips_zero_walk_chest(self):
        # 反投影 (303,400) 距玩家 (300,400) 仅 3px <6 → 零走位假箱本轮不插队。
        c, ctx = self._chest_ctl([{"center": (963, 540), "score": 0.9}],
                                 map_chest_dot_guard_enabled=False,
                                 map_chest_anchor_snap_enabled=False)
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 0, "零走位假箱不得立即判到达")

    # ---------------- bug② 锚点吸附 ----------------
    def test_anchor_snap_snaps_to_patrol_anchor(self):
        # 反投影 (490,115) 距 green3_chest_nw(492,128) 13.2px ≤25 → 吸附到真刷新点。
        c, ctx = self._chest_ctl([{"center": (1150, 255), "score": 0.9}])
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._target["xy"], (492.0, 128.0), "假坐标须吸附到巡检锚点")

    def test_anchor_snap_d006_off_keeps_raw(self):
        c, ctx = self._chest_ctl([{"center": (1150, 255), "score": 0.9}],
                                 map_chest_anchor_snap_enabled=False)
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._target["xy"], (490.0, 115.0), "D006 关吸附恢复反投影原值")

    # ---------------- bug② 未开箱有界重试 ----------------
    def test_unlooted_retry_requeues_without_visited(self):
        c, ctx = self._ctl()
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (490.0, 115.0)}
        c._complete_target(100.0, looted=False)
        self.assertEqual(c._chest_retry.get("map_chest_1"), 1)
        self.assertEqual(c.phase, NAV_WALK, "未开箱重插队首再试")
        self.assertNotIn((490.0, 115.0), c._visited_chests, "未开箱不得记 visited 压真箱")
        self.assertIn((490.0, 115.0), c._pending_unlooted_chests)

    def test_unlooted_retry_d006_off_records_visited(self):
        c, ctx = self._ctl(chest_unlooted_retry_enabled=False)
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (490.0, 115.0)}
        c._complete_target(100.0, looted=False)
        self.assertIn((490.0, 115.0), c._visited_chests, "D006 关重试恢复旧立即丢")

    def test_looted_clears_pending_and_records_visited(self):
        c, ctx = self._ctl()
        c._pending_unlooted_chests = [(490.0, 115.0)]
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (490.0, 115.0)}
        c._complete_target(100.0, looted=True)
        self.assertIn((490.0, 115.0), c._visited_chests)
        self.assertNotIn((490.0, 115.0), c._pending_unlooted_chests, "已开箱清 pending")

    # ---------------- bug② patrol 锚点兜底 Q ----------------
    def test_patrol_anchor_q_fallback_closes_map(self):
        c, ctx = self._ctl(room_loop_enabled=True, purple_patrol_route_enabled=True)
        c._target = {"id": "green3_chest_nw", "kind": "xy", "xy": (492.0, 128.0)}
        c._pending_unlooted_chests = [(490.0, 115.0)]
        c._phase_after_arrival(ctx, self._act, {"motion": True}, None)
        self.assertEqual(c.phase, NAV_CLOSE, "patrol 锚点附近有未开箱紫箱须关图 Q 兜底")

    def test_patrol_anchor_q_fallback_d006_off_advances(self):
        c, ctx = self._ctl(room_loop_enabled=True, purple_patrol_route_enabled=True,
                           patrol_anchor_q_fallback_enabled=False)
        c._target = {"id": "green3_chest_nw", "kind": "xy", "xy": (492.0, 128.0)}
        c._pending_unlooted_chests = [(490.0, 115.0)]
        c._phase_after_arrival(ctx, self._act, {"motion": True}, None)
        self.assertNotEqual(c.phase, NAV_CLOSE, "D006 关兜底恢复旧 advance")

    # ---------------- bug④ 撤离段禁动态落圆 ----------------
    def test_evac_stuck_no_inject_by_default(self):
        class _WpNav:
            def __init__(self):
                self.dynamic_blocked = []
                self.waypoints = [(428.4, 327.8), (435.3, 351.3)]
                self.wp_idx = 0
                self.goal_xy = (296.0, 562.0)
                self.walker = None

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                self.dynamic_blocked.append((xy[0], xy[1], radius_px))
                return True

        nav = _WpNav()
        c, ctx = self._ctl(nav=nav, stuck_replan_max=5)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        act = lambda *a, **kw: True
        obs = {"ok": True, "x": 428.4, "y": 327.8}
        c._maybe_replan_stuck(ctx, 100.0, obs, act, {"motion": True})
        c._maybe_replan_stuck(ctx, 105.0, obs, act, {"motion": True})
        self.assertEqual(nav.dynamic_blocked, [], "撤离段默认禁落圆，避免自堵唯一通道")

    # ---------------- bug④ 死路口袋静态不可走带 ----------------
    def test_deadend_block_rects_blocks_mask(self):
        import numpy as np
        from core.map_graph import MapGraph
        mask = np.full((60, 60), 255, dtype=np.uint8)
        g = MapGraph(mask, static_block_rects=((10, 10, 20, 20),))
        self.assertFalse(g.walkable[15, 15], "死路口袋矩形内像素须置不可走")
        self.assertTrue(g.walkable[5, 5], "矩形外不受影响")
        g0 = MapGraph(mask, static_block_rects=())
        self.assertTrue(g0.walkable[15, 15], "D006 空矩形=旧掩码一字节不变")


class Bug31FightDoorFixesTests(unittest.TestCase):
    """★ 2026-11-30 lead：bug③ 怪徘徊主动接近/迎战锁超时 +
    bug① 门逼近闭环复核/扫视转后计时/门相位禁切奔跑，逐项 D006 回退验证。"""

    def _ctl(self, *, nav=None, clock=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            map_chest_intercept=False,
            door_approach_verify=True, door_interact_px=24.0,
            door_approach_rounds=2, door_approach_steps=3,
            door_approach_max_steps=24, door_approach_step_px=4.0,
            door_sweep_enabled=True, door_sweep_views=2,
            door_sweep_deg=45.0, door_sweep_settle_sec=0.0,
            door_sweep_settle_after_turn=True, door_phase_timeout_sec=0.0,
            door_blind_f_enabled=False, door_prompt_wait_sec=0.0,
            run_retry_enabled=True, run_retry_phase_guard=True,
            run_retry_after_walk_sec=0.0, run_retry_cd_sec=5.0,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        opened, closed = [], []

        def open_fn(_c, _a):
            opened.append(True)
            return True

        def close_fn(_c, _a):
            closed.append(True)
            return True

        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            clock=clock or (lambda: 100.0), log=ctx.log)
        ctrl._open_calls = opened
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def _door_state(self, c):
        c.phase = DOOR_OPEN
        c._target = {"id": "room", "kind": "xy", "xy": (400.0, 400.0)}
        c._map_open = False
        c._door_source = "stall"
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (300.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_t0 = 0.0
        c._door_next_at = 0.0
        c._door_pressed = False
        c._door_blind_pressed = False
        c._door_swept = False
        c._door_sweep_left = 0
        c._door_approach_rounds = 0

    # ---------------- bug① 门相位禁切奔跑 ----------------
    def test_run_retry_phase_guard_blocks_door_phase(self):
        c, ctx = self._ctl()
        c.phase = DOOR_OPEN
        c._door_stage = "approach"
        c._map_open = False
        c._run_walk_since = 0.0
        c._run_retry_at = 0.0
        ok = c._maybe_refresh_run(ctx, 10.0, self._act, {"motion": True})
        self.assertFalse(ok, "门逼近/扫视相位不得补右键切奔跑")
        self.assertNotIn(("right_click",), ctx.inp.events)

    def test_run_retry_phase_guard_allows_walk_and_d006_off(self):
        c, ctx = self._ctl()
        c.phase = NAV_WALK
        c._door_stage = None
        c._map_open = False
        c._run_walk_since = 0.0
        c._run_retry_at = 0.0
        ok = c._maybe_refresh_run(ctx, 10.0, self._act, {"motion": True})
        self.assertTrue(ok, "普通走路相位仍可补右键")
        self.assertIn(("right_click",), ctx.inp.events)

        c2, ctx2 = self._ctl(run_retry_phase_guard=False)
        c2.phase = DOOR_OPEN
        c2._door_stage = "approach"
        c2._map_open = False
        c2._run_walk_since = 0.0
        c2._run_retry_at = 0.0
        ok2 = c2._maybe_refresh_run(ctx2, 10.0, self._act, {"motion": True})
        self.assertTrue(ok2, "D006 关 = 旧行为，门相位也补右键")
        self.assertIn(("right_click",), ctx2.inp.events)

    # ---------------- bug① 门逼近闭环复核 ----------------
    def test_door_approach_verify_reapproaches_when_far(self):
        c, ctx = self._ctl(door_sweep_enabled=False)
        self._door_state(c)
        c._aligner.obs = {"ok": True, "x": 250.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c.tick(ctx, 10.0, self._act, {"motion": True, "nav_map": True})
        self.assertEqual(c._door_approach_rounds, 1)
        self.assertGreater(c._door_steps_left, 0, "距门 50px>24 → 第 2 轮再逼近")
        self.assertEqual(c.phase, DOOR_OPEN)

    def test_door_approach_verify_near_door_does_not_reapproach(self):
        c, ctx = self._ctl(door_sweep_enabled=True, door_sweep_views=1)
        self._door_state(c)
        c._aligner.obs = {"ok": True, "x": 290.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c.tick(ctx, 10.0, self._act, {"motion": True, "nav_map": True})
        self.assertEqual(c._door_approach_rounds, 1)
        self.assertEqual(c._door_steps_left, 0, "距门 10px≤24 → 不再续逼近")
        self.assertIn(("turn_deg", 45.0), ctx.motion.events, "已进扫视找气泡")

    # ---------------- bug① 扫视转后计时（时钟域修复） ----------------
    def test_door_sweep_settle_after_turn_adds_elapsed(self):
        calls = {"n": 0}

        def clock():
            calls["n"] += 1
            return 100.0 + (calls["n"] - 1) * 0.3   # 相邻两次恒定相差 0.3s

        c, ctx = self._ctl(
            clock=clock, door_sweep_enabled=True, door_sweep_views=2,
            door_sweep_deg=45.0, door_sweep_settle_sec=0.5,
            door_sweep_settle_after_turn=True, door_approach_verify=False)
        self._door_state(c)
        c.tick(ctx, 10.0, self._act, {"motion": True, "nav_map": True})
        self.assertAlmostEqual(c._door_next_at, 10.0 + 0.3 + 0.5, places=4,
                               msg="settle 从转向完成后起算，叠加实测转向耗时")

        c2, ctx2 = self._ctl(
            door_sweep_enabled=True, door_sweep_views=2,
            door_sweep_deg=45.0, door_sweep_settle_sec=0.5,
            door_sweep_settle_after_turn=False, door_approach_verify=False)
        self._door_state(c2)
        c2.tick(ctx2, 10.0, self._act, {"motion": True, "nav_map": True})
        self.assertAlmostEqual(c2._door_next_at, 10.0 + 0.5, places=4,
                               msg="D006 关 = 旧 now+settle")

    # ---------------- bug③ 怪徘徊主动接近 ----------------
    def test_fight_approach_when_idle_moves_toward_threat(self):
        from core import fight as _fight
        ctx = FakeCtx()
        with mock.patch.dict(config.FIGHT, {
                "attack_r_px": 60.0, "weapon_slot": "1",
                "approach_when_idle_enabled": True, "approach_idle_sec": 0.0,
                "approach_step_sec": 0.0, "approach_max_steps": 10,
                "approach_max_r": 160.0}, clear=False):
            result, note = _fight.fight_threat(
                ctx, self._act, {"radius": 80.0})
        self.assertEqual(result, "wait")
        self.assertIn("主动接近", note)
        self.assertIn(("move", 1, 0, False), ctx.motion.events)
        self.assertIn(("stop",), ctx.motion.events)

    def test_fight_approach_when_idle_d006_off_waits(self):
        from core import fight as _fight
        ctx = FakeCtx()
        with mock.patch.dict(config.FIGHT, {
                "attack_r_px": 60.0, "weapon_slot": "1",
                "approach_when_idle_enabled": False}, clear=False):
            result, note = _fight.fight_threat(
                ctx, self._act, {"radius": 80.0})
        self.assertEqual(result, "wait")
        self.assertIn("等贴近", note, "D006 关 = 旧行为罚站")
        self.assertNotIn(("move", 1, 0, False), ctx.motion.events)

    # ---------------- bug③ 迎战锁超时交还导航 ----------------
    def test_fight_giveup_returns_to_nav_on_idle(self):
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_giveup_sec = 25.0
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._fight_now = mock.Mock(return_value=True)
        c._maybe_fight(ctx, 130.0, self._act, {"motion": True}, None)
        self.assertTrue(any("迎战锁超时" in m for m in ctx.logs))
        self.assertFalse(c._fight_pending)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertEqual(c._fight_pending_since, 0.0)
        self.assertFalse(c._fight_now.called, "超时直接交还，不再走本拍出刀链")

    def test_fight_giveup_not_before_timeout_and_d006_off(self):
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_giveup_sec = 25.0
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._fight_now = mock.Mock(return_value=True)
        c._maybe_fight(ctx, 110.0, self._act, {"motion": True}, None)
        self.assertFalse(any("迎战锁超时" in m for m in ctx.logs),
                         "未到 25s 不交还")

        c2, ctx2 = self._ctl()
        c2.fight_on = True
        c2.fight_giveup_sec = 0.0
        c2._fight_pending = True
        c2._fight_pending_since = 100.0
        c2._fight_now = mock.Mock(return_value=True)
        c2._maybe_fight(ctx2, 130.0, self._act, {"motion": True}, None)
        self.assertFalse(any("迎战锁超时" in m for m in ctx2.logs),
                         "D006 关 = 旧行为，无超时交还")


class Post234850FixesTests(unittest.TestCase):
    """2026-11-30 针对 234850 实机复盘的 4 项修复单元测试与 D006 验证。"""

    def _ctl(self, **cfg_kw):
        cfg = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            green35_subroute_enabled=False, chest_unlooted_reopen_map_enabled=False,
        )
        cfg.update(LEGACY_210342)
        cfg.update(cfg_kw)
        c = GlobalRouteController(
            cfg=cfg,
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "statue": {"id": "statue", "kind": "statue", "xy": (349.5, 80.2)},
            }),
            aligner=FakeAligner(),
            map_reader=FakeMapReader(),
            q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0,
        )
        return c, FakeCtx()

    def test_pc_map_bigchest_fullview_and_d006(self):
        import cv2
        from core.hud import MapReader

        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p34 = os.path.join(root_dir, "logs", "live_snaps_20261129_234850",
                           "235626_034_tick_NAV_OPEN_WAIT.jpg")
        p16 = os.path.join(root_dir, "logs", "live_snaps_20261129_234850",
                           "235323_016_tick_NAV_WALK.jpg")
        if not (os.path.isfile(p34) and os.path.isfile(p16)):
            self.skipTest("234850 实时抓帧不存在")
        im34 = cv2.imread(p34)
        im16 = cv2.imread(p16)
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_enabled", True)
        try:
            config.GLOBAL_ROUTE["map_bigchest_pc_enabled"] = True
            cs34 = mr.chests(im34, view="fullview")
            self.assertEqual(len(cs34), 2, f"034 应检出绿3与绿4共2个箱子: {cs34}")
            self.assertEqual(mr.chests(im16, view="fullview"), [])
            self.assertEqual(mr.chests(im34, view=None), [],
                             "view=None 仍严格回退旧单尺度")
            config.GLOBAL_ROUTE["map_bigchest_pc_enabled"] = False
            self.assertEqual(mr.chests(im34, view="fullview"), [],
                             "D006 map_bigchest_pc_enabled=False 禁用 PC 模板")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_enabled"] = orig

    def test_stall_count_resets_across_goal_door_fight_and_evac(self):
        c, ctx = self._ctl()
        obs = {"ok": True, "x": 350.0, "y": 100.0}
        c._target = {"id": "a", "kind": "xy", "xy": (400.0, 100.0)}

        c._stall_count = 3
        c._prev_obs_xy = (10.0, 10.0)
        c._set_goal(obs)
        self.assertEqual(c._stall_count, 0)
        self.assertIsNone(c._prev_obs_xy)

        c._stall_count = 3
        c._finish_door(ctx, "pressed")
        self.assertEqual(c._stall_count, 0)

        c._stall_count = 3
        c._end_fight_pending(now=100.0)
        self.assertEqual(c._stall_count, 0)

        c._stall_count = 3
        c._queue = [{"id": "b", "kind": "xy", "xy": (420.0, 100.0)}]
        c._next_target()
        self.assertEqual(c._stall_count, 0)

        c._stall_count = 3
        c.request_evac("test")
        self.assertEqual(c._stall_count, 0)

    def test_door_blind_skip_sec_long_cd_and_d006(self):
        def act(_c, _w, _r, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        # blind-F 使用较长的 door_blind_skip_sec=20.0
        c, ctx = self._ctl(
            door_sweep_enabled=False, door_blind_f_enabled=True,
            door_blind_f_wait_sec=0.0, door_f_wait_sec=0.5,
            door_retry_after_press_sec=6.0, door_blind_skip_sec=20.0,
            door_approach_step_px=0.0, door_approach_steps=0,
            door_approach_verify=False,
        )
        c._map_open = True
        c._begin_door(ctx, act, 100.0, {"x": 320.0, "y": 110.0},
                      (287.0, 118.0), "map")
        c._door_steps_left = 0
        c._door_next_at = 100.0
        c._tick_door_open(ctx, 100.0, act, {"motion": True, "interact": True},
                          {"door": {"present": False}})
        self.assertTrue(c._door_blind_pressed)
        c._tick_door_open(ctx, 101.0, act, {"motion": True, "interact": True},
                          {"door": {"present": False}})
        self.assertTrue(c._door_is_skipped((287.0, 118.0), 110.0))
        self.assertFalse(c._door_is_skipped((287.0, 118.0), 122.0))

        # 非盲按（真见室内门提示按 F）仍用较短的 door_retry_after_press_sec=6.0
        c2, ctx2 = self._ctl(
            door_sweep_enabled=False, door_f_wait_sec=0.5,
            door_retry_after_press_sec=6.0, door_blind_skip_sec=20.0,
            door_approach_step_px=0.0, door_approach_steps=0,
            door_approach_verify=False,
        )
        c2._map_open = True
        c2._begin_door(ctx2, act, 100.0, {"x": 320.0, "y": 110.0},
                       (287.0, 118.0), "map")
        c2._door_steps_left = 0
        c2._door_next_at = 100.0
        ctx2._door = {"present": True, "kind": "indoor_shut", "kind_score": 0.95,
                      "icon_bright": 0.4, "ring_bright": 0.0, "active": False}
        c2._tick_door_open(ctx2, 100.0, act, {"motion": True, "interact": True}, None)
        self.assertTrue(c2._door_pressed)
        self.assertFalse(c2._door_blind_pressed)
        ctx2._door = {"present": False}
        c2._tick_door_open(ctx2, 101.0, act, {"motion": True, "interact": True}, None)
        self.assertTrue(c2._door_is_skipped((287.0, 118.0), 104.0))
        self.assertFalse(c2._door_is_skipped((287.0, 118.0), 108.0))

        # D006：door_blind_skip_sec=0.0 退回 6.0s
        c3, ctx3 = self._ctl(
            door_sweep_enabled=False, door_blind_f_enabled=True,
            door_blind_f_wait_sec=0.0, door_f_wait_sec=0.5,
            door_retry_after_press_sec=6.0, door_blind_skip_sec=0.0,
            door_approach_step_px=0.0, door_approach_steps=0,
            door_approach_verify=False,
        )
        c3._map_open = True
        c3._begin_door(ctx3, act, 100.0, {"x": 320.0, "y": 110.0},
                       (287.0, 118.0), "map")
        c3._door_steps_left = 0
        c3._door_next_at = 100.0
        c3._tick_door_open(ctx3, 100.0, act, {"motion": True, "interact": True},
                           {"door": {"present": False}})
        c3._tick_door_open(ctx3, 101.0, act, {"motion": True, "interact": True},
                           {"door": {"present": False}})
        self.assertTrue(c3._door_is_skipped((287.0, 118.0), 104.0))
        self.assertFalse(c3._door_is_skipped((287.0, 118.0), 108.0))

    def test_map_threat_false_cd_suppresses_behind_wall_loop_and_d006(self):
        import cv2
        import numpy as np

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.circle(frame, (1072, 362), 6, (0, 0, 255), -1)   # dist=41.8 from (1113,354)
        c, ctx = self._ctl(
            fight_on=True, fight_interrupt_map=True, fight_trigger_px=75.0,
            map_threat_enabled=True, map_threat_roi=(600, 120, 1520, 900),
            map_threat_dist_px=95.0, map_threat_false_cd_sec=8.0,
        )
        c._map_reader = FakeMapReader(center=(1113.0, 354.0))
        ctx.frame = frame
        ctx.grab = lambda: frame
        c._map_open = True
        c.phase = NAV_WALK
        act = lambda *_a, **_kw: True

        self.assertTrue(c._maybe_fight(
            ctx, 100.0, act, {"motion": True}, types.SimpleNamespace(threats=None)))
        c._map_open = False
        c._maybe_fight(
            ctx, 101.0, act, {"motion": True}, types.SimpleNamespace(threats=None))
        self.assertFalse(c._fight_pending)
        self.assertIsNone(c._detect_map_threat(ctx, frame, now=105.0),
                          "隔墙红标 8s 冷却内不再重复关图")
        self.assertIsNotNone(c._detect_map_threat(ctx, frame, now=110.0),
                             "冷却过后恢复正常检测")

        # 贴身 <= 22px 永不抑制
        close_f = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.circle(close_f, (1100, 354), 6, (0, 0, 255), -1)
        self.assertIsNotNone(c._detect_map_threat(ctx, close_f, now=105.0))

        # D006：map_threat_false_cd_sec=0.0 不抑制
        c.map_threat_false_cd_sec = 0.0
        self.assertIsNotNone(c._detect_map_threat(ctx, frame, now=105.0))

    def test_patrol_arrive_px_statue8_north_gating_and_no_early_evac(self):
        c, ctx = self._ctl(
            room_loop_enabled=True, purple_patrol_route_enabled=True,
            purple_patrol_arrive_px=22.0, statue_arrive_px=8.0,
            goal_arrive_room_px=45.0, goal_arrive_px=24.0,
            map_chest_intercept=True, purple_chest_max=2,
        )
        c._target = {"id": "statue", "kind": "node", "xy": (349.5, 80.2)}
        self.assertAlmostEqual(c._goal_arrive_radius(), 8.0)
        c._target = {"id": "green3_chest_se", "kind": "xy", "xy": (526.0, 170.0)}
        self.assertAlmostEqual(c._goal_arrive_radius(), 22.0)
        c.purple_patrol_route_enabled = False
        self.assertAlmostEqual(c._goal_arrive_radius(), 45.0)
        c.purple_patrol_route_enabled = True

        # 雕像未解锁时跳过 green4_north；解锁后允许访问
        c._muse_done = False
        c._queue = [
            {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)},
            {"id": "exit", "kind": "node", "xy": None},
        ]
        c._next_target()
        self.assertEqual(c._target["id"], "exit")

        c._failed.pop("green4_north", None)
        c._muse_done = True
        c._queue = [{"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}]
        c._next_target()
        self.assertEqual(c._target["id"], "green4_north")

        # 扫到雕像后面封锁区的箱子时：排在 statue 后且未解锁前不提前撤离
        c._muse_done = False
        c._purple_added = 0
        c._visited_chests = []
        c._target = {"id": "green4_se", "kind": "xy", "xy": (370.0, 113.0)}
        c._queue = [
            {"id": "statue", "kind": "node", "xy": (349.5, 80.2)},
            {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)},
        ]
        c._last_obs = {"ok": True, "x": 359.0, "y": 73.0, "scale": 1.0,
                       "player_screen": (1144.0, 313.0), "view": "fullview"}
        c._map_reader = FakeMapReader(chests=[
            {"center": (1171, 279), "score": 0.96},  # (386, 39) 绿4北房内
            {"center": (1272, 354), "score": 0.87},  # (487, 114) 绿3
        ])
        c._intercept_chests(ctx, switch=True)
        q_ids = [t["id"] for t in c._queue]
        self.assertTrue(c._is_map_chest_target(), "reachable 绿3 应立即切换")
        self.assertLess(q_ids.index("statue"),
                        max(i for i, tid in enumerate(q_ids) if tid.startswith("map_chest_")),
                        "绿4 北房内宝箱必须排在 statue 解锁之后")

        # statue 完成后仍有排队紫箱 ⇒ 不能提前撤离
        c._muse_done = True
        c._purple_added = 2
        self.assertFalse(c._room_loop_maybe_evac(200.0))

    # ---- 2026-11-30 agent-6：改动B（贴身红标保命出刀）/ 改动C（雕像停位精度）----

    def _pending_ctl(self, dist, xy, **cfg_kw):
        """构造已进入迎战锁、地图确已关、小雷达空的 pending 场景。"""
        kw = dict(fight_on=True, fight_interrupt_map=True,
                  map_threat_enabled=True, map_threat_false_cd_sec=8.0)
        kw.update(LEGACY_210342)
        kw.update(cfg_kw)
        c, ctx = self._ctl(**kw)
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._map_open = False
        c._map_close_forced = False
        c._fight_last_at = 0.0
        c._map_threat_triggered = (xy, dist)
        return c, ctx

    def test_map_red_close_pending_forces_fight_not_end(self):
        # B①：大地图贴身红标 dist=6.7 + 小雷达 None → 兜底强出刀，不进 _end_fight_pending
        c, ctx = self._pending_ctl(6.7, (1106.0, 354.0))
        fought, ended = [], []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        c._end_fight_pending = lambda now=None: (ended.append(now), True)[1]
        act = lambda *_a, **_kw: True
        r = c._maybe_fight(ctx, 100.0, act, {"motion": True},
                           types.SimpleNamespace(threats=None))
        self.assertTrue(r)
        self.assertEqual(len(fought), 1, "贴身红标必须交给 _fight_now")
        self.assertEqual(ended, [], "贴身红标不得进 _end_fight_pending")
        self.assertEqual(fought[0]["source"], "map_red")
        self.assertIsNone(fought[0]["bearing_deg"])
        self.assertAlmostEqual(fought[0]["radius"], 6.7)
        self.assertAlmostEqual(fought[0]["center"][0], 1106.0)

    def test_map_red_far_pending_still_writes_false_suppression(self):
        # B②：dist=47(>22) + 小雷达 None → 仍写隔墙误报抑制（不被破坏）
        c, ctx = self._pending_ctl(47.0, (1072.0, 362.0))
        fought = []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        act = lambda *_a, **_kw: True
        c._maybe_fight(ctx, 100.0, act, {"motion": True},
                       types.SimpleNamespace(threats=None))
        self.assertEqual(fought, [], "隔墙远红标不得强出刀")
        self.assertFalse(c._fight_pending)
        self.assertAlmostEqual(c._map_threat_false_until, 108.0)
        self.assertEqual(c._map_threat_false_xy, (1072.0, 362.0))

    def test_map_red_force_off_restores_old_end_pending(self):
        # B⑤：p4_force_on_map_red=False → 贴身 dist 也走旧 _end_fight_pending（写抑制），
        #     绝不构造 map_red 兜底强出刀（逐项等价旧行为）
        c, ctx = self._pending_ctl(6.7, (1106.0, 354.0))
        c.p4_force_on_map_red = False
        fought = []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        act = lambda *_a, **_kw: True
        c._maybe_fight(ctx, 100.0, act, {"motion": True},
                       types.SimpleNamespace(threats=None))
        self.assertEqual(fought, [], "关闭开关后不得强出刀")
        self.assertFalse(c._fight_pending)
        self.assertAlmostEqual(c._map_threat_false_until, 108.0,
                               msg="旧行为：任何 dist 的 trig 都写抑制")

    def test_statue_approach_offset_and_radius8_with_d006(self):
        # C③：offset 生效 → goal 平移到 R=(347.5,76.9)、半径 8；
        #     D006 回退：offset_enabled=False → 节点中心；arrive_px=16 → 半径 16
        c, ctx = self._ctl(statue_arrive_px=8.0,
                           statue_approach_offset=(-2.0, -3.3),
                           statue_approach_offset_enabled=True)
        c._target = {"id": "statue", "kind": "node", "xy": (349.5, 80.2)}
        obs = {"ok": True, "x": 350.0, "y": 100.0}
        self.assertAlmostEqual(c._goal_arrive_radius(), 8.0)
        c._set_goal(obs)
        spec = c.navigator.goals[-1][1]
        self.assertAlmostEqual(spec[0], 347.5, places=4)
        self.assertAlmostEqual(spec[1], 76.9, places=4)
        # D006：关 offset → 沿用节点中心（spec 为 node id 字符串，旧行为）
        c.statue_approach_offset_enabled = False
        c._set_goal(obs)
        self.assertEqual(c.navigator.goals[-1][1], "statue")
        # D006：arrive_px 回退 16 → 半径 16
        c.statue_arrive_px = 16.0
        self.assertAlmostEqual(c._goal_arrive_radius(), 16.0)

    def _fullview_guard_ctl(self, **cfg):
        guard = dict(fullview_refresh_guard_enabled=True,
                     fullview_min_room_sum=1000.0,
                     fullview_min_floor_ratio=0.02,
                     fullview_guard_max_retries=2)
        guard.update(LEGACY_210342)
        guard.update(cfg)
        c, ctx = self._ctl(**guard)
        c.log = ctx.log
        c.phase = NAV_OPEN_WAIT
        c._map_open = False
        c._target = {"id": "green1_chest_sw", "kind": "node",
                     "xy": (250.0, 498.0)}
        c._target_spec = "green1_chest_sw"
        c._queue = []
        snaps = []

        def _snap(_ctx, tag, now=None, force=False):
            if force or tag == "fullview_empty":
                snaps.append((tag, force))
            return bool(force)

        c._save_live_snap = _snap
        c._snaps = snaps
        c._close_calls = []
        c._close_map_fn = lambda _ctx, _act: (c._close_calls.append(True)
                                             or True)
        c._open_calls = []
        c._open_map_fn = lambda _ctx, _act: (c._open_calls.append(True)
                                            or True)
        return c, ctx

    def test_fullview_empty_guard_closes_map_and_snaps(self):
        c, ctx = self._fullview_guard_ctl()
        c._map_reader = _FullviewTextureMapReader(room_sum=0.0,
                                                  floor_ratio=0.003)
        act = lambda *_a, **_kw: True
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 100.0, act, ready=ready)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertFalse(c.map_open)
        self.assertEqual(c._fullview_refresh_retries, 1)
        self.assertEqual(len(c._close_calls), 1)
        self.assertIn(("fullview_empty", True), c._snaps)
        self.assertTrue(any("全览空图" in s for s in ctx.logs))

    def test_fullview_guard_normal_texture_keeps_old_nav_walk(self):
        c, ctx = self._fullview_guard_ctl()
        c._map_reader = _FullviewTextureMapReader(room_sum=32091.0,
                                                  floor_ratio=0.056)
        act = lambda *_a, **_kw: True
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 100.0, act, ready=ready)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertTrue(c.map_open)
        self.assertEqual(len(c._close_calls), 0)
        self.assertEqual(c._snaps, [])
        self.assertEqual(c._fullview_refresh_retries, 0)

    def test_fullview_guard_d006_off_restores_old_behavior(self):
        c, ctx = self._fullview_guard_ctl(fullview_refresh_guard_enabled=False)
        reader = _FullviewTextureMapReader(room_sum=0.0, floor_ratio=0.003)
        c._map_reader = reader
        act = lambda *_a, **_kw: True
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 100.0, act, ready=ready)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertTrue(c.map_open)
        self.assertEqual(reader.rooms_calls, 0)
        self.assertEqual(reader.mask_calls, 0)
        self.assertEqual(len(c._close_calls), 0)
        self.assertEqual(c._snaps, [])

    def test_fullview_guard_missing_texture_methods_fall_back(self):
        c, ctx = self._fullview_guard_ctl()
        act = lambda *_a, **_kw: True
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 100.0, act, ready=ready)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertTrue(c.map_open)
        self.assertEqual(len(c._close_calls), 0)
        self.assertEqual(c._snaps, [])

    def test_fullview_guard_retry_cap_does_not_loop_forever(self):
        c, ctx = self._fullview_guard_ctl(fullview_guard_max_retries=1)
        c._map_reader = _FullviewTextureMapReader(room_sum=0.0,
                                                  floor_ratio=0.003)
        act = lambda *_a, **_kw: True
        ready = {"nav_map": True, "motion": True, "q_scan": True}
        c.tick(ctx, 100.0, act, ready=ready)
        self.assertEqual(c._fullview_refresh_retries, 1)
        self.assertEqual(len(c._close_calls), 1)
        c.phase = NAV_OPEN_WAIT
        c._map_open = False
        c.tick(ctx, 101.0, act, ready=ready)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertEqual(c._fullview_refresh_retries, 1)
        self.assertEqual(len(c._close_calls), 1)
        self.assertTrue(any("已达重开上限" in s for s in ctx.logs))


class Green35SubrouteTests(unittest.TestCase):
    """★ 2026-11-30 用户口径：绿3 内房编号绿3.5；无门交互、唯一出入口防困。"""

    def _ctl(self, *, nav=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            map_chest_intercept=True, purple_chest_max=2,
            map_chest_dot_guard_enabled=False, map_chest_dot_exclude_px=0.0,
            map_chest_min_dist_px=0.0, map_chest_anchor_snap_enabled=False,
            map_chest_anchor_snap_px=0.0, map_chest_arrive_px=8.0,
            chest_unlooted_retry_enabled=True, chest_q_fail_retry_max=1,
            chest_unlooted_reopen_map_enabled=True,
            green35_subroute_enabled=True,
            green35_rect=(470.0, 95.0, 540.0, 160.0),
            green35_gate_xy=(541.9, 107.6),
            green35_stuck_sec=45.0,
            chest_scan_interval_sec=0.0,
            stuck_replan_sec=0.0, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_obstacle_radius_px=14.0,
            door_scan_enabled=True, pc_exit_return_enabled=True,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def _chest_scene(self, chests=None, **cfg):
        c, ctx = self._ctl(**cfg)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green1_chest_sw", "kind": "xy", "xy": (341.0, 350.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._map_reader = FakeMapReader(chests=chests or [
            {"center": (1150, 255), "score": 0.9},  # canvas (490, 115) 绿3.5 内箱
        ])
        return c, ctx

    def _active_inner(self, **cfg):
        c, ctx = self._ctl(**cfg)
        tid = "map_chest_1"
        xy = (490.0, 115.0)
        c._map_open = False
        c.phase = NAV_WALK
        c._target = {"id": tid, "kind": "xy", "xy": xy, "green35_chest": True}
        c._target_spec = tid
        c._green35_active = True
        c._green35_chest_tid = tid
        c._green35_chest_xy = xy
        c._green35_exit_pending = False
        c._green35_stage_t0 = 0.0
        c._chest_retry = {}
        c._pending_unlooted_chests = []
        c._q_target = None
        c._q_done = False
        c._q_loot_handed = False
        return c, ctx, tid, xy

    def test_config_d006_keys_and_region_alias(self):
        for key in ("green35_subroute_enabled", "green35_rect",
                    "green35_gate_xy", "green35_stuck_sec",
                    "chest_unlooted_reopen_map_enabled",
                    "pickup_while_map_open_enabled"):
            self.assertIn(key, config.GLOBAL_ROUTE)
        self.assertTrue(config.GLOBAL_ROUTE["green35_subroute_enabled"])
        rk_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "core", "region_knowledge.py")
        with open(rk_path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("绿3.5", src)
        self.assertIn("无门交互", src)
        self.assertIn("唯一出入口需防困", src)

    def test_intercept_expands_gate_then_chest_and_d006_off_legacy(self):
        c, ctx = self._chest_scene()
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._target["id"], "green35_gate")
        self.assertEqual(c._target["xy"], (541.9, 107.6))
        self.assertTrue(c._green35_active)
        self.assertEqual(c._green35_chest_tid, "map_chest_1")
        self.assertEqual(c._green35_chest_xy, (490.0, 115.0))
        self.assertTrue(c._queue)
        chest = c._queue[0]
        self.assertTrue(chest["id"].startswith("map_chest_"))
        self.assertEqual(chest["xy"], (490.0, 115.0))
        self.assertTrue(chest.get("green35_chest"))
        self.assertIn((490.0, 115.0), c._pending_unlooted_chests)

        c2, ctx2 = self._chest_scene(green35_subroute_enabled=False)
        c2._intercept_chests(ctx2, switch=True)
        self.assertTrue(c2._target["id"].startswith("map_chest_"))
        self.assertEqual(c2._target["xy"], (490.0, 115.0))
        self.assertFalse(c2._green35_active)
        self.assertNotIn("green35_gate", [t.get("id") for t in c2._queue])

    def test_gate_arrival_advances_without_map_close_q_or_f(self):
        c, ctx = self._chest_scene()
        c._intercept_chests(ctx, switch=True)
        c._close_calls.clear()
        c._map_open = True
        c.phase = NAV_WALK
        c._phase_after_arrival(ctx, self._act, {"motion": True}, None)
        self.assertTrue(c._target["id"].startswith("map_chest_"))
        self.assertEqual(c._target["xy"], (490.0, 115.0))
        self.assertEqual(c.phase, NAV_WALK)
        self.assertEqual(len(c._close_calls), 0)
        names = [e[0] for e in ctx.inp.events]
        self.assertNotIn("key_tap", names)
        self.assertNotIn("right_click", names)
        self.assertNotEqual(c.phase, NAV_CLOSE)

    def test_inner_chest_unlooted_opens_map_when_closed_and_d006_off_walks(self):
        c, ctx, tid, xy = self._active_inner()
        c._complete_target(100.0, looted=False)
        self.assertEqual(c._chest_retry.get(tid), 1)
        self.assertEqual(c.phase, NAV_OPEN, "关图 Q 后重试必须先重开全览")
        self.assertEqual(c._target["id"], tid)
        self.assertIn(xy, c._pending_unlooted_chests)
        self.assertTrue(c._green35_active)

        c2, ctx2, tid2, xy2 = self._active_inner(
            chest_unlooted_reopen_map_enabled=False)
        c2._complete_target(100.0, looted=False)
        self.assertEqual(c2.phase, NAV_WALK, "D006 关重开图恢复旧行为")
        self.assertEqual(c2._target["id"], tid2)
        self.assertIn(xy2, c2._pending_unlooted_chests)

    def test_inner_chest_looted_forces_exit_and_exit_arrival_clears_subroute(self):
        c, ctx, tid, xy = self._active_inner()
        c._queue = [{"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}]
        c._complete_target(100.0, looted=True)
        self.assertEqual(c._target["id"], "green35_exit")
        self.assertEqual(c._target["xy"], (541.9, 107.6))
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._green35_exit_pending)
        self.assertIn(xy, c._visited_chests)

        c._map_open = True
        c.phase = NAV_WALK
        c._phase_after_arrival(ctx, self._act, {"motion": True}, None)
        self.assertFalse(c._green35_active)
        self.assertIsNone(c._green35_chest_tid)
        self.assertEqual(c._target["id"], "green4_north")
        self.assertNotIn(xy, c._pending_unlooted_chests)

    def test_stuck_forces_exit_then_exit_stuck_abandons_room(self):
        c, ctx, tid, xy = self._active_inner()
        c._map_open = True
        c._queue = [{"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}]
        handled, nxt = c._skip_target(100.0, "stuck", ctx=ctx,
                                      act=self._act, ready={"motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c._target["id"], "green35_exit")
        self.assertEqual(c._target["xy"], (541.9, 107.6))
        self.assertEqual(c.phase, NAV_WALK)

        handled, nxt = c._skip_target(101.0, "stuck", ctx=ctx,
                                      act=self._act, ready={"motion": True})
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertFalse(c._green35_active)
        self.assertEqual(c._target["id"], "green4_north")

    def test_green35_timeout_and_no_dynamic_circle(self):
        class _Nav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.dynamic_blocked = []
                self.added = []

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                self.added.append((xy[0], xy[1], radius_px))
                return True

        nav = _Nav()
        c, ctx = self._ctl(
            nav=nav, green35_stuck_sec=45.0,
            stuck_replan_sec=1.0, stuck_replan_px=5.0,
            stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_obstacle_radius_px=14.0)
        c._green35_active = True
        c._green35_chest_tid = "map_chest_1"
        c._green35_chest_xy = (490.0, 115.0)
        c._target = {"id": "map_chest_1", "kind": "xy",
                     "xy": (490.0, 115.0), "green35_chest": True}
        self.assertAlmostEqual(c._target_timeout_sec(), 45.0)
        obs = {"ok": True, "x": 500.0, "y": 120.0}
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(ctx, 102.0, obs, act, {"motion": True}))
        self.assertEqual(nav.added, [], "绿3.5 禁动态落圆，避免自堵唯一出入口")
        self.assertEqual(nav.dynamic_blocked, [])

    def test_green35_disables_door_scan_in_nav_walk(self):
        calls = []
        c, ctx = self._ctl(green35_stuck_sec=0.0)
        c._green35_active = True
        c._green35_chest_tid = "map_chest_1"
        c._green35_chest_xy = (490.0, 115.0)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green35_gate", "kind": "xy", "xy": (541.9, 107.6)}
        c._target_spec = (541.9, 107.6)
        c._need_goal = False
        c._entry_walker_attached = True
        c._intercept_done = True
        c.chest_scan_interval_sec = 0.0
        c.stuck_replan_sec = 0.0
        c.target_timeout_sec = 0.0
        c._maybe_begin_door = lambda *a, **kw: (calls.append(True), True)[1]
        c._maybe_fight = lambda *a, **kw: False
        c._maybe_refresh_run = lambda *a, **kw: None
        act = lambda *a, **kw: True
        c._tick_impl(ctx, 100.0, act,
                     ready={"nav_map": True, "motion": True, "q_scan": True})
        self.assertEqual(calls, [], "绿3.5 内房无可交互门，期间不得触发关图按 F")
        self.assertNotIn(("key_tap", "f"), ctx.inp.events)

    def test_request_evac_clears_green35_state(self):
        c, ctx = self._ctl()
        c._green35_active = True
        c._green35_chest_tid = "map_chest_1"
        c._green35_chest_xy = (490.0, 115.0)
        c._green35_exit_pending = True
        c.request_evac("time_budget")
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._target["id"], "exit")
        self.assertFalse(c._green35_active)
        self.assertIsNone(c._green35_chest_tid)
        self.assertIsNone(c._green35_chest_xy)
        self.assertFalse(c._green35_exit_pending)


class ThreeIssue210342Tests(unittest.TestCase):
    """210342 三问题 D006 新行为：门无进展中断/门附近禁落圆/地图威胁假阳闸/
    pending 兜底须小雷达复证/Q 交接不立刻 looted。旧行为回退见 LEGACY_210342。"""

    def _ctl(self, *, nav=None, aligner=None, map_reader=None, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, cursor_safe_xy=(960, 120),
            door_check_radius_px=35.0, door_check_cd_sec=0.0,
            door_approach_verify=True, door_interact_px=24.0, door_approach_rounds=2,
            door_approach_steps=3, door_approach_max_steps=24, door_approach_step_px=4.0,
            door_sweep_enabled=True, door_sweep_views=1, door_sweep_deg=45.0,
            door_sweep_settle_after_turn=True, door_phase_timeout_sec=0.0,
            door_blind_f_enabled=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_replan_max=3,
            stuck_box_sec=0.0, stuck_obstacle_radius_px=14.0,
            map_threat_enabled=True, map_threat_roi=(600, 120, 1520, 900),
            map_threat_dist_px=95.0, map_threat_false_cd_sec=8.0,
            fight_on=True, fight_interrupt_map=True, fight_cooldown_sec=0.0,
            room_loot_budget_sec=0.0, evac_via_astar=True, time_budget_sec=0.0,
            # ★ 2026-12-05 idv_b13_stability D006：本类只测 210342 四项，不测 D 滞回；
            #   旧用例（require_radar 空雷达交还）显式关新键保持旧行为。
            fight_clear_confirm_ticks=1,
        )
        c.update(cfg)
        ctl = GlobalRouteController(
            cfg=c, graph=FakeGraph(), aligner=aligner or FakeAligner(),
            map_reader=map_reader or FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(), clock=lambda: 100.0,
            open_map_fn=lambda *a, **k: True, close_map_fn=lambda *a, **k: True)
        ctx = FakeCtx()
        return ctl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def test_config_d006_keys_present(self):
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr["door_approach_verify_no_progress_break"], True)
        self.assertEqual(gr["door_verify_progress_px"], 3.0)
        self.assertIs(gr["door_stuck_inject_enabled"], False)
        self.assertEqual(gr["door_stuck_near_px"], 120.0)
        self.assertIs(gr["q_loot_mark_looted_enabled"], False)
        self.assertIs(gr["map_threat_require_map_open"], True)
        self.assertIs(gr["map_threat_require_player"], True)
        self.assertEqual(gr["map_threat_min_dist_px"], 4.0)
        it = config.INTERACT
        self.assertIs(it["chest_chain_enabled"], True)
        self.assertEqual(it["chest_chain_max_acts"], 12)
        self.assertEqual(it["chest_chain_new_badge_px"], 120.0)
        self.assertIs(config.FIGHT["p4_force_on_map_red_require_radar"], False)

    def _door_state(self, c):
        c.phase = DOOR_OPEN
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (300.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_approach_rounds = 0
        c._map_open = False

    def test_door_verify_no_progress_break_stops_reapproach(self):
        c, ctx = self._ctl()
        self._door_state(c)
        c._aligner.obs = {"ok": True, "x": 250.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c._door_verify_last_dist = 50.0   # 上一轮也是 50px → 无进展
        c._door_next_at = 0.0
        c._tick_door_open(ctx, 100.0, self._act, {"motion": True, "nav_map": True},
                          types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c._door_steps_left, 0, "无进展不得再逼近")
        self.assertIn(("turn_deg", 45.0), ctx.motion.events, "无进展应直接进扫视")

    def test_door_verify_progress_break_off_restores_reapproach(self):
        c, ctx = self._ctl(door_approach_verify_no_progress_break=False)
        self._door_state(c)
        c._aligner.obs = {"ok": True, "x": 250.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}
        c._door_verify_last_dist = 50.0
        c._door_next_at = 0.0
        c._tick_door_open(ctx, 100.0, self._act, {"motion": True, "nav_map": True},
                          types.SimpleNamespace(door={"present": False}))
        self.assertGreater(c._door_steps_left, 0, "D006 关闭 → 旧行为仍再逼近")
        self.assertEqual(c._door_approach_rounds, 1)

    def test_door_stuck_inject_disabled_near_door(self):
        class _SpyNav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.waypoints = []
                self.wp_idx = 0
                self.dynamic_blocked = []
                self.added = []

            def add_dynamic_obstacle(self, xy, radius_px=None):
                self.added.append((xy, radius_px))
                self.dynamic_blocked.append(xy)
                return True

        nav = _SpyNav()
        c, ctx = self._ctl(nav=nav)
        c.phase = DOOR_OPEN
        c._door_target_canvas = (300.0, 400.0)
        c._target = {"id": "room", "kind": "xy", "xy": (300.0, 400.0)}
        c._stuck_anchor = (300.0, 400.0)
        c._stuck_since = 0.0
        c._stuck_replans = 0
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0}
        c._maybe_replan_stuck(ctx, 10.0, obs, self._act, {"motion": True})
        self.assertEqual(nav.added, [], "门相位禁动态落圆")

    def test_door_stuck_inject_enabled_restores_circle(self):
        class _SpyNav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.waypoints = []
                self.wp_idx = 0
                self.dynamic_blocked = []
                self.added = []

            def add_dynamic_obstacle(self, xy, radius_px=None):
                self.added.append((xy, radius_px))
                return True

        nav = _SpyNav()
        c, ctx = self._ctl(nav=nav, door_stuck_inject_enabled=True)
        c.phase = DOOR_OPEN
        c._door_target_canvas = (300.0, 400.0)
        c._target = {"id": "room", "kind": "xy", "xy": (300.0, 400.0)}
        c._stuck_anchor = (300.0, 400.0)
        c._stuck_since = 0.0
        c._stuck_replans = 0
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0}
        c._maybe_replan_stuck(ctx, 10.0, obs, self._act, {"motion": True})
        self.assertEqual(len(nav.added), 1, "D006 关闭 → 旧行为仍落圆")

    def _red_frame(self):
        import cv2
        import numpy as np
        f = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.circle(f, (1072, 362), 6, (0, 0, 255), -1)
        return f

    def test_map_threat_require_map_open_blocks_3d(self):
        c, ctx = self._ctl()
        c._map_reader = FakeMapReader(center=(1113.0, 354.0))
        c._map_open = True
        c.phase = NAV_WALK
        c._actual_map_open = lambda _ctx: False   # 真实闸：地图没开（3D 帧）
        ctx.frame = self._red_frame()
        ctx.grab = lambda: ctx.frame
        self.assertIsNone(c._detect_map_threat(ctx, ctx.frame, now=100.0))

    def test_map_threat_require_map_open_off_restores(self):
        c, ctx = self._ctl(map_threat_require_map_open=False)
        c._map_reader = FakeMapReader(center=(1113.0, 354.0))
        c._map_open = True
        c.phase = NAV_WALK
        c._actual_map_open = lambda _ctx: False
        ctx.frame = self._red_frame()
        ctx.grab = lambda: ctx.frame
        self.assertIsNotNone(c._detect_map_threat(ctx, ctx.frame, now=100.0))

    def test_map_threat_require_player_blocks_no_player(self):
        c, ctx = self._ctl()
        c._map_reader = FakeMapReader(center=(1113.0, 354.0), player_on=False)
        c._map_open = True
        c.phase = NAV_WALK
        c._actual_map_open = lambda _ctx: True
        ctx.frame = self._red_frame()
        ctx.grab = lambda: ctx.frame
        self.assertIsNone(c._detect_map_threat(ctx, ctx.frame, now=100.0),
                          "读不到玩家中心不得把红 blob 当 dist=0 贴身威胁")

    def test_map_threat_require_player_off_restores_dist0(self):
        c, ctx = self._ctl(map_threat_require_player=False)
        c._map_reader = FakeMapReader(center=(1113.0, 354.0), player_on=False)
        c._map_open = True
        c.phase = NAV_WALK
        c._actual_map_open = lambda _ctx: True
        ctx.frame = self._red_frame()
        ctx.grab = lambda: ctx.frame
        th = c._detect_map_threat(ctx, ctx.frame, now=100.0)
        self.assertIsNotNone(th)
        self.assertEqual(th["radius"], 0.0)

    def test_map_threat_min_dist_filters_self_red(self):
        import cv2
        import numpy as np
        c, ctx = self._ctl()
        c._map_reader = FakeMapReader(center=(1100.0, 354.0))
        c._map_open = True
        c.phase = NAV_WALK
        c._actual_map_open = lambda _ctx: True
        f = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.circle(f, (1100, 354), 6, (0, 0, 255), -1)   # 与玩家重合 dist≈0
        ctx.frame = f
        ctx.grab = lambda: f
        self.assertIsNone(c._detect_map_threat(ctx, f, now=100.0),
                          "距玩家≤min_dist 的自身红标应过滤")

    def test_pending_require_radar_blocks_force(self):
        c, ctx = self._ctl(p4_force_on_map_red_require_radar=True)
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._map_open = False
        c._map_close_forced = False
        c._fight_last_at = 0.0
        c._map_threat_triggered = ((1106.0, 354.0), 6.7)
        fought, ended = [], []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        c._end_fight_pending = lambda now=None: (ended.append(now), True)[1]
        p = types.SimpleNamespace(threats=None)
        c._maybe_fight(ctx, 100.0, self._act, {"motion": True}, p)
        self.assertEqual(fought, [], "require_radar=True 小雷达空不得兜底强出刀")
        self.assertEqual(len(ended), 1)

    def test_pending_require_radar_off_restores_force(self):
        c, ctx = self._ctl(p4_force_on_map_red_require_radar=False)
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._map_open = False
        c._map_close_forced = False
        c._fight_last_at = 0.0
        c._map_threat_triggered = ((1106.0, 354.0), 6.7)
        fought, ended = [], []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        c._end_fight_pending = lambda now=None: (ended.append(now), True)[1]
        p = types.SimpleNamespace(threats=None)
        c._maybe_fight(ctx, 100.0, self._act, {"motion": True}, p)
        self.assertEqual(len(fought), 1, "D006 关闭 → 旧贴身红标兜底强出刀")
        self.assertEqual(fought[0]["source"], "map_red")

    def test_q_loot_mark_looted_off_skips_visited(self):
        c, ctx = self._ctl(purple_patrol_route_enabled=True)
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (490.0, 115.0)}
        c._q_loot_handed = True
        c._q_done = False
        c.phase = Q_LOOT
        c._tick_q(ctx, 10.0, self._act, {"motion": True}, None)
        self.assertNotIn((490.0, 115.0), c._visited_chests,
                         "looted=None 不得过早记 visited_chests")

    def test_q_loot_mark_looted_on_marks_visited(self):
        c, ctx = self._ctl(q_loot_mark_looted_enabled=True)
        c._target = {"id": "map_chest_1", "kind": "xy", "xy": (490.0, 115.0)}
        c._q_loot_handed = True
        c._q_done = False
        c.phase = Q_LOOT
        c._tick_q(ctx, 10.0, self._act, {"motion": True}, None)
        self.assertIn((490.0, 115.0), c._visited_chests,
                      "D006 关闭 → 旧行为交接即记 visited")


class DeadEndPersist115857Tests(unittest.TestCase):
    """115857 紫箱死路：静态封带 + 退避弹出圆升级持久死路（D006 可回退）。"""

    def test_config_deadend_keys_and_hatch_rect(self):
        self.assertTrue(config.GLOBAL_ROUTE.get("stuck_deadend_persist_enabled", False))
        rects = config.GLOBAL_ROUTE.get("deadend_block_rects", ())
        self.assertIn((328, 242, 400, 276), rects)
        self.assertIn((210, 445, 244, 484), rects)
        self.assertIn((153, 446, 187, 456), rects)
        self.assertNotIn((184, 430, 244, 480), rects)

    def test_hatch_static_block_reroutes_south(self):
        from core.map_graph import MapGraph
        g = MapGraph.load()
        p = g.plan((383.6, 280.5), (492.0, 128.0))
        self.assertTrue(p.get("ok"))
        wps = p.get("waypoints") or []
        for w in wps:
            self.assertFalse(328 <= w[0] <= 400 and 242 <= w[1] <= 276,
                             "路径不得穿过深橙斜纹死路封带")
        self.assertGreaterEqual(wps[2][1], 282.0, "封带后路径南折绕过斜纹角")

    def _nav(self, persist):
        from core.node_nav import GlobalNavigator
        from core.map_graph import MapGraph
        return GlobalNavigator(MapGraph.load(),
                               cfg={"stuck_deadend_persist_enabled": persist})

    def test_popped_circle_persisted_when_detour_exists(self):
        nav = self._nav(True)
        nav.add_dynamic_obstacle((395.0, 273.0), radius_px=14.0)

        def fake_plan(start, goal, blocked_zones=None):
            if any(math.hypot(c[0] - 395.0, c[1] - 273.0) < 1.0
                   for c in nav.dynamic_blocked):
                return {"ok": False, "reason": "dyn_block"}
            return {"ok": True, "waypoints": [start, goal], "goal": goal}
        nav._plan = fake_plan
        nav.set_goal((383.6, 280.5), (492.0, 128.0), preserve_dynamic_blocked=True)
        self.assertTrue(nav.plan_result.get("ok"))
        self.assertEqual(len(nav.persistent_blocked), 1, "弹出圆应升级持久死路封带")
        self.assertAlmostEqual(nav.persistent_blocked[0][0], 395.0)
        self.assertEqual(nav.dynamic_blocked, [], "临时圆已弹出")

    def test_no_detour_reverts_persist(self):
        nav = self._nav(True)
        nav.add_dynamic_obstacle((395.0, 273.0), radius_px=14.0)

        def fake_plan(start, goal, blocked_zones=None):
            blocked = list(blocked_zones or [])
            if any(math.hypot(c[0] - 395.0, c[1] - 273.0) < 1.0 for c in blocked):
                return {"ok": False, "reason": "block"}
            return {"ok": True, "waypoints": [start, goal], "goal": goal}
        nav._plan = fake_plan
        nav.set_goal((383.6, 280.5), (492.0, 128.0), preserve_dynamic_blocked=True)
        self.assertTrue(nav.plan_result.get("ok"), "无绕路时恢复原路（旧行为）")
        self.assertEqual(nav.persistent_blocked, [], "无绕路不得持久封死")

    def test_d006_off_keeps_old_pop_discard(self):
        nav = self._nav(False)
        nav.add_dynamic_obstacle((395.0, 273.0), radius_px=14.0)

        def fake_plan(start, goal, blocked_zones=None):
            if any(math.hypot(c[0] - 395.0, c[1] - 273.0) < 1.0
                   for c in nav.dynamic_blocked):
                return {"ok": False, "reason": "dyn_block"}
            return {"ok": True, "waypoints": [start, goal], "goal": goal}
        nav._plan = fake_plan
        nav.set_goal((383.6, 280.5), (492.0, 128.0), preserve_dynamic_blocked=True)
        self.assertTrue(nav.plan_result.get("ok"))
        self.assertEqual(nav.persistent_blocked, [], "D006 关：弹出即丢弃，不持久封")

    def test_clear_persistent_obstacles(self):
        nav = self._nav(True)
        nav.persistent_blocked.append((1.0, 2.0, 3.0))
        nav.clear_persistent_obstacles()
        self.assertEqual(nav.persistent_blocked, [])


class Improve143153Tests(unittest.TestCase):
    # 143153 B1 预转向 / C 高烛台封带+左前退避 / D --sec 透传（F 提速针子在 test_pickup）。

    def _ctl2(self, *, nav=None, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=nav or FakeNavigator(),
            open_map_fn=lambda *a: True, close_map_fn=lambda *a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def test_config_pre_turn_and_left_keys(self):
        self.assertFalse(
            config.GLOBAL_ROUTE.get("pre_turn_on_right_enabled", False),
            "202410 真机跑反后 B1 预转向默认关闭")
        self.assertAlmostEqual(
            float(config.GLOBAL_ROUTE.get("pre_turn_right_deg", 0.0)), 20.0)
        self.assertGreaterEqual(
            float(config.GLOBAL_ROUTE.get("pre_turn_min_side_px", 0.0)), 12.0)
        self.assertTrue(config.GLOBAL_ROUTE.get("stuck_prefer_left_forward_enabled", False))
        self.assertEqual(
            tuple(config.GLOBAL_ROUTE.get("stuck_prefer_left_rect", ())),
            (290, 480, 360, 570))

    def test_high_candelabra_static_block_disabled_after_202410(self):
        self.assertEqual(
            tuple(config.GLOBAL_ROUTE.get("high_candelabra_block_rects", ())), (),
            "202410 真机跑反后生产默认不得再并高烛台宽封带")
        self.assertNotIn((318, 488, 348, 560),
                         config.GLOBAL_ROUTE.get("deadend_block_rects", ()))

    def test_default_mapgraph_excludes_high_candelabra(self):
        from core.map_graph import MapGraph
        g = MapGraph.load()
        p = g.plan((300.0, 545.0), (457.0, 461.0))
        self.assertTrue(p.get("ok"))
        wps = p.get("waypoints") or []
        self.assertGreaterEqual(wps[2][0], 300.0,
                                "默认离线仿真图必须保留旧右侧路径基线")

    def test_high_candelabra_reroutes_left(self):
        from core.map_graph import MapGraph
        _gr = config.GLOBAL_ROUTE
        _rects = tuple(_gr.get("rail_block_rects", ()) or ())
        # D006 显式复原旧封带：验证机制仍可手动启用；202410 后生产默认空。
        _rects += ((318, 488, 348, 560),)
        g = MapGraph.load(cfg={"rail_block_rects": _rects})
        p = g.plan((300.0, 545.0), (457.0, 461.0))
        self.assertTrue(p.get("ok"))
        wps = p.get("waypoints") or []
        for w in wps:
            self.assertFalse(318 <= w[0] <= 348 and 488 <= w[1] <= 560,
                             "路径不得穿过高烛台封带")
        self.assertLess(wps[2][0], 300.0, "入口起点首段应左折而非贴右墙")

    def test_production_graph_keeps_opening_right_route_after_202410(self):
        from core.map_graph import MapGraph
        _gr = config.GLOBAL_ROUTE
        _rects = tuple(_gr.get("rail_block_rects", ()) or ())
        _rects += tuple(_gr.get("high_candelabra_block_rects", ()) or ())
        g = MapGraph.load(cfg={"rail_block_rects": _rects})
        for start in ((284.0, 503.1), (299.7, 491.1)):
            p = g.plan(start, (341.0, 350.0))
            self.assertTrue(p.get("ok"), "开局到 green1_chest_sw 必须可达")
            wps = p.get("waypoints") or []
            self.assertGreater(len(wps), 4)
            self.assertGreater(wps[2][0], 300.0,
                               "202410 开局不得被高烛台封带逼成左外绕")
            self.assertGreater(wps[4][0], 350.0,
                               "202410 开局应保留旧右侧通道前进")

    def test_prefer_left_forward_keys(self):
        c, _ = self._ctl2(stuck_prefer_left_forward_enabled=True)
        self.assertEqual(c._prefer_left_forward_keys((300.0, 545.0), 1.0),
                         (["a"], ["w"]))
        self.assertIsNone(c._prefer_left_forward_keys((300.0, 545.0), -1.0))
        self.assertIsNone(c._prefer_left_forward_keys((100.0, 100.0), 1.0))

    def test_prefer_left_forward_d006_off(self):
        c, _ = self._ctl2(stuck_prefer_left_forward_enabled=False)
        self.assertIsNone(c._prefer_left_forward_keys((300.0, 545.0), 1.0))

    def test_pre_turn_right_once_per_session(self):
        class _Nav(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.waypoints = [(300.0, 545.0), (358.0, 526.0)]
                self.walker = types.SimpleNamespace(
                    vec_w=(0.0, -1.0), vec_d=(1.0, 0.0))

        c, ctx = self._ctl2(nav=_Nav(), pre_turn_on_right_enabled=True,
                            pre_turn_right_deg=20.0, pre_turn_min_side_px=12.0)
        c._target = {"id": "room", "kind": "xy", "xy": (358.0, 526.0)}
        c._session = 1
        act = lambda c_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        obs = {"ok": True, "x": 300.0, "y": 545.0, "scale": 1.0}
        self.assertTrue(c._maybe_pre_turn(ctx, 100.0, act, {"motion": True}, obs))
        self.assertIn(("turn_deg", 20.0), ctx.motion.events)
        self.assertTrue(c._need_goal)
        before = list(ctx.motion.events)
        self.assertFalse(c._maybe_pre_turn(ctx, 100.1, act, {"motion": True}, obs))
        self.assertEqual(ctx.motion.events, before, "同一 session 只预转一次")

    def test_pre_turn_right_d006_off_or_left(self):
        class _NavLeft(FakeNavigator):
            def __init__(self):
                super().__init__()
                self.waypoints = [(300.0, 545.0), (242.0, 526.0)]
                self.walker = types.SimpleNamespace(
                    vec_w=(0.0, -1.0), vec_d=(1.0, 0.0))

        act = lambda c_, what, ready, fn=None, *a, **kw: (fn(*a, **kw) if fn else True)
        obs = {"ok": True, "x": 300.0, "y": 545.0, "scale": 1.0}
        c_off, ctx_off = self._ctl2(nav=_NavLeft(), pre_turn_on_right_enabled=False)
        c_off._session = 1
        self.assertFalse(c_off._maybe_pre_turn(ctx_off, 100.0, act, {"motion": True}, obs))
        c_left, ctx_left = self._ctl2(nav=_NavLeft(), pre_turn_on_right_enabled=True)
        c_left._session = 1
        self.assertFalse(c_left._maybe_pre_turn(ctx_left, 100.0, act, {"motion": True}, obs))
        self.assertNotIn(("turn_deg", 20.0), ctx_left.motion.events)

    def test_local_normal_route_sec_passthrough(self):
        import importlib.util
        from pathlib import Path as _Path
        p = _Path(__file__).resolve().parents[1] / "work" / "local_normal_route.py"
        spec = importlib.util.spec_from_file_location("lnr_143153", str(p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod._extract_sec(["run", "--sec", "720"]), "720")
        self.assertEqual(mod._extract_sec(["run", "--sec=360"]), "360")
        self.assertEqual(mod._extract_sec(["--child"]), "540")


class Fix220447SettingsHealEvacTests(unittest.TestCase):
    """★ 220447 四项修复之②③④：设置页识别+ESC / 血量识别+E 回血 / EVAC_NATIVE 默认关。"""

    SNAP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "logs", "live_snaps_20261201_220447")

    # ------------------------------------------------------------------ 设置页
    def test_settings_page_reader_offline_mock(self):
        """双锚 found=True；单锚 found=False；全黑帧不调 OCR。"""
        import numpy as np
        from core import hud
        white = np.full((1080, 1920, 3), 255, np.uint8)

        class _Ocr:
            def __init__(self, texts):
                self.texts = texts
                self.calls = 0

            def __call__(self, _img):
                self.calls += 1
                return ([(None, t, 0.9) for t in self.texts], None)

        o = _Ocr(["退出战斗", "退出游戏"])
        out = hud.SettingsPageReader(ocr=o).read(white)
        self.assertTrue(out["found"])
        self.assertEqual(set(out["anchors"]), {"退出战斗", "退出游戏"})
        self.assertEqual(o.calls, 1)

        o1 = _Ocr(["退出战斗"])
        self.assertFalse(hud.SettingsPageReader(ocr=o1).read(white)["found"],
                         "只有单锚不得判成设置页")

        class _Boom:
            def __call__(self, _img):
                raise AssertionError("全黑帧不应调 OCR")

        out = hud.SettingsPageReader(ocr=_Boom()).read(
            np.zeros((1080, 1920, 3), np.uint8))
        self.assertFalse(out["found"])
        self.assertEqual(out["anchors"], [])

    def test_settings_page_reader_real_samples(self):
        """220447 真机：NAV_OPEN 帧=设置页；FALLBACK_COOLDOWN 帧=非设置页。"""
        from core import capture, hud
        p1 = os.path.join(self.SNAP, "220954_019_tick_NAV_OPEN.jpg")
        p2 = os.path.join(self.SNAP, "221034_023_tick_FALLBACK_COOLDOWN.jpg")
        if not (os.path.exists(p1) and os.path.exists(p2)):
            self.skipTest("220447 真机样本缺失")
        r = hud.SettingsPageReader()
        self.assertTrue(r.read(capture.imread_true(p1))["found"])
        self.assertFalse(r.read(capture.imread_true(p2))["found"])

    # ------------------------------------------------------------------ 血量
    def test_hp_reader_offline_mock_gray_red_and_black(self):
        """灰度通道 / 红色兜底通道都能解析整数；黑帧/空帧不调 OCR。"""
        import numpy as np
        from core import hud

        class _Ocr:
            def __init__(self, text):
                self.text = text
                self.calls = 0

            def __call__(self, _img):
                self.calls += 1
                return ([(None, self.text, 0.95)], None)

        x1, y1, x2, y2 = hud.HP_ROI
        gray_img = np.zeros((1080, 1920, 3), np.uint8)
        gray_img[y1:y2, x1:x2] = 200
        o = _Ocr("100")
        out = hud.HpReader(ocr=o).read(gray_img)
        self.assertEqual((out["found"], out["value"], out["channel"]),
                         (True, 100, "gray"))
        self.assertEqual(o.calls, 1)

        red_img = np.zeros((1080, 1920, 3), np.uint8)
        red_img[y1:y2, x1:x2] = (0, 0, 255)      # BGR 红字：灰度 76 < 110 → 走红色兜底
        out = hud.HpReader(ocr=_Ocr("24")).read(red_img)
        self.assertEqual((out["found"], out["value"], out["channel"]),
                         (True, 24, "red"))

        class _Boom:
            def __call__(self, _img):
                raise AssertionError("黑帧/空帧不应调 OCR")

        for img in (np.zeros((1080, 1920, 3), np.uint8), None,
                    np.zeros((0, 0, 3), np.uint8)):
            out = hud.HpReader(ocr=_Boom()).read(img)
            self.assertEqual(
                out, {"found": False, "value": None, "text": "",
                      "channel": None, "score": 0.0})

        # 非法数字（>200 / 非纯数字）不得当血量
        self.assertIsNone(hud.HpReader()._pick_hp([(None, "999", 0.99)]))
        self.assertIsNone(hud.HpReader()._pick_hp([(None, "2A", 0.99)]))

    def test_hp_reader_real_samples(self):
        """220447 真机：LobbyWait=100；EVAC_NATIVE=24（红字）；开地图帧 found=False。"""
        from core import capture, hud
        cases = [
            ("220600_fsm_005_LobbyWait.jpg", True, 100),
            ("221210_035_tick_EVAC_NATIVE.jpg", True, 24),
            ("220710_004_tick_NAV_WALK.jpg", False, None),
        ]
        paths = [os.path.join(self.SNAP, n) for n, _, _ in cases]
        if not all(os.path.exists(p) for p in paths):
            self.skipTest("220447 真机样本缺失")
        r = hud.HpReader()
        for (name, found, value), p in zip(cases, paths):
            out = r.read(capture.imread_true(p))
            self.assertEqual((out["found"], out["value"]), (found, value),
                             "%s 血量读数不符" % name)

    # ------------------------------------------------------------------ Explore 行为桩
    def _explore_ctx(self, hp=None, settings=None):
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        p = types.SimpleNamespace(
            door={}, nav_button={"found": False}, submit={"found": False},
            settle={"found": False}, backpack_value=None, guides=[],
            prep={"prep": False},
            settings_page=settings or {"found": False, "anchors": [], "texts": []},
            hp=hp or {"found": False, "value": None, "text": "",
                      "channel": None, "score": 0.0},
        )
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            logs=logs, taps=taps, _p=p, stall=None,
            entry_node_done=True, entry_node_requested=False,
            entry_node_kick_needed=False, evacuating=False,
            backpack_peak=None, _last_heal_at=None,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.perceive = lambda refresh=False: ctx._p
        ctx.badge = lambda: {"found": False, "score": -1.0, "center": None, "scale": None}
        ctx.record_intent = lambda *a, **k: None
        return ctx

    def _explore_guard(self, now):
        import config as _config
        from tasks import states as _states
        return [
            mock.patch("tasks.states.time.time", side_effect=lambda: now[0]),
            mock.patch("tasks.states._sniff_tick", return_value=False),
            mock.patch("tasks.states._nv_enabled", return_value=False),
            mock.patch.object(_states.Explore, "_stall_exempt_by_global_route",
                              return_value=False),
            mock.patch.dict(_config.EXPLORE, {"initial_walk_sec": 0.0}),
        ]

    def test_explore_settings_page_esc_throttle_and_d006(self):
        import config as _config
        from contextlib import ExitStack
        from tasks import states as ts

        good = {"found": True, "anchors": ["退出战斗", "退出游戏"], "texts": []}
        now = [1000.0]
        ctx = self._explore_ctx(settings=good)
        exp = ts.Explore()
        exp._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            for cm in self._explore_guard(now):
                stack.enter_context(cm)
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["esc"])
            self.assertTrue(any("检测到游戏设置页" in s for s in ctx.logs))
            now[0] = 1000.5
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["esc"], "poll_sec=2.0 内不得连续重发 ESC")
            now[0] = 1002.0
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["esc", "esc"], "节流过后应允许再次补按")

        # D006：esc_on_detect=False ⇒ 识别到也不发 ESC
        now2 = [1000.0]
        ctx2 = self._explore_ctx(settings=good)
        exp2 = ts.Explore()
        exp2._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            stack.enter_context(mock.patch.dict(_config.SETTINGS,
                                                {"esc_on_detect": False}))
            for cm in self._explore_guard(now2):
                stack.enter_context(cm)
            self.assertIsNone(exp2.update(ctx2))
        self.assertNotIn("esc", ctx2.taps)
        self.assertIs(ts.READY.get("settings_esc"), True)

    def test_explore_heal_behavior_and_d006(self):
        import config as _config
        from contextlib import ExitStack
        from tasks import states as ts

        low = {"found": True, "value": 30, "text": "30", "channel": "gray", "score": 0.9}
        high = {"found": True, "value": 80, "text": "80", "channel": "gray", "score": 0.9}
        now = [1000.0]
        ctx = self._explore_ctx(hp=low)
        exp = ts.Explore()
        exp._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            for cm in self._explore_guard(now):
                stack.enter_context(cm)
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["e"], "血量 30 <= 40 应点按一次 E")
            self.assertEqual(ctx._last_heal_at, 1000.0)
            self.assertTrue(any("血量 30" in s for s in ctx.logs))

            # 冷却内（15s）再遇低血量：不重复按（同时受 poll_sec=1.5 节流）
            now[0] = 1001.0
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["e"], "15s 冷却内不得重复按 E")

            # 超过冷却再遇低血量：可再按一次
            now[0] = 1016.0
            self.assertIsNone(exp.update(ctx))
            self.assertEqual(ctx.taps, ["e", "e"], "冷却过后应允许再次按 E")

        # 血量 > 40：不按
        ctx2 = self._explore_ctx(hp=high)
        exp2 = ts.Explore()
        exp2._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            for cm in self._explore_guard([1000.0]):
                stack.enter_context(cm)
            exp2.update(ctx2)
        self.assertNotIn("e", ctx2.taps)

        # 全览地图开着：跳过血量检测，不按
        ctx3 = self._explore_ctx(hp=low)
        exp3 = ts.Explore()
        exp3._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(ts.Explore,
                                                 "_global_route_map_open",
                                                 return_value=True))
            for cm in self._explore_guard([1000.0]):
                stack.enter_context(cm)
            exp3.update(ctx3)
        self.assertNotIn("e", ctx3.taps)

        # D006：HEAL.enabled=False ⇒ 不识别、不按
        ctx4 = self._explore_ctx(hp=low)
        exp4 = ts.Explore()
        exp4._evac_step = lambda _c, _p: "HOLD"
        with ExitStack() as stack:
            stack.enter_context(mock.patch.dict(_config.HEAL, {"enabled": False}))
            for cm in self._explore_guard([1000.0]):
                stack.enter_context(cm)
            exp4.update(ctx4)
        self.assertNotIn("e", ctx4.taps)
        self.assertIs(ts.READY.get("heal"), True)

    def test_explore_mock_percept_never_triggers_settings_or_heal(self):
        """★ 回归（2026-12-02）：裸 `Mock` 感知不得触发 ESC/E，也不得抛 TypeError。

        全量 selftest 唯一红项来自 `tools/test_entry_fsm.py`：它把 `ctx.perceive`
        留成裸 `Mock`，`p.settings_page` / `p.hp` 于是都是 `Mock` 子属性。
        旧代码 `or {}` + 真值判断会走进 `"+".join(Mock())` / `int(Mock())`
        分支抛 `TypeError`。本测试复刻两条路径：
          ① `perceive.return_value` 本身就是裸 Mock（设置页块先命中）；
          ② 同一裸 Mock 上只把 `prep` 换成真 dict（越过 `_prep_hold` 走到血量块）。
        """
        import config as _config
        from contextlib import ExitStack
        from tasks import states as ts

        self.assertIs(ts.READY.get("settings_esc"), True)
        self.assertIs(ts.READY.get("heal"), True)

        def _run(p_mock):
            ctx = self._explore_ctx()
            ctx.loadout_armed = True          # 屏蔽开局切武器，只盯 ESC/E
            ctx.perceive = mock.Mock(return_value=p_mock)
            exp = ts.Explore()
            exp._evac_step = lambda _c, _p: "HOLD"
            with ExitStack() as stack:
                stack.enter_context(mock.patch.dict(
                    _config.SETTINGS, {"esc_on_detect": True, "poll_sec": 2.0}))
                stack.enter_context(mock.patch.dict(
                    _config.HEAL, {"enabled": True, "poll_sec": 1.5}))
                stack.enter_context(mock.patch.object(
                    ts.Explore, "_global_route_map_open", return_value=False))
                for cm in self._explore_guard([1000.0]):
                    stack.enter_context(cm)
                self.assertIsNone(exp.update(ctx))   # 旧代码：此处 TypeError
            return ctx, exp

        # ① 裸 Mock：与 test_entry_fsm 的 ctx.perceive = Mock() 完全同形
        ctx, _ = _run(mock.Mock())
        self.assertEqual(ctx.taps, [], "裸 Mock 感知不得误按 ESC/E")

        # ② 裸 Mock + 真实 prep 结论 → 血量守卫也必须拒绝 Mock
        p = mock.Mock()
        p.prep = {"prep": False}
        ctx2, exp2 = _run(p)
        self.assertEqual(ctx2.taps, [], "Mock 血量/设置页不得误按 ESC/E")
        self.assertIsNone(exp2._last_heal_at)

    # ------------------------------------------------------------------ EVAC_NATIVE
    def test_evac_native_default_off(self):
        """220447：原生撤离导航默认关闭；显式 cfg=True 才恢复。"""
        self.assertIs(config.GLOBAL_ROUTE.get("evac_native_nav_enabled"), False)
        c = GlobalRouteController(cfg={})
        self.assertIs(c.evac_native_nav_enabled, False)
        c_on = GlobalRouteController(cfg={"evac_native_nav_enabled": True})
        self.assertIs(c_on.evac_native_nav_enabled, True)


class Fix180138BrownRoomDetourTests(unittest.TestCase):
    """180138 左下棕房：宽封带堵死东走廊 + 西半家具拦路 → 分段封带绕行（D006 可回退）。"""

    def test_config_rects_and_walkable_mask(self):
        from core.map_graph import MapGraph
        rects = config.GLOBAL_ROUTE.get("deadend_block_rects", ())
        self.assertIn((210, 445, 244, 484), rects)
        self.assertIn((153, 446, 187, 456), rects)
        g = MapGraph.load()
        self.assertFalse(bool(g.walkable[469, 237]), "东死路口袋 y=481..482 漏口已封")
        self.assertFalse(bool(g.walkable[450, 174]), "西半物理家具带不可走")
        self.assertTrue(bool(g.walkable[450, 198]), "房内东走廊 x=188..209 归还")
        self.assertGreaterEqual(float(g.clearance[450, 198]), 8.0)

    def test_southbound_evac_detours_east_aisle(self):
        from core.map_graph import MapGraph
        g = MapGraph.load(cfg={"rail_block_rects":
                               config.GLOBAL_ROUTE.get("rail_block_rects", ())})
        for start in ((193.3, 360.3), (175.6, 451.1)):
            p = g.plan(start, (296.0, 562.0))
            self.assertIs(p.get("ok"), True, "起点 %r 应可规划" % (start,))
            self.assertEqual(p.get("wall_clips"), 0, "起点 %r 不得穿墙" % (start,))
            wps = p.get("waypoints") or []
            for w in wps:
                self.assertFalse(210 <= w[0] <= 244 and 445 <= w[1] <= 484,
                                 "不得落东死路口袋封带：%r" % (w,))
                self.assertFalse(153 <= w[0] <= 187 and 446 <= w[1] <= 456,
                                 "不得落西半家具封带：%r" % (w,))
            self.assertTrue(any(188 <= w[0] <= 209 and 436 <= w[1] <= 468
                                for w in wps), "须经房内东走廊南下")
            self.assertTrue(any(w[0] <= 182 and 476 <= w[1] <= 525
                                for w in wps), "须经西南门洞 x≈170/y=482 出")

    def test_northbound_brown_room_detours_east_aisle(self):
        from core.map_graph import MapGraph
        g = MapGraph.load(cfg={"rail_block_rects":
                               config.GLOBAL_ROUTE.get("rail_block_rects", ())})
        p = g.plan((168.0, 507.0), (347.5, 76.9))
        self.assertIs(p.get("ok"), True)
        self.assertEqual(p.get("wall_clips"), 0)
        wps = p.get("waypoints") or []
        for w in wps:
            self.assertFalse(210 <= w[0] <= 244 and 445 <= w[1] <= 484,
                             "不得落东死路口袋封带：%r" % (w,))
            self.assertFalse(153 <= w[0] <= 187 and 446 <= w[1] <= 456,
                             "不得落西半家具封带：%r" % (w,))
        self.assertTrue(any(188 <= w[0] <= 209 and 436 <= w[1] <= 468
                            for w in wps), "北归须经房内东走廊")

    def test_d006_empty_deadend_rects_restores_raw_mask(self):
        from core.map_graph import MapGraph
        g0 = MapGraph.load(cfg={"deadend_block_rects": ()})
        self.assertIs(bool(g0.walkable[450, 174]), True, "D006 置空恢复原始掩码")
        self.assertIs(bool(g0.walkable[469, 237]), True, "D006 置空恢复原始掩码")


class Fix184617TwoChestAndStatueTests(unittest.TestCase):
    """2026-12-02 184617：两只紫箱保障（背包增量确认开箱 / 去重配额 / 阈值撤离延后）
    + 雕像背包增量兜底解锁 + 真机 185200 帧绿4北箱识别。"""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _ctl(self, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            map_chest_intercept=True, purple_chest_max=2,
            map_chest_dot_guard_enabled=False, map_chest_dot_exclude_px=0.0,
            map_chest_min_dist_px=0.0, map_chest_anchor_snap_enabled=False,
            map_chest_anchor_snap_px=0.0, map_chest_arrive_px=8.0,
            chest_scan_interval_sec=0.0, stuck_replan_sec=0.0,
            stuck_replan_px=5.0, stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_obstacle_radius_px=14.0, door_scan_enabled=False,
            pc_exit_return_enabled=True, live_snap_enabled=False,
            statue_f_diag_enabled=False, statue_sweep_enabled=False,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "statue": {"id": "statue", "kind": "statue",
                           "xy": (349.5, 80.2)},
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def test_config_keys_present(self):
        for key in ("chest_bag_looted_confirm_enabled",
                    "chest_bag_looted_min_delta",
                    "chest_distinct_quota_enabled",
                    "evac_require_two_chests_enabled",
                    "evac_defer_min_remaining_budget_sec",
                    "statue_badge_roi",
                    "statue_bag_delta_confirm_enabled",
                    "statue_bag_delta_min"):
            self.assertIn(key, config.GLOBAL_ROUTE, "184617 缺配置键 %s" % key)
        self.assertTrue(config.GLOBAL_ROUTE["chest_bag_looted_confirm_enabled"])
        self.assertEqual(config.GLOBAL_ROUTE["chest_bag_looted_min_delta"], 1000)
        self.assertTrue(config.GLOBAL_ROUTE["chest_distinct_quota_enabled"])
        self.assertTrue(config.GLOBAL_ROUTE["evac_require_two_chests_enabled"])
        self.assertEqual(
            config.GLOBAL_ROUTE["evac_defer_min_remaining_budget_sec"], 90.0)
        self.assertEqual(tuple(config.GLOBAL_ROUTE["statue_badge_roi"]),
                         (0.08, 0.18, 0.80, 0.76))
        self.assertTrue(config.GLOBAL_ROUTE["statue_bag_delta_confirm_enabled"])
        self.assertEqual(config.GLOBAL_ROUTE["statue_bag_delta_min"], 5000)

    def test_chest_bag_delta_confirms_looted_and_blocks_requeue(self):
        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0), "view": "fullview"}
        c._map_reader = FakeMapReader(
            chests=[{"center": (1059, 423), "score": 0.9}])  # canvas (399,283)
        ctx.backpack_peak = 0
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 1, "扫到第 1 只紫箱应占第 1 格")
        self.assertEqual((c._target or {}).get("xy"), (399.0, 283.0))
        # Q 交接：记下紫箱坐标 + 背包基线 0。
        ctx._badge = {"found": True, "center": (960.0, 500.0)}
        self.assertIsNotNone(c._try_handoff_q_badge(ctx),
                             "有徽章应交接 Loot")
        self.assertEqual(c._chest_handoff_xy, (399.0, 283.0),
                         "交接须记下紫箱坐标")
        self.assertEqual(c._chest_handoff_bag, 0, "交接须记下背包基线")
        # 背包 0→7000（+7000 ≥1000）→ 确认已开箱。
        ctx.backpack_peak = 7000
        self.assertTrue(c._sync_chest_handoff_looted(ctx),
                        "背包 +7000 ≥1000 应确认紫箱已开")
        self.assertIn((399.0, 283.0), c._visited_chests)
        self.assertEqual(c._purple_looted, 1)
        self.assertEqual(c._purple_added, 1)
        self.assertIsNone(c._chest_handoff_xy)
        self.assertIsNone(c._chest_handoff_bag)
        self.assertTrue(any("背包价值 +7000（0→7000）→ 确认已开箱（1/2）" in m
                            for m in ctx.logs), ctx.logs)

        # 再扫到同箱 (399,283) → visited 去重跳过，不再占名额。
        c._target = None
        c.phase = NAV_WALK
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 1, "已确认开箱的同箱不得再占第 2 格")

        # 扫到第 2 只箱 (386.4,39.2) → 正常切换并占第 2 格。
        c._map_reader = FakeMapReader(
            chests=[{"center": (1046.4, 179.2), "score": 0.85}])
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 2, "第 2 只不同紫箱应占第 2 格")
        xy2 = (c._target or {}).get("xy") or (0.0, 0.0)
        self.assertLessEqual(
            math.hypot(xy2[0] - 386.4, xy2[1] - 39.2), 1.0,
            "应切到第 2 只紫箱 (386.4,39.2)：%r" % (xy2,))

    def test_distinct_quota_prevents_same_chest_burning_slot2_and_d006(self):
        old_xy = (399.0, 283.0)
        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green1_chest_sw", "kind": "xy",
                     "xy": (341.0, 350.0)}
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0), "view": "fullview"}
        c._map_reader = FakeMapReader(
            chests=[{"center": (1059, 423), "score": 0.9}])  # canvas (399,283)
        c._seen_chest_coords = [old_xy]
        c._purple_added = 1
        # 没有背包增量：同箱重检出先补插队一次，不耗名额（1→1）。
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_added, 1,
                         "同箱重检出补插队不得再耗名额（1→1）")
        self.assertEqual(c._chest_requeue_counts.get(0), 1,
                         "同箱应先补插队一次")
        self.assertEqual((c._target or {}).get("xy"), old_xy)
        # 补插队用尽后仍出现 → 记 visited 压掉，不再无限复扫。
        c._target = {"id": "green1_chest_sw", "kind": "xy",
                     "xy": (341.0, 350.0)}
        c.phase = NAV_WALK
        c._intercept_chests(ctx, switch=True)
        self.assertIn(old_xy, c._visited_chests,
                      "第 2 次重检出必须记 visited 抑制")
        self.assertEqual(c._purple_added, 1)
        # D006：关闭去重配额 → 旧行为，同箱重检出照样消耗第 2 格。
        c2, ctx2 = self._ctl(chest_distinct_quota_enabled=False)
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "green1_chest_sw", "kind": "xy",
                      "xy": (341.0, 350.0)}
        c2._last_obs = dict(c._last_obs)
        c2._map_reader = FakeMapReader(
            chests=[{"center": (1059, 423), "score": 0.9}])
        c2._purple_added = 1
        c2._intercept_chests(ctx2, switch=True)
        self.assertEqual(c2._purple_added, 2,
                         "D006 旧行为：同箱重检出照样消耗名额")

    def test_statue_bag_delta_fallback_unlocks_green4_north_and_d006_and_mock_guard(self):
        from core import statue as statue_mod

        def _scene(cfg_kw=None, peak=7800, max_retries=None):
            extra = dict(cfg_kw or {})
            if max_retries is not None:
                extra["max_target_retries"] = max_retries
            c, ctx = self._ctl(purple_patrol_route_enabled=True, **extra)
            c._map_open = True
            c.phase = NAV_CLOSE
            c._target = {"id": "statue", "kind": "node",
                         "xy": (347.5, 76.9)}
            c._target_spec = "statue"
            c._muse_pending = True
            c._intercept_done = True
            c._queue = [{"id": "green4_north", "kind": "xy",
                         "xy": (350.0, 48.0)}]
            ctx.backpack_peak = peak
            return c, ctx

        orig = statue_mod.interact_statue

        def _false_jump(ctx_, *a, **k):
            ctx_.backpack_peak = 17800
            return False

        statue_mod.interact_statue = _false_jump
        try:
            c, ctx = _scene()
            c.tick(ctx, 100.0, self._act, ready={"motion": True})
            self.assertTrue(c._muse_done,
                            "背包 7800→17800（+10000≥5000）应确认缪斯盒已解锁")
            self.assertEqual((c._target or {}).get("id"), "green4_north",
                             "缪斯确认后 _next_target 应选中绿4北侧房")
            self.assertTrue(any("背包价值 +10000（7800→17800）" in m
                                for m in ctx.logs), ctx.logs)

            # D006：只认外圈 → 仍判失败，不消耗背包增量。
            c2, ctx2 = _scene({"statue_bag_delta_confirm_enabled": False},
                              max_retries=1)
            c2.tick(ctx2, 100.0, self._act, ready={"motion": True})
            self.assertFalse(c2._muse_done,
                             "D006 关闭只认外圈 → 不得确认解锁")
            self.assertEqual(c2._failed.get("green4_north"), "muse_not_done",
                             "缪斯未解锁必须跳过 green4_north")
            self.assertNotEqual((c2._target or {}).get("id"), "green4_north")

            # Mock / bool 守卫：_safe_num 必须拒绝假值，裸 Mock 感知绝不确认。
            c3, ctx3 = _scene()
            ctx3.backpack_peak = mock.Mock()
            ctx3.perceive = lambda: mock.Mock(
                backpack_value=mock.Mock())
            statue_mod.interact_statue = lambda *a, **k: False
            c3.tick(ctx3, 100.0, self._act, ready={"motion": True})
            self.assertFalse(c3._muse_done, "Mock 背包值必须被 _safe_num 拒绝")
            self.assertIsNone(c3._safe_num(mock.Mock()))
            self.assertIsNone(c3._safe_num(True))
            self.assertEqual(c3._safe_num(3.7), 3)
        finally:
            statue_mod.interact_statue = orig

    def test_threshold_evac_deferred_until_two_chests_opened_or_budget_low_or_d006(self):
        from core import global_route as gr
        from tasks import states as states_mod

        def _scene(**cfg):
            kwargs = dict(purple_patrol_route_enabled=True,
                          evac_on_timeout=True, time_budget_sec=200.0,
                          purple_chest_max=2)
            kwargs.update(cfg)
            c, ctx = self._ctl(**kwargs)
            c._started_at = 100.0
            c._target = {"id": "map_chest_1", "kind": "xy",
                         "xy": (399.0, 283.0)}
            c._target_spec = "map_chest_1"
            c._queue = [{"id": "green4_north", "kind": "xy",
                         "xy": (350.0, 48.0)}]
            c._purple_added = 1
            c._purple_looted = 1
            ctx.backpack_peak = 17800
            return c, ctx

        orig_enabled = config.GLOBAL_ROUTE.get("enabled", False)
        orig_controller = gr.controller
        try:
            config.GLOBAL_ROUTE["enabled"] = True

            # bag=17800 / 1/2 紫箱 / green4_north 在队列 → 延后撤离。
            c, ctx = _scene()
            gr.controller = lambda cfg=None, log=None: c
            me = types.SimpleNamespace(_peak=17800)
            self.assertIsNone(states_mod.Explore._try_extract(me, ctx))
            self.assertFalse(c.evac_mode, "1/2 紫箱且预算充足 → 延后撤离")
            self.assertTrue(c.should_defer_threshold_evac(now=100.0))
            self.assertTrue(c._evac_defer_logged)

            # 第 2 只紫箱交接（基线 17800）+ 背包 17800→24800：
            # Explore._try_extract → sync_backpack_peak 立即确认开箱（2/2）→ 切撤离。
            c._chest_handoff_xy = (386.4, 39.2)
            c._chest_handoff_bag = 17800
            me2 = types.SimpleNamespace(_peak=24800)
            self.assertIsNone(states_mod.Explore._try_extract(me2, ctx))
            self.assertEqual(c._purple_looted, 2)
            self.assertTrue(c.evac_mode, "第 2 箱增量确认达 2/2 后必须立即切撤离")
            self.assertEqual(c._evac_reason, "threshold")

            # 剩余时间预算 ≤90s → 不再延后（先撤离保命）。
            c2, ctx2 = _scene(time_budget_sec=90.0)
            gr.controller = lambda cfg=None, log=None: c2
            self.assertFalse(c2.should_defer_threshold_evac(now=100.0),
                             "剩余预算 90s ≤90 必须撤离")
            me3 = types.SimpleNamespace(_peak=17800)
            self.assertIsNone(states_mod.Explore._try_extract(me3, ctx2))
            self.assertTrue(c2.evac_mode, "预算过低 → 立即 request_evac")

            # D006：关闭双箱保障 → 阈值到即撤（旧行为）。
            c3, ctx3 = _scene(evac_require_two_chests_enabled=False)
            gr.controller = lambda cfg=None, log=None: c3
            self.assertFalse(c3.should_defer_threshold_evac(now=100.0))
            me4 = types.SimpleNamespace(_peak=17800)
            self.assertIsNone(states_mod.Explore._try_extract(me4, ctx3))
            self.assertTrue(c3.evac_mode, "D006 关闭 → 立即 request_evac")
        finally:
            config.GLOBAL_ROUTE["enabled"] = orig_enabled
            gr.controller = orig_controller

    def test_real_185200_frame_detects_green4_north_chest_after_chest1_looted(self):
        import cv2
        from core.hud import MapReader
        from core.map_align import MapAlign

        p = os.path.join(self.ROOT, "logs", "live_snaps_20261202_184617",
                         "185200_032_tick_NAV_WALK.jpg")
        if not os.path.isfile(p):
            self.skipTest("185200_032_tick_NAV_WALK.jpg 不存在")
        im = cv2.imread(p)
        self.assertIsNotNone(im, "实拍帧读取失败")
        ctx = FakeCtx(frame=im)
        c = GlobalRouteController(
            cfg=dict(open_wait_sec=0.0, view_retry_gap_sec=0.0,
                     fullview_wait_sec=0.0, step_sec=0.0, settle_sec=0.0,
                     evac_via_astar=True, evac_on_timeout=False,
                     map_chest_intercept=True, purple_chest_max=2,
                     purple_patrol_route_enabled=True,
                     map_chest_dot_guard_enabled=False,
                     map_chest_min_dist_px=0.0,
                     map_chest_anchor_snap_enabled=False,
                     chest_scan_interval_sec=0.0, live_snap_enabled=False,
                     **LEGACY_210342),
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=MapAlign(), map_reader=MapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        # 第 1 箱 (399,283) 已确认开箱：_purple_added=1 / _purple_looted=1。
        c._visited_chests = [(399.0, 283.0)]
        c._purple_added = 1
        c._purple_looted = 1
        c._muse_done = True
        obs = c._locate(ctx)
        self.assertIs(obs.get("ok"), True,
                      "185200 帧 MapAlign 应定位成功：%r" % (obs,))
        c._last_obs = obs
        c._intercept_chests(ctx, switch=True)
        self.assertEqual(c._purple_looted, 1)
        # 已开箱的同箱 (398.4,282.2) 被 _visited_chests 去重忽略，不得再入 seen。
        self.assertFalse(
            any(math.hypot(sx - 398.4, sy - 282.2) <= 5.0
                for sx, sy in c._seen_chest_coords),
            "同箱 (398.4,282.2) 应被 _visited_chests 去重忽略：%r"
            % (c._seen_chest_coords,))
        tgt = (c._target or {}).get("xy") or (0.0, 0.0)
        self.assertLess(abs(tgt[0] - 386.4), 15,
                        "应切向绿4北房真箱 x≈386.4：%r" % (tgt,))
        self.assertLess(abs(tgt[1] - 39.2), 15,
                        "应切向绿4北房真箱 y≈39.2：%r" % (tgt,))
        self.assertEqual(c._purple_added, 2,
                         "已开 1 箱后应补上绿4北箱，不允许同箱烧掉第 2 格")


class Fix201209ObstacleUpgradeFSMTests(unittest.TestCase):
    """2026-12-02 201209 三层避障 Batch 3B 回归（FSM 桩/轻量帧）。

    覆盖：卡死分级升级 / 窄道清圆即时升级 / 跨目标同点防连环空转 /
    3D 光流步进重试与有界收口 / 门闸 fail-closed 与 gate 拒按 / D006 回退 /
    request_evac 复位 / 紫箱锚点吸附日志降噪。
    """

    STUCK_3D = "STUCK_3D_ESCAPE"

    def _ctl(self, *, nav=None, close_ok=True, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            live_snap_enabled=False, door_scan_enabled=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_side_step_sec=0.0, stuck_obstacle_radius_px=0.0,
            stuck_3d_escape_enabled=True, stuck_3d_trigger_replan=2,
            stuck_3d_narrow_escalate=True, stuck_3d_same_spot_px=24.0,
            stuck_3d_max_probes=3, stuck_3d_step_sec=0.0,
            stuck_3d_backoff_sec=0.0, stuck_3d_timeout_sec=10.0,
            stuck_3d_door_check_enabled=True, door_cooldown_sec=0.0,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), bool(close_ok))[1],
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _obs(x, y, view="fullview"):
        return {"ok": True, "x": float(x), "y": float(y), "scale": 1.0,
                "player_screen": (960.0, 540.0), "view": view}

    @staticmethod
    def _act(records):
        """记录动作；`_hold_keys` 只记录不执行（零睡眠）。"""
        def act(ctx, label, ready, fn=None, *a, **kw):
            records.append({"label": label, "ready": ready, "fn": fn, "args": a})
            if fn is not None and fn is not _hold_keys:
                fn(*a, **kw)
            return True
        return act

    def test_replan_level_escalation_second_stuck_enters_3d_and_moved_exits(self):
        from core import global_route as gr

        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        rec = []
        act = self._act(rec)

        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        self.assertEqual(c.phase, NAV_WALK,
                         "第 1 次卡死必须保留旧版开图后退+侧移")
        self.assertTrue(c._map_open, "第 1 次卡死不关图，保持开图态")
        self.assertEqual(c._close_calls, [], "第 1 次卡死不得关图")
        labels = [r["label"] for r in rec]
        self.assertTrue(any("卡死后退" in s for s in labels), labels)
        self.assertTrue(any("卡死侧移" in s for s in labels), labels)
        self.assertIsNone(c._stuck_3d_state)

        rec.clear()
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": True,
                                                "best_vec": (1.0, 0.0)}), \
                mock.patch.object(gr, "yaw_delta_deg", lambda *a, **k: 90.0), \
                mock.patch.object(gr, "analyze_free_space",
                                  lambda *a, **k: {"valid": True,
                                                   "center_blocked": True,
                                                   "best_turn_deg": 40.0}), \
                mock.patch.object(gr, "measure_step_motion",
                                  lambda *a, **k: {"valid": True,
                                                   "moved": True}):
            self.assertTrue(c._maybe_replan_stuck(
                ctx, 109.0, obs, act, {"motion": True}))
            self.assertEqual(c._stuck_replans, 2)
            self.assertEqual(c.phase, self.STUCK_3D,
                             "第 2 次卡死必须自动升级 STUCK_3D_ESCAPE")
            self.assertFalse(c._map_open)
            self.assertEqual(len(c._close_calls), 1, "第 2 次卡死才关图")
            st = c._stuck_3d_state
            self.assertIsInstance(st, dict)
            self.assertGreaterEqual(float(st.get("map_turn_deg") or 0.0), 12.0,
                                    "应按地图净空方向给出初始转角")

            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 110.0, act, {"motion": True}, None))
            self.assertEqual(st.get("stage"), "step")
            labels = [r["label"] for r in rec]
            self.assertTrue(any("3D 逃生地图净空转向 90" in s
                                for s in labels), labels)
            self.assertTrue(any("3D 逃生转向最佳扇区 40" in s
                                for s in labels), labels)

            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 111.0, act, {"motion": True}, None))

        self.assertEqual(c.phase, NAV_OPEN)
        self.assertIsNone(c._stuck_3d_state)
        self.assertTrue(c._need_recalib,
                        "光流平移收尾后必须 mark_camera_turned 标记重标定")
        fwd = [r for r in rec if r["fn"] is _hold_keys
               and tuple(r["args"][1]) == ("w",)]
        self.assertTrue(fwd, "3D 步进必须按 [\"w\"] 前移：%r" % (rec,))


    def test_narrow_guard_clear_escalates_first_stuck_and_deep_retreats_two_steps(self):
        from core import global_route as gr

        nav = FakeNavigator()
        nav.last_narrow_guard_cleared = True
        c, ctx = self._ctl(nav=nav)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(340.0, 300.0)
        rec = []
        act = self._act(rec)

        self.assertTrue(c._set_goal(obs))
        self.assertTrue(c._narrow_guard_escalate,
                        "窄道保护清圆后 _set_goal 必须置位升级标记")

        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}), \
                mock.patch.object(gr, "analyze_free_space",
                                  lambda *a, **k: {"valid": True,
                                                   "center_blocked": False}), \
                mock.patch.object(gr, "measure_step_motion",
                                  lambda *a, **k: {"valid": True,
                                                   "moved": True}):
            self.assertTrue(c._maybe_replan_stuck(
                ctx, 104.5, obs, act, {"motion": True}))
            st = c._stuck_3d_state
            self.assertIsInstance(st, dict)
            self.assertTrue(st.get("deep_retreat"),
                            "窄道清圆第 1 次卡死必须深退升级")
            self.assertEqual(c._stuck_replans, 1)
            self.assertFalse(c._narrow_guard_escalate, "进入 3D 后标记应失效")
            self.assertEqual(len(c._close_calls), 1)

            for t in (110.0, 111.0, 112.0, 113.0):
                self.assertTrue(c._tick_stuck_3d_escape(
                    ctx, t, act, {"motion": True}, None))

        self.assertEqual(c.phase, NAV_OPEN)
        self.assertIsNone(c._stuck_3d_state)
        walks = [r for r in rec if r["fn"] is _hold_keys
                 and tuple(r["args"][1]) == ("w",)]
        self.assertGreaterEqual(len(walks), 2,
                                "深退需真走 2 步才允许回 NAV_OPEN：%r" % (rec,))


    def test_same_spot_skip_escalates_first_stuck_and_far_move_clears_at_zero_replans(self):
        from core import global_route as gr

        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "wood_1", "kind": "xy", "xy": (461.0, 285.0)}
        c._queue = [{"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}]
        c._last_obs = self._obs(441.0, 285.0)
        self.assertTrue(c._skip_target(
            100.0, "stuck", ctx=ctx, act=lambda *a, **kw: True,
            ready={"motion": True}))
        self.assertEqual(c._last_stuck_skip_xy, (441.0, 285.0))
        self.assertEqual(c._same_spot_skip_count, 1)
        self.assertEqual((c._target or {}).get("id"), "green4_north")
        self.assertEqual(c._stuck_replans, 0, "换目标后卡死计数应清零")

        act = lambda *a, **kw: True
        obs_near = self._obs(440.0, 283.0)
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs_near, act, {"motion": True}))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(
                ctx, 104.5, obs_near, act, {"motion": True}))
            st = c._stuck_3d_state
            self.assertIsInstance(st, dict)
            self.assertTrue(st.get("deep_retreat"),
                            "同点 <=24px 第一拍即深退升级")
            self.assertEqual(st.get("reason"), "same_spot")
            self.assertEqual(c._stuck_replans, 1)

        c2, ctx2 = self._ctl()
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        c2._last_stuck_skip_xy = (441.0, 285.0)
        c2._same_spot_skip_count = 1
        c2._stuck_replans = 0
        self.assertFalse(c2._maybe_replan_stuck(
            ctx2, 100.0, self._obs(550.0, 220.0),
            lambda *a, **kw: True, {"motion": True}))
        self.assertIsNone(c2._last_stuck_skip_xy,
                          "走远 > max(25, 2*same_spot_px) 即使 _stuck_replans==0"
                          " 也必须清空旧跳过点")
        self.assertEqual(c2._same_spot_skip_count, 0)


    def test_3d_flow_step_retry_backoff_and_bounded_max_probes_timeout(self):
        from core import global_route as gr

        c, ctx = self._ctl(stuck_3d_backoff_sec=0.2)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        rec = []
        act = self._act(rec)
        motions = [{"valid": True, "moved": False},
                   {"valid": True, "moved": True}]

        def _measure(*a, **k):
            return motions.pop(0) if motions else {"valid": True, "moved": True}

        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}), \
                mock.patch.object(gr, "analyze_free_space",
                                  lambda *a, **k: {"valid": True,
                                                   "center_blocked": True,
                                                   "best_turn_deg": 40.0}), \
                mock.patch.object(gr, "measure_step_motion", _measure):
            self.assertTrue(c._begin_stuck_3d_escape(
                ctx, 100.0, obs, act, {"motion": True},
                0.0, -1.0, "replan_level", deep_retreat=False))
            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 100.0, act, {"motion": True}, None))
            labels = [r["label"] for r in rec]
            self.assertTrue(any("后退脱离贴脸" in s for s in labels), labels)
            self.assertTrue(any("转向最佳扇区 40" in s for s in labels), labels)
            back = [r for r in rec if r["fn"] is _hold_keys
                    and tuple(r["args"][1]) == ("s",)]
            self.assertTrue(back, "贴脸阻挡首探必须先按 [\"s\"] 后退")
            self.assertEqual(c._stuck_3d_state.get("backoff_done"), True)

            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 101.0, act, {"motion": True}, None))
            self.assertEqual(c._stuck_3d_state.get("stage"), "orient")
            self.assertEqual(
                float(c._stuck_3d_state.get("extra_yaw_deg") or 0.0), 75.0,
                "静止同帧应自动切 75° 备选转角重探")

            rec.clear()
            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 102.0, act, {"motion": True}, None))
            self.assertTrue(any("补转 75" in r["label"] for r in rec),
                            [r["label"] for r in rec])
            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 103.0, act, {"motion": True}, None))

        self.assertEqual(c.phase, NAV_OPEN, "次探光流平移后应立即回 NAV_OPEN")
        self.assertIsNone(c._stuck_3d_state)

        # 满 stuck_3d_max_probes：连续静止 3 次 → max_probes 有界收口。
        c2, ctx2 = self._ctl()
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        rec2 = []
        act2 = self._act(rec2)
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}), \
                mock.patch.object(gr, "analyze_free_space",
                                  lambda *a, **k: {"valid": True,
                                                   "center_blocked": False}), \
                mock.patch.object(gr, "measure_step_motion",
                                  lambda *a, **k: {"valid": True,
                                                   "moved": False}):
            self.assertTrue(c2._begin_stuck_3d_escape(
                ctx2, 200.0, obs, act2, {"motion": True},
                0.0, -1.0, "replan_level"))
            for idx in range(3):
                self.assertTrue(c2._tick_stuck_3d_escape(
                    ctx2, 201.0 + 2 * idx, act2, {"motion": True}, None))
                self.assertTrue(c2._tick_stuck_3d_escape(
                    ctx2, 202.0 + 2 * idx, act2, {"motion": True}, None))
        self.assertEqual(c2.phase, NAV_OPEN)
        self.assertIsNone(c2._stuck_3d_state)

        # 达 stuck_3d_timeout_sec：超时安全收口。
        c3, ctx3 = self._ctl()
        c3.phase = self.STUCK_3D
        c3._stuck_3d_state = {"t0": 0.0, "stage": "step", "probes_done": 0}
        self.assertTrue(c3._tick_stuck_3d_escape(
            ctx3, 100.0, lambda *a, **kw: True, {"motion": True}, None))
        self.assertEqual(c3.phase, NAV_OPEN)
        self.assertIsNone(c3._stuck_3d_state)


    def test_door_f_checks_and_fail_closed_motion_gate_and_gate_ignored(self):
        from core import global_route as gr

        c, ctx = self._ctl()
        rec = []
        act = self._act(rec)
        c.phase = self.STUCK_3D
        c._stuck_3d_state = {"t0": 100.0, "stage": "orient",
                             "door_tried": False, "map_turn_applied": True,
                             "extra_yaw_deg": 0.0, "backoff_done": True}
        ctx._door = {"present": True, "kind": "indoor_shut"}
        self.assertTrue(c._tick_stuck_3d_escape(ctx, 100.0, act, {}, None))
        self.assertTrue(c._stuck_3d_state.get("door_tried"))
        f_calls = [r for r in rec if r["fn"] is gr._press_key]
        self.assertEqual(len(f_calls), 1)
        self.assertEqual(tuple(f_calls[0]["args"][1:]), ("f",))
        self.assertIs(f_calls[0]["ready"], False,
                      "ready={} 时传给 act 的 motion 闸必须 fail-closed=False")
        self.assertTrue(any(e[0] == "key_tap" and e[1] == "f"
                            for e in ctx.inp.events), ctx.inp.events)

        # gate 绝不误按：继续 orient，不产生 F。
        c.phase = self.STUCK_3D
        c._stuck_3d_state = {"t0": 100.0, "stage": "orient",
                             "door_tried": False, "map_turn_applied": True,
                             "extra_yaw_deg": 0.0, "backoff_done": True}
        ctx._door = {"present": True, "kind": "gate"}
        rec.clear()
        with mock.patch.object(gr, "analyze_free_space",
                               lambda *a, **k: {"valid": True,
                                                "center_blocked": False}):
            self.assertTrue(c._tick_stuck_3d_escape(ctx, 101.0, act, {}, None))
        self.assertFalse([r for r in rec if r["fn"] is gr._press_key],
                         "kind=gate 绝不误按 F：%r" % (rec,))
        self.assertFalse(c._stuck_3d_state.get("door_tried"))


    def test_d006_disabled_never_closes_map_or_enters_3d_even_after_two_stucks(self):
        c, ctx = self._ctl(stuck_3d_escape_enabled=False)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 109.0, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 2)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertTrue(c._map_open, "D006 关闭时保持开图态，绝不关图")
        self.assertEqual(c._close_calls, [], "D006 关闭时绝不关图")
        self.assertIsNone(c._stuck_3d_state)

        nav = FakeNavigator()
        nav.last_narrow_guard_cleared = True
        c2, ctx2 = self._ctl(nav=nav, stuck_3d_escape_enabled=False)
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        self.assertTrue(c2._set_goal(self._obs(340.0, 300.0)))
        self.assertFalse(c2._narrow_guard_escalate,
                         "D006 关闭时窄道清圆不得置位升级标记")


    def test_request_evac_resets_3d_and_same_spot_state(self):
        c, ctx = self._ctl()
        c._stuck_3d_state = {"stage": "step"}
        c._narrow_guard_escalate = True
        c._last_stuck_skip_xy = (441.0, 285.0)
        c._same_spot_skip_count = 2
        c.request_evac("threshold")
        self.assertTrue(c.evac_mode)
        self.assertIsNone(c._stuck_3d_state)
        self.assertFalse(c._narrow_guard_escalate)
        self.assertIsNone(c._last_stuck_skip_xy)
        self.assertEqual(c._same_spot_skip_count, 0)


    def test_chest_anchor_snap_log_quiet_for_visited_but_new_chest_logs(self):
        anchors = ((399.0, 283.0), (386.4, 39.2))
        c, ctx = self._ctl(
            map_chest_intercept=True, purple_chest_max=2,
            purple_patrol_targets=anchors,
            map_chest_anchor_snap_enabled=True,
            map_chest_anchor_snap_px=12.0,
            map_chest_min_dist_px=0.0, map_chest_dot_guard_enabled=False)
        c._map_open = True
        c.phase = NAV_CLOSE
        c._last_obs = self._obs(300.0, 400.0)
        c._visited_chests = [(399.0, 283.0)]
        c._purple_added = 1

        # 已访问箱 (399,283) 再次反投影到 (397.8,280.6)：吸附后命中去重，不刷日志。
        c._map_reader = FakeMapReader(
            chests=[{"center": (1057.8, 420.6), "score": 0.9}])
        c._intercept_chests(ctx, switch=True)
        self.assertFalse(
            any("吸附到巡检锚点" in m for m in ctx.logs),
            "已访问紫箱重复检出不得输出吸附日志：%r" % (ctx.logs,))
        self.assertIsNone(c._target)

        # 未访问新紫箱 (386.4,39.2)：吸附日志正常输出并入队。
        c._map_reader = FakeMapReader(
            chests=[{"center": (1046.4, 179.2), "score": 0.85}])
        c._intercept_chests(ctx, switch=True)
        self.assertTrue(any("吸附到巡检锚点" in m for m in ctx.logs), ctx.logs)
        self.assertEqual((c._target or {}).get("xy"), (386.4, 39.2))
        self.assertEqual(c._purple_added, 2)


class Fix201209ObstacleUpgradeTests(unittest.TestCase):
    """2026-12-02 201209 三层避障 Batch 3C：真实合成帧回归。

    覆盖：开图 Tier1 → 关图 3D 逃生分级 / 窄道清圆深退 / 跨目标同点 /
    贴脸纯色墙后退+光流重试+有界收口 / 顺手门 fail-closed / D006 回退 /
    request_evac 复位 / 紫箱锚点吸附日志降噪。
    """

    STUCK_3D = STUCK_3D_ESCAPE

    def _ctl(self, *, nav=None, close_ok=True, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            live_snap_enabled=False, door_scan_enabled=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_side_step_sec=0.0, stuck_obstacle_radius_px=0.0,
            stuck_3d_escape_enabled=True, stuck_3d_trigger_replan=2,
            stuck_3d_narrow_escalate=True, stuck_3d_same_spot_px=24.0,
            stuck_3d_max_probes=3, stuck_3d_step_sec=0.0,
            stuck_3d_backoff_sec=0.0, stuck_3d_timeout_sec=10.0,
            stuck_3d_door_check_enabled=False, door_cooldown_sec=0.0,
            map_chest_intercept=True, map_chest_dedup_px=35.0,
            map_chest_anchor_snap_enabled=True, map_chest_anchor_snap_px=12.0,
            map_chest_dot_guard_enabled=False, map_chest_min_dist_px=0.0,
            purple_chest_max=2,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), bool(close_ok))[1],
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _obs(x, y):
        return {"ok": True, "x": float(x), "y": float(y), "scale": 1.0,
                "player_screen": (960.0, 540.0), "view": "fullview"}

    @staticmethod
    def _act(records):
        """记录动作；`_hold_keys` 只记录不执行（零睡眠）。"""
        def act(ctx, label, ready, fn=None, *a, **kw):
            records.append({"label": label, "ready": ready, "fn": fn, "args": a})
            if fn is not None and fn is not _hold_keys:
                fn(*a, **kw)
            return True
        return act

    @staticmethod
    def _texture_frame():
        """180x320 BGR 高对比棋盘纹理（光流可稳定检出平移）。"""
        import numpy as np
        h, w = 180, 320
        y, x = np.indices((h, w))
        g = (((x // 14 + y // 10) % 2) * 170 + 40).astype(np.uint8)
        return np.dstack([g, g, g])

    @staticmethod
    def _shift(frame, dx=8):
        import cv2
        import numpy as np
        return cv2.warpAffine(
            frame, np.float32([[1, 0, dx], [0, 1, 0]]),
            (frame.shape[1], frame.shape[0]), borderMode=cv2.BORDER_WRAP)

    @staticmethod
    def _wall_frame():
        """贴脸纯色墙：5 扇区全低分，正前方判 center_blocked。"""
        import numpy as np
        return np.full((180, 320, 3), 90, dtype=np.uint8)

    def test_replan_tier1_map_open_then_tier2_3d_escape(self):
        import numpy as np

        nav = FakeNavigator()
        nav.walker = types.SimpleNamespace(vec_w=(-16.8, -16.5))
        c, ctx = self._ctl(nav=nav)
        c.graph.walkable = np.ones((600, 600), dtype=bool)
        c.graph.clearance = np.full((600, 600), 20.0, dtype=np.float32)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        rec = []
        act = self._act(rec)

        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        self.assertEqual(c.phase, NAV_WALK,
                         "第 1 次卡死必须保留旧版开图后退+侧移")
        self.assertTrue(c._map_open, "第 1 次卡死不关图")
        self.assertEqual(c._close_calls, [])
        self.assertIsNone(c._stuck_3d_state)
        labels = [r["label"] for r in rec]
        self.assertTrue(any("卡死后退" in s for s in labels), labels)
        self.assertTrue(any("卡死侧移" in s for s in labels), labels)

        rec.clear()
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 109.0, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 2)
        self.assertEqual(c.phase, STUCK_3D_ESCAPE,
                         "第 2 次卡死必须升级 3D 逃生")
        self.assertFalse(c._map_open)
        self.assertEqual(len(c._close_calls), 1, "第 2 次卡死才关图")
        st = c._stuck_3d_state
        self.assertIsInstance(st, dict)
        self.assertGreaterEqual(abs(float(st.get("map_turn_deg") or 0.0)), 12.0,
                                "应按地图净空方向给出初始转角")

        ctx.frame = self._texture_frame()
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 110.0, act, {"motion": True}, None))
        self.assertEqual(st.get("stage"), "step")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertTrue(turns, "orient 拍必须调 turn_deg：%r" % (ctx.motion.events,))

        ctx.frame = self._shift(ctx.frame, 8)
        c._need_recalib = False
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 111.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertIsNone(c._stuck_3d_state)
        self.assertTrue(c._need_recalib, "光流平移收尾必须 mark_camera_turned")
        fwd = [r for r in rec if r["fn"] is _hold_keys
               and tuple(r["args"][1]) == ("w",)]
        self.assertTrue(fwd, "3D 步进必须按 [\"w\"] 前移：%r" % (rec,))

    def test_narrow_guard_cleared_escalates_on_first_stuck_with_deep_retreat(self):
        nav = FakeNavigator()
        nav.last_narrow_guard_cleared = True
        c, ctx = self._ctl(nav=nav)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(340.0, 300.0)
        rec = []
        act = self._act(rec)

        self.assertTrue(c._set_goal(obs))
        self.assertTrue(c._narrow_guard_escalate,
                        "窄道保护清圆后 _set_goal 必须置位升级标记")

        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 1)
        st = c._stuck_3d_state
        self.assertIsInstance(st, dict)
        self.assertTrue(st.get("deep_retreat"), "窄道清圆首卡必须深退")
        self.assertEqual(c.phase, STUCK_3D_ESCAPE)
        self.assertFalse(c._narrow_guard_escalate)
        self.assertEqual(len(c._close_calls), 1)

        ctx.frame = self._texture_frame()
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 110.0, act, {"motion": True}, None))
        self.assertEqual(st.get("stage"), "step")
        ctx.frame = self._shift(ctx.frame, 8)
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 111.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, STUCK_3D_ESCAPE,
                         "深退第 1 步后不得提前收尾")
        self.assertEqual(int(st.get("moved_steps")), 1)

        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 112.0, act, {"motion": True}, None))
        self.assertEqual(st.get("stage"), "step")
        ctx.frame = self._shift(ctx.frame, 8)
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 113.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertIsNone(c._stuck_3d_state)
        walks = [r for r in rec if r["fn"] is _hold_keys
                 and tuple(r["args"][1]) == ("w",)]
        self.assertGreaterEqual(len(walks), 2, "深退需真走 2 步才回 NAV_OPEN")

    def test_same_spot_cross_target_escalates_and_clears_when_far(self):
        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "wood_1", "kind": "xy", "xy": (441.0, 285.0)}
        c._queue = [{"id": "wood_2", "kind": "xy", "xy": (440.0, 283.0)}]
        c._last_obs = self._obs(441.0, 285.0)
        self.assertTrue(c._skip_target(
            100.0, "stuck", ctx=ctx, act=lambda *a, **kw: True,
            ready={"motion": True}))
        self.assertEqual(c._last_stuck_skip_xy, (441.0, 285.0))
        self.assertEqual(c._same_spot_skip_count, 1)
        self.assertEqual((c._target or {}).get("id"), "wood_2")
        self.assertEqual(c._stuck_replans, 0)

        obs_near = self._obs(440.0, 283.0)
        rec = []
        act = self._act(rec)
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs_near, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs_near, act, {"motion": True}))
        st = c._stuck_3d_state
        self.assertIsInstance(st, dict)
        self.assertEqual(st.get("reason"), "same_spot")
        self.assertTrue(st.get("deep_retreat"), "同点 <=24px 首卡即深退升级")
        self.assertEqual(c._stuck_replans, 1)

        c2, ctx2 = self._ctl()
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "wood_2", "kind": "xy", "xy": (350.0, 48.0)}
        c2._last_stuck_skip_xy = (441.0, 285.0)
        c2._same_spot_skip_count = 1
        c2._stuck_replans = 0
        self.assertFalse(c2._maybe_replan_stuck(
            ctx2, 100.0, self._obs(550.0, 220.0),
            lambda *a, **kw: True, {"motion": True}))
        self.assertIsNone(c2._last_stuck_skip_xy,
                          "走远后即使 _stuck_replans==0 也必须清空旧跳过点")
        self.assertEqual(c2._same_spot_skip_count, 0)

    def test_3d_escape_blocked_backoff_flow_retry_and_bounded_exit(self):
        c, ctx = self._ctl(stuck_3d_backoff_sec=0.2)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        rec = []
        act = self._act(rec)
        wall = self._wall_frame()
        ctx.frame = wall
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 100.0, obs, act, {"motion": True}, 0.0, -1.0, "replan_level"))
        st = c._stuck_3d_state

        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 100.0, act, {"motion": True}, None))
        labels = [r["label"] for r in rec]
        self.assertTrue(any("后退脱离贴脸" in s for s in labels), labels)
        self.assertTrue(any("转向最佳扇区" in s for s in labels), labels)
        back = [r for r in rec if r["fn"] is _hold_keys
                and tuple(r["args"][1]) == ("s",)]
        self.assertTrue(back, "贴脸纯色墙首探必须先按 [\"s\"] 后退")
        self.assertEqual(st.get("stage"), "step")

        ctx.frame = wall.copy()
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 101.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, STUCK_3D_ESCAPE, "静止同帧不得提前收尾")
        self.assertEqual(st.get("stage"), "orient")
        self.assertAlmostEqual(float(st.get("extra_yaw_deg") or 0.0), 75.0,
                               "静止同帧应切 75° 备选转角重探")

        ctx.frame = self._texture_frame()
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 102.0, act, {"motion": True}, None))
        self.assertEqual(st.get("stage"), "step")
        self.assertTrue(any("补转 75" in r["label"] for r in rec),
                        [r["label"] for r in rec])
        ctx.frame = self._shift(ctx.frame, 8)
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 103.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertIsNone(c._stuck_3d_state)

        # ① 连续静止满 stuck_3d_max_probes=2：有界退出。
        c2, ctx2 = self._ctl(stuck_3d_max_probes=2, stuck_3d_backoff_sec=0.0)
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        rec2 = []
        act2 = self._act(rec2)
        wall2 = self._wall_frame()
        ctx2.frame = wall2
        self.assertTrue(c2._begin_stuck_3d_escape(
            ctx2, 200.0, obs, act2, {"motion": True}, 0.0, -1.0, "replan_level"))
        for idx in range(2):
            self.assertTrue(c2._tick_stuck_3d_escape(
                ctx2, 201.0 + 2 * idx, act2, {"motion": True}, None))
            ctx2.frame = wall2.copy()
            self.assertTrue(c2._tick_stuck_3d_escape(
                ctx2, 202.0 + 2 * idx, act2, {"motion": True}, None))
        self.assertEqual(c2.phase, NAV_OPEN)
        self.assertIsNone(c2._stuck_3d_state)
        self.assertTrue(any("max_probes" in m for m in ctx2.logs), ctx2.logs)

        # ② 达 stuck_3d_timeout_sec=5.0：有界退出。
        c3, ctx3 = self._ctl(stuck_3d_timeout_sec=5.0)
        c3._map_open = True
        c3.phase = NAV_WALK
        c3._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        act3 = self._act([])
        self.assertTrue(c3._begin_stuck_3d_escape(
            ctx3, 300.0, obs, act3, {"motion": True}, 0.0, -1.0, "replan_level"))
        self.assertTrue(c3._tick_stuck_3d_escape(
            ctx3, 305.0, act3, {"motion": True}, None))
        self.assertEqual(c3.phase, NAV_OPEN)
        self.assertIsNone(c3._stuck_3d_state)
        self.assertTrue(any("timeout" in m for m in ctx3.logs), ctx3.logs)

    def test_3d_escape_opportunistic_door_and_fail_closed_ready(self):
        from core import global_route as gr

        c, ctx = self._ctl(stuck_3d_door_check_enabled=True)
        rec = []
        act = self._act(rec)
        state = {"t0": 100.0, "stage": "orient", "door_tried": False,
                 "map_turn_applied": True, "extra_yaw_deg": 0.0,
                 "backoff_done": True, "probes_done": 0, "moved_steps": 0}
        c.phase = STUCK_3D_ESCAPE
        c._stuck_3d_state = dict(state)
        # 等价 percept={"door": {...}}；生产 Context.perceive 返回 SimpleNamespace。
        percept = types.SimpleNamespace(
            door={"present": True, "kind": "indoor_shut"})
        self.assertTrue(c._tick_stuck_3d_escape(ctx, 100.0, act, {}, percept))
        self.assertTrue(c._stuck_3d_state.get("door_tried"))
        f_calls = [r for r in rec if r["fn"] is gr._press_key]
        self.assertEqual(len(f_calls), 1)
        self.assertEqual(tuple(f_calls[0]["args"][1:]), ("f",))
        self.assertIs(f_calls[0]["ready"], False,
                      "ready={} 时传给 act 的 motion 闸必须 fail-closed=False")
        self.assertTrue(any(e[0] == "key_tap" and e[1] == "f"
                            for e in ctx.inp.events), ctx.inp.events)

        c.phase = STUCK_3D_ESCAPE
        c._stuck_3d_state = dict(state)
        rec.clear()
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 100.5, act, {},
            types.SimpleNamespace(door={"present": True, "kind": "gate"})))
        self.assertFalse([r for r in rec if r["fn"] is gr._press_key],
                         "kind=gate 绝不误按 F：%r" % (rec,))
        self.assertFalse(c._stuck_3d_state.get("door_tried"))

    def test_3d_escape_d006_rollback_keeps_legacy_map_open(self):
        c, ctx = self._ctl(stuck_3d_escape_enabled=False)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        obs = self._obs(440.0, 283.0)
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.5, obs, act, {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 109.0, obs, act, {"motion": True}))
        self.assertEqual(c._stuck_replans, 2)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertTrue(c._map_open, "D006 关闭时绝不关图")
        self.assertEqual(c._close_calls, [])
        self.assertIsNone(c._stuck_3d_state)

        nav = FakeNavigator()
        nav.last_narrow_guard_cleared = True
        c2, ctx2 = self._ctl(nav=nav, stuck_3d_escape_enabled=False)
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        self.assertTrue(c2._set_goal(self._obs(340.0, 300.0)))
        self.assertFalse(c2._narrow_guard_escalate,
                         "D006 关闭时窄道清圆不得置位升级标记")
        c2._narrow_guard_escalate = True
        c2._map_open = True
        c2.phase = NAV_WALK
        self.assertFalse(c2._maybe_replan_stuck(
            ctx2, 100.0, obs, lambda *a, **kw: True, {"motion": True}))
        self.assertTrue(c2._maybe_replan_stuck(
            ctx2, 104.5, obs, lambda *a, **kw: True, {"motion": True}))
        self.assertEqual(c2.phase, NAV_WALK)
        self.assertTrue(c2._map_open)
        self.assertEqual(c2._close_calls, [])
        self.assertIsNone(c2._stuck_3d_state)

    def test_request_evac_clears_3d_escape_and_same_spot_state(self):
        c, ctx = self._ctl()
        c._stuck_3d_state = {"stage": "step"}
        c._narrow_guard_escalate = True
        c._last_stuck_skip_xy = (441.0, 285.0)
        c._same_spot_skip_count = 2
        c.request_evac("threshold")
        self.assertTrue(c.evac_mode)
        self.assertIsNone(c._stuck_3d_state)
        self.assertFalse(c._narrow_guard_escalate)
        self.assertIsNone(c._last_stuck_skip_xy)
        self.assertEqual(c._same_spot_skip_count, 0)

    def test_anchor_snap_log_suppressed_for_duplicate_visited_chest(self):
        c, ctx = self._ctl(purple_patrol_targets=((399.0, 283.0),))
        c._map_open = True
        c.phase = NAV_WALK
        c._last_obs = self._obs(300.0, 400.0)
        c._visited_chests = [(399.0, 283.0)]
        c._purple_added = 1

        # 世界坐标 (397.8,280.6) 反投影：obs + (center - player_screen)。
        c._map_reader = FakeMapReader(
            chests=[{"center": (1057.8, 420.6), "score": 0.9}])
        c._intercept_chests(ctx, switch=True)
        self.assertFalse(
            any("吸附到巡检锚点" in m for m in ctx.logs),
            "已访问紫箱重复检出不得输出吸附日志：%r" % (ctx.logs,))
        self.assertIsNone(c._target)
        self.assertEqual(c._purple_added, 1)

        c._visited_chests = []
        c._map_reader = FakeMapReader(
            chests=[{"center": (1057.8, 420.6), "score": 0.9}])
        c._intercept_chests(ctx, switch=True)
        self.assertTrue(any("吸附到巡检锚点" in m for m in ctx.logs), ctx.logs)
        self.assertEqual((c._target or {}).get("xy"), (399.0, 283.0))
        self.assertEqual(c._purple_added, 2)


class Fix002711TwoChestTests(unittest.TestCase):
    """2026-12-03 002711：紫箱亮区 [|O|] 双模板 + 锚点误吸附精准修复（D006 可回退）。"""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _read_frame(self, *parts):
        import cv2

        path = os.path.join(self.ROOT, "logs", *parts)
        if not os.path.isfile(path):
            self.skipTest("实拍帧不存在：%s" % path)
        im = cv2.imread(path)
        if im is None:
            self.skipTest("实拍帧读取失败：%s" % path)
        return im

    def _ctl(self, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            map_chest_intercept=True, purple_chest_max=2,
            map_chest_dedup_px=35.0,
            map_chest_dot_guard_enabled=False, map_chest_dot_exclude_px=0.0,
            map_chest_min_dist_px=0.0, map_chest_arrive_px=8.0,
            purple_chest_priority=True, purple_chest_exclude_rects=(),
            purple_patrol_targets=(("green4_north", (350.0, 48.0)),),
            green35_subroute_enabled=False,
            chest_scan_interval_sec=0.0, stuck_replan_sec=0.0,
            stuck_replan_px=5.0, stuck_side_step_sec=0.0, stuck_replan_max=3,
            stuck_reset_move_px=0.0, stuck_box_sec=0.0,
            stuck_obstacle_radius_px=14.0, door_scan_enabled=False,
            live_snap_enabled=False, statue_sweep_enabled=False,
        )
        c.update(LEGACY_210342)
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _obs(x, y):
        return {"ok": True, "x": float(x), "y": float(y), "scale": 1.0,
                "player_screen": (960.0, 540.0), "view": "fullview"}

    def test_002711_034_detects_both_lit_green1_and_fog_green4_chests(self):
        from core.hud import MapReader

        im = self._read_frame("live_snaps_20261203_002711",
                              "003424_034_tick_NAV_WALK.jpg")
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_lit_enabled", True)
        try:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = True
            cs = mr.chests(im, view="fullview")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = orig
        centers = [c["center"] for c in cs]
        lit_green1 = [c for c in centers
                      if math.hypot(c[0] - 1160, c[1] - 625) <= 8]
        fog_green4 = [c for c in centers
                      if math.hypot(c[0] - 1152, c[1] - 279) <= 8]
        self.assertTrue(lit_green1,
                        "003424_034 漏检绿1南亮区 [|O|] 紫箱：%r" % (centers,))
        self.assertTrue(fog_green4,
                        "003424_034 漏检绿4北暗雾边 [|O|] 紫箱：%r" % (centers,))
        self.assertEqual(len(cs), 2,
                         "003424_034 应恰好检出两只紫箱：%r" % (cs,))

    def test_002711_018_lit_chest_detection_and_d006_rollback(self):
        from core.hud import MapReader

        im = self._read_frame("live_snaps_20261203_002711",
                              "003203_018_tick_NAV_WALK.jpg")
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_lit_enabled", True)
        try:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = True
            on = mr.chests(im, view="fullview")
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = False
            off = mr.chests(im, view="fullview")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = orig
        lit_green1 = [c for c in on
                      if math.hypot(c["center"][0] - 1160,
                                    c["center"][1] - 625) <= 8]
        self.assertTrue(lit_green1,
                        "003203_018 漏检绿1南亮区 [|O|] 紫箱：%r" % (on,))
        self.assertEqual(off, [],
                         "D006 关亮区模板须退回暗雾边单模板旧行为")

    def test_lit_template_zero_false_positive_on_past_runs(self):
        from core.hud import MapReader

        im1 = self._read_frame("live_snaps_20261202_201209",
                               "201614_015_stuck_replan.jpg")
        im2 = self._read_frame("live_snaps_20261202_184617",
                               "185200_032_tick_NAV_WALK.jpg")
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_lit_enabled", True)
        try:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = True
            on1 = mr.chests(im1, view="fullview")
            on2 = mr.chests(im2, view="fullview")
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = False
            off1 = mr.chests(im1, view="fullview")
            off2 = mr.chests(im2, view="fullview")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_enabled"] = orig
        self.assertEqual(len(on1), len(off1),
                         "201614_015 开亮区模板新增假阳：%r vs %r" % (on1, off1))
        self.assertEqual(len(on2), len(off2),
                         "185200_032 开亮区模板新增假阳：%r vs %r" % (on2, off2))

    def test_anchor_snap_default_off_preserves_real_green4_north_xy(self):
        self.assertIs(config.GLOBAL_ROUTE["map_chest_anchor_snap_enabled"],
                      False, "生产默认必须关闭锚点吸附（002711 误吸附修复）")
        # 反投影 (367.6,39.5)：obs(300,400) + 屏幕中心 (1027.6,179.5) - 玩家 (960,540)。
        chest = {"center": (1027.6, 179.5), "score": 0.9}

        c, ctx = self._ctl()
        self.assertFalse(c.map_chest_anchor_snap_enabled,
                         "未显式配置时锚点吸附缺省必须为 False")
        c._map_open = True
        c.phase = NAV_WALK
        c._last_obs = self._obs(300.0, 400.0)
        c._muse_done = True
        c._map_reader = FakeMapReader(chests=[chest])
        c._intercept_chests(ctx, switch=True)
        xy = (c._target or {}).get("xy") or (0.0, 0.0)
        self.assertAlmostEqual(xy[0], 367.6, delta=0.5,
                               msg="默认配置不得拉偏真箱 X：%r" % (xy,))
        self.assertAlmostEqual(xy[1], 39.5, delta=0.5,
                               msg="默认配置不得拉偏真箱 Y：%r" % (xy,))
        self.assertGreater(math.hypot(xy[0] - 350.0, xy[1] - 48.0), 15.0,
                           "默认配置仍被吸附到隔墙 green4_north (350,48)")
        self.assertFalse(any("吸附到巡检锚点" in m for m in ctx.logs),
                         "默认配置不应输出吸附日志：%r" % (ctx.logs,))

        # D006：显式开启仍按旧逻辑吸附到 green4_north (350.0,48.0)。
        c2, ctx2 = self._ctl(map_chest_anchor_snap_enabled=True)
        self.assertTrue(c2.map_chest_anchor_snap_enabled)
        c2._map_open = True
        c2.phase = NAV_WALK
        c2._last_obs = self._obs(300.0, 400.0)
        c2._muse_done = True
        c2._map_reader = FakeMapReader(chests=[chest])
        c2._intercept_chests(ctx2, switch=True)
        xy2 = (c2._target or {}).get("xy") or (0.0, 0.0)
        self.assertAlmostEqual(xy2[0], 350.0, delta=0.5,
                               msg="D006 开吸附应恢复到巡检锚点：%r" % (xy2,))
        self.assertAlmostEqual(xy2[1], 48.0, delta=0.5,
                               msg="D006 开吸附应恢复到巡检锚点：%r" % (xy2,))
        self.assertTrue(any("吸附到巡检锚点" in m for m in ctx2.logs), ctx2.logs)


class Fix113012HalfFogAndFirstTimeoutTests(unittest.TestCase):
    """2026-12-03 113012：半蒙雾亮箱阈值 0.56 + 紫箱巡检首锚点 135s 超时。"""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _read_frame(self, *parts):
        import cv2

        path = os.path.join(self.ROOT, "logs", *parts)
        if not os.path.isfile(path):
            self.skipTest("实拍帧不存在：%s" % path)
        im = cv2.imread(path)
        if im is None:
            self.skipTest("实拍帧读取失败：%s" % path)
        return im

    def _set_lit_threshold(self, value):
        config.GLOBAL_ROUTE["map_bigchest_pc_lit_threshold"] = value

    def test_113012_017_detects_half_fog_chest_and_d006_072_rollback(self):
        from core.hud import MapReader

        im = self._read_frame("live_snaps_20261203_113012",
                              "113513_017_tick_NAV_WALK.jpg")
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_lit_threshold", 0.56)
        try:
            self._set_lit_threshold(0.56)
            on = mr.chests(im, view="fullview")
            self._set_lit_threshold(0.72)
            off = mr.chests(im, view="fullview")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_threshold"] = orig
        half_fog = [c for c in on
                    if math.hypot(c["center"][0] - 1100,
                                  c["center"][1] - 625) <= 8]
        self.assertTrue(half_fog,
                        "113513_017 默认 0.56 漏检半蒙雾紫箱 (1100,625)：%r"
                        % (on,))
        self.assertEqual(off, [],
                         "D006 回退 0.72 严阈值须退回空列表：%r" % (off,))

    def test_lit_threshold_056_zero_false_positive_on_past_runs(self):
        from core.hud import MapReader

        im1 = self._read_frame("live_snaps_20261202_201209",
                               "201614_015_stuck_replan.jpg")
        im2 = self._read_frame("live_snaps_20261202_184617",
                               "185200_032_tick_NAV_WALK.jpg")
        mr = MapReader()
        orig = config.GLOBAL_ROUTE.get("map_bigchest_pc_lit_threshold", 0.56)
        try:
            self._set_lit_threshold(0.56)
            new1 = mr.chests(im1, view="fullview")
            new2 = mr.chests(im2, view="fullview")
            self._set_lit_threshold(0.72)
            old1 = mr.chests(im1, view="fullview")
            old2 = mr.chests(im2, view="fullview")
        finally:
            config.GLOBAL_ROUTE["map_bigchest_pc_lit_threshold"] = orig
        self.assertEqual(len(new1), len(old1),
                         "201614_015 阈值 0.56 新增假阳：%r vs %r"
                         % (new1, old1))
        self.assertEqual(len(new2), len(old2),
                         "185200_032 阈值 0.56 新增假阳：%r vs %r"
                         % (new2, old2))

    def _timeout_ctrl(self, **cfg):
        c = dict(
            room_loop_enabled=True,
            purple_patrol_route_enabled=True,
            room_loop_anchor_timeout_sec=75.0,
            room_loop_first_anchor_timeout_sec=135.0,
            room_loop_q_targets=(),
            simple_route_enabled=False,
            green35_subroute_enabled=False,
        )
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "green4_north": {"id": "green4_north", "kind": "xy",
                                 "xy": (350.0, 48.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        ctrl._target = {"id": "green4_north", "kind": "xy",
                        "xy": (350.0, 48.0)}
        return ctrl

    def test_purple_patrol_first_anchor_gets_135s_then_normal_75s(self):
        c = self._timeout_ctrl()
        self.assertTrue(c.purple_patrol_route_enabled)
        self.assertEqual(c._visited, [])
        self.assertEqual(c._failed, {})
        self.assertEqual(c._target_timeout_sec(), 135.0,
                         "紫箱巡检首个锚点须 135s 超时")
        c._visited = ["green4_north"]
        self.assertEqual(c._target_timeout_sec(), 75.0,
                         "已访问 1 个锚点后须恢复普通 75s")
        c._visited = []
        c._failed = {"green4_north": 1}
        self.assertEqual(c._target_timeout_sec(), 75.0,
                         "跳过/失败 1 个锚点后须恢复普通 75s")

    def test_first_anchor_timeout_d006_off_and_non_patrol_unaffected(self):
        c = self._timeout_ctrl(room_loop_first_anchor_timeout_sec=0.0)
        self.assertEqual(c._target_timeout_sec(), 75.0,
                         "D006 首锚点保护=0 须沿用 room_loop_anchor_timeout_sec")
        c2 = self._timeout_ctrl(purple_patrol_route_enabled=False,
                                room_loop_first_anchor_timeout_sec=135.0)
        self.assertEqual(c2._target_timeout_sec(), 75.0,
                         "非紫箱巡检路线不得享用首锚点 135s")


class Fix123535EvacAndHighValQTests(unittest.TestCase):
    """2026-12-03 123535：570s 预算延后撤离/缪斯双保险 + 2000 高价值散落物 Q 闸。"""

    class _MultiQ:
        """多目标 Q 读取桩：best_target 为空时按 targets 顺序挑首个合格目标。"""

        def __init__(self, targets=None, best=None, pickup_panel=False):
            self.targets = list(targets or [])
            self.best = best
            self.pickup_panel = bool(pickup_panel)

        def is_sniff_active(self, _frame):
            return False

        def read(self, _frame, skip_vase=True):
            return {"active": True, "total_value": 5000,
                    "targets": list(self.targets),
                    "best_target": self.best,
                    "pickup_panel": self.pickup_panel}

    def _ctl(self, q_reader=None, **cfg):
        c = dict(
            purple_patrol_route_enabled=True,
            purple_patrol_targets=(),
            room_loop_enabled=False,
            simple_route_enabled=False,
            green35_subroute_enabled=False,
            inventory_enabled=False,
        )
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "green3_chest_nw": {"id": "green3_chest_nw", "kind": "xy",
                                    "xy": (996.0, 470.0)},
                "map_chest_10": {"id": "map_chest_10", "kind": "xy",
                                 "xy": (1050.0, 520.0)},
                "map_chest_11": {"id": "map_chest_11", "kind": "xy",
                                 "xy": (1100.0, 625.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=q_reader if q_reader is not None else FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _node(target_id, xy=(1000.0, 500.0)):
        return {"id": target_id, "kind": "xy", "xy": xy}

    def test_config_keys_and_defaults(self):
        g = config.GLOBAL_ROUTE
        self.assertEqual(float(g["time_budget_sec"]), 570.0,
                         "整局导航预算须 570s（8 分钟保底撤离）")
        self.assertEqual(
            float(g["evac_defer_min_remaining_budget_sec"]), 90.0,
            "阈值延后撤离的最小剩余预算须 90s")
        self.assertEqual(tuple(g["green35_rect"]),
                         (454.0, 94.0, 514.0, 120.0),
                         "绿3.5 房中房判据须对齐南玻璃墙 y=120 内侧")
        self.assertEqual(tuple(g["green35_gate_xy"]), (522.0, 105.0))
        self.assertEqual(len(g["hidden_room_wall_rects"]), 6,
                         "绿3 房中房暗墙封带须 6 条")
        self.assertIs(g["evac_require_muse_enabled"], True)
        self.assertIs(g["room_loop_evac_require_confirmed_chests"], True)
        self.assertEqual(int(g["q_loot_item_min_value"]), 5000)
        self.assertEqual(int(g["q_side_item_max_per_room"]), 2)
        self.assertEqual(int(g["q_side_item_approach_max_steps"]), 3)

    def test_threshold_evac_waits_for_muse_even_after_two_chests_and_d006(
            self):
        c, ctx = self._ctl(evac_on_timeout=True, time_budget_sec=570.0,
                           purple_chest_max=2,
                           evac_require_two_chests_enabled=True,
                           evac_require_muse_enabled=True)
        c._started_at = 0.0
        c._purple_looted = 2
        c._muse_done = False
        c._target = self._node("green3_chest_nw", (996.0, 470.0))
        c._queue = [self._node("statue", (900.0, 420.0)),
                    self._node("green4_north", (350.0, 48.0))]
        self.assertTrue(c.should_defer_threshold_evac(now=240.0,
                                                      bag_peak=18000),
                        "双箱已满但雕像待拿 → 不得提前撤离")
        c._muse_done = True
        self.assertFalse(c.should_defer_threshold_evac(now=250.0),
                         "双箱+缪斯齐备 → 立即放行阈值撤离")

        # D006 回退：关缪斯保险 → 双箱满即撤（不等雕像）。
        c2, _ctx2 = self._ctl(evac_on_timeout=True, time_budget_sec=570.0,
                              purple_chest_max=2,
                              evac_require_two_chests_enabled=True,
                              evac_require_muse_enabled=False)
        c2._started_at = 0.0
        c2._purple_looted = 2
        c2._muse_done = False
        c2._target = self._node("green3_chest_nw", (996.0, 470.0))
        c2._queue = [self._node("statue", (900.0, 420.0))]
        self.assertFalse(c2.should_defer_threshold_evac(now=250.0),
                         "D006 关缪斯保险 → 阈值到即撤")

    def test_time_budget_570_defers_at_330s_and_evacs_at_485s(self):
        c, ctx = self._ctl(time_budget_sec=570.0,
                           evac_defer_min_remaining_budget_sec=90.0,
                           evac_on_timeout=True,
                           purple_patrol_route_enabled=True,
                           purple_chest_max=2,
                           evac_require_two_chests_enabled=True)
        c._started_at = 100.0
        c._purple_looted = 1
        c._muse_done = True
        c._target = self._node("map_chest_11", (1100.0, 625.0))
        c._queue = []
        # 已探索 330s（5m30s），剩余 240s > 90s → 不掐断第 2 箱。
        self.assertTrue(c.should_defer_threshold_evac(now=430.0),
                        "剩余预算充足 → 须延后撤离继续抓第 2 箱")
        # 已探索 485s（>8 分钟），剩余 85s <= 90s → 8 分钟保底撤离防迷失。
        self.assertFalse(c.should_defer_threshold_evac(now=585.0),
                         "剩余预算见底 → 须触发保底撤离")
        self.assertIn("延后撤离", "\n".join(ctx.logs))

    def test_room_loop_maybe_evac_requires_confirmed_chests_in_patrol_and_d006(
            self):
        c, _ctx = self._ctl(room_loop_enabled=True,
                            purple_patrol_route_enabled=True,
                            chest_bag_looted_confirm_enabled=True,
                            room_loop_evac_require_confirmed_chests=True)
        c._muse_done = True
        c._purple_added = 2
        c._purple_looted = 1
        c._queue = []
        self.assertFalse(c._room_loop_maybe_evac(100.0),
                         "巡检确认箱数 1/2 → 不得提前撤离")
        c._purple_looted = 2
        self.assertTrue(c._room_loop_maybe_evac(110.0),
                        "确认紫箱 2/2 + 缪斯 → 闭环提前撤离")
        self.assertTrue(c.evac_mode)

        # D006 回退：关确认箱闸 → 回到 _purple_added 旧判定。
        c2, _ctx2 = self._ctl(room_loop_enabled=True,
                              purple_patrol_route_enabled=True,
                              chest_bag_looted_confirm_enabled=True,
                              room_loop_evac_require_confirmed_chests=False)
        c2._muse_done = True
        c2._purple_added = 2
        c2._purple_looted = 1
        c2._queue = []
        self.assertTrue(c2._room_loop_maybe_evac(100.0),
                        "D006 关确认箱闸 → 按 _purple_added 判满")

    def test_q_scan_allows_high_value_item_above_2000_and_keeps_chest_priority_and_d006(
            self):
        chest = {"name": "大箱", "kind": "big_chest", "priority": 3,
                 "value": 5000, "center": (960, 400), "dx_px": 0}
        item = {"name": "怀表", "kind": "item", "priority": 1, "value": 3000,
                "center": (1000, 420), "dx_px": 0}
        c, _ctx = self._ctl(q_loot_item_min_value=2000,
                            q_side_item_max_per_room=2)
        self.assertTrue(c._q_target_allowed({"priority": 1, "value": 3000}),
                        "3000 > 2000 → 高价值散落物放行")
        self.assertFalse(c._q_target_allowed({"priority": 1, "value": 2000}),
                         "阈值是严格大于，等于 2000 不收")
        self.assertFalse(c._q_target_allowed({"priority": 1, "value": 1500}))
        self.assertFalse(c._q_target_allowed({"priority": 1, "value": None}),
                         "无明确价值读数 → 拒")

        # Q_WAIT：大箱（pri=3）与 3000 散落物同框 → 优先大箱。
        cw, ctxw = self._ctl(q_reader=self._MultiQ(targets=[chest, item]),
                             q_loot_item_min_value=2000,
                             q_badge_early_loot=False,
                             q_scan_settle_sec=0.0, q_aim_settle_sec=0.0)
        cw._target = self._node("map_chest_10", (1050.0, 520.0))
        cw._q_t0 = 10.0
        cw._q_last_scan = 0.0
        cw._q_wait_need = 0.0
        cw._q_target = None
        cw._q_steps = 0
        cw.phase = Q_WAIT
        handled, _nxt = cw._tick_q(ctxw, 10.0, lambda *a, **kw: True,
                                   {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(cw._q_target["name"], "大箱",
                         "priority>=2 容器优先于高价值散落物")
        self.assertEqual(cw.phase, Q_AIM)

        # 仅剩 3000 散落物 → 允许锁定并进入 Q_AIM。
        cw2, ctxw2 = self._ctl(q_reader=self._MultiQ(targets=[item]),
                               q_loot_item_min_value=2000,
                               q_badge_early_loot=False,
                               q_scan_settle_sec=0.0, q_aim_settle_sec=0.0)
        cw2._target = self._node("map_chest_10", (1050.0, 520.0))
        cw2._q_t0 = 10.0
        cw2._q_last_scan = 0.0
        cw2._q_wait_need = 0.0
        cw2._q_target = None
        cw2._q_steps = 0
        cw2.phase = Q_WAIT
        handled, _nxt = cw2._tick_q(ctxw2, 10.0, lambda *a, **kw: True,
                                    {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(cw2._q_target["value"], 3000)
        self.assertEqual(cw2.phase, Q_AIM,
                         "唯一高价值散落物须被锁定追近")

        # D006 回退：q_loot_item_min_value=0 → 散落物一律拒。
        cd, _ctxd = self._ctl(q_loot_item_min_value=0)
        self.assertFalse(cd._q_target_allowed({"priority": 1, "value": 3000}),
                         "D006 关高价值闸 → 散落物全拒")

    def test_q_side_item_handoff_isolates_chest_quota_resumes_chest_and_caps_steps(
            self):
        item = {"name": "怀表", "kind": "item", "priority": 1, "value": 3000,
                "center": (1000, 420), "dx_px": 0}
        # 场景 A：真紫箱当前目标 + 面板已开（无徽章）→ 交 Loot 顺手捡散落物。
        c, ctx = self._ctl(q_loot_item_min_value=2000,
                           q_side_item_max_per_room=2)
        c._target = self._node("map_chest_10", (1050.0, 520.0))
        c._q_target = dict(item)
        ctx.interact_policy = types.SimpleNamespace(_pickup_polled=123.0,
                                                    _pickup_open=False)
        self.assertEqual(c._try_handoff_q_badge(ctx, pickup_panel=True),
                         (True, "Loot"))
        self.assertEqual(ctx.interact_policy._pickup_polled, 0.0,
                         "交 Loot 前须清零拾取轮询戳，防首拍撞节流")
        self.assertIsNone(c._chest_handoff_xy,
                          "散落物不得记紫箱交接坐标")
        self.assertEqual(c._purple_looted, 0,
                         "散落物不得污染紫箱确认计数")
        self.assertEqual(c.phase, Q_LOOT)
        handled, nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                 {"motion": True}, None)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, Q_TRIGGER,
                         "散落物交接回来 → 复位重扫真紫箱，不得结束目标")
        self.assertFalse(c._q_loot_handed)
        self.assertEqual(c._target["id"], "map_chest_10",
                         "真紫箱目标须保留，不能被散落物交接顶掉")

        # 场景 B：接近步数到上限仍无徽章/面板 → 放弃防隔墙死磕。
        c2, ctx2 = self._ctl(q_loot_item_min_value=2000,
                             q_side_item_max_per_room=2,
                             q_side_item_approach_max_steps=3)
        c2._target = self._node("map_chest_10", (1050.0, 520.0))
        c2._q_target = dict(item)
        c2._q_steps = 3
        c2._q_t0 = 10.0
        c2._q_last_scan = 0.0
        c2.phase = Q_APPROACH
        handled, _nxt = c2._tick_q(ctx2, 10.0, lambda *a, **kw: True,
                                   {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(c2.phase, Q_SWEEP,
                         "3 步仍无徽章/面板 → 放弃该散落物")
        self.assertIsNone(c2._q_target)
        self.assertEqual(c2._q_side_items_taken, 1)


class Fix140658CountdownAndChestNativeTests(unittest.TestCase):
    """2026-12-03 140658：真实倒计时撤离闸 + 紫箱原生导航兜底（离线回归）。"""

    def _ctl(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            purple_patrol_route_enabled=True,
            purple_patrol_targets=(),
            room_loop_enabled=False,
            simple_route_enabled=False,
            green35_subroute_enabled=False,
            inventory_enabled=False,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "green35_gate": {"id": "green35_gate", "kind": "xy",
                                 "xy": (522.0, 114.0)},
                "green35_exit": {"id": "green35_exit", "kind": "xy",
                                 "xy": (540.0, 110.0)},
                "map_chest_10": {"id": "map_chest_10", "kind": "xy",
                                 "xy": (486.8, 114.4)},
                "map_chest_11": {"id": "map_chest_11", "kind": "xy",
                                 "xy": (1100.0, 625.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _exec_act(_ctx, _label, _ready, fn, *args, **kwargs):
        """测试用动作闸：真执行底层动作并始终返回成功。"""
        fn(*args, **kwargs)
        return True

    def test_green35_gate_arrive_px_and_d006(self):
        self.assertEqual(float(config.GLOBAL_ROUTE["green35_gate_arrive_px"]),
                         10.0)
        c, _ctx = self._ctl()
        c._target = {"id": "green35_gate", "kind": "xy", "xy": (522.0, 105.0)}
        self.assertEqual(c._goal_arrive_radius(), 10.0,
                         "green35_gate 门洞航点须收紧到 10px")
        c._target = {"id": "green35_exit", "kind": "xy", "xy": (540.0, 110.0)}
        self.assertEqual(c._goal_arrive_radius(), 10.0,
                         "green35_exit 同为门洞航点，须 10px")
        # D006：green35_gate_arrive_px=0 → 回落旧到达带（巡检 22 / 普通 24）。
        c2, _ctx2 = self._ctl(green35_gate_arrive_px=0.0, room_loop_enabled=True)
        c2._target = {"id": "green35_gate", "kind": "xy", "xy": (522.0, 105.0)}
        self.assertEqual(c2._goal_arrive_radius(), c2.purple_patrol_arrive_px)
        self.assertEqual(c2.purple_patrol_arrive_px, 22.0)
        c3, _ctx3 = self._ctl(green35_gate_arrive_px=0.0)
        c3._target = {"id": "green35_gate", "kind": "xy", "xy": (522.0, 105.0)}
        self.assertEqual(c3._goal_arrive_radius(), c3.goal_arrive_px)
        self.assertEqual(c3.goal_arrive_px, 24.0)

    def test_raid_countdown_reader_and_real_140658_frames(self):
        from core import hud
        self.assertEqual(hud.parse_countdown_sec(["倒计时4：59"]), 299)
        self.assertIsNone(hud.parse_countdown_sec(["准备倒计时 15s"]),
                          "整备房间倒计时不是对局剩余时间")
        self.assertIsNone(hud.parse_countdown_sec(["探索目标 0/15000"]),
                          "无「倒计时」字样不得误读 mm:ss")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        snaps = os.path.join(root, "logs", "live_snaps_20261203_140658")
        loot_p = os.path.join(snaps, "141521_fsm_014_Loot.jpg")
        nav_p = os.path.join(snaps, "141324_030_tick_NAV_WALK.jpg")
        if not (os.path.isfile(loot_p) and os.path.isfile(nav_p)):
            self.skipTest("140658 实拍帧未归档，跳过真图 OCR")
        try:
            import cv2
        except Exception:                      # noqa: BLE001
            self.skipTest("cv2 不可用，跳过真图 OCR")
        reader = hud.RaidCountdownReader()
        loot = reader.read(cv2.imread(loot_p))
        self.assertIs(loot["found"], True)
        self.assertEqual(loot["sec"], 299, "141521 Loot 帧应读「倒计时4：59」")
        nav = reader.read(cv2.imread(nav_p))
        self.assertIs(nav["found"], False)
        self.assertIsNone(nav["sec"], "开图帧顶部条带被盖住，不得误读")

    def test_raid_countdown_evac_gates_and_d006(self):
        c, ctx = self._ctl(
            raid_countdown_evac_enabled=True,
            raid_countdown_threshold_evac_sec=210.0,
            raid_countdown_hard_evac_sec=165.0,
            time_budget_sec=570.0)
        c._started_at = 0.0
        c._purple_looted = 1
        c._muse_done = True
        c._target = {"id": "map_chest_11", "kind": "xy", "xy": (1100.0, 625.0)}
        c._raid_deadline_at = 500.0
        self.assertIs(c.should_defer_threshold_evac(now=250.0), True,
                      "余 250s > 210s 仍应延后阈值撤离")
        self.assertIs(c.should_defer_threshold_evac(now=300.0), False,
                      "余 200s <= 210s 应停止延后，带包保底撤离")
        c.tick(ctx, 340.0, lambda *a, **kw: True,
               ready={"motion": True, "nav_map": True})
        self.assertIs(c._evac_mode, True)
        self.assertEqual(c._evac_reason, "raid_countdown",
                         "余 160s <= 165s 硬保底应触发 raid_countdown 撤离")
        # D006：整条倒计时闸关闭 → 即便余 200s 仍按旧预算判据延后。
        c2, _ctx2 = self._ctl(
            raid_countdown_evac_enabled=False,
            raid_countdown_threshold_evac_sec=210.0,
            raid_countdown_hard_evac_sec=165.0,
            time_budget_sec=570.0)
        c2._started_at = 0.0
        c2._purple_looted = 1
        c2._muse_done = True
        c2._target = {"id": "map_chest_11", "kind": "xy", "xy": (1100.0, 625.0)}
        c2._raid_deadline_at = 500.0
        self.assertIs(c2.should_defer_threshold_evac(now=300.0), True)

    def test_production_countdown_evac_margin_covers_extraction(self):
        """b82：基于 20261230 10/10 实测撤离 115–229s（中位 162s），硬保底 240s / 阈值 270s。"""
        gr = config.GLOBAL_ROUTE
        hard = float(gr.get("raid_countdown_hard_evac_sec", 0.0) or 0.0)
        thresh = float(gr.get("raid_countdown_threshold_evac_sec", 0.0) or 0.0)
        self.assertGreaterEqual(hard, 240.0, "硬保底倒计时不足，达标局可能跑到超时")
        self.assertGreaterEqual(thresh, hard, "阈值撤离不应晚于硬保底")
        # 用生产新值模拟：余 230s 触发硬保底切撤离。
        c, ctx = self._ctl(
            raid_countdown_evac_enabled=True,
            raid_countdown_threshold_evac_sec=thresh,
            raid_countdown_hard_evac_sec=hard,
            time_budget_sec=570.0)
        c._started_at = 0.0
        c._raid_deadline_at = 500.0
        c.tick(ctx, 270.0, lambda *a, **kw: True,
               ready={"motion": True, "nav_map": True})
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "raid_countdown")

    def test_chest_native_triggers_on_stuck_replan_and_d006(self):
        c, ctx = self._ctl(chest_native_nav_enabled=True,
                           chest_native_trigger_replans=2,
                           stuck_3d_escape_enabled=False)
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (486.8, 114.4)}
        c._map_open = True
        c._stuck_replans = 1
        c.phase = NAV_WALK
        obs = {"x": 486.8, "y": 114.4, "scale": 1.0,
               "player_screen": (960.0, 540.0)}
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, self._exec_act, {"motion": True}),
            "首拍只建卡死锚点")
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 105.0, obs, self._exec_act, {"motion": True}),
            "再卡一次（1→2）应触发原生导航")
        taps = [e[1] for e in ctx.inp.events if e[0] == "tap"]
        self.assertTrue(taps, "应点击宝箱原生导航按钮")
        sx, sy = taps[-1]
        self.assertTrue(450.0 <= sx <= 1580.0 and 60.0 <= sy <= 940.0,
                        "点击坐标必须落在全览面板安全区")
        self.assertIn(("move_cursor", c.cursor_safe_xy), ctx.inp.events)
        self.assertFalse(c._map_open, "点完导航须关图")
        self.assertEqual(c.phase, CHEST_NATIVE)
        self.assertIn("map_chest_10", c._chest_native_tried)
        # D006：关闭原生导航 → 不进入 CHEST_NATIVE、不点图。
        c2, ctx2 = self._ctl(chest_native_nav_enabled=False,
                             chest_native_trigger_replans=2,
                             stuck_3d_escape_enabled=False,
                             stuck_side_step_sec=0.0)
        c2._target = {"id": "map_chest_10", "kind": "xy", "xy": (486.8, 114.4)}
        c2._map_open = True
        c2._stuck_replans = 1
        c2.phase = NAV_WALK
        self.assertFalse(c2._maybe_replan_stuck(
            ctx2, 100.0, obs, self._exec_act, {"motion": True}))
        self.assertTrue(c2._maybe_replan_stuck(
            ctx2, 105.0, obs, self._exec_act, {"motion": True}))
        self.assertNotEqual(c2.phase, CHEST_NATIVE)
        self.assertFalse(c2._chest_native_tried)
        self.assertFalse([e for e in ctx2.inp.events if e[0] == "tap"])

    def test_tick_chest_native_badge_door_servo_and_signal_lost_to_q_start(
            self):
        c, _ctx0 = self._ctl(chest_native_step_sec=0.0)
        c.phase = CHEST_NATIVE
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (486.8, 114.4)}
        c._map_open = False
        ready = {"motion": True}
        # ① 徽章亮起 → 立即交 Loot。
        badge_ctx = FakeCtx(badge={"found": True, "score": 0.9,
                                   "center": (900.0, 500.0)})
        handled, nxt = c._tick_chest_native(badge_ctx, 100.0, self._exec_act,
                                            ready, None)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot")
        self.assertEqual(c.phase, Q_LOOT)
        self.assertEqual(c._q_t0, 100.0,
                         "CHEST_NATIVE 直交 Loot 须刷新 _q_t0 防返回误触预算到期")
        self.assertFalse(c._q_done)
        c.phase = CHEST_NATIVE
        # ② indoor_shut 门 → 顺手按一次 F。
        door_ctx = FakeCtx()
        percept_door = types.SimpleNamespace(
            door={"present": True, "kind": "indoor_shut"})
        c._door_last_at = 0.0
        handled, nxt = c._tick_chest_native(door_ctx, 100.0, self._exec_act,
                                            ready, percept_door)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertIn(("key_tap", "f"), door_ctx.inp.events)
        # ③ 雷达眼睛 dx_norm=0.5 → 转角伺服 + 按住 W。
        eye_ctx = FakeCtx()
        percept_eye = types.SimpleNamespace(eye={"found": True, "dx_norm": 0.5})
        c._chest_native_t0 = 100.0
        handled, nxt = c._tick_chest_native(eye_ctx, 101.0, self._exec_act,
                                            ready, percept_eye)
        self.assertTrue(handled)
        self.assertTrue([e for e in eye_ctx.motion.events if e[0] == "turn_deg"],
                        "dx_norm=0.5 应触发 turn_deg 伺服")
        self.assertIn(("move", 1, 0, False), eye_ctx.motion.events,
                      "伺服时应按住 W 前移")
        # ④ 双信号丢失 >= 2.0s → 就地 Q_START（不重开图）。
        c.phase = CHEST_NATIVE
        lost_ctx = FakeCtx()
        percept_lost = types.SimpleNamespace(eye={"found": False},
                                             arrow={"found": False})
        c._chest_native_t0 = 199.0
        handled, nxt = c._tick_chest_native(lost_ctx, 200.0, self._exec_act,
                                            ready, percept_lost)
        self.assertTrue(handled)
        self.assertEqual(c.phase, CHEST_NATIVE)
        handled, nxt = c._tick_chest_native(lost_ctx, 202.1, self._exec_act,
                                            ready, percept_lost)
        self.assertTrue(handled)
        self.assertEqual(c.phase, Q_START,
                         "双信号丢失超宽限 = 已到终点 → 就地 Q 扫，不重开图")
        # ④b 硬超时 >= 22s 同样落地 Q_START。
        c2, _ctx = self._ctl(chest_native_step_sec=0.0)
        c2.phase = CHEST_NATIVE
        c2._chest_native_t0 = 0.0
        c2._tick_chest_native(FakeCtx(), 22.1, self._exec_act, ready,
                              types.SimpleNamespace(eye={"found": False},
                                                    arrow={"found": False}))
        self.assertEqual(c2.phase, Q_START)


class _CountingHpStub:
    """154123 测试轻量桩：返回固定字典并记录 `read()` 调用次数。"""

    def __init__(self, result):
        self.result = dict(result)
        self.calls = 0

    def read(self, _frame):
        self.calls += 1
        return dict(self.result)


class Fix154123MapHpAndHealTests(unittest.TestCase):
    """★ 2026-12-03 154123（Batch 3b）：开图左上角血量监测 + 关图按 E 回血。

    覆盖：
      ① `config.HEAL` 默认值（阈值 50 / map_hp_* 键）与 Explore 底部血条阈值 50；
      ② `hud.MapHpReader` 空帧零 OCR + 154123 八张真机帧实测（含 0 误报两帧）；
      ③ `GlobalRouteController._maybe_heal_from_map` 关图 → 按 E → 重开图全链
         （确认冷却 75s / 未涨重试 20s / 关图失败绝不盲按）；
      ④ D006 回退（map_hp_enabled=False）与 READY["heal"]=False fail-closed。
    """

    SNAP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "logs", "live_snaps_20261203_154123")

    # ------------------------------------------------------------ Explore 轻量桩
    def _explore_ctx(self, hp=None):
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        p = types.SimpleNamespace(
            door={}, nav_button={"found": False}, submit={"found": False},
            settle={"found": False}, backpack_value=None, guides=[],
            prep={"prep": False},
            settings_page={"found": False, "anchors": [], "texts": []},
            hp=hp or {"found": False, "value": None, "text": "",
                      "channel": None, "score": 0.0},
        )
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            logs=logs, taps=taps, _p=p, stall=None,
            entry_node_done=True, entry_node_requested=False,
            entry_node_kick_needed=False, evacuating=False,
            backpack_peak=None, _last_heal_at=None, loadout_armed=True,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.perceive = lambda refresh=False: ctx._p
        ctx.badge = lambda: {"found": False, "score": -1.0,
                             "center": None, "scale": None}
        ctx.record_intent = lambda *a, **k: None
        return ctx

    def _explore_guard(self, now):
        from tasks import states as _states
        return [
            mock.patch("tasks.states.time.time", side_effect=lambda: now[0]),
            mock.patch("tasks.states._sniff_tick", return_value=False),
            mock.patch("tasks.states._nv_enabled", return_value=False),
            mock.patch.object(_states.Explore, "_stall_exempt_by_global_route",
                              return_value=False),
            mock.patch.dict(config.EXPLORE, {"initial_walk_sec": 0.0}),
        ]

    # ------------------------------------------------------------ 控制器轻量桩
    def _map_ctl(self, *, map_hp=None, bottom_hp=None, close_ok=True):
        ctx = FakeCtx()
        map_stub = _CountingHpStub(
            map_hp or {"found": True, "value": 40, "channel": "map_tl"})
        bottom_stub = _CountingHpStub(
            bottom_hp or {"found": True, "value": 58, "channel": "gray"})

        def close_fn(_ctx, _act):
            _ctx.inp.events.append(("close_map",))
            return close_ok

        c = GlobalRouteController(
            cfg=_cfg(),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), close_map_fn=close_fn,
            map_hp_reader=map_stub, bottom_hp_reader=bottom_stub,
            clock=lambda: 200.0, log=ctx.log)
        return c, ctx, map_stub, bottom_stub

    @staticmethod
    def _exec_act(calls):
        def act(_ctx, what, ready_flag, fn=None, *args, **kwargs):
            calls.append((what, bool(ready_flag)))
            if ready_flag and fn is not None:
                fn(*args, **kwargs)
            return True
        return act

    # ------------------------------------------------------------ ① 默认值 + Explore
    def test_heal_config_defaults_and_explore_threshold_50(self):
        from contextlib import ExitStack
        from tasks import states as ts

        self.assertEqual(config.HEAL["hp_threshold"], 50)
        self.assertIs(config.HEAL["map_hp_enabled"], True)
        self.assertEqual(config.HEAL["map_hp_poll_sec"], 2.5)
        self.assertEqual(config.HEAL["map_hp_heal_wait_sec"], 0.6)
        self.assertEqual(config.HEAL["map_hp_heal_cd_confirmed_sec"], 75.0)
        self.assertEqual(config.HEAL["map_hp_heal_cd_retry_sec"], 20.0)

        def _run(hp):
            now = [1000.0]
            ctx = self._explore_ctx(hp=hp)
            exp = ts.Explore()
            exp._evac_step = lambda _c, _p: "HOLD"
            with ExitStack() as stack:
                stack.enter_context(mock.patch.dict(
                    config.HEAL, {"enabled": True, "hp_threshold": 50,
                                  "poll_sec": 1.5, "cooldown_sec": 15.0}))
                for cm in self._explore_guard(now):
                    stack.enter_context(cm)
                self.assertIsNone(exp.update(ctx))
            return ctx

        low = _run({"found": True, "value": 45, "text": "45",
                    "channel": "gray", "score": 0.9})
        self.assertEqual(low.taps, ["e"], "血量 45 <= 50 应点按一次 E")
        self.assertEqual(low._last_heal_at, 1000.0)

        high = _run({"found": True, "value": 55, "text": "55",
                     "channel": "gray", "score": 0.9})
        self.assertEqual(high.taps, [], "血量 55 > 50 不应点按 E")

    # ------------------------------------------------------------ ② MapHpReader
    def test_map_hp_reader_synthetic_and_real_154123_frames(self):
        import numpy as np
        from core import capture, hud

        ocr_calls = []

        def _ocr(_img):
            ocr_calls.append(1)
            return ([(None, "88", 0.99)], None)

        reader = hud.MapHpReader(ocr=_ocr)
        for img in (None, np.zeros((0, 0, 3), np.uint8),
                    np.full((1080, 1920, 3), 30, np.uint8)):
            out = reader.read(img)
            self.assertFalse(out["found"],
                             "空帧/低对比帧不得报血量：%r" % (out,))
            self.assertIsNone(out["value"])
        self.assertEqual(len(ocr_calls), 0, "空帧/低对比帧必须零 OCR 调用")

        cases = [
            ("154548_016_map_threat_close.jpg", True, 100),
            ("154558_017_tick_NAV_WALK.jpg", True, 70),
            ("154902_036_tick_NAV_WALK.jpg", True, 40),
            ("154935_039_tick_NAV_WALK.jpg", True, 15),
            ("154942_040_stuck_replan.jpg", True, 4),
            ("155021_045_map_threat_close.jpg", True, 28),
            ("154419_fsm_014_Loot.jpg", False, None),
            ("155044_048_map_threat_close.jpg", False, None),
        ]
        paths = [os.path.join(self.SNAP, name) for name, _, _ in cases]
        if not all(os.path.exists(p) for p in paths):
            self.skipTest("154123 真机样本缺失")
        real = hud.MapHpReader()
        for (name, found, value), path in zip(cases, paths):
            out = real.read(capture.imread_true(path))
            self.assertEqual((out["found"], out["value"]), (found, value),
                             "%s MapHpReader 读数不符：%r" % (name, out))
            if found:
                self.assertEqual(out["channel"], "map_tl", name)

    # ------------------------------------------------------------ ③ 关图→按E→重开图
    def test_global_route_map_hp_closes_map_presses_e_and_reopens(self):
        heal_cfg = {"enabled": True, "map_hp_enabled": True,
                    "hp_threshold": 50, "map_hp_heal_wait_sec": 0.0,
                    "map_hp_heal_cd_confirmed_sec": 75.0,
                    "map_hp_heal_cd_retry_sec": 20.0, "cooldown_sec": 15.0}
        with mock.patch.dict(config.HEAL, heal_cfg):
            # ① 血量 40 <= 50，关图按 E，底部复查 40 → 58 → 75s 确认冷却
            c, ctx, map_stub, bottom_stub = self._map_ctl()
            c._map_open = True
            c.phase = NAV_WALK
            c._evac_mode = True
            c._target = {"id": "exit", "kind": "node", "xy": None}
            calls = []
            self.assertEqual(
                c.tick(ctx, 200.0, self._exec_act(calls),
                       ready={"motion": True, "nav_map": True, "heal": True}),
                (True, None))
            events = ctx.inp.events
            self.assertLess(events.index(("close_map",)),
                            events.index(("key_tap", "e")),
                            "必须先关图再按 E：%r" % (events,))
            self.assertEqual(ctx._last_heal_at, 200.0)
            self.assertFalse(c._map_open)
            self.assertEqual(c.phase, NAV_OPEN)
            self.assertTrue(c._evac_mode)
            self.assertEqual(c._target["id"], "exit")
            self.assertEqual(map_stub.calls, 1)
            self.assertEqual(bottom_stub.calls, 1)
            self.assertEqual(c._map_hp_heal_until, 275.0,
                             "血量 40→58 应记 75s 确认冷却")

            # ② 底部复查未涨（40 → 40）→ 20s 重试冷却
            c2, ctx2, _m2, _b2 = self._map_ctl(
                bottom_hp={"found": True, "value": 40, "channel": "gray"})
            c2._map_open = True
            c2.phase = NAV_WALK
            c2._evac_mode = True
            calls2 = []
            self.assertEqual(
                c2.tick(ctx2, 300.0, self._exec_act(calls2),
                        ready={"motion": True, "nav_map": True, "heal": True}),
                (True, None))
            self.assertIn(("key_tap", "e"), ctx2.inp.events)
            self.assertEqual(c2._map_hp_heal_until, 320.0,
                             "未涨/读不出应走 20s 重试冷却")
            self.assertEqual(c2.phase, NAV_OPEN)

            # ③ 关图失败 → 绝不盲按 E，保持返回 False
            c3, ctx3, _m3, _b3 = self._map_ctl(close_ok=False)
            c3._map_open = True
            c3.phase = NAV_WALK
            c3._evac_mode = True
            calls3 = []
            self.assertFalse(c3._maybe_heal_from_map(
                ctx3, 400.0, self._exec_act(calls3), {"heal": True}))
            self.assertNotIn(("key_tap", "e"), ctx3.inp.events,
                             "开图态关图失败绝不在开图态盲按 E")
            self.assertTrue(c3._map_open)
            self.assertEqual(c3.phase, NAV_WALK)
            self.assertEqual(c3._map_hp_heal_until, 420.0)
            self.assertEqual(calls3, [])

    # ------------------------------------------------------------ ④ D006 + fail-closed
    def test_global_route_map_hp_d006_and_ready_fail_closed(self):
        heal_cfg = {"enabled": True, "map_hp_enabled": True,
                    "hp_threshold": 50, "map_hp_heal_wait_sec": 0.0,
                    "map_hp_heal_cd_confirmed_sec": 75.0,
                    "map_hp_heal_cd_retry_sec": 20.0, "cooldown_sec": 15.0}
        # ① D006：map_hp_enabled=False ⇒ 不读、不关图、不按 E
        with mock.patch.dict(config.HEAL,
                             dict(heal_cfg, map_hp_enabled=False)):
            c, ctx, map_stub, _b = self._map_ctl()
            c._map_open = True
            c.phase = NAV_WALK
            c._evac_mode = True
            calls = []
            self.assertFalse(c._maybe_heal_from_map(
                ctx, 500.0, self._exec_act(calls), {"heal": True}))
            self.assertEqual(map_stub.calls, 0, "D006 回退绝不读开图血量")
            self.assertTrue(c._map_open)
            self.assertEqual(ctx.inp.events, [])
            self.assertEqual(calls, [])

        with mock.patch.dict(config.HEAL, heal_cfg):
            # ② READY["heal"]=False：关图后绝不发 E，仍切 NAV_OPEN 恢复
            c2, ctx2, _m2, _b2 = self._map_ctl()
            c2._map_open = True
            c2.phase = NAV_WALK
            c2._evac_mode = True
            calls2 = []
            self.assertTrue(c2._maybe_heal_from_map(
                ctx2, 600.0, self._exec_act(calls2),
                {"motion": True, "nav_map": True, "heal": False}))
            self.assertIn(("close_map",), ctx2.inp.events)
            self.assertNotIn(("key_tap", "e"), ctx2.inp.events,
                             "READY['heal']=False 时绝不越过闸门按 E")
            self.assertEqual(c2.phase, NAV_OPEN)
            self.assertFalse(c2._map_open)
            self.assertEqual(len(calls2), 1)
            self.assertFalse(calls2[0][1], "传给 act 的 heal 闸必须 fail-closed")

            # ③ EXIT_DOOR（_EXIT_PHASES）→ 不打断出口门相位
            c3, ctx3, map_stub3, _b3 = self._map_ctl()
            c3._map_open = True
            c3.phase = EXIT_DOOR
            c3._evac_mode = True
            calls3 = []
            self.assertFalse(c3._maybe_heal_from_map(
                ctx3, 700.0, self._exec_act(calls3), {"heal": True}))
            self.assertEqual(map_stub3.calls, 0)
            self.assertEqual(ctx3.inp.events, [])
            self.assertEqual(c3.phase, EXIT_DOOR)


class Fix164903FightBehindDoorAndCloseMapRedTests(unittest.TestCase):
    """164903 门后/隔墙怪防无限空挥 + 关图贴身红标保命（D006 可回退）。"""

    def _ctl(self, **cfg):
        ctx = FakeCtx()

        def open_fn(_ctx, _act):
            return True

        def close_fn(_ctx, _act):
            return True

        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    @staticmethod
    def _act(_ctx, _what, _ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    @staticmethod
    def _threat(radius):
        return types.SimpleNamespace(threats={"radius": float(radius),
                                              "bearing_deg": 0.0})

    def test_fight_164903_config_defaults(self):
        f = config.FIGHT
        self.assertIs(f["p4_force_on_map_red_require_radar"], False)
        self.assertEqual(f["fight_blocked_giveup_hits"], 4)
        self.assertEqual(f["fight_blocked_min_r"], 38.0)
        self.assertEqual(f["fight_blocked_r_span"], 8.0)
        self.assertEqual(f["fight_giveup_suppress_sec"], 12.0)
        self.assertEqual(f["fight_giveup_emergency_r_px"], 28.0)

    def test_blocked_door_static_hits_giveup_early_and_suppresses(self):
        c, ctx = self._ctl()
        c.fight_on = True
        c.fight_cooldown_sec = 0.0
        c._fight_pending = True
        c._map_open = False
        plan = ((100.0, 58.0), (103.0, 58.0), (106.0, 57.0), (109.0, 58.0))
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "出刀完成")):
            for idx, (now, r) in enumerate(plan):
                c._fight_now(ctx, now, self._act, {"radius": r})
                if idx < 3:
                    self.assertTrue(c._fight_pending, "前 3 刀不得提前退出")
        self.assertFalse(c._fight_pending)
        self.assertEqual(c._fight_giveup_until, 121.0)
        self.assertEqual(c._fight_hit_radii, [])
        self.assertFalse(
            c._maybe_fight(ctx, 112.0, self._act, {"motion": True},
                           self._threat(58.0)),
            "抑制窗内远距小雷达不得立刻拉回打怪")

        # D006：fight_blocked_giveup_hits=0 关闭隔墙空挥提前止损 → 4 刀后仍 pending。
        c2, ctx2 = self._ctl()
        c2.fight_blocked_giveup_hits = 0
        c2._fight_pending = True
        c2._map_open = False
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "出刀完成")):
            for now, r in plan:
                c2._fight_now(ctx2, now, self._act, {"radius": r})
        self.assertTrue(c2._fight_pending)

    def test_giveup_suppression_allows_emergency_melee_and_d006(self):
        c, ctx = self._ctl()
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = False
        c._fight_giveup_until = 212.0
        c._fight_last_at = 0.0
        self.assertFalse(
            c._maybe_fight(ctx, 203.0, self._act, {"motion": True},
                           self._threat(55.0)),
            "抑制窗内远距（r>28）不得重入迎战")
        self.assertEqual(c._fight_giveup_until, 212.0)
        fought = []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        self.assertTrue(
            c._maybe_fight(ctx, 203.0, self._act, {"motion": True},
                           self._threat(20.0)),
            "r≤emergency 28 必须穿透抑制窗立即反击")
        self.assertEqual(c._fight_giveup_until, 0.0)
        self.assertEqual(len(fought), 1)

        # D006：fight_giveup_suppress_sec=0 → giveup 不再写任何抑制窗。
        c2, _ctx2 = self._ctl()
        c2.fight_giveup_suppress_sec = 0.0
        self.assertTrue(c2._end_fight_pending(now=200.0, giveup=True))
        self.assertEqual(c2._fight_giveup_until, 0.0)

    def test_pending_refreshes_stale_empty_percept_after_close_map(self):
        c, ctx = self._ctl()
        c._fight_pending = True
        c._map_open = False
        c._sync_actual_map = lambda _c: False
        c._fight_last_at = 0.0
        ctx.frame = object()
        ctx.perceive = (
            lambda refresh=False:
            types.SimpleNamespace(threats={"radius": 16.0, "bearing_deg": 0.0})
            if refresh else types.SimpleNamespace(threats=None))
        stale = types.SimpleNamespace(threats=None)
        fought, ended = [], []
        c._fight_now = lambda _c, n, _a, th: (fought.append((n, th)), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        self.assertTrue(
            c._maybe_fight(ctx, 100.0, self._act, {"motion": True}, stale))
        self.assertEqual(len(fought), 1, "须刷到关图后的新帧再出刀")
        self.assertEqual(fought[0][1]["radius"], 16.0)
        self.assertEqual(ended, [], "新帧有贴身威胁，不得误判威胁解除")

    def test_close_map_red_defends_and_rejects_zero_dist(self):
        c, ctx = self._ctl(p4_force_on_map_red=True,
                           p4_force_on_map_red_require_radar=False,
                           map_threat_min_dist_px=4.0)
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._map_open = False
        c._fight_last_at = 0.0
        fought, ended = [], []
        c._fight_now = lambda _c, _n, _a, th: (fought.append(th), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        p = types.SimpleNamespace(threats=None)
        c._map_threat_triggered = ((1159.0, 330.0), 7.1)
        c._maybe_fight(ctx, 100.0, self._act, {"motion": True}, p)
        self.assertEqual(len(fought), 1, "贴身红标 7.1>min_dist 必须保命出刀")
        self.assertEqual(fought[0]["source"], "map_red")

        fought.clear()
        c._fight_pending = True
        c._map_threat_triggered = ((1159.0, 330.0), 0.0)
        c._maybe_fight(ctx, 105.0, self._act, {"motion": True}, p)
        self.assertEqual(fought, [], "dist=0.0≤min_dist 4.0 是自身红标，拒绝出刀")
        self.assertEqual(len(ended), 1)


class Fix175228PitchAndInplaceFightTests(unittest.TestCase):
    """2026-12-03 175228：PC 原地左键出刀 + Q 俯仰瞄准/括扫 + 红标盲挥封顶。

    全部带 D006 可回退开关；旧 FakeMotion 没有 pitch_deg，既有 Q_SWEEP 用例
    仍走纯水平转向旧行为。
    """

    class _InplaceInput:
        """同时记录 left_click / tap 的 PC 输入桩（3D 锁鼠态出刀通道）。"""

        def __init__(self):
            self.left_clicks = []
            self.taps = []

        def left_click(self, hold_ms=70):
            self.left_clicks.append(hold_ms)

        def tap(self, x, y, **kw):
            self.taps.append((x, y))

        def key_tap(self, key, **kw):
            pass

    class _TapOnlyInput:
        """没有 left_click 的旧输入桩（MuMu/后台 PostMessage）→ 必须自动回退 tap。"""

        def __init__(self):
            self.taps = []

        def tap(self, x, y, **kw):
            self.taps.append((x, y))

        def key_tap(self, key, **kw):
            pass

    class _PitchMotion(FakeMotion):
        """记录 pitch_deg 的 motion 子类；turn_deg 仍走 FakeMotion 记录。"""

        def __init__(self):
            super().__init__()
            self.pitch_calls = []

        def pitch_deg(self, deg, human=False):
            self.pitch_calls.append(float(deg))
            self.events.append(("pitch_deg", float(deg)))
            return True

    def _ctl(self, q_reader=None, **cfg):
        ctx = FakeCtx()

        def open_fn(_ctx, _act):
            return True

        def close_fn(_ctx, _act):
            return True

        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=q_reader or FakeQ(), navigator=FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            clock=lambda: 100.0, log=ctx.log)
        ctx.motion = self._PitchMotion()
        return c, ctx

    @staticmethod
    def _act(_ctx, _what, _ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    @staticmethod
    def _threat(radius):
        return types.SimpleNamespace(threats={"radius": float(radius),
                                              "bearing_deg": 0.0})

    def _fight_once(self, inp):
        """跑一次 map_red 贴身兜底出刀回合；跳过切武器/命中等待的真实睡眠。"""
        from core import fight as _fight
        ctx = FakeCtx()
        ctx.inp = inp
        ctx._fight_weapon_armed = True
        threats = {"radius": 13.0, "source": "map_red", "bearing_deg": None}
        with mock.patch.object(_fight, "ATTACK_SETTLE", 0.0):
            return _fight.fight_threat(ctx, self._act, threats)

    def _enter_q_aim(self, c, dy_px, dx_px=0):
        c.phase = Q_AIM
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = {"name": "古董柜", "kind": "big_chest", "priority": 3,
                       "value": 5000, "dx_px": dx_px, "dy_px": dy_px}
        c._q_t0 = 0.0
        c._need_recalib = False

    def _enter_q_sweep(self, c):
        c.phase = Q_SWEEP
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_views = 0
        c._q_pitch_stage = 0
        c._q_pitch_offset_deg = 0.0
        c._q_pitch_pass_done = False
        c._q_pitch_aim_steps = 0
        c._q_target = None
        c._q_t0 = 0.0
        c._q_last_scan = 0.0
        c._q_done = False
        c._q_steps = 0
        c._need_recalib = False

    def test_config_defaults_and_d006_keys(self):
        f = config.FIGHT
        self.assertIs(f["pc_inplace_attack_click"], True)
        self.assertEqual(f["map_red_blind_max_hits"], 2)
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr["q_pitch_aim_enabled"], True)
        self.assertEqual(gr["q_pitch_dead_px"], 110.0)
        self.assertEqual(gr["q_pitch_px_per_deg"], 15.0)
        self.assertEqual(gr["q_max_pitch_deg"], 18.0)
        self.assertEqual(gr["q_pitch_aim_max_steps"], 3)
        self.assertIs(gr["q_sweep_pitch_enabled"], True)
        self.assertEqual(gr["q_sweep_pitch_down_deg"], 22.0)
        self.assertEqual(gr["q_sweep_pitch_up_deg"], 14.0)

    def test_fight_uses_inplace_left_click_and_d006_fallback(self):
        self.assertIs(config.FIGHT["pc_inplace_attack_click"], True)
        inp = self._InplaceInput()
        result, _note = self._fight_once(inp)
        self.assertEqual(result, "hit")
        self.assertEqual(len(inp.left_clicks), 1, "默认必须走原地 left_click")
        self.assertEqual(inp.taps, [], "原地左键不得再绝对移动 tap")

        # D006 回退：pc_inplace_attack_click=False → 旧 tap(960, 500)。
        old = config.FIGHT["pc_inplace_attack_click"]
        config.FIGHT["pc_inplace_attack_click"] = False
        try:
            legacy = self._InplaceInput()
            result2, _note2 = self._fight_once(legacy)
        finally:
            config.FIGHT["pc_inplace_attack_click"] = old
        self.assertEqual(result2, "hit")
        self.assertEqual(legacy.left_clicks, [])
        self.assertEqual(legacy.taps, [(960, 500)])

        # 无 left_click 的桩（MuMu/后台 PostMessage）自动回退旧 tap。
        tap_only = self._TapOnlyInput()
        result3, _note3 = self._fight_once(tap_only)
        self.assertEqual(result3, "hit")
        self.assertEqual(tap_only.taps, [(960, 500)])

    def test_map_red_blind_hits_capped_and_d006_zero_unlimited(self):
        c, ctx = self._ctl(map_red_blind_max_hits=2,
                           p4_force_on_map_red=True,
                           p4_force_on_map_red_require_radar=False,
                           map_threat_min_dist_px=4.0)
        c.fight_on = True
        c.fight_cooldown_sec = 0.0
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._map_open = False
        c._fight_last_at = 0.0
        c._map_threat_triggered = ((1159.0, 330.0), 13.0)
        fought, ended = [], []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._end_fight_pending = lambda now=None, giveup=False: (
            ended.append((now, giveup)), True)[1]
        empty = types.SimpleNamespace(threats=None)
        for t in (100.0, 101.0):
            c._maybe_fight(ctx, t, self._act, {"motion": True}, empty)
        self.assertEqual(len(fought), 2, "上限 2 内必须走 map_red 强出刀")
        self.assertEqual(fought[0][1]["source"], "map_red")
        self.assertAlmostEqual(fought[0][1]["radius"], 13.0)
        self.assertEqual(c._fight_map_red_hits, 2)
        c._maybe_fight(ctx, 102.0, self._act, {"motion": True}, empty)
        self.assertEqual(len(fought), 2, "第 3 次盲挥必须封顶不再出刀")
        self.assertEqual(ended, [(102.0, False)],
                         "盲挥上限须以 giveup=False 结束迎战")

        # 真实小雷达命中 → 盲挥计数清零（不把真怪当道具红标）。
        fought.clear()
        c._fight_map_red_hits = 2
        c._maybe_fight(ctx, 103.0, self._act, {"motion": True},
                       self._threat(20.0))
        self.assertEqual(c._fight_map_red_hits, 0)
        self.assertEqual(len(fought), 1)

        # D006：map_red_blind_max_hits=0 → 不封顶，第 3 次仍继续出刀。
        c2, ctx2 = self._ctl(map_red_blind_max_hits=0,
                             p4_force_on_map_red=True,
                             p4_force_on_map_red_require_radar=False,
                             map_threat_min_dist_px=4.0)
        c2.fight_on = True
        c2.fight_cooldown_sec = 0.0
        c2._sync_actual_map = lambda _ctx: False
        c2._fight_pending = True
        c2._fight_pending_since = 100.0
        c2._map_open = False
        c2._fight_last_at = 0.0
        c2._map_threat_triggered = ((1159.0, 330.0), 13.0)
        fought2, ended2 = [], []
        c2._fight_now = lambda _c, now, _a, th: (fought2.append((now, th)), True)[1]
        c2._end_fight_pending = lambda now=None, giveup=False: (
            ended2.append((now, giveup)), True)[1]
        for t in (100.0, 101.0, 102.0):
            c2._maybe_fight(ctx2, t, self._act, {"motion": True}, empty)
        self.assertEqual(len(fought2), 3, "D006 0 = 不封顶（旧行为）")
        self.assertEqual(ended2, [])

    def test_q_aim_vertical_pitch_down_up_bounded_and_d006(self):
        cfg = dict(q_pitch_aim_enabled=True, q_pitch_dead_px=110.0,
                   q_pitch_px_per_deg=15.0, q_max_pitch_deg=18.0,
                   q_pitch_aim_max_steps=3, q_aim_settle_sec=0.0)

        # 下半屏 dy=+230px → 正向低头（15.33° < 18° 上限），俯仰不作废 WASD。
        c, ctx = self._ctl(**cfg)
        self._enter_q_aim(c, 230)
        c.tick(ctx, 1.0, self._act)
        pitches = [e[1] for e in ctx.motion.events if e[0] == "pitch_deg"]
        self.assertEqual(len(pitches), 1)
        self.assertGreater(pitches[0], 0)
        self.assertLessEqual(pitches[0], 18.0)
        self.assertEqual(c.phase, Q_WAIT)
        self.assertIs(c._need_recalib, False)

        # 上半屏 dy=-300px（-20°）→ 负向抬头且被 q_max_pitch_deg 限幅到 -18.0。
        c2, ctx2 = self._ctl(**cfg)
        self._enter_q_aim(c2, -300)
        c2.tick(ctx2, 1.0, self._act)
        pitches2 = [e[1] for e in ctx2.motion.events if e[0] == "pitch_deg"]
        self.assertEqual(pitches2, [-18.0])
        self.assertEqual(c2.phase, Q_WAIT)

        # 俯仰步数已达 q_pitch_aim_max_steps → 直接 Q_APPROACH 且步数清零。
        c3, ctx3 = self._ctl(**cfg)
        self._enter_q_aim(c3, 230)
        c3._q_pitch_aim_steps = c3.q_pitch_aim_max_steps
        c3.tick(ctx3, 1.0, self._act)
        self.assertEqual(c3.phase, Q_APPROACH)
        self.assertEqual(c3._q_pitch_aim_steps, 0)
        self.assertEqual([e for e in ctx3.motion.events
                          if e[0] == "pitch_deg"], [])

        # D006：q_pitch_aim_enabled=False → 直接 Q_APPROACH、0 次 pitch_deg。
        c4, ctx4 = self._ctl(q_pitch_aim_enabled=False, q_pitch_dead_px=110.0,
                             q_pitch_px_per_deg=15.0, q_max_pitch_deg=18.0,
                             q_aim_settle_sec=0.0)
        self._enter_q_aim(c4, 230)
        c4.tick(ctx4, 1.0, self._act)
        self.assertEqual(c4.phase, Q_APPROACH)
        self.assertEqual([e for e in ctx4.motion.events
                          if e[0] == "pitch_deg"], [])

    def test_q_sweep_zero_net_drift_vertical_bracket_and_retry_and_d006(self):
        cfg = dict(q_sweep_views=2, q_sweep_deg=90.0,
                   q_sweep_pitch_enabled=True,
                   q_sweep_pitch_down_deg=22.0, q_sweep_pitch_up_deg=14.0,
                   q_sweep_step_back_enabled=False, inventory_enabled=False)

        # (a) 空扫完整流程：+22 → -36 → +14 括扫 → 水平 → +22 复扫 → -22 回正。
        c, ctx = self._ctl(q_reader=FakeQ(target=None), **cfg)
        c._target = {"id": "r1", "kind": "xy", "xy": (100.0, 100.0)}
        c._q_target = None
        c._q_views = 0
        c._q_pitch_stage = 0
        c._q_pitch_offset_deg = 0.0
        c._q_pitch_pass_done = False
        c._q_pitch_aim_steps = 0
        c._q_done = False
        c._q_steps = 0
        c._q_last_scan = 0.0
        c._q_t0 = 0.0
        c._need_recalib = False
        pitches = []
        for step in range(1, 21):
            c.phase = Q_SWEEP
            c.tick(ctx, float(step), self._act)
            pitches = [e[1] for e in ctx.motion.events if e[0] == "pitch_deg"]
            if len(pitches) >= 5:
                break
        self.assertEqual(pitches, [22.0, -36.0, 14.0, 22.0, -22.0])
        self.assertLess(abs(sum(pitches)), 1e-6,
                        "空扫离场净俯仰漂移必须为 0")
        self.assertEqual(c._q_pitch_offset_deg, 0.0)

        # (b) 首次下扫 +22° 即找到紫箱 → Q_AIM 且保留下压偏移（不回正）。
        target = {"name": "古董柜", "kind": "big_chest", "priority": 3,
                  "value": 5000, "center": (960, 540),
                  "dx_px": 0, "dy_px": 0}
        c2, ctx2 = self._ctl(q_reader=FakeQ(target=target), **cfg)
        self._enter_q_sweep(c2)
        c2.tick(ctx2, 1.0, self._act)   # Q_SWEEP 首拍：+22° 下扫
        self.assertEqual([e[1] for e in ctx2.motion.events
                          if e[0] == "pitch_deg"], [22.0])
        c2.tick(ctx2, 2.0, self._act)   # Q_TRIGGER：按 Q
        c2.tick(ctx2, 3.0, self._act)   # Q_WAIT：读到目标 → Q_AIM
        self.assertEqual(c2.phase, Q_AIM)
        self.assertEqual(c2._q_pitch_offset_deg, 22.0,
                         "找到目标必须保留下压偏移，不得回正")
        self.assertEqual([e[1] for e in ctx2.motion.events
                          if e[0] == "pitch_deg"], [22.0])

        # (c) D006：q_sweep_pitch_enabled=False → 全程 0 次 pitch_deg。
        c3, ctx3 = self._ctl(q_reader=FakeQ(target=None),
                             q_sweep_views=2, q_sweep_deg=90.0,
                             q_sweep_pitch_enabled=False,
                             q_sweep_step_back_enabled=False,
                             inventory_enabled=False)
        self._enter_q_sweep(c3)
        q_phases = (Q_START, Q_TRIGGER, Q_WAIT, Q_AIM, Q_APPROACH,
                    Q_SWEEP, Q_LOOT)
        for t in range(1, 20):
            c3.tick(ctx3, float(t), self._act)
            if c3.phase not in q_phases:
                break
        self.assertEqual([e[1] for e in ctx3.motion.events
                          if e[0] == "pitch_deg"], [],
                         "D006 关 = 纯水平扫视旧行为")


class Fix190633EvacCornerHealCdAndDoorStallTests(unittest.TestCase):
    """★ 2026-12-03 190633（三项修复）：花瓶柱绕行 / E 冷却共享 / 停滞远门收紧。

    覆盖：
      ① `config.GLOBAL_ROUTE["rail_block_rects"]` 花瓶柱封条 + `door_stall_max_dist_px=28.0`
         与 `config.HEAL["e_cd_reader_enabled"] / e_cd_box` 默认值；
      ② `hud.HealCdReader` 空帧零读数 + 190633 四张 DOOR_OPEN / 175228 一张 NAV_OPEN
         真机帧读数（含就绪/开图两帧 0 误报）；
      ③ `_maybe_heal_from_map` 关图按 E 后读右下角 E 冷却 67s → 共享 `_heal_ready_at`
         封锁 20s 重试；Explore 同源跳过按 E / 直读 49s 写 349；D006 关冷却识别回退 20s；
      ④ D006 `door_stall_max_dist_px=0.0` 退回 `door_near_px` 旧行为。
    """

    class _CdStub:
        """E 冷却读数桩：返回固定字典并记录 `read()` 调用次数。"""

        def __init__(self, result):
            self.result = dict(result)
            self.calls = 0

        def read(self, _frame):
            self.calls += 1
            return dict(self.result)

    # ------------------------------------------------------------ Explore 轻量桩
    def _explore_ctx(self, hp=None):
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        p = types.SimpleNamespace(
            door={}, nav_button={"found": False}, submit={"found": False},
            settle={"found": False}, backpack_value=None, guides=[],
            prep={"prep": False},
            settings_page={"found": False, "anchors": [], "texts": []},
            hp=hp or {"found": False, "value": None, "text": "",
                      "channel": None, "score": 0.0},
        )
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            logs=logs, taps=taps, _p=p, stall=None,
            entry_node_done=True, entry_node_requested=False,
            entry_node_kick_needed=False, evacuating=False,
            backpack_peak=None, _last_heal_at=None, loadout_armed=True,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.perceive = lambda refresh=False: ctx._p
        ctx.badge = lambda: {"found": False, "score": -1.0,
                             "center": None, "scale": None}
        ctx.record_intent = lambda *a, **k: None
        return ctx

    def _explore_guard(self, now):
        from tasks import states as _states
        return [
            mock.patch("tasks.states.time.time", side_effect=lambda: now[0]),
            mock.patch("tasks.states._sniff_tick", return_value=False),
            mock.patch("tasks.states._nv_enabled", return_value=False),
            mock.patch.object(_states.Explore, "_stall_exempt_by_global_route",
                              return_value=False),
            mock.patch.dict(config.EXPLORE, {"initial_walk_sec": 0.0}),
        ]

    @staticmethod
    def _exec_act(calls):
        def act(_ctx, what, ready_flag, fn=None, *args, **kwargs):
            calls.append((what, bool(ready_flag)))
            if ready_flag and fn is not None:
                fn(*args, **kwargs)
            return True
        return act

    # ------------------------------------------------------------ 控制器轻量桩
    def _map_ctl(self, *, map_hp=None, bottom_hp=None, heal_cd=None,
                 close_ok=True, **cfg):
        ctx = FakeCtx()
        map_stub = _CountingHpStub(
            map_hp or {"found": True, "value": 40, "channel": "map_tl"})
        bottom_stub = _CountingHpStub(
            bottom_hp or {"found": True, "value": 58, "channel": "gray"})
        cd_stub = self._CdStub(
            heal_cd or {"found": False, "cd_sec": None})

        def close_fn(_ctx, _act):
            _ctx.inp.events.append(("close_map",))
            return close_ok

        c = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            close_map_fn=close_fn,
            map_hp_reader=map_stub, bottom_hp_reader=bottom_stub,
            heal_cd_reader=cd_stub, clock=lambda: 200.0, log=ctx.log)
        return c, ctx, map_stub, bottom_stub, cd_stub

    def _door_ctl(self, **cfg):
        ctx = FakeCtx()
        overrides = dict(door_near_px=120.0, door_stall_ticks=2)
        overrides.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**overrides), graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    # ------------------------------------------------------------ ① 默认值
    def test_config_defaults_190633(self):
        rects = config.GLOBAL_ROUTE["rail_block_rects"]
        self.assertIn((204, 353, 214, 364), rects,
                      "红7 真墙角封条必须进入默认 rail_block_rects")
        self.assertIn((210, 332, 214, 433), rects,
                      "红7/红8 实心竖墙必须进入默认 rail_block_rects")
        self.assertEqual(config.GLOBAL_ROUTE["door_stall_max_dist_px"], 28.0)
        self.assertIs(config.HEAL["e_cd_reader_enabled"], True)
        self.assertEqual(config.HEAL["e_cd_box"], (1688, 956, 1764, 1028))

    # ------------------------------------------------------------ ② HealCdReader
    def test_heal_cd_reader_real_190633_and_175228_snaps(self):
        import numpy as np
        import cv2
        from core import hud

        reader = hud.HealCdReader()
        self.assertFalse(reader.read(None)["found"],
                         "None 帧不得报冷却")
        self.assertFalse(
            reader.read(np.zeros((1080, 1920, 3), dtype=np.uint8))["found"],
            "全黑帧不得报冷却")

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        positives = [
            ("logs/live_snaps_20261203_190633/"
             "191707_055_tick_DOOR_OPEN.jpg", 67),
            ("logs/live_snaps_20261203_190633/"
             "191728_057_tick_DOOR_OPEN.jpg", 49),
            ("logs/live_snaps_20261203_190633/"
             "191740_058_tick_DOOR_OPEN.jpg", 37),
            ("logs/live_snaps_20261203_190633/"
             "191859_067_tick_DOOR_OPEN.jpg", 62),
            ("logs/live_snaps_20261203_175228/"
             "175714_022_tick_NAV_OPEN.jpg", 85),
        ]
        negatives = [
            "logs/live_snaps_20261203_190633/191436_039_statue_f_pre.jpg",
            "logs/live_snaps_20261203_190633/191759_060_stuck_replan.jpg",
        ]
        tested = 0
        for rel, expected in positives:
            path = os.path.join(root, rel)
            if not os.path.exists(path):
                continue
            img = cv2.imread(path)
            self.assertIsNotNone(img, "cv2.imread 读图失败: %s" % rel)
            out = reader.read(img)
            tested += 1
            self.assertTrue(out["found"], "%s 应识别出 E 冷却：%r"
                            % (rel, out))
            self.assertEqual(out["cd_sec"], expected,
                             "%s E 冷却秒数不符：%r" % (rel, out))
        for rel in negatives:
            path = os.path.join(root, rel)
            if not os.path.exists(path):
                continue
            img = cv2.imread(path)
            self.assertIsNotNone(img, "cv2.imread 读图失败: %s" % rel)
            out = reader.read(img)
            tested += 1
            self.assertFalse(out["found"],
                             "%s 不得误报 E 冷却：%r" % (rel, out))
        if tested == 0:
            self.skipTest("190633/175228 真机样本缺失")

    # ------------------------------------------------------------ ③ 共享冷却
    def test_map_heal_reads_e_cd_shares_ready_at_with_explore_and_d006(self):
        from contextlib import ExitStack
        from tasks import states as ts

        heal_cfg = {"enabled": True, "map_hp_enabled": True,
                    "hp_threshold": 50, "map_hp_poll_sec": 0.0,
                    "map_hp_heal_wait_sec": 0.0,
                    "map_hp_heal_cd_confirmed_sec": 75.0,
                    "map_hp_heal_cd_retry_sec": 20.0,
                    "cooldown_sec": 15.0, "e_cd_reader_enabled": True}
        with mock.patch.dict(config.HEAL, heal_cfg):
            # ① 开图低血 29 → 关图按 E → 读 E 冷却 67s → 共享 267s。
            c, ctx, map_stub, _b, cd_stub = self._map_ctl(
                map_hp={"found": True, "value": 29},
                bottom_hp={"found": True, "value": 29},
                heal_cd={"found": True, "cd_sec": 67})
            c._map_open = True
            c.phase = NAV_WALK
            calls = []
            self.assertTrue(c._maybe_heal_from_map(
                ctx, 200.0, self._exec_act(calls), {"heal": True}))
            self.assertEqual(
                [e for e in ctx.inp.events if e[0] == "key_tap"],
                [("key_tap", "e")], "低血应按 E 一次")
            self.assertEqual(c._map_hp_heal_until, 267.0,
                             "识别到 E 冷却 67s 应写 267s")
            self.assertEqual(ctx._heal_ready_at, 267.0,
                             "E 冷却必须共享给 Explore 链路")
            self.assertEqual(cd_stub.calls, 1)
            self.assertEqual(map_stub.calls, 1)

            # ② 25s 后：已超 20s retry CD，但共享 E 冷却未到 267s ⇒ 不再关图不按 E。
            c._map_open = True
            c.phase = NAV_WALK
            before = list(ctx.inp.events)
            self.assertFalse(c._maybe_heal_from_map(
                ctx, 225.0, self._exec_act(calls), {"heal": True}))
            self.assertEqual(ctx.inp.events, before,
                             "共享冷却未到期不得再关图/按 E")
            self.assertTrue(c._map_open)
            self.assertEqual(c._map_hp_heal_until, 267.0)

        # ③ Explore 共享：ready_at=267 未到期，低血 31 也不按 E。
        exp = ts.Explore()
        exp._evac_step = lambda _c, _p: "HOLD"
        ectx = self._explore_ctx(hp={"found": True, "value": 31, "text": "31",
                                     "channel": "gray", "score": 0.9})
        ectx._heal_ready_at = 267.0
        now = [225.0]
        with ExitStack() as stack:
            stack.enter_context(mock.patch.dict(config.HEAL, heal_cfg))
            for cm in self._explore_guard(now):
                stack.enter_context(cm)
            self.assertIsNone(exp.update(ectx))
        self.assertEqual(ectx.taps, [],
                         "共享冷却未到期 Explore 不得按 E")
        self.assertEqual(ectx._heal_ready_at, 267.0)

        # ④ 清空共享冷却；直读右下角 E 冷却 49s ⇒ 跳过按 E 并写 349s。
        exp2 = ts.Explore()
        exp2._evac_step = lambda _c, _p: "HOLD"
        ectx2 = self._explore_ctx(hp={"found": True, "value": 31, "text": "31",
                                      "channel": "gray", "score": 0.9})
        ectx2._heal_ready_at = None
        ectx2._heal_cd_reader = self._CdStub(
            {"found": True, "cd_sec": 49})
        now2 = [300.0]
        with ExitStack() as stack:
            stack.enter_context(mock.patch.dict(config.HEAL, heal_cfg))
            for cm in self._explore_guard(now2):
                stack.enter_context(cm)
            self.assertIsNone(exp2.update(ectx2))
        self.assertEqual(ectx2.taps, [],
                         "读到 E 冷却 49s 时 Explore 不得按 E")
        self.assertEqual(ectx2._heal_ready_at, 349.0,
                         "Explore 直读冷却应写共享 349s")
        self.assertEqual(ectx2._heal_cd_reader.calls, 1)

        # ⑤ D006：e_cd_reader_enabled=False ⇒ 忽略 heal_cd_reader，退回 20s retry。
        with mock.patch.dict(config.HEAL,
                             dict(heal_cfg, e_cd_reader_enabled=False)):
            c3, ctx3, _m3, _b3, cd_stub3 = self._map_ctl(
                map_hp={"found": True, "value": 29},
                bottom_hp={"found": True, "value": 29},
                heal_cd={"found": True, "cd_sec": 67})
            c3._map_open = True
            c3.phase = NAV_WALK
            calls3 = []
            self.assertTrue(c3._maybe_heal_from_map(
                ctx3, 200.0, self._exec_act(calls3), {"heal": True}))
            self.assertEqual(c3._map_hp_heal_until, 220.0,
                             "D006 关冷却识别应退回 20s retry CD")
            self.assertEqual(cd_stub3.calls, 0,
                             "D006 关后不得再读 E 冷却")
            self.assertIsNone(getattr(ctx3, "_heal_ready_at", None))

    # ------------------------------------------------------------ ④ 停滞远门收紧
    def test_door_stall_max_dist_px_rejects_far_40px_door_and_d006_zero(self):
        c, ctx = self._door_ctl(door_stall_max_dist_px=28.0)
        c._map_open = True
        c._stall_count = 2
        c._nearest_graph_door = lambda _obs: ((239.0, 379.0), 40.8)
        c._door_on_route = lambda _obs, _xy: True
        c._door_is_skipped = lambda _xy, _now: False
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        obs = {"x": 208.0, "y": 354.0, "doors": []}
        act = self._exec_act([])
        self.assertFalse(c._maybe_begin_door(ctx, act, obs, 100.0),
                         "40.8px 外远门 > 28px 不得触发停滞开门")
        self.assertEqual(begun, [])

        c._nearest_graph_door = lambda _obs: ((215.0, 354.0), 24.0)
        self.assertTrue(c._maybe_begin_door(ctx, act, obs, 100.0))
        self.assertEqual(len(begun), 1)
        self.assertEqual(begun[0][4], (215.0, 354.0))
        self.assertEqual(begun[0][-1], "stall")

        # D006：door_stall_max_dist_px=0.0 ⇒ 退回 door_near_px(120) 旧行为。
        c2, ctx2 = self._door_ctl(door_stall_max_dist_px=0.0)
        c2._map_open = True
        c2._stall_count = 2
        c2._nearest_graph_door = lambda _obs: ((239.0, 379.0), 40.8)
        c2._door_on_route = lambda _obs, _xy: True
        c2._door_is_skipped = lambda _xy, _now: False
        begun2 = []
        c2._begin_door = lambda *a, **k: (begun2.append(a), True)[1]
        self.assertTrue(c2._maybe_begin_door(ctx2, act, obs, 100.0),
                        "D006 关闭应恢复 120px 近门判定")
        self.assertEqual(len(begun2), 1)
        self.assertEqual(begun2[0][-1], "stall")


class Fix201113Green7DoorwayAndOpenDoorBeforeFightTests(unittest.TestCase):
    """2026-12-03 201113：绿7 北/南真门洞 + 遇怪先开 indoor_shut（全 D006 可回退）。

    实拍 `logs/live_snaps_20261203_201113`：`201532_017` / `201659_026` 读到
    `indoor_shut`，`201709_027` 读到 `indoor_opened`；打怪同时见未开室内门必须先按 F
    推门再迎战，已开门（`indoor_opened`）绝不触碰（按了会把门关回去）。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _fight_ctl(self, **cfg):
        cfg.setdefault("fight_open_door_settle_sec", 0.0)
        cfg.setdefault("fight_open_door_cd_sec", 4.0)
        c, ctx = self._ctl(**cfg)
        c.fight_on = True
        c.fight_cooldown_sec = 0.0
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._map_open = False
        c._fight_last_at = 0.0
        c._fight_map_red_hits = 0
        return c, ctx

    @staticmethod
    def _act(_ctx, _what, _ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    @staticmethod
    def _percept(threats=None, door=None):
        return types.SimpleNamespace(threats=threats, door=door)

    # ------------------------------------------------------------ ① 默认值
    def test_config_defaults_201113(self):
        f = config.FIGHT
        self.assertIs(f["open_shut_door_before_fight_enabled"], True)
        self.assertEqual(f["fight_open_door_cd_sec"], 4.0)
        self.assertEqual(f["fight_open_door_settle_sec"], 0.45)
        walls = ((150, 359, 192, 364), (204, 353, 214, 364),
                 (210, 332, 214, 433), (150, 480, 162, 484),
                 (174, 480, 214, 484))
        rects = config.GLOBAL_ROUTE["rail_block_rects"]
        for rect in walls:
            self.assertIn(rect, rects, "rail_block_rects 缺真墙 %r" % (rect,))
        self.assertIn((210, 445, 244, 484),
                      config.GLOBAL_ROUTE["deadend_block_rects"],
                      "棕房东死路口袋上沿必须为 y=445")

    # ------------------------------------------------------------ ② 实拍帧
    def test_door_prompt_reader_real_201113_shut_and_opened_snaps(self):
        import cv2
        import numpy as np
        from core import hud

        snaps = ("201532_017_tick_NAV_OPEN.jpg",
                 "201659_026_tick_NAV_OPEN.jpg",
                 "201709_027_tick_NAV_OPEN.jpg")
        paths = [os.path.join(self.ROOT, "logs",
                              "live_snaps_20261203_201113", n) for n in snaps]
        if not all(os.path.exists(p) for p in paths):
            self.skipTest("201113 实拍帧缺失（logs/live_snaps_20261203_201113）")
        reader = hud.DoorPromptReader()
        frames = [cv2.imdecode(np.fromfile(p, dtype=np.uint8),
                               cv2.IMREAD_COLOR) for p in paths]
        for frame in frames[:2]:
            out = reader.read(frame)
            self.assertIs(out["present"], True)
            self.assertEqual(out["kind"], "indoor_shut")
        out = reader.read(frames[2])
        self.assertIs(out["present"], True)
        self.assertEqual(out["kind"], "indoor_opened")

    # ------------------------------------------------------------ ③ 开门优先
    def test_fight_opens_indoor_shut_door_first_and_never_touches_opened_door(self):
        # (a) 雷达近身威胁 + indoor_shut：首拍只按 F 开门，不调 _fight_now。
        c, ctx = self._fight_ctl()
        fought = []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        door_shut = {"present": True, "kind": "indoor_shut", "active": False}
        c._fight_hit_radii = [40.0, 41.0]
        c._maybe_fight(ctx, 100.0, self._act, {"motion": True},
                       self._percept({"radius": 60.0, "bearing_deg": 0.0},
                                     door_shut))
        self.assertEqual([e for e in ctx.inp.events if e == ("key_tap", "f")],
                         [("key_tap", "f")], "首拍必须且只发一次 F 开门")
        self.assertEqual(fought, [], "开门拍不得同时出刀")
        self.assertEqual(c._fight_hit_radii, [], "开门成功必须清零空挥样本")
        self.assertEqual(c._fight_door_opened_at, 100.0)

        # 1s 后仍在 fight_open_door_cd_sec=4s 冷却内：直接迎战，不连按 F。
        c._maybe_fight(ctx, 101.0, self._act, {"motion": True},
                       self._percept({"radius": 60.0, "bearing_deg": 0.0},
                                     door_shut))
        self.assertEqual(len(fought), 1)
        self.assertEqual(fought[0][0], 101.0)
        self.assertEqual(fought[0][1]["radius"], 60.0)
        self.assertEqual(len([e for e in ctx.inp.events
                              if e == ("key_tap", "f")]), 1,
                         "冷却内严禁连按 F")

        # (b) indoor_opened（已开门）→ 绝不按 F，直接迎战。
        c2, ctx2 = self._fight_ctl()
        fought2 = []
        c2._fight_now = lambda _c, now, _a, th: (fought2.append((now, th)), True)[1]
        c2._maybe_fight(ctx2, 100.0, self._act, {"motion": True},
                        self._percept({"radius": 60.0, "bearing_deg": 0.0},
                                      {"present": True, "kind": "indoor_opened",
                                       "active": False}))
        self.assertEqual([e for e in ctx2.inp.events if e == ("key_tap", "f")],
                         [], "indoor_opened 按 F 会把门关回去")
        self.assertEqual(len(fought2), 1, "已开门必须直接迎战")

        # (c) 大地图贴身红标兜底（小雷达空）+ indoor_shut：同样先按 F 且不耗盲挥配额。
        c3, ctx3 = self._fight_ctl()
        fought3 = []
        c3._fight_now = lambda _c, now, _a, th: (fought3.append((now, th)), True)[1]
        c3._map_threat_triggered = ((1333.0, 462.0), 8.5)
        c3._maybe_fight(ctx3, 100.0, self._act, {"motion": True},
                        self._percept(None, door_shut))
        self.assertEqual([e for e in ctx3.inp.events if e == ("key_tap", "f")],
                         [("key_tap", "f")])
        self.assertEqual(fought3, [], "开门拍不得触发 map_red 盲挥")
        self.assertEqual(c3._fight_map_red_hits, 0, "开门不消耗盲挥配额")

    # ------------------------------------------------------------ ④ D006 回退
    def test_d006_open_shut_door_before_fight_off_restores_direct_fight(self):
        c, ctx = self._fight_ctl(open_shut_door_before_fight_enabled=False)
        fought = []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._maybe_fight(ctx, 100.0, self._act, {"motion": True},
                       self._percept({"radius": 60.0, "bearing_deg": 0.0},
                                     {"present": True, "kind": "indoor_shut",
                                      "active": False}))
        self.assertEqual([e for e in ctx.inp.events if e == ("key_tap", "f")],
                         [], "D006 关闭后不得按 F")
        self.assertEqual(len(fought), 1, "D006 关闭后直接迎战")


class Fix210532Green35FootprintsAndEntryAdvanceTests(unittest.TestCase):
    """2026-12-03 fix_210532：绿3.5 真墙/真门洞 + 紫箱脚印伺服 + 绿0 进楼预走预转。

    真机 `logs/live_snaps_20261203_210532`：紫箱 (486.6,114.6) 在绿3.5 房中房内，
    南侧玻璃墙 y=120..123 / 东南门柱 y=111..123，唯一真门洞在北侧 y=95..110；
    CHEST_NATIVE 默认低头 +26° 跟地板脚印，任何离开相位的路径必须 100% 抬头回正。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    class _PitchMotion(FakeMotion):
        """只给本类补 `pitch_deg` 记录，绝不改全局 FakeMotion 影响旧用例。"""

        def pitch_deg(self, deg, human=False):
            self.events.append(("pitch_deg", deg))

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _prep_chest_native(self, **cfg):
        """进 CHEST_NATIVE：固定紫箱目标 + 关图/抓帧/背包读数全桩化，零睡眠。"""
        cfg.setdefault("chest_native_footprint_step_sec", 0.01)
        cfg.setdefault("chest_native_step_sec", 0.01)
        c, ctx = self._ctl(**cfg)
        ctx.motion = self._PitchMotion()
        c._target = {"id": "map_chest_fix210532", "kind": "xy",
                     "xy": (486.6, 114.6), "screen_xy": (900, 500)}
        c._close_map = lambda _ctx, _act: True
        c._read_bag_value = lambda *_a, **_k: None
        c._save_live_snap = lambda *_a, **_k: False
        self.assertTrue(
            c._begin_chest_native(ctx, 100.0, {}, self._act,
                                  {"motion": True, "nav_map": True}),
            "紫箱原生导航应成功进入 CHEST_NATIVE")
        return c, ctx

    @staticmethod
    def _act(_ctx, _what, _ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    @staticmethod
    def _pitches(ctx):
        return [e[1] for e in ctx.motion.events if e[0] == "pitch_deg"]

    def _find_frame(self, rel):
        import glob
        path = os.path.join(self.ROOT, rel.replace("/", os.sep))
        if os.path.isfile(path):
            return path
        hits = glob.glob(os.path.join(self.ROOT, "logs", "**",
                                      os.path.basename(rel)), recursive=True)
        return hits[0] if hits else None

    # ------------------------------------------------------ ① 真实帧读取回归
    def test_footprint_trail_and_radar_arrow_real_frames(self):
        import cv2
        from core import hud
        from core.percept import Perception

        frames_found = (
            "pngshots/evac2/s05_013043.png",
            "pngshots/evac2/s06_013052.png",
            "pngshots/evac1/s06_011945.png",
            "logs/live_snaps_20261203_210532/"
            "211314_037_chest_native_start.jpg",
        )
        frames_missing = (
            "logs/live_snaps_20261203_210532/"
            "211325_038_tick_CHEST_NATIVE.jpg",
            "logs/live_snaps_20261203_210532/"
            "211335_039_tick_CHEST_NATIVE.jpg",
            "logs/live_snaps_20261203_175917/"
            "175917_036_tick_CHEST_NATIVE.jpg",
            "logs/live_snaps_20261203_210532/211406_043_q_empty.jpg",
        )
        paths = {}
        for rel in frames_found + frames_missing:
            path = self._find_frame(rel)
            if path is None:
                self.skipTest("真实帧缺失: %s" % rel)
            paths[rel] = path
        reader = hud.FootprintTrailReader()
        fp037 = None
        for rel in frames_found:
            img = cv2.imread(paths[rel], cv2.IMREAD_COLOR)
            self.assertIsNotNone(img, "帧读不出: %s" % rel)
            res = reader.read(img)
            self.assertTrue(res["found"],
                            "真实帧须检出脚印链: %s -> %r" % (rel, res))
            if "211314_037" in rel:
                fp037 = res
        self.assertIsNotNone(fp037, "037 起始帧缺失")
        self.assertGreater(float(fp037["dx_norm"]), 0.5,
                           "037 起始帧脚印应明显偏右: %.3f" % fp037["dx_norm"])
        for rel in frames_missing:
            img = cv2.imread(paths[rel], cv2.IMREAD_COLOR)
            self.assertIsNotNone(img, "帧读不出: %s" % rel)
            self.assertFalse(reader.read(img)["found"],
                             "无脚印帧不得误检: %s" % rel)
        # Perception.footprints 正常返回（键固定、found=True）
        img037 = cv2.imread(paths[frames_found[-1]], cv2.IMREAD_COLOR)
        fp = Perception(img037).footprints
        self.assertIsInstance(fp, dict)
        self.assertIn("found", fp)
        self.assertTrue(fp["found"])
        # 雷达箭头：037/039 有箭头链且 tip 不是误检盘沿 (46,267)；空帧 014 无箭头。
        radar = hud.RadarArrowReader()
        for rel in (frames_found[-1],
                    "logs/live_snaps_20261203_210532/"
                    "211335_039_tick_CHEST_NATIVE.jpg"):
            img = cv2.imread(paths[rel], cv2.IMREAD_COLOR)
            res = radar.read(img)
            self.assertTrue(res["found"], "真实帧须检出雷达箭头: %s" % rel)
            self.assertNotEqual(res["tip"], (46, 267),
                                "%s 箭头 tip 不得是盘沿误检" % rel)
        img014_path = self._find_frame(
            "logs/live_snaps_20261203_210532/211039_fsm_014_Loot.jpg")
        if img014_path is None:
            self.skipTest("014 空帧缺失")
        img014 = cv2.imread(img014_path, cv2.IMREAD_COLOR)
        self.assertIsNotNone(img014, "014 帧读不出")
        self.assertFalse(radar.read(img014)["found"],
                         "211039_fsm_014_Loot 不得误检雷达箭头")

    # ------------------------------------------- ② 低头脚印伺服 + 三条出口回正
    def test_chest_native_pitch_down_footprint_servo_and_restore_all_exits(self):
        c, ctx = self._prep_chest_native()
        self.assertEqual(c.phase, CHEST_NATIVE)
        self.assertAlmostEqual(c._chest_native_pitch_deg, 26.0)
        self.assertAlmostEqual(self._pitches(ctx)[-1], 26.0)

        # dx_norm=0.85 > 0.65：只转向（0.85×22=18.7°），绝不前移撞门框。
        n0 = len(ctx.motion.events)
        p = types.SimpleNamespace(
            footprints={"found": True, "dx_norm": 0.85}, door=None)
        c._tick_chest_native(ctx, 100.5, self._act, {"motion": True}, p)
        ev = ctx.motion.events[n0:]
        turns = [e[1] for e in ev if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1, ev)
        self.assertAlmostEqual(turns[0], 18.7)
        self.assertEqual([e for e in ev if e[0] == "move"], [],
                         "大偏差只转向，不得前移")

        # dx_norm=0.25 <= 0.65：转向（5.5°）+ 慢步前移 w。
        n1 = len(ctx.motion.events)
        p = types.SimpleNamespace(
            footprints={"found": True, "dx_norm": 0.25}, door=None)
        c._tick_chest_native(ctx, 100.6, self._act, {"motion": True}, p)
        ev = ctx.motion.events[n1:]
        turns = [e[1] for e in ev if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1, ev)
        self.assertAlmostEqual(turns[0], 5.5)
        self.assertIn(("move", 1, 0, False), ev, "小偏差应慢步前移 w")

        # 视野无脚印：原地寻链 +40°，扫满 max_scans 后宽限到期 → 抬头回正 + Q_START。
        c.chest_native_signal_grace_sec = 0.5
        p = types.SimpleNamespace(
            footprints={"found": False, "n": 0}, door=None)
        now = 101.0
        for _ in range(c.chest_native_footprint_max_scans):
            c._tick_chest_native(ctx, now, self._act, {"motion": True}, p)
            now += 1.0
        scans = [e[1] for e in ctx.motion.events
                 if e[0] == "turn_deg" and abs(e[1] - 40.0) < 1e-6]
        self.assertEqual(len(scans), c.chest_native_footprint_max_scans)
        self.assertEqual(c._chest_native_scans,
                         c.chest_native_footprint_max_scans)
        c._tick_chest_native(ctx, now, self._act, {"motion": True}, p)
        now += 1.0
        c._tick_chest_native(ctx, now, self._act, {"motion": True}, p)
        self.assertEqual(c.phase, Q_START, "宽限到期应就地 Q_START")
        self.assertAlmostEqual(self._pitches(ctx)[-1], -26.0)
        self.assertEqual(c._chest_native_pitch_deg, 0.0)

        # 出口 a：F 徽章交 Loot。
        c2, ctx2 = self._prep_chest_native()
        ctx2._badge = {"found": True, "center": (960.0, 540.0), "score": 0.9}
        c2._tick_chest_native(ctx2, 100.2, self._act, {"motion": True},
                              types.SimpleNamespace(door=None))
        self.assertEqual(c2.phase, Q_LOOT)
        self.assertAlmostEqual(self._pitches(ctx2)[-1], -26.0)
        self.assertEqual(c2._chest_native_pitch_deg, 0.0)

        # 出口 b：硬超时 → Q_START。
        c3, ctx3 = self._prep_chest_native(chest_native_timeout_sec=1.0)
        c3._tick_chest_native(ctx3, 102.0, self._act, {"motion": True},
                              types.SimpleNamespace(door=None))
        self.assertEqual(c3.phase, Q_START)
        self.assertAlmostEqual(self._pitches(ctx3)[-1], -26.0)
        self.assertEqual(c3._chest_native_pitch_deg, 0.0)

        # 出口 c：_maybe_fight 遇怪打断（tick 顶部迎战锁）。
        c4, ctx4 = self._prep_chest_native()
        c4.fight_on = True
        c4.fight_cooldown_sec = 0.0
        c4._fight_last_at = 0.0
        c4._sync_actual_map = lambda _ctx: False
        c4._fight_now = lambda *_a, **_k: True
        p4 = types.SimpleNamespace(
            threats={"radius": 60.0, "center": (500.0, 110.0),
                     "bearing_deg": 0.0}, door=None)
        c4.tick(ctx4, 100.3, self._act, percept=p4, ready={"motion": True})
        self.assertAlmostEqual(self._pitches(ctx4)[-1], -26.0)
        self.assertEqual(c4._chest_native_pitch_deg, 0.0)
        self.assertEqual(self._pitches(ctx4).count(-26.0), 1,
                         "同一拍只许回正一次，零净漂移")

    # ------------------------------------------------ ③ D006 关闭走旧眼/箭头
    def test_chest_native_footprint_d006_off_legacy_mode(self):
        c, ctx = self._ctl(chest_native_footprint_enabled=False,
                           chest_native_step_sec=0.01)
        ctx.motion = self._PitchMotion()
        c._target = {"id": "map_chest_fix210532", "kind": "xy",
                     "xy": (486.6, 114.6), "screen_xy": (900, 500)}
        c._close_map = lambda _ctx, _act: True
        c._read_bag_value = lambda *_a, **_k: None
        c._save_live_snap = lambda *_a, **_k: False
        self.assertTrue(c._begin_chest_native(
            ctx, 100.0, {}, self._act, {"motion": True, "nav_map": True}))
        self.assertEqual([e for e in ctx.motion.events if e[0] == "pitch_deg"],
                         [], "D006 关闭不得低头")
        self.assertEqual(c._chest_native_pitch_deg, 0.0)

        n0 = len(ctx.motion.events)
        p = types.SimpleNamespace(
            eye={"found": True, "dx_norm": 0.4}, door=None)
        c._tick_chest_native(ctx, 100.5, self._act, {"motion": True}, p)
        ev = ctx.motion.events[n0:]
        self.assertNotIn("pitch_deg", [e[0] for e in ev])
        turns = [e[1] for e in ev if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1, ev)
        self.assertAlmostEqual(turns[0], 11.2)   # 0.4×28
        self.assertIn(("move", 1, 0, False), ev, "旧 eye 伺服应前移 w")

        # 旧 arrow 兜底：eye 丢失、arrow bearing=0 → cos(0)=1 → 28° + 前移。
        n1 = len(ctx.motion.events)
        p = types.SimpleNamespace(
            eye={"found": False},
            arrow={"found": True, "bearing": 0.0}, door=None)
        c._tick_chest_native(ctx, 100.6, self._act, {"motion": True}, p)
        ev = ctx.motion.events[n1:]
        self.assertEqual([e[1] for e in ev if e[0] == "turn_deg"], [28.0])
        self.assertIn(("move", 1, 0, False), ev)

    # ------------------------------------ ④ 绿3.5 判据/强制退出只认北侧真门洞
    def test_green35_glass_outside_not_inside_and_exit_targets_true_gate(self):
        c, _ctx = self._ctl()
        self.assertFalse(c._in_green35_rect((484.2, 123.5)),
                         "玻璃窗外 (484.2,123.5) 不得判进房中房")
        self.assertTrue(c._in_green35_rect((486.6, 114.6)),
                        "箱点 (486.6,114.6) 应判在房中房内")
        c._green35_force_exit(100.0, "unit")
        self.assertEqual(str(c._target.get("id")), "green35_exit")
        self.assertEqual(tuple(c._target.get("xy")), (522.0, 105.0),
                         "防困退出必须指向唯一正门 (522,105)")
        self.assertEqual(tuple(c._green35_gate()), (522.0, 105.0))

    # ------------------------------------- ⑤ 绿0 进楼预走预转 + 初始雾空图豁免
    def test_green0_indoor_entry_advance_turn_and_initial_foyer_guard(self):
        c, ctx = self._ctl(indoor_entry_forward_sec=0.02)
        c._open_map = lambda *_a, **_k: True
        ctx.entry_just_finished = True
        c.phase = NAV_OPEN
        c._map_open = False
        c.tick(ctx, 100.0, self._act, ready={"motion": True})
        self.assertIn(("move", 1, 0, False), ctx.motion.events,
                      "进楼首拍应 W 前出迷雾")
        self.assertIn(("turn_deg", 90.0), ctx.motion.events,
                      "进楼首拍应右转 +90° 面东")
        self.assertFalse(ctx.entry_just_finished)
        self.assertTrue(c._indoor_entry_advance_done)
        self.assertEqual(c.phase, NAV_OPEN, "预走预转当拍不继续开图")
        n0 = len(ctx.motion.events)
        c.tick(ctx, 101.0, self._act, ready={"motion": True})
        self.assertEqual(c.phase, NAV_OPEN_WAIT)
        self.assertEqual([e for e in ctx.motion.events[n0:]
                          if e[0] in ("move", "turn_deg")], [],
                         "下拍正常开图，绝不再重复前走/预转")

        # 初始雾空图豁免：刚预走预转 + 尚未走目标，room_sum=0/floor=0.0076 不算空。
        c._indoor_entry_advance_done = True
        c._visited = []
        c._fullview_texture_stats = lambda _ctx: {
            "room_sum": 0.0, "floor_ratio": 0.0076}
        empty, _stats = c._fullview_is_empty(ctx)
        self.assertFalse(empty, "绿0 初始大厅雾 0.0076 不得判空图重开")
        c._fullview_texture_stats = lambda _ctx: {
            "room_sum": 0.0, "floor_ratio": 0.002}
        empty, _stats = c._fullview_is_empty(ctx)
        self.assertTrue(empty, "真空白 floor_ratio=0.002 仍须判空")
        # 一旦走过目标（_visited 非空），0.0076 也回到旧阈值判空。
        c._visited = [(100.0, 100.0)]
        c._fullview_texture_stats = lambda _ctx: {
            "room_sum": 0.0, "floor_ratio": 0.0076}
        empty, _stats = c._fullview_is_empty(ctx)
        self.assertTrue(empty)

        # 中途接管（entry_just_finished=False）零预走零预转。
        c2, ctx2 = self._ctl(indoor_entry_forward_sec=0.02)
        c2._open_map = lambda *_a, **_k: True
        ctx2.entry_just_finished = False
        c2.phase = NAV_OPEN
        c2._map_open = False
        c2.tick(ctx2, 100.0, self._act, ready={"motion": True})
        self.assertEqual([e for e in ctx2.motion.events
                          if e[0] in ("move", "turn_deg")], [])
        self.assertFalse(c2._indoor_entry_advance_done)

        # D006 关闭（indoor_entry_advance_enabled=False）同样零预走零预转。
        c3, ctx3 = self._ctl(indoor_entry_forward_sec=0.02,
                             indoor_entry_advance_enabled=False)
        c3._open_map = lambda *_a, **_k: True
        ctx3.entry_just_finished = True
        c3.phase = NAV_OPEN
        c3._map_open = False
        c3.tick(ctx3, 100.0, self._act, ready={"motion": True})
        self.assertEqual([e for e in ctx3.motion.events
                          if e[0] in ("move", "turn_deg")], [])
        self.assertFalse(c3._indoor_entry_advance_done)
        self.assertTrue(ctx3.entry_just_finished, "D006 关闭不得消费进楼标记")


class SpeedupPack233036Tests(unittest.TestCase):
    """2026-12-04 Step6 提速包 ①/②/③ 回归（D006 回退逐项钉住）。

    ① 按键口径判走路/奔跑 + 奔跑拍整体重置速度窗 + 证据过期作废；
    ② 直道共线 LOS 前瞻长步长，拐点/遮挡/LOS 异常 fail-closed 减速；
    ③ 出口门扫视耗尽短宽限重试、按 F 后快读环、室外返程巡航步长。
    """

    VEC = {"w": (0.0, -24.0), "s": (0.0, 24.0),
           "a": (-24.0, 0.0), "d": (24.0, 0.0)}

    def _ctl(self, *, nav=None, reader=None, panel=None, landmark=None, **cfg):
        ctx = FakeCtx()
        base = dict(settle_sec=0.0, open_wait_sec=0.0, fullview_wait_sec=0.0,
                    view_retry_gap_sec=0.0, step_sec=1.05,
                    step_slowdown_px=48.0, step_min_sec=0.28,
                    exit_door_timeout_sec=25.0, exit_door_wait_sec=2.0,
                    exit_door_max_retries=2,
                    exit_door_wall_xy=(292.0, 575.0),
                    exit_door_approach_steps=8, exit_door_approach_sec=0.35,
                    exit_door_fast_door_read=True,
                    exit_door_ocr_interval_sec=6.0,
                    exit_outdoor_waypoints_base=(
                        (1270, 508), (1130, 508), (1050, 508),
                        (940, 508), (740, 508), (660, 508)),
                    exit_outdoor_arrive_px=28.0, exit_outdoor_max_steps=80,
                    exit_outdoor_max_sec=90.0,
                    exit_outdoor_room_x_max=900.0,
                    exit_outdoor_gone_confirm=2,
                    exit_outdoor_step_sec=1.2,
                    exit_outdoor_near_step_sec=0.6)
        base.update(cfg)
        nav = nav or FakeNavigator()
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(),
            map_reader=reader or FakeMapReader(found=True, center=(1270, 508)),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True,
            landmark_reader=landmark or FakeLandmarkReader(),
            panel_reader=panel or FakePanelReader(False),
            clock=lambda: 100.0, log=ctx.log)
        c._last_obs = {"ok": True, "x": 304.0, "y": 568.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        return c, ctx

    def _door_ctl(self, **cfg):
        nav = FakeNavigator()
        nav.walker = VecWalker((0.0, -24.0), (24.0, 0.0))
        c, ctx = self._ctl(nav=nav, **cfg)
        c._begin_exit_door(100.0)
        c.phase = EXIT_DOOR
        return c, ctx

    @staticmethod
    def _act(holds=None):
        holds = holds if holds is not None else []

        def act(ctx_, label, ready, fn=None, *args, **kwargs):
            if fn is _hold_keys:
                holds.append((label, list(args[1]), float(args[2])))
            elif fn is not None:
                fn(*args, **kwargs)
            return True

        return act

    @staticmethod
    def _obs(x, y=400.0):
        return {"ok": True, "x": float(x), "y": float(y), "scale": 1.0,
                "player_screen": (960.0, 540.0)}

    @staticmethod
    def _look_nav(waypoints, goal_xy=None, los=True, wp_idx=0):
        nav = types.SimpleNamespace()
        nav.waypoints = list(waypoints)
        nav.wp_idx = int(wp_idx)
        nav.goal_xy = goal_xy
        nav.graph = types.SimpleNamespace(
            line_of_sight=(los if callable(los) else (lambda *a, **k: bool(los))))
        return nav

    def _run_door_to_sweep_end(self, c, ctx, act, t0=100.0):
        for i in range(8):
            c._tick_exit_door(ctx, t0 + 0.1 + i * 0.1, act,
                              {"motion": True, "interact": True}, None)
        t = t0 + 0.8
        for _ in range(8):
            t += 0.5
            c._tick_exit_door(ctx, t, act,
                              {"motion": True, "interact": True}, None)
        return t

    def test_hold_sec_speed_distinguishes_run_vs_walk_and_ignores_stall_and_short_step(
            self):
        c, ctx = self._ctl(move_state_use_hold_sec=True, door_stall_px=0.0,
                           move_state_min_hold_sec=0.45,
                           move_state_hold_walk_max_px_s=16.5,
                           move_state_hold_run_min_px_s=20.0,
                           run_state_window=3)
        c._prev_obs_xy, c._prev_obs_at = (100.0, 400.0), 10.0
        # 233036 L561 实况：hold=0.68s 位移 18.9px（27.8px/s），墙钟 dt=1.41s 只有 13.4px/s。
        c._last_nav_hold_sec = 0.68
        c._observe_motion(ctx, self._obs(118.9), 11.41)
        self.assertEqual(c._move_state, "run")
        self.assertAlmostEqual(c._run_speeds[0], 18.9 / 0.68, places=3)
        # 撞门 dist=0.0：不污染速度窗，但 _stall_count 照常递增。
        c._last_nav_hold_sec = 1.05
        c._observe_motion(ctx, self._obs(118.9), 12.46)
        self.assertEqual(c._stall_count, 1)
        self.assertEqual(len(c._run_speeds), 1)
        self.assertAlmostEqual(c._run_speeds[0], 18.9 / 0.68, places=3)
        # 0.28s 短碎步（<0.45s）：即使 4px/0.28s=14.3px/s 属低速，也不进入速度窗。
        c._last_nav_hold_sec = 0.28
        c._observe_motion(ctx, self._obs(122.9), 12.74)
        self.assertEqual(len(c._run_speeds), 1)
        self.assertEqual(c._move_state, "run")
        # D006 回退：同一实况按旧墙钟 dt 口径只会算 13.4px/s → 误判走路。
        c2, ctx2 = self._ctl(move_state_use_hold_sec=False, door_stall_px=0.0)
        c2._prev_obs_xy, c2._prev_obs_at = (100.0, 400.0), 10.0
        c2._observe_motion(ctx2, self._obs(118.9), 11.41)
        self.assertEqual(c2._move_state, "walk")

    def test_single_run_step_invalidates_old_walk_window_immediately(self):
        c, ctx = self._ctl(move_state_use_hold_sec=True, run_state_window=3,
                           run_retry_enabled=True)
        c._prev_obs_xy, c._prev_obs_at = (300.0, 400.0), 10.0
        for i, x in enumerate((313.0, 326.0, 339.0)):
            c._last_nav_hold_sec = 1.0
            c._observe_motion(ctx, self._obs(x), 11.0 + i)
        self.assertEqual(c._stable_move_state, "walk")
        self.assertIsNotNone(c._run_walk_since)
        self.assertIsNotNone(c._run_walk_last_at)
        # 1 拍明确奔跑（25.0px/s）：旧走路窗整体作废，不被 [13,13,25] 中位 13 反写。
        c._last_nav_hold_sec = 1.0
        c._observe_motion(ctx, self._obs(364.0), 14.0)
        self.assertIsNone(c._run_walk_since)
        self.assertIsNone(c._run_walk_last_at)
        self.assertEqual(c._run_speeds, [25.0])
        # 关图补右键：证据已作废 → 绝不发 right_click。
        c.phase = NAV_WALK
        c._map_open = False
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        self.assertFalse(c._maybe_refresh_run(ctx, 15.5, self._act(),
                                              {"motion": True}))
        self.assertNotIn(("right_click",), ctx.inp.events)

    def test_real_walk_refreshes_run_when_fresh_and_blocks_stale_or_exit_phase(self):
        def walk_ctl(**kw):
            cfg = dict(run_retry_max_stale_sec=6.0)
            cfg.update(kw)
            c, ctx = self._ctl(move_state_use_hold_sec=True,
                               run_state_window=3, run_retry_enabled=True,
                               run_retry_after_walk_sec=2.5,
                               run_retry_cd_sec=0.0,
                               run_retry_phase_guard=True, **cfg)
            c._prev_obs_xy, c._prev_obs_at = (300.0, 400.0), 10.0
            for i, x in enumerate((313.5, 327.0, 340.5)):
                c._last_nav_hold_sec = 1.0
                c._observe_motion(ctx, self._obs(x), 11.0 + i)
            c.phase = NAV_WALK
            c._map_open = False
            return c, ctx

        # 3 拍有效走路（13.5px/s）持续 ≥2.5s 且证据新鲜（≤6.0s）→ 正常补 1 次右键。
        c, ctx = walk_ctl()
        self.assertTrue(c._maybe_refresh_run(ctx, 16.0, self._act(),
                                             {"motion": True}))
        self.assertEqual([e for e in ctx.inp.events if e[0] == "right_click"],
                         [("right_click",)])
        # 过期证据（>run_retry_max_stale_sec=6.0）：自动清零窗且不发右键。
        c2, ctx2 = walk_ctl()
        self.assertFalse(c2._maybe_refresh_run(ctx2, 23.5, self._act(),
                                               {"motion": True}))
        self.assertIsNone(c2._run_walk_since)
        self.assertIsNone(c2._run_walk_last_at)
        self.assertEqual(c2._run_speeds, [])
        self.assertNotIn(("right_click",), ctx2.inp.events)
        # 出口/宝箱原生/脱困相位：run_retry_phase_guard=True 一律拦截。
        for phase in (EXIT_DOOR, CHEST_NATIVE, STUCK_3D_ESCAPE):
            c3, ctx3 = walk_ctl()
            c3.phase = phase
            self.assertFalse(c3._maybe_refresh_run(ctx3, 16.0, self._act(),
                                                   {"motion": True}))
            self.assertNotIn(("right_click",), ctx3.inp.events)
        # D006 run_retry_max_stale_sec=0.0：不拦过期证据（旧行为）。
        c4, ctx4 = walk_ctl(run_retry_max_stale_sec=0.0)
        self.assertTrue(c4._maybe_refresh_run(ctx4, 23.5, self._act(),
                                              {"motion": True}))
        self.assertIn(("right_click",), ctx4.inp.events)

    def test_map_open_close_clears_obs_baseline_prevents_cross_gap_false_slow(self):
        c, ctx = self._ctl(move_state_use_hold_sec=True)
        act = lambda *_a, **_kw: True
        c._prev_obs_xy, c._prev_obs_at = (1200.0, 508.0), 10.0
        c._last_nav_hold_sec = 1.0
        self.assertTrue(c._close_map(ctx, act))
        self.assertIsNone(c._prev_obs_xy)
        self.assertIsNone(c._prev_obs_at)
        self.assertEqual(c._last_nav_hold_sec, 0.0)
        self.assertTrue(c._open_map(ctx, act, {"nav_map": True}))
        self.assertIsNone(c._prev_obs_xy)
        self.assertIsNone(c._prev_obs_at)
        self.assertEqual(c._last_nav_hold_sec, 0.0)
        # 跨 7.73s 重开图首拍：只重建基线，不写 10px/7.73s=1.3px/s 的假低速。
        c._observe_motion(ctx, self._obs(1210.0, y=508.0), 17.73)
        self.assertEqual(c._run_speeds, [])
        self.assertIsNone(c._run_walk_since)
        self.assertEqual(c._prev_obs_xy, (1210.0, 508.0))
        # 反证旧口径：不清基线时同一数据确实会算 1.29px/s 污染走路窗。
        c2, ctx2 = self._ctl(move_state_use_hold_sec=False)
        c2._prev_obs_xy, c2._prev_obs_at = (1200.0, 508.0), 10.0
        c2._observe_motion(ctx2, self._obs(1210.0, y=508.0), 17.73)
        self.assertAlmostEqual(c2._run_speeds[0], 10.0 / 7.73, places=3)

    def test_adaptive_step_straight_lookahead_and_corner_los_guards(self):
        c, _ctx = self._ctl()
        c._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        res = {"status": "navigating"}
        # 共线 4 路点（间距 26.7px、0° 转角、LOS True）：直道一次走 straight_step_sec。
        straight = [(26.7, 400.0), (53.4, 400.0), (80.1, 400.0),
                    (106.8, 400.0)]
        c._navigator = self._look_nav(straight, goal_xy=(120.0, 400.0))
        self.assertAlmostEqual(c._adaptive_step_sec(res), 1.35, places=3)
        # straight_step_sec=0.0：同直道回常规 step_sec，不减速到 0.28s。
        c2, _ctx2 = self._ctl(straight_step_sec=0.0)
        c2._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        c2._navigator = self._look_nav(straight, goal_xy=(120.0, 400.0))
        self.assertAlmostEqual(c2._adaptive_step_sec(res), 1.05, places=3)
        # 前方 30px 遇 60° 拐角：停在拐点按距减速（<step_sec）。
        c3, _ctx3 = self._ctl()
        c3._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        c3._navigator = self._look_nav([(30.0, 400.0), (45.0, 426.0)])
        self.assertLess(c3._adaptive_step_sec(res), 1.05)
        # LOS 返回 False：同样停在当前路点减速。
        c4, _ctx4 = self._ctl()
        c4._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        c4._navigator = self._look_nav([(30.0, 400.0), (60.0, 400.0)],
                                       los=False)
        self.assertLess(c4._adaptive_step_sec(res), 1.05)
        # LOS 抛 RuntimeError → fail-closed 减速（绝不盲目加速穿墙）。
        c5, _ctx5 = self._ctl()
        c5._last_obs = {"ok": True, "x": 0.0, "y": 400.0}

        def _boom(_a, _b, **_kw):
            raise RuntimeError("los boom")

        c5._navigator = self._look_nav([(30.0, 400.0), (60.0, 400.0)],
                                       los=_boom)
        self.assertLess(c5._adaptive_step_sec(res), 1.05)
        # 距终点仅 24px：按比例减速。
        c6, _ctx6 = self._ctl()
        c6._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        c6._navigator = self._look_nav([], goal_xy=(24.0, 400.0))
        self.assertLess(c6._adaptive_step_sec(res), 1.05)
        # D006 adaptive_step_straight_lookahead_enabled=False：26.7px 处恢复旧减速。
        c7, _ctx7 = self._ctl(adaptive_step_straight_lookahead_enabled=False)
        c7._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        c7._navigator = self._look_nav(straight, goal_xy=(120.0, 400.0))
        self.assertAlmostEqual(c7._adaptive_step_sec(res), 0.584, places=2)

    def test_adaptive_step_los_typeerror_falls_back_and_stays_fail_closed(self):
        c, _ctx = self._ctl()
        c._last_obs = {"ok": True, "x": 0.0, "y": 400.0}
        straight = [(26.7, 400.0), (53.4, 400.0), (80.1, 400.0),
                    (106.8, 400.0)]
        calls = []

        def old_los(a, b):
            calls.append((a, b))
            return True

        c._navigator = self._look_nav(straight, goal_xy=(120.0, 400.0),
                                      los=old_los)
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "navigating"}),
                               1.35, places=3)
        self.assertGreaterEqual(len(calls), 1, "TypeError 后必须回退无关键字调用")
        # 回退仍失败（双参数签名内部再抛 TypeError）→ fail-closed 停在当前路点。
        c2, _ctx2 = self._ctl()
        c2._last_obs = {"ok": True, "x": 0.0, "y": 400.0}

        def bad_los(_a, _b):
            raise TypeError("boom")

        c2._navigator = self._look_nav([(26.7, 400.0)], los=bad_los)
        self.assertLess(c2._adaptive_step_sec({"status": "navigating"}), 1.05)

    def test_exit_door_retries_after_sweep_exhausted_without_waiting_25s(self):
        holds = []
        act = self._act(holds)
        c, ctx = self._door_ctl()
        last = self._run_door_to_sweep_end(c, ctx, act)
        self.assertEqual(len(holds), 8, "先走满 8 步南向贴门逼近")
        self.assertEqual(c._exit_door_swept, 8)
        self.assertEqual(c._exit_door_retries, 0)
        self.assertEqual(c.phase, EXIT_DOOR)
        self.assertAlmostEqual(c._exit_door_sweep_done_at, last)
        # 第 8 拍后先留一拍：末帧若见门提示，立刻按 F（不被重试抢跑）。
        ctx._door = {"present": True, "kind": "gate", "active": False}
        c._tick_exit_door(ctx, last + 0.1, act,
                          {"motion": True, "interact": True}, None)
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        # 无提示且过 0.5s 宽限：立即 _exit_indoor_retry 切 NAV_OPEN，不再干等 25s。
        c2, ctx2 = self._door_ctl()
        self._run_door_to_sweep_end(c2, ctx2, self._act())
        c2._tick_exit_door(ctx2, last + 0.5, self._act(),
                           {"motion": True, "interact": True}, None)
        self.assertEqual(c2._exit_door_retries, 1)
        self.assertEqual(c2.phase, NAV_OPEN)
        self.assertTrue(c2._need_goal)
        # D006 exit_door_retry_after_sweep_enabled=False：停在 EXIT_DOOR 直到 25s 超时。
        c3, ctx3 = self._door_ctl(exit_door_retry_after_sweep_enabled=False)
        self._run_door_to_sweep_end(c3, ctx3, self._act())
        c3._tick_exit_door(ctx3, last + 0.5, self._act(),
                           {"motion": True}, None)
        self.assertEqual(c3._exit_door_retries, 0)
        self.assertEqual(c3.phase, EXIT_DOOR)
        c3._tick_exit_door(ctx3, 120.0, self._act(), {"motion": True}, None)
        self.assertEqual(c3.phase, EXIT_DOOR)
        c3._tick_exit_door(ctx3, 125.1, self._act(), {"motion": True}, None)
        self.assertEqual(c3._exit_door_retries, 1)
        self.assertEqual(c3.phase, NAV_OPEN)

    def test_exit_door_fast_ring_poll_skips_ocr_while_waiting_ring_and_d006(self):
        c, ctx = self._door_ctl()
        c._exit_door_pressed = True
        c._exit_door_press_at = 100.0
        c._exit_door_ocr_at = 100.0
        p = CountingPercept(door={"active": True})
        act = self._act()
        c._tick_exit_door(ctx, 100.2, act, {"motion": True}, p)
        self.assertEqual((p.submit_reads, p.settle_reads), (0, 0),
                         "未满 6s 复查间隔：快读环绝不跑 submit/settle 全屏 OCR")
        self.assertTrue(c._exit_door_ring_seen)
        p._door = {"active": False}
        c._tick_exit_door(ctx, 100.4, act, {"motion": True}, p)
        self.assertEqual((p.submit_reads, p.settle_reads), (0, 0))
        self.assertEqual(c.phase, EXIT_OUTDOOR_CONFIRM)
        # D006 exit_door_fast_ring_poll_enabled=False：按 F 后每拍恢复 submit/settle。
        c2, ctx2 = self._door_ctl(exit_door_fast_ring_poll_enabled=False)
        c2._exit_door_pressed = True
        c2._exit_door_press_at = 100.0
        c2._exit_door_ocr_at = 100.0
        p2 = CountingPercept(door={"active": True})
        c2._tick_exit_door(ctx2, 100.2, self._act(), {"motion": True}, p2)
        self.assertEqual((p2.submit_reads, p2.settle_reads), (1, 1))
        self.assertTrue(c2._exit_door_ring_seen)

    def test_exit_outdoor_walk_uses_cruise_step_and_slows_near_room_or_dy(self):
        reader = FakeMapReader(found=True, center=(1270, 508), player_on=True)
        holds = []
        act = self._act(holds)
        c, ctx = self._ctl(reader=reader)
        c._begin_exit_outdoor_walk(100.0, {"center": (1270.0, 508.0)})
        c.phase = EXIT_OUTDOOR_WALK
        # 标定两拍固定 0.6s（提速③不动标定）。
        c._tick_exit_outdoor_walk(ctx, 100.1, act, {"motion": True}, None)
        c._tick_exit_outdoor_walk(ctx, 100.2, act, {"motion": True}, None)
        self.assertEqual([h[2] for h in holds], [0.6, 0.6])
        self.assertIn("标定 W 0.6s", holds[0][0])
        self.assertIn("标定 D 0.6s", holds[1][0])
        c._tick_exit_outdoor_walk(ctx, 100.3, act, {"motion": True}, None)
        self.assertEqual(c._exit_calib_stage, 3)
        # 室外开阔直道：巡航 1.2s。
        reader.center = (1200, 508)
        c._tick_exit_outdoor_walk(ctx, 100.4, act, {"motion": True}, None)
        self.assertAlmostEqual(holds[-1][2], 1.2)
        # 左侧近门区 x<=900：回精细 0.6s。
        reader.center = (860, 508)
        c._tick_exit_outdoor_walk(ctx, 100.5, act, {"motion": True}, None)
        self.assertAlmostEqual(holds[-1][2], 0.6)
        # 大幅 y 偏离 |dy|=32>=24：同样回 0.6s。
        reader.center = (1200, 540)
        c._tick_exit_outdoor_walk(ctx, 100.6, act, {"motion": True}, None)
        self.assertAlmostEqual(holds[-1][2], 0.6)
        # D006 exit_outdoor_step_sec=0.6：开阔直道也恢复旧碎步。
        reader2 = FakeMapReader(found=True, center=(1200, 508), player_on=True)
        holds2 = []
        act2 = self._act(holds2)
        c2, ctx2 = self._ctl(reader=reader2, exit_outdoor_step_sec=0.6,
                             exit_outdoor_near_step_sec=0.6)
        c2._begin_exit_outdoor_walk(100.0, {"center": (1270.0, 508.0)})
        c2.phase = EXIT_OUTDOOR_WALK
        for t in (100.1, 100.2, 100.3, 100.4):
            c2._tick_exit_outdoor_walk(ctx2, t, act2, {"motion": True}, None)
        self.assertAlmostEqual(holds2[-1][2], 0.6)


class Fix104517DebridgeNudgeAndRunIconTests(unittest.TestCase):
    """104517 金盘桥接脱盲 / 跑步图标闸 / 脱盲小步 专项回归（D006 钉住）。"""

    def _ctl(self, *, close_ok=True, run_icon_reader=None, **cfg):
        ctx = FakeCtx()
        base = dict(settle_sec=0.0, open_wait_sec=0.0, fullview_wait_sec=0.0,
                    view_retry_gap_sec=0.0, step_sec=1.05,
                    run_retry_enabled=True, run_retry_after_walk_sec=2.5,
                    run_retry_cd_sec=2.0, run_retry_max_stale_sec=6.0,
                    run_retry_phase_guard=True, run_icon_guard_enabled=True,
                    locate_fail_nudge_enabled=True, locate_fail_nudge_after=2,
                    locate_fail_nudge_sec=0.45, locate_fallback_sec=0.0)
        base.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(),
            map_reader=FakeMapReader(found=True, center=(1270, 508)),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: bool(close_ok),
            landmark_reader=FakeLandmarkReader(),
            panel_reader=FakePanelReader(False),
            run_icon_reader=run_icon_reader,
            clock=lambda: 100.0, log=ctx.log)
        c._last_obs = {"ok": True, "x": 304.0, "y": 568.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        return c, ctx

    @staticmethod
    def _rec_act(labels, clicks):
        def act(ctx_, label, ready, fn=None, *a, **kw):
            labels.append(label)
            if fn is not None:
                fn(*a, **kw)
                if getattr(fn, "__name__", "") == "right_click":
                    clicks.append(label)
            return True

        return act

    @staticmethod
    def _hold_act(records):
        def act(ctx_, label, ready, fn=None, *a, **kw):
            if fn is _hold_keys:
                records.append((label, list(a[1]), float(a[2])))
            elif fn is not None:
                fn(*a, **kw)
            return True

        return act

    @staticmethod
    def _run_nav_walk(c, ctx, labels, clicks, now):
        c.phase = NAV_WALK
        c._map_open = False
        c._need_goal = False
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        return c._maybe_refresh_run(ctx, now,
                                   Fix104517DebridgeNudgeAndRunIconTests._rec_act(
                                       labels, clicks), {"motion": True})

    def test_map_reader_debridge_recovers_player_bridged_to_yellow_door_line(self):
        import numpy as np
        from core.hud import MapReader

        img = np.zeros((1080, 1920, 3), np.uint8)
        gold = (20, 180, 230)
        img[300:316, 900:911] = gold          # 11×16 玩家金盘
        img[316:325, 904:906] = gold          # 下方紧贴 2×9 细黄门线 → 总高 25
        reader = MapReader(bank=object())
        band, player = reader.view_player(img)
        self.assertEqual(band, "fullview")
        self.assertEqual(player["center"], (905, 308))
        self.assertEqual(player["box"], (900, 300, 911, 316))
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_player_debridge_enabled": False}):
            band2, player2 = reader.view_player(img)
        self.assertEqual((band2, player2), (None, None))

    def test_run_icon_reader_on_real_and_synthetic_frames(self):
        import cv2
        import numpy as np
        from core.hud import RunIconReader

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cases = [
            ("logs/live_snaps_20261203_233036/234019_052_exit_door.jpg", True),
            ("logs/live_snaps_20261204_104517/104841_008_q_empty.jpg", True),
            ("logs/live_snaps_20261203_233036/233554_fsm_013_Loot.jpg", False),
            ("logs/live_snaps_20261204_104517/110239_fsm_034_EntryNode.jpg", False),
            ("logs/live_snaps_20261204_104517/105636_060_tick_FALLBACK_COOLDOWN.jpg", None),
            ("logs/live_snaps_20261203_233036/233037_fsm_001_Prepare.jpg", None),
        ]
        reader = RunIconReader()
        for rel, expected in cases:
            path = os.path.join(root, rel)
            if not os.path.exists(path):
                continue
            img = cv2.imread(path, cv2.IMREAD_COLOR)
            self.assertIsNotNone(img, rel)
            res = reader.read(img)
            if expected is None:
                self.assertIs(res.get("present"), False, rel)
            else:
                self.assertIs(res.get("present"), True, rel)
                self.assertIs(res.get("running"), expected, rel)
        # 不依赖外存也必跑：全白帧 / None 帧一律 present=False。
        self.assertIs(reader.read(np.full((1080, 1920, 3), 255, np.uint8)).get("present"),
                      False)
        self.assertIs(reader.read(None).get("present"), False)

    def test_maybe_refresh_run_icon_guard_blocks_yellow_triggers_blue_and_no_log_spam(self):
        class _Reader:
            def __init__(self, running):
                self.running = running
                self.calls = 0

            def read(self, _frame):
                self.calls += 1
                return {"present": True, "running": self.running}

        c, ctx = self._ctl(run_icon_reader=_Reader(True))
        c._run_walk_since = 10.0
        c._run_walk_last_at = 10.0
        c._run_speeds = [13.0]
        labels, clicks = [], []
        logs0 = len(ctx.logs)
        self.assertFalse(self._run_nav_walk(c, ctx, labels, clicks, 12.0))
        self.assertEqual(len(ctx.logs), logs0 + 1)
        self.assertIn("拦截补右键防反切", ctx.logs[-1])
        self.assertIsNone(c._run_walk_since)
        self.assertIsNone(c._run_walk_last_at)
        self.assertEqual(c._run_speeds, [])
        self.assertEqual(clicks, [])
        self.assertEqual(ctx.inp.events, [])

        # 常态奔跑（无走路证据）25Hz 连拍：0 日志、0 右键。
        c2, ctx2 = self._ctl(run_icon_reader=_Reader(True))
        labels2, clicks2 = [], []
        logs2 = len(ctx2.logs)
        for t in (12.0, 12.04, 12.08):
            self.assertFalse(self._run_nav_walk(c2, ctx2, labels2, clicks2, t))
        self.assertEqual(len(ctx2.logs), logs2)
        self.assertEqual(clicks2, [])
        self.assertEqual(ctx2.inp.events, [])

        # 灰蓝走路中：不等速度窗直接补 1 次右键；冷却期内不重复读图标/不刷日志。
        c3, ctx3 = self._ctl(run_icon_reader=_Reader(False))
        labels3, clicks3 = [], []
        logs3 = len(ctx3.logs)
        self.assertTrue(self._run_nav_walk(c3, ctx3, labels3, clicks3, 12.0))
        self.assertEqual(len(clicks3), 1)
        self.assertEqual(labels3[-1],
                         "[GlobalRoute] 左下角跑步图标=灰蓝(走路中) → 补右键切奔跑")
        self.assertEqual(c3._run_retry_at, 14.0)
        self.assertEqual(c3._run_icon_reader.calls, 1)
        self.assertFalse(self._run_nav_walk(c3, ctx3, labels3, clicks3, 12.04))
        self.assertEqual(c3._run_icon_reader.calls, 1)
        self.assertEqual(len(ctx3.logs), logs3 + 1)

        # D006：图标闸关 → 不读图标，旧速度逻辑照发右键。
        c4, ctx4 = self._ctl(run_icon_guard_enabled=False,
                             run_icon_reader=_Reader(True))
        c4._run_walk_since = 10.0
        c4._run_walk_last_at = 11.0
        c4._run_speeds = [13.0]
        labels4, clicks4 = [], []
        self.assertTrue(self._run_nav_walk(c4, ctx4, labels4, clicks4, 14.0))
        self.assertEqual(len(clicks4), 1)
        self.assertIn("走路稳定", labels4[-1])
        self.assertEqual(c4._run_icon_reader.calls, 0)

    def test_fallback_cooldown_nudge_breaks_locate_fail_loop_and_rotates_keys(self):
        c, ctx = self._ctl(locate_fail_nudge_enabled=True,
                           locate_fail_nudge_after=2,
                           locate_fail_nudge_sec=0.45,
                           locate_fallback_sec=0.0)
        records = []
        act = self._hold_act(records)

        def run(c_, ctx_, now, streak):
            c_._map_open = True
            c_.phase = FALLBACK_COOLDOWN
            c_._fallback_until = now
            c_._locate_cooldown_streak = streak
            return c_._tick_impl(ctx_, now, act, ready={"motion": True})

        self.assertTrue(run(c, ctx, 100.0, 2)[0])
        self.assertEqual(records,
                         [("全局路线：连续定位失败脱盲小步 w 0.45s", ["w"], 0.45)])
        self.assertFalse(c._map_open)
        self.assertTrue(run(c, ctx, 101.0, 3)[0])
        self.assertEqual(records[-1][1], ["d"])
        self.assertEqual(records[-1][2], 0.45)

        # 定位成功一次 → streak 清零。
        c2, ctx2 = self._ctl(locate_fail_nudge_enabled=True,
                             locate_fail_nudge_after=2,
                             locate_fail_nudge_sec=0.45)
        c2._map_open = False
        c2.phase = NAV_WALK
        c2._need_goal = False
        c2._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c2._locate_cooldown_streak = 2
        c2._locate = lambda _ctx: {"ok": True, "x": 300.0, "y": 400.0,
                                   "scale": 1.0, "player_screen": (960.0, 540.0)}
        c2._maybe_refresh_run = lambda *_a, **_kw: None

        class _StopAfterLocate(Exception):
            pass

        def _stop(*_a, **_kw):
            raise _StopAfterLocate

        c2._observe_motion = _stop
        with self.assertRaises(_StopAfterLocate):
            c2._tick_impl(ctx2, 100.0, act, ready={"motion": True})
        self.assertEqual(c2._locate_cooldown_streak, 0)

        # D006：locate_fail_nudge_enabled=False 不发脱盲小步。
        c3, ctx3 = self._ctl(locate_fail_nudge_enabled=False,
                             locate_fail_nudge_after=2,
                             locate_fail_nudge_sec=0.45,
                             locate_fallback_sec=0.0)
        records3 = []
        act3 = self._hold_act(records3)
        c3._map_open = True
        c3.phase = FALLBACK_COOLDOWN
        c3._fallback_until = 100.0
        c3._locate_cooldown_streak = 2
        self.assertFalse(c3._tick_impl(ctx3, 100.0, act3,
                                       ready={"motion": True})[0])
        self.assertEqual(records3, [])

    def test_fallback_cooldown_nudge_skips_when_close_map_failed(self):
        c, ctx = self._ctl(close_ok=False, locate_fail_nudge_enabled=True,
                           locate_fail_nudge_after=2,
                           locate_fail_nudge_sec=0.45,
                           locate_fallback_sec=0.0)
        records = []
        act = self._hold_act(records)
        c._map_open = True
        c.phase = FALLBACK_COOLDOWN
        c._fallback_until = 100.0
        c._locate_cooldown_streak = 2
        ok, _ = c._tick_impl(ctx, 100.0, act, ready={"motion": True})
        self.assertFalse(ok)
        self.assertEqual(records, [])
        self.assertTrue(c._map_open)


class Fix140751ExitCenterAndSafeboxRetryTests(unittest.TestCase):
    """2026-12-04 fix_140751：出口门中心对齐 + 准备房间封缄柜移步重试（全 D006 可回退）。

    真机 `logs/local_normal_route_20261204_140751.log`：
      ① 红0 出口红毯被 f1_walkable 误判墙，exit 节点偏东 (296,562)，角色在右侧墙角
         x=297..306 提前判到达，贴南墙顶门柱重试 5 轮 1m50s；
      ② 准备房间 x=686 刚过传送门边沿即 blobs=0 关图，离封缄柜浮标差 ~1 步；
         原地转 8×45° 不移步即永久放弃，复核白等 12s，EVAC_HANDOFF 不豁免僵死
         看门狗 → L3「+180°+长距前进」反推出蓝门掉进室外草丛。
    """

    def _ctl(self, *, nav=None, **cfg):
        ctx = FakeCtx()
        nav = nav if nav is not None else FakeNavigator()
        c = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav, open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, clock=lambda: 100.0, log=ctx.log)
        return c, ctx, nav

    def _act(self, holds, pitches=None):
        def act(ctx_, label, ready, fn=None, *args, **kwargs):
            if fn is _hold_keys:
                holds.append((label, list(args[1]), float(args[2])))
            elif fn is not None:
                fn(*args, **kwargs)
            return True
        return act

    def test_exit_goal_center_align_radius_new_wall_and_d006_byte_rollback(self):
        c, ctx, nav = self._ctl()
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._set_goal({"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                     "player_screen": (960.0, 540.0)})
        self.assertEqual(nav.goals[-1][1], (285.0, 560.0),
                         "exit 目标必须改成正对棕色大门的红毯中心")
        self.assertEqual(c._target["id"], "exit", "目标 id 仍是 exit（收口/到达语义不变）")
        self.assertEqual(c._goal_arrive_radius(), 10.0)
        self.assertEqual(c.exit_door_wall_xy, (285.0, 574.0))

        # D006：中心对齐关闭 → 逐字节回退旧 exit 节点字符串与旧 20px 到达带。
        c2, _ctx2, nav2 = self._ctl(exit_door_center_align_enabled=False)
        c2._target = {"id": "exit", "kind": "node", "xy": None}
        c2._set_goal({"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                      "player_screen": (960.0, 540.0)})
        self.assertEqual(nav2.goals[-1][1], "exit")
        self.assertEqual(c2._goal_arrive_radius(), 20.0)
        # D006：到达半径键 0.0 同样退回 exit_arrive_px（即使对齐仍开）。
        c3, _ctx3, _nav3 = self._ctl(exit_door_center_arrive_px=0.0)
        c3._target = {"id": "exit", "kind": "node", "xy": None}
        self.assertEqual(c3._goal_arrive_radius(), 20.0)

    def test_exit_door_steps_stay_south_with_new_wall_center(self):
        c, ctx, nav = self._ctl()
        nav.walker = VecWalker((0.0, -24.0), (24.0, 0.0))
        c._last_obs = {"ok": True, "x": 304.0, "y": 568.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0)}
        c._begin_exit_door(100.0)
        c.phase = EXIT_DOOR
        holds = []
        act = self._act(holds)
        for i in range(8):
            handled, nxt = c._tick_exit_door(
                ctx, 100.1 + i * 0.1, act, {"motion": True, "interact": True}, None)
            self.assertTrue(handled)
            self.assertIsNone(nxt)
        self.assertEqual(len(holds), 8)
        vec = {"w": (0.0, -24.0), "s": (0.0, 24.0),
               "a": (-24.0, 0.0), "d": (24.0, 0.0)}
        for label, keys, sec in holds:
            self.assertIn("南向贴门逼近", label)
            dy = sum(vec[k][1] for k in keys)
            self.assertGreater(dy, 0.0, (label, keys))
            self.assertAlmostEqual(sec, 0.35)

    def test_exit_outdoor_enter_extra_step_after_prep_room_confirmed_and_d006(self):
        c, ctx, _nav = self._ctl(exit_outdoor_gone_confirm=2,
                                 exit_outdoor_enter_extra_sec=0.45)
        c._map_reader = FakeMapReader(found=True, player_on=False)
        c._panel_reader = FakePanelReader(False)
        c._map_open = True
        c._exit_outdoor_t0 = 100.0
        c._exit_outdoor_min_x = 690.0
        c._exit_outdoor_gone = 1
        holds = []
        act = self._act(holds)
        c._tick_exit_outdoor_walk(ctx, 100.5, act, {"motion": True}, None)
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT)
        self.assertTrue(c._prep_room_confirmed)
        self.assertEqual(holds,
                         [("全局路线：进准备房间内推步", ["w"], 0.45)],
                         "关图后必须先顺门内朝向补走 w 再进 Submit 等待")

        # D006：0.0 → 不发内推步（旧行为）。
        c2, ctx2, _nav2 = self._ctl(exit_outdoor_gone_confirm=2,
                                    exit_outdoor_enter_extra_sec=0.0)
        c2._map_reader = FakeMapReader(found=True, player_on=False)
        c2._panel_reader = FakePanelReader(False)
        c2._map_open = True
        c2._exit_outdoor_t0 = 100.0
        c2._exit_outdoor_min_x = 690.0
        c2._exit_outdoor_gone = 1
        holds2 = []
        c2._tick_exit_outdoor_walk(ctx2, 100.5, self._act(holds2),
                                   {"motion": True}, None)
        self.assertEqual(c2.phase, EXIT_SUBMIT_WAIT)
        self.assertEqual(holds2, [])
        # 进入 Submit 等待（含未确认房间的路径）必须清零封缄柜重试轮计数。
        c2._safebox_retries = 2
        c2._begin_exit_submit_wait(ctx2, 200.0)
        self.assertEqual(c2._safebox_retries, 0)
        c2.reset()
        self.assertEqual(c2._safebox_retries, 0, "reset 必须清零重试轮")

    def test_prep_safebox_sweep_exhausted_retries_nudge_pitch_then_press_f(self):
        c, ctx, _nav = self._ctl(exit_prep_safebox_enabled=True,
                                 exit_safebox_sweep_max=8,
                                 exit_safebox_retry_max=2,
                                 exit_safebox_retry_nudge_sec=0.55,
                                 exit_safebox_retry_pitch_deg=-10.0,
                                 exit_safebox_timeout_sec=48.0)
        pitches = []
        ctx.motion.pitch_deg = lambda deg: pitches.append(float(deg))
        c._safebox_probe = lambda _f: {"found": False, "text": None,
                                       "center": None, "pressable": False}
        holds = []
        act = self._act(holds)
        ready = {"motion": True, "interact": True}
        c._safebox_t0 = 100.0
        now = 100.0
        for _ in range(8):
            now += 0.1
            c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_sweeps, 8)
        self.assertFalse(c._prep_safebox_done, "扫满一圈不得直接永久放弃")

        # 第 1 次重试：右前封缄柜方向 w+d 移步 + 轻抬镜头 -10°，扫视计数复位。
        now += 0.1
        c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_retries, 1)
        self.assertEqual(c._safebox_sweeps, 0)
        self.assertEqual(pitches, [-10.0])
        self.assertEqual(holds[-1][1], ["w", "d"])
        self.assertAlmostEqual(holds[-1][2], 0.55)

        # 第 2 次重试：只发室内正前 w（绝不 s 退向身后蓝门），且不再抬镜头。
        for _ in range(8):
            now += 0.1
            c._step_prep_safebox(ctx, now, act, ready)
        now += 0.1
        c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_retries, 2)
        self.assertEqual(c._safebox_sweeps, 0)
        self.assertEqual(pitches, [-10.0])
        self.assertEqual(holds[-1][1], ["w"])
        self.assertNotIn("s", holds[-1][1])

        # 重试期间找到柜：对准（dx≈0 不转）→ 走近 → 局部 F 徽章亮 → 按 F 进 Submit。
        c._safebox_probe = lambda _f: {"found": True, "text": "封柜",
                                       "center": (960.0, 390.0),
                                       "pressable": False}
        now += 0.1
        c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_steps, 1)
        self.assertEqual(holds[-1][1], ["w"])
        c._safebox_probe = lambda _f: {"found": True, "text": "封柜",
                                       "center": (960.0, 390.0),
                                       "pressable": True}
        ctx._submit = {"found": True}
        now += 0.1
        res = c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(res, "Submit")
        self.assertIn(("key_tap", "f"), ctx.inp.events)

    def test_prep_safebox_retries_exhausted_only_then_marks_done(self):
        c, ctx, _nav = self._ctl(exit_prep_safebox_enabled=True,
                                 exit_safebox_sweep_max=8,
                                 exit_safebox_retry_max=2,
                                 exit_safebox_retry_nudge_sec=0.55,
                                 exit_safebox_retry_pitch_deg=-10.0,
                                 exit_safebox_timeout_sec=48.0)
        c._safebox_probe = lambda _f: {"found": False, "text": None,
                                       "center": None, "pressable": False}
        holds = []
        act = self._act(holds)
        ready = {"motion": True}
        c._safebox_t0 = 100.0
        now = 100.0
        for retry in (1, 2):
            for _ in range(8):
                now += 0.1
                c._step_prep_safebox(ctx, now, act, ready)
            now += 0.1
            c._step_prep_safebox(ctx, now, act, ready)
            self.assertEqual(c._safebox_retries, retry)
            self.assertEqual(c._safebox_sweeps, 0)
            self.assertFalse(c._prep_safebox_done)
        for _ in range(8):
            now += 0.1
            c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_sweeps, 8)
        self.assertFalse(c._prep_safebox_done)
        now += 0.1
        c._step_prep_safebox(ctx, now, act, ready)
        self.assertTrue(c._prep_safebox_done, "只有耗尽 2 轮重试才允许停手")

    def test_prep_safebox_retry_max_zero_is_d006_single_sweep(self):
        c, ctx, _nav = self._ctl(exit_prep_safebox_enabled=True,
                                 exit_safebox_sweep_max=8,
                                 exit_safebox_retry_max=0,
                                 exit_safebox_timeout_sec=48.0)
        c._safebox_probe = lambda _f: {"found": False, "text": None,
                                       "center": None, "pressable": False}
        holds = []
        act = self._act(holds)
        ready = {"motion": True}
        c._safebox_t0 = 100.0
        now = 100.0
        for _ in range(8):
            now += 0.1
            c._step_prep_safebox(ctx, now, act, ready)
        self.assertEqual(c._safebox_sweeps, 8)
        self.assertFalse(c._prep_safebox_done)
        now += 0.1
        c._step_prep_safebox(ctx, now, act, ready)
        self.assertTrue(c._prep_safebox_done, "D006 0 = 扫满 8 拍即停手")
        self.assertEqual(c._safebox_retries, 0)
        self.assertEqual(holds, [], "D006 单轮绝不发移步重试")

    def test_exit_submit_wait_first_recheck_resets_safebox_retry_state(self):
        c, ctx, _nav = self._ctl(exit_prep_safebox_enabled=True,
                                 exit_safebox_retry_max=2,
                                 exit_submit_wait_sec=12.0)
        c._map_reader = FakeMapReader(found=True, player_on=False)
        c._panel_reader = FakePanelReader(False)
        c._map_open = False
        c._prep_room_confirmed = True
        c._prep_safebox_done = True
        c._safebox_retries = 0
        c._exit_submit_t0 = 100.0
        c._exit_submit_rechecks = 0
        ctx._submit = {"found": False}
        ctx._settle = {"found": False}
        holds = []
        act = self._act(holds)
        c._tick_exit_submit_wait(ctx, 113.0, act, {"nav_map": True}, None)
        self.assertEqual(c._exit_submit_rechecks, 1)
        self.assertFalse(c._prep_safebox_done, "第 1 轮复核必须复位封缄柜交互态")
        self.assertEqual(c._safebox_sweeps, 0)
        self.assertEqual(c._safebox_t0, 113.0)

    def test_evac_handoff_stuck_done_exempts_stall_watchdog(self):
        c, _ctx, _nav = self._ctl(stall_exempt_interactive=True)
        c.phase = EVAC_HANDOFF
        c._exit_submit_stuck_done = True
        self.assertTrue(c.should_exempt_stall(),
                        "准备房间待提交期必须豁免画面僵死看门狗（防 L3 反推出蓝门）")
        # D006 总开关关掉 → 恒 False（逐字节旧行为）。
        c.stall_exempt_interactive = False
        self.assertFalse(c.should_exempt_stall())
        # 普通未确认的 EVAC_HANDOFF 不受影响。
        c2, _ctx2, _nav2 = self._ctl(stall_exempt_interactive=True)
        c2.phase = EVAC_HANDOFF
        c2._exit_submit_stuck_done = False
        self.assertFalse(c2.should_exempt_stall())

    def test_production_controller_graph_restores_exit_carpet_clearance(self):
        c = GlobalRouteController()
        g = c.graph
        self.assertTrue(bool(g.walkable[560, 285]))
        self.assertGreaterEqual(float(g.clearance[560, 285]), 10.0)
        # 对照：默认 MapGraph.load() 仍是旧掩码 0.0（资产/离线钉子零污染）。
        self.assertEqual(float(MapGraph.load().clearance[560, 285]), 0.0)


class Fix150928QMapChestPriorityTests(unittest.TestCase):
    """2026-12-04 150928 第 3 局：Q 紫箱文字优先级（木箱 pri2 不得截胡/占配额）。"""

    class _MultiQ:
        """多目标 Q 读取桩：best_target 可为木箱，targets 按顺序回退挑选。"""

        def __init__(self, targets=None, best=None, pickup_panel=False):
            self.targets = list(targets or [])
            self.best = best
            self.pickup_panel = bool(pickup_panel)

        def is_sniff_active(self, _frame):
            return False

        def read(self, _frame, skip_vase=True):
            return {"active": True, "total_value": 5000,
                    "targets": list(self.targets),
                    "best_target": self.best,
                    "pickup_panel": self.pickup_panel}

    def _ctl(self, q_reader=None, **cfg):
        c = dict(
            purple_patrol_route_enabled=True,
            purple_patrol_targets=(),
            room_loop_enabled=False,
            simple_route_enabled=False,
            green35_subroute_enabled=False,
            inventory_enabled=False,
            # ★ 150928 D006：本类显式开启新行为（全局 config_overrides 默认关）。
            q_map_chest_require_big_chest=True,
            q_chest_handoff_require_big_chest=True,
            # ★ 215651 D006：本类复现旧缺陷（+3000 木箱误确认），紫箱下限须置 0 保旧行为。
            chest_confirm_min_purple_delta=0.0,
        )
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({
                "green3_chest_nw": {"id": "green3_chest_nw", "kind": "xy",
                                    "xy": (996.0, 470.0)},
                "map_chest_10": {"id": "map_chest_10", "kind": "xy",
                                 "xy": (1050.0, 520.0)},
                "map_chest_11": {"id": "map_chest_11", "kind": "xy",
                                 "xy": (1100.0, 625.0)},
            }),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=q_reader if q_reader is not None else FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _node(target_id, xy=(1000.0, 500.0)):
        return {"id": target_id, "kind": "xy", "xy": xy}

    @staticmethod
    def _box(dx=0):
        return {"name": "有些陈旧的木箱", "kind": "container", "priority": 2,
                "value": None, "center": (960 + dx, 540), "dx_px": dx}

    @staticmethod
    def _cabinet(dx=0):
        return {"name": "上锁的古董柜子", "kind": "big_chest", "priority": 3,
                "value": None, "center": (960 + dx, 500), "dx_px": dx}

    @staticmethod
    def _badge():
        return {"found": True, "score": 0.9, "center": (900.0, 500.0)}

    def _arm_wait(self, c, target_id="map_chest_10", xy=(1050.0, 520.0)):
        c._target = self._node(target_id, xy)
        c._q_t0 = 10.0
        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c._q_target = None
        c._q_steps = 0
        c.phase = Q_WAIT

    @staticmethod
    def _wait(c, ctx, now=10.0):
        return c._tick_q(ctx, now, lambda *a, **kw: True,
                         {"motion": True}, None)

    # ① 配置默认值 / 既有阈值不回退
    def test_config_defaults_and_min_delta_unchanged(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["q_map_chest_require_big_chest"], True)
        self.assertIs(g["q_chest_handoff_require_big_chest"], True)
        self.assertEqual(int(g["chest_bag_looted_min_delta"]), 1000,
                         "既有背包增量阈值保持 1000，不得顺手改")

    # ② map_chest_* 只锁 pri>=3；pri=2 木箱拒；高价值散落物仍放行
    def test_map_chest_allows_only_pri3_and_high_value_items(self):
        c, _ctx = self._ctl(q_loot_item_min_value=5000,
                            q_side_item_max_per_room=2)
        c._target = self._node("map_chest_10", (1050.0, 520.0))
        self.assertFalse(c._q_target_allowed(self._box(dx=199)),
                         "pri=2 木箱不得截胡 map_chest_*")
        self.assertTrue(c._q_target_allowed(self._cabinet()))
        self.assertTrue(c._q_target_allowed({"priority": 1, "value": 6000}),
                        "6000 > 5000 高价值散落物仍放行")
        self.assertFalse(c._q_target_allowed({"priority": 1, "value": 5000}),
                         "严格大于阈值，等于 5000 不收")

        cw, ctxw = self._ctl(q_reader=self._MultiQ(targets=[self._box()]),
                             q_badge_early_loot=False,
                             q_loot_item_min_value=5000)
        self._arm_wait(cw)
        handled, _nxt = self._wait(cw, ctxw)
        self.assertTrue(handled)
        self.assertIsNone(cw._q_target, "Q_WAIT 只见 pri=2 木箱 → 不得锁定")
        self.assertEqual(cw.phase, Q_SWEEP, "须转身扫视继续找真紫箱")

    # ③ best_target=木箱 → 回退锁古董柜；徽章交接记紫箱坐标并确认配额
    def test_wait_fallback_locks_cabinet_then_handoff_confirms_quota(self):
        box = self._box(dx=402)
        cab = self._cabinet(dx=-321)
        c, ctx = self._ctl(
            q_reader=self._MultiQ(targets=[box, cab], best=box),
            q_badge_early_loot=False)
        self._arm_wait(c)
        handled, _nxt = self._wait(c, ctx)
        self.assertTrue(handled)
        self.assertEqual(c._q_target["name"], "上锁的古董柜子",
                         "best_target=木箱被拒 → 回退锁定真紫箱")
        self.assertEqual(c.phase, Q_AIM)

        ctx._badge = self._badge()
        c.q_badge_early_loot = True
        handled, nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                 {"motion": True}, None)
        self.assertEqual((handled, nxt), (True, "Loot"))
        self.assertEqual(c._chest_handoff_xy, (1050.0, 520.0))
        self.assertIs(c._q_last_handed_side_item, False)
        self.assertEqual(c.phase, Q_LOOT)
        self.assertTrue(c.sync_backpack_peak(5000),
                        "紫箱增量 5000 >= 1000 → 确认已开")
        self.assertEqual(c._purple_looted, 1)
        self.assertTrue(any(math.hypot(1050.0 - p[0], 520.0 - p[1]) <= 35.0
                            for p in c._visited_chests),
                        "确认开箱后须写入 _visited_chests")

    # ④ 早交窄闸：只见木箱 → 不交接、不占配额、转 Q_SWEEP
    def test_early_badge_on_box_only_skips_handoff_and_sweeps(self):
        c, ctx = self._ctl(q_reader=self._MultiQ(targets=[self._box(dx=199)]),
                           q_badge_early_loot=True)
        self._arm_wait(c)
        ctx._badge = self._badge()
        handled, _nxt = self._wait(c, ctx)
        self.assertTrue(handled)
        self.assertIs(c._q_loot_handed, False, "狭窄闸后不得交接 Loot")
        self.assertIsNone(c._chest_handoff_xy)
        self.assertEqual(c.phase, Q_SWEEP)
        self.assertIsNone(c._q_target)
        self.assertFalse(c.sync_backpack_peak(3000),
                         "无交接基线 → 木箱 +3000 不得误确认")
        self.assertEqual(c._purple_looted, 0)
        self.assertEqual(list(c._visited_chests), [])

    # ⑤ 同④但帧内另有 pri>=3 → 早交照常，不误伤真紫箱
    def test_early_badge_with_cabinet_in_frame_hands_off_normally(self):
        c, ctx = self._ctl(
            q_reader=self._MultiQ(targets=[self._box(), self._cabinet()]),
            q_badge_early_loot=True)
        self._arm_wait(c)
        ctx._badge = self._badge()
        handled, nxt = self._wait(c, ctx)
        self.assertEqual((handled, nxt), (True, "Loot"),
                         "帧内另有 pri>=3 → 窄闸不得误伤")
        self.assertIs(c._q_loot_handed, True)
        self.assertEqual(c.phase, Q_LOOT)

    # ⑥ map 闸关 + handoff 闸开：木箱可锁但按副目标交接，回来继续扫真箱
    def test_map_gate_off_handoff_on_box_is_side_item_and_resumes(self):
        c, ctx = self._ctl(q_reader=self._MultiQ(targets=[self._box(dx=61)]),
                           q_map_chest_require_big_chest=False,
                           q_chest_handoff_require_big_chest=True)
        self._arm_wait(c)
        handled, _nxt = self._wait(c, ctx)
        self.assertTrue(handled)
        self.assertEqual(c._q_target["priority"], 2,
                         "D006 关 map 闸 → 木箱可被锁定")
        self.assertEqual(c.phase, Q_AIM)

        ctx._badge = self._badge()
        handled, nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                 {"motion": True}, None)
        self.assertEqual((handled, nxt), (True, "Loot"))
        self.assertIs(c._q_last_handed_side_item, True,
                      "pri<3 须按副目标交接")
        self.assertIsNone(c._chest_handoff_xy)
        self.assertEqual(c._q_side_items_taken, 1)
        self.assertEqual(c.phase, Q_LOOT)

        handled, _nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                  {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(c.phase, Q_TRIGGER, "副目标交接回来 → 继续扫真紫箱")
        self.assertEqual(c._target["id"], "map_chest_10", "真紫箱目标须保留")
        self.assertFalse(c.sync_backpack_peak(3000))
        self.assertEqual(c._purple_looted, 0)

    # ⑦ D006 双关：逐字节复现旧缺陷（木箱 +3000 误确认紫箱已开）
    def test_d006_double_off_reproduces_old_misconfirm(self):
        c, ctx = self._ctl(q_reader=self._MultiQ(targets=[self._box()]),
                           q_map_chest_require_big_chest=False,
                           q_chest_handoff_require_big_chest=False)
        self._arm_wait(c)
        handled, _nxt = self._wait(c, ctx)
        self.assertEqual(c._q_target["priority"], 2)
        self.assertEqual(c.phase, Q_AIM)

        ctx._badge = self._badge()
        handled, nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                 {"motion": True}, None)
        self.assertEqual((handled, nxt), (True, "Loot"))
        self.assertEqual(c._chest_handoff_xy, (1050.0, 520.0),
                         "D006 双关 → 旧行为照记交接坐标")
        self.assertIs(c._q_last_handed_side_item, False)
        self.assertTrue(c.sync_backpack_peak(3000),
                        "旧缺陷：木箱增量 ≥1000 被当紫箱确认")
        self.assertEqual(c._purple_looted, 1)
        self.assertTrue(c._visited_chests)

    # ⑧ 非 map_chest_* 目标：双开关 True 也不改旧行为
    def test_non_map_chest_target_keeps_old_behavior(self):
        c, ctx = self._ctl(q_reader=self._MultiQ(targets=[self._box()]))
        c._target = self._node("green3_chest_nw", (996.0, 470.0))
        self.assertTrue(c._q_target_allowed({"priority": 2}),
                        "闸只作用于 map_chest_* → pri=2 仍放行")
        c._q_target = self._box()
        ctx._badge = self._badge()
        handled, nxt = c._try_handoff_q_badge(ctx)
        self.assertEqual((handled, nxt), (True, "Loot"))
        self.assertEqual(c._chest_handoff_xy, (996.0, 470.0),
                         "旧目标照记交接坐标")
        self.assertIs(c._q_last_handed_side_item, False)

    # ⑨ Q_LOOT 补记闸：pri=2 木箱不得补记紫箱交接基线
    def test_q_loot_late_record_gate_ignores_priority2(self):
        c, ctx = self._ctl()
        c._target = self._node("map_chest_10", (1050.0, 520.0))
        c._q_target = self._box()
        c._q_loot_handed = False
        c.phase = Q_LOOT
        handled, _nxt = c._tick_q(ctx, 10.0, lambda *a, **kw: True,
                                  {"motion": True}, None)
        self.assertTrue(handled)
        self.assertTrue(c._q_loot_handed)
        self.assertIsNone(c._chest_handoff_xy,
                          "Q_LOOT 补记闸须拦截 pri=2 普通容器")


class Fix174549R2QuotaHuntTests(unittest.TestCase):
    """2026-12-04 174549 第2局漏紫箱：锚点尽且紫箱配额未满 → 配额补猎（D006）。"""

    # 4 个巡检锚点（供补猎候选）+ 1 个 node 串（无 xy，必须被跳过/不作候选）。
    TARGETS = (
        ("green1_chest_sw", (341.0, 350.0)),
        ("green1_chest_nw", (369.0, 277.0)),
        ("green1_chest_ne", (399.0, 283.0)),
        ("green2_pass", (555.0, 225.0)),
        "statue",
    )

    def _ctl(self, graph=None, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            purple_patrol_route_enabled=True,
            purple_patrol_targets=self.TARGETS,
            room_loop_enabled=True,
            simple_route_enabled=False,
            green35_subroute_enabled=False,
            inventory_enabled=False,
            # ★ 174549 D006：本类显式开启补猎（全局 config_overrides 默认关）。
            chest_quota_hunt_enabled=True,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c, graph=graph or FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _hunt_all(c):
        out = [t for t in ([c._target] if c._target else []) if t.get("hunt")]
        out.extend(t for t in c._queue if t.get("hunt"))
        return out

    # ① config 4 键默认值
    def test_config_defaults(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["chest_quota_hunt_enabled"], True)
        self.assertEqual(float(g["chest_quota_hunt_min_remain_sec"]), 240.0)
        self.assertEqual(float(g["chest_quota_hunt_budget_sec"]), 90.0)
        self.assertEqual(int(g["chest_quota_hunt_max_rooms"]), 4)

    # ② 配额 1/2 + 队列空 + 剩余 500s → 不撤离、注入 ≤4 个 map_chest_h*、跳过已开箱近邻
    def test_quota_short_and_queue_empty_starts_hunt(self):
        c, ctx = self._ctl()
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0        # clock 100 → 剩余 500s >= 240s
        c._visited_chests = [(341.0, 350.0)]  # 该房已开过箱 → 必须跳过
        c._last_obs = {"ok": True, "x": 400.0, "y": 300.0}
        c._queue = []
        c._next_target()
        self.assertFalse(c._evac_mode, "配额未满不得直撤")
        hunt = self._hunt_all(c)
        self.assertTrue(hunt)
        self.assertLessEqual(len(hunt), 4)
        self.assertTrue(c._hunt_used)
        self.assertTrue(c._hunt_active)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._need_goal)
        for i, t in enumerate(hunt):
            self.assertEqual(t["id"], "map_chest_h%d" % (i + 1),
                             "id 必须 map_chest_ 前缀（复用到点→Q 与配额确认）")
            self.assertEqual(t["kind"], "xy")
            self.assertIsNone(t.get("screen_xy"))
        self.assertNotIn((341.0, 350.0), [t["xy"] for t in hunt],
                         "已开过箱的近邻锚点必须跳过")
        self.assertEqual(hunt[0]["xy"], (399.0, 283.0),
                         "按距玩家世界坐标升序，最近锚点排第一")
        self.assertIn("配额补猎", "\n".join(ctx.logs))

        # max_rooms 截断：只注入 2 个
        c2, _ctx2 = self._ctl(chest_quota_hunt_max_rooms=2)
        c2._purple_looted = 1
        c2._raid_deadline_at = 600.0
        c2._queue = []
        c2._next_target()
        self.assertEqual(len(self._hunt_all(c2)), 2)

    # ③ hunt 目标到点 → 与真 map_chest 同路径进入 Q 相位
    def test_hunt_target_arrival_enters_q_phase(self):
        c, ctx = self._ctl()
        c._purple_looted = 1
        c._raid_deadline_at = 600.0
        c._queue = []
        c._map_open = True
        c._next_target()
        self.assertTrue(c._hunt_active)
        self.assertTrue(str(c._target["id"]).startswith("map_chest_"))
        act = lambda *a, **kw: True
        c._phase_after_arrival(ctx, act, {"nav_map": True, "motion": True}, None)
        self.assertEqual(c.phase, NAV_CLOSE)
        c.tick(ctx, 100.0, act, ready={"nav_map": True, "motion": True})
        self.assertIn(c.phase, (Q_START, Q_TRIGGER),
                      "hunt 目标必须复用现有到点→关图→Q 链路")

    # ④ 配额 2/2 + 队列空 → 不补猎、照旧 loot_done 直撤
    def test_quota_full_evacs_without_hunt(self):
        c, _ctx = self._ctl()
        c._purple_looted = 2
        c._purple_added = 2
        c._raid_deadline_at = 600.0
        c._queue = []
        c._next_target()
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "loot_done")
        self.assertFalse(c._hunt_active)
        self.assertFalse(self._hunt_all(c))

    # ⑤ 剩余 100s（<240）或读不到倒计时 → 不补猎、照旧撤离
    def test_low_or_unknown_remaining_evacs(self):
        c, _ctx = self._ctl()
        c._purple_looted = 1
        c._raid_deadline_at = 200.0        # 剩余 100s < 240s
        c._queue = []
        c._next_target()
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "loot_done")

        c2, _ctx2 = self._ctl()
        c2._purple_looted = 1
        c2._raid_deadline_at = None        # 读不到剩余 → 保守不补猎
        c2._queue = []
        c2._next_target()
        self.assertTrue(c2._evac_mode)
        self.assertEqual(c2._evac_reason, "loot_done")

    # ⑥ 补猎预算到期 → 只清 hunt 目标、非 hunt 保留，随后仍走撤离路径
    def test_hunt_budget_expiry_clears_only_hunt_targets(self):
        c, ctx = self._ctl(chest_quota_hunt_budget_sec=90.0)
        c._purple_looted = 1
        c._raid_deadline_at = 900.0
        c._hunt_used = True
        c._hunt_active = True
        c._hunt_t0 = 10.0
        c._target = {"id": "map_chest_h1", "kind": "xy",
                     "xy": (399.0, 283.0), "hunt": True}
        c._queue = [
            {"id": "map_chest_h2", "kind": "xy",
             "xy": (369.0, 277.0), "hunt": True},
            {"id": "green4_sw", "kind": "xy", "xy": (318.0, 88.0)},
            {"id": "green5_room", "kind": "xy", "xy": (175.0, 200.0)},
        ]
        self.assertTrue(c._maybe_expire_chest_hunt(200.0))  # 190s >= 90s
        self.assertFalse(c._hunt_active)
        self.assertEqual([t["id"] for t in c._queue], ["green5_room"],
                         "非 hunt 目标必须保留")
        self.assertEqual(c._target["id"], "green4_sw")
        self.assertIn("配额补猎预算到期", "\n".join(ctx.logs))
        # 非 hunt 目标也走完 → 队列空 → 不再补猎 → 转撤离
        c._target = None
        c._queue = []
        c._next_target()
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "loot_done")

    # ⑦ D006 chest_quota_hunt_enabled=False → 队列空即撤离（逐字节旧行为）
    def test_d006_off_evacs_immediately(self):
        c, _ctx = self._ctl(chest_quota_hunt_enabled=False)
        c._purple_looted = 1
        c._raid_deadline_at = 600.0
        c._queue = []
        c._next_target()
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "loot_done")
        self.assertFalse(c._hunt_used)
        self.assertFalse(self._hunt_all(c))

    # ⑧ 每局仅一次：补猎跑完后再队列空 → 不再补猎、撤离
    def test_hunt_only_once_per_round(self):
        c, _ctx = self._ctl()
        c._purple_looted = 1
        c._raid_deadline_at = 600.0
        c._queue = []
        c._next_target()
        self.assertTrue(c._hunt_active)
        # 模拟补猎全部跑完（目标与队列都清空）
        c._target = None
        c._queue = []
        c._next_target()
        self.assertTrue(c._evac_mode)
        self.assertEqual(c._evac_reason, "loot_done")
        self.assertFalse(c._hunt_active)

    # ⑨ 字符串锚点（无 xy）→ 按 _next_target 口径经 graph 节点解析坐标后纳入补猎
    def test_string_anchor_resolved_from_graph(self):
        statue_xy = (214.0, 381.0)
        c, _ctx = self._ctl(
            graph=FakeGraph({"statue": {"id": "statue", "kind": "node",
                                        "xy": statue_xy}}),
            purple_patrol_targets=("statue",))
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0        # clock 100 → 剩余 500s >= 240s
        c._last_obs = {"ok": True, "x": 400.0, "y": 300.0}
        c._queue = []
        c._next_target()
        self.assertFalse(c._evac_mode, "字符串锚点可解析时必须纳入候选而非直撤")
        hunt = self._hunt_all(c)
        self.assertTrue(hunt)
        self.assertIn(statue_xy, [t["xy"] for t in hunt],
                      "字符串锚点必须经 graph 节点解析坐标后注入")
        self.assertEqual(hunt[0]["id"], "map_chest_h1")

    # ⑩ get_node 返回 None / 抛异常 → 该项静默跳过，其余候选正常注入
    def test_graph_lookup_none_or_exception_skips_silently(self):
        class _BoomGraph(FakeGraph):
            def get_node(self, node_id):
                if node_id == "boom_anchor":
                    raise RuntimeError("boom")
                return super().get_node(node_id)

        statue_xy = (214.0, 381.0)
        g = _BoomGraph({"statue": {"id": "statue", "kind": "node",
                                   "xy": statue_xy}})
        c, _ctx = self._ctl(
            graph=g,
            purple_patrol_targets=("missing_anchor", "boom_anchor", "statue",
                                   ("green1_chest_sw", (341.0, 350.0))))
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._last_obs = {"ok": True, "x": 400.0, "y": 300.0}
        c._queue = []
        c._next_target()                   # None/异常项不得抛出
        self.assertFalse(c._evac_mode)
        hunt = self._hunt_all(c)
        xys = [t["xy"] for t in hunt]
        self.assertEqual(len(xys), 2, "None/异常项必须静默跳过，其余候选正常注入")
        self.assertIn(statue_xy, xys)
        self.assertIn((341.0, 350.0), xys)


class Fix194501EvacPressureAndDedupTests(unittest.TestCase):
    """2026-12-04 194501：紫箱交接同坐标去重 + 撤离时间压/全局卡死与开门提速（D006）。"""

    def _ctl(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            # ★ 194501 D006：本类显式开启三开关（全局 config_overrides 默认关保旧行为）。
            chest_handoff_dedup_enabled=True,
            evac_time_pressure_enabled=True,
            stuck_tuning_enabled=True,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c, graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    # ------------------------------------------------------------ ① config 7 键默认值
    def test_config_defaults_194501(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["chest_handoff_dedup_enabled"], True)
        self.assertIs(g["evac_time_pressure_enabled"], True)
        self.assertEqual(float(g["evac_time_pressure_remain_sec"]), 240.0)
        self.assertEqual(float(g["evac_pressure_stuck_sec"]), 2.5)
        self.assertEqual(int(g["evac_pressure_replan_max"]), 1)
        self.assertEqual(int(g["evac_pressure_door_max"]), 1)
        self.assertIs(g["stuck_tuning_enabled"], True)

    # ------------------------------------------------------------ ② 同坐标二次交接 → 去重
    def test_handoff_same_coord_dedup_no_quota(self):
        c, ctx = self._ctl()
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (1050.0, 520.0)}
        c._visited_chests = [(1050.0, 520.0)]     # 该箱已确认开过
        c._record_chest_handoff(ctx)
        self.assertIsNone(c._chest_handoff_xy, "同坐标不得再记交接基线")
        self.assertEqual(len(c._visited_chests), 1, "visited 不得重复")
        self.assertIn("紫箱交接同坐标去重", "\n".join(ctx.logs))
        self.assertFalse(c.sync_backpack_peak(5000),
                         "无交接基线 → 邻箱 +5000 不得二次确认紫箱")
        self.assertEqual(c._purple_looted, 0, "配额不得增加")

    # ------------------------------------------------------------ ③ 异坐标（>dedup_px）照记
    def test_handoff_far_coord_records(self):
        c, ctx = self._ctl()
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (1150.0, 520.0)}
        c._visited_chests = [(1050.0, 520.0)]     # 距 100px > 35px
        c._record_chest_handoff(ctx)
        self.assertEqual(c._chest_handoff_xy, (1150.0, 520.0))
        self.assertNotIn("紫箱交接同坐标去重", "\n".join(ctx.logs))
        self.assertTrue(c.sync_backpack_peak(6000),
                        "异坐标照记基线 → 增量照常确认")
        self.assertEqual(c._purple_looted, 1)
        self.assertEqual(len(c._visited_chests), 2, "新坐标照常写入 visited")

    # ------------------------------------------------------------ ④ dedup=False 同坐标照记（旧行为）
    def test_handoff_dedup_off_records_same_coord(self):
        c, ctx = self._ctl(chest_handoff_dedup_enabled=False)
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (1050.0, 520.0)}
        c._visited_chests = [(1050.0, 520.0)]
        c._record_chest_handoff(ctx)
        self.assertEqual(c._chest_handoff_xy, (1050.0, 520.0),
                         "D006 关 → 同坐标照记交接基线")
        self.assertNotIn("紫箱交接同坐标去重", "\n".join(ctx.logs))
        self.assertTrue(c.sync_backpack_peak(5000))
        self.assertEqual(c._purple_looted, 1, "旧行为：同坐标增量照常计入")

    # ------------------------------------------------------------ ⑤ 撤离 + 剩余 200s → 时间压值
    def test_eff_params_evac_pressure_200s(self):
        c, _ctx = self._ctl()
        c._evac_mode = True
        c._raid_deadline_at = 300.0                # clock 100 → 剩 200s < 240s
        self.assertEqual(c._eff_stuck_params(), (2.5, 1, 1))

    # ------------------------------------------------------------ ⑥ 撤离 + 剩余 500s → 仅全局提速
    def test_eff_params_evac_500s_tuning(self):
        c, _ctx = self._ctl()
        c._evac_mode = True
        c._raid_deadline_at = 600.0                # 剩 500s >= 240s
        self.assertEqual(c._eff_stuck_params(), (3.0, 2, 2))

    # ------------------------------------------------------------ ⑦ 非撤离 + 剩余 200s → 时间压不生效
    def test_eff_params_non_evac_pressure_ignored(self):
        c, _ctx = self._ctl()
        c._evac_mode = False
        c._raid_deadline_at = 300.0
        self.assertEqual(c._eff_stuck_params(), (3.0, 2, 2),
                         "时间压仅撤离期生效")

    # ------------------------------------------------------------ ⑧ 三开关旧值全关 → 基线
    def test_eff_params_all_off_baseline(self):
        c, _ctx = self._ctl(stuck_tuning_enabled=False,
                            evac_time_pressure_enabled=False)
        c._evac_mode = True
        c._raid_deadline_at = 300.0
        self.assertEqual(c._eff_stuck_params(), (4.5, 3, 20),
                         "D006 全关 → 逐字节返回旧基线（含 door_max_count 原值）")

    # ------------------------------------------------------------ ⑨ 撤离+200s 但时间压关 → 仅全局提速
    def test_eff_params_pressure_off_evac_tuning(self):
        c, _ctx = self._ctl(evac_time_pressure_enabled=False)
        c._evac_mode = True
        c._raid_deadline_at = 300.0
        self.assertEqual(c._eff_stuck_params(), (3.0, 2, 2))

    # ------------------------------------------------------------ ⑩-1 时间压下重规划 1 次后再卡 → 立即处置
    def test_pressure_replan_cap_one_then_immediate_evac_escape(self):
        c, ctx = self._ctl()
        c._evac_mode = True
        c._raid_deadline_at = 300.0                # 时间压 (2.5, 1, 1)
        c._target = {"id": "exit", "kind": "xy", "xy": (320.0, 520.0)}
        c._map_open = False
        c.phase = NAV_WALK
        obs = {"ok": True, "x": 400.0, "y": 300.0}
        act = lambda *a, **kw: True
        ready = {"motion": True}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, ready))
        self.assertTrue(c._maybe_replan_stuck(ctx, 102.5, obs, act, ready),
                        "2.5s 未变 → 第 1 次侧移重规划（旧 4.5s）")
        self.assertEqual(c._stuck_replans, 1)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertIn("位置 2.5s 未变", "\n".join(ctx.logs),
                      "日志秒数须随有效值自然变化")
        # 再卡 2.5s → 超时间压上限 1 → 立即交撤离脱困（不再第 2 次侧移）。
        self.assertTrue(c._maybe_replan_stuck(ctx, 105.0, obs, act, ready))
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertEqual(c._stuck_replans, 0)
        self.assertIn("PC 撤离 exit 卡死脱困", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ⑩-2 重规划 1 次后再卡 → STUCK_3D_ESCAPE
    def test_tuning_replan_one_then_second_stuck_escalates_3d(self):
        c, ctx = self._ctl(evac_time_pressure_enabled=False)
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        c._map_open = True
        c.phase = NAV_WALK
        obs = {"ok": True, "x": 340.0, "y": 300.0}
        act = lambda *a, **kw: True
        ready = {"motion": True}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, ready))
        self.assertTrue(c._maybe_replan_stuck(ctx, 103.1, obs, act, ready),
                        "3.0s 未变（全局提速）→ 第 1 次侧移重规划")
        self.assertEqual(c._stuck_replans, 1)
        self.assertTrue(c._maybe_replan_stuck(ctx, 106.2, obs, act, ready),
                        "重规划 1 次后再卡 → 立即升级")
        self.assertEqual(c._stuck_replans, 2)
        self.assertEqual(c.phase, STUCK_3D_ESCAPE,
                         "第 2 次卡死必须升级 STUCK_3D_ESCAPE（上限 2）")

    # ------------------------------------------------------------ ⑩-3 开门尝试达 1 次上限即结束相位
    def test_pressure_door_max_one_press_ends_phase_and_blocks_next(self):
        c, ctx = self._ctl(door_f_wait_sec=0.0, door_prompt_wait_sec=0.0,
                           door_cooldown_sec=0.0, door_phase_timeout_sec=0.0,
                           door_f_cooldown_sec=0.0,
                           door_retry_after_press_sec=0.0,
                           door_sweep_enabled=False,
                           door_blind_f_enabled=False)
        c._evac_mode = True
        c._raid_deadline_at = 300.0                # 时间压 door_max=1
        self.assertEqual(c._eff_stuck_params(), (2.5, 1, 1))
        c._map_open = True
        c._target = {"id": "exit", "kind": "xy", "xy": (350.0, 400.0)}
        obs = {"ok": True, "x": 340.0, "y": 400.0}
        act = lambda *a, **kw: True
        c._scan_map_doors = lambda _ctx, _obs: [
            {"xy": (350.0, 400.0), "dist": 10.0, "open": False}]
        self.assertTrue(c._maybe_begin_door(ctx, act, obs, 100.0),
                        "0 次尝试 → 允许进入第 1 个开门相位")
        self.assertEqual(c.phase, DOOR_OPEN)
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False,
                     "icon_bright": 0.8, "ring_bright": 0.1, "kind_score": 0.9}
        self.assertTrue(c._tick_door_open(ctx, 100.0, act, {"motion": True}, None))
        self.assertEqual(c._door_open_count, 1, "时间压下单相位只允许 1 次按 F")
        self.assertTrue(c._tick_door_open(ctx, 101.0, act, {"motion": True}, None))
        self.assertEqual(c.phase, NAV_OPEN, "按完 F 等待窗结束 → 相位结束")
        # 已达 1 次上限 → 不再进入新的开门相位。
        c._door_last_at = -1000.0
        self.assertFalse(c._maybe_begin_door(ctx, act, obs, 102.0),
                         "开门尝试达 1 次上限即不再开新相位")


class Fix210844SpeedBatchTests(unittest.TestCase):
    """2026-12-04 210844 单局提速批：室外返程奔跑重断言 / 净进展乒乓看门狗 / stall 图标闸。

    真机证据（`210844.log`，26000 成功但提交时仅剩约 36s）：
      ① 室外返程 90s（21:19:47→21:21:20）标定 vec_w≈28px/s＝走路态，入局「补右键切
         奔跑」helper 在室外段从未重断言；
      ② 撤离乒乓 75s+（21:17:52→21:19:07）：wp11/26 (182,356)↔(206,348) s/w 交替，
         dist 恒 225~235px；位置看门狗「有位移」不触发、box_span(≤20px) 因跨度 24~30px
         也不触发 → 净进展为零却空转；
      ③ stall 开门空转 ×2（各约 9s）：stall 只是「附近有门节点」纯假设，无全览关门图标。
    全部 D006 可回退：三开关 False = 逐字节旧行为（旧用例已在 config_overrides 显式关）。
    """

    EXIT_CFG = dict(
        pc_exit_return_enabled=True,
        exit_outdoor_waypoints_base=((1270, 508), (1130, 508), (1050, 508),
                                     (940, 508), (740, 508), (660, 508)),
        exit_outdoor_arrive_px=28.0,
        exit_outdoor_max_steps=80,
        exit_outdoor_max_sec=90.0,
        exit_outdoor_room_x_max=900.0,
        exit_outdoor_gone_confirm=2,
    )
    # 210844 撤离乒乓实测两点（往返 24px、dist 恒 ~225px）。
    PING = ((182.0, 356.0), (206.0, 348.0))

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(outdoor_run_reassert_enabled=True,
                      stuck_net_progress_enabled=True,
                      door_stall_require_icon_enabled=True))
        c.update(cfg)
        return c

    def _exit_ctl(self, **cfg):
        ctx = FakeCtx()
        reader = FakeMapReader(found=True, center=(1270, 508), player_on=True)
        panel = FakePanelReader(False)
        landmark = FakeLandmarkReader()
        c = GlobalRouteController(
            cfg=self._cfg_on(**dict(self.EXIT_CFG, **cfg)),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=reader, q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, landmark_reader=landmark,
            panel_reader=panel, clock=lambda: 100.0, log=ctx.log)
        c._reader = reader
        return c, ctx, reader

    def _stuck_ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _door_ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(found=True), q_reader=FakeQ(),
            navigator=FakeNavigator(), clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    # ------------------------------------------------------------ ① config 5 键默认
    def test_config_defaults_210844(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["outdoor_run_reassert_enabled"], True)
        self.assertIs(g["stuck_net_progress_enabled"], True)
        self.assertEqual(float(g["stuck_net_progress_sec"]), 12.0)
        self.assertEqual(float(g["stuck_net_progress_px"]), 15.0)
        self.assertIs(g["door_stall_require_icon_enabled"], True)

    # ------------------------------------------------------------ ② 室外入口断言一次且仅一次
    def test_outdoor_reassert_run_once_per_round(self):
        c, ctx, reader = self._exit_ctl()
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_exit_outdoor_walk(100.0, {"center": (1270.0, 508.0)})
        c.phase = EXIT_OUTDOOR_WALK
        c._map_open = True
        act = ExitWalkAct(reader)
        for i in range(6):
            if c.phase != EXIT_OUTDOOR_WALK:
                break
            c.tick(ctx, 100.2 + i * 0.2, act)
        clicks = [e for e in ctx.inp.events if e[0] == "right_click"]
        self.assertEqual(len(clicks), 1, "室外返程重断言奔跑只允许一次/局")
        self.assertIn("室外返程重断言奔跑态", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ③ D006 关 → 不调用
    def test_outdoor_reassert_d006_off_keeps_walking(self):
        c, ctx, reader = self._exit_ctl(outdoor_run_reassert_enabled=False)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._begin_exit_outdoor_walk(100.0, {"center": (1270.0, 508.0)})
        c.phase = EXIT_OUTDOOR_WALK
        c._map_open = True
        act = ExitWalkAct(reader)
        c.tick(ctx, 100.2, act)
        self.assertEqual([e for e in ctx.inp.events if e[0] == "right_click"], [],
                         "D006 关 → 一次右键都不得发（旧走路返程）")
        self.assertEqual(c._exit_calib_stage, 1, "旧行为：首拍直接进 W 标定")
        self.assertNotIn("室外返程重断言奔跑态", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ④ 乒乓 → 重规划 +1
    def test_net_progress_pingpong_triggers_replan(self):
        c, ctx = self._stuck_ctl()
        c._target = {"id": "green4_north", "kind": "xy", "xy": (320.0, 520.0)}
        c.phase = NAV_WALK
        c._map_open = False
        act = lambda *a, **kw: True
        ready = {"motion": True}
        for i in range(25):                       # 100.0→112.0，满 12s 净进展窗
            x, y = self.PING[i % 2]
            c._maybe_replan_stuck(ctx, 100.0 + i * 0.5,
                                  {"ok": True, "x": x, "y": y}, act, ready)
        self.assertEqual(c._stuck_replans, 1,
                         "12s 净接近 <15px 且累计位移 >40px → 视同卡死 +1")
        self.assertIn("重规划 1/3", "\n".join(ctx.logs), "日志沿用现有文案")

    # ------------------------------------------------------------ ④b box 窗不被 12s 净进展长窗稀释
    def test_box_span_samples_box_window_only(self):
        c, ctx = self._stuck_ctl()
        c._target = {"id": "green4_north", "kind": "xy", "xy": (320.0, 520.0)}
        c.phase = NAV_WALK
        c._map_open = False
        act = lambda *a, **kw: True
        ready = {"motion": True}
        # 前 2s 大幅移动（12s 全窗跨度 30×22px > 20px），其后 10s 只在 6×6px 内小乒乓；
        # 210844 审阅前用整段 hist 算跨度 → 被净进展长窗稀释漏判，现必须只按 box 窗（10s）采样。
        big = [(182.0, 356.0), (188.0, 360.0), (194.0, 364.0),
               (200.0, 368.0), (206.0, 372.0)]         # 100.0→102.0 大幅移动
        ping = [(212.0, 378.0), (206.0, 372.0)]        # 102.5→112.0 小乒乓交替
        replans_at = []
        for i in range(25):                            # 100.0→112.0 满 12s 净进展长窗
            if i < len(big):
                x, y = big[i]
            else:
                x, y = ping[(i - len(big)) % 2]
            c._maybe_replan_stuck(ctx, 100.0 + i * 0.5,
                                  {"ok": True, "x": x, "y": y}, act, ready)
            replans_at.append(c._stuck_replans)
        self.assertEqual(replans_at[21], 0,
                         "10.5s：box 窗仍含前 2s 大位移（跨度 24px）→ 不触发")
        self.assertEqual(replans_at[22], 1,
                         "11.0s：box 窗(101..111)跨度 18×14 ≤ 20 → box_stuck 触发"
                         "（早于 12s 净进展窗成熟，非净进展误触发）")
        self.assertEqual(c._stuck_replans, 1, "全程只触发 1 次（box 分支）")
        self.assertIn("窗口 10.0s 跨度 18.0×14.0px ≤ 20px", "\n".join(ctx.logs),
                      "跨度必须只按 box 窗采样（整段 hist 会是 30.0×22.0px 不触发）")
        # 净进展不误触发：同一序列把 box 判据收紧到必然失败（2px），12s 净接近 27.5px
        # ≥ 15px 且位置每拍变动 > stuck_replan_px → 仅剩净进展判据也不得重规划。
        c2, ctx2 = self._stuck_ctl(stuck_box_px=2.0)
        c2._target = {"id": "green4_north", "kind": "xy", "xy": (320.0, 520.0)}
        c2.phase = NAV_WALK
        c2._map_open = False
        for i in range(25):
            if i < len(big):
                x, y = big[i]
            else:
                x, y = ping[(i - len(big)) % 2]
            c2._maybe_replan_stuck(ctx2, 100.0 + i * 0.5,
                                   {"ok": True, "x": x, "y": y}, act, ready)
        self.assertEqual(c2._stuck_replans, 0,
                         "box 判据失效时净进展不得误触发（净接近 27.5px ≥ 15px）")
        self.assertNotIn("重规划", "\n".join(ctx2.logs))

    # ------------------------------------------------------------ ⑤ 直线接近 → 不触发
    def test_net_progress_straight_approach_no_replan(self):
        c, ctx = self._stuck_ctl()
        c._target = {"id": "green4_north", "kind": "xy", "xy": (320.0, 520.0)}
        c.phase = NAV_WALK
        c._map_open = False
        act = lambda *a, **kw: True
        ready = {"motion": True}
        sx, sy, tx, ty = 182.0, 356.0, 320.0, 520.0
        d = math.hypot(tx - sx, ty - sy)
        ux, uy = (tx - sx) / d, (ty - sy) / d
        for i in range(26):                       # 每 0.5s 净接近 8px（12.5s 共 200px）
            c._maybe_replan_stuck(ctx, 100.0 + i * 0.5,
                                  {"ok": True, "x": sx + ux * 8.0 * i,
                                   "y": sy + uy * 8.0 * i}, act, ready)
        self.assertEqual(c._stuck_replans, 0, "净接近 200px >> 15px → 不得判乒乓")
        self.assertNotIn("脱困", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ⑥ D006 关 → 乒乓不触发
    def test_net_progress_d006_off_pingpong_no_trigger(self):
        c, ctx = self._stuck_ctl(stuck_net_progress_enabled=False)
        c._target = {"id": "green4_north", "kind": "xy", "xy": (320.0, 520.0)}
        c.phase = NAV_WALK
        c._map_open = False
        act = lambda *a, **kw: True
        ready = {"motion": True}
        for i in range(26):
            x, y = self.PING[i % 2]
            c._maybe_replan_stuck(ctx, 100.0 + i * 0.5,
                                  {"ok": True, "x": x, "y": y}, act, ready)
        self.assertEqual(c._stuck_replans, 0, "D006 关 → 旧仅位置/box 判定不触发")
        self.assertNotIn("脱困", "\n".join(ctx.logs))
        self.assertEqual(len(c._stuck_box_hist[0]), 4,
                         "D006 关 hist 仍记 4 元组（只短路判定）")

    # ------------------------------------------------------------ ⑦ 目标切换清空 hist
    def test_target_switch_clears_stuck_hist(self):
        c, ctx = self._stuck_ctl()
        c._target = {"id": "map_chest_10", "kind": "xy", "xy": (1000.0, 200.0)}
        c.phase = NAV_WALK
        act = lambda *a, **kw: True
        ready = {"motion": True}
        for i in range(4):
            x, y = self.PING[i % 2]
            c._maybe_replan_stuck(ctx, 100.0 + i * 0.5,
                                  {"ok": True, "x": x, "y": y}, act, ready)
        self.assertGreaterEqual(len(c._stuck_box_hist), 2, "旧目标已积累乒乓样本")
        c._queue = [{"id": "green2_anchor", "kind": "xy", "xy": (300.0, 300.0)}]
        c._next_target()
        self.assertEqual((c._target or {}).get("id"), "green2_anchor")
        self.assertEqual(c._stuck_box_hist, [],
                         "目标 id 变化必须清空净进展/包围盒历史")
        before = c._stuck_replans
        c._maybe_replan_stuck(ctx, 102.0,
                              {"ok": True, "x": 182.0, "y": 356.0}, act, ready)
        self.assertEqual(c._stuck_replans, before,
                         "新目标首拍只有 1 个样本，旧目标乒乓不得串入")

    # ------------------------------------------------------------ ⑧ stall 无图标 → 不进门相位
    def test_stall_no_icon_blocks_door_phase(self):
        c, ctx = self._door_ctl(door_stall_max_dist_px=28.0)
        c._map_open = True
        c._stall_count = 2
        c._nearest_graph_door = lambda _obs: ((215.0, 354.0), 24.0)
        c._door_on_route = lambda _obs, _xy: True
        c._door_is_skipped = lambda _xy, _now: False
        c._scan_map_doors = lambda _ctx, _obs: []
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        obs = {"x": 208.0, "y": 354.0, "doors": []}
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, obs, 100.0),
                         "无全览关门图标 → stall 纯假设不得进开门相位")
        self.assertEqual(begun, [])
        self.assertIn("stall 门假设无图标证据 → 不进门相位", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ⑨ 有图标照旧 + D006 关旧行为
    def test_stall_with_icon_enters_and_d006_off_enters_without_icon(self):
        c, ctx = self._door_ctl(door_stall_max_dist_px=28.0)
        c._map_open = True
        c._stall_count = 2
        c._nearest_graph_door = lambda _obs: ((215.0, 354.0), 24.0)
        c._door_on_route = lambda _obs, _xy: True
        c._door_is_skipped = lambda _xy, _now: False
        calls = {"n": 0}

        def helper(_ctx, _obs, _now):
            calls["n"] += 1
            if calls["n"] == 1:
                return None                       # map 分支：路线前方无关门图标
            return {"xy": (215.0, 354.0), "dist": 10.0, "open": False}

        c._route_closed_map_door = helper
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        obs = {"x": 208.0, "y": 354.0, "doors": []}
        act = lambda *a, **kw: True
        self.assertTrue(c._maybe_begin_door(ctx, act, obs, 100.0))
        self.assertEqual(begun[-1][-1], "stall", "有图标证据 → 照旧进 stall 开门")

        c2, ctx2 = self._door_ctl(door_stall_max_dist_px=28.0,
                                  door_stall_require_icon_enabled=False)
        c2._map_open = True
        c2._stall_count = 2
        c2._nearest_graph_door = lambda _obs: ((215.0, 354.0), 24.0)
        c2._door_on_route = lambda _obs, _xy: True
        c2._door_is_skipped = lambda _xy, _now: False
        c2._scan_map_doors = lambda _ctx, _obs: []
        begun2 = []
        c2._begin_door = lambda *a, **k: (begun2.append(a), True)[1]
        self.assertTrue(c2._maybe_begin_door(ctx2, act, obs, 100.0))
        self.assertEqual(begun2[-1][-1], "stall",
                         "D006 关 → 无图标也照旧纯假设进 stall 相位（旧行为）")
        self.assertNotIn("stall 门假设无图标证据", "\n".join(ctx2.logs))


class FixB15StallDoorIconTests(unittest.TestCase):
    """2026-12-05 idv_b15_stall_door_icon：卡在「地图有门图标、图节点没登记」的门上。

    真机证据（2026-12-05 20:08 局撤离段）：20:22:13 结算「迷失」（exit 仍差 225px）。
    快照 `live_snaps/202135_060_stuck_replan.jpg`：玩家在 center 房南墙东南角
    （画布≈(455,390)），墙线上 (1140,597) 有白色双扇门小图标（全览、area≈104、
    `_scan_map_doors` 识别窗内）；但 `f1_nodes.json` 没有 `south_east → center`
    链接对应的 `center_south` door 节点 ⇒ `_nearest_graph_door` 永远找不到，且图标
    被 `_door_on_route` 垂距筛掉（下一路点在墙后）⇒ stall 兜底整段不成立，20 次
    开门额度一次没用。本类只测新分支；`config_overrides` 里开关默认关，旧用例不变。
    """

    OBS = {"ok": True, "x": 455.0, "y": 390.0}
    TARGET = (470.0, 430.0)            # 玩家→目标 ≈ (15,40)，墙后路点

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(door_stall_icon_enabled=True, door_stall_icon_px=28.0))
        c.update(cfg)
        return c

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(found=True), q_reader=FakeQ(),
            navigator=FakeNavigator(), clock=lambda: 100.0, log=ctx.log)
        c._map_open = True
        c._stall_count = 2                       # 连续两拍没动（已确认卡死）
        c._target = {"id": "exit", "kind": "xy", "xy": self.TARGET}
        c._nearest_graph_door = lambda _obs: (None, None)   # 图节点没登记这扇门
        c._door_on_route = lambda _obs, _xy: False          # 墙后路点 → 垂距闸筛掉
        c._door_is_skipped = lambda _xy, _now: False
        return c, ctx

    @staticmethod
    def _door_xy(dist=20.0, xy=(465.0, 405.0), open=False, area=18.0):
        return {"xy": xy, "screen": (1140.0, 597.0), "open": open,
                "dist": dist, "area": area, "angle": 0.0}

    # ------------------------------------------------------------ ① 20px 侧前方 → 开门
    def test_stall_icon_20px_ahead_enters_with_source(self):
        c, ctx = self._ctl()
        c._scan_map_doors = lambda _ctx, _obs: [self._door_xy()]
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertTrue(c._maybe_begin_door(ctx, act, self.OBS, 100.0))
        self.assertEqual(begun[-1][-1], "stall_icon")
        self.assertEqual(begun[-1][4], (465.0, 405.0))
        self.assertIn("卡死点旁有全览关门图标 20.0px（无图节点）→ 直接开门",
                      "\n".join(ctx.logs))

    # ------------------------------------------------------------ ② 已开的图标不碰
    def test_stall_icon_open_does_not_enter(self):
        c, ctx = self._ctl()
        c._scan_map_doors = lambda _ctx, _obs: [self._door_xy(open=True)]
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "全览图标是开门（已开）→ 按 F 会把门关回去")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ③ 已 skip 的门不碰
    def test_stall_icon_skipped_does_not_enter(self):
        c, ctx = self._ctl()
        c._door_is_skipped = lambda _xy, _now: True
        c._scan_map_doors = lambda _ctx, _obs: [self._door_xy()]
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "冷却期内的门不得重复进门相位")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ④ 40px 超出上限
    def test_stall_icon_40px_too_far_does_not_enter(self):
        c, ctx = self._ctl()
        c._scan_map_doors = lambda _ctx, _obs: [
            self._door_xy(dist=40.0, xy=(479.0, 430.0))]
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "40px > door_stall_icon_px=28 → 不进门相位")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ⑤ 有图节点照旧优先
    def test_stall_icon_graph_node_branch_still_first(self):
        c, ctx = self._ctl()
        c._nearest_graph_door = lambda _obs: ((465.0, 405.0), 20.0)
        c._door_on_route = lambda _obs, _xy: True
        # ① map 分支按真实 `_door_on_route` 会先命中；这里只验 ②/③ 的先后：
        #   用 helper 返回 None 模拟「没有路线前方关门图标」，让 ② 与 ③ 竞争。
        c._route_closed_map_door = lambda *_a: None
        c._scan_map_doors = lambda _ctx, _obs: [self._door_xy()]
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertTrue(c._maybe_begin_door(ctx, act, self.OBS, 100.0))
        self.assertEqual(begun[-1][-1], "stall",
                         "图节点门分支在前：source 必须是 stall 而非 stall_icon")
        self.assertNotIn("卡死点旁有全览关门图标", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ⑥ 背后图标不算
    def test_stall_icon_behind_does_not_enter(self):
        c, ctx = self._ctl()
        c._scan_map_doors = lambda _ctx, _obs: [
            self._door_xy(xy=(445.0, 375.0))]      # 相对向量 (-10,-15)，dot<0
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "门在玩家背后 → 不是路线前方候选")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ⑦ D006 关 → 不扫旧行为
    def test_stall_icon_d006_off_bytewise_old_behavior(self):
        c, ctx = self._ctl(door_stall_icon_enabled=False)
        scans = []
        c._scan_map_doors = lambda _ctx, _obs: (scans.append(1), [self._door_xy()])[1]
        c._route_closed_map_door = lambda *_a: None
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "D006 关 ⇒ 旧行为：直接 False")
        self.assertEqual(scans, [], "D006 关 ⇒ 连门图标都不扫（逐字节旧行为）")

    # ------------------------------------------------------------ ⑧ px=0 等价关闭
    def test_stall_icon_px_zero_disables_branch(self):
        c, ctx = self._ctl(door_stall_icon_px=0.0)
        scans = []
        c._scan_map_doors = lambda _ctx, _obs: (scans.append(1), [self._door_xy()])[1]
        c._route_closed_map_door = lambda *_a: None
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "door_stall_icon_px=0 ⇒ 关闭该分支")
        self.assertEqual(scans, [])

    # ------------------------------------------------------------ ⑨ 未累计卡死不扫门
    def test_stall_icon_requires_stall_count_not_scanned_every_tick(self):
        c, ctx = self._ctl()
        c._stall_count = 1                        # < door_stall_ticks(2)
        c._scan_map_doors = lambda _ctx, _obs: [self._door_xy()]
        c._route_closed_map_door = lambda *_a: None
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "只卡 1 拍 → 不得进新分支")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ⑩ 开门额度上限照旧
    def test_stall_icon_honours_door_open_count_cap(self):
        c, ctx = self._ctl()
        c._door_open_count = 20                   # door_max_count=20
        scans = []
        c._scan_map_doors = lambda _ctx, _obs: (scans.append(1), [self._door_xy()])[1]
        c._route_closed_map_door = lambda *_a: None
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "20 次/局额度已满 ⇒ 新增分支也不得开门")
        self.assertEqual(scans, [], "额度已满在最前面 return，不浪费门扫描")


class Fix215651Green35TrapTests(unittest.TestCase):
    """215651 绿3.5 困房级联 + 紫箱增量下限修复（D006 可回退）。

    真机证据（`215651.log`）：
      ① 22:02:41 绿3.5 内箱背包只 +1940（60→2000），旧 `chest_bag_looted_min_delta=1000`
         放行并误记「紫箱确认已开 1/2」→ 配额污染（真紫箱实测增量 7000~20000）；
      ② 22:02:47–22:03:05 green35_exit 卡死，旧分支直接放弃本房，人仍在房内；
         随后 green3_chest_nw/green4_se/statue/green4_sw 全部 same_spot 连环跳过，
         巡检清单 2 分钟烧光 → 缪斯未做、22:06:30 空手撤离。
    """

    RECT = (454.0, 94.0, 514.0, 120.0)
    INSIDE = (488.2, 108.1)
    GATE = (522.0, 105.0)

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(chest_confirm_min_purple_delta=5000.0,
                      green35_exit_recovery_enabled=True,
                      green35_exit_recovery_max=3,
                      same_spot_cascade_break_enabled=True,
                      green35_subroute_enabled=True))
        c.update(cfg)
        return c

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        nav = FakeNavigator()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda *_a: True, close_map_fn=lambda *_a: True,
            clock=lambda: 100.0, log=ctx.log)
        nav.dynamic_blocked = [(500.0, 108.0, 14.0)]
        return c, ctx

    def _trap(self, retries=0, obs=None):
        c, ctx = self._ctl()
        c._green35_active = True
        c._green35_chest_tid = "map_chest_10"
        c._green35_chest_xy = self.INSIDE
        c._target = {"id": "green35_exit", "kind": "xy", "xy": self.GATE}
        c._target_spec = "green35_exit"
        xy = obs or self.INSIDE
        c._last_obs = {"ok": True, "x": xy[0], "y": xy[1]}
        c._green35_exit_retries = retries
        return c, ctx

    # ------------------------------------------------------------ ① config 4 键默认
    def test_config_defaults_215651(self):
        g = config.GLOBAL_ROUTE
        self.assertEqual(float(g["chest_confirm_min_purple_delta"]), 5000.0)
        self.assertIs(g["green35_exit_recovery_enabled"], True)
        self.assertEqual(int(g["green35_exit_recovery_max"]), 3)
        self.assertIs(g["same_spot_cascade_break_enabled"], True)

    # ------------------------------------------- ② 1940（≥1000 <5000）→ 不占配额
    def test_low_purple_delta_1940_not_counted(self):
        c, ctx = self._ctl()
        c._chest_handoff_xy = self.INSIDE
        c._chest_handoff_bag = 60
        self.assertTrue(c.sync_backpack_peak(2000))
        self.assertEqual(c._purple_looted, 0, "增量 1940 < 紫箱下限 → 不占配额")
        self.assertEqual(c._purple_added, 0, "配额污染源：_purple_added 不得 +")
        self.assertIn(self.INSIDE, c._visited_chests, "仍须记 visited 防同坐标空转")
        self.assertIsNone(c._chest_handoff_xy, "不记交接基线生效")
        self.assertIn("紫箱确认增量 1940 低于紫箱下限 5000 → 不占配额（疑木箱/秘言箱）",
                      "\n".join(ctx.logs))
        self.assertNotIn("确认已开箱", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ③ 8000 → 照占
    def test_high_purple_delta_8000_counted(self):
        c, ctx = self._ctl()
        c._chest_handoff_xy = self.INSIDE
        c._chest_handoff_bag = 60
        self.assertTrue(c.sync_backpack_peak(8060))
        self.assertEqual(c._purple_looted, 1)
        self.assertIn(self.INSIDE, c._visited_chests)
        self.assertIn("背包价值 +8000（60→8060）→ 确认已开箱（1/2）",
                      "\n".join(ctx.logs))

    # ------------------------------------------------- ④ 下限=0 → 1940 照占（旧）
    def test_purple_delta_zero_keeps_old_behavior(self):
        c, ctx = self._ctl(chest_confirm_min_purple_delta=0.0)
        c._chest_handoff_xy = self.INSIDE
        c._chest_handoff_bag = 60
        self.assertTrue(c.sync_backpack_peak(2000))
        self.assertEqual(c._purple_looted, 1, "0.0 = 旧行为，+1940 照占")
        self.assertNotIn("低于紫箱下限", "\n".join(ctx.logs))

    # ---------------------------- ⑤ exit 卡死 + 人在 rect → 重试 +1，不放弃
    def test_exit_stuck_in_rect_retries_not_abandon(self):
        c, ctx = self._trap()
        self.assertTrue(c._green35_handle_skip(100.0, "stuck"))
        self.assertEqual(c._green35_exit_retries, 1)
        self.assertEqual((c._target or {}).get("id"), "green35_exit",
                         "重试仍须走 green35_exit 唯一出入口")
        self.assertEqual(c._navigator.dynamic_blocked, [], "须清动态阻塞圆")
        self.assertTrue(c._green35_active, "仍在房内 → 不得放弃本房")
        self.assertIn("exit 卡死强制重试 1/3", "\n".join(ctx.logs))

    # -------------------- ⑥ 重试耗尽 + 人在 rect → 放弃 + 强制转角标志
    def test_exit_retry_exhausted_in_rect_sets_force_turn(self):
        c, ctx = self._trap(retries=3)
        self.assertTrue(c._green35_handle_skip(100.0, "stuck"))
        self.assertFalse(c._green35_active)
        self.assertTrue(c._escape_force_turn_once,
                        "放弃但人仍在房内 → 下次卡死强制带转角逃生")
        self.assertIn("放弃本房但人仍在房内 → 下次卡死强制带转角逃生",
                      "\n".join(ctx.logs))

    # ------------------------ ⑦ 重试耗尽 + 人不在 rect → 放弃无标志
    def test_exit_retry_exhausted_outside_rect_no_flag(self):
        c, ctx = self._trap(retries=3, obs=(600.0, 300.0))
        self.assertTrue(c._green35_handle_skip(100.0, "stuck"))
        self.assertFalse(c._green35_active)
        self.assertFalse(c._escape_force_turn_once)
        self.assertNotIn("人仍在房内", "\n".join(ctx.logs))

    # -------------------------------------- ⑧ 完成 green35_exit → 重试清零
    def test_exit_complete_resets_retries(self):
        c, ctx = self._trap(retries=2)
        self.assertTrue(c._green35_complete_target(
            100.0, None, self.GATE, {"id": "green35_exit", "kind": "xy"},
            "green35_exit"))
        self.assertEqual(c._green35_exit_retries, 0)
        self.assertFalse(c._green35_active)

    # ---------------- ⑨ 同点连跳 3 后第 4 次 stuck → 熔断（不跳过/计数清零/标志）
    def test_same_spot_cascade_break_on_fourth_stuck(self):
        c, ctx = self._ctl()
        c._target = {"id": "green4_se", "kind": "xy", "xy": (370.0, 113.0)}
        c._last_obs = {"ok": True, "x": self.INSIDE[0], "y": self.INSIDE[1]}
        c._same_spot_skip_count = 3
        c._map_open = True
        c.phase = NAV_WALK
        handled, nxt = c._skip_target(100.0, "stuck")
        self.assertEqual((handled, nxt), (True, None))
        self.assertEqual(c._same_spot_skip_count, 0, "熔断须清零同点计数")
        self.assertTrue(c._escape_force_turn_once)
        self.assertEqual(c._stuck_replans, 0)
        self.assertNotIn("green4_se", c._failed, "熔断不得再记失败跳过")
        self.assertEqual((c._target or {}).get("id"), "green4_se",
                         "熔断不得换目标，下一拍走强制逃生")
        self.assertEqual(c._navigator.dynamic_blocked, [])
        self.assertIn("同点连环跳过熔断 → 清障+强制带转角逃生一次",
                      "\n".join(ctx.logs))

    # ------------- ⑩ 标志消费 → 3D 逃生 deep=False、转角 ±90 交替
    def test_force_turn_consumed_by_3d_escape(self):
        c, ctx = self._ctl()
        c._map_open = True
        c._stuck_side_flip = 0
        act = lambda *a, **kw: True
        ready = {"motion": True}
        obs = {"ok": True, "x": self.INSIDE[0], "y": self.INSIDE[1]}
        c._escape_force_turn_once = True
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 100.0, obs, act, ready, 1.0, 0.0, "escape_forced"))
        st = c._stuck_3d_state
        self.assertEqual(st["map_turn_deg"], 90.0, "强制转角第一拍 +90°")
        self.assertFalse(st["deep_retreat"], "强制逃生不得深进")
        self.assertFalse(c._escape_force_turn_once, "消费后必须清 False")
        self.assertEqual(c.phase, STUCK_3D_ESCAPE)
        self.assertFalse(c._map_open)
        # 第二次置位 → -90°（沿用 _stuck_side_flip 交替口径）
        c._escape_force_turn_once = True
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 101.0, obs, act, ready, 1.0, 0.0, "escape_forced"))
        self.assertEqual(c._stuck_3d_state["map_turn_deg"], -90.0)


class Fix223804DoorCornerTests(unittest.TestCase):
    """2026-12-04 223804 门框角卡死 + same_spot 直退「往回走」修复（D006 三组开关）。

    真机证据（`223804.log` 22:41–22:46）：
      ① 关门挡路 (452.7,254.1) 逼近键恒单键连走 10 步，复核距门 36.8px 无进展；
         扫视 8×45° 无提示（人仍在 door_interact_px=24 交互窗外，气泡不出），
         盲按 F 必空按 → 6s+ 白耗后 timeout（第二扇门同形态再 timeout）；
      ② 同点 same_spot 深退（地图转角 0.0°/-118.6°）在窄房即用户所见「往回走」。
    覆盖 F1 侧滑脱角 / F2 窗外禁盲 F / F3 同点带转角逃生，全部 D006 可回退。
    """

    DOOR = (300.0, 400.0)

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            door_approach_verify=True, door_interact_px=24.0,
            door_approach_verify_no_progress_break=True,
            door_verify_progress_px=3.0,
            door_approach_rounds=2, door_approach_steps=3,
            door_approach_max_steps=24, door_approach_step_px=4.0,
            door_approach_step_sec=0.0, door_prompt_wait_sec=0.0,
            door_sweep_enabled=True, door_sweep_views=2, door_sweep_deg=45.0,
            door_sweep_settle_sec=0.0, door_sweep_settle_after_turn=True,
            door_phase_timeout_sec=0.0, door_blind_f_enabled=False,
            door_blind_f_stall_enabled=False, door_blind_f_wait_sec=0.0,
            door_corner_slide_enabled=True, door_corner_slide_steps=3,
            door_corner_slide_rounds=2, door_blind_f_require_window=True,
            same_spot_turn_escape_enabled=True,
            live_snap_enabled=False, door_scan_enabled=False,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_replan_max=3,
            stuck_box_sec=0.0, stuck_side_step_sec=0.0,
            stuck_obstacle_radius_px=0.0,
            stuck_3d_escape_enabled=True, stuck_3d_trigger_replan=2,
            stuck_3d_narrow_escalate=True, stuck_3d_same_spot_px=24.0,
            stuck_3d_max_probes=3, stuck_3d_step_sec=0.0,
            stuck_3d_backoff_sec=0.0, stuck_3d_timeout_sec=10.0,
            stuck_3d_door_check_enabled=False, door_cooldown_sec=0.0,
        ))
        c.update(cfg)
        return c

    def _ctl(self, *, aligner=None, **cfg):
        ctx = FakeCtx()
        closed = []
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=aligner or FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0, log=ctx.log)
        c._close_calls = closed
        return c, ctx

    def _door_state(self, c):
        c.phase = DOOR_OPEN
        c._target = {"id": "room", "kind": "xy", "xy": (400.0, 400.0)}
        c._map_open = False
        c._door_source = "map"
        c._door_target_canvas = self.DOOR
        c._door_from_xy = (250.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_t0 = 0.0
        c._door_next_at = 0.0
        c._door_pressed = False
        c._door_blind_pressed = False
        c._door_swept = False
        c._door_sweep_left = 0
        c._door_approach_rounds = 0
        c._door_verify_last_dist = None
        c._door_slide_rounds = 0
        c._door_slide_extra = 0
        c._door_slide_flip = 0

    @staticmethod
    def _rec_act(rec):
        """记录 label；`_hold_keys` 只记录不执行（零睡眠），其余照常执行。"""
        def act(ctx, label, ready, fn=None, *a, **kw):
            rec.append(label)
            if fn is not None and fn is not _hold_keys:
                fn(*a, **kw)
            return True
        return act

    # ------------------------------------------------------------ ① config 5 键默认
    def test_config_defaults_223804(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["door_corner_slide_enabled"], True)
        self.assertEqual(int(g["door_corner_slide_steps"]), 3)
        self.assertEqual(int(g["door_corner_slide_rounds"]), 2)
        self.assertIs(g["door_blind_f_require_window"], True)
        self.assertIs(g["same_spot_turn_escape_enabled"], True)

    # ----------------------- ② 无进展 → 侧滑改善 → 回 approach 续逼近
    def test_no_progress_slide_improves_back_to_approach(self):
        aligner = _SeqAligner([(250.0, 400.0), (280.0, 400.0)])
        c, ctx = self._ctl(aligner=aligner)
        self._door_state(c)
        c._door_verify_last_dist = 50.0          # 上一轮 50px，本轮仍 50px → 无进展
        rec = []
        c.tick(ctx, 100.0, self._rec_act(rec), {"motion": True, "nav_map": True})
        self.assertEqual(c._door_approach_rounds, 1)
        self.assertEqual(c._door_slide_rounds, 1, "一轮侧滑含左右两侧尝试")
        self.assertEqual(c._door_slide_extra, 1, "改善后复核预算 +1")
        self.assertEqual(c._door_stage, "approach")
        self.assertGreaterEqual(c._door_steps_left, 1, "按新距离重算步数继续逼近")
        self.assertEqual(c._door_from_xy, (280.0, 400.0), "更新为新复核坐标")
        self.assertEqual(c.phase, DOOR_OPEN)
        self.assertTrue(any("门框角侧滑" in s for s in rec), rec)
        self.assertIn("门逼近侧滑脱角：侧 左 距门 50.0→20.0", "\n".join(ctx.logs))
        self.assertNotIn(("turn_deg", 45.0), ctx.motion.events,
                         "侧滑有进展不得直接落扫视")

    # ----------------------- ③ 两侧均无改善 → 恢复旧路径落扫视
    def test_slide_both_sides_no_gain_falls_to_sweep(self):
        aligner = _SeqAligner([(250.0, 400.0), (250.0, 400.0), (250.0, 400.0)])
        c, ctx = self._ctl(aligner=aligner)
        self._door_state(c)
        c._door_verify_last_dist = 50.0
        rec = []
        c.tick(ctx, 100.0, self._rec_act(rec), {"motion": True, "nav_map": True})
        self.assertEqual(c._door_slide_rounds, 1, "一次侧滑轮含左右两侧")
        self.assertEqual(c._door_slide_extra, 0)
        text = "\n".join(rec)
        self.assertIn("门框角侧滑左", text)
        self.assertIn("门框角侧滑右", text)
        self.assertIn(("turn_deg", 45.0), ctx.motion.events, "无改善须落扫视")
        self.assertEqual(c._door_stage, "sweep")
        self.assertIn("两侧均无改善 → 进扫视", "\n".join(ctx.logs))
        self.assertIn("门逼近侧滑脱角：侧 右 距门 50.0→50.0", "\n".join(ctx.logs))

    # --------------------------------------------- ④ 侧滑总轮数上限防死循环
    def test_slide_rounds_cap_limits_attempts(self):
        aligner = _SeqAligner([(250.0, 400.0)])
        c, ctx = self._ctl(aligner=aligner, door_corner_slide_rounds=1)
        self._door_state(c)
        c._door_slide_rounds = 1                 # 本门已用满侧滑轮数
        c._door_verify_last_dist = 50.0
        rec = []
        c.tick(ctx, 100.0, self._rec_act(rec), {"motion": True, "nav_map": True})
        self.assertEqual(c._door_slide_rounds, 1, "不得超额侧滑")
        self.assertFalse(any("门框角侧滑" in s for s in rec), rec)
        self.assertIn(("turn_deg", 45.0), ctx.motion.events, "超额直接落扫视")

    # ----------------------------- ⑤ 窗外盲 F 抑制（有复核距离 37px > 24px）
    def test_blind_f_suppressed_out_of_window(self):
        c, ctx = self._ctl(door_blind_f_enabled=True, door_sweep_enabled=False,
                           door_approach_verify=False)
        self._door_state(c)
        c._door_verify_last_dist = 37.0
        c.tick(ctx, 100.0, self._rec_act([]), {"motion": True})
        self.assertNotIn(("key_tap", "f"), ctx.inp.events,
                         "交互窗外盲按 F 必空按，必须抑制")
        self.assertIsNone(c._door_stage)
        self.assertEqual(c.phase, NAV_OPEN)
        logs = "\n".join(ctx.logs)
        self.assertIn("盲按 F 抑制：距门 37.0px 在交互窗外", logs)
        self.assertIn("开门相位结束（out_of_window）", logs)
        self.assertTrue(c._door_skips, "抑制后仍须记同门 skip，防原地重试")

    # ------------------------- ⑥ 无复核距离（None）→ 保持旧盲按行为逐字节
    def test_blind_f_without_verify_distance_still_presses(self):
        c, ctx = self._ctl(door_blind_f_enabled=True, door_sweep_enabled=False,
                           door_approach_verify=False)
        self._door_state(c)
        c._door_verify_last_dist = None
        c.tick(ctx, 100.0, self._rec_act([]), {"motion": True})
        self.assertIn(("key_tap", "f"), ctx.inp.events, "无距离信息 = 旧盲按")
        self.assertTrue(c._door_pressed)
        self.assertEqual(c._door_stage, "pressed")
        self.assertNotIn("盲按 F 抑制", "\n".join(ctx.logs))

    # ----------------------------- ⑦ D006 关窗外禁盲 → 有距离也按旧盲按
    def test_blind_f_require_window_off_restores_blind(self):
        c, ctx = self._ctl(door_blind_f_enabled=True, door_sweep_enabled=False,
                           door_approach_verify=False,
                           door_blind_f_require_window=False)
        self._door_state(c)
        c._door_verify_last_dist = 37.0
        c.tick(ctx, 100.0, self._rec_act([]), {"motion": True})
        self.assertIn(("key_tap", "f"), ctx.inp.events, "D006 关 = 旧盲按")
        self.assertNotIn("盲按 F 抑制", "\n".join(ctx.logs))

    # --------------------- ⑧ same_spot 开关开 → deep=False、±90° 交替
    def test_same_spot_on_uses_turn_escape_not_deep(self):
        from core import global_route as gr

        c, ctx = self._ctl()
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        c._last_stuck_skip_xy = (441.0, 285.0)
        c._same_spot_skip_count = 1
        c._stuck_side_flip = 0
        obs = {"ok": True, "x": 441.0, "y": 285.0, "scale": 1.0}
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(
                ctx, 104.5, obs, act, {"motion": True}))
        st = c._stuck_3d_state
        self.assertIsInstance(st, dict)
        self.assertEqual(st.get("reason"), "same_spot_turn")
        self.assertFalse(st.get("deep_retreat"), "同点改带转角，不得深退")
        self.assertEqual(st.get("map_turn_deg"), 90.0, "沿用 _stuck_side_flip 奇偶")
        self.assertEqual(c.phase, STUCK_3D_ESCAPE)
        self.assertIn("地图转角=90.0° 深进=False", "\n".join(ctx.logs))
        # 第二次 direct：非一次性，继续 ±90 交替（-90°）
        c._map_open = True
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 106.0, obs, act, {"motion": True}, 0.0, 0.0,
            "same_spot_turn"))
        self.assertEqual(c._stuck_3d_state["map_turn_deg"], -90.0)
        self.assertFalse(c._stuck_3d_state["deep_retreat"])

    # ------------------------- ⑨ D006 关 → 旧 deep=True / reason=same_spot
    def test_same_spot_off_keeps_deep_retreat(self):
        from core import global_route as gr

        c, ctx = self._ctl(same_spot_turn_escape_enabled=False)
        c._map_open = True
        c.phase = NAV_WALK
        c._target = {"id": "green4_north", "kind": "xy", "xy": (350.0, 48.0)}
        c._last_stuck_skip_xy = (441.0, 285.0)
        obs = {"ok": True, "x": 441.0, "y": 285.0, "scale": 1.0}
        act = lambda *a, **kw: True
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, obs, act, {"motion": True}))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(
                ctx, 104.5, obs, act, {"motion": True}))
        st = c._stuck_3d_state
        self.assertEqual(st.get("reason"), "same_spot")
        self.assertTrue(st.get("deep_retreat"), "D006 关 = 旧深退逐字节")
        self.assertEqual(st.get("map_turn_deg"), 0.0)
        self.assertIn(" · 同点", "\n".join(ctx.logs))

    # ------------------- ⑩ escape_forced / narrow_guard 不受 F3 影响
    def test_forced_turn_and_narrow_guard_unaffected(self):
        c, ctx = self._ctl()
        obs = {"ok": True, "x": 441.0, "y": 285.0, "scale": 1.0}
        act = lambda *a, **kw: True
        c._map_open = True
        c._stuck_side_flip = 0
        c._escape_force_turn_once = True
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 100.0, obs, act, {"motion": True}, 1.0, 0.0, "escape_forced"))
        st = c._stuck_3d_state
        self.assertEqual(st.get("reason"), "escape_forced")
        self.assertFalse(st.get("deep_retreat"))
        self.assertEqual(st.get("map_turn_deg"), 90.0)
        self.assertFalse(c._escape_force_turn_once, "一次性标志仍须消费清零")

        c._map_open = True
        self.assertTrue(c._begin_stuck_3d_escape(
            ctx, 101.0, obs, act, {"motion": True}, 1.0, 0.0,
            "narrow_guard", deep_retreat=True))
        st = c._stuck_3d_state
        self.assertEqual(st.get("reason"), "narrow_guard")
        self.assertTrue(st.get("deep_retreat"), "窄道升级仍深退，F3 不改")
        self.assertEqual(st.get("map_turn_deg"), 0.0, "窄道分支不走 ±90 固定转角")

    # --------------------- ⑪ 旧用例全局 overrides 显式 False/0 保旧行为
    def test_global_overrides_explicit_off_keep_old_behavior(self):
        self.assertIs(config_overrides["door_corner_slide_enabled"], False)
        self.assertIs(config_overrides["door_blind_f_require_window"], False)
        self.assertIs(config_overrides["same_spot_turn_escape_enabled"], False)
        aligner = _SeqAligner([(250.0, 400.0)])
        c, ctx = self._ctl(
            aligner=aligner, door_corner_slide_enabled=False,
            door_blind_f_require_window=False, same_spot_turn_escape_enabled=False)
        self._door_state(c)
        c._door_verify_last_dist = 50.0
        rec = []
        c.tick(ctx, 100.0, self._rec_act(rec), {"motion": True, "nav_map": True})
        self.assertFalse(any("门框角侧滑" in s for s in rec),
                         "D006 关 → 无进展直接落扫视（旧行为）")
        self.assertIn(("turn_deg", 45.0), ctx.motion.events)


class Fix012126ChestPocketTests(unittest.TestCase):
    """fix012126：绿3 东南边缘箱漏箱三键修复（D006 可回退）。

    ① chest_pocket_clear_*：箱点家具口袋清圆（仅动态注入圆，墙/静态不动）。
    ② chest_intercept_quota_counts_confirmed：名额按确认开箱消耗，最终失败归还。
    ③ chest_hunt_icon_first：补猎先注入「已插队未开箱」账本坐标，再锚点兜底。
    """

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update({
            "chest_pocket_clear_enabled": True,
            "chest_pocket_clear_radius_px": 45.0,
            "chest_pocket_clear_min_gate": 2,
            "chest_intercept_quota_counts_confirmed": True,
            "chest_hunt_icon_first": True,
        })
        c.update(cfg)
        return c

    def _ctl(self, nav=None, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _pocket_ctl(self, target_id="map_chest_9", **cfg):
        nav = FakeNavigator()
        nav.dynamic_blocked = [(310.0, 310.0, 14.0), (500.0, 500.0, 14.0)]
        c, ctx = self._ctl(nav=nav, **cfg)
        c._target = {"id": target_id, "kind": "xy", "xy": (300.0, 300.0),
                     "screen_xy": (1200, 540)}
        c._target_spec = target_id
        c._target_t0 = 100.0
        c._stuck_replans = 1
        c._stuck_origin = (500.0, 300.0)
        c._stuck_anchor = None
        c._stuck_since = 0.0
        c._need_goal = False
        return c, ctx, nav

    def _gate_hit(self, c, ctx, now, y):
        obs = {"ok": True, "x": 500.0, "y": y, "scale": 1.0,
               "player_screen": (960.0, 540.0)}
        act = lambda *a, **kw: True
        return c._maybe_replan_stuck(ctx, now, obs, act, {"motion": True})

    def _chest_ctl(self, **cfg):
        c, ctx = self._ctl(**cfg)
        c._target = {"id": "wood_1", "kind": "xy", "xy": (100.0, 100.0)}
        c._target_spec = "wood_1"
        c._need_goal = False
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0), "view": "fullview"}
        c._map_reader = FakeMapReader(chests=[
            {"center": (1200, 540), "score": 0.9}])
        return c, ctx

    # ------------------------------ ① 键默认值与旧用例 D006 回退
    def test_config_new_keys_default_true(self):
        self.assertIs(config.GLOBAL_ROUTE["chest_pocket_clear_enabled"], True)
        self.assertEqual(config.GLOBAL_ROUTE["chest_pocket_clear_radius_px"], 45.0)
        self.assertEqual(config.GLOBAL_ROUTE["chest_pocket_clear_min_gate"], 2)
        self.assertIs(
            config.GLOBAL_ROUTE["chest_intercept_quota_counts_confirmed"], True)
        self.assertIs(config.GLOBAL_ROUTE["chest_hunt_icon_first"], True)

    def test_legacy_overrides_explicit_false(self):
        self.assertIs(config_overrides["chest_pocket_clear_enabled"], False)
        self.assertIs(
            config_overrides["chest_intercept_quota_counts_confirmed"], False)
        self.assertIs(config_overrides["chest_hunt_icon_first"], False)

    # ------------------------------ ② 箱点口袋清圆
    def test_pocket_clear_fires_at_min_gate_and_logs(self):
        c, ctx, nav = self._pocket_ctl()
        self._gate_hit(c, ctx, 100.0, 330.0)      # 第 1 次：未到门槛
        self.assertEqual(c._chest_pocket_gate_hits, 1)
        self.assertEqual(len(nav.dynamic_blocked), 2)
        self._gate_hit(c, ctx, 100.5, 360.0)      # 第 2 次：清圆
        self.assertEqual(nav.dynamic_blocked, [(500.0, 500.0, 14.0)])
        self.assertEqual(c._chest_pocket_gate_hits, 0)
        self.assertEqual(c._stuck_replans, 0)
        self.assertIsNone(c._stuck_origin)
        self.assertTrue(c._need_goal)
        self.assertFalse(c._preserve_obstacles_next,
                         "清圆后不得再续保旧圆")
        self.assertIn("箱点家具口袋清圆", "\n".join(ctx.logs))
        self.assertIn("箱点家具口袋清圆", ctx.logs[-1],
                      "清圆当拍不再打旧「续保」日志")
        self.assertEqual(
            sum("续保家具阻塞圆" in s for s in ctx.logs), 1,
            "仅第 1 次未到门槛时保留旧日志")

    def test_pocket_clear_keeps_far_and_persistent_circles(self):
        c, ctx, nav = self._pocket_ctl()
        nav.persistent_blocked = [(300.0, 300.0, 20.0)]
        self._gate_hit(c, ctx, 100.0, 330.0)
        self._gate_hit(c, ctx, 100.5, 360.0)
        self.assertEqual(nav.dynamic_blocked, [(500.0, 500.0, 14.0)])
        self.assertEqual(nav.persistent_blocked, [(300.0, 300.0, 20.0)],
                         "只动动态注入圆，persistent/墙不动")

    def test_pocket_non_chest_target_unchanged(self):
        c, ctx, nav = self._pocket_ctl(target_id="wood_1")
        self._gate_hit(c, ctx, 100.0, 330.0)
        self._gate_hit(c, ctx, 100.5, 360.0)
        self._gate_hit(c, ctx, 101.0, 390.0)
        self.assertEqual(len(nav.dynamic_blocked), 2)
        self.assertEqual(c._chest_pocket_gate_hits, 0)
        self.assertTrue(c._preserve_obstacles_next,
                        "非箱目标/开关关仍走旧「续保家具圆」")
        self.assertFalse(any("箱点家具口袋清圆" in s for s in ctx.logs))

    def test_pocket_clear_once_per_target(self):
        c, ctx, nav = self._pocket_ctl()
        self._gate_hit(c, ctx, 100.0, 330.0)
        self._gate_hit(c, ctx, 100.5, 360.0)
        self.assertEqual(
            sum("箱点家具口袋清圆" in s for s in ctx.logs), 1)
        # 同一目标再卡：同点只清一次，圆不再被清（回归旧 skip 链）。
        nav.dynamic_blocked = [(310.0, 310.0, 14.0)]
        c._stuck_replans = 1
        c._stuck_origin = (500.0, 300.0)
        c._stuck_anchor = (500.0, 330.0)
        c._stuck_since = 200.0
        c._need_goal = False
        self._gate_hit(c, ctx, 200.0, 330.0)
        self._gate_hit(c, ctx, 200.5, 360.0)
        self.assertEqual(nav.dynamic_blocked, [(310.0, 310.0, 14.0)])
        self.assertEqual(
            sum("箱点家具口袋清圆" in s for s in ctx.logs), 1)
        self.assertEqual(c._chest_pocket_gate_hits, 2)

    def test_pocket_gate_counter_resets_on_target_change(self):
        c, ctx, nav = self._pocket_ctl()
        self._gate_hit(c, ctx, 100.0, 330.0)
        self.assertEqual(c._chest_pocket_gate_hits, 1)
        c._target = {"id": "map_chest_10", "kind": "xy",
                     "xy": (300.0, 300.0)}   # 同坐标、不同目标 id
        self._gate_hit(c, ctx, 100.5, 360.0)
        self.assertEqual(c._chest_pocket_gate_hits, 1,
                         "换目标必须重新累计，不能跨箱凑门槛")
        self.assertEqual(len(nav.dynamic_blocked), 2)
        self.assertFalse(any("箱点家具口袋清圆" in s for s in ctx.logs))

    def test_pocket_clear_switch_off_keeps_old_behavior(self):
        c, ctx, nav = self._pocket_ctl(chest_pocket_clear_enabled=False)
        self._gate_hit(c, ctx, 100.0, 330.0)
        self._gate_hit(c, ctx, 100.5, 360.0)
        self._gate_hit(c, ctx, 101.0, 390.0)
        self.assertEqual(len(nav.dynamic_blocked), 2)
        self.assertEqual(c._chest_pocket_gate_hits, 0)
        self.assertTrue(c._preserve_obstacles_next,
                        "非箱目标/开关关仍走旧「续保家具圆」")
        self.assertFalse(any("箱点家具口袋清圆" in s for s in ctx.logs))
        self.assertIn("续保家具阻塞圆", "\n".join(ctx.logs))

    # ------------------------------ ③ 名额按确认开箱消耗
    def test_quota_slot_registered_and_log_uses_confirmed(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        self.assertEqual(c._target["id"], "map_chest_1")
        self.assertEqual(c._purple_added, 1)
        self.assertEqual(len(c._quota_slots), 1)
        slot = c._quota_slots[0]
        self.assertEqual(slot["id"], "map_chest_1")
        self.assertEqual(slot["xy"], (540.0, 400.0))
        self.assertIs(slot["counted"], True)
        self.assertIn("本局 0/2", "\n".join(ctx.logs),
                      "新口径日志 x=已确认数（未确认=0）")

    def test_quota_refund_on_target_timeout(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        c._skip_target(100.0, "target_timeout")
        self.assertEqual(c._purple_added, 0)
        self.assertEqual(c._purple_looted, 0)
        self.assertEqual(c._quota_slots, [])
        self.assertEqual(c._quota_remaining(), 2)
        self.assertIn("归还名额", "\n".join(ctx.logs))

    def test_quota_refund_on_retry_exhausted(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        c._chest_retry["map_chest_1"] = 1
        c._complete_target(100.0, looted=False)
        self.assertEqual(c._purple_added, 0)
        self.assertEqual(c._quota_slots, [])
        self.assertEqual(c._quota_remaining(), 2)

    def test_quota_refund_keeps_confirmed_floor(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        c._purple_looted = 1
        c._purple_added = 1
        c._skip_target(100.0, "target_timeout")
        self.assertEqual(c._purple_added, 1, "归还不得低于已确认开箱数")
        self.assertEqual(c._purple_looted, 1)
        self.assertEqual(c._quota_slots, [])

    def test_quota_confirmed_cap_allows_after_tentative_two(self):
        c, ctx = self._chest_ctl()
        c._purple_added = 2        # 旧口径已满：失败箱的插队次数还占着
        c._purple_looted = 1       # 但确认只开了 1 个
        c._intercept_chests(ctx)
        self.assertEqual(c._target["id"], "map_chest_1",
                         "确认口径还剩 1 名额 ⇒ 仍可插队")
        self.assertEqual(len(c._quota_slots), 1)
        self.assertIn("本局 1/2", "\n".join(ctx.logs))

    def test_quota_off_legacy_counts_intercepts(self):
        c, ctx = self._chest_ctl(
            chest_intercept_quota_counts_confirmed=False)
        c._intercept_chests(ctx)
        self.assertEqual(c._target["id"], "map_chest_1")
        self.assertEqual(c._purple_added, 1)
        self.assertEqual(c._quota_slots, [], "D006 关：不建名额槽")
        self.assertIn("本局 1/2", "\n".join(ctx.logs),
                      "旧口径日志 x=插队次数")

    def test_quota_same_chest_requeue_no_extra(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        # 同箱再次出现：184617 补插队一次不耗名额，也不另建槽。
        c._target = {"id": "wood_1", "kind": "xy", "xy": (100.0, 100.0)}
        c._target_spec = "wood_1"
        c._intercept_chests(ctx)
        self.assertEqual(c._purple_added, 1)
        self.assertEqual(len(c._quota_slots), 1)
        self.assertEqual(c._chest_requeue_counts.get(0), 1)

    def test_quota_confirmed_release_on_loot(self):
        c, ctx = self._chest_ctl()
        c._intercept_chests(ctx)
        c._mark_chest_looted_confirmed((540.0, 400.0), 0, 9000)
        self.assertEqual(c._purple_looted, 1)
        self.assertEqual(c._purple_added, 1)
        self.assertEqual(c._quota_slots, [])
        self.assertEqual(c._quota_remaining(), 1)
        self.assertTrue(any(
            math.hypot(540.0 - p[0], 400.0 - p[1]) <= 35.0
            for p in c._looted_chest_coords))

    def test_quota_low_delta_wood_box_returns_slot(self):
        c, ctx = self._chest_ctl(chest_confirm_min_purple_delta=5000.0)
        c._intercept_chests(ctx)
        c._mark_chest_looted_confirmed((540.0, 400.0), 0, 1940)
        self.assertEqual(c._purple_looted, 0)
        self.assertEqual(c._purple_added, 0,
                         "木箱/秘言箱不占紫箱名额 → 归还")
        self.assertEqual(c._quota_slots, [])
        self.assertEqual(c._quota_remaining(), 2)

    # ------------------------------ ④ 补猎图标优先
    def _hunt_ctl(self, **cfg):
        c, ctx = self._ctl(chest_quota_hunt_enabled=True,
                           purple_patrol_route_enabled=True,
                           room_loop_enabled=True,
                           simple_route_enabled=False,
                           inventory_enabled=False, **cfg)
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 1000.0
        c._hunt_used = False
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0}
        return c, ctx

    def test_full_bug_chain_refund_then_icon_hunt(self):
        """复刻 012126：绿3 边缘箱超时放弃 → 绿4 确认 → 补猎仍先回绿3 箱点。"""
        c, ctx = self._hunt_ctl(
            purple_patrol_targets=[("green1_chest_nw", (200.0, 100.0))],
            purple_chest_exclude_rects=[])
        c._purple_looted = 0
        c._purple_added = 0
        # 补猎锚点仍在队列 → 超时 skip 后先走锚点，不提前启动补猎。
        c._queue = [{"id": "green1_chest_nw", "kind": "xy",
                     "xy": (200.0, 100.0)}]
        self._chest_ctl_obs(c)
        c._map_reader = FakeMapReader(chests=[
            {"center": (1200, 540), "score": 0.9}])
        c._target = {"id": "wood_1", "kind": "xy", "xy": (100.0, 100.0)}
        c._intercept_chests(ctx)                 # 绿3 箱 A=(540,400)
        self.assertTrue(c._target["id"].startswith("map_chest_"))
        c._skip_target(100.0, "target_timeout")  # A 未开箱 → 归还名额
        self.assertEqual(c._purple_added, 0)
        self.assertIn((540.0, 400.0), c._pending_unlooted_chests)
        # 绿4 箱 B=(640,500) 检出并确认开箱 → 配额 1/2。
        c._map_reader = FakeMapReader(chests=[
            {"center": (1300, 640), "score": 0.9}])
        c._intercept_chests(ctx)
        c._mark_chest_looted_confirmed((640.0, 500.0), 0, 9000)
        self.assertEqual(c._purple_looted, 1)
        self.assertEqual(c._quota_remaining(), 1)
        self.assertEqual(c._quota_slots, [])
        # 锚点尽 → 补猎必须先回 A，而不是纯锚点。
        c._target = None
        c._queue = []
        c._hunt_used = False
        self.assertTrue(c._maybe_start_chest_hunt(100.0))
        self.assertEqual(c._queue[0]["xy"], (540.0, 400.0))

    def _chest_ctl_obs(self, c):
        c._last_obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                       "player_screen": (960.0, 540.0), "view": "fullview"}

    def test_hunt_icon_first_prefers_pending_timeout_chest(self):
        c, ctx = self._hunt_ctl(
            purple_patrol_targets=[
                ("green1_chest_nw", (200.0, 100.0)),
                ("green1_chest_ne", (800.0, 100.0)),
                ("green2_chest_sw", (900.0, 500.0)),
            ],
            purple_chest_exclude_rects=[])
        c._pending_unlooted_chests = [(540.0, 400.0)]
        # 模拟 target_timeout skip 把它写进 visited_chests：不得因此排除。
        c._visited_chests = [(540.0, 400.0)]
        c._failed = {"green1_chest_nw": "stuck",
                     "green1_chest_ne": "target_timeout"}
        self.assertTrue(c._maybe_start_chest_hunt(100.0))
        q = c._queue
        self.assertEqual(q[0]["xy"], (540.0, 400.0),
                         "未开箱插队箱坐标必须先注入")
        self.assertEqual(q[0]["id"], "map_chest_h1")
        self.assertIn((200.0, 100.0), [t["xy"] for t in q],
                      "skip(stuck) 一次的锚点不被排除")
        self.assertNotIn((800.0, 100.0), [t["xy"] for t in q],
                         "target_timeout 锚点仍排除")
        self.assertIn("图标 1 + 锚点 2", "\n".join(ctx.logs))

    def test_hunt_anchor_fallback_without_pending(self):
        c, ctx = self._hunt_ctl(
            purple_patrol_targets=[
                ("green1_chest_nw", (200.0, 100.0)),
                ("green1_chest_ne", (800.0, 100.0)),
            ],
            purple_chest_exclude_rects=[])
        c._pending_unlooted_chests = []
        self.assertTrue(c._maybe_start_chest_hunt(100.0))
        self.assertEqual(c._queue[0]["xy"], (200.0, 100.0))
        self.assertEqual(len(c._queue), 2)

    def test_hunt_stuck_skipped_anchor_not_excluded(self):
        c, ctx = self._hunt_ctl(
            purple_patrol_targets=[
                ("green1_chest_nw", (200.0, 100.0)),
                ("green1_chest_ne", (800.0, 100.0)),
                ("green2_chest_sw", (900.0, 500.0)),
            ],
            purple_chest_exclude_rects=[])
        c._pending_unlooted_chests = []
        c._failed = {"green1_chest_nw": "stuck",
                     "green1_chest_ne": "target_timeout"}
        self.assertTrue(c._maybe_start_chest_hunt(100.0))
        xys = [t["xy"] for t in c._queue]
        self.assertIn((200.0, 100.0), xys)
        self.assertNotIn((800.0, 100.0), xys)

    def test_hunt_icon_first_off_legacy_anchor_only(self):
        c, ctx = self._hunt_ctl(
            chest_hunt_icon_first=False,
            purple_patrol_targets=[
                ("green1_chest_nw", (200.0, 100.0)),
                ("green1_chest_ne", (800.0, 100.0)),
            ],
            purple_chest_exclude_rects=[])
        c._pending_unlooted_chests = [(540.0, 400.0)]
        c._visited_chests = [(540.0, 400.0)]
        self.assertTrue(c._maybe_start_chest_hunt(100.0))
        self.assertEqual(c._queue[0]["xy"], (200.0, 100.0))
        self.assertNotIn((540.0, 400.0), [t["xy"] for t in c._queue])
        self.assertIn("配额补猎 2 房（剩余 900s）", "\n".join(ctx.logs))


class FixB8RunRefreshMapCycleTests(unittest.TestCase):
    """fix_b8：开图期稳定走路自愈 —— 关图→补右键→再开图（D006 可回退）。

    真机 journal_20261205_144828：全部路线导航都在开图走路，地图覆盖层吞鼠标，
    旧 `_map_open` 早退让补右键路径整局失效（移动态=奔跑 0 次、~12-17px/s）。
    """

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update({
            "run_refresh_map_close_enabled": True,
            "run_refresh_walk_sec": 6.0,
            "run_refresh_cooldown_sec": 20.0,
            # fix_b8v2：旧用例显式保持 b8 行为；图标权威用例单独开启。
            "run_refresh_icon_check_enabled": False,
        })
        c.update(cfg)
        return c

    def _ctl(self, *, run_icon_reader=None, **cfg):
        ctx = FakeCtx()
        self.seq = []

        def close_fn(_c, _a):
            self.seq.append("close")
            return True

        def open_fn(_c, _a):
            self.seq.append("open")
            return True

        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            run_icon_reader=run_icon_reader,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _act(self):
        def _call(_ctx, what, _ready, fn=None, *a, **kw):
            self.seq.append(("act", what))
            if fn is not None:
                fn(*a, **kw)
            return True
        return _call

    def _walk_ctl(self, *, run_icon_reader=None, **cfg):
        c, ctx = self._ctl(run_icon_reader=run_icon_reader, **cfg)
        c.phase = NAV_WALK
        c._map_open = True
        c._run_walk_since = 93.0
        c._run_walk_last_at = 93.0
        c._run_retry_at = 0.0
        return c, ctx

    # ------------------------------ 键默认值 / 旧用例回退
    def test_config_new_keys_default_on_legacy_off(self):
        self.assertIs(config.GLOBAL_ROUTE["run_refresh_map_close_enabled"], True)
        self.assertEqual(config.GLOBAL_ROUTE["run_refresh_walk_sec"], 6.0)
        self.assertEqual(config.GLOBAL_ROUTE["run_refresh_cooldown_sec"], 20.0)
        self.assertIs(config.GLOBAL_ROUTE["run_refresh_icon_check_enabled"], True)
        self.assertIs(config_overrides["run_refresh_map_close_enabled"], False)
        self.assertIs(config_overrides["run_refresh_icon_check_enabled"], False)

    # ------------------------------ fix_b8v2 图标权威（暖黄/灰蓝/读不到/D006）
    @staticmethod
    def _icon_reader(present, running):
        class _Reader:
            def __init__(self):
                self.calls = 0
                self.frames = []

            def read(self, frame):
                self.calls += 1
                self.frames.append(frame)
                return {"present": present, "running": running}
        return _Reader()

    def test_icon_warm_running_skips_right_click_but_reopens_map(self):
        reader = self._icon_reader(True, True)
        c, ctx = self._walk_ctl(run_refresh_icon_check_enabled=True,
                                run_icon_reader=reader)
        grabbed = []

        def _grab():
            grabbed.append("fresh_frame_%d" % len(grabbed))
            return grabbed[-1]
        ctx.grab = _grab
        self.assertTrue(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                             {"motion": True}))
        self.assertEqual(ctx.inp.right_clicks, [], "暖黄奔跑中绝不点右键")
        self.assertEqual(self.seq[0], "close")
        self.assertIn("open", self.seq, "跳过右键仍必须重开图")
        self.assertTrue(c._map_open)
        self.assertEqual(reader.calls, 1)
        self.assertEqual(reader.frames[0], grabbed[0],
                         "必须读关图后新抓的帧，而不是开图前旧帧")
        self.assertTrue(ctx.run_armed)
        self.assertIn("[GlobalRoute] 开图期补右键：图标暖黄(奔跑中) → 跳过防反切",
                      "\n".join(ctx.logs))
        self.assertEqual(c._run_retry_at, 120.0)
        self.assertIsNone(c._run_walk_since)
        self.assertEqual(c._run_speeds, [])

    def test_icon_gray_blue_clicks_right(self):
        reader = self._icon_reader(True, False)
        c, ctx = self._walk_ctl(run_refresh_icon_check_enabled=True,
                                run_icon_reader=reader)
        self.assertTrue(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                             {"motion": True}))
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        args, kw = ctx.inp.right_clicks[0]
        self.assertEqual(args, (960, 540))
        self.assertEqual(kw.get("hold_ms"), 70)
        self.assertIn(("act", "全局路线：开图期稳定走路 → 补右键切奔跑"),
                      self.seq)
        self.assertIn("[GlobalRoute] 开图期补右键：图标灰蓝(走路中)"
                      " → 补右键切奔跑", "\n".join(ctx.logs))
        self.assertTrue(c._map_open)

    def test_icon_present_false_falls_back_to_b8_speed_evidence(self):
        reader = self._icon_reader(False, None)
        c, ctx = self._walk_ctl(run_refresh_icon_check_enabled=True,
                                run_icon_reader=reader)
        self.assertTrue(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                             {"motion": True}))
        self.assertEqual(len(ctx.inp.right_clicks), 1,
                         "图标读不到 → 落回 b8 速度证据点右键")
        self.assertIn("[GlobalRoute] 开图期补右键：图标读不到(present=False)"
                      " → 落回速度证据", "\n".join(ctx.logs))
        self.assertTrue(c._map_open)

    def test_icon_check_switch_off_keeps_b8_behavior(self):
        reader = self._icon_reader(True, True)
        c, ctx = self._walk_ctl(run_refresh_icon_check_enabled=False,
                                run_icon_reader=reader)
        self.assertTrue(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                             {"motion": True}))
        self.assertEqual(reader.calls, 0, "D006 关：不读图标")
        self.assertEqual(len(ctx.inp.right_clicks), 1, "b8 行为：直接点右键")
        self.assertNotIn("跳过防反切", "\n".join(ctx.logs))
        self.assertTrue(c._map_open)

    # ------------------------------ ① 开图 + 稳定走路 ≥6s → 三动作序列
    def test_map_open_stable_walk_triggers_close_click_reopen(self):
        c, ctx = self._walk_ctl()
        self.assertTrue(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                             {"motion": True}))
        self.assertEqual(
            self.seq[:3],
            ["close",
             ("act", "全局路线：开图期稳定走路 → 补右键切奔跑"),
             "open"])
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        args, kw = ctx.inp.right_clicks[0]
        self.assertEqual(args, (960, 540), "复用 RUN_ON_ENTRY 中心坐标")
        self.assertEqual(kw.get("hold_ms"), 70)
        self.assertTrue(c._map_open, "序列末尾必须把全览重新打开")
        self.assertEqual(c._run_retry_at, 120.0)
        self.assertIsNone(c._run_walk_since)
        self.assertEqual(c._run_speeds, [])
        self.assertIn("稳定走路 7.0s（开图期）→ 关图补右键再开图",
                      "\n".join(ctx.logs))

    # ------------------------------ ② 冷却期内不重复
    def test_cooldown_blocks_second_cycle(self):
        c, ctx = self._walk_ctl()
        c._maybe_refresh_run(ctx, 100.0, self._act(), {"motion": True})
        n = len(self.seq)
        c._run_walk_since = 95.0       # 冷却期里又攒出走路证据
        c._run_walk_last_at = 95.0
        self.assertFalse(c._maybe_refresh_run(ctx, 101.0, self._act(),
                                              {"motion": True}))
        self.assertEqual(len(self.seq), n, "冷却期内不得再次关图/右键/开图")
        self.assertTrue(c._map_open)

    # ------------------------------ ③ D006 False → 旧行为（开图直接 return）
    def test_legacy_switch_off_returns_at_map_open(self):
        c, ctx = self._walk_ctl(run_refresh_map_close_enabled=False)
        self.assertFalse(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                              {"motion": True}))
        self.assertEqual(self.seq, [])
        self.assertTrue(c._map_open)
        self.assertEqual(c._run_walk_since, 93.0, "旧行为不做任何清理")

    # ------------------------------ ④ 门/escape/EXIT 相位仍禁
    def test_phase_guard_blocks_door_escape_and_exit_phases(self):
        for ph in (DOOR_OPEN, STUCK_3D_ESCAPE, EXIT_OUTDOOR_WALK,
                   CHEST_NATIVE, EVAC_NATIVE):
            c, ctx = self._walk_ctl()
            c.phase = ph
            self.assertFalse(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                                  {"motion": True}))
            self.assertEqual(self.seq, [], "相位 %s 不得开关图" % ph)
            self.assertTrue(c._map_open)
        c, ctx = self._walk_ctl()
        c._door_stage = "approach"
        self.assertFalse(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                              {"motion": True}))
        self.assertEqual(self.seq, [], "门逼近 stage 也不得开关图")

    # ------------------------------ ⑤ 走路证据不足 6s 不动作
    def test_short_walk_evidence_does_not_fire(self):
        c, ctx = self._walk_ctl()
        c._run_walk_since = 96.0       # 只稳定 4s
        self.assertFalse(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                              {"motion": True}))
        self.assertEqual(self.seq, [])
        self.assertTrue(c._map_open)

    # ------------------------------ 附：关图失败绝不在开图态点右键
    def test_close_failure_never_right_clicks(self):
        c, ctx = self._walk_ctl()
        c._close_map_fn = lambda _c, _a: False
        self.assertFalse(c._maybe_refresh_run(ctx, 100.0, self._act(),
                                              {"motion": True}))
        self.assertEqual(ctx.inp.right_clicks, [])
        self.assertTrue(c._map_open)
        self.assertIn("关图失败", "\n".join(ctx.logs))
        self.assertEqual(c._run_retry_at, 120.0)

    # ------------------------------ 附：tick 接线（NAV_WALK 开图走路实链路）
    def test_tick_nav_walk_map_open_walk_triggers_cycle(self):
        c, ctx = self._ctl(run_refresh_map_close_enabled=True,
                           run_retry_after_walk_sec=0.5,
                           run_state_window=3,
                           move_state_use_hold_sec=False,
                           run_refresh_walk_sec=2.5,
                           run_refresh_cooldown_sec=20.0)
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        c._navigator = FakeNavigator([{"status": "hold_stop", "keys": []}])
        c._aligner.obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0),
                          "player_area": 82.0}
        act = self._act()
        for i, x in enumerate((300.0, 310.0, 320.0, 330.0, 340.0, 350.0,
                               360.0)):
            c._aligner.obs["x"] = x
            c.tick(ctx, 10.0 + i, act,
                   ready={"motion": True, "nav_map": True})
        self.assertIn("close", self.seq)
        self.assertIn("open", self.seq)
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        self.assertIn("稳定走路 3.0s（开图期）", "\n".join(ctx.logs))
        self.assertTrue(c._map_open)


class _SeqAligner:
    """按调用次序返回固定坐标（耗尽后复用最后一个；零设备、零睡眠）。"""

    def __init__(self, points):
        self.points = [tuple(p) for p in points]
        self.calls = []

    def locate(self, _frame, moving=True, **kw):
        self.calls.append(kw)
        x, y = self.points.pop(0) if len(self.points) > 1 else self.points[0]
        return {"ok": True, "x": float(x), "y": float(y), "scale": 1.0,
                "player_screen": (960.0, 540.0)}


class FixB13StabilityTests(unittest.TestCase):
    """2026-12-05 idv_b13_stability：门扫视独立预算 / 同门长冷却 / 武器槽猜测 /
    威胁解除滞回（journal_20261205_174437 三条根因的回归钉子）。"""

    @staticmethod
    def _threat(radius):
        return types.SimpleNamespace(
            threats={"radius": float(radius), "bearing_deg": 0.0})

    @staticmethod
    def _act(_ctx=None, _what=None, _ready=None, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _door_state(self, c, *, t0, target=(300.0, 400.0)):
        c.phase = DOOR_OPEN
        c._target = {"id": "room", "kind": "xy", "xy": (400.0, 400.0)}
        c._map_open = False
        c._door_source = "stall"
        c._door_target_canvas = target
        c._door_from_xy = target
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_t0 = t0
        c._door_next_at = t0
        c._door_policy = None

    # ---------------------------------------------------------------- A 扫视预算
    def test_door_sweep_budget_survives_14s_approach_and_completes_8(self):
        # 逼近已吃掉 14s（t0=100 → 扫视从 114 开始），每帧 1.4s：旧 18s 硬超时
        # 会在 118s 把扫视掐死在 3/8；新预算 12s 必须让 8 帧全部跑完。
        cfg = dict(door_sweep_enabled=True, door_sweep_views=8,
                   door_sweep_deg=45.0, door_sweep_settle_sec=0.2,
                   door_blind_f_enabled=False, door_approach_verify=False,
                   door_phase_timeout_sec=18.0)
        c, ctx = self._ctl(door_sweep_budget_sec=12.0, **cfg)
        self._door_state(c, t0=100.0)
        sched = [114.0 + i * 1.4 for i in range(9)]
        for now in sched[:3]:                       # 114/115.4/116.8 → 3 帧
            c.tick(ctx, now, self._act)
        self.assertEqual(c.phase, DOOR_OPEN)
        self.assertEqual(
            len([e for e in ctx.motion.events if e[0] == "turn_deg"]), 3)
        self.assertAlmostEqual(c._door_sweep_deadline, 126.0, places=4)
        # 118.2 已经越过旧 18s 硬超时，但新预算必须继续扫视
        c.tick(ctx, sched[3], self._act)
        self.assertEqual(c.phase, DOOR_OPEN)
        self.assertEqual(c._door_stage, "sweep")
        for now in sched[4:]:
            c.tick(ctx, now, self._act)
        self.assertEqual(
            len([e for e in ctx.motion.events if e[0] == "turn_deg"]), 8,
            "12s 预算内必须跑完 8 帧扫视")
        self.assertEqual(c.phase, NAV_OPEN)
        joined = "\n".join(ctx.logs)
        self.assertIn("预算剩", joined)
        self.assertNotIn("开门相位结束（timeout）", joined)
        self.assertEqual(c._door_sweep_deadline, 0.0, "finish 必须复位预算截止")

        # 不变量：door_sweep_budget_sec=0 → 18s 硬超时照旧掐断（逐字节旧行为）。
        c2, ctx2 = self._ctl(door_sweep_budget_sec=0.0, **cfg)
        self._door_state(c2, t0=100.0)
        for now in (114.0, 115.4, 116.8):
            c2.tick(ctx2, now, self._act)
        c2.tick(ctx2, 118.0, self._act)
        self.assertEqual(c2.phase, NAV_OPEN)
        self.assertIn("开门相位结束（timeout）", "\n".join(ctx2.logs))
        self.assertEqual(
            len([e for e in ctx2.motion.events if e[0] == "turn_deg"]), 3)
        self.assertNotIn("预算剩", "\n".join(ctx2.logs))
        self.assertEqual(c2._door_sweep_deadline, 0.0)

    def test_begin_door_resets_sweep_deadline(self):
        c, ctx = self._ctl(door_sweep_budget_sec=12.0,
                           door_approach_verify=False)
        c._door_sweep_deadline = 999.0
        began = c._begin_door(ctx, self._act, 50.0, {"x": 300.0, "y": 400.0},
                              (300.0, 400.0), "stall")
        self.assertTrue(began)
        self.assertEqual(c._door_sweep_deadline, 0.0,
                         "每扇门开工必须清零扫视预算截止")

    # ---------------------------------------------------------------- B 同门长冷却
    def test_same_door_two_timeouts_long_cooldown_blocks_begin(self):
        c, ctx = self._ctl(door_timeout_block_count=2,
                           door_timeout_block_ttl_sec=180.0,
                           door_phase_timeout_sec=18.0,
                           door_sweep_budget_sec=0.0,
                           door_skip_cd_sec=20.0,
                           door_sweep_enabled=False,
                           door_approach_verify=False)
        xy = (300.0, 400.0)
        self._door_state(c, t0=100.0, target=xy)
        c.tick(ctx, 118.5, self._act)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertAlmostEqual(c._door_skips[(300.0, 400.0)], 138.5, places=4)
        self.assertEqual(c._door_timeout_counts.get((300.0, 400.0)),
                         (1, 118.5))
        # 同门第二次 timeout → 长冷却 180s（覆盖旧的 20s TTL）
        self._door_state(c, t0=200.0, target=xy)
        c.tick(ctx, 218.2, self._act)
        self.assertAlmostEqual(c._door_skips[(300.0, 400.0)], 398.2, places=4)
        self.assertIn("同门连续超时 2 次 → 冷却 180s", "\n".join(ctx.logs))
        # 关键验收：`_maybe_begin_door` 经 `_route_closed_map_door`→`_door_is_skipped`
        # 读到 `_door_skips` → 不再进入门相位。
        c.phase = NAV_WALK
        c._map_open = True
        c._door_open_count = 0
        c._door_last_at = 0.0
        obs = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
               "player_screen": (960.0, 540.0), "player_area": 82.0}
        raw_door = {"xy": (960.0, 540.0), "open": False,
                    "angle": 90.0, "area": 21}
        with mock.patch("core.door_state.read_doors", return_value=[raw_door]):
            began = c._maybe_begin_door(ctx, self._act, obs, 219.0)
        self.assertFalse(began, "长冷却中的同门不得再进入门相位")
        self.assertIsNone(c._door_stage)
        self.assertEqual(c.phase, NAV_WALK)

        # 不变量：door_timeout_block_ttl_sec=0 → 仍只写旧 20s TTL、不计数。
        c2, ctx2 = self._ctl(door_timeout_block_count=2,
                             door_timeout_block_ttl_sec=0.0,
                             door_phase_timeout_sec=18.0,
                             door_sweep_budget_sec=0.0,
                             door_skip_cd_sec=20.0,
                             door_sweep_enabled=False,
                             door_approach_verify=False)
        for t0, now in ((100.0, 118.5), (200.0, 218.2)):
            self._door_state(c2, t0=t0, target=xy)
            c2.tick(ctx2, now, self._act)
        self.assertAlmostEqual(c2._door_skips[(300.0, 400.0)], 238.2,
                               places=4)
        self.assertNotIn("同门连续超时", "\n".join(ctx2.logs))
        self.assertEqual(c2._door_timeout_counts, {})

    # ---------------------------------------------------------------- C 武器槽猜测
    _GUESS_444 = {
        "ok": True,
        "slots": {"1": {"kind": "unknown", "score": 0.23},
                  "2": {"kind": "unknown", "score": 0.26},
                  "3": {"kind": "unknown", "score": 0.14},
                  "4": {"kind": "unknown", "score": 0.44}},
        "weapon_slot": "4", "weapon_guess": True, "weapon_confident": False,
        "sniff_slots": [], "nv_slots": [],
    }
    _CONFIDENT_2 = {
        "ok": True,
        "slots": {"1": {"kind": "unknown", "score": 0.21},
                  "2": {"kind": "weapon", "score": 0.91},
                  "3": {"kind": "unknown", "score": 0.13},
                  "4": {"kind": "unknown", "score": 0.44}},
        "weapon_slot": "2", "weapon_guess": False, "weapon_confident": True,
        "sniff_slots": [], "nv_slots": [],
    }

    class _StubInventory:
        def __init__(self, payload):
            self.payload = payload

        def read(self, _img):
            return self.payload

        def describe(self, result):
            return "道具槽=stub 武器槽=%s" % (result.get("weapon_slot") or "-")

    def _inventory_ctl(self, **cfg):
        c, ctx = self._ctl(inventory_read_cd_sec=0.0, **cfg)
        return c, ctx

    def test_inventory_reader_weapon_confident_flag(self):
        import numpy as np
        from core.inventory import SlotItemReader
        r = SlotItemReader(log=lambda _m: None)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        orig = r._slot_score

        def _score_guess(_img, slot):
            return ("unknown", 0.44 if slot == "4" else 0.2)

        def _score_weapon(_img, slot):
            return ("weapon", 0.9) if slot == "2" else ("unknown", 0.2)

        try:
            r._slot_score = _score_guess
            out = r.read(frame)
            self.assertEqual(out["weapon_slot"], "4",
                             "weapon_slot 取值语义不许变")
            self.assertTrue(out["weapon_guess"])
            self.assertFalse(out["weapon_confident"])
            r._slot_score = _score_weapon
            out2 = r.read(frame)
            self.assertEqual(out2["weapon_slot"], "2")
            self.assertFalse(out2["weapon_guess"])
            self.assertTrue(out2["weapon_confident"])
        finally:
            r._slot_score = orig

    def test_guess_slot_not_adopted_and_confident_slot_reused(self):
        c, ctx = self._inventory_ctl(weapon_guess_switch_enabled=False)
        c._inventory_reader = self._StubInventory(self._GUESS_444)
        c._read_inventory(ctx, 10.0)
        self.assertIsNone(c._weapon_slot, "槽4 0.44 猜测不得写武器槽")
        self.assertFalse(hasattr(ctx, "weapon_slot"))
        self.assertIn("道具槽猜测 4(0.44) 不采纳",
                      "\n".join(ctx.logs))
        c._read_inventory(ctx, 11.0)
        self.assertEqual(
            sum("不采纳" in m for m in ctx.logs), 1,
            "同一猜测不得每 0.6s 刷屏")
        # 见到真实武器图标（槽2）→ 记住 confident 槽
        c._inventory_reader = self._StubInventory(self._CONFIDENT_2)
        c._read_inventory(ctx, 12.0)
        self.assertEqual(c._weapon_slot, "2")
        self.assertEqual(ctx.weapon_slot, "2")
        self.assertEqual(c._weapon_confident_slot, "2")
        # 再读到猜测槽4 → 沿用最后一次 confident 槽 2，而不是猜的 4
        c._inventory_reader = self._StubInventory(self._GUESS_444)
        c._read_inventory(ctx, 13.0)
        self.assertEqual(c._weapon_slot, "2")
        self.assertEqual(ctx.weapon_slot, "2")
        # read 异常/空槽也沿用 confident 槽
        class _Boom:
            def read(self, _img):
                raise RuntimeError("boom")

            def describe(self, _r):
                return ""

        c._inventory_reader = _Boom()
        c._read_inventory(ctx, 14.0)
        self.assertEqual(c._weapon_slot, "2")
        self.assertEqual(ctx.weapon_slot, "2")

    def test_weapon_guess_switch_on_restores_legacy_press(self):
        c, ctx = self._inventory_ctl(weapon_guess_switch_enabled=True)
        c._inventory_reader = self._StubInventory(self._GUESS_444)
        c._read_inventory(ctx, 10.0)
        self.assertEqual(c._weapon_slot, "4",
                         "开关打开 = 旧行为（猜测槽照写）")
        self.assertEqual(ctx.weapon_slot, "4")
        self.assertTrue(c._weapon_slot_trusted)
        self.assertNotIn("不采纳", "\n".join(ctx.logs))

    def test_fight_threat_without_confident_slot_does_not_press(self):
        from core import fight as _fight
        ctx = FakeCtx()
        ctx.frame = None
        self.assertFalse(getattr(ctx, "_fight_weapon_armed", False))
        with mock.patch.object(_fight, "ATTACK_SETTLE", 0.0):
            res, _note = _fight.fight_threat(
                ctx, self._act, {"radius": 30.0, "bearing_deg": 0.0},
                log=ctx.log, weapon_slot="4", weapon_confident=False)
        self.assertEqual(res, "aim_failed")
        self.assertNotIn(("key_tap", "4"), ctx.inp.events,
                         "猜测槽 4 绝不许按槽位键")
        self.assertIn("无可靠武器槽 → 不切槽", "\n".join(ctx.logs))

        # 真武器图标确认槽 2 → 旧行为照按（不变量：开关打开/confident 回旧行为）。
        ctx2 = FakeCtx()
        ctx2.frame = None
        with mock.patch.object(_fight, "ATTACK_SETTLE", 0.0):
            res2, _n2 = _fight.fight_threat(
                ctx2, self._act, {"radius": 30.0, "bearing_deg": 0.0},
                log=ctx2.log, weapon_slot="2", weapon_confident=True)
        self.assertEqual(res2, "aim_failed")
        self.assertIn(("key_tap", "2"), ctx2.inp.events)

    # ---------------------------------------------------------------- D 威胁解除滞回
    def _pending_ctl(self, **cfg):
        c, ctx = self._ctl(**cfg)
        c.fight_on = True
        c.fight_cooldown_sec = 0.0
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._map_open = False
        c._fight_last_at = 0.0
        return c, ctx

    def test_hug_map_red_never_clears_even_five_radar_empty_ticks(self):
        c, ctx = self._pending_ctl(
            fight_clear_confirm_ticks=2, p4_force_on_map_red=True,
            p4_force_on_map_red_require_radar=False,
            p4_map_red_close_px=22.0, map_threat_min_dist_px=4.0,
            map_red_blind_max_hits=2)
        c._map_threat_triggered = ((1159.0, 330.0), 8.0)
        fought, ended = [], []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        empty = types.SimpleNamespace(threats=None)
        for t in (101.0, 102.0, 103.0, 104.0, 105.0):
            c._maybe_fight(ctx, t, self._act, {"motion": True}, empty)
        self.assertEqual(ended, [],
                         "贴身红标 dist=8 仍在 → 无论小雷达都不许解除")
        self.assertEqual(len(fought), 5, "必须保持 pending 并继续保命出刀")
        self.assertTrue(c._fight_pending)
        joined = "\n".join(ctx.logs)
        self.assertIn("贴身红标 dist=8.0 仍在 → 拒绝解除", joined)
        self.assertIn("但红标仍在 → 拒绝解除，继续保命出刀", joined)

    def test_fight_clear_requires_two_ticks_and_threat_resets(self):
        c, ctx = self._pending_ctl(fight_clear_confirm_ticks=2)
        c._map_threat_triggered = None
        c._fight_now = mock.Mock(return_value=True)
        ended = []
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        empty = types.SimpleNamespace(threats=None)
        c._maybe_fight(ctx, 101.0, self._act, {"motion": True}, empty)
        self.assertEqual(ended, [], "第 1 拍无威胁不得立刻解除")
        self.assertEqual(c._fight_clear_ticks, 1)
        # 第 2 拍又检出威胁 → 清零
        c._maybe_fight(ctx, 102.0, self._act, {"motion": True},
                       self._threat(20.0))
        self.assertEqual(c._fight_clear_ticks, 0)
        c._maybe_fight(ctx, 103.0, self._act, {"motion": True}, empty)
        self.assertEqual(c._fight_clear_ticks, 1)
        c._maybe_fight(ctx, 104.0, self._act, {"motion": True}, empty)
        self.assertEqual(ended, [104.0],
                         "连续 2 拍无威胁才允许解除")

    def test_fight_clear_one_tick_keeps_old_behavior(self):
        c, ctx = self._pending_ctl(fight_clear_confirm_ticks=1)
        c._map_threat_triggered = None
        ended = []
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        c._maybe_fight(ctx, 101.0, self._act, {"motion": True},
                       types.SimpleNamespace(threats=None))
        self.assertEqual(ended, [101.0], "1 = 一拍即解除（逐字节旧行为）")
        self.assertEqual(c._fight_clear_ticks, 0)

    def test_new_keys_defaults(self):
        gr = config.GLOBAL_ROUTE
        self.assertEqual(gr["door_sweep_budget_sec"], 12.0)
        self.assertEqual(gr["door_timeout_block_count"], 2)
        self.assertEqual(gr["door_timeout_block_ttl_sec"], 180.0)
        self.assertEqual(gr["fight_clear_confirm_ticks"], 2)
        f = config.FIGHT
        self.assertIs(f["weapon_guess_switch_enabled"], False)


class MapViewAlignmentGateTests(unittest.TestCase):
    """A：定位只认全览口径（idv_b14_mapview_alignment）。"""

    def _ctl(self, *, reader=None, aligner=None, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(locate_require_fullview=True, **cfg),
            graph=FakeGraph({
                "route_start": {"id": "route_start", "kind": "start",
                                "source_xy": (1068.0, 746.0),
                                "xy": (285.0, 509.0)},
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
            }),
            aligner=aligner or FakeAligner(),
            map_reader=reader or FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def test_myloc_frame_rejects_locate_and_doors(self):
        reader = FakeMapReader(view="myloc", center=(1086, 539), area=568)
        aligner = FakeAligner()
        c, ctx = self._ctl(reader=reader, aligner=aligner)
        obs = c._locate(ctx)
        self.assertFalse(obs["ok"])
        self.assertEqual(obs["reason"], "view_not_fullview")
        self.assertEqual(obs["view"], "myloc")
        self.assertEqual(aligner.calls, [], "myloc 帧不得调用 MapAlign")
        self.assertTrue(c._need_fullview)
        self.assertIn("拒绝定位，先切全览", "\n".join(ctx.logs))
        with mock.patch("core.door_state.read_doors") as read_doors:
            out = c._scan_map_doors(
                ctx, {"x": 300.0, "y": 400.0, "player_area": 568.0})
            self.assertEqual(out, [])
            read_doors.assert_not_called()

    def test_unknown_area_gap_rejects_locate(self):
        reader = FakeMapReader(view=None, center=(960, 540), area=390)
        aligner = FakeAligner()
        c, ctx = self._ctl(reader=reader, aligner=aligner)
        obs = c._locate(ctx)
        self.assertFalse(obs["ok"])
        self.assertEqual(obs["reason"], "view_not_fullview")
        self.assertEqual(obs["view"], "unknown")
        self.assertEqual(aligner.calls, [])

    def test_myloc_tick_switches_fullview_then_recovers(self):
        class _SwitchReader(FakeMapReader):
            def __init__(self):
                super().__init__(view="myloc", center=(1086, 539), area=568)

            def read_location(self, _frame, roi=None):
                if self.view == "myloc":
                    return {"found": True, "view": "myloc",
                            "player": {"center": (1086, 539), "area": 568}}
                return {"found": True, "view": "fullview",
                        "player": {"center": (1068, 746), "area": 82}}

        reader = _SwitchReader()
        aligner = FakeAligner()
        c, ctx = self._ctl(reader=reader, aligner=aligner)

        def act(ctx_, what, ready, fn=None, *a, **kw):
            if fn == ctx_.inp.tap:
                reader.view = "fullview"
            if fn is not None:
                return fn(*a, **kw)
            return True

        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        c.tick(ctx, 1.0, act)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(c._need_fullview)
        self.assertEqual(aligner.calls, [], "切全览前不得调用 MapAlign")
        c.tick(ctx, 2.0, act)
        self.assertEqual(c.phase, NAV_OPEN_WAIT)
        self.assertTrue(any(e[0] == "tap" for e in ctx.inp.events))
        c.tick(ctx, 3.0, act)
        self.assertEqual(c.phase, NAV_WALK)
        self.assertFalse(c._need_fullview)
        c.tick(ctx, 4.0, act)
        self.assertGreaterEqual(len(aligner.calls), 1,
                                "确认全览后必须恢复 MapAlign 精定位")


class ApproxPriorStepCapTests(unittest.TestCase):
    """B：屏幕先验粗定位只走短步 + 下一拍强制重开 + 连续上限停走。"""

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        closed = []
        base = dict(locate_require_fullview=True,
                    screen_prior_fallback_enabled=True,
                    approx_prior_max_step_sec=0.35,
                    approx_prior_reopen_next=True,
                    approx_prior_max_consecutive=2)
        base.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph({
                "route_start": {"id": "route_start", "kind": "start",
                                "source_xy": (1068.0, 746.0),
                                "xy": (285.0, 509.0)},
                "exit": {"id": "exit", "kind": "exit", "xy": (296.0, 562.0)},
            }),
            aligner=FakeAligner(fail=True, reason="prior_mismatch"),
            map_reader=FakeMapReader(view="fullview", center=(1068, 746),
                                     area=82),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx, closed

    def test_approx_clamps_step_and_forces_reopen(self):
        c, ctx, closed = self._ctl()
        obs = c._locate(ctx)
        self.assertTrue(obs["ok"])
        self.assertEqual(obs["mode"], "screen_prior")
        self.assertTrue(obs["approx"])
        self.assertEqual(c._approx_step_cap_ticks, 2)
        self.assertTrue(c._force_reopen_next)
        self.assertAlmostEqual(c._apply_approx_step_cap(1.35), 0.35)
        self.assertAlmostEqual(c._apply_approx_step_cap(1.35), 0.35)
        self.assertAlmostEqual(c._apply_approx_step_cap(1.35), 1.35,
                               msg="两拍后必须恢复原步长")
        # 下一拍 NAV_WALK 首部必须关图重开，本拍不 locate / 不走路。
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False
        labels = []

        def act(ctx_, what, ready, fn=None, *a, **kw):
            labels.append(str(what))
            if fn is not None:
                return fn(*a, **kw)
            return True

        c.tick(ctx, 10.0, act)
        self.assertEqual(len(closed), 1)
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertFalse(c._force_reopen_next)
        self.assertFalse(any("WASD" in x for x in labels),
                         "强制重开拍不得下发行走按键")

    def test_approx_consecutive_limit_stops_walking(self):
        c, ctx, _closed = self._ctl()
        first = c._locate(ctx)
        second = c._locate(ctx)
        third = c._locate(ctx)
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertFalse(third["ok"])
        self.assertEqual(third["reason"], "approx_prior_limit")
        self.assertEqual(c._approx_prior_count, 3)
        self.assertIn("停走交脱困", "\n".join(ctx.logs))

    def test_approx_step_zero_keeps_old_behavior(self):
        c, ctx, _closed = self._ctl(approx_prior_max_step_sec=0.0,
                                    approx_prior_reopen_next=False)
        for _ in range(5):
            self.assertTrue(c._locate(ctx)["ok"])
        self.assertEqual(c._approx_step_cap_ticks, 0)
        self.assertFalse(c._force_reopen_next)


class _WaypointNavigator:
    """C 用最小桩：只暴露 waypoints/wp_idx/goal_xy 与 set_goal/step。"""

    def __init__(self, waypoints):
        self.waypoints = [tuple(float(v) for v in p) for p in waypoints]
        self.wp_idx = 0
        self.goal_xy = self.waypoints[-1] if self.waypoints else None
        self.goals = []

    def set_goal(self, start, spec, **kw):
        self.goals.append((start, spec))
        return {"ok": True}

    def step(self, _obs):
        return {"status": "navigating", "keys": []}


class WaypointAdvanceTests(unittest.TestCase):
    """C：贴墙路点连续两拍无进展 → wp_idx 前进 1（每 goal 上限 3）。"""

    def _ctl(self, nav, **cfg):
        ctx = FakeCtx()
        base = dict(wp_advance_when_blocked=True,
                    wp_advance_max_per_goal=3,
                    wp_advance_stall_ticks=2,
                    wp_advance_near_px=16.0)
        base.update(cfg)
        c = GlobalRouteController(
            cfg=_cfg(**base),
            graph=FakeGraph(),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        c._target = {"id": "room", "kind": "xy", "xy": nav.goal_xy}
        return c, ctx

    def test_same_waypoint_two_stalls_advances(self):
        nav = _WaypointNavigator([(300.0, 300.0), (400.0, 400.0)])
        c, ctx = self._ctl(nav)
        self.assertFalse(c._maybe_advance_waypoint(1.0, {"x": 292.0, "y": 300.0}))
        self.assertFalse(c._maybe_advance_waypoint(2.0, {"x": 300.0, "y": 308.0}))
        self.assertTrue(c._maybe_advance_waypoint(3.0, {"x": 308.0, "y": 300.0}))
        self.assertEqual(nav.wp_idx, 1)
        self.assertEqual(c._wp_advance_count, 1)
        self.assertIn("路点 wp=1 贴墙不可达 → 前进到 wp=2", "\n".join(ctx.logs))
        self.assertEqual(c._stuck_since, 3.0, "前进后必须清空进展闸计时")

    def test_terminal_waypoint_never_advances(self):
        nav = _WaypointNavigator([(300.0, 300.0), (400.0, 400.0)])
        c, ctx = self._ctl(nav)
        nav.wp_idx = 1
        for t, (x, y) in enumerate([(392.0, 400.0), (400.0, 408.0),
                                    (408.0, 400.0), (400.0, 392.0)], 1):
            self.assertFalse(c._maybe_advance_waypoint(
                float(t), {"x": x, "y": y}))
        self.assertEqual(nav.wp_idx, 1)
        self.assertEqual(c._wp_advance_count, 0)

    def test_max_three_per_goal_then_new_goal_resets(self):
        nav = _WaypointNavigator([(300.0, 300.0)] * 5)
        c, _ctx = self._ctl(nav)
        coords = [(292.0, 300.0), (300.0, 308.0), (308.0, 300.0),
                  (300.0, 292.0), (292.0, 300.0), (300.0, 308.0),
                  (308.0, 300.0), (300.0, 292.0), (292.0, 300.0)]
        for t, (x, y) in enumerate(coords, 1):
            c._maybe_advance_waypoint(float(t), {"x": x, "y": y})
        self.assertEqual(nav.wp_idx, 3)
        self.assertEqual(c._wp_advance_count, 3, "每 goal 最多前进 3 次")
        # 超限后继续同样运动也不得再前进。
        for t, (x, y) in enumerate([(300.0, 308.0), (308.0, 300.0)], 10):
            c._maybe_advance_waypoint(float(t), {"x": x, "y": y})
        self.assertEqual(nav.wp_idx, 3)
        self.assertEqual(c._wp_advance_count, 3)
        # 换 goal（target id 变化）→ 次数归零，可再次前进。
        c._target = {"id": "room2", "kind": "xy", "xy": nav.goal_xy}
        for t, (x, y) in enumerate([(292.0, 300.0), (300.0, 308.0),
                                    (308.0, 300.0)], 12):
            c._maybe_advance_waypoint(float(t), {"x": x, "y": y})
        self.assertEqual(nav.wp_idx, 4)
        self.assertEqual(c._wp_advance_count, 1)

    def test_d006_off_never_advances(self):
        nav = _WaypointNavigator([(300.0, 300.0), (400.0, 400.0)])
        c, _ctx = self._ctl(nav, wp_advance_when_blocked=False)
        for t, (x, y) in enumerate([(292.0, 300.0), (300.0, 308.0),
                                    (308.0, 300.0)], 1):
            self.assertFalse(c._maybe_advance_waypoint(
                float(t), {"x": x, "y": y}))
        self.assertEqual(nav.wp_idx, 0)
        self.assertEqual(c._wp_advance_count, 0)


class MapViewAlignmentD006Tests(unittest.TestCase):
    """三组开关全关时逐字节旧行为（471 条旧用例之外的显式钉子）。"""

    def test_new_key_defaults(self):
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr["locate_require_fullview"], True)
        self.assertEqual(gr["approx_prior_max_step_sec"], 0.35)
        self.assertIs(gr["approx_prior_reopen_next"], True)
        self.assertEqual(gr["approx_prior_max_consecutive"], 2)
        self.assertIs(gr["wp_advance_when_blocked"], True)
        self.assertEqual(gr["wp_advance_max_per_goal"], 3)
        self.assertEqual(gr["wp_advance_stall_ticks"], 2)
        self.assertEqual(gr["wp_advance_near_px"], 16.0)

    def test_all_off_restores_old_locate_and_waypoint(self):
        ctx = FakeCtx()
        reader = FakeMapReader(view="myloc", center=(1086, 539), area=568)
        aligner = FakeAligner()
        c = GlobalRouteController(
            cfg=_cfg(locate_require_fullview=False,
                     approx_prior_max_step_sec=0.0,
                     approx_prior_reopen_next=False,
                     wp_advance_when_blocked=False),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=aligner, map_reader=reader, q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True, clock=lambda: 100.0,
            log=ctx.log)
        obs = c._locate(ctx)
        self.assertTrue(obs["ok"], "关 A 后 myloc 帧仍按旧行为喂给 MapAlign")
        self.assertEqual(len(aligner.calls), 1)
        self.assertFalse(c._need_fullview)


class ProbeApproxGuardD006Tests(unittest.TestCase):
    """★ 2026-12-05 idv_b16_probe_approx：标定探针限时 + 粗定位不进卡死链。"""

    def test_new_key_defaults(self):
        gr = config.GLOBAL_ROUTE
        self.assertEqual(gr["calib_probe_sec"], 0.60)
        self.assertIs(gr["stuck_approx_skip_inject"], True)
        self.assertIs(gr["stuck_approx_skip_abandon"], True)

    def test_probe_cap_only_for_probe(self):
        from core.global_route import cap_calib_probe_sec
        # 探针 1.05s → 压到 0.35s（≈19px@55px/s，仍够 calib_min_px=10 反解）
        self.assertAlmostEqual(
            cap_calib_probe_sec(1.05, "calibrating_probe", 0.35), 0.35)
        # 非探针（正常行走）不吃这口闸
        self.assertAlmostEqual(cap_calib_probe_sec(1.05, "moving", 0.35), 1.05)
        self.assertAlmostEqual(cap_calib_probe_sec(0.2, "calibrating_probe", 0.35), 0.2)
        # D006 回退：limit<=0 ⇒ 原样（逐字节旧行为）
        self.assertAlmostEqual(
            cap_calib_probe_sec(1.05, "calibrating_probe", 0.0), 1.05)
        self.assertAlmostEqual(
            cap_calib_probe_sec(1.05, "calibrating_probe", None), 1.05)

    def test_obs_is_approx(self):
        from core.global_route import obs_is_approx
        self.assertTrue(obs_is_approx({"ok": True, "approx": True}))
        self.assertTrue(obs_is_approx({"ok": True, "mode": "screen_prior"}))
        self.assertFalse(obs_is_approx({"ok": True, "x": 1.0, "y": 2.0}))
        self.assertFalse(obs_is_approx({"ok": False}))
        self.assertFalse(obs_is_approx(None))

    def test_controller_reads_keys_and_off_is_old(self):
        on = GlobalRouteController(
            cfg=_cfg(), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True, clock=lambda: 100.0)
        self.assertAlmostEqual(on.calib_probe_sec, 0.60)
        self.assertIs(on.stuck_approx_skip_inject, True)
        self.assertIs(on.stuck_approx_skip_abandon, True)
        off = GlobalRouteController(
            cfg=_cfg(calib_probe_sec=0.0, stuck_approx_skip_inject=False,
                     stuck_approx_skip_abandon=False),
            graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True, clock=lambda: 100.0)
        self.assertEqual(off.calib_probe_sec, 0.0)
        self.assertIs(off.stuck_approx_skip_inject, False)
        self.assertIs(off.stuck_approx_skip_abandon, False)


class B22EvacDetourDoorTests(unittest.TestCase):
    """★ 2026-12-06 b22（12:49 局三项结构性修复 · 全 D006 可回退）：

    ① `node_nav` 绕路暴涨守卫：家具圆封死 **已被关门扇堵住的窄门洞** 时 A* 不失败
       却绕整圈（真机 70 路点暴涨），按「绝对增量 ≥180px 且倍率 ≥1.8」逐级减半/弹出/
       清空临时圆；闭门/咽喉**绝不**升级 `persistent_blocked`。
    ② 撤离期只在**宽房**（弧形大厅沙发 116~150px）允许注家具圆；走廊/门口继续禁注。
    ③ 撤离 exit 卡死**偶数轮**有真定位 + 开图时升级 `STUCK_3D_ESCAPE`，否则旧盲转。
    ④ `_door_on_route` 前向路点前瞻：wp[0] 压在身上时不再把身后门当挡路。
    ⑤ `_scan_map_doors` 向 `door_state.read_doors` 透传 `MAP_PANEL_ROI` 与小尺度补检。

    真实 `MapGraph` 复现门洞 (372.3,525.9)→`door_south_e`；旧桩图 `FakeGraph` 无二维
    `walkable` ⇒ 宽房判据 False，`test_evac_stuck_no_inject_by_default` 保持通过。
    """

    @classmethod
    def setUpClass(cls):
        cls.graph = MapGraph.load()

    class _WpNav:
        """带路点的导航桩（`_stuck_blocked_dir`/`_route_target_xy` 都读它）。"""

        def __init__(self):
            self.dynamic_blocked = []
            self.waypoints = [(428.4, 327.8), (435.3, 351.3)]
            self.wp_idx = 0
            self.goal_xy = (296.0, 562.0)
            self.walker = None
            self.goals = []

        def add_dynamic_obstacle(self, xy, radius_px=14.0):
            self.dynamic_blocked.append(
                (float(xy[0]), float(xy[1]), float(radius_px)))
            return True

        def set_goal(self, start, spec):
            self.goals.append((start, spec))
            return {"ok": True}

    def _nav(self, log=None, **cfg):
        from core.node_nav import GlobalNavigator
        base = {"stuck_side_step_sec": 0.0}
        base.update(cfg)
        return GlobalNavigator(self.graph, cfg=base, log=log)

    def _ctl(self, *, nav=None, graph=None, **cfg):
        c = dict(config_overrides)
        c.update(cfg)
        ctx = FakeCtx()
        closed = []
        ctrl = GlobalRouteController(
            cfg=c, graph=graph if graph is not None else self.graph,
            aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=nav or FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: (closed.append(True), True)[1],
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _two_ticks(c, ctx, xy):
        act = lambda *a, **kw: True
        obs = {"ok": True, "x": float(xy[0]), "y": float(xy[1])}
        first = c._maybe_replan_stuck(ctx, 100.0, obs, act, {"motion": True})
        second = c._maybe_replan_stuck(ctx, 105.0, obs, act, {"motion": True})
        return first, second

    # ---------------- ① node_nav 绕路暴涨守卫（真实 MapGraph） ----------------
    def test_config_defaults_and_red_line_untouched(self):
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr["stuck_obstacle_detour_guard_enabled"], True)
        self.assertAlmostEqual(gr["stuck_obstacle_detour_min_delta_px"], 180.0)
        self.assertAlmostEqual(gr["stuck_obstacle_detour_max_ratio"], 1.8)
        self.assertIs(gr["evac_wide_room_inject_enabled"], True)
        self.assertAlmostEqual(gr["evac_wide_room_min_span_px"], 70.0)
        self.assertIs(gr["evac_stuck_3d_escape_enabled"], True)
        self.assertAlmostEqual(gr["door_route_lookahead_px"], 12.0)
        self.assertIs(gr["door_scan_map_roi_enabled"], True)
        self.assertIs(gr["door_scan_small_scale_relax_enabled"], True)
        self.assertIs(gr["evac_stuck_inject_enabled"], False,
                      "既有红线值不得被 b22 改动")

    def test_door_hole_detour_guard_halves_circle(self):
        """单圆 r=14 封死 door_south_e 门洞：A* 仍 ok 但绕整圈 → 减半即恢复。"""
        logs = []
        nav = self._nav(log=logs.append)
        nav.add_dynamic_obstacle((372.3, 525.9), 14.0)
        plan = nav.set_goal((340.0, 520.0), (380.0, 555.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"))
        self.assertLess(float(plan.get("length_px") or 0.0), 100.0,
                        "守卫后应回到基线短路，而不是 1700+px 绕整圈")
        self.assertEqual(len(nav.dynamic_blocked), 1)
        self.assertAlmostEqual(float(nav.dynamic_blocked[0][2]), 7.0,
                               msg="r=14 应减半到 max(6.0, r*0.5)=7.0")
        self.assertEqual(nav.persistent_blocked, [],
                         "闭门/咽喉绝不能升级 persistent_blocked")
        self.assertFalse(nav.last_narrow_guard_cleared,
                         "减半即恢复 ⇒ 未丢弃圆，不置即时 3D 升级标记")
        self.assertTrue(any("窄道绕路保护：最新圆半径" in s for s in logs), logs)

    def test_door_hole_detour_guard_pops_and_marks_cleared(self):
        """双圆都封死门洞：减半/弹出都救不回 → 清空全部临时圆并置即时 3D 标记。"""
        logs = []
        nav = self._nav(log=logs.append)
        nav.add_dynamic_obstacle((366.9, 527.7), 14.0)   # door_south_e 节点
        nav.add_dynamic_obstacle((372.3, 525.9), 14.0)   # 门洞
        plan = nav.set_goal((340.0, 520.0), (380.0, 555.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"))
        self.assertLess(float(plan.get("length_px") or 0.0), 100.0)
        self.assertEqual(nav.dynamic_blocked, [])
        self.assertEqual(nav.persistent_blocked, [],
                         "不得把闭门/咽喉写入持久封带（待 3D 顺手开门）")
        self.assertTrue(nav.last_narrow_guard_cleared,
                        "丢弃临时圆后必须置 last_narrow_guard_cleared=True")
        self.assertTrue(any("窄道绕路保护：清空全部临时障碍圆" in s for s in logs),
                        logs)

    def test_door_hole_detour_guard_d006_off_keeps_detour(self):
        """D006：守卫 False ⇒ 逐字节旧行为（保留暴涨绕路与 r=14 圆）。"""
        nav = self._nav(stuck_obstacle_detour_guard_enabled=False)
        nav.add_dynamic_obstacle((372.3, 525.9), 14.0)
        plan = nav.set_goal((340.0, 520.0), (380.0, 555.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"))
        self.assertGreater(float(plan.get("length_px") or 0.0), 1000.0,
                           "D006 关闭后必须保留旧绕整圈路")
        self.assertEqual(nav.dynamic_blocked, [(372.3, 525.9, 14.0)])
        self.assertFalse(nav.last_narrow_guard_cleared)

    def test_detour_guard_pop_stage_sets_flag(self):
        """弹出分支单测：减半仍暴涨 → pop 最新圆 → 恢复基线并置即时 3D 标记。"""
        class _PopGraph:
            def __init__(self):
                self.plans = 0

            def plan(self, _start, _goal, blocked_zones=None):
                self.plans += 1
                zones = list(blocked_zones or [])
                length = 2000.0 if zones else 50.0
                return {"ok": True, "length_px": length,
                        "waypoints": [(340.0, 520.0), (380.0, 555.0)],
                        "goal": (380.0, 555.0)}

            def plan_to_node(self, _start, node_id, blocked_zones=None):
                return self.plan(_start, node_id, blocked_zones=blocked_zones)

        from core.node_nav import GlobalNavigator
        logs = []
        g = _PopGraph()
        nav = GlobalNavigator(g, cfg={"stuck_side_step_sec": 0.0},
                              log=logs.append)
        nav.add_dynamic_obstacle((372.3, 525.9), 14.0)
        plan = nav.set_goal((340.0, 520.0), (380.0, 555.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"))
        self.assertAlmostEqual(float(plan.get("length_px") or 0.0), 50.0)
        self.assertEqual(nav.dynamic_blocked, [])
        self.assertEqual(nav.persistent_blocked, [])
        self.assertTrue(nav.last_narrow_guard_cleared)
        self.assertTrue(any("窄道绕路保护：弹出最新障碍圆" in s for s in logs), logs)

    def test_detour_guard_skips_legacy_stub_without_length_px(self):
        """兼容不返回 length_px 的旧单测桩：零额外 _plan 调用、逐字节旧行为。"""
        class _StubGraph:
            def __init__(self):
                self.plans = 0

            def plan(self, _start, _goal, blocked_zones=None):
                self.plans += 1
                return {"ok": True, "waypoints": [(340.0, 520.0), (380.0, 555.0)],
                        "goal": (380.0, 555.0)}

            def plan_to_node(self, _start, node_id, blocked_zones=None):
                return self.plan(_start, node_id, blocked_zones=blocked_zones)

        from core.node_nav import GlobalNavigator
        g = _StubGraph()
        nav = GlobalNavigator(g, cfg={"stuck_side_step_sec": 0.0})
        nav.add_dynamic_obstacle((372.3, 525.9), 14.0)
        plan = nav.set_goal((340.0, 520.0), (380.0, 555.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"))
        self.assertEqual(g.plans, 1, "无 length_px 时不得追加基线 _plan 调用")
        self.assertEqual(nav.persistent_blocked, [])

    # ---------------- ② 撤离宽房注圆（真实 MapGraph 跨度） ----------------
    def test_evac_wide_room_injects_obstacle(self):
        nav = self._WpNav()
        c, ctx = self._ctl(nav=nav, stuck_replan_max=5)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        first, second = self._two_ticks(c, ctx, (438.0, 329.0))
        self.assertFalse(first)
        self.assertTrue(second)
        self.assertEqual(len(nav.dynamic_blocked), 1,
                         "弧形大厅宽房（150×180px）应允许注家具圆（保留绕沙发）")
        self.assertAlmostEqual(nav.dynamic_blocked[0][2], 14.0)

    def test_evac_narrow_corridor_still_rejects_inject(self):
        nav = self._WpNav()
        c, ctx = self._ctl(nav=nav, stuck_replan_max=5)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        first, second = self._two_ticks(c, ctx, (494.0, 438.0))
        self.assertFalse(first)
        self.assertTrue(second)
        self.assertEqual(nav.dynamic_blocked, [],
                         "窄走廊（28×89px）必须继续禁注，防自堵唯一通道")

    def test_evac_wide_room_inject_d006_off(self):
        nav = self._WpNav()
        c, ctx = self._ctl(nav=nav, stuck_replan_max=5,
                           evac_wide_room_inject_enabled=False)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        self._two_ticks(c, ctx, (438.0, 329.0))
        self.assertEqual(nav.dynamic_blocked, [],
                         "D006=False 应回到「撤离段一律禁注」旧口径")

    def test_is_wide_room_at_legacy_stub_graph(self):
        c, _ctx = self._ctl(graph=FakeGraph({}))
        self.assertFalse(c._is_wide_room_at((438.0, 329.0)),
                         "FakeGraph 无二维 walkable ⇒ 宽房判据必须 False（旧行为）")

    # ---------------- ③ 撤离偶数轮 STUCK_3D_ESCAPE ----------------
    def _evac_round_ctl(self, **cfg):
        c, ctx = self._ctl(pc_exit_return_enabled=True,
                           evac_pc_no_legacy_handoff=True,
                           evac_pc_stuck_max_rounds=4,
                           stuck_side_step_sec=0.0, **cfg)
        c._evac_mode = True
        c._target = {"id": "exit", "kind": "node", "xy": None}
        c._map_open = True
        c._last_obs = {"ok": True, "x": 428.4, "y": 327.8}
        labels = []
        held = []

        def act(_ctx, label, _ready, fn=None, *a, **kw):
            labels.append(label)
            if fn is _hold_keys:
                held.append(tuple(a[1]))
            if fn is not None:
                fn(*a, **kw)
            return True

        return c, ctx, act, labels, held

    def test_evac_stuck_even_round_escalates_3d_escape(self):
        c, ctx, act, labels, held = self._evac_round_ctl()
        self.assertEqual(c._skip_target(100.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertNotEqual(c.phase, STUCK_3D_ESCAPE, "第 1 轮仍走位移脱困")
        self.assertEqual(c._skip_target(105.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertEqual(c.phase, STUCK_3D_ESCAPE,
                         "偶数轮 + 真定位 + 开图 ⇒ 必须升级 3D 逃生")
        turns = [e[1] for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(turns, [], "升级 3D 后不得再执行旧盲转 ±90°")
        self.assertNotIn(("w",), held, "升级 3D 后不得再盲进 w")
        self.assertTrue(any("STUCK_3D_ESCAPE" in s for s in ctx.logs), ctx.logs)
        self.assertTrue(any("PC 撤离 exit 卡死脱困第 2/4 轮" in s
                            for s in ctx.logs), "轮次日志仍须照常记录")

    def test_evac_stuck_even_round_d006_off_keeps_blind_turn(self):
        c, ctx, act, labels, held = self._evac_round_ctl(
            evac_stuck_3d_escape_enabled=False)
        self.assertEqual(c._skip_target(100.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertEqual(c._skip_target(105.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertNotEqual(c.phase, STUCK_3D_ESCAPE)
        self.assertEqual(c.phase, NAV_OPEN)
        turns = [e[1] for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(turns, [90.0], "D006=False 必须走旧盲转 ±90° 交替")
        self.assertIn(("w",), held, "D006=False 必须保留旧盲进 w")

    def test_evac_stuck_even_round_without_obs_keeps_blind_turn(self):
        c, ctx, act, labels, held = self._evac_round_ctl()
        c._last_obs = None
        self.assertEqual(c._skip_target(100.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertEqual(c._skip_target(105.0, "stuck", ctx=ctx, act=act,
                                        ready={"motion": True}), (True, None))
        self.assertNotEqual(c.phase, STUCK_3D_ESCAPE,
                            "无真定位时不得误升级 3D")

    # ---------------- ④ 前向门判据（wp[0]≈player 时身后门不算挡路） ----------------
    def test_door_on_route_lookahead_rejects_behind_door(self):
        nav = self._WpNav()
        nav.waypoints = [(300.0, 510.0), (310.0, 510.0), (400.0, 510.0)]
        c, _ctx = self._ctl(nav=nav, door_route_lookahead_px=12.0)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        obs = {"x": 300.0, "y": 510.0}
        self.assertEqual(c._route_target_xy(obs), (400.0, 510.0),
                         "应跳过压在玩家身上的 wp[0]/wp[1]")
        self.assertFalse(c._door_on_route(obs, (242.0, 525.0)),
                         "前向路点在东侧时，身后西门不得算挡路")

    def test_door_on_route_lookahead_d006_zero_restores_legacy(self):
        nav = self._WpNav()
        nav.waypoints = [(300.0, 510.0), (310.0, 510.0), (400.0, 510.0)]
        c, _ctx = self._ctl(nav=nav, door_route_lookahead_px=0.0)
        c._target = {"id": "exit", "kind": "node", "xy": None}
        obs = {"x": 300.0, "y": 510.0}
        self.assertEqual(c._route_target_xy(obs), (300.0, 510.0))
        self.assertTrue(c._door_on_route(obs, (242.0, 525.0)),
                        "D006=0 恢复旧退化线段（任意方向都算前方）")

    def test_stall_closed_map_door_uses_lookahead_target(self):
        nav = self._WpNav()
        nav.waypoints = [(300.0, 510.0), (310.0, 510.0), (400.0, 510.0)]
        c, _ctx = self._ctl(nav=nav, door_route_lookahead_px=12.0,
                            door_stall_icon_enabled=True, door_stall_icon_px=80.0)
        obs = {"x": 300.0, "y": 510.0}
        behind = {"xy": (242.0, 525.0), "screen": (140.0, 700.0),
                  "open": False, "angle": 90.0, "area": 20,
                  "dist": 60.0}
        ahead = {"xy": (330.0, 500.0), "screen": (700.0, 400.0),
                 "open": False, "angle": 90.0, "area": 20,
                 "dist": 32.0}
        with mock.patch.object(c, "_scan_map_doors",
                               return_value=[behind, ahead]):
            best = c._stall_closed_map_door(_ctx, obs, 100.0)
        self.assertIsNotNone(best)
        self.assertEqual(best["xy"], (330.0, 500.0),
                         "背后门必须被前瞻后的目标向量筛掉")

    # ---------------- ⑤ 全览门扫描 ROI / 小尺度补检透传 ----------------
    def test_scan_map_doors_passes_roi_and_relax(self):
        from core import door_state
        c, ctx = self._ctl(door_scan_map_roi_enabled=True,
                           door_scan_small_scale_relax_enabled=True)
        raw = [{"xy": (1000.0, 500.0), "open": False, "angle": 90.0,
                "elong": 5.0, "area": 20}]
        with mock.patch("core.door_state.read_doors", return_value=raw) as rd:
            out = c._scan_map_doors(ctx, {"x": 300.0, "y": 400.0,
                                          "player_area": 82.0})
        self.assertEqual(len(out), 1)
        kwargs = rd.call_args.kwargs
        self.assertEqual(kwargs.get("map_roi"), door_state.MAP_PANEL_ROI)
        self.assertIs(kwargs.get("small_scale_relax"), True)

    def test_scan_map_doors_d006_off_keeps_legacy_call(self):
        c, ctx = self._ctl(door_scan_map_roi_enabled=False,
                           door_scan_small_scale_relax_enabled=False)
        with mock.patch("core.door_state.read_doors",
                        return_value=[]) as rd:
            c._scan_map_doors(ctx, {"x": 300.0, "y": 400.0,
                                    "player_area": 82.0})
        kwargs = rd.call_args.kwargs
        self.assertNotIn("map_roi", kwargs, "D006 双关不得传新参数")
        self.assertNotIn("small_scale_relax", kwargs, "D006 双关不得传新参数")
        self.assertAlmostEqual(kwargs.get("scale"), 82.0 / 1215.0)


class B23CalibAndDoorDeferTests(unittest.TestCase):
    """★ 2026-12-06 b23（D006 可回退）：标定期暂停卡死计时 + 未标定态延后开门。

    ① 标定探针是「原地单键短脉冲」，旧看门狗会在第 1 拍就判卡死并弃锚点；
    ② `set_goal(reset_vectors=True)` 首拍仍在标定，`vec_w=None` 时全览门图标一命中
       就进开门相位，会按默认键方向背向真门空跑约 15s。
    """

    OBS = {"ok": True, "x": 60.0, "y": 60.0}

    def _base(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(stuck_replan_sec=4.0, stuck_replan_px=5.0,
                      stuck_side_step_sec=0.0, stuck_replan_max=3,
                      target_timeout_sec=0.0, door_cooldown_sec=0.0,
                      door_interact_px=24.0, door_map_trigger_px=72.0))
        c.update(cfg)
        ctx = FakeCtx()
        nav = FakeNavigator()
        ctrl = GlobalRouteController(
            cfg=c, graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True, clock=lambda: 100.0, log=ctx.log)
        ctrl._target = {"id": "exit", "kind": "xy", "xy": (470.0, 430.0)}
        return ctrl, ctx, nav

    @staticmethod
    def _act():
        return lambda *a, **kw: True

    # ------------------------------------------------ ① 标定期暂停卡死计时
    def test_calib_pause_refreshes_anchor_and_never_replans(self):
        c, ctx, nav = self._base()
        nav.status = "calibrating"
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, self.OBS, self._act(), {"motion": True}),
            "首拍初始化锚点，不判卡死")
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 104.2, self.OBS, self._act(), {"motion": True}),
            "标定期即使超过 stuck_replan_sec 也不判卡死")
        self.assertEqual(c._stuck_replans, 0, "标定期绝不递增脱困计数/弃锚点")
        self.assertEqual(c._stuck_since, 104.2, "计时基线必须刷新到本拍")
        self.assertEqual(c._stuck_anchor, (60.0, 60.0))
        self.assertEqual(c._stuck_box_hist, [], "包围盒历史也必须清空重建")
        # 标定结束（同点再等满窗）→ 旧看门狗立即恢复工作。
        nav.status = "navigating"
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 108.4, self.OBS, self._act(), {"motion": True}),
            "标定完成后卡死判据必须恢复")
        self.assertEqual(c._stuck_replans, 1)

    def test_calib_pause_d006_off_restores_old_behavior(self):
        c, ctx, nav = self._base(stuck_pause_during_calib_enabled=False)
        nav.status = "calibrating"
        self.assertFalse(c._maybe_replan_stuck(
            ctx, 100.0, self.OBS, self._act(), {"motion": True}))
        self.assertTrue(c._maybe_replan_stuck(
            ctx, 104.2, self.OBS, self._act(), {"motion": True}),
            "D006 关 ⇒ 逐字节旧行为：标定期照样判卡死")
        self.assertEqual(c._stuck_replans, 1)

    # ------------------------------------------------ ② 未标定态不抢跑开门
    def _door(self, dist, **cfg):
        c, ctx, nav = self._base(**cfg)
        c._map_open = True
        c._door_open_count = 0
        c._door_last_at = 0.0
        c._route_closed_map_door = lambda *_a: {
            "xy": (470.0, 405.0), "screen": (960.0, 540.0), "open": False,
            "dist": float(dist), "angle": 90.0, "area": 20.0}
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        return c, ctx, nav, begun

    def test_calibrating_far_door_defers_begin(self):
        c, ctx, nav, begun = self._door(40.0)
        nav.status = "calibrating"
        self.assertFalse(c._maybe_begin_door(ctx, self._act(), self.OBS, 100.0),
                         "标定期门距 40px > 24px ⇒ 本拍不进门相位")
        self.assertEqual(begun, [], "必须先让 NAV_WALK 跑完探针标定 vec_w")
        self.assertIn("暂不进门相位", "\n".join(ctx.logs))

    def test_calibrating_near_door_still_begins(self):
        c, ctx, nav, begun = self._door(20.0)
        nav.status = "calibrating"
        self.assertTrue(c._maybe_begin_door(ctx, self._act(), self.OBS, 100.0),
                         "已贴门（20px ≤ 24px）仍必须立即进门相位按 F")
        self.assertEqual(len(begun), 1)
        self.assertEqual(begun[-1][-1], "map")

    def test_calibrated_far_door_begins_immediately(self):
        c, ctx, nav, begun = self._door(40.0)
        nav.status = "navigating"
        self.assertTrue(c._maybe_begin_door(ctx, self._act(), self.OBS, 100.0),
                         "标定完成（非 calibrating）⇒ 40px 照旧提前开门")
        self.assertEqual(len(begun), 1)

    def test_door_defer_d006_off_restores_race(self):
        c, ctx, nav, begun = self._door(
            40.0, door_defer_until_calibrated_enabled=False)
        nav.status = "calibrating"
        self.assertTrue(c._maybe_begin_door(ctx, self._act(), self.OBS, 100.0),
                         "D006 关 ⇒ 逐字节旧行为：标定期也抢跑开门")
        self.assertEqual(len(begun), 1)

    def test_new_key_defaults_and_controller_reads(self):
        gr = config.GLOBAL_ROUTE
        self.assertAlmostEqual(gr["calib_probe_sec"], 0.60)
        self.assertIs(gr["stuck_pause_during_calib_enabled"], True)
        self.assertIs(gr["door_defer_until_calibrated_enabled"], True)
        on, _ctx, _nav = self._base()
        self.assertIs(on.stuck_pause_during_calib_enabled, True)
        self.assertIs(on.door_defer_until_calibrated_enabled, True)
        off, _ctx2, _nav2 = self._base(
            stuck_pause_during_calib_enabled=False,
            door_defer_until_calibrated_enabled=False)
        self.assertIs(off.stuck_pause_during_calib_enabled, False)
        self.assertIs(off.door_defer_until_calibrated_enabled, False)


class B25MapOcrSkipAndZeroStepStuckTests(unittest.TestCase):
    """★ 2026-12-06 b25（D006 可回退）：开图跳过被遮挡的冗余 OCR + 零步禁判卡死。

    ① `Explore.update()` 在全览地图覆盖 HUD 期间跳过必返 None 的
       `p.backpack_value`（CPU OCR 516ms）与被地图盖住的 `p.prep`，但
       `pol.poll_pickup`（绿3.5 拾取面板）与 `settings_page`（误开设置页 ESC）不跳；
    ② `NAV_WALK` 成功 `set_goal` 后、真正迈出第 1 步 WASD 前不判「位置未变」；
       迈步后原地停满窗口仍正常触发脱困重规划。
    """

    OBS = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
           "player_screen": (960.0, 540.0)}

    class _TrapPercept:
        """`prep` / `backpack_value` / `settings_page` 都是**会记账的属性**。"""

        def __init__(self, backpack=5000):
            self.hud_alive = True
            self.prep_reads = 0
            self.backpack_reads = 0
            self.settings_reads = 0
            self._backpack = backpack
            self.threats = None
            self.door = {}
            self.nav_button = {"found": False}
            self.submit = {"found": False}
            self.settle = {"found": False}
            self.radar_present = False
            self.guides = ()
            self.eye = {"found": False}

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
        """零设备桩：`map_open` 由用例控制，`tick` 只记账并占用本拍。"""

        def __init__(self, map_open=True):
            self.map_open = bool(map_open)
            self.ticks = []

        def should_exempt_stall(self):
            return False

        def tick(self, ctx, now, act, percept=None, ready=None):
            self.ticks.append((float(now), percept))
            return True, None

    class _Pol:
        def __init__(self):
            self.polls = 0

        def poll_pickup(self, *_a, **_k):
            self.polls += 1
            return None

    @staticmethod
    def _act(records):
        def _call(ctx_, what, ready_, fn=None, *a, **kw):
            records.append(what)
            return True
        return _call

    # ------------------------------------------------ ① Explore 开图跳过冗余 OCR
    def _explore(self):
        from tasks import states as _states
        exp = _states.Explore()
        exp._prep_hold = False
        exp._last_prep = 0.0
        exp._last_check = 0.0
        exp._last_settings = None
        exp._last_hp = None
        exp._peak = None
        exp._evac_step = lambda ctx, p: None
        return exp

    def _run_explore(self, *, enabled, map_open=True, backpack=5000):
        gr, pol, trap = self._FakeGR(map_open), self._Pol(), self._TrapPercept(backpack)
        ctx = FakeCtx()
        ctx.perceive = lambda: trap
        exp = self._explore()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"enabled": True,
                              "explore_skip_map_ocr_enabled": enabled}), \
                mock.patch("core.global_route.controller", return_value=gr), \
                mock.patch("tasks.states._policy", return_value=pol), \
                mock.patch("tasks.states._sniff_tick", return_value=False):
            self.assertIsNone(exp.update(ctx))
        return gr, pol, trap

    def test_map_open_skips_prep_and_backpack_but_keeps_pickup_and_tick(self):
        gr, pol, trap = self._run_explore(enabled=True, map_open=True)
        self.assertEqual(trap.prep_reads, 0, "开图时不得读被遮挡的 p.prep")
        self.assertEqual(trap.backpack_reads, 0,
                         "开图时不得跑 516ms 且必返 None 的 p.backpack_value")
        self.assertEqual(pol.polls, 1, "绿3.5 拾取面板 poll_pickup 100% 不跳过")
        self.assertEqual(trap.settings_reads, 1,
                         "误开设置页 ESC 保护不跳过（settings_page 照旧读）")
        self.assertEqual(len(gr.ticks), 1, "GlobalRoute 照旧接管本拍")

    def test_d006_off_reads_both_ocr_even_when_map_open(self):
        gr, pol, trap = self._run_explore(enabled=False, map_open=True)
        self.assertEqual(trap.prep_reads, 1, "D006 关 ⇒ 逐字节旧行为：读 p.prep")
        self.assertEqual(trap.backpack_reads, 1,
                         "D006 关 ⇒ 逐字节旧行为：读 p.backpack_value")
        self.assertEqual(pol.polls, 1)
        self.assertEqual(len(gr.ticks), 1)

    def test_map_closed_reads_both_ocr(self):
        gr, pol, trap = self._run_explore(enabled=True, map_open=False)
        self.assertEqual(trap.prep_reads, 1, "关图态（无遮挡）必须读 prep")
        self.assertEqual(trap.backpack_reads, 1, "关图态必须读背包")
        self.assertEqual(pol.polls, 1)

    # ------------------------------------------------ ② NAV_WALK 零步禁判卡死
    def _walk_ctl(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            stuck_replan_sec=3.0, stuck_replan_px=5.0, stuck_replan_max=2,
            stuck_side_step_sec=0.0, stuck_3d_escape_enabled=False,
            target_timeout_sec=0.0, door_cooldown_sec=0.0,
            door_interact_px=24.0, door_map_trigger_px=72.0,
            run_refresh_map_close_enabled=False,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        nav = FakeNavigator()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(obs=dict(self.OBS)), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        ctrl.phase = NAV_WALK
        ctrl._map_open = True
        ctrl._target = {"id": "room", "kind": "xy", "xy": (470.0, 430.0)}
        ctrl._need_goal = True
        return ctrl, ctx, nav

    def test_zero_step_after_set_goal_never_triggers_stuck(self):
        c, ctx, nav = self._walk_ctl()
        acts = []
        act = self._act(acts)
        ready = {"motion": True, "nav_map": True}
        nav.results = [
            {"status": "hold_stop", "keys": []},      # set_goal 首拍：keys=[]
            {"status": "hold_stop", "keys": []},      # 3.5s 后仍零步
            {"status": "navigating", "keys": ["w"]},  # 真正迈出第 1 步
            {"status": "hold_stop", "keys": []},      # 之后原地停住
        ]
        c.tick(ctx, 10.0, act, ready=ready)
        self.assertEqual(len(nav.goals), 1, "首拍必须成功 set_goal")
        self.assertTrue(c._stuck_awaiting_first_step, "set_goal 后必须置位零步守卫")

        c.tick(ctx, 13.5, act, ready=ready)
        self.assertTrue(c._stuck_awaiting_first_step)
        self.assertEqual(c._stuck_replans, 0, "未迈第 1 步前绝不递增脱困计数/弃锚点")
        self.assertNotIn("未变", "\n".join(ctx.logs), "零步不得判「位置未变」")

        c.tick(ctx, 14.0, act, ready=ready)
        self.assertTrue(any("WASD" in x for x in acts), "本拍必须真的发出 WASD")
        self.assertFalse(c._stuck_awaiting_first_step, "实际发步后必须清零守卫")

        c.tick(ctx, 17.2, act, ready=ready)    # 原地停满 3.2s ≥ 3.0s
        self.assertEqual(c._stuck_replans, 1, "迈步后停住必须正常判卡死并重规划")
        self.assertIn("位置 3.0s 未变", "\n".join(ctx.logs))

    def test_d006_off_zero_step_reproduces_old_stuck(self):
        c, ctx, nav = self._walk_ctl(stuck_require_step_since_anchor_enabled=False)
        acts = []
        act = self._act(acts)
        ready = {"motion": True, "nav_map": True}
        nav.results = [{"status": "hold_stop", "keys": []},
                       {"status": "hold_stop", "keys": []}]
        c.tick(ctx, 10.0, act, ready=ready)
        c.tick(ctx, 13.5, act, ready=ready)
        self.assertEqual(c._stuck_replans, 1,
                         "D006 关 ⇒ 逐字节旧行为：零步 3.5s 即判卡死")
        self.assertIn("位置 3.0s 未变", "\n".join(ctx.logs))

    def test_new_key_defaults_and_controller_reads(self):
        self.assertIs(config.SETTLE["poll_skip_map_open"], True)
        self.assertIs(config.GLOBAL_ROUTE["explore_skip_map_ocr_enabled"], True)
        self.assertIs(config.GLOBAL_ROUTE["stuck_require_step_since_anchor_enabled"],
                      True)
        on, _ctx, _nav = self._walk_ctl()
        self.assertIs(on.stuck_require_step_since_anchor_enabled, True)
        off, _ctx2, _nav2 = self._walk_ctl(
            stuck_require_step_since_anchor_enabled=False)
        self.assertIs(off.stuck_require_step_since_anchor_enabled, False)


class B27EvacDoorThreeFixesTests(unittest.TestCase):
    """★ 2026-12-06 b27（18:56 局 39k 撤离卡 `door_south_w` · D006 可回退）。

    真机事故（`journal_20261206_185620.log` 19:09:24–19:10:20）：满载 39,000 切撤离，
    抵红0 西门 `door_south_w (246.0, 530.1)` 时倒计时还剩 2:15，却因三处连环缺陷
    未能推开最后一扇关着的门直至超时。本类覆盖：

      ① P0-1 `door_max_per_spot_enabled=True`：`_eff_stuck_params()[2]` 从整局
         `_door_open_count` 改为门位半径聚簇计数；探索期开过 2 扇别的门后，撤离
         时间压（door_max=1）下第 3 扇新门必须放行；同一门位仍拦；20 次整局硬上限
         仍生效。False = 逐字节旧全局锁（复现 19:09 死锁）。
      ② P0-2 `door_stall_occluded_px=16.0`：玩家黄盘 `dist<=16px` 物理压住门图标
         时豁免 `door_stall_require_icon_enabled`；`dist=24px` 仍按 210844 语义拦。
         0.0 = 关闭豁免（D006）。
      ③ P0-3 `stuck_3d_door_check_after_step_enabled=True`：`STUCK_3D_ESCAPE`
         转向/前探重抓帧后补检 `DoorPromptReader`，命中 `indoor_shut 0.981` 当场
         按 F 并以 `door_opened` 收尾；False = 只在入口顶部查一次（旧行为）。

    全部用纯内存桩，不依赖 AppData 实拍帧路径，CI/跨机 100% 可复现。
    """

    OBS = {"ok": True, "x": 239.0, "y": 530.0, "scale": 1.0,
           "player_screen": (960.0, 540.0), "player_area": 82.0}
    DOOR_XY = (246.0, 530.1)
    # 实拍 `190938_054_tick_NAV_OPEN.jpg` 的 `DoorPromptReader` 读数（纯内存复刻）。
    SHUT_190938 = {"present": True, "kind": "indoor_shut", "active": False,
                   "icon_bright": 0.92, "ring_bright": 0.04, "kind_score": 0.981}

    class _RefreshCtx(FakeCtx):
        """记录 `perceive(refresh=...)` 调用的 FakeCtx（验证前探后确实刷新感知）。"""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.perceive_refresh = []

        def perceive(self, refresh=False):
            self.perceive_refresh.append(bool(refresh))
            return super().perceive()

    def _cfg_on(self, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            # b27 三开关显式开启（config_overrides 默认关，保旧用例逐字节）。
            door_max_per_spot_enabled=True,
            door_stall_occluded_px=16.0,
            door_stall_require_icon_enabled=True,
            stuck_3d_door_check_enabled=True,
            stuck_3d_door_check_after_step_enabled=True,
            stuck_tuning_enabled=True,
            evac_time_pressure_enabled=True,
            stuck_3d_step_sec=0.0,
            stuck_3d_backoff_sec=0.0,
            door_phase_timeout_sec=0.0,
            door_cooldown_sec=0.0,
            door_f_wait_sec=0.0,
            door_prompt_wait_sec=0.0,
            door_sweep_enabled=False,
            door_blind_f_enabled=False,
            door_stall_icon_enabled=False,
        ))
        c.update(cfg)
        return c

    def _ctl(self, ctx=None, **cfg):
        ctx = ctx if ctx is not None else FakeCtx()
        c = GlobalRouteController(
            cfg=self._cfg_on(**cfg), graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(found=True), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    # ------------------------------------------------------------ ① P0-1a 门位计数
    def test_spot_cap_allows_evac_last_door_but_blocks_same_spot_and_hard_cap(self):
        c, ctx = self._ctl()
        c._evac_mode = True
        c._raid_deadline_at = 300.0
        self.assertEqual(c._eff_stuck_params(), (2.5, 1, 1),
                         "撤离时间压 door_max 必须仍为 1")
        # 探索期 19:01:39 / 19:04:29 先后开了 2 扇别的门（不同门位）。
        c._door_open_count = 2
        c._record_door_spot_open((100.0, 100.0))
        c._record_door_spot_open((500.0, 600.0))
        self.assertEqual(c._door_spot_opened_count(self.DOOR_XY), 0,
                         "新门位 `door_south_w` 计数必须为 0")
        c._map_open = True
        c._scan_map_doors = lambda _ctx, _obs: [
            {"xy": self.DOOR_XY, "dist": 7.0, "open": False}]
        c._door_on_route = lambda _obs, _xy: True
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        act = lambda *a, **kw: True
        self.assertTrue(
            c._maybe_begin_door(ctx, act, self.OBS, 100.0),
            "探索期已开 2 扇别的门 → 撤离时间压下第 3 扇新门必须放行（19:09 死锁修复）")
        self.assertEqual(begun[-1][4], self.DOOR_XY)
        self.assertEqual(begun[-1][-1], "map")

        # 同一门位（坐标抖 1.5px）已按过 1 次 → 时间压 1 次上限仍必须拦。
        c._door_open_count = 3
        c._record_door_spot_open((247.5, 529.0))
        c._door_last_at = -1000.0
        self.assertTrue(c._door_spot_capped((246.0, 530.1)),
                        "同一门位坐标抖 1~5px 必须聚簇累加")
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "同一门位已开 1 次 → 时间压下不得重复进门相位")

        # 20 次整局硬上限仍生效（换新门位也不放行，保 194501/b15 单测语义）。
        c._door_open_count = 20
        c._door_last_at = -1000.0
        self.assertFalse(c._maybe_begin_door(ctx, act, self.OBS, 100.0),
                         "door_max_count=20 整局硬上限不得被门位计数绕过")

    # ------------------------------------------------------------ ② P0-1b D006
    def test_d006_off_restores_global_count_lock(self):
        c, ctx = self._ctl(door_max_per_spot_enabled=False)
        c._evac_mode = True
        c._raid_deadline_at = 300.0
        c._door_open_count = 2
        c._record_door_spot_open((100.0, 100.0))
        c._record_door_spot_open((500.0, 600.0))
        c._map_open = True
        c._scan_map_doors = lambda _ctx, _obs: [
            {"xy": self.DOOR_XY, "dist": 7.0, "open": False}]
        c._door_on_route = lambda _obs, _xy: True
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        self.assertFalse(c._door_spot_capped(self.DOOR_XY),
                         "D006 关 ⇒ 门位闸恒 False")
        self.assertFalse(
            c._maybe_begin_door(ctx, lambda *a, **kw: True, self.OBS, 100.0),
            "D006 关 ⇒ 逐字节旧行为：整局 2 >= 时间压 1 拒绝第 3 扇新门")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ③ P0-2a 黄盘遮挡豁免
    def _stall_ctl(self, dist=7.0, **cfg):
        c, ctx = self._ctl(**cfg)
        c._map_open = True
        c._stall_count = 2
        c._nearest_graph_door = lambda _obs: (self.DOOR_XY, float(dist))
        c._door_on_route = lambda _obs, _xy: True
        c._door_is_skipped = lambda _xy, _now: False
        c._scan_map_doors = lambda _ctx, _obs: []   # 黄盘盖住 → 全览 0 扇
        begun = []
        c._begin_door = lambda *a, **k: (begun.append(a), True)[1]
        return c, ctx, begun

    def test_occluded_player_dot_exempts_stall_icon_gate(self):
        c, ctx, begun = self._stall_ctl()
        self.assertTrue(
            c._maybe_begin_door(ctx, lambda *a, **kw: True, self.OBS, 100.0),
            "dist=7.0px ≤ 16px 黄盘遮挡 → 必须豁免图标门槛进 DOOR_OPEN 3D 实检")
        self.assertEqual(begun[-1][-1], "stall")
        self.assertEqual(begun[-1][4], self.DOOR_XY)
        self.assertIn("黄盘物理遮挡图标", "\n".join(ctx.logs))

    def test_occluded_exemption_only_within_16px(self):
        c, ctx, begun = self._stall_ctl(dist=24.0)
        self.assertFalse(
            c._maybe_begin_door(ctx, lambda *a, **kw: True, self.OBS, 100.0),
            "dist=24.0px > 16px 不在黄盘遮挡半径 → 210844 语义仍必须拦")
        self.assertEqual(begun, [])
        self.assertIn("stall 门假设无图标证据 → 不进门相位", "\n".join(ctx.logs))

    # ------------------------------------------------------------ ④ P0-2b D006
    def test_d006_off_occluded_px_zero_still_blocks(self):
        c, ctx, begun = self._stall_ctl(door_stall_occluded_px=0.0)
        self.assertFalse(
            c._maybe_begin_door(ctx, lambda *a, **kw: True, self.OBS, 100.0),
            "door_stall_occluded_px=0.0 ⇒ 逐字节旧行为仍拦 dist=7px")
        self.assertEqual(begun, [])

    # ------------------------------------------------------------ ⑤ P0-3a 前探后补检
    def _stuck_ctl(self, ctx=None, **cfg):
        c, ctx = self._ctl(ctx=ctx, **cfg)
        c._map_open = False
        c._target = {"id": "exit", "kind": "xy", "xy": (246.0, 530.0)}
        c.phase = STUCK_3D_ESCAPE
        c._stuck_3d_state = {
            "t0": 100.0, "reason": "replan_level", "deep_retreat": False,
            "xy0": (239.0, 530.0), "ux": 0.0, "uy": -1.0,
            "map_turn_deg": -14.0, "map_turn_applied": True,
            "extra_yaw_deg": 0.0, "stage": "orient", "probes_done": 0,
            "moved_steps": 0, "backoff_done": True, "pre_step_frame": None,
            "door_tried": False,
        }
        return c, ctx

    @staticmethod
    def _act(rec):
        from core import global_route as gr

        def act(ctx_, label, ready_, fn=None, *a, **kw):
            rec.append((label, fn, a))
            if fn is not None and fn is not gr._hold_keys:
                fn(*a, **kw)
            return True
        return act

    def test_step_probe_door_prompt_pressed_then_door_opened(self):
        from core import global_route as gr

        ctx = self._RefreshCtx()
        c, ctx = self._stuck_ctl(ctx=ctx)
        rec = []
        act = self._act(rec)
        # 首拍 orient：旧感知无门（19:09:38 转向时尚未弹提示）→ 本拍走到 step。
        ctx._door = {}
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 100.0, act, {"motion": True}, {}))
        self.assertEqual(c._stuck_3d_state["stage"], "step")
        self.assertFalse([x for x in rec if x[1] is gr._press_key])

        # 前探 W 后最新帧弹出 indoor_shut 0.981（实拍 `190938_054`）。
        ctx._door = dict(self.SHUT_190938)
        with mock.patch.object(gr, "measure_step_motion",
                               lambda *a, **k: {"valid": True, "moved": True}):
            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 100.7, act, {"motion": True}, {}))
        f_calls = [x for x in rec if x[1] is gr._press_key]
        self.assertEqual(len(f_calls), 1, "前探贴门必须当场按一次 F")
        self.assertEqual(tuple(f_calls[0][2][1:]), ("f",))
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertEqual(c.phase, NAV_OPEN,
                         "按 F 后必须 door_opened 收尾回 NAV_OPEN 重开图")
        self.assertIsNone(c._stuck_3d_state)
        self.assertTrue(any("door_opened" in s for s in ctx.logs), ctx.logs)
        self.assertTrue(ctx.perceive_refresh[-1],
                        "前探抓帧后必须用 refresh=True 补检最新帧")

        # 不重按第二次 F：状态已清空，下一拍只做防御性收尾。
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 101.0, act, {"motion": True}, {}))
        self.assertEqual(len([x for x in rec if x[1] is gr._press_key]), 1)

    def test_orient_turn_refresh_sees_door_and_presses_f(self):
        from core import global_route as gr

        ctx = self._RefreshCtx()
        c, ctx = self._stuck_ctl(ctx=ctx)
        c._stuck_3d_state["map_turn_applied"] = False
        c._stuck_3d_state["map_turn_deg"] = -14.0
        ctx._door = dict(self.SHUT_190938)
        rec = []
        act = self._act(rec)
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 100.0, act, {"motion": True}, {}))
        self.assertTrue(any("地图净空转向" in x[0] for x in rec),
                        "首拍必须按 -14° 地图净空方向转向")
        self.assertEqual(len([x for x in rec if x[1] is gr._press_key]), 1,
                         "转向重抓帧后刷新感知命中门提示 → 必须补按 F")
        self.assertTrue(c._stuck_3d_state.get("door_tried"))
        self.assertEqual(c._stuck_3d_state.get("stage"), "orient",
                         "按完 F 本拍停在 orient，下一拍继续/收尾")

    # ------------------------------------------------------------ ⑥ P0-3b D006
    def test_d006_off_step_door_prompt_not_pressed(self):
        from core import global_route as gr

        c, ctx = self._stuck_ctl(
            ctx=FakeCtx(), stuck_3d_door_check_after_step_enabled=False)
        rec = []
        act = self._act(rec)
        ctx._door = {}
        self.assertTrue(c._tick_stuck_3d_escape(
            ctx, 100.0, act, {"motion": True}, {}))
        ctx._door = dict(self.SHUT_190938)
        with mock.patch.object(gr, "measure_step_motion",
                               lambda *a, **k: {"valid": True, "moved": True}):
            self.assertTrue(c._tick_stuck_3d_escape(
                ctx, 100.7, act, {"motion": True}, {}))
        self.assertEqual([x for x in rec if x[1] is gr._press_key], [],
                         "D006 关 ⇒ 前探后出现 indoor_shut 也不得按 F")
        self.assertEqual(c.phase, NAV_OPEN)
        self.assertTrue(any("结束（moved）" in s for s in ctx.logs), ctx.logs)

    # ------------------------------------------------------------ ⑦ P0-3c 实拍形状钉子
    def test_190938_shape_prompt_is_actionable_after_refresh(self):
        """纯内存复刻 `190938_054_tick_NAV_OPEN.jpg`：present+indoor_shut+未 active。"""
        from core import global_route as gr

        ctx = self._RefreshCtx()
        c, ctx = self._ctl(ctx=ctx)
        ctx._door = dict(self.SHUT_190938)
        st = {"door_tried": False}
        rec = []
        self.assertTrue(c._try_stuck_3d_door(
            ctx, 100.0, self._act(rec), {"motion": True}, None, st,
            refresh=True))
        self.assertTrue(st["door_tried"])
        self.assertEqual(len([x for x in rec if x[1] is gr._press_key]), 1)
        self.assertTrue(ctx.perceive_refresh[-1])

    # ------------------------------------------------------------ ⑧ 默认值 + reset 清理
    def test_config_defaults_and_reset_clears_spot_counts(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["door_max_per_spot_enabled"], True)
        self.assertEqual(float(g["door_stall_occluded_px"]), 16.0)
        self.assertIs(g["stuck_3d_door_check_after_step_enabled"], True)
        # 红线配置值必须保持原值（b27 不得动）。
        self.assertEqual(int(g["evac_pressure_door_max"]), 1)
        self.assertIs(g["door_stall_require_icon_enabled"], True)
        self.assertEqual(int(g["door_max_count"]), 20)
        self.assertEqual(float(g["door_interact_px"]), 24.0)
        self.assertEqual(float(g["door_phase_timeout_sec"]), 18.0)
        self.assertEqual(float(g["door_sweep_budget_sec"]), 12.0)
        self.assertIs(g["evac_stuck_inject_enabled"], False)

        c, _ctx = self._ctl()
        self.assertIs(c.door_max_per_spot_enabled, True)
        self.assertEqual(c.door_stall_occluded_px, 16.0)
        self.assertIs(c.stuck_3d_door_check_after_step_enabled, True)
        self.assertEqual(c._door_spot_counts, [])
        c._record_door_spot_open((246.0, 530.1))
        c._record_door_spot_open((247.0, 531.0))
        c._door_open_count = 1
        self.assertEqual(c._door_spot_opened_count((246.0, 530.1)), 2)
        self.assertEqual(len(c._door_spot_counts), 1,
                         "坐标抖动 1~2px 必须聚成同一门位")
        c.reset()
        self.assertEqual(c._door_spot_counts, [], "reset() 必须跨局清空门位账本")
        self.assertEqual(c._door_open_count, 0)


class FixB28LiveFourIssuesTests(unittest.TestCase):
    """2026-12-06 b28 四合一实战缺陷（journal_20261206_200921）回归钉子。

    P0-1 击杀后清过期大地图贴身红标 / P0-2 Q 对准高亮消退直行 /
    P0-3 全览半迷雾紫箱 7×7 局部高通 / 全部 D006 可回退。
    """

    @staticmethod
    def _act(_ctx=None, _what=None, _ready=None, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    # ---------------------------------------------------------------- P0-1
    def _fight_ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg), graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        c.fight_on = True
        c.fight_cooldown_sec = 0.0
        c._sync_actual_map = lambda _ctx: False
        c._fight_pending = True
        c._fight_pending_since = 100.0
        c._map_open = False
        c._fight_last_at = 0.0
        c._map_threat_triggered = ((1159.0, 330.0), 9.2)
        return c, ctx

    def _fight_cfg(self, **kw):
        base = dict(fight_clear_confirm_ticks=2, p4_force_on_map_red=True,
                    p4_force_on_map_red_require_radar=False,
                    p4_map_red_close_px=22.0, map_threat_min_dist_px=4.0,
                    map_red_blind_max_hits=2,
                    map_red_clear_after_radar_hit_enabled=True)
        base.update(kw)
        return base

    def test_radar_hit_then_empty_clears_stale_red_and_zero_blind_swings(self):
        """大地图 dist=9.2 关图 → 小雷达真命中 1 刀 → 下拍空 ⇒ 清红标、2 拍解除。"""
        c, ctx = self._fight_ctl(**self._fight_cfg())
        c._fight_radar_hits = 1
        fought, ended = [], []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        empty = types.SimpleNamespace(threats=None)
        self.assertTrue(c._maybe_fight(ctx, 101.0, self._act, {"motion": True}, empty))
        self.assertIsNone(c._map_threat_triggered,
                          "小雷达已命中过且本拍空 → 必须清除关图前过期红标")
        self.assertEqual(fought, [], "清除后绝不能对空地盲挥")
        self.assertEqual(c._fight_clear_ticks, 1)
        self.assertTrue(c._maybe_fight(ctx, 102.0, self._act, {"motion": True}, empty))
        self.assertEqual(ended, [102.0], "连续 2 拍无威胁必须正常结束迎战")
        self.assertEqual(fought, [], "全程 0 次盲挥")
        self.assertIn("本轮已由小雷达命中 1 刀且小雷达已空 → 清除关图前过期大地图红标",
                      "\n".join(ctx.logs))

    def test_d006_off_radar_hit_keeps_old_b13_blind_swings(self):
        """map_red_clear_after_radar_hit_enabled=False → 红标永不清，旧 b13 保命盲挥。"""
        c, ctx = self._fight_ctl(**self._fight_cfg(
            map_red_clear_after_radar_hit_enabled=False))
        c._fight_radar_hits = 1
        fought, ended = [], []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        empty = types.SimpleNamespace(threats=None)
        for t in (101.0, 102.0, 103.0, 104.0, 105.0):
            c._maybe_fight(ctx, t, self._act, {"motion": True}, empty)
        self.assertIsNotNone(c._map_threat_triggered, "D006 关闭 → 红标不得清除")
        self.assertEqual(ended, [], "旧行为必须一直保持 pending")
        self.assertEqual(len(fought), 5, "旧行为必须继续盲挥（逐字节回退）")
        self.assertNotIn("清除关图前过期大地图红标", "\n".join(ctx.logs))

    def test_zero_radar_hits_never_clears_hug_red(self):
        """小雷达全程 0 命中 ⇒ 即便开关打开也绝不清红标（既有 b13 单测兼容铁律）。"""
        c, ctx = self._fight_ctl(**self._fight_cfg())
        c._fight_radar_hits = 0
        fought, ended = [], []
        c._fight_now = lambda _c, now, _a, th: (fought.append((now, th)), True)[1]
        c._end_fight_pending = \
            lambda now=None, giveup=False: (ended.append(now), True)[1]
        empty = types.SimpleNamespace(threats=None)
        for t in (101.0, 102.0, 103.0, 104.0, 105.0):
            c._maybe_fight(ctx, t, self._act, {"motion": True}, empty)
        self.assertIsNotNone(c._map_threat_triggered)
        self.assertEqual(ended, [])
        self.assertEqual(len(fought), 5, "0 命中仍须保持既有保命盲挥")
        self.assertNotIn("清除关图前过期大地图红标", "\n".join(ctx.logs))

    def test_fight_now_counts_only_real_radar_hit(self):
        """_fight_now：非 map_red 的 hit 才计入 _fight_radar_hits；map_red 不计。"""
        c, ctx = self._fight_ctl(**self._fight_cfg())
        c._read_inventory = lambda *a, **k: None
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "stub")):
            c._fight_now(ctx, 10.0, self._act,
                         {"radius": 30.0, "source": "radar",
                          "bearing_deg": 0.0})
        self.assertEqual(c._fight_radar_hits, 1,
                         "小雷达真实命中必须计数")
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "stub")):
            c._fight_now(ctx, 11.0, self._act,
                         {"radius": 15.0, "source": "map_red",
                          "bearing_deg": None})
        self.assertEqual(c._fight_radar_hits, 1,
                         "map_red 兜底刀绝不计入小雷达命中")

    def test_radar_hits_reset_on_request_evac_and_end_fight(self):
        c, _ctx = self._fight_ctl(**self._fight_cfg())
        c._fight_radar_hits = 3
        c.request_evac("test_b28")
        self.assertEqual(c._fight_radar_hits, 0,
                         "request_evac 必须清零小雷达命中计数")
        c._fight_radar_hits = 4
        c._map_threat_triggered = None
        c._fight_pending = True
        c._end_fight_pending(now=123.0)
        self.assertEqual(c._fight_radar_hits, 0,
                         "_end_fight_pending 必须清零小雷达命中计数")

    # ---------------------------------------------------------------- P0-2
    def _q_ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(q_approach_sec=0.0, inventory_enabled=False, **cfg),
            graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(target=None),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        return c, ctx

    _Q_TARGET = {"name": "紫箱", "kind": "big_chest", "priority": 3,
                 "value": 8000, "center": (1025, 400),
                 "box": (980, 380, 1080, 430), "dx_px": 65,
                 "dx_norm": 0.2, "is_purple": True}

    def _q_wait_empty(self, c, ctx, t=10.0):
        c._q_reacquire_used = c.q_reacquire_max
        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c.phase = Q_WAIT
        return c._tick_q(ctx, t, self._act,
                         {"motion": True, "q_scan": True}, None)

    def test_q_aim_small_align_marks_aligned_then_fade_approaches(self):
        """Q_AIM dx=+65px（死区 60、对准阈 120）小幅对准 → 高亮消退不弃箱，切 Q_APPROACH 直行。"""
        c, ctx = self._q_ctl(q_align_dead_px=60.0, q_px_per_deg=15.0,
                             q_max_turn_deg=35.0)
        c._q_target = dict(self._Q_TARGET)
        c.phase = Q_AIM
        c._tick_q(ctx, 10.0, self._act, {"motion": True}, None)
        self.assertEqual(c.phase, Q_WAIT)
        self.assertTrue(c._q_aimed_aligned,
                        "|dx|=65≤120 小幅转向成功必须记已正对")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0][1], 65.0 / 15.0, places=4)
        handled, nxt = self._q_wait_empty(c, ctx, t=10.05)
        self.assertTrue(handled)
        self.assertIsNone(nxt)
        self.assertEqual(c.phase, Q_APPROACH,
                         "已对准 + 高亮消退 + reacquire 用尽 → 必须直行逼近")
        self.assertTrue(c._q_fade_approach_active)
        self.assertIsNotNone(c._q_target, "直行逼近绝不丢目标")
        self.assertIn("已对准但高亮消退 → 直行逼近", "\n".join(ctx.logs))

    def test_fade_approach_handoff_on_second_step(self):
        """消退直行第 1 步；第 2 步出现 [F] 徽章立即移交 Loot 并清直行态。"""
        c, ctx = self._q_ctl()
        c._q_target = dict(self._Q_TARGET)
        c._q_aimed_aligned = True
        self._q_wait_empty(c, ctx, t=10.0)
        self.assertEqual(c.phase, Q_APPROACH)
        c._tick_q(ctx, 10.1, self._act, {"motion": True}, None)
        self.assertEqual(c.phase, Q_APPROACH)
        self.assertEqual(c._q_fade_approach_steps, 1)
        self.assertEqual(c._q_steps, 1)
        ctx._badge = {"found": True, "center": (960, 500)}
        grabs = ctx.grabs
        handled, nxt = c._tick_q(ctx, 10.2, self._act,
                                 {"motion": True}, None)
        self.assertTrue(handled)
        self.assertEqual(nxt, "Loot", "出现 [F] 徽章必须立即移交 Loot")
        self.assertEqual(c.phase, Q_LOOT)
        self.assertGreater(ctx.grabs, grabs, "第 2 步前必须先抓新帧再检徽章")
        self.assertFalse(c._q_fade_approach_active)
        self.assertFalse(c._q_aimed_aligned)

    def test_fade_approach_exhaust_three_steps_returns_q_sweep(self):
        """直行满 q_aligned_fade_max_steps=3 仍无徽章 → 有界退回 Q_SWEEP。"""
        c, ctx = self._q_ctl()
        c._q_target = dict(self._Q_TARGET)
        c._q_aimed_aligned = True
        self._q_wait_empty(c, ctx, t=10.0)
        for i, t in enumerate((10.1, 10.2, 10.3)):
            c._tick_q(ctx, t, self._act, {"motion": True}, None)
            self.assertEqual(c._q_fade_approach_steps, i + 1)
            self.assertEqual(c.phase, Q_APPROACH)
        c._tick_q(ctx, 10.4, self._act, {"motion": True}, None)
        self.assertEqual(c.phase, Q_SWEEP)
        self.assertIsNone(c._q_target)
        self.assertEqual(c._q_reacquire_used, 0)
        self.assertEqual(c._q_fade_approach_steps, 0)
        self.assertFalse(c._q_fade_approach_active)
        self.assertIn("直行 3 步仍无徽章 → 转 Q_SWEEP", "\n".join(ctx.logs))

    def test_large_offset_not_marked_aligned_and_fades_to_sweep(self):
        """大偏角 dx=+350px 未对准（即便此前残留 aligned）→ 清零且消退切 Q_SWEEP。"""
        c, ctx = self._q_ctl()
        c._q_target = dict(self._Q_TARGET)
        c._q_target["dx_px"] = 350
        c._q_aimed_aligned = True
        c.phase = Q_AIM
        c._tick_q(ctx, 10.0, self._act, {"motion": True}, None)
        self.assertFalse(c._q_aimed_aligned,
                         "|dx|=350>120 且未进 110 死区，不许记已正对")
        self._q_wait_empty(c, ctx, t=10.05)
        self.assertEqual(c.phase, Q_SWEEP)
        self.assertIsNone(c._q_target)
        self.assertNotIn("直行逼近", "\n".join(ctx.logs))

    def test_side_item_fade_never_approaches(self):
        """散落物（priority=1）即使已对准，消退也不得盲直行。"""
        c, ctx = self._q_ctl()
        c._q_target = {"name": "散落物", "kind": "item", "priority": 1,
                       "value": 8000, "center": (1000, 400), "dx_px": 20}
        c._q_aimed_aligned = True
        self._q_wait_empty(c, ctx, t=10.0)
        self.assertEqual(c.phase, Q_SWEEP)
        self.assertIsNone(c._q_target)
        self.assertFalse(c._q_fade_approach_active)
        self.assertNotIn("直行逼近", "\n".join(ctx.logs))

    def test_d006_off_fade_directly_sweeps(self):
        """q_aligned_approach_on_fade_enabled=False → 旧行为直接切 Q_SWEEP。"""
        c, ctx = self._q_ctl(q_aligned_approach_on_fade_enabled=False)
        c._q_target = dict(self._Q_TARGET)
        c._q_aimed_aligned = True
        self._q_wait_empty(c, ctx, t=10.0)
        self.assertEqual(c.phase, Q_SWEEP)
        self.assertIsNone(c._q_target)
        self.assertFalse(c._q_fade_approach_active)
        self.assertNotIn("直行逼近", "\n".join(ctx.logs))

    def test_new_target_resets_fade_runtime(self):
        """Q_WAIT 读到新目标 → 复位消退直行运行态并进 Q_AIM。"""
        c, ctx = self._q_ctl()
        c.q_reader.target = dict(self._Q_TARGET)
        c._q_fade_approach_active = True
        c._q_fade_approach_steps = 2
        c._q_last_scan = 0.0
        c._q_wait_need = 0.0
        c.phase = Q_WAIT
        c._tick_q(ctx, 10.0, self._act, {"motion": True, "q_scan": True}, None)
        self.assertEqual(c.phase, Q_AIM)
        self.assertFalse(c._q_fade_approach_active)
        self.assertEqual(c._q_fade_approach_steps, 0)

    # ---------------------------------------------------------------- P0-3
    def _make_synth_fog_chest(self):
        import cv2
        import numpy as np
        tpl = cv2.imread(os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "templates", "map_bigchest_pc.png"))
        x1, y1, x2, y2 = hud.MAP_PANEL
        rng = np.random.default_rng(8)
        yy, xx = np.mgrid[0:y2 - y1, 0:x2 - x1]
        tex = (45.0 + xx * 0.01 + yy * 0.02
               + rng.normal(0, 2.0, (y2 - y1, x2 - x1)))[..., None]
        tex = np.repeat(tex, 3, axis=2).clip(0, 255).astype(np.uint8)
        img = np.full((1080, 1920, 3), 45, np.uint8)
        img[y1:y2, x1:x2] = tex
        tw, th = tpl.shape[1], tpl.shape[0]
        cx, cy = 1171, 279
        x = cx - x1 - tw // 2
        y = cy - y1 - th // 2
        by, bx = np.mgrid[0:th, 0:tw]
        # 斜向暗光梯度（半迷雾实拍同形态）：普通 TM_CCOEFF 被压到 <0.56，
        # 7×7 高通残差把该低频梯度抵消后仍可匹配。
        patch = (tpl.astype(np.float32)
                 + (5.0 * bx + 8.0 * by)[..., None]).clip(0, 255)
        img[y1 + y:y1 + y + th, x1 + x:x1 + x + tw] = \
            patch.astype(np.uint8)
        return img

    def test_fog_hp_synthetic_half_fog_on_off_and_dark_fog(self):
        """合成半迷雾 [|O|]：开关 True 检出；False 回退漏检；纯暗雾 0 误报。"""
        import cv2
        import numpy as np
        mr = hud.MapReader()
        img = self._make_synth_fog_chest()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_bigchest_pc_fog_hp_enabled": True}):
            hits = mr.chests(img, view="fullview")
        centers = [tuple(int(v) for v in c["center"]) for c in hits]
        self.assertIn((1171, 279), centers,
                      "合成半迷雾紫箱必须被高通去雾边检测检出")
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_bigchest_pc_fog_hp_enabled": False}):
            hits_off = mr.chests(img, view="fullview")
        centers_off = [tuple(int(v) for v in c["center"]) for c in hits_off]
        self.assertNotIn((1171, 279), centers_off,
                         "D006 关闭必须回退漏检（旧双模板行为）")
        # 纯暗雾底噪（只加轻微噪声）必须 0 误报。
        x1, y1, x2, y2 = hud.MAP_PANEL
        rng = np.random.default_rng(9)
        dark = np.full((1080, 1920, 3), 18, np.uint8)
        dark[y1:y2, x1:x2] = np.repeat(
            (18.0 + rng.normal(0, 1.5, (y2 - y1, x2 - x1)))[..., None],
            3, axis=2).clip(0, 255).astype(np.uint8)
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_bigchest_pc_fog_hp_enabled": True}):
            self.assertEqual(mr.chests(dark, view="fullview"), [],
                             "纯暗雾不得凭空检出宝箱")
        # 非 fullview 视图必须自动禁用本路检测。
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_bigchest_pc_fog_hp_enabled": True}):
            self.assertEqual(mr.chests(img, view=None), [],
                             "view=None 必须沿用旧单尺度行为、不跑雾边高通")

    def test_fog_hp_real_frames_202014_202029_and_rollback(self):
        """实拍 202014/202029 (1171,279) 半迷雾紫箱：True 检出 / False 漏检。"""
        import cv2
        base = os.path.join(
            os.path.expanduser("~"), "AppData", "Local",
            "IdentityV-Assistant", "journal", "live_snaps")
        for name in ("202014_045_tick_NAV_WALK.jpg",
                     "202029_048_tick_NAV_WALK.jpg"):
            path = os.path.join(base, name)
            if not os.path.exists(path):
                self.skipTest("实拍帧缺失：%s" % path)
            img = cv2.imread(path)
            self.assertIsNotNone(img)
            mr = hud.MapReader()
            with mock.patch.dict(config.GLOBAL_ROUTE,
                                 {"map_bigchest_pc_fog_hp_enabled": True}):
                hits = mr.chests(img, view="fullview")
            centers = [tuple(int(v) for v in c["center"]) for c in hits]
            self.assertIn((1171, 279), centers,
                          "%s 必须检出半迷雾紫箱 (1171,279)" % name)
            with mock.patch.dict(config.GLOBAL_ROUTE,
                                 {"map_bigchest_pc_fog_hp_enabled": False}):
                hits_off = mr.chests(img, view="fullview")
            centers_off = [tuple(int(v) for v in c["center"])
                           for c in hits_off]
            self.assertNotIn((1171, 279), centers_off,
                             "%s D006 关闭必须回退漏检" % name)

    def test_fog_hp_real_frame_190535_high_score(self):
        """190535 (1272,354) 实拍半迷雾紫箱必须被高通路径检出。"""
        import cv2
        path = os.path.join(
            os.path.expanduser("~"), "AppData", "Local",
            "IdentityV-Assistant", "journal", "live_snaps",
            "190535_027_tick_NAV_WALK.jpg")
        if not os.path.exists(path):
            self.skipTest("实拍帧缺失：%s" % path)
        img = cv2.imread(path)
        mr = hud.MapReader()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_bigchest_pc_fog_hp_enabled": True}):
            hits = mr.chests(img, view="fullview")
        hit = next((c for c in hits
                    if tuple(int(v) for v in c["center"]) == (1272, 354)),
                   None)
        self.assertIsNotNone(hit, "190535 (1272,354) 必须检出")
        self.assertGreaterEqual(hit["score"], 0.56)


class FixB29CombatLockTurnSpeedTests(unittest.TestCase):
    """★ 2026-12-06 b29（D006 可回退）：战斗锁定提速与精准转向三修。

    P0-1 小雷达 PC 降亮补检（hud）/ P0-2 角扇区兜底 + 90° PC 单步 +
    map_red 带方位角出刀前转向 / P0-3 战斗期跳冗余 OCR + p4_cooldown_sec=1.0。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    LIVE = os.path.join(os.path.expanduser("~"), "AppData", "Local",
                        "IdentityV-Assistant", "journal", "live_snaps")

    @staticmethod
    def _act(records, ok=True):
        def _call(ctx_, what, ready_, fn=None, *a, **kw):
            records.append((what, a))
            if fn is not None:
                fn(*a, **kw)
            return ok
        return _call

    # ---------------------------------------------------------------- P0-1
    @staticmethod
    def _radar_frame(*, disc=True, blob=True, blob_center=(147, 189),
                     blob_v=150, blob_h=4, blob_size=14):
        """合成小雷达帧：金黄盘 + 低亮红块（主判据 V≥200 打不到、降亮段能打到）。"""
        import cv2
        import numpy as np
        img = np.zeros((1080, 1920, 3), np.uint8)
        hsv = np.zeros((1080, 1920, 3), np.uint8)
        hsv[..., 0] = 100
        hsv[..., 1] = 30
        hsv[..., 2] = 80
        dc = (129, 171)
        if disc:
            cv2.circle(hsv, dc, 9, (24, 200, 210), -1)
        if blob:
            x = int(blob_center[0]) - blob_size // 2
            y = int(blob_center[1]) - blob_size // 2
            hsv[y:y + blob_size, x:x + blob_size] = (blob_h, 200, blob_v)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_pc_fallback_detects_dark_red_blob_full_schema(self):
        img = self._radar_frame()
        r = hud.RadarReader()
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": True}):
            th = r.detect_threat(img)
        self.assertIsNotNone(th, "降亮补检必须检出 V=150 的红标（主判据 V≥200 打不到）")
        for k in ("found", "area", "box", "center", "n", "disc_center",
                  "dx", "dy", "bearing_deg", "radius"):
            self.assertIn(k, th, "兜底返回必须与主判据同构：缺 %s" % k)
        self.assertGreaterEqual(th["area"], 150)
        self.assertLessEqual(th["area"], 2000)
        self.assertGreaterEqual(th["radius"], 10.0)

    def test_d006_off_dark_red_blob_returns_none(self):
        img = self._radar_frame()
        r = hud.RadarReader()
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": False}):
            self.assertIsNone(r.detect_threat(img),
                              "D006 关 ⇒ 主判据空直接 None（逐字节旧行为）")

    def test_no_disc_rejected_and_stale_cache_restored(self):
        r = hud.RadarReader()
        r._last_disc = (999.0, 999.0)
        img = self._radar_frame(disc=False)
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": True}):
            self.assertIsNone(r.detect_threat(img),
                              "本帧无新鲜金盘 ⇒ 必须拒绝（绝不拿陈旧盘心放行）")
        self.assertEqual(r._last_disc, (999.0, 999.0),
                         "读不到新盘必须还原旧缓存，不改写调用方状态")

    def test_near_disc_blob_rejected_by_distance_guard(self):
        # 红块紧贴金盘（形心距 <10px）→ 多是盘边/UI 光晕，必须拒绝。
        img = self._radar_frame(blob_center=(134, 176), blob_size=14)
        r = hud.RadarReader()
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": True}):
            self.assertIsNone(r.detect_threat(img),
                              "距金盘 <10px 的连通域不得当威胁")

    def test_outside_radar_circle_blob_rejected_by_radius_guard(self):
        # 红块落在圆形小雷达外框之外（形心距 >115px，如 run4#156 y=296 dist=125.9px 的矩形 ROI 角落 3D 暖棕场景）→ 必须拒绝。
        img = self._radar_frame(blob_center=(130, 293), blob_size=14)
        r = hud.RadarReader()
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": True}):
            self.assertIsNone(r.detect_threat(img),
                              "距金盘 >115px（圆盘雷达外框外）的连通域不得当威胁")

    def test_real_223318_detected_and_223351_rejected(self):
        import cv2
        p1 = os.path.join(self.LIVE, "223318_015_tick_NAV_OPEN.jpg")
        p2 = os.path.join(self.LIVE, "223351_019_tick_NAV_OPEN.jpg")
        if not (os.path.exists(p1) and os.path.exists(p2)):
            self.skipTest("实拍帧缺失：%s / %s" % (p1, p2))
        img1, img2 = cv2.imread(p1), cv2.imread(p2)
        self.assertIsNotNone(img1)
        self.assertIsNotNone(img2)
        with mock.patch.dict(config.FIGHT,
                             {"radar_threat_pc_fallback_enabled": True}):
            th1 = hud.RadarReader().detect_threat(img1)
            th2 = hud.RadarReader().detect_threat(img2)
        self.assertIsNotNone(th1, "223318 实拍暗红标必须被降亮补检检出")
        self.assertAlmostEqual(th1["radius"], 18.4, delta=3.0)
        self.assertIsNone(th2, "223351 实拍无红块 ⇒ 必须 0 误报")

    # ---------------------------------------------------------------- P0-2
    @staticmethod
    def _sector_frame(bearing_deg, *, disc=True, patch=True):
        import cv2
        import numpy as np
        img = np.zeros((1080, 1920, 3), np.uint8)
        hsv = np.zeros((1080, 1920, 3), np.uint8)
        hsv[..., 0] = 100
        hsv[..., 1] = 20
        hsv[..., 2] = 70
        dc = (129, 171)
        if disc:
            cv2.circle(hsv, dc, 9, (24, 200, 210), -1)
        if patch:
            for rr in range(14, 36):
                for dd in np.arange(bearing_deg - 30.0, bearing_deg + 30.0, 1.0):
                    x = int(round(dc[0] + rr * np.cos(np.radians(dd))))
                    y = int(round(dc[1] + rr * np.sin(np.radians(dd))))
                    if 0 <= x < 1920 and 0 <= y < 1080:
                        hsv[y, x] = (60, 40, 235)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_cone_sector_synthetic_headings(self):
        from core import fight as _fight
        for expected in (0.0, 90.0, -135.0):
            with self.subTest(expected=expected):
                got = _fight._cone_angle_sector(
                    self._sector_frame(expected), hud.RadarReader())
                self.assertIsNotNone(got, "亮扇区必须给出兜底朝向")
                ang, conf = got
                self.assertEqual(conf, 0.75, "兜底置信度固定 0.75（过 AIM_MIN_R）")
                diff = abs((ang - expected + 180.0) % 360.0 - 180.0)
                self.assertLessEqual(diff, 32.0,
                                     "扇区中心应落在 ±half_width 内（got %.0f）" % ang)

    def test_cone_sector_rejects_no_disc_and_uniform(self):
        from core import fight as _fight
        self.assertIsNone(_fight._cone_angle_sector(
            self._sector_frame(90.0, disc=False), hud.RadarReader()),
            "无金盘必须 None")
        self.assertIsNone(_fight._cone_angle_sector(
            self._sector_frame(90.0, patch=False), hud.RadarReader()),
            "全暗无亮区 (min_dv) 必须 None")

    def test_cone_sector_real_frames(self):
        import cv2
        from core import fight as _fight
        names = ("223329_016_map_threat_close.jpg",
                 "223351_019_tick_NAV_OPEN.jpg")
        for name in names:
            p = os.path.join(self.LIVE, name)
            if not os.path.exists(p):
                self.skipTest("实拍帧缺失：%s" % p)
            got = _fight._cone_angle_sector(cv2.imread(p), hud.RadarReader())
            self.assertIsNotNone(got, "%s 必须给出角扇区兜底朝向" % name)
            self.assertEqual(got[1], 0.75)

    class _RadarStub:
        def __init__(self, bearing):
            self._last_disc = None
            self._bearing = bearing

        def detect_threat(self, _img):
            return {"found": True, "radius": 30.0,
                    "bearing_deg": self._bearing}

    def _aim(self, *, bearing=90.0, cone=None, sector=None, cfg=None):
        from core import fight as _fight
        ctx = FakeCtx()
        patches = [mock.patch("core.fight._radar",
                              return_value=self._RadarStub(bearing)),
                   mock.patch("core.fight.cone_angle", return_value=cone)]
        if sector is not None:
            patches.append(mock.patch("core.fight._cone_angle_sector",
                                      return_value=sector))
        if cfg:
            patches.append(mock.patch.dict(config.FIGHT, cfg))
        for p in reversed(patches):
            p.start()
        try:
            status, last = _fight._aim_at_threat(ctx, object(), log=ctx.log)
        finally:
            for p in patches:
                p.stop()
        return status, last, ctx

    def test_aim_at_threat_sector_fallback_on(self):
        status, last, ctx = self._aim(bearing=90.0, cone=None, sector=(90.0, 0.75),
                                      cfg={"fight_cone_sector_fallback_enabled": True})
        self.assertEqual(status, "aligned", "兜底锥 0.75 必须过 AIM_MIN_R 并直接对准")
        self.assertIn("主视场锥不可信 → 角扇区兜底朝向 +90°", "\n".join(ctx.logs))
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"], [],
                         "已对准不得再转")

    def test_d006_off_sector_fallback_returns_lost(self):
        status, last, ctx = self._aim(bearing=90.0, cone=None, sector=(90.0, 0.75),
                                      cfg={"fight_cone_sector_fallback_enabled": False})
        self.assertEqual(status, "lost", "D006 关 ⇒ 旧行为：读不到锥直接 lost")
        self.assertNotIn("角扇区兜底朝向", "\n".join(ctx.logs))

    def test_aim_at_threat_pc_step_clamped_to_90(self):
        status, _last, ctx = self._aim(
            bearing=170.0, cone=(0.0, 0.9), sector=None,
            cfg={"pc_aim_max_step_deg": 90.0, "aim_max_steps": 1})
        self.assertEqual(status, "timeout")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0][1], 90.0,
                               msg="170° 差必须一步 90°（旧 45° 会被 4 段耗尽）")

    @staticmethod
    def _map_red_frame(center):
        import cv2
        import numpy as np
        img = np.zeros((1080, 1920, 3), np.uint8)
        hsv = np.zeros((1080, 1920, 3), np.uint8)
        hsv[..., 0] = 100
        hsv[..., 1] = 30
        hsv[..., 2] = 40
        cx, cy = int(center[0]), int(center[1])
        hsv[cy - 7:cy + 7, cx - 7:cx + 7] = (0, 220, 180)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def _map_threat_ctl(self):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(map_threat_require_map_open=False,
                     map_threat_require_player=True,
                     map_threat_dist_px=95.0,
                     map_threat_min_dist_px=4.0,
                     map_threat_false_cd_sec=0.0),
            graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(center=(1000.0, 500.0), player_on=True),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def test_detect_map_threat_carries_bearing_deg(self):
        c, ctx = self._map_threat_ctl()
        th = c._detect_map_threat(ctx, frame=self._map_red_frame((1050, 500)),
                                  now=10.0)
        self.assertIsNotNone(th)
        self.assertAlmostEqual(th["bearing_deg"], 0.0, delta=1.0,
                               msg="正右方红标 bearing 必须是 0°")
        th2 = c._detect_map_threat(ctx, frame=self._map_red_frame((1000, 450)),
                                   now=10.0)
        self.assertIsNotNone(th2)
        self.assertAlmostEqual(th2["bearing_deg"], -90.0, delta=1.0,
                               msg="正上方红标 bearing 必须是 -90°（图像坐标）")

    def _fight_call(self, threats, cfg=None):
        from core import fight as _fight
        ctx = FakeCtx()
        ctx._fight_weapon_armed = True       # 跳过切武器（不测本项）
        acts = []
        act = self._act(acts)
        with mock.patch("core.fight.time.sleep", lambda *_a: None), \
                mock.patch("core.fight.cone_angle", return_value=(0.0, 0.9)), \
                mock.patch("core.fight._radar", return_value=object()):
            if cfg:
                with mock.patch.dict(config.FIGHT, cfg):
                    res = _fight.fight_threat(ctx, act, threats, log=ctx.log)
            else:
                res = _fight.fight_threat(ctx, act, threats, log=ctx.log)
        return res, ctx, acts

    def test_map_red_bearing_turns_before_attack(self):
        res, ctx, _acts = self._fight_call(
            {"source": "map_red", "radius": 20.0, "bearing_deg": 80.0,
             "blind_hit_idx": 0})
        self.assertEqual(res[0], "hit")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1, "定向 map_red 出刀前必须转 1 步")
        self.assertAlmostEqual(turns[0][1], 80.0, places=3)
        self.assertIn("[打怪] map_red 按大地图方位 +80° 转向 +80°",
                      "\n".join(ctx.logs))

    def test_d006_off_map_red_keeps_old_blind_swing(self):
        res, ctx, _acts = self._fight_call(
            {"source": "map_red", "radius": 20.0, "bearing_deg": 80.0,
             "blind_hit_idx": 0},
            cfg={"map_red_turn_before_attack_enabled": False})
        self.assertEqual(res[0], "hit")
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"], [],
                         "D006 关 ⇒ 旧行为：绝不转向，直接盲挥")

    def test_map_red_blind_hit_idx_zero_vs_one(self):
        base = {"source": "map_red", "radius": 20.0, "bearing_deg": None}
        res0, ctx0, _a0 = self._fight_call(dict(base, blind_hit_idx=0))
        self.assertEqual(res0[0], "hit")
        self.assertEqual([e for e in ctx0.motion.events if e[0] == "turn_deg"], [],
                         "首刀（blind_hit_idx=0）必须 0 转向（兼容旧 selftest）")
        res1, ctx1, _a1 = self._fight_call(dict(base, blind_hit_idx=1))
        self.assertEqual(res1[0], "hit")
        turns = [e for e in ctx1.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0][1], 90.0,
                               msg="连刀盲挥必须每刀 +90° 扫射")

    def test_map_red_bearing_without_cone_blind_sweeps(self):
        """有方位角但锥完全读不到 + 非首刀 ⇒ Case B：仍须 +90° 扫射。"""
        from core import fight as _fight
        ctx = FakeCtx()
        ctx._fight_weapon_armed = True
        acts = []
        act = self._act(acts)
        with mock.patch("core.fight.time.sleep", lambda *_a: None), \
                mock.patch("core.fight.cone_angle", return_value=None), \
                mock.patch("core.fight._cone_angle_sector", return_value=None), \
                mock.patch("core.fight._radar", return_value=object()):
            res = _fight.fight_threat(
                ctx, act, {"source": "map_red", "radius": 20.0,
                           "bearing_deg": 80.0, "blind_hit_idx": 1},
                log=ctx.log)
        self.assertEqual(res[0], "hit")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0][1], 90.0)

    def test_map_red_unreliable_cone_falls_through_to_blind_sweep(self):
        """主锥不可信（R<AIM_MIN_R）且角扇区也失败 ⇒ 不得按假朝向转，非首刀改 +90° 扫射。"""
        from core import fight as _fight
        ctx = FakeCtx()
        ctx._fight_weapon_armed = True
        acts = []
        act = self._act(acts)
        with mock.patch("core.fight.time.sleep", lambda *_a: None), \
                mock.patch("core.fight.cone_angle", return_value=(10.0, 0.20)), \
                mock.patch("core.fight._cone_angle_sector", return_value=None), \
                mock.patch("core.fight._radar", return_value=object()):
            res = _fight.fight_threat(
                ctx, act, {"source": "map_red", "radius": 20.0,
                           "bearing_deg": 80.0, "blind_hit_idx": 1},
                log=ctx.log)
        self.assertEqual(res[0], "hit")
        turns = [e for e in ctx.motion.events if e[0] == "turn_deg"]
        self.assertEqual(len(turns), 1)
        self.assertAlmostEqual(turns[0][1], 90.0,
                               msg="不可信锥(R=0.20)绝不能按 80-10=+70° 假朝向转，应走 +90° 扫射")

    def _fight_now_ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(fight_clear_confirm_ticks=2, inventory_enabled=False, **cfg),
            graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        c._read_inventory = lambda *a, **k: None
        return c, ctx

    def test_fight_now_excludes_unreliable_from_radar_hits(self):
        c, ctx = self._fight_now_ctl()
        acts = []
        act = self._act(acts)
        th = {"radius": 30.0, "source": "radar", "bearing_deg": 0.0}
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "瞄准失败但怪贴近 → 强制出刀保命"
                                            "（aim=unreliable）")):
            c._fight_now(ctx, 10.0, act, th)
        self.assertEqual(c._fight_radar_hits, 0,
                         "aim=unreliable 的保命刀不得计入有效命中")
        with mock.patch("core.fight.fight_threat",
                        return_value=("hit", "出刀完成")):
            c._fight_now(ctx, 11.0, act, th)
        self.assertEqual(c._fight_radar_hits, 1, "正常出刀必须计入")

    # ---------------------------------------------------------------- P0-3
    def test_p4_cooldown_sec_default_is_one_second(self):
        self.assertEqual(config.FIGHT["p4_cooldown_sec"], 1.0)
        c, _ctx = self._fight_now_ctl()
        self.assertAlmostEqual(c.fight_cooldown_sec, 1.0,
                               msg="控制器配置读值必须是 1.0")
        with mock.patch.dict(config.FIGHT, {}, clear=True):
            c_fb, _ctx2 = self._fight_now_ctl()
        self.assertAlmostEqual(c_fb.fight_cooldown_sec, 1.0,
                               msg="FIGHT 缺省兜底值也必须同步 1.0")

    class _FakeGR:
        def __init__(self, map_open=False, fight_pending=False):
            self.map_open = bool(map_open)
            self._fight_pending = bool(fight_pending)
            self.ticks = []

        def should_exempt_stall(self):
            return False

        def tick(self, ctx, now, act, percept=None, ready=None):
            self.ticks.append((float(now), percept))
            return True, None

    class _Pol:
        def __init__(self):
            self.polls = 0

        def poll_pickup(self, *_a, **_k):
            self.polls += 1
            return None

    class _TrapPercept:
        def __init__(self):
            self.hud_alive = True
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

        @property
        def prep(self):
            self.prep_reads += 1
            return {"prep": False, "cur": 0, "tot": 15000}

        @property
        def backpack_value(self):
            self.backpack_reads += 1
            return 5000

        @property
        def settings_page(self):
            self.settings_reads += 1
            return {"found": False}

    def _explore(self):
        from tasks import states as _states
        exp = _states.Explore()
        exp._prep_hold = False
        exp._last_prep = 0.0
        exp._last_check = 0.0
        exp._last_settings = None
        exp._last_hp = None
        exp._peak = None
        exp._evac_step = lambda ctx, p: None
        return exp

    def _run_explore(self, *, enabled, fight_pending, map_open=False):
        gr = self._FakeGR(map_open=map_open, fight_pending=fight_pending)
        pol, trap = self._Pol(), self._TrapPercept()
        ctx = FakeCtx()
        ctx.perceive = lambda: trap
        exp = self._explore()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"enabled": True,
                              "explore_skip_map_ocr_enabled": True,
                              "explore_skip_fight_ocr_enabled": enabled}), \
                mock.patch("core.global_route.controller", return_value=gr), \
                mock.patch("tasks.states._policy", return_value=pol), \
                mock.patch("tasks.states._sniff_tick", return_value=False):
            self.assertIsNone(exp.update(ctx))
        return gr, pol, trap

    def test_explore_fight_pending_skips_ocr(self):
        gr, pol, trap = self._run_explore(enabled=True, fight_pending=True)
        self.assertEqual(trap.prep_reads, 0, "迎战锁期间不得读被遮挡的 p.prep")
        self.assertEqual(trap.backpack_reads, 0,
                         "迎战锁期间不得跑必返 None 的 p.backpack_value")
        self.assertEqual(pol.polls, 1, "拾取面板 poll_pickup 100% 不跳过")
        self.assertEqual(trap.settings_reads, 1, "设置页 ESC 保护不跳过")
        self.assertEqual(len(gr.ticks), 1, "GlobalRoute 照旧接管本拍")

    def test_d006_off_explore_reads_ocr_during_fight(self):
        _gr, pol, trap = self._run_explore(enabled=False, fight_pending=True)
        self.assertEqual(trap.prep_reads, 1, "D006 关 ⇒ 旧行为：读 p.prep")
        self.assertEqual(trap.backpack_reads, 1,
                         "D006 关 ⇒ 旧行为：读 p.backpack_value")
        self.assertEqual(pol.polls, 1)

    def test_global_route_fight_pending_guard_conditions(self):
        from tasks import states as _states
        ctx = FakeCtx()
        gr = self._FakeGR(map_open=False, fight_pending=True)
        with mock.patch.dict(config.GLOBAL_ROUTE, {"enabled": True}), \
                mock.patch("core.global_route.controller", return_value=gr):
            self.assertTrue(_states.Explore._global_route_fight_pending(ctx))
            ctx.entry_node_done = False
            self.assertFalse(_states.Explore._global_route_fight_pending(ctx))
            ctx.entry_node_done = True
            gr._fight_pending = False
            self.assertFalse(_states.Explore._global_route_fight_pending(ctx))
        with mock.patch.dict(config.GLOBAL_ROUTE, {"enabled": False}):
            self.assertFalse(_states.Explore._global_route_fight_pending(ctx))


class FixB30PrepRoomFastOcrTests(unittest.TestCase):
    """★ 2026-12-07 b30 P0-2（D006 可回退）：单帧共享全屏 OCR + 准备房跳过冗余 OCR。

    现场（`journal_20261207_001354.log` L1344-1365，IVA CPU-ORT）：`EXIT_SUBMIT_WAIT`
    每拍 4~5 次全屏 OCR 串行 7~9s —— `poll_settle()`、`Explore` 的 `backpack_value`/`prep`、
    `_exit_prompts()`（p.submit + p.settle）、`_step_prep_safebox()`（`_read_safebox_prompt`）
    各跑各的，同一帧重复烧 CPU。

    修法（D006 全可回退）：
      ① `OCR_SHARE_FULLSCREEN_PER_FRAME=True`：`Percept` 每帧只跑一次全屏 OCR，
         `settle / submit / ui_mode / fullscreen_ocr_items` 共享（`False` = 各跑各的）；
      ② `GLOBAL_ROUTE["safebox_share_fullscreen_ocr_enabled"]`：准备房封缄柜复用
         `Percept.fullscreen_ocr_items()`，零抓帧、零第二次 OCR；
      ③ `GLOBAL_ROUTE["explore_skip_exit_submit_ocr_enabled"]`：`Explore.update()` 在
         `EXIT_SUBMIT_WAIT` 跳过 `backpack_value` / `prep`（`settings_page`/`poll_pickup` 不跳）。
    """

    _BOX = [[10.0, 10.0], [300.0, 10.0], [300.0, 60.0], [10.0, 60.0]]

    class _CountingOcr:
        """()`：记账 OCR（返回固定 raw）+ 统计调用次数。"""

        def __init__(self, raw=None):
            self.raw = raw if raw is not None else []
            self.calls = 0

        def __call__(self, _img):
            self.calls += 1
            return list(self.raw), 0.01

    class _TrapPercept:
        """`prep` / `backpack_value` / `settings_page` 都是**会记账的属性**。"""

        def __init__(self, backpack=5000):
            self.hud_alive = True
            self.prep_reads = 0
            self.backpack_reads = 0
            self.settings_reads = 0
            self._backpack = backpack
            self.threats = None
            self.door = {}
            self.nav_button = {"found": False}
            self.submit = {"found": False}
            self.settle = {"found": False}
            self.radar_present = False
            self.guides = ()
            self.eye = {"found": False}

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
        """零设备桩：`phase` / `map_open` 由用例控制，`tick` 只记账并占用本拍。"""

        def __init__(self, phase=EXIT_SUBMIT_WAIT, map_open=False):
            self.phase = phase
            self.map_open = bool(map_open)
            self._fight_pending = False
            self.ticks = []

        def should_exempt_stall(self):
            return False

        def tick(self, ctx, now, act, percept=None, ready=None):
            self.ticks.append((float(now), percept))
            return True, None

    class _Pol:
        def __init__(self):
            self.polls = 0

        def poll_pickup(self, *_a, **_k):
            self.polls += 1
            return None

    @staticmethod
    def _act(records):

        def _call(ctx_, what, ready_, fn=None, *a, **kw):
            records.append(what)
            if fn is not None:
                fn(*a, **kw)
            return True
        return _call

    def _explore(self):
        from tasks import states as _states
        exp = _states.Explore()
        exp._prep_hold = False
        exp._last_prep = 0.0
        exp._last_check = 0.0
        exp._last_settings = None
        exp._last_hp = None
        exp._peak = None
        exp._evac_step = lambda ctx, p: None
        return exp

    def _run_explore(self, *, enabled, phase=EXIT_SUBMIT_WAIT, map_open=False):
        gr, pol, trap = self._FakeGR(phase, map_open), self._Pol(), self._TrapPercept()
        ctx = FakeCtx()
        ctx.perceive = lambda: trap
        exp = self._explore()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"enabled": True,
                              "explore_skip_exit_submit_ocr_enabled": enabled,
                              "explore_skip_map_ocr_enabled": True,
                              "explore_skip_fight_ocr_enabled": True}), \
                mock.patch("core.global_route.controller", return_value=gr), \
                mock.patch("tasks.states._policy", return_value=pol), \
                mock.patch("tasks.states._sniff_tick", return_value=False):
            self.assertIsNone(exp.update(ctx))
        return gr, pol, trap

    # ------------------------------------------ ① Percept 单帧共享全屏 OCR（1 次）
    def test_percept_shares_one_fullscreen_ocr_across_four_readers(self):
        """settle + submit + ui_mode + fullscreen_ocr_items 同帧合计只跑 1 次 OCR。"""
        import numpy as np
        from core import percept as _pe

        ocr = self._CountingOcr([
            (self._BOX, "真相揭示", 0.9),
            (self._BOX, "一键提交", 0.9),
            (self._BOX, "准备倒计时", 0.9),
            (self._BOX, "封缄柜", 0.9),
        ])
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with mock.patch.object(hud, "get_ocr", lambda *a, **k: ocr):
            p = _pe.Perception(frame)
            settle = p.settle
            submit = p.submit
            mode = p.ui_mode
            items = p.fullscreen_ocr_items()
            items2 = p.fullscreen_ocr_items()
        self.assertEqual(ocr.calls, 1,
                         "同一帧 settle/submit/ui_mode/items 必须共享 1 次全屏 OCR")
        self.assertTrue(settle["found"], "「真相揭示」必须判结算")
        self.assertTrue(submit["found"], "「一键提交」必须判提交清单")
        self.assertEqual(mode["mode"], "prepare")
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]["text"], "真相揭示")
        self.assertAlmostEqual(items[0]["cx"], 155.0)
        self.assertAlmostEqual(items[0]["cy"], 35.0)
        self.assertEqual(items2, items, "重复取 items 不得再跑 OCR")

    def test_d006_off_each_reader_runs_its_own_ocr(self):
        """`OCR_SHARE_FULLSCREEN_PER_FRAME=False` → 三个 reader 各跑 1 次（共 3 次）。"""
        import numpy as np
        from core import percept as _pe

        ocr = self._CountingOcr([(self._BOX, "真相揭示", 0.9)])
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with mock.patch.object(config, "OCR_SHARE_FULLSCREEN_PER_FRAME", False), \
                mock.patch.object(hud, "get_ocr", lambda *a, **k: ocr):
            p = _pe.Perception(frame)
            p.settle
            p.submit
            p.ui_mode
            self.assertIsNone(p.fullscreen_ocr_items(),
                              "关闭共享时不得返回可复用 items（调用方走旧路径）")
        self.assertEqual(ocr.calls, 3, "D006 关 ⇒ 逐字节旧行为：每个 reader 各跑各的")

    def test_percept_mock_frame_never_runs_shared_ocr(self):
        """非真实帧（object() 桩）→ 不跑共享 OCR，reader 自行回退（100% 兼容旧测试）。"""
        from core import percept as _pe
        ocr = self._CountingOcr([(self._BOX, "真相揭示", 0.9)])
        with mock.patch.object(hud, "get_ocr", lambda *a, **k: ocr):
            p = _pe.Perception(object())
            self.assertIsNone(p.fullscreen_ocr_items(),
                              "桩帧不得产出可复用 items（_fs_ocr_done 不得被置位）")
            self.assertTrue(p.settle["found"], "reader 自己跑 OCR 仍拿到结果（旧行为）")
        self.assertEqual(ocr.calls, 1, "桩帧：共享层不跑，SettleReader 自己跑 1 次")
        self.assertFalse(p._fs_ocr_done, "非真实帧绝不标记共享缓存已用")

    # ------------------------- ② _tick_exit_submit_wait 共享 items 给封缄柜（零抓帧）
    def _ctl(self, **cfg):
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(), map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(), open_map_fn=lambda *_a: True,
            close_map_fn=lambda *_a: True, clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _prep_ready(self, c, ctx, now=100.0):
        c._map_open = False
        c._prep_room_confirmed = True
        c._prep_safebox_done = False
        c._exit_submit_t0 = float(now)
        c._safebox_t0 = 0.0
        c.phase = EXIT_SUBMIT_WAIT

    def test_tick_exit_submit_wait_shares_items_without_grab_or_second_ocr(self):
        """共享路径：`fullscreen_ocr_items()` 一次 → 封缄柜直接吃，零 `grab`、零第二次 OCR。"""
        import numpy as np
        c, ctx = self._ctl(exit_prep_safebox_enabled=True, exit_submit_wait_sec=12.0)
        self._prep_ready(c, ctx, 100.0)
        safebox_ocr = self._CountingOcr([])
        c._safebox_ocr = safebox_ocr          # 若共享路径跑偏 → 这里会被记账
        items = [{"text": "封缄柜", "cx": 200.0, "cy": 500.0}]
        p = types.SimpleNamespace(
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
            submit={"found": False}, settle={"found": False},
            fullscreen_ocr_items=lambda: list(items))
        acts = []
        handled, nxt = c._tick_exit_submit_wait(
            ctx, 101.0, self._act(acts), {"motion": True}, p)
        self.assertTrue(handled)
        self.assertEqual(ctx.grabs, 0, "共享路径绝不许额外 _grab_frame")
        self.assertEqual(safebox_ocr.calls, 0, "共享路径绝不许第二次全屏 OCR")
        self.assertTrue(any("对准封缄柜" in x for x in acts),
                        "封缄柜在画面左侧 → 必须转向对准（acts=%r）" % (acts,))

    def test_safebox_clipped_single_char_left_edge_is_pressable(self):
        """2026-12-08 b38：浮标贴左缘裁字只剩「箱」时也必须识别并可按 F。

        实拍 `204609_068_tick_EXIT_SUBMIT_WAIT.jpg`：OCR 只有 `箱`（cx=18 cy=530），
        原 `SAFEBOX_OCR_KEYS` 全不命中，导致扫两轮后停手、倒计时耗尽「迷失」。
        """
        import numpy as np
        from core import hud as _hud

        class _Badge:
            def read(self, _frame):
                return {"found": True, "score": 0.8562,
                        "center": (114.0, 529.0), "scale": 0.85}

        c, _ctx = self._ctl(exit_prep_safebox_enabled=True,
                            exit_safebox_partial_label_cx_px=80.0)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        def _ocr(text, box):
            return lambda _img: ([[box, text, 0.9]], 0.01)

        left_box = [[0.0, 500.0], [36.0, 500.0], [36.0, 560.0], [0.0, 560.0]]
        c._safebox_ocr = _ocr("箱", left_box)
        with mock.patch.object(_hud, "InteractBadgeReader", return_value=_Badge()):
            sb = c._read_safebox_prompt(frame)
        self.assertTrue(sb["found"], "贴左缘单字「箱」必须算封缄柜候选")
        self.assertTrue(sb["pressable"], "右侧 F 徽章命中时才能按 F")
        self.assertEqual(sb["text"], "箱")

        # 完整「修缮箱」绝不误认（哪怕 F 徽章存在）。
        repair_box = [[900.0, 500.0], [1020.0, 500.0], [1020.0, 560.0], [900.0, 560.0]]
        c._safebox_ocr = _ocr("修缮箱", repair_box)
        self.assertFalse(c._read_safebox_prompt(frame)["found"])

        # 同样的单字在画面中间不能被当封缄柜（防扫到普通箱子）。
        mid_box = [[480.0, 500.0], [520.0, 500.0], [520.0, 560.0], [480.0, 560.0]]
        c._safebox_ocr = _ocr("箱", mid_box)
        self.assertFalse(c._read_safebox_prompt(frame)["found"])

        # D006：阈值 0.0 → 逐字节旧行为，单字也不认。
        c_off, _ctx2 = self._ctl(exit_prep_safebox_enabled=True,
                                 exit_safebox_partial_label_cx_px=0.0)
        c_off._safebox_ocr = _ocr("箱", left_box)
        self.assertFalse(c_off._read_safebox_prompt(frame)["found"])

    def test_d006_off_prep_safebox_regrabs_and_runs_own_ocr(self):
        """`safebox_share_fullscreen_ocr_enabled=False` → 照旧 `_grab_frame` + 自己跑 OCR。"""
        import numpy as np
        c, ctx = self._ctl(exit_prep_safebox_enabled=True, exit_submit_wait_sec=12.0,
                           safebox_share_fullscreen_ocr_enabled=False)
        self._prep_ready(c, ctx, 100.0)
        ctx.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)   # FakeCtx.grab 不换帧
        safebox_ocr = self._CountingOcr([])
        c._safebox_ocr = safebox_ocr
        p = types.SimpleNamespace(
            frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
            submit={"found": False}, settle={"found": False},
            fullscreen_ocr_items=lambda: [{"text": "封缄柜", "cx": 200.0, "cy": 500.0}])
        acts = []
        c._tick_exit_submit_wait(ctx, 101.0, self._act(acts), {"motion": True}, p)
        self.assertEqual(ctx.grabs, 1, "D006 关 ⇒ 逐字节旧行为：抓一帧")
        self.assertEqual(safebox_ocr.calls, 1, "D006 关 ⇒ 自己跑一次全屏 OCR")
        self.assertFalse(any("对准封缄柜" in x for x in acts),
                         "空 OCR 结果 ⇒ 走扫视而非瞄准")

    def test_direct_calls_without_percept_keep_legacy_path(self):
        """既有 12 处 `_step_prep_safebox(ctx, now, act, ready)`（无 percept）逐字节不变。"""
        import numpy as np
        c, ctx = self._ctl(exit_prep_safebox_enabled=True, exit_safebox_sweep_max=1)
        c._map_open = False
        c._safebox_t0 = 0.0
        ctx.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        safebox_ocr = self._CountingOcr([])
        c._safebox_ocr = safebox_ocr
        acts = []
        c._step_prep_safebox(ctx, 100.0, self._act(acts), {"motion": True})
        self.assertEqual(ctx.grabs, 1)
        self.assertEqual(safebox_ocr.calls, 1)
        self.assertTrue(any("扫视找封缄柜" in x for x in acts))

    # -------------------------- ③ Explore 在 EXIT_SUBMIT_WAIT 跳过冗余 OCR（D006）
    def test_explore_skips_prep_and_backpack_in_exit_submit_wait(self):
        _gr, pol, trap = self._run_explore(enabled=True)
        self.assertEqual(trap.prep_reads, 0, "准备房间不得读被 UI 遮挡的 p.prep")
        self.assertEqual(trap.backpack_reads, 0,
                         "准备房间不得跑 516ms 且必返 None 的 p.backpack_value")
        self.assertEqual(pol.polls, 1, "绿3.5 拾取面板 poll_pickup 100% 不跳过")
        self.assertEqual(trap.settings_reads, 1, "误开设置页 ESC 保护不跳过")

    def test_d006_off_reads_both_ocr_in_exit_submit_wait(self):
        _gr, pol, trap = self._run_explore(enabled=False)
        self.assertEqual(trap.prep_reads, 1, "D006 关 ⇒ 逐字节旧行为：读 p.prep")
        self.assertEqual(trap.backpack_reads, 1,
                         "D006 关 ⇒ 逐字节旧行为：读 p.backpack_value")
        self.assertEqual(pol.polls, 1)

    def test_other_phases_still_read_both_ocr(self):
        _gr, _pol, trap = self._run_explore(enabled=True, phase=NAV_WALK)
        self.assertEqual(trap.prep_reads, 1, "非 EXIT_SUBMIT_WAIT 必须照旧读 prep")
        self.assertEqual(trap.backpack_reads, 1, "非 EXIT_SUBMIT_WAIT 必须照旧读背包")

    def test_global_route_exit_submit_wait_guard_conditions(self):
        from tasks import states as _states
        gr = self._FakeGR(EXIT_SUBMIT_WAIT)
        ctx = FakeCtx()
        with mock.patch.dict(config.GLOBAL_ROUTE, {"enabled": True}), \
                mock.patch("core.global_route.controller", return_value=gr):
            self.assertTrue(_states.Explore._global_route_exit_submit_wait(ctx))
            gr.phase = NAV_WALK
            self.assertFalse(_states.Explore._global_route_exit_submit_wait(ctx),
                             "非 EXIT_SUBMIT_WAIT 必须 False")
            gr.phase = EXIT_SUBMIT_WAIT
            ctx.entry_node_done = False
            self.assertFalse(_states.Explore._global_route_exit_submit_wait(ctx),
                             "未进楼确认必须 False（退回检测）")
            ctx.entry_node_done = True
        with mock.patch.dict(config.GLOBAL_ROUTE, {"enabled": False}):
            self.assertFalse(_states.Explore._global_route_exit_submit_wait(ctx),
                             "GLOBAL_ROUTE 关必须 False")
        with mock.patch.dict(config.GLOBAL_ROUTE, {"enabled": True}), \
                mock.patch("core.global_route.controller", side_effect=RuntimeError("boom")):
            self.assertFalse(_states.Explore._global_route_exit_submit_wait(ctx),
                             "控制器异常必须安全失败为 False")

    def test_new_config_defaults_and_controller_reads(self):
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr["explore_skip_exit_submit_ocr_enabled"], True)
        self.assertIs(gr["safebox_share_fullscreen_ocr_enabled"], True)
        self.assertIs(config.OCR_SHARE_FULLSCREEN_PER_FRAME, True)
        on, _ctx = self._ctl()
        self.assertIs(on.safebox_share_fullscreen_ocr_enabled, True)
        off, _ctx2 = self._ctl(safebox_share_fullscreen_ocr_enabled=False)
        self.assertIs(off.safebox_share_fullscreen_ocr_enabled, False)


class FixB31FightTimeoutAndHuntTests(unittest.TestCase):
    """★ 2026-12-07 b31（D006 可回退）：迎战锁暂停目标超时 + 补猎智能过滤/不重试。

    ① P0-1：目标超时计时在迎战锁期间被「顺延」——绿3.5 45s 硬超时不再被 ~42s
       迎战锁结束后的首次开图立刻触发；累计顺延有上限，`_next_target()` 清零，
       顺延后的 `_target_t0` 绝不越过当前时刻。
    ② P0-2：补猎候选排除非容器 `statue`/`green2_pass`、已开箱房间降序、
       无图标来源的锚点补猎不重试；D006 全关 ⇒ 逐字节旧行为。
    """

    OBS = {"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
           "player_screen": (960.0, 540.0)}
    STATUE_XY = (349.5, 80.2)
    # 与 config.GLOBAL_ROUTE["purple_patrol_targets"] 同口径的真机巡检清单。
    LIVE_TARGETS = (
        ("green1_chest_sw", (341.0, 350.0)),
        ("green1_chest_nw", (369.0, 277.0)),
        ("green1_chest_ne", (399.0, 283.0)),
        ("green2_pass", (555.0, 225.0)),
        ("green3_chest_se", (526.0, 170.0)),
        ("green3_chest_nw", (492.0, 128.0)),
        ("green4_se", (370.0, 113.0)),
        "statue",
        ("green4_sw", (318.0, 88.0)),
        ("green4_north", (350.0, 48.0)),
    )

    # ------------------------------------------------ 公共桩
    def _walk_ctl(self, **cfg):
        """NAV_WALK 相位桩：绿3.5 激活（`_target_timeout_sec()==45`），纯假设备。"""
        c = dict(config_overrides)
        c.update(dict(
            green35_subroute_enabled=True, green35_stuck_sec=45.0,
            stuck_replan_sec=3.0, stuck_replan_px=5.0, stuck_side_step_sec=0.0,
            stuck_3d_escape_enabled=False, door_cooldown_sec=0.0,
            door_interact_px=24.0, door_map_trigger_px=72.0,
            run_refresh_map_close_enabled=False,
            # ★ b31 D006：本类显式开启新行为（全局 config_overrides 默认关保旧用例）。
            target_timeout_pause_on_fight_enabled=True,
            target_timeout_fight_pause_max_sec=120.0,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        nav = FakeNavigator()
        ctrl = GlobalRouteController(
            cfg=c,
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=FakeAligner(obs=dict(self.OBS)), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        ctrl.phase = NAV_WALK
        ctrl._map_open = True
        ctrl._target = {"id": "room", "kind": "xy", "xy": (470.0, 430.0)}
        ctrl._need_goal = False
        ctrl._green35_active = True
        return ctrl, ctx, nav

    def _hunt_ctl(self, graph=None, **cfg):
        c = dict(config_overrides)
        c.update(dict(
            purple_patrol_route_enabled=True,
            purple_patrol_targets=self.LIVE_TARGETS,
            room_loop_enabled=True, simple_route_enabled=False,
            green35_subroute_enabled=False, inventory_enabled=False,
            chest_quota_hunt_enabled=True,
            # ★ b31 D006：本类显式开启智能过滤（全局 config_overrides 默认关保旧用例）。
            chest_hunt_filter_smart_enabled=True,
            chest_hunt_exclude_ids=("statue", "green2_pass"),
            chest_hunt_looted_room_deprioritize_enabled=True,
            chest_hunt_no_retry_enabled=True,
            chest_hunt_icon_first=True,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        graph = graph or FakeGraph({"statue": {"id": "statue", "kind": "node",
                                              "xy": self.STATUE_XY}})
        ctrl = GlobalRouteController(
            cfg=c, graph=graph, aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    def _retry_ctl(self, **cfg):
        """`_complete_target` 重试语义桩（非巡检/非 room_loop，避免补猎干扰）。"""
        c = dict(config_overrides)
        c.update(dict(
            purple_patrol_route_enabled=False, room_loop_enabled=False,
            chest_quota_hunt_enabled=False, chest_unlooted_retry_enabled=True,
            chest_q_fail_retry_max=1, inventory_enabled=False,
            # ★ b31 D006：本类显式开启「锚点补猎不重试」（全局默认关保旧用例）。
            chest_hunt_no_retry_enabled=True,
        ))
        c.update(cfg)
        ctx = FakeCtx()
        ctrl = GlobalRouteController(
            cfg=c, graph=FakeGraph({}), aligner=FakeAligner(),
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return ctrl, ctx

    @staticmethod
    def _hunt_all(c):
        out = [t for t in ([c._target] if c._target else []) if t.get("hunt")]
        out.extend(t for t in c._queue if t.get("hunt"))
        return out

    # ------------------------------------------------ ① config 6 键默认值
    def test_config_defaults(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["target_timeout_pause_on_fight_enabled"], True)
        self.assertEqual(float(g["target_timeout_fight_pause_max_sec"]), 120.0)
        self.assertIs(g["chest_hunt_filter_smart_enabled"], True)
        self.assertEqual(tuple(g["chest_hunt_exclude_ids"]),
                         ("statue", "green2_pass"))
        self.assertIs(g["chest_hunt_looted_room_deprioritize_enabled"], True)
        self.assertIs(g["chest_hunt_no_retry_enabled"], True)
        # 旧用例默认关（历史断言逐字节不变）。
        for k in ("target_timeout_pause_on_fight_enabled",
                  "chest_hunt_filter_smart_enabled",
                  "chest_hunt_looted_room_deprioritize_enabled",
                  "chest_hunt_no_retry_enabled"):
            self.assertIs(config_overrides[k], False, "旧用例必须显式关 %s" % k)

    def test_controller_reads_new_keys(self):
        on, _ctx, _nav = self._walk_ctl(
            target_timeout_pause_on_fight_enabled=True,
            target_timeout_fight_pause_max_sec=120.0)
        self.assertIs(on.target_timeout_pause_on_fight_enabled, True)
        self.assertEqual(on.target_timeout_fight_pause_max_sec, 120.0)
        self.assertEqual(on._target_fight_paused_sec, 0.0)
        hunt, _ctx2 = self._hunt_ctl(chest_hunt_filter_smart_enabled=True,
                                     chest_hunt_exclude_ids=("statue", "green2_pass"),
                                     chest_hunt_looted_room_deprioritize_enabled=True,
                                     chest_hunt_no_retry_enabled=True)
        self.assertIs(hunt.chest_hunt_filter_smart_enabled, True)
        self.assertEqual(hunt.chest_hunt_exclude_ids, ("statue", "green2_pass"))
        self.assertIs(hunt.chest_hunt_looted_room_deprioritize_enabled, True)
        self.assertIs(hunt.chest_hunt_no_retry_enabled, True)

    # ------------------------------------------------ ② P0-1 迎战顺延
    def test_fight_pause_shifts_t0_and_avoids_target_timeout(self):
        """目标 t0=100，迎战锁 102→144（42s）⇒ t0→142；145 拍不得 target_timeout。"""
        c, ctx, _nav = self._walk_ctl()
        self.assertAlmostEqual(c._target_timeout_sec(), 45.0)
        c._target_t0 = 100.0
        c._fight_pending = True
        c._fight_pending_since = 102.0
        c.clock = lambda: 144.0
        c._end_fight_pending(now=144.0)
        self.assertAlmostEqual(c._target_t0, 142.0, places=6,
                               msg="42s 迎战必须顺延 t0（100→142）")
        self.assertAlmostEqual(c._target_fight_paused_sec, 42.0, places=6)
        self.assertEqual(c._fight_pending_since, 0.0, "顺延后仍必须清零迎战起点")
        self.assertIn("目标超时顺延 +42.0s", "\n".join(ctx.logs))

        calls = []
        c._skip_target = lambda now, why, **kw: (calls.append(why) or (True, None))
        c.phase = NAV_WALK
        c._need_goal = False
        c.tick(ctx, 145.0, lambda *a, **kw: True)
        self.assertEqual(calls, [],
                         "145-142=3s < 45s：顺延后不得再判 target_timeout")

    def test_d006_off_legacy_still_times_out(self):
        c, ctx, _nav = self._walk_ctl(target_timeout_pause_on_fight_enabled=False)
        c._target_t0 = 100.0
        c._fight_pending = True
        c._fight_pending_since = 102.0
        c.clock = lambda: 144.0
        c._end_fight_pending(now=144.0)
        self.assertAlmostEqual(c._target_t0, 100.0, places=6,
                               msg="D006 关 ⇒ 逐字节旧行为：t0 不动")
        self.assertAlmostEqual(c._target_fight_paused_sec, 0.0, places=6)
        self.assertNotIn("顺延", "\n".join(ctx.logs))

        calls = []
        c._skip_target = lambda now, why, **kw: (calls.append(why) or (True, None))
        c.phase = NAV_WALK
        c._need_goal = False
        c.tick(ctx, 145.0, lambda *a, **kw: True)
        self.assertEqual(calls, ["target_timeout"],
                         "旧行为：145-100=45s ≥ 45s 必须 target_timeout")

    def test_fight_pause_cumulative_cap_enforced(self):
        """cap=120：第 1 次 42s 全额；第 2 次 100s 只补 78s；第 3 次 0s。"""
        c, ctx, _nav = self._walk_ctl(target_timeout_fight_pause_max_sec=120.0)
        c._target_t0 = 100.0
        c._fight_pending_since = 102.0
        c._end_fight_pending(now=144.0)            # dt=42，全额
        self.assertAlmostEqual(c._target_t0, 142.0, places=6)
        self.assertAlmostEqual(c._target_fight_paused_sec, 42.0, places=6)
        c._fight_pending_since = 145.0
        c._end_fight_pending(now=245.0)            # dt=100，只剩 78 额度
        self.assertAlmostEqual(c._target_t0, 220.0, places=6)
        self.assertAlmostEqual(c._target_fight_paused_sec, 120.0, places=6,
                               msg="累计顺延必须封顶 120s")
        c._fight_pending_since = 246.0
        c._end_fight_pending(now=260.0)            # 额度已耗尽 ⇒ 不再顺延
        self.assertAlmostEqual(c._target_t0, 220.0, places=6)
        self.assertAlmostEqual(c._target_fight_paused_sec, 120.0, places=6)
        self.assertEqual(len([l for l in ctx.logs if "目标超时顺延" in l]), 2,
                         "只有有实际顺延的两拍各一行；额度耗尽后不再打")

    def test_fight_pause_never_exceeds_now(self):
        """迎战锁起点早于目标起算 ⇒ t0+credit 会超过 now，必须截到 now。"""
        c, _ctx, _nav = self._walk_ctl()
        c._target_t0 = 100.0
        c._fight_pending_since = 60.0
        c._end_fight_pending(now=120.0)            # dt=60 → 160 > 120
        self.assertAlmostEqual(c._target_t0, 120.0, places=6)
        self.assertLessEqual(c._target_t0, 120.0, "t0 绝不允许越过当前时刻")
        self.assertAlmostEqual(c._target_fight_paused_sec, 20.0, places=6)

    def test_next_target_resets_pause_counter(self):
        c, _ctx, _nav = self._walk_ctl()
        c._target_fight_paused_sec = 55.0
        c._target_t0 = 100.0
        c._queue = [{"id": "room2", "kind": "xy", "xy": (500.0, 500.0)}]
        c._next_target()
        self.assertEqual(c._target_fight_paused_sec, 0.0,
                         "换目标必须清零累计顺延")
        self.assertEqual(c._target_t0, 0.0, "换目标必须重起计时")

    # ------------------------------------------------ ③ P0-2 补猎智能过滤
    def test_live_room_filtering_and_deprioritize(self):
        """真机口径：player(349.6,67.0) + looted(367.1,38.6) ⇒ 排 statue/green2、
        绿1/绿3 排在已开箱的绿4 之前。"""
        c, ctx = self._hunt_ctl(chest_quota_hunt_max_rooms=10)
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._looted_chest_coords = [(367.1, 38.6)]
        c._last_obs = {"ok": True, "x": 349.6, "y": 67.0}
        c._queue = []
        c._next_target()
        hunt = self._hunt_all(c)
        self.assertTrue(hunt)
        xys = [t["xy"] for t in hunt]
        self.assertNotIn(tuple(self.STATUE_XY), xys, "statue 必须被排除")
        self.assertNotIn((555.0, 225.0), xys, "green2_pass 必须被排除")
        self.assertEqual(len(xys), len(self.LIVE_TARGETS) - 2,
                         "只剩 8 个容器锚点候选")
        self.assertEqual(xys[0], (492.0, 128.0),
                         "无箱房间按距玩家升序：绿3 西北最近")

        def _rank(xy):
            return xys.index(xy)

        for _other in ((492.0, 128.0), (526.0, 170.0),
                       (341.0, 350.0), (369.0, 277.0)):
            self.assertLess(_rank(_other), _rank((318.0, 88.0)),
                            "已开箱绿4 的 green4_sw 必须排在绿1/绿3 之后")
            self.assertLess(_rank(_other), _rank((370.0, 113.0)),
                            "已开箱绿4 的 green4_se 必须排在绿1/绿3 之后")
        self.assertEqual(xys[-1], (370.0, 113.0),
                         "绿4 三锚点内部仍按距玩家升序（se 最远）")
        self.assertIn("配额补猎", "\n".join(ctx.logs))

    def test_smart_filter_without_player_xy_keeps_order(self):
        """定位拍缺 `_last_obs`（px=None）：降序照旧，二次键退回原序，不得崩。"""
        c, _ctx = self._hunt_ctl(chest_quota_hunt_max_rooms=10)
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._looted_chest_coords = [(367.1, 38.6)]
        c._last_obs = None
        c._queue = []
        c._next_target()
        hunt = self._hunt_all(c)
        self.assertTrue(hunt)
        xys = [t["xy"] for t in hunt]
        self.assertEqual(xys[-3:], [(370.0, 113.0), (318.0, 88.0), (350.0, 48.0)],
                         "px=None 时绿4 三锚点按原清单顺序整体降序到尾部")
        self.assertEqual(xys[0], (341.0, 350.0), "其余房间保持原清单顺序")

    def test_looted_room_fallback_keeps_green4_anchors(self):
        """只剩绿4 房间（且已开箱）时绝不因降序丢候选——兜底仍返回绿4 锚点。"""
        c, _ctx = self._hunt_ctl(
            purple_patrol_targets=("statue", ("green4_sw", (318.0, 88.0)),
                                   ("green4_se", (370.0, 113.0))))
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._looted_chest_coords = [(367.1, 38.6)]
        c._last_obs = {"ok": True, "x": 349.6, "y": 67.0}
        c._queue = []
        c._next_target()
        hunt = self._hunt_all(c)
        self.assertTrue(hunt, "降序不是排除：无其它房间时仍必须补猎绿4")
        xys = [t["xy"] for t in hunt]
        self.assertIn((318.0, 88.0), xys)
        self.assertIn((370.0, 113.0), xys)
        self.assertNotIn(tuple(self.STATUE_XY), xys)
        self.assertEqual(self._hunt_all(c)[0]["id"], "map_chest_h1")

    def test_icon_ledger_first_with_hunt_from_icon(self):
        c, _ctx = self._hunt_ctl()
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._looted_chest_coords = [(367.1, 38.6)]
        c._pending_unlooted_chests = [(480.0, 120.0)]
        c._last_obs = {"ok": True, "x": 349.6, "y": 67.0}
        c._queue = []
        c._next_target()
        hunt = self._hunt_all(c)
        self.assertTrue(hunt)
        self.assertEqual(hunt[0]["xy"], (480.0, 120.0),
                         "图标账本目标必须排第一")
        self.assertIs(hunt[0]["hunt_from_icon"], True)
        for t in hunt[1:]:
            self.assertIs(t["hunt_from_icon"], False,
                          "锚点补猎目标必须标记 hunt_from_icon=False")

    def test_d006_off_legacy_hunt_candidates(self):
        c, ctx = self._hunt_ctl(chest_hunt_filter_smart_enabled=False,
                                chest_quota_hunt_max_rooms=10)
        c._purple_looted = 1
        c._purple_added = 1
        c._raid_deadline_at = 600.0
        c._looted_chest_coords = [(367.1, 38.6)]
        c._last_obs = {"ok": True, "x": 349.6, "y": 67.0}
        c._queue = []
        c._next_target()
        hunt = self._hunt_all(c)
        xys = [t["xy"] for t in hunt]
        self.assertEqual(len(xys), len(self.LIVE_TARGETS),
                         "D006 关 ⇒ 全部锚点（含 statue/green2_pass）都是候选")
        self.assertEqual(xys[0], self.STATUE_XY, "旧行为按距玩家纯升序：statue 最近")
        self.assertIn((555.0, 225.0), xys, "旧行为 green2_pass 必须保留")
        self.assertEqual(xys[1], (350.0, 48.0))
        self.assertEqual(xys[2], (318.0, 88.0))
        self.assertEqual(xys[3], (370.0, 113.0))
        for t in hunt:
            self.assertIs(t["hunt_from_icon"], False)
        self.assertIn("配额补猎", "\n".join(ctx.logs))

    # ------------------------------------------------ ④ P0-2 锚点补猎不重试
    def test_blind_anchor_hunt_does_not_retry(self):
        c, ctx = self._retry_ctl()
        c._target = {"id": "map_chest_h1", "kind": "xy", "xy": (1.0, 2.0),
                     "hunt": True, "hunt_from_icon": False}
        c._queue = []
        c._complete_target(100.0, looted=False)
        self.assertIsNone(c._chest_retry.get("map_chest_h1"),
                          "无图标来源的锚点补猎不得重试")
        self.assertNotIn((1.0, 2.0), c._pending_unlooted_chests)
        self.assertNotIn("重插队重试", "\n".join(ctx.logs))

    def test_icon_hunt_and_regular_chest_still_retry(self):
        # 图标来源的补猎目标：保留 1 次重试
        c, ctx = self._retry_ctl()
        c._target = {"id": "map_chest_h1", "kind": "xy", "xy": (480.0, 120.0),
                     "hunt": True, "hunt_from_icon": True}
        c._queue = []
        c._complete_target(100.0, looted=False)
        self.assertEqual(c._chest_retry.get("map_chest_h1"), 1,
                         "图标来源补猎仍必须重试 1/1")
        self.assertIn("重插队重试 1/1", "\n".join(ctx.logs))
        self.assertIn((480.0, 120.0), c._pending_unlooted_chests)

        # 常规 map_chest_1（非 hunt）：保留 1 次重试
        c2, ctx2 = self._retry_ctl()
        c2._target = {"id": "map_chest_1", "kind": "xy", "xy": (3.0, 4.0)}
        c2._queue = []
        c2._complete_target(100.0, looted=False)
        self.assertEqual(c2._chest_retry.get("map_chest_1"), 1,
                         "常规紫箱目标仍必须重试 1/1")
        self.assertIn("重插队重试 1/1", "\n".join(ctx2.logs))

    def test_d006_off_blind_anchor_retries_legacy(self):
        c, ctx = self._retry_ctl(chest_hunt_no_retry_enabled=False)
        c._target = {"id": "map_chest_h1", "kind": "xy", "xy": (1.0, 2.0),
                     "hunt": True, "hunt_from_icon": False}
        c._queue = []
        c._complete_target(100.0, looted=False)
        self.assertEqual(c._chest_retry.get("map_chest_h1"), 1,
                         "D006 关 ⇒ 逐字节旧行为：锚点补猎也重试 1/1")
        self.assertIn("重插队重试 1/1", "\n".join(ctx.logs))

    def test_hunt_room_key_mapping(self):
        self.assertEqual(GlobalRouteController._hunt_room_key("statue"), "green4")
        self.assertEqual(GlobalRouteController._hunt_room_key("green4_sw"), "green4")
        self.assertEqual(GlobalRouteController._hunt_room_key("green2_pass"), "green2")
        self.assertEqual(GlobalRouteController._hunt_room_key(""), "")
        self.assertEqual(GlobalRouteController._hunt_room_key(None), "")

    def test_read_bag_value_rejects_single_frame_spike_and_d006(self):
        c, ctx = self._hunt_ctl()
        ctx.backpack_peak = 17000
        p_spike = types.SimpleNamespace(backpack_value=617000)
        p_ok = types.SimpleNamespace(backpack_value=24000)
        self.assertEqual(c._read_bag_value(ctx, p_spike), 17000,
                         "单帧 617000 毛刺不得绕过 _read_bag_value")
        self.assertEqual(c._read_bag_value(ctx, p_ok), 24000,
                         "正常增量 17000→24000 必须放行")
        orig = config.EXPLORE["bag_value_spike_guard_enabled"]
        try:
            config.EXPLORE["bag_value_spike_guard_enabled"] = False
            self.assertEqual(c._read_bag_value(ctx, p_spike), 617000,
                             "D006 关 ⇒ 恢复旧直接取 max")
        finally:
            config.EXPLORE["bag_value_spike_guard_enabled"] = orig

    def test_confirmed_loot_populates_looted_coords_without_icon_first(self):
        c, _ctx = self._hunt_ctl(chest_hunt_icon_first=False,
                                 chest_hunt_filter_smart_enabled=True)
        c._mark_chest_looted_confirmed((367.1, 38.6), 10000, 17000)
        self.assertIn((367.1, 38.6), c._looted_chest_coords,
                      "独立开 smart 过滤时确认开箱也必须写入 _looted_chest_coords")


class FixB33UnifiedRunKeyTests(unittest.TestCase):
    """b33：global_route 三处「切奔跑态」统一按 RUN_ON_ENTRY["key"] 发键（D006）。

    `_maybe_refresh_run` / `_refresh_run_via_map_cycle` /
    `_maybe_reassert_outdoor_run` 共用 `core/motion.py::trigger_run_toggle`：
    keyboard 走 `key_tap`；mouse_x1 走 `mouse_click`；mouse_right 仍走
    `right_click`（`_maybe_refresh_run`/重断言保持旧零参调用签名）。
    """

    def _cfg(self, **cfg):
        c = dict(config_overrides)
        c.update({
            "run_retry_enabled": True,
            "run_retry_phase_guard": True,
            "run_retry_after_walk_sec": 0.0,
            "run_retry_cd_sec": 0.0,
            "run_icon_guard_enabled": False,
            "outdoor_run_reassert_enabled": True,
            "run_refresh_map_close_enabled": False,
            "run_refresh_icon_check_enabled": False,
        })
        c.update(cfg)
        return c

    def _ctl(self, **cfg):
        ctx = FakeCtx()
        self.seq = []

        def open_fn(_c, _a):
            self.seq.append("open")
            return True

        def close_fn(_c, _a):
            self.seq.append("close")
            return True

        c = GlobalRouteController(
            cfg=self._cfg(**cfg), graph=FakeGraph({}),
            aligner=FakeAligner(), map_reader=FakeMapReader(),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _act(self):
        def _call(_ctx, what, _ready, fn=None, *a, **kw):
            self.seq.append(("act", what))
            if fn is not None:
                fn(*a, **kw)
            return True
        return _call

    @staticmethod
    def _run_cfg(**kw):
        return mock.patch.object(config, "RUN_ON_ENTRY",
                                 dict(config.RUN_ON_ENTRY, **kw))

    def _refresh_ctl(self, **cfg):
        c, ctx = self._ctl(**cfg)
        c.phase = NAV_WALK
        c._map_open = False
        c._run_walk_since = 0.0
        c._run_walk_last_at = None
        c._run_retry_at = 0.0
        return c, ctx

    def _map_cycle_ctl(self, **cfg):
        c, ctx = self._ctl(run_refresh_map_close_enabled=True,
                           run_refresh_walk_sec=6.0,
                           run_refresh_cooldown_sec=20.0, **cfg)
        c.phase = NAV_WALK
        c._map_open = True
        c._run_walk_since = 93.0
        c._run_walk_last_at = 93.0
        c._run_retry_at = 0.0
        return c, ctx

    # ---------------- 键默认值 ----------------
    def test_config_defaults(self):
        self.assertIs(config.RUN_ON_ENTRY["run_key_unified_enabled"], True)
        self.assertIsNone(config.RUN_ON_ENTRY["key"])

    # ---------------- _maybe_refresh_run ----------------
    def test_maybe_refresh_run_shift_key_taps(self):
        c, ctx = self._refresh_ctl()
        with self._run_cfg(key="shift"):
            ok = c._maybe_refresh_run(ctx, 10.0, self._act(), {"motion": True})
        self.assertTrue(ok)
        self.assertIn(("key_tap", "shift"), ctx.inp.events)
        self.assertEqual(ctx.inp.right_clicks, [])
        self.assertTrue(ctx.run_armed)

    def test_maybe_refresh_run_mouse_x1_uses_mouse_click(self):
        c, ctx = self._refresh_ctl()
        with self._run_cfg(key="mouse_x1"):
            ok = c._maybe_refresh_run(ctx, 10.0, self._act(), {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(ctx.inp.mouse_clicks, [("x1", 960, 540, 70)])
        self.assertEqual(ctx.inp.right_clicks, [])
        self.assertTrue(ctx.run_armed)

    def test_maybe_refresh_run_d006_off_keeps_right_click(self):
        c, ctx = self._refresh_ctl()
        with self._run_cfg(key="shift", run_key_unified_enabled=False):
            ok = c._maybe_refresh_run(ctx, 10.0, self._act(), {"motion": True})
        self.assertTrue(ok)
        self.assertNotIn(("key_tap", "shift"), ctx.inp.events)
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        args, _kw = ctx.inp.right_clicks[0]
        self.assertEqual(args, ())
        self.assertTrue(ctx.run_armed)

    # ---------------- _refresh_run_via_map_cycle（开图期自愈） ----------------
    def test_map_cycle_shift_key_taps_and_reopens(self):
        c, ctx = self._map_cycle_ctl()
        with self._run_cfg(key="shift"):
            ok = c._maybe_refresh_run(ctx, 100.0, self._act(),
                                      {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(self.seq[0], "close")
        self.assertIn(("act", "全局路线：开图期稳定走路 → 补右键切奔跑"),
                      self.seq)
        self.assertIn("open", self.seq)
        self.assertIn(("key_tap", "shift"), ctx.inp.events)
        self.assertEqual(ctx.inp.right_clicks, [])
        self.assertTrue(c._map_open)
        self.assertTrue(ctx.run_armed)

    def test_map_cycle_mouse_x1_uses_mouse_click_with_xy(self):
        c, ctx = self._map_cycle_ctl()
        with self._run_cfg(key="mouse_x1"):
            ok = c._maybe_refresh_run(ctx, 100.0, self._act(),
                                      {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(ctx.inp.mouse_clicks, [("x1", 960, 540, 70)])
        self.assertEqual(ctx.inp.right_clicks, [])
        self.assertTrue(c._map_open)

    def test_map_cycle_d006_off_keeps_right_click_with_xy(self):
        c, ctx = self._map_cycle_ctl()
        with self._run_cfg(key="shift", run_key_unified_enabled=False):
            ok = c._maybe_refresh_run(ctx, 100.0, self._act(),
                                      {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        args, kw = ctx.inp.right_clicks[0]
        self.assertEqual(args, (960, 540))
        self.assertEqual(kw.get("hold_ms"), 70)
        self.assertNotIn(("key_tap", "shift"), ctx.inp.events)

    # ---------------- _maybe_reassert_outdoor_run ----------------
    def test_outdoor_reassert_shift_key_taps_once(self):
        c, ctx = self._ctl()
        with self._run_cfg(key="shift"):
            ok = c._maybe_reassert_outdoor_run(ctx, 100.0, self._act(),
                                               {"motion": True})
            self.assertTrue(ok)
            self.assertIn(("key_tap", "shift"), ctx.inp.events)
            self.assertEqual(ctx.inp.right_clicks, [])
            self.assertTrue(ctx.run_armed)
            # 一局只重断言一次：第二拍不再发任何键。
            self.assertFalse(c._maybe_reassert_outdoor_run(
                ctx, 101.0, self._act(), {"motion": True}))
            self.assertEqual(
                len([e for e in ctx.inp.events if e[0] == "key_tap"]), 1)

    def test_outdoor_reassert_mouse_x1_uses_mouse_click(self):
        c, ctx = self._ctl()
        with self._run_cfg(key="mouse_x1"):
            ok = c._maybe_reassert_outdoor_run(ctx, 100.0, self._act(),
                                               {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(ctx.inp.mouse_clicks, [("x1", 960, 540, 70)])
        self.assertEqual(ctx.inp.right_clicks, [])

    def test_outdoor_reassert_d006_off_keeps_right_click(self):
        c, ctx = self._ctl()
        with self._run_cfg(key="shift", run_key_unified_enabled=False):
            ok = c._maybe_reassert_outdoor_run(ctx, 100.0, self._act(),
                                               {"motion": True})
        self.assertTrue(ok)
        self.assertEqual(len(ctx.inp.right_clicks), 1)
        self.assertNotIn(("key_tap", "shift"), ctx.inp.events)

    def test_outdoor_reassert_unavailable_input_returns_false(self):
        """输入层连 right_click 都没有（且绑定是右键）→ available=False。"""
        c, ctx = self._ctl()
        ctx.inp = types.SimpleNamespace()
        with self._run_cfg(key=None, method="right_click"):
            ok = c._maybe_reassert_outdoor_run(ctx, 100.0, self._act(),
                                               {"motion": True})
        self.assertFalse(ok)


class FixB34DoorDebridgeFaceTests(unittest.TestCase):
    """★ 2026-12-07 b34（D006 可回退）：金盘 2x2 去桥接 / unknown 全览有界重试 /
    扫视预算新鲜时钟 / 逼近门前转向面对门。

    ① `MapReader._gold_blobs`：真机 1080p 全览 1px 竖直黄色关门线焊住 12×13
       空心“1”金盘（h=24 > long 22）时，2×2 开运算只断 1px 桥接、保面积 84
       （12×13）落带；3×3 把空心环腐蚀没 ⇒ 2×2 先试；2px 厚桥 2×2 切不断，
       回落 3×3（面积 114 落带）。
    ② `fullview_unknown_max_retries`：NAV_WALK 里 `view=unknown` 第 3 次起重开
       即计 1 次定位失败，连续 3 次交 FALLBACK_COOLDOWN；`myloc` 走自己的流程，
       D006 `=0` 逐字节旧无限重开。
    ③ `door_sweep_clock_fresh_enabled`：同拍同步复核/侧滑 ~9s 后进入 sweep，
       预算必须用 `self.clock()` 现读起算；否则 tick 入口 `now` 已过期，
       12s 预算只剩 ~3s。
    ④ `door_face_before_approach_enabled`：门在身后（180°）时先原地转向一次，
       成功后续逼近固定 `w` 正面走（旧 vec_w 会选 `s` 背向走）；提示已在则直接 F。
    """

    DOOR = (30.0, 0.0)
    OBS = {"x": 0.0, "y": 0.0, "scale": 1.0, "player_screen": (960.0, 540.0)}

    # ------------------------------------------------ 公共桩
    def _ctl(self, *, nav=None, reader=None, aligner=None, clock=None, **cfg):
        ctx = FakeCtx()
        opened, closed = [], []

        def open_fn(_c, _a):
            opened.append(True)
            return True

        def close_fn(_c, _a):
            closed.append(True)
            return True

        ctrl = GlobalRouteController(
            cfg=_cfg(**cfg),
            graph=FakeGraph({"exit": {"id": "exit", "kind": "exit",
                                      "xy": (296.0, 562.0)}}),
            aligner=aligner or FakeAligner(),
            map_reader=reader or FakeMapReader(),
            q_reader=FakeQ(), navigator=nav or FakeNavigator(),
            open_map_fn=open_fn, close_map_fn=close_fn,
            clock=clock or (lambda: 100.0), log=ctx.log)
        ctrl._open_calls = opened
        ctrl._close_calls = closed
        return ctrl, ctx

    @staticmethod
    def _rec_act(rec):
        """记录 label；`_hold_keys` 只记录不执行（零睡眠），其余照常执行。"""
        def act(ctx, label, ready, fn=None, *a, **kw):
            rec.append(label)
            if fn is not None and fn is not _hold_keys:
                fn(*a, **kw)
            return True
        return act

    def _door_cfg(self, **cfg):
        c = dict(
            door_approach_verify=False,
            door_approach_steps=3, door_approach_max_steps=24,
            door_approach_step_px=4.0, door_approach_step_sec=0.0,
            door_prompt_wait_sec=0.0, door_f_wait_sec=0.0,
            door_phase_timeout_sec=0.0, door_sweep_enabled=False,
            door_blind_f_enabled=False, door_blind_f_stall_enabled=False,
            door_blind_f_wait_sec=0.0, door_scan_enabled=False,
            door_cooldown_sec=0.0, door_face_before_approach_enabled=True,
            door_face_min_deg=35.0, door_sweep_clock_fresh_enabled=True)
        c.update(cfg)
        return c

    def _begin(self, c, ctx):
        # `_tick_impl` 目标为空时会重新选目标并把相位打回 NAV_OPEN；先挂目标，
        # 保证 `_begin_door` 设置的 DOOR_OPEN 能在下一拍被真正消费。
        c._target = {"id": "room", "kind": "xy", "xy": self.DOOR}
        rec = []
        ok = c._begin_door(ctx, self._rec_act(rec), 10.0, dict(self.OBS),
                           self.DOOR, "map")
        self.assertTrue(ok)
        return rec

    @staticmethod
    def _debridge_frame(*, line_w=1, hole=(2, 2, 8, 9)):
        """80×80 合成帧：12×13 空心金盘（hole 为相对洞）+ 顶部 11px 竖直门线。"""
        import cv2 as _cv2
        import numpy as _np

        m = _np.zeros((80, 80), _np.uint8)
        x0, y0 = 10, 40
        m[y0:y0 + 13, x0:x0 + 12] = 1
        m[y0 + hole[1]:y0 + hole[1] + hole[3],
          x0 + hole[0]:x0 + hole[0] + hole[2]] = 0
        cx = x0 + 6
        m[y0 - 11:y0, cx:cx + line_w] = 1
        hsv = _np.zeros((80, 80, 3), _np.uint8)
        hsv[m > 0] = (24, 200, 230)
        return _cv2.cvtColor(hsv, _cv2.COLOR_HSV2BGR)

    @staticmethod
    def _blobs(reader, frame):
        """跑一次 `_gold_blobs`，并记录 cv2.morphologyEx 的核尺寸序列。"""
        calls = []
        real = hud.cv2.morphologyEx

        def spy(src, op, kernel, *a, **kw):
            calls.append(tuple(kernel.shape))
            return real(src, op, kernel, *a, **kw)

        with mock.patch.object(hud.cv2, "morphologyEx", side_effect=spy):
            out = reader._gold_blobs(frame, roi=(0, 0, 80, 80))
        return out, calls

    # ------------------------------------------------ ① config 5 键默认值
    def test_config_defaults_b34(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["map_player_debridge_2x2_first_enabled"], True)
        self.assertEqual(int(g["fullview_unknown_max_retries"]), 2)
        self.assertIs(g["door_sweep_clock_fresh_enabled"], True)
        self.assertIs(g["door_face_before_approach_enabled"], True)
        self.assertEqual(float(g["door_face_min_deg"]), 35.0)

    # ------------------------------------------------ ② 金盘 2x2 去桥接
    def test_debridge_2x2_recovers_thin_ring_1px_bridge(self):
        frame = self._debridge_frame(line_w=1, hole=(2, 2, 8, 9))
        reader = hud.MapReader()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_player_debridge_enabled": False}):
            raw, raw_calls = self._blobs(reader, frame)
        self.assertEqual(raw_calls, [])
        self.assertEqual(len(raw), 1)
        self.assertEqual(raw[0]["long"], 24, "raw 桥接后 h=24 必须落带外")
        self.assertFalse(any(reader._in_band(r, b) for r in raw
                             for b in hud.MAP_PLAYER_BANDS.values()))

        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_player_debridge_2x2_first_enabled": True}):
            got, calls = self._blobs(reader, frame)
        self.assertEqual(calls, [(2, 2)], "2x2 命中即返回，不再跑 3x3")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["area"], 84)
        self.assertEqual((got[0]["w"], got[0]["h"]), (12, 13))
        self.assertTrue(reader._in_band(got[0],
                                        hud.MAP_PLAYER_BANDS["fullview"]))

    def test_debridge_d006_off_uses_3x3_only(self):
        frame = self._debridge_frame(line_w=1, hole=(2, 2, 8, 9))
        reader = hud.MapReader()
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_player_debridge_2x2_first_enabled": False}):
            legacy, calls = self._blobs(reader, frame)
        self.assertEqual(calls, [(3, 3)], "D006 关：只允许 3x3 单次旧路径")
        # 3x3 把空心环腐蚀没 → 旧兜底返回 raw（h=24 落带外），2x2 绝不参与。
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0]["long"], 24)
        self.assertFalse(any(reader._in_band(r, b) for r in legacy
                             for b in hud.MAP_PLAYER_BANDS.values()))

    def test_debridge_2px_bridge_falls_through_to_3x3(self):
        frame = self._debridge_frame(line_w=2, hole=(3, 3, 6, 7))
        reader = hud.MapReader()
        # 2x2 切不断 2px 厚桥（仍 12×24 落带外）→ 必须继续试 3x3。
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"map_player_debridge_2x2_first_enabled": True}):
            got, calls = self._blobs(reader, frame)
        self.assertEqual(calls, [(2, 2), (3, 3)])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["area"], 114)
        self.assertEqual((got[0]["w"], got[0]["h"]), (12, 13))
        self.assertTrue(reader._in_band(got[0],
                                        hud.MAP_PLAYER_BANDS["fullview"]))

    # ------------------------------------------------ ③ unknown 视图有界重试
    def _unknown_ctl(self, **cfg):
        base = dict(reader=FakeMapReader(view=None),
                    locate_require_fullview=True,
                    fullview_unknown_max_retries=2,
                    locate_fallback_sec=0.0)
        base.update(cfg)
        return self._ctl(**base)

    @staticmethod
    def _walk(c):
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "room", "kind": "xy", "xy": (100.0, 100.0)}
        c._need_goal = False

    def test_unknown_view_retry_cap_counts_after_two_then_fallback(self):
        c, ctx = self._unknown_ctl()
        act = lambda *a, **kw: True
        for i in range(2):
            self._walk(c)
            c.tick(ctx, 10.0 + i, act)
            self.assertEqual(c._fullview_unknown_retries, i + 1)
            self.assertEqual(c.fail_counts["locate"], 0,
                             "前 N 次只关图重开，不许计定位失败")
            self.assertEqual(c.phase, NAV_OPEN)
        for i in range(2, 5):
            self._walk(c)
            c.tick(ctx, 10.0 + i, act)
            self.assertEqual(c.fail_counts.get("locate"), 0 if i == 4 else i - 1)
        self.assertEqual(c.phase, FALLBACK_COOLDOWN,
                         "第 5 次重开（第 3 次定位失败）必须交 Explore 兜底")
        self.assertEqual(len(c._close_calls), 5)
        self.assertTrue(any("定位失败 #3：view_unknown_loop" in s
                            for s in ctx.logs))

    def test_unknown_view_myloc_keeps_own_flow(self):
        c, ctx = self._unknown_ctl(
            reader=FakeMapReader(view="myloc", center=(1086, 539), area=507))
        act = lambda *a, **kw: True
        for i in range(4):
            self._walk(c)
            c.tick(ctx, 10.0 + i, act)
            self.assertEqual(c._fullview_unknown_retries, 0,
                             "myloc 不走 unknown 计数闸")
            self.assertEqual(c.fail_counts["locate"], 0)
            self.assertEqual(c.phase, NAV_OPEN)

    def test_unknown_view_d006_zero_keeps_unlimited_legacy(self):
        c, ctx = self._unknown_ctl(fullview_unknown_max_retries=0)
        act = lambda *a, **kw: True
        for i in range(6):
            self._walk(c)
            c.tick(ctx, 10.0 + i, act)
            self.assertEqual(c._fullview_unknown_retries, 0)
            self.assertEqual(c.fail_counts["locate"], 0)
            self.assertEqual(c.phase, NAV_OPEN)
        self.assertEqual(len(c._close_calls), 6)

    def test_unknown_view_counter_resets_on_successful_locate(self):
        c, ctx = self._unknown_ctl(reader=FakeMapReader(view="fullview"))
        c._fullview_unknown_retries = 7
        self._walk(c)
        c.tick(ctx, 10.0, lambda *a, **kw: True)
        self.assertEqual(c._fullview_unknown_retries, 0,
                         "成功定位必须断链清零 unknown 重开计数")

    # ------------------------------------------------ ④ 扫视预算新鲜时钟
    def _sweep_ctl(self, *, clock=None, **cfg):
        c, ctx = self._ctl(clock=clock, **self._door_cfg(
            door_sweep_enabled=True, door_sweep_views=2, door_sweep_deg=45.0,
            door_sweep_settle_sec=0.0, door_sweep_settle_after_turn=False,
            door_sweep_budget_sec=12.0, **cfg))
        c.phase = DOOR_OPEN
        c._target = {"id": "room", "kind": "xy", "xy": (300.0, 400.0)}
        c._map_open = False
        c._door_source = "map"
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (250.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_t0 = 0.0
        c._door_next_at = 0.0
        c._door_pressed = False
        c._door_blind_pressed = False
        c._door_swept = False
        c._door_sweep_left = 0
        c._door_face_done = False
        c._door_faced = False
        c._door_face_deg = 0.0
        return c, ctx

    def test_sweep_budget_uses_fresh_clock(self):
        holder = {"t": 100.0}
        c, ctx = self._sweep_ctl(clock=lambda: holder["t"],
                                 door_sweep_clock_fresh_enabled=True)
        holder["t"] = 109.0                 # 同拍同步复核/侧滑已跑 9s
        c.tick(ctx, 100.0, self._rec_act([]), ready={"motion": True})
        self.assertAlmostEqual(c._door_sweep_deadline, 121.0,
                               msg="预算必须从新鲜 109s 起算，不是过期 now=100")
        self.assertIn("预算剩 12.0s", "\n".join(ctx.logs))
        holder["t"] = 120.0
        c.tick(ctx, 110.0, self._rec_act([]), ready={"motion": True})
        self.assertIn("预算剩 1.0s", "\n".join(ctx.logs))

    def test_sweep_budget_d006_off_uses_stale_now(self):
        holder = {"t": 109.0}
        c, ctx = self._sweep_ctl(clock=lambda: holder["t"],
                                 door_sweep_clock_fresh_enabled=False)
        c.tick(ctx, 100.0, self._rec_act([]), ready={"motion": True})
        self.assertAlmostEqual(c._door_sweep_deadline, 112.0,
                               msg="D006 关：旧行为用 tick 入口 now=100 起算")
        holder["t"] = 120.0
        c.tick(ctx, 110.0, self._rec_act([]), ready={"motion": True})
        self.assertIn("预算剩 2.0s", "\n".join(ctx.logs))

    # ------------------------------------------------ ⑤ 逼近前转向面对门
    def _face_ctl(self, nav, **cfg):
        return self._ctl(nav=nav, clock=lambda: 10.0,
                         **self._door_cfg(**cfg))

    def test_face_door_turns_180_then_approaches_with_w(self):
        nav = FakeNavigator()
        nav.walker = VecWalker((-12.0, 0.0), (0.0, -12.0))   # 面朝西
        c, ctx = self._face_ctl(nav)
        self._begin(c, ctx)
        self.assertAlmostEqual(c._door_face_deg, 180.0, places=3)
        self.assertFalse(c._door_faced)

        rec = []
        c.tick(ctx, 10.0, self._rec_act(rec), ready={"motion": True})
        self.assertTrue(c._door_face_done)
        self.assertTrue(c._door_faced)
        self.assertTrue(c._door_swept)
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"],
                         [("turn_deg", 180.0)])
        self.assertIn("全局路线：面向门转向 +180°", rec)
        self.assertIn("门逼近前先面向门转向 +180.0° → 改用 w 正面逼近",
                      "\n".join(ctx.logs))

        rec2 = []
        c.tick(ctx, 11.0, self._rec_act(rec2), ready={"motion": True})
        self.assertTrue(any("逼近门 w" in s for s in rec2), rec2)
        self.assertFalse(any("逼近门 s" in s for s in rec2),
                         "转向后必须正面 w，绝不能再用转向前 vec_w 选 s")

    def test_face_door_already_ahead_no_turn(self):
        nav = FakeNavigator()
        nav.walker = VecWalker((12.0, 0.0), (0.0, -12.0))    # 面朝东=门方向
        c, ctx = self._face_ctl(nav)
        self._begin(c, ctx)
        self.assertLess(abs(c._door_face_deg), 35.0)
        rec = []
        c.tick(ctx, 10.0, self._rec_act(rec), ready={"motion": True})
        self.assertFalse(c._door_face_done)
        self.assertFalse(c._door_faced)
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"], [])
        self.assertTrue(any("逼近门 w" in s for s in rec), rec)

    def test_face_door_prompt_visible_presses_f_without_turning(self):
        nav = FakeNavigator()
        nav.walker = VecWalker((-12.0, 0.0), (0.0, -12.0))
        c, ctx = self._face_ctl(nav)
        ctx._door = {"present": True, "kind": "indoor_shut", "active": False}
        self._begin(c, ctx)
        self.assertAlmostEqual(c._door_face_deg, 180.0, places=3)
        c.tick(ctx, 10.0, self._rec_act([]), ready={"motion": True})
        self.assertIn(("key_tap", "f"), ctx.inp.events)
        self.assertTrue(c._door_pressed)
        self.assertFalse(c._door_face_done)
        self.assertFalse(c._door_faced)
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"], [])

    def test_face_door_d006_off_keeps_legacy_s_approach(self):
        nav = FakeNavigator()
        nav.walker = VecWalker((-12.0, 0.0), (0.0, -12.0))
        c, ctx = self._face_ctl(nav, door_face_before_approach_enabled=False)
        self._begin(c, ctx)
        self.assertEqual(c._door_face_deg, 0.0)
        rec = []
        c.tick(ctx, 10.0, self._rec_act(rec), ready={"motion": True})
        self.assertFalse(c._door_face_done)
        self.assertFalse(c._door_faced)
        self.assertEqual([e for e in ctx.motion.events if e[0] == "turn_deg"], [])
        self.assertTrue(any("逼近门 s" in s for s in rec), rec)


class FixB35NavSpeedupTests(unittest.TestCase):
    """2026-12-07 b35 实战寻路速度优化包：持续按住、消除远距0.28s碎步、室外返程去Z字/净西移、退避清零。"""

    def _ctl(self, **ov):
        aligner = FakeAligner(obs={"ok": True, "x": 300.0, "y": 400.0, "scale": 1.0,
                                   "score": 0.9, "mode": "global"})
        nav = FakeNavigator()
        nav.waypoints = [(340.0, 400.0), (420.0, 400.0)]
        nav.goal_xy = (420.0, 400.0)
        nav.wp_idx = 0
        cfg = dict(
            enabled=True, open_wait_sec=0.0, fullview_wait_sec=0.0,
            view_retry_gap_sec=0.0, settle_sec=0.0, step_sec=1.05,
            step_min_sec=0.28, step_slowdown_px=48.0, straight_step_sec=1.35,
            straight_step_min_dist_px=75.0, adaptive_step_enabled=True,
            adaptive_step_straight_lookahead_enabled=True,
            adaptive_step_turn_deg=28.0, live_snap_enabled=False,
            door_scan_enabled=False, map_chest_intercept=False,
            fullview_refresh_guard_enabled=False, locate_require_fullview=False,
            outdoor_run_reassert_enabled=False,
        )
        cfg.update(ov)
        c = GlobalRouteController(
            cfg=cfg, graph=FakeGraph(), aligner=aligner,
            map_reader=FakeMapReader(found=True, center=(1270, 508), player_on=True),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
        )
        return c, FakeCtx(), nav, aligner

    def test_hold_keys_release_false_keeps_holding_and_stops_on_exception(self):
        ctx = FakeCtx()
        _hold_keys(ctx, ["w"], 0.0, release=False)
        self.assertIn(("move", 1, 0, False), ctx.motion.events)
        self.assertNotIn(("stop",), ctx.motion.events)

        ctx2 = FakeCtx()
        orig_move = ctx2.motion.move

        def boom(*a, **k):
            orig_move(*a, **k)
            raise RuntimeError("injected")

        ctx2.motion.move = boom
        with self.assertRaises(RuntimeError):
            _hold_keys(ctx2, ["w"], 0.0, release=False)
        self.assertIn(("stop",), ctx2.motion.events, "异常时即使 release=False 也必松键")

    def test_nav_walk_continuous_holds_far_and_releases_near_or_exit(self):
        c, ctx, nav, _al = self._ctl(
            nav_walk_continuous_enabled=True,
            nav_walk_continuous_slice_sec=0.50,
            nav_walk_continuous_near_goal_px=42.0,
        )
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "green1_chest_sw", "kind": "node", "xy": None}
        c._need_goal = False
        nav.results = [
            {"status": "moving", "keys": ["w"], "reason": "nav"},
            {"status": "moving", "keys": ["w"], "reason": "nav"},
            {"status": "arrived", "keys": [], "reason": "goal_within_arrive"},
        ]
        calls = []

        def act(_ctx, label, ready, fn=None, *a, **kw):
            calls.append((label, fn, a, kw))
            return True

        # 第 1 拍：dist=120 > 42 → 持续按住 release=False 且 dur 切片到 0.50s
        c.tick(ctx, 10.0, act, ready={"motion": True})
        self.assertTrue(c._nav_holding)
        self.assertEqual(calls[-1][3].get("release"), False)
        self.assertAlmostEqual(calls[-1][2][2], 0.50)
        self.assertIn("（持续）", calls[-1][0])

        # 第 2 拍：移到距终点 30px <= 42px → 先松键再退回精确停走脉冲
        c._aligner.obs["x"] = 390.0
        c.tick(ctx, 10.6, act, ready={"motion": True})
        self.assertIn(("stop",), ctx.motion.events)
        self.assertFalse(c._nav_holding)
        self.assertEqual(calls[-1][3], {})

        # 再次持续后 on_state_exit 与 _close_map 必须幂等松键
        c._nav_holding = True
        ctx.motion.events.clear()
        c.on_state_exit(ctx)
        self.assertFalse(c._nav_holding)
        self.assertIn(("stop",), ctx.motion.events)

    def test_nav_walk_continuous_d006_off_and_observe_motion_dt(self):
        c_off, ctx_off, nav_off, _ = self._ctl(nav_walk_continuous_enabled=False)
        c_off.phase = NAV_WALK
        c_off._map_open = True
        c_off._target = {"id": "green1_chest_sw", "kind": "node", "xy": None}
        c_off._need_goal = False
        nav_off.results = [{"status": "moving", "keys": ["w"], "reason": "nav"}]
        calls = []
        c_off.tick(ctx_off, 10.0, lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((lbl, kw)), True)[1],
                   ready={"motion": True})
        self.assertFalse(c_off._nav_holding)
        self.assertEqual(calls[-1][1], {})
        self.assertNotIn("（持续）", calls[-1][0])

        # 持续按住时 _observe_motion 按 max(hold, dt) 计真实速度，避免 0.50s 切片虚高
        c, ctx, _nav, _ = self._ctl(move_state_use_hold_sec=True)
        c._nav_holding = True
        c._prev_obs_xy, c._prev_obs_at = (300.0, 400.0), 10.0
        c._last_nav_hold_sec = 0.50
        # 1.0s 真实间隔移动 22px → 22px/s (奔跑)，若错除 0.50s 会变 44px/s
        c._observe_motion(ctx, {"x": 322.0, "y": 400.0}, 11.0)
        self.assertEqual(c._move_state, "run")
        self.assertAlmostEqual(c._run_speeds[-1], 22.0, places=1)

    def test_adaptive_step_stub_exempt_and_mid_min_floor_and_d006(self):
        class _LosGraph:
            def __init__(self, ok=True):
                self.ok = ok

            def line_of_sight(self, _a, _b, min_clearance_px=0.0):
                return self.ok

        c, _ctx, nav, _ = self._ctl(
            adaptive_step_lead_stub_px=20.0,
            adaptive_step_mid_min_sec=0.50,
        )
        nav.graph = _LosGraph(True)
        # 玩家在 (100, 108)，距 wp0=(108, 100) 仅 11.3px 但横向偏 8px（stub 偏角 -45° > 28°）
        # 后续 wp1=(150, 100), wp2=(200, 100) 是笔直东向直道，开启 stub 豁免后应直走 1.35s
        c._last_obs = {"ok": True, "x": 100.0, "y": 108.0}
        nav.waypoints = [(108.0, 100.0), (150.0, 100.0), (200.0, 100.0)]
        nav.goal_xy = (200.0, 100.0)
        nav.wp_idx = 0
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "moving"}), 1.35, places=3)

        # 远距拐角（LOS 不通）非末路点：保底 0.50s，不再跌成 0.28s 碎步
        nav.graph = _LosGraph(False)
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "moving"}), 0.50, places=3)

        # 近终点（dist_goal=11.3 <= 48px）：仍缩到精细 0.28s
        nav.waypoints = [(108.0, 100.0)]
        nav.goal_xy = (108.0, 100.0)
        self.assertAlmostEqual(c._adaptive_step_sec({"status": "moving"}), 0.28, places=3)

        # D006 关掉 stub 与 mid_min → 恢复旧行为（偏心 45° 被 break 且跌回 0.28s）
        c_off, _, nav_off, _ = self._ctl(
            adaptive_step_lead_stub_px=0.0,
            adaptive_step_mid_min_sec=0.0,
        )
        nav_off.graph = _LosGraph(True)
        c_off._last_obs = {"ok": True, "x": 100.0, "y": 108.0}
        nav_off.waypoints = [(108.0, 100.0), (150.0, 100.0), (200.0, 100.0)]
        nav_off.goal_xy = (200.0, 100.0)
        nav_off.wp_idx = 0
        self.assertAlmostEqual(c_off._adaptive_step_sec({"status": "moving"}), 0.28, places=3)

    def test_outdoor_return_net_x_antizigzag_and_continuous_and_d006(self):
        reader = FakeMapReader(found=True, center=(1337, 540), player_on=True)
        c, ctx, _, _ = self._ctl(
            exit_outdoor_net_x_progress_enabled=True,
            exit_outdoor_dy_dead_px=18.0,
            exit_outdoor_continuous_enabled=True,
        )
        c._map_reader = reader
        c._landmark_reader = FakeLandmarkReader(found=False)
        c._begin_exit_outdoor_walk(100.0, {"center": (1337.0, 540.0)})
        c.phase = EXIT_OUTDOOR_WALK
        c._exit_calib_stage = 3
        c._exit_walker.set_vectors((-31.0, 0.0), (0.0, -25.0))
        # 模拟前期 Z 字虚增欧氏 traveled=500px，但实际仅净西移 137px（在 x=1200, y=527，|dy|=13 <= 18）
        c._exit_outdoor_traveled = 500.0
        reader.center = (1200.0, 527.0)
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((lbl, list(a[1]), float(a[2]), kw)), True)[1]
        c._tick_exit_outdoor_walk(ctx, 101.0, act, {"motion": True}, None)
        # 必须忽略 13px 横向小偏差纯按 ["w"] 走 1.2s（持续按住），不被虚增 traveled 压成 0.6s
        self.assertEqual(calls[-1][1], ["w"])
        self.assertAlmostEqual(calls[-1][2], 1.2)
        self.assertEqual(calls[-1][3].get("release"), False)
        self.assertTrue(c._nav_holding)

        # 横向偏离 22px > 18px → 切 0.6s 精细斜步并先松掉持续键
        reader.center = (1150.0, 518.0)
        c._tick_exit_outdoor_walk(ctx, 102.0, act, {"motion": True}, None)
        self.assertIn(("stop",), ctx.motion.events)
        self.assertAlmostEqual(calls[-1][2], 0.6)
        self.assertFalse(c._nav_holding)
        self.assertEqual(calls[-1][3], {})

        # D006 全关：同条件 traveled=500 >= 610-180(430) 恢复旧 0.6s 降速与斜键
        c_off, ctx_off, _, _ = self._ctl(
            exit_outdoor_net_x_progress_enabled=False,
            exit_outdoor_dy_dead_px=0.0,
            exit_outdoor_continuous_enabled=False,
        )
        c_off._map_reader = FakeMapReader(found=True, center=(1200.0, 527.0), player_on=True)
        c_off._landmark_reader = FakeLandmarkReader(found=False)
        c_off._begin_exit_outdoor_walk(100.0, {"center": (1337.0, 540.0)})
        c_off.phase = EXIT_OUTDOOR_WALK
        c_off._exit_calib_stage = 3
        c_off._exit_walker.set_vectors((-31.0, 0.0), (0.0, -25.0))
        c_off._exit_outdoor_traveled = 500.0
        calls_off = []
        act_off = lambda _c, lbl, _r, fn=None, *a, **kw: (calls_off.append((lbl, list(a[1]), float(a[2]), kw)), True)[1]
        c_off._tick_exit_outdoor_walk(ctx_off, 101.0, act_off, {"motion": True}, None)
        self.assertAlmostEqual(calls_off[-1][2], 0.6)
        self.assertEqual(calls_off[-1][3], {})

    def test_approx_prior_count_resets_on_fallback_cooldown_and_d006(self):
        c, _ctx, _, _ = self._ctl(approx_prior_reset_on_cooldown_enabled=True)
        c._approx_prior_count = 5
        c.fail_counts["locate"] = 3
        c._after_locate_failure(100.0, "align:approx_prior_limit")
        self.assertEqual(c.phase, FALLBACK_COOLDOWN)
        self.assertEqual(c._approx_prior_count, 0)

        c_off, _, _, _ = self._ctl(approx_prior_reset_on_cooldown_enabled=False)
        c_off._approx_prior_count = 5
        c_off.fail_counts["locate"] = 3
        c_off._after_locate_failure(100.0, "align:approx_prior_limit")
        self.assertEqual(c_off._approx_prior_count, 5, "D006 False 保留旧不清零行为")


class FixB36JumpChestNativeOutdoorTests(unittest.TestCase):
    """b36 五项实战升级（低矮障碍跳跃/门前家具跳跃/贴脸紫箱脚印/0.22s切片/室外图标与补步）+ D006 回退。"""

    def _ctl(self, **overrides):
        cfg = dict(config.GLOBAL_ROUTE)
        cfg.update(
            enabled=True, fullview_wait_sec=0.0,
            nav_open_settle_sec=0.0, nav_open_timeout_sec=10.0,
            step_sec=0.95, step_min_sec=0.28,
            room_loop_enabled=False,
            locate_require_fullview=False,
            fullview_refresh_guard_enabled=False,
            door_scan_enabled=False,
            map_chest_intercept=False,
        )
        cfg.update(overrides)
        align = FakeAligner(obs={"ok": True, "x": 400.0, "y": 200.0, "scale": 1.0,
                                 "score": 0.9, "mode": "global",
                                 "player_screen": (960.0, 540.0)})
        nav = FakeNavigator()
        nav.walker = types.SimpleNamespace(vec_w=(14.0, 0.0), vec_d=(0.0, 14.0))
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=cfg, graph=FakeGraph(), aligner=align,
            map_reader=FakeMapReader(found=True, center=(960.0, 540.0), player_on=True),
            q_reader=FakeQ(), navigator=nav,
            open_map_fn=lambda _c, _a: True,
            close_map_fn=lambda _c, _a: True,
        )
        return c, ctx, nav, align

    def test_jump_move_keys_holds_direction_taps_space_and_always_stops(self):
        from core.global_route import _jump_move_keys
        ctx = FakeCtx()
        _jump_move_keys(ctx, ["w", "d"], 0.01)
        self.assertIn(("move", 1, 1, False), ctx.motion.events)
        self.assertIn(("stop",), ctx.motion.events)
        self.assertTrue(any(e[0] == "key_tap" and e[1] == "space" for e in ctx.inp.events), ctx.inp.events)

    def test_stuck_3d_low_obstacle_jumps_along_route_until_cleared_and_d006(self):
        import cv2, numpy as np
        from core.global_route import _jump_move_keys
        c, ctx, _, _ = self._ctl(stuck_jump_escape_enabled=True, stuck_jump_max_attempts=3, stuck_jump_hold_sec=0.01)
        c._map_open = True
        c._target = {"id": "green2_pass", "kind": "xy", "xy": (450.0, 200.0)}
        obs = {"ok": True, "x": 400.0, "y": 200.0, "scale": 1.0, "player_screen": (960.0, 540.0)}
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((lbl, fn, a)), fn(*a, **kw) if (fn and fn is not _hold_keys and fn is not _jump_move_keys) else None, True)[2]
        self.assertTrue(c._begin_stuck_3d_escape(ctx, 100.0, obs, act, {"motion": True}, 1.0, 0.0, "replan_level"))
        # 注入前两帧仍见低矮障碍、第三帧越过后障碍消失 + 光流有效平移
        low_seq = iter([
            {"valid": True, "is_low_obstacle": True, "lower_blocked": 0.72, "upper_open": 0.65},
            {"valid": True, "is_low_obstacle": True, "lower_blocked": 0.60, "upper_open": 0.65},
            {"valid": True, "is_low_obstacle": False, "lower_blocked": 0.10, "upper_open": 0.80},
        ])
        c._low_obstacle_fn = lambda _f: next(low_seq)
        f1 = np.zeros((180, 320, 3), dtype=np.uint8)
        cv2.rectangle(f1, (30, 30), (120, 120), (200, 200, 200), -1)
        f2 = np.roll(f1, 10, axis=1)
        ctx.frame = f1
        with mock.patch("core.global_route.measure_step_motion", return_value={"valid": True, "moved": True}):
            c._tick_stuck_3d_escape(ctx, 101.0, act, {"motion": True}, None)
            self.assertEqual(c.phase, STUCK_3D_ESCAPE, "跳后仍见低矮障碍应续跳直到跳出")
            ctx.frame = f2
            c._tick_stuck_3d_escape(ctx, 102.0, act, {"motion": True}, None)
        self.assertEqual(c.phase, NAV_OPEN, "低矮障碍消失后必须立即收尾回 NAV_OPEN")
        jumps = [x for x in calls if x[1] is _jump_move_keys]
        self.assertEqual(len(jumps), 2)

        # D006 False：即便前方为低矮障碍也不发跳跃，保持旧 orient→step
        c_off, ctx_off, _, _ = self._ctl(stuck_jump_escape_enabled=False)
        c_off._map_open = True
        c_off._target = {"id": "green2_pass", "kind": "xy", "xy": (450.0, 200.0)}
        calls_off = []
        act_off = lambda _c, lbl, _r, fn=None, *a, **kw: (calls_off.append((lbl, fn)), True)[1]
        c_off._begin_stuck_3d_escape(ctx_off, 100.0, obs, act_off, {"motion": True}, 1.0, 0.0, "replan_level")
        c_off._low_obstacle_fn = lambda _f: {"valid": True, "is_low_obstacle": True, "lower_blocked": 0.8, "upper_open": 0.8}
        c_off._tick_stuck_3d_escape(ctx_off, 101.0, act_off, {"motion": True}, None)
        self.assertEqual((c_off._stuck_3d_state or {}).get("stage"), "step")
        self.assertFalse(any(x[1] is _jump_move_keys for x in calls_off))

    def test_door_low_obstacle_jump_breaks_green1_furniture_deadlock_and_d006(self):
        from core.global_route import _jump_move_keys
        c, ctx, _, align = self._ctl(door_stuck_jump_enabled=True, stuck_jump_hold_sec=0.01)
        c._door_target_canvas = (453.4, 254.2)
        c._door_faced = True
        c._door_jump_tried = False
        c._low_obstacle_fn = lambda _f: {"valid": True, "is_low_obstacle": True, "lower_blocked": 0.7, "upper_open": 0.7}
        align.obs = {"ok": True, "x": 448.0, "y": 266.0, "scale": 1.0, "score": 0.9, "mode": "global"}
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((lbl, fn, a)), True)[1]
        ok = c._door_low_obstacle_jump(ctx, act, 100.0, {"motion": True}, (443.1, 277.1))
        self.assertTrue(ok, "门前低矮障碍跳跃距门 24.3→13.0px 应判脱困继续逼近")
        self.assertTrue(any(x[1] is _jump_move_keys for x in calls))
        self.assertEqual(c._door_stage, "approach")

        c_off, ctx_off, _, _ = self._ctl(door_stuck_jump_enabled=False)
        c_off._door_target_canvas = (453.4, 254.2)
        c_off._low_obstacle_fn = lambda _f: {"valid": True, "is_low_obstacle": True}
        self.assertFalse(c_off._door_low_obstacle_jump(ctx_off, act, 100.0, {"motion": True}, (443.1, 277.1)))

    def test_q_empty_near_map_chest_triggers_chest_native_footprint_nav_and_d006(self):
        c, ctx, _, align = self._ctl(
            chest_q_fail_native_nav_enabled=True,
            chest_native_nav_enabled=True,
            chest_native_footprint_enabled=True,
            chest_native_pitch_down_deg=26.0,
        )
        ctx.motion.pitch_deg = lambda deg: ctx.motion.events.append(("pitch_deg", deg))
        c._target = {"id": "map_chest_10", "kind": "chest", "xy": (328.0, 352.0), "screen_xy": (1110.0, 595.0)}
        c._map_open = False
        c._complete_target(100.0, looted=False)
        self.assertTrue(c._chest_q_fail_native_pending)
        self.assertEqual(c.phase, NAV_OPEN)

        # 重开图定位后立即点击地图紫箱图标 + 关图 + 低头俯视进入 CHEST_NATIVE
        c._map_open = True
        c.phase = NAV_WALK
        align.obs = {"ok": True, "x": 324.0, "y": 348.0, "scale": 1.0,
                     "score": 0.9, "mode": "global", "player_screen": (1106.0, 591.0)}
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((lbl, fn, a)), fn(*a, **kw) if fn else None, True)[2]
        c.tick(ctx, 101.0, act, {"motion": True, "nav_map": True})
        self.assertEqual(c.phase, CHEST_NATIVE)
        self.assertFalse(c._chest_q_fail_native_pending)
        self.assertTrue(any("点击宝箱原生导航" in x[0] for x in calls), calls)
        self.assertIn(("pitch_deg", 26.0), ctx.motion.events)

        # D006 False：Q 空扫重试走旧 NAV_WALK，不设 pending
        c_off, _, _, _ = self._ctl(chest_q_fail_native_nav_enabled=False, chest_native_nav_enabled=True)
        c_off._target = {"id": "map_chest_10", "kind": "chest", "xy": (328.0, 352.0), "screen_xy": (1110.0, 595.0)}
        c_off._map_open = False
        c_off._complete_target(100.0, looted=False)
        self.assertFalse(c_off._chest_q_fail_native_pending)

    def test_nav_walk_continuous_straight_single_key_uses_030_and_diagonal_keeps_022(self):
        """b38：纯单键远距直道用 0.30s 切片，斜向/换向仍用 0.22s。"""
        c, ctx, nav, align = self._ctl(
            nav_walk_continuous_enabled=True,
            nav_walk_continuous_slice_sec=0.22,
            nav_walk_continuous_straight_slice_sec=0.30,
            nav_walk_continuous_near_goal_px=42.0,
        )
        c.phase = NAV_WALK
        c._map_open = True
        c._need_goal = False
        c._target = {"id": "g1", "kind": "xy", "xy": (600.0, 200.0)}
        nav.waypoints = [(400.0, 200.0), (500.0, 200.0), (600.0, 200.0)]
        nav.goal_xy = (600.0, 200.0)
        align.obs = {"ok": True, "x": 400.0, "y": 200.0, "scale": 1.0,
                     "score": 0.9, "mode": "global"}
        nav.results = [{"status": "moving", "keys": ["w"], "reason": "ok"}]
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((float(a[2]), kw)), True)[1]
        c.tick(ctx, 100.0, act, {"motion": True, "nav_map": True})
        self.assertAlmostEqual(calls[-1][0], 0.30, msg="单键远距直道应放宽到 0.30s")

        # 斜向 W+D（换向）仍按 0.22s，避免 b36 已消掉的走廊 S 弯回归。
        nav.results = [{"status": "moving", "keys": ["w", "d"], "reason": "ok"}]
        c.tick(ctx, 100.5, act, {"motion": True, "nav_map": True})
        self.assertAlmostEqual(calls[-1][0], 0.22, msg="斜向/换向必须保持 0.22s")

    def test_nav_walk_continuous_slice_default_022_and_crisp_cap(self):
        self.assertAlmostEqual(float(config.GLOBAL_ROUTE["nav_walk_continuous_slice_sec"]), 0.22)
        self.assertAlmostEqual(
            float(config.GLOBAL_ROUTE["nav_walk_continuous_straight_slice_sec"]), 0.30)
        c, ctx, nav, align = self._ctl(
            nav_walk_continuous_enabled=True,
            nav_walk_continuous_straight_slice_sec=0.0,
            nav_walk_continuous_near_goal_px=42.0)
        self.assertAlmostEqual(c.nav_walk_continuous_slice_sec, 0.22)
        c._map_open = True
        c.phase = NAV_WALK
        c._need_goal = False
        c._target = {"id": "g1", "kind": "xy", "xy": (600.0, 200.0)}
        nav.waypoints = [(400.0, 200.0), (500.0, 200.0), (600.0, 200.0)]
        nav.goal_xy = (600.0, 200.0)
        nav.results = [{"status": "moving", "keys": ["w"], "reason": "ok"}]
        align.obs = {"ok": True, "x": 400.0, "y": 200.0, "scale": 1.0, "score": 0.9, "mode": "global"}
        calls = []
        act = lambda _c, lbl, _r, fn=None, *a, **kw: (calls.append((float(a[2]), kw)), True)[1]
        c.tick(ctx, 100.0, act, {"motion": True, "nav_map": True})
        self.assertAlmostEqual(calls[-1][0], 0.22)
        self.assertEqual(calls[-1][1].get("release"), False)

    def test_outdoor_confirm_icon_check_toggles_walk_and_skips_running(self):
        # 走路图标（running=False）：开室外图前即在关图态切奔跑，避免开图吞右键
        c_walk, ctx_w, _, _ = self._ctl(outdoor_run_icon_check_enabled=True, outdoor_run_reassert_enabled=True)
        c_walk._run_icon_reader = types.SimpleNamespace(read=lambda _f: {"present": True, "running": False})
        c_walk.phase = EXIT_OUTDOOR_CONFIRM
        c_walk._map_open = False
        c_walk._exit_confirm_t0 = 100.0
        toggles_w = []
        act_w = lambda _c, lbl, _r, fn=None, *a, **kw: (toggles_w.append(lbl), True)[1]
        c_walk._tick_exit_outdoor_confirm(ctx_w, 101.0, act_w, {"motion": True, "nav_map": True}, None)
        self.assertTrue(any("室外返程重断言奔跑态" in s for s in toggles_w), toggles_w)
        self.assertTrue(c_walk._outdoor_run_reasserted)

        # 奔跑图标（running=True）：标记已奔跑并拦截后续盲点右键
        c_run, ctx_r, _, _ = self._ctl(outdoor_run_icon_check_enabled=True, outdoor_run_reassert_enabled=True)
        c_run._run_icon_reader = types.SimpleNamespace(read=lambda _f: {"present": True, "running": True})
        c_run.phase = EXIT_OUTDOOR_CONFIRM
        c_run._map_open = False
        c_run._exit_confirm_t0 = 100.0
        toggles_r = []
        act_r = lambda _c, lbl, _r, fn=None, *a, **kw: (toggles_r.append(lbl), True)[1]
        c_run._tick_exit_outdoor_confirm(ctx_r, 101.0, act_r, {"motion": True, "nav_map": True}, None)
        self.assertTrue(c_run._outdoor_run_verified_running)
        self.assertFalse(c_run._maybe_reassert_outdoor_run(ctx_r, 102.0, act_r, {"motion": True}))
        self.assertFalse(any("室外返程重断言奔跑态" in s for s in toggles_r), toggles_r)

    def test_outdoor_extra_max_steps_prevents_early_map_close_and_d006(self):
        # 无地标且玩家圆点仍在时，第 7 步在 extra_max=14 下不得提前关图；D006=6 时第 7 步关图
        for extra_cap, expect_close in ((14, False), (6, True)):
            c, ctx, _, _ = self._ctl(
                exit_outdoor_extra_max_steps=extra_cap,
                exit_outdoor_net_x_progress_enabled=True,
                outdoor_run_reassert_enabled=False,
            )
            c._map_reader = FakeMapReader(found=True, center=(680.0, 538.0), player_on=True)
            c._landmark_reader = FakeLandmarkReader(found=False)
            c._begin_exit_outdoor_walk(100.0, {"center": (1368.0, 540.0)})
            c.phase = EXIT_OUTDOOR_WALK
            c._map_open = True
            c._exit_calib_stage = 3
            c._exit_walker.set_vectors((-15.0, 0.0), (0.0, -15.0))
            c._exit_outdoor_extra = 6
            act = lambda _c, lbl, _r, fn=None, *a, **kw: True
            c._tick_exit_outdoor_walk(ctx, 101.0, act, {"motion": True}, None)
            if expect_close:
                self.assertEqual(c.phase, EXIT_SUBMIT_WAIT)
            else:
                self.assertEqual(c.phase, EXIT_OUTDOOR_WALK)


class _TreeBlockAct:
    """b47：圣诞树挡路仿真 Actor（屏幕坐标）。

    实测：从 (1368,540) 向西按 w 走到 x=1189 后，被圣诞树 + 礼物堆挡住不动；
    其它方向照常按实测向量平移（vec_w=(-25,0) / vec_d=(-5,-26)）。
    """

    VEC = {"w": (-25.0, 0.0), "s": (25.0, 0.0), "d": (-5.0, -26.0), "a": (5.0, 26.0)}

    def __init__(self, reader, hide_below_x=None):
        self.reader = reader
        self.hide_below_x = hide_below_x
        self.labels = []

    def __call__(self, ctx, label, ready, fn=None, *args, **kwargs):
        self.labels.append(label)
        if fn is _hold_keys:
            keys, dur = list(args[1]), float(args[2])
            k = dur / 0.6
            dx = sum(self.VEC.get(x, (0.0, 0.0))[0] for x in keys) * k
            dy = sum(self.VEC.get(x, (0.0, 0.0))[1] for x in keys) * k
            x, y = self.reader.center
            nx, ny = x + dx, y + dy
            # 树墙：试图从中线（y∈[450,600]）横穿 x=1189 的向西步被挡（其它方向能走）
            if (dx < -1.0 and abs(dy) < 10.0 and x >= 1189.0 and nx < 1189.0
                    and 450.0 <= ny <= 600.0):
                nx, ny = x, y
            self.reader.center = (nx, ny)
            if self.hide_below_x is not None and nx <= self.hide_below_x:
                self.reader.player_on = False
        elif fn is not None:
            fn(*args, **kwargs)
        return True


class B47OutdoorDetourTests(unittest.TestCase):
    """2026-12-20 b47：室外返程无地标屏幕坐标「圣诞树卡死 → 直角三角形绕行」+ D006。

    真机证据：journal_20261220_184330.log 18:53:25~18:54:55 —— 出楼后屏幕 x 1368→1189，
    w 62 拍零位移，90s 超时 → Submit 等待超时 → 回 EXIT_OUTDOOR_WALK 死循环。
    """

    def _ctl(self, **over):
        cfg = dict(
            enabled=True, open_wait_sec=0.0, fullview_wait_sec=0.0,
            view_retry_gap_sec=0.0, settle_sec=0.0, step_sec=1.05,
            step_min_sec=0.28, live_snap_enabled=False,
            door_scan_enabled=False, map_chest_intercept=False,
            fullview_refresh_guard_enabled=False, locate_require_fullview=False,
            outdoor_run_reassert_enabled=False,
            exit_outdoor_max_steps=80, exit_outdoor_max_sec=90.0,
            exit_outdoor_step_sec=1.2, exit_outdoor_near_step_sec=0.6,
            exit_outdoor_dy_dead_px=18.0,
            exit_outdoor_continuous_enabled=True,
            exit_outdoor_net_x_progress_enabled=True,
            exit_outdoor_detour_enabled=True,
            exit_outdoor_detour_stuck_n=2,
            exit_outdoor_detour_lift_px=170.0,
            exit_outdoor_detour_span_px=280.0,
            exit_outdoor_detour_tol_px=20.0,
            exit_outdoor_detour_max_ticks=36,
            exit_outdoor_detour_step_sec=0.6,
            exit_outdoor_detour_bypass_px=120.0,
            exit_outdoor_detour_min_y=230.0,
        )
        cfg.update(over)
        ctx = FakeCtx()
        c = GlobalRouteController(
            cfg=cfg, graph=FakeGraph(), aligner=FakeAligner(),
            map_reader=FakeMapReader(found=True, center=(1368.0, 540.0), player_on=True),
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            landmark_reader=FakeLandmarkReader(found=False),
            panel_reader=FakePanelReader(False),
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx

    def _arm(self, c, center=(1189.0, 525.0), start=(1368.0, 540.0)):
        c._begin_exit_outdoor_walk(100.0, {"center": start})
        c.phase = EXIT_OUTDOOR_WALK
        c._map_open = True
        c._exit_calib_stage = 3
        c._exit_walker.set_vectors((-25.0, 0.0), (-5.0, -26.0))
        c._map_reader.center = center
        c._map_reader.player_on = True

    def test_detour_state_machine_lift_cross_drop_then_resume(self):
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        self.assertIsNone(c._od_detour_update((1189.0, 525.0)))
        self.assertIsNone(c._od_detour_update((1189.0, 525.0)))
        r = c._od_detour_update((1189.0, 525.0))     # stuck=2 → 触发绕行
        self.assertIsNotNone(r)
        dx, dy, tag = r
        self.assertEqual((dx, dy), (0.0, -170.0), "先向上抬升 170px（屏幕 y 减小）")
        self.assertIn("抬升", tag)
        self.assertEqual(c._od_detour_state, "lift")
        # 抬到 355 → 转「横穿」：dx=-30 向西
        dx, dy, tag = c._od_detour_update((1189.0, 355.0))
        self.assertEqual((dx, dy), (-30.0, 0.0))
        self.assertIn("横穿", tag)
        # 还在横穿
        dx, dy, tag = c._od_detour_update((1100.0, 355.0))
        self.assertEqual((dx, dy), (-30.0, 0.0))
        dx, dy, tag = c._od_detour_update((959.0, 355.0))
        self.assertEqual((dx, dy), (-30.0, 0.0), "280px 跨度：959 仍在横穿（目标 1189-280=909）")
        # 越过 1189-280=909 → 转「回落」到 start_y=540
        dx, dy, tag = c._od_detour_update((909.0, 355.0))
        self.assertEqual(dx, -30.0)
        self.assertAlmostEqual(dy, 185.0, places=1)
        self.assertIn("回落", tag)
        # 落到中线 → 结束绕行，交还直走逻辑
        self.assertIsNone(c._od_detour_update((909.0, 540.0)))
        self.assertEqual(c._od_detour_state, "")

    def test_detour_drop_blocked_keeps_crossing_west(self):
        """回落时又撞到树西缘（实测 x≈959 处 y≈486 仍被占）→ 继续向西 80px 再回落。"""
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发 lift
        c._od_detour_update((1189.0, 355.0))          # → cross
        c._od_detour_update((909.0, 355.0))           # → drop
        dx, dy, tag = c._od_detour_update((909.0, 490.0))   # 下落到 490 被挡（位移 135 不算 stall）
        self.assertIn("回落", tag)
        c._od_detour_update((909.0, 490.0))           # stall=1
        r = c._od_detour_update((909.0, 490.0))       # stall=2 → 继续横穿
        self.assertIsNotNone(r)
        dx, dy, tag = r
        self.assertEqual((dx, dy), (-30.0, 0.0))
        self.assertIn("横穿", tag)
        self.assertEqual(c._od_detour_state, "cross")
        self.assertAlmostEqual(c._od_detour_goal_x, 829.0, places=1)
        self.assertTrue(any("回落被挡" in s for s in ctx.logs), ctx.logs)
        # 横穿到 829 → 再回落、落地结束
        dx, dy, tag = c._od_detour_update((829.0, 490.0))
        self.assertIn("回落", tag)
        self.assertIsNone(c._od_detour_update((829.0, 540.0)))
        self.assertEqual(c._od_detour_state, "")

    def test_detour_lift_blocked_flips_direction_once_then_gives_up(self):
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发 lift（向上）
        c._od_detour_update((1189.0, 525.0))          # 不动 stall=1
        r = c._od_detour_update((1189.0, 525.0))      # stall=2 → 翻向下
        self.assertIsNotNone(r)
        dx, dy, tag = r
        self.assertEqual(dx, 0.0)
        self.assertAlmostEqual(dy, 170.0, places=1, msg="翻向后改为向下抬升到 695")
        self.assertEqual(c._od_detour_flips, 1)
        self.assertIn("抬升", tag)
        c._od_detour_update((1189.0, 525.0))
        r2 = c._od_detour_update((1189.0, 525.0))     # 两向都被挡 → 放弃绕行
        self.assertIsNone(r2)
        self.assertEqual(c._od_detour_state, "")
        self.assertTrue(any("两向都被挡" in s for s in ctx.logs), ctx.logs)

    def test_detour_cross_blocked_lifts_more(self):
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发
        c._od_detour_update((1189.0, 355.0))          # → cross
        c._od_detour_update((1100.0, 355.0))          # 横穿中
        c._od_detour_update((1100.0, 355.0))          # 不动 stall=1
        r = c._od_detour_update((1100.0, 355.0))      # stall=2 → 继续抬升 80px
        self.assertIsNotNone(r)
        dx, dy, tag = r
        self.assertEqual(dx, 0.0)
        self.assertAlmostEqual(dy, -80.0, places=1)
        self.assertAlmostEqual(c._od_detour_goal_y, 275.0, places=1)
        self.assertEqual(c._od_detour_state, "lift")

    def test_detour_cross_blocked_after_bypass_drops_directly(self):
        """b48：横穿被挡且已西移 ≥ bypass_px（撞左墙，树已绕过）→ 直接回落，不再往上抬。

        第 3 局真机（journal_20261220_192121.log 19:47:57~19:48:15）：横穿被挡在 x≈1006 后
        仍「继续抬升 80px」→ y≈194 → 再抬到 y≈160（地图上沿把玩家圆点裁掉 → 读不到 player）。
        """
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发 lift
        c._od_detour_update((1189.0, 355.0))          # → cross
        c._od_detour_update((1100.0, 355.0))          # 横穿中
        c._od_detour_update((1000.0, 355.0))          # 横穿中（已西移 189px）
        c._od_detour_update((1000.0, 355.0))          # stall=1
        r = c._od_detour_update((1000.0, 355.0))      # stall=2 → 直接回落
        self.assertIsNotNone(r)
        dx, dy, tag = r
        self.assertEqual(dx, -30.0)
        self.assertAlmostEqual(dy, 185.0, places=1)   # 540 - 355
        self.assertIn("回落", tag)
        self.assertEqual(c._od_detour_state, "drop")
        self.assertTrue(any("直接回落" in s for s in ctx.logs), ctx.logs)
        # 回落到位 → 结束绕行
        self.assertIsNone(c._od_detour_update((1000.0, 540.0)))
        self.assertEqual(c._od_detour_state, "")

    def test_detour_lift_goal_clamped_to_min_y(self):
        """b48：连续「横穿被挡」继续抬升时，目标屏幕 y 不低于 min_y（230）防被带到地图上沿。"""
        c, ctx = self._ctl()
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发 lift
        c._od_detour_update((1189.0, 355.0))          # → cross
        c._od_detour_update((1150.0, 355.0))          # 只西移 39px（< bypass 120）
        c._od_detour_update((1150.0, 355.0))          # stall=1
        r = c._od_detour_update((1150.0, 355.0))      # stall=2 → 仍按旧法继续抬到 275
        self.assertEqual(c._od_detour_state, "lift")
        self.assertAlmostEqual(c._od_detour_goal_y, 275.0, places=1)
        c._od_detour_update((1150.0, 275.0))          # 到 275 → cross
        c._od_detour_update((1150.0, 275.0))          # stall=1
        r = c._od_detour_update((1150.0, 275.0))      # stall=2 → 275-80=195 → 夹到 230
        self.assertIsNotNone(r)
        self.assertAlmostEqual(c._od_detour_goal_y, 230.0, places=1)
        self.assertEqual(c._od_detour_state, "lift")
        self.assertAlmostEqual(r[1], -45.0, places=1)

    def test_detour_max_ticks_gives_up(self):
        c, ctx = self._ctl(exit_outdoor_detour_max_ticks=4)
        c._exit_outdoor_start_y = 540.0
        c._od_detour_reset()
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))
        c._od_detour_update((1189.0, 525.0))          # 触发 ticks=1
        c._od_detour_update((1189.0, 525.0))          # 2
        c._od_detour_update((1189.0, 525.0))          # 3
        c._od_detour_update((1189.0, 525.0))          # 4
        r = c._od_detour_update((1189.0, 525.0))      # ticks=5 > 4 → 停绕
        self.assertIsNone(r)
        self.assertEqual(c._od_detour_state, "")
        self.assertTrue(any("拍数耗尽" in s for s in ctx.logs), ctx.logs)

    def test_detour_through_tick_reaches_prep_room(self):
        c, ctx = self._ctl()
        self._arm(c)
        act = _TreeBlockAct(c._map_reader, hide_below_x=630.0)
        t = 100.5
        for _ in range(120):
            if c.phase != EXIT_OUTDOOR_WALK:
                break
            c._tick_exit_outdoor_walk(ctx, t, act, {"motion": True}, None)
            t += 0.5
        self.assertEqual(c.phase, EXIT_SUBMIT_WAIT,
                         "b47 绕树后应走回准备房间交 Submit 等待")
        self.assertTrue(any("b47绕行" in s for s in act.labels), act.labels[:30])
        self.assertTrue(any("抬升" in s for s in act.labels), act.labels[:30])
        self.assertTrue(any("横穿" in s for s in act.labels))
        self.assertTrue(any("回落" in s for s in act.labels))
        self.assertTrue(any("室外返程卡滞" in s for s in ctx.logs), ctx.logs)
        self.assertLessEqual(c._map_reader.center[0], 630.0)

    def test_detour_disabled_falls_back_to_old_stuck_loop(self):
        c, ctx = self._ctl(exit_outdoor_detour_enabled=False)
        self._arm(c)
        act = _TreeBlockAct(c._map_reader)
        for i in range(30):
            c._tick_exit_outdoor_walk(ctx, 100.5 + i * 0.5, act, {"motion": True}, None)
        self.assertEqual(c.phase, EXIT_OUTDOOR_WALK, "D006 关闭：旧行为应仍卡在 EXIT_OUTDOOR_WALK")
        self.assertFalse(any("b47" in s for s in act.labels))
        self.assertAlmostEqual(c._map_reader.center[0], 1189.0, delta=1.0)


class _BlindSweepAct:
    """盲扫动作桩：只让 `movable` 里的方向按键产生位移（默认仅 'a'）。"""

    def __init__(self, reader, movable=("a",), step_px=20.0, dx=-1.0):
        self.reader = reader
        self.movable = tuple(movable)
        self.step_px = float(step_px)
        self.dx = float(dx)
        self.labels = []
        self.calls = []

    def __call__(self, ctx, label, ready, fn=None, *args, **kwargs):
        self.labels.append(label)
        self.calls.append(label)
        if fn is _hold_keys:
            keys = list(args[1])
            if "+".join(keys) in self.movable:
                x, y = self.reader.center
                self.reader.center = (x + self.dx * self.step_px, y)
            return True
        if fn is not None:
            fn(*args, **kwargs)
        return True


class B49IndoorBlindSweepTests(unittest.TestCase):
    """2026-12-20 b49：室内角落同点连环卡死 → 关图盲扫八向 + 地图实测位移（D006 可回退）。

    真机证据（journal_20261220_200632.log 第 3 局）：20:29:16 起卡在室内 (384,279)
    斜纹块右下角小口袋（可达集仅 15×11px：x∈[370,385],y∈[269,280]）；旧
    `STUCK_3D_ESCAPE` 前探只靠光流判 moved（假阳性）→ 回 NAV 读数仍同点 →
    13 次 same_spot_turn ±90° 交替不动 → 锚点逐个跳过 → 0 开箱 → 倒计时耗尽「迷失」。
    """

    def _ctl(self, **over):
        cfg = dict(config_overrides)
        cfg.update(dict(
            live_snap_enabled=False, door_scan_enabled=False,
            door_check_radius_px=35.0, door_cooldown_sec=0.0,
            stuck_replan_sec=4.0, stuck_replan_px=5.0, stuck_replan_max=3,
            stuck_box_sec=0.0, stuck_side_step_sec=0.0,
            stuck_obstacle_radius_px=0.0,
            stuck_3d_escape_enabled=True, stuck_3d_trigger_replan=2,
            stuck_3d_narrow_escalate=True, stuck_3d_same_spot_px=24.0,
            stuck_3d_max_probes=3, stuck_3d_step_sec=0.0,
            stuck_3d_backoff_sec=0.0, stuck_3d_timeout_sec=10.0,
            stuck_3d_door_check_enabled=False,
            same_spot_turn_escape_enabled=True,
            stuck_blind_sweep_enabled=True,
            stuck_blind_sweep_hold_sec=0.9,
            stuck_blind_sweep_min_px=8.0,
            stuck_blind_sweep_cooldown_sec=25.0,
        ))
        cfg.update(over)
        ctx = FakeCtx()
        reader = FakeMapReader(found=True, center=(384.0, 279.0), player_on=True)
        c = GlobalRouteController(
            cfg=cfg, graph=FakeGraph(), aligner=FakeAligner(), map_reader=reader,
            q_reader=FakeQ(), navigator=FakeNavigator(),
            open_map_fn=lambda _c, _a: True, close_map_fn=lambda _c, _a: True,
            clock=lambda: 100.0, log=ctx.log)
        return c, ctx, reader

    @staticmethod
    def _obs(reader):
        return {"ok": True, "x": float(reader.center[0]),
                "y": float(reader.center[1]), "scale": 1.0}

    def _arm(self, c):
        c.phase = NAV_WALK
        c._map_open = True
        c._target = {"id": "green2_pass", "kind": "xy", "xy": (555.0, 225.0)}
        c._stuck_anchor = None
        c._stuck_since = 0.0

    def test_config_defaults_b49(self):
        g = config.GLOBAL_ROUTE
        self.assertIs(g["stuck_blind_sweep_enabled"], True)
        self.assertAlmostEqual(float(g["stuck_blind_sweep_hold_sec"]), 0.9, places=3)
        self.assertAlmostEqual(float(g["stuck_blind_sweep_min_px"]), 8.0, places=3)
        self.assertAlmostEqual(float(g["stuck_blind_sweep_cooldown_sec"]), 25.0, places=3)

    def test_blind_sweep_starts_on_replan_level_and_succeeds_on_map_displacement(self):
        from core import global_route as gr
        c, ctx, reader = self._ctl()
        self._arm(c)
        act = _BlindSweepAct(reader, movable=("a",), step_px=20.0)
        obs = self._obs(reader)
        ready = {"motion": True}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, ready))
        self.assertTrue(c._maybe_replan_stuck(ctx, 104.5, obs, act, ready))   # replan 1
        self.assertIsNone(c._blind_sweep, "第 1 次重规划仍走旧「后退+侧移」不升级")
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(ctx, 109.0, obs, act, ready))
        sw = c._blind_sweep
        self.assertIsInstance(sw, dict, "第 2 次重规划 → 应进入盲扫脱困")
        self.assertEqual(sw["origin"], (384.0, 279.0))
        self.assertEqual(c.phase, NAV_WALK, "盲扫全程留在 NAV_WALK（地图保持开着，靠下一拍 _locate 读坐标）")
        self.assertTrue(c._map_open)
        self.assertTrue(any("盲扫脱困 s 0.90s（第 1/8 向）" in s for s in act.labels), act.labels)
        self.assertTrue(any("盲扫脱困" in s for s in ctx.logs), ctx.logs)
        # 方向 s 被挡 → 地图坐标没变 → 试第 2 向 a（能走 20px）
        self.assertTrue(c._maybe_replan_stuck(ctx, 110.0, self._obs(reader), act, ready))
        self.assertTrue(any("盲扫脱困 a 0.90s（第 2/8 向）" in s for s in act.labels), act.labels)
        self.assertEqual(reader.center, (364.0, 279.0))
        self.assertEqual(c.phase, NAV_WALK)
        # 下一拍读到 (364,279)：位移 20px ≥ 8px → 脱困成功、清卡死计数、重规划原目标
        self.assertTrue(c._maybe_replan_stuck(ctx, 111.0, self._obs(reader), act, ready))
        self.assertIsNone(c._blind_sweep)
        self.assertEqual(c._stuck_replans, 0)
        self.assertIsNone(c._last_stuck_skip_xy)
        self.assertTrue(c._need_goal)
        self.assertIn("盲扫脱困成功", "\n".join(ctx.logs))

    def test_blind_sweep_ignores_tiny_jitter(self):
        """位移 5px（< min_px 8px）不算脱困，继续扫下一向。"""
        from core import global_route as gr
        c, ctx, reader = self._ctl()
        self._arm(c)
        act = _BlindSweepAct(reader, movable=("s",), step_px=5.0)
        obs = self._obs(reader)
        ready = {"motion": True}
        c._maybe_replan_stuck(ctx, 100.0, obs, act, ready)
        c._maybe_replan_stuck(ctx, 104.5, obs, act, ready)
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(ctx, 109.0, obs, act, ready))
        self.assertIsNotNone(c._blind_sweep)
        self.assertTrue(c._maybe_replan_stuck(ctx, 110.0, self._obs(reader), act, ready))
        self.assertIsNotNone(c._blind_sweep, "5px 抖动不算脱困，继续盲扫")
        self.assertTrue(any("盲扫脱困 a 0.90s（第 2/8 向）" in s for s in act.labels), act.labels)
        self.assertNotIn("盲扫脱困成功", "\n".join(ctx.logs))

    def test_blind_sweep_exhausted_falls_back_to_stuck_3d_escape(self):
        from core import global_route as gr
        c, ctx, reader = self._ctl()
        self._arm(c)
        act = _BlindSweepAct(reader, movable=(), step_px=0.0)   # 8 向全被挡
        ready = {"motion": True}
        obs = self._obs(reader)
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, ready))
        self.assertTrue(c._maybe_replan_stuck(ctx, 104.5, obs, act, ready))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(ctx, 109.0, obs, act, ready))
            self.assertIsNotNone(c._blind_sweep)
            t = 110.0
            for _ in range(8):
                c._maybe_replan_stuck(ctx, t, self._obs(reader), act, ready)
                t += 1.0
            self.assertIsNone(c._blind_sweep, "8 向全试完应收尾")
            self.assertIn("盲扫脱困结束", "\n".join(ctx.logs))
            self.assertLessEqual(c._stuck_replans, 1)
            # 冷却期内下一轮卡死不再进盲扫 → 交回旧 STUCK_3D_ESCAPE（phase 切换）
            self.assertFalse(c._maybe_replan_stuck(ctx, t, self._obs(reader), act, ready))
            self.assertTrue(c._maybe_replan_stuck(ctx, t + 4.5, self._obs(reader), act, ready))
            self.assertEqual(c.phase, STUCK_3D_ESCAPE)

    def test_blind_sweep_disabled_restores_old_3d_escape(self):
        from core import global_route as gr
        c, ctx, reader = self._ctl(stuck_blind_sweep_enabled=False)
        self._arm(c)
        act = _BlindSweepAct(reader, movable=("a",), step_px=20.0)
        obs = self._obs(reader)
        ready = {"motion": True}
        self.assertFalse(c._maybe_replan_stuck(ctx, 100.0, obs, act, ready))
        self.assertTrue(c._maybe_replan_stuck(ctx, 104.5, obs, act, ready))
        with mock.patch.object(gr, "compute_map_open_direction",
                               lambda *a, **k: {"ok": False}):
            self.assertTrue(c._maybe_replan_stuck(ctx, 109.0, obs, act, ready))
        self.assertIsNone(c._blind_sweep)
        self.assertEqual(c.phase, STUCK_3D_ESCAPE, "D006 关 → 逐字节旧 STUCK_3D_ESCAPE")
        self.assertFalse(any("盲扫脱困" in s for s in act.labels + ctx.logs))


class B60OutdoorDetourHardeningTests(unittest.TestCase):
    """b60：室外返程绕行防 cross↔drop 乒乓、南向 max_y 封顶、贴北界直转 cross。"""

    def _ctl(self, **overrides):
        from core.global_route import GlobalRouteController
        cfg = dict(config.GLOBAL_ROUTE)
        cfg.update(overrides)
        logs = []
        c = GlobalRouteController(cfg=cfg, log=logs.append)
        c._exit_outdoor_start_y = 540.0
        return c, logs

    def test_drop_blocked_does_not_ping_pong_with_cross_bypass(self):
        c, logs = self._ctl(
            exit_outdoor_detour_bypass_px=120.0,
            exit_outdoor_detour_drop_clear_px=40.0,
            exit_outdoor_detour_drop_max_retries=2,
            exit_outdoor_detour_max_y=720.0,
        )
        c._od_detour_state = "drop"
        c._od_detour_origin = (1189.0, 540.0)
        c._od_detour_dir = -1.0
        c._od_detour_goal_x = 909.0
        c._od_detour_goal_y = 370.0
        # drop stalled at (985, 631) where ox-x = 204 >= 120
        c._od_detour_update((985.0, 631.0))
        c._od_detour_update((985.0, 631.0))
        out = c._od_detour_update((985.0, 631.0))
        self.assertEqual(out[2], "b47绕行·横穿")
        self.assertTrue(c._od_detour_drop_blocked)
        # stalling again at the SAME x must NOT shortcut straight back to drop
        c._od_detour_update((985.0, 631.0))
        c._od_detour_update((985.0, 631.0))
        out2 = c._od_detour_update((985.0, 631.0))
        self.assertNotEqual(out2[2], "b47绕行·回落")

    def test_southbound_flip_respects_max_y_cap(self):
        c, _logs = self._ctl(
            exit_outdoor_detour_lift_px=170.0,
            exit_outdoor_detour_max_y=720.0,
        )
        c._od_detour_state = "lift"
        c._od_detour_origin = (1189.0, 650.0)
        c._od_detour_dir = -1.0
        c._od_detour_goal_y = 480.0
        c._od_detour_update((1189.0, 650.0))
        c._od_detour_update((1189.0, 650.0))
        c._od_detour_update((1189.0, 650.0))
        self.assertEqual(c._od_detour_dir, 1.0)
        self.assertLessEqual(c._od_detour_goal_y, 720.0)

    def test_north_edge_lift_stall_transitions_directly_to_cross(self):
        c, logs = self._ctl(
            exit_outdoor_detour_min_y=230.0,
            exit_outdoor_detour_lift_overshoot_enabled=False,
        )
        c._od_detour_state = "lift"
        c._od_detour_origin = (1189.0, 420.0)
        c._od_detour_dir = -1.0
        c._od_detour_goal_y = 230.0
        c._od_detour_goal_x = 909.0
        c._od_detour_update((1189.0, 245.0))
        c._od_detour_update((1189.0, 245.0))
        out = c._od_detour_update((1189.0, 245.0))
        self.assertEqual(c._od_detour_dir, -1.0)
        self.assertEqual(c._od_detour_state, "cross")
        self.assertEqual(out[2], "b47绕行·横穿")
        self.assertTrue(any("贴北界" in s for s in logs), logs)

    def test_b78_proactive_prelift_triggers_before_tree(self):
        c, logs = self._ctl(
            exit_outdoor_prelift_enabled=True,
            exit_outdoor_prelift_x_min=1205.0,
            exit_outdoor_prelift_x_max=1275.0,
            exit_outdoor_prelift_min_y=420.0,
            exit_outdoor_detour_lift_px=170.0,
            exit_outdoor_detour_min_y=230.0,
        )
        out = c._od_detour_update((1260.0, 525.0))
        self.assertIsNotNone(out)
        self.assertEqual(c._od_detour_state, "lift")
        self.assertTrue(c._od_prelift_done)
        self.assertEqual(out[2], "b47绕行·抬升")
        self.assertAlmostEqual(c._od_detour_goal_y, 355.0)
        self.assertTrue(any("主动北绕" in s for s in logs), logs)
        # 完成并复位状态机后，同轮内不重复主动北绕
        c._od_detour_state = ""
        c._od_detour_last_pos = None
        c._od_detour_stuck = 0
        self.assertIsNone(c._od_detour_update((1250.0, 525.0)))
        # 新一轮 reset 后恢复
        c._od_detour_reset()
        self.assertFalse(c._od_prelift_done)

    def test_b78_proactive_prelift_d006_off_waits_for_stall(self):
        c, _logs = self._ctl(exit_outdoor_prelift_enabled=False)
        self.assertIsNone(c._od_detour_update((1260.0, 525.0)))
        self.assertEqual(c._od_detour_state, "")

    def test_b78_run_refresh_skips_blind_sweep_and_near_goal(self):
        c, _logs = self._ctl(
            run_retry_enabled=True,
            run_refresh_map_close_enabled=True,
            run_refresh_walk_sec=1.0,
            run_refresh_min_dist_px=40.0,
        )
        c._map_open = True
        c._run_walk_since = 0.0
        c._run_retry_at = 0.0
        c._blind_sweep = {"idx": 0}
        called = []
        c._refresh_run_via_map_cycle = lambda *a, **k: (called.append(1) or True)
        self.assertFalse(c._maybe_refresh_run(object(), 10.0, lambda *a, **k: True, {}))
        self.assertEqual(called, [])
        c._blind_sweep = None
        c._prev_obs_xy = (100.0, 100.0)
        c._target = {"kind": "xy", "xy": (120.0, 110.0)}
        self.assertFalse(c._maybe_refresh_run(object(), 10.0, lambda *a, **k: True, {}))
        self.assertEqual(called, [])
        c._target = {"kind": "xy", "xy": (200.0, 100.0)}
        self.assertTrue(c._maybe_refresh_run(object(), 10.0, lambda *a, **k: True, {}))
        self.assertEqual(called, [1])

    def test_b78_speedup_config_defaults(self):
        import config
        gr = config.GLOBAL_ROUTE
        en = config.ENTRY_NODE
        self.assertEqual(gr["open_wait_sec"], 0.25)
        self.assertEqual(gr["fullview_wait_sec"], 0.25)
        self.assertEqual(gr["run_refresh_min_dist_px"], 40.0)
        self.assertTrue(gr["exit_outdoor_prelift_enabled"])
        self.assertEqual(en["skew_step_shrink_max_dist_px"], 90.0)


class B82FixesTests(unittest.TestCase):
    """b82 四项 D006 修复回归测试（Fix A / B / C / D）。"""

    class _PitchMotion:
        def __init__(self):
            self.events = []

        def turn_deg(self, deg):
            self.events.append(("turn_deg", float(deg)))
            return True

        def pitch_deg(self, deg):
            self.events.append(("pitch_deg", float(deg)))
            return True

        def move(self, forward=0, strafe=0, run=False):
            self.events.append(("move", forward, strafe, run))
            return True

        def stop(self):
            self.events.append(("stop",))
            return True

    @staticmethod
    def _act(ctx, label, ready, fn=None, *a, **kw):
        if fn is not None:
            fn(*a, **kw)
        return True

    def _ctl(self, **cfg):
        c = dict(
            open_wait_sec=0.0, view_retry_gap_sec=0.0, fullview_wait_sec=0.0,
            step_sec=0.0, settle_sec=0.0, target_timeout_sec=0.0,
            locate_fallback_sec=0.0, evac_via_astar=True, evac_on_timeout=False,
            door_approach_step_sec=0.0, door_prompt_wait_sec=0.0,
            door_sweep_settle_sec=0.0, door_phase_timeout_sec=0.0,
            door_blind_f_enabled=False,
            chest_native_footprint_step_sec=0.0, chest_native_step_sec=0.0,
            chest_native_orbit_hold_sec=0.0, stuck_jump_hold_sec=0.0,
            door_cooldown_sec=0.0,
        )
        c.update(cfg)
        ctx = FakeCtx()
        ctx.motion = self._PitchMotion()
        aligner = FakeAligner()
        ctrl = GlobalRouteController(
            cfg=c, graph=FakeGraph(), aligner=aligner,
            map_reader=FakeMapReader(), q_reader=FakeQ(),
            navigator=FakeNavigator(),
            open_map_fn=lambda *a, **k: True,
            close_map_fn=lambda *a, **k: True,
            clock=lambda: 100.0, log=ctx.log)
        ctrl._close_map = lambda _c, _a: True
        ctrl._save_live_snap = lambda *_a, **_k: False
        return ctrl, ctx

    def _prep_cn(self, **cfg):
        c, ctx = self._ctl(chest_native_nav_enabled=True, **cfg)
        c._target = {"id": "map_chest_10", "kind": "xy",
                     "xy": (486.6, 114.6), "screen_xy": (900, 500)}
        c._begin_chest_native(ctx, 100.0, {}, self._act,
                              {"motion": True, "nav_map": True})
        return c, ctx

    def test_a1_refresh_q_budget_on_timeout_and_signal_lost_and_d006(self):
        # timeout (ON)
        c, ctx = self._prep_cn(chest_native_refresh_q_budget_enabled=True,
                               chest_native_timeout_sec=5.0)
        c._q_t0, c._q_done = 1.0, True
        c._tick_chest_native(ctx, 106.0, self._act, {"motion": True},
                             types.SimpleNamespace(door=None))
        self.assertEqual(c.phase, Q_START)
        self.assertEqual(c._q_t0, 106.0)
        self.assertFalse(c._q_done)
        # signal_lost footprint branch (ON)
        c2, ctx2 = self._prep_cn(chest_native_refresh_q_budget_enabled=True,
                                 chest_native_footprint_max_scans=0,
                                 chest_native_signal_grace_sec=1.0)
        c2._q_t0, c2._q_done = 2.0, True
        p_lost = types.SimpleNamespace(footprints={"found": False}, door=None)
        c2._tick_chest_native(ctx2, 101.0, self._act, {"motion": True}, p_lost)
        c2._tick_chest_native(ctx2, 102.5, self._act, {"motion": True}, p_lost)
        self.assertEqual(c2.phase, Q_START)
        self.assertEqual(c2._q_t0, 102.5)
        self.assertFalse(c2._q_done)
        # signal_lost legacy branch (ON)
        c3, ctx3 = self._prep_cn(chest_native_refresh_q_budget_enabled=True,
                                 chest_native_footprint_enabled=False,
                                 chest_native_signal_grace_sec=1.0)
        c3._q_t0, c3._q_done = 3.0, True
        p_l = types.SimpleNamespace(eye={"found": False}, arrow={"found": False}, door=None)
        c3._tick_chest_native(ctx3, 101.0, self._act, {"motion": True}, p_l)
        c3._tick_chest_native(ctx3, 102.5, self._act, {"motion": True}, p_l)
        self.assertEqual(c3.phase, Q_START)
        self.assertEqual(c3._q_t0, 102.5)
        self.assertFalse(c3._q_done)
        # D006 OFF keeps stale _q_t0 / _q_done
        c4, ctx4 = self._prep_cn(chest_native_refresh_q_budget_enabled=False,
                                 chest_native_timeout_sec=5.0)
        c4._q_t0, c4._q_done = 4.0, True
        c4._tick_chest_native(ctx4, 106.0, self._act, {"motion": True},
                              types.SimpleNamespace(door=None))
        self.assertEqual(c4.phase, Q_START)
        self.assertEqual(c4._q_t0, 4.0)
        self.assertTrue(c4._q_done)

    def test_a2_eye_flicker_reset_cap_and_total_scan_cap(self):
        c, ctx = self._prep_cn(chest_native_eye_flicker_max_resets=3,
                               chest_native_max_total_scans=5,
                               chest_native_footprint_max_scans=9,
                               chest_native_obstacle_avoid_enabled=False)
        p_none = types.SimpleNamespace(footprints={"found": False}, eye={"found": False}, door=None)
        p_eye = types.SimpleNamespace(footprints={"found": False}, eye={"found": True, "dx_norm": 0.1}, door=None)
        for i in range(3):
            c._tick_chest_native(ctx, 101.0 + i * 2, self._act, {"motion": True}, p_none)
            c._tick_chest_native(ctx, 102.0 + i * 2, self._act, {"motion": True}, p_eye)
        self.assertEqual(c._chest_native_eye_resets, 3)
        self.assertEqual(c._chest_native_total_scans, 3)
        # 第 3 次 flicker 后不再把 _chest_native_scans 清零，且 total_scans 持续累加
        self.assertEqual(c._chest_native_scans, 1)
        c._tick_chest_native(ctx, 110.0, self._act, {"motion": True}, p_none)
        c._tick_chest_native(ctx, 111.0, self._act, {"motion": True}, p_none)
        self.assertEqual(c._chest_native_total_scans, 5)
        self.assertEqual(c._chest_native_scans, 3)
        # 已达 total_scans=5 上限 → 不再扫，转 signal_lost 宽限 → Q_START
        c.chest_native_signal_grace_sec = 0.5
        c._tick_chest_native(ctx, 112.0, self._act, {"motion": True}, p_none)
        c._tick_chest_native(ctx, 113.0, self._act, {"motion": True}, p_none)
        self.assertEqual(c.phase, Q_START)

    def test_a3_arrow_align_in_footprint_branch_and_behind_bearing_and_d006(self):
        c, ctx = self._prep_cn(chest_native_arrow_align_enabled=True,
                               chest_native_turn_deg=28.0)
        # bearing=0 (正右) → delta=+90 (右转，钳制 +28)，abs(90)>75 不前移 w
        n0 = len(ctx.motion.events)
        p_r = types.SimpleNamespace(footprints={"found": False}, eye={"found": False},
                                    arrow={"found": True, "bearing": 0.0}, door=None)
        c._tick_chest_native(ctx, 101.0, self._act, {"motion": True}, p_r)
        ev = ctx.motion.events[n0:]
        self.assertIn(("turn_deg", 28.0), ev)
        self.assertFalse(any(e[0] == "move" for e in ev))
        # bearing=180 (正左) → delta=-90 (左转，钳制 -28)，不前移 w
        n1 = len(ctx.motion.events)
        p_l = types.SimpleNamespace(footprints={"found": False}, eye={"found": False},
                                    arrow={"found": True, "bearing": 180.0}, door=None)
        c._tick_chest_native(ctx, 102.0, self._act, {"motion": True}, p_l)
        ev = ctx.motion.events[n1:]
        self.assertIn(("turn_deg", -28.0), ev)
        self.assertFalse(any(e[0] == "move" for e in ev))
        # bearing=-90 (正后方) → delta=-180 (原地掉头，钳制 -28)，绝不倒走
        n2 = len(ctx.motion.events)
        p_b = types.SimpleNamespace(footprints={"found": False}, eye={"found": False},
                                    arrow={"found": True, "bearing": -90.0}, door=None)
        c._tick_chest_native(ctx, 103.0, self._act, {"motion": True}, p_b)
        ev = ctx.motion.events[n2:]
        self.assertIn(("turn_deg", -28.0), ev)
        self.assertFalse(any(e[0] == "move" for e in ev))
        # bearing=90 (正前方) → delta=0 (不转) + 前移 w
        n3 = len(ctx.motion.events)
        p_f = types.SimpleNamespace(footprints={"found": False}, eye={"found": False},
                                    arrow={"found": True, "bearing": 90.0}, door=None)
        c._tick_chest_native(ctx, 104.0, self._act, {"motion": True}, p_f)
        ev = ctx.motion.events[n3:]
        self.assertFalse(any(e[0] == "turn_deg" for e in ev))
        self.assertIn(("move", 1, 0, False), ev)
        # D006 OFF：忽略 arrow 直接扫链
        c_off, ctx_off = self._prep_cn(chest_native_arrow_align_enabled=False,
                                       chest_native_footprint_scan_deg=40.0)
        n4 = len(ctx_off.motion.events)
        c_off._tick_chest_native(ctx_off, 101.0, self._act, {"motion": True}, p_f)
        self.assertIn(("turn_deg", 40.0), ctx_off.motion.events[n4:])
        self.assertEqual(c_off._chest_native_scans, 1)

    def test_a4_stall_low_obstacle_jump_and_tall_screen_orbit_and_d006(self):
        import numpy as np
        # 1) 低矮障碍优先跳跃越障
        c, ctx = self._prep_cn(chest_native_obstacle_avoid_enabled=True,
                               chest_native_stall_ticks=2,
                               chest_native_jump_max=1,
                               chest_native_orbit_max=2)
        static_frame = np.full((100, 160, 3), 120, dtype=np.uint8)
        ctx.frame = static_frame
        c._low_obstacle_fn = lambda _f: {"valid": True, "is_low_obstacle": True}
        p_fp = types.SimpleNamespace(footprints={"found": True, "dx_norm": 0.0}, door=None)
        c._tick_chest_native(ctx, 101.0, self._act, {"motion": True}, p_fp)
        c._tick_chest_native(ctx, 102.0, self._act, {"motion": True}, p_fp)
        self.assertEqual(c._chest_native_jumps, 1)
        self.assertIn(("key_tap", "space"), ctx.inp.events)
        # 2) 再次卡滞且 jump 已满 → 侧移绕行交替 a/d + 回转
        n0 = len(ctx.motion.events)
        c._tick_chest_native(ctx, 103.0, self._act, {"motion": True}, p_fp)
        c._tick_chest_native(ctx, 104.0, self._act, {"motion": True}, p_fp)
        self.assertEqual(c._chest_native_orbits, 1)
        ev1 = ctx.motion.events[n0:]
        self.assertIn(("move", 0, -1, False), ev1)   # side "a"
        self.assertIn(("turn_deg", 25.0), ev1)
        # 下一次绕行切 "d" 并反向回转 -25°
        n1 = len(ctx.motion.events)
        c._tick_chest_native(ctx, 105.0, self._act, {"motion": True}, p_fp)
        c._tick_chest_native(ctx, 106.0, self._act, {"motion": True}, p_fp)
        self.assertEqual(c._chest_native_orbits, 2)
        ev2 = ctx.motion.events[n1:]
        self.assertIn(("move", 0, 1, False), ev2)    # side "d"
        self.assertIn(("turn_deg", -25.0), ev2)
        # 3) D006 OFF 不触发跳越/侧移
        c_off, ctx_off = self._prep_cn(chest_native_obstacle_avoid_enabled=False,
                                       chest_native_stall_ticks=1)
        ctx_off.frame = static_frame
        c_off._low_obstacle_fn = lambda _f: {"valid": True, "is_low_obstacle": True}
        c_off._tick_chest_native(ctx_off, 101.0, self._act, {"motion": True}, p_fp)
        c_off._tick_chest_native(ctx_off, 102.0, self._act, {"motion": True}, p_fp)
        self.assertEqual(c_off._chest_native_jumps, 0)
        self.assertEqual(c_off._chest_native_orbits, 0)

    def test_b1_door_tight_approach_and_d006(self):
        c, ctx = self._ctl(door_approach_verify=True, door_interact_px=24.0,
                           door_tight_approach_px=10.0, door_sweep_enabled=True,
                           door_sweep_views=1, door_approach_rounds=2,
                           door_approach_steps=3, door_approach_max_steps=24,
                           door_approach_step_px=4.0, door_visual_face_enabled=False)
        c.phase = DOOR_OPEN
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (270.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_next_at = 0.0
        c._aligner.obs = {"ok": True, "x": 286.0, "y": 400.0, "scale": 1.0,
                          "player_screen": (960.0, 540.0)}  # 距门 14px (10 < 14 <= 24)
        c._tick_door_open(ctx, 100.0, self._act, {"motion": True, "nav_map": True},
                          types.SimpleNamespace(door={"present": False}))
        self.assertGreater(c._door_steps_left, 0, "14px > 10px 应继续逼近")
        self.assertEqual(c._door_stage, "approach")
        # D006 OFF (0.0) 回退 door_interact_px=24 → 14 <= 24 直接进扫视
        c2, ctx2 = self._ctl(door_approach_verify=True, door_interact_px=24.0,
                             door_tight_approach_px=0.0, door_sweep_enabled=True,
                             door_sweep_views=1, door_approach_rounds=2,
                             door_visual_face_enabled=False)
        c2.phase = DOOR_OPEN
        c2._door_target_canvas = (300.0, 400.0)
        c2._door_from_xy = (270.0, 400.0)
        c2._door_stage = "approach"
        c2._door_steps_left = 0
        c2._door_next_at = 0.0
        c2._aligner.obs = {"ok": True, "x": 286.0, "y": 400.0, "scale": 1.0,
                           "player_screen": (960.0, 540.0)}
        c2._tick_door_open(ctx2, 100.0, self._act, {"motion": True, "nav_map": True},
                           types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c2._door_steps_left, 0)
        self.assertEqual(c2._door_stage, "sweep")

    def test_b2_door_visual_face_turns_toward_brown_gate_and_mock_safe_and_d006(self):
        import numpy as np
        # 构造 1920x1080 黑帧，仅右侧 ROI (1160..1560, 180..900) 涂棕色 (BGR≈(40,90,150))
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[200:880, 1200:1520] = (40, 90, 150)
        c, ctx = self._ctl(door_visual_face_enabled=True, door_approach_verify=False,
                           door_sweep_enabled=True, door_sweep_views=1,
                           door_visual_turn_deg=22.0, door_visual_max_turns=2)
        ctx.frame = frame
        c.phase = DOOR_OPEN
        c._door_target_canvas = (300.0, 400.0)
        c._door_from_xy = (290.0, 400.0)
        c._door_stage = "approach"
        c._door_steps_left = 0
        c._door_next_at = 0.0
        c._tick_door_open(ctx, 100.0, self._act, {"motion": True, "nav_map": True},
                          types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c._door_visual_turns, 1)
        self.assertIn(("turn_deg", 22.0), ctx.motion.events)
        self.assertEqual(c._door_stage, "approach", "视觉转向后先复查门气泡，不直接进扫视")
        # 左侧棕门应向左转 -22°
        frame_l = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame_l[200:880, 400:720] = (40, 90, 150)
        ctx.frame = frame_l
        c._door_next_at = 0.0
        c._tick_door_open(ctx, 101.0, self._act, {"motion": True, "nav_map": True},
                          types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c._door_visual_turns, 2)
        self.assertIn(("turn_deg", -22.0), ctx.motion.events)
        # mock/None 帧安全跳过，直接进 sweep
        c_m, ctx_m = self._ctl(door_visual_face_enabled=True, door_approach_verify=False,
                               door_sweep_enabled=True, door_sweep_views=1)
        ctx_m.frame = None
        c_m.phase = DOOR_OPEN
        c_m._door_stage = "approach"
        c_m._door_steps_left = 0
        c_m._door_next_at = 0.0
        c_m._tick_door_open(ctx_m, 100.0, self._act, {"motion": True, "nav_map": True},
                            types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c_m._door_visual_turns, 0)
        self.assertEqual(c_m._door_stage, "sweep")
        # D006 OFF 不做棕色门面转向
        c_off, ctx_off = self._ctl(door_visual_face_enabled=False, door_approach_verify=False,
                                   door_sweep_enabled=True, door_sweep_views=1)
        ctx_off.frame = frame
        c_off.phase = DOOR_OPEN
        c_off._door_stage = "approach"
        c_off._door_steps_left = 0
        c_off._door_next_at = 0.0
        c_off._tick_door_open(ctx_off, 100.0, self._act, {"motion": True, "nav_map": True},
                              types.SimpleNamespace(door={"present": False}))
        self.assertEqual(c_off._door_visual_turns, 0)
        self.assertEqual(c_off._door_stage, "sweep")

    def test_c_outdoor_lift_overshoot_r06_trace_and_d006(self):
        # R06 实测轨迹：goal_y=361, tol=20, 374↔342 一步 31.5px → ON 时 1 拍切 cross
        c, _ctx = self._ctl(exit_outdoor_detour_lift_overshoot_enabled=True,
                            exit_outdoor_detour_tol_px=20.0)
        c._od_detour_state = "lift"
        c._od_detour_dir = -1.0
        c._od_detour_origin = (1200.0, 531.0)
        c._od_detour_goal_y = 361.0
        c._od_detour_goal_x = 920.0
        out = c._od_detour_update((1200.0, 374.0))
        self.assertEqual(c._od_detour_state, "cross")
        self.assertEqual(out[2], "b47绕行·横穿")
        # 过冲到 342 同样 1 拍切 cross
        c._od_detour_state = "lift"
        out2 = c._od_detour_update((1200.0, 342.0))
        self.assertEqual(c._od_detour_state, "cross")
        self.assertEqual(out2[2], "b47绕行·横穿")
        # 未到达 (405) 仍继续抬升
        c._od_detour_state = "lift"
        out3 = c._od_detour_update((1200.0, 405.0))
        self.assertEqual(c._od_detour_state, "lift")
        self.assertEqual(out3[2], "b47绕行·抬升")
        # D006 OFF 回退 abs(dy)<=12.0 → 374 (dy=-13) 继续抬升
        c_off, _ctx_off = self._ctl(exit_outdoor_detour_lift_overshoot_enabled=False,
                                    exit_outdoor_detour_tol_px=20.0)
        c_off._od_detour_state = "lift"
        c_off._od_detour_dir = -1.0
        c_off._od_detour_origin = (1200.0, 531.0)
        c_off._od_detour_goal_y = 361.0
        c_off._od_detour_goal_x = 920.0
        out_off = c_off._od_detour_update((1200.0, 374.0))
        self.assertEqual(c_off._od_detour_state, "lift")
        self.assertEqual(out_off[2], "b47绕行·抬升")
        # b60 贴北界逻辑在 b82 开启且 y=255 (25px > tol=20, <= min_y+30) 时仍生效
        c_ne, _ctx_ne = self._ctl(exit_outdoor_detour_lift_overshoot_enabled=True,
                                  exit_outdoor_detour_min_y=230.0,
                                  exit_outdoor_detour_tol_px=20.0)
        c_ne._od_detour_state = "lift"
        c_ne._od_detour_origin = (1189.0, 420.0)
        c_ne._od_detour_dir = -1.0
        c_ne._od_detour_goal_y = 230.0
        c_ne._od_detour_goal_x = 909.0
        c_ne._od_detour_update((1189.0, 255.0))
        c_ne._od_detour_update((1189.0, 255.0))
        out_ne = c_ne._od_detour_update((1189.0, 255.0))
        self.assertEqual(c_ne._od_detour_state, "cross")
        self.assertEqual(out_ne[2], "b47绕行·横穿")

    def test_d_b82_config_keys_and_countdown_defaults(self):
        gr = config.GLOBAL_ROUTE
        self.assertEqual(gr["raid_countdown_threshold_evac_sec"], 270.0)
        self.assertEqual(gr["raid_countdown_hard_evac_sec"], 240.0)
        self.assertTrue(gr["chest_native_refresh_q_budget_enabled"])
        self.assertEqual(gr["chest_native_eye_flicker_max_resets"], 3)
        self.assertEqual(gr["chest_native_max_total_scans"], 12)
        self.assertTrue(gr["chest_native_arrow_align_enabled"])
        self.assertTrue(gr["chest_native_obstacle_avoid_enabled"])
        self.assertEqual(gr["chest_native_stall_ticks"], 3)
        self.assertEqual(gr["chest_native_jump_max"], 2)
        self.assertEqual(gr["chest_native_orbit_hold_sec"], 0.55)
        self.assertEqual(gr["chest_native_orbit_max"], 4)
        self.assertEqual(gr["door_tight_approach_px"], 10.0)
        self.assertTrue(gr["door_visual_face_enabled"])
        self.assertEqual(gr["door_visual_min_ratio"], 0.18)
        self.assertEqual(gr["door_visual_ratio_gain"], 1.35)
        self.assertEqual(gr["door_visual_turn_deg"], 22.0)
        self.assertEqual(gr["door_visual_max_turns"], 2)
        self.assertTrue(gr["exit_outdoor_detour_lift_overshoot_enabled"])
        self.assertEqual(gr["door_stall_no_prompt_skip_sec"], 90.0)
        self.assertTrue(gr["stuck_blind_sweep_inject_origin_enabled"])

    def test_e_stall_no_prompt_uses_long_skip_ttl(self):
        c, ctx = self._ctl(
            door_sweep_enabled=False,
            door_blind_f_enabled=False,
            door_stall_no_prompt_skip_sec=90.0,
            door_skip_cd_sec=20.0,
        )
        c._door_source = "stall"
        c._door_target_canvas = (541.9, 107.6)
        c._door_stage = "sweep_done"
        c._door_next_at = 0.0
        c._door_t0 = 100.0
        c._door_steps_left = 0
        c._door_verify_last_dist = 7.5
        c._tick_door_open(ctx, 101.0, self._act, {"motion": True},
                          types.SimpleNamespace(door={"present": False}))
        key = c._door_skip_key((541.9, 107.6))
        self.assertAlmostEqual(c._door_skips[key], 191.0, places=3)

        c2, ctx2 = self._ctl(
            door_sweep_enabled=False,
            door_blind_f_enabled=False,
            door_stall_no_prompt_skip_sec=0.0,
            door_skip_cd_sec=20.0,
        )
        c2._door_source = "stall"
        c2._door_target_canvas = (541.9, 107.6)
        c2._door_stage = "sweep_done"
        c2._door_next_at = 0.0
        c2._door_t0 = 100.0
        c2._door_steps_left = 0
        c2._door_verify_last_dist = 7.5
        c2._tick_door_open(ctx2, 101.0, self._act, {"motion": True},
                           types.SimpleNamespace(door={"present": False}))
        self.assertAlmostEqual(c2._door_skips[key], 121.0, places=3)

    def test_f_blind_sweep_success_injects_origin_obstacle(self):
        added = []

        class _Nav:
            dynamic_blocked = []

            def add_dynamic_obstacle(self, xy, radius_px=14.0):
                added.append((xy, radius_px))
                self.dynamic_blocked.append((xy[0], xy[1], radius_px))
                return True

        c, ctx = self._ctl(stuck_blind_sweep_inject_origin_enabled=True,
                           stuck_obstacle_radius_px=14.0)
        c._navigator = _Nav()
        c._blind_sweep = {
            "origin": (384.9, 278.4),
            "pending": ("s",),
            "order": [],
            "tried": [],
            "target": "green3_chest_nw",
        }
        obs = {"ok": True, "x": 400.0, "y": 290.0}
        self.assertTrue(c._blind_sweep_after_step(ctx, 50.0, obs, self._act, {"motion": True}))
        self.assertEqual(added, [((384.9, 278.4), 14.0)])
        self.assertTrue(c._preserve_obstacles_next)

        added.clear()
        c2, ctx2 = self._ctl(stuck_blind_sweep_inject_origin_enabled=False,
                             stuck_obstacle_radius_px=14.0)
        c2._navigator = _Nav()
        c2._navigator.dynamic_blocked = []
        c2._blind_sweep = {
            "origin": (384.9, 278.4),
            "pending": ("s",),
            "order": [],
            "tried": [],
            "target": "green3_chest_nw",
        }
        self.assertTrue(c2._blind_sweep_after_step(ctx2, 50.0, obs, self._act, {"motion": True}))
        self.assertEqual(added, [])


class B87FixesTests(unittest.TestCase):
    """2026-12-31 b87 复盘修复回归（含 D006 回退校验）。"""

    def _ctl(self, **overrides):
        cfg = dict(config.GLOBAL_ROUTE)
        cfg.update(overrides)
        c = GlobalRouteController(cfg=cfg, log=lambda *_: None)
        ctx = FakeCtx()
        return c, ctx

    @staticmethod
    def _act(ctx, label, gate, fn, *args, **kwargs):
        if not gate:
            return False
        fn(*args, **kwargs)
        return True

    def test_b87_config_defaults(self):
        gr = config.GLOBAL_ROUTE
        it = config.INTERACT
        self.assertTrue(gr["nightingale_reopen_map_enabled"])
        self.assertTrue(gr["door_verify_reject_worse_enabled"])
        self.assertEqual(gr["door_slide_extra_budget_sec"], 8.0)
        self.assertTrue(gr["stuck_blind_sweep_zero_move_esc_enabled"])
        self.assertTrue(it["chest_panel_badge_require_prior_chest_enabled"])

    def test_b87_nightingale_reopens_outdoor_map_and_d006(self):
        for enabled in (True, False):
            c, ctx = self._ctl(
                nightingale_emergency_enabled=True,
                nightingale_emergency_remain_sec=60.0,
                nightingale_reopen_map_enabled=enabled,
            )
            c._evac_mode = True
            c.phase = EXIT_OUTDOOR_WALK
            c._raid_deadline_at = 130.0
            c._map_open = True
            c._exit_outdoor_lost = 3
            reopened = []
            c._close_map_fn = lambda _ctx, _act: True
            c._open_map_bare = lambda _ctx, _act, _rd: (reopened.append(1) or True)
            with mock.patch("core.nightingale.try_nightingale_emergency_submit",
                            return_value={"status": "submitted"}):
                ok = c._maybe_nightingale_emergency(ctx, self._act, {"nav_map": True}, 100.0)
            self.assertTrue(ok)
            if enabled:
                self.assertEqual(reopened, [1])
                self.assertEqual(c._exit_outdoor_lost, 0)
            else:
                self.assertEqual(reopened, [])
                self.assertEqual(c._exit_outdoor_lost, 3)

    def test_b87_door_verify_rejects_worse_distance_and_d006(self):
        for enabled in (True, False):
            c, ctx = self._ctl(
                door_approach_verify=True,
                door_approach_verify_no_progress_break=True,
                door_verify_progress_px=3.0,
                door_verify_reject_worse_enabled=enabled,
                door_corner_slide_enabled=False,
                door_sweep_enabled=False,
                door_tight_approach_px=10.0,
            )
            c.phase = DOOR_OPEN
            c._door_stage = "approach"
            c._door_t0 = 100.0
            c._door_next_at = 0.0
            c._door_steps_left = 0
            c._door_target_canvas = (300.0, 400.0)
            c._door_verify_last_dist = 8.1
            c._open_map_fn = lambda _ctx, _act: True
            c._close_map_fn = lambda _ctx, _act: True
            c._locate = lambda _ctx: {"ok": True, "x": 313.9, "y": 400.0}
            c._tick_door_open(ctx, 101.0, self._act, {"motion": True, "nav_map": True},
                              types.SimpleNamespace(door={"present": False}))
            if enabled:
                self.assertEqual(c._door_steps_left, 0, "背门走远(8.1→13.9)应判无进展停止续逼近")
            else:
                self.assertGreater(c._door_steps_left, 0, "D006 关闭恢复旧 abs() 语义")

    def test_b87_door_slide_extends_deadline_and_d006(self):
        for extra_sec in (8.0, 0.0):
            c, ctx = self._ctl(
                door_corner_slide_enabled=True,
                door_corner_slide_steps=1,
                door_corner_slide_rounds=2,
                door_verify_progress_px=3.0,
                door_phase_timeout_sec=18.0,
                door_slide_extra_budget_sec=extra_sec,
                door_approach_step_sec=0.0,
            )
            c.phase = DOOR_OPEN
            c._door_stage = "approach"
            c._door_t0 = 100.0
            c._door_target_canvas = (300.0, 400.0)
            c._open_map_fn = lambda _ctx, _act: True
            c._close_map_fn = lambda _ctx, _act: True
            c._locate = lambda _ctx: {"ok": True, "x": 280.0, "y": 400.0}
            ok = c._door_corner_slide(ctx, self._act, 117.0, {"motion": True, "nav_map": True}, (260.0, 400.0))
            self.assertTrue(ok)
            self.assertEqual(c._door_extra_budget_sec, extra_sec)
            c._door_next_at = 999.0
            c._tick_door_open(ctx, 119.0, self._act, {"motion": True, "nav_map": True},
                              types.SimpleNamespace(door={"present": False}))
            if extra_sec > 0:
                self.assertEqual(c.phase, DOOR_OPEN, "顺延后 119s 不得超时")
            else:
                self.assertNotEqual(c.phase, DOOR_OPEN, "D006 关闭在 119s 仍超时")

    def test_b87_blind_sweep_zero_move_presses_esc_and_d006(self):
        for enabled, moved_x, expect_esc in (
            (True, 375.3, True),
            (True, 378.0, False),
            (False, 375.3, False),
        ):
            c, ctx = self._ctl(
                stuck_blind_sweep_enabled=True,
                stuck_blind_sweep_zero_move_esc_enabled=enabled,
            )
            c._map_open = True
            c._close_map_fn = lambda _ctx, _act: True
            taps = []
            ctx.inp = types.SimpleNamespace(
                key_tap=lambda k: taps.append(k),
                key_down=lambda *_: None,
                key_up=lambda *_: None,
            )
            c._blind_sweep = {
                "origin": (375.3, 377.4),
                "pending": ("w+d",),
                "order": [],
                "tried": [("s", 0.0), ("a", 0.0), ("d", 0.0)],
                "target": "green1_chest_sw",
            }
            obs = {"ok": True, "x": moved_x, "y": 377.4}
            c._blind_sweep_after_step(ctx, 60.0, obs, self._act,
                                      {"motion": True, "interact": True, "nav_map": True})
            self.assertEqual("esc" in taps, expect_esc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
