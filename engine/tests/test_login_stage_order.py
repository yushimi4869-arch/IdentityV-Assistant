"""Stage recognition must see the account card in front of the announcement page."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from tasks import login_lobby_task as module
from tasks.login_lobby_task import LoginLobbyTask


class _FakeText:
    def __init__(self, words: set[str]) -> None:
        self.words = words

    def has(self, *names: str, min_confidence: float = 0.0) -> bool:
        return any(name in self.words for name in names)

    def find(self, *names: str, **kwargs: object):
        return None

    def all(self, *names: str, **kwargs: object):
        return []


def _prepare(monkeypatch, task: LoginLobbyTask) -> np.ndarray:
    monkeypatch.setattr(
        module, "detect_home_book", lambda image: SimpleNamespace(found=False)
    )
    return np.zeros((1080, 1920, 3), dtype=np.uint8)


def test_login_card_wins_over_announcement_title(monkeypatch) -> None:
    task = LoginLobbyTask()
    image = _prepare(monkeypatch, task)
    # The maintenance page stays visible behind the floating account card, so
    # the frame contains both title groups at once.
    monkeypatch.setattr(
        task,
        "_read_text",
        lambda _image: _FakeText({"系统公告", "维护公告", "OPPO", "进入游戏"}),
    )
    assert task._detect_stage(image) == "account_login"


def test_plain_announcement_page_is_still_announcement(monkeypatch) -> None:
    task = LoginLobbyTask()
    image = _prepare(monkeypatch, task)
    monkeypatch.setattr(
        task, "_read_text", lambda _image: _FakeText({"系统公告", "维护公告"})
    )
    assert task._detect_stage(image) == "announcement"


def test_journal_settle_page_is_detected_and_dismissed(monkeypatch) -> None:
    task = LoginLobbyTask()
    image = _prepare(monkeypatch, task)
    fake = _FakeText({"迷失", "带出价值", "本局记录", "点击继续"})
    fake.find = lambda *names, **kwargs: SimpleNamespace(
        result=SimpleNamespace(bbox=SimpleNamespace(left=860, top=920, width=200, height=70))
    )
    monkeypatch.setattr(task, "_read_text", lambda _image: fake)
    assert task._detect_stage(image) == "journal_settle"
    assert task._settle_continue_point.x == 960
    assert task._settle_continue_point.y == 955
