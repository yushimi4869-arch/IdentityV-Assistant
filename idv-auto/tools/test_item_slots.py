# -*- coding: utf-8 -*-
"""局内道具槽语义识别离线测试（真机截屏，零设备）。"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.inventory import SlotItemReader


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SlotItemReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import cv2
        cls.reader = SlotItemReader(log=lambda _m: None)
        cls.bag = cv2.imread(os.path.join(
            ROOT, "pngshots", "pc_probe_20261123", "report_subset", "09_bag_tab.png"))
        cls.sniff = cv2.imread(os.path.join(
            ROOT, "pngshots", "p2_sniffbox", "sniff_open.jpg"))
        assert cls.bag is not None and cls.sniff is not None

    def test_classifies_weapon_and_night_vision(self):
        r = self.reader.read(self.bag)
        self.assertTrue(r["ok"])
        self.assertEqual(r["weapon_slot"], "1")
        self.assertEqual(r["nv_slots"], ["2", "3"])
        self.assertNotIn("4", r["sniff_slots"])

    def test_classifies_three_sniff_boxes_and_weapon(self):
        r = self.reader.read(self.sniff)
        self.assertTrue(r["ok"])
        self.assertEqual(r["sniff_slots"], ["1", "2", "3"])
        self.assertEqual(r["weapon_slot"], "4")
        self.assertEqual(r["nv_slots"], [])

    def test_rejects_non_1080_frame(self):
        import numpy as np
        r = self.reader.read(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "frame_not_1920x1080")

    def test_empty_frame_has_no_weapon(self):
        import numpy as np
        r = self.reader.read(np.zeros((1080, 1920, 3), dtype=np.uint8))
        self.assertTrue(r["ok"])
        self.assertIsNone(r["weapon_slot"])
        self.assertEqual(r["sniff_slots"], [])

    def test_weapon_nv_loadout_does_not_block_q_scan(self):
        """真机 loadout 槽1=武器、槽2/3=夜视：旧写死 1/2/3 判据会误锁 Q。"""
        from core.q_scan import QScanReader
        self.assertFalse(self.reader.is_sniff_active(self.bag))
        self.assertFalse(QScanReader(log=lambda _m: None).is_sniff_active(self.bag))

    def test_open_sniff_blocks_q_scan(self):
        from core.q_scan import QScanReader
        self.assertTrue(self.reader.is_sniff_active(self.sniff))
        self.assertTrue(QScanReader(log=lambda _m: None).is_sniff_active(self.sniff))


if __name__ == "__main__":
    unittest.main(verbosity=2)
