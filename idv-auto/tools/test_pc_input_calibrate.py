# -*- coding: utf-8 -*-
"""Step 3-B 标定工具的离线单测：零真机输入、零桌面访问、全部假采集/假输入。"""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from core import pc_platform
from tools import pc_input_calibrate as cal

ROOT = pathlib.Path(__file__).resolve().parents[1]
SAFE_UIPI = {
    "current_elevated": False,
    "target_elevated": False,
    "access_denied": False,
    "uipi_risk": False,
    "reason": "unit-test 同权限",
    "pid": 4242,
}


def _safe_uipi(_hwnd=None):
    return dict(SAFE_UIPI)


def _parser_args(argv):
    return cal.build_parser().parse_args(argv)


# ==================== 假采集 / 假输入 ====================
class FakeCapture:
    def __init__(self, frames=None, sampler=None, hwnd=4242, width=1920, height=1080):
        self.hwnd = hwnd
        self.width = width
        self.height = height
        self.expected_size = (1920, 1080)
        self.backend_name = "fake"
        self.degraded = False
        self.degrade_count = 0
        self.degrade_reason = None
        self.connect_calls = 0
        self.close_calls = 0
        self.grab_calls = 0
        self._frames = list(frames or [])
        self._sampler = sampler
        self._window_api = None

    def connect(self):
        self.connect_calls += 1
        return self

    def close(self):
        self.close_calls += 1
        return True

    def grab(self, copy=True):
        self.grab_calls += 1
        if self._sampler is not None:
            return np.ascontiguousarray(self._sampler())
        if self._frames:
            index = min(self.grab_calls - 1, len(self._frames) - 1)
            return self._frames[index].copy()
        return np.zeros((1080, 1920, 3), dtype=np.uint8)


class FakeInput:
    def __init__(self, hwnd=4242, abort_after=None, sim=None):
        self.hwnd = hwnd
        self.foreground_hwnd = hwnd
        self.f12 = False
        self.events = []
        self.release_calls = 0
        self.sim = sim
        self.abort_after = abort_after  # (event_type, count, "foreground"|"f12")
        self._counts = {}

    def _record(self, event_type, **fields):
        self.events.append({"type": event_type, **fields})
        self._counts[event_type] = self._counts.get(event_type, 0) + 1
        trigger = self.abort_after
        if (trigger and trigger[0] == event_type
                and self._counts[event_type] >= int(trigger[1])):
            if trigger[2] == "f12":
                self.f12 = True
            else:
                self.foreground_hwnd = 999

    def key_down(self, key):
        self._record("key_down", key=key)

    def key_up(self, key):
        self.events.append({"type": "key_up", "key": key})

    def key_tap(self, key, hold_ms=90, human=True):
        self._record("key_tap", key=key, hold_ms=hold_ms, human=human)

    def tap(self, x, y, hold_ms=70, human=True):
        self._record("tap", x=x, y=y, hold_ms=hold_ms, human=human)

    def move_cursor(self, x, y, human=False):
        self._record("move_cursor", x=x, y=y, human=human)

    def move_relative(self, dx, dy):
        self._record("move_relative", dx=dx, dy=dy)
        if self.sim is not None:
            self.sim.move(dx)

    def release_all(self):
        self.release_calls += 1


class PixelMapReader:
    """用左上角像素当开图文标：>0 = 地图开着。"""

    def __init__(self):
        self.calls = []

    def is_open(self, frame):
        self.calls.append(frame.shape)
        return bool(int(frame[0, 0, 0]) > 0)


class ConstantMapReader:
    def __init__(self, value):
        self.value = bool(value)
        self.calls = []

    def is_open(self, frame):
        self.calls.append(frame.shape)
        return self.value


class FakeAligner:
    def __init__(self, result=None):
        self.result = dict(result or {"ok": True, "x": 1.0, "y": 2.0, "score": 0.9})
        self.calls = []

    def locate(self, frame, floor="f1"):
        self.calls.append((frame.shape, floor))
        return dict(self.result)


class FakePrivilegeApi:
    def __init__(self, current=False, target=False, open_error=0, token_error=0,
                 pid=1234):
        self.current = current
        self.target = target
        self.open_error = open_error
        self.token_error = token_error
        self.pid = pid
        self.closed = 0

    def current_elevation(self):
        return self.current, 0

    def pid_of_window(self, _hwnd):
        return self.pid, 0

    def open_process(self, _pid):
        if self.open_error:
            return None, self.open_error
        return "PROC-HANDLE", 0

    def token_elevation(self, _handle):
        return self.target, self.token_error

    def close_handle(self, _handle):
        self.closed += 1


# ==================== 360° 合成环形全景 ====================
class PanoramaSim:
    """虚拟 360° 环形场景：move_relative(dx) 按真值 deg_per_px 改朝向。"""

    WIDTH = 3600
    HEIGHT = 1080
    PANO_PX_PER_SCREEN_PX = 1.25
    SCREEN_WIDTH = 1920
    SCREEN_HEIGHT = 1080

    def __init__(self, deg_per_px=0.125):
        self.deg_per_px = float(deg_per_px)
        self.theta = 0.0
        self.pano = self._build_panorama()

    @classmethod
    def _build_panorama(cls):
        rng = np.random.default_rng(20261123)
        xs = np.linspace(0.0, 2.0 * np.pi, cls.WIDTH, endpoint=False)
        texture = np.zeros(cls.WIDTH, dtype=np.float32)
        for k in range(1, 61):
            amplitude = 1.0 / float(np.sqrt(k))
            texture += amplitude * np.sin(k * xs + rng.uniform(0, 2 * np.pi))
        texture = (texture - texture.min()) / max(float(np.ptp(texture)), 1e-6)
        texture = texture * 200.0 + 30.0
        rows = np.linspace(0.0, 2.0 * np.pi * 3.0, cls.HEIGHT)[:, None]
        base = np.repeat(texture[None, :], cls.HEIGHT, axis=0)
        pano = np.empty((cls.HEIGHT, cls.WIDTH, 3), dtype=np.uint8)
        pano[..., 0] = np.clip(base * (1.0 + 0.15 * np.sin(rows)), 0, 255)
        pano[..., 1] = np.clip(base * 0.8 + 30.0 * np.sin(rows + 1.2), 0, 255)
        pano[..., 2] = np.clip(255.0 - base * 0.6, 0, 255)
        return pano

    def grab(self):
        base_x = self.theta * (self.WIDTH / 360.0)
        columns = np.arange(self.SCREEN_WIDTH, dtype=np.float64)
        indices = np.rint(
            base_x + (columns - self.SCREEN_WIDTH / 2.0) * self.PANO_PX_PER_SCREEN_PX
        ).astype(np.int64) % self.WIDTH
        return np.ascontiguousarray(self.pano[:, indices])

    def move(self, dx):
        self.theta = (self.theta + float(dx) * self.deg_per_px) % 360.0


def _frame(marker=0, fill=0):
    frame = np.full((1080, 1920, 3), int(fill), dtype=np.uint8)
    frame[0, 0, 0] = int(marker)
    return frame


def _textured_frame(seed=5):
    rng = np.random.default_rng(seed)
    frame = rng.integers(0, 256, size=(1080, 1920, 3), dtype=np.uint8)
    frame[0, 0, 0] = 0
    return frame


# ==================== 1. dry-run 严格零输入 ====================
class DryRunZeroInputTests(unittest.TestCase):
    def _run_dry(self, argv):
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args(argv + ["--report-dir", folder])
            with mock.patch.object(cal, "PcCapture") as capture_cls, \
                    mock.patch.object(cal, "WindowsInput") as input_cls, \
                    mock.patch.object(pc_platform, "_Win32Transport") as transport_cls:
                result = cal.run_calibration(args)
            capture_cls.assert_not_called()
            input_cls.assert_not_called()
            transport_cls.assert_not_called()
            self.assertEqual(transport_cls.mock_calls, [])
            self.assertEqual(result["verdict"], "DRY_RUN")
            self.assertTrue(result["dry_run"])
            self.assertFalse(result["armed"])
            self.assertGreater(len(result["steps"]), 0)
            self.assertTrue((pathlib.Path(folder) / f"{cal.REPORT_STEM}.json").is_file())
        return result

    def test_keys_dry_run_never_touches_input_stack(self):
        result = self._run_dry(["--phase", "keys"])
        self.assertTrue(any(step["action"] == "key_tap" for step in result["steps"]))

    def test_turn_dry_run_never_touches_input_stack(self):
        result = self._run_dry(["--phase", "turn"])
        self.assertTrue(any(step["action"] == "scan_360" for step in result["steps"]))


# ==================== 2. SafetyGuard 急停 + 零卡键 ====================
class SafetyGuardAbortTests(unittest.TestCase):
    def test_keys_foreground_loss_raises_and_releases(self):
        frames = [_frame(0), _frame(1), _frame(1), _frame(0)]
        input_obj = FakeInput(abort_after=("key_tap", 1, "foreground"))
        capture = FakeCapture(frames=frames)
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "keys", "--arm", "--countdown", "0", "--keys", "g",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            with self.assertRaises(cal.CalibrationAbortError):
                cal.run_calibration(
                    args,
                    capture_factory=lambda **_kwargs: capture,
                    input_factory=lambda _capture: input_obj,
                    sleep_fn=lambda _seconds: None,
                    foreground_fn=lambda: input_obj.foreground_hwnd,
                    abort_key_fn=lambda: input_obj.f12,
                    uipi_fn=_safe_uipi,
                    map_reader=PixelMapReader(),
                )
        self.assertGreaterEqual(input_obj.release_calls, 1)
        self.assertEqual(capture.close_calls, 1)

    def test_turn_f12_raises_and_releases(self):
        input_obj = FakeInput(abort_after=("move_relative", 2, "f12"))
        capture = FakeCapture(sampler=lambda: _frame(0))
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "turn", "--arm", "--countdown", "0",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            with self.assertRaises(cal.CalibrationAbortError):
                cal.run_calibration(
                    args,
                    capture_factory=lambda **_kwargs: capture,
                    input_factory=lambda _capture: input_obj,
                    sleep_fn=lambda _seconds: None,
                    foreground_fn=lambda: input_obj.foreground_hwnd,
                    abort_key_fn=lambda: input_obj.f12,
                    uipi_fn=_safe_uipi,
                    map_reader=ConstantMapReader(False),
                )
        self.assertGreaterEqual(input_obj.release_calls, 1)
        self.assertEqual(capture.close_calls, 1)


# ==================== 3. 全览点击后立即移开光标 ====================
class FullviewCursorTests(unittest.TestCase):
    def test_g_clicks_fullview_then_moves_cursor_outside_forbidden_zone(self):
        input_obj = FakeInput()
        capture = FakeCapture(frames=[_frame(0), _frame(1), _frame(1, fill=40), _frame(0)])
        aligner = FakeAligner()
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "keys", "--arm", "--countdown", "0", "--keys", "g",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            result = cal.run_calibration(
                args,
                capture_factory=lambda **_kwargs: capture,
                input_factory=lambda _capture: input_obj,
                sleep_fn=lambda _seconds: None,
                foreground_fn=lambda: input_obj.foreground_hwnd,
                abort_key_fn=lambda: input_obj.f12,
                uipi_fn=_safe_uipi,
                map_reader=PixelMapReader(),
                aligner=aligner,
            )
        self.assertEqual(result["verdict"], "READY_FOR_REVIEW")
        self.assertTrue(aligner.calls)
        events = input_obj.events
        tap_index = next(
            index for index, event in enumerate(events)
            if event["type"] == "tap" and event["x"] == cal.FULLVIEW_BUTTON[0])
        self.assertEqual(tap_index + 1, len(events) - 2)  # tap 后紧跟 move_cursor，随后才是关图 G
        move = events[tap_index + 1]
        self.assertEqual(move["type"], "move_cursor")
        x0, y0, x1, y1 = cal.FULLVIEW_FORBIDDEN_ZONE
        self.assertFalse(x0 <= move["x"] < x1 and y0 <= move["y"] < y1)


# ==================== 4. 开图态拒绝跑 turn ====================
class TurnMapOpenRejectTests(unittest.TestCase):
    def test_turn_aborts_with_zero_mouse_events_when_map_is_open(self):
        input_obj = FakeInput()
        capture = FakeCapture(sampler=lambda: _frame(1))
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "turn", "--arm", "--countdown", "0",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            result = cal.run_calibration(
                args,
                capture_factory=lambda **_kwargs: capture,
                input_factory=lambda _capture: input_obj,
                sleep_fn=lambda _seconds: None,
                foreground_fn=lambda: input_obj.foreground_hwnd,
                abort_key_fn=lambda: input_obj.f12,
                uipi_fn=_safe_uipi,
                map_reader=ConstantMapReader(True),
            )
        self.assertEqual(result["verdict"], "ABORTED")
        self.assertFalse(result["ok"])
        self.assertEqual(result["measurements"]["map_open"], True)
        self.assertEqual(input_obj.events, [])


# ==================== 5. preflight 零输入预检 ====================
class PreflightZeroInputTests(unittest.TestCase):
    def test_preflight_runs_readonly_checks_and_saves_png(self):
        input_obj = FakeInput()
        capture = FakeCapture(frames=[_frame(0, fill=33)])
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "preflight",
                "--report-dir", folder,
                "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            result = cal.run_calibration(
                args,
                capture_factory=lambda **_kwargs: capture,
                input_factory=lambda _capture: input_obj,
                sleep_fn=lambda _seconds: None,
                foreground_fn=lambda: input_obj.foreground_hwnd,
                abort_key_fn=lambda: input_obj.f12,
                uipi_fn=_safe_uipi,
                map_reader=ConstantMapReader(False),
            )
            preflight_png = pathlib.Path(folder) / "frames" / "00_preflight.png"
            self.assertTrue(preflight_png.is_file())
            payload = json.loads(
                (pathlib.Path(folder) / f"{cal.REPORT_STEM}.json").read_text(
                    encoding="utf-8"))
        self.assertEqual(input_obj.events, [])
        self.assertEqual(result["verdict"], "PREFLIGHT_OK")
        self.assertTrue(result["ok"])
        self.assertEqual(result["checks"]["size_ok"], True)
        self.assertEqual(result["checks"]["degraded"], False)
        self.assertEqual(result["checks"]["uipi"]["uipi_risk"], False)
        self.assertEqual(payload["verdict"], "PREFLIGHT_OK")
        self.assertTrue(payload["dry_run"])


# ==================== 6. 360° 合成环形全景闭环 ====================
class Panorama360Tests(unittest.TestCase):
    def test_synthetic_panorama_closes_360_with_correct_sign_and_gain(self):
        sim = PanoramaSim(deg_per_px=0.125)
        input_obj = FakeInput(sim=sim)
        capture = FakeCapture(sampler=sim.grab)
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "turn", "--arm", "--countdown", "0",
                "--dx", "80", "--scan-step-dx", "80", "--scan-max-steps", "60",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            result = cal.run_calibration(
                args,
                capture_factory=lambda **_kwargs: capture,
                input_factory=lambda _capture: input_obj,
                sleep_fn=lambda _seconds: None,
                foreground_fn=lambda: input_obj.foreground_hwnd,
                abort_key_fn=lambda: input_obj.f12,
                uipi_fn=_safe_uipi,
                map_reader=ConstantMapReader(False),
            )
        pos = result["measurements"]["pos"]
        ret = result["measurements"]["ret"]
        self.assertLess(pos["shift_x_px"], 0.0, "相机右转必须让 3D 背景左移（shift_x < 0）")
        self.assertGreater(pos["phase_response"], 0.25)
        self.assertGreater(ret["ncc_similarity"], 0.95)
        scan = result["measurements"]["scan"]
        self.assertTrue(scan["ok"], scan)
        relative_error = abs(scan["deg_per_px"] - 0.125) / 0.125
        self.assertLessEqual(relative_error, 0.05)
        self.assertEqual(scan["peak_step"], 36)
        self.assertAlmostEqual(scan["total_dx_360"], 2880.0, delta=5.0)
        self.assertEqual(result["verdict"], "READY_FOR_REVIEW")


# ==================== 7. 静止画面止损 ====================
class StaticFrameStopLossTests(unittest.TestCase):
    def test_static_frames_end_as_no_rotation_stop_loss(self):
        input_obj = FakeInput()
        capture = FakeCapture(sampler=lambda: _frame(0, fill=17))
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "turn", "--arm", "--countdown", "0",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            result = cal.run_calibration(
                args,
                capture_factory=lambda **_kwargs: capture,
                input_factory=lambda _capture: input_obj,
                sleep_fn=lambda _seconds: None,
                foreground_fn=lambda: input_obj.foreground_hwnd,
                abort_key_fn=lambda: input_obj.f12,
                uipi_fn=_safe_uipi,
                map_reader=ConstantMapReader(False),
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "no_rotation_detected")
        self.assertEqual(result["verdict"], "BLOCKED_STOP_LOSS")


# ==================== 8. UIPI 权限检测 ====================
class UipiPrivilegeTests(unittest.TestCase):
    def test_target_elevated_while_current_is_not_sets_risk(self):
        result = cal.check_uipi_privilege(123, FakePrivilegeApi(current=False, target=True))
        self.assertTrue(result["uipi_risk"])
        self.assertIs(result["current_elevated"], False)
        self.assertIs(result["target_elevated"], True)
        self.assertIn("已提权", result["reason"])

    def test_open_process_access_denied_sets_risk(self):
        result = cal.check_uipi_privilege(
            123, FakePrivilegeApi(current=False, target=None, open_error=5))
        self.assertTrue(result["uipi_risk"])
        self.assertTrue(result["access_denied"])
        self.assertIsNone(result["target_elevated"])
        self.assertIn("拒绝访问", result["reason"])

    def test_same_privilege_has_no_risk(self):
        result = cal.check_uipi_privilege(123, FakePrivilegeApi(current=False, target=False))
        self.assertFalse(result["uipi_risk"])
        self.assertFalse(result["access_denied"])


# ==================== 9. Tab 空背包（价值 0）兼容 ====================
class NoneBackpackReader:
    """准备房空背包：BackpackReader 读不出价值时返回 None。"""

    def read(self, _frame):
        return None


class TabEmptyBagTests(unittest.TestCase):
    def _run(self, frames):
        input_obj = FakeInput()
        capture = FakeCapture(frames=frames)
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "keys", "--arm", "--countdown", "0", "--keys", "tab",
                "--report-dir", folder, "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            with mock.patch.object(cal.hud, "BackpackReader", NoneBackpackReader):
                result = cal.run_calibration(
                    args,
                    capture_factory=lambda **_kwargs: capture,
                    input_factory=lambda _capture: input_obj,
                    sleep_fn=lambda _seconds: None,
                    foreground_fn=lambda: input_obj.foreground_hwnd,
                    abort_key_fn=lambda: input_obj.f12,
                    uipi_fn=_safe_uipi,
                    map_reader=PixelMapReader(),
                )
        return result

    def test_tab_empty_bag_passes_when_ui_toggles_and_fails_when_static(self):
        # ① 界面明显打开又关闭（变化率 100%）但空包价值 0：必须放行。
        toggled = self._run([_frame(0), _frame(0, fill=90), _frame(0), _frame(0)])
        tab = toggled["measurements"]["tab"]
        self.assertIsNone(tab["open_value"])
        self.assertTrue(tab["ui_toggled"])
        self.assertGreaterEqual(tab["toggle_diff_pct"], 5.0)
        self.assertEqual(toggled["verdict"], "READY_FOR_REVIEW")

        # ② 画面完全静止（变化率 0%）：Tab 等于没生效，必须止损。
        static = self._run([_frame(0)] * 4)
        tab = static["measurements"]["tab"]
        self.assertFalse(tab["ui_toggled"])
        self.assertLess(tab["toggle_diff_pct"], 5.0)
        self.assertEqual(static["verdict"], "BLOCKED_STOP_LOSS")


# ==================== 10. 报告产物 + 红线回归 ====================
class ReportAndRedlineTests(unittest.TestCase):
    def test_reports_are_utf8_no_bom_lf_and_redlines_hold(self):
        import config

        before = (ROOT / "tools" / "pc_probe_readonly.py").read_bytes()
        cfg_before = (ROOT / "config.py").read_bytes()
        turn_ready_before = config.PC_MOTION["turn_ready"]
        with tempfile.TemporaryDirectory() as folder:
            args = _parser_args([
                "--phase", "keys",
                "--report-dir", folder,
                "--out-dir", str(pathlib.Path(folder) / "frames"),
            ])
            with mock.patch.object(cal, "PcCapture") as capture_cls, \
                    mock.patch.object(cal, "WindowsInput") as input_cls, \
                    mock.patch.object(pc_platform, "_Win32Transport") as transport_cls:
                result = cal.run_calibration(args)
            capture_cls.assert_not_called()
            input_cls.assert_not_called()
            transport_cls.assert_not_called()
            self.assertEqual(result["verdict"], "DRY_RUN")
            self.assertEqual(result["turn_ready"], turn_ready_before)

            json_path = pathlib.Path(folder) / f"{cal.REPORT_STEM}.json"
            md_path = pathlib.Path(folder) / f"{cal.REPORT_STEM}.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            for path in (json_path, md_path):
                data = path.read_bytes()
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), f"{path.name} 不得有 BOM")
                self.assertNotIn(b"\r\n", data, f"{path.name} 必须 LF")
                data.decode("utf-8")
                self.assertIn(b"Step 3-B", data)
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema"], cal.SCHEMA)
            self.assertEqual(payload["verdict"], "DRY_RUN")
            self.assertFalse(payload["armed"])

        self.assertEqual(
            (ROOT / "tools" / "pc_probe_readonly.py").read_bytes(), before,
            "标定工具运行不得改动只读探针")
        self.assertEqual(
            (ROOT / "config.py").read_bytes(), cfg_before,
            "标定工具运行不得修改 config.py")
        source = before.decode("utf-8")
        for token in ("pc_input_calibrate", "WindowsInput", "SendInput"):
            self.assertNotIn(token, source)
        self.assertIs(config.PC_MOTION["turn_ready"], True)
        self.assertIs(config.PC_MOTION["turn_ready"], turn_ready_before)
        cal_source = (ROOT / "tools" / "pc_input_calibrate.py").read_text(encoding="utf-8")
        self.assertNotIn("map_graph", cal_source)


# ==================== 纯算法补充 ====================
class AlgorithmUnitTests(unittest.TestCase):
    def test_identical_frames_have_unit_similarity_and_zero_diff(self):
        frame = _textured_frame()
        measured = cal.measure_view_change(frame, frame.copy())
        self.assertTrue(measured["ok"])
        self.assertEqual(measured["full_diff_pct"], 0.0)
        self.assertEqual(measured["edge_diff_pct"], 0.0)
        self.assertAlmostEqual(measured["ncc_similarity"], 1.0, places=6)
        self.assertAlmostEqual(measured["shift_x_px"], 0.0, places=3)

    def test_estimator_returns_125_and_reports_no_rotation(self):
        similarities = [1.0]
        similarities += [0.2] * 34
        similarities += [0.85, 1.0, 0.85, 0.3]
        estimate = cal.estimate_deg_per_px_from_scan(80, similarities)
        self.assertTrue(estimate["ok"], estimate)
        self.assertEqual(estimate["peak_step"], 36)
        self.assertAlmostEqual(estimate["deg_per_px"], 0.125, places=6)
        self.assertAlmostEqual(estimate["total_dx_360"], 2880.0, places=6)

        flat = cal.estimate_deg_per_px_from_scan(80, [1.0] * 10)
        self.assertFalse(flat["ok"])
        self.assertEqual(flat["reason"], "no_rotation_detected")

        incomplete = cal.estimate_deg_per_px_from_scan(80, [1.0] + [0.2] * 12)
        self.assertFalse(incomplete["ok"])
        self.assertEqual(incomplete["reason"], "did_not_complete_360")

    def test_multi_revolution_scan_locks_first_revolution_peak(self):
        similarities = [1.0]
        similarities += [0.2] * 14                  # steps 1..14：离开起点
        similarities += [0.60, 0.81, 0.60]          # steps 15..17：第 1 圈返回峰 step=16
        similarities += [0.1, 0.3] * 22             # steps 18..61：低相似离去段
        similarities += [0.3]                       # step 62
        similarities += [0.89]                      # step 63：第 4 圈谐波峰（更高）
        similarities += [0.3, 0.2] * 8              # steps 64..79
        self.assertEqual(len(similarities), 80)

        estimate = cal.estimate_deg_per_px_from_scan(80, similarities)
        self.assertTrue(estimate["ok"], estimate)
        self.assertEqual(estimate["peak_step"], 16, "必须锁定第 1 圈返回峰，不得被第 4 圈谐波覆盖")
        self.assertAlmostEqual(estimate["peak_similarity"], 0.81, places=6)
        self.assertAlmostEqual(estimate["deg_per_px"], 0.28125, places=6)
        self.assertAlmostEqual(estimate["total_dx_360"], 1280.0, places=6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
