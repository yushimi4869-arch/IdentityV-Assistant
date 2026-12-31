# -*- coding: utf-8 -*-
"""P4 全局路线控制器：A* 选点 → 开图 WASD → 关图 Q 扫描 3D 搜刮 → 撤离。

设计纪律（与 `docs/context/HANDOFF_20261124_Step5_P4.md` §3.3 对齐）：
  · **只有 `tasks/states.py::_Base.act()` 一个动作出口**。本模块不 import
    `tasks.states`（避免环依赖），所有输入都通过 `tick(..., act, ready=...)` 注入；
  · 开图/关图复用 `core.nav.open_map/close_map` 的闭环；打开后点
    `MAP_UI["fullview"]`，并用 `(1086,539)` 钉位复核 toggle（疑似 myloc 时冷却后
    补切一次），最后 `move_cursor(cursor_safe_xy)`；
  · 开图态只允许 WASD；Q/转向/接近前必须 `core.nav.close_map` 确认已关图；
  · 失败有界：`fail_counts` + 单目标 `max_target_retries`；连续定位失败退回
    `FALLBACK_COOLDOWN` 让 `Explore` 走安全兜底，控制器零盲走。

离线可注入：`graph / aligner / map_reader / q_reader / navigator / clock /
open_map_fn / close_map_fn`。默认实现只在使用时惰性创建。
"""
from __future__ import annotations

import math
import os
import time

import config
from .motion import trigger_run_toggle

# ★ 201209 三层避障（Batch 3A · D006 可回退）：3D 地板/障碍物几何打分。
#   模块级安全 import：只依赖 cv2/numpy（Batch 1 已交付），失败时降级为 None，
#   旧路径不因新功能缺库而崩。
try:
    from core.obstacle_vision import (analyze_free_space,
                                      compute_map_open_direction,
                                      detect_low_obstacle,
                                      measure_step_motion,
                                      yaw_delta_deg)
except Exception:                                # noqa: BLE001
    analyze_free_space = None
    compute_map_open_direction = None
    detect_low_obstacle = None
    measure_step_motion = None
    yaw_delta_deg = None

# ★ 2026-12-30 b82（D006 可回退）：门前棕色木门侧偏面向视觉检测（只读复用）。
try:
    from core.gate_visual import measure_brown_gate
except Exception:                                # noqa: BLE001
    measure_brown_gate = None

# 相位名（不新增 State 子类，避免 selftest::test_state_reachability 的注册表约束）
NAV_OPEN = "NAV_OPEN"
NAV_OPEN_WAIT = "NAV_OPEN_WAIT"
NAV_WALK = "NAV_WALK"
NAV_CLOSE = "NAV_CLOSE"
Q_START = "Q_START"
Q_TRIGGER = "Q_TRIGGER"
Q_WAIT = "Q_WAIT"
Q_AIM = "Q_AIM"
Q_APPROACH = "Q_APPROACH"
Q_SWEEP = "Q_SWEEP"
Q_LOOT = "Q_LOOT"
Q_DONE = "Q_DONE"
DOOR_CHECK = "DOOR_CHECK"
DOOR_OPEN = "DOOR_OPEN"
STUCK_3D_ESCAPE = "STUCK_3D_ESCAPE"
EVAC_HANDOFF = "EVAC_HANDOFF"
FALLBACK_COOLDOWN = "FALLBACK_COOLDOWN"

# ---------- PC 出口门 → 室外返程 → Submit 闭环（2026-11-29 Step5/P4） ----------
# 用户确认的真机流程：exit 门处按 F 出楼 → 开图核验已到室外 → 沿 y=508 直线走到
# 最左侧准备房间 → 玩家圆形标记消失 → 关图交 Submit。⚠️ 准备房间打开地图时
# **同样是室外图**，唯一区别是「玩家圆形标记消失」，必须用 player 判据。
EXIT_DOOR = "EXIT_DOOR"
EXIT_OUTDOOR_CONFIRM = "EXIT_OUTDOOR_CONFIRM"
EXIT_OUTDOOR_WALK = "EXIT_OUTDOOR_WALK"
EXIT_SUBMIT_WAIT = "EXIT_SUBMIT_WAIT"
_EXIT_PHASES = (EXIT_DOOR, EXIT_OUTDOOR_CONFIRM, EXIT_OUTDOOR_WALK,
                EXIT_SUBMIT_WAIT)
# ★ 2026-11-30：原生「导航至出口」跟随相位（点按钮→关图→跟雷达箭头/眼睛走到门口）。
#   刻意**不**并入 _EXIT_PHASES：这是「走向门口」的行走段（同 NAV_WALK），途中怪会追打，
#   必须允许 _maybe_fight 介入；到门口交 EXIT_DOOR 后才进入不打断的出楼/室外/Submit 链。
EVAC_NATIVE = "EVAC_NATIVE"
# ★ 2026-12-03 Batch B2：紫箱「点击宝箱原生导航」兜底相位（CHEST_NATIVE）。
#   卡死在紫箱 A* 上时，点地图上紫箱自带的「导航」按钮 → 关图跟雷达箭头/眼睛走。
#   刻意**不**并入 _EXIT_PHASES：这是行走段（同 NAV_WALK），途中怪会追打，必须允许
#   _maybe_fight 介入；D006 回退键见 chest_native_*（enabled=False 恒不触发）。
CHEST_NATIVE = "CHEST_NATIVE"
# 准备房间「封缄柜」OCR 容错关键字（实拍 OCR 常把 4 字或 3 字缩读成「封柜」/「封缄柜」）
SAFEBOX_OCR_KEYS = ("封缄柜", "封柜", "封线柜", "缄柜")
# ★ 2026-12-08 b38：浮标被屏幕左缘裁掉时 OCR 只剩单字「箱」/「柜」。
#   只在 cx 很小（默认 80px）时作为兜底，仍必须命中紧邻右侧 F 徽章。
SAFEBOX_OCR_PARTIAL_KEYS = ("箱", "柜")


def _ctx_frame(ctx):
    frame = getattr(ctx, "frame", None)
    if frame is None and hasattr(ctx, "grab"):
        try:
            frame = ctx.grab()
        except Exception:
            frame = None
    return frame


def _motion(ctx):
    m = getattr(ctx, "motion", None)
    if m is None:
        raise RuntimeError("ctx.motion 不可用")
    return m


def _press_key(ctx, key="f"):
    """按一次交互键（90ms，与门相位同节奏）；必须由 `act` 闸调用。"""
    ctx.inp.key_tap(str(key), hold_ms=90)


def _hold_keys(ctx, keys, sec, release=True):
    """按住 WASD `sec` 秒；`release=True` 时**必松键**（默认，与旧版完全一致）。

    ★ 2026-12-07 b35 P0-1（D006 可回退）：`release=False` 供「行进间持续按住」——
      正常睡满后**不松键**（下一拍继续 move 换向/续拍），位移不中断；
      但异常/中断（`ok_exit=False`）一律 `finally` 松键，绝不粘键。
    """
    keys = [str(k).lower() for k in (keys or [])]
    fwd = 1 if "w" in keys else (-1 if "s" in keys else 0)
    stf = 1 if "d" in keys else (-1 if "a" in keys else 0)
    m = _motion(ctx)
    ok_exit = False
    try:
        if fwd or stf:
            m.move(forward=fwd, strafe=stf)
        deadline = time.monotonic() + max(0.0, float(sec))
        while time.monotonic() < deadline:
            time.sleep(min(0.03, max(0.0, deadline - time.monotonic())))
        ok_exit = True
    finally:
        if release or not ok_exit:
            try:
                m.stop()
            except Exception:
                pass


def _jump_move_keys(ctx, keys, sec):
    """b36 P0-1：低矮障碍跳跃越障——按住方向键的同时按 Space 跳跃，结束必松键。"""
    keys = [str(k).lower() for k in (keys or [])]
    fwd = 1 if "w" in keys else (-1 if "s" in keys else 0)
    stf = 1 if "d" in keys else (-1 if "a" in keys else 0)
    m = _motion(ctx)
    total = max(0.0, float(sec))
    ramp = min(0.06, total * 0.25)
    try:
        if fwd or stf:
            m.move(forward=fwd, strafe=stf)
        if ramp > 0.0:
            time.sleep(ramp)
        inp = getattr(ctx, "inp", None)
        tap = getattr(inp, "key_tap", None)
        if callable(tap):
            tap("space", hold_ms=90)
        rem = max(0.0, total - ramp)
        deadline = time.monotonic() + rem
        while time.monotonic() < deadline:
            time.sleep(min(0.03, max(0.0, deadline - time.monotonic())))
    finally:
        try:
            m.stop()
        except Exception:
            pass


def cap_calib_probe_sec(dur, reason, limit):
    """★ 2026-12-05 idv_b16_probe_approx（D006 可回退）：标定探针按键时长上限。

    `set_goal(reset_vectors=True)` 后首拍是单键探针（`calibrating_probe`），
    旧口径吃满 `step_sec`（1.05s）⇒ 真机 20:12:01「w 1.05s」一头撞进南墙。
    探针只需 `calib_min_px=10px` 位移即可单拍反解。
    `limit<=0` ⇒ 原样返回（逐字节旧行为）。
    """
    try:
        lim = float(limit)
    except (TypeError, ValueError):
        return dur
    if lim <= 0.0:
        return float(dur)
    if str(reason or "") != "calibrating_probe":
        return float(dur)
    return min(float(dur), lim)


def obs_is_approx(obs):
    """★ 同上：本拍位置是否来自「粗定位」（全览屏幕先验兜底，误差 30~40px）。

    只认 `_locate` 兜底分支打的显式 `approx=True`；`mode=="screen_prior"` 同样算。
    """
    if not isinstance(obs, dict):
        return False
    if obs.get("approx"):
        return True
    return str(obs.get("mode") or "") == "screen_prior"


class GlobalRouteController:
    """单实例相位机；所有外部依赖均可注入，默认走真实模块。"""

    def __init__(self, cfg=None, log=None, *, graph=None, aligner=None,
                 map_reader=None, q_reader=None, navigator=None, clock=None,
                 open_map_fn=None, close_map_fn=None,
                 landmark_reader=None, panel_reader=None,
                 countdown_reader=None,
                 map_hp_reader=None, bottom_hp_reader=None,
                 heal_cd_reader=None, door_prompt_reader=None,
                 run_icon_reader=None):
        c = dict(getattr(config, "GLOBAL_ROUTE", {}) or {})
        c.update(cfg or {})
        self.cfg = c
        self.log = log

        self._graph = graph
        self._aligner = aligner
        self._map_reader = map_reader
        self._q_reader = q_reader
        self._navigator = navigator
        self.clock = clock or time.time
        self._open_map_fn = open_map_fn
        self._close_map_fn = close_map_fn
        # PC 出口返程依赖：室外地图锚点定位 / 「导航至出口」按钮存在性（可注入，惰性构造）。
        self._landmark_reader = landmark_reader
        self._panel_reader = panel_reader
        # ★ 2026-12-03 批次1B：顶部「倒计时 mm:ss」读取器（可注入替身）；惰性构造。
        self._countdown_reader = countdown_reader
        # ★ 2026-12-03 154123（D006 可回退）：开图 NAV_WALK 低血监测——
        #   全览图左上角 `MapHpReader` / 关图后底部 `HpReader` 复查（可注入替身；惰性构造）。
        self._map_hp_reader = map_hp_reader
        self._bottom_hp_reader = bottom_hp_reader
        # ★ 2026-12-03 190633：右下角 E 技能冷却读取器（与 Explore 共享冷却闸；可注入替身）。
        self._heal_cd_reader = heal_cd_reader
        # ★ 2026-12-03（201113 打怪前开门）：门提示读取器（可注入替身；惰性构造）。
        self._door_prompt_reader = door_prompt_reader
        # ★ 2026-12-04 Step6 P0（D006 可回退）：左下角跑步图标读取器（可注入替身；惰性构造）。
        self._run_icon_reader = run_icon_reader
        self._map_hp_polled_at = 0.0
        self._map_hp_heal_until = 0.0
        self._stamina_reader = None
        self._obstacle_estimator = None
        self._door_policy = None
        _fight_cfg = dict(getattr(config, "FIGHT", {}) or {})
        # 局内 1~4 道具槽语义（武器/嗅盒/夜视）：模板匹配，地图关闭时读。
        self._inventory_reader = None
        self._inventory_last_at = 0.0
        self._inventory_last_desc = ""
        self._weapon_slot = None
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：本局最后一次**真实武器图标**
        #   认出的槽（weapon_confident=True）；猜测槽在开关关闭时不采纳，后续 read
        #   失败/猜错都沿用它。`_weapon_slot_trusted` 决定接战是否允许按槽位键。
        self._weapon_confident_slot = None
        self._weapon_slot_trusted = True
        self._weapon_guess_log_key = None
        self.weapon_guess_switch_enabled = bool(
            c.get("weapon_guess_switch_enabled",
                  _fight_cfg.get("weapon_guess_switch_enabled", False)))
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：无小雷达威胁解除滞回。
        #   >1 = 连续 N 拍无威胁才 `_end_fight_pending`；1 = 旧「一拍即解除」。
        self.fight_clear_confirm_ticks = max(
            1, int(c.get("fight_clear_confirm_ticks", 2) or 1))
        self._fight_clear_ticks = 0
        # P4 遇怪迎战：默认跟随 config.FIGHT["on"]；每次打怪回合后冷却。
        self.fight_on = bool(_fight_cfg.get("on", False))
        self.fight_trigger_px = float(_fight_cfg.get("p4_trigger_px", 120.0) or 0.0)
        self.fight_cooldown_sec = float(_fight_cfg.get("p4_cooldown_sec", 1.0) or 0.0)
        # 地图全览开着时若感知到近身威胁，先关图再迎战（可 D006 回退为 False）。
        self.fight_interrupt_map = bool(_fight_cfg.get("p4_interrupt_map", True))
        # ★ 2026-11-30 agent-6（改动B · D006）：大地图贴身红标保命出刀开关与贴身阈。
        self.p4_force_on_map_red = bool(_fight_cfg.get("p4_force_on_map_red", True))
        self.p4_map_red_close_px = float(
            _fight_cfg.get("p4_map_red_close_px", 22.0) or 0.0)
        # ★ 2026-12-01 lead（210342 问题③ · D006）：兜底强出刀须小雷达复证（可 c 覆盖便于测试）。
        # ★ 2026-12-03 164903：默认翻为 False —— `_detect_map_threat` 三道硬闸已封死
        #   210342 的 dist=0.0 3D 假阳；强制复证会让雕像房贴身怪一刀不出被秒杀。
        #   D006 回退：置 True 恢复必须小雷达二次复证。
        self.p4_force_on_map_red_require_radar = bool(c.get(
            "p4_force_on_map_red_require_radar",
            _fight_cfg.get("p4_force_on_map_red_require_radar", False)))
        self._fight_last_at = 0.0
        # ★ 2026-11-30 lead（bug③ · D006）：迎战锁总超时 → 怪永远徘徊时交还导航。
        #   0=关闭超时（旧行为，pending 只由威胁解除/出圈结束）。
        self.fight_giveup_sec = float(_fight_cfg.get("fight_giveup_sec", 25.0) or 0.0)
        self._fight_pending_since = 0.0
        # ★ 2026-11-25 真机：关图后若立刻走 NAV_OPEN，会在威胁还在时又把地图开回来。
        #   用 pending 锁把「关图 → 迎战 → 威胁解除」串起来，期间绝不重开图。
        self._fight_pending = False
        # ★ 2026-12-03 164903（门后/隔墙怪防无限空挥 · D006 可回退）：
        #   连续 N 刀 hit 的雷达半径都停在高位且极差很小 ⇒ 判隔门/隔墙空挥提前止损；
        #   迎战因超时/空挥放弃后写抑制窗，防「放弃 → 3s 后同一只怪立刻拉回」死循环。
        self.fight_blocked_giveup_hits = int(
            _fight_cfg.get("fight_blocked_giveup_hits", 4) or 0)
        self.fight_blocked_min_r = float(
            _fight_cfg.get("fight_blocked_min_r", 38.0) or 0.0)
        self.fight_blocked_r_span = float(
            _fight_cfg.get("fight_blocked_r_span", 8.0) or 0.0)
        self.fight_giveup_suppress_sec = float(
            _fight_cfg.get("fight_giveup_suppress_sec", 12.0) or 0.0)
        self.fight_giveup_emergency_r_px = float(
            _fight_cfg.get("fight_giveup_emergency_r_px", 28.0) or 0.0)
        self._fight_hit_radii = []
        self._fight_giveup_until = 0.0
        # ★ 2026-12-03 175228（大地图贴身红标盲挥封顶 · D006 可回退）：
        #   关图后小雷达无怪、仅大地图贴身红标兜底强出刀时，每轮迎战最多盲挥
        #   map_red_blind_max_hits 次，防怪已死/道具红标时无限空挥到 25s 超时；
        #   0=不封顶（旧行为）。支持构造 cfg 覆盖（与其他 FIGHT 字段一致）。
        self.map_red_blind_max_hits = max(0, int(
            c.get("map_red_blind_max_hits",
                  _fight_cfg.get("map_red_blind_max_hits", 2)) or 0))
        self._fight_map_red_hits = 0
        # ★ 2026-12-06 b29 P0-2（D006 可回退）：map_red 出刀前按大地图方位转向。
        #   True=保留 `_detect_map_threat` 的 bearing_deg（图像坐标，0=右/+90=下），
        #   迎战出刀前按它与视场锥差转向；False=旧行为（fallback 永远 bearing=None 盲挥）。
        self.map_red_turn_before_attack_enabled = bool(
            c.get("map_red_turn_before_attack_enabled",
                  _fight_cfg.get("map_red_turn_before_attack_enabled", True)))
        # 本轮迎战锁记下的大地图红标方位角（进锁时写、结束/撤离清零）。
        self._map_threat_bearing = None
        # ★ 2026-12-06 b28 P0-1（击杀后清过期大地图贴身红标 · D006 可回退）：
        #   本轮迎战小雷达真实命中刀数；>0 且下拍小雷达空 ⇒ 关图前记录的地图红标
        #   已过期（怪已被小雷达击杀），清除后走正常无威胁解除，零空挥。
        #   False = 恢复旧 b13 行为（_map_threat_triggered 永不在关图期刷新）。
        self.map_red_clear_after_radar_hit_enabled = bool(
            c.get("map_red_clear_after_radar_hit_enabled",
                  _fight_cfg.get("map_red_clear_after_radar_hit_enabled", True)))
        self._fight_radar_hits = 0
        # ★ 2026-12-03（201113 打怪前开门 · D006 可回退）：遇怪且同时检出未开启室内门
        #   `indoor_shut` 时先按 F 开门再迎战；False 回退旧行为。支持构造 cfg 覆盖。
        self.open_shut_door_before_fight_enabled = bool(
            c.get("open_shut_door_before_fight_enabled",
                  _fight_cfg.get("open_shut_door_before_fight_enabled", True)))
        self.fight_open_door_cd_sec = max(0.0, float(
            c.get("fight_open_door_cd_sec",
                  _fight_cfg.get("fight_open_door_cd_sec", 4.0)) or 0.0))
        self.fight_open_door_settle_sec = max(0.0, float(
            c.get("fight_open_door_settle_sec",
                  _fight_cfg.get("fight_open_door_settle_sec", 0.45)) or 0.0))
        self._fight_door_opened_at = 0.0
        # ★ 2026-12-16 b39（D006 可回退）：打怪放弃贴脸硬抑制 + 大地图红标零命中抑制。
        self.fight_giveup_block_close_enabled = bool(
            c.get("fight_giveup_block_close_enabled",
                  _fight_cfg.get("fight_giveup_block_close_enabled", True)))
        self.fight_giveup_close_suppress_sec = max(0.0, float(
            c.get("fight_giveup_close_suppress_sec",
                  _fight_cfg.get("fight_giveup_close_suppress_sec", 18.0)) or 0.0))
        self.map_threat_nohit_suppress_enabled = bool(
            c.get("map_threat_nohit_suppress_enabled",
                  _fight_cfg.get("map_threat_nohit_suppress_enabled", True)))
        self.map_threat_nohit_cd_sec = max(0.0, float(
            c.get("map_threat_nohit_cd_sec",
                  _fight_cfg.get("map_threat_nohit_cd_sec", 15.0)) or 0.0))
        self._last_hp_val = None
        self._fight_giveup_streak = 0
        self._fight_last_giveup_at = 0.0
        self._fight_hard_suppress_until = 0.0
        self._fight_hp_at_giveup = None
        self._map_threat_nohit_xy = None
        self._map_threat_nohit_until = 0.0
        # EntryNode 已经用真机标定出的 walker，需要继承；否则每次 set_goal 都从
        # 单键重新反解，遇到门/墙时容易把方向解反（本轮真机截图即此症状之一）。
        self._entry_walker_attached = False

        # 运行时节奏键全部在这里以字面量读取（tools/cfg_audit.py 可审计）
        self.open_wait_sec = float(c.get("open_wait_sec", 0.60) or 0.0)
        self.fullview_wait_sec = float(c.get("fullview_wait_sec", 0.50) or 0.0)
        self.view_retry_gap_sec = float(c.get("view_retry_gap_sec", 2.50) or 0.0)
        self.step_sec = float(c.get("step_sec", 1.05) or 0.0)
        self.settle_sec = float(c.get("settle_sec", 0.25) or 0.0)
        # ★ 2026-11-30 120625.log：全览覆盖层可能只画 UI/玩家盘、不画楼层纹理。
        #   D006：fullview_refresh_guard_enabled=False 完全跳过纹理二次闸。
        self.fullview_refresh_guard_enabled = bool(
            c.get("fullview_refresh_guard_enabled", True))
        self.fullview_min_room_sum = float(
            c.get("fullview_min_room_sum", 1000.0) or 0.0)
        self.fullview_min_floor_ratio = float(
            c.get("fullview_min_floor_ratio", 0.02) or 0.0)
        self.fullview_guard_max_retries = max(
            0, int(c.get("fullview_guard_max_retries", 2) or 0))
        # ★ 2026-12-07 b34（D006 可回退）：NAV_WALK `view=unknown` 的有界重试上限。
        #   旧行为每拍关图→NAV_OPEN 无限重开；<=0 逐字节旧行为（同 config 注释）。
        self.fullview_unknown_max_retries = max(
            0, int(c.get("fullview_unknown_max_retries", 2) or 0))
        self._fullview_unknown_retries = 0
        # ★ 2026-12-03 fix_210532 批次2（D006 可回退：indoor_entry_advance_enabled=False
        #   且 fullview_initial_min_floor_ratio=0 ⇒ 旧行为）：
        #   绿0 刚进楼「预走预转」+ 初始大厅雾豁免空图重开。
        self.fullview_initial_min_floor_ratio = float(
            c.get("fullview_initial_min_floor_ratio", 0.0045) or 0.0)
        self.indoor_entry_advance_enabled = bool(
            c.get("indoor_entry_advance_enabled", True))
        self.indoor_entry_forward_sec = float(
            c.get("indoor_entry_forward_sec", 1.15) or 0.0)
        self.indoor_entry_turn_deg = float(
            c.get("indoor_entry_turn_deg", 90.0) or 0.0)
        # ★ 2026-11-29 Step5/P4：分目标到达半径 + 近距自适应步长。
        #   D006 回退：adaptive_step_enabled=False 固定 step_sec；
        #   goal_arrive_px 改回 55.0 恢复旧到达带。
        self.goal_arrive_px = float(c.get("goal_arrive_px", 24.0) or 0.0)
        self.goal_arrive_room_px = float(c.get("goal_arrive_room_px", 45.0) or 0.0)
        self.exit_arrive_px = float(c.get("exit_arrive_px", 20.0) or 0.0)
        self.adaptive_step_enabled = bool(c.get("adaptive_step_enabled", True))
        self.step_min_sec = float(c.get("step_min_sec", 0.28) or 0.0)
        self.step_slowdown_px = float(c.get("step_slowdown_px", 48.0) or 0.0)
        # ★ 2026-12-04 Step6 提速②（直道不碎步）：直道共线净空前瞻配置（D006 回退见 config.py）。
        self.adaptive_step_straight_lookahead_enabled = bool(
            c.get("adaptive_step_straight_lookahead_enabled", True))
        self.adaptive_step_turn_deg = float(
            c.get("adaptive_step_turn_deg", 28.0) or 0.0)
        self.straight_step_sec = float(c.get("straight_step_sec", 1.35) or 0.0)
        self.straight_step_min_dist_px = float(
            c.get("straight_step_min_dist_px", 75.0) or 0.0)
        self.cursor_safe_xy = tuple(c.get("cursor_safe_xy", (960, 120)) or (960, 120))
        self.map_chest_intercept = bool(c.get("map_chest_intercept", True))
        self.map_chest_dedup_px = float(c.get("map_chest_dedup_px", 35.0) or 0.0)
        # ★ 2026-11-30 lead（bug② 紫箱略过 · D006）：圆点假阳守卫/锚点吸附/紧到达/未开箱重试/
        #   扫视退步/patrol兜底Q/q_empty抓帧。全部 False/0 即逐字回到旧行为。
        self.map_chest_dot_guard_enabled = bool(
            c.get("map_chest_dot_guard_enabled", True))
        self.map_chest_dot_exclude_px = float(
            c.get("map_chest_dot_exclude_px", 14.0) or 0.0)
        self.map_chest_min_dist_px = float(
            c.get("map_chest_min_dist_px", 6.0) or 0.0)
        self.map_chest_anchor_snap_enabled = bool(
            c.get("map_chest_anchor_snap_enabled", False))
        self.map_chest_anchor_snap_px = float(
            c.get("map_chest_anchor_snap_px", 25.0) or 0.0)
        self.map_chest_arrive_px = float(
            c.get("map_chest_arrive_px", 8.0) or 0.0)
        self.chest_unlooted_retry_enabled = bool(
            c.get("chest_unlooted_retry_enabled", True))
        self.chest_q_fail_retry_max = int(
            c.get("chest_q_fail_retry_max", 1) or 0)
        self.q_sweep_step_back_enabled = bool(
            c.get("q_sweep_step_back_enabled", True))
        self.q_sweep_backoff_sec = float(
            c.get("q_sweep_backoff_sec", 0.25) or 0.0)
        self.patrol_anchor_q_fallback_enabled = bool(
            c.get("patrol_anchor_q_fallback_enabled", True))
        self.q_empty_snap_enabled = bool(c.get("q_empty_snap_enabled", True))
        # ★ 2026-11-30 绿3.5 房中房子路线（用户口径：无门交互、唯一出入口防困）。
        self.green35_subroute_enabled = bool(
            c.get("green35_subroute_enabled", True))
        # ★ 2026-12-03 批次1A：兜底默认对齐用户手绘绿3 左上房中房与东墙竖线门洞
        #   （D006 回退：(470.0,95.0,540.0,160.0)/(541.9,107.6)）。
        #   ★ 批次2：与 config 同步真实玻璃南墙 y=120 与东墙真门洞 (522,105)。
        self.green35_rect = tuple(
            c.get("green35_rect", (454.0, 94.0, 514.0, 120.0)) or ())
        _gate = c.get("green35_gate_xy", (522.0, 105.0)) or (522.0, 105.0)
        try:
            self.green35_gate_xy = (float(_gate[0]), float(_gate[1]))
        except Exception:                            # noqa: BLE001
            self.green35_gate_xy = (522.0, 105.0)
        # ★ 2026-12-03 批次2：到门洞航点判到半径 10px（D006 回退：0 = 旧无额外收紧）。
        self.green35_gate_arrive_px = float(
            c.get("green35_gate_arrive_px", 10.0) or 0.0)
        self.green35_stuck_sec = float(
            c.get("green35_stuck_sec", 45.0) or 0.0)
        # ★★★ 2026-12-07 b31 P0-1（D006 可回退）：**迎战锁期间暂停目标超时计时** ★★★
        #   见 config.GLOBAL_ROUTE 同名注释：`_end_fight_pending()` 里按实际迎战时长
        #   顺延本目标 `_target_t0`（单目标累计上限
        #   `target_timeout_fight_pause_max_sec`，<=0 不限）。
        #   运行态 `_target_fight_paused_sec` 在 reset / `_next_target()` / 目标起算处清零。
        self.target_timeout_pause_on_fight_enabled = bool(
            c.get("target_timeout_pause_on_fight_enabled", True))
        self.target_timeout_fight_pause_max_sec = float(
            c.get("target_timeout_fight_pause_max_sec", 120.0) or 0.0)
        self._target_fight_paused_sec = 0.0
        # 兜底初始化（reset() 亦赋值）：`_end_fight_pending` 可能在 reset 前被调用。
        self._target_t0 = 0.0
        # ★ 2026-12-04 215651（D006 可回退）：绿3.5 困房级联 + 紫箱增量下限 4 键。
        #   chest_confirm_min_purple_delta：交接增量 < 该值 → 不占紫箱配额（0=旧行为）；
        #   green35_exit_recovery_enabled/max：green35_exit 卡死先强制重试退出；
        #   same_spot_cascade_break_enabled：同点连环跳过熔断 → 清障+强制带转角逃生。
        self.chest_confirm_min_purple_delta = float(
            c.get("chest_confirm_min_purple_delta", 5000.0) or 0.0)
        self.green35_exit_recovery_enabled = bool(
            c.get("green35_exit_recovery_enabled", True))
        self.green35_exit_recovery_max = int(
            c.get("green35_exit_recovery_max", 3) or 0)
        self.same_spot_cascade_break_enabled = bool(
            c.get("same_spot_cascade_break_enabled", True))
        self.chest_unlooted_reopen_map_enabled = bool(
            c.get("chest_unlooted_reopen_map_enabled", True))
        # ★ 2026-12-01 lead（210342 三问题 · D006）：门无进展中断/门附近禁落圆/Q交接不立刻looted。
        self.door_approach_verify_no_progress_break = bool(
            c.get("door_approach_verify_no_progress_break", True))
        self.door_verify_progress_px = float(
            c.get("door_verify_progress_px", 3.0) or 0.0)
        self.door_verify_reject_worse_enabled = bool(
            c.get("door_verify_reject_worse_enabled", True))
        self.door_slide_extra_budget_sec = float(
            c.get("door_slide_extra_budget_sec", 8.0) or 0.0)
        self.door_stuck_inject_enabled = bool(
            c.get("door_stuck_inject_enabled", False))
        self.door_stuck_near_px = float(
            c.get("door_stuck_near_px", 120.0) or 0.0)
        self.q_loot_mark_looted_enabled = bool(
            c.get("q_loot_mark_looted_enabled", False))
        self._door_verify_last_dist = None
        # ★ 2026-12-04 223804：门框角侧滑运行态（计数/追加预算/侧别翻转；
        #   门相位开始、reset、request_evac 清零，口径同现有 door 运行态）。
        self._door_slide_rounds = 0
        self._door_slide_extra = 0
        self._door_extra_budget_sec = 0.0
        self._door_slide_flip = 0
        self._chest_retry = {}
        self._q_empty_snapped = False
        self._pending_unlooted_chests = []
        self._green35_active = False
        self._green35_chest_tid = None
        self._green35_chest_xy = None
        self._green35_exit_pending = False
        # ★ 215651：green35_exit 强制重试计数 / 一次性强制带转角逃生标志（reset 清零）。
        self._green35_exit_retries = 0
        self._escape_force_turn_once = False
        self._green35_stage_t0 = 0.0
        self.purple_chest_priority = bool(c.get("purple_chest_priority", True))
        self.purple_chest_max = int(c.get("purple_chest_max", 2) or 2)
        # ★ 2026-12-02 184617（紫箱双箱保障 + 雕像背包确认 · D006 可回退）：
        #   背包价值增量确认开箱 / 去重配额（同一箱不重复烧槽位）/ 阈值撤离须先开满两只。
        self.chest_bag_looted_confirm_enabled = bool(
            c.get("chest_bag_looted_confirm_enabled", True))
        self.chest_bag_looted_min_delta = float(
            c.get("chest_bag_looted_min_delta", 1000) or 0.0)
        self.chest_distinct_quota_enabled = bool(
            c.get("chest_distinct_quota_enabled", True))
        # ★ 2026-12-05 fix012126（插队名额按确认开箱消耗 · D006 可回退）：
        #   名额上限仍 purple_chest_max；失败（超时/重试耗尽/卡死放弃）归还，
        #   同箱补插队不耗名额的 184617 旧逻辑保留。False = 旧按插队次数逐字节。
        self.chest_intercept_quota_counts_confirmed = bool(
            c.get("chest_intercept_quota_counts_confirmed", True))
        self.statue_bag_delta_confirm_enabled = bool(
            c.get("statue_bag_delta_confirm_enabled", True))
        self.statue_bag_delta_min = float(
            c.get("statue_bag_delta_min", 5000) or 0.0)
        self.evac_require_two_chests_enabled = bool(
            c.get("evac_require_two_chests_enabled", True))
        # ★ 2026-12-03（撤离双保险 · D006）：阈值撤离另须缪斯盒；闭环提前撤离按确认紫箱数。
        #   False/False = 恢复 184617 旧行为。
        self.evac_require_muse_enabled = bool(
            c.get("evac_require_muse_enabled", True))
        self.room_loop_evac_require_confirmed_chests = bool(
            c.get("room_loop_evac_require_confirmed_chests", True))
        self.evac_defer_min_remaining_budget_sec = float(
            c.get("evac_defer_min_remaining_budget_sec", 90.0) or 0.0)
        # ★ 2026-12-03 批次1B（真实对局倒计时撤离闸 · D006）：
        #   raid_countdown_evac_enabled=False = 整条闸关闭，逐字退回旧本地预算判据；
        #   poll/threshold/hard 任一置 0 亦逐项回退。倒计时是真实剩余时间，比本地计时权威。
        self.raid_countdown_evac_enabled = bool(
            c.get("raid_countdown_evac_enabled", True))
        self.raid_countdown_poll_sec = float(
            c.get("raid_countdown_poll_sec", 15.0) or 0.0)
        self.raid_countdown_threshold_evac_sec = float(
            c.get("raid_countdown_threshold_evac_sec", 210.0) or 0.0)
        self.raid_countdown_hard_evac_sec = float(
            c.get("raid_countdown_hard_evac_sec", 165.0) or 0.0)
        self.nightingale_emergency_enabled = bool(
            c.get("nightingale_emergency_enabled", True))
        self.nightingale_emergency_remain_sec = float(
            c.get("nightingale_emergency_remain_sec", 60.0) or 0.0)
        self.nightingale_emergency_icon_threshold = float(
            c.get("nightingale_emergency_icon_threshold", 0.78) or 0.78)
        self.nightingale_emergency_max_tries = max(
            1, int(c.get("nightingale_emergency_max_tries", 1) or 1))
        self.nightingale_reopen_map_enabled = bool(
            c.get("nightingale_reopen_map_enabled", True))
        self._nightingale_done = False
        self._nightingale_tries = 0
        # 倒计时锚点（真实剩余秒 → 本地时钟绝对 deadline）与轮询节流时间；reset 清零。
        self._raid_deadline_at = None
        self._countdown_polled_at = 0.0
        self.chest_scan_interval_sec = float(
            c.get("chest_scan_interval_sec", 1.5) or 0.0)
        self.purple_chest_exclude_rects = tuple(
            tuple(float(v) for v in r)
            for r in (c.get("purple_chest_exclude_rects", ()) or ())
            if len(r) == 4
        )
        self.muse_priority = bool(c.get("muse_priority", True))
        # ★ 2026-11-25 轻量房间闭环：默认关，D006。开启后只把 loot_targets 当
        #   房间锚点，普通锚点到达即推进（地图不关、不 Q），命中的紫箱再插队；
        #   固定槽位/雕像仍保留一次关图收口。
        self.room_loop = bool(c.get("room_loop_enabled", False))
        self.room_loop_anchor_timeout_sec = float(
            c.get("room_loop_anchor_timeout_sec", 20.0) or 0.0)
        self.room_loop_first_anchor_timeout_sec = float(c.get("room_loop_first_anchor_timeout_sec", 135.0) or 0.0)
        self.room_loop_q_timeout_sec = float(
            c.get("room_loop_q_timeout_sec", 75.0) or 0.0)
        self.room_loop_chest_timeout_sec = float(
            c.get("room_loop_chest_timeout_sec", 90.0) or 0.0)
        self.room_loop_max_target_retries = int(
            c.get("room_loop_max_target_retries", 2) or 2)
        self.room_loop_q_targets = frozenset(
            str(x) for x in (c.get("room_loop_q_targets", ()) or ()))
        # 2026-11-27 MVP：只跑 2~3 个已知箱子锚点；默认关，由启动器显式开启。
        self.simple_route = bool(c.get("simple_route_enabled", False))
        self.simple_loot_targets = tuple(
            c.get("simple_loot_targets",
                  ("random_chest_green1", "wood_1", "wood_2")) or ())
        self.purple_patrol_route_enabled = bool(
            c.get("purple_patrol_route_enabled", False))
        self.purple_patrol_targets = tuple(
            c.get("purple_patrol_targets", ()) or ())
        # ★ 2026-12-04 174549（配额补猎 · D006）：锚点尽且紫箱配额未满 → 按巡检锚点
        #   补猎 ≤N 房 Q 扫；False = 逐字节回退旧 `request_evac("loot_done")` 直撤。
        self.chest_quota_hunt_enabled = bool(
            c.get("chest_quota_hunt_enabled", True))
        self.chest_quota_hunt_min_remain_sec = float(
            c.get("chest_quota_hunt_min_remain_sec", 240.0) or 0.0)
        self.chest_quota_hunt_budget_sec = float(
            c.get("chest_quota_hunt_budget_sec", 90.0) or 0.0)
        self.chest_quota_hunt_abundant_extend_sec = max(
            0.0, float(c.get("chest_quota_hunt_abundant_extend_sec", 90.0) or 0.0))
        self.chest_quota_hunt_max_rooms = int(
            c.get("chest_quota_hunt_max_rooms", 4) or 0)
        # ★ 2026-12-05 fix012126（补猎图标优先 · D006 可回退）：
        #   先注入「已插队但未开箱」账本里的箱坐标，剩余名额再按巡检锚点兜底；
        #   曾被 skip(stuck) 一次的锚点不再被 _failed 排除。False = 旧纯锚点逐字节。
        self.chest_hunt_icon_first = bool(
            c.get("chest_hunt_icon_first", True))
        # ★★★ 2026-12-07 b31 P0-2（D006 可回退）：**配额补猎智能候选过滤** ★★★
        #   见 config.GLOBAL_ROUTE 同名注释：排除非容器锚点 / 已开箱房间降序 /
        #   无图标来源的锚点补猎不重试。False = 逐字节旧 `_maybe_start_chest_hunt`。
        self.chest_hunt_filter_smart_enabled = bool(
            c.get("chest_hunt_filter_smart_enabled", True))
        self.chest_hunt_exclude_ids = tuple(
            str(x) for x in (c.get("chest_hunt_exclude_ids",
                                   ("statue", "green2_pass")) or ()))
        self.chest_hunt_looted_room_deprioritize_enabled = bool(
            c.get("chest_hunt_looted_room_deprioritize_enabled", True))
        self.chest_hunt_no_retry_enabled = bool(
            c.get("chest_hunt_no_retry_enabled", True))
        # ★ 2026-12-04 194501（复盘双修复＋同区提速闸 · D006 可回退）：
        #   三开关 False 时交接去重跳过、`_eff_stuck_params` 逐字节返回基线旧值。
        self.chest_handoff_dedup_enabled = bool(
            c.get("chest_handoff_dedup_enabled", True))
        self.evac_time_pressure_enabled = bool(
            c.get("evac_time_pressure_enabled", True))
        self.evac_time_pressure_remain_sec = float(
            c.get("evac_time_pressure_remain_sec", 240.0) or 0.0)
        self.evac_pressure_stuck_sec = float(
            c.get("evac_pressure_stuck_sec", 2.5) or 0.0)
        self.evac_pressure_replan_max = int(
            c.get("evac_pressure_replan_max", 1) or 0)
        self.evac_pressure_door_max = int(
            c.get("evac_pressure_door_max", 1) or 0)
        self.stuck_tuning_enabled = bool(
            c.get("stuck_tuning_enabled", True))
        self.stuck_replan_sec = float(c.get("stuck_replan_sec", 4.5) or 0.0)
        self.stuck_replan_px = float(c.get("stuck_replan_px", 5.0) or 0.0)
        self.stuck_side_step_sec = float(c.get("stuck_side_step_sec", 0.45) or 0.0)
        # ★ 143153 C（高烛台/右墙卡死 · D006）：受阻偏右且落入口矩形 → 往左 a + 往前 w。
        self.stuck_prefer_left_forward_enabled = bool(
            c.get("stuck_prefer_left_forward_enabled", True))
        self.stuck_prefer_left_rect = tuple(
            c.get("stuck_prefer_left_rect", (290, 480, 360, 570)) or ())
        self.stuck_replan_max = int(c.get("stuck_replan_max", 3) or 3)
        self.stuck_reset_move_px = float(c.get("stuck_reset_move_px", 25.0) or 0.0)
        # ★ 2026-11-30：目标进展闸——位移达标且确实更接近目标才算真脱困（防家具震荡误清零）。
        self.stuck_reset_requires_progress = bool(
            c.get("stuck_reset_requires_progress", True))
        self.stuck_reset_progress_px = float(
            c.get("stuck_reset_progress_px", 8.0) or 0.0)
        # ★ 2026-12-05 fix012126（箱点家具口袋清圆 · D006 可回退）：
        #   追 `map_chest_*` 时「进展闸续保家具圆」累计 ≥ min_gate ⇒ 清除/收缩
        #   圆心落在箱目标点 radius 内的动态注入圆（墙/静态/persistent 不动）。
        #   False = 逐字节旧行为（续保家具圆继续绕圈）。
        self.chest_pocket_clear_enabled = bool(
            c.get("chest_pocket_clear_enabled", True))
        self.chest_pocket_clear_radius_px = float(
            c.get("chest_pocket_clear_radius_px", 45.0) or 0.0)
        self.chest_pocket_clear_min_gate = max(
            1, int(c.get("chest_pocket_clear_min_gate", 2) or 1))
        self.stuck_box_sec = float(c.get("stuck_box_sec", 10.0) or 0.0)
        self.stuck_box_px = float(c.get("stuck_box_px", 20.0) or 0.0)
        # ★ 2026-12-05 idv_b14_mapview_alignment（C · D006 可回退）：
        #   同一路点连续 stall_ticks 拍「位移≥8px 但到该路点距离不降」且贴到
        #   ≤near_px → wp_idx 前进 1（每 goal 最多 max_per_goal 次，终点不适用）。
        self.wp_advance_when_blocked = bool(
            c.get("wp_advance_when_blocked", True))
        _wp_max = c.get("wp_advance_max_per_goal", 3)
        try:
            self.wp_advance_max_per_goal = max(
                0, int(3 if _wp_max is None else _wp_max))
        except (TypeError, ValueError):
            self.wp_advance_max_per_goal = 3
        _wp_ticks = c.get("wp_advance_stall_ticks", 2)
        try:
            self.wp_advance_stall_ticks = max(
                1, int(2 if _wp_ticks is None else _wp_ticks))
        except (TypeError, ValueError):
            self.wp_advance_stall_ticks = 2
        _wp_near = c.get("wp_advance_near_px", 16.0)
        try:
            self.wp_advance_near_px = max(
                0.0, float(16.0 if _wp_near is None else _wp_near))
        except (TypeError, ValueError):
            self.wp_advance_near_px = 16.0
        # ★ 2026-12-05 idv_b16_probe_approx（真机 2008 局 · D006 可回退）：
        #   ① 标定探针限时：`set_goal` 后首拍的单键探针旧口径按完整 step_sec（1.05s）
        #      下发，20:12:01 实测「w 1.05s」从 entry 房 (1067,771) 一头撞进南墙并
        #      漂 41px，随后 MapAlign 在迷雾小图上失配（score=0.190）、粗定位又跳 37px。
        #      探针只需 calib_min_px=10px 位移即可反解 ⇒ 压到 0.60s（≈14~18px 稳走）。
        #      D006 回退：calib_probe_sec=0.0 ⇒ 旧完整步长。
        _probe = c.get("calib_probe_sec", 0.60)
        try:
            self.calib_probe_sec = max(0.0, float(0.60 if _probe is None else _probe))
        except (TypeError, ValueError):
            self.calib_probe_sec = 0.60
        # ★ 2026-12-06（b23 · D006 可回退）：标定期暂停卡死计时。
        #   探针分散在 0.60s 单键段，单拍位移天然小；旧版会在标定第 1 拍就判卡死
        #   并弃锚点，打断标定。False = 逐字节旧行为。
        _spc = c.get("stuck_pause_during_calib_enabled", True)
        self.stuck_pause_during_calib_enabled = bool(
            True if _spc is None else _spc)
        # ★★★ 2026-12-06（b25 · D006 可回退）：**零步禁判卡死** ★★★
        #   见 `config.GLOBAL_ROUTE` 同名注释：`NAV_WALK` 成功 `_set_goal(obs)` 后
        #   置位 `_stuck_awaiting_first_step`，实际经 `act(...)` 发出一次 WASD 后清零；
        #   等待期间 `_maybe_replan_stuck` 只刷新基线、绝不判「位置未变」/弃锚点。
        #   置位只在 NAV_WALK 的 `_need_goal` 分支，直调 `_set_goal()+_maybe_replan_stuck()`
        #   的既有单测不受影响。False = 逐字节旧行为。
        _stsa = c.get("stuck_require_step_since_anchor_enabled", True)
        self.stuck_require_step_since_anchor_enabled = bool(
            True if _stsa is None else _stsa)
        # 运行态：本 goal 尚未真正迈出第 1 步（`reset()`/`request_evac()` 清零）。
        self._stuck_awaiting_first_step = False
        # ★ 2026-12-06（b18 · D006 可回退）：标定死锁强脱离。
        #   见 `config.GLOBAL_ROUTE` 同名注释：同点连续 2 次 calibration_failed 后
        #   先长后退/转身前移脱离，再重新标定；False = 逐字节旧行为。
        _cdb = c.get("calib_deadlock_breakout_enabled", True)
        self.calib_deadlock_breakout_enabled = bool(
            True if _cdb is None else _cdb)
        try:
            self.calib_deadlock_px = max(
                1.0, float(c.get("calib_deadlock_px", 12.0)))
        except (TypeError, ValueError):
            self.calib_deadlock_px = 12.0
        try:
            self.calib_breakout_sec = max(
                0.2, float(c.get("calib_breakout_sec", 1.2)))
        except (TypeError, ValueError):
            self.calib_breakout_sec = 1.2
        try:
            self.calib_breakout_max = max(
                1, int(c.get("calib_breakout_max", 3)))
        except (TypeError, ValueError):
            self.calib_breakout_max = 3
        # ★ 2026-12-13 P1（D006 可回退）：脱困手段扩展开关。见 `config.GLOBAL_ROUTE`
        #   同名注释：斜向滑墙（s+a / s+d）与 180° 掉头长走各一个开关，False 即旧两手。
        self.calib_breakout_diag_enabled = bool(
            c.get("calib_breakout_diag_enabled", True))
        self.calib_breakout_uturn_enabled = bool(
            c.get("calib_breakout_uturn_enabled", True))
        self.calib_deadlock_esc_enabled = bool(
            c.get("calib_deadlock_esc_enabled", True))
        self.calib_deadlock_esc_max = max(
            0, int(c.get("calib_deadlock_esc_max", 2) or 0))
        self._calib_dead = None
        #   ② 粗定位（全览屏幕先验）参与卡死链的危险动作：位置误差可达 30~40px，
        #      20:12:14 据此在 (311,511) 注入「家具圆」r14，实际玩家在 (351,508)，
        #      A* 从此绕不存在的障碍 ⇒ 连刷「位移但未更接近」 ⇒ 20:12:42 弃锚点、
        #      绿1 三箱全丢。True = approx 拍不注圆、不弃锚点（改重开图再精定位）。
        #      D006 回退：两项 False ⇒ 逐字节旧行为。
        self.stuck_approx_skip_inject = bool(
            c.get("stuck_approx_skip_inject", True))
        self.stuck_approx_skip_abandon = bool(
            c.get("stuck_approx_skip_abandon", True))
        # ★ 2026-12-04 210844（D006 可回退）：净进展乒乓看门狗——窗内净接近不足且
        #   累计位移不小（24px 往返 75s 空转，位置/box 判据都不触发）→ 视同卡死。
        #   False = 旧仅位置/box 判定（hist 仍记 4 元组，判定短路）。
        self.stuck_net_progress_enabled = bool(
            c.get("stuck_net_progress_enabled", True))
        self.stuck_net_progress_sec = max(
            0.0, float(c.get("stuck_net_progress_sec", 12.0) or 0.0))
        self.stuck_net_progress_px = max(
            0.0, float(c.get("stuck_net_progress_px", 15.0) or 0.0))
        # ★ 2026-12-02 201209 三层避障（Batch 3A · D006 可回退）：卡死分级 → 3D 逃生。
        #   False = 完全沿用旧版「后退 + 侧移 + 重规划」盲退（逐字节等价）。
        self.stuck_3d_escape_enabled = bool(
            c.get("stuck_3d_escape_enabled", True))
        _trig = c.get("stuck_3d_trigger_replan", 2)
        try:
            self.stuck_3d_trigger_replan = max(
                1, int(2 if _trig is None else _trig))
        except (TypeError, ValueError):
            self.stuck_3d_trigger_replan = 2
        self.stuck_3d_narrow_escalate = bool(
            c.get("stuck_3d_narrow_escalate", True))
        self.stuck_3d_same_spot_px = float(
            c.get("stuck_3d_same_spot_px", 24.0) or 0.0)
        _probes = c.get("stuck_3d_max_probes", 3)
        try:
            self.stuck_3d_max_probes = max(
                1, int(3 if _probes is None else _probes))
        except (TypeError, ValueError):
            self.stuck_3d_max_probes = 3
        self.stuck_3d_step_sec = float(c.get("stuck_3d_step_sec", 0.65) or 0.0)
        self.stuck_3d_backoff_sec = float(
            c.get("stuck_3d_backoff_sec", 0.35) or 0.0)
        self.stuck_3d_timeout_sec = float(
            c.get("stuck_3d_timeout_sec", 10.0) or 0.0)
        self.stuck_3d_min_flow_px = float(
            c.get("stuck_3d_min_flow_px", 1.2) or 0.0)
        self.stuck_3d_center_blocked_th = float(
            c.get("stuck_3d_center_blocked_th", 0.34) or 0.0)
        self.stuck_3d_door_check_enabled = bool(
            c.get("stuck_3d_door_check_enabled", True))
        # ★ 2026-12-06 b27（D006 可回退）：`STUCK_3D_ESCAPE` 转向/前探重抓帧后补检
        #   3D 门提示（详见 config.GLOBAL_ROUTE 同名注释）。False = 只在顶部查一次。
        self.stuck_3d_door_check_after_step_enabled = bool(
            True if c.get("stuck_3d_door_check_after_step_enabled", True) is None
            else c.get("stuck_3d_door_check_after_step_enabled", True))
        # ★ 2026-12-20 b49（D006 可回退）：同点连环卡死 → 关图盲扫八向（地图实测位移）。
        self.stuck_blind_sweep_enabled = bool(
            c.get("stuck_blind_sweep_enabled", True))
        self.stuck_blind_sweep_hold_sec = float(
            c.get("stuck_blind_sweep_hold_sec", 0.9) or 0.0)
        self.stuck_blind_sweep_min_px = float(
            c.get("stuck_blind_sweep_min_px", 8.0) or 0.0)
        self.stuck_blind_sweep_cooldown_sec = float(
            c.get("stuck_blind_sweep_cooldown_sec", 25.0) or 0.0)
        self.stuck_blind_sweep_inject_origin_enabled = bool(
            c.get("stuck_blind_sweep_inject_origin_enabled", True))
        self.stuck_blind_sweep_zero_move_esc_enabled = bool(
            c.get("stuck_blind_sweep_zero_move_esc_enabled", True))
        self._blind_sweep = None
        self._blind_sweep_done_at = 0.0
        self.door_gate_press_entry = bool(c.get("door_gate_press_entry", True))
        self.door_entry_gate_y_min = float(
            c.get("door_entry_gate_y_min", 460.0) or 0.0)
        self._muse_done = False
        self.door_check_radius_px = float(c.get("door_check_radius_px", 35.0) or 0.0)
        self.door_check_cd_sec = float(c.get("door_check_cd_sec", 15.0) or 0.0)
        # ---------- 主动开门（用户 2026-11-24：门挡路线必须先关图按 F） ----------
        self.door_scan_enabled = bool(c.get("door_scan_enabled", True))
        self.door_map_trigger_px = float(c.get("door_map_trigger_px", 72.0) or 0.0)
        self.door_on_route_px = float(c.get("door_on_route_px", 30.0) or 0.0)
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：前向路点前瞻。wp[0] 几乎压在
        #   玩家身上时旧「玩家→下一路点」线段退化成零长度，任意方向都算前方；改为跳过
        #   距玩家 < door_route_lookahead_px 的首路点，取更前方路点判门。<=0 = 逐字节旧行为。
        self.door_route_lookahead_px = float(
            c.get("door_route_lookahead_px", 12.0) or 0.0)
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：全览门扫描只认大地图面板 ROI，
        #   排除小地图/左背景黄条假门；同时放开 PC 全览小尺度低饱和细黄线门阈值。
        #   两开关全 False = 逐字节旧全屏扫 + 旧阈值。
        self.door_scan_map_roi_enabled = bool(
            c.get("door_scan_map_roi_enabled", True))
        self.door_scan_small_scale_relax_enabled = bool(
            c.get("door_scan_small_scale_relax_enabled", True))
        self.door_near_px = float(c.get("door_near_px", 120.0) or 0.0)
        self.door_stall_px = float(c.get("door_stall_px", 5.0) or 0.0)
        self.door_stall_ticks = int(c.get("door_stall_ticks", 2) or 2)
        # ★ 2026-12-04 210844（D006）：stall 只是「附近有门节点」的纯假设，进门相位前
        #   要求全览最近读数有路线前方关门图标（复用 map 分支同一 helper）；False=旧纯假设。
        self.door_stall_require_icon_enabled = bool(
            c.get("door_stall_require_icon_enabled", True))
        # ★ 2026-12-06 b27（D006 可回退）：玩家黄盘物理遮挡全览门图标豁免半径
        #   （详见 config.GLOBAL_ROUTE 同名注释）；0.0 = 关闭豁免（逐字节旧行为）。
        self.door_stall_occluded_px = float(
            16.0 if c.get("door_stall_occluded_px", 16.0) is None
            else c.get("door_stall_occluded_px", 16.0))
        # ★ 2026-12-03 190633：停滞兜底找门最大距离（收紧，防被 40px 外远门拉进开门相位；
        #   D006 0.0 ⇒ 退回 door_near_px 旧行为）。
        self.door_stall_max_dist_px = max(
            0.0, float(c.get("door_stall_max_dist_px", 28.0) or 0.0))
        # ★ 2026-12-05 idv_b15_stall_door_icon（D006 可回退）：卡死点旁的全览关门图标
        #   直接开门（图节点没登记该门时的第二兜底）。开关关 / 距离 0 ⇒ 旧行为。
        self.door_stall_icon_enabled = bool(
            c.get("door_stall_icon_enabled", True))
        self.door_stall_icon_px = max(
            0.0, float(c.get("door_stall_icon_px", 28.0) or 0.0))
        self.door_max_count = int(c.get("door_max_count", 20) or 20)
        # ★ 2026-12-06 b27（D006 可回退）：开门上限改按门位聚簇计数（详见
        #   config.GLOBAL_ROUTE 同名注释）；False = `_door_open_count` 整局全局锁。
        self.door_max_per_spot_enabled = bool(
            True if c.get("door_max_per_spot_enabled", True) is None
            else c.get("door_max_per_spot_enabled", True))
        self.door_cooldown_sec = float(c.get("door_cooldown_sec", 8.0) or 0.0)
        self.door_skip_cd_sec = float(c.get("door_skip_cd_sec", 20.0) or 0.0)
        # 按过 F 但门仍然是竖线（F 被吞/位置没对准）时，不能跟“无提示”一样等 20s；
        # 6s 后允许重新尝试同一扇门，否则一局三扇门会被一次失败拖死。
        self.door_retry_after_press_sec = float(
            c.get("door_retry_after_press_sec", 6.0) or 0.0)
        self.door_skip_radius_px = float(c.get("door_skip_radius_px", 28.0) or 0.0)
        self.door_approach_steps = int(c.get("door_approach_steps", 3) or 3)
        self.door_approach_step_sec = float(c.get("door_approach_step_sec", 0.18) or 0.0)
        self.door_approach_step_px = float(c.get("door_approach_step_px", 4.0) or 0.0)
        self.door_approach_max_steps = int(c.get("door_approach_max_steps", 24) or 24)
        self.door_prompt_wait_sec = float(c.get("door_prompt_wait_sec", 0.18) or 0.0)
        self.door_f_wait_sec = float(c.get("door_f_wait_sec", 0.80) or 0.0)
        self.door_blind_f_enabled = bool(c.get("door_blind_f_enabled", True))
        self.door_blind_f_wait_sec = float(c.get("door_blind_f_wait_sec", 0.80) or 0.0)
        # ★ 2026-11-27：盲 F 只能用于**全览图标明确是关门**（source=map）的门。
        #   stall 来源只说明“附近有门节点”，全览没有关门图标时门可能本来就是开的，
        #   再按 F 只会把门关回去，真机已复现卡死。默认禁止 stall 盲 F。
        self.door_blind_f_stall_enabled = bool(
            c.get("door_blind_f_stall_enabled", False))
        # 无提示时先原地扫视 360° 找门（门在背面/侧向时提示才会出现）；
        # 扫完仍无提示且不是 map 明确关门 → 不盲按，交给导航绕行。
        self.door_sweep_enabled = bool(c.get("door_sweep_enabled", False))
        self.door_sweep_views = max(0, int(c.get("door_sweep_views", 8) or 0))
        self.door_sweep_deg = float(c.get("door_sweep_deg", 45.0) or 0.0)
        self.door_sweep_settle_sec = float(
            c.get("door_sweep_settle_sec", 0.20) or 0.0)
        # ★ 2026-11-30 lead（bug① · D006）：门逼近闭环复核 + 扫视转后计时。
        self.door_approach_verify = bool(c.get("door_approach_verify", True))
        self.door_interact_px = float(c.get("door_interact_px", 24.0) or 0.0)
        # ★ 2026-12-30 b82（D006 可回退）：门闭环复核更紧逼近 + 棕色门面侧偏转向。
        self.door_tight_approach_px = float(
            c.get("door_tight_approach_px", 10.0) or 0.0)
        self.door_visual_face_enabled = bool(
            c.get("door_visual_face_enabled", True))
        self.door_visual_min_ratio = float(
            c.get("door_visual_min_ratio", 0.18) or 0.0)
        self.door_visual_ratio_gain = float(
            c.get("door_visual_ratio_gain", 1.35) or 0.0)
        self.door_visual_turn_deg = float(
            c.get("door_visual_turn_deg", 22.0) or 0.0)
        self.door_visual_max_turns = max(
            0, int(c.get("door_visual_max_turns", 2) or 0))
        self._door_visual_turns = 0
        # ★ 2026-12-06（b23 · D006 可回退）：未标定态不抢跑关图逼近门。
        #   全览门图标命中但 navigator 仍在 calibrating 且门距 > door_interact_px
        #   ⇒ 本拍不进门相位，先让 NAV_WALK 跑完 0.60s 探针标出真实 vec_w。
        #   False = 逐字节旧行为。
        _ddc = c.get("door_defer_until_calibrated_enabled", True)
        self.door_defer_until_calibrated_enabled = bool(
            True if _ddc is None else _ddc)
        self.door_approach_rounds = max(0, int(c.get("door_approach_rounds", 2) or 0))
        self.door_sweep_settle_after_turn = bool(
            c.get("door_sweep_settle_after_turn", True))
        # ★ 2026-12-04 223804（D006 可回退）：门框角侧滑脱角 / 交互窗外禁盲 F /
        #   same_spot 改带转角逃生（详见 config.GLOBAL_ROUTE 同段注释）。关 = 旧行为。
        self.door_corner_slide_enabled = bool(
            c.get("door_corner_slide_enabled", True))
        self.door_corner_slide_steps = max(
            0, int(c.get("door_corner_slide_steps", 3) or 0))
        self.door_corner_slide_rounds = max(
            0, int(c.get("door_corner_slide_rounds", 2) or 0))
        self.door_blind_f_require_window = bool(
            c.get("door_blind_f_require_window", True))
        self.same_spot_turn_escape_enabled = bool(
            c.get("same_spot_turn_escape_enabled", True))
        self.door_phase_timeout_sec = float(c.get("door_phase_timeout_sec", 6.0) or 0.0)
        # ★ 2026-12-07 b34（D006 可回退）：逼近门前先原地转向面对门
        #   （详见 config.GLOBAL_ROUTE 同段注释）；False = 逐字节旧 vec_w 选键。
        self.door_face_before_approach_enabled = bool(
            c.get("door_face_before_approach_enabled", True))
        self.door_face_min_deg = float(c.get("door_face_min_deg", 35.0) or 0.0)
        self._door_face_done = False
        self._door_faced = False
        self._door_face_deg = 0.0
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：门扫视独立预算 / 同门连续超时冷却。
        #   door_sweep_budget_sec=0 → 硬超时仍只按 door_phase_timeout_sec（旧行为）；
        #   door_timeout_block_ttl_sec=0 或 count=0 → 不额外长冷却（旧 20s TTL）。
        self.door_sweep_budget_sec = float(
            c.get("door_sweep_budget_sec", 12.0) or 0.0)
        # ★ 2026-12-07 b34（D006 可回退）：扫视预算用新鲜 `self.clock()` 起算/记日志
        #   （详见 config 同段注释）；False = tick 入口 `now`（旧行为）。
        self.door_sweep_clock_fresh_enabled = bool(
            c.get("door_sweep_clock_fresh_enabled", True))
        self.door_timeout_block_count = max(
            0, int(c.get("door_timeout_block_count", 2) or 0))
        self.door_timeout_block_ttl_sec = float(
            c.get("door_timeout_block_ttl_sec", 180.0) or 0.0)
        self.door_stall_no_prompt_skip_sec = float(
            c.get("door_stall_no_prompt_skip_sec", 90.0) or 0.0)
        self._door_timeout_counts = {}
        # ---------- 局内道具槽语义（1~4 哪个是武器/嗅盒/夜视） ----------
        self.inventory_enabled = bool(c.get("inventory_enabled", True))
        self.inventory_read_cd_sec = float(c.get("inventory_read_cd_sec", 0.6) or 0.0)
        # ---------- 走动/奔跑识别（多为只读；不影响键位决策） ----------
        self.move_state_enabled = bool(c.get("move_state_enabled", True))
        self.walk_max_px_s = float(c.get("walk_max_px_s", 14.0) or 0.0)
        self.run_min_px_s = float(c.get("run_min_px_s", 16.0) or 0.0)
        # 走路稳定 → 补点右键（run6 室内全程走路）；不跟门相位抢动作。
        self.run_retry_enabled = bool(c.get("run_retry_enabled", True))
        self.run_retry_after_walk_sec = float(c.get("run_retry_after_walk_sec", 2.5) or 0.0)
        self.run_retry_cd_sec = float(c.get("run_retry_cd_sec", 5.0) or 0.0)
        self.run_retry_phase_guard = bool(c.get("run_retry_phase_guard", True))
        self.run_state_window = int(c.get("run_state_window", 3) or 3)
        # ★ 2026-12-04 210844（D006）：EXIT_OUTDOOR_WALK 起点重断言奔跑态（单局一次；
        #   室外无左下角跑步图标 → 只复用「右键一次＋日志」核心，跳过图标判定）。
        self.outdoor_run_reassert_enabled = bool(
            c.get("outdoor_run_reassert_enabled", True))
        # ★ 2026-12-04 Step6 提速①（修反切走路）：按键时长口径 + 窗口下限/新鲜度
        #   （D006 回退：move_state_use_hold_sec=False / run_retry_max_stale_sec=0.0）。
        self.move_state_use_hold_sec = bool(c.get("move_state_use_hold_sec", True))
        self.move_state_min_hold_sec = float(
            c.get("move_state_min_hold_sec", 0.45) or 0.0)
        self.move_state_hold_walk_max_px_s = float(
            c.get("move_state_hold_walk_max_px_s", 16.5) or 0.0)
        self.move_state_hold_run_min_px_s = float(
            c.get("move_state_hold_run_min_px_s", 20.0) or 0.0)
        self.run_retry_max_stale_sec = float(
            c.get("run_retry_max_stale_sec", 6.0) or 0.0)
        # ★ 2026-12-05 fix_b8（journal_20261205_144828 真机 · D006 可回退）：
        #   开图期稳定走路自愈（关图→补右键→再开图）。全局路线导航全程开图走路，
        #   `_map_open` 早退让补右键路径整局失效（移动态=奔跑 0 次、~12-17px/s 走路）。
        #   D006 回退：run_refresh_map_close_enabled=False = 逐字节旧行为（开图直接 return）。
        self.run_refresh_map_close_enabled = bool(
            c.get("run_refresh_map_close_enabled", True))
        self.run_refresh_walk_sec = float(
            c.get("run_refresh_walk_sec", 6.0) or 0.0)
        self.run_refresh_cooldown_sec = float(
            c.get("run_refresh_cooldown_sec", 20.0) or 0.0)
        self.run_refresh_min_dist_px = float(
            c.get("run_refresh_min_dist_px", 40.0) or 0.0)
        # ★ 2026-12-05 fix_b8v2（用户真机确认 · D006 可回退）：
        #   关图闭环后、点右键前重抓新帧读跑步图标（暖黄=奔跑中 → 跳过右键防反切；
        #   灰蓝=走路中 → 点右键；读不到 → 落回 b8 速度证据）。
        #   D006 回退：run_refresh_icon_check_enabled=False = fix_b8 行为（不读图标直接点）。
        self.run_refresh_icon_check_enabled = bool(
            c.get("run_refresh_icon_check_enabled", True))
        # ★ 2026-12-04 Step6 P0（104517.log）：跑步图标门禁 / 金盘桥接剥离 / 定位脱盲
        #   三个 D006 开关与参数（False/0 = 旧行为）。
        self.run_icon_guard_enabled = bool(c.get("run_icon_guard_enabled", True))
        self.map_player_debridge_enabled = bool(
            c.get("map_player_debridge_enabled", True))
        self.locate_fail_nudge_enabled = bool(
            c.get("locate_fail_nudge_enabled", True))
        self.locate_fail_nudge_after = int(
            c.get("locate_fail_nudge_after", 2) or 2)
        self.locate_fail_nudge_sec = float(
            c.get("locate_fail_nudge_sec", 0.45) or 0.0)
        self._locate_cooldown_streak = 0
        # ★★★ 2026-12-13 P0（D006 可回退）：`open_map_failed` 专用恢复链 ★★★
        #   见 `config.GLOBAL_ROUTE` 同名注释：按连续开图失败次数分级清 UI / 换开图方式 /
        #   降级盲走。总闸 False ⇒ 逐字节旧行为（只走通用退避）。
        self.open_map_recovery_enabled = bool(
            c.get("open_map_recovery_enabled", True))
        self.view_unknown_loop_recovery_enabled = bool(
            c.get("view_unknown_loop_recovery_enabled", True))
        self.open_map_recovery_clear_ui_enabled = bool(
            c.get("open_map_recovery_clear_ui_enabled", True))
        self.open_map_recovery_alt_method_enabled = bool(
            c.get("open_map_recovery_alt_method_enabled", True))
        self.open_map_recovery_blind_walk_enabled = bool(
            c.get("open_map_recovery_blind_walk_enabled", True))
        self.open_map_recovery_guard_sec = max(
            0.0, float(c.get("open_map_recovery_guard_sec", 0.60) or 0.0))
        self.open_map_recovery_alt_turn_deg = float(
            c.get("open_map_recovery_alt_turn_deg", 25.0) or 0.0)
        self.open_map_recovery_alt_hold_ms = max(
            0, int(c.get("open_map_recovery_alt_hold_ms", 180) or 0))
        self.open_map_recovery_blind_sec = max(
            0.0, float(c.get("open_map_recovery_blind_sec", 0.85) or 0.0))
        self.open_map_recovery_blind_steps = max(
            1, int(c.get("open_map_recovery_blind_steps", 3) or 3))
        # 运行态：连续 `open_map_failed` 次数 / 盲走轮换下标（reset() 清零）。
        self._open_map_fail_streak = 0
        self._open_map_blind_idx = 0
        self._open_map_blind_used = 0
        self._run_speeds = []
        self._run_walk_since = None
        self._run_walk_last_at = None
        self._run_retry_at = 0.0
        # ★ 2026-12-04 210844：室外返程「重断言奔跑态」本局已做标记（仅一次/局）。
        self._outdoor_run_reasserted = False
        # 上一拍 NAV_WALK 实际按键时长（秒）/时刻，`_observe_motion` 取出即消费。
        self._last_nav_hold_sec = 0.0
        self._last_nav_step_at = 0.0
        self.stamina_reader_enabled = bool(c.get("stamina_reader_enabled", True))
        self.stamina_low_ratio = float(c.get("stamina_low_ratio", 0.15) or 0.0)
        self.q_scan_enabled = bool(c.get("q_scan_enabled", True))
        self.q_scan_cd_sec = float(c.get("q_scan_cd_sec", 1.2) or 0.0)
        self.q_scan_settle_sec = float(c.get("q_scan_settle_sec", 0.65) or 0.0)
        self.q_scan_check_sniff = bool(c.get("q_scan_check_sniff", True))
        # ★ 2026-11-29 真机：Q 前若检到嗅盒，优先点一次已知武器槽把嗅盒顶掉再重检。
        #   D006 回退：False = 旧行为（直接跳过本房 Q）。
        self.q_unarm_sniff_via_weapon = bool(
            c.get("q_unarm_sniff_via_weapon", True))
        self.q_skip_vase = bool(c.get("q_skip_vase", True))
        self.q_align_dead_px = float(c.get("q_align_dead_px", 110.0) or 0.0)
        # ★ 2026-11-28 真机：PC 1920×1080 屏幕投影中位 15.4 px/deg，旧 35.0 欠调 2.3×。
        #   D006 回退：cfg 里改回 35.0（或 config.GLOBAL_ROUTE 改回 35.0）。
        self.q_px_per_deg = float(c.get("q_px_per_deg", 15.0) or 15.0)
        self.q_max_turn_deg = float(c.get("q_max_turn_deg", 35.0) or 0.0)
        # ★ 143153 B1（方向感知 · D006）：不用已判负的视野扇形 OCR，改用 A* 首段 +
        #   标定探针 vec_d（角色右方）+ 屏幕重心准心同款 turn_deg 提前预转向。
        self.pre_turn_on_right_enabled = bool(c.get("pre_turn_on_right_enabled", True))
        self.pre_turn_right_deg = float(c.get("pre_turn_right_deg", 20.0) or 0.0)
        self.pre_turn_min_side_px = float(c.get("pre_turn_min_side_px", 12.0) or 0.0)
        # Q_AIM/Q_APPROACH 动作后等新帧稳定的重读时间（D006 回退：0.65）。
        self.q_aim_settle_sec = float(c.get("q_aim_settle_sec", 0.25) or 0.0)
        # Q_APPROACH 推进期间距上次按 Q ≥ 该值就重按 Q 保高亮（D006 回退：0.0 关闭）。
        self.q_refresh_sec = float(c.get("q_refresh_sec", 3.0) or 0.0)
        # ★ 2026-11-29 真机缺陷 2：Q 高亮在 Q_APPROACH 迈步 ~3s 后消退；回 Q_WAIT
        #   先查 F 徽章，无徽章则原地保持朝向重按 Q 刷新标签（最多 N 次，不转向）。
        #   D006 回退：0 = 高亮消退直接切 Q_SWEEP（旧行为）。
        self.q_reacquire_max = max(0, int(c.get("q_reacquire_max", 1) or 0))
        # ★ 2026-12-06 b28 P0-2（Q 已对准高亮消退直行接近 · D006 可回退）：
        #   200921.log 绿1 紫箱 Q_AIM 已对准（dx=+65px），下一拍高亮消退 +
        #   q_reacquire 撞冷却空读；旧代码直接丢目标切 Q_SWEEP 一步不迈。
        #   True = 已对准时保持 Q_APPROACH 盲直行（≤q_aligned_fade_max_steps 步）。
        self.q_aligned_approach_on_fade_enabled = bool(
            c.get("q_aligned_approach_on_fade_enabled", True))
        self.q_aligned_approach_dx_px = float(
            c.get("q_aligned_approach_dx_px", 120.0) or 0.0)
        self.q_aligned_fade_max_steps = max(
            0, int(c.get("q_aligned_fade_max_steps", 3) or 0))
        self.q_badge_early_loot = bool(c.get("q_badge_early_loot", True))
        # ★ 2026-12-04 150928（Q 紫箱文字优先级 · D006）：追 map_chest_* 全览紫箱时
        #   Q 只锁 pri>=3 紫字（普通容器拒绝截胡）；交接纵深防御：pri<3 一律按副目标，
        #   不占紫箱配额、不记交接基线。False = 逐字节回退旧行为。
        self.q_map_chest_require_big_chest = bool(
            c.get("q_map_chest_require_big_chest", True))
        self.q_chest_handoff_require_big_chest = bool(
            c.get("q_chest_handoff_require_big_chest", True))
        # ★ 2026-12-03 175228 第二批（D006 可回退）：Q 俯仰（纵向视角）
        #   对准 + 空扫上下括扫。pitch 方向见 core/motion.py：dy>0/deg>0 = 低头向下看。
        self.q_pitch_aim_enabled = bool(c.get("q_pitch_aim_enabled", True))
        self.q_pitch_dead_px = float(c.get("q_pitch_dead_px", 110.0) or 0.0)
        self.q_pitch_px_per_deg = float(
            c.get("q_pitch_px_per_deg", 15.0) or 15.0)
        self.q_max_pitch_deg = float(c.get("q_max_pitch_deg", 18.0) or 0.0)
        self.q_pitch_aim_max_steps = max(
            0, int(c.get("q_pitch_aim_max_steps", 3) or 0))
        self.q_sweep_pitch_enabled = bool(c.get("q_sweep_pitch_enabled", True))
        self.q_sweep_pitch_down_deg = max(
            0.0, float(c.get("q_sweep_pitch_down_deg", 22.0) or 0.0))
        self.q_sweep_pitch_up_deg = max(
            0.0, float(c.get("q_sweep_pitch_up_deg", 14.0) or 0.0))
        # Q 段俯仰累计状态（每次 Q 段/撤离/重置换新，防跨段净漂移累积）。
        self._q_pitch_aim_steps = 0
        self._q_pitch_offset_deg = 0.0
        self._q_pitch_stage = 0
        self._q_pitch_pass_done = False
        # ★ 2026-12-03（D006）：关图 Q 扫描顺手捡 > 阈值的普通散落物；
        #   0 = 关闭（仅追 priority>=2 容器/大箱，旧行为）。
        self.q_loot_item_min_value = int(c.get("q_loot_item_min_value", 5000) or 0)
        self.q_side_item_max_per_room = max(
            0, int(c.get("q_side_item_max_per_room", 2) or 0))
        self.q_side_item_approach_max_steps = max(
            1, int(c.get("q_side_item_approach_max_steps", 3) or 3))
        self.q_approach_sec = float(c.get("q_approach_sec", 0.80) or 0.0)
        self.q_approach_max_steps = int(c.get("q_approach_max_steps", 5) or 5)
        self.q_sweep_deg = float(c.get("q_sweep_deg", 90.0) or 0.0)
        self.q_sweep_views = int(c.get("q_sweep_views", 4) or 4)
        # True = 单向连转覆盖真 360°；D006 回退 False = 旧的交替摇头。
        self.q_sweep_unidirectional = bool(
            c.get("q_sweep_unidirectional", True))
        # 交互相位（Q/门）里画面本来就几乎不动 → 豁免 Explore 的旧画面僵死看门狗。
        # D006 回退：False = 旧行为（看门狗照常打断）。
        self.stall_exempt_interactive = bool(
            c.get("stall_exempt_interactive", True))
        # 红线 4：默认禁止把室外 EntryNode 向量带进室内（D006 回退：True 恢复继承）。
        self.reuse_entry_walker = bool(c.get("reuse_entry_walker", False))
        self.room_loot_budget_sec = float(c.get("room_loot_budget_sec", 25.0) or 0.0)
        self.max_target_retries = int(c.get("max_target_retries", 3) or 3)
        self.target_timeout_sec = float(c.get("target_timeout_sec", 75.0) or 0.0)
        self.locate_fallback_sec = float(c.get("locate_fallback_sec", 6.0) or 0.0)
        self.locate_prior_enabled = bool(c.get("locate_prior_enabled", True))
        self.locate_prior_radius_px = float(c.get("locate_prior_radius_px", 150.0) or 0.0)
        # ★ 2026-11-25：早局黑雾全览下 MapAlign 可能只给 low_score/prior_mismatch，
        #   但全览玩家盘心 + 固定画布平移量本身已能给出约 5~10px 的粗定位。
        #   连续失配时允许拿它兜底，避免“门已进、图也能开，却在门口反复开/关图”。
        self.screen_prior_fallback_enabled = bool(
            c.get("screen_prior_fallback_enabled", True))
        self.screen_prior_fallback_max = int(
            c.get("screen_prior_fallback_max", 5) or 5)
        self.screen_prior_cache_sec = float(
            c.get("screen_prior_cache_sec", 3.0) or 0.0)
        # ★ 2026-12-05 idv_b14_mapview_alignment（D006 可回退）：
        #   A：定位只认全览（myloc/未知视图一律拒绝 align + 屏幕先验 + 扫门）；
        #   B：屏幕先验粗定位时压步长/强制重开/连续上限停走。
        #   `approx_prior_max_step_sec=0` 是 B 的总回退（不 clamp、不重开、不限次）。
        self.locate_require_fullview = bool(
            c.get("locate_require_fullview", True))
        _approx_step = c.get("approx_prior_max_step_sec", 0.35)
        try:
            self.approx_prior_max_step_sec = max(
                0.0, float(0.35 if _approx_step is None else _approx_step))
        except (TypeError, ValueError):
            self.approx_prior_max_step_sec = 0.35
        self.approx_prior_reopen_next = bool(
            c.get("approx_prior_reopen_next", True))
        _approx_run = c.get("approx_prior_max_consecutive", 2)
        try:
            self.approx_prior_max_consecutive = max(
                0, int(2 if _approx_run is None else _approx_run))
        except (TypeError, ValueError):
            self.approx_prior_max_consecutive = 2
        self.evac_via_astar = bool(c.get("evac_via_astar", True))
        self.evac_on_timeout = bool(c.get("evac_on_timeout", True))
        self.evac_open_gate = bool(c.get("evac_open_gate", True))
        self.time_budget_sec = float(c.get("time_budget_sec", 570.0) or 0.0)
        # ---------- PC 出口门 → 室外返程 → Submit 闭环（2026-11-29） ----------
        # D006 总回退：pc_exit_return_enabled=False ⇒ NAV_CLOSE 恢复旧 MapNav/Extract 交接。
        self.pc_exit_return_enabled = bool(c.get("pc_exit_return_enabled", True))
        # D006 回退：evac_pc_no_legacy_handoff=False ⇒ 第 2 轮撤离卡死仍恢复旧版交 MapNav/Extract。
        self.evac_pc_no_legacy_handoff = bool(
            c.get("evac_pc_no_legacy_handoff", True))
        self.evac_pc_stuck_max_rounds = max(
            1, int(c.get("evac_pc_stuck_max_rounds", 6) or 6))
        # ★ 2026-11-30：原生「导航至出口」撤离（EVAC_NATIVE），D006 可回退纯 A*。
        # ★ 2026-12-02 220447：真机定位回退卡死在右侧死路 → 兜底默认也改为**关**；
        #   显式 cfg=True 才恢复原生导航（与 config 默认一致）。
        self.evac_native_nav_enabled = bool(
            c.get("evac_native_nav_enabled", False))
        self.evac_native_turn_deg = float(
            c.get("evac_native_turn_deg", 28.0) or 0.0)
        self.evac_native_step_sec = float(
            c.get("evac_native_step_sec", 0.45) or 0.0)
        self.evac_native_timeout_sec = float(
            c.get("evac_native_timeout_sec", 30.0) or 0.0)
        self.evac_native_signal_grace_sec = float(
            c.get("evac_native_signal_grace_sec", 3.0) or 0.0)
        self.evac_native_arrive_door_px = float(
            c.get("evac_native_arrive_door_px", 40.0) or 0.0)
        # ★ 2026-12-03 Batch B2：紫箱「点击宝箱原生导航」兜底（CHEST_NATIVE），
        #   D006 总回退：chest_native_nav_enabled=False ⇒ 恒走旧三层避障/侧移脱困。
        self.chest_native_nav_enabled = bool(
            c.get("chest_native_nav_enabled", True))
        self.chest_native_trigger_replans = max(
            1, int(c.get("chest_native_trigger_replans", 2) or 2))
        self.chest_native_turn_deg = float(
            c.get("chest_native_turn_deg", 28.0) or 0.0)
        self.chest_native_step_sec = float(
            c.get("chest_native_step_sec", 0.45) or 0.0)
        self.chest_native_timeout_sec = float(
            c.get("chest_native_timeout_sec", 22.0) or 0.0)
        self.chest_native_signal_grace_sec = float(
            c.get("chest_native_signal_grace_sec", 2.0) or 0.0)
        # ★ 2026-12-03 fix_210532 批次2（D006 回退：chest_native_footprint_enabled=False
        #   ⇒ 逐字回到旧 eye → arrow 伺服）：低头俯视 + 地板脚印慢步跟链。
        self.chest_native_footprint_enabled = bool(
            c.get("chest_native_footprint_enabled", True))
        self.chest_native_pitch_down_deg = float(
            c.get("chest_native_pitch_down_deg", 26.0) or 0.0)
        self.chest_native_footprint_step_sec = float(
            c.get("chest_native_footprint_step_sec", 0.28) or 0.0)
        self.chest_native_footprint_turn_deg = float(
            c.get("chest_native_footprint_turn_deg", 22.0) or 0.0)
        self.chest_native_footprint_scan_deg = float(
            c.get("chest_native_footprint_scan_deg", 40.0) or 0.0)
        self.chest_native_footprint_max_scans = max(
            0, int(c.get("chest_native_footprint_max_scans", 9) or 0))
        # ★ 2026-12-30 b82（D006 可回退）：CHEST_NATIVE 四修（A1~A4）。
        self.chest_native_refresh_q_budget_enabled = bool(
            c.get("chest_native_refresh_q_budget_enabled", True))
        self.chest_native_eye_flicker_max_resets = max(
            0, int(c.get("chest_native_eye_flicker_max_resets", 3) or 0))
        self.chest_native_max_total_scans = max(
            0, int(c.get("chest_native_max_total_scans", 12) or 0))
        self.chest_native_arrow_align_enabled = bool(
            c.get("chest_native_arrow_align_enabled", True))
        self.chest_native_obstacle_avoid_enabled = bool(
            c.get("chest_native_obstacle_avoid_enabled", True))
        self.chest_native_stall_ticks = max(
            1, int(c.get("chest_native_stall_ticks", 3) or 1))
        self.chest_native_jump_max = max(
            0, int(c.get("chest_native_jump_max", 2) or 0))
        self.chest_native_orbit_hold_sec = float(
            c.get("chest_native_orbit_hold_sec", 0.55) or 0.0)
        self.chest_native_orbit_max = max(
            0, int(c.get("chest_native_orbit_max", 4) or 0))
        # ★ 2026-11-30 lead（bug④）：撤离段卡死是否落临时家具阻塞圆（False=禁用，防自堵通道）。
        self.evac_stuck_inject_enabled = bool(
            c.get("evac_stuck_inject_enabled", False))
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：撤离期只有**宽房**内允许注
        #   临时家具圆（弧形大厅沙发 116~150px 跨度）；走廊/门口 18~59px 仍禁注，防自堵
        #   唯一通道。False = 仅受 evac_stuck_inject_enabled 控制（旧口径）。
        self.evac_wide_room_inject_enabled = bool(
            c.get("evac_wide_room_inject_enabled", True))
        self.evac_wide_room_min_span_px = float(
            c.get("evac_wide_room_min_span_px", 70.0) or 0.0)
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：撤离 exit 卡死偶数轮改走
        #   STUCK_3D_ESCAPE（有真定位 _last_obs + 开图时）；False = 旧盲转 ±90° + w。
        self.evac_stuck_3d_escape_enabled = bool(
            c.get("evac_stuck_3d_escape_enabled", True))
        self.exit_door_timeout_sec = float(
            c.get("exit_door_timeout_sec", 25.0) or 0.0)
        self.exit_door_wait_sec = float(c.get("exit_door_wait_sec", 2.0) or 0.0)
        self.exit_door_max_retries = int(c.get("exit_door_max_retries", 2) or 0)
        # ★ 2026-11-29 真机缺陷 1：`f1_walkable.png` 出口凹槽南墙在 y≈574~576，
        #   但 `exit` 节点被吸附在 (296,562)；朝节点逼近会把人从 y=568 往北推离门墙。
        #   改为固定朝南墙 (292,575) 的南向小步序列（dy 硬保 ≥12px）。
        #   D006 回退：pc_exit_return_enabled=False 整条 PC 出口返程退场（旧 MapNav）；
        #   若只需缩短贴门步子，把 exit_door_approach_steps 调小（仍严格朝南）。
        _wall = c.get("exit_door_wall_xy", (285.0, 574.0)) or (285.0, 574.0)
        self.exit_door_wall_xy = (float(_wall[0]), float(_wall[1]))
        self.exit_door_approach_steps = max(
            1, int(c.get("exit_door_approach_steps", 8) or 8))
        self.exit_door_approach_sec = float(
            c.get("exit_door_approach_sec", 0.35) or 0.35)
        # ★ 2026-12-04 fix_140751（D006 可回退）：出口门中心对齐。
        #   ① 红0 出口深色图标被 f1_walkable 误判不可走 ⇒ exit 节点偏东 (296,562)，
        #      旧 exit_arrive_px=20 让角色在右侧墙角 x=297..306 提前判到达；
        #   ② 目标改为正对棕色大门红毯正中 (285,560)，到达半径收紧到 10px。
        #   False / 0.0 / () 逐项回退旧节点、旧到达带与旧掩码。
        self.exit_door_center_align_enabled = bool(
            c.get("exit_door_center_align_enabled", True))
        _center = c.get("exit_door_center_xy", (285.0, 560.0))
        self.exit_door_center_xy = ((float(_center[0]), float(_center[1]))
                                    if _center else None)
        self.exit_door_center_arrive_px = float(
            c.get("exit_door_center_arrive_px", 10.0) or 0.0)
        self.exit_door_clear_rects = tuple(
            tuple(int(v) for v in r)
            for r in (c.get("exit_door_clear_rects", ()) or ()))
        # 快读门提示：未按 F 前每拍只读毫秒级 p.door，跳过 p.submit/p.settle 全屏 OCR。
        # D006 回退：False = 恢复每拍 `_exit_prompts` 完整全屏 OCR（旧行为）。
        self.exit_door_fast_door_read = bool(
            c.get("exit_door_fast_door_read", True))
        self.exit_door_ocr_interval_sec = float(
            c.get("exit_door_ocr_interval_sec", 6.0) or 0.0)
        self.exit_outdoor_waypoints = tuple(
            (float(p[0]), float(p[1])) for p in
            (c.get("exit_outdoor_waypoints_base",
                   ((1270, 508), (1130, 508), (1050, 508),
                    (940, 508), (740, 508), (660, 508))) or ()))
        self.exit_outdoor_arrive_px = float(
            c.get("exit_outdoor_arrive_px", 28.0) or 0.0)
        self.exit_outdoor_max_steps = int(c.get("exit_outdoor_max_steps", 80) or 0)
        self.exit_outdoor_max_sec = float(c.get("exit_outdoor_max_sec", 90.0) or 0.0)
        self.exit_outdoor_room_x_max = float(
            c.get("exit_outdoor_room_x_max", 900.0) or 0.0)
        self.exit_outdoor_gone_confirm = int(
            c.get("exit_outdoor_gone_confirm", 2) or 0)
        self.exit_submit_wait_sec = float(c.get("exit_submit_wait_sec", 12.0) or 0.0)
        # ★ 2026-12-04 Step6 提速③（撤离去干等）：扫视耗尽短宽限重试 + 进度环期快读
        #   + 室外开阔直道巡航步长（D006 回退见 config.py）。
        self.exit_door_retry_after_sweep_enabled = bool(
            c.get("exit_door_retry_after_sweep_enabled", True))
        self.exit_door_post_sweep_grace_sec = float(
            c.get("exit_door_post_sweep_grace_sec", 0.5) or 0.0)
        self.exit_door_fast_ring_poll_enabled = bool(
            c.get("exit_door_fast_ring_poll_enabled", True))
        self.exit_outdoor_step_sec = float(
            c.get("exit_outdoor_step_sec", 1.2) or 0.0)
        self.exit_outdoor_near_step_sec = float(
            c.get("exit_outdoor_near_step_sec", 0.6) or 0.0)
        # ★ 2026-12-04 fix_140751（D006 可回退）：进准备房间关图后顺门内朝向补走 w
        #   （进入封缄柜浮标触发区并远离身后蓝门）；0.0 = 关闭（旧行为）。
        self.exit_outdoor_enter_extra_sec = float(
            c.get("exit_outdoor_enter_extra_sec", 0.45) or 0.0)
        self._exit_door_sweep_done_at = 0.0
        # ★ 2026-11-29 真机缺陷 C②：卡死重规划时向导航器注入临时家具阻塞圆，
        #   并用 preserve_dynamic_blocked=True 让同一目标的 3 次重规划不再直撞同一张桌子。
        #   D006 回退：stuck_obstacle_radius_px=0.0 = 不注入（旧行为）。
        self.stuck_obstacle_radius_px = float(
            c.get("stuck_obstacle_radius_px", 14.0) or 0.0)
        # ★ 2026-11-29 真机缺陷 A：室外确认宽 ROI（覆盖右墙大门 x≈1538）+ 「我的位置」重试。
        #   D006 回退：exit_outdoor_wide_roi_enabled=False 走原 _read_map_frame；
        #              exit_outdoor_myloc_retry=False 不点「我的位置」。
        self.exit_outdoor_wide_roi_enabled = bool(
            c.get("exit_outdoor_wide_roi_enabled", True))
        roi = c.get("exit_outdoor_map_roi", (470, 60, 1660, 900)) \
            or (470, 60, 1660, 900)
        self.exit_outdoor_map_roi = tuple(int(v) for v in roi)
        self.exit_outdoor_sat_min = int(c.get("exit_outdoor_sat_min", 95) or 0)
        self.exit_outdoor_val_min = int(c.get("exit_outdoor_val_min", 130) or 0)
        self.exit_outdoor_myloc_retry = bool(
            c.get("exit_outdoor_myloc_retry", True))
        # ★ 2026-11-29 准备房间识别 + 「封缄柜」转向/逼近/F 徽章交互（D006 可回退）。
        self.exit_prep_safebox_enabled = bool(
            c.get("exit_prep_safebox_enabled", True))
        self.exit_safebox_sweep_max = max(
            0, int(c.get("exit_safebox_sweep_max", 8) or 0))
        self.exit_safebox_align_px = float(
            c.get("exit_safebox_align_px", 120.0) or 0.0)
        self.exit_safebox_approach_steps = max(
            0, int(c.get("exit_safebox_approach_steps", 8) or 0))
        self.exit_safebox_f_retries = max(
            0, int(c.get("exit_safebox_f_retries", 2) or 0))
        self.exit_safebox_timeout_sec = float(
            c.get("exit_safebox_timeout_sec", 48.0) or 0.0)
        # ★ 2026-12-04 fix_140751（D006 可回退）：8 拍扫视未见「封缄柜」不再永久放弃，
        #   先朝右前封缄柜方向 w+d / 室内正前 w 移步重试（绝不按 s 退向蓝门）；
        #   retry_max=0 回退单轮，nudge_sec=0.0 / pitch_deg=0.0 逐项关闭。
        self.exit_safebox_retry_max = max(
            0, int(c.get("exit_safebox_retry_max", 2) or 0))
        self.exit_safebox_retry_nudge_sec = float(
            c.get("exit_safebox_retry_nudge_sec", 0.55) or 0.0)
        self.exit_safebox_retry_pitch_deg = float(
            c.get("exit_safebox_retry_pitch_deg", -10.0) or 0.0)
        self.exit_safebox_pitch_cap_enabled = bool(
            c.get("exit_safebox_pitch_cap_enabled", True))
        self.exit_safebox_aim_recheck_max = max(
            0, int(c.get("exit_safebox_aim_recheck_max", 2) or 0))
        # ★ 2026-12-08 b38（D006）：准备房浮标贴左缘被裁时只识别单字「箱/柜」，
        #   仍要求紧邻 F 徽章；<=0 关闭，逐字节旧行为。
        self.exit_safebox_partial_label_cx_px = float(
            c.get("exit_safebox_partial_label_cx_px", 80.0) or 0.0)
        self._safebox_ocr = None
        self._safebox_badge_reader = None
        self._safebox_probe = None
        # ★ 2026-12-07 b30 P0-2（D006 可回退）：准备房间「封缄柜」复用 `Percept` 的
        #   单帧共享全屏 OCR（不额外抓帧、不跑第二次 OCR_FULLSCREEN）。
        #   False = 旧行为（每拍 `_grab_frame` + 独立全屏 OCR）。
        self.safebox_share_fullscreen_ocr_enabled = bool(
            c.get("safebox_share_fullscreen_ocr_enabled", True))
        # ★ 2026-11-29 真机缺陷 D：开图导航遇怪（红标异象）立即关图迎战（D006 False=仅看小雷达）。
        self.map_threat_enabled = bool(c.get("map_threat_enabled", True))
        mroi = c.get("map_threat_roi", (600, 120, 1520, 900)) \
            or (600, 120, 1520, 900)
        self.map_threat_roi = tuple(int(v) for v in mroi)
        self.map_threat_dist_px = float(
            c.get("map_threat_dist_px", 95.0) or 0.0)
        self.map_threat_false_cd_sec = float(
            c.get("map_threat_false_cd_sec", 8.0) or 0.0)
        # ★ 2026-12-01 lead（210342 问题③ · D006）：大地图红标假阳闸。
        self.map_threat_require_map_open = bool(
            c.get("map_threat_require_map_open", True))
        self.map_threat_require_player = bool(
            c.get("map_threat_require_player", True))
        self.map_threat_min_dist_px = float(
            c.get("map_threat_min_dist_px", 4.0) or 0.0)
        self.statue_arrive_px = float(c.get("statue_arrive_px", 16.0) or 0.0)
        # ★ 2026-11-30 agent-6（改动C · D006）：statue 精靠点平移 + 按 F 诊断开关。
        _soff = c.get("statue_approach_offset", (-2.0, -3.3)) or (-2.0, -3.3)
        self.statue_approach_offset = (float(_soff[0]), float(_soff[1]))
        self.statue_approach_offset_enabled = bool(
            c.get("statue_approach_offset_enabled", True))
        self.statue_f_diag_enabled = bool(c.get("statue_f_diag_enabled", True))
        self.purple_patrol_arrive_px = float(
            c.get("purple_patrol_arrive_px", 22.0) or 0.0)
        self.door_blind_skip_sec = float(
            c.get("door_blind_skip_sec", 20.0) or 0.0)
        # ---------- 实时诊断抓帧（默认关，D006；由 work/local_normal_route.py 显式打开） ----------
        self.live_snap_enabled = bool(c.get("live_snap_enabled", False))
        self.live_snap_dir = str(c.get("live_snap_dir", "") or "")
        self.live_snap_interval_sec = float(
            c.get("live_snap_interval_sec", 10.0) or 0.0)
        self.live_snap_max_files = max(
            0, int(c.get("live_snap_max_files", 120) or 0))
        # ---------- ★ 2026-12-07 b35 实战寻路速度优化包（四项 · 全部 D006 可回退） ----------
        #   ① 室内/室外「行进间持续按住」：false/0.0 = 旧停走脉冲；
        #   ② 远距中间路点步长下限 + 偏心短 stub 免夹角误杀：0.0 = 旧 step_min_sec/旧 break；
        #   ③ 室外返程净西侧进度 + 横向死区：False/0.0 = 旧欧氏累计与 8px/24px；
        #   ④ 定位退避清 _approx_prior_count：False = 旧连吃两轮 6s 死等。
        self.nav_walk_continuous_enabled = bool(
            c.get("nav_walk_continuous_enabled", True))
        self.nav_walk_continuous_slice_sec = float(
            c.get("nav_walk_continuous_slice_sec", 0.22) or 0.0)
        self.nav_walk_continuous_near_goal_px = float(
            c.get("nav_walk_continuous_near_goal_px", 42.0) or 0.0)
        # ★ 2026-12-08 b38（D006）：纯单键、远离终点且直道无换向时放宽持续切片；
        #   <=0 关闭，逐字节回退 0.22s 切片。
        self.nav_walk_continuous_straight_slice_sec = float(
            c.get("nav_walk_continuous_straight_slice_sec", 0.30) or 0.0)
        self.adaptive_step_lead_stub_px = float(
            c.get("adaptive_step_lead_stub_px", 20.0) or 0.0)
        self.adaptive_step_mid_min_sec = float(
            c.get("adaptive_step_mid_min_sec", 0.50) or 0.0)
        self.wp_los_pass_advance_enabled = bool(
            c.get("wp_los_pass_advance_enabled", True))
        self.exit_outdoor_net_x_progress_enabled = bool(
            c.get("exit_outdoor_net_x_progress_enabled", True))
        self.exit_outdoor_dy_dead_px = float(
            c.get("exit_outdoor_dy_dead_px", 18.0) or 0.0)
        self.exit_outdoor_continuous_enabled = bool(
            c.get("exit_outdoor_continuous_enabled", True))
        self.approx_prior_reset_on_cooldown_enabled = bool(
            c.get("approx_prior_reset_on_cooldown_enabled", True))
        # ---------- ★ 2026-12-07 b36 跳跃避障 + 贴脸紫箱脚印 + 走路态标定 + 室外防早关 ----------
        self.stuck_jump_escape_enabled = bool(
            c.get("stuck_jump_escape_enabled", True))
        self.stuck_jump_max_attempts = max(
            0, int(c.get("stuck_jump_max_attempts", 3) or 0))
        self.stuck_jump_hold_sec = float(
            c.get("stuck_jump_hold_sec", 0.55) or 0.0)
        self.door_stuck_jump_enabled = bool(
            c.get("door_stuck_jump_enabled", True))
        self.chest_q_fail_native_nav_enabled = bool(
            c.get("chest_q_fail_native_nav_enabled", True))
        self.calib_walk_fallback_min_px = max(
            0.0, float(c.get("calib_walk_fallback_min_px", 5.5) or 0.0))
        self.outdoor_run_icon_check_enabled = bool(
            c.get("outdoor_run_icon_check_enabled", True))
        self.exit_outdoor_extra_max_steps = max(
            1, int(c.get("exit_outdoor_extra_max_steps", 14) or 14))
        # ★ 2026-12-20 b47（D006 可回退）：室外返程无地标屏幕坐标模式「卡死 → 直角三角形绕行」。
        #   实测 journal_20261220_184330.log：出楼后屏幕 1368→1189 被圣诞树挡住，w 62 拍零位移。
        self.exit_outdoor_detour_enabled = bool(
            c.get("exit_outdoor_detour_enabled", True))
        self.exit_outdoor_detour_stuck_n = max(
            1, int(c.get("exit_outdoor_detour_stuck_n", 2) or 2))
        self.exit_outdoor_detour_lift_px = float(
            c.get("exit_outdoor_detour_lift_px", 170.0) or 0.0)
        self.exit_outdoor_detour_span_px = float(
            c.get("exit_outdoor_detour_span_px", 280.0) or 0.0)
        self.exit_outdoor_detour_tol_px = float(
            c.get("exit_outdoor_detour_tol_px", 20.0) or 0.0)
        self.exit_outdoor_detour_max_ticks = max(
            4, int(c.get("exit_outdoor_detour_max_ticks", 36) or 36))
        self.exit_outdoor_detour_step_sec = float(
            c.get("exit_outdoor_detour_step_sec", 0.6) or 0.0)
        # ★ 2026-12-20 b48（D006 可回退）：横穿被挡时若已西移 ≥ bypass_px → 直接回落（不再抬升）；
        #   抬升目标屏幕 y 下限 min_y，防被带到地图上沿（玩家圆点被裁掉 → 误判「已在准备房间」）。
        self.exit_outdoor_detour_bypass_px = float(
            c.get("exit_outdoor_detour_bypass_px", 120.0) or 0.0)
        self.exit_outdoor_detour_min_y = float(
            c.get("exit_outdoor_detour_min_y", 230.0) or 0.0)
        self.exit_outdoor_detour_max_y = float(
            c.get("exit_outdoor_detour_max_y", 720.0) or 0.0)
        self.exit_outdoor_detour_drop_clear_px = float(
            c.get("exit_outdoor_detour_drop_clear_px", 40.0) or 0.0)
        self.exit_outdoor_detour_drop_max_retries = max(
            0, int(c.get("exit_outdoor_detour_drop_max_retries", 3) or 0))
        self.exit_outdoor_prelift_enabled = bool(
            c.get("exit_outdoor_prelift_enabled", True))
        self.exit_outdoor_prelift_x_min = float(
            c.get("exit_outdoor_prelift_x_min", 1205.0) or 0.0)
        self.exit_outdoor_prelift_x_max = float(
            c.get("exit_outdoor_prelift_x_max", 1275.0) or 0.0)
        self.exit_outdoor_prelift_min_y = float(
            c.get("exit_outdoor_prelift_min_y", 420.0) or 0.0)
        # ★ 2026-12-30 b82（D006 可回退）：b78/b47 抬升过冲防乒乓。
        self.exit_outdoor_detour_lift_overshoot_enabled = bool(
            c.get("exit_outdoor_detour_lift_overshoot_enabled", True))
        # ★ 2026-12-16 b39（全部 D006 可回退）：99% 稳定与满目标剩余配置读取。
        self.exit_safebox_loot_keep_trying_enabled = bool(
            c.get("exit_safebox_loot_keep_trying_enabled", True))
        self.exit_safebox_loot_min_bag = float(
            c.get("exit_safebox_loot_min_bag", 1000.0) or 0.0)
        self.exit_safebox_loot_rearm_sec = max(
            0.0, float(c.get("exit_safebox_loot_rearm_sec", 10.0) or 0.0))
        self.evac_stuck_keep_obstacles_first_round_enabled = bool(
            c.get("evac_stuck_keep_obstacles_first_round_enabled", True))
        self.west_room_wall_rects = tuple(
            c.get("west_room_wall_rects", ((89, 320, 92, 360),)) or ())
        self.chest_confirm_bag_glitch_tol = max(
            0.0, float(c.get("chest_confirm_bag_glitch_tol", 100.0) or 0.0))
        self.chest_low_delta_keep_hunt_eligible_enabled = bool(
            c.get("chest_low_delta_keep_hunt_eligible_enabled", True))

        self.reset()

    # ------------------------------------------------------------ 延迟依赖
    @property
    def graph(self):
        if self._graph is None:
            from core.map_graph import MapGraph
            # ★ 2026-11-30 agent-6（改动A）：透传绿7 栏杆静态不可走带。
            #   键缺失/空列表=不叠加任何带（旧行为）。真机调参只改 config，不改码。
            _gr = getattr(config, "GLOBAL_ROUTE", {}) or {}
            _rects = tuple(_gr.get("rail_block_rects", ()) or ())
            # ★ 143153 高烛台封带只作用生产全局路线控制器，不进默认 MapGraph.load()：
            #   默认图被离线仿真/性能/PC 导航验证套件共用，挂全局会污染旧几何钉子。
            #   空键=逐字节旧行为（D006 可回退）。deadend_block_rects 仍由 MapGraph.load 自读。
            _rects += tuple(_gr.get("high_candelabra_block_rects", ()) or ())
            # ★ 2026-12-04 fix_140751（D006 可回退）：红0 出口红毯静态清除带。
            #   仅生产控制器图生效（`GLOBAL_ROUTE` 不设 `static_clear_rects` 键，
            #   默认 `MapGraph.load()` 与历史离线钉子不变）；False → 空元组旧掩码。
            _clear = (self.exit_door_clear_rects
                      if self.exit_door_center_align_enabled else ())
            self._graph = MapGraph.load(cfg={
                "rail_block_rects": _rects,
                "static_clear_rects": _clear,
                "west_room_wall_rects": self.west_room_wall_rects,
            })
        return self._graph

    @property
    def aligner(self):
        if self._aligner is None:
            from core.map_align import MapAlign
            self._aligner = MapAlign()
        return self._aligner

    @property
    def map_reader(self):
        if self._map_reader is None:
            from core.hud import MapReader
            self._map_reader = MapReader()
        return self._map_reader

    @property
    def countdown_reader(self):
        # ★ 2026-12-03 批次1B：对局顶部「倒计时 mm:ss」窄带 OCR（惰性构造，可注入替身）。
        if self._countdown_reader is None:
            from core.hud import RaidCountdownReader
            self._countdown_reader = RaidCountdownReader(log=self.log)
        return self._countdown_reader

    @property
    def map_hp_reader(self):
        # ★ 2026-12-03 154123：全览图左上角血量 OCR（开图 NAV_WALK 期间用；惰性构造，可注入替身）。
        if self._map_hp_reader is None:
            from core.hud import MapHpReader
            self._map_hp_reader = MapHpReader(log=self.log)
        return self._map_hp_reader

    @property
    def bottom_hp_reader(self):
        # ★ 2026-12-03 154123：关图后槽1 上方底部血条复查（验证 E 是否生效；惰性构造，可注入替身）。
        if self._bottom_hp_reader is None:
            from core.hud import HpReader
            self._bottom_hp_reader = HpReader(log=self.log)
        return self._bottom_hp_reader

    @property
    def heal_cd_reader(self):
        # ★ 2026-12-03 190633：右下角 E 技能冷却数字 OCR（惰性构造，可注入替身）。
        if self._heal_cd_reader is None:
            from core.hud import HealCdReader
            self._heal_cd_reader = HealCdReader(log=self.log)
        return self._heal_cd_reader

    @property
    def door_prompt_reader(self):
        # ★ 2026-12-03（201113 打怪前开门）：门交互提示读取（惰性构造，可注入替身）。
        if self._door_prompt_reader is None:
            from core.hud import DoorPromptReader
            self._door_prompt_reader = DoorPromptReader()
        return self._door_prompt_reader

    @property
    def q_reader(self):
        if self._q_reader is None:
            from core.q_scan import QScanReader
            self._q_reader = QScanReader(log=self.log)
        return self._q_reader

    @property
    def navigator(self):
        if self._navigator is None:
            from core.node_nav import GlobalNavigator
            self._navigator = GlobalNavigator(self.graph, cfg=self.cfg, log=self.log)
        return self._navigator

    @property
    def landmark_reader(self):
        """室外地图锚点定位（与 EntryNode 同一套模板/平移量规则）。"""
        if self._landmark_reader is None:
            from core.map_landmark import MapLandmarkReader
            self._landmark_reader = MapLandmarkReader()
        return self._landmark_reader

    @property
    def panel_reader(self):
        """「导航至出口」按钮存在性：室外没有它，室内有它。"""
        if self._panel_reader is None:
            from core.hud import MapPanelReader
            self._panel_reader = MapPanelReader()
        return self._panel_reader

    @property
    def stamina_reader(self):
        if self._stamina_reader is None:
            from core.hud import StaminaReader
            self._stamina_reader = StaminaReader(
                box=tuple(config.BAR_STAMINA.get("box", (1000, 690, 1060, 812))),
                v_min=config.BAR_STAMINA.get("v_min", 170),
                s_max=config.BAR_STAMINA.get("s_max", 80),
                full_px=config.BAR_STAMINA.get("full_px", 700),
                present_px=config.BAR_STAMINA.get("present_px", 80),
                ref_size=tuple(config.BAR_STAMINA.get("ref_size", (1920, 1080))))
        return self._stamina_reader

    @property
    def inventory_reader(self):
        if self._inventory_reader is None:
            from core.inventory import SlotItemReader
            self._inventory_reader = SlotItemReader(log=self.log)
        return self._inventory_reader

    @property
    def door_policy(self):
        """门交互的安全闸：只在 `DoorPromptReader` 认出「室内门·未开」时按 F。

        复用 `core.interact.InteractPolicy`（与 Loot 同一套边沿触发语义），
        避免 P4 自己写一份「按了又按把门关回去」的逻辑。
        """
        if self._door_policy is None:
            from core.interact import InteractPolicy
            self._door_policy = InteractPolicy(
                door_cd=float(self.cfg.get("door_f_cooldown_sec", 1.2) or 1.2),
                gate_only_when_evac=True, log=self.log)
            self._door_policy.indoor = True
            self._door_policy.evacuating = bool(self._evac_mode)
        return self._door_policy

    # -------------------------------------------------------------- 生命周期
    def reset(self):
        self.phase = "idle"
        self._map_open = False
        # ★ 2026-12-01 lead（115857 · D006）：新局清空持久死路封带，避免跨局误封。
        _nav0 = getattr(self, "_navigator", None)
        if _nav0 is not None and hasattr(_nav0, "clear_persistent_obstacles"):
            _nav0.clear_persistent_obstacles()
        # ★ 2026-11-25 run10：地图闸在“全览已开”时会偶发读 false，导致
        #   `_map_open` 缓存和相位 NAV_WALK 不一致；威胁来时按相位强制补按一次 G。
        self._map_close_forced = False
        self._needs_reopen = False
        self._target = None
        self._target_spec = None
        self._need_goal = True
        self._target_t0 = 0.0
        # ★ b31 P0-1：新局清零「本目标迎战顺延累计」（防上局残留延长本局超时）。
        self._target_fight_paused_sec = 0.0
        self._queue = []
        self._visited = []
        self._failed = {}
        self._retry = {}
        self._session = 0
        self._pre_turn_done_session = -1
        self._opened_at = 0.0
        self._move_said = set()
        self._q_target = None
        self._q_views = 0
        self._q_steps = 0
        self._q_t0 = 0.0
        self._q_last_scan = 0.0
        self._q_wait_need = self.q_scan_settle_sec
        self._q_key_at = 0.0
        self._q_done = False
        self._q_loot_handed = False
        # ★ 2026-12-03（Q 顺手捡散落物 · D006）：单房交接/放弃计数与最近一次交接标记。
        self._q_side_items_taken = 0
        self._q_last_handed_side_item = False
        # Q 高亮消退后的原地重按次数（`q_reacquire_max=0` 时保持 0，D006）。
        self._q_reacquire_used = 0
        # ★ 2026-12-06 b28 P0-2：Q_AIM 是否已小幅对准 / 高亮消退直行运行态。
        self._q_aimed_aligned = False
        self._q_fade_approach_active = False
        self._q_fade_approach_steps = 0
        # ★ 2026-12-03 175228：新局清零 Q 俯仰累计（防跨局净漂移）。
        self._q_pitch_aim_steps = 0
        self._q_pitch_offset_deg = 0.0
        self._q_pitch_stage = 0
        self._q_pitch_pass_done = False
        self._last_obs = None
        self._prior_xy = None
        self._screen_offset = None
        self._last_screen_prior = None
        self._last_screen_prior_at = 0.0
        self._screen_fallback_count = 0
        # ★ 2026-12-05 idv_b14_mapview_alignment：全览口径/粗定位兜底运行态随局清零。
        self._need_fullview = False
        self._approx_prior_count = 0
        self._approx_step_cap_ticks = 0
        self._force_reopen_next = False
        # ★ 同上 C：路点前进账本（目标 id / 路点序号 / 每 goal 次数 / 连续停滞拍）。
        self._wp_advance_tid = None
        self._wp_advance_idx = None
        self._wp_advance_count = 0
        self._wp_advance_stall = 0
        self._wp_advance_last_xy = None
        self._wp_advance_last_dist = None
        self._door_target = None
        self._door_checked_at = 0.0
        self._door_open_count = 0
        # ★ 2026-12-06 b27（D006）：门位聚簇计数账本 [[(x, y), count], ...]，
        #   按 `door_skip_radius_px` 聚合；跨局清零，绝不把上局门位带进新局。
        self._door_spot_counts = []
        self._door_last_at = 0.0
        self._door_skips = {}
        self._door_policy = None
        self._door_target_canvas = None
        self._door_from_xy = None
        self._door_stage = None
        self._door_t0 = 0.0
        # ★ 2026-12-05 idv_b13_stability：扫视预算截止与同门超时计数每局清零。
        self._door_sweep_deadline = 0.0
        self._door_timeout_counts = {}
        self._door_next_at = 0.0
        self._door_last_press_at = 0.0
        self._door_steps_left = 0
        self._door_approach_rounds = 0
        self._door_verify_last_dist = None
        # ★ 2026-12-04 223804：门框角侧滑运行态随新局清零。
        self._door_slide_rounds = 0
        self._door_slide_extra = 0
        self._door_extra_budget_sec = 0.0
        self._door_slide_flip = 0
        self._door_jump_tried = False
        self._door_pressed = False
        self._door_blind_pressed = False
        self._door_prompt_seen = None
        self._door_source = None
        self._door_swept = False
        self._door_sweep_left = 0
        # ★ 2026-12-07 b34（D006 可回退）：逼近前转向面对门运行态随新局清零。
        self._door_face_done = False
        self._door_faced = False
        self._door_face_deg = 0.0
        self._door_visual_turns = 0
        self._need_recalib = False
        self._stall_count = 0
        self._prev_obs_xy = None
        self._prev_obs_at = None
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_replans = 0
        self._stuck_origin = None
        self._stuck_box_hist = []
        self._stuck_side_flip = 0
        # ★ b25（D006）：新局/重规划清零「本 goal 未迈第一步」守卫。
        self._stuck_awaiting_first_step = False
        # ★ 201209 三层避障（Batch 3A）：STUCK_3D_ESCAPE 运行态 / 窄道升级标记 /
        #   跨目标同点防连环空转记录（reset 全清，防跨局污染）。
        self._stuck_3d_state = None
        self._narrow_guard_escalate = False
        self._last_stuck_skip_xy = None
        self._same_spot_skip_count = 0
        # ★ 215651：一次性强制带转角逃生标志跨局清零（防旧局遗留改新局 3D 逃生）。
        self._escape_force_turn_once = False
        # ★ 2026-12-20 b49：盲扫脱困状态/冷却跨局清零。
        self._blind_sweep = None
        self._blind_sweep_done_at = 0.0
        self._chest_scan_at = 0.0
        self._move_state = None
        self._run_speeds = []
        self._run_walk_since = None
        self._run_walk_last_at = None
        self._run_retry_at = 0.0
        self._last_nav_hold_sec = 0.0
        self._last_nav_step_at = 0.0
        # ★ 2026-12-07 b35 P0-1（D006 可回退）：行进间持续按住账本跨局清零。
        #   `_nav_holding=True` 表示当前 WASD 仍按着（尚未松键）；任何异常分支
        #   必须经 `_release_nav_hold()` 幂等松键，绝不跨相位/跨局粘键。
        self._nav_holding = False
        self._nav_held_keys = ()
        self._nav_hold_last_t = 0.0
        self._stable_move_state = None
        self._inventory_last_at = 0.0
        self._inventory_last_desc = ""
        self._weapon_slot = None
        # ★ 2026-12-05 idv_b13_stability：本局武器槽置信状态/猜测日志去重键随局清零。
        self._weapon_confident_slot = None
        self._weapon_slot_trusted = True
        self._weapon_guess_log_key = None
        self._fight_last_at = 0.0
        self._fight_pending = False
        self._fight_pending_since = 0.0
        # ★ 2026-12-05 idv_b13_stability：无威胁解除计数与 pending 同生命周期。
        self._fight_clear_ticks = 0
        # ★ 2026-12-03 164903：新局清零空挥样本/放弃抑制窗，防跨局误抑制。
        self._fight_hit_radii = []
        self._fight_giveup_until = 0.0
        # ★ 2026-12-03 175228：新局清零大地图红标盲挥计数。
        self._fight_map_red_hits = 0
        # ★ 2026-12-06 b28 P0-1：新局清零小雷达命中计数（防跨局清过期红标）。
        self._fight_radar_hits = 0
        # ★ 2026-12-03（201113 打怪前开门）：新局清零打怪前开门冷却时间戳。
        self._fight_door_opened_at = 0.0
        self._last_hp_val = None
        self._fight_giveup_streak = 0
        self._fight_last_giveup_at = 0.0
        self._fight_hard_suppress_until = 0.0
        self._fight_hp_at_giveup = None
        self._map_threat_nohit_xy = None
        self._map_threat_nohit_until = 0.0
        self._map_threat_triggered = None
        self._map_threat_fought = False
        self._map_threat_false_until = 0.0
        self._map_threat_false_xy = None
        # ★ 2026-12-06 b29 P0-2：大地图红标方位角随新局清零（防上局朝向带进本局）。
        self._map_threat_bearing = None
        self._entry_walker_attached = False
        self._stamina_ratio = None
        self._stamina_present = None
        self._stamina_low_said = False
        self._fallback_until = 0.0
        self._evac_mode = False
        self._evac_reason = None
        self._evac_handoff_ready = False
        self._evac_stuck_rounds = 0
        self._started_at = None
        self._intercept_done = False
        self._purple_added = 0
        # ★ 184617：确认开箱计数 / Q 交接背包基线 / 已见紫箱去重表 / 撤离延后日志幂等。
        self._purple_looted = 0
        # ★ 2026-12-04 174549（配额补猎 · D006）：每局仅一次 / 启动时刻 / 进行中标记。
        self._hunt_used = False
        self._hunt_t0 = 0.0
        self._hunt_active = False
        self._chest_handoff_xy = None
        self._chest_handoff_bag = None
        self._seen_chest_coords = []
        self._chest_requeue_counts = {}
        self._evac_defer_logged = False
        # ★ 2026-12-03 批次1B：新局清零倒计时锚点/轮询节流（reader 实例保留复用）。
        self._raid_deadline_at = None
        self._countdown_polled_at = 0.0
        self._nightingale_done = False
        self._nightingale_tries = 0
        # ★ 2026-12-03 154123：新局清零开图血量轮询节流/回血冷却（reader 实例保留复用）。
        self._map_hp_polled_at = 0.0
        self._map_hp_heal_until = 0.0
        self._bag_peak = 0
        self._visited_chests = []
        self._chest_retry = {}
        self._pending_unlooted_chests = []
        # ★ 2026-12-05 fix012126（D006 可回退）：插队名额账本（确认口径用）/
        #   已确认开箱坐标（补猎图标优先排除用）/ 箱点口袋进展闸计数与已清点集。
        self._quota_slots = []
        self._looted_chest_coords = []
        self._chest_pocket_gate_hits = 0
        self._chest_pocket_gate_tid = None
        self._chest_pocket_cleared = set()
        self._green35_active = False
        self._green35_chest_tid = None
        self._green35_chest_xy = None
        self._green35_exit_pending = False
        self._green35_exit_retries = 0
        self._green35_stage_t0 = 0.0
        self._muse_pending = False
        self._muse_done = False
        self.fail_counts = {"locate": 0, "plan": 0, "walk": 0,
                            "close_map": 0, "loot": 0, "evac": 0}
        # Q 前切武器关嗅盒：每次 Q 段只尝试一次（防连按刷屏/来回切槽）。
        self._q_sniff_unarm_tried = False
        # 实时诊断抓帧账本（单局计数 + 上次心跳时间）+ 下一次 set_goal 是否保留阻塞圆。
        self._live_snap_count = 0
        self._live_snap_last_at = 0.0
        self._preserve_obstacles_next = False
        # 空图二次闸：单局「关图重开」次数，防止纹理短暂未刷新时无限刷图。
        self._fullview_refresh_retries = 0
        # ★ 2026-12-05 idv_b14_mapview_alignment（A）：开图复核仍 myloc 的有界重切次数。
        self._fullview_switch_retries = 0
        # ★ 2026-12-07 b34（D006 可回退）：`view=unknown` 无限重开的有界计数随局清零。
        self._fullview_unknown_retries = 0
        # 原生「导航至出口」跟随运行态（EVAC_NATIVE）。
        self._evac_native_t0 = 0.0
        self._evac_native_signal_lost_at = 0.0
        self._evac_native_tried = False
        self._evac_native_last_xy = None
        self._evac_native_stall_since = 0.0
        # 紫箱「原生导航」跟随运行态（CHEST_NATIVE）—— 跨局必须清零，防旧尝试记录
        # 把新局的紫箱永久压掉（D006：enabled=False 时这些字段仅留默认值）。
        self._chest_native_tried = set()
        self._chest_q_fail_native_pending = False
        self._chest_native_t0 = 0.0
        self._chest_native_signal_lost_at = 0.0
        # ★ 2026-12-03 fix_210532 批次2：低头俯角 / 原地寻链拍数 / 绿0 预走预转消费位。
        #   `__init__` 末尾就是本 `reset()`，故两条构造路径都在此统一初始化。
        self._chest_native_pitch_deg = 0.0
        self._chest_native_scans = 0
        self._chest_native_total_scans = 0
        self._chest_native_eye_resets = 0
        self._chest_native_last_scan_no_fp = False
        self._chest_native_prev_frame = None
        self._chest_native_stall_count = 0
        self._chest_native_jumps = 0
        self._chest_native_orbits = 0
        self._chest_native_orbit_flip = 0
        self._indoor_entry_advance_done = False
        # PC 出口返程的全套运行态（防跨局/跨撤离污染）。
        self._clear_exit_state()

    def _clear_exit_state(self):
        """清空 PC 出口门→室外返程→Submit 的全部运行态（reset/request_evac 共用）。"""
        self._exit_door_pressed = False
        self._exit_door_ring_seen = False
        self._exit_door_at = 0.0
        self._exit_door_press_at = 0.0
        self._exit_door_retries = 0
        self._exit_door_step = 0
        self._exit_door_swept = 0
        self._exit_door_sweep_done_at = 0.0
        # 快读门提示上次全屏 OCR 复查时刻（`_begin_exit_door` 置 now，进来先免 OCR）。
        self._exit_door_ocr_at = 0.0
        self._exit_pin = None
        self._exit_walker = None
        self._exit_wp_idx = 0
        self._exit_outdoor_t0 = 0.0
        self._exit_outdoor_steps = 0
        self._exit_outdoor_gone = 0
        self._exit_outdoor_lost = 0
        self._exit_outdoor_min_x = None
        self._exit_outdoor_extra = 0
        self._exit_outdoor_last_base = None
        self._exit_outdoor_last_screen = None
        self._exit_outdoor_stuck = 0
        self._exit_outdoor_traveled = 0.0
        self._exit_outdoor_start_y = None
        # ★ 2026-12-07 b35 P0-3（D006 可回退）：返程起点 base x（净西进度基准）。
        self._exit_outdoor_start_x = None
        self._exit_calib_stage = 0
        self._exit_calib_base = None
        self._exit_vec_w = None
        self._exit_vec_d = None
        # ★ 2026-12-04 210844：新一轮返程允许再次重断言奔跑态（单局仍只一次）。
        self._outdoor_run_reasserted = False
        self._outdoor_run_verified_running = False
        self._outdoor_run_post_calib_checked = False
        self._exit_submit_t0 = 0.0
        self._exit_submit_rechecks = 0
        self._exit_confirm_t0 = 0.0
        # ★ 2026-11-29 真机缺陷 A：室外确认每轮只点一次「我的位置」（防连点刷屏）；
        #   Submit 等待两轮复核仍无按钮且确认在室外 → 停在 EVAC_HANDOFF 防重弹 Extract。
        self._exit_confirm_myloc_tried = False
        self._exit_submit_stuck_done = False
        self._prep_room_confirmed = False
        self._prep_safebox_done = False
        self._safebox_t0 = 0.0
        self._safebox_sweeps = 0
        self._safebox_steps = 0
        self._safebox_f_presses = 0
        self._safebox_last_f_t = 0.0
        # ★ 2026-12-04 fix_140751：封缄柜「扫满 8 拍」重试轮计数（reset 清零，防跨局）。
        self._safebox_retries = 0
        self._safebox_pitch_applied = 0.0
        self._safebox_aim_sign = 0.0
        self._safebox_aim_recheck = 0
        self._safebox_loot_cycle = 0
        self._safebox_loot_rearm_t = 0.0
        # ★ 2026-12-20 b47：室外返程无地标「卡死 → 直角三角形绕行」运行态。
        self._od_detour_reset()

    def _od_detour_reset(self):
        """b47：清空室外返程绕行状态（_clear_exit_state / 重入 EXIT_OUTDOOR_WALK 共用）。"""
        self._od_detour_state = ""          # "" | "lift" | "cross" | "drop"
        self._od_detour_origin = None       # 卡点屏幕坐标 (x, y)
        self._od_detour_dir = -1.0          # -1 = 屏幕上方（y 减小）；+1 = 下方
        self._od_detour_goal_y = 0.0        # 抬升目标屏幕 y
        self._od_detour_goal_x = 0.0        # 横穿目标屏幕 x（回落被挡会继续向西 -80）
        self._od_detour_last_pos = None     # 上一拍屏幕坐标（量位移）
        self._od_detour_stuck = 0           # "" 态连续零位移拍数
        self._od_detour_stall_n = 0         # 绕行各阶段连续零位移拍数
        self._od_detour_ticks = 0           # 本轮绕行已走拍数
        self._od_detour_flips = 0           # 抬升撞墙翻向次数（≤1）
        self._od_detour_drop_blocked = False  # b60: drop 被挡切回 cross 后的防乒乓锁
        self._od_detour_drop_retry_x = 0.0    # b60: drop 被挡瞬间的 x（须再西移 ≥ clear_px）
        self._od_prelift_done = False         # b78: 单轮室外返程仅主动北绕一次
        self._od_detour_drop_retries = 0      # b60: drop 被挡重试次数

    @property
    def map_open(self):
        return bool(self._map_open)

    @property
    def evac_mode(self):
        return bool(self._evac_mode)

    @property
    def evac_handoff_ready(self):
        return bool(self._evac_handoff_ready)

    @property
    def run_icon_reader(self):
        """左下角跑步图标读取器（可注入替身；未注入时惰性构造）。"""
        if self._run_icon_reader is None:
            from core import hud as _hud
            self._run_icon_reader = _hud.RunIconReader()
        return self._run_icon_reader

    def _parse_targets(self):
        out = []
        if self.purple_patrol_route_enabled and self.purple_patrol_targets:
            raw = self.purple_patrol_targets
        elif self.simple_route:
            raw = self.simple_loot_targets or ()
        else:
            raw = self.cfg.get("loot_targets", ()) or ()
        for item in raw:
            if isinstance(item, str):
                if item == "statue" and not self.muse_priority:
                    continue
                out.append({"id": item, "kind": "node", "xy": None})
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                out.append({"id": str(item[0]), "kind": "xy",
                            "xy": (float(item[1][0]), float(item[1][1]))})
            elif isinstance(item, dict) and item.get("id"):
                xy = item.get("xy") or item.get("canvas_xy")
                out.append({"id": str(item["id"]),
                            "kind": "xy" if xy else "node",
                            "xy": (float(xy[0]), float(xy[1])) if xy else None})
        return out

    def _reset_stall(self):
        self._stall_count = 0
        self._prev_obs_xy = None
        self._prev_obs_at = None
        self._last_nav_hold_sec = 0.0
        # ★ 2026-12-04 Step6 P0：跨局/重开清零连续定位失败脱盲计数。
        self._locate_cooldown_streak = 0
        # ★ 2026-12-13 P0：跨局/重开清零开图失败恢复链的连续计数与盲走下标。
        self._open_map_fail_streak = 0
        self._open_map_blind_idx = 0
        self._open_map_blind_used = 0

    def request_evac(self, reason="threshold"):
        """由 Explore 调用：切撤离，下一拍先 A* 到 exit。"""
        if not self._evac_mode:
            self._evac_mode = True
            self._evac_reason = reason
            # 时间预算/提前撤离时不能把绿3.5 防困状态带进 exit。
            self._green35_clear()
            self._queue = []
            self._target = {"id": "exit", "kind": "node", "xy": None}
            self._target_spec = "exit"
            self._need_goal = True
            self.phase = NAV_OPEN
            self._q_target = None
            # ★ 2026-12-03 175228：撤离是新一段流程，Q 俯仰累计清零。
            self._q_pitch_aim_steps = 0
            # ★ 2026-12-04 Step6 P0：撤离是新一段流程，连续定位失败脱盲计数清零。
            self._locate_cooldown_streak = 0
            # ★ 2026-12-07 b34（D006 可回退）：撤离是新一段流程，`view=unknown`
            #   无限重开计数与门前面向运行态一并清零，防探索段残留带进出口段。
            self._fullview_unknown_retries = 0
            self._door_face_done = False
            self._door_faced = False
            self._door_face_deg = 0.0
            # ★ 2026-12-03（201113 打怪前开门）：撤离是新一段流程，开门冷却时间戳清零。
            self._fight_door_opened_at = 0.0
            self._q_pitch_offset_deg = 0.0
            self._q_pitch_stage = 0
            self._q_pitch_pass_done = False
            self._evac_handoff_ready = False
            self._evac_stuck_rounds = 0
            self._stuck_anchor = None
            # ★ b25（D006）：撤离是新一段流程，清零「本 goal 未迈第一步」守卫。
            self._stuck_awaiting_first_step = False
            # ★ 2026-12-01 lead（115857 · D006）：撤离几何已知静态，清空持久死路封带。
            _nav_ev = getattr(self, "_navigator", None)
            if _nav_ev is not None and hasattr(_nav_ev, "clear_persistent_obstacles"):
                _nav_ev.clear_persistent_obstacles()
            self._stuck_since = 0.0
            self._stuck_replans = 0
            self._stuck_origin = None
            self._stuck_box_hist = []
            # ★ 201209 Batch 3B（审阅修正）：撤离是新一段流程，3D 逃生运行态/
            #   窄道升级标记/跨目标同点记录全部清零，防上一段状态带进出口。
            self._stuck_3d_state = None
            self._narrow_guard_escalate = False
            self._last_stuck_skip_xy = None
            self._same_spot_skip_count = 0
            self._reset_stall()
            # ★ 2026-12-03 164903：撤离是新一段流程，空挥样本/放弃抑制窗清零。
            self._fight_hit_radii = []
            self._fight_giveup_until = 0.0
            self._fight_giveup_streak = 0
            self._fight_last_giveup_at = 0.0
            self._fight_hard_suppress_until = 0.0
            self._fight_hp_at_giveup = None
            self._map_threat_nohit_xy = None
            self._map_threat_nohit_until = 0.0
            # ★ 2026-12-03 175228：撤离是新一段流程，大地图红标盲挥计数清零。
            self._fight_map_red_hits = 0
            # ★ 2026-12-06 b29 P0-2：撤离是新一段流程，大地图红标方位角清零。
            self._map_threat_bearing = None
            # ★ 2026-12-06 b28 P0-1：撤离是新一段流程，小雷达命中计数清零。
            self._fight_radar_hits = 0
            self._door_target = None
            # ★ 2026-12-04 223804：撤离是新一段流程，门框角侧滑运行态清零。
            self._door_slide_rounds = 0
            self._door_slide_extra = 0
            self._door_extra_budget_sec = 0.0
            self._door_slide_flip = 0
            self._door_jump_tried = False
            # ★ 2026-11-29：撤离是新一段流程，出口门/室外返程运行态全部重来。
            self._clear_exit_state()
            # ★ 2026-11-30：每次切撤离给一次全新的原生「导航至出口」尝试机会。
            self._evac_native_tried = False
            # ★ 2026-12-03 Batch B2：撤离是新一段流程，紫箱原生导航尝试记录/计时清零。
            self._chest_native_tried = set()
            self._chest_native_t0 = 0.0
            self._chest_native_signal_lost_at = 0.0
            # ★ 2026-12-04 174549（配额补猎 · D006）：撤离是新一段流程，补猎运行态清零。
            self._hunt_used = False
            self._hunt_t0 = 0.0
            self._hunt_active = False
            # ★ 2026-12-03 fix_210532 批次2：撤离是新一段流程，低头俯角/寻链拍数归零
            #   （`_indoor_entry_advance_done` 刻意不复位：进楼预走预转单局只做一次）。
            self._chest_native_pitch_deg = 0.0
            self._chest_native_scans = 0
            self._chest_native_total_scans = 0
            self._chest_native_eye_resets = 0
            self._chest_native_last_scan_no_fp = False
            self._chest_native_prev_frame = None
            self._chest_native_stall_count = 0
            self._chest_native_jumps = 0
            self._chest_native_orbits = 0
            self._chest_native_orbit_flip = 0
            self._door_visual_turns = 0
            # ★ 184617：新一轮撤离重新允许输出一次「阈值延后」日志。
            self._evac_defer_logged = False
            if self.log:
                self.log("[GlobalRoute] 切撤离（%s）→ A* 到 exit" % reason)

    def should_defer_threshold_evac(self, now=None, bag_peak=None):
        """阈值已达标但紫箱/缪斯未完成时，先不切撤离（184617 + 2026-12-03 · D006）。

        仅当「紫箱巡检/房间闭环路线开启 + 未撤离 + (紫箱确认数 < purple_chest_max
        或缪斯盒待拿) + 仍有非 exit 活 +
        剩余预算 > evac_defer_min_remaining_budget_sec」才延后。
        D006 回退：evac_require_two_chests_enabled=False 且
        evac_require_muse_enabled=False ⇒ 恒 False（阈值到即撤）。
        """
        if self._safe_num(bag_peak) is not None:
            self.sync_backpack_peak(bag_peak)
        if not (self.evac_require_two_chests_enabled
                or self.evac_require_muse_enabled):
            return False
        if not (self.purple_patrol_route_enabled or self.room_loop):
            return False
        if self._evac_mode:
            return False
        confirmed = (self._purple_looted
                     if self.chest_bag_looted_confirm_enabled
                     else self._purple_added)
        statue_pending = bool(
            (self._target is not None
             and (self._target.get("id") == "statue"
                  or self._target.get("kind") == "statue"))
            or any(t.get("id") == "statue" or t.get("kind") == "statue"
                   for t in self._queue))
        need_chests = bool(self.evac_require_two_chests_enabled
                           and confirmed < self.purple_chest_max)
        need_muse = bool(self.evac_require_muse_enabled and self.muse_priority
                         and (not self._muse_done)
                         and ("statue" not in self._failed)
                         and statue_pending)
        if not (need_chests or need_muse):
            return False
        has_work = bool(self._queue) or (
            self._target is not None and self._target.get("id") != "exit")
        if not has_work:
            return False
        # ★ 2026-12-03 批次1B：真实倒计时已逼近阈值 → 停止延后，立即带包撤离
        #   （D006 回退：raid_countdown_evac_enabled=False / threshold=0 不生效）。
        if (self.raid_countdown_evac_enabled
                and self._raid_deadline_at is not None
                and self.raid_countdown_threshold_evac_sec > 0):
            now_v = float(now) if now is not None else float(self.clock())
            if (self._raid_deadline_at - now_v) \
                    <= self.raid_countdown_threshold_evac_sec:
                return False
        if (self.evac_on_timeout and self.time_budget_sec > 0
                and self._started_at is not None):
            now_v = float(now) if now is not None else float(self.clock())
            if (self.time_budget_sec - (now_v - self._started_at)) \
                    <= self.evac_defer_min_remaining_budget_sec:
                return False
        if not self._evac_defer_logged and self.log:
            self._evac_defer_logged = True
            self.log("[GlobalRoute] 阈值已达标但目标未满（紫箱 %d/%d、缪斯=%s）"
                     "且剩余预算充足 → 延后撤离"
                     % (confirmed, self.purple_chest_max,
                        bool(self._muse_done)))
        return True

    def on_state_exit(self, ctx):
        """离开 Explore 时只做安全清零：WASD 全松、记录“下次必须重开图”。"""
        # ★ 2026-12-07 b35（D006 可回退）：先幂等松掉持续按住，再走旧全松。
        self._release_nav_hold(ctx)
        try:
            ctx.motion.stop()
        except Exception:
            pass
        # ★ 2026-11-29：撤离出楼/室外返程/Submit 等待被 Explore⇄Fight/Loot 打断时，
        #   只做安全清零、**保留相位**（否则回来会丢掉撤离进度、重新走 exit）。
        if self.phase in _EXIT_PHASES:
            self._needs_reopen = True
            self._map_open = False
            return
        if self._map_open or self.phase in (NAV_OPEN, NAV_OPEN_WAIT, NAV_WALK,
                                            NAV_CLOSE, EVAC_HANDOFF, DOOR_OPEN,
                                            STUCK_3D_ESCAPE, CHEST_NATIVE):
            self._needs_reopen = True
        self._map_open = False
        self._need_goal = True
        # ★ 201209：3D 逃生是关图调视角的一次性动作；被打断即作废，重开图后重规划。
        self._stuck_3d_state = None
        # Q/门相位跨 `Explore ⇄ Loot` 保留：开箱回来还要续扫/续门，不能从头重开图。
        # EVAC_HANDOFF 也要保留：已把 MapNav 交出去，回到 Explore 时只能继续退 Extract，
        # 不能再抢开一次图。
        # ★ 2026-12-03 Batch B2：CHEST_NATIVE 同理 —— 跟紫箱原生导航时被怪打断
        #   （Explore→Fight）回来要续跟指引，不能把相位清成 NAV_OPEN 重新 A*。
        if self.phase in (Q_START, Q_TRIGGER, Q_WAIT, Q_AIM, Q_APPROACH,
                          Q_SWEEP, Q_LOOT, Q_DONE, DOOR_CHECK, EVAC_HANDOFF,
                          CHEST_NATIVE, EXIT_DOOR, EXIT_OUTDOOR_CONFIRM,
                          EXIT_OUTDOOR_WALK, EXIT_SUBMIT_WAIT):
            return
        self.phase = NAV_OPEN

    # ------------------------------------------------------- 转向 / 僵死看门狗接口
    #: 这些相位里 3D 画面本来就几乎不动（Q 徽章高亮、门逼近/开门动画），
    #: Explore 的「画面僵死」全屏帧差看门狗判据不成立，必须豁免 —— 否则
    #: 4.0s 没变化就 L1/L2 强行转向，把 Q 对准与 DOOR_OPEN 逼近打断（真机实锤）。
    _STALL_EXEMPT_PHASES = (NAV_OPEN, NAV_OPEN_WAIT, NAV_WALK, NAV_CLOSE,
                            Q_START, Q_TRIGGER, Q_WAIT, Q_AIM, Q_APPROACH,
                            Q_SWEEP, Q_LOOT, Q_DONE, DOOR_OPEN, DOOR_CHECK,
                            STUCK_3D_ESCAPE, CHEST_NATIVE,
                            EXIT_DOOR, EXIT_OUTDOOR_CONFIRM, EXIT_OUTDOOR_WALK,
                            EXIT_SUBMIT_WAIT)

    def should_exempt_stall(self):
        """当前相位是否应豁免旧的画面僵死看门狗（D006：开关关掉恒 False）。"""
        if not self.stall_exempt_interactive:
            return False
        # ★ 2026-12-04 fix_140751（D006 可回退）：准备房间待提交期（已确认在房间、
        #   Submit 未弹出）画面本就静止，旧 4s 帧差看门狗会触发 L3「+180°+长距离
        #   前进」把角色反推出蓝门掉进室外草丛。此期 EVAC_HANDOFF 必须豁免。
        if self.phase == EVAC_HANDOFF and self._exit_submit_stuck_done:
            return True
        return self.phase in self._STALL_EXEMPT_PHASES

    def mark_camera_turned(self, reason="camera_turn"):
        """任意 3D 镜头转向后：旧 WASD 向量作废，下一次 `_set_goal` 强制重标定。

        ★ 2026-11-28 真机缺陷 3：`wood_2` 经历 Q_AIM / Q_SWEEP / L1/L2 后切 `exit`，
          仍沿用旧 `vec_w=(-7.90, -20.23)` ⇒ 撤离方向错乱卡死。任何改变镜头朝向的
          路径都必须调这里，让 `_set_goal(reset_vectors=True)` 单拍重标定。
        """
        was_needed = bool(self._need_recalib)
        self._need_recalib = True
        self._need_goal = True
        if was_needed:
            # 同一段转向还没被 `_set_goal` 消费：向量已作废，重复通知不重复打扰
            # （stall 自救动作会连拍几十次走这条路，否则日志/作废调用会刷屏）。
            return
        if self.log:
            self.log("[GlobalRoute] 镜头转向（%s）→ 标记重标定 WASD 向量" % reason)
        if self._navigator is None:
            return
        try:
            walker = getattr(self._navigator, "walker", None)
            fn = getattr(walker, "invalidate_vectors", None)
            if callable(fn):
                fn(reason)
        except Exception:                            # noqa: BLE001
            pass

    # ------------------------------------------------------------- 动作执行
    def _attach_entry_walker(self, ctx):
        """继承 EntryNode 真机标定过的 walker（方向轴只标一次，别每个目标重解）。

        2026-11-25 真机：`set_goal` 默认丢弃旧向量、用单键重新反解；一旦第一
        个探测键正撞墙，解出来的轴就可能反向，整段导航朝目标反方向走。EntryNode
        已经用真实位移标定过，交给 GlobalNavigator 直接复用。

        ★ 2026-11-28 真机缺陷 4：室外 EntryNode 向量 `(36.0,-9.0)` 被带进室内，
          与室内真实朝向差 >90°，进楼后 70s 连撞 3 次卡死。严守红线 4
          （`calib_reuse_entry_vector=False`）：`reuse_entry_walker` 默认 False，
          这里直接不继承；D006 回退：config 改 True 恢复旧行为。
        """
        if not self.reuse_entry_walker:
            return
        if self._entry_walker_attached:
            return
        walker = getattr(ctx, "entry_walker", None)
        if walker is None or getattr(self, "navigator", None) is None:
            return
        self.navigator.walker = walker
        self._entry_walker_attached = True
        if self.log:
            self.log("[GlobalRoute] 继承 EntryNode 标定 walker：vec_w=%s vec_d=%s"
                     % (getattr(walker, "vec_w", None),
                        getattr(walker, "vec_d", None)))

    def _actual_map_open(self, ctx):
        """真实地图闸（不是 self._map_open 缓存）。读不出返回 None。

        ★ 2026-11-25 真机：缓存/上一拍帧不等于当前 UI；必须先重抓一帧再判。
        否则实际地图已开、`ctx.frame` 还是关图帧 → `_close_map` 看到 False，
        直接跳过按 G，接着就在地图上出刀。
        """
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
            from core import nav as _nav
            actual = _nav.map_is_open(ctx)
            # ★ run10：模板闸在全览已开时偶发读 false；`NavBrain.map_open` 是
            #   open_map/close_map 自己维护的同一路状态，闸读 false 时用它兜底。
            if actual is False:
                # ★ run10：模板闸在全览已开时偶发读 false；`MapReader.read_location`
                #   在同一帧能读到 fullview/myloc，是比开关缓存更硬的独立证据。
                if self._map_open or self._brain_map_open():
                    try:
                        data = self.map_reader.read_location(
                            getattr(ctx, "frame", None))
                        if (data or {}).get("found") and \
                                (data or {}).get("view") in (None, "fullview", "myloc"):
                            return True
                    except Exception:                # noqa: BLE001
                        pass
                try:
                    b = _nav.brain()
                    if bool(getattr(b, "map_open", False)):
                        return True
                except Exception:                    # noqa: BLE001
                    pass
            return actual
        except Exception:                            # noqa: BLE001
            return None

    def _sync_actual_map(self, ctx):
        """把缓存 `_map_open` 与真实闸同步；返回三态真实值。

        ⚠️ 导航相位（NAV_OPEN_WAIT/NAV_WALK/NAV_CLOSE）里闸偶发读 false 时
        **保留缓存 true**：`_open_map` 刚成功开过图，不能因为模板闸没读到就把
        “地图开着”这件事忘掉，否则下一步会在全览上直接出刀（run10 实锤）。
        """
        actual = self._actual_map_open(ctx)
        if actual is True:
            self._map_open = True
        elif actual is False:
            if self.phase not in (NAV_OPEN_WAIT, NAV_WALK, NAV_CLOSE):
                self._map_open = False
        return actual

    def _brain_map_open(self):
        """`NavBrain` 自己维护的开关状态（闸读不出来时用于确认“曾经开过”）。"""
        try:
            from core import nav as _nav
            return bool(getattr(_nav.brain(), "map_open", False))
        except Exception:                            # noqa: BLE001
            return False

    def _map_gate_says_open(self, ctx):
        """只认原始模板闸；用于识别“闸读 false 但 brain 记着已开”的盲区。"""
        try:
            from core import nav as _nav
            return _nav.map_is_open(ctx) is True
        except Exception:                            # noqa: BLE001
            return False

    def _open_map(self, ctx, act, ready):
        ok = False
        if self._open_map_fn is not None:
            ok = bool(self._open_map_fn(ctx, act))
        else:
            from core import nav as _nav
            ok = bool(_nav.open_map(ctx, act, log=self.log))
        if not ok:
            return False
        # PC 开图规范：全览按钮在历史真实帧里是 **toggle**（全览⇄我的位置），
        # 所以不能“无脑点一次”：重开图若仍停在全览，这一下会切回 myloc。
        # 策略：点一次 → 用钉位复核；若疑似 myloc 且/或被切换，冷却后再点一次。
        if self.open_wait_sec > 0:
            time.sleep(self.open_wait_sec)
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
            offset = self._screen_to_canvas_offset()
            pt = tuple(config.MAP_UI.get("fullview", (1656, 975)))
            for attempt in range(2):
                if attempt and self.view_retry_gap_sec > 0:
                    time.sleep(self.view_retry_gap_sec)
                act(ctx, "全局路线：切全览" if attempt == 0
                    else "全局路线：全览复核补切",
                    ready.get("nav_map", False),
                    ctx.inp.tap, pt[0], pt[1], hold_ms=70, human=False)
                if self.fullview_wait_sec > 0:
                    time.sleep(self.fullview_wait_sec)
                # ★ 点全览后必须重抓帧：`nav.open_map` 的闭环只抓到了
                #   “地图已开”的那一帧，可能还是默认 myloc；不重抓会让
                #   `_read_location` 连续看到 myloc，3 次后误退避（21:13 第二轮实锤）。
                if callable(grab):
                    grab()
                pinned = False
                try:
                    data = self.map_reader.read_location(getattr(ctx, "frame", None))
                    player = (data or {}).get("player") or {}
                    pinned = bool(self._looks_like_view_pin(data))
                    if self.log:
                        self.log("[GlobalRoute] 全览确认：第%d次 view=%s player=%s area=%s%s"
                                 % (attempt + 1, (data or {}).get("view"),
                                    player.get("center"), player.get("area"),
                                    "（疑似 myloc）" if pinned else ""))
                    # 开门这一拍就把有效全览盘心记下来，作为紧接着定位失败时的兜底；
                    # 不能只依赖下一拍 `_screen_prior`，否则地图/UI 一闪就丢锚点。
                    if (not pinned and offset is not None
                            and (data or {}).get("view") in (None, "fullview")
                            and player.get("center")):
                        self._last_screen_prior = (
                            float(player["center"][0]) + offset[0],
                            float(player["center"][1]) + offset[1])
                        self._last_screen_prior_at = time.time()
                except Exception:                    # noqa: BLE001
                    pinned = False
                if not pinned:
                    break
            act(ctx, "全局路线：安全光标位", ready.get("nav_map", False),
                ctx.inp.move_cursor, self.cursor_safe_xy[0], self.cursor_safe_xy[1])
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 全览/光标动作异常（不影响已开图）：%r" % (e,))
        # ★ 2026-12-04 Step6：开图成功清位移基线，避免跨开关图 7s 算出假低速。
        #   保留 _run_walk_since/_run_walk_last_at，便于正常关图间隙补右键仍生效。
        self._prev_obs_xy = None
        self._prev_obs_at = None
        self._last_nav_hold_sec = 0.0
        self._map_open = True
        self._needs_reopen = False
        self._intercept_done = False
        self._chest_scan_at = 0.0
        self._opened_at = self.clock()
        # ★ 2026-12-05 idv_b14_mapview_alignment（B）：本次开图已走完
        #   「关图→重开→点全览」流程，强制重开标志消费掉。
        self._force_reopen_next = False
        return True

    def _release_nav_hold(self, ctx):
        """★ 2026-12-07 b35 P0-1（D006 可回退）：幂等松键（仅按住时动 motion）。

        只在 `_nav_holding=True` 时调一次 `motion.stop()` 并清账本；未按住时零调用、
        零副作用。所有相位出口/异常分支都必须经过它，绝不把 WASD 粘到下一相位。
        """
        if not bool(getattr(self, "_nav_holding", False)):
            return False
        try:
            _motion(ctx).stop()
        except Exception:                            # noqa: BLE001
            pass
        self._nav_holding = False
        self._nav_held_keys = ()
        self._nav_hold_last_t = 0.0
        return True

    def _call_hold_keys(self, act, ctx, label, motion_ready, keys, dur, *,
                        continuous=False):
        """★ 2026-12-07 b35 P0-1（D006 可回退）：统一 WASD 下发入口。

        · `continuous=False`：严格 3 位置参调 `act(..., _hold_keys, ctx, keys, dur)`，
          与旧版逐字节等价（100% 兼容既有单测桩）。
        · `continuous=True`：附加 `release=False`（不松键）；老桩不支持 `**kwargs`
          抛 `TypeError` 时自动回退旧调用，并返回 `held=False`（绝不假装按住）。
        返回 `(ok, held)`：`held=True` 表示按键确实仍按着（调用方置 `_nav_holding`）。
        """
        if not continuous:
            ok = act(ctx, label, motion_ready, _hold_keys, ctx, keys, dur)
            return bool(ok), False
        try:
            ok = act(ctx, label, motion_ready, _hold_keys, ctx, keys, dur,
                     release=False)
        except TypeError:
            ok = act(ctx, label, motion_ready, _hold_keys, ctx, keys, dur)
            return bool(ok), False
        return bool(ok), True

    def _close_map(self, ctx, act):
        # ★ 2026-12-07 b35：关图前先松掉持续按住的 WASD（幂等，不粘键）。
        self._release_nav_hold(ctx)
        if self._close_map_fn is not None:
            ok = bool(self._close_map_fn(ctx, act))
        else:
            from core import nav as _nav
            ok = bool(_nav.close_map(ctx, act, log=self.log))
        self._map_open = not bool(ok)
        if ok:
            # ★ 2026-12-04 Step6：关图成功清位移基线（保留 _run_walk_* 供间隙补右键）。
            self._prev_obs_xy = None
            self._prev_obs_at = None
            self._last_nav_hold_sec = 0.0
        if ok and self.settle_sec > 0:
            time.sleep(self.settle_sec)
        return bool(ok)

    def _force_close_map(self, ctx, act, ready):
        """阶段说地图必然开着、但模板闸读不到时，按一次 G 兜底。

        只在 `NAV_WALK`/`NAV_OPEN_WAIT` 这类“地图已开”相位使用，避免把
        “本来关着”的地图误按开；动作仍走 `act` 权限闸。
        """
        sent = False
        key = "g"
        # ★ 2026-12-07 b35：强制关图同样是「离开按住态」的硬出口，先幂等松键。
        self._release_nav_hold(ctx)
        try:
            from core import nav as _nav
            key = str(getattr(_nav.brain(), "open_key", "g") or "g")
        except Exception:                            # noqa: BLE001
            key = "g"
        try:
            act(ctx, "全局路线：强制关地图(%s)" % key, ready.get("nav_map", False),
                ctx.inp.key_tap, key)
            sent = True
        except Exception:                            # noqa: BLE001
            sent = False
        if self.settle_sec > 0:
            time.sleep(self.settle_sec)
        self._map_open = False
        # ★ 2026-12-04 Step6：强制关图同样清位移基线（保留 _run_walk_*）。
        self._prev_obs_xy = None
        self._prev_obs_at = None
        self._last_nav_hold_sec = 0.0
        self._map_close_forced = True
        self._needs_reopen = True
        try:
            from core import nav as _nav
            _nav.brain().map_open = False
        except Exception:                            # noqa: BLE001
            pass
        if self.log:
            self.log("[GlobalRoute][打怪] 导航相位地图应开、但闸读不到；已强制补按 G 关图(key=%s)"
                     % key)
        return sent

    def _save_live_snap(self, ctx, tag, now=None, force=False):
        """实时诊断抓帧：周期心跳 + 关键事件强制落盘（默认关，D006）。

        桌面真机由用户在管理员终端跑，Agent 侧只能 `read_file` 看 `latest.jpg`：
          · 绝不抛异常、绝不阻塞主循环（写盘/编码失败静默返回 False）；
          · 单局最多 `live_snap_max_files` 张，防占盘；
          · 非 force 时按 `live_snap_interval_sec` 节流。
        """
        if not self.live_snap_enabled \
                or self._live_snap_count >= self.live_snap_max_files:
            return False
        ts_now = float(self.clock() if now is None else now)
        if (not force and self._live_snap_last_at > 0
                and (ts_now - self._live_snap_last_at)
                < self.live_snap_interval_sec):
            return False
        frame = _ctx_frame(ctx)
        if not (hasattr(frame, "shape") and hasattr(frame, "dtype")
                and len(getattr(frame, "shape", ()) or ()) >= 2):
            return False
        try:
            import cv2
            d = self.live_snap_dir or os.path.join("logs", "live_snaps")
            if not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_"
                           for ch in str(tag or "snap"))[:48] or "snap"
            ok, buf = cv2.imencode(".jpg", frame,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if not ok:
                return False
            data = buf.tobytes()
            idx = int(self._live_snap_count) + 1
            name = "%s_%03d_%s.jpg" % (
                time.strftime("%H%M%S", time.localtime(ts_now)), idx, safe)
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(data)
            with open(os.path.join(d, "latest.jpg"), "wb") as fh:
                fh.write(data)
            self._live_snap_count = idx
            self._live_snap_last_at = ts_now
            return True
        except Exception:                            # noqa: BLE001
            return False

    # --------------------------------------------------------------- 主入口
    def tick(self, ctx, now, act, percept=None, ready=None):
        """一拍。返回 `(handled, next_state)`；next_state ∈ None/Loot/Extract/MapNav。

        ★ 外层只做周期心跳抓帧（`live_snap_enabled=False` 时零开销）：
          任何分支返回后都补一张 `tick_<phase>`，供真机侧实时看画面。
        """
        res = self._tick_impl(ctx, now, act, percept=percept, ready=ready)
        self._save_live_snap(ctx, "tick_%s" % self.phase, now, force=False)
        return res

    def _maybe_nightingale_emergency(self, ctx, act, ready, now):
        if not (self.nightingale_emergency_enabled and self._evac_mode):
            return False
        if self._nightingale_done or self._nightingale_tries >= self.nightingale_emergency_max_tries:
            return False
        if self._raid_deadline_at is None or self.nightingale_emergency_remain_sec <= 0:
            return False
        remain = float(self._raid_deadline_at - now)
        if not (0.0 < remain <= self.nightingale_emergency_remain_sec):
            return False
        if str(self.phase or "").lower() in ("evac_handoff", "submit", "done"):
            return False
        was_map_open = bool(self._map_open)
        try:
            self._release_nav_hold(ctx)
            if self._map_open:
                self._close_map(ctx, act)
            from core.nightingale import try_nightingale_emergency_submit
            self._nightingale_tries += 1
            res = try_nightingale_emergency_submit(
                ctx, act,
                gate=bool(ready.get("nav_map", True)),
                threshold=self.nightingale_emergency_icon_threshold,
            )
            status = str((res or {}).get("status", "unknown"))
            if status in ("submitted", "empty"):
                self._nightingale_done = True
            if self.log:
                self.log("[GlobalRoute][夜莺] 剩余 %.0fs 触发保底提交 -> %s" % (remain, res))
            if (self.nightingale_reopen_map_enabled
                    and was_map_open
                    and self.phase == EXIT_OUTDOOR_WALK):
                self._exit_outdoor_lost = 0
                self._exit_pin = None
                reopened = bool(self._open_map_bare(ctx, act, ready))
                if self.log:
                    self.log("[GlobalRoute][夜莺] 室外返程提交后重开地图=%s"
                             % ("成功" if reopened else "失败"))
            return status == "submitted"
        except Exception as exc:                     # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute][夜莺] 异常跳过：%s" % exc)
            return False

    def _poll_raid_countdown(self, ctx, now):
        """节流读顶部「倒计时 mm:ss」，把真实剩余秒锚到本地时钟（2026-12-03 · D006）。

        · 仅「闸开启 + 地图已关 + 未撤离」时读（开图会盖住顶部条带，必读空）；
        · 非 numpy 帧（测试 mock / 空抓帧）直接返回 None，且不写轮询时间（不污染 mock）；
        · 读不到 / OCR 异常一律安全吞掉，绝不把空读数当 0 倒计时。
        """
        if not (self.raid_countdown_evac_enabled
                and not self._map_open and not self._evac_mode):
            return None
        if (self._countdown_polled_at > 0
                and self.raid_countdown_poll_sec > 0
                and (now - self._countdown_polled_at)
                < self.raid_countdown_poll_sec):
            return None
        frame = _ctx_frame(ctx)
        try:
            import numpy as _np
        except Exception:                            # noqa: BLE001
            return None
        if not isinstance(frame, _np.ndarray) or frame.size == 0:
            return None
        self._countdown_polled_at = float(now)
        try:
            res = self.countdown_reader.read(frame)
        except Exception:                            # noqa: BLE001
            res = None
        sec = self._safe_num((res or {}).get("sec"))
        if sec is not None and 0 < sec <= 1200:
            self._raid_deadline_at = float(now) + float(sec)
            if self.log:
                self.log("[GlobalRoute] 同步对局倒计时 %02d:%02d（剩余 %ds）"
                         % (sec // 60, sec % 60, sec))
        return res

    def _maybe_heal_from_map(self, ctx, now, act, ready):
        """开图 NAV_WALK 期间读全览左上角血量 ≤ 阈值 → 关图 → 点按 E → 短等 → 重开图。

        ★ 2026-12-03 154123 真机事故：全览地图开了 69 秒，底部血条 `HpReader` 全程
          跳过检测，血量 40→15→4→1 无人察觉，角色被怪打死（满载 25,000 撤离期）。
          PC 端机制：**开图时按 E 无效**，必须先关图 → 点按 E → 短等生效 → 重开图继续走。

        · D006 回退：`HEAL["enabled"]` / `HEAL["map_hp_enabled"]` 任一 False ⇒ 逐字节旧行为；
        · 只在「图已开 + NAV_WALK」触发，绝不打断 `_EXIT_PHASES` / `DOOR_OPEN` /
          `Q_*` / `CHEST_NATIVE` / `STUCK_3D_ESCAPE`；
        · 先关节流/冷却再抓帧 OCR（冷却期绝不白跑 OCR）；
        · 非 numpy 帧（229 条既有 `FakeCtx(frame=None)` 回归）直接返回，且不写轮询时间；
        · 关图失败绝不在开图态盲按 E（开图时 E 无效，且会浪费技能 CD）。
        """
        hcfg = getattr(config, "HEAL", {}) or {}
        # 动态读取（不走 __init__ 快照）：D006 开关与测试 patch.dict 即时生效。
        enabled = bool(hcfg.get("enabled", False))
        map_hp_enabled = bool(hcfg.get("map_hp_enabled", False))
        if not (enabled and map_hp_enabled):
            return False
        if not (self._map_open and self.phase == NAV_WALK):
            return False
        # 节流：开图 OCR 不便宜，按 map_hp_poll_sec 限频。
        poll_sec = float(hcfg.get("map_hp_poll_sec", 2.5) or 0.0)
        if (self._map_hp_polled_at > 0 and poll_sec > 0
                and (now - self._map_hp_polled_at) < poll_sec):
            return False
        # 回血冷却（E 技能 ~90s；按过后开图只复查不再按，防反复开关图刷屏）。
        if self._map_hp_heal_until > 0 and now < self._map_hp_heal_until:
            return False
        # ★ 2026-12-03 190633：共享冷却闸 —— Explore/HUD 冷却识别写下的 E 到期时间。
        ready_at = getattr(ctx, "_heal_ready_at", None)
        if (ready_at is not None and not isinstance(ready_at, bool)
                and isinstance(ready_at, (int, float))
                and now < float(ready_at)):
            return False
        # 与 Explore 底部血条回血共享冷却（同一技能，两条链路不得连按）。
        base_cd = float(hcfg.get("cooldown_sec", 15.0) or 0.0)
        last_h = getattr(ctx, "_last_heal_at", None)
        if (last_h is not None and not isinstance(last_h, bool)
                and isinstance(last_h, (int, float))
                and base_cd > 0 and (now - float(last_h)) < base_cd):
            return False
        frame = _ctx_frame(ctx)
        if self._map_hp_reader is None:
            # 未显式注入替身 ⇒ 生产路径：只对真实非空 numpy 帧跑 OCR。
            try:
                import numpy as _np
            except Exception:                    # noqa: BLE001
                return False
            if not isinstance(frame, _np.ndarray) or frame.size == 0:
                return False
        self._map_hp_polled_at = float(now)
        try:
            hr = self.map_hp_reader.read(frame)
        except Exception:                        # noqa: BLE001
            hr = None
        # 严格类型守卫：bool / Mock / 字符串一律不当血量（防桩件假值）。
        val = (hr.get("value")
               if isinstance(hr, dict) and hr.get("found") is True else None)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return False
        self._last_hp_val = int(val)
        thresh = int(hcfg.get("hp_threshold", 50) or 50)
        if int(val) > thresh:
            return False
        cd_confirmed = float(hcfg.get("map_hp_heal_cd_confirmed_sec", 75.0) or 75.0)
        cd_retry = float(hcfg.get("map_hp_heal_cd_retry_sec", 20.0) or 20.0)
        wait_sec = float(hcfg.get("map_hp_heal_wait_sec", 0.6) or 0.0)
        # ① 先关图（开图态按 E 无效）；关不掉就等冷却后重试，绝不在开图态盲按 E。
        if not self._close_map(ctx, act):
            if self.log:
                self.log("[GlobalRoute] 开图低血量(%d<=%d)但关图失败 → %.0fs 后重试"
                         % (int(val), thresh, cd_retry))
            self._map_hp_heal_until = float(now) + cd_retry
            return False
        self._grab_frame(ctx)
        # ② 点按 E（唯一动作出口 `act`；严格看 READY["heal"]，单测显式 False 时 fail-closed）。
        ok = act(ctx, "全局路线：开图低血量(%d<=%d)关图按E回血" % (int(val), thresh),
                 bool((ready or {}).get("heal", False)),
                 ctx.inp.key_tap, "e")
        if ok:
            # 共享时间戳（Explore 底部回血链路同源），防两处连按同一技能。
            try:
                ctx._last_heal_at = float(now)
            except Exception:                    # noqa: BLE001
                pass
            if wait_sec > 0:
                time.sleep(wait_sec)
            self._grab_frame(ctx)
            # ③ 底部血条复查 E 是否生效（只有替身注入或真实 numpy 帧才读，绝不给 mock 空帧喂 OCR）。
            val2 = None
            bframe = None
            try:
                bframe = _ctx_frame(ctx)
                readable = self._bottom_hp_reader is not None
                if not readable:
                    try:
                        import numpy as _np
                        readable = (isinstance(bframe, _np.ndarray)
                                    and bframe.size > 0)
                    except Exception:            # noqa: BLE001
                        readable = False
                if readable:
                    hr2 = self.bottom_hp_reader.read(bframe)
                    v2 = (hr2.get("value")
                          if isinstance(hr2, dict) and hr2.get("found") is True
                          else None)
                    if not isinstance(v2, bool) and isinstance(v2, (int, float)):
                        val2 = int(v2)
                        self._last_hp_val = int(val2)
            except Exception:                    # noqa: BLE001
                val2 = None
            # ★ 2026-12-03 190633：读右下角 E 技能冷却（与 Explore 共享）—— 关图按 E 后
            #   HUD 仍显示冷却数字 ⇒ 这一按没生效/被吞，先把共享冷却写满，别反复开关图。
            cd_sec = None
            if bool(hcfg.get("e_cd_reader_enabled", True)):
                try:
                    readable_cd = self._heal_cd_reader is not None
                    if not readable_cd:
                        try:
                            import numpy as _np
                            readable_cd = (isinstance(bframe, _np.ndarray)
                                           and bframe.size > 0)
                        except Exception:            # noqa: BLE001
                            readable_cd = False
                    if readable_cd:
                        cd_res = self.heal_cd_reader.read(bframe)
                        cd_v = (cd_res.get("cd_sec")
                                if isinstance(cd_res, dict)
                                and cd_res.get("found") is True else None)
                        if (not isinstance(cd_v, bool)
                                and isinstance(cd_v, (int, float))
                                and int(cd_v) > 0):
                            cd_sec = int(cd_v)
                except Exception:                    # noqa: BLE001
                    cd_sec = None
            if cd_sec is not None:
                # 冷却中 ⇒ 按技能冷却同样封锁开图重试（共享给 Explore），重开图继续。
                until = float(now) + float(cd_sec)
                self._map_hp_heal_until = max(self._map_hp_heal_until, until)
                try:
                    old_ready = getattr(ctx, "_heal_ready_at", None)
                    shared_until = until
                    if (old_ready is not None and not isinstance(old_ready, bool)
                            and isinstance(old_ready, (int, float))):
                        shared_until = max(float(old_ready), until)
                    ctx._heal_ready_at = shared_until
                except Exception:                    # noqa: BLE001
                    pass
                if self.log:
                    self.log("[GlobalRoute] 开图低血按 E 后检测到 E 技能冷却 %ds"
                             " → %ds 内不再关图重试 → 重开图继续"
                             % (cd_sec, cd_sec))
            elif val2 is not None and val2 > int(val):
                # 血量上升 ⇒ E 生效，按技能满 CD 冷却（防反复开关图）。
                self._map_hp_heal_until = float(now) + cd_confirmed
                # ★ 2026-12-03 190633：同步共享冷却（Explore 底部回血链路同源）。
                try:
                    old_ready = getattr(ctx, "_heal_ready_at", None)
                    confirmed_until = float(now) + cd_confirmed
                    if (old_ready is not None and not isinstance(old_ready, bool)
                            and isinstance(old_ready, (int, float))):
                        confirmed_until = max(float(old_ready), confirmed_until)
                    ctx._heal_ready_at = confirmed_until
                except Exception:                    # noqa: BLE001
                    pass
                if self.log:
                    self.log("[GlobalRoute] 开图低血回血生效：%d → %d"
                             "（E 进入 %.0fs 冷却）→ 重开图继续"
                             % (int(val), int(val2), cd_confirmed))
            else:
                # 读不出/未上升（单帧 OCR 抖动或被吞）⇒ 短冷却后可复查，不永久放弃。
                self._map_hp_heal_until = float(now) + cd_retry
                if self.log:
                    self.log("[GlobalRoute] 开图低血关图按 E 完成（原血量 %d，复查=%s，"
                             "%.0fs 后可复查）→ 重开图继续"
                             % (int(val), val2, cd_retry))
        else:
            # 被 READY["heal"] 闸拦下（单测显式 {"heal": False}）：图已关，短冷却后重开重试。
            self._map_hp_heal_until = float(now) + cd_retry
        # ④ 图已经关了 → 回 NAV_OPEN 让下一拍重开图继续走。
        #   保留 `_target` / `_evac_mode` / `_queue`（未转镜头，不作废 WASD 向量）。
        self._map_open = False
        self.phase = NAV_OPEN
        self._need_goal = True
        return True

    def _tick_impl(self, ctx, now, act, percept=None, ready=None):
        """真正的相位机（返回语义同 `tick`）。"""
        if not self.evac_via_astar:
            # 纯 D006 回退：不接管，Explore 原逻辑继续
            return False, None
        if self._started_at is None:
            self._started_at = now
        ready = dict(ready or {})
        ready.setdefault("nav_map", True)
        ready.setdefault("motion", True)
        ready.setdefault("q_scan", True)
        ready.setdefault("interact", True)
        # ★ 2026-12-03 154123：真机 `Explore` 的 READY 含 "heal": True（低血点按 E）；
        #   单测显式传 {"heal": False} 时仍严格 fail-closed（绝不越过闸门按 E）。
        ready.setdefault("heal", True)
        # ★ 2026-12-07 b35 P0-1（D006 可回退）：只有 NAV_WALK / EXIT_OUTDOOR_WALK 两个
        #   行走相位允许「持续按住」；其余任何相位（开图/开门/Q/战斗/Submit/退避…）
        #   进入本拍先幂等松键，绝不让 WASD 粘着做别的动作。
        if self.phase not in (NAV_WALK, EXIT_OUTDOOR_WALK):
            self._release_nav_hold(ctx)
        self._attach_entry_walker(ctx)
        # ★ 184617：Q 交接紫箱后背包价值已增 → 本拍先确认开箱（防同箱再烧配额）。
        self._sync_chest_handoff_looted(ctx, percept)

        # ★ 2026-12-03 批次1B：同步真实对局倒计时；≤ 硬保底秒数立即撤离
        #   （D006 回退：raid_countdown_evac_enabled=False / hard=0 整闸关闭）。
        self._poll_raid_countdown(ctx, now)
        if (self.raid_countdown_evac_enabled and not self._evac_mode
                and self._raid_deadline_at is not None
                and self.raid_countdown_hard_evac_sec > 0
                and (self._raid_deadline_at - now)
                <= self.raid_countdown_hard_evac_sec):
            self.request_evac("raid_countdown")
        # ★ 2026-12-29 b75（D006 可回退）：最后 60s 未回准备房提交时用夜莺 Y 保底提交。
        if self._maybe_nightingale_emergency(ctx, act, ready, now):
            return False, None

        # ★ 2026-12-04 174549（配额补猎预算闸 · D006）：补猎预算到期 / 倒计时逼近
        #   150s → 清剩余 hunt 目标转撤离（只清 hunt=True，非 hunt 目标不受影响）。
        self._maybe_expire_chest_hunt(now)

        # 全局时间预算
        if (self.evac_on_timeout and not self._evac_mode
                and self.time_budget_sec > 0
                and (now - self._started_at) >= self.time_budget_sec):
            self.request_evac("time_budget")

        # 连续定位失败 → 让 Explore 走安全兜底
        if self.phase == FALLBACK_COOLDOWN:
            if now < self._fallback_until:
                return False, None
            # 退避结束时若图还开着，先按闭环关掉；下一拍 NAV_OPEN 会重新开图并点全览，
            # 避免拿一个停留在 myloc/钉位的旧图继续跑 A*。
            if self._map_open:
                self._close_map(ctx, act)
            self.phase = NAV_OPEN
            self._need_goal = True
            self.fail_counts["locate"] = 0
            # ★ 2026-12-07 b35 P0-4（D006 可回退）：退避醒来必须清粗定位连续计数，
            #   否则醒来首帧再命中 screen_prior 会立刻撞上旧计数（3 次上限）连炸
            #   3 次再睡 6s（131430#R2 / 160805#R3 进楼迷雾白等 20s 的根因）。
            if self.approx_prior_reset_on_cooldown_enabled:
                self._approx_prior_count = 0
            #   连续退避后仍原地不动 ⇒ 关图小步脱盲（轮换 w/d/s/a），挪离门线/遮挡
            #   再开图。104517.log：18 轮原地死循环的根因就是位置卡在门线桥接处
            #   读不到金盘、只退避不挪窝。
            if (self.locate_fail_nudge_enabled
                    and not self._map_open
                    and self._locate_cooldown_streak >= self.locate_fail_nudge_after
                    and self.locate_fail_nudge_sec > 0):
                nudge_key = ("w", "d", "s", "a")[
                    (self._locate_cooldown_streak
                     - self.locate_fail_nudge_after) % 4]
                if act(ctx, "全局路线：连续定位失败脱盲小步 %s %.2fs"
                        % (nudge_key, self.locate_fail_nudge_sec),
                        (ready or {}).get("motion", False), _hold_keys, ctx,
                        [nudge_key], self.locate_fail_nudge_sec):
                    return True, None
            return False, None

        # 初始目标队列
        if not self._queue and self._target is None:
            if self._evac_mode:
                # ★ 2026-11-28 真机缺陷 5：撤离期绝不回填搜刮队列（否则 exit 被
                #   `_skip_target` 丢弃后，下一拍又见到 loot_targets → 回到搜刮死循环）。
                #   这里永远把 exit 重新挂上，不调 `_parse_targets()`。
                self._target = {"id": "exit", "kind": "node", "xy": None}
                self._target_spec = "exit"
                self._need_goal = True
            else:
                self._queue = self._parse_targets()
                self._next_target()

        if self._target is None:
            self.request_evac("no_target")
            self._next_target()

        if self.phase == "idle":
            self.phase = NAV_OPEN

        # 地图关着时先更新道具槽语义（武器可能在 1~4 任意一格）。
        if not self._map_open:
            self._read_inventory(ctx, now)
            # 地图关着才点右键：全览覆盖层会吞鼠标；稳定走路窗口来自上一段 NAV_WALK。
            self._maybe_refresh_run(ctx, now, act, ready)
        # ★ 写在 if 外：全览开着也要看威胁（怪会追打），命中则先关图再迎战。
        #   ⚠️ 撤离出楼/室外返程/Submit 等待期不打断：这里丢相位会把撤离进度清零。
        if self.phase not in _EXIT_PHASES and \
                self._maybe_fight(ctx, now, act, ready, percept):
            # ★ 2026-12-07 b35：开图 NAV_WALK 遇怪 → 先松持续按住的 WASD 再迎战。
            self._release_nav_hold(ctx)
            return True, None

        # ---------------------------------------------------------- NAV_OPEN
        if self.phase == NAV_OPEN:
            if self._map_open:
                # ★ 2026-12-05 idv_b14_mapview_alignment（A · D006 可回退）：
                #   地图开着但上一拍被判非全览 → 先关图，下一拍走 `_open_map`
                #   的既有「点全览 + 钉位复核」流程，确认全览后再导航。
                if self.locate_require_fullview and self._need_fullview:
                    if not self._close_map(ctx, act):
                        return True, None
                    self._map_open = False
                    return True, None
                self.phase = NAV_WALK
                self._need_goal = True
            else:
                # ★ 2026-12-03 fix_210532 批次2（D006：indoor_entry_advance_enabled=False
                #   即整段跳过）：真正经 EntryNode 门交互刚进楼（绿0 黑厅）时，先 W 1.15s
                #   出迷雾再右转 +90° 面东，之后才开图；单局只做一次，防中途接管误走。
                if (self.indoor_entry_advance_enabled
                        and not self._indoor_entry_advance_done
                        and bool(getattr(ctx, "entry_just_finished", False))):
                    self._indoor_entry_advance_done = True
                    try:
                        ctx.entry_just_finished = False
                    except Exception:                # noqa: BLE001
                        pass
                    if self.indoor_entry_forward_sec > 0:
                        act(ctx, "全局路线：进楼绿0前出迷雾 %.2fs"
                            % self.indoor_entry_forward_sec,
                            ready.get("motion", False), _hold_keys, ctx, ["w"],
                            self.indoor_entry_forward_sec)
                    if abs(self.indoor_entry_turn_deg) >= 1.0:
                        act(ctx, "全局路线：进楼绿0预转朝向 %+.0f°"
                            % self.indoor_entry_turn_deg,
                            ready.get("motion", False), _motion(ctx).turn_deg,
                            self.indoor_entry_turn_deg)
                        self.mark_camera_turned("indoor_entry_preturn")
                    self._grab_frame(ctx)
                    if self.log:
                        self.log("[GlobalRoute] 进楼绿0预走 %.2fs + 预转 %+.0f° 完成 → 下拍开图"
                                 % (self.indoor_entry_forward_sec,
                                    self.indoor_entry_turn_deg))
                    return True, None
                if self._open_map(ctx, act, ready):
                    self.phase = NAV_OPEN_WAIT
                    # ★ 2026-12-13 P0：真正开图成功 ⇒ 开图失败连续计数作废。
                    self._open_map_fail_streak = 0
                else:
                    self.fail_counts["locate"] += 1
                    # ★ 2026-12-13 P0：带上 ctx/act/ready，`open_map_failed` 才能走
                    #   专用恢复链（清 UI / 换开图方式 / 降级盲走）。其它 reason 不传，
                    #   行为逐字节不变。
                    self._after_locate_failure(now, "open_map_failed",
                                               ctx=ctx, act=act, ready=ready)
                return True, None

        if self.phase == NAV_OPEN_WAIT:
            # open_map 的闭环内部已经等过闸，这里只需确认一帧
            data = self._read_location(ctx)
            if data.get("found"):
                # ★ 2026-12-05 idv_b14_mapview_alignment（A）：全览确认成功才清闸。
                self._need_fullview = False
                self._fullview_switch_retries = 0
                if (self.pc_exit_return_enabled and self.exit_prep_safebox_enabled
                        and self._evac_mode
                        and not (data.get("player") or {}).get("center")):
                    frame = _ctx_frame(ctx)
                    if self.is_in_prep_room(
                            self._read_outdoor_map_frame(frame),
                            self._read_panel(frame)):
                        if self.log:
                            self.log("[GlobalRoute] 开图复核：地图已开、无「导航至出口」且无玩家圆点"
                                     " → 确认已在准备房间（关图交「封缄柜」交互）")
                        self._close_map(ctx, act)
                        self._grab_frame(ctx)
                        self._begin_exit_submit_wait(
                            ctx, now, prep_room_confirmed=True)
                        return True, None
                # ★ 2026-11-30 120625.log：read_location 只认 UI 闸 + 玩家盘，
                #   会放行「全览覆盖层开着但底图未刷新」的空图。此处补纹理二次闸，
                #   命中则关图 → 下一拍重新开图/点全览，避免直接进 NAV_WALK 空转。
                if (self.fullview_refresh_guard_enabled
                        and (data.get("player") or {}).get("center")):
                    empty, stats = self._fullview_is_empty(ctx)
                    if empty and self._handle_fullview_empty(ctx, act, now, stats):
                        return True, None
                # ★ 2026-11-30 原生「导航至出口」：撤离期开图检出按钮 → 点击 → 关图 →
                #   跟雷达箭头/眼睛伺服走到门口（游戏自算碰撞-free 路径，绕开中央家具口袋）。
                #   单局只试一次；超时/信号丢失回退 A*（Fix A 保底）。D006: evac_native_nav_enabled。
                if (self._evac_mode and self.evac_native_nav_enabled
                        and self.pc_exit_return_enabled
                        and not self._evac_native_tried):
                    p = self._percept(ctx, percept)
                    nb = self._safe_get(p, "nav_button", {}) or {}
                    if nb.get("found") and nb.get("click"):
                        self._evac_native_tried = True
                        cx, cy = nb["click"]
                        ok = act(ctx, "全局路线：点「导航至出口」按钮",
                                 ready.get("nav_map", False),
                                 ctx.inp.tap, cx, cy, hold_ms=70, human=False)
                        self._close_map(ctx, act)
                        self._grab_frame(ctx)
                        self._begin_evac_native(now)
                        if self.log:
                            self.log("[GlobalRoute] 撤离原生导航：点「导航至出口」"
                                     "(%s,%s) ok=%s → 关图跟雷达指引 EVAC_NATIVE"
                                     % (cx, cy, ok))
                        self._save_live_snap(ctx, "evac_native_click", now, force=True)
                        return True, None
                self._map_open = True
                self.phase = NAV_WALK
                self._need_goal = True
            else:
                # ★ 2026-12-05 idv_b14_mapview_alignment（A · D006 可回退）：
                #   开图复核仍是 myloc/钉位 ⇒ 不喂 MapAlign，关图重走开图+点全览；
                #   有界重试（沿用 fullview_guard_max_retries），超限才计定位失败。
                _view = str(data.get("view") or "")
                if (self.locate_require_fullview
                        and _view in ("myloc", "myloc_pin")
                        and self._fullview_switch_retries
                        < self.fullview_guard_max_retries):
                    self._fullview_switch_retries += 1
                    self._need_fullview = True
                    if self._map_open and not self._close_map(ctx, act):
                        return True, None
                    self._map_open = False
                    self.phase = NAV_OPEN
                    return True, None
                self.fail_counts["locate"] += 1
                self._after_locate_failure(now, "read_location:%r" % (data,))
            return True, None

        # ---------------------------------------------------------- NAV_WALK
        if self.phase == NAV_WALK:
            # ★ 2026-12-07 b35 P0-1（D006 可回退）：两个行走相位里允许上一拍把 WASD
            #   「持续按住」穿过本拍的 `_locate`（消掉 0.26~0.34s/步的停走脉冲）；
            #   但凡本拍不再下发 WASD 的出口，都必须先 `_release_nav_hold()` 幂等松键。
            # ★ 2026-12-05 idv_b14_mapview_alignment（B · D006 可回退）：
            #   屏幕先验粗定位后，下一拍先关图→重开→切全览→重新 align，
            #   不让粗坐标继续长步走（复用既有 `_open_map` 全览点击/复核流程）。
            if self._force_reopen_next:
                self._release_nav_hold(ctx)
                self._force_reopen_next = False
                if self._map_open and not self._close_map(ctx, act):
                    self._last_nav_hold_sec = 0.0
                    return True, None
                self._map_open = False
                self.phase = NAV_OPEN
                self._need_goal = True
                self._last_nav_hold_sec = 0.0
                return True, None
            # ★ 2026-12-03 154123（D006 可回退）：开图左上角血量 <= 阈值 → 先关图按 E 回血再重开图。
            if self._maybe_heal_from_map(ctx, now, act, ready):
                self._release_nav_hold(ctx)
                self._last_nav_hold_sec = 0.0
                return True, None
            obs = self._locate(ctx)
            if not obs.get("ok"):
                # 定位失败：本拍不发 WASD（navigator 只会 hold_stop），先松持续键。
                self._release_nav_hold(ctx)
                # ★ 2026-12-05 idv_b14_mapview_alignment（A）：视图不是全览
                #   ⇒ 本拍不定位、不走路、不算定位失败；关图后下一拍按既有
                #   NAV_OPEN → `_open_map`（点全览并复核）重新进入全览。
                if (self.locate_require_fullview
                        and str(obs.get("reason")) == "view_not_fullview"):
                    # ★ 2026-12-07 b34（D006 可回退）：`view=unknown` 有界重试，
                    #   防全览纹理一直读不出时在「关图→重开图」无限循环烧时间。
                    #   1..N 次只关图重开、不记定位失败；第 N+1 次起关图 +
                    #   计 1 次定位失败（连续 3 次交 FALLBACK_COOLDOWN）。
                    #   `myloc/myloc_pin` 或 N<=0 保持旧无限重开（逐字节旧行为）。
                    _view = str(obs.get("view") or "")
                    if (_view == "unknown"
                            and self.fullview_unknown_max_retries > 0):
                        self._fullview_unknown_retries += 1
                        if (self._fullview_unknown_retries
                                > self.fullview_unknown_max_retries):
                            if self._map_open:
                                self._close_map(ctx, act)
                            self._map_open = False
                            self.phase = NAV_OPEN
                            self._last_nav_hold_sec = 0.0
                            self.fail_counts["locate"] += 1
                            self._after_locate_failure(
                                now, "view_unknown_loop",
                                ctx=ctx, act=act, ready=ready)
                            return True, None
                    if self._map_open and not self._close_map(ctx, act):
                        self._last_nav_hold_sec = 0.0
                        return True, None
                    self._map_open = False
                    self.phase = NAV_OPEN
                    self._last_nav_hold_sec = 0.0
                    return True, None
                self._navigator_step(obs)
                self.fail_counts["locate"] += 1
                self._after_locate_failure(
                    now,
                    "align:%s score=%.3f player=%s"
                    % (obs.get("reason"), float(obs.get("score") or 0.0),
                       obs.get("player_screen")))
                return True, None
            self.fail_counts["locate"] = 0
            # ★ 2026-12-04 Step6 P0：定位成功 ⇒ 连续定位失败脱盲计数清零。
            self._locate_cooldown_streak = 0
            self._last_obs = obs
            self._observe_motion(ctx, obs, now)
            # ★ 2026-12-07 b36 P0-2（D006 可回退）：图上紫箱贴脸 Q 空扫未见箱（如隔屏风）→
            #   重开全览定位后立即点击地图紫箱图标 + 低头跟蓝脚印绕障碍，不再原地空扫 3 轮。
            if (self._chest_q_fail_native_pending
                    and self.chest_q_fail_native_nav_enabled
                    and self._is_map_chest_target()):
                self._chest_q_fail_native_pending = False
                self._release_nav_hold(ctx)
                _q_tid = str((self._target or {}).get("id", ""))
                if (_q_tid not in self._chest_native_tried
                        and self._begin_chest_native(
                            ctx, now, obs, act, ready, reason="q_empty")):
                    return True, None
            # ★ 2026-11-25 真机：雕像目标跑了 178s 还没到，整局被一个目标拖死。
            #   单目标超时后跳下一个（0=关闭，D006）；不把“方向反了/门卡住”无限放大。
            # 绿3.5 航点即便全局 target_timeout_sec=0 也必须自带硬超时防困。
            _green35_timeout = bool(self._green35_active
                                    and self.green35_stuck_sec > 0)
            if ((self.target_timeout_sec > 0 or _green35_timeout)
                    and not self._evac_mode):
                if self._target_t0 <= 0:
                    self._target_t0 = now
                    # ★ b31 P0-1：本目标刚开始计时 ⇒ 迎战顺延累计清零。
                    self._target_fight_paused_sec = 0.0
                elif now - self._target_t0 >= self._target_timeout_sec():
                    self._release_nav_hold(ctx)
                    self._last_nav_hold_sec = 0.0
                    return self._skip_target(now, "target_timeout", ctx=ctx,
                                             act=act, ready=ready,
                                             percept=percept)
            # 室内长期走路 → 补右键切奔跑（run6 用户实况）。动作在门相位之外做。
            if self._maybe_refresh_run(ctx, now, act, ready):
                self._release_nav_hold(ctx)
                self._last_nav_hold_sec = 0.0
                return True, None

            # ★ 2026-11-25/11-29：全览首帧 + 开图行进期每隔 chest_scan_interval_sec 重扫紫箱，
            #   确保点亮迷雾瞬间及时截获紫箱（D006：chest_scan_interval_sec=0.0 仅首帧扫一次）。
            need_chest_scan = (
                not self._intercept_done
                or (self.chest_scan_interval_sec > 0
                    and (now - float(getattr(self, "_chest_scan_at", 0.0) or 0.0))
                    >= self.chest_scan_interval_sec)
            )
            if (self.map_chest_intercept and self._map_open
                    and not self._evac_mode and need_chest_scan):
                on_statue = ((self._target or {}).get("id") == "statue"
                             or (self._target or {}).get("kind") == "statue")
                self._intercept_chests(
                    ctx, switch=(not self._muse_pending and not on_statue))
                self._intercept_done = True
                self._chest_scan_at = now
            if self._need_goal:
                if not self._set_goal(obs):
                    self._release_nav_hold(ctx)
                    self._last_nav_hold_sec = 0.0
                    return self._target_failed(now, "plan", ctx=ctx, act=act,
                                               ready=ready, percept=percept)
                self._need_goal = False
                # ★★ 2026-12-06（b25 · D006）：`set_goal` 首拍只建计划、可能返回
                #   `keys=[]`（标定/等地图稳定）。在真正迈出第 1 步 WASD 前，卡死看门狗
                #   不得判「位置未变」弃锚点（15:54 局零步即弃锚点的根因）。
                #   置位必须在这里（不能在 `_set_goal()` 内部），否则直调
                #   `_set_goal()+_maybe_replan_stuck()` 的既有单测会被误拦。
                self._stuck_awaiting_first_step = True
                # ★ 143153 B1：目标切换首拍先做右转预转向（本拍不 step）。
                if self._maybe_pre_turn(ctx, now, act, ready, obs):
                    self._release_nav_hold(ctx)
                    self._last_nav_hold_sec = 0.0
                    return True, None

            # ★ 主动开门：门在路线前方 / 连续两拍被门挡住时，先把「关图按 F」
            #   当成导航前置条件；不能等 navigator 报 failed（run5 就是被门顶住
            #   却一直报 navigating，永远走不到旧的 DOOR_CHECK）。
            # ★ 绿3.5 内房没有可交互门：子路线期间一律禁掉「关图按 F」，只走航点。
            if (self.door_scan_enabled and not self._green35_active
                    and self._maybe_begin_door(ctx, act, obs, now)):
                # 动作已转交开门/扫视，本拍按键时长不可再计入移动速度。
                self._release_nav_hold(ctx)
                self._last_nav_hold_sec = 0.0
                return True, None

            # ★ 2026-12-05 idv_b14_mapview_alignment（C · D006 可回退）：
            #   同一路点连续两拍「位移≥8px 但到该路点距离不降」且已贴到 ≤16px
            #   ⇒ 先前进一个路点（不动 A*、不注入阻塞圆）；仍无进展再走原脱困链。
            self._maybe_advance_waypoint(now, obs)
            # 门相位优先；没有门可开但盘心仍卡住，才做后退/侧移重规划。
            stuck_res = self._maybe_replan_stuck(ctx, now, obs, act, ready,
                                                percept=percept)
            if isinstance(stuck_res, tuple):
                self._release_nav_hold(ctx)
                self._last_nav_hold_sec = 0.0
                return stuck_res
            if stuck_res:
                self._release_nav_hold(ctx)
                self._last_nav_hold_sec = 0.0
                return True, None

            res = self._navigator_step(obs)
            status = (res or {}).get("status")
            if status == "arrived":
                self._release_nav_hold(ctx)
                self._phase_after_arrival(ctx, act, ready, percept)
                return True, None
            if status == "failed":
                self._release_nav_hold(ctx)
                self.fail_counts["walk"] += 1
                # 室内门卡死：靠近门节点 → 关图检查门，交 Loot 开门
                if (not self._green35_active and self._near_door(obs)
                        and self._door_cooldown(now)):
                    self._door_target = self._target
                    self._door_checked_at = now
                    self._close_map(ctx, act)
                    self.phase = DOOR_CHECK
                    return True, None
                return self._target_failed(now, res.get("reason") or "walk",
                                           ctx=ctx, act=act, ready=ready,
                                           percept=percept)

            keys = list((res or {}).get("keys") or [])
            if not keys:
                # 标定/等地图稳定等 hold_stop 拍：不持键，先松掉上一拍持续键。
                self._release_nav_hold(ctx)
                return True, None
            self.fail_counts["walk"] = 0
            # ★ 2026-11-29：近距自适应步长（标定拍保持完整 step_sec）。
            dur = self._adaptive_step_sec(res)
            # ★ 2026-12-05 idv_b16_probe_approx（① · D006 可回退）：
            #   标定探针压到 calib_probe_sec（默认 0.60s），不再吃满 step_sec。
            dur = cap_calib_probe_sec(
                dur, (res or {}).get("reason"), self.calib_probe_sec)
            # ★ 2026-12-05 idv_b14_mapview_alignment（B）：粗定位兜底后的
            #   本拍/下一拍实际按键时长上限（不是只改计划）。
            dur = self._apply_approx_step_cap(dur)
            wp_no, wp_total, dist_goal = self._nav_step_meta()
            # ★ 2026-12-07 b35 P0-1（D006 可回退）：室内行进间持续按住。
            #   只在「正常 moving + 非粗定位 + 无粗定位短步配额 + 距终点 > 42px +
            #   终局 goal 仍在」时启用；否则退回旧精确停走脉冲（先松再走）。
            use_continuous = bool(
                self.nav_walk_continuous_enabled
                and self.nav_walk_continuous_slice_sec > 0
                and status == "moving"
                and not obs_is_approx(obs)
                and int(getattr(self, "_approx_step_cap_ticks", 0)) <= 0
                and math.isfinite(dist_goal)
                and dist_goal > self.nav_walk_continuous_near_goal_px
                and getattr(getattr(self, "_navigator", None),
                            "goal_xy", None) is not None)
            if use_continuous:
                # ★ 2026-12-08 b38（D006 可回退）：纯单键、距终点仍远时视为直道，
                #   把持续切片从 0.22s 放宽到 0.30s；换向/近终点仍用 0.22s 保精度。
                _slice = float(self.nav_walk_continuous_slice_sec)
                _straight = float(self.nav_walk_continuous_straight_slice_sec)
                if (_straight > 0.0
                        and len(keys) == 1
                        and str(keys[0]).lower() in ("w", "a", "d")
                        and math.isfinite(dist_goal)
                        and dist_goal > max(120.0,
                                            self.nav_walk_continuous_near_goal_px * 2.0)):
                    _slice = max(_slice, _straight)
                dur = min(float(dur), _slice)
            else:
                self._release_nav_hold(ctx)
            label = ("全局路线：WASD %s %.2fs @(%.0f,%.0f) wp=%d/%d dist=%.0fpx"
                     % ("+".join(keys), dur, float(obs["x"]), float(obs["y"]),
                        wp_no, wp_total, dist_goal))
            if use_continuous:
                label += "（持续）"
            ok, held = self._call_hold_keys(
                act, ctx, label, ready.get("motion", False), keys, dur,
                continuous=use_continuous)
            if not ok:
                self._release_nav_hold(ctx)
                return True, None
            # ★ 2026-12-04 Step6 提速①：记录本拍真实按键时长，供下一拍 `_observe_motion`
            #   用「位移/按键时长」算速（D006 回退时无人读取，保持旧墙钟口径）。
            self._last_nav_hold_sec = float(dur)
            self._last_nav_step_at = float(now)
            # ★ b25（D006）：真正发出一次 WASD 步进 ⇒ 卡死看门狗恢复正常计时。
            self._stuck_awaiting_first_step = False
            if held:
                self._nav_holding = True
                self._nav_held_keys = tuple(keys)
                self._nav_hold_last_t = float(now)
            else:
                self._nav_holding = False
                self._nav_held_keys = ()
                self._nav_hold_last_t = 0.0
            return True, None

        # --------------------------------------------------------- NAV_CLOSE
        if self.phase == NAV_CLOSE:
            if self._evac_mode:
                if not self.pc_exit_return_enabled:
                    # D006 回退：逐字节保留旧版移动端交接（MapNav / Extract）。
                    # 到 exit：地图先别关，读到「导航至出口」才交给 MapNav
                    p = self._percept(ctx, percept)
                    nb = self._safe_get(p, "nav_button", {}) or {}
                    if nb.get("found"):
                        self._evac_handoff_ready = True
                        self.phase = EVAC_HANDOFF
                        return True, "MapNav"
                    self._close_map(ctx, act)
                    self.phase = EVAC_HANDOFF
                    return True, None
                # ★ PC 真机流程：先关图，再面向出口大门按 F 出楼（不点移动端雷达）。
                self._close_map(ctx, act)
                try:
                    grab = getattr(ctx, "grab", None)
                    if callable(grab):
                        grab()
                except Exception:                    # noqa: BLE001
                    pass
                self._begin_exit_door(now)
                self.phase = EXIT_DOOR
                self._save_live_snap(ctx, "exit_door", now, force=True)
                if self.log:
                    self.log("[GlobalRoute] 撤离到达 exit → 关图 → EXIT_DOOR（准备按 F 出楼）")
                return True, None
            if self.map_chest_intercept and not self._intercept_done:
                # 雕像交互优先：这拍先不切目标，紫箱排队；等缪斯盒拿完再走。
                self._intercept_chests(ctx, switch=not self._muse_pending)
                self._intercept_done = True
                return True, None
            ok = self._close_map(ctx, act)
            if not ok:
                self.fail_counts["close_map"] += 1
                if self.fail_counts["close_map"] >= self.max_target_retries:
                    return self._target_failed(now, "close_map", ctx=ctx, act=act,
                                               ready=ready, percept=percept)
                return True, None
            # ★ 2026-11-25：绿4雕像 / 缪斯盒。关图后抓一帧局内画面，
            #   直接 `interact_statue`（F → 等外圈一圈），不交给 Q/Loot。
            if self._muse_pending:
                self._muse_pending = False
                try:
                    grab = getattr(ctx, "grab", None)
                    if callable(grab):
                        grab()
                except Exception:                    # noqa: BLE001
                    pass
                bag_before = None
                try:
                    from core import statue
                    # ★ 2026-11-30 agent-6（改动C · D006）：按 F 前后各抓一帧诊断
                    #   （force 绕 10s 节流，受 live_snap_enabled/max_files 双闸）。
                    #   statue_f_diag_enabled=False → 不传 cb，行为逐字节等同现状。
                    _snap_cb = None
                    if self.statue_f_diag_enabled:
                        _snap_cb = lambda tag: self._save_live_snap(
                            ctx, tag, force=True)
                    # ★ 184617：按 F 前记背包价值基线（外圈没捕获时用增量兜底判解锁）。
                    bag_before = self._read_bag_value(
                        ctx, percept, allow_perceive=False)
                    muse_ok = statue.interact_statue(
                        ctx, act, log=self.log, snap_cb=_snap_cb)
                except Exception as e:               # noqa: BLE001
                    muse_ok = False
                    if self.log:
                        self.log("[GlobalRoute] 雕像交互异常：%r" % (e,))
                # ★ 184617：外圈未捕获 + 背包价值增量 ≥ 阈值 → 确认缪斯盒已解锁。
                #   D006 回退：statue_bag_delta_confirm_enabled=False = 仅看外圈（旧行为）。
                if not muse_ok and self.statue_bag_delta_confirm_enabled:
                    bag_after = self._read_bag_value(
                        ctx, None, allow_perceive=True)
                    base = bag_before if bag_before is not None else 0
                    if (bag_after is not None
                            and (bag_after - base) >= self.statue_bag_delta_min):
                        muse_ok = True
                        try:
                            ctx.backpack_peak = max(base, bag_after)
                        except Exception:            # noqa: BLE001
                            pass
                        if self.log:
                            self.log("[GlobalRoute] 雕像外圈未捕获但背包价值"
                                     " +%d（%d→%d）→ 确认缪斯盒已解锁"
                                     % (bag_after - base, base, bag_after))
                # ★ 2026-11-28 缺陷 3：雕像交互要面向雕像，镜头会转 → 作废旧 WASD 向量。
                self.mark_camera_turned("statue")
                if muse_ok:
                    if self.log:
                        self.log("[GlobalRoute] 缪斯盒：雕像解锁完成 → 继续紫箱")
                    self._complete_target(now)
                else:
                    self._target_failed(now, "muse", ctx=ctx, act=act,
                                        ready=ready, percept=percept)
                return True, None
            if self.q_scan_enabled:
                # 关图后必须重抓一帧：Q 扫描/体力弧都要看**局内画面**，
                # 不能拿残留的地图帧（地图覆盖层里没有角色旁的体力弧）。
                try:
                    grab = getattr(ctx, "grab", None)
                    if callable(grab):
                        grab()
                except Exception:                    # noqa: BLE001
                    pass
                self._read_stamina(ctx, "q_begin")
                self._q_begin(now)
                self.phase = Q_TRIGGER
            else:
                self._complete_target(now)
            return True, None

        # ------------------------------------------------- 紫箱原生导航 / PC 出口返程
        if self.phase == CHEST_NATIVE:
            return self._tick_chest_native(ctx, now, act, ready, percept)
        if self.phase == EVAC_NATIVE:
            return self._tick_evac_native(ctx, now, act, ready, percept)
        if self.phase == EXIT_DOOR:
            return self._tick_exit_door(ctx, now, act, ready, percept)
        if self.phase == EXIT_OUTDOOR_CONFIRM:
            return self._tick_exit_outdoor_confirm(ctx, now, act, ready, percept)
        if self.phase == EXIT_OUTDOOR_WALK:
            return self._tick_exit_outdoor_walk(ctx, now, act, ready, percept)
        if self.phase == EXIT_SUBMIT_WAIT:
            return self._tick_exit_submit_wait(ctx, now, act, ready, percept)

        # --------------------------------------------------------- EVAC_HANDOFF
        if self.phase == EVAC_HANDOFF:
            # ★ 2026-11-29 真机死循环（Explore→Extract→MapNav(0.183)→Explore 16 轮）：
            #   已确认「在室外且无导航按钮」时不再返回 Extract，只保底查 Submit/Settle，
            #   否则前功尽弃。D006：_exit_submit_stuck_done 只有新复核链才会置 True，
            #   旧版交接路径完全不变（仍返回 Extract）。
            if self._exit_submit_stuck_done:
                submit, settle, _door = self._exit_prompts(ctx, percept)
                if submit.get("found"):
                    return True, "Submit"
                if settle.get("found"):
                    return True, "Settle"
                if (self.exit_safebox_loot_keep_trying_enabled
                        and self._prep_room_confirmed
                        and self._prep_has_loot(ctx, percept)):
                    gap = max(0.5, float(self.exit_safebox_loot_rearm_sec or 10.0))
                    if self._safebox_loot_rearm_t <= 0.0:
                        self._safebox_loot_rearm_t = float(now)
                    elif (now - self._safebox_loot_rearm_t) >= gap:
                        self._safebox_loot_cycle = int(
                            getattr(self, "_safebox_loot_cycle", 0)) + 1
                        dirs = (["s"], ["a"], ["d"], ["w", "a"], ["w", "d"])
                        keys = dirs[(self._safebox_loot_cycle - 1) % len(dirs)]
                        rd = dict(ready or {})
                        act(ctx, "全局路线：准备房有产出重寻封缄柜(%s)"
                            % "+".join(keys),
                            bool(rd.get("motion", False)),
                            _hold_keys, ctx, keys, 0.65)
                        self._exit_submit_stuck_done = False
                        self._exit_submit_rechecks = 0
                        self._safebox_loot_rearm_t = float(now)
                        self._begin_exit_submit_wait(
                            ctx, now, prep_room_confirmed=True)
                        if self.log:
                            self.log("[GlobalRoute] 准备房仍有产出(cycle=%d) "
                                     "→ 移步(%s)重寻封缄柜"
                                     % (self._safebox_loot_cycle, "+".join(keys)))
                return True, None
            if self._evac_handoff_ready:
                # 已把 MapNav 交出去；若 Explore 又回到这里，直接退 Extract
                return True, "Extract"
            if not self._map_open:
                return True, "Extract"
            return True, "Extract"

        # ----------------------------------------------------------- Q 扫描
        if self.phase in (Q_START, Q_TRIGGER, Q_WAIT, Q_AIM, Q_APPROACH,
                          Q_SWEEP, Q_LOOT, Q_DONE):
            return self._tick_q(ctx, now, act, ready, percept)

        # ----------------------------------------------------------- DOOR_OPEN
        # P4 自己闭环：关图 → 朝门短步逼近 → 读「室内门·未开」气泡 → 按 F →
        # 等门动画 → 重开全览，继续原目标（不把控制权交给 Loot，避免丢目标）。
        if self.phase == DOOR_OPEN:
            return self._tick_door_open(ctx, now, act, ready, percept)

        # ---------------------------------------------------- STUCK_3D_ESCAPE
        # ★ 201209 三层避障（Batch 3A）：关图 → 调视角 → 3D 地板/障碍物扇区打分
        #   → 光流验证步进，脱困后重开图继续原目标。
        if self.phase == STUCK_3D_ESCAPE:
            return self._tick_stuck_3d_escape(ctx, now, act, ready, percept)

        # --------------------------------------------------------- DOOR_CHECK
        if self.phase == DOOR_CHECK:
            p = self._percept(ctx, percept)
            door = self._safe_get(p, "door", {}) or {}
            if door.get("kind") == "indoor_shut" or door.get("present"):
                self.phase = NAV_OPEN
                self._target = self._door_target or self._target
                self._need_goal = True
                return True, "Loot"
            self.phase = NAV_OPEN
            self._need_goal = True
            return True, None

        return False, None

    # --------------------------------------------------------------- 内部：导航
    def _read_location(self, ctx):
        frame = _ctx_frame(ctx)
        try:
            data = self.map_reader.read_location(frame)
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] read_location 异常：%r" % (e,))
            return {"found": False, "view": None, "player": None}
        # 只接受 fullview：myloc/未知视图不能喂给 MapAlign（否则会拿钉位假坐标
        # 直接进 A*，表现为“定位成功但每走一步都失败”）。
        data = data or {}
        view = data.get("view")
        if view not in (None, "fullview"):
            return {"found": False, "view": view, "player": None}
        # `MapReader.view()` 在“我的位置”缩小态会把小号玩家标记误判 fullview
        # （03_tap_mylocation.png 实锤：玩家钉在 (1086,539)、area=87）。
        # 这里用钉位 + 小面积做第二道闸，宁可本次不定位也不能拿假坐标去走。
        if self._looks_like_view_pin(data):
            return {"found": False, "view": "myloc_pin", "player": None}
        return data

    def _looks_like_view_pin(self, data):
        """钉位 (1086,539) 上的小号标记几乎只出现在「我的位置」缩放态。"""
        try:
            center = (data.get("player") or {}).get("center")
            area = float((data.get("player") or {}).get("area") or 0.0)
            if not center:
                return False
            return bool((abs(float(center[0]) - 1086.0) <= 10.0
                         and abs(float(center[1]) - 539.0) <= 10.0
                         and area <= 600.0))
        except Exception:                            # noqa: BLE001
            return False

    def _fullview_texture_stats(self, ctx):
        """只读统计全览帧的楼层纹理量；无法统计时返回 None（放行旧行为）。

        120625.log 空图帧：rooms=0 / room_sum=0 / floor_ratio≈0.003；
        003807.log 正常帧：rooms=5–7 / room_sum≈32k–41k / floor_ratio≈0.06–0.08。
        缺 rooms()/mask() 的离线桩一律放行，避免破坏 D006 关闭路径。
        """
        if not self.fullview_refresh_guard_enabled:
            return None
        frame = _ctx_frame(ctx)
        if frame is None:
            return None
        try:
            rooms = self.map_reader.rooms(frame)
            mask = self.map_reader.mask(frame)
            room_sum = 0.0
            for r in (rooms or []):
                try:
                    room_sum += float(r.get("area") or 0.0)
                except Exception:                    # noqa: BLE001
                    pass
            total = float(getattr(mask, "size", 0) or 0.0)
            if total <= 0:
                return None
            floor_ratio = float(mask.sum()) / total
            return {"room_sum": room_sum, "floor_ratio": floor_ratio}
        except Exception:                            # noqa: BLE001
            return None

    def _fullview_is_empty(self, ctx):
        stats = self._fullview_texture_stats(ctx)
        if not stats:
            return False, stats
        # ★ 2026-12-03 fix_210532 批次2：绿0 刚进楼首开图，大厅雾未揭干净会让
        #   room_sum/floor_ratio 双双偏低 → 误判空图反复关图重开（约 9s 空转）。
        #   仅「本局刚做进楼预走预转 + 尚未走任何目标」时按更低的初始地板比豁免；
        #   D006：fullview_initial_min_floor_ratio=0 关闭本豁免。
        if (self._indoor_entry_advance_done
                and not self._visited
                and self.fullview_initial_min_floor_ratio > 0
                and stats["floor_ratio"] >= self.fullview_initial_min_floor_ratio):
            return False, stats
        return bool(stats["room_sum"] < self.fullview_min_room_sum
                    and stats["floor_ratio"] < self.fullview_min_floor_ratio), stats

    def _handle_fullview_empty(self, ctx, act, now, stats):
        """空图命中：抓一帧诊断，关图并让下一拍 NAV_OPEN 重开刷新（D006）。"""
        if self._fullview_refresh_retries >= self.fullview_guard_max_retries:
            if self.log:
                self.log("[GlobalRoute] 全览空图仍持续（room_sum=%.0f floor=%.4f）"
                         " → 已达重开上限 %d，按旧行为继续导航"
                         % (stats.get("room_sum", 0.0),
                            stats.get("floor_ratio", 0.0),
                            self.fullview_guard_max_retries))
            return False
        self._fullview_refresh_retries += 1
        self._save_live_snap(ctx, "fullview_empty", now, force=True)
        if self.log:
            self.log("[GlobalRoute] 全览空图（room_sum=%.0f floor=%.4f）"
                     " → 关图重开刷新 %d/%d"
                     % (stats.get("room_sum", 0.0),
                        stats.get("floor_ratio", 0.0),
                        self._fullview_refresh_retries,
                        self.fullview_guard_max_retries))
        self._close_map(ctx, act)
        self._map_open = False
        self._needs_reopen = True
        self.phase = NAV_OPEN
        self._need_goal = True
        return True

    def _screen_to_canvas_offset(self):
        """全览固定不滚：入口节点的「屏幕标记 → 地图画布」平移量可复用。"""
        if self._screen_offset is not None:
            return self._screen_offset
        try:
            node = self.graph.get_node("route_start")
            source = node.get("source_xy")
            canvas = node.get("xy")
            if source and canvas:
                self._screen_offset = (float(canvas[0]) - float(source[0]),
                                       float(canvas[1]) - float(source[1]))
                return self._screen_offset
        except Exception:
            pass
        return None

    def _screen_prior(self, frame, data=None):
        """用当前帧的玩家屏幕坐标直接换算画布先验，比单纯模板峰更早局鲁棒。

        `data` 可选：A 闸已在 `_frame_view_state` 里读过同一帧时直接复用，
        避免每拍对全览金盘做两次识别（旧调用不传 = 原行为）。
        """
        if not self.locate_prior_enabled:
            return None
        offset = self._screen_to_canvas_offset()
        if offset is None:
            return None
        try:
            reader = self.map_reader
            if data is None:
                read = getattr(reader, "read_location", None) or getattr(reader, "read", None)
                data = read(frame) if read else None
            if not isinstance(data, dict) or not data.get("found"):
                return None
            if data.get("view") not in (None, "fullview"):
                return None
            if self._looks_like_view_pin(data):
                return None
            center = (data.get("player") or {}).get("center")
            if not center:
                return None
            prior = (float(center[0]) + offset[0], float(center[1]) + offset[1])
            self._last_screen_prior = prior
            self._last_screen_prior_at = time.time()
            return prior
        except Exception:
            return None

    def _bootstrap_prior(self):
        """早局先验：入口玩家盘心（MapGraph.route_start），仅用于消解多峰歧义。"""
        if not self.locate_prior_enabled:
            return None
        try:
            node = self.graph.get_node("route_start")
            if node and node.get("xy"):
                return (float(node["xy"][0]), float(node["xy"][1]))
        except Exception:
            return None
        return None

    def _frame_view_state(self, ctx, obs=None):
        """本帧地图视图三态判定：`("fullview"|"myloc"|"unknown", area, data)`。

        ★ 2026-12-05 idv_b14_mapview_alignment：复用既有判据——
          · `MapReader.read_location` 的 `view`（内部走 `hud.MAP_PLAYER_BANDS`）；
          · 视图读不出时按玩家金盘面积带兜底：全览 60~340 / myloc 400~1400。
        钉位（1086,539 小面积）一律按 myloc（`view()` 假阳的既有第二道闸）。
        """
        frame = _ctx_frame(ctx)
        data = {}
        try:
            if frame is not None:
                read = (getattr(self.map_reader, "read_location", None)
                        or getattr(self.map_reader, "read", None))
                if callable(read):
                    data = read(frame) or {}
        except Exception:                            # noqa: BLE001
            data = {}
        area = 0.0
        try:
            area = float((data.get("player") or {}).get("area") or 0.0)
        except (TypeError, ValueError):
            area = 0.0
        if area <= 0.0 and obs:
            try:
                area = float(obs.get("player_area") or 0.0)
            except (TypeError, ValueError):
                area = 0.0
        if self._looks_like_view_pin(data):
            return "myloc", area, data
        view = str(data.get("view") or "")
        if view in ("fullview", "myloc"):
            return view, area, data
        # `view` 读不出（None）：按玩家面积带兜底；两条带都不落 → unknown（不许猜）。
        if 60.0 <= area <= 340.0:
            return "fullview", area, data
        if 400.0 <= area <= 1400.0:
            return "myloc", area, data
        return "unknown", area, data

    def _locate(self, ctx):
        # ★ 2026-12-05 idv_b14_mapview_alignment（A · D006 可回退）：
        #   20:12:01 快照实锤地图停在 myloc，旧代码仍把 myloc 盘心喂给 MapAlign +
        #   屏幕先验 → 粗坐标朝南带偏 37px。这里先判视图：非全览一律拒绝定位，
        #   不调 aligner、不用屏幕先验兜底、不扫门；由 NAV 相位切回全览后再继续。
        view = None
        gate_data = None
        if self.locate_require_fullview:
            view, area, gate_data = self._frame_view_state(ctx)
            if view != "fullview":
                self._need_fullview = True
                if self.log:
                    self.log("[GlobalRoute] 地图不在全览（view=%s area=%.0f）"
                             "→ 拒绝定位，先切全览" % (view, area))
                return {"ok": False, "reason": "view_not_fullview",
                        "view": view, "player_area": area}
        frame = _ctx_frame(ctx)
        screen_prior = self._screen_prior(frame, data=gate_data)
        if screen_prior is not None:
            self._prior_xy = screen_prior
        elif self._prior_xy is None:
            self._prior_xy = self._bootstrap_prior()
        try:
            obs = self.aligner.locate(
                frame, moving=True,
                prior_xy=self._prior_xy,
                prior_radius_px=self.locate_prior_radius_px)
            if self._needs_reopen and obs.get("ok"):
                obs["map_reopened"] = True
            if obs.get("ok"):
                self._screen_fallback_count = 0
                self._approx_prior_count = 0
                self._need_fullview = False
                # ★ 2026-12-07 b34（D006 可回退）：成功定位 ⇒ `view=unknown`
                #   有界重开计数断链清零（下一段全览读不出时才重新累计）。
                self._fullview_unknown_retries = 0
                if screen_prior is None:
                    self._prior_xy = (float(obs["x"]), float(obs["y"]))
                out = dict(obs or {"ok": False, "reason": "no_obs"})
                if self.locate_require_fullview:
                    out["map_view"] = "fullview"
                return out
            # ★ 早局黑雾：MapAlign 可能只报 low_score/prior_mismatch，但全览玩家盘心
            #   加固定平移量仍能给出 5~10px 粗定位。连续失配拿它保命，避免卡在门口
            #   反复开关图；一旦 MapAlign 恢复成功，立即回到精确坐标。
            fallback_prior = screen_prior
            if (fallback_prior is None and self._last_screen_prior is not None
                    and time.time() - self._last_screen_prior_at <= self.screen_prior_cache_sec):
                fallback_prior = self._last_screen_prior
            reason = str(obs.get("reason") or "")
            if (self.screen_prior_fallback_enabled and fallback_prior is not None
                    and reason in ("prior_mismatch", "low_score", "non_unique_peak")):
                self._screen_fallback_count += 1
                if self._screen_fallback_count <= self.screen_prior_fallback_max:
                    # ★ 2026-12-05 idv_b14_mapview_alignment（B · D006 可回退）：
                    #   粗定位只允许短步 + 下一拍强制重开全图重新 align；连续兜底
                    #   超过上限就停走交脱困（宁停不走，防再次长步带偏）。
                    if self.approx_prior_max_step_sec > 0:
                        self._approx_prior_count += 1
                        if (self._approx_prior_count
                                > self.approx_prior_max_consecutive):
                            if self.log:
                                self.log("[GlobalRoute] 屏幕先验连续兜底 %d 次"
                                         " > 上限 %d → 停走交脱困"
                                         % (self._approx_prior_count,
                                            self.approx_prior_max_consecutive))
                            return {"ok": False, "reason": "approx_prior_limit",
                                    "mode": "screen_prior", "approx": True,
                                    "consecutive": self._approx_prior_count}
                        self._approx_step_cap_ticks = 2
                        if self.approx_prior_reopen_next:
                            self._force_reopen_next = True
                    # 先验也被上一次错误定位带偏时，这里同步纠正，下一拍 MapAlign
                    # 就能在正确的盘心附近重新收峰，而不是连续 prior_mismatch。
                    self._prior_xy = fallback_prior
                    if self.log:
                        self.log("[GlobalRoute] MapAlign 失配（%s score=%.3f）→ "
                                 "用全览屏幕先验粗定位 %s，本拍继续走（%d/%d）"
                                 % (reason, float(obs.get("score") or 0.0),
                                    tuple(round(float(v), 1) for v in fallback_prior),
                                    self._screen_fallback_count,
                                    self.screen_prior_fallback_max))
                    out = {"ok": True, "x": float(fallback_prior[0]),
                           "y": float(fallback_prior[1]), "scale": 1.0,
                           "score": float(obs.get("score") or 0.0),
                           "reason": "screen_prior_fallback", "mode": "screen_prior",
                           "approx": True, "view_evidence": "screen_prior",
                           "player_screen": [float(fallback_prior[0] - self._screen_offset[0]),
                                             float(fallback_prior[1] - self._screen_offset[1])]
                           if self._screen_offset else None,
                           "prior_match": True, "failure_streak": 0}
                    if self.locate_require_fullview:
                        out["map_view"] = "fullview"
                    # ★ 2026-12-07 b34：粗定位成功同样断链清零 unknown 重开计数。
                    self._fullview_unknown_retries = 0
                    return out
                if self.log:
                    self.log("[GlobalRoute] 屏幕先验兜底已达上限 %d 次，仍交回退避"
                             % self.screen_prior_fallback_max)
            return dict(obs or {"ok": False, "reason": "no_obs"})
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] MapAlign 异常：%r" % (e,))
            return {"ok": False, "reason": "locate_exception"}

    def _set_goal(self, obs):
        target = self._target or {}
        spec = target.get("id") if target.get("kind") == "node" else target.get("xy")
        # ★ 2026-11-30 agent-6（改动C · D006）：绿4雕像精靠点从节点中心 N 平移到
        #   权威正确停位 R = N + statue_approach_offset（(-2.0,-3.3) → (347.5,76.9)）。
        #   仅 tid=="statue" 且 statue_approach_offset_enabled 时生效；False=完全沿用
        #   节点中心（旧行为）。不改 f1_nodes.json，只在此处对 goal 坐标做平移。
        if (str(target.get("id", "")) == "statue"
                and self.statue_approach_offset_enabled):
            nxy = None
            try:
                g = self.graph
                node = g.get_node("statue") if hasattr(g, "get_node") else None
                if isinstance(node, dict):
                    nxy = node.get("xy")
                if nxy is None and hasattr(g, "nodes_by_id"):
                    n2 = g.nodes_by_id.get("statue")
                    if isinstance(n2, dict):
                        nxy = n2.get("xy")
            except Exception:                              # noqa: BLE001
                nxy = None
            if nxy is None:
                nxy = target.get("xy")
            if nxy is not None:
                ox, oy = self.statue_approach_offset
                spec = (float(nxy[0]) + float(ox), float(nxy[1]) + float(oy))
        # ★ 2026-12-04 fix_140751（D006 可回退）：出口门中心对齐。
        #   红0 出口红毯正中 (285,560) 才是正对棕色大门的位置；旧 exit 节点偏东
        #   导致右侧墙角提前判到达。`_target["id"]` 仍是 "exit"（到达半径/收口不变）。
        if (str(target.get("id", "")) == "exit"
                and self.exit_door_center_align_enabled
                and self.exit_door_center_xy is not None):
            spec = (float(self.exit_door_center_xy[0]),
                    float(self.exit_door_center_xy[1]))
        self._target_spec = spec
        try:
            # ★ 2026-11-25：不要每个目标都把 EntryNode 的方向标定丢掉重解。
            #   walker 无向量时 set_goal 仍会自动进入 calibrating；有向量则直接用。
            # ★ 2026-11-27：门相位扫过 360° 会改变镜头朝向，旧 vec_w/vec_d 必须作废，
            #   否则“按 d 却向上走”，本局绿1 就是这样从 (309,509) 漂到 (309,453)。
            reset = bool(self._need_recalib)
            eff_r = self._goal_arrive_radius()
            # ★ 2026-11-29 真机缺陷 C②：卡死重规划注入的临时阻塞圆必须跨 set_goal 保留。
            #   一次性消费：成功/失败都不留脏标志。D006 回退：默认 False（旧清空行为）。
            preserve = bool(self._preserve_obstacles_next)
            self._preserve_obstacles_next = False
            try:
                res = self.navigator.set_goal(
                    (obs["x"], obs["y"]), spec, reset_vectors=reset,
                    goal_arrive_px=eff_r,
                    preserve_dynamic_blocked=preserve)
            except TypeError:
                # 兼容旧桩/mock：逐级降级到不带 goal_arrive_px / 不带关键字的形式。
                try:
                    res = self.navigator.set_goal(
                        (obs["x"], obs["y"]), spec, reset_vectors=reset,
                        goal_arrive_px=eff_r)
                except TypeError:
                    try:
                        res = self.navigator.set_goal(
                            (obs["x"], obs["y"]), spec, reset_vectors=reset)
                    except TypeError:
                        res = self.navigator.set_goal((obs["x"], obs["y"]), spec)
            if isinstance(res, dict) and not res.get("ok", True):
                self.fail_counts["plan"] += 1
                return False
            # ★ 201209 三层避障（Batch 3A · D006）：navigator 窄道障碍保护刚刚清空
            #   临时障碍圆（唯一通道被家具圆堵死）→ 标记，下次卡死第一拍直接升级
            #   STUCK_3D_ESCAPE（开图 A* 已不可能绕开），不再浪费 2 次旧盲退。
            if (self.stuck_3d_escape_enabled and self.stuck_3d_narrow_escalate
                    and getattr(self.navigator, "last_narrow_guard_cleared",
                                False)):
                self._narrow_guard_escalate = True
                if self.log:
                    self.log("[GlobalRoute] 窄道障碍保护清圆 → 标记下次卡死立即升级 "
                             "STUCK_3D_ESCAPE")
            self._need_recalib = False
            self._reset_stall()
            # ★ 2026-12-05 idv_b14_mapview_alignment（C）：新计划重新累计路点停滞拍，
            #   但保留本 goal 已用前进次数（每 goal 上限跨重规划仍生效）。
            self._wp_advance_idx = None
            self._wp_advance_stall = 0
            self._wp_advance_last_xy = None
            self._wp_advance_last_dist = None
            if self.log:
                nav = getattr(self, "navigator", None)
                walker = getattr(nav, "walker", None)
                wps = getattr(nav, "waypoints", None) or []
                self.log("[GlobalRoute] 目标 %s 起点=(%.1f,%.1f) 前两路点=%s "
                         "vec_w=%s vec_d=%s"
                         % (target.get("id"), float(obs["x"]), float(obs["y"]),
                            [tuple(round(float(v), 1) for v in p) for p in wps[:2]],
                            getattr(walker, "vec_w", None),
                            getattr(walker, "vec_d", None)))
            return True
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] set_goal 异常：%r" % (e,))
            self.fail_counts["plan"] += 1
            return False

    def _goal_arrive_radius(self):
        """按目标类型给本轮最终到达半径（px）。

        · 撤离 / exit 门 → `exit_arrive_px`（20，必须贴门才按 F）
        · 绿4雕像 `statue` → `statue_arrive_px`（8，精靠雕像才容易刷出 F 浮标；
          2026-11-30 agent-6 由 16 收紧到 8，配合 statue_approach_offset 平移到 R）
        · 紫箱巡检普通航点 → `purple_patrol_arrive_px`（22）
        · 绿3.5 门洞 `green35_gate`/`green35_exit` → `green35_gate_arrive_px`（14）
        · room_loop 普通路过房间锚点 → `goal_arrive_room_px`（45，宽松）
        · 其余精确目标（紫箱/wood/mixed 等）→ `goal_arrive_px`（24）
        D006 回退：config 里把对应键改回旧值/0 即恢复旧到达带。
        """
        target = self._target or {}
        tid = str(target.get("id", ""))
        if self._evac_mode or tid == "exit":
            # ★ 2026-12-04 fix_140751（D006 可回退）：出口对齐开启且半径 >0 时收紧到
            #   10px，防门两侧墙角（x=297..306）提前判到达；0.0/False 退回旧 20px。
            if self.exit_door_center_align_enabled \
                    and self.exit_door_center_arrive_px > 0:
                return self.exit_door_center_arrive_px
            return self.exit_arrive_px
        if tid == "statue" or target.get("kind") == "statue":
            return (self.statue_arrive_px
                    if self.statue_arrive_px > 0 else self.goal_arrive_px)
        # ★ 2026-12-03 批次1B：绿3.5 东墙门洞航点收紧到 14px（防南墙外 25px 提前判到）；
        #   D006 回退：green35_gate_arrive_px=0 → 落到下方旧到达带。
        if (tid in ("green35_gate", "green35_exit")
                and self.green35_gate_arrive_px > 0):
            return self.green35_gate_arrive_px
        # ★ bug② 紫箱紧到达：map_chest 目标用 8px（保证最后 ~2m 真走过去，防零走位判到达）。
        #   D006 回退：map_chest_arrive_px=0 → 落到下方 goal_arrive_px(24) 旧行为。
        if self._is_map_chest_target() and self.map_chest_arrive_px > 0:
            return self.map_chest_arrive_px
        if (self.room_loop and not self._is_map_chest_target()
                and not self._room_loop_q_anchor()):
            if (self.purple_patrol_route_enabled
                    and self.purple_patrol_arrive_px > 0):
                return self.purple_patrol_arrive_px
            return self.goal_arrive_room_px
        return self.goal_arrive_px

    def _nav_step_meta(self):
        """WASD 日志用的 `(当前路点序号, 总路点, 距终点 px)`（读不出给 0）。"""
        nav = getattr(self, "_navigator", None)
        if nav is None:
            return 0, 0, 0.0
        wps = list(getattr(nav, "waypoints", None) or ())
        total = len(wps)
        idx = int(getattr(nav, "wp_idx", 0) or 0)
        wp_no = min(max(idx, 0) + 1, total) if total else 0
        dist = 0.0
        obs = self._last_obs or {}
        try:
            x, y = float(obs["x"]), float(obs["y"])
            goal = tuple(getattr(nav, "goal_xy", None) or ())
            if goal:
                dist = math.hypot(float(goal[0]) - x, float(goal[1]) - y)
        except (KeyError, TypeError, ValueError, IndexError):
            pass
        return wp_no, total, dist

    def _adaptive_step_sec(self, res):
        """近距自适应步长：距当前路点/终点 < step_slowdown_px 时按比例缩短。

        `calibrating` 拍必须保持完整 `step_sec`（标定要足够位移才能反解向量）。
        D006 回退：adaptive_step_enabled=False → 恒 `step_sec`。
        """
        dur = float(self.step_sec)
        if not self.adaptive_step_enabled \
                or str((res or {}).get("status")) == "calibrating":
            return dur
        nav = getattr(self, "_navigator", None)
        if nav is None or self.step_slowdown_px <= 0:
            return dur
        obs = self._last_obs or {}
        try:
            x, y = float(obs["x"]), float(obs["y"])
        except (KeyError, TypeError, ValueError):
            return dur
        if not self.adaptive_step_straight_lookahead_enabled:
            # ---- D006 回退：旧单路点计算（逻辑逐字节保留） ----
            d = float("inf")
            wps = list(getattr(nav, "waypoints", None) or ())
            if wps:
                idx = min(max(int(getattr(nav, "wp_idx", 0) or 0), 0),
                          len(wps) - 1)
                wp = wps[idx]
                d = math.hypot(float(wp[0]) - x, float(wp[1]) - y)
            goal = tuple(getattr(nav, "goal_xy", None) or ())
            if goal:
                d = min(d, math.hypot(float(goal[0]) - x, float(goal[1]) - y))
            if not math.isfinite(d) or d >= self.step_slowdown_px:
                return dur
            scaled = self.step_sec * (d / max(1.0, self.step_slowdown_px))
            return max(self.step_min_sec, min(self.step_sec, scaled))

        # ★ 2026-12-04 Step6 提速②（直道不碎步）：从当前点经 wps[idx] 向前累加直线
        #   距离；相邻段夹角与相对初段夹角均 ≤ adaptive_step_turn_deg、且 line_of_sight
        #   净空通过才跨中间路点。遇拐点/遮挡或前瞻距离到上限即停。
        def _ang(a, b):
            na = math.hypot(a[0], a[1])
            nb = math.hypot(b[0], b[1])
            if na < 1e-6 or nb < 1e-6:
                return 0.0
            cosv = (a[0] * b[0] + a[1] * b[1]) / (na * nb)
            cosv = max(-1.0, min(1.0, cosv))
            return math.degrees(math.acos(cosv))

        req_clear = 0.0
        clear_fn = getattr(nav, "_required_clearance", None)
        if callable(clear_fn):
            try:
                req_clear = float(clear_fn(x, y) or 0.0)
            except Exception:                        # noqa: BLE001
                req_clear = 0.0
        los = getattr(getattr(nav, "graph", None), "line_of_sight", None)

        def _los_clear(a, b):
            """★ b35：偏心短 stub 免夹角误杀用的净空视线（与前瞻循环同款 fail-closed）。"""
            if not callable(los):
                return True
            try:
                return bool(los(a, b, min_clearance_px=req_clear))
            except TypeError:
                try:
                    return bool(los(a, b))
                except Exception:                # noqa: BLE001
                    return False
            except Exception:                    # noqa: BLE001
                return False

        limit = max(float(self.step_slowdown_px),
                    float(self.straight_step_min_dist_px))
        d_ahead = float("inf")
        looked_ahead = 0
        wps = list(getattr(nav, "waypoints", None) or ())
        if wps:
            d_ahead = 0.0
            idx = min(max(int(getattr(nav, "wp_idx", 0) or 0), 0), len(wps) - 1)
            n = len(wps)
            p_cur = (float(wps[idx][0]), float(wps[idx][1]))
            seg_first = None
            seg_prev = None
            sx, sy = p_cur[0] - x, p_cur[1] - y
            lead_dist = math.hypot(sx, sy)
            # ★ 2026-12-07 b35 P0-2（D006 可回退）：玩家已贴到中间路点 < lead_stub_px、
            #   但还有 5~8px 横向偏心 ⇒ 旧逻辑把这根偏心短向量写入 seg_first，前瞻
            #   第一段 30° 夹角就 break，步长被压到 0.28s 碎步。
            #   只要从玩家当前位置到 wps[idx+1] 净空可见，就不把偏心 stub 定基准方向，
            #   改由 wps[idx]→wps[idx+1] 定基准（不穿墙由 LOS 兜底）。
            stub_exempt = False
            if (self.adaptive_step_lead_stub_px > 0
                    and idx + 1 < n and 0.0 < lead_dist
                    < self.adaptive_step_lead_stub_px):
                stub_exempt = _los_clear(
                    (x, y), (float(wps[idx + 1][0]), float(wps[idx + 1][1])))
            if lead_dist >= 1.0:
                d_ahead += lead_dist
                if not stub_exempt:
                    seg_first = (sx, sy)
                    seg_prev = (sx, sy)
            k = idx
            while k + 1 < n and d_ahead < limit:
                p_nxt = (float(wps[k + 1][0]), float(wps[k + 1][1]))
                seg = (p_nxt[0] - float(wps[k][0]), p_nxt[1] - float(wps[k][1]))
                seg_len = math.hypot(seg[0], seg[1])
                if seg_len < 1.0:
                    k += 1
                    continue
                if seg_prev is not None \
                        and _ang(seg_prev, seg) > self.adaptive_step_turn_deg:
                    break
                if seg_first is not None \
                        and _ang(seg_first, seg) > self.adaptive_step_turn_deg:
                    break
                if callable(los):
                    # ★ 2026-12-04 Step6 审阅修2：LOS 检查 fail-closed——任何异常（含
                    #   不带关键字参数的老签名回退再失败）一律 break 停在当前路点，
                    #   绝不在异常时盲目加速穿墙。老签名 TypeError 才回退一次。
                    try:
                        los_ok = los((x, y), p_nxt, min_clearance_px=req_clear)
                    except TypeError:
                        try:
                            los_ok = los((x, y), p_nxt)
                        except Exception:            # noqa: BLE001
                            break
                    except Exception:                # noqa: BLE001
                        break
                    if not los_ok:
                        break
                d_ahead += seg_len
                looked_ahead += 1
                seg_prev = seg
                if seg_first is None:
                    seg_first = seg
                k += 1
        d = d_ahead
        goal = tuple(getattr(nav, "goal_xy", None) or ())
        goal_dist = float("inf")
        if goal:
            goal_dist = math.hypot(float(goal[0]) - x, float(goal[1]) - y)
            d = min(d, goal_dist)
        if not math.isfinite(d):
            return dur
        if d < self.step_slowdown_px:
            scaled = self.step_sec * (d / max(1.0, self.step_slowdown_px))
            # ★ 2026-12-07 b35 P0-2（D006 可回退）：远距（终点仍 > step_slowdown_px）
            #   的非末路点保底 `adaptive_step_mid_min_sec`（默认 0.50s），不再让中间
            #   路点与终局共用 0.28s 碎步；靠近终点/末路点仍严格保留旧 step_min_sec。
            floor = float(self.step_min_sec)
            if (self.adaptive_step_mid_min_sec > self.step_min_sec
                    and bool(wps) and idx < len(wps) - 1
                    and goal_dist > self.step_slowdown_px):
                floor = min(float(self.step_sec),
                            float(self.adaptive_step_mid_min_sec))
            return max(floor, min(self.step_sec, scaled))
        if (looked_ahead >= 1
                and self.straight_step_sec > self.step_sec
                and d >= self.straight_step_min_dist_px):
            return float(self.straight_step_sec)
        return dur

    def _apply_approx_step_cap(self, dur):
        """B：粗定位兜底后把**实际下发**的按键时长压到 `approx_prior_max_step_sec`。

        `_approx_step_cap_ticks` 在 `_locate` 命中屏幕先验时置 2（本拍 + 下一拍），
        只在真正下发 WASD 时递减，避免“计划改了但按键没压”。B 总关（step≤0）不生效。
        """
        if (self.approx_prior_max_step_sec <= 0
                or int(getattr(self, "_approx_step_cap_ticks", 0)) <= 0):
            return float(dur)
        capped = min(float(dur), float(self.approx_prior_max_step_sec))
        self._approx_step_cap_ticks = max(0, self._approx_step_cap_ticks - 1)
        if self.log and capped < float(dur) - 1e-9:
            self.log("[GlobalRoute] 粗定位兜底 → 步长压到 %.2fs（原 %.2fs）"
                     % (capped, float(dur)))
        return capped

    def _reset_wp_advance_state(self, tid=None):
        """C：重置路点前进账本；`tid` 变化 = 新 goal，每 goal 次数重新计。"""
        self._wp_advance_tid = tid
        self._wp_advance_idx = None
        self._wp_advance_count = 0
        self._wp_advance_stall = 0
        self._wp_advance_last_xy = None
        self._wp_advance_last_dist = None

    def _maybe_advance_waypoint(self, now, obs):
        """C（D006 可回退）：贴墙路点连续两拍“动了但更不近” → `wp_idx` 前进 1。

        判据（每拍一次，NAV_WALK 内调用）：
          · 同一 goal + 同一 `wp_idx`；
          · 相邻两拍实测位移 ≥ 8px，但到该路点距离不降（±1e-6px）；
          · 已贴到该路点 ≤ `wp_advance_near_px`；
          · 连续 `wp_advance_stall_ticks` 拍命中，且本 goal 前进次数未达上限。
        终点路点（最后一个）不适用；前进后清空该 goal 的进展闸计数。
        """
        if not self.wp_advance_when_blocked:
            return False
        nav = getattr(self, "_navigator", None)
        if nav is None:
            return False
        # 标定未完成（vec_w/vec_d 缺失）时位移方向不可信，不判路点贴墙。
        walker = getattr(nav, "walker", None)
        if walker is not None and (getattr(walker, "vec_w", None) is None
                                   or getattr(walker, "vec_d", None) is None):
            return False
        wps = list(getattr(nav, "waypoints", None) or ())
        if len(wps) < 2:
            return False
        try:
            idx = int(getattr(nav, "wp_idx", 0) or 0)
        except (TypeError, ValueError):
            return False
        idx = min(max(0, idx), len(wps) - 1)
        if idx >= len(wps) - 1:
            # 终点路点：前进即放弃目标，绝不允许。
            self._wp_advance_stall = 0
            self._wp_advance_last_xy = None
            self._wp_advance_last_dist = None
            return False
        try:
            x, y = float(obs["x"]), float(obs["y"])
            wx, wy = float(wps[idx][0]), float(wps[idx][1])
        except (KeyError, TypeError, ValueError, IndexError):
            return False
        tid = (self._target or {}).get("id")
        if tid != self._wp_advance_tid:
            # 新 goal：前进次数归零；路点序号/停滞账本重起。
            self._wp_advance_tid = tid
            self._wp_advance_count = 0
            self._wp_advance_idx = idx
            self._wp_advance_stall = 0
            self._wp_advance_last_xy = None
            self._wp_advance_last_dist = None
        elif idx != self._wp_advance_idx:
            # 同一 goal 内换路点（含重规划）：只清停滞账本，保留已用前进次数。
            self._wp_advance_idx = idx
            self._wp_advance_stall = 0
            self._wp_advance_last_xy = None
            self._wp_advance_last_dist = None
        d_wp = math.hypot(wx - x, wy - y)
        moved = None
        if self._wp_advance_last_xy is not None:
            moved = math.hypot(x - self._wp_advance_last_xy[0],
                               y - self._wp_advance_last_xy[1])
        if (moved is not None and moved >= 8.0
                and self._wp_advance_last_dist is not None
                and d_wp >= self._wp_advance_last_dist - 1e-6):
            self._wp_advance_stall += 1
        else:
            self._wp_advance_stall = 0
        self._wp_advance_last_xy = (x, y)
        self._wp_advance_last_dist = d_wp
        if (self._wp_advance_stall < self.wp_advance_stall_ticks
                or d_wp > self.wp_advance_near_px):
            return False
        if self._wp_advance_count >= self.wp_advance_max_per_goal:
            return False
        old_idx = idx
        nav.wp_idx = idx + 1
        self._wp_advance_count += 1
        self._wp_advance_stall = 0
        self._wp_advance_last_xy = None
        self._wp_advance_last_dist = None
        # 前进后清空该 goal 的进展闸计数，避免同一位置立刻又被旧脱困链判卡死。
        self._stuck_anchor = (x, y)
        self._stuck_since = now
        self._stuck_box_hist = []
        if self.log:
            self.log("[GlobalRoute] 路点 wp=%d 贴墙不可达 → 前进到 wp=%d"
                     % (old_idx + 1, old_idx + 2))
        return True

    def _navigator_step(self, obs):
        try:
            return self.navigator.step(obs) or {}
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] navigator.step 异常：%r" % (e,))
            return {"status": "failed", "keys": [], "reason": "nav_exception"}

    def _stuck_blocked_dir(self, xy):
        """当前真实受阻的运动方向单位向量 `(ux, uy, dist)`（优先取活动路点）。"""
        nav = getattr(self, "_navigator", None)
        wps = list(getattr(nav, "waypoints", None) or ()) if nav is not None else []
        if wps:
            idx = max(0, int(getattr(nav, "wp_idx", 0) or 0))
            for wp in wps[idx:]:
                try:
                    dx = float(wp[0]) - xy[0]
                    dy = float(wp[1]) - xy[1]
                except (TypeError, IndexError, ValueError):
                    continue
                dist = math.hypot(dx, dy)
                if dist > 6.0:
                    return (dx / dist, dy / dist, dist)
        target_xy = self._target_xy()
        if target_xy is not None:
            dx = float(target_xy[0]) - xy[0]
            dy = float(target_xy[1]) - xy[1]
            dist = math.hypot(dx, dy)
            if dist > 1e-6:
                return (dx / dist, dy / dist, dist)
        return (None, None, 0.0)

    def _prefer_left_forward_keys(self, xy, ux):
        # ★ 143153 C（高烛台/右墙 · D006）：受阻偏右且落入口矩形 → (左 a, 前 w)。
        if not self.stuck_prefer_left_forward_enabled:
            return None
        if ux is None or ux <= 0:
            return None
        r = self.stuck_prefer_left_rect
        if not (r and len(r) >= 4
                and r[0] <= xy[0] <= r[2] and r[1] <= xy[1] <= r[3]):
            return None
        return (["a"], ["w"])

    def _maybe_pre_turn(self, ctx, now, act, ready, obs):
        # ★ 143153 B1（方向感知 · D006）：目标切换首拍若 A* 首段相对标定探针
        #   vec_d（角色右方）偏右超阈值，先用屏幕重心准心同款 turn_deg 小角度
        #   预转向再走；不落地已判负的「视野扇形」OCR（core/hud.py:803）。
        if not self.pre_turn_on_right_enabled:
            return False
        if getattr(self, "_pre_turn_done_session", -1) == self._session:
            return False
        self._pre_turn_done_session = self._session
        nav = getattr(self, "navigator", None)
        walker = getattr(nav, "walker", None)
        wps = getattr(nav, "waypoints", None) or []
        vec_d = getattr(walker, "vec_d", None)
        if len(wps) < 2 or vec_d is None:
            return False
        try:
            x0, y0 = float(obs["x"]), float(obs["y"])
            dx, dy = float(wps[1][0]) - x0, float(wps[1][1]) - y0
            n = math.hypot(dx, dy)
            rd = math.hypot(float(vec_d[0]), float(vec_d[1]))
        except (TypeError, ValueError, IndexError, KeyError):
            return False
        if n < 1e-6 or rd < 1e-6:
            return False
        # 首段在「右方单位向量」上的投影（px）= 侧偏量。
        side_px = (dx * float(vec_d[0]) + dy * float(vec_d[1])) / rd
        if side_px < self.pre_turn_min_side_px:
            return False
        rd2 = ready or {}
        act(ctx, "全局路线：右转前提前预转向（首段偏右 %.0fpx）" % side_px,
            rd2.get("motion", False), _motion(ctx).turn_deg,
            self.pre_turn_right_deg)
        if self.log:
            self.log("[GlobalRoute] 目标首段偏右 %.0fpx → 提前右转 %.1f°（B1 预转向）"
                     % (side_px, self.pre_turn_right_deg))
        self.mark_camera_turned("pre_turn_right")
        return True

    def _eff_stuck_params(self):
        """★ 194501（D006）：卡死「未变窗 / 重规划上限 / 开门上限」的有效值。

        返回 `(unchanged_sec, replan_max, door_max)`：
          · 基线 = `(stuck_replan_sec, stuck_replan_max, door_max_count)`；
          · `stuck_tuning_enabled` → 取 `(min(基线0, 3.0), min(基线1, 2), min(基线2, 2))`；
          · `_evac_mode` 且 `evac_time_pressure_enabled` 且倒计时剩余
            （`_raid_deadline_at` 读不到 → 不进入）< `evac_time_pressure_remain_sec`
            → 再与时间压值取 min（更严者）。
        三开关全 False 时逐字节返回基线（D006 旧行为）。
        """
        sec = float(self.stuck_replan_sec)
        replan_max = int(self.stuck_replan_max)
        door_max = int(self.door_max_count)
        if self.stuck_tuning_enabled:
            sec = min(sec, 3.0)
            replan_max = min(replan_max, 2)
            door_max = min(door_max, 2)
        if (self._evac_mode and self.evac_time_pressure_enabled
                and self._raid_deadline_at is not None):
            remain = float(self._raid_deadline_at) - float(self.clock())
            if remain < self.evac_time_pressure_remain_sec:
                sec = min(sec, self.evac_pressure_stuck_sec)
                replan_max = min(replan_max, self.evac_pressure_replan_max)
                door_max = min(door_max, self.evac_pressure_door_max)
        return sec, replan_max, door_max

    # ------------------------------------ fix012126 箱点家具口袋清圆（D006）
    def _clear_chest_pocket_obstacles(self, now, tid=""):
        """清除/收缩圆心落在当前紫箱目标点 radius 内的动态注入阻塞圆。

        仅处理 `navigator.dynamic_blocked`（卡死重规划注入的临时家具圆 /
        navigator 内部逃逸圆）；`base_blocked`（墙/静态）与 `persistent_blocked`
        （已升级的永久死路封带）一律不动。同一目标点（id+坐标）只清一次，
        清后进展闸计数清零并触发重规划，允许 A* 末米直逼近箱点。

        返回 True = 确实清了 ≥1 个圆；False = 非箱目标 / 无圆 / 已清过一次。
        D006 回退：`chest_pocket_clear_enabled=False` 时调用方不会进来。
        """
        if not self.chest_pocket_clear_enabled:
            return False
        if not self._is_map_chest_target():
            return False
        txy = self._target_xy()
        if txy is None:
            return False
        try:
            tx, ty = float(txy[0]), float(txy[1])
        except (TypeError, ValueError, IndexError):
            return False
        radius = float(self.chest_pocket_clear_radius_px)
        if radius <= 0.0:
            return False
        key = (str(tid), round(tx, 1), round(ty, 1))
        if key in self._chest_pocket_cleared:
            return False
        nav = getattr(self, "_navigator", None)
        circles = getattr(nav, "dynamic_blocked", None)
        if not isinstance(circles, (list, tuple)) or not circles:
            return False
        kept = []
        dropped = 0
        for c in list(circles):
            try:
                cx, cy = float(c[0]), float(c[1])
            except (TypeError, ValueError, IndexError):
                kept.append(c)
                continue
            if math.hypot(cx - tx, cy - ty) <= radius:
                dropped += 1
                continue
            kept.append(c)
        if dropped <= 0:
            return False
        try:
            nav.dynamic_blocked = kept
        except Exception:                            # noqa: BLE001
            return False
        self._chest_pocket_cleared.add(key)
        # 清圆后进展闸计数清零一次（同目标只清一次，后续仍卡死则回归旧 skip 链）。
        self._chest_pocket_gate_hits = 0
        self._stuck_replans = 0
        self._stuck_origin = None
        self._stuck_box_hist = []
        self._need_goal = True
        # 旧「续保家具圆」标记必须同时熄灭，否则下一拍重规划又把同批圆加回来。
        self._preserve_obstacles_next = False
        if self.log:
            self.log("[GlobalRoute] %s 箱点家具口袋清圆：清除动态注入圆 %d 个"
                     "（圆心距箱点≤%.0fpx，保留 %d 个）→ 允许末米直逼近"
                     % (tid or (self._target or {}).get("id", "?"), dropped,
                        radius, len(kept)))
        return True

    def _is_wide_room_at(self, xy):
        """★ 2026-12-06 b22：`xy` 是否落在「宽房」（左右/上下连续可走跨度都 ≥ 阈值）。

        只读 `graph.walkable`（像素级二维可走掩码，与 `MapGraph` A* 同源）；旧桩图
        （`FakeGraph` 无 `walkable` / 非二维）直接返回 False ⇒ 撤离注圆 100% 旧行为
        （`test_evac_stuck_no_inject_by_default` 保持通过）。`min_span_px <= 0` 关闭判据。
        """
        if self.evac_wide_room_min_span_px <= 0:
            return False
        mask = getattr(getattr(self, "graph", None), "walkable", None)
        if mask is None:
            return False
        try:
            if int(getattr(mask, "ndim", 0)) != 2:
                return False
            h, w = int(mask.shape[0]), int(mask.shape[1])
            ix, iy = int(float(xy[0])), int(float(xy[1]))
        except (AttributeError, TypeError, ValueError, IndexError):
            return False
        if h <= 0 or w <= 0 or not (0 <= ix < w and 0 <= iy < h):
            return False
        try:
            if not bool(mask[iy, ix]):
                return False
            x1 = ix
            while x1 - 1 >= 0 and bool(mask[iy, x1 - 1]):
                x1 -= 1
            x2 = ix
            while x2 + 1 < w and bool(mask[iy, x2 + 1]):
                x2 += 1
            y1 = iy
            while y1 - 1 >= 0 and bool(mask[y1 - 1, ix]):
                y1 -= 1
            y2 = iy
            while y2 + 1 < h and bool(mask[y2 + 1, ix]):
                y2 += 1
        except (TypeError, ValueError, IndexError):
            return False
        x_span = float(x2 - x1 + 1)
        y_span = float(y2 - y1 + 1)
        return bool(min(x_span, y_span) >= self.evac_wide_room_min_span_px)

    def _maybe_replan_stuck(self, ctx, now, obs, act, ready, percept=None):
        """全局位置看门狗：连续 N 秒几乎不动 → 先侧移脱困，再重新规划。

        这是对 navigator 内部 stuck 自愈的兜底：门/家具/植物把路点吃掉时，
        navigator 仍可能一直报 navigating。这里只看真实地图盘心，简单直接。

        返回：False = 没卡死；True = 本拍已占用（脱困动作）；tuple = 撤离交接
        （`_skip_target` 在撤离期会给 `(True, "MapNav"/"Extract")`）。
        """
        # ★ 2026-12-20 b49（D006 可回退）：盲扫脱困进行中（`_blind_sweep` 非空）⇒
        #   本拍只做「上一向位移实测 → 成功退出 / 发下一向」，绝不走旧卡死判定。
        if self._blind_sweep is not None:
            return self._blind_sweep_after_step(ctx, now, obs, act, ready)
        if self.stuck_replan_sec <= 0 or not self._target:
            return False
        # ★ 194501（D006）：未变窗/重规划上限取有效值（全局温和提速 → 撤离时间压）。
        _eff_sec, _eff_replan_max, _eff_door_max = self._eff_stuck_params()
        xy = (float(obs["x"]), float(obs["y"]))
        # ★ 2026-12-06（b23 · D006 可回退）：**标定期暂停卡死计时**。
        #   标定探针是「原地单键短脉冲」，单拍位移天然 < `stuck_replan_px`；旧版会
        #   在标定第 1 拍就判卡死、侧移/弃锚点打断标定（随后 `_target_failed`
        #   同点重试 → 死循环）。这里只把锚点/计时/包围盒基线刷到当前位置，
        #   直接不判卡死；标定自身卡墙的死锁由 `calib_deadlock_breakout_enabled`
        #   沿既有 `calibration_failed` 链兜底。False = 逐字节旧行为。
        if (self.stuck_pause_during_calib_enabled
                and getattr(self.navigator, "status", None) == "calibrating"):
            self._stuck_anchor = xy
            self._stuck_since = now
            self._stuck_box_hist = []
            return False
        # ★★★ 2026-12-06（b25 · D006 可回退）：**零步禁判卡死** ★★★
        #   事故（`journal_20261206_155415.log` 16:06:04→07 / 16:06:11→14）：
        #   `NAV_WALK` 成功 `_set_goal(obs)` 后 navigator 首拍返回 `keys=[]`
        #   （标定/等地图稳定），零步 WASD 就被这里判「位置 2.5s 未变」并弃锚点。
        #   契约（见 config.GLOBAL_ROUTE 同名注释）：置位只在 NAV_WALK 的
        #   `if self._need_goal:` 成功 `_set_goal(obs)` 之后；实际经 `act(...)`
        #   成功发出一次 WASD 步进（`ok` 为真、紧接 `_last_nav_step_at` 处）清零。
        #   等待期间只把锚点/计时/包围盒基线刷到当前，直接不判卡死。
        #   False = 逐字节旧行为（未迈步也照样判卡死/弃锚点）。
        if (self.stuck_require_step_since_anchor_enabled
                and self._stuck_awaiting_first_step):
            self._stuck_anchor = xy
            self._stuck_since = now
            self._stuck_box_hist = []
            return False
        # ★ 201209 Batch 3B（审阅修正）：跨目标同点跳过点与当前位置无关时立即失效。
        #   必须在 `xy` 之后、且不限于 `_stuck_replans > 0` 分支——新目标走远后
        #   旧跳过点若残留，会把正常卡死误判成「同点」直接升级 3D 逃生。
        _last_skip = self._last_stuck_skip_xy
        if (_last_skip is not None
                and math.hypot(xy[0] - _last_skip[0],
                               xy[1] - _last_skip[1])
                >= max(25.0, 2.0 * self.stuck_3d_same_spot_px)):
            self._last_stuck_skip_xy = None
            self._same_spot_skip_count = 0
        # ★ 2026-11-29 真机缺陷（201403.log 20:17:33）：脱离卡死原点 >= stuck_reset_move_px 后
        #   必须清零 _stuck_replans，否则前面门口耗掉的 3 次会在新房间误跳过目标（D006: 0=不按位移清）。
        if (self._stuck_replans > 0
                and self._stuck_origin is not None
                and self.stuck_reset_move_px > 0):
            moved_away = math.hypot(xy[0] - self._stuck_origin[0],
                                    xy[1] - self._stuck_origin[1])
            if moved_away >= self.stuck_reset_move_px:
                tid0 = (self._target or {}).get("id", "?")
                # ★ 2026-11-30 目标进展闸：脱困后退/侧移本身位移就 ≥25px，旧版据此误清零，
                #   A* 重规划又撞同一家具（144732.log exit 震荡 2.5min）。只有「确实更接近
                #   目标」才算真脱困；否则保留计数并续保家具阻塞圆，逼 A* 绕开（橙色 detour）。
                #   D006 回退：stuck_reset_requires_progress=False 恢复旧版纯位移清零。
                really_escaped = True
                if self.stuck_reset_requires_progress:
                    txy = self._target_xy()
                    if txy is not None:
                        tx, ty = float(txy[0]), float(txy[1])
                        d_now = math.hypot(xy[0] - tx, xy[1] - ty)
                        d_orig = math.hypot(self._stuck_origin[0] - tx,
                                            self._stuck_origin[1] - ty)
                        really_escaped = d_now < d_orig - self.stuck_reset_progress_px
                if really_escaped:
                    if self.log:
                        self.log("[GlobalRoute] %s 已脱离卡死原点 %.1fpx（≥%.0fpx）→ "
                                 "清零脱困计数(%d→0)"
                                 % (tid0, moved_away, self.stuck_reset_move_px,
                                    self._stuck_replans))
                    self._stuck_replans = 0
                    self._stuck_origin = None
                    self._stuck_box_hist = []
                    self._preserve_obstacles_next = False
                    # ★ 201209：真正脱困 → 窄道升级标记失效。
                    self._narrow_guard_escalate = False
                else:
                    # 移动了但没更接近目标 = 脱困空转：保留计数 + 续保阻塞圆跨拍持久，
                    # 让同一目标的后续重规划不再直撞同一张家具。
                    # ★ 2026-12-05 fix012126（D006）：追 `map_chest_*` 时累计该闸
                    #   ≥min_gate 次 ⇒ 清/收箱点半径内动态家具圆，允许末米直逼近。
                    #   False/非箱目标逐字节走下面旧分支（续保+旧日志）。
                    _pocket_cleared = False
                    if (self.chest_pocket_clear_enabled
                            and self._is_map_chest_target()):
                        # 计数按目标隔离：换目标（含 id 变化）先清零，防跨箱误清。
                        if getattr(self, "_chest_pocket_gate_tid", None) != tid0:
                            self._chest_pocket_gate_hits = 0
                            self._chest_pocket_gate_tid = tid0
                        _hits = int(getattr(
                            self, "_chest_pocket_gate_hits", 0)) + 1
                        if _hits >= self.chest_pocket_clear_min_gate:
                            _pocket_cleared = self._clear_chest_pocket_obstacles(
                                now, tid0)
                        if not _pocket_cleared:
                            self._chest_pocket_gate_hits = _hits
                    if not _pocket_cleared:
                        self._preserve_obstacles_next = True
                    if self.log and not _pocket_cleared:
                        self.log("[GlobalRoute] %s 位移 %.1fpx 但未更接近目标"
                                 "（进展闸）→ 保留脱困计数 %d 并续保家具阻塞圆"
                                 % (tid0, moved_away, self._stuck_replans))
                    if _pocket_cleared:
                        # 清圆成功：本拍直接结束，禁止继续走后面的「注入临时阻塞圆」
                        # 把刚清掉的家具圈又加回来；下一拍按 _need_goal 重新规划。
                        return True
        # ★ 2026-11-29 真机缺陷（225453.log 22:59:46–23:01:52）：家具 10–14px 乒乓来回会反复
        #   越过 5px 步差而把 _stuck_since 清零；用连续 stuck_box_sec 秒包围盒跨度兜底拦截。
        box_stuck = False
        box_span = (0.0, 0.0)
        # ★ 2026-12-04 210844（D006 可回退）：净进展乒乓看门狗。hist 追加 4 元组
        #   （now, x, y, dist=到当前目标 hypot）；判定开关 False 即短路，旧行为逐字节不变。
        net_stuck = False
        _net_win = (self.stuck_net_progress_sec
                    if self.stuck_net_progress_enabled else 0.0)
        if self.stuck_box_sec > 0 and self.stuck_box_px > 0:
            hist = getattr(self, "_stuck_box_hist", None)
            if hist is None:
                hist = []
                self._stuck_box_hist = hist
            txy_hist = self._target_xy()
            try:
                d_hist = (math.hypot(xy[0] - float(txy_hist[0]),
                                     xy[1] - float(txy_hist[1]))
                          if txy_hist is not None else None)
            except (TypeError, ValueError, IndexError):
                d_hist = None
            hist.append((now, xy[0], xy[1], d_hist))
            # 净进展窗（12s）比包围盒窗（10s）长：裁到 max() 才能拿到 ≥12s 首尾样本。
            cutoff = now - max(self.stuck_box_sec, _net_win)
            while len(hist) >= 2 and hist[1][0] <= cutoff:
                hist.pop(0)
            # ★ 2026-12-04 210844 审阅修正：包围盒跨度只在 box 窗内采样，净进展长窗不得稀释 box 判定。
            box_samples = [p for p in hist if p[0] >= now - self.stuck_box_sec]
            if (box_samples[-1][0] - box_samples[0][0]) >= self.stuck_box_sec:
                span_x = max(p[1] for p in box_samples) - min(p[1] for p in box_samples)
                span_y = max(p[2] for p in box_samples) - min(p[2] for p in box_samples)
                if span_x <= self.stuck_box_px and span_y <= self.stuck_box_px:
                    box_stuck = True
                    box_span = (span_x, span_y)
            # ★ 210844：窗内净接近 < 下限（含越走越远）且累计相邻位移 > 40px
            #   （排除原地死守；死守已由上面的位置/包围盒判据覆盖）→ 判乒乓空转。
            if (self.stuck_net_progress_enabled and _net_win > 0
                    and len(hist) >= 2
                    and (now - hist[0][0]) >= _net_win
                    and hist[0][3] is not None and hist[-1][3] is not None):
                net_gain = float(hist[0][3]) - float(hist[-1][3])
                net_moved = 0.0
                prev = None
                for p in hist:
                    if prev is not None:
                        net_moved += math.hypot(p[1] - prev[1], p[2] - prev[2])
                    prev = p
                if net_gain < self.stuck_net_progress_px and net_moved > 40.0:
                    net_stuck = True
        if self._stuck_anchor is None:
            self._stuck_anchor = xy
            self._stuck_since = now
            if not (box_stuck or net_stuck):
                return False
        elif math.hypot(xy[0] - self._stuck_anchor[0],
                        xy[1] - self._stuck_anchor[1]) > self.stuck_replan_px:
            self._stuck_anchor = xy
            self._stuck_since = now
            if not (box_stuck or net_stuck):
                return False
        elif (now - self._stuck_since < _eff_sec) and not (box_stuck or net_stuck):
            return False

        tid = (self._target or {}).get("id", "?")
        if self._stuck_origin is None:
            self._stuck_origin = xy
        self._stuck_replans += 1
        self._stuck_anchor = xy
        self._stuck_since = now
        self._stuck_box_hist = []
        if self._stuck_replans > _eff_replan_max:
            # ★ 2026-12-05 idv_b16_probe_approx（② · D006 可回退）：
            #   粗定位（屏幕先验，误差 30~40px）下「仍不动」不可信——20:12:42 就是
            #   这样把 green1_chest_sw/nw 两个锚点全弃掉。这里不弃锚点，改成强制
            #   重开图重新精定位；死循环由 `target_timeout_sec` 兜底。
            if (self.stuck_approx_skip_abandon and obs_is_approx(obs)):
                self._stuck_replans = 0
                self._stuck_origin = None
                self._stuck_anchor = xy
                self._stuck_since = now
                self._force_reopen_next = True
                if self.log:
                    self.log("[GlobalRoute] %s 粗定位下判不动不可信 → 不弃锚点，"
                             "下一拍关图重开精定位（脱困计数清零）" % tid)
                return True
            if self.log:
                self.log("[GlobalRoute] %s 连续 %d 次脱困仍不动 → 放弃当前锚点"
                         % (tid, _eff_replan_max))
            handled, nxt = self._skip_target(now, "stuck", ctx=ctx, act=act,
                                             ready=ready, percept=percept)
            if nxt is not None:
                return (True, nxt)
            return bool(handled)

        ux, uy, dist = self._stuck_blocked_dir(xy)
        target_xy = self._target_xy()
        # 卡死重规划事件强制诊断帧（真机侧可直接看 latest.jpg 判断被什么挡住）。
        self._save_live_snap(ctx, "stuck_replan", now, force=True)
        # ★ 2026-12-03 Batch B2：紫箱连续卡死 → 先试「点宝箱原生导航」兜底（游戏自算
        #   碰撞-free 路径，绕开中央家具口袋）。D006 回退：chest_native_nav_enabled=False
        #   恒不触发（旧三层避障逐字节不变）；点击被闸拦/坐标越界/关图失败 → 无缝落回
        #   下面的 STUCK_3D_ESCAPE。同箱只试一次（_chest_native_tried 单局去重）。
        if (self.chest_native_nav_enabled
                and self._is_map_chest_target()
                and self._map_open
                and ctx is not None and callable(act)
                and self._stuck_replans >= self.chest_native_trigger_replans
                and tid not in self._chest_native_tried):
            if self._begin_chest_native(ctx, now, obs, act, ready):
                return True
        # ★ 2026-12-02 201209 三层避障（Batch 3A · D006）：卡死分级 → 3D 逃生。
        #   优先级：窄道清圆 escalate > 跨目标同点 > 重规划级数（第 N 次卡死）。
        #   `_map_open` 必须为真：既有单测桩在关图态直接调本函数，不能误导 3D 分支。
        #   任一命中即关图调视角；关图失败则回落旧版 Tier 1「后退 + 侧移」。
        can_3d = bool(self.stuck_3d_escape_enabled and self._map_open
                      and ctx is not None and callable(act))
        esc_reason = None
        _force_turn = bool(getattr(self, "_escape_force_turn_once", False))
        if can_3d:
            if _force_turn:
                # ★ 215651：绿3.5 放弃/同点熔断后的一次性强制逃生，优先级最高。
                esc_reason = "escape_forced"
            elif self._narrow_guard_escalate and self.stuck_3d_narrow_escalate:
                esc_reason = "narrow_guard"
            elif (self._last_stuck_skip_xy is not None
                  and self.stuck_3d_same_spot_px > 0
                  and math.hypot(xy[0] - self._last_stuck_skip_xy[0],
                                 xy[1] - self._last_stuck_skip_xy[1])
                  <= self.stuck_3d_same_spot_px):
                esc_reason = "same_spot"
            elif self._stuck_replans >= self.stuck_3d_trigger_replan:
                esc_reason = "replan_level"
        if esc_reason is not None:
            deep_retreat = (False if _force_turn
                            else esc_reason in ("narrow_guard", "same_spot"))
            # ★ 2026-12-04 223804（D006 可回退）：same_spot 默认深退在窄房＝「往回走」。
            #   开关开 → 改带固定 ±90° 交替转角（非深进），reason 标 same_spot_turn；
            #   开关关 → 保持旧 deep=True / reason=same_spot 逐字节不变。
            if (esc_reason == "same_spot"
                    and self.same_spot_turn_escape_enabled):
                esc_reason = "same_spot_turn"
                deep_retreat = False
            # ★ 2026-12-20 b49（D006 可回退）：升级脱困前先做「盲扫八向 + 地图实测」——
            #   旧 STUCK_3D_ESCAPE 前探只靠光流判 moved，小口袋里假阳性（回 NAV 仍同点）。
            #   冷却期/开关关 ⇒ 跳过，逐字节走下面的旧 `_begin_stuck_3d_escape`。
            if (self._blind_sweep_allowed(now)
                    and self._begin_blind_sweep(ctx, now, obs, act, ready,
                                                esc_reason, tid)):
                return True
            if self._begin_stuck_3d_escape(ctx, now, obs, act, ready,
                                           ux, uy, esc_reason,
                                           deep_retreat=deep_retreat):
                return True
        side_keys = []
        back_keys = ["s"]
        # ★ 143153 C（D006）：入口高烛台/右墙卡死，受阻偏右 → 往左 a + 往前 w。
        _pref = self._prefer_left_forward_keys(xy, ux)
        _pref_left = bool(_pref)
        if _pref:
            side_keys, back_keys = _pref
        if ux is not None and not _pref_left:
            # 沿当前受阻路点方向轮换 4 象限脱困（左横移 / 右横移 / 左后退 / 右后退），
            # 避免 2 向对称正交反覆撞进同一家具边缘。
            mode = self._stuck_side_flip % 4
            if mode == 0:
                sx, sy = -uy, ux
            elif mode == 1:
                sx, sy = uy, -ux
            elif mode == 2:
                sx, sy = -ux - uy, -uy + ux
            else:
                sx, sy = -ux + uy, -uy - ux
            side_keys = self._door_keys(sx, sy)
            bk = self._door_keys(-ux, -uy)
            if bk:
                back_keys = bk
        self._stuck_side_flip += 1
        if not side_keys:
            side_keys = ["a" if self._stuck_side_flip % 2 else "d"]
        back_sec = 0.30 if self.stuck_side_step_sec > 0 else 0.0
        rd = ready or {}
        if self.log:
            why_stuck = (
                "窗口 %.1fs 跨度 %.1f×%.1fpx ≤ %.0fpx"
                % (self.stuck_box_sec, box_span[0], box_span[1], self.stuck_box_px)
                if box_stuck
                else "位置 %.1fs 未变（%s）"
                % (_eff_sec, tuple(round(v, 1) for v in xy))
            )
            self.log("[GlobalRoute] %s %s → 后退 %s + 侧移 %s 脱困，重规划 %d/%d"
                     % (tid, why_stuck, "+".join(back_keys),
                        "+".join(side_keys),
                        self._stuck_replans, _eff_replan_max))
        # 先松一点离墙/家具，再 4 向换边脱困；两步都走失败也照样重规划。
        _back_label = ("全局路线：卡死左前绕行前进" if _pref_left
                       else "全局路线：卡死后退")
        _side_label = ("全局路线：卡死左前绕行侧移 %s" if _pref_left
                       else "全局路线：卡死侧移 %s")
        act(ctx, _back_label, rd.get("motion", False),
            _hold_keys, ctx, back_keys, back_sec)
        act(ctx, _side_label % "+".join(side_keys),
            rd.get("motion", False),
            _hold_keys, ctx, side_keys, self.stuck_side_step_sec)
        # ★ 2026-11-29 真机缺陷 C② + wood_2 家具脱困：优先沿「当前活动路点」而非
        #   远端目标直线落临时家具阻塞圆，并在同点重复落圆时沿垂直轴侧偏去重。
        #   D006 回退：stuck_obstacle_radius_px=0.0 不注入。
        # ★ 2026-11-30 lead（bug④）：撤离段（_evac_mode）默认禁用动态落圆——旧逻辑往
        #   朝向 exit 前方落圆会堵死东/西唯一通道，进展闸续保圆 → 自堵橙线永久震荡。
        #   exit 几何已知静态（deadend_block_rects 已封死路口袋），卡死仍后退+侧移脱困。
        #   D006 回退：evac_stuck_inject_enabled=True 恢复撤离段落圆。
        # ★ 2026-12-06 b22（D006 可回退）：撤离期**宽房**（弧形大厅沙发 ≥70px 跨度）仍允许
        #   注圆（家具圆不会封死唯一通道）；窄走廊/门口继续禁注。False = 旧口径。
        _evac_inject_ok = bool(
            self.evac_stuck_inject_enabled
            or (self.evac_wide_room_inject_enabled
                and self._is_wide_room_at(xy)))
        _inject_ok = not (self._evac_mode and not _evac_inject_ok)
        # 绿3.5 唯一出入口很窄：禁动态落圆，避免像 exit 那样自己堵死出口。
        if self._green35_active:
            _inject_ok = False
        # ★ 2026-12-01 lead（210342 问题① · D006）：门相位/近门节点禁动态落圆。门口窄通道
        #   往门前落临时家具阻塞圆会自堵、反复退避卡死。door_stuck_inject_enabled=False（默认）
        #   时 DOOR_OPEN/DOOR_CHECK 相位或玩家距门目标≤door_stuck_near_px 禁落圆。
        if not self.door_stuck_inject_enabled:
            _near_door_node = False
            if self._door_target_canvas is not None:
                _near_door_node = math.hypot(
                    xy[0] - self._door_target_canvas[0],
                    xy[1] - self._door_target_canvas[1]) <= self.door_stuck_near_px
            if self.phase in (DOOR_OPEN, DOOR_CHECK) or _near_door_node:
                _inject_ok = False
        # ★ 2026-12-05 idv_b16_probe_approx（② · D006 可回退）：粗定位（屏幕先验，
        #   误差 30~40px）禁落圆——20:12:14 据此在 (311,511) 落 r14，真身 (351,508)，
        #   A* 从此绕「不存在的家具」连刷「位移但未更接近」。
        if _inject_ok and self.stuck_approx_skip_inject and obs_is_approx(obs):
            _inject_ok = False
            if self.log:
                self.log("[GlobalRoute] 粗定位拍禁注家具阻塞圆（坐标不可信）")
        if _inject_ok and self.stuck_obstacle_radius_px > 0 and (ux is not None or target_xy is not None):
            if ux is not None:
                step_d = min(12.0, 0.5 * dist)
                obs_xy = (xy[0] + ux * step_d, xy[1] + uy * step_d)
            else:
                obs_xy = xy
            existing = getattr(self._navigator, "dynamic_blocked", None) or ()
            if ux is not None and any(
                math.hypot(float(ox) - obs_xy[0], float(oy) - obs_xy[1]) < 4.0
                for ox, oy, _or in existing
            ):
                lat = 10.0 if (self._stuck_side_flip % 2 == 1) else -10.0
                obs_xy = (obs_xy[0] - uy * lat, obs_xy[1] + ux * lat)
            add_obs = getattr(self._navigator, "add_dynamic_obstacle", None)
            if callable(add_obs):
                added = False
                try:
                    added = bool(add_obs(
                        obs_xy, radius_px=self.stuck_obstacle_radius_px))
                except TypeError:
                    added = bool(add_obs(obs_xy))
                except Exception as e:               # noqa: BLE001
                    if self.log:
                        self.log("[GlobalRoute] 注入临时阻塞圆异常：%r" % (e,))
                if added:
                    self._preserve_obstacles_next = True
                    if self.log:
                        self.log("[GlobalRoute] 卡死重规划：注入临时家具阻塞圆 "
                                 "center=(%.1f,%.1f) r=%.1f"
                                 % (obs_xy[0], obs_xy[1],
                                    self.stuck_obstacle_radius_px))
        self._need_goal = True
        self._target_t0 = 0.0
        return True

    # ------------------------------------------------- BLIND_SWEEP（b49 · 20261220）
    def _blind_sweep_order(self):
        """8 向按键顺序：后退/左右横移优先（贴墙时前方必堵），再斜后、前向。"""
        return (("s",), ("a",), ("d",), ("s", "a"), ("s", "d"),
                ("w",), ("w", "a"), ("w", "d"))

    def _blind_sweep_allowed(self, now):
        """盲扫脱困总闸 + 冷却闸（D006：`stuck_blind_sweep_enabled=False` ⇒ 恒 False）。"""
        if not (self.stuck_blind_sweep_enabled
                and self.stuck_blind_sweep_hold_sec > 0
                and self.stuck_blind_sweep_min_px > 0):
            return False
        cd = float(self.stuck_blind_sweep_cooldown_sec or 0.0)
        if cd > 0 and self._blind_sweep_done_at > 0:
            try:
                if (float(now) - float(self._blind_sweep_done_at)) < cd:
                    return False
            except (TypeError, ValueError):
                pass
        return True

    def _begin_blind_sweep(self, ctx, now, obs, act, ready, esc_reason, tid):
        """★ 2026-12-20 b49：进入「盲扫八向 + 地图实测位移」脱困。

        与 `STUCK_3D_ESCAPE` 的区别：不靠光流判 moved（小口袋里假阳性），
        每按住一个方向 hold_sec 后**直接用 NAV_WALK 下一拍 `_locate` 读到的地图坐标记账**，
        位移 ≥ min_px 才算脱困（全程地图保持开着，不关图不重开图）。
        返回 True = 已进入（第一向已发出）；False = 未进入。
        """
        if not (self._blind_sweep_enabled_guard(ctx, act)):
            return False
        try:
            xy = (float(obs["x"]), float(obs["y"]))
        except (TypeError, KeyError, ValueError):
            return False
        self._blind_sweep = {
            "origin": xy,
            "i": 0,
            "order": [tuple(k) for k in self._blind_sweep_order()],
            "tried": [],
            "pending": None,
            "reason": str(esc_reason or ""),
            "target": tid,
            "t0": float(now),
        }
        if self.log:
            self.log("[GlobalRoute] %s 卡死升级（%s）→ 改走**盲扫脱困**：8 向 × %.2fs，"
                     "每向按地图坐标实测位移（≥%.0fpx 才算脱困）origin=(%.1f,%.1f)"
                     % (tid, esc_reason, self.stuck_blind_sweep_hold_sec,
                        self.stuck_blind_sweep_min_px, xy[0], xy[1]))
        self._save_live_snap(ctx, "blind_sweep_start", now, force=True)
        if self._blind_sweep_issue(ctx, now, act, ready):
            return True
        self._blind_sweep = None
        return False

    def _blind_sweep_enabled_guard(self, ctx, act):
        return bool(self.stuck_blind_sweep_enabled
                    and self.stuck_blind_sweep_hold_sec > 0
                    and self.stuck_blind_sweep_min_px > 0
                    and ctx is not None and callable(act))

    def _blind_sweep_issue(self, ctx, now, act, ready):
        """按住第 i 个方向 hold_sec；地图保持开着，下一拍 NAV_WALK 的 `_locate` 读坐标验收。"""
        sw = self._blind_sweep
        if not isinstance(sw, dict):
            return False
        order = sw.get("order") or []
        i = int(sw.get("i", 0))
        if i >= len(order):
            return False
        keys = list(order[i])
        hold = float(self.stuck_blind_sweep_hold_sec)
        ok = bool(act(ctx, "全局路线：盲扫脱困 %s %.2fs（第 %d/%d 向）"
                      % ("+".join(keys), hold, i + 1, len(order)),
                      bool((ready or {}).get("motion", False)),
                      _hold_keys, ctx, keys, hold))
        sw["i"] = i + 1
        sw["pending"] = keys
        sw["pending_ok"] = ok
        # 只看位移、不做别的：把卡死计时基线刷回 origin，避免盲扫途中被旧判定打断。
        self._stuck_anchor = sw["origin"]
        self._stuck_since = float(now)
        self._stuck_box_hist = []
        return True

    def _blind_sweep_after_step(self, ctx, now, obs, act, ready):
        """盲扫进行中：每拍 `_locate` 读到坐标后先验上一向的实测位移，
        再决定成功退出 / 试下一向 / 8 向全失败收尾（全程地图保持开着，不关图重开）。

        返回 True = 本拍已占用（成功退出 或 已发下一向 / 已收尾）。
        """
        sw = self._blind_sweep
        if not isinstance(sw, dict):
            return False
        try:
            xy = (float(obs["x"]), float(obs["y"]))
        except (TypeError, KeyError, ValueError):
            return False
        ox, oy = sw["origin"]
        moved = math.hypot(xy[0] - ox, xy[1] - oy)
        pending = sw.get("pending")
        if pending:
            sw["pending"] = None
            try:
                sw["tried"].append(("+".join(pending), round(moved, 1)))
            except Exception:                        # noqa: BLE001
                pass
            if moved >= float(self.stuck_blind_sweep_min_px):
                tid = sw.get("target", "?")
                if self.log:
                    self.log("[GlobalRoute] 盲扫脱困成功：%s 位移 %.1fpx（≥%.0fpx，方向 %s，"
                             "origin=(%.1f,%.1f) → now=(%.1f,%.1f)）→ 清卡死计数、重规划原目标"
                             % (tid, moved, self.stuck_blind_sweep_min_px,
                                "+".join(pending), ox, oy, xy[0], xy[1]))
                if (self.stuck_blind_sweep_inject_origin_enabled
                        and self.stuck_obstacle_radius_px > 0):
                    _evac_ok = bool(
                        self.evac_stuck_inject_enabled
                        or (self.evac_wide_room_inject_enabled
                            and self._is_wide_room_at((ox, oy))))
                    _inj_ok = not (self._evac_mode and not _evac_ok)
                    if self._green35_active:
                        _inj_ok = False
                    if _inj_ok and not self.door_stuck_inject_enabled and self._door_target_canvas is not None:
                        if math.hypot(ox - self._door_target_canvas[0],
                                      oy - self._door_target_canvas[1]) <= self.door_stuck_near_px:
                            _inj_ok = False
                    if _inj_ok and self.stuck_approx_skip_inject and obs_is_approx(obs):
                        _inj_ok = False
                    _nav = getattr(self, "_navigator", None)
                    _add_obs = getattr(_nav, "add_dynamic_obstacle", None) if _nav is not None else None
                    _existing = getattr(_nav, "dynamic_blocked", None) or ()
                    if (_inj_ok and callable(_add_obs) and not any(
                        math.hypot(float(bx) - ox, float(by) - oy) < 4.0
                        for bx, by, _br in _existing
                    )):
                        try:
                            _added = bool(_add_obs(
                                (ox, oy), radius_px=self.stuck_obstacle_radius_px))
                        except TypeError:
                            _added = bool(_add_obs((ox, oy)))
                        except Exception:            # noqa: BLE001
                            _added = False
                        if _added:
                            self._preserve_obstacles_next = True
                            if self.log:
                                self.log("[GlobalRoute] 盲扫脱困原点留障：center=(%.1f,%.1f) r=%.1f"
                                         % (ox, oy, self.stuck_obstacle_radius_px))
                self._blind_sweep = None
                self._blind_sweep_done_at = float(now)
                self._stuck_replans = 0
                self._stuck_origin = None
                self._stuck_anchor = xy
                self._stuck_since = float(now)
                self._stuck_box_hist = []
                self._stuck_awaiting_first_step = True
                self._last_stuck_skip_xy = None
                self._same_spot_skip_count = 0
                self._narrow_guard_escalate = False
                self._need_goal = True
                self._target_t0 = 0.0
                return True
        if self._blind_sweep_issue(ctx, now, act, ready):
            return True
        # 8 向全试完仍无有效位移 → 结束盲扫；若 8 向全 <1.0px，先关图按一次 ESC 解冻
        #   疑似残留 UI/交互锁（复用 calib_deadlock 的设置页复检），再交回 STUCK_3D_ESCAPE。
        tried = sw.get("tried") or []
        if self.log:
            self.log("[GlobalRoute] 盲扫脱困结束：8 向 × %.2fs 均无有效位移（%s）→ 交回原 "
                     "STUCK_3D_ESCAPE 链路"
                     % (self.stuck_blind_sweep_hold_sec,
                        "、".join("%s %.1fpx" % (d, m) for d, m in tried) or "无读数"))
        max_moved = max((float(m) for _d, m in tried), default=0.0)
        if (self.stuck_blind_sweep_zero_move_esc_enabled
                and tried
                and max_moved < 1.0
                and ctx is not None and callable(act)):
            self._try_zero_move_esc(ctx, act, ready)
        self._blind_sweep = None
        self._blind_sweep_done_at = float(now)
        self._stuck_anchor = xy
        self._stuck_since = float(now)
        self._stuck_box_hist = []
        # 别让「replans 已超上限」在盲扫失败后直接弃锚点：压回触发线以下，
        # 让下一轮卡死先走旧的 STUCK_3D_ESCAPE（冷却期内不会再进盲扫）。
        try:
            self._stuck_replans = max(
                0, min(int(self._stuck_replans),
                       max(1, int(self.stuck_3d_trigger_replan) - 1)))
        except (TypeError, ValueError):
            pass
        return True

    def _try_zero_move_esc(self, ctx, act, ready):
        """b87：盲扫 8 向全 <1.0px 时关图按一次 ESC 解冻（并复检设置页防误开）。"""
        rd = dict(ready or {})
        if not bool(rd.get("interact", False)):
            return False
        if self._map_open:
            try:
                self._close_map(ctx, act)
            except Exception as e:                    # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 盲扫零位移解冻关图异常：%r" % (e,))
        ok_esc = act(ctx, "全局路线：盲扫零位移按ESC解冻",
                     bool(rd.get("interact", False)),
                     ctx.inp.key_tap, "esc")
        if not ok_esc:
            return False
        if self.log:
            self.log("[GlobalRoute] 盲扫 8 向全 <1.0px → 已按 ESC 解冻疑似交互/UI 锁")
        try:
            import numpy as _np
            from core import hud as _hud
            if self.settle_sec > 0:
                time.sleep(min(0.25, self.settle_sec))
            self._grab_frame(ctx)
            _f2 = _ctx_frame(ctx)
            if isinstance(_f2, _np.ndarray) and _f2.size > 0:
                sr = _hud.SettingsPageReader().read(_f2)
                if isinstance(sr, dict) and sr.get("found"):
                    act(ctx, "全局路线：误触ESC打开设置页→再按ESC关闭",
                        bool(rd.get("interact", False)),
                        ctx.inp.key_tap, "esc")
        except Exception:                            # noqa: BLE001
            pass
        return True

    # ------------------------------------------------- STUCK_3D_ESCAPE（201209）
    def _begin_stuck_3d_escape(self, ctx, now, obs, act, ready, ux, uy,
                               reason, deep_retreat=False):
        """关图 → 记录 3D 逃生状态（地图净空方向给初始转角）。

        返回 True = 已进入 `STUCK_3D_ESCAPE`；False = 关图失败，调用方回落旧 Tier 1。
        """
        try:
            ok = bool(self._close_map(ctx, act))
        except Exception as e:                       # noqa: BLE001
            ok = False
            if self.log:
                self.log("[GlobalRoute] 3D 逃生关图异常：%r" % (e,))
        if not ok:
            if self.log:
                self.log("[GlobalRoute] 3D 逃生关图失败（%s）→ 回落旧版后退+侧移"
                         % reason)
            return False
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
        except Exception:                            # noqa: BLE001
            pass
        self._narrow_guard_escalate = False
        nav = getattr(self, "_navigator", None)
        if nav is not None:
            try:
                nav.dynamic_blocked = []
            except Exception:                        # noqa: BLE001
                pass
        # ★ 2026-12-04 215651（D006）：一次性「强制带转角逃生」——绿3.5 放弃但人仍在
        #   房内 / 同点连环跳过熔断时置位。本次强制非深进 + 固定 ±90° 交替转角，
        #   防窄房内 0° 直进或 169° 大转角继续撞墙。消费成功后清 False。
        force_turn = bool(getattr(self, "_escape_force_turn_once", False))
        # ★ 2026-12-04 223804（D006 可回退）：same_spot 带转角逃生（非一次性）——
        #   与 215651 强制转角同路径：固定 ±90° 交替（沿用 _stuck_side_flip 奇偶）。
        turn_escape = bool(str(reason) == "same_spot_turn")
        try:
            xy = (float(obs["x"]), float(obs["y"]))
        except (TypeError, KeyError, ValueError):
            xy = None
        map_turn_deg = 0.0
        route_turn_deg = 0.0
        walker = getattr(nav, "walker", None) if nav is not None else None
        vec_w = getattr(walker, "vec_w", None) if walker is not None else None
        if xy is not None and yaw_delta_deg is not None and vec_w is not None:
            try:
                rxy = self._route_target_xy(obs) or self._target_xy()
                if rxy is not None:
                    rv = (float(rxy[0]) - xy[0], float(rxy[1]) - xy[1])
                    if math.hypot(rv[0], rv[1]) > 1e-6:
                        route_turn_deg = float(yaw_delta_deg(vec_w, rv))
            except Exception:                        # noqa: BLE001
                route_turn_deg = 0.0
        if force_turn or turn_escape:
            # 交替口径沿用现有 _stuck_side_flip 奇偶（+90 / -90 轮换）。
            map_turn_deg = (90.0 if (int(getattr(self, "_stuck_side_flip", 0))
                                     % 2 == 0) else -90.0)
            self._stuck_side_flip += 1
        elif xy is not None and compute_map_open_direction is not None \
                and yaw_delta_deg is not None:
            try:
                res = compute_map_open_direction(
                    getattr(self, "graph", None), xy,
                    blocked_dir=(ux, uy) if ux is not None else None)
                if isinstance(res, dict) and res.get("ok"):
                    map_turn_deg = float(yaw_delta_deg(vec_w, res.get("best_vec")))
            except Exception as e:                   # noqa: BLE001
                map_turn_deg = 0.0
                if self.log:
                    self.log("[GlobalRoute] 3D 逃生地图净空方向异常：%r" % (e,))
        self._stuck_3d_state = {
            "t0": float(now),
            "reason": str(reason),
            "deep_retreat": bool(deep_retreat) and not force_turn and not turn_escape,
            "xy0": xy,
            "ux": ux,
            "uy": uy,
            "map_turn_deg": float(map_turn_deg),
            "map_turn_applied": False,
            "route_turn_deg": float(route_turn_deg),
            "route_aligned": False,
            "jumps_done": 0,
            "jump_moved_steps": 0,
            "jump_exhausted": False,
            "extra_yaw_deg": 0.0,
            "stage": "orient",
            "probes_done": 0,
            "moved_steps": 0,
            "backoff_done": False,
            "pre_step_frame": None,
            "door_tried": False,
        }
        self.phase = STUCK_3D_ESCAPE
        if force_turn:
            self._escape_force_turn_once = False
        if self.log:
            self.log("[GlobalRoute] %s 卡死升级 STUCK_3D_ESCAPE（%s%s）→ "
                     "关图调视角 地图转角=%.1f° 深进=%s"
                     % ((self._target or {}).get("id", "?"), reason,
                        " · 同点" if (deep_retreat and not force_turn
                                      and not turn_escape) else "",
                        map_turn_deg, bool(deep_retreat) and not force_turn
                        and not turn_escape))
        return True

    def _try_stuck_3d_door(self, ctx, now, act, ready, percept, st, *,
                           refresh=False):
        """b27：`STUCK_3D_ESCAPE` 顺手开门（入口/转向后/前探后共用）。

        只认「室内门·未开」（`kind=="indoor_shut"` 且进度环未 `active`），绝不
        对 gate 误按（会把人放出楼/把刚开的门关回去）。命中时按 F、置
        `st["door_tried"]` 并刷新 `_door_last_at`，返回 True；否则 False。

        `refresh=False`：照旧用本拍传入的 `percept`（旧顶部入口判据）。
        `refresh=True`：优先 `ctx.perceive(refresh=True)` 重读最新帧（不支持该
        参数或异常则回退 `self._percept(ctx, None)`），供 `orient`/`step` 在
        重抓帧后补检；调用方负责本拍收尾。
        D006 回退：`stuck_3d_door_check_after_step_enabled=False` 时调用方不会
        在转向/前探后调用本方法；`stuck_3d_door_check_enabled=False` 恒不查门。
        """
        if not self.stuck_3d_door_check_enabled or not isinstance(st, dict):
            return False
        if st.get("door_tried"):
            return False
        if refresh:
            p = None
            try:
                p = ctx.perceive(refresh=True)
            except Exception:                    # noqa: BLE001
                p = None
            if p is None:
                p = self._percept(ctx, None)
            door = self._safe_get(p, "door", {}) or {}
        else:
            door = self._door_prompt(ctx, percept) or {}
        if door.get("kind") != "indoor_shut" or door.get("active"):
            return False
        cd = float(getattr(self, "door_cooldown_sec", 0.0) or 0.0)
        last_at = float(getattr(self, "_door_last_at", 0.0) or 0.0)
        if (now - last_at) < cd:
            return False
        act(ctx, "全局路线：3D 逃生顺手开门F", (ready or {}).get("motion", False),
            _press_key, ctx, "f")
        st["door_tried"] = True
        self._door_last_at = float(now)
        if self.log:
            self.log("[GlobalRoute] STUCK_3D_ESCAPE 顺手开门：按 F"
                     "（室内门·未开）→ 下一拍继续 3D 脱困")
        return True

    def _check_low_obstacle(self, ctx):
        """b36 P0-1：安全调用低矮障碍判别（支持单测注入 `_low_obstacle_fn`）。"""
        fn = getattr(self, "_low_obstacle_fn", None) or detect_low_obstacle
        if not callable(fn):
            return {"valid": False, "is_low_obstacle": False}
        try:
            res = fn(_ctx_frame(ctx))
            return res if isinstance(res, dict) else {"valid": False, "is_low_obstacle": False}
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 低矮障碍判别异常：%r" % (e,))
            return {"valid": False, "is_low_obstacle": False}

    def _tick_stuck_3d_escape(self, ctx, now, act, ready, percept):
        """`STUCK_3D_ESCAPE` 单拍：orient / jump（低矮障碍跳跃越障） / step（W+光流验证）。"""
        ready = dict(ready or {})
        st = self._stuck_3d_state
        if not isinstance(st, dict):
            self._finish_stuck_3d_escape("timeout")
            return True, None
        t0 = float(st.get("t0", now))
        if (self.stuck_3d_timeout_sec > 0
                and (now - t0) >= self.stuck_3d_timeout_sec):
            self._finish_stuck_3d_escape("timeout")
            return True, None

        # 顺手开门：只认「室内门·未开」；绝不对 gate 误按（会把人放出楼/关回去）。
        if self._try_stuck_3d_door(ctx, now, act, ready, percept, st):
            return True, None

        # ★ 2026-12-07 b36 P0-1（D006 可回退）：进入 orient 首检低矮障碍 → 直接沿全局路线方向+Space 跳越。
        if (st.get("stage") == "orient"
                and self.stuck_jump_escape_enabled
                and self.stuck_jump_max_attempts > 0
                and int(st.get("jumps_done", 0)) < self.stuck_jump_max_attempts
                and not st.get("jump_exhausted")):
            lo = self._check_low_obstacle(ctx)
            if lo.get("valid") and lo.get("is_low_obstacle"):
                if not st.get("route_aligned"):
                    st["route_aligned"] = True
                    rdeg = float(st.get("route_turn_deg") or 0.0)
                    if abs(rdeg) >= 15.0:
                        act(ctx, "全局路线：低矮障碍面朝全局路线 %.0f°" % rdeg,
                            ready.get("motion", False),
                            _motion(ctx).turn_deg, rdeg)
                        self.mark_camera_turned("stuck_3d_escape")
                        self._grab_frame(ctx)
                st["stage"] = "jump"
                if self.log:
                    self.log("[GlobalRoute] STUCK_3D_ESCAPE 识别低矮障碍"
                             "（low=%.2f open=%.2f）→ 沿全局路线方向跳跃越障"
                             % (float(lo.get("lower_blocked", 0.0)),
                                float(lo.get("upper_open", 0.0))))

        if st.get("stage") == "jump":
            attempt = int(st.get("jumps_done", 0))
            if (not self.stuck_jump_escape_enabled
                    or attempt >= self.stuck_jump_max_attempts):
                st["jump_exhausted"] = True
                st["stage"] = "orient"
                return True, None
            jump_keys = (["w"], ["w", "a"], ["w", "d"])[attempt % 3]
            pre = _ctx_frame(ctx)
            try:
                pre = pre.copy() if hasattr(pre, "copy") else pre
            except Exception:                        # noqa: BLE001
                pass
            act(ctx, "全局路线：低矮障碍跳跃越障 %s+space（%d/%d）"
                % ("+".join(jump_keys), attempt + 1, self.stuck_jump_max_attempts),
                ready.get("motion", False),
                _jump_move_keys, ctx, jump_keys, self.stuck_jump_hold_sec)
            self._grab_frame(ctx)
            st["jumps_done"] = attempt + 1
            motion = {}
            if measure_step_motion is not None:
                try:
                    motion = measure_step_motion(
                        pre, _ctx_frame(ctx),
                        min_flow_px=self.stuck_3d_min_flow_px) or {}
                except Exception:                    # noqa: BLE001
                    motion = {}
            if (self.stuck_3d_door_check_after_step_enabled
                    and motion.get("valid")
                    and self._try_stuck_3d_door(ctx, now, act, ready, None, st,
                                                refresh=True)):
                self._finish_stuck_3d_escape("door_opened")
                return True, None
            lo_after = self._check_low_obstacle(ctx)
            still_low = bool(
                lo_after.get("valid") and lo_after.get("is_low_obstacle"))
            if motion.get("valid") and motion.get("moved"):
                st["jump_moved_steps"] = int(st.get("jump_moved_steps", 0)) + 1
                if not still_low or int(st["jumps_done"]) >= self.stuck_jump_max_attempts:
                    self._finish_stuck_3d_escape("jump_escaped")
                return True, None
            if not motion.get("valid"):
                self._finish_stuck_3d_escape("jump_no_frame")
                return True, None
            if int(st["jumps_done"]) >= self.stuck_jump_max_attempts:
                st["jump_exhausted"] = True
                st["stage"] = "orient"
            return True, None

        if st.get("stage") == "orient":
            # ① 首次：按 2D 净空地图给出的最开阔方向调镜头（大角度才转）。
            if not st.get("map_turn_applied"):
                st["map_turn_applied"] = True
                deg = float(st.get("map_turn_deg") or 0.0)
                if abs(deg) >= 12.0:
                    act(ctx, "全局路线：3D 逃生地图净空转向 %.0f°" % deg,
                        ready.get("motion", False),
                        _motion(ctx).turn_deg, deg)
                    self.mark_camera_turned("stuck_3d_escape")
                    self._grab_frame(ctx)
            # ② 光流探测失败后的补转角（±75/135 轮换）。
            extra = float(st.get("extra_yaw_deg") or 0.0)
            if abs(extra) >= 1.0:
                act(ctx, "全局路线：3D 逃生补转 %.0f°" % extra,
                    ready.get("motion", False),
                    _motion(ctx).turn_deg, extra)
                st["extra_yaw_deg"] = 0.0
                self.mark_camera_turned("stuck_3d_escape")
                self._grab_frame(ctx)
            # ③ 5 扇区地板/障碍物打分：正前贴脸 → 先小退，再转向最佳扇区。
            fs = {}
            if analyze_free_space is not None:
                try:
                    fs = analyze_free_space(
                        _ctx_frame(ctx),
                        center_blocked_th=self.stuck_3d_center_blocked_th,
                        estimator=self._obstacle_estimator) or {}
                except Exception as e:               # noqa: BLE001
                    fs = {}
                    if self.log:
                        self.log("[GlobalRoute] 3D 逃生扇区打分异常：%r" % (e,))
            if fs.get("valid") and fs.get("center_blocked"):
                if not st.get("backoff_done") and self.stuck_3d_backoff_sec > 0:
                    act(ctx, "全局路线：3D 逃生后退脱离贴脸",
                        ready.get("motion", False),
                        _hold_keys, ctx, ["s"], self.stuck_3d_backoff_sec)
                    st["backoff_done"] = True
                    self._grab_frame(ctx)
                turn = float(fs.get("best_turn_deg") or 0.0)
                if abs(turn) < 10.0:
                    turn = (60.0, -60.0, 120.0)[
                        int(st.get("probes_done", 0)) % 3]
                act(ctx, "全局路线：3D 逃生转向最佳扇区 %.0f°" % turn,
                    ready.get("motion", False),
                    _motion(ctx).turn_deg, turn)
                self.mark_camera_turned("stuck_3d_escape")
                self._grab_frame(ctx)
            # ★ b27（D006 可回退）：转向/后退重抓帧后、迈步前补查一次最新帧门提示。
            #   19:09:38 局 `STUCK_3D_ESCAPE` 左转 -14° 后正前贴门弹 indoor_shut，
            #   旧版只在进函数顶部查过一次 → 直接重开图错失开门。
            if self.stuck_3d_door_check_after_step_enabled \
                    and self._try_stuck_3d_door(
                        ctx, now, act, ready, None, st, refresh=True):
                return True, None
            pre = _ctx_frame(ctx)
            try:
                pre = pre.copy() if hasattr(pre, "copy") else pre
            except Exception:                        # noqa: BLE001
                pass
            st["pre_step_frame"] = pre
            st["stage"] = "step"
            return True, None

        if st.get("stage") == "step":
            act(ctx, "全局路线：3D 逃生前探 %.2fs" % self.stuck_3d_step_sec,
                ready.get("motion", False),
                _hold_keys, ctx, ["w"], self.stuck_3d_step_sec)
            self._grab_frame(ctx)
            motion = {}
            if measure_step_motion is not None:
                try:
                    motion = measure_step_motion(
                        st.get("pre_step_frame"), _ctx_frame(ctx),
                        min_flow_px=self.stuck_3d_min_flow_px) or {}
                except Exception as e:               # noqa: BLE001
                    motion = {}
                    if self.log:
                        self.log("[GlobalRoute] 3D 逃生光流验证异常：%r" % (e,))
            st["probes_done"] = int(st.get("probes_done", 0)) + 1
            # ★ b27（D006 可回退）：前探 W 并重抓帧后，贴门弹 indoor_shut 时当场
            #   按 F，直接以 door_opened 收尾——本拍 F 已发出，下一拍 NAV_OPEN
            #   重开图时门正好打开；不再盲转 ±75° 把角色带歪（19:09:38 实拍）。
            if (self.stuck_3d_door_check_after_step_enabled
                    and motion.get("valid")
                    and self._try_stuck_3d_door(ctx, now, act, ready, None, st,
                                                refresh=True)):
                self._finish_stuck_3d_escape("door_opened")
                return True, None
            if motion.get("valid") and motion.get("moved"):
                st["moved_steps"] = int(st.get("moved_steps", 0)) + 1
                # 深进模式（窄道/同点）：至少真走 2 步，避免刚离墙又落回同一卡点。
                if (st.get("deep_retreat")
                        and int(st["moved_steps"]) < 2
                        and int(st["probes_done"]) < self.stuck_3d_max_probes):
                    st["stage"] = "orient"
                    return True, None
                self._finish_stuck_3d_escape("moved")
                return True, None
            if not motion.get("valid"):
                self._finish_stuck_3d_escape("step_no_frame")
                return True, None
            # valid but not moved（按键空转）：先查低矮障碍可否跳跃越过；否则换角度再试。
            if (self.stuck_jump_escape_enabled
                    and self.stuck_jump_max_attempts > 0
                    and not st.get("jump_exhausted")
                    and int(st.get("jumps_done", 0)) < self.stuck_jump_max_attempts):
                lo_step = self._check_low_obstacle(ctx)
                if lo_step.get("valid") and lo_step.get("is_low_obstacle"):
                    st["stage"] = "jump"
                    if self.log:
                        self.log("[GlobalRoute] STUCK_3D_ESCAPE 前探受阻且前方为低矮障碍 → 切跳跃越障")
                    return True, None
            if int(st["probes_done"]) >= self.stuck_3d_max_probes:
                self._finish_stuck_3d_escape("max_probes")
                return True, None
            st["extra_yaw_deg"] = (75.0, -75.0, 135.0)[
                (int(st["probes_done"]) - 1) % 3]
            st["stage"] = "orient"
            return True, None

        # 未知 stage：防御性收尾，绝不让相位永久悬挂。
        self._finish_stuck_3d_escape("bad_stage")
        return True, None

    def _finish_stuck_3d_escape(self, reason="done"):
        """收尾：作废镜头向量、清卡死计时 → 重开图继续原目标（不丢目标）。"""
        self._stuck_3d_state = None
        self.mark_camera_turned("stuck_3d_escape")
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_box_hist = []
        self._need_goal = True
        self.phase = NAV_OPEN
        if self.log:
            self.log("[GlobalRoute] STUCK_3D_ESCAPE 结束（%s）→ 重开图继续原目标"
                     % reason)

    def _recovery_esc_key(self):
        """清 UI 用的 esc 键名：优先跟随 `nav.brain()`（`close_key_fallback`）。"""
        try:
            from core import nav as _nav
            return str(getattr(_nav.brain(), "esc_key", "esc") or "esc")
        except Exception:                            # noqa: BLE001
            return "esc"

    def _open_map_blind_key(self):
        """降级盲走的下一拍按键：按 w/d/s/a 轮换（跨次保留下标，不来回顶同一堵墙）。"""
        keys = ("w", "d", "s", "a")
        key = keys[int(self._open_map_blind_idx) % len(keys)]
        self._open_map_blind_idx = int(self._open_map_blind_idx) + 1
        return key

    def _open_map_recovery(self, ctx, now, act, ready):
        """★★★ 2026-12-13 P0（D006 可回退）：`open_map_failed` 专用恢复链 ★★★

        背景（`2026-12-13.jsonl` 11:12:43~45，当日 63 局 57 成 6 败全部同一条链）：
        `STUCK_3D_ESCAPE` 收尾 → NAV_OPEN 连按 3 次 G 全部「0.8s 内没等到地图闸」→
        `定位失败 #1/#2/#3：open_map_failed` → **只按次数退避** 6s → 醒来同一姿势
        再开图 → 再失败，整局在 40px 带内打转，背包 0，结算判「迷失」。

        「按 G 无效」的真实成因不是「等得不够久」，而是：
          ① **残留界面吞键**（设置页/背包/结算弹窗/死亡镜头盖住画面 ⇒ G 被吃）；
          ② **图其实开着、只是模板闸读不出**（幂等开图会直接放行，但 `_map_open`
             缓存是 False，后续相位按「没开」处理，来回空转）。
        这两类都不是「退避」能治的 ⇒ 按连续失败次数分级处置：

        | 次数 | 动作 | 开关 |
        |---|---|---|
        | 1 | 清 UI：图开着先闭环关图（关不掉按 esc_key）→ 点一次安全光标位 | `open_map_recovery_clear_ui_enabled` |
        | 2 | 等 `guard_sec` 地图闸窗口 → 转 `alt_turn_deg` 后**长按** G（换开图方式） | `open_map_recovery_alt_method_enabled` |
        | 3+ | 降级**不依赖开图**：确认图已关 → 轮换 w/d/s/a 盲走 `blind_sec`，日志明写「已降级」 | `open_map_recovery_blind_walk_enabled` |

        ⚠️ 所有输入都走 `act()` 权限闸（不新造底层输入）；`time.sleep` 只用于等闸窗口。
        ⚠️ 盲走前**必须**确认地图已关 —— 关不掉就跳过本拍（绝不在全览图上按住 WASD 拖动）。
        返回 dict 说明本拍做了什么（测试断言用）；未做任何事返回 `{}`。
        """
        self._open_map_fail_streak = int(self._open_map_fail_streak) + 1
        n = int(self._open_map_fail_streak)
        rd = dict(ready or {})
        done = {}
        # 盲走轮换下标跨次保留：连着降级时换方向，不来回顶同一堵墙。
        # ---- 3 次及以上：降级盲走（不依赖开图）----
        # 降级盲走有上限（`blind_steps`），用完就不再自己挪，只报日志等退避/兜底。
        if (n >= 3 and self.open_map_recovery_blind_walk_enabled
                and self.open_map_recovery_blind_sec > 0
                and int(self._open_map_blind_used)
                < int(self.open_map_recovery_blind_steps)):
            if self._map_open:
                try:
                    closed = bool(self._close_map(ctx, act))
                except Exception:                    # noqa: BLE001
                    closed = False
                if not closed:
                    if self.log:
                        self.log("[GlobalRoute] 开图失败已降级盲走，但地图关不掉"
                                 " → 本拍跳过盲走（绝不在全览图上按 WASD）")
                    return done
            key = self._open_map_blind_key()
            label = ("全局路线：开图失败降级盲走 %s %.2fs（第 %d 次开图失败，"
                     "已不依赖开图）" % (key, self.open_map_recovery_blind_sec, n))
            ok = bool(act(ctx, label, rd.get("motion", False), _hold_keys, ctx,
                          [key], self.open_map_recovery_blind_sec))
            if ok:
                self._open_map_blind_used = int(self._open_map_blind_used) + 1
                self.mark_camera_turned("open_map_recovery_blind")
                self._need_goal = True
                self._target_t0 = 0.0
                self.phase = NAV_OPEN
                done["blind"] = key
            if self.log:
                self.log("[GlobalRoute] 开图失败恢复：第 %d 次 → 已降级**不依赖开图**"
                         "的盲走 %s %.2fs（%s，本局已用 %d/%d 步）"
                         % (n, key, self.open_map_recovery_blind_sec,
                            "已执行" if ok else "动作未放行",
                            int(self._open_map_blind_used),
                            int(self.open_map_recovery_blind_steps)))
            return done
        if n >= 3:
            # 降级盲走预算用完（或该开关关闭）：不再自己挪窝，交通用退避/Explore 兜底，
            # 但**明确打一行**说明本局已降级到极限，便于真机复跑判读。
            if self.log:
                self.log("[GlobalRoute] 开图失败恢复：第 %d 次，降级盲走预算已用尽"
                         "（%d/%d）→ 本拍只退避，不再自行挪窝"
                         % (n, int(self._open_map_blind_used),
                            int(self.open_map_recovery_blind_steps)))
            return done
        # ---- 第 2 次：等闸窗口 + 换一种开图方式（长按 G，先转镜头）----
        if n == 2 and self.open_map_recovery_alt_method_enabled:
            if self.open_map_recovery_guard_sec > 0:
                time.sleep(self.open_map_recovery_guard_sec)
            deg = float(self.open_map_recovery_alt_turn_deg)
            if abs(deg) >= 1.0:
                try:
                    act(ctx, "全局路线：开图失败换法预转镜头 %+.0f°" % deg,
                        rd.get("motion", False), _motion(ctx).turn_deg, deg)
                    self.mark_camera_turned("open_map_recovery_alt")
                except Exception:                    # noqa: BLE001
                    pass
            key = "g"
            try:
                from core import nav as _nav
                key = str(getattr(_nav.brain(), "open_key", "g") or "g")
            except Exception:                        # noqa: BLE001
                key = "g"
            hold_ms = int(self.open_map_recovery_alt_hold_ms)
            try:
                act(ctx, "全局路线：开图失败换法长按开图(%s %dms)" % (key, hold_ms),
                    rd.get("nav_map", False), ctx.inp.key_tap, key,
                    hold_ms=hold_ms)
                done["alt_hold"] = hold_ms
            except Exception as e:                   # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 换法长按开图异常：%r" % (e,))
            # 长按若真的把图打开了，当场认账，别让下一拍再点按一次（那会把图关掉）。
            opened = False
            try:
                from core import nav as _nav
                opened = _nav.map_is_open(ctx) is True
            except Exception:                        # noqa: BLE001
                opened = False
            if opened:
                self._map_open = True
                self._needs_reopen = False
                self._opened_at = self.clock()
                self.phase = NAV_OPEN_WAIT
                done["opened"] = True
                self._open_map_fail_streak = 0
                if self.log:
                    self.log("[GlobalRoute] 开图失败恢复：换法（转 %+.0f° + 长按 %s "
                             "%dms）后地图闸已开 → 直接进 NAV_OPEN_WAIT"
                             % (deg, key, hold_ms))
            elif self.log:
                self.log("[GlobalRoute] 开图失败恢复：第 2 次 → 等闸 %.2fs 后换法"
                         "（转 %+.0f° + 长按 %s %dms），图仍未开"
                         % (self.open_map_recovery_guard_sec, deg, key, hold_ms))
            return done
        # ---- 第 1 次（或换法开关关闭时）：清 UI ----
        if self.open_map_recovery_clear_ui_enabled:
            closed = None
            if self._map_open:
                try:
                    closed = bool(self._close_map(ctx, act))
                except Exception:                    # noqa: BLE001
                    closed = False
            if closed is False:
                # 闭环关不掉 ⇒ 再按一次 esc（残留界面最常见的出口）。
                esc = self._recovery_esc_key()
                try:
                    act(ctx, "全局路线：开图失败清 UI 按 %s" % esc,
                        rd.get("nav_map", False), ctx.inp.key_tap, esc)
                    done["esc"] = esc
                except Exception:                    # noqa: BLE001
                    pass
            # 点一次屏幕空白（安全光标位，`_open_map` 收尾也是这个点）：
            # 用来顶掉「点任意区域继续」这类透明遮罩，绝不在关键按钮上盲点。
            try:
                x, y = self.cursor_safe_xy
                act(ctx, "全局路线：开图失败清 UI 点空白 (%d,%d)" % (int(x), int(y)),
                    rd.get("nav_map", False), ctx.inp.tap, x, y,
                    hold_ms=60, human=False)
                done["blank_tap"] = (x, y)
            except Exception as e:                   # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 清 UI 点空白异常：%r" % (e,))
            if self.log:
                self.log("[GlobalRoute] 开图失败恢复：第 %d 次 → 清 UI"
                         "（图开着=%s，闭环关图=%s，esc=%s，点空白=%s）"
                         % (n, self._map_open, closed,
                            done.get("esc"), done.get("blank_tap")))
        return done

    def _after_locate_failure(self, now, reason="", *, ctx=None, act=None,
                              ready=None):
        if self.log:
            self.log("[GlobalRoute] 定位失败 #%d：%s"
                     % (int(self.fail_counts.get("locate", 0)), reason or "unknown"))
        # ★ 2026-12-13 P0（D006 可回退）：`open_map_failed` **专用恢复链**。
        #   通用退避只按次数等一会儿，而「按 G 无效」多半是残留界面吞键或图其实已开，
        #   等完回来同一个姿势必然再失败（12-13 六局失败的同一闭环）。这里按连续
        #   失败次数分级处置，且**照旧**往下走通用退避逻辑，不改变原有兜底。
        if self.open_map_recovery_enabled:
            is_open_fail = (
                str(reason) == "open_map_failed"
                or (self.view_unknown_loop_recovery_enabled
                    and str(reason) == "view_unknown_loop")
            )
            if is_open_fail and act is not None:
                try:
                    self._open_map_recovery(ctx, now, act, ready or {})
                except Exception as e:               # noqa: BLE001
                    if self.log:
                        self.log("[GlobalRoute] 开图失败恢复链异常：%r" % (e,))
            elif not is_open_fail:
                # ★ 别的定位错误说明 G 是有效的（图确实开出来了），连续计数作废。
                #   这里**不要求** act/ctx —— `_after_locate_failure` 的其它调用点
                #   本来就不带动作，若一并放过会让 streak 跨相位无限累积。
                self._open_map_fail_streak = 0
        if self.fail_counts["locate"] >= 3:
            self.phase = FALLBACK_COOLDOWN
            self._fallback_until = now + self.locate_fallback_sec
            # ★ 2026-12-04 Step6 P0：累计「连续进入退避」轮数，供脱盲小步节流。
            self._locate_cooldown_streak += 1
            self.fail_counts["locate"] = 0
            self._screen_fallback_count = 0
            # ★ 2026-12-07 b35 P0-4（D006 可回退）：进入退避同时清粗定位连续计数，
            #   防止退避结束后首帧立刻再撞上限连吃二次 6s 死等。
            if self.approx_prior_reset_on_cooldown_enabled:
                self._approx_prior_count = 0
            if self.log:
                self.log("[GlobalRoute] 连续定位失败 3 次 → 退避 %.1fs，交 Explore 兜底"
                         % self.locate_fallback_sec)

    def _skip_target(self, now, reason, *, ctx=None, act=None, ready=None,
                     percept=None):
        """单目标超时/不可达：记为失败并立刻换下一个，不再无限绕。

        ★ 2026-11-28 缺陷 5：撤离期（或目标就是 exit）绝不把 `"exit"` 写进
          `_failed` / 换回搜刮目标 —— 直接转 `_handle_evac_stuck` 做有界脱困。
        """
        tid = (self._target or {}).get("id", "?")
        # 绿3.5 任一航点卡死/超时：先强制走唯一出入口，出口仍卡死才放弃本房。
        if self._green35_active and self._green35_handle_skip(now, reason):
            return True, None
        if self._evac_mode or tid == "exit":
            return self._handle_evac_stuck(ctx, now, act, ready, percept, reason)
        # ★ 201209 三层避障（Batch 3A · D006）：非撤离的卡死跳过记下发生点，
        #   下一目标若在同点（<= stuck_3d_same_spot_px）再次卡死，第一拍即升级
        #   深度 3D 脱困，防「跳过 A → B 原地又卡 → 连环空转」。
        if reason == "stuck":
            _lo = getattr(self, "_last_obs", None)
            try:
                _sx = float(_lo["x"])
                _sy = float(_lo["y"])
            except (TypeError, KeyError, ValueError, IndexError):
                _sx = _sy = None
            if _sx is not None:
                self._last_stuck_skip_xy = (_sx, _sy)
                self._same_spot_skip_count = int(
                    getattr(self, "_same_spot_skip_count", 0)) + 1
        # ★ 2026-12-04 215651（D006 可回退）：同点连续跳过 ≥3 个锚点 → 熔断，不再跳过；
        #   清动态阻塞圆 + 置一次性标志，下一次卡死强制带转角 3D 逃生
        #   （防巡检清单被连环 same_spot 2 分钟烧光）。False = 旧连环跳过。
        if (self.same_spot_cascade_break_enabled
                and reason == "stuck"
                and int(getattr(self, "_same_spot_skip_count", 0) or 0) >= 3):
            self._same_spot_skip_count = 0
            nav = getattr(self, "_navigator", None)
            if nav is not None and hasattr(nav, "dynamic_blocked"):
                nav.dynamic_blocked = []
            self._escape_force_turn_once = True
            self._stuck_replans = 0
            self._stuck_anchor = None
            self._need_goal = True
            self._target_t0 = 0.0
            self.phase = NAV_OPEN if not self._map_open else NAV_WALK
            if self.log:
                self.log("[GlobalRoute] 同点连环跳过熔断 → 清障+强制带转角逃生一次")
            return True, None
        self._failed[tid] = reason
        xy = self._target_xy()
        self._visited.append(xy)
        if xy is not None and self._is_map_chest_target():
            self._visited_chests.append(xy)
            # ★ 2026-12-05 fix012126（D006）：插队紫箱最终失败未开箱 → 归还名额。
            self._release_quota_slot(xy=xy, tid=tid, confirmed=False)
        if self.log:
            self.log("[GlobalRoute] 目标 %s 跳过(%s)，换下一个" % (tid, reason))
        self._target_t0 = 0.0
        self._next_target()
        return True, None

    def _target_failed(self, now, reason, *, ctx=None, act=None, ready=None,
                       percept=None):
        tid = (self._target or {}).get("id", "?")
        # ★★★ 2026-12-06（b18 · D006 可回退）：**标定死锁先脱离，不原地重试**。
        #   事故见 `config.GLOBAL_ROUTE.calib_deadlock_breakout_enabled` 注释：
        #   四探针位移不足 ⇒ calibration_failed；旧链只在原地 `_need_goal=True`，
        #   同点重试两次后仍死，最后 6 轮撤离脱困也无效 → 00:39:59 收工。
        #   ⇒ 同点连续第 2 次 calibration_failed 时先长后退/转身前移（**不记 retry**）。
        if (self.calib_deadlock_breakout_enabled
                and str(reason) == "calibration_failed"
                and ctx is not None and act is not None
                and self._calib_breakout(now, ctx, act, ready, percept,
                                         reason=reason)):
            return True, None
        max_retries = (self.room_loop_max_target_retries
                       if self.room_loop and not self._is_map_chest_target()
                       and not self._evac_mode and tid != "exit"
                       else self.max_target_retries)
        self._retry[tid] = int(self._retry.get(tid, 0)) + 1
        if self.log:
            self.log("[GlobalRoute] 目标 %s 失败(%s) 第 %d/%d 次"
                     % (tid, reason, self._retry[tid], max_retries))
        if self._retry[tid] >= max_retries:
            # ★ 缺陷 5：撤离期 exit 用完重试也不许丢目标/回去搜刮，交撤离脱困。
            if self._green35_active and self._green35_handle_skip(now, reason):
                return True, None
            if self._evac_mode or tid == "exit":
                return self._handle_evac_stuck(ctx, now, act, ready, percept,
                                               reason)
            self._failed[tid] = reason
            xy = self._target_xy()
            self._visited.append(xy)
            if xy is not None and self._is_map_chest_target():
                self._visited_chests.append(xy)
                # ★ 2026-12-05 fix012126（D006）：未开箱重试耗尽 → 归还名额。
                self._release_quota_slot(xy=xy, tid=tid, confirmed=False)
            self._next_target()
        self._need_goal = True
        self._target_t0 = 0.0
        self.phase = NAV_OPEN if not self._map_open else NAV_WALK
        return True, None

    def _calib_breakout(self, now, ctx, act, ready, percept, reason="calibration_failed"):
        """b18：同一目标同点连续 2 次 `calibration_failed` → **强制脱离再标定**。

        返回 True = 已执行一轮脱离（调用方直接 return，**不计入 `_retry`**）；
        False = 只记账 / 已到上限，交回原失败链（连夜重试 + 撤离 6 轮兜底不变）。

        ⚠️ 只在 `calib_deadlock_breakout_enabled=True` 时被调用（D006 总闸）。
        """
        tid = (self._target or {}).get("id", "?")
        # 同点判据优先用**玩家观测位置**（`_last_obs` 是 MapAlign 读到的世界坐标），
        # 读不到才退回目标坐标 —— 注意目标坐标只能判"同目标"，不能判"同点"。
        obs = getattr(self, "_last_obs", None) or {}
        if obs.get("ok") and obs.get("x") is not None and obs.get("y") is not None:
            try:
                xy = (float(obs["x"]), float(obs["y"]))
            except (TypeError, ValueError):
                xy = self._target_xy()
        else:
            xy = self._target_xy()
        st = getattr(self, "_calib_dead", None)
        if not isinstance(st, dict) or st.get("tid") != tid:
            st = {"tid": tid, "spot": xy, "n": 0, "breaks": 0}
            self._calib_dead = st
        # 同点判据：位置读得到就比 ≤calib_deadlock_px；读不到（exit 无 xy）按同目标
        # 连续次数计 —— 标定失败本身就说明位置不可信，连续两次即视作死锁。
        if xy is not None and st.get("spot") is not None:
            try:
                same = math.hypot(
                    float(xy[0]) - float(st["spot"][0]),
                    float(xy[1]) - float(st["spot"][1])) <= float(self.calib_deadlock_px)
            except (TypeError, ValueError, IndexError):
                same = False
        else:
            same = True
        st["n"] = (int(st.get("n", 0)) + 1) if same else 1
        st["spot"] = xy
        if st["n"] < 2:
            if self.log:
                self.log("[GlobalRoute] 目标 %s 标定失败同点第 %d 次（≤%.0fpx）→ "
                         "先记账，下一次再强脱离"
                         % (tid, st["n"], self.calib_deadlock_px))
            return False
        if int(st.get("breaks", 0)) >= int(self.calib_breakout_max):
            if self.log:
                self.log("[GlobalRoute] 目标 %s 标定死锁已强脱离 %d/%d 次仍失败 → "
                         "落回原失败链"
                         % (tid, int(st.get("breaks", 0)),
                            self.calib_breakout_max))
            return False
        st["breaks"] = int(st.get("breaks", 0)) + 1
        st["n"] = 0
        r = int(st["breaks"])
        dur = max(0.0, float(self.calib_breakout_sec))
        rd = dict(ready or {})
        if self._map_open and ctx is not None and callable(act):
            try:
                self._close_map(ctx, act)
            except Exception as e:                    # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 标定死锁脱困关图异常：%r" % (e,))
        # ★ 2026-12-16 b39（D006 可回退）：Loot 漏按 ESC 时角色会被交互锁死在原地；
        #   若真帧仍有「取消 ESC」提示（r>=1）或已连续标定死锁 r>=2，先按 ESC 解冻并防误开设置页。
        if (self.calib_deadlock_esc_enabled
                and reason == "calibration_failed"
                and int(st.get("esc_tries", 0)) < int(self.calib_deadlock_esc_max)
                and ctx is not None and callable(act)):
            has_cancel_esc = False
            try:
                import numpy as _np
                from core import hud as _hud
                _f = _ctx_frame(ctx)
                if isinstance(_f, _np.ndarray) and _f.size > 0:
                    has_cancel_esc = _hud.pickup_has_cancel_esc(
                        _hud.PickupReader().read(_f))
            except Exception:                        # noqa: BLE001
                has_cancel_esc = False
            if has_cancel_esc or r >= 2:
                ok_esc = act(ctx, "全局路线：标定死锁按ESC解冻(%s)" % tid,
                             bool(rd.get("interact", False)),
                             ctx.inp.key_tap, "esc")
                if ok_esc:
                    st["esc_tries"] = int(st.get("esc_tries", 0)) + 1
                    try:
                        import numpy as _np
                        from core import hud as _hud
                        if self.settle_sec > 0:
                            time.sleep(min(0.25, self.settle_sec))
                        self._grab_frame(ctx)
                        _f2 = _ctx_frame(ctx)
                        if isinstance(_f2, _np.ndarray) and _f2.size > 0:
                            sr = _hud.SettingsPageReader().read(_f2)
                            if isinstance(sr, dict) and sr.get("found"):
                                act(ctx, "全局路线：误触ESC打开设置页→再按ESC关闭",
                                    bool(rd.get("interact", False)),
                                    ctx.inp.key_tap, "esc")
                    except Exception:                # noqa: BLE001
                        pass
        # ★ 2026-12-13 P1（D006 可回退）：脱困手段扩展，但 **r=1 / r=2 逐字节不变**。
        #   r=1 长后退 s（旧）｜r=2 转身 ±90° + 前移 w（旧）
        #   r=3 斜向滑墙 s+a / s+d（新，`calib_breakout_diag_enabled`，关=旧长后退）
        #   r>=4 180° 掉头长走 w（新，`calib_breakout_uturn_enabled`，关=旧转身前移）
        use_diag = (r == 3 and self.calib_breakout_diag_enabled)
        use_uturn = (r >= 4 and self.calib_breakout_uturn_enabled)
        if use_diag:
            # 墙角贴死时直线动不了，斜向能顺墙滑开。左/右按死点 x 交替，同一局连撞换边。
            try:
                _spot = st.get("spot") or ()
                side = "a" if (int(float(_spot[0])) % 2 == 0) else "d"
            except (TypeError, IndexError, ValueError):
                side = "a"
            keys = ["s", side]
            act(ctx, "全局路线：标定死锁斜向滑墙 %s %.1fs（%s）"
                % ("+".join(keys), dur, tid),
                rd.get("motion", False), _hold_keys, ctx, keys, dur)
            self.mark_camera_turned("calib_deadlock_diag")
            how = "斜向滑墙 %s %.1fs" % ("+".join(keys), dur)
        elif use_uturn:
            # 死点被塞在死角/回字形里时只有掉头才能离开；先转身再长走，不面朝墙推。
            deg = 180.0
            act(ctx, "全局路线：标定死锁掉头 %+.0f°（%s）" % (deg, tid),
                rd.get("motion", False), _motion(ctx).turn_deg, deg)
            act(ctx, "全局路线：标定死锁掉头长走 %.1fs（%s）" % (dur, tid),
                rd.get("motion", False), _hold_keys, ctx, ["w"], dur)
            self.mark_camera_turned("calib_deadlock_uturn")
            how = "掉头 %+.0f° + 长走 w %.1fs" % (deg, dur)
        elif r % 2 == 1:
            # 奇数轮：长后退（脱离贴墙/贴门框的死点；比 0.35s 探针长 3.4 倍）
            act(ctx, "全局路线：标定死锁长后退 %.1fs（%s）" % (dur, tid),
                rd.get("motion", False), _hold_keys, ctx, ["s"], dur)
            self.mark_camera_turned("calib_deadlock_back")
            how = "长后退 s %.1fs" % dur
        else:
            # 偶数轮：转 ±90° 再前移（换一个方向离开死点）
            deg = 90.0 if (r // 2) % 2 == 1 else -90.0
            act(ctx, "全局路线：标定死锁转身 %+.0f°（%s）" % (deg, tid),
                rd.get("motion", False), _motion(ctx).turn_deg, deg)
            act(ctx, "全局路线：标定死锁前移 %.1fs（%s）" % (dur, tid),
                rd.get("motion", False), _hold_keys, ctx, ["w"], dur)
            self.mark_camera_turned("calib_deadlock_turn")
            how = "转身 %+.0f° + 前移 w %.1fs" % (deg, dur)
        self._need_goal = True
        self._target_t0 = 0.0
        self.phase = NAV_OPEN
        if self.log:
            self.log("[GlobalRoute] 标定死锁 %s（%s）：第 %d/%d 次强脱离 → %s；"
                     "作废旧标定，重开图重标定（不计 retry）"
                     % (tid, reason, r, self.calib_breakout_max, how))
        return True

    def _handle_evac_stuck(self, ctx, now, act, ready, percept, reason):
        """撤离期 exit 卡死脱困（PC 禁回退旧移动端雷达链 / D006 可回退两轮）。

        - `pc_exit_return_enabled and evac_pc_no_legacy_handoff`（PC 默认）：
          清零局部阻塞圆并执行多向脱困位移 / 关图转身前移重标定，持续用 A* 走 exit，
          满 `evac_pc_stuck_max_rounds` 轮后重置轮次开启新一轮脱困，绝不交旧移动端 MapNav/Extract。
        - 回退模式（D006 False）：第 1 轮重标定，第 2 轮已见「导航至出口」交 MapNav 否则 Extract。
        ★ 无论哪种模式都绝不调用 `_parse_targets()`，exit 不会被丢回搜刮队列。
        """
        self._evac_stuck_rounds = int(getattr(self, "_evac_stuck_rounds", 0)) + 1
        self._stuck_replans = 0
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_origin = None
        self._stuck_box_hist = []
        self._preserve_obstacles_next = False
        self._target_t0 = 0.0
        self._failed.pop("exit", None)
        self._retry.pop("exit", None)
        self._queue = []
        self._target = {"id": "exit", "kind": "node", "xy": None}
        self._target_spec = "exit"
        self._need_goal = True
        if self.pc_exit_return_enabled and self.evac_pc_no_legacy_handoff:
            nav = getattr(self, "_navigator", None)
            r_idx = int(self._evac_stuck_rounds)
            if nav is not None and hasattr(nav, "dynamic_blocked"):
                if (self.evac_stuck_keep_obstacles_first_round_enabled
                        and r_idx == 1):
                    nav.dynamic_blocked = (
                        list(nav.dynamic_blocked[-2:])
                        if nav.dynamic_blocked else [])
                else:
                    nav.dynamic_blocked = []
            dur = max(0.0, float(self.stuck_side_step_sec))
            rd = dict(ready or {})
            if ctx is not None and callable(act):
                if r_idx % 2 == 1:
                    esc_choices = (["s", "a"], ["s", "d"], ["w", "a"], ["w", "d"])
                    ek = esc_choices[((r_idx - 1) // 2) % len(esc_choices)]
                    act(ctx, "全局路线：撤离脱困位移 %s" % "+".join(ek),
                        rd.get("motion", False), _hold_keys, ctx, ek, dur)
                    self.mark_camera_turned("evac_stuck_recalib")
                    self.phase = NAV_OPEN if not self._map_open else NAV_WALK
                else:
                    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：偶数轮若已有真定位
                    #   `_last_obs` 且开图，直接升级 STUCK_3D_ESCAPE（地图净空方向 + 光流
                    #   验证），不再「盲转 ±90° + w」撞同一闭门/家具。任一条件不满足或
                    #   关图失败 → 无缝回落旧盲转逻辑（旧单测逐字节保持）。
                    _esc3d = False
                    _obs3d = (self._last_obs
                              if isinstance(self._last_obs, dict) else None)
                    if (self.evac_stuck_3d_escape_enabled
                            and self.stuck_3d_escape_enabled
                            and self._map_open
                            and _obs3d is not None
                            and _obs3d.get("ok")
                            and _obs3d.get("x") is not None
                            and _obs3d.get("y") is not None):
                        ux, uy, _dist3d = self._stuck_blocked_dir(
                            (float(_obs3d["x"]), float(_obs3d["y"])))
                        _esc3d = bool(self._begin_stuck_3d_escape(
                            ctx, now, _obs3d, act, rd, ux, uy,
                            "evac_stuck", deep_retreat=False))
                    if not _esc3d:
                        if self._map_open:
                            self._close_map(ctx, act)
                        deg = 90.0 if (r_idx // 2) % 2 == 1 else -90.0
                        act(ctx, "全局路线：撤离脱困转身 %+.0f°" % deg,
                            rd.get("motion", False), _motion(ctx).turn_deg, deg)
                        act(ctx, "全局路线：撤离脱困前移",
                            rd.get("motion", False), _hold_keys, ctx, ["w"], dur)
                        self.mark_camera_turned("evac_stuck_turn")
                        self.phase = NAV_OPEN
            else:
                self.mark_camera_turned("evac_stuck_recalib")
                self.phase = NAV_OPEN if not self._map_open else NAV_WALK
            if self._evac_stuck_rounds >= self.evac_pc_stuck_max_rounds:
                if self.log:
                    self.log("[GlobalRoute] PC 撤离脱困已满 %d 轮（%s）→ "
                             "禁止回退旧移动端 MapNav，清障重标定继续 A* 走 exit"
                             % (self._evac_stuck_rounds, reason))
                self._evac_stuck_rounds = 0
            elif self.log:
                self.log("[GlobalRoute] PC 撤离 exit 卡死脱困第 %d/%d 轮（%s）→ "
                         "清障脱困后继续 A* 走 exit"
                         % (r_idx, self.evac_pc_stuck_max_rounds, reason))
            return True, None
        if self._evac_stuck_rounds == 1:
            self.mark_camera_turned("evac_stuck_recalib")
            self.phase = NAV_OPEN if not self._map_open else NAV_WALK
            if self.log:
                self.log("[GlobalRoute] 撤离 exit 卡死脱困第 1 轮（%s）→ "
                         "作废旧朝向、重标定后重走 exit" % reason)
            return True, None
        nb = {}
        try:
            p = self._percept(ctx, percept)
            nb = self._safe_get(p, "nav_button", {}) or {}
        except Exception:                            # noqa: BLE001
            nb = {}
        if nb.get("found"):
            self._evac_handoff_ready = True
            self.phase = EVAC_HANDOFF
            if self.log:
                self.log("[GlobalRoute] 撤离 exit 卡死第 %d 轮（%s）→ 已见「导航至出口」，"
                         "交 MapNav" % (self._evac_stuck_rounds, reason))
            return True, "MapNav"
        if self._map_open and ctx is not None and callable(act):
            self._close_map(ctx, act)
        self.phase = EVAC_HANDOFF
        if self.log:
            self.log("[GlobalRoute] 撤离 exit 卡死第 %d 轮（%s）→ 交 Extract 兜底"
                     % (self._evac_stuck_rounds, reason))
        return True, "Extract"

    # ==================== PC 出口门 → 室外返程 → Submit ====================
    # 用户 2026-11-29 确认的真机闭环：
    #   exit 门按 F 出楼 → 开图独立核验（无「导航至出口」+ 有玩家圆形标记）→
    #   沿 y=508 直线走回最左侧准备房间（x 1270→660）→ 圆形标记消失 → 关图 → Submit。
    # ⚠️ 准备房间开图**同样是室外图**，唯一区别是 player=None；绝不能只凭无按钮盲走。
    def _exit_prompts(self, ctx, percept):
        p = self._percept(ctx, percept)
        return (self._safe_get(p, "submit", {}) or {},
                self._safe_get(p, "settle", {}) or {},
                self._safe_get(p, "door", {}) or {})

    @staticmethod
    def _grab_frame(ctx):
        """抓新帧（失败静默）：动作后必须换帧，否则下一拍读到旧画面。"""
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
        except Exception:                        # noqa: BLE001
            pass

    def _begin_exit_submit_wait(self, ctx, now, prep_room_confirmed=False):
        """进入 EXIT_SUBMIT_WAIT 的统一入口：记时 + 强制诊断帧（防散落漏抓）。"""
        self._exit_submit_t0 = float(now)
        self.phase = EXIT_SUBMIT_WAIT
        # ★ 2026-12-04 fix_140751：进入 Submit 等待即从零重试轮开始（防跨段计数）。
        # ★ 2026-12-17 Wave 2C：不清 _safebox_pitch_applied（跨 cycle 累计仰角封顶），仅清本轮对准记忆。
        self._safebox_retries = 0
        self._safebox_aim_sign = 0.0
        self._safebox_aim_recheck = 0
        if prep_room_confirmed:
            self._prep_room_confirmed = True
            self._prep_safebox_done = False
            self._safebox_t0 = 0.0
            self._safebox_sweeps = 0
            self._safebox_steps = 0
            self._safebox_f_presses = 0
            self._safebox_last_f_t = 0.0
        self._save_live_snap(ctx, "exit_submit_wait", now, force=True)

    @staticmethod
    def is_in_prep_room(map_data, panel):
        """按下 G 开图无「导航至出口」且无玩家圆点标记 → 当前处在准备房间。"""
        if not isinstance(map_data, dict) or not map_data.get("found"):
            return False
        if not isinstance(panel, dict) or "found" not in panel or panel.get("found"):
            return False
        return not bool((map_data.get("player") or {}).get("center"))

    def _read_safebox_prompt(self, frame, items=None):
        """识别准备房间「封缄柜」文字框及紧邻右侧局部 ROI 内的 F 交互徽章。"""
        if self._safebox_probe is not None:
            return dict(self._safebox_probe(frame) or {})
        empty = {"found": False, "text": None, "center": None,
                 "badge": None, "pressable": False}
        if not (hasattr(frame, "shape") and hasattr(frame, "dtype")
                and len(getattr(frame, "shape", ()) or ()) >= 2
                and frame.shape[0] >= 32 and frame.shape[1] >= 32):
            return empty
        try:
            import numpy as np
            from core import hud
            if items is None:
                if self._safebox_ocr is None:
                    self._safebox_ocr = hud.get_ocr(hud.OCR_FULLSCREEN, log=None)
                res, _ = self._safebox_ocr(np.ascontiguousarray(frame))
                items = []
                for r in (res or []):
                    box, txt = r[0], r[1]
                    xs = [pt[0] for pt in box]
                    ys = [pt[1] for pt in box]
                    items.append({"text": str(txt or ""),
                                  "cx": sum(xs) / 4.0, "cy": sum(ys) / 4.0})
            hit = None
            for it in (items or []):
                t = str(it.get("text") or "").replace(" ", "")
                cy = float(it.get("cy") or 0.0)
                if not (120.0 <= cy <= 920.0):
                    continue
                if any(k in t for k in SAFEBOX_OCR_KEYS):
                    hit = it
                    break
                # ★ b38：屏幕左缘裁字兜底。只认**恰好**「箱/柜」单字，
                #   排除完整的「修缮箱/木箱」等；cx 阈值可 D006 关闭。
                if (self.exit_safebox_partial_label_cx_px > 0.0
                        and t in SAFEBOX_OCR_PARTIAL_KEYS
                        and float(it.get("cx") or 0.0)
                        <= self.exit_safebox_partial_label_cx_px):
                    hit = it
                    break
            if hit is None:
                return empty
            sx, sy = float(hit["cx"]), float(hit["cy"])
            h, w = frame.shape[:2]
            x0 = max(0.0, (sx + 15.0) / float(w))
            x1 = min(1.0, (sx + 280.0) / float(w))
            y0 = max(0.0, (sy - 80.0) / float(h))
            y1 = min(1.0, (sy + 80.0) / float(h))
            if (x1 - x0) <= 0.02 or (y1 - y0) <= 0.02:
                br = {"found": False, "score": -1.0, "center": None, "scale": None}
            else:
                if self._safebox_badge_reader is None:
                    self._safebox_badge_reader = hud.InteractBadgeReader()
                self._safebox_badge_reader.roi = (x0, y0, x1, y1)
                br = self._safebox_badge_reader.read(frame) or {}
            return {
                "found": True,
                "text": str(hit.get("text") or ""),
                "center": (sx, sy),
                "badge": br,
                "pressable": bool(br.get("found")),
            }
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 准备房间「封缄柜」读取异常：%r" % (e,))
            return empty

    def _prep_has_loot(self, ctx, percept=None):
        """准备房间是否确有待提交战利品（背包实值或峰值达到门槛）。"""
        min_bag = float(self.exit_safebox_loot_min_bag or 0.0)
        if min_bag <= 0.0:
            return True
        bag = self._read_bag_value(ctx, percept, allow_perceive=True)
        peak = float(getattr(self, "_bag_peak", 0) or 0)
        return max(float(bag or 0), peak) >= min_bag

    def _step_prep_safebox(self, ctx, now, act, ready, percept=None):
        """已确认在准备房间但 Submit 尚未弹出：扫视找「封缄柜」→ 对准走近 → 按 F。

        ★ 2026-12-07 b30 P0-2（D006 可回退）：`percept`（可选）传入**同一帧**的感知快照时，
          优先复用 `percept.fullscreen_ocr_items()` 的共享 OCR（不再 `_grab_frame`、
          不再跑第二次 `OCR_FULLSCREEN`）。`percept=None`（既有 12 处直接调用）⇒
          逐字节旧路径：抓帧 + `_read_safebox_prompt(frame)` 自己跑 OCR。
          ⚠️ 按 F 之后的新帧 `_grab_frame` + `_exit_prompts` 复查 Submit **保持不变**
             （必须看按键后的最新画面）。
        """
        if self._safebox_t0 <= 0.0:
            self._safebox_t0 = float(now)
        if self.exit_safebox_timeout_sec > 0 \
                and (now - self._safebox_t0) >= self.exit_safebox_timeout_sec:
            self._prep_safebox_done = True
            if self.log:
                self.log("[GlobalRoute] 准备房间「封缄柜」交互超时（%.1fs），保留待产/等待 Submit"
                         % self.exit_safebox_timeout_sec)
            return None
        if self._safebox_last_f_t > 0.0 and (now - self._safebox_last_f_t) < 1.2:
            return None

        frame = None
        shared_items = None
        if (self.safebox_share_fullscreen_ocr_enabled
                and self._safebox_probe is None
                and percept is not None
                and getattr(percept, "frame", None) is not None
                and callable(getattr(percept, "fullscreen_ocr_items", None))):
            try:
                shared_items = percept.fullscreen_ocr_items()
            except Exception:                    # noqa: BLE001
                shared_items = None
            if shared_items is not None:
                frame = percept.frame

        if shared_items is not None and frame is not None:
            # ★ b30 共享路径：同一帧已有全屏 OCR 结果，零抓帧、零额外 OCR。
            sb = self._read_safebox_prompt(frame, items=shared_items)
        else:
            self._grab_frame(ctx)
            frame = _ctx_frame(ctx)
            if self._safebox_probe is None and not (
                    hasattr(frame, "shape") and hasattr(frame, "dtype")
                    and len(getattr(frame, "shape", ()) or ()) >= 2
                    and frame.shape[0] >= 32 and frame.shape[1] >= 32):
                return None
            sb = self._read_safebox_prompt(frame)
        if sb.get("found") and sb.get("pressable"):
            if self._safebox_f_presses >= self.exit_safebox_f_retries:
                self._prep_safebox_done = True
                if self.log:
                    self.log("[GlobalRoute] 准备房间已向「封缄柜」按 F %d 次仍未进 Submit"
                             "（本局零产出或已提交），停手等待" % self._safebox_f_presses)
                return None
            self._safebox_f_presses += 1
            self._safebox_last_f_t = float(now)
            self._exit_submit_t0 = float(now)
            ok = act(ctx, "全局路线：准备房间按F交互封缄柜",
                     ready.get("interact", False), ctx.inp.key_tap, "f")
            self._save_live_snap(ctx, "exit_safebox_press_f", now, force=True)
            if self.log:
                self.log("[GlobalRoute] 准备房间检出可交互「封缄柜」(%s) → 按 F（%d/%d ok=%s）"
                         % (sb.get("text"), self._safebox_f_presses,
                            self.exit_safebox_f_retries, ok))
            if self.settle_sec > 0:
                time.sleep(min(0.6, max(0.25, self.settle_sec)))
            self._grab_frame(ctx)
            submit, settle, _ = self._exit_prompts(ctx, None)
            if submit.get("found"):
                return "Submit"
            if settle.get("found"):
                return "Settle"
            return None

        if sb.get("found") and sb.get("center"):
            mid_x = (float(frame.shape[1]) / 2.0
                     if hasattr(frame, "shape") and len(getattr(frame, "shape", ()) or ()) >= 2
                     else 960.0)
            dx = float(sb["center"][0]) - mid_x
            if abs(dx) > self.exit_safebox_align_px:
                deg = max(-45.0, min(45.0, dx / max(1e-6, self.q_px_per_deg)))
                act(ctx, "全局路线：对准封缄柜（dx=%+.0fpx / %+.1f°）" % (dx, deg),
                    ready.get("motion", False), _motion(ctx).turn_deg, deg)
                self.mark_camera_turned("safebox_aim")
                if self.exit_safebox_aim_recheck_max > 0:
                    self._safebox_aim_sign = -1.0 if deg < 0.0 else 1.0
                    self._safebox_aim_recheck = int(self.exit_safebox_aim_recheck_max)
                    if self.settle_sec > 0:
                        time.sleep(min(0.25, max(0.12, self.settle_sec)))
                self._exit_submit_t0 = float(now)
                return None
            self._safebox_aim_recheck = 0
            if self._safebox_steps < self.exit_safebox_approach_steps:
                self._safebox_steps += 1
                act(ctx, "全局路线：走向封缄柜 step %d/%d"
                    % (self._safebox_steps, self.exit_safebox_approach_steps),
                    ready.get("motion", False), _hold_keys, ctx, ["w"], 0.45)
                self._exit_submit_t0 = float(now)
                return None
            self._prep_safebox_done = True
            if self.log:
                self.log("[GlobalRoute] 已走向「封缄柜」%d 步仍未现 F 徽章 → 停手等待 Submit"
                         % self._safebox_steps)
            return None

        if (self.exit_safebox_aim_recheck_max > 0
                and self._safebox_aim_recheck > 0):
            # ★ 2026-12-17 Wave 2C：对准封缄柜转向后短暂失焦先稳帧复查，不下一拍立刻 +45° 转离；
            #   第 2 次起沿原转向同向微调 +18°/-18°，再无果才恢复扫视。
            is_first_miss = (
                self._safebox_aim_recheck == int(self.exit_safebox_aim_recheck_max)
            )
            self._safebox_aim_recheck -= 1
            self._exit_submit_t0 = float(now)
            if is_first_miss:
                if self.settle_sec > 0:
                    time.sleep(min(0.20, max(0.08, self.settle_sec)))
                self._grab_frame(ctx)
                if self.log:
                    self.log("[GlobalRoute] 对准封缄柜后首帧未见 → 稳帧复查")
                return None
            deg = 18.0 * (self._safebox_aim_sign if self._safebox_aim_sign != 0.0 else 1.0)
            act(ctx, "全局路线：封缄柜失焦微调 %+.0f°" % deg,
                ready.get("motion", False), _motion(ctx).turn_deg, deg)
            self.mark_camera_turned("safebox_aim_recheck")
            return None

        if self._safebox_sweeps < self.exit_safebox_sweep_max:
            self._safebox_sweeps += 1
            act(ctx, "全局路线：准备房间扫视找封缄柜 %d/%d +45°"
                % (self._safebox_sweeps, self.exit_safebox_sweep_max),
                ready.get("motion", False), _motion(ctx).turn_deg, 45.0)
            self.mark_camera_turned("safebox_sweep")
            self._exit_submit_t0 = float(now)
            return None
        # ★ 2026-12-04 fix_140751（D006 可回退）：扫满一圈 360° 回到进门朝向仍未见
        #   「封缄柜」不再原地永久放弃——本局 x=686 刚过传送门边沿，离浮标触发半径
        #   还差 ~1 步。第 1 次朝右前封缄柜方向 w+d 移步并轻抬镜头（防低头截断浮标），
        #   第 2 次起室内正前 w；**绝不按 s** 退向身后蓝门。retry_max=0 回退单轮。
        if (self.exit_safebox_retry_max > 0
                and self._safebox_retries < self.exit_safebox_retry_max):
            self._safebox_retries += 1
            self._safebox_sweeps = 0
            self._exit_submit_t0 = float(now)
            if (self._safebox_retries == 1
                    and self.exit_safebox_retry_pitch_deg != 0.0):
                pitch = getattr(_motion(ctx), "pitch_deg", None)
                if callable(pitch):
                    p0 = float(self.exit_safebox_retry_pitch_deg)
                    if self.exit_safebox_pitch_cap_enabled:
                        if abs(self._safebox_pitch_applied) < 1e-3:
                            p_delta = p0
                            self._safebox_pitch_applied = p0
                        else:
                            p_delta = -float(self._safebox_pitch_applied)
                            self._safebox_pitch_applied = 0.0
                    else:
                        p_delta = p0
                    act(ctx, "全局路线：准备房间封缄柜重试轻抬镜头 %+.0f°"
                        % p_delta,
                        ready.get("motion", False), pitch, p_delta)
            keys = ["w", "d"] if self._safebox_retries == 1 else ["w"]
            act(ctx, "全局路线：准备房间封缄柜重试移步 %d/%d %s %.2fs"
                % (self._safebox_retries, self.exit_safebox_retry_max,
                   "+".join(keys), self.exit_safebox_retry_nudge_sec),
                ready.get("motion", False), _hold_keys, ctx, keys,
                self.exit_safebox_retry_nudge_sec)
            self._grab_frame(ctx)
            if self.log:
                self.log("[GlobalRoute] 准备房间扫视 %d 次未见「封缄柜」→ 重试 %d/%d"
                         "（%s %.2fs）"
                         % (self.exit_safebox_sweep_max, self._safebox_retries,
                            self.exit_safebox_retry_max, "+".join(keys),
                            self.exit_safebox_retry_nudge_sec))
            return None
        self._prep_safebox_done = True
        if self.log:
            self.log("[GlobalRoute] 准备房间扫视 %d 次未见「封缄柜」→ 停手等待 Submit"
                     % self._safebox_sweeps)
        return None

    def _begin_evac_native(self, now):
        """进入 EVAC_NATIVE：已点「导航至出口」并关图，开始跟雷达箭头/眼睛伺服。"""
        self._evac_native_t0 = float(now)
        self._evac_native_signal_lost_at = 0.0
        self._evac_native_last_xy = None
        self._evac_native_stall_since = 0.0
        self.phase = EVAC_NATIVE
        self._map_open = False

    def _evac_native_fallback(self, ctx, now, why):
        """原生导航超时/失信号 → 回退自研 A* 走 exit（Fix A 进展闸保底绕家具）。"""
        if self.log:
            self.log("[GlobalRoute] 撤离原生导航回退 A*（%s）" % why)
        self._save_live_snap(ctx, "evac_native_fallback", now, force=True)
        # _target 仍是 exit（request_evac 设定，EVAC_NATIVE 期间未改）；重开图走 A*。
        # _evac_native_tried 已 True ⇒ NAV_OPEN_WAIT 不会再点按钮，直接 NAV_WALK。
        self.phase = NAV_OPEN
        self._map_open = False
        self._need_goal = True

    def _tick_evac_native(self, ctx, now, act, ready, percept):
        """EVAC_NATIVE：跟「导航至出口」的雷达箭头/眼睛伺服走到门口 → 交 EXIT_DOOR。

        地图已关，**不读 canvas 位置**（_locate 需开图），也**不每拍跑 submit/settle 全屏 OCR**
        （同 EXIT_DOOR 快读教训）：只读毫秒级 door + 轻量 CV arrow/eye。到门口由 door.present
        判定；信号丢失宽限后回退 A*；硬超时兜底。途中怪追打由 tick 顶部 _maybe_fight 介入
        （EVAC_NATIVE 刻意不在 _EXIT_PHASES）。
        """
        p = self._percept(ctx, percept)
        door = self._safe_get(p, "door", {}) or {}
        # 到门口（门提示出现）→ 交既有 EXIT_DOOR 链按 F 出楼（其内才查 submit/settle）。
        if door.get("present"):
            self._begin_exit_door(now)
            self.phase = EXIT_DOOR
            if self.log:
                self.log("[GlobalRoute] 撤离原生导航到门口（door present kind=%s）→ EXIT_DOOR"
                         % door.get("kind"))
            self._save_live_snap(ctx, "evac_native_door", now, force=True)
            return True, None
        # 硬超时 → 回退 A*（Fix A 保底）。
        if (self.evac_native_timeout_sec > 0
                and now - self._evac_native_t0 >= self.evac_native_timeout_sec):
            self._evac_native_fallback(ctx, now, "timeout %.0fs"
                                       % self.evac_native_timeout_sec)
            return True, None
        arrow = self._safe_get(p, "arrow", {}) or {}
        eye = self._safe_get(p, "eye", {}) or {}
        cmd = None
        if eye.get("found"):
            cmd = max(-1.0, min(1.0, float(eye.get("dx_norm", 0.0) or 0.0)))
        elif arrow.get("found") and arrow.get("bearing") is not None:
            cmd = math.cos(math.radians(float(arrow["bearing"])))
        if cmd is None:
            # 双信号丢失：宽限内停步等恢复；超宽限回退 A* 重开图定位走剩余段。
            if self._evac_native_signal_lost_at <= 0:
                self._evac_native_signal_lost_at = now
            lost = now - self._evac_native_signal_lost_at
            if lost >= self.evac_native_signal_grace_sec:
                self._evac_native_fallback(ctx, now, "signal_lost %.1fs" % lost)
                return True, None
            try:
                _motion(ctx).stop()
            except Exception:                    # noqa: BLE001
                pass
            return True, None
        self._evac_native_signal_lost_at = 0.0
        # 伺服：cmd∈[-1,1]（正=目标在右）→ 转角 + W 前移。
        deg = cmd * self.evac_native_turn_deg
        if abs(deg) >= 1.0:
            act(ctx, "全局路线：撤离原生导航转向", ready.get("motion", False),
                _motion(ctx).turn_deg, deg)
        act(ctx, "全局路线：撤离原生导航前移", ready.get("motion", False),
            _hold_keys, ctx, ["w"], self.evac_native_step_sec)
        self._grab_frame(ctx)
        return True, None

    # ------------------------------ 紫箱「原生导航」兜底（CHEST_NATIVE · 2026-12-03 B2）
    def _chest_screen_xy(self, obs):
        """紫箱在全览面板上的点击坐标（int px）；越出面板安全区返回 None。

        优先用当前开图 `obs` 现算（全览会被拖动/重新居中，入队时的屏幕点会偏）；
        obs 或目标坐标缺失时回退紫箱建表时记下的 `screen_xy` 快照。安全区只含
        全览面板内部，绝不点面板外 UI（关图/返回/按钮区）。
        """
        sxy = None
        txy = self._target_xy()
        if isinstance(obs, dict) and txy is not None:
            try:
                scale = float(obs.get("scale") or 1.0)
                ps = obs.get("player_screen") or (960.0, 540.0)
                sxy = (float(ps[0]) + (float(txy[0]) - float(obs["x"])) * scale,
                       float(ps[1]) + (float(txy[1]) - float(obs["y"])) * scale)
            except Exception:                    # noqa: BLE001
                sxy = None
        if sxy is None:
            raw = (self._target or {}).get("screen_xy")
            if not raw or len(raw) < 2:
                return None
            sxy = (float(raw[0]), float(raw[1]))
        sx, sy = float(sxy[0]), float(sxy[1])
        if not (450.0 <= sx <= 1580.0 and 60.0 <= sy <= 940.0):
            return None
        return (int(round(sx)), int(round(sy)))

    def _restore_chest_native_pitch(self, ctx, act, ready, reason=""):
        """离开 CHEST_NATIVE 时把临时低头俯角 100% 复原，防止残留低头漂移。"""
        if abs(float(getattr(self, "_chest_native_pitch_deg", 0.0) or 0.0)) <= 1e-6:
            return False
        delta = -float(self._chest_native_pitch_deg)
        mot = _motion(ctx)
        pitch_fn = getattr(mot, "pitch_deg", None)
        self._chest_native_pitch_deg = 0.0
        if not callable(pitch_fn):
            return False
        ok = act(ctx, "全局路线：紫箱脚印导航抬头回正 %+.0f°(%s)"
                 % (delta, reason or "exit"),
                 bool((ready or {}).get("motion", False)), pitch_fn, delta)
        if self.log:
            self.log("[GlobalRoute] CHEST_NATIVE 抬头回正 %+.0f°（reason=%s ok=%s）"
                     % (delta, reason or "exit", ok))
        return bool(ok)

    @staticmethod
    def _chest_native_bearing_delta(bearing):
        """雷达方位角(0=右, +90=前, 180=左, -90=后) → 相对正前方的转角 [-180,180]（正=右转）。"""
        return ((90.0 - float(bearing) + 180.0) % 360.0) - 180.0

    @staticmethod
    def _chest_native_center_thumb(frame):
        """截取中心 ROI (0.2..0.8) 缩略灰度图，供卡滞帧差判定；缺失/桩帧返回 None。"""
        if (frame is None or not hasattr(frame, "shape")
                or getattr(frame, "ndim", 0) < 2):
            return None
        try:
            import cv2
            import numpy as _np
            h, w = int(frame.shape[0]), int(frame.shape[1])
            if h < 10 or w < 10:
                return None
            y1, y2 = int(h * 0.2), max(int(h * 0.2) + 1, int(h * 0.8))
            x1, x2 = int(w * 0.2), max(int(w * 0.2) + 1, int(w * 0.8))
            roi = frame[y1:y2, x1:x2]
            if roi.size <= 0:
                return None
            if getattr(roi, "ndim", 0) == 3:
                ch = int(roi.shape[2])
                if ch == 4:
                    gray = cv2.cvtColor(roi, cv2.COLOR_BGRA2GRAY)
                elif ch >= 3:
                    gray = cv2.cvtColor(roi[:, :, :3], cv2.COLOR_BGR2GRAY)
                else:
                    gray = roi[:, :, 0]
            else:
                gray = roi
            return cv2.resize(gray, (80, 45), interpolation=cv2.INTER_AREA).astype(_np.float32)
        except Exception:                        # noqa: BLE001
            return None

    def _chest_native_seed_prev_frame(self, ctx):
        if self.chest_native_obstacle_avoid_enabled and self._chest_native_prev_frame is None:
            self._chest_native_prev_frame = self._chest_native_center_thumb(_ctx_frame(ctx))

    def _chest_native_update_stall(self, ctx):
        cur = self._chest_native_center_thumb(_ctx_frame(ctx))
        if cur is None:
            self._chest_native_prev_frame = None
            self._chest_native_stall_count = 0
            return False
        prev = self._chest_native_prev_frame
        self._chest_native_prev_frame = cur
        if prev is None or prev.shape != cur.shape:
            return False
        try:
            import numpy as _np
            diff = float(_np.mean(_np.abs(cur - prev)))
        except Exception:                        # noqa: BLE001
            return False
        if diff < 2.5:
            self._chest_native_stall_count += 1
        else:
            self._chest_native_stall_count = 0
        return self._chest_native_stall_count >= self.chest_native_stall_ticks

    def _chest_native_avoid_obstacle(self, ctx, act, ready, arrow=None, reason="stall"):
        """b82 A4：低矮障碍优先跳越，否则左右交替侧移绕行并略回转。"""
        self._chest_native_stall_count = 0
        mot_ready = bool((ready or {}).get("motion", False))
        lo = self._check_low_obstacle(ctx)
        if (lo.get("valid") and lo.get("is_low_obstacle")
                and self._chest_native_jumps < self.chest_native_jump_max):
            self._chest_native_jumps += 1
            act(ctx, "全局路线：紫箱原生导航跳跃越障(%d/%d)"
                % (self._chest_native_jumps, self.chest_native_jump_max),
                mot_ready, _jump_move_keys, ctx, ["w"], self.stuck_jump_hold_sec)
            self._grab_frame(ctx)
            self._chest_native_prev_frame = self._chest_native_center_thumb(_ctx_frame(ctx))
            if self.log:
                self.log("[GlobalRoute] CHEST_NATIVE 低矮障碍跳跃越障 %d/%d（reason=%s）"
                         % (self._chest_native_jumps, self.chest_native_jump_max, reason))
            return True
        if self._chest_native_orbits < self.chest_native_orbit_max:
            side_key = "d" if (self._chest_native_orbit_flip % 2) else "a"
            self._chest_native_orbit_flip += 1
            self._chest_native_orbits += 1
            act(ctx, "全局路线：紫箱原生导航侧移绕障 %s(%d/%d)"
                % (side_key, self._chest_native_orbits, self.chest_native_orbit_max),
                mot_ready, _hold_keys, ctx, [side_key], self.chest_native_orbit_hold_sec)
            if (isinstance(arrow, dict) and arrow.get("found")
                    and arrow.get("bearing") is not None):
                delta = self._chest_native_bearing_delta(arrow["bearing"])
                lim = abs(self.chest_native_turn_deg) if self.chest_native_turn_deg > 0 else 25.0
                back_deg = max(-lim, min(lim, delta))
            else:
                back_deg = 25.0 if side_key == "a" else -25.0
            if abs(back_deg) >= 1.5:
                act(ctx, "全局路线：紫箱原生导航绕障回转 %+.0f°" % back_deg,
                    mot_ready, _motion(ctx).turn_deg, back_deg)
            self._grab_frame(ctx)
            self._chest_native_prev_frame = self._chest_native_center_thumb(_ctx_frame(ctx))
            if self.log:
                self.log("[GlobalRoute] CHEST_NATIVE 侧移绕障 %s + 回转 %+.0f°（%d/%d reason=%s）"
                         % (side_key, back_deg, self._chest_native_orbits,
                            self.chest_native_orbit_max, reason))
            return True
        return False

    def _begin_chest_native(self, ctx, now, obs, act, ready, reason="stuck"):
        """紫箱兜底：点地图上紫箱自带的「导航」→ 移开光标 → 关图 → CHEST_NATIVE。

        返回 False = 坐标不可用 / 点击被闸拦 / 关图失败 —— 调用方无缝落回
        STUCK_3D_ESCAPE（旧三层避障）。D006 回退：chest_native_nav_enabled=False
        时 `_maybe_replan_stuck` 不会调用本函数，旧行为逐字节不变。
        """
        if not self.chest_native_nav_enabled:
            return False
        sxy = self._chest_screen_xy(obs)
        if sxy is None:
            return False
        tid = str((self._target or {}).get("id", ""))
        self._chest_native_tried.add(tid)
        ok = act(ctx, "全局路线：点击宝箱原生导航(%d,%d)" % sxy,
                 (ready or {}).get("nav_map", False),
                 ctx.inp.tap, sxy[0], sxy[1])
        if not ok:
            return False
        # 点完立刻移回安全光标位（全览覆盖层会吞鼠标；同开图安全光标位逻辑）。
        try:
            act(ctx, "全局路线：宝箱导航后安全光标位",
                (ready or {}).get("nav_map", False),
                ctx.inp.move_cursor,
                self.cursor_safe_xy[0], self.cursor_safe_xy[1])
        except Exception:                        # noqa: BLE001
            pass
        if not self._close_map(ctx, act):
            if self.log:
                self.log("[GlobalRoute] 紫箱原生导航：关图失败 → 落回旧脱困")
            return False
        self.mark_camera_turned("chest_native")
        self._map_open = False
        self._chest_native_t0 = float(now)
        self._chest_native_signal_lost_at = 0.0
        # ★ 2026-12-03 fix_210532 批次2：进相位重置寻链拍数与低头俯角记录。
        self._chest_native_scans = 0
        self._chest_native_pitch_deg = 0.0
        self._chest_native_total_scans = 0
        self._chest_native_eye_resets = 0
        self._chest_native_last_scan_no_fp = False
        self._chest_native_prev_frame = None
        self._chest_native_stall_count = 0
        self._chest_native_jumps = 0
        self._chest_native_orbits = 0
        self._chest_native_orbit_flip = 0
        self.phase = CHEST_NATIVE
        # ★ 2026-12-03 fix_210532 批次2（D006：chest_native_footprint_enabled=False 退旧）：
        #   低头俯视看地板紫箱脚印；仅 act 成功才记俯角（退出时按实记角度 100% 回正）。
        if self.chest_native_footprint_enabled and self.chest_native_pitch_down_deg > 0:
            try:
                mot = _motion(ctx)
            except Exception:                    # noqa: BLE001
                mot = None
            pitch_fn = getattr(mot, "pitch_deg", None) if mot is not None else None
            if callable(pitch_fn):
                ok = act(ctx, "全局路线：紫箱脚印导航低头俯视 +%.0f°"
                         % self.chest_native_pitch_down_deg,
                         bool((ready or {}).get("motion", False)),
                         pitch_fn, self.chest_native_pitch_down_deg)
                if ok:
                    self._chest_native_pitch_deg = float(
                        self.chest_native_pitch_down_deg)
                self._grab_frame(ctx)
        if self.log:
            if reason == "q_empty":
                self.log("[GlobalRoute] %s 贴脸 Q 扫未见箱 → 点宝箱原生导航(%d,%d) → 关图低头跟脚印"
                         % (tid, sxy[0], sxy[1]))
            else:
                self.log("[GlobalRoute] %s 卡死 %d 次 → 点宝箱原生导航(%d,%d) → 关图跟指引"
                         % (tid, self._stuck_replans, sxy[0], sxy[1]))
        self._save_live_snap(ctx, "chest_native_start", now, force=True)
        return True

    def _tick_chest_native(self, ctx, now, act, ready, percept):
        """CHEST_NATIVE：跟紫箱「原生导航」的脚印/雷达箭头/眼睛走到箱前 → 就地 Q 扫。

        地图已关，不读 canvas 定位（_locate 需开图），只做毫秒级 3D 感知：
        ① F 徽章一亮立刻交 Loot 开箱；② 顺手开室内未开门；③ 硬超时 / 信号
        丢失（游戏到终点清了指引）→ 就地 Q_START，绝不重开图死循环。
        途中怪追打由 tick 顶部 `_maybe_fight` 介入（本相位刻意不在 _EXIT_PHASES）。

        ★ 2026-12-03 fix_210532 批次2：默认低头 +26° 跟地板紫箱脚印慢步伺服
        （`chest_native_footprint_enabled=False` 逐字回退旧 eye → arrow 逻辑）；
        任何离开本相位的路径都先 `_restore_chest_native_pitch` 100% 抬头回正。
        """
        handed = self._try_handoff_q_badge(ctx)
        if handed:
            # ★ 2026-12-03 fix_210532 批次2：交 Loot 前必须抬头回正，防低头残留漂移。
            self._restore_chest_native_pitch(ctx, act, ready, "loot")
            # 从 CHEST_NATIVE 直交 Loot 未经 _q_begin：刷新 _q_t0/_q_done，
            # 防止 Loot 返回 _tick_q 时误触「单房搜刮预算到期」跳过正常收尾。
            self._q_t0 = float(now)
            self._q_done = False
            return handed
        p = self._percept(ctx, percept)
        door = self._safe_get(p, "door", {}) or {}
        # 顺手开门：只认「室内门·未开」；绝不对 gate 误按（会把人放出门/关回去）。
        if door.get("present") and door.get("kind") == "indoor_shut":
            cd = float(getattr(self, "door_cooldown_sec", 0.0) or 0.0)
            last_at = float(getattr(self, "_door_last_at", 0.0) or 0.0)
            if (now - last_at) >= cd:
                act(ctx, "全局路线：宝箱原生导航顺手开门F",
                    ready.get("motion", False), _press_key, ctx, "f")
                self._door_last_at = float(now)
                if self.log:
                    self.log("[GlobalRoute] CHEST_NATIVE 顺手开门：按 F（室内门·未开）")
                return True, None
        # 硬超时：指引跟丢也不无限耗 → 人已在箱附近，先抬头回正再就地 Q 扫找箱。
        if (self.chest_native_timeout_sec > 0
                and now - self._chest_native_t0 >= self.chest_native_timeout_sec):
            self._restore_chest_native_pitch(ctx, act, ready, "timeout")
            if self.chest_native_refresh_q_budget_enabled:
                self._q_t0 = float(now)
                self._q_done = False
            if self.log:
                self.log("[GlobalRoute] 紫箱原生导航超时 %.0fs → Q_START 就地扫箱"
                         % self.chest_native_timeout_sec)
            self.phase = Q_START
            return True, None

        if self.chest_native_footprint_enabled:
            # ---- 新：低头 + 地板脚印慢步伺服；眼/箭头次优先；A2/A3/A4 防卡滞 ----
            eye = self._safe_get(p, "eye", {}) or {}
            fp = self._safe_get(p, "footprints", {}) or {}
            arrow = self._safe_get(p, "arrow", {}) or {}
            _total_ok = (self.chest_native_max_total_scans <= 0
                         or self._chest_native_total_scans < self.chest_native_max_total_scans)
            # ① 地板脚印链可见：横向纠偏（最大单拍 ±22°）+ 偏差小才慢步前移。
            if fp.get("found"):
                self._chest_native_scans = 0
                self._chest_native_last_scan_no_fp = False
                self._chest_native_signal_lost_at = 0.0
                dx_norm = max(-1.0, min(1.0, float(fp.get("dx_norm", 0.0) or 0.0)))
                deg = dx_norm * self.chest_native_footprint_turn_deg
                if abs(deg) >= 1.5:
                    act(ctx, "全局路线：紫箱脚印导航转向", ready.get("motion", False),
                        _motion(ctx).turn_deg, deg)
                # ★ 防撞门框闸：偏差 > 0.65 只转向不盲冲，绝不拿脸怼门框。
                if abs(dx_norm) <= 0.65:
                    self._chest_native_seed_prev_frame(ctx)
                    act(ctx, "全局路线：紫箱脚印导航慢步前移",
                        ready.get("motion", False), _hold_keys, ctx, ["w"],
                        self.chest_native_footprint_step_sec)
                    self._grab_frame(ctx)
                    if (self.chest_native_obstacle_avoid_enabled
                            and self._chest_native_update_stall(ctx)):
                        self._chest_native_avoid_obstacle(ctx, act, ready, arrow, "stall")
                    return True, None
                self._grab_frame(ctx)
                return True, None
            # ② 脚印暂不可见但眼睛原生指引仍在 → 沿用旧 eye 伺服贴近（A2 限制闪烁重置）。
            if eye.get("found"):
                _just_flickered = bool(self._chest_native_last_scan_no_fp)
                if _just_flickered:
                    self._chest_native_eye_resets += 1
                    self._chest_native_last_scan_no_fp = False
                _eye_cap_hit = (
                    (self.chest_native_eye_flicker_max_resets > 0
                     and self._chest_native_eye_resets >= self.chest_native_eye_flicker_max_resets)
                    or not _total_ok)
                if not _eye_cap_hit:
                    self._chest_native_scans = 0
                self._chest_native_signal_lost_at = 0.0
                if (self.chest_native_obstacle_avoid_enabled
                        and _eye_cap_hit and _just_flickered
                        and self._chest_native_avoid_obstacle(
                            ctx, act, ready, arrow, "eye_flicker_cap")):
                    return True, None
                cmd = max(-1.0, min(1.0, float(eye.get("dx_norm", 0.0) or 0.0)))
                deg = cmd * self.chest_native_turn_deg
                if abs(deg) >= 1.5:
                    act(ctx, "全局路线：紫箱原生导航转向", ready.get("motion", False),
                        _motion(ctx).turn_deg, deg)
                self._chest_native_seed_prev_frame(ctx)
                act(ctx, "全局路线：紫箱原生导航前移", ready.get("motion", False),
                    _hold_keys, ctx, ["w"], self.chest_native_step_sec)
                self._grab_frame(ctx)
                if (self.chest_native_obstacle_avoid_enabled
                        and self._chest_native_update_stall(ctx)):
                    self._chest_native_avoid_obstacle(ctx, act, ready, arrow, "stall")
                return True, None
            # ②b 脚印与眼睛皆不可见时，接入雷达箭头方向对齐（b82 A3）。
            if (self.chest_native_arrow_align_enabled and _total_ok
                    and arrow.get("found") and arrow.get("bearing") is not None):
                self._chest_native_signal_lost_at = 0.0
                delta = self._chest_native_bearing_delta(arrow["bearing"])
                lim = abs(self.chest_native_turn_deg)
                deg = max(-lim, min(lim, delta))
                if abs(deg) >= 1.5:
                    act(ctx, "全局路线：紫箱雷达箭头对齐转向", ready.get("motion", False),
                        _motion(ctx).turn_deg, deg)
                if abs(delta) <= 75.0:
                    self._chest_native_seed_prev_frame(ctx)
                    act(ctx, "全局路线：紫箱雷达箭头前移", ready.get("motion", False),
                        _hold_keys, ctx, ["w"], self.chest_native_step_sec)
                    self._grab_frame(ctx)
                    if (self.chest_native_obstacle_avoid_enabled
                            and self._chest_native_update_stall(ctx)):
                        self._chest_native_avoid_obstacle(ctx, act, ready, arrow, "stall")
                    return True, None
                self._grab_frame(ctx)
                return True, None
            # ③ 视野内暂未见脚印与眼睛：低头原地慢扫找链（绝不盲走撞墙）。
            has_fp = ((isinstance(p, dict) and "footprints" in p)
                      or (not isinstance(p, dict) and hasattr(p, "footprints")))
            if ((self._chest_native_pitch_deg > 0 or has_fp)
                    and _total_ok
                    and self._chest_native_scans < self.chest_native_footprint_max_scans
                    and self.chest_native_footprint_scan_deg > 0):
                self._chest_native_scans += 1
                self._chest_native_total_scans += 1
                self._chest_native_last_scan_no_fp = True
                self._chest_native_signal_lost_at = 0.0
                act(ctx, "全局路线：紫箱脚印原地寻链 %d/%d +%.0f°"
                    % (self._chest_native_scans,
                       self.chest_native_footprint_max_scans,
                       self.chest_native_footprint_scan_deg),
                    ready.get("motion", False), _motion(ctx).turn_deg,
                    self.chest_native_footprint_scan_deg)
                self._grab_frame(ctx)
                return True, None
            # ④ 信号丢失宽限：超宽限 = 已到终点/指引已清 → 抬头回正后就地 Q_START。
            if self._chest_native_signal_lost_at <= 0:
                self._chest_native_signal_lost_at = float(now)
            lost = now - self._chest_native_signal_lost_at
            if lost >= self.chest_native_signal_grace_sec:
                self._restore_chest_native_pitch(ctx, act, ready, "signal_lost")
                if self.chest_native_refresh_q_budget_enabled:
                    self._q_t0 = float(now)
                    self._q_done = False
                if self.log:
                    self.log("[GlobalRoute] 紫箱脚印/眼睛全丢 %.1fs"
                             "（已到终点/指引已清）→ Q_START 就地扫箱" % lost)
                self.phase = Q_START
                return True, None
            try:
                _motion(ctx).stop()
            except Exception:                    # noqa: BLE001
                pass
            return True, None

        # ---- D006 回退分支：旧 eye → arrow → 双信号丢失 → Q_START ----
        arrow = self._safe_get(p, "arrow", {}) or {}
        eye = self._safe_get(p, "eye", {}) or {}
        cmd = None
        if eye.get("found"):
            cmd = max(-1.0, min(1.0, float(eye.get("dx_norm", 0.0) or 0.0)))
        elif arrow.get("found") and arrow.get("bearing") is not None:
            cmd = math.cos(math.radians(float(arrow["bearing"])))
        if cmd is None:
            # 双信号丢失：宽限内停步等恢复；超宽限 = 已走到导航终点、游戏清了指引
            # → 就地 Q_START（不重开图再 A*，那会回到「冲箱卡死」老路）。
            if self._chest_native_signal_lost_at <= 0:
                self._chest_native_signal_lost_at = float(now)
            lost = now - self._chest_native_signal_lost_at
            if lost >= self.chest_native_signal_grace_sec:
                self._restore_chest_native_pitch(ctx, act, ready, "signal_lost")
                if self.chest_native_refresh_q_budget_enabled:
                    self._q_t0 = float(now)
                    self._q_done = False
                if self.log:
                    self.log("[GlobalRoute] 紫箱原生导航双信号丢失 %.1fs"
                             "（已到终点/指引已清）→ Q_START 就地扫箱" % lost)
                self.phase = Q_START
                return True, None
            try:
                _motion(ctx).stop()
            except Exception:                    # noqa: BLE001
                pass
            return True, None
        self._chest_native_signal_lost_at = 0.0
        # 伺服：cmd∈[-1,1]（正=目标在右）→ 转角 + W 前移。
        deg = cmd * self.chest_native_turn_deg
        if abs(deg) >= 1.5:
            act(ctx, "全局路线：紫箱原生导航转向", ready.get("motion", False),
                _motion(ctx).turn_deg, deg)
        act(ctx, "全局路线：紫箱原生导航前移", ready.get("motion", False),
            _hold_keys, ctx, ["w"], self.chest_native_step_sec)
        self._grab_frame(ctx)
        return True, None

    def _begin_exit_door(self, now):
        self._exit_door_pressed = False
        self._exit_door_ring_seen = False
        self._exit_door_at = float(now)
        self._exit_door_press_at = 0.0
        self._exit_door_step = 0
        self._exit_door_swept = 0
        self._exit_door_sweep_done_at = 0.0
        # ★ 快读模式：刚进 EXIT_DOOR 的前 exit_door_ocr_interval_sec 秒完全不触发
        #   p.submit/p.settle 全屏 OCR（真机 25s 超时内只走几步就是被它拖死的）。
        self._exit_door_ocr_at = float(now)

    def _tick_exit_door(self, ctx, now, act, ready, percept):
        """EXIT_DOOR：朝南墙贴门按 F 出楼（门提示允许 kind=gate）。

        ★ 2026-11-29 真机两个缺陷（`logs/local_normal_route_20261129_153647.log`）：
          ① 出口凹槽南墙在 y≈574~576，而 `exit` 节点被吸附在 (296,562)。旧逻辑朝
             节点逼近，人已在 (304,568) 时 `dy=562-568<0`，连续 4 步反而往北走离门墙
             （退回 y=547）。→ 改为固定朝 `exit_door_wall_xy` 的南向序列，硬保证向南。
          ② 旧 `_exit_prompts` 每拍无条件访问惰性 `p.submit`/`p.settle`（全屏 OCR，
             CPU 上共 ~2.3s/拍），25s 超时内只走了几步。→ 未按 F 前每拍只读毫秒级
             `p.door`，按 `exit_door_ocr_interval_sec` 间隔才复查 submit/settle 兜底。
        """
        need_full = (not self.exit_door_fast_door_read
                     or (self._exit_door_pressed
                         and not self.exit_door_fast_ring_poll_enabled)
                     or (self.exit_door_ocr_interval_sec > 0
                         and (now - self._exit_door_ocr_at)
                         >= self.exit_door_ocr_interval_sec))
        if need_full:
            submit, settle, door = self._exit_prompts(ctx, percept)
            self._exit_door_ocr_at = float(now)
        else:
            # 快读：绝不触碰 p.submit / p.settle（它们会各跑一次全屏 OCR）。
            p = self._percept(ctx, percept)
            door = self._safe_get(p, "door", {}) or {}
            submit, settle = {}, {}
        if submit.get("found"):
            return True, "Submit"
        if settle.get("found"):
            return True, "Settle"
        if self._exit_door_pressed:
            active = bool(door.get("active"))
            if active:
                self._exit_door_ring_seen = True
            waited = now - self._exit_door_press_at >= self.exit_door_wait_sec
            if (self._exit_door_ring_seen and not active) or waited:
                if self._map_open:
                    self._close_map(ctx, act)
                self._grab_frame(ctx)
                self.phase = EXIT_OUTDOOR_CONFIRM
                self._exit_confirm_t0 = now
                if self.log:
                    self.log("[GlobalRoute] 出口门 F 已按（ring=%s）→ EXIT_OUTDOOR_CONFIRM"
                             % ("见" if self._exit_door_ring_seen else "未捕获"))
                return True, None
            return True, None
        if door.get("present"):
            ok = act(ctx, "全局路线：撤离按F出楼大门",
                     ready.get("interact", False), ctx.inp.key_tap, "f")
            self._exit_door_pressed = True
            self._exit_door_press_at = now
            self._exit_door_ring_seen = bool(door.get("active"))
            if self.log:
                self.log("[GlobalRoute] 出口门提示 present kind=%s → 按 F 出楼（ok=%s）"
                         % (door.get("kind"), ok))
            return True, None
        if now - self._exit_door_at >= self.exit_door_timeout_sec:
            return self._exit_indoor_retry(ctx, act, ready, percept, now, "door_timeout")
        walker = getattr(self.navigator, "walker", None)
        has_vec = (walker is not None
                   and getattr(walker, "vec_w", None) is not None
                   and getattr(walker, "vec_d", None) is not None)
        obs = self._last_obs or {}
        try:
            obs_x = float(obs["x"])
            obs_y = float(obs["y"])
        except (KeyError, TypeError, ValueError):
            obs_x = obs_y = None
        # 有正交标定向量：朝南墙固定点做贴门小步（step 0/1 用实测位差，硬保 dy≥12px）。
        if has_vec and obs_x is not None and obs_y is not None \
                and self._exit_door_step < self.exit_door_approach_steps:
            step_idx = self._exit_door_step
            wall_x, wall_y = self.exit_door_wall_xy
            if step_idx in (0, 1):
                dx = wall_x - obs_x
                dy = max(12.0, wall_y - obs_y)
            elif step_idx in (2, 3, 4):
                dx, dy = 0.0, 16.0
            elif step_idx == 5:
                dx, dy = -10.0, 12.0          # 贴南墙微偏西，覆盖门缝左沿
            elif step_idx == 6:
                dx, dy = 10.0, 12.0           # 贴南墙微偏东，覆盖门缝右沿
            else:
                dx, dy = 0.0, 16.0
            keys = self._door_keys(dx, dy) or ["w"]
            act(ctx, "全局路线：撤离南向贴门逼近 %d/%d"
                % (step_idx + 1, self.exit_door_approach_steps),
                ready.get("motion", False), _hold_keys, ctx, keys,
                self.exit_door_approach_sec)
            self._exit_door_step += 1
            self._grab_frame(ctx)
            return True, None
        # 无向量兜底：最多前进 min(2, steps) 小步，再进 8×45° 扫视。
        if not has_vec:
            max_steps = min(2, self.exit_door_approach_steps)
            if self._exit_door_step < max_steps:
                act(ctx, "全局路线：撤离无向量兜底前移 %d/%d"
                    % (self._exit_door_step + 1, max_steps),
                    ready.get("motion", False), _hold_keys, ctx, ["w"],
                    self.exit_door_approach_sec)
                self._exit_door_step += 1
                self._grab_frame(ctx)
                return True, None
        if self._exit_door_swept < 8:
            turn = getattr(getattr(ctx, "motion", None), "turn_deg", None)
            if callable(turn):
                act(ctx, "全局路线：出口门扫视 %d/8（45°）" % (self._exit_door_swept + 1),
                    ready.get("motion", False), turn, 45.0)
                self.mark_camera_turned("exit_door_sweep")
                self._exit_door_swept += 1
                if self._exit_door_swept >= 8:
                    # ★ 2026-12-04 Step6：第 8 次扫视刚完，记时刻并留一拍复读末帧门提示。
                    self._exit_door_sweep_done_at = float(now)
                # ★ 无正交标定向量时，45° 扫视后顺带前移一小步，覆盖门墙贴近
                #   （实测没有向量就没法把“面向南墙”解成键，只能盲推一格）。
                if not has_vec and self._exit_door_swept % 2 == 1:
                    act(ctx, "全局路线：出口门扫视前移 %d/8" % self._exit_door_swept,
                        ready.get("motion", False), _hold_keys, ctx, ["w"], 0.30)
                self._grab_frame(ctx)
                return True, None
            self._exit_door_swept = 8
            self._exit_door_sweep_done_at = float(now)
            # ★ 2026-12-04 Step6 审阅修3：无 turn_deg 分支同样留一拍复读末帧门提示
            #   （与有 turn_deg 的第 8 拍 return 对齐），下一拍才允许提前重试。
            return True, None
        # ★ 2026-12-04 Step6 提速③：扫视耗尽不再干等 25s——复读末帧宽限一到即重试
        #   （D006 回退：exit_door_retry_after_sweep_enabled=False 回到旧末尾 return）。
        if self.exit_door_retry_after_sweep_enabled:
            if self._exit_door_sweep_done_at <= 0:
                self._exit_door_sweep_done_at = float(now)
            elif ((now - self._exit_door_sweep_done_at)
                  >= self.exit_door_post_sweep_grace_sec):
                return self._exit_indoor_retry(ctx, act, ready, percept, now,
                                               "door_sweep_exhausted")
        return True, None

    def _exit_indoor_retry(self, ctx, act, ready, percept, now, reason):
        """出口门失败/核验仍在室内：有界重开室内图重走 exit；超限才脱困兜底。"""
        self._exit_door_retries += 1
        if self._exit_door_retries > self.exit_door_max_retries:
            if self.log:
                self.log("[GlobalRoute] 出口门重试 %d 次仍失败（%s）→ 撤离脱困兜底"
                         % (self._exit_door_retries, reason))
            return self._handle_evac_stuck(ctx, now, act, ready, percept, reason)
        if self._map_open:
            self._close_map(ctx, act)
        self._exit_door_pressed = False
        self._exit_door_ring_seen = False
        self._need_goal = True
        self._target = {"id": "exit", "kind": "node", "xy": None}
        self._target_spec = "exit"
        self.phase = NAV_OPEN
        if self.log:
            self.log("[GlobalRoute] 出口门重试 %d/%d（%s）→ 重开室内图重走 exit"
                     % (self._exit_door_retries, self.exit_door_max_retries, reason))
        return True, None

    def _open_map_bare(self, ctx, act, ready):
        """开图但**不点全览**：室外图默认就是室外视图，点全览反而会切走。"""
        ok = False
        if self._open_map_fn is not None:
            ok = bool(self._open_map_fn(ctx, act))
        else:
            from core import nav as _nav
            ok = bool(_nav.open_map(ctx, act, log=self.log))
        if not ok:
            return False
        if self.open_wait_sec > 0:
            time.sleep(self.open_wait_sec)
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
            act(ctx, "全局路线：室外图安全光标位", ready.get("nav_map", False),
                ctx.inp.move_cursor, self.cursor_safe_xy[0], self.cursor_safe_xy[1])
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 室外开图光标动作异常（不影响读图）：%r" % (e,))
        self._map_open = True
        self._needs_reopen = False
        self._intercept_done = False
        self._chest_scan_at = 0.0
        self._opened_at = self.clock()
        return True

    def _read_map_frame(self, frame):
        """兼容 MapReader.read / read_location（测试桩只实现后者）。"""
        reader = self.map_reader
        fn = getattr(reader, "read", None)
        if callable(fn):
            try:
                return fn(frame) or {}
            except Exception as e:                   # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 地图整帧读取异常：%r" % (e,))
        fn = getattr(reader, "read_location", None)
        if callable(fn):
            try:
                return fn(frame) or {}
            except Exception as e:                   # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 地图定位读取异常：%r" % (e,))
        return {}

    def _read_panel(self, frame):
        try:
            return self.panel_reader.read(frame) or {}
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 「导航至出口」按钮读取异常：%r" % (e,))
            return {}

    def _read_outdoor_map_frame(self, frame):
        """室外读图：标准 `MAP_PANEL` 漏检玩家圆形标记时，用宽 ROI 补扫一次。

        ★ 2026-11-29 真机缺陷 A：刚出楼玩家在右墙出口附近（x≈1538），
          超出 `MAP_PANEL` 右界 1520（或缩放继承 `-` 档）→ `player=None`，
          旧逻辑误判“已在准备房间”跳过室外返程。
        D006 回退：exit_outdoor_wide_roi_enabled=False → 原 `_read_map_frame` 行为。
        """
        data = self._read_map_frame(frame)
        if not self.exit_outdoor_wide_roi_enabled:
            return data
        if not (data or {}).get("found"):
            return data
        if ((data.get("player") or {}).get("center")):
            return data
        blobs_fn = getattr(self.map_reader, "_gold_blobs", None)
        cands = []
        if callable(blobs_fn) and getattr(frame, "ndim", 0) >= 2:
            try:
                blobs = blobs_fn(frame, roi=tuple(self.exit_outdoor_map_roi)) or []
            except Exception as e:                   # noqa: BLE001
                blobs = []
                if self.log:
                    self.log("[GlobalRoute] 室外宽ROI补扫异常：%r" % (e,))
            for b in blobs:
                try:
                    if not (40 <= int(b.get("area", 0)) <= 1600):
                        continue
                    if int(b.get("short", 0)) < 5:
                        continue
                    if int(b.get("long", 0)) > 65:
                        continue
                    if not (0.45 <= float(b.get("ar", 0.0)) <= 2.2):
                        continue
                    if not b.get("center"):
                        continue
                    cands.append(b)
                except (TypeError, ValueError):
                    continue
        used_direct = False
        if not cands and getattr(frame, "ndim", 0) == 3 \
                and frame.shape[0] > 0 and frame.shape[1] > 0:
            # ★ 2026-11-29 实机真凶（182737_022）：出楼角色圆标正压建筑右墙白线时，
            #   原始像素面积落入 [341, 399]，被 MAP_PLAYER_BANDS（fullview≤340, myloc≥400）
            #   中间死洞截杀；直接扫连续面积带 40..1600 + 适度放宽 S≥95/V≥130，彻底消灭死洞。
            try:
                import cv2
                import numpy as np
                h, w = frame.shape[:2]
                rx1 = max(0, min(w, int(self.exit_outdoor_map_roi[0])))
                ry1 = max(0, min(h, int(self.exit_outdoor_map_roi[1])))
                rx2 = max(0, min(w, int(self.exit_outdoor_map_roi[2])))
                ry2 = max(0, min(h, int(self.exit_outdoor_map_roi[3])))
                if rx2 > rx1 and ry2 > ry1:
                    hsv = cv2.cvtColor(frame[ry1:ry2, rx1:rx2], cv2.COLOR_BGR2HSV)
                    low = np.array([14, max(0, self.exit_outdoor_sat_min),
                                    max(0, self.exit_outdoor_val_min)], dtype=np.uint8)
                    high = np.array([34, 255, 255], dtype=np.uint8)
                    mask = cv2.inRange(hsv, low, high)
                    n, _lab, st, _ce = cv2.connectedComponentsWithStats(mask, 8)
                    S, V = hsv[..., 1], hsv[..., 2]
                    for k in range(1, n):
                        bx, by, bw, bh, area = (int(v) for v in st[k, :5])
                        short, long_ = min(bw, bh), max(bw, bh)
                        ar = bw / float(bh) if bh else 0.0
                        if not (40 <= area <= 1600 and short >= 5 and long_ <= 65
                                and 0.45 <= ar <= 2.2):
                            continue
                        sub_s = S[by:by + bh, bx:bx + bw]
                        sub_v = V[by:by + bh, bx:bx + bw]
                        white = int(((sub_s < 70) & (sub_v > 170)).sum())
                        cands.append({
                            "area": area,
                            "short": short,
                            "long": long_,
                            "ar": ar,
                            "white": white,
                            "center": (rx1 + bx + bw // 2, ry1 + by + bh // 2),
                            "box": (rx1 + bx, ry1 + by, rx1 + bx + bw, ry1 + by + bh),
                        })
                    used_direct = bool(cands)
            except Exception as e:                   # noqa: BLE001
                if self.log:
                    self.log("[GlobalRoute] 室外宽ROI(直扫)异常：%r" % (e,))
        if cands:
            best = max(cands, key=lambda b: (int(b.get("white", 0) or 0),
                                             int(b.get("area", 0) or 0)))
            data["player"] = {"center": best.get("center"),
                              "box": best.get("box"),
                              "area": best.get("area")}
            if self.log:
                tag = "室外宽ROI(直扫)" if used_direct else "室外宽ROI"
                self.log("[GlobalRoute] %s检出玩家标记 center=%s area=%d"
                         % (tag, best.get("center"), int(best.get("area", 0) or 0)))
        elif self.log:
            self.log("[GlobalRoute] 室外宽ROI未命中玩家标记 blobs=0")
        return data

    def _read_exit_frame(self, ctx):
        """抓新帧并**同帧**读 map_data + panel（判据不能跨帧混用）。"""
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
        except Exception:                            # noqa: BLE001
            pass
        frame = _ctx_frame(ctx)
        return frame, self._read_outdoor_map_frame(frame), self._read_panel(frame)

    def _exit_map_pos(self, frame, map_data, player):
        """玩家位置：有地标 → base 画布坐标（扣 offset）；无 → 屏幕中心（保底）。"""
        center = (player or {}).get("center")
        if not center:
            return None, False
        cx, cy = float(center[0]), float(center[1])
        lm = {}
        try:
            lm = self.landmark_reader.read(frame, map_data, pin=self._exit_pin) or {}
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 室外返程地标读取异常（继续用增量保底）：%r" % (e,))
        if lm.get("found"):
            # 双锚一致才建立/刷新 pin；单锚（solo）只校不建（同 EntryNode）。
            if not lm.get("pinned") and not lm.get("solo"):
                try:
                    self._exit_pin = tuple(lm["offset"])
                except (KeyError, TypeError, ValueError):
                    pass
        off = lm.get("offset") if lm.get("found") else self._exit_pin
        if off is None:
            return (cx, cy), False
        try:
            return (cx - float(off[0]), cy - float(off[1])), True
        except (TypeError, ValueError, IndexError):
            return (cx, cy), False

    def _exit_route_len(self):
        total = 0.0
        prev = None
        for p in self.exit_outdoor_waypoints:
            if prev is not None:
                total += math.hypot(p[0] - prev[0], p[1] - prev[1])
            prev = p
        return total

    def _begin_exit_outdoor_walk(self, now, player):
        self._exit_pin = None
        self._exit_wp_idx = 0
        self._exit_outdoor_t0 = float(now)
        self._exit_outdoor_steps = 0
        self._exit_outdoor_gone = 0
        self._exit_outdoor_lost = 0
        self._exit_outdoor_min_x = None
        self._exit_outdoor_extra = 0
        self._exit_outdoor_last_base = None
        self._exit_outdoor_last_screen = None
        self._exit_outdoor_stuck = 0
        self._exit_outdoor_traveled = 0.0
        center = (player or {}).get("center")
        self._exit_outdoor_start_x = float(center[0]) if center else None
        self._exit_outdoor_start_y = float(center[1]) if center else None
        self._exit_calib_stage = 0
        self._exit_calib_base = None
        self._exit_vec_w = None
        self._exit_vec_d = None
        # ★ 2026-12-20 b47：新一轮室外返程，绕行状态清零。
        self._od_detour_reset()
        from core.node_nav import MapWalker
        self._exit_walker = MapWalker(cfg={"sidestep_sec": 0.0}, log=self.log)

    def _exit_walk_keys(self, dx, dy):
        walker = self._exit_walker
        try:
            if walker is not None and walker.vec_w is not None \
                    and walker.vec_d is not None:
                return list(walker.plan(dx, dy, dead_px=8.0) or [])
            from core.node_nav import keys_for
            return list(keys_for(dx, dy, 8.0) or [])
        except Exception:                            # noqa: BLE001
            return []

    def _tick_exit_outdoor_confirm(self, ctx, now, act, ready, percept):
        """EXIT_OUTDOOR_CONFIRM：独立开图核验室内 / 室外庭院 / 准备房间三态。"""
        submit, settle, _door = self._exit_prompts(ctx, percept)
        if submit.get("found"):
            if self._map_open:
                self._close_map(ctx, act)
            return True, "Submit"
        if settle.get("found"):
            return True, "Settle"
        if not self._map_open:
            # ★ 2026-12-07 b36 P0-5a（D006 可回退）：开室外图前先读左下角跑步图标——
            #   地图未开时图标可见且切奔跑不会被地图吞掉；已暖黄(奔跑)则记已确认防反切，
            #   灰蓝(走路)则趁关图态立即补切奔跑（211644#R1 开图期右键被吞致返程全走路）。
            if (self.outdoor_run_icon_check_enabled
                    and self.outdoor_run_reassert_enabled
                    and not self._outdoor_run_reasserted
                    and not self._outdoor_run_verified_running):
                _fr = _ctx_frame(ctx)
                if _fr is not None or self._run_icon_reader is not None:
                    try:
                        _icon = self.run_icon_reader.read(_fr)
                    except Exception:                # noqa: BLE001
                        _icon = None
                    if isinstance(_icon, dict) and _icon.get("present") is True:
                        if _icon.get("running") is True:
                            self._outdoor_run_verified_running = True
                            if self.log:
                                self.log("[GlobalRoute] 室外确认开图前：跑步图标=暖黄(奔跑中)"
                                         " → 标记已奔跑，免盲点右键")
                        elif _icon.get("running") is False:
                            self._maybe_reassert_outdoor_run(ctx, now, act, ready)
                            self._grab_frame(ctx)
            if not self._open_map_bare(ctx, act, ready):
                if now - self._exit_confirm_t0 >= self.exit_door_timeout_sec:
                    return self._exit_indoor_retry(
                        ctx, act, ready, percept, now, "outdoor_confirm_open_failed")
                return True, None
        frame, map_data, panel = self._read_exit_frame(ctx)
        if map_data.get("found") and not panel.get("found") \
                and "found" not in (panel or {}):
            # 按钮读数本身失败（模板缺失/异常）≠ 室外；绝不能因为“读不到按钮”就盲走。
            if now - self._exit_confirm_t0 >= self.exit_door_timeout_sec:
                return self._exit_indoor_retry(
                    ctx, act, ready, percept, now, "outdoor_confirm_panel_unreadable")
            return True, None
        if map_data.get("found") and not panel.get("found"):
            player = map_data.get("player")
            center = (player or {}).get("center")
            if not center:
                # ★ 2026-11-29 真机缺陷 A（16:30:41 首拍 found=True/panel=False/player=None）：
                #   旧逻辑第 1 拍就误判“已在准备房间”跳过室外返程。先落盘诊断帧，
                #   再点一次右下「我的位置」+ 安全光标位复读（每轮只点一次）。
                #   D006 回退：exit_outdoor_myloc_retry=False 不点（恢复旧的一拍判定）。
                self._save_live_snap(ctx, "exit_outdoor_no_player", now, force=True)
                if self.exit_outdoor_myloc_retry and not self._exit_confirm_myloc_tried:
                    self._exit_confirm_myloc_tried = True
                    pt = tuple(config.MAP_UI.get("my_location", (1820, 980)))
                    act(ctx, "全局路线：室外复核点我的位置",
                        ready.get("nav_map", False),
                        ctx.inp.tap, pt[0], pt[1], hold_ms=70, human=False)
                    act(ctx, "全局路线：室外图安全光标位",
                        ready.get("nav_map", False),
                        ctx.inp.move_cursor,
                        self.cursor_safe_xy[0], self.cursor_safe_xy[1])
                    if self.fullview_wait_sec > 0:
                        time.sleep(self.fullview_wait_sec)
                    frame, map_data, panel = self._read_exit_frame(ctx)
                    if panel.get("found"):
                        return self._exit_indoor_retry(
                            ctx, act, ready, percept, now,
                            "outdoor_confirm_still_indoor")
                    player = map_data.get("player")
                    center = (player or {}).get("center")
                    if self.log:
                        self.log("[GlobalRoute] 室外复核点我的位置后重读："
                                 "player=%s" % (tuple(center) if center else None,))
            if center:
                # 分支 2：室外庭院（无按钮 + 有玩家圆形标记）→ 开始直线返程（保持地图打开）
                self._begin_exit_outdoor_walk(now, player)
                self.phase = EXIT_OUTDOOR_WALK
                self._save_live_snap(ctx, "exit_outdoor_walk", now, force=True)
                if self.log:
                    self.log("[GlobalRoute] 室外确认：无「导航至出口」+ 有玩家圆形标记 "
                             "@%s → EXIT_OUTDOOR_WALK" % (tuple(center),))
                return True, None
            # 分支 3：室外图但无玩家圆形标记 = 已在准备房间（绝不盲走）
            if self.is_in_prep_room(map_data, panel):
                if self.log:
                    self.log("[GlobalRoute] 室外确认：无按钮且玩家圆形标记消失 → "
                             "已在准备房间，关图准备交互「封缄柜」/等 Submit")
                self._close_map(ctx, act)
                try:
                    grab = getattr(ctx, "grab", None)
                    if callable(grab):
                        grab()
                except Exception:                    # noqa: BLE001
                    pass
                self._begin_exit_submit_wait(ctx, now, prep_room_confirmed=True)
                return True, None
        # 分支 1：仍看得到「导航至出口」→ 还在室内，重走 exit 重试按 F。
        if panel.get("found"):
            return self._exit_indoor_retry(ctx, act, ready, percept, now,
                                           "outdoor_confirm_still_indoor")
        if now - self._exit_confirm_t0 >= self.exit_door_timeout_sec:
            return self._exit_indoor_retry(ctx, act, ready, percept, now,
                                           "outdoor_confirm_unreadable")
        return True, None

    def _maybe_reassert_outdoor_run(self, ctx, now, act, ready):
        """EXIT_OUTDOOR_WALK 起点重断言奔跑态（210844：返程 90s 全程走路态）。

        ★ 2026-12-04 210844（D006 可回退）：入局「补右键切奔跑」helper 在室外段从未
          重断言，返程标定 vec_w=(-17,0)/0.6s≈28px/s 一直是走路态。这里复用其核心
          「按右键一次＋日志」；室外无左下角跑步图标，跳过 `_maybe_refresh_run` 的
          图标 ROI 判定，直接断言一次。仅一次/局（`_clear_exit_state` 清零）。
        """
        if not self.outdoor_run_reassert_enabled:
            return False
        if self._outdoor_run_reasserted:
            return False
        if (self.outdoor_run_icon_check_enabled
                and self._outdoor_run_verified_running):
            self._outdoor_run_reasserted = True
            return False
        self._outdoor_run_reasserted = True
        # ★ 2026-12-07 b33（统一可配置奔跑切换键 · D006 可回退）：
        #   True = 按 RUN_ON_ENTRY["key"] 解析（键盘键走 key_tap / 鼠标键走
        #   right_click|mouse_click）；False = 逐字节旧行为（硬编码 right_click）。
        rcfg = getattr(config, "RUN_ON_ENTRY", None) or {}
        if bool(rcfg.get("run_key_unified_enabled", True)):
            ok, available = trigger_run_toggle(
                ctx, act, (ready or {}).get("motion", True),
                "[GlobalRoute] 室外返程重断言奔跑态", rcfg=rcfg, with_xy=False)
            if not available:
                return False
        else:
            fn = getattr(getattr(ctx, "inp", None), "right_click", None)
            if not callable(fn):
                return False
            ok = act(ctx, "[GlobalRoute] 室外返程重断言奔跑态",
                     (ready or {}).get("motion", True), fn)
        if ok:
            try:
                ctx.run_armed = True
            except Exception:                        # noqa: BLE001
                pass
        # 旧走路证据作废：返程段不再复用速度窗口（下一次室内补右键重新积累）。
        self._run_walk_since = None
        self._run_walk_last_at = None
        self._run_speeds = []
        if self.log:
            self.log("[GlobalRoute] 室外返程重断言奔跑态（右键一次，结果=%s）"
                     % ("成功" if ok else "失败/被闸门拦"))
        return bool(ok)

    def _od_detour_move_stalled(self, pos):
        """b47：绕行各阶段的「零位移拍数」计数（连续 stall≥2 拍才算被挡）。"""
        lp = self._od_detour_last_pos
        self._od_detour_last_pos = (float(pos[0]), float(pos[1]))
        if lp is None:
            return False
        if math.hypot(float(pos[0]) - lp[0], float(pos[1]) - lp[1]) < 5.0:
            self._od_detour_stall_n += 1
        else:
            self._od_detour_stall_n = 0
        return self._od_detour_stall_n >= 2

    def _od_detour_update(self, pos):
        """b47：室外返程（无地标屏幕坐标）卡死 → 「直角三角形」绕障状态机。

        2026-12-20 实测（journal_20261220_184330.log 18:53:25~18:54:55）：出楼后一路
        `w` 沿屏幕 x 1368→1189 被圣诞树 + 礼物堆挡住，w 62 拍零位移直到 90s 超时；
        旧 `_exit_outdoor_stuck` 纠偏只在 is_base（地标）模式生效，而无地标保底
        分支没有任何绕障。本方法在无地标分支每拍调用（D006: detour_enabled=False 不调用）：
          · ""      → 量每拍位移，连续 stuck_n 拍 <5px → 触发绕行；
          · "lift"  → 垂直抬升（先向上；连续 2 拍不动 → 翻向下重试一次）到 goal_y；
          · "cross" → 沿原方向（西）横穿 span_px；被挡时：已向西跨过 bypass_px（撞到的是左墙、
            树已绕过）→ 直接转 drop 回落；否则继续抬升 80px；
          · "drop"  → 回落出发 y=start_y（中线）；到位后结束绕行交还直走逻辑。
        b48 补充：抬升目标 y 不低于 exit_outdoor_detour_min_y（防抬到地图上沿把玩家圆点裁掉）。
        返回 (dx, dy, tag) = 本拍按绕行走；None = 未触发 / 已结束 → 走原逻辑。
        """
        x, y = float(pos[0]), float(pos[1])
        st = self._od_detour_state
        if not st:
            # b78: 主动北绕——在撞上圣诞树 (1189,525) 前提前于开阔带 (1205..1275) 北抬。
            if (self.exit_outdoor_prelift_enabled
                    and not self._od_prelift_done
                    and self.exit_outdoor_prelift_x_min <= x <= self.exit_outdoor_prelift_x_max
                    and y >= self.exit_outdoor_prelift_min_y):
                self._od_prelift_done = True
                self._od_detour_state = st = "lift"
                self._od_detour_origin = (x, y)
                self._od_detour_dir = -1.0
                self._od_detour_goal_y = y - self.exit_outdoor_detour_lift_px
                if self.exit_outdoor_detour_min_y > 0:
                    self._od_detour_goal_y = max(self._od_detour_goal_y,
                                                 self.exit_outdoor_detour_min_y)
                self._od_detour_goal_x = x - self.exit_outdoor_detour_span_px
                self._od_detour_ticks = 0
                self._od_detour_flips = 0
                self._od_detour_drop_blocked = False
                self._od_detour_drop_retry_x = 0.0
                self._od_detour_drop_retries = 0
                self._od_detour_stall_n = 0
                self._od_detour_stuck = 0
                self._od_detour_last_pos = None
                if self.log:
                    self.log("[GlobalRoute] b78 室外返程主动北绕（屏幕 @(%.0f,%.0f)）"
                             "→ 避开圣诞树，先向上抬升到 y≈%.0f"
                             % (x, y, self._od_detour_goal_y))
            else:
                lp = self._od_detour_last_pos
                self._od_detour_last_pos = (x, y)
                if lp is not None and math.hypot(x - lp[0], y - lp[1]) < 5.0:
                    self._od_detour_stuck += 1
                else:
                    self._od_detour_stuck = 0
                if self._od_detour_stuck < self.exit_outdoor_detour_stuck_n:
                    return None
                self._od_detour_state = st = "lift"
                self._od_detour_origin = (x, y)
                self._od_detour_dir = -1.0
                self._od_detour_goal_y = y - self.exit_outdoor_detour_lift_px
                if self.exit_outdoor_detour_min_y > 0:
                    self._od_detour_goal_y = max(self._od_detour_goal_y,
                                                 self.exit_outdoor_detour_min_y)
                self._od_detour_goal_x = x - self.exit_outdoor_detour_span_px
                self._od_detour_ticks = 0
                self._od_detour_flips = 0
                self._od_detour_drop_blocked = False
                self._od_detour_drop_retry_x = 0.0
                self._od_detour_drop_retries = 0
                self._od_detour_stall_n = 0
                self._od_detour_stuck = 0
                self._od_detour_last_pos = None
                if self.log:
                    self.log("[GlobalRoute] 室外返程卡滞（屏幕 @(%.0f,%.0f)）→ b47 直角三角形绕行："
                             "先向上抬升 %.0fpx" % (x, y, self.exit_outdoor_detour_lift_px))
        self._od_detour_ticks += 1
        if self._od_detour_ticks > self.exit_outdoor_detour_max_ticks:
            if self.log:
                self.log("[GlobalRoute] b47 绕行拍数耗尽（%d 拍）→ 停绕，回原直走逻辑"
                         % self._od_detour_ticks)
            self._od_detour_state = ""
            self._od_detour_last_pos = (x, y)
            self._od_detour_stuck = 0
            return None
        ox, oy = self._od_detour_origin or (x, y)
        lift = self.exit_outdoor_detour_lift_px
        tol = self.exit_outdoor_detour_tol_px
        for _ in range(3):
            if st == "lift":
                dy = self._od_detour_goal_y - y
                if self.exit_outdoor_detour_lift_overshoot_enabled:
                    lift_tol = max(12.0, float(tol))
                    lift_done = (self._od_detour_dir * dy) <= lift_tol
                else:
                    lift_done = abs(dy) <= 12.0
                if lift_done:
                    self._od_detour_state = st = "cross"
                    self._od_detour_stall_n = 0
                    continue
                if self._od_detour_move_stalled((x, y)):
                    if (self._od_detour_dir < 0 and self.exit_outdoor_detour_min_y > 0
                            and y <= self.exit_outdoor_detour_min_y + 30.0):
                        # b60: already at the north edge -> don't flip all the way south.
                        self._od_detour_state = st = "cross"
                        self._od_detour_stall_n = 0
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行抬升已贴北界（y≈%.0f）→ 直接向西横穿"
                                     % y)
                        continue
                    if self._od_detour_flips < 1:
                        self._od_detour_flips += 1
                        self._od_detour_dir = -self._od_detour_dir
                        self._od_detour_goal_y = oy + self._od_detour_dir * lift
                        if (self.exit_outdoor_detour_max_y > 0
                                and self._od_detour_dir > 0):
                            self._od_detour_goal_y = min(self._od_detour_goal_y,
                                                         self.exit_outdoor_detour_max_y)
                        elif (self.exit_outdoor_detour_min_y > 0
                                and self._od_detour_dir < 0):
                            self._od_detour_goal_y = max(self._od_detour_goal_y,
                                                         self.exit_outdoor_detour_min_y)
                        self._od_detour_stall_n = 0
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行抬升被挡 → 反向向%s抬升到 y≈%.0f"
                                     % ("上" if self._od_detour_dir < 0 else "下",
                                        self._od_detour_goal_y))
                        dy = self._od_detour_goal_y - y
                    else:
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行抬升两向都被挡 → 停绕，回原直走逻辑")
                        self._od_detour_state = ""
                        self._od_detour_last_pos = (x, y)
                        self._od_detour_stuck = 0
                        return None
                return 0.0, dy, "b47绕行·抬升"
            if st == "cross":
                if x <= self._od_detour_goal_x:
                    self._od_detour_state = st = "drop"
                    self._od_detour_drop_blocked = False
                    self._od_detour_stall_n = 0
                    continue
                if self._od_detour_move_stalled((x, y)):
                    drop_cleared = (
                        (not self._od_detour_drop_blocked)
                        or self.exit_outdoor_detour_drop_clear_px <= 0.0
                        or (self._od_detour_drop_retry_x - x)
                        >= self.exit_outdoor_detour_drop_clear_px
                    )
                    if (self.exit_outdoor_detour_bypass_px > 0
                            and (ox - x) >= self.exit_outdoor_detour_bypass_px
                            and drop_cleared):
                        # ★ b48/b60：已向西跨过 bypass_px 且若刚从 drop 退回已继续西移 ≥ clear_px
                        #   → 直接转「回落」回中线，杜绝 cross↔drop 乒乓。
                        self._od_detour_state = st = "drop"
                        self._od_detour_drop_blocked = False
                        self._od_detour_stall_n = 0
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行横穿被挡（已西移 %.0fpx ≥ %.0f）"
                                     "→ 已绕过挡路物，直接回落" % (ox - x,
                                                            self.exit_outdoor_detour_bypass_px))
                        continue
                    prev_goal_y = self._od_detour_goal_y
                    self._od_detour_goal_y += self._od_detour_dir * 80.0
                    if (self.exit_outdoor_detour_min_y > 0
                            and self._od_detour_dir < 0):
                        self._od_detour_goal_y = max(self._od_detour_goal_y,
                                                     self.exit_outdoor_detour_min_y)
                    if (self.exit_outdoor_detour_max_y > 0
                            and self._od_detour_dir > 0):
                        self._od_detour_goal_y = min(self._od_detour_goal_y,
                                                     self.exit_outdoor_detour_max_y)
                    if (self._od_detour_drop_blocked and not drop_cleared
                            and abs(self._od_detour_goal_y - prev_goal_y) < 1.0):
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行横穿与回落均贴边受阻（@(%.0f,%.0f)）"
                                     "→ 停绕，回原直走逻辑" % (x, y))
                        self._od_detour_state = ""
                        self._od_detour_drop_blocked = False
                        self._od_detour_last_pos = (x, y)
                        self._od_detour_stuck = 0
                        return None
                    self._od_detour_state = st = "lift"
                    self._od_detour_stall_n = 0
                    if self.log:
                        self.log("[GlobalRoute] b47 绕行横穿被挡 → 继续抬升到 y≈%.0f"
                                 % self._od_detour_goal_y)
                    return 0.0, self._od_detour_goal_y - y, "b47绕行·抬升"
                return -30.0, 0.0, "b47绕行·横穿"
            if st == "drop":
                ty = (float(self._exit_outdoor_start_y)
                      if self._exit_outdoor_start_y is not None else oy)
                dy = ty - y
                if abs(dy) <= tol:
                    if self.log:
                        self.log("[GlobalRoute] b47 绕行完成（屏幕 @(%.0f,%.0f)）→ 恢复直走返程"
                                 % (x, y))
                    self._od_detour_state = ""
                    self._od_detour_drop_blocked = False
                    self._od_detour_last_pos = (x, y)
                    self._od_detour_stuck = 0
                    return None
                if self._od_detour_move_stalled((x, y)):
                    self._od_detour_drop_retries += 1
                    if (self.exit_outdoor_detour_drop_max_retries > 0
                            and self._od_detour_drop_retries
                            > self.exit_outdoor_detour_drop_max_retries):
                        if self.log:
                            self.log("[GlobalRoute] b47 绕行回落被挡超过 %d 次（@(%.0f,%.0f)）"
                                     "→ 停绕，回原直走逻辑"
                                     % (self.exit_outdoor_detour_drop_max_retries, x, y))
                        self._od_detour_state = ""
                        self._od_detour_drop_blocked = False
                        self._od_detour_last_pos = (x, y)
                        self._od_detour_stuck = 0
                        return None
                    # ★ 回落时又撞到树的西缘 → 标记 drop_blocked 防止 cross↔drop 乒乓。
                    self._od_detour_drop_blocked = True
                    self._od_detour_drop_retry_x = x
                    self._od_detour_goal_x -= 80.0
                    self._od_detour_state = st = "cross"
                    self._od_detour_stall_n = 0
                    if self.log:
                        self.log("[GlobalRoute] b47 绕行回落被挡（@(%.0f,%.0f)）→ 继续向西横穿到 x≈%.0f"
                                 % (x, y, self._od_detour_goal_x))
                    return -30.0, 0.0, "b47绕行·横穿"
                return -30.0, dy, "b47绕行·回落"
            break
        return None

    def _tick_exit_outdoor_walk(self, ctx, now, act, ready, percept):
        """EXIT_OUTDOOR_WALK：保持地图打开，沿 y=508 直线走回最左侧准备房间。"""
        if (self.exit_outdoor_max_sec > 0
                and now - self._exit_outdoor_t0 >= self.exit_outdoor_max_sec) \
                or (self.exit_outdoor_max_steps > 0
                    and self._exit_outdoor_steps >= self.exit_outdoor_max_steps):
            if self.log:
                self.log("[GlobalRoute] 室外返程超时/超步数（steps=%d）→ 关图交 Submit 等待"
                         % self._exit_outdoor_steps)
            self._close_map(ctx, act)
            try:
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()
            except Exception:                        # noqa: BLE001
                pass
            self._begin_exit_submit_wait(ctx, now)
            return True, None
        # ★ 2026-12-04 210844（D006）：返程标定前先重断言奔跑态（单局仅一次）。
        if self._maybe_reassert_outdoor_run(ctx, now, act, ready):
            self._release_nav_hold(ctx)
            return True, None

        frame, map_data, panel = self._read_exit_frame(ctx)
        if panel.get("found"):
            if self.log:
                self.log("[GlobalRoute] 室外返程中读回「导航至出口」→ 其实仍在室内，"
                         "关图回 NAV_OPEN 重走 exit")
            self._close_map(ctx, act)
            self._need_goal = True
            self._target = {"id": "exit", "kind": "node", "xy": None}
            self._target_spec = "exit"
            self.phase = NAV_OPEN
            return True, None
        if not map_data.get("found"):
            self._release_nav_hold(ctx)
            self._exit_outdoor_lost += 1
            if self._exit_outdoor_lost > 3:
                if self.log:
                    self.log("[GlobalRoute] 室外返程连续 %d 拍读不到地图 → 关图交 Submit 等待"
                             % self._exit_outdoor_lost)
                self._close_map(ctx, act)
                self._begin_exit_submit_wait(ctx, now)
            return True, None

        player = map_data.get("player")
        if player is None:
            self._release_nav_hold(ctx)
            # 准备房间也显示室外图，唯一区别就是玩家圆形标记消失。
            # 有地标才按 base x / 最末路点判左侧接近区；无地标保底时只认"已走完大半程"，
            # 否则一进室外就读丢标记会被误判成已进准备房间。
            if self._exit_outdoor_min_x is not None:
                left_zone = (
                    self._exit_outdoor_min_x <= self.exit_outdoor_room_x_max
                    or (bool(self.exit_outdoor_waypoints)
                        and self._exit_wp_idx
                        >= len(self.exit_outdoor_waypoints) - 1))
            else:
                if (self.exit_outdoor_net_x_progress_enabled
                        and self._exit_outdoor_start_x is not None
                        and self._exit_outdoor_last_screen is not None):
                    prog = max(0.0, float(self._exit_outdoor_start_x)
                               - float(self._exit_outdoor_last_screen[0]))
                else:
                    prog = float(self._exit_outdoor_traveled)
                left_zone = (
                    prog >= max(0.0, self._exit_route_len() - 60.0))
            if left_zone:
                self._exit_outdoor_gone += 1
                if self._exit_outdoor_gone >= max(2, self.exit_outdoor_gone_confirm):
                    if self.log:
                        self.log("[GlobalRoute] 室外返程：玩家圆形标记消失 → "
                                 "已回准备房间，关图移交 Submit")
                    self._close_map(ctx, act)
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                    # ★ 2026-12-04 fix_140751（D006 可回退）：本局 x=686 刚过传送门
                    #   边沿即 blobs=0 关图，离「封缄柜/修缮箱」浮标触发半径还差
                    #   ~1 步；关机后顺门内朝向补走 w，进入触发区并远离身后蓝门
                    #   （防 L3 +180°+长距前进把人反推出室外草丛）。0.0=关闭。
                    if self.exit_outdoor_enter_extra_sec > 0:
                        enter_keys = ["w"]
                        ew = self._exit_walker
                        if (ew is not None
                                and getattr(ew, "vec_w", None) is not None
                                and getattr(ew, "vec_d", None) is not None):
                            try:
                                enter_keys = (
                                    list(ew.plan(-60.0, 0.0, 4.0) or ())
                                    or ["w"])
                            except Exception:                # noqa: BLE001
                                enter_keys = ["w"]
                        act(ctx, "全局路线：进准备房间内推步",
                            ready.get("motion", False), _hold_keys, ctx,
                            enter_keys, self.exit_outdoor_enter_extra_sec)
                        self._grab_frame(ctx)
                    self._begin_exit_submit_wait(ctx, now, prep_room_confirmed=True)
                return True, None
            # 还在右侧就读丢：容忍最多 3 拍，不误判。
            self._exit_outdoor_lost += 1
            if self._exit_outdoor_lost > 3:
                if self.log:
                    self.log("[GlobalRoute] 室外返程右侧连续读丢玩家标记 → 关图交 Submit 等待")
                self._close_map(ctx, act)
                self._begin_exit_submit_wait(ctx, now)
            return True, None
        self._exit_outdoor_gone = 0
        self._exit_outdoor_lost = 0

        pos, is_base = self._exit_map_pos(frame, map_data, player)
        if pos is None:
            self._release_nav_hold(ctx)
            self._exit_outdoor_lost += 1
            return True, None
        if is_base:
            if self._exit_outdoor_min_x is None \
                    or pos[0] < self._exit_outdoor_min_x:
                self._exit_outdoor_min_x = float(pos[0])
        else:
            if self._exit_outdoor_start_x is None:
                self._exit_outdoor_start_x = float(pos[0])
            if self._exit_outdoor_last_screen is not None:
                self._exit_outdoor_traveled += math.hypot(
                    pos[0] - self._exit_outdoor_last_screen[0],
                    pos[1] - self._exit_outdoor_last_screen[1])
            self._exit_outdoor_last_screen = pos

        # ---- 单轮 w(0.6s)/d(0.6s) 方向自校准（标定拍不前进，只量位移）----
        if self._exit_calib_stage < 3:
            self._release_nav_hold(ctx)
            if self._exit_calib_stage == 0:
                self._exit_calib_base = pos
                act(ctx, "全局路线：室外返程标定 W 0.6s",
                    ready.get("motion", False), _hold_keys, ctx, ["w"], 0.6)
                self._exit_calib_stage = 1
                self._exit_outdoor_steps += 1
                return True, None
            if self._exit_calib_stage == 1:
                delta = (pos[0] - self._exit_calib_base[0],
                         pos[1] - self._exit_calib_base[1])
                self._exit_vec_w = delta if math.hypot(*delta) >= 4.0 else None
                self._exit_calib_base = pos
                act(ctx, "全局路线：室外返程标定 D 0.6s",
                    ready.get("motion", False), _hold_keys, ctx, ["d"], 0.6)
                self._exit_calib_stage = 2
                self._exit_outdoor_steps += 1
                return True, None
            delta = (pos[0] - self._exit_calib_base[0],
                     pos[1] - self._exit_calib_base[1])
            self._exit_vec_d = delta if math.hypot(*delta) >= 4.0 else None
            # 用 resolve_vectors 正交模型反解：单边被出口外墙挡住时也能由另一轴推出正交基。
            from core.node_nav import resolve_vectors
            vw, vd, note, ok = resolve_vectors(
                self._exit_vec_w or (0.0, 0.0),
                self._exit_vec_d or (0.0, 0.0),
                min_px=4.0, angle_tol_deg=30.0,
            )
            if ok and vw and vd and self._exit_walker is not None:
                self._exit_walker.set_vectors(vw, vd)
                if self.log:
                    self.log("[GlobalRoute] 室外返程标定完成（%s）vec_w=%s vec_d=%s"
                             % (note, vw, vd))
            self._exit_calib_stage = 3
            self._exit_outdoor_last_base = pos
            # ★ 2026-12-07 b36 P0-5a（D006 可回退）：若标定实测仍为走路步幅（<20px/0.6s），
            #   单次关图读图标切奔跑再重开图，避免 700px 室外返程翻倍耗时。
            if (self.outdoor_run_icon_check_enabled
                    and self.outdoor_run_reassert_enabled
                    and not self._outdoor_run_post_calib_checked
                    and self._exit_vec_w is not None
                    and math.hypot(*self._exit_vec_w) < 20.0):
                self._outdoor_run_post_calib_checked = True
                if self._close_map(ctx, act):
                    self._grab_frame(ctx)
                    _skip_toggle = False
                    _fr = _ctx_frame(ctx)
                    if _fr is not None or self._run_icon_reader is not None:
                        try:
                            _ic = self.run_icon_reader.read(_fr)
                        except Exception:            # noqa: BLE001
                            _ic = None
                        if isinstance(_ic, dict) and _ic.get("present") is True \
                                and _ic.get("running") is True:
                            _skip_toggle = True
                    if not _skip_toggle:
                        self._outdoor_run_reasserted = False
                        self._outdoor_run_verified_running = False
                        self._maybe_reassert_outdoor_run(ctx, now, act, ready)
                    self._exit_pin = None
                    self._open_map_bare(ctx, act, ready)
            return True, None

        # ---- 沿路点向左侧（x 1270→660）走 ----
        wps = self.exit_outdoor_waypoints
        od_detour = None
        if is_base and wps:
            # 地标曾短暂丢失、之后恢复：按当前 base x 跳过已经走过的右侧路点，
            # 不回头重走（否则一次读丢就会把整段返程倒退）。
            while (self._exit_wp_idx < len(wps)
                   and wps[self._exit_wp_idx][0] > pos[0] + 10.0):
                self._exit_wp_idx += 1
            if self._exit_wp_idx < len(wps):
                tx, ty = wps[self._exit_wp_idx]
                dx, dy = tx - pos[0], ty - pos[1]
                if math.hypot(dx, dy) <= self.exit_outdoor_arrive_px:
                    self._exit_wp_idx += 1
                    if self._exit_wp_idx >= len(wps):
                        dx, dy = -60.0, 508.5 - pos[1]
                        self._exit_outdoor_extra += 1
                    else:
                        tx, ty = wps[self._exit_wp_idx]
                        dx, dy = tx - pos[0], ty - pos[1]
            else:
                # 到达最后一点圆形标记仍在：按 ex=-60, ey=508.5-py 续推最多 exit_outdoor_extra_max_steps 步
                dx, dy = -60.0, 508.5 - pos[1]
                self._exit_outdoor_extra += 1
                if self._exit_outdoor_extra > self.exit_outdoor_extra_max_steps:
                    if self.log:
                        self.log("[GlobalRoute] 室外返程最后一点续推 %d 步仍未进门 → "
                                 "关图交 Submit 等待（有限降级）"
                                 % self.exit_outdoor_extra_max_steps)
                    self._close_map(ctx, act)
                    self._begin_exit_submit_wait(ctx, now)
                    return True, None
        else:
            # 无地标保底：用同一张打开地图的屏幕位移保底推进（不卡死）。
            # ⚠️ 不覆盖 `_exit_wp_idx`：地标恢复后还能从正确路点续走。
            # ★ 2026-12-20 b47（D006 可回退）：卡死 → 直角三角形绕行（抬升→横穿→回落）。
            if self.exit_outdoor_detour_enabled:
                od_detour = self._od_detour_update(pos)
            if od_detour is not None:
                dx, dy, _od_tag = od_detour
            else:
                dx = -30.0
                dy = ((self._exit_outdoor_start_y - pos[1])
                      if self._exit_outdoor_start_y is not None else 0.0)
                # ★ 2026-12-07 b35 P0-3（D006 可回退）：无地标按净向西位移计进度，
                #   避免 Z 字折返虚增欧氏路程导致 x=1041 过早降速、x=784 提前关图干等 12s。
                if (self.exit_outdoor_net_x_progress_enabled
                        and self._exit_outdoor_start_x is not None):
                    od_progress = max(0.0, float(self._exit_outdoor_start_x) - float(pos[0]))
                else:
                    od_progress = float(self._exit_outdoor_traveled)
                if od_progress >= max(0.0, self._exit_route_len() - 20.0):
                    dx = -60.0
                    self._exit_outdoor_extra += 1
                    if self._exit_outdoor_extra > self.exit_outdoor_extra_max_steps:
                        self._close_map(ctx, act)
                        self._begin_exit_submit_wait(ctx, now)
                        return True, None

        # 连续卡滞（位移 < 5px）→ 向 y=508.5 中线纠偏，防顶墙空转。
        if is_base:
            if self._exit_outdoor_last_base is not None:
                moved = math.hypot(pos[0] - self._exit_outdoor_last_base[0],
                                   pos[1] - self._exit_outdoor_last_base[1])
                self._exit_outdoor_stuck = (self._exit_outdoor_stuck + 1
                                           if moved < 5.0 else 0)
                if self._exit_outdoor_stuck >= 2:
                    dx = -20.0 if dx < 0 else 20.0
                    dy = 508.5 - pos[1]
                    self._exit_outdoor_stuck = 0
            self._exit_outdoor_last_base = pos

        # ★ 2026-12-07 b35 P0-3（D006 可回退）：室外返程横向死区防 Z 字过冲——
        #   |dy| <= exit_outdoor_dy_dead_px 时屏蔽横向分量纯西直走；> 死区时降为
        #   精细步长一拍拉回中线（不再在 8<|dy|<24 区间发 1.2s 斜键反向过冲 33px）。
        dy_dead = float(self.exit_outdoor_dy_dead_px or 0.0)
        if od_detour is not None:
            eff_dy = dy          # b47 绕行：dy 是绕行目标差，不吃直走死区
        else:
            eff_dy = 0.0 if (dy_dead > 0.0 and abs(dy) <= dy_dead) else dy
        keys = self._exit_walk_keys(dx, eff_dy)
        if not keys and eff_dy != dy:
            keys = self._exit_walk_keys(dx, dy)
        if not keys:
            # 已经在到达半径内：本拍只记账，下一拍推进下一个路点。
            self._release_nav_hold(ctx)
            return True, None
        # ★ 2026-12-04 Step6 提速③（撤离去干等）：室外开阔直道用长巡航步长，
        #   左侧近门区/末路点/大幅 y 纠偏仍回精细步长（标定拍仍固定 0.6s 不变）。
        if (not is_base and self.exit_outdoor_net_x_progress_enabled
                and self._exit_outdoor_start_x is not None):
            od_near_prog = max(0.0, float(self._exit_outdoor_start_x) - float(pos[0]))
        else:
            od_near_prog = float(self._exit_outdoor_traveled)
        dy_needs_fine = (abs(dy) > dy_dead) if dy_dead > 0.0 else (abs(dy) >= 24.0)
        near = ((is_base and pos[0] <= self.exit_outdoor_room_x_max)
                or (bool(wps) and self._exit_wp_idx >= len(wps) - 1)
                or (not is_base
                    and od_near_prog
                    >= max(0.0, self._exit_route_len() - 180.0))
                or dy_needs_fine)
        if od_detour is not None:
            near = True      # b47 绕行：强制精细步长（0.6s），不走 1.2s 持续巡航
        step_sec = (self.exit_outdoor_near_step_sec if near
                    else self.exit_outdoor_step_sec)
        if od_detour is not None and self.exit_outdoor_detour_step_sec > 0:
            step_sec = self.exit_outdoor_detour_step_sec
        if step_sec <= 0:
            step_sec = 0.6
        use_od_cont = bool(
            self.exit_outdoor_continuous_enabled
            and not near
            and self._exit_calib_stage >= 3)
        if not use_od_cont:
            self._release_nav_hold(ctx)
        _od_prefix = (" " + _od_tag) if od_detour is not None else ""
        od_label = ("全局路线：室外返程%s WASD %s %.2fs @(%.0f,%.0f) wp=%d/%d d=%.0fpx"
                    % (_od_prefix, "+".join(keys), step_sec, pos[0], pos[1],
                       min(self._exit_wp_idx + 1, len(wps)), len(wps),
                       math.hypot(dx, dy)))
        if use_od_cont:
            od_label += "（持续）"
        ok, held = self._call_hold_keys(
            act, ctx, od_label, ready.get("motion", False), keys, step_sec,
            continuous=use_od_cont)
        if ok and held:
            self._nav_holding = True
            self._nav_held_keys = tuple(keys)
            self._nav_hold_last_t = float(now)
        elif not ok:
            self._release_nav_hold(ctx)
        else:
            self._nav_holding = False
            self._nav_held_keys = ()
            self._nav_hold_last_t = 0.0
        self._exit_outdoor_steps += 1
        self._exit_wp_idx = min(self._exit_wp_idx, len(wps))
        return True, None

    def _tick_exit_submit_wait(self, ctx, now, act, ready, percept):
        """EXIT_SUBMIT_WAIT：关图确认，交 Submit（一键提交 + 按 L）。

        ★ 2026-11-29 真机死循环（16:30:41–16:37 共 16 轮 Explore→Extract→MapNav→Explore）：
          旧超时直接 `return True, "Extract"` 且不改 phase，导致每拍重复交接。
          新逻辑：最多 2 轮开图复核（回室内重走 exit / 仍在室外回返程 / 室外无玩家
          再等一轮 Submit）；2 轮耗尽仍无按钮 → 停在 EVAC_HANDOFF 防重弹 Extract。
        """
        if self._map_open:
            self._close_map(ctx, act)
            try:
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()
            except Exception:                        # noqa: BLE001
                pass
        submit, settle, _door = self._exit_prompts(ctx, percept)
        if submit.get("found"):
            return True, "Submit"
        if settle.get("found"):
            return True, "Settle"
        if now - self._exit_submit_t0 < self.exit_submit_wait_sec:
            if (self.exit_prep_safebox_enabled and self._prep_room_confirmed
                    and not self._prep_safebox_done):
                # ★ 2026-12-07 b30：把本拍的 percept 传下去 → 封缄柜复用同帧共享 OCR。
                res = self._step_prep_safebox(ctx, now, act, ready, percept=percept)
                if res in ("Submit", "Settle"):
                    return True, res
            return True, None
        self._save_live_snap(ctx, "exit_submit_timeout", now, force=True)
        # 超时：最多两轮开图复核；仍见玩家圆形标记 → 回室外返程补进房间。
        if self._exit_submit_rechecks < 2:
            self._exit_submit_rechecks += 1
            # 重开图 = 新的视窗，上一段开图验过的 pin 必须作废（否则会拿旧平移量套新图）。
            self._exit_pin = None
            if self._open_map_bare(ctx, act, ready):
                frame, map_data, panel = self._read_exit_frame(ctx)
                player = map_data.get("player")
                if panel.get("found"):
                    # 竟看回「导航至出口」按钮 → 其实还在室内，关图回 NAV_OPEN 重走 exit。
                    if self._map_open:
                        self._close_map(ctx, act)
                    self._need_goal = True
                    self._target = {"id": "exit", "kind": "node", "xy": None}
                    self._target_spec = "exit"
                    self.phase = NAV_OPEN
                    if self.log:
                        self.log("[GlobalRoute] Submit 等待超时 → 复核读回「导航至出口」"
                                 "→ 仍在室内，回 NAV_OPEN 重走 exit")
                    return True, None
                if map_data.get("found") and not panel.get("found") \
                        and (player or {}).get("center"):
                    if self.log:
                        self.log("[GlobalRoute] Submit 等待超时 → 复核仍在室外（有玩家标记）"
                                 "→ 回 EXIT_OUTDOOR_WALK 补进房间")
                    if self._exit_walker is None:
                        self._begin_exit_outdoor_walk(now, player)
                    else:
                        self._exit_outdoor_t0 = now
                        self._exit_outdoor_steps = 0
                        self._exit_outdoor_extra = 0
                        self._exit_outdoor_gone = 0
                        self._exit_outdoor_lost = 0
                        # ★ 2026-12-20 b47：重入返程，绕行状态清零重新量。
                        self._od_detour_reset()
                    self.phase = EXIT_OUTDOOR_WALK
                    self._save_live_snap(ctx, "exit_outdoor_walk", now, force=True)
                    return True, None
                if self.is_in_prep_room(map_data, panel):
                    # 室外图 + 无导航按钮 + 无玩家 = 已在准备房间但 Submit 没弹出。
                    self._prep_room_confirmed = True
                    self._save_live_snap(ctx, "exit_submit_wait_no_player", now,
                                         force=True)
                    if self._map_open:
                        self._close_map(ctx, act)
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                    if self._exit_submit_rechecks < 2:
                        # ★ 2026-12-04 fix_140751（D006 可回退）：第 1 轮复核确认仍在
                        #   准备房间时，若封缄柜已扫完且仍有重试额度 → 同步复位交互态，
                        #   让下一拍先移步重试而不是白等 12s。
                        if (self.exit_prep_safebox_enabled
                                and self.exit_safebox_retry_max > 0
                                and self._prep_safebox_done
                                and self._safebox_retries
                                < self.exit_safebox_retry_max):
                            self._prep_safebox_done = False
                            self._safebox_sweeps = 0
                            self._safebox_t0 = float(now)
                        self._exit_submit_t0 = float(now)
                        return True, None
                    self._exit_submit_stuck_done = True
                    self._safebox_loot_rearm_t = float(now)
                    self._evac_handoff_ready = False
                    self.phase = EVAC_HANDOFF
                    if self.log:
                        self.log("[GlobalRoute] 确认已在准备房间（开图无玩家圆点）"
                                 "但未进 Submit（本局可能零产出）→ 停在 EVAC_HANDOFF 防重弹 Extract")
                    return True, None
            if self._map_open:
                self._close_map(ctx, act)
        # 只有连地图都没开出来 / 地图读不到，才允许交 Extract（且先退出本相位）。
        self._exit_submit_stuck_done = False
        self._evac_handoff_ready = False
        self.phase = EVAC_HANDOFF
        if self.log:
            self.log("[GlobalRoute] Submit 等待复核连地图都读不到 → 置 EVAC_HANDOFF 后交 Extract")
        return True, "Extract"

    def _phase_after_arrival(self, ctx, act, ready, percept):
        if self._evac_mode:
            self.phase = NAV_CLOSE
            return
        # 绿3.5 出入口/退出航点到点不关图不 Q；内箱航点继续走原 NAV_CLOSE→Q 链。
        if self._green35_active and self._green35_on_arrival():
            return
        tid = (self._target or {}).get("id")
        kind = (self._target or {}).get("kind")
        # ★ 2026-11-25 房间闭环：普通房间锚点到点就继续走，不关图、不 Q；
        #   只有固定槽位（wood/mixed/green7）和紫箱/雕像需要关图收口。
        if self.room_loop and not self._is_map_chest_target() \
                and tid != "statue" and kind != "statue":
            if self._room_loop_q_anchor():
                self._muse_pending = False
                self.phase = NAV_CLOSE
                return
            # ★ bug② patrol 锚点兜底 Q：patrol 模式 _room_loop_q_anchor 恒 False，旧逻辑到
            #   *_chest_* 刷新点直接 advance（地图保持不 Q）。若本房有「已插队但未开箱」记录
            #   落在该锚点附近 → 关图 Q 收口（NAV_CLOSE→Q_TRIGGER），不再站在真箱上走人。
            #   D006 回退：patrol_anchor_q_fallback_enabled=False = 旧 advance。
            if (self.patrol_anchor_q_fallback_enabled
                    and self.purple_patrol_route_enabled
                    and "_chest_" in str(tid)
                    and self._pending_unlooted_chests):
                axy = self._target_xy()
                if axy is not None and any(
                        math.hypot(p[0] - axy[0], p[1] - axy[1]) <= 60.0
                        for p in self._pending_unlooted_chests):
                    self._muse_pending = False
                    self._intercept_done = True
                    self.phase = NAV_CLOSE
                    if self.log:
                        self.log("[GlobalRoute] patrol 锚点 %s 附近有未开箱紫箱 → 关图 Q 兜底"
                                 % tid)
                    return
            if self.map_chest_intercept and self._map_open:
                self._intercept_chests(ctx, switch=True)
                self._intercept_done = True
                self._chest_scan_at = self.clock()
                if self._is_map_chest_target():
                    return
            self._room_loop_advance(self.clock())
            return
        # ★ 2026-11-25：绿4雕像（缪斯盒 10000）不能用 Q 扫描草草收尾，
        #   到达后关图 → `statue.interact_statue` 按 F 等外圈转完。
        self._muse_pending = bool(self.muse_priority and
                                  (tid == "statue" or kind == "statue"))
        self.phase = NAV_CLOSE

    def _target_xy(self):
        target = self._target or {}
        if target.get("kind") == "xy":
            return target.get("xy")
        try:
            node = self.graph.get_node(target.get("id"))
            return tuple(node["xy"]) if node and node.get("xy") else None
        except Exception:
            return None

    # ------------------------------------------------- 房间闭环（可选轻量模式）
    def _is_map_chest_target(self):
        return str((self._target or {}).get("id", "")).startswith("map_chest_")

    # ------------------------------------- 绿3.5 房中房子路线（无门交互 / 防困）
    def _in_green35_rect(self, xy):
        rect = tuple(getattr(self, "green35_rect", ()) or ())
        if len(rect) != 4 or not xy:
            return False
        try:
            x1, y1, x2, y2 = [float(v) for v in rect]
            x, y = float(xy[0]), float(xy[1])
        except Exception:                            # noqa: BLE001
            return False
        return (min(x1, x2) <= x <= max(x1, x2)
                and min(y1, y2) <= y <= max(y1, y2))

    def _green35_gate(self):
        g = tuple(getattr(self, "green35_gate_xy", ()) or ())
        if len(g) < 2:
            return (522.0, 114.0)
        try:
            return (float(g[0]), float(g[1]))
        except Exception:                            # noqa: BLE001
            return (522.0, 114.0)

    def _green35_busy(self):
        if self._green35_active:
            return True
        tgt = self._target or {}
        if str(tgt.get("id", "")).startswith("green35_") or tgt.get("green35_chest"):
            return True
        return any(str(t.get("id", "")).startswith("green35_")
                   or t.get("green35_chest") for t in self._queue)

    def _green35_activate(self, chest_tid, chest_xy):
        if not self.green35_subroute_enabled or not chest_tid or not chest_xy:
            return
        try:
            xy = (float(chest_xy[0]), float(chest_xy[1]))
        except Exception:                            # noqa: BLE001
            return
        self._green35_active = True
        self._green35_chest_tid = str(chest_tid)
        self._green35_chest_xy = xy
        self._green35_exit_pending = False
        self._green35_stage_t0 = 0.0
        if self.log:
            self.log("[GlobalRoute] 绿3.5 子路线启动：箱 %s@(%.1f,%.1f) → 唯一出入口(%.1f,%.1f)有序进出，无门交互"
                     % (chest_tid, xy[0], xy[1],
                        self._green35_gate()[0], self._green35_gate()[1]))

    def _green35_activate_from_gate(self, target):
        self._green35_activate(target.get("green35_tid"),
                               target.get("green35_xy"))

    def _green35_activate_from_chest(self, target):
        self._green35_activate(target.get("id"), target.get("xy"))

    def _green35_clear(self):
        self._green35_active = False
        self._green35_chest_tid = None
        self._green35_chest_xy = None
        self._green35_exit_pending = False
        self._green35_stage_t0 = 0.0

    def _green35_mark_chest_visited(self):
        xy = getattr(self, "_green35_chest_xy", None)
        if xy is None:
            return
        if xy not in self._visited_chests:
            self._visited_chests.append(xy)
        # ★ 2026-12-05 fix012126（D006）：绿3.5 箱未确认开箱即放弃/退出 → 归还名额；
        #   成功路径已在 _green35_complete_target 先按 confirmed 释放（此处无槽即 no-op）。
        self._release_quota_slot(xy=xy,
                                 tid=getattr(self, "_green35_chest_tid", None),
                                 confirmed=False)
        self._pending_unlooted_chests = [
            p for p in self._pending_unlooted_chests
            if math.hypot(p[0] - xy[0], p[1] - xy[1]) > 1.0]

    def _green35_clear_obstacles(self):
        nav = getattr(self, "_navigator", None)
        if nav is not None and hasattr(nav, "dynamic_blocked"):
            nav.dynamic_blocked = []

    def _green35_force_exit(self, now, why):
        """Q 完成/重试耗尽/航点超时后，强制沿唯一出入口退出，防止困在房中房。"""
        self._green35_mark_chest_visited()
        self._green35_clear_obstacles()
        self._green35_exit_pending = True
        self._q_target = None
        self._q_done = False
        self._q_loot_handed = False
        self._need_goal = True
        self._target_t0 = 0.0
        self._green35_stage_t0 = 0.0
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_replans = 0
        self._stuck_origin = None
        self._stuck_box_hist = []
        self._reset_stall()
        gate = self._green35_gate()
        self._target = {"id": "green35_exit", "kind": "xy", "xy": gate}
        self._target_spec = "green35_exit"
        self.phase = NAV_OPEN if not self._map_open else NAV_WALK
        if self.log:
            self.log("[GlobalRoute] 绿3.5 防困退出：%s → 走唯一出入口(%.1f,%.1f)"
                     % (why, gate[0], gate[1]))

    def _green35_handle_skip(self, now, reason):
        tid = str((self._target or {}).get("id", ""))
        if tid == "green35_exit":
            obs = getattr(self, "_last_obs", None)
            try:
                in_rect = self._in_green35_rect(
                    (float(obs["x"]), float(obs["y"])))
            except (TypeError, KeyError, ValueError, IndexError):
                in_rect = False
            # ★ 2026-12-04 215651（D006 可回退）：出口卡死先强制重试退出（清动态阻塞圆+
            #   走唯一出入口）；重试耗尽/开关关/人已出房才放弃。False = 旧直接放弃。
            if (self.green35_exit_recovery_enabled
                    and self._green35_exit_retries
                    < self.green35_exit_recovery_max
                    and in_rect):
                self._green35_exit_retries += 1
                self._green35_clear_obstacles()
                self._green35_force_exit(
                    now, "exit 卡死强制重试 %d/%d"
                    % (self._green35_exit_retries,
                       self.green35_exit_recovery_max))
                return True
            if self.log:
                self.log("[GlobalRoute] 绿3.5 退出航点仍卡死(%s) → 放弃本房继续巡检"
                         % reason)
            self._green35_mark_chest_visited()
            self._green35_clear_obstacles()
            self._green35_clear()
            self._need_goal = True
            self._target_t0 = 0.0
            if in_rect:
                # 人仍在房内：放弃前清障 + 置一次性标志，下次卡死强制带转角 3D 逃生
                # （窄房内直进/169° 大转角都撞墙）。
                self._green35_clear_obstacles()
                self._escape_force_turn_once = True
                if self.log:
                    self.log("[GlobalRoute] 绿3.5 放弃本房但人仍在房内 "
                             "→ 下次卡死强制带转角逃生")
            self._next_target()
            return True
        self._green35_force_exit(
            now, "航点 %s 卡死/超时(%s)" % (tid, reason))
        return True

    def _green35_complete_target(self, now, looted, xy, tgt, tid):
        if tid == "green35_gate":
            # 到唯一出入口后不 Q、不按 F，直接进内箱航点。
            self._need_goal = True
            self._target_t0 = 0.0
            self._green35_stage_t0 = 0.0
            self._next_target()
            return True
        if tid == "green35_exit":
            # ★ 215651：成功退出唯一出入口 → 强制重试计数清零。
            self._green35_exit_retries = 0
            self._green35_mark_chest_visited()
            self._green35_clear_obstacles()
            self._green35_clear()
            self._need_goal = True
            self._target_t0 = 0.0
            self._next_target()
            return True
        if not self._is_map_chest_target():
            return False
        if self._green35_chest_tid and tid != self._green35_chest_tid:
            return False
        if looted is False:
            if (self.chest_unlooted_retry_enabled
                    and self.chest_q_fail_retry_max > 0
                    and self._chest_retry.get(tid, 0)
                    < self.chest_q_fail_retry_max):
                self._chest_retry[tid] = self._chest_retry.get(tid, 0) + 1
                if xy is not None and xy not in self._pending_unlooted_chests:
                    self._pending_unlooted_chests.append(xy)
                self._q_target = None
                self._q_done = False
                self._q_loot_handed = False
                self._need_goal = True
                self._target = dict(tgt)
                self._target_spec = tid
                self._target_t0 = 0.0
                self._green35_stage_t0 = 0.0
                # P0：关图 Q 后重试必须先重开全览，否则 align:map_not_open 连 3 次退避。
                self.phase = (NAV_OPEN if (
                    self.chest_unlooted_reopen_map_enabled
                    and not self._map_open) else NAV_WALK)
                if self.log:
                    self.log("[GlobalRoute] 绿3.5 紫箱 %s 未开箱 → 重开全览重试 %d/%d"
                             % (tid, self._chest_retry[tid],
                                self.chest_q_fail_retry_max))
                return True
            self._release_quota_slot(xy=xy, tid=tid, confirmed=False)
            self._green35_force_exit(now, "Q 空扫重试耗尽")
            return True
        self._release_quota_slot(xy=xy, tid=tid, confirmed=True)
        self._green35_force_exit(now, "Q/Loot 完成")
        return True

    def _green35_on_arrival(self):
        tid = str((self._target or {}).get("id", ""))
        if tid == "green35_gate":
            if self.log:
                self.log("[GlobalRoute] 绿3.5 唯一出入口到点 → 进内箱（无门交互）")
            self._need_goal = True
            self._target_t0 = 0.0
            self._green35_stage_t0 = 0.0
            self._next_target()
            return True
        if tid == "green35_exit":
            if self.log:
                self.log("[GlobalRoute] 绿3.5 已退出唯一样出入口 → 结束子路线")
            # ★ 215651：成功退出唯一出入口 → 强制重试计数清零。
            self._green35_exit_retries = 0
            self._green35_mark_chest_visited()
            self._green35_clear_obstacles()
            self._green35_clear()
            self._need_goal = True
            self._target_t0 = 0.0
            self._next_target()
            return True
        return False

    def _target_timeout_sec(self):
        """当前目标的硬超时；room_loop 的普通锚点不能再用 180s。"""
        if self._green35_active and self.green35_stuck_sec > 0:
            return self.green35_stuck_sec
        if not self.room_loop or self._evac_mode:
            return self.target_timeout_sec
        if self._is_map_chest_target():
            return self.room_loop_chest_timeout_sec
        if self._room_loop_q_anchor():
            return self.room_loop_q_timeout_sec
        if (self._target or {}).get("id") == "statue":
            return max(self.room_loop_anchor_timeout_sec, 90.0)
        if (self.purple_patrol_route_enabled
                and self.room_loop_first_anchor_timeout_sec > 0
                and not self._visited and not self._failed):
            return max(self.room_loop_anchor_timeout_sec,
                       self.room_loop_first_anchor_timeout_sec)
        return self.room_loop_anchor_timeout_sec

    def _room_loop_q_anchor(self):
        if self.purple_patrol_route_enabled:
            return False
        tid = str((self._target or {}).get("id", ""))
        if self.simple_route:
            return tid in set(str(x) for x in self.simple_loot_targets)
        return tid in self.room_loop_q_targets

    def _room_loop_advance(self, now, why="arrived"):
        """普通房间锚点到点：保持地图打开，直接换下一个锚点，不关图、不 Q。"""
        tid = (self._target or {}).get("id", "?")
        if self.log:
            self.log("[GlobalRoute] 房间闭环：%s 到点(%s) → 下一锚点（地图保持）"
                     % (tid, why))
        self._intercept_done = False
        self._chest_scan_at = 0.0
        self._complete_target(now)

    def _room_loop_maybe_evac(self, now, why="loot_done"):
        """2 个紫箱 + 缪斯盒拿到后，闭环模式提前撤离，不再扫剩余锚点。"""
        if not self.room_loop or self._evac_mode:
            return False
        pending_chests = any(
            str(t.get("id", "")).startswith("map_chest_")
            for t in self._queue)
        # ★ 2026-12-03（D006）：巡检 + 背包增量确认开启时按 _purple_looted 判满；
        #   否则保持旧 _purple_added 计数（不破坏非巡检旧单测）。
        if (self.room_loop_evac_require_confirmed_chests
                and self.chest_bag_looted_confirm_enabled
                and self.purple_patrol_route_enabled):
            chests = self._purple_looted
        else:
            chests = self._purple_added
        if (self._muse_done and chests >= self.purple_chest_max
                and not pending_chests):
            if self.log:
                self.log("[GlobalRoute] 房间闭环目标达成（紫箱 %d/%d + 缪斯）→ 撤离"
                         % (chests, self.purple_chest_max))
            self.request_evac(why)
            return True
        return False

    # ------------------------------------- 174549 紫箱配额补猎（quota hunt · D006）
    @staticmethod
    def _hunt_room_key(tid):
        """锚点 ID → 房间键（b31 P0-2 智能过滤用）。`statue` 归绿4；其余取首段。"""
        s = str(tid or "").strip()
        if s == "statue":
            return "green4"
        return s.split("_", 1)[0]

    def _maybe_start_chest_hunt(self, now=None):
        """锚点队列耗尽且紫箱配额未满 → 按巡检锚点注入补猎队列（174549 · D006）。

        返回 True = 已注入 `map_chest_h*` 补猎目标（调用方须立即重选首目标返回、
        不走撤离）；False = 条件不满足 / 无候选。补猎复用现有「到点→Q 扫 + 配额
        确认」链路，不在检测器上猜半遮图标阈值。
        """
        if not (self.chest_quota_hunt_enabled
                and self.purple_patrol_route_enabled
                and self.room_loop
                and not self._evac_mode
                and not self._hunt_used):
            return False
        # 确认数口径与 _room_loop_maybe_evac 完全一致。
        if (self.room_loop_evac_require_confirmed_chests
                and self.chest_bag_looted_confirm_enabled
                and self.purple_patrol_route_enabled):
            chests = self._purple_looted
        else:
            chests = self._purple_added
        if chests >= self.purple_chest_max:
            return False
        t_now = float(self.clock() if now is None else now)
        # 真实对局倒计时（同步日志写入的 `_raid_deadline_at`）；读不到 = 不安全补猎。
        if self._raid_deadline_at is None:
            return False
        remain = float(self._raid_deadline_at) - t_now
        if remain < self.chest_quota_hunt_min_remain_sec:
            return False
        # 候选：巡检锚点 (id, xy)；跳过失败 / 绿3.5 / 已开过箱（visited 近邻）的房。
        # 字符串锚点（或元组但坐标缺失/不可解析）经 graph 节点解析坐标后纳入候选。
        # ★ 2026-12-05 fix012126（D006）：图标优先——「已插队但未开箱」账本里的
        #   箱坐标先注入，剩余名额再按锚点兜底；仅被 skip(stuck) 一次的锚点不因
        #   该次跳过被排除（visited/looted 排除保留）。False = 旧纯锚点候选逐字节。
        obs = self._last_obs or {}
        try:
            px, py = float(obs["x"]), float(obs["y"])
        except (KeyError, TypeError, ValueError, IndexError):
            px = py = None
        icon_cands = []
        if self.chest_hunt_icon_first:
            for p in self._pending_unlooted_chests:
                try:
                    ix, iy = float(p[0]), float(p[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if self._in_excluded_chest_rect((ix, iy)):
                    continue
                # 已确认开箱（looted）排除保留；仅 timeout-skip 写进 visited 的
                # 不进该集合——那正是本批要补的漏箱。
                if any(q is not None
                       and math.hypot(ix - q[0], iy - q[1])
                       <= self.map_chest_dedup_px
                       for q in self._looted_chest_coords):
                    continue
                if any(math.hypot(ix - qx, iy - qy)
                       <= self.map_chest_dedup_px
                       for (_t, qx, qy) in icon_cands):
                    continue
                icon_cands.append(("icon", ix, iy))
        # ★★★ 2026-12-07 b31 P0-2（D006 可回退）：**配额补猎智能候选过滤** ★★★
        #   ① 非容器航点（`statue`/`green2_pass`）不参与锚点补猎；
        #   ② 已有「确认开箱」的房间（最近锚点 ≤120px）里锚点降序到无箱房间之后
        #      （35px 去重口径在 ~75px 宽的绿4 房间内压不住 statue/green4_sw）；
        #   ③ 无图标来源的锚点补猎目标不重试（见 `_complete_target`）。
        #   `chest_hunt_filter_smart_enabled=False` ⇒ 全部跳过 = 逐字节旧行为。
        exclude_set = (set(self.chest_hunt_exclude_ids)
                       if self.chest_hunt_filter_smart_enabled else set())
        looted_rooms = set()
        if (self.chest_hunt_filter_smart_enabled
                and self.chest_hunt_looted_room_deprioritize_enabled
                and self._looted_chest_coords):
            # 全锚点坐标（含被排除/已失败锚点、含 statue）：用于把「已确认开箱坐标」
            # 归到最近房间；房间跨度 ~75px 时比 35px 去重口径更可靠。
            anchor_coords = []
            for _item in self.purple_patrol_targets:
                if isinstance(_item, (tuple, list)):
                    if not _item:
                        continue
                    _tid = str(_item[0])
                    _raw = _item[1] if len(_item) >= 2 else None
                elif isinstance(_item, str):
                    _tid, _raw = _item, None
                else:
                    continue
                try:
                    _ax, _ay = float(_raw[0]), float(_raw[1])
                except (TypeError, ValueError, IndexError):
                    try:
                        _node = self.graph.get_node(_tid)
                        _nxy = _node["xy"] if _node else None
                        _ax, _ay = float(_nxy[0]), float(_nxy[1])
                    except Exception:            # noqa: BLE001
                        continue
                anchor_coords.append((_tid, _ax, _ay))
            for _lp in self._looted_chest_coords:
                try:
                    _lx, _ly = float(_lp[0]), float(_lp[1])
                except (TypeError, ValueError, IndexError):
                    continue
                _best_tid, _best_d = None, None
                for (_atid, _ax, _ay) in anchor_coords:
                    _d = math.hypot(_ax - _lx, _ay - _ly)
                    if _best_d is None or _d < _best_d:
                        _best_tid, _best_d = _atid, _d
                if (_best_tid is not None and _best_d is not None
                        and _best_d <= 120.0):
                    looted_rooms.add(self._hunt_room_key(_best_tid))
        cands = []
        for item in self.purple_patrol_targets:
            if isinstance(item, (tuple, list)):
                if not item:
                    continue
                tid = str(item[0])
                raw_xy = item[1] if len(item) >= 2 else None
            elif isinstance(item, str):
                tid = item
                raw_xy = None
            else:
                continue
            if tid in exclude_set:
                continue
            _fail_reason = self._failed.get(tid)
            if _fail_reason is not None:
                if not (self.chest_hunt_icon_first
                        and str(_fail_reason) == "stuck"):
                    continue
            if tid.startswith("green35"):
                continue
            try:
                ax, ay = float(raw_xy[0]), float(raw_xy[1])
            except (TypeError, ValueError, IndexError):
                # 按 _next_target() 现有口径从 graph 节点取 xy；取不到/异常即跳过。
                try:
                    node = self.graph.get_node(tid)
                    nxy = node["xy"] if node else None
                    ax, ay = float(nxy[0]), float(nxy[1])
                except Exception:
                    continue
            if any(p is not None
                   and math.hypot(ax - p[0], ay - p[1]) <= self.map_chest_dedup_px
                   for p in self._visited_chests):
                continue
            if any(math.hypot(ax - qx, ay - qy) <= self.map_chest_dedup_px
                   for (_t, qx, qy) in icon_cands):
                continue
            cands.append((tid, ax, ay))
        if self.chest_hunt_filter_smart_enabled:
            # ★ b31 P0-2：锚点候选按「已开箱房间降序 → 距玩家升序 → 原序」排；
            #   图标候选（icon_cands）永远排在锚点之前，排序口径保持旧行为。
            def _hunt_sort_key(pair):
                _idx, (_tid, _hx, _hy) = pair
                _room_hit = 1 if (
                    self.chest_hunt_looted_room_deprioritize_enabled
                    and self._hunt_room_key(_tid) in looted_rooms) else 0
                if px is not None:
                    return (_room_hit, math.hypot(_hx - px, _hy - py), _idx)
                return (_room_hit, _idx)

            if px is not None:
                icon_cands.sort(key=lambda it: math.hypot(it[1] - px, it[2] - py))
            cands = [it for _i, it in sorted(enumerate(cands),
                                             key=_hunt_sort_key)]
        elif px is not None:
            icon_cands.sort(key=lambda it: math.hypot(it[1] - px, it[2] - py))
            cands.sort(key=lambda it: math.hypot(it[1] - px, it[2] - py))
        cands = icon_cands + cands
        if not cands:
            return False
        cands = cands[:max(1, int(self.chest_quota_hunt_max_rooms))]
        targets = [
            {"id": "map_chest_h%d" % (i + 1), "kind": "xy",
             "xy": (float(ax), float(ay)), "hunt": True, "screen_xy": None,
             "hunt_from_icon": bool(tid == "icon")}
            for i, (tid, ax, ay) in enumerate(cands)]
        self._queue = targets + self._queue
        self._hunt_used = True
        self._hunt_active = True
        self._hunt_t0 = t_now
        self._need_goal = True
        self.phase = NAV_OPEN if not self._map_open else NAV_WALK
        if self.log:
            if self.chest_hunt_icon_first:
                self.log("[GlobalRoute] 紫箱配额未满且锚点已尽 → 配额补猎 %d 房"
                         "（图标 %d + 锚点 %d，剩余 %.0fs）"
                         % (len(targets), min(len(icon_cands), len(targets)),
                            max(0, len(targets) - min(len(icon_cands), len(targets))),
                            remain))
            else:
                self.log("[GlobalRoute] 紫箱配额未满且锚点已尽 → 配额补猎 %d 房（剩余 %.0fs）"
                         % (len(targets), remain))
        return True

    def _maybe_expire_chest_hunt(self, now=None):
        """补猎预算到期 / 倒计时逼近 150s → 清剩余 hunt 目标转撤离（174549 · D006）。

        只移除 `hunt=True` 目标，绝不误伤非 hunt 目标；当前目标本身是 hunt 目标
        才清空并走 `_next_target()`（其尾段按配额/预算再决定撤离）。
        """
        if not self._hunt_active:
            return False
        t_now = float(self.clock() if now is None else now)
        eff_budget = float(self.chest_quota_hunt_budget_sec)
        if (eff_budget > 0
                and self.chest_quota_hunt_abundant_extend_sec > 0
                and self._raid_deadline_at is not None
                and (float(self._raid_deadline_at) - t_now)
                >= float(self.chest_quota_hunt_min_remain_sec)):
            eff_budget += float(self.chest_quota_hunt_abundant_extend_sec)
        over_budget = bool(eff_budget > 0 and (t_now - self._hunt_t0) >= eff_budget)
        low_remain = bool(
            self._raid_deadline_at is not None
            and (float(self._raid_deadline_at) - t_now) < 150.0)
        if not (over_budget or low_remain):
            return False
        self._hunt_active = False
        self._hunt_t0 = 0.0
        self._queue = [t for t in self._queue if not t.get("hunt")]
        if (self._target or {}).get("hunt"):
            self._target = None
            self._need_goal = True
            self._next_target()
        if self.log:
            self.log("[GlobalRoute] 配额补猎预算到期 → 转撤离")
        return True

    def _next_target(self):
        self._q_target = None
        self._q_done = False
        self._q_loot_handed = False
        self._target = None
        # ★ b18：换目标 ⇒ 标定死锁记账清零（同点计数只对当前目标有效）。
        self._calib_dead = None
        # ★ 2026-12-05 idv_b14_mapview_alignment（C）：新 goal 的路点前进次数归零。
        self._reset_wp_advance_state(None)
        while self._queue:
            target = self._queue.pop(0)
            tid = target.get("id")
            if tid in self._failed:
                continue
            if (self.purple_patrol_route_enabled and tid == "green4_north"
                    and not self._muse_done):
                self._failed[tid] = "muse_not_done"
                if self.log:
                    self.log("[GlobalRoute] 雕像未解锁 → 跳过绿4北侧内房 green4_north")
                continue
            xy = target.get("xy")
            if xy is None:
                try:
                    node = self.graph.get_node(tid)
                    xy = tuple(node["xy"]) if node and node.get("xy") else None
                except Exception:
                    xy = None
            if xy is None and target.get("kind") == "node" \
                    and tid not in ("exit",):
                self._failed[tid] = "unknown_node"
                continue
            self._target = target
            if tid == "green35_gate":
                self._green35_activate_from_gate(target)
            elif target.get("green35_chest"):
                self._green35_activate_from_chest(target)
            self._target_spec = tid if target.get("kind") == "node" else xy
            self._need_goal = True
            self._target_t0 = 0.0
            # ★ b31 P0-1：换目标 ⇒ 本目标迎战顺延累计清零。
            self._target_fight_paused_sec = 0.0
            self._stuck_anchor = None
            self._stuck_since = 0.0
            self._stuck_replans = 0
            self._stuck_origin = None
            self._stuck_box_hist = []
            self._reset_stall()
            if self.room_loop:
                # 每个锚点只扫一次当前地图；普通房间不关图，必须在这里重置，
                # 否则第一间房扫完后再也不会扫后续新揭示的房间。
                self._intercept_done = False
            self.phase = NAV_OPEN if not self._map_open else NAV_WALK
            self._session += 1
            if self.log:
                self.log("[GlobalRoute] 目标 → %s（剩余 %d）" % (tid, len(self._queue)))
            return
        # 全巡回完成 → 撤离
        # ★ 2026-11-28 缺陷 5：撤离期队列耗完也绝不回填、绝不丢 exit。
        if self._evac_mode:
            self._target = {"id": "exit", "kind": "node", "xy": None}
            self._target_spec = "exit"
            self._need_goal = True
            self.phase = NAV_OPEN if not self._map_open else NAV_WALK
            return
        # ★ 2026-12-04 174549（配额补猎 · D006）：锚点尽但紫箱配额未满 → 补猎队列，不直撤。
        #   注入后必须继续走正常目标选择（不能直接 return：`_target` 仍为 None 时
        #   `_tick_impl` 顶部 `request_evac("no_target")` 会把补猎误当无目标撤离）。
        if self._maybe_start_chest_hunt():
            return self._next_target()
        self.request_evac("loot_done")

    def _complete_target(self, now, looted=None):
        xy = self._target_xy()
        tgt = self._target or {}
        tid = str(tgt.get("id", ""))
        # 绿3.5 内箱 Q 结束后必须走退出航点；Q 空扫重试先重开全览。
        if (self._green35_active
                and self._green35_complete_target(now, looted, xy, tgt, tid)):
            return
        # ★ bug② 未开箱有界重试：Q 扫视耗尽/预算到期但未交 Loot（looted=False）→ 不记
        #   visited_chests（否则 35px 去重永久压掉真箱），把目标重插队首一次再试。
        #   D006 回退：chest_unlooted_retry_enabled=False / chest_q_fail_retry_max=0 = 旧立即丢。
        # ★ 2026-12-07 b31 P0-2（D006）：无图标来源的锚点补猎目标（从未见过地图图标）
        #   不重试，否则空扫时间翻倍（~44s → ~88s）。图标来源补猎与常规 `map_chest_*`
        #   目标仍保留 `chest_q_fail_retry_max` 重试。D006 关 = 逐字节旧行为。
        _skip_hunt_retry = bool(self.chest_hunt_no_retry_enabled
                                and tgt.get("hunt")
                                and not tgt.get("hunt_from_icon"))
        if (looted is False and self._is_map_chest_target()
                and not _skip_hunt_retry
                and self.chest_unlooted_retry_enabled
                and self.chest_q_fail_retry_max > 0
                and self._chest_retry.get(tid, 0) < self.chest_q_fail_retry_max):
            self._chest_retry[tid] = self._chest_retry.get(tid, 0) + 1
            if xy is not None and xy not in self._pending_unlooted_chests:
                self._pending_unlooted_chests.append(xy)
            self._q_target = None
            self._q_done = False
            self._need_goal = True
            self._target = dict(tgt)
            self._target_spec = tid
            if (self.chest_q_fail_native_nav_enabled
                    and self.chest_native_nav_enabled
                    and tid not in self._chest_native_tried):
                self._chest_q_fail_native_pending = True
            # P0（181057.log）：关图 Q 后重试不能设 NAV_WALK，否则 align:map_not_open
            # 连 3 次退避 6s。D006 关闭时保留旧行为。
            self.phase = (NAV_OPEN if (
                self.chest_unlooted_reopen_map_enabled and not self._map_open)
                else NAV_WALK)
            if self.log:
                self.log("[GlobalRoute] 紫箱 %s 未开箱 → 不记visited，重插队重试 %d/%d%s"
                         % (tid, self._chest_retry[tid], self.chest_q_fail_retry_max,
                            "（重开图后直转紫箱脚印导航）"
                            if self._chest_q_fail_native_pending else ""))
            return
        self._chest_q_fail_native_pending = False
        if xy is not None:
            self._visited.append(xy)
            # ★ 2026-12-01 lead（210342 问题② · D006）：q_loot_mark_looted_enabled=False 时
            #   looted=None（未确认开箱）不记 visited_chests，避免紫箱被过早 dedup 跳过。
            _skip_visited_none = (looted is None
                                  and not self.q_loot_mark_looted_enabled)
            if (self._is_map_chest_target() and not _skip_visited_none) or (
                not self.purple_patrol_route_enabled
                and (not self.room_loop or self._room_loop_q_anchor())
                and (self._target or {}).get("id") != "statue"
            ):
                self._visited_chests.append(xy)
            # 已开箱（looted=True）或最终放弃 → 从未 looted _pending 移除（供 patrol 兜底判据）。
            if looted is not False:
                self._pending_unlooted_chests = [
                    p for p in self._pending_unlooted_chests
                    if math.hypot(p[0] - xy[0], p[1] - xy[1]) > 1.0]
        # ★ 2026-12-05 fix012126（D006）：插队目标终局结算名额槽——开箱/未确认
        #   完成按 confirmed 释放；looted=False 且重试耗尽 = 未开箱 → 归还。
        if xy is not None and self._is_map_chest_target():
            self._release_quota_slot(xy=xy, tid=tid,
                                     confirmed=(looted is not False))
        if (self._target or {}).get("id") == "statue":
            self._muse_done = True
        self._q_target = None
        self._q_done = False
        self._need_goal = True
        if self.room_loop and self._room_loop_maybe_evac(now):
            return
        self._next_target()

    def _near_door(self, obs):
        if not obs.get("ok"):
            return False
        try:
            doors = [n for n in self.graph.list_nodes("door") if n.get("xy")]
        except Exception:
            return False
        for n in doors:
            if math.hypot(obs["x"] - n["xy"][0], obs["y"] - n["xy"][1]) \
                    <= self.door_check_radius_px:
                return True
        return False

    def _door_cooldown(self, now):
        return (now - self._door_checked_at) >= self.door_check_cd_sec

    # ------------------------------------------------ 内部：主动开门闭环
    def _nearest_graph_door(self, obs):
        """返回 `(node_xy, dist)`：MapGraph 里最近的门节点。"""
        if not obs.get("ok"):
            return None, None
        try:
            doors = [n for n in self.graph.list_nodes("door") if n.get("xy")]
        except Exception:                            # noqa: BLE001
            return None, None
        best_xy, best_d = None, None
        for n in doors:
            d = math.hypot(obs["x"] - n["xy"][0], obs["y"] - n["xy"][1])
            if best_d is None or d < best_d:
                best_xy, best_d = (float(n["xy"][0]), float(n["xy"][1])), float(d)
        return best_xy, best_d

    def _scan_map_doors(self, ctx, obs):
        """全览图找门：返回 `[{xy(canvas), screen, open, dist, angle, area}]`。

        缩放口径：`door_state.read_doors(scale=player_area/1215)` —— 玩家标记在
        全览档 area≈82（DOC `03_tap_mylocation` 是 87），门图标面积窗会等比缩到
        8~47 px²；在「我的位置」档 area≈500 时又自动放大回去。**不写死 1.0**。
        """
        frame = _ctx_frame(ctx)
        if frame is None:
            return []
        # ★ 2026-12-05 idv_b14_mapview_alignment（A · D006 可回退）：
        #   myloc 下 `scale=player_area/1215≈0.41`，门模板是 1.00 口径 ⇒ 必漏门。
        #   与 `_locate` 同闸：非全览帧一律不扫门（返回空，不产生假门坐标）。
        if self.locate_require_fullview:
            view = str(obs.get("map_view") or "")
            if view != "fullview":
                view, area, _vdata = self._frame_view_state(ctx, obs)
                if view != "fullview":
                    if self.log:
                        self.log("[GlobalRoute] 门扫描跳过：地图不在全览"
                                 "（view=%s area=%.0f）" % (view, area))
                    return []
        area = float(obs.get("player_area") or 0.0)
        if area <= 0.0:
            try:
                data = self.map_reader.read_location(frame) or {}
                area = float((data.get("player") or {}).get("area") or 0.0)
            except Exception:                        # noqa: BLE001
                area = 0.0
        if area <= 0.0:
            return []
        try:
            from core import door_state
            # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：只扫大地图面板 ROI（排除
            #   小地图/左背景黄条假门）+ PC 全览小尺度低饱和细黄线门补检；两开关全 False
            #   = 逐字节旧全屏扫 + 旧阈值。
            if (self.door_scan_map_roi_enabled
                    or self.door_scan_small_scale_relax_enabled):
                raw = door_state.read_doors(
                    frame, scale=area / door_state.REF_PLAYER_AREA,
                    map_roi=(door_state.MAP_PANEL_ROI
                             if self.door_scan_map_roi_enabled else None),
                    small_scale_relax=bool(
                        self.door_scan_small_scale_relax_enabled))
            else:
                raw = door_state.read_doors(frame, scale=area / door_state.REF_PLAYER_AREA)
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 全览门识别异常：%r" % (e,))
            return []
        ps = obs.get("player_screen") or (960.0, 540.0)
        sc = float(obs.get("scale") or 1.0)
        out = []
        for d in raw:
            dx, dy = float(d["xy"][0]), float(d["xy"][1])
            gx = float(obs["x"]) + sc * (dx - float(ps[0]))
            gy = float(obs["y"]) + sc * (dy - float(ps[1]))
            out.append({
                "xy": (gx, gy), "screen": (dx, dy),
                "open": bool(d.get("open")), "angle": d.get("angle"),
                "area": d.get("area"),
                "dist": math.hypot(gx - obs["x"], gy - obs["y"]),
            })
        return out

    def _door_is_skipped(self, xy, now):
        if not xy:
            return True
        for key, until in list(self._door_skips.items()):
            if now >= until:
                self._door_skips.pop(key, None)
                continue
            if math.hypot(xy[0] - key[0], xy[1] - key[1]) <= self.door_skip_radius_px:
                return True
        return False

    def _door_skip_key(self, xy):
        """同一扇门的画布坐标键（round 0.1px，与 `_remember_door_skip` 同口径）。"""
        return (round(float(xy[0]), 1), round(float(xy[1]), 1))

    # ------------------------------------------------ b27 门位聚簇计数（D006）
    def _door_spot_opened_count(self, xy):
        """b27：返回与 `xy` 同一门位（半径 `door_skip_radius_px`）已开次数之和。

        同一扇门全览坐标常抖 1~5px，按半径聚簇后累加最稳；`xy` 为空返回 0。
        D006：`door_max_per_spot_enabled=False` 时调用方不会用本结果做准入。
        """
        if not xy:
            return 0
        try:
            x, y = float(xy[0]), float(xy[1])
        except (TypeError, ValueError, IndexError):
            return 0
        radius = max(1.0, float(getattr(self, "door_skip_radius_px", 0.0) or 0.0))
        total = 0
        for spot in list(getattr(self, "_door_spot_counts", []) or []):
            try:
                sx, sy = float(spot[0][0]), float(spot[0][1])
                cnt = int(spot[1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.hypot(x - sx, y - sy) <= radius:
                total += cnt
        return total

    def _record_door_spot_open(self, xy):
        """b27：按 `door_skip_radius_px` 聚簇记录一次开门（坐标抖动累加同门位）。"""
        if not xy:
            return
        try:
            x, y = float(xy[0]), float(xy[1])
        except (TypeError, ValueError, IndexError):
            return
        radius = max(1.0, float(getattr(self, "door_skip_radius_px", 0.0) or 0.0))
        for spot in list(getattr(self, "_door_spot_counts", []) or []):
            try:
                sx, sy = float(spot[0][0]), float(spot[0][1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.hypot(x - sx, y - sy) <= radius:
                spot[1] = int(spot[1]) + 1
                return
        self._door_spot_counts.append([(x, y), 1])

    def _door_spot_capped(self, xy):
        """b27：该门位是否已达 `_eff_stuck_params()[2]` 次数上限。

        `door_max_per_spot_enabled=False` ⇒ 恒 False（逐字节旧行为，由
        `_maybe_begin_door` 顶部的全局 `_door_open_count` 闸负责）。
        """
        if not self.door_max_per_spot_enabled:
            return False
        return self._door_spot_opened_count(xy) >= int(
            self._eff_stuck_params()[2])

    def _remember_door_skip(self, xy, now, sec=None):
        if xy:
            ttl = self.door_skip_cd_sec if sec is None else float(sec)
            self._door_skips[self._door_skip_key(xy)] = \
                now + max(0.0, ttl)

    def _note_door_timeout(self, xy, now):
        """★ 2026-12-05 idv_b13_stability（D006 可回退）：同门连续 timeout 计数。

        同一 door canvas 坐标（round 0.1px）连续 timeout 达 `door_timeout_block_count`
        次 → `_remember_door_skip(xy, now, sec=door_timeout_block_ttl_sec)` 长冷却，
        让 `_maybe_begin_door`（经 `_route_closed_map_door` / stall 的
        `_door_is_skipped`）不再进入门相位。计数在非 timeout 结束时清零（`_finish_door`）。
        `door_timeout_block_count`/`door_timeout_block_ttl_sec` 任一为 0 ⇒ 不计数（旧行为）。
        """
        if (xy is None or self.door_timeout_block_count <= 0
                or self.door_timeout_block_ttl_sec <= 0):
            return 0
        key = self._door_skip_key(xy)
        cnt, last = self._door_timeout_counts.get(key, (0, 0.0))
        if last > 0 and now - last > self.door_timeout_block_ttl_sec:
            cnt = 0       # 距上次超时已超过冷却窗：重新从 1 累计（防跨时段误封）
        cnt += 1
        self._door_timeout_counts[key] = (cnt, float(now))
        if cnt >= self.door_timeout_block_count:
            self._door_timeout_counts[key] = (0, float(now))
            self._remember_door_skip(xy, now,
                                     sec=self.door_timeout_block_ttl_sec)
            if self.log:
                self.log("[GlobalRoute] 同门连续超时 %d 次 → 冷却 %.0fs"
                         % (self.door_timeout_block_count,
                            self.door_timeout_block_ttl_sec))
        return cnt

    def _route_target_xy(self, obs=None):
        """当前导航的下一路点/最终目标（画布坐标）；用于判门是否真的挡在路上。

        ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：传入 `obs` 且
        `door_route_lookahead_px > 0` 时，从 `wp_idx` 起跳过距玩家 < 该值的前缀路点
        （wp[0] 常几乎压在玩家身上，线段退化后任意方向都算「前方」，会把身后的门当
        挡路）。全部路点都 < lookahead → 回落 `_target_xy()`（有效时）否则末路点。
        `obs=None` / lookahead<=0 = 旧调用逐字节兼容。
        """
        try:
            wp = getattr(self.navigator, "waypoints", None) or []
            idx = int(getattr(self.navigator, "wp_idx", 0) or 0)
            if wp:
                idx = min(max(0, idx), len(wp) - 1)
                px = py = None
                if obs:
                    try:
                        px = float(obs["x"])
                        py = float(obs["y"])
                    except (KeyError, TypeError, ValueError):
                        px = py = None
                if (px is not None and py is not None
                        and self.door_route_lookahead_px > 0.0):
                    for p in wp[idx:]:
                        if not (isinstance(p, (tuple, list)) and len(p) >= 2):
                            continue
                        try:
                            if math.hypot(float(p[0]) - px,
                                          float(p[1]) - py
                                          ) >= self.door_route_lookahead_px:
                                return (float(p[0]), float(p[1]))
                        except (TypeError, ValueError, IndexError):
                            continue
                    fallback = self._target_xy()
                    if fallback is not None:
                        return fallback
                    last = wp[-1]
                    if isinstance(last, (tuple, list)) and len(last) >= 2:
                        return (float(last[0]), float(last[1]))
                    return None
                p = wp[idx]
                if isinstance(p, (tuple, list)) and len(p) >= 2:
                    return (float(p[0]), float(p[1]))
        except Exception:                            # noqa: BLE001
            pass
        return self._target_xy()

    def _door_on_route(self, obs, door_xy):
        """门到「玩家→下一路点」线段的垂距 ≤ door_on_route_px 才算挡路。

        全览档玩家周围可能同时出现 3~5 个门图标；不筛的话会去开旁边的门
        （一局 20 次上限很快烧完，还偏离路线）。线段判据比单纯最近更稳。
        ★ b22：目标路点改走 `_route_target_xy(obs)` 前向前瞻；线段退化（下一路点
        几乎压在玩家身上）且 lookahead 开启时，只认 `door_interact_px` 内的贴身门，
        不再无条件「任意方向都算前方」。
        """
        target = self._route_target_xy(obs)
        if target is None or not door_xy:
            return True
        px, py = float(obs["x"]), float(obs["y"])
        tx, ty = float(target[0]), float(target[1])
        vx, vy = tx - px, ty - py
        wx, wy = float(door_xy[0]) - px, float(door_xy[1]) - py
        seg2 = vx * vx + vy * vy
        if seg2 < 1e-6:
            if self.door_route_lookahead_px > 0.0:
                return bool(math.hypot(float(door_xy[0]) - px,
                                       float(door_xy[1]) - py)
                            <= self.door_interact_px)
            return True
        t = max(0.0, min(1.0, (wx * vx + wy * vy) / seg2))
        qx, qy = px + t * vx, py + t * vy
        perp = math.hypot(float(door_xy[0]) - qx, float(door_xy[1]) - qy)
        ahead = (wx * vx + wy * vy) >= -1e-6
        return bool(ahead and perp <= self.door_on_route_px)

    def _maybe_begin_door(self, ctx, act, obs, now):
        """门在路线前方 / 连续两拍被挡 → 进入 `DOOR_OPEN`。返回 True=本拍已占用。"""
        # ★ 194501（D006）：开门尝试上限取有效值（全局温和提速 → 撤离时间压）。
        # ★ b27（D006 可回退）：`door_max_per_spot_enabled=True` 时整局硬上限仍是
        #   `door_max_count`；`_eff_stuck_params()[2]`（2 / 时间压 1）改由
        #   `_door_spot_capped()` 按门位聚簇限制重复尝试，不再把整局所有后续门
        #   （尤其撤离最后一扇）锁死。False = 逐字节旧全局计数闸。
        if self.door_max_per_spot_enabled:
            if self._door_open_count >= int(self.door_max_count):
                return False
        elif self._door_open_count >= self._eff_stuck_params()[2]:
            return False
        if now - self._door_last_at < self.door_cooldown_sec:
            return False
        if not self._map_open:
            return False

        # ① 全览门图标：最近的一扇**关门**（已开的不碰，避免把门按回去）
        best = self._route_closed_map_door(ctx, obs, now)
        if best is not None:
            # ★ 2026-12-06（b23 · D006 可回退）：未标定态不抢跑关图逼近门。
            #   `set_goal(reset_vectors=True)` 后的首拍仍在标定探针期，`vec_w=None`
            #   时开门相位按默认键方向走，会背向真门空跑约 15s。门距 > 交互窗时
            #   让 NAV_WALK 先跑完 `calib_probe_sec=0.60` 探针标出真实 `vec_w`；
            #   已贴门（≤ door_interact_px）仍立即进门相位按 F。
            #   False = 逐字节旧行为。
            if (self.door_defer_until_calibrated_enabled
                    and getattr(self.navigator, "status", None) == "calibrating"
                    and float(best.get("dist", 999.0)) > self.door_interact_px):
                if self.log:
                    self.log("[GlobalRoute] 标定探针期且门距 %.1fpx > %.0fpx"
                             "→ 暂不进门相位，先让标定跑完探针"
                             % (float(best.get("dist", 0.0)),
                                self.door_interact_px))
                return False
            return self._begin_door(ctx, act, now, obs, best["xy"], "map")

        # ② 停滞兜底：连续两拍位移 < door_stall_px，且离图节点门 ≤ door_near_px。
        #    run5 的证据：地图一直开着、连续 W/S/S+D，角色却顶在门口不动；
        #    navigator 没有报 failed，旧 DOOR_CHECK 永远不会触发。
        if self._stall_count >= self.door_stall_ticks:
            node_xy, dist = self._nearest_graph_door(obs)
            # ★ 2026-12-03 190633：停滞兜底找门距离收紧（0 ⇒ 退回 door_near_px 旧行为）。
            stall_lim = (self.door_stall_max_dist_px
                         if self.door_stall_max_dist_px > 0 else self.door_near_px)
            if node_xy is not None and dist is not None \
                    and dist <= stall_lim \
                    and self._door_on_route(obs, node_xy) \
                    and not self._door_is_skipped(node_xy, now) \
                    and not self._door_spot_capped(node_xy):
                # ★ 2026-12-04 210844（D006）：stall 只是「附近有门节点」的纯假设；
                #   全览无路线前方关门图标时门可能本来就开着，按 F 只会把门关回去。
                #   210844 两次 stall 均白耗约 9s 直到「no_prompt」。False=旧纯假设。
                # ★ 2026-12-06 b27（D006 可回退）：玩家黄盘 `dist<=16px` 物理压住
                #   门图标时全览读不到关门 → 豁免图标门槛，进 DOOR_OPEN 由 3D 实检。
                if self.door_stall_require_icon_enabled \
                        and self._route_closed_map_door(ctx, obs, now) is None:
                    if (self.door_stall_occluded_px > 0.0
                            and dist <= self.door_stall_occluded_px):
                        if self.log:
                            self.log("[GlobalRoute] 玩家距门节点仅 %.1fpx ≤ %.0fpx"
                                     "（黄盘物理遮挡图标）→ 豁免图标门槛进门相位 3D 实检"
                                     % (dist, self.door_stall_occluded_px))
                    else:
                        if self.log:
                            self.log("[GlobalRoute] stall 门假设无图标证据 → 不进门相位")
                        return False
                return self._begin_door(ctx, act, now, obs, node_xy, "stall")

        # ③ ★ 2026-12-05 idv_b15_stall_door_icon（D006 可回退）：卡死点旁的全览关门图标。
        #   真机 20:21:13：center 房南墙东南角 (1140,597) 的白色双扇门小图标在
        #   `_scan_map_doors` 识别窗内，但 `f1_nodes.json` 没有 `center_south` door
        #   节点 ⇒ ② 的 `_nearest_graph_door` 永远找不到它，stall 兜底整段不成立；
        #   图标本身又被 `_door_on_route`（门到「玩家→下一路点」垂距）筛掉，因为
        #   下一路点在墙后。这里改用宽方向闸「门不在玩家背后」再取最近的一扇。
        #   只在 `_stall_count` 已累计到 `door_stall_ticks`（已确认卡死）时扫，绝不
        #   每拍扫门图标；没命中 → 维持旧行为返回 False，不新增任何盲按 F。
        #   `door_stall_icon_enabled=False` 或 `door_stall_icon_px=0` ⇒ 逐字节旧行为。
        if (self.door_stall_icon_enabled and self.door_stall_icon_px > 0.0
                and self._stall_count >= self.door_stall_ticks):
            stall_icon = self._stall_closed_map_door(ctx, obs, now)
            if stall_icon is not None:
                if self.log:
                    self.log("[GlobalRoute] 卡死点旁有全览关门图标 %.1fpx"
                             "（无图节点）→ 直接开门" % stall_icon["dist"])
                return self._begin_door(ctx, act, now, obs,
                                        stall_icon["xy"], "stall_icon")
        return False

    def _stall_closed_map_door(self, ctx, obs, now):
        """★ 2026-12-05 idv_b15_stall_door_icon：卡死点旁「不在背后」的最近关门图标。

        与 `_route_closed_map_door` 的唯一区别是方向闸：不要求门到「玩家→下一路点」
        线段的垂距 ≤ `door_on_route_px`（下一路点在墙后时好门会被整段筛掉），只要
        求门不在玩家背后（`(door-player)·(target-player) >= 0`）。距离上限
        `door_stall_icon_px`；「非全览不扫」闸由 `_scan_map_doors`（b14）保留。
        """
        px, py = float(obs["x"]), float(obs["y"])
        target = self._route_target_xy(obs)
        vx = vy = 0.0
        if target is not None:
            vx, vy = float(target[0]) - px, float(target[1]) - py
        best = None
        for d in self._scan_map_doors(ctx, obs):
            if d["open"]:
                continue
            if self._door_spot_capped(d["xy"]):
                continue
            if d["dist"] > self.door_stall_icon_px:
                continue
            if self._door_is_skipped(d["xy"], now):
                continue
            wx, wy = float(d["xy"][0]) - px, float(d["xy"][1]) - py
            if (wx * vx + wy * vy) < 0.0:
                continue              # 门在玩家背后：不是「路线前方」的替换候选
            if best is None or d["dist"] < best["dist"]:
                best = d
        return best

    def _route_closed_map_door(self, ctx, obs, now):
        """全览里「路线前方最近的关门」图标（map / stall 两分支共用同一读数源）。"""
        best = None
        for d in self._scan_map_doors(ctx, obs):
            if d["open"]:
                continue
            if self._door_spot_capped(d["xy"]):
                continue
            if d["dist"] > self.door_map_trigger_px:
                continue
            if self._door_is_skipped(d["xy"], now):
                continue
            if not self._door_on_route(obs, d["xy"]):
                continue
            if best is None or d["dist"] < best["dist"]:
                best = d
        return best

    def _begin_door(self, ctx, act, now, obs, target_xy, source):
        # 先关图，否则 F 只是地图操作；用户原话「得关掉地图交互」。
        if not self._close_map(ctx, act):
            if self.log:
                self.log("[GlobalRoute] 主动开门：关图失败，本拍放弃（%s）" % source)
            self._door_checked_at = now
            # 关图失败也要进冷却：否则全览门图标每拍都触发、每拍都撞同一道关图闸。
            self._door_last_at = now
            return False
        # 关图后必须重抓一帧：否则 ctx.frame 还是地图，DoorPromptReader 会把
        # 地图画面当局内气泡（全 False），白白耗掉 6s 超时。
        try:
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
        except Exception:                            # noqa: BLE001
            pass
        self._read_stamina(ctx, "door_begin")
        self._door_target_canvas = (float(target_xy[0]), float(target_xy[1]))
        self._door_from_xy = (float(obs["x"]), float(obs["y"]))
        self._door_source = source
        self._door_stage = "approach"
        self._door_t0 = now
        # ★ 2026-12-05 idv_b13_stability：每扇门必须清零扫视预算截止，禁止跨门沿用。
        self._door_sweep_deadline = 0.0
        self._door_next_at = now + self.door_prompt_wait_sec
        # 固定 3 小步在 72px 触发带内根本走不到门；按全览距离动态加步：
        # 步长按 4px 估（奔跑 0.18s≈4.5px、走路≈2px），上限 24 步/6s 硬超时。
        dist = math.hypot(float(target_xy[0]) - float(obs["x"]),
                          float(target_xy[1]) - float(obs["y"]))
        # ★ 2026-12-07 b34（D006 可回退）：逼近门前先转向面对门（详见 config 注释）。
        #   只读**已存在**的 navigator（`getattr(self, "_navigator", None)`），绝不
        #   触发 `navigator` property 的 lazy 实例化——门相位不应在无图环境抢建
        #   GlobalNavigator，也保证离线旧用例零副作用。
        self._door_face_done = False
        self._door_faced = False
        self._door_face_deg = 0.0
        self._door_visual_turns = 0
        if (self.door_face_before_approach_enabled
                and yaw_delta_deg is not None and dist > 1e-6):
            nav = getattr(self, "_navigator", None)
            walker = getattr(nav, "walker", None) if nav is not None else None
            vec_w = (getattr(walker, "vec_w", None)
                     if walker is not None else None)
            try:
                _vx, _vy = float(vec_w[0]), float(vec_w[1])
            except (TypeError, ValueError, IndexError):
                _vx = _vy = None
            if _vx is not None and math.hypot(_vx, _vy) > 1e-6:
                self._door_face_deg = float(yaw_delta_deg(
                    (_vx, _vy),
                    (float(target_xy[0]) - float(obs["x"]),
                     float(target_xy[1]) - float(obs["y"]))))
        if self.door_approach_step_px > 0.0:
            need = int(math.ceil(dist / self.door_approach_step_px))
        else:
            need = self.door_approach_steps
        self._door_steps_left = max(
            int(self.door_approach_steps),
            min(int(self.door_approach_max_steps), need))
        self._door_approach_rounds = 0
        self._door_verify_last_dist = (
            float(dist) if self.door_verify_reject_worse_enabled else None
        )
        # ★ 2026-12-04 223804：每扇门全新侧滑运行态（防上一扇门计数串门）。
        self._door_slide_rounds = 0
        self._door_slide_extra = 0
        self._door_extra_budget_sec = 0.0
        self._door_slide_flip = 0
        self._door_jump_tried = False
        # ★ 每一扇门都必须用**全新的边沿状态**：InteractPolicy 的 `_door_armed`
        #   在按过一次后会一直保持 False，直到“门提示消失”才重新武装。真机 run6
        #   第一扇门按完后提示没有在等待窗内消失 → 第二/三扇门被旧状态判成
        #   “门已按过一次”，明明全览是黄色竖线也拒绝按 F。门与门之间不能复用。
        self._door_policy = None
        self._door_pressed = False
        self._door_blind_pressed = False
        self._door_prompt_seen = None
        self._door_swept = False
        self._door_sweep_left = 0
        self._door_checked_at = now
        self.phase = DOOR_OPEN
        if self.log:
            self.log("[GlobalRoute] 关门挡路（%s）→ 关图逼近门 %s（距 %.1fpx）"
                     % (source, self._door_target_canvas,
                        math.hypot(target_xy[0] - obs["x"], target_xy[1] - obs["y"])))
        return True

    def _door_keys(self, dx, dy):
        """按当前标定向量的库内接口选键；无 walker 时退回 `keys_for`。"""
        try:
            walker = getattr(self.navigator, "walker", None)
            if walker is not None and hasattr(walker, "plan"):
                return list(walker.plan(dx, dy, dead_px=0.0) or [])
        except Exception:                            # noqa: BLE001
            pass
        try:
            from core.node_nav import keys_for
            return list(keys_for(dx, dy, 0.0) or [])
        except Exception:                            # noqa: BLE001
            return []

    def _door_prompt(self, ctx, percept):
        p = self._percept(ctx, percept)
        return self._safe_get(p, "door", {}) or {}

    def _finish_door(self, ctx, reason):
        if self.log:
            self.log("[GlobalRoute] 开门相位结束（%s）→ 重开全览继续原目标" % reason)
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：非 timeout 结束视为该门本次
        #   「连续超时」断链，清掉计数；长冷却不受影响（仍按 `_door_skips` TTL 生效）。
        if (self.door_timeout_block_ttl_sec > 0 and reason != "timeout"
                and self._door_target_canvas is not None):
            self._door_timeout_counts.pop(self._door_skip_key(
                self._door_target_canvas), None)
        self._door_sweep_deadline = 0.0
        self._door_stage = None
        self._door_pressed = False
        self._door_blind_pressed = False
        self._door_target_canvas = None
        self._door_from_xy = None
        # ★ 2026-12-07 b34（D006 可回退）：门前面向运行态随相位结束清零，
        #   下一扇门必须重新按新门方向计算转角。
        self._door_face_done = False
        self._door_faced = False
        self._door_face_deg = 0.0
        self._door_visual_turns = 0
        # 扫视过 360° 会改变镜头朝向；回到导航时必须重新 set_goal/标定，
        # 不能把“朝向没变”的旧缓存继续用。
        # ★ 2026-11-28 缺陷 3：未扫视直接按 F 开门时镜头没动 —— 这里**不得**调用
        #   `mark_camera_turned`（会把 `_need_goal` 置 True，破坏既有单测断言）。
        if self._door_swept:
            self.mark_camera_turned("door_sweep")
        self._door_swept = False
        self._door_sweep_left = 0
        # 下一扇门必须重新武装；不要复用本扇门的边沿/冷却。
        self._door_policy = None
        # 开门耗时不算卡死滞留：回导航后重新起表。
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_box_hist = []
        self._reset_stall()
        self.phase = NAV_OPEN
        # 原目标与已规划路点仍然有效；没扫视就不需要重新标定（很贵）。
        self._map_open = False

    def _entry_gate_press_allowed(self):
        """入口厅的等待房间门也用 gate 提示；只有玩家仍在入口区才按 F。

        深处遇到 gate 是真正的大门，按了会把角色放出楼，必须继续拒绝。
        """
        if not self.door_gate_press_entry or not self._door_target_canvas:
            return False
        ty = float(self._door_target_canvas[1])
        if ty < self.door_entry_gate_y_min:
            return False
        if self._door_from_xy:
            fy = float(self._door_from_xy[1])
            if fy < self.door_entry_gate_y_min - 35.0:
                return False
        return True

    # ---------------------------------------------- 门框角侧滑脱角（223804）
    def _door_approach_round_cap(self):
        """门逼近复核有效轮数上限：基础轮数 + 侧滑成功后的追加预算。

        ★ 2026-12-04 223804（D006 可回退）：侧滑改善一次就「预算 +1」，但追加
          总额不超过 `door_corner_slide_rounds`。开关关/0 ⇒ 恒等于旧
          `door_approach_rounds`，复核闸条件逐字节不变。
        """
        cap = max(0, int(self.door_approach_rounds))
        if self.door_corner_slide_enabled and self.door_corner_slide_rounds > 0:
            cap += min(max(0, int(self._door_slide_extra)),
                       int(self.door_corner_slide_rounds))
        return cap

    def _door_corner_slide(self, ctx, act, now, ready, base_xy):
        """★ 2026-12-04 223804（D006 可回退）：门框角侧滑脱角。

        真机 223804：直线瞄准门图标中心被人/门框角物理挡住，闭环复核距门恒定
        36.8px 无进展。这里沿「门方向」的正交两侧各走 `door_corner_slide_steps`
        小步（复用 `door_approach_step_sec` 与 `_hold_keys` 口径），每侧走完都
        开图重读玩家坐标复核距门（复用 `_open_map/_locate/_close_map/_grab_frame`）。

        返回 True = 某侧改善 ≥ `door_verify_progress_px`：更新 `_door_from_xy`、
        按新距离重算 `_door_steps_left`、追加复核预算并回 approach 继续逼近；
        False = 两侧均无改善（或开图/定位/关图失败）→ 调用方回落旧扫视路径。
        总轮数受 `door_corner_slide_rounds` 限制（方法入口即计数一次）。
        """
        if not self.door_corner_slide_enabled:
            return False
        if (self._door_target_canvas is None or base_xy is None
                or self.door_corner_slide_steps <= 0):
            return False
        if self._door_slide_rounds >= self.door_corner_slide_rounds:
            return False
        try:
            bx, by = float(base_xy[0]), float(base_xy[1])
            tx, ty = float(self._door_target_canvas[0]), \
                float(self._door_target_canvas[1])
        except (TypeError, ValueError, IndexError):
            return False
        dx, dy = tx - bx, ty - by
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            return False
        self._door_slide_rounds += 1
        base_dist = math.hypot(dx, dy)
        # 正交两侧（屏幕坐标 y 向下）：(-dy,dx) 与 (dy,-dx)；侧别翻转交替先试哪侧。
        sides = [("左", -dy, dx), ("右", dy, -dx)]
        if self._door_slide_flip % 2:
            sides = list(reversed(sides))
        self._door_slide_flip += 1
        for side_name, sx, sy in sides:
            keys = self._door_keys(sx, sy)
            if not keys:
                continue
            for _ in range(self.door_corner_slide_steps):
                act(ctx, "全局路线：门框角侧滑%s %s %.2fs"
                    % (side_name, "+".join(keys),
                       self.door_approach_step_sec),
                    ready.get("motion", False),
                    _hold_keys, ctx, keys, self.door_approach_step_sec)
                self._grab_frame(ctx)
                self._read_stamina(ctx, "door_slide")
            vdist = None
            px = py = None
            if self._open_map(ctx, act, ready):
                vobs = self._locate(ctx)
                if vobs.get("ok"):
                    try:
                        px, py = float(vobs["x"]), float(vobs["y"])
                        vdist = math.hypot(tx - px, ty - py)
                    except (TypeError, KeyError, ValueError):
                        vdist = None
                if not self._close_map(ctx, act):
                    self._grab_frame(ctx)
                    if self.log:
                        self.log("[GlobalRoute] 门逼近侧滑脱角：侧 %s 复核后关图"
                                 "失败 → 本拍放弃侧滑" % side_name)
                    return False
                self._grab_frame(ctx)
            if vdist is None:
                continue
            if self.log:
                self.log("[GlobalRoute] 门逼近侧滑脱角：侧 %s 距门 %.1f→%.1f"
                         % (side_name, base_dist, vdist))
            if base_dist - vdist >= self.door_verify_progress_px:
                self._door_from_xy = (px, py)
                if self.door_approach_step_px > 0.0:
                    need = int(math.ceil(vdist / self.door_approach_step_px))
                else:
                    need = self.door_approach_steps
                self._door_steps_left = max(
                    1, min(int(self.door_approach_max_steps), need))
                self._door_stage = "approach"
                self._door_verify_last_dist = vdist
                self._door_slide_extra += 1
                if self.door_slide_extra_budget_sec > 0.0:
                    _cap_extra = (
                        float(self.door_slide_extra_budget_sec)
                        * max(1, int(self.door_corner_slide_rounds))
                    )
                    self._door_extra_budget_sec = min(
                        _cap_extra,
                        float(self._door_extra_budget_sec)
                        + float(self.door_slide_extra_budget_sec),
                    )
                if self.log:
                    self.log("[GlobalRoute] 门逼近侧滑脱角：已绕开门框角 → "
                             "第 %d/%d 轮再逼近（预算 +1）"
                             % (self._door_approach_rounds,
                                self._door_approach_round_cap()))
                return True
        return False

    def _door_low_obstacle_jump(self, ctx, act, now, ready, base_xy):
        """b36 P0-1b（D006 可回退）：门前低矮家具阻挡且侧滑无效时朝门跳越障碍。"""
        if not self.door_stuck_jump_enabled or self._door_jump_tried:
            return False
        if self._door_target_canvas is None or base_xy is None:
            return False
        lo = self._check_low_obstacle(ctx)
        if not (lo.get("valid") and lo.get("is_low_obstacle")):
            return False
        try:
            bx, by = float(base_xy[0]), float(base_xy[1])
            tx = float(self._door_target_canvas[0])
            ty = float(self._door_target_canvas[1])
        except (TypeError, ValueError, IndexError):
            return False
        self._door_jump_tried = True
        base_dist = math.hypot(tx - bx, ty - by)
        keys = (["w"] if self._door_faced
                else (self._door_keys(tx - bx, ty - by) or ["w"]))
        max_j = min(2, max(1, int(self.stuck_jump_max_attempts or 2)))
        for idx in range(max_j):
            act(ctx, "全局路线：门前低矮障碍跳跃 %s+space（%d/%d）"
                % ("+".join(keys), idx + 1, max_j),
                ready.get("motion", False),
                _jump_move_keys, ctx, keys, self.stuck_jump_hold_sec)
            self._grab_frame(ctx)
            door = self._door_prompt(ctx, None) or {}
            if door.get("present") and door.get("kind") == "indoor_shut":
                self._door_steps_left = 0
                if self.log:
                    self.log("[GlobalRoute] 门前低矮障碍跳跃后见开门提示 → 立即准备按 F")
                return True
        vdist = None
        px = py = None
        if self._open_map(ctx, act, ready):
            vobs = self._locate(ctx)
            if vobs.get("ok"):
                try:
                    px, py = float(vobs["x"]), float(vobs["y"])
                    vdist = math.hypot(tx - px, ty - py)
                except (TypeError, KeyError, ValueError):
                    vdist = None
            self._close_map(ctx, act)
            self._grab_frame(ctx)
        if vdist is not None and (
                vdist <= self.door_interact_px
                or (base_dist - vdist) >= self.door_verify_progress_px):
            self._door_from_xy = (px, py)
            need = (int(math.ceil(vdist / self.door_approach_step_px))
                    if self.door_approach_step_px > 0.0
                    else self.door_approach_steps)
            self._door_steps_left = max(
                1, min(int(self.door_approach_max_steps), need))
            self._door_stage = "approach"
            self._door_verify_last_dist = vdist
            if self.log:
                self.log("[GlobalRoute] 门前低矮障碍跳跃成功：距门 %.1f→%.1fpx → 继续逼近"
                         % (base_dist, vdist))
            return True
        return False

    def _try_door_visual_face(self, ctx, now, act, ready):
        """b82 B2（D006 可回退）：门前无提示时复用棕色木门左右面积占比修正朝向。"""
        if (not self.door_visual_face_enabled
                or measure_brown_gate is None
                or self._door_stage != "approach"
                or self._door_visual_turns >= self.door_visual_max_turns
                or self.door_visual_turn_deg <= 0.0):
            return False
        frame = _ctx_frame(ctx)
        if frame is None or not hasattr(frame, "shape") or getattr(frame, "ndim", 0) != 3:
            return False
        try:
            h, w = int(frame.shape[0]), int(frame.shape[1])
        except (TypeError, ValueError, IndexError):
            return False
        if h <= 0 or w <= 0:
            return False
        sx, sy = float(w) / 1920.0, float(h) / 1080.0

        def _roi(x1, y1, x2, y2):
            return (int(round(x1 * sx)), int(round(y1 * sy)),
                    int(round(x2 * sx)), int(round(y2 * sy)))

        lr = measure_brown_gate(frame, roi=_roi(360, 180, 760, 900))
        cr = measure_brown_gate(frame, roi=_roi(760, 180, 1160, 900))
        rr = measure_brown_gate(frame, roi=_roi(1160, 180, 1560, 900))
        if not (lr.get("ok") and cr.get("ok") and rr.get("ok")):
            return False
        left_r = float(lr.get("ratio", 0.0) or 0.0)
        center_r = float(cr.get("ratio", 0.0) or 0.0)
        right_r = float(rr.get("ratio", 0.0) or 0.0)
        need = max(self.door_visual_min_ratio, center_r * self.door_visual_ratio_gain)
        if (left_r >= self.door_visual_min_ratio
                and left_r > center_r * self.door_visual_ratio_gain
                and left_r > right_r * 1.10):
            deg, side = -abs(self.door_visual_turn_deg), "左"
        elif (right_r >= self.door_visual_min_ratio
              and right_r > center_r * self.door_visual_ratio_gain
              and right_r > left_r * 1.10):
            deg, side = abs(self.door_visual_turn_deg), "右"
        else:
            return False
        try:
            turn_fn = _motion(ctx).turn_deg
        except Exception:                            # noqa: BLE001
            return False
        if not callable(turn_fn):
            return False
        self._door_visual_turns += 1
        ok = act(ctx, "全局路线：门前视觉面向修正%s %+.0f°(%d/%d)"
                 % (side, deg, self._door_visual_turns, self.door_visual_max_turns),
                 ready.get("motion", False), turn_fn, deg)
        if not ok:
            return False
        self._door_swept = True
        self._grab_frame(ctx)
        _t_now = (float(self.clock())
                  if self.door_sweep_clock_fresh_enabled
                  else float(now))
        self._door_next_at = _t_now + self.door_sweep_settle_sec
        if self.log:
            self.log("[GlobalRoute] 门前视觉面向修正：向%s转 %+.1f°"
                     "（L=%.2f C=%.2f R=%.2f，%d/%d，need>=%.2f）"
                     % (side, deg, left_r, center_r, right_r,
                        self._door_visual_turns, self.door_visual_max_turns, need))
        return True

    def _tick_door_open(self, ctx, now, act, ready, percept):
        ready = dict(ready or {})
        ready.setdefault("motion", True)
        # 硬超时：门可能根本没有提示（背面/隔墙），不能让 P4 永远站着。
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：扫视阶段另给独立预算，
        #   总截止 = max(相位起点+door_phase_timeout_sec, 扫视预算截止)。
        #   door_sweep_budget_sec=0 ⇒ `_door_sweep_deadline` 恒 0，旧判定逐字节不变。
        _door_deadline = 0.0
        if self.door_phase_timeout_sec > 0:
            _door_deadline = (
                self._door_t0
                + self.door_phase_timeout_sec
                + float(self._door_extra_budget_sec)
            )
        if self.door_sweep_budget_sec > 0 and self._door_sweep_deadline > 0:
            _door_deadline = max(_door_deadline, self._door_sweep_deadline)
        # ★ 2026-12-05 主控加固（b13 A 的边角）：已经按过 F ⇒ 至少等到开门动画
        #   `door_f_wait_sec` 确认完，别让"扫视预算刚好用尽"把一次**成功开门**
        #   记成 timeout（那会触发 B 的同门长冷却，反而把能开的门封掉）。
        #   ⚠️ 只在本来就有硬超时（`_door_deadline>0`）时生效；`door_phase_timeout_sec=0`
        #      的旧行为/测试桩逐字节不变。
        if self._door_pressed and _door_deadline > 0:
            _door_deadline = max(
                _door_deadline,
                float(self._door_last_press_at) + float(self.door_f_wait_sec) + 0.5)
        if _door_deadline > 0 and now >= _door_deadline:
            if (self.door_sweep_budget_sec > 0
                    and self._door_stage in ("sweep", "sweep_done") and self.log):
                self.log("[GlobalRoute] 门相位超时：扫视已跑 %d/%d"
                         % (self.door_sweep_views - self._door_sweep_left,
                            self.door_sweep_views))
            self._remember_door_skip(self._door_target_canvas, now)
            self._note_door_timeout(self._door_target_canvas, now)
            self._finish_door(ctx, "timeout")
            return True, None
        if self._map_open:
            self._close_map(ctx, act)
            try:
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()
            except Exception:                        # noqa: BLE001
                pass
            self._read_stamina(ctx, "door_reclose")
            self._door_next_at = now + self.door_prompt_wait_sec
            return True, None
        # ★ run6 真机：按完 F 后门提示可能**先消失一拍**（开门动画），旧代码只在
        #   `present and kind==indoor_shut` 里处理 `_door_pressed` → 提示一消失就
        #   掉进“继续逼近”分支，继续朝门走并把等待窗烧掉。按过 F 后必须无条件
        #   等 `door_f_wait_sec`，然后结束本门相位，绝不再逼近/重复按。
        if self._door_pressed:
            if now - self._door_last_press_at >= self.door_f_wait_sec:
                skip_ttl = (
                    self.door_blind_skip_sec
                    if (self._door_blind_pressed
                        and self.door_blind_skip_sec > 0)
                    else self.door_retry_after_press_sec
                )
                self._remember_door_skip(
                    self._door_target_canvas, now, skip_ttl)
                self._finish_door(ctx, "pressed")
            return True, None
        if now < self._door_next_at:
            return True, None

        # 扫视会改变镜头，不能再用主循环上一拍传入的旧 percept，必须重新感知门。
        door = self._door_prompt(ctx, None if self._door_swept else percept)
        kind = door.get("kind")
        present = bool(door.get("present"))
        self._door_prompt_seen = kind if present else None

        # 已开 / 大门：绝不按 F（按了会把刚开的门关回去 / 把角色放出楼）。
        # 例外：玩家仍在入口厅、目标是底部等待房间门，gate 只代表“推开这扇门”。
        if present and kind == "gate" and self._entry_gate_press_allowed():
            if door.get("active"):
                self._door_next_at = now + self.door_prompt_wait_sec
                return True, None
            ok = act(ctx, "全局路线：开门F（入口等待房间门）",
                     ready.get("motion", False), ctx.inp.key_tap, "f", hold_ms=90)
            if ok:
                self._door_pressed = True
                self._door_last_press_at = now
                self._door_open_count += 1
                # ★ b27（D006）：按门位聚簇记账（入口等待房间门同样算一扇门位）。
                self._record_door_spot_open(self._door_target_canvas)
                self._door_last_at = now
                if self.log:
                    self.log("[GlobalRoute] 已按 F 推开入口等待房间门（第 %d 次）"
                             % self._door_open_count)
            self._door_next_at = now + self.door_f_wait_sec
            return True, None
        if present and kind in ("indoor_opened", "gate"):
            self._remember_door_skip(self._door_target_canvas, now)
            self._finish_door(ctx, "prompt_%s" % kind)
            return True, None

        # 室内门·未开：走 InteractPolicy 的边沿触发，只在「气泡在 + 未 active」按一次。
        if present and kind == "indoor_shut":
            if door.get("active"):
                if self.log:
                    self.log("[GlobalRoute] 门提示进度环在转 → 等它转完，不重复按 F")
                self._door_next_at = now + self.door_prompt_wait_sec
                return True, None
            d = self.door_policy.decide(door, None, now)
            if d.get("act"):
                ok = act(ctx, "全局路线：开门F（%s）" % d.get("label", ""),
                         ready.get("motion", False),
                         ctx.inp.key_tap, "f", hold_ms=90)
                if ok:
                    self._door_pressed = True
                    self._door_last_press_at = now
                    self._door_open_count += 1
                    # ★ b27（D006）：按门位聚簇记账（同门位半径内累加）。
                    self._record_door_spot_open(self._door_target_canvas)
                    self._door_last_at = now
                    if self.log:
                        self.log("[GlobalRoute] 已按 F 开门（第 %d 次）：%s"
                                 % (self._door_open_count, d.get("label", "")))
                self._door_next_at = now + self.door_f_wait_sec
                return True, None
            if self.log and d.get("why"):
                self.log("[GlobalRoute] 门提示在但暂不按：%s" % d.get("why"))
            self._door_next_at = now + self.door_prompt_wait_sec
            return True, None

        # ★ 2026-12-07 b34（D006 可回退）：逼近前先原地转向面对门。
        #   门在身后/侧后时旧 `_door_keys` 按转向前 vec_w 会选 s/a/d 背向门走，
        #   逼近 10~20 步也进不了交互窗。这里只转一次：成功则 `_door_faced=True`，
        #   后续逼近固定发 w 正面走进门；失败/开关关 = 逐字节旧选键。
        if (self.door_face_before_approach_enabled
                and not self._door_face_done
                and self._door_stage == "approach"
                and abs(self._door_face_deg) >= self.door_face_min_deg):
            self._door_face_done = True
            try:
                turn_fn = _motion(ctx).turn_deg
            except Exception:                        # noqa: BLE001
                turn_fn = None
            if callable(turn_fn):
                ok = act(ctx, "全局路线：面向门转向 %+.0f°" % self._door_face_deg,
                         ready.get("motion", False), turn_fn,
                         self._door_face_deg)
                if ok:
                    self._door_faced = True
                    self._door_swept = True
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                    _t_now = (float(self.clock())
                              if self.door_sweep_clock_fresh_enabled
                              else float(now))
                    self._door_next_at = _t_now + self.door_sweep_settle_sec
                    if self.log:
                        self.log("[GlobalRoute] 门逼近前先面向门转向"
                                 " %+.1f° → 改用 w 正面逼近"
                                 % self._door_face_deg)
                    return True, None

        # 没有提示 → 朝门再走一小步（短步，防 1.05s 主步冲过门框）。
        if self._door_steps_left > 0 and self._door_from_xy and self._door_target_canvas:
            dx = self._door_target_canvas[0] - self._door_from_xy[0]
            dy = self._door_target_canvas[1] - self._door_from_xy[1]
            # ★ 2026-12-07 b34（D006 可回退）：已转向正面朝门 → 直接 w 直行；
            #   否则沿用旧 `_door_keys`（转向前 vec_w）。
            keys = ["w"] if self._door_faced else self._door_keys(dx, dy)
            if keys:
                ok = act(ctx, "全局路线：逼近门 %s %.2fs" % ("+".join(keys),
                                                          self.door_approach_step_sec),
                         ready.get("motion", False),
                         _hold_keys, ctx, keys, self.door_approach_step_sec)
                self._door_steps_left -= 1
                if ok:
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                    self._read_stamina(ctx, "door_step")
                if self.log:
                    self.log("[GlobalRoute] 逼近门：%s（剩 %d 步）"
                             % ("+".join(keys), self._door_steps_left))
                self._door_next_at = now + self.door_prompt_wait_sec
                return True, None

        # ★ 2026-11-30 lead（bug① · D006）：闭环复核——小步走完仍无提示，重开图
        #   重读玩家坐标，重算到门距离；仍 > door_interact_px 且未超轮数 → 用新起点
        #   再逼近一轮（修正开环步长偏差/奔跑过冲）；落进窗或轮数耗尽 → 关图进扫视。
        if (self.door_approach_verify and self._door_stage == "approach"
                and self._door_steps_left <= 0
                and self._door_target_canvas is not None
                and self._door_approach_rounds < self._door_approach_round_cap()):
            verified = False
            _slide_try = False
            _verify_xy = None
            if self._open_map(ctx, act, ready):
                vobs = self._locate(ctx)
                if vobs.get("ok"):
                    px, py = float(vobs["x"]), float(vobs["y"])
                    _verify_xy = (px, py)
                    tx, ty = self._door_target_canvas
                    vdist = math.hypot(tx - px, ty - py)
                    self._door_approach_rounds += 1
                    # ★ 2026-12-01 lead（210342 问题① · D006）：复核无进展中断。上一轮重读
                    #   距门与本轮几乎不变（<door_verify_progress_px）说明再逼近也走不动（被
                    #   摆放物/门框挡住）→ 不再重复逼近，直接落扫视找气泡，省时间。
                    if self.door_verify_reject_worse_enabled:
                        _no_progress = bool(
                            self.door_approach_verify_no_progress_break
                            and self._door_verify_last_dist is not None
                            and (self._door_verify_last_dist - vdist)
                            < self.door_verify_progress_px)
                    else:
                        _no_progress = bool(
                            self.door_approach_verify_no_progress_break
                            and self._door_verify_last_dist is not None
                            and abs(vdist - self._door_verify_last_dist)
                            < self.door_verify_progress_px)
                    self._door_verify_last_dist = vdist
                    # ★ 2026-12-04 223804（D006 可回退）：无进展且开关开 → 先侧滑脱角
                    #   （门框角挡住直线逼近时，原地扫视/盲 F 都够不到交互窗）。
                    _slide_try = bool(
                        _no_progress
                        and self.door_corner_slide_enabled
                        and self._door_slide_rounds < self.door_corner_slide_rounds
                        and vdist > self.door_interact_px)
                    _approach_target_px = (
                        self.door_tight_approach_px
                        if self.door_tight_approach_px > 0.0
                        else self.door_interact_px
                    )
                    if vdist > _approach_target_px and not _no_progress:
                        self._door_from_xy = (px, py)
                        need = (int(math.ceil(vdist / self.door_approach_step_px))
                                if self.door_approach_step_px > 0
                                else self.door_approach_steps)
                        self._door_steps_left = max(
                            1, min(int(self.door_approach_max_steps), need))
                        self._door_stage = "approach"
                        verified = True
                        if self.log:
                            self.log("[GlobalRoute] 门逼近闭环复核：重读距门 %.1fpx"
                                     "（>%.0f）→ 第 %d/%d 轮再逼近"
                                     % (vdist, _approach_target_px,
                                        self._door_approach_rounds,
                                        self._door_approach_round_cap()))
                    elif _slide_try:
                        pass
                    elif _no_progress and self.log:
                        self.log("[GlobalRoute] 门逼近闭环复核：距门 %.1fpx 无进展"
                                 "（<%.1fpx）→ 停止重复逼近，进扫视"
                                 % (vdist, self.door_verify_progress_px))
                    elif self.log:
                        self.log("[GlobalRoute] 门逼近闭环复核：已落进交互窗"
                                 "（距门 %.1fpx≤%.0f）→ 进扫视找气泡"
                                 % (vdist, _approach_target_px))
                self._close_map(ctx, act)
                self._grab_frame(ctx)
            if verified:
                self._door_next_at = now + self.door_prompt_wait_sec
                return True, None
            if _slide_try:
                improved = self._door_corner_slide(
                    ctx, act, now, ready, _verify_xy)
                if improved:
                    self._door_next_at = now + self.door_prompt_wait_sec
                    return True, None
                if self._door_low_obstacle_jump(
                        ctx, act, now, ready, _verify_xy):
                    self._door_next_at = now + self.door_prompt_wait_sec
                    return True, None
                if self.log:
                    self.log("[GlobalRoute] 门逼近侧滑脱角：两侧均无改善 → 进扫视")

        if (self._door_stage == "approach"
                and self._try_door_visual_face(ctx, now, act, ready)):
            return True, None

        # 走完小步仍无提示 ⇒ 先原地扫视 360°：门在背面/侧向时，
        # `DoorPromptReader` 只有转过去才看得到气泡；扫到 `indoor_shut` 会走上面的
        # 正常按 F 分支，扫到 `indoor_opened/gate` 则直接结束、不误按。
        if self.door_sweep_enabled and self._door_stage == "approach":
            self._door_stage = "sweep"
            self._door_sweep_left = max(0, int(self.door_sweep_views))
            # ★ 2026-12-05 idv_b13_stability：进入 sweep 这一刻起独立计预算。
            # ★ 2026-12-07 b34（D006 可回退）：同拍内同步复核/侧滑可能已跑 ~9s，
            #   tick 入口 `now` 过期会偷走预算；True 用 `self.clock()` 现读起算。
            if self.door_sweep_budget_sec > 0:
                _sweep_now = (float(self.clock())
                              if self.door_sweep_clock_fresh_enabled
                              else float(now))
                self._door_sweep_deadline = _sweep_now + self.door_sweep_budget_sec
            if self.log:
                self.log("[GlobalRoute] 门相位 %s：无提示，开始原地扫视 %d×%.0f°%s"
                         % (self._door_source, self._door_sweep_left,
                            self.door_sweep_deg,
                            ("（预算 %.0fs）" % self.door_sweep_budget_sec)
                            if self.door_sweep_budget_sec > 0 else ""))
        if self.door_sweep_enabled and self._door_stage == "sweep":
            if self._door_sweep_left > 0:
                self._door_sweep_left -= 1
                self._door_swept = True
                _turn_t0 = self.clock()
                try:
                    turn_fn = _motion(ctx).turn_deg
                except Exception:                    # noqa: BLE001
                    turn_fn = None
                if turn_fn is not None:
                    act(ctx, "全局路线：门相位扫视 %d/%d %.0f°"
                        % (self.door_sweep_views - self._door_sweep_left,
                           self.door_sweep_views, self.door_sweep_deg),
                        ready.get("motion", False), turn_fn, self.door_sweep_deg)
                try:
                    grab = getattr(ctx, "grab", None)
                    if callable(grab):
                        grab()
                except Exception:                    # noqa: BLE001
                    pass
                # ★ 2026-11-30 lead（bug① · D006）：settle 从**转向完成后**起算。
                #   旧版 now 是转向前 tick 起点，turn_deg(45°)≈0.2s 已吃掉整个 settle，
                #   每视图实际稳定等待≈0 → 抓帧滞后镜头。把实测转向耗时叠加到本拍
                #   now，不直接写 clock() 绝对值（测试桩/调用方时钟域可能不同）。
                try:
                    _turn_elapsed = max(
                        0.0, float(self.clock()) - float(_turn_t0))
                except Exception:                    # noqa: BLE001
                    _turn_elapsed = 0.0
                _settle_base = (now + _turn_elapsed
                                if self.door_sweep_settle_after_turn else now)
                self._door_next_at = _settle_base + self.door_sweep_settle_sec
                if self.log:
                    _sweep_budget = ""
                    if (self.door_sweep_budget_sec > 0
                            and self._door_sweep_deadline > 0):
                        # ★ 2026-12-07 b34（D006 可回退）：日志剩余预算同口径用
                        #   新鲜时钟；False = tick 入口 `now`（旧行为）。
                        _log_now = (float(self.clock())
                                    if self.door_sweep_clock_fresh_enabled
                                    else float(now))
                        _sweep_budget = "，预算剩 %.1fs" % max(
                            0.0, self._door_sweep_deadline - _log_now)
                    self.log("[GlobalRoute] 门相位扫视：剩 %d 次，等提示%s"
                             % (self._door_sweep_left, _sweep_budget))
                return True, None
            self._door_stage = "sweep_done"

        # 扫视完仍无「未开门」气泡 ⇒ 只有 map 来源（全览图标明确是关门）才允许
        # 盲按一次 F；stall 来源无法确认开/关，盲按可能把原本开着的门关回去，
        # 真机 21:40 已复现：连按 F 后人物卡在门口不动。
        # 走完小步仍无「未开门」气泡 ⇒ 真机兜底：门就在面前时提示可能读不到，
        # 盲按一次 F（只在本门相位、已由门图标/停滞确认是门）；然后等开门动画。
        allow_blind = bool(
            self.door_blind_f_enabled
            and (self._door_source == "map" or self.door_blind_f_stall_enabled))
        # ★ 2026-12-04 223804（D006 可回退）：已有复核距门且仍在交互窗外 → 禁盲按 F。
        #   真机 223804 人停在 36.8px 外盲目按 F 必空按，白耗等待还拖到相位超时。
        #   无复核距离（None）= 旧行为，保持盲按逻辑逐字节不变。
        _blind_out_of_window = bool(
            self.door_blind_f_require_window
            and self._door_verify_last_dist is not None
            and self._door_verify_last_dist > self.door_interact_px)
        if allow_blind and not self._door_pressed and _blind_out_of_window:
            if self.log:
                self.log("[GlobalRoute] 盲按 F 抑制：距门 %.1fpx 在交互窗外"
                         % float(self._door_verify_last_dist))
            self._remember_door_skip(self._door_target_canvas, now)
            self._finish_door(ctx, "out_of_window")
            return True, None
        if allow_blind and not self._door_pressed:
            ok = act(ctx, "[GlobalRoute] 无门提示 → 盲开门 F 兜底",
                     ready.get("interact", True), ctx.inp.key_tap, "f")
            self._door_pressed = True
            self._door_blind_pressed = True
            self._door_last_press_at = now
            self._door_stage = "pressed"
            if self.log:
                self.log("[GlobalRoute] 门相位 %s：无「室内门·未开」提示（seen=%r）"
                         " → 盲按 F 兜底（结果=%s）"
                         % (self._door_source, self._door_prompt_seen,
                            "成功" if ok else "被闸门拦"))
            if self.door_blind_f_wait_sec > 0:
                time.sleep(self.door_blind_f_wait_sec)
            try:
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()
            except Exception:                    # noqa: BLE001
                pass
            return True, None
        # 走完小步仍无「未开门」气泡 ⇒ 记下这扇门，20s 内不再试（避免原地循环）。
        if self.log:
            self.log("[GlobalRoute] 门相位 %s：无「室内门·未开」提示（seen=%r）→ 记跳过"
                     % (self._door_source, self._door_prompt_seen))
        _np_ttl = (
            self.door_stall_no_prompt_skip_sec
            if (self._door_source == "stall"
                and self.door_stall_no_prompt_skip_sec > 0)
            else None
        )
        self._remember_door_skip(self._door_target_canvas, now, sec=_np_ttl)
        self._finish_door(ctx, "no_prompt")
        return True, None

    # ----------------------------------------------------- 内部：走动/奔跑与体力
    def _read_inventory(self, ctx, now):
        """地图关闭时读底部道具槽（武器/嗅盒/夜视），并更新 `ctx.weapon_slot`。"""
        if not self.inventory_enabled or self._map_open:
            return None
        if self._inventory_last_at and now - self._inventory_last_at < self.inventory_read_cd_sec:
            return None
        self._inventory_last_at = now
        try:
            r = self.inventory_reader.read(_ctx_frame(ctx))
        except Exception as e:                        # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 道具槽读取异常：%r" % (e,))
            return None
        if not isinstance(r, dict) or not r.get("ok"):
            return None
        try:
            ctx.item_slots = r
        except Exception:                             # noqa: BLE001
            pass
        weapon = r.get("weapon_slot")
        ws = str(weapon) if weapon is not None else None
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：猜的槽不许切。
        #   `weapon_confident=True`（真实武器模板匹配）才更新武器槽；
        #   `weapon_guess=True` 且开关关闭时：有历史 confident 槽 → 沿用它；
        #   从未见过真实武器图标 → 不写 `self._weapon_slot` / `ctx.weapon_slot`。
        _confident = bool(r.get("weapon_confident"))
        _guess = bool(r.get("weapon_guess"))
        _slot = None
        _trusted = self._weapon_slot_trusted
        if ws in ("1", "2", "3", "4"):
            if _confident:
                self._weapon_confident_slot = ws
                _slot, _trusted = ws, True
                self._weapon_guess_log_key = None
            elif _guess and not self.weapon_guess_switch_enabled:
                if self._weapon_confident_slot:
                    _slot = self._weapon_confident_slot
                    _trusted = True
                else:
                    _trusted = False
                    _score = float(((r.get("slots") or {}).get(ws) or {})
                                   .get("score") or 0.0)
                    _key = (ws, round(_score, 3))
                    if self._weapon_guess_log_key != _key:
                        self._weapon_guess_log_key = _key
                        if self.log:
                            self.log("[GlobalRoute] 道具槽猜测 %s(%.2f) 不采纳"
                                     "（未见过真实武器图标）" % (ws, _score))
            else:
                # 真武器模板 / 开关允许猜测 → 旧行为照写（逐字节回退）。
                _slot, _trusted = ws, True
                self._weapon_guess_log_key = None
        elif self._weapon_slot and self._weapon_slot_trusted:
            # 本次没识别到武器（空槽/read 失败）：沿用本局最后一次 confident 槽。
            _slot, _trusted = self._weapon_slot, True
        if _slot is not None:
            old = self._weapon_slot
            self._weapon_slot = _slot
            self._weapon_slot_trusted = _trusted
            try:
                ctx.weapon_slot = _slot
            except Exception:                         # noqa: BLE001
                pass
            if old is not None and old != self._weapon_slot:
                # 武器换槽后必须重新按一次槽位键，不能沿用旧的 armed 标记。
                try:
                    ctx._fight_weapon_armed = False
                except Exception:                     # noqa: BLE001
                    pass
        else:
            self._weapon_slot_trusted = _trusted
            if self._weapon_slot:
                # 历史 confident 槽仍在：read 失败/猜错都沿用它（ctx 缺失时补写）。
                try:
                    if getattr(ctx, "weapon_slot", None) in (None, ""):
                        ctx.weapon_slot = self._weapon_slot
                except Exception:                     # noqa: BLE001
                    pass
        desc = self.inventory_reader.describe(r)
        if desc != self._inventory_last_desc:
            self._inventory_last_desc = desc
            if self.log:
                self.log("[GlobalRoute] " + desc)
        return r

    def _end_fight_pending(self, now=None, giveup=False):
        """威胁解除/超出触发圈：交还 NAV_OPEN，下一拍才重新开图。

        ★ 2026-12-03 164903：`giveup=True`（迎战锁超时 / 隔门隔墙空挥止损）时
          额外写 `fight_giveup_suppress_sec` 抑制窗，防止「放弃 → 3s 后同一只怪
          立刻拉回」无限循环；真怪贴脸由 `_maybe_fight` 的 emergency_r 穿透。
          默认 False 完全兼容既有单参数/无参调用。
        """
        trig = getattr(self, "_map_threat_triggered", None)
        trig_dist = float(trig[1]) if trig is not None else None
        fought = bool(getattr(self, "_map_threat_fought", False))
        close_px = self.p4_map_red_close_px
        gave_up_logged = False
        cur_t = self.clock() if now is None else float(now)
        # ★ 2026-11-30 agent-6（改动B · D006）：仅当 triggered dist>贴身阈（确为隔墙
        #   误报）才写抑制；dist≤阈（贴身）不写抑制、不误报「威胁解除」——贴身红标
        #   应由 pending 分支构造兜底威胁强出刀，而不是当隔墙误报清掉。
        #   复用 map_threat_false_cd_sec（置 0 全关抑制，旧 D006 回退仍有效）。
        if (trig is not None and not fought
                and self.map_threat_false_cd_sec > 0
                and trig_dist is not None
                and (not self.p4_force_on_map_red or trig_dist > close_px)):
            xy, _dist = trig
            self._map_threat_false_xy = xy
            self._map_threat_false_until = cur_t + self.map_threat_false_cd_sec
            if self.log:
                self.log("[GlobalRoute][打怪] 关图后小雷达无威胁"
                         "（疑似隔墙红标 %s dist=%.1f>%.0f）→ 抑制该红标 %.0fs"
                         % (xy, trig_dist, close_px, self.map_threat_false_cd_sec))
        # ★ 2026-12-16 b39（D006 可回退）：因大地图红标入锁但全程零小雷达+零红标命中，
        #   或硬抑制放弃时对该红标坐标写冷却抑制（含 <=22px，防贴身假红标死循环）。
        if (self.map_threat_nohit_suppress_enabled
                and self.map_threat_nohit_cd_sec > 0
                and trig is not None
                and int(getattr(self, "_fight_radar_hits", 0) or 0) == 0
                and int(getattr(self, "_fight_map_red_hits", 0) or 0) == 0):
            self._map_threat_nohit_xy = trig[0]
            self._map_threat_nohit_until = cur_t + self.map_threat_nohit_cd_sec
        if giveup:
            last_g = float(getattr(self, "_fight_last_giveup_at", 0.0) or 0.0)
            if last_g > 0.0 and (cur_t - last_g) <= 60.0:
                self._fight_giveup_streak = int(
                    getattr(self, "_fight_giveup_streak", 0)) + 1
            else:
                self._fight_giveup_streak = 1
            self._fight_last_giveup_at = cur_t
            _hr = list(getattr(self, "_fight_hit_radii", ()) or ())
            const_r_6 = (
                len(_hr) >= 6
                and (max(_hr[-6:]) - min(_hr[-6:]))
                <= max(4.0, float(self.fight_blocked_r_span or 0.0))
            )
            if (self.fight_giveup_block_close_enabled
                    and self.fight_giveup_close_suppress_sec > 0
                    and (self._fight_giveup_streak >= 2 or const_r_6)):
                self._fight_hard_suppress_until = (
                    cur_t + self.fight_giveup_close_suppress_sec)
                self._fight_hp_at_giveup = self._last_hp_val
                if (self.map_threat_nohit_suppress_enabled
                        and self.map_threat_nohit_cd_sec > 0
                        and trig is not None):
                    self._map_threat_nohit_xy = trig[0]
                    self._map_threat_nohit_until = (
                        cur_t + self.map_threat_nohit_cd_sec)
                if self.log:
                    self.log("[GlobalRoute][打怪] 连续放弃/恒半径空挥(streak=%d,const=%s)"
                             " → %.0fs 内硬抑制贴脸重入（血量未降不破）"
                             % (self._fight_giveup_streak, const_r_6,
                                self.fight_giveup_close_suppress_sec))
        else:
            self._fight_giveup_streak = 0
            self._fight_last_giveup_at = 0.0
            self._fight_hard_suppress_until = 0.0
            self._fight_hp_at_giveup = None
        if giveup and self.fight_giveup_suppress_sec > 0:
            self._fight_giveup_until = cur_t + self.fight_giveup_suppress_sec
            gave_up_logged = True
            if self.log:
                self.log("[GlobalRoute][打怪] 迎战放弃 → 抑制远距重入 %.0fs"
                         "（贴脸 r≤%.0f 仍紧急反击）"
                         % (self.fight_giveup_suppress_sec,
                            self.fight_giveup_emergency_r_px))
        self._map_threat_triggered = None
        self._map_threat_fought = False
        self._fight_pending = False
        # ★★★ 2026-12-07 b31 P0-1（D006 可回退）：**迎战锁期间暂停目标超时计时** ★★★
        #   事故：绿3.5 目标 45s 硬超时从首个 NAV_WALK 帧起算；目标箱旁迎战锁 ~42s
        #   结束时既没暂停也没顺延 `_target_t0` ⇒ 首次重开图即 `now - _target_t0 ≥ 45s`
        #   → 立刻 `target_timeout` 弃点。这里按实际迎战时长顺延 `_target_t0`，
        #   单目标累计上限 `target_timeout_fight_pause_max_sec`（<=0 不限），
        #   且顺延后 `_target_t0` 永不超当前时刻（防把超时推成负数时间）。
        if (self.target_timeout_pause_on_fight_enabled
                and self._target_t0 > 0.0
                and self._fight_pending_since > 0.0):
            cur_t = self.clock() if now is None else float(now)
            dt = max(0.0, cur_t - float(self._fight_pending_since))
            cap = float(self.target_timeout_fight_pause_max_sec or 0.0)
            credit = (min(dt, max(0.0, cap - float(self._target_fight_paused_sec)))
                      if cap > 0.0 else dt)
            new_t0 = min(cur_t, self._target_t0 + credit)
            applied = max(0.0, new_t0 - self._target_t0)
            if applied > 0.0:
                self._target_t0 = new_t0
                self._target_fight_paused_sec += applied
                if self.log:
                    self.log("[GlobalRoute][打怪] 目标超时顺延 +%.1fs"
                             "（本目标累计 %.1f/%.0fs）"
                             % (applied, self._target_fight_paused_sec, cap))
        self._fight_pending_since = 0.0
        # ★ 2026-12-05 idv_b13_stability：无威胁解除计数与 pending 同生命周期。
        self._fight_clear_ticks = 0
        self._fight_hit_radii = []
        # ★ 2026-12-03 175228：结束迎战恢复导航时清零大地图红标盲挥计数。
        self._fight_map_red_hits = 0
        # ★ 2026-12-06 b29 P0-2：结束迎战同步清空大地图红标方位角。
        self._map_threat_bearing = None
        # ★ 2026-12-06 b28 P0-1：结束迎战同步清零小雷达命中计数。
        self._fight_radar_hits = 0
        # ★ 2026-12-03（201113 打怪前开门）：结束迎战清零开门冷却时间戳。
        self._fight_door_opened_at = 0.0
        self._map_close_forced = False
        self._stuck_anchor = None
        self._stuck_since = 0.0
        self._stuck_replans = 0
        self._stuck_origin = None
        self._stuck_box_hist = []
        self._reset_stall()
        self.phase = NAV_OPEN
        self._need_goal = True
        if self.log and not gave_up_logged:
            if (self.p4_force_on_map_red and trig_dist is not None
                    and trig_dist <= close_px and not fought):
                self.log("[GlobalRoute][打怪] 贴身红标(dist=%.1f≤%.0f)非隔墙误报"
                         " → 不写抑制，恢复导航（下一拍重判）" % (trig_dist, close_px))
            else:
                self.log("[GlobalRoute][打怪] 威胁解除 → 恢复导航（下一拍重开图）")
        return True

    def _detect_map_threat(self, ctx, frame=None, now=None):
        """开图期间检测全览地图上的红色「异象」图标（含屏蔽左下角图例）。

        ★ 2026-11-29 实机实锤（175424/182231）：开图时大地图会画出红色异象图标，
          近身追打时若不检测红标就会一直开着地图挨打（掉血 100→34→4→迷失）。
        D006 回退：map_threat_enabled=False 关闭本检测，仅看小雷达。
        """
        if not self.map_threat_enabled:
            return None
        # ★ 2026-12-01 lead（210342 问题③ · D006）：须真实地图闸开，否则 3D 帧上的红 UI
        #   会被当全览红标（align:map_not_open 假阳根因）。
        if self.map_threat_require_map_open:
            if self._actual_map_open(ctx) is not True:
                return None
        if frame is None:
            frame = _ctx_frame(ctx)
        if getattr(frame, "ndim", 0) != 3 \
                or frame.shape[0] <= 0 or frame.shape[1] <= 0:
            return None
        try:
            import cv2
            import numpy as np
            h, w = frame.shape[:2]
            rx1 = max(0, min(w, int(self.map_threat_roi[0])))
            ry1 = max(0, min(h, int(self.map_threat_roi[1])))
            rx2 = max(0, min(w, int(self.map_threat_roi[2])))
            ry2 = max(0, min(h, int(self.map_threat_roi[3])))
            if rx2 <= rx1 or ry2 <= ry1:
                return None
            hsv = cv2.cvtColor(frame[ry1:ry2, rx1:rx2], cv2.COLOR_BGR2HSV)
            m1 = cv2.inRange(hsv, np.array([0, 110, 100], dtype=np.uint8),
                             np.array([10, 255, 255], dtype=np.uint8))
            m2 = cv2.inRange(hsv, np.array([168, 110, 100], dtype=np.uint8),
                             np.array([180, 255, 255], dtype=np.uint8))
            mask = cv2.bitwise_or(m1, m2)
            n, _lab, st, _ce = cv2.connectedComponentsWithStats(mask, 8)
            blobs = []
            for k in range(1, n):
                bx, by, bw, bh, area = (int(v) for v in st[k, :5])
                short, long_ = min(bw, bh), max(bw, bh)
                if 20 <= area <= 400 and short >= 5 and long_ <= 35:
                    blobs.append((area, (rx1 + bx + bw // 2, ry1 + by + bh // 2)))
            if not blobs:
                return None
            px = py = None
            loc = {}
            try:
                loc = self.map_reader.read_location(frame) or {}
                pcenter = (loc.get("player") or {}).get("center")
                if pcenter:
                    px, py = float(pcenter[0]), float(pcenter[1])
            except Exception:                       # noqa: BLE001
                pass
            # ★ 2026-12-01 lead（210342 问题③ · D006）：须读到全览玩家中心，否则不把最大红
            #   blob 当 dist=0.0 贴身威胁（无玩家=读图失败/3D 帧，假阳根因）。
            if self.map_threat_require_player:
                if not (loc.get("found")
                        and loc.get("view") in (None, "fullview")
                        and px is not None and py is not None):
                    return None
            if px is not None and py is not None:
                best_area, best_xy, best_dist = min(
                    ((a, xy, math.hypot(xy[0] - px, xy[1] - py)) for a, xy in blobs),
                    key=lambda item: item[2],
                )
                if self.map_threat_dist_px > 0 and best_dist > self.map_threat_dist_px:
                    return None
                # 距玩家≤min_dist 的红标多为玩家自身/红 UI，过滤（0=关闭）。
                if self.map_threat_min_dist_px > 0 and best_dist <= self.map_threat_min_dist_px:
                    return None
            else:
                best_area, best_xy = max(blobs, key=lambda item: item[0])
                best_dist = 0.0
            cur_t = self.clock() if now is None else float(now)
            fxy = getattr(self, "_map_threat_false_xy", None)
            funtil = float(getattr(self, "_map_threat_false_until", 0.0) or 0.0)
            if (self.map_threat_false_cd_sec > 0 and fxy is not None
                    and cur_t < funtil and best_dist > 22.0
                    and math.hypot(best_xy[0] - fxy[0], best_xy[1] - fxy[1]) <= 60.0):
                return None
            nxy = getattr(self, "_map_threat_nohit_xy", None)
            nuntil = float(getattr(self, "_map_threat_nohit_until", 0.0) or 0.0)
            if (self.map_threat_nohit_suppress_enabled
                    and self.map_threat_nohit_cd_sec > 0
                    and nxy is not None and cur_t < nuntil
                    and math.hypot(best_xy[0] - nxy[0], best_xy[1] - nxy[1]) <= 60.0):
                return None
            out = {
                "found": True,
                "source": "map_red",
                "center": best_xy,
                "area": int(best_area),
                "radius": float(best_dist),
            }
            # ★ 2026-12-06 b29 P0-2（D006）：玩家中心可读时附带红标方位角
            #   （图像坐标，0=正右、+90=正下 —— 与雷达 bearing_deg 同一套）。
            if px is not None and py is not None:
                out["bearing_deg"] = float(math.degrees(
                    math.atan2(best_xy[1] - py, best_xy[0] - px)))
            return out
        except Exception:                           # noqa: BLE001
            return None

    def _maybe_open_shut_door_before_fight(self, ctx, now, act, ready,
                                           percept=None):
        """★ 2026-12-03（201113 打怪前开门 · D006 可回退）：遇怪且同帧检出
        `indoor_shut` 时先按 F 开门再迎战。

        判据严格：仅 `present is True and kind == "indoor_shut" and not active`
        才触发；`indoor_opened`（按了会把门关回去）/ `gate` / None 一律不按。
        `fight_open_door_cd_sec` 内不重复按（防连按 F）；返回 True=本拍已按 F，
        调用方交出本拍控制权（下一拍再迎战）。
        """
        if not self.open_shut_door_before_fight_enabled:
            return False
        if (self._fight_door_opened_at > 0 and self.fight_open_door_cd_sec > 0
                and (now - self._fight_door_opened_at)
                < self.fight_open_door_cd_sec):
            return False
        d = self._safe_get(percept, "door", None)
        if not isinstance(d, dict) or d.get("present") is not True:
            frame = _ctx_frame(ctx)
            if (self._door_prompt_reader is None
                    and (frame is None or not getattr(frame, "size", 0))):
                return False
            try:
                d = self.door_prompt_reader.read(frame)
            except Exception:                       # noqa: BLE001
                return False
        if not (isinstance(d, dict) and d.get("present") is True
                and d.get("kind") == "indoor_shut"
                and not bool(d.get("active", False))):
            return False
        ok = act(ctx, "打怪前先开未开启室内门(F)",
                 bool((ready or {}).get("interact", False)),
                 ctx.inp.key_tap, "f")
        if not ok:
            return False
        self._fight_door_opened_at = float(now)
        self._fight_hit_radii = []
        if self.fight_open_door_settle_sec > 0:
            time.sleep(self.fight_open_door_settle_sec)
        if self.log:
            self.log("[GlobalRoute][打怪] 遇怪同时检出未开启室内门"
                     "（indoor_shut）→ 先按 F 开门再迎战")
        return True

    def _fight_now(self, ctx, now, act, threats):
        """地图已确认关着，执行一次武器切换/瞄准/技能/出刀。"""
        self._map_threat_fought = True
        self._read_inventory(ctx, now)
        _ctx_ws = getattr(ctx, "weapon_slot", None)
        slot = self._weapon_slot or _ctx_ws \
            or str((getattr(config, "FIGHT", {}) or {}).get("weapon_slot", "1"))
        # ★ 2026-12-05 idv_b13_stability（D006 可回退）：只有真实武器图标认出的槽
        #   （或准备房间实测写进 ctx 的槽）才允许按槽位键；猜测槽不按。
        #   `_weapon_slot` 是本控制器从道具槽读出的值，`_weapon_slot_trusted` 记录
        #   最近一次是否 confident；ctx 自带值（loadout 实测）视为可靠。
        weapon_confident = True
        if self._weapon_slot and not self._weapon_slot_trusted:
            weapon_confident = False
        elif self._weapon_slot is None and _ctx_ws in (None, ""):
            weapon_confident = False
        self._fight_last_at = now
        # ★ 2026-11-28 缺陷 3：迎战要转身瞄准，镜头朝向会变 → 旧 WASD 向量作废。
        self.mark_camera_turned("fight")
        try:
            from core import fight as _fight
            res, why = _fight.fight_threat(
                ctx, act, threats, log=self.log, weapon_slot=slot,
                weapon_confident=weapon_confident)
        except Exception as e:                        # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute][打怪] 回合异常：%r" % (e,))
            return True
        if self.log:
            self.log("[GlobalRoute][打怪] 遇怪迎战：槽%s → %s（%s）"
                     % (slot, res, why))
        # ★ 2026-12-03 164903（门后/隔墙怪防无限空挥 · D006 可回退）：
        #   只统计「真出刀（hit）」的小雷达半径；map_red 的 radius 是地图像素距离，
        #   口径不同绝不混进样本。连续 N 刀半径都卡在高位且几乎不动 ⇒ 隔门/隔墙空挥。
        if (res == "hit" and isinstance(threats, dict)
                and threats.get("source") != "map_red"
                and threats.get("radius") is not None):
            # ★ 2026-12-06 b29 P0-2：`aim=unreliable` 的强制保命刀不算「有效命中」
            #   （朝向没确认，不能据此判定怪被小雷达击杀/清过期红标）。
            if "aim=unreliable" not in str(why or ""):
                # ★ 2026-12-06 b28 P0-1：记录本轮小雷达真实命中刀数。怪被小雷达击杀、
                #   下一拍小雷达归空时，据此判定关图前的大地图红标已过期（可清）。
                self._fight_radar_hits += 1
            try:
                self._fight_hit_radii.append(float(threats["radius"]))
                del self._fight_hit_radii[:-16]
            except (TypeError, ValueError):
                pass
            if (self.fight_blocked_giveup_hits > 0
                    and len(self._fight_hit_radii) >= self.fight_blocked_giveup_hits):
                tail = self._fight_hit_radii[-self.fight_blocked_giveup_hits:]
                if (min(tail) >= self.fight_blocked_min_r
                        and (max(tail) - min(tail)) <= self.fight_blocked_r_span):
                    if self.log:
                        self.log("[GlobalRoute][打怪] 连续 %d 刀雷达半径停在 %.0f~%.0fpx"
                                 "（疑似隔门/隔墙空挥）→ 提前交还导航"
                                 % (len(tail), min(tail), max(tail)))
                    return self._end_fight_pending(now=now, giveup=True)
        return True

    def _maybe_fight(self, ctx, now, act, ready, percept):
        """地图关闭且雷达有近距离威胁时，暂停导航迎战。

        用户 2026-11-25 真机：这个模式的怪会追着打，不能只规避。这里只负责
        「什么时候停下来打」；具体切武器/瞄准/技能/出刀仍是 `core.fight.fight_threat`。

        ★ 2026-11-25 真机事故：地图开着遇到怪时，只关图后就把相位设成 NAV_OPEN，
        下一拍又开图；怪还在追，等于把地图留在脸上。现在用 `_fight_pending`
        锁住「关图 → 迎战 → 威胁解除」，pending 期间绝不重开图，且在出刀前
        用真实地图闸复核一次，避免缓存 `_map_open` 和真实 UI 状态不一致。
        """
        if not self.fight_on:
            return False
        p = self._percept(ctx, percept)
        threats = self._safe_get(p, "threats", None)
        radius = threats.get("radius") if isinstance(threats, dict) else None

        # ★ 2026-12-05 idv_b13_stability：任意一拍检出真实小雷达威胁（含地图未关的
        #   过渡拍）→ 无威胁解除计数清零；必须连续 N 拍无威胁才允许解除。
        if (self._fight_pending and isinstance(threats, dict)
                and radius is not None
                and float(radius) <= self.fight_trigger_px):
            self._fight_clear_ticks = 0

        # ---- 已进入迎战锁：先保证地图真关，再打；威胁没解除前不恢复导航 ----
        if self._fight_pending:
            # ★ 2026-11-30 lead（bug③ · D006）：迎战锁总超时 → 怪徘徊不贴近也不消失时
            #   交还导航，避免整局卡死在干等。fight_giveup_sec=0 关闭（旧行为）。
            if (self.fight_giveup_sec > 0
                    and self._fight_pending_since > 0
                    and now - self._fight_pending_since >= self.fight_giveup_sec):
                if self.log:
                    self.log("[GlobalRoute][打怪] 迎战锁超时 %.0fs（怪徘徊不贴近）"
                             " → 交还导航" % self.fight_giveup_sec)
                # ★ 2026-12-03 164903：超时属「迎战放弃」，须写抑制窗防同一只怪
                #   3s 后重新拉回（绿 3 门后怪 5 轮 25s 连环空挥的根因）。
                return self._end_fight_pending(now=now, giveup=True)
            actual = self._sync_actual_map(ctx)
            # 强制关图那拍闸读不到；下一拍按“已补按 G”放行，不再无限重开图。
            if self._map_close_forced and actual is not True:
                self._map_close_forced = False
                if self.log:
                    self.log("[GlobalRoute][打怪] 已补按 G 关图 → 下一拍出刀")
            elif self._map_open or actual is True:
                if not self.fight_interrupt_map:
                    return True
                if not self._close_map(ctx, act):
                    if self.log:
                        self.log("[GlobalRoute][打怪] 地图未确认关闭 → 本拍不出刀")
                    return True
                actual = self._sync_actual_map(ctx)
                if actual is True:
                    if self.log:
                        self.log("[GlobalRoute][打怪] 关图后真实闸仍为开 → 继续关图")
                    return True
                self._map_open = False
                if self.log:
                    self.log("[GlobalRoute][打怪] 地图已确认关闭，下一拍迎战")
                return True

            # 出刀前重取一次感知：关图期间怪可能已经走开/贴近
            # ★ 2026-12-03 164903：关图过渡帧的旧 percept 会假「小雷达无威胁」——
            #   164903 雕像房即因此明知 dist=7.1 贴身却重开图挨打。percept=None 时
            #   照旧重抓；传入固定 percept（单测注入）仅在旧 threats 为空或无 radius
            #   时才尝试用真实 ctx 刷新（grab → perceive(refresh=True)），TypeError/
            #   异常保留原 percept，绝不改写既有单测「注入固定 threats」的语义。
            if percept is not None:
                old_threats = (percept.get("threats")
                               if isinstance(percept, dict)
                               else self._safe_get(percept, "threats", None))
            else:
                old_threats = None
            if percept is None:
                p = self._percept(ctx, None)
            elif ((not old_threats or radius is None)
                    and callable(getattr(ctx, "perceive", None))
                    and getattr(ctx, "frame", None) is not None):
                p2 = None
                try:
                    self._grab_frame(ctx)
                    p2 = ctx.perceive(refresh=True)
                except TypeError:
                    p2 = None
                except Exception:                 # noqa: BLE001
                    p2 = None
                if p2 is not None:
                    p = p2
            else:
                p = percept
            threats = self._safe_get(p, "threats", None)
            radius = threats.get("radius") if isinstance(threats, dict) else None
            if not threats or radius is None or float(radius) > self.fight_trigger_px:
                # ★ 2026-12-06 b28 P0-1（击杀后清过期大地图贴身红标 · D006 可回退）：
                #   关图迎战期间小雷达真实命中过，本拍小雷达已空 ⇒ 关图前记录的地图
                #   红标已过期（怪已被击杀），先清掉再走正常无威胁解除，避免 b13
                #   滞回保护继续拒绝解除、对空地盲挥 6 刀到 25s 超时。
                #   小雷达全程 0 命中时绝不清除（既有贴身红标保命路径逐字节不变）。
                if (self.map_red_clear_after_radar_hit_enabled
                        and self._fight_radar_hits > 0
                        and self._map_threat_triggered is not None):
                    old_d = float(self._map_threat_triggered[1])
                    self._map_threat_triggered = None
                    if self.log:
                        self.log("[GlobalRoute][打怪] 本轮已由小雷达命中 %d 刀"
                                 "且小雷达已空 → 清除关图前过期大地图红标(dist=%.1f)"
                                 % (self._fight_radar_hits, old_d))
                # ★ 2026-11-30 agent-6（改动B · D006）：小雷达空但大地图贴身红标仍在
                #   → 不当隔墙误报清掉，构造 map_red 兜底威胁（bearing_deg=None）直接
                #   交给 _fight_now 强出刀保命。dist>贴身阈才走旧 _end_fight_pending。
                trig = getattr(self, "_map_threat_triggered", None)
                # ★ 2026-12-05 idv_b13_stability（D006 可回退）：贴身红标（dist≤
                #   p4_map_red_close_px 且非自身红 UI）存在时，无论小雷达都不许解除；
                #   保持 pending 并走既有 emergency 强出刀路径。1 = 旧行为。
                _map_close_red = False
                _map_close_dist = None
                if trig is not None:
                    _map_close_dist = float(trig[1])
                    _min_d = self.map_threat_min_dist_px
                    _dist_ok = (_map_close_dist > _min_d) if _min_d > 0 else True
                    _map_close_red = bool(
                        _map_close_dist <= self.p4_map_red_close_px and _dist_ok)
                if _map_close_red and self.fight_clear_confirm_ticks > 1 \
                        and self.log:
                    self.log("[GlobalRoute][打怪] 贴身红标 dist=%.1f 仍在"
                             " → 拒绝解除" % _map_close_dist)
                # ★ 2026-12-01 lead（210342 问题③ · D006）：require_radar=True 时本分支即
                #   「小雷达空」，无二次复证不得仅凭 map_red 兜底强出刀 → 交还导航防假阳。
                if (self.p4_force_on_map_red and trig is not None
                        and not self.p4_force_on_map_red_require_radar):
                    txy, tdist = trig[0], float(trig[1])
                    # ★ 2026-12-03 164903：贴身阈再加一道「非玩家自身红 UI」硬闸，
                    #   避免 min_dist 被关时的 0.0 残留误触保命出刀。
                    _min_d = self.map_threat_min_dist_px
                    _dist_ok = (tdist > _min_d) if _min_d > 0 else True
                    if tdist <= self.p4_map_red_close_px and _dist_ok:
                        # ★ 2026-12-03 175228（D006 可回退）：盲挥封顶——怪已死/
                        #   是道具红标时不再无限空挥到 fight_giveup_sec 超时。
                        # ★ 2026-12-05 idv_b13_stability：新滞回开启(>1)时，贴身红标
                        #   仍在 → 封顶也不再解除（旧 1~3s「上限→解除→又检出」循环根因），
                        #   只记一次日志并继续保命出刀；giveup 超时仍是有界出口。
                        if (self.map_red_blind_max_hits > 0
                                and self._fight_map_red_hits
                                >= self.map_red_blind_max_hits):
                            if self.fight_clear_confirm_ticks <= 1:
                                if self.log:
                                    self.log("[GlobalRoute][打怪] 大地图贴身红标盲挥"
                                             "已达上限(%d/%d)且小雷达无怪"
                                             " → 结束迎战恢复导航"
                                             % (self._fight_map_red_hits,
                                                self.map_red_blind_max_hits))
                                return self._end_fight_pending(now=now, giveup=False)
                            if (self.log and self._fight_map_red_hits
                                    == self.map_red_blind_max_hits):
                                self.log("[GlobalRoute][打怪] 大地图贴身红标盲挥"
                                         "已达上限(%d/%d)但红标仍在"
                                         " → 拒绝解除，继续保命出刀"
                                         % (self._fight_map_red_hits,
                                            self.map_red_blind_max_hits))
                        if now - self._fight_last_at < self.fight_cooldown_sec:
                            return True
                        # ★ 2026-12-03（201113 打怪前开门）：盲挥前若同帧检出
                        #   未开启室内门 → 先按 F 开门再迎战（绝不碰 indoor_opened）。
                        if self._maybe_open_shut_door_before_fight(
                                ctx, now, act, ready, p):
                            return True
                        _blind_idx = int(self._fight_map_red_hits)   # 本刀之前已盲挥次数
                        self._fight_map_red_hits += 1
                        fallback = {"radius": tdist, "center": txy,
                                    "source": "map_red",
                                    "bearing_deg": (
                                        self._map_threat_bearing
                                        if self.map_red_turn_before_attack_enabled
                                        else None),
                                    "blind_hit_idx": _blind_idx}
                        if self.log:
                            self.log("[GlobalRoute][打怪] 关图后小雷达无威胁但大地图"
                                     "贴身红标 dist=%.1f≤%.0f → 兜底强出刀保命"
                                     % (tdist, self.p4_map_red_close_px))
                        # ★ 2026-12-03 fix_210532 批次2：绝不许低着紫箱脚印头出刀。
                        self._restore_chest_native_pitch(ctx, act, ready, "fight")
                        return self._fight_now(ctx, now, act, fallback)
                if _map_close_red and self.fight_clear_confirm_ticks > 1:
                    # 无 emergency 路径（p4_force_on_map_red 关 / require_radar 开）：
                    # 贴身红标仍在也绝不解除，保持 pending 等下拍重判。
                    return True
                if self.fight_clear_confirm_ticks <= 1:
                    return self._end_fight_pending(now=now)
                # ★ 2026-12-05 idv_b13_stability：连续 N 拍无威胁才解除。
                self._fight_clear_ticks += 1
                if self._fight_clear_ticks >= self.fight_clear_confirm_ticks:
                    return self._end_fight_pending(now=now)
                if self.log:
                    self.log("[GlobalRoute][打怪] 小雷达无威胁 %d/%d 拍"
                             " → 保持迎战锁"
                             % (self._fight_clear_ticks,
                                self.fight_clear_confirm_ticks))
                return True
            # 任意一拍检出真实小雷达威胁 → 解除计数清零（须连续无威胁才解除）。
            self._fight_clear_ticks = 0
            if now - self._fight_last_at < self.fight_cooldown_sec:
                return True
            # ★ 2026-12-03 175228：真实小雷达威胁重新进入迎战 → 大地图红标盲挥计数归零。
            self._fight_map_red_hits = 0
            # ★ 2026-12-03（201113 打怪前开门）：真实威胁迎战前若检出未开启室内门
            #   → 先按 F 开门，下一拍再出刀。
            if self._maybe_open_shut_door_before_fight(ctx, now, act, ready, p):
                return True
            # ★ 2026-12-03 fix_210532 批次2：迎战出刀前 100% 抬头回正（绝不低头打怪）。
            self._restore_chest_native_pitch(ctx, act, ready, "fight")
            return self._fight_now(ctx, now, act, threats)

        # ---- 未进入迎战锁：只有近距离威胁才起锁 ----
        used_map_th = None
        # ★ 2026-12-03 164903（防「放弃即重进」无限空挥 · D006 可回退）：
        #   迎战因超时/隔墙空挥放弃后 fight_giveup_suppress_sec 内抑制远距重入
        #   （≤0 相当于关闭），让 NAV_WALK/DOOR_OPEN 有机会走开或开门；真怪贴脸
        #   r≤fight_giveup_emergency_r_px 仍立即反击。0=旧行为（零冷却）。
        hp_dropped = (
            self._last_hp_val is not None
            and self._fight_hp_at_giveup is not None
            and int(self._last_hp_val) < int(self._fight_hp_at_giveup)
        )
        if hp_dropped:
            self._fight_hard_suppress_until = 0.0
            self._fight_giveup_streak = 0
        hard_sup = bool(
            self.fight_giveup_block_close_enabled
            and self.fight_giveup_close_suppress_sec > 0
            and self._fight_hard_suppress_until > 0
            and now < self._fight_hard_suppress_until
            and not hp_dropped
        )
        suppressed = bool(
            (self.fight_giveup_suppress_sec > 0
             and self._fight_giveup_until > 0
             and now < self._fight_giveup_until)
            or hard_sup
        )
        if suppressed:
            if hard_sup:
                return False
            if (isinstance(threats, dict) and radius is not None
                    and float(radius) <= self.fight_giveup_emergency_r_px):
                # 真怪贴脸：穿透抑制窗立即迎战。
                self._fight_giveup_until = 0.0
                if self.log:
                    self.log("[GlobalRoute][打怪] 放弃抑制中但真怪贴脸"
                             " r=%.1f≤%.0f → 立即反击"
                             % (float(radius), self.fight_giveup_emergency_r_px))
            else:
                map_near = None
                if radius is None:
                    # 无小雷达威胁时才查大地图贴身红标；有远距雷达威胁直接抑制，
                    # 不再为同一只隔墙怪重开图/重判（164903 无限空挥的直接成因）。
                    if (self._map_open
                            or self.phase in (NAV_OPEN_WAIT, NAV_WALK, NAV_CLOSE)):
                        map_near = self._detect_map_threat(
                            ctx, _ctx_frame(ctx), now=now)
                if (map_near is not None
                        and float(map_near.get("radius") or 0.0)
                        <= self.fight_giveup_emergency_r_px):
                    # 大地图真贴脸红标：同样穿透抑制窗。
                    threats = map_near
                    radius = 0.0
                    used_map_th = map_near
                    self._fight_giveup_until = 0.0
                    if self.log:
                        self.log("[GlobalRoute][打怪] 放弃抑制中但大地图贴身红标"
                                 " dist=%.1f≤%.0f → 立即关图迎战"
                                 % (float(map_near.get("radius") or 0.0),
                                    self.fight_giveup_emergency_r_px))
                else:
                    threats = None
                    radius = None
                    return False

        if not threats or radius is None or float(radius) > self.fight_trigger_px:
            map_th = None
            if (self._map_open
                    or self.phase in (NAV_OPEN_WAIT, NAV_WALK, NAV_CLOSE)):
                map_th = self._detect_map_threat(ctx, _ctx_frame(ctx), now=now)
            if not map_th or (now - self._fight_last_at) < self.fight_cooldown_sec:
                return False
            used_map_th = map_th
            threats = map_th
            radius = 0.0
            self._save_live_snap(ctx, "map_threat_close", now, force=True)
            if self.log:
                self.log("[GlobalRoute][打怪] 大地图检出近身异象红标 "
                         "center=%s dist=%.1fpx → 立即关图迎战"
                         % (map_th.get("center"), float(map_th.get("radius") or 0.0)))
        if now - self._fight_last_at < self.fight_cooldown_sec:
            return False

        cache_was_open = self._map_open
        actual = self._sync_actual_map(ctx)
        # ★ 2026-12-03 fix_210532 批次2：切入迎战锁/出刀之前先抬头回正，防低头漂移。
        self._restore_chest_native_pitch(ctx, act, ready, "fight")
        self._fight_pending = True
        self._fight_pending_since = now
        # ★ 2026-12-05 idv_b13_stability：新迎战锁从零累计「连续无威胁」拍数。
        self._fight_clear_ticks = 0
        # ★ 2026-12-03 164903：新一次迎战从零统计空挥样本、清掉旧放弃抑制，
        #   防上一轮残留误判（贴脸穿透抑制窗后也在此归零）。
        self._fight_hit_radii = []
        self._fight_giveup_until = 0.0
        # ★ 2026-12-03 175228：新一次迎战从零统计大地图红标盲挥次数。
        self._fight_map_red_hits = 0
        # ★ 2026-12-06 b28 P0-1：新一次迎战从零统计小雷达真实命中刀数。
        self._fight_radar_hits = 0
        self._map_threat_triggered = (
            (used_map_th.get("center"), float(used_map_th.get("radius") or 0.0))
            if used_map_th is not None else None
        )
        # ★ 2026-12-06 b29 P0-2：进锁时记下大地图红标方位角（供出刀前定向转向）。
        self._map_threat_bearing = (
            used_map_th.get("bearing_deg") if used_map_th is not None else None)
        self._map_threat_fought = False
        was_map_phase = self.phase in (NAV_OPEN_WAIT, NAV_WALK, NAV_CLOSE)
        # pending 期间 phase 设 NAV_OPEN 也不会真开图：tick 会先走本函数并 return。
        self.phase = NAV_OPEN
        self._need_goal = True
        # D006：关掉「打断地图」时，地图开着就不强关、也不进迎战。
        if (not self.fight_interrupt_map) and \
                (cache_was_open or self._map_open or actual is True):
            self._fight_pending = False
            self._map_threat_triggered = None
            return False
        # ★ run10：NAV_WALK 意味着地图本来就在脸上；闸偶发读 false 时不能信缓存，
        #   直接按相位补一次 G。否则会在全览上切武器/出刀（用户第二次实锤）。
        #   注意 `_sync_actual_map` 会以真实闸/读图结果为准，必须用同步前缓存值
        #   判断“这一轮导航确实开过图”。
        map_expected = was_map_phase and (cache_was_open or self._brain_map_open())
        if map_expected and actual is not True:
            self._force_close_map(ctx, act, ready)
            self.phase = NAV_OPEN
            return True
        if map_expected and actual is True and not self._map_gate_says_open(ctx):
            # 闸读 false、只有 NavBrain 兜底为 true：正常 _close_map 会因闸 false 不按 G。
            self._force_close_map(ctx, act, ready)
            self.phase = NAV_OPEN
            return True
        if self._map_open or actual is True:
            if not self._close_map(ctx, act):
                if self.log:
                    self.log("[GlobalRoute][打怪] 地图开着且未关掉 → 本拍不出刀")
                return True
            actual = self._sync_actual_map(ctx)
            if actual is True:
                if self.log:
                    self.log("[GlobalRoute][打怪] 关图后真实闸仍为开 → 继续关图")
                return True
            self._map_open = False
            if self.log:
                self.log("[GlobalRoute][打怪] 地图开着检测到近身威胁 → 已确认关图，下一拍迎战")
            return True

        self._map_open = False
        # ★ 2026-12-03 fix_210532 批次2：直接出刀前再兜底抬头回正一次。
        self._restore_chest_native_pitch(ctx, act, ready, "fight")
        return self._fight_now(ctx, now, act, threats)

    def _read_stamina(self, ctx, where="closed"):
        """体力弧只在**地图关闭**时读：全览覆盖层会遮住角色旁 HUD。

        `present=False` 视满满体力，但单帧仍可能是遮挡/换景；只记日志，不抢键。
        """
        if not self.stamina_reader_enabled or self._map_open:
            return None
        try:
            r = self.stamina_reader.read(_ctx_frame(ctx))
        except Exception:                            # noqa: BLE001
            r = None
        if not isinstance(r, dict):
            return None
        self._stamina_present = bool(r.get("present"))
        self._stamina_ratio = float(r.get("ratio") or 0.0)
        if self._stamina_present and self._stamina_ratio <= self.stamina_low_ratio:
            if not self._stamina_low_said:
                self._stamina_low_said = True
                if self.log:
                    self.log("[GlobalRoute] 体力弧可见且仅 %.0f%%（%d px）→ 体力低，"
                             "游戏会自动转走路；不额外按右键" %
                             (self._stamina_ratio * 100.0, int(r.get("raw_px") or 0)))
        elif not self._stamina_present:
            self._stamina_low_said = False
        if self.log and where:
            self.log("[GlobalRoute] 体力读数(%s)：present=%s ratio=%.2f raw=%d"
                     % (where, self._stamina_present, self._stamina_ratio,
                        int(r.get("raw_px") or 0)))
        return r

    def _observe_motion(self, ctx, obs, now):
        """用「地图位移 / 时间」判走路/奔跑；体力弧只做旁证日志。

        - 走路 ≤ `walk_max_px_s`；奔跑 ≥ `run_min_px_s`；中间记 unknown。
        - 位移 < `door_stall_px` 连续两拍 = 被门/墙挡住（主动开门的兜底信号）。
        - 体力弧**不能在这里读**：NAV_WALK 地图是全开的，弧被覆盖层挡住。
          改在 `DOOR_OPEN`/`Q_TRIGGER` 等关图拍由 `_read_stamina()` 读取。
        """
        if not self.move_state_enabled:
            return
        try:
            xy = (float(obs["x"]), float(obs["y"]))
        except Exception:                            # noqa: BLE001
            return
        prev, prev_at = self._prev_obs_xy, self._prev_obs_at
        self._prev_obs_xy, self._prev_obs_at = xy, now
        if prev is not None and prev_at is not None:
            dt = max(0.05, float(now) - float(prev_at))
            dist = math.hypot(xy[0] - prev[0], xy[1] - prev[1])
            if dist <= self.door_stall_px:
                self._stall_count += 1
            else:
                self._stall_count = 0
            # ★ 2026-12-04 Step6 提速①：取上一拍 NAV_WALK 实际按键时长并立即消费。
            hold = float(self._last_nav_hold_sec or 0.0)
            self._last_nav_hold_sec = 0.0
            if not self.move_state_use_hold_sec:
                # ---- D006 回退：旧墙钟 dt 口径（逻辑逐字节保留） ----
                # 定位抖动的单帧跳变不参与速度判定。
                speed = dist / dt if dt >= 0.20 and dist <= 120.0 else None
                state = self._move_state
                if speed is None:
                    state = "unknown"
                elif speed >= self.run_min_px_s:
                    state = "run"
                elif speed <= self.walk_max_px_s:
                    state = "walk"
                else:
                    state = "unknown"
                if state != self._move_state:
                    self._move_state = state
                    if self.log:
                        label = {"run": "奔跑", "walk": "走路",
                                 "unknown": "未定"}.get(state, state)
                        self.log("[GlobalRoute] 移动态=%s（本拍 %.1fpx / %.2fs = %.1fpx/s）"
                                 % (label, dist, dt, (dist / dt) if dt > 0 else 0.0))
                # 稳定走路窗口：单帧 10/41/4.9 的抖动不能直接拿来补右键，否则会把
                # 已经开着的奔跑态再点回去。最近 N 个有效样本的中位数才算。
                if speed is not None:
                    self._run_speeds.append(float(speed))
                    if len(self._run_speeds) > max(1, self.run_state_window):
                        self._run_speeds.pop(0)
                if len(self._run_speeds) >= max(2, self.run_state_window):
                    ordered = sorted(self._run_speeds)
                    med = ordered[len(ordered) // 2]
                    if med <= self.walk_max_px_s:
                        if self._run_walk_since is None:
                            self._run_walk_since = now
                        stable = "walk"
                    elif med >= self.run_min_px_s:
                        self._run_walk_since = None
                        stable = "run"
                    else:
                        self._run_walk_since = None
                        stable = "unknown"
                    if stable != self._stable_move_state:
                        self._stable_move_state = stable
                        if self.log:
                            label = {"run": "奔跑", "walk": "走路",
                                     "unknown": "未定"}.get(stable, stable)
                            self.log("[GlobalRoute] 稳定移动态=%s（最近%d拍中位 %.1fpx/s）"
                                     % (label, len(self._run_speeds), med))
                else:
                    self._run_walk_since = None
                return
            # ---- 按键时长口径：只统计真实按过 WASD 且位移可信的拍 ----
            # 碎步（hold 太短）、几乎没动（门/墙挡住）、跳变（>120px）、
            # 跨了地图开关等长间隔（dt 远超按键时长）一律不写速度、不改状态。
            # ★ 2026-12-07 b35 P0-1（D006 可回退）：上一拍若为「持续按住」，按键
            #   一直按到本拍 `_locate` 之后才观测 ⇒ 真实移动时长取 max(hold, dt)，
            #   防 0.50s 切片把 0.9s 的实际位移算成假超速（或反过来误低速）。
            eff_hold = hold
            if (bool(getattr(self, "_nav_holding", False)) and hold > 0.0
                    and dt <= max(2.5, hold + 1.5)):
                eff_hold = max(float(hold), float(dt))
            if (eff_hold < self.move_state_min_hold_sec
                    or dist <= self.door_stall_px
                    or dist > 120.0
                    or dt > max(3.5, eff_hold + 2.5)):
                return
            speed = dist / eff_hold
            walk_th = self.move_state_hold_walk_max_px_s
            run_th = self.move_state_hold_run_min_px_s
            state = self._move_state
            if speed >= run_th:
                state = "run"
            elif speed <= walk_th:
                state = "walk"
            else:
                state = "unknown"
            if state != self._move_state:
                self._move_state = state
                if self.log:
                    label = {"run": "奔跑", "walk": "走路",
                             "unknown": "未定"}.get(state, state)
                    self.log("[GlobalRoute] 移动态=%s（本拍 %.1fpx / 按键%.2fs = %.1fpx/s）"
                             % (label, dist, eff_hold, speed))
            # 单拍明确奔跑立即作废旧走路证据，防旧窗滞后把奔跑反切成走路。
            # ★ 2026-12-04 Step6 审阅修1：奔跑拍整体重置速度窗，只留本拍样本——
            #   否则 [13,13,25] 的中位仍 13.0 <= walk_th，下一段立刻把 _run_walk_since
            #   反写回来（本拍绝不能再 append）。
            if speed >= run_th:
                self._run_speeds = [float(speed)]
                self._run_walk_since = None
                self._run_walk_last_at = None
            else:
                self._run_speeds.append(float(speed))
                if len(self._run_speeds) > max(1, self.run_state_window):
                    self._run_speeds.pop(0)
            if len(self._run_speeds) >= max(2, self.run_state_window):
                ordered = sorted(self._run_speeds)
                med = ordered[len(ordered) // 2]
                if med <= walk_th:
                    if self._run_walk_since is None:
                        self._run_walk_since = now
                    # 每次刷新新鲜度：补右键前用它判走路证据是否已过期。
                    self._run_walk_last_at = now
                    stable = "walk"
                else:
                    if med >= run_th:
                        stable = "run"
                    else:
                        stable = "unknown"
                    self._run_walk_since = None
                    self._run_walk_last_at = None
                if stable != self._stable_move_state:
                    self._stable_move_state = stable
                    if self.log:
                        label = {"run": "奔跑", "walk": "走路",
                                 "unknown": "未定"}.get(stable, stable)
                        self.log("[GlobalRoute] 稳定移动态=%s（最近%d拍中位 %.1fpx/s）"
                                 % (label, len(self._run_speeds), med))
            else:
                self._run_walk_since = None
                self._run_walk_last_at = None
        else:
            self._run_speeds = []
            self._run_walk_since = None
            self._run_walk_last_at = None

    def _maybe_refresh_run(self, ctx, now, act, ready):
        """连续稳定走路 → 补点一次鼠标右键切奔跑（主键盘无关）。

        run6 真机：进室内后 `移动态=走路` 长期保持，说明右键 toggle 没生效/被
        体力低自动切回走路。这里只在 **NAV_WALK** 调，避开开门/Q/战斗动作。
        """
        if not self.run_retry_enabled:
            return False
        # ★ 2026-11-30 lead（bug① · D006）：门相位禁切奔跑——逼近/扫视中途补右键
        #   会把走→跑速度突变叠进开环步长，落点偏离交互窗（seen=None 的根因之一）。
        if self.run_retry_phase_guard and (
                self.phase == DOOR_OPEN
                or self._door_stage in ("approach", "sweep")
                or self.phase in _EXIT_PHASES
                or self.phase in (CHEST_NATIVE, EVAC_NATIVE, STUCK_3D_ESCAPE)):
            return False
        # ★ 2026-12-04 Step6 P0 审阅修1：零成本闸全部前置 —— 低体力/补右键冷却期
        #   绝不白读图标也不刷日志（25Hz 常态奔跑下 0 日志）；开图期走下方 fix_b8 分支。
        # ★ 2026-12-05 fix_b8（D006：run_refresh_map_close_enabled=False 即旧行为）：
        #   全局路线导航恰恰**开图走路**，旧 `_map_open` 早退 ⇒ 整局没有任何补右键
        #   机会（journal_20261205_144828：奔跑 0 次、稳定走路 14.4px/s）。
        #   开图期稳定走路 ≥N 秒 → 关图(g) → 补右键(中心) → 再开图(g)，闭环后满速。
        if self._map_open:
            if self.run_refresh_map_close_enabled:
                blocked_phase = (
                    self.phase == DOOR_OPEN
                    or self._door_stage in ("approach", "sweep")
                    or self.phase in _EXIT_PHASES
                    or self.phase in (CHEST_NATIVE, EVAC_NATIVE,
                                      STUCK_3D_ESCAPE)
                    or self._blind_sweep is not None)
                if not blocked_phase and self.run_refresh_min_dist_px > 0:
                    _pxy = self._prev_obs_xy
                    _txy = self._target_xy()
                    if _pxy is not None and _txy is not None:
                        try:
                            if math.hypot(float(_txy[0]) - float(_pxy[0]),
                                          float(_txy[1]) - float(_pxy[1])) <= self.run_refresh_min_dist_px:
                                blocked_phase = True
                        except (TypeError, ValueError, IndexError):
                            pass
                if (not blocked_phase
                        and self._run_walk_since is not None
                        and now - self._run_walk_since >= self.run_refresh_walk_sec
                        and now >= self._run_retry_at):
                    return self._refresh_run_via_map_cycle(ctx, now, act, ready)
            return False
        if self._stamina_present and (self._stamina_ratio or 0.0) <= self.stamina_low_ratio:
            return False
        if now < self._run_retry_at:
            return False
        # ★ 2026-12-04 Step6 P0（D006：run_icon_guard_enabled=False 即旧行为）：
        #   左下角跑步图标是权威真源：暖黄=奔跑中 → 绝不补右键（防反切）；
        #   灰蓝=走路中 → 绕过速度窗口直接补右键；读不到则无缝落回旧速度判据。
        icon_walking = False
        if self.run_icon_guard_enabled:
            frame = _ctx_frame(ctx)
            if frame is not None or self._run_icon_reader is not None:
                icon = self.run_icon_reader.read(frame)
                if isinstance(icon, dict) and icon.get("present") is True:
                    if icon.get("running") is True:
                        # 只有确实存在「待补右键」的走路证据才留痕；常态奔跑 0 刷屏。
                        if self._run_walk_since is not None and self.log:
                            self.log("[GlobalRoute] 左下角跑步图标=暖黄(奔跑中)"
                                     " → 拦截补右键防反切")
                        self._run_walk_since = None
                        self._run_walk_last_at = None
                        self._run_speeds = []
                        return False
                    if icon.get("running") is False:
                        icon_walking = True
        # ★ 2026-12-04 Step6 提速①：走路证据过期即作废，不再复用旧窗补右键反切。
        #   图标已实锤走路时不看旧速度窗（直接放行走补右键）。
        if (not icon_walking and self.run_retry_max_stale_sec > 0
                and self._run_walk_last_at is not None
                and (now - self._run_walk_last_at) > self.run_retry_max_stale_sec):
            self._run_walk_since = None
            self._run_walk_last_at = None
            self._run_speeds = []
            return False
        if not icon_walking:
            if self._run_walk_since is None:
                return False
            if now - self._run_walk_since < self.run_retry_after_walk_sec:
                return False
        walk_since = self._run_walk_since if self._run_walk_since is not None else now
        if icon_walking:
            label = "[GlobalRoute] 左下角跑步图标=灰蓝(走路中) → 补右键切奔跑"
        else:
            label = "[GlobalRoute] 走路稳定 %.1fs → 补右键切奔跑" % (now - walk_since)
        # ★ 2026-12-07 b33（统一可配置奔跑切换键 · D006 可回退）：
        #   True = RUN_ON_ENTRY["key"] 解析（键盘/鼠标均可，零参调用签名不变）；
        #   False = 逐字节旧行为（只认 inp.right_click）。
        rcfg = getattr(config, "RUN_ON_ENTRY", None) or {}
        if bool(rcfg.get("run_key_unified_enabled", True)):
            ok, available = trigger_run_toggle(
                ctx, act, (ready or {}).get("motion", True), label,
                rcfg=rcfg, with_xy=False)
            if not available:
                return False
        else:
            fn = getattr(getattr(ctx, "inp", None), "right_click", None)
            if not callable(fn):
                return False
            ok = act(ctx, label, (ready or {}).get("motion", True), fn)
        if ok:
            try:
                ctx.run_armed = True
            except Exception:
                pass
        if self.log:
            if icon_walking:
                detail = "图标=灰蓝(走路中)"
            else:
                detail = "稳定走路 %.1fs" % (now - walk_since)
            self.log("[GlobalRoute] 补右键切奔跑：%s，结果=%s"
                     % (detail, "成功" if ok else "失败/被闸门拦"))
        self._run_retry_at = now + self.run_retry_cd_sec
        self._run_walk_since = None
        self._run_walk_last_at = None
        self._run_speeds = []
        return bool(ok)

    def _refresh_run_via_map_cycle(self, ctx, now, act, ready):
        """开图期稳定走路自愈：关图(g) → 补右键(中心) → 再开图(g)。

        ★ 2026-12-05 fix_b8（journal_20261205_144828 真机）：全局路线导航全程
          开图走路，`_map_open` 早退把补右键机会全掐掉（移动态=奔跑 0 次，
          稳定走路 14.4px/s）→ 本序列只在稳定走路证据 ≥ `run_refresh_walk_sec`
          且不在门/EXIT/STUCK 相位时触发。
        ⚠️ 关图必须闭环确认（`_close_map`）；关不掉就绝不在开图态点右键（被吞）。
        ⚠️ 无论右键成败都要把图开回来，否则整局退出全览导航。
        """
        walk_sec = (now - self._run_walk_since
                    if self._run_walk_since is not None else 0.0)
        if self.log:
            self.log("[GlobalRoute] 稳定走路 %.1fs（开图期）→ 关图补右键再开图"
                     % walk_sec)
        # 先落冷却与清证据：无论本次序列成败，都不在下一拍反复开关图。
        self._run_retry_at = now + self.run_refresh_cooldown_sec
        self._run_walk_since = None
        self._run_walk_last_at = None
        self._run_speeds = []
        # ① 关图（闭环确认；关不掉本拍绝不点右键）。
        if not self._close_map(ctx, act):
            if self.log:
                self.log("[GlobalRoute] 开图期补右键：关图失败 → 本拍不发右键"
                         "（防吞），%.0fs 后再试" % self.run_refresh_cooldown_sec)
            return False
        # ② fix_b8v2 F2 图标权威（D006：run_refresh_icon_check_enabled=False 即 b8 行为）：
        #   关图闭环后地图覆盖层已撤 → 立刻重抓新帧读左下角跑步图标。奔跑中被家具
        #   顶住 ≥6s 时速度中位数≈0 同样会攒出本序列，此时点右键会把奔跑反切回走路
        #   （20s 后再反切，振荡）⇒ 暖黄(奔跑中) 只重开图、绝不点右键。
        icon = None
        if self.run_refresh_icon_check_enabled:
            frame = None
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                try:
                    frame = grab()               # 关图后的新帧（防读开图前旧帧）
                except Exception:             # noqa: BLE001
                    frame = None
            try:
                icon = self.run_icon_reader.read(frame)
            except Exception:                 # noqa: BLE001
                icon = None
        icon_present = isinstance(icon, dict) and icon.get("present") is True
        if icon_present and icon.get("running") is True:
            if self.log:
                self.log("[GlobalRoute] 开图期补右键：图标暖黄(奔跑中) → 跳过防反切")
            # 已实锤奔跑：无需再点右键；仍必须把全览开回来（否则整局退出开图导航）。
            try:
                ctx.run_armed = True
            except Exception:                 # noqa: BLE001
                pass
            reopened = bool(self._open_map(ctx, act, ready))
            if self.log:
                self.log("[GlobalRoute] 开图期补右键：图标暖黄(奔跑中)，"
                         "跳过右键 / 重开图=%s"
                         % ("成功" if reopened else "失败"))
            return bool(reopened)
        if self.log:
            if icon_present:
                self.log("[GlobalRoute] 开图期补右键：图标灰蓝(走路中)"
                         " → 补右键切奔跑")
            elif self.run_refresh_icon_check_enabled:
                self.log("[GlobalRoute] 开图期补右键：图标读不到(present=False)"
                         " → 落回速度证据")
        # ③ 补右键（中心坐标/按住时长复用 RUN_ON_ENTRY，与开局右键同源）。
        #   ★ 2026-12-07 b33（D006 可回退）：True = 按 RUN_ON_ENTRY["key"] 解析
        #   （键盘键 key_tap / 中键侧键 mouse_click / 右键 right_click 均带坐标）；
        #   False = 逐字节旧行为（硬编码 right_click）。
        rcfg = getattr(config, "RUN_ON_ENTRY", None) or {}
        ok = False
        if bool(rcfg.get("run_key_unified_enabled", True)):
            _ok, available = trigger_run_toggle(
                ctx, act, (ready or {}).get("motion", True),
                "全局路线：开图期稳定走路 → 补右键切奔跑",
                rcfg=rcfg, with_xy=True)
            if available:
                ok = bool(_ok)
                if ok:
                    try:
                        ctx.run_armed = True
                    except Exception:            # noqa: BLE001
                        pass
            elif self.log:
                self.log("[GlobalRoute] 开图期补右键：当前输入层无右键 → 直接重开图")
        else:
            fn = getattr(getattr(ctx, "inp", None), "right_click", None)
            if callable(fn):
                xy = tuple(rcfg.get("right_click_xy", (960, 540)) or (960, 540))
                hold_ms = int(rcfg.get("right_click_hold_ms", 70) or 70)
                ok = bool(act(ctx, "全局路线：开图期稳定走路 → 补右键切奔跑",
                              (ready or {}).get("motion", True), fn,
                              xy[0], xy[1], hold_ms=hold_ms))
                if ok:
                    try:
                        ctx.run_armed = True
                    except Exception:        # noqa: BLE001
                        pass
            elif self.log:
                self.log("[GlobalRoute] 开图期补右键：当前输入层无右键 → 直接重开图")
        # ④ 再开图（含全览钉位复核/安全光标位，恢复开图导航）。
        reopened = bool(self._open_map(ctx, act, ready))
        if self.log:
            self.log("[GlobalRoute] 开图期补右键结果=%s / 重开图=%s"
                     % ("成功" if ok else "失败/被闸门拦",
                        "成功" if reopened else "失败"))
        return bool(ok and reopened)

    # --------------------------------------------------------- 内部：全览宝箱
    # --------------------------------- 紫箱开箱确认 / 背包价值（2026-12-02 184617）
    @staticmethod
    def _safe_num(val):
        """只认真数值：bool / Mock / 字符串等一律 None（防桩件假值）。"""
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
        return None

    def _read_bag_value(self, ctx, percept=None, allow_perceive=False):
        """读背包价值：ctx.backpack_peak / percept.backpack_value（可按需 perceive）。"""
        vals = []
        base_peak = self._safe_num(getattr(ctx, "backpack_peak", None))
        if base_peak is not None:
            vals.append(base_peak)
        # ★ 2026-12-07 b31 P0-3（Lead 加固 · D006）：实时单帧 OCR 读数同受毛刺闸约束，
        #   防止 `percept.backpack_value=617000` 绕过 Explore/Loot 直接误确认未开紫箱。
        _exp = getattr(config, "EXPLORE", {}) or {}
        _guard = bool(_exp.get("bag_value_spike_guard_enabled", True))
        try:
            _max_jump = int(_exp.get("bag_value_max_single_jump", 80000) or 0)
        except (TypeError, ValueError):
            _max_jump = 0
        _ref = base_peak if base_peak is not None else 0

        def _accept_live(val):
            if val is None:
                return False
            if _guard and _max_jump > 0 and (int(val) - _ref) > _max_jump:
                return False
            return True

        v = self._safe_num(getattr(percept, "backpack_value", None))
        if _accept_live(v):
            vals.append(v)
        if allow_perceive and callable(getattr(ctx, "perceive", None)):
            try:
                p = ctx.perceive()
            except Exception:                          # noqa: BLE001
                p = None
            v = self._safe_num(getattr(p, "backpack_value", None))
            if _accept_live(v):
                vals.append(v)
        return max(vals) if vals else None

    def _mark_chest_looted_confirmed(self, xy, bag_before, bag_after):
        """背包价值增量确认紫箱已开：记 visited / 清 pending / 计数 / 清交接基线。"""
        if xy is None:
            return
        x, y = float(xy[0]), float(xy[1])
        # ★ 2026-12-16 b39（D006 可回退）：开箱前水滴反光误读（0 < bag_before < tol）且
        #   开箱后已达紫箱门槛 → 按真实基线 0 计算增量（保留 60→2000 木箱测试语义）。
        eff_before = float(bag_before)
        if (self.chest_confirm_bag_glitch_tol > 0.0
                and 0.0 < eff_before < self.chest_confirm_bag_glitch_tol
                and self.chest_confirm_min_purple_delta > 0.0
                and float(bag_after) >= self.chest_confirm_min_purple_delta):
            eff_before = 0.0
        delta = float(bag_after) - eff_before
        # ★ 2026-12-04 215651（D006 可回退）：交接增量 ≥ 旧 min_delta 但低于紫箱下限
        #   → 疑绿3.5 内木箱/秘言箱（真紫箱实测 7000~20000），不占紫箱配额、不记交接
        #   基线生效；仍把该 xy 记 visited（防同坐标重试空转）。
        #   chest_confirm_min_purple_delta=0.0 = 旧行为逐字节不变。
        if (self.chest_confirm_min_purple_delta > 0
                and delta < self.chest_confirm_min_purple_delta):
            if not any(p is not None and math.hypot(x - p[0], y - p[1])
                       <= self.map_chest_dedup_px for p in self._visited_chests):
                self._visited_chests.append((x, y))
            self._pending_unlooted_chests = [
                p for p in self._pending_unlooted_chests
                if p is None or math.hypot(x - p[0], y - p[1]) > 1.0]
            # ★ 2026-12-05 fix012126 / b39（D006）：开出的不是紫箱（木箱/秘言箱）→
            #   名额槽按「未确认紫箱」归还；b39 默认不再写进补猎排除集，防真紫箱近旁被拉黑。
            if (not self.chest_low_delta_keep_hunt_eligible_enabled
                    and self.chest_hunt_icon_first
                    and not any(p is not None
                                and math.hypot(x - p[0], y - p[1])
                                <= self.map_chest_dedup_px
                                for p in self._looted_chest_coords)):
                self._looted_chest_coords.append((x, y))
            self._release_quota_slot(xy=(x, y), confirmed=False)
            self._chest_handoff_xy = None
            self._chest_handoff_bag = None
            if self.log:
                self.log("[GlobalRoute] 紫箱确认增量 %.0f 低于紫箱下限 %.0f "
                         "→ 不占配额（疑木箱/秘言箱）"
                         % (delta, self.chest_confirm_min_purple_delta))
            return
        if not any(p is not None and math.hypot(x - p[0], y - p[1])
                   <= self.map_chest_dedup_px for p in self._visited_chests):
            self._visited_chests.append((x, y))
        self._pending_unlooted_chests = [
            p for p in self._pending_unlooted_chests
            if p is None or math.hypot(x - p[0], y - p[1]) > 1.0]
        self._purple_looted += 1
        # ★ 2026-12-05 fix012126 / b31 P0-2（D006）：确认开箱 → 记坐标（补猎排除/降序）+ 名额槽
        #   转确认（不归还）。`chest_hunt_filter_smart_enabled` 独立开启时也必须落账。
        if ((self.chest_hunt_icon_first or self.chest_hunt_filter_smart_enabled)
                and not any(p is not None
                            and math.hypot(x - p[0], y - p[1])
                            <= self.map_chest_dedup_px
                            for p in self._looted_chest_coords)):
            self._looted_chest_coords.append((x, y))
        self._release_quota_slot(xy=(x, y), confirmed=True)
        if not any(p is not None and math.hypot(x - p[0], y - p[1])
                   <= self.map_chest_dedup_px for p in self._seen_chest_coords):
            self._seen_chest_coords.append((x, y))
        self._purple_added = max(self._purple_added, self._purple_looted)
        self._chest_handoff_xy = None
        self._chest_handoff_bag = None
        if self.log:
            self.log("[GlobalRoute] 紫箱 (%.1f,%.1f) 背包价值 +%d（%d→%d）"
                     "→ 确认已开箱（%d/%d）"
                     % (x, y, int(bag_after) - int(bag_before),
                        int(bag_before), int(bag_after),
                        self._purple_looted, self.purple_chest_max))

    def sync_backpack_peak(self, bag_val):
        """记录背包价值峰值，并在存在待确认紫箱交接时按增量确认已开箱（184617）。"""
        v = self._safe_num(bag_val)
        if v is None:
            return False
        self._bag_peak = max(int(getattr(self, "_bag_peak", 0) or 0), v)
        if not self.chest_bag_looted_confirm_enabled or self._chest_handoff_xy is None:
            return False
        base = (self._chest_handoff_bag
                if self._chest_handoff_bag is not None else 0)
        if (v - base) < self.chest_bag_looted_min_delta:
            return False
        self._mark_chest_looted_confirmed(self._chest_handoff_xy, base, v)
        return True

    def _record_chest_handoff(self, ctx):
        """Q 交 Loot 时记下紫箱坐标 + 当前背包价值（增量确认的基线）。"""
        tid = str((self._target or {}).get("id", ""))
        if not (tid.startswith("map_chest_") or "_chest_" in tid):
            return
        # ★ 2026-12-04 150928（D006）：追 map_chest_* 紫箱但 Q 实际锁的只是 pri<3
        #   普通容器 → 不记坐标/基线，防 Loot 开出木箱 +3000 被误确认成紫箱已开。
        #   False = 旧行为（照记）。
        if (self.q_chest_handoff_require_big_chest
                and self._is_map_chest_target()
                and isinstance(self._q_target, dict)):
            try:
                q_pri = int(self._q_target.get("priority") or 1)
            except (TypeError, ValueError):
                q_pri = 1
            if q_pri < 3:
                return
        xy = self._target_xy()
        if xy is None:
            return
        # ★ 2026-12-04 194501（D006）：交接确认同坐标去重——Loot 链续按邻箱徽章时目标点
        #   与已确认紫箱同坐标（≤map_chest_dedup_px）→ 不记交接基线/不占配额。
        #   False = 旧行为（同坐标照记，可能把邻木箱增量二次确认成紫箱 3/2）。
        if (self.chest_handoff_dedup_enabled
                and any(p is not None
                        and math.hypot(float(xy[0]) - float(p[0]),
                                       float(xy[1]) - float(p[1]))
                        <= self.map_chest_dedup_px
                        for p in self._visited_chests)):
            if self.log:
                self.log("[GlobalRoute] 紫箱交接同坐标去重 → 不记配额（Loot 链邻箱防串记）")
            return
        self._chest_handoff_xy = (float(xy[0]), float(xy[1]))
        self._chest_handoff_bag = self._read_bag_value(
            ctx, None, allow_perceive=False)

    def _sync_chest_handoff_looted(self, ctx, percept=None, allow_perceive=False):
        """Q 交接后背包价值增 ≥ 阈值 → 确认该紫箱已开（清交接防重复占配额）。"""
        if not self.chest_bag_looted_confirm_enabled:
            return False
        if self._chest_handoff_xy is None:
            return False
        bag_now = self._read_bag_value(ctx, percept, allow_perceive=allow_perceive)
        if bag_now is None:
            return False
        base = (self._chest_handoff_bag
                if self._chest_handoff_bag is not None else 0)
        if (bag_now - base) < self.chest_bag_looted_min_delta:
            return False
        self._mark_chest_looted_confirmed(self._chest_handoff_xy, base, bag_now)
        return True

    def _in_excluded_chest_rect(self, xy):
        """是否在用户明确忽略的稀有宝藏房矩形内（红6下方 / 红1下方）。"""
        if not xy or not self.purple_chest_exclude_rects:
            return False
        x, y = float(xy[0]), float(xy[1])
        for x1, y1, x2, y2 in self.purple_chest_exclude_rects:
            if min(x1, x2) <= x <= max(x1, x2) and min(y1, y2) <= y <= max(y1, y2):
                return True
        return False
    def _quota_confirmed_count(self):
        """名额「已消耗」口径：确认开箱数；开关关/无确认通道时 = 旧 `_purple_added`。"""
        if self._quota_active():
            return int(self._purple_looted)
        return int(self._purple_added)

    def _quota_active(self):
        """确认口径是否真正生效（名额按确认消耗必须有背包增量确认通道）。"""
        return bool(self.chest_intercept_quota_counts_confirmed
                    and self.chest_bag_looted_confirm_enabled)

    def _quota_remaining(self):
        """剩余插队名额（上限仍 purple_chest_max）：确认数 + 未决插队槽占位。"""
        if not self._quota_active():
            return max(0, self.purple_chest_max - self._purple_added)
        return max(0, self.purple_chest_max - self._quota_confirmed_count()
                   - len(self._quota_slots))

    def _register_quota_slot(self, tid, xy, counted):
        """登记一个「已插队未决」名额槽；counted=该箱曾使 `_purple_added` +1。

        ★ 同箱 184617 补插队（counted=False）不耗名额：不新建槽、也不改已有
        新箱槽；只有「新见到的不同箱」占名额（与旧 `_purple_added` 口径一致）。
        """
        if not self._quota_active() or xy is None or not counted:
            return False
        try:
            x, y = float(xy[0]), float(xy[1])
        except (TypeError, ValueError, IndexError):
            return False
        tid_s = str(tid)
        for s in self._quota_slots:
            sxy = s.get("xy")
            same_id = (s.get("id") == tid_s)
            same_xy = (sxy is not None
                       and math.hypot(x - float(sxy[0]), y - float(sxy[1]))
                       <= self.map_chest_dedup_px)
            if same_id or same_xy:
                s["id"] = tid_s
                s["xy"] = (x, y)
                s["counted"] = bool(s.get("counted") or counted)
                return False
        self._quota_slots.append({"id": tid_s, "xy": (x, y),
                                  "counted": bool(counted)})
        return True

    def _release_quota_slot(self, xy=None, tid=None, confirmed=False):
        """释放名额槽：confirmed=True 表示确认开箱（不归还）；False 为最终失败→归还。"""
        if not self._quota_active() or not self._quota_slots:
            return False
        try:
            qx, qy = float(xy[0]), float(xy[1])
        except (TypeError, ValueError, IndexError):
            qx = qy = None
        kept, released = [], []
        for s in self._quota_slots:
            sxy = s.get("xy")
            hit = False
            if tid is not None and s.get("id") == str(tid):
                hit = True
            if qx is not None and sxy is not None:
                if math.hypot(qx - float(sxy[0]), qy - float(sxy[1])) \
                        <= self.map_chest_dedup_px:
                    hit = True
            (released if hit else kept).append(s)
        if not released:
            return False
        self._quota_slots = kept
        refund = 0 if confirmed else sum(
            1 for s in released if s.get("counted"))
        if refund > 0:
            floor = self._quota_confirmed_count()
            self._purple_added = max(floor,
                                     int(self._purple_added) - refund)
            if self.log:
                self.log("[GlobalRoute] 紫箱插队目标最终未开箱 → 归还名额 %d"
                         "（本局 %d/%d）"
                         % (refund, self._quota_confirmed_count(),
                            self.purple_chest_max))
        return True

    def _intercept_chests(self, ctx, switch=True):
        # ★ 184617：Q 交接紫箱后背包价值已增 → 先确认开箱，再算剩余名额。
        self._sync_chest_handoff_looted(ctx)
        if self._evac_mode:
            return
        if not self.purple_chest_priority:
            return
        if self._last_obs is None or not self._last_obs.get("ok"):
            return
        new_distinct_added = 0
        if self.chest_distinct_quota_enabled:
            # ★ 184617：去重配额——名额满时，只有「已见的箱都已落 visited 或
            #   已完成一次重插队」才真正收工；否则仍允许把漏开的同箱补插一次。
            new_remaining = self._quota_remaining()
            if new_remaining <= 0:
                settled = all(
                    any(p is not None and math.hypot(sx - p[0], sy - p[1])
                        <= self.map_chest_dedup_px
                        for p in self._visited_chests)
                    or self._chest_requeue_counts.get(idx, 0) >= 1
                    for idx, (sx, sy) in enumerate(self._seen_chest_coords))
                if settled:
                    return
        else:
            # D006 旧行为：名额按「插队次数」消耗（含同箱重复检出）。
            remaining = self._quota_remaining()
            if remaining <= 0:
                return
        frame = _ctx_frame(ctx)
        # 2026-11-25：全览/我的位置两套模板尺度不同（0.40 / 1.00）。
        # 当前观察若明确是 myloc，就不能再硬套 fullview 尺度；否则紫箱图标全漏。
        view = str((self._last_obs or {}).get("view") or "fullview")
        if view not in ("fullview", "myloc"):
            view = "fullview"
        try:
            chests = self.map_reader.chests(frame, view=view) or []
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] 宝箱读取异常（%s）：%r" % (view, e))
            return
        obs = self._last_obs
        scale = float(obs.get("scale") or 1.0)
        ps = obs.get("player_screen") or [960.0, 540.0]
        added = []
        for i, ch in enumerate(chests):
            if (not self.chest_distinct_quota_enabled
                    and len(added) >= remaining):
                break
            c = ch.get("center") if isinstance(ch, dict) else ch
            if not c:
                continue
            # ★ bug② 圆点假阳守卫：候选屏幕中心距玩家圆点过近 → 模板把圆点自身误匹配成箱，跳过。
            if (self.map_chest_dot_guard_enabled
                    and self.map_chest_dot_exclude_px > 0
                    and math.hypot(float(c[0]) - float(ps[0]),
                                   float(c[1]) - float(ps[1]))
                    <= self.map_chest_dot_exclude_px):
                if self.log:
                    self.log("[GlobalRoute] 紫箱候选距玩家圆点 %.1fpx≤%.0f → 判圆点假阳跳过"
                             % (math.hypot(float(c[0]) - float(ps[0]),
                                           float(c[1]) - float(ps[1])),
                                self.map_chest_dot_exclude_px))
                continue
            gx = float(obs["x"]) + scale * (float(c[0]) - float(ps[0]))
            gy = float(obs["y"]) + scale * (float(c[1]) - float(ps[1]))
            # ★ bug② 锚点吸附：反投影坐标落巡检锚点附近 → 改用真刷新点坐标（救本局假箱偏19px）。
            # ★ 201209 Batch 3A-1：吸附日志延后到去重闸之后，避免同箱重检出反复刷屏。
            snapped_from = None
            snapped_to = None
            if (self.map_chest_anchor_snap_enabled
                    and self.map_chest_anchor_snap_px > 0):
                for ent in self.purple_patrol_targets:
                    axy = ent[1] if (isinstance(ent, (tuple, list))
                                     and len(ent) == 2
                                     and isinstance(ent[1], (tuple, list))) else ent
                    if not (isinstance(axy, (tuple, list)) and len(axy) == 2):
                        continue
                    if math.hypot(gx - float(axy[0]), gy - float(axy[1])) \
                            <= self.map_chest_anchor_snap_px:
                        snapped_from = (gx, gy)
                        snapped_to = (float(axy[0]), float(axy[1]))
                        gx, gy = snapped_to
                        break
            # ★ bug② 最小距离闸：反投影后仍距玩家<阈值 → 不立即switch，留待下轮复扫（防零走位判到达）。
            if (self.map_chest_min_dist_px > 0
                    and math.hypot(gx - float(obs["x"]), gy - float(obs["y"]))
                    < self.map_chest_min_dist_px):
                if self.log:
                    self.log("[GlobalRoute] 紫箱 (%.1f,%.1f) 距玩家<%.0fpx → 本轮不插队待复扫"
                             % (gx, gy, self.map_chest_min_dist_px))
                continue
            if self._in_excluded_chest_rect((gx, gy)):
                if self.log:
                    self.log("[GlobalRoute] 忽略屏蔽区（宝藏房）宝箱 (%.1f,%.1f)"
                             % (gx, gy))
                continue
            if (self.purple_patrol_route_enabled and not self._muse_done
                    and "statue" in self._failed
                    and 300.0 <= gx <= 410.0 and gy < 68.0):
                if self.log:
                    self.log("[GlobalRoute] 雕像失败 → 忽略北侧封锁区宝箱 (%.1f,%.1f)"
                             % (gx, gy))
                continue
            if self._is_dup((gx, gy)):
                continue
            # ★ 201209 Batch 3A-1：通过去重闸后才打印吸附日志（重复候选不刷屏）。
            if snapped_from is not None and self.log:
                self.log("[GlobalRoute] 紫箱 (%.1f,%.1f) 吸附到巡检锚点 (%.1f,%.1f)"
                         % (snapped_from[0], snapped_from[1],
                            snapped_to[0], snapped_to[1]))
            if self.chest_distinct_quota_enabled:
                # ★ 184617：同箱重检出 → 只在「未补插队过」时补插一次（不耗名额）；
                #   补插过仍出现 → 判不可开，记 visited 压掉（防无限复扫烧槽）。
                counted_flag = False
                seen_idx = None
                for idx, (sx, sy) in enumerate(self._seen_chest_coords):
                    if math.hypot(gx - sx, gy - sy) <= self.map_chest_dedup_px:
                        seen_idx = idx
                        break
                if seen_idx is not None:
                    if self._chest_requeue_counts.get(seen_idx, 0) < 1:
                        self._chest_requeue_counts[seen_idx] = 1
                    else:
                        if not any(
                                p is not None
                                and math.hypot(gx - p[0], gy - p[1])
                                <= self.map_chest_dedup_px
                                for p in self._visited_chests):
                            self._visited_chests.append((gx, gy))
                        continue
                else:
                    if new_remaining <= 0:
                        continue
                    self._seen_chest_coords.append((gx, gy))
                    new_remaining -= 1
                    new_distinct_added += 1
                    counted_flag = True
            else:
                counted_flag = True
            tid = "map_chest_%d" % (len(self._visited) + len(self._queue) + i + 1)
            # ★ 2026-12-03 Batch B2：同时记住该紫箱在全览面板的屏幕点，供卡死时
            #   点「宝箱原生导航」兜底（_chest_screen_xy 优先用当前 obs 现算，这里只兜底）。
            chest_t = {"id": tid, "kind": "xy", "xy": (gx, gy),
                       "screen_xy": (int(float(c[0])), int(float(c[1])))}
            # ★ 2026-12-05 fix012126（D006）：名额确认口径下记录该箱是否曾使
            #   `_purple_added` +1（同箱补插队不计数，失败归还时也不多退）。
            if self._quota_active():
                chest_t["quota_counted"] = bool(counted_flag)
            # 绿3.5：箱坐标落用户口径房中房矩形 → 不直接 A* 冲箱，
            # 后面展开为「唯一出入口 → 内箱 → Q/Loot → 原路退出」有序航点。
            if (self.green35_subroute_enabled
                    and self._in_green35_rect((gx, gy))):
                if self._green35_busy():
                    continue
                chest_t["green35_chest"] = True
                chest_t["green35_tid"] = tid
                chest_t["green35_xy"] = (gx, gy)
            added.append(chest_t)
        if not added:
            return
        if self.chest_distinct_quota_enabled:
            # ★ 184617：只按「新见到的不同箱」消耗名额（重插队的同箱不算）。
            self._purple_added += new_distinct_added
        else:
            self._purple_added += len(added)
        # ★ bug② 记录已插队但未开箱的紫箱坐标（供 patrol 锚点兜底 Q 判据）。
        for t in added:
            txy = t.get("xy")
            if txy is not None and txy not in self._pending_unlooted_chests:
                self._pending_unlooted_chests.append(txy)
        # ★ 2026-12-05 fix012126（D006）：确认口径下登记「已插队未决」名额槽；
        #   确认开箱/最终失败时由 _release_quota_slot 转确认或归还。
        if self._quota_active():
            for t in added:
                self._register_quota_slot(t.get("id"), t.get("xy"),
                                          bool(t.get("quota_counted")))
        on_statue = ((self._target or {}).get("id") == "statue"
                     or (self._target or {}).get("kind") == "statue")
        has_statue_q = any(t.get("id") == "statue" or t.get("kind") == "statue"
                           for t in self._queue)
        if not self._muse_done and (on_statue or has_statue_q):
            front = [t for t in added
                     if not (300.0 <= t["xy"][0] <= 410.0 and t["xy"][1] < 68.0)]
            after_statue = [t for t in added
                            if (300.0 <= t["xy"][0] <= 410.0 and t["xy"][1] < 68.0)]
        else:
            front = list(added)
            after_statue = []

        def _expand_green35(seq):
            out = []
            for t in seq:
                if t.get("green35_chest"):
                    gate_t = {
                        "id": "green35_gate", "kind": "xy",
                        "xy": self._green35_gate(),
                        "green35_tid": t.get("green35_tid") or t.get("id"),
                        "green35_xy": t.get("green35_xy") or t.get("xy"),
                    }
                    out.append(gate_t)
                    t = dict(t)
                    t.pop("green35_tid", None)
                    t.pop("green35_xy", None)
                out.append(t)
            return out

        front = _expand_green35(front)
        after_statue = _expand_green35(after_statue)
        if front:
            # ★ 2026-11-25：切向最近一次全览检出的可达紫箱；雕像封锁区宝箱排在雕像解锁后。
            old = self._target if switch else None
            if switch and old and old.get("id") != "exit" \
                    and not str(old.get("id", "")).startswith("map_chest_") \
                    and self.phase != NAV_CLOSE:
                self._queue.insert(0, dict(old))
            self._queue = [dict(t) for t in front] + self._queue
            if switch:
                self._target = self._queue.pop(0)
                if str(self._target.get("id", "")).startswith("green35_"):
                    self._green35_activate_from_gate(self._target)
                elif self._target.get("green35_chest"):
                    self._green35_activate_from_chest(self._target)
                self._target_spec = self._target.get("id")
                self._need_goal = True
                self.phase = NAV_WALK if self._map_open else NAV_OPEN
        if after_statue:
            statue_q_idx = next(
                (idx for idx, t in enumerate(self._queue)
                 if t.get("id") == "statue" or t.get("kind") == "statue"),
                None,
            )
            ins_at = (statue_q_idx + 1) if statue_q_idx is not None else 0
            self._queue[ins_at:ins_at] = [dict(t) for t in after_statue]
        if self.log:
            mode = ("立即切换" if (front and switch)
                    else ("雕像解锁后前往" if (after_statue and not front)
                          else "排队等缪斯"))
            self.log("[GlobalRoute] 全览紫箱插队 %d 个（本局 %d/%d，%s）"
                     % (len(added), self._quota_confirmed_count(),
                        self.purple_chest_max, mode))

    def _is_dup(self, xy):
        if not xy:
            return True
        r = self.map_chest_dedup_px
        pts = list(getattr(self, "_visited_chests", ()))
        for t in self._queue:
            if str(t.get("id", "")).startswith("map_chest_"):
                pts.append(t.get("xy"))
        tgt = self._target or {}
        if str(tgt.get("id", "")).startswith("map_chest_"):
            pts.append(tgt.get("xy"))
        return any(
            p is not None and math.hypot(xy[0] - p[0], xy[1] - p[1]) <= r
            for p in pts
        )

    # --------------------------------------------------------------- 内部：Q
    def _is_q_side_item(self, target=None):
        """当前 Q 目标是否为「副目标」（2026-12-03 / 2026-12-04 150928 · D006）。

        priority<=1 → True（普通散落物，旧判；异常仍 False）。
        新增：priority<3 且 q_chest_handoff_require_big_chest 且当前追 map_chest_*
        → True（普通容器按副目标交接，绝不占紫箱配额；False = 旧行为）。
        """
        tgt = self._q_target if target is None else target
        if not isinstance(tgt, dict):
            return False
        try:
            pri = int(tgt.get("priority") or 1)
        except (TypeError, ValueError):
            return False
        if pri <= 1:
            return True
        return bool(pri < 3
                    and self.q_chest_handoff_require_big_chest
                    and self._is_map_chest_target())

    def _q_early_badge_container_only(self, ctx, percept):
        """Q 早交窄闸（2026-12-04 150928 · D006）：画面只见 pri==2 普通容器。

        仅当 q_chest_handoff_require_big_chest、当前追 map_chest_*、已锁目标非
        pri>=3 且存在有效 F 徽章时才可能返回 True；此时多读一帧 Q 标签：
        存在 pri==2 且不存在 pri>=3 → True（徽章是普通木箱自身弹的，须跳过早交）；
        含任意 pri>=3 或无 pri==2（含空 targets）→ False（早交照常，不误伤紫箱）。
        开关 False / 非 map_chest_* / 已锁 pri>=3 → 直接 False，零额外 OCR。
        """
        if not self.q_chest_handoff_require_big_chest:
            return False
        if not self._is_map_chest_target():
            return False
        tgt = self._q_target
        if isinstance(tgt, dict):
            try:
                if int(tgt.get("priority") or 1) >= 3:
                    return False
            except (TypeError, ValueError):
                pass
        if not self._badge(ctx):
            return False
        res = self._q_read(ctx, percept)
        pris = []
        for t in (res.get("targets") or ()):
            if not isinstance(t, dict):
                continue
            try:
                pris.append(int(t.get("priority") or 1))
            except (TypeError, ValueError):
                pris.append(1)
        if 2 not in pris:
            return False
        return not any(p >= 3 for p in pris)

    def _q_target_allowed(self, target):
        """Q 目标放行闸（2026-12-03 / 2026-12-04 150928 · D006）。

        priority>=3 → 放行；priority==2 → 追 map_chest_* 且
        q_map_chest_require_big_chest=True 时拒绝（普通容器不得截胡全览紫箱；
        False = 旧放行）；priority<=1 → 仅当 q_loot_item_min_value>0、
        单房配额未满、_safe_num(value) 非 None 且严格 > 阈值才放行（None/低值全拒）。
        """
        if not isinstance(target, dict):
            return False
        try:
            pri = int(target.get("priority") or 1)
        except (TypeError, ValueError):
            pri = 1
        if pri >= 3:
            return True
        if pri == 2:
            if self.q_map_chest_require_big_chest and self._is_map_chest_target():
                return False
            return True
        if self.q_loot_item_min_value <= 0 or self.q_side_item_max_per_room <= 0:
            return False
        if self._q_side_items_taken >= self.q_side_item_max_per_room:
            return False
        val = self._safe_num(target.get("value"))
        return val is not None and val > self.q_loot_item_min_value

    def _try_handoff_q_badge(self, ctx, pickup_panel=False):
        """检测到有效交互 F 徽章（或可拾取面板）时递交票据并立即切换 Loot。"""
        badge = self._badge(ctx)
        is_side_item = self._is_q_side_item()
        if not badge:
            # ★ 2026-12-03（D006）：面板开着也可直接交 Loot 顺手捡；不写假 q_loot_badge。
            # ★ 2026-12-03 Batch2A：无徽章兜底**只给散落物**（is_side_item），
            #   避免追 priority>=2 紫箱时被杂物面板抢走交接；面板判据兼容
            #   `pickup_panel` 与 policy 的 `_pickup_open`（主循环接线前可能为 False）。
            pol = getattr(ctx, "interact_policy", None)
            has_panel = bool(pickup_panel or (
                pol is not None and getattr(pol, "_pickup_open", False)))
            if not (is_side_item and has_panel):
                return None
            if (self.q_side_item_max_per_room <= 0
                    or self._q_side_items_taken >= self.q_side_item_max_per_room):
                return None
            # ★ Batch2A：清零拾取面板轮询戳，防 `Loot.update` 首拍撞 2.0s 节流
            #   读到旧 `False` 直接空手退出（下一轮 OCR 立即重判）。
            if pol is not None:
                try:
                    pol._pickup_polled = 0.0
                except Exception:                    # noqa: BLE001
                    pass
            self._q_loot_handed = True
            self._q_last_handed_side_item = True
            self._q_side_items_taken += 1
            self.phase = Q_LOOT
            if self.log:
                self.log("[GlobalRoute] Q 阶段可拾取面板已开（无徽章）→ 交 Loot 顺手捡"
                         "（本房 %d/%d）" % (self._q_side_items_taken,
                                            self.q_side_item_max_per_room))
            return True, "Loot"
        try:
            setattr(ctx, "q_loot_badge", {"badge": badge, "at": time.time()})
        except Exception:                            # noqa: BLE001
            pass
        self._q_loot_handed = True
        if is_side_item:
            # ★ 2026-12-03（D006）：散落物绝不冒充紫箱交接，防污染背包增量/visited。
            self._q_last_handed_side_item = True
            self._q_side_items_taken += 1
        else:
            # ★ 184617：记下本次交接紫箱坐标 + 背包价值基线（Loot 回来按增量确认开箱）。
            self._record_chest_handoff(ctx)
            self._q_last_handed_side_item = False
        self.phase = Q_LOOT
        if self.log:
            cx, cy = badge.get("center") or (0.0, 0.0)
            self.log("[GlobalRoute] Q 阶段检测到可交互 F 徽章（score=%.2f@%.0f,%.0f）→ 立即交 Loot"
                     % (float(badge.get("score") or 0.0), float(cx), float(cy)))
        return True, "Loot"

    def _q_restore_pitch(self, ctx, act, ready):
        """把 Q 段累计的俯仰偏移回正到 0°（保证空扫离场净漂移为零）。

        只在 motion 真的支持 `pitch_deg` 时动作；失败保留偏移，不阻塞相位推进。
        俯仰不改水平朝向，**不**调 `mark_camera_turned`（WASD 向量仍有效）。
        """
        if abs(self._q_pitch_offset_deg) <= 1e-6:
            return
        mot = _motion(ctx)
        if not callable(getattr(mot, "pitch_deg", None)):
            return
        delta = -self._q_pitch_offset_deg
        ok = act(ctx, "全局路线：Q 俯仰回正 %+.0f°" % delta,
                 ready.get("motion", False), mot.pitch_deg, delta)
        if ok:
            self._q_pitch_offset_deg = 0.0

    def _q_begin(self, now):
        self._q_target = None
        self._q_views = 0
        self._q_steps = 0
        self._q_t0 = now
        self._q_last_scan = 0.0
        self._q_wait_need = self.q_scan_settle_sec
        self._q_key_at = 0.0
        self._q_done = False
        self._q_loot_handed = False
        self._q_side_items_taken = 0
        self._q_last_handed_side_item = False
        self._q_reacquire_used = 0
        # ★ 2026-12-06 b28 P0-2：新 Q 段清零「已对准/消退直行」运行态。
        self._q_aimed_aligned = False
        self._q_fade_approach_active = False
        self._q_fade_approach_steps = 0
        # ★ 2026-12-03 175228：新 Q 段从 0° 净俯仰偏移起步。
        self._q_pitch_aim_steps = 0
        self._q_pitch_offset_deg = 0.0
        self._q_pitch_stage = 0
        self._q_pitch_pass_done = False
        # ★ 每次 Q 段只允许尝试一次「切武器关嗅盒」（防来回切槽/刷屏）。
        self._q_sniff_unarm_tried = False
        self._q_empty_snapped = False

    def _tick_q(self, ctx, now, act, ready, percept):
        if self._q_done:
            self._complete_target(now, looted=self._q_loot_handed)
            return True, None
        if self.room_loot_budget_sec > 0 and (now - self._q_t0) \
                >= self.room_loot_budget_sec:
            if self.log:
                self.log("[GlobalRoute] 单房搜刮预算到期 → 下一目标")
            # ★ 2026-12-03 175228：预算到期放弃前先把 Q 段俯仰回正（未交接才做）。
            if not self._q_loot_handed:
                self._q_restore_pitch(ctx, act, ready)
            self._q_done = True
            self._complete_target(now, looted=self._q_loot_handed)
            return True, None
        if self._q_loot_handed:
            # ★ 2026-12-03（D006）：Q 顺手捡的是普通散落物、且当前仍是真紫箱目标 →
            #   只清交接标记继续扫真箱，绝不把紫箱当成已开而结束/丢弃。
            if self._q_last_handed_side_item and self._is_map_chest_target():
                self._q_loot_handed = False
                self._q_last_handed_side_item = False
                self._q_target = None
                self._q_aimed_aligned = False
                self._q_fade_approach_active = False
                self._q_fade_approach_steps = 0
                self._q_steps = 0
                self.phase = Q_TRIGGER
                if self.log:
                    self.log("[GlobalRoute] Q 顺手捡散落物交接完成 → 继续扫真紫箱")
                return True, None
            # ★ 184617：Loot 回来后按背包价值增量确认紫箱已开（ctx 读不到再 perceive 兜底）。
            if not self._sync_chest_handoff_looted(
                    ctx, None, allow_perceive=False):
                self._sync_chest_handoff_looted(
                    ctx, percept, allow_perceive=True)
            self._q_done = True
            # ★ 2026-12-01 lead（210342 问题② · D006）：交接不立刻 looted=True。
            #   q_loot_mark_looted_enabled=False → looted=None（不记 visited_chests，留给
            #   Loot 开箱链/巡检重检）；True=旧行为 looted=True。
            self._complete_target(
                now, looted=(True if self.q_loot_mark_looted_enabled else None))
            return True, None

        if self.phase == Q_START:
            try:
                setattr(ctx, "q_loot_badge", None)
            except Exception:                    # noqa: BLE001
                pass
            self._q_begin(now)
            self.phase = Q_TRIGGER

        if self.phase == Q_TRIGGER:
            if self.q_scan_check_sniff and self._sniff_active(ctx):
                # ★ 2026-11-29 真机：开局按 1 时本局槽 1/2 可能是嗅盒、武器在槽 4；
                #   直接跳过会把整房 Q 扫描废掉。先点一次已知武器槽顶掉嗅盒 buff，
                #   重抓一帧后下一拍再复查（只尝试一次）。D006 回退：开关 False。
                ws = self._weapon_slot or getattr(ctx, "weapon_slot", None)
                if (self.q_unarm_sniff_via_weapon
                        and not self._q_sniff_unarm_tried
                        and str(ws) in ("1", "2", "3", "4")):
                    self._q_sniff_unarm_tried = True
                    act(ctx, "全局路线：Q 前切武器关嗅盒(按%s)" % ws,
                        ready.get("weapon_default", False),
                        ctx.inp.key_tap, str(ws))
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                    return True, None
                if self.log:
                    self.log("[GlobalRoute] 嗅盒启用 → Q 无效，跳过本房扫描")
                self._q_done = True
                self._complete_target(now)
                return True, None
            if self._q_last_scan and (now - self._q_last_scan) < self.q_scan_cd_sec:
                return True, None
            ok = act(ctx, "全局路线：Q 扫描", ready.get("q_scan", False),
                     ctx.inp.key_tap, "q")
            self._q_last_scan = now
            self._q_wait_need = self.q_scan_settle_sec
            if ok:
                # 高亮刷新计时：只有真的按出去才算（被闸门拦下时不算）。
                self._q_key_at = now
            self.phase = Q_WAIT
            return True, None

        if self.phase == Q_WAIT:
            if (now - self._q_last_scan) < self._q_wait_need:
                return True, None
            # ★ 2026-11-28 真机缺陷 2：Q_AIM 转向 / Q_APPROACH 走位后必须先重抓
            #   一帧再读，否则相邻两拍读到同一张图（dx 178→176 / -159→-159），
            #   Q_AIM 等于空转、永远对不上箱。兼容 mock：无 grab 时静默跳过。
            try:
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()
            except Exception:                    # noqa: BLE001
                pass
            # ★ 2026-11-29 真机缺陷（225453.log 22:58:51–54）：Q_WAIT/Q_AIM 期间已有清晰 F 徽章
            #   时立即交 Loot，不再强转视角让手里法杖遮挡徽章（D006：q_badge_early_loot=False 回退）。
            if (self.q_badge_early_loot
                    or (self._q_target is not None and self._q_steps > 0)):
                # ★ 2026-12-04 150928（D006）：追 map_chest_* 紫箱、画面只见 pri==2
                #   普通木箱时，F 徽章是木箱自身弹的——跳过早交，转身继续扫真紫箱。
                if self._q_early_badge_container_only(ctx, percept):
                    self._q_target = None
                    self._q_aimed_aligned = False
                    self._q_fade_approach_active = False
                    self._q_fade_approach_steps = 0
                    self._q_reacquire_used = 0
                    self.phase = Q_SWEEP
                    if self.log:
                        self.log("[GlobalRoute] Q 早交徽章只见普通容器未见紫箱"
                                 " → 跳过早交转身扫视")
                    return True, None
                handed = self._try_handoff_q_badge(ctx)
                if handed is not None:
                    return handed
            res = self._q_read(ctx, percept)
            # ★ 2026-12-03（D006）：可拾取面板开着且当前追的是散落物 → 先交 Loot
            #   顺手捡，回来继续扫真箱。
            if res.get("pickup_panel") and self._is_q_side_item():
                handed = self._try_handoff_q_badge(ctx, pickup_panel=True)
                if handed is not None:
                    return handed
            target = res.get("best_target")
            # ★ 2026-11-25 真机：QScan 把“沙漏/深索”等 generic item 当 best_target，
            #   路线花 20s 对准却永远等不到 F 徽章 → 单房预算被耗尽、0 拾取。
            #   ★ 2026-12-03（D006）：priority<=1 仅在读到明确 value 且严格 > 阈值时
            #   「顺手捡」；best_target 不合格则从 targets 里找首个合格目标。
            if not self._q_target_allowed(target):
                target = next(
                    (t for t in (res.get("targets") or ())
                     if self._q_target_allowed(t)), None)
            if target is None:
                # ★ 2026-11-29 真机缺陷 2：Q 高亮在 3s 后消退，旧代码直接丢目标切
                #   Q_SWEEP（90° 转头看走）。若仍在追踪已锁目标，先原地保持朝向
                #   重按 Q 刷新标签（`_q_last_scan` 用上次真实按 Q 时间，避免再空等）。
                #   D006 回退：q_reacquire_max=0 = 直接切 Q_SWEEP（旧行为）。
                if (self._q_target is not None
                        and self._q_reacquire_used < self.q_reacquire_max):
                    self._q_reacquire_used += 1
                    if self._q_key_at > 0:
                        self._q_last_scan = self._q_key_at
                    else:
                        self._q_last_scan = 0.0
                    self.phase = Q_TRIGGER
                    self._save_live_snap(ctx, "q_reacquire", now, force=True)
                    if self.log:
                        self.log("[GlobalRoute] Q 高亮消退，保持朝向原地重按 Q"
                                 "（%d/%d，原目标=%s）"
                                 % (self._q_reacquire_used, self.q_reacquire_max,
                                    (self._q_target or {}).get("name", "?")))
                    return True, None
                # ★ 2026-12-06 b28 P0-2（D006 可回退）：q_reacquire 用尽后，若 Q_AIM
                #   已小幅对准高优目标（非散落物），高亮消退不丢目标、不切 Q_SWEEP，
                #   改切 Q_APPROACH 盲直行接近（最多 q_aligned_fade_max_steps 步）。
                if (self.q_aligned_approach_on_fade_enabled
                        and self._q_target is not None
                        and self._q_aimed_aligned
                        and not self._is_q_side_item()
                        and self.q_aligned_fade_max_steps > 0
                        and self._q_fade_approach_steps
                        < self.q_aligned_fade_max_steps):
                    self._q_fade_approach_active = True
                    self.phase = Q_APPROACH
                    if self.log:
                        self.log("[GlobalRoute] Q 目标 %s 已对准但高亮消退"
                                 " → 直行逼近（%d/%d）"
                                 % ((self._q_target or {}).get("name", "?"),
                                    self._q_fade_approach_steps + 1,
                                    self.q_aligned_fade_max_steps))
                    return True, None
                self._q_target = None
                self._q_aimed_aligned = False
                self._q_fade_approach_active = False
                self._q_fade_approach_steps = 0
                self._q_reacquire_used = 0
                self.phase = Q_SWEEP
                # ★ bug② Q 段首次空读强制抓帧 q_empty（补「错误站位/遮挡」视觉证据）。
                #   D006 回退：q_empty_snap_enabled=False = 不抓。
                if self.q_empty_snap_enabled and not self._q_empty_snapped:
                    self._q_empty_snapped = True
                    self._save_live_snap(ctx, "q_empty", now, force=True)
                return True, None
            self._q_reacquire_used = 0
            self._q_target = target
            # ★ 2026-12-06 b28 P0-2：锁定新目标后复位「消退直行」运行态。
            self._q_fade_approach_active = False
            self._q_fade_approach_steps = 0
            self.phase = Q_AIM
            self._save_live_snap(ctx, "q_target_lock", now, force=True)
            return True, None

        if self.phase == Q_AIM:
            if self.q_badge_early_loot:
                handed = self._try_handoff_q_badge(ctx)
                if handed is not None:
                    return handed
            target = self._q_target or {}
            dx = int(target.get("dx_px") or 0)
            # ★ 2026-12-06 b28 P0-2：已进死区（|dx|≤q_align_dead_px）即记「已正对」；
            #   小幅转向成功且残余 |dx|≤q_aligned_approach_dx_px 也记已正对；大偏角则清零防残留。
            if self._q_target is not None and not self._is_q_side_item():
                if abs(dx) <= self.q_align_dead_px:
                    self._q_aimed_aligned = True
                    self._q_fade_approach_active = False
                elif abs(dx) > self.q_aligned_approach_dx_px:
                    self._q_aimed_aligned = False
            if abs(dx) <= self.q_align_dead_px:
                # ★ 2026-12-03 175228 第二批：水平已对准 → 先做纵向俯仰居中再逼近。
                #   俯仰只绕 y 轴、不改水平朝向，故**不**调 mark_camera_turned。
                #   D006 回退：q_pitch_aim_enabled=False / q_max_pitch_deg=0 直接进 Q_APPROACH。
                mot = _motion(ctx)
                dy = target.get("dy_px")
                if dy is None:
                    center = target.get("center")
                    dy = (int(center[1] - 540)
                          if center is not None and len(center) >= 2 else 0)
                dy = int(dy)
                if (self.q_pitch_aim_enabled and self.q_max_pitch_deg > 0
                        and self._q_pitch_aim_steps < self.q_pitch_aim_max_steps
                        and callable(getattr(mot, "pitch_deg", None))
                        and abs(dy) > self.q_pitch_dead_px):
                    pdeg = max(-self.q_max_pitch_deg,
                               min(self.q_max_pitch_deg,
                                   dy / max(1e-6, self.q_pitch_px_per_deg)))
                    ok = act(ctx, "全局路线：Q 俯仰对准 %s（dy=%+dpx / %+.1f°）"
                             % (target.get("name", "?"), dy, pdeg),
                             ready.get("motion", False), mot.pitch_deg, pdeg)
                    if ok:
                        self._q_pitch_aim_steps += 1
                        self.phase = Q_WAIT
                        self._q_last_scan = now
                        self._q_wait_need = self.q_aim_settle_sec
                        return True, None
                self._q_pitch_aim_steps = 0
                self.phase = Q_APPROACH
                return True, None
            deg = max(-self.q_max_turn_deg,
                      min(self.q_max_turn_deg, dx / max(1e-6, self.q_px_per_deg)))
            ok = act(ctx, "全局路线：Q 对准 %s（dx=%+dpx / %+.1f°）"
                     % (target.get("name", "?"), dx, deg),
                     ready.get("motion", False), _motion(ctx).turn_deg, deg)
            if ok:
                # ★ 缺陷 2/3：转向成功 → 作废旧 WASD 向量，并按 q_aim_settle_sec
                #   等新画面（不再白等旧 q_scan_settle_sec=0.65s）。
                self.mark_camera_turned("q_aim")
                # ★ 2026-12-06 b28 P0-2：小幅对准成功（残余 |dx|≤120px）→ 记已正对。
                if (self._q_target is not None and not self._is_q_side_item()
                        and abs(dx) <= self.q_aligned_approach_dx_px):
                    self._q_aimed_aligned = True
                self.phase = Q_WAIT
                self._q_last_scan = now
                self._q_wait_need = self.q_aim_settle_sec
            return True, None

        if self.phase == Q_APPROACH:
            # ★ 2026-12-06 b28 P0-2（D006 可回退）：Q 已对准后高亮消退的盲直行分支。
            #   每拍先抓新帧再查 F 徽章（首步沿用 Q_WAIT 当拍已抓帧）；出现徽章立即
            #   移交 Loot；满 q_aligned_fade_max_steps 仍无徽章则有界退回 Q_SWEEP。
            if self._q_fade_approach_active:
                if self._q_fade_approach_steps > 0:
                    try:
                        grab = getattr(ctx, "grab", None)
                        if callable(grab):
                            grab()
                    except Exception:                # noqa: BLE001
                        pass
                handed = self._try_handoff_q_badge(ctx)
                if handed is not None:
                    self._q_fade_approach_active = False
                    self._q_aimed_aligned = False
                    return handed
                if self._q_fade_approach_steps >= self.q_aligned_fade_max_steps:
                    if self.log:
                        self.log("[GlobalRoute] Q 对准后高亮消退直行 %d 步"
                                 "仍无徽章 → 转 Q_SWEEP"
                                 % self._q_fade_approach_steps)
                    self._q_fade_approach_active = False
                    self._q_aimed_aligned = False
                    self._q_fade_approach_steps = 0
                    self._q_target = None
                    self._q_reacquire_used = 0
                    self.phase = Q_SWEEP
                    return True, None
                ok = act(ctx, "全局路线：Q 消退直行接近 %d/%d"
                         % (self._q_fade_approach_steps + 1,
                            self.q_aligned_fade_max_steps),
                         ready.get("motion", False), _hold_keys,
                         ctx, ["w"], self.q_approach_sec)
                if ok:
                    self._q_fade_approach_steps += 1
                    self._q_steps += 1
                # 保持 Q_APPROACH：下一拍直接抓新帧检徽章，不回 Q_WAIT 浪费 OCR。
                self.phase = Q_APPROACH
                return True, None
            handed = self._try_handoff_q_badge(ctx)
            if handed is not None:
                return handed
            is_side_item = self._is_q_side_item()
            max_steps = (self.q_side_item_approach_max_steps
                         if is_side_item else self.q_approach_max_steps)
            if self._q_steps >= max_steps:
                if is_side_item:
                    # ★ 2026-12-03（D006）：散落物步数上限仍无徽章/面板 → 放弃防隔墙死磕。
                    self._q_side_items_taken += 1
                    self._q_target = None
                    self._q_steps = 0
                    self.phase = Q_SWEEP
                    if self.log:
                        self.log("[GlobalRoute] Q 散落物接近 %d 步仍无徽章/面板 → 放弃"
                                 "（本房 %d/%d）"
                                 % (max_steps, self._q_side_items_taken,
                                    self.q_side_item_max_per_room))
                else:
                    self.phase = Q_TRIGGER
                return True, None
            self._q_steps += 1
            ok = act(ctx, "全局路线：Q 目标接近 step %d/%d"
                % (self._q_steps, max_steps),
                ready.get("motion", False), _hold_keys, ctx, ["w"], self.q_approach_sec)
            if not ok:
                self._q_steps -= 1
                return True, None
            # ★ 2026-11-28 真机缺陷 2：Q 高亮会过期。推进期间距上次按 Q 超过
            #   q_refresh_sec 就先回 Q_TRIGGER 重按一次，否则走两步后徽章消失、
            #   Q_APPROACH 永远等不到 F（D006 回退：q_refresh_sec=0 关闭）。
            # ★ 2026-11-29 真机缺陷 2：刚按完这步 q_approach_sec（默认 0.80s）也要计入
            #   真实时间，否则 3s 刷新阈值会被系统性地低估 0.8s。
            if (self.q_refresh_sec > 0 and self._q_key_at > 0
                    and (now + self.q_approach_sec - self._q_key_at)
                    >= self.q_refresh_sec):
                self.phase = Q_TRIGGER
                return True, None
            self.phase = Q_WAIT
            self._q_last_scan = now
            self._q_wait_need = self.q_aim_settle_sec
            return True, None

        if self.phase == Q_SWEEP:
            # ★ 2026-12-03 175228 第二批（D006 可回退）：Q 空扫俯仰补扫。
            #   关键兼容性：旧 FakeMotion 没有 pitch_deg ⇒ can_pitch=False，
            #   所有旧 Q_SWEEP 单测行为 100% 不变。
            mot = _motion(ctx)
            can_pitch = bool(
                self.q_sweep_pitch_enabled
                and callable(getattr(mot, "pitch_deg", None))
                and (self.q_sweep_pitch_down_deg > 0
                     or self.q_sweep_pitch_up_deg > 0))
            # (A) 首次空扫（还没水平转）→ 原地上下括扫，补扫地面/高处。
            if self._q_views == 0 and can_pitch and self._q_pitch_stage < 3:
                if (self._q_pitch_stage == 0
                        and self.q_sweep_pitch_down_deg > 0):
                    delta = self.q_sweep_pitch_down_deg \
                        - self._q_pitch_offset_deg
                    ok = act(ctx, "全局路线：Q 俯仰下扫 %+.0f°" % delta,
                             ready.get("motion", False), mot.pitch_deg, delta)
                    if ok:
                        self._q_pitch_offset_deg += delta
                    self._q_pitch_stage = 1
                    self.phase = Q_TRIGGER
                    self._q_last_scan = 0.0
                    return True, None
                if (self._q_pitch_stage in (0, 1)
                        and self.q_sweep_pitch_up_deg > 0):
                    delta = -self.q_sweep_pitch_up_deg \
                        - self._q_pitch_offset_deg
                    ok = act(ctx, "全局路线：Q 俯仰上扫 %+.0f°" % delta,
                             ready.get("motion", False), mot.pitch_deg, delta)
                    if ok:
                        self._q_pitch_offset_deg += delta
                    self._q_pitch_stage = 2
                    self.phase = Q_TRIGGER
                    self._q_last_scan = 0.0
                    return True, None
                # 上下扫完回正 → 本拍继续走正常水平转向（不重扫刚扫过的 0° 朝向）。
                self._q_restore_pitch(ctx, act, ready)
                self._q_pitch_stage = 3
            if self._q_views >= self.q_sweep_views:
                # ★ 2026-12-03 175228 第二批：水平一圈仍空 → 低头再复扫一圈（仅一次）。
                if (can_pitch and not self._q_pitch_pass_done
                        and self.q_sweep_pitch_down_deg > 0):
                    self._q_pitch_pass_done = True
                    delta = self.q_sweep_pitch_down_deg \
                        - self._q_pitch_offset_deg
                    ok = act(ctx, "全局路线：Q 水平空扫→低头复扫 %+.0f°" % delta,
                             ready.get("motion", False), mot.pitch_deg, delta)
                    if ok:
                        self._q_pitch_offset_deg += delta
                    self._q_views = 0
                    self._q_pitch_stage = 3
                    self.phase = Q_TRIGGER
                    self._q_last_scan = 0.0
                    return True, None
                # 空扫离场前回正，保证净漂移为零。
                self._q_restore_pitch(ctx, act, ready)
                self._q_done = True
                # ★ bug② 扫视耗尽未交 Loot → 传 looted=False 触发未开箱有界重试（不记visited）。
                self._complete_target(
                    now, looted=(True if self._q_loot_handed else False))
                return True, None
            # ★ 2026-11-28 真机缺陷 2：旧的交替摇头 `+90/-90/+90/-90` 只覆盖左右
            #   各 90°，完全没扫左侧与背后的 180°。默认改成始终同向连转，4 段
            #   正好覆盖真 360°（D006 回退：q_sweep_unidirectional=False 恢复交替）。
            if self.q_sweep_unidirectional:
                direction = 1.0
            else:
                direction = 1.0 if (self._q_views % 2 == 0) else -1.0
            self._q_views += 1
            act(ctx, "全局路线：房内扫视 %d/%d %.0f°"
                % (self._q_views, self.q_sweep_views, self.q_sweep_deg),
                ready.get("motion", False), _motion(ctx).turn_deg,
                direction * self.q_sweep_deg)
            # ★ bug② 扫视退半步：每段转 yaw 同时后退一小段，破坏「贴脸/沙发遮挡」几何，
            #   让真箱标签落进 QScan ROI。D006 回退：q_sweep_step_back_enabled=False = 纯转。
            if self.q_sweep_step_back_enabled and self.q_sweep_backoff_sec > 0:
                act(ctx, "全局路线：扫视退半步 %.2fs" % self.q_sweep_backoff_sec,
                    ready.get("motion", False), _hold_keys,
                    ctx, ["s"], self.q_sweep_backoff_sec)
            # ★ 缺陷 3：扫视改变镜头朝向 → 作废旧 WASD 向量，下一次 set_goal 重标定。
            self.mark_camera_turned("q_sweep")
            self.phase = Q_TRIGGER
            self._q_last_scan = 0.0
            return True, None

        if self.phase == Q_LOOT:
            self._q_loot_handed = True
            # ★ 184617：早前分支漏记交接时补记（仅首次）。
            if self._chest_handoff_xy is None:
                self._record_chest_handoff(ctx)
            return True, None

        if self.phase == Q_DONE:
            self._complete_target(now)
            return True, None
        return True, None

    def _q_read(self, ctx, percept):
        try:
            if hasattr(self.q_reader, "read"):
                return self.q_reader.read(_ctx_frame(ctx),
                                          skip_vase=self.q_skip_vase) or {}
        except Exception as e:                       # noqa: BLE001
            if self.log:
                self.log("[GlobalRoute] QScan 读取异常：%r" % (e,))
        return {}

    def _sniff_active(self, ctx):
        try:
            if hasattr(self.q_reader, "is_sniff_active"):
                return bool(self.q_reader.is_sniff_active(_ctx_frame(ctx)))
        except Exception:
            pass
        return False

    @staticmethod
    def _badge(ctx):
        try:
            b = ctx.badge()
            if not (b and b.get("found") and b.get("center")):
                return None
            # ★ 2026-12-06 P0-1（D006 可回退）：假阳性/超时拉黑的箱子坐标在冷却期内
            #   不再交接给 Loot —— 否则 GlobalRoute 会 1s 后又把同一假阳性徽章送回去。
            #   只在箱子徽章上判（本函数就是箱子 F 徽章的唯一出口）。
            pol = getattr(ctx, "interact_policy", None)
            if (pol is not None
                    and callable(getattr(pol, "is_chest_blacklisted", None))
                    and pol.is_chest_blacklisted(b["center"])):
                return None
            return b
        except Exception:
            return None

    def _percept(self, ctx, percept):
        if percept is not None:
            return percept
        try:
            return ctx.perceive()
        except Exception:
            return None

    @staticmethod
    def _safe_get(obj, name, default=None):
        try:
            return getattr(obj, name, default)
        except Exception:
            return default


_CONTROLLER = None


def controller(cfg=None, log=None):
    global _CONTROLLER
    if _CONTROLLER is None:
        _CONTROLLER = GlobalRouteController(cfg=cfg, log=log)
    elif cfg is not None:
        _CONTROLLER.cfg.update(dict(cfg or {}))
    if log is not None:
        _CONTROLLER.log = log
    return _CONTROLLER


def reset():
    global _CONTROLLER
    if _CONTROLLER is not None:
        _CONTROLLER.reset()
