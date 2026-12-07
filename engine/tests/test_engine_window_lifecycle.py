from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.engine import AutomationEngine
from config.schema import EngineConfig, WindowConfig
from core.enums import EngineStatus, TaskFinishReason
from core.models import Rect
from window.base import WindowInfo


class Window:
    def __init__(self) -> None:
        self.applied = 0
        self.restored = 0

    def find_window(self) -> WindowInfo:
        return WindowInfo(42, "Game", "Class", 1, Rect(0, 0, 1920, 1080), 1.0)

    def apply_automation_style(self, **_kwargs) -> bool:
        self.applied += 1
        return True

    def restore_automation_style(self) -> bool:
        self.restored += 1
        return True


class Writer:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def send(self, message: dict) -> None:
        self.events.append(message)


def make_engine() -> AutomationEngine:
    engine = AutomationEngine(EngineConfig(window=WindowConfig(resolution="1920x1080")))
    engine.context.window = Window()
    engine.context.input = SimpleNamespace(release_all=lambda: None)
    engine.writer = Writer()
    engine._preflight = AsyncMock(return_value=True)
    return engine


def test_task_end_disables_layout_restores_and_stops_heartbeat_apply() -> None:
    async def exercise() -> None:
        engine = make_engine()

        class Task:
            async def run(self, ctx, control):
                return TaskFinishReason.COMPLETED

        engine._task_factories = lambda: {"one": Task}
        await engine._handle_command({"type": "start_task", "task": "one"})
        await asyncio.wait_for(engine._task_runner, 1)

        assert engine.status == EngineStatus.IDLE
        assert engine.task_status == "idle"
        assert engine._window_layout_enabled is False
        assert engine.context.window.restored == 1
        applied = engine.context.window.applied
        assert applied >= 1

        await engine._ensure_window_style(engine.context.window.find_window())
        assert engine.context.window.applied == applied
        assert engine._active_task_id is None

    asyncio.run(exercise())


def test_queue_handoff_keeps_layout_active_without_restoring() -> None:
    async def exercise() -> None:
        engine = make_engine()
        handoff: list[tuple[bool, int]] = []

        class First:
            async def run(self, ctx, control):
                return TaskFinishReason.COMPLETED

        class Second:
            async def run(self, ctx, control):
                handoff.append((engine._window_layout_enabled, engine.context.window.restored))
                return TaskFinishReason.COMPLETED

        engine._task_factories = lambda: {"first": First, "second": Second}
        await engine._handle_command({"type": "start_tasks", "tasks": ["first", "second"]})
        await asyncio.wait_for(engine._task_runner, 1)
        assert handoff == [(True, 0)]

        await asyncio.wait_for(engine._task_runner, 1)
        assert engine._window_layout_enabled is False
        assert engine.context.window.restored == 1
        assert engine._task_queue == []
        assert engine.status == EngineStatus.IDLE

    asyncio.run(exercise())


def test_user_stop_restores_window_while_engine_keeps_running() -> None:
    async def exercise() -> None:
        engine = make_engine()

        class Waiting:
            async def run(self, ctx, control):
                while not control.cancelled.is_set():
                    await asyncio.sleep(0.01)
                return TaskFinishReason.USER_STOPPED

        engine._task_factories = lambda: {"one": Waiting}
        await engine._handle_command({"type": "start_task", "task": "one"})
        for _ in range(50):
            if engine.context.window.applied:
                break
            await asyncio.sleep(0.01)
        assert engine.context.window.applied >= 1

        await engine._handle_command({"type": "stop_task"})
        assert engine.status == EngineStatus.IDLE
        assert engine.task_status == "idle"
        assert engine._window_layout_enabled is False
        assert engine.context.window.restored == 1

    asyncio.run(exercise())


def test_rejected_journal_preflight_never_enables_or_applies_layout(monkeypatch) -> None:
    engine = make_engine()
    engine.context.window = Window()
    del engine._preflight
    monkeypatch.setattr("app.engine._is_engine_admin", lambda: False)
    monkeypatch.setattr("app.engine._process_elevated", lambda pid: True)

    async def exercise() -> None:
        assert await engine._preflight(for_start=True, task_name="journal") is False
        assert engine._window_layout_enabled is False
        assert engine.context.window.applied == 0
        assert engine.writer.events[-1]["type"] == "task_preflight"
        assert engine.writer.events[-1]["ok"] is False
        assert any(event["type"] == "error" and event["code"] == "ELEVATION_REQUIRED"
                   for event in engine.writer.events)

    asyncio.run(exercise())
