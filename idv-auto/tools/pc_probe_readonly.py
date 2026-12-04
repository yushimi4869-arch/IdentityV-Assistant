# -*- coding: utf-8 -*-
"""Step 3-A 只读 PC 探针：采集/窗口/视觉读数，不触碰任何输入适配器。

用法：
  py -3.12 tools/pc_probe_readonly.py --self-check
  py -3.12 tools/pc_probe_readonly.py --label 03_early_fullview
  py -3.12 tools/pc_probe_readonly.py --report

硬约束：本文件不得导入或实例化键盘/鼠标输入类；所有游戏画面切换由用户手动完成。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import re
import statistics
import sys
import time

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import hud  # noqa: E402
from core import map_align  # noqa: E402
from core.pc_platform import CaptureError, PcCapture, Win32WindowApi  # noqa: E402

import config  # noqa: E402

DEFAULT_OUT = ROOT / "pngshots" / "pc_probe_20261123"
DOCS_DIR = ROOT / "docs"
REPORT_SCHEMA = 1
REPORT_STEM = "Step3_PC视觉等价性差异表_20261123"

# 已知 MuMu 对照只作为草稿线索；缺失时明确标未映射，不伪造等价结论。
MUMU_REFERENCES = {
    "01_lobby": "pngshots/lobby/lobby_a.png",
    "03_0_entry_1room_fullview": "pngshots/regions/红色区域0-刚进室内大厅门-全览.png",
    "03_early_fullview": "pngshots/regions/红色区域0-刚进室内大厅门-全览.png",
    "06_myloc": "logs/viewfix4/03_tap_mylocation.png",
}

# 逐帧目视偏差实测备注（Step 3-A.5 复核结论，避免人工结论只留在聊天里）。
VISUAL_NOTES = {
    "03_0_entry_1room_fullview": (
        "早局 1 房圆形迷雾；旧阈值曾以 0.0082 峰差假阳放行 125.5 px，现由 MapAlign 拒绝"),
    "03_early_fullview": "干净早局 2 房全览；MapAlign 通过，面板原点距 [314.5, 180.1] ≤ 10 px",
    "04_moved_fullview": (
        "左侧约 300 px 存在豆包客户端白色窗口遮挡（位于图例裁剪区内，floor_mask 未受污染，"
        "MapAlign 通过）"),
    "05_reopened_fullview": (
        "鼠标白色光标压住右下角「全览」按钮图标，MAP_OPEN_GATE 锚点分降至 0.6122"),
    "06_myloc": "干净「我的位置」视图；MapAlign 必须拒绝，不得给全局坐标",
}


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


def label_path(tag, out_dir=DEFAULT_OUT):
    """把用户给的标签收束成 out_dir 下的单层 PNG 文件名。"""
    out_dir = pathlib.Path(out_dir)
    name = pathlib.Path(str(tag).replace("\\", "/")).name
    name = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]+", "_", name).strip("._")
    if not name:
        raise ValueError("截图标签为空或全是非法字符")
    if not name.lower().endswith(".png"):
        name += ".png"
    return out_dir / name


def save_frame(frame, tag, out_dir=DEFAULT_OUT):
    path = label_path(tag, out_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", frame)
    if not ok:
        raise RuntimeError(f"PNG 编码失败：{path}")
    encoded.tofile(str(path))
    return path


def _anchor_scores(frame, reader):
    gate = hud.MAP_OPEN_GATE
    anchor = gate["anchor"]
    tw, th = anchor["template_size"]
    pad = int(anchor["pad"])
    ax, ay = int(anchor["x"]), int(anchor["y"])
    anchor_roi = (ax - pad, ay - pad, ax + tw + pad, ay + th + pad)
    score, loc = reader.bank.best_score(frame, gate["tpl"], roi=anchor_roi)
    wide_score, wide_loc = reader.bank.best_score(frame, gate["tpl"], roi=gate["roi"])
    return {
        "threshold": gate["threshold"],
        "anchor_score": float(score),
        "anchor_best_xy": list(loc) if loc is not None else None,
        "anchor_expected_xy": [ax, ay],
        "anchor_offset_px": ([int(loc[0]) - ax, int(loc[1]) - ay] if loc is not None else None),
        "wide_score": float(wide_score),
        "wide_best_xy": list(wide_loc) if wide_loc is not None else None,
        "wide_roi": list(gate["roi"]),
        "anchor_roi": list(anchor_roi),
    }


def _panel_floor(frame):
    px, py, px1, py1 = hud.MAP_PANEL
    panel = frame[py:py1, px:px1]
    # crop_ui=True 排除左侧 x<300 图例区：图例色块会被色段候选误当地板（Step 3-A.5）。
    mask = map_align.floor_mask(panel, crop_ui=True)
    return {
        "map_panel": list(hud.MAP_PANEL),
        "panel_size": [int(panel.shape[1]), int(panel.shape[0])],
        "floor_mask_px": int(mask.sum()),
        "floor_mask_ratio": float(mask.mean()) if mask.size else 0.0,
    }


def _q_scan_reading(frame):
    ocr = hud.get_ocr(hud.OCR_PANEL)
    # PC 实测数字 '5000' 到 x≈1080；旧 x2=1000 会截断。D006 回退改 config 即可。
    band = tuple(getattr(config, "Q_SCAN_VALUE_BAND", (830, 825, 1150, 880)))
    x1, y1, x2, y2 = band
    crop = np.ascontiguousarray(frame[y1:y2, x1:x2])
    res, _ = ocr(crop) if crop.size else (None, None)
    texts = [r[1] for r in (res or [])]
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


def _bag_reading(frame):
    reader = hud.BackpackReader()
    return {
        "value_box": list(reader.box),
        "backpack_value": reader.read(frame),
        "white_ratio": float(reader.fill_ratio(frame)),
    }


def _interaction_reading(frame):
    pickup = hud.PickupReader().read(frame)
    door = hud.DoorPromptReader().read(frame)
    return {"pickup": pickup, "door_prompt": door}


def _settle_reading(frame):
    settle = hud.SettleReader().read(frame)
    submit = hud.SubmitButtonReader().read(frame)
    # texts 可能很长；草稿里保留前 30 条便于比对，完整文本不丢。
    settle["texts"] = settle.get("texts", [])[:30]
    submit["texts"] = submit.get("texts", [])[:20]
    return {"settle": settle, "submit_button": submit}


def analyze_frame(frame, name, map_reader, aligner):
    row = {
        "file": name,
        "size": [int(frame.shape[1]), int(frame.shape[0])],
        "channels": int(frame.shape[2]) if frame.ndim == 3 else 1,
        "anchor": _anchor_scores(frame, map_reader),
        "panel": _panel_floor(frame),
        "map_open": bool(map_reader.is_open(frame)),
        "visual_deviation": "待人工/Antigravity 目视确认",
    }
    stem = pathlib.Path(name).stem
    if row["map_open"]:
        try:
            data = map_reader.read(frame)
            row["map"] = {
                "view": data.get("view"),
                "player": data.get("player"),
                "chests": data.get("chests"),
                "rooms_count": len(data.get("rooms") or []),
                "score": data.get("score"),
            }
            row["gold_blobs"] = map_reader._gold_blobs(frame)
        except Exception as exc:  # 探针必须如实记录单帧失败
            row["map_error"] = repr(exc)
    if stem.startswith(("03_", "04_", "05_")):
        try:
            row["map_align"] = aligner.locate(frame, "f1")
        except Exception as exc:
            row["map_align_error"] = repr(exc)
    if stem.startswith("07_"):
        row["q_scan"] = _q_scan_reading(frame)
    if stem.startswith("08_"):
        row["interaction"] = _interaction_reading(frame)
    if stem.startswith("09_"):
        row["bag"] = _bag_reading(frame)
    if stem.startswith("10_"):
        row["settle"] = _settle_reading(frame)
    return _jsonable(row)


def _content_shift(frames):
    ref = frames.get("04_moved_fullview.png")
    moved = frames.get("05_reopened_fullview.png")
    if ref is None or moved is None:
        return None
    px, py, px1, py1 = hud.MAP_PANEL
    ref_panel = ref[py:py1, px:px1]
    moved_panel = moved[py:py1, px:px1]
    ref_mask = map_align.floor_mask(ref_panel, crop_ui=True)
    moved_mask = map_align.floor_mask(moved_panel, crop_ui=True)
    shift = map_align.estimate_translation(
        ref_panel, moved_panel, reference_mask=ref_mask, frame_mask=moved_mask, refine=True)
    return _jsonable({**shift, "note": "estimate_translation：ref→frame 内容位移 (dx,dy)"})


def _markdown_table(rows):
    header = ("| 文件 | PC 尺寸 | 地图开 | 锚点分/偏移 | 宽窗分 | 面板地板 px | "
              "MapAlign（得分/包含度/耗时） | Q 扫描 | MuMu 对照 | 目视偏差 |")
    lines = [header, "|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        align = row.get("map_align") or {}
        align_text = ("—" if not align else
                      f"{align.get('score', 0):.3f}/"
                      f"{align.get('containment', 0):.3f}/"
                      f"{align.get('elapsed_ms', 0):.1f}ms "
                      f"{'OK' if align.get('ok') else align.get('reason')}")
        q_scan = row.get("q_scan") or {}
        q_text = "—" if not q_scan else (
            f"max={q_scan.get('max_number')} " + "/".join(q_scan.get("texts") or []))
        anchor = row["anchor"]
        offset = anchor["anchor_offset_px"]
        anchor_text = f"{anchor['anchor_score']:.3f}/{'—' if offset is None else tuple(offset)}"
        lines.append(
            f"| {row['file']} | {row['size'][0]}×{row['size'][1]} | "
            f"{'是' if row['map_open'] else '否'} | {anchor_text} | "
            f"{anchor['wide_score']:.3f} | {row['panel']['floor_mask_px']} | "
            f"{align_text} | {q_text} | {row.get('mumu_reference') or '未映射'} | "
            f"{row['visual_deviation']} |")
    return "\n".join(lines)


def build_report(frames_dir=DEFAULT_OUT, docs_dir=DOCS_DIR):
    frames_dir = pathlib.Path(frames_dir)
    docs_dir = pathlib.Path(docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    paths = sorted(frames_dir.glob("*.png")) if frames_dir.is_dir() else []
    frames = {}
    for path in paths:
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            frames[path.name] = frame
    map_reader = hud.MapReader()
    aligner = map_align.MapAlign()
    rows = [analyze_frame(frame, name, map_reader, aligner)
            for name, frame in sorted(frames.items())]
    for row in rows:
        row["mumu_reference"] = MUMU_REFERENCES.get(pathlib.Path(row["file"]).stem)
        note = VISUAL_NOTES.get(pathlib.Path(row["file"]).stem)
        if note:
            row["visual_deviation"] = note
    shift = _content_shift(frames)
    report = {
        "schema": REPORT_SCHEMA,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "frames_dir": str(frames_dir),
        "frame_count": len(rows),
        "expected_frames": [
            "01_lobby.png", "02_outdoor_before_enter.png",
            "03_0_entry_1room_fullview.png", "03_early_fullview.png",
            "04_moved_fullview.png", "05_reopened_fullview.png", "06_myloc.png",
            "07_q_scan_chest.png", "08_f_prompt_or_door.png", "09_bag_tab.png",
            "10_settle.png",
        ],
        "baseline": {
            "resolution": [1920, 1080],
            "map_panel": list(hud.MAP_PANEL),
            "map_button_anchor": [1612, 938],
            "map_button_threshold": hud.MAP_OPEN_GATE["threshold"],
            "mumu_references": MUMU_REFERENCES,
        },
        "content_shift_04_to_05": shift,
        "rows": rows,
        "pending": [
            "目视偏差需人工/Antigravity 对照 MuMu 参考帧确认。",
            "PC 真值坐标尚未建立；MapAlign 行只记录读数，不宣称等价。",
            "01/02/06/07/08/09/10 的 MuMu 对照未全部映射时保持 None，不伪造基线。",
        ],
    }
    json_path = docs_dir / f"{REPORT_STEM}.json"
    md_path = docs_dir / f"{REPORT_STEM}.md"
    json_path.write_text(json.dumps(_jsonable(report), ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8", newline="\n")
    md_lines = [
        "# Step 3-A PC vs MuMu 视觉等价性差异表（草稿）",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 帧目录：`{frames_dir}`；已发现 **{len(rows)}/{len(report['expected_frames'])}** 张约定截图。",
        f"- 分辨率硬口径：1920×1080；MAP_PANEL：`{hud.MAP_PANEL}`；"
        f"按钮锚点：`(1612,938)±8`，阈值 {hud.MAP_OPEN_GATE['threshold']}。",
        "",
        "## 逐帧读数",
        "",
        _markdown_table(rows) if rows else "**尚无 PC 截图，待采集。**",
        "",
        "## 04 → 05 内容位移",
        "",
        (f"`dx={shift['dx']:.2f}, dy={shift['dy']:.2f}, score={shift['score']:.4f}, "
         f"method={shift['method']}`" if shift else "缺少 04/05 同局全览帧，暂不可算。"),
        "",
        "## 待人工确认",
        "",
        *[f"- {item}" for item in report["pending"]],
        "",
        "> 本表只读生成，不代表 Step 3-A 通过；任何结论须经 Antigravity 复核。",
        "",
    ]
    md_path.write_text("\n".join(md_lines), encoding="utf-8", newline="\n")
    report["json_path"] = str(json_path)
    report["md_path"] = str(md_path)
    return report


def _capture_self_check(backend="auto", frame_count=30, still_seconds=2.0,
                        timeout=3.0, label=None, out_dir=DEFAULT_OUT):
    api = Win32WindowApi()
    capture = PcCapture(backend=backend, timeout=timeout, window_api=api)
    frames = []
    still_frames = 0
    still_max_gap_ms = 0.0
    started = time.perf_counter()
    try:
        capture.connect()
        title = api.window_title(capture.hwnd)
        client = api.client_rect(capture.hwnd)
        info = {
            "hwnd": int(capture.hwnd),
            "window_title": title,
            "dpi_awareness": api.dpi_awareness,
            "client_rect": [int(v) for v in client],
            "client_size": [int(capture.width), int(capture.height)],
            "expected_size": list(capture.expected_size),
            "backend_requested": backend,
        }
        durations = []
        last_frame = None
        for _ in range(max(1, int(frame_count))):
            t0 = time.perf_counter()
            last_frame = capture.grab(copy=False)
            durations.append((time.perf_counter() - t0) * 1000.0)
        ordered = sorted(durations)
        fps = len(durations) / max(1e-9, sum(durations) / 1000.0)
        still_deadline = time.perf_counter() + max(0.0, float(still_seconds))
        previous = time.perf_counter()
        while time.perf_counter() < still_deadline:
            last_frame = capture.grab(copy=False)
            now = time.perf_counter()
            still_max_gap_ms = max(still_max_gap_ms, (now - previous) * 1000.0)
            previous = now
            still_frames += 1
            time.sleep(0.01)
        saved = None
        if label:
            last_frame = capture.grab(copy=True)
            saved = save_frame(last_frame, label, out_dir)
        info.update({
            "backend_actual": capture.backend_name,
            "degraded": capture.degraded,
            "degrade_count": capture.degrade_count,
            "degrade_reason": capture.degrade_reason,
            "last_error": capture.last_error,
            "grab_frames": len(durations),
            "fps": fps,
            "median_ms": statistics.median(durations),
            "p95_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
            "max_ms": max(durations),
            "still_seconds": float(still_seconds),
            "still_frames": still_frames,
            "still_max_gap_ms": still_max_gap_ms,
            "still_timeout": False,
            "saved_png": str(saved) if saved else None,
            "total_seconds": time.perf_counter() - started,
            "ok": True,
        })
        return info
    finally:
        capture.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true",
                        help="30 帧 FPS/中位耗时 + 静止 2s 不超时检查")
    parser.add_argument("--label", help="保存单帧到样本目录，例如 03_early_fullview")
    parser.add_argument("--report", action="store_true",
                        help="离线批量生成差异表 JSON + Markdown 草稿")
    parser.add_argument("--backend", default="auto", choices=("auto", "wgc", "dxcam", "mss"))
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--still-seconds", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=3.0)
    parser.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    if not (args.self_check or args.label or args.report):
        parser.print_help()
        return 2
    if args.report:
        report = build_report(args.out_dir, DOCS_DIR)
        print(json.dumps(_jsonable({
            "frame_count": report["frame_count"],
            "json": report["json_path"],
            "markdown": report["md_path"],
            "pending": report["pending"],
        }), ensure_ascii=False, indent=2))
    if args.self_check or args.label:
        try:
            info = _capture_self_check(
                backend=args.backend, frame_count=args.frames,
                still_seconds=args.still_seconds, timeout=args.timeout,
                label=args.label, out_dir=args.out_dir)
        except (CaptureError, RuntimeError, OSError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            return 1
        stamp = time.strftime("%Y%m%d_%H%M%S")
        summary_path = args.out_dir / f"selfcheck_{stamp}.json"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        info["summary_json"] = str(summary_path)
        summary_path.write_text(json.dumps(_jsonable(info), ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8", newline="\n")
        print(json.dumps(_jsonable(info), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
