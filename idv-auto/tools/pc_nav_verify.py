# -*- coding: utf-8 -*-
"""Step 4-Live PC 真机 4 固定点全局导航安全验证工具（默认 dry-run）。

用法：
  py -3.12 tools/pc_nav_verify.py --phase dry-run
  py -3.12 tools/pc_nav_verify.py --phase preflight
  py -3.12 tools/pc_nav_verify.py --phase run --arm --targets wood_1
  py -3.12 tools/pc_nav_verify.py --phase run --arm --targets wood_1,wood_2,mixed_1,mixed_2

硬约束：
  - 未显式传 --arm 时（dry-run 或 run 未加 --arm），绝不实例化 WindowsInput / _Win32Transport，
    绝不向游戏发送任何键鼠输入；preflight 全程零输入。
  - 每次按键前必须经 SafetyGuard 校验：目标窗口仍在前景且 F12 未按下。
  - 移动步进严格只允许 W/A/S/D；绝不发交互键（F/Space/Q/Tab/鼠标攻击）。
  - 点击全览按钮 FULLVIEW_BUTTON 后，下一条输入动作必为 move_cursor(960, 120) 移离右下角禁区。
  - 初次定位失败（如单房圆雾 non_unique_peak / low_score / 客户区非 1080p / UIPI 风险）时，
    零盲走立即退出（BLOCKED_STOP_LOSS）。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
from typing import Iterable

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import hud  # noqa: E402
from core import map_align  # noqa: E402
from core.map_graph import MapGraph  # noqa: E402
from core.node_nav import GlobalNavigator  # noqa: E402
from core.pc_platform import (  # noqa: E402
    CaptureError,
    PcCapture,
    WindowsInput,
)
from tools import pc_input_calibrate as cal  # noqa: E402

import config  # noqa: E402

SCHEMA = 1
DEFAULT_TARGETS = ("wood_1", "wood_2", "mixed_1", "mixed_2")
DEFAULT_OUT_DIR = ROOT / "pngshots" / "pc_nav_verify_20261124"
DEFAULT_REPORT_DIR = ROOT / "docs"
REPORT_STEM = "Step4_PC真机4固定点导航验证报告_20261124"

ALLOWED_WASD = frozenset({"w", "a", "s", "d"})

FULLVIEW_BUTTON = cal.FULLVIEW_BUTTON
CURSOR_SAFE_POINT = cal.CURSOR_SAFE_POINT
FULLVIEW_FORBIDDEN_ZONE = cal.FULLVIEW_FORBIDDEN_ZONE
SAFETY_NOTICE = cal.SAFETY_NOTICE

CalibrationAbortError = cal.CalibrationAbortError
SafetyGuard = cal.SafetyGuard
GuardianInput = cal.GuardianInput
check_uipi_privilege = cal.check_uipi_privilege


def _default_capture_factory(allow_desktop_fallback=False):
    return PcCapture(
        backend="auto",
        expected_size=config.PC_CLIENT_SIZE,
        allow_desktop_fallback=allow_desktop_fallback,
    )


def _default_input_factory(capture):
    return WindowsInput(capture=capture)


def _in_forbidden_zone(point, zone=FULLVIEW_FORBIDDEN_ZONE):
    x, y = int(point[0]), int(point[1])
    x0, y0, x1, y1 = (int(v) for v in zone)
    return x0 <= x <= x1 and y0 <= y <= y1


def parse_targets(value, graph=None):
    """解析并校验逗号分隔目标点；保持去重前显式顺序或拒绝空列表。"""
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if str(item).strip()]
    else:
        parts = [part.strip() for part in str(value or "").split(",") if part.strip()]
    if not parts:
        raise ValueError("目标列表为空")
    if graph is not None:
        unknown = [node_id for node_id in parts if graph.get_node(node_id) is None]
        if unknown:
            raise ValueError(f"主图未知目标节点: {unknown}")
    return tuple(parts)


def resolve_leg_targets(graph, targets, return_exit=False):
    """生成待逐段验证的节点 ID 序列。"""
    parsed = list(parse_targets(targets, graph=graph))
    if return_exit and parsed[-1] != "exit":
        if graph.get_node("exit") is None:
            raise ValueError("主图缺少 exit 节点")
        parsed.append("exit")
    return tuple(parsed)


def _validate_wasd_keys(keys: Iterable[str]):
    normalized = tuple(str(k).strip().lower() for k in (keys or ()) if str(k).strip())
    if not normalized:
        raise ValueError("WASD 按键列表为空")
    bad = [k for k in normalized if k not in ALLOWED_WASD]
    if bad:
        raise ValueError(f"禁止发送非 WASD 按键: {bad}")
    deduped = tuple(dict.fromkeys(normalized))
    if ("w" in deduped and "s" in deduped) or ("a" in deduped and "d" in deduped):
        raise ValueError(f"拒绝互相冲突的 WASD 组合: {deduped}")
    if len(deduped) > 2:
        raise ValueError(f"单步最多同时按 2 个方向键: {deduped}")
    return deduped


def _hold_wasd(inp, guard, keys, *, hold_sec=0.85, poll_sec=0.05, sleep_fn=time.sleep):
    """严格只按 W/A/S/D，持键期间每 poll_sec 轮询 SafetyGuard，finally 必释放已按下键。"""
    validated = _validate_wasd_keys(keys)
    hold_sec = float(hold_sec)
    if hold_sec <= 0:
        raise ValueError(f"step_sec 必须大于 0，实际 {hold_sec}")
    poll_sec = max(0.01, float(poll_sec))

    guard.check()
    pressed = []
    try:
        for key in validated:
            guard.check()
            inp.key_down(key)
            pressed.append(key)

        remaining = hold_sec
        while remaining > 1e-6:
            dt = min(poll_sec, remaining)
            sleep_fn(dt)
            remaining -= dt
            guard.check()
    finally:
        for key in reversed(pressed):
            try:
                inp.key_up(key)
            except Exception:
                pass
    return validated


def _safe_view(reader, frame, notes=None):
    fn = getattr(reader, "view", None)
    if not callable(fn):
        return None
    try:
        return fn(frame)
    except Exception as exc:
        if notes is not None:
            notes.append(f"MapReader.view 失败: {exc}")
        return None


def _capture_checks(capture):
    client_size = (int(getattr(capture, "width", 0)), int(getattr(capture, "height", 0)))
    expected_size = tuple(getattr(capture, "expected_size", config.PC_CLIENT_SIZE))
    return {
        "hwnd": int(getattr(capture, "hwnd", 0) or 0),
        "dpi_awareness": cal._capture_dpi_awareness(capture),
        "client_size": list(client_size),
        "expected_size": list(expected_size),
        "size_ok": client_size == expected_size,
        "backend": getattr(capture, "backend_name", None),
        "degraded": bool(getattr(capture, "degraded", False)),
        "degrade_count": int(getattr(capture, "degrade_count", 0) or 0),
        "degrade_reason": getattr(capture, "degrade_reason", None),
    }


def _check_static_gates(capture, uipi_check):
    checks = _capture_checks(capture)
    uipi = None
    if checks["hwnd"]:
        try:
            uipi = uipi_check(checks["hwnd"])
        except Exception as exc:
            uipi = {"uipi_risk": True, "reason": f"UIPI 检测失败: {exc}"}
    checks["uipi"] = uipi
    uipi_risk = bool((uipi or {}).get("uipi_risk"))
    if not checks["size_ok"]:
        return checks, False, "size_mismatch"
    if checks["degraded"]:
        return checks, False, "capture_degraded"
    if uipi_risk:
        return checks, False, "uipi_blocked"
    return checks, True, None


class NavVerifyContext:
    """封装采集、安全守卫输入、图读/对齐与日志保存的可注入上下文。"""

    def __init__(self, *, capture=None, inp=None, guard=None, sleep_fn=time.sleep,
                 out_dir=DEFAULT_OUT_DIR, report_dir=DEFAULT_REPORT_DIR,
                 map_reader=None, aligner=None):
        self.capture = capture
        self.raw_input = inp
        self.guard = guard
        self.inp = GuardianInput(inp, guard) if inp is not None else None
        self.sleep_fn = sleep_fn
        self.out_dir = pathlib.Path(out_dir)
        self.report_dir = pathlib.Path(report_dir)
        self.map_reader = map_reader or hud.MapReader()
        self.aligner = aligner
        self.steps = []
        self.saved = []
        self.notes = []
        self.map_open = False
        self._sequence = 0

    def step(self, action, **fields):
        self._sequence += 1
        rec = {"seq": self._sequence, "action": action}
        rec.update(fields)
        self.steps.append(rec)
        return rec

    def sleep(self, seconds):
        seconds = max(0.0, float(seconds))
        if seconds > 0:
            self.sleep_fn(seconds)

    def grab(self):
        return self.capture.grab()

    def save(self, frame, name):
        path = cal._write_png(frame, self.out_dir / cal.safe_png_name(name))
        self.saved.append(str(path))
        return path


def _click_fullview_and_park_cursor(ctx, frame, *, prev_keys=(), reason_note="切换全览视角"):
    if _in_forbidden_zone(CURSOR_SAFE_POINT):
        raise ValueError(f"安全停放点 {CURSOR_SAFE_POINT} 不得位于禁区 {FULLVIEW_FORBIDDEN_ZONE}")
    ctx.step("tap", x=FULLVIEW_BUTTON[0], y=FULLVIEW_BUTTON[1], note=reason_note)
    ctx.inp.tap(FULLVIEW_BUTTON[0], FULLVIEW_BUTTON[1], hold_ms=70, human=False)
    # 硬红线：点击全览后下一条输入动作必须立刻把鼠标移离右下角模板区域。
    ctx.step("move_cursor", x=CURSOR_SAFE_POINT[0], y=CURSOR_SAFE_POINT[1],
             note="移离右下角按钮区 (1580..1919, 910..1050)")
    ctx.inp.move_cursor(CURSOR_SAFE_POINT[0], CURSOR_SAFE_POINT[1])
    ctx.sleep(0.50)
    new_frame = ctx.grab()
    return new_frame


def _ensure_fullview_and_locate(ctx, *, prev_keys=()):
    """保证地图开启且处于全览并做单步定位；返回 (frame, obs, reopened, switched_fullview)。"""
    frame = ctx.grab()
    opened = cal._safe_is_open(ctx.map_reader, frame, ctx.notes)
    reopened = False
    switched_fullview = False

    if opened is None:
        ctx.map_open = False
        return frame, {"ok": False, "reason": "map_reader_error"}, reopened, switched_fullview

    if not opened:
        ctx.step("key_tap", key="g", hold_ms=90, note="打开地图")
        ctx.inp.key_tap("g", hold_ms=90, human=False)
        ctx.sleep(0.60)
        frame = ctx.grab()
        opened = cal._safe_is_open(ctx.map_reader, frame, ctx.notes)
        reopened = True
        if not opened:
            ctx.map_open = False
            return frame, {"ok": False, "reason": "map_open_failed"}, reopened, switched_fullview

    ctx.map_open = True
    view = _safe_view(ctx.map_reader, frame, ctx.notes)
    # PC 按 G 首次开图常停在「我的位置」（黄盘中心 (1086,541)、面积≈98 会被误判成 fullview），
    # 只要本轮刚通过 G 开图/重开图，就必须显式点击「全览」并立刻移离光标。
    if reopened or view != "fullview":
        frame = _click_fullview_and_park_cursor(
            ctx, frame, prev_keys=prev_keys,
            reason_note=("刚开图/重开图，强制点击全览"
                         if reopened else f"当前视图={view or 'unknown'}，点击全览"),
        )
        switched_fullview = True
        opened_after = cal._safe_is_open(ctx.map_reader, frame, ctx.notes)
        ctx.map_open = bool(opened_after)
        if not opened_after:
            return frame, {"ok": False, "reason": "map_closed_after_fullview"}, reopened, switched_fullview

    moving = bool(prev_keys) and not reopened and not switched_fullview
    obs = cal._jsonable(ctx.aligner.locate(frame, floor="f1", moving=moving))

    reason_str = str(obs.get("reason") or "")
    if (not obs.get("ok")
            and not switched_fullview
            and (reason_str.startswith("view_")
                 or reason_str in ("non_unique_peak", "low_score", "player_outside_master"))):
        frame = _click_fullview_and_park_cursor(
            ctx, frame, prev_keys=prev_keys,
            reason_note=f"定位返回 {reason_str}（兼容已开图仍停在我的位置），补点全览重试一次",
        )
        switched_fullview = True
        opened_after = cal._safe_is_open(ctx.map_reader, frame, ctx.notes)
        ctx.map_open = bool(opened_after)
        if not opened_after:
            return frame, {"ok": False, "reason": "map_closed_after_fullview"}, reopened, switched_fullview
        obs = cal._jsonable(ctx.aligner.locate(frame, floor="f1", moving=False))

    return frame, obs, reopened, switched_fullview


def _render_trajectory_overlay(graph, out_path, trajectory, legs, *, master_path=None):
    """将规划航点与实测定位轨迹叠加到主图 f1_master.png，返回保存路径或 None。"""
    default_master = ROOT / "maps" / "emo_novice" / f"{getattr(graph, 'floor', 'f1')}_master.png"
    master_file = pathlib.Path(
        master_path or getattr(graph, "master_path", None) or default_master
    )
    if not master_file.is_file():
        return None
    raw = np.fromfile(str(master_file), dtype=np.uint8)
    canvas = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    if canvas is None:
        return None

    # 绘制规划航路（细蓝线）与目标点圆圈。
    for leg in legs or []:
        wps = leg.get("waypoints") or []
        if len(wps) >= 2:
            pts = np.array([[int(round(p[0])), int(round(p[1]))] for p in wps], dtype=np.int32)
            cv2.polylines(canvas, [pts], isClosed=False, color=(230, 170, 40), thickness=1)
        gxy = leg.get("goal_xy")
        if gxy:
            gx, gy = int(round(gxy[0])), int(round(gxy[1]))
            cv2.circle(canvas, (gx, gy), 5, (0, 220, 255), 2)
            cv2.putText(canvas, str(leg.get("node_id") or ""), (gx + 7, gy - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.36, (0, 235, 255), 1, cv2.LINE_AA)

    # 绘制真实走点轨迹（绿色实线 + 标定/起终点高亮）。
    valid_pts = [
        (int(round(pt["x"])), int(round(pt["y"])), pt.get("status"))
        for pt in (trajectory or [])
        if pt.get("x") is not None and pt.get("y") is not None
    ]
    if len(valid_pts) >= 2:
        poly = np.array([[p[0], p[1]] for p in valid_pts], dtype=np.int32)
        cv2.polylines(canvas, [poly], isClosed=False, color=(60, 230, 80), thickness=2)
    for x, y, st in valid_pts:
        col = (0, 165, 255) if st == "calibrating" else (80, 255, 110)
        cv2.circle(canvas, (x, y), 2, col, -1)
    if valid_pts:
        sx, sy, _ = valid_pts[0]
        ex, ey, _ = valid_pts[-1]
        cv2.circle(canvas, (sx, sy), 5, (255, 80, 220), -1)
        cv2.circle(canvas, (ex, ey), 5, (0, 255, 255), -1)

    saved = cal._write_png(canvas, out_path)
    return str(saved)


def _base_result(phase, *, dry_run, armed, targets):
    return {
        "schema": SCHEMA,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase,
        "dry_run": bool(dry_run),
        "armed": bool(armed),
        "verdict": "DRY_RUN" if dry_run else None,
        "ok": False,
        "reason": None,
        "targets": list(targets),
        "turn_ready": bool(config.PC_MOTION.get("turn_ready", False)),
        "global_route_enabled": bool(config.GLOBAL_ROUTE.get("enabled", False)),
        "uipi_risk": None,
        "checks": {},
        "legs": [],
        "trajectory": [],
        "steps": [],
        "frames": [],
        "overlay_png": None,
        "notes": [],
        "exit_code": 1,
    }


def _markdown_report(payload):
    lines = [
        "# Step 4-Live PC 真机 4 固定点全局导航验证报告（2026-11-24）",
        "",
        f"- 生成时间：{payload.get('generated_at')}",
        f"- 阶段：`{payload.get('phase')}`；`dry_run={payload.get('dry_run')}`；"
        f"`armed={payload.get('armed')}`",
        f"- 判决：**{payload.get('verdict')}**"
        + (f"（原因：`{payload.get('reason')}`）" if payload.get("reason") else ""),
        f"- 目标点：`{', '.join(payload.get('targets') or [])}`",
        f"- 配置状态：`PC_MOTION['turn_ready']={payload.get('turn_ready')}`，"
        f"`GLOBAL_ROUTE['enabled']={payload.get('global_route_enabled')}`",
        "",
        "## 分段结果",
        "",
    ]
    legs = payload.get("legs") or []
    if not legs:
        lines.append("（尚未进入航段执行）")
    else:
        for leg in legs:
            lines.append(
                f"- `{leg.get('node_id')}`：ok={leg.get('ok')}，"
                f"steps={leg.get('steps_taken')}，"
                f"length_px={leg.get('length_px')}，"
                f"wall_clips={leg.get('wall_clips')}，"
                f"reason={leg.get('reason')}"
            )
    if payload.get("overlay_png"):
        lines += ["", f"- 轨迹叠加图：`{payload['overlay_png']}`"]
    lines += [
        "",
        "## 检查与步骤摘要",
        "",
        "```json",
        json.dumps(cal._jsonable(payload.get("checks") or {}), ensure_ascii=False, indent=2),
        "```",
    ]
    notes = payload.get("notes") or []
    if notes:
        lines += ["", "## 备注与风险", ""] + [f"- {n}" for n in notes]
    lines += [
        "",
        "## 红线确认",
        "",
        "- 本工具未改动 `config.py`、`tasks/states.py`、`core/entry_node.py` 或 `core/indoor_route.py`。",
        "- 移动仅使用 `W/A/S/D`，每次按键前通过 `SafetyGuard` 检查前台窗口与 F12 急停开关。",
        f"- 点击全览按钮 `{list(FULLVIEW_BUTTON)}` 后立即调用 `move_cursor({list(CURSOR_SAFE_POINT)})`。",
        "",
    ]
    return "\n".join(lines)


def write_reports(result, report_dir=DEFAULT_REPORT_DIR):
    report_dir = pathlib.Path(report_dir)
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / f"{REPORT_STEM}.json"
    md_path = report_dir / f"{REPORT_STEM}.md"
    payload = cal._jsonable(dict(result))
    payload["report_json"] = str(json_path)
    payload["report_md"] = str(md_path)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    md_path.write_text(_markdown_report(payload), encoding="utf-8", newline="\n")
    result["report_json"] = str(json_path)
    result["report_md"] = str(md_path)
    return json_path, md_path


def _run_dry_plan(args, graph, targets):
    result = _base_result(getattr(args, "phase", "dry-run"),
                          dry_run=True, armed=False, targets=targets)
    if args.start_x is not None and args.start_y is not None:
        start_xy = (float(args.start_x), float(args.start_y))
    else:
        start_node = graph.get_node("route_start")
        start_xy = tuple(start_node["xy"]) if start_node else tuple(graph.get_node(targets[0])["xy"])
    tour = graph.plan_tour(start_xy, list(targets))
    legs = []
    for leg in tour.get("legs") or []:
        legs.append({
            "node_id": leg.get("goal_id"),
            "ok": True,
            "steps_taken": 0,
            "start_xy": list(leg["waypoints"][0]) if leg.get("waypoints") else list(start_xy),
            "goal_xy": list(leg["waypoints"][-1]) if leg.get("waypoints") else None,
            "length_px": float(leg.get("length_px", 0.0)),
            "wall_clips": int(leg.get("wall_clips", 0)),
            "waypoints": [list(pt) for pt in (leg.get("waypoints") or [])],
            "reason": "dry_run_planned",
        })
    result["legs"] = legs
    result["checks"] = {
        "preview_start_xy": list(start_xy),
        "tour_ok": bool(tour.get("ok")),
        "total_length_px": float(tour.get("length_px", 0.0)),
        "wall_clips": int(tour.get("wall_clips", 0)),
        "fullview_button": list(FULLVIEW_BUTTON),
        "cursor_safe_point": list(CURSOR_SAFE_POINT),
    }
    result["verdict"] = "DRY_RUN"
    result["ok"] = False
    result["reason"] = "dry_run_plan_only"
    result["notes"] = [
        "未显式传入 --arm 或处于 dry-run：只输出 A* 离线预览，绝不实例化输入适配器或发送真机按键。"
    ]
    result["exit_code"] = 0
    write_reports(result, args.report_dir)
    return result


def _run_preflight(args, graph, targets, *, capture_factory, uipi_fn, map_reader, aligner):
    result = _base_result("preflight", dry_run=True, armed=False, targets=targets)
    try:
        capture = cal._ensure_connected(capture_factory(
            allow_desktop_fallback=bool(args.allow_desktop_fallback)))
    except (CaptureError, RuntimeError, ValueError, OSError) as exc:
        result.update({
            "verdict": "ERROR", "ok": False, "reason": str(exc),
            "checks": {"capture_error": str(exc)}, "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result

    ctx = NavVerifyContext(
        capture=capture, out_dir=args.out_dir, report_dir=args.report_dir,
        map_reader=map_reader, aligner=aligner or map_align.MapAlign(),
    )
    try:
        checks, static_ok, fail_reason = _check_static_gates(capture, uipi_fn)
        uipi = checks.get("uipi")
        if isinstance(uipi, dict):
            result["uipi_risk"] = bool(uipi.get("uipi_risk"))
        frame = ctx.grab()
        ctx.save(frame, "00_preflight.png")
        opened = cal._safe_is_open(ctx.map_reader, frame, ctx.notes)
        view = _safe_view(ctx.map_reader, frame, ctx.notes) if opened else None
        checks["map_open"] = opened
        checks["view"] = view

        obs = None
        tour = None
        if not static_ok:
            reason = fail_reason
        elif opened is not True:
            reason = "map_not_open"
            ctx.notes.append(
                "preflight 为零输入预检：当前未检测到开图；请先手动按 G 开图并点击右下角「全览」且移开鼠标，"
                "或直接运行 --phase run --arm（会自动按 G + 点全览并移开鼠标）。"
            )
        elif view != "fullview":
            reason = f"view_{view or 'unknown'}"
            ctx.notes.append("请先手动点击右下角「全览」并移开鼠标后重跑 preflight。")
        else:
            obs = cal._jsonable(ctx.aligner.locate(frame, floor="f1", moving=False))
            checks["locate"] = obs
            if not obs.get("ok"):
                reason = str(obs.get("reason") or "initial_locate_failed")
                ctx.notes.append(
                    "当前未能唯一全览定位：PC 按 G 默认停在「我的位置」（黄点固定在屏中心 (1086,541)、"
                    "面积≈98），请手动点一次右下角「全览」并移开鼠标；若仍在单房圆雾内请走出到两房亮区后再试。"
                )
            else:
                tour = graph.plan_tour((obs["x"], obs["y"]), list(targets))
                checks["tour"] = {
                    "ok": bool(tour.get("ok")),
                    "length_px": float(tour.get("length_px", 0.0)),
                    "wall_clips": int(tour.get("wall_clips", 0)),
                }
                reason = None if (tour.get("ok") and tour.get("wall_clips", 0) == 0) else (
                    tour.get("reason") or "tour_plan_failed")

        ok = reason is None
        result.update({
            "checks": checks,
            "frames": ctx.saved,
            "notes": ctx.notes,
            "ok": ok,
            "verdict": "PREFLIGHT_OK" if ok else "BLOCKED_STOP_LOSS",
            "reason": reason,
            "exit_code": 0 if ok else 1,
        })
    finally:
        try:
            capture.close()
        except Exception:
            pass
    write_reports(result, args.report_dir)
    return result


def run_nav_verify(args, *, graph=None, capture_factory=None, input_factory=None,
                   sleep_fn=time.sleep, foreground_fn=None, abort_key_fn=None,
                   uipi_fn=None, map_reader=None, aligner=None):
    """可注入依赖的 Step 4-Live 验证总入口；无真机桌面环境也可全离线跑通单测。"""
    graph = graph or MapGraph.load()
    targets = resolve_leg_targets(
        graph, getattr(args, "targets", ",".join(DEFAULT_TARGETS)),
        return_exit=bool(getattr(args, "return_exit", False)),
    )
    phase = getattr(args, "phase", "dry-run")
    armed = bool(getattr(args, "arm", False))
    capture_factory = capture_factory or _default_capture_factory
    input_factory = input_factory or _default_input_factory
    uipi_fn = uipi_fn or check_uipi_privilege

    if phase == "dry-run" or (phase == "run" and not armed):
        return _run_dry_plan(args, graph, targets)

    if phase == "preflight":
        return _run_preflight(
            args, graph, targets, capture_factory=capture_factory,
            uipi_fn=uipi_fn, map_reader=map_reader, aligner=aligner,
        )

    print(SAFETY_NOTICE)
    countdown = float(getattr(args, "countdown", 5.0))
    if countdown > 0:
        sleep_fn(countdown)

    result = _base_result("run", dry_run=False, armed=True, targets=targets)
    try:
        capture = cal._ensure_connected(capture_factory(
            allow_desktop_fallback=bool(getattr(args, "allow_desktop_fallback", False))))
    except (CaptureError, RuntimeError, ValueError, OSError) as exc:
        result.update({
            "verdict": "ERROR", "ok": False, "reason": str(exc),
            "checks": {"capture_error": str(exc)}, "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result

    checks, static_ok, static_reason = _check_static_gates(capture, uipi_fn)
    result["checks"] = checks
    if isinstance(checks.get("uipi"), dict):
        result["uipi_risk"] = bool(checks["uipi"].get("uipi_risk"))
    if not static_ok:
        try:
            capture.close()
        except Exception:
            pass
        result.update({
            "verdict": "BLOCKED_STOP_LOSS",
            "ok": False,
            "reason": static_reason,
            "notes": [f"发键前静态门禁拒绝：{static_reason}，零输入已拦截。"],
            "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result

    hwnd = int(checks["hwnd"])
    guard = SafetyGuard(
        hwnd,
        foreground_fn or cal.default_foreground,
        abort_key_fn or cal.default_abort_key,
    )
    try:
        guard.check()
        raw_inp = input_factory(capture)
    except CalibrationAbortError as exc:
        try:
            capture.close()
        except Exception:
            pass
        result.update({
            "verdict": "ABORTED", "ok": False, "reason": str(exc),
            "abort_reason": str(exc), "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        raise
    except Exception as exc:
        try:
            capture.close()
        except Exception:
            pass
        result.update({
            "verdict": "ERROR", "ok": False,
            "reason": f"输入适配器初始化失败: {exc}", "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result

    ctx = NavVerifyContext(
        capture=capture, inp=raw_inp, guard=guard, sleep_fn=sleep_fn,
        out_dir=args.out_dir, report_dir=args.report_dir,
        map_reader=map_reader, aligner=aligner or map_align.MapAlign(),
    )
    aborted = False
    trajectory = []
    legs_summary = []

    try:
        init_frame, cur_obs, _, _ = _ensure_fullview_and_locate(ctx, prev_keys=())
        last_frame = init_frame
        ctx.save(init_frame, "00_initial_fullview.png")
        checks["initial_locate"] = cur_obs
        if not cur_obs.get("ok"):
            reason = str(cur_obs.get("reason") or "initial_locate_failed")
            ctx.notes.append(f"初始定位失败（{reason}）：拒绝盲走。")
            result.update({
                "verdict": "BLOCKED_STOP_LOSS", "ok": False, "reason": reason,
                "steps": ctx.steps, "frames": ctx.saved, "notes": ctx.notes, "exit_code": 1,
            })
            write_reports(result, args.report_dir)
            return result

        tour = graph.plan_tour((cur_obs["x"], cur_obs["y"]), list(targets))
        checks["initial_tour"] = {
            "ok": bool(tour.get("ok")),
            "length_px": float(tour.get("length_px", 0.0)),
            "wall_clips": int(tour.get("wall_clips", 0)),
        }
        if not tour.get("ok") or tour.get("wall_clips", 0) > 0:
            reason = str(tour.get("reason") or "initial_tour_failed")
            result.update({
                "verdict": "BLOCKED_STOP_LOSS", "ok": False, "reason": reason,
                "steps": ctx.steps, "frames": ctx.saved, "notes": ctx.notes, "exit_code": 1,
            })
            write_reports(result, args.report_dir)
            return result

        nav = GlobalNavigator(graph)
        last_keys = ()
        overall_ok = True
        fail_reason = None

        for leg_idx, node_id in enumerate(targets):
            set_res = nav.set_goal(
                (cur_obs["x"], cur_obs["y"]), node_id,
                reset_vectors=(leg_idx == 0),
            )
            if not set_res.get("ok"):
                overall_ok = False
                fail_reason = str(set_res.get("reason") or f"set_goal_failed:{node_id}")
                legs_summary.append({
                    "node_id": node_id, "ok": False, "steps_taken": 0,
                    "start_xy": [cur_obs["x"], cur_obs["y"]],
                    "goal_xy": list(graph.get_node(node_id)["xy"]),
                    "length_px": 0.0, "wall_clips": 0, "waypoints": [],
                    "reason": fail_reason,
                })
                break

            leg_wps = [list(pt) for pt in (set_res.get("waypoints") or [])]
            leg_record = {
                "node_id": node_id,
                "ok": False,
                "steps_taken": 0,
                "start_xy": [float(cur_obs["x"]), float(cur_obs["y"])],
                "goal_xy": list(set_res.get("goal_xy") or graph.get_node(node_id)["xy"]),
                "length_px": float(set_res.get("length_px", 0.0)),
                "wall_clips": int(set_res.get("wall_clips", 0)),
                "waypoints": leg_wps,
                "reason": None,
            }

            arrived = False
            for step_idx in range(1, int(args.max_leg_steps) + 1):
                reopened = False
                if step_idx > 1:
                    ctx.sleep(float(args.settle_sec))
                    last_frame, cur_obs, reopened, _ = _ensure_fullview_and_locate(
                        ctx, prev_keys=last_keys)
                    if reopened:
                        nav.on_map_reopened(reason="map_reopened_mid_run")
                decision = nav.step(cur_obs)
                status = decision["status"]
                pos = decision.get("pos")
                if pos is not None:
                    trajectory.append({
                        "leg_idx": leg_idx, "node_id": node_id, "step_idx": step_idx,
                        "x": float(pos[0]), "y": float(pos[1]), "status": status,
                    })
                ctx.step(
                    "nav_step", leg=node_id, step_idx=step_idx, status=status,
                    keys=list(decision.get("keys") or []),
                    pos=list(pos) if pos else None,
                    dist_to_goal=decision.get("dist_to_goal"),
                    reopened=reopened,
                    reason=decision.get("reason"),
                )
                leg_record["steps_taken"] = step_idx

                if status == "arrived":
                    arrived = True
                    leg_record["ok"] = True
                    last_keys = ()
                    ctx.save(last_frame, f"leg_{leg_idx + 1}_{node_id}_arrived.png")
                    break

                if status in ("fallback_same_frame", "failed"):
                    leg_record["reason"] = str(decision.get("reason") or status)
                    fail_reason = leg_record["reason"]
                    overall_ok = False
                    last_keys = ()
                    ctx.save(last_frame, f"leg_{leg_idx + 1}_{node_id}_failed.png")
                    break

                if status == "hold_stop":
                    last_keys = ()
                    continue

                keys = tuple(decision.get("keys") or ())
                if not keys:
                    last_keys = ()
                    continue
                held = _hold_wasd(
                    ctx.inp, guard, keys,
                    hold_sec=float(args.step_sec), sleep_fn=sleep_fn,
                )
                last_keys = held

            if not arrived and leg_record["reason"] is None:
                leg_record["reason"] = "max_leg_steps_exceeded"
                fail_reason = leg_record["reason"]
                overall_ok = False
                ctx.save(last_frame, f"leg_{leg_idx + 1}_{node_id}_timeout.png")
            legs_summary.append(leg_record)
            if not overall_ok:
                break

        overlay_path = _render_trajectory_overlay(
            graph, ctx.out_dir / "trajectory_overlay.png", trajectory, legs_summary,
        )
        verdict = "READY_FOR_REVIEW" if overall_ok else "FAILED"
        result.update({
            "verdict": verdict,
            "ok": bool(overall_ok),
            "reason": None if overall_ok else fail_reason,
            "legs": legs_summary,
            "trajectory": trajectory,
            "steps": ctx.steps,
            "frames": ctx.saved,
            "overlay_png": overlay_path,
            "notes": ctx.notes,
            "exit_code": 0 if overall_ok else 1,
        })
    except CalibrationAbortError as exc:
        aborted = True
        overlay_path = _render_trajectory_overlay(
            graph, ctx.out_dir / "trajectory_overlay.png", trajectory, legs_summary,
        )
        result.update({
            "verdict": "ABORTED",
            "ok": False,
            "reason": str(exc),
            "abort_reason": str(exc),
            "legs": legs_summary,
            "trajectory": trajectory,
            "steps": ctx.steps,
            "frames": ctx.saved,
            "overlay_png": overlay_path,
            "notes": ctx.notes + ["急停已触发；最外层 finally 已执行 release_all()。"],
            "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        raise
    except Exception as exc:
        overlay_path = _render_trajectory_overlay(
            graph, ctx.out_dir / "trajectory_overlay.png", trajectory, legs_summary,
        )
        result.update({
            "verdict": "ERROR",
            "ok": False,
            "reason": repr(exc),
            "legs": legs_summary,
            "trajectory": trajectory,
            "steps": ctx.steps,
            "frames": ctx.saved,
            "overlay_png": overlay_path,
            "notes": ctx.notes,
            "exit_code": 1,
        })
        write_reports(result, args.report_dir)
        return result
    finally:
        try:
            raw_inp.release_all()
        except Exception as exc:
            ctx.notes.append(f"最外层 release_all 失败: {exc}")
        if (not aborted and not getattr(args, "keep_map_open", False)
                and ctx.map_open):
            try:
                guard.check()
                ctx.step("key_tap", key="g", hold_ms=90, note="收尾关闭地图")
                ctx.inp.key_tap("g", hold_ms=90, human=False)
                ctx.sleep(0.45)
                ctx.map_open = False
            except Exception as exc:
                ctx.notes.append(f"收尾关图跳过: {exc}")
        try:
            capture.close()
        except Exception:
            pass

    write_reports(result, args.report_dir)
    return result


def build_parser():
    parser = argparse.ArgumentParser(
        description="Step 4-Live PC 真机 4 固定点全局导航验证（默认 dry-run）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--phase", default="dry-run", choices=("dry-run", "preflight", "run"),
        help="dry-run=零连接离线规划；preflight=零输入窗口与定位预检；run=需 --arm 真机验证",
    )
    parser.add_argument("--arm", action="store_true",
                        help="显式启用真机 WASD/开图输入（仅 --phase run 生效）")
    parser.add_argument("--countdown", type=float, default=5.0,
                        help="实机执行前倒计时秒数（测试可传 0）")
    parser.add_argument("--allow-desktop-fallback", action="store_true",
                        help="允许采集降级桌面级后端（默认禁止）")
    parser.add_argument("--targets", default=",".join(DEFAULT_TARGETS),
                        help="逗号分隔目标节点 ID，默认 wood_1,wood_2,mixed_1,mixed_2")
    parser.add_argument("--return-exit", action="store_true",
                        help="末尾追加返回 exit（需先确保前置固定点闭环通过）")
    parser.add_argument("--start-x", type=float, default=None,
                        help="dry-run 预览起点 X（可选）")
    parser.add_argument("--start-y", type=float, default=None,
                        help="dry-run 预览起点 Y（可选）")
    parser.add_argument("--step-sec", type=float, default=1.05,
                        help="单步 WASD 持键时长（秒）")
    parser.add_argument("--settle-sec", type=float, default=0.20,
                        help="松键后等待画面稳定时长（秒）")
    parser.add_argument("--max-leg-steps", type=int, default=80,
                        help="单段最大闭环步数上限")
    parser.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT_DIR,
                        help="截图与 trajectory_overlay.png 输出目录")
    parser.add_argument("--report-dir", type=pathlib.Path, default=DEFAULT_REPORT_DIR,
                        help="JSON/Markdown 报告输出目录")
    parser.add_argument("--keep-map-open", action="store_true",
                        help="结束后保持地图打开（默认尝试按 G 关图）")
    return parser


def _print_summary(result):
    summary = {
        key: result.get(key) for key in (
            "phase", "verdict", "ok", "reason", "dry_run", "armed",
            "turn_ready", "uipi_risk", "overlay_png", "report_json", "report_md",
        )
    }
    summary["legs"] = [
        {"node_id": leg.get("node_id"), "ok": leg.get("ok"),
         "steps_taken": leg.get("steps_taken"), "reason": leg.get("reason")}
        for leg in (result.get("legs") or [])
    ]
    print(json.dumps(cal._jsonable(summary), ensure_ascii=False, indent=2))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = run_nav_verify(args)
    except CalibrationAbortError as exc:
        print(json.dumps({
            "phase": args.phase, "verdict": "ABORTED", "error": str(exc),
        }, ensure_ascii=False, indent=2))
        return 1
    _print_summary(result)
    return int(result.get("exit_code", 0))


if __name__ == "__main__":
    raise SystemExit(main())
