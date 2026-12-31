"""JournalTask: run IDV-auto's "加页手记" FSM inside the engine process.

Injection choice (documented per the task contract)
---------------------------------------------------
IDV-auto's ``main.py`` builds its context from module-level factory functions
(``_open_capture`` / ``_open_input``) and then drives ``StateMachine.run_once``
in a plain loop.  We deliberately do **not** monkeypatch those factories: the
upstream launcher hooks are tightly coupled to MuMu/PostMessage, and patching
module globals would race with any other engine task.  Instead we take the
**construction-argument** path exactly as ``main.py::_run_connected`` does:

    Context(cap, inp, cfg=..., quota=..., motion=..., strict=False)
    StateMachine(ctx, "Prepare") + register every class in tasks.states.ALL

with ``cap``/``inp`` replaced by :mod:`app.journal_adapters`.  No upstream file
is modified, nothing is imported from ``main.py``, and no subprocess is used.
The vendored tree is loaded under an isolated ``idv_auto.*`` namespace, so
``config``/``core``/``tasks`` imports inside it never collide with the engine's
own packages (see :class:`IdvAutoLoader`).

Threading model
---------------
The FSM is synchronous (states call blocking ``sleep`` inside actions).  It runs
in one dedicated thread.  The asyncio side only bridges ``TaskControl``:

* pause  -> at the next tick boundary the thread releases every held key
            (``motion.stop()`` + ``input.release_all()``) and waits;
* cancel -> the thread stops before its next input, the async side releases
            keys immediately, and the task returns ``USER_STOPPED``;
* progress -> the thread publishes a snapshot; the async monitor emits
            ``task_progress`` so heartbeats and the UI stay live.

stdout purity
-------------
IDV-auto logs with ``print`` from its own state/badge threads.  The engine's
NDJSON protocol owns stdout.  While this task is active, ``sys.stdout`` is
wrapped so that writes from **non-main threads** are diverted to stderr; the
asyncio main thread (the only writer of protocol messages) passes through
untouched.  That covers the FSM thread plus any helper threads IDV-auto spawns.
"""
from __future__ import annotations

import asyncio
import builtins
import contextlib
import importlib.machinery
import json
import os
import sys
import threading
import time
import traceback
import types
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from app.context import AutomationContext
from app.journal_adapters import (
    CaptureAdapter,
    InputAdapter,
    JournalAborted,
    JournalResolutionError,
    JournalWindowLost,
)
from config.schema import (
    DEFAULT_LOADOUT_ITEMS,
    EngineConfig,
    normalize_journal_map,
    normalize_journal_role,
    normalize_loadout_items,
    normalize_map_difficulty,
    normalize_run_key,
)
from core.enums import ErrorCode, TaskFinishReason
from core.models import Point
from core.resources import resource_root
from input.windows_sendinput import ForegroundLostError, WindowsSendInput
from tasks.base import AutomationTask, TaskControl
from tasks.journal_daily import JournalDailyRoutine
from tasks.journal_preset import JournalPresetRunner
from tasks.journal_weekly_cap import JournalWeeklyCapChecker
from tasks.login_lobby_task import LoginLobbyTask
from tasks.login_routine import LoginRoutineRunner, LoginRoutineState, _account_key_from_ctx
from tasks.mode_entry import ensure_mode_entry
from tasks.ui_automation import UiAutomation
from tasks.chapter_sell import ChapterSellRunner, ChapterSellSettings
from vision.ocr import RapidOcrEngine
from vision.ui_text import normalize_ui_text


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
_STAGES = ("observe", "dry_run", "short", "limited", "normal")
_DEFAULT_JOURNAL = {
    "sec": 0.0,
    "loop": 1,
    "difficulty": "S0",
    "map": "doom_daughter",
    "map_difficulty": "novice",
    "role": "messenger",
    "run_key": "shift",
    "loadout_items": DEFAULT_LOADOUT_ITEMS,
    "stage": "limited",
    "live_snap": False,
    "foreground_wait_sec": 20.0,
    "foreground_wait_poll_sec": 0.5,
    "disconnect_guard_enabled": True,
    "disconnect_check_interval_sec": 20.0,
    "disconnect_max_reconnects": 3,
    "journal_checkin": True,
    "journal_rewards": False,
    "lobby_preset_check_enabled": True,
    "weekly_cap_stop_enabled": False,
    "weekly_cap_check_every_n": 5,
    "cross_midnight_daily_refresh_enabled": True,
    "nightingale_emergency_enabled": True,
}

_DISCONNECT_HINTS = ("失去连接", "断开连接", "返回登录", "网络连接")
_RECONNECT_LABEL = "重新连接"


def detect_disconnect_button(frame: Any, ocr: Any = None) -> tuple[float, float] | None:
    """Detect the centered server-disconnect modal and return its 1920x1080 button point."""
    if frame is None or not hasattr(frame, "shape") or len(getattr(frame, "shape", ())) < 2:
        return None
    img_h, img_w = int(frame.shape[0]), int(frame.shape[1])
    if img_h < 120 or img_w < 200:
        return None
    x0, x1 = round(img_w * 0.20), round(img_w * 0.80)
    y0, y1 = round(img_h * 0.34), round(img_h * 0.66)
    crop = frame[y0:y1, x0:x1]
    engine = ocr or RapidOcrEngine()
    try:
        items = engine.read_text(crop)
    except Exception:
        return None
    if not items:
        return None
    btn_box = None
    has_hint = False
    for item in items:
        conf = float(getattr(item, "confidence", 0.0) or 0.0)
        if conf < 0.5:
            continue
        text = normalize_ui_text(getattr(item, "text", ""))
        if not text:
            continue
        if any(h in text for h in _DISCONNECT_HINTS):
            has_hint = True
        if _RECONNECT_LABEL in text:
            btn_box = item.bbox
    if btn_box is None:
        return None
    cx = float(x0) + float(btn_box.left) + float(btn_box.width) / 2.0
    cy = float(y0) + float(btn_box.top) + float(btn_box.height) / 2.0
    in_center = (0.35 * img_w <= cx <= 0.65 * img_w) and (0.40 * img_h <= cy <= 0.68 * img_h)
    if not (has_hint or in_center):
        return None
    return (cx * 1920.0 / float(img_w), cy * 1080.0 / float(img_h))


def _number(value: Any, default: float, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(minimum, min(maximum, float(value)))


def _budget(value: Any, default: float = 0.0) -> float:
    """Wall-clock budget: 0.0 means unlimited; positive values clamp to 0.5–3600s."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if float(value) <= 0:
        return 0.0
    return max(0.5, min(3600.0, float(value)))


def _budget_text(sec: float) -> str:
    return "预算 不限" if sec <= 0 else f"预算 {int(sec)}s"


def _loop(value: Any, default: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return 0 if value <= 0 else value


def _loop_text(loop: int) -> str:
    return "循环 不限" if loop <= 0 else f"循环 {loop} 局"


def _integer(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


def _difficulty(value: Any) -> str:
    """Normalize the game-side difficulty label; defaults to S0 新手."""
    text = str(value or "").strip()
    aliases = {"s0": "S0", "新手": "S0", "novice": "S0", "normal": "S0",
               "s1": "S1", "hard": "S1", "困难": "S1", "nightmare": "S1", "噩梦": "S1"}
    return aliases.get(text.casefold(), "S0")


@dataclass(frozen=True)
class JournalSettings:
    sec: float = 0.0
    loop: int = 1
    difficulty: str = "S0"
    map: str = "doom_daughter"
    map_difficulty: str = "novice"
    role: str = "messenger"
    run_key: str = "shift"
    loadout_items: tuple[str, ...] = DEFAULT_LOADOUT_ITEMS
    stage: str = "limited"
    live_snap: bool = False
    foreground_wait_sec: float = 20.0
    foreground_wait_poll_sec: float = 0.5
    # D006 可回退开关：
    #   report_error_traceback=True（默认，新行为）：异常/线程死亡把类型+消息+
    #   完整 traceback 同时写进 journal 日志文件与 task_paused message；False 回退旧
    #   行为（只记原因，不附 traceback）。
    #   release_adapters_on_close=True（默认，新行为）：收尾时释放任务持有的
    #   采集/输入/动作适配器引用；False 回退旧行为（引用保留到任务对象回收）。
    report_error_traceback: bool = True
    release_adapters_on_close: bool = True
    disconnect_guard_enabled: bool = True
    disconnect_check_interval_sec: float = 20.0
    disconnect_max_reconnects: int = 3
    # 2026-12-21 起默认开启「活动 → 每日签到」确定性流程；False 回退到不签到（D006）。
    journal_checkin: bool = True
    journal_rewards: bool = False
    # 2026-12-19 b41（D006 可回退）：轮间领取「今日前三场战斗」奖励。
    battle_claim_midrun_enabled: bool = True
    battle_claim_midrun_min_matches: int = 0
    # 2026-12-26 b65（D006 可回退）：跨午夜会话局数计数修复；False 回退旧的
    # rounds_today - _start_rounds 算法。
    cross_midnight_cycle_fix_enabled: bool = True
    # 2026-12-29 b74（D006 可回退）：跨零点重置 3 局领奖计数并重检加页手记每日签到/每日任务。
    cross_midnight_daily_refresh_enabled: bool = True
    # 2026-12-29 b76（D006 可回退）：最后 60s 夜莺 Y 键应急保底提交开关。
    nightingale_emergency_enabled: bool = True
    # 2026-12-28 b68（D006 可回退）：开局前及每局轮间检测/切换地图、难度、职业。
    lobby_preset_check_enabled: bool = True
    # 2026-12-28 b68（D006 可回退）：达到推理之径本周积分上限后自动停止。
    weekly_cap_stop_enabled: bool = False
    # 2026-12-29 b77（提速）：未逼近上限时每 N 局抽检一次周上限（剩余<2000自动每局查；设为1即旧行为）。
    weekly_cap_check_every_n: int = 5

    @classmethod
    def from_config(cls, config: EngineConfig) -> "JournalSettings":
        raw = getattr(config, "journal", None)
        if callable(getattr(raw, "model_dump", None)):
            raw = raw.model_dump()
        if not isinstance(raw, dict):
            raw = {}
        stage = str(raw.get("stage", _DEFAULT_JOURNAL["stage"]))
        if stage not in _STAGES:
            stage = _DEFAULT_JOURNAL["stage"]
        weekly_cap_stop_enabled = bool(raw.get("weekly_cap_stop_enabled", False))
        raw_loop = _loop(raw.get("loop"), _DEFAULT_JOURNAL["loop"])
        effective_loop = 0 if weekly_cap_stop_enabled else raw_loop
        return cls(
            sec=_budget(raw.get("sec", _DEFAULT_JOURNAL["sec"])),
            loop=effective_loop,
            difficulty=_difficulty(raw.get("difficulty", _DEFAULT_JOURNAL["difficulty"])),
            map=normalize_journal_map(raw.get("map", _DEFAULT_JOURNAL["map"])),
            map_difficulty=normalize_map_difficulty(
                raw.get("map_difficulty", _DEFAULT_JOURNAL["map_difficulty"])),
            role=normalize_journal_role(raw.get("role", _DEFAULT_JOURNAL["role"])),
            run_key=normalize_run_key(raw.get("run_key", _DEFAULT_JOURNAL["run_key"])),
            loadout_items=tuple(normalize_loadout_items(
                raw.get("loadout_items", _DEFAULT_JOURNAL["loadout_items"]))),
            stage=stage,
            live_snap=bool(raw.get("live_snap", _DEFAULT_JOURNAL["live_snap"])),
            foreground_wait_sec=_number(
                raw.get("foreground_wait_sec"),
                _DEFAULT_JOURNAL["foreground_wait_sec"], 0.0, 120.0),
            foreground_wait_poll_sec=_number(
                raw.get("foreground_wait_poll_sec"),
                _DEFAULT_JOURNAL["foreground_wait_poll_sec"], 0.05, 2.0),
            report_error_traceback=bool(raw.get("error_traceback", True)),
            release_adapters_on_close=bool(raw.get("release_adapters_on_close", True)),
            disconnect_guard_enabled=bool(raw.get("disconnect_guard_enabled", True)),
            disconnect_check_interval_sec=_number(
                raw.get("disconnect_check_interval_sec"),
                _DEFAULT_JOURNAL["disconnect_check_interval_sec"], 1.0, 120.0),
            disconnect_max_reconnects=_integer(
                raw.get("disconnect_max_reconnects"),
                _DEFAULT_JOURNAL["disconnect_max_reconnects"], 0, 10),
            journal_checkin=bool(raw.get("journal_checkin", True)),
            journal_rewards=bool(raw.get("journal_rewards", False)),
            battle_claim_midrun_enabled=bool(raw.get("battle_claim_midrun_enabled", True)),
            battle_claim_midrun_min_matches=_integer(
                raw.get("battle_claim_midrun_min_matches"), 0, 0, 30),
            cross_midnight_cycle_fix_enabled=bool(
                raw.get("cross_midnight_cycle_fix_enabled", True)),
            cross_midnight_daily_refresh_enabled=bool(
                raw.get("cross_midnight_daily_refresh_enabled", True)),
            nightingale_emergency_enabled=bool(
                raw.get("nightingale_emergency_enabled", True)),
            lobby_preset_check_enabled=bool(
                raw.get("lobby_preset_check_enabled", True)),
            weekly_cap_stop_enabled=weekly_cap_stop_enabled,
            weekly_cap_check_every_n=_integer(
                raw.get("weekly_cap_check_every_n"), 5, 1, 20),
        )


# --------------------------------------------------------------------------
# isolated vendored imports
# --------------------------------------------------------------------------
_VENDOR_PREFIX = "idv_auto"
_VENDOR_TOPS = frozenset({"config", "core", "tasks", "tools"})
_ORIGINAL_IMPORT: Callable[..., Any] | None = None
_ACTIVE_LOADER: "IdvAutoLoader | None" = None


def _resolve_relative(package: str, name: str, level: int) -> str:
    parts = package.split(".") if package else []
    if level > 1:
        parts = parts[: -(level - 1)]
    base = ".".join(parts)
    if name:
        return f"{base}.{name}" if base else name
    return base


def _idv_import(name: str, globals: Any = None, locals: Any = None,
               fromlist: tuple[str, ...] = (), level: int = 0):
    """Process-wide import hook; only rewrites calls made from idv_auto modules."""
    loader = _ACTIVE_LOADER
    if loader is None:
        return _ORIGINAL_IMPORT(name, globals, locals, fromlist, level)  # type: ignore[misc]
    return loader.handle_import(name, globals, locals, fromlist, level)


class IdvAutoLoader:
    """Load the vendored IDV-auto tree without clobbering engine module names."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._modules: dict[str, types.ModuleType] = {}
        self._lock = threading.RLock()

    # ---- import hook plumbing ----
    def install(self) -> None:
        global _ORIGINAL_IMPORT, _ACTIVE_LOADER
        with self._lock:
            if _ORIGINAL_IMPORT is None:
                _ORIGINAL_IMPORT = builtins.__import__
            _ACTIVE_LOADER = self
            if builtins.__import__ is not _idv_import:
                builtins.__import__ = _idv_import

    def handle_import(self, name: str, globals: Any, locals: Any,
                      fromlist: tuple[str, ...], level: int):
        if level:
            package = str((globals or {}).get("__package__") or "")
            if not (package == _VENDOR_PREFIX or package.startswith(_VENDOR_PREFIX + ".")):
                return _ORIGINAL_IMPORT(name, globals, locals, fromlist, level)  # type: ignore[misc]
            target = _resolve_relative(package, name, level)
            return self._import_qualified(target, fromlist)
        package = str((globals or {}).get("__package__") or "")
        if package == _VENDOR_PREFIX or package.startswith(_VENDOR_PREFIX + "."):
            if name.split(".")[0] in _VENDOR_TOPS:
                return self._import_qualified(f"{_VENDOR_PREFIX}.{name}", fromlist)
        if name.startswith(_VENDOR_PREFIX + "."):
            return self._import_qualified(name, fromlist)
        return _ORIGINAL_IMPORT(name, globals, locals, fromlist, level)  # type: ignore[misc]

    def _import_qualified(self, name: str, fromlist: tuple[str, ...]):
        module = self.load(name)
        if fromlist:
            for item in fromlist:
                if item == "*":
                    continue
                submodule = f"{name}.{item}"
                if self._locate(submodule):
                    setattr(module, item, self.load(submodule))
            return module
        # ``import core.state`` binds the top package, like real Python.
        if name.count(".") > 1:
            return self.load(".".join(name.split(".")[:2]))
        return module

    def _locate(self, name: str) -> tuple[Path, bool] | None:
        if not name.startswith(_VENDOR_PREFIX):
            return None
        parts = name.split(".")[1:]
        if not parts:
            return self.root, True
        directory = self.root.joinpath(*parts)
        if directory.is_dir():
            init = directory / "__init__.py"
            return (directory, True) if init.is_file() else None
        candidate = self.root.joinpath(*parts).with_suffix(".py")
        if candidate.is_file():
            return candidate, False
        return None

    def load(self, name: str) -> types.ModuleType:
        with self._lock:
            cached = sys.modules.get(name)
            if isinstance(cached, types.ModuleType) and getattr(cached, "__loader__", None) is self:
                return cached
            located = self._locate(name)
            if located is None:
                raise ModuleNotFoundError(f"no vendored module named {name!r}")
            path, is_package = located
            module = types.ModuleType(name)
            module.__loader__ = self
            module.__file__ = str(path / "__init__.py" if is_package else path)
            module.__package__ = name if is_package else name.rpartition(".")[0]
            spec = importlib.machinery.ModuleSpec(
                name, self, origin=module.__file__, is_package=is_package)
            module.__spec__ = spec
            if is_package:
                module.__path__ = [str(path)]
            sys.modules[name] = module
            self._modules[name] = module
            try:
                source = (path / "__init__.py" if is_package else path).read_text(encoding="utf-8-sig")
                exec(compile(source, module.__file__, "exec"), module.__dict__)
            except BaseException:
                sys.modules.pop(name, None)
                self._modules.pop(name, None)
                raise
            return module


@dataclass
class IdvAutoModules:
    loader: IdvAutoLoader
    config: types.ModuleType
    state: types.ModuleType
    motion: types.ModuleType
    guard: types.ModuleType
    interact: types.ModuleType
    states: types.ModuleType


def load_idv_auto(root: Path | None = None) -> IdvAutoModules:
    """Import the vendored payload once per process under ``idv_auto.*``."""
    path = Path(root) if root is not None else resource_root() / "idv-auto"
    if not path.is_dir():
        raise JournalResourcesMissing(path)
    global _ACTIVE_LOADER
    if _ACTIVE_LOADER is None:
        loader = IdvAutoLoader(path)
        loader.install()
    else:
        if _ACTIVE_LOADER.root != path:
            raise RuntimeError("only one vendored idv-auto root may be loaded per process")
        loader = _ACTIVE_LOADER
    return IdvAutoModules(
        loader=loader,
        config=loader.load("idv_auto.config"),
        state=loader.load("idv_auto.core.state"),
        motion=loader.load("idv_auto.core.motion"),
        guard=loader.load("idv_auto.core.guard"),
        interact=loader.load("idv_auto.core.interact"),
        states=loader.load("idv_auto.tasks.states"),
    )


class JournalResourcesMissing(FileNotFoundError):
    """The vendored idv-auto payload is absent from a checkout/frozen bundle."""


# --------------------------------------------------------------------------
# stdout purity
# --------------------------------------------------------------------------
class _ThreadSplitStream:
    """Route non-main-thread writes to stderr; the protocol thread keeps stdout."""

    def __init__(self, primary, secondary: Callable[[], Any]) -> None:
        self.primary = primary
        self._secondary = secondary

    def write(self, text: str) -> int:
        target = self.primary if threading.current_thread() is threading.main_thread() else self._secondary()
        return target.write(text)

    def flush(self) -> None:
        for stream in (self.primary, self._secondary()):
            with contextlib.suppress(Exception):
                stream.flush()

    def writelines(self, lines) -> None:
        for line in lines:
            self.write(line)

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return getattr(self.primary, "encoding", "utf-8")

    @property
    def errors(self) -> str:
        return getattr(self.primary, "errors", "strict")

    def fileno(self) -> int:
        return self.primary.fileno()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.primary, name)


class ProtocolStdoutGuard:
    """Context manager used for the whole FSM lifetime."""

    def __init__(self) -> None:
        self._previous = None
        self._stream = None

    def __enter__(self) -> "ProtocolStdoutGuard":
        self._previous = sys.stdout
        self._stream = _ThreadSplitStream(self._previous, lambda: sys.stderr)
        sys.stdout = self._stream
        return self

    def __exit__(self, *_exc) -> None:
        if sys.stdout is self._stream and self._previous is not None:
            sys.stdout = self._previous


# --------------------------------------------------------------------------
# runtime
# --------------------------------------------------------------------------
_STAGE_TO_PROGRESS = {
    "Prepare": "prepare",
    "LobbyWait": "waiting_lobby",
    "EnterGate": "entering",
    "EntryNode": "entering",
    "Explore": "playing",
    "FollowLine": "playing",
    "Loot": "playing",
    "Combat": "playing",
    "Extract": "evacuating",
    "MapNav": "evacuating",
    "Evacuate": "evacuating",
    "Submit": "submitting",
    "Settle": "settling",
}


def _progress_stage(fsm_state: str) -> str:
    return _STAGE_TO_PROGRESS.get(str(fsm_state), "playing")


def _wait_for_foreground(
    ensure_foreground: Callable[[], Any],
    *,
    wait_sec: float,
    poll_sec: float,
    cancelled: Callable[[], bool],
    stopped: Callable[[], bool],
    clock: Callable[[], float],
    sleep: Callable[[float], Any],
) -> bool:
    """Poll ``ensure_foreground`` until it succeeds, the wait expires, or stop.

    The FSM thread is synchronous, so cancellation is checked on a short slice
    (50 ms) while the actual focus retry stays on the configured 0.5 s cadence.
    Returns True only when the foreground was recovered.
    """
    if wait_sec <= 0:
        return False
    poll = max(0.01, float(poll_sec))
    deadline = clock() + float(wait_sec)
    next_attempt = clock() + poll
    while True:
        if cancelled() or stopped():
            return False
        now = clock()
        if now >= deadline:
            return False
        sleep_for = min(0.05, max(0.0, deadline - now), max(0.0, next_attempt - now))
        sleep(max(0.0, sleep_for))
        if cancelled() or stopped():
            return False
        now = clock()
        if now >= deadline:
            return False
        if now < next_attempt:
            continue
        try:
            ensure_foreground()
            return True
        except ForegroundLostError:
            next_attempt = clock() + poll


# Empty states for the five run-progress fields; also the tolerant defaults when
# the vendored route controller is absent or a read fails.
_PROGRESS_METRICS: dict[str, Any] = {
    "bag_value": 0,
    "purple_confirmed": 0,
    "purple_max": 2,
    "muse_done": False,
    "evac_remain_sec": None,
}


def _gated_sendinput(controller: Any, hwnd: int) -> WindowsSendInput:
    """Build the journal SendInput backend and attach the controller's gate.

    This backend replaces ``controller.backend`` after ``InputController`` was
    constructed, so it must carry the lifecycle gate explicitly; otherwise its
    raw entry points bypass the stop gate.
    """
    backend = WindowsSendInput(hwnd)
    gate = getattr(controller, "gate", None)
    attach_gate = getattr(backend, "attach_gate", None)
    if gate is not None and callable(attach_gate):
        attach_gate(gate)
    return backend


class IdvAutoJournalRuntime:
    """Owns the vendored Context/StateMachine and its adapters."""

    def __init__(self, ctx: AutomationContext, settings: JournalSettings, *,
                 clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], Any] | None = None) -> None:
        self.engine_ctx = ctx
        self.settings = settings
        self._stop = threading.Event()
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._fsm_started_at: float | None = None
        self._finish_reason: str | None = None
        self._error: BaseException | None = None
        self._error_traceback: str | None = None
        self._error_summary: str | None = None
        self._lock = threading.Lock()
        self._snapshot: dict[str, Any] = {
            "stage": "prepare", "fsm_state": "Prepare", "completed_cycles": 0,
            "difficulty": settings.difficulty, "loop": settings.loop,
            "sec_budget": int(settings.sec), "live_snap": settings.live_snap,
            "blocked_actions": 0, **_PROGRESS_METRICS,
        }
        self.modules: IdvAutoModules | None = None
        self._route_module: types.ModuleType | None = None
        self._route_load_failed = False
        self.journal_ctx = None
        self.state_machine = None
        self.capture = None
        self.input = None
        self.motion = None
        self.quota = None
        self._sampler = None
        self._ocr_probe: Any = None
        self._previous_backend = None
        self._start_rounds = 0
        self._recorded_rounds = 0
        self._session_rounds = 0
        self._recorded_session_rounds = 0
        self._last_quota_day: str | None = None
        self._last_rounds_today = 0
        self._last_ctx_rounds = 0
        self._round_started_at: str | None = None
        self._round_started_mono: float | None = None
        self._round_peaks: dict[str, Any] | None = None
        self._last_tick = 0.0
        self._ticks = 0
        self._snap_at = 0.0
        self._live_snap_count = 0
        self._disconnect_checked_at = 0.0
        self._disconnect_point: tuple[float, float] | None = None
        self._disconnect_detector = detect_disconnect_button
        self._runtime_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "IdentityV-Assistant" / "journal"

    # ---- lifecycle ----
    def prepare(self) -> None:
        modules = load_idv_auto(resource_root() / "idv-auto")
        self.modules = modules
        config = modules.config
        self._configure(config)
        window = self.engine_ctx.window.find_window()
        if window is None:
            raise JournalWindowLost("configured game window was not found")
        previous = self.engine_ctx.input.backend
        if not isinstance(previous, WindowsSendInput):
            self.engine_ctx.input.backend = _gated_sendinput(self.engine_ctx.input, window.hwnd)
        self._previous_backend = previous

        self.capture = CaptureAdapter(self.engine_ctx.capture, self.engine_ctx.window,
                                      should_stop=self._should_stop)
        self.input = InputAdapter(self.engine_ctx.input, self.engine_ctx.window,
                                  should_stop=self._should_stop,
                                  guard=dict(config.PC_FOREGROUND_GUARD),
                                  log=None)
        self.motion = modules.motion.KeyMotion.from_config(
            self.input, config.PC_MOTION, touch_cfg=config.PC_TOUCH, log=self._say)
        self.quota = modules.guard.Quota(
            daily_max=10**9,
            stage=self.settings.stage,
            rest_min=float("inf"),
            log_path=str(self._runtime_dir / "logs" / "rounds.jsonl"))
        self._start_rounds = self.quota.rounds_today
        self._recorded_rounds = self.quota.rounds_today
        self._session_rounds = 0
        self._recorded_session_rounds = 0
        self._last_quota_day = getattr(self.quota, "day", None)
        self._last_rounds_today = int(getattr(self.quota, "rounds_today", 0) or 0)

        log_path = self._runtime_dir / "logs" / f"journal_{time.strftime('%Y%m%d_%H%M%S')}.log"
        ctx = modules.state.Context(
            self.capture, self.input,
            cfg=dict(guide_debounce=getattr(config, "GUIDE_DEBOUNCE", {})),
            log_path=str(log_path), quota=self.quota, motion=self.motion, strict=False)
        ctx.entry_start_waypoint = 0
        ctx.entry_node_kick_needed = True
        self._last_ctx_rounds = int(getattr(ctx, "rounds", 0) or 0)
        self.journal_ctx = ctx

        try:
            sampler = modules.interact.BadgeSampler(
                poll=float(config.INTERACT["chest_poll"]),
                stale=float(config.INTERACT["chest_stale"]), log=ctx.log)
            ctx.badge_sampler = sampler
            sampler.start()
            self._sampler = sampler
        except Exception as error:      # templates missing must not kill navigation
            ctx.log(f"[journal] 徽章采样不可用：{type(error).__name__}: {error}")
        try:
            chest_cd, pickup_cd = modules.interact.resolve_interact_cds(config.INTERACT)
            ctx.interact_policy = modules.interact.InteractPolicy(
                door_cd=config.INTERACT["door_cd"], chest_cd=chest_cd,
                chest_stale=config.INTERACT["chest_stale"],
                pickup_poll=config.INTERACT["pickup_poll"],
                pickup_enabled=config.INTERACT.get("pickup_enabled", False),
                pickup_cd=pickup_cd,
                pickup_give_up=config.INTERACT.get("pickup_give_up", 6),
                log=ctx.log)
        except Exception as error:
            ctx.log(f"[journal] 交互策略不可用：{type(error).__name__}: {error}")

        sm = modules.state.StateMachine(ctx, "Prepare")
        for cls in modules.states.ALL:
            sm.register(cls())
        self.state_machine = sm
        ctx.log("=== journal 引擎内启动 ===")
        ctx.log(f"采集: 引擎 CaptureManager（1920x1080 守卫） 输入: {self.input.name}")
        ctx.log(f"灰度阶段: {self.quota.stage} —— {self.quota.stage_desc()}")
        ctx.log(f"难度: {self.settings.difficulty} ｜ {_budget_text(self.settings.sec)} ｜ {_loop_text(self.settings.loop)}")
        ctx.log(f"地图 {self.settings.map} ｜ 难度 {self.settings.map_difficulty} ｜ "
                f"职业 {self.settings.role} ｜ 奔跑键 {self.settings.run_key}")
        ctx.log(f"转向通道预热: {self.motion.warm_up_touch()}")
        self._probe_ocr_provider(ctx)
        self._publish()

    def _configure(self, config: types.ModuleType) -> None:
        """Mirror the known-good flags from IDV-auto work/local_normal_route.py."""
        log_dir = self._runtime_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        config.LOG_DIR = str(log_dir)
        config.SHOT_DIR = str(self._runtime_dir / "shots")
        config.TEMPLATE_DIR = str(resource_root() / "idv-auto" / "templates")
        config.PC_INPUT_BACKGROUND = False
        config.PC_FOREGROUND_GUARD.update(enabled=True, attempts=4, wait_sec=0.35, restore_window=True)
        route = dict(getattr(config, "GLOBAL_ROUTE", {}) or {})
        route.update(
            enabled=True, room_loop_enabled=True, simple_route_enabled=False,
            purple_patrol_route_enabled=True, room_loop_anchor_timeout_sec=75.0,
            room_loop_q_timeout_sec=60.0, room_loop_max_target_retries=2,
            stuck_replan_sec=4.5, stuck_replan_max=3,
            live_snap_enabled=bool(self.settings.live_snap),
            live_snap_dir=str(self._runtime_dir / "live_snaps"),
            live_snap_interval_sec=10.0, live_snap_max_files=120,
            nightingale_emergency_enabled=bool(getattr(self.settings, "nightingale_emergency_enabled", True)),
        )
        config.GLOBAL_ROUTE.clear()
        config.GLOBAL_ROUTE.update(route)
        config.FIGHT["on"] = True
        config.SNIFF["enabled"] = False
        config.ENTRY_NODE["enabled"] = True
        config.LOADOUT["enabled"] = True
        run_cfg = getattr(config, "RUN_ON_ENTRY", None)
        if isinstance(run_cfg, dict):
            run_cfg["key"] = self.settings.run_key
            run_cfg["method"] = ("right_click" if self.settings.run_key == "mouse_right"
                                 else self.settings.run_key)
        if (isinstance(getattr(config, "IDV_KEYS", None), dict)
                and not self.settings.run_key.startswith("mouse_")):
            config.IDV_KEYS["run"] = self.settings.run_key
        # Keep every evidence directory inside the runtime folder, never the package.
        for name in dir(config):
            value = getattr(config, name, None)
            if isinstance(value, dict) and isinstance(value.get("evid_dir"), str):
                text = value["evid_dir"]
                if not os.path.isabs(text):
                    value["evid_dir"] = str(self._runtime_dir / text)

    # ---- thread-side ----
    def tick(self) -> None:
        if self._stop.is_set():
            raise JournalAborted("journal task stopped")
        started = time.monotonic()
        self.journal_ctx.grab()
        self.ensure_foreground()
        self._save_live_snap()
        if self._fsm_started_at is None:
            # First FSM state entry; the startup foreground window is measured
            # from here so a slow first action cannot shorten later retries.
            self._fsm_started_at = self._clock()
        self.state_machine.run_once()
        self._track_round()
        self._ticks += 1
        if self._check_disconnect_modal():
            return
        self._publish()
        remaining = float(getattr(self.modules.config, "LOOP_TICK", 0.04)) - (time.monotonic() - started)
        if remaining > 0:
            time.sleep(remaining)

    @property
    def disconnect_point(self) -> tuple[float, float] | None:
        return self._disconnect_point

    def _check_disconnect_modal(self) -> bool:
        if not self.settings.disconnect_guard_enabled:
            return False
        now = self._clock()
        if now - self._disconnect_checked_at < self.settings.disconnect_check_interval_sec:
            return False
        self._disconnect_checked_at = now
        frame = getattr(self.journal_ctx, "frame", None) if self.journal_ctx else None
        if frame is None:
            return False
        pt = self._disconnect_detector(frame)
        if pt is None:
            return False
        self._disconnect_point = pt
        self._say("[journal][WARNING] 检测到服务器断线弹窗（重新连接），停止当前 FSM 并触发自动重连")
        self.release()
        self.mark_finished("disconnected")
        return True

    def ensure_foreground(self) -> None:
        """Check/restore the game foreground through the hardened adapter."""
        if self.input is None:
            return
        self.input.ensure_foreground(log=self._say)

    @property
    def fsm_started_at(self) -> float | None:
        return self._fsm_started_at

    # ---- per-round ledger ----
    def _sync_session_rounds(self) -> int:
        """Return completed rounds for this runtime session, surviving midnight rollover.

        ``quota.rounds_today`` resets to 0 when ``quota.day`` advances past
        midnight; subtracting ``_start_rounds`` then pins ``completed_cycles``
        at 0 and blocks ``_write_history_row()`` for every later round.
        """
        quota = self.quota
        if not bool(getattr(self.settings, "cross_midnight_cycle_fix_enabled", True)):
            return max(0, (int(getattr(quota, "rounds_today", 0) or 0) if quota else 0) - self._start_rounds)
        ctx = self.journal_ctx
        ctx_rounds = int(getattr(ctx, "rounds", 0) or 0) if ctx is not None else 0
        ctx_delta = max(0, ctx_rounds - self._last_ctx_rounds)
        if ctx_rounds > self._last_ctx_rounds:
            self._last_ctx_rounds = ctx_rounds

        quota_delta = 0
        if quota is not None:
            day = getattr(quota, "day", None)
            rounds_today = int(getattr(quota, "rounds_today", 0) or 0)
            if self._last_quota_day is not None and day != self._last_quota_day:
                self._last_quota_day = day
                # Only fall back to rounds_today on rollover when ctx.rounds did
                # not track this round and a round was actually in flight.
                quota_delta = (
                    max(0, rounds_today)
                    if (ctx_delta == 0 and self._round_started_at is not None)
                    else 0
                )
                self._last_rounds_today = rounds_today
            else:
                quota_delta = max(0, rounds_today - self._last_rounds_today)
                if rounds_today >= self._last_rounds_today:
                    self._last_rounds_today = rounds_today

        self._session_rounds += ctx_delta if ctx_delta > 0 else quota_delta
        return self._session_rounds

    def _track_round(self) -> None:
        """Capture one history row per round; never raises into the FSM thread.

        The vendored FSM only knows the round outcome/value (``ctx._round_result``);
        the five live metrics exist only while the round is active, so peaks are
        sampled every tick and frozen when ``quota.rounds_today`` advances.
        """
        try:
            quota = self.quota
            if quota is None or self.journal_ctx is None:
                return
            if quota.round_active:
                if self._round_started_at is None:
                    active = getattr(quota, "_active_round", None) or {}
                    self._round_started_at = str(active.get("t") or datetime.now().isoformat(timespec="seconds"))
                    self._round_started_mono = time.monotonic()
                    self._round_peaks = {"bag_value": 0, "purple_confirmed": 0,
                                         "purple_max": 2, "muse_done": False}
                self._sample_peaks()
                return
            if self._round_started_at is None:
                return
            completed = self._sync_session_rounds()
            if bool(getattr(self.settings, "cross_midnight_cycle_fix_enabled", True)):
                should_record = completed > self._recorded_session_rounds
            else:
                should_record = quota.rounds_today > self._recorded_rounds
            if should_record:
                self._sample_peaks()
                self._write_history_row()
            self._round_started_at = None
            self._round_started_mono = None
            self._round_peaks = None
        except Exception as error:      # the ledger must never stop a run
            with contextlib.suppress(Exception):
                self._say(f"[journal] 跑局记录失败：{type(error).__name__}: {error}")

    def _sample_peaks(self) -> None:
        peaks = self._round_peaks
        if peaks is None:
            return
        metrics = self._progress_metrics()
        with contextlib.suppress(Exception):
            peaks["bag_value"] = max(int(peaks["bag_value"]), int(metrics.get("bag_value") or 0))
        with contextlib.suppress(Exception):
            peaks["purple_confirmed"] = max(int(peaks["purple_confirmed"]),
                                           int(metrics.get("purple_confirmed") or 0))
        with contextlib.suppress(Exception):
            peaks["purple_max"] = max(1, int(metrics.get("purple_max") or peaks["purple_max"]))
        with contextlib.suppress(Exception):
            peaks["muse_done"] = bool(peaks["muse_done"] or metrics.get("muse_done"))

    def _write_history_row(self) -> None:
        ctx = self.journal_ctx
        result = dict(getattr(ctx, "_round_result", None) or {})
        peaks = dict(self._round_peaks or {})
        raw = str(result.get("outcome") or "").strip().lower()
        if raw in ("success", "win", "成功"):
            outcome = "success"
        elif raw in ("fail", "failure", "失败"):
            outcome = "fail"
        else:
            outcome = "unknown"
        value = result.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            value = peaks.get("bag_value") or 0
        duration = None
        if self._round_started_at:
            try:
                started = datetime.fromisoformat(self._round_started_at)
                duration = max(0, int((datetime.now() - started).total_seconds()))
            except ValueError:
                duration = None
        if duration is None and self._round_started_mono is not None:
            duration = max(0, int(round(time.monotonic() - self._round_started_mono)))
        row = {
            "started_at": self._round_started_at,
            "ended_at": datetime.now().isoformat(timespec="seconds"),
            "duration_sec": duration,
            "outcome": outcome,
            "value": max(0, int(value)),
            "bag_peak": max(0, int(peaks.get("bag_value") or 0)),
            "purple_confirmed": max(0, int(peaks.get("purple_confirmed") or 0)),
            "purple_max": max(1, int(peaks.get("purple_max") or 2)),
            "muse_done": bool(peaks.get("muse_done")),
            "difficulty": str(self.settings.difficulty),
            "settle_keys": list(result.get("settle_keys") or []),
        }
        path = self._runtime_dir / "journal_history.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows: list[dict[str, Any]] = []
        if path.is_file():
            with contextlib.suppress(Exception):
                rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                        if line.strip()]
        rows.append(row)
        rows = rows[-500:]
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in rows),
                             encoding="utf-8")
        os.replace(temporary, path)
        self._recorded_rounds = self.quota.rounds_today if self.quota else self._recorded_rounds
        self._recorded_session_rounds = self._session_rounds
        self._say(f"[journal] 跑局记录 +1：{row['outcome']} · {row['duration_sec']}s · "
                  f"价值 {row['value']} · 紫箱 {row['purple_confirmed']}/{row['purple_max']}")

    def _save_live_snap(self) -> None:
        if not self.settings.live_snap:
            return
        now = time.monotonic()
        if self._snap_at and now - self._snap_at < 10.0:
            return
        if self._live_snap_count >= 120:
            return
        frame = getattr(self.journal_ctx, "frame", None)
        if frame is None or getattr(frame, "ndim", 0) < 2:
            return
        try:
            import cv2
            directory = self._runtime_dir / "live_snaps"
            directory.mkdir(parents=True, exist_ok=True)
            ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if not ok:
                return
            path = directory / "latest.jpg"
            path.write_bytes(buffer.tobytes())
            self._live_snap_count += 1
            self._snap_at = now
        except Exception:
            pass

    # ---- progress metrics ----
    def _route_controller(self) -> Any:
        """The vendored ``core.global_route`` singleton that ``tasks.states`` drives.

        ``Context`` has no navigator/route attribute in ``core/state.py``; every
        state reaches the :class:`GlobalRouteController` through
        ``core.global_route.controller()`` (module-level ``_CONTROLLER``).  We
        only read that existing singleton, so a not-yet-created controller or a
        failed import yields empty metrics instead of forcing construction.
        """
        if self._route_module is None:
            if self._route_load_failed:
                return None
            modules = self.modules
            if modules is None:
                return None
            try:
                self._route_module = modules.loader.load("idv_auto.core.global_route")
            except Exception:       # metrics must never break the tick loop
                self._route_load_failed = True
                return None
        return getattr(self._route_module, "_CONTROLLER", None)

    def _progress_metrics(self) -> dict[str, Any]:
        """Tolerant snapshot of the five run-progress fields (never raises)."""
        metrics = dict(_PROGRESS_METRICS)
        try:
            ctrl = self._route_controller()
        except Exception:
            return metrics
        if ctrl is None:
            return metrics
        for key, attr, default in (
                ("bag_value", "_bag_peak", 0),
                ("purple_confirmed", "_purple_looted", 0),
                ("purple_max", "purple_chest_max", 2)):
            try:
                metrics[key] = max(0, int(getattr(ctrl, attr, default) or default))
            except Exception:
                metrics[key] = default
        try:
            metrics["muse_done"] = bool(getattr(ctrl, "_muse_done", False))
        except Exception:
            metrics["muse_done"] = False
        try:
            deadline = getattr(ctrl, "_raid_deadline_at", None)
            if deadline is not None:
                # The countdown anchor is stored against ``controller.clock``
                # (time.time by default, injectable in tests), not monotonic.
                clock = getattr(ctrl, "clock", time.time)
                now = clock() if callable(clock) else clock
                metrics["evac_remain_sec"] = max(
                    0.0, round(float(deadline) - float(now), 1))
        except Exception:
            metrics["evac_remain_sec"] = None
        return metrics

    def _publish(self) -> None:
        ctx = self.journal_ctx
        state = self.state_machine.current if self.state_machine else "Prepare"
        # A fresh run must not inherit a previous run's controller leftovers;
        # Prepare.enter() resets them on the first FSM tick (tasks/states.py L996).
        metrics = self._progress_metrics() if self._ticks else dict(_PROGRESS_METRICS)
        with self._lock:
            self._snapshot.update({
                "stage": _progress_stage(state),
                "fsm_state": state,
                "completed_cycles": self._sync_session_rounds(),
                "blocked_actions": int(getattr(ctx, "blocked", 0) or 0) if ctx else 0,
                "intent_count": len(getattr(ctx, "intents", []) or []) if ctx else 0,
                **metrics,
            })

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._snapshot)

    def mark_finished(self, reason: str, error: BaseException | None = None,
                      *, traceback_text: str | None = None,
                      summary: str | None = None) -> None:
        with self._lock:
            if self._finish_reason is None:
                self._finish_reason = reason
            if error is not None:
                self._error = error
            if traceback_text is not None:
                self._error_traceback = traceback_text
            if summary is not None:
                self._error_summary = summary

    @property
    def finished(self) -> bool:
        return self._finish_reason is not None

    @property
    def finish_reason(self) -> str | None:
        return self._finish_reason

    @property
    def error(self) -> BaseException | None:
        return self._error

    @property
    def error_traceback(self) -> str | None:
        return self._error_traceback

    @property
    def error_summary(self) -> str | None:
        return self._error_summary

    def _record_error(self, reason: str, error: BaseException | None,
                       *, where: str) -> None:
        """Record an FSM-side failure and write it to the journal file.

        The exception object alone is useless in the next run's log: it is stored
        without its traceback, and a later silent thread exit would lose it
        entirely.  Here we persist type + message + full traceback (when the
        D006 switch is on) through ``ctx.log`` so the journal file itself shows
        the real cause.  Every logging step is guarded so a failure inside the
        error handler cannot kill the FSM thread a second time.
        """
        summary = (f"{type(error).__name__}: {error}" if error is not None
                   else "unknown error")
        traceback_text: str | None = None
        if error is not None and self.settings.report_error_traceback:
            with contextlib.suppress(Exception):
                traceback_text = traceback.format_exc()
        self.mark_finished(reason, error, traceback_text=traceback_text, summary=summary)
        lines = [
            f"[journal][错误] 结束原因={reason} 位置={where}",
            f"[journal][错误] 类型: {type(error).__name__ if error is not None else 'N/A'}",
            f"[journal][错误] 消息: {error if error is not None else 'N/A'}",
        ]
        if traceback_text:
            lines.append("[journal][错误] 堆栈:")
            lines.extend(traceback_text.rstrip().splitlines())
        for line in lines:
            with contextlib.suppress(Exception):
                self._say(line)

    def _probe_ocr_provider(self, ctx: Any) -> None:
        """Prime the shared OCR engine and record the *actual* provider in the file.

        The vendored ``hud.get_ocr`` already logs ``[ocr] 构建 ... 实际 provider ...``
        when given a logger; the journal run previously never passed one at startup,
        so the file had no evidence whether DML/CUDA/CPU was active.  Building once
        here also warms the cached instance that the FSM states reuse.
        """
        try:
            hud = self.modules.loader.load("idv_auto.core.hud") if self.modules else None
            if hud is None:
                return
            ocr = hud.get_ocr(hud.OCR_FULLSCREEN, log=ctx.log)
            self._ocr_probe = ocr
            providers = hud.ocr_providers(ocr)
            with contextlib.suppress(Exception):
                ctx.log(f"[journal] OCR 后端自检：实际 provider {providers or '读不到'}")
        except Exception as error:      # probe must never abort the run
            with contextlib.suppress(Exception):
                ctx.log(f"[journal] OCR 后端自检不可用：{type(error).__name__}: {error}")

    def request_stop(self) -> None:
        self._stop.set()

    def _should_stop(self) -> bool:
        return self._stop.is_set()

    def release(self) -> None:
        for label, action in (
                ("motion", lambda: self.motion.stop() if self.motion else None),
                ("input", lambda: self.input.release_all() if self.input else None),
                ("controller", self.engine_ctx.input.release_all)):
            try:
                action()
            except Exception as error:      # cleanup must never mask the stop reason
                self._say(f"[journal][退出] {label} 释放失败：{type(error).__name__}: {error}")

    def close(self) -> None:
        self.request_stop()
        self.release()
        if self._sampler is not None:
            with contextlib.suppress(Exception):
                self._sampler.stop()
            # Bounded join: the badge sampler is a daemon thread polling every 20 ms;
            # give it a short bound to exit instead of leaving a live background loop.
            if hasattr(self._sampler, "is_alive") and self._sampler.is_alive():
                with contextlib.suppress(Exception):
                    self._sampler.join(2.0)
            self._sampler = None
        if self.motion is not None:
            with contextlib.suppress(Exception):
                self.motion.close()
        if self.input is not None:
            with contextlib.suppress(Exception):
                self.input.close()
        if self.settings.release_adapters_on_close:
            # Drop task-held adapter references so the per-run OCR/frame/input
            # objects can be collected.  The engine-owned capture session stays
            # open for the process lifetime (that is normal and shared).
            self.capture = None
            self.input = None
            self.motion = None
            self._ocr_probe = None
        if self._previous_backend is not None:
            with contextlib.suppress(Exception):
                self.engine_ctx.input.backend = self._previous_backend
        self._say("[journal] 收工")

    def _say(self, message: str) -> None:
        ctx = self.journal_ctx
        if ctx is not None:
            with contextlib.redirect_stdout(sys.stderr):
                ctx.log(message)
        else:
            print(message, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# task
# --------------------------------------------------------------------------
class JournalTask(AutomationTask):
    """Engine task id ``journal`` -- IDV-auto 加页手记 PVE automation."""

    task_id = "journal"

    def __init__(self, runtime_factory: Callable[[AutomationContext, JournalSettings], Any] | None = None,
                 *, clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], Any] | None = None,
                 reconnect_handler: Callable[[AutomationContext, TaskControl, tuple[float, float] | None], Any] | None = None,
                 daily_runner_factory: Callable[[AutomationContext, TaskControl, float], Any] | None = None,
                 preset_runner_factory: Callable[[AutomationContext, TaskControl, JournalSettings, float], Any] | None = None,
                 weekly_cap_checker_factory: Callable[[AutomationContext, TaskControl, float], Any] | None = None) -> None:
        self._runtime_factory = runtime_factory or IdvAutoJournalRuntime
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._reconnect_handler = reconnect_handler
        self._daily_runner_factory = daily_runner_factory or (
            lambda c, ctrl, dl: JournalDailyRoutine(c, ctrl, dl)
        )
        self._preset_runner_factory = preset_runner_factory
        self._weekly_cap_checker_factory = weekly_cap_checker_factory
        self.runtime = None
        self.stage = "prepare"
        self.cycles = 0
        self._base_cycles = 0
        # ★ 2026-12-19 b41：轮间领取「今日前三场战斗」奖励的记账（D006 可回退）。
        #   `_claim_attempts` 达到 2 后不再尝试（领到即置 99）。
        self._claim_attempts = 0
        self._last_claim_cycles = 0
        self._last_recorded_match_cycles = 0
        self._cycles_since_rollover_offset = 0
        self._shared_matches_base = 0
        self._active_date = date.today().isoformat()
        self._pending_daily_refresh = False
        self._sell_runner: ChapterSellRunner | None = None
        self._last_sell_cycles = 0
        self._last_preset_cycles = 0
        self._last_weekly_cap_cycles = 0
        self._last_weekly_cap_info: tuple[int | None, int | None] = (None, None)
        self._last_preset_error: str | None = None
        # 2026-12-26 b65: dedicated FSM hold events between Settle->Prepare so
        # chapter_sell / battle_claim_midrun never clear control.resumed (which
        # deadlocks UiAutomation.check) and never race Prepare's repair clicks.
        self._cycle_lock = threading.Lock()
        self._cycle_pause_event = threading.Event()
        self._cycle_resume_event = threading.Event()
        self._cycle_resume_event.set()
        self._cycle_done_for = 0

    def _should_check_weekly_cap_now(self, ctx: AutomationContext, settings: JournalSettings, cycles_total: int) -> bool:
        if not self._can_run_weekly_cap(ctx, settings):
            return False
        if cycles_total <= self._last_weekly_cap_cycles:
            return False
        every_n = max(1, int(getattr(settings, "weekly_cap_check_every_n", 5) or 1))
        if every_n <= 1:
            return True
        cur, lim = self._last_weekly_cap_info
        if cur is not None and lim is not None and (lim - cur) <= 2000:
            return True
        return (cycles_total - self._last_weekly_cap_cycles) >= every_n

    def _can_run_weekly_cap(self, ctx: AutomationContext, settings: JournalSettings) -> bool:
        if not bool(getattr(settings, "weekly_cap_stop_enabled", False)):
            return False
        return self._weekly_cap_checker_factory is not None or (
            getattr(ctx, "window", None) is not None and getattr(ctx, "capture", None) is not None
        )

    def _can_run_preset_check(self, ctx: AutomationContext, settings: JournalSettings) -> bool:
        if not bool(getattr(settings, "lobby_preset_check_enabled", True)):
            return False
        return self._preset_runner_factory is not None or (
            getattr(ctx, "window", None) is not None and getattr(ctx, "capture", None) is not None
        )

    async def _maybe_check_weekly_cap(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        settings: JournalSettings,
    ) -> bool:
        """Return True only when Logic Path weekly cap is confirmed reached."""
        if not self._can_run_weekly_cap(ctx, settings):
            return False
        deadline = self._clock() + 45.0
        try:
            if self._weekly_cap_checker_factory is not None:
                checker = self._weekly_cap_checker_factory(ctx, control, deadline)
            else:
                ui = UiAutomation(
                    ctx, control, deadline, "journal_weekly_cap",
                    ocr=RapidOcrEngine(shared=True, use_dml=False),
                )
                checker = JournalWeeklyCapChecker(ui)
            result = await checker.check()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._log(ctx, "warning", f"本周上限检查失败，继续运行：{error}")
            return False
        status = str(getattr(result, "status", "failed") or "failed")
        cur = getattr(result, "current", None)
        lim = getattr(result, "limit", None)
        detail = str(getattr(result, "detail", "") or "")
        if cur is not None and lim is not None:
            self._last_weekly_cap_info = (int(cur), int(lim))
        if status == "reached":
            await self._log(
                ctx, "info",
                f"已达本周积分上限（{cur}/{lim}），任务自动停止",
            )
            return True
        if status == "ok":
            await self._log(ctx, "info", f"本周积分进度：{cur}/{lim}（未达上限，继续运行）")
        elif status != "disabled":
            await self._log(ctx, "warning", f"本周上限检查未完成（{status}）：{detail}，继续运行")
        return False

    async def _maybe_check_lobby_preset(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        settings: JournalSettings,
    ) -> bool:
        """Return True if safe to proceed; False if preset check/switch failed."""
        if not self._can_run_preset_check(ctx, settings):
            return True
        deadline = self._clock() + 45.0
        try:
            if self._preset_runner_factory is not None:
                runner = self._preset_runner_factory(ctx, control, settings, deadline)
            else:
                ui = UiAutomation(
                    ctx, control, deadline, "journal_preset",
                    ocr=RapidOcrEngine(shared=True, use_dml=False),
                )
                runner = JournalPresetRunner(
                    ui,
                    target_map=settings.map,
                    target_difficulty=settings.map_difficulty,
                    target_role=settings.role,
                    enabled=settings.lobby_preset_check_enabled,
                )
            result = await runner.ensure_preset()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._last_preset_error = f"开局前地图/难度/职业检测异常：{error}"
            await self._log(ctx, "error", self._last_preset_error)
            return False
        status = str(getattr(result, "status", "failed") or "failed")
        detail = str(getattr(result, "detail", "") or "")
        if status == "switched":
            await self._log(ctx, "info", f"开局前已自动切换设定：{detail}")
            return True
        if status in ("ok", "disabled"):
            return True
        if status == "not_in_lobby":
            await self._log(ctx, "warning", f"开局前设定检查跳过（不在加页手记大厅）：{detail}")
            return True
        self._last_preset_error = f"开局前地图/难度/职业校验/切换失败：{detail}"
        await self._log(ctx, "error", self._last_preset_error)
        return False

    async def _maybe_run_journal_daily(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        settings: JournalSettings,
    ) -> None:
        if not (settings.journal_checkin or settings.journal_rewards):
            return
        try:
            runner = self._daily_runner_factory(ctx, control, self._clock() + 45.0)
            await runner.run()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._log(ctx, "warning", f"加页手记日常签到/领取跳过：{error}")

    async def _recover_from_disconnect(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        button_point: tuple[float, float] | None,
    ) -> None:
        if self._reconnect_handler is not None:
            result = self._reconnect_handler(ctx, control, button_point)
            if asyncio.iscoroutine(result):
                await result
            return
        ui = UiAutomation(ctx, control, self._clock() + 30.0, "journal_reconnect")
        target = Point(*button_point) if button_point is not None else Point(960.0, 560.0)
        await ui.click_reference(target, "journal_reconnect_click")
        await ui.sleep(3.0)
        login_res = await LoginLobbyTask().run(ctx, control)
        if login_res is not TaskFinishReason.COMPLETED:
            raise RuntimeError(f"断线重连后回归大厅失败：{login_res.value}")
        await ensure_mode_entry(ctx, control, "journal")

    def _build_sell_runner(self, ctx: AutomationContext, control: TaskControl) -> ChapterSellRunner:
        """Build a chapter-sell runner whose UI budget starts now.

        ``UiAutomation`` compares an absolute ``deadline`` against
        ``time.monotonic()``, so a runner built when the task starts has already
        expired by the time a round settles minutes (or hours) later — every sell
        then fails instantly with ``TimeoutError: ui_routine``. Rebuild the runner
        immediately before each sell attempt so the 120 s budget is fresh.
        """
        sell_raw = ctx.config.journal.model_dump() if hasattr(ctx.config, "journal") else {}
        return ChapterSellRunner(
            UiAutomation(
                ctx, control, self._clock() + 120.0, "chapter_sell",
                ocr=RapidOcrEngine(shared=True, use_dml=False),
            ),
            ChapterSellSettings.from_journal(sell_raw),
        )

    async def run(self, ctx: AutomationContext, control: TaskControl) -> TaskFinishReason:
        settings = JournalSettings.from_config(ctx.config)
        self._base_cycles = 0
        self.cycles = 0
        self._last_sell_cycles = 0
        self._last_claim_cycles = 0
        self._last_recorded_match_cycles = 0
        self._cycles_since_rollover_offset = 0
        self._shared_matches_base = self._load_shared_matches_base(ctx)
        self._active_date = date.today().isoformat()
        self._pending_daily_refresh = False
        self._last_preset_cycles = 0
        self._last_weekly_cap_cycles = 0
        self._last_weekly_cap_info = (None, None)
        self._last_preset_error = None
        self._claim_attempts = 0
        self._cycle_done_for = 0
        self._cycle_pause_event.clear()
        self._cycle_resume_event.set()
        self._sell_runner = self._build_sell_runner(ctx, control)
        raw_journal = getattr(ctx.config, "journal", None)
        if callable(getattr(raw_journal, "model_dump", None)):
            raw_journal = raw_journal.model_dump()
        configured_loop = _loop(
            raw_journal.get("loop") if isinstance(raw_journal, dict) else 0,
            _DEFAULT_JOURNAL["loop"],
        )
        if settings.weekly_cap_stop_enabled and configured_loop > 0:
            await self._log(
                ctx, "info",
                f"已开启「完成周上限」，忽略连续完成轮数设置（{configured_loop}），将持续运行直至达到周上限",
            )
        await self._log(ctx, "info",
                        f"journal 启动：地图 {settings.map}，难度 {settings.map_difficulty}，"
                        f"职业 {settings.role}，奔跑键 {settings.run_key}，"
                        f"{_budget_text(settings.sec)}，"
                        f"{_loop_text(settings.loop)}，live_snap={'on' if settings.live_snap else 'off'}")
        entry = await ensure_mode_entry(ctx, control, "journal")
        if entry.status == "unknown":
            await self._log(ctx, "warning", f"加页手记入口预检未确定：{entry.detail}，按现有界面继续")
        await self._maybe_run_journal_daily(ctx, control, settings)
        if await self._maybe_check_weekly_cap(ctx, control, settings):
            self.stage = "finished"
            final_message = "journal 结束：completed"
            await self._log(ctx, "info", final_message)
            return TaskFinishReason.COMPLETED

        started = self._clock()
        self.last_error_message: str | None = None
        self.last_error_traceback: str | None = None
        reconnects = 0
        reason = TaskFinishReason.ENGINE_ERROR
        last_runtime: Any = None
        with ProtocolStdoutGuard():
            while True:
                if not await self._maybe_check_lobby_preset(ctx, control, settings):
                    reason = await self._fail(
                        ctx, ErrorCode.ENGINE_CRASHED,
                        RuntimeError(self._last_preset_error or "开局前地图/难度/职业校验失败"),
                    )
                    break
                session_settings = settings
                if settings.loop > 0:
                    session_settings = replace(settings, loop=max(1, settings.loop - self._base_cycles))
                if settings.sec > 0:
                    remain_sec = max(1.0, settings.sec - (self._clock() - started - control.paused_seconds))
                    session_settings = replace(settings, sec=remain_sec)
                runtime = self._runtime_factory(ctx, session_settings)
                self.runtime = runtime
                last_runtime = runtime
                reason, disconnected = await self._run_fsm_session(ctx, control, runtime, settings, started)
                if not disconnected or control.cancelled.is_set():
                    break
                if reconnects >= settings.disconnect_max_reconnects:
                    reason = await self._fail(
                        ctx, ErrorCode.ENGINE_CRASHED,
                        RuntimeError(f"服务器连续断线重连已达上限（{settings.disconnect_max_reconnects} 次）"),
                        runtime=runtime,
                    )
                    break
                reconnects += 1
                self._base_cycles = self.cycles
                await self._log(
                    ctx, "warning",
                    f"检测到服务器断线弹窗，开始第 {reconnects}/{settings.disconnect_max_reconnects} 次点击「重新连接」并自动重进加页手记",
                )
                try:
                    await self._recover_from_disconnect(ctx, control, getattr(runtime, "disconnect_point", None))
                except asyncio.CancelledError:
                    reason = TaskFinishReason.USER_STOPPED
                    break
                except Exception as error:
                    reason = await self._fail(ctx, ErrorCode.ENGINE_CRASHED, error, runtime=runtime)
                    break

        final_message = f"journal 结束：{reason.value}"
        await self._log(ctx, "info", final_message)
        if last_runtime is not None:
            self._say_safe(last_runtime, f"[journal] {final_message}")
        if reason is TaskFinishReason.COMPLETED:
            await self._maybe_claim_battle_rewards(ctx, last_runtime, control)
        return reason

    async def _run_fsm_session(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        runtime: Any,
        settings: JournalSettings,
        started: float,
    ) -> tuple[TaskFinishReason, bool]:
        stop = threading.Event()
        last_state: str | None = None
        last_emit = 0.0
        reason = TaskFinishReason.ENGINE_ERROR
        disconnected = False
        thread: threading.Thread | None = None
        try:
            await asyncio.to_thread(runtime.prepare)
            await self._progress(ctx, runtime, settings, started, control)
            thread = threading.Thread(
                target=self._fsm_loop,
                args=(runtime, control, stop, settings, started, ctx),
                name="journal-fsm", daemon=True,
            )
            thread.start()
            while True:
                if control.cancelled.is_set():
                    if hasattr(runtime, "request_stop"):
                        runtime.request_stop()
                    reason = TaskFinishReason.USER_STOPPED
                    break
                finish = getattr(runtime, "finish_reason", None)
                if finish:
                    if finish == "disconnected":
                        disconnected = True
                        reason = TaskFinishReason.ENGINE_ERROR
                    elif finish == "error":
                        reason = await self._fail(
                            ctx, ErrorCode.ENGINE_CRASHED,
                            getattr(runtime, "error", None) or RuntimeError("journal runtime failed"),
                            runtime=runtime,
                        )
                    elif finish == "foreground_lost":
                        reason = await self._fail(
                            ctx, ErrorCode.INPUT_FAILED,
                            getattr(runtime, "error", None) or ForegroundLostError("目标游戏窗口不在前台"),
                            runtime=runtime,
                        )
                    elif finish == "stopped":
                        reason = TaskFinishReason.USER_STOPPED
                    elif finish == "preset_mismatch":
                        reason = await self._fail(
                            ctx, ErrorCode.ENGINE_CRASHED,
                            RuntimeError(self._last_preset_error or "开局前地图/难度/职业校验失败"),
                            runtime=runtime,
                        )
                    else:
                        reason = self._reason_for(finish)
                    break
                if thread is not None and not thread.is_alive():
                    reason = await self._handle_thread_exit(ctx, runtime, settings)
                    break
                snapshot = runtime.snapshot()
                state_key = snapshot.get("fsm_state")
                cycles_now = self._base_cycles + int(snapshot.get("completed_cycles", 0) or 0)
                if state_key != last_state or time.monotonic() - last_emit >= 2.0:
                    await self._progress(ctx, runtime, settings, started, control)
                    last_state = state_key
                    last_emit = time.monotonic()
                should_sell = False
                if self._sell_runner is not None and cycles_now > self._last_sell_cycles:
                    self._last_sell_cycles = cycles_now
                    self._sell_runner = self._build_sell_runner(ctx, control)
                    sell_settings = getattr(self._sell_runner, "settings", None)
                    should_sell = (
                        bool(sell_settings.should_sell(cycles_now))
                        if callable(getattr(sell_settings, "should_sell", None))
                        else False
                    )
                    if not should_sell:
                        await self._sell_runner.run_after_settle(cycles_now)
                today_str = date.today().isoformat()
                if (
                    bool(getattr(settings, "cross_midnight_daily_refresh_enabled", True))
                    and today_str != self._active_date
                ):
                    await self._log(
                        ctx, "info",
                        f"检测到跨零点（{self._active_date} → {today_str}），已重置今日对局奖励计数并将在轮间重新检查加页手记签到/每日任务",
                    )
                    self._active_date = today_str
                    self._claim_attempts = 0
                    self._last_claim_cycles = max(0, cycles_now - 1)
                    self._cycles_since_rollover_offset = max(0, cycles_now - 1)
                    self._shared_matches_base = 0
                    self._pending_daily_refresh = True
                shared_matches = self._sync_shared_matches(ctx, cycles_now)
                # ★ 2026-12-19 b41（D006 可回退）：轮间领取对局奖励。
                need_claim = False
                if (self._claim_attempts < 4
                        and bool(getattr(settings, "battle_claim_midrun_enabled", True))
                        and cycles_now > self._last_claim_cycles):
                    claim_ok, min_matches = self._claim_gate(ctx)
                    override = int(getattr(settings, "battle_claim_midrun_min_matches", 0) or 0)
                    if override > 0:
                        min_matches = override
                    need_claim = bool(claim_ok and min_matches > 0 and shared_matches >= min_matches)
                not_at_loop_end = not (settings.loop > 0 and cycles_now >= settings.loop)
                need_weekly_cap = bool(
                    not_at_loop_end
                    and self._should_check_weekly_cap_now(ctx, settings, cycles_now)
                )
                need_preset = bool(
                    not_at_loop_end
                    and self._can_run_preset_check(ctx, settings)
                    and cycles_now > self._last_preset_cycles
                )
                need_daily_refresh = bool(
                    self._pending_daily_refresh
                    and (settings.journal_checkin or settings.journal_rewards)
                )
                if should_sell or need_claim or need_daily_refresh or need_weekly_cap or need_preset:
                    hold_deadline = self._clock() + 2.0
                    while (not self._cycle_pause_event.is_set()
                           and not control.cancelled.is_set()
                           and thread is not None and thread.is_alive()
                           and self._clock() < hold_deadline):
                        await asyncio.sleep(0.02)
                    try:
                        if should_sell and not control.cancelled.is_set():
                            await self._sell_runner.run_after_settle(cycles_now)
                            if (getattr(ctx, "window", None) is not None
                                    and not control.cancelled.is_set()):
                                # Let the backpack/sell -> lobby fade-in finish before Prepare grabs a frame.
                                await asyncio.sleep(1.0)
                        if need_daily_refresh and not control.cancelled.is_set():
                            self._pending_daily_refresh = False
                            await self._maybe_run_journal_daily(ctx, control, settings)
                        if need_claim and not control.cancelled.is_set():
                            self._last_claim_cycles = cycles_now
                            self.cycles = max(self.cycles, cycles_now)
                            keep_in_journal = not_at_loop_end
                            await self._claim_battle_rewards_midrun(
                                ctx, control, cycles_now, keep_in_journal=keep_in_journal,
                            )
                        cap_reached = False
                        if need_weekly_cap and not control.cancelled.is_set():
                            self._last_weekly_cap_cycles = cycles_now
                            self.cycles = max(self.cycles, cycles_now)
                            cap_reached = await self._maybe_check_weekly_cap(ctx, control, settings)
                            if cap_reached and hasattr(runtime, "mark_finished"):
                                runtime.mark_finished("weekly_cap")
                        if need_preset and not cap_reached and not control.cancelled.is_set():
                            self._last_preset_cycles = cycles_now
                            if not await self._maybe_check_lobby_preset(ctx, control, settings):
                                if hasattr(runtime, "mark_finished"):
                                    runtime.mark_finished("preset_mismatch")
                    finally:
                        with self._cycle_lock:
                            if cycles_now > self._cycle_done_for:
                                self._cycle_done_for = cycles_now
                            self._cycle_resume_event.set()
                await asyncio.sleep(0.05)
        except JournalResolutionError as error:
            reason = await self._fail(ctx, ErrorCode.RESOLUTION_UNSUPPORTED, error, runtime=runtime)
        except JournalWindowLost as error:
            reason = TaskFinishReason.WINDOW_LOST
            await self._log(ctx, "warning", f"窗口丢失：{error}")
        except ForegroundLostError as error:
            reason = await self._fail(ctx, ErrorCode.INPUT_FAILED, error, runtime=runtime)
        except JournalResourcesMissing as error:
            reason = await self._fail(ctx, ErrorCode.JOURNAL_RESOURCES_MISSING, error, runtime=runtime)
        except asyncio.CancelledError:
            reason = TaskFinishReason.USER_STOPPED
        except BaseException as error:      # noqa: BLE001
            reason = await self._fail(ctx, ErrorCode.ENGINE_CRASHED, error, runtime=runtime)
        finally:
            stop.set()
            with self._cycle_lock:
                self._cycle_resume_event.set()
            if hasattr(runtime, "request_stop"):
                runtime.request_stop()
            await self._release(runtime)
            if thread is not None:
                await self._join(thread)
            await self._release(runtime)
            will_retry = disconnected and not control.cancelled.is_set()
            self.stage = "reconnect" if will_retry else (
                "finished" if reason is TaskFinishReason.COMPLETED else "stopped"
            )
            try:
                await asyncio.to_thread(runtime.close)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            try:
                await self._progress(ctx, runtime, settings, started, control, final=not will_retry)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
        return reason, disconnected

    def _load_shared_matches_base(self, ctx: AutomationContext) -> int:
        automation = getattr(getattr(ctx, "config", None), "automation", None)
        if getattr(automation, "login_routine", None) is None:
            return 0
        try:
            account = _account_key_from_ctx(ctx)
            return LoginRoutineState.load().matches_today(account)
        except Exception:
            return 0

    def _sync_shared_matches(self, ctx: AutomationContext, cycles_now: int) -> int:
        today_session = max(0, cycles_now - self._cycles_since_rollover_offset)
        delta = cycles_now - self._last_recorded_match_cycles
        automation = getattr(getattr(ctx, "config", None), "automation", None)
        if delta <= 0:
            if getattr(automation, "login_routine", None) is None:
                return today_session
            try:
                account = _account_key_from_ctx(ctx)
                return max(today_session, LoginRoutineState.load().matches_today(account))
            except Exception:
                return max(today_session, self._shared_matches_base + today_session)
        self._last_recorded_match_cycles = cycles_now
        if getattr(automation, "login_routine", None) is None:
            return today_session
        try:
            account = _account_key_from_ctx(ctx)
            persisted = LoginRoutineState.load().record_match_completed(account, delta=delta)
            return max(today_session, persisted)
        except Exception:
            return max(today_session, self._shared_matches_base + today_session)

    def _claim_gate(self, ctx: AutomationContext) -> tuple[bool, int]:
        """返回 (是否启用对局奖励领取, 最低局数)。

        ★ 2026-12-19 b41：轮间领取与收工领取共用同一判据，避免两套口径。
        """
        automation = getattr(getattr(ctx, "config", None), "automation", None)
        routine_cfg = getattr(automation, "login_routine", None)
        if routine_cfg is None or not (
            getattr(routine_cfg, "enabled", False)
            and getattr(routine_cfg, "battle_stats", True)
            and getattr(routine_cfg, "battle_stats_after_matches", True)
        ):
            return False, 0
        return True, max(1, int(getattr(routine_cfg, "battle_stats_min_matches", 3) or 3))

    def _needs_midrun_hold(
        self,
        ctx: AutomationContext | None,
        settings: JournalSettings,
        cycles_total: int,
    ) -> bool:
        sell_runner = self._sell_runner
        if sell_runner is not None:
            sell_settings = getattr(sell_runner, "settings", None)
            if callable(getattr(sell_settings, "should_sell", None)) and sell_settings.should_sell(cycles_total):
                if cycles_total > self._last_sell_cycles:
                    return True
        if (ctx is not None
                and self._claim_attempts < 4
                and bool(getattr(settings, "battle_claim_midrun_enabled", True))
                and cycles_total > self._last_claim_cycles):
            claim_ok, min_matches = self._claim_gate(ctx)
            override = int(getattr(settings, "battle_claim_midrun_min_matches", 0) or 0)
            if override > 0:
                min_matches = override
            if claim_ok and min_matches > 0 and max(cycles_total, self._shared_matches_base + cycles_total) >= min_matches:
                return True
        if ctx is not None:
            if (
                bool(getattr(settings, "cross_midnight_daily_refresh_enabled", True))
                and date.today().isoformat() != self._active_date
            ):
                return True
            if self._should_check_weekly_cap_now(ctx, settings, cycles_total):
                return True
            if (self._can_run_preset_check(ctx, settings)
                    and cycles_total > self._last_preset_cycles):
                return True
        return False

    async def _claim_battle_rewards_midrun(
        self,
        ctx: AutomationContext,
        control: TaskControl,
        cycles_now: int,
        *,
        keep_in_journal: bool = False,
    ) -> None:
        """轮间领取「今日前三场战斗」奖励。

        ★ 2026-12-19 b41 / 2026-12-26 b65：
        不再清除 ``control.resumed``（``UiAutomation.check()`` 会将其视作用户暂停而
        永久死锁），改由 ``_fsm_loop`` 在 Settle→Prepare 边界通过独立事件挂起。
        """
        await self._log(
            ctx, "info",
            f"已完成 {cycles_now} 局，暂停 FSM 前往推理之径领取对局奖励",
        )
        status = "failed"
        message = ""
        try:
            runner = LoginRoutineRunner(ctx, control, time.monotonic() + 120)
            result = await runner.run_battle_stats_only(return_home=True)
            status = str(getattr(result, "status", "failed") or "failed")
            message = str(getattr(result, "message", "") or "")
            await self._log(
                ctx, "info" if status in ("done", "skipped_already") else "warning",
                f"轮间领取对局奖励：{status} {message}".strip(),
            )
            if (keep_in_journal
                    and self._reconnect_handler is None
                    and getattr(ctx, "window", None) is not None
                    and getattr(ctx, "capture", None) is not None):
                entry = await ensure_mode_entry(ctx, control, "journal")
                if entry.status == "unknown":
                    await self._log(ctx, "warning", f"领奖后返回加页手记未确定：{entry.detail}；尝试先回大厅重试")
                    try:
                        await runner._return_home()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
                    entry = await ensure_mode_entry(ctx, control, "journal")
                    if entry.status == "unknown":
                        await self._log(ctx, "warning", f"领奖后二次返回加页手记仍未确定：{entry.detail}")
        except asyncio.CancelledError:
            raise
        except Exception as error:      # noqa: BLE001 - 领取失败不影响下一局
            await self._log(ctx, "warning", f"轮间领取对局奖励失败：{error}")
        self._claim_attempts += 1
        if status in ("done", "skipped_already"):
            self._claim_attempts = 99

    async def _maybe_claim_battle_rewards(
        self,
        ctx: AutomationContext,
        runtime: Any,
        control: TaskControl,
    ) -> None:
        if self._claim_attempts >= 99:
            return
        enabled, min_matches = self._claim_gate(ctx)
        if not enabled:
            return
        rounds_today = getattr(getattr(runtime, "quota", None), "rounds_today", None)
        if rounds_today is None:
            rounds_today = self.cycles
        total_today = max(int(rounds_today or 0), self._sync_shared_matches(ctx, self.cycles))
        if total_today < min_matches:
            return
        try:
            runner = LoginRoutineRunner(ctx, control, time.monotonic() + 90)
            await runner.run_battle_stats_only(return_home=True)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._log(ctx, "warning", f"对局后自动领取每日奖励跳过：{error}")

    async def _handle_thread_exit(self, ctx: AutomationContext, runtime: Any,
                                  settings: JournalSettings) -> TaskFinishReason:
        """FSM thread exited without a recorded finish reason.

        Distinguish a stored exception from a silent death.  A silent death
        (no error object) used to fall back to COMPLETED, which hid the real
        defect; with the D006 switch on it is reported as an explicit
        ``fsm_exit`` engine error with a synthetic traceback note.
        """
        error = getattr(runtime, "error", None)
        if error is not None:
            return await self._fail(ctx, ErrorCode.ENGINE_CRASHED, error, runtime=runtime)
        if not settings.report_error_traceback:
            return TaskFinishReason.COMPLETED
        synthetic = RuntimeError(
            "FSM 线程已退出但未记录结束原因（采样/采集/输入线程可能静默死亡）")
        runtime._record_error("fsm_exit", synthetic, where="main:thread_exit")
        return await self._fail(ctx, ErrorCode.ENGINE_CRASHED, synthetic, runtime=runtime)

    # ---- thread loop ----
    def _fsm_loop(self, runtime: Any, control: TaskControl, stop: threading.Event,
                  settings: JournalSettings, started: float,
                  ctx: AutomationContext | None = None) -> None:
        paused = False
        prev_cycles = 0
        hold_ctx = ctx if ctx is not None else getattr(runtime, "engine_ctx", None)
        try:
            while not stop.is_set():
                if control.cancelled.is_set():
                    if hasattr(runtime, "request_stop"):
                        runtime.request_stop()
                    runtime.mark_finished("stopped")
                    return
                if not control.resumed.is_set():
                    if not paused:
                        paused = True
                        self._safe_release(runtime)
                        self._say_safe(runtime, "[journal] 暂停：已先释放所有按键")
                    stop.wait(0.03)
                    continue
                if paused:
                    paused = False
                    self._say_safe(runtime, "[journal] 恢复：继续 tick")
                if getattr(runtime, "finished", False):
                    return
                active = self._clock() - started - control.paused_seconds
                if settings.sec > 0 and active >= settings.sec:
                    runtime.mark_finished("budget")
                    return
                snapshot = runtime.snapshot()
                if settings.loop > 0 and int(snapshot.get("completed_cycles", 0) or 0) >= settings.loop:
                    runtime.mark_finished("rounds")
                    return
                try:
                    runtime.tick()
                except JournalAborted:
                    # Aborted by a stop request: record a clean stop, not an error.
                    if control.cancelled.is_set() or stop.is_set() or runtime._should_stop():
                        runtime.mark_finished("stopped")
                    return
                except ForegroundLostError as error:
                    if not self._startup_foreground_phase(runtime, settings):
                        runtime._record_error("error", error, where="fsm:foreground")
                        return
                    if self._wait_for_startup_foreground(runtime, control, stop, settings):
                        continue
                    if control.cancelled.is_set():
                        runtime.mark_finished("stopped")
                        return
                    runtime._record_error(
                        "foreground_lost",
                        ForegroundLostError(
                            f"游戏窗口始终不在前台（等待 {settings.foreground_wait_sec:g}s）"),
                        where="fsm:foreground_wait")
                    return
                except JournalWindowLost as error:
                    runtime._record_error("window_lost", error, where="fsm:window")
                    return
                except BaseException as error:      # noqa: BLE001
                    runtime._record_error("error", error, where="fsm:tick")
                    return
                cycles_after = int(runtime.snapshot().get("completed_cycles", 0) or 0)
                if cycles_after > prev_cycles:
                    prev_cycles = cycles_after
                    if not (settings.loop > 0 and cycles_after >= settings.loop):
                        cycles_total = self._base_cycles + cycles_after
                        with self._cycle_lock:
                            need_hold = (
                                cycles_total > self._cycle_done_for
                                and self._needs_midrun_hold(hold_ctx, settings, cycles_total)
                            )
                            if need_hold:
                                self._cycle_resume_event.clear()
                                self._cycle_pause_event.set()
                        if need_hold:
                            self._safe_release(runtime)
                            self._say_safe(runtime, f"[journal] 第 {cycles_total} 局完成，挂起 FSM 等待轮间流程")
                            while (not self._cycle_resume_event.is_set()
                                   and not stop.is_set()
                                   and not control.cancelled.is_set()):
                                self._cycle_resume_event.wait(0.05)
                            self._cycle_pause_event.clear()
                            if control.cancelled.is_set():
                                runtime.mark_finished("stopped")
                                return
                            if stop.is_set():
                                return
                            self._say_safe(runtime, "[journal] 轮间流程完成，恢复 FSM")
        except BaseException as outer:      # noqa: BLE001 - handler must not die silently
            try:
                runtime._record_error("error", outer, where="fsm_loop:outer")
            except Exception:
                pass

    # ---- helpers ----
    def _startup_foreground_phase(self, runtime: Any, settings: JournalSettings) -> bool:
        """True before the first FSM state and for 20 s after it (bounded wait)."""
        if settings.foreground_wait_sec <= 0:
            return False
        started_at = getattr(runtime, "fsm_started_at", None)
        if started_at is None:
            return True
        return self._clock() - float(started_at) <= settings.foreground_wait_sec

    def _wait_for_startup_foreground(self, runtime: Any, control: TaskControl,
                                     stop: threading.Event,
                                     settings: JournalSettings) -> bool:
        ensure = getattr(runtime, "ensure_foreground", None)
        if not callable(ensure):
            return False
        self._say_safe(
            runtime,
            f"[journal][WARNING] 游戏窗口不在前台，请切到游戏窗口；"
            f"最多等待 {settings.foreground_wait_sec:g}s")
        return _wait_for_foreground(
            ensure,
            wait_sec=settings.foreground_wait_sec,
            poll_sec=settings.foreground_wait_poll_sec,
            cancelled=control.cancelled.is_set,
            stopped=stop.is_set,
            clock=self._clock,
            sleep=self._sleep,
        )

    @staticmethod
    def _reason_for(finish: str) -> TaskFinishReason:
        return {
            "rounds": TaskFinishReason.COMPLETED,
            "budget": TaskFinishReason.COMPLETED,
            "weekly_cap": TaskFinishReason.COMPLETED,
            "stopped": TaskFinishReason.USER_STOPPED,
            "window_lost": TaskFinishReason.WINDOW_LOST,
            "capture_failed": TaskFinishReason.ENGINE_ERROR,
            "fsm_exit": TaskFinishReason.ENGINE_ERROR,
            "error": TaskFinishReason.ENGINE_ERROR,
        }.get(finish, TaskFinishReason.COMPLETED)

    async def _fail(self, ctx: AutomationContext, code: ErrorCode,
                    error: BaseException, runtime: Any = None) -> TaskFinishReason:
        summary = f"{type(error).__name__}: {error}"
        traceback_text: str | None = None
        if runtime is not None and getattr(runtime, "error_traceback", None):
            traceback_text = runtime.error_traceback
        elif error is not None:
            with contextlib.suppress(Exception):
                traceback_text = traceback.format_exc()
        self.last_error_message = summary
        self.last_error_traceback = traceback_text
        await self._log(ctx, "error", summary)
        # Mirror the failure into the journal task log file (ctx.log), so the
        # cause is visible even when the event stream is consumed separately.
        if runtime is not None:
            runtime._say(f"[journal][错误] 结束上报：{summary}")
            if traceback_text:
                for line in traceback_text.rstrip().splitlines():
                    runtime._say(f"[journal][错误] {line}")
        with contextlib.suppress(Exception):
            await ctx.emit("error", code=code.value, message=summary,
                           recoverable=False, details={"source": self.task_id,
                                                       "traceback": traceback_text})
        return TaskFinishReason.ENGINE_ERROR

    async def _log(self, ctx: AutomationContext, level: str, message: str) -> None:
        with contextlib.suppress(Exception):
            await ctx.emit("log", level=level, source=self.task_id, message=message,
                           data={"important": True})

    async def _progress(self, ctx: AutomationContext, runtime: Any, settings: JournalSettings,
                        started: float, control: TaskControl, final: bool = False) -> None:
        snapshot = runtime.snapshot()
        self.stage = str(snapshot.get("stage", self.stage))
        snap_cycles = snapshot.get("completed_cycles")
        self.cycles = (self._base_cycles + int(snap_cycles)) if snap_cycles is not None else self.cycles
        active = max(0.0, self._clock() - started - control.paused_seconds)
        bag_value = snapshot.get("bag_value")
        purple_confirmed = snapshot.get("purple_confirmed")
        purple_max = snapshot.get("purple_max")
        muse_done = snapshot.get("muse_done")
        payload = {
            "task_id": self.task_id,
            "stage": self.stage,
            "fsm_state": snapshot.get("fsm_state"),
            "difficulty": settings.difficulty,
            "loop": settings.loop,
            "completed_cycles": self.cycles,
            "sec_budget": int(settings.sec),
            "active_seconds": round(active, 1),
            "live_snap": settings.live_snap,
            "blocked_actions": snapshot.get("blocked_actions", 0),
            "bag_value": 0 if bag_value is None else bag_value,
            "purple_confirmed": 0 if purple_confirmed is None else purple_confirmed,
            "purple_max": 2 if purple_max is None else purple_max,
            "muse_done": muse_done if isinstance(muse_done, bool) else False,
            "evac_remain_sec": snapshot.get("evac_remain_sec"),
            "sell_chapter": self._sell_runner.last_status if self._sell_runner else "skipped",
            "final": final,
        }
        with contextlib.suppress(Exception):
            await ctx.emit("task_progress", **payload)

    @staticmethod
    def _safe_release(runtime: Any) -> None:
        release = getattr(runtime, "release", None)
        if release:
            with contextlib.suppress(Exception):
                release()

    @staticmethod
    def _say_safe(runtime: Any, message: str) -> None:
        try:
            runtime._say(message)
        except Exception:
            print(message, file=sys.stderr, flush=True)

    async def _release(self, runtime: Any) -> None:
        release = getattr(runtime, "release", None)
        if release:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(release)

    @staticmethod
    async def _join(thread: threading.Thread) -> None:
        if not thread.is_alive():
            return
        try:
            await asyncio.to_thread(thread.join, 10.0)
        except asyncio.CancelledError:
            await asyncio.to_thread(thread.join, 5.0)

