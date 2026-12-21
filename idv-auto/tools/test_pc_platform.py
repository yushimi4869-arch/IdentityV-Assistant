# -*- coding: utf-8 -*-
"""PC 采集 / Win32 输入的离线契约；不连接游戏、不发送真实输入。"""
import os
import sys
import time
import types
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import pc_platform
from core.motion import KeyMotion


class _WindowApi:
    def __init__(self, rect=(100, 200, 2020, 1280)):
        self.rect = rect

    def find_window(self, _titles):
        return 123

    def client_rect(self, _hwnd):
        return self.rect

    def is_minimized(self, _hwnd):
        return False

    def dwm_bounds(self, _hwnd):
        return self.rect[:2]


class _CaptureBackend:
    def __init__(self, image=None, error=None):
        self.image = image
        self.error = error
        self.closed = False
        self.calls = []

    def grab(self, rect, hwnd):
        self.calls.append((rect, hwnd))
        if self.error is not None:
            raise self.error
        return self.image

    def close(self):
        self.closed = True


class _Transport:
    def __init__(self):
        self.foreground_hwnd = 123
        self.events = []
        self.fail_mouse_up = False

    def foreground(self):
        return self.foreground_hwnd

    def send_key(self, scan, up, extended):
        self.events.append(("key", scan, up, extended))

    def send_mouse(self, flags, x=0, y=0):
        self.events.append(("mouse", flags, x, y))
        if self.fail_mouse_up and flags == pc_platform.MOUSE_LEFT_UP:
            raise pc_platform.InputError("injected mouse-up failure")

    def client_to_screen(self, x, y):
        return x + 100, y + 200

    def screen_metrics(self):
        return 0, 0, 1920, 1080


class PcCaptureTests(unittest.TestCase):
    def test_rejects_non_1080p_client_instead_of_stretching(self):
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi((0, 0, 1280, 720)),
            backend_factories={"mss": _CaptureBackend},
        )
        with self.assertRaisesRegex(pc_platform.CaptureError, "1920x1080"):
            cap.connect()

    def test_auto_falls_back_to_mss_and_returns_exact_bgr_pixels(self):
        expected = np.full((1080, 1920, 3), (11, 22, 33), dtype=np.uint8)
        wgc = _CaptureBackend(error=RuntimeError("wgc unavailable"))
        mss = _CaptureBackend(image=expected)
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": lambda: wgc, "mss": lambda: mss},
        ).connect()
        actual = cap.grab()
        self.assertEqual(cap.backend_name, "mss")
        self.assertEqual(actual.shape, (1080, 1920, 3))
        self.assertTrue(np.array_equal(actual, expected))
        self.assertEqual(mss.calls[-1], ((100, 200, 2020, 1280), 123))
        self.assertTrue(wgc.closed)
        self.assertTrue(cap.close())

    def test_primary_transient_failure_retries_without_degrading(self):
        expected = np.full((1080, 1920, 3), 7, dtype=np.uint8)
        created = []

        def make_wgc():
            backend = _CaptureBackend(
                image=expected, error=None if created else RuntimeError("transient"))
            created.append(backend)
            return backend

        mss_created = []
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": make_wgc,
                               "mss": lambda: mss_created.append(True) or _CaptureBackend(
                                   image=np.zeros((1080, 1920, 3), np.uint8))},
            wgc_retries=1,
        ).connect()
        actual = cap.grab()
        self.assertEqual(int(actual[0, 0, 0]), 7)
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)
        self.assertEqual(cap.backend_name, "wgc")
        self.assertFalse(cap.degraded)
        self.assertEqual(cap.degrade_count, 0)
        self.assertIsNone(cap.degrade_reason)
        self.assertFalse(mss_created)
        self.assertEqual(cap.stats()["backend"], "wgc")
        self.assertFalse(cap.stats()["degraded"])

    def test_persistent_primary_failure_degrades_then_auto_recovers(self):
        state = {"healthy": False, "wgc_calls": 0}

        def make_wgc():
            state["wgc_calls"] += 1
            if state["healthy"]:
                return _CaptureBackend(image=np.full((1080, 1920, 3), 19, np.uint8))
            return _CaptureBackend(error=RuntimeError("wgc session closed"))

        mss = _CaptureBackend(image=np.full((1080, 1920, 3), 23, np.uint8))
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": make_wgc, "mss": lambda: mss},
            wgc_retries=1,
            recover_interval_s=0.05,
        ).connect()
        degraded_frame = cap.grab()
        self.assertEqual(int(degraded_frame[0, 0, 0]), 23)
        self.assertTrue(cap.degraded)
        self.assertEqual(cap.degrade_count, 1)
        self.assertIn("wgc", cap.degrade_reason)
        self.assertEqual(cap.backend_name, "mss")
        self.assertEqual(state["wgc_calls"], 2)  # 初连 1 次 + 原地重试 1 次

        state["healthy"] = True
        time.sleep(0.06)
        recovered = cap.grab()
        self.assertEqual(int(recovered[0, 0, 0]), 19)
        self.assertEqual(cap.backend_name, "wgc")
        self.assertFalse(cap.degraded)
        # 历史降级计数保留用于可观测性，不因恢复而清零。
        self.assertEqual(cap.degrade_count, 1)
        self.assertEqual(state["wgc_calls"], 3)
        self.assertTrue(mss.closed)
        stats = cap.stats()
        self.assertEqual(stats["backend"], "wgc")
        self.assertEqual(stats["degrade_count"], 1)

    def test_desktop_fallback_denied_raises_on_connect(self):
        def make_wgc():
            raise pc_platform.CaptureError("wgc unavailable")

        mss_created = []
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": make_wgc,
                               "mss": lambda: mss_created.append(True) or _CaptureBackend()},
            allow_desktop_fallback=False,
        )
        with self.assertRaisesRegex(pc_platform.CaptureError, "拒绝降级"):
            cap.connect()
        self.assertFalse(mss_created)

    def test_desktop_fallback_denied_raises_on_grab(self):
        wgc = _CaptureBackend(error=RuntimeError("wgc gone"))
        mss_created = []
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": lambda: wgc,
                               "mss": lambda: mss_created.append(True) or _CaptureBackend()},
            wgc_retries=0,
            allow_desktop_fallback=False,
        ).connect()
        with self.assertRaisesRegex(pc_platform.CaptureError, "拒绝降级"):
            cap.grab()
        self.assertFalse(mss_created)
        self.assertEqual(cap.backend_name, "unavailable")
        self.assertIn("拒绝降级", cap.last_error)

    def test_defaults_read_config_switches(self):
        import config
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080), window_api=_WindowApi(),
            backend_factories={"wgc": _CaptureBackend, "mss": _CaptureBackend})
        self.assertEqual(cap.wgc_retries, config.PC_CAPTURE_WGC_RETRIES)
        self.assertEqual(cap.recover_interval_s, config.PC_CAPTURE_RECOVER_INTERVAL_S)
        self.assertIs(cap.allow_desktop_fallback, config.PC_CAPTURE_ALLOW_DESKTOP_FALLBACK)
        with mock.patch.object(config, "PC_CAPTURE_WGC_RETRIES", 0), \
                mock.patch.object(config, "PC_CAPTURE_RECOVER_INTERVAL_S", 0.0), \
                mock.patch.object(config, "PC_CAPTURE_ALLOW_DESKTOP_FALLBACK", False):
            patched = pc_platform.PcCapture(
                expected_size=(1920, 1080), window_api=_WindowApi(),
                backend_factories={"wgc": _CaptureBackend})
        self.assertEqual(patched.wgc_retries, 0)
        self.assertEqual(patched.recover_interval_s, 0.0)
        self.assertFalse(patched.allow_desktop_fallback)

    def test_d006_zero_retries_and_zero_recover_preserve_old_behavior(self):
        wgc_calls = []

        def make_wgc():
            wgc_calls.append(True)
            return _CaptureBackend(error=RuntimeError("wgc gone"))

        mss = _CaptureBackend(image=np.full((1080, 1920, 3), 31, np.uint8))
        cap = pc_platform.PcCapture(
            expected_size=(1920, 1080),
            window_api=_WindowApi(),
            backend_factories={"wgc": make_wgc, "mss": lambda: mss},
            wgc_retries=0,
            recover_interval_s=0.0,
        ).connect()
        first = cap.grab()
        self.assertEqual(int(first[0, 0, 0]), 31)
        self.assertEqual(len(wgc_calls), 1)
        self.assertTrue(cap.degraded)
        self.assertEqual(cap.degrade_count, 1)
        cap.grab()
        # recover_interval_s=0.0 ⇒ 永不探测主后端，保持旧降级行为。
        self.assertEqual(len(wgc_calls), 1)
        self.assertEqual(cap.backend_name, "mss")
        self.assertTrue(cap.degraded)


class _FakeWgcFrame:
    def __init__(self, value):
        self.frame_buffer = np.full((1080, 1920, 3), value, dtype=np.uint8)

    def convert_to_bgr(self):
        return self


class _FakeWgcControl:
    def __init__(self):
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1


class _FakeWgcCapture:
    instances = []

    def __init__(self, **_kwargs):
        self.events = {}
        self.start_calls = 0
        self.control = _FakeWgcControl()
        type(self).instances.append(self)

    def event(self, function):
        self.events[function.__name__] = function
        return function

    def start_free_threaded(self):
        self.start_calls += 1
        self.emit(17)
        return self.control

    def emit(self, value):
        self.events["on_frame_arrived"](_FakeWgcFrame(value), self.control)


class _FakeDxCamera:
    def __init__(self):
        self.start_calls = []
        self.stop_calls = 0
        self.release_calls = 0
        self.latest_calls = 0
        self.image = np.full((1080, 1920, 3), 29, dtype=np.uint8)

    def start(self, **kwargs):
        self.start_calls.append(kwargs)

    def stop(self):
        self.stop_calls += 1

    def release(self):
        self.release_calls += 1

    def get_latest_frame(self):
        self.latest_calls += 1
        return self.image

    def grab(self, **_kwargs):
        raise AssertionError("常驻 DXCAM 不得回退到逐帧 grab")


class PersistentCaptureTests(unittest.TestCase):
    def test_wgc_reuses_one_session_until_close(self):
        _FakeWgcCapture.instances = []
        native = types.SimpleNamespace(WindowsCapture=_FakeWgcCapture)
        with mock.patch.dict(sys.modules, {"windows_capture": native}):
            backend = pc_platform._WgcBackend(_WindowApi(), timeout=0.05)
            first = backend.grab((100, 200, 2020, 1280), 123)
            capture = _FakeWgcCapture.instances[0]
            capture.emit(23)
            second = backend.grab((100, 200, 2020, 1280), 123)
            self.assertEqual(len(_FakeWgcCapture.instances), 1)
            self.assertEqual(capture.start_calls, 1)
            self.assertEqual(int(first[0, 0, 0]), 17)
            self.assertEqual(int(second[0, 0, 0]), 23)
            self.assertEqual(capture.control.stop_calls, 0)
            self.assertTrue(backend.close())
            self.assertEqual(capture.control.stop_calls, 1)
            self.assertTrue(backend.close())
            self.assertEqual(capture.control.stop_calls, 1)

    def test_wgc_static_screen_keeps_reusing_latest_frame_past_half_second(self):
        _FakeWgcCapture.instances = []
        native = types.SimpleNamespace(WindowsCapture=_FakeWgcCapture)
        with mock.patch.dict(sys.modules, {"windows_capture": native}):
            backend = pc_platform._WgcBackend(_WindowApi(), timeout=0.05)
            first = backend.grab((100, 200, 2020, 1280), 123)
            time.sleep(0.55)
            # 静止画面上 WGC 不再产生新帧；已有最新帧必须直接复用，不能假超时回退。
            second = backend.grab((100, 200, 2020, 1280), 123)
            self.assertEqual(len(_FakeWgcCapture.instances), 1)
            self.assertEqual(int(second[0, 0, 0]), int(first[0, 0, 0]))
            self.assertEqual(backend._sequence, 1)

    def test_wgc_closed_session_fails_even_when_latest_frame_exists(self):
        _FakeWgcCapture.instances = []
        native = types.SimpleNamespace(WindowsCapture=_FakeWgcCapture)
        with mock.patch.dict(sys.modules, {"windows_capture": native}):
            backend = pc_platform._WgcBackend(_WindowApi(), timeout=0.05)
            backend.grab((100, 200, 2020, 1280), 123)
            capture = _FakeWgcCapture.instances[0]
            capture.events["on_closed"]()
            with self.assertRaisesRegex(pc_platform.CaptureError, "关闭"):
                backend.grab((100, 200, 2020, 1280), 123)

    def test_wgc_callback_error_is_not_masked_by_old_frame(self):
        _FakeWgcCapture.instances = []
        native = types.SimpleNamespace(WindowsCapture=_FakeWgcCapture)

        class BadFrame:
            frame_buffer = None

            @staticmethod
            def convert_to_bgr():
                raise RuntimeError("injected convert failure")

        with mock.patch.dict(sys.modules, {"windows_capture": native}):
            backend = pc_platform._WgcBackend(_WindowApi(), timeout=0.05)
            backend.grab((100, 200, 2020, 1280), 123)
            capture = _FakeWgcCapture.instances[0]
            capture.events["on_frame_arrived"](BadFrame(), capture.control)
            with self.assertRaisesRegex(pc_platform.CaptureError, "injected convert failure"):
                backend.grab((100, 200, 2020, 1280), 123)

    def test_dxcam_start_latest_and_region_restart(self):
        camera = _FakeDxCamera()
        native = types.SimpleNamespace(create=lambda **_kwargs: camera)
        with mock.patch.dict(sys.modules, {"dxcam": native}):
            backend = pc_platform._DxcamBackend(timeout=0.05)
            backend.grab((100, 200, 2020, 1280), 123)
            backend.grab((100, 200, 2020, 1280), 123)
            self.assertEqual(len(camera.start_calls), 1)
            self.assertEqual(camera.latest_calls, 2)
            backend.grab((0, 0, 1920, 1080), 123)
            self.assertEqual(len(camera.start_calls), 2)
            self.assertGreaterEqual(camera.stop_calls, 1)
            backend.close()
            self.assertEqual(camera.release_calls, 1)

    def test_per_monitor_v2_uses_dpi_awareness_context(self):
        calls = []

        class User32:
            def SetProcessDpiAwarenessContext(self, context):
                calls.append(context.value)
                return True

        result = pc_platform._enable_per_monitor_v2(User32())
        self.assertEqual(result, "per_monitor_v2")
        self.assertEqual(calls, [pc_platform.ctypes.c_void_p(-4).value])

    def test_shcore_denied_hresult_signed_value_is_treated_as_already_set(self):
        class User32:
            pass

        shcore = mock.Mock()
        # 64 位 Windows 上未声明 restype 的 HRESULT 会变成负数；语义仍是 0x80070005。
        shcore.SetProcessDpiAwareness.return_value = -2147024891
        with mock.patch.object(pc_platform.ctypes, "WinDLL", return_value=shcore):
            result = pc_platform._enable_per_monitor_v2(User32())
        self.assertEqual(result, "per_monitor")
        self.assertEqual(shcore.SetProcessDpiAwareness.restype, pc_platform.ctypes.c_uint32)


class WindowsInputTests(unittest.TestCase):
    def _input(self, transport=None):
        return pc_platform.WindowsInput(
            hwnd=123,
            transport=transport or _Transport(),
            client_size=(1920, 1080),
        )

    def test_key_down_requires_expected_foreground_window(self):
        tr = _Transport()
        tr.foreground_hwnd = 999
        inp = self._input(tr)
        with self.assertRaises(pc_platform.ForegroundLostError):
            inp.key_down("w")
        self.assertEqual(tr.events, [])
        self.assertEqual(inp.pending_keys, set())

    def test_release_all_still_releases_after_foreground_is_lost(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.key_down("w")
        inp.down(10, 20)
        tr.foreground_hwnd = 999
        inp.release_all()
        self.assertEqual(inp.pending_keys, set())
        self.assertFalse(inp.touch_pending)
        self.assertIn(("key", 17, True, False), tr.events)
        self.assertTrue(any(e[0] == "mouse" and e[1] == pc_platform.MOUSE_LEFT_UP
                            for e in tr.events))

    def test_tap_uses_client_coordinates_and_function_key_scancode(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.tap(10, 20, hold_ms=0, human=False)
        inp.key_tap("f2", hold_ms=0, human=False)
        move = next(e for e in tr.events if e[0] == "mouse")
        self.assertEqual(move[2], round(110 * 65535 / 1919))
        self.assertEqual(move[3], round(220 * 65535 / 1079))
        self.assertIn(("key", 60, False, False), tr.events)
        self.assertIn(("key", 60, True, False), tr.events)

    def test_move_cursor_sends_only_absolute_move_and_respects_gates(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.move_cursor(960, 120)
        self.assertEqual(len(tr.events), 1)
        event = tr.events[0]
        self.assertEqual(event[0], "mouse")
        flags = event[1]
        self.assertEqual(
            flags,
            pc_platform.MOUSE_MOVE | pc_platform.MOUSE_ABSOLUTE
            | pc_platform.MOUSE_VIRTUAL_DESKTOP,
        )
        self.assertFalse(flags & pc_platform.MOUSE_LEFT_DOWN)
        self.assertFalse(flags & pc_platform.MOUSE_LEFT_UP)
        self.assertEqual(event[2], round(1060 * 65535 / 1919))
        self.assertEqual(event[3], round(320 * 65535 / 1079))
        self.assertEqual(inp.pending_keys, set())
        self.assertFalse(inp.touch_pending)

        tr.events.clear()
        tr.foreground_hwnd = 999
        with self.assertRaises(pc_platform.ForegroundLostError):
            inp.move_cursor(960, 120)
        self.assertEqual(tr.events, [])

        tr.foreground_hwnd = 123
        with self.assertRaises(pc_platform.InputError):
            inp.move_cursor(1920, 120)
        with self.assertRaises(pc_platform.InputError):
            inp.move_cursor(-1, 120)
        self.assertEqual(tr.events, [])

    def test_out_of_bounds_click_is_rejected(self):
        tr = _Transport()
        inp = self._input(tr)
        with self.assertRaises(pc_platform.InputError):
            inp.tap(1920, 20, hold_ms=0, human=False)
        self.assertEqual(tr.events, [])

    def test_release_all_preserves_extended_arrow_scancode(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.key_down("up")
        inp.release_all()
        self.assertIn(("key", 0x48, True, True), tr.events)

    def test_right_click_is_a_toggle_for_run_and_releases(self):
        """用户 2026-11-24：PC 开局点一次鼠标右键进入奔跑态（状态切换）。"""
        tr = _Transport()
        inp = self._input(tr)
        inp.right_click(960, 540, hold_ms=0)
        self.assertIn(("mouse", pc_platform.MOUSE_RIGHT_DOWN, 0, 0), tr.events)
        self.assertIn(("mouse", pc_platform.MOUSE_RIGHT_UP, 0, 0), tr.events)
        # 右键按下/抬起必须成对，且不夹带左键标志
        flags = [e[1] for e in tr.events if e[0] == "mouse"]
        self.assertFalse(any(f & pc_platform.MOUSE_LEFT_DOWN for f in flags))
        self.assertFalse(any(f & pc_platform.MOUSE_LEFT_UP for f in flags))

    def test_right_down_is_released_even_after_foreground_loss(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.right_down(960, 540)
        tr.foreground_hwnd = 999
        inp.release_all()
        self.assertIn(("mouse", pc_platform.MOUSE_RIGHT_UP, 0, 0), tr.events)

    def test_right_click_requires_expected_foreground_window(self):
        tr = _Transport()
        tr.foreground_hwnd = 999
        inp = self._input(tr)
        with self.assertRaises(pc_platform.ForegroundLostError):
            inp.right_click(960, 540, hold_ms=0)
        self.assertEqual(tr.events, [])

    def test_left_click_sends_only_button_events_without_mouse_move_and_checks_foreground(self):
        """★ 2026-12-03 175228：原地左键只发按下/抬起，不移动光标，且守前台。"""
        tr = _Transport()
        inp = self._input(tr)
        inp.left_click(hold_ms=0)
        self.assertEqual(
            tr.events,
            [("mouse", pc_platform.MOUSE_LEFT_DOWN, 0, 0),
             ("mouse", pc_platform.MOUSE_LEFT_UP, 0, 0)],
        )
        self.assertFalse(inp.touch_pending)

        tr2 = _Transport()
        tr2.foreground_hwnd = 999
        inp2 = self._input(tr2)
        with self.assertRaises(pc_platform.ForegroundLostError):
            inp2.left_click(hold_ms=0)
        self.assertEqual(tr2.events, [])

    def test_failed_mouse_up_stays_pending_and_can_be_retried(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.down(10, 20)
        tr.fail_mouse_up = True
        with self.assertRaises(pc_platform.InputError):
            inp.release_all()
        self.assertTrue(inp.touch_pending)
        tr.fail_mouse_up = False
        inp.release_all()
        self.assertFalse(inp.touch_pending)

    def test_close_without_input_does_not_send_stray_mouse_up(self):
        tr = _Transport()
        self._input(tr).close()
        self.assertEqual(tr.events, [])

    def test_drag_accepts_total_ms_and_uses_drag_timeline_and_releases(self):
        tr = _Transport()
        inp = self._input(tr)
        inp.drag((400, 400), (600, 400), total_ms=40, human=True)
        mouse_events = [e for e in tr.events if e[0] == "mouse"]
        downs = [e for e in mouse_events if e[1] & pc_platform.MOUSE_LEFT_DOWN]
        moves = [e for e in mouse_events if e[1] & pc_platform.MOUSE_MOVE]
        self.assertEqual(len(downs), 1)
        self.assertGreaterEqual(len(moves), 3)
        self.assertTrue(mouse_events[-1][1] & pc_platform.MOUSE_LEFT_UP)
        self.assertFalse(inp.touch_pending)

        tr.events.clear()
        inp.drag((400, 400), (600, 400), total_ms=20, human=False)
        mouse_events2 = [e for e in tr.events if e[0] == "mouse"]
        downs2 = [e for e in mouse_events2 if e[1] & pc_platform.MOUSE_LEFT_DOWN]
        moves2 = [e for e in mouse_events2 if e[1] & pc_platform.MOUSE_MOVE]
        self.assertEqual(len(downs2), 1)
        self.assertGreaterEqual(len(moves2), 2)
        self.assertTrue(mouse_events2[-1][1] & pc_platform.MOUSE_LEFT_UP)
        self.assertFalse(inp.touch_pending)


class _RelativeInput:
    def __init__(self):
        self.relative = []
        self.drag_calls = []
        self.sleeps = []

    def move_relative(self, dx, dy):
        self.relative.append((dx, dy))

    def drag(self, *args, **kwargs):
        self.drag_calls.append((args, kwargs))
        raise AssertionError("PC 转向不得退到触摸/左键拖动")

    def key_up(self, _key):
        pass

    def sleep_or_wait(self, seconds):
        self.sleeps.append(seconds)


class PcMotionTests(unittest.TestCase):
    def test_windows_turn_uses_relative_chunks_and_never_drag(self):
        inp = _RelativeInput()
        motion = KeyMotion(inp, touch_cfg={"backend": "windows"},
                           max_step_px=350, dead_zone_px=8)
        self.assertEqual(motion.warm_up_touch(), "windows")
        self.assertTrue(motion.turn(800))
        self.assertEqual(inp.relative, [(350, 0), (350, 0), (100, 0)])
        self.assertEqual(inp.drag_calls, [])

    def test_pc_motion_config_and_step_sleep_pacing(self):
        import config

        inp = _RelativeInput()
        motion = KeyMotion.from_config(inp, config.PC_MOTION,
                                       touch_cfg=config.PC_TOUCH)
        self.assertAlmostEqual(motion.deg_per_px, 0.2336)
        self.assertEqual(motion.max_step_px, 20)
        self.assertEqual(motion.step_sleep_s, 0.02)
        self.assertIs(motion.turn_ready, True)

        self.assertTrue(motion.turn(65))
        self.assertEqual(inp.relative, [(20, 0), (20, 0), (20, 0), (5, 0)])
        # 4 段之间 3 次帧间 sleep；最后一段发完不再等。
        self.assertEqual(inp.sleeps, [0.02, 0.02, 0.02])

        # D006 回退：turn_ready=False 必须拦住 turn()；step_sleep_s=0.0 一字不睡（旧紧循环）。
        locked = KeyMotion.from_config(_RelativeInput(), dict(config.PC_MOTION, turn_ready=False),
                                       touch_cfg=config.PC_TOUCH)
        with self.assertRaises(RuntimeError):
            locked.turn(65)

        fallback = _RelativeInput()
        old = KeyMotion(fallback, touch_cfg={"backend": "windows"},
                        max_step_px=20, dead_zone_px=8, step_sleep_s=0.0)
        self.assertTrue(old.turn(65))
        self.assertEqual(fallback.relative, [(20, 0), (20, 0), (20, 0), (5, 0)])
        self.assertEqual(fallback.sleeps, [])

    def test_windows_pitch_uses_relative_y_chunks_and_step_sleep(self):
        """★ 2026-12-03 175228：纵向俯仰只走 move_relative(0, dy)，按段节流。"""
        inp = _RelativeInput()
        motion = KeyMotion(inp, touch_cfg={"backend": "windows"},
                           max_step_px=20, dead_zone_px=8,
                           step_sleep_s=0.02, deg_per_px=0.25)
        self.assertTrue(motion.pitch(50))
        self.assertEqual(inp.relative, [(0, 20), (0, 20), (0, 10)])
        self.assertEqual(inp.sleeps, [0.02, 0.02])
        self.assertEqual(motion.pitch_count, 3)
        self.assertEqual(motion.turn_count, 0)

        inp.relative.clear()
        inp.sleeps.clear()
        self.assertTrue(motion.pitch_deg(-10))
        self.assertEqual(inp.relative, [(0, -20), (0, -20)])
        self.assertEqual(inp.sleeps, [0.02])
        self.assertEqual(motion.pitch_count, 5)

        locked = KeyMotion(_RelativeInput(), touch_cfg={"backend": "windows"},
                           max_step_px=20, dead_zone_px=8, turn_ready=False)
        with self.assertRaises(RuntimeError):
            locked.pitch(10)


class TurnRateCapTests(unittest.TestCase):
    """A5b 转向/位移速率上限（2026-12-11，D006 可回退）。"""

    def test_turn_deg_capped_to_per_second_window(self):
        import config
        with mock.patch.object(config, "STOP_GATE",
                               {"turn_rate_cap_enabled": True,
                                "turn_deg_per_sec_cap": 180.0,
                                "move_delta_tick_cap": 120.0}):
            motion = KeyMotion(_RelativeInput(), touch_cfg={"backend": "windows"},
                               max_step_px=350, dead_zone_px=8)
            self.assertAlmostEqual(motion._cap_turn_deg(300.0), 180.0, places=6)
            # 1s 窗口内累计已用 180 → 第二条再被截断到 0。
            self.assertAlmostEqual(motion._cap_turn_deg(300.0), 0.0, places=6)

    def test_turn_deg_cap_disabled_is_legacy(self):
        import config
        with mock.patch.object(config, "STOP_GATE",
                               {"turn_rate_cap_enabled": False}):
            motion = KeyMotion(_RelativeInput(), touch_cfg={"backend": "windows"})
            self.assertAlmostEqual(motion._cap_turn_deg(300.0), 300.0, places=6)

    def test_move_delta_tick_capped(self):
        import config
        with mock.patch.object(config, "STOP_GATE",
                               {"turn_rate_cap_enabled": True,
                                "move_delta_tick_cap": 120.0}):
            tr = _Transport()
            inp = pc_platform.WindowsInput(hwnd=123, transport=tr,
                                           client_size=(1920, 1080))
            inp.move_relative(500, -500)
            ev = next(e for e in tr.events if e[0] == "mouse")
            self.assertEqual((ev[2], ev[3]), (120, -120))

    def test_move_delta_cap_disabled_is_legacy(self):
        import config
        with mock.patch.object(config, "STOP_GATE",
                               {"turn_rate_cap_enabled": False}):
            tr = _Transport()
            inp = pc_platform.WindowsInput(hwnd=123, transport=tr,
                                           client_size=(1920, 1080))
            inp.move_relative(500, -500)
            ev = next(e for e in tr.events if e[0] == "mouse")
            self.assertEqual((ev[2], ev[3]), (500, -500))


class MainFactoryTests(unittest.TestCase):
    def test_pc_platform_uses_pc_capture_and_windows_input(self):
        import main

        cap = mock.Mock()
        cap.connect.return_value = cap
        with mock.patch.object(main.config, "PLATFORM", "pc"), \
                mock.patch.object(main.pc_platform, "PcCapture", return_value=cap) as capture_cls, \
                mock.patch.object(main.pc_platform, "WindowsInput") as input_cls:
            self.assertIs(main._open_capture(), cap)
            self.assertIs(main._open_input(cap), input_cls.return_value)
            capture_cls.assert_called_once()
            input_cls.assert_called_once_with(cap)

    def test_mumu_platform_keeps_legacy_capture_and_input(self):
        import main

        cap = mock.Mock()
        cap.connect.return_value = cap
        legacy_input = mock.Mock()
        with mock.patch.object(main.config, "PLATFORM", "mumu"), \
                mock.patch.object(main.capture, "IpcCapture", return_value=cap) as capture_cls, \
                mock.patch.object(main.idv_input, "open_input", return_value=legacy_input) as open_input:
            self.assertIs(main._open_capture(), cap)
            self.assertIs(main._open_input(cap), legacy_input)
            capture_cls.assert_called_once_with(main.config.EMU_ROOT, main.config.EMU_INSTANCE)
            open_input.assert_called_once_with(
                cap, prefer=main.config.INPUT_BACKEND,
                transform=main.config.INPUT_TRANSFORM,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
