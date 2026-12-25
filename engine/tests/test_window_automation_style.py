from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.engine import AutomationEngine
from config.schema import EngineConfig, WindowConfig
from core.enums import TaskFinishReason
from core.models import Rect
from window.base import WindowInfo
from window.windows import WindowsWindowManager


def test_window_manager_delegates_current_options_and_restoration():
    calls = []
    manager = object.__new__(WindowsWindowManager)
    manager.config = WindowConfig()
    manager.current_hwnd = lambda: 42
    manager._style_controller = SimpleNamespace(
        apply=lambda hwnd, resolution, position, borderless=True, always_on_top=True: calls.append(
            (hwnd, resolution, position, borderless, always_on_top)) or True,
        restore=lambda: calls.append('restore') or True,
    )
    assert manager.apply_automation_style()
    manager.config = WindowConfig(resolution='1280x720', position='bottom_left')
    assert manager.apply_automation_style()
    assert manager.restore_automation_style()
    manager.config = WindowConfig(borderless_layout=True, always_on_top=False)
    assert manager.apply_automation_style()
    assert calls == [
        (42, '1600x900', 'top_right', False, True),
        (42, '1280x720', 'bottom_left', False, True),
        'restore',
        (42, '1600x900', 'top_right', True, False),
    ]
    manager.config = WindowConfig(always_on_top=False)
    assert manager.apply_automation_style(always_on_top=True)
    assert calls[-1] == (42, '1600x900', 'top_right', False, True)
    manager.current_hwnd = lambda: None
    assert not manager.apply_automation_style()
    assert len(calls) == 5


def test_child_session_env_forces_borderless_1920x1080_top_left_and_d006_opt_out(monkeypatch):
    calls = []
    manager = object.__new__(WindowsWindowManager)
    manager.config = WindowConfig(resolution="1600x900", position="top_right", borderless_layout=False, always_on_top=False)
    manager.current_hwnd = lambda: 42
    manager._style_controller = SimpleNamespace(
        apply=lambda hwnd, resolution, position, borderless=True, always_on_top=True: calls.append(
            (hwnd, resolution, position, borderless, always_on_top)) or True,
    )
    monkeypatch.setenv("IVA_IN_CHILD_SESSION", "1")
    monkeypatch.delenv("IVA_CHILD_SESSION_FORCE_BORDERLESS", raising=False)
    assert manager.apply_automation_style()
    monkeypatch.setenv("IVA_CHILD_SESSION_FORCE_BORDERLESS", "0")
    assert manager.apply_automation_style()
    assert calls == [
        (42, "1920x1080", "top_left", True, False),
        (42, "1600x900", "top_right", False, False),
    ]


@pytest.mark.parametrize("start_mode", ["diagnostic", "engine", "task"])
def test_window_layout_requires_explicit_engine_or_task_start(start_mode: str) -> None:
    heartbeat = asyncio.Event()
    task_started = asyncio.Event()

    class Writer:
        async def send(self, message: dict) -> None:
            if message["type"] == "heartbeat":
                heartbeat.set()

    class Reader:
        async def messages(self):
            await heartbeat.wait()
            assert window.applied == 0
            if start_mode == "engine":
                yield {"type": "enable_window_layout"}
                assert window.applied >= 1
            if start_mode == "task":
                yield {"type": "start_task", "task": "login_lobby"}
                await task_started.wait()
            yield {"type": "shutdown"}

    class Task:
        async def run(self, ctx, control):
            assert window.applied >= 1
            task_started.set()
            await control.cancelled.wait()
            return TaskFinishReason.USER_STOPPED

    class Window:
        applied = 0
        restored = 0

        def find_window(self) -> WindowInfo:
            return WindowInfo(42, "Game", "Class", 1, Rect(0, 0, 1920, 1080), 1.0)

        def apply_automation_style(self, **_kwargs) -> bool:
            self.applied += 1
            return True

        def restore_automation_style(self) -> bool:
            self.restored += 1
            return True

    engine = AutomationEngine(EngineConfig())
    window = Window()
    engine.writer = Writer()
    engine.reader = Reader()
    engine.context.window = window
    engine.context.capture.capture = lambda *args: SimpleNamespace(width=1920, height=1080)
    engine.context.input = SimpleNamespace(release_all=lambda: None)
    engine._task_factories = lambda: {"login_lobby": Task}

    async def run():
        await asyncio.wait_for(engine.run(), timeout=1)

    asyncio.run(run())

    assert (window.applied > 0) == (start_mode != "diagnostic")
    assert window.restored == 1
