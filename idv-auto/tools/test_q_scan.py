# -*- coding: utf-8 -*-
"""Q 扫描读取器离线回归（P4）。"""
from __future__ import annotations

import os
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.q_scan import QScanReader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POS = os.path.join(ROOT, "pngshots", "pc_probe_20261123", "report_subset",
                   "07_q_scan_chest.png")
NEG1 = os.path.join(ROOT, "pngshots", "pc_probe_20261123", "report_subset",
                    "08_door_f.png")
NEG2 = os.path.join(ROOT, "pngshots", "pc_probe_20261123", "report_subset",
                    "02_outdoor_before_enter.png")
# ★ 2026-12-04 150928 第 3 局「Q 紫箱文字优先级」实拍帧目录。
SNAP_150928 = os.path.join(ROOT, "logs", "live_snaps_20261204_150928")


def _imread(path):
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def _fill_hsv(img, x, y, w, h, hsv_color):
    hsv = np.zeros((h, w, 3), dtype=np.uint8)
    hsv[:] = hsv_color
    bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    img[y:y + h, x:x + w] = bgr


class _FakeQ(QScanReader):
    """按裁剪框位置返回固定 OCR 文本，专测标签关联/优先级/过滤。"""

    def _ocr_lines(self, crop, scale=2, box=None):
        if not box:
            return []
        x0, y0 = box[0], box[1]
        if y0 >= 800:
            return [("总价值：5000", 1.0, [0, 0, 1, 1])]
        if y0 >= 650:                     # 下半屏名称标签（纵向偏移用例）
            return [("古董柜", 1.0, [0, 0, 1, 1])]
        if y0 >= 450:
            if x0 < 700:
                return [("2000", 1.0, [0, 0, 1, 1])]
            if x0 < 1200:
                return [("3000", 1.0, [0, 0, 1, 1])]
            return [("999", 1.0, [0, 0, 1, 1])]
        if x0 < 700:
            return [("古董柜", 1.0, [0, 0, 1, 1])]
        if x0 < 1200:
            return [("相框", 1.0, [0, 0, 1, 1])]
        return [("瓷瓶", 1.0, [0, 0, 1, 1])]


class _FakeSniff:
    def __init__(self, active):
        self.active = active

    def read(self, _frame):
        return {"sniff": {"active": self.active, "depleted": False}}


class QScanTests(unittest.TestCase):
    def test_real_pc_positive_frame_reads_value_and_targets(self):
        frame = _imread(POS)
        self.assertIsNotNone(frame, POS)
        q = QScanReader()
        res = q.read(frame)
        self.assertTrue(res["active"])
        self.assertEqual(res["total_value"], 5000)
        names = " ".join(t["name"] for t in res["targets"])
        self.assertIn("破损的玩偶", names)
        self.assertIn("相框", names)
        self.assertTrue(any(t["value"] == 2000 for t in res["targets"]))
        self.assertTrue(any(t["value"] == 3000 for t in res["targets"]))

    def test_real_negative_frames_have_no_value_band(self):
        for path in (NEG1, NEG2):
            frame = _imread(path)
            self.assertIsNotNone(frame, path)
            q = QScanReader()
            self.assertFalse(q.read_value_band(frame)[0])
            self.assertEqual(q.read(frame)["targets"], [])

    def test_synthetic_priority_container_over_item(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        _fill_hsv(frame, 380, 380, 220, 34, (140, 80, 220))   # 紫：大箱子
        _fill_hsv(frame, 1000, 380, 140, 34, (105, 60, 220))  # 白蓝：普通物品
        _fill_hsv(frame, 1500, 380, 140, 34, (105, 60, 220))  # 白蓝：纯瓷瓶
        _fill_hsv(frame, 430, 470, 55, 24, (105, 60, 220))    # 价签 2000
        _fill_hsv(frame, 1040, 470, 55, 24, (105, 60, 220))   # 价签 3000
        q = _FakeQ()
        res = q.read(frame)
        self.assertTrue(res["active"])
        self.assertEqual(res["best_target"]["kind"], "big_chest")
        self.assertEqual(res["best_target"]["priority"], 3)
        self.assertEqual(res["best_target"]["name"], "古董柜")
        self.assertEqual(res["best_target"]["value"], 2000)

    def test_skip_vase_and_pickup_panel(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        _fill_hsv(frame, 380, 380, 220, 34, (140, 80, 220))
        _fill_hsv(frame, 1000, 380, 140, 34, (105, 60, 220))
        _fill_hsv(frame, 1500, 380, 140, 34, (105, 60, 220))
        q = _FakeQ()
        res = q.read(frame, skip_vase=True)
        self.assertNotIn("瓷瓶", [t["name"] for t in res["targets"]])
        res2 = q.read(frame, skip_vase=False)
        self.assertIn("瓷瓶", [t["name"] for t in res2["targets"]])
        self.assertTrue(res2["pickup_panel"] is False)  # 无拾取关键词

    def test_sniff_active_is_safe(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertTrue(QScanReader(sniff_reader=_FakeSniff(True))
                        .is_sniff_active(frame))
        self.assertFalse(QScanReader(sniff_reader=_FakeSniff(False))
                         .is_sniff_active(frame))
        self.assertFalse(QScanReader().is_sniff_active(None))

    def test_targets_include_vertical_dy_px_and_dy_norm(self):
        """★ 2026-12-03 175228：target 必须带纵向偏移 dy_px / dy_norm。

        下半屏（中心 y=760）→ dy_px>0、dy_norm>0；上半屏（中心 y=260）→
        两者均为负；幅值按画面半高 540px 归一。
        """
        q = _FakeQ()

        lower = np.zeros((1080, 1920, 3), dtype=np.uint8)
        _fill_hsv(lower, 380, 743, 220, 34, (105, 60, 220))   # 中心 (490, 760)
        res_low = q.read(lower)
        self.assertEqual(len(res_low["targets"]), 1)
        low = res_low["targets"][0]
        self.assertEqual(low["center"], (490, 760))
        self.assertEqual(low["dy_px"], 220)
        self.assertGreater(low["dy_px"], 0)
        self.assertEqual(low["dy_norm"], round(220 / 540.0, 4))
        self.assertGreater(low["dy_norm"], 0)

        upper = np.zeros((1080, 1920, 3), dtype=np.uint8)
        _fill_hsv(upper, 1000, 243, 140, 34, (105, 60, 220))  # 中心 (1070, 260)
        res_up = q.read(upper)
        self.assertEqual(len(res_up["targets"]), 1)
        up = res_up["targets"][0]
        self.assertEqual(up["center"], (1070, 260))
        self.assertEqual(up["dy_px"], -280)
        self.assertLess(up["dy_px"], 0)
        self.assertEqual(up["dy_norm"], round(-280 / 540.0, 4))
        self.assertLess(up["dy_norm"], 0)
        self.assertGreater(abs(up["dy_px"]), abs(low["dy_px"]),
                           "上半屏标签离中心更远 ⇒ |dy| 更大")


class Live150928QTextPriorityTests(unittest.TestCase):
    """★ 2026-12-04 150928 实拍回归：木箱 pri2 / 古董柜 pri3 的文字优先级判定。

    生产 `core/q_scan.py` 零改动；本类只钉死实拍帧读数（帧缺失自动 skip）。
    """

    def _read(self, name):
        path = os.path.join(SNAP_150928, name)
        if not os.path.isfile(path):
            self.skipTest("缺少实拍帧：%s" % path)
        frame = _imread(path)
        self.assertIsNotNone(frame, path)
        return QScanReader().read(frame)

    def test_wood_box_frames_are_priority2_container_not_purple(self):
        """153535/153615 两帧「有些陈旧的木箱」= container/pri2/非紫，且无 pri>=3。"""
        for name in ("153535_010_q_target_lock.jpg",
                     "153615_021_q_target_lock.jpg"):
            res = self._read(name)
            boxes = [t for t in res["targets"] if "木箱" in t["name"]]
            self.assertTrue(boxes, "%s 缺「木箱」目标" % name)
            for t in boxes:
                self.assertEqual(t["kind"], "container", name)
                self.assertEqual(t["priority"], 2, name)
                self.assertIs(t["is_purple"], False, name)
            # 回放核验：这两帧均只有木箱，不含任何 pri>=3 紫字目标。
            self.assertFalse(
                any(int(t["priority"]) >= 3 for t in res["targets"]),
                "%s 回放确认无 priority>=3 目标" % name)

    def test_antique_cabinet_frames_are_priority3_big_chest_purple(self):
        """151353/151354 两帧 best_target「上锁的古董柜子」= big_chest/pri3/紫。"""
        for name in ("151353_017_q_target_lock.jpg",
                     "151354_018_q_target_lock.jpg"):
            res = self._read(name)
            best = res["best_target"]
            self.assertIsNotNone(best, name)
            self.assertIn("古董柜", best["name"], name)
            self.assertEqual(best["kind"], "big_chest", name)
            self.assertEqual(best["priority"], 3, name)
            self.assertIs(best["is_purple"], True, name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
