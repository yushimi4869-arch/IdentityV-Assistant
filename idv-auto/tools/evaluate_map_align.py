# -*- coding: utf-8 -*-
"""P2 定位器离线回放：成功率、耗时、静止抖动；不伪造独立定位真值。"""
import argparse
from collections import Counter
import hashlib
import json
import re
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.hud import MapReader
from core.map_align import MapAlign

CURATED = [
    Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" / "多次试验总结出的固定刷新点",
    Path.home() / "Documents" / "MuMu共享文件夹" / "Screenshots" / "随机箱子位置样本&总路线指引样本",
]
DEFAULT_ROOTS = [
    ROOT / "pngshots",
    ROOT / "logs" / "_q5_frames",
    ROOT / "logs" / "_p0_live2_frames",
    ROOT / "logs" / "_p0_live3_frames",
    *CURATED,
]


def _stats(values):
    if not values:
        return {"median": None, "p95": None, "max": None}
    return {
        "median": round(float(np.median(values)), 4),
        "p95": round(float(np.percentile(values, 95)), 4),
        "max": round(float(np.max(values)), 4),
    }


def summarize(records, independent=True):
    total = len(records)
    success = sum(bool(r.get("ok")) for r in records)
    elapsed = [float(r["elapsed_ms"]) for r in records if r.get("elapsed_ms") is not None]
    jitters = []
    for previous, current in zip(records, records[1:]):
        if not (previous.get("ok") and current.get("ok")):
            continue
        if previous.get("sequence") != current.get("sequence"):
            continue
        if int(current.get("index", -1)) - int(previous.get("index", -2)) != 1:
            continue
        p0 = previous.get("player_screen")
        p1 = current.get("player_screen")
        if not p0 or not p1:
            continue
        raw_delta = float(np.hypot(p1[0] - p0[0], p1[1] - p0[1]))
        if raw_delta > 1.0:
            continue
        jitters.append(float(np.hypot(current["x"] - previous["x"],
                                      current["y"] - previous["y"])))
    static = dict(_stats(jitters), pairs=len(jitters))
    rate = success / total if total else 0.0
    performance = _stats(elapsed)
    return {
        "total": total,
        "success": success,
        "success_rate": rate,
        "failure_reasons": dict(Counter(r.get("reason", "unknown")
                                          for r in records if not r.get("ok"))),
        "scales": dict(Counter(str(r.get("scale")) for r in records if r.get("ok"))),
        "elapsed_ms": performance,
        "static_jitter_px": static,
        "error_px": {
            "median": None, "p95": None, "max": None,
            "status": "not_evaluated",
            "reason": "当前回放没有独立玩家全局坐标真值；不以目标航点或定位器自身输出冒充真值。",
        },
        "acceptance": {
            "success_rate_ge_95": (rate >= 0.95 if independent else None),
            "elapsed_median_le_30ms": ((bool(elapsed) and performance["median"] <= 30.0)
                                       if independent else None),
            "static_p95_le_5px": (static["p95"] <= 5.0 if jitters else None),
            "error_thresholds_evaluated": False,
            "p2_accepted": False,
        },
    }


def _decode(path):
    data = np.fromfile(str(path), dtype=np.uint8)
    if not data.size:
        return data, None
    return data, cv2.imdecode(data, cv2.IMREAD_COLOR)


def discover_candidates(roots, limit):
    reader = MapReader()
    seen = set()
    candidates = []
    rejected = Counter()
    for root in roots:
        if not root.exists():
            rejected["root_missing"] += 1
            continue
        for path in sorted(p for p in root.rglob("*") if p.suffix.lower() in {".png", ".jpg", ".jpeg"}):
            data, image = _decode(path)
            if image is None or image.shape[:2] != (1080, 1920):
                rejected["invalid_image"] += 1
                continue
            data = reader.read_location(image)
            if not data.get("found"):
                rejected["map_not_open"] += 1
                continue
            if data.get("view") != "fullview" or not data.get("player"):
                rejected["not_locatable_fullview"] += 1
                continue
            digest = hashlib.sha1(np.fromfile(str(path), dtype=np.uint8).tobytes()).hexdigest()
            if digest in seen:
                rejected["duplicate"] += 1
                continue
            seen.add(digest)
            candidates.append(path)
            if len(candidates) >= limit:
                return candidates, rejected
    return candidates, rejected


def _index(path, fallback):
    match = re.search(r"(\d+)(?!.*\d)", path.stem)
    return int(match.group(1)) if match else fallback


def evaluate(paths, continuous=False):
    align = MapAlign()
    records = []
    for fallback, path in enumerate(paths):
        _data, image = _decode(path)
        if not continuous:
            align.reset()
        result = align.locate(image, "f1") if image is not None else {
            "ok": False, "reason": "invalid_image", "elapsed_ms": 0.0,
        }
        try:
            name = str(path.relative_to(ROOT))
        except ValueError:
            name = str(path)
        record = {
            "path": name,
            "sequence": path.parent.name,
            "index": _index(path, fallback),
            **result,
        }
        records.append(record)
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, action="append")
    parser.add_argument("--sequence", type=Path, help="连续序列模式：不去重、不预筛选、不逐帧 reset")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "maps" / "emo_novice" / "p2_replay_report.json")
    args = parser.parse_args()
    continuous = args.sequence is not None
    if continuous:
        paths = sorted(p for p in args.sequence.rglob("*")
                       if p.suffix.lower() in {".png", ".jpg", ".jpeg"})[:args.limit]
        rejected = Counter()
    else:
        paths, rejected = discover_candidates(args.root or DEFAULT_ROOTS, args.limit)
    records = evaluate(paths, continuous=continuous)
    report = {
        "schema": 1,
        "mode": "continuous_sequence" if continuous else "independent_fullview",
        "ground_truth": "none",
        "candidate_rejections": dict(rejected),
        "summary": summarize(records, independent=not continuous),
        "records": records,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), **report["summary"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
