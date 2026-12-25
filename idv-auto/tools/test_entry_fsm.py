"""首入楼节点的 FSM 接线回归；仅 mocks，不连接模拟器或发送真实输入。"""
import inspect
import pathlib
import sys
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import cv2
import numpy as np
import config
from core import hud as hud_mod
from core.entry_node import EntryNode
from core.state import StateMachine
from tasks.states import EntryNodeState, EnterGate, Explore, LobbyWait, Loot, Prepare

# 旧 FSM 用例沿用「单帧 prep=False 即放行」口径（D006: n=1）；
# 三连闸专项用例在本地 patch `entry_prep_confirm_n=3` 覆盖。
# 先捕获生产 schema 默认值，供下方回归钉子断言（防被改回 1）。
_PROD_PREP_CONFIRM_N = int(dict(config.STOP_GATE).get("entry_prep_confirm_n", 1))
config.STOP_GATE = dict(config.STOP_GATE, entry_prep_confirm_n=1)


def context(**kwargs):
    ctx = SimpleNamespace(
        log=Mock(), inp=Mock(), motion=Mock(), stall=Mock(), quota=None,
        frame=object(), perceive=Mock(), record_intent=Mock(), strict=False,
        entry_node_requested=False, entry_node_pending=False, entry_node_done=False,
        entry_node_controller=None, gate_pending=False, loadout_armed=False,
        evacuating=False, evac_clicked_t=0.0,
        # 节点补完出口边后，确认相位会 `ctx.grab()` / 读 `ctx.cap.quarantined`，
        # 所以桩必须带上它们（缺了会 AttributeError，而不是"测试通过"）。
        grab=Mock(return_value=None),
        cap=SimpleNamespace(quarantined=False))
    for key, value in kwargs.items():
        setattr(ctx, key, value)
    return ctx


def controller(status="running", phase="walk"):
    return SimpleNamespace(
        phase=phase, begin=Mock(), abort=Mock(),
        tick=Mock(return_value=dict(status=status, waypoint=0, steps=0,
                                   reason="离线桩", entered=False)))


class EntryFsmTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(config, "ENTRY_NODE", {"enabled": True}))
        self.stack.enter_context(patch.object(config, "ENTER_GATE", {"enabled": False}))
        self.stack.enter_context(patch.object(config, "SNIFF", {"enabled": False}))
        self.clock = 100.0
        self.stack.enter_context(patch("tasks.states.time.time", side_effect=lambda: self.clock))

    def test_lobbywait_waits_for_fresh_confirmations_and_requests_first_entry(self):
        ctx = context()
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False, "raid": True}, ui_mode={"mode": "prepare"},
            radar_present=False, guides=[], arrow={"found": False},
            eye={"found": False}, nav_button={"found": False})
        state = LobbyWait()
        state.enter(ctx)
        self.clock += state.MIN_WAIT + 1
        self.assertIsNone(state.update(ctx))
        self.assertFalse(ctx.entry_node_requested)
        # 同一缓存窗口不算第二份门开证据。
        self.assertIsNone(state.update(ctx))
        self.assertFalse(ctx.entry_node_requested)
        self.clock += state.PREP_EVERY + 0.1
        self.assertEqual(state.update(ctx), "Explore")
        self.assertTrue(ctx.gate_pending)
        self.assertTrue(ctx.entry_node_requested)
        ctx.inp.key_tap.assert_not_called()
        ctx.motion.move.assert_not_called()

    def test_lobbywait_hands_off_to_gate_and_respects_entry_switch(self):
        ctx = context()
        with patch.object(config, "ENTER_GATE", {"enabled": True}):
            self.assertEqual(LobbyWait()._release(ctx), "EnterGate")
            self.assertTrue(ctx.entry_node_requested)
        with patch.object(config, "ENTRY_NODE", {"enabled": False}):
            self.assertEqual(LobbyWait()._release(ctx), "Explore")
            self.assertFalse(ctx.entry_node_requested)

    def test_explore_routes_before_perception_or_blind_movement(self):
        ctx = context(entry_node_requested=True)
        ctx.perceive.side_effect = AssertionError("首入节点分支不应先跑盲探索感知")
        ctrl = controller()
        factory = self.stack.enter_context(patch("core.entry_node.EntryNode", return_value=ctrl))
        machine = StateMachine(ctx, "Explore")
        machine.register(Explore()).register(EntryNodeState())
        self.assertEqual(machine.run_once(), "EntryNode")
        factory.assert_called_once_with(log=ctx.log)
        # begin 现在带 waypoint 关键字（现场续测已确认航段用），断言跟随真实签名。
        self.assertEqual(ctrl.begin.call_count, 1)
        self.assertIs(ctrl.begin.call_args.args[0] if ctrl.begin.call_args.args else None, ctx)
        self.assertEqual(ctrl.begin.call_args.kwargs.get("waypoint", 0),
                         getattr(ctx, "entry_start_waypoint", 0))
        ctx.perceive.assert_not_called()
        # ⚠️ 2026-09-30：这里原来断言 `key_tap` **零调用** —— 那条断言把"切武器没跑"
        #    这个 bug 当成了正确行为（正是它让事故溜过全绿回归）。
        #    现在：切武器**必须**发（且只能是配置槽位），且仍不许有任何移动/转向。
        #    ★ 2026-11-24：用户真机纠正 PC 是**点一次鼠标右键**进入奔跑态；
        #      仍是一局一次，且不再发 shift（IPC 无右键时才回退 shift）。
        #    ★ 2026-10-21：槽位从 config 取（用户拍板武器放 1 号位），不再硬编码 "4"。
        _slot = str(config.WEAPON_ON_ENTRY["slot"])
        _taps = [c.args[0] for c in ctx.inp.key_tap.call_args_list]
        self.assertEqual(_taps[0], _slot)
        self.assertEqual(_taps.count(_slot), 1)
        self.assertNotIn("shift", _taps)
        ctx.inp.right_click.assert_called_once()
        _xy = config.RUN_ON_ENTRY.get("right_click_xy", (960, 540))
        self.assertEqual(ctx.inp.right_click.call_args.args[:2], tuple(_xy))
        self.assertEqual(ctx.inp.right_click.call_args.kwargs.get("hold_ms"),
                         config.RUN_ON_ENTRY.get("right_click_hold_ms", 70))
        ctx.motion.move.assert_not_called()

    def test_prepare_clears_previous_round_flags_and_controller(self):
        old = controller(status="interaction_complete", phase="await_confirmation")
        ctx = context(entry_node_requested=True, entry_node_pending=True,
                      entry_node_done=True, entry_node_controller=old,
                      loadout_armed=True, evacuating=True, evac_clicked_t=12.0,
                      entry_node_result={"status": "interaction_complete"},
                      entry_node_phase="await_confirmation", entry_node_at_gate=True,
                      entry_node_interaction_complete=True)
        Prepare().enter(ctx)
        self.assertFalse(ctx.entry_node_requested)
        self.assertFalse(ctx.entry_node_pending)
        self.assertFalse(ctx.entry_node_done)
        self.assertIsNone(ctx.entry_node_controller)
        self.assertIsNone(ctx.entry_node_result)
        self.assertEqual(ctx.entry_node_phase, "idle")
        self.assertFalse(ctx.entry_node_at_gate)
        self.assertFalse(ctx.entry_node_interaction_complete)
        self.assertFalse(ctx.loadout_armed)
        self.assertFalse(ctx.evacuating)
        self.assertEqual(ctx.evac_clicked_t, 0.0)
        ctx.stall.reset.assert_called_once()
        old.begin.assert_not_called()

    def test_controller_is_reused_across_state_instances_without_restart(self):
        ctx = context(entry_node_requested=True)
        ctrl = controller()
        factory = self.stack.enter_context(patch("core.entry_node.EntryNode", return_value=ctrl))
        first = EntryNodeState()
        first.enter(ctx)
        first.update(ctx)
        ctrl.phase = "await_confirmation"
        second = EntryNodeState()
        second.enter(ctx)
        self.assertIs(first.controller, second.controller)
        self.assertIs(ctx.entry_node_controller, ctrl)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(ctrl.begin.call_count, 1)
        second.exit(ctx)
        ctrl.abort.assert_not_called()

    def test_prepare_allows_new_controller_only_for_new_round(self):
        old, fresh = controller(), controller()
        ctx = context(entry_node_controller=old, entry_node_done=True,
                      entry_node_requested=True)
        Prepare().enter(ctx)
        ctx.entry_node_requested = True
        factory = self.stack.enter_context(patch("core.entry_node.EntryNode", return_value=fresh))
        state = EntryNodeState()
        state.enter(ctx)
        factory.assert_called_once()
        # 同 test_explore_routes_...：begin 带 waypoint 关键字，断言跟随真实签名。
        self.assertEqual(fresh.begin.call_count, 1)
        old.begin.assert_not_called()
        self.assertIs(ctx.entry_node_controller, fresh)

    def test_gate_progress_never_fakes_entry_and_failure_returns_to_explore(self):
        """★★ 契约（2026-09-30 修正）：**门走完 ≠ 进楼**，且**失败必须能走出去**。

        ⚠️ 本测试原名 `..._never_resume_blind_explore`，断言的是"门完成后
        **永远**停在 EntryNode" —— 那条断言把**产出归零的死锁当成了正确行为**。
        正确的契约是两条（缺一不可）：
          ① **不伪报**：门进度完成（`await_confirmation`）**不许**直接置
             `entry_node_done=True`，也不许在确认成立前放行 —— 必须真去开图确认
             "已经不是室外那张图"；
          ② **不滞留**：`failed` 不许永久停在节点（否则 Explore/撤离链不可达）。
        本测试两条都断言。离线桩下确认**必然不成立**（没有真帧），
        所以最终结论就是"不置位 + 交还 Explore" —— 这正是"不伪报"的体现。
        """
        # ① at_gate / door：节点还在走 → 停在 EntryNode，且一步都不许发
        for status, phase in (("at_gate", "door"),):
            with self.subTest(status=status):
                ctrl = controller(status, phase)
                ctx = context(entry_node_controller=ctrl, entry_node_requested=True,
                              entry_node_pending=True)
                machine = StateMachine(ctx, "EntryNode")
                machine.register(EntryNodeState()).register(Explore())
                for _ in range(3):
                    self.assertEqual(machine.run_once(), "EntryNode")
                self.assertFalse(ctx.entry_node_done)
                self.assertTrue(ctx.entry_node_requested)
                ctx.perceive.assert_not_called()
                ctx.inp.key_tap.assert_not_called()
                ctx.motion.move.assert_not_called()

        # ② interaction_complete：**不伪报** —— 真去确认，确认不成立就交还 Explore
        ctx = context(entry_node_controller=controller("interaction_complete",
                                                       "await_confirmation"),
                      entry_node_requested=True, entry_node_pending=True)
        ctx.cap = SimpleNamespace(quarantined=False)
        ctx.entry_node_interaction_complete = True
        ctx.grab = Mock()
        machine = StateMachine(ctx, "EntryNode")
        machine.register(EntryNodeState()).register(Explore())
        # ⚠️ 拍数要够：一轮确认相位上限 `MAX_VERIFY_TICKS`，失败后还要重试
        #    `MAX_FAIL` 次才交还 ⇒ 少跑一拍就会误报"走不出去"（本班踩过）。
        budget = EntryNodeState.MAX_VERIFY_TICKS * (EntryNodeState.MAX_FAIL + 1) + 4
        seen = [machine.run_once() for _ in range(budget)]
        self.assertFalse(ctx.entry_node_done, "离线桩下绝不许伪报进楼")
        self.assertIn("Explore", seen, "确认不成立后必须能交还 Explore：%s" % seen)
        # ⚠️ 断言要精确：确认相位**必须**开图/关图，所以 `key_tap('g')` 是**允许**的；
        #    b56 起门开后允许一次向**正前方**迈进（`move(forward=1)`），但**不许转向/拖拽**。
        moves = [c for c in ctx.motion.move.call_args_list]
        self.assertLessEqual(len(moves), 1, "进楼确认只允许一次迈进：%s" % moves)
        self.assertTrue(all(c.kwargs.get("forward") == 1 for c in moves),
                        "只许正向迈进，实测 %s" % moves)
        keys = [c.args[0] for c in ctx.inp.key_tap.call_args_list]
        self.assertTrue(all(k in ("g", "esc") for k in keys),
                        "确认相位只许发开图/关图键，实测 %s" % keys)

        # ③ failed：**不滞留** —— 有界重试后必须交还 Explore
        ctx2 = context(entry_node_controller=controller("failed", "failed"),
                       entry_node_requested=True, entry_node_pending=True)
        ctx2.cap = SimpleNamespace(quarantined=False)
        ctx2.grab = Mock()
        machine2 = StateMachine(ctx2, "EntryNode")
        machine2.register(EntryNodeState()).register(Explore())
        seen2 = [machine2.run_once() for _ in range(EntryNodeState.MAX_FAIL + 4)]
        self.assertIn("Explore", seen2, "节点失败后必须能交还 Explore：%s" % seen2)
        self.assertFalse(ctx2.entry_node_done)

    def test_entry_node_gate_visual_fail_fast_handoff_and_d006(self):
        """b58：门口视觉贴门无进展 → 第一次失败就交还 Explore，不再重置追点3。"""
        why = ("节点失败：视觉已贴门（棕色面积 49% ≥ 45%）但补按与逼近后"
               "仍缺进楼证据；禁止伪报进楼")
        with patch.dict(config.ENTRY_NODE, {"gate_visual_fail_fast_handoff": True}):
            ctrl = controller("failed", "failed")
            ctrl.result = {"status": "failed", "phase": "failed", "reason": why[5:]}
            ctx = context(entry_node_controller=ctrl, entry_node_requested=True,
                          entry_node_pending=True)
            state = EntryNodeState()
            state.enter(ctx)
            self.assertEqual(state.update(ctx), "Explore")
            ctrl.begin.assert_not_called()
            self.assertFalse(ctx.entry_node_requested)
            self.assertFalse(ctx.entry_node_pending)
            self.assertFalse(ctx.entry_node_done)
            self.assertEqual(state._fails, EntryNodeState.MAX_FAIL)
        # D006：关掉开关 → 仍走原「节点内重试一次」路径（不立即交还）。
        with patch.dict(config.ENTRY_NODE, {"gate_visual_fail_fast_handoff": False}):
            ctrl2 = controller("failed", "failed")
            ctrl2.result = {"status": "failed", "phase": "failed", "reason": why[5:]}
            ctx2 = context(entry_node_controller=ctrl2, entry_node_requested=True,
                           entry_node_pending=True)
            state2 = EntryNodeState()
            state2.enter(ctx2)
            self.assertIsNone(state2.update(ctx2))
            ctrl2.begin.assert_called_once()
            self.assertEqual(state2._fails, 1)

    def test_independent_entry_confirmation_releases_request_and_resumes_explore(self):
        ctrl = controller(status="interaction_complete", phase="await_confirmation")
        ctx = context(entry_node_controller=ctrl, entry_node_requested=True,
                      entry_node_pending=True, entry_node_done=True)
        state = EntryNodeState()
        state.enter(ctx)
        self.assertEqual(state.update(ctx), "Explore")
        self.assertFalse(ctx.entry_node_requested)
        self.assertFalse(ctx.entry_node_pending)
        ctrl.tick.assert_not_called()
        state.exit(ctx)
        ctrl.abort.assert_not_called()
        ctx.motion.stop.assert_called_once()

    def test_leaving_running_node_aborts_and_stops_motion(self):
        ctrl = controller()
        ctx = context(entry_node_controller=ctrl)
        state = EntryNodeState()
        state.enter(ctx)
        state.exit(ctx)
        ctrl.abort.assert_called_once_with(ctx, state.act, "状态机离开首入楼节点")
        ctx.motion.stop.assert_called_once()

    def test_real_door_progress_completion_is_not_entry_confirmation(self):
        ctx = context(entry_node_requested=True)
        map_reader = Mock()
        map_reader.is_open.return_value = False
        door_reader = Mock()
        door_reader.read.side_effect = [
            {"present": True, "kind": "gate", "active": True},
            {"present": False}, {"present": False},
        ]
        ctrl = EntryNode(cfg={"enabled": True, "max_sec": 120, "door_gone_need": 2,
                              "door_wait_sec": 10},
                         map_reader=map_reader, landmark_reader=Mock(),
                         door_reader=door_reader, log=ctx.log)
        with patch.object(ctrl.walker, "_release", return_value=[]):
            ctrl.begin(ctx)
        ctrl.phase = "door"
        import time
        ctrl._door_t0 = time.monotonic()
        ctx.entry_node_controller = ctrl
        state = EntryNodeState()
        state.enter(ctx)
        for _ in range(3):
            self.assertIsNone(state.update(ctx))
        self.assertEqual(ctrl.phase, "await_confirmation")
        self.assertEqual(ctx.entry_node_result["status"], "interaction_complete")
        self.assertFalse(ctx.entry_node_result["entered"])
        self.assertTrue(ctx.entry_node_interaction_complete)
        self.assertFalse(ctx.entry_node_done)
        # ⚠️⚠️ 2026-09-30：这里原来断言 `assertIsNone(state.update(ctx))`（永远停留）。
        #    那条断言**把死锁当成了正确行为**，是死锁溜过 899/899 全绿的直接原因。
        #    真相（`logs/_mapref/verify_entry_exit.py` 可执行实验）：
        #    `ctx.entry_node_done` 当时**全项目无人写 True**（EntryVerifier 是孤儿、
        #    自称不写它），而本状态的唯一出边就是"下一拍 done 为真"
        #    ⇒ 门一完成就**永久停在 EntryNode**，Explore/撤离链不可达、产出归零。
        #    ✅ 已补完（同日）：门完成后进入**进楼确认相位**，由它写 `entry_node_done`。
        #    在离线桩下（`ctx.frame` 是 Mock、开图必然失败）确认相位会走**有界重试 →
        #    交还 Explore**，所以这里断言的正是"**不再永久停留**"。
        # 同样要给足拍数（一轮确认 + MAX_FAIL 次重试）
        outs = [state.update(ctx) for _ in range(
            EntryNodeState.MAX_VERIFY_TICKS * (EntryNodeState.MAX_FAIL + 1) + 4)]
        self.assertEqual(outs[-1], "Explore",
                         "门完成后必须能走出去（失败出边）；轨迹 %s" % outs)
        self.assertFalse(ctx.entry_node_done)
        # b56：门开后先迈进屋内一次（正向），但不许转向/乱走
        moves = [c for c in ctx.motion.move.call_args_list]
        self.assertLessEqual(len(moves), 1, "进楼确认只允许一次迈进：%s" % moves)
        self.assertTrue(all(c.kwargs.get("forward") == 1 for c in moves),
                        "只许正向迈进，实测 %s" % moves)
        keys = [c.args[0] for c in ctx.inp.key_tap.call_args_list]
        self.assertTrue(all(k in ("g", "esc") for k in keys),
                        "确认相位只许发开图/关图键，实测 %s" % keys)

    def test_entry_node_verifies_and_completes(self):
        """补完回归：门完成后 **进楼确认成立** → 写 `entry_node_done=True` → 回 Explore。

        这是本班死锁**唯一**的有效回归形态（静态审计抓不住"条件永不满足"）。
        用桩把确认相位的三步（开图 → 读两帧 → 关图复读）喂完，断言：
          · 确认**成立前** `entry_node_done` 始终 False（不伪报）；
          · 成立时**真的**置 True 并回 Explore。
        """
        ctx = context(entry_node_requested=True, entry_node_pending=True)
        ctx.cap = SimpleNamespace(quarantined=False)
        ctx.entry_node_interaction_complete = True
        ctrl = controller(status="interaction_complete", phase="await_confirmation")
        ctx.entry_node_controller = ctrl
        state = EntryNodeState()
        state.controller = ctrl
        state._last_result = None
        state._verifier = None
        state._verify_stage = "open"
        state._verify_ticks = 0
        state._fails = 0
        # 桩：确认器第 1 次 tick 给 await_close，第 2 次（关图后复读）给 complete
        verify = Mock()
        verify.begin = Mock()
        verify.tick = Mock(side_effect=[
            dict(status="await_close", reason="两帧阳性，等关图"),
            dict(status="complete", reason="已确认地图关闭", entered=True),
        ])
        opened = {"n": 0}

        def _open(ctx_, act, log=None):
            opened["n"] += 1
            return True

        with patch("core.nav.open_map", side_effect=_open), \
                patch("core.nav.close_map", return_value=True), \
                patch("core.entry_verify.EntryVerifier", return_value=verify):
            # 开图 → 读第一帧（await_close）→ 关图 → 读第二帧（complete）→ 下一拍回 Explore
            # （b56：首拍先是迈进屋内 1 次，多给一拍）
            results = [state.update(ctx) for _ in range(5)]
        self.assertEqual(opened["n"], 1, "确认相位只开一次图（关过就不再开）")
        self.assertTrue(ctx.entry_node_done, "确认成立后必须置位")
        self.assertEqual(results[-1], "Explore")
        self.assertFalse(ctx.entry_node_requested)
        self.assertFalse(ctx.entry_node_pending)
        ctx.inp.key_tap.assert_not_called()
        ctx.inp.key_tap.assert_not_called()
        self.assertEqual(ctx.motion.move.call_count, 1)
        self.assertEqual(ctx.motion.move.call_args.kwargs.get("forward"), 1)
        ctx.motion.stop.assert_called()

    def test_align_waits_for_settle_before_next_turn(self):
        """★★★ 2026-09-30 真机（第 4 局）：**对准发完一条命令要等画面稳定**。

        事故（`logs/_f4.log` 21:23:45~56）：11.5 秒发 **32 条**转向命令，
        偏差在 **−85~−292px** 振荡、**从未进入 `align_dead_px=70`** → 兜底超时
        ⇒ **整局没走出准备房间**。
        根因（`logs/_mapref/diag_align_osc.py`）：相邻命令间隔里 **20 次是 0 秒**，
        而一次转向要阻塞 0.25s ⇒ 反馈读到**旧帧** ⇒ 命令基于过期偏差 ⇒ 振荡。
        受控 A/B（`logs/_mapref/exp_align_ab.py`，同一转偏起点）：
          连发 4 条 → 终点 −78px **未收敛**；等稳定 **2 条、0.59s 收敛**。

        本测试钉三件事：
          ① 发完一条命令后，**下一次读门之前**必须发生"等稳定"（有抓帧/轮询）；
          ② `align_settle_sec=0` ⇒ **完全不等**（恢复旧行为，D006）；
          ③ 等稳定**有界**（不会因为门一直不稳就死等）。
        """
        cfg = {"enabled": True, "align_dead_px": 70, "align_settle_sec": 0.45,
               "align_settle_tol": 4.0, "align_settle_poll": 0.01,
               "align_max_ticks": 40, "px_per_deg": 35.0}
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = context(gate_pending=True)
            ctx.perceive.return_value = SimpleNamespace(
                prep={"prep": False}, ui_mode={"mode": "prepare"})
            gate = EnterGate()
            gate.enter(ctx)
            # 门稳定地偏在准心左边 200px（需要转向），且**读数一直不变**（模拟已稳定）
            gate._rd = Mock()
            gate._rd.read.return_value = {"found": True, "area": 9000,
                                          "center": (gate._cx - 200, 540)}
            with patch("tasks.states.time.sleep") as slept:
                # ⚠️ 第 1 拍只从 SEEK 转到 ALIGN（读门、不发命令）——
                #    命令在**第 2 拍**才发（`_phase == ALIGN` 分支），别查早了。
                gate.update(ctx)          # SEEK → ALIGN
                gate.update(ctx)          # ALIGN：算 + 发命令
                self.assertTrue(gate._just_turned, "发完命令必须记下'刚转过'")
                gate.update(ctx)          # 应先等稳定再读
        self.assertGreater(slept.call_count, 0,
                           "发完转向后**必须等画面稳定**（一次都没等 = 修法没接上）")
        self.assertTrue(ctx.grab.called, "等稳定期间必须重新抓帧，否则读的还是旧帧")

    def test_align_settle_zero_restores_old_behaviour(self):
        """`align_settle_sec=0` ⇒ **一步都不等**（D006 灰度可回退）。"""
        cfg = {"enabled": True, "align_dead_px": 70, "align_settle_sec": 0.0,
               "align_max_ticks": 40, "px_per_deg": 35.0}
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = context(gate_pending=True)
            ctx.perceive.return_value = SimpleNamespace(
                prep={"prep": False}, ui_mode={"mode": "prepare"})
            gate = EnterGate()
            gate.enter(ctx)
            gate._rd = Mock()
            gate._rd.read.return_value = {"found": True, "area": 9000,
                                          "center": (gate._cx - 200, 540)}
            with patch("tasks.states.time.sleep") as slept:
                gate.update(ctx)          # SEEK → ALIGN
                gate.update(ctx)          # ALIGN：发命令
                gate.update(ctx)          # 本应等稳定（关掉后不该等）
        self.assertEqual(slept.call_count, 0, "关掉后不该有任何等待")

    def test_align_settle_is_bounded(self):
        """等稳定**必须有界**：门读数一直不稳（永远在动）也不能死等。"""
        cfg = {"enabled": True, "align_dead_px": 70, "align_settle_sec": 0.2,
               "align_settle_tol": 1.0, "align_settle_poll": 0.01,
               "align_max_ticks": 40, "px_per_deg": 35.0}
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = context(gate_pending=True)
            ctx.perceive.return_value = SimpleNamespace(
                prep={"prep": False}, ui_mode={"mode": "prepare"})
            gate = EnterGate()
            gate.enter(ctx)
            gate._rd = Mock()
            # 每次读数都大幅变化 ⇒ 永远"不稳定"
            seq = [970 + 137 * i for i in range(200)]
            gate._rd.read.side_effect = [
                {"found": True, "area": 9000, "center": (x, 540)} for x in seq]
            t = {"v": 0.0}

            def fake_monotonic():
                t["v"] += 0.03
                return t["v"]
            with patch("tasks.states.time.sleep"), \
                    patch("tasks.states.time.monotonic", side_effect=fake_monotonic):
                gate.update(ctx)          # SEEK → ALIGN
                gate.update(ctx)          # 发命令
                gate.update(ctx)          # 等稳定（应在 0.2s 内退出）
        # 退出后应继续推进（没死循环）；抓帧次数受"时长/轮询"限制
        self.assertLess(ctx.grab.call_count, 60,
                        "等稳定没有上界（抓帧 %d 次）" % ctx.grab.call_count)

    def test_turn_anchor_rotates_to_avoid_gesture_dedup(self):
        """★★★ 2026-09-30 真机"转向僵硬"的根因：**同一起点的重复 swipe 被游戏忽略**。

        实测（`logs/_mapref/exp_turn_dedup.py`，同一局同一场景）：
            命令 +6°（同锚点第 1 次）  → Δ = **-325**（动了）
            命令 +6°（同锚点紧接第 2 次） → Δ = **0**    ← **完全无效**
            命令 -6°（换方向）        → Δ = **+327**（又动了）
            命令 +6°（**等 1.5s** 仍同锚点） → Δ = **0**  ← 等也没用
            命令 +6°（**换锚点**）     → Δ = **+82**      ← **立刻恢复**
        ⇒ 不是时间问题、不是游戏限位，而是**同起点手势被去重**。
        为什么致命：`ALIGN` 的偏差**经常需要连续同向修正**（门一直在准心同一侧），
        第 2、3 条命令静默失效、偏差纹丝不动 ⇒ 真机表现就是"越转越僵、转到超时"。

        钉三件事：
          ① 连续两次转向必须用**不同锚点**（这就是修法本身）；
          ② 锚点偏移**有界**（不会把拖动挪出屏幕）；
          ③ `turn_anchor_jitter_px=0` ⇒ 永远用基准锚点（D006 灰度可回退）。
        """
        from core.motion import KeyMotion

        inp = Mock()
        inp.drag = Mock()

        class _MT:
            def __init__(self):
                self.calls = []

            def swipe(self, p1, p2, ms=0, steps=0):
                self.calls.append((tuple(p1), tuple(p2)))
                return True
        m = KeyMotion(inp, turn_anchor=(1400, 540), turn_anchor_jitter_px=60,
                      touch_cfg={"backend": "minitouch"})
        mt = _MT()
        m._mt = mt                     # 直接塞一个假 minitouch，绕开 ensure_started
        m.turn_deg(6.0)
        m.turn_deg(6.0)
        m.turn_deg(6.0)
        anchors = [c[0][0] for c in mt.calls]
        self.assertGreaterEqual(len(anchors), 3, mt.calls)
        self.assertGreater(len(set(anchors)), 1,
                           "连续转向必须换锚点，实际都用 %s" % anchors)
        # ② 有界：锚点仍应落在屏幕内且不过度偏离基准
        for a in anchors:
            self.assertTrue(0 < a < 1920, a)
            self.assertLessEqual(abs(a - 1400), 60 * 3, a)

        # ③ 关掉抖动 ⇒ 永远同锚点（旧行为）
        m0 = KeyMotion(inp, turn_anchor=(1400, 540), turn_anchor_jitter_px=0,
                       touch_cfg={"backend": "minitouch"})
        mt0 = _MT()
        m0._mt = mt0
        m0.turn_deg(6.0)
        m0.turn_deg(6.0)
        self.assertEqual({c[0][0] for c in mt0.calls}, {1400},
                         "关掉抖动后就该永远用基准锚点")

    def test_weapon_switch_precedes_any_turn_or_node_handoff(self):
        """★ 2026-09-30 真机事故回归：**切武器必须在"第一次转向"和"交节点"之前**。

        事故链条（详见 `tasks/states.py::_Base._arm_weapon`）：
          `Explore.update()` 开头就 `return "EntryNode"`，而切武器原先排在其后
          ⇒ **一次都没跑**（`ctx.inp.key_tap` 零调用）⇒ 角色握着**槽 1 嗅盒**出门
          ⇒ minitouch 短位移拖动被读成点击、无鼠标模式下点击=左键
          ⇒ 手持嗅盒时左键 = **嗅盒开关** ⇒ **烧掉一整盒 8000 墨迹的嗅盒**。

        本测试用**真实状态机**跑三个入口，断言每个入口都先发出 `key_tap(<武器槽>)`：
          ① `EnterGate`（正常路径：SEEK 第一拍就要转向扫视）；
          ② `Explore` 直接承接首入节点（`--from Explore` 那条路）。
        ⚠️ 断言的是"**顺序**"而不是"有没有发"—— 只测后者的话，
           把调用点挪回中后段（事故现场）依然会绿。
        ⚠️ 2026-10-21：槽位不再硬编码 "4"，一律从 `config.WEAPON_ON_ENTRY["slot"]`
           取（用户拍板武器放 1 号位）。
        """
        _slot = str(config.WEAPON_ON_ENTRY["slot"])
        # ① EnterGate：门开着、门不在视野 ⇒ 第一拍就会 `turn_deg`（转向扫视）
        # ⚠️ setUp 里把 `ENTER_GATE` 关掉了（别的用例需要），本用例要显式打开，
        #    否则 EnterGate 会在 `if not c.get("enabled")` 处直接交还 Explore。
        with patch.object(config, "ENTER_GATE", {"enabled": True}):
            ctx = context(gate_pending=True)
            ctx.perceive.return_value = SimpleNamespace(
                prep={"prep": False}, ui_mode={"mode": "prepare"})
            ctx.frame = None
            gate = EnterGate()
            gate.enter(ctx)
            with patch.object(gate, "_rd") as rd:
                rd.read.return_value = {"found": False, "area": 0, "center": (960, 540)}
                gate.update(ctx)
        keys = [c.args[0] for c in ctx.inp.key_tap.call_args_list]
        self.assertIn(_slot, keys, "EnterGate 必须先把手持切到武器，实发 %s" % keys)
        # 切武器排在**第一次转向之前**：转向走 motion，键盘 tap 必须先发生
        self.assertEqual(keys[0], _slot, "切武器必须是**第一个**按键动作，实发 %s" % keys)
        ctx.motion.turn_deg.assert_called()

        # ② Explore 直接承接首入节点（gate_pending 丢失 / --from Explore）
        ctx2 = context(entry_node_requested=True)
        ctrl = controller()
        with patch("core.entry_node.EntryNode", return_value=ctrl):
            machine = StateMachine(ctx2, "Explore")
            machine.register(Explore()).register(EntryNodeState())
            machine.run_once()
        keys2 = [c.args[0] for c in ctx2.inp.key_tap.call_args_list]
        self.assertIn(_slot, keys2, "交节点前必须先切武器，实发 %s" % keys2)
        ctx2.motion.move.assert_not_called()

    def test_weapon_switch_is_idempotent_per_round(self):
        """切武器**每局只做一次**，并由 `ctx.loadout_armed` 跨状态兜住。

        ⚠️ 这里刻意**直接测 `_arm_weapon`**（而不是驱动整个 `Explore.update`）：
          后者要喂满十几个感知字段，桩一改就红 —— 那测的是"桩搭得全不全"，
          不是"幂等性"。幂等性的真实语义就在这一个方法里。
        两层闩都要验：
          ① 同一实例连调 → 只发一次；
          ② **换一个新实例**（`Explore ⇄ FollowLine` 往返会重建实例、`enter` 复位）
             但 `ctx.loadout_armed` 已置位 → 仍然不发（这才是"一局一次"的关键）。
        """
        ctx = context()
        ctx.inp.key_tap = Mock()
        with patch.object(config, "WEAPON_ON_ENTRY", {"enabled": True, "slot": "4"}):
            first = Explore()
            first._weapon_armed = False
            for _ in range(3):
                first._arm_weapon(ctx)
            self.assertEqual([c.args[0] for c in ctx.inp.key_tap.call_args_list], ["4"])

            # ② 新实例（模拟 Explore↔FollowLine 往返）+ enter 复位实例闩
            second = Explore()
            second._weapon_armed = False        # enter() 会做这件事
            second._arm_weapon(ctx)
            self.assertEqual([c.args[0] for c in ctx.inp.key_tap.call_args_list], ["4"],
                             "ctx.loadout_armed 必须挡住重建后的第二次按键")

            # ③ 回大厅（Prepare）复位之后 → 新一局可以再按一次
            ctx.loadout_armed = False
            third = Explore()
            third._weapon_armed = False
            third._arm_weapon(ctx)
            self.assertEqual([c.args[0] for c in ctx.inp.key_tap.call_args_list],
                             ["4", "4"])

    def test_disabled_entry_node_never_hijacks_explore(self):
        """关闸回归（本班改动）：`ENTRY_NODE.enabled=False` → Explore 一步都不被截走。

        ⚠️ 断言的**是关闸语义**：即使 `entry_node_requested` 已被置 True
        （关闸前那种"已请求首入节点"的状态），Explore 也必须照常跑自己的感知，
        而不是把控制权交给 EntryNode。没有这条断言，关闸就可能被后人一改而
        静默失效（同 `[45]` 的教训）。

        断言方式：**在 `core.entry_node.EntryNode` 的构造处埋雷** ——
        一旦真被路由进 EntryNode，构造就会抛错，测试立刻红。
        同时把感知桩喂成「顶部读到准备」⇒ Explore 走 `_prep_hold` 短路
        （原地等倒计时、一步不动），既证明它真的跑了感知，也保证不发任何输入。
        """
        with patch.object(config, "ENTRY_NODE", {"enabled": False}):
            ctx = context(entry_node_requested=True, entry_node_pending=True)
            ctx.perceive.return_value = SimpleNamespace(
                prep={"prep": True, "cur": 0, "tot": 15000})
            ctx.stall = Mock()
            boom = AssertionError("关闸后 EntryNode 被构造了 —— Explore 被截走")
            self.stack.enter_context(
                patch("core.entry_node.EntryNode", side_effect=boom))
            machine = StateMachine(ctx, "Explore")
            machine.register(Explore()).register(EntryNodeState())
            for _ in range(3):
                machine.run_once()
            self.assertEqual(machine.current, "Explore")
            self.assertTrue(ctx.perceive.call_count > 0,
                            "关闸后 Explore 应照常跑感知")
            ctx.inp.key_tap.assert_not_called()
            ctx.motion.move.assert_not_called()


class MidTakeoverEntryRequestTests(unittest.TestCase):
    """★ 2026-10-03（用户："角色在室外晃悠好几圈"）：**中途接管也要进楼**。

    真因：`entry_node_requested` **只在 `LobbyWait._release()`（门开放行）置位**
    ⇒ **中途接管的局根本不经过它** ⇒ EntryNode 永不触发 ⇒ 角色一直在室外盲扫
    （`logs/_p16.stdout.log` 实锤：EntryNode 零动作、Explore 盲扫 8 分钟、Loot 0）。

    ⇒ 测的是纯函数 `request_entry_if_needed`（抽出来就是为了**可测**：
       `Explore.update` 依赖一串 ctx 属性，靠补桩测太脆）。
    ⚠️ **必须有界**：只在「本局从没跑过 EntryNode」时补一次 ⇒ 失败后不反复进节点
       （保持"不滞留"契约）。
    """

    def _ctx(self, **kw):
        import types
        c = types.SimpleNamespace(entry_node_done=False, entry_node_requested=False,
                                  entry_node_ever_run=False, entry_node_kick_needed=True)
        for k, v in kw.items():
            setattr(c, k, v)
        return c

    def test_mid_takeover_requests_entry(self):
        """★★ 中途接管（从没跑过 EntryNode）⇒ **必须请求进楼**。"""
        from tasks.states import request_entry_if_needed as f
        ctx = self._ctx()
        self.assertTrue(f(ctx, True), "中途接管必须补进楼请求（否则一直在室外晃）")
        self.assertTrue(ctx.entry_node_requested)

    def test_ever_run_does_not_request_again(self):
        """★★ 已经跑过 EntryNode ⇒ **不再补**（失败后不许反复进节点）。"""
        from tasks.states import request_entry_if_needed as f
        ctx = self._ctx(entry_node_ever_run=True)
        self.assertFalse(f(ctx, True), "跑过 EntryNode 后不该再补请求（不滞留契约）")
        self.assertFalse(ctx.entry_node_requested)

    def test_already_done_never_requests(self):
        """★ 已确认进楼 ⇒ 不该再请求（对照组）。"""
        from tasks.states import request_entry_if_needed as f
        ctx = self._ctx(entry_node_done=True)
        self.assertFalse(f(ctx, True))

    def test_already_requested_is_idempotent(self):
        """★ 已在请求中 ⇒ 不重复置位（幂等，返回 False）。"""
        from tasks.states import request_entry_if_needed as f
        ctx = self._ctx(entry_node_requested=True)
        self.assertFalse(f(ctx, True))
        self.assertTrue(ctx.entry_node_requested)

    def test_disabled_is_legacy(self):
        """★ D006 回退：`enabled=False` ⇒ 一个字节都不改（旧行为）。"""
        from tasks.states import request_entry_if_needed as f
        ctx = self._ctx()
        self.assertFalse(f(ctx, False))
        self.assertFalse(ctx.entry_node_requested)


class FixB8ArmRunCloseMapFirstTests(unittest.TestCase):
    """fix_b8：开局右键防吞 —— 地图真开着时先闭环关图再点右键（D006 可回退）。

    真机 journal_20261205_144828 14:49:51：`先开图确认是否出了准备房间`还没关图，
    右键 (960,540) 落在地图 UI 上被吞；`act` 仍 True → `run_armed` 置位 → 整局不重试。
    """

    def _ctx(self):
        ctx = context(run_armed=False)
        self.calls = []
        ctx.inp.right_click = Mock(
            side_effect=lambda *a, **kw: self.calls.append("right_click"))
        return ctx

    @staticmethod
    def _labels(ctx):
        return "\n".join(str(c.args[0]) for c in ctx.log.call_args_list
                         if c.args)

    def test_config_key_default_on(self):
        self.assertIs(config.RUN_ON_ENTRY["run_arm_close_map_first_enabled"], True)

    def test_map_open_closes_map_before_right_click(self):
        ctx = self._ctx()
        with patch("core.nav.map_is_open", return_value=True), \
                patch("core.nav.close_map",
                      side_effect=lambda *a, **kw:
                      self.calls.append("close") or True):
            Explore()._arm_run(ctx)
        self.assertEqual(self.calls, ["close", "right_click"],
                         "必须先闭环关图，再发右键")
        self.assertTrue(ctx.run_armed)
        self.assertEqual(ctx.inp.right_click.call_args.args[:2], (960, 540))
        self.assertEqual(ctx.inp.right_click.call_args.kwargs.get("hold_ms"), 70)
        self.assertIn("开局②奔跑态(先关图防右键被地图吞)", self._labels(ctx))

    def test_map_closed_does_not_press_g_again(self):
        ctx = self._ctx()
        with patch("core.nav.map_is_open", return_value=False), \
                patch("core.nav.close_map") as close:
            Explore()._arm_run(ctx)
        close.assert_not_called()
        self.assertEqual(self.calls, ["right_click"])
        self.assertIn("开局②奔跑态(点一次鼠标右键，状态切换保持)",
                      self._labels(ctx))

    def test_icon_already_running_skips_right_click(self):
        import numpy as np
        ctx = self._ctx()
        ctx.frame = np.zeros((2, 2, 3), dtype=np.uint8)
        state = Explore()
        state._run_icon_reader = SimpleNamespace(
            read=lambda frame: {"present": True, "running": True})
        with patch("core.nav.map_is_open", return_value=False), \
                patch("core.nav.close_map") as close:
            state._arm_run(ctx)
        close.assert_not_called()
        ctx.inp.right_click.assert_not_called()
        self.assertTrue(ctx.run_armed, "图标实锤奔跑 → 只置位不点右键")
        self.assertIn("左下角跑步图标已亮黄", self._labels(ctx))

    def test_map_close_then_regrab_new_frame_before_icon_check(self):
        """fix_b8v2 F1：关图成功后必须重抓新帧再做图标防反切（防旧帧误判）。"""
        import numpy as np
        ctx = self._ctx()
        old_frame = np.full((4, 4, 3), 7, dtype=np.uint8)
        new_frame = np.full((4, 4, 3), 200, dtype=np.uint8)
        ctx.frame = old_frame
        grabbed = []

        def _grab():
            grabbed.append(1)
            # 与真机 core/state.py::grab 一致：抓到的新帧写回 ctx.frame。
            ctx.frame = new_frame if len(grabbed) >= 2 else old_frame
            return ctx.frame
        ctx.grab = Mock(side_effect=_grab)
        state = Explore()
        seen = []
        state._run_icon_reader = SimpleNamespace(
            read=lambda frame: (seen.append(frame)
                                or {"present": True, "running": True}))
        with patch("core.nav.map_is_open", return_value=True), \
                patch("core.nav.close_map",
                      side_effect=lambda *a, **kw: True):
            state._arm_run(ctx)
        self.assertEqual(ctx.grab.call_count, 2, "关图成功后必须再抓一帧")
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0], new_frame, "图标检查必须用关图后的新帧")
        ctx.inp.right_click.assert_not_called()
        self.assertTrue(ctx.run_armed)
        self.assertIn("左下角跑步图标已亮黄", self._labels(ctx))

    def test_switch_off_keeps_legacy_no_close(self):
        """D006 回退 False：地图开着也照旧直接右键（逐字节旧行为）。"""
        ctx = self._ctx()
        with patch.object(config, "RUN_ON_ENTRY",
                          dict(config.RUN_ON_ENTRY,
                               run_arm_close_map_first_enabled=False)), \
                patch("core.nav.map_is_open", return_value=True), \
                patch("core.nav.close_map") as close:
            Explore()._arm_run(ctx)
        close.assert_not_called()
        self.assertEqual(self.calls, ["right_click"])


class B33RunKeyUnifiedTests(unittest.TestCase):
    """b33：统一可配置奔跑切换键（key/method 解析 + `_arm_run` 四类键 + D006）。

    真机四路「切奔跑态」共用 `core/motion.py::trigger_run_toggle`：
    键盘 shift/capslock/c 走 `key_tap`；右键走 `right_click(960,540,hold_ms=70)`；
    中键/侧键走 `mouse_click(button, 960, 540, hold_ms=70)`。
    """

    @staticmethod
    def _patch_cfg(**kw):
        return patch.object(config, "RUN_ON_ENTRY",
                            dict(config.RUN_ON_ENTRY, **kw))

    def _arm(self, ctx, **cfg):
        # 关掉 fix_b8 的地图闸，避免本类依赖 core.nav；图标闸对 object 帧自然跳过。
        with self._patch_cfg(run_arm_close_map_first_enabled=False, **cfg):
            Explore()._arm_run(ctx)

    def test_config_defaults(self):
        self.assertIs(config.RUN_ON_ENTRY["run_key_unified_enabled"], True)
        self.assertIsNone(config.RUN_ON_ENTRY["key"])
        self.assertEqual(config.RUN_ON_ENTRY["method"], "right_click")

    def test_resolve_run_toggle_binding(self):
        from core.motion import resolve_run_toggle_binding as f
        # 旧默认：None/{} → 右键；method 照旧。
        self.assertEqual(f(None), ("mouse", "right"))
        self.assertEqual(f({}), ("mouse", "right"))
        self.assertEqual(f({"method": "right_click"}), ("mouse", "right"))
        self.assertEqual(f({"method": "shift"}), ("key", "shift"))
        # key 优先于 method；空白回退 method/默认；大小写与首尾空格归一。
        self.assertEqual(f({"key": "shift", "method": "right_click"}),
                         ("key", "shift"))
        self.assertEqual(f({"key": "", "method": "shift"}), ("key", "shift"))
        self.assertEqual(f({"key": "  "}), ("key", "shift"))
        self.assertEqual(f({"key": "  SHIFT "}), ("key", "shift"))
        self.assertEqual(f({"key": "capslock"}), ("key", "capslock"))
        self.assertEqual(f({"key": "c"}), ("key", "c"))
        # 修饰键左右归一。
        for token in ("lshift", "rshift"):
            self.assertEqual(f({"key": token}), ("key", "shift"), token)
        for token in ("lctrl", "rctrl", "control"):
            self.assertEqual(f({"key": token}), ("key", "ctrl"), token)
        for token in ("lalt", "ralt"):
            self.assertEqual(f({"key": token}), ("key", "alt"), token)
        # 鼠标四键全别名。
        for token in ("right_click", "right", "mouse_right", "rmb"):
            self.assertEqual(f({"key": token}), ("mouse", "right"), token)
        for token in ("middle_click", "middle", "mouse_middle", "mmb"):
            self.assertEqual(f({"key": token}), ("mouse", "middle"), token)
        for token in ("mouse_x1", "x1", "mouse4", "xbutton1"):
            self.assertEqual(f({"key": token}), ("mouse", "x1"), token)
        for token in ("mouse_x2", "x2", "mouse5", "xbutton2"):
            self.assertEqual(f({"key": token}), ("mouse", "x2"), token)
        # 空白令牌 → fallback_key（空 fallback 再回 shift）。
        self.assertEqual(f({"key": "  "}, fallback_key="f5"), ("key", "f5"))
        self.assertEqual(f({"key": "  "}, fallback_key=None), ("key", "shift"))

    def test_arm_run_shift_key_taps_and_arms(self):
        ctx = context(run_armed=False)
        ctx.inp.key_tap = Mock()
        self._arm(ctx, key="shift")
        ctx.inp.key_tap.assert_called_once_with("shift")
        ctx.inp.right_click.assert_not_called()
        ctx.inp.mouse_click.assert_not_called()
        self.assertTrue(ctx.run_armed)

    def test_arm_run_mouse_middle_uses_mouse_click(self):
        ctx = context(run_armed=False)
        ctx.inp.mouse_click = Mock()
        self._arm(ctx, key="mouse_middle")
        ctx.inp.mouse_click.assert_called_once()
        self.assertEqual(ctx.inp.mouse_click.call_args.args[:3],
                         ("middle", 960, 540))
        self.assertEqual(ctx.inp.mouse_click.call_args.kwargs.get("hold_ms"), 70)
        ctx.inp.right_click.assert_not_called()
        self.assertTrue(ctx.run_armed)

    def test_arm_run_mouse_x1_uses_mouse_click(self):
        ctx = context(run_armed=False)
        ctx.inp.mouse_click = Mock()
        self._arm(ctx, key="mouse_x1")
        self.assertEqual(ctx.inp.mouse_click.call_args.args[:3],
                         ("x1", 960, 540))
        self.assertEqual(ctx.inp.mouse_click.call_args.kwargs.get("hold_ms"), 70)
        ctx.inp.right_click.assert_not_called()
        self.assertTrue(ctx.run_armed)

    def test_arm_run_mouse_right_uses_right_click_with_xy(self):
        ctx = context(run_armed=False)
        self._arm(ctx, key="mouse_right")
        ctx.inp.right_click.assert_called_once()
        self.assertEqual(ctx.inp.right_click.call_args.args[:2], (960, 540))
        self.assertEqual(ctx.inp.right_click.call_args.kwargs.get("hold_ms"), 70)
        ctx.inp.key_tap.assert_not_called()
        self.assertTrue(ctx.run_armed)

    def test_arm_run_without_right_click_falls_back_to_shift(self):
        """MuMu/IPC 输入层无右键 → available=False → 旧回退 key_tap("shift")。"""
        ctx = context(run_armed=False)
        ctx.inp = SimpleNamespace(key_tap=Mock())
        self._arm(ctx)
        ctx.inp.key_tap.assert_called_once_with("shift")
        # 旧回退路径本来就不置 run_armed（act 返回值未参与判定），保持一致。
        self.assertFalse(getattr(ctx, "run_armed", False))

    def test_d006_off_ignores_key_and_uses_legacy_method(self):
        ctx = context(run_armed=False)
        ctx.inp.key_tap = Mock()
        self._arm(ctx, key="shift", run_key_unified_enabled=False)
        ctx.inp.right_click.assert_called_once()
        self.assertEqual(ctx.inp.right_click.call_args.args[:2], (960, 540))
        ctx.inp.key_tap.assert_not_called()
        self.assertTrue(ctx.run_armed)


class _EntryCtx:
    """EntryNode 走位段的最小桩（不连接模拟器，只走离线闭环）。"""

    def __init__(self, position=(1454, 578), offset=(0, 0), motion=None):
        self.log = Mock()
        self.inp = _Input()
        self.motion = motion
        self.frame = object()
        self.position = tuple(position)
        self.offset = tuple(offset)
        self.map_open = True
        self.cap = SimpleNamespace(quarantined=False)
        self.quota = None
        self.strict = False
        self.interact_policy = None
        self.entry_node_done = False

    def grab(self):
        return self.frame

    def record_intent(self, *args, **kwargs):
        pass


class _Input:
    def __init__(self):
        self.events = []
        self.held = set()

    def key_down(self, key):
        self.events.append(("down", key))
        self.held.add(key)

    def key_up(self, key):
        self.events.append(("up", key))
        self.held.discard(key)

    def key_tap(self, key):
        self.events.append(("tap", key))


class _MapReaderStub:
    def __init__(self, ctx):
        self.ctx = ctx

    def is_open(self, frame):
        return self.ctx.map_open

    def read(self, frame):
        return dict(found=True, player={"center": self.ctx.position},
                    chests=[], rooms=[])


class _LandmarksStub:
    def __init__(self, ctx):
        self.ctx = ctx

    def read(self, frame, map_view, pin=None):
        return dict(found=True, offset=self.ctx.offset, reason="桩：双锚一致",
                    solo=False, pinned=False)


class _DoorsStub:
    def read(self, frame):
        return dict(present=False, active=False, kind=None)


class _FlakyLandmarks:
    """b17：前 `fails` 拍返回"锚暂未读到"，之后恢复正常（模拟相机刚转过时的暂态）。"""

    def __init__(self, ctx, fails=2):
        self.ctx = ctx
        self.fails = int(fails)
        self.calls = 0

    def read(self, frame, map_view, pin=None):
        self.calls += 1
        if self.calls <= self.fails:
            return dict(found=False, reason="桩：喷泉上弧定位锚 响应 0.463 < 0.870")
        return dict(found=True, offset=self.ctx.offset, reason="桩：双锚一致",
                    solo=False, pinned=False)


def _entry_node(ctx, **cfg_changes):
    from core.entry_node import EntryNode
    # ⚠️ 本文件的桩是**地标锚**语义（`_LandmarksStub` + `ctx.offset`）⇒ 一律钉
    #   legacy（`map_relative_nav_enabled=False`）；相对模式由 `test_entry_node.py`
    #   的 `MapRelativeNavTests` 覆盖（D006：关掉开关必须逐字节回退）。
    cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
               enabled=True, calib_enabled=False,
               step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
               waypoint_set="stable",
               # ★ b45：本文件的桩路线是 5 点 (837,560)…(1498,562)，**不是**生产路线，
               #   拿生产树区 (1150,545) 去套它没有意义 ⇒ 一律钉关，树区跳段由
               #   `test_entry_node.py::TreeDetourB45Tests` 单独覆盖（D006 可回退）。
               tree_zone_skip_enabled=False)
    cfg.update(cfg_changes)
    return EntryNode(cfg, map_reader=_MapReaderStub(ctx),
                     landmark_reader=_LandmarksStub(ctx),
                     door_reader=_DoorsStub(), log=ctx.log)


class ResumeWaypointOnRetryTests(unittest.TestCase):
    """b12b-A：重试/重入航点续跑（`ENTRY_NODE.resume_nearest_waypoint_on_retry`）。

    现场（`journal_20261205_174437.log` 17:47:11~17:47:28）：玩家 (1454,578) 读不到
    标记失败 → `tasks/states.py:3788` 重试 `begin(waypoint=entry_start_waypoint=0)`
    → `core/entry_node.py` 把 `self.waypoint` 归零 ⇒ 目标跳回走廊起点 ⇒ 倒走 10 拍。
    """

    WAYPOINTS = ((837, 560), (947, 560), (1027, 560), (1292, 560), (1498, 562))

    def test_player_behind_selects_forward_waypoint_not_zero(self):
        from core.entry_node import resume_waypoint_index
        idx = resume_waypoint_index((1454, 578), self.WAYPOINTS, start=0, fallback=0)
        self.assertGreaterEqual(idx, 3, "必须选到玩家前方/附近的航点")
        self.assertNotEqual(idx, 0, "绝不许选 0 号（走廊起点，身后 600px）")
        self.assertEqual(idx, 4, "最近的是 (1498,562)（44px）")

    def test_never_jumps_back_before_start(self):
        from core.entry_node import resume_waypoint_index
        idx = resume_waypoint_index((1454, 578), self.WAYPOINTS, start=3, fallback=3)
        self.assertIn(idx, (3, 4), "只在「上次航点及之后」里选")

    def test_switch_off_keeps_zero(self):
        """D006：关闭 ⇒ 逐字节回退旧行为（从 0 重走）。"""
        from core.entry_node import resume_waypoint_index
        idx = resume_waypoint_index((1454, 578), self.WAYPOINTS, start=0, fallback=0,
                                    enabled=False)
        self.assertEqual(idx, 0)

    def test_no_player_uses_last_waypoint_then_zero(self):
        from core.entry_node import resume_waypoint_index
        self.assertEqual(resume_waypoint_index(None, self.WAYPOINTS, start=2,
                                               fallback=2), 2)
        self.assertEqual(resume_waypoint_index(None, self.WAYPOINTS, start=0,
                                               fallback=0), 0)

    def test_zero_waypoint_is_closer_keeps_original(self):
        """玩家贴着 0 号点 ⇒ 不许为了"最近"把目标拉到身后。"""
        from core.entry_node import resume_waypoint_index
        idx = resume_waypoint_index((840, 560), self.WAYPOINTS, start=0, fallback=0)
        self.assertEqual(idx, 0)

    def test_uses_base_coords_after_view_shift(self):
        """视窗平移必须扣掉：屏幕 (1454,578) + offset(103,54) ⇒ base(1351,524)。

        真机 17:47:14 重开图后 offset 变成 (-103,52)，若不扣平移就会选错航点。
        """
        ctx = _EntryCtx(position=(1454, 578), offset=(103, 54))
        node = _entry_node(ctx, waypoints_base=self.WAYPOINTS)
        from tasks.states import _Base
        node.begin(ctx)
        node.tick(ctx, _Base().act)
        node.waypoint = 2
        node.phase = "failed"
        node.begin(ctx)
        node.tick(ctx, _Base().act)
        node.tick(ctx, _Base().act)
        # base(1351,524)：到 (1292,560) 69px、到 (1498,562) 152px ⇒ 选 3
        self.assertEqual(node.waypoint, 3)
        self.assertEqual(node.result.get("target"), (1292 + 103, 560 + 54))

    def test_retry_begin_does_not_reset_to_zero_and_refines_on_first_read(self):
        ctx = _EntryCtx(position=(1454, 578))
        node = _entry_node(ctx, waypoints_base=self.WAYPOINTS)
        from tasks.states import _Base
        node.begin(ctx)
        node.tick(ctx, _Base().act)          # open_map → walk
        node.waypoint = 3                    # 模拟上次已走到点3
        node.phase = "failed"                # 模拟节点失败
        node.begin(ctx)                      # 重试：waypoint 参数仍是 0（CLI 默认）
        self.assertEqual(node.waypoint, 3, "拿不到玩家坐标时也必须沿用上次航点")
        node.tick(ctx, _Base().act)          # open_map → walk
        node.tick(ctx, _Base().act)          # 首个有效读帧 → 按玩家坐标精修
        self.assertEqual(node.waypoint, 4)
        self.assertNotEqual(node.result.get("target"), (837, 560),
                            "目标绝不许回到 0 号航点")

    def test_retry_switch_off_keeps_legacy_zero(self):
        ctx = _EntryCtx(position=(1454, 578))
        node = _entry_node(ctx, waypoints_base=self.WAYPOINTS,
                           resume_nearest_waypoint_on_retry=False)
        from tasks.states import _Base
        node.begin(ctx)
        node.tick(ctx, _Base().act)
        node.waypoint = 3
        node.phase = "failed"
        node.begin(ctx)
        self.assertEqual(node.waypoint, 0, "关闭开关必须逐字节回退旧行为")
        node.tick(ctx, _Base().act)
        node.tick(ctx, _Base().act)
        self.assertEqual(node.waypoint, 0)
        self.assertEqual(node.result.get("target"), (837, 560))


class BackwardTurnTests(unittest.TestCase):
    """b12b-B：目标在身后 → 先转镜头，不按 s（`ENTRY_NODE.backward_turn_*`）。

    现场（同日志 17:47:16~17:47:28）：`W=(+37,-0)`（相机朝东）、目标在正后方 ⇒
    `plan_keys` 只能选 `s` ⇒ 游戏里倒退走 10 拍。
    """

    def test_target_behind_turns_180_and_sends_no_s(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], (1.0, 0.0), (0.0, 1.0))
        self.assertTrue(out["turn"])
        self.assertEqual(out["keys"], [], "转身这一拍绝不发 s")
        self.assertAlmostEqual(abs(out["deg"]), 180.0, places=6)

    def test_within_threshold_keeps_original_combo(self):
        import math
        from core.node_nav import backward_turn_plan
        ex = math.cos(math.radians(120.0)) * 100
        ey = math.sin(math.radians(120.0)) * 100
        out = backward_turn_plan(ex, ey, ["s", "d"], (1.0, 0.0), (0.0, 1.0))
        self.assertFalse(out["turn"])
        self.assertEqual(out["keys"], ["s", "d"])
        self.assertAlmostEqual(out["angle"], 120.0, places=6)

    def test_switch_off_keeps_s(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], (1.0, 0.0), (0.0, 1.0),
                                 enabled=False)
        self.assertFalse(out["turn"])
        self.assertEqual(out["keys"], ["s"])

    def test_turn_quota_exhausted_falls_back_to_s(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], (1.0, 0.0), (0.0, 1.0),
                                 turns_used=2, max_per_node=2)
        self.assertFalse(out["turn"])
        self.assertEqual(out["keys"], ["s"])
        self.assertIn("已转", out["reason"])

    def test_no_primitive_falls_back_to_s(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], (1.0, 0.0), (0.0, 1.0),
                                 turn_available=False)
        self.assertFalse(out["turn"])
        self.assertEqual(out["keys"], ["s"])
        self.assertIn("原语不可用", out["reason"])

    def test_no_s_in_combo_never_turns(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["a"], (1.0, 0.0), (0.0, 1.0))
        self.assertFalse(out["turn"])

    def test_uncalibrated_never_turns(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], None, None)
        self.assertFalse(out["turn"])
        self.assertEqual(out["keys"], ["s"])

    def test_turn_sign_follows_right_vector(self):
        from core.node_nav import backward_turn_plan
        right = backward_turn_plan(-300.0, 300.0, ["s"], (1.0, 0.0), (0.0, 1.0))
        left = backward_turn_plan(-300.0, -300.0, ["s"], (1.0, 0.0), (0.0, 1.0))
        self.assertTrue(right["turn"] and left["turn"])
        self.assertGreater(right["deg"], 0, "目标在右后 ⇒ 右转（正角）")
        self.assertLess(left["deg"], 0, "目标在左后 ⇒ 左转（负角）")

    def test_max_deg_caps_the_turn(self):
        from core.node_nav import backward_turn_plan
        out = backward_turn_plan(-500.0, 0.0, ["s"], (1.0, 0.0), (0.0, 1.0),
                                 max_deg=90.0)
        self.assertTrue(out["turn"])
        self.assertAlmostEqual(out["deg"], 90.0, places=6)

    # ---------- 接线（走 `EntryNode._walk_tick` 的真实分支）----------
    @staticmethod
    def _motion(turn_ready=True, turn_deg=None):
        return SimpleNamespace(turn_ready=turn_ready,
                               turn_deg=turn_deg or Mock(return_value=True),
                               move=Mock(), stop=Mock())

    def _run_one_walk(self, ctx, node):
        from tasks.states import _Base
        node.begin(ctx)
        node.walker.set_vectors((1.0, 0.0), (0.0, 1.0))   # 相机朝东（真机 17:47:16）
        node.tick(ctx, _Base().act)                        # open_map → walk
        return node.tick(ctx, _Base().act)                 # walk → 决策

    @staticmethod
    def _pressed_backward(motion):
        """这一拍是否真的按了 s（走 `KeyMotion.move` 的差量语义）。"""
        return any(float(c.kwargs.get("forward", 0)) == -1.0
                   for c in motion.move.call_args_list)

    def _behind_ctx(self, **cfg):
        motion = self._motion()
        ctx = _EntryCtx(position=(1454, 578), motion=motion)
        node = _entry_node(ctx, waypoints_base=((837, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False, **cfg)
        with patch("core.nav.close_map",
                   side_effect=lambda *a, **k: setattr(ctx, "map_open", False) or True):
            result = self._run_one_walk(ctx, node)
        return ctx, node, motion, result

    def test_walk_tick_closes_map_turns_and_never_presses_s(self):
        # b17：默认已改成 stuck_only（身后不转镜头）⇒ 这条 b12b 用例显式要 old 行为。
        ctx, node, motion, result = self._behind_ctx(backward_turn_mode="always")
        motion.turn_deg.assert_called_once()
        deg = motion.turn_deg.call_args.args[0]
        # 玩家 (1454,578) → 目标 (837,560)：夹角 178.3°，目标略偏镜头左侧 ⇒ 负角。
        self.assertGreater(abs(deg), 170.0, "目标在身后必须大角度转身")
        self.assertLess(deg, 0.0, "目标在左后 ⇒ 左转（负角）")
        self.assertFalse(self._pressed_backward(motion), "这一拍绝不许按 s")
        self.assertEqual(ctx.inp.events, [], "转身这一拍不发任何 WASD")
        self.assertTrue(ctx.map_open is False, "转向必须在关图之后")
        self.assertIsNone(node.walker.vec_w, "转镜头后旧标定必须作废")
        self.assertEqual(node.phase, "open_map", "下拍必须重开图重定位")
        self.assertIn("转镜头", result.get("reason", ""))

    def test_walk_tick_keeps_s_when_switch_off(self):
        ctx, node, motion, result = self._behind_ctx(backward_turn_enabled=False)
        motion.turn_deg.assert_not_called()
        self.assertTrue(self._pressed_backward(motion), "关闭开关 ⇒ 逐字节旧行为（按 s）")
        self.assertEqual(node.phase, "walk")

    def test_walk_tick_keeps_s_within_threshold(self):
        ctx, node, motion, result = self._behind_ctx(
            backward_turn_deg_threshold=179.9)
        motion.turn_deg.assert_not_called()
        self.assertTrue(self._pressed_backward(motion))

    def test_walk_tick_keeps_s_without_turn_ready(self):
        motion = self._motion(turn_ready=False)
        ctx = _EntryCtx(position=(1454, 578), motion=motion)
        node = _entry_node(ctx, waypoints_base=((837, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False)
        with patch("core.nav.close_map", return_value=True):
            self._run_one_walk(ctx, node)
        motion.turn_deg.assert_not_called()
        self.assertTrue(self._pressed_backward(motion))

    def test_walk_tick_keeps_s_after_two_turns(self):
        motion = self._motion()
        ctx = _EntryCtx(position=(1454, 578), motion=motion)
        node = _entry_node(ctx, waypoints_base=((837, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False)
        node.begin(ctx)
        node._backward_turns = 2
        node.walker.set_vectors((1.0, 0.0), (0.0, 1.0))
        from tasks.states import _Base
        node.tick(ctx, _Base().act)          # open_map → walk
        with patch("core.nav.close_map", return_value=True):
            node.tick(ctx, _Base().act)
        self.assertTrue(self._pressed_backward(motion), "转满 2 次 ⇒ 回退按 s")

    def test_turn_blocked_after_close_does_not_send_s_or_stay_on_closed_map(self):
        """关图成功但 READY 拦下转向 ⇒ 本拍不动、下拍重开图（绝不留在关图态走位）。"""
        ctx = _EntryCtx(position=(1454, 578), motion=self._motion())
        node = _entry_node(ctx, waypoints_base=((837, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False,
                           backward_turn_mode="always")
        from tasks.states import _Base
        node.begin(ctx)
        node.walker.set_vectors((1.0, 0.0), (0.0, 1.0))
        node.tick(ctx, _Base().act)
        with patch("core.nav.close_map",
                   side_effect=lambda *a, **k: setattr(ctx, "map_open", False) or True), \
                patch.dict("tasks.states.READY", {"motion": False}):
            node.tick(ctx, _Base().act)
        self.assertEqual(ctx.inp.events, [])
        self.assertEqual(node.phase, "open_map")
        self.assertEqual(node._backward_turns,
                         config.ENTRY_NODE["backward_turn_max_per_node"])

    # ---------- b17：身后不转镜头 / 单帧锚不判死 / 位置跳变不决策 ----------
    def test_quant_residual_zero_on_key_axes(self):
        import math
        from core.node_nav import key_quant_residual_deg
        self.assertAlmostEqual(key_quant_residual_deg(100.0, 0.0, (1.0, 0.0)),
                               0.0, places=6)
        self.assertAlmostEqual(key_quant_residual_deg(100.0, 100.0, (1.0, 0.0)),
                               0.0, places=6)
        # 23:09 局实测：相机偏 −19°、目标正东 ⇒ 残差 19°（每拍必带侧向误差）
        vw = (math.cos(math.radians(-19.0)), math.sin(math.radians(-19.0)))
        self.assertAlmostEqual(key_quant_residual_deg(100.0, 0.0, vw), 19.0, delta=0.6)
        self.assertIsNone(key_quant_residual_deg(0.0, 0.0, (1.0, 0.0)))
        self.assertIsNone(key_quant_residual_deg(1.0, 1.0, None))

    def test_walk_tick_stuck_only_never_turns_and_keeps_backing(self):
        """b17 主线：目标在身后 ⇒ 只后退/横移，**不关图、不转镜头、不作废标定**。"""
        ctx, node, motion, result = self._behind_ctx(backward_turn_mode="stuck_only")
        motion.turn_deg.assert_not_called()
        self.assertTrue(self._pressed_backward(motion), "身后只准后退/横移")
        self.assertEqual(node.phase, "walk", "不许关图（关图=丢掉可靠标定的起点）")
        self.assertIsNotNone(node.walker.vec_w, "标定必须保留")

    def test_landmark_miss_retries_before_abort(self):
        """b17：单帧锚读失败（0.463）只重读，连续 3 拍才判死。"""
        from tasks.states import _Base
        ctx = _EntryCtx(position=(837, 560))
        node = _entry_node(ctx, waypoints_base=((1292, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False,
                           landmark_miss_max=3, calib_enabled=False)
        node.landmarks = _FlakyLandmarks(ctx, fails=2)
        node.begin(ctx)
        node.walker.set_vectors((1.0, 0.0), (0.0, 1.0))
        node.tick(ctx, _Base().act)          # open_map → walk
        r1 = node.tick(ctx, _Base().act)     # miss 1
        self.assertEqual(r1["status"], "running")
        self.assertIn("重读", r1.get("reason", ""))
        r2 = node.tick(ctx, _Base().act)     # miss 2
        self.assertEqual(r2["status"], "running")
        r3 = node.tick(ctx, _Base().act)     # 恢复
        self.assertEqual(r3["status"], "running")
        self.assertEqual(node.landmarks.calls, 3)
        self.assertEqual(node._landmark_miss, 0)

    def test_position_jump_is_not_used_for_any_decision(self):
        """b17：单拍跳变 > pos_jump_px ⇒ 只重读，不计卡死、不判到位。"""
        from tasks.states import _Base
        ctx = _EntryCtx(position=(837, 560))
        node = _entry_node(ctx, waypoints_base=((1292, 560),), continuous=False,
                           resume_nearest_waypoint_on_retry=False,
                           pos_jump_px=40.0, calib_enabled=False)
        node.begin(ctx)
        node.walker.set_vectors((1.0, 0.0), (0.0, 1.0))
        node.tick(ctx, _Base().act)          # open_map → walk
        node.tick(ctx, _Base().act)          # 正常走一拍（_moved=True）
        ctx.position = (1200, 900)           # 视图平移/粗定位换锚：单拍跳 ~500px
        r = node.tick(ctx, _Base().act)
        self.assertEqual(r["status"], "running")
        self.assertIn("跳变", r.get("reason", ""))
        self.assertEqual(node._stuck, 0, "跳变不许计入卡死")


class B17HandoffDoubleConfirmTests(unittest.TestCase):
    """b17：`EnterGate` 交接**双确认**（单帧"读到玩家标记"不再直接交棒）。"""

    def _gate(self):
        ctx = context()
        gate = EnterGate()
        gate._last_cmd = None
        gate._last_servo_t = 0.0
        gate._handoff_ok = 0
        return ctx, gate

    def test_needs_two_independent_confirms(self):
        ctx, gate = self._gate()
        c = {"verify_player": True, "handoff_double_confirm": True}
        with patch("core.nav.confirm_player", return_value=True):
            self.assertIsNone(gate._finish_walk(ctx, c, why_lost=True, area=0),
                              "第 1 次读到标记 → 再走一段复核，不交棒")
            self.assertEqual(gate._finish_walk(ctx, c, why_lost=True, area=0), "Explore",
                             "第 2 次仍读到 → 交还 Explore")

    def test_switch_off_hands_off_on_first_confirm(self):
        ctx, gate = self._gate()
        c = {"verify_player": True, "handoff_double_confirm": False}
        with patch("core.nav.confirm_player", return_value=True):
            self.assertEqual(gate._finish_walk(ctx, c, why_lost=True, area=0), "Explore")


class EnterGateB19AlignTests(unittest.TestCase):
    """b19：转向比例自标定 + 门偏过大停步 + 死区收紧（2026-12-06 10:28 局实锤）。

    本局（`journal_20261206_102836.log`）：
      · `+8° → off 264→133`（16.4px/°）、`+4° → 133→83`、`+2° → 83→50`
        ⇒ 配置 35px/° 只转到位所需的一半；
      · WALK 起步 +50px（旧死区 70 内），随后 +146/+267/+482 → 从门左侧擦过、
        门滑出视野、地图确认仍在准备房间。
    """

    @staticmethod
    def _cfg(**over):
        cfg = dict(enabled=True, align_dead_px=30, align_settle_sec=0.0,
                   align_max_ticks=40, px_per_deg=35.0, align_auto_calib=True,
                   align_mode="px", align_gain=1.0, align_max_step_deg=30.0,
                   walk_sec=99.0, walk_servo=True, walk_servo_every=0.0,
                   walk_gain=1.0, walk_servo_mode="px",
                   walk_rebreak_off_px=260.0, lost_need=2,
                   verify_player=False, max_sec=28.0)
        cfg.update(over)
        return cfg

    def _gate(self, cfg):
        ctx = context(gate_pending=True)
        # WALK 伺服会读这两个属性做死区换算；Mock 不设会被 float() 拒绝。
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.092
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        gate.enter(ctx)
        gate._rd = Mock()
        return ctx, gate

    @staticmethod
    def _logs(ctx):
        return [str(c) for c in ctx.log.call_args_list]

    def test_auto_calib_learns_true_px_per_deg(self):
        """上一条 +10° 命令让 off 300→125（17.5px/°）⇒ 本条按实测比例转 7.1°。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._phase = gate.ALIGN
            gate._ppd_prev_off = 300.0
            gate._ppd_prev_deg = 10.0
            gate._rd.read.return_value = {"found": True, "area": 90000,
                                          "center": (gate._cx + 125, 540)}
            gate.update(ctx)
        self.assertAlmostEqual(gate._ppd_est, 17.5, places=3)
        sent = ctx.motion.turn_deg.call_args[0][0]
        self.assertAlmostEqual(sent, 125.0 / 17.5, places=2,
                               msg="自标定后必须用实测 px/°，而不是配置 35")
        self.assertTrue(any("转向比例自标定" in m for m in self._logs(ctx)))

    def test_auto_calib_switch_off_uses_config_value(self):
        """D006：`align_auto_calib=False` ⇒ 仍用配置 35px/°。"""
        cfg = self._cfg(align_auto_calib=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._phase = gate.ALIGN
            gate._ppd_prev_off = 300.0
            gate._ppd_prev_deg = 10.0
            gate._rd.read.return_value = {"found": True, "area": 90000,
                                          "center": (gate._cx + 125, 540)}
            gate.update(ctx)
        self.assertIsNone(gate._ppd_est)
        sent = ctx.motion.turn_deg.call_args[0][0]
        self.assertAlmostEqual(sent, 125.0 / 35.0, places=2)

    def test_dead_zone_50px_no_longer_enters_walk(self):
        """旧死区 70 会让 +50px 直接走路（本局擦门事故）；新死区 30 必须先对准。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._phase = gate.ALIGN
            gate._rd.read.return_value = {"found": True, "area": 200000,
                                          "center": (gate._cx + 50, 540)}
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.ALIGN)
        self.assertTrue(ctx.motion.turn_deg.called)

    def test_walk_rebreak_when_gate_drifts_too_far(self):
        """WALK 中门偏 +400px ＞ 260 ⇒ 停步 + 回 ALIGN（不许继续擦过去）。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._phase = gate.WALK
            gate._walk_t0 = time.time() - 1.0
            gate._rd.read.return_value = {"found": True, "area": 200000,
                                          "center": (gate._cx + 400, 540)}
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.ALIGN)
        self.assertTrue(ctx.motion.stop.called, "停步必须真的松 W")
        self.assertTrue(any("停步重新对准" in m for m in self._logs(ctx)))

    def test_walk_rebreak_switch_off_keeps_walking(self):
        """D006：`walk_rebreak_off_px=0` ⇒ 旧行为（继续走到 walk_sec）。"""
        cfg = self._cfg(walk_rebreak_off_px=0.0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._phase = gate.WALK
            gate._walk_t0 = time.time() - 1.0
            gate._rd.read.return_value = {"found": True, "area": 200000,
                                          "center": (gate._cx + 400, 540)}
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.WALK)
        self.assertFalse(ctx.motion.stop.called)


class B21ExploreIndoorRecoverTests(unittest.TestCase):
    """b21（2026-12-06 11:53 局）P0-A：Explore 兜底"已实际进楼 → 接管 GlobalRoute"。

    真机链条：EntryNode 两连败交还 Explore 仅 29 秒后，`Explore→Loot` 已按 F
    开了大门、人真的进楼了，可 `ctx.entry_node_done` 永远是 False
    ⇒ `GlobalRoute` 整局 1 拍未启，退回旧 Explore 盲走 10 分钟。
    """

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.clock = 200.0
        self.stack.enter_context(
            patch("tasks.states.time.time", side_effect=lambda: self.clock))
        # 生产默认（含 explore_indoor_recover_*=True/2.0/15.0/6）+ 全局路线启用。
        self.stack.enter_context(
            patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)))
        self.stack.enter_context(
            patch.object(config, "GLOBAL_ROUTE",
                         dict(getattr(config, "GLOBAL_ROUTE", {}) or {}, enabled=True)))

    @staticmethod
    def _readers(map_data=None, panel=None, lm=None):
        default_map = dict(found=True, player={"center": (1200.0, 180.0), "n": 1},
                           view="myloc")
        default_panel = dict(found=True)
        default_lm = dict(found=False)
        return {
            "map_reader": _StaticReader(default_map if map_data is None else map_data),
            "panel_reader": _StaticReader(default_panel if panel is None else panel),
            "landmarks": _StaticReader(default_lm if lm is None else lm),
        }

    @staticmethod
    def _ctx(**kw):
        from core.interact import InteractPolicy
        pol = InteractPolicy(log=None)
        pol.poll_pickup = lambda *a, **k: False        # 离线不跑 OCR
        pol._door_armed = True
        ctx = SimpleNamespace(
            log=Mock(), inp=Mock(), motion=Mock(), quota=None, strict=False,
            record_intent=Mock(), frame=object(),
            grab=Mock(return_value=object()),
            cap=SimpleNamespace(quarantined=False),
            entry_node_done=False, entry_node_ever_run=True,
            entry_node_requested=False, entry_node_pending=False,
            entry_just_finished=False,
            _explore_gate_f_at=0.0, _explore_indoor_probe_at=0.0,
            _explore_indoor_probes=0,
            interact_policy=pol, backpack_peak=None, gate_pending=False,
            evacuating=False, evac_clicked_t=0.0,
            initial_walk_done=True, initial_walk_t0=None,
            stall=Mock(), q_loot_badge=None, perceive=Mock(),
            badge=lambda: {"found": False},
            guide_ok=lambda: False, push_locked=lambda: False)
        for key, value in kw.items():
            setattr(ctx, key, value)
        return ctx

    @staticmethod
    def _door_percept():
        return SimpleNamespace(
            door=dict(present=True, kind="gate", active=False,
                      icon_bright=0.9, ring_bright=0.1, kind_score=0.99),
            guides=[], prep={"prep": False}, settings_page={"found": False},
            hp={"found": False}, backpack_value=None,
            eye={"found": False}, arrow={"found": False},
            nav_button={"found": False}, radar_present=False,
            ui_mode={"mode": "in_raid"})

    def test_loot_gate_f_records_then_recovery_activates_route(self):
        """① Loot 按 kind="gate" 记时刻 → delay 后探图确认 → done/pol 同拍生效。"""
        ctx = self._ctx()
        ctx.perceive.return_value = self._door_percept()
        loot = Loot()
        loot.enter(ctx)
        # 门的边沿语义：按过一次、提示仍在 ⇒ 本拍就交还 Explore（正常，不是缺陷）。
        self.assertEqual(loot.update(ctx), "Explore")
        self.assertEqual(ctx._explore_gate_f_at, self.clock)
        self.assertTrue(ctx.inp.key_tap.called, "门 kind=gate 应产生 F 按键意图")

        self.clock += 2.0                              # = recover_delay_sec
        state = Explore()
        state._recover_readers = self._readers()
        open_map, close_map_mock = Mock(return_value=True), Mock(return_value=True)
        with patch("core.nav.open_map", open_map), \
                patch("core.nav.close_map", close_map_mock):
            self.assertTrue(state._try_recover_indoor_entry(ctx, self.clock))
        self.assertTrue(ctx.entry_node_done)
        self.assertTrue(ctx.entry_just_finished, "gate_f 触发应置 entry_just_finished")
        self.assertTrue(ctx.interact_policy.indoor, "必须同步 pol.indoor=True")
        self.assertEqual(ctx._explore_indoor_probes, 1)
        self.assertEqual(ctx._explore_gate_f_at, 0.0, "gate_f 用掉即清，防重复触发")
        open_map.assert_called_once()
        close_map_mock.assert_called_once()
        self.assertGreaterEqual(ctx.grab.call_count, 2, "开图后/关图后都要重抓")

    def test_recovery_call_precedes_gr_active_in_update(self):
        """①b 接线钉子：兜底调用必须在 `gr_active` 判定之前（同拍激活）。"""
        src = inspect.getsource(Explore.update)
        call = src.index("_try_recover_indoor_entry(ctx, now)")
        gate = src.index("gr_active = bool(")
        self.assertLess(call, gate,
                        "b21 P0-A 接线错误：兜底必须在 gr_active 判定之前调用")

    def test_prepare_room_and_outdoor_fail_closed(self):
        """② 准备房间（player=None）/室外（室外锚 found / 出口按钮阴性 / 无地图）
        ⇒ 全部 fail-closed，绝不伪报 `entry_node_done`。"""
        cases = {
            "player_none": dict(map_data=dict(found=True, player=None, view="myloc")),
            "no_panel": dict(panel=dict(found=False)),
            "outdoor_anchor": dict(lm=dict(found=True, center=(500, 500))),
            "no_map": dict(map_data=dict(found=False, player=None)),
        }
        for name, readers_kw in cases.items():
            with self.subTest(case=name):
                ctx = self._ctx(_explore_gate_f_at=self.clock - 2.0)
                state = Explore()
                state._recover_readers = self._readers(**readers_kw)
                open_map, close_map_mock = Mock(return_value=True), Mock(return_value=True)
                with patch("core.nav.open_map", open_map), \
                        patch("core.nav.close_map", close_map_mock):
                    ok = state._try_recover_indoor_entry(ctx, self.clock)
                self.assertFalse(ok)
                self.assertFalse(ctx.entry_node_done)
                self.assertFalse(ctx.entry_just_finished)
                self.assertFalse(ctx.interact_policy.indoor)
                close_map_mock.assert_called_once()
                self.assertEqual(ctx._explore_indoor_probes, 1)

    def test_periodic_trigger_bounds_and_prepare_reset(self):
        """③ 定期兜底不置 just_finished；max_probes 有界停探；Prepare.enter 跨局复位。"""
        # --- 定期触发成功（无 gate_f）：不得置 entry_just_finished ---
        ctx = self._ctx(_explore_indoor_probe_at=self.clock - 16.0,
                        _explore_gate_f_at=0.0)
        state = Explore()
        state._recover_readers = self._readers()
        with patch("core.nav.open_map", Mock(return_value=True)), \
                patch("core.nav.close_map", Mock(return_value=True)):
            self.assertTrue(state._try_recover_indoor_entry(ctx, self.clock))
        self.assertTrue(ctx.entry_node_done)
        self.assertFalse(ctx.entry_just_finished,
                         "定期兜底时人已在室内游走 → 不盲目走红毯")
        self.assertTrue(ctx.interact_policy.indoor)

        # --- 达到 max_probes ⇒ 一拍都不开图（有界停探） ---
        ctx2 = self._ctx(_explore_indoor_probes=6,
                         _explore_gate_f_at=self.clock - 5.0)
        state2 = Explore()
        state2._recover_readers = self._readers()
        open_map = Mock(return_value=True)
        with patch("core.nav.open_map", open_map), \
                patch("core.nav.close_map", Mock(return_value=True)):
            self.assertFalse(state2._try_recover_indoor_entry(ctx2, self.clock))
        open_map.assert_not_called()
        self.assertFalse(ctx2.entry_node_done)

        # --- Prepare.enter 跨局复位三个计数 ---
        ctx3 = self._ctx(_explore_gate_f_at=12.0, _explore_indoor_probe_at=34.0,
                         _explore_indoor_probes=5)
        with patch("core.global_route.controller", return_value=Mock()), \
                patch("core.nav.brain", return_value=Mock()), \
                patch("core.nightvision.policy", return_value=Mock()), \
                patch("core.indoor_route.route", return_value=Mock()):
            Prepare().enter(ctx3)
        self.assertEqual(ctx3._explore_gate_f_at, 0.0)
        self.assertEqual(ctx3._explore_indoor_probe_at, 0.0)
        self.assertEqual(ctx3._explore_indoor_probes, 0)

    def test_d006_switch_off_never_probes(self):
        """④ D006：`explore_indoor_recover_enabled=False` ⇒ 一个字节都不探图。"""
        with patch.object(config, "ENTRY_NODE",
                          dict(config.ENTRY_NODE,
                               explore_indoor_recover_enabled=False)):
            ctx = self._ctx(_explore_gate_f_at=self.clock - 2.0)
            state = Explore()
            state._recover_readers = self._readers()
            open_map = Mock(return_value=True)
            with patch("core.nav.open_map", open_map), \
                    patch("core.nav.close_map", Mock(return_value=True)):
                self.assertFalse(state._try_recover_indoor_entry(ctx, self.clock))
            open_map.assert_not_called()
            self.assertFalse(ctx.entry_node_done)
            self.assertEqual(ctx._explore_indoor_probes, 0)


class B23EntryNodeFixesTests(unittest.TestCase):
    """★ 2026-12-06 b23：3 个新 D006 键默认值 + `EntryNode.begin` 运行态复位。

    行为级用例（贴门补按 / dt 自适应 / 短向量纠偏）在 `tools/test_entry_node.py`
    的 `B23EntryNodeFixesTests`；这里只钉生产接线，防"加了键但没接线/跨局残留"。
    """

    def test_config_new_keys_defaults(self):
        cfg = config.ENTRY_NODE
        self.assertIs(cfg["gate_visual_near_retry_enabled"], True)
        self.assertEqual(cfg["pos_jump_dt_px_per_sec"], 65.0)
        self.assertEqual(cfg["calib_short_vec_heal_px"], 20.0)

    def test_begin_resets_b23_run_state(self):
        ctx = context()
        node = EntryNode()
        node._gate_visual_near_retries = 7
        node._last_pos_t = 123.0
        node._calib_needs_heal = True
        node._last_step_keys = ("w",)
        node.begin(ctx)
        self.assertEqual(node._gate_visual_near_retries, 0)
        self.assertIsNone(node._last_pos_t)
        self.assertIs(node._calib_needs_heal, False)
        self.assertEqual(node._last_step_keys, ())

    def test_begin_works_with_legacy_cfg_without_new_keys(self):
        ctx = context()
        node = EntryNode(cfg={"enabled": True})
        node.begin(ctx)
        self.assertEqual(node._gate_visual_near_retries, 0)
        self.assertIsNone(node._last_pos_t)
        self.assertIs(node._calib_needs_heal, False)
        self.assertEqual(node._last_step_keys, ())


class _StaticReader:
    """只读读者桩：返回构造时给定的字典（兼容 `read(frame[, map][, pin=])`）。"""

    def __init__(self, data):
        self.data = data

    def read(self, *args, **kwargs):
        return dict(self.data or {})


class _Portal:
    """`EnterGate` 的门读者桩：可给一串读数（按调用顺序弹），也可固定。"""

    def __init__(self, readings=None, x=0, found=True, area=9000, min_area=300):
        self._readings = list(readings) if readings is not None else None
        self.x = x
        self.found = found
        self.area = area
        self.min_area = min_area

    def read(self, frame=None):
        if self._readings:
            return dict(self._readings.pop(0))
        if not self.found:
            return dict(found=False, area=0)
        return dict(found=True, area=self.area, center=(self.x, 540))


class B24EnterGateAndOutdoorReentryTests(unittest.TestCase):
    """★ 2026-12-06 b24（`journal_20261206_144543.log` 14:45 局）四项修复。

    P0-1 ALIGN 硬件死区守卫 / P0-2 穿门三处时序 / P0-3 室外自动重拉 `EntryNode`。
    全部只跑离线桩，不连模拟器、不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                 side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    # ---------------- 公共桩 ----------------
    @staticmethod
    def _gate_cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_mode="px", px_per_deg=35.0,
            align_auto_calib=False, align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True, seek_settle_sec=0.0,
            look_max_steps=11, look_step_deg=35.0,
            # ★ b46：旧语义回归**必须**关掉新开关（D006），b46 行为由
            #   `B46DeterministicGateTests` 单独覆盖。
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
            entry_stable_enabled=False, seek_accept_min_area=0,
            walk_sec=99.0, walk_servo=True, walk_servo_every=0.0,
            walk_gain=1.0, walk_servo_mode="px", walk_rebreak_off_px=260.0,
            lost_need=2, lost_hold_sec=0.0,
            stop_walk_before_confirm_enabled=True,
            verify_player=False, max_sec=28.0))
        cfg.update(over)
        return cfg

    @staticmethod
    def _gate_ctx(**over):
        ctx = context(gate_pending=True)
        # WALK 伺服/ALIGN 守卫会读这两个属性做死区换算；Mock 不设会被 float() 拒绝。
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        for key, value in over.items():
            setattr(ctx, key, value)
        return ctx

    def _new_gate(self, cfg, ctx):
        gate = EnterGate()
        gate.enter(ctx)
        return gate

    @staticmethod
    def _sent_deg(ctx):
        return ctx.motion.turn_deg.call_args[0][0]

    # ---------------- P0-1：ALIGN 硬件死区守卫 ----------------
    def test_align_guard_lifts_silently_dropped_turn(self):
        """① +33px @ 20.4px/°、dz=8、dpd=0.2336：转角必须抬到 ≥8 拖动像素。"""
        cfg = self._gate_cfg(px_per_deg=20.4, align_deadband_guard_enabled=True)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._rd = _Portal(x=gate._cx + 33)
            gate.update(ctx)
        sent = self._sent_deg(ctx)
        self.assertGreaterEqual(int(round(abs(sent) / 0.2336)), 8,
                                "抬升后必须 ≥ dead_zone_px 拖动像素，绝不静默丢包")
        self.assertAlmostEqual(sent, (8 + 0.1) * 0.2336, places=3,
                               msg="抬升目标 = (dz+0.1)×deg_per_px")
        self.assertEqual(gate._phase, gate.ALIGN, "33px 仍大于有效死区 → 继续对准")
        self.assertFalse(any("准心已对上大门" in str(c) for c in ctx.log.call_args_list),
                         "抬高后的这一拍不能误判已对上（33px > eff_dead）")

    def test_align_guard_near_dead_zone_goes_straight_to_walk(self):
        """② +33px @ 35px/°：有效死区 ≥33px ⇒ 直接 WALK，不震荡不空转。"""
        cfg = self._gate_cfg(px_per_deg=35.0, align_deadband_guard_enabled=True)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._rd = _Portal(x=gate._cx + 33)
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.WALK)
        ctx.motion.turn_deg.assert_not_called()
        self.assertTrue(any("≤ 35px" in str(c) for c in ctx.log.call_args_list),
                        "ppd=35 的有效死区必须是 35px（规格数字）")

    def test_align_guard_switch_off_keeps_raw_angle(self):
        """③ D006：`align_deadband_guard_enabled=False` ⇒ 仍发原始 33/20.4≈1.62°。"""
        cfg = self._gate_cfg(px_per_deg=20.4, align_deadband_guard_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._rd = _Portal(x=gate._cx + 33)
            gate.update(ctx)
        sent = self._sent_deg(ctx)
        self.assertAlmostEqual(sent, 33.0 / 20.4, places=3,
                               msg="开关关掉必须逐字节回到旧行为（不抬升）")
        self.assertLess(int(round(abs(sent) / 0.2336)), 8,
                        "旧行为的 1.62° 正是会被硬件死区丢弃的值")

    # ---------------- P0-2：穿门三处时序 ----------------
    def test_finish_walk_stops_w_before_confirm(self):
        """④a 开图确认前必须先松 W（顺序 stop → confirm）。"""
        events = []
        ctx = self._gate_ctx()
        ctx.motion = Mock()
        ctx.motion.stop = Mock(side_effect=lambda: events.append("stop"))
        gate = self._new_gate(self._gate_cfg(), ctx)
        gate._phase = gate.WALK

        def _confirm(*args, **kwargs):
            events.append("confirm")
            return None
        with patch("core.nav.confirm_player", side_effect=_confirm):
            self.assertEqual(
                gate._finish_walk(ctx, {"verify_player": True,
                                        "stop_walk_before_confirm_enabled": True},
                                  why_lost=True, area=0),
                "Explore")
        self.assertEqual(events, ["stop", "confirm"],
                         "必须先松 W 再 confirm_player（开图期间不许移动）")
        self.assertIsNone(gate._last_cmd, "松手后下一拍必须重发 move(forward=1)")

    def test_finish_walk_switch_off_never_stops(self):
        """④b D006：`stop_walk_before_confirm_enabled=False` ⇒ 不调 stop。"""
        ctx = self._gate_ctx()
        ctx.motion = Mock()
        gate = self._new_gate(self._gate_cfg(), ctx)
        gate._phase = gate.WALK
        with patch("core.nav.confirm_player", return_value=None):
            self.assertEqual(
                gate._finish_walk(ctx, {"verify_player": True,
                                        "stop_walk_before_confirm_enabled": False},
                                  why_lost=True, area=0),
                "Explore")
        ctx.motion.stop.assert_not_called()

    def test_seek_settle_sleeps_regrabs_and_rechecks(self):
        """⑤ SEEK 刚转过：等 `seek_settle_sec` + 重抓帧；门一出现就切 ALIGN 不盲转。"""
        cfg = self._gate_cfg(seek_settle_sec=0.25)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.SEEK
            gate._just_turned = True
            gate._rd = _Portal(x=gate._cx)
            with patch("tasks.states.time.sleep") as sleep:
                gate.update(ctx)
            self.assertTrue(sleep.called, "刚转过必须等画面稳定")
            self.assertEqual(sleep.call_args[0][0], 0.25)
        ctx.grab.assert_called_once()
        self.assertEqual(gate._phase, gate.ALIGN, "新帧已有门 ⇒ 本拍切 ALIGN")
        ctx.motion.turn_deg.assert_not_called()

    def test_seek_settle_zero_restores_old_behaviour(self):
        """⑤b D006：`seek_settle_sec=0.0` ⇒ 不 sleep、不重抓、不盲转。"""
        cfg = self._gate_cfg(seek_settle_sec=0.0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.SEEK
            gate._just_turned = True
            gate._rd = _Portal(x=gate._cx)
            with patch("tasks.states.time.sleep") as sleep:
                gate.update(ctx)
            sleep.assert_not_called()
        ctx.grab.assert_not_called()
        self.assertEqual(gate._phase, gate.ALIGN)

    def test_walk_lost_hold_reappears_cancels_finish(self):
        """⑥a 蓝带消失达 lost_need：保持等待；门重新出现 ⇒ 取消收口继续 WALK。"""
        cfg = self._gate_cfg(lost_hold_sec=0.75)
        fake_mono = [5.0]
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.monotonic",
                      side_effect=lambda: fake_mono[0]), \
                patch("tasks.states.time.sleep",
                      side_effect=lambda s: fake_mono.__setitem__(0,
                                                                  fake_mono[0] + s)), \
                patch("core.nav.confirm_player") as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(readings=[
                dict(found=False, area=0),
                dict(found=True, area=9000, center=(gate._cx, 540))])
            self.assertIsNone(gate.update(ctx))
        self.assertEqual(gate._phase, gate.WALK)
        self.assertEqual(gate._lost, 0)
        self.assertEqual(gate._lost_mono_t0, 0.0)
        self.assertFalse(confirm.called, "门只是短暂抖动 ⇒ 绝不提前开图确认")
        self.assertGreater(fake_mono[0], 5.0,
                           "至少要在 hold 窗内轮询过一次，不能一拍都不等")
        self.assertTrue(ctx.motion.move.called, "继续走：必须保持 W")

    def test_walk_lost_hold_finishes_in_same_tick(self):
        """⑥b 持续消失满 `lost_hold_sec` ⇒ 同一拍进 `_finish_walk`。"""
        cfg = self._gate_cfg(lost_hold_sec=0.75, verify_player=True)
        fake_mono = [5.0]
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.monotonic",
                      side_effect=lambda: fake_mono[0]), \
                patch("tasks.states.time.sleep",
                      side_effect=lambda s: fake_mono.__setitem__(0,
                                                                  fake_mono[0] + s)), \
                patch("core.nav.confirm_player", return_value=None) as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(found=False)
            self.assertEqual(gate.update(ctx), "Explore")
        self.assertEqual(confirm.call_count, 1, "满 hold 后本拍就收口，不拖下一拍")
        self.assertGreaterEqual(fake_mono[0], 5.75)

    def test_walk_lost_hold_zero_no_wait(self):
        """⑥c D006：`lost_hold_sec=0.0` ⇒ 不等待，按 lost_need 拍直接收口。"""
        cfg = self._gate_cfg(lost_hold_sec=0.0, verify_player=True)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.sleep") as sleep, \
                patch("core.nav.confirm_player", return_value=None):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(found=False)
            self.assertEqual(gate.update(ctx), "Explore")
        sleep.assert_not_called()

    # ---------------- b38：穿门单向锁（2026-12-11 过夜 21 局） ----------------
    def test_b38_sign_flip_locks_forward_no_reverse_turn(self):
        """反侧跳变 +31→-245：锁单向前进，绝不再发反向 turn_deg。"""
        cfg = self._gate_cfg(
            walk_commit_enabled=True, walk_commit_hold_sec=0.9,
            walk_commit_min_forward_sec=0.45, walk_commit_flip_px=120.0,
            walk_commit_min_frames=1, verify_player=True,
            handoff_double_confirm=False)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("core.nav.confirm_player", return_value=True) as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._walk_seen_frames = 1
            gate._walk_prev_off = 31.0
            gate._walk_prev_area = 130000
            gate._rd = _Portal(x=gate._cx - 245, area=17000)
            self.assertIsNone(gate.update(ctx))
            self.assertTrue(gate._walk_commit, "反侧跳变必须锁穿门")
            ctx.motion.turn_deg.assert_not_called()
            self.assertTrue(ctx.motion.move.called, "锁门后仍要保持 W")
            self.clock += 1.0
            self.assertEqual(gate.update(ctx), "Explore")
        confirm.assert_called_once()
        ctx.motion.turn_deg.assert_not_called()

    def test_b38_area_drop_locks_forward_no_reverse_turn(self):
        """门面积 130k→50k（同侧 +20px）：面积骤降也锁前进，不追残影。"""
        cfg = self._gate_cfg(
            walk_commit_enabled=True, walk_commit_hold_sec=0.9,
            walk_commit_min_forward_sec=0.45, walk_commit_area_drop_ratio=0.5,
            walk_commit_min_area=20000.0, walk_commit_min_frames=1,
            verify_player=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._walk_seen_frames = 1
            gate._walk_prev_off = 20.0
            gate._walk_prev_area = 130000
            gate._rd = _Portal(x=gate._cx + 20, area=50000)
            self.assertIsNone(gate.update(ctx))
        self.assertTrue(gate._walk_commit, "面积骤降必须锁穿门")
        ctx.motion.turn_deg.assert_not_called()
        self.assertTrue(ctx.motion.move.called)

    def test_b38_switch_off_restores_reverse_servo(self):
        """D006：`walk_commit_enabled=False` ⇒ 旧行为，-245px 仍发反向修正。"""
        cfg = self._gate_cfg(
            walk_commit_enabled=False, verify_player=False, walk_servo_every=0.0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._walk_seen_frames = 1
            gate._walk_prev_off = 31.0
            gate._walk_prev_area = 130000
            gate._rd = _Portal(x=gate._cx - 245, area=17000)
            self.assertIsNone(gate.update(ctx))
        self.assertFalse(gate._walk_commit)
        self.assertLess(ctx.motion.turn_deg.call_args[0][0], 0.0,
                        "旧行为必须复现反向追门")

    def test_b38_config_defaults(self):
        """b38 生产默认值（防“加了键但没接线”）。"""
        eg = config.ENTER_GATE
        self.assertTrue(eg["walk_commit_enabled"])
        self.assertEqual(eg["walk_commit_min_frames"], 1)
        self.assertAlmostEqual(eg["walk_commit_hold_sec"], 0.9)
        self.assertAlmostEqual(eg["walk_commit_flip_px"], 120.0)
        self.assertAlmostEqual(eg["walk_commit_area_drop_ratio"], 0.5)
        self.assertEqual(eg["align_dead_px"], 20)
        self.assertAlmostEqual(eg["align_max_step_deg"], 15.0)

    # ---------------- P0-3：室外自动重拉 EntryNode ----------------
    @staticmethod
    def _recover_ctx(**kw):
        """b21 兜底测试同款最小 ctx + b24 新字段（默认"准备房间已耗尽"）。"""
        from core.interact import InteractPolicy
        pol = InteractPolicy(log=None)
        pol.poll_pickup = lambda *a, **k: False
        ctx = SimpleNamespace(
            log=Mock(), inp=Mock(), motion=Mock(), quota=None, strict=False,
            record_intent=Mock(), frame=object(), grab=Mock(return_value=object()),
            perceive=Mock(),
            cap=SimpleNamespace(quarantined=False),
            entry_node_done=False, entry_node_ever_run=True,
            entry_node_requested=False, entry_node_pending=False,
            entry_node_controller=Mock(), entry_just_finished=False,
            _explore_gate_f_at=0.0, _explore_indoor_probe_at=0.0,
            _explore_indoor_probes=6,
            _entry_failed_at=0.0, _entry_outdoor_reentry_count=0,
            _nav_player_seen_at=0.0, _last_nav_player_at=0.0,
            _explore_nav_player_probes=0,
            interact_policy=pol, backpack_peak=None, gate_pending=False,
            evacuating=False, evac_clicked_t=0.0,
            initial_walk_done=True, initial_walk_t0=None,
            stall=None, q_loot_badge=None,
            badge=lambda: {"found": False},
            guide_ok=lambda: False, push_locked=lambda: False)
        for key, value in kw.items():
            setattr(ctx, key, value)
        return ctx

    def _outdoor_readers(self):
        return {
            "map_reader": _StaticReader(
                dict(found=True, player={"center": (1200.0, 180.0), "n": 1},
                     view="myloc")),
            "panel_reader": _StaticReader(dict(found=False)),
            "landmarks": _StaticReader(dict(found=True, center=(500, 500))),
        }

    def test_nav_brain_read0_records_player_seen_on_ctx(self):
        """⑦a `NavBrain.READ0` 读到 player ⇒ 写 `ctx._nav_player_seen_at`（零额外开图）。"""
        from core.nav import NavBrain
        brain = NavBrain(cfg=dict(config.NAV, open_wait=0.0, min_gap=0.0))
        brain.reset()
        self.assertEqual(brain.last_player_seen_at, 0.0, "reset 必须清零")
        brain.phase = NavBrain.READ0
        brain.t0 = 0.0
        ctx = SimpleNamespace(frame=None, motion=Mock(), inp=Mock(), log=Mock(),
                              stall=None, cap=SimpleNamespace(quarantined=False),
                              quota=None, strict=False, record_intent=Mock())
        with patch.object(brain, "_wait_map", return_value=True), \
                patch.object(brain, "_read_map", return_value=dict(
                    found=True, player={"center": (1, 2)}, chests=[], rooms=[])), \
                patch.object(brain, "_close_map", return_value=True), \
                patch.object(brain, "_pick_target", return_value=None):
            handled, _note = brain.tick(ctx, 42.0, Mock(return_value=True))
        self.assertTrue(handled)
        self.assertEqual(ctx._nav_player_seen_at, 42.0)
        self.assertEqual(brain.last_player_seen_at, 42.0)

    def test_nav_player_signal_probes_outdoor_and_returns_entry_node(self):
        """⑦b 准备房间耗尽 max_probes=6 也不阻断：NavBrain 信号 → 同拍重返 EntryNode。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx = self._recover_ctx(
                _nav_player_seen_at=self.clock - 3.0,
                _explore_gate_f_at=0.0)
            ctx.perceive.return_value = SimpleNamespace(
                door=dict(present=False, kind="", active=False,
                          icon_bright=0.0, ring_bright=0.0, kind_score=0.0),
                guides=[], prep={"prep": False}, settings_page={"found": False},
                hp={"found": False}, backpack_value=None,
                eye={"found": False}, arrow={"found": False},
                nav_button={"found": False}, radar_present=False,
                ui_mode={"mode": "in_raid"})
            state = Explore()
            state._recover_readers = self._outdoor_readers()
            with patch("core.nav.open_map", return_value=True), \
                    patch("core.nav.close_map", return_value=True), \
                    patch("core.nav.map_is_open", return_value=False):
                out = state.update(ctx)
        self.assertEqual(out, "EntryNode", "确认室外后必须同拍让位给 EntryNode")
        self.assertTrue(ctx.entry_node_requested)
        self.assertIsNone(ctx.entry_node_controller, "重拉前必须清掉旧控制器")
        self.assertEqual(ctx._entry_outdoor_reentry_count, 1)
        self.assertEqual(ctx._explore_nav_player_probes, 1)
        self.assertEqual(ctx._explore_indoor_probes, 6,
                         "nav_player 走独立账本，绝不能消耗已耗尽的室内探图额度")
        self.assertTrue(ctx.inp.right_click.called, "重启节点前要补奔跑态")

    def test_outdoor_reentry_bounds_cooldown_and_extract_threshold(self):
        """⑧ 有界次数 / 失败冷却 / 撤离阈值：任一不满足都不重拉。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            cases = {
                "max_reached": dict(_entry_outdoor_reentry_count=2),
                "cooldown": dict(_entry_failed_at=self.clock - 3.0),
                "peak_over_threshold": dict(_peak=config.EXTRACT_VALUE_THRESHOLD),
            }
            for name, extra in cases.items():
                with self.subTest(case=name):
                    ctx = self._recover_ctx(
                        _nav_player_seen_at=self.clock - 3.0,
                        _explore_gate_f_at=0.0, **extra)
                    state = Explore()
                    state._recover_readers = self._outdoor_readers()
                    if "_peak" in extra:
                        state._peak = extra["_peak"]
                    open_map = Mock(return_value=True)
                    with patch("core.nav.open_map", open_map), \
                            patch("core.nav.close_map", return_value=True):
                        self.assertFalse(
                            state._try_recover_indoor_entry(ctx, self.clock))
                    self.assertFalse(ctx.entry_node_requested)
                    self.assertEqual(ctx._entry_outdoor_reentry_count,
                                     2 if name == "max_reached" else 0)
                    open_map.assert_called_once()

    def test_gate_f_never_triggers_outdoor_reentry(self):
        """⑨a 保 b21 语义：`gate_f` 只认室内，绝不因"探到室外"就拉回 EntryNode。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx = self._recover_ctx(_explore_gate_f_at=self.clock - 3.0,
                                    _explore_indoor_probes=0)
            state = Explore()
            state._recover_readers = self._outdoor_readers()
            with patch("core.nav.open_map", return_value=True), \
                    patch("core.nav.close_map", return_value=True):
                self.assertFalse(
                    state._try_recover_indoor_entry(ctx, self.clock))
        self.assertFalse(ctx.entry_node_requested)
        self.assertEqual(ctx._entry_outdoor_reentry_count, 0)
        self.assertEqual(ctx._explore_indoor_probes, 1, "gate_f 仍走 b21 账本")

        # 刚按完大门 F 的 delay 窗口内，即使有 nav_player 也不得抢跑探图。
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx_wait = self._recover_ctx(
                _explore_gate_f_at=self.clock - 0.5,
                _explore_indoor_probes=0,
                _nav_player_seen_at=self.clock - 1.0)
            st_wait = Explore()
            st_wait._recover_readers = self._outdoor_readers()
            open_map = Mock(return_value=True)
            with patch("core.nav.open_map", open_map), \
                    patch("core.nav.close_map", return_value=True):
                self.assertFalse(st_wait._try_recover_indoor_entry(ctx_wait, self.clock))
            open_map.assert_not_called()
            self.assertFalse(ctx_wait.entry_node_requested)

    def test_prepare_enter_resets_b24_cross_round_state(self):
        """⑨b `Prepare.enter` 必须跨局复位 b24 五项计数/信号。"""
        ctx = self._recover_ctx(
            _entry_failed_at=12.0, _entry_outdoor_reentry_count=2,
            _nav_player_seen_at=34.0, _last_nav_player_at=34.0,
            _explore_nav_player_probes=3, _explore_indoor_probes=5,
            _explore_gate_f_at=1.0, _explore_indoor_probe_at=2.0)
        with patch("core.global_route.controller", return_value=Mock()), \
                patch("core.nav.brain", return_value=Mock()), \
                patch("core.nightvision.policy", return_value=Mock()), \
                patch("core.indoor_route.route", return_value=Mock()):
            Prepare().enter(ctx)
        self.assertEqual(ctx._entry_failed_at, 0.0)
        self.assertEqual(ctx._entry_outdoor_reentry_count, 0)
        self.assertEqual(ctx._nav_player_seen_at, 0.0)
        self.assertEqual(ctx._last_nav_player_at, 0.0)
        self.assertEqual(ctx._explore_nav_player_probes, 0)
        self.assertEqual(ctx._explore_indoor_probes, 0)
        self.assertEqual(ctx._explore_gate_f_at, 0.0)
        self.assertEqual(ctx._explore_indoor_probe_at, 0.0)

    def test_outdoor_reentry_d006_switch_off_never_restarts(self):
        """⑩ D006：`explore_outdoor_reentry_enabled=False` ⇒ 玩家信号不触发重拉。"""
        with patch.object(config, "ENTRY_NODE",
                          dict(config.ENTRY_NODE,
                               explore_outdoor_reentry_enabled=False)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx = self._recover_ctx(
                _nav_player_seen_at=self.clock - 3.0,
                _explore_indoor_probe_at=self.clock,   # 定期探图也没到期
                _explore_gate_f_at=0.0)
            state = Explore()
            state._recover_readers = self._outdoor_readers()
            open_map = Mock(return_value=True)
            with patch("core.nav.open_map", open_map), \
                    patch("core.nav.close_map", return_value=True):
                self.assertFalse(
                    state._try_recover_indoor_entry(ctx, self.clock))
        open_map.assert_not_called()
        self.assertFalse(ctx.entry_node_requested)
        self.assertEqual(ctx._entry_outdoor_reentry_count, 0)
        self.assertEqual(ctx._explore_nav_player_probes, 0)

    def test_b24_config_keys_defaults(self):
        """b24 七个 D006 键的生产默认值（防"加了键但没接线"）。"""
        eg = config.ENTER_GATE
        self.assertIs(eg["align_deadband_guard_enabled"], True)
        self.assertIs(eg["stop_walk_before_confirm_enabled"], True)
        self.assertEqual(eg["seek_settle_sec"], 0.25)
        self.assertEqual(eg["lost_hold_sec"], 0.75)
        en = config.ENTRY_NODE
        self.assertIs(en["explore_outdoor_reentry_enabled"], True)
        self.assertEqual(en["explore_outdoor_reentry_max"], 2)
        self.assertEqual(en["explore_outdoor_reentry_cooldown_sec"], 8.0)


class B26EnterGatePrepRecoveryTests(unittest.TestCase):
    """★ 2026-12-06 b26（`journal_20261206_170910.log` 17:09 局）准备房间稳出四修。

    P0-1 PC 初始 px/° + 裁边/面积突变样本过滤 / P0-2 `lost_hold` 边缘残片 /
    P0-3 ALIGN→WALK 清 SEEK 步数 / P0-4 Explore 准备房间指纹重返 EnterGate。
    全部只跑离线桩，不连模拟器、不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                 side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    # ---------------- 公共桩 ----------------
    @staticmethod
    def _gate_cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_mode="px", px_per_deg=35.0,
            pc_px_per_deg=16.0, align_auto_calib=False, align_gain=1.0,
            align_max_step_deg=30.0, align_deadband_guard_enabled=True,
            align_calib_filter_clipped_enabled=True,
            seek_settle_sec=0.0, look_max_steps=11, look_step_deg=35.0,
            # ★ b46：旧语义回归**必须**关掉新开关（D006）。
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
            walk_sec=99.0, walk_servo=True, walk_servo_every=0.0,
            walk_gain=1.0, walk_servo_mode="px", walk_rebreak_off_px=260.0,
            lost_need=2, lost_hold_sec=0.0,
            lost_hold_ignore_edge_enabled=True,
            reset_seek_steps_on_walk_enabled=True,
            stop_walk_before_confirm_enabled=True,
            verify_player=False, max_sec=28.0))
        cfg.update(over)
        return cfg

    @staticmethod
    def _gate_ctx(**over):
        ctx = context(gate_pending=True)
        # ALIGN 守卫 / WALK 伺服会读这两个属性做死区换算；Mock 不设会被 float() 拒绝。
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        for key, value in over.items():
            setattr(ctx, key, value)
        return ctx

    def _new_gate(self, cfg, ctx):
        gate = EnterGate()
        gate.enter(ctx)
        return gate

    @staticmethod
    def _sent_deg(ctx):
        return ctx.motion.turn_deg.call_args[0][0]

    # ---------------- P0-1a：PC 通道初始 px/° ----------------
    def test_p0_1a_pc_channel_uses_pc_ppd_in_align_and_walk(self):
        """① `touch_backend="windows"`：+160px → +10°（ALIGN 与 WALK 伺服同用 16）。"""
        cfg = self._gate_cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            ctx.motion.touch_backend = "windows"
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._rd = _Portal(x=gate._cx + 160)
            gate.update(ctx)
            self.assertAlmostEqual(self._sent_deg(ctx), 10.0, places=3,
                                   msg="PC +160px / 16px/° = +10°（不是 35 的 4.6°）")
            _cmd, _deg = gate._servo_cmd(
                ctx, cfg, {"center": (gate._cx + 160, 540), "area": 9000},
                self.clock)
        self.assertEqual(_cmd, 0.0)
        self.assertAlmostEqual(_deg, 10.0, places=3,
                               msg="WALK 伺服必须同用 pc_px_per_deg=16")

    def test_p0_1a_touch_cfg_windows_and_mumu_d006_keep_35(self):
        """② `touch_cfg={"backend":"windows"}` 同样命中；MuMu/D006 保持 35。"""
        cfg = self._gate_cfg()
        ctx = self._gate_ctx()
        ctx.motion.touch_cfg = {"backend": "windows"}
        gate = self._new_gate(cfg, ctx)
        self.assertEqual(gate._base_px_per_deg(ctx, cfg), 16.0)

        cfg_m = self._gate_cfg()
        ctx_m = self._gate_ctx()
        ctx_m.motion.touch_backend = "minitouch"
        gate_m = self._new_gate(cfg_m, ctx_m)
        self.assertEqual(gate_m._base_px_per_deg(ctx_m, cfg_m), 35.0)
        gate_m._phase = gate_m.ALIGN
        gate_m._rd = _Portal(x=gate_m._cx + 160)
        gate_m.update(ctx_m)
        self.assertAlmostEqual(self._sent_deg(ctx_m), 160.0 / 35.0, places=3,
                               msg="MuMu 通道必须逐字节沿用 35px/°")

        cfg0 = self._gate_cfg(pc_px_per_deg=0.0)
        ctx0 = self._gate_ctx()
        ctx0.motion.touch_backend = "windows"
        gate0 = self._new_gate(cfg0, ctx0)
        self.assertEqual(gate0._base_px_per_deg(ctx0, cfg0), 35.0,
                         "D006：pc_px_per_deg=0.0 必须回退 35px/°")

    # ---------------- P0-1b：裁边/面积突变样本过滤 ----------------
    def test_p0_1b_update_ppd_filters_clipped_and_area_jump_samples(self):
        """③ 贴 ROI 左右边界（≤4px）与面积突变 >1.8× 的样本一律丢弃。"""
        cfg = self._gate_cfg(align_auto_calib=True)
        cases = {
            # ★ b53：PORTAL_ROI 右界 1700→1920，贴右边界的用例跟着挪到 1920（1320+600）。
            "prev_right_clipped": ((1320, 200, 600, 400), (856, 200, 300, 400),
                                   120000, 118000),
            "cur_left_clipped": ((900, 200, 300, 400), (0, 200, 70, 400),
                                 120000, 118000),
            "area_jump": ((900, 200, 300, 400), (856, 200, 300, 400),
                          190000, 60000),
        }
        for name, (pbox, cbox, parea, carea) in cases.items():
            with self.subTest(case=name):
                ctx = self._gate_ctx()
                gate = self._new_gate(cfg, ctx)
                gate._ppd_prev_off = 112.0
                gate._ppd_prev_deg = 8.0
                gate._ppd_prev_box = pbox
                gate._ppd_prev_area = parea
                gate._update_ppd(ctx, cfg, 0,
                                 r=dict(box=cbox, area=carea,
                                        center=(gate._cx, 540)))
                self.assertIsNone(gate._ppd_est, "裁边/面积突变样本必须被丢弃")
                self.assertIsNone(gate._ppd_prev_box, "样本生命周期必须同 prev_deg")
                self.assertIsNone(gate._ppd_prev_area)

    def test_p0_1b_stable_sample_writes_14_and_d006_accepts_clipped(self):
        """④ 未裁边+面积平稳（+8° 移 -112px）写 14.0；D006 关过滤接受裁边样本。"""
        cfg = self._gate_cfg(align_auto_calib=True)
        ctx = self._gate_ctx()
        gate = self._new_gate(cfg, ctx)
        gate._ppd_prev_off = 112.0
        gate._ppd_prev_deg = 8.0
        gate._ppd_prev_box = (900, 200, 300, 400)
        gate._ppd_prev_area = 120000
        gate._update_ppd(ctx, cfg, 0,
                         r=dict(box=(856, 200, 300, 400), area=118000,
                                center=(gate._cx, 540)))
        self.assertAlmostEqual(gate._ppd_est, 14.0, places=3)

        cfg_off = self._gate_cfg(align_auto_calib=True,
                                 align_calib_filter_clipped_enabled=False)
        ctx2 = self._gate_ctx()
        gate2 = self._new_gate(cfg_off, ctx2)
        gate2._ppd_prev_off = 112.0
        gate2._ppd_prev_deg = 8.0
        gate2._ppd_prev_box = (1100, 200, 600, 400)
        gate2._ppd_prev_area = 120000
        gate2._update_ppd(ctx2, cfg_off, 0,
                          r=dict(box=(856, 200, 300, 400), area=118000,
                                 center=(gate2._cx, 540)))
        self.assertAlmostEqual(gate2._ppd_est, 14.0, places=3,
                               msg="D006 关掉过滤必须回到旧行为（接受裁边样本）")

    # ---------------- P0-2：lost_hold 极边缘残片 ----------------
    def test_p0_2_edge_fragment_does_not_cancel_finish(self):
        """⑤ 边缘残片（x=333、off=-627 > 260）不取消收口，走完 0.75s 正常确认。"""
        cfg = self._gate_cfg(lost_hold_sec=0.75, verify_player=True)
        fake_mono = [5.0]
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.monotonic",
                      side_effect=lambda: fake_mono[0]), \
                patch("tasks.states.time.sleep",
                      side_effect=lambda s: fake_mono.__setitem__(
                          0, fake_mono[0] + s)), \
                patch("core.nav.confirm_player", return_value=None) as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(found=False, readings=[
                dict(found=False, area=0),
                dict(found=True, area=7866, center=(333, 540)),
                dict(found=True, area=7902, center=(333, 540))])
            self.assertEqual(gate.update(ctx), "Explore")
        self.assertEqual(confirm.call_count, 1,
                         "边缘残片不许取消收口；满 hold 后必须正常 confirm_player")
        self.assertEqual(gate._phase, gate.WALK, "不许因残片切回 ALIGN")
        self.assertGreaterEqual(fake_mono[0], 5.75)

    def test_p0_2_front_door_cancels_hold_and_keeps_walking(self):
        """⑥ 正前方真门（off=+20 ≤ 260）正常取消收口继续 WALK。"""
        cfg = self._gate_cfg(lost_hold_sec=0.75, verify_player=True)
        fake_mono = [5.0]
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.monotonic",
                      side_effect=lambda: fake_mono[0]), \
                patch("tasks.states.time.sleep",
                      side_effect=lambda s: fake_mono.__setitem__(
                          0, fake_mono[0] + s)), \
                patch("core.nav.confirm_player") as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(readings=[
                dict(found=False, area=0),
                dict(found=True, area=200000,
                     center=(gate._cx + 20, 540))])
            self.assertIsNone(gate.update(ctx))
        confirm.assert_not_called()
        self.assertEqual(gate._phase, gate.WALK)
        self.assertEqual(gate._lost, 0)
        self.assertTrue(ctx.motion.move.called, "真门重现 ⇒ 继续按 W")

    def test_p0_2_d006_edge_restores_old_rebreak(self):
        """⑦ D006：`lost_hold_ignore_edge_enabled=False` ⇒ 边缘蓝块照样取消收口+急刹。"""
        cfg = self._gate_cfg(lost_hold_sec=0.75, verify_player=True,
                             lost_hold_ignore_edge_enabled=False)
        fake_mono = [5.0]
        with patch.object(config, "ENTER_GATE", cfg), \
                patch("tasks.states.time.monotonic",
                      side_effect=lambda: fake_mono[0]), \
                patch("tasks.states.time.sleep",
                      side_effect=lambda s: fake_mono.__setitem__(
                          0, fake_mono[0] + s)), \
                patch("core.nav.confirm_player") as confirm:
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.WALK
            gate._walk_t0 = self.clock - 1.0
            gate._lost = 1
            gate._lost_mono_t0 = 5.0
            gate._rd = _Portal(readings=[
                dict(found=False, area=0),
                dict(found=True, area=7866, center=(333, 540))])
            self.assertIsNone(gate.update(ctx))
        confirm.assert_not_called()
        self.assertEqual(gate._phase, gate.ALIGN, "D006：必须复现旧的急刹回 ALIGN")
        self.assertTrue(ctx.motion.stop.called)
        self.assertTrue(any("停步重新对准" in str(c)
                            for c in ctx.log.call_args_list))

    # ---------------- P0-3：ALIGN→WALK 清 SEEK 步数 ----------------
    def test_p0_3_align_to_walk_resets_seek_steps_both_paths(self):
        """⑧ 达标路与 `align_max_ticks` 兜底路：`_steps` 都必须清零。"""
        cfg = self._gate_cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._steps = 11
            gate._rd = _Portal(x=gate._cx)
            gate.update(ctx)
            self.assertEqual(gate._phase, gate.WALK)
            self.assertEqual(gate._steps, 0)

            ctx2 = self._gate_ctx()
            gate2 = self._new_gate(cfg, ctx2)
            gate2._phase = gate2.ALIGN
            gate2._steps = 11
            gate2._align_ticks = 40
            gate2._rd = _Portal(x=gate2._cx + 500)
            gate2.update(ctx2)
            self.assertEqual(gate2._phase, gate2.WALK)
            self.assertEqual(gate2._steps, 0)

    def test_p0_3_d006_keeps_old_seek_steps(self):
        """⑨ D006：`reset_seek_steps_on_walk_enabled=False` ⇒ 保持旧值 11。"""
        cfg = self._gate_cfg(reset_seek_steps_on_walk_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._steps = 11
            gate._rd = _Portal(x=gate._cx)
            gate.update(ctx)
            self.assertEqual(gate._phase, gate.WALK)
            self.assertEqual(gate._steps, 11)

            ctx2 = self._gate_ctx()
            gate2 = self._new_gate(cfg, ctx2)
            gate2._phase = gate2.ALIGN
            gate2._steps = 11
            gate2._align_ticks = 40
            gate2._rd = _Portal(x=gate2._cx + 500)
            gate2.update(ctx2)
            self.assertEqual(gate2._phase, gate2.WALK)
            self.assertEqual(gate2._steps, 11)

    # ---------------- P0-4：Explore 准备房间指纹重返 EnterGate ----------------
    def _prep_ctx(self, **kw):
        from core.interact import InteractPolicy
        pol = InteractPolicy(log=None)
        pol.poll_pickup = lambda *a, **k: False
        ctx = SimpleNamespace(
            log=Mock(), inp=Mock(), motion=Mock(), quota=None, strict=False,
            record_intent=Mock(), frame=object(),
            grab=Mock(return_value=object()),
            cap=SimpleNamespace(quarantined=False),
            entry_node_done=False, entry_node_ever_run=True,
            entry_node_requested=False, entry_node_pending=False,
            entry_node_controller=Mock(), entry_just_finished=False,
            _explore_gate_f_at=0.0,
            _explore_indoor_probe_at=self.clock - 16.0,
            _explore_indoor_probes=0,
            _entry_failed_at=0.0, _entry_outdoor_reentry_count=0,
            _nav_player_seen_at=0.0, _last_nav_player_at=0.0,
            _explore_nav_player_probes=0,
            _explore_prep_reentry_count=0, _explore_prep_reentry_at=0.0,
            _explore_prep_reentry_pending=False,
            interact_policy=pol, backpack_peak=None, gate_pending=False,
            evacuating=False, evac_clicked_t=0.0,
            initial_walk_done=True, initial_walk_t0=None,
            stall=None, q_loot_badge=None, perceive=Mock(),
            badge=lambda: {"found": False},
            guide_ok=lambda: False, push_locked=lambda: False)
        for key, value in kw.items():
            setattr(ctx, key, value)
        return ctx

    @staticmethod
    def _prep_readers():
        return {
            "map_reader": _StaticReader(dict(found=True, player=None,
                                             view="myloc")),
            "panel_reader": _StaticReader(dict(found=False)),
            "landmarks": _StaticReader(dict(found=False)),
        }

    @staticmethod
    def _raid_percept(prep=False):
        return SimpleNamespace(
            door=dict(present=False, kind="", active=False, icon_bright=0.0,
                      ring_bright=0.0, kind_score=0.0),
            guides=[], prep={"prep": prep}, settings_page={"found": False},
            hp={"found": False}, backpack_value=None,
            eye={"found": False}, arrow={"found": False},
            nav_button={"found": False}, radar_present=False,
            ui_mode={"mode": "in_raid"})

    def test_p0_4a_prep_fingerprint_returns_entergate_same_tick(self):
        """⑩ 定期探图命中 `map=True player=None panel=False` ⇒ 同拍让位 EnterGate。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx = self._prep_ctx()
            ctx.perceive.return_value = self._raid_percept()
            state = Explore()
            state._recover_readers = self._prep_readers()
            with patch("core.nav.open_map", return_value=True) as open_map, \
                    patch("core.nav.close_map", return_value=True):
                out = state.update(ctx)
        self.assertEqual(out, "EnterGate", "探到准备房间指纹必须同拍重返穿门")
        open_map.assert_called_once()
        self.assertTrue(ctx.gate_pending, "EnterGate 的触发凭据")
        self.assertTrue(ctx.entry_node_requested, "EntryNode 必须让位、不许抢跑")
        self.assertFalse(ctx.entry_node_pending)
        self.assertIsNone(ctx.entry_node_controller, "旧控制器必须清掉")
        self.assertEqual(ctx._explore_prep_reentry_count, 1)
        self.assertEqual(ctx._explore_prep_reentry_at, self.clock)
        self.assertFalse(ctx._explore_prep_reentry_pending, "pending 只消费一次")
        self.assertEqual(ctx._explore_indoor_probes, 1)
        self.assertTrue(any("仍在准备房间" in str(c)
                            for c in ctx.log.call_args_list))
        ctx.motion.stop.assert_called_once()

    def test_p0_4a_gate_f_or_prep_hold_never_reenters(self):
        """⑪ `gate_f` 触发与 `_prep_hold=True` 都绝不重返 EnterGate。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            ctx = self._prep_ctx(_explore_gate_f_at=self.clock - 3.0)
            state = Explore()
            state._recover_readers = self._prep_readers()
            with patch("core.nav.open_map", return_value=True), \
                    patch("core.nav.close_map", return_value=True):
                self.assertFalse(
                    state._try_recover_indoor_entry(ctx, self.clock))
            self.assertFalse(ctx.entry_node_requested)
            self.assertEqual(ctx._explore_prep_reentry_count, 0)

            ctx2 = self._prep_ctx()
            ctx2.perceive.return_value = self._raid_percept(prep=True)
            state2 = Explore()
            state2._recover_readers = self._prep_readers()
            open_map = Mock(return_value=True)
            with patch("core.nav.open_map", open_map), \
                    patch("core.nav.close_map", return_value=True):
                self.assertIsNone(state2.update(ctx2))
            open_map.assert_not_called()
            self.assertEqual(ctx2._explore_prep_reentry_count, 0)
            self.assertFalse(ctx2.gate_pending)

    def test_p0_4b_bounds_cooldown_threshold_and_d006(self):
        """⑫ 上限 / 冷却（重返或失败） / 撤离阈值 / D006 关闭都不重返。"""
        with patch.object(config, "ENTRY_NODE", dict(config.ENTRY_NODE)), \
                patch.object(config, "GLOBAL_ROUTE",
                             dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  enabled=True)):
            cases = {
                "max_reached": dict(_explore_prep_reentry_count=2),
                "cooldown_since_reentry": dict(
                    _explore_prep_reentry_at=self.clock - 3.0),
                "cooldown_since_failure": dict(
                    _entry_failed_at=self.clock - 3.0),
                "peak_over_threshold": dict(),
            }
            for name, extra in cases.items():
                with self.subTest(case=name):
                    ctx = self._prep_ctx(**extra)
                    state = Explore()
                    state._recover_readers = self._prep_readers()
                    if name == "peak_over_threshold":
                        state._peak = config.EXTRACT_VALUE_THRESHOLD
                    with patch("core.nav.open_map", return_value=True), \
                            patch("core.nav.close_map", return_value=True):
                        self.assertFalse(
                            state._try_recover_indoor_entry(ctx, self.clock))
                    self.assertFalse(ctx.entry_node_requested)
                    self.assertFalse(ctx._explore_prep_reentry_pending)
                    self.assertEqual(
                        ctx._explore_prep_reentry_count,
                        2 if name == "max_reached" else 0)

            cfg_off = dict(config.ENTER_GATE,
                           explore_prep_reentry_enabled=False)
            with patch.object(config, "ENTER_GATE", cfg_off), \
                    patch.object(config, "ENTRY_NODE",
                                 dict(config.ENTRY_NODE)), \
                    patch.object(config, "GLOBAL_ROUTE",
                                 dict(getattr(config, "GLOBAL_ROUTE", {}) or {},
                                      enabled=True)):
                ctx_off = self._prep_ctx()
                state_off = Explore()
                state_off._recover_readers = self._prep_readers()
                with patch("core.nav.open_map", return_value=True), \
                        patch("core.nav.close_map", return_value=True):
                    self.assertFalse(
                        state_off._try_recover_indoor_entry(ctx_off,
                                                           self.clock))
                self.assertFalse(ctx_off.entry_node_requested)
                self.assertEqual(ctx_off._explore_prep_reentry_count, 0)
                self.assertFalse(ctx_off._explore_prep_reentry_pending)
                self.assertFalse(ctx_off.gate_pending)

    def test_p0_4b_prepare_enter_resets_prep_reentry_state(self):
        """⑬ `Prepare.enter` 跨局复位三项准备房间重返计数/信号。"""
        ctx = self._prep_ctx(_explore_prep_reentry_count=2,
                             _explore_prep_reentry_at=55.0,
                             _explore_prep_reentry_pending=True)
        with patch("core.global_route.controller", return_value=Mock()), \
                patch("core.nav.brain", return_value=Mock()), \
                patch("core.nightvision.policy", return_value=Mock()), \
                patch("core.indoor_route.route", return_value=Mock()):
            Prepare().enter(ctx)
        self.assertEqual(ctx._explore_prep_reentry_count, 0)
        self.assertEqual(ctx._explore_prep_reentry_at, 0.0)
        self.assertFalse(ctx._explore_prep_reentry_pending)

    # ---------------- 配置默认值钉子 ----------------
    def test_b26_config_keys_defaults(self):
        """⑭ b26 七个 D006 键的生产默认值（防"加了键但没接线"）。"""
        eg = config.ENTER_GATE
        self.assertEqual(eg["pc_px_per_deg"], 16.0)
        self.assertIs(eg["align_calib_filter_clipped_enabled"], True)
        self.assertIs(eg["lost_hold_ignore_edge_enabled"], True)
        self.assertIs(eg["reset_seek_steps_on_walk_enabled"], True)
        self.assertIs(eg["explore_prep_reentry_enabled"], True)
        self.assertEqual(eg["explore_prep_reentry_max"], 2)
        self.assertEqual(eg["explore_prep_reentry_cooldown_sec"], 12.0)


class B32EnterGatePingPongTests(unittest.TestCase):
    """★ 2026-12-07 b32 P0-2（`journal_20261207_115303.log` L278-314）。

    WGC 取帧 <5ms 暴露三处 ALIGN/SEEK 抖动：
      ① ALIGN 首帧 not found 在 `_settle_align` 之前就回 SEEK（转向还没走完）；
      ② 单帧遮挡 / 闪光抖动 1 拍即弃对准；
      ③ ALIGN 刚 -30° 对左，丢门后 SEEK 永远 +35° ⇒ 左右 ping-pong 7 次。
    三把 D006 闸：align_settle_before_lost_enabled / align_lost_grace_ticks /
    seek_follow_last_turn_dir_enabled。全部离线桩，不连模拟器、不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    # ---------------- 公共桩 ----------------
    @staticmethod
    def _gate_cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_settle_tol=4.0, align_settle_poll=0.05,
            align_mode="px", px_per_deg=35.0, pc_px_per_deg=16.0,
            align_auto_calib=False, align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True,
            align_calib_filter_clipped_enabled=True,
            align_settle_before_lost_enabled=True,
            align_lost_grace_ticks=2,
            # ★ b46：旧语义回归**必须**关掉新开关（D006）。
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
            seek_follow_last_turn_dir_enabled=True,
            seek_settle_sec=0.0, look_max_steps=11, look_step_deg=35.0,
            walk_sec=99.0, walk_servo=True, walk_servo_every=0.0,
            walk_gain=1.0, walk_servo_mode="px", walk_rebreak_off_px=260.0,
            lost_need=2, lost_hold_sec=0.0,
            lost_hold_ignore_edge_enabled=True,
            reset_seek_steps_on_walk_enabled=True,
            stop_walk_before_confirm_enabled=True,
            verify_player=False, max_sec=28.0))
        cfg.update(over)
        return cfg

    @staticmethod
    def _gate_ctx(**over):
        ctx = context(gate_pending=True)
        # ALIGN 守卫 / WALK 伺服会读这两个属性做死区换算；Mock 不设会被 float() 拒绝。
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        for key, value in over.items():
            setattr(ctx, key, value)
        return ctx

    def _new_gate(self, cfg, ctx):
        gate = EnterGate()
        gate.enter(ctx)
        return gate

    @staticmethod
    def _sent_deg(ctx):
        return ctx.motion.turn_deg.call_args[0][0]

    # ---------------- 配置默认值 / 红线 ----------------
    def test_config_defaults_and_red_lines_intact(self):
        eg = config.ENTER_GATE
        self.assertIs(eg["align_settle_before_lost_enabled"], True)
        self.assertEqual(int(eg["align_lost_grace_ticks"]), 2)
        self.assertIs(eg["seek_follow_last_turn_dir_enabled"], True)
        it = config.INTERACT
        self.assertAlmostEqual(float(it["chest_post_pickup_wait_sec"]), 6.5, places=6)
        self.assertEqual(int(it["loot_max_ticks"]), 320)
        self.assertAlmostEqual(float(it["chest_blacklist_sec"]), 75.0, places=6)
        self.assertAlmostEqual(float(it["chest_blacklist_px"]), 45.0, places=6)
        self.assertEqual(int(eg["explore_prep_reentry_max"]), 2)
        self.assertAlmostEqual(float(eg["explore_prep_reentry_cooldown_sec"]), 12.0,
                               places=6)

    # ---------------- P0-2①：丢门前先等转向稳定 ----------------
    def test_align_settles_before_lost_and_switch_off_drops_immediately(self):
        """首帧 unsettled found=False → 先 `_settle_align`；稳定后门回来 ⇒ 留 ALIGN。"""
        cfg = self._gate_cfg(align_settle_sec=0.20,
                             align_settle_before_lost_enabled=True)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._just_turned = True
            x = gate._cx + 100
            gate._rd = _Portal(readings=[
                {"found": False, "area": 0},                        # 本拍首读（unsettled）
                {"found": True, "area": 9000, "center": (x, 540)},  # settle 第 1 读
                {"found": True, "area": 9000, "center": (x, 540)},  # settle 稳定
            ], x=x)
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.ALIGN, "稳定后门回来了 ⇒ 必须留在 ALIGN")
        self.assertEqual(gate._align_lost_streak, 0)
        self.assertGreaterEqual(ctx.grab.call_count, 2,
                                "丢门前必须先等稳定并重抓帧")
        self.assertAlmostEqual(self._sent_deg(ctx), 100.0 / 35.0, places=3,
                               msg="门回来后继续按偏差对准")

        # D006：settle 开关 False + grace<=1 ⇒ 首帧 not found 立即回 SEEK（一步不等）
        cfg_off = self._gate_cfg(align_settle_sec=0.20,
                                 align_settle_before_lost_enabled=False,
                                 align_lost_grace_ticks=0)
        with patch.object(config, "ENTER_GATE", cfg_off):
            ctx2 = self._gate_ctx()
            gate2 = self._new_gate(cfg_off, ctx2)
            gate2._phase = gate2.ALIGN
            gate2._just_turned = True
            gate2._rd = _Portal(readings=[{"found": False, "area": 0}],
                                x=gate2._cx + 100)
            gate2.update(ctx2)
        self.assertEqual(gate2._phase, gate2.SEEK, "D006：首帧 not found 立即回 SEEK")
        self.assertEqual(ctx2.grab.call_count, 0, "settle 开关 False ⇒ 一步都不等")

    # ---------------- P0-2②：单帧 flicker 宽限 ----------------
    def test_align_one_frame_flicker_grace_and_two_ticks_drop(self):
        cfg = self._gate_cfg(align_lost_grace_ticks=2, align_settle_sec=0.0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._just_turned = False
            x = gate._cx + 120
            gate._rd = _Portal(readings=[
                {"found": False, "area": 0},                        # tick1：1 帧闪丢
                {"found": True, "area": 9000, "center": (x, 540)},  # tick2：门回来
            ], x=x)
            self.assertIsNone(gate.update(ctx))
            self.assertEqual(gate._phase, gate.ALIGN, "宽限第 1 拍必须留在 ALIGN")
            self.assertEqual(gate._align_lost_streak, 1)
            self.assertGreaterEqual(ctx.grab.call_count, 1, "宽限拍必须补抓一帧")
            self.assertIsNone(gate.update(ctx))
            self.assertEqual(gate._phase, gate.ALIGN, "下一拍门回来 ⇒ 不得掉 SEEK")
            self.assertEqual(gate._align_lost_streak, 0)
            self.assertGreater(ctx.motion.turn_deg.call_count, 0, "门回来后继续对准")

            # 连续 2 拍 found=False ⇒ 第 2 拍掉 SEEK
            gate2 = self._new_gate(cfg, self._gate_ctx())
            gate2._phase = gate2.ALIGN
            gate2._just_turned = False
            gate2._rd = _Portal(readings=[{"found": False, "area": 0},
                                          {"found": False, "area": 0}])
            gate2.update(self._gate_ctx())
            self.assertEqual(gate2._align_lost_streak, 1)
            gate2.update(self._gate_ctx())
            self.assertEqual(gate2._phase, gate2.SEEK, "连续 2 拍 not found ⇒ 回 SEEK")

            # D006：grace=0 ⇒ 第 1 拍就回 SEEK
            cfg0 = self._gate_cfg(align_lost_grace_ticks=0, align_settle_sec=0.0)
            with patch.object(config, "ENTER_GATE", cfg0):
                gate3 = self._new_gate(cfg0, self._gate_ctx())
                gate3._phase = gate3.ALIGN
                gate3._just_turned = False
                gate3._rd = _Portal(readings=[{"found": False, "area": 0}])
                gate3.update(self._gate_ctx())
            self.assertEqual(gate3._phase, gate3.SEEK, "D006 grace<=1：1 拍即回 SEEK")
            self.assertEqual(gate3._align_lost_streak, 0)

    # ---------------- P0-2③：SEEK 跟随最近一次 ALIGN 转向方向 ----------------
    def test_align_minus30_then_seek_continues_minus35_no_pingpong(self):
        cfg = self._gate_cfg(px_per_deg=14.2, align_settle_sec=0.0,
                             align_lost_grace_ticks=2,
                             seek_follow_last_turn_dir_enabled=True)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._just_turned = False
            gate._rd = _Portal(x=gate._cx - 426)
            gate.update(ctx)
            self.assertAlmostEqual(self._sent_deg(ctx), -30.0, places=2,
                                   msg="门在 off=-426px ⇒ ALIGN 向左 -30°")
            self.assertAlmostEqual(gate._last_align_deg, -30.0, places=3)
            # 两拍真丢门 → SEEK；方向必须跟随刚才的 -30°（继续向左）
            gate._rd = _Portal(found=False)
            gate.update(ctx)     # 先 settle（settle=0）+ grace 第 1 拍
            gate.update(ctx)     # grace 满 → SEEK
            self.assertEqual(gate._phase, gate.SEEK)
            self.assertEqual(gate._seek_dir, -1.0)
            gate.update(ctx)     # SEEK：找不到门 → -35°
        self.assertAlmostEqual(self._sent_deg(ctx), -35.0, places=3,
                               msg="SEEK 必须继续 -35°，绝不再 +35° 反手 ping-pong")

        # D006：seek_follow=False ⇒ SEEK 仍永远 +35°
        cfg_off = self._gate_cfg(px_per_deg=14.2, align_settle_sec=0.0,
                                 seek_follow_last_turn_dir_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg_off):
            ctx2 = self._gate_ctx()
            gate2 = self._new_gate(cfg_off, ctx2)
            gate2._phase = gate2.ALIGN
            gate2._just_turned = False
            gate2._rd = _Portal(x=gate2._cx - 426)
            gate2.update(ctx2)
            gate2._rd = _Portal(found=False)
            gate2.update(ctx2)
            gate2.update(ctx2)
            self.assertEqual(gate2._phase, gate2.SEEK)
            self.assertEqual(gate2._seek_dir, 1.0)
            gate2.update(ctx2)
        self.assertAlmostEqual(self._sent_deg(ctx2), 35.0, places=3,
                               msg="D006 False：SEEK 永远 +look_step_deg")

    # ---------------- P0-2④：ALIGN→WALK / WALK→ALIGN 复位 ----------------
    def test_align_to_walk_and_walk_rebreak_reset_direction_state(self):
        cfg = self._gate_cfg(align_settle_sec=0.0, align_dead_px=30)
        with patch.object(config, "ENTER_GATE", cfg):
            # ① 对准达标 → WALK：三项全清
            ctx = self._gate_ctx()
            gate = self._new_gate(cfg, ctx)
            gate._phase = gate.ALIGN
            gate._just_turned = False
            gate._seek_dir = -1.0
            gate._last_align_deg = -30.0
            gate._align_lost_streak = 1
            gate._rd = _Portal(x=gate._cx)
            gate.update(ctx)
            self.assertEqual(gate._phase, gate.WALK)
            self.assertEqual(gate._seek_dir, 1.0)
            self.assertEqual(gate._last_align_deg, 0.0)
            self.assertEqual(gate._align_lost_streak, 0)

            # ② align_max_ticks 兜底 → WALK：同样全清
            cfg_t = self._gate_cfg(align_settle_sec=0.0, align_dead_px=30,
                                   align_max_ticks=0)
            with patch.object(config, "ENTER_GATE", cfg_t):
                ctx2 = self._gate_ctx()
                gate2 = self._new_gate(cfg_t, ctx2)
                gate2._phase = gate2.ALIGN
                gate2._seek_dir = -1.0
                gate2._last_align_deg = -30.0
                gate2._align_lost_streak = 1
                gate2._rd = _Portal(x=gate2._cx + 100)
                gate2.update(ctx2)
            self.assertEqual(gate2._phase, gate2.WALK, "超拍兜底必须进 WALK")
            self.assertEqual(gate2._seek_dir, 1.0)
            self.assertEqual(gate2._last_align_deg, 0.0)
            self.assertEqual(gate2._align_lost_streak, 0)

            # ③ WALK 门偏过大 → 回 ALIGN：同样全清
            ctx3 = self._gate_ctx()
            gate3 = self._new_gate(cfg, ctx3)
            gate3._phase = gate3.WALK
            gate3._walk_t0 = self.clock - 1.0
            gate3._seek_dir = -1.0
            gate3._last_align_deg = -30.0
            gate3._align_lost_streak = 1
            gate3._rd = _Portal(x=gate3._cx + 300)
            gate3.update(ctx3)
            self.assertEqual(gate3._phase, gate3.ALIGN, "门偏 >260px 必须停步回 ALIGN")
            self.assertEqual(gate3._seek_dir, 1.0)
            self.assertEqual(gate3._last_align_deg, 0.0)
            self.assertEqual(gate3._align_lost_streak, 0)


def _joined_logs(ctx):
    """把 Mock 日志拼成一段文本（断言用；忽略非字符串/空参数）。"""
    return "\n".join(str(c.args[0]) for c in ctx.log.call_args_list if c.args)


class B37PortalUnionTests(unittest.TestCase):
    """★ 2026-12-07 b37 P0-1：`PortalReader` 分裂块并集中心（全离线合成帧）。

    事故（`journal_20261207_221931.log` 第 4 局）：角色走近门时身体把蓝带切成左右
    两块，旧逻辑只取最大连通域 ⇒ 最大块在两块之间切换、center x 跳 ±400px
    （WALK 门偏 +41 → -457），误触 `walk_rebreak_off_px=260`。
    """

    @staticmethod
    def _frame(rects):
        img = np.zeros((1080, 1920, 3), np.uint8)
        for (x, y, w, h) in rects:
            cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), (255, 0, 0), -1)
        return img

    def test_two_split_blocks_union_center_and_area(self):
        img = self._frame([(500, 400, 80, 51), (780, 400, 80, 51)])   # 间隙 200px
        out = hud_mod.PortalReader(cfg={}).read(img)
        self.assertTrue(out["found"], "两块合起来 ≥ min_area")
        self.assertAlmostEqual(out["center"][0], 680, delta=1,
                               msg="并集框 500~860 ⇒ 中心 680（不是某一块的中心）")
        self.assertGreaterEqual(out["area"], 7600, "两块的面积必须相加（≈7900）")

    def test_single_block_matches_legacy_largest(self):
        img = self._frame([(500, 400, 80, 51)])
        on = hud_mod.PortalReader(cfg={}).read(img)
        off = hud_mod.PortalReader(cfg={"union_center_enabled": False}).read(img)
        self.assertEqual(on, off, "只有 1 块参与时必须与旧「最大连通域」逐字段一致")

    def test_switch_off_uses_largest_block(self):
        # 左块 100x51 比右块 80x51 大；并集关闭时必须取左块（旧行为）。
        img = self._frame([(500, 400, 100, 51), (800, 400, 80, 51)])
        off = hud_mod.PortalReader(cfg={"union_center_enabled": False}).read(img)
        only_left = hud_mod.PortalReader(
            cfg={"union_center_enabled": False}).read(self._frame([(500, 400, 100, 51)]))
        # `n` 是 ROI 内命中像素总数（两块都在画面里），旧逻辑同样如此 ⇒ 只比判据字段。
        self.assertEqual({k: v for k, v in off.items() if k != "n"},
                         {k: v for k, v in only_left.items() if k != "n"},
                         "union_center_enabled=False ⇒ 只取最大连通域")


class B37PpdJumpGuardTests(unittest.TestCase):
    """★ b37 P0-2：`_update_ppd` 的跳变样本闸（D006 可回退）。"""

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_mode="px", align_auto_calib=True,
            align_calib_filter_clipped_enabled=False,
            align_calib_reject_jump_enabled=True,
            align_calib_jump_ratio=2.0,
        ))
        cfg.update(over)
        return cfg

    def _gate(self, cfg):
        ctx = context(gate_pending=True)
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._rd = Mock()
        gate._rd.roi = None
        return ctx, gate

    def _feed(self, gate, ctx, cfg, prev_off, deg, off):
        gate._ppd_prev_off = float(prev_off)
        gate._ppd_prev_deg = float(deg)
        gate._update_ppd(ctx, cfg, int(off), r={"box": None, "area": None,
                                                "center": (gate._cx, 540)})
        return gate._ppd_est

    def test_cross_zero_sample_is_rejected(self):
        cfg = self._cfg()
        ctx, gate = self._gate(cfg)
        est = self._feed(gate, ctx, cfg, prev_off=160, deg=5, off=-61)
        self.assertIsNone(est, "跨准心（+160 → -61）是检测跳变，绝不许毒化 px/°")

    def test_same_sign_sane_sample_still_updates(self):
        # 符号自洽：-5° 转向让 off 从 -160 增到 -120（Δ=+40，8.0 px/°）。
        # ⚠️ 规格里的 deg=+5 会被既有「d_off 与 pg 反号」闸先拒，故用 -5 保持语义。
        cfg = self._cfg()
        ctx, gate = self._gate(cfg)
        est = self._feed(gate, ctx, cfg, prev_off=-160, deg=-5, off=-120)
        self.assertAlmostEqual(float(est), 8.0, places=6)

    def test_switch_off_keeps_legacy_sample(self):
        cfg = self._cfg(align_calib_reject_jump_enabled=False)
        ctx, gate = self._gate(cfg)
        est = self._feed(gate, ctx, cfg, prev_off=160, deg=5, off=-61)
        self.assertAlmostEqual(float(est), 44.2, places=6,
                               msg="D006 关闭 ⇒ 旧行为（44.2 px/° 照单全收）")


class B37ZeroChangeGuardTests(unittest.TestCase):
    """★ b37 P0-3：转向零变化守卫（settle 首末读数零变化 ⇒ 增益/回 SEEK）。"""

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)
        self._sleep_patch = patch("tasks.states.time.sleep")
        self._sleep_patch.start()
        self.addCleanup(self._sleep_patch.stop)

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.20, align_settle_tol=4.0, align_settle_poll=0.01,
            align_mode="px", px_per_deg=35.0, align_auto_calib=False,
            align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True,
            align_settle_before_lost_enabled=True,
            align_lost_grace_ticks=2,
            seek_follow_last_turn_dir_enabled=True,
            look_max_steps=11, look_step_deg=35.0,
            walk_sec=99.0, walk_servo=False, lost_need=2,
            verify_player=False, max_sec=999.0, max_sec_abs=0.0,
            verify_min_rounds=0,
            align_zero_change_guard_enabled=True,
            align_zero_change_gain=1.6,
            align_zero_change_max_ticks=3,
            align_calib_filter_clipped_enabled=False,
            align_calib_reject_jump_enabled=True,
            # ★ b46：旧语义回归**必须**关掉新开关（D006）。
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
        ))
        cfg.update(over)
        return cfg

    def _gate(self, cfg):
        ctx = context(gate_pending=True)
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._phase = gate.ALIGN
        gate._rd = _Portal(x=gate._cx + 400)
        return ctx, gate

    @staticmethod
    def _sent(ctx):
        return ctx.motion.turn_deg.call_args[0][0]

    def test_zero_change_increments_gain_then_returns_seek(self):
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            # 第 1 拍：ALIGN 读门并真正发出第一条转向（代码自己置 `_just_turned`）。
            gate.update(ctx)
            self.assertEqual(gate._turn_no_effect_ticks, 0, "还没等过窗口，不许计数")
            first = self._sent(ctx)
            self.assertAlmostEqual(first, 400 / 35.0, places=2)
            self.assertEqual(ctx.motion.turn_deg.call_count, 1)

            # 第 2 拍：settle 首末都是 400（转向没生效）⇒ 计 1，下一拍增益 1.6。
            gate.update(ctx)
            self.assertEqual(gate._turn_no_effect_ticks, 1)
            second = self._sent(ctx)
            self.assertAlmostEqual(second, 400 / 35.0 * 1.6, places=2)
            self.assertLessEqual(abs(second), 30.0, "增益后仍受 align_max_step_deg 封顶")
            self.assertIn("转向疑似未生效", _joined_logs(ctx))

            # 第 3 拍：计 2，增益 1.6^2。
            gate.update(ctx)
            self.assertEqual(gate._turn_no_effect_ticks, 2)
            third = self._sent(ctx)
            self.assertAlmostEqual(third, 400 / 35.0 * (1.6 ** 2), places=2)
            self.assertLessEqual(abs(third), 30.0)

            # 第 4 拍：连续 3 拍仍零变化 ⇒ 回 SEEK（不再发第 4 条转向）。
            out = gate.update(ctx)
        self.assertIsNone(out, "回 SEEK 不得直接交还 Explore")
        self.assertEqual(gate._phase, gate.SEEK)
        self.assertEqual(ctx.motion.turn_deg.call_count, 3,
                         "失效拍绝不能再发转向")
        self.assertIn("转向通道疑似失效", _joined_logs(ctx))

    def test_effective_turn_is_not_counted_as_zero(self):
        """成功转向（门真的移动）⇒ 即便 settle 窗口首末都稳定，也绝不计零变化。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._rd = _Portal(readings=[
                {"found": True, "area": 9000, "center": (gate._cx + 400, 540)},  # tick1 顶读
                {"found": True, "area": 9000, "center": (gate._cx + 400, 540)},  # tick1 复读
                {"found": True, "area": 9000, "center": (gate._cx + 100, 540)},  # tick2 顶读（转后）
                {"found": True, "area": 9000, "center": (gate._cx + 100, 540)},  # settle 首
                {"found": True, "area": 9000, "center": (gate._cx + 100, 540)},  # settle 末
                {"found": True, "area": 9000, "center": (gate._cx + 100, 540)},
            ])
            gate.update(ctx)                     # 发第一条转向
            gate.update(ctx)                     # 门从 +400 移到 +100 ⇒ 转向有效
        self.assertEqual(gate._turn_no_effect_ticks, 0)
        self.assertNotIn("转向疑似未生效", _joined_logs(ctx))
        self.assertAlmostEqual(self._sent(ctx), 100 / 35.0 * 1.0, places=2,
                               msg="有效转向后下一拍仍按真实偏差算，不许加权")

    def test_switch_off_disables_guard(self):
        cfg = self._cfg(align_zero_change_guard_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            for _ in range(4):
                gate.update(ctx)
        self.assertEqual(gate._turn_no_effect_ticks, 0, "D006 关闭 ⇒ 不计数")
        self.assertAlmostEqual(self._sent(ctx), 400 / 35.0, places=3,
                               msg="D006 关闭 ⇒ 转角不加权")
        self.assertNotIn("转向疑似未生效", _joined_logs(ctx))
        self.assertEqual(ctx.motion.turn_deg.call_count, 4)


class B37EnterGateTimeoutTests(unittest.TestCase):
    """★ b37 P0-4：轮次 + 墙钟双闸。"""

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_settle_sec=0.0,
            align_max_ticks=40, look_max_steps=11, look_step_deg=35.0,
            # ★ b46：旧语义回归**必须**关掉新开关（D006）。
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
            walk_sec=99.0, walk_servo=False, verify_player=False,
            max_sec=28.0, max_sec_abs=75.0, verify_min_rounds=2,
        ))
        cfg.update(over)
        return cfg

    def _gate(self, cfg):
        ctx = context(gate_pending=True)
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._phase = gate.ALIGN
        gate._rd = _Portal(x=gate._cx)
        return ctx, gate

    def test_wall_clock_full_but_rounds_short_keeps_going(self):
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._seek_rounds = 0
            gate._t0 = self.clock - 30.0
            out = gate.update(ctx)
        self.assertIsNone(out, "轮次不足 ⇒ 不许交还 Explore")
        self.assertEqual(gate._phase, gate.WALK)
        self.assertIn("墙钟已满 30s 但仅完成 0 轮 → 继续完成第 1 轮",
                      _joined_logs(ctx))

    def test_wall_clock_full_and_rounds_met_hands_back(self):
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._seek_rounds = 2
            gate._t0 = self.clock - 30.0
            out = gate.update(ctx)
        self.assertEqual(out, "Explore")
        self.assertIn("兜底超时 30s", _joined_logs(ctx))

    def test_absolute_wall_clock_hands_back_unconditionally(self):
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._seek_rounds = 0
            gate._t0 = self.clock - 80.0
            out = gate.update(ctx)
        self.assertEqual(out, "Explore", "max_sec_abs=75 到点必须无条件交还")
        self.assertIn("兜底超时 80s", _joined_logs(ctx))

    def test_verify_min_rounds_zero_keeps_pure_wall_clock(self):
        cfg = self._cfg(verify_min_rounds=0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg)
            gate._seek_rounds = 0
            gate._t0 = self.clock - 30.0
            out = gate.update(ctx)
        self.assertEqual(out, "Explore", "D006：verify_min_rounds=0 ⇒ 旧纯墙钟")


class B37ExplorePrepBlockTests(unittest.TestCase):
    """★ b37 P0-5：未确认出准备房间时禁「开局直走 W」/切 FollowLine。"""

    def setUp(self):
        self.clock = 100.0
        self.mono = 500.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)
        self._mono_patch = patch("tasks.states.time.monotonic",
                                 side_effect=lambda: self.mono)
        self._mono_patch.start()
        self.addCleanup(self._mono_patch.stop)

    @staticmethod
    def _percept(prep=False):
        return SimpleNamespace(
            door=dict(present=False, kind="", active=False, icon_bright=0.0,
                      ring_bright=0.0, kind_score=0.0),
            guides=[], threats=[], prep={"prep": prep},
            settings_page={"found": False}, hp={"found": False},
            backpack_value=None, eye={"found": False}, arrow={"found": False},
            nav_button={"found": False}, radar_present=False,
            ui_mode={"mode": "in_raid"})

    def _ctx(self, **kw):
        from core.interact import InteractPolicy
        pol = InteractPolicy(log=None)
        pol.poll_pickup = lambda *a, **k: False
        ctx = SimpleNamespace(
            log=Mock(), inp=Mock(), motion=Mock(), quota=None, strict=False,
            record_intent=Mock(), frame=object(), grab=Mock(return_value=object()),
            cap=SimpleNamespace(quarantined=False),
            entry_node_done=False, entry_node_ever_run=True,
            entry_node_requested=False, entry_node_pending=False,
            entry_node_controller=Mock(), entry_just_finished=False,
            _explore_gate_f_at=0.0,
            _explore_indoor_probe_at=self.clock,
            _explore_indoor_probes=0,
            _entry_failed_at=0.0, _entry_outdoor_reentry_count=0,
            _nav_player_seen_at=0.0, _last_nav_player_at=0.0,
            _explore_nav_player_probes=0,
            _explore_prep_reentry_count=0, _explore_prep_reentry_at=0.0,
            _explore_prep_reentry_pending=False,
            _prep_room_seen_at=0.0,
            interact_policy=pol, backpack_peak=None, gate_pending=False,
            evacuating=False, evac_clicked_t=0.0,
            initial_walk_done=False, initial_walk_t0=None,
            stall=None, q_loot_badge=None, perceive=Mock(),
            badge=lambda: {"found": False},
            guide_ok=lambda: False, push_locked=lambda: False)
        ctx.perceive.return_value = self._percept()
        for key, value in kw.items():
            setattr(ctx, key, value)
        return ctx

    @staticmethod
    def _fresh(ctx):
        ctx._prep_room_seen_at = 499.0       # monotonic=500 ⇒ 1s 前见过准备房间
        return ctx

    def test_initial_walk_blocked_and_reenters_entergate(self):
        ctx = self._fresh(self._ctx())
        state = Explore()
        out = state.update(ctx)
        self.assertEqual(out, "EnterGate", "同拍重返 EnterGate")
        ctx.motion.move.assert_not_called()
        ctx.motion.stop.assert_called_once()
        self.assertTrue(ctx.gate_pending)
        self.assertEqual(ctx._explore_prep_reentry_count, 1)
        self.assertFalse(ctx._explore_prep_reentry_pending,
                         "同拍已直接让位 ⇒ 不许留 pending 给下一次 Explore")
        self.assertIsNone(ctx.initial_walk_t0, "禁直走期间不许起表")
        self.assertFalse(ctx.initial_walk_done)
        self.assertIn("准备房间禁直走", _joined_logs(ctx))

    def test_followline_switch_blocked(self):
        ctx = self._fresh(self._ctx(guide_ok=lambda: True, push_locked=lambda: False))
        state = Explore()
        out = state.update(ctx)
        self.assertEqual(out, "EnterGate")
        ctx.motion.move.assert_not_called()

    def test_quota_exhausted_holds_without_walking(self):
        ctx = self._fresh(self._ctx(_explore_prep_reentry_count=2))
        state = Explore()
        out = state.update(ctx)
        self.assertIsNone(out, "配额耗尽 ⇒ 原地待命")
        ctx.motion.move.assert_not_called()
        self.assertIn("配额已尽 → 原地待命（不发 W）", _joined_logs(ctx))

    def test_switch_off_keeps_legacy_initial_walk(self):
        ctx = self._fresh(self._ctx())
        state = Explore()
        with patch.object(config, "EXPLORE",
                          dict(config.EXPLORE,
                               explore_block_walk_in_prep_enabled=False)):
            out = state.update(ctx)
        self.assertIsNone(out)
        ctx.motion.move.assert_called_once()
        self.assertEqual(ctx.initial_walk_t0, self.clock)

    def test_no_fingerprint_keeps_walk_and_followline(self):
        # ① player 存在的只读探图绝不记准备房间指纹
        ctx = self._ctx(_explore_indoor_probe_at=self.clock - 16.0)
        state = Explore()
        state._recover_readers = {
            "map_reader": _StaticReader(dict(found=True, player={"x": 1},
                                             view="myloc")),
            "panel_reader": _StaticReader(dict(found=False)),
            "landmarks": _StaticReader(dict(found=False)),
        }
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=True):
            state._try_recover_indoor_entry(ctx, self.clock)
        self.assertEqual(ctx._prep_room_seen_at, 0.0,
                         "player 存在 ⇒ 不是准备房间指纹")

        # ② 没有指纹 ⇒ 直走照旧；有指引线 ⇒ FollowLine 照旧
        ctx2 = self._ctx()
        state2 = Explore()
        out = state2.update(ctx2)
        self.assertIsNone(out)
        ctx2.motion.move.assert_called_once()
        ctx3 = self._ctx(guide_ok=lambda: True, push_locked=lambda: False)
        state3 = Explore()
        out3 = state3.update(ctx3)
        self.assertEqual(out3, "FollowLine")

    def test_b37_config_defaults(self):
        eg = config.ENTER_GATE
        self.assertIs(eg["union_center_enabled"], True)
        self.assertEqual(int(eg["union_min_area"]), 600)
        self.assertEqual(int(eg["union_gap_px"]), 320)
        self.assertAlmostEqual(float(eg["union_v_overlap"]), 0.5, places=6)
        self.assertEqual(int(eg["union_max_parts"]), 6)
        self.assertIs(eg["align_calib_reject_jump_enabled"], True)
        self.assertAlmostEqual(float(eg["align_calib_jump_ratio"]), 2.0, places=6)
        self.assertIs(eg["align_zero_change_guard_enabled"], True)
        self.assertAlmostEqual(float(eg["align_zero_change_gain"]), 1.6, places=6)
        self.assertEqual(int(eg["align_zero_change_max_ticks"]), 3)
        self.assertEqual(int(eg["verify_min_rounds"]), 2)
        self.assertAlmostEqual(float(eg["max_sec_abs"]), 75.0, places=6)
        self.assertAlmostEqual(float(eg["max_sec"]), 28.0, places=6)
        self.assertIs(config.EXPLORE["explore_block_walk_in_prep_enabled"], True)
        self.assertAlmostEqual(float(config.EXPLORE["explore_block_walk_ttl_sec"]),
                               20.0, places=6)


class StopGateTests(unittest.TestCase):
    """2026-12-11 停止终闸（D006 可回退）：任务 stop 后状态机层不再转向。

    背景：桌面分身子会话里，主侧停任务后子会话 engine 仍在发相对鼠标转向，
    准备房视角高速自转；EnterGate 的 SEEK 扫视 / ALIGN 对准停止后也必须立刻停住。
    第一道防线在 engine 输入层（另一子代理）；本批是状态机层第二道防线。
    """

    def test_production_default_prep_confirm_n_is_three(self):
        """回归钉子：生产 schema 默认三连确认 n=3（防被改回 1）。"""
        self.assertEqual(_PROD_PREP_CONFIRM_N, 3)

    @staticmethod
    def _gate_ctx(**kw):
        ctx = context(gate_pending=True, **kw)
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        return ctx

    def test_act_rejects_and_fires_no_motion_when_stopped(self):
        """① 停止信号 True：`act()` 拒绝动作，不调用任何 motion 原语。"""
        ctx = context(task_stop_requested=Mock(return_value=True))
        state = Prepare()
        ok = state.act(ctx, "停止闸测试动作", True, ctx.motion.turn_deg, 10.0)
        self.assertFalse(ok)
        ctx.motion.turn_deg.assert_not_called()
        # 停止前先释放：stop + release_all 都被调用
        ctx.motion.stop.assert_called_once()
        ctx.inp.release_all.assert_called_once()
        self.assertTrue(any("已停止，拒绝动作" in str(c)
                           for c in ctx.log.call_args_list))

    def test_entergate_stopped_fires_zero_turn_deg(self):
        """② EnterGate 已停止：零 `turn_deg`，走既有交还分支回 Explore。"""
        cfg = {"enabled": True, "align_dead_px": 20, "align_settle_sec": 0.0,
               "align_max_ticks": 40, "px_per_deg": 35.0, "max_sec": 28.0}
        with patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx(task_stop_requested=Mock(return_value=True))
            gate = EnterGate()
            gate.enter(ctx)
            gate._rd = Mock()
            gate._rd.read.return_value = {"found": True, "area": 9000,
                                          "center": (gate._cx - 200, 540)}
            result = gate.update(ctx)
        self.assertEqual(result, "Explore")
        ctx.motion.turn_deg.assert_not_called()
        ctx.motion.move.assert_not_called()
        ctx.inp.key_tap.assert_not_called()

    def test_stop_releases_before_any_turn(self):
        """③ 释放顺序：motion.stop → release_all，均在任何转向之前。"""
        order = []
        ctx = context(task_stop_requested=Mock(return_value=True))
        ctx.motion.stop.side_effect = lambda: order.append("motion.stop")
        ctx.inp.release_all.side_effect = lambda: order.append("release_all")
        ctx.motion.turn_deg.side_effect = lambda d: order.append("turn_deg")
        state = Prepare()
        state.act(ctx, "释放顺序测试", True, ctx.motion.turn_deg, 10.0)
        self.assertEqual(order, ["motion.stop", "release_all"])
        ctx.motion.turn_deg.assert_not_called()

    def test_d006_disabled_restores_legacy_behaviour(self):
        """④ D006 关闭：停止信号为 True 也照常发出动作（旧行为逐字节等价）。"""
        with patch.object(config, "STOP_GATE",
                          {"enabled": False, "entry_gate_stop_guard_enabled": False}):
            ctx = context(task_stop_requested=Mock(return_value=True))
            state = Prepare()
            ok = state.act(ctx, "回退测试动作", True, ctx.motion.turn_deg, 10.0)
        self.assertTrue(ok)
        ctx.motion.turn_deg.assert_called_once()

    def test_entergate_guard_off_still_turns_when_signal_true(self):
        """④b D006 全关：EnterGate 停止信号 True 仍按旧路径发转向。"""
        cfg = {"enabled": True, "align_dead_px": 20, "align_settle_sec": 0.0,
               "align_max_ticks": 40, "px_per_deg": 35.0, "max_sec": 28.0}
        with patch.object(config, "STOP_GATE",
                          {"enabled": False, "entry_gate_stop_guard_enabled": False,
                           "entry_prep_confirm_n": 1}), \
                patch.object(config, "ENTER_GATE", cfg):
            ctx = self._gate_ctx(task_stop_requested=Mock(return_value=True))
            gate = EnterGate()
            gate.enter(ctx)
            gate._rd = Mock()
            gate._rd.read.return_value = {"found": True, "area": 9000,
                                          "center": (gate._cx - 200, 540)}
            gate.update(ctx)          # SEEK → ALIGN
            gate.update(ctx)          # ALIGN：应照常发转向
        self.assertTrue(ctx.motion.turn_deg.called)

    def test_missing_stop_signal_treated_as_not_stopped(self):
        """缺省无 `task_stop_requested` 属性 → 按未停止处理（IDV-auto 单跑不变）。"""
        ctx = context()
        state = Prepare()
        ok = state.act(ctx, "缺省信号动作", True, ctx.motion.turn_deg, 5.0)
        self.assertTrue(ok)
        ctx.motion.turn_deg.assert_called_once()

    # ---------------- C. 准备房三连采样闸 ----------------
    @staticmethod
    def _prep_gate_cfg():
        return {"enabled": True, "align_dead_px": 20, "align_settle_sec": 0.0,
                "align_max_ticks": 40, "px_per_deg": 35.0, "max_sec": 28.0}

    def _arm_prep_gate(self, prep=True):
        cfg = self._prep_gate_cfg()
        ctx = self._gate_ctx()
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": prep}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        gate.enter(ctx)
        gate.PREP_EVERY = 0.0          # 每拍都采样（测试节奏，不依赖真实秒表）
        gate._rd = Mock()
        gate._rd.read.return_value = {"found": True, "area": 9000,
                                      "center": (gate._cx - 200, 540)}
        return ctx, gate

    def test_prep_single_false_does_not_release(self):
        """① 单帧 prep=False → 不放行、不转向。"""
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 3}):
            ctx, gate = self._arm_prep_gate(prep=False)
            gate.update(ctx)
        self.assertEqual(gate._prep_false_streak, 1)
        ctx.motion.turn_deg.assert_not_called()

    def test_prep_three_consecutive_false_releases(self):
        """② 连续 3 帧 False → 放行，后续 ALIGN 照常发转向。"""
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 3}):
            ctx, gate = self._arm_prep_gate(prep=False)
            gate.update(ctx)
            gate.update(ctx)
            gate.update(ctx)            # 三连达成 ⇒ 放行（SEEK→ALIGN）
            gate.update(ctx)            # ALIGN：发转向
        self.assertGreaterEqual(gate._prep_false_streak, 3)
        self.assertTrue(ctx.motion.turn_deg.called)

    def test_prep_true_clears_streak_and_keeps_turning_off(self):
        """③ 第 2 帧 prep=True → 计数清零，不再转向。"""
        seq = [False, True, False]
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 3}):
            ctx, gate = self._arm_prep_gate(prep=seq[0])
            for hold in seq:
                ctx.perceive.return_value = SimpleNamespace(
                    prep={"prep": hold}, ui_mode={"mode": "prepare"})
                gate.update(ctx)
        self.assertEqual(gate._prep_false_streak, 1)
        ctx.motion.turn_deg.assert_not_called()

    def test_stop_blocks_even_after_three_consecutive_false(self):
        """④ 已 stop 时即使三连 False 也不放行、零转向。"""
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 3}):
            ctx, gate = self._arm_prep_gate(prep=False)
            ctx.task_stop_requested = Mock(return_value=True)
            for _ in range(3):
                out = gate.update(ctx)
        self.assertEqual(out, "Explore")
        ctx.motion.turn_deg.assert_not_called()

    # ---------------- 相对鼠标开关 ----------------
    def test_relative_mouse_toggles_around_turn_window(self):
        """转向窗口进前 on、finally off；日志带 reason。"""
        rel = Mock(return_value=True)
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 1}):
            ctx = self._gate_ctx(relative_mouse=rel)
            gate = EnterGate()
            gate.enter(ctx)
            gate.PREP_EVERY = 0.0
            gate._rd = Mock()
            gate._rd.read.return_value = {"found": True, "area": 9000,
                                          "center": (gate._cx - 200, 540)}
            gate.update(ctx)            # SEEK → ALIGN
            gate.update(ctx)            # ALIGN 转向
        self.assertTrue(rel.called)
        self.assertTrue(rel.call_args_list[0].args[0])
        self.assertFalse(rel.call_args_list[-1].args[0])
        self.assertTrue(any("relative_mouse on reason=enter_align" in str(c)
                           for c in ctx.log.call_args_list))

    def test_missing_relative_mouse_does_not_crash(self):
        """无 `relative_mouse` 属性（vendored 旧版）→ 旧行为照常，不崩。"""
        with patch.object(config, "ENTER_GATE", self._prep_gate_cfg()), \
                patch.object(config, "STOP_GATE", {"entry_prep_confirm_n": 1}):
            ctx, gate = self._arm_prep_gate(prep=False)
            gate.update(ctx)
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()


class B46DeterministicGateTests(unittest.TestCase):
    """★ 2026-12-20 b46：准备房「对准大门」确定性改造（真机 `journal_20261220_165321.log`
    17:22:29 第 3 局）。

    现场链：SEEK 首读门在 x=950（准心 960，**本来就正对**）→ ALIGN 复读 −100px
    → 发 −6° → −366px → 发 −15° → −524px → 门转出视野 → 11 步扫空 → 交还 Explore
    → EntryNode 读不到玩家标记 → FollowLine「跟blue线转向」死循环
    ⇒ **用户肉眼看到的「角色卡在准备房、视角一直在缓慢转」**。

    三把 D006 闸：`align_walk_off_enabled` / `align_worsen_guard_enabled` /
    `prep_diag_enabled`。全部离线桩，不连模拟器、不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_mode="px", px_per_deg=35.0,
            align_auto_calib=False, align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True,
            align_calib_filter_clipped_enabled=False,
            align_calib_reject_jump_enabled=False,
            align_zero_change_guard_enabled=False,
            seek_settle_sec=0.0, look_max_steps=11, look_step_deg=35.0,
            walk_sec=99.0, walk_servo=False, lost_need=2,
            verify_player=False, max_sec=999.0, max_sec_abs=0.0,
            verify_min_rounds=0,
            # b46 生产默认（本类要验的就是它们）
            align_walk_off_enabled=True, align_walk_off_px=150.0,
            align_worsen_guard_enabled=True, align_worsen_px=120.0,
            prep_diag_enabled=False,
        ))
        cfg.update(over)
        return cfg

    def _gate(self, cfg, portal_x_offset=-100):
        ctx = context(gate_pending=True)
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._phase = gate.ALIGN
        gate._rd = _Portal(x=gate._cx + portal_x_offset)
        return ctx, gate

    # ---------------- P0-1 确定性放行 ----------------
    def test_gate_within_wide_tolerance_walks_without_turning(self):
        """门偏 −100px（≤150）⇒ **一步都不转**，直接进 WALK。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-100)
            gate.update(ctx)
        self.assertEqual(gate._phase, gate.WALK, "宽容差内必须直接走")
        ctx.motion.turn_deg.assert_not_called()

    def test_gate_outside_wide_tolerance_still_turns(self):
        """门偏 −300px（>150）⇒ 仍按旧逻辑发转向（宽容差不是万能钥匙）。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-300)
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()
        self.assertNotEqual(gate._phase, gate.WALK)

    def test_walk_off_switch_off_keeps_legacy_turn(self):
        """`align_walk_off_enabled=False` ⇒ 逐字节旧行为（−100px 照旧发转向）。"""
        cfg = self._cfg(align_walk_off_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-100)
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()

    def test_walk_off_zero_px_keeps_legacy_turn(self):
        """`align_walk_off_px=0` ⇒ 宽容差关闭（0 不该被当成「一切放行」）。"""
        cfg = self._cfg(align_walk_off_px=0.0)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-100)
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()

    # ---------------- P0-2 越转越远守卫 ----------------
    def test_worsen_guard_stops_turning_and_walks(self):
        """发令后 |off| 反而涨 300px（>120）⇒ 立刻停转、直接走。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-300)
            gate.update(ctx)                      # 第 1 拍：发出转向
            ctx.motion.turn_deg.assert_called()
            gate._rd = _Portal(x=gate._cx - 600)  # 门反而更偏（真机 −100→−366→−524）
            ctx.motion.turn_deg.reset_mock()
            gate.update(ctx)                      # 第 2 拍：守卫必须拦下
        self.assertEqual(gate._phase, gate.WALK, "越转越远必须停转走")
        ctx.motion.turn_deg.assert_not_called()

    def test_worsen_guard_off_keeps_legacy_turn(self):
        cfg = self._cfg(align_worsen_guard_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-300)
            gate.update(ctx)
            gate._rd = _Portal(x=gate._cx - 600)
            ctx.motion.turn_deg.reset_mock()
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()

    def test_worsen_guard_tolerates_small_change(self):
        """偏差只涨 50px（≤120）⇒ 不算「越转越远」，照旧继续对准。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-300)
            gate.update(ctx)
            gate._rd = _Portal(x=gate._cx - 350)
            ctx.motion.turn_deg.reset_mock()
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called()

    # ---------------- P0-3 诊断 + 生产值 + 接线钉子 ----------------
    def test_production_defaults_are_on(self):
        eg = config.ENTER_GATE
        self.assertTrue(bool(eg.get("align_walk_off_enabled")))
        self.assertGreater(float(eg.get("align_walk_off_px", 0)), 0.0)
        self.assertTrue(bool(eg.get("align_worsen_guard_enabled")))
        self.assertGreater(float(eg.get("align_worsen_px", 0)), 0.0)
        self.assertTrue(bool(eg.get("prep_diag_enabled")))

    def test_diag_switch_off_writes_nothing(self):
        """`prep_diag_enabled=False` ⇒ 一张都不写、也不抛异常。"""
        cfg = self._cfg(prep_diag_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-100)
            gate.update(ctx)
        self.assertFalse(getattr(gate, "_prep_diag_n", 0))

    def test_diag_writes_frame_and_meta(self):
        """开着 ⇒ 真写出一帧 JPG + 一个 JSON（写盘失败静默，绝不抛）。"""
        import json
        import os
        import tempfile
        cfg = self._cfg(prep_diag_enabled=True)
        tmp = tempfile.mkdtemp(prefix="b46_diag_")
        cfg["prep_diag_dir"] = tmp
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal_x_offset=-100)
            ctx.frame = np.zeros((1080, 1920, 3), np.uint8)
            gate.update(ctx)
        files = sorted(os.listdir(tmp))
        self.assertTrue(any(f.endswith(".jpg") for f in files), files)
        self.assertTrue(any(f.endswith(".json") for f in files), files)
        meta = json.load(open(os.path.join(
            tmp, [f for f in files if f.endswith(".json")][0]), encoding="utf-8"))
        self.assertIn("center", meta)
        self.assertIn("area", meta)

    def test_wiring_nails(self):
        """源码级钉子：三个新开关必须**真的**被接线（防「配置加了没接线」）。"""
        src = inspect.getsource(EnterGate.update)
        self.assertIn("self._prep_diag(ctx, c, r)", src)
        self.assertIn("self._enter_walk_b46(ctx, c, now)", src)
        self.assertIn("align_walk_off_enabled", src)
        self.assertIn("align_worsen_guard_enabled", src)
        self.assertIn("_b46_prev_off = float(off)", src)


class B50PrepGateReadJumpTests(unittest.TestCase):
    """★ 2026-12-20 b50：准备房「同拍读数跳变 → 再等一次重读」+ 转向实测遥测。

    b49 真机 `journal_20261220_220822.log` 22:09:57~59 + prep_diag 实录：
      拍首读 x=1117（off +157）→ `_settle_align` 复读 x=724（off −236，0.45s 跳 393px）
      → 旧代码拿复读直接发 −15°（命令建在「镜头还在动」的读数上）→ b46 越转越远守卫
      判失效 → 停转直接走 → WALK 0.45s 又 rebreak → 死循环直到 11 步扫视全空。
    b50 把「复读与拍首差 > `align_read_jump_px`」变成「sleep + grab + 重读」，
    并给每条转向命令补一行「转向实测」遥测。全部离线桩，不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_mode="px", px_per_deg=35.0,
            align_auto_calib=False, align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True,
            align_calib_filter_clipped_enabled=False,
            align_calib_reject_jump_enabled=False,
            align_zero_change_guard_enabled=False,
            seek_settle_sec=0.0, look_max_steps=11, look_step_deg=35.0,
            walk_sec=99.0, walk_servo=False, lost_need=2,
            verify_player=False, max_sec=999.0, max_sec_abs=0.0,
            verify_min_rounds=0,
            align_walk_off_enabled=True, align_walk_off_px=150.0,
            align_worsen_guard_enabled=True, align_worsen_px=120.0,
            prep_diag_enabled=False,
            # b50 生产默认（本类要验的就是它们）
            align_read_jump_reread_enabled=True,
            align_read_jump_px=160.0,
            align_read_jump_tries=2,
            align_read_jump_wait_sec=0.05,   # 测试里别真睡 0.25s
            align_turn_telemetry_enabled=True,
        ))
        cfg.update(over)
        return cfg

    @staticmethod
    def _rd(x, area=42000):
        return dict(found=True, center=(x, 540), area=area,
                    box=(max(0, x - 200), 150, 400, 240), n=area)

    def _gate(self, cfg, portal):
        ctx = context(gate_pending=True)
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._phase = gate.ALIGN
        gate._rd = portal
        return ctx, gate

    def test_read_jump_triggers_reread_and_uses_fresh_reading(self):
        """拍首 1117 / 复读 724（跳 393px > 160）⇒ 重读拿到 950 ⇒ 按 −10px 决策进 WALK。"""
        cfg = self._cfg()
        portal = _Portal(readings=[self._rd(1117), self._rd(724)], x=950)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal)
            gate.update(ctx)
        logs = _joined_logs(ctx)
        self.assertIn("同拍读数跳变", logs)
        self.assertIn("重读后偏差 -10px", logs)
        self.assertEqual(gate._phase, gate.WALK, "必须按重读后的 −10px 决策（死区内→走）")
        ctx.motion.turn_deg.assert_not_called()

    def test_read_jump_switch_off_keeps_mechanical_turn(self):
        """`align_read_jump_reread_enabled=False` ⇒ 旧行为：拿复读 −236px 直接发转向。"""
        cfg = self._cfg(align_read_jump_reread_enabled=False)
        portal = _Portal(readings=[self._rd(1117), self._rd(724)], x=950)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal)
            gate.update(ctx)
        logs = _joined_logs(ctx)
        self.assertNotIn("同拍读数跳变", logs)
        ctx.motion.turn_deg.assert_called()
        self.assertNotEqual(gate._phase, gate.WALK)

    def test_small_reading_delta_does_not_reread(self):
        """两读相差 ≤160px ⇒ 不触发重读（正常路径零开销）。"""
        cfg = self._cfg()
        portal = _Portal(readings=[self._rd(1000), self._rd(960)], x=960)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, portal)
            gate.update(ctx)
        logs = _joined_logs(ctx)
        self.assertNotIn("同拍读数跳变", logs)
        ctx.motion.turn_deg.assert_not_called()

    def test_turn_telemetry_logs_actual_shift_once(self):
        """每条转向命令只打一行「转向实测：命令 −13° · off −472 → −561（Δ−89px，预期 +472px）」。"""
        cfg = self._cfg()
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, _Portal(x=960 - 472))
            gate.update(ctx)                       # 第 1 拍：off −472 → 发转（−13.5°），尚无上一条命令
            self.assertNotIn("转向实测", _joined_logs(ctx),
                             "第 1 拍没有上一条命令的对照，不该打遥测")
            self.assertIsNotNone(gate._b46_prev_deg)
            gate._rd = _Portal(x=960 - 561)
            gate.update(ctx)                       # 第 2 拍：off −561 → 对照上一条命令，打 1 行
            logs = _joined_logs(ctx)
        self.assertEqual(logs.count("转向实测"), 1, "一条命令只打一行")
        self.assertIn("转向实测：命令 -13° · off -472 → -561（Δ-89px，预期 +472px）", logs)

    def test_telemetry_switch_off_prints_nothing(self):
        cfg = self._cfg(align_turn_telemetry_enabled=False)
        with patch.object(config, "ENTER_GATE", cfg):
            ctx, gate = self._gate(cfg, _Portal(x=960 - 472))
            gate.update(ctx)
            gate._rd = _Portal(x=960 - 561)
            gate.update(ctx)
        self.assertNotIn("转向实测", _joined_logs(ctx))

    def test_b50_production_defaults_and_roi(self):
        eg = config.ENTER_GATE
        self.assertTrue(bool(eg.get("align_read_jump_reread_enabled")))
        self.assertGreater(float(eg.get("align_read_jump_px", 0)), 0.0)
        self.assertTrue(bool(eg.get("align_turn_telemetry_enabled")))
        from core import hud
        self.assertEqual(int(hud.PORTAL_ROI[0]), 0,
                         "b50：PortalReader 左边界必须含屏幕左缘（门贴左缘曾被裁成 0 检出）")

    def test_wiring_nails(self):
        src = inspect.getsource(EnterGate.update)
        self.assertIn("align_read_jump_reread_enabled", src)
        self.assertIn("align_turn_telemetry_enabled", src)
        self.assertIn("同拍读数跳变", src)
        self.assertIn("转向实测", src)


class B53StableGateAndSeekVerifyTests(unittest.TestCase):
    """★ 2026-12-21 b53：开场镜头稳定闸 + 扫视帧差核验 + PORTAL_ROI 含右缘。

    b52 真机 `journal_20261221_094237.log` + prep_diag 44 帧实证：进局后 ~3.5s
    游戏自己在放开场镜头滑入（大门 x 1528→…→110→消失），期间读门/扫视都建在
    运动画面上，第 1 轮 11 步 -35° 扫视画面零变化（转向没生效）却白烧到交还。
    全部只跑离线桩，不发真实输入。
    """

    def setUp(self):
        self.clock = 100.0
        self._clock_patch = patch("tasks.states.time.time",
                                  side_effect=lambda: self.clock)
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)
        # 等稳 gap / settle / 换向等待都不要真睡。
        self._sleep_patch = patch("tasks.states.time.sleep", return_value=None)
        self._sleep_patch.start()
        self.addCleanup(self._sleep_patch.stop)

    @staticmethod
    def _cfg(**over):
        cfg = dict(config.ENTER_GATE)
        cfg.update(dict(
            enabled=True, align_dead_px=30, align_max_ticks=40,
            align_settle_sec=0.0, align_mode="px", px_per_deg=35.0,
            align_auto_calib=False, align_gain=1.0, align_max_step_deg=30.0,
            align_deadband_guard_enabled=True,
            align_calib_filter_clipped_enabled=False,
            align_calib_reject_jump_enabled=False,
            align_zero_change_guard_enabled=False,
            seek_settle_sec=0.0, look_max_steps=11, look_step_deg=35.0,
            walk_sec=99.0, walk_servo=False, lost_need=2,
            verify_player=False, max_sec=999.0, max_sec_abs=0.0,
            verify_min_rounds=0,
            align_walk_off_enabled=False, align_worsen_guard_enabled=False,
            prep_diag_enabled=False,
            align_read_jump_reread_enabled=False,
            align_turn_telemetry_enabled=False,
        ))
        cfg.update(over)
        return cfg

    @staticmethod
    def _gate(cfg, phase=EnterGate.SEEK, portal_x=None):
        ctx = context(gate_pending=True)
        ctx.motion.dead_zone_px = 8
        ctx.motion.deg_per_px = 0.2336
        ctx.perceive.return_value = SimpleNamespace(
            prep={"prep": False}, ui_mode={"mode": "prepare"})
        gate = EnterGate()
        with patch.object(config, "ENTER_GATE", cfg):
            gate.enter(ctx)
        gate._phase = phase
        if phase == EnterGate.SEEK:
            gate._rd = _Portal(found=False)
        else:
            gate._rd = _Portal(x=portal_x if portal_x is not None else gate._cx + 160,
                               area=42000)
        return ctx, gate

    # ---------------- P0-1：等镜头稳定闸 ----------------
    def test_seek_waits_while_scene_moving_then_sweeps_after_stable(self):
        """画面在动 ⇒ 一扫视都不发；稳了才发第 1 步（+35°）。"""
        cfg = self._cfg()
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.42)):
            self.assertIsNone(gate.update(ctx))
            ctx.motion.turn_deg.assert_not_called()
            self.assertEqual(gate._phase, gate.SEEK)
            self.assertFalse(gate._seek_stable_ok)
        self.assertIn("镜头还在动", _joined_logs(ctx))
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.97)):
            self.assertIsNone(gate.update(ctx))
        ctx.motion.turn_deg.assert_called_once()
        self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], 35.0, places=3)
        self.assertTrue(gate._seek_stable_ok)
        self.assertIn("镜头已稳", _joined_logs(ctx))

    def test_stable_gate_off_sweeps_immediately(self):
        """D006：`entry_stable_enabled=False` ⇒ 不探测、直接旧行为发扫视。"""
        cfg = self._cfg(entry_stable_enabled=False)
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             side_effect=AssertionError("off 不得探测")):
            self.assertIsNone(gate.update(ctx))
        ctx.motion.turn_deg.assert_called_once()

    def test_seek_stable_wait_times_out_bounded(self):
        """b54：等稳超时只判定漂移并继续复位等待；持续漂移超时才放弃（不永久放行）。"""
        cfg = self._cfg(entry_stable_max_wait_sec=5.0,
                        camera_drift_timeout_sec=12.0)
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.40)):
            gate.update(ctx)                       # clock=100：起等，复位输入
            ctx.motion.turn_deg.assert_not_called()
            self.assertTrue(ctx.motion.stop.called)
            self.assertTrue(ctx.inp.release_all.called)
            self.clock += 6.0
            self.assertIsNone(gate.update(ctx))    # 超时 5s ⇒ 判漂移但继续等
            ctx.motion.turn_deg.assert_not_called()
            self.assertTrue(gate._cam_drift_detected)
            self.clock += 6.5
            self.assertEqual(gate.update(ctx), "Explore")  # 12.5s ⇒ 放弃本轮
            ctx.motion.turn_deg.assert_not_called()
        logs = _joined_logs(ctx)
        self.assertIn("等镜头稳定超时", logs)
        self.assertIn("判定无输入镜头漂移", logs)
        self.assertIn("镜头持续漂移", logs)

    # ---------------- P0-2：扫视帧差核验 ----------------
    @staticmethod
    def _sig_a():
        a = np.zeros((36, 64), np.float32)
        a[:, :32] = 1.0
        return a

    @staticmethod
    def _sig_b():
        b = np.zeros((36, 64), np.float32)
        b[:, 32:] = 1.0
        return b

    def test_seek_zero_change_detected_and_flips_direction(self):
        """转完画面零变化 ⇒ 计死步；连续 2 步 ⇒ 换向 + 步数清零重扫。"""
        cfg = self._cfg(seek_settle_sec=0.01, seek_turn_verify_enabled=True,
                        seek_dead_keep_direction_enabled=False)
        ctx, gate = self._gate(cfg)
        sig = self._sig_a()
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.99)), \
                patch.object(EnterGate, "_frame_sig", return_value=sig):
            gate.update(ctx)                       # 第 1 步 +35°
            self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], 35.0, places=3)
            gate.update(ctx)                       # settle 后画面没变 → 死步 1 → 第 2 步
            self.assertEqual(gate._seek_dead_streak, 1)
            self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], 35.0, places=3)
            gate.update(ctx)                       # 死步 2 ⇒ 换向 + 步数清零（本拍不发令）
            self.assertEqual(gate._seek_dir, -1.0)
            self.assertEqual(gate._steps, 0)
            self.assertEqual(gate._seek_unlock_retries, 1)
            self.assertEqual(ctx.motion.turn_deg.call_count, 2)
            gate.update(ctx)                       # 换向后第 1 步 = -35°
            self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], -35.0, places=3)
            self.assertEqual(gate._steps, 1)
        logs = _joined_logs(ctx)
        self.assertIn("扫视实测", logs)
        self.assertIn("换向", logs)

    def test_seek_dead_channel_gives_up_early_after_retries(self):
        """重试次数耗尽仍零变化 ⇒ 提前交还 Explore（不再白烧 11 步）。"""
        cfg = self._cfg(seek_settle_sec=0.01, seek_turn_verify_enabled=True,
                        seek_dead_max_retries=0,
                        seek_dead_keep_direction_enabled=False)
        ctx, gate = self._gate(cfg)
        sig = self._sig_a()
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.99)), \
                patch.object(EnterGate, "_frame_sig", return_value=sig):
            gate.update(ctx)                       # 第 1 步
            gate.update(ctx)                       # 死步 1 → 第 2 步
            nxt = gate.update(ctx)                 # 死步 2 → 无重试额度 → Explore
        self.assertEqual(nxt, "Explore")
        self.assertIn("提前交还 Explore", _joined_logs(ctx))

    def test_seek_changed_frame_resets_dead_streak(self):
        """画面真的变了（corr≈-1）⇒ 死步清零、不触发换向。"""
        cfg = self._cfg(seek_settle_sec=0.01, seek_turn_verify_enabled=True)
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.99)), \
                patch.object(EnterGate, "_frame_sig",
                             side_effect=[self._sig_a(), self._sig_b(),
                                          self._sig_a(), self._sig_b()]):
            gate.update(ctx)                       # 第 1 步（发令前存 sig_a）
            gate.update(ctx)                       # settle 后 sig_b ⇒ 真转了
        self.assertEqual(gate._seek_dead_streak, 0)
        self.assertEqual(gate._seek_dir, 1.0)
        self.assertNotIn("扫视实测", _joined_logs(ctx))

    def test_seek_turn_verify_off_keeps_legacy(self):
        """D006：`seek_turn_verify_enabled=False` ⇒ 不核验、不记忆签名。"""
        cfg = self._cfg(seek_settle_sec=0.01, seek_turn_verify_enabled=False)
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.99)), \
                patch.object(EnterGate, "_frame_sig",
                             side_effect=AssertionError("off 不得取缩略图")):
            gate.update(ctx)
            gate.update(ctx)
        self.assertEqual(gate._seek_dead_streak, 0)
        self.assertIsNone(gate._seek_sig_before)

    # ---------------- P0-1：ALIGN 等稳闸 ----------------
    def test_align_waits_while_scene_moving_then_turns(self):
        cfg = self._cfg()
        ctx, gate = self._gate(cfg, phase=EnterGate.ALIGN, portal_x=960 + 160)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.55)):
            self.assertIsNone(gate.update(ctx))
            ctx.motion.turn_deg.assert_not_called()
            self.assertEqual(gate._phase, gate.ALIGN)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.98)):
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called_once()
        self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], 160.0 / 35.0,
                               places=2)

    def test_align_stable_timeout_skips_gate_for_session(self):
        """D006 回退：`camera_guard_enabled=False` 时保留旧 b53「超时放行并永久跳过」。"""
        cfg = self._cfg(entry_stable_max_wait_sec=5.0,
                        camera_guard_enabled=False)
        ctx, gate = self._gate(cfg, phase=EnterGate.ALIGN, portal_x=960 + 160)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.50)):
            gate.update(ctx)                       # 起等
            ctx.motion.turn_deg.assert_not_called()
            self.clock += 6.0
            gate.update(ctx)                       # 超时 ⇒ 照常转
        ctx.motion.turn_deg.assert_called_once()
        self.assertTrue(gate._align_stable_skip)
        self.assertIn("等镜头稳定超时", _joined_logs(ctx))
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             side_effect=AssertionError("超时后不得再探测")):
            gate.update(ctx)
        self.assertEqual(ctx.motion.turn_deg.call_count, 2)

    def test_align_drift_never_permanently_skips_gate(self):
        """b54：ALIGN 持续漂移超时只放弃本轮，不置永久 skip；稳定后下一拍照常转。"""
        cfg = self._cfg(entry_stable_max_wait_sec=5.0,
                        camera_drift_timeout_sec=12.0)
        ctx, gate = self._gate(cfg, phase=EnterGate.ALIGN, portal_x=960 + 160)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.50)):
            gate.update(ctx)
            ctx.motion.turn_deg.assert_not_called()
            self.clock += 13.0
            self.assertEqual(gate.update(ctx), "Explore")
            ctx.motion.turn_deg.assert_not_called()
        self.assertFalse(gate._align_stable_skip)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.98)):
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called_once()
        self.assertAlmostEqual(ctx.motion.turn_deg.call_args[0][0], 160.0 / 35.0,
                               places=2)

    # ---------------- b54：无输入镜头漂移守卫 / 读数一致性 ----------------
    def _b54_cfg(self, **over):
        base = dict(
            entry_stable_max_wait_sec=5.0, camera_drift_timeout_sec=12.0,
            camera_guard_reset_interval_sec=1.0,
            seek_accept_min_area=15000, seek_confirm_dx_px=24.0,
            seek_confirm_area_ratio=0.35, seek_dead_keep_direction_enabled=True,
        )
        base.update(over)
        return self._cfg(**base)

    def test_b54_seek_first_frame_found_but_moving_stays_seek(self):
        """b54：首帧已看到门但画面还在动 ⇒ 不切 ALIGN、不发令，先复位输入等稳。"""
        cfg = self._b54_cfg()
        ctx, gate = self._gate(cfg)
        gate._rd = _Portal(x=1000, area=44000)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.35)):
            self.assertIsNone(gate.update(ctx))
        self.assertEqual(gate._phase, gate.SEEK)
        ctx.motion.turn_deg.assert_not_called()
        self.assertTrue(ctx.motion.stop.called)
        self.assertTrue(ctx.inp.release_all.called)
        self.assertIn("无输入运动检测", _joined_logs(ctx))
        self.clock += 0.5
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.97)):
            self.assertIsNone(gate.update(ctx))
        self.assertEqual(gate._phase, gate.ALIGN)
        ctx.motion.turn_deg.assert_not_called()
        self.assertIn("看到大门了", _joined_logs(ctx))

    def test_b59_drift_reset_recenters_cursor_when_recenter_enabled(self):
        """b59：cursor_park_enabled=False 但 cursor_recenter_enabled=True 时仍须回中。"""
        cfg = self._b54_cfg()
        ctx, gate = self._gate(cfg)
        ctx.inp = Mock()
        ctx.inp.park_cursor.return_value = True
        ctx.inp.last_recenter_method = "clip"
        pm = dict(cursor_park_enabled=False, cursor_recenter_enabled=True,
                  cursor_park_x=960, cursor_park_y=540)
        with patch.object(config, "PC_MOTION", pm):
            gate._reset_camera_inputs(ctx, "camera_drift_reset")
        ctx.inp.park_cursor.assert_called_once()
        self.assertIn("光标居中复位成功", _joined_logs(ctx))
        self.assertIn("方法=clip", _joined_logs(ctx))

    def test_b59_drift_reset_no_cursor_call_when_both_off(self):
        """D006：两个光标开关都关 ⇒ 不调用 park_cursor（b58 旧行为）。"""
        cfg = self._b54_cfg()
        ctx, gate = self._gate(cfg)
        ctx.inp = Mock()
        pm = dict(cursor_park_enabled=False, cursor_recenter_enabled=False,
                  cursor_park_x=960, cursor_park_y=540)
        with patch.object(config, "PC_MOTION", pm):
            gate._reset_camera_inputs(ctx, "camera_drift_reset")
        ctx.inp.park_cursor.assert_not_called()

    def test_b54_seek_rejects_small_blue_candidate_accepts_oblique_portal(self):
        """b54：小面积蓝光（6000）不当作门；真实斜视角门 44000 仍接受。"""
        cfg = self._b54_cfg()
        ctx, gate = self._gate(cfg)
        gate._rd = _Portal(x=1000, area=6000)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.97)):
            self.assertIsNone(gate.update(ctx))
        self.assertEqual(gate._phase, gate.SEEK)
        self.assertIn("面积过小", _joined_logs(ctx))
        ctx.motion.turn_deg.assert_called_once()     # 继续扫视而不是对准
        ctx2, gate2 = self._gate(cfg)
        gate2._rd = _Portal(x=1000, area=44000)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.97)):
            self.assertIsNone(gate2.update(ctx2))
        self.assertEqual(gate2._phase, gate2.ALIGN)
        self.assertNotIn("面积过小", _joined_logs(ctx2))

    def test_b54_seek_rejects_two_frame_inconsistent_reading(self):
        """b54：等稳前后门位差 >24px 或面积变化 >35% ⇒ 暂不接受、不发令。"""
        cfg = self._b54_cfg()
        for second in (dict(found=True, area=44000, center=(1100, 540)),
                       dict(found=True, area=70000, center=(1000, 540))):
            ctx, gate = self._gate(cfg)
            gate._rd = _Portal(readings=[
                dict(found=True, area=44000, center=(1000, 540)),
                second])
            with patch.object(config, "ENTER_GATE", cfg), \
                    patch.object(EnterGate, "_probe_frames_moving",
                                 return_value=(False, 0.97)):
                self.assertIsNone(gate.update(ctx))
            self.assertEqual(gate._phase, gate.SEEK)
            ctx.motion.turn_deg.assert_not_called()
            self.assertIn("两帧不一致", _joined_logs(ctx))

    def test_b54_pure_wall_high_corr_keeps_direction_no_early_exit(self):
        """b54：连续高相关只记日志，保持原方向扫满 look_max_steps，不换向/不提前退出。"""
        cfg = self._b54_cfg(seek_settle_sec=0.01, seek_turn_verify_enabled=True,
                            look_max_steps=4)
        ctx, gate = self._gate(cfg)
        sig = self._sig_a()
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(False, 0.99)), \
                patch.object(EnterGate, "_frame_sig", return_value=sig):
            nxt = None
            for _ in range(6):
                nxt = gate.update(ctx)
                if nxt == "Explore":
                    break
        self.assertEqual(nxt, "Explore")
        self.assertEqual([round(c.args[0]) for c in ctx.motion.turn_deg.call_args_list],
                         [35, 35, 35, 35])
        self.assertEqual(gate._seek_dir, 1.0)
        logs = _joined_logs(ctx)
        self.assertIn("保持原方向继续扫满一圈", logs)
        self.assertNotIn("提前交还 Explore", logs)
        self.assertNotIn("并换向", logs)

    def test_b54_camera_guard_off_keeps_b53_seek_timeout_release(self):
        """D006：`camera_guard_enabled=False` ⇒ 退回 b53 等稳超时照常放行扫视。"""
        cfg = self._cfg(entry_stable_max_wait_sec=5.0,
                        camera_guard_enabled=False)
        ctx, gate = self._gate(cfg)
        with patch.object(config, "ENTER_GATE", cfg), \
                patch.object(EnterGate, "_probe_frames_moving",
                             return_value=(True, 0.40)):
            gate.update(ctx)
            ctx.motion.turn_deg.assert_not_called()
            self.clock += 6.0
            gate.update(ctx)
        ctx.motion.turn_deg.assert_called_once()
        self.assertFalse(gate._cam_drift_detected)

    # ---------------- 工具函数 / 生产默认 / 接线钉子 ----------------
    def test_frame_sig_degrades_on_stub_frames(self):
        self.assertIsNone(EnterGate._frame_sig(object()))
        self.assertIsNone(EnterGate._frame_sig(None))
        self.assertIsNone(EnterGate._frame_sig(np.zeros((2, 2, 3), np.uint8)))
        f = np.zeros((1080, 1920, 3), np.uint8)
        f[300:700, 500:900] = 255
        s = EnterGate._frame_sig(f)
        self.assertIsNotNone(s)
        self.assertEqual(tuple(s.shape), (36, 64))
        self.assertAlmostEqual(EnterGate._sig_corr(s, s), 1.0, places=6)
        self.assertLess(EnterGate._sig_corr(self._sig_a(), self._sig_b()), 0.0)

    def test_b53_production_defaults_and_roi(self):
        eg = config.ENTER_GATE
        self.assertTrue(bool(eg.get("entry_stable_enabled")))
        self.assertTrue(bool(eg.get("seek_turn_verify_enabled")))
        self.assertGreater(float(eg.get("entry_stable_max_wait_sec", 0)), 0.0)
        self.assertGreater(int(eg.get("seek_dead_max_retries", 0)), 0)
        from core import hud
        self.assertEqual(int(hud.PORTAL_ROI[2]), 1920,
                         "b53：PortalReader 右边界必须含屏幕右缘（门贴右缘曾被裁偏 110px）")

    def test_b54_production_defaults(self):
        eg = config.ENTER_GATE
        self.assertTrue(bool(eg.get("camera_guard_enabled")))
        self.assertGreater(float(eg.get("camera_drift_timeout_sec", 0)), 0.0)
        self.assertGreater(float(eg.get("camera_guard_reset_interval_sec", 0)), 0.0)
        self.assertEqual(int(eg.get("seek_accept_min_area", 0)), 15000)
        self.assertGreater(float(eg.get("seek_confirm_dx_px", 0)), 0.0)
        self.assertGreater(float(eg.get("seek_confirm_area_ratio", 0)), 0.0)
        self.assertTrue(bool(eg.get("seek_dead_keep_direction_enabled")))

    def test_wiring_nails(self):
        src = inspect.getsource(EnterGate)
        for needle in ("entry_stable_enabled", "seek_turn_verify_enabled",
                       "等镜头稳定超时", "扫视实测", "换向", "提前交还 Explore",
                       "camera_guard_enabled", "camera_drift_timeout_sec",
                       "判定无输入镜头漂移", "保持原方向继续扫满一圈"):
            self.assertIn(needle, src)
        src_up = inspect.getsource(EnterGate.update)
        for needle in ("seek_turn_verify_enabled", "扫视实测",
                       "提前交还 Explore", "seek_accept_min_area",
                       "seek_confirm_dx_px", "_gate_scene_stable"):
            self.assertIn(needle, src_up)


if __name__ == "__main__":
    unittest.main(verbosity=2)
