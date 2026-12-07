# -*- coding: utf-8 -*-
"""★ 钉子：绿4 雕像交互（特殊区域解锁）—— 主人 2026-10-05 流程 01→05。

锁的是**语义**（等外圈不是连按、只发一次 F、判据用 `DOOR_RING_MIN`），
不锁具体阈值数值 —— 见 `core/statue.py` 模块头。
"""
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import statue as st  # noqa: E402
from core import hud  # noqa: E402


class _Cap:
    def __init__(self):
        self.frame = object()


class _Ctx:
    def __init__(self):
        self.cap = _Cap()
        self.logs = []
        self.taps = []

    @property
    def frame(self):
        return self.cap.frame

    def grab(self):
        pass

    def log(self, m):
        self.logs.append(m)

    class _Inp:
        def __init__(self, outer):
            self.outer = outer

        def key_tap(self, k):
            self.outer.taps.append(k)

    @property
    def inp(self):
        return _Ctx._Inp(self)


class _RingReader:
    """假环读数：按脚本给 `ring_bright` 序列。"""

    def __init__(self, seq):
        self.seq = list(seq)
        self.i = 0

    def read(self, frame):
        v = self.seq[min(self.i, len(self.seq) - 1)]
        self.i += 1
        return {"kind": "gate", "kind_score": 1.0,
                "icon_bright": 0.31, "ring_bright": v}


class WaitRingTests(unittest.TestCase):
    """流程 04：F 交互**等外圈转一圈**（这是解锁完成的关键）。"""

    def test_ring_spinning_then_done(self):
        """★★ 核心：环在转 → 等 → 环消失 ⇒ 判「转完」。"""
        ctx = _Ctx()
        # 环在转（>0.03）×3 帧，然后消失（≤0.03）
        r = _RingReader([0.08, 0.08, 0.08, 0.01, 0.01])
        self.assertTrue(st.wait_ring(ctx, timeout=2.0, reader=r),
                        "环消失应判转完")

    def test_ring_never_seen_is_timeout(self):
        """★ 按 F 前就判"转完"是误判 —— 必须**先看到环在转**才算转完。"""
        ctx = _Ctx()
        r = _RingReader([0.01, 0.01, 0.01])       # 从没看到环在转
        self.assertFalse(st.wait_ring(ctx, timeout=0.5, reader=r),
                         "没看到环在转 ⇒ 不许判转完（防按 F 前就误判）")

    def test_ring_spinning_forever_is_timeout(self):
        """★ 环一直转 ⇒ 超时返回 False（不无限等）。"""
        ctx = _Ctx()
        r = _RingReader([0.08])                   # 永远在转
        self.assertFalse(st.wait_ring(ctx, timeout=0.5, reader=r),
                         "环一直转该超时，不无限等")

    def test_uses_door_ring_min_threshold(self):
        """★ 判据必须用 `hud.DOOR_RING_MIN`（别自己另发明阈值）。"""
        self.assertEqual(hud.DOOR_RING_MIN, 0.03,
                         "DOOR_RING_MIN 语义：环亮占比 ≥ 它 ⇒ 环在转")


class InteractStatueTests(unittest.TestCase):
    """流程 01+04：雕像按 F（**只发一次**，不连按）。"""

    def test_presses_f_once(self):
        """★★ 只发一次 F —— 连按会打断进度（同门的教训）。"""
        ctx = _Ctx()
        # 直接测按 F 逻辑（wait_ring 用桩替换，避免依赖环读数）
        orig = st.wait_ring
        st.wait_ring = lambda c, timeout=None, log=None, reader=None: True
        try:
            ok = st.interact_statue(ctx, None)
        finally:
            st.wait_ring = orig
        self.assertTrue(ok, "应解锁成功")
        self.assertEqual(ctx.taps, ["f"], "必须只按一次 F：%r" % ctx.taps)

    def test_blocked_by_act_gate(self):
        """★ 闸门拦下 ⇒ 不解锁、不硬闯。"""
        ctx = _Ctx()
        orig = st.wait_ring
        st.wait_ring = lambda *a, **k: True
        try:
            ok = st.interact_statue(ctx, lambda *a, **k: False)
        finally:
            st.wait_ring = orig
        self.assertFalse(ok, "闸门拦下不该解锁")
        self.assertEqual(ctx.taps, [], "被拦时不该发键")


class ActiveStatueDetectTests(unittest.TestCase):
    """★ 关图时机**主动识别**绿4（gap：原 `_is_statue` 只在按 F 时被动检测）。

    主人流程 01→05：绿4 是**产出主力**（雕像解锁 → 刷宝箱），必须主动识别。
    ★★ 2026-10-16（坑①）：识别前必须过**局内闸** `hud.hud_present` ——
    离线探针实锤归宿大厅帧被判 绿7（0.744"可信"）⇒ 不过闸就会乱按 F。
    """

    def _route(self):
        import config
        from core.indoor_route import IndoorRoute
        return IndoorRoute(cfg=dict(config.INDOOR_ROUTE), log=lambda m: None)

    def _check(self, r, ctx, mock_locate):
        """跑 `_check_statue`，mock 掉 `RegionNav.locate` / `statue.interact_statue`。"""
        import types
        import core.region_nav as rn
        import core.statue as sm
        called = []
        old_loc, old_int = rn.RegionNav.locate, sm.interact_statue
        rn.RegionNav.locate = mock_locate
        sm.interact_statue = lambda *a, **k: called.append(a) or True
        try:
            ok = r._check_statue(ctx, lambda *a, **k: True)
        finally:
            rn.RegionNav.locate = old_loc
            sm.interact_statue = old_int
        return ok, called

    def _ctx(self):
        """桩 ctx：grab() 把帧换成**假局内帧**（让 hud_present 判 True）。"""
        import numpy as np
        import types
        # hud_present 判据 = 底部 Tab 提示白字亮度 ≥120 ⇒ 直接铺一张白图
        frame = np.full((1080, 1920, 3), 255, np.uint8)
        return types.SimpleNamespace(frame=frame, grab=lambda: None)

    def _lobby_ctx(self):
        """桩 ctx：黑帧（模拟大厅/桌面 —— hud_present 判 False）。"""
        import numpy as np
        import types
        frame = np.zeros((1080, 1920, 3), np.uint8)
        return types.SimpleNamespace(frame=frame, grab=lambda: None)

    def test_green4_triggers_statue_interact(self):
        """★★ 核心：识别到绿4 ⇒ 调 `interact_statue`（雕像交互）。"""
        r = self._route()
        ok, called = self._check(
            r, self._ctx(), lambda self, img: ("绿4", 0.90, True))
        self.assertTrue(ok, "绿4 应触发雕像交互")
        self.assertEqual(len(called), 1, "应调一次 interact_statue：%r" % called)

    def test_other_region_does_nothing(self):
        """★ 非绿4 ⇒ 不动（别在走廊/其他区域乱按 F）。"""
        r = self._route()
        ok, called = self._check(
            r, self._ctx(), lambda self, img: ("红4", 0.90, True))
        self.assertFalse(ok, "非绿4 不该触发")
        self.assertEqual(called, [], "非绿4 不该按 F：%r" % called)

    def test_uncertain_region_does_nothing(self):
        """★ 识别**不确定**（相似度 < 0.70）⇒ 不动（不硬认）。"""
        r = self._route()
        ok, called = self._check(
            r, self._ctx(), lambda self, img: (None, 0.55, False))   # 不确定
        self.assertFalse(ok, "不确定不该触发")
        self.assertEqual(called, [], "不确定不该按 F：%r" % called)

    def test_lobby_frame_blocked_by_hud_gate(self):
        """★★★ 坑①核心钉：非局内帧（大厅）⇒ **必须被局内闸挡下，不进识别器**。

        离线探针实锤：`_s3_frames/frame_00003`（归宿大厅）被判 绿7（0.744）——
        ⇒ 没有这道闸，大厅就可能被认成绿4 ⇒ 在大厅乱按 F。
        """
        r = self._route()
        locate_called = []

        def _spy_locate(self, img):
            locate_called.append(img)
            return ("绿4", 0.95, True)      # 就算识别器说绿4，也不许走到这
        ok, called = self._check(r, self._lobby_ctx(), _spy_locate)
        self.assertFalse(ok, "大厅帧不该触发（必须被局内闸挡下）")
        self.assertEqual(called, [], "大厅帧不该按 F")
        self.assertEqual(locate_called, [],
                         "局内闸挡下 ⇒ 根本不该喂帧给识别器：%r" % locate_called)

    def test_none_frame_blocked_by_hud_gate(self):
        """★ 坑①配套钉：帧读不到基准（hud_present=None）⇒ 也不识别（不硬认）。"""
        import types
        r = self._route()
        locate_called = []

        def _spy_locate(self, img):
            locate_called.append(img)
            return ("绿4", 0.95, True)
        ctx = types.SimpleNamespace(frame=None, grab=lambda: None)
        ok, called = self._check(r, ctx, _spy_locate)
        self.assertFalse(ok, "读不到基准不该触发")
        self.assertEqual(locate_called, [], "None 帧不许喂识别器")

    def test_exception_is_swallowed(self):
        """★ 识别异常 ⇒ 吞掉（绿4 检测不是主线必要环节，不能拖垮路线）。"""
        r = self._route()

        def _boom(self, img):
            (_ for _ in ()).throw(RuntimeError("boom"))
        ok, _ = self._check(r, self._ctx(), _boom)
        self.assertFalse(ok, "异常应返回 False（不影响路线）")


class PCStatueRingTests(unittest.TestCase):
    """2026-11-30 PC 端雕像 [F] 浮标扫寻 + 上方金色进度环检测与 D006。"""

    def test_pc_statue_ring_ratio_synthetic_and_wait_ring(self):
        import cv2
        import numpy as np
        import config

        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(st.pc_statue_ring_ratio(blank), 0.0)

        gold_img = blank.copy()
        cv2.circle(gold_img, (734, 392), 55, (0, 215, 255), thickness=8)
        self.assertGreater(st.pc_statue_ring_ratio(gold_img), st.PC_STATUE_RING_MIN)

        frames = [gold_img, gold_img, blank]

        class _PCtx(_Ctx):
            def __init__(self):
                super().__init__()
                self.idx = 0

            def grab(self):
                self.cap.frame = frames[min(self.idx, len(frames) - 1)]
                self.idx += 1

        orig_flag = config.GLOBAL_ROUTE.get("statue_pc_ring_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = True
            c1 = _PCtx()
            self.assertTrue(
                st.wait_ring(c1, timeout=1.0, reader=_RingReader([0.0])),
                "PC 金环出现后消失应判解锁完成",
            )
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = False
            c2 = _PCtx()
            self.assertFalse(
                st.wait_ring(c2, timeout=0.35, reader=_RingReader([0.0])),
                "D006 statue_pc_ring_enabled=False 仅看旧门环，不读 PC 金环",
            )
        finally:
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = orig_flag

    def test_pc_statue_ring_real_samples_if_present(self):
        import cv2
        import numpy as np

        p01 = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置样本&总路线指引样本\01特殊区域解锁步骤-到雕像旁按下交互键.png"
        p04 = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置样本&总路线指引样本\04特殊区域解锁步骤-共通步骤-F交互等外圈转一圈.png"
        if not (os.path.isfile(p01) and os.path.isfile(p04)):
            self.skipTest("外部雕像样本不存在")
        im01 = cv2.imdecode(np.fromfile(p01, dtype=np.uint8), cv2.IMREAD_COLOR)
        im04 = cv2.imdecode(np.fromfile(p04, dtype=np.uint8), cv2.IMREAD_COLOR)
        r01 = st.pc_statue_ring_ratio(im01)
        r04 = st.pc_statue_ring_ratio(im04)
        self.assertLess(r01, st.PC_STATUE_RING_MIN)
        self.assertGreater(r04, st.PC_STATUE_RING_MIN)

    def test_interact_statue_sweeps_until_badge_found_and_d006(self):
        import numpy as np
        import config

        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        turns = []

        class _SCtx(_Ctx):
            def __init__(self):
                super().__init__()
                self.cap.frame = img
                self.motion = types.SimpleNamespace(
                    turn_deg=lambda d: turns.append(d) or True
                )

        seq = iter([None, None, (734.0, 487.0)])
        orig_find = st._find_statue_badge
        orig_wait = st.wait_ring
        orig_pc = config.GLOBAL_ROUTE.get("statue_pc_ring_enabled", True)
        orig_sw = config.GLOBAL_ROUTE.get("statue_sweep_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = True
            config.GLOBAL_ROUTE["statue_sweep_enabled"] = True
            st._find_statue_badge = lambda _f: next(seq, (734.0, 487.0))
            st.wait_ring = lambda c, timeout=None, log=None, reader=None: True
            c1 = _SCtx()
            act = lambda _c, _w, _r, fn, *a: (fn(*a), True)[1]
            self.assertTrue(st.interact_statue(c1, act))
            self.assertEqual(turns, [45.0, 45.0])
            self.assertEqual(c1.taps, ["f"])
            self.assertEqual(c1._statue_badge_xy, (734.0, 487.0))

            # D006：关闭 statue_sweep_enabled 不扫视直接按 F
            turns.clear()
            config.GLOBAL_ROUTE["statue_sweep_enabled"] = False
            st._find_statue_badge = lambda _f: None
            c2 = _SCtx()
            self.assertTrue(st.interact_statue(c2, act))
            self.assertEqual(turns, [])
            self.assertEqual(c2.taps, ["f"])
        finally:
            st._find_statue_badge = orig_find
            st.wait_ring = orig_wait
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = orig_pc
            config.GLOBAL_ROUTE["statue_sweep_enabled"] = orig_sw

    def test_pc_ring_diag_off_wait_ring_equivalence(self):
        """改动C D006：statue_f_diag_enabled=False 时 wait_ring 检测结论不变、零新增汇总日志。"""
        import cv2
        import numpy as np
        import config

        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        gold = blank.copy()
        cv2.circle(gold, (734, 392), 55, (0, 215, 255), thickness=8)
        frames = [gold, gold, blank]

        class _PCtx(_Ctx):
            def __init__(self):
                super().__init__()
                self.idx = 0

            def grab(self):
                self.cap.frame = frames[min(self.idx, len(frames) - 1)]
                self.idx += 1

        orig_pc = config.GLOBAL_ROUTE.get("statue_pc_ring_enabled", True)
        orig_diag = config.GLOBAL_ROUTE.get("statue_f_diag_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = True
            # 诊断关：金环出现后消失仍判解锁完成，但不输出「金环占比」汇总
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = False
            c_off = _PCtx()
            self.assertTrue(st.wait_ring(c_off, timeout=1.0,
                                         reader=_RingReader([0.0]), log=c_off.log))
            self.assertFalse(any("金环占比" in m for m in c_off.logs),
                             "D006 关闭应零新增汇总日志：%r" % c_off.logs)
            # 诊断开：同样判解锁完成，且输出汇总（证明开关真实生效）
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = True
            c_on = _PCtx()
            self.assertTrue(st.wait_ring(c_on, timeout=1.0,
                                         reader=_RingReader([0.0]), log=c_on.log))
            self.assertTrue(any("金环占比" in m for m in c_on.logs),
                            "诊断开应输出金环占比汇总：%r" % c_on.logs)
        finally:
            config.GLOBAL_ROUTE["statue_pc_ring_enabled"] = orig_pc
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = orig_diag


class StatueFDiagTests(unittest.TestCase):
    """2026-11-30 agent-6 改动C：按 F 诊断（[F] 打分日志 / snap_cb 前后抓帧 /
    wait_ring 最大占比汇总）与 statue_f_diag_enabled D006 关闭等价（纯观测、不新增输入）。"""

    def _act(self):
        return lambda _c, _w, _r, fn, *a: (fn(*a), True)[1]

    def test_f_diag_logs_badge_score_hit_and_miss(self):
        import config
        orig_find = st._find_statue_badge
        orig_wait = st.wait_ring
        orig_diag = config.GLOBAL_ROUTE.get("statue_f_diag_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = True
            st.wait_ring = lambda c, timeout=None, log=None, reader=None: True
            # 命中：输出 center/score/scale
            st._find_statue_badge = lambda _f: ((734.0, 487.0), 0.71, 0.85)
            c1 = _Ctx()
            self.assertTrue(st.interact_statue(c1, self._act(), log=c1.log))
            self.assertEqual(c1.taps, ["f"])
            self.assertTrue(any("[雕像][F] 浮标 center=(734.0,487.0)" in m
                                and "score=0.710" in m and "scale=0.85" in m
                                for m in c1.logs), c1.logs)
            # 未命中：输出 best score（仍按 F 兜底）
            st._find_statue_badge = lambda _f: (None, 0.41, 0.75)
            c2 = _Ctx()
            self.assertTrue(st.interact_statue(c2, self._act(), log=c2.log))
            self.assertEqual(c2.taps, ["f"])
            self.assertTrue(any("浮标未命中 best score=0.410" in m for m in c2.logs),
                            c2.logs)
        finally:
            st._find_statue_badge = orig_find
            st.wait_ring = orig_wait
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = orig_diag

    def test_snap_cb_called_pre_and_post_once_each(self):
        import config
        orig_wait = st.wait_ring
        orig_diag = config.GLOBAL_ROUTE.get("statue_f_diag_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = True
            st.wait_ring = lambda c, timeout=None, log=None, reader=None: True
            snaps = []
            c = _Ctx()
            self.assertTrue(st.interact_statue(
                c, self._act(), snap_cb=lambda tag: snaps.append(tag)))
            self.assertEqual(snaps, ["statue_f_pre", "statue_f_post"],
                             "按 F 前后各抓一帧：%r" % snaps)
            self.assertEqual(c.taps, ["f"], "诊断不新增输入")
        finally:
            st.wait_ring = orig_wait
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = orig_diag

    def test_diag_off_zero_new_logs_snaps_and_taps_still_f(self):
        import config
        orig_wait = st.wait_ring
        orig_diag = config.GLOBAL_ROUTE.get("statue_f_diag_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = False
            st.wait_ring = lambda c, timeout=None, log=None, reader=None: True
            snaps = []
            c = _Ctx()
            self.assertTrue(st.interact_statue(
                c, self._act(), log=c.log, snap_cb=lambda tag: snaps.append(tag)))
            self.assertEqual(snaps, [], "D006 关闭零新增抓帧")
            self.assertEqual(c.taps, ["f"], "D006 关闭 taps 仍 ==['f']（不新增输入）")
            # 逐字节等同现状：只剩既有的「已按 F」日志，无 [F] 打分/金环汇总
            self.assertEqual(c.logs, ["[雕像] 已按 F → 等外圈转一圈（流程 04）"],
                             "D006 关闭应零新增日志：%r" % c.logs)
        finally:
            st.wait_ring = orig_wait
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = orig_diag

    def test_wait_ring_summary_on_timeout_and_done_and_d006(self):
        import config
        orig_diag = config.GLOBAL_ROUTE.get("statue_f_diag_enabled", True)
        try:
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = True
            # 超时分支：环一直转 → False，且输出最大占比/seen 汇总
            c_to = _Ctx()
            self.assertFalse(st.wait_ring(c_to, timeout=0.3, log=c_to.log,
                                          reader=_RingReader([0.08])))
            self.assertTrue(any("等外圈超时" in m for m in c_to.logs), c_to.logs)
            self.assertTrue(any("金环占比 max=" in m and "seen=True" in m
                                for m in c_to.logs), c_to.logs)
            # 转完分支：环转后消失 → True，且输出汇总
            c_ok = _Ctx()
            self.assertTrue(st.wait_ring(c_ok, timeout=2.0, log=c_ok.log,
                                         reader=_RingReader([0.08, 0.08, 0.01])))
            self.assertTrue(any("外圈转完" in m for m in c_ok.logs), c_ok.logs)
            self.assertTrue(any("金环占比 max=" in m for m in c_ok.logs), c_ok.logs)
            # D006 关闭：超时仍输出既有超时日志，但零新增汇总
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = False
            c_off = _Ctx()
            self.assertFalse(st.wait_ring(c_off, timeout=0.3, log=c_off.log,
                                          reader=_RingReader([0.08])))
            self.assertTrue(any("等外圈超时" in m for m in c_off.logs), c_off.logs)
            self.assertFalse(any("金环占比" in m for m in c_off.logs),
                             "D006 关闭零新增汇总：%r" % c_off.logs)
        finally:
            config.GLOBAL_ROUTE["statue_f_diag_enabled"] = orig_diag


class Fix184617StatueRoiTests(unittest.TestCase):
    """2026-12-02 184617：雕像 [F] 浮标 ROI 左移（实拍 185149 浮标 @(214,381)）+ D006 回退。"""

    def test_184617_left_badge_roi_and_d006_rollback(self):
        """默认左移 ROI 命中实拍浮标 (214,381)；D006 回退大 ROI 必须不再命中。"""
        import cv2
        import config
        from unittest import mock

        frame_path = os.path.join(ROOT, "logs", "live_snaps_20261202_184617",
                                  "185149_030_statue_f_pre.jpg")
        if not os.path.isfile(frame_path):
            self.skipTest("185149_030_statue_f_pre.jpg 不存在")
        frame = cv2.imread(frame_path)
        self.assertIsNotNone(frame, "实拍帧读取失败")
        center, score, _scale = st._find_statue_badge(frame)
        self.assertIsNotNone(center, "默认 statue_badge_roi 应命中左侧 [F] 浮标")
        self.assertLessEqual(abs(center[0] - 214), 20,
                             "命中点 x 应贴近实拍浮标 214：%r" % (center,))
        self.assertLessEqual(abs(center[1] - 381), 20,
                             "命中点 y 应贴近实拍浮标 381：%r" % (center,))
        self.assertGreaterEqual(score, 0.70,
                                "默认 ROI 打分应 ≥0.70：%.4f" % score)
        with mock.patch.dict(config.GLOBAL_ROUTE,
                             {"statue_badge_roi": (0.22, 0.22, 0.78, 0.75)}):
            center_rb, score_rb, _ = st._find_statue_badge(frame)
            self.assertIsNone(
                center_rb,
                "D006 回退 ROI 不得再命中浮标：score=%.4f" % score_rb)


class _PickCtx:
    """雕像 P0-4 单测桩：可变帧 + 记录按键/日志/抓帧次数。"""

    def __init__(self, frame=None):
        self.frame = frame if frame is not None else object()
        self.logs = []
        self.taps = []
        self.grabs = 0

    def log(self, msg):
        self.logs.append(msg)

    def grab(self):
        self.grabs += 1

    class _Inp:
        def __init__(self, outer):
            self.outer = outer

        def key_tap(self, key):
            self.outer.taps.append(key)

    @property
    def inp(self):
        return _PickCtx._Inp(self)


class FixB28StatuePickupClearTests(unittest.TestCase):
    """2026-12-06 b28 P0-4：雕像按 F 前清「可拾取」面板（先 H 后按需 ESC）。"""

    _BADGE_A = ((700.0, 480.0), 0.70, 0.85)
    _BADGE_B = ((734.0, 487.0), 0.75, 0.90)

    def _run(self, pickup_seq, badge_seq, *, use_act=True, clear_flag=None,
             pickup_fn=None):
        ctx = _PickCtx()
        badge_i = {"i": 0}

        def fake_find(_frame):
            i = badge_i["i"]
            badge_i["i"] = min(i + 1, len(badge_seq) - 1)
            return badge_seq[i]

        pick_i = {"i": 0}

        def fake_pickup(_frame):
            i = pick_i["i"]
            pick_i["i"] += 1
            return dict(pickup_seq[min(i, len(pickup_seq) - 1)])

        def act(_ctx, _label, _ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
            return True

        orig = (st._find_statue_badge, st._read_statue_pickup,
                st.wait_ring, st.PICKUP_CLEAR_SETTLE)
        st._find_statue_badge = fake_find
        st._read_statue_pickup = pickup_fn if pickup_fn is not None else fake_pickup
        st.wait_ring = lambda *a, **k: True
        st.PICKUP_CLEAR_SETTLE = 0.0
        try:
            if clear_flag is None:
                ok = st.interact_statue(ctx, act if use_act else None,
                                        log=ctx.log)
            else:
                import config
                from unittest import mock
                with mock.patch.dict(
                        config.GLOBAL_ROUTE,
                        {"statue_clear_pickup_before_f_enabled": clear_flag}):
                    ok = st.interact_statue(ctx, act if use_act else None,
                                            log=ctx.log)
        finally:
            (st._find_statue_badge, st._read_statue_pickup,
             st.wait_ring, st.PICKUP_CLEAR_SETTLE) = orig
        return ok, ctx

    def test_pickup_panel_then_h_then_f_and_badge_relocated(self):
        """面板在 → 先按 H 清掉 → 重定位浮标 → 再按 F；taps == ['h','f']。"""
        ok, ctx = self._run(
            [{"found": True, "keys": ["可拾取", "拾取全部"], "texts": []},
             {"found": False, "keys": [], "texts": []}],
            [self._BADGE_A, self._BADGE_B])
        self.assertTrue(ok)
        self.assertEqual(ctx.taps, ["h", "f"])
        self.assertEqual(tuple(ctx._statue_badge_xy), self._BADGE_B[0],
                         "清面板后必须重定位雕像浮标")
        self.assertTrue(any("可拾取" in m and "清面板" in m
                            for m in ctx.logs), ctx.logs)
        self.assertTrue(any("面板已清除" in m for m in ctx.logs), ctx.logs)

    def test_h_then_esc_when_panel_still_there(self):
        """按 H 后背包满面板未消 → 第 2 次改按 ESC → 再按 F。"""
        ok, ctx = self._run(
            [{"found": True, "keys": ["可拾取"], "texts": []},
             {"found": True, "keys": ["可拾取"], "texts": []},
             {"found": False, "keys": [], "texts": []}],
            [self._BADGE_A, self._BADGE_B])
        self.assertTrue(ok)
        self.assertEqual(ctx.taps, ["h", "esc", "f"])
        self.assertTrue(any("改按 ESC" in m for m in ctx.logs), ctx.logs)
        self.assertEqual(tuple(ctx._statue_badge_xy), self._BADGE_B[0])

    def test_d006_off_no_h_esc_only_f(self):
        """statue_clear_pickup_before_f_enabled=False → 直接按 F（旧行为），不读拾取面板。"""
        def _boom(_frame):
            raise AssertionError("D006 关闭时不许读拾取面板")

        ok, ctx = self._run([{"found": True}], [self._BADGE_A],
                            clear_flag=False, pickup_fn=_boom)
        self.assertTrue(ok)
        self.assertEqual(ctx.taps, ["f"])
        self.assertFalse(any("拾取" in m or "面板" in m for m in ctx.logs),
                         "D006 关闭不得出现任何清面板日志：%r" % ctx.logs)

    def test_no_panel_zero_new_keys_and_zero_new_logs(self):
        """无「可拾取」面板 → 按键/日志与 D006 关闭逐字节一致。"""
        ok_on, ctx_on = self._run(
            [{"found": False, "keys": [], "texts": []}], [self._BADGE_A])
        ok_off, ctx_off = self._run(
            [{"found": False, "keys": [], "texts": []}], [self._BADGE_A],
            clear_flag=False)
        self.assertTrue(ok_on)
        self.assertTrue(ok_off)
        self.assertEqual(ctx_on.taps, ["f"])
        self.assertEqual(ctx_on.taps, ctx_off.taps)
        self.assertEqual(ctx_on.logs, ctx_off.logs,
                         "无面板时不得新增任何日志")
        self.assertEqual(ctx_on.grabs, 0, "无面板时不得额外 grab")

    def test_act_none_compat_direct_h_and_f(self):
        """act=None 分支：直接 ctx.inp.key_tap，仍先 H 清面板再 F。"""
        ok, ctx = self._run(
            [{"found": True, "keys": ["拾取全部"]},
             {"found": False, "keys": []}],
            [self._BADGE_A, self._BADGE_B], use_act=False)
        self.assertTrue(ok)
        self.assertEqual(ctx.taps, ["h", "f"])

    def test_real_statue_pre_frames_pickup_read(self):
        """实拍 202002_043 有面板 / 202019_046 无面板（缺失则跳过）。"""
        import cv2
        base = os.path.join(
            os.path.expanduser("~"), "AppData", "Local",
            "IdentityV-Assistant", "journal", "live_snaps")
        cases = (("202002_043_statue_f_pre.jpg", True),
                 ("202019_046_statue_f_pre.jpg", False))
        for name, expected in cases:
            path = os.path.join(base, name)
            if not os.path.exists(path):
                self.skipTest("实拍帧缺失：%s" % path)
            frame = cv2.imread(path)
            self.assertIsNotNone(frame)
            r = st._read_statue_pickup(frame)
            self.assertEqual(bool(r.get("found")), expected,
                             "%s 期望 found=%s，实际 %r"
                             % (name, expected, r))


if __name__ == "__main__":
    unittest.main()
