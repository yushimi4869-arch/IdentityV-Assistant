from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import sys

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from tasks.login_lobby_task import LoginLobbyTask, _ActiveDeadline


class _FakeBBox:
    def __init__(self, left: int, top: int, width: int, height: int) -> None:
        self.left = left
        self.top = top
        self.width = width
        self.height = height


class _FakeItem:
    def __init__(self, text: str, bbox: _FakeBBox | None = None) -> None:
        self.text = text
        self.result = SimpleNamespace(bbox=bbox or _FakeBBox(860, 600, 200, 60))


class _FakeText:
    def __init__(self, labels: list[str], items: dict[str, _FakeItem] | None = None) -> None:
        self._labels = labels
        self._items = items or {}
        self.text = " ".join(labels)
        self.normalized = "".join(labels)

    def has(self, *needles: str, min_confidence: float = 0.0) -> bool:
        return any(any(n in lbl for lbl in self._labels) for n in needles)

    def find(self, *needles: str, min_confidence: float = 0.0, **_: object):
        for n in needles:
            if n in self._items:
                return self._items[n]
            for lbl in self._labels:
                if n in lbl:
                    return _FakeItem(lbl)
        return None


def test_classify_update_progress_and_error() -> None:
    task = LoginLobbyTask()
    task._update_wait_enabled = True
    assert task._classify_update_stage(_FakeText(["正在下载资源", "120.5MB/500.0MB"])) == "game_updating"
    assert task._classify_update_stage(_FakeText(["资源更新", "45%"])) == "game_updating"
    assert task._classify_update_stage(_FakeText(["正在校验文件"])) == "game_updating"

    err_text = _FakeText(
        ["下载失败，请重新尝试", "重新尝试"],
        items={"重新尝试": _FakeItem("重新尝试", _FakeBBox(420, 300, 120, 40))},
    )
    assert task._classify_update_stage(err_text, shape=(540, 960)) == "game_update_error"
    assert task._update_retry_point is not None
    assert (task._update_retry_point.x, task._update_retry_point.y) == (960, 640)


def test_classify_update_disabled_by_toggle() -> None:
    task = LoginLobbyTask()
    task._update_wait_enabled = False
    assert task._classify_update_stage(_FakeText(["正在下载资源", "50%"])) is None
    assert task._classify_update_stage(_FakeText(["下载失败，请重新尝试"])) is None


def test_maintenance_announcement_not_misclassified_as_updating() -> None:
    task = LoginLobbyTask()
    task._update_wait_enabled = True
    ann = _FakeText(["系统公告", "2026年12月31日维护公告", "致诸位尊敬的访客", "版本更新", "下载"])
    assert task._classify_update_stage(ann) is None


def test_login_landing_checks_external_account_popup() -> None:
    async def _run() -> None:
        from core.models import Point
        task = LoginLobbyTask()
        checked: list[str] = []

        class _FakeFrame:
            image = object()

        class _FakeWin:
            hwnd = 1
            is_minimized = False
            client_rect = SimpleNamespace(left=0, top=0, width=1920, height=1080)

        class _Ctx:
            config = SimpleNamespace(
                automation=SimpleNamespace(click_interval_jitter_ms=0),
                vision=SimpleNamespace(state_confirmation_count=2),
            )
            metrics = SimpleNamespace(screenshots=0)
            memory_guard = SimpleNamespace(protect=lambda: None)
            cancellation = SimpleNamespace(cancelled=False)
            capture = SimpleNamespace(capture=lambda _r, _h: _FakeFrame())
            window = SimpleNamespace(find_window=lambda: _FakeWin(), bring_to_front=lambda: None)

            async def emit(self, *_a, **_kw) -> None:
                return None

        class _Ctrl:
            cancelled = SimpleNamespace(is_set=lambda: False)
            resumed = SimpleNamespace(is_set=lambda: True)

        async def _noop(*_a, **_kw):
            return None

        task._detect_stage = lambda _img: "login_landing"  # type: ignore[method-assign]
        task._save_stage_debug = lambda *_a: None  # type: ignore[method-assign]
        task._recover_unknown_stage = lambda *_a: asyncio.sleep(0, result=False)  # type: ignore[method-assign]
        task._random_delay = _noop  # type: ignore[method-assign]

        def _fake_popup(_ctx, _dl):
            checked.append("popup_checked")
            return Point(960, 620)

        task._detect_account_popup_screen = _fake_popup  # type: ignore[method-assign]
        import tasks.login_lobby_task as mod
        orig_det = mod.BlackjackDetector
        mod.BlackjackDetector = lambda: SimpleNamespace(detect=lambda *_a: SimpleNamespace(found=False))
        try:
            stage, _w, _dl = await task._wait_for_confirmed_stage(
                _Ctx(), _Ctrl(), _ActiveDeadline(1e18)  # type: ignore[arg-type]
            )
        finally:
            mod.BlackjackDetector = orig_det
        assert checked == ["popup_checked"]
        assert stage == "account_login"

    asyncio.run(_run())


def test_game_updating_freezes_deadline_and_never_clicks() -> None:
    async def _run() -> None:
        task = LoginLobbyTask()
        logs: list[str] = []
        clicked: list[str] = []
        states = iter(["game_updating", "home_lobby"])

        class _Ctx:
            config = SimpleNamespace(
                automation=SimpleNamespace(
                    login_timeout_seconds=60,
                    login_announcement_guard_enabled=True,
                    login_announcement_heuristic_max=8,
                    login_game_update_wait_enabled=True,
                    login_game_update_timeout_seconds=600,
                    login_timeout_retry_max=2,
                    click_interval_jitter_ms=0,
                    login_platform="android",
                )
            )

            async def emit(self, _evt: str, **kw: object) -> None:
                if kw.get("message"):
                    logs.append(str(kw["message"]))

        class _Ctrl:
            cancelled = SimpleNamespace(is_set=lambda: False)
            resumed = SimpleNamespace(is_set=lambda: True)

        async def _wait_win(_ctx, _ctrl, _dl):
            return SimpleNamespace(hwnd=1, client_rect=SimpleNamespace(width=1920, height=1080))

        async def _wait_stage(_ctx, _ctrl, dl):
            return next(states), SimpleNamespace(hwnd=1, client_rect=SimpleNamespace(width=1920, height=1080)), dl

        async def _noop(*_a, **_kw):
            return None

        async def _click(*_a, **_kw):
            clicked.append("click")
            return True

        task._wait_for_window = _wait_win  # type: ignore[method-assign]
        task._wait_for_confirmed_stage = _wait_stage  # type: ignore[method-assign]
        task._random_delay = _noop  # type: ignore[method-assign]
        task._click = _click  # type: ignore[method-assign]
        task._click_plain = _click  # type: ignore[method-assign]
        import tasks.login_lobby_task as mod
        orig = mod._integrity_pair
        mod._integrity_pair = lambda _hwnd: ("0x3000", "0x3000")
        try:
            await task.run(_Ctx(), _Ctrl())  # type: ignore[arg-type]
        finally:
            mod._integrity_pair = orig
        assert clicked == []
        assert any("暂停登录超时" in msg for msg in logs)

    asyncio.run(_run())
