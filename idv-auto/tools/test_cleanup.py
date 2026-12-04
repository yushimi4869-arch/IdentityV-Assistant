"""输入收工与minitouch中断的纯离线回归，不连接设备。"""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.mtouch import MiniTouch, MiniTouchError
from core.runtime import release_inputs


class SocketStub:
    def __init__(self):
        self.sent = []
        self.closed = False
        self.fail_up = False

    def sendall(self, data):
        self.sent.append(data)
        if self.fail_up and data == b"u 0\nc\n":
            raise OSError("release failed")

    def close(self):
        self.closed = True


class CleanupTests(unittest.TestCase):
    def touch(self):
        obj = MiniTouch(log=lambda _: None)
        sock = SocketStub()
        obj._sock, obj._dev_max = sock, (1080, 1920)
        return obj, sock

    def test_swipe_interrupt_releases_contact(self):
        obj, sock = self.touch()
        with patch("core.mtouch.time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                obj.swipe((1400, 540), (1460, 540))
        self.assertEqual(sock.sent[-1], b"u 0\nc\n")
        self.assertFalse(obj.touch_pending)

    def test_tap_interrupt_releases_contact(self):
        obj, sock = self.touch()
        with patch("core.mtouch.time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                obj.tap(1400, 540)
        self.assertEqual(sock.sent[-1], b"u 0\nc\n")
        self.assertFalse(obj.touch_pending)

    def test_release_failure_is_retained_and_visible(self):
        obj, sock = self.touch()
        obj._contact_pending = True
        sock.fail_up = True
        with self.assertRaises(MiniTouchError):
            obj.release_all()
        self.assertTrue(obj.touch_pending)
        self.assertTrue(sock.closed)

    def test_cleanup_failure_preserves_primary_interrupt(self):
        obj, sock = self.touch()
        sock.fail_up = True
        with patch("core.mtouch.time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt) as caught:
                obj.tap(1400, 540)
        self.assertTrue(obj.touch_pending)
        self.assertIn("输入清理失败", caught.exception.__notes__[0])

    def test_close_releases_before_socket_close(self):
        obj, sock = self.touch()
        obj._contact_pending = True
        obj.close()
        self.assertEqual(sock.sent[-1], b"u 0\nc\n")
        self.assertTrue(sock.closed)
        self.assertFalse(obj.touch_pending)

    def test_retry_and_independent_channels(self):
        events = []
        class Motion:
            n = 0
            def stop(self):
                self.n += 1
                events.append("motion")
                if self.n == 1:
                    raise RuntimeError("transient")
        class Input:
            def release_all(self):
                events.append("input")
        logs = []
        self.assertTrue(release_inputs(Motion(), Input(), logs.append))
        self.assertEqual(events, ["motion", "input", "motion", "input"])
        self.assertIn("已确认释放", logs[-1])

    def test_persistent_failure_never_logs_success(self):
        class Motion:
            def stop(self):
                raise RuntimeError("permanent")
        logs = []
        self.assertFalse(release_inputs(Motion(), None, logs.append))
        self.assertFalse(any("已确认释放" in line for line in logs))
        self.assertIn("仍未确认", logs[-1])


if __name__ == "__main__":
    unittest.main()
