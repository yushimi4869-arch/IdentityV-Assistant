from __future__ import annotations

import asyncio
import ctypes
import logging
import os
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from app.context import AutomationContext
from capture.manager import CaptureManager
from config.loader import parse_config
from config.schema import EngineConfig
from core.enums import EngineStatus, ErrorCode, TaskFinishReason
from core.models import CoordinateSpace, Point, Rect
from core.resources import resource_root
from input.controller import InputController
from input.windows_sendinput import WindowsClientInput
from ipc.messages import ENGINE_VERSION, event
from ipc.reader import NdjsonReader
from ipc.writer import NdjsonWriter
from runtime.cancellation import CancellationToken
from runtime.input_gate import InputGate, SOURCE_IPC, SOURCE_UI
from runtime.metrics import RuntimeMetrics
from runtime.memory_guard import MemoryGuard
from runtime.parent_watchdog import ParentWatchdog
from runtime.relative_mouse import RelativeMouseController
from runtime.task_feedback import TaskFeedback
from runtime.failure_capture import save_failure_image
from states.history import StateHistory
from tasks.base import AutomationTask, TaskControl
from tasks.battle_claim_task import BattleClaimTask
from tasks.blackjack_task import BlackjackTask
from tasks.login_lobby_task import LoginLobbyTask
from tasks.hunter_match_task import HunterMatchTask, HunterRankTask
from tasks.hide_seek_task import HideSeekTask
from tasks.journal_task import JournalTask
from window.base import WindowInfo
from window.windows import WindowsWindowManager


def _process_identity() -> dict[str, object]:
    """Describe this process and its parent so UIPI mismatches are visible in the log."""

    import ctypes

    from window.automation import _integrity_level

    pid = os.getpid()
    ppid = os.getppid()
    parent_exe = ""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        handle = kernel32.OpenProcess(0x1000, False, ppid)
        if handle:
            try:
                buffer = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(1024)
                if kernel32.QueryFullProcessImageNameW(
                    handle, 0, buffer, ctypes.byref(size)
                ):
                    parent_exe = buffer.value
            finally:
                kernel32.CloseHandle(handle)
    except Exception:
        parent_exe = ""
    return {
        "pid": pid,
        "ppid": ppid,
        "self_integrity": _integrity_level(),
        "parent_integrity": _integrity_level(ppid),
        "parent_exe": parent_exe,
    }


class _TokenElevation(ctypes.Structure):
    _fields_ = [("TokenIsElevated", ctypes.c_ulong)]


logger = logging.getLogger("window.automation")
# main.py attaches the NDJSON stderr handler to this logger name, so guard and
# stale-runner warnings reach the shell's log surface instead of being dropped.
_STALE_RUNNER_TIMEOUT_SECONDS = 5.0
_SINGLE_INSTANCE_MUTEX = r"Local\IdentityV-Assistant-Engine"
_single_instance_handles: list[int] = []


def acquire_single_instance_guard() -> bool:
    """Take the per-session engine mutex; ``False`` means another engine is alive.

    The handle is kept in the module so the named mutex survives for the whole
    process lifetime. A second call in the same process also sees
    ``ERROR_ALREADY_EXISTS`` and returns ``False``, which is what the regression
    test pins.
    """
    if os.name != "nt":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateMutexW(None, False, _SINGLE_INSTANCE_MUTEX)
    if not handle:  # pragma: no cover - CreateMutexW failures are environment-level
        logger.warning("Could not create the engine single-instance mutex; continuing without it")
        return True
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False
    _single_instance_handles.append(handle)
    return True


def _is_engine_admin() -> bool:
    """True when this engine process can bypass UIPI."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _process_elevated(pid: int | None) -> bool | None:
    """Query a process token; ``None`` means unknown, ``True`` on access denied.

    An elevated game rejects PROCESS_QUERY_LIMITED_INFORMATION from a
    non-elevated engine with ERROR_ACCESS_DENIED, which is itself conclusive
    enough to treat the target as elevated (the UIPI drop would happen too).
    """
    if os.name != "nt" or not pid:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    process_query_limited = 0x1000
    token_query = 0x0008
    token_elevation = 20
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                             ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    handle = kernel32.OpenProcess(process_query_limited, 0, int(pid))
    if not handle:
        return True if ctypes.get_last_error() == 5 else None
    token = ctypes.c_void_p()
    try:
        if not advapi32.OpenProcessToken(handle, token_query, ctypes.byref(token)):
            return None
        try:
            elevation = _TokenElevation()
            size = ctypes.c_ulong()
            ok = advapi32.GetTokenInformation(
                token, token_elevation, ctypes.byref(elevation),
                ctypes.sizeof(elevation), ctypes.byref(size))
            if not ok:
                return None
            return bool(elevation.TokenIsElevated)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


class AutomationEngine:
    def __init__(self, config: EngineConfig) -> None:
        self.config = config
        self.writer = NdjsonWriter()
        self.reader = NdjsonReader()
        self.status = EngineStatus.STARTING
        self.task_status = "idle"
        self._shutdown = asyncio.Event()
        self._task_control: TaskControl | None = None
        self._task_runner: asyncio.Task[None] | None = None
        self._task_queue: list[str] = []
        self._pending_start_task: asyncio.Task[None] | None = None
        self._last_preflight_code: str | None = None
        self._active_task_id: str | None = None
        self._developer_input_enabled = False
        self._window_health: str | None = None
        self._window_style_error: str | None = None
        self._window_layout_enabled = False
        self._memory_pressure = False
        self._feedback = TaskFeedback()
        # Lifecycle hard gate: owns "may this engine still send input?" and the
        # ``ctx.task_stop_requested`` probe handed to the IDV-auto FSM.
        self._gate = InputGate()
        self._reported_rejected_inputs = 0
        self._relative_outbound: list[dict] = []
        self._relative = RelativeMouseController(self._relative_outbound)
        self._watchdog = ParentWatchdog(self._gate, self._on_parent_lost)
        window = WindowsWindowManager(config.window)
        self.context = AutomationContext(
            config,
            window,
            CaptureManager(config.capture, overlay_mode=config.overlay.mode),
            InputController(
                WindowsClientInput(window.current_hwnd),
                position_jitter_px=config.automation.click_position_jitter_px,
                click_duration_jitter_ms=config.automation.click_duration_jitter_ms,
                gate=self._gate,
            ),
            RuntimeMetrics(),
            CancellationToken(),
            StateHistory(config.vision.state_confirmation_count),
            self.emit,
            MemoryGuard(config.memory_protection),
        )
        # Exposed to the FSM as a zero-arg callable returning bool. The states
        # read it through ``getattr(ctx, "task_stop_requested", None)``; the
        # attribute name must stay exactly ``task_stop_requested``.
        self.context.task_stop_requested = self._gate.stopped
        # Relative-mouse toggle handed to the FSM: ``ctx.relative_mouse(enable)``.
        self.context.relative_mouse = self._relative.set
        self.context.capture.retain_last_frame = config.debug.get("save_failure_screenshots", True) is True

    async def emit(self, event_type: str, **payload: object) -> None:
        if event_type == "task_started":
            self._feedback.start(payload.get("task_id"), self._task_control)
            self.context.capture.last_frame = None
        elif event_type == "login_stage":
            event_type = "task_progress"
            payload["task_id"] = self._active_task_id
        if event_type == "task_progress":
            self._feedback.update(payload)
            payload.update(self._feedback.snapshot())
        elif event_type == "task_paused":
            self._feedback.update({"pause_reason": payload.get("reason"), "pause_message": payload.get("message")})
        elif event_type == "task_resumed":
            self._feedback.update({"pause_reason": None, "pause_message": None})
        elif event_type == "heartbeat":
            payload["task_feedback"] = self._feedback.snapshot()
        await self.writer.send(event(event_type, **payload))
        if event_type == "task_finished":
            self._feedback.clear()
        if (event_type == "error" and payload.get("recoverable") is False
                and asyncio.current_task() is self._task_runner):
            raise RuntimeError(str(payload.get("message", "Task failed")))

    async def run(self) -> None:
        heartbeat: asyncio.Task[None] | None = None
        try:
            self.status = EngineStatus.IDLE
            # ★ 2026-12-19 b41（D006：IVA_WEBVIEW_METRICS_GUARD=0 关闭）：
            #   WebView2 指标目录防爆清理（后台线程，不阻塞启动）。
            try:
                from app.disk_guard import start_background_guard

                start_background_guard()
            except Exception:
                pass
            identity = _process_identity()
            await self.emit(
                "log",
                level="info",
                source="engine.identity",
                data={"important": True},
                message=(
                    f"引擎身份：pid={identity['pid']} 父进程={identity['ppid']}"
                    f"（{identity['parent_exe'] or '?'}）完整性 self={identity['self_integrity']}"
                    f" parent={identity['parent_integrity']}"
                ),
            )
            await self.emit(
                "ready",
                engine_version=ENGINE_VERSION,
                heartbeat_interval_seconds=self.config.heartbeat_interval_seconds,
            )
            heartbeat = asyncio.create_task(self._heartbeat_loop())
            self._watchdog.start()
            async for command in self.reader.messages():
                await self._handle_command(command)
                await self._drain_relative()
                if self._shutdown.is_set():
                    break
        finally:
            self._shutdown.set()
            self._watchdog.stop()
            self.status = EngineStatus.STOPPING
            if heartbeat is not None:
                heartbeat.cancel()
            if self._pending_start_task and not self._pending_start_task.done():
                self._pending_start_task.cancel()
            if self._task_control:
                self._task_control.cancel()
            if self._task_runner and not self._task_runner.done():
                self._task_runner.cancel()
            try:
                await self._stop_task(TaskFinishReason.USER_STOPPED)
            finally:
                try:
                    await self._release_inputs()
                finally:
                    self._relative.force_off()
                    try:
                        await self._restore_window_style()
                    finally:
                        if heartbeat is not None:
                            with suppress(asyncio.CancelledError, Exception):
                                await heartbeat
                        # The resident WGC session keeps a native thread alive,
                        # so engine exit must stop it explicitly.
                        self.context.capture.close()
                        await self._emit_lifecycle_summary()
                        self.status = EngineStatus.STOPPED

    async def _heartbeat_loop(self) -> None:
        while not self._shutdown.is_set():
            window = self.context.window.find_window()
            await self._ensure_window_style(window)
            health = self._window_health_payload(window)
            await self.emit(
                "heartbeat",
                engine_status=self.status.value,
                task_status=self.task_status,
                **health,
            )
            if health["window_status"] != self._window_health:
                self._window_health = str(health["window_status"])
                messages = {
                    "ready": "Game window is ready",
                    "minimized": "Game window is minimized",
                    "unresponsive": "Game window is not responding",
                    "closed": "Game window is not open",
                }
                await self.emit(
                    "window_health",
                    level="info" if self._window_health == "ready" else "warning",
                    source="window",
                    message=messages[self._window_health],
                    data={"important": True},
                    **health,
                )
            await self.emit("metrics", **self.context.metrics.snapshot())
            rejected_now = self._gate.rejected_count()
            if rejected_now != self._reported_rejected_inputs:
                self._reported_rejected_inputs = rejected_now
                snapshot = self._gate.snapshot()
                await self.emit(
                    "log",
                    level="warning",
                    source="input.gate",
                    message=(
                        f"输入闸已拦截 {rejected_now} 次输入（stopped={snapshot['stopped']}，"
                        f"停止源={snapshot['stop_source']}）；停止态下输入不会下发，"
                        "重新启动任务会按规则复位闸门"
                    ),
                    data={
                        "important": True,
                        "rejected_inputs": rejected_now,
                        "stopped": snapshot["stopped"],
                        "stop_source": snapshot["stop_source"],
                    },
                )
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=self.config.heartbeat_interval_seconds)
            except TimeoutError:
                continue

    async def _ensure_window_style(self, window: WindowInfo | None, *, force: bool = False) -> None:
        if window is None or (not self._window_layout_enabled and not force):
            return
        apply_style = getattr(self.context.window, "apply_automation_style", None)
        if not callable(apply_style):
            return
        try:
            apply_style(always_on_top=self.config.window.always_on_top)
        except Exception as error:
            message = str(error)
            if message != self._window_style_error:
                self._window_style_error = message
                await self.emit(
                    "log",
                    level="error",
                    source="window",
                    message=f"Could not apply game window style: {message}",
                    data={"important": True, "hwnd": window.hwnd},
                )
        else:
            self._window_style_error = None

    async def _restore_window_style(self) -> None:
        restore_style = getattr(self.context.window, "restore_automation_style", None)
        if not callable(restore_style):
            return
        for attempt in range(2):
            try:
                if restore_style() is False:
                    raise RuntimeError("Window style restoration failed")
                return
            except Exception as error:
                if attempt == 0:
                    await asyncio.sleep(0.1)
                    continue
                await self.emit(
                    "log",
                    level="error",
                    source="window",
                    message=f"Could not restore game window style: {error}",
                    data={"important": True},
                )

    async def _handle_command(self, command: dict) -> None:
        command_type = command["type"]
        request_id = command.get("request_id") if isinstance(command.get("request_id"), str) else None
        if command_type == "ping":
            window = self.context.window.find_window()
            await self.emit(
                "heartbeat",
                engine_status=self.status.value,
                task_status=self.task_status,
                **self._window_health_payload(window),
            )
        elif command_type == "enable_window_layout":
            self._window_layout_enabled = True
            await self._ensure_window_style(self.context.window.find_window())
        elif command_type == "start_task":
            name = str(command.get("task", "login_lobby"))
            await self._start_task_command(name, request_id)
        elif command_type == "start_tasks":
            names = command.get("tasks")
            if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
                await self.emit("error", code="TASK_UNKNOWN", message="Expected a nonempty task list", recoverable=True, details={})
            elif any(name not in self._task_factories() for name in names):
                await self.emit("error", code="TASK_UNKNOWN", message="Unknown task in queue", recoverable=True, details={})
            elif self._task_runner and not self._task_runner.done():
                if self.status in (EngineStatus.RUNNING, EngineStatus.PAUSED):
                    await self.emit("error", code="TASK_ALREADY_RUNNING",
                                    message=f"A task is already running: {names[0]}",
                                    recoverable=True, details={})
                else:
                    await self._clear_stale_runner(self._task_runner)
                    if await self._preflight(request_id, for_start=True, task_name=names[0]):
                        self._task_queue = names[1:]
                        await self._start_task(names[0], preserve_queue=True)
            elif await self._preflight(request_id, for_start=True, task_name=names[0]):
                self._task_queue = names[1:]
                await self._start_task(names[0], preserve_queue=True)
            else:
                # Desktop-clone auto-start fires as soon as the game window
                # exists, which can be before the client finishes initializing.
                # Give an unresponsive/new window a bounded retry instead of
                # dropping the auto-start request permanently.
                if self._last_preflight_code in {"window_unresponsive", "window_missing", "window_minimized"}:
                    self._schedule_start_retry(names, request_id)
        elif command_type == "pause_task" and self._task_control:
            self._task_control.pause()
            self.status, self.task_status = EngineStatus.PAUSED, "paused"
            self._relative.force_off()
            message = await self._release_inputs()
            await self.emit("task_paused", task_id=self._active_task_id,
                            reason="input_failed" if message else "user_paused", message=message)
        elif command_type == "resume_task" and self._task_control:
            self._task_control.resume()
            self.status, self.task_status = EngineStatus.RUNNING, "running"
            await self.emit("task_resumed", task_id=self._active_task_id)
        elif command_type == "stop_task":
            self._gate.request_stop(SOURCE_UI)
            await self._stop_task(TaskFinishReason.USER_STOPPED)
        elif command_type == "child_stop":
            # Stop propagated from the main UI through the child IVA stop
            # channel. Stop the task, release inputs, then exit this engine.
            self._gate.request_stop(SOURCE_IPC)
            await self._stop_task(TaskFinishReason.USER_STOPPED)
            self._shutdown.set()
        elif command_type == "detect_window":
            await self._detect_window(request_id)
        elif command_type == "task_preflight":
            task_name = command.get("task") if isinstance(command.get("task"), str) else None
            await self._preflight(request_id, task_name=task_name)
        elif command_type == "capture_frame":
            await self._capture_frame(request_id)
        elif command_type == "test_template":
            await self._test_template(command, request_id)
        elif command_type == "input_test":
            await self._input_test(command, request_id)
        elif command_type == "reload_settings":
            await self._reload_settings(command)
        elif command_type == "shutdown":
            self._shutdown.set()

    def _schedule_start_retry(self, names: list[str], request_id: str | None) -> None:
        if self._pending_start_task and not self._pending_start_task.done():
            self._pending_start_task.cancel()
        self._pending_start_task = asyncio.create_task(
            self._retry_start_tasks(names, request_id),
            name="start-tasks-retry",
        )

    async def _retry_start_tasks(self, names: list[str], request_id: str | None) -> None:
        """Wait briefly for a new game window, then retry the preflight.

        The caller has already emitted one task_preflight event; subsequent
        attempts are silent unless they succeed, so the UI is not spammed.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 60.0
        try:
            while not self._shutdown.is_set() and loop.time() < deadline:
                await asyncio.sleep(1.5)
                if self._task_runner and not self._task_runner.done():
                    return
                window = self.context.window.find_window()
                if window is None or not window.is_responding or window.is_minimized:
                    continue
                if await self._preflight(None, for_start=True, task_name=names[0]):
                    self._task_queue = names[1:]
                    await self._start_task(names[0], preserve_queue=True)
                    return
                if self._last_preflight_code not in {
                    "window_unresponsive", "window_missing", "window_minimized",
                }:
                    return
        except asyncio.CancelledError:
            raise

    async def _reload_settings(self, command: dict) -> None:
        settings = command.get("settings")
        if not isinstance(settings, dict):
            await self.emit(
                "error",
                code="CONFIG_INVALID",
                message="Settings must be an object",
                recoverable=True,
                details={},
            )
            return
        try:
            config = parse_config(settings)
        except ValueError as error:
            await self.emit(
                "error",
                code="CONFIG_INVALID",
                message=str(error),
                recoverable=True,
                details={},
            )
            return

        previous = self.config
        self.config = config
        self.context.config = config
        self.context.capture.retain_last_frame = config.debug.get("save_failure_screenshots", True) is True
        if not self.context.capture.retain_last_frame:
            self.context.capture.last_frame = None
        self.context.window.config = config.window
        self.context.input.position_jitter_px = config.automation.click_position_jitter_px
        self.context.input.click_duration_jitter_ms = config.automation.click_duration_jitter_ms
        self.context.memory_guard.enabled = config.memory_protection
        self.context.state_history = StateHistory(config.vision.state_confirmation_count)

        if previous.capture != config.capture or previous.overlay != config.overlay:
            self.context.capture.close()
            self.context.capture.config = config.capture
            self.context.capture.overlay_mode = config.overlay.mode
            self.context.capture.last_error = None

        await self.emit("settings_reloaded", level="info", source="settings")

    async def _preflight(self, request_id=None, for_start=False, task_name=None):
        window = self.context.window.find_window()
        code = "ready"
        warnings = []
        forced_layout = False
        if window is None:
            code = "window_missing"
        elif not window.is_responding:
            code = "window_unresponsive"
        else:
            await self._ensure_window_style(window)
            window = self.context.window.find_window()
            if window is not None and for_start and task_name == "journal":
                target = self.config.window.resolution
                if f"{window.client_rect.width}x{window.client_rect.height}" != target:
                    # The game can restore a caption when it is focused, leaving
                    # a 1920x1061 client under a 1920x1080 outer window. Apply the
                    # reversible layout before the hard resolution gate, then
                    # re-read the window instead of rejecting a repairable state.
                    forced_layout = True
                    await self._ensure_window_style(window, force=True)
                    window = self.context.window.find_window()
            if window is None:
                code = "window_missing"
            elif window.is_minimized:
                code = "window_minimized"
            else:
                if self.config.window.resolution.strip().lower() not in {"auto", "native", "detect"} and (
                    f"{window.client_rect.width}x{window.client_rect.height}"
                    != self.config.window.resolution
                ):
                    warnings.append("resolution_differs")
                if not window.is_foreground:
                    warnings.append("window_not_foreground")
                journal_code = None
                if task_name == "journal":
                    journal_code = await self._journal_preflight(window, request_id)
                if journal_code:
                    code = journal_code
                else:
                    try:
                        frame = self.context.capture.capture(window.client_rect, window.hwnd)
                        if frame.width <= 0 or frame.height <= 0:
                            raise ValueError("Empty captured frame")
                        self.context.metrics.screenshots += 1
                    except Exception:
                        code = "capture_failed"
        if forced_layout and code != "ready":
            await self._restore_window_style()
        self._last_preflight_code = code
        await self.emit("task_preflight", ok=code == "ready", code=code, warnings=warnings,
                        request_id=request_id, for_start=for_start, **self._window_health_payload(window))
        return code == "ready"

    async def _journal_preflight(self, window: WindowInfo, request_id=None) -> str | None:
        """IDV-auto hard gates: UIPI elevation and the 1920x1080 calibration grid."""
        admin = _is_engine_admin()
        game_elevated = _process_elevated(window.process_id)
        if not admin and game_elevated is not False:
            message = (
                "第五人格客户端以管理员权限运行，而助手当前不是管理员；"
                "Windows 的 UIPI 会静默丢弃 SendInput，自动操作不会生效。"
                "请关闭助手，右键选择“以管理员身份运行”后重试。"
            )
            await self.emit(
                "error", code=ErrorCode.ELEVATION_REQUIRED.value, message=message,
                recoverable=False, request_id=request_id,
                details={
                    "engine_admin": admin,
                    "game_process_elevated": game_elevated,
                    "game_process": window.process_name,
                    "pid": window.process_id,
                })
            return "elevation_required"
        resolution = self.config.window.resolution
        actual = f"{window.client_rect.width}x{window.client_rect.height}"
        if resolution != "1920x1080" or actual != "1920x1080":
            message = (
                f"加页手记路由依赖 1920x1080 的客户端坐标网格；"
                f"当前配置 {resolution}、实际 {actual}。"
                "请在设置中把分辨率改为 1920x1080 并确保游戏窗口使用该客户区后重试。"
            )
            await self.emit(
                "error", code=ErrorCode.RESOLUTION_UNSUPPORTED.value, message=message,
                recoverable=False, request_id=request_id,
                details={"configured": resolution, "actual": actual})
            return "resolution_unsupported"
        return None

    async def _record_failure(self, reason):
        if self.config.debug.get("save_failure_screenshots", True) is not True:
            return
        capture = self.context.capture
        frame = getattr(capture, "last_frame", None)
        if frame is None or frame.source != "wgc":
            await self.emit("failure_capture", saved=False, reason="no_recent_frame", task_id=self._active_task_id)
            return
        try:
            import os
            directory = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "IdentityV-Assistant/debug/failures"
            captured_at = capture.last_frame_at
            path = await asyncio.to_thread(save_failure_image, frame.image, captured_at, directory)
            await self.emit("failure_capture", saved=True, path=str(path), task_id=self._active_task_id,
                            reason=reason.value, captured_at=captured_at.isoformat(),
                            message="Saved the most recent successful frame, which may predate the failure")
        except Exception:
            await self.emit("failure_capture", saved=False, reason="save_failed", task_id=self._active_task_id)

    async def _detect_window(self, request_id: str | None = None) -> None:
        window = self.context.window.find_window()
        if window is None:
            await self.emit(
                "window_diagnostics",
                found=False,
                hwnd=None,
                title=None,
                process_id=None,
                process_name=None,
                class_name=None,
                client_rect=None,
                dpi_scale=None,
                is_minimized=None,
                is_foreground=None,
                match_reasons=[],
                capture_backend=self.context.capture.backend_name,
                capture_backend_configured=self.config.capture.backend,
                capture_last_error=self.context.capture.last_error,
                request_id=request_id,
            )
            await self.emit("error", code=ErrorCode.WINDOW_NOT_FOUND.value, message="Configured game window was not found", recoverable=True, details={"process_names": self.config.window.process_names, "title_contains": self.config.window.title_contains, "class_names": self.config.window.class_names}, request_id=request_id)
            return
        await self.emit("window_diagnostics", **self._window_payload(window, request_id))

    async def _capture_frame(self, request_id: str | None = None) -> None:
        window = self.context.window.find_window()
        if window is None:
            await self.emit("error", code=ErrorCode.WINDOW_NOT_FOUND.value, message="Cannot capture before the configured game window is found", recoverable=True, details={"operation": "capture_frame"}, request_id=request_id)
            return
        if window.is_minimized:
            await self.emit("window_diagnostics", **self._window_payload(window, request_id))
            await self.emit("error", code=ErrorCode.WINDOW_INVALID.value, message="Cannot capture a minimized game window", recoverable=True, details={"hwnd": window.hwnd, "operation": "capture_frame"}, request_id=request_id)
            return
        started = perf_counter()
        try:
            await self._protect_memory()
            frame = self.context.capture.capture(window.client_rect, window.hwnd)
            self.context.metrics.screenshots += 1
            captured_at = datetime.now(timezone.utc)
            path = self._save_debug_frame(frame.image, captured_at)
        except Exception as error:
            await self.emit("window_diagnostics", **self._window_payload(window, request_id))
            await self.emit("error", code=ErrorCode.CAPTURE_FAILED.value, message=str(error), recoverable=True, details={"hwnd": window.hwnd, "region": self._rect_payload(window.client_rect), "capture_backend_configured": self.config.capture.backend, "capture_backend_active": self.context.capture.backend_name, "capture_last_error": self.context.capture.last_error}, request_id=request_id)
            return
        await self.emit("window_diagnostics", **self._window_payload(window, request_id))
        await self.emit(
            "debug_frame",
            path=str(path),
            width=frame.width,
            height=frame.height,
            state=self.context.state_history.current.value,
            source=frame.source,
            captured_at=captured_at.isoformat(),
            capture_ms=round((perf_counter() - started) * 1000, 2),
            file_size=path.stat().st_size,
            region=self._rect_payload(window.client_rect),
            hwnd=window.hwnd,
            request_id=request_id,
        )

    @staticmethod
    def _rect_payload(rect: Rect) -> dict[str, int]:
        return {"left": rect.left, "top": rect.top, "width": rect.width, "height": rect.height}

    def _window_payload(self, window: WindowInfo, request_id: str | None = None) -> dict[str, object]:
        return {
            "found": True,
            "hwnd": window.hwnd,
            "title": window.title,
            "process_id": window.process_id,
            "process_name": window.process_name,
            "class_name": window.class_name,
            "client_rect": self._rect_payload(window.client_rect),
            "dpi_scale": window.dpi_scale,
            "is_minimized": window.is_minimized,
            "is_foreground": window.is_foreground,
            "is_responding": window.is_responding,
            "match_reasons": window.match_reasons,
            "capture_backend": self.context.capture.backend_name,
            "capture_backend_configured": self.config.capture.backend,
            "capture_last_error": self.context.capture.last_error,
            "request_id": request_id,
        }

    def _window_health_payload(self, window: WindowInfo | None) -> dict[str, object]:
        if window is None:
            return {
                "window_status": "closed",
                "found": False,
                "hwnd": None,
                "process_id": None,
                "is_minimized": None,
                "is_responding": None,
            }
        status = (
            "unresponsive"
            if not window.is_responding
            else "minimized"
            if window.is_minimized
            else "ready"
        )
        return {
            "window_status": status,
            "found": True,
            "hwnd": window.hwnd,
            "title": window.title,
            "process_id": window.process_id,
            "process_name": window.process_name,
            "class_name": window.class_name,
            "client_rect": self._rect_payload(window.client_rect),
            "dpi_scale": window.dpi_scale,
            "is_minimized": window.is_minimized,
            "is_foreground": window.is_foreground,
            "is_responding": window.is_responding,
            "match_reasons": window.match_reasons,
            "capture_backend": self.context.capture.backend_name,
            "capture_backend_configured": self.config.capture.backend,
            "capture_last_error": self.context.capture.last_error,
        }

    async def _test_template(self, command: dict[str, Any], request_id: str | None = None) -> None:
        template_value = command.get("template")
        if not isinstance(template_value, str) or not template_value:
            await self.emit("error", code=ErrorCode.TEMPLATE_NOT_FOUND.value, message="A template path is required", recoverable=True, details={}, request_id=request_id)
            return
        template_root = resource_root() / "assets" / "templates"
        template_path = (template_root / template_value).resolve()
        if not template_path.is_relative_to(template_root.resolve()) or not template_path.is_file():
            await self.emit("error", code=ErrorCode.TEMPLATE_NOT_FOUND.value, message="Template must be an existing file under assets/templates", recoverable=True, details={"template": template_value}, request_id=request_id)
            return
        window = self.context.window.find_window()
        if window is None:
            await self.emit("error", code=ErrorCode.WINDOW_NOT_FOUND.value, message="Cannot test a template before the configured game window is found", recoverable=True, details={"operation": "test_template"}, request_id=request_id)
            return
        if window.is_minimized:
            await self.emit("window_diagnostics", **self._window_payload(window, request_id))
            await self.emit("error", code=ErrorCode.WINDOW_INVALID.value, message="Cannot test a template against a minimized game window", recoverable=True, details={"hwnd": window.hwnd, "operation": "test_template"}, request_id=request_id)
            return
        try:
            import cv2
            from vision.template_matcher import TemplateMatcher
            await self._protect_memory()
            frame = self.context.capture.capture(window.client_rect, window.hwnd)
            self.context.metrics.screenshots += 1
            template = cv2.imread(str(template_path), cv2.IMREAD_UNCHANGED)
            match = TemplateMatcher().match(frame.image, template, self.config.vision.template_threshold)
        except Exception as error:
            await self.emit("error", code=ErrorCode.CAPTURE_FAILED.value, message=str(error), recoverable=True, details={"template": template_value, "hwnd": window.hwnd, "region": self._rect_payload(window.client_rect), "capture_backend_active": self.context.capture.backend_name}, request_id=request_id)
            return
        await self.emit("window_diagnostics", **self._window_payload(window, request_id))
        await self.emit("template_match", template=template_value, found=match.found, confidence=match.confidence, bbox=match.bbox, threshold=self.config.vision.template_threshold, request_id=request_id)

    async def _protect_memory(self) -> None:
        percent = self.context.memory_guard.protect()
        if percent is None:
            return
        under_pressure = percent > self.context.memory_guard.threshold_percent
        if under_pressure and not self._memory_pressure:
            await self.emit(
                "log",
                level="warning",
                source="memory",
                message=f"System memory usage reached {percent:.1f}%; unused caches were released",
                data={"important": True, "memory_percent": percent},
            )
        self._memory_pressure = under_pressure

    async def _input_test(self, command: dict[str, Any], request_id: str | None = None) -> None:
        action = command.get("action")
        if not isinstance(action, dict):
            await self.emit("error", code=ErrorCode.INPUT_FAILED.value, message="input_test action must be an object", recoverable=True, details={}, request_id=request_id)
            return
        if action.get("type") == "set_enabled":
            self._developer_input_enabled = bool(action.get("enabled"))
            await self.emit("planned_action", action="input_test_enabled", input="none", target=None, enabled=self._developer_input_enabled, request_id=request_id)
            return
        if not self._developer_input_enabled:
            await self.emit("error", code=ErrorCode.INPUT_FAILED.value, message="Developer input test mode is disabled", recoverable=True, details={}, request_id=request_id)
            return
        if self._task_runner and not self._task_runner.done():
            await self.emit("error", code=ErrorCode.INPUT_FAILED.value, message="Stop the active task before testing input", recoverable=True, details={}, request_id=request_id)
            return
        try:
            if isinstance(getattr(self.context.input, "backend", None), WindowsClientInput):
                self.context.window.find_window()
                self.context.window.bring_to_front()
            if action.get("type") == "click":
                window = self.context.window.find_window()
                if window is None:
                    raise RuntimeError("Configured game window was not found")
                reference = Point(int(action["x"]), int(action["y"]))
                point = CoordinateSpace().to_client(reference, window.client_rect)
                screen = Point(window.client_rect.left + point.x, window.client_rect.top + point.y)
                self.context.input.click(point)
                await self.emit("planned_action", action="input_test_click", input="click", target={"x": point.x, "y": point.y, "screen_x": screen.x, "screen_y": screen.y, "reference_x": reference.x, "reference_y": reference.y, "hwnd": window.hwnd}, request_id=request_id)
            elif action.get("type") == "press":
                key = str(action["key"])
                self.context.input.press(key)
                await self.emit("planned_action", action="input_test_press", input="key", target={"key": key}, request_id=request_id)
            else:
                raise ValueError("input_test supports click and press actions")
        except Exception as error:
            await self.emit("error", code=ErrorCode.INPUT_FAILED.value, message=str(error), recoverable=True, details={}, request_id=request_id)
            await self._release_inputs()

    def _save_debug_frame(self, image: Any, captured_at: datetime) -> Path:
        import cv2

        capture_id = f"{captured_at:%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}"
        import os

        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share"))
        path = root / "IdentityV-Assistant" / "debug" / "captures" / f"{capture_id}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(path), image):
            raise RuntimeError("could not save debug frame")
        return path

    @staticmethod
    def _task_factories() -> dict[str, type[AutomationTask]]:
        return {
            "login_lobby": LoginLobbyTask,
            "blackjack": BlackjackTask,
            "hunter_match": HunterMatchTask,
            "hunter_rank": HunterRankTask,
            "hide_seek": HideSeekTask,
            "journal": JournalTask,
            "battle_claim": BattleClaimTask,
        }

    async def _start_task_command(self, task_name: str, request_id: str | None = None) -> None:
        """Explicit start path: unknown, busy, stale runner, or preflight then start."""
        if task_name not in self._task_factories():
            await self.emit("error", code="TASK_UNKNOWN", message=f"Unknown task: {task_name}",
                            recoverable=True, details={}, request_id=request_id)
            return
        runner = self._task_runner
        if runner is not None and not runner.done():
            if self.status in (EngineStatus.RUNNING, EngineStatus.PAUSED):
                await self.emit("error", code="TASK_ALREADY_RUNNING",
                                message=f"A task is already running: {task_name}",
                                recoverable=True, details={}, request_id=request_id)
                return
            # The engine reported idle while a coroutine is still alive: a stale
            # runner from an earlier session must not block the new start.
            await self._clear_stale_runner(runner)
        if await self._preflight(request_id, for_start=True, task_name=task_name):
            await self._start_task(task_name)

    async def _clear_stale_runner(self, runner: asyncio.Task[None]) -> None:
        logger.warning(
            "Clearing stale task runner: engine status is %s while %s is still alive",
            self.status.value, self._active_task_id or "a task",
        )
        self._task_queue.clear()
        if self._task_control:
            self._task_control.cancel()
        runner.cancel()
        _, pending = await asyncio.wait({runner}, timeout=_STALE_RUNNER_TIMEOUT_SECONDS)
        if pending:
            logger.warning("Stale task runner did not stop within %ss; detaching it",
                           _STALE_RUNNER_TIMEOUT_SECONDS)
        else:
            with suppress(asyncio.CancelledError, Exception):
                runner.result()
        self._task_runner = None
        self._task_control = None
        self._active_task_id = None
        self.status, self.task_status = EngineStatus.IDLE, "idle"
        if self._window_layout_enabled:
            self._window_layout_enabled = False
            await self._restore_window_style()

    def _parent_present(self) -> bool:
        """Reject start when the owning IVA/host is absent and required.

        Gated by ``IVA_REQUIRE_PARENT_PID=1`` so ordinary local runs are not
        affected; child-session / watchdog deployments turn the guard on.
        """
        if os.environ.get("IVA_REQUIRE_PARENT_PID") != "1":
            return True
        pid = self._gate.parent_pid
        return pid is not None and self._gate.parent_alive()

    async def _start_task(self, task_name: str, preserve_queue: bool = False) -> None:
        if not self._parent_present():
            await self.emit(
                "error", code="TASK_PARENT_MISSING",
                message="父进程（IVA/host）不存在，拒绝启动任务",
                recoverable=False, details={"parent_pid": self._gate.parent_pid},
            )
            return
        if self._task_runner and not self._task_runner.done():
            await self.emit("error", code="TASK_ALREADY_RUNNING",
                            message=f"A task is already running: {task_name}",
                            recoverable=True, details={})
            return
        factories = self._task_factories()
        if task_name not in factories:
            await self.emit("error", code="TASK_UNKNOWN", message=f"Unknown task: {task_name}", recoverable=True, details={})
            return
        if self._gate.stopped():
            previous_source = self._gate.stop_source()
            if self._gate.reset_for_new_task():
                await self.emit(
                    "log",
                    level="info",
                    source="input.gate",
                    message=(
                        f"新任务启动：输入闸已从上一轮的停止态复位（原停止源={previous_source}）"
                    ),
                    data={"important": True, "previous_stop_source": previous_source},
                )
            else:
                await self.emit(
                    "error", code="TASK_GATE_STOPPED",
                    message=f"输入闸已因 {previous_source} 停止，拒绝启动任务",
                    recoverable=True, details={"stop_source": previous_source},
                )
                return
        if not preserve_queue:
            self._task_queue.clear()
        self._task_control = TaskControl()
        self._active_task_id = task_name
        self._window_layout_enabled = True
        self.status, self.task_status = EngineStatus.RUNNING, "running"
        await self.emit("task_started", task_id=task_name)
        self._task_runner = asyncio.create_task(self._run_task(factories[task_name]()))

    async def _run_task(self, task: AutomationTask) -> None:
        control = self._task_control or TaskControl()
        while True:
            message = None
            reason = TaskFinishReason.ENGINE_ERROR
            try:
                await self._ensure_window_style(self.context.window.find_window())
                reason = await task.run(self.context, control)
            except asyncio.CancelledError:
                # Runner cancellation (stop_task) is a user stop, never an engine
                # crash; re-raise so the runner unwinds, control.cancelled below
                # still pins the reported reason to USER_STOPPED.
                reason = TaskFinishReason.USER_STOPPED
                raise
            except Exception as error:
                message = str(error)
                await self.writer.send(event("error", code=ErrorCode.ENGINE_CRASHED.value,
                                             message=message, recoverable=False, details={}))
                reason = TaskFinishReason.ENGINE_ERROR
            finally:
                release_error = await self._release_inputs()
                if release_error:
                    message = release_error
                    if reason != TaskFinishReason.WINDOW_RECOVERY_TIMEOUT:
                        reason = TaskFinishReason.ENGINE_ERROR
            if control.cancelled.is_set():
                reason = TaskFinishReason.USER_STOPPED
            if reason not in (TaskFinishReason.COMPLETED, TaskFinishReason.USER_STOPPED):
                await self._record_failure(reason)
            if control.cancelled.is_set():
                reason = TaskFinishReason.USER_STOPPED
            if reason in (
                TaskFinishReason.COMPLETED,
                TaskFinishReason.USER_STOPPED,
                TaskFinishReason.WINDOW_RECOVERY_TIMEOUT,
            ):
                break
            # A task that returned normally can still carry a structured failure
            # (e.g. journal's stored FSM exception).  Prefer that message over the
            # bare reason label so pause_message is never a traceback-less
            # "engine_error" when the real cause is available.
            task_message = getattr(task, "last_error_message", None)
            task_traceback = getattr(task, "last_error_traceback", None)
            pause_message = message or task_message or reason.value
            pause_details: dict[str, Any] = {"source": self._active_task_id}
            if task_traceback:
                pause_details["traceback"] = task_traceback
            control.pause()
            self.status, self.task_status = EngineStatus.PAUSED, "paused"
            self._relative.force_off()
            await self.emit("task_paused", task_id=self._active_task_id,
                            reason=reason.value, message=pause_message,
                            details=pause_details)
            await control.wait_if_paused()
            if control.cancelled.is_set():
                reason = TaskFinishReason.USER_STOPPED
                break
            # Re-enter the screen router, retaining the completed loop count.
            cycles = getattr(task, "cycles", None)
            task = type(task)()
            if cycles is not None:
                task.cycles = cycles
        self.status, self.task_status = EngineStatus.IDLE, "idle"
        await self.emit("task_finished", reason=reason.value, stats=self.context.metrics.snapshot())
        if reason == TaskFinishReason.COMPLETED and self._task_queue:
            next_name = self._task_queue.pop(0)
            self._task_control = TaskControl()
            self._active_task_id = next_name
            self.status, self.task_status = EngineStatus.RUNNING, "running"
            await self.emit("task_started", task_id=next_name)
            self._task_runner = asyncio.create_task(self._run_task(self._task_factories()[next_name]()))
        else:
            self._task_queue.clear()
            self._task_control = None
            self._active_task_id = None
            # Idle must not keep the automation layout (docs/adr/0001); a
            # queued handoff above keeps it active for the next task.
            self._window_layout_enabled = False
            await self._restore_window_style()

    async def _release_inputs(self) -> str | None:
        try:
            self.context.input.release_all()
        except Exception as error:
            message = f"Could not release task inputs: {error}"
            await self.writer.send(event("error", code=ErrorCode.INPUT_FAILED.value,
                                         message=message, recoverable=False, details={}))
            return message
        return None

    def _on_parent_lost(self, source: str) -> None:
        """Watchdog callback (runs on the watchdog thread).

        Unified stop order: ``release_all()`` → relative mouse off → stop the
        FSM → exit. The engine must not keep sending input after its parent
        IVA / host is gone.
        """
        try:
            self.context.input.release_all()
        except Exception:
            pass
        self._relative.force_off()
        self._shutdown.set()

    async def _drain_relative(self) -> None:
        """Flush queued relative-mouse requests to the NDJSON writer."""
        while self._relative_outbound:
            event = self._relative_outbound.pop(0)
            with suppress(Exception):
                await self.writer.send(event)

    async def _emit_lifecycle_summary(self) -> None:
        """One-line summary with PIDs, stop source, propagation and rejects."""
        snapshot = self._gate.snapshot()
        summary = {
            "engine_pid": snapshot["engine_pid"],
            "child_iva_pid": snapshot["parent_pid"],
            "stop_source": snapshot["stop_source"],
            "rejected_inputs": snapshot["rejected_inputs"],
            "turn_caps": snapshot["turn_caps"],
            "propagation": "local",
        }
        with suppress(Exception):
            await self.writer.send(event(
                "lifecycle_summary",
                **summary,
                message=(
                    f"引擎收尾：engine_pid={summary['engine_pid']} "
                    f"child_iva_pid={summary['child_iva_pid']} "
                    f"stop_source={summary['stop_source']} "
                    f"rejected_inputs={summary['rejected_inputs']} "
                    f"turn_caps={summary['turn_caps']}"
                ),
            ))

    async def _stop_task(self, reason: TaskFinishReason) -> None:
        self._task_queue.clear()
        if not self._task_runner or self._task_runner.done():
            return
        if self._task_control:
            self._task_control.cancel()
        with suppress(asyncio.CancelledError):
            await self._task_runner
        await self._release_inputs()
        self._relative.force_off()
        self.status, self.task_status = EngineStatus.IDLE, "idle"
        if not self._shutdown.is_set() and self._window_layout_enabled:
            # A task that returned normally already restored in _run_task; a
            # cancelled runner skips that block, so the user stop covers it.
            self._window_layout_enabled = False
            await self._restore_window_style()

