"""Directional tests for the automatic 辞章 sell feature (chapter_sell).

Only this file's tests are run during the offline slice; the full engine suite
is owned by another agent.

Reference batch (geometry/grayscale calibration source):
assets/templates/chapter_sell/
- quality_mythic_chapter_muse_core_20261211.png
- quality_epic_chapter_blue_gem_20261211.png
- quality_rare_chapter_arclight_20261211.png
- empty_sell_list_chapter_unique_1924x1127_20261211.png
- entry_warehouse_after_backpack_1924x1127.png
- sell_after_move_all_total_28900_1922x1112.png
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from config.loader import parse_config
from tasks.chapter_sell import (
    QUALITY_LABELS_ZH,
    ROI_BACK_ARROW,
    ROI_CATEGORY_MENU,
    ROI_CONFIRM_MODAL,
    ROI_GRID,
    ROI_QUALITY_MENU,
    ChapterSellRunner,
    ChapterSellSettings,
    SELL_STATUS_EMPTY,
    SELL_STATUS_FAILED,
    SELL_STATUS_MOVE_EMPTY,
    SELL_STATUS_SKIPPED,
    SELL_STATUS_SUCCESS,
)
from tasks.ui_automation import (
    _GRID_EMPTY_MAX_DARK,
    _GRID_EMPTY_MAX_EDGE,
    _GRID_EMPTY_MAX_STD,
)

ASSET_DIR = Path(__file__).resolve().parents[2] / "assets" / "templates" / "chapter_sell"
REF_DIR = ASSET_DIR / "reference"

MOVE_ALL_ACTION = "chapter_sell_move_all"
CONFIRM_ACTION = "chapter_sell_confirm_sell"


class FakeDriver:
    """Records click/reference/press/log calls and replays a total-script."""

    def __init__(
        self,
        *,
        total_script: list[int | None] | None = None,
        grid_empty: bool | None = False,
        modal: bool = False,
        back_text: bool = True,
        fail_confirm: int = 0,
    ) -> None:
        self.clicks: list[tuple[str, tuple[str, ...], tuple[float, ...] | None]] = []
        self.refs: list[tuple[tuple[float, ...], str]] = []
        self.presses: list[str] = []
        self.logs: list[tuple[str, str]] = []
        self.find_hits: list[tuple[tuple[str, ...], tuple[float, ...] | None]] = []
        self.grid_checks = 0
        self.total_script = total_script or []
        self._total_index = 0
        self.grid_empty = grid_empty
        self.modal = modal
        self.back_text = back_text
        self._fail_confirm = fail_confirm

    async def click_text(self, *labels: str, action: str = "",
                         rect: tuple[float, ...] | None = None) -> bool:
        self.clicks.append((action, tuple(labels), rect))
        if action == CONFIRM_ACTION and self._fail_confirm > 0:
            self._fail_confirm -= 1
            return False
        return True

    async def click_reference(self, rect: tuple[float, ...], action: str = "") -> bool:
        self.refs.append((rect, action))
        return True

    async def press(self, key: str, action: str = "") -> bool:
        self.presses.append(key)
        return True

    async def log(self, level: str, message: str) -> None:
        self.logs.append((level, message))

    async def find_text(self, *labels: str, rect: tuple[float, ...] | None = None) -> bool:
        self.find_hits.append((tuple(labels), rect))
        if rect == ROI_CONFIRM_MODAL:
            return self.modal
        if rect == ROI_BACK_ARROW:
            return self.back_text
        return False

    async def read_number_after(self, label: str,
                               rect: tuple[float, ...] | None = None) -> int | None:
        if self._total_index < len(self.total_script):
            value = self.total_script[self._total_index]
            self._total_index += 1
            return value
        return None

    async def grid_is_empty(self, rect: tuple[float, ...] | None = None) -> bool | None:
        self.grid_checks += 1
        return self.grid_empty


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _click_labels(driver: FakeDriver) -> list[str]:
    return [label for _, labels, _ in driver.clicks for label in labels]


def _count_action(driver: FakeDriver, action: str) -> int:
    return sum(1 for clicked, _, _ in driver.clicks if clicked == action)


def _statuses(runner: ChapterSellRunner) -> dict[str, str]:
    return {item["quality"]: item["status"] for item in runner.per_quality}


def test_sell_every_round_after_each_settle() -> None:
    settings = ChapterSellSettings(enabled=True, interval="every", every_n=5)
    for cycles in (1, 2, 3, 9):
        assert settings.should_sell(cycles) is True
    assert settings.should_sell(0) is False


def test_sell_every_n_rounds_counts_on_completed_cycles() -> None:
    settings = ChapterSellSettings(enabled=True, interval="every_n", every_n=5)
    assert settings.should_sell(0) is False
    assert settings.should_sell(4) is False
    assert settings.should_sell(5) is True
    assert settings.should_sell(6) is False
    assert settings.should_sell(10) is True


def test_four_quality_normalization_includes_mythic() -> None:
    default = ChapterSellSettings.from_journal({})
    assert default.qualities == ("unique",)

    parsed = ChapterSellSettings.from_journal(
        {"chapter_sell_qualities": ["rare", "epic", "mythic", "rare", "bogus"]})
    assert parsed.qualities == ("rare", "epic", "mythic")

    empty = ChapterSellSettings.from_journal({"chapter_sell_qualities": []})
    assert empty.qualities == ("unique",)


def test_interval_and_every_n_normalize_aliases_and_garbage() -> None:
    every = ChapterSellSettings.from_journal({"chapter_sell_interval": "每局"})
    assert every.interval == "every"

    garbage = ChapterSellSettings.from_journal(
        {"chapter_sell_interval": "???", "chapter_sell_every_n": "x"})
    assert garbage.interval == "every_n"
    assert garbage.every_n == 5

    clamped = ChapterSellSettings.from_journal({"chapter_sell_every_n": 999})
    assert clamped.every_n == 100


def test_disabled_settings_do_not_drive_the_driver() -> None:
    driver = FakeDriver()
    runner = ChapterSellRunner(driver, ChapterSellSettings(enabled=False))
    status = _run(runner.run_after_settle(5))
    assert status == SELL_STATUS_SKIPPED
    assert driver.clicks == []
    assert driver.presses == []


def test_empty_grid_is_skipped_without_move_all_or_confirm() -> None:
    driver = FakeDriver(grid_empty=True)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SKIPPED
    assert "全部移入" not in _click_labels(driver)
    assert "确认出售" not in _click_labels(driver)
    assert _statuses(runner) == {"unique": SELL_STATUS_EMPTY}
    # One grid check per quality, before any move-all click.
    assert driver.grid_checks == 1


def test_total_positive_but_grid_empty_still_judged_empty() -> None:
    # Fake: total would read 28900, but the grid is empty. The total must not
    # be used to override the geometry emptiness check.
    driver = FakeDriver(total_script=[28900], grid_empty=True)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SKIPPED
    assert "move_all:独特" not in runner.steps
    assert "确认出售" not in _click_labels(driver)


def test_per_quality_loop_reopens_quality_dropdown_and_picks_chapter_once() -> None:
    script = [28900, 28900, 15000, 15000]
    driver = FakeDriver(total_script=script, grid_empty=False)
    settings = ChapterSellSettings(
        enabled=True, interval="every", qualities=("unique", "rare"))
    runner = ChapterSellRunner(driver, settings)
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    quality_dropdowns = [s for s in runner.steps if s.startswith("quality_dropdown:")]
    assert len(quality_dropdowns) == 2
    category_picks = [s for s in runner.steps if s == "category_chapter"]
    assert len(category_picks) == 1

    first = runner.steps.index("quality_dropdown:独特")
    second = runner.steps.index("quality_dropdown:奇珍")
    assert first < second
    assert runner.steps[first:first + 4] == [
        "quality_dropdown:独特", "quality_pick:独特", "move_all:独特", "confirm_sell:独特",
    ]
    assert runner.steps[second:second + 4] == [
        "quality_dropdown:奇珍", "quality_pick:奇珍", "move_all:奇珍", "confirm_sell:奇珍",
    ]


def test_confirm_success_even_when_list_still_has_remainder() -> None:
    # Key regression: a successful confirm is success even if the right list /
    # total still shows remainder (the sell area holds ≤8 slots by design).
    driver = FakeDriver(total_script=[28900, 28900], grid_empty=False)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    assert _statuses(runner) == {"unique": SELL_STATUS_SUCCESS}
    assert runner.per_quality[0]["detail"] == "剩余总计=28900"
    assert any("剩余总计=28900" in message for _, message in driver.logs)


def test_no_double_move_all_or_confirm_per_quality() -> None:
    # Extra script values would be consumed by a retry loop; they must not be.
    driver = FakeDriver(total_script=[28900, 28900, 28900, 28900], grid_empty=False)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    assert _count_action(driver, MOVE_ALL_ACTION) == 1
    assert _count_action(driver, CONFIRM_ACTION) == 1


def test_confirm_click_failure_marks_failed_and_loop_continues() -> None:
    driver = FakeDriver(total_script=[28900, 15000], grid_empty=False, fail_confirm=1)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every",
                                    qualities=("unique", "rare")))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_FAILED
    assert _statuses(runner) == {"unique": SELL_STATUS_FAILED, "rare": SELL_STATUS_SUCCESS}


def test_move_empty_guard_skips_without_confirm_when_total_zero_or_missing() -> None:
    for moved_total in (0, None):
        driver = FakeDriver(total_script=[moved_total], grid_empty=False)
        runner = ChapterSellRunner(
            driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
        status = _run(runner.run_after_settle(1))
        assert status == SELL_STATUS_SKIPPED
        assert _statuses(runner) == {"unique": SELL_STATUS_MOVE_EMPTY}
        assert _count_action(driver, CONFIRM_ACTION) == 0


def test_move_empty_guard_disabled_proceeds_to_confirm() -> None:
    driver = FakeDriver(total_script=[None, None], grid_empty=False)
    settings = ChapterSellSettings(
        enabled=True, interval="every", qualities=("unique",),
        move_empty_guard_enabled=False)
    runner = ChapterSellRunner(driver, settings)
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    assert _count_action(driver, CONFIRM_ACTION) == 1


def test_secondary_modal_probe_is_disabled_by_default() -> None:
    driver = FakeDriver(total_script=[28900, 28900], grid_empty=False)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    modal_hits = [rect for _, rect in driver.find_hits if rect == ROI_CONFIRM_MODAL]
    assert modal_hits == []
    modal_clicks = [c for c in driver.clicks if c[0] == "chapter_sell_confirm_modal"]
    assert modal_clicks == []


def test_probe_enabled_taps_secondary_modal_once() -> None:
    driver = FakeDriver(total_script=[28900, 28900], grid_empty=False, modal=True)
    settings = ChapterSellSettings(
        enabled=True, interval="every", qualities=("unique",),
        confirm_dialog_probe_enabled=True)
    runner = ChapterSellRunner(driver, settings)
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    modal_clicks = [
        (labels, rect) for action, labels, rect in driver.clicks
        if action == "chapter_sell_confirm_modal"
    ]
    assert len(modal_clicks) == 1
    assert modal_clicks[0][1] == ROI_CONFIRM_MODAL


def test_close_uses_back_arrow_exactly_once_not_esc() -> None:
    driver = FakeDriver(total_script=[28900, 28900], grid_empty=False)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    # The sell page stays open after confirm; exactly one top-left back tap.
    assert driver.presses == []
    back_clicks = [rect for action, _, rect in driver.clicks if action == "chapter_sell_back"]
    assert len(back_clicks) == 1
    assert back_clicks == [ROI_BACK_ARROW]


def test_chapter_filter_is_scoped_to_category_menu_roi() -> None:
    driver = FakeDriver(total_script=[28900, 28900], grid_empty=False)
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique",)))
    _run(runner.run_after_settle(1))
    chapter_clicks = [
        (labels, rect) for action, labels, rect in driver.clicks
        if action == "chapter_sell_category_chapter"
    ]
    assert len(chapter_clicks) == 1
    assert chapter_clicks[0][0] == ("辞章",)
    assert chapter_clicks[0][1] == ROI_CATEGORY_MENU
    assert chapter_clicks[0][1] != ROI_QUALITY_MENU


def test_old_config_and_default_json_read_safe_defaults() -> None:
    old = parse_config({"journal": {"loop": 3}})
    assert old.journal.chapter_sell_enabled is False
    assert old.journal.chapter_sell_interval == "every_n"
    assert old.journal.chapter_sell_every_n == 5
    assert old.journal.chapter_sell_qualities == ["unique"]
    assert old.journal.chapter_sell_confirm_dialog_probe_enabled is False
    assert old.journal.chapter_sell_move_empty_guard_enabled is True

    path = Path(__file__).resolve().parents[2] / "config" / "default.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    cfg = parse_config(data)
    assert cfg.journal.chapter_sell_enabled is False
    assert cfg.journal.chapter_sell_interval == "every_n"
    assert cfg.journal.chapter_sell_every_n == 5
    assert cfg.journal.chapter_sell_qualities == ["unique"]
    assert cfg.journal.chapter_sell_confirm_dialog_probe_enabled is False
    assert cfg.journal.chapter_sell_move_empty_guard_enabled is True


def test_quality_labels_match_reference_batch_dropdown_text() -> None:
    # Dropdown OCR text on the 1924×1127 reference batch:
    expected = {"mythic": "虚妄", "epic": "稀世", "rare": "奇珍", "unique": "独特"}
    for quality, zh in expected.items():
        assert QUALITY_LABELS_ZH[quality] == zh


def _grid_sample_is_empty(path: Path, offset: tuple[int, int] = (2, 47)) -> bool:
    """Mirror UiAutomation.grid_is_empty against an archived reference image."""
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    ox, oy = offset
    client = img[oy:oy + 1080, ox:ox + 1920]
    h, w = client.shape[:2]
    left, top, width, height = ROI_GRID
    x0, y0 = round(left * w), round(top * h)
    x1, y1 = round((left + width) * w), round((top + height) * h)
    crop = client[y0:y1, x0:x1]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    dark = float((gray < 100).mean())
    std = float(gray.std())
    edges = cv2.Canny(gray, 60, 160)
    edge = float((edges > 0).mean())
    return (
        edge < _GRID_EMPTY_MAX_EDGE
        and std < _GRID_EMPTY_MAX_STD
        and dark < _GRID_EMPTY_MAX_DARK
    )


_CHAPTER_SELL_REF_FILES = (
    REF_DIR / "quality_mythic_chapter_muse_core_20261211.png",
    REF_DIR / "quality_epic_chapter_blue_gem_20261211.png",
    REF_DIR / "quality_rare_chapter_arclight_20261211.png",
    REF_DIR / "empty_sell_list_chapter_unique_1924x1127_20261211.png",
)
_CHAPTER_SELL_REFS_PRESENT = all(path.is_file() for path in _CHAPTER_SELL_REF_FILES)


@pytest.mark.skipif(
    not _CHAPTER_SELL_REFS_PRESENT,
    reason="optional local 2026-12-11 chapter_sell reference screenshots absent",
)
def test_reference_batch_geometry_classifies_empty_and_occupied() -> None:
    occupied = [
        REF_DIR / "quality_mythic_chapter_muse_core_20261211.png",
        REF_DIR / "quality_epic_chapter_blue_gem_20261211.png",
        REF_DIR / "quality_rare_chapter_arclight_20261211.png",
    ]
    for name in occupied:
        assert _grid_sample_is_empty(name) is False, name
    assert _grid_sample_is_empty(
        REF_DIR / "empty_sell_list_chapter_unique_1924x1127_20261211.png"
    ) is True
    # Older archived empty sample (1922×1112, offset (1,31)) still classifies empty.
    old = ASSET_DIR / "empty_sell_list_chapter_unique_20261211.png"
    if old.exists():
        assert _grid_sample_is_empty(old, offset=(1, 31)) is True


def test_lock_marks_and_amount_sums_are_not_decision_inputs() -> None:
    # Guard: no executable branch keys off the card corner lock icon, nor
    # validates the sell total against an item-price sum. Docstrings/comments
    # that record these rules are stripped before the scan.
    source_root = Path(__file__).resolve().parents[1]
    for rel in ("tasks/chapter_sell.py", "tasks/ui_automation.py"):
        source = (source_root / rel).read_text(encoding="utf-8")
        source = re.sub(r'""".*?"""', "", source, flags=re.S)
        source = re.sub(r"'''.*?'''", "", source, flags=re.S)
        code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
        assert not re.search(r"\block\b", code, re.IGNORECASE), rel
        assert "锁" not in code, rel
        # No price-sum comparison: no accumulation of per-item prices then
        # equality/inequality against the total in the sell flow.
        assert "sum(" not in code, rel


def test_tidy_accepts_dropped_leading_char_and_close_uses_fraction_click() -> None:
    calls: list[tuple[str, tuple[float, ...]]] = []

    class LiveLikeDriver(FakeDriver):
        def __init__(self) -> None:
            super().__init__(total_script=[28900, 0], grid_empty=False, back_text=False)
            self.category_already_chapter = True

        async def find_text(self, *labels: str, rect: tuple[float, ...] | None = None) -> bool:
            if rect == ROI_BACK_ARROW:
                return False
            if rect == (0.76, 0.16, 0.10, 0.12) and "辞章" in labels:
                return self.category_already_chapter
            return False

        async def click_text(self, *labels: str, action: str = "",
                             rect: tuple[float, ...] | None = None) -> bool:
            if action == "chapter_sell_tidy":
                assert "键整理" in labels
            if action == "chapter_sell_quality_dropdown":
                assert "独特" in labels and "奇珍" in labels
            return await super().click_text(*labels, action=action, rect=rect)

        async def click_reference(self, rect: Any, action: str = "") -> bool:
            raise AssertionError("UiAutomation.click_reference expects Point, not ROI tuple")

        async def click_reference_fraction(self, rect: tuple[float, ...], action: str = "") -> bool:
            calls.append((action, rect))
            return True

    driver = LiveLikeDriver()
    runner = ChapterSellRunner(
        driver, ChapterSellSettings(enabled=True, interval="every", qualities=("unique", "rare")))
    status = _run(runner.run_after_settle(1))
    assert status == SELL_STATUS_SUCCESS
    assert "category_chapter" not in runner.steps
    assert calls == [("chapter_sell_back", ROI_BACK_ARROW)]
    assert driver.presses == []
