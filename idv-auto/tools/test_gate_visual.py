"""`core/gate_visual.py` 回归：棕色大门面积 → 近/远（b18，2026-12-06）。

纯合成帧，不读真机截图、不连模拟器；只钉住「面积占比」「ROI 边界」「阈值三态」。
真机样本实测（`pngshots/p1_door2`）：s01 88.4% / s10 64.0% / s03 8.3% / s12 1.2%。
"""
import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from core.gate_visual import (DEFAULT_ROI, gate_visual_from_cfg,
                              measure_brown_gate)

#: 棕色木门近似 BGR（HSV H≈14，S≈166，V≈120，落在 brown1 带内）。
BROWN_BGR = (42, 72, 120)
GRAY_BGR = (60, 60, 60)


def frame(bg=GRAY_BGR, rect=None, size=(1080, 1920)):
    h, w = size
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = bg
    if rect is not None:
        x1, y1, x2, y2 = rect
        img[y1:y2, x1:x2] = BROWN_BGR
    return img


class GateVisualMeasureTests(unittest.TestCase):
    def test_gray_frame_is_far(self):
        r = measure_brown_gate(frame())
        self.assertTrue(r["ok"])
        self.assertEqual(r["area"], 0)
        self.assertAlmostEqual(r["ratio"], 0.0, places=6)
        self.assertTrue(r["far"])
        self.assertFalse(r["near"])
        self.assertFalse(r["mid"])

    def test_large_brown_rect_is_near(self):
        # ROI 1200x720 = 864000px；1000x600=600000 ⇒ 69.4%
        r = measure_brown_gate(frame(rect=(460, 240, 1460, 840)))
        self.assertTrue(r["ok"])
        self.assertGreater(r["ratio"], 0.45)
        self.assertTrue(r["near"])
        self.assertFalse(r["far"])
        self.assertFalse(r["mid"])

    def test_small_brown_rect_is_far(self):
        # 300x180 = 54000 / 864000 = 6.25%
        r = measure_brown_gate(frame(rect=(810, 450, 1110, 630)))
        self.assertTrue(r["ok"])
        self.assertLess(r["ratio"], 0.20)
        self.assertTrue(r["far"])

    def test_mid_band_between_thresholds(self):
        # 700x400 = 280000 / 864000 = 32.4% ⇒ mid
        r = measure_brown_gate(frame(rect=(610, 340, 1310, 740)))
        self.assertTrue(r["ok"])
        self.assertTrue(r["mid"])
        self.assertFalse(r["near"])
        self.assertFalse(r["far"])

    def test_brown_outside_roi_is_ignored(self):
        # 右下角（ROI 之外）整块棕：不应抬高占比
        r = measure_brown_gate(frame(rect=(1600, 940, 1920, 1080)))
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["ratio"], 0.0, places=6)
        self.assertTrue(r["far"])

    def test_default_roi_shape(self):
        self.assertEqual(tuple(DEFAULT_ROI), (360, 180, 1560, 900))

    def test_none_frame_is_not_ok(self):
        r = measure_brown_gate(None)
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "no_frame")

    def test_bad_roi_is_not_ok(self):
        r = measure_brown_gate(frame(), roi=("a", "b", "c", "d"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "bad_roi")

    def test_cfg_overrides_thresholds(self):
        img = frame(rect=(810, 450, 1110, 630))  # 6.25%
        cfg = {"gate_visual_near_ratio": 0.05, "gate_visual_far_ratio": 0.01}
        r = gate_visual_from_cfg(img, cfg)
        self.assertTrue(r["ok"])
        self.assertTrue(r["near"])
        self.assertFalse(r["far"])

    def test_cfg_missing_keys_use_defaults(self):
        r = gate_visual_from_cfg(frame(), {})
        self.assertTrue(r["ok"])
        self.assertTrue(r["far"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
