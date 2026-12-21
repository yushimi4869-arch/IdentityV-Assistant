# -*- coding: utf-8 -*-
"""钉子：`EntryNodeState._region_confirm` 的**并存兜底**语义。

起因（2026-10-04 用户拍板"并存"）：
  `EntryNode` 的全局锚点定位会崩（`logs/_q2.stdout.log`：「右墙双门形 响应 0.468
  < 0.900」→ 节点失败），但区域识别精度 85.7% 不是 100% ⇒ **不能替换锚点**，
  只在锚点**失败**时兜底：认出室内区域 ⇒ 确认进楼。

⚠️ 钉子锁三条语义：
  ① 识别不确定 ⇒ **不伪报进楼**（返回 False，走原失败路径）
  ② 识别成功 ⇒ 确认进楼（entry_node_done=True）
  ③ `region_fallback=False` ⇒ 逐字节旧行为（D006）
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tasks import states as ts  # noqa: E402


class _StubNav:
    """桩：可控区域识别结果。"""

    def __init__(self, region, conf, ok):
        self._p = {"region": region, "conf": conf, "ok": ok,
                   "guidance": f"在【{region}】", "next": "红X",
                   "action": "interact" if region == "绿4" else "proceed"}

    def fallback_plan(self, img):
        return dict(self._p)


class _Ctx:
    """最小 ctx 桩。"""

    def __init__(self, enabled=True):
        import types
        self.log_lines = []
        self.entry_node_done = False
        self.frame = None
        self.controller = types.SimpleNamespace(walker="WALKER")
        self.log = self.log_lines.append
        import config
        self._cfg = config.ENTRY_NODE
        self._enabled = enabled

    def __getattr__(self, k):
        raise AttributeError(k)


class RegionFallbackTests(unittest.TestCase):
    def _node(self, nav, enabled=True):
        s = ts.EntryNodeState.__new__(ts.EntryNodeState)   # 不跑 enter()，只测方法
        s._region_nav = nav
        return s

    def test_uncertain_does_not_fake_entry(self):
        """★★ 识别不确定 ⇒ **不许伪报进楼**（返回 False，走原失败路径）。"""
        import config
        old = config.ENTRY_NODE.get("region_fallback", True)
        config.ENTRY_NODE["region_fallback"] = True
        try:
            ctx = _Ctx()
            s = self._node(_StubNav(None, 0.55, ok=False))
            self.assertFalse(s._region_confirm(ctx))
            self.assertFalse(ctx.entry_node_done, "不确定时绝不许置 entry_node_done")
        finally:
            config.ENTRY_NODE["region_fallback"] = old

    def test_recognized_region_confirms_entry(self):
        """★ 认出室内区域 ⇒ 确认进楼（entry_node_done=True）。"""
        import config
        old = config.ENTRY_NODE.get("region_fallback", True)
        config.ENTRY_NODE["region_fallback"] = True
        try:
            ctx = _Ctx()
            s = self._node(_StubNav("绿4", 0.9, ok=True))
            self.assertTrue(s._region_confirm(ctx))
            self.assertTrue(ctx.entry_node_done)
        finally:
            config.ENTRY_NODE["region_fallback"] = old

    def test_disabled_is_legacy(self):
        """★ D006：`region_fallback=False` ⇒ 一个字节都不改（返回 False）。"""
        import config
        old = config.ENTRY_NODE.get("region_fallback", True)
        config.ENTRY_NODE["region_fallback"] = False
        try:
            ctx = _Ctx()
            s = self._node(_StubNav("绿4", 0.9, ok=True))
            self.assertFalse(s._region_confirm(ctx))
            self.assertFalse(ctx.entry_node_done, "关闭时不该置位")
        finally:
            config.ENTRY_NODE["region_fallback"] = old

    def test_no_nav_is_safe(self):
        """★ 区域识别器异常 ⇒ 不炸、走原失败路径（不伪报）。"""
        import config
        old = config.ENTRY_NODE.get("region_fallback", True)
        config.ENTRY_NODE["region_fallback"] = True
        try:
            ctx = _Ctx()
            s = self._node(None)      # _region_nav=None → 构造时会抛
            s._region_nav = None
            # 强制走"构造识别器"路径，用一个会抛的桩
            class _Boom:
                def fallback_plan(self, img):
                    raise RuntimeError("boom")
            s._region_nav = _Boom()
            self.assertFalse(s._region_confirm(ctx))
            self.assertFalse(ctx.entry_node_done)
        finally:
            config.ENTRY_NODE["region_fallback"] = old


if __name__ == "__main__":
    unittest.main()
