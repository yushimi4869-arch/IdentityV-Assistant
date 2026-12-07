from types import SimpleNamespace

from window.windows import WindowsWindowManager


class FakeUser32:
    def __init__(self, set_results, *, iconic=False, attach_result=True) -> None:
        self.calls: list[tuple] = []
        self._set_results = list(set_results)
        self._iconic = iconic
        self._attach_result = attach_result

    def IsIconic(self, hwnd):
        self.calls.append(("IsIconic", hwnd))
        return self._iconic

    def ShowWindow(self, hwnd, command):
        self.calls.append(("ShowWindow", hwnd, command))
        return True

    def BringWindowToTop(self, hwnd):
        self.calls.append(("BringWindowToTop", hwnd))
        return True

    def SetForegroundWindow(self, hwnd):
        self.calls.append(("SetForegroundWindow", hwnd))
        return self._set_results.pop(0) if self._set_results else False

    def GetForegroundWindow(self):
        self.calls.append(("GetForegroundWindow",))
        return 99

    def GetWindowThreadProcessId(self, hwnd, process_id):
        self.calls.append(("GetWindowThreadProcessId", hwnd, process_id))
        return 7

    def AttachThreadInput(self, current, foreground, attach):
        self.calls.append(("AttachThreadInput", current, foreground, attach))
        return self._attach_result

    def SwitchToThisWindow(self, hwnd, alt_tab):
        self.calls.append(("SwitchToThisWindow", hwnd, alt_tab))


class FakeKernel32:
    def GetCurrentThreadId(self):
        return 5


def make_manager(user32) -> WindowsWindowManager:
    manager = object.__new__(WindowsWindowManager)
    manager._window = SimpleNamespace(hwnd=42)
    manager._user32 = user32
    manager._kernel32 = FakeKernel32()
    return manager


def test_bring_to_front_uses_attach_thread_input_after_first_refusal() -> None:
    user32 = FakeUser32([False, True], iconic=True)
    make_manager(user32).bring_to_front()
    assert ("ShowWindow", 42, 9) in user32.calls
    assert ("BringWindowToTop", 42) in user32.calls
    assert user32.calls.count(("SetForegroundWindow", 42)) == 2
    assert ("AttachThreadInput", 5, 7, True) in user32.calls
    assert ("AttachThreadInput", 5, 7, False) in user32.calls
    assert not any(call[0] == "SwitchToThisWindow" for call in user32.calls)


def test_bring_to_front_falls_back_to_switch_to_this_window() -> None:
    user32 = FakeUser32([False, False], attach_result=True)
    make_manager(user32).bring_to_front()
    assert user32.calls.count(("SetForegroundWindow", 42)) == 2
    assert ("AttachThreadInput", 5, 7, True) in user32.calls
    assert ("AttachThreadInput", 5, 7, False) in user32.calls
    assert user32.calls[-1] == ("SwitchToThisWindow", 42, True)


def test_bring_to_front_stops_after_direct_success() -> None:
    user32 = FakeUser32([True])
    make_manager(user32).bring_to_front()
    assert user32.calls.count(("SetForegroundWindow", 42)) == 1
    assert not any(call[0] == "AttachThreadInput" for call in user32.calls)
    assert not any(call[0] == "SwitchToThisWindow" for call in user32.calls)


def test_bring_to_front_without_a_window_is_a_no_op() -> None:
    user32 = FakeUser32([True])
    manager = make_manager(user32)
    manager._window = None
    manager.bring_to_front()
    assert user32.calls == []
