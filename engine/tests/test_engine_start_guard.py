from __future__ import annotations

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from app import engine as engine_module
from app.engine import AutomationEngine, acquire_single_instance_guard
from config.schema import EngineConfig, WindowConfig
from core.enums import EngineStatus, TaskFinishReason
from core.models import Rect
from tasks.base import TaskControl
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


def test_stale_idle_runner_is_cancelled_and_start_succeeds() -> None:
    async def exercise() -> None:
        engine = make_engine()
        cancelled = asyncio.Event()

        async def stale(ctx, control):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
            return TaskFinishReason.USER_STOPPED

        class Fast:
            async def run(self, ctx, control):
                return TaskFinishReason.COMPLETED

        engine._task_factories = lambda: {"journal": Fast}
        engine.status, engine.task_status = EngineStatus.IDLE, "idle"
        engine._task_control = TaskControl()
        engine._active_task_id = "journal"
        engine._task_runner = asyncio.create_task(stale(engine.context, engine._task_control))
        await asyncio.sleep(0)

        await engine._handle_command({"type": "start_task", "task": "journal"})
        assert cancelled.is_set()
        assert not any(
            event["type"] == "error" and event["code"] == "TASK_ALREADY_RUNNING"
            for event in engine.writer.events
        )
        await asyncio.wait_for(engine._task_runner, 1)
        assert engine.status == EngineStatus.IDLE
        assert any(
            event["type"] == "task_started" and event.get("task_id") == "journal"
            for event in engine.writer.events
        )

    asyncio.run(exercise())


def test_second_start_while_running_reports_the_task_name() -> None:
    async def exercise() -> None:
        engine = make_engine()

        class Waiting:
            async def run(self, ctx, control):
                await control.cancelled.wait()
                return TaskFinishReason.USER_STOPPED

        engine._task_factories = lambda: {"journal": Waiting}
        await engine._handle_command({"type": "start_task", "task": "journal"})
        assert engine.status == EngineStatus.RUNNING
        await engine._handle_command({"type": "start_task", "task": "journal"})
        error = engine.writer.events[-1]
        assert error["type"] == "error"
        assert error["code"] == "TASK_ALREADY_RUNNING"
        assert "journal" in error["message"]
        assert not engine._task_runner.done()

        engine._task_control.cancel()
        with suppress(asyncio.CancelledError):
            await engine._task_runner

    asyncio.run(exercise())


def test_unknown_task_is_rejected_before_preflight() -> None:
    async def exercise() -> None:
        engine = make_engine()
        await engine._handle_command({"type": "start_task", "task": "not_a_task"})
        error = engine.writer.events[-1]
        assert error["type"] == "error"
        assert error["code"] == "TASK_UNKNOWN"
        engine._preflight.assert_not_awaited()

    asyncio.run(exercise())


def test_single_instance_guard_rejects_the_second_call(monkeypatch) -> None:
    # A live user engine owns the production mutex, so isolate this test with a
    # unique per-run name; the two-call assertion keeps the same meaning.
    monkeypatch.setattr(
        engine_module,
        "_SINGLE_INSTANCE_MUTEX",
        rf"Local\IVA-guard-test-{uuid4().hex}",
    )
    assert acquire_single_instance_guard() is True
    assert acquire_single_instance_guard() is False


def test_stale_runner_does_not_block_a_task_queue_start() -> None:
    async def exercise() -> None:
        engine = make_engine()
        cancelled = asyncio.Event()

        async def stale(ctx, control):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
            return TaskFinishReason.USER_STOPPED

        class Fast:
            async def run(self, ctx, control):
                return TaskFinishReason.COMPLETED

        engine._task_factories = lambda: {"journal": Fast, "login_lobby": Fast}
        engine.status, engine.task_status = EngineStatus.IDLE, "idle"
        engine._task_control = TaskControl()
        engine._active_task_id = "journal"
        engine._task_runner = asyncio.create_task(stale(engine.context, engine._task_control))
        await asyncio.sleep(0)

        await engine._handle_command(
            {"type": "start_tasks", "tasks": ["journal", "login_lobby"]})
        assert cancelled.is_set()
        await asyncio.wait_for(engine._task_runner, 1)
        await asyncio.wait_for(engine._task_runner, 1)
        assert [
            event.get("task_id") for event in engine.writer.events
            if event["type"] == "task_started"
        ] == ["journal", "login_lobby"]

    asyncio.run(exercise())


def test_start_after_task_finished_succeeds_again() -> None:
    async def exercise() -> None:
        engine = make_engine()

        class Fast:
            async def run(self, ctx, control):
                return TaskFinishReason.COMPLETED

        engine._task_factories = lambda: {"one": Fast}
        await engine._handle_command({"type": "start_task", "task": "one"})
        await asyncio.wait_for(engine._task_runner, 1)
        assert engine.status == EngineStatus.IDLE
        assert engine._task_control is None

        await engine._handle_command({"type": "start_task", "task": "one"})
        await asyncio.wait_for(engine._task_runner, 1)
        assert engine.status == EngineStatus.IDLE
        assert len([
            event for event in engine.writer.events
            if event["type"] == "task_started" and event.get("task_id") == "one"
        ]) == 2

    asyncio.run(exercise())

