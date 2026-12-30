"""Regression tests for the login_lobby false-positive announcement guard."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from core.enums import TaskFinishReason
from core.models import Rect
from tasks import login_lobby_task as module
from tasks.base import TaskControl
from tasks.login_lobby_task import LoginLobbyTask
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot
from window.base import WindowInfo


def _bright_frame_with_exit_icon() -> np.ndarray:
    """Synthetic frame that triggers vision.login_detector.is_announcement."""
    image = np.full((1080, 1920, 3), 230, dtype=np.uint8)
    # Create edges in the top-left exit-arrow region (20..130, 15..150).
    image[35:115:8, 35:115] = 20
    return image


def _snap(*words: str):
    return build_snapshot(
        tuple(OcrResult(word, 0.9, Rect(100 + i * 160, 100, 120, 32)) for i, word in enumerate(words))
    )


def _mock_ctx(
    *,
    timeout_retry_max: int = 2,
    guard_enabled: bool = True,
    heuristic_max: int | None = None,
):
    events: list[tuple[str, dict]] = []
    window = WindowInfo(42, "Game", "Class", 1, Rect(0, 0, 1920, 1080), 1.0, is_foreground=True)

    async def emit(kind: str, **payload) -> None:
        events.append((kind, payload))

    automation = SimpleNamespace(
        login_timeout_seconds=60.0,
        click_interval_jitter_ms=0,
        click_after_detection_ms=10,
        screenshot_after_click_ms=10,
        login_platform="android",
        login_account_name="",
        login_account_uuid="",
        login_timeout_retry_max=timeout_retry_max,
        login_announcement_guard_enabled=guard_enabled,
        login_announcement_heuristic_max=heuristic_max,
        login_routine=SimpleNamespace(enabled=True, step_timeout_sec=5),
    )
    ctx = SimpleNamespace(
        config=SimpleNamespace(
            automation=automation,
            vision=SimpleNamespace(state_confirmation_count=2),
        ),
        window=SimpleNamespace(find_window=lambda: window, bring_to_front=lambda: None),
        capture=SimpleNamespace(capture=lambda rect, hwnd: SimpleNamespace(image=np.zeros((1080, 1920, 3), dtype=np.uint8))),
        metrics=SimpleNamespace(screenshots=0),
        input=SimpleNamespace(release_all=lambda: None),
        cancellation=SimpleNamespace(cancelled=False),
        memory_guard=SimpleNamespace(protect=lambda: None),
        emit=emit,
    )
    return ctx, events


@pytest.mark.parametrize(
    "words",
    [
        ("开始推演",),
        ("探索目标",),
        ("准备阶段", "切换职业"),
        ("购买道具", "切换职业"),
    ],
)
def test_bright_journal_or_match_frame_never_triggers_announcement(monkeypatch, words: tuple[str, ...]) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    assert module.is_announcement(image) is True
    monkeypatch.setattr(task, "_read_text", lambda _image: _snap(*words))
    assert task._detect_stage(image) == "journal_active"


def test_real_announcement_title_still_wins_over_journal_body_text(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    monkeypatch.setattr(task, "_read_text", lambda _image: _snap("系统公告", "开始推演"))
    assert task._detect_stage(image) == "announcement"
    assert task._announcement_from_heuristic is False


def test_journal_active_completes_login_without_running_lobby_routine(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    monkeypatch.setattr(module, "_is_lower_integrity", lambda _a, _b: False)
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    routine_called = False

    async def fake_wait(_ctx, _ctrl, deadline):
        task._read_text = lambda _img: _snap("开始推演")  # type: ignore[method-assign]
        assert task._detect_stage(image) == "journal_active"
        return "journal_active", _ctx.window.find_window(), deadline

    async def fake_routine(_ctx, _ctrl, _deadline):
        nonlocal routine_called
        routine_called = True

    monkeypatch.setattr(task, "_wait_for_confirmed_stage", fake_wait)
    monkeypatch.setattr(task, "_run_login_routine", fake_routine)
    monkeypatch.setattr(task, "_random_delay", lambda *a, **kw: asyncio.sleep(0))

    ctx, events = _mock_ctx()
    reason = asyncio.run(task.run(ctx, TaskControl()))
    assert reason == TaskFinishReason.COMPLETED
    assert routine_called is False
    assert any("已识别到游戏内/加页手记画面" in payload.get("message", "") for _, payload in events)


def test_heuristic_announcement_breaks_out_after_bounded_attempts_and_logs_ocr(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    monkeypatch.setattr(module, "_is_lower_integrity", lambda _a, _b: False)
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    monkeypatch.setattr(task, "_read_text", lambda _img: _snap("背包", "设置", "好友"))
    actions: list[str] = []
    dumped = 0

    async def fake_wait(_ctx, _ctrl, deadline):
        stage = task._detect_stage(image)
        assert stage == "announcement"
        assert task._announcement_from_heuristic is True
        return stage, _ctx.window.find_window(), deadline

    async def fake_click(_ctx, _ctrl, _dl, _stage, _pt, action):
        actions.append(action)
        return True

    async def fake_key(_ctx, _ctrl, _dl, _key, action):
        actions.append(action)
        return True

    def fake_dump() -> None:
        nonlocal dumped
        dumped += 1

    monkeypatch.setattr(task, "_wait_for_confirmed_stage", fake_wait)
    monkeypatch.setattr(task, "_click", fake_click)
    monkeypatch.setattr(task, "_press_key", fake_key)
    monkeypatch.setattr(task, "_dump_timeout_frame", fake_dump)
    monkeypatch.setattr(task, "_random_delay", lambda *a, **kw: asyncio.sleep(0))
    # Advance monotonic past the 2.0s cooldown without sleeping.
    clock = [100.0]
    monkeypatch.setattr(module, "monotonic", lambda: (clock.__setitem__(0, clock[0] + 3.0) or clock[0]))

    ctx, events = _mock_ctx(timeout_retry_max=3, heuristic_max=8)
    reason = asyncio.run(task.run(ctx, TaskControl()))
    assert reason == TaskFinishReason.TIMEOUT
    assert len(actions) == 8
    assert actions.count("dismiss_login_popup") == 2
    assert dumped == 1
    assert task._heuristic_announcement_exhausted is True
    assert task._detect_stage(image) is None
    warnings = [p.get("message", "") for _, p in events if p.get("level") == "warning"]
    assert any("背包 设置 好友" in msg and "启发式" in msg for msg in warnings)


def test_stagnant_announcement_timeout_skips_retry_max(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    monkeypatch.setattr(module, "_is_lower_integrity", lambda _a, _b: False)
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    monkeypatch.setattr(task, "_read_text", lambda _img: _snap("维护公告"))
    calls = 0
    retries_pressed = 0

    async def fake_wait(_ctx, _ctrl, deadline):
        nonlocal calls
        calls += 1
        if calls <= 4:
            return task._detect_stage(image), _ctx.window.find_window(), deadline
        raise TimeoutError("a recognizable login screen")

    async def fake_click(*_a, **_kw):
        return True

    async def fake_key(_ctx, _ctrl, _dl, _key, action):
        nonlocal retries_pressed
        if action == "login_timeout_recover":
            retries_pressed += 1
        return True

    monkeypatch.setattr(task, "_wait_for_confirmed_stage", fake_wait)
    monkeypatch.setattr(task, "_click", fake_click)
    monkeypatch.setattr(task, "_press_key", fake_key)
    monkeypatch.setattr(task, "_dump_timeout_frame", lambda: None)
    monkeypatch.setattr(task, "_random_delay", lambda *a, **kw: asyncio.sleep(0))
    clock = [100.0]
    monkeypatch.setattr(module, "monotonic", lambda: (clock.__setitem__(0, clock[0] + 3.0) or clock[0]))

    ctx, events = _mock_ctx(timeout_retry_max=2, heuristic_max=4)
    reason = asyncio.run(task.run(ctx, TaskControl()))
    assert reason == TaskFinishReason.TIMEOUT
    assert retries_pressed == 0
    assert any("跳过重试" in p.get("message", "") for _, p in events)


def test_real_announcement_dismisses_and_reaches_home_lobby(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    monkeypatch.setattr(module, "_is_lower_integrity", lambda _a, _b: False)
    task = LoginLobbyTask()
    image = _bright_frame_with_exit_icon()
    stages = iter([("维护公告",), ("编辑大厅",)])
    actions: list[str] = []

    async def fake_wait(_ctx, _ctrl, deadline):
        words = next(stages)
        task._read_text = lambda _img: _snap(*words)  # type: ignore[method-assign]
        return task._detect_stage(image), _ctx.window.find_window(), deadline

    async def fake_click(_ctx, _ctrl, _dl, _stage, _pt, action):
        actions.append(action)
        return True

    monkeypatch.setattr(task, "_wait_for_confirmed_stage", fake_wait)
    monkeypatch.setattr(task, "_click", fake_click)
    monkeypatch.setattr(task, "_run_login_routine", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(task, "_random_delay", lambda *a, **kw: asyncio.sleep(0))

    ctx, _events = _mock_ctx()
    reason = asyncio.run(task.run(ctx, TaskControl()))
    assert reason == TaskFinishReason.COMPLETED
    assert actions == ["close_announcement"]


def test_guard_rollback_flag_restores_legacy_detection(monkeypatch) -> None:
    monkeypatch.setattr(module, "detect_home_book", lambda image: SimpleNamespace(found=False))
    task = LoginLobbyTask()
    task._announcement_guard_enabled = False
    image = _bright_frame_with_exit_icon()
    monkeypatch.setattr(task, "_read_text", lambda _img: _snap("开始推演"))
    assert task._detect_stage(image) == "announcement"
