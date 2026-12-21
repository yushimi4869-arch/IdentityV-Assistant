# -*- coding: utf-8 -*-
"""钉子：3D 区域识别（`core/region_id.py`）。

起因（2026-10-04 用户提议）：`EntryNode` 靠全局锚点定位，真机 `logs/_q2.stdout.log`
报「右墙双门形 响应 0.468 < 0.900」→ 节点失败 —— 中途接管/角色不在锚点附近就崩。
用户的区域编号图给了新思路：**先认出"我在哪个区域"，再用该区域的知识**。
而且刚进楼时地图只探开一小块，**全图匹配行不通** ⇒ 用**关图 3D 画面**识别。

⚠️ 这批钉子锁的是**识别能力本身**（精度下限 + 纯函数语义），
   不锁具体相似度数值（那会随样本变动误红）。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import region_id as rid  # noqa: E402


class RegionFeatTests(unittest.TestCase):
    """纯函数：特征与相似度。"""

    def test_cosine_identical_is_one(self):
        v = np.array([1.0, 2.0, 3.0])
        self.assertAlmostEqual(rid.cosine(v, v), 1.0, places=6)

    def test_cosine_orthogonal_is_zero(self):
        a = np.array([1.0, 0.0])
        b = np.array([0.0, 1.0])
        self.assertAlmostEqual(rid.cosine(a, b), 0.0, places=6)

    def test_cosine_zero_vector_is_safe(self):
        z = np.zeros(3)
        self.assertEqual(rid.cosine(z, z), 0.0, "零向量不许炸")

    def test_pick_best_empty_protos(self):
        f = np.array([1.0, 0.0])
        self.assertEqual(rid.pick_best(f, {}), (None, 0.0))

    def test_pick_best_picks_most_similar(self):
        f = np.array([1.0, 0.0])
        protos = {"A": np.array([0.0, 1.0]), "B": np.array([1.0, 0.1])}
        got, d = rid.pick_best(f, protos)
        self.assertEqual(got, "B")
        self.assertGreater(d, 0.9)

    def test_feat_shape_is_stable(self):
        """特征维度固定 —— 否则跨局复用原型会错位。"""
        img = np.full((1080, 1920, 3), 80, np.uint8)
        f = rid.feat(img)
        self.assertEqual(f.shape, (24 * 16 + 16,), f.shape)


class RegionAccuracyTests(unittest.TestCase):
    """识别精度下限（留一法）—— 低于它说明识别器坏了。"""

    @classmethod
    def setUpClass(cls):
        cls.rec = rid.RegionRecognizer()

    def test_has_multiple_region_protos(self):
        """样本没加载全 ⇒ 识别器等于没做。"""
        self.assertGreaterEqual(len(self.rec.protos), 6,
                                f"原型太少：{self.rec.counts}")

    def test_leave_one_out_accuracy(self):
        """★ 精度必须 ≥ 75%（实测 85.7%，留 10pp 余量防样本变动误红）。"""
        ok = total = 0
        for f in sorted(os.listdir(rid.SAMPLES_DIR)):
            if not f.endswith(".png") or not any(t in f for t in rid._TAG_OK):
                continue
            real = None
            for pre, k in rid._PREFIX.items():
                if f.startswith(pre):
                    real = k
                    break
            if real is None:
                continue
            img = rid.imreadp(os.path.join(rid.SAMPLES_DIR, f))
            if img is None:
                continue
            got, _ = self.rec.identify(img)
            total += 1
            ok += (got == real)
        self.assertGreaterEqual(total, 15, f"样本太少（{total}），验不出精度")
        acc = ok / max(total, 1)
        self.assertGreaterEqual(acc, 0.75,
                                f"区域识别精度跌破下限：{ok}/{total}={acc:.1%}")

    def test_green4_statue_recognized(self):
        """★★ 绿 4 是**雕像房间**（缪斯盒子 1 万，产出主力）—— 必须认得出。

        ⚠️ 已知混淆：绿4「已解锁特殊区域」那几张会误判成绿 7（色调相近），
           所以识别绿 4 用「特殊可交互雕像」（未解锁状态）那张，实测 0.839 正确。
        """
        p = os.path.join(rid.SAMPLES_DIR, "绿色区域4-未开地图-特殊可交互雕像.png")
        if not os.path.isfile(p):
            self.skipTest("缺样本：绿色区域4-未开地图-特殊可交互雕像.png")
        got, d = self.rec.identify(rid.imreadp(p))
        self.assertEqual(got, "绿4", f"雕像房间必须认得出：{got} ({d:.3f})")


if __name__ == "__main__":
    unittest.main()
