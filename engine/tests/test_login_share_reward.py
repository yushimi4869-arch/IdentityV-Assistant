"""定向回归：登录分享奖励以邮件/卡片条目实际状态为准。

覆盖：
1. 已领取 → 跳过，不重复点击；
2. 可领取 → 领取并复核到已领取；
3. 弹窗遮挡 → 先关闭再重试；
4. 识别不到 → 记 warning 且不误报成功，后续日常不中断；
5.（附加）领取后邮件仍可领取 → 复核失败，记 failed 而非 done。

全部使用假 OCR / 假 UI 驱动器，不依赖真实截图。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core.models import Rect
from tasks.login_routine import LoginRoutineRunner
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot


def _result(text: str, x: int = 300, y: int = 300) -> OcrResult:
    return OcrResult(text, 0.95, Rect(x, y, 120, 32))


def _frame(*labels: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=build_snapshot(
            tuple(_result(label, 300 + index * 160, 300) for index, label in enumerate(labels))
        )
    )


class _FakeUi:
    """In-memory UI driver; a cursor walks the supplied frames page by page."""

    def __init__(self, frames: list[SimpleNamespace]) -> None:
        self.frames = list(frames)
        self.cursor = 0
        self.actions: list[tuple[str, object]] = []
        self.logs: list[tuple[str, str]] = []

    async def read(self) -> SimpleNamespace | None:
        return self.frames[self.cursor] if self.cursor < len(self.frames) else None

    async def wait_for(self, *labels: str, timeout: float = 0) -> SimpleNamespace | None:
        while self.cursor < len(self.frames):
            frame = self.frames[self.cursor]
            if frame is not None and frame.text.has(*labels):
                return frame
            self.cursor += 1
        return None

    async def click_reference(self, point: object, action: str) -> bool:
        self.actions.append((action, point))
        self.cursor += 1
        return True

    async def click_text(self, *labels: str, action: str) -> bool:
        self.actions.append((action, labels))
        self.cursor += 1
        return True

    async def press(self, key: str, action: str) -> bool:
        self.actions.append((action, key))
        return True

    async def close_modal(self, action: str = "close_ui_modal") -> None:
        self.actions.append((action, "esc"))
        self.cursor += 1

    async def sleep(self, _seconds: float) -> None:
        return None

    async def log(self, level: str, message: str) -> None:
        self.logs.append((level, message))


def _runner(ui: _FakeUi, *, verify: bool = True, mail_retry_max: int = 2) -> SimpleNamespace:
    runner = SimpleNamespace(
        ui=ui,
        config=SimpleNamespace(
            step_timeout_sec=20,
            share_use_makeup_card=False,
            share_reward_status_verify_enabled=verify,
            share_reward_mail_retry_max=mail_retry_max,
        ),
    )
    runner._open_season_page = (
        lambda action: LoginRoutineRunner._open_season_page(runner, action)
    )
    runner._select_season_tab = lambda label, fallback, action: LoginRoutineRunner._select_season_tab(
        runner, label, fallback, action
    )
    runner._confirm_reward = lambda: LoginRoutineRunner._confirm_reward(runner)
    runner._is_makeup_prompt = lambda text: LoginRoutineRunner._is_makeup_prompt(text)
    runner._is_mail_overlay = lambda text: LoginRoutineRunner._is_mail_overlay(text)
    runner._resolve_makeup_prompt = lambda: LoginRoutineRunner._resolve_makeup_prompt(runner)
    runner._return_home = lambda: None
    runner._dismiss_blocking_overlay = lambda frame: LoginRoutineRunner._dismiss_blocking_overlay(
        runner, frame
    )
    runner._claim_share_day_tiles = lambda: LoginRoutineRunner._claim_share_day_tiles(runner)
    runner._share_card_state = lambda text: LoginRoutineRunner._share_card_state(text)
    runner._share_mail_state = lambda text: LoginRoutineRunner._share_mail_state(text)
    runner._basis_labels = lambda text: LoginRoutineRunner._basis_labels(text)
    return runner


def _action_names(ui: _FakeUi) -> list[str]:
    return [action for action, *_ in ui.actions]



def test_already_claimed_is_skipped_without_repeating_click() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "登录分享", "已领取", "已领取"),
        ]
    )
    runner = _runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "skipped_already"
    names = _action_names(ui)
    assert "open_share_panel" not in names
    assert "claim_share_mail" not in names
    assert "confirm_share" not in names
    assert "claim_login_share" not in names
    assert any("已领取" in message for _level, message in ui.logs)


def test_claimable_is_claimed_and_reverified() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "登录分享", "前往领取"),
            _frame("选择一封邮件", "一键领取"),
            _frame("已领取"),
        ]
    )
    runner = _runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "done"
    names = _action_names(ui)
    assert "open_share_panel" in names
    assert "claim_share_mail" in names
    # 领取后复核到“已领取”，日志必须记录复核依据。
    assert any("复核状态=claimed" in message for _level, message in ui.logs)
    assert any("已领取" in message for _level, message in ui.logs)


def test_blocking_popup_is_closed_before_retry() -> None:
    lobby = _frame("编辑大厅", "危机", "互动")
    modal = _frame("确定", "取消")
    share = _frame("本周登录", "登录分享", "前往领取")
    mail = _frame("选择一封邮件", "一键领取")
    after = _frame("已领取")
    ui = _FakeUi([lobby, modal, share, mail, after])
    runner = _runner(ui)

    # 直接喂回被弹窗盖住的赛季页，模拟遮挡后重进。
    async def _fake_open(_action: str) -> SimpleNamespace:
        return modal

    async def _fake_tab(_label: str, _fallback: object, _action: str) -> SimpleNamespace:
        return share

    runner._open_season_page = _fake_open
    runner._select_season_tab = _fake_tab

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "done"
    names = _action_names(ui)
    assert "dismiss_share_blocking_modal" in names
    # 关闭弹窗必须发生在进入分享面板之前。
    assert names.index("dismiss_share_blocking_modal") < names.index("open_share_panel")
    assert "claim_share_mail" in names


def test_unrecognized_state_is_not_reported_as_success() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "登录分享"),
        ]
    )
    runner = _runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status != "done"
    assert "识别失败" in result.message
    names = _action_names(ui)
    assert "open_share_panel" not in names
    assert "claim_share_mail" not in names
    assert any(level == "warning" for level, _message in ui.logs)


def test_mail_still_claimable_after_retry_is_not_done() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "登录分享", "前往领取"),
            _frame("选择一封邮件", "一键领取"),
            _frame("选择一封邮件", "一键领取"),
        ]
    )
    runner = _runner(ui, mail_retry_max=1)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "failed"
    assert "未复核到已领取" in result.message
    names = _action_names(ui)
    # 首领 + 重试均未复核到已领取，至少点过一次领取按钮。
    assert names.count("claim_share_mail") >= 1


def test_share_card_with_click_share_label_claims_and_confirms() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "本周首次分享", "分享可领取线索奖励", "点击分享"),
            _frame("本周首次分享", "取消", "分享"),
            _frame("本周登录", "已领取"),
        ]
    )
    runner = _runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "done"
    names = _action_names(ui)
    assert "open_share_panel" in names
    assert "confirm_share" in names


def test_select_season_tab_retries_text_when_point_lands_on_wrong_tab() -> None:
    ui = _FakeUi(
        [
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _frame("本周登录", "本周首次分享", "点击分享"),
        ]
    )
    runner = _runner(ui)

    selected = asyncio.run(
        LoginRoutineRunner._select_season_tab(runner, "登录分享", (90, 889), "open_login_share_tab")
    )

    assert selected is not None
    assert selected.text.has("本周首次分享")
    assert _action_names(ui) == ["open_login_share_tab_point", "open_login_share_tab_text"]


def test_share_mail_row_stamped_read_overrides_persistent_claim_all_button() -> None:
    panel = SimpleNamespace(
        text=build_snapshot(
            (
                OcrResult("分享奖励", 0.99, Rect(460, 422, 132, 38)),
                OcrResult("已读", 0.99, Rect(725, 430, 148, 91)),
                OcrResult("一键领取", 0.99, Rect(688, 857, 140, 45)),
            )
        )
    )
    assert LoginRoutineRunner._share_mail_state(panel.text) == "claimed"

    # Another row's 已读 stamp must not mark an unread 分享奖励 row as claimed.
    unread_panel = SimpleNamespace(
        text=build_snapshot(
            (
                OcrResult("分享奖励", 0.99, Rect(460, 422, 132, 38)),
                OcrResult("已读", 0.99, Rect(720, 549, 154, 93)),
                OcrResult("一键领取", 0.99, Rect(688, 857, 140, 45)),
            )
        )
    )
    assert LoginRoutineRunner._share_mail_state(unread_panel.text) == "claimable"

