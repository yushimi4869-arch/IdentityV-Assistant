from __future__ import annotations

import asyncio
import ctypes
import os
import random
import time
from dataclasses import dataclass
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any

from app.context import AutomationContext
from capture.mss_capture import MssCapture
from core.enums import TaskFinishReason
from core.models import CoordinateSpace, Point, Rect
from input.windows_sendinput import ForegroundLostError, window_at_screen_point
from input.uia_click import click_named_button
from input.msaa_click import msaa_click_at_point
from tasks.base import AutomationTask, TaskControl
from tasks.login_routine import LoginRoutineRunner
from tasks.ui_automation import TaskCancelled
from vision.blackjack_detector import BlackjackDetector
from vision.home_detector import detect_home_book
from vision.login_detector import is_activity_popup, is_announcement, is_login_landing, is_platform_choice
from vision.ocr import RapidOcrEngine
from vision.ui_text import build_snapshot


class _TaskStopped(Exception):
    pass


_STAGE_LABELS = {
    "announcement": "公告页",
    "account_login": "账号登录弹窗",
    "platform_choice": "平台选择页",
    "login_landing": "点击进入页",
    "activity_popup": "活动弹窗",
    "activity_page": "活动页",
    "lobby_song_popup": "大厅歌声弹窗",
    "journal_settle": "对局结算页",
    "journal_active": "加页手记/对局内画面",
    "game_updating": "游戏更新/下载资源页",
    "game_update_error": "游戏下载失败弹窗",
    "home_lobby": "归宿大厅",
}

_ANNOUNCEMENT_OCR_HINTS = ("公告", "维护", "更新", "知道了", "活动", "版本", "修复")
_DEFAULT_ANNOUNCEMENT_HEURISTIC_MAX = 8
_UPDATE_PROGRESS_HINTS = (
    "正在下载",
    "下载资源",
    "下载进度",
    "资源下载",
    "资源更新",
    "正在更新",
    "版本更新",
    "补丁更新",
    "正在校验",
    "校验文件",
    "正在解压",
    "解压资源",
    "下载速度",
)
_UPDATE_ERROR_HINTS = ("下载失败", "更新失败", "解压失败", "校验失败")


def _integrity_pair(hwnd: int) -> tuple[str, str]:
    """Return (engine integrity, window owner integrity) as "0x2000"-style text."""

    from window.automation import _integrity_level

    pid = wintypes.DWORD(0)
    try:
        ctypes.windll.user32.GetWindowThreadProcessId(
            wintypes.HWND(hwnd), ctypes.byref(pid)
        )
    except Exception:
        return "unknown", "unknown"
    return _integrity_level(), _integrity_level(int(pid.value))


def _integrity_value(text: str) -> int | None:
    if text.startswith("0x"):
        try:
            return int(text, 16)
        except ValueError:
            return None
    return None


def _is_lower_integrity(engine: str, game: str) -> bool:
    """True when Windows UIPI would drop the engine's input for the game window."""

    engine_value = _integrity_value(engine)
    game_value = _integrity_value(game)
    if engine_value is None or game_value is None:
        return False
    return engine_value < game_value


@dataclass
class _ActiveDeadline:
    expires_at: float


class LoginLobbyTask(AutomationTask):
    """Select a login platform, dismiss startup pages, and wait for the home lobby."""

    def __init__(self) -> None:
        self._ocr = RapidOcrEngine()
        self._ocr_warning_logged = False
        self._screen_capture: MssCapture | None = None
        # Absolute screen-space point for the account dialog when it is a
        # separate top-level window outside the game's captured client area.
        self._account_screen_point: Point | None = None
        # Live progress reporting for the 运行日志 page.  Without these lines a
        # stuck login produced no log output at all until the 300 s timeout.
        self._log_stage: str | None = None
        self._action_count = 0
        self._unchanged_streak = 0
        self._no_response_warned = False
        # Some builds ignore SendInput and only read legacy window messages.
        # Switch transports automatically once clicks stop changing the frame.
        self._post_message_mode = False
        self._last_heartbeat = 0.0
        # OCR-derived click point for the lobby "song" popup's 稍后查看 button;
        # None means "fall back to the calibrated centre" (see run()).
        self._song_popup_point: Point | None = None
        # ★ 2026-12-19 b41（D006 可回退）：登录超时自愈记账。
        #   12-18 夜登录阶段 600s 零识别（游戏停在网络错误/维护页），任务直接
        #   TIMEOUT 后闲置。这里记录「连续未识别」的起点、上次恢复动作时间与次数。
        self._none_since = 0.0
        self._last_recover_at = 0.0
        self._recover_clicks = 0
        self._last_frame: Any = None
        # D006 guard against bright non-announcement frames looping forever.
        self._announcement_guard_enabled = True
        self._announcement_from_heuristic = False
        self._heuristic_announcement_exhausted = False
        self._last_ocr_snippet = "（空）"
        self._update_started_at = 0.0
        self._last_update_log_at = 0.0
        self._update_retry_count = 0
        self._update_retry_point: Point | None = None

    async def run(self, ctx: AutomationContext, control: TaskControl) -> TaskFinishReason:
        deadline = _ActiveDeadline(monotonic() + ctx.config.automation.login_timeout_seconds)
        try:
            window = await self._wait_for_window(ctx, control, deadline)
            await self._log(
                ctx,
                "登录进大厅：开始识别登录画面"
                f"（超时 {ctx.config.automation.login_timeout_seconds} 秒，"
                f"窗口 hwnd={window.hwnd}，"
                f"客户区 {window.client_rect.width}×{window.client_rect.height}）",
            )
            self_integrity, game_integrity = _integrity_pair(window.hwnd)
            await self._log(
                ctx,
                f"权限检查：引擎完整性={self_integrity}，游戏完整性={game_integrity}",
            )
            if _is_lower_integrity(self_integrity, game_integrity):
                raise RuntimeError(
                    "引擎权限低于游戏，Windows 会静默丢弃注入的点击与按键，"
                    f"界面会看起来完全没反应（引擎={self_integrity}，游戏={game_integrity}）。"
                    "请用管理员身份运行助手后重试。"
                )
            await self._random_delay(
                ctx,
                control,
                350,
                ctx.config.automation.click_interval_jitter_ms,
                deadline,
            )
            last_action_stage = ""
            last_action_at = 0.0
            account_click_index = 0
            account_screen_click_index = 0
            activity_click_index = 0
            announcement_click_index = 0
            announcement_clicks = 0
            announcement_streak = 0
            heuristic_announcement_streak = 0
            self._announcement_guard_enabled = bool(
                getattr(ctx.config.automation, "login_announcement_guard_enabled", True)
            )
            raw_heuristic_limit = getattr(
                ctx.config.automation, "login_announcement_heuristic_max", None
            )
            heuristic_limit = (
                _DEFAULT_ANNOUNCEMENT_HEURISTIC_MAX
                if raw_heuristic_limit is None
                else int(raw_heuristic_limit)
            )
            self._heuristic_announcement_exhausted = False
            self._announcement_from_heuristic = False
            self._update_wait_enabled = bool(
                getattr(ctx.config.automation, "login_game_update_wait_enabled", True)
            )
            self._update_started_at = 0.0
            self._last_update_log_at = 0.0
            self._update_retry_count = 0
            while True:
                try:
                    stage, window, deadline = await self._wait_for_confirmed_stage(ctx, control, deadline)
                except TimeoutError as wait_error:
                    # ★ 2026-12-19 b41（D006 回退：login_timeout_retry_max=0）：
                    #   整段识别超时先落最后一帧取证，再按 ESC 关弹窗、换新 deadline
                    #   重试，最多 N 次；仍失败才按原逻辑 TIMEOUT。
                    retries = int(getattr(self, "_timeout_retries", 0))
                    limit = int(getattr(ctx.config.automation, "login_timeout_retry_max", 2) or 0)
                    announcement_stagnant = (
                        self._announcement_guard_enabled
                        and heuristic_limit > 0
                        and self._log_stage == "announcement"
                        and announcement_streak >= heuristic_limit
                    )
                    if retries >= limit or announcement_stagnant:
                        if announcement_stagnant:
                            self._dump_timeout_frame()
                            await self._log(
                                ctx,
                                f"公告页连续处理 {announcement_streak} 次仍未退出且识别超时，"
                                f"跳过重试（OCR={self._last_ocr_snippet}）",
                                level="warning",
                            )
                        raise
                    self._timeout_retries = retries + 1
                    self._dump_timeout_frame()
                    deadline = _ActiveDeadline(
                        monotonic() + ctx.config.automation.login_timeout_seconds)
                    await self._press_key(ctx, control, deadline, "esc", "login_timeout_recover")
                    self._none_since = 0.0
                    self._last_recover_at = 0.0
                    await self._log(
                        ctx,
                        f"登录识别超时（{wait_error}），已落最后一帧并重试 "
                        f"{self._timeout_retries}/{limit}",
                        level="warning",
                    )
                    continue
                if stage != self._log_stage:
                    self._log_stage = stage
                    self._unchanged_streak = 0
                    if stage != "announcement":
                        announcement_streak = 0
                        heuristic_announcement_streak = 0
                    await self._log(
                        ctx,
                        f"识别到登录阶段：{_STAGE_LABELS.get(stage, stage)}",
                    )
                if stage == "game_updating":
                    update_limit = int(
                        getattr(ctx.config.automation, "login_game_update_timeout_seconds", 2400)
                        or 2400
                    )
                    now = monotonic()
                    if not self._update_started_at:
                        self._update_started_at = now
                    elapsed = now - self._update_started_at
                    if elapsed >= update_limit:
                        self._dump_timeout_frame()
                        raise TimeoutError(
                            f"游戏更新/下载超过 {update_limit}s 未完成（OCR={self._last_ocr_snippet}）"
                        )
                    # Freeze login deadline while game downloads patches; never click/ESC.
                    deadline.expires_at = max(
                        deadline.expires_at,
                        now + ctx.config.automation.login_timeout_seconds,
                    )
                    self._none_since = 0.0
                    self._unchanged_streak = 0
                    if now - self._last_update_log_at >= 15.0:
                        self._last_update_log_at = now
                        await self._log(
                            ctx,
                            f"游戏正在更新/下载资源（已等待 {int(elapsed)}s/{update_limit}s，"
                            f"暂停登录超时，OCR={self._last_ocr_snippet}）",
                        )
                    await self._random_delay(
                        ctx, control, 2000, 0, deadline, freeze_deadline=True
                    )
                    continue
                if stage == "game_update_error":
                    now = monotonic()
                    if not self._update_started_at:
                        self._update_started_at = now
                    deadline.expires_at = max(
                        deadline.expires_at,
                        now + ctx.config.automation.login_timeout_seconds,
                    )
                    self._none_since = 0.0
                    self._update_retry_count += 1
                    if self._update_retry_count > 20:
                        self._dump_timeout_frame()
                        raise TimeoutError(
                            f"游戏更新连续下载失败 {self._update_retry_count - 1} 次（OCR={self._last_ocr_snippet}）"
                        )
                    pt = self._update_retry_point or Point(960, 620)
                    await self._click_plain(ctx, control, deadline, pt, "game_update_retry")
                    await self._log(
                        ctx,
                        f"检测到游戏下载失败弹窗，点击重试（{self._update_retry_count}/20，"
                        f"OCR={self._last_ocr_snippet}）",
                        level="warning",
                    )
                    await self._random_delay(
                        ctx, control, 3000, 0, deadline, freeze_deadline=True
                    )
                    continue
                if stage in {"home_lobby", "journal_active"}:
                    break
                if stage == "account_login":
                    announcement_clicks = 0
                    await self._ensure_selected_account(ctx, control, deadline)
                else:
                    # Only the account stage owns the screen-space popup point.
                    self._account_screen_point = None
                    if stage not in {"announcement", "activity_popup"}:
                        announcement_clicks = 0
                point = None
                action = ""
                if stage == "account_login" and self._account_screen_point is not None:
                    # The account card is a separate top-level window in the
                    # child session. Its button is not in the game client
                    # capture, so use an absolute point around the desktop OCR
                    # label.  OCR often reports the "进入游戏" text, not the
                    # clickable button: walk a small band before giving up on
                    # the screen-space path.
                    offsets = (
                        (0, 0),
                        (0, 35),
                        (0, -35),
                        (0, 70),
                        (0, -45),
                        (-25, 0),
                        (25, 0),
                    )
                    dx, dy = offsets[account_screen_click_index % len(offsets)]
                    point = Point(self._account_screen_point.x + dx, self._account_screen_point.y + dy)
                    action = "enter_selected_account_screen"
                    account_screen_click_index += 1
                    if account_screen_click_index >= len(offsets) * 2:
                        # The external dialog may already be gone.  Let the
                        # normal client-space candidate path take over.
                        self._account_screen_point = None
                        point = None
                        account_screen_click_index = 0
                elif stage == "account_login":
                    # Click the actual "进入游戏" text, not a fixed offset:
                    # the account card sits lower on 1600×900 clients.
                    frame = self._capture_frame(ctx, deadline)
                    if frame is not None:
                        text = self._read_text(frame.image)
                        entry = text.find("进入游戏", min_confidence=0.6)
                        if entry is not None:
                            candidate = self._ocr_base_point(frame, entry.result.bbox)
                            # The OCR snapshot can also contain the background
                            # "点击屏幕进入游戏" label.  The real account
                            # dialog button sits in the lower ~600-700 band
                            # of the 1920x1080 client; reject boxes outside it
                            # and use the calibrated dialog fallback below.
                            if 540 <= candidate.y <= 620 and account_click_index == 0:
                                point = candidate
                                action = "enter_selected_account"
                    if point is None:
                        # Different clients place the account dialog at
                        # different heights.  Walk a small vertical band on
                        # repeated attempts rather than re-clicking one bad
                        # OCR point forever.
                        candidates = (
                            Point(961, 613),
                            Point(961, 645),
                            Point(961, 575),
                            Point(961, 565),
                            Point(961, 585),
                            Point(961, 600),
                            Point(961, 560),
                            Point(961, 680),
                        )
                        point = candidates[account_click_index % len(candidates)]
                        action = "enter_selected_account"
                    account_click_index += 1
                if stage in {"announcement", "activity_popup"}:
                    if stage == last_action_stage and monotonic() - last_action_at < 2.0:
                        await self._random_delay(ctx, control, 250, 50, deadline)
                        continue
                    if (
                        stage == "announcement"
                        and self._announcement_guard_enabled
                        and heuristic_limit > 0
                        and self._announcement_from_heuristic
                        and heuristic_announcement_streak >= heuristic_limit
                    ):
                        self._heuristic_announcement_exhausted = True
                        self._dump_timeout_frame()
                        await self._log(
                            ctx,
                            f"启发式公告页连续处理 {heuristic_announcement_streak} 次仍未切换阶段且无公告 OCR，"
                            f"已停止循环并结束登录等待（OCR={self._last_ocr_snippet}）",
                            level="warning",
                        )
                        raise TimeoutError(
                            f"heuristic announcement loop (OCR={self._last_ocr_snippet})"
                        )
                    announcement_clicks += 1
                    if announcement_clicks > 2:
                        announcement_clicks = 0
                        if await self._press_key(
                            ctx, control, deadline, "esc", "dismiss_login_popup"
                        ):
                            last_action_stage = stage
                            last_action_at = monotonic()
                            if stage == "announcement":
                                announcement_streak += 1
                                if self._announcement_from_heuristic:
                                    heuristic_announcement_streak += 1
                                else:
                                    heuristic_announcement_streak = 0
                                if announcement_streak > 3:
                                    await self._log(
                                        ctx,
                                        f"公告页连续第 {announcement_streak} 次处理仍未退出"
                                        f"（来源={'启发式' if self._announcement_from_heuristic else 'OCR'}，"
                                        f"OCR={self._last_ocr_snippet}）",
                                        level="warning",
                                    )
                        continue
                if point is None and stage == "lobby_song_popup":
                    # The popup blocks login completion until one of its two
                    # buttons is pressed; 稍后查看 is the non-intrusive choice.
                    point = self._song_popup_point or Point(750, 614)
                    action = "dismiss_lobby_song_popup"
                if point is None and stage == "journal_settle":
                    # Reconnecting after an interrupted match can drop directly
                    # onto the journal settlement page instead of the lobby.
                    point = getattr(self, "_settle_continue_point", None) or Point(960, 955)
                    action = "dismiss_journal_settle"
                if point is None and stage == "activity_popup":
                    # Lobby activity/event popups vary between top-right close and
                    # full-screen top-left back door (46, 80); try both first.
                    candidates = (
                        Point(1860, 80),
                        Point(46, 80),
                        Point(1850, 60),
                        Point(1870, 100),
                        Point(65, 80),
                        Point(960, 1000),
                        Point(960, 930),
                    )
                    point = candidates[activity_click_index % len(candidates)]
                    action = "close_activity_popup"
                    activity_click_index += 1
                elif point is None and stage == "announcement":
                    # The back arrow sits at (23-70, 63-97) in a 1920x1080
                    # client; aim at its centre first and keep the older
                    # candidates as a fallback for other builds.
                    candidates = (
                        Point(46, 80),
                        Point(65, 80),
                        Point(55, 55),
                        Point(960, 1000),
                    )
                    point = candidates[announcement_click_index % len(candidates)]
                    action = "close_announcement"
                    announcement_click_index += 1
                if stage == last_action_stage and monotonic() - last_action_at < 2.0:
                    await self._random_delay(ctx, control, 250, 50, deadline)
                    continue
                if point is None:
                    point, action = self._stage_action(ctx, stage)
                if await self._click(ctx, control, deadline, stage, point, action):
                    last_action_stage = stage
                    last_action_at = monotonic()
                    if stage == "announcement":
                        announcement_streak += 1
                        if self._announcement_from_heuristic:
                            heuristic_announcement_streak += 1
                        else:
                            heuristic_announcement_streak = 0
                        if announcement_streak > 3:
                            await self._log(
                                ctx,
                                f"公告页连续第 {announcement_streak} 次处理仍未退出"
                                f"（来源={'启发式' if self._announcement_from_heuristic else 'OCR'}，"
                                f"OCR={self._last_ocr_snippet}）",
                                level="warning",
                            )
            if stage == "journal_active":
                await ctx.emit(
                    "log",
                    level="info",
                    source="login_lobby",
                    message="已识别到游戏内/加页手记画面，结束登录任务交接后续队列",
                    data={"important": True},
                )
            else:
                await ctx.emit(
                    "log",
                    level="info",
                    source="login_lobby",
                    message="Login completed and the home lobby was recognized",
                    data={"important": True},
                )
                await self._run_login_routine(ctx, control, deadline)
        except _TaskStopped:
            return TaskFinishReason.USER_STOPPED
        except TaskCancelled:
            return TaskFinishReason.USER_STOPPED
        except TimeoutError as error:
            await ctx.emit(
                "log",
                level="warning",
                source="login_lobby",
                message=f"Login timed out while waiting for {error}",
                data={"important": True},
            )
            return TaskFinishReason.TIMEOUT
        except Exception as error:
            await ctx.emit(
                "log",
                level="error",
                source="login_lobby",
                message=f"Login automation failed: {error}",
                data={"important": True},
            )
            return TaskFinishReason.ENGINE_ERROR

        return TaskFinishReason.COMPLETED

    async def _run_login_routine(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
    ) -> None:
        if not ctx.config.automation.login_routine.enabled:
            return
        # Chores have their own per-step budget; do not fail the login itself
        # because one optional screen changed.
        routine_deadline = max(
            deadline.expires_at,
            monotonic() + ctx.config.automation.login_routine.step_timeout_sec * 3,
        )
        results = await LoginRoutineRunner(ctx, control, routine_deadline).run()
        summary = ", ".join(f"{item.name}={item.status}" for item in results) or "none"
        await ctx.emit(
            "log",
            level="info" if all(item.status != "failed" for item in results) else "warning",
            source="login_lobby",
            message=f"Login routines finished: {summary}",
            data={"important": True},
        )

    async def _wait_for_window(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
    ):
        while True:
            await self._check_control(ctx, control, deadline)
            if monotonic() >= deadline.expires_at:
                break
            window = ctx.window.find_window()
            if window is not None:
                return window
            await self._random_delay(
                ctx,
                control,
                500,
                ctx.config.automation.click_interval_jitter_ms,
                deadline,
            )
        raise TimeoutError("game_window")

    async def _wait_for_confirmed_stage(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
    ):
        loading_detector = BlackjackDetector()
        loading_elapsed = 0.0
        while True:
            await self._check_control(ctx, control, deadline)
            if monotonic() >= deadline.expires_at:
                break
            window = ctx.window.find_window()
            if window is not None and window.is_minimized:
                ctx.window.bring_to_front()
                window = ctx.window.find_window()
            if window is not None and not window.is_minimized:
                ctx.memory_guard.protect()
                try:
                    frame = ctx.capture.capture(window.client_rect, window.hwnd)
                except Exception:
                    frame = None
                if frame is not None:
                    ctx.metrics.screenshots += 1
                    if loading_detector.detect(frame.image, "loading").found:
                        await self._random_delay(ctx, control, 10, 0, deadline)
                        again = ctx.capture.capture(window.client_rect, window.hwnd)
                        ctx.metrics.screenshots += 1
                        if loading_detector.detect(again.image, "loading").found:
                            loading_elapsed += 0.25
                            if loading_elapsed >= 300:
                                raise TimeoutError("loading animation")
                            await self._random_delay(
                                ctx,
                                control,
                                250,
                                0,
                                deadline,
                                freeze_deadline=True,
                            )
                            continue
                    loading_elapsed = 0.0
                    stage = self._detect_stage(frame.image)
                    self._save_stage_debug(frame, stage)
                    self._last_frame = frame
                    # ★ 2026-12-19 b41（D006 可回退）：长时间识别不到阶段时
                    #   按 OCR 点击「重试/重新连接/确定」，专治登录卡在网络错误页。
                    if stage is None and await self._recover_unknown_stage(
                            ctx, control, deadline, frame):
                        continue
                    if stage in {None, "announcement", "activity_popup", "login_landing"}:
                        # The account card can be a separate top-level window
                        # above the game.  A window-scoped WGC capture then
                        # sees only the maintenance or landing page behind it,
                        # so OCR the full desktop for the dialog's own labels
                        # and calculate an absolute screen-space button point.
                        self._account_screen_point = self._detect_account_popup_screen(
                            ctx, deadline
                        )
                        if self._account_screen_point is not None:
                            stage = "account_login"
                    elif stage != "account_login":
                        self._account_screen_point = None
                    if stage == "account_login" and self._account_screen_point is not None:
                        # The normal two-frame confirmation re-OCRs the game
                        # client, which cannot see the external dialog. The
                        # desktop OCR already found the distinctive OPPO /
                        # 网易游戏 labels and a concrete button point.
                        await ctx.emit("login_stage", stage=stage, found=True)
                        current = ctx.window.find_window()
                        if current is not None:
                            return stage, current, deadline
                    if stage and await self._confirm_stage(
                        ctx, control, deadline, window.hwnd, stage
                    ):
                        await ctx.emit("login_stage", stage=stage, found=True)
                        current = ctx.window.find_window()
                        if current is not None:
                            return stage, current, deadline
            await self._random_delay(
                ctx,
                control,
                250,
                ctx.config.automation.click_interval_jitter_ms,
                deadline,
            )
        raise TimeoutError("a recognizable login screen")

    async def _confirm_stage(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        hwnd: int,
        expected: str,
    ) -> bool:
        observations = max(2, ctx.config.vision.state_confirmation_count)
        for _ in range(observations - 1):
            await self._check_control(ctx, control, deadline)
            if monotonic() >= deadline.expires_at:
                raise TimeoutError(expected)
            await self._random_delay(ctx, control, 10, 0, deadline)
            window = ctx.window.find_window()
            if (
                window is None
                or window.hwnd != hwnd
                or window.is_minimized
            ):
                return False
            try:
                frame = ctx.capture.capture(window.client_rect, window.hwnd)
            except Exception:
                return False
            ctx.metrics.screenshots += 1
            if self._detect_stage(frame.image) != expected:
                return False
        return True

    @staticmethod
    def _account_button_visible(text: Any, frame_height: int = 1080) -> bool:
        """Return whether an account-page "进入游戏" button is visible.

        The login landing page also contains "点击屏幕进入游戏" near the
        bottom.  OCR sometimes reports the same substring as "进入游戏", so
        comparing only the text is ambiguous.  The account button sits in the
        upper two-thirds of the client, while the landing prompt is at the
        bottom edge.  The 780 px split is calibrated for 1920x1080, so scale it
        with the measured client height instead of assuming the grid.
        """
        limit = 780 * max(1, frame_height) / 1080
        for item in text.all("进入游戏", min_confidence=0.6):
            if item.bbox.top + item.bbox.height / 2 < limit:
                return True
        return False

    def _detect_stage(self, image: Any) -> str | None:
        # The activity page reuses the lobby's book-shaped battle-stats icon, so
        # the picture detector must never run before the OCR labels: otherwise a
        # stray event page is reported as the home lobby and every chore fails.
        text = self._read_text(image)
        # The lobby "song" popup dims the whole client behind a scrim and offers
        # 稍后查看 / 立即查看.  Its labels stay readable while it covers the
        # lobby, so it must be tested before the home-lobby labels below or the
        # task sits there until the login timeout.
        self._song_popup_point = None
        self._settle_continue_point = None
        self._update_retry_point = None
        self._announcement_from_heuristic = False
        self._last_ocr_snippet = self._format_ocr_snippet(text)
        update_stage = self._classify_update_stage(text, image.shape[:2] if hasattr(image, "shape") else (1080, 1920))
        if update_stage is not None:
            return update_stage
        if text.has("点击继续", "点击任意区域继续", min_confidence=0.5) and text.has(
            "迷失", "真相揭示", "带出价值", "本局提交", "本局记录", min_confidence=0.5
        ):
            cont_match = text.find("点击继续", "点击任意区域继续", min_confidence=0.5)
            if cont_match is not None:
                box = cont_match.result.bbox
                self._settle_continue_point = Point(
                    box.left + box.width // 2, box.top + box.height // 2
                )
            return "journal_settle"
        if text.has("稍后查看", min_confidence=0.5) and text.has(
            "立即查看", min_confidence=0.5
        ):
            song_match = text.find("稍后查看", min_confidence=0.5)
            if song_match is not None:
                box = song_match.result.bbox
                self._song_popup_point = Point(
                    box.left + box.width // 2, box.top + box.height // 2
                )
            return "lobby_song_popup"
        if text.has("编辑大厅", "危机", "互动", min_confidence=0.62):
            return "home_lobby"
        if text.has("近期大活动", "娱乐周常", "剧情奖励", min_confidence=0.55) or text.has(
            "活动商店", min_confidence=0.6
        ):
            return "activity_page"
        if detect_home_book(image).found:
            return "home_lobby"
        # The account page and the "click screen" landing page share the same
        # background, and the image heuristic can miss the landing page on a
        # mostly white loading frame.  OCR the labels before trusting the
        # colour detector.
        # The account card floats above the maintenance page, so its frame
        # still shows 系统公告 / 维护公告 behind the dialog.  Recognise the
        # dialog's own labels first: otherwise the loop kept clicking the page
        # underneath and never pressed 进入游戏.
        if text.has("使用其他账号登录", min_confidence=0.6):
            return "account_login"
        if (
            text.has("OPPO", min_confidence=0.35)
            or text.has("其他账号登录", min_confidence=0.35)
        ):
            return "account_login"
        if self._account_button_visible(text, image.shape[0] if hasattr(image, "shape") else 1080):
            return "account_login"
        # The current maintenance page is a full-screen announcement with a
        # top-left back arrow.  Recognize its own title before the generic
        # account labels below; the page also contains the "网易游戏" logo.
        if text.has("系统公告", "维护公告", min_confidence=0.55):
            return "announcement"
        if text.has("点击屏幕进入游戏", min_confidence=0.55):
            return "login_landing"
        if self._announcement_guard_enabled and self._is_journal_active_text(text):
            return "journal_active"
        if is_login_landing(image):
            return self._classify_login_page(image)
        if is_activity_popup(image):
            return "activity_popup"
        if is_announcement(image):
            self._announcement_from_heuristic = not text.has(
                *_ANNOUNCEMENT_OCR_HINTS, min_confidence=0.45
            )
            if (
                self._announcement_guard_enabled
                and self._announcement_from_heuristic
                and self._heuristic_announcement_exhausted
            ):
                return None
            return "announcement"
        if is_platform_choice(image):
            return "platform_choice"
        return None

    def _classify_update_stage(
        self, text: Any, shape: tuple[int, ...] = (1080, 1920)
    ) -> str | None:
        """Recognize in-game patch download/verify/retry screens (D006 toggleable)."""
        if not getattr(self, "_update_wait_enabled", True):
            return None
        # Never treat announcement/maintenance prose as an active patch download.
        if text.has("系统公告", "维护公告", "致诸位尊敬的访客", min_confidence=0.45):
            return None
        if text.has(*_UPDATE_ERROR_HINTS, min_confidence=0.45) or (
            text.has("下载", min_confidence=0.45)
            and text.has("请重新尝试", "重新尝试", min_confidence=0.45)
        ):
            height = max(1, int(shape[0])) if len(shape) >= 2 else 1080
            width = max(1, int(shape[1])) if len(shape) >= 2 else 1920
            for label in ("重新尝试", "重试", "确定"):
                hit = text.find(label, min_confidence=0.45)
                if hit is not None:
                    box = hit.result.bbox
                    self._update_retry_point = Point(
                        round((box.left + box.width / 2) * 1920 / width),
                        round((box.top + box.height / 2) * 1080 / height),
                    )
                    break
            return "game_update_error"
        if text.has(*_UPDATE_PROGRESS_HINTS, min_confidence=0.45):
            return "game_updating"
        if text.has("下载", "更新", min_confidence=0.45) and text.has(
            "MB", "KB", "GB", "%", "MB/s", "KB/s", min_confidence=0.45
        ):
            return "game_updating"
        return None

    @staticmethod
    def _is_journal_active_text(text: Any) -> bool:
        """Recognize unambiguous journal-lobby or in-match OCR anchors."""
        return (
            text.has("开始推演", min_confidence=0.55)
            or text.has("探索目标", min_confidence=0.55)
            or (
                text.has("准备阶段", min_confidence=0.55)
                and text.has("切换职业", min_confidence=0.55)
            )
            or (
                text.has("购买道具", min_confidence=0.55)
                and text.has("切换职业", min_confidence=0.55)
            )
        )

    @staticmethod
    def _format_ocr_snippet(text: Any, limit: int = 120) -> str:
        raw = getattr(text, "text", None)
        if not raw:
            words = getattr(text, "words", None)
            if words:
                raw = " ".join(str(word) for word in sorted(words))
        cleaned = " ".join(str(raw or "").split())
        if not cleaned:
            return "（空）"
        return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}..."

    def _classify_login_page(self, image: Any) -> str:
        text = self._read_text(image)
        if text.has("使用其他账号登录", min_confidence=0.65):
            return "account_login"
        if text.has("退出登录", "切换账号"):
            return "account_login"
        # The account page also contains the bottom "点击屏幕进入游戏" text,
        # but only the account page has a button in the middle of the frame.
        if self._account_button_visible(
            text, image.shape[0] if hasattr(image, "shape") else 1080
        ):
            return "account_login"
        return "login_landing"

    def _read_text(self, image: Any):
        if self._ocr is None:
            return build_snapshot(())
        try:
            return build_snapshot(self._ocr.read_text(image))
        except RuntimeError as error:
            if not self._ocr_warning_logged:
                self._ocr_warning_logged = True
                # The async path emits the warning; this sync detector cannot.
                pass
            return build_snapshot(())

    @staticmethod
    def _stage_action(ctx: AutomationContext, stage: str) -> tuple[Point, str]:
        if stage == "platform_choice":
            point = Point(1320, 600) if ctx.config.automation.login_platform == "ios" else Point(600, 600)
            return point, "select_login_platform"
        if stage == "account_login":
            return Point(961, 645), "enter_selected_account"
        if stage == "login_landing":
            return Point(961, 884), "click_screen_to_enter"
        if stage == "announcement":
            return Point(46, 80), "close_announcement"
        if stage == "activity_popup":
            return Point(65, 80), "close_activity_popup"
        if stage == "activity_page":
            # The activity page's only exit is the top-left back arrow; ESC
            # does not close it, which is why the old loop stayed there.
            return Point(46, 80), "close_activity_page"
        if stage == "journal_settle":
            return Point(960, 955), "dismiss_journal_settle"
        raise ValueError(f"unsupported login stage: {stage}")

    @staticmethod
    def _account_match_candidates(name: str, uuid: str = "") -> tuple[list[str], bool]:
        """Return ordered OCR match tokens and whether the target is an OPPO account."""
        import re

        raw_name = (name or "").strip()
        raw_uuid = (uuid or "").strip()
        combined = f"{raw_name} {raw_uuid}".lower()
        is_oppo = "oppo" in combined
        candidates: list[str] = []

        def _add(token: str) -> None:
            cleaned = token.strip()
            if len(cleaned) >= 2 and cleaned not in candidates:
                candidates.append(cleaned)

        if raw_name:
            _add(raw_name)
            stripped = re.sub(
                r"^(?:oppo|官服|官方|网易|netease|渠道服?|ios|安卓|android|pc|b站|bilibili|huawei|华为|xiaomi|小米|vivo)\s*[-_:·|/]?\s*",
                "",
                raw_name,
                flags=re.IGNORECASE,
            ).strip()
            if stripped:
                _add(stripped)
            if "@" in stripped:
                _add(stripped.split("@", 1)[0])
            for part in re.split(r"[\s·|/]+", stripped):
                if len(part) >= 3:
                    _add(part)
        if raw_uuid:
            ignore = {"idv", "phone", "default", "account", "user", "login", "netease", "oppo", "android", "ios"}
            for part in re.split(r"[-_:\s]+", raw_uuid):
                if len(part) >= 4 and part.lower() not in ignore:
                    _add(part)
        if is_oppo:
            _add("OPPO")
        return candidates, is_oppo

    @classmethod
    def _find_account_match(cls, text: Any, name: str, uuid: str = "", *, min_confidence: float = 0.4):
        candidates, _is_oppo = cls._account_match_candidates(name, uuid)
        for token in candidates:
            match = text.find(token, min_confidence=min_confidence)
            if match is not None:
                return match
        return None

    async def _ensure_selected_account(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
    ) -> None:
        """Switch the game's own account dropdown to the configured IDV-LOGIN account.

        IDV-LOGIN's persisted `auto-h55` is not always consumed by every game
        build before `create_login`; the account dialog itself is deterministic,
        so verify and select the requested name here as a fallback.
        """
        name = (ctx.config.automation.login_account_name or "").strip()
        uuid = (getattr(ctx.config.automation, "login_account_uuid", "") or "").strip()
        if not name and not uuid:
            return
        candidates, _is_oppo = self._account_match_candidates(name, uuid)
        label = name or uuid
        if self._account_screen_point is not None:
            # The account dialog is a separate native top-level popup outside
            # the game client. Verify the displayed account before short-circuiting.
            full = self._capture_screen(ctx, deadline)
            if full is None:
                return
            full_text = self._read_text(full.image)
            if self._find_account_match(full_text, name, uuid, min_confidence=0.45) is not None:
                return
            await ctx.emit(
                "log",
                level="info",
                source="login_account",
                message=f"桌面弹窗当前账号与目标「{label}」不符，尝试打开下拉切换",
                data={"important": True},
            )
            self._save_account_debug(full, "popup_mismatch")
            row_match = (
                full_text.find("OPPO", min_confidence=0.35)
                or full_text.find("切换账号", min_confidence=0.35)
                or full_text.find("使用其他账号登录", min_confidence=0.35)
                or full_text.find("其他账号", min_confidence=0.35)
            )
            if row_match is None:
                return
            window = ctx.window.find_window()
            click_pt = (
                self._ocr_base_point(
                    full,
                    row_match.result.bbox,
                    origin=(window.client_rect.left, window.client_rect.top),
                    source_size=(window.client_rect.width, window.client_rect.height),
                )
                if window is not None
                else Point(
                    round(row_match.result.bbox.left + row_match.result.bbox.width / 2),
                    round(row_match.result.bbox.top + row_match.result.bbox.height / 2),
                )
            )
            await self._tap(ctx, control, deadline, "account_login", click_pt, "open_account_dropdown")
            await self._random_delay(ctx, control, 400, 0, deadline)
            after_full = self._capture_screen(ctx, deadline)
            if after_full is None:
                return
            self._save_account_debug(after_full, "popup_after")
            after_text = self._read_text(after_full.image)
            match = self._find_account_match(after_text, name, uuid, min_confidence=0.35)
            if match is not None and window is not None:
                point = self._ocr_base_point(
                    after_full,
                    match.result.bbox,
                    origin=(window.client_rect.left, window.client_rect.top),
                    source_size=(window.client_rect.width, window.client_rect.height),
                )
                await self._tap(ctx, control, deadline, "account_login", point, "select_login_account")
                await self._random_delay(ctx, control, 400, 0, deadline)
            else:
                await ctx.emit(
                    "log",
                    level="warning",
                    source="login_account",
                    message=f"未在桌面账号下拉列表中找到目标账号: {label}（候选项: {candidates}）",
                    data={"important": True},
                )
            return
        frame = self._capture_frame(ctx, deadline)
        if frame is None:
            return
        text = self._read_text(frame.image)
        if self._find_account_match(text, name, uuid, min_confidence=0.5) is not None:
            return
        self._save_account_debug(frame, "before")
        # The account row is a dropdown; its y depends on the dialog layout.
        # Click the row itself rather than the tiny channel badge first.
        # Fixed row centre in the 1920×1080 client. OCR often picks the
        # "网易游戏" title above the row and clicks too high.
        row_y = 540
        for x in (960, 1119):
            if not await self._tap(
                ctx, control, deadline, "account_login", Point(x, row_y),
                "open_account_dropdown",
            ):
                continue
            await self._random_delay(ctx, control, 300, 0, deadline)
            frame = self._capture_frame(ctx, deadline)
            if frame is None:
                continue
            self._save_account_debug(frame, "after")
            text = self._read_text(frame.image)
            match = self._find_account_match(text, name, uuid, min_confidence=0.4)
            if match is not None:
                break
        else:
            match = None
        match = self._find_account_match(text, name, uuid, min_confidence=0.4)
        if match is None:
            # Last resort: open the official "使用其他账号登录" entry, which
            # lists saved channel accounts even if the small dropdown missed.
            entry = text.find("使用其他账号登录", min_confidence=0.35)
            if entry is None:
                entry = text.find("其他账号", min_confidence=0.35)
            target = (
                self._ocr_base_point(frame, entry.result.bbox)
                if entry is not None
                else Point(960, 750)
            )
            if await self._tap(
                ctx, control, deadline, "account_login", target,
                "use_other_account_login",
            ):
                await self._random_delay(ctx, control, 900, 0, deadline)
                frame = self._capture_frame(ctx, deadline)
                if frame is not None:
                    self._save_account_debug(frame, "other")
                    text = self._read_text(frame.image)
                    match = self._find_account_match(text, name, uuid, min_confidence=0.4)
        window = ctx.window.find_window()
        if match is None and window is not None:
            # The channel menu can be a separate native popup outside the
            # game's client area, so OCR the whole desktop as a fallback.
            full = self._capture_screen(ctx, deadline)
            if full is not None:
                self._save_account_debug(full, "full")
                full_text = self._read_text(full.image)
                await ctx.emit(
                    "log",
                    level="info",
                    source="login_account",
                    message=f"全屏账号下拉识别: {full_text.text}",
                    data={"important": True},
                )
                match = self._find_account_match(full_text, name, uuid, min_confidence=0.35)
                if match is not None:
                    client = window.client_rect
                    point = self._ocr_base_point(
                        full,
                        match.result.bbox,
                        origin=(client.left, client.top),
                        source_size=(client.width, client.height),
                    )
                    await self._tap(
                        ctx, control, deadline, "account_login", point,
                        "select_login_account",
                    )
                    await self._random_delay(ctx, control, 400, 0, deadline)
                    return
        await ctx.emit(
            "log",
            level="info" if match is not None else "warning",
            source="login_account",
            message=(
                f"账号下拉识别: {text.text}"
                if match is not None
                else f"账号下拉未匹配到目标「{label}」（候选项: {candidates}），识别文本: {text.text}"
            ),
            data={"important": True},
        )
        if match is not None:
            await self._tap(
                ctx, control, deadline, "account_login",
                self._ocr_base_point(frame, match.result.bbox),
                "select_login_account",
            )
            await self._random_delay(ctx, control, 400, 0, deadline)

    @staticmethod
    def _ocr_base_point(
        frame: Any,
        bbox: Any,
        origin: tuple[int, int] = (0, 0),
        source_size: tuple[int, int] | None = None,
    ) -> Point:
        height, width = frame.image.shape[:2]
        source_width, source_height = source_size or (width, height)
        return Point(
            round(
                (bbox.left + bbox.width / 2 - origin[0])
                * 1920 / max(source_width, 1)
            ),
            round(
                (bbox.top + bbox.height / 2 - origin[1])
                * 1080 / max(source_height, 1)
            ),
        )

    @staticmethod
    def _external_login_window_visible() -> bool:
        """Return whether the separate MPAY login top-level window exists.

        The game client often exposes "网易游戏" and "进入游戏" in its own
        maintenance/landing pages.  Treating those OCR labels as a separate
        account dialog makes login_lobby loop forever on a page it already
        recognizes.  The real account card is an MPAY_LOGIN top-level window
        outside the game's client capture.
        """
        if os.name != "nt":
            return False
        try:
            user32 = ctypes.windll.user32
            found: list[int] = []

            callback_type = ctypes.WINFUNCTYPE(
                ctypes.c_bool, wintypes.HWND, wintypes.LPARAM
            )

            def callback(hwnd: int, _: int) -> bool:
                if not user32.IsWindowVisible(hwnd):
                    return True
                class_name = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, class_name, len(class_name))
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, len(title))
                class_upper = class_name.value.upper()
                title_text = title.value.strip()
                if class_upper.startswith("MPAY_LOGIN") or (
                    "登录" in title_text and "助手" not in title_text
                ):
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    width = rect.right - rect.left
                    height = rect.bottom - rect.top
                    if width >= 300 and height >= 300:
                        found.append(int(hwnd))
                        return False
                return True

            user32.EnumWindows(callback_type(callback), 0)
            return bool(found)
        except Exception:
            return False

    def _detect_account_popup_screen(
        self, ctx: AutomationContext, deadline: _ActiveDeadline
    ) -> Point | None:
        """Find the account dialog's absolute button point on the desktop.

        The game's maintenance-announcement window is captured by WGC and does
        not contain the separate account popup.  The child-session desktop does,
        so OCR the full monitor and use the OCR box directly as a screen point.
        Only do this when the separate MPAY login top-level window is really
        present: the game's own announcement page also carries the NetEase logo
        and "进入游戏" text, and OCRing it as an external dialog used to force
        a false account_login stage after the popup had already been dismissed.
        """
        if not self._external_login_window_visible():
            return None
        frame = self._capture_screen(ctx, deadline)
        if frame is None:
            return None
        text = self._read_text(frame.image)
        if not (
            text.has("OPPO", min_confidence=0.30)
            or text.has("网易游戏", min_confidence=0.35)
            or text.has("其他账号登录", min_confidence=0.30)
        ):
            return None
        entry = text.find("进入游戏", min_confidence=0.45, exact=True)
        if entry is None:
            entry = text.find(
                "进入游戏",
                min_confidence=0.45,
                exclude=("点击屏幕进入游戏",),
            )
        if entry is None:
            return None
        self._save_account_debug(frame, "popup")
        return Point(
            round(entry.result.bbox.left + entry.result.bbox.width / 2),
            round(entry.result.bbox.top + entry.result.bbox.height / 2),
        )

    def _capture_screen(self, ctx: AutomationContext, deadline: _ActiveDeadline):
        if monotonic() >= deadline.expires_at:
            return None
        try:
            if self._screen_capture is None:
                self._screen_capture = MssCapture()
            frame = self._screen_capture.capture(None)
        except Exception:
            return None
        ctx.metrics.screenshots += 1
        return frame

    @staticmethod
    def _save_account_debug(frame: Any, suffix: str) -> None:
        try:
            import cv2

            root = Path(r"C:\ProgramData")
            path = root / f"iva-account-{suffix}.png"
            cv2.imwrite(str(path), frame.image)
        except Exception:
            pass

    async def _recover_unknown_stage(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        frame: Any,
    ) -> bool:
        """阶段持续识别不到时的有界自愈：OCR 点「重试/重新连接/确定」。

        ★ 2026-12-19 b41（D006 回退：`login_stuck_recover_enabled=False`）。
        12-18 夜真机：登录 600s 零识别（同期 idv-login 953 条
        ``network request failed``），任务直接 TIMEOUT 后闲置 2 小时。
        这里在「连续未识别 ≥ after_sec」后按间隔动作一次，最多 max 次；
        只点明确的重试类文案，找不到才退一步按 ESC，不做盲点。
        """
        cfg = ctx.config.automation
        if not bool(getattr(cfg, "login_stuck_recover_enabled", True)):
            return False
        after = float(getattr(cfg, "login_stuck_recover_after_sec", 30.0) or 30.0)
        interval = float(getattr(cfg, "login_stuck_recover_interval_sec", 20.0) or 20.0)
        limit = int(getattr(cfg, "login_stuck_recover_max", 8) or 8)
        now = monotonic()
        if not self._none_since:
            self._none_since = now
            return False
        if now - self._none_since < after:
            return False
        if self._recover_clicks >= limit:
            return False
        if self._last_recover_at and now - self._last_recover_at < interval:
            return False
        self._last_recover_at = now
        self._recover_clicks += 1
        try:
            text = self._read_text(frame.image)
        except Exception:
            text = None
        if text is not None:
            for label in ("重新连接", "重试", "重新登录", "确定"):
                item = text.find(label, min_confidence=0.55)
                if item is None:
                    continue
                point = self._ocr_base_point(frame, item.result.bbox)
                ok = await self._click_plain(
                    ctx, control, deadline, point, f"login_recover_{label}")
                await self._log(
                    ctx,
                    f"登录阶段持续未识别，点击「{label}」尝试恢复"
                    f"（{self._recover_clicks}/{limit}）"
                    + ("" if ok else "（点击未送达）"),
                    level="warning",
                )
                return ok
        ok = await self._press_key(ctx, control, deadline, "esc", "login_recover_esc")
        await self._log(
            ctx,
            f"登录阶段持续未识别且无重试文案，按 ESC 尝试关闭弹窗"
            f"（{self._recover_clicks}/{limit}）",
            level="warning",
        )
        return ok

    async def _click_plain(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        point: Point,
        action: str,
    ) -> bool:
        """不校验阶段的一次左键点击（仅供自愈路径使用，不做阶段断言）。"""
        await self._check_control(ctx, control, deadline)
        window = ctx.window.find_window()
        if window is None:
            return False
        if window.is_minimized or not window.is_foreground:
            for _ in range(3):
                ctx.window.bring_to_front()
                await asyncio.sleep(0.25)
                window = ctx.window.find_window()
                if window is not None and not window.is_minimized and window.is_foreground:
                    break
            if window is None or window.is_minimized or not window.is_foreground:
                return False
        client = CoordinateSpace().to_client(point, window.client_rect)
        radius_x = max(1, round(20 * window.client_rect.width / 1920))
        radius_y = max(1, round(20 * window.client_rect.height / 1080))
        try:
            if self._post_message_mode:
                self._post_click(window.hwnd, client)
            else:
                ctx.input.click(client, bounds=Rect(
                    client.x - radius_x, client.y - radius_y,
                    2 * radius_x + 1, 2 * radius_y + 1))
        except ForegroundLostError:
            ctx.input.release_all()
            return False
        except OSError:
            ctx.input.release_all()
            return False
        await ctx.emit("planned_action", action=action, input="left_click",
                       target={"x": client.x, "y": client.y})
        await self._random_delay(
            ctx, control, ctx.config.automation.screenshot_after_click_ms,
            ctx.config.automation.click_interval_jitter_ms, deadline)
        return True

    def _dump_timeout_frame(self) -> None:
        """登录超时/重试时把最后一帧落盘取证（★ 2026-12-19 b41）。

        旧逻辑 `stage=None` 时只在首帧写 `iva-stage-none.png`，超时那一刻的画面
        没有任何留证（12-18 夜只能靠旁证推断是网络错误页）。
        """
        frame = self._last_frame
        if frame is None:
            return
        try:
            import cv2

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = Path(r"C:\ProgramData") / f"iva-login-timeout-{stamp}.png"
            cv2.imwrite(str(path), frame.image)
        except Exception:
            pass

    def _save_stage_debug(self, frame: Any, stage: str | None) -> None:
        """Persist one frame per detected stage for post-mortem diagnosis."""
        if getattr(self, "_last_debug_stage", None) == stage:
            return
        self._last_debug_stage = stage
        try:
            import cv2

            path = Path(r"C:\ProgramData") / f"iva-stage-{stage or 'none'}.png"
            cv2.imwrite(str(path), frame.image)
        except Exception:
            pass

    def _capture_frame(self, ctx: AutomationContext, deadline: _ActiveDeadline):
        if monotonic() >= deadline.expires_at:
            return None
        window = ctx.window.find_window()
        if window is None or window.is_minimized:
            return None
        try:
            frame = ctx.capture.capture(window.client_rect, window.hwnd)
        except Exception:
            return None
        ctx.metrics.screenshots += 1
        return frame

    async def _tap(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        expected_stage: str,
        reference: Point,
        action: str,
    ) -> bool:
        await self._random_delay(
            ctx,
            control,
            ctx.config.automation.click_after_detection_ms,
            ctx.config.automation.click_interval_jitter_ms,
            deadline,
        )
        await self._check_control(ctx, control, deadline)
        window = ctx.window.find_window()
        if window is None:
            return False
        if window.is_minimized or not window.is_foreground:
            # IVA stays above the game after a UI action. Give Windows a
            # moment to finish the foreground transition before sending input.
            for _ in range(3):
                ctx.window.bring_to_front()
                await asyncio.sleep(0.25)
                window = ctx.window.find_window()
                if window is not None and not window.is_minimized and window.is_foreground:
                    break
            if window is None or window.is_minimized or not window.is_foreground:
                return False
        try:
            frame = ctx.capture.capture(window.client_rect, window.hwnd)
        except Exception:
            return False
        ctx.metrics.screenshots += 1
        if self._detect_stage(frame.image) != expected_stage:
            return False
        if not await self._confirm_stage(ctx, control, deadline, window.hwnd, expected_stage):
            return False
        await self._check_control(ctx, control, deadline)
        # WindowsClientInput expects client-space points and converts them to
        # screen coordinates itself.  Keep the reference in client space here.
        point = CoordinateSpace().to_client(reference, window.client_rect)
        radius_x = max(1, round(20 * window.client_rect.width / 1920))
        radius_y = max(1, round(20 * window.client_rect.height / 1080))
        transport = "窗口消息" if self._post_message_mode else "SendInput"
        try:
            if self._post_message_mode:
                self._post_click(window.hwnd, point)
            else:
                ctx.input.click(point, bounds=Rect(point.x - radius_x, point.y - radius_y, 2 * radius_x + 1, 2 * radius_y + 1))
        except ForegroundLostError:
            ctx.input.release_all()
            await self._log(
                ctx,
                f"点击[{action}] 已跳过：游戏窗口当前不在前台，重新聚焦后重试",
                level="warning",
            )
            return False
        except OSError as error:
            ctx.input.release_all()
            await self._log(ctx, f"点击[{action}] 失败：{error}", level="error")
            return False
        await ctx.emit(
            "planned_action",
            action=action,
            input="left_click",
            target={"x": point.x, "y": point.y},
        )
        await self._random_delay(
            ctx,
            control,
            ctx.config.automation.screenshot_after_click_ms,
            ctx.config.automation.click_interval_jitter_ms,
            deadline,
        )
        self._action_count += 1
        await self._log(
            ctx,
            f"第 {self._action_count} 次操作：点击[{action}] 目标 ({point.x},{point.y}) "
            f"阶段={_STAGE_LABELS.get(expected_stage, expected_stage)} 方式={transport}",
        )
        await self._check_click_effect(ctx, control, deadline, frame.image)
        return True

    async def _press_key(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        key: str,
        action: str,
    ) -> bool:
        """Keyboard fallback for a small dialog covered by the IVA overlay.

        Mouse clicks target screen coordinates, so the topmost IVA window can
        swallow them when it overlaps the game's left edge.  A key press goes
        to the focused game window and is not affected by that overlap.
        """
        await self._check_control(ctx, control, deadline)
        window = ctx.window.find_window()
        if window is None:
            return False
        if window.is_minimized or not window.is_foreground:
            for _ in range(3):
                ctx.window.bring_to_front()
                await asyncio.sleep(0.25)
                window = ctx.window.find_window()
                if window is not None and not window.is_minimized and window.is_foreground:
                    break
            if window is None or window.is_minimized or not window.is_foreground:
                return False
        try:
            if self._post_message_mode:
                self._post_key(window.hwnd, key)
            else:
                ctx.input.press(key)
        except ForegroundLostError:
            ctx.input.release_all()
            await self._log(
                ctx,
                f"按键[{action}] 已跳过：游戏窗口当前不在前台，重新聚焦后重试",
                level="warning",
            )
            return False
        await ctx.emit(
            "planned_action",
            action=action,
            input="key",
            target={"key": key},
        )
        await self._random_delay(
            ctx,
            control,
            ctx.config.automation.screenshot_after_click_ms,
            ctx.config.automation.click_interval_jitter_ms,
            deadline,
        )
        self._action_count += 1
        transport = "窗口消息" if self._post_message_mode else "SendInput"
        await self._log(
            ctx,
            f"第 {self._action_count} 次操作：按键[{action}] {key.upper()} 方式={transport}",
        )
        return True

    async def _tap_screen(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        screen_point: Point,
        action: str,
    ) -> bool:
        """Click an absolute screen-space point for an external login dialog."""
        await self._random_delay(
            ctx,
            control,
            ctx.config.automation.click_after_detection_ms,
            ctx.config.automation.click_interval_jitter_ms,
            deadline,
        )
        await self._check_control(ctx, control, deadline)
        probe = window_at_screen_point(screen_point)
        await ctx.emit(
            "screen_click_probe",
            point={"x": screen_point.x, "y": screen_point.y},
            window=probe,
        )
        hwnd = int(probe.get("hwnd") or 0)
        uia_ok, uia_info = click_named_button(hwnd)
        await ctx.emit(
            "screen_uia_click",
            point={"x": screen_point.x, "y": screen_point.y},
            success=uia_ok,
            window=uia_info,
        )
        if uia_ok:
            await ctx.emit(
                "planned_action",
                action=action,
                input="uia_invoke",
                target={"x": screen_point.x, "y": screen_point.y},
            )
            await self._random_delay(
                ctx,
                control,
                ctx.config.automation.screenshot_after_click_ms,
                ctx.config.automation.click_interval_jitter_ms,
                deadline,
            )
            return True
        msaa_ok, msaa_info = msaa_click_at_point(screen_point.x, screen_point.y, hwnd=hwnd)
        await ctx.emit(
            "screen_msaa_click",
            point={"x": screen_point.x, "y": screen_point.y},
            success=msaa_ok,
            window=msaa_info,
        )
        if msaa_ok:
            await ctx.emit(
                "planned_action",
                action=action,
                input="msaa_invoke",
                target={"x": screen_point.x, "y": screen_point.y},
            )
            await self._random_delay(
                ctx,
                control,
                ctx.config.automation.screenshot_after_click_ms,
                ctx.config.automation.click_interval_jitter_ms,
                deadline,
            )
            return True
        try:
            ctx.input.click_screen(screen_point)
        except Exception as error:
            ctx.input.release_all()
            await ctx.emit(
                "screen_click_error",
                point={"x": screen_point.x, "y": screen_point.y},
                error=repr(error),
            )
            return False
        await ctx.emit(
            "planned_action",
            action=action,
            input="left_click_screen",
            target={"x": screen_point.x, "y": screen_point.y},
        )
        await self._random_delay(
            ctx,
            control,
            ctx.config.automation.screenshot_after_click_ms,
            ctx.config.automation.click_interval_jitter_ms,
            deadline,
        )
        return True

    async def _click(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        stage: str,
        reference: Point,
        action: str,
    ) -> bool:
        if stage == "account_login" and self._account_screen_point is not None:
            return await self._tap_screen(ctx, control, deadline, reference, action)
        return await self._tap(ctx, control, deadline, stage, reference, action)

    @staticmethod
    async def _check_control(
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
    ) -> None:
        if not control.resumed.is_set():
            ctx.input.release_all()
            paused_at = monotonic()
            await control.wait_if_paused()
            deadline.expires_at += monotonic() - paused_at
        if control.cancelled.is_set() or ctx.cancellation.cancelled:
            raise _TaskStopped

    @staticmethod
    async def _random_delay(
        ctx: AutomationContext,
        control: TaskControl,
        base_ms: int,
        jitter_ms: int,
        deadline: _ActiveDeadline,
        *,
        freeze_deadline: bool = False,
    ) -> None:
        delay = max(0.01, (base_ms + random.uniform(-jitter_ms, jitter_ms)) / 1000)
        remaining_delay = delay
        while remaining_delay > 0:
            await LoginLobbyTask._check_control(ctx, control, deadline)
            deadline_remaining = deadline.expires_at - monotonic()
            if deadline_remaining <= 0:
                raise TimeoutError("next_screen")
            step = min(remaining_delay, deadline_remaining, 0.01)
            before = monotonic()
            await asyncio.sleep(step)
            elapsed = monotonic() - before
            remaining_delay -= elapsed
            if freeze_deadline:
                deadline.expires_at += elapsed

    @staticmethod
    async def _log(
        ctx: AutomationContext,
        message: str,
        level: str = "info",
    ) -> None:
        """Surface task progress on the 运行日志 page as it happens."""
        await ctx.emit(
            "log",
            level=level,
            source="login_lobby",
            message=message,
            data={"important": True},
        )

    async def _check_click_effect(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: _ActiveDeadline,
        before: Any,
    ) -> None:
        """Verify the click changed the frame; switch transport when it did not."""
        frame = self._capture_frame(ctx, deadline)
        if frame is None:
            return
        if self._frames_differ(before, frame.image):
            self._unchanged_streak = 0
            return
        self._unchanged_streak += 1
        if self._unchanged_streak >= 3 and not self._post_message_mode:
            self._post_message_mode = True
            await self._log(
                ctx,
                "连续 3 次点击后画面完全未变化，改用窗口消息投递鼠标/按键事件"
                "（部分游戏会丢弃 SendInput 注入的输入）",
                level="warning",
            )
            return
        if self._unchanged_streak == 6:
            await self._log(
                ctx,
                f"已连续 {self._unchanged_streak} 次操作画面零变化；"
                "若继续无响应会提前结束任务并保留取证帧",
                level="warning",
            )
        if self._unchanged_streak >= 12:
            self._save_stage_debug(frame, "no_response")
            raise TimeoutError(
                f"登录页面对 {self._unchanged_streak} 次点击/按键没有任何反应"
                "（取证帧已写入 C:\\ProgramData\\iva-stage-no_response.png）"
            )

    @staticmethod
    def _frames_differ(before: Any, after: Any) -> bool:
        try:
            import cv2
            import numpy as np

            small_before = cv2.resize(before, (48, 27), interpolation=cv2.INTER_AREA)
            small_after = cv2.resize(after, (48, 27), interpolation=cv2.INTER_AREA)
            return float(np.mean(cv2.absdiff(small_before, small_after))) > 1.5
        except Exception:
            return True

    @staticmethod
    def _post_click(hwnd: int, point: Point) -> None:
        """Deliver a click through the window queue instead of SendInput."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
        ]
        user32.PostMessageW.restype = ctypes.c_int
        lparam = (int(point.y) << 16) | (int(point.x) & 0xFFFF)
        user32.PostMessageW(int(hwnd), 0x0200, 0, lparam)
        time.sleep(0.04)
        user32.PostMessageW(int(hwnd), 0x0201, 0x0001, lparam)
        time.sleep(0.06)
        user32.PostMessageW(int(hwnd), 0x0202, 0, lparam)

    @staticmethod
    def _post_key(hwnd: int, key: str) -> None:
        """Deliver a key press through the window queue instead of SendInput."""
        scan = {"esc": 0x01, "enter": 0x1C}.get(key.lower())
        virtual = {"esc": 0x1B, "enter": 0x0D}.get(key.lower())
        if scan is None or virtual is None:
            raise ValueError(f"unsupported key: {key}")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t
        ]
        user32.PostMessageW.restype = ctypes.c_int
        down = 1 | (scan << 16)
        user32.PostMessageW(int(hwnd), 0x0100, virtual, down)
        time.sleep(0.03)
        user32.PostMessageW(int(hwnd), 0x0101, virtual, down | 0xC0000000)

