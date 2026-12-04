# -*- coding: utf-8 -*-
"""Step 4-Live `tools/pc_nav_verify.py` 全离线单测。"""
from __future__ import annotations

import ast
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from core import pc_platform  # noqa: E402
from core.map_graph import MapGraph  # noqa: E402
from tools import pc_nav_verify as nv  # noqa: E402
from tools import test_global_nav_sim as nav_sim  # noqa: E402

ROUTE_START = tuple(MapGraph.load().get_node("route_start")["xy"])


def setUpModule():
    if nav_sim.GRAPH is None or nav_sim.START is None:
        nav_sim.setUpModule()


def _make_sim(theta_deg=0.0, seed=0, start=None):
    setUpModule()
    return nav_sim.WalkSim(theta_deg=theta_deg, seed=seed, start=start or ROUTE_START)


def _make_args(**overrides):
    defaults = dict(
        phase="dry-run",
        arm=False,
        countdown=0.0,
        allow_desktop_fallback=False,
        targets="wood_1,wood_2,mixed_1,mixed_2",
        return_exit=False,
        start_x=None,
        start_y=None,
        step_sec=0.85,
        settle_sec=0.20,
        max_leg_steps=80,
        out_dir=pathlib.Path("unused_out"),
        report_dir=pathlib.Path("unused_report"),
        keep_map_open=False,
    )
    defaults.update(overrides)
    return types.SimpleNamespace(**defaults)


class _BridgeCapture:
    def __init__(self, *, width=1920, height=1080, hwnd=4242, degraded=False,
                 map_open=False, view="myloc", true_fullview=None, g_opens_view="myloc"):
        self.hwnd = hwnd
        self.width = width
        self.height = height
        self.expected_size = config.PC_CLIENT_SIZE
        self.backend_name = "wgc"
        self.degraded = degraded
        self.degrade_count = 1 if degraded else 0
        self.degrade_reason = "forced" if degraded else None
        self.map_open = map_open
        self.view = view
        self.true_fullview = (view == "fullview") if true_fullview is None else bool(true_fullview)
        self.g_opens_view = g_opens_view
        self.closed = False
        self.grab_count = 0

    def connect(self):
        return self

    def grab(self):
        self.grab_count += 1
        return np.full((64, 64, 3), 24, dtype=np.uint8)

    def close(self):
        self.closed = True


class _BridgeReader:
    def __init__(self, capture):
        self.capture = capture

    def is_open(self, frame):
        return bool(self.capture.map_open)

    def view(self, frame):
        return self.capture.view if self.capture.map_open else None


class _BridgeAligner:
    def __init__(self, capture, sim, *, force_initial_failure=None, force_always_failure=None):
        self.capture = capture
        self.sim = sim
        self.force_initial_failure = force_initial_failure
        self.force_always_failure = force_always_failure
        self.calls = 0

    def locate(self, frame, floor="f1", moving=False):
        self.calls += 1
        if not self.capture.map_open:
            return {"ok": False, "reason": "map_not_open"}
        if self.capture.view != "fullview":
            return {"ok": False, "reason": f"view_{self.capture.view or 'unknown'}"}
        if not self.capture.true_fullview:
            return {"ok": False, "reason": "non_unique_peak"}
        if self.force_always_failure:
            return {"ok": False, "reason": self.force_always_failure}
        if self.force_initial_failure and self.calls == 1:
            return {"ok": False, "reason": self.force_initial_failure}
        return self.sim.observe()


class _BridgeInput:
    def __init__(self, capture, sim, *, on_apply=None, on_key_down=None):
        self.capture = capture
        self.sim = sim
        self.on_apply = on_apply
        self.on_key_down = on_key_down
        self.events = []
        self.held = set()
        self.step_keys = []
        self.applied_moves = 0
        self.release_all_calls = 0
        self.key_down_history = []

    def key_down(self, key):
        k = str(key).lower()
        self.events.append(("key_down", k))
        self.key_down_history.append(k)
        self.held.add(k)
        if k in ("w", "a", "s", "d") and k not in self.step_keys:
            self.step_keys.append(k)
        if self.on_key_down is not None:
            self.on_key_down(self, k)

    def key_up(self, key):
        k = str(key).lower()
        self.events.append(("key_up", k))
        self.held.discard(k)
        if not self.held and self.step_keys:
            moved = list(self.step_keys)
            self.step_keys.clear()
            self.sim.apply(moved)
            self.applied_moves += 1
            if self.on_apply is not None:
                self.on_apply(self, moved)

    def key_tap(self, key, hold_ms=90, human=True):
        k = str(key).lower()
        self.events.append(("key_tap", k))
        if k == "g":
            self.capture.map_open = not self.capture.map_open
            if self.capture.map_open:
                self.capture.view = self.capture.g_opens_view
                self.capture.true_fullview = False

    def tap(self, x, y, hold_ms=70, human=True):
        pt = (int(x), int(y))
        self.events.append(("tap", pt))
        if pt == nv.FULLVIEW_BUTTON and self.capture.map_open:
            self.capture.view = "fullview"
            self.capture.true_fullview = True

    def move_cursor(self, x, y, human=False):
        self.events.append(("move_cursor", (int(x), int(y))))

    def move_relative(self, dx, dy):
        self.events.append(("move_relative", (int(dx), int(dy))))

    def release_all(self):
        self.events.append(("release_all", None))
        self.release_all_calls += 1
        self.held.clear()
        self.step_keys.clear()


class _DummyRawInput:
    def __init__(self):
        self.events = []
        self.held = set()
        self.release_all_calls = 0

    def key_down(self, key):
        self.events.append(("key_down", key))
        self.held.add(key)

    def key_up(self, key):
        self.events.append(("key_up", key))
        self.held.discard(key)

    def key_tap(self, key, hold_ms=90, human=True):
        self.events.append(("key_tap", key))

    def tap(self, x, y, hold_ms=70, human=True):
        self.events.append(("tap", (x, y)))

    def move_cursor(self, x, y, human=False):
        self.events.append(("move_cursor", (x, y)))

    def release_all(self):
        self.release_all_calls += 1
        self.held.clear()


def _assert_fullview_immediately_parks_cursor(test_case, events):
    for idx, (kind, payload) in enumerate(events):
        if kind == "tap" and payload == nv.FULLVIEW_BUTTON:
            test_case.assertLess(
                idx + 1, len(events),
                "tap(FULLVIEW_BUTTON) 后必须紧跟 move_cursor",
            )
            nxt_kind, nxt_payload = events[idx + 1]
            test_case.assertEqual(nxt_kind, "move_cursor")
            test_case.assertEqual(nxt_payload, nv.CURSOR_SAFE_POINT)
            test_case.assertFalse(nv._in_forbidden_zone(nxt_payload))


class DryRunAndPreflightTests(unittest.TestCase):
    def test_dry_run_and_unarmed_run_never_touch_input_stack(self):
        for phase in ("dry-run", "run"):
            with tempfile.TemporaryDirectory() as folder:
                args = _make_args(
                    phase=phase, arm=False,
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                )
                with mock.patch.object(nv, "PcCapture") as cap_cls, \
                        mock.patch.object(nv, "WindowsInput") as inp_cls, \
                        mock.patch.object(pc_platform, "_Win32Transport") as tr_cls:
                    res = nv.run_nav_verify(args)
                cap_cls.assert_not_called()
                inp_cls.assert_not_called()
                tr_cls.assert_not_called()
                self.assertEqual(res["verdict"], "DRY_RUN")
                self.assertTrue(res["dry_run"])
                self.assertFalse(res["armed"])
                self.assertEqual(res["exit_code"], 0)
                self.assertEqual(len(res["legs"]), 4)
                self.assertEqual(
                    [leg["node_id"] for leg in res["legs"]],
                    ["wood_1", "wood_2", "mixed_1", "mixed_2"],
                )

    def test_preflight_pass_and_stop_loss_blocks(self):
        sim = _make_sim(theta_deg=0.0, seed=1)
        cap_ok = _BridgeCapture(map_open=True, view="fullview")
        with tempfile.TemporaryDirectory() as folder:
            args = _make_args(
                phase="preflight", arm=False,
                out_dir=pathlib.Path(folder) / "frames",
                report_dir=pathlib.Path(folder),
            )
            with mock.patch.object(nv, "WindowsInput") as inp_cls:
                res = nv.run_nav_verify(
                    args,
                    capture_factory=lambda **kw: cap_ok,
                    uipi_fn=lambda hwnd: {"uipi_risk": False},
                    map_reader=_BridgeReader(cap_ok),
                    aligner=_BridgeAligner(cap_ok, sim),
                )
            inp_cls.assert_not_called()
            self.assertEqual(res["verdict"], "PREFLIGHT_OK")
            self.assertTrue(res["ok"])
            self.assertTrue(cap_ok.closed)

        # 1) 非 1080p 客户区直接阻断
        cap_bad_size = _BridgeCapture(width=1897, height=951, map_open=True, view="fullview")
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="preflight", arm=False,
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap_bad_size,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap_bad_size),
                aligner=_BridgeAligner(cap_bad_size, sim),
            )
            self.assertEqual(res["verdict"], "BLOCKED_STOP_LOSS")
            self.assertEqual(res["reason"], "size_mismatch")

        # 2) 单房圆雾 non_unique_peak 直接阻断
        cap_fog = _BridgeCapture(map_open=True, view="fullview")
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="preflight", arm=False,
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap_fog,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap_fog),
                aligner=_BridgeAligner(cap_fog, sim, force_initial_failure="non_unique_peak"),
            )
            self.assertEqual(res["verdict"], "BLOCKED_STOP_LOSS")
            self.assertEqual(res["reason"], "non_unique_peak")


class StopLossAndSafetyTests(unittest.TestCase):
    def test_initial_locate_failure_sends_zero_wasd_keys(self):
        sim = _make_sim(theta_deg=0.0, seed=2)
        cap = _BridgeCapture(map_open=True, view="fullview")
        inp = _BridgeInput(cap, sim)
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True,
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim, force_always_failure="non_unique_peak"),
            )
        self.assertEqual(res["verdict"], "BLOCKED_STOP_LOSS")
        self.assertEqual(res["reason"], "non_unique_peak")
        self.assertEqual(inp.key_down_history, [])
        self.assertEqual(inp.applied_moves, 0)
        self.assertGreaterEqual(inp.release_all_calls, 1)
        _assert_fullview_immediately_parks_cursor(self, inp.events)

    def test_uipi_risk_blocks_before_input_instantiation(self):
        sim = _make_sim(theta_deg=0.0, seed=3)
        cap = _BridgeCapture(map_open=True, view="fullview")
        input_factory = mock.Mock()
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True,
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=input_factory,
                sleep_fn=lambda s: None,
                uipi_fn=lambda hwnd: {"uipi_risk": True, "reason": "elevated_target"},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim),
            )
        input_factory.assert_not_called()
        self.assertEqual(res["verdict"], "BLOCKED_STOP_LOSS")
        self.assertEqual(res["reason"], "uipi_blocked")
        self.assertTrue(res["uipi_risk"])
        self.assertTrue(cap.closed)

    def test_f12_abort_during_hold_releases_keys_and_writes_aborted_report(self):
        sim = _make_sim(theta_deg=30.0, seed=4)
        cap = _BridgeCapture(map_open=False, view="myloc")
        abort_state = {"f12": False}

        def trigger_f12(inp_obj, key):
            if key in ("w", "a", "s", "d"):
                abort_state["f12"] = True

        inp = _BridgeInput(cap, sim, on_key_down=trigger_f12)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(nv.CalibrationAbortError):
                nv.run_nav_verify(
                    _make_args(
                        phase="run", arm=True,
                        out_dir=pathlib.Path(folder) / "frames",
                        report_dir=pathlib.Path(folder),
                    ),
                    capture_factory=lambda **kw: cap,
                    input_factory=lambda c: inp,
                    sleep_fn=lambda s: None,
                    foreground_fn=lambda: cap.hwnd,
                    abort_key_fn=lambda: abort_state["f12"],
                    uipi_fn=lambda hwnd: {"uipi_risk": False},
                    map_reader=_BridgeReader(cap),
                    aligner=_BridgeAligner(cap, sim),
                )
            report = json.loads(
                (pathlib.Path(folder) / f"{nv.REPORT_STEM}.json").read_text(encoding="utf-8")
            )
        self.assertEqual(report["verdict"], "ABORTED")
        self.assertFalse(inp.held)
        self.assertGreaterEqual(inp.release_all_calls, 1)
        # 急停后不得在收尾再补发 G 键
        last_rel = len(inp.events) - 1 - inp.events[::-1].index(("release_all", None))
        trailing_events = inp.events[last_rel + 1:]
        self.assertEqual(trailing_events, [])

    def test_foreground_loss_abort_releases_all_and_skips_trailing_g(self):
        sim = _make_sim(theta_deg=45.0, seed=5)
        cap = _BridgeCapture(map_open=False, view="myloc")
        fg_state = {"hwnd": cap.hwnd}

        def lose_focus(inp_obj, moves):
            if inp_obj.applied_moves >= 3:
                fg_state["hwnd"] = 99999

        inp = _BridgeInput(cap, sim, on_apply=lose_focus)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(nv.CalibrationAbortError):
                nv.run_nav_verify(
                    _make_args(
                        phase="run", arm=True,
                        out_dir=pathlib.Path(folder) / "frames",
                        report_dir=pathlib.Path(folder),
                    ),
                    capture_factory=lambda **kw: cap,
                    input_factory=lambda c: inp,
                    sleep_fn=lambda s: None,
                    foreground_fn=lambda: fg_state["hwnd"],
                    abort_key_fn=lambda: False,
                    uipi_fn=lambda hwnd: {"uipi_risk": False},
                    map_reader=_BridgeReader(cap),
                    aligner=_BridgeAligner(cap, sim),
                )
            report = json.loads(
                (pathlib.Path(folder) / f"{nv.REPORT_STEM}.json").read_text(encoding="utf-8")
            )
        self.assertEqual(report["verdict"], "ABORTED")
        self.assertIn("失去前台", report["reason"])
        self.assertFalse(inp.held)
        self.assertGreaterEqual(inp.release_all_calls, 1)
        last_rel = len(inp.events) - 1 - inp.events[::-1].index(("release_all", None))
        self.assertEqual(inp.events[last_rel + 1:], [])

    def test_hold_wasd_rejects_non_wasd_and_conflicting_keys(self):
        raw = _DummyRawInput()
        guard = nv.SafetyGuard(42, lambda: 42, lambda: False)
        for bad in (["f"], ["q"], ["g"], ["space"], ["w", "f"], ["w", "s"], ["a", "d"], []):
            with self.assertRaises(ValueError):
                nv._hold_wasd(raw, guard, bad, hold_sec=0.2, sleep_fn=lambda s: None)
        self.assertEqual(raw.events, [])


class EndToEndWalkSimTests(unittest.TestCase):
    def test_myloc_initial_view_taps_fullview_and_parks_cursor(self):
        sim = _make_sim(theta_deg=0.0, seed=6)
        cap = _BridgeCapture(map_open=True, view="myloc")
        inp = _BridgeInput(cap, sim)
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True, targets="wood_1",
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim),
            )
        self.assertEqual(res["verdict"], "READY_FOR_REVIEW", msg=res.get("reason"))
        _assert_fullview_immediately_parks_cursor(self, inp.events)
        self.assertEqual(inp.events[0], ("tap", nv.FULLVIEW_BUTTON))
        self.assertEqual(inp.events[1], ("move_cursor", nv.CURSOR_SAFE_POINT))

    def test_pc_g_open_with_area98_fullview_label_still_clicks_fullview_and_parks_cursor(self):
        sim = _make_sim(theta_deg=60.0, seed=12)
        cap = _BridgeCapture(
            map_open=False, view="fullview", true_fullview=False, g_opens_view="fullview",
        )
        inp = _BridgeInput(cap, sim)
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True, targets="wood_1",
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim),
            )
        self.assertEqual(res["verdict"], "READY_FOR_REVIEW", msg=res.get("reason"))
        _assert_fullview_immediately_parks_cursor(self, inp.events)
        self.assertEqual(inp.events[0], ("key_tap", "g"))
        self.assertEqual(inp.events[1], ("tap", nv.FULLVIEW_BUTTON))
        self.assertEqual(inp.events[2], ("move_cursor", nv.CURSOR_SAFE_POINT))

    def test_preopened_pc_myloc_with_area98_retries_fullview_once_and_recovers(self):
        sim = _make_sim(theta_deg=45.0, seed=13)
        cap = _BridgeCapture(map_open=True, view="fullview", true_fullview=False)
        inp = _BridgeInput(cap, sim)
        aligner = _BridgeAligner(cap, sim)
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True, targets="wood_1",
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=aligner,
            )
        self.assertEqual(res["verdict"], "READY_FOR_REVIEW", msg=res.get("reason"))
        _assert_fullview_immediately_parks_cursor(self, inp.events)
        self.assertEqual(inp.events[0], ("tap", nv.FULLVIEW_BUTTON))
        self.assertEqual(inp.events[1], ("move_cursor", nv.CURSOR_SAFE_POINT))
        self.assertGreaterEqual(aligner.calls, 2)

    def test_full_four_slot_tour_with_walksim_non_zero_heading(self):
        sim = _make_sim(theta_deg=60.0, seed=7)
        cap = _BridgeCapture(map_open=False, view="myloc")
        inp = _BridgeInput(cap, sim)
        with tempfile.TemporaryDirectory() as folder:
            out_dir = pathlib.Path(folder) / "frames"
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True,
                    targets="wood_1,wood_2,mixed_1,mixed_2",
                    out_dir=out_dir,
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim),
            )
            self.assertEqual(res["verdict"], "READY_FOR_REVIEW", msg=res.get("reason"))
            self.assertTrue(res["ok"])
            self.assertEqual(sim.wall_penetrations, 0)
            self.assertEqual(len(res["legs"]), 4)
            self.assertTrue(all(leg["ok"] for leg in res["legs"]))
            self.assertTrue(all(k in nv.ALLOWED_WASD for k in inp.key_down_history))
            self.assertFalse(cap.map_open)
            self.assertTrue(cap.closed)
            self.assertGreaterEqual(inp.release_all_calls, 1)
            _assert_fullview_immediately_parks_cursor(self, inp.events)

            overlay = out_dir / "trajectory_overlay.png"
            self.assertTrue(overlay.is_file())
            img = cv2.imdecode(np.fromfile(str(overlay), dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(img)
            base = cv2.imdecode(
                np.fromfile(str(ROOT / "maps" / "emo_novice" / "f1_master.png"), dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertEqual(img.shape, base.shape)
            self.assertEqual(img.shape[2], 3)
            self.assertFalse(np.array_equal(img, base), "轨迹叠加图必须画出实测轨迹")

            json_path = pathlib.Path(folder) / f"{nv.REPORT_STEM}.json"
            md_path = pathlib.Path(folder) / f"{nv.REPORT_STEM}.md"
            for path in (json_path, md_path):
                raw = path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{path.name} 不得有 BOM")
                self.assertNotIn(b"\r\n", raw, f"{path.name} 必须 LF")
                raw.decode("utf-8")

    def test_mid_run_map_close_and_135_rotation_recovers_within_two_steps(self):
        sim = _make_sim(theta_deg=15.0, seed=11)
        cap = _BridgeCapture(map_open=False, view="myloc")
        injected = {"done": False}

        def disturb_mid_run(inp_obj, moved):
            if not injected["done"] and inp_obj.applied_moves >= 10:
                injected["done"] = True
                cap.map_open = False
                sim.rotate_deg(135.0)

        inp = _BridgeInput(cap, sim, on_apply=disturb_mid_run)
        with tempfile.TemporaryDirectory() as folder:
            res = nv.run_nav_verify(
                _make_args(
                    phase="run", arm=True,
                    targets="wood_1,wood_2,mixed_1,mixed_2",
                    out_dir=pathlib.Path(folder) / "frames",
                    report_dir=pathlib.Path(folder),
                ),
                capture_factory=lambda **kw: cap,
                input_factory=lambda c: inp,
                sleep_fn=lambda s: None,
                foreground_fn=lambda: cap.hwnd,
                abort_key_fn=lambda: False,
                uipi_fn=lambda hwnd: {"uipi_risk": False},
                map_reader=_BridgeReader(cap),
                aligner=_BridgeAligner(cap, sim),
            )
        self.assertTrue(injected["done"])
        self.assertEqual(res["verdict"], "READY_FOR_REVIEW", msg=res.get("reason"))
        self.assertTrue(all(leg["ok"] for leg in res["legs"]))
        self.assertEqual(sim.wall_penetrations, 0)
        _assert_fullview_immediately_parks_cursor(self, inp.events)

        nav_steps = [s for s in res["steps"] if s.get("action") == "nav_step"]
        reopen_indices = [i for i, s in enumerate(nav_steps) if s.get("reopened")]
        self.assertEqual(len(reopen_indices), 1)
        idx = reopen_indices[0]
        # 重开地图后触发即时重标定，第 1~2 步内应切回 moving（或已到达）
        window = nav_steps[idx:idx + 3]
        self.assertTrue(
            any(step.get("status") in ("moving", "arrived") for step in window),
            f"重开+135°旋转后未能 2 步内恢复推进: {window}",
        )

    def test_redlines_config_unchanged_and_no_state_machine_imports(self):
        cfg_before = (ROOT / "config.py").read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            nv.run_nav_verify(_make_args(
                phase="dry-run",
                out_dir=pathlib.Path(folder) / "frames",
                report_dir=pathlib.Path(folder),
            ))
        self.assertEqual((ROOT / "config.py").read_bytes(), cfg_before)
        self.assertIs(config.GLOBAL_ROUTE.get("enabled"), False)
        self.assertIs(config.PC_MOTION.get("turn_ready"), True)
        src = (ROOT / "tools" / "pc_nav_verify.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                imported.append(mod)
                for alias in node.names:
                    imported.append(f"{mod}.{alias.name}" if mod else alias.name)
        for mod_name in imported:
            for forbidden in ("tasks.states", "entry_node", "indoor_route"):
                self.assertNotIn(forbidden, mod_name)


if __name__ == "__main__":
    unittest.main()
