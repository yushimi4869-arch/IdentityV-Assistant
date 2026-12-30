"""Tests for 加页手记每日签到（活动 → 每日签到确定性流程）与奖励领取 OCR 脚手架。"""
from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from config.loader import parse_config
from core.models import Point, Rect
from tasks import journal_daily
from tasks.base import TaskControl
from tasks.journal_daily import JournalDailyConfig, JournalDailyRoutine
from tasks.login_routine import LoginRoutineState
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot

# 样本 2026-12 日历日期数字平面（1920×1080 客户区；由样本截图 OCR 实测最小二乘得到）
_NUM_X0, _NUM_DX_COL, _NUM_DX_ROW = 1004.74, 121.36, -3.40
_NUM_Y0, _NUM_DY_COL, _NUM_DY_ROW = 298.81, 5.22, 109.78


def _date_number_items(year: int, month: int, dx: float = 0.0, dy: float = 0.0) -> list[tuple[str, tuple[int, int, int, int]]]:
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    days = (nxt - first).days
    offset = first.weekday()
    items: list[tuple[str, tuple[int, int, int, int]]] = []
    for day in range(1, days + 1):
        r, c = divmod(offset + day - 1, 7)
        cx = _NUM_X0 + _NUM_DX_COL * c + _NUM_DX_ROW * r + dx
        cy = _NUM_Y0 + _NUM_DY_COL * c + _NUM_DY_ROW * r + dy
        items.append((str(day), (round(cx - 15), round(cy - 13), 30, 26)))
    return items


def _expected_cell(day: int, year: int = 2026, month: int = 12, dx: float = 0.0, dy: float = 0.0) -> Point:
    first = date(year, month, 1)
    r, c = divmod(first.weekday() + day - 1, 7)
    return Point(
        _NUM_X0 + _NUM_DX_COL * c + _NUM_DX_ROW * r + dx + journal_daily.CAL_NUMBER_DX,
        _NUM_Y0 + _NUM_DY_COL * c + _NUM_DY_ROW * r + dy + journal_daily.CAL_NUMBER_DY,
    )


def _green_image(greens: list[tuple[float, float]]) -> np.ndarray:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for gx, gy in greens:
        x0, y0 = round(gx - 20), round(gy - 20)
        img[y0:y0 + 41, x0:x0 + 41] = (47, 92, 61)  # BGR 暗绿勾
    return img


class _FakeDailyUi:
    def __init__(self, screens: list[dict]) -> None:
        self._screens = list(screens)
        self._idx = 0
        self.clicks: list[tuple[str, tuple[str, ...]]] = []
        self.refs: list[tuple[Point, str]] = []
        self.keys: list[tuple[str, str]] = []
        self.logs: list[tuple[str, str]] = []

    def _current(self) -> dict:
        return self._screens[min(self._idx, len(self._screens) - 1)]

    def _advance(self) -> None:
        if self._idx + 1 < len(self._screens):
            self._idx += 1

    async def read(self):
        cur = self._current()
        items = [OcrResult(txt, 0.96, Rect(*box)) for txt, box in cur.get("texts", [])]
        snap = build_snapshot(items)
        return SimpleNamespace(image=_green_image(cur.get("greens", [])), text=snap)

    async def wait_for(self, *labels: str, timeout: float = 0.0, **_kw):
        for _ in range(4):
            frame = await self.read()
            if frame is not None and frame.text.has(*labels, min_confidence=0.55):
                return frame
            await self.sleep(0.05)
        return None

    async def click_text(self, *labels: str, action: str = "", rect=None, exclude=(), **_kw) -> bool:
        cur = self._current()
        for label in labels:
            for txt, box in cur.get("texts", []):
                if label not in txt or any(value in txt for value in exclude):
                    continue
                if rect is not None:
                    fx = (box[0] + box[2] / 2) / 1920.0
                    fy = (box[1] + box[3] / 2) / 1080.0
                    l, t, w, h = rect
                    if not (l <= fx <= l + w and t <= fy <= t + h):
                        continue
                self.clicks.append((action, labels))
                self._advance()
                return True
        return False

    async def click_reference(self, point: Point, action: str = "") -> bool:
        self.refs.append((point, action))
        self._advance()
        return True

    async def press(self, key: str, action: str = "") -> bool:
        self.keys.append((key, action))
        self._advance()
        return True

    async def sleep(self, _sec: float) -> None:
        return None

    async def log(self, level: str, message: str) -> None:
        self.logs.append((level, message))


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(config=parse_config({
        "automation": {"login_account_uuid": "acc-1"},
    }))


_LOBBY = {"texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 415, 59, 34))]}
_ACTIVITY = {"texts": [("精彩活动", (16, 277, 152, 41)), ("每日签到", (17, 410, 147, 41)), ("每日任务", (16, 542, 151, 45))]}
_CAL_TEXTS = _date_number_items(2026, 12) + [("每日打卡领墨迹", (1220, 167, 401, 75)), ("已过期", (988, 576, 92, 40))]
_POPUP = {"texts": [("获得新记忆", (818, 230, 287, 61)), ("8000", (898, 618, 127, 66)), ("确认记录", (891, 990, 143, 41))]}
_TODAY = date(2026, 12, 21)  # 周一；row3 col0
_SIGNED_CENTER = _expected_cell(21)


def _calendar(greens: list[tuple[float, float]] | None = None, dx: float = 0.0, dy: float = 0.0) -> dict:
    return {"texts": _date_number_items(2026, 12, dx, dy) + [("每日打卡领墨迹", (1220, 167, 401, 75)), ("已过期", (988, 576, 92, 40))],
            "greens": greens or []}


def _runner(ui: _FakeDailyUi, tmp_path: Path, *, cfg: JournalDailyConfig | None = None, state: LoginRoutineState | None = None) -> JournalDailyRoutine:
    return JournalDailyRoutine(
        _ctx(), TaskControl(), 99999999.0,
        cfg=cfg or JournalDailyConfig(checkin_enabled=True, rewards_enabled=False),
        ui=ui, state=state or LoginRoutineState(tmp_path / "state.json"), today=_TODAY,
    )


def test_journal_daily_d006_defaults_off_do_nothing(tmp_path: Path) -> None:
    ui = _FakeDailyUi([_LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    runner = JournalDailyRoutine(_ctx(), TaskControl(), 99999999.0,
                                 cfg=JournalDailyConfig(checkin_enabled=False, rewards_enabled=False),
                                 ui=ui, state=state)
    res = asyncio.run(runner.run())
    assert res == []
    assert ui.clicks == [] and ui.refs == [] and ui.keys == []


def test_journal_daily_config_defaults_to_enabled() -> None:
    cfg = JournalDailyConfig.from_journal(parse_config({}).journal)
    assert cfg.checkin_enabled is True
    assert cfg.rewards_enabled is False
    off = JournalDailyConfig.from_journal(parse_config({"journal": {"journal_checkin": False}}).journal)
    assert off.checkin_enabled is False


def test_calendar_cell_follows_ocr_date_numbers(tmp_path: Path) -> None:
    ui = _FakeDailyUi([_calendar()])
    runner = _runner(ui, tmp_path)
    frame = asyncio.run(ui.read())
    center = runner.calendar_cell(frame, _TODAY)
    expect = _expected_cell(21)
    assert abs(center.x - expect.x) <= 1.5 and abs(center.y - expect.y) <= 1.5
    # 整张表平移（如 6 行月份格高变化）时模型随 OCR 日期数字一起移动
    shifted = asyncio.run(_FakeDailyUi([_calendar(dx=30.0, dy=-20.0)]).read())
    center2 = runner.calendar_cell(shifted, _TODAY)
    assert abs(center2.x - (expect.x + 30.0)) <= 1.5 and abs(center2.y - (expect.y - 20.0)) <= 1.5


def test_calendar_cell_falls_back_to_prior_model_without_date_ocr(tmp_path: Path) -> None:
    ui = _FakeDailyUi([{"texts": [("每日打卡领墨迹", (1220, 167, 401, 75))]}])
    runner = _runner(ui, tmp_path)
    frame = asyncio.run(ui.read())
    center = runner.calendar_cell(frame, _TODAY)
    prior = runner.model_cell(0, 3)  # 2026-12-21 周一：row3 col0
    assert (round(center.x, 1), round(center.y, 1)) == (round(prior.x, 1), round(prior.y, 1))


def test_cell_has_green_threshold(tmp_path: Path) -> None:
    ui = _FakeDailyUi([_calendar(greens=[(_SIGNED_CENTER.x, _SIGNED_CENTER.y)])])
    runner = _runner(ui, tmp_path)
    frame = asyncio.run(ui.read())
    assert runner._cell_has_green(frame, _SIGNED_CENTER) is True
    # 未签格（空白）与少量绿色杂点都不算已签
    blank = asyncio.run(_FakeDailyUi([_calendar()]).read())
    assert runner._cell_has_green(blank, _SIGNED_CENTER) is False
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    x0, y0 = round(_SIGNED_CENTER.x - 5), round(_SIGNED_CENTER.y - 5)
    img[y0:y0 + 8, x0:x0 + 8] = (47, 92, 61)  # 64 px < 150
    frame2 = SimpleNamespace(image=img, text=build_snapshot([]))
    assert runner._cell_has_green(frame2, _SIGNED_CENTER) is False


def test_journal_checkin_clicks_today_confirms_and_persists(tmp_path: Path) -> None:
    screens = [_LOBBY, _ACTIVITY, _calendar(), _POPUP, _calendar(greens=[(_SIGNED_CENTER.x, _SIGNED_CENTER.y)]), _LOBBY]
    ui = _FakeDailyUi(screens)
    state_path = tmp_path / "state.json"
    runner = _runner(ui, tmp_path, state=LoginRoutineState(state_path))
    first = asyncio.run(runner.run())
    assert len(first) == 1 and first[0].status == "done", first
    assert "签到成功" in first[0].message
    actions = [a for a, _ in ui.clicks]
    assert actions[:3] == ["journal_checkin_open_activity", "journal_checkin_open_calendar", "journal_checkin_confirm"]
    today_refs = [(pt, act) for pt, act in ui.refs if act.startswith("journal_checkin_today_")]
    assert len(today_refs) == 1
    clicked_point, ref_action = today_refs[0]
    assert ref_action == "journal_checkin_today_1"
    expect = _expected_cell(21)
    assert abs(clicked_point.x - expect.x) <= 1.5 and abs(clicked_point.y - expect.y) <= 1.5
    assert any("journal_checkin: done" in msg for _, msg in ui.logs)
    # 当天第二次运行：按状态文件跳过，不再点任何东西
    ui2 = _FakeDailyUi([_LOBBY])
    reloaded = LoginRoutineState(state_path, json.loads(state_path.read_text(encoding="utf-8")))
    second = asyncio.run(_runner(ui2, tmp_path, state=reloaded).run())
    assert second[0].status == "done" and "今日已完成" in second[0].message
    assert ui2.clicks == [] and ui2.refs == [] and ui2.keys == []


def test_journal_checkin_already_signed_skips_without_clicking_cell(tmp_path: Path) -> None:
    screens = [_LOBBY, _ACTIVITY, _calendar(greens=[(_SIGNED_CENTER.x, _SIGNED_CENTER.y)]), _LOBBY]
    ui = _FakeDailyUi(screens)
    state = LoginRoutineState(tmp_path / "state.json")
    res = asyncio.run(_runner(ui, tmp_path, state=state).run())
    assert res[0].status == "skipped_already" and "已签到" in res[0].message
    assert not any(act.startswith("journal_checkin_today_") for _, act in ui.refs)
    assert state.get("acc-1", "journal_checkin") == "skipped_already"
    # 日历子页忽略 ESC：点左上角返回箭头回大厅，回到大厅后不再按 ESC
    assert ui.refs and ui.refs[-1] == (journal_daily.BACK_ARROW_POINT, "journal_daily_back_1")
    assert ui.keys == []


def test_journal_checkin_not_in_lobby_returns_unavailable_without_input(tmp_path: Path) -> None:
    ui = _FakeDailyUi([{"texts": [("每日签到", (17, 410, 147, 41))]}])
    state = LoginRoutineState(tmp_path / "state.json")
    res = asyncio.run(_runner(ui, tmp_path, state=state).run())
    assert res[0].status == "unavailable"
    assert ui.clicks == [] and ui.refs == [] and ui.keys == []
    assert state.get("acc-1", "journal_checkin") is None


def test_journal_checkin_no_popup_retries_twice_then_unavailable(tmp_path: Path, monkeypatch) -> None:
    clock = {"t": 0.0}

    def fake_monotonic() -> float:
        clock["t"] += 1.0
        return clock["t"]

    monkeypatch.setattr(journal_daily, "monotonic", fake_monotonic)
    ui = _FakeDailyUi([_LOBBY, _ACTIVITY, _calendar()])
    state = LoginRoutineState(tmp_path / "state.json")
    res = asyncio.run(_runner(ui, tmp_path, state=state).run())
    assert res[0].status == "unavailable" and "未出现签到弹窗" in res[0].message
    today_refs = [a for _, a in ui.refs if a.startswith("journal_checkin_today_")]
    assert today_refs == ["journal_checkin_today_1", "journal_checkin_today_2"]
    assert state.get("acc-1", "journal_checkin") is None
    assert any("未确认回到大厅" in msg for _, msg in ui.logs)


def test_journal_checkin_already_popup_marks_skipped(tmp_path: Path) -> None:
    popup = {"texts": [("今日已签到", (820, 420, 280, 60)), ("确认", (900, 700, 120, 44))]}
    screens = [_LOBBY, _ACTIVITY, _calendar(), popup, _LOBBY]
    ui = _FakeDailyUi(screens)
    state = LoginRoutineState(tmp_path / "state.json")
    res = asyncio.run(_runner(ui, tmp_path, state=state).run())
    assert res[0].status == "skipped_already"
    assert ui.refs and ui.refs[0][1] == "journal_checkin_today_1"
    assert any(a == "journal_checkin_dismiss" for a, _ in ui.clicks)
    assert state.get("acc-1", "journal_checkin") == "skipped_already"


def _red_img(boxes: list[tuple[int, int, int, int]]) -> np.ndarray:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for x0, y0, x1, y1 in boxes:
        img[y0:y1, x0:x1] = (40, 40, 220)  # BGR bright red dot
    return img


class _FakeRedDotUi(_FakeDailyUi):
    async def read(self):
        cur = self._current()
        items = [OcrResult(txt, 0.96, Rect(*box)) for txt, box in cur.get("texts", [])]
        snap = build_snapshot(items)
        img = _red_img(cur.get("reds", [])) if cur.get("reds") else _green_image(cur.get("greens", []))
        return SimpleNamespace(image=img, text=snap)


def test_journal_rewards_red_dot_submit_claim_confirm_and_persist(tmp_path: Path) -> None:
    lobby_dot = {
        "texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 370, 59, 34))],
        "reds": [(1850, 305, 1872, 327)],
    }
    act_dot = {
        "texts": [("精彩活动", (16, 232, 152, 41)), ("每日签到", (17, 365, 147, 41)), ("每日任务", (16, 496, 151, 45))],
        "reds": [(166, 490, 184, 508)],
    }
    submit_page = {
        "texts": [
            ("圣诞每日任务（3选1）", (817, 4, 436, 50)),
            ("提交物品", (1472, 709, 133, 46)),
            ("领取奖励", (1575, 939, 149, 41)),
            ("暂未提交物品", (875, 1017, 175, 33)),
        ],
    }
    ready_page = {
        "texts": [("已完成", (1488, 708, 105, 48)), ("领取奖励", (1575, 939, 148, 41))],
    }
    memory_popup = {
        "texts": [("获得新记忆", (818, 230, 287, 61)), ("确认记录", (891, 944, 143, 41))],
    }
    claimed_page = {
        "texts": [("每日任务", (16, 496, 151, 45)), ("已领取", (1575, 939, 120, 41))],
    }
    ui = _FakeRedDotUi([lobby_dot, act_dot, submit_page, ready_page, memory_popup, claimed_page, _LOBBY])
    state_path = tmp_path / "state.json"
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    first = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=LoginRoutineState(state_path)).run())
    assert len(first) == 1 and first[0].status == "done", first
    assert [a for a, _ in ui.clicks] == [
        "journal_rewards_open_activity",
        "journal_rewards_open_task",
        "journal_rewards_submit",
        "journal_rewards_claim",
        "journal_rewards_confirm",
    ]
    assert ui.refs and ui.refs[-1] == (journal_daily.BACK_ARROW_POINT, "journal_daily_back_1")
    ui2 = _FakeRedDotUi([lobby_dot])
    reloaded = LoginRoutineState(state_path, json.loads(state_path.read_text(encoding="utf-8")))
    second = asyncio.run(_runner(ui2, tmp_path, cfg=cfg, state=reloaded).run())
    assert second[0].status == "done" and "今日已完成" in second[0].message
    assert ui2.clicks == []


def test_journal_rewards_skips_when_no_red_dot_without_persisting(tmp_path: Path) -> None:
    ui = _FakeRedDotUi([_LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    assert res[0].status == "skipped" and "无红点" in res[0].message
    assert ui.clicks == [] and ui.refs == []
    assert state.get("acc-1", "journal_rewards") is None


def test_journal_rewards_skips_when_activity_task_has_no_red_dot(tmp_path: Path) -> None:
    lobby_dot = {
        "texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 370, 59, 34))],
        "reds": [(1850, 305, 1872, 327)],
    }
    ui = _FakeRedDotUi([lobby_dot, _ACTIVITY, _LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    assert res[0].status == "skipped" and "每日任务" in res[0].message
    assert [a for a, _ in ui.clicks] == ["journal_rewards_open_activity"]
    assert state.get("acc-1", "journal_rewards") is None


def test_journal_daily_unavailable_entry_never_blind_clicks(tmp_path: Path) -> None:
    lobby_without_entries = {"texts": [("开始推演", (1594, 1033, 147, 39))]}
    ui = _FakeDailyUi([lobby_without_entries])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=True, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    # 签到：大厅锚点在 → 活动入口 OCR 缺失时用标定坐标点一次，活动页未加载即止；
    # 奖励：无红点 → skipped，不做任何点击。
    assert [r.status for r in res] == ["failed", "skipped"]
    assert [a for _, a in ui.clicks] == []
    assert [a for _, a in ui.refs] == ["journal_checkin_open_activity_point"]
    assert state.get("acc-1", "journal_checkin") is None
    assert state.get("acc-1", "journal_rewards") is None


def test_journal_rewards_does_not_match_sidebar_anchor_and_logs_ocr(tmp_path: Path) -> None:
    lobby_dot = {
        "texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 370, 59, 34))],
        "reds": [(1850, 305, 1872, 327)],
    }
    act_dot = {
        "texts": [("精彩活动", (16, 232, 152, 41)), ("每日签到", (17, 365, 147, 41)), ("每日任务", (16, 496, 151, 45))],
        "reds": [(166, 490, 184, 508)],
    }
    # After clicking 每日任务, only sidebar text remains (panel never loaded).
    sidebar_only = {
        "texts": [("精彩活动", (16, 232, 152, 41)), ("每日任务", (16, 496, 151, 45))],
    }
    ui = _FakeRedDotUi([lobby_dot, act_dot, sidebar_only, _LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    assert res[0].status == "unavailable"
    assert "每日任务页未加载" in res[0].message
    assert "每日任务" in res[0].message
    assert state.get("acc-1", "journal_rewards") is None
    assert any("OCR=" in msg for lvl, msg in ui.logs if lvl == "warning")


def test_journal_rewards_title_without_buttons_returns_unavailable_not_confirm_timeout(tmp_path: Path) -> None:
    lobby_dot = {
        "texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 370, 59, 34))],
        "reds": [(1850, 305, 1872, 327)],
    }
    act_dot = {
        "texts": [("精彩活动", (16, 232, 152, 41)), ("每日签到", (17, 365, 147, 41)), ("每日任务", (16, 496, 151, 45))],
        "reds": [(166, 490, 184, 508)],
    }
    title_only = {
        "texts": [("圣诞每日任务（3选1）", (817, 4, 436, 50)), ("说明文字", (900, 300, 120, 40))],
    }
    ui = _FakeRedDotUi([lobby_dot, act_dot, title_only, _LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    assert res[0].status == "unavailable"
    assert "未识别到提交/领取按钮" in res[0].message
    assert "圣诞每日任务（3选1）" in res[0].message
    assert "未复核到" not in res[0].message
    assert state.get("acc-1", "journal_rewards") is None
    assert [a for a, _ in ui.clicks] == ["journal_rewards_open_activity", "journal_rewards_open_task"]


def test_journal_rewards_waits_for_body_buttons_after_title(tmp_path: Path) -> None:
    lobby_dot = {
        "texts": [("开始推演", (1594, 1033, 147, 39)), ("活动", (1808, 370, 59, 34))],
        "reds": [(1850, 305, 1872, 327)],
    }
    act_dot = {
        "texts": [("精彩活动", (16, 232, 152, 41)), ("每日签到", (17, 365, 147, 41)), ("每日任务", (16, 496, 151, 45))],
        "reds": [(166, 490, 184, 508)],
    }
    title_only = {
        "texts": [("圣诞每日任务（3选1）", (817, 4, 436, 50))],
    }
    claimed_page = {
        "texts": [("圣诞每日任务（3选1）", (817, 4, 436, 50)), ("已领取", (1575, 939, 120, 41))],
    }

    class _DelayedButtonsUi(_FakeRedDotUi):
        def __init__(self, screens: list[dict]) -> None:
            super().__init__(screens)
            self._title_reads = 0

        async def read(self):
            cur = self._current()
            if cur is title_only:
                self._title_reads += 1
                if self._title_reads >= 2:
                    self._advance()
            return await super().read()

    ui = _DelayedButtonsUi([lobby_dot, act_dot, title_only, claimed_page, _LOBBY])
    state = LoginRoutineState(tmp_path / "state.json")
    cfg = JournalDailyConfig(checkin_enabled=False, rewards_enabled=True)
    res = asyncio.run(_runner(ui, tmp_path, cfg=cfg, state=state).run())
    assert res[0].status == "skipped_already"
    assert state.get("acc-1", "journal_rewards") == "skipped_already"