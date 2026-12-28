from core.models import Point, Rect
from tasks.login_lobby_task import LoginLobbyTask
from tasks.login_routine import GUILD_ICON, LoginRoutineRunner
from vision.ocr import OcrResult
from vision.ui_text import build_snapshot
import asyncio
from types import SimpleNamespace
import numpy as np


def result(text: str, x: int = 800, y: int = 400) -> OcrResult:
    return OcrResult(text, 0.95, Rect(x, y, 120, 32))


def test_ui_text_prefers_exact_label_and_ignores_longer_substring() -> None:
    text = build_snapshot((result("点击屏幕进入游戏", 960, 884), result("进入游戏", 960, 645)))
    match = text.find("进入游戏", exact=True)
    assert match is not None
    assert match.result.text == "进入游戏"
    assert text.has("使用其他账号登录") is False


def test_account_page_is_distinguished_from_plain_landing() -> None:
    task = LoginLobbyTask()
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (result("进入游戏", 960, 645), result("使用其他账号登录", 960, 794))
    )
    assert task._classify_login_page(object()) == "account_login"

    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (result("点击屏幕进入游戏", 960, 884),)
    )
    assert task._classify_login_page(object()) == "login_landing"

    # OCR may split the landing prompt into a bare "进入游戏" at the bottom.
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (result("进入游戏", 960, 884),)
    )
    assert task._classify_login_page(object()) == "login_landing"

    # A real account-page button is in the middle of the frame.
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (result("进入游戏", 960, 645),)
    )
    assert task._classify_login_page(object()) == "account_login"


def test_makeup_prompt_only_matches_the_confirmation_dialog() -> None:
    prompt = build_snapshot(
        (
            result("是否消耗一张补签卡进行补签？", 950, 459),
            result("补签卡最多拥有3张", 836, 856),
        )
    )
    assert LoginRoutineRunner._is_makeup_prompt(prompt) is True

    normal = build_snapshot((result("点击补签", 636, 557), result("拥有补签卡2", 826, 814)))
    assert LoginRoutineRunner._is_makeup_prompt(normal) is False


class FakeRoutineUi:
    def __init__(self, frames):
        self.frames = list(frames)
        self.actions = []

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

    async def click_reference(self, point, action):
        self.actions.append((action, point))
        if len(self.frames) > 1:
            self.frames.pop(0)
        return True

    async def click_text(self, *labels, action, exact=False, exclude=(), rect=None):
        _ = (exact, exclude, rect)
        self.actions.append((action, labels))
        if len(self.frames) > 1:
            self.frames.pop(0)
        return True

    async def sleep(self, _seconds):
        return None

    async def press(self, key, action):
        self.actions.append((action, key))
        return True

    async def close_modal(self, action="close_ui_modal"):
        self.actions.append((action, "esc"))
        if len(self.frames) > 1:
            self.frames.pop(0)

    async def log(self, _level, _message):
        return None


def frame(*labels):
    return SimpleNamespace(text=build_snapshot(tuple(result(label, 300 + index * 200, 300) for index, label in enumerate(labels))))


def test_mail_daily_enters_social_then_selects_mail_tab() -> None:
    ui = FakeRoutineUi([
        frame("编辑大厅", "危机", "互动"),
        frame("好友", "邮件", "战队", "查找好友"),
        frame("邮件", "一键领取"),
        frame("确认记录"),
        frame("编辑大厅", "危机", "互动"),
    ])
    runner = SimpleNamespace(ui=ui, config=SimpleNamespace(step_timeout_sec=20))
    runner._confirm_reward = lambda: LoginRoutineRunner._confirm_reward(runner)
    result = asyncio.run(LoginRoutineRunner._run_mail_daily(runner, "daily_reward"))
    assert result.status == "done"
    assert [action for action, *_ in ui.actions][:2] == ["open_mail", "open_mail_tab"]


def test_guild_checkin_uses_the_guild_icon_and_never_opens_social() -> None:
    ui = FakeRoutineUi([
        frame("编辑大厅", "危机", "互动"),
        frame("协会商店", "签到"),
        frame("签到成功"),
        frame("编辑大厅", "危机", "互动"),
    ])
    runner = SimpleNamespace(ui=ui, config=SimpleNamespace(step_timeout_sec=20))
    runner._confirm_reward = lambda: LoginRoutineRunner._confirm_reward(runner)
    result = asyncio.run(LoginRoutineRunner._run_guild_checkin(runner, "guild_checkin"))
    assert result.status == "done"
    assert ui.actions[0][0] == "open_guild"
    assert ui.actions[0][1].x == GUILD_ICON.x and ui.actions[0][1].y == GUILD_ICON.y


def test_account_popup_screen_fallback_returns_absolute_button_point() -> None:
    task = LoginLobbyTask()
    task._external_login_window_visible = lambda: True  # type: ignore[method-assign]
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    task._capture_screen = lambda _ctx, _deadline: SimpleNamespace(image=image)  # type: ignore[method-assign]
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (
            result("OPPO oppo-932039", 960, 720),
            result("进入游戏", 1075, 809),
        )
    )

    point = task._detect_account_popup_screen(SimpleNamespace(), SimpleNamespace())

    assert point == Point(1135, 825)


def test_account_popup_screen_ignores_game_page_without_mpay_window() -> None:
    task = LoginLobbyTask()
    task._external_login_window_visible = lambda: False  # type: ignore[method-assign]
    task._capture_screen = lambda _ctx, _deadline: SimpleNamespace(  # type: ignore[method-assign]
        image=np.zeros((1080, 1920, 3), dtype=np.uint8)
    )
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (
            result("OPPO oppo-932039", 960, 720),
            result("进入游戏", 1075, 809),
        )
    )

    assert task._detect_account_popup_screen(SimpleNamespace(), SimpleNamespace()) is None


def test_account_popup_requires_a_concrete_enter_button() -> None:
    task = LoginLobbyTask()
    task._capture_screen = lambda _ctx, _deadline: SimpleNamespace(  # type: ignore[method-assign]
        image=np.zeros((1080, 1920, 3), dtype=np.uint8)
    )
    task._read_text = lambda _image: build_snapshot(  # type: ignore[method-assign]
        (result("OPPO oppo-932039", 960, 720), result("点击屏幕进入游戏", 960, 884))
    )

    assert task._detect_account_popup_screen(SimpleNamespace(), SimpleNamespace()) is None


def _routine_runner(ui):
    runner = SimpleNamespace(
        ui=ui,
        config=SimpleNamespace(
            step_timeout_sec=20,
            share_use_makeup_card=False,
            share_weekly_share_enabled=True,
            share_reward_status_verify_enabled=True,
            share_reward_mail_retry_max=2,
        ),
    )
    runner._confirm_reward = lambda: LoginRoutineRunner._confirm_reward(runner)
    runner._open_season_page = lambda action: LoginRoutineRunner._open_season_page(runner, action)
    runner._select_season_tab = lambda label, fallback, action: LoginRoutineRunner._select_season_tab(
        runner, label, fallback, action
    )
    runner._claim_visible = lambda tag, max_clicks=6: LoginRoutineRunner._claim_visible(
        runner, tag, max_clicks
    )
    runner._dismiss_blocking_overlay = lambda frame: LoginRoutineRunner._dismiss_blocking_overlay(
        runner, frame
    )
    runner._claim_share_day_tiles = lambda: LoginRoutineRunner._claim_share_day_tiles(runner)
    runner._share_card_state = lambda text: LoginRoutineRunner._share_card_state(text)
    runner._share_mail_state = lambda text: LoginRoutineRunner._share_mail_state(text)
    runner._basis_labels = lambda text: LoginRoutineRunner._basis_labels(text)
    runner._is_makeup_prompt = lambda text: False
    runner._is_mail_overlay = lambda text: LoginRoutineRunner._is_mail_overlay(text)
    runner._return_home = lambda: LoginRoutineRunner._return_home(runner)
    return runner


def test_battle_stats_opens_the_season_rail_and_claims_every_tile() -> None:
    lobby = frame("编辑大厅", "危机", "互动")
    season = frame("第四十六赛季", "剧情奖励", "娱乐周常", "对战统计", "登录分享", "已领取")
    first = frame("对战统计", "今日前三场战斗", "点击领取", "第一场")
    second = frame("今日前三场战斗", "点击领取", "第二场")
    done = frame("今日前三场战斗", "已领取", "已领取", "已领取")
    ui = FakeRoutineUi([lobby, season, first, second, done])
    runner = _routine_runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_battle_stats(runner, "battle_stats"))

    assert result.status == "done"
    assert "2" in result.message
    actions = [action for action, *_ in ui.actions]
    assert actions[0] in ("open_battle_stats_topbar", "open_battle_stats_label")
    assert "open_battle_stats_tab_point" in actions


def test_battle_stats_reports_already_claimed_without_clicking() -> None:
    lobby = frame("编辑大厅", "危机", "互动")
    season = frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享")
    done = frame("今日前三场战斗", "已领取", "已领取", "已领取")
    ui = FakeRoutineUi([lobby, season, done])
    runner = _routine_runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_battle_stats(runner, "battle_stats"))

    assert result.status == "skipped_already"
    assert all("claim" not in action for action, *_ in ui.actions)


def test_login_share_fulfils_share_task_after_claiming() -> None:
    from tasks.ui_automation import UiFrame

    lobby = frame("编辑大厅", "危机", "互动")
    season = frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享")
    def _ocr(label: str, x: int, y: int) -> OcrResult:
        return OcrResult(label, 0.95, Rect(x, y, 120, 32))

    first = UiFrame(
        window=None,
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
        text=build_snapshot((
            _ocr("本周登录", 300, 260),
            _ocr("登录分享", 100, 880),
            _ocr("点击领取", 400, 560),
            OcrResult("前往领取", 0.95, Rect(1440, 880, 180, 48)),
        )),
    )
    second = UiFrame(
        window=None,
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
        text=build_snapshot((
            _ocr("本周登录", 300, 260),
            _ocr("登录分享", 100, 880),
            _ocr("已领取", 400, 560),
            OcrResult("前往领取", 0.95, Rect(1440, 880, 180, 48)),
        )),
    )
    panel = UiFrame(
        window=None,
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
        text=build_snapshot((
            OcrResult("取消", 0.95, Rect(720, 620, 100, 40)),
            OcrResult("分享", 0.95, Rect(1060, 620, 100, 40)),
        )),
    )
    after = UiFrame(
        window=None,
        image=np.zeros((1080, 1920, 3), dtype=np.uint8),
        text=build_snapshot((
            _ocr("本周登录", 300, 260),
            OcrResult("已领取", 0.95, Rect(1440, 880, 180, 48)),
        )),
    )
    ui = FakeRoutineUi([lobby, season, first, second, panel, after])
    runner = _routine_runner(ui)

    result = asyncio.run(LoginRoutineRunner._run_share_reward(runner, "share_reward"))

    assert result.status == "done"
    actions = [action for action, *_ in ui.actions]
    assert "open_login_share_tab_point" in actions
    assert "open_share_panel" in actions
    assert "confirm_share" in actions


def test_return_home_exits_mail_subpage_immediately_without_esc_loop() -> None:
    mail_page = frame("选择一封邮件", "一键已读")
    home = frame("编辑大厅", "危机", "互动")
    ui = FakeRoutineUi([mail_page, home])
    runner = _routine_runner(ui)

    asyncio.run(LoginRoutineRunner._return_home(runner))

    actions = [action for action, *_ in ui.actions]
    assert actions == ["return_home_back"]


def test_battle_stats_claims_via_template_match_and_reports_not_ready(monkeypatch) -> None:
    import tasks.login_routine as lr

    lobby = frame("编辑大厅", "危机", "互动")
    season = frame("第四十六赛季", "剧情奖励", "对战统计", "登录分享")
    tilted = frame("对战统计", "今日前三场战斗")
    done = frame("对战统计", "今日前三场战斗", "已领取")
    ui = FakeRoutineUi([lobby, season, tilted, done])
    runner = _routine_runner(ui)

    calls = {"count": 0}

    def fake_match(_frame):
        calls["count"] += 1
        if calls["count"] <= 2:
            return [Point(500, 600)], 0
        return [], 1

    monkeypatch.setattr(lr, "_match_battle_templates", fake_match)
    result = asyncio.run(LoginRoutineRunner._run_battle_stats(runner, "battle_stats"))
    assert result.status == "done"
    assert "battle_stats_claim_tpl" in [a for a, *_ in ui.actions]

    # When 0/3 matches are played (no 点击领取, no 已领取, 0 templates), status is not_ready.
    monkeypatch.setattr(lr, "_match_battle_templates", lambda _f: ([], 0))
    ui_pending = FakeRoutineUi([lobby, season, frame("对战统计", "今日前三场战斗", "0/3")])
    pending = asyncio.run(LoginRoutineRunner._run_battle_stats(_routine_runner(ui_pending), "battle_stats"))
    assert pending.status == "not_ready"


def test_battle_claim_task_completes_cleanly(monkeypatch) -> None:
    import tasks.battle_claim_task as bc
    from core.enums import TaskFinishReason
    from tasks.base import TaskControl
    from tasks.login_routine import RoutineResult

    called: list[bool] = []

    class FakeRunner:
        def __init__(self, _ctx, _control, _deadline) -> None:
            pass

        async def run_battle_stats_only(self, *, return_home: bool = True):
            called.append(return_home)
            return RoutineResult("battle_stats", "done", "已领取 1 项")

    monkeypatch.setattr(bc, "LoginRoutineRunner", FakeRunner)
    emitted: list[tuple[str, dict]] = []

    async def fake_emit(kind: str, **payload) -> None:
        emitted.append((kind, payload))

    ctx = SimpleNamespace(emit=fake_emit)
    reason = asyncio.run(bc.BattleClaimTask().run(ctx, TaskControl()))
    assert reason is TaskFinishReason.COMPLETED
    assert called == [True]
    assert emitted and emitted[-1][1]["source"] == "battle_claim"


