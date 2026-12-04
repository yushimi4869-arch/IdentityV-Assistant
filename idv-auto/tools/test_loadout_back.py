# -*- coding: utf-8 -*-
"""`LoadoutFiller.run()` 的**收尾**回归：不管成功/停手/异常，界面都要退回大厅。

★★ 为什么单独一个文件（2026-09-30 真机踩到，会**卡死整局**）：
   真机实测（14:23:37~14:24:55）：背包 6 格满了但槽 6 是「祝祷铃」而不是清单要的
   「祝祷烟炉」⇒ 判"缺 1 件" → 点商品卡片加购 → **格子已满、占用数没 +1**
   → 按铁律**停手**（这一步是对的）→ 但 `run()` 当时只在 `ok=True` 时才调
   `back_to_lobby()` ⇒ 界面**留在购买页**，`Prepare` 要点的「开始推演」
   **不在那个界面上** ⇒ 日志每 2 秒刷一条 `[Prepare] 背包=未读…`，**永远不进局**，
   整局时间全耗光。
   旧回归 `selftest.py::[44]` 只测**纯函数**（`slot_centers`/`check`/实拍帧读数），
   **完全没覆盖 `run()` 的退出路径** —— 与"死锁溜过 899/899"是同一类漏洞。

本文件钉三条：
  ① 停手（`ok=False`）→ **仍然**退回大厅；
  ② 异常 → **仍然**退回大厅；
  ③ 没动过界面（不在大厅也不在购买页）→ **不点**返回箭头（不白按），
     且 `dry=True` 时**一个输入都不发**。

运行：工作区 Python tools/test_loadout_back.py
"""
import os
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.loadout import LoadoutFiller   # noqa: E402
import config                            # noqa: E402
from tasks.states import READY           # noqa: E402


def make(**kw):
    f = LoadoutFiller(Mock(), Mock(), log=lambda *_: None, **kw)
    f.lr = Mock()
    f.lr._find.return_value = None          # 默认：既不在大厅
    return f


def make_in_lobby(**kw):
    """在**大厅**的桩：`lr._find` 对「开始推演」返回命中（`skipped` 路径要先确认在大厅）。"""
    f = make(**kw)
    _lobby = {"text": "开始推演", "cx": 1800, "cy": 1030}
    f.lr._find.side_effect = lambda items, key, exact=False: (
        _lobby if key == "开始推演" else None)
    f.lr._wait.return_value = (True, [], 0.0)
    f.lr._click_item = Mock()
    return f


#: 摆位桩 —— **跳过摆位**（报 `skipped=True`），把流程直接送到购买段。
#: ★ 为什么本文件要它（2026-10-21）：`run()` 现在**先做背包摆位**（免费、零花费），
#:   而本文件钉的是"购买段的退出路径一定要退回大厅"。摆位在离线桩里跑不起来
#:   （缺采帧通道）⇒ 真实实现会报 `skipped=True` 并照旧走购买段 —— 桩要跟真实行为一致。
_SKIPPED = dict(ok=False, missing=[], touched=False, skipped=True,
                reason="离线桩：跳过摆位")


def _lobby_items():
    """最低限度的"大厅"OCR 结果：只含 `run()` 用到的两个锚点。

    `skipped=True` 那条路要先确认在大厅（`KEY_LOBBY`），再点底部导航「背包」。
    """
    return [{"text": "开始推演", "cx": 1800, "cy": 1030},
            {"text": "背包", "cx": 516, "cy": 1027}]


class ReturnToLobbyTests(unittest.TestCase):
    def test_stop_early_still_returns_to_lobby(self):
        """① 在购买页"停手"（ok=False）→ **必须**退回大厅（本班真机 bug 的钉子）。"""
        f = make_in_lobby()
        f._scan = lambda img=None: (None, _lobby_items())
        f._arrange = lambda want=None: dict(_SKIPPED)

        def _stop(out, img, items, want, only=None):
            # 桩照真实实现的样子**就地改 out 并返回它**（真实现就是 `return out`）
            out["ok"] = False
            out["reason"] = "离线桩：加购后格子数没 +1 → 停手"
            return out

        f._fill_on_page = _stop
        with patch("core.loadout.read_slots", return_value={"slots": [1] * 6}), \
                patch.object(f, "back_to_lobby", return_value=True) as back:
            r = f.run()
        self.assertFalse(r["ok"])
        back.assert_called_once()            # ★ 核心断言
        self.assertTrue(r.get("back_to_lobby"), "退回结果要回填到 out")
        self.assertIn("停手", r["reason"])

    def test_exception_still_returns_to_lobby(self):
        """② 流程抛异常 → 仍然退回大厅（界面可能已经动过）。"""
        f = make_in_lobby()
        f._scan = lambda img=None: (None, _lobby_items())
        f._arrange = lambda want=None: dict(_SKIPPED)
        f._fill_on_page = Mock(side_effect=RuntimeError("离线桩：炸"))
        with patch("core.loadout.read_slots", return_value={"slots": [1] * 6}), \
                patch.object(f, "back_to_lobby", return_value=True) as back:
            r = f.run()
        self.assertFalse(r["ok"])
        self.assertIn("RuntimeError", r["reason"])
        back.assert_called_once()            # ★ 核心断言

    def test_arrange_runs_before_any_purchase(self):
        """★★ 2026-10-21 新增：**摆位必须排在购买前面**（否则重复花钱）。

        真机实录：包里已有谎言之眼（但在槽 6）、清单要它在槽 2 ⇒ 若先买，
        会再买一份 25000 的谎言之眼，而其实只要**拖一下**（免费）就够了。
        """
        order = []
        f = make()
        f._scan = lambda img=None: (None, [])

        def _arr(want=None):
            order.append("arrange")
            return dict(_SKIPPED, ok=True, reason="槽 1/2 已就位")

        def _fill(*a, **kw):
            order.append("fill")
            return dict(ok=True)

        f._arrange = _arr
        f._fill_on_page = _fill
        with patch.object(f, "back_to_lobby", return_value=True):
            f.run()
        self.assertEqual(order, ["arrange"], "摆位成功就不该再进购买段")

    def test_not_touched_does_not_click_back(self):
        """③ 没动过界面（不在大厅、也不在购买页）→ **不点**返回箭头。"""
        f = make()                            # lr._find 默认返回 None
        f._scan = lambda img=None: (None, [])
        with patch("core.loadout.read_slots", return_value={"slots": []}), \
                patch.object(f, "back_to_lobby", return_value=True) as back:
            r = f.run()
        self.assertFalse(r["ok"])
        back.assert_not_called()             # ★ 没动过就不该去点
        self.assertIsNone(r.get("back_to_lobby"))

    def test_dry_never_sends_input(self):
        """③b `dry=True` → 一个输入都不发（连"退回大厅"也不许点）。"""
        f = make(dry=True)
        f._scan = lambda img=None: (None, [])
        f._fill_on_page = lambda out, img, items, want: dict(
            out, ok=False, reason="dry：只报计划")
        with patch("core.loadout.read_slots", return_value={"slots": [1] * 6}), \
                patch.object(f, "back_to_lobby", return_value=True) as back:
            r = f.run()
        back.assert_not_called()
        self.assertEqual(f.inp.method_calls, [], "dry 模式不许有任何输入")


class LoadoutGateTests(unittest.TestCase):
    """★ `config.LOADOUT["enabled"]` 总闸（主人 2026-09-30：「测室外就别买道具了」）。

    为什么值得钉：这个开关决定"每局要不要真花墨迹买六件套"，而**输一局道具全掉**
    ⇒ 开关一旦失效（或反过来恒不买），要么白亏墨迹、要么室内段没道具可用。
    ⚠️ 必须**两侧都测**：只测"关掉不买"的话，把开关焊死成 False 也能全绿。
    """

    class _Inp:
        def __init__(self, taps):
            self._taps = taps

        def key_tap(self, key):
            self._taps.append(("tap", key))

        def tap(self, x, y, **kw):
            self._taps.append(("click", x, y))

    class _Perceive:
        settle = {"found": False, "keys": []}
        ui_mode = {"mode": "lobby"}

    class _Ctx:
        def __init__(self):
            self.taps = []
            self.inp = LoadoutGateTests._Inp(self.taps)
            self.frame = object()
            self.cap = object()                 # 有 cap/inp ⇒ 不会走"缺通道跳过"
            self.quota = None
            self.strict = False
            self.logs = []
            self._idv_repair_done = True        # 跳过开局维修，只考补道具那一段
            self._idv_loadout_done = False

        def perceive(self):
            return LoadoutGateTests._Perceive()

        def log(self, m):
            self.logs.append(m)

    def _drive(self, enabled):
        from tasks.states import Prepare
        called = []

        class _Filler:
            def __init__(self, *a, **kw):
                called.append(1)

            def run(self):
                return dict(ok=True, bought=[], spent=0, reason="离线桩")

        ctx = self._Ctx()
        prep = Prepare()
        prep._click_start_game = lambda c: None
        with patch("core.loadout.LoadoutFiller", _Filler), \
                patch.dict(config.LOADOUT, {"enabled": enabled}), \
                patch.dict(READY, {"lobby_dialog": False}):
            prep.update(ctx)
        return called, ctx

    def test_disabled_never_buys(self):
        """关掉 ⇒ **一次都不调** `LoadoutFiller`（省墨迹）。"""
        called, _ = self._drive(False)
        self.assertEqual(called, [], "关掉后仍在买道具")

    def test_enabled_actually_buys(self):
        """开 ⇒ 真的调（证明这个开关**有区分度**，不是恒不买）。"""
        called, _ = self._drive(True)
        self.assertEqual(len(called), 1, "开着却没买")

    def test_default_is_disabled_for_outdoor_tests(self):
        """★★ 2026-10-21 主人拍板：**默认改开**——已进入室内产出段
        （start_at=31 绿4 路线 + 夜视仪需要道具），原"室外段别买"的前提已过。
        输一局道具全掉 ⇒ 每局必须补（主人 2026-09-30 第一条 ground truth）。
        旧钉子语义反转保留（防后人不知道这条历史），断言随拍板更新。"""
        self.assertTrue(config.LOADOUT["enabled"],
                        "主人 2026-10-21 拍板：室内产出段默认买道具（输一局全掉）")

    def test_cutting_loadout_does_not_block_empty_bag_dialog(self):
        """关掉补道具**不许**连带卡住"背包为空"弹窗 —— 否则会卡在大厅。

        这两条是**独立**通路：不买 → 背包为空 → 每局都弹模态框 →
        必须仍由 `_confirm_empty_bag` 点掉。
        """
        from core import hud as _hud
        from tasks.states import Prepare

        class _Dlg:
            def read(self, frame):
                return dict(found=True, buttons={"确定": (960, 700)}, ms=1.0,
                            title="当前背包为空，是否继续匹配？")

        ctx = self._Ctx()
        prep = Prepare()
        self.assertEqual(ctx.taps, [])
        with patch.object(_hud, "BagEmptyDialogReader", _Dlg), \
                patch.dict(READY, {"lobby_dialog": True}), \
                patch.dict(config.LOADOUT, {"enabled": False}):
            hot = prep._confirm_empty_bag(ctx)
        self.assertTrue(hot, "没认出空背包弹窗")
        self.assertEqual(len(ctx.taps), 1, "弹窗没被点掉 ⇒ 会卡在大厅")

    def test_require_success_retries_then_blocks_start_and_cancels_empty_bag_and_d006(self):
        """require_success=True 时：采购失败自动重试 max_retries 次，耗尽拦截「开始推演」，遇空包弹窗点「取消」；D006 False 放行。"""
        from core import hud as _hud
        from tasks.states import Prepare

        class _FailFiller:
            calls = 0

            def __init__(self, *a, **kw):
                pass

            def run(self):
                _FailFiller.calls += 1
                return dict(ok=False, bought=["被遗忘的信仰"], spent=None,
                            reason="商品网格里没读到「谎言之眼」")

        class _Dlg:
            def read(self, frame):
                return dict(found=True, buttons={"确定": (1190, 652), "取消": (730, 652)},
                            ms=1.0, title="当前背包为空，是否继续匹配？")

        ctx = self._Ctx()
        prep = Prepare()
        starts = []
        prep._click_start_game = lambda c: starts.append(1)

        with patch("core.loadout.LoadoutFiller", _FailFiller), \
                patch.object(_hud, "BagEmptyDialogReader", _Dlg), \
                patch.dict(READY, {"lobby_dialog": True}), \
                patch.dict(config.LOADOUT, {"enabled": True, "require_success": True,
                                            "max_retries": 2, "retry_interval_sec": 0.0}):
            for _ in range(5):
                prep.update(ctx)
            self.assertEqual(_FailFiller.calls, 3, "初次 + 2 次重试共应采购 3 次")
            self.assertEqual(starts, [], "require_success=True 采购耗尽仍失败，绝不能点「开始推演」")

            # 万一仍弹出空背包弹窗，必须点「取消」而非「确定」，且仍拦截开局
            hot = prep._confirm_empty_bag(ctx)
            self.assertTrue(hot)
            self.assertIn(("click", 730, 652), ctx.taps)
            self.assertNotIn(("click", 1190, 652), ctx.taps)

        # D006 回退：require_success=False → 单次失败后直接放行点「开始推演」并点「确定」
        _FailFiller.calls = 0
        ctx2 = self._Ctx()
        prep2 = Prepare()
        starts2 = []
        prep2._click_start_game = lambda c: starts2.append(1)
        with patch("core.loadout.LoadoutFiller", _FailFiller), \
                patch.object(_hud, "BagEmptyDialogReader", _Dlg), \
                patch.dict(READY, {"lobby_dialog": True}), \
                patch.dict(config.LOADOUT, {"enabled": True, "require_success": False}):
            prep2.update(ctx2)
            prep2.update(ctx2)
        self.assertEqual(_FailFiller.calls, 1)
        self.assertEqual(ctx2.taps, [("click", 1190, 652)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
