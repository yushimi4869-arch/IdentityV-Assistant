"""Journal lobby map/difficulty/role preset verification and OCR-anchored switching."""
from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from config.schema import (
    JOURNAL_DIFFICULTY_LABELS_ZH,
    JOURNAL_MAP_LABELS_ZH,
    JOURNAL_ROLE_LABELS_ZH,
)
from core.models import CoordinateSpace, Point
from tasks.ui_automation import TaskCancelled
from vision.ui_text import UiTextMatch, normalize_ui_text

# 1920x1080 client-area fractions calibrated from live screenshots (2026-12-28).
ROI_LOBBY_START = (0.80, 0.88, 0.14, 0.09)
ROI_MAP_LABEL = (0.74, 0.76, 0.14, 0.09)
ROI_DIFF_LABEL = (0.90, 0.76, 0.09, 0.09)
# Strictly bottom role button (y>=0.90); excludes overhead role tag around y~0.17.
ROI_ROLE_BUTTON = (0.35, 0.90, 0.15, 0.09)
# Map & difficulty picker ROIs and scroll arrows (1920x1080).
ROI_MAP_CAROUSEL = (0.05, 0.58, 0.60, 0.28)
ROI_DIFF_TABS = (0.65, 0.30, 0.33, 0.10)
ROI_MAP_CONFIRM = (0.74, 0.85, 0.20, 0.10)
# Difficulty strip must be dragged horizontally to reveal hidden tabs (y~0.352).
DIFF_DRAG_Y = 380
DIFF_DRAG_LEFT_X = 1380
DIFF_DRAG_RIGHT_X = 1760
DIFF_DRAG_STEPS = 8
DIFF_DRAG_TOTAL_SEC = 0.35
# Role picker ROIs (left rail avoids title x=0.152 & preview x=0.922 duplicates).
ROI_ROLE_RAIL = (0.01, 0.18, 0.13, 0.72)
ROI_ROLE_CONFIRM = (0.76, 0.82, 0.18, 0.13)
BACK_ARROW_POINT = Point(56, 51)
_DIFF_ORDER = ("新手", "简单", "普通", "困难", "噩梦")

_KNOWN_MAP_LABELS = tuple(dict.fromkeys((*JOURNAL_MAP_LABELS_ZH.values(), "灵光镇")))
_KNOWN_DIFF_LABELS = tuple(JOURNAL_DIFFICULTY_LABELS_ZH.values())
_KNOWN_ROLE_LABELS = tuple(JOURNAL_ROLE_LABELS_ZH.values())


@dataclass(frozen=True)
class PresetCheckResult:
    status: str  # "ok" | "switched" | "failed" | "not_in_lobby" | "disabled"
    detail: str = ""
    observed: dict[str, str] | None = None


def _default_diag_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", "."))
    return root / "IdentityV-Assistant" / "logs" / "preset_diag"


def _frame_size(frame: Any) -> tuple[int, int]:
    image = getattr(frame, "image", None)
    shape = getattr(image, "shape", ()) if image is not None else ()
    if len(shape) >= 2 and shape[0] > 0 and shape[1] > 0:
        return int(shape[1]), int(shape[0])
    window = getattr(frame, "window", None)
    client = getattr(window, "client_rect", None)
    if client is not None and getattr(client, "width", 0) > 0 and getattr(client, "height", 0) > 0:
        return int(client.width), int(client.height)
    return 1920, 1080


def _item_center_frac(item: Any, img_w: int, img_h: int) -> tuple[float, float]:
    bbox = item.bbox
    cx = (bbox.left + bbox.width / 2.0) / max(img_w, 1)
    cy = (bbox.top + bbox.height / 2.0) / max(img_h, 1)
    return cx, cy


def _in_roi(item: Any, img_w: int, img_h: int, rect: Sequence[float]) -> bool:
    left, top, width, height = rect
    cx, cy = _item_center_frac(item, img_w, img_h)
    return left <= cx <= left + width and top <= cy <= top + height


def _items_in_roi(frame: Any, rect: Sequence[float], *, min_confidence: float = 0.45) -> list[Any]:
    img_w, img_h = _frame_size(frame)
    return [
        item for item in frame.text.items
        if getattr(item, "confidence", 0.0) >= min_confidence and _in_roi(item, img_w, img_h, rect)
    ]


def _pick_label(items: list[Any], known_labels: Sequence[str]) -> tuple[str, Any | None]:
    if not items:
        return "", None
    norm_known = [(label, normalize_ui_text(label)) for label in known_labels]
    exact: list[tuple[float, str, Any]] = []
    partial: list[tuple[float, int, str, Any]] = []
    for item in items:
        text = normalize_ui_text(getattr(item, "text", ""))
        if not text:
            continue
        conf = float(getattr(item, "confidence", 0.0))
        for label, needle in norm_known:
            if not needle:
                continue
            if text == needle:
                exact.append((conf, label, item))
                break
            if needle in text:
                partial.append((conf, len(needle), label, item))
                break
    if exact:
        _, label, item = max(exact, key=lambda row: row[0])
        return label, item
    if partial:
        _, _, label, item = max(partial, key=lambda row: (row[0], row[1]))
        return label, item
    best = max(items, key=lambda it: float(getattr(it, "confidence", 0.0)))
    raw = str(getattr(best, "text", "")).strip()
    return raw, best


def _find_exact_option(
    frame: Any,
    target_zh: str,
    *,
    rect: Sequence[float] | None = None,
    min_confidence: float = 0.55,
) -> Any | None:
    if frame is None:
        return None
    needle = normalize_ui_text(target_zh)
    if not needle:
        return None
    img_w, img_h = _frame_size(frame)
    matches: list[Any] = []
    for item in frame.text.items:
        if float(getattr(item, "confidence", 0.0)) < min_confidence:
            continue
        if rect is not None and not _in_roi(item, img_w, img_h, rect):
            continue
        if normalize_ui_text(getattr(item, "text", "")) == needle:
            matches.append(item)
    if not matches:
        return None
    return max(matches, key=lambda it: float(getattr(it, "confidence", 0.0)))


def _diff_drag_pair(frame: Any, target_diff: str) -> tuple[Point, Point] | None:
    if target_diff not in _DIFF_ORDER:
        return None
    right_drag = (Point(DIFF_DRAG_LEFT_X, DIFF_DRAG_Y), Point(DIFF_DRAG_RIGHT_X, DIFF_DRAG_Y))
    left_drag = (Point(DIFF_DRAG_RIGHT_X, DIFF_DRAG_Y), Point(DIFF_DRAG_LEFT_X, DIFF_DRAG_Y))
    if target_diff in ("新手", "简单"):
        return right_drag
    if target_diff in ("困难", "噩梦"):
        return left_drag
    target_idx = _DIFF_ORDER.index(target_diff)
    visible = [
        _DIFF_ORDER.index(label)
        for item in _items_in_roi(frame, ROI_DIFF_TABS, min_confidence=0.45)
        for label in _DIFF_ORDER
        if normalize_ui_text(getattr(item, "text", "")) == normalize_ui_text(label)
    ]
    if visible and target_idx > max(visible):
        return left_drag
    return right_drag


def _is_lobby(frame: Any) -> bool:
    if frame is None:
        return False
    needle = normalize_ui_text("开始推演")
    return any(
        needle in normalize_ui_text(getattr(item, "text", ""))
        for item in _items_in_roi(frame, ROI_LOBBY_START, min_confidence=0.55)
    )


def _read_observed_with_items(frame: Any) -> tuple[dict[str, str], dict[str, Any | None]]:
    map_label, map_item = _pick_label(_items_in_roi(frame, ROI_MAP_LABEL), _KNOWN_MAP_LABELS)
    diff_label, diff_item = _pick_label(_items_in_roi(frame, ROI_DIFF_LABEL), _KNOWN_DIFF_LABELS)
    role_label, role_item = _pick_label(_items_in_roi(frame, ROI_ROLE_BUTTON), _KNOWN_ROLE_LABELS)
    return (
        {"map": map_label, "difficulty": diff_label, "role": role_label},
        {"map": map_item, "difficulty": diff_item, "role": role_item},
    )


def _save_diag(diag_dir: Path, frame: Any, payload: dict[str, Any]) -> None:
    try:
        diag_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        image = getattr(frame, "image", None) if frame is not None else None
        if image is not None and hasattr(image, "shape"):
            try:
                import cv2

                ok, buf = cv2.imencode(".png", image)
                if ok:
                    (diag_dir / f"preset_fail_{stamp}.png").write_bytes(buf.tobytes())
            except Exception:
                pass
        items = []
        if frame is not None and getattr(frame, "text", None) is not None:
            for item in frame.text.items:
                bbox = getattr(item, "bbox", None)
                items.append({
                    "text": str(getattr(item, "text", "")),
                    "confidence": float(getattr(item, "confidence", 0.0)),
                    "bbox": [bbox.left, bbox.top, bbox.width, bbox.height] if bbox is not None else None,
                })
        data = {**payload, "ocr_items": items}
        (diag_dir / f"preset_fail_{stamp}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


class JournalPresetRunner:
    """Verify and switch journal lobby map/difficulty/role using OCR anchors."""

    def __init__(
        self,
        ui: Any,
        *,
        target_map: str,
        target_difficulty: str,
        target_role: str,
        enabled: bool = True,
        diag_dir: Path | None = None,
    ) -> None:
        self.ui = ui
        self.target_map = JOURNAL_MAP_LABELS_ZH.get(target_map, str(target_map).strip())
        self.target_difficulty = JOURNAL_DIFFICULTY_LABELS_ZH.get(
            target_difficulty, str(target_difficulty).strip()
        )
        self.target_role = JOURNAL_ROLE_LABELS_ZH.get(target_role, str(target_role).strip())
        self.enabled = bool(enabled)
        self.diag_dir = diag_dir if diag_dir is not None else _default_diag_dir()

    @property
    def _expected(self) -> dict[str, str]:
        return {
            "map": self.target_map,
            "difficulty": self.target_difficulty,
            "role": self.target_role,
        }

    def _matches(self, observed: dict[str, str]) -> bool:
        return (
            observed.get("map") == self.target_map
            and observed.get("difficulty") == self.target_difficulty
            and observed.get("role") == self.target_role
        )

    async def _log(self, level: str, message: str) -> None:
        log_fn = getattr(self.ui, "log", None)
        if callable(log_fn):
            await log_fn(level, message)

    async def _click_item(self, item: Any, frame: Any, action: str) -> bool:
        click_match = getattr(self.ui, "click_match", None)
        if callable(click_match):
            return bool(await click_match(UiTextMatch(item, str(getattr(item, "text", ""))), frame, action))
        img_w, img_h = _frame_size(frame)
        bbox = item.bbox
        cx = (bbox.left + bbox.width / 2.0) * 1920.0 / max(img_w, 1)
        cy = (bbox.top + bbox.height / 2.0) * 1080.0 / max(img_h, 1)
        return bool(await self.ui.click_reference(Point(round(cx), round(cy)), action))

    async def _drag_reference(self, start: Point, end: Point, action: str) -> bool:
        check = getattr(self.ui, "check", None)
        if callable(check):
            await check()
        drag_hook = getattr(self.ui, "drag_reference", None)
        if callable(drag_hook):
            return bool(await drag_hook(start, end, action))
        ctx = getattr(self.ui, "ctx", None)
        window_api = getattr(ctx, "window", None)
        inp = getattr(ctx, "input", None)
        if window_api is None or inp is None:
            return False
        move_mouse = getattr(inp, "move_mouse", None) or getattr(
            getattr(inp, "backend", None), "move_mouse", None
        )
        mouse_down = getattr(inp, "mouse_down", None)
        mouse_up = getattr(inp, "mouse_up", None)
        if not (callable(move_mouse) and callable(mouse_down) and callable(mouse_up)):
            return False
        window = window_api.find_window()
        if window is None:
            return False
        if getattr(window, "is_minimized", False) or not getattr(window, "is_foreground", True):
            bring = getattr(window_api, "bring_to_front", None)
            if callable(bring):
                bring()
                window = window_api.find_window()
        if window is None or getattr(window, "is_minimized", False):
            return False
        space = CoordinateSpace()
        c0 = space.to_client(start, window.client_rect)
        c1 = space.to_client(end, window.client_rect)
        step_sec = DIFF_DRAG_TOTAL_SEC / DIFF_DRAG_STEPS
        move_mouse(c0)
        await self.ui.sleep(0.04)
        down_called = False
        try:
            down_called = True
            mouse_down("left")
            for step in range(1, DIFF_DRAG_STEPS + 1):
                t = step / DIFF_DRAG_STEPS
                pt = Point(round(c0.x + (c1.x - c0.x) * t), round(c0.y + (c1.y - c0.y) * t))
                move_mouse(pt)
                await self.ui.sleep(step_sec)
        finally:
            if down_called:
                try:
                    mouse_up("left")
                except Exception:
                    pass
        emit = getattr(ctx, "emit", None)
        if callable(emit):
            await emit(
                "planned_action",
                action=action,
                input="drag",
                target={"from": [c0.x, c0.y], "to": [c1.x, c1.y]},
            )
        await self.ui.sleep(0.35)
        return True

    async def _find_diff_tab_with_drag(self, sub: Any) -> tuple[Any, Any | None]:
        opt = _find_exact_option(sub, self.target_difficulty, rect=ROI_DIFF_TABS)
        if opt is not None:
            return sub, opt
        preferred = _diff_drag_pair(sub, self.target_difficulty)
        if preferred is None:
            return sub, None
        opposite = (preferred[1], preferred[0])
        plan = (
            ("journal_preset_drag_diff_1", preferred),
            ("journal_preset_drag_diff_2", preferred),
            ("journal_preset_drag_diff_reverse", opposite),
        )
        for action, (start, end) in plan:
            if not await self._drag_reference(start, end, action):
                break
            await self.ui.sleep(0.4)
            sub = await self.ui.read()
            if sub is None:
                break
            opt = _find_exact_option(sub, self.target_difficulty, rect=ROI_DIFF_TABS)
            if opt is not None:
                return sub, opt
        return sub, None

    async def _exit_if_not_lobby(self, action: str) -> Any:
        frame = await self.ui.read()
        if frame is not None and _is_lobby(frame):
            return frame
        await self.ui.click_reference(BACK_ARROW_POINT, action)
        await self.ui.sleep(0.6)
        return await self.ui.read()

    async def _switch_map_diff(self, frame: Any, observed: dict[str, str], items: dict[str, Any | None]) -> None:
        need_map = observed["map"] != self.target_map
        need_diff = observed["difficulty"] != self.target_difficulty
        entry = (items["map"] or items["difficulty"]) if need_map else (items["difficulty"] or items["map"])
        if entry is None:
            return
        if not await self._click_item(entry, frame, "journal_preset_open_map_diff"):
            return
        await self.ui.sleep(0.8)
        sub = await self.ui.read()
        map_ok = not need_map
        diff_ok = not need_diff
        if need_map and sub is not None:
            opt = _find_exact_option(sub, self.target_map, rect=ROI_MAP_CAROUSEL)
            if opt is not None and await self._click_item(opt, sub, "journal_preset_pick_map"):
                map_ok = True
                await self.ui.sleep(0.6)
                sub = await self.ui.read()
        if need_diff and sub is not None:
            sub, opt = await self._find_diff_tab_with_drag(sub)
            if opt is not None and await self._click_item(opt, sub, "journal_preset_pick_diff"):
                diff_ok = True
                await self.ui.sleep(0.5)
                sub = await self.ui.read()
        if map_ok and diff_ok and sub is not None:
            confirm = _find_exact_option(sub, "选择地图", rect=ROI_MAP_CONFIRM)
            if confirm is not None and await self._click_item(confirm, sub, "journal_preset_confirm_map"):
                await self.ui.sleep(1.0)
        await self._exit_if_not_lobby("journal_preset_exit_map_diff")

    async def _switch_role(self) -> None:
        frame = await self._exit_if_not_lobby("journal_preset_back_before_role")
        if frame is None or not _is_lobby(frame):
            return
        _, items = _read_observed_with_items(frame)
        role_item = items["role"]
        if role_item is None:
            return
        if not await self._click_item(role_item, frame, "journal_preset_open_role"):
            return
        await self.ui.sleep(0.8)
        sub = await self.ui.read()
        role_ok = False
        if sub is not None:
            opt = _find_exact_option(sub, self.target_role, rect=ROI_ROLE_RAIL)
            if opt is not None and await self._click_item(opt, sub, "journal_preset_pick_role"):
                role_ok = True
                await self.ui.sleep(0.5)
                sub = await self.ui.read()
        if role_ok and sub is not None:
            confirm = _find_exact_option(sub, "确认选择", rect=ROI_ROLE_CONFIRM)
            if confirm is not None:
                await self._click_item(confirm, sub, "journal_preset_confirm_role")
                await self.ui.sleep(0.6)
            elif _find_exact_option(sub, "已选择", rect=ROI_ROLE_CONFIRM) is not None:
                await self.ui.click_reference(BACK_ARROW_POINT, "journal_preset_exit_role")
                await self.ui.sleep(0.6)
                return
        await self._exit_if_not_lobby("journal_preset_exit_role")

    async def ensure_preset(self) -> PresetCheckResult:
        if not self.enabled:
            return PresetCheckResult("disabled")
        last_frame: Any = None
        initial_obs: dict[str, str] | None = None
        final_obs: dict[str, str] | None = None
        try:
            frame = await self.ui.read()
            last_frame = frame
            if not _is_lobby(frame):
                return PresetCheckResult("not_in_lobby", detail="start button not visible")
            initial_obs, items = _read_observed_with_items(frame)
            if self._matches(initial_obs):
                return PresetCheckResult("ok", detail="preset already matches", observed=initial_obs)
            if initial_obs["map"] != self.target_map or initial_obs["difficulty"] != self.target_difficulty:
                await self._switch_map_diff(frame, initial_obs, items)
            if initial_obs["role"] != self.target_role:
                await self._switch_role()
            return await self._verify_final(initial_obs)
        except (TaskCancelled, asyncio.CancelledError):
            raise
        except Exception as exc:
            _save_diag(self.diag_dir, last_frame, {
                "expected": self._expected,
                "observed_initial": initial_obs,
                "observed_final": final_obs,
                "error": str(exc),
            })
            return PresetCheckResult("failed", detail=f"exception={exc}", observed=final_obs or initial_obs)

    async def _verify_final(self, initial_obs: dict[str, str]) -> PresetCheckResult:
        frame = await self.ui.read()
        for attempt in range(2):
            if _is_lobby(frame):
                break
            await self.ui.click_reference(BACK_ARROW_POINT, f"journal_preset_verify_back_{attempt + 1}")
            await self.ui.sleep(0.6)
            frame = await self.ui.read()
        final_obs, _ = _read_observed_with_items(frame) if frame is not None else (
            {"map": "", "difficulty": "", "role": ""}, {},
        )
        if frame is not None and _is_lobby(frame) and self._matches(final_obs):
            await self._log("info", f"预设已切换: {initial_obs} -> {final_obs}")
            return PresetCheckResult("switched", detail=f"from={initial_obs} to={final_obs}", observed=final_obs)
        expected = self._expected
        detail = (
            f"expected={expected['map']}/{expected['difficulty']}/{expected['role']} "
            f"observed={final_obs.get('map', '')}/{final_obs.get('difficulty', '')}/{final_obs.get('role', '')}"
        )
        _save_diag(self.diag_dir, frame, {
            "expected": expected,
            "observed_initial": initial_obs,
            "observed_final": final_obs,
        })
        await self._log("warning", f"预设切换失败: {detail}")
        return PresetCheckResult("failed", detail=detail, observed=final_obs)
