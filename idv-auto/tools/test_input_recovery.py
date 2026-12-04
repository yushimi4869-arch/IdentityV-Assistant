"""纯离线输入异常/采集阻塞回归；不加载真实 DLL，不向模拟器发事件。"""
import ctypes
import pathlib
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from core.capture import IpcCapture, CaptureError, CaptureTimeout
from core.input import IpcInput, InputError, SCANCODE
from core.motion import KeyMotion


class InputStub:
    def __init__(self):
        self.events = []
        self.fail_up = set()
        self.fail_down = set()
        self.fail_touch_up = False

    def down(self, _h, _d, code):
        self.events.append(("down", code))
        return 1 if code in self.fail_down else 0

    def up(self, _h, _d, code):
        self.events.append(("up", code))
        return 1 if code in self.fail_up else 0

    def touch_down(self, _h, _d, x, y):
        self.events.append(("touch_down", x, y))
        return 0

    def touch_up(self, _h, _d):
        self.events.append(("touch_up",))
        return 1 if self.fail_touch_up else 0

    def input(self):
        lib = SimpleNamespace(nemu_input_event_key_down=self.down,
                              nemu_input_event_key_up=self.up,
                              nemu_input_event_touch_down=self.touch_down,
                              nemu_input_event_touch_up=self.touch_up)
        return IpcInput(SimpleNamespace(lib=lib, handle=7, display_id=0, height=1080))


class CaptureStub:
    def __init__(self, block_resolution=False):
        self.entered = threading.Event()
        self.resume = threading.Event()
        self.disconnected = threading.Event()
        self.calls = 0
        self.active = 0
        self.max_active = 0
        self.block = True
        self.block_resolution = block_resolution
        self.inputs = InputStub()
        self.lib = SimpleNamespace(
            nemu_connect=Mock(return_value=7),
            nemu_disconnect=Mock(side_effect=self.disconnect),
            nemu_capture_display=Mock(side_effect=self.capture),
            nemu_input_event_key_down=self.inputs.down,
            nemu_input_event_key_up=self.inputs.up,
            nemu_input_event_touch_down=self.inputs.touch_down,
            nemu_input_event_touch_up=self.inputs.touch_up)

    def capture(self, _handle, _display, length, w, h, buf):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            ctypes.cast(w, ctypes.POINTER(ctypes.c_int))[0] = 2
            ctypes.cast(h, ctypes.POINTER(ctypes.c_int))[0] = 2
            if self.block and (length or self.block_resolution):
                self.entered.set()
                self.resume.wait()  # 故意不设 native 超时，测试由上层限定等待。
            if length:
                for i in range(0, length, 4):
                    buf[i:i + 4] = (255, 255, 0, 255)  # 真彩黄色 RGBA。
            return 0
        finally:
            self.active -= 1

    def disconnect(self, _handle):
        if self.active:
            raise AssertionError("native 尚在写 buffer 时提前 disconnect")
        self.disconnected.set()

    def make_capture(self, timeout=0.04):
        with patch("core.capture.find_ipc_dll", return_value="offline.dll"), \
                patch("core.capture.ctypes.CDLL", return_value=self.lib):
            return IpcCapture(version="15.0", timeout=timeout)


class RecoveryTests(unittest.TestCase):
    def test_gesture_interrupt_releases_every_kind_of_input(self):
        gestures = [
            lambda i: i.tap(10, 20, human=False),
            lambda i: i.drag((10, 20), (100, 20), total_ms=100, human=False),
            lambda i: i.hold(10, 20, 1),
            lambda i: i.key_tap("f"),
            lambda i: i.key_hold("q", 1),
            lambda i: i.key_combo("ctrl", "w"),
        ]
        for gesture in gestures:
            with self.subTest(gesture=gesture):
                stub, inp = InputStub(), None
                inp = stub.input()
                with patch("core.input.time.sleep", side_effect=KeyboardInterrupt("offline")):
                    with self.assertRaises(KeyboardInterrupt):
                        gesture(inp)
                self.assertFalse(inp.pending_keys)
                self.assertFalse(inp.touch_pending)
                self.assertTrue(any(e[0] in ("up", "touch_up") for e in stub.events))

    def test_partial_combo_down_failure_releases_previous_and_uncertain_key(self):
        stub = InputStub()
        inp = stub.input()
        stub.fail_down.add(SCANCODE["w"])
        with self.assertRaises(InputError):
            inp.key_combo("ctrl", "w", "q")
        self.assertIn(("up", SCANCODE["ctrl"]), stub.events)
        self.assertIn(("up", SCANCODE["w"]), stub.events)
        self.assertNotIn(("down", SCANCODE["q"]), stub.events)
        self.assertFalse(inp.pending_keys)

    def test_release_all_preserves_failures_and_retries_nonmovement_keys_and_touch(self):
        stub = InputStub()
        inp = stub.input()
        inp.key_down("f")
        inp.key_down("q")
        inp.down(10, 20)
        stub.fail_up.add(SCANCODE["f"])
        stub.fail_touch_up = True
        with self.assertRaises(InputError):
            inp.release_all()
        self.assertEqual(inp.pending_keys, {SCANCODE["f"]})
        self.assertTrue(inp.touch_pending)
        stub.fail_up.clear()
        stub.fail_touch_up = False
        inp.release_all()
        self.assertFalse(inp.pending_keys)
        self.assertFalse(inp.touch_pending)

    def test_interrupt_is_preserved_when_cleanup_fails(self):
        stub = InputStub()
        inp = stub.input()
        stub.fail_touch_up = True
        with patch("core.input.time.sleep", side_effect=KeyboardInterrupt("original")):
            with self.assertRaises(KeyboardInterrupt) as caught:
                inp.tap(10, 20, human=False)
        self.assertTrue(inp.touch_pending)
        self.assertTrue(caught.exception.__notes__)
        stub.fail_touch_up = False
        inp.release_all()

    def test_motion_stop_retains_failed_keys_and_attempts_other_releases(self):
        stub = InputStub()
        motion = KeyMotion(stub.input())
        motion.move(forward=1, run=True)
        stub.fail_up.add(SCANCODE["w"])
        with self.assertRaises(InputError):
            motion.stop()
        self.assertEqual(motion.held, {"w"})
        self.assertIn(("up", SCANCODE["shift"]), stub.events)
        stub.fail_up.clear()
        motion.stop()
        self.assertFalse(motion.held)

    def test_motion_partial_down_failure_rolls_back(self):
        stub = InputStub()
        motion = KeyMotion(stub.input())
        stub.fail_down.add(SCANCODE["w"])
        with self.assertRaises(InputError):
            motion.move(forward=1, run=True)
        self.assertFalse(motion.held)
        self.assertFalse(motion.inp.pending_keys)

    def test_motion_stop_cleans_existing_minitouch_even_after_key_failure(self):
        stub = InputStub()
        motion = KeyMotion(stub.input())
        motion.move(forward=1)
        motion._mt = SimpleNamespace(release_all=Mock())
        stub.fail_up.add(SCANCODE["w"])
        with self.assertRaises(InputError):
            motion.stop()
        motion._mt.release_all.assert_called_once()

    def test_native_timeout_quarantines_retains_buffer_and_defers_disconnect(self):
        stub = CaptureStub()
        cap = stub.make_capture().connect()
        buffer = cap._buf
        t0 = time.monotonic()
        try:
            with self.assertRaises(CaptureTimeout):
                cap.grab()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertTrue(cap.capture_pending)
            self.assertTrue(cap.quarantined)
            self.assertIs(cap._buf, buffer)
            calls = stub.calls
            with self.assertRaises(CaptureError):
                cap.grab()
            self.assertEqual(stub.calls, calls)
            # 输入仍使用同一个 cap.handle；上层可以先清理，再请求延迟断连。
            inp = IpcInput(cap)
            inp.key_down("w")
            inp.key_down("f")
            inp.down(10, 20)
            inp.release_all()
            self.assertFalse(inp.pending_keys)
            self.assertFalse(inp.touch_pending)
            self.assertTrue(cap.capture_pending)
            self.assertFalse(cap.close())
            stub.lib.nemu_disconnect.assert_not_called()
            self.assertEqual(cap.handle, 7)
        finally:
            stub.resume.set()
            self.assertTrue(stub.disconnected.wait(1.0))
        self.assertEqual(stub.max_active, 1)
        self.assertEqual(cap.handle, 0)
        self.assertEqual(tuple(buffer[:4]), (255, 255, 0, 255))

    def test_resolution_timeout_also_defers_close(self):
        stub = CaptureStub(block_resolution=True)
        cap = stub.make_capture()
        try:
            with self.assertRaises(CaptureTimeout):
                cap.connect()
            self.assertTrue(cap.capture_pending)
            stub.lib.nemu_disconnect.assert_not_called()
        finally:
            stub.resume.set()
            self.assertTrue(stub.disconnected.wait(1.0))

    def test_normal_frames_keep_rgba_and_flip_behavior(self):
        stub = CaptureStub()
        stub.block = False
        cap = stub.make_capture().connect()
        try:
            img = cap.grab()
            self.assertEqual(img.shape, (2, 2, 3))
            self.assertEqual(tuple(img[0, 0]), (0, 255, 255))
            self.assertGreater(cap.fps, 0)
            cap.grab(copy=False)
        finally:
            self.assertTrue(cap.close())


if __name__ == "__main__":
    unittest.main(verbosity=2)
