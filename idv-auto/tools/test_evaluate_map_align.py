# -*- coding: utf-8 -*-
import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tools.evaluate_map_align import summarize  # noqa: E402


class SummaryTests(unittest.TestCase):
    def test_cli_help_runs_from_project_root(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, str(root / "tools" / "evaluate_map_align.py"), "--help"],
                                cwd=root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_summary_separates_performance_and_static_pairs(self):
        records = [
            {"ok": True, "elapsed_ms": 10.0, "sequence": "a", "index": 0,
             "player_screen": [100.0, 100.0], "x": 10.0, "y": 10.0, "scale": 1.0},
            {"ok": True, "elapsed_ms": 20.0, "sequence": "a", "index": 1,
             "player_screen": [100.0, 100.0], "x": 13.0, "y": 10.0, "scale": 1.0},
            {"ok": False, "elapsed_ms": 30.0, "sequence": "a", "index": 2,
             "reason": "low_score"},
        ]
        result = summarize(records)
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["success"], 2)
        self.assertAlmostEqual(result["success_rate"], 2 / 3)
        self.assertEqual(result["elapsed_ms"]["median"], 20.0)
        self.assertEqual(result["elapsed_ms"]["p95"], 29.0)
        self.assertEqual(result["static_jitter_px"]["pairs"], 1)
        self.assertEqual(result["static_jitter_px"]["p95"], 3.0)
        self.assertIsNone(result["error_px"]["median"])
        self.assertFalse(result["acceptance"]["p2_accepted"])

    def test_continuous_mode_does_not_apply_independent_fullview_gates(self):
        records = [{"ok": False, "reason": "map_not_open", "elapsed_ms": 1.0}]
        result = summarize(records, independent=False)
        self.assertIsNone(result["acceptance"]["success_rate_ge_95"])
        self.assertIsNone(result["acceptance"]["elapsed_median_le_30ms"])
        self.assertFalse(result["acceptance"]["p2_accepted"])


if __name__ == "__main__":
    unittest.main()
