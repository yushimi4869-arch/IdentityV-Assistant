# -*- coding: utf-8 -*-
"""单帧调试：`MuMu-20261001-192354-666.png` 的「小瓷瓶」名牌为何闸开但 OCR 空。

该帧的全屏 OCR 明明读到 `(1106,583) 65x35 「小瓷瓶」`，而闸块是
(1115,595) 40x28（只有「小瓷瓶」三字中的一部分，宽 40px）。
⇒ 说明**闸块只覆盖了名牌文字的一部分**，裁带又太紧 ⇒ 无内容可读。

本脚本扫一遍 padding 组合，找出能读出的最小裁带。
"""
from __future__ import annotations

import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import hud  # noqa: E402

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
FRAME = "MuMu-20261001-192354-666.png"


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def main() -> int:
    img = imread_u(os.path.join(SAMPLE, FRAME))
    blobs = [(1115, 595, 40, 28), (1317, 164, 110, 81), (791, 772, 105, 85)]
    ocr = hud.get_ocr(hud.OCR_PANEL)

    print("== 以最小块 (1115,595) 40x28 为中心，扫 padding")
    for padl, padr, padu, padd in ((30, 14, 10, 10), (60, 60, 14, 14),
                                   (90, 90, 20, 20), (120, 120, 24, 24),
                                   (150, 150, 30, 30)):
        x, y, w, h = 1115, 595, 40, 28
        x0, y0 = max(0, x - padl), max(0, y - padu)
        x1, y1 = min(1920, x + w + padr), min(1080, y + h + padd)
        crop = np.ascontiguousarray(img[y0:y1, x0:x1])
        t = time.perf_counter()
        res, _ = ocr(crop)
        dt = (time.perf_counter() - t) * 1000
        print(f"  pad=({padl},{padr},{padu},{padd}) 裁 {crop.shape[1]}x{crop.shape[0]}"
              f" {dt:>5.0f}ms  {[t for _, t, _ in (res or [])]}")

    print("\n== 三个块各自单独读（大 padding）")
    for (x, y, w, h) in blobs:
        x0, y0 = max(0, x - 90), max(0, y - 20)
        x1, y1 = min(1920, x + w + 90), min(1080, y + h + 20)
        crop = np.ascontiguousarray(img[y0:y1, x0:x1])
        t = time.perf_counter()
        res, _ = ocr(crop)
        dt = (time.perf_counter() - t) * 1000
        print(f"  块 ({x},{y}){w}x{h} → 裁 {crop.shape[1]}x{crop.shape[0]} {dt:>5.0f}ms "
              f"{[t for _, t, _ in (res or [])]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
