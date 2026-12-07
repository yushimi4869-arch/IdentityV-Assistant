import asyncio
import time

import pytest

from config.loader import parse_config
from core.enums import ErrorCode, TaskFinishReason
from input.windows_sendinput import ForegroundLostError
from tasks.base import TaskControl
from tasks.journal_task import JournalSettings, JournalTask, _wait_for_foreground


class FakeContext:
    def __init__(self, journal: dict | None = None) -> None:
        self.config = parse_config({"journal": journal} if journal else {})
        self.events: list[tuple[str, dict]] = []

    async def emit(self, event_type: str, **payload) -> None:
        self.events.append((event_type, payload))

    def of(self, event_type: str) -> list[dict]:
        return [payload for kind, payload in self.events if kind == event_type]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class ForegroundRuntime:
    """Tick raises ForegroundLostError; ensure_foreground recovers on demand."""

    def __init__(self, ctx, settings, *, tick_failures=1, ensure_failures=0,
                 finish_after=3) -> None:
        self.ctx = ctx
        self.settings = settings
        self.tick_failures = tick_failures
        self.ensure_failures = ensure_failures
        self.finish_after = finish_after
        self.ticks = 0
        self.ensure_calls = 0
        self.fsm_started_at = None
        self.logs: list[str] = []
        self.finished = False
        self.finish_reason = None
        self.error = None
        self.release_count = 0
        self.stop_requested = False

    def prepare(self) -> None:
        pass

    def tick(self) -> None:
        self.ticks += 1
        if self.ticks <= self.tick_failures:
            raise ForegroundLostError("目标游戏窗口不在前台；已尝试 4 次切回，仍失败")
        if self.fsm_started_at is None:
            self.fsm_started_at = time.monotonic()
        if self.finish_after and self.ticks >= self.finish_after:
            self.mark_finished("rounds")

    def ensure_foreground(self) -> None:
        self.ensure_calls += 1
        if self.ensure_calls <= self.ensure_failures:
            raise ForegroundLostError("目标游戏窗口不在前台；已尝试 4 次切回，仍失败")

    def snapshot(self) -> dict:
        return {
            "stage": "prepare", "fsm_state": "Prepare", "completed_cycles": 0,
            "difficulty": self.settings.difficulty, "sec_budget": int(self.settings.sec),
            "live_snap": self.settings.live_snap, "loop": self.settings.loop,
        }

    def mark_finished(self, reason: str, error=None) -> None:
        if not self.finished:
            self.finished = True
            self.finish_reason = reason
        if error is not None:
            self.error = error

    def request_stop(self) -> None:
        self.stop_requested = True

    def release(self) -> None:
        self.release_count += 1

    def close(self) -> None:
        self.release()

    def _say(self, message: str) -> None:
        self.logs.append(message)


def make_task(runtime: ForegroundRuntime, **kwargs) -> JournalTask:
    return JournalTask(runtime_factory=lambda ctx, settings: runtime, **kwargs)


async def run_task(task: JournalTask, ctx: FakeContext, control=None,
                   timeout: float = 3.0):
    return await asyncio.wait_for(task.run(ctx, control or TaskControl()), timeout)


def test_foreground_wait_recovers_on_the_poll_cadence() -> None:
    timer = FakeClock()
    calls: list[float] = []

    def ensure() -> None:
        calls.append(timer.now)
        if len(calls) <= 2:
            raise ForegroundLostError("still lost")

    assert _wait_for_foreground(
        ensure, wait_sec=20, poll_sec=0.5,
        cancelled=lambda: False, stopped=lambda: False,
        clock=timer.clock, sleep=timer.sleep,
    ) is True
    assert calls == pytest.approx([0.5, 1.0, 1.5], abs=0.01)


def test_foreground_wait_times_out_with_a_twenty_second_budget() -> None:
    timer = FakeClock()
    calls: list[float] = []

    def ensure() -> None:
        calls.append(timer.now)
        raise ForegroundLostError("still lost")

    assert _wait_for_foreground(
        ensure, wait_sec=20, poll_sec=0.5,
        cancelled=lambda: False, stopped=lambda: False,
        clock=timer.clock, sleep=timer.sleep,
    ) is False
    assert timer.now >= 20
    assert len(calls) == 39          # 0.5 … 19.5, then the deadline wins


def test_foreground_wait_zero_disables_the_wait() -> None:
    timer = FakeClock()
    assert _wait_for_foreground(
        lambda: pytest.fail("must not retry"),
        wait_sec=0, poll_sec=0.5,
        cancelled=lambda: False, stopped=lambda: False,
        clock=timer.clock, sleep=timer.sleep,
    ) is False


def test_startup_foreground_wait_recovers_and_the_task_continues() -> None:
    async def exercise():
        ctx = FakeContext({"foreground_wait_sec": 0.2, "foreground_wait_poll_sec": 0.05})
        runtime = ForegroundRuntime(ctx, JournalSettings.from_config(ctx.config),
                                    tick_failures=1, ensure_failures=2, finish_after=4)
        result = await run_task(make_task(runtime), ctx)
        return result, runtime, ctx

    result, runtime, ctx = asyncio.run(exercise())
    assert result is TaskFinishReason.COMPLETED
    assert runtime.ensure_calls == 3
    assert runtime.ticks >= 4
    assert any("最多等待 0.2s" in line for line in runtime.logs)
    assert not ctx.of("error")


def test_startup_foreground_timeout_reports_input_failed_with_20s_message() -> None:
    timer = FakeClock()

    async def exercise():
        ctx = FakeContext({"foreground_wait_sec": 20, "foreground_wait_poll_sec": 0.5})
        runtime = ForegroundRuntime(ctx, JournalSettings.from_config(ctx.config),
                                    tick_failures=10_000, ensure_failures=10_000)
        task = make_task(runtime, clock=timer.clock, sleep=timer.sleep)
        result = await run_task(task, ctx)
        return result, ctx, runtime

    result, ctx, runtime = asyncio.run(exercise())
    assert result is TaskFinishReason.ENGINE_ERROR
    error = ctx.of("error")[0]
    assert error["code"] == ErrorCode.INPUT_FAILED.value
    assert "等待 20s" in error["message"]
    assert timer.now >= 20


def test_foreground_wait_zero_falls_back_to_immediate_failure() -> None:
    async def exercise():
        ctx = FakeContext({"foreground_wait_sec": 0})
        runtime = ForegroundRuntime(ctx, JournalSettings.from_config(ctx.config),
                                    tick_failures=10_000, ensure_failures=10_000)
        started = time.monotonic()
        result = await run_task(make_task(runtime), ctx)
        return result, ctx, runtime, time.monotonic() - started

    result, ctx, runtime, elapsed = asyncio.run(exercise())
    assert result is TaskFinishReason.ENGINE_ERROR
    # Pre-change tick errors went through the generic catch and reported
    # ENGINE_CRASHED; wait=0 must preserve that exact path and message.
    error = ctx.of("error")[0]
    assert error["code"] == ErrorCode.ENGINE_CRASHED.value
    assert "已尝试 4 次切回" in error["message"]
    assert runtime.ensure_calls == 0
    assert not any("最多等待" in line for line in runtime.logs)
    assert elapsed < 0.5


def test_foreground_loss_after_the_startup_window_keeps_old_behavior() -> None:
    async def exercise():
        ctx = FakeContext({"foreground_wait_sec": 20})
        runtime = ForegroundRuntime(ctx, JournalSettings.from_config(ctx.config),
                                    tick_failures=10_000, ensure_failures=10_000)
        runtime.fsm_started_at = time.monotonic() - 25
        started = time.monotonic()
        result = await run_task(make_task(runtime), ctx)
        return result, ctx, runtime, time.monotonic() - started

    result, ctx, runtime, elapsed = asyncio.run(exercise())
    assert result is TaskFinishReason.ENGINE_ERROR
    assert ctx.of("error")[0]["code"] == ErrorCode.ENGINE_CRASHED.value
    assert runtime.ensure_calls == 0
    assert not any("最多等待" in line for line in runtime.logs)
    assert elapsed < 0.5


def test_cancel_during_foreground_wait_returns_user_stopped_immediately() -> None:
    async def exercise():
        ctx = FakeContext({"foreground_wait_sec": 1.0, "foreground_wait_poll_sec": 0.1})
        control = TaskControl()
        runtime = ForegroundRuntime(ctx, JournalSettings.from_config(ctx.config),
                                    tick_failures=10_000, ensure_failures=10_000)
        task = make_task(runtime)
        run = asyncio.create_task(task.run(ctx, control))
        deadline = time.monotonic() + 1.0
        while runtime.ensure_calls < 1:
            if time.monotonic() > deadline:
                raise AssertionError("foreground wait did not start")
            await asyncio.sleep(0.01)
        cancelled_at = time.monotonic()
        control.cancel()
        result = await asyncio.wait_for(run, 1.0)
        return result, time.monotonic() - cancelled_at, runtime

    result, elapsed, runtime = asyncio.run(exercise())
    assert result is TaskFinishReason.USER_STOPPED
    assert elapsed < 0.3
    assert runtime.stop_requested
