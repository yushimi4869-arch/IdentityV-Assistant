from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

from app.context import AutomationContext
from core.models import Point
from tasks.base import TaskControl
from tasks.ui_automation import UiAutomation

HOME_LABELS = ("编辑大厅", "危机")
MODE_SELECT_LABELS = ("排位模式", "混沌纷争", "日记推理", "加页手记", "自由匹配")
MATCHING_LABELS = ("取消匹配", "匹配中", "正在匹配", "准备中", "已准备")
JOURNAL_LOBBY_LABELS = ("开始推演",)
HUNTER_START_LABELS = ("开始案件还原",)
HUNTER_CHOICE_LABELS = ("选择监管者", "监管者", "选择角色")
RANK_CLOSED_LABELS = ("未开放", "暂未开放", "尚未开放", "未到开放时间", "今日已结束", "不在开放时间")
# Only menu-like screens may be backed out of with ESC; an unknown in-match
# HUD must be left to the mode FSM (ESC there opens the surrender menu).
MENU_HINTS = (
    "商城", "推理之径", "活动", "协会", "个人档案", "好友", "设置", "邮件",
    "排位", "混沌纷争", "日记推理", "加页手记", "赛季", "传统排位",
)

HOME_MODE_SELECT = Point(1800, 760)
HOME_BACK = Point(46, 80)
# Client-space fallbacks used when the calligraphic menu text is not OCR-able.
RANK_ENTRY_CLICK = Point(780, 310)
RANK_TRADITIONAL_CLICK = Point(565, 455)
DIARY_ENTRY_CLICK = Point(775, 690)
CHAOS_ENTRY_CLICK = Point(1115, 460)
BLACKJACK_ENTRY_CLICK = Point(555, 310)


@dataclass(frozen=True)
class ModeEntryResult:
    status: str          # already | entered | closed | unknown
    mode: str
    detail: str = ""


class ModeEntry:
    """Route a mode task from the lobby, or leave an in-game screen untouched."""

    def __init__(self, ctx: AutomationContext, control: TaskControl, mode: str, *, timeout: float = 35.0) -> None:
        self.ctx = ctx
        self.control = control
        self.mode = mode
        # Do not borrow the mode task's game budget: this is only navigation.
        self.ui = UiAutomation(ctx, control, monotonic() + max(12.0, timeout), "mode_entry")

    async def ensure(self) -> ModeEntryResult:
        if not all(hasattr(self.ctx, name) for name in ("capture", "window", "input")):
            return ModeEntryResult("unknown", self.mode, "当前环境没有可用的游戏窗口")
        frame = await self.ui.read()
        if frame is None:
            return ModeEntryResult("unknown", self.mode, "游戏窗口不可用")

        result = await self._ensure_from(frame)
        if result.status != "unknown":
            return result
        if not self._can_back_out(getattr(frame, "text", None)):
            return result
        # Unknown screen (rank season page, mail page, ...). Backing out with ESC
        # used to be skipped entirely, so the caller's FSM spun on an unknown
        # screen until its 300 s timeout. Try one lobby round-trip first (D006).
        if not await self._return_home():
            return result
        frame = await self.ui.read()
        if frame is None:
            return result
        retry = await self._ensure_from(frame)
        return retry if retry.status != "unknown" else result

    async def _ensure_from(self, frame) -> ModeEntryResult:
        text = frame.text
        if self._already_at_entry(text):
            return ModeEntryResult("already", self.mode, "已在模式入口/匹配流程")
        if not text.has(*HOME_LABELS) and not text.has(*MODE_SELECT_LABELS):
            # Unknown screen (possibly already in a match/submenu). Never inject
            # navigation input here; the mode's own FSM owns that screen.
            return ModeEntryResult("unknown", self.mode, "当前界面不是大厅/玩法选择")
        if self.mode == "hunter_rank" and text.has(*RANK_CLOSED_LABELS):
            return ModeEntryResult("closed", self.mode, "排位当前未开放")

        if text.has(*HOME_LABELS):
            if not await self.ui.click_reference(HOME_MODE_SELECT, "open_mode_select"):
                return ModeEntryResult("unknown", self.mode, "玩法选择入口点击失败")
            frame = await self.ui.wait_for(*MODE_SELECT_LABELS, timeout=8)
            if frame is None:
                return ModeEntryResult("unknown", self.mode, "未识别到玩法选择页")
            text = frame.text
        elif not text.has(*MODE_SELECT_LABELS):
            return ModeEntryResult("unknown", self.mode, "当前界面不是大厅/玩法选择")

        if self.mode == "journal":
            return await self._enter_journal(frame)
        if self.mode == "hunter_match":
            return await self._enter_hunter(frame, ranked=False)
        if self.mode == "hunter_rank":
            return await self._enter_hunter(frame, ranked=True)
        if self.mode == "blackjack":
            return await self._enter_blackjack(frame)
        return ModeEntryResult("unknown", self.mode, "未知模式")

    def _can_back_out(self, text) -> bool:
        has = getattr(text, "has", None)
        return bool(has and has(*MENU_HINTS))

    async def _return_home(self) -> bool:
        automation = getattr(getattr(self.ctx, "config", None), "automation", None)
        if not bool(getattr(automation, "mode_entry_return_home_enabled", True)):
            return False
        presses = int(getattr(automation, "mode_entry_return_home_esc_max", 3) or 0)
        for _ in range(presses):
            if not await self.ui.press("esc", "return_home_esc"):
                break
            frame = await self.ui.wait_for(*HOME_LABELS, timeout=2)
            if frame is not None:
                return True
        if await self.ui.click_reference(HOME_BACK, "return_home_back"):
            frame = await self.ui.wait_for(*HOME_LABELS, *MODE_SELECT_LABELS, timeout=3)
            return frame is not None
        return False

    def _already_at_entry(self, text) -> bool:
        if text.has(*MATCHING_LABELS):
            return True
        if self.mode == "journal" and text.has(*JOURNAL_LOBBY_LABELS):
            return True
        if self.mode in ("hunter_match", "hunter_rank") and text.has(*HUNTER_START_LABELS):
            return True
        # The blackjack "start case" screen is the equivalent of the hunter
        # start-case screen; from there the normal FSM takes over.
        if self.mode == "blackjack" and text.has(*HUNTER_START_LABELS):
            return True
        return False

    async def _enter_journal(self, frame) -> ModeEntryResult:
        if frame.text.has(*JOURNAL_LOBBY_LABELS):
            return ModeEntryResult("already", self.mode, "已在加页手记大厅")
        if not await self.ui.click_text("加页手记", action="enter_journal"):
            return ModeEntryResult("unknown", self.mode, "加页手记入口点击失败")
        frame = await self.ui.wait_for(*JOURNAL_LOBBY_LABELS, timeout=10)
        if frame is None:
            return ModeEntryResult("unknown", self.mode, "未识别到加页手记大厅")
        return ModeEntryResult("entered", self.mode, "已进入加页手记大厅")

    async def _enter_hunter(self, frame, *, ranked: bool) -> ModeEntryResult:
        if frame.text.has(*HUNTER_START_LABELS):
            return ModeEntryResult("already", self.mode, "已在监管者准备页")
        if ranked:
            if frame.text.has(*RANK_CLOSED_LABELS):
                return ModeEntryResult("closed", self.mode, "排位当前未开放")
            if not frame.text.has("传统排位"):
                clicked = await self.ui.click_text("排位模式", action="enter_rank")
                if not clicked:
                    clicked = await self.ui.click_reference(RANK_ENTRY_CLICK, "enter_rank_fallback")
                if not clicked:
                    return ModeEntryResult("unknown", self.mode, "排位模式入口点击失败")
                frame = await self.ui.wait_for("传统排位", "未开放", "暂未开放", timeout=9)
                if frame is not None and frame.text.has(*RANK_CLOSED_LABELS):
                    return ModeEntryResult("closed", self.mode, "排位当前未开放")
            if frame is not None and frame.text.has("传统排位"):
                clicked = await self.ui.click_text("传统排位", action="enter_traditional_rank")
                if not clicked:
                    clicked = await self.ui.click_reference(RANK_TRADITIONAL_CLICK, "enter_traditional_rank_fallback")
            else:
                # The season page paints 「传统排位」 in a calligraphic font that
                # the OCR often misses; the tile itself is at a fixed point.
                clicked = await self.ui.click_reference(RANK_TRADITIONAL_CLICK, "enter_traditional_rank_fallback")
            if not clicked:
                return ModeEntryResult("unknown", self.mode, "传统排位入口点击失败")
        else:
            clicked = await self.ui.click_text("日记推理", action="enter_diary")
            if not clicked:
                clicked = await self.ui.click_reference(DIARY_ENTRY_CLICK, "enter_diary_fallback")
            if not clicked:
                return ModeEntryResult("unknown", self.mode, "日记推理入口点击失败")
        frame = await self.ui.wait_for(*HUNTER_START_LABELS, *HUNTER_CHOICE_LABELS, timeout=10)
        if frame is None:
            if ranked:
                return ModeEntryResult("closed", self.mode, "未进入传统排位，可能未到开放时间")
            return ModeEntryResult("unknown", self.mode, "未识别到监管者准备页")
        return ModeEntryResult("entered", self.mode, "已进入监管者入口")

    async def _enter_blackjack(self, frame) -> ModeEntryResult:
        if frame.text.has("黑杰克"):
            if not await self.ui.click_text("黑杰克", action="enter_blackjack"):
                return ModeEntryResult("unknown", self.mode, "黑杰克入口点击失败")
        else:
            if not await self.ui.click_text("混沌纷争", action="enter_chaos"):
                if not await self.ui.click_reference(CHAOS_ENTRY_CLICK, "enter_chaos_fallback"):
                    return ModeEntryResult("unknown", self.mode, "混沌纷争入口点击失败")
            frame = await self.ui.wait_for("黑杰克", timeout=8)
            if frame is None:
                # Fall back to the blackjack tile position on the chaos page.
                if not await self.ui.click_reference(BLACKJACK_ENTRY_CLICK, "enter_blackjack_fallback"):
                    return ModeEntryResult("unknown", self.mode, "未识别到黑杰克入口")
            elif not await self.ui.click_text("黑杰克", action="enter_blackjack"):
                if not await self.ui.click_reference(BLACKJACK_ENTRY_CLICK, "enter_blackjack_fallback"):
                    return ModeEntryResult("unknown", self.mode, "黑杰克入口点击失败")
        frame = await self.ui.wait_for(*HUNTER_START_LABELS, timeout=10)
        if frame is not None:
            return ModeEntryResult("entered", self.mode, "已进入黑杰克准备页")
        return ModeEntryResult("unknown", self.mode, "未识别到黑杰克准备页")


async def ensure_mode_entry(ctx: AutomationContext, control: TaskControl, mode: str) -> ModeEntryResult:
    result = await ModeEntry(ctx, control, mode).ensure()
    await ctx.emit(
        "log",
        level="info" if result.status in ("already", "entered") else "warning",
        source="mode_entry",
        message=f"{mode} 入口预检：{result.status} {result.detail}".strip(),
        data={"important": True},
    )
    return result

