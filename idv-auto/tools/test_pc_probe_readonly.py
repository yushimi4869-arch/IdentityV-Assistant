# -*- coding: utf-8 -*-
"""PC 只读探针的硬门禁：不接触输入层，所有落盘都在指定样本目录。"""
import ast
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tools import pc_probe_readonly


class ReadonlyProbeTests(unittest.TestCase):
    root = pathlib.Path(__file__).resolve().parents[1]

    def test_source_never_imports_or_calls_input_adapters(self):
        source = (self.root / "tools" / "pc_probe_readonly.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        forbidden = {"WindowsInput", "IpcInput", "SendInput"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    self.assertNotIn(alias.name, forbidden)
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, forbidden)
            if isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, forbidden)
        for token in forbidden:
            self.assertNotIn(token, source)

    def test_label_is_sanitized_and_contained_by_sample_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            out = pathlib.Path(folder) / "pc_probe"
            path = pc_probe_readonly.label_path("../01_lobby", out)
            self.assertEqual(path.parent, out)
            self.assertEqual(path.name, "01_lobby.png")
            path2 = pc_probe_readonly.label_path("04 moved/fullview", out)
            self.assertEqual(path2.parent, out)
            self.assertNotIn("/", path2.name)
            self.assertTrue(path2.name.endswith(".png"))

    def test_empty_report_still_writes_json_and_markdown_draft(self):
        with tempfile.TemporaryDirectory() as folder:
            out = pathlib.Path(folder)
            frames = out / "frames"
            frames.mkdir()
            docs = out / "docs"
            report = pc_probe_readonly.build_report(frames, docs)
            self.assertEqual(report["frame_count"], 0)
            self.assertTrue(report["pending"])
            json_path = docs / "Step3_PC视觉等价性差异表_20261123.json"
            md_path = docs / "Step3_PC视觉等价性差异表_20261123.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            saved = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema"], pc_probe_readonly.REPORT_SCHEMA)
            self.assertIn("待采集", md_path.read_text(encoding="utf-8"))

    def test_panel_floor_calls_floor_mask_with_crop_ui(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        with mock.patch.object(pc_probe_readonly.map_align, "floor_mask",
                               return_value=np.zeros((940, 1050), bool)) as mask:
            pc_probe_readonly._panel_floor(frame)
        self.assertIs(mask.call_args.kwargs.get("crop_ui"), True)

    def test_panel_floor_crops_legend_pixels(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        px, py, px1, py1 = pc_probe_readonly.hud.MAP_PANEL
        # HSV(110,40,120) 落在 cool 色段内，正是图例色块最容易被误当地板的颜色。
        bgr = tuple(int(v) for v in cv2.cvtColor(
            np.uint8([[[110, 40, 120]]]), cv2.COLOR_HSV2BGR)[0, 0])
        frame[py + 150:py + 350, px + 40:px + 240] = bgr   # 左侧图例区 x<300
        frame[py + 150:py + 350, px + 420:px + 620] = bgr  # 面板内部 x>300
        panel = frame[py:py1, px:px1]
        raw = int(pc_probe_readonly.map_align.floor_mask(panel, crop_ui=False).sum())
        cropped = pc_probe_readonly._panel_floor(frame)["floor_mask_px"]
        self.assertEqual(
            cropped,
            int(pc_probe_readonly.map_align.floor_mask(panel, crop_ui=True).sum()))
        # 图例区假像素必须被排除，故裁剪后像素数严格少于未裁剪。
        self.assertLess(cropped, raw)
        self.assertGreater(raw - cropped, 1000)

    def test_q_scan_reading_uses_config_band_and_d006_patch(self):
        import config
        self.assertEqual(tuple(config.Q_SCAN_VALUE_BAND), (830, 825, 1150, 880))
        frame = np.zeros((1080, 1920, 3), np.uint8)
        ocr = mock.Mock(return_value=([], None))
        for band in ((830, 825, 1150, 880), (830, 825, 1000, 880)):
            with mock.patch.object(pc_probe_readonly.hud, "get_ocr", return_value=ocr), \
                    mock.patch.object(pc_probe_readonly.config, "Q_SCAN_VALUE_BAND", band):
                result = pc_probe_readonly._q_scan_reading(frame)
            self.assertEqual(result["ocr_band"], list(band))
            crop = ocr.call_args.args[0]
            self.assertEqual(crop.shape[:2], (band[3] - band[1], band[2] - band[0]))

    def test_real_q_scan_chest_reads_5000(self):
        path = (self.root / "pngshots" / "pc_probe_20261123" / "report_subset" /
                "07_q_scan_chest.png")
        if not path.is_file():
            self.skipTest(f"PC Q 扫描样本缺失：{path}")
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        result = pc_probe_readonly._q_scan_reading(frame)
        self.assertEqual(result["max_number"], 5000)
        self.assertTrue(result["has_total_value_label"])


if __name__ == "__main__":
    unittest.main()
