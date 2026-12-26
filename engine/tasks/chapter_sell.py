"""Automatic chapter (辞章) selling after a settled journal round.

D006: the whole feature is gated by ``chapter_sell_enabled``.  Every failure is
captured as a ``failed`` status and never propagates out of :meth:`run_after_settle`,
so a sell mishap can never block the next round's start.

Real in-game flow (reference screenshots under
``assets/templates/chapter_sell/``):

    大厅「背包」 → 右下「一键整理」 → 左侧「出售」 →
    左筛选「辞章」 → 右筛选品质 → 「全部移入」 → 「确认出售」 → 左上返回大厅

Per quality the quality dropdown is reopened and re-picked every round; the left
「辞章」filter stays put (the filter does not auto-reset after a sale).

Structural facts confirmed on the post-move reference
``sell_after_move_all_total_28900_1922x1112.png``:

- The sell area holds only 4 columns × 2 rows = 8 slots.  「全部移入」fills only
  up to that capacity; the right-hand warehouse list can almost never be
  emptied by design.  A "list emptied after confirm" success criterion is
  structurally wrong, not an occasional miss.  Do NOT repeat 「全部移入」or
  「确认出售」to fill or clear the list — one move-all + one confirm per quality.
- ``出售总计 28900`` does NOT equal the sum of the selected item prices (the
  top-row chips and other entries feed the total under a different口径).  The
  total is only a >0 presence check; never validate it against an item-price
  sum, or legitimate sales will be misjudged.

Hard rules:
- Emptiness is judged by the right-hand grid geometry/grayscale only — never by
  the top ``当前数量 n/160`` / ``容量 n/160`` total, which counts the whole
  inventory, not the filtered quality.
- Card corner lock icons (锁形标记) are NOT a sellable/empty criterion: locked
  cards on the reference batch still move-all successfully.  No code path may
  read or branch on lock marks.
- 「批量操作」does not enter the automated flow.
- After 「确认出售」the page stays on the sell page (it does not return to the
  lobby by itself); the flow taps the top-left back arrow exactly once.

Success criterion (reversed 2026-12-11): a quality is ``success`` as soon as the
「确认出售」click itself succeeds.  Remaining items / remaining total are only
written to detail and logs; they are not retried, not re-sold, and never turn a
successful confirm into ``failed``.
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from config.schema import (
    normalize_chapter_sell_every_n,
    normalize_chapter_sell_interval,
    normalize_chapter_sell_qualities,
)

SellInterval = Literal["every", "every_n"]

QualityRect = tuple[float, float, float, float]

QUALITY_UNIQUE = "unique"
QUALITY_RARE = "rare"
QUALITY_EPIC = "epic"
QUALITY_MYTHIC = "mythic"

CHAPTER_SELL_QUALITIES: tuple[str, ...] = (
    QUALITY_UNIQUE, QUALITY_RARE, QUALITY_EPIC, QUALITY_MYTHIC,
)

QUALITY_LABELS_ZH: dict[str, str] = {
    QUALITY_UNIQUE: "独特",
    QUALITY_RARE: "奇珍",
    QUALITY_EPIC: "稀世",
    QUALITY_MYTHIC: "虚妄",
}
QUALITY_LABELS_EN: dict[str, str] = {
    QUALITY_UNIQUE: "Unique",
    QUALITY_RARE: "Rare",
    QUALITY_EPIC: "Epic",
    QUALITY_MYTHIC: "Mythic",
}

SELL_STATUS_SKIPPED = "skipped"
SELL_STATUS_SUCCESS = "success"
SELL_STATUS_FAILED = "failed"
SELL_STATUS_EMPTY = "empty"
# Move-all ran but the sell area had no positive total; skipped-class, not failed.
SELL_STATUS_MOVE_EMPTY = "move_empty"

# --- Client-area ROI (fractions of 1920×1080) -------------------------------
# Two reference crops use different screenshot offsets:
#   entry  1924×1127 → client (2, 47)
#   post-move 1922×1112 → client (1, 31)
# Fractions are client-relative, so a band measured on either crop maps onto the
# live client frame.  Bands stay loose to absorb panel drift between frames.

ROI_BACKPACK_NAV: QualityRect = (0.15, 0.93, 0.20, 0.07)   # 大厅底部「背包」导航（入口链，待真机复核）
ROI_TIDY: QualityRect = (0.65, 0.86, 0.16, 0.11)          # 仓库页右下「一键整理」entry x~0.65–0.81 y~0.87–0.96
ROI_SELL_NAV: QualityRect = (0.00, 0.50, 0.10, 0.12)      # 左侧「出售」OCR x[0.016,0.053] y[0.548,0.586]
ROI_CATEGORY_DD: QualityRect = (0.76, 0.16, 0.10, 0.12)   # 类别下拉按钮，「辞章」OCR x[0.794,0.848] y[0.180,0.219]
ROI_CATEGORY_MENU: QualityRect = (0.76, 0.22, 0.14, 0.28)  # 类别菜单，「辞章」限定于此
ROI_QUALITY_DD: QualityRect = (0.87, 0.16, 0.10, 0.12)      # 品质下拉按钮，品质 OCR x[0.889,0.927] y[0.172,0.211]
ROI_QUALITY_MENU: QualityRect = (0.83, 0.20, 0.14, 0.48)   # 品质菜单
ROI_GRID: QualityRect = (0.66, 0.23, 0.31, 0.52)           # 右侧仓库物品网格（判空，几何/灰度）
ROI_MOVE_ALL: QualityRect = (0.85, 0.85, 0.14, 0.10)       # 「全部移入」OCR x[0.870,0.967] y[0.869,0.913]
ROI_CONFIRM_SELL: QualityRect = (0.22, 0.87, 0.20, 0.10)    # 左下「确认出售」post-move x[0.292,0.394] y[0.903,0.952]
ROI_SELL_TOTAL: QualityRect = (0.10, 0.82, 0.50, 0.12)      # 「出售总计」post-move x[0.270,0.417] y[0.844,0.883]
ROI_BACK_ARROW: QualityRect = (0.012, 0.019, 0.036, 0.064)   # 左上返回门图标（实测 1920x1080 中心≈(56,51)，只点一次）
ROI_CONFIRM_MODAL: QualityRect = (0.30, 0.30, 0.40, 0.40)   # 二次确认弹窗（D006 兜底探测，默认关）


@dataclass(frozen=True)
class ChapterSellSettings:
    """Parsed sell preferences; recognition prefs stay on the shell side."""

    enabled: bool = False
    interval: SellInterval = "every_n"
    every_n: int = 5
    qualities: tuple[str, ...] = (QUALITY_UNIQUE,)
    # D006: probe a possible secondary confirm dialog; the real flow confirms
    # in one tap, so this defaults off.
    confirm_dialog_probe_enabled: bool = False
    # D006: skip a quality when the post-move sell total is 0 / unreadable,
    # instead of tapping confirm on an empty sell area. Skipped-class, never
    # failed, never retried. Default on.
    move_empty_guard_enabled: bool = True

    @classmethod
    def from_journal(cls, raw: Any) -> "ChapterSellSettings":
        """Build from the raw ``config.journal`` dict (tolerant of old configs)."""
        data = raw if isinstance(raw, dict) else {}
        return cls(
            enabled=bool(data.get("chapter_sell_enabled", False)),
            interval=normalize_chapter_sell_interval(
                data.get("chapter_sell_interval", "every_n")),
            every_n=normalize_chapter_sell_every_n(
                data.get("chapter_sell_every_n", 5)),
            qualities=tuple(normalize_chapter_sell_qualities(
                data.get("chapter_sell_qualities", [QUALITY_UNIQUE]))),
            confirm_dialog_probe_enabled=bool(
                data.get("chapter_sell_confirm_dialog_probe_enabled", False)),
            move_empty_guard_enabled=bool(
                data.get("chapter_sell_move_empty_guard_enabled", True)),
        )

    def should_sell(self, completed_cycles: int) -> bool:
        """Decide whether a sell runs after the round counted by ``completed_cycles``."""
        if not self.enabled or completed_cycles <= 0:
            return False
        if self.interval == "every":
            return True
        return completed_cycles % self.every_n == 0

    def quality_labels(self, lang: str = "zh") -> list[str]:
        labels = QUALITY_LABELS_ZH if lang != "en" else QUALITY_LABELS_EN
        return [labels[q] for q in self.qualities if q in labels]


@runtime_checkable
class ChapterSellDriver(Protocol):
    """Minimal UI driver surface; production uses a ``UiAutomation`` instance."""

    async def click_text(
        self, *labels: str, action: str,
        rect: QualityRect | None,
    ) -> bool: ...

    async def click_reference(
        self, rect: QualityRect, action: str,
    ) -> bool: ...

    async def press(self, key: str, action: str) -> bool: ...

    async def log(self, level: str, message: str) -> None: ...

    async def find_text(
        self, *labels: str, rect: QualityRect | None,
    ) -> bool: ...

    async def read_number_after(
        self, label: str, rect: QualityRect | None,
    ) -> int | None: ...

    async def grid_is_empty(
        self, rect: QualityRect,
    ) -> bool | None: ...


class ChapterSellStepFailed(RuntimeError):
    """A required on-screen text could not be located within its ROI."""

    def __init__(self, step: str, labels: tuple[str, ...]) -> None:
        super().__init__(f"step {step}: cannot locate {'/'.join(labels)}")
        self.step = step
        self.labels = labels


@dataclass
class _QualityState:
    """One-shot guard for a single quality: move-all and confirm each fire once."""

    moved: bool = False
    confirmed: bool = False

    def mark_moved(self) -> None:
        if self.moved:
            raise ChapterSellStepFailed("move_all", ("全部移入",))
        self.moved = True

    def mark_confirmed(self) -> None:
        if self.confirmed:
            raise ChapterSellStepFailed("confirm_sell", ("确认出售",))
        self.confirmed = True


class ChapterSellRunner:
    """Runs the fixed backpack sell flow after a settled round.

    The driver is injectable: production passes a ``UiAutomation``; tests pass a
    fake that records the click sequence so step order and ROI use can be asserted.
    """

    def __init__(self, driver: ChapterSellDriver, settings: ChapterSellSettings) -> None:
        self.driver = driver
        self.settings = settings
        self.last_status: str = SELL_STATUS_SKIPPED
        self.last_detail: str = ""
        self.steps: list[str] = []
        self.per_quality: list[dict[str, str]] = []

    def renew_driver(self, driver: ChapterSellDriver) -> None:
        """Swap in a driver with a fresh UI deadline before a sell attempt.

        ``UiAutomation`` carries an absolute deadline; one built when the task
        starts is already expired by the time a round settles. The runner itself
        keeps no state that depends on the old driver, so replacing it is safe.
        """
        self.driver = driver

    async def run_after_settle(self, completed_cycles: int) -> str:
        """Run the sell flow if the interval is reached; never raises.

        Returns one of :data:`SELL_STATUS_SKIPPED`, :data:`SELL_STATUS_SUCCESS`,
        :data:`SELL_STATUS_FAILED`.
        """
        self.steps = []
        self.per_quality = []
        try:
            if not self.settings.should_sell(completed_cycles):
                self.last_status = SELL_STATUS_SKIPPED
                self.last_detail = ""
                return self.last_status
            await self._log(
                "info",
                f"[chapter_sell] 到达出售间隔（completed_cycles={completed_cycles}），开始出售辞章",
            )
            await self._open_backpack()
        except Exception as error:  # noqa: BLE001 - must never break the next round
            self.last_status = SELL_STATUS_FAILED
            self.last_detail = f"{type(error).__name__}: {error}"
            await self._log(
                "error",
                f"[chapter_sell] 出售辞章失败：{self.last_detail}；已跳过，不影响下一局",
            )
            await self._close_backpack()
            return self.last_status

        per_quality: list[dict[str, str]] = []
        for quality in self.settings.qualities:
            per_quality.append(await self._sell_one_quality(quality))
        self.per_quality = per_quality
        await self._close_backpack()
        self.last_status = self._aggregate(per_quality)
        self.last_detail = "; ".join(
            f"{item['quality']}={item['status']}" for item in per_quality
        )
        if self.last_status == SELL_STATUS_SUCCESS:
            await self._log("info", "[chapter_sell] 辞章出售流程完成")
        return self.last_status

    # -- fixed flow -----------------------------------------------------------

    async def _open_backpack(self) -> None:
        await self._step("open_backpack", ("背包",), ROI_BACKPACK_NAV, "chapter_sell_open_backpack", attempts=3)
        # RapidOCR drops the stylized leading "一" on the crimson ribbon button ("键整理", conf=1.00).
        await self._step("tidy", ("一键整理", "键整理"), ROI_TIDY, "chapter_sell_tidy", attempts=4)
        await self._step("sell_nav", ("出售",), ROI_SELL_NAV, "chapter_sell_sell_nav", attempts=4)
        if not await self.driver.find_text("辞章", rect=ROI_CATEGORY_DD):
            await self._step(
                "category_dropdown", ("全部", "道具", "辞章"), ROI_CATEGORY_DD,
                "chapter_sell_category_dropdown", attempts=3,
            )
            # 「辞章」只在类别下拉菜单 ROI 内命中，避开顶部仓库 tab 的同名文本。
            await self._step(
                "category_chapter", ("辞章",), ROI_CATEGORY_MENU,
                "chapter_sell_category_chapter", attempts=3,
            )

    async def _sell_one_quality(self, quality: str) -> dict[str, str]:
        label = QUALITY_LABELS_ZH.get(quality, quality)
        state = _QualityState()
        try:
            # 每轮都重新打开右品质下拉并重新选；上一品质选完后下拉文案会变为上一品质名。
            await self._step(
                f"quality_dropdown:{label}",
                ("全部", "独特", "奇珍", "稀世", "虚妄", "普通"),
                ROI_QUALITY_DD, "chapter_sell_quality_dropdown", attempts=3,
            )
            await self._step(
                f"quality_pick:{label}", (label,), ROI_QUALITY_MENU,
                "chapter_sell_quality_pick", attempts=3,
            )

            # 判空必须发生在点「全部移入」之前；只用右侧网格几何/灰度，
            # 禁止用顶部「当前数量/容量 n/160」总量判断本品质是否有货。
            grid_empty = await self.driver.grid_is_empty(ROI_GRID)
            if grid_empty is True:
                await self._log("info", f"[chapter_sell] 品质「{label}」网格为空，跳过")
                return {"quality": quality, "status": SELL_STATUS_EMPTY, "detail": "grid empty"}

            await self._step(f"move_all:{label}", ("全部移入",), ROI_MOVE_ALL,
                             "chapter_sell_move_all")
            state.mark_moved()

            # 守卫：移入后出售区总计为 0 或读不到 → 不点确认，记 move_empty。
            # 总计只做 >0 有无判断，不校验是否等于所选物品售价之和。
            moved_total = await self.driver.read_number_after("出售总计", ROI_SELL_TOTAL)
            if self.settings.move_empty_guard_enabled and (moved_total is None or moved_total <= 0):
                await self._log("info", f"[chapter_sell] 品质「{label}」移入后无货，跳过")
                return {"quality": quality, "status": SELL_STATUS_MOVE_EMPTY,
                        "detail": "moved total absent"}

            await self._log("info", f"[chapter_sell] 品质「{label}」出售总计={moved_total}")
            await self._step(f"confirm_sell:{label}", ("确认出售",), ROI_CONFIRM_SELL,
                             "chapter_sell_confirm_sell")
            state.mark_confirmed()

            # 二次确认弹窗探测仅在 D006 开关打开时启用；真实流程一次成交，无二次弹窗。
            if self.settings.confirm_dialog_probe_enabled:
                if await self.driver.find_text("确认", "确定", "出售", rect=ROI_CONFIRM_MODAL):
                    await self._step(f"confirm_modal:{label}", ("确认", "确定", "出售"),
                                     ROI_CONFIRM_MODAL, "chapter_sell_confirm_modal")

            # 成交判定：确认点击成功即 success。剩余物品/剩余总计只记入 detail 与日志，
            # 不重试、不重复卖、不因剩余 >0 判失败。
            after_total = await self.driver.read_number_after("出售总计", ROI_SELL_TOTAL)
            remainder = f"剩余总计={after_total}" if after_total is not None else "剩余总计=读不到"
            await self._log("info", f"[chapter_sell] 品质「{label}」确认出售完成；{remainder}")
            return {"quality": quality, "status": SELL_STATUS_SUCCESS, "detail": remainder}
        except Exception as error:  # noqa: BLE001 - one quality failing must not stop the loop
            await self._log("warning", f"[chapter_sell] 品质「{label}」处理失败：{type(error).__name__}: {error}")
            return {"quality": quality, "status": SELL_STATUS_FAILED,
                    "detail": f"{type(error).__name__}: {error}"}

    async def _close_backpack(self) -> None:
        # 确认出售后页面仍停在出售页，不自动回大厅；这里只点一次左上返回箭头，
        # 禁止连点第二次。ESC 仅作 D006 兜底，默认路径不走。
        backed = False
        with contextlib.suppress(Exception):
            backed = await self.driver.find_text("返回", "主页", rect=ROI_BACK_ARROW)
            if backed:
                backed = await self.driver.click_text("返回", "主页", action="chapter_sell_back",
                                                      rect=ROI_BACK_ARROW)
        if not backed:
            with contextlib.suppress(Exception):
                frac_click = getattr(self.driver, "click_reference_fraction", None)
                if callable(frac_click):
                    backed = await frac_click(ROI_BACK_ARROW, "chapter_sell_back")
                else:
                    backed = await self.driver.click_reference(ROI_BACK_ARROW, "chapter_sell_back")
        if not backed:
            await self._log("warning", "[chapter_sell] 返回箭头未命中，ESC 兜底")
            with contextlib.suppress(Exception):
                await self.driver.press("esc", "chapter_sell_back_esc_fallback")

    # -- helpers --------------------------------------------------------------

    async def _step(
        self, step: str, labels: tuple[str, ...],
        rect: QualityRect | None, action: str,
        *, attempts: int = 1, delay_sec: float = 0.45,
    ) -> None:
        self.steps.append(step)
        total = max(1, int(attempts))
        for idx in range(total):
            ok = await self.driver.click_text(*labels, action=action, rect=rect)
            if ok:
                return
            if idx + 1 < total:
                sleep_fn = getattr(self.driver, "sleep", None)
                if callable(sleep_fn):
                    await sleep_fn(delay_sec)
                else:
                    await asyncio.sleep(delay_sec)
        raise ChapterSellStepFailed(step, labels)

    @staticmethod
    def _aggregate(per_quality: list[dict[str, str]]) -> str:
        statuses = {item["status"] for item in per_quality}
        if not statuses:
            return SELL_STATUS_SKIPPED
        # A required click that failed on a non-empty quality → failed.
        if SELL_STATUS_FAILED in statuses:
            return SELL_STATUS_FAILED
        # At least one confirm succeeded → success.
        if SELL_STATUS_SUCCESS in statuses:
            return SELL_STATUS_SUCCESS
        # Everything empty / move-empty / skipped-class.
        return SELL_STATUS_SKIPPED

    async def _log(self, level: str, message: str) -> None:
        with contextlib.suppress(Exception):
            await self.driver.log(level, message)
