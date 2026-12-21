"""Lifecycle gate, watchdog, relative-mouse and stop-probe tests.

Covers the acceptance criteria that can run offline:
- stop / parent-dead rejects every input entry (counted, logged, not silent);
- watchdog triggers release_all + shutdown when the parent dies;
- ``child_stop`` IPC command records the IPC stop source;
- missing parent rejects start when the guard is enabled;
- ``move_relative`` oversized deltas are capped (never amplified);
- ``ctx.task_stop_requested`` and ``ctx.relative_mouse`` behave per contract.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from types import SimpleNamespace
from typing import Optional

import pytest

from app.engine import AutomationEngine
from config.schema import EngineConfig
from core.enums import TaskFinishReason
from input.base import InputBackend
from input.controller import InputController
from runtime.input_gate import (
    InputGate,
    SOURCE_IPC,
    SOURCE_PARENT_DEAD,
    SOURCE_UI,
    SOURCE_WATCHDOG,
)
from runtime.parent_watchdog import ParentWatchdog
from runtime.relative_mouse import RelativeMouseController
from tasks.base import TaskControl


class RecordingBackend(InputBackend):
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.relative: list[tuple[int, int]] = []

    def move_mouse(self, point) -> None:
        self.calls.append("move")

    def mouse_down(self, button: str = "left") -> None:
        self.calls.append("down")

    def mouse_up(self, button: str = "left") -> None:
        self.calls.append("up")

    def key_down(self, key: str) -> None:
        self.calls.append(f"key_down:{key}")

    def key_up(self, key: str) -> None:
        self.calls.append(f"key_up:{key}")

    def move_relative(self, dx: int, dy: int) -> None:
        self.relative.append((dx, dy))


def _gate_with_check(alive: bool) -> InputGate:
    return InputGate(parent_pid=12345, parent_alive_check=lambda _pid: alive)


def test_stop_blocks_every_input_entry_and_counts_rejections() -> None:
    gate = _gate_with_check(alive=True)
    backend = RecordingBackend()
    controller = InputController(backend, gate=gate)

    gate.request_stop("ui")
    controller.click(object())  # type: ignore[arg-type]
    controller.click_screen(object())  # type: ignore[arg-type]
    controller.press("a")
    controller.key_down("a")
    controller.mouse_down("left")

    assert backend.calls == []
    assert gate.rejected_count() == 5
    reasons = {record["reason"] for record in gate.recent_rejections()}
    assert reasons == {"stopped:ui"}


def test_parent_dead_blocks_input_and_marks_parent_dead() -> None:
    gate = _gate_with_check(alive=False)
    backend = RecordingBackend()
    controller = InputController(backend, gate=gate)

    admissible, reason = gate.admissible()
    assert admissible is False
    assert reason == f"stopped:{SOURCE_PARENT_DEAD}"

    controller.key_down("a")
    assert backend.calls == []
    assert gate.rejected_count() == 1
    assert gate.stop_source() == SOURCE_PARENT_DEAD


def test_move_relative_oversized_delta_is_capped_not_amplified() -> None:
    gate = InputGate(parent_pid=1, parent_alive_check=lambda _p: True)

    tx, ty, clamped = gate.clamp_relative(500, -300)
    assert clamped is True
    assert (tx, ty) == (gate.relative_cap_px(), -gate.relative_cap_px())

    gate.record_turn_cap((500, -300), (tx, ty))
    assert gate.turn_cap_count() == 1
    record = gate.recent_rejections()[-1]
    assert record["channel"] == "turn_cap"
    assert record["original"] == [500, -300]
    assert record["trimmed"] == [120, -120]


def test_move_relative_within_cap_is_passed_through_unchanged() -> None:
    gate = InputGate(parent_pid=1, parent_alive_check=lambda _p: True)
    tx, ty, clamped = gate.clamp_relative(40, -60)
    assert clamped is False
    assert (tx, ty) == (40, -60)


def test_watchdog_triggers_release_then_shutdown_on_parent_death() -> None:
    gate = _gate_with_check(alive=False)
    released: list[str] = []
    shutdown = threading.Event()

    def on_lost(source: str) -> None:
        released.append(source)
        shutdown.set()

    watchdog = ParentWatchdog(gate, on_lost, interval=0.02)
    watchdog.start()
    assert shutdown.wait(1.0)
    watchdog.stop()

    assert released == [SOURCE_PARENT_DEAD]
    assert gate.stopped() is True
    assert watchdog.lost_source == SOURCE_PARENT_DEAD


def test_child_stop_command_records_ipc_source_and_shuts_down() -> None:
    engine = _minimal_engine()
    engine._task_control = TaskControl()

    asyncio.run(engine._handle_command({"type": "child_stop"}))

    assert engine._gate.stop_source() == SOURCE_IPC
    assert engine._shutdown.is_set()
    # Relative mode must be forced off on the propagated stop path.
    assert engine._relative.enabled() is False


def test_missing_parent_rejects_start_when_guard_enabled(monkeypatch) -> None:
    monkeypatch.setenv("IVA_REQUIRE_PARENT_PID", "1")
    engine = _minimal_engine()
    engine._gate._parent_pid = None  # simulate an absent owning IVA/host
    errors: list[dict] = []

    class _Writer:
        async def send(self, message: dict) -> None:
            errors.append(message)

    engine.writer = _Writer()

    asyncio.run(engine._start_task("journal"))

    assert any(msg.get("code") == "TASK_PARENT_MISSING" for msg in errors)


def test_task_stop_requested_probe_and_relative_contract() -> None:
    engine = _minimal_engine()
    ctx = engine.context

    probe = getattr(ctx, "task_stop_requested", None)
    assert callable(probe)
    assert probe() is False

    rel = getattr(ctx, "relative_mouse", None)
    assert callable(rel)

    assert rel(True) is True
    assert any(m.get("enabled") is True for m in engine._relative_outbound)

    engine._gate.request_stop("ui")
    assert probe() is True
    rel(False)
    assert engine._relative.enabled() is False


def test_relative_mouse_force_off_emits_disable() -> None:
    sent: list[dict] = []
    relative = RelativeMouseController(sent)

    # Fresh controller must be off by default (idle / lobby / stop / paused).
    assert relative.enabled() is False
    assert relative.set(True) is True
    relative.force_off()
    assert relative.enabled() is False
    assert sent[-1]["enabled"] is False


def test_reset_for_new_task_reopens_only_ui_stop() -> None:
    gate = _gate_with_check(alive=True)
    backend = RecordingBackend()
    controller = InputController(backend, gate=gate)

    gate.request_stop(SOURCE_UI)
    controller.key_down("a")
    assert backend.calls == []
    assert gate.rejected_count() == 1

    assert gate.reset_for_new_task() is True
    assert gate.stopped() is False
    assert gate.stop_source() is None
    assert gate.admissible() == (True, "")
    controller.key_down("a")
    assert backend.calls == ["key_down:a"]
    # Clearing the latch keeps the rejection history for diagnostics.
    assert gate.rejected_count() == 1
    # A second reset with no latch set is a no-op.
    assert gate.reset_for_new_task() is False


@pytest.mark.parametrize("source", [SOURCE_IPC, SOURCE_WATCHDOG, SOURCE_PARENT_DEAD])
def test_reset_for_new_task_refuses_terminal_sources(source: str) -> None:
    gate = _gate_with_check(alive=True)
    backend = RecordingBackend()
    controller = InputController(backend, gate=gate)

    gate.request_stop(source)
    assert gate.reset_for_new_task() is False
    assert gate.stopped() is True
    assert gate.stop_source() == source
    controller.key_down("a")
    assert backend.calls == []


def test_start_task_rearms_gate_after_ui_stop() -> None:
    engine = _minimal_engine()
    events: list[dict] = []

    class _Writer:
        async def send(self, message: dict) -> None:
            events.append(message)

    engine.writer = _Writer()
    engine._task_factories = lambda: {"dummy": _DummyTask}
    engine._gate.request_stop(SOURCE_UI)
    assert engine.context.task_stop_requested() is True

    async def scenario() -> None:
        await engine._start_task("dummy")
        assert engine._task_runner is not None
        await engine._task_runner

    asyncio.run(scenario())

    assert engine._gate.stopped() is False
    assert engine.context.task_stop_requested() is False
    assert any(m.get("type") == "task_started" and m.get("task_id") == "dummy" for m in events)
    assert any(
        m.get("type") == "log"
        and m.get("source") == "input.gate"
        and "复位" in str(m.get("message", ""))
        for m in events
    )


def test_start_task_refuses_start_after_terminal_gate_stop() -> None:
    engine = _minimal_engine()
    events: list[dict] = []

    class _Writer:
        async def send(self, message: dict) -> None:
            events.append(message)

    engine.writer = _Writer()
    engine._task_factories = lambda: {"dummy": _DummyTask}
    engine._gate.request_stop(SOURCE_WATCHDOG)

    asyncio.run(engine._start_task("dummy"))

    assert engine._gate.stopped() is True
    assert engine._gate.stop_source() == SOURCE_WATCHDOG
    assert engine._task_runner is None
    assert any(m.get("code") == "TASK_GATE_STOPPED" for m in events)


def test_heartbeat_logs_new_gate_rejections() -> None:
    engine = AutomationEngine(EngineConfig(heartbeat_interval_seconds=0.1))
    events: list[dict] = []

    class _Writer:
        async def send(self, message: dict) -> None:
            events.append(message)

    engine.writer = _Writer()
    engine._gate.request_stop(SOURCE_UI)
    engine._gate.reject("click")

    async def scenario() -> None:
        heartbeat = asyncio.create_task(engine._heartbeat_loop())
        try:
            await asyncio.sleep(0.3)
        finally:
            heartbeat.cancel()
            with pytest.raises(asyncio.CancelledError):
                await heartbeat

    asyncio.run(scenario())

    gate_logs = [
        m for m in events
        if m.get("type") == "log" and m.get("source") == "input.gate"
    ]
    assert len(gate_logs) == 1
    assert gate_logs[0]["level"] == "warning"
    assert gate_logs[0]["data"]["rejected_inputs"] == 1
    assert gate_logs[0]["data"]["stop_source"] == SOURCE_UI


def test_journal_sendinput_backend_carries_lifecycle_gate() -> None:
    if sys.platform != "win32":
        pytest.skip("SendInput backend is Windows-only")
    from input.windows_sendinput import WindowsSendInput
    from tasks.journal_task import _gated_sendinput

    gate = _gate_with_check(alive=True)
    controller = SimpleNamespace(gate=gate)
    backend = _gated_sendinput(controller, 0)
    assert isinstance(backend, WindowsSendInput)

    gate.request_stop(SOURCE_UI)
    backend.key_down("a")
    backend.move_mouse(object())  # type: ignore[arg-type]
    assert gate.rejected_count() == 2

    assert gate.reset_for_new_task() is True
    assert gate.admissible() == (True, "")


class _DummyTask:
    async def run(self, ctx, control):
        return TaskFinishReason.COMPLETED


def _minimal_engine() -> AutomationEngine:
    engine = AutomationEngine(EngineConfig())

    class _Writer:
        async def send(self, message: dict) -> None:
            pass

    engine.writer = _Writer()

    class _Reader:
        async def messages(self):
            return
            yield  # pragma: no cover

    engine.reader = _Reader()
    return engine

