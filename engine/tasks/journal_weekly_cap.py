"""Logic Path weekly积分上限 (e.g. 42000/42000) parser and lobby checker."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.models import Point
from core.resources import resource_root
from tasks.ui_automation import TaskCancelled

LOBBY_ANCHORS = ("开始推演",)
SEASON_LABELS = ("剧情奖励", "对战统计", "登录分享")
REASONING_PATH_LABEL = "推理之径"
REASONING_TOP_MAX_Y = 0.15
REASONING_FALLBACK_POINTS = (Point(1122, 50), Point(1026, 50), Point(995, 50))
BACK_POINTS = (Point(70, 76), Point(46, 80))

# Top-bar fraction bounds: exclude bottom '586/1000' and top-right puzzle '14418'.
_TOP_MAX_Y = 0.14
_TOP_MIN_X = 0.18
_TOP_MAX_X = 0.53
_FALLBACK_ANCHOR_X = (0.22, 0.42)
_FALLBACK_ANCHOR_Y = (0.02, 0.12)
_PAIR_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
_MIN_CAP_LIMIT = 1000


@dataclass(frozen=True)
class WeeklyCapResult:
    status: str  # "ok" | "reached" | "unavailable" | "not_in_lobby" | "failed"
    current: int | None = None
    limit: int | None = None
    detail: str = ""


def _clean_num_text(text: str) -> str:
    return (
        str(text or "")
        .replace("／", "/")
        .replace(",", "")
        .replace("，", "")
        .replace("\u00a0", "")
        .replace("\u3000", "")
        .replace(" ", "")
    )


def _valid_pair(cur: int, cap: int) -> bool:
    return cap >= _MIN_CAP_LIMIT and 0 <= cur <= cap * 2


def _extract_pair(text: str) -> tuple[int, int] | None:
    for match in _PAIR_RE.finditer(_clean_num_text(text)):
        cur, cap = int(match.group(1)), int(match.group(2))
        if _valid_pair(cur, cap):
            return cur, cap
    return None


def find_reasoning_path_point(items: Any, img_w: int, img_h: int) -> Point | None:
    """Locate 推理之径 in top bar, computing sub-span x when merged with 商城."""
    if not items or img_w <= 0 or img_h <= 0:
        return None
    best: tuple[int, float, Point] | None = None
    for item in items:
        bbox = getattr(item, "bbox", None)
        if bbox is None:
            continue
        conf = float(getattr(item, "confidence", 1.0))
        if conf < 0.45:
            continue
        cy_px = bbox.top + bbox.height / 2.0
        if cy_px / img_h > REASONING_TOP_MAX_Y:
            continue
        text = str(getattr(item, "text", "")).strip()
        if REASONING_PATH_LABEL not in text:
            continue
        if text == REASONING_PATH_LABEL:
            cx_px = bbox.left + bbox.width / 2.0
            exact_rank = 1
        else:
            idx = text.index(REASONING_PATH_LABEL)
            cx_px = bbox.left + bbox.width * ((idx + 2.0) / max(1, len(text)))
            exact_rank = 0
        pt = Point(round(cx_px * 1920.0 / img_w), round(cy_px * 1080.0 / img_h))
        if best is None or (exact_rank, conf) > (best[0], best[1]):
            best = (exact_rank, conf, pt)
    return best[2] if best is not None else None


def parse_weekly_cap(items: Any, img_w: int, img_h: int) -> tuple[int, int] | None:
    """Parse Logic Path weekly (current, limit) from OCR items in the top bar."""
    if not items or img_w <= 0 or img_h <= 0:
        return None
    top_items: list[tuple[float, float, Any, str]] = []
    for item in items:
        bbox = getattr(item, "bbox", None)
        if bbox is None or getattr(item, "confidence", 1.0) < 0.45:
            continue
        cx = (bbox.left + bbox.width / 2.0) / img_w
        cy = (bbox.top + bbox.height / 2.0) / img_h
        if cy <= _TOP_MAX_Y and _TOP_MIN_X <= cx <= _TOP_MAX_X:
            top_items.append((cx, cy, item, _clean_num_text(getattr(item, "text", ""))))
    if not top_items:
        return None

    # Strong anchor: "本周上限"; weak fallback: "上限" inside tight top-left band.
    anchor_row: tuple[float, float, Any, str] | None = None
    for row in top_items:
        if "本周上限" in row[3]:
            anchor_row = row
            break
    if anchor_row is None:
        for cx, cy, item, cleaned in top_items:
            if (
                "上限" in cleaned
                and _FALLBACK_ANCHOR_X[0] <= cx <= _FALLBACK_ANCHOR_X[1]
                and _FALLBACK_ANCHOR_Y[0] <= cy <= _FALLBACK_ANCHOR_Y[1]
            ):
                anchor_row = (cx, cy, item, cleaned)
                break
    if anchor_row is None:
        return None

    _, anchor_cy, anchor_item, anchor_text = anchor_row
    # 1. Merged format: '本周上限 1438/42000'
    merged = _extract_pair(anchor_text)
    if merged is not None:
        return merged

    # Gather nearby right-hand boxes on the same horizontal band.
    band_items: list[tuple[int, int, str]] = []
    for _cx, cy, item, cleaned in top_items:
        if item is anchor_item or not cleaned:
            continue
        if abs(cy - anchor_cy) <= 0.06 and item.bbox.left >= anchor_item.bbox.left - 0.02 * img_w:
            band_items.append((item.bbox.left, item.bbox.top, cleaned))
    band_items.sort(key=lambda row: (row[0], row[1]))

    # 2. Two-box split: '本周上限' + '1438/42000'
    for _left, _top, cleaned in band_items:
        pair = _extract_pair(cleaned)
        if pair is not None:
            return pair

    # 3. Three-box split: '本周上限' + '1438' + '/' + '42000'
    after_anchor = anchor_text.split("上限", 1)[-1]
    combined = after_anchor + "".join(row[2] for row in band_items)
    return _extract_pair(combined)


def _default_template_dir() -> Path:
    try:
        return resource_root() / "assets" / "templates" / "journal"
    except Exception:
        return Path(__file__).resolve().parents[2] / "assets" / "templates" / "journal"


def _load_template(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        import cv2
        import numpy as np

        return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


def _match_template_center(image: Any, template: Any, *, threshold: float = 0.78) -> Point | None:
    if image is None or template is None:
        return None
    shape = getattr(image, "shape", ())
    tshape = getattr(template, "shape", ())
    if len(shape) < 2 or len(tshape) < 2:
        return None
    try:
        import cv2

        h, w = int(shape[0]), int(shape[1])
        th, tw = int(tshape[0]), int(tshape[1])
        if h <= 0 or w <= 0 or th <= 0 or tw <= 0:
            return None
        scaled = template
        if (w, h) != (1920, 1080):
            sw = max(4, round(tw * w / 1920.0))
            sh = max(4, round(th * h / 1080.0))
            if sw != tw or sh != th:
                scaled = cv2.resize(template, (sw, sh))
                th, tw = scaled.shape[:2]
        if th > h or tw > w:
            return None
        res = cv2.matchTemplate(image, scaled, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if float(max_val) < threshold:
            return None
        cx = max_loc[0] + tw / 2.0
        cy = max_loc[1] + th / 2.0
        return Point(round(cx * 1920.0 / w), round(cy * 1080.0 / h))
    except Exception:
        return None


class JournalWeeklyCapChecker:
    """Navigate from journal lobby to Logic Path and check weekly积分上限."""

    def __init__(self, ui: Any, *, template_dir: Path | None = None) -> None:
        self.ui = ui
        self.template_dir = template_dir if template_dir is not None else _default_template_dir()
        self._tpl_lobby = _load_template(self.template_dir / "lobby_anchor.png")
        self._tpl_icon = _load_template(self.template_dir / "reasoning_path_icon.png")
        self._tpl_page = _load_template(self.template_dir / "reasoning_path_page.png")

    def _is_lobby(self, frame: Any) -> bool:
        if frame is None:
            return False
        text = getattr(frame, "text", None)
        if text is not None and text.has(*LOBBY_ANCHORS, min_confidence=0.55):
            return True
        if self._tpl_lobby is not None:
            return _match_template_center(getattr(frame, "image", None), self._tpl_lobby) is not None
        return False

    def _is_reasoning_page(self, frame: Any) -> bool:
        if frame is None:
            return False
        text = getattr(frame, "text", None)
        if text is not None:
            if text.has("本周上限", min_confidence=0.45):
                return True
            if self._frame_weekly_cap(frame) is not None:
                return True
        if self._tpl_page is not None:
            return _match_template_center(getattr(frame, "image", None), self._tpl_page) is not None
        return False

    @staticmethod
    def _is_season_page(frame: Any) -> bool:
        text = getattr(frame, "text", None) if frame is not None else None
        return text is not None and text.has(*SEASON_LABELS, min_confidence=0.55)

    @staticmethod
    def _frame_size(frame: Any) -> tuple[int, int] | None:
        image = getattr(frame, "image", None)
        shape = getattr(image, "shape", ()) if image is not None else ()
        if len(shape) >= 2 and shape[0] > 0 and shape[1] > 0:
            return int(shape[1]), int(shape[0])
        client = getattr(getattr(frame, "window", None), "client_rect", None)
        if client is None:
            return None
        w, h = int(getattr(client, "width", 0)), int(getattr(client, "height", 0))
        return (w, h) if w > 0 and h > 0 else None

    @classmethod
    def _frame_weekly_cap(cls, frame: Any) -> tuple[int, int] | None:
        if frame is None or getattr(frame, "text", None) is None:
            return None
        size = cls._frame_size(frame)
        if size is None:
            return None
        return parse_weekly_cap(frame.text.items, size[0], size[1])

    async def _return_lobby(self) -> bool:
        for round_idx in range(2):
            for idx, point in enumerate(BACK_POINTS):
                frame = await self.ui.read()
                if self._is_lobby(frame):
                    return True
                await self.ui.click_reference(point, f"weekly_cap_back_{round_idx + 1}_{idx + 1}")
                await self.ui.sleep(0.5)
            frame = await self.ui.read()
            if self._is_lobby(frame):
                return True
            press = getattr(self.ui, "press", None)
            if callable(press):
                await press("esc", f"weekly_cap_back_esc_{round_idx + 1}")
                await self.ui.sleep(0.5)
        return self._is_lobby(await self.ui.read())

    async def _try_open_reasoning_path(self, lobby_frame: Any) -> tuple[Any | None, str]:
        attempts: list[tuple[str, Any]] = []
        if self._tpl_icon is not None:
            tpl_pt = _match_template_center(getattr(lobby_frame, "image", None), self._tpl_icon)
            if tpl_pt is not None:
                attempts.append(("tpl", lambda p=tpl_pt: self.ui.click_reference(p, "weekly_cap_open_icon_tpl")))
        size = self._frame_size(lobby_frame)
        if size is not None and getattr(lobby_frame, "text", None) is not None:
            span_pt = find_reasoning_path_point(lobby_frame.text.items, size[0], size[1])
            if span_pt is not None:
                attempts.append(("ocr_span", lambda p=span_pt: self.ui.click_reference(p, "weekly_cap_open_ocr_span")))
        for idx, pt in enumerate(REASONING_FALLBACK_POINTS):
            attempts.append((
                f"pt_{idx + 1}",
                lambda p=pt, n=idx + 1: self.ui.click_reference(p, f"weekly_cap_open_pt_{n}"),
            ))

        for label, click_fn in attempts:
            clicked = await click_fn()
            if not clicked:
                continue
            await self.ui.sleep(0.8)
            page = await self.ui.read()
            if self._is_reasoning_page(page):
                return page, ""
            if self._is_season_page(page):
                return None, "opened season page instead of reasoning path"
            if not self._is_lobby(page):
                back_ok = await self._return_lobby()
                if not back_ok:
                    return None, f"unexpected page after {label} and could not return to lobby"
        return None, "failed to open reasoning path"

    async def check(self) -> WeeklyCapResult:
        dirty = False
        try:
            frame = await self.ui.read()
            if not self._is_lobby(frame):
                return WeeklyCapResult("not_in_lobby", detail="not in journal lobby")
            dirty = True
            loaded, err = await self._try_open_reasoning_path(frame)
            if loaded is None:
                return WeeklyCapResult("unavailable", detail=err)
            parsed = self._frame_weekly_cap(loaded)
            for _ in range(2):
                if parsed is not None:
                    break
                await self.ui.sleep(0.6)
                next_frame = await self.ui.read()
                parsed = self._frame_weekly_cap(next_frame)
            if parsed is None:
                return WeeklyCapResult("unavailable", detail="weekly cap counter not found")
            cur, cap = parsed
            status = "reached" if cur >= cap else "ok"
            return WeeklyCapResult(status, current=cur, limit=cap, detail=f"{cur}/{cap}")
        except (TaskCancelled, asyncio.CancelledError):
            dirty = False
            raise
        except Exception as exc:
            return WeeklyCapResult("failed", detail=str(exc))
        finally:
            if dirty:
                try:
                    await self._return_lobby()
                except (TaskCancelled, asyncio.CancelledError):
                    raise
                except Exception:
                    pass
