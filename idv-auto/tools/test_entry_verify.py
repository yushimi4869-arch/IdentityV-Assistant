"""首入独立确认的离线回归；不连接模拟器，也不创建输入对象。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.entry_verify import EntryVerifier
from core.hud import MapReader, MapPanelReader


def image(rel):
    frame = cv2.imdecode(np.fromfile(str(ROOT / rel), dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise AssertionError("实拍样本不可解码：" + rel)
    return frame


class ForbiddenInput:
    def __getattr__(self, name):
        raise AssertionError("纯观察模块碰到了输入/移动：" + name)


class Context:
    def __init__(self, frames=(), complete=True):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.frames = list(frames)
        self.grabs = 0
        self.cap = SimpleNamespace(quarantined=False)
        self.entry_node_interaction_complete = complete
        self.entry_node_done = False
        self.entry_node_result = {"status": "interaction_complete"}
        self.inp = ForbiddenInput()
        self.motion = ForbiddenInput()
        self.map_found = True
        self.player = {"center": (1000, 500)}
        # ★ 2026-10-01：`MapReader.read()` 新增 `view` 字段，`EntryVerifier` 用它做
        #   "全览视图不能确认进楼"的显式门（原来靠"全览读不到 player"这个错误前提）。
        #   桩默认给 `myloc` = "视图正常"，保持本文件原有断言的意图不变；
        #   全览那一支由 `test_overview_view_cannot_confirm_entry_even_with_player` 覆盖。
        self.view = "myloc"
        self.nav_found = True
        self.closed = False
        self.error = None
        self.quarantine_after_grab = False

    def grab(self):
        self.grabs += 1
        if self.error is not None:
            raise self.error
        self.frame = self.frames.pop(0) if self.frames else self.frame.copy()
        if hasattr(self, "frame_seq"):
            self.frame_seq += 1
        if self.quarantine_after_grab:
            self.cap.quarantined = True
        return self.frame


class Maps:
    def __init__(self, ctx):
        self.ctx = ctx
        self.frames = []
        self.error = None

    def read(self, frame):
        self.frames.append(frame)
        if self.error:
            raise self.error
        return dict(found=self.ctx.map_found, score=1.0, player=self.ctx.player,
                    view=self.ctx.view)

    def is_open(self, frame):
        return self.ctx.closed if self.ctx.closed is None else not self.ctx.closed


class Panel:
    def __init__(self, ctx):
        self.ctx = ctx
        self.frames = []

    def read(self, frame):
        self.frames.append(frame)
        return dict(found=self.ctx.nav_found, score=1.0 if self.ctx.nav_found else 0.16)


def verifier(ctx):
    maps, panel = Maps(ctx), Panel(ctx)
    verify = EntryVerifier(maps, panel)
    verify.begin(ctx)
    return verify, maps, panel


class EntryVerifyTests(unittest.TestCase):
    def test_door_hard_gate_has_no_capture_or_reader_calls(self):
        ctx = Context(complete=False)
        verify, maps, panel = verifier(ctx)
        for _ in range(3):
            result = verify.tick(ctx)
            self.assertEqual(result["status"], "unknown")
            self.assertFalse(result["entered"])
        self.assertEqual(ctx.grabs, 0)
        self.assertEqual(maps.frames, [])
        self.assertEqual(panel.frames, [])

    def test_truthy_string_does_not_satisfy_door_gate(self):
        ctx = Context(complete="True")
        verify, _, _ = verifier(ctx)
        self.assertEqual(verify.tick(ctx)["status"], "unknown")
        self.assertEqual(ctx.grabs, 0)

    def test_begin_cache_and_reused_frame_never_count(self):
        ctx = Context()
        ctx.frames = [ctx.frame, ctx.frame]
        verify, maps, panel = verifier(ctx)
        self.assertEqual(verify.tick(ctx)["positive_count"], 0)
        self.assertEqual(verify.tick(ctx)["positive_count"], 0)
        self.assertEqual(maps.frames, [])
        self.assertEqual(panel.frames, [])

    def test_same_pixels_new_captures_two_votes_then_fresh_close(self):
        ctx = Context()
        verify, maps, panel = verifier(ctx)
        first = verify.tick(ctx)
        self.assertEqual(first["positive_count"], 1)
        second = verify.tick(ctx)
        self.assertEqual(second["status"], "await_close")
        self.assertFalse(second["entered"])
        self.assertFalse(second["map_closed"])
        self.assertFalse(ctx.entry_node_done)
        self.assertEqual(ctx.entry_node_result, {"status": "interaction_complete"})
        self.assertIs(maps.frames[0], panel.frames[0])
        self.assertIs(maps.frames[1], panel.frames[1])
        self.assertIsNot(maps.frames[0], maps.frames[1])
        self.assertTrue(np.array_equal(maps.frames[0], maps.frames[1]))
        self.assertEqual(verify.tick(ctx)["status"], "await_close")
        ctx.map_found, ctx.closed = False, True
        final = verify.tick(ctx)
        self.assertEqual(final["status"], "complete")
        self.assertTrue(final["entered"])
        self.assertTrue(final["map_closed"])
        self.assertFalse(ctx.entry_node_done)  # 完成记忆由状态机接线处承接。
        grabs = ctx.grabs
        self.assertEqual(verify.tick(ctx)["status"], "complete")
        self.assertEqual(ctx.grabs, grabs)

    def test_reused_first_positive_cannot_become_second(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        self.assertEqual(verify.tick(ctx)["positive_count"], 1)
        first = ctx.frame
        ctx.frames = [first]
        self.assertEqual(verify.tick(ctx)["positive_count"], 1)
        self.assertNotEqual(verify.result["status"], "await_close")

    def test_replayed_older_alive_frame_cannot_count(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        old = ctx.frame
        ctx.nav_found = False
        verify.tick(ctx)
        ctx.nav_found = True
        ctx.frames = [old]
        self.assertEqual(verify.tick(ctx)["positive_count"], 0)

    def test_cached_close_state_cannot_complete(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        verify.tick(ctx)
        ctx.frames = [ctx.frame]
        ctx.map_found, ctx.closed = False, True
        result = verify.tick(ctx)
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["entered"])
        self.assertEqual(result["phase"], "await_close")

    def test_single_positive_followed_by_close_does_not_complete(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        ctx.map_found, ctx.closed = False, True
        result = verify.tick(ctx)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["positive_count"], 0)
        self.assertFalse(result["entered"])

    def test_each_missing_signal_resets_consecutive_votes(self):
        for missing in ("map", "player", "nav"):
            with self.subTest(missing=missing):
                ctx = Context()
                verify, _, _ = verifier(ctx)
                verify.tick(ctx)
                ctx.map_found = missing != "map"
                ctx.player = None if missing == "player" else {"center": (1000, 500)}
                ctx.nav_found = missing != "nav"
                result = verify.tick(ctx)
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["positive_count"], 0)
                ctx.map_found, ctx.player, ctx.nav_found = True, {"center": (1000, 500)}, True
                self.assertEqual(verify.tick(ctx)["positive_count"], 1)

    def test_await_close_loses_player_resets_evidence(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        verify.tick(ctx)
        ctx.player = None
        result = verify.tick(ctx)
        self.assertEqual(result["phase"], "observe_map")
        self.assertEqual(result["positive_count"], 0)

    def test_close_unknown_never_complete(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        verify.tick(ctx)
        ctx.map_found, ctx.closed = False, None
        result = verify.tick(ctx)
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["entered"])

    def test_door_revoked_after_votes_denies_close_and_requires_begin(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        verify.tick(ctx)
        ctx.entry_node_interaction_complete = False
        ctx.map_found, ctx.closed = False, True
        grabs = ctx.grabs
        self.assertEqual(verify.tick(ctx)["status"], "unknown")
        self.assertEqual(ctx.grabs, grabs)
        ctx.entry_node_interaction_complete = True
        self.assertEqual(verify.tick(ctx)["status"], "unknown")
        self.assertEqual(ctx.grabs, grabs)

    def test_frame_seq_duplicate_or_backwards_is_rejected(self):
        for seq in (1, 0, None):
            with self.subTest(seq=seq):
                ctx = Context()
                ctx.frame_seq = 0
                verify, maps, _ = verifier(ctx)
                self.assertEqual(verify.tick(ctx)["positive_count"], 1)
                def nonadvancing_grab():
                    ctx.frame = ctx.frame.copy()
                    ctx.frame_seq = seq
                    return ctx.frame
                ctx.grab = nonadvancing_grab
                self.assertEqual(verify.tick(ctx)["positive_count"], 1)
                self.assertEqual(len(maps.frames), 1)

    def test_new_frame_seq_allows_identical_pixels(self):
        ctx = Context()
        ctx.frame_seq = 8
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        result = verify.tick(ctx)
        self.assertEqual(result["status"], "await_close")
        self.assertEqual(result["frame_seq"], 10)

    def test_capture_failure_is_terminal_without_inputs(self):
        ctx = Context()
        verify, maps, _ = verifier(ctx)
        ctx.error = RuntimeError("模拟抓帧失败")
        self.assertEqual(verify.tick(ctx)["status"], "failed")
        self.assertEqual(verify.tick(ctx)["status"], "failed")
        self.assertEqual(ctx.grabs, 1)
        self.assertEqual(maps.frames, [])

    def test_quarantine_pre_and_post_grab(self):
        ctx = Context()
        verify, maps, _ = verifier(ctx)
        ctx.cap.quarantined = True
        self.assertEqual(verify.tick(ctx)["status"], "failed")
        self.assertEqual(ctx.grabs, 0)
        self.assertEqual(maps.frames, [])
        ctx = Context()
        verify, maps, _ = verifier(ctx)
        ctx.quarantine_after_grab = True
        self.assertEqual(verify.tick(ctx)["status"], "failed")
        self.assertEqual(ctx.grabs, 1)
        self.assertEqual(maps.frames, [])

    def test_bad_or_empty_capture_and_reader_exception_keep_unknown(self):
        for bad in (None, np.zeros((720, 1280, 3), np.uint8),
                    np.zeros((1080, 1920, 3), np.float32)):
            with self.subTest(frame=type(bad).__name__):
                ctx = Context([bad])
                verify, maps, _ = verifier(ctx)
                self.assertEqual(verify.tick(ctx)["status"], "unknown")
                self.assertEqual(maps.frames, [])
        ctx = Context()
        verify, maps, _ = verifier(ctx)
        maps.error = RuntimeError("模拟视觉异常")
        result = verify.tick(ctx)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["positive_count"], 0)

    def test_grab_return_mismatch_rejected(self):
        ctx = Context()
        verify, maps, _ = verifier(ctx)
        def bad_grab():
            ctx.frame = ctx.frame.copy()
            return ctx.frame.copy()
        ctx.grab = bad_grab
        self.assertEqual(verify.tick(ctx)["positive_count"], 0)
        self.assertEqual(maps.frames, [])

    def test_interrupt_propagates_without_cleanup_input(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        ctx.error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            verify.tick(ctx)
        self.assertEqual(verify.result["status"], "failed")

    def test_other_context_and_rebegin_clear_evidence(self):
        ctx = Context()
        verify, _, _ = verifier(ctx)
        verify.tick(ctx)
        other = Context()
        self.assertEqual(verify.tick(other)["status"], "unknown")
        self.assertEqual(other.grabs, 0)
        self.assertEqual(verify.begin(ctx)["positive_count"], 0)
        self.assertEqual(verify.tick(ctx)["positive_count"], 1)

    def test_stop_and_single_frame_configuration_rejected(self):
        with self.assertRaises(ValueError):
            EntryVerifier(required_frames=1)
        ctx = Context()
        verify = EntryVerifier(Maps(ctx), Panel(ctx), stop_check=lambda: True)
        verify.begin(ctx)
        self.assertEqual(verify.tick(ctx)["status"], "failed")
        self.assertEqual(ctx.grabs, 0)


class RealSampleTests(unittest.TestCase):
    def test_outdoor_nav_negative_and_indoor_positive_scores(self):
        maps, panel = MapReader(), MapPanelReader()
        outside = ["logs/wasd_map_gt/" + filename for filename in
                   ("01_prep_no_player.png", "02_after_walk_player.png", "03_cal_w.png",
                    "04_cal_s.png", "05_cal_a.png", "06_cal_d.png")]
        outside += ["logs/nav_probe/node_poc_end.png", "pngshots/map_f9/map_other_room.png"]
        for rel in outside:
            with self.subTest(outside=rel):
                frame = image(rel)
                self.assertTrue(maps.read(frame)["found"])
                nav = panel.read(frame)
                self.assertFalse(nav["found"])
                self.assertLess(nav["score"], 0.20)
        for rel in ("pngshots/map_f9/map_room_chests.png", "logs/evac_probe/map_00.png"):
            with self.subTest(inside=rel):
                ctx = Context([image(rel), image(rel), image("logs/evac_probe/map_01.png")])
                verify = EntryVerifier(maps, panel)
                verify.begin(ctx)
                self.assertEqual(verify.tick(ctx)["positive_count"], 1)
                second = verify.tick(ctx)
                self.assertEqual(second["status"], "await_close")
                self.assertGreater(second["nav_score"], 0.99)
                self.assertEqual(verify.tick(ctx)["status"], "complete")

    def test_indoor_overview_with_panel_and_no_anchor_confirms_entry(self):
        """★ b57：室内全览 + 玩家金盘 + 室内独有「导航至出口」+ 无室外锚 = 进楼阳性。

        b56 真机 20:02 实证：门开后迈进 1.4s 人已进屋，开图默认停在全览
        （`pngshots/map_f9/map_overview.png` 即同形态：view=fullview、金盘 area=101、
        出口按钮命中、室外锚不命中）；旧判据只认 myloc ⇒ 连续 unknown 超时。
        """
        frame = image("pngshots/map_f9/map_overview.png")
        ctx = Context([frame.copy(), frame.copy(),
                       image("logs/evac_probe/map_01.png")])
        verify = EntryVerifier()
        verify.begin(ctx)
        first = verify.tick(ctx)
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(first["view"], "fullview")
        self.assertTrue(first["fullview_accepted"])
        self.assertEqual(first["positive_count"], 1)
        second = verify.tick(ctx)
        self.assertEqual(second["status"], "await_close")
        self.assertTrue(second["fullview_accepted"])
        final = verify.tick(ctx)
        self.assertEqual(final["status"], "complete")
        self.assertTrue(final["entered"])

    def test_fullview_without_panel_or_with_outdoor_anchor_stays_unknown(self):
        """★ b57 边界：全览若没有「导航至出口」或仍认出室外锚 → 绝不确认进楼。"""
        frame = image("pngshots/map_f9/map_overview.png")

        class Landmark:
            def __init__(self, found):
                self.found = found

            def read(self, frame, data=None, pin=None):
                return {"found": self.found, "score": 0.93 if self.found else 0.10}

        for nav_found, anchor_found, rel in (
                (False, False, "全览无出口按钮"),
                (True, True, "全览仍有室外锚")):
            with self.subTest(case=rel):
                ctx = Context()
                ctx.frames = [frame.copy()]
                ctx.nav_found = nav_found
                verify = EntryVerifier(panel_reader=Panel(ctx),
                                       accept_fullview=True,
                                       landmark_reader=Landmark(anchor_found))
                verify.begin(ctx)
                result = verify.tick(ctx)
                self.assertEqual(result["status"], "unknown")
                self.assertFalse(result["fullview_accepted"])
                self.assertEqual(result["positive_count"], 0)
                self.assertFalse(result["entered"])

    def test_overview_rejected_when_fullview_switch_off(self):
        """D006：`verify_accept_fullview=False` ⇒ 退回 b56 只认 myloc 的旧行为。"""
        frame = image("pngshots/map_f9/map_overview.png")
        ctx = Context()
        ctx.frames = [frame.copy(), frame.copy()]
        verify = EntryVerifier(accept_fullview=False)
        verify.begin(ctx)
        for _ in range(2):
            result = verify.tick(ctx)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["positive_count"], 0)
            self.assertFalse(result["entered"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
