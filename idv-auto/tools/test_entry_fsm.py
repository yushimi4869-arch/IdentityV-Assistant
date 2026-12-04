"""首入楼节点的 FSM 接线回归；仅 mocks，不连接模拟器或发送真实输入。"""
import pathlib
import sys
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config
from core.entry_node import EntryNode
from core.state import StateMachine
from tasks.states import EntryNodeState, EnterGate, Explore, LobbyWait, Prepare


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
        #    ★ 2026-10-21：槽位从 config 取（主人拍板武器放 1 号位），不再硬编码 "4"。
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
        #    该禁的是**移动与转向**（`motion.move` / 拖拽 tap），别把"开图"也当成违规。
        ctx.motion.move.assert_not_called()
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
        ctx.motion.move.assert_not_called()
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
            results = [state.update(ctx) for _ in range(4)]
        self.assertEqual(opened["n"], 1, "确认相位只开一次图（关过就不再开）")
        self.assertTrue(ctx.entry_node_done, "确认成立后必须置位")
        self.assertEqual(results[-1], "Explore")
        self.assertFalse(ctx.entry_node_requested)
        self.assertFalse(ctx.entry_node_pending)
        ctx.inp.key_tap.assert_not_called()
        ctx.inp.key_tap.assert_not_called()
        ctx.motion.move.assert_not_called()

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
           取（主人拍板武器放 1 号位）。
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


if __name__ == "__main__":
    unittest.main(verbosity=2)


class MidTakeoverEntryRequestTests(unittest.TestCase):
    """★ 2026-10-03（主人："角色在室外晃悠好几圈"）：**中途接管也要进楼**。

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
