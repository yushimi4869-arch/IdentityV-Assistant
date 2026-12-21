from types import SimpleNamespace

import asyncio

from tasks.mode_entry import ModeEntry, ModeEntryResult


def _text(*labels: str) -> SimpleNamespace:
    present = set(labels)

    def has(*wanted: str) -> bool:
        return any(label in present for label in wanted)

    return SimpleNamespace(has=has)


def _entry(mode: str) -> ModeEntry:
    entry = object.__new__(ModeEntry)
    entry.mode = mode
    return entry


def test_matching_is_never_interrupted() -> None:
    for mode in ("blackjack", "hunter_match", "hunter_rank", "journal"):
        assert _entry(mode)._already_at_entry(_text("取消匹配"))
        assert _entry(mode)._already_at_entry(_text("匹配中", "准备中"))


def test_mode_start_screens_are_recognized() -> None:
    assert _entry("journal")._already_at_entry(_text("开始推演"))
    assert _entry("hunter_match")._already_at_entry(_text("开始案件还原"))
    assert _entry("hunter_rank")._already_at_entry(_text("开始案件还原"))
    assert _entry("blackjack")._already_at_entry(_text("开始案件还原"))


def test_plain_mode_select_needs_navigation() -> None:
    assert not _entry("blackjack")._already_at_entry(_text("混沌纷争", "日记推理"))
    assert not _entry("journal")._already_at_entry(_text("加页手记"))
    assert not _entry("hunter_rank")._already_at_entry(_text("排位模式", "传统排位"))
