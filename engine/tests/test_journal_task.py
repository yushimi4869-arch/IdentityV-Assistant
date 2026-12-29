import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

import app.engine as engine_module
from app.engine import AutomationEngine
from app.journal_adapters import JournalResolutionError, JournalWindowLost
from capture.base import Frame
from config.loader import parse_config
from core.enums import ErrorCode, TaskFinishReason
from core.models import Rect
from tasks.base import TaskControl
from tasks.journal_task import (
    IdvAutoJournalRuntime,
    IdvAutoLoader,
    JournalSettings,
    JournalTask,
    load_idv_auto,
)
from window.base import WindowInfo


# ------------------------------------------------------------------ fixtures

class FakeContext:
    def __init__(self, journal: dict | None = None) -> None:
        self.config = parse_config({"journal": journal} if journal else {})
        self.events: list[tuple[str, dict]] = []
        self.input = SimpleNamespace(release_all=lambda: None)

    async def emit(self, event_type: str, **payload) -> None:
        self.events.append((event_type, payload))

    def of(self, event_type: str) -> list[dict]:
        return [payload for kind, payload in self.events if kind == event_type]


class FakeRuntime:
    def __init__(self, ctx, settings, *, tick_delay=0.01, finishes_after=None,
                 cycles_per_tick=0, noisy=False, raise_after=None,
                 prepare_error=None, metrics=None) -> None:
        self.ctx = ctx
        self.settings = settings
        self.tick_delay = tick_delay
        self.finishes_after = finishes_after
        self.cycles_per_tick = cycles_per_tick
        self.noisy = noisy
        self.raise_after = raise_after
        self.prepare_error = prepare_error
        self.metrics = dict(metrics) if metrics is not None else None
        self.ticks = 0
        self.completed_cycles = 0
        self.release_count = 0
        self.release_times: list[float] = []
        self.fsm_state = "Prepare"
        self.stage = "prepare"
        self.finished = False
        self.finish_reason = None
        self.error = None

    def prepare(self) -> None:
        if self.prepare_error:
            raise self.prepare_error

    def tick(self) -> None:
        if self.raise_after is not None and self.ticks >= self.raise_after:
            raise RuntimeError("fake fsm exploded")
        self.ticks += 1
        if self.noisy:
            print("fsm-noise")
        if self.ticks >= 2:
            self.fsm_state, self.stage = "Explore", "playing"
        if self.cycles_per_tick and self.ticks >= 2:
            self.completed_cycles = (self.ticks - 1) // self.cycles_per_tick
        if self.finishes_after is not None and self.ticks >= self.finishes_after:
            self.mark_finished("rounds")
        time.sleep(self.tick_delay)

    def snapshot(self) -> dict:
        data = {
            "stage": self.stage, "fsm_state": self.fsm_state,
            "completed_cycles": self.completed_cycles, "blocked_actions": 0,
            "difficulty": self.settings.difficulty, "sec_budget": int(self.settings.sec),
            "live_snap": self.settings.live_snap, "loop": self.settings.loop,
        }
        if self.metrics is not None:
            data.update(self.metrics)
        return data

    def mark_finished(self, reason: str, error=None) -> None:
        if not self.finished:
            self.finished = True
            self.finish_reason = reason
        if error is not None:
            self.error = error

    def request_stop(self) -> None:
        pass

    def release(self) -> None:
        self.release_count += 1
        self.release_times.append(time.monotonic())

    def close(self) -> None:
        self.release()

    def _say(self, message: str) -> None:
        print(message)


class _NoopDailyRunner:
    """journal_checkin 默认开启后，与日常签到无关的用例用空跑桩避免真起 OCR。"""

    async def run(self):
        return []


def make_task(runtime: FakeRuntime) -> JournalTask:
    return JournalTask(
        runtime_factory=lambda ctx, settings: runtime,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
    )


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.01)


# -------------------------------------------------------------- settings

def test_journal_settings_defaults_and_tolerant_parsing() -> None:
    assert JournalSettings.from_config(parse_config({})) == JournalSettings()
    settings = JournalSettings.from_config(parse_config({"journal": {
        "sec": 120, "loop": 3, "difficulty": "新手", "live_snap": True}}))
    assert (settings.sec, settings.loop, settings.difficulty, settings.live_snap) == (120.0, 3, "S0", True)
    clamped = JournalSettings.from_config(parse_config({"journal": {
        "sec": "oops", "loop": 99, "stage": "unknown", "difficulty": "nightmare"}}))
    assert (clamped.sec, clamped.loop, clamped.stage, clamped.difficulty) == (0.0, 99, "limited", "S1")


def test_journal_task_is_registered_with_the_engine() -> None:
    factories = AutomationEngine._task_factories()
    assert factories["journal"] is JournalTask


# ---------------------------------------------------------------- runtime

def test_stdout_is_protocol_only_while_fsm_thread_prints(capsys) -> None:
    async def exercise():
        ctx = FakeContext()
        runtime = FakeRuntime(ctx, JournalSettings(), finishes_after=6, noisy=True)
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3)

    assert asyncio.run(exercise()) is TaskFinishReason.COMPLETED
    captured = capsys.readouterr()
    assert "fsm-noise" not in captured.out
    assert "fsm-noise" in captured.err


def test_pause_releases_keys_at_tick_boundary_and_resume_continues() -> None:
    async def exercise():
        ctx = FakeContext()
        control = TaskControl()
        runtime = FakeRuntime(ctx, JournalSettings(), tick_delay=0.02, finishes_after=10)
        task = make_task(runtime)
        run = asyncio.create_task(task.run(ctx, control))
        await _wait_until(lambda: runtime.ticks >= 2)
        control.pause()
        await asyncio.sleep(0.15)
        assert runtime.release_count >= 1
        paused_ticks = runtime.ticks
        await asyncio.sleep(0.15)
        assert runtime.ticks - paused_ticks <= 1      # no steady ticking while paused
        control.resume()
        return await asyncio.wait_for(run, 3)

    assert asyncio.run(exercise()) is TaskFinishReason.COMPLETED


def test_cancel_returns_user_stopped_and_releases_keys() -> None:
    async def exercise():
        ctx = FakeContext()
        control = TaskControl()
        runtime = FakeRuntime(ctx, JournalSettings())
        task = make_task(runtime)
        run = asyncio.create_task(task.run(ctx, control))
        await _wait_until(lambda: runtime.ticks >= 2)
        control.cancel()
        return await asyncio.wait_for(run, 3), runtime

    result, runtime = asyncio.run(exercise())
    assert result is TaskFinishReason.USER_STOPPED
    assert runtime.release_count >= 1
    assert not runtime.finished or runtime.finish_reason != "rounds"


def test_sec_budget_ends_the_session_as_completed() -> None:
    async def exercise():
        ctx = FakeContext({"sec": 0.5})
        runtime = FakeRuntime(ctx, JournalSettings.from_config(ctx.config), tick_delay=0.02)
        task = make_task(runtime)
        started = time.monotonic()
        result = await asyncio.wait_for(task.run(ctx, TaskControl()), 2)
        return result, time.monotonic() - started

    result, elapsed = asyncio.run(exercise())
    assert result is TaskFinishReason.COMPLETED
    assert elapsed < 1.5


def test_loop_limit_stops_after_requested_rounds() -> None:
    async def exercise():
        ctx = FakeContext({"loop": 2})
        runtime = FakeRuntime(ctx, JournalSettings.from_config(ctx.config),
                              tick_delay=0.01, cycles_per_tick=1)
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3), runtime

    result, runtime = asyncio.run(exercise())
    assert result is TaskFinishReason.COMPLETED
    assert runtime.completed_cycles >= 2


def test_progress_events_carry_stage_and_journal_metrics() -> None:
    async def exercise():
        ctx = FakeContext({"sec": 300, "loop": 1, "live_snap": False})
        runtime = FakeRuntime(ctx, JournalSettings.from_config(ctx.config), finishes_after=5)
        task = make_task(runtime)
        await asyncio.wait_for(task.run(ctx, TaskControl()), 3)
        return ctx

    ctx = asyncio.run(exercise())
    progress = ctx.of("task_progress")
    assert any(p["stage"] == "playing" and p["fsm_state"] == "Explore" for p in progress)
    assert all(p["difficulty"] == "S0" and p["sec_budget"] == 300 for p in progress)
    assert progress[-1]["final"] is True


def test_progress_events_pass_through_five_run_metrics() -> None:
    metrics = {
        "bag_value": 25000, "purple_confirmed": 2, "purple_max": 2,
        "muse_done": True, "evac_remain_sec": 132.5,
    }

    async def exercise():
        ctx = FakeContext({"sec": 300})
        runtime = FakeRuntime(ctx, JournalSettings.from_config(ctx.config),
                              finishes_after=5, metrics=metrics)
        task = make_task(runtime)
        await asyncio.wait_for(task.run(ctx, TaskControl()), 3)
        return ctx

    ctx = asyncio.run(exercise())
    progress = ctx.of("task_progress")
    assert progress
    for payload in progress:
        assert payload["bag_value"] == 25000
        assert payload["purple_confirmed"] == 2
        assert payload["purple_max"] == 2
        assert payload["muse_done"] is True
        assert payload["evac_remain_sec"] == 132.5


def test_progress_events_tolerate_missing_run_metrics_without_raising() -> None:
    async def exercise():
        ctx = FakeContext({"sec": 300})
        runtime = FakeRuntime(ctx, JournalSettings.from_config(ctx.config),
                              finishes_after=3)
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3), ctx

    result, ctx = asyncio.run(exercise())
    assert result is TaskFinishReason.COMPLETED
    progress = ctx.of("task_progress")
    assert progress
    for payload in progress:
        assert payload["bag_value"] == 0
        assert payload["purple_confirmed"] == 0
        assert payload["purple_max"] == 2
        assert payload["muse_done"] is False
        assert payload["evac_remain_sec"] is None


def test_runtime_metrics_read_vendored_controller_fields(monkeypatch) -> None:
    modules = load_idv_auto()
    runtime = IdvAutoJournalRuntime(SimpleNamespace(), JournalSettings())
    runtime.modules = SimpleNamespace(loader=modules.loader)
    route = modules.loader.load("idv_auto.core.global_route")
    controller = SimpleNamespace(
        _bag_peak=25000, _purple_looted=2, purple_chest_max=2, _muse_done=True,
        _raid_deadline_at=1132.5, clock=lambda: 1000.0)
    monkeypatch.setattr(route, "_CONTROLLER", controller)
    assert runtime._progress_metrics() == {
        "bag_value": 25000, "purple_confirmed": 2, "purple_max": 2,
        "muse_done": True, "evac_remain_sec": 132.5,
    }

    class ExplodingController:
        def __getattr__(self, name):
            raise RuntimeError("metric attribute exploded")

    monkeypatch.setattr(route, "_CONTROLLER", ExplodingController())
    assert runtime._progress_metrics() == {
        "bag_value": 0, "purple_confirmed": 0, "purple_max": 2,
        "muse_done": False, "evac_remain_sec": None,
    }


def test_runtime_error_becomes_engine_error_with_error_event() -> None:
    async def exercise():
        ctx = FakeContext()
        runtime = FakeRuntime(ctx, JournalSettings(), raise_after=1)
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3), ctx

    result, ctx = asyncio.run(exercise())
    assert result is TaskFinishReason.ENGINE_ERROR
    errors = ctx.of("error")
    assert errors and errors[0]["code"] == ErrorCode.ENGINE_CRASHED.value
    assert errors[0]["recoverable"] is False


@pytest.mark.parametrize("error,expected", [
    (JournalResolutionError("1600x900"), ErrorCode.RESOLUTION_UNSUPPORTED),
    (JournalWindowLost("gone"), None),
])
def test_prepare_failures_are_reported(error, expected) -> None:
    async def exercise():
        ctx = FakeContext()
        runtime = FakeRuntime(ctx, JournalSettings(), prepare_error=error)
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3), ctx

    result, ctx = asyncio.run(exercise())
    if expected is None:
        assert result is TaskFinishReason.WINDOW_LOST
    else:
        assert result is TaskFinishReason.ENGINE_ERROR
        assert ctx.of("error")[0]["code"] == expected.value


# ------------------------------------------------------ preflight / loader

class StaticWindow:
    def __init__(self, window: WindowInfo | None) -> None:
        self.window = window

    def find_window(self) -> WindowInfo | None:
        return self.window


class StaticCapture:
    backend_name = "fake"
    last_error = None
    calls = 0

    def capture(self, region: Rect, hwnd: int) -> Frame:
        self.calls += 1
        return Frame.from_image(np.zeros((1080, 1920, 3), np.uint8), "fake")


def preflight_window(resolution: str = "1920x1080") -> WindowInfo:
    width, height = (int(x) for x in resolution.split("x"))
    return WindowInfo(hwnd=123, title="第五人格", class_name="UnityHWND", process_id=456,
                      client_rect=Rect(0, 0, width, height), dpi_scale=1.0,
                      process_name="dwrg.exe", is_foreground=True)


def make_preflight_engine(resolution: str = "1920x1080", *, client: str | None = None) -> tuple[AutomationEngine, list[tuple[str, dict]]]:
    engine = AutomationEngine(parse_config({"game_window": {"resolution": resolution}}))
    events: list[tuple[str, dict]] = []
    async def emit(event_type: str, **payload) -> None:
        events.append((event_type, payload))
    engine.emit = emit
    engine._ensure_window_style = AsyncMock(return_value=None)
    engine.context.window = StaticWindow(preflight_window(client or resolution))
    engine.context.capture = StaticCapture()
    return engine, events


def test_preflight_blocks_elevated_game_for_non_admin_engine(monkeypatch) -> None:
    monkeypatch.setattr(engine_module, "_is_engine_admin", lambda: False)
    monkeypatch.setattr(engine_module, "_process_elevated", lambda pid: True)

    async def exercise():
        engine, events = make_preflight_engine()
        ok = await engine._preflight(task_name="journal")
        return ok, events

    ok, events = asyncio.run(exercise())
    assert ok is False
    error = next(payload for kind, payload in events if kind == "error")
    assert error["code"] == ErrorCode.ELEVATION_REQUIRED.value
    assert error["recoverable"] is False
    assert error["details"]["engine_admin"] is False
    assert "管理员" in error["message"]
    preflight = next(payload for kind, payload in events if kind == "task_preflight")
    assert preflight["code"] == "elevation_required"


def test_preflight_blocks_non_1080_journal_grid(monkeypatch) -> None:
    monkeypatch.setattr(engine_module, "_is_engine_admin", lambda: True)
    monkeypatch.setattr(engine_module, "_process_elevated", lambda pid: True)

    async def exercise():
        engine, events = make_preflight_engine("1600x900")
        ok = await engine._preflight(task_name="journal")
        return ok, events

    ok, events = asyncio.run(exercise())
    assert ok is False
    error = next(payload for kind, payload in events if kind == "error")
    assert error["code"] == ErrorCode.RESOLUTION_UNSUPPORTED.value
    assert error["details"] == {"configured": "1600x900", "actual": "1600x900"}


def test_preflight_passes_journal_when_admin_and_1920(monkeypatch) -> None:
    monkeypatch.setattr(engine_module, "_is_engine_admin", lambda: True)
    monkeypatch.setattr(engine_module, "_process_elevated", lambda pid: True)

    async def exercise():
        engine, events = make_preflight_engine()
        ok = await engine._preflight(task_name="journal")
        return ok, events, engine

    ok, events, engine = asyncio.run(exercise())
    assert ok is True
    assert engine.context.capture.calls == 1
    assert next(payload for kind, payload in events if kind == "task_preflight")["code"] == "ready"


def test_loader_isolates_vendored_modules_from_engine_packages() -> None:
    modules = load_idv_auto()
    assert modules.config.__name__ == "idv_auto.config"
    assert modules.states.__name__ == "idv_auto.tasks.states"
    assert modules.config.PC_CLIENT_SIZE == (1920, 1080)
    assert len(modules.states.ALL) >= 10
    import config as engine_config_package
    assert engine_config_package.__name__ == "config"
    assert hasattr(engine_config_package, "loader")
    assert IdvAutoLoader is not None


class RecordingRuntime(FakeRuntime):
    """Fake runtime that captures journal-file lines instead of printing."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.say_messages: list[str] = []
        self.close_called = False

    def _say(self, message: str) -> None:
        self.say_messages.append(message)

    def close(self) -> None:
        self.close_called = True
        self.release()




def test_sell_runner_triggers_on_round_increase_and_payload_carries_status(monkeypatch) -> None:
    import tasks.journal_task as journal_module

    sold: list[int] = []

    class FakeSellRunner:
        def __init__(self, driver, settings) -> None:
            self.last_status = "skipped"

        async def run_after_settle(self, cycles: int) -> str:
            sold.append(cycles)
            self.last_status = "success"
            return self.last_status

    monkeypatch.setattr(journal_module, "ChapterSellRunner", FakeSellRunner)

    async def exercise():
        ctx = FakeContext(journal={"loop": 0})
        runtime = RecordingRuntime(ctx, JournalSettings(),
                                   tick_delay=0.025, finishes_after=6, cycles_per_tick=2)
        task = make_task(runtime)
        result = await asyncio.wait_for(task.run(ctx, TaskControl()), 3)
        return result, task, ctx

    result, task, ctx = asyncio.run(exercise())
    assert result is TaskFinishReason.COMPLETED
    assert sold, "run_after_settle should run after a settled round"
    progress = ctx.of("task_progress")
    assert progress
    assert all("sell_chapter" in p for p in progress)
    assert progress[-1]["sell_chapter"] == "success"


def test_runtime_say_on_main_thread_redirects_stdout_to_stderr(capsys) -> None:
    runtime = IdvAutoJournalRuntime.__new__(IdvAutoJournalRuntime)
    runtime.journal_ctx = SimpleNamespace(log=lambda msg: print(msg))
    runtime._say("journal 结束：completed")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "journal 结束：completed" in captured.err


def test_journal_post_3_match_hook_respects_match_threshold(monkeypatch, tmp_path) -> None:
    import tasks.journal_task as journal_module
    from tasks.login_routine import LoginRoutineState

    calls: list[bool] = []
    monkeypatch.setattr(
        journal_module.LoginRoutineState,
        "load",
        classmethod(lambda cls: LoginRoutineState(tmp_path / "state.json")),
    )

    class FakeBattleRunner:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            calls.append(return_home)
            return SimpleNamespace(status="done", message="ok")

    monkeypatch.setattr(journal_module, "LoginRoutineRunner", FakeBattleRunner)

    async def exercise(cycles_per_tick: int, finishes_after: int):
        state_file = tmp_path / "state.json"
        if state_file.exists():
            state_file.unlink()
        ctx = FakeContext(journal={"loop": 0})
        runtime = RecordingRuntime(
            ctx,
            JournalSettings(),
            tick_delay=0.01,
            finishes_after=finishes_after,
            cycles_per_tick=cycles_per_tick,
        )
        task = make_task(runtime)
        return await asyncio.wait_for(task.run(ctx, TaskControl()), 3)

    assert asyncio.run(exercise(2, 6)) is TaskFinishReason.COMPLETED
    assert calls == []
    assert asyncio.run(exercise(1, 4)) is TaskFinishReason.COMPLETED
    assert calls == [True]


def test_detect_disconnect_button_and_runtime_recovery() -> None:
    import numpy as np
    from core.models import Rect
    from tasks.journal_task import detect_disconnect_button
    from vision.ocr import OcrResult

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    fake_ocr = SimpleNamespace(
        read_text=lambda _crop: [
            OcrResult("您与服务器已失去连接，请返回登录界面重新连接", 0.98, Rect(120, 90, 900, 40)),
            OcrResult("重新连接", 0.99, Rect(496, 175, 160, 44)),
        ]
    )
    pt = detect_disconnect_button(frame, ocr=fake_ocr)
    assert pt is not None
    assert 940.0 <= pt[0] <= 980.0
    assert 550.0 <= pt[1] <= 580.0

    clean_ocr = SimpleNamespace(read_text=lambda _crop: [OcrResult("倒计时08:15", 0.99, Rect(40, 10, 120, 30))])
    assert detect_disconnect_button(frame, ocr=clean_ocr) is None


def test_journal_task_reconnects_after_disconnect_and_respects_cap() -> None:
    ctx = FakeContext(journal={"loop": 3, "disconnect_max_reconnects": 2, "journal_checkin": True})
    daily_calls: list[bool] = []
    reconnect_pts: list[tuple[float, float] | None] = []
    runs: list[JournalSettings] = []

    class FakeDailyRunner:
        async def run(self):
            daily_calls.append(True)
            return []

    class DisconnectingRuntime:
        def __init__(self, c, settings: JournalSettings, idx: int) -> None:
            self.ctx = c
            self.settings = settings
            self.idx = idx
            self.finish_reason: str | None = None
            self.disconnect_point = (960.0, 560.0)
            self._ticks = 0

        def prepare(self) -> None:
            return None

        def tick(self) -> None:
            self._ticks += 1
            if self.idx == 0 and self._ticks >= 2:
                self.finish_reason = "disconnected"
            elif self.idx == 1 and self._ticks >= 2:
                self.finish_reason = "rounds"

        def snapshot(self) -> dict[str, object]:
            return {
                "stage": "explore",
                "fsm_state": "Explore",
                "completed_cycles": 1 if self.idx == 0 else self.settings.loop,
                "blocked_actions": 0,
            }

        def request_stop(self) -> None:
            if self.finish_reason is None:
                self.finish_reason = "stopped"

        def release(self) -> None:
            return None

        def close(self) -> None:
            return None

        def _say(self, _m: str) -> None:
            return None

    def factory(c, settings: JournalSettings):
        idx = len(runs)
        runs.append(settings)
        return DisconnectingRuntime(c, settings, idx)

    task = JournalTask(
        runtime_factory=factory,
        reconnect_handler=lambda _c, _ctrl, pt: reconnect_pts.append(pt),
        daily_runner_factory=lambda _c, _ctrl, _dl: FakeDailyRunner(),
    )
    res = asyncio.run(asyncio.wait_for(task.run(ctx, TaskControl()), 5))
    assert res is TaskFinishReason.COMPLETED
    assert daily_calls == [True]
    assert reconnect_pts == [(960.0, 560.0)]
    assert [r.loop for r in runs] == [3, 2]
    assert task.cycles == 3

    ctx_cap = FakeContext(journal={"loop": 2, "disconnect_max_reconnects": 0})
    cap_task = JournalTask(
        runtime_factory=lambda c, s: DisconnectingRuntime(c, s, 0),
        reconnect_handler=lambda _c, _ctrl, _pt: None,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
    )
    assert asyncio.run(asyncio.wait_for(cap_task.run(ctx_cap, TaskControl()), 5)) is TaskFinishReason.ENGINE_ERROR


def test_cross_midnight_rollover_increments_cycles_and_records_every_round(tmp_path) -> None:
    def _build_runtime(*, fix_enabled: bool, use_ctx_rounds: bool):
        settings = JournalSettings(cross_midnight_cycle_fix_enabled=fix_enabled)
        rt = IdvAutoJournalRuntime(SimpleNamespace(), settings)
        rt._runtime_dir = tmp_path / f"rt_{fix_enabled}_{use_ctx_rounds}"
        rt.quota = SimpleNamespace(
            day="2026-12-25",
            rounds_today=6,
            round_active=False,
            _active_round=None,
        )
        rt.journal_ctx = SimpleNamespace(
            rounds=0,
            _round_result={"outcome": "success", "value": 31000, "settle_keys": ["真相揭示"]},
            log=lambda _m: None,
        )
        rt.state_machine = SimpleNamespace(current="Prepare")
        rt._start_rounds = rt.quota.rounds_today
        rt._recorded_rounds = rt.quota.rounds_today
        rt._last_quota_day = rt.quota.day
        rt._last_rounds_today = rt.quota.rounds_today
        rt._last_ctx_rounds = rt.journal_ctx.rounds
        return rt

    def _run_round(rt, *, day: str, rounds_today: int, use_ctx_rounds: bool) -> None:
        rt.quota.day = day
        rt.quota.round_active = True
        rt.quota._active_round = {"t": f"{day}T00:00:01"}
        rt._track_round()
        rt.quota.round_active = False
        rt.quota.rounds_today = rounds_today
        if use_ctx_rounds:
            rt.journal_ctx.rounds += 1
        rt._track_round()
        rt._publish()

    # Fixed path with ctx.rounds (production tasks/states.py behavior).
    rt = _build_runtime(fix_enabled=True, use_ctx_rounds=True)
    _run_round(rt, day="2026-12-25", rounds_today=7, use_ctx_rounds=True)
    assert rt.snapshot()["completed_cycles"] == 1
    _run_round(rt, day="2026-12-26", rounds_today=1, use_ctx_rounds=True)
    assert rt.snapshot()["completed_cycles"] == 2
    _run_round(rt, day="2026-12-26", rounds_today=2, use_ctx_rounds=True)
    assert rt.snapshot()["completed_cycles"] == 3
    history = (rt._runtime_dir / "journal_history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history) == 3

    # Fixed path fallback when quota rolls over directly without ctx.rounds.
    rt_fb = _build_runtime(fix_enabled=True, use_ctx_rounds=False)
    _run_round(rt_fb, day="2026-12-25", rounds_today=7, use_ctx_rounds=False)
    _run_round(rt_fb, day="2026-12-26", rounds_today=1, use_ctx_rounds=False)
    assert rt_fb.snapshot()["completed_cycles"] == 2
    history_fb = (rt_fb._runtime_dir / "journal_history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history_fb) == 2

    # D006 rollback reproduces legacy behavior.
    rt_old = _build_runtime(fix_enabled=False, use_ctx_rounds=True)
    _run_round(rt_old, day="2026-12-25", rounds_today=7, use_ctx_rounds=True)
    assert rt_old.snapshot()["completed_cycles"] == 1
    _run_round(rt_old, day="2026-12-26", rounds_today=1, use_ctx_rounds=True)
    assert rt_old.snapshot()["completed_cycles"] == 0
    history_old = (rt_old._runtime_dir / "journal_history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history_old) == 1


def test_midrun_sell_and_claim_keep_control_resumed_and_hold_fsm(monkeypatch) -> None:
    import tasks.journal_task as journal_module

    events: list[tuple[str, int, bool, bool, int]] = []
    runtime_ref: list[RecordingRuntime] = []

    class HoldCheckingSellRunner:
        def __init__(self, driver, sell_settings) -> None:
            self.settings = sell_settings
            self.last_status = "skipped"

        async def run_after_settle(self, cycles: int) -> str:
            rt = runtime_ref[0]
            ticks_before = rt.ticks
            await asyncio.sleep(0.06)
            events.append((
                "sell", cycles, control.resumed.is_set(),
                task._cycle_pause_event.is_set(), rt.ticks - ticks_before,
            ))
            self.last_status = "success"
            return self.last_status

    class HoldCheckingBattleRunner:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            rt = runtime_ref[0]
            ticks_before = rt.ticks
            await asyncio.sleep(0.06)
            events.append((
                "claim", task.cycles, control.resumed.is_set(),
                task._cycle_pause_event.is_set(), rt.ticks - ticks_before,
            ))
            return SimpleNamespace(status="done", message="ok")

    monkeypatch.setattr(journal_module, "ChapterSellRunner", HoldCheckingSellRunner)
    monkeypatch.setattr(journal_module, "LoginRoutineRunner", HoldCheckingBattleRunner)
    monkeypatch.setattr(
        journal_module.LoginRoutineState,
        "load",
        classmethod(lambda cls: journal_module.LoginRoutineState(
            __import__("pathlib").Path(__import__("tempfile").gettempdir()) / "iva_test_hold_state.json"
        )),
    )

    ctx = FakeContext(journal={
        "loop": 3,
        "chapter_sell_enabled": True,
        "chapter_sell_interval": "every",
        "battle_claim_midrun_enabled": True,
        "battle_claim_midrun_min_matches": 2,
    })
    control = TaskControl()
    runtime = RecordingRuntime(ctx, JournalSettings.from_config(ctx.config),
                               tick_delay=0.01, cycles_per_tick=1)
    runtime_ref.append(runtime)
    task = make_task(runtime)
    res = asyncio.run(asyncio.wait_for(task.run(ctx, control), 5))
    assert res is TaskFinishReason.COMPLETED
    assert events == [
        ("sell", 1, True, True, 0),
        ("sell", 2, True, True, 0),
        ("claim", 2, True, True, 0),
    ]

    # Verify D006 opt-out battle_claim_midrun_enabled=False is wired.
    disabled_cfg = parse_config({"journal": {"battle_claim_midrun_enabled": False,
                                             "battle_claim_midrun_min_matches": 2}})
    disabled_settings = JournalSettings.from_config(disabled_cfg)
    assert disabled_settings.battle_claim_midrun_enabled is False
    assert disabled_settings.battle_claim_midrun_min_matches == 2


def test_weekly_cap_stops_pre_round_and_mid_round_cleanly() -> None:
    from tasks.journal_weekly_cap import WeeklyCapResult

    # Pre-round-1 cap already reached -> COMPLETED with 0 FSM ticks.
    ctx1 = FakeContext(journal={"loop": 5, "weekly_cap_stop_enabled": True})
    rt1 = RecordingRuntime(ctx1, JournalSettings.from_config(ctx1.config), finishes_after=5)
    t1 = JournalTask(
        runtime_factory=lambda c, s: rt1,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
        weekly_cap_checker_factory=lambda _c, _ctrl, _dl: SimpleNamespace(
            check=AsyncMock(return_value=WeeklyCapResult("reached", 42000, 42000, "full"))
        ),
    )
    assert asyncio.run(asyncio.wait_for(t1.run(ctx1, TaskControl()), 3)) is TaskFinishReason.COMPLETED
    assert rt1.ticks == 0

    # Mid-round cap reached after R1 -> holds FSM cleanly and exits COMPLETED.
    checks = [WeeklyCapResult("ok", 1438, 42000), WeeklyCapResult("reached", 42000, 42000)]

    class SeqChecker:
        async def check(self):
            return checks.pop(0)

    ctx2 = FakeContext(journal={"loop": 5, "weekly_cap_stop_enabled": True, "weekly_cap_check_every_n": 1})
    ctrl2 = TaskControl()
    rt2 = RecordingRuntime(ctx2, JournalSettings.from_config(ctx2.config),
                           tick_delay=0.01, cycles_per_tick=1)
    t2 = JournalTask(
        runtime_factory=lambda c, s: rt2,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
        weekly_cap_checker_factory=lambda _c, _ctrl, _dl: SeqChecker(),
    )
    assert asyncio.run(asyncio.wait_for(t2.run(ctx2, ctrl2), 4)) is TaskFinishReason.COMPLETED
    assert ctrl2.resumed.is_set() is True
    assert t2.cycles == 1


def test_weekly_cap_overrides_positive_loop_limit() -> None:
    from tasks.journal_weekly_cap import WeeklyCapResult

    ctx = FakeContext(journal={"loop": 2, "weekly_cap_stop_enabled": True, "weekly_cap_check_every_n": 1})
    settings = JournalSettings.from_config(ctx.config)
    assert settings.loop == 0
    assert settings.weekly_cap_stop_enabled is True

    off_ctx = FakeContext(journal={"loop": 2, "weekly_cap_stop_enabled": False})
    assert JournalSettings.from_config(off_ctx.config).loop == 2

    checks = [
        WeeklyCapResult("ok", 5926, 42000),
        WeeklyCapResult("ok", 6190, 42000),
        WeeklyCapResult("ok", 6454, 42000),
        WeeklyCapResult("reached", 42000, 42000),
    ]

    class SeqChecker:
        async def check(self):
            return checks.pop(0)

    rt = RecordingRuntime(ctx, settings, tick_delay=0.01, cycles_per_tick=1)
    task = JournalTask(
        runtime_factory=lambda c, s: rt,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
        weekly_cap_checker_factory=lambda _c, _ctrl, _dl: SeqChecker(),
    )
    assert asyncio.run(asyncio.wait_for(task.run(ctx, TaskControl()), 4)) is TaskFinishReason.COMPLETED
    assert task.cycles == 3
    assert any("忽略连续完成轮数设置（2）" in str(entry.get("message", "")) for entry in ctx.of("log"))


def test_cross_midnight_resets_claim_and_reruns_daily(monkeypatch, tmp_path) -> None:
    import json
    from datetime import date as real_date
    import tasks.journal_task as journal_module
    import tasks.login_routine as lr_module

    state_path = tmp_path / "state.json"
    clock = {"day": real_date(2026, 12, 29)}

    class FakeDate(real_date):
        @classmethod
        def today(cls):
            return clock["day"]

    def _load_state(cls):
        data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        return lr_module.LoginRoutineState(state_path, data)

    monkeypatch.setattr(journal_module, "date", FakeDate)
    monkeypatch.setattr(lr_module, "date", FakeDate)
    monkeypatch.setattr(lr_module.LoginRoutineState, "load", classmethod(_load_state))

    daily_calls: list[str] = []
    claim_calls: list[int] = []

    class FakeDaily:
        async def run(self):
            daily_calls.append(clock["day"].isoformat())
            return []

    class FakeBattle:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            claim_calls.append(task.cycles)
            st = _load_state(lr_module.LoginRoutineState)
            st.put("acc-m", "battle_stats", "done")
            return SimpleNamespace(status="done", message="ok")

    monkeypatch.setattr(journal_module, "LoginRoutineRunner", FakeBattle)

    ctx = FakeContext(journal={
        "loop": 0,
        "journal_checkin": True,
        "journal_rewards": True,
        "battle_claim_midrun_enabled": True,
        "cross_midnight_daily_refresh_enabled": True,
    })
    ctx.config = parse_config({
        "journal": ctx.config.journal.model_dump(),
        "automation": {"login_account_uuid": "acc-m"},
    })
    # Pre-seed Day 1 with 3 matches and battle_stats done
    st0 = _load_state(lr_module.LoginRoutineState)
    st0.record_match_completed("acc-m", delta=3)
    st0.put("acc-m", "battle_stats", "done")

    class MidnightRuntime(RecordingRuntime):
        def tick(self):
            super().tick()
            # Roll to Day 2 right after cycle 1 completes; keep going through cycle 4.
            if self.ticks == 1:
                clock["day"] = real_date(2026, 12, 30)
            if self.ticks >= 4:
                self.mark_finished("done")

    rt = MidnightRuntime(ctx, JournalSettings.from_config(ctx.config), tick_delay=0.02, cycles_per_tick=1)
    task = JournalTask(
        runtime_factory=lambda c, s: rt,
        daily_runner_factory=lambda _c, _ctrl, _dl: FakeDaily(),
    )
    assert asyncio.run(asyncio.wait_for(task.run(ctx, TaskControl()), 5)) is TaskFinishReason.COMPLETED
    # Initial Day 1 daily check + post-midnight Day 2 daily re-check
    assert daily_calls == ["2026-12-29", "2026-12-30"]
    # Day 2 has 3 matches (cycles 2, 3, 4); claim should NOT fire on Day 2 match 1,
    # and MUST fire once Day 2 reaches 3 matches.
    assert len(claim_calls) == 1
    assert claim_calls[0] >= 3



def test_lobby_preset_failure_aborts_before_starting_wrong_map() -> None:
    from tasks.journal_preset import PresetCheckResult

    ctx = FakeContext(journal={"loop": 3, "lobby_preset_check_enabled": True})
    rt = RecordingRuntime(ctx, JournalSettings.from_config(ctx.config), finishes_after=5)
    task = JournalTask(
        runtime_factory=lambda c, s: rt,
        daily_runner_factory=lambda _c, _ctrl, _dl: _NoopDailyRunner(),
        preset_runner_factory=lambda _c, _ctrl, _s, _dl: SimpleNamespace(
            ensure_preset=AsyncMock(
                return_value=PresetCheckResult("failed", "observed=磷光症/普通/庇佑者")
            )
        ),
    )
    res = asyncio.run(asyncio.wait_for(task.run(ctx, TaskControl()), 3))
    assert res is TaskFinishReason.ENGINE_ERROR
    assert rt.ticks == 0
    assert "磷光症" in (task.last_error_message or "")




