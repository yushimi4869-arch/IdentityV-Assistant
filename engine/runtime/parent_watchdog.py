"""Parent-process watchdog for the engine.

Watches the owning IVA / host process. When it dies the watchdog first asks
the engine to release all held inputs, then signals shutdown. The engine must
not keep sending input after its parent is gone.

Channel/heartbeat staleness is monitored on the Rust supervisor side
(``heartbeat_timeout_seconds``); this engine-side watchdog owns the
parent-process death trigger, which is the condition a heartbeat alone cannot
prove. The release + shutdown callback is supplied by the engine, so the loop
itself stays offline-testable with a fake process check.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from runtime.input_gate import InputGate, SOURCE_PARENT_DEAD

# Parent handle poll interval. Short enough to notice death promptly; the
# per-tick OpenProcess cost is negligible.
POLL_INTERVAL_SECONDS = 0.3


class ParentWatchdog:
    def __init__(
        self,
        gate: InputGate,
        on_lost: Callable[[str], None],
        interval: float = POLL_INTERVAL_SECONDS,
        parent_alive_check: Optional[Callable[[int], bool]] = None,
    ) -> None:
        self._gate = gate
        self._on_lost = on_lost
        self._interval = interval
        self._check = parent_alive_check
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lost_source: Optional[str] = None

    @property
    def lost_source(self) -> Optional[str]:
        return self._lost_source

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="parent-watchdog", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval * 2)

    def _parent_alive(self) -> bool:
        if self._check is not None:
            return bool(self._check(self._gate.parent_pid))
        return self._gate.parent_alive()

    def _run(self) -> None:
        while not self._stop.is_set():
            alive = True
            try:
                alive = self._parent_alive()
            except OSError:
                alive = False

            if not alive:
                self._trigger(SOURCE_PARENT_DEAD)
                return

            if self._stop.wait(self._interval):
                return

    def _trigger(self, source: str) -> None:
        self._lost_source = source
        self._gate.request_stop(source)
        try:
            self._on_lost(source)
        except Exception:
            # The shutdown path must not be aborted by a release/notify error.
            pass
        self._stop.set()

