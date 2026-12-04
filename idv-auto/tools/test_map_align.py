# -*- coding: utf-8 -*-
import pathlib
import statistics
import sys
import time
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from core.hud import MAP_PANEL, MapReader  # noqa: E402
from core.map_align import MapAlign  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
MAPS = ROOT / "maps" / "emo_novice"


class FakeReader:
    def __init__(self, view="fullview", center=(1068, 756)):
        self.view_name = view
        self.center = center
        self._mask_reader = MapReader()

    def read(self, img):
        return {
            "found": True,
            "view": self.view_name,
            "player": {"center": self.center} if self.center else None,
        }

    def mask(self, img):
        return self._mask_reader.mask(img)


class MapAlignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.master = cv2.imread(str(MAPS / "f1_master.png"), cv2.IMREAD_COLOR)
        cls.meta = __import__("json").loads((MAPS / "f1_master.json").read_text(encoding="utf-8"))

    def frame_with_master(self, shift=(0, 0), player_global=(286, 520)):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        px, py = MAP_PANEL[:2]
        ox, oy = self.meta["canvas_origin_in_reference_panel"]
        h, w = self.master.shape[:2]
        x = px + ox + shift[0]
        y = py + oy + shift[1]
        frame[y:y + h, x:x + w] = self.master
        center = (x + player_global[0], y + player_global[1])
        return frame, center

    def test_known_shift_recovers_global_player(self):
        frame, center = self.frame_with_master(shift=(5, -3))
        align = MapAlign(MAPS, reader=FakeReader(center=center), scales=(1.0,))
        result = align.locate(frame, "f1")
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["x"], 286, delta=1.5)
        # 面板级路径的 1/4 尺度 CCORR 粗峰 + ECC 在单一合成帧上允许 ~2px 残差；
        # 独立 52 帧真值的中位/P95/最大仍是 3.38/5.38/5.52px。
        self.assertAlmostEqual(result["y"], 520, delta=2.0)
        self.assertEqual(result["failure_streak"], 0)
        self.assertEqual(result["player_screen"], [float(center[0]), float(center[1])])

    def test_multiscale_recovers_four_percent_zoom(self):
        scale = 1.04
        h, w = self.master.shape[:2]
        cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
        matrix = np.float32([[scale, 0, (1 - scale) * w / 2.0],
                             [0, scale, (1 - scale) * h / 2.0]])
        zoomed = cv2.warpAffine(self.master, matrix, (w, h))
        frame = np.zeros((1080, 1920, 3), np.uint8)
        px, py = MAP_PANEL[:2]
        ox, oy = self.meta["canvas_origin_in_reference_panel"]
        x, y = px + ox, py + oy
        frame[y:y + h, x:x + w] = zoomed
        target = np.array([286.0, 520.0])
        local = np.array([cx, cy]) + scale * (target - np.array([cx, cy]))
        center = (float(x + local[0]), float(y + local[1]))
        align = MapAlign(MAPS, reader=FakeReader(center=center),
                         scales=(1.0, 0.96, 1.04))
        result = align.locate(frame, "f1")
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["scale"], 0.96, delta=0.001)
        self.assertAlmostEqual(result["x"], target[0], delta=4.0)
        self.assertAlmostEqual(result["y"], target[1], delta=4.0)

    def test_panel_search_recovers_large_synthetic_shifts(self):
        for shift in ((103, -18), (-80, 40), (50, -18), (100, 0), (-100, 0)):
            with self.subTest(shift=shift):
                frame, center = self.frame_with_master(shift=shift)
                align = MapAlign(MAPS, reader=FakeReader(center=center), scales=(1.0,))
                result = align.locate(frame, "f1")
                self.assertTrue(result["ok"], result)
                self.assertAlmostEqual(result["x"], 286, delta=3.0)
                self.assertAlmostEqual(result["y"], 520, delta=3.0)

    def test_true_fullview_at_pin_is_not_rejected_on_third_frame(self):
        # 新 M3 验收要求 fullview 零误拒：钉位只是嫌疑，完整主图对齐可单帧证实 fullview。
        frame, _ = self.frame_with_master()
        align = MapAlign(MAPS, reader=FakeReader(center=(1086, 539)), scales=(1.0,))
        align.locate(frame, "f1")
        align.locate(frame, "f1")
        third = align.locate(frame, "f1")
        self.assertTrue(third["ok"], third)
        self.assertIsNotNone(third["x"])

    def test_real_frames_recover_large_panel_translation(self):
        samples = [
            (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" /
             "随机箱子位置样本&总路线指引样本" / "随机箱子样本10.png", (103, -18)),
            (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" /
             "多次试验总结出的固定刷新点" / "固定刷木箱点1-全览图（没有全开只能看到这一些）.png", (50, -18)),
            (ROOT / "pngshots" / "regions" / "红色区域0-刚进室内大厅门-全览.png", (-80, 40)),
        ]
        reader = MapReader()
        ox, oy = self.meta["canvas_origin_in_reference_panel"]
        for path, shift in samples:
            with self.subTest(path=path.name, shift=shift):
                frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
                original = reader.read_location(frame)
                self.assertTrue(original["player"], path)
                source = frame[160:920, 770:1520]
                moved = cv2.warpAffine(source, np.float32([[1, 0, shift[0]], [0, 1, shift[1]]]),
                                       (source.shape[1], source.shape[0]), flags=cv2.INTER_NEAREST)
                frame[160:920, 770:1520] = moved
                transform = self.meta["transforms"].get(path.name, {"dx": 0.0, "dy": 0.0})
                truth_x = original["player"]["center"][0] - 470 - ox + transform["dx"]
                truth_y = original["player"]["center"][1] - 60 - oy + transform["dy"]
                result = MapAlign(MAPS).locate(frame, "f1")
                self.assertTrue(result["ok"], result)
                self.assertLessEqual(float(np.hypot(result["x"] - truth_x, result["y"] - truth_y)), 8.0)

    def test_real_myloc_is_rejected_on_first_call(self):
        path = ROOT / "logs" / "viewfix4" / "03_tap_mylocation.png"
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        align = MapAlign(MAPS)
        result = align.locate(frame, "f1")
        self.assertFalse(result["ok"], result)
        self.assertIn(result["reason"], ("view_myloc", "view_myloc_unconfirmed", "low_score", "non_unique_peak", "empty_mask"))
        self.assertIsNone(result["x"])

    def test_panel_search_has_d006_config_switches(self):
        import config
        for key in ("panel_search", "strict_single_frame", "search_radius_px",
                    "min_containment", "min_peak_margin"):
            self.assertIn(key, config.MAP_ALIGN)

    def test_load_prefers_build_walkable_mask_as_single_truth_source(self):
        expected = cv2.imread(str(MAPS / "f1_walkable.png"), cv2.IMREAD_GRAYSCALE) > 0
        align = MapAlign(MAPS)
        with mock.patch("core.map_align.floor_mask",
                        side_effect=AssertionError("有 walkable 时不得重算地板")):
            _master, _meta, mask = align._load("f1")
        self.assertTrue(np.array_equal(mask, expected))

    def test_load_falls_back_only_when_walkable_asset_is_absent(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            master = np.full((12, 16, 3), 7, np.uint8)
            self.assertTrue(cv2.imwrite(str(root / "f9_master.png"), master))
            (root / "f9_master.json").write_text(json.dumps({"floor": "f9"}), encoding="utf-8")
            fallback = np.zeros((12, 16), bool)
            fallback[4:8, 5:10] = True
            align = MapAlign(root)
            with mock.patch("core.map_align.floor_mask", return_value=fallback) as floor_mask:
                _master, _meta, mask = align._load("f9")
        floor_mask.assert_called_once()
        self.assertTrue(np.array_equal(mask, fallback))

    def test_myloc_is_rejected_without_global_coordinate(self):
        frame, center = self.frame_with_master()
        align = MapAlign(MAPS, reader=FakeReader(view="myloc", center=center))
        result = align.locate(frame, "f1")
        self.assertFalse(result["ok"])
        self.assertIsNone(result["x"])
        self.assertIsNone(result["y"])
        self.assertEqual(result["reason"], "view_myloc")

    def test_third_failure_offers_same_frame_fallback_without_guessing(self):
        frame, center = self.frame_with_master()
        frame[:] = 0
        align = MapAlign(MAPS, reader=FakeReader(center=center))
        first = align.locate(frame, "f1")
        second = align.locate(frame, "f1")
        third = align.locate(frame, "f1")
        self.assertEqual(first["failure_streak"], 1)
        self.assertEqual(second["failure_streak"], 2)
        self.assertEqual(third["failure_streak"], 3)
        self.assertEqual(third["mode"], "same_frame_relative")
        self.assertIsNone(third["x"])
        self.assertIsNone(third["y"])

    def test_mask_excludes_legend_and_ui_like_builder(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        px, py = MAP_PANEL[:2]
        # 冷蓝灰色块横跨左侧图例边界；图例区必须全部排除。
        frame[py + 200:py + 320, px + 100:px + 420] = (100, 85, 75)
        mask = MapReader().mask(frame)
        self.assertEqual(int(mask[:, :300].sum()), 0)
        self.assertGreater(int(mask[:, 300:].sum()), 1000)

    def test_location_read_skips_chests_rooms_and_duplicate_gold_scan(self):
        reader = MapReader()
        frame = np.zeros((1080, 1920, 3), np.uint8)
        with (mock.patch.object(reader, "is_open", return_value=True),
              mock.patch.object(reader, "_gold_blobs", return_value=[]) as gold,
              mock.patch.object(reader, "chests") as chests,
              mock.patch.object(reader, "rooms") as rooms):
            data = reader.read_location(frame)
        self.assertTrue(data["found"])
        self.assertIsNone(data["view"])
        self.assertIsNone(data["player"])
        self.assertEqual(gold.call_count, 1)
        chests.assert_not_called()
        rooms.assert_not_called()

    def test_location_roi_preserves_full_screen_player_coordinate(self):
        path = (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" /
                "Screenshots" / "随机箱子位置样本&总路线指引样本" / "随机箱子样本10.png")
        if not path.is_file():
            self.skipTest("真实参考帧不在本机")
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        reader = MapReader()
        full = reader.read_location(frame)
        px, py = MAP_PANEL[:2]
        ox, oy = self.meta["canvas_origin_in_reference_panel"]
        w, h = self.meta["canvas_size"]
        cropped = reader.read_location(frame, roi=(px + ox, py + oy,
                                                   px + ox + w, py + oy + h))
        self.assertEqual(cropped["view"], full["view"])
        self.assertEqual(cropped["player"]["center"], full["player"]["center"])

    def test_real_reference_warm_median_under_30ms(self):
        path = (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" /
                "Screenshots" / "随机箱子位置样本&总路线指引样本" / "随机箱子样本10.png")
        if not path.is_file():
            self.skipTest("真实参考帧不在本机")
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        align = MapAlign(MAPS)
        self.assertTrue(align.locate(frame, "f1")["ok"])
        align.locate(frame, "f1")
        samples = []
        for _ in range(5):
            started = time.perf_counter()
            result = align.locate(frame, "f1")
            samples.append((time.perf_counter() - started) * 1000.0)
            self.assertTrue(result["ok"], result)
        self.assertLessEqual(statistics.median(samples), 30.0, samples)

    def test_map_reader_exposes_panel_mask(self):
        frame, _ = self.frame_with_master()
        mask = MapReader().mask(frame)
        self.assertEqual(mask.shape, (940, 1050))
        self.assertEqual(mask.dtype, np.uint8)
        self.assertGreater(int(mask.sum()), 1000)

    # ---------- Step 3-A.5：真实 PC 帧早局假阳回归 ----------
    def _pc_probe_frame(self, name):
        path = ROOT / "pngshots" / "pc_probe_20261123" / name
        if not path.is_file():
            self.skipTest(f"PC 只读样本缺失：{path}")
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            self.skipTest(f"PC 只读样本无法解码：{path}")
        return frame

    def test_pc_entry_room_fog_is_rejected(self):
        # seq_049 早局 1 房圆形迷雾：旧阈值曾以 0.0082 峰差放行 125.5 px 假坐标。
        result = MapAlign(MAPS).locate(self._pc_probe_frame("seq_049_165130.png"), "f1")
        self.assertFalse(result["ok"], result)
        self.assertIsNone(result["x"])
        self.assertIsNone(result["y"])
        self.assertIn(result["reason"], ("non_unique_peak", "low_score"))
        self.assertIn("edge_consistency", result)

    def test_pc_dirty_myloc_is_rejected(self):
        result = MapAlign(MAPS).locate(self._pc_probe_frame("seq_050_165150.png"), "f1")
        self.assertFalse(result["ok"], result)
        self.assertIsNone(result["x"])
        self.assertIsNone(result["y"])

    def test_pc_early_room_fullview_passes(self):
        result = MapAlign(MAPS).locate(self._pc_probe_frame("seq_054_165210.png"), "f1")
        self.assertTrue(result["ok"], result)
        origin = result["panel_origin"]
        self.assertLessEqual(float(np.hypot(origin[0] - 314.5, origin[1] - 180.1)), 10.0)

    def test_early_fog_fixture_non_unique_is_resolved_by_prior(self):
        """21:50 真机早局只亮 1 间房 → non_unique_peak；先验位置应能消歧。"""
        frame = self._pc_probe_frame("report_subset/03_early_fullview.png")
        masked = frame.copy()
        masked[MAP_PANEL[1]:MAP_PANEL[3], MAP_PANEL[0]:MAP_PANEL[2]] = (28, 24, 20)
        masked[500:1020, 929:1449] = frame[500:1020, 929:1449]
        base = MapAlign(MAPS).locate(masked, "f1")
        self.assertFalse(base["ok"], base)
        self.assertEqual(base["reason"], "non_unique_peak")
        result = MapAlign(MAPS).locate(masked, "f1", prior_xy=(405.5, 514.0),
                                        prior_radius_px=100.0)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["prior_match"])
        self.assertLessEqual(float(np.hypot(result["x"] - 405.5, result["y"] - 514.0)), 25.0)

    def test_pc_reopened_fullview_passes(self):
        result = MapAlign(MAPS).locate(self._pc_probe_frame("seq_102_165445.png"), "f1")
        self.assertTrue(result["ok"], result)
        origin = result["panel_origin"]
        self.assertLessEqual(float(np.hypot(origin[0] - 314.5, origin[1] - 180.1)), 5.0)

    def test_pc_entry_room_fog_accepts_again_under_d006_rollback(self):
        import config
        frame = self._pc_probe_frame("seq_049_165130.png")
        with mock.patch.dict(config.MAP_ALIGN,
                             {"min_edge_consistency": 0.02, "min_peak_margin": 0.005}):
            result = MapAlign(MAPS).locate(frame, "f1")
        self.assertTrue(result["ok"], result)
        self.assertIsNotNone(result["x"])


if __name__ == "__main__":
    unittest.main()
