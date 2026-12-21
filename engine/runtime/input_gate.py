"""Engine-side lifecycle hard gate.

This module owns the single source of truth for "may this engine still send
mouse/keyboard input?" It combines two independent conditions:

1. An explicit stop request (user stop, propagated IPC stop, watchdog trigger,
   or detected parent-process death).
2. The parent IVA / host process still being alive.

Every input entry point (controller and raw backend) consults the gate before
touching the system. A rejected input is counted and recorded so the log can
show how many inputs were blocked after stop, instead of silently swallowing
them.

The probe exposed to the IDV-auto FSM is ``ctx.task_stop_requested``: a
zero-argument callable returning ``bool``. The FSM reads it through
``getattr(ctx, "task_stop_requested", None)``; the attribute name must stay
exactly ``task_stop_requested``.
"""

from __future__ import annotations

import os
import threading
from collections import deque
from time import time
from typing import Callable, Deque, Optional, Tuple

# Per-tick relative-movement cap (pixels). A single turn tick must never be
# amplified beyond this; oversized deltas are trimmed, not scaled up.
DEFAULT_RELATIVE_CAP_PX = 120

# Stop-source labels surfaced in logs and summary events.
SOURCE_UI = "ui"
SOURCE_IPC = "IPC"
SOURCE_WATCHDOG = "watchdog"
SOURCE_PARENT_DEAD = "parent_dead"

_PROCESS_SYNCHRONIZE = 0x0010_0000
_WAIT_OBJECT_0 = 0x0000
_WAIT_TIMEOUT = 259
_MAX_REJECTION_RECORDS = 32


def _windows_process_alive(pid: int) -> bool:
    """Check a parent with ``OpenProcess(SYNCHRONIZE)`` + ``WaitForSingleObject``.

    A handle wait is more reliable than polling ``os.kill(pid, 0)``: it does
    not reuse a recycled PID and reports the real process state.
    """
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(_PROCESS_SYNCHRONIZE, False, pid)
    if not handle:
        # Access denied on an existing parent is treated as alive; only a
        # missing process (ERROR_INVALID_PARAMETER 87) means it is gone.
        return ctypes.get_last_error() != 87
    try:
        result = kernel32.WaitForSingleObject(handle, 0)
        return result != _WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def resolve_parent_pid(override: Optional[int] = None) -> Optional[int]:
    """Resolve the parent PID this engine should watchdog.

    ``IVA_PARENT_PID`` overrides the OS parent so a respawned/propagated stop
    channel can pin the owning IVA. Falls back to ``os.getppid()``.
    """
    if override is not None and override > 0:
        return override
    env_pid = os.environ.get("IVA_PARENT_PID")
    if env_pid and env_pid.isdigit():
        return int(env_pid)
    ppid = os.getppid()
    return ppid if ppid > 0 else None


class InputGate:
    """Stop flag + parent-alive check + rejected-input counter."""

    def __init__(
        self,
        parent_pid: Optional[int] = None,
        parent_alive_check: Optional[Callable[[int], bool]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._stop_source: Optional[str] = None
        self._rejected = 0
        self._records: Deque[dict[str, object]] = deque(maxlen=_MAX_REJECTION_RECORDS)
        self._parent_pid = resolve_parent_pid(parent_pid)
        self._parent_alive_check = parent_alive_check or _windows_process_alive
        self._cap_enabled = os.environ.get("IVA_RELATIVE_CAP_ENABLED", "1") != "0"
        cap_text = os.environ.get("IVA_RELATIVE_CAP_PX")
        self._cap_px = int(cap_text) if cap_text and cap_text.isdigit() else DEFAULT_RELATIVE_CAP_PX
        self._turn_caps = 0

    # ── state ──────────────────────────────────────────────────────────────

    def request_stop(self, source: str) -> None:
        """Record a stop request. The first source wins for reporting."""
        with self._lock:
            if not self._stopped:
                self._stopped = True
                self._stop_source = source
            else:
                # Keep the original source, but note a later redundant trigger.
                self._records.append(
                    {"at": time(), "channel": "gate", "reason": f"redundant:{source}"}
                )

    def stopped(self) -> bool:
        """Zero-arg probe used as ``ctx.task_stop_requested``."""
        with self._lock:
            return self._stopped

    def stop_source(self) -> Optional[str]:
        with self._lock:
            return self._stop_source

    def reset_for_new_task(self) -> bool:
        """Clear a UI-initiated per-task stop when a new task starts.

        ``stop_task`` from the UI only ends the current task; the engine stays
        alive and the user may run another task in the same process.  Only a
        stop whose first source is ``SOURCE_UI`` may be re-armed here.
        Watchdog / parent-dead / IPC (``child_stop``) stops are terminal for
        this engine process and stay latched, so the gate never re-opens by
        accident.  Rejection counters and records are kept for diagnostics.
        Returns ``True`` when the stop latch was cleared.
        """
        with self._lock:
            if not self._stopped or self._stop_source != SOURCE_UI:
                return False
            self._stopped = False
            self._stop_source = None
            return True

    @property
    def parent_pid(self) -> Optional[int]:
        return self._parent_pid

    def parent_alive(self) -> bool:
        if self._parent_pid is None:
            # No parent to watchdog: do not block inputs on an unknown parent.
            return True
        try:
            return bool(self._parent_alive_check(self._parent_pid))
        except OSError:
            return False

    def admissible(self) -> Tuple[bool, str]:
        """Return ``(ok, reason)``; reason is empty when input may proceed."""
        if self.stopped():
            return False, f"stopped:{self._stop_source or 'unknown'}"
        if not self.parent_alive():
            self.request_stop(SOURCE_PARENT_DEAD)
            return False, f"stopped:{SOURCE_PARENT_DEAD}"
        return True, ""

    # ── rejection accounting ─────────────────────────────────────────────────

    def reject(self, channel: str) -> bool:
        """Record a rejected input and return ``True`` when it was blocked."""
        with self._lock:
            self._rejected += 1
            reason = f"stopped:{self._stop_source or 'unknown'}"
            self._records.append(
                {
                    "at": time(),
                    "channel": "input_rejected_stop",
                    "target_channel": channel,
                    "reason": reason,
                    "pid": os.getpid(),
                }
            )
        return True

    def rejected_count(self) -> int:
        with self._lock:
            return self._rejected

    def recent_rejections(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._records)

    # ── relative-movement cap ───────────────────────────────────────────────

    def relative_cap_enabled(self) -> bool:
        return self._cap_enabled

    def relative_cap_px(self) -> int:
        return self._cap_px

    def clamp_relative(self, dx: int, dy: int) -> Tuple[int, int, bool]:
        """Clamp a tick to the cap. Return ``(dx, dy, clamped)``."""
        if not self._cap_enabled:
            return dx, dy, False
        cap = self._cap_px
        tx = max(-cap, min(cap, dx))
        ty = max(-cap, min(cap, dy))
        return tx, ty, (tx != dx or ty != dy)

    def record_turn_cap(self, original: Tuple[int, int], trimmed: Tuple[int, int]) -> None:
        with self._lock:
            self._turn_caps += 1
            self._records.append(
                {
                    "at": time(),
                    "channel": "turn_cap",
                    "original": list(original),
                    "trimmed": list(trimmed),
                    "pid": os.getpid(),
                }
            )

    def turn_cap_count(self) -> int:
        with self._lock:
            return self._turn_caps

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "engine_pid": os.getpid(),
                "parent_pid": self._parent_pid,
                "stopped": self._stopped,
                "stop_source": self._stop_source,
                "rejected_inputs": self._rejected,
                "turn_caps": self._turn_caps,
                "recent": list(self._records),
            }

