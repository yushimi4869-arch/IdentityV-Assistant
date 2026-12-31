from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import tasks.login_routine as lr
from core.models import Rect
from tasks.base import TaskControl
from tasks.login_routine import LoginRoutineRunner, LoginRoutineState, RoutineResult, maybe_claim_daily_battle_rewards
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot


def _frame(*labels):
    items = tuple(OcrResult(label, 0.95, Rect(300 + i * 200, 300, 120, 32)) for i, label in enumerate(labels))
    return SimpleNamespace(text=build_snapshot(items))


class _FakeUi:
    def __init__(self, frames):
        self.frames = list(frames)

    async def read(self):
        return self.frames[0]

    async def wait_for(self, *labels, timeout=0):
        for _ in range(len(self.frames)):
            frame = self.frames[0]
            if frame.text.has(*labels):
                return frame
            if len(self.frames) > 1:
                self.frames.pop(0)
        return None

    async def click_reference(self, *_a, **_kw):
        if len(self.frames) > 1:
            self.frames.pop(0)
        return True

    async def click_text(self, *_a, **_kw):
        if len(self.frames) > 1:
            self.frames.pop(0)
        return True

    async def sleep(self, _s):
        return None

    async def press(self, *_a):
        return True

    async def log(self, *_a):
        return None


def _runner(ui):
    runner = SimpleNamespace(ui=ui, config=SimpleNamespace(step_timeout_sec=20))
    runner._open_season_page = lambda action: LoginRoutineRunner._open_season_page(runner, action)
    runner._select_season_tab = lambda label, fallback, action: LoginRoutineRunner._select_season_tab(
        runner, label, fallback, action
    )
    runner._claim_visible = lambda tag, max_clicks=6: LoginRoutineRunner._claim_visible(
        runner, tag, max_clicks
    )
    runner._confirm_reward = lambda: LoginRoutineRunner._confirm_reward(runner)
    runner._is_mail_overlay = lambda text: LoginRoutineRunner._is_mail_overlay(text)
    runner._dismiss_blocking_overlay = lambda frame: LoginRoutineRunner._dismiss_blocking_overlay(runner, frame)
    return runner


def test_battle_stats_does_not_false_positive_on_partial_or_zero_matches(monkeypatch) -> None:
    monkeypatch.setattr(lr, "_match_battle_templates", lambda _f: ([], 0))
    lobby = _frame("编辑大厅", "危机", "互动")
    season = _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享")

    partial_ui = _FakeUi([lobby, season, _frame("对战统计", "今日前三场战斗", "已领取", "0/3")])
    res = asyncio.run(LoginRoutineRunner._run_battle_stats(_runner(partial_ui), "battle_stats"))
    assert res.status == "not_ready"

    one_claimed_ui = _FakeUi([lobby, season, _frame("对战统计", "今日前三场战斗", "已领取")])
    res2 = asyncio.run(LoginRoutineRunner._run_battle_stats(_runner(one_claimed_ui), "battle_stats"))
    assert res2.status == "not_ready"


def test_cross_mode_counter_triggers_battle_claim_on_third_match(monkeypatch, tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(
        lr.LoginRoutineState,
        "load",
        classmethod(lambda cls: LoginRoutineState(state_path)),
    )
    # Re-load with existing file contents so calls persist across invocations.
    import json

    def _load_persisted(cls):
        data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        return LoginRoutineState(state_path, data)

    monkeypatch.setattr(lr.LoginRoutineState, "load", classmethod(_load_persisted))

    called: list[bool] = []

    class FakeRunner:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            called.append(return_home)
            st = _load_persisted(LoginRoutineState)
            st.put("acc-x", "battle_stats", "done")
            return RoutineResult("battle_stats", "done", "已领取 3 项")

    monkeypatch.setattr(lr, "LoginRoutineRunner", FakeRunner)

    async def fake_emit(*_a, **_kw):
        return None

    ctx = SimpleNamespace(
        config=SimpleNamespace(
            automation=SimpleNamespace(
                login_account_uuid="acc-x",
                login_account_name="",
                login_routine=SimpleNamespace(
                    enabled=True,
                    battle_stats=True,
                    battle_stats_after_matches=True,
                    battle_stats_min_matches=3,
                ),
            )
        ),
        emit=fake_emit,
    )
    ctrl = TaskControl()

    assert asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="blackjack")) is None
    assert asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="hunter_match")) is None
    assert called == []
    res = asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="hide_seek"))
    assert res is not None and res.status == "done"
    assert called == [True]
    # 4th match after done does not re-trigger
    assert asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="hunter_rank")) is None
    assert called == [True]


def test_battle_stats_ignores_blank_claimed_template_and_under_three_counter(monkeypatch) -> None:
    import numpy as np

    lobby = _frame("编辑大厅", "危机", "互动")
    season = _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享")

    # Even if template matching returns >= 3 claimed matches, zero OCR 已领取 must not skip.
    monkeypatch.setattr(lr, "_match_battle_templates", lambda _f: ([], 3))
    ui_tpl_only = _FakeUi([lobby, season, _frame("对战统计", "今日前三场战斗", "0/3")])
    assert asyncio.run(LoginRoutineRunner._run_battle_stats(_runner(ui_tpl_only), "battle_stats")).status == "not_ready"

    ui_no_counter = _FakeUi([lobby, season, _frame("对战统计", "今日前三场战斗")])
    assert asyncio.run(LoginRoutineRunner._run_battle_stats(_runner(ui_no_counter), "battle_stats")).status == "not_ready"

    # under_three must still block skipped_already even with 3x 已领取 (note '/' is stripped in normalized).
    monkeypatch.setattr(lr, "_match_battle_templates", lambda _f: ([], 0))
    ui_under3 = _FakeUi([lobby, season, _frame("对战统计", "今日前三场战斗", "进度1/3", "已领取", "已领取", "已领取")])
    assert asyncio.run(LoginRoutineRunner._run_battle_stats(_runner(ui_under3), "battle_stats")).status == "not_ready"

    # Real matcher must never report claimed matches from blank battle_claimed_button.png.
    blank_tpl = lr._load_battle_template("battle_claimed_button.png")
    assert blank_tpl is not None
    canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
    th, tw = blank_tpl.shape[:2]
    for idx in range(3):
        x = 200 + idx * (tw + 80)
        canvas[300:300 + th, x:x + tw] = blank_tpl
    monkeypatch.undo()
    _claim_pts, claimed_cnt = lr._match_battle_templates(SimpleNamespace(image=canvas))
    assert claimed_cnt == 0


def test_unverified_skipped_already_is_reverified_once(monkeypatch, tmp_path: Path) -> None:
    import json

    state_path = tmp_path / "state.json"

    def _load_persisted(cls):
        data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        return LoginRoutineState(state_path, data)

    monkeypatch.setattr(lr.LoginRoutineState, "load", classmethod(_load_persisted))

    # Case 1: legacy login-time skipped_already (no battle_stats_verified flag) -> re-check runs and clears to not_ready.
    seed = _load_persisted(LoginRoutineState)
    seed.put("acc-v", "battle_stats", "skipped_already")

    def _make_runner(outcome: RoutineResult):
        calls = {"n": 0}
        runner = object.__new__(LoginRoutineRunner)
        runner.account = "acc-v"
        runner.config = SimpleNamespace(enabled=True, battle_stats=True)
        runner.state = _load_persisted(LoginRoutineState)
        runner.ui = _FakeUi([_frame("编辑大厅", "危机", "互动")])

        async def _fake_run(_name: str) -> RoutineResult:
            calls["n"] += 1
            return outcome

        async def _noop() -> None:
            return None

        runner._run_battle_stats = _fake_run
        runner._return_home = _noop
        return runner, calls

    r1, c1 = _make_runner(RoutineResult("battle_stats", "not_ready", "今日对局未满3局，暂不可领取"))
    res1 = asyncio.run(r1.run_battle_stats_only())
    assert res1.status == "not_ready" and c1["n"] == 1
    assert _load_persisted(LoginRoutineState).get("acc-v", "battle_stats") == "not_ready"

    # Case 2: unverified skipped_already -> confirmed skipped_already sets verified flag; next call skips.
    seed2 = _load_persisted(LoginRoutineState)
    seed2.put("acc-v", "battle_stats", "skipped_already")
    r2, c2 = _make_runner(RoutineResult("battle_stats", "skipped_already", "今日对战奖励已领完"))
    assert asyncio.run(r2.run_battle_stats_only()).status == "skipped_already"
    assert c2["n"] == 1
    assert _load_persisted(LoginRoutineState).get_flag("acc-v", "battle_stats_verified") is True
    r3, c3 = _make_runner(RoutineResult("battle_stats", "done", "should not run"))
    assert asyncio.run(r3.run_battle_stats_only()).status == "skipped_already"
    assert c3["n"] == 0


def test_maybe_claim_rechecks_unverified_skipped_already_at_three_matches(monkeypatch, tmp_path: Path) -> None:
    import json

    state_path = tmp_path / "state.json"

    def _load_persisted(cls):
        data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        return LoginRoutineState(state_path, data)

    monkeypatch.setattr(lr.LoginRoutineState, "load", classmethod(_load_persisted))
    seed = _load_persisted(LoginRoutineState)
    seed.record_match_completed("acc-m", delta=2)
    seed.put("acc-m", "battle_stats", "skipped_already")

    called: list[bool] = []

    class FakeRunner:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            called.append(return_home)
            st = _load_persisted(LoginRoutineState)
            st.put("acc-m", "battle_stats", "skipped_already")
            st.put_flag("acc-m", "battle_stats_verified", True)
            return RoutineResult("battle_stats", "skipped_already", "今日对战奖励已领完")

    monkeypatch.setattr(lr, "LoginRoutineRunner", FakeRunner)

    async def fake_emit(*_a, **_kw):
        return None

    ctx = SimpleNamespace(
        config=SimpleNamespace(
            automation=SimpleNamespace(
                login_account_uuid="acc-m",
                login_account_name="",
                login_routine=SimpleNamespace(
                    enabled=True,
                    battle_stats=True,
                    battle_stats_after_matches=True,
                    battle_stats_min_matches=3,
                ),
            )
        ),
        emit=fake_emit,
    )
    ctrl = TaskControl()

    res = asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="blackjack"))
    assert res is not None and res.status == "skipped_already"
    assert called == [True]
    # Once verified, the 4th match skips cleanly.
    assert asyncio.run(maybe_claim_daily_battle_rewards(ctx, ctrl, source="hunter_match")) is None
    assert called == [True]


def test_open_season_page_exits_journal_lobby_before_clicking_topbar() -> None:
    events: list[str] = []

    class _FakeText:
        def __init__(self, labels: tuple[str, ...]) -> None:
            self._labels = labels
            self.normalized = "".join(labels)

        def has(self, *terms: str, min_confidence: float = 0.0) -> bool:
            return any(t in self._labels for t in terms)

    class _FakeFrame:
        def __init__(self, labels: tuple[str, ...]) -> None:
            self.text = _FakeText(labels)

    state = {"step": "journal"}

    class _FakeUI:
        async def read(self):
            mapping = {
                "journal": ("开始推演", "推理之径", "商城"),
                "confirm": ("匹配界面", "确定"),
                "home": ("编辑大厅", "推理之径"),
                "season": ("剧情奖励", "对战统计", "登录分享"),
            }
            return _FakeFrame(mapping[state["step"]])

        async def sleep(self, _sec: float) -> None:
            return None

        async def click_reference(self, point, action: str) -> bool:
            events.append(f"ref:{action}:{point.x},{point.y}")
            if action == "exit_journal_lobby_back":
                state["step"] = "confirm"
                return True
            return False

        async def click_text(self, label: str, *, action: str) -> bool:
            events.append(f"txt:{action}:{label}")
            if action == "exit_journal_lobby" and label == "确定":
                state["step"] = "home"
                return True
            if action == "open_battle_stats_label" and label == "推理之径":
                assert state["step"] == "home", "must exit journal lobby before clicking reasoning icon"
                state["step"] = "season"
                return True
            return False

        async def wait_for(self, *terms: str, timeout: float = 0.0):
            frame = await self.read()
            return frame if frame.text.has(*terms) else None

        async def press(self, key: str, action: str) -> bool:
            events.append(f"key:{action}:{key}")
            return True

    runner = object.__new__(lr.LoginRoutineRunner)
    runner.ui = _FakeUI()
    frame = asyncio.run(runner._open_season_page("open_battle_stats"))
    assert frame is not None and frame.text.has("对战统计")
    assert events == [
        "ref:exit_journal_lobby_back:46,80",
        "txt:exit_journal_lobby:确定",
        "txt:open_battle_stats_label:推理之径",
    ]


def test_return_home_clicks_confirm_when_exit_dialog_already_open() -> None:
    events: list[str] = []

    class _FakeText:
        def __init__(self, labels: tuple[str, ...]) -> None:
            self._labels = labels
            self.normalized = "".join(labels)

        def has(self, *terms: str, min_confidence: float = 0.0) -> bool:
            return any(t in self._labels for t in terms)

    class _FakeFrame:
        def __init__(self, labels: tuple[str, ...]) -> None:
            self.text = _FakeText(labels)

    state = {"step": "confirm"}

    class _FakeUI:
        async def read(self):
            return _FakeFrame(("匹配界面", "确定") if state["step"] == "confirm" else ("编辑大厅",))

        async def click_text(self, label: str, *, action: str) -> bool:
            events.append(f"{action}:{label}")
            state["step"] = "home"
            return True

        async def wait_for(self, *terms: str, timeout: float = 0.0):
            frame = await self.read()
            return frame if frame.text.has(*terms) else None

        async def press(self, _key: str, action: str) -> bool:
            events.append(f"press:{action}")
            return True

    runner = object.__new__(lr.LoginRoutineRunner)
    runner.ui = _FakeUI()
    asyncio.run(runner._return_home())
    assert events == ["exit_journal_lobby:确定"]
