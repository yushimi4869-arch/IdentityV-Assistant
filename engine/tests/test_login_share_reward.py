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
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from core.models import Rect
from tasks.login_routine import LoginRoutineRunner
from vision.ocr import OcrResult
from vision.ui_text import UiTextMatch, build_snapshot, normalize_ui_text


def _result(text: str, x: int = 300, y: int = 300, conf: float = 0.95, w: int = 120, h: int = 32) -> OcrResult:
    return OcrResult(text, conf, Rect(x, y, w, h))


def _frame(*labels: str, image: np.ndarray | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        image=image,
        text=build_snapshot(
            tuple(_result(label, 300 + index * 160, 300) for index, label in enumerate(labels))
        ),
    )


def _card_frame(*items: OcrResult, image: np.ndarray | None = None) -> SimpleNamespace:
    return SimpleNamespace(image=image, text=build_snapshot(items))


def _card_roi_item(text: str, x: int = 1439, y: int = 880, conf: float = 0.98) -> OcrResult:
    return _result(text, x, y, conf=conf, w=231, h=52)


def _real_card_items(*, include_go: bool = True) -> tuple[OcrResult, ...]:
    items = [
        _result("本周登录", 262, 245, conf=0.996, w=265, h=92),
        _result("已领取", 1096, 382, conf=0.998, w=102, h=45),
        _result("已领取", 849, 405, conf=0.986, w=106, h=52),
        _result("已领取", 606, 433, conf=0.988, w=103, h=47),
        _result("已领取", 360, 459, conf=0.989, w=103, h=45),
        _result("登录分享", 57, 869, conf=0.998, w=142, h=40),
        _result("本周首次分享", 1463, 631, conf=0.999, w=244, h=52),
        _result("分享可领取线索奖励", 1401, 698, conf=0.974, w=317, h=121),
    ]
    if include_go:
        items.append(_result("前往领取", 1439, 880, conf=0.987, w=231, h=112))
    return tuple(items)


def _real_panel_before_items() -> tuple[OcrResult, ...]:
    return (
        _result("邮件", 198, 329, conf=1.0, w=70, h=40),
        _result("分享奖励", 460, 422, conf=0.997, w=132, h=38),
        _result("已读", 725, 430, conf=0.992, w=148, h=91),
        _result("举报已被查证", 461, 545, conf=0.999, w=193, h=34),
        _result("已读", 720, 549, conf=0.996, w=154, h=93),
        _result("选择一封邮件", 1172, 664, conf=0.986, w=305, h=47),
        _result("删除已读", 375, 862, conf=0.987, w=142, h=37),
        _result("一键领取", 688, 857, conf=0.986, w=140, h=45),
    )


class _FakeUi:
    """In-memory UI driver; a cursor walks the supplied frames page by page."""

    def __init__(self, frames: list[SimpleNamespace], *, advance_on_sleep_after: str | None = None) -> None:
        self.frames = list(frames)
        self.cursor = 0
        self.advance_on_sleep_after = advance_on_sleep_after
        self.actions: list[tuple[str, object]] = []
        self.click_meta: list[dict[str, object]] = []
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

    async def click_match(self, match: UiTextMatch, _frame: SimpleNamespace, action: str) -> bool:
        self.actions.append((action, (match.result.text, match.result.bbox.top)))
        self.click_meta.append({"action": action, "text": match.result.text, "top": match.result.bbox.top})
        self.cursor += 1
        return True

    async def click_text(
        self,
        *labels: str,
        action: str,
        exact: bool = False,
        exclude: tuple[str, ...] = (),
        min_confidence: float = 0.55,
        rect: tuple[float, float, float, float] | None = None,
    ) -> bool:
        frame = await self.read()
        matched_text = None
        if frame is not None:
            match = frame.text.find(
                *labels, min_confidence=min_confidence, exact=exact, exclude=exclude
            )
            if match is None and frame.text.items:
                return False
            matched_text = match.result.text if match is not None else labels[0]
        self.actions.append((action, labels))
        self.click_meta.append(
            {
                "action": action,
                "labels": labels,
                "exact": exact,
                "exclude": exclude,
                "rect": rect,
                "matched": normalize_ui_text(matched_text or ""),
            }
        )
        self.cursor += 1
        return True

    async def press(self, key: str, action: str) -> bool:
        self.actions.append((action, key))
        return True

    async def close_modal(self, action: str = "close_ui_modal") -> None:
        self.actions.append((action, "esc"))
        self.cursor += 1

    async def sleep(self, _seconds: float) -> None:
        if (
            self.advance_on_sleep_after is not None
            and self.actions
            and self.actions[-1][0] == self.advance_on_sleep_after
            and self.cursor < len(self.frames) - 1
        ):
            self.cursor += 1

    async def log(self, level: str, message: str) -> None:
        self.logs.append((level, message))


def _runner(
    ui: _FakeUi,
    *,
    verify: bool = True,
    mail_retry_max: int = 2,
    weekly_share_enabled: bool = True,
    use_makeup_card: bool = False,
) -> SimpleNamespace:
    runner = SimpleNamespace(
        ui=ui,
        config=SimpleNamespace(
            step_timeout_sec=20,
            share_use_makeup_card=use_makeup_card,
            share_weekly_share_enabled=weekly_share_enabled,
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
    runner._share_card_state = lambda text, **kwargs: LoginRoutineRunner._share_card_state(text, **kwargs)
    runner._share_mail_state = lambda text, **kwargs: LoginRoutineRunner._share_mail_state(text, **kwargs)
    runner._basis_labels = lambda text: LoginRoutineRunner._basis_labels(text)
    return runner


def _action_names(ui: _FakeUi) -> list[str]:
    return [action for action, *_ in ui.actions]



def test_already_claimed_is_skipped_without_repeating_click() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(
                _result("本周登录", 262, 245),
                _result("登录分享", 57, 869),
                _card_roi_item("已领取", 1439, 880),
            ),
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
            _card_frame(
                _result("本周登录", 262, 245),
                _result("登录分享", 57, 869),
                _card_roi_item("前往领取", 1439, 880),
            ),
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
    share = _card_frame(
        _result("本周登录", 262, 245),
        _result("登录分享", 57, 869),
        _card_roi_item("前往领取", 1439, 880),
    )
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
            _card_frame(
                _result("本周登录", 262, 245),
                _result("登录分享", 57, 869),
                _card_roi_item("前往领取", 1439, 880),
            ),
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
            _card_frame(
                _result("本周登录", 262, 245),
                _result("本周首次分享", 1463, 631, conf=0.999, w=244, h=52),
                _result("分享可领取线索奖励", 1401, 698, conf=0.974, w=317, h=60),
                _card_roi_item("点击分享", 1439, 880),
            ),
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


def test_real_card_and_panel_before_replay_reports_previously_claimed() -> None:
    # claimed == 0: must return skipped_already, never done.
    ui_zero = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(*_real_card_items()),
            _card_frame(*_real_panel_before_items()),
        ]
    )
    result_zero = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui_zero), "share_reward"))
    assert result_zero.status == "skipped_already"
    assert "此前已领取" in result_zero.message
    assert "open_share_panel" in _action_names(ui_zero)
    assert "claim_share_mail" not in _action_names(ui_zero)
    assert "open_share_mail_row" not in _action_names(ui_zero)

    # claimed == 1: must return done with "此前已领取", never "分享奖励邮件已领取".
    day_claimable = _card_frame(*_real_card_items(), _result("点击领取", 333, 626, w=110, h=36))
    ui_one = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            day_claimable,
            _card_frame(*_real_card_items()),
            _card_frame(*_real_panel_before_items()),
        ]
    )
    result_one = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui_one), "share_reward"))
    assert result_one.status == "done"
    assert "已领取 1 天" in result_one.message
    assert "此前已领取" in result_one.message
    assert "分享奖励邮件已领取" not in result_one.message


def test_toolbar_delete_read_alone_never_classifies_mail_as_claimed() -> None:
    toolbar_only = _card_frame(
        _result("邮件", 198, 329, w=70, h=40),
        _result("选择一封邮件", 1172, 664, w=305, h=47),
        _result("删除已读", 375, 862, w=142, h=37),
    )
    assert LoginRoutineRunner._share_mail_state(toolbar_only.text) == "unknown"
    assert "已读" not in LoginRoutineRunner._basis_labels(toolbar_only.text).split(", ")

    read_all_only = _card_frame(
        _result("选择一封邮件", 1172, 664, w=305, h=47),
        _result("一键已读", 375, 862, w=142, h=37),
    )
    assert LoginRoutineRunner._share_mail_state(read_all_only.text) == "unknown"


def test_newer_unread_share_row_above_older_read_row_is_claimable_and_clicked_first() -> None:
    panel_before = _card_frame(
        _result("邮件", 198, 329, w=70, h=40),
        _result("分享奖励", 460, 302, conf=0.90, w=132, h=38),
        _result("分享奖励", 460, 422, conf=0.99, w=132, h=38),
        _result("已读", 725, 430, conf=0.99, w=148, h=91),
        _result("删除已读", 375, 862, w=142, h=37),
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
    )
    assert LoginRoutineRunner._share_mail_row_claimed(panel_before.text) is False
    assert LoginRoutineRunner._share_mail_state(panel_before.text) == "claimable"

    panel_after = _card_frame(
        _result("邮件", 198, 329, w=70, h=40),
        _result("分享奖励", 460, 302, conf=0.90, w=132, h=38),
        _result("已读", 725, 310, conf=0.99, w=148, h=91),
        _result("分享奖励", 460, 422, conf=0.99, w=132, h=38),
        _result("已读", 725, 430, conf=0.99, w=148, h=91),
        _result("删除已读", 375, 862, w=142, h=37),
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
    )
    assert LoginRoutineRunner._share_mail_row_claimed(panel_after.text) is True

    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(*_real_card_items()),
            panel_before,
            panel_after,
        ]
    )
    result = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui), "share_reward"))
    assert result.status == "done"
    assert ("open_share_mail_row", ("分享奖励", 302)) in ui.actions


def test_day_tiles_claimed_without_go_button_is_not_classified_as_claimed(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    missing_go = _card_frame(
        *_real_card_items(include_go=False),
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
    )
    assert LoginRoutineRunner._share_card_state(missing_go.text, image_shape=(1080, 1920, 3)) == "unknown"

    mail_only_in_roi = _card_frame(_card_roi_item("已读", 1439, 880), _card_roi_item("一键已读", 1439, 780))
    assert LoginRoutineRunner._share_card_state(mail_only_in_roi.text) == "unknown"

    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            missing_go,
        ]
    )
    result = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui), "share_reward"))
    assert result.status == "failed"
    assert "识别失败" in result.message
    diag_dir = tmp_path / "IdentityV-Assistant" / "logs" / "share_diag"
    assert list(diag_dir.glob("card_unknown_*.png"))
    assert list(diag_dir.glob("card_unknown_*.json"))


def test_click_share_waits_past_stale_card_and_clicks_exact_share_button() -> None:
    stale_card = _card_frame(
        _result("本周登录", 262, 245),
        _result("已领取", 360, 459),
        _result("本周首次分享", 1463, 631, conf=0.999, w=244, h=52),
        _result("分享可领取线索奖励", 1401, 698, conf=0.999, w=317, h=60),
        _card_roi_item("点击分享", 1439, 880),
    )
    dialog = _card_frame(
        _result("本周首次分享", 820, 280, conf=0.99, w=280, h=52),
        _result("分享可领取线索奖励", 760, 340, conf=0.99, w=360, h=48),
        _result("取消", 760, 620, conf=0.95, w=120, h=44),
        _result("分享", 1040, 620, conf=0.95, w=120, h=44),
    )
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            stale_card,
            stale_card,
            stale_card,
            dialog,
            _card_frame(_result("本周登录", 262, 245), _card_roi_item("已领取", 1439, 880)),
        ],
        advance_on_sleep_after="open_share_panel",
    )
    result = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui), "share_reward"))
    assert result.status == "done"
    confirm_clicks = [meta for meta in ui.click_meta if meta["action"] == "confirm_share"]
    assert confirm_clicks and confirm_clicks[0]["exact"] is True
    assert confirm_clicks[0]["matched"] == "分享"


def test_share_dialog_without_cancel_saves_diag_and_returns_failed(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    card = _card_frame(
        _result("本周登录", 262, 245),
        _result("本周首次分享", 1463, 631, conf=0.999, w=244, h=52),
        _result("分享可领取线索奖励", 1401, 698, conf=0.974, w=317, h=60),
        _card_roi_item("点击分享", 1439, 880),
    )
    dialog_no_cancel = _card_frame(
        _result("本周首次分享", 820, 280, conf=0.99, w=280, h=52),
        _result("分享", 1040, 620, conf=0.96, w=120, h=44),
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
    )
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            card,
            dialog_no_cancel,
        ]
    )
    result = asyncio.run(LoginRoutineRunner._run_share_reward(_runner(ui), "share_reward"))
    assert result.status == "failed"
    assert "取消" in result.message
    assert "confirm_share" not in _action_names(ui)

    diag_dir = tmp_path / "IdentityV-Assistant" / "logs" / "share_diag"
    pngs = list(diag_dir.glob("panel_unknown_*.png"))
    jsons = list(diag_dir.glob("panel_unknown_*.json"))
    assert pngs and jsons
    dump = json.loads(jsons[0].read_text(encoding="utf-8"))
    assert dump["tag"] == "panel_unknown"
    assert dump["image_shape"] == [1080, 1920, 3]
    assert {item["text"] for item in dump["items"]} == {"本周首次分享", "分享"}


def test_legacy_rollback_when_verify_flag_disabled() -> None:
    missing_go = _card_frame(*_real_card_items(include_go=False))
    assert (
        LoginRoutineRunner._share_card_state(missing_go.text, verify_status=False) == "claimed"
    )
    read_all_only = _card_frame(_result("一键已读", 375, 862, w=142, h=37))
    assert LoginRoutineRunner._share_mail_state(read_all_only.text, verify_status=False) == "claimed"

    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            missing_go,
        ]
    )
    result = asyncio.run(
        LoginRoutineRunner._run_share_reward(_runner(ui, verify=False), "share_reward")
    )
    assert result.status == "skipped_already"
    assert result.message == "登录分享奖励已领完"


def _sample_login_share_items(*, include_claim: bool = True, include_makeup: bool = True, cards: int = 2) -> tuple[OcrResult, ...]:
    items = [
        _result("第四十六赛季", 160, 23, conf=0.993, w=338, h=53),
        _result("本周登录", 262, 244, conf=0.994, w=267, h=94),
        _result("第1天", 307, 374, conf=0.977, w=94, h=52),
        _result("第2天", 553, 349, conf=0.992, w=92, h=52),
        _result(f"?拥有补签卡{cards}", 689, 784, conf=0.955, w=270, h=62),
        _result("本周首次分享", 1463, 631, conf=0.999, w=244, h=52),
        _result("点击分享", 1420, 854, conf=0.987, w=228, h=111),
        _result("登录分享", 57, 869, conf=0.998, w=142, h=40),
    ]
    if include_claim:
        items.append(_result("点击领取", 322, 557, conf=0.996, w=137, h=53))
    else:
        items.append(_result("已领取", 322, 557, conf=0.996, w=137, h=53))
    if include_makeup:
        items.append(_result("点击补签", 568, 530, conf=0.996, w=136, h=54))
    return tuple(items)


def test_weekly_checkin_only_claims_day_tile_and_skips_share_card() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(*_sample_login_share_items()),
            _card_frame(*_sample_login_share_items(include_claim=False)),
        ]
    )
    runner = _runner(ui, weekly_share_enabled=False, use_makeup_card=False)
    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))
    assert result.status == "done"
    assert "已领取 1 天" in result.message
    names = _action_names(ui)
    assert "claim_login_share" in names
    assert "claim_login_makeup" not in names
    assert "open_share_panel" not in names
    assert "confirm_share" not in names


def test_weekly_checkin_only_uses_makeup_card_when_enabled() -> None:
    makeup_prompt = _card_frame(
        _result("是否消耗一张补签卡进行补签？", 661, 438, conf=0.989, w=579, h=42),
        _result("取消", 683, 595, conf=0.996, w=94, h=51),
        _result("确定", 1142, 593, conf=0.999, w=98, h=54),
    )
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(*_sample_login_share_items(include_claim=True, include_makeup=True, cards=2)),
            _card_frame(*_sample_login_share_items(include_claim=False, include_makeup=True, cards=2)),
            makeup_prompt,
            _card_frame(*_sample_login_share_items(include_claim=False, include_makeup=False, cards=1)),
        ]
    )
    runner = _runner(ui, weekly_share_enabled=False, use_makeup_card=True)
    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))
    assert result.status == "done"
    assert "已领取 1 天" in result.message
    assert "已补签 1 天" in result.message
    names = _action_names(ui)
    assert "claim_login_share" in names
    assert "claim_login_makeup" in names
    assert "use_makeup_card" in names
    assert "open_share_panel" not in names


def test_weekly_checkin_only_skips_makeup_when_zero_cards_and_already_claimed() -> None:
    ui = _FakeUi(
        [
            _frame("编辑大厅", "危机", "互动"),
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(*_sample_login_share_items(include_claim=False, include_makeup=True, cards=0)),
        ]
    )
    runner = _runner(ui, weekly_share_enabled=False, use_makeup_card=True)
    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))
    assert result.status == "skipped_already"
    names = _action_names(ui)
    assert "claim_login_makeup" not in names
    assert "open_share_panel" not in names


def test_weekly_share_default_is_enabled_in_schema() -> None:
    from config.schema import LoginRoutineConfig

    assert LoginRoutineConfig().share_weekly_share_enabled is True


def test_personal_profile_share_flow_claims_via_social_mail() -> None:
    profile = _card_frame(
        _result("个人档案", 77, 251, w=144, h=41),
        _result("我的战斗", 21, 351, w=142, h=41),
        _result("我的收集", 21, 452, w=143, h=41),
        _result("更换角色侧写", 578, 959, w=207, h=48),
        _result("分享", 57, 1000, w=70, h=42),
    )
    sheet = _card_frame(
        _result("分享至：", 173, 980, w=122, h=43),
        _result("朋友圈", 357, 1020, w=92, h=35),
        _result("微信好友", 486, 1020, w=121, h=35),
        _result("保存本地", 1605, 1020, w=120, h=35),
    )
    success = _card_frame(
        _result("分享成功", 874, 490, w=178, h=48),
        _result("分享至：", 173, 980, w=122, h=43),
        _result("朋友圈", 357, 1020, w=92, h=35),
    )
    home = _frame("编辑大厅", "危机", "互动")
    social = _frame("好友", "邮件", "战队", "查找好友")
    mail = _frame("邮件", "一键领取")
    confirmed = _frame("确认记录")
    ui = _FakeUi(
        [
            home,
            _frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享"),
            _card_frame(
                _result("本周登录", 262, 245),
                _result("已领取", 360, 459),
                _result("本周首次分享", 1463, 631, w=244, h=52),
                _card_roi_item("点击分享", 1439, 880),
            ),
            profile,
            sheet,
            success,
            profile,
            home,
            home,
            social,
            mail,
            confirmed,
            home,
        ],
    )
    runner = _runner(ui, weekly_share_enabled=True, use_makeup_card=False)
    runner._run_mail_daily = lambda n: LoginRoutineRunner._run_mail_daily(runner, n)
    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))
    assert result.status == "done"
    names = _action_names(ui)
    assert "profile_open_share_sheet" in names
    assert "share_sheet_pick_target" in names
    assert names.count("share_exit_to_home_1") == 1
    assert names.count("share_exit_to_home_2") == 1
    assert "open_mail" in names
    assert "open_mail_tab" in names
    assert "claim_all_mail" in names

