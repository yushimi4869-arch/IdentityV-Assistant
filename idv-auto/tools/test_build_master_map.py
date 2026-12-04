# -*- coding: utf-8 -*-
"""新手主图离线拼接的几何回归钉（不读真机、不发输入）。"""
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
from tools.build_master_map import (  # noqa: E402
    Frame, build_mosaic, discover_sources, estimate_translation, floor_mask,
    split_train_holdout, warp_to_reference)


def _sample_mask():
    m = np.zeros((260, 300), np.uint8)
    cv2.rectangle(m, (35, 30), (120, 90), 1, -1)
    cv2.rectangle(m, (120, 55), (210, 75), 1, -1)
    cv2.rectangle(m, (175, 75), (230, 180), 1, -1)
    cv2.rectangle(m, (70, 150), (175, 205), 1, -1)
    return m


class TranslationTests(unittest.TestCase):
    def test_estimate_translation_recovers_known_shift(self):
        ref = _sample_mask()
        # moving 相对 ref 向右 32、向上 18；对齐回来必须基本逐像素重合。
        moving = cv2.warpAffine(ref, np.float32([[1, 0, 32], [0, 1, -18]]),
                                (ref.shape[1], ref.shape[0]), flags=cv2.INTER_NEAREST)
        t = estimate_translation(ref, moving)
        aligned = warp_to_reference(moving, t)
        inter = np.logical_and(ref, aligned).sum()
        union = np.logical_or(ref, aligned).sum()
        self.assertGreater(inter / max(union, 1), 0.92,
                           f"对齐失败: dx={t.dx}, dy={t.dy}, score={t.score}")
        self.assertLess(abs(t.dx + 32), 2.0)
        self.assertLess(abs(t.dy - 18), 2.0)


class MosaicTests(unittest.TestCase):
    def test_mosaic_preserves_uncovered_pixels_as_zero(self):
        ref = _sample_mask()
        moving = cv2.warpAffine(ref, np.float32([[1, 0, 25], [0, 1, 12]]),
                                (ref.shape[1], ref.shape[0]), flags=cv2.INTER_NEAREST)
        img_a = np.repeat(ref[..., None] * 180, 3, axis=2).astype(np.uint8)
        img_b = np.repeat(moving[..., None] * 220, 3, axis=2).astype(np.uint8)
        mosaic = build_mosaic([Frame("a", img_a, ref), Frame("b", img_b, moving)],
                              reference="a")
        self.assertEqual(mosaic.coverage.dtype, np.uint8)
        self.assertEqual(int(mosaic.coverage.max()), 1)
        self.assertGreater(int((mosaic.coverage == 0).sum()), 0)
        self.assertTrue(np.all(mosaic.image[mosaic.coverage == 0] == 0),
                        "未覆盖区必须是 0，不能脑补颜色")
        self.assertEqual(mosaic.reference, "a")
        self.assertEqual(mosaic.transforms["a"].dx, 0)
        self.assertEqual(mosaic.transforms["a"].dy, 0)

    def test_reference_defaults_to_largest_real_coverage(self):
        small = np.zeros((80, 90), np.uint8)
        small[10:30, 10:30] = 1
        large = np.zeros((80, 90), np.uint8)
        large[5:65, 20:80] = 1
        img_s = np.zeros((80, 90, 3), np.uint8)
        img_l = np.zeros((80, 90, 3), np.uint8)
        mosaic = build_mosaic([Frame("small", img_s, small),
                               Frame("large", img_l, large)])
        self.assertEqual(mosaic.reference, "large")


class SourceAndMaskTests(unittest.TestCase):
    def test_holdout_never_contains_reference(self):
        """留出十帧时，指定参考帧仍必须留在训练集，且其他顺序稳定。"""
        from types import SimpleNamespace
        frames = [SimpleNamespace(name=f"f{i}.png") for i in range(15)]
        train, held = split_train_holdout(frames, 10, reference="f12.png")
        self.assertEqual(len(train), 5)
        self.assertEqual(len(held), 10)
        self.assertIn("f12.png", [f.name for f in train])
        self.assertNotIn("f12.png", [f.name for f in held])
        self.assertEqual([f.name for f in held],
                         [f"f{i}.png" for i in range(4, 12)] + ["f13.png", "f14.png"])

    def test_annotated_reference_sheet_is_not_a_mosaic_source(self):
        names = [os.path.basename(p) for p in discover_sources()]
        self.assertFalse(any("标注" in name or "标记" in name for name in names),
                         "红绿标注图只能人工参考，不能把数字烘进运行时主图")
        self.assertNotIn("路线指引V2.png", names, "带路线/箭头的指引图不是干净主图源")
        self.assertFalse(any("样本4" in name for name in names),
                         "样本4 已证实是另一层/另一布局，不能混入 f1")
        self.assertIn("路线指引原图&随机箱子样本1.png", names,
                      "原始截图库里的未标注完整全览帧应纳入")

    def test_color_bands_reject_halo_and_annotations(self):
        panel = np.zeros((940, 1050, 3), np.uint8)
        hsv = np.zeros((940, 1050, 3), np.uint8)
        hsv[..., 0] = 110
        hsv[..., 1] = 85
        hsv[..., 2] = 56                         # 深色背景
        hsv[180:500, 350:650] = (110, 82, 69)    # 地图外光晕：旧阈值会误收
        hsv[220:280, 400:600] = (112, 62, 103)   # 真冷蓝灰走廊
        hsv[320:430, 420:580] = (13, 56, 105)    # 真暖棕房间
        hsv[340:360, 450:500] = (60, 200, 180)   # 绿色标注
        hsv[380:400, 500:550] = (2, 200, 180)    # 红色标注
        panel[:] = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        mask = floor_mask(panel)
        self.assertEqual(int(mask[250, 500]), 1, "真走廊必须保留")
        self.assertEqual(int(mask[330, 430]), 1, "真房间必须保留")
        self.assertEqual(int(mask[200, 360]), 0, "光晕不是地板")
        self.assertEqual(int(mask[350, 470]), 0, "绿色标注不是地板")
        self.assertEqual(int(mask[390, 520]), 0, "红色标注不是地板")


class FogSuppressionTests(unittest.TestCase):
    root = pathlib.Path(__file__).resolve().parents[1]

    def panel(self, path):
        image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image, str(path))
        return image[60:1000, 470:1520]

    def test_early_fullview_suppresses_fog_and_preserves_entrance(self):
        path = self.root / "pngshots" / "regions" / "红色区域0-刚进室内大厅门-全览.png"
        mask = floor_mask(self.panel(path))
        self.assertLessEqual(int(mask[:600].sum()), 200, "y<600 未探明空雾必须近零")
        self.assertGreaterEqual(int(mask[600:860].sum()), 9000, "底部入口房真实地板必须保留")

    def test_fog_suppression_has_d006_config_fallback(self):
        self.assertIn("fog_suppress", getattr(config, "MAP_ALIGN", {}))
        path = self.root / "pngshots" / "regions" / "红色区域0-刚进室内大厅门-全览.png"
        panel = self.panel(path)
        with mock.patch.object(config, "MAP_ALIGN", {"fog_suppress": False}):
            legacy = floor_mask(panel)
        self.assertGreater(int(legacy[:600].sum()), 40000)

    def test_live_early_frames_suppress_upper_fog(self):
        for index in (21, 22, 23, 25):
            path = self.root / "logs" / "_p0_live3_frames" / f"frame_{index:05d}.png"
            mask = floor_mask(self.panel(path))
            self.assertLessEqual(int(mask[:550].sum()), 200, path.name)

    def test_fullview_central_dark_fog_is_not_floor(self):
        path = (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" /
                "随机箱子位置样本&总路线指引样本" / "随机箱子样本10.png")
        mask = floor_mask(self.panel(path))
        self.assertLessEqual(int(mask[425:476, 575:626].sum()), 10,
                             "HSV≈[110,81,72] 的中央暗蓝雾块不得成为地板")


class CleanMosaicTests(unittest.TestCase):
    def test_walkable_is_separate_from_observed_coverage(self):
        ref = _sample_mask()
        image = np.repeat(ref[..., None] * 180, 3, axis=2).astype(np.uint8)
        mosaic = build_mosaic([Frame("a", image, ref)], reference="a")
        self.assertTrue(hasattr(mosaic, "walkable"))
        self.assertGreater(int(mosaic.walkable.sum()), 0)
        self.assertLess(int(mosaic.walkable.sum()), int(mosaic.coverage.sum()))

    def test_save_mosaic_outputs_writes_three_separate_assets(self):
        from tools.build_master_map import save_mosaic_outputs
        ref = _sample_mask()
        image = np.repeat(ref[..., None] * 180, 3, axis=2).astype(np.uint8)
        mosaic = build_mosaic([Frame("a", image, ref)], reference="a")
        with tempfile.TemporaryDirectory() as folder:
            save_mosaic_outputs(mosaic, folder)
            for name in ("f1_master.png", "f1_walkable.png", "f1_coverage.png"):
                self.assertTrue((pathlib.Path(folder) / name).is_file(), name)
            walkable = cv2.imread(str(pathlib.Path(folder) / "f1_walkable.png"), cv2.IMREAD_GRAYSCALE)
            self.assertEqual(int(walkable.max()), 255)

    def test_clean_reference_visual_has_priority_over_partial_frame(self):
        mask = _sample_mask()
        image_a = np.full((260, 300, 3), 100, np.uint8)
        image_b = np.full((260, 300, 3), 200, np.uint8)
        mosaic = build_mosaic([Frame("a", image_a, mask), Frame("b", image_b, mask)],
                              reference="a")
        ox, oy = mosaic.origin
        h, w = mosaic.image.shape[:2]
        cropped_mask = mask[oy:oy + h, ox:ox + w] > 0
        self.assertTrue(np.all(mosaic.image[cropped_mask] == 100),
                        "参考全开帧的干净视觉不得被局部帧平均污染")


if __name__ == "__main__":
    unittest.main()
