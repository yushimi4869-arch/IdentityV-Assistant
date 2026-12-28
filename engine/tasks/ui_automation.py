from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass
from time import monotonic
from typing import Any, Iterable, Sequence

from app.context import AutomationContext
from core.models import CoordinateSpace, Point, Rect
from input.windows_sendinput import ForegroundLostError
from tasks.base import TaskControl
from vision.ocr import OcrResult, RapidOcrEngine
from vision.ui_text import UiTextMatch, UiTextSnapshot, build_snapshot, normalize_ui_text


class TaskCancelled(Exception):
    """Raised when the user stops a task while a UI routine is running."""


@dataclass(frozen=True)
class UiFrame:
    image: Any
    window: Any
    text: UiTextSnapshot


# Grid emptiness thresholds (see chapter_sell ROI_GRID). Calibrated 2026-12-11
# against the 1924×1127 reference batch under assets/templates/chapter_sell/:
# occupied: mythic 1 card / epic 12 cards / rare 3 cards; empty: the archived
# unique empty sample. Occupied never satisfies all three AND-ed empty conditions.
_GRID_EMPTY_MAX_EDGE = 0.025
_GRID_EMPTY_MAX_STD = 22.0
_GRID_EMPTY_MAX_DARK = 0.01


class UiAutomation:
    """Small OCR-driven UI navigator shared by login routines and mode entry."""

    def __init__(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        deadline: float,
        source: str,
        *,
        ocr: RapidOcrEngine | None = None,
    ) -> None:
        self.ctx = ctx
        self.control = control
        self.deadline = deadline
        self.source = source
        self.ocr = ocr or RapidOcrEngine()
        self._ocr_warning_logged = False

    async def check(self) -> None:
        if not self.control.resumed.is_set():
            self.ctx.input.release_all()
            paused_at = monotonic()
            await self.control.wait_if_paused()
            self.deadline += monotonic() - paused_at
        if self.control.cancelled.is_set() or getattr(
            getattr(self.ctx, "cancellation", None), "cancelled", False
        ):
            raise TaskCancelled
        if monotonic() >= self.deadline:
            raise TimeoutError("ui_routine")

    async def sleep(self, seconds: float) -> None:
        remaining = max(0.0, seconds)
        while remaining > 0:
            await self.check()
            step = min(remaining, 0.02)
            before = monotonic()
            await asyncio.sleep(step)
            remaining -= monotonic() - before

    async def read(self) -> UiFrame | None:
        await self.check()
        window = self.ctx.window.find_window()
        if window is None:
            return None
        if window.is_minimized or not window.is_foreground:
            self.ctx.window.bring_to_front()
            window = self.ctx.window.find_window()
        if window is None or window.is_minimized:
            return None
        try:
            frame = self.ctx.capture.capture(window.client_rect, window.hwnd)
        except Exception:
            return None
        self.ctx.metrics.screenshots += 1
        try:
            results = self.ocr.read_text(frame.image)
        except RuntimeError as error:
            if not self._ocr_warning_logged:
                await self.log("warning", f"OCR 不可用：{error}")
                self._ocr_warning_logged = True
            return UiFrame(frame.image, window, build_snapshot(()))
        return UiFrame(frame.image, window, build_snapshot(results))

    async def log(self, level: str, message: str) -> None:
        await self.ctx.emit(
            "log",
            level=level,
            source=self.source,
            message=message,
            data={"important": True},
        )

    @staticmethod
    def _point(result: OcrResult, image: Any, window: Any) -> Point:
        """Convert an OCR bbox centre to client-relative coordinates (matching click_reference)."""
        height, width = image.shape[:2]
        client = window.client_rect
        return Point(
            round((result.bbox.left + result.bbox.width / 2) * client.width / max(width, 1)),
            round((result.bbox.top + result.bbox.height / 2) * client.height / max(height, 1)),
        )

    async def click_match(self, match: UiTextMatch, frame: UiFrame, action: str) -> bool:
        await self.check()
        window = self.ctx.window.find_window()
        if window is None:
            return False
        point = self._point(match.result, frame.image, window)
        radius_x = max(1, round(18 * window.client_rect.width / 1920))
        radius_y = max(1, round(18 * window.client_rect.height / 1080))
        if not await self._input_click(
            point,
            Rect(point.x - radius_x, point.y - radius_y, 2 * radius_x + 1, 2 * radius_y + 1),
        ):
            return False
        await self.ctx.emit(
            "planned_action",
            action=action,
            input="left_click",
            target={"x": point.x, "y": point.y},
        )
        await self.sleep(max(0.1, self.ctx.config.automation.screenshot_after_click_ms / 1000))
        return True

    @staticmethod
    def _bbox_in_fraction(
        bbox: Rect, img_w: int, img_h: int,
        rect: Sequence[float],
    ) -> bool:
        l, t, w, h = rect
        fx0, fy0, fx1, fy1 = l, t, l + w, t + h
        bx0 = bbox.left / max(img_w, 1)
        by0 = bbox.top / max(img_h, 1)
        bx1 = bbox.right / max(img_w, 1)
        by1 = bbox.bottom / max(img_h, 1)
        return max(bx0, fx0) < min(bx1, fx1) and max(by0, fy0) < min(by1, fy1)

    def _find_match(
        self,
        frame: UiFrame,
        labels: Sequence[str],
        *,
        exact: bool,
        exclude: Iterable[str],
        min_confidence: float,
        rect: Sequence[float] | None,
    ) -> UiTextMatch | None:
        img_h, img_w = frame.image.shape[:2]
        excluded = tuple(normalize_ui_text(value) for value in exclude)
        candidates: list[UiTextMatch] = []
        for result in frame.text.items:
            if result.confidence < min_confidence:
                continue
            if rect is not None and not self._bbox_in_fraction(result.bbox, img_w, img_h, rect):
                continue
            text = normalize_ui_text(result.text)
            if not text or any(value and value in text for value in excluded):
                continue
            for label in labels:
                needle = normalize_ui_text(label)
                if not needle:
                    continue
                if (text == needle if exact else needle in text):
                    candidates.append(UiTextMatch(result, label))
                    break
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda match: (
                match.result.confidence,
                len(normalize_ui_text(match.result.text)),
            ),
        )

    async def click_text(
        self,
        *labels: str,
        action: str = "click_ui_text",
        exact: bool = False,
        exclude: tuple[str, ...] = (),
        min_confidence: float = 0.55,
        rect: tuple[float, float, float, float] | None = None,
    ) -> bool:
        frame = await self.read()
        if frame is None:
            return False
        match = self._find_match(
            frame, labels, exact=exact, exclude=exclude,
            min_confidence=min_confidence, rect=rect,
        )
        if match is None:
            return False
        return await self.click_match(match, frame, action)

    async def find_text(
        self,
        *labels: str,
        rect: tuple[float, float, float, float] | None = None,
        min_confidence: float = 0.55,
    ) -> bool:
        frame = await self.read()
        if frame is None:
            return False
        return self._find_match(
            frame, labels, exact=False, exclude=(),
            min_confidence=min_confidence, rect=rect,
        ) is not None

    async def read_number_after(
        self,
        label: str,
        rect: tuple[float, float, float, float] | None = None,
        min_confidence: float = 0.55,
    ) -> int | None:
        """Read the amount next to a label (e.g. 出售总计: 28900).

        Anchored on the label box; only digits in the same horizontal band and
        to its right count. Returns None when the label or amount is absent so
        the caller can treat it as "unverified" instead of guessing a value.
        """
        frame = await self.read()
        if frame is None:
            return None
        img_h, img_w = frame.image.shape[:2]
        needle = normalize_ui_text(label)
        label_item = None
        for item in frame.text.items:
            if item.confidence < min_confidence:
                continue
            if rect is not None and not self._bbox_in_fraction(item.bbox, img_w, img_h, rect):
                continue
            if needle in normalize_ui_text(item.text):
                label_item = item
                break
        if label_item is None:
            return None
        band = 0.12 * img_h
        right_of = 0.02 * img_w
        amount: int | None = None
        for item in frame.text.items:
            if item.confidence < min_confidence:
                continue
            if abs(item.bbox.top - label_item.bbox.top) > band:
                continue
            if item.bbox.left < label_item.bbox.left - right_of:
                continue
            match = re.search(r"(\d[\d,]*)", normalize_ui_text(item.text))
            if not match:
                continue
            value = int(match.group(1).replace(",", ""))
            if amount is None or value > amount:
                amount = value
        return amount

    async def grid_is_empty(
        self, rect: tuple[float, float, float, float],
    ) -> bool | None:
        """Geometry/grayscale check for an empty right-hand warehouse grid.

        The empty sample is a uniform paper panel: low edge density, low gray
        std, almost no dark pixels. Occupied cards show dark borders and art,
        well above every threshold below. Card corner lock icons are ignored
        deliberately — locked cards still move-all successfully. Returns None
        when the frame cannot be read; callers must not treat None as empty.
        """
        try:
            import cv2
        except ImportError:
            return None
        frame = await self.read()
        if frame is None:
            return None
        img_h, img_w = frame.image.shape[:2]
        left, top, width, height = rect
        x0 = round(left * img_w)
        y0 = round(top * img_h)
        x1 = round((left + width) * img_w)
        y1 = round((top + height) * img_h)
        crop = frame.image[y0:y1, x0:x1]
        if crop.size == 0:
            return None
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        dark = float((gray < 100).mean())
        std = float(gray.std())
        edges = cv2.Canny(gray, 60, 160)
        edge = float((edges > 0).mean())
        return (
            edge < _GRID_EMPTY_MAX_EDGE
            and std < _GRID_EMPTY_MAX_STD
            and dark < _GRID_EMPTY_MAX_DARK
        )

    async def click_reference(self, point: Point, action: str) -> bool:
        await self.check()
        window = self.ctx.window.find_window()
        if window is None:
            return False
        client_point = CoordinateSpace().to_client(point, window.client_rect)
        radius_x = max(1, round(18 * window.client_rect.width / 1920))
        radius_y = max(1, round(18 * window.client_rect.height / 1080))
        if not await self._input_click(
            client_point,
            Rect(
                client_point.x - radius_x,
                client_point.y - radius_y,
                2 * radius_x + 1,
                2 * radius_y + 1,
            ),
        ):
            return False
        await self.ctx.emit(
            "planned_action",
            action=action,
            input="left_click",
            target={"x": client_point.x, "y": client_point.y},
        )
        await self.sleep(max(0.1, self.ctx.config.automation.screenshot_after_click_ms / 1000))
        return True

    async def click_reference_fraction(
        self, rect: tuple[float, float, float, float], action: str,
    ) -> bool:
        """Click the centre of a client-area fraction rect (1920×1080 base)."""
        await self.check()
        window = self.ctx.window.find_window()
        if window is None:
            return False
        left, top, width, height = rect
        base = Point(round((left + width / 2) * 1920), round((top + height / 2) * 1080))
        return await self.click_reference(base, action)

    async def _input_click(self, point: Point, bounds: Rect) -> bool:
        """Click after pulling the game back if the assistant took focus.

        The SendInput backend refuses every click while another window owns the
        foreground.  The task bar click that starts a task does exactly that,
        so recover once here instead of failing every chore.
        """
        for attempt in range(2):
            try:
                self.ctx.input.click(point, bounds=bounds)
                return True
            except ForegroundLostError:
                self.ctx.input.release_all()
                if attempt:
                    return False
                try:
                    self.ctx.window.bring_to_front()
                except Exception:
                    pass
                await self.sleep(0.35)
            except Exception:
                self.ctx.input.release_all()
                return False
        return False

    async def press(self, key: str, action: str) -> bool:
        await self.check()
        for attempt in range(2):
            try:
                self.ctx.input.press(key)
                break
            except ForegroundLostError:
                self.ctx.input.release_all()
                if attempt:
                    return False
                try:
                    self.ctx.window.bring_to_front()
                except Exception:
                    pass
                await self.sleep(0.35)
            except Exception:
                self.ctx.input.release_all()
                return False
        else:
            return False
        await self.ctx.emit("planned_action", action=action, input="key", key=key)
        await self.sleep(0.35)
        return True

    async def wait_for(
        self,
        *labels: str,
        timeout: float,
        interval: float = 0.45,
        min_confidence: float = 0.55,
    ) -> UiFrame | None:
        end = min(self.deadline, monotonic() + max(0.1, timeout))
        while monotonic() < end:
            frame = await self.read()
            if frame is not None and frame.text.has(*labels, min_confidence=min_confidence):
                return frame
            await self.sleep(interval + random.uniform(-0.08, 0.08))
        return None

    async def close_modal(self, action: str = "close_ui_modal") -> None:
        # ESC is the game's universal back action; it never confirms a purchase.
        await self.press("esc", action)

