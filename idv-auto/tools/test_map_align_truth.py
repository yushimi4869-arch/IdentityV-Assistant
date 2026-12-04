# -*- coding: utf-8 -*-
"""Step 2 合成平移真值与单帧视图验收；全部离线，不发送输入。"""
import pathlib
import sys
import unittest

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Step 3-A.5 把 min_edge_consistency 收紧到 0.45 后，viewfix4/02|04 与 PC seq_049
# 均属早局 1 房未揭示圆形迷雾（约 2489~3502 px、缺墙线支撑）；旧阈值会分别误给
# 81 px 与 125.5 px 错位坐标。evaluate_view_gate() 统一把它们归入 fog_only_fullview。


class SyntheticTruthTests(unittest.TestCase):
    def test_shift_map_content_moves_player_but_preserves_map_gate(self):
        from core.hud import MapReader
        from tools.evaluate_map_align_truth import shift_map_content
        path = (pathlib.Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" /
                "随机箱子位置样本&总路线指引样本" / "随机箱子样本10.png")
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        reader = MapReader()
        before = reader.read_location(frame)
        shifted = shift_map_content(frame, (103, -18))
        after = reader.read_location(shifted)
        self.assertTrue(after["found"])
        self.assertEqual(after["view"], "fullview")
        self.assertEqual(after["player"]["center"],
                         (before["player"]["center"][0] + 103, before["player"]["center"][1] - 18))

    def test_cases_include_independent_local_holdout_and_required_shifts(self):
        from tools.evaluate_map_align_truth import build_evaluation_cases, REQUIRED_SHIFTS
        cases = build_evaluation_cases()
        self.assertIn((103, -18), REQUIRED_SHIFTS)
        self.assertIn((-80, 40), REQUIRED_SHIFTS)
        self.assertIn((50, -18), REQUIRED_SHIFTS)
        self.assertTrue(any(c["cohort"] == "holdout_local_live" for c in cases))
        self.assertTrue(any(c["cohort"] == "holdout_full" for c in cases))
        self.assertTrue(any(abs(c["shift"][0]) == 100 or abs(c["shift"][1]) == 100 for c in cases))

    def test_real_truth_suite_meets_all_hard_thresholds(self):
        from tools.evaluate_map_align_truth import build_evaluation_cases, evaluate_truth, summarize_truth
        records = evaluate_truth(build_evaluation_cases())
        summary = summarize_truth(records)
        self.assertGreaterEqual(summary["success_rate"], 0.95, summary)
        self.assertLessEqual(summary["error_px"]["median"], 8.0, summary)
        self.assertLessEqual(summary["error_px"]["p95"], 15.0, summary)
        self.assertLessEqual(summary["error_px"]["max"], 25.0, summary)
        self.assertLessEqual(summary["elapsed_ms"]["median"], 30.0, summary)
        self.assertEqual(summary["shift_100"]["success_rate"], 1.0, summary)
        self.assertTrue(summary["acceptance"]["step2_truth_accepted"], summary)

    def test_view_suite_rejects_myloc_and_fog_only_fullview(self):
        from tools.evaluate_map_align_truth import evaluate_view_gate
        report = evaluate_view_gate()
        self.assertTrue(report["accepted"], report)
        self.assertGreaterEqual(report["myloc"]["total"], 10, report)
        self.assertEqual(report["myloc"]["false_accept"], 0, report)
        self.assertGreaterEqual(report["fullview"]["total"], 10, report)
        self.assertEqual(report["fullview"]["false_reject"], 0, report)
        self.assertEqual(report["negative"]["false_accept"], 0, report)
        self.assertGreaterEqual(report["fog_only_fullview"]["total"], 2, report)
        self.assertEqual(report["fog_only_fullview"]["false_accept"], 0, report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
