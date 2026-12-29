"""Offline unit tests for Nightingale (Y key) emergency submit."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import nightingale as ng


class _FakeInput:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def key_tap(self, key: str) -> None:
        self.calls.append(("key", key))

    def tap(self, x: int, y: int, hold_ms: int = 70, human: bool = False) -> None:
        self.calls.append(("tap", x, y))


def _frame_with_icon(tpl: np.ndarray) -> np.ndarray:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    bgr = cv2.cvtColor(tpl, cv2.COLOR_GRAY2BGR)
    h, w = bgr.shape[:2]
    img[469:469 + h, 92:92 + w] = bgr
    return img


class NightingaleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tpl = ng.load_nightingale_template()
        self.assertIsNotNone(self.tpl, "templates/nightingale_y_pc.png must exist")

    def test_icon_detection_present_and_absent(self) -> None:
        ok, sc = ng.has_nightingale_icon(_frame_with_icon(self.tpl), template=self.tpl)
        self.assertTrue(ok)
        self.assertGreater(sc, 0.99)
        ok2, sc2 = ng.has_nightingale_icon(np.zeros((1080, 1920, 3), dtype=np.uint8), template=self.tpl)
        self.assertFalse(ok2)
        self.assertLess(sc2, 0.78)

    def test_no_icon_never_presses_y(self) -> None:
        inp = _FakeInput()
        ctx = SimpleNamespace(frame=np.zeros((1080, 1920, 3), dtype=np.uint8), inp=inp, grab=lambda: None)
        res = ng.try_nightingale_emergency_submit(
            ctx, lambda _c, _l, _g, fn, *a, **kw: fn(*a, **kw),
            read_ocr_fn=lambda _f: [], sleep_fn=lambda _s: None, template=self.tpl,
        )
        self.assertEqual(res["status"], "no_icon")
        self.assertEqual(inp.calls, [])

    def test_empty_toast_returns_empty_without_clicking(self) -> None:
        inp = _FakeInput()
        icon_frame = _frame_with_icon(self.tpl)
        ctx = SimpleNamespace(frame=icon_frame, inp=inp, grab=lambda: None)
        res = ng.try_nightingale_emergency_submit(
            ctx, lambda _c, _l, _g, fn, *a, **kw: fn(*a, **kw),
            read_ocr_fn=lambda _f: [{"text": "当前无可提交辞章"}],
            sleep_fn=lambda _s: None, template=self.tpl,
        )
        self.assertEqual(res["status"], "empty")
        self.assertEqual(inp.calls, [("key", "y")])

    def test_modal_selects_first_slot_confirms_and_verifies(self) -> None:
        inp = _FakeInput()
        icon_frame = _frame_with_icon(self.tpl)
        gone_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frames = [icon_frame, gone_frame]
        ocr_seq = [
            [{"text": "提交辞章"}, {"text": "选择一件辞章运送到仓库"}, {"text": "8000"}, {"text": "确认", "box": [[932, 750], [1004, 750], [1004, 790], [932, 790]]}],
            [{"text": "提交成功"}],
        ]
        ctx = SimpleNamespace(frame=icon_frame, inp=inp)

        def grab() -> None:
            ctx.frame = frames.pop(0) if frames else gone_frame

        ctx.grab = grab
        res = ng.try_nightingale_emergency_submit(
            ctx, lambda _c, _l, _g, fn, *a, **kw: fn(*a, **kw),
            read_ocr_fn=lambda _f: ocr_seq.pop(0) if ocr_seq else [],
            sleep_fn=lambda _s: None, template=self.tpl,
        )
        self.assertEqual(res["status"], "submitted")
        self.assertEqual(res["verified"], "toast")
        self.assertEqual(inp.calls, [
            ("key", "y"),
            ("tap", 815, 445),
            ("tap", 968, 770),
        ])

    def test_real_uploaded_samples_if_present(self) -> None:
        sample_dir = r"C:\Users\user\.gemini\antigravity\brain\c4beecde-17c1-4ca2-adc7-922ab3f4c218\.user_uploaded"
        if not os.path.isdir(sample_dir):
            return
        for fn, expect in [
            ("media_1798554286717_9e33cb92.jpg", True),
            ("media_1798554297590_fe221952.jpg", True),
            ("media_1798554380941_15caf898.jpg", True),
            ("media_1798554399525_70d91eb1.jpg", False),
            ("media_1798554407853_433e0e89.jpg", False),
        ]:
            path = os.path.join(sample_dir, fn)
            if not os.path.isfile(path):
                continue
            raw = np.fromfile(path, dtype=np.uint8)
            img = cv2.imdecode(raw, cv2.IMREAD_COLOR)[45:1125, 2:1922]
            ok, sc = ng.has_nightingale_icon(img, template=self.tpl)
            self.assertEqual(ok, expect, f"{fn} score={sc:.4f}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
