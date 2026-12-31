from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from time import monotonic
from typing import Any

from app.context import AutomationContext
from core.models import Point
from tasks.base import TaskControl
from tasks.ui_automation import TaskCancelled, UiAutomation, UiFrame
from vision.ui_text import UiTextMatch, build_snapshot


HOME_LABELS = ("编辑大厅", "危机", "互动")
STORE_LABELS = ("特惠", "每日免费礼包", "礼包")
# 推理之径 / 赛季页共有的左侧页签文案。
SEASON_LABELS = ("剧情奖励", "对战统计", "登录分享")
# 顶部图标实测中心（1920×1080 客户区，2026-12 版本）。
# 顺序：地图 / 归宿 / 活动 / 推理之径 / 归宿平面图 / 商城 / 协会 / 个人档案 / 好友 / 设置。
# 2026-12 实测：1920×1077 客户区下，推理之径图标在 1122，商城在 1005。
REASONING_ICON = Point(1122, 50)
EVENT_ICON = Point(885, 50)
STORE_ICON = Point(1265, 50)
GUILD_ICON = Point(1418, 50)
RECORDS_ICON = Point(1550, 50)
SOCIAL_ICON = Point(1650, 50)
SETTINGS_ICON = Point(1810, 50)
MAIL_ICON = SOCIAL_ICON
FRIEND_ICON = SOCIAL_ICON
# 归宿右下角的书本图标并非赛季入口，赛季页改走顶栏「推理之径」。
MAIL_TAB = Point(255, 378)
MAIL_CLAIM = Point(758, 880)
# 推理之径页左侧页签（2026-12 实测 1920×1080 客户区；页签可点区域靠左，x≈90）。
SEASON_TAB_BATTLE_STATS = Point(90, 780)
SEASON_TAB_LOGIN_SHARE = Point(90, 889)
TAB_BODY_ANCHORS: dict[str, tuple[str, ...]] = {
    "登录分享": ("本周登录", "本周首次分享", "点击分享", "前往领取", "点击领取", "已领取", "已读", "一键已读"),
    "对战统计": ("今日前三场战斗",),
}
BACK_ARROW_SUBPAGES = ("选择一封邮件", "一键已读", "删除已读", "查找好友", "每日免费礼包")
_BATTLE_TPL_CACHE: dict[str, Any] = {}


def _battle_template_dir() -> Path:
    try:
        from core.resources import resource_root

        candidate = resource_root() / "assets" / "templates" / "login_routine"
        if candidate.is_dir():
            return candidate
    except Exception:
        pass
    return Path(__file__).resolve().parents[2] / "assets" / "templates" / "login_routine"


def _load_battle_template(filename: str) -> Any | None:
    if filename in _BATTLE_TPL_CACHE:
        return _BATTLE_TPL_CACHE[filename]
    tpl_path = _battle_template_dir() / filename
    if not tpl_path.is_file():
        _BATTLE_TPL_CACHE[filename] = None
        return None
    try:
        import cv2
        import numpy as np

        tpl = cv2.imdecode(np.fromfile(str(tpl_path), dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        tpl = None
    _BATTLE_TPL_CACHE[filename] = tpl
    return tpl


def _nms_template_points(
    image: Any,
    template: Any,
    *,
    threshold: float = 0.78,
    min_dist: int = 48,
) -> list[Point]:
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    if h <= 0 or w <= 0:
        return []
    th, tw = template.shape[:2]
    scaled = template
    if (w, h) != (1920, 1080):
        sw = max(4, round(tw * w / 1920.0))
        sh = max(4, round(th * h / 1080.0))
        if sw != tw or sh != th:
            scaled = cv2.resize(template, (sw, sh))
            th, tw = scaled.shape[:2]
    if th > h or tw > w:
        return []
    result = cv2.matchTemplate(image, scaled, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(result >= threshold)
    if len(xs) == 0:
        return []
    scored = sorted(
        ((float(result[y, x]), int(x + tw // 2), int(y + th // 2)) for y, x in zip(ys, xs)),
        reverse=True,
    )
    picked: list[tuple[int, int]] = []
    for _score, cx, cy in scored:
        if any(abs(cx - px) < min_dist and abs(cy - py) < min_dist for px, py in picked):
            continue
        picked.append((cx, cy))
    return [Point(round(cx * 1920.0 / w), round(cy * 1080.0 / h)) for cx, cy in picked]


def _match_battle_templates(frame: UiFrame) -> tuple[list[Point], int]:
    image = getattr(frame, "image", None)
    if image is None or not hasattr(image, "shape") or len(image.shape) < 2:
        return [], 0
    claim_tpl = _load_battle_template("battle_claim_button.png")
    if claim_tpl is None:
        return [], 0
    try:
        # battle_claimed_button.png is a blank parchment crop without 「已领取」 text,
        # so do not match it (it falsely matches unreached 0/3 reward cards).
        claim_pts = _nms_template_points(image, claim_tpl)
        return claim_pts, 0
    except Exception:
        return [], 0


def _grad_mag(bgr: Any) -> Any:
    import cv2

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype("float32")
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.GaussianBlur(cv2.magnitude(gx, gy), (3, 3), 0)


def _find_topbar_icon(
    frame: UiFrame | None,
    filename: str,
    *,
    threshold: float = 0.60,
    roi_y_ratio: float = 0.17,
    roi_x_min_ratio: float = 0.20,
) -> Point | None:
    """Locate a home-lobby top-bar icon by theme-invariant gradient template matching."""
    image = getattr(frame, "image", None) if frame is not None else None
    if image is None or not hasattr(image, "shape") or len(image.shape) < 3:
        return None
    tpl = _load_battle_template(filename)
    if tpl is None:
        return None
    try:
        import cv2

        h, w = int(image.shape[0]), int(image.shape[1])
        if h <= 0 or w <= 0:
            return None
        y_end = max(1, min(h, round(h * roi_y_ratio)))
        x_start = max(0, min(w - 1, round(w * roi_x_min_ratio)))
        strip = image[0:y_end, x_start:w]
        sh, sw = strip.shape[:2]
        th, tw = tpl.shape[:2]
        scaled = tpl
        if (w, h) != (1920, 1080):
            ntw = max(8, round(tw * w / 1920.0))
            nth = max(8, round(th * h / 1080.0))
            if (ntw, nth) != (tw, th):
                scaled = cv2.resize(tpl, (ntw, nth))
                th, tw = scaled.shape[:2]
        if th > sh or tw > sw:
            return None
        strip_g = _grad_mag(strip)
        tpl_g = _grad_mag(scaled)
        # Drop the outer 3px gradient seam so lobby background edges don't dominate.
        if th > 16 and tw > 16:
            tpl_g = tpl_g[3:-3, 3:-3]
            ox = oy = 3
        else:
            ox = oy = 0
        res = cv2.matchTemplate(strip_g, tpl_g, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if float(max_val) < threshold:
            return None
        cx = x_start + max_loc[0] - ox + tw / 2.0
        cy = max_loc[1] - oy + th / 2.0
        return Point(round(cx * 1920.0 / w), round(cy * 1080.0 / h))
    except Exception:
        return None
# 对战统计页右下角「一键领取」，OCR 常只读出「键领取」。
SEASON_CLAIM_ALL = Point(1050, 920)
# 登录分享页「本周首次分享 - 前往领取」。
SEASON_SHARE_GO = Point(1550, 930)
# 顶栏活动限定图标（推算位置）：仅活动期限时出现，平时没有；
# 出现时位于推理之径与商城之间，会把右侧图标整体轻微右移。
LIMITED_EVENT_ICON = Point(1160, 50)
# 商城顶部「特惠」页签中心（1920×1080 客户区，2026-12-11 实拍对齐）。
# 商品卡角标也带“特惠”二字，故页签只走固定点；OCR 兜底仅限顶部菜单带。
STORE_SPECIAL_TAB = Point(696, 202)
# 顶部菜单带分数区域：x 0.28–0.45, y 0.15–0.23（l, t, w, h）。
STORE_SPECIAL_TAB_RECT = (0.28, 0.15, 0.17, 0.08)


@dataclass
class RoutineResult:
    name: str
    status: str
    message: str = ""


@dataclass
class LoginRoutineState:
    path: Path
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "LoginRoutineState":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        path = root / "IdentityV-Assistant" / "login_routine_state.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        return cls(path, data if isinstance(data, dict) else {})

    def get(self, account: str, routine: str) -> str | None:
        day = self.data.get(account)
        if not isinstance(day, dict) or day.get("date") != date.today().isoformat():
            return None
        value = day.get(routine)
        return value if isinstance(value, str) else None

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temporary, self.path)
        except Exception:
            pass

    def _today_bucket(self, account: str, *, create: bool = False) -> dict[str, Any] | None:
        today = date.today().isoformat()
        day = self.data.get(account)
        if not isinstance(day, dict) or day.get("date") != today:
            if not create:
                return None
            day = {"date": today}
            self.data[account] = day
        return day

    def matches_today(self, account: str) -> int:
        day = self._today_bucket(account)
        if day is None:
            return 0
        raw = day.get("matches_today", 0)
        return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else 0

    def record_match_completed(self, account: str, delta: int = 1) -> int:
        day = self._today_bucket(account, create=True)
        assert day is not None
        current = day.get("matches_today", 0)
        base = int(current) if isinstance(current, int) and not isinstance(current, bool) and current >= 0 else 0
        updated = base + max(1, int(delta))
        day["matches_today"] = updated
        self._save()
        return updated

    def get_flag(self, account: str, key: str) -> bool:
        day = self._today_bucket(account)
        return bool(day.get(key, False)) if day is not None else False

    def put_flag(self, account: str, key: str, value: bool) -> None:
        day = self._today_bucket(account, create=True)
        assert day is not None
        day[key] = bool(value)
        self._save()

    def put(self, account: str, routine: str, status: str) -> None:
        day = self._today_bucket(account, create=True)
        assert day is not None
        day[routine] = status
        self._save()


class LoginRoutineRunner:
    """Run the optional post-login chores and leave the game in the home lobby."""

    def __init__(self, ctx: AutomationContext, control: TaskControl, deadline: float) -> None:
        self.ctx = ctx
        self.control = control
        self.deadline = deadline
        self.config = ctx.config.automation.login_routine
        self.account = (
            ctx.config.automation.login_account_uuid
            or ctx.config.automation.login_account_name
            or "default"
        )
        self.state = LoginRoutineState.load()
        self.ui = UiAutomation(ctx, control, deadline, "login_routine")

    async def run(self) -> list[RoutineResult]:
        if not self.config.enabled:
            return []
        results: list[RoutineResult] = []
        for name, enabled, handler in (
            ("share_reward", self.config.share_reward, self._run_share_reward),
            ("daily_reward", self.config.daily_reward, self._run_mail_daily),
            ("guild_checkin", self.config.guild_checkin, self._run_guild_checkin),
            ("store_special", self.config.store_special, self._run_store_special),
            ("battle_stats", bool(getattr(self.config, "battle_stats", True)), self._run_battle_stats),
        ):
            if not enabled:
                continue
            previous = self.state.get(self.account, name)
            if previous in ("done", "skipped_already"):
                results.append(RoutineResult(name, previous, "今日已完成，跳过"))
                continue
            try:
                result = await handler(name)
            except TaskCancelled:
                raise
            except TimeoutError:
                result = RoutineResult(name, "failed", "界面等待超时")
            except Exception as error:
                result = RoutineResult(name, "failed", str(error))
            if result.status in ("done", "skipped_already"):
                self.state.put(self.account, name, result.status)
                if name == "battle_stats" and result.status == "done":
                    self.state.put_flag(self.account, "battle_stats_verified", True)
            results.append(result)
            await self.ui.log(
                "info" if result.status in ("done", "skipped_already") else "warning",
                f"登录后日常 {name}: {result.status} {result.message}".strip(),
            )
            await self._return_home()
        return results

    async def _run_anchored(self, name: str) -> RoutineResult:
        anchor = self.anchors.get(name)
        if not isinstance(anchor, dict):
            return RoutineResult(name, "unavailable", "未配置界面锚点，已跳过")
        entry = anchor.get("entry_labels")
        confirm = anchor.get("confirm_labels")
        if not isinstance(entry, list) or not entry or not isinstance(confirm, list) or not confirm:
            return RoutineResult(name, "unavailable", "界面锚点不完整，已跳过")
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        if not frame.text.has(*[str(value) for value in entry]):
            return RoutineResult(name, "unavailable", "当前界面没有该入口")
        if not await self.ui.click_text(*[str(value) for value in entry], action=f"routine_{name}_entry"):
            return RoutineResult(name, "failed", "入口点击失败")
        deadline = min(self.deadline, monotonic() + self.config.step_timeout_sec)
        while monotonic() < deadline:
            frame = await self.ui.read()
            if frame is None:
                continue
            if frame.text.has(*[str(value) for value in confirm]):
                if await self.ui.click_text(*[str(value) for value in confirm], action=f"routine_{name}_confirm"):
                    return RoutineResult(name, "done")
                return RoutineResult(name, "failed", "确认点击失败")
            if frame.text.has("已领取", "已签到", "已完成"):
                return RoutineResult(name, "skipped_already")
            await self.ui.sleep(0.8)
        return RoutineResult(name, "failed", "未找到领取/确认按钮")

    async def _open_season_page(self, action: str) -> UiFrame | None:
        """Open the 推理之径 season page (the rail that owns 对战统计/登录分享)."""
        frame = await self.ui.read()
        if frame is not None and self._is_mail_overlay(frame.text):
            # 分享奖励邮件盖在赛季页上，先关掉再继续。
            await self.ui.press("esc", "close_mail_overlay")
            await self.ui.sleep(0.8)
            frame = await self.ui.read()
        if frame is not None and frame.text.has(*SEASON_LABELS):
            return frame
        # 2026-12-31 b84：若当前在加页手记匹配界面（含「开始推演」），不能直接点顶栏
        # (1122, 50)，必须先经 _return_home() 点左上退出箭头+确认弹窗回到归宿大厅，
        # 再点击顶部「推理之径」（线索板）图标打开对战统计页签。
        if frame is None or not frame.text.has(*HOME_LABELS):
            await self._return_home()
            frame = await self.ui.read()
        if frame is None or not frame.text.has(*HOME_LABELS):
            return None
        if frame.text.has("推理之径"):
            if await self.ui.click_text("推理之径", action=f"{action}_label"):
                loaded = await self.ui.wait_for(*SEASON_LABELS, timeout=5)
                if loaded is not None:
                    return loaded
        # 优先按顶部梯度模板定位「线索板」（剧情奖励/对战统计/登录分享入口），
        # 避免误点左侧相邻的「推理之径」骰子图标或因活动增减导致固定坐标失配。
        tpl_point = _find_topbar_icon(frame, "topbar_clue_board_icon.png")
        if tpl_point is not None:
            if await self.ui.click_reference(tpl_point, f"{action}_icon_tpl"):
                loaded = await self.ui.wait_for(*SEASON_LABELS, timeout=5)
                if loaded is not None:
                    return loaded
        # 活动限定图标出现时顶栏会整体位移，按常见多档位置依次兜底。
        for point in (Point(1181, 75), REASONING_ICON, Point(1026, 50), Point(995, 50)):
            check = await self.ui.read()
            if check is not None and check.text.has(*SEASON_LABELS):
                return check
            if check is not None and not check.text.has(*HOME_LABELS):
                await self._return_home()
            if not await self.ui.click_reference(point, f"{action}_topbar"):
                continue
            loaded = await self.ui.wait_for(*SEASON_LABELS, timeout=5)
            if loaded is not None:
                return loaded
        return None

    async def _select_season_tab(
        self, label: str, fallback: Point, action: str
    ) -> UiFrame | None:
        # The rail labels are drawn on a wooden board; their OCR box centre sits
        # on the board's right edge and clicks there do nothing, so use the
        # measured left-side point first, verifying page-body anchors.
        anchors = TAB_BODY_ANCHORS.get(label) or (label,)
        if await self.ui.click_reference(fallback, f"{action}_point"):
            await self.ui.sleep(1.0)
            frame = await self.ui.read()
            if frame is not None and frame.text.has(*anchors):
                return frame
        if await self.ui.click_text(label, action=f"{action}_text"):
            await self.ui.sleep(1.0)
            return await self.ui.read()
        return None

    async def _claim_visible(self, tag: str, max_clicks: int = 6) -> int:
        """Click every visible 点击领取 button, confirming reward popups."""
        clicks = 0
        for _ in range(max_clicks):
            frame = await self.ui.read()
            if frame is None or not frame.text.has("点击领取"):
                break
            if self._is_makeup_prompt(frame.text):
                break
            if not await self.ui.click_text("点击领取", action=f"{tag}_claim"):
                break
            clicks += 1
            await self.ui.sleep(0.9)
            await self._confirm_reward()
        return clicks

    # 分享奖励条目状态标签（2026-12-11/16/25 实拍帧对齐）。
    SHARE_CARD_ROI = (0.68, 0.54, 0.30, 0.44)
    SHARE_CARD_CLAIMABLE_LABELS = ("前往领取", "点击分享")
    SHARE_CARD_CLAIMED_LABELS = ("已领取",)
    SHARE_CARD_ANCHORS = ("本周首次分享", "点击分享", "前往领取")
    SHARE_DIALOG_EXCLUDES = ("本周首次分享", "分享可领取线索奖励", "点击分享", "登录分享")
    SHARE_MAIL_CLAIMABLE_LABELS = ("一键领取", "点击领取", "领取附件")
    SHARE_MAIL_ROW_CLAIMED_LABELS = ("已领取", "已读")
    SHARE_MAIL_TOOLBAR_EXCLUDES = ("删除已读", "一键已读")
    # 仅保留给 share_reward_status_verify_enabled=False 的 D006 旧逻辑回退使用。
    SHARE_MAIL_CLAIMED_LABELS = ("已领取", "已读", "一键已读")
    # 左侧「本周登录」签到区（1920×1080：覆盖第1~7天、额外奖励与补签卡数量，排除右侧分享卡与左侧页签栏）。
    SHARE_WEEKLY_LOGIN_ROI = (0.12, 0.14, 0.56, 0.72)
    # 2026-12-29 实拍：点击分享 -> 个人档案 -> 左下「分享」 -> 分享至底栏 -> 「分享成功」 -> 退出2次回首页 -> 好友/邮件一键领取。
    PERSONAL_PROFILE_ANCHORS = ("个人档案", "更换角色侧写", "我的战斗", "我的收集")
    PERSONAL_PROFILE_SHARE_ROI = (0.01, 0.88, 0.14, 0.11)
    PERSONAL_PROFILE_SHARE_FALLBACK = Point(92, 1030)
    SHARE_SHEET_ANCHORS = ("分享至", "保存本地", "朋友圈")
    SHARE_SHEET_ROI = (0.06, 0.85, 0.92, 0.14)
    SHARE_SHEET_TARGETS = ("朋友圈", "微信好友", "微博", "QQ空间", "小红书", "保存本地")
    PROFILE_EXIT_POINT = Point(72, 86)

    @staticmethod
    def _frame_image_shape(frame: Any) -> tuple[int, ...] | None:
        image = getattr(frame, "image", None)
        if image is not None and hasattr(image, "shape"):
            return tuple(int(v) for v in image.shape)
        return None

    @classmethod
    def _items_in_rect(
        cls,
        text: Any,
        rect: tuple[float, float, float, float],
        image_shape: tuple[int, ...] | None = None,
    ) -> tuple[Any, ...]:
        if image_shape is not None and len(image_shape) >= 2:
            img_h, img_w = int(image_shape[0]), int(image_shape[1])
        else:
            img_h, img_w = 1080, 1920
        return tuple(
            item
            for item in (getattr(text, "items", ()) or ())
            if UiAutomation._bbox_in_fraction(item.bbox, img_w, img_h, rect)
        )

    @classmethod
    def _share_card_state(
        cls,
        text: Any,
        *,
        image_shape: tuple[int, ...] | None = None,
        verify_status: bool = True,
    ) -> str:
        """Classify the 登录分享 card as claimable / claimed / unknown."""
        if not verify_status:
            if text.has(*cls.SHARE_CARD_CLAIMABLE_LABELS):
                return "claimable"
            if text.has(*cls.SHARE_MAIL_CLAIMED_LABELS):
                return "claimed"
            return "unknown"
        card_text = build_snapshot(cls._items_in_rect(text, cls.SHARE_CARD_ROI, image_shape))
        if card_text.has(*cls.SHARE_CARD_CLAIMABLE_LABELS):
            return "claimable"
        if card_text.has(*cls.SHARE_CARD_CLAIMED_LABELS):
            return "claimed"
        return "unknown"

    @classmethod
    def _topmost_share_mail_row(cls, text: Any) -> Any | None:
        """Return the topmost 分享奖励 mail row OCR item on the left list."""
        items = getattr(text, "items", ()) or ()
        share_rows = [
            item
            for item in items
            if item.confidence >= 0.55
            and "分享奖励" in item.text
            and item.bbox.left < 900
        ]
        if not share_rows:
            return None
        return min(share_rows, key=lambda item: item.bbox.top)

    @classmethod
    def _share_mail_row_claimed(cls, text: Any) -> bool:
        """Return True when the topmost 分享奖励 row itself is stamped 已读/已领取."""
        row = cls._topmost_share_mail_row(text)
        if row is None:
            return False
        items = getattr(text, "items", ()) or ()
        for item in items:
            if item.confidence < 0.55:
                continue
            if any(excl in item.text for excl in cls.SHARE_MAIL_TOOLBAR_EXCLUDES):
                continue
            if not any(label in item.text for label in cls.SHARE_MAIL_ROW_CLAIMED_LABELS):
                continue
            if item.bbox.left > row.bbox.left and abs(item.bbox.top - row.bbox.top) <= 60:
                return True
        return False

    @classmethod
    def _share_mail_state(cls, text: Any, *, verify_status: bool = True) -> str:
        """Classify the share-reward mail entry as claimable / claimed / unknown."""
        if not verify_status:
            if cls._share_mail_row_claimed(text):
                return "claimed"
            if text.has(*cls.SHARE_MAIL_CLAIMABLE_LABELS):
                return "claimable"
            if text.has(*cls.SHARE_MAIL_CLAIMED_LABELS):
                return "claimed"
            return "unknown"
        if cls._topmost_share_mail_row(text) is not None:
            return "claimed" if cls._share_mail_row_claimed(text) else "claimable"
        if text.has(*cls.SHARE_MAIL_CLAIMABLE_LABELS):
            return "claimable"
        if text.find("已领取", exclude=cls.SHARE_MAIL_TOOLBAR_EXCLUDES) is not None:
            return "claimed"
        return "unknown"

    @classmethod
    def _is_share_mail_panel(cls, text: Any) -> bool:
        return (
            text.has("选择一封邮件")
            or text.has(*cls.SHARE_MAIL_TOOLBAR_EXCLUDES)
            or (text.has("邮件") and text.has(*cls.SHARE_MAIL_CLAIMABLE_LABELS))
            or cls._topmost_share_mail_row(text) is not None
        )

    @classmethod
    def _is_personal_profile(cls, text: Any) -> bool:
        return text.has(*cls.PERSONAL_PROFILE_ANCHORS) and (
            text.has("更换角色侧写") or (text.has("个人档案") and text.has("我的战斗"))
        )

    @classmethod
    def _is_share_sheet(cls, text: Any) -> bool:
        return text.has("分享至") or (text.has("保存本地") and text.has("朋友圈", "微信好友", "微博"))

    @classmethod
    def _is_share_panel_ready(
        cls,
        text: Any,
        *,
        image_shape: tuple[int, ...] | None = None,
    ) -> bool:
        if cls._is_personal_profile(text) or cls._is_share_sheet(text) or text.has("分享成功"):
            return True
        if cls._is_share_mail_panel(text):
            return True
        if text.has("取消") and text.has("分享"):
            return True
        if text.find("分享", exact=True, exclude=cls.SHARE_DIALOG_EXCLUDES) is not None:
            return True
        card_text = build_snapshot(cls._items_in_rect(text, cls.SHARE_CARD_ROI, image_shape))
        if not card_text.has(*cls.SHARE_CARD_ANCHORS) and text.has(
            *cls.SHARE_MAIL_CLAIMABLE_LABELS,
            *cls.SHARE_MAIL_ROW_CLAIMED_LABELS,
            "取消",
            "分享",
        ):
            return True
        return False

    @classmethod
    def _basis_labels(cls, text: Any) -> str:
        matched: list[str] = []
        for label in (
            "前往领取", "点击分享", "本周首次分享", "分享奖励", "选择一封邮件",
            "已领取", "已读", "删除已读", "一键已读", "一键领取",
            "点击领取", "领取附件", "取消", "分享",
        ):
            found = (
                text.find(label, exclude=cls.SHARE_MAIL_TOOLBAR_EXCLUDES) is not None
                if label in cls.SHARE_MAIL_ROW_CLAIMED_LABELS
                else text.has(label)
            )
            if found:
                matched.append(label)
        return ", ".join(matched) if matched else "无"

    @staticmethod
    def _save_share_diag(tag: str, frame: Any) -> None:
        image = getattr(frame, "image", None)
        has_image = image is not None and hasattr(image, "shape")
        text_obj = getattr(frame, "text", None)
        items = getattr(text_obj, "items", ()) or ()
        if not has_image and text_obj is None:
            return
        try:
            out_dir = (
                Path(os.environ.get("LOCALAPPDATA", "."))
                / "IdentityV-Assistant"
                / "logs"
                / "share_diag"
            )
            out_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        except Exception:
            return
        if has_image:
            try:
                import cv2

                ok, buf = cv2.imencode(".png", image)
                if ok:
                    (out_dir / f"{tag}_{ts}.png").write_bytes(buf.tobytes())
            except Exception:
                pass
        try:
            serialized = []
            for item in items:
                bbox = getattr(item, "bbox", None)
                serialized.append(
                    {
                        "text": str(getattr(item, "text", "")),
                        "confidence": float(getattr(item, "confidence", 0.0)),
                        "bbox": (
                            {
                                "left": int(bbox.left),
                                "top": int(bbox.top),
                                "width": int(bbox.width),
                                "height": int(bbox.height),
                            }
                            if bbox is not None
                            else None
                        ),
                    }
                )
            payload = {
                "tag": tag,
                "timestamp": ts,
                "image_shape": [int(v) for v in image.shape[:3]] if has_image else None,
                "items": serialized,
            }
            (out_dir / f"{tag}_{ts}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    async def _wait_for_share_panel(
        self,
        timeout: float = 8.0,
        interval: float = 0.35,
    ) -> UiFrame | None:
        ui_deadline = getattr(self.ui, "deadline", None)
        end = monotonic() + max(0.1, timeout)
        if isinstance(ui_deadline, (int, float)):
            end = min(end, float(ui_deadline))
        while monotonic() < end:
            frame = await self.ui.read()
            if frame is not None and LoginRoutineRunner._is_share_panel_ready(
                frame.text,
                image_shape=LoginRoutineRunner._frame_image_shape(frame),
            ):
                return frame
            await self.ui.sleep(interval)
        return None

    async def _share_log(self, level: str, message: str) -> None:
        log_fn = getattr(self.ui, "log", None)
        if callable(log_fn):
            await log_fn(level, message)

    async def _dismiss_blocking_overlay(self, frame: UiFrame | None) -> UiFrame | None:
        """Close a modal/mail overlay covering the season page before judging."""
        for _ in range(2):
            if frame is None:
                return None
            is_share = frame.text.has("取消") and frame.text.has("分享")
            if self._is_mail_overlay(frame.text) or (
                not frame.text.has(*SEASON_LABELS)
                and frame.text.has("确定", "取消", "购买")
                and not is_share
            ):
                await self.ui.close_modal("dismiss_share_blocking_modal")
                await self.ui.sleep(0.8)
                frame = await self.ui.read()
                continue
            break
        return frame

    @classmethod
    def _weekly_login_text(cls, frame: Any) -> Any:
        return build_snapshot(
            cls._items_in_rect(
                frame.text,
                cls.SHARE_WEEKLY_LOGIN_ROI,
                cls._frame_image_shape(frame),
            )
        )

    @classmethod
    def _makeup_card_count(cls, frame: Any) -> int | None:
        import re

        panel = cls._weekly_login_text(frame)
        for item in getattr(panel, "items", ()) or ():
            match = re.search(r"拥有补签卡\s*(\d+)", str(getattr(item, "text", "")))
            if match:
                return int(match.group(1))
        return None

    async def _claim_share_day_tiles(self) -> tuple[int, bool]:
        """Claim the season-page day tiles inside 本周登录; report (claimed_days, declined)."""
        claimed = 0
        declined = False
        while claimed < 6:
            frame = await self.ui.read()
            if frame is None:
                break
            login_text = LoginRoutineRunner._weekly_login_text(frame)
            if not login_text.has("点击领取"):
                break
            clicked = await self.ui.click_text(
                "点击领取",
                action="claim_login_share",
                rect=LoginRoutineRunner.SHARE_WEEKLY_LOGIN_ROI,
            )
            if not clicked:
                break
            await self.ui.sleep(0.9)
            frame = await self.ui.read()
            if frame is not None and self._is_makeup_prompt(frame.text):
                used = await self._resolve_makeup_prompt()
                await self.ui.sleep(0.6)
                if not used:
                    declined = True
                    break
                claimed += 1
                await self._confirm_reward()
                continue
            claimed += 1
            await self._confirm_reward()
        return claimed, declined

    async def _claim_share_makeup_tiles(self) -> tuple[int, bool]:
        """Use makeup cards on 点击补签 tiles when share_use_makeup_card is enabled."""
        if not bool(getattr(self.config, "share_use_makeup_card", False)):
            return 0, False
        makeup_claimed = 0
        while makeup_claimed < 6:
            frame = await self.ui.read()
            if frame is None:
                break
            login_text = LoginRoutineRunner._weekly_login_text(frame)
            if not login_text.has("点击补签"):
                break
            cards_left = LoginRoutineRunner._makeup_card_count(frame)
            if cards_left is not None and cards_left <= 0:
                await LoginRoutineRunner._share_log(self, "info", "本周登录：补签卡数量为 0，停止补签")
                break
            clicked = await self.ui.click_text(
                "点击补签",
                action="claim_login_makeup",
                rect=LoginRoutineRunner.SHARE_WEEKLY_LOGIN_ROI,
            )
            if not clicked:
                break
            await self.ui.sleep(0.9)
            prompt = await self.ui.read()
            if prompt is None or not self._is_makeup_prompt(prompt.text):
                await LoginRoutineRunner._share_log(self, "warning", "本周登录：未弹出补签确认框，停止补签")
                break
            used = await self._resolve_makeup_prompt()
            await self.ui.sleep(0.6)
            if not used:
                return makeup_claimed, True
            makeup_claimed += 1
            await self._confirm_reward()
        return makeup_claimed, False

    async def _complete_personal_profile_share(self, name: str, panel: UiFrame) -> RoutineResult:
        """Handle 个人档案 -> 分享 -> 分享至 -> 分享成功 -> exit x2 -> social/mail claim."""
        log = lambda lvl, msg: LoginRoutineRunner._share_log(self, lvl, msg)
        frame = panel
        if LoginRoutineRunner._is_personal_profile(frame.text) and not LoginRoutineRunner._is_share_sheet(frame.text):
            clicked = await self.ui.click_text(
                "分享",
                action="profile_open_share_sheet",
                exact=True,
                rect=LoginRoutineRunner.PERSONAL_PROFILE_SHARE_ROI,
            )
            if not clicked:
                clicked = await self.ui.click_reference(
                    LoginRoutineRunner.PERSONAL_PROFILE_SHARE_FALLBACK,
                    "profile_open_share_sheet_point",
                )
            if not clicked:
                return RoutineResult(name, "failed", "个人档案左下分享按钮点击失败")
            await self.ui.sleep(0.8)
            frame = await self.ui.wait_for(*LoginRoutineRunner.SHARE_SHEET_ANCHORS, timeout=6)
            if frame is None:
                return RoutineResult(name, "failed", "分享底栏未加载")

        if not frame.text.has("分享成功"):
            shared = False
            for target in LoginRoutineRunner.SHARE_SHEET_TARGETS:
                if not await self.ui.click_text(
                    target,
                    action="share_sheet_pick_target",
                    exact=True,
                    rect=LoginRoutineRunner.SHARE_SHEET_ROI,
                ):
                    continue
                await self.ui.sleep(0.8)
                done_frame = await self.ui.wait_for("分享成功", timeout=4)
                if done_frame is not None:
                    shared = True
                    await log("info", f"分享奖励：已通过「{target}」完成分享（识别到分享成功）")
                    break
            if not shared:
                LoginRoutineRunner._save_share_diag("share_sheet_failed", frame)
                return RoutineResult(name, "failed", "未识别到分享成功提示")

        # 按实拍流程连点左上退出两次返回首页（若仍在子页最多补点 2 次兜底）。
        for step in range(4):
            await self.ui.click_reference(
                LoginRoutineRunner.PROFILE_EXIT_POINT,
                f"share_exit_to_home_{step + 1}",
            )
            await self.ui.sleep(0.7)
            cur = await self.ui.read()
            if step >= 1 and cur is not None and cur.text.has(*HOME_LABELS):
                break
        if hasattr(self, "_run_mail_daily"):
            mail_result = await self._run_mail_daily(name)
        else:
            mail_result = await LoginRoutineRunner._run_mail_daily(self, name)
        if mail_result.status == "unavailable":
            await self.ui.sleep(1.0)
            if hasattr(self, "_run_mail_daily"):
                mail_result = await self._run_mail_daily(name)
            else:
                mail_result = await LoginRoutineRunner._run_mail_daily(self, name)
        return mail_result

    async def _run_share_reward(self, name: str) -> RoutineResult:
        verify_status = bool(getattr(self.config, "share_reward_status_verify_enabled", True))
        weekly_share_enabled = bool(getattr(self.config, "share_weekly_share_enabled", False))
        mail_retry_max = max(1, int(getattr(self.config, "share_reward_mail_retry_max", 2) or 2))
        log = lambda lvl, msg: LoginRoutineRunner._share_log(self, lvl, msg)

        frame = await self._open_season_page("open_login_share")
        if frame is None:
            await log("warning", "分享奖励：未打开推理之径页，跳过（不影响后续日常）")
            return RoutineResult(name, "unavailable", "未打开推理之径页")
        frame = await self._dismiss_blocking_overlay(frame)
        frame = await self._select_season_tab("登录分享", SEASON_TAB_LOGIN_SHARE, "open_login_share_tab")
        if frame is None:
            await log("warning", "分享奖励：登录分享页加载失败，跳过（不影响后续日常）")
            return RoutineResult(name, "failed", "登录分享页加载失败")
        frame = await self._dismiss_blocking_overlay(frame)
        share_content = (
            "本周登录", "本周首次分享", "点击分享", "点击领取", "点击补签", "前往领取", "已领取", "已读", "一键已读"
        )
        if frame is None or not frame.text.has(*share_content):
            frame = await self.ui.wait_for(*share_content, timeout=8)
            if frame is None:
                return RoutineResult(name, "unavailable", "登录分享页未加载")

        claimed, declined = (0, False)
        makeup_claimed = 0
        if LoginRoutineRunner._weekly_login_text(frame).has("点击领取"):
            claimed, declined = await self._claim_share_day_tiles()
            frame = await self.ui.read() or frame
        if not declined and LoginRoutineRunner._weekly_login_text(frame).has("点击补签"):
            if bool(getattr(self.config, "share_use_makeup_card", False)):
                makeup_claimed, makeup_declined = await LoginRoutineRunner._claim_share_makeup_tiles(self)
                declined = declined or makeup_declined
                frame = await self.ui.read() or frame
            else:
                await log("info", "本周登录：检测到缺签日可补签，未启用使用补签卡，跳过补签")
        if not weekly_share_enabled:
            await log("info", "分享奖励：仅执行本周登录签到（本周首次分享未启用，已跳过）")
            total = claimed + makeup_claimed
            if total > 0:
                parts: list[str] = []
                if claimed:
                    parts.append(f"已领取 {claimed} 天")
                if makeup_claimed:
                    parts.append(f"已补签 {makeup_claimed} 天")
                if declined:
                    parts.append("剩余缺签日未用补签卡")
                return RoutineResult(name, "done", "；".join(parts))
            if declined:
                return RoutineResult(name, "skipped", "需要补签卡，未启用")
            login_text = LoginRoutineRunner._weekly_login_text(frame)
            if login_text.has("已领取", "本周登录", "拥有补签卡", "点击补签"):
                return RoutineResult(name, "skipped_already", "本周登录奖励已领完或暂无可领")
            return RoutineResult(name, "unavailable", "本周登录面板未识别到可领状态")
        card_shape = LoginRoutineRunner._frame_image_shape(frame)
        card_text = (
            build_snapshot(
                LoginRoutineRunner._items_in_rect(
                    frame.text, LoginRoutineRunner.SHARE_CARD_ROI, card_shape
                )
            )
            if verify_status
            else frame.text
        )
        card_state = LoginRoutineRunner._share_card_state(
            frame.text, image_shape=card_shape, verify_status=verify_status
        )
        await log("info", f"分享奖励：卡片状态判定={card_state}；判定依据={self._basis_labels(card_text)}")
        if card_state == "unknown":
            LoginRoutineRunner._save_share_diag("card_unknown", frame)
        if verify_status:
            if card_state == "claimed" and not claimed:
                await log("info", "分享奖励：识别为已领取，跳过且不重复点击")
                return RoutineResult(name, "skipped_already", "登录分享奖励已领取")
            if card_state == "unknown" and not claimed:
                await log("warning", "分享奖励：无法识别卡片可领取/已领取状态，按未领取处理并跳过（不误报成功）")
                return RoutineResult(name, "failed", "分享奖励卡片状态识别失败")

        share_claimed_now = False
        share_already_claimed = False
        card_label = (
            next(
                (k for k in LoginRoutineRunner.SHARE_CARD_CLAIMABLE_LABELS if card_text.has(k)),
                None,
            )
            if card_state == "claimable"
            else None
        )
        if card_label is not None:
            if verify_status:
                opened = await self.ui.click_text(
                    card_label,
                    action="open_share_panel",
                    rect=LoginRoutineRunner.SHARE_CARD_ROI,
                )
            else:
                opened = await self.ui.click_text(card_label, action="open_share_panel")
            if not opened:
                opened = await self.ui.click_reference(SEASON_SHARE_GO, "open_share_panel_point")
            if not opened:
                return RoutineResult(name, "failed", "前往领取入口点击失败")
            await self.ui.sleep(1.0)
            panel = await LoginRoutineRunner._wait_for_share_panel(self, timeout=8)
            if panel is None:
                return RoutineResult(name, "failed", "分享奖励面板未加载")
            has_cancel = panel.text.has("取消")
            is_mail_panel = LoginRoutineRunner._is_share_mail_panel(panel.text)
            if (
                LoginRoutineRunner._is_personal_profile(panel.text)
                or LoginRoutineRunner._is_share_sheet(panel.text)
                or panel.text.has("分享成功")
            ):
                profile_result = await LoginRoutineRunner._complete_personal_profile_share(self, name, panel)
                if profile_result.status == "done":
                    share_claimed_now = True
                elif profile_result.status == "skipped_already":
                    share_already_claimed = True
                else:
                    return profile_result
            elif has_cancel and panel.text.has("分享"):
                clicked = await self.ui.click_text(
                    "分享",
                    action="confirm_share",
                    exact=True,
                    exclude=LoginRoutineRunner.SHARE_DIALOG_EXCLUDES,
                )
                if not clicked:
                    clicked = await self.ui.click_text(
                        "分享",
                        action="confirm_share",
                        exclude=LoginRoutineRunner.SHARE_DIALOG_EXCLUDES,
                    )
                if not clicked:
                    return RoutineResult(name, "failed", "分享按钮点击失败")
                await self.ui.sleep(0.8)
                after = await self.ui.read()
                if after is not None and after.text.has("取消") and after.text.has("分享"):
                    return RoutineResult(name, "failed", "分享弹窗未关闭")
                share_claimed_now = True
                await log("info", "分享奖励：分享弹窗已关闭，复核分享动作完成")
            elif not is_mail_panel and not has_cancel and panel.text.has("分享"):
                LoginRoutineRunner._save_share_diag("panel_unknown", panel)
                await log("warning", "分享奖励：分享弹窗缺少取消按钮，无法确认状态（已保存诊断截图与OCR）")
                return RoutineResult(name, "failed", "分享弹窗缺少取消按钮，状态未确认")
            else:
                mail_state = LoginRoutineRunner._share_mail_state(
                    panel.text, verify_status=verify_status
                )
                await log("info", f"分享奖励：面板状态判定={mail_state}；判定依据={self._basis_labels(panel.text)}")
                if mail_state == "unknown":
                    LoginRoutineRunner._save_share_diag("panel_unknown", panel)
                if mail_state == "claimed":
                    share_already_claimed = True
                    await log("info", "分享奖励：邮件条目此前已领取，跳过且不重复点击")
                elif mail_state == "unknown":
                    await log("warning", "分享奖励：邮件条目状态无法识别，跳过（不误报成功）")
                    return RoutineResult(name, "failed", "分享奖励邮件条目状态识别失败")
                else:
                    row_selected = False
                    for idx in range(1, mail_retry_max + 2):
                        top_row = LoginRoutineRunner._topmost_share_mail_row(panel.text)
                        pane_lbl = next(
                            (k for k in ("点击领取", "领取附件") if panel.text.has(k)),
                            None,
                        )
                        if pane_lbl is not None:
                            clicked = await self.ui.click_text(pane_lbl, action="claim_share_mail")
                        elif top_row is not None and not row_selected:
                            clicked = await self.ui.click_match(
                                UiTextMatch(top_row, "分享奖励"),
                                panel,
                                "open_share_mail_row",
                            )
                            row_selected = clicked
                        elif panel.text.has("一键领取"):
                            clicked = await self.ui.click_text("一键领取", action="claim_share_mail")
                        elif top_row is not None:
                            clicked = await self.ui.click_match(
                                UiTextMatch(top_row, "分享奖励"),
                                panel,
                                "open_share_mail_row",
                            )
                        else:
                            clicked = False
                        if not clicked:
                            break
                        await self.ui.sleep(1.0)
                        for _ in range(3):
                            if not await self._confirm_reward():
                                break
                        panel = await self.ui.read()
                        if panel is None:
                            break
                        mail_state = LoginRoutineRunner._share_mail_state(
                            panel.text, verify_status=verify_status
                        )
                        await log("info", f"分享奖励：第 {idx} 次领取后复核状态={mail_state}；判定依据={self._basis_labels(panel.text)}")
                        if mail_state == "claimed":
                            share_claimed_now = True
                            break
                    if not share_claimed_now:
                        if panel is not None:
                            LoginRoutineRunner._save_share_diag("panel_after", panel)
                        return RoutineResult(name, "failed", "分享奖励领取后状态未复核到已领取")

        if claimed or makeup_claimed or share_claimed_now:
            if share_claimed_now and not claimed and not makeup_claimed and not declined:
                return RoutineResult(name, "done", "分享奖励邮件已复核到账")
            parts: list[str] = []
            if claimed:
                parts.append(f"已领取 {claimed} 天")
            if makeup_claimed:
                parts.append(f"已补签 {makeup_claimed} 天")
            if declined:
                parts.append("缺签日未用补签卡")
            if share_claimed_now:
                parts.append("分享奖励邮件已领取")
            elif share_already_claimed:
                parts.append("分享奖励此前已领取")
            return RoutineResult(name, "done", "；".join(parts))
        if share_already_claimed:
            if declined:
                return RoutineResult(name, "skipped", "需要补签卡，未启用；分享奖励此前已领取")
            return RoutineResult(name, "skipped_already", "登录分享奖励此前已领取")
        if declined:
            return RoutineResult(name, "skipped", "需要补签卡，未启用")
        return RoutineResult(name, "skipped_already", "登录分享奖励已领完")

    async def _run_mail_daily(self, name: str) -> RoutineResult:
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        if not frame.text.has("一键领取"):
            if frame.text.has(*HOME_LABELS):
                mail_pt = _find_topbar_icon(frame, "topbar_social_icon.png") or SOCIAL_ICON
                if not await self.ui.click_reference(mail_pt, "open_mail"):
                    return RoutineResult(name, "failed", "社交入口点击失败")
                await self.ui.sleep(1.0)
                frame = await self.ui.read()
            if frame is None:
                return RoutineResult(name, "unavailable", "未进入社交页")
            # 社交页默认停在“好友”，邮件是左侧页签，不能直接点顶栏图标。
            if not frame.text.has("一键领取"):
                if not await self.ui.click_reference(MAIL_TAB, "open_mail_tab"):
                    return RoutineResult(name, "failed", "邮件页签点击失败")
                frame = await self.ui.wait_for("一键领取", "邮件", timeout=8)
            if frame is None:
                return RoutineResult(name, "unavailable", "未进入邮件页")
            if not frame.text.has("一键领取") and (
                frame.text.has("一键已读", "删除已读", "已读")
            ):
                # 所有邮件都已读、没有可领取附件。
                return RoutineResult(name, "skipped_already", "邮件已全部领取")
        if frame.text.has("暂无邮件", "没有可领取") and not frame.text.has("一键领取"):
            return RoutineResult(name, "skipped_already")
        if not frame.text.has("一键领取"):
            return RoutineResult(name, "unavailable", "邮件页没有可领取邮件")
        if not await self.ui.click_text("一键领取", action="claim_all_mail"):
            return RoutineResult(name, "failed", "一键领取点击失败")
        await self.ui.sleep(0.9)
        for _ in range(3):
            if not await self._confirm_reward():
                break
        return RoutineResult(name, "done")

    async def _run_guild_checkin(self, name: str) -> RoutineResult:
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")
        inside = ("协会商店", "签到", "协会等级")
        if not frame.text.has("协会商店", "签到"):
            if not frame.text.has(*HOME_LABELS):
                await self._return_home()
                frame = await self.ui.read()
            if frame is not None and frame.text.has(*HOME_LABELS):
                guild_pt = _find_topbar_icon(frame, "topbar_guild_icon.png") or GUILD_ICON
                if not await self.ui.click_reference(guild_pt, "open_guild"):
                    return RoutineResult(name, "failed", "协会图标点击失败")
                frame = await self.ui.wait_for(*inside, timeout=10)
            if frame is None or not frame.text.has("协会商店", "签到"):
                return RoutineResult(name, "unavailable", "未找到协会入口")
        if frame.text.has("已签到"):
            return RoutineResult(name, "skipped_already")
        if not frame.text.has("签到"):
            return RoutineResult(name, "unavailable", "协会页没有签到按钮")
        if not await self.ui.click_text("签到", action="guild_checkin"):
            return RoutineResult(name, "failed", "协会签到点击失败")
        await self.ui.sleep(0.8)
        await self._confirm_reward()
        return RoutineResult(name, "done")

    async def run_battle_stats_only(self, *, return_home: bool = True) -> RoutineResult:
        name = "battle_stats"
        if not self.config.enabled or not getattr(self.config, "battle_stats", True):
            return RoutineResult(name, "skipped_already", "未启用每日对局奖励领取")
        previous = self.state.get(self.account, name)
        verified = self.state.get_flag(self.account, "battle_stats_verified")
        if previous == "done" or (previous == "skipped_already" and verified):
            return RoutineResult(name, previous, "今日已完成，跳过")
        try:
            result = await self._run_battle_stats(name)
        except TaskCancelled:
            raise
        except TimeoutError:
            result = RoutineResult(name, "failed", "界面等待超时")
        except Exception as error:
            result = RoutineResult(name, "failed", str(error))
        if result.status in ("done", "skipped_already"):
            self.state.put(self.account, name, result.status)
            self.state.put_flag(self.account, "battle_stats_verified", True)
        elif result.status == "not_ready" and previous == "skipped_already":
            self.state.put(self.account, name, "not_ready")
            self.state.put_flag(self.account, "battle_stats_verified", False)
        await self.ui.log(
            "info" if result.status in ("done", "skipped_already", "not_ready") else "warning",
            f"每日对局奖励 {name}: {result.status} {result.message}".strip(),
        )
        if return_home:
            await self._return_home()
        else:
            await self.ui.press("esc", "close_battle_stats")
        return result

    async def _run_battle_stats(self, name: str) -> RoutineResult:
        # 对战统计同样在“推理之径”页，默认停在剧情奖励页签。
        frame = await self._open_season_page("open_battle_stats")
        if frame is None:
            return RoutineResult(name, "unavailable", "未打开推理之径页")
        frame = await self._select_season_tab(
            "对战统计", SEASON_TAB_BATTLE_STATS, "open_battle_stats_tab"
        )
        if frame is None:
            return RoutineResult(name, "failed", "对战统计页加载失败")
        if not frame.text.has("今日前三场战斗"):
            frame = await self.ui.wait_for("今日前三场战斗", timeout=6) or frame
        if not frame.text.has("今日前三场战斗"):
            return RoutineResult(name, "unavailable", "对战统计页没有今日奖励")

        claim_pts, _initial_claimed_cnt = _match_battle_templates(frame)
        has_claim_all = frame.text.has("一键领取", "键领取")
        has_claimable = frame.text.has("点击领取") or bool(claim_pts)
        claimed = 0
        if has_claim_all:
            label = "一键领取" if frame.text.has("一键领取") else "键领取"
            if await self.ui.click_text(label, action="battle_stats_claim_all"):
                await self.ui.sleep(1.0)
                for _ in range(3):
                    if not await self._confirm_reward():
                        break
                claimed += 1
        elif has_claimable:
            claimed += await self._claim_visible("battle_stats")
            after = await self.ui.read()
            if after is not None:
                rem_pts, after_claimed_cnt = _match_battle_templates(after)
                if (after.text.has("点击领取") or len(rem_pts) >= 2) and await self.ui.click_reference(
                    SEASON_CLAIM_ALL, "battle_stats_claim_all"
                ):
                    await self.ui.sleep(1.0)
                    for _ in range(3):
                        if not await self._confirm_reward():
                            break
                    after2 = await self.ui.read() or after
                    rem_pts2, after2_claimed_cnt = _match_battle_templates(after2)
                    if after2.text.has("已领取") or after2_claimed_cnt > after_claimed_cnt or (
                        not after2.text.has("点击领取") and not rem_pts2
                    ):
                        claimed += 1
                    else:
                        rem_pts = rem_pts2
                for pt in rem_pts[:3]:
                    if await self.ui.click_reference(pt, "battle_stats_claim_tpl"):
                        claimed += 1
                        await self.ui.sleep(0.9)
                        await self._confirm_reward()
        frame = await self.ui.read() or frame
        if claimed > 0:
            return RoutineResult(name, "done", f"已领取 {claimed} 项")
        _rem_pts, _final_claimed_cnt = _match_battle_templates(frame)
        under_three = bool(re.search(r"(?<!\d)[012]\s*/\s*3(?!\d)", frame.text.text))
        has_any_claimable_now = (
            frame.text.has("点击领取", "一键领取", "键领取") or bool(_rem_pts)
        )
        claimed_text_count = sum(
            1
            for item in getattr(frame.text, "items", ())
            if getattr(item, "confidence", 1.0) >= 0.55 and "已领取" in item.text
        )
        # Never trust blank battle_claimed_button.png template counts alone to
        # mark skipped_already; require >= 3 OCR 「已领取」 labels with no claimable UI.
        all_done_by_text = (
            claimed_text_count >= 3
            and not has_any_claimable_now
            and not under_three
        )
        if all_done_by_text:
            return RoutineResult(name, "skipped_already", "今日对战奖励已领完")
        return RoutineResult(name, "not_ready", "今日对局未满3局，暂不可领取")

    @staticmethod
    def _is_mail_overlay(text) -> bool:
        normalized = text.normalized
        return "选择一封邮件" in normalized and "一键领取" in normalized

    @staticmethod
    def _is_makeup_prompt(text) -> bool:
        normalized = text.normalized
        return "补签卡" in normalized and ("是否消耗" in normalized or "进行补签" in normalized)

    async def _resolve_makeup_prompt(self) -> bool:
        if self.config.share_use_makeup_card:
            if await self.ui.click_text("确定", "确认", action="use_makeup_card"):
                return True
        else:
            await self.ui.click_text("取消", action="decline_makeup_card")
        return False

    async def _confirm_reward(self) -> bool:
        frame = await self.ui.read()
        if frame is None:
            return False
        if frame.text.has("确认记录"):
            return await self.ui.click_text("确认记录", action="confirm_reward")
        if frame.text.has("获得新记忆", "特殊奖励") and frame.text.has("确认"):
            return await self.ui.click_text("确认", action="confirm_reward")
        return False

    async def _run_store_special(self, name: str) -> RoutineResult:
        frame = await self.ui.read()
        if frame is None:
            return RoutineResult(name, "failed", "游戏窗口不可用")

        if frame.text.has("领取"):
            return await self._claim_free_gift(frame)
        if frame.text.has("已领取"):
            return RoutineResult(name, "skipped_already")

        if frame.text.has(*HOME_LABELS):
            store_pt = _find_topbar_icon(frame, "topbar_store_icon.png") or STORE_ICON
            if not await self.ui.click_reference(store_pt, "open_store"):
                return RoutineResult(name, "failed", "商城图标点击失败")
            frame = await self.ui.wait_for(*STORE_LABELS, timeout=10)
            if frame is None:
                return RoutineResult(name, "failed", "未进入商城")
        elif not frame.text.has(*STORE_LABELS):
            # A stray modal may cover the lobby. Back out before trying again.
            for _ in range(2):
                await self.ui.close_modal("close_before_store")
                frame = await self.ui.read()
                if frame is not None and frame.text.has(*HOME_LABELS):
                    break
            if frame is None or not frame.text.has(*HOME_LABELS):
                return RoutineResult(name, "unavailable", "当前界面不是归宿或商城")
            store_pt = _find_topbar_icon(frame, "topbar_store_icon.png") or STORE_ICON
            if not await self.ui.click_reference(store_pt, "open_store"):
                return RoutineResult(name, "failed", "商城图标点击失败")
            frame = await self.ui.wait_for(*STORE_LABELS, timeout=10)
            if frame is None:
                return RoutineResult(name, "failed", "未进入商城")

        if frame.text.has("每日免费礼包"):
            if not await self.ui.click_text("每日免费礼包", action="open_daily_free_gift"):
                return RoutineResult(name, "failed", "每日礼包卡片点击失败")
        else:
            use_fixed_tab = getattr(self.config, "store_special_fixed_tab", True)
            if not use_fixed_tab:
                await LoginRoutineRunner._share_log(
                    self.ui,
                    "warning",
                    "商城特惠：固定点页签开关关闭，回退旧的全页找字（存在误点商品卡角标风险）",
                )
                opened = await self.ui.click_text("特惠", action="open_store_special_tab")
            else:
                opened = await self.ui.click_reference(
                    STORE_SPECIAL_TAB, "open_store_special_tab"
                )
                if not opened:
                    # 兜底：只在顶部菜单带内、精确匹配“特惠”，绝不命中商品卡角标。
                    opened = await self.ui.click_text(
                        "特惠",
                        action="open_store_special_tab_band",
                        exact=True,
                        rect=STORE_SPECIAL_TAB_RECT,
                    )
            if not opened:
                await LoginRoutineRunner._share_log(
                    self.ui, "warning", "商城特惠：特惠页签未命中，跳过（不误点商品卡）"
                )
                return RoutineResult(name, "unavailable", "特惠页签未命中")
            frame = await self.ui.wait_for("每日免费礼包", timeout=8)
            if frame is None:
                await LoginRoutineRunner._share_log(
                    self.ui,
                    "warning",
                    "商城特惠：进入后未出现每日免费礼包，跳过（不二次点击特惠，不点商品卡）",
                )
                return RoutineResult(name, "unavailable", "特惠页没有每日免费礼包")
            if not await self.ui.click_text("每日免费礼包", action="open_daily_free_gift"):
                return RoutineResult(name, "failed", "每日礼包卡片点击失败")

        frame = await self.ui.wait_for("领取", "已领取", "免费", timeout=8)
        if frame is None:
            return RoutineResult(name, "failed", "礼包详情未加载")
        if frame.text.has("已领取"):
            return RoutineResult(name, "skipped_already")
        return await self._claim_free_gift(frame)

    async def _claim_free_gift(self, frame: UiFrame) -> RoutineResult:
        if frame.text.has("购买") and not frame.text.has("领取") and not frame.text.has("免费"):
            return RoutineResult("store_special", "unavailable", "只出现购买按钮，已中止（不自动付费）")
        clicked = await self.ui.click_text("领取", action="claim_daily_free_gift")
        if not clicked:
            # 现版本礼包详情按钮文案为“免费”，与“领取”等价。
            clicked = await self.ui.click_text("免费", action="claim_daily_free_gift")
        if not clicked:
            return RoutineResult("store_special", "failed", "领取按钮点击失败")
        frame = await self.ui.wait_for("确认记录", "获得新记忆", timeout=8)
        if frame is not None and frame.text.has("确认记录"):
            await self.ui.click_text("确认记录", action="confirm_daily_free_gift")
        if not self.config.store_allow_purchase:
            # Defensive guard: never walk into a paid confirmation if the UI changed.
            frame = await self.ui.read()
            if frame is not None and frame.text.has("确认购买", "支付"):
                await self.ui.close_modal("cancel_unexpected_purchase")
                return RoutineResult("store_special", "failed", "出现付费确认，已退出")
        return RoutineResult("store_special", "done")

    async def _return_home(self) -> None:
        frame = await self.ui.read()
        if frame is not None and frame.text.has(*HOME_LABELS):
            return
        # 若已弹出退出加页手记确认框，直接点「确定」并等待回到归宿大厅。
        if frame is not None and frame.text.has("匹配界面") and frame.text.has("确定"):
            if await self.ui.click_text("确定", action="exit_journal_lobby"):
                home = await self.ui.wait_for(*HOME_LABELS, timeout=6)
                if home is not None:
                    return
                frame = await self.ui.read()
        # 加页手记大厅（匹配界面）：先点左上角退出箭头，再点确认框「确定」回主界面。
        if frame is not None and frame.text.has("开始推演"):
            if await self.ui.click_reference(Point(46, 80), "exit_journal_lobby_back"):
                await self.ui.sleep(0.8)
                confirm = await self.ui.wait_for("确定", *HOME_LABELS, timeout=4)
                if confirm is not None and confirm.text.has(*HOME_LABELS):
                    return
                if confirm is not None and confirm.text.has("确定"):
                    if await self.ui.click_text("确定", action="exit_journal_lobby"):
                        home = await self.ui.wait_for(*HOME_LABELS, timeout=6)
                        if home is not None:
                            return
                frame = await self.ui.read()
                if frame is not None and frame.text.has(*HOME_LABELS):
                    return
        if frame is not None and frame.text.has(*BACK_ARROW_SUBPAGES):
            if await self.ui.click_reference(Point(46, 80), "return_home_back"):
                await self.ui.sleep(0.6)
                frame = await self.ui.read()
                if frame is not None and frame.text.has(*HOME_LABELS):
                    return
        for _ in range(2):
            frame = await self.ui.read()
            if frame is not None and frame.text.has(*HOME_LABELS):
                return
            # ESC on the 推演 lobby opens a confirm dialog instead of leaving.
            if frame is not None and frame.text.has("匹配界面") and frame.text.has("确定"):
                if await self.ui.click_text("确定", action="exit_journal_lobby"):
                    await self.ui.sleep(1.2)
                    continue
            await self.ui.press("esc", "return_home")
        # Lobby sub-pages (activity, shop, guild) ignore ESC and only close via
        # the top-left back arrow.
        for attempt in range(2):
            if await self.ui.click_reference(Point(46, 80), "return_home_back"):
                await self.ui.sleep(0.6)
                frame = await self.ui.read()
                if frame is not None and frame.text.has(*HOME_LABELS):
                    return
            if attempt == 0:
                for _ in range(2):
                    frame = await self.ui.read()
                    if frame is not None and frame.text.has(*HOME_LABELS):
                        return
                    if frame is not None and frame.text.has("匹配界面") and frame.text.has("确定"):
                        if await self.ui.click_text("确定", action="exit_journal_lobby"):
                            await self.ui.sleep(1.2)
                            continue
                    await self.ui.press("esc", "return_home")
        await self.ui.log("warning", "登录后日常结束，但未确认回到归宿")


def _account_key_from_ctx(ctx: AutomationContext) -> str:
    automation = getattr(getattr(ctx, "config", None), "automation", None)
    return (
        getattr(automation, "login_account_uuid", "")
        or getattr(automation, "login_account_name", "")
        or "default"
    )


async def maybe_claim_daily_battle_rewards(
    ctx: AutomationContext,
    control: TaskControl,
    *,
    source: str,
    return_home: bool = True,
    delta: int = 1,
    deadline_sec: float = 120.0,
) -> RoutineResult | None:
    """Increment the shared daily match counter and claim battle_stats at >= N matches."""
    automation = getattr(getattr(ctx, "config", None), "automation", None)
    routine_cfg = getattr(automation, "login_routine", None)
    if routine_cfg is None:
        return None
    account = _account_key_from_ctx(ctx)
    state = LoginRoutineState.load()
    matches = (
        state.record_match_completed(account, delta=delta)
        if delta > 0
        else state.matches_today(account)
    )
    if not (
        getattr(routine_cfg, "enabled", False)
        and getattr(routine_cfg, "battle_stats", True)
        and getattr(routine_cfg, "battle_stats_after_matches", True)
    ):
        return None
    prev = state.get(account, "battle_stats")
    if prev == "done" or (
        prev == "skipped_already" and state.get_flag(account, "battle_stats_verified")
    ):
        return None
    min_matches = max(1, int(getattr(routine_cfg, "battle_stats_min_matches", 3) or 3))
    if matches < min_matches:
        return None
    await ctx.emit(
        "log",
        level="info",
        source=source,
        message=f"今日跨模式已完成 {matches} 局，前往推理之径领取每日对局奖励",
        data={"important": True},
    )
    try:
        runner = LoginRoutineRunner(ctx, control, monotonic() + deadline_sec)
        return await runner.run_battle_stats_only(return_home=return_home)
    except TaskCancelled:
        raise
    except Exception as error:
        await ctx.emit(
            "log",
            level="warning",
            source=source,
            message=f"跨模式领取每日对局奖励失败：{error}",
            data={"important": True},
        )
        return RoutineResult("battle_stats", "failed", str(error))

