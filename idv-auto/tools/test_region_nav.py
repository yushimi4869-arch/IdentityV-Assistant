# -*- coding: utf-8 -*-
"""钉子：区域级导航（`core/region_nav.py`）—— 并存兜底的语义。

起因（2026-10-04 主人拍板"并存"）：`EntryNode` 的全局锚点定位会崩
（`logs/_q2.stdout.log`：「右墙双门形 响应 0.468 < 0.900」→ 节点失败），
但区域识别精度 85.7% 不是 100% ⇒ **不能替换锚点**，只能**兜底**：
    锚点成功 → 用锚点；锚点失败 → 区域识别兜底。

⚠️ 钉子锁的是**兜底语义**（不确定就停住、绿4/绿7 的动作对），不锁具体相似度数值。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import region_nav as rn  # noqa: E402


class _StubRec:
    """桩：可控识别结果。"""

    def __init__(self, rid, d):
        self.rid, self.d = rid, d

    def identify(self, img):
        return (self.rid, self.d)


class RegionNavSemanticTests(unittest.TestCase):
    def _nav(self, rid, d):
        return rn.RegionNav(recognizer=_StubRec(rid, d), min_confidence=0.70)

    def test_low_confidence_is_not_trusted(self):
        """★★ 低置信**不许硬认**（走错区比不走更糟）⇒ ok=False、action=hold。"""
        nav = self._nav("绿4", 0.55)
        rid, d, ok = nav.locate(None)
        self.assertFalse(ok)
        self.assertIsNone(rid)
        plan = nav.fallback_plan(None)
        self.assertEqual(plan["action"], "hold")
        self.assertIn("不确定", plan["guidance"])

    def test_green4_says_interact(self):
        """★★ 绿 4 = 雕像房间 ⇒ action=interact（按 F 拿**缪斯盒子 1 万**）。"""
        nav = self._nav("绿4", 0.9)
        plan = nav.fallback_plan(None)
        self.assertTrue(plan["ok"])
        self.assertEqual(plan["action"], "interact")
        self.assertIn("雕像", plan["guidance"])
        self.assertIn("缪斯", plan["guidance"])

    def test_green7_says_unstick(self):
        """★ 绿 7 = 台阶房间 ⇒ action=unstick（走+跳过台阶）。"""
        nav = self._nav("绿7", 0.9)
        plan = nav.fallback_plan(None)
        self.assertEqual(plan["action"], "unstick")
        self.assertIn("台阶", plan["guidance"])

    def test_normal_region_says_proceed(self):
        nav = self._nav("绿1", 0.9)
        self.assertEqual(nav.fallback_plan(None)["action"], "proceed")

    def test_next_region_follows_chain(self):
        """★ 走向必须按逆时针链（绿4 → 红5）。"""
        nav = self._nav("绿4", 0.9)
        self.assertEqual(nav.next_region("绿4"), "红5")

    def test_guidance_mentions_next(self):
        nav = self._nav("绿4", 0.9)
        self.assertIn("下一站", nav.guidance("绿4"))

    def test_unknown_region_is_safe(self):
        """★ 认不出的区域 ⇒ 不炸、给"区域未知"。"""
        nav = self._nav(None, 0.0)
        self.assertEqual(nav.guidance("不存在"), "区域未知")
        self.assertIsNone(nav.next_region("不存在"))


if __name__ == "__main__":
    unittest.main()
