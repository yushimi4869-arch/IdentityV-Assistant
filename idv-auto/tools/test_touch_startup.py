"""转向启动/失效回归：模拟 adb 和 socket，不连接或操控真实游戏。"""
import pathlib
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from core.input import InputError
from core.motion import KeyMotion
from core.mtouch import MiniTouch


TARGET = "127.0.0.1:16448"
OTHER = "127.0.0.1:16384"


class TouchStartupTests(unittest.TestCase):
    def test_missing_target_connects_and_verifies_before_deploy(self):
        mt = MiniTouch(adb="fake-adb", binary="fake-minitouch", inst=2)
        mt._adb_devices = Mock(side_effect=[[OTHER], [OTHER, TARGET]])
        mt._sh = Mock(return_value=(0, "p p p p 123"))
        mt._handshake = Mock(return_value=True)
        sock = Mock()
        with patch("core.mtouch.subprocess.run", return_value=SimpleNamespace(
                returncode=0, stdout="connected", stderr="")) as run, \
                patch("core.mtouch.os.path.getsize", return_value=123), \
                patch("core.mtouch.socket.create_connection", return_value=sock), \
                patch("core.mtouch.time.sleep"):
            self.assertTrue(mt.ensure_started())
        self.assertEqual(mt.serial, TARGET)
        run.assert_called_once_with(["fake-adb", "connect", TARGET],
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(mt._adb_devices.call_count, 2)
        self.assertEqual(mt._sh.call_args_list[0].args[:2], ("shell", "ls"))
        self.assertIs(mt._sock, sock)

    def test_existing_target_does_not_reconnect(self):
        mt = MiniTouch(adb="fake-adb", inst=2)
        mt.serial = mt._resolve_serial()
        mt._adb_devices = Mock(return_value=[TARGET])
        with patch("core.mtouch.subprocess.run") as run:
            self.assertTrue(mt._ensure_device())
            run.assert_not_called()

    def test_other_device_is_never_used_when_target_connection_fails(self):
        mt = MiniTouch(adb="fake-adb", binary="fake-minitouch", inst=2)
        mt._adb_devices = Mock(return_value=[OTHER])
        mt._sh = Mock()
        with patch("core.mtouch.subprocess.run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="refused")) as run:
            self.assertFalse(mt.ensure_started())
        self.assertEqual(mt.serial, TARGET)
        self.assertEqual(run.call_args.args[0], ["fake-adb", "connect", TARGET])
        self.assertIn("禁止切换实例", mt.last_error)
        mt._sh.assert_not_called()

    def test_success_stdout_without_device_state_does_not_allow_deployment(self):
        mt = MiniTouch(adb="fake-adb", binary="fake-minitouch", inst=2)
        mt._adb_devices = Mock(return_value=[])
        mt._sh = Mock()
        with patch("core.mtouch.subprocess.run", return_value=SimpleNamespace(
                returncode=0, stdout="already connected", stderr="")):
            self.assertFalse(mt.ensure_started())
        mt._sh.assert_not_called()
        self.assertIn(TARGET, mt.last_error)

    def test_connect_timeout_fails_without_shell_or_forward(self):
        mt = MiniTouch(adb="fake-adb", binary="fake-minitouch", inst=2)
        mt._adb_devices = Mock(return_value=[])
        mt._sh = Mock()
        with patch("core.mtouch.subprocess.run", side_effect=subprocess.TimeoutExpired(
                ["fake-adb", "connect", TARGET], 10)):
            self.assertFalse(mt.ensure_started())
        self.assertIn("TimeoutExpired", mt.last_error)
        mt._sh.assert_not_called()

    def test_explicit_serial_is_not_replaced_by_instance_guess(self):
        mt = MiniTouch(adb="fake-adb", serial="127.0.0.1:16512", inst=2)
        self.assertEqual(mt._resolve_serial(), "127.0.0.1:16512")

    def test_startup_failure_stops_held_keys_and_never_uses_ipc_drag(self):
        inp = Mock()
        mt = SimpleNamespace(ensure_started=Mock(return_value=False),
                             last_error="目标 adb 未就绪")
        motion = KeyMotion(inp, touch_cfg={"backend": "minitouch"}, log=Mock())
        motion.move(forward=1)
        with patch("core.mtouch.MiniTouch", return_value=mt) as factory:
            with self.assertRaises(InputError):
                motion.warm_up_touch()
            motion.move(forward=1)
            with self.assertRaises(InputError):
                motion.turn(100)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(inp.key_up.call_count, 2)
        inp.drag.assert_not_called()
        self.assertFalse(motion.held)
        self.assertEqual(motion.touch_backend, "unavailable")

    def test_mid_swipe_failure_cancels_remaining_turn_and_cleans_touch(self):
        inp = Mock()
        mt = SimpleNamespace(ensure_started=Mock(return_value=True),
                             swipe=Mock(side_effect=[True, False]),
                             release_all=Mock(), last_error="连接已断")
        motion = KeyMotion(inp, max_step_px=350,
                           touch_cfg={"backend": "minitouch"}, log=Mock())
        motion.move(forward=1)
        with patch("core.mtouch.MiniTouch", return_value=mt):
            with self.assertRaises(InputError):
                motion.turn(800)
            with self.assertRaises(InputError):
                motion.turn(100)
        self.assertEqual(mt.swipe.call_count, 2)
        self.assertEqual(motion.turn_count, 1)
        self.assertIs(motion._mt, mt)  # 保留清理对象，不能丢失未确认触点。
        self.assertEqual(mt.release_all.call_count, 2)
        inp.key_up.assert_called_once_with("w")
        inp.drag.assert_not_called()
        self.assertFalse(motion.held)

    def test_swipe_exception_is_reported_as_input_error_and_stops_movement(self):
        inp = Mock()
        cause = RuntimeError("发送异常")
        mt = SimpleNamespace(ensure_started=Mock(return_value=True),
                             swipe=Mock(side_effect=cause), release_all=Mock())
        motion = KeyMotion(inp, touch_cfg={"backend": "minitouch"}, log=Mock())
        motion.move(forward=1)
        with patch("core.mtouch.MiniTouch", return_value=mt):
            with self.assertRaises(InputError) as caught:
                motion.turn(100)
        self.assertIs(caught.exception.__cause__, cause)
        mt.release_all.assert_called_once()
        self.assertFalse(motion.held)
        inp.drag.assert_not_called()

    def test_explicit_ipc_configuration_keeps_legacy_tool_path(self):
        inp = Mock()
        motion = KeyMotion(inp, touch_cfg={"backend": "ipc"})
        with patch("core.mtouch.MiniTouch") as factory:
            self.assertEqual(motion.warm_up_touch(), "ipc")
            self.assertTrue(motion.turn(100))
        factory.assert_not_called()
        inp.drag.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
