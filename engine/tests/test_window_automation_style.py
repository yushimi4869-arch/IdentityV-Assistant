from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.engine import AutomationEngine
from config.schema import EngineConfig, WindowConfig
from core.enums import TaskFinishReason
from core.models import Rect
from window.base import WindowInfo
from window.windows import WindowsWindowManager


def test_window_manager_delegates_current_options_and_restoration():
    calls = []
    manager = object.__new__(WindowsWindowManager)
    manager.config = WindowConfig()
    manager.current_hwnd = lambda: 42
    manager._style_controller = SimpleNamespace(
        apply=lambda hwnd, resolution, position, borderless=True, always_on_top=True: calls.append(
            (hwnd, resolution, position, borderless, always_on_top)) or True,
        restore=lambda: calls.append('restore') or True,
    )
    assert manager.apply_automation_style()
    manager.config = WindowConfig(resolution='1280x720', position='bottom_left')
    assert manager.apply_automation_style()
    assert manager.restore_automation_style()
    manager.config = WindowConfig(borderless_layout=True, always_on_top=False)
    assert manager.apply_automation_style()
    assert calls == [
        (42, '1600x900', 'top_right', False, True),
        (42, '1280x720', 'bottom_left', False, True),
        'restore',
        (42, '1600x900', 'top_right', True, False),
    ]
    manager.config = WindowConfig(always_on_top=False)
    assert manager.apply_automation_style(always_on_top=True)
    assert calls[-1] == (42, '1600x900', 'top_right', False, True)
    manager.current_hwnd = lambda: None
    assert not manager.apply_automation_style()
    assert len(calls) == 5


def test_child_session_env_forces_borderless_1920x1080_top_left_and_d006_opt_out(monkeypatch):
    calls = []
    manager = object.__new__(WindowsWindowManager)
    manager.config = WindowConfig(resolution="1600x900", position="top_right", borderless_layout=False, always_on_top=False)
    manager.current_hwnd = lambda: 42
    manager._style_controller = SimpleNamespace(
        apply=lambda hwnd, resolution, position, borderless=True, always_on_top=True: calls.append(
            (hwnd, resolution, position, borderless, always_on_top)) or True,
    )
    monkeypatch.setenv("IVA_IN_CHILD_SESSION", "1")
    monkeypatch.delenv("IVA_CHILD_SESSION_FORCE_BORDERLESS", raising=False)
    assert manager.apply_automation_style()
    monkeypatch.setenv("IVA_CHILD_SESSION_FORCE_BORDERLESS", "0")
    assert manager.apply_automation_style()
    assert calls == [
        (42, "1920x1080", "top_left", True, False),
        (42, "1600x900", "top_right", False, False),
    ]


@pytest.mark.parametrize("start_mode", ["diagnostic", "engine", "task"])
def test_window_layout_requires_explicit_engine_or_task_start(start_mode: str) -> None:
    heartbeat = asyncio.Event()
    task_started = asyncio.Event()

    class Writer:
        async def send(self, message: dict) -> None:
            if message["type"] == "heartbeat":
                heartbeat.set()

    class Reader:
        async def messages(self):
            await heartbeat.wait()
            assert window.applied == 0
            if start_mode == "engine":
                yield {"type": "enable_window_layout"}
                assert window.applied >= 1
            if start_mode == "task":
                yield {"type": "start_task", "task": "login_lobby"}
                await task_started.wait()
            yield {"type": "shutdown"}

    class Task:
        async def run(self, ctx, control):
            assert window.applied >= 1
            task_started.set()
            await control.cancelled.wait()
            return TaskFinishReason.USER_STOPPED

    class Window:
        applied = 0
        restored = 0

        def find_window(self) -> WindowInfo:
            return WindowInfo(42, "Game", "Class", 1, Rect(0, 0, 1920, 1080), 1.0)

        def apply_automation_style(self, **_kwargs) -> bool:
            self.applied += 1
            return True

        def restore_automation_style(self) -> bool:
            self.restored += 1
            return True

    engine = AutomationEngine(EngineConfig())
    window = Window()
    engine.writer = Writer()
    engine.reader = Reader()
    engine.context.window = window
    engine.context.capture.capture = lambda *args: SimpleNamespace(width=1920, height=1080)
    engine.context.input = SimpleNamespace(release_all=lambda: None)
    engine._task_factories = lambda: {"login_lobby": Task}

    async def run():
        await asyncio.wait_for(engine.run(), timeout=1)

    asyncio.run(run())

    assert (window.applied > 0) == (start_mode != "diagnostic")
    assert window.restored == 1


def _fake_win32_2560x1600(*, client_size=(1280, 720), origin=(140, 120), topmost=False):
    c = SimpleNamespace(
        GWL_STYLE=-16, GWL_EXSTYLE=-20,
        WS_CAPTION=0x00C00000, WS_THICKFRAME=0x00040000, WS_BORDER=0x00800000,
        WS_MAXIMIZEBOX=0x00010000, WS_MINIMIZE=0x20000000, WS_MAXIMIZE=0x01000000,
        WS_EX_CLIENTEDGE=0x00000200, WS_EX_WINDOWEDGE=0x00000100,
        WS_EX_DLGMODALFRAME=0x00000001, WS_EX_STATICEDGE=0x00020000, WS_EX_TOPMOST=0x00000008,
        SW_RESTORE=9, SWP_FRAMECHANGED=0x0020, SWP_NOMOVE=0x0002,
        SWP_NOSIZE=0x0001, SWP_NOZORDER=0x0004, SWP_NOACTIVATE=0x0010, SWP_SHOWWINDOW=0x0040,
        HWND_TOPMOST=-1, HWND_NOTOPMOST=-2, MONITOR_DEFAULTTONEAREST=2,
    )

    class Native:
        def __init__(self):
            self.hwnd = 7
            self.frame = (16, 39)
            self.style = c.WS_CAPTION | c.WS_THICKFRAME | c.WS_MAXIMIZEBOX
            self.exstyle = c.WS_EX_CLIENTEDGE | c.WS_EX_WINDOWEDGE | (c.WS_EX_TOPMOST if topmost else 0)
            cw, ch = client_size
            self.rect = (origin[0], origin[1], origin[0] + cw + self.frame[0], origin[1] + ch + self.frame[1])
            self.work = (0, 0, 2560, 1600)
            self.mutations = []

        def IsWindow(self, hwnd):
            return hwnd == self.hwnd

        def GetWindowLong(self, _hwnd, index):
            return self.style if index == c.GWL_STYLE else self.exstyle

        def SetWindowLong(self, _hwnd, index, value):
            self.mutations.append(("style", index, value))
            if index == c.GWL_STYLE:
                self.style = value
            else:
                self.exstyle = value

        def GetWindowRect(self, _hwnd):
            return self.rect

        def GetClientRect(self, _hwnd):
            left, top, right, bottom = self.rect
            return (0, 0, right - left - self.frame[0], bottom - top - self.frame[1])

        def IsIconic(self, _hwnd):
            return False

        def ShowWindow(self, _hwnd, _command):
            return False

        def SetWindowPos(self, _hwnd, insert_after, x, y, width, height, flags):
            self.mutations.append(("position", insert_after, x, y, width, height, flags))
            left, top, right, bottom = self.rect
            if flags & c.SWP_NOSIZE:
                width, height = right - left, bottom - top
            if flags & c.SWP_NOMOVE:
                x, y = left, top
            self.rect = (x, y, x + width, y + height)
            if not flags & c.SWP_NOZORDER:
                if insert_after == c.HWND_TOPMOST:
                    self.exstyle |= c.WS_EX_TOPMOST
                elif insert_after == c.HWND_NOTOPMOST:
                    self.exstyle &= ~c.WS_EX_TOPMOST

        def MonitorFromWindow(self, _hwnd, _flags):
            return "nearest"

        def GetMonitorInfo(self, _monitor):
            return {"Work": self.work}

        def SetForegroundWindow(self, _hwnd):
            pass

    return Native(), c


@pytest.mark.parametrize("topmost", [True, False])
def test_unrestricted_always_on_top_false_clears_stale_topmost_without_moving(topmost: bool) -> None:
    from window.automation import WindowStyleController

    native, c = _fake_win32_2560x1600(client_size=(1920, 1080), origin=(140, 120), topmost=topmost)
    original_style = native.style
    original_rect = native.rect
    layout = WindowStyleController(gui=native, api=native, constants=c)

    assert layout.apply(7, "1920x1080", "unrestricted", borderless=False, always_on_top=False)
    assert native.style == original_style
    assert native.rect == original_rect
    assert not (native.exstyle & c.WS_EX_TOPMOST)
    pos_calls = [m for m in native.mutations if m[0] == "position"]
    if topmost:
        assert len(pos_calls) == 1
        assert pos_calls[0][1] == c.HWND_NOTOPMOST
    else:
        assert pos_calls == []


@pytest.mark.parametrize(
    ("position", "expected_origin"),
    [
        ("top_left", (0, 0)),
        ("top_right", (624, 0)),
        ("bottom_left", (0, 481)),
        ("bottom_right", (624, 481)),
        ("center", (312, 240)),
        ("unrestricted", (140, 120)),
    ],
)
def test_framed_layout_honors_all_six_positions_on_2560x1600_work_area(
    position: str, expected_origin: tuple[int, int]
) -> None:
    from window.automation import WindowStyleController

    native, c = _fake_win32_2560x1600(client_size=(1280, 720), origin=(140, 120), topmost=True)
    original_style = native.style
    layout = WindowStyleController(gui=native, api=native, constants=c)

    assert layout.apply(7, "1920x1080", position, borderless=False, always_on_top=False)
    assert native.style == original_style
    assert native.GetClientRect(7) == (0, 0, 1920, 1080)
    assert native.rect[:2] == expected_origin
    assert not (native.exstyle & c.WS_EX_TOPMOST)
    assert not any(m[0] == "style" for m in native.mutations)

