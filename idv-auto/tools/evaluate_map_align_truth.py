# -*- coding: utf-8 -*-
"""Step 2：已知合成平移真值 + myloc 单帧拒真评测（纯离线）。

真值链：原始帧玩家盘心 + P1 独立配准变换 - 主图原点；随后只平移地图内容，
保持地图 UI 不动。定位器自己的输出绝不反向写入真值。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.hud import MapReader  # noqa: E402
from core.map_align import MapAlign  # noqa: E402
from tools.build_master_map import discover_sources  # noqa: E402

REQUIRED_SHIFTS = ((0, 0), (103, -18), (-80, 40), (50, -18))
SHIFT_100 = ((100, 0), (-100, 0), (0, 100), (0, -100))
CONTENT_ROI = (770, 160, 1520, 920)
RED0 = "红色区域0-刚进室内大厅门-全览.png"
FIXED1 = "固定刷木箱点1-全览图（没有全开只能看到这一些）.png"
REFERENCE = "随机箱子样本10.png"
FULL_HOLDOUT = [
    "路线指引原图&随机箱子样本1.png",
    "随机箱子样本2（新手局只会刷两个大箱子）.png",
    "随机箱子样本3.png",
]


def decode(path):
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


def shift_map_content(frame, shift):
    """仅平移地图内容区，保留右下按钮等固定 UI；返回新图，不改原图。"""
    output = frame.copy()
    x0, y0, x1, y1 = CONTENT_ROI
    source = frame[y0:y1, x0:x1]
    matrix = np.float32([[1, 0, float(shift[0])], [0, 1, float(shift[1])]])
    output[y0:y1, x0:x1] = cv2.warpAffine(
        source, matrix, (source.shape[1], source.shape[0]), flags=cv2.INTER_NEAREST,
        borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return output


def _registration():
    meta = json.loads((ROOT / "maps" / "emo_novice" / "f1_master.json").read_text(encoding="utf-8"))
    report = json.loads((ROOT / "maps" / "emo_novice" / "f1_alignment_report.json").read_text(encoding="utf-8"))
    transforms = {name: dict(value) for name, value in meta["transforms"].items()}
    transforms.update({item["name"]: dict(item["transform"]) for item in report["holdout"]})
    return meta, transforms


def build_evaluation_cases():
    sources = {Path(path).name: Path(path) for path in discover_sources()}
    meta, transforms = _registration()
    red0_transform = transforms[RED0]
    bases = [
        ("calibration_local", sources[RED0], transforms[RED0], True),
        ("calibration_local", sources[FIXED1], transforms[FIXED1], True),
        ("calibration_full", sources[REFERENCE], transforms[REFERENCE], True),
    ]
    for name in FULL_HOLDOUT:
        bases.append(("holdout_full", sources[name], transforms[name], False))
    for index in (21, 22, 23, 25):
        # 同入口实机序列未参与主图拼接；原始配准证据来自同场景的 RED0，而非 MapAlign。
        path = ROOT / "logs" / "_p0_live3_frames" / f"frame_{index:05d}.png"
        bases.append(("holdout_local_live", path, red0_transform, False))
    cases = []
    for cohort, path, transform, include_100 in bases:
        shifts = REQUIRED_SHIFTS + (SHIFT_100 if include_100 else ())
        for shift in shifts:
            cases.append({
                "name": path.name, "path": str(path), "cohort": cohort,
                "shift": [int(shift[0]), int(shift[1])],
                "transform": {"dx": float(transform["dx"]), "dy": float(transform["dy"])},
                "canvas_origin": list(meta["canvas_origin_in_reference_panel"]),
            })
    return cases


def _stats(values):
    if not values:
        return {"median": None, "p95": None, "max": None}
    return {
        "median": round(float(np.median(values)), 4),
        "p95": round(float(np.percentile(values, 95)), 4),
        "max": round(float(np.max(values)), 4),
    }


def evaluate_truth(cases):
    align = MapAlign()
    reader = MapReader()
    cache = {}
    records = []
    for case in cases:
        path = Path(case["path"])
        if path not in cache:
            image = decode(path)
            if image is None:
                raise ValueError(f"无法读取评测帧：{path}")
            data = reader.read_location(image)
            if not data.get("player"):
                raise ValueError(f"评测真值缺少玩家盘心：{path}")
            ox, oy = case["canvas_origin"]
            center = data["player"]["center"]
            truth = [float(center[0] - 470 - ox + case["transform"]["dx"]),
                     float(center[1] - 60 - oy + case["transform"]["dy"])]
            cache[path] = (image, truth)
        image, truth = cache[path]
        shifted = shift_map_content(image, case["shift"])
        align.reset()
        result = align.locate(shifted, "f1")
        error = (float(np.hypot(result["x"] - truth[0], result["y"] - truth[1]))
                 if result.get("ok") else None)
        records.append({
            "name": case["name"], "cohort": case["cohort"], "shift": case["shift"],
            "truth_xy": truth, "error_px": error, **result,
        })
    return records


def summarize_truth(records):
    successes = [record for record in records if record.get("ok")]
    errors = [float(record["error_px"]) for record in successes]
    elapsed = [float(record["elapsed_ms"]) for record in records]
    shift100 = [record for record in records if abs(record["shift"][0]) == 100 or abs(record["shift"][1]) == 100]
    shift100_success = [record for record in shift100 if record.get("ok")]
    shift100_errors = [float(record["error_px"]) for record in shift100_success]
    rate = len(successes) / max(1, len(records))
    rate100 = len(shift100_success) / max(1, len(shift100))
    error_stats = _stats(errors)
    elapsed_stats = _stats(elapsed)
    shift100_error_stats = _stats(shift100_errors)
    cohorts = {}
    for cohort in sorted({record["cohort"] for record in records}):
        subset = [record for record in records if record["cohort"] == cohort]
        cohort_success = [record for record in subset if record.get("ok")]
        cohorts[cohort] = {
            "total": len(subset), "success": len(cohort_success),
            "success_rate": len(cohort_success) / max(1, len(subset)),
            "error_px": _stats([float(record["error_px"]) for record in cohort_success]),
        }
    acceptance = {
        "success_rate_ge_95": rate >= 0.95,
        "error_median_le_8": error_stats["median"] is not None and error_stats["median"] <= 8.0,
        "error_p95_le_15": error_stats["p95"] is not None and error_stats["p95"] <= 15.0,
        "error_max_le_25": error_stats["max"] is not None and error_stats["max"] <= 25.0,
        "shift_100_all_success": bool(shift100) and rate100 == 1.0,
        "shift_100_error_within_limits": (shift100_error_stats["p95"] is not None and
                                          shift100_error_stats["p95"] <= 15.0 and
                                          shift100_error_stats["max"] <= 25.0),
        "elapsed_median_le_30ms": bool(elapsed) and elapsed_stats["median"] <= 30.0,
        "independent_local_present": any(record["cohort"] == "holdout_local_live" for record in records),
        "holdout_full_present": any(record["cohort"] == "holdout_full" for record in records),
    }
    acceptance["step2_truth_accepted"] = all(acceptance.values())
    return {
        "total": len(records), "success": len(successes), "success_rate": rate,
        "error_px": error_stats, "elapsed_ms": elapsed_stats, "cohorts": cohorts,
        "shift_100": {
            "total": len(shift100), "success": len(shift100_success), "success_rate": rate100,
            "error_px": shift100_error_stats,
        },
        "failure_reasons": {
            reason: sum(1 for record in records if not record.get("ok") and record.get("reason") == reason)
            for reason in sorted({record.get("reason") for record in records if not record.get("ok")})
        },
        "acceptance": acceptance,
    }


def _add_unique(paths, path):
    path = Path(path)
    if path.is_file() and path not in paths:
        paths.append(path)


def _myloc_paths(reader):
    """工作区已有真实 myloc 标签全库，不设 10/12 张抽样上限。"""
    paths = []
    for path in sorted((ROOT / "pngshots" / "regions").glob("*.png")):
        data = reader.read_location(decode(path))
        if data.get("found") and data.get("view") == "myloc":
            _add_unique(paths, path)
    # 指令逐个点名的历史负样本；map_other_room 虽被 reader 判 unknown，真实标签仍是 myloc。
    for path in (
        ROOT / "logs" / "viewfix4" / "03_tap_mylocation.png",
        ROOT / "pngshots" / "map_f9" / "map_room_chests.png",
        ROOT / "pngshots" / "map_f9" / "map_other_room.png",
        ROOT / "logs" / "_n2_myloc_falsepositive.png",
    ):
        _add_unique(paths, path)
    # F10/F11 是历史 myloc 标定序列；钉位或 reader=myloc/unknown 均可作为序列内标签证据。
    for folder in ("_f10_frames", "_f11_frames"):
        for path in sorted((ROOT / "logs" / folder).glob("*.png")):
            data = reader.read_location(decode(path))
            player = data.get("player") or {}
            center = player.get("center")
            pin = center and float(np.hypot(center[0] - 1086, center[1] - 539)) <= 8.0
            if data.get("found") and center and (data.get("view") in ("myloc", "unknown") or pin):
                _add_unique(paths, path)
    return paths


def _fullview_paths(reader):
    """regions 全部 fullview + 指定可定位全览帧 + 真值局部/全开基础帧。"""
    paths = []
    for path in sorted((ROOT / "pngshots" / "regions").glob("*.png")):
        data = reader.read_location(decode(path))
        if data.get("found") and data.get("view") == "fullview":
            _add_unique(paths, path)
    overview = ROOT / "pngshots" / "map_f9" / "map_overview.png"
    if overview.is_file():
        data = reader.read_location(decode(overview))
        if data.get("found") and data.get("view") == "fullview":
            _add_unique(paths, overview)
    for case in build_evaluation_cases():
        _add_unique(paths, case["path"])
    return paths


def _fog_only_fullview_paths():
    """早局仅 1 房圆雾、无墙线支撑的未揭示全览帧；几何不可定位，必须拒绝。"""
    candidates = (
        ROOT / "logs" / "viewfix4" / "02_tap_fullview.png",
        ROOT / "logs" / "viewfix4" / "04_tap_fullview_again.png",
        ROOT / "pngshots" / "pc_probe_20261123" / "seq_049_165130.png",
    )
    return [path for path in candidates if path.is_file()]


def evaluate_view_gate():
    reader = MapReader()
    align = MapAlign()
    full_paths = _fullview_paths(reader)
    fog_paths = _fog_only_fullview_paths()
    myloc_records = []
    for path in _myloc_paths(reader):
        align.reset()
        result = align.locate(decode(path), "f1")
        myloc_records.append({"path": str(path), "first_call": result})
    full_records = []
    for path in full_paths:
        align.reset()
        result = align.locate(decode(path), "f1")
        full_records.append({"path": str(path), "result": result})
    fog_records = []
    for path in fog_paths:
        align.reset()
        result = align.locate(decode(path), "f1")
        fog_records.append({"path": str(path), "result": result})
    negative_records = [{"path": "synthetic_empty", "result": align.locate(np.zeros((1080, 1920, 3), np.uint8), "f1")}]
    curated = Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" / "随机箱子位置样本&总路线指引样本"
    for path in sorted(curated.glob("*样本4*.png"))[:1]:
        align.reset()
        negative_records.append({"path": str(path), "result": align.locate(decode(path), "f1")})
    myloc_false_accept = sum(bool(record["first_call"].get("ok")) for record in myloc_records)
    full_false_reject = sum(not bool(record["result"].get("ok")) for record in full_records)
    fog_false_accept = sum(bool(record["result"].get("ok")) for record in fog_records)
    negative_false_accept = sum(bool(record["result"].get("ok")) for record in negative_records)
    report = {
        "myloc": {"total": len(myloc_records), "false_accept": myloc_false_accept, "records": myloc_records},
        "fullview": {"total": len(full_records), "false_reject": full_false_reject, "records": full_records},
        "fog_only_fullview": {
            "total": len(fog_records), "false_accept": fog_false_accept, "records": fog_records,
        },
        "negative": {"total": len(negative_records), "false_accept": negative_false_accept, "records": negative_records},
    }
    report["accepted"] = (
        len(myloc_records) >= 10 and len(full_records) >= 10 and len(fog_records) >= 2 and
        myloc_false_accept == 0 and full_false_reject == 0 and
        fog_false_accept == 0 and negative_false_accept == 0
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "Step2_真值定位验收_20261123.json")
    args = parser.parse_args()
    records = evaluate_truth(build_evaluation_cases())
    report = {
        "schema": 1,
        "ground_truth": "原始玩家盘心 + P1 独立配准；合成平移只改变内容区，不回填 MapAlign 输出",
        "truth_summary": summarize_truth(records),
        "view_gate": evaluate_view_gate(),
        "records": records,
    }
    report["accepted"] = report["truth_summary"]["acceptance"]["step2_truth_accepted"] and report["view_gate"]["accepted"]
    with open(args.output, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({"output": str(args.output), "accepted": report["accepted"],
                      "truth": report["truth_summary"],
                      "view_gate": {key: value for key, value in report["view_gate"].items() if key != "accepted"}}, 
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
