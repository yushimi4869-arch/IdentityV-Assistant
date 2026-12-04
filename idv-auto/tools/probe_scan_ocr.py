# -*- coding: utf-8 -*-
"""Q 键扫描提示的 **OCR 可读性** 实测（复用生产 `hud.get_ocr`）。

要回答三个问题：
  1. 扫描提示（如「有些陈旧的木箱」「上锁的古董柜子」）能否被 RapidOCR 稳定读出？
  2. 提示出现在屏幕的哪个区域？能否用**窄带 OCR**（~30ms）覆盖？
  3. 全屏 OCR 的实测耗时（决定能否 1s 一次高频调用）。

用法：
    PY tools/probe_scan_ocr.py                 # 全屏 OCR 全部样本
    PY tools/probe_scan_ocr.py --band          # 额外试窄带
    PY tools/probe_scan_ocr.py --limit 4       # 只跑前 4 张
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import hud  # noqa: E402

SAMPLE_DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

# 提示文字出现的候选带（全屏坐标）；由第 1 轮全屏结果收紧
BAND = (900, 420, 1500, 640)


def imread_u(path: str) -> np.ndarray:
    buf = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"解码失败: {path}")
    return img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--band", action="store_true", help="额外测窄带 OCR")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    files = sorted(f for f in os.listdir(SAMPLE_DIR) if f.lower().endswith(".png"))
    if args.limit:
        files = files[:args.limit]

    full = hud.get_ocr(hud.OCR_FULLSCREEN)
    band = hud.get_ocr(hud.OCR_PANEL) if args.band else None
    print(f"OCR 引擎就绪：full={hud.OCR_FULLSCREEN}\n")

    rows = []
    for f in files:
        img = imread_u(os.path.join(SAMPLE_DIR, f))
        t0 = time.perf_counter()
        res, _ = full(np.ascontiguousarray(img))
        dt_full = (time.perf_counter() - t0) * 1000

        items = []
        for box, txt, score in (res or []):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append(dict(txt=txt, score=round(float(score), 3),
                              x=int(min(xs)), y=int(min(ys)),
                              w=int(max(xs) - min(xs)), h=int(max(ys) - min(ys))))
        row = dict(file=f, ms_full=round(dt_full, 1), n=len(items), items=items)

        if band is not None:
            x0, y0, x1, y1 = BAND
            sub = np.ascontiguousarray(img[y0:y1, x0:x1])
            t1 = time.perf_counter()
            res2, _ = band(sub)
            dt_band = (time.perf_counter() - t1) * 1000
            row["ms_band"] = round(dt_band, 1)
            row["band_items"] = [t for _, t, _ in (res2 or [])]

        rows.append(row)

        print(f"== {f}  全屏 {dt_full:.0f}ms  条目 {len(items)}"
              + (f"  窄带 {row.get('ms_band', 0):.0f}ms" if band is not None else ""))
        for it in items:
            print(f"    ({it['x']:>4},{it['y']:>4}) {it['w']:>4}x{it['h']:<3} "
                  f"{it['score']:.2f}  {it['txt']}")
        if band is not None:
            print(f"    窄带: {row['band_items']}")

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "scan_ocr_probe.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)

    avg = sum(r["ms_full"] for r in rows) / max(1, len(rows))
    print(f"\n全屏 OCR 平均 {avg:.0f}ms/次 → {os.path.join(OUT, 'scan_ocr_probe.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
