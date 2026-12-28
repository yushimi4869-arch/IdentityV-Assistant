"""Unit tests for parse_weekly_cap and JournalWeeklyCapChecker."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import numpy as np
import pytest

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from core.models import Point, Rect
from tasks.journal_weekly_cap import (
    JournalWeeklyCapChecker,
    find_reasoning_path_point,
    parse_weekly_cap,
)
from tasks.ui_automation import TaskCancelled, UiFrame
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot


def _ocr(text: str, fx: float, fy: float, fw: float = 0.06, fh: float = 0.03, conf: float = 0.95) -> OcrResult:
    return OcrResult(
        text=text,
        confidence=conf,
        bbox=Rect(round(fx * 1920), round(fy * 1080), round(fw * 1920), round(fh * 1080)),
    )


class _DummyWindow:
    client_rect = Rect(0, 0, 1920, 1080)


def _frame(items: list[OcrResult]) -> UiFrame:
    return UiFrame(image=np.zeros((1080, 1920, 3), dtype=np.uint8), window=_DummyWindow(), text=build_snapshot(items))


class _FakeUi:
    def __init__(self, frames: list[UiFrame | None], *, ocr_click_ok: bool = True, point_click_ok: bool = True) -> None:
        self.frames = list(frames)
        self.ocr_click_ok = ocr_click_ok
        self.point_click_ok = point_click_ok
        self.clicks: list[tuple[str, str, tuple[int, int] | str]] = []
        self.presses: list[str] = []

    async def read(self) -> UiFrame | None:
        if not self.frames:
            return None
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    async def sleep(self, _seconds: float) -> None:
        return None

    async def click_text(self, *labels: str, action: str = "", rect=None) -> bool:
        self.clicks.append(("text", action, labels[0] if labels else ""))
        return self.ocr_click_ok

    async def click_reference(self, point: Point, action: str) -> bool:
        self.clicks.append(("point", action, (round(point.x), round(point.y))))
        return self.point_click_ok

    async def press(self, key: str, action: str) -> bool:
        self.presses.append(f"{action}:{key}")
        return True


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        ([_ocr("本周上限 1438/42000", 0.30, 0.06, fw=0.14)], (1438, 42000)),
        ([_ocr("本周上限", 0.25, 0.06), _ocr("1438/42000", 0.36, 0.06)], (1438, 42000)),
        (
            [_ocr("本周上限", 0.24, 0.06), _ocr("1438", 0.32, 0.06), _ocr("/", 0.36, 0.06), _ocr("42000", 0.40, 0.06)],
            (1438, 42000),
        ),
        ([_ocr("本周上限", 0.25, 0.06), _ocr("42,000／42,000", 0.37, 0.06)], (42000, 42000)),
        ([_ocr("上限", 0.28, 0.06), _ocr("12000/42000", 0.38, 0.06)], (12000, 42000)),
        ([_ocr("586/1000", 0.32, 0.90), _ocr("14418", 0.72, 0.05)], None),
        (
            [_ocr("本周上限", 0.25, 0.06), _ocr("1438/42000", 0.36, 0.06), _ocr("586/1000", 0.32, 0.92), _ocr("14418", 0.72, 0.05)],
            (1438, 42000),
        ),
        ([_ocr("1438/42000", 0.32, 0.06)], None),
        ([_ocr("本周上限", 0.25, 0.06), _ocr("12/500", 0.36, 0.06)], None),
        ([_ocr("本周上限", 0.25, 0.06), _ocr("99999/42000", 0.36, 0.06)], None),
    ],
)
def test_parse_weekly_cap_formats_and_exclusions(items: list[OcrResult], expected: tuple[int, int] | None) -> None:
    assert parse_weekly_cap(items, 1920, 1080) == expected


def test_not_in_lobby_does_not_click(tmp_path: Path) -> None:
    ui = _FakeUi([_frame([_ocr("设置", 0.5, 0.5)])])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "not_in_lobby"
    assert ui.clicks == []


def test_find_reasoning_path_point_merged_and_exact() -> None:
    # Exact box hits center
    exact = find_reasoning_path_point([_ocr("推理之径", 0.45, 0.10, fw=0.06, fh=0.03)], 1920, 1080)
    assert exact == Point(round(0.48 * 1920), round(0.115 * 1080))
    # Merged '推理之径商城' hits sub-span center (2/6 of width), not box center (0.4975)
    merged_item = OcrResult(
        text="推理之径商城",
        confidence=1.0,
        bbox=Rect(round(0.446 * 1920), round(0.120 * 1080), round(0.103 * 1920), round(0.027 * 1080)),
    )
    pt = find_reasoning_path_point([merged_item], 1920, 1080)
    expected_x = round(merged_item.bbox.left + merged_item.bbox.width * (2.0 / 6.0))
    expected_y = round(merged_item.bbox.top + merged_item.bbox.height / 2.0)
    assert pt == Point(expected_x, expected_y)
    assert pt.x < round(merged_item.bbox.left + merged_item.bbox.width / 2.0)
    # Below top bar is ignored
    assert find_reasoning_path_point([_ocr("推理之径", 0.45, 0.50, fw=0.06, fh=0.03)], 1920, 1080) is None


def test_reached_weekly_cap_uses_merged_reasoning_path_span(tmp_path: Path) -> None:
    merged = OcrResult(
        text="推理之径商城",
        confidence=1.0,
        bbox=Rect(round(0.446 * 1920), round(0.120 * 1080), round(0.103 * 1920), round(0.027 * 1080)),
    )
    expected_x = round(merged.bbox.left + merged.bbox.width * (2.0 / 6.0))
    expected_y = round(merged.bbox.top + merged.bbox.height / 2.0)
    lobby = _frame([_ocr("开始推演", 0.84, 0.91), merged])
    page = _frame([_ocr("本周上限", 0.25, 0.06), _ocr("42000/42000", 0.36, 0.06)])
    ui = _FakeUi([lobby, page, page, lobby])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "reached"
    assert res.current == 42000
    assert res.limit == 42000
    assert ("point", "weekly_cap_open_ocr_span", (expected_x, expected_y)) in ui.clicks
    assert any(a.startswith("weekly_cap_back_") for _, a, _ in ui.clicks)


def test_missing_ocr_label_falls_back_to_fixed_point(tmp_path: Path) -> None:
    lobby = _frame([_ocr("开始推演", 0.84, 0.91)])
    page = _frame([_ocr("本周上限", 0.25, 0.06), _ocr("1438/42000", 0.36, 0.06)])
    ui = _FakeUi([lobby, page, page, lobby])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "ok"
    assert (res.current, res.limit) == (1438, 42000)
    assert ("point", "weekly_cap_open_pt_1", (1122, 50)) in ui.clicks


def test_season_page_bails_out_without_looping_fallbacks(tmp_path: Path) -> None:
    lobby = _frame([_ocr("开始推演", 0.84, 0.91), _ocr("推理之径商城", 0.446, 0.120, fw=0.103, fh=0.027)])
    season = _frame([_ocr("剧情奖励", 0.08, 0.40), _ocr("对战统计", 0.08, 0.60), _ocr("登录分享", 0.08, 0.80)])
    ui = _FakeUi([lobby, season, season, lobby])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "unavailable"
    assert not any(a.startswith("weekly_cap_open_pt_") for _, a, _ in ui.clicks)
    assert any(a.startswith("weekly_cap_back_") for _, a, _ in ui.clicks)


def test_fade_in_retry_reads_counter_on_third_frame(tmp_path: Path) -> None:
    lobby = _frame([_ocr("开始推演", 0.84, 0.91)])
    blank = _frame([_ocr("本周上限", 0.25, 0.06)])
    loaded = _frame([_ocr("本周上限", 0.25, 0.06), _ocr("21000/42000", 0.36, 0.06)])
    ui = _FakeUi([lobby, blank, blank, loaded, loaded, lobby])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "ok"
    assert (res.current, res.limit) == (21000, 42000)


def test_missing_counter_returns_unavailable_and_returns_lobby(tmp_path: Path) -> None:
    lobby = _frame([_ocr("开始推演", 0.84, 0.91)])
    blank = _frame([_ocr("本周上限", 0.25, 0.06)])
    ui = _FakeUi([lobby, blank, blank, blank, blank, lobby])
    checker = JournalWeeklyCapChecker(ui, template_dir=tmp_path / "missing")
    res = asyncio.run(checker.check())
    assert res.status == "unavailable"
    assert any(a.startswith("weekly_cap_back_") for _, a, _ in ui.clicks)


def test_missing_template_graceful_and_reraises_cancel(tmp_path: Path) -> None:
    class _CancelUi(_FakeUi):
        def __init__(self, exc: BaseException) -> None:
            super().__init__([])
            self._exc = exc

        async def read(self) -> UiFrame | None:
            raise self._exc

    for exc_cls in (TaskCancelled, asyncio.CancelledError):
        checker = JournalWeeklyCapChecker(_CancelUi(exc_cls()), template_dir=tmp_path / "none")
        with pytest.raises(exc_cls):
            asyncio.run(checker.check())
