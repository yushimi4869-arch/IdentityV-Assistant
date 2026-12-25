"""PC 版窗口采集与前台 Win32 输入适配层。

只替换 MuMu IPC 的传输方式；状态机、识图坐标和导航算法仍属于 IDV-auto。
初版固定 1920x1080 客户区：尺寸不符时明确失败，绝不拉伸视觉/点击坐标。
本模块的单元测试使用伪传输层，不会向真实桌面发送输入。
"""
from __future__ import annotations

import ctypes
import time
from collections import deque
from ctypes import wintypes
from threading import Condition

import numpy as np

import config
from . import humanize
from .capture import CaptureError
from .input import InputError, SCANCODE


MOUSE_MOVE = 0x0001
MOUSE_LEFT_DOWN = 0x0002
MOUSE_LEFT_UP = 0x0004
MOUSE_RIGHT_DOWN = 0x0008
MOUSE_RIGHT_UP = 0x0010
# ★ 2026-12-07 b33：可配置奔跑切换键的鼠标中键/侧键（SendInput mouseData 语义）。
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSE_ABSOLUTE = 0x8000
MOUSE_VIRTUAL_DESKTOP = 0x4000
KEY_UP = 0x0002
KEY_SCANCODE = 0x0008
KEY_EXTENDED = 0x0001


# MuMu 表中的方向键数值是 Linux keycode；Win32 SendInput 必须用 PS/2 Set-1。
WINDOWS_SCANCODE = dict(SCANCODE)
WINDOWS_SCANCODE.update({
    "up": 0x48, "down": 0x50, "left": 0x4B, "right": 0x4D,
    "f1": 0x3B, "f2": 0x3C, "f3": 0x3D, "f4": 0x3E,
    "f5": 0x3F, "f6": 0x40, "f7": 0x41, "f8": 0x42,
    "f9": 0x43, "f10": 0x44, "f11": 0x57, "f12": 0x58,
    # ★ 2026-12-07 b33：RUN_ON_ENTRY["key"]="capslock" 可用。
    #   MuMu SCANCODE 表没有它；PS/2 Set-1 扫描码 0x3A（VK 0x14），非扩展键。
    "capslock": 0x3A,
})
WINDOWS_EXTENDED_KEYS = {"up", "down", "left", "right"}

# 中键 / 侧键：button → (按下 flags, 抬起 flags, mouseData)
MOUSE_EXTRA_BUTTONS = {
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "x1": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
    "x2": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
}


class ForegroundLostError(InputError):
    """目标窗口在输入前已失去前台。按下事件必须中止，释放事件仍需允许。"""


def _enable_per_monitor_v2(user32):
    """进程级 DPI 初始化；重复初始化（ERROR_ACCESS_DENIED=5）视为已完成。"""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per_monitor_v2"
        if ctypes.get_last_error() == 5:
            return "already_set"
    except (AttributeError, OSError):
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        # HRESULT 是 32 位无符号语义；64 位 Windows 未声明 restype 时会读成负数。
        shcore.SetProcessDpiAwareness.restype = ctypes.c_uint32
        # PROCESS_PER_MONITOR_DPI_AWARE = 2；旧系统兼容回退。
        result = int(shcore.SetProcessDpiAwareness(2)) & 0xFFFFFFFF
        if result in (0, 0x80070005):
            return "per_monitor"
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
        return "system"
    except (AttributeError, OSError) as exc:
        raise CaptureError(f"无法初始化 PC DPI 感知: {exc}") from exc


class Win32WindowApi:
    """集中封装窗口查询，测试可替换为纯内存伪对象。"""

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.dpi_awareness = _enable_per_monitor_v2(self.user32)
        self.user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.GetClientRect.restype = wintypes.BOOL
        self.user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        self.user32.ClientToScreen.restype = wintypes.BOOL
        self.user32.IsIconic.argtypes = [wintypes.HWND]
        self.user32.IsIconic.restype = wintypes.BOOL
        self.user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user32.IsWindowVisible.restype = wintypes.BOOL
        self.user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self.user32.GetWindowTextLengthW.restype = ctypes.c_int
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetWindowTextW.restype = ctypes.c_int

    def find_window(self, titles):
        wanted = tuple(t.casefold() for t in titles if t)
        if not wanted:
            raise CaptureError("PC_WINDOW_TITLES 不能为空")
        candidates = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            if self.user32.IsWindowVisible(hwnd):
                length = self.user32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(length + 1)
                self.user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                folded = title.casefold()
                if any(token in folded for token in wanted):
                    candidates.append((hwnd, title))
            return True

        self.user32.EnumWindows(callback_type(visit), 0)
        if not candidates:
            raise CaptureError(f"找不到 PC 游戏窗口，标题候选={titles}")
        for hwnd, title in candidates:
            if title.casefold() in wanted:
                return hwnd
        return candidates[0][0]

    def is_minimized(self, hwnd):
        return bool(self.user32.IsIconic(hwnd))

    def client_rect(self, hwnd):
        rect = wintypes.RECT()
        if not self.user32.GetClientRect(hwnd, ctypes.byref(rect)):
            raise CaptureError(f"GetClientRect 失败: {ctypes.get_last_error()}")
        origin = wintypes.POINT(0, 0)
        if not self.user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise CaptureError(f"ClientToScreen 失败: {ctypes.get_last_error()}")
        return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom

    def window_title(self, hwnd):
        length = self.user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        if not self.user32.GetWindowTextW(hwnd, buf, length + 1):
            raise CaptureError(f"GetWindowTextW 失败: {ctypes.get_last_error()}")
        return buf.value

    def dwm_bounds(self, hwnd):
        bounds = wintypes.RECT()
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        # DWMWA_EXTENDED_FRAME_BOUNDS = 9
        result = dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(bounds), ctypes.sizeof(bounds),
        )
        if result != 0:
            raise CaptureError(
                f"DwmGetWindowAttribute 失败: HRESULT 0x{result & 0xFFFFFFFF:08X}",
            )
        return bounds.left, bounds.top


class _WgcBackend:
    name = "wgc"

    def __init__(self, window_api, timeout):
        try:
            import windows_capture
        except ImportError as exc:
            raise CaptureError(
                "未安装 windows_capture（py -3.12 -m pip install windows-capture），无法使用 WGC",
            ) from exc
        self._native = windows_capture
        self._window_api = window_api
        self._timeout = float(timeout)
        self._condition = Condition()
        self._capture = None
        self._control = None
        self._hwnd = None
        self._latest = None
        self._frame_time = 0.0
        self._sequence = 0
        self._error = None
        self._closed = False

    def _start(self, hwnd):
        capture = self._native.WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            secondary_window=False,
            window_hwnd=hwnd,
        )

        @capture.event
        def on_frame_arrived(frame, _control):
            try:
                image = frame.convert_to_bgr().frame_buffer.copy()
                error = None
            except Exception as exc:  # native callback 必须回传真实异常
                image, error = None, exc
            with self._condition:
                self._latest = image
                self._error = error
                self._frame_time = time.monotonic()
                self._sequence += 1
                self._condition.notify_all()

        @capture.event
        def on_closed():
            with self._condition:
                self._closed = True
                self._condition.notify_all()

        with self._condition:
            self._capture = capture
            self._hwnd = hwnd
            self._latest = None
            self._error = None
            self._closed = False
        self._control = capture.start_free_threaded()

    def grab(self, rect, hwnd, require_fresh=False):
        if self._capture is None or self._hwnd != hwnd:
            self.close()
            self._start(hwnd)
        deadline = time.monotonic() + self._timeout
        with self._condition:
            if self._closed and self._latest is None:
                raise CaptureError("WGC 会话已关闭，无可用帧")
            sequence = self._sequence
            # 会话正常且已有最新缓冲帧时直接复用；静止画面 WGC 不会持续产生新帧，
            # 以 0.5s 年龄强行等新帧会把大厅/开图/结算错误判成超时。
            wait_for_new = bool(require_fresh or self._latest is None)
            while (not self._closed and self._error is None and wait_for_new
                   and self._sequence == sequence):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            if self._error is not None:
                raise CaptureError(f"WGC 取帧失败: {self._error}")
            if self._closed:
                raise CaptureError("WGC 会话已关闭")
            if wait_for_new and self._sequence == sequence:
                raise CaptureError(
                    f"WGC 取帧超时，{self._timeout * 1000.0:.0f}ms 内无新帧")
            if self._latest is None:
                raise CaptureError(
                    f"WGC 取帧超时，{self._timeout * 1000.0:.0f}ms 内无可用帧")
            image = self._latest.copy()
        left, top = self._window_api.dwm_bounds(hwnd)
        x0, y0 = rect[0] - left, rect[1] - top
        x1, y1 = x0 + rect[2] - rect[0], y0 + rect[3] - rect[1]
        height, width = image.shape[:2]
        if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
            raise CaptureError(
                f"WGC 客户区裁剪越界: {(x0, y0, x1, y1)} / {(width, height)}",
            )
        return image[y0:y1, x0:x1]

    def close(self):
        with self._condition:
            control = self._control
            self._capture = None
            self._control = None
            self._hwnd = None
            self._closed = True
            self._condition.notify_all()
        if control is not None:
            control.stop()
        return True


class _DxcamBackend:
    name = "dxcam"

    def __init__(self, timeout=3.0):
        try:
            import dxcam
        except ImportError as exc:
            raise CaptureError(
                "未安装 dxcam（py -3.12 -m pip install dxcam），无法使用 DXCAM",
            ) from exc
        self._camera = dxcam.create(output_color="BGR")
        if self._camera is None:
            raise CaptureError("dxcam.create 返回空相机")
        self._timeout = float(timeout)
        self._region = None
        self._started = False
        self._closed = False

    def grab(self, rect, _hwnd):
        region = tuple(map(int, rect))
        if not self._started or region != self._region:
            if self._started:
                self._camera.stop()
            self._camera.start(region=region, target_fps=60)
            self._region = region
            self._started = True
            self._closed = False
        deadline = time.monotonic() + self._timeout
        while True:
            image = self._camera.get_latest_frame()
            if image is not None:
                return image
            if time.monotonic() >= deadline:
                raise CaptureError("DXCAM 常驻取帧超时，500ms 内无可用帧")
            time.sleep(0.005)

    def close(self):
        if not self._closed:
            if self._started:
                self._camera.stop()
            release = getattr(self._camera, "release", None)
            if release is not None:
                release()
            self._closed = True
            self._started = False
        return True


class _MssBackend:
    name = "mss"

    def __init__(self):
        try:
            import mss
        except ImportError as exc:
            raise CaptureError("未安装 mss，无法使用屏幕回退采集") from exc
        self._mss = mss.mss()

    def grab(self, rect, _hwnd):
        left, top, right, bottom = rect
        monitor = {
            "left": left, "top": top,
            "width": right - left, "height": bottom - top,
        }
        # MSS 固定返回 BGRA；切片后是 BGR，不交换通道。
        return np.asarray(self._mss.grab(monitor))[:, :, :3]

    def close(self):
        self._mss.close()
        return True


class PcCapture:
    """与 IpcCapture 对齐的最小采集接口，自动回退 WGC→DXCAM→MSS。

    防静默降级（Step 3-A.5，D006）：主后端失败先原地重试 `wgc_retries` 次；
    确需降级时记录 `degraded/degrade_count/degrade_reason`，并按
    `recover_interval_s` 周期性探测主后端，成功则自动切回（MSS/DXCAM 仅临时兜底）。
    """

    quarantined = False
    _DESKTOP_BACKENDS = ("dxcam", "mss")

    def __init__(self, hwnd=None, window_titles=("第五人格", "Identity V"),
                 expected_size=(1920, 1080), backend="auto", timeout=3.0,
                 window_api=None, backend_factories=None,
                 wgc_retries=None, recover_interval_s=None,
                 allow_desktop_fallback=None):
        self.hwnd = hwnd
        self.window_titles = tuple(window_titles)
        self.expected_size = tuple(expected_size)
        self.backend = backend
        self.timeout = timeout
        self._window_api = window_api or Win32WindowApi()
        self._custom_factories = backend_factories
        # 未显式传入时读 config；显式传参保证既有单测/离线脚本可覆盖。
        default_retries = getattr(config, "PC_CAPTURE_WGC_RETRIES", 1)
        default_recover = getattr(config, "PC_CAPTURE_RECOVER_INTERVAL_S", 5.0)
        default_fallback = getattr(config, "PC_CAPTURE_ALLOW_DESKTOP_FALLBACK", True)
        self.wgc_retries = max(0, int(default_retries if wgc_retries is None else wgc_retries))
        self.recover_interval_s = max(
            0.0, float(default_recover if recover_interval_s is None else recover_interval_s))
        self.allow_desktop_fallback = bool(
            default_fallback if allow_desktop_fallback is None else allow_desktop_fallback)
        self._backend = None
        self._backend_index = -1
        self._choices = ()
        self._connected = False
        self._rect = None
        self.width = 0
        self.height = 0
        self.backend_name = "not_initialized"
        self.last_error = None
        # 主候选名（auto=wgc）；降级可观测状态只增不减，便于日志定位画质事故。
        self.primary_backend = "wgc" if backend == "auto" else backend
        self.degraded = False
        self.degrade_count = 0
        self.degrade_reason = None
        self._last_recover_attempt = 0.0
        self._recover_error = None
        self._times = deque(maxlen=60)

    def _factories(self):
        if self._custom_factories is not None:
            return self._custom_factories
        return {
            "wgc": lambda: _WgcBackend(self._window_api, self.timeout),
            "dxcam": lambda: _DxcamBackend(self.timeout),
            "mss": _MssBackend,
        }

    def _validate_window(self):
        if self.hwnd is None:
            self.hwnd = self._window_api.find_window(self.window_titles)
        if self._window_api.is_minimized(self.hwnd):
            raise CaptureError("PC 游戏窗口已最小化，已停止采集")
        rect = self._window_api.client_rect(self.hwnd)
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        if (width, height) != self.expected_size:
            raise CaptureError(
                f"PC 客户区必须为 {self.expected_size[0]}x{self.expected_size[1]}，"
                f"实际 {width}x{height}；拒绝拉伸坐标",
            )
        self._rect = rect
        self.width, self.height = width, height
        return rect

    def _desktop_denied(self, errors):
        return CaptureError(
            "拒绝降级到桌面级采集后端（PC_CAPTURE_ALLOW_DESKTOP_FALLBACK=False）: "
            + "; ".join(errors),
        )

    def connect(self):
        if self._connected:
            return self
        self._validate_window()
        factories = self._factories()
        if self.backend == "auto":
            self._choices = tuple(
                name for name in ("wgc", "dxcam", "mss") if name in factories
            )
        else:
            if self.backend not in factories:
                raise CaptureError(f"未知 PC 采集后端: {self.backend}")
            self._choices = (self.backend,)
        if not self._choices:
            raise CaptureError("没有可用 PC 采集后端")
        self.primary_backend = self._choices[0]
        errors = []
        for index in range(len(self._choices)):
            name = self._choices[index]
            if index > 0 and name in self._DESKTOP_BACKENDS and not self.allow_desktop_fallback:
                raise self._desktop_denied(errors)
            try:
                self._backend = self._create(index)
                self._backend_index = index
                self._connected = True
                if index > 0:
                    self.degraded = True
                    self.degrade_count += 1
                    self.degrade_reason = "; ".join(errors)
                    self._last_recover_attempt = time.monotonic()
                else:
                    self.degraded = False
                self.last_error = "; ".join(errors) or None
                return self
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        raise CaptureError("PC 采集后端均不可用: " + "; ".join(errors))

    def _create(self, index):
        name = self._choices[index]
        backend = self._factories()[name]()
        self.backend_name = name
        return backend

    def _recover_due(self):
        return (self.degraded and self.backend == "auto" and self.recover_interval_s > 0
                and self._backend_index > 0
                and time.monotonic() - self._last_recover_attempt >= self.recover_interval_s)

    def _probe_primary(self, rect):
        """新建主后端探测一帧；失败路径由 finally 关闭探测实例。"""
        name = self._choices[0]
        backend = None
        ok = False
        try:
            backend = self._factories()[name]()
            image = np.asarray(backend.grab(rect, self.hwnd))
            if image.shape != (self.height, self.width, 3):
                raise CaptureError(
                    f"恢复探测帧形状异常: {image.shape}，期望 {(self.height, self.width, 3)}",
                )
            ok = True
            return backend, image, None
        except Exception as exc:
            return None, None, exc
        finally:
            if backend is not None and not ok:
                try:
                    backend.close()
                except Exception:
                    pass

    def _recover_primary(self, rect):
        backend, image, error = self._probe_primary(rect)
        self._last_recover_attempt = time.monotonic()
        if backend is None:
            self._recover_error = f"{self._choices[0]}: {error}"
            return None
        try:
            self.close_backend()
        except Exception:
            pass  # close 失败也必须继续切回主后端，不能弄崩采集链路。
        self._backend = backend
        self._backend_index = 0
        self.backend_name = self._choices[0]
        self.degraded = False
        self._recover_error = None
        # degrade_count / degrade_reason 保留为历史可观测记录，不因恢复而清零。
        return image

    def _retry_primary(self, rect, errors):
        """主后端原地重连重试；成功则正常返回，不计为降级。"""
        name = self._choices[0]
        for attempt in range(self.wgc_retries):
            try:
                backend = self._create(0)
                self._backend = backend
                self._backend_index = 0
                image = np.asarray(backend.grab(rect, self.hwnd))
                if image.shape != (self.height, self.width, 3):
                    raise CaptureError(
                        f"采集帧形状异常: {image.shape}，期望 {(self.height, self.width, 3)}",
                    )
                return image
            except Exception as exc:
                errors.append(f"{name}: retry {attempt + 1}: {exc}")
                self.close_backend()
        return None

    def _mark_degraded(self, index, errors):
        self._backend_index = index
        self.degraded = True
        self.degrade_count += 1
        self.degrade_reason = "; ".join(errors)
        self._last_recover_attempt = time.monotonic()

    def grab(self, copy=True):
        if not self._connected:
            self.connect()
        rect = self._validate_window()
        started = time.perf_counter()
        if self._recover_due():
            image = self._recover_primary(rect)
            if image is not None:
                self.last_error = None
                self._times.append((time.perf_counter() - started) * 1000.0)
                return image.copy() if copy else image
        errors = []
        while self._backend_index < len(self._choices):
            index = self._backend_index
            name = self._choices[index]
            try:
                if self._backend is None:
                    self._backend = self._create(index)
                image = np.asarray(self._backend.grab(rect, self.hwnd))
                if image.shape != (self.height, self.width, 3):
                    raise CaptureError(
                        f"采集帧形状异常: {image.shape}，期望 {(self.height, self.width, 3)}",
                    )
                self.last_error = "; ".join(errors) or None
                self._times.append((time.perf_counter() - started) * 1000.0)
                return image.copy() if copy else image
            except Exception as exc:
                errors.append(f"{name}: {exc}")
                self.close_backend()
                if index == 0 and self.wgc_retries > 0:
                    retried = self._retry_primary(rect, errors)
                    if retried is not None:
                        self.last_error = "; ".join(errors) or None
                        self._times.append((time.perf_counter() - started) * 1000.0)
                        return retried.copy() if copy else retried
                next_index = index + 1
                if next_index >= len(self._choices):
                    break
                next_name = self._choices[next_index]
                if next_name in self._DESKTOP_BACKENDS and not self.allow_desktop_fallback:
                    self._connected = False
                    self.backend_name = "unavailable"
                    self.last_error = "拒绝降级到桌面级: " + "; ".join(errors)
                    raise self._desktop_denied(errors)
                self._mark_degraded(next_index, errors)
        self._connected = False
        self.backend_name = "unavailable"
        self.last_error = "; ".join(errors)
        raise CaptureError("PC 采集全部失败: " + self.last_error)

    def close_backend(self):
        if self._backend is not None:
            try:
                self._backend.close()
            finally:
                self._backend = None

    @property
    def fps(self):
        if not self._times:
            return 0.0
        return 1000.0 / (sum(self._times) / len(self._times))

    def stats(self):
        state = {
            "backend": self.backend_name,
            "degraded": bool(self.degraded),
            "degrade_count": int(self.degrade_count),
            "degrade_reason": self.degrade_reason,
        }
        if not self._times:
            return state
        times = sorted(self._times)
        result = {
            "n": len(times),
            "avg_ms": sum(times) / len(times),
            "med_ms": times[len(times) // 2],
            "p95_ms": times[int(len(times) * 0.95)],
            "min_ms": times[0],
            "max_ms": times[-1],
            "fps": 1000.0 / (sum(times) / len(times)),
        }
        result.update(state)
        return result

    def close(self):
        self.close_backend()
        self._connected = False
        return True

    def __enter__(self):
        return self

    def __exit__(self, _type, _value, _tb):
        self.close()
        return False


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeyboardInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", _InputUnion)]


class _Win32Transport:
    """真实 SendInput 传输；仅在用户显式运行 PC 实机功能时实例化。"""

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SendInput.argtypes = [
            wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int,
        ]
        self._user32.SendInput.restype = wintypes.UINT
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.ClientToScreen.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.POINT),
        ]
        self._user32.ClientToScreen.restype = wintypes.BOOL
        self._user32.GetClientRect.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.RECT),
        ]
        self._user32.GetClientRect.restype = wintypes.BOOL
        self._user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self._user32.GetSystemMetrics.restype = ctypes.c_int

    def foreground(self):
        return self._user32.GetForegroundWindow()

    def client_to_screen(self, x, y):
        point = wintypes.POINT(x, y)
        if not self._user32.ClientToScreen(self.hwnd, ctypes.byref(point)):
            raise InputError(f"ClientToScreen 失败: {ctypes.get_last_error()}")
        return point.x, point.y

    def client_rect(self):
        rect = wintypes.RECT()
        if not self._user32.GetClientRect(self.hwnd, ctypes.byref(rect)):
            raise InputError(f"GetClientRect 失败: {ctypes.get_last_error()}")
        return int(rect.right - rect.left), int(rect.bottom - rect.top)

    def screen_metrics(self):
        left = self._user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        top = self._user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
        width = self._user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
        height = self._user32.GetSystemMetrics(79) # SM_CYVIRTUALSCREEN
        if width <= 0 or height <= 0:
            raise InputError("无法读取虚拟桌面尺寸")
        return left, top, width, height

    def _send(self, item):
        ctypes.set_last_error(0)
        inserted = self._user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(_Input))
        if inserted != 1:
            raise InputError(
                f"SendInput 失败 ({inserted}/1), Win32={ctypes.get_last_error()}；"
                "请检查前台、锁屏与进程权限",
            )

    def send_key(self, scan, up, extended):
        flags = KEY_SCANCODE | (KEY_UP if up else 0) | (KEY_EXTENDED if extended else 0)
        item = _Input(1, _InputUnion(ki=_KeyboardInput(0, scan, flags, 0, 0)))
        self._send(item)

    def send_mouse(self, flags, x=0, y=0, data=0):
        item = _Input(0, _InputUnion(mi=_MouseInput(x, y, int(data), flags, 0, 0)))
        self._send(item)


class WindowsInput:
    """前台 SendInput 键盘/鼠标，接口与现有 IpcInput 的单指子集对齐。"""

    name = "windows"
    max_contacts = 1

    def __init__(self, capture=None, hwnd=None, transport=None, client_size=None, log=None):
        if capture is not None:
            hwnd = capture.hwnd
            self.view_size = (int(capture.width), int(capture.height))
            client_size = self.view_size
        else:
            self.view_size = tuple(client_size or (1920, 1080))
        if hwnd is None:
            raise ValueError("WindowsInput 必须绑定目标 HWND")
        self.hwnd = hwnd
        self.client_size = tuple(client_size or self.view_size)
        self._transport = transport or _Win32Transport(hwnd)
        self.log = log
        # ★ 2026-11-28：截图尺寸 ≠ 实际客户区（本机 150% 缩放：截图 1920×1080，
        #   游戏客户区 1280×720）。前台 `SendInput` 的绝对坐标必须按实际客户区
        #   缩放，否则 `(1665,1007)` 会落到客户区外，表现为“点了没反应”。
        self._actual_client = self.client_size
        try:
            actual = self._transport.client_rect()
            if actual and actual[0] > 0 and actual[1] > 0:
                self._actual_client = (int(actual[0]), int(actual[1]))
        except Exception:
            pass
        self._pending_keys = {}  # scan → extended；release_all 不能丢扩展键标志
        self._mouse_pending = False
        self._right_pending = False
        # ★ 2026-12-07 b33：中键/侧键按下未抬起时，release_all 必须补抬起。
        self._extra_pending = None

    # ---------- 前台守护（2026-11-28） ----------
    def _activate_target(self):
        """把目标窗口切回前台；只动焦点/Z 序，不改窗口样式（绝不设无边框）。"""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SwitchToThisWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.SwitchToThisWindow.restype = None
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        try:
            user32.ShowWindow(self.hwnd, 9)       # SW_RESTORE；窗口最小化时先恢复
        except Exception:
            pass
        try:
            user32.SwitchToThisWindow(self.hwnd, True)
        except Exception:
            pass
        try:
            return bool(user32.SetForegroundWindow(self.hwnd))
        except Exception:
            return False

    def ensure_foreground(self, log=None):
        """发现目标窗口失焦时，暂停并尝试定点切回；失败则抛 ForegroundLostError。"""
        if self._transport.foreground() == self.hwnd:
            return True
        cfg = getattr(config, "PC_FOREGROUND_GUARD", {}) or {}
        if not cfg.get("enabled", True):
            raise ForegroundLostError("目标游戏窗口不在前台，已阻止按下/移动输入")
        tries = max(1, int(cfg.get("attempts", 4) or 4))
        wait_s = max(0.0, float(cfg.get("wait_sec", 0.35) or 0.35))
        emit = log or self.log
        for index in range(tries):
            if cfg.get("restore_window", True):
                self._activate_target()
            else:
                break
            time.sleep(wait_s)
            if self._transport.foreground() == self.hwnd:
                if emit:
                    emit("[前台守护] 目标窗口失焦 → 已暂停并切回前台（第 %d/%d 次）"
                         % (index + 1, tries))
                return True
        raise ForegroundLostError(
            "目标游戏窗口不在前台；已暂停并尝试 %d 次切回，仍失败" % tries)

    def _check_foreground(self):
        self.ensure_foreground()

    @staticmethod
    def _key_code(key):
        if isinstance(key, int):
            return key, False
        normalized = str(key).lower()
        if normalized not in WINDOWS_SCANCODE:
            raise ValueError(f"unsupported Windows key: {key}")
        return WINDOWS_SCANCODE[normalized], normalized in WINDOWS_EXTENDED_KEYS

    def key_down(self, key):
        self._check_foreground()
        scan, extended = self._key_code(key)
        self._pending_keys[scan] = extended  # 发送结果未决时也必须在退出时尝试释放
        self._transport.send_key(scan, False, extended)

    def key_up(self, key):
        scan, extended = self._key_code(key)
        if isinstance(key, int):
            extended = self._pending_keys.get(scan, False)
        # 丢失前台后仍允许释放，避免卡在按下态。
        self._transport.send_key(scan, True, extended)
        self._pending_keys.pop(scan, None)

    def _release_keys(self, keys):
        errors = []
        for scan in list(keys):
            try:
                self.key_up(scan)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise InputError("松键失败: " + "; ".join(str(e) for e in errors)) from errors[0]

    @property
    def pending_keys(self):
        return set(self._pending_keys)  # 对外仍暴露扫描码集合，兼容 IpcInput

    def key_tap(self, key, hold_ms=90, human=True):
        self.key_down(key)
        try:
            time.sleep(humanize.human_delay(hold_ms / 1000.0) if human else hold_ms / 1000.0)
        finally:
            self.key_up(key)

    hold = key_tap

    def combo(self, keys, hold_ms=100, human=True):
        pressed = []
        try:
            for key in keys:
                self.key_down(key)
                pressed.append(key)
                if human:
                    time.sleep(humanize.human_delay(0.018))
            time.sleep(hold_ms / 1000.0)
        finally:
            self._release_keys(list(reversed(pressed)))

    def _mouse(self, flags, x=0, y=0, require_foreground=True, data=None):
        if require_foreground:
            self._check_foreground()
        send = getattr(self._transport, "send_mouse", None)
        if not callable(send):
            raise InputError("当前传输层不支持鼠标按键（无 send_mouse）")
        if data is None:
            send(flags, x, y)
        else:
            send(flags, x, y, int(data))

    def move_relative(self, dx, dy):
        """PC 视角转向的唯一通道：无左键、无屏幕绝对坐标。"""
        dx, dy = self._cap_move_delta(dx, dy)
        self._mouse(MOUSE_MOVE, int(round(dx)), int(round(dy)))

    def _cap_move_delta(self, dx, dy):
        """A5b：单次 |dx|,|dy| 不超 `move_delta_tick_cap`；超限截断记 `turn_cap`。

        D006：`turn_rate_cap_enabled=False` ⇒ 原样返回，旧行为一字不变。
        """
        sg = getattr(config, "STOP_GATE", None) or {}
        if not bool(sg.get("turn_rate_cap_enabled", True)):
            return dx, dy
        cap = float(sg.get("move_delta_tick_cap", 120.0) or 0.0)
        if cap <= 0:
            return dx, dy
        cdx = max(-cap, min(cap, dx))
        cdy = max(-cap, min(cap, dy))
        if cdx != dx or cdy != dy:
            try:
                if self.log:
                    self.log("[turn_cap] 位移截断: 原始 (%+.1f,%+.1f) → 截断 (%+.1f,%+.1f)"
                             "（单 tick 上限 %.1fpx）" % (dx, dy, cdx, cdy, cap))
            except Exception:                 # noqa: BLE001
                pass
        return cdx, cdy

    def _client_point(self, x, y):
        x, y = int(round(x)), int(round(y))
        vw, vh = self.view_size
        aw, ah = self._actual_client
        if (vw, vh) != (aw, ah) and vw > 0 and vh > 0:
            x = int(round(x * aw / vw))
            y = int(round(y * ah / vh))
        if not (0 <= x < aw and 0 <= y < ah):
            raise InputError(f"客户区坐标越界: {(x, y)} / {(aw, ah)}")
        return x, y

    def _move_absolute(self, x, y):
        x, y = self._client_point(x, y)
        sx, sy = self._transport.client_to_screen(x, y)
        left, top, width, height = self._transport.screen_metrics()
        nx = max(0, min(65535, round((sx - left) * 65535 / max(width - 1, 1))))
        ny = max(0, min(65535, round((sy - top) * 65535 / max(height - 1, 1))))
        self._mouse(MOUSE_MOVE | MOUSE_ABSOLUTE | MOUSE_VIRTUAL_DESKTOP, nx, ny)

    def move_cursor(self, x, y, human=False):
        """仅移动客户端光标（不按键），供开全览后移开指针防遮挡模板。"""
        if human:
            x, y = humanize.jitter_point(x, y)
        self._move_absolute(x, y)

    def park_cursor(self):
        """★ b55：用 SetCursorPos 静默把光标移回客户区中心（不产生鼠标位移事件）。

        桌面分身子会话里游戏没锁住光标，光标一旦停在屏幕边缘附近，镜头会被
        「光标相对中心的偏移」持续带偏。SetCursorPos 不会生成原始鼠标输入，
        所以不会反向转动镜头。返回是否成功；失败不抛。
        """
        cfg = dict(getattr(config, "PC_MOTION", {}) or {})
        if not bool(cfg.get("cursor_park_enabled", False)):
            return False
        try:
            vw, vh = self.view_size
            x = cfg.get("cursor_park_x", vw / 2.0)
            y = cfg.get("cursor_park_y", vh / 2.0)
            cx, cy = self._client_point(x, y)
            sx, sy = self._transport.client_to_screen(cx, cy)
            return bool(ctypes.windll.user32.SetCursorPos(int(sx), int(sy)))
        except Exception:                          # noqa: BLE001
            return False

    def down(self, x, y, human=True):
        if human:
            x, y = humanize.jitter_point(x, y)
        self._move_absolute(x, y)
        self._mouse_pending = True
        self._mouse(MOUSE_LEFT_DOWN)

    def up(self):
        # 只有确认发送成功才清除；失败时保留 pending 供 release_all 重试。
        self._mouse(MOUSE_LEFT_UP, require_foreground=False)
        self._mouse_pending = False

    @property
    def touch_pending(self):
        return self._mouse_pending

    def right_down(self, x=None, y=None, human=False):
        """右键按下：PC 端「点一次右键 → 进入奔跑态」的状态切换入口。

        `x/y` 为空时用当前光标位置；给了坐标则先绝对移动（客户区坐标）。
        与左键分开记账，`release_all()` 会补发右键抬起，避免卡在按下态。
        """
        if x is not None and y is not None:
            if human:
                x, y = humanize.jitter_point(x, y)
            self._move_absolute(x, y)
        self._right_pending = True
        self._mouse(MOUSE_RIGHT_DOWN)

    def right_up(self):
        # 丢前台也允许释放，语义与左键 `up()` 一致。
        self._mouse(MOUSE_RIGHT_UP, require_foreground=False)
        self._right_pending = False

    def right_click(self, x=None, y=None, hold_ms=70):
        self.right_down(x, y)
        try:
            time.sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.right_up()
        if x is not None and y is not None:
            self.park_cursor()

    def mouse_click(self, button="right", x=None, y=None, hold_ms=70):
        """点一次指定鼠标键：right / middle / x1 / x2（PC SendInput 通道）。

        与 `right_click` 完全同源的前台守护与可选 (x, y) 绝对定位：
          · right  → 直接委托 `right_click`（逐字节旧行为）；
          · middle → MOUSEEVENTF_MIDDLEDOWN/UP；
          · x1/x2  → MOUSEEVENTF_XDOWN/UP + mouseData=1/2（SendInput 要求成对带）。
        `release_all()` 会补发未抬起的扩展键，避免卡在按下态。
        """
        name = str(button or "right").strip().lower()
        if name in ("right", "right_click", "mouse_right", "rmb"):
            self.right_click(x, y, hold_ms=hold_ms)
            return
        aliases = {
            "middle": "middle", "middle_click": "middle",
            "mouse_middle": "middle", "mmb": "middle",
            "x1": "x1", "mouse_x1": "x1", "mouse4": "x1", "xbutton1": "x1",
            "x2": "x2", "mouse_x2": "x2", "mouse5": "x2", "xbutton2": "x2",
        }
        if name not in aliases:
            raise ValueError(f"unsupported mouse button: {button}")
        name = aliases[name]
        if x is not None and y is not None:
            self._move_absolute(x, y)
        down, _up, data = MOUSE_EXTRA_BUTTONS[name]
        self._mouse(down, data=data)
        self._extra_pending = name
        try:
            time.sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self._mouse_up_extra(name)

    def _mouse_up_extra(self, button):
        """抬起中键/侧键；丢前台也允许释放（语义同 right_up）。"""
        _down, up, data = MOUSE_EXTRA_BUTTONS[button]
        try:
            self._mouse(up, require_foreground=False, data=data)
        finally:
            if self._extra_pending == button:
                self._extra_pending = None

    def tap(self, x, y, hold_ms=70, human=True):
        self.down(x, y, human=human)
        try:
            time.sleep(hold_ms / 1000.0)
        finally:
            self.up()
        self.park_cursor()

    def left_click(self, hold_ms=70):
        """原地左键：不移动光标，直接发 MOUSE_LEFT_DOWN（PC 3D 锁鼠态出刀）。

        旧 `tap(x, y)` 会先 `_move_absolute` 到 attack_pt，相对屏幕中心 y=540
        每次抬视角 40px；本方法只按键不移动。仍走同一条前台守护：
        前台丢失时 `_mouse` 直接抛 ForegroundLostError 且不会发 MOUSE_LEFT_UP。
        """
        self._mouse(MOUSE_LEFT_DOWN)
        self._mouse_pending = True
        try:
            time.sleep(max(0.0, float(hold_ms)) / 1000.0)
        finally:
            self.up()

    click = tap

    def drag(self, start, end, total_ms=None, human=True):
        """仅供旧 UI 左键拖动；视角转向由 KeyMotion 走 move_relative。"""
        pts = humanize.bezier_path(start, end) if human else [start, end]
        ts = (humanize.drag_timeline(pts, total_ms, min_dt=8)
              if (human or total_ms is not None) else None)
        self.down(*start, human=human)
        try:
            t0 = time.perf_counter()
            for i, (x, y) in enumerate(pts[1:], 1):
                if ts is not None:
                    delay = ts[i] / 1000.0 - (time.perf_counter() - t0)
                    if delay > 0:
                        time.sleep(delay)
                self._move_absolute(x, y)
        finally:
            self.up()
        self.park_cursor()

    def release_all(self):
        errors = []
        try:
            self._release_keys(self._pending_keys)
        except Exception as exc:
            errors.append(exc)
        if self._mouse_pending:
            try:
                self.up()
            except Exception as exc:
                errors.append(exc)
        if self._right_pending:
            try:
                self.right_up()
            except Exception as exc:
                errors.append(exc)
        extra = getattr(self, "_extra_pending", None)
        if extra is not None:
            try:
                self._mouse_up_extra(extra)
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise InputError("退出清理失败: " + "; ".join(str(e) for e in errors)) from errors[0]

    def sleep_or_wait(self, seconds):
        time.sleep(seconds)

    def close(self):
        self.release_all()


class _BackgroundTransport:
    """PostMessage 传输：消息直接投递给目标窗口，不移动系统光标。"""

    WM_ACTIVATE = 0x0006
    WA_ACTIVE = 1
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202
    WM_RBUTTONDOWN = 0x0204
    WM_RBUTTONUP = 0x0205
    MK_LBUTTON = 0x0001
    MK_RBUTTON = 0x0002
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101

    def __init__(self, hwnd):
        self.hwnd = hwnd
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.PostMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        ]
        self._user32.PostMessageW.restype = wintypes.BOOL
        self._user32.GetClientRect.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.RECT),
        ]
        self._user32.GetClientRect.restype = wintypes.BOOL
        self._user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
        self._user32.MapVirtualKeyW.restype = wintypes.UINT
        self._last_activate = 0.0

    def client_rect(self):
        rect = wintypes.RECT()
        if not self._user32.GetClientRect(self.hwnd, ctypes.byref(rect)):
            raise InputError(f"GetClientRect 失败: {ctypes.get_last_error()}")
        return int(rect.right - rect.left), int(rect.bottom - rect.top)

    def post(self, msg, wparam=0, lparam=0):
        ctypes.set_last_error(0)
        ok = bool(self._user32.PostMessageW(self.hwnd, msg, wparam, lparam))
        if not ok:
            err = ctypes.get_last_error()
            raise InputError(
                f"PostMessage 失败 msg=0x{msg:04X}, Win32={err}；"
                "后台输入需要管理员权限（UIPI）"
            )

    def activate(self):
        now = time.monotonic()
        if now - self._last_activate > 0.8:
            self.post(self.WM_ACTIVATE, self.WA_ACTIVE, 0)
            self._last_activate = now

    def post_key(self, scan, up, extended=False):
        vk = int(self._user32.MapVirtualKeyW(int(scan), 1)) or int(scan)
        lparam = 1 | (int(scan) << 16)
        if extended:
            lparam |= 1 << 24
        if up:
            lparam |= (1 << 30) | (1 << 31)
        self.post(self.WM_KEYUP if up else self.WM_KEYDOWN, vk, lparam)

    def post_mouse(self, msg, x, y, wparam=0):
        lparam = (int(x) & 0xFFFF) | ((int(y) & 0xFFFF) << 16)
        self.post(msg, wparam, lparam)


class PcBackgroundInput(WindowsInput):
    """后台输入：PostMessage 键鼠，不抢前台、不移动系统光标。"""

    name = "windows-bg"
    max_contacts = 1

    def __init__(self, capture=None, hwnd=None, transport=None, client_size=None):
        if capture is not None:
            hwnd = capture.hwnd
            self.view_size = (int(capture.width), int(capture.height))
        else:
            self.view_size = tuple(client_size or (1920, 1080))
        if hwnd is None:
            raise ValueError("PcBackgroundInput 必须绑定目标 HWND")
        self.hwnd = hwnd
        self.client_size = self.view_size
        self._transport = transport or _BackgroundTransport(hwnd)
        self._actual_client = (
            tuple(client_size) if transport is not None and client_size
            else self._transport.client_rect()
        )
        self._pending_keys = {}
        self._mouse_pending = False
        self._right_pending = False
        self._last_activate = 0.0
        self._mouse_last = (self._actual_client[0] // 2, self._actual_client[1] // 2)

    def _to_client(self, x, y):
        vw, vh = self.view_size
        cw, ch = self._actual_client
        if not (0 <= x < vw and 0 <= y < vh):
            raise InputError(f"截图坐标越界: {(x, y)} / {(vw, vh)}")
        return int(round(x * cw / vw)), int(round(y * ch / vh))

    def _check_foreground(self):
        return

    def ensure_foreground(self, log=None):
        # 后台通道不要求前台，也不许把游戏切到前台
        return True

    def _activate(self):
        now = time.monotonic()
        if now - self._last_activate > 0.8:
            self._transport.activate()
            self._last_activate = now

    def key_down(self, key):
        self._activate()
        scan, extended = self._key_code(key)
        self._pending_keys[scan] = extended
        self._transport.post_key(scan, False, extended)

    def key_up(self, key):
        scan, extended = self._key_code(key)
        if isinstance(key, int):
            extended = self._pending_keys.get(scan, False)
        self._transport.post_key(scan, True, extended)
        self._pending_keys.pop(scan, None)

    def move_relative(self, dx, dy):
        dx, dy = self._cap_move_delta(dx, dy)
        cw, ch = self._actual_client
        x = max(0, min(cw - 1, cw // 2 + int(round(dx))))
        y = max(0, min(ch - 1, ch // 2 + int(round(dy))))
        self._activate()
        self._transport.post_mouse(self._transport.WM_MOUSEMOVE, x, y)

    def move_cursor(self, x, y, human=False):
        ax, ay = self._to_client(int(round(x)), int(round(y)))
        self._activate()
        self._transport.post_mouse(self._transport.WM_MOUSEMOVE, ax, ay)

    def down(self, x, y, human=True):
        ax, ay = self._to_client(int(round(x)), int(round(y)))
        self._mouse_last = (ax, ay)
        self._activate()
        self._transport.post_mouse(self._transport.WM_MOUSEMOVE, ax, ay)
        self._transport.post_mouse(
            self._transport.WM_LBUTTONDOWN, ax, ay, self._transport.MK_LBUTTON)
        self._mouse_pending = True

    def up(self):
        if not self._mouse_pending:
            return
        ax, ay = self._mouse_last
        self._transport.post_mouse(self._transport.WM_LBUTTONUP, ax, ay, 0)
        self._mouse_pending = False

    def tap(self, x, y, hold_ms=70, human=True):
        ax, ay = self._to_client(int(round(x)), int(round(y)))
        self._mouse_last = (ax, ay)
        self._activate()
        self._transport.post_mouse(self._transport.WM_MOUSEMOVE, ax, ay)
        self._transport.post_mouse(
            self._transport.WM_LBUTTONDOWN, ax, ay, self._transport.MK_LBUTTON)
        self._mouse_pending = True
        try:
            time.sleep(max(0.20, float(hold_ms) / 1000.0))
        finally:
            self.up()

    def left_click(self, hold_ms=70):
        """原地左键（后台 PostMessage）：沿用上次光标位置，不发 WM_MOUSEMOVE。"""
        ax, ay = self._mouse_last
        self._activate()
        self._transport.post_mouse(
            self._transport.WM_LBUTTONDOWN, ax, ay, self._transport.MK_LBUTTON)
        self._mouse_pending = True
        try:
            time.sleep(max(0.20, float(hold_ms) / 1000.0))
        finally:
            self.up()

    click = tap

    def right_down(self, x=None, y=None, human=False):
        if x is not None and y is not None:
            ax, ay = self._to_client(int(round(x)), int(round(y)))
        else:
            ax, ay = self._mouse_last
        self._mouse_last = (ax, ay)
        self._activate()
        self._transport.post_mouse(self._transport.WM_MOUSEMOVE, ax, ay)
        self._transport.post_mouse(
            self._transport.WM_RBUTTONDOWN, ax, ay, self._transport.MK_RBUTTON)
        self._right_pending = True

    def right_up(self):
        if not self._right_pending:
            return
        ax, ay = self._mouse_last
        self._transport.post_mouse(self._transport.WM_RBUTTONUP, ax, ay, 0)
        self._right_pending = False

