# -*- coding: utf-8 -*-
"""Step 3-B PC 前台输入与鼠标增益标定工具（默认 dry-run，绝不自动发真机输入）。

用法：
  py -3.12 tools/pc_input_calibrate.py --phase preflight
  py -3.12 tools/pc_input_calibrate.py --phase keys --arm --countdown 3
  py -3.12 tools/pc_input_calibrate.py --phase turn --arm --countdown 3 --dx 120
  py -3.12 tools/pc_input_calibrate.py --phase snapshot --tag 08_door_f

硬约束：
  · 未显式传 --arm 时：keys / turn 只输出结构化计划，绝不实例化 _Win32Transport
    或 WindowsInput，绝不发送任何真实键鼠输入；preflight / snapshot 本身零输入。
  · 绝不改写 config.py；`config.PC_MOTION["turn_ready"]` 始终由人保持 False。
  · 不修改 tools/pc_probe_readonly.py 的只读探针门禁，输入路径完全独立。
  · 每次最小输入（key_down / key_tap / tap / move_cursor / move_relative 及分段微步）
    之前都过 SafetyGuard：窗口必须仍在前台且 F12 未按下；最外层 finally 必 release_all()。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import pathlib
import re
import sys
import time
from ctypes import wintypes

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import hud  # noqa: E402
from core import map_align  # noqa: E402
from core.pc_platform import (  # noqa: E402
    CaptureError,
    PcCapture,
    WindowsInput,
)

import config  # noqa: E402

SCHEMA = 1
DEFAULT_OUT_DIR = ROOT / "pngshots" / "pc_calib_20261123"
DEFAULT_REPORT_DIR = ROOT / "docs"
SNAPSHOT_DIR = ROOT / "pngshots" / "pc_probe_20261123" / "report_subset"
REPORT_STEM = "Step3B_PC输入与鼠标标定报告_20261123"

# 中上 3D 背景带：避开 HUD 下缘、角色头部下缘与底部物品栏。
VIEW_BAND = (260, 180, 1660, 620)
VIEW_BAND_SIZE = (VIEW_BAND[2] - VIEW_BAND[0], VIEW_BAND[3] - VIEW_BAND[1])

FULLVIEW_BUTTON = (1656, 975)
CURSOR_SAFE_POINT = (960, 120)
FULLVIEW_FORBIDDEN_ZONE = (1580, 910, 1919, 1050)

SAFETY_NOTICE = (
    "请在倒计时结束前切到第五人格前台；"
    "执行期间按 F12 或切出窗口立即急停并释放全部按键！"
)

VK_F12 = 0x7B
ERROR_ACCESS_DENIED = 5
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20  # TokenElevation 信息类


# ==================== 安全互锁 ====================
class CalibrationAbortError(RuntimeError):
    """标定被急停（F12 / 失去前台）或安全门禁拒绝时抛出。"""


class SafetyGuard:
    """每次最小输入前检查前台窗口与 F12 急停开关。"""

    def __init__(self, hwnd, foreground_fn, abort_key_fn):
        self.hwnd = hwnd
        self.foreground_fn = foreground_fn
        self.abort_key_fn = abort_key_fn

    def check(self):
        if self.abort_key_fn():
            raise CalibrationAbortError("检测到 F12 急停")
        if self.foreground_fn() != self.hwnd:
            raise CalibrationAbortError("游戏窗口失去前台")


class GuardianInput:
    """薄包装：每一次最小输入前过 SafetyGuard；松键/清理永不被闸拦住。"""

    def __init__(self, inner, guard):
        self.inner = inner
        self.guard = guard

    def key_down(self, key):
        self.guard.check()
        self.inner.key_down(key)

    def key_up(self, key):
        # 急停/失焦后仍必须能把已按下的键放掉，否则会卡键。
        self.inner.key_up(key)

    def key_tap(self, key, hold_ms=90, human=True):
        self.guard.check()
        self.inner.key_tap(key, hold_ms=hold_ms, human=human)

    def tap(self, x, y, hold_ms=70, human=True):
        self.guard.check()
        self.inner.tap(x, y, hold_ms=hold_ms, human=human)

    def move_cursor(self, x, y, human=False):
        self.guard.check()
        self.inner.move_cursor(x, y, human=human)

    def move_relative(self, dx, dy):
        self.guard.check()
        self.inner.move_relative(dx, dy)

    def release_all(self):
        self.inner.release_all()


class _Win32PrivilegeApi:
    """UIPI 提权探测的 Win32 封装；单测可整对象注入伪实现。"""

    def __init__(self):
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        self.kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        self.kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel32.CloseHandle.restype = wintypes.BOOL
        self.user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        self.advapi32.OpenProcessToken.restype = wintypes.BOOL
        self.advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]
        self.advapi32.GetTokenInformation.restype = wintypes.BOOL

    def current_pid(self):
        return int(self.kernel32.GetCurrentProcessId())

    def pid_of_window(self, hwnd):
        pid = wintypes.DWORD()
        thread = self.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not thread:
            return None, int(ctypes.get_last_error())
        return int(pid.value), 0

    def current_elevation(self):
        # 伪句柄 (-1) 不可 CloseHandle；token_elevation 只关闭令牌句柄。
        return self.token_elevation(self.kernel32.GetCurrentProcess())

    def open_process(self, pid):
        handle = self.kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None, int(ctypes.get_last_error())
        return handle, 0

    def token_elevation(self, process_handle):
        token = wintypes.HANDLE()
        if not self.advapi32.OpenProcessToken(
                process_handle, TOKEN_QUERY, ctypes.byref(token)):
            return None, int(ctypes.get_last_error())
        try:
            elevation = wintypes.DWORD()
            length = wintypes.DWORD()
            if not self.advapi32.GetTokenInformation(
                    token, TOKEN_ELEVATION, ctypes.byref(elevation),
                    ctypes.sizeof(elevation), ctypes.byref(length)):
                return None, int(ctypes.get_last_error())
            return bool(elevation.value), 0
        finally:
            self.kernel32.CloseHandle(token)

    def close_handle(self, handle):
        if handle:
            self.kernel32.CloseHandle(handle)


def check_uipi_privilege(hwnd, api=None):
    """检查当前 Python 与目标游戏进程的提权差，判断 UIPI 是否会拦截 SendInput。

    返回 {current_elevated, target_elevated, access_denied, uipi_risk, reason, pid}。
    """
    api = api or _Win32PrivilegeApi()
    current_elevated = None
    target_elevated = None
    access_denied = False
    reasons = []

    try:
        current_elevated, current_error = api.current_elevation()
    except Exception as exc:  # 探测失败必须如实记录，不假装安全
        current_error = None
        reasons.append(f"读取当前进程提权状态失败: {exc}")
    if current_elevated is None and current_error is not None:
        reasons.append(f"无法确定当前进程提权状态（Win32={current_error}）")

    pid = None
    try:
        pid, pid_error = api.pid_of_window(hwnd)
    except Exception as exc:
        pid_error = None
        reasons.append(f"GetWindowThreadProcessId 失败: {exc}")
    if not pid:
        access_denied = True
        if pid_error is not None:
            reasons.append(
                f"无法取得游戏进程 PID（Win32={pid_error}）；可能窗口句柄失效")
    else:
        try:
            handle, open_error = api.open_process(pid)
        except Exception as exc:
            handle, open_error = None, None
            reasons.append(f"OpenProcess 异常: {exc}")
        if handle is None:
            if open_error == ERROR_ACCESS_DENIED:
                access_denied = True
                reasons.append("OpenProcess 返回拒绝访问（Win32=5，目标进程完整性级别更高）")
            elif open_error is not None:
                reasons.append(f"OpenProcess 失败（Win32={open_error}）")
        else:
            try:
                target_elevated, token_error = api.token_elevation(handle)
                if target_elevated is None and token_error == ERROR_ACCESS_DENIED:
                    access_denied = True
                    reasons.append("OpenProcessToken 返回拒绝访问（Win32=5）")
                elif target_elevated is None and token_error is not None:
                    reasons.append(f"GetTokenInformation 失败（Win32={token_error}）")
            except Exception as exc:
                reasons.append(f"读取目标进程令牌失败: {exc}")
            finally:
                try:
                    api.close_handle(handle)
                except Exception:
                    pass

    if target_elevated is True and current_elevated is False:
        reasons.append("当前进程未提权，目标进程已提权（UIPI 会拦截 SendInput）")
    if access_denied and current_elevated is False:
        reasons.append("当前进程未提权且目标进程不可查询，按 UIPI 高危处理")
    if not reasons:
        if current_elevated is True:
            reasons.append("当前进程已提权，UIPI 不阻塞 SendInput")
        elif current_elevated is False and target_elevated is False:
            reasons.append("当前与目标进程均未提权，UIPI 不阻塞 SendInput")
        else:
            reasons.append("权限状态未知，按保守口径不宣称安全")

    uipi_risk = bool(
        (current_elevated is False and (target_elevated is True or access_denied))
        or (current_elevated is None and access_denied)
    )
    return {
        "current_elevated": current_elevated,
        "target_elevated": target_elevated,
        "access_denied": bool(access_denied),
        "uipi_risk": uipi_risk,
        "reason": "；".join(reasons),
        "pid": pid,
    }


# ==================== 图像纯算法 ====================
def _band_crop(frame, band=VIEW_BAND):
    x0, y0, x1, y1 = (int(v) for v in band)
    return frame[y0:y1, x0:x1]


def _gray_band(frame, band=VIEW_BAND):
    crop = _band_crop(frame, band)
    if crop.size == 0:
        return None
    if crop.ndim == 3:
        crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return np.ascontiguousarray(crop.astype(np.float32))


def _pearson(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    da = a - a.mean()
    db = b - b.mean()
    denom = math.sqrt(float((da * da).sum()) * float((db * db).sum()))
    if denom < 1e-12:
        return 1.0 if float(np.max(np.abs(a - b))) < 1e-9 else 0.0
    return float(np.clip(float((da * db).sum()) / denom, -1.0, 1.0))


def _edge_ring(shape, ratio=0.15):
    height, width = int(shape[0]), int(shape[1])
    ey = max(1, int(round(height * ratio)))
    ex = max(1, int(round(width * ratio)))
    mask = np.ones((height, width), dtype=bool)
    if height - 2 * ey > 0 and width - 2 * ex > 0:
        mask[ey:height - ey, ex:width - ex] = False
    return mask


def _diff_pct(a, b, mask=None, threshold=18):
    if a.shape != b.shape or a.size == 0:
        return 0.0
    diff = cv2.absdiff(a, b)
    if diff.ndim == 3:
        diff = diff.max(axis=2)
    changed = diff > int(threshold)
    if mask is not None:
        changed = np.logical_and(changed, mask)
        total = int(mask.sum())
    else:
        total = int(changed.size)
    if total <= 0:
        return 0.0
    return float(changed.sum()) * 100.0 / float(total)


def measure_view_change(before, after, band=VIEW_BAND):
    """纯 3D 视野测量：像素变化率 + Hanning 相位相关位移 + 灰度 NCC。

    `cv2.phaseCorrelate(src, dst)` 返回 **dst 相对 src 的内容位移**：
    dst 内容右移 s ⇒ shift_x = +s；相机右转时 3D 背景左移 ⇒ shift_x < 0。
    """
    result = {
        "ok": False,
        "band": list(band),
        "full_diff_pct": 0.0,
        "edge_diff_pct": 0.0,
        "shift_x_px": None,
        "shift_y_px": None,
        "phase_response": 0.0,
        "ncc_similarity": 0.0,
        "reason": None,
    }
    a = _band_crop(before, band)
    b = _band_crop(after, band)
    if a.size == 0 or b.size == 0 or a.shape != b.shape:
        result["reason"] = "band_shape_mismatch"
        return result
    ring = _edge_ring(a.shape[:2])
    result["full_diff_pct"] = _diff_pct(a, b)
    result["edge_diff_pct"] = _diff_pct(a, b, mask=ring)

    ga = _gray_band(before, band)
    gb = _gray_band(after, band)
    if ga is None or gb is None or ga.shape != gb.shape:
        result["reason"] = "gray_shape_mismatch"
        return result
    result["ncc_similarity"] = _pearson(ga, gb)
    try:
        height, width = ga.shape
        window = cv2.createHanningWindow((width, height), cv2.CV_32F)
        shift, response = cv2.phaseCorrelate(ga, gb, window)
        result["shift_x_px"] = float(shift[0])
        result["shift_y_px"] = float(shift[1])
        result["phase_response"] = float(response)
        result["ok"] = True
    except cv2.error as exc:  # pragma: no cover - OpenCV 缺能力时才走
        result["reason"] = f"phase_correlate_failed: {exc}"
    return result


def frame_similarity(before, after, band=VIEW_BAND):
    """扫描闭环用的轻量相似度（只算灰度 Pearson，不跑相位相关）。"""
    a = _gray_band(before, band)
    b = _gray_band(after, band)
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    return _pearson(a, b)


def estimate_deg_per_px_from_scan(step_dx, similarities, leave_thresh=0.45,
                                  return_thresh=0.78):
    """从 360° 步进闭环的相似度曲线估计 deg_per_px（三点抛物线求亚步峰）。"""
    similarities = [float(s) for s in similarities]
    result = {
        "ok": False,
        "reason": None,
        "deg_per_px": None,
        "total_dx_360": None,
        "peak_step": None,
        "peak_similarity": None,
        "peak_delta": 0.0,
        "min_similarity": min(similarities) if similarities else 1.0,
        "step_dx": float(step_dx),
        "leave_thresh": float(leave_thresh),
        "return_thresh": float(return_thresh),
        "steps": len(similarities),
    }
    if float(step_dx) <= 0:
        result["reason"] = "invalid_step_dx"
        return result
    if len(similarities) < 3:
        result["reason"] = "insufficient_steps"
        return result

    first_leave = None
    for index in range(2, len(similarities)):
        if similarities[index] < leave_thresh:
            first_leave = index
            break
    if first_leave is None:
        result["reason"] = "no_rotation_detected"
        return result

    peak_index = None
    peak_value = -1.0
    for index in range(first_leave + 1, len(similarities)):
        value = similarities[index]
        # 防倍频混叠：一旦已锁定第 1 圈返回峰，再出现低于离开阈值的步就说明已跨出该峰窗口
        # （进入第 2..N 圈离开段），必须立刻停搜，绝不让后续谐波峰覆盖第 1 圈结果。
        if peak_index is not None and value < leave_thresh:
            break
        left = similarities[index - 1]
        right = similarities[index + 1] if index + 1 < len(similarities) else None
        is_local_max = value >= left and (right is None or value >= right)
        if value >= return_thresh and is_local_max and value > peak_value:
            peak_index, peak_value = index, value
    if peak_index is None:
        result["reason"] = "did_not_complete_360"
        return result

    delta = 0.0
    if 0 < peak_index < len(similarities) - 1:
        left, center, right = (similarities[peak_index - 1],
                               similarities[peak_index],
                               similarities[peak_index + 1])
        denominator = left - 2.0 * center + right
        if abs(denominator) > 1e-12:
            delta = 0.5 * (left - right) / denominator
        delta = float(np.clip(delta, -0.5, 0.5))

    refined_step = float(peak_index) + delta
    total_dx = refined_step * float(step_dx)
    if total_dx <= 0:
        result["reason"] = "invalid_peak"
        return result

    result.update({
        "ok": True,
        "reason": None,
        "deg_per_px": 360.0 / total_dx,
        "total_dx_360": total_dx,
        "peak_step": int(peak_index),
        "peak_similarity": float(peak_value),
        "peak_delta": delta,
    })
    return result


# ==================== 通用工具 ====================
def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return _jsonable(value.tolist())
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, pathlib.Path):
        return str(value)
    return value


def safe_png_name(tag):
    """把用户标签收束成单层、安全、可复现的 PNG 文件名。"""
    name = pathlib.Path(str(tag).replace("\\", "/")).name
    name = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "_", name).strip("._")
    if not name:
        raise ValueError("截图标签为空或全是非法字符")
    if not name.lower().endswith(".png"):
        name += ".png"
    return name


def _write_png(frame, path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError(f"PNG 编码失败：{path}")
    encoded.tofile(str(path))
    return path


def parse_keys(value):
    keys = [part.strip().lower() for part in str(value or "").split(",") if part.strip()]
    allowed = ("w", "g", "q", "tab")
    bad = [key for key in keys if key not in allowed]
    if bad:
        raise ValueError(f"未知按键 {bad}；只支持 {list(allowed)}")
    return tuple(keys)


def _capture_dpi_awareness(capture):
    api = getattr(capture, "_window_api", None)
    return getattr(api, "dpi_awareness", None)


def _safe_is_open(reader, frame, notes=None):
    try:
        return bool(reader.is_open(frame))
    except Exception as exc:
        if notes is not None:
            notes.append(f"MapReader.is_open 失败: {exc}")
        return None


def _gate_score(frame, reader):
    gate = hud.MAP_OPEN_GATE
    roi = tuple(gate["roi"])
    anchor = gate.get("anchor")
    if anchor:
        pad = int(anchor["pad"])
        tw, th = anchor["template_size"]
        roi = (anchor["x"] - pad, anchor["y"] - pad,
               anchor["x"] + tw + pad, anchor["y"] + th + pad)
    bank = getattr(reader, "bank", None)
    if bank is None:
        return {"score": None, "threshold": float(gate["threshold"]),
                "roi": list(roi), "error": "模板库不可用"}
    score, location = bank.best_score(frame, gate["tpl"], roi=roi)
    return {
        "score": float(score),
        "threshold": float(gate["threshold"]),
        "roi": list(roi),
        "best_xy": list(location) if location is not None else None,
    }


def _q_scan_reading(frame):
    ocr = hud.get_ocr(hud.OCR_PANEL)
    band = tuple(getattr(config, "Q_SCAN_VALUE_BAND", (830, 825, 1150, 880)))
    x1, y1, x2, y2 = band
    crop = np.ascontiguousarray(frame[y1:y2, x1:x2])
    res, _ = ocr(crop) if crop.size else (None, None)
    texts = [row[1] for row in (res or [])]
    digits = []
    for text in texts:
        for token in re.findall(r"\d+", text):
            digits.append(int(token))
    return {
        "ocr_band": list(band),
        "texts": texts,
        "has_total_value_label": any("总价值" in text for text in texts),
        "max_number": max(digits) if digits else None,
    }


# ==================== 执行上下文 ====================
class CalibrationContext:
    """把采集 / 输入 / 安全闸 / 保存目录收在一个可注入依赖的上下文里。"""

    def __init__(self, capture=None, inp=None, guard=None, sleep_fn=time.sleep,
                 out_dir=DEFAULT_OUT_DIR, report_dir=DEFAULT_REPORT_DIR,
                 snapshot_dir=SNAPSHOT_DIR, map_reader=None, aligner=None,
                 uipi_check=None, hud_module=None):
        self.capture = capture
        self.raw_input = inp
        self.guard = guard
        self.inp = GuardianInput(inp, guard) if inp is not None else None
        self.sleep_fn = sleep_fn
        self.out_dir = pathlib.Path(out_dir)
        self.report_dir = pathlib.Path(report_dir)
        self.snapshot_dir = pathlib.Path(snapshot_dir)
        self.map_reader = map_reader or hud.MapReader()
        self.aligner = aligner
        self.uipi_check = uipi_check or check_uipi_privilege
        self.hud = hud_module or hud
        self.steps = []
        self.saved = []
        self.notes = []
        self.cleanup_state = None
        self._sequence = 0

    def step(self, action, **fields):
        self._sequence += 1
        record = {"seq": self._sequence, "action": action}
        record.update(fields)
        self.steps.append(record)
        return record

    def sleep(self, seconds):
        seconds = max(0.0, float(seconds))
        if seconds > 0:
            self.sleep_fn(seconds)

    def grab(self):
        if self.capture is None:
            raise RuntimeError("当前阶段没有采集器")
        return self.capture.grab()

    def save(self, frame, name):
        path = _write_png(frame, self.out_dir / safe_png_name(name))
        self.saved.append(str(path))
        return path

    def save_to(self, frame, directory, name):
        path = _write_png(frame, pathlib.Path(directory) / safe_png_name(name))
        self.saved.append(str(path))
        return path


# ==================== 阶段：preflight（纯零输入） ====================
def phase_preflight(ctx, armed=False):
    checks = {}
    capture = ctx.capture
    checks["hwnd"] = int(getattr(capture, "hwnd", 0) or 0)
    checks["dpi_awareness"] = _capture_dpi_awareness(capture)
    client_size = (int(getattr(capture, "width", 0)), int(getattr(capture, "height", 0)))
    expected_size = tuple(getattr(capture, "expected_size", config.PC_CLIENT_SIZE))
    checks["client_size"] = list(client_size)
    checks["expected_size"] = list(expected_size)
    checks["size_ok"] = client_size == expected_size
    checks["backend"] = getattr(capture, "backend_name", None)
    checks["degraded"] = bool(getattr(capture, "degraded", False))
    checks["degrade_count"] = int(getattr(capture, "degrade_count", 0) or 0)
    checks["degrade_reason"] = getattr(capture, "degrade_reason", None)

    frame = ctx.grab()
    ctx.save(frame, "00_preflight.png")
    checks["map_open"] = _safe_is_open(ctx.map_reader, frame, ctx.notes)
    checks["uipi"] = None
    if checks["hwnd"]:
        try:
            checks["uipi"] = ctx.uipi_check(checks["hwnd"])
        except Exception as exc:
            checks["uipi"] = {"uipi_risk": True, "reason": f"UIPI 检测失败: {exc}"}
    uipi_risk = bool((checks["uipi"] or {}).get("uipi_risk"))

    notes = []
    if not checks["size_ok"]:
        notes.append(f"客户区 {client_size} 与期望 {expected_size} 不符，拒绝拉伸坐标。")
    if checks["degraded"]:
        notes.append("采集已降级到桌面级后端，画质/遮挡风险高，建议先修复 WGC。")
    if uipi_risk:
        notes.append("UIPI 风险：建议以管理员身份重新运行本脚本，或触发止损门评估回 MuMu。")
    notes.append("PC_MOTION[\"turn_ready\"] 保持 False；本工具不会改写 config.py。")

    checks_ok = bool(checks["size_ok"] and not checks["degraded"]
                     and not uipi_risk and checks["map_open"] is not None)
    verdict = ("PREFLIGHT_OK" if checks_ok else "BLOCKED_STOP_LOSS")
    return {
        "ok": checks_ok,
        "verdict": verdict,
        "reason": None if checks_ok else "preflight_checks_failed",
        "checks": checks,
        "measurements": {"map_open": checks["map_open"], "uipi_risk": uipi_risk},
        "notes": notes,
        "dry_run": not armed,
    }


# ==================== 阶段：keys（需 --arm） ====================
def phase_keys(ctx, keys=("w", "g", "q", "tab")):
    measurements = {}
    runtime_state = {"map_open": False, "bag_open": False}
    reader = ctx.map_reader
    before = ctx.grab()
    ctx.save(before, "01_keys_before.png")
    measurements["before_map_open"] = _safe_is_open(reader, before, ctx.notes)

    ok = True
    try:
        for key in keys:
            if key == "w":
                ctx.step("key_down", key="w", hold_ms=350)
                ctx.inp.key_down("w")
                ctx.sleep(0.35)
                ctx.step("key_up", key="w")
                ctx.inp.key_up("w")
                ctx.sleep(0.35)
                forward = ctx.grab()
                ctx.save(forward, "key_w_forward.png")
                pos = measure_view_change(before, forward)

                ctx.step("key_down", key="s", hold_ms=350)
                ctx.inp.key_down("s")
                ctx.sleep(0.35)
                ctx.step("key_up", key="s")
                ctx.inp.key_up("s")
                ctx.sleep(0.35)
                returned = ctx.grab()
                ctx.save(returned, "key_w_return.png")
                back = measure_view_change(before, returned)
                measurements["w"] = {
                    "forward": pos,
                    "return": back,
                    "return_ncc": back["ncc_similarity"],
                }
                if pos["full_diff_pct"] < 0.5:
                    ok = False
                    ctx.notes.append("按 W 后画面几乎没变，键盘输入可能被拦截。")

            elif key == "g":
                ctx.step("key_tap", key="g", hold_ms=90)
                ctx.inp.key_tap("g", hold_ms=90, human=False)
                ctx.sleep(0.60)
                opened_frame = ctx.grab()
                ctx.save(opened_frame, "key_g_open.png")
                opened = _safe_is_open(reader, opened_frame, ctx.notes)
                runtime_state["map_open"] = bool(opened)
                g_result = {
                    "open": opened,
                    "open_gate": _gate_score(opened_frame, reader),
                    "fullview": None,
                    "closed": None,
                }
                if opened:
                    ctx.step("tap", x=FULLVIEW_BUTTON[0], y=FULLVIEW_BUTTON[1],
                             note="点击全览")
                    ctx.inp.tap(FULLVIEW_BUTTON[0], FULLVIEW_BUTTON[1],
                                hold_ms=70, human=False)
                    # 硬约定：点完全览必须立刻把光标移离右下角按钮区，防白指针遮模板。
                    ctx.step("move_cursor", x=CURSOR_SAFE_POINT[0], y=CURSOR_SAFE_POINT[1],
                             note="立即移离右下角按钮区 (1580..1919, 910..1050)")
                    ctx.inp.move_cursor(CURSOR_SAFE_POINT[0], CURSOR_SAFE_POINT[1])
                    ctx.sleep(0.45)
                    full_frame = ctx.grab()
                    ctx.save(full_frame, "key_g_fullview.png")
                    fullview = {
                        "gate": _gate_score(full_frame, reader),
                        "align": None,
                    }
                    if ctx.aligner is not None:
                        try:
                            fullview["align"] = _jsonable(ctx.aligner.locate(full_frame, "f1"))
                        except Exception as exc:
                            fullview["align_error"] = repr(exc)
                    g_result["fullview"] = fullview

                    ctx.step("key_tap", key="g", hold_ms=90, note="关图")
                    ctx.inp.key_tap("g", hold_ms=90, human=False)
                    ctx.sleep(0.50)
                    closed_frame = ctx.grab()
                    ctx.save(closed_frame, "key_g_close.png")
                    closed = _safe_is_open(reader, closed_frame, ctx.notes)
                    g_result["closed"] = (False if closed is None else not closed)
                    runtime_state["map_open"] = bool(closed)
                    if not g_result["closed"]:
                        ok = False
                        ctx.notes.append("再按 G 后地图仍未关闭，开图态可能残留。")
                else:
                    ok = False
                    ctx.notes.append("按 G 未检测到地图界面，开图键可能被拦截。")
                measurements["g"] = g_result

            elif key == "q":
                ctx.step("key_tap", key="q", hold_ms=90)
                ctx.inp.key_tap("q", hold_ms=90, human=False)
                ctx.sleep(0.45)
                scan_frame = ctx.grab()
                ctx.save(scan_frame, "key_q_scan.png")
                measurements["q"] = _q_scan_reading(scan_frame)

            elif key == "tab":
                ctx.step("key_tap", key="tab", hold_ms=90)
                ctx.inp.key_tap("tab", hold_ms=90, human=False)
                ctx.sleep(0.45)
                bag_frame = ctx.grab()
                ctx.save(bag_frame, "key_tab_open.png")
                bag_read = ctx.hud.BackpackReader().read(bag_frame)
                runtime_state["bag_open"] = True
                ctx.step("key_tap", key="tab", hold_ms=90, note="关背包")
                ctx.inp.key_tap("tab", hold_ms=90, human=False)
                ctx.sleep(0.45)
                bag_closed = ctx.grab()
                ctx.save(bag_closed, "key_tab_close.png")
                runtime_state["bag_open"] = False
                # 空背包兜底：准备房背包价值本来就是 0，BackpackReader 会返回 None，
                # 旧口径会把「界面正常开关」误判成 BLOCKED。改用开包帧 vs 关包帧的画面变化率
                # 判断界面是否真的打开过；只有画面静止（<5%）才算 Tab 没生效。
                tab_diff = measure_view_change(bag_frame, bag_closed)["full_diff_pct"]
                tab_toggled = bool(tab_diff >= 5.0)
                measurements["tab"] = {
                    "open_value": bag_read,
                    "open_frame": str(ctx.saved[-2]) if len(ctx.saved) >= 2 else None,
                    "closed_frame": str(ctx.saved[-1]),
                    "toggle_diff_pct": tab_diff,
                    "ui_toggled": tab_toggled,
                }
                if bag_read is None:
                    if not tab_toggled:
                        ok = False
                        ctx.notes.append("Tab 背包价值读不出（界面未开或 OCR 失败）。")
                    else:
                        ctx.notes.append(
                            "Tab 背包界面已正常开关（空包价值 0 时 BackpackReader 返回 None）。")
    finally:
        try:
            ctx.inp.release_all()
        except Exception as exc:
            ctx.notes.append(f"release_all 失败: {exc}")
        try:
            state_frame = ctx.grab()
            runtime_state["map_open_after"] = _safe_is_open(reader, state_frame, ctx.notes)
            runtime_state["bag_open_after"] = runtime_state.get("bag_open", False)
            ctx.save(state_frame, "99_keys_cleanup.png")
        except Exception as exc:
            runtime_state["cleanup_error"] = repr(exc)
        ctx.cleanup_state = runtime_state

    verdict = "READY_FOR_REVIEW" if ok else "BLOCKED_STOP_LOSS"
    return {
        "ok": ok,
        "verdict": verdict,
        "reason": None if ok else "keys_checks_failed",
        "measurements": measurements,
        "checks": {"keys": list(keys)},
        "notes": [],
        "cleanup_state": runtime_state,
    }


# ==================== 阶段：turn（需 --arm） ====================
def _chunked_move(ctx, total_dx, chunk_px, interval_s=0.0, send_limit=160):
    total_dx = int(round(total_dx))
    if total_dx == 0:
        return
    sign = 1 if total_dx > 0 else -1
    remaining = abs(total_dx)
    chunk = max(1, min(int(chunk_px), int(send_limit), remaining))
    while remaining > 0:
        step = min(chunk, remaining) * sign
        ctx.inp.move_relative(step, 0)
        ctx.step("move_relative", dx=step, dy=0)
        remaining -= abs(step)
        if remaining > 0 and interval_s > 0:
            ctx.sleep(interval_s)


def _scan_rotation(ctx, base_frame, step_dx, max_steps, leave_thresh=0.45,
                   return_thresh=0.78):
    """正向步进扫描；进入返回峰窗口后连续两步下降即提前停转。"""
    similarities = [1.0]
    steps = []
    left_start = False
    peak_value = -1.0
    peak_step = None
    declines = 0
    previous = 1.0
    for step in range(1, int(max_steps) + 1):
        _chunked_move(ctx, int(step_dx), chunk_px=40, interval_s=0.02, send_limit=40)
        ctx.sleep(0.15)
        frame = ctx.grab()
        similarity = frame_similarity(base_frame, frame)
        similarities.append(similarity)
        steps.append({"step": step, "similarity": float(similarity)})
        if not left_start and similarity < leave_thresh:
            left_start = True
        if left_start:
            # 已找到返回峰后即使相似度重新掉到 leave_thresh 以下也**不得清空 peak_step**，
            # 否则 declines 计数归零、早停永远触发不了（step40 曾因此扫到 max_steps）。
            if similarity >= return_thresh and similarity >= peak_value:
                peak_value = similarity
                peak_step = step
                declines = 0
            elif peak_step is not None and similarity < previous:
                declines += 1
        previous = similarity
        if peak_step is not None and declines >= 2:
            break
    return similarities, steps, peak_step


def phase_turn(ctx, dx=120, chunk_px=20, linearity_dx=160, scan_360=True,
               scan_step_dx=20, scan_max_steps=85):
    measurements = {}
    reader = ctx.map_reader
    f0 = ctx.grab()
    ctx.save(f0, "turn_f0.png")
    initial_open = _safe_is_open(reader, f0, ctx.notes)
    if initial_open is None:
        return {
            "ok": False, "verdict": "ABORTED", "reason": "map_state_unreadable",
            "measurements": {"map_open": None}, "checks": {}, "notes": [],
        }
    if initial_open:
        return {
            "ok": False, "verdict": "ABORTED", "reason": "map_open",
            "measurements": {"map_open": True}, "checks": {"map_open_initial": True},
            "notes": ["地图界面开着，拒绝发送任何鼠标输入；请先关图再跑 turn。"],
        }

    hwnd = int(getattr(ctx.capture, "hwnd", 0) or 0)
    uipi = None
    if hwnd:
        try:
            uipi = ctx.uipi_check(hwnd)
        except Exception as exc:
            uipi = {"uipi_risk": True, "reason": f"UIPI 检测失败: {exc}"}
    if (uipi or {}).get("uipi_risk"):
        return {
            "ok": False, "verdict": "BLOCKED_STOP_LOSS", "reason": "uipi_blocked",
            "measurements": {"uipi": uipi}, "checks": {"uipi": uipi},
            "notes": ["UIPI 可能拦截 SendInput：建议管理员运行或评估回 MuMu。"],
        }

    runtime_state = {"map_open": False, "bag_open": False}
    try:
        _chunked_move(ctx, dx, chunk_px, interval_s=0.02)
        ctx.sleep(0.30)
        pos_frame = ctx.grab()
        ctx.save(pos_frame, "turn_pos.png")
        pos = measure_view_change(f0, pos_frame)

        _chunked_move(ctx, -dx, chunk_px, interval_s=0.02)
        ctx.sleep(0.30)
        ret_frame = ctx.grab()
        ctx.save(ret_frame, "turn_ret.png")
        ret = measure_view_change(f0, ret_frame)
        measurements["dx"] = int(dx)
        measurements["chunk_px"] = int(chunk_px)
        measurements["pos"] = pos
        measurements["ret"] = ret
        measurements["return_ncc"] = ret["ncc_similarity"]

        # ---- 线性度对照：1×linearity_dx vs 4×(linearity_dx//4) ----
        lin0 = ctx.grab()
        ctx.save(lin0, "turn_lin0.png")
        segment = max(1, min(int(linearity_dx), 160))
        _chunked_move(ctx, linearity_dx, segment, interval_s=0.0, send_limit=160)
        ctx.sleep(0.30)
        lin1 = ctx.grab()
        ctx.save(lin1, "turn_lin1.png")
        measure_1 = measure_view_change(lin0, lin1)
        _chunked_move(ctx, -linearity_dx, segment, interval_s=0.0, send_limit=160)
        ctx.sleep(0.30)

        quarter = int(linearity_dx) // 4
        quarters_total = quarter * 4
        for _ in range(4):
            if quarter > 0:
                _chunked_move(ctx, quarter, quarter, interval_s=0.0, send_limit=160)
                ctx.sleep(0.03)
        ctx.sleep(0.30)
        lin4 = ctx.grab()
        ctx.save(lin4, "turn_lin4.png")
        measure_4 = measure_view_change(lin0, lin4)
        _chunked_move(ctx, -quarters_total, max(1, quarter), interval_s=0.03,
                      send_limit=160)
        ctx.sleep(0.30)

        shift_1 = measure_1["shift_x_px"]
        shift_4 = measure_4["shift_x_px"]
        ratio = None
        if shift_1 is not None and shift_4 is not None:
            ratio = abs(float(shift_4)) / max(abs(float(shift_1)), 1e-6)
        measurements["linearity"] = {
            "dx": int(linearity_dx),
            "shift_x_1": shift_1,
            "shift_x_4": shift_4,
            "ratio": ratio,
            "one": measure_1,
            "four": measure_4,
        }

        # ---- 子测 2：360° 闭环 ----
        scan = None
        if scan_360:
            if pos["edge_diff_pct"] < 1.0:
                scan = {
                    "ok": False, "reason": "no_rotation_detected", "skipped": True,
                    "deg_per_px": None, "total_dx_360": None,
                    "peak_step": None, "peak_similarity": None,
                    "min_similarity": 1.0, "step_dx": float(scan_step_dx),
                    "leave_thresh": 0.45, "return_thresh": 0.78, "steps": 0,
                    "similarities": [1.0],
                }
            else:
                scan0 = ctx.grab()
                ctx.save(scan0, "turn_scan_f0.png")
                similarities, scan_steps, peak_step = _scan_rotation(
                    ctx, scan0, scan_step_dx, scan_max_steps)
                ctx.save(ctx.grab(), "turn_scan_end.png")
                scan = estimate_deg_per_px_from_scan(
                    scan_step_dx, similarities, leave_thresh=0.45, return_thresh=0.78)
                scan.update({
                    "step_dx": int(scan_step_dx),
                    "similarities": similarities,
                    "scan_steps": scan_steps,
                    "early_stop_peak_step": peak_step,
                    "max_steps": int(scan_max_steps),
                })
            measurements["scan"] = scan
    finally:
        try:
            ctx.inp.release_all()
        except Exception as exc:
            ctx.notes.append(f"release_all 失败: {exc}")
        try:
            state_frame = ctx.grab()
            runtime_state["map_open_after"] = _safe_is_open(reader, state_frame, ctx.notes)
            ctx.save(state_frame, "99_turn_cleanup.png")
        except Exception as exc:
            runtime_state["cleanup_error"] = repr(exc)
        ctx.cleanup_state = runtime_state

    no_rotation = bool(pos["edge_diff_pct"] < 1.0)
    scan_reason = (measurements.get("scan") or {}).get("reason")
    if scan_reason == "no_rotation_detected":
        no_rotation = True

    if no_rotation:
        ok, verdict, reason = False, "BLOCKED_STOP_LOSS", "no_rotation_detected"
        ctx.notes.append("正向 dx 后画面几乎不变：SendInput 可能被拦截或窗口不在前台。")
    elif scan is not None and scan.get("ok"):
        ok, verdict, reason = True, "READY_FOR_REVIEW", None
        ctx.notes.append(
            "deg_per_px 已闭环收敛；仍需人工复核，且 PC_MOTION[\"turn_ready\"] 保持 False。")
    elif scan is not None and scan.get("reason") == "did_not_complete_360":
        ok, verdict, reason = False, "BLOCKED_STOP_LOSS", "did_not_complete_360"
        ctx.notes.append("扫描未在 max_steps 内回到起点峰，退止损门评估。")
    else:
        ok, verdict, reason = False, "INCONCLUSIVE", scan_reason or "scan_disabled"
        ctx.notes.append("未做 360° 闭环，deg_per_px 未标定，不得放开 turn_ready。")

    return {
        "ok": ok,
        "verdict": verdict,
        "reason": reason,
        "measurements": measurements,
        "checks": {"map_open_initial": False, "uipi": uipi},
        "notes": [],
        "cleanup_state": runtime_state,
    }


# ==================== 阶段：snapshot（纯零输入） ====================
def phase_snapshot(ctx, tag):
    frame = ctx.grab()
    saved = ctx.save_to(frame, ctx.snapshot_dir, tag)
    readings = {"saved": str(saved), "size": [int(frame.shape[1]), int(frame.shape[0])]}
    for name, factory in (
            ("door_prompt", ctx.hud.DoorPromptReader),
            ("pickup", ctx.hud.PickupReader),
            ("settle", ctx.hud.SettleReader),
            ("submit_button", ctx.hud.SubmitButtonReader)):
        try:
            value = factory().read(frame)
            if isinstance(value, dict) and isinstance(value.get("texts"), list):
                value["texts"] = value["texts"][:30]
            readings[name] = _jsonable(value)
        except Exception as exc:
            readings[name] = {"error": repr(exc)}
    return {
        "ok": True,
        "verdict": "SNAPSHOT_OK",
        "reason": None,
        "measurements": readings,
        "checks": {"tag": tag},
        "notes": [],
    }


# ==================== 计划（dry-run） ====================
def _plan_moves(add, total_dx, chunk_px, interval_s, send_limit=160):
    total_dx = int(round(total_dx))
    if total_dx == 0:
        return
    sign = 1 if total_dx > 0 else -1
    remaining = abs(total_dx)
    chunk = max(1, min(int(chunk_px), int(send_limit), remaining))
    while remaining > 0:
        step = min(chunk, remaining) * sign
        add("move_relative", dx=step, dy=0)
        remaining -= abs(step)
        if remaining > 0 and interval_s > 0:
            add("sleep", seconds=interval_s)


def build_keys_plan(keys):
    steps = []
    sequence = 0

    def add(action, **fields):
        nonlocal sequence
        sequence += 1
        record = {"seq": sequence, "action": action}
        record.update(fields)
        steps.append(record)

    add("grab", tag="01_keys_before")
    add("map_open_check", note="仅记录，不因开图拒绝 keys")
    for key in keys:
        if key == "w":
            add("key_down", key="w", hold_ms=350)
            add("key_up", key="w")
            add("sleep", seconds=0.35)
            add("grab", tag="key_w_forward")
            add("measure_view_change", before="01_keys_before", after="key_w_forward")
            add("key_down", key="s", hold_ms=350)
            add("key_up", key="s")
            add("sleep", seconds=0.35)
            add("grab", tag="key_w_return")
            add("measure_return_ncc", before="01_keys_before", after="key_w_return")
        elif key == "g":
            add("key_tap", key="g", hold_ms=90)
            add("sleep", seconds=0.60)
            add("grab", tag="key_g_open")
            add("map_open_check", note="未打开则跳过全览点击，且不发关图 G")
            add("tap", x=FULLVIEW_BUTTON[0], y=FULLVIEW_BUTTON[1], condition="map_open")
            add("move_cursor", x=CURSOR_SAFE_POINT[0], y=CURSOR_SAFE_POINT[1],
                condition="map_open", note="立即移离 (1580..1919, 910..1050)")
            add("sleep", seconds=0.45)
            add("grab", tag="key_g_fullview")
            add("map_align_locate", floor="f1", condition="map_open")
            add("key_tap", key="g", hold_ms=90, condition="map_open", note="关图")
            add("sleep", seconds=0.50)
            add("grab", tag="key_g_close")
            add("map_open_check", expect=False, condition="map_open")
        elif key == "q":
            add("key_tap", key="q", hold_ms=90)
            add("sleep", seconds=0.45)
            add("grab", tag="key_q_scan")
            add("ocr", band="config.Q_SCAN_VALUE_BAND")
        elif key == "tab":
            add("key_tap", key="tab", hold_ms=90)
            add("sleep", seconds=0.45)
            add("grab", tag="key_tab_open")
            add("backpack_read")
            add("key_tap", key="tab", hold_ms=90, note="关背包")
            add("sleep", seconds=0.45)
            add("grab", tag="key_tab_close")
            add("measure_view_change", before="key_tab_open", after="key_tab_close",
                note="空包价值 0 时用界面开关变化率兜底（<5% 才判 Tab 未生效）")
    return steps


def build_turn_plan(dx, chunk_px, linearity_dx, scan_360, scan_step_dx, scan_max_steps):
    steps = []
    sequence = 0

    def add(action, **fields):
        nonlocal sequence
        sequence += 1
        record = {"seq": sequence, "action": action}
        record.update(fields)
        steps.append(record)

    add("grab", tag="turn_f0")
    add("map_open_check", expect=False, note="地图开着则 ABORTED、零鼠标输入")
    _plan_moves(add, dx, chunk_px, 0.02)
    add("sleep", seconds=0.30)
    add("grab", tag="turn_pos")
    add("measure_view_change", before="turn_f0", after="turn_pos")
    _plan_moves(add, -dx, chunk_px, 0.02)
    add("sleep", seconds=0.30)
    add("grab", tag="turn_ret")
    add("measure_return_ncc", before="turn_f0", after="turn_ret")

    add("grab", tag="turn_lin0")
    segment = max(1, min(int(linearity_dx), 160))
    _plan_moves(add, linearity_dx, segment, 0.0, send_limit=160)
    add("sleep", seconds=0.30)
    add("grab", tag="turn_lin1")
    add("measure_shift_x", before="turn_lin0", after="turn_lin1")
    _plan_moves(add, -linearity_dx, segment, 0.0, send_limit=160)
    add("sleep", seconds=0.30)

    quarter = int(linearity_dx) // 4
    for _ in range(4):
        if quarter > 0:
            _plan_moves(add, quarter, quarter, 0.0, send_limit=160)
            add("sleep", seconds=0.03)
    add("sleep", seconds=0.30)
    add("grab", tag="turn_lin4")
    add("measure_shift_x", before="turn_lin0", after="turn_lin4")
    _plan_moves(add, -(quarter * 4), max(1, quarter), 0.03, send_limit=160)
    add("sleep", seconds=0.30)

    if scan_360:
        add("scan_360", step_dx=int(scan_step_dx), max_steps=int(scan_max_steps),
            send_limit=40, leave_thresh=0.45, return_thresh=0.78,
            note="每步 40px 拆段；进入返回峰后连续 2 步下降即停")
        add("estimate_deg_per_px_from_scan")
    return steps


# ==================== 报告 ====================
def _base_result(phase, dry_run, armed):
    return {
        "schema": SCHEMA,
        "title": "Step 3-B PC 输入与鼠标增益标定",
        "tool": "tools/pc_input_calibrate.py",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase,
        "dry_run": bool(dry_run),
        "armed": bool(armed),
        "verdict": "DRY_RUN" if dry_run else None,
        "ok": False,
        "reason": None,
        "steps": [],
        "measurements": {},
        "checks": {},
        "notes": [],
        "frames": [],
        "cleanup_state": None,
        "turn_ready": bool(config.PC_MOTION.get("turn_ready", False)),
        "uipi_risk": None,
    }


def _markdown_report(payload):
    lines = [
        "# Step 3-B PC 输入与鼠标增益标定报告（2026-11-23）",
        "",
        f"- 生成时间：{payload.get('generated_at')}",
        f"- 阶段：`{payload.get('phase')}`；`dry_run={payload.get('dry_run')}`；"
        f"`armed={payload.get('armed')}`",
        f"- 判决：**{payload.get('verdict')}**"
        + (f"（原因：`{payload.get('reason')}`）" if payload.get("reason") else ""),
        f"- `PC_MOTION[\"turn_ready\"] = {payload.get('turn_ready')}`（本工具绝不改写 config.py）",
        "",
        "## 结构化步骤",
        "",
    ]
    steps = payload.get("steps") or []
    if not steps:
        lines.append("（本阶段为零输入读数，无输入步骤）")
    else:
        shown = steps[:80]
        for step in shown:
            extra = ", ".join(
                f"{key}={value}" for key, value in step.items()
                if key not in ("seq", "action"))
            lines.append(f"{step.get('seq')}. `{step.get('action')}`"
                         + (f"（{extra}）" if extra else ""))
        if len(steps) > len(shown):
            lines.append(f"（另有 {len(steps) - len(shown)} 步未在 Markdown 展开，见 JSON）")
    lines += ["", "## 测量", "", "```json",
              json.dumps(_jsonable(payload.get("measurements") or {}),
                         ensure_ascii=False, indent=2),
              "```", "", "## 检查项", "", "```json",
              json.dumps(_jsonable(payload.get("checks") or {}),
                         ensure_ascii=False, indent=2),
              "```"]
    notes = payload.get("notes") or []
    if notes:
        lines += ["", "## 备注与风险", ""] + [f"- {note}" for note in notes]
    lines += [
        "",
        "## 红线",
        "",
        "- 本工具默认 dry-run；未显式 `--arm` 不会实例化 `_Win32Transport` / `WindowsInput`。",
        "- `PC_MOTION[\"turn_ready\"]` 必须保持 `False`，直到人工复核本报告并单独授权。",
        "- `tools/pc_probe_readonly.py` 的只读门禁未被本工具修改或依赖。",
        "",
    ]
    return "\n".join(lines)


def write_reports(result, report_dir=DEFAULT_REPORT_DIR):
    report_dir = pathlib.Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"{REPORT_STEM}.json"
    md_path = report_dir / f"{REPORT_STEM}.md"
    payload = _jsonable(dict(result))
    payload["report_json"] = str(json_path)
    payload["report_md"] = str(md_path)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    md_path.write_text(_markdown_report(payload), encoding="utf-8", newline="\n")
    result["report_json"] = str(json_path)
    result["report_md"] = str(md_path)
    return json_path, md_path


# ==================== 运行编排 ====================
def _default_capture_factory(allow_desktop_fallback=False):
    return PcCapture(
        backend="auto",
        expected_size=config.PC_CLIENT_SIZE,
        allow_desktop_fallback=allow_desktop_fallback,
    )


def _default_input_factory(capture):
    return WindowsInput(capture=capture)


_USER32 = None


def _user32():
    global _USER32
    if _USER32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.GetForegroundWindow.restype = wintypes.HWND
        _USER32 = user32
    return _USER32


def default_foreground():
    return int(_user32().GetForegroundWindow() or 0)


def default_abort_key():
    return bool(_user32().GetAsyncKeyState(VK_F12) & 0x8000)


def _ensure_connected(capture):
    connect = getattr(capture, "connect", None)
    if callable(connect):
        connect()
    return capture


def _run_dry_plan(args):
    result = _base_result(args.phase, dry_run=True, armed=False)
    if args.phase == "keys":
        keys = parse_keys(args.keys)
        result["steps"] = build_keys_plan(keys)
        result["measurements"] = {
            "planned_keys": list(keys),
            "note": "dry-run 不抓帧、不实例化输入适配器、不发任何真实键鼠输入",
        }
        result["checks"] = {"keys": list(keys)}
    else:
        result["steps"] = build_turn_plan(
            args.dx, args.chunk_px, args.linearity_dx,
            args.scan_360, args.scan_step_dx, args.scan_max_steps)
        result["measurements"] = {
            "parameters": {
                "dx": int(args.dx),
                "chunk_px": int(args.chunk_px),
                "linearity_dx": int(args.linearity_dx),
                "scan_360": bool(args.scan_360),
                "scan_step_dx": int(args.scan_step_dx),
                "scan_max_steps": int(args.scan_max_steps),
            },
            "note": "dry-run 只输出计划，绝不发送输入",
        }
    result["verdict"] = "DRY_RUN"
    result["ok"] = False
    result["reason"] = "dry_run_plan_only"
    result["notes"] = ["未传 --arm：只生成计划，零真机输入。"]
    result["exit_code"] = 0
    write_reports(result, args.report_dir)
    return result


def run_calibration(args, *, capture_factory=None, input_factory=None,
                    sleep_fn=time.sleep, foreground_fn=None, abort_key_fn=None,
                    uipi_fn=None, map_reader=None, aligner=None):
    """可注入依赖的入口：单测用假 capture/input/sleep 即可全离线跑完各阶段。"""
    phase = args.phase
    allow_fallback = bool(getattr(args, "allow_desktop_fallback", False))
    capture_factory = capture_factory or _default_capture_factory
    input_factory = input_factory or _default_input_factory

    if phase in ("keys", "turn") and not args.arm:
        return _run_dry_plan(args)

    if phase == "snapshot" and not getattr(args, "tag", None):
        raise ValueError("--phase snapshot 必须提供 --tag")

    if args.arm and phase in ("keys", "turn"):
        print(SAFETY_NOTICE)
        if args.countdown > 0:
            sleep_fn(float(args.countdown))

    result = _base_result(phase, dry_run=not args.arm, armed=bool(args.arm))

    try:
        capture = _ensure_connected(capture_factory(
            allow_desktop_fallback=allow_fallback))
    except (CaptureError, RuntimeError, ValueError, OSError) as exc:
        result.update({
            "verdict": "ERROR",
            "ok": False,
            "reason": str(exc),
            "checks": {"capture_error": str(exc)},
            "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result

    inp = None
    guard = None
    if args.arm and phase in ("keys", "turn"):
        try:
            inp = input_factory(capture)
        except Exception as exc:
            result.update({
                "verdict": "ERROR", "ok": False,
                "reason": f"输入适配器初始化失败: {exc}",
                "exit_code": 1,
            })
            try:
                capture.close()
            except Exception:
                pass
            write_reports(result, args.report_dir)
            return result

    hwnd = int(getattr(capture, "hwnd", 0) or 0)
    if inp is not None:
        guard = SafetyGuard(
            hwnd,
            foreground_fn or default_foreground,
            abort_key_fn or default_abort_key,
        )

    ctx = CalibrationContext(
        capture=capture, inp=inp, guard=guard, sleep_fn=sleep_fn,
        out_dir=args.out_dir, report_dir=args.report_dir,
        snapshot_dir=getattr(args, "snapshot_dir", SNAPSHOT_DIR),
        map_reader=map_reader, aligner=aligner, uipi_check=uipi_fn)

    try:
        if phase == "preflight":
            phase_result = phase_preflight(ctx, armed=bool(args.arm))
        elif phase == "keys":
            phase_result = phase_keys(ctx, parse_keys(args.keys))
        elif phase == "turn":
            phase_result = phase_turn(
                ctx, dx=args.dx, chunk_px=args.chunk_px,
                linearity_dx=args.linearity_dx, scan_360=bool(args.scan_360),
                scan_step_dx=args.scan_step_dx,
                scan_max_steps=args.scan_max_steps)
        else:
            phase_result = phase_snapshot(ctx, args.tag)
    except CalibrationAbortError as exc:
        aborted = _base_result(phase, dry_run=not args.arm, armed=bool(args.arm))
        aborted.update({
            "verdict": "ABORTED",
            "ok": False,
            "reason": str(exc),
            "abort_reason": str(exc),
            "steps": ctx.steps,
            "frames": ctx.saved,
            "notes": ctx.notes + ["急停已触发；最外层 finally 已执行 release_all()。"],
            "cleanup_state": ctx.cleanup_state,
            "exit_code": 1,
        })
        write_reports(aborted, args.report_dir)
        raise
    except Exception as exc:
        result.update({
            "verdict": "ERROR",
            "ok": False,
            "reason": repr(exc),
            "steps": ctx.steps,
            "frames": ctx.saved,
            "notes": ctx.notes,
            "cleanup_state": ctx.cleanup_state,
            "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result
    finally:
        if inp is not None:
            try:
                inp.release_all()
            except Exception as exc:
                ctx.notes.append(f"最外层 release_all 失败: {exc}")
        try:
            capture.close()
        except Exception:
            pass

    result.update(phase_result)
    result["steps"] = ctx.steps
    result["frames"] = ctx.saved
    result["notes"] = list(result.get("notes") or []) + ctx.notes
    result["cleanup_state"] = ctx.cleanup_state or phase_result.get("cleanup_state")
    result.setdefault("checks", {})
    uipi = (result.get("checks") or {}).get("uipi")
    if isinstance(uipi, dict):
        result["uipi_risk"] = bool(uipi.get("uipi_risk"))
    result["dry_run"] = bool(not args.arm)
    result["armed"] = bool(args.arm)
    result["turn_ready"] = bool(config.PC_MOTION.get("turn_ready", False))
    result["exit_code"] = (
        0 if result.get("verdict") in ("READY_FOR_REVIEW", "PREFLIGHT_OK",
                                       "SNAPSHOT_OK", "DRY_RUN") else 1)
    if result.get("uipi_risk"):
        result["notes"].append("UIPI 高危：建议管理员运行或触发止损门评估回 MuMu。")
    write_reports(result, args.report_dir)
    return result


def build_parser():
    parser = argparse.ArgumentParser(
        description="Step 3-B PC 输入与鼠标增益标定（默认 dry-run，零真机输入）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--phase", default="preflight",
                        choices=("preflight", "keys", "turn", "snapshot"),
                        help="preflight=零输入预检；keys=按键/开图；turn=鼠标增益；snapshot=只读快照")
    parser.add_argument("--arm", action="store_true",
                        help="显式启用真机输入（默认只生成 dry-run 计划）")
    parser.add_argument("--countdown", type=float, default=3.0,
                        help="实机执行前倒计时秒数（测试可传 0）")
    parser.add_argument("--allow-desktop-fallback", action="store_true",
                        help="允许采集降级到桌面级 dxcam/mss（默认禁止）")
    parser.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT_DIR,
                        help="标定截图输出目录")
    parser.add_argument("--report-dir", type=pathlib.Path, default=DEFAULT_REPORT_DIR,
                        help="JSON/Markdown 报告输出目录")
    parser.add_argument("--snapshot-dir", type=pathlib.Path, default=SNAPSHOT_DIR,
                        help="snapshot 阶段的 PNG 输出目录")
    parser.add_argument("--tag", default=None, help="snapshot 阶段的标签，如 08_door_f")
    parser.add_argument("--keys", default="w,g,q,tab",
                        help="keys 阶段要测的键，逗号分隔：w,g,q,tab")
    parser.add_argument("--dx", type=int, default=120, help="turn 子测 1 的正向鼠标位移")
    parser.add_argument("--chunk-px", type=int, default=20,
                        help="turn 子测 1 的单段最大位移")
    parser.add_argument("--linearity-dx", type=int, default=160,
                        help="turn 线性度对照的整段位移（<=160）")
    parser.add_argument("--scan-360", action=argparse.BooleanOptionalAction,
                        default=True, help="是否执行 360° 闭环扫描（默认开启）")
    parser.add_argument("--scan-step-dx", type=int, default=20,
                        help="360° 扫描每步鼠标位移（默认 20 = 与 PC_MOTION 工作点一致）")
    parser.add_argument("--scan-max-steps", type=int, default=85,
                        help="360° 扫描最大步数（防转过头；20px 步进整圈约 77 步）")
    return parser


def _print_summary(result):
    summary = {
        key: result.get(key) for key in
        ("phase", "verdict", "ok", "reason", "dry_run", "armed", "turn_ready",
         "uipi_risk", "report_json", "report_md")
    }
    summary["steps"] = len(result.get("steps") or [])
    print(json.dumps(_jsonable(summary), ensure_ascii=False, indent=2))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    aligner = map_align.MapAlign() if args.phase in ("preflight", "keys") else None
    try:
        result = run_calibration(args, aligner=aligner)
    except CalibrationAbortError as exc:
        print(json.dumps({
            "phase": args.phase, "verdict": "ABORTED", "error": str(exc),
        }, ensure_ascii=False, indent=2))
        return 1
    _print_summary(result)
    return int(result.get("exit_code", 0))


if __name__ == "__main__":
    raise SystemExit(main())
