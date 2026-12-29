from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np

from core.models import Point, Rect
from tasks.base import TaskControl
from tasks.login_lobby_task import LoginLobbyTask
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot


def _res(text: str, x: int = 960, y: int = 540, conf: float = 0.95) -> OcrResult:
    return OcrResult(text, conf, Rect(x, y, 160, 36))


def _fake_ctx(name: str, uuid: str = ""):
    events: list[tuple[str, dict]] = []

    async def emit(kind: str, **payload) -> None:
        events.append((kind, payload))

    window = SimpleNamespace(client_rect=Rect(0, 0, 1920, 1080))
    ctx = SimpleNamespace(
        config=SimpleNamespace(
            automation=SimpleNamespace(
                login_account_name=name,
                login_account_uuid=uuid,
            )
        ),
        window=SimpleNamespace(find_window=lambda: window),
        emit=emit,
        metrics=SimpleNamespace(screenshots=0),
    )
    return ctx, events


def test_account_match_candidates_never_include_oppo_for_official_account() -> None:
    tokens, is_oppo = LoginLobbyTask._account_match_candidates("官服 test@163.com", "netease-889900")
    assert is_oppo is False
    assert "OPPO" not in tokens
    assert "test@163.com" in tokens
    assert "test" in tokens
    assert "889900" in tokens

    oppo_tokens, oppo_flag = LoginLobbyTask._account_match_candidates("OPPO oppo-932039", "idv-phone-oppo-932039")
    assert oppo_flag is True
    assert "OPPO" in oppo_tokens
    assert "932039" in oppo_tokens


def test_ensure_selected_account_does_not_click_oppo_for_official_target() -> None:
    task = LoginLobbyTask()
    frame = SimpleNamespace(image=np.zeros((1080, 1920, 3), dtype=np.uint8))
    task._capture_frame = lambda _ctx, _dl: frame  # type: ignore[method-assign]
    task._capture_screen = lambda _ctx, _dl: frame  # type: ignore[method-assign]
    task._read_text = lambda _img: build_snapshot((_res("OPPO oppo-932039", 960, 540),))  # type: ignore[method-assign]
    task._save_account_debug = lambda *_a, **_kw: None  # type: ignore[method-assign]
    taps: list[tuple[Point, str]] = []

    async def fake_tap(_ctx, _ctrl, _dl, _stage, point, action):
        taps.append((point, action))
        return True

    async def fake_delay(*_a, **_kw):
        return None

    task._tap = fake_tap  # type: ignore[method-assign]
    task._random_delay = fake_delay  # type: ignore[method-assign]

    ctx, events = _fake_ctx("官服 alice@163.com", "netease-445566")
    asyncio.run(task._ensure_selected_account(ctx, TaskControl(), SimpleNamespace(expires_at=9e9)))

    assert all(action != "select_login_account" for _pt, action in taps)
    assert any("未匹配" in payload.get("message", "") for _, payload in events)


def test_ensure_selected_account_verifies_external_popup_and_switches_when_mismatched() -> None:
    task = LoginLobbyTask()
    task._account_screen_point = Point(1075, 809)
    frame = SimpleNamespace(image=np.zeros((1080, 1920, 3), dtype=np.uint8))
    screens = [
        build_snapshot((_res("OPPO oppo-932039", 960, 720),)),
        build_snapshot((_res("OPPO oppo-932039", 960, 720), _res("alice@163.com", 960, 650))),
    ]
    task._capture_screen = lambda _ctx, _dl: frame  # type: ignore[method-assign]
    task._read_text = lambda _img: screens.pop(0)  # type: ignore[method-assign]
    task._save_account_debug = lambda *_a, **_kw: None  # type: ignore[method-assign]
    taps: list[tuple[Point, str]] = []

    async def fake_tap(_ctx, _ctrl, _dl, _stage, point, action):
        taps.append((point, action))
        return True

    async def fake_delay(*_a, **_kw):
        return None

    task._tap = fake_tap  # type: ignore[method-assign]
    task._random_delay = fake_delay  # type: ignore[method-assign]

    ctx, _events = _fake_ctx("官服 alice@163.com", "netease-445566")
    asyncio.run(task._ensure_selected_account(ctx, TaskControl(), SimpleNamespace(expires_at=9e9)))

    assert [action for _pt, action in taps] == ["open_account_dropdown", "select_login_account"]
    assert taps[1][0].y == 668
