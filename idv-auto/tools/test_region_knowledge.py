# -*- coding: utf-8 -*-
"""钉子：区域知识表（`core/region_knowledge.py`）的完整性与一致性。

起因（2026-10-04 主人提供区域编号图 + 产出路线）：
  区域识别认出"我在 X 区"后，要靠这张表知道"这里有什么产出 / 该往哪走"。
  表错了 ⇒ 认得出区域也白认（走错方向、漏掉产出）。

⚠️ 这批钉子锁的是**表的结构与关键事实**，不锁具体文案（文案可改）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.region_knowledge import REGION_KNOWLEDGE, ROUTE_ORDER  # noqa: E402
from core import region_id as rid  # noqa: E402


class RegionKnowledgeTests(unittest.TestCase):
    def test_route_order_covers_all_regions(self):
        """★ 逆时针一圈必须**覆盖所有区域**（漏一个就走不到那个产出点）。"""
        ids = set(ROUTE_ORDER)
        missing = set(REGION_KNOWLEDGE) - ids
        self.assertFalse(missing, f"ROUTE_ORDER 漏了区域：{missing}")

    def test_route_order_no_duplicates(self):
        self.assertEqual(len(ROUTE_ORDER), len(set(ROUTE_ORDER)), "路线有重复区域")

    def test_next_follows_route_order(self):
        """★ 每个区域的 `next` 必须是路线上的**下一个**（否则会走回头路/跳区）。"""
        for i, r in enumerate(ROUTE_ORDER):
            expect = ROUTE_ORDER[(i + 1) % len(ROUTE_ORDER)]
            got = REGION_KNOWLEDGE[r].get("next")
            self.assertEqual(got, expect,
                             f"{r}.next 应是 {expect}，实为 {got}")

    def test_green4_statue_is_muse_box(self):
        """★★ 绿 4 = **雕像房间**，按 F 得**缪斯盒子（1 万）** —— 产出主力，不许错。"""
        g4 = REGION_KNOWLEDGE["绿4"]
        self.assertIn("special", g4)
        self.assertIn("雕像", g4.get("special", ""))
        self.assertTrue(any("缪斯" in x for x in g4.get("loot", [])),
                        f"绿4 必须记着缪斯盒子：{g4.get('loot')}")

    def test_green7_has_guaranteed_boxes(self):
        """★ 绿 7 **必刷木箱和瓷瓶**（稳定兜底产出）。"""
        g7 = REGION_KNOWLEDGE["绿7"]
        self.assertTrue(any("必刷" in x for x in g7.get("loot", [])),
                        f"绿7 必须记着必刷产出：{g7.get('loot')}")

    def test_red3_has_guaranteed_boxes(self):
        """★ 红 3' **必刷 2 个箱子或瓷瓶**（稳定兜底产出）。"""
        r3 = REGION_KNOWLEDGE["红3"]
        self.assertTrue(any("必刷" in x for x in r3.get("loot", [])),
                        f"红3 必须记着必刷产出：{r3.get('loot')}")

    def test_knowledge_matches_recognizer_ids(self):
        """★ 知识表的区域 ID 必须与识别器一致（认得出却查不到 = 白认）。"""
        self.assertTrue(set(ROUTE_ORDER) <= set(rid.REGION_IDS),
                        f"知识表有识别器不认的 ID：{set(ROUTE_ORDER) - set(rid.REGION_IDS)}")


if __name__ == "__main__":
    unittest.main()
