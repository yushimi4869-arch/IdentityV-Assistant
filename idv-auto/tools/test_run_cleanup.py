"""初始化失败/退出辅助线程失败时，运行入口仍释放输入并断连。零设备输入。"""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


class RunCleanupTests(unittest.TestCase):
    def test_input_initialization_failure_closes_capture(self):
        cap = Mock()
        cap.connect.return_value = cap
        cap.close.return_value = True
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(main.config, "LOG_DIR", tmp), \
                patch.object(main, "_open_capture", return_value=cap), \
                patch.object(main, "_open_input", side_effect=RuntimeError("init")):
            with self.assertRaisesRegex(RuntimeError, "init"):
                main.cmd_run(SimpleNamespace(sniff=None))
        cap.close.assert_called_once()

    def test_sampler_stop_failure_cannot_skip_input_cleanup(self):
        events, logs = [], []
        cap = Mock()
        cap.connect.return_value = cap
        cap.close.side_effect = lambda: events.append("disconnect") or True
        inp = SimpleNamespace(release_all=lambda: events.append("release_input"))
        motion = SimpleNamespace(stop=lambda: events.append("stop_motion"),
                                 close=lambda: events.append("close_motion"))
        sampler = Mock()
        sampler.stop.side_effect = RuntimeError("sampler failed")

        def failure(args, cap, inp, sniff, resources):
            resources.update(motion=motion, sampler=sampler,
                             ctx=SimpleNamespace(log=logs.append))
            raise RuntimeError("main failed")

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(main.config, "LOG_DIR", tmp), \
                patch.object(main, "_open_capture", return_value=cap), \
                patch.object(main, "_open_input", return_value=inp), \
                patch.object(main, "_run_connected", side_effect=failure):
            with self.assertRaisesRegex(RuntimeError, "main failed"):
                main.cmd_run(SimpleNamespace(sniff=None))
        self.assertEqual(events, ["stop_motion", "release_input", "close_motion", "disconnect"])
        self.assertTrue(any("sampler failed" in line for line in logs))


if __name__ == "__main__":
    unittest.main()
