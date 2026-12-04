# -*- coding: utf-8 -*-
"""位移来源融合（`core/nav.py::fuse_shift` 一组）的**离线回归**（2026-10-01 加）。

为什么有它（这是本班修「室内零产出」的**验收断言**）：
  真机第 10 局（`logs/_f10.log`）室内产出 0、结果迷失。根因是 `NavBrain` 一直用
  **玩家标记的屏幕位移 ΔP** 当"我走了多远"，而**室内「我的位置」地图是相机跟随
  玩家的滚动视图** —— 玩家标记被钉在屏幕固定处，ΔP **恒为 0**
  ⇒ 6 次采样里 5 次误判「位移≈0（卡住或贴墙）」→ 退回随机盲扫。

  这批断言的**核心是"别把真卡住也一起放过"**：
  融合规则是"取模长较大者"，所以它必须同时满足两条相反的要求 ——
    · 室内（ΔP=0、内容在动）→ **不能**判卡住（旧行为的病）
    · 真卡住（两边都为 0）→ **必须**判卡住（不能为了修病而伪报成功）
  只写前一条会得到一个"永远不卡"的假绿实现，所以两条都在这里钉死。

证据（三重独立测量，原始数字 `logs/_diag_indoor_root_cause.json`）：
  ① 相位相关测室内内容平移 +47.7/-32.5 → +108.4/-133.6，与暖棕房间框位移
     +47/-34 → +109/-134 逐像素吻合；0→2 帧累积一致性 **0.0px**。
  ② ECC 给旋转 -0.19°、缩放 x1.0031/y0.9966 ⇒ 纯平移模型成立。
  ③ 室外对照：内容平移 (0,0) 而 ΔP=(-64,-91) ⇒ 室外 ΔP 有效。
  ⇒ 夹具帧就是这三组**真机原帧**（直接读 `logs/`），不是构造的数字。

运行：工作区 Python tools/test_nav_shift.py
"""
import math
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core import nav as navmod          # noqa: E402

# ★ 夹具 = **真机原帧**，直接从 `logs/` 读（与 `test_entry_node.py` 同一约定）。
#   ⚠️ 刻意**不**复制到 `pngshots/`：那会把同一批帧存两份，且 `pngshots/` 同样被
#      `.gitignore` 排除 —— 复制并不能让它入库，只会让"唯一的真源"变成两处。
#   ⚠️ 缺文件 → **直接失败，不 SkipTest**：本项目的铁律是"项数是硬信号"，
#      静默跳过会让套件在别的机器上悄悄少跑 20+ 条断言却仍显示全绿
#      （`test_entry_node.py` 头注释里写死了这条约定）。
FIX = {
    "indoor_a": "logs/_f10_frames/frame_00024.png",
    "indoor_b": "logs/_f10_frames/frame_00031.png",
    "indoor_c": "logs/_f10_frames/frame_00043.png",
    "outdoor_a": "logs/wasd_map_gt/03_cal_w.png",
    "outdoor_b": "logs/wasd_map_gt/05_cal_a.png",
}


def _load(name):
    """读真机原帧的面板灰度图。**缺文件直接 AssertionError**（不跳过计数）。"""
    from core import capture
    rel = FIX[name]
    p = ROOT / rel
    if not p.exists():
        raise AssertionError(
            "实拍样本缺失：%s —— 这批断言靠真机帧钉住"
            "（室内滚动视图 / 室外固定视图），请从原始素材恢复后重跑" % rel)
    g = navmod.panel_gray(capture.imread_true(str(p)))
    if g is None:
        raise AssertionError("实拍样本读不出地图面板：%s" % rel)
    return g


class ContentShiftTests(unittest.TestCase):
    """`content_shift` / `player_shift_from_content` 的纯函数行为。"""

    def test_indoor_shift_matches_room_box(self):
        """★ 室内内容位移必须复现房间框的位移（两个独立观测量互证）。

        `frame_00024 → frame_00031`：`MapReader.rooms()` 的暖棕房间框实测位移
        **(+47, -34)**；相位相关测内容平移 **(+47.7, -32.5)**。两者来自完全不同的
        算法（连通域 bbox vs 频域相关），逐像素吻合 ⇒ 内容位移这个量是真的。
        """
        a, b = _load("indoor_a"), _load("indoor_b")
        s = navmod.content_shift(a, b)
        self.assertIsNotNone(s, "室内两帧必须能测出内容位移")
        dx, dy, resp = s
        self.assertLess(abs(dx - 47.0), 3.0, "内容水平位移应 ≈ +47（实测房间框 +47）")
        self.assertLess(abs(dy + 34.0), 3.0, "内容垂直位移应 ≈ -34（实测房间框 -34）")
        self.assertGreater(resp, 0.4, "有效样本的 resp 实测落在 0.44~0.59")

    def test_indoor_large_shift(self):
        """★ 位移更大时仍能测出，且**单调更大** —— 排除"只能测小位移"的巧合。"""
        a, c = _load("indoor_a"), _load("indoor_c")
        s = navmod.content_shift(a, c)
        self.assertIsNotNone(s)
        dx, dy, _ = s
        self.assertLess(abs(dx - 156.0), 4.0, "0→2 帧内容位移应 ≈ +156")
        self.assertLess(abs(dy + 166.0), 4.0, "0→2 帧内容位移应 ≈ -166")
        self.assertGreater(math.hypot(dx, dy), 200.0, "0→2 的位移必须显著大于 0→1")

    def test_outdoor_content_does_not_move(self):
        """★ 室外对照：视窗固定 ⇒ 内容平移 ≈ 0（保证融合不会误选内容位移）。

        `logs/wasd_map_gt/03_cal_w → 05_cal_a` 是**同一张图一直开着**的两帧，
        内容实测平移 **(0, 0)**，而玩家标记却走了 (-64,-91)。
        若这里测出大位移，说明相位相关在室外会造假 ⇒ 融合规则会把对的 ΔP 丢掉。
        """
        a, b = _load("outdoor_a"), _load("outdoor_b")
        s = navmod.content_shift(a, b)
        self.assertIsNotNone(s)
        dx, dy, _ = s
        self.assertLess(math.hypot(dx, dy), 3.0,
                        "室外视窗固定 ⇒ 内容位移必须 ≈0（实测精确 0）")

    def test_player_shift_is_negated(self):
        """★ 符号：内容向左移 ⇒ 玩家向右走（相机跟随）。

        这条**只能靠实测定**，不能凭直觉：`tools/diag_map_scroll.py` 的叠图
        （红=A 绿=B）显示内容与**暖棕房间框同向**平移 ⇒ 世界本身在屏幕上右移
        ⇒ 玩家实际是向左走的 ⇒ 取负号。写反了表现为"越走越远"。
        """
        self.assertEqual(navmod.player_shift_from_content((47.7, -32.5)),
                         (-47.7, 32.5))
        self.assertEqual(navmod.player_shift_from_content((0.0, 0.0)), (0.0, 0.0))
        self.assertIsNone(navmod.player_shift_from_content(None))

    def test_max_px_guards_against_false_peak(self):
        """★ `content_max_px` 必须真的挡假峰（不是摆设参数）。

        相位相关在**内容几乎不变**时会给一个随机位移；真位移不会超过地图半径。
        直接把 `max_px` 调到极小来验证钳位生效 —— 这样不依赖某个具体的假峰数值。
        """
        a, b = _load("indoor_a"), _load("indoor_b")
        self.assertIsNotNone(navmod.content_shift(a, b, max_px=500.0))
        # 上限调到比真实位移(≈58px)还小 ⇒ **必须**判测不出（而不是返回那个位移）
        self.assertIsNone(navmod.content_shift(a, b, max_px=10.0),
                          "位移超过上限时必须返回 None，否则假峰会被当成真实位移")
        # 边界：刚好放行的上限应仍能测出
        self.assertIsNotNone(navmod.content_shift(a, b, max_px=100.0))

    def test_resp_floor_guards_against_low_confidence(self):
        """★ `content_min_resp` 必须真的生效（否则会被当成摆设参数）。

        ⚠️ 别拿"同一张噪声图 vs 它自己"来测 —— 那样相位相关给 resp=1.0
           （完全相关），反而是最强的情形。要测**门槛本身有没有接线**，
           就得拿一个 resp 已知落在中间的真实样本（实测 ≈0.57），
           把门槛抬到它之上，断言必须判测不出。
        """
        a, b = _load("indoor_a"), _load("indoor_b")
        # 先确认样本自身的 resp 落在 0.4~0.7（否则这条测试的前提不成立）
        dx, dy, resp = navmod.content_shift(a, b)
        self.assertTrue(0.4 < resp < 0.7, "样本 resp 应落在 0.4~0.7，实测 %.3f" % resp)
        # 门槛抬到 0.99 ⇒ 必须判测不出（证明门槛真的参与了判断）
        self.assertIsNone(navmod.content_shift(a, b, min_resp=0.99),
                          "门槛高于样本 resp 时必须返回 None")
        # 门槛降到 0.1 ⇒ 样本必须能测出（证明不是恒返回 None）
        self.assertIsNotNone(navmod.content_shift(a, b, min_resp=0.1))

    def test_degenerate_inputs_return_none(self):
        """形状不符 / 全黑 / 空图 → None（**不抛异常、不猜**）。"""
        import numpy as np
        self.assertIsNone(navmod.content_shift(None, None))
        self.assertIsNone(navmod.content_shift(np.zeros((10, 10), np.uint8), None))
        self.assertIsNone(navmod.content_shift(
            np.zeros((10, 10), np.uint8), np.zeros((12, 12), np.uint8)))
        black = np.zeros((200, 200), np.uint8)
        self.assertIsNone(navmod.content_shift(black, black),
                          "全黑无纹理 → resp 过低，应判测不出")

    def test_panel_gray_uses_hud_panel(self):
        """`panel_gray` 必须裁在 `hud.MAP_PANEL` 上（面板范围只有一处定义）。"""
        import numpy as np
        from core import hud
        img = np.zeros((1080, 1920, 3), np.uint8)
        g = navmod.panel_gray(img)
        x1, y1, x2, y2 = hud.MAP_PANEL
        self.assertEqual(g.shape, (y2 - y1, x2 - x1))

    def test_cost_is_acceptable(self):
        """相位相关的开销必须远小于采样间隔（`sample_min_gap`=4s）。

        ⚠️ 这条是**性能钉子**：若有人把 `phaseCorrelate` 换成逐像素暴力搜索，
           单次开销会从 ~29ms 涨到秒级，把 4 秒的采样窗口吃光。
        """
        a, b = _load("indoor_a"), _load("indoor_b")
        t0 = time.perf_counter()
        for _ in range(5):
            navmod.content_shift(a, b)
        ms = (time.perf_counter() - t0) / 5.0 * 1000.0
        self.assertLess(ms, 300.0, "单次内容位移耗时 %.0fms，超出预算" % ms)


class FuseShiftTests(unittest.TestCase):
    """★ `fuse_shift` 的融合规则 —— 本班修复的**核心判据**。"""

    def test_indoor_picks_content(self):
        """★ 室内场景：ΔP=0（玩家钉子）但内容在动 ⇒ **必须**选内容位移。

        这是本班修的病本身。若这条红，说明"室内零产出"的根因没修掉。
        """
        cp = navmod.player_shift_from_content((47.7, -32.5))     # = (-47.7, 32.5)
        moved, which, note = navmod.fuse_shift((0.0, 0.0), cp)
        self.assertEqual(which, "content")
        self.assertAlmostEqual(moved[0], -47.7, places=6)
        self.assertAlmostEqual(moved[1], 32.5, places=6)

    def test_outdoor_picks_delta_p(self):
        """★ 室外场景：视窗固定 ⇒ 内容位移≈0、ΔP 有效 ⇒ **必须**选 ΔP。

        ⚠️ 这条与上一条**同时**成立才说明融合是对的。只满足室内那条的实现
           （例如"永远用内容位移"）会在这里红掉。
        """
        moved, which, _ = navmod.fuse_shift((-64.0, -91.0), (0.0, 0.0))
        self.assertEqual(which, "delta_p")
        self.assertEqual(moved, (-64.0, -91.0))

    def test_real_stuck_is_still_detected(self):
        """★★ **真卡住必须仍被判成卡住** —— 防"为了修病而永不报卡"的假绿实现。

        两条来源都为 0 时，融合结果必须是 (0,0)（模长 0），
        这样 `READ1` 里 `< 4.0` 的判据仍会触发。
        """
        moved, which, _ = navmod.fuse_shift((0.0, 0.0), (0.0, 0.0))
        self.assertIsNotNone(moved)
        self.assertLess(math.hypot(*moved), 4.0,
                        "两边都为 0 ⇒ 融合结果也必须 ≈0，否则真卡住会被放过")
        # 边界：刚过阈值的微小位移也要保留原样（不放大、不缩小）
        moved2, _, _ = navmod.fuse_shift((1.9, 0.0), (0.0, 1.9))
        self.assertLess(math.hypot(*moved2), 4.0)

    def test_one_sided_sources(self):
        """单边可得时用那一边；两边都不可得 → None（调用方走保守分支）。"""
        moved, which, _ = navmod.fuse_shift((10.0, 0.0), None)
        self.assertEqual((moved, which), ((10.0, 0.0), "delta_p"))
        moved, which, _ = navmod.fuse_shift(None, (0.0, 10.0))
        self.assertEqual((moved, which), ((0.0, 10.0), "content"))
        moved, which, _ = navmod.fuse_shift(None, None)
        self.assertIsNone(moved)
        self.assertEqual(which, "none")

    def test_larger_magnitude_wins(self):
        """规则本身：**取模长较大者**（不是逐轴、不是平均）。"""
        moved, which, _ = navmod.fuse_shift((30.0, 40.0), (10.0, 0.0))   # 50 vs 10
        self.assertEqual(which, "delta_p")
        self.assertEqual(moved, (30.0, 40.0))
        moved, which, _ = navmod.fuse_shift((3.0, 4.0), (60.0, 0.0))     # 5 vs 60
        self.assertEqual(which, "content")
        self.assertEqual(moved, (60.0, 0.0))

    def test_delta_p_mode_is_byte_identical_fallback(self):
        """★ D006 回退：`shift_source="delta_p"` ⇒ 只用 ΔP，行为与改动前一致。

        这条保证"新机制可以整体关掉"，且关掉后**不会**被内容位移影响。
        """
        cp = (100.0, 100.0)                       # 内容位移很大，但回退模式必须无视它
        moved, which, _ = navmod.fuse_shift((0.0, 0.0), cp, source="delta_p")
        self.assertEqual((moved, which), ((0.0, 0.0), "delta_p"),
                         "回退模式下 ΔP=0 就该是 0（旧行为原样）")
        moved, which, _ = navmod.fuse_shift((5.0, 0.0), cp, source="delta_p")
        self.assertEqual((moved, which), ((5.0, 0.0), "delta_p"))

    def test_content_mode_ignores_delta_p(self):
        """诊断模式 `source="content"` ⇒ 只用内容位移。"""
        moved, which, _ = navmod.fuse_shift((100.0, 100.0), (7.0, 0.0),
                                            source="content")
        self.assertEqual((moved, which), ((7.0, 0.0), "content"))
        moved, which, _ = navmod.fuse_shift((100.0, 100.0), None, source="content")
        self.assertIsNone(moved)


class WiringTests(unittest.TestCase):
    """★ 接线：生产路径**真的**会用到内容位移吗（防它被静默摘掉）。

    STATE.md 的血债是「9 个套件没接线 = 等于没写」；同一类错误在本模块的形态是
    "函数写好了但 `READ1` 里没调"。所以这里静态扫源码，确认调用点存在。
    """

    def test_read1_calls_content_shift(self):
        src = (ROOT / "core" / "nav.py").read_text(encoding="utf-8")
        self.assertIn("content_shift(", src, "READ1 必须真的调用 content_shift")
        self.assertIn("fuse_shift(", src, "READ1 必须真的走 fuse_shift 融合")
        self.assertIn("player_shift_from_content(", src, "必须做符号取反")

    def test_baseline_panel_taken_before_close_map(self):
        """⚠️ 基准面板必须在 `_close_map` **之前**取。

        关图会重抓帧（地图是不透明覆盖层），那之后的 `ctx.frame` 是局内画面，
        拿它当基准会算出垃圾位移。这条静态断言防的是**顺序写反**这个具体错误。
        """
        lines = (ROOT / "core" / "nav.py").read_text(encoding="utf-8").splitlines()
        for phase in ("READ0", "READ1"):
            idx = None
            for i, ln in enumerate(lines):
                if ("if ph == self.%s:" % phase) in ln:
                    idx = i
                    break
            self.assertIsNotNone(idx, "找不到 %s 分支" % phase)
            panel_i = close_i = None
            for j in range(idx, min(idx + 60, len(lines))):
                if panel_i is None and "panel = panel_gray(" in lines[j]:
                    panel_i = j
                if close_i is None and "_close_map(" in lines[j]:
                    close_i = j
            self.assertIsNotNone(panel_i, "%s 里没取基准面板" % phase)
            self.assertIsNotNone(close_i, "%s 里没调 _close_map" % phase)
            self.assertLess(panel_i, close_i,
                            "%s：基准面板必须在 _close_map 之前取（关图会重抓帧）" % phase)

    def test_prev_panel_reset_with_p0(self):
        """★ `_prev_panel` 必须和 `p0` 一起失效 —— 否则位移算成"跨了很久"的量。

        这条**必须用行为断言**，不能只查源码里有 `self._prev_panel = None`
        （本班踩到过：那种写法在变异测试里是绿的 —— 把 reset 里那行删掉，
          源码里 `__init__` 的那行还在，字符串断言照样通过）。

        做法：塞入一个基准面板 → 调 `reset()` → 断言它真的被清成 `None`。
        """
        b = navmod.NavBrain({}, log=None)
        import numpy as np
        b._prev_panel = np.zeros((10, 10), np.uint8)
        b.p0 = {"center": (1, 1)}
        b.reset()
        self.assertIsNone(b._prev_panel, "reset() 必须清掉内容位移的基准面板")
        self.assertIsNone(b.p0, "reset() 必须清掉 p0（两者是同一拍的两个观测量）")

    def test_init_has_no_stale_baseline(self):
        """新建的 `NavBrain` 不许带基准（首个采样必须走"没有上一次"的分支）。"""
        b = navmod.NavBrain({}, log=None)
        self.assertIsNone(b._prev_panel)
        self.assertEqual(b._shift_note, "")
        # 没有基准时，第一拍的内容位移必然是 None（不是"猜一个"）
        self.assertIsNone(navmod.content_shift(b._prev_panel, None))

    def test_config_knobs_exist_and_default_auto(self):
        """配置开关必须存在，且默认 auto；回退值必须可表达。"""
        import config
        self.assertEqual(config.NAV.get("shift_source"), "auto")
        self.assertIn("content_min_resp", config.NAV)
        self.assertIn("content_max_px", config.NAV)

    def test_navbrain_reads_shift_source_from_cfg(self):
        """`NavBrain` 必须从 cfg 读开关（而不是硬编码），否则回退开关无效。"""
        b = navmod.NavBrain({"shift_source": "delta_p"}, log=None)
        self.assertEqual(b.shift_source, "delta_p")
        b2 = navmod.NavBrain({}, log=None)
        self.assertEqual(b2.shift_source, "auto", "缺省必须是 auto")


class EndToEndTests(unittest.TestCase):
    """★★★ **端到端**：把真机室内帧喂进 `NavBrain`，看"位移≈0"还报不报。

    这是本班修复的**验收断言** —— 前面那些纯函数测试只证明零件对，
    这一条证明**整条决策链**在室内真的不再误判卡住。

    做法（刻意用**真帧**而不是构造读数）：
      · `ctx.frame` 每次开图换成下一张真机帧；
      · 假 reader 每次都返回**同一个** `player=(1087,540)` —— 这正是真机实测的
        "玩家标记被钉死"；也就是说 ΔP 严格为 0，与 `_f10` 那 5 次误判同构；
      · 于是**唯一**能提供位移的就只有内容平移。
    ⇒ 新行为：走到 TURN（算出有效前进朝向）；旧行为（`shift_source="delta_p"`）：
      报「位移≈0（卡住或贴墙）」。
      同一份数据、同一个状态机，两种开关给出相反结论 ⇒ 这条测试不可能假绿。
    """

    # `logs/_f10.log` 10:06:50 那行真机记录里的目标点与期望朝向：
    #   目标(1420,494)·room 距离 336px｜前进向 -40° 目标向 -8° → 转 +11°
    # ⚠️ 那行的 `前进向 -40°` 是**噪声**（ΔP 恒 0 时的除法残差），
    #    而 `目标向 -8°` 是**对的**（同帧 player/target 相减，平移抵消）。
    TARGET = (1420, 494)
    PLAYER = (1087, 540)

    def _mk_ctx(self):
        """假 ctx：`frame` 是**真机帧**，`grab()` 返回当前帧。"""
        from core import capture

        class _M:
            def __init__(self):
                self.calls = []

            def move(self, forward=1, run=False):
                self.calls.append(("move", forward))

            def stop(self):
                self.calls.append(("stop",))

            def turn_deg(self, d):
                self.calls.append(("turn", round(float(d), 3)))

        class _INP:
            def key_tap(self, k, **kw):
                pass

            def tap(self, x, y, **kw):
                pass

        class _C:
            def __init__(self):
                self.frames = [
                    capture.imread_true(str(ROOT / FIX["indoor_a"])),
                    capture.imread_true(str(ROOT / FIX["indoor_b"])),
                    capture.imread_true(str(ROOT / FIX["indoor_c"])),
                ]
                self.frame = self.frames[0]
                self.motion = _M()
                self.inp = _INP()
                self.logs = []

            def grab(self):
                return self.frame

            def log(self, m):
                self.logs.append(m)

        return _C()

    def _run_case(self, shift_source, same_frame=False):
        """跑一遍 READ0→CALIB→READ1（可反复），返回 (状态机, 假上下文)。

        `same_frame=True`：始终同一帧 ⇒ 内容零位移，用于构造"真卡住"。
        """
        c = self._mk_ctx()
        if same_frame:
            c.frames[1] = c.frames[0]
            c.frames[2] = c.frames[0]
        step = {"n": 0}

        class _R:
            """假 reader：`player` **恒为同一点** —— 这正是真机实测的"标记被钉死"。

            ⚠️ 所以 ΔP 严格为 0，与 `_f10` 那 5 次误判**完全同构**；
               唯一能提供位移的就只剩内容平移 ⇒ 测的正是这次修的东西。
            """

            def read(self, img):
                c.frame = c.frames[step["n"] % len(c.frames)]
                step["n"] += 1
                return {"found": True,
                        "player": {"center": EndToEndTests.PLAYER},
                        "chests": [{"center": EndToEndTests.TARGET}],
                        "rooms": []}

        orig = navmod._READER
        navmod._READER = _R()
        try:
            b = navmod.NavBrain(dict(open_wait=0.0, sample_min_gap=0.0,
                                     calib_move_ticks=2, walk_ticks=2,
                                     max_steps=3, arrive_px=45, turn_gain=1.0,
                                     view_wait=0.0, close_wait=0.0,
                                     shift_source=shift_source),
                                log=c.log)
            t = 1000.0
            for _ in range(60):
                b.tick(c, t, self._act)
                t += 0.02
            return b, c
        finally:
            navmod._READER = orig

    @staticmethod
    def _act(ctx, label, ready, fn, *a):
        """绕过闸门执行动作，并**照生产口径记录 label**。

        ⚠️ 必须记 label：`NavBrain` 把「前进向 … 目标向 …」这类诊断信息放在
           `self.note` 里，而它**只通过 `act(ctx, "导航：" + note, ...)` 的 label
           进入日志**（`NavBrain` 自己不直接打这行）。桩若不记，就永远看不到它，
           测试会误判成"没走到 TURN"（本班踩到过）。
        """
        ctx.log(label)
        fn(*a)
        return True

    def test_new_behavior_does_not_report_stuck(self):
        """★ 新行为：室内（ΔP 恒 0、内容在动）不再报「位移≈0」。"""
        b, c = self._run_case("auto")
        joined = " | ".join(c.logs)
        self.assertNotIn("位移≈0", joined,
                         "室内内容一直在平移，绝不能再判「位移≈0」；日志=%s" % joined)
        self.assertTrue(any("内容平移" in m for m in c.logs),
                        "应当留一行「位移取内容平移」的痕迹；日志=%s" % joined)
        self.assertTrue(any("前进向" in m for m in c.logs), "应当走到 TURN 并算朝向")
        self.assertTrue(b.delta_deg != 0.0, "应当算出非零转角")

    def test_forward_bearing_comes_from_content(self):
        """★ 前进朝向必须由**内容位移**算出，且目标朝向与真机日志逐字一致。

        真机 `_f10.log` 10:06:50 那行（**同一目标点、同一距离**）：
            目标(1420,494)·room 距离 336px｜前进向 -40° 目标向 -8° → 转 +11°
        本测试（真机帧 + 同一个目标）：
            目标(1420,494)·chest 距离 336px｜前进向 146° 目标向 -8° → 转 -154°

        两个量**逐字吻合**（距离 336px、目标向 -8°），唯一变的是 `前进向`：
        旧值 -40° 是"ΔP 恒 0 时的除法噪声"，新值 146° 来自内容位移
        （atan2(+32.5, -47.7) ≈ 145.7°）。
        ⇒ 这条断言同时钉住两件事：① 改的只是坏掉的那个量；
                            ② 其余坐标链（目标/距离）一个都没动。
        """
        b, c = self._run_case("auto")
        notes = [m for m in c.logs if "前进向" in m]
        self.assertTrue(notes, "应当走到 TURN；日志=%s" % " | ".join(c.logs))
        note = notes[0]
        self.assertTrue("146" in note or "145" in note,
                        "前进朝向应 ≈146°（由内容位移算）；实际：%s" % note)
        self.assertNotIn("-40", note, "不应再出现旧的噪声值 -40°：%s" % note)
        self.assertIn("-8", note,
                      "目标朝向应 ≈-8°（与真机日志吻合）；实际：%s" % note)
        self.assertIn("336", note,
                      "距离应仍是 336px（同帧相减，不受位移源影响）；实际：%s" % note)

    def test_old_behavior_would_report_stuck(self):
        """★★ 反向对照：`shift_source="delta_p"`（旧行为）在**同一份数据**上确实报卡住。

        ⚠️ 这条是本测试的**灵魂** —— 没有它，上面两条可能是"状态机恰好没走到那一步"
           造成的假绿。有了它，两份断言互为对照：同一数据、同一状态机，
           唯一差别就是那个开关。
        """
        b, c = self._run_case("delta_p")
        joined = " | ".join(c.logs)
        self.assertIn("位移≈0", joined,
                      "回退模式下 ΔP 恒 0 ⇒ 必须复现旧行为（报位移≈0）；日志=%s" % joined)
        self.assertNotIn("内容平移", joined, "回退模式不许用内容位移")

    def test_real_stuck_reports_under_new_behavior(self):
        """★★ 真卡住（内容也不动）⇒ 新行为**仍必须**报「位移≈0」。

        同一张帧当每次开图 + 玩家标记不动 ⇒ 两条来源都为 0 ⇒ 融合结果 (0,0)
        ⇒ 判据必须触发。这条防的是"修了病顺便把卡住检测废掉"。
        """
        b, c = self._run_case("auto", same_frame=True)
        joined = " | ".join(c.logs)
        self.assertIn("位移≈0", joined,
                      "内容与 ΔP 都不动 ⇒ 真卡住必须仍被判出；日志=%s" % joined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
