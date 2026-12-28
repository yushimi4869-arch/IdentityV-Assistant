"""Unit tests for JournalPresetRunner."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from core.models import Point, Rect
from tasks.journal_preset import JournalPresetRunner
from tasks.ui_automation import TaskCancelled, UiFrame
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot


def _ocr(text: str, fx: float, fy: float, fw: float = 0.06, fh: float = 0.04, conf: float = 0.95) -> OcrResult:
    return OcrResult(
        text=text,
        confidence=conf,
        bbox=Rect(round(fx * 1920), round(fy * 1080), round(fw * 1920), round(fh * 1080)),
    )


class _DummyWindow:
    client_rect = Rect(0, 0, 1920, 1080)


def _frame(items: list[OcrResult], *, with_image: bool = True) -> UiFrame:
    image = np.zeros((1080, 1920, 3), dtype=np.uint8) if with_image else None
    return UiFrame(image=image, window=_DummyWindow(), text=build_snapshot(items))


def _lobby(map_text: str = "厄运之女", diff_text: str = "新手", role_text: str = "信使", extra: list[OcrResult] | None = None) -> UiFrame:
    items = [
        _ocr("开始推演", 0.84, 0.91),
        _ocr(map_text, 0.77, 0.79),
        _ocr(diff_text, 0.92, 0.79),
        _ocr(role_text, 0.39, 0.93),
    ]
    if extra:
        items.extend(extra)
    return _frame(items)


class _FakeUi:
    def __init__(self, frames: list[UiFrame | None], *, raise_on_read: Exception | None = None) -> None:
        self.frames = list(frames)
        self.raise_on_read = raise_on_read
        self.clicks: list[tuple[str, str, tuple[int, int] | str]] = []
        self.logs: list[tuple[str, str]] = []
        self.sleeps: list[float] = []

    async def read(self) -> UiFrame | None:
        if self.raise_on_read is not None:
            raise self.raise_on_read
        if not self.frames:
            return None
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    async def click_match(self, match, frame, action: str) -> bool:
        self.clicks.append(("match", action, f"{match.result.text}@{match.result.bbox.left},{match.result.bbox.top}"))
        return True

    async def click_reference(self, point: Point, action: str) -> bool:
        self.clicks.append(("point", action, (round(point.x), round(point.y))))
        return True

    async def drag_reference(self, start: Point, end: Point, action: str) -> bool:
        self.clicks.append(("drag", action, (round(start.x), round(start.y), round(end.x), round(end.y))))
        return True

    async def log(self, level: str, message: str) -> None:
        self.logs.append((level, message))


def test_disabled_returns_disabled_with_no_clicks(tmp_path: Path) -> None:
    ui = _FakeUi([_lobby("磷光症", "困难", "智者")])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger",
        enabled=False, diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "disabled"
    assert ui.clicks == []


def test_not_in_lobby_returns_without_clicking(tmp_path: Path) -> None:
    ui = _FakeUi([_frame([_ocr("设置", 0.5, 0.5)])])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "not_in_lobby"
    assert ui.clicks == []


def test_fast_path_ignores_overhead_role_tag(tmp_path: Path) -> None:
    overhead = [_ocr("智者", 0.42, 0.17), _ocr("主角", 0.46, 0.16)]
    ui = _FakeUi([_lobby("厄运之女", "新手", "信使", extra=overhead)])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "ok"
    assert res.observed == {"map": "厄运之女", "difficulty": "新手", "role": "信使"}
    assert ui.clicks == []


def test_switch_map_and_difficulty_from_phosphorescence(tmp_path: Path) -> None:
    start = _lobby("磷光症", "困难", "信使")
    picker = _frame([
        _ocr("查看全部地图", 0.08, 0.06),
        _ocr("厄运之女", 0.80, 0.10),  # duplicate outside carousel — must ignore
        _ocr("厄运之女", 0.27, 0.76),  # inside ROI_MAP_CAROUSEL
        _ocr("新手", 0.67, 0.31),      # inside ROI_DIFF_TABS
        _ocr("选择地图", 0.79, 0.89),  # inside ROI_MAP_CONFIRM
    ])
    after = _lobby("厄运之女", "新手", "信使")
    ui = _FakeUi([start, picker, picker, picker, after, after])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "switched"
    assert res.observed == {"map": "厄运之女", "difficulty": "新手", "role": "信使"}
    actions = [a for _, a, _ in ui.clicks]
    assert actions == [
        "journal_preset_open_map_diff",
        "journal_preset_pick_map",
        "journal_preset_pick_diff",
        "journal_preset_confirm_map",
    ]
    pick_map = next(val for _, a, val in ui.clicks if a == "journal_preset_pick_map")
    assert pick_map.startswith(f"厄运之女@{round(0.27 * 1920)},")


def test_map_picker_drags_left_for_nightmare_and_right_for_novice(tmp_path: Path) -> None:
    # Nightmare scrolled off right -> drag leftward (1760, 380) -> (1380, 380)
    start_nm = _lobby("厄运之女", "新手", "信使")
    before_drag_nm = _frame([_ocr("新手", 0.67, 0.31), _ocr("困难", 0.90, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after_drag_nm = _frame([_ocr("困难", 0.75, 0.31), _ocr("噩梦", 0.90, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after_nm = _lobby("厄运之女", "噩梦", "信使")
    ui_nm = _FakeUi([start_nm, before_drag_nm, after_drag_nm, after_drag_nm, after_nm, after_nm])
    res_nm = asyncio.run(JournalPresetRunner(
        ui_nm, target_map="doom_daughter", target_difficulty="噩梦", target_role="messenger", diag_dir=tmp_path,
    ).ensure_preset())
    assert res_nm.status == "switched"
    assert ("drag", "journal_preset_drag_diff_1", (1760, 380, 1380, 380)) in ui_nm.clicks

    # Novice scrolled off left -> drag rightward (1380, 380) -> (1760, 380)
    start_nv = _lobby("厄运之女", "噩梦", "信使")
    before_drag_nv = _frame([_ocr("普通", 0.75, 0.31), _ocr("噩梦", 0.90, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after_drag_nv = _frame([_ocr("新手", 0.67, 0.31), _ocr("普通", 0.82, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after_nv = _lobby("厄运之女", "新手", "信使")
    ui_nv = _FakeUi([start_nv, before_drag_nv, after_drag_nv, after_drag_nv, after_nv, after_nv])
    res_nv = asyncio.run(JournalPresetRunner(
        ui_nv, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    ).ensure_preset())
    assert res_nv.status == "switched"
    assert ("drag", "journal_preset_drag_diff_1", (1380, 380, 1760, 380)) in ui_nv.clicks


def test_map_picker_fallback_drag_uses_input_backend_and_releases_mouse(tmp_path: Path) -> None:
    events: list[tuple[str, object]] = []

    class _Backend:
        def move_mouse(self, pt: Point) -> None:
            events.append(("move", (pt.x, pt.y)))

    class _Input:
        backend = _Backend()

        def mouse_down(self, button: str = "left") -> None:
            events.append(("down", button))

        def mouse_up(self, button: str = "left") -> None:
            events.append(("up", button))

    class _WindowApi:
        def find_window(self):
            class _Win:
                client_rect = Rect(0, 0, 1920, 1080)
                is_minimized = False
                is_foreground = True
            return _Win()

    class _Ctx:
        window = _WindowApi()
        input = _Input()

        async def emit(self, *args, **kwargs) -> None:
            return None

    class _RawUi(_FakeUi):
        drag_reference = None  # force ctx.input fallback
        ctx = _Ctx()

        async def check(self) -> None:
            return None

    start = _lobby("厄运之女", "新手", "信使")
    before_drag = _frame([_ocr("新手", 0.67, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after_drag = _frame([_ocr("噩梦", 0.90, 0.31), _ocr("选择地图", 0.79, 0.89)])
    after = _lobby("厄运之女", "噩梦", "信使")
    ui = _RawUi([start, before_drag, after_drag, after_drag, after, after])
    res = asyncio.run(JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="噩梦", target_role="messenger", diag_dir=tmp_path,
    ).ensure_preset())
    assert res.status == "switched"
    moves = [pt for kind, pt in events if kind == "move"]
    assert moves[0] == (1760, 380)
    assert moves[-1] == (1380, 380)
    assert len(moves) == 9  # initial move + 8 interpolated steps
    assert ("down", "left") in events
    assert events[-1] == ("up", "left")


def test_role_picker_left_rail_only_and_confirm_button(tmp_path: Path) -> None:
    start = _lobby("厄运之女", "新手", "智者")
    picker = _frame([
        _ocr("职业选择", 0.07, 0.05),
        _ocr("信使", 0.14, 0.05),  # title heading duplicate
        _ocr("信使", 0.90, 0.11),  # top-right preview duplicate
        _ocr("信使", 0.42, 0.17),  # overhead tag duplicate
        _ocr("信使", 0.04, 0.50),  # left rail inside ROI_ROLE_RAIL
        _ocr("确认选择", 0.82, 0.86),  # inside ROI_ROLE_CONFIRM
    ])
    after = _lobby("厄运之女", "新手", "信使")
    ui = _FakeUi([start, start, picker, picker, after, after])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "switched"
    pick = next(val for _, a, val in ui.clicks if a == "journal_preset_pick_role")
    assert pick.startswith(f"信使@{round(0.04 * 1920)},")
    assert any(a == "journal_preset_confirm_role" for _, a, _ in ui.clicks)


def test_role_picker_already_selected_exits_via_back_arrow(tmp_path: Path) -> None:
    start = _lobby("厄运之女", "新手", "智者")
    picker = _frame([
        _ocr("职业选择", 0.07, 0.05),
        _ocr("信使", 0.04, 0.50),
        _ocr("已选择", 0.82, 0.86),
    ])
    after = _lobby("厄运之女", "新手", "信使")
    ui = _FakeUi([start, start, picker, picker, after])
    res = asyncio.run(JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    ).ensure_preset())
    assert res.status == "switched"
    assert not any(a == "journal_preset_confirm_role" for _, a, _ in ui.clicks)
    assert ("point", "journal_preset_exit_role", (56, 51)) in ui.clicks


def test_role_picker_refuses_non_rail_matches_and_saves_diag(tmp_path: Path) -> None:
    start = _lobby("厄运之女", "新手", "智者")
    non_rail = _frame([_ocr("信使", 0.42, 0.17), _ocr("信使", 0.14, 0.05), _ocr("信使", 0.90, 0.11)])
    ui = _FakeUi([start, start, non_rail, non_rail, start, start])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "failed"
    assert not any(a == "journal_preset_pick_role" for _, a, _ in ui.clicks)
    assert "expected=厄运之女/新手/信使" in res.detail
    assert "observed=厄运之女/新手/智者" in res.detail
    assert list(tmp_path.glob("preset_fail_*.json"))
    assert list(tmp_path.glob("preset_fail_*.png"))


def test_missing_picker_option_from_lingguang_fails_safely(tmp_path: Path) -> None:
    start = _lobby("灵光镇", "新手", "信使")
    picker = _frame([
        _ocr("磷光症", 0.49, 0.65),
        _ocr("灵光镇", 0.27, 0.76),
        _ocr("选择地图", 0.79, 0.89),
    ])
    ui = _FakeUi([start, picker, picker, start, start])
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    res = asyncio.run(runner.ensure_preset())
    assert res.status == "failed"
    assert not any(a == "journal_preset_pick_map" for _, a, _ in ui.clicks)
    assert not any(a == "journal_preset_confirm_map" for _, a, _ in ui.clicks)
    assert "observed=灵光镇/新手/信使" in res.detail
    diag_files = list(tmp_path.glob("preset_fail_*.json"))
    assert len(diag_files) == 1
    payload = json.loads(diag_files[0].read_text(encoding="utf-8"))
    assert payload["observed_final"]["map"] == "灵光镇"


@pytest.mark.parametrize("exc_cls", [TaskCancelled, asyncio.CancelledError])
def test_reraises_cancellation(tmp_path: Path, exc_cls: type[BaseException]) -> None:
    ui = _FakeUi([], raise_on_read=exc_cls())  # type: ignore[arg-type]
    runner = JournalPresetRunner(
        ui, target_map="doom_daughter", target_difficulty="novice", target_role="messenger", diag_dir=tmp_path,
    )
    with pytest.raises(exc_cls):
        asyncio.run(runner.ensure_preset())


def test_ui_automation_point_is_client_relative_for_offset_window() -> None:
    from types import SimpleNamespace
    from tasks.ui_automation import UiAutomation

    window = SimpleNamespace(client_rect=Rect(11, 45, 1920, 1080))
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    item = OcrResult("噩梦", 0.96, Rect(1795, 851, 73, 44))
    assert UiAutomation._point(item, image, window) == Point(1832, 873)
