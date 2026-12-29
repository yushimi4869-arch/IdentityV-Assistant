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
