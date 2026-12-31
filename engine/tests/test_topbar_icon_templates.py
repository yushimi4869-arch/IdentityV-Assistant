from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from core.models import Point  # noqa: E402
from tasks.login_routine import (  # noqa: E402
    HOME_LABELS,
    LoginRoutineRunner,
    SEASON_LABELS,
    _find_topbar_icon,
    _load_battle_template,
)
from vision.ui_text import build_snapshot  # noqa: E402


def _make_shifted_canvas(template_name: str, cx: int, cy: int, *, bg: int = 40) -> np.ndarray:
    tpl = _load_battle_template(template_name)
    assert tpl is not None, f"missing template {template_name}"
    canvas = np.full((1080, 1920, 3), bg, dtype=np.uint8)
    th, tw = tpl.shape[:2]
    x1 = cx - tw // 2
    y1 = cy - th // 2
    canvas[y1:y1 + th, x1:x1 + tw] = tpl
    return canvas


def test_all_four_topbar_templates_match_when_shifted_and_recolored_bg() -> None:
    cases = (
        ("topbar_clue_board_icon.png", 960, 72),
        ("topbar_reasoning_icon.png", 900, 68),
        ("topbar_store_icon.png", 1180, 72),
        ("topbar_guild_icon.png", 1320, 70),
        ("topbar_social_icon.png", 1590, 74),
    )
    for name, cx, cy in cases:
        canvas = _make_shifted_canvas(name, cx, cy, bg=210)
        frame = SimpleNamespace(image=canvas)
        pt = _find_topbar_icon(frame, name)
        assert pt is not None, f"{name} failed to match on shifted canvas"
        assert abs(pt.x - cx) <= 2 and abs(pt.y - cy) <= 2, (name, pt, (cx, cy))


def test_open_season_page_clicks_shifted_reasoning_template_before_fixed_points() -> None:
    canvas = _make_shifted_canvas("topbar_clue_board_icon.png", 860, 78, bg=32)
    home_frame = SimpleNamespace(image=canvas, text=build_snapshot([]))
    home_frame.text = SimpleNamespace(has=lambda *labels, **kw: any(l in HOME_LABELS for l in labels))
    season_frame = SimpleNamespace(
        image=None,
        text=SimpleNamespace(has=lambda *labels, **kw: any(l in SEASON_LABELS for l in labels)),
    )
    clicks: list[tuple[str, Point]] = []

    class _FakeUi:
        async def read(self):
            return home_frame

        async def click_text(self, label: str, *, action: str):
            return False

        async def click_reference(self, pt: Point, action: str):
            clicks.append((action, pt))
            return True

        async def wait_for(self, *labels: str, timeout: float = 5):
            if clicks and clicks[-1][0] == "open_battle_stats_icon_tpl":
                return season_frame
            return None

    runner = object.__new__(LoginRoutineRunner)
    runner.ui = _FakeUi()
    runner._is_mail_overlay = lambda _text: False
    runner._return_home = lambda: asyncio.sleep(0)

    loaded = asyncio.run(runner._open_season_page("open_battle_stats"))
    assert loaded is season_frame
    assert len(clicks) == 1
    assert clicks[0][0] == "open_battle_stats_icon_tpl"
    assert abs(clicks[0][1].x - 860) <= 2
    assert abs(clicks[0][1].y - 78) <= 2
    # Also ensure non-top icons below the band are ignored.
    low_canvas = _make_shifted_canvas("topbar_reasoning_icon.png", 860, 500, bg=32)
    assert _find_topbar_icon(SimpleNamespace(image=low_canvas), "topbar_reasoning_icon.png") is None
