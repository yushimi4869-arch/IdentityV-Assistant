"""Relative-mouse mode controller for the engine side.

The RDP child session can run in relative-mouse mode (raw mouse deltas injected
into the remote session). That mode must be off by default and only turned on
briefly while the AI actually needs continuous camera turns.

Contract exposed to the IDV-auto FSM (``ctx.relative_mouse``)::

    enabled: bool = ctx.relative_mouse(True)   # idempotent, never raises
    ...
    ctx.relative_mouse(False)                  # always reset in `finally`

The engine adds a backstop: any exception / stop / thread-exit path forces the
mode off, and an enable request that stays on longer than
``AUTO_OFF_SECONDS`` with no newer request automatically falls back to off and
records a ``relative_mouse_auto_off`` event.

Outbound events are appended to an injected list; the async run loop drains
them through the NDJSON writer. This keeps the sync/threading paths free of
awaiting a coroutine.
"""

from __future__ import annotations

import threading
from time import monotonic
from typing import Optional

# Conservative staleness budget: relative mode auto-drops off after this long
# without a fresh enable request.
AUTO_OFF_SECONDS = 20.0


class RelativeMouseController:
    def __init__(self, outbound: list[dict]) -> None:
        self._outbound = outbound
        self._lock = threading.Lock()
        self._enabled = False
        self._last_enabled_at = 0.0
        self._auto_off: Optional[threading.Event] = None

    def set(self, enable: bool) -> bool:
        """Toggle relative mode. Returns False on send failure, never raises."""
        with self._lock:
            if enable:
                self._enabled = True
                self._last_enabled_at = monotonic()
                self._arm_auto_off()
                return self._send(True)
            self._enabled = False
            self._disarm_auto_off()
            return self._send(False)

    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def force_off(self) -> None:
        """Force relative mode off on any stop/exit/exception path."""
        with self._lock:
            was = self._enabled
            self._enabled = False
            self._disarm_auto_off()
        if was:
            self._send(False)

    # ── internals ───────────────────────────────────────────────────────────

    def _send(self, enabled: bool) -> bool:
        try:
            self._outbound.append({"type": "relative_mouse_request", "enabled": enabled})
            return True
        except Exception:
            return False

    def _arm_auto_off(self) -> None:
        self._disarm_auto_off()
        event = threading.Event()
        self._auto_off = event

        def worker() -> None:
            if event.wait(AUTO_OFF_SECONDS):
                return
            with self._lock:
                if not self._enabled:
                    return
                if monotonic() - self._last_enabled_at < AUTO_OFF_SECONDS:
                    return
                self._enabled = False
            self._send(False)
            try:
                self._outbound.append(
                    {"type": "relative_mouse_auto_off", "reason": "timeout"}
                )
            except Exception:
                pass

        threading.Thread(
            target=worker, name="relative-auto-off", daemon=True
        ).start()

    def _disarm_auto_off(self) -> None:
        if self._auto_off is not None:
            self._auto_off.set()
            self._auto_off = None

