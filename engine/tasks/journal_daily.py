"""加页手记大厅每日签到（活动 → 每日签到）与奖励领取（OCR 脚手架）。

2026-12-21 起「每日签到」改为按 1924×1127 样本截图（加页手记大厅 / 点击“活动”界面 /
活动-每日签到界面 / 每日签到成功界面）标定的确定性流程：
  1. 大厅右侧「活动」→ 活动页左栏「每日签到」→ 月度日历页；
  2. 按日期（周一起始 7 列）定位今日格子：先验模型 + 日历内日期数字 OCR 平面拟合自校准；
  3. 格子内有绿色勾（G 明显高于 R/B 的像素数 ≥ ``GREEN_MIN_PIXELS``）→ 今日已签，跳过；
  4. 未签则点今日格子 → 识别「获得新记忆 / 确认记录」弹窗 → 点「确认记录」→ 复核绿勾；
  5. 回到大厅（活动/日历子页忽略 ESC，点左上角返回箭头；直到重新识别到「开始推演」）。
坐标均为 1920×1080 客户区基准。D006 可回退：``config.journal.journal_checkin=false``
即整段不执行；「任务/里程碑奖励」仍为原 OCR 实验脚手架（``journal_rewards`` 默认关）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from time import monotonic
from typing import Any

from app.context import AutomationContext
from core.models import Point
from tasks.base import TaskControl
from tasks.login_routine import LoginRoutineState, RoutineResult
from tasks.ui_automation import TaskCancelled, UiAutomation
from vision.ui_text import normalize_ui_text

# ---- 加页手记大厅 / 活动页入口（1920×1080 客户区；OCR 文字优先，坐标为回退点） ----
LOBBY_ACTIVITY_RECT = (0.88, 0.30, 0.12, 0.12)
LOBBY_ACTIVITY_POINT = Point(1836.0, 387.0)
ACTIVITY_DAILY_RECT = (0.0, 0.30, 0.13, 0.12)
ACTIVITY_DAILY_POINT = Point(89.0, 386.0)
ACTIVITY_TASK_RECT = (0.0, 0.42, 0.13, 0.14)
ACTIVITY_TASK_POINT = Point(89.0, 496.0)
CONFIRM_RECORD_POINT = Point(961.0, 966.0)
# 加页手记大厅子页（活动 / 日历 / 每日任务）左上角返回箭头；子页忽略 ESC，只认这个按钮
BACK_ARROW_POINT = Point(46.0, 80.0)

JOURNAL_LOBBY_ANCHORS = ("开始推演",)
ACTIVITY_PAGE_ANCHORS = ("精彩活动", "每日任务", "每日签到")
CALENDAR_ANCHORS = ("每日打卡", "已过期", "MON")
CHECKIN_POPUP_LABELS = ("确认记录", "获得新记忆")
CHECKIN_ALREADY_POPUP_LABELS = ("今日已签", "已签到", "已经签到", "已领取")

# ---- 「每日任务」红点检测 ROI（1920×1080 客户区归一化 l, t, r, b，2026-12-29 实测） ----
# 1924×1126 截图减去约 44px 顶部边框：大厅「活动」红点 256 px，活动页「每日任务」红点 88 px。
LOBBY_ACTIVITY_RED_DOT_RECT = (0.93, 0.25, 0.995, 0.35)
ACTIVITY_TASK_RED_DOT_RECT = (0.075, 0.43, 0.135, 0.52)
RED_DOT_MIN_PIXELS = 25
DAILY_TASK_PAGE_ANCHORS = ("提交物品", "领取奖励", "已领取", "暂未提交物品", "圣诞每日任务")
DAILY_TASK_ACTION_LABELS = ("提交物品", "领取奖励", "已领取", "暂未提交物品")
CLAIM_LABELS = ("领取奖励", "全部领取", "一键领取", "领取全部", "确认领取", "立即签到", "签到", "领取")
ALREADY_CLAIMED_LABELS = ("已领取", "今日已签", "已签到", "已完成")

# ---- 每日签到日历（1920×1080 客户区，2026-12 样本实测） ----
# 日历区域（占客户区比例 l, t, r, b），用于筛选日期数字 OCR
CALENDAR_AREA = (0.49, 0.24, 0.95, 0.82)
# 格子中心先验模型（26 个单元格中心最小二乘拟合，rms≈2px）：
#   x = CAL_X0 + CAL_DX_COL*col + CAL_DX_ROW*row
#   y = CAL_Y0 + CAL_DY_COL*col + CAL_DY_ROW*row
CAL_X0, CAL_DX_COL, CAL_DX_ROW = 1040.93, 121.46, -4.49
CAL_Y0, CAL_DY_COL, CAL_DY_ROW = 341.29, 4.84, 107.04
# 日期数字中心 → 今日格子中心（同日历实测偏移，落点在墨滴/发光区）
CAL_NUMBER_DX, CAL_NUMBER_DY = 34.0, 42.0
# 绿勾检测半窗（±46px）与像素阈值：样本已签 472–505 px，未签/已过期 0 px
CAL_CELL_HALF = 46.0
GREEN_MIN_PIXELS = 150


@dataclass(frozen=True)
class JournalDailyConfig:
    checkin_enabled: bool = True
    rewards_enabled: bool = False
    step_timeout_sec: float = 15.0

    @classmethod
    def from_journal(cls, raw: Any) -> "JournalDailyConfig":
        if callable(getattr(raw, "model_dump", None)):
            raw = raw.model_dump()
        if not isinstance(raw, dict):
            raw = {}
        raw_t = raw.get("daily_timeout_sec", 15.0)
        timeout = 15.0 if isinstance(raw_t, bool) or not isinstance(raw_t, (int, float)) else max(5.0, min(60.0, float(raw_t)))
        return cls(
            checkin_enabled=bool(raw.get("journal_checkin", True)),
            rewards_enabled=bool(raw.get("journal_rewards", False)),
            step_timeout_sec=timeout,
        )


def _solve3(rows: list[list[float]]) -> tuple[float, float, float] | None:
    """3×3 增广矩阵高斯消元；主元过小（奇异）返回 None。"""
    m = [list(map(float, row)) for row in rows]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-6:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        div = m[col][col]
        for j in range(col, 4):
            m[col][j] /= div
        for r in range(3):
            if r == col:
                continue
            factor = m[r][col]
            if factor:
                for j in range(col, 4):
                    m[r][j] -= factor * m[col][j]
    return (m[0][3], m[1][3], m[2][3])


def _fit_plane(points: list[tuple[int, int, float, float]]) -> tuple[float, float, float, float, float, float] | None:
    """最小二乘拟合 x = ax + bx*col + cx*row，y = ay + by*col + cy*row。"""
    n = len(points)
    if n < 6:
        return None
    s1 = float(n)
    sc = float(sum(p[0] for p in points))
    sr = float(sum(p[1] for p in points))
    scc = float(sum(p[0] * p[0] for p in points))
    scr = float(sum(p[0] * p[1] for p in points))
    srr = float(sum(p[1] * p[1] for p in points))

    def solve(values: list[float]) -> tuple[float, float, float] | None:
        sv = float(sum(values))
        scv = float(sum(p[0] * v for p, v in zip(points, values)))
        srv = float(sum(p[1] * v for p, v in zip(points, values)))
        return _solve3([
            [s1, sc, sr, sv],
            [sc, scc, scr, scv],
            [sr, scr, srr, srv],
        ])

    cx = solve([p[2] for p in points])
    cy = solve([p[3] for p in points])
    if cx is None or cy is None:
        return None
    return (cx[0], cx[1], cx[2], cy[0], cy[1], cy[2])


class JournalDailyRoutine:
    """加页手记大厅每日签到（确定性）与奖励领取（OCR 脚手架）。"""

    def __init__(self, ctx: AutomationContext, control: TaskControl, deadline: float,
                 *, cfg: JournalDailyConfig | None = None, ui: UiAutomation | None = None,
                 state: LoginRoutineState | None = None, today: date | None = None) -> None:
        self.ctx = ctx
        self.control = control
        self.deadline = deadline
        self.cfg = cfg or JournalDailyConfig.from_journal(getattr(ctx.config, "journal", None))
        self.ui = ui or UiAutomation(ctx, control, deadline, "journal_daily")
        self.state = state if state is not None else LoginRoutineState.load()
        self.today = today
        self._dirty = False
        self.account = (
            getattr(getattr(ctx.config, "automation", None), "login_account_uuid", "")
            or getattr(getattr(ctx.config, "automation", None), "login_account_name", "")
            or "default"
        )

    async def run(self) -> list[RoutineResult]:
        results: list[RoutineResult] = []
        if self.cfg.checkin_enabled:
            results.append(await self._run_once("journal_checkin", self._run_checkin))
        if self.cfg.rewards_enabled:
            results.append(await self._run_once(
                "journal_rewards",
                self._run_journal_rewards,
            ))
        return results

    async def _run_once(self, name: str, handler: Any) -> RoutineResult:
        prev = self.state.get(self.account, name)
        if prev in ("done", "skipped_already"):
            return RoutineResult(name, prev, "今日已完成，跳过")
        self._dirty = False
        try:
            res = await handler(name)
        except TaskCancelled:
            raise
        except TimeoutError:
            res = RoutineResult(name, "failed", "等待界面超时")
        except Exception as exc:
            res = RoutineResult(name, "failed", str(exc))
        if res.status in ("done", "skipped_already"):
            self.state.put(self.account, name, res.status)
        await self.ui.log(
            "info" if res.status in ("done", "skipped_already") else "warning",
            f"加页手记日常 {name}: {res.status} {res.message}".strip(),
        )
        if self._dirty:
            try:
                back = await self._return_lobby()
                if not back:
                    await self.ui.log("warning", "加页手记日常：未确认回到大厅（未识别到「开始推演」）")
            except TaskCancelled:
                raise
            except TimeoutError:
                pass
            except Exception as exc:
                await self.ui.log("warning", f"加页手记日常返回大厅异常：{exc}")
        return res

    # ------------------------------------------------------------------ 签到
    async def _run_checkin(self, name: str) -> RoutineResult:
        today = self.today or date.today()
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        if not frame.text.has(*JOURNAL_LOBBY_ANCHORS, min_confidence=0.55):
            return RoutineResult(name, "unavailable", "未识别到加页手记大厅「开始推演」")
        # 大厅右侧「活动」
        self._dirty = True
        opened = await self.ui.click_text(
            "活动", action="journal_checkin_open_activity",
            rect=LOBBY_ACTIVITY_RECT, min_confidence=0.6,
        )
        if not opened:
            opened = await self.ui.click_reference(LOBBY_ACTIVITY_POINT, "journal_checkin_open_activity_point")
        if not opened:
            return RoutineResult(name, "failed", "大厅「活动」入口点击失败")
        frame = await self.ui.wait_for(*ACTIVITY_PAGE_ANCHORS, timeout=6.0)
        if frame is None:
            return RoutineResult(name, "failed", "活动页未加载")
        # 活动页左栏「每日签到」
        opened = await self.ui.click_text(
            "每日签到", action="journal_checkin_open_calendar",
            rect=ACTIVITY_DAILY_RECT, min_confidence=0.6,
        )
        if not opened:
            opened = await self.ui.click_reference(ACTIVITY_DAILY_POINT, "journal_checkin_open_calendar_point")
        if not opened:
            return RoutineResult(name, "failed", "「每日签到」入口点击失败")
        frame = await self.ui.wait_for(*CALENDAR_ANCHORS, timeout=6.0)
        if frame is None:
            return RoutineResult(name, "unavailable", "每日签到日历未加载")
        return await self._checkin_on_calendar(name, frame, today)

    async def _checkin_on_calendar(self, name: str, frame: Any, today: date) -> RoutineResult:
        stamp = f"{today.month}月{today.day}日"
        center = self.calendar_cell(frame, today)
        if self._cell_has_green(frame, center):
            return RoutineResult(name, "skipped_already", f"{stamp} 已签到")
        for attempt in (1, 2):
            if not await self.ui.click_reference(center, f"journal_checkin_today_{attempt}"):
                return RoutineResult(name, "failed", "今日格子点击失败")
            popup = await self._wait_checkin_popup()
            if popup is not None:
                return await self._confirm_checkin(name, popup, center, today)
            await self.ui.sleep(0.6)
            after = await self.ui.read()
            if after is not None and self._cell_has_green(after, center):
                return RoutineResult(name, "done", f"{stamp} 签到成功")
        return RoutineResult(name, "unavailable", "点击今日格子后未出现签到弹窗")

    async def _wait_checkin_popup(self, timeout: float = 5.0) -> Any | None:
        end = monotonic() + max(0.2, timeout)
        while monotonic() < end:
            frame = await self.ui.read()
            if frame is not None and frame.text.has(
                *CHECKIN_POPUP_LABELS, *CHECKIN_ALREADY_POPUP_LABELS, min_confidence=0.55,
            ):
                return frame
            await self.ui.sleep(0.4)
        return None

    async def _confirm_checkin(self, name: str, popup: Any, center: Point, today: date) -> RoutineResult:
        stamp = f"{today.month}月{today.day}日"
        if not popup.text.has(*CHECKIN_POPUP_LABELS, min_confidence=0.55):
            label = next((k for k in CHECKIN_ALREADY_POPUP_LABELS if popup.text.has(k, min_confidence=0.55)), "已签到")
            await self._dismiss_popup()
            return RoutineResult(name, "skipped_already", f"{stamp} {label}")
        confirmed = await self.ui.click_text("确认记录", action="journal_checkin_confirm", min_confidence=0.55)
        if not confirmed:
            confirmed = await self.ui.click_reference(CONFIRM_RECORD_POINT, "journal_checkin_confirm_point")
        if not confirmed:
            return RoutineResult(name, "failed", "「确认记录」按钮点击失败")
        await self.ui.sleep(0.6)
        for _ in range(3):
            frame = await self.ui.read()
            if frame is not None and self._cell_has_green(frame, center):
                return RoutineResult(name, "done", f"{stamp} 签到成功（已点「确认记录」并复核绿勾）")
            await self.ui.sleep(0.5)
        return RoutineResult(name, "failed", f"{stamp} 已点「确认记录」但未复核到绿色勾")

    async def _dismiss_popup(self) -> None:
        for label in ("确认", "知道了", "关闭"):
            if await self.ui.click_text(label, action="journal_checkin_dismiss", min_confidence=0.6):
                return
        await self.ui.press("esc", "journal_checkin_dismiss_esc")

    # ------------------------------------------------------------ 日历几何
    @staticmethod
    def month_layout(today: date) -> tuple[int, int]:
        """返回 (当月 1 日的 weekday（周一=0）, 当月天数)。"""
        first = today.replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        return first.weekday(), (nxt - first).days

    @staticmethod
    def model_cell(col: int, row: int) -> Point:
        return Point(
            CAL_X0 + CAL_DX_COL * col + CAL_DX_ROW * row,
            CAL_Y0 + CAL_DY_COL * col + CAL_DY_ROW * row,
        )

    def calendar_cell(self, frame: Any, today: date) -> Point:
        """今日格子中心：OCR 日期数字平面拟合自校准，退化时用先验模型。"""
        offset, days = self.month_layout(today)
        today_row, today_col = divmod(offset + today.day - 1, 7)
        plane = self._fit_number_plane(frame, offset, days)
        if plane is not None:
            ax, bx, cx, ay, by, cy = plane
            return Point(
                ax + bx * today_col + cx * today_row + CAL_NUMBER_DX,
                ay + by * today_col + cy * today_row + CAL_NUMBER_DY,
            )
        return self.model_cell(today_col, today_row)

    def _fit_number_plane(self, frame: Any, offset: int, days: int) -> tuple[float, float, float, float, float, float] | None:
        img = getattr(frame, "image", None)
        if img is None or len(getattr(img, "shape", ())) < 2:
            return None
        img_h, img_w = int(img.shape[0]), int(img.shape[1])
        if img_w <= 0 or img_h <= 0:
            return None
        x_lo, y_lo, x_hi, y_hi = CALENDAR_AREA
        pts: list[tuple[int, int, float, float]] = []
        for item in frame.text.items:
            if item.confidence < 0.6:
                continue
            text = normalize_ui_text(item.text)
            if not text.isdigit() or len(text) > 2:
                continue
            value = int(text)
            if value < 1 or value > days:
                continue
            xb = (item.bbox.left + item.bbox.width / 2.0) * 1920.0 / img_w
            yb = (item.bbox.top + item.bbox.height / 2.0) * 1080.0 / img_h
            if not (x_lo * 1920.0 <= xb <= x_hi * 1920.0 and y_lo * 1080.0 <= yb <= y_hi * 1080.0):
                continue
            r, c = divmod(offset + value - 1, 7)
            model = self.model_cell(c, r)
            if abs(model.x - xb - CAL_NUMBER_DX) > 50 or abs(model.y - yb - CAL_NUMBER_DY) > 50:
                continue
            pts.append((c, r, xb, yb))
        plane = _fit_plane(pts)
        for _ in range(3):
            if plane is None:
                return None
            ax, bx, cx, ay, by, cy = plane
            kept = [
                p for p in pts
                if abs(ax + bx * p[0] + cx * p[1] - p[2]) <= 15.0
                and abs(ay + by * p[0] + cy * p[1] - p[3]) <= 15.0
            ]
            if len(kept) == len(pts):
                break
            pts = kept
            plane = _fit_plane(pts)
        if plane is None or len(pts) < 6:
            return None
        if len({p[0] for p in pts}) < 3 or len({p[1] for p in pts}) < 2:
            return None
        return plane

    @staticmethod
    def _cell_has_green(frame: Any, center: Point) -> bool:
        img = getattr(frame, "image", None)
        if img is None or len(getattr(img, "shape", ())) < 2:
            return False
        try:
            import numpy as np
        except Exception:
            return False
        img_h, img_w = int(img.shape[0]), int(img.shape[1])
        if img_w <= 0 or img_h <= 0:
            return False
        cx = center.x * img_w / 1920.0
        cy = center.y * img_h / 1080.0
        rx = max(4.0, CAL_CELL_HALF * img_w / 1920.0)
        ry = max(4.0, CAL_CELL_HALF * img_h / 1080.0)
        x0 = max(0, int(round(cx - rx)))
        x1 = min(img_w, int(round(cx + rx)))
        y0 = max(0, int(round(cy - ry)))
        y1 = min(img_h, int(round(cy + ry)))
        crop = img[y0:y1, x0:x1]
        if getattr(crop, "size", 0) == 0 or getattr(crop, "ndim", 0) < 3:
            return False
        c = crop[..., :3].astype(np.int32)
        b, g, r = c[..., 0], c[..., 1], c[..., 2]
        mask = (g > r + 18) & (g > b + 25) & (g > 60)
        return int(mask.sum()) >= GREEN_MIN_PIXELS

    # ------------------------------------ 每日任务红点奖励领取（2026-12-29 标定）
    @staticmethod
    def _has_red_dot(
        frame: Any,
        roi: tuple[float, float, float, float],
        *,
        min_pixels: int = RED_DOT_MIN_PIXELS,
    ) -> bool:
        img = getattr(frame, "image", None)
        if img is None or len(getattr(img, "shape", ())) < 3:
            return False
        try:
            import numpy as np
        except Exception:
            return False
        img_h, img_w = int(img.shape[0]), int(img.shape[1])
        if img_w <= 0 or img_h <= 0:
            return False
        x0 = max(0, int(round(roi[0] * img_w)))
        y0 = max(0, int(round(roi[1] * img_h)))
        x1 = min(img_w, int(round(roi[2] * img_w)))
        y1 = min(img_h, int(round(roi[3] * img_h)))
        crop = img[y0:y1, x0:x1]
        if getattr(crop, "size", 0) == 0:
            return False
        c = crop[..., :3].astype(np.int32)
        b, g, r = c[..., 0], c[..., 1], c[..., 2]
        mask = (r > 140) & (r - g > 60) & (r - b > 60)
        return int(mask.sum()) >= min_pixels

    @staticmethod
    def _ocr_snippet(frame: Any, limit: int = 8) -> str:
        text_obj = getattr(frame, "text", None)
        items = getattr(text_obj, "items", ()) or ()
        parts: list[str] = []
        for item in items:
            raw = str(getattr(item, "text", "")).strip()
            if not raw:
                continue
            parts.append(raw)
            if len(parts) >= limit:
                break
        return " / ".join(parts) if parts else "无"

    async def _run_journal_rewards(self, name: str) -> RoutineResult:
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        if not frame.text.has(*JOURNAL_LOBBY_ANCHORS, min_confidence=0.55):
            return RoutineResult(name, "unavailable", "未识别到加页手记大厅「开始推演」")
        if not self._has_red_dot(frame, LOBBY_ACTIVITY_RED_DOT_RECT):
            return RoutineResult(name, "skipped", "大厅「活动」无红点，跳过")
        self._dirty = True
        opened = await self.ui.click_text(
            "活动", action="journal_rewards_open_activity",
            rect=LOBBY_ACTIVITY_RECT, min_confidence=0.6,
        )
        if not opened:
            opened = await self.ui.click_reference(LOBBY_ACTIVITY_POINT, "journal_rewards_open_activity_point")
        if not opened:
            return RoutineResult(name, "failed", "大厅「活动」入口点击失败")
        frame = await self.ui.wait_for(*ACTIVITY_PAGE_ANCHORS, timeout=6.0)
        if frame is None:
            return RoutineResult(name, "failed", "活动页未加载")
        if not self._has_red_dot(frame, ACTIVITY_TASK_RED_DOT_RECT):
            return RoutineResult(name, "skipped", "活动页「每日任务」无红点，跳过")
        opened = await self.ui.click_text(
            "每日任务", action="journal_rewards_open_task",
            rect=ACTIVITY_TASK_RECT, min_confidence=0.6,
        )
        if not opened:
            opened = await self.ui.click_reference(ACTIVITY_TASK_POINT, "journal_rewards_open_task_point")
        if not opened:
            return RoutineResult(name, "failed", "「每日任务」入口点击失败")
        panel = await self.ui.wait_for(*DAILY_TASK_PAGE_ANCHORS, timeout=6.0)
        if panel is None:
            snippet = self._ocr_snippet(await self.ui.read())
            await self.ui.log(
                "warning",
                f"加页手记日常 {name}: 每日任务页未加载，OCR={snippet}",
            )
            return RoutineResult(name, "unavailable", f"每日任务页未加载（OCR: {snippet}）")
        if not panel.text.has(*DAILY_TASK_ACTION_LABELS, min_confidence=0.55):
            panel = await self.ui.wait_for(*DAILY_TASK_ACTION_LABELS, timeout=4.0) or panel
        if panel.text.has("已领取", min_confidence=0.55) and not panel.text.has(
            "提交物品", "领取奖励", min_confidence=0.55
        ):
            return RoutineResult(name, "skipped_already", "今日每日任务奖励已领取")
        submitted = False
        claimed = False
        if panel.text.has("提交物品", min_confidence=0.55):
            if await self.ui.click_text("提交物品", action="journal_rewards_submit", min_confidence=0.55):
                submitted = True
                await self.ui.sleep(0.8)
                panel = await self.ui.wait_for(
                    "已完成", "领取奖励", "获得新记忆", "确认记录", timeout=6.0
                ) or await self.ui.read()
        if panel is None:
            return RoutineResult(name, "failed", "每日任务页状态丢失")
        if panel.text.has("暂未提交物品", min_confidence=0.55) and not submitted:
            return RoutineResult(name, "skipped", "每日任务物资不足，暂未提交物品")
        if panel.text.has("领取奖励", min_confidence=0.55) and not panel.text.has("已领取", min_confidence=0.55):
            if not await self.ui.click_text("领取奖励", action="journal_rewards_claim", min_confidence=0.55):
                return RoutineResult(name, "failed", "「领取奖励」按钮点击失败")
            claimed = True
            await self.ui.sleep(0.8)
        if not submitted and not claimed:
            snippet = self._ocr_snippet(panel)
            await self.ui.log(
                "warning",
                f"加页手记日常 {name}: 未识别到可执行的提交/领取按钮，OCR={snippet}",
            )
            return RoutineResult(
                name, "unavailable", f"每日任务页未识别到提交/领取按钮（OCR: {snippet}）"
            )
        popup = await self.ui.wait_for("确认记录", "获得新记忆", "已领取", timeout=5.0)
        if popup is not None and popup.text.has("确认记录", "获得新记忆", min_confidence=0.55):
            confirmed = await self.ui.click_text("确认记录", action="journal_rewards_confirm", min_confidence=0.55)
            if not confirmed:
                confirmed = await self.ui.click_reference(CONFIRM_RECORD_POINT, "journal_rewards_confirm_point")
            if not confirmed:
                return RoutineResult(name, "failed", "「确认记录」按钮点击失败")
            await self.ui.sleep(0.6)
        for _ in range(3):
            after = await self.ui.read()
            if after is not None and after.text.has("已领取", min_confidence=0.55):
                return RoutineResult(name, "done", "每日任务奖励已领取并确认")
            await self.ui.sleep(0.5)
        return RoutineResult(name, "failed", "未复核到每日任务奖励「已领取」状态")

    # ------------------------------------------------ 奖励领取（保留兼容函数）
    async def _run_claim_panel(self, name: str, entries: tuple[str, ...]) -> RoutineResult:
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        if not frame.text.has(*entries, min_confidence=0.55):
            return RoutineResult(name, "unavailable", "加页手记大厅未识别到对应入口")
        self._dirty = True
        if not await self.ui.click_text(*entries, action=f"{name}_open", min_confidence=0.55):
            return RoutineResult(name, "failed", "入口点击失败")
        claimed = 0
        empty_polls = 0
        deadline = min(self.deadline, monotonic() + self.cfg.step_timeout_sec)
        while monotonic() < deadline:
            await self.ui.sleep(0.5)
            panel = await self.ui.read()
            if panel is None:
                continue
            if await self.ui.click_text(*CLAIM_LABELS, action=f"{name}_claim", min_confidence=0.55,
                                        exclude=ALREADY_CLAIMED_LABELS):
                claimed += 1
                empty_polls = 0
                continue
            if claimed > 0:
                return RoutineResult(name, "done", f"已领取 {claimed} 次")
            if panel.text.has(*ALREADY_CLAIMED_LABELS, min_confidence=0.55):
                return RoutineResult(name, "skipped_already", "今日已领取")
            empty_polls += 1
            if empty_polls >= 3:
                return RoutineResult(name, "unavailable", "弹窗内未识别到领取按钮或已领标记")
        return RoutineResult(name, "done" if claimed > 0 else "unavailable", "处理超时")

    # ----------------------------------------------------------- 返回大厅
    async def _return_lobby(self) -> bool:
        for step in range(5):
            frame = await self.ui.read()
            if frame is not None and frame.text.has(*JOURNAL_LOBBY_ANCHORS, min_confidence=0.55):
                self._dirty = False
                return True
            # 子页（活动/日历）忽略 ESC，先点左上角返回箭头；未离开时再用 ESC 兜底（弹窗可关）
            if await self.ui.click_reference(BACK_ARROW_POINT, f"journal_daily_back_{step + 1}"):
                await self.ui.sleep(0.6)
                frame = await self.ui.read()
                if frame is not None and frame.text.has(*JOURNAL_LOBBY_ANCHORS, min_confidence=0.55):
                    self._dirty = False
                    return True
            await self.ui.press("esc", f"journal_daily_back_esc_{step + 1}")
            await self.ui.sleep(0.5)
        return False