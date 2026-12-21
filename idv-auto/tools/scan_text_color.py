# -*- coding: utf-8 -*-
"""**按 OCR 文字框采样**：量出"物件名文字"到底是什么颜色。

为什么不用上一版的做法（`scan_outline_color.py`）：
    那版在**整个世界区**上撒 HSV 阈值，结果**抓到了背景** ——
    木质家具落在"金色"色域、发光 UI/墙饰落在"白蓝"色域，
    于是每张图四类都非零，**完全分不开**。
    （教训与"容器白名单"同类：**没有定位就撒阈值 = 捡垃圾**。）

    ⇒ 正确做法：**先用 OCR 拿到文字框的精确坐标，再只采那个框内的像素**。
      OCR 框是现成的、已被本项目大量使用（`hud.get_ocr`），比手写阈值可靠得多。

同时量「描边」：在文字**框下方**一段距离找**彩色发光像素**（描边通常环绕物件本体），
按用户给的分类看主色是哪一类。

用户给的 ground truth（2026-10-01 22:4x）：
    · 箱子 / 能敲出物品的瓷瓶 → **金色**描边
    · 散落在地上的物品       → **白蓝**描边
    · 怪物                   → **红色**描边
    · 文字：**大箱子紫色**，其余物品**白蓝**

用法：
    python tools/scan_text_color.py            # 跑已知类别帧
    python tools/scan_text_color.py --save     # 存"文字框 + 采样点"的可视化供复核
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import hud                         # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HOME, "logs", "scan", "text_color")

# 世界区（物件名标签都在这里）
WORLD = (300, 150, 1700, 820)

# ── 类别判据（量完再定；此处只做"最近类"的初版）──────────────────────
#   色相以 OpenCV 的 0~179 为准。
ANCHORS = {
    "gold":   ("金色描边（箱/能敲出物品的瓷瓶）", 25, 150),
    "blue_white": ("白蓝（地面物/普通文字）", 112, 40),
    "red":    ("红色（怪物）", 2, 170),
    "purple": ("紫色（大箱子文字）", 145, 120),
}

FRAMES = [
    ("扫描（Q键）样本", "MuMu-20261001-192333-224.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192416-456.png", "木箱 + 小瓷瓶"),
    ("扫描（Q键）样本", "MuMu-20261001-192452-663.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192519-470.png", "小梳妆镜"),
    ("扫描（Q键）样本", "MuMu-20261001-192601-678.png", "木箱"),
    ("扫描（Q键）样本", "扫描完成小木箱轮廓.png", "木箱"),
    ("负重状态和箱子样本", "大箱子交互气泡样本.png", "★大箱子（用户说文字是紫色）"),
    ("多次试验总结出的固定刷新点", "固定刷木箱点1.png", "木箱"),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, i):
    ok, b = cv2.imencode(".png", i)
    if ok:
        b.tofile(p)


def nearest(h, s, v):
    """按色相+饱和把像素归到最近的一类（只用于粗判，真值看数字）。"""
    if v < 90:
        return "dark"
    best, bd = None, 1e9
    for k, (_, ah, asat) in ANCHORS.items():
        dh = min(abs(h - ah), 180 - abs(h - ah)) * 2.0      # 色相差加权
        ds = abs(s - asat) * 0.35
        d = dh + ds
        if d < bd:
            best, bd = k, d
    return best


def main():
    ap = argparse.ArgumentParser(description="按 OCR 框采样物件名文字颜色")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--pad", type=int, default=3, help="文字框内缩像素（避开描边）")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    ocr = hud.get_ocr(hud.OCR_PANEL)
    report = []

    cases = [(os.path.join(ROOT, d, f), lab) for d, f, lab in FRAMES]
    cases += [(p, "旧衣架（地面散落物，真机）")
              for p in sorted(glob.glob(os.path.join(HOME, "logs", "scan", "ui_live", "*.png")))[10:11]]

    for path, lab in cases:
        if not os.path.isfile(path):
            print(f"⚠️ 跳过（不存在）: {path}")
            continue
        img = imread_u(path)
        x0, y0, x1, y1 = WORLD
        sub = np.ascontiguousarray(img[y0:y1, x0:x1])
        # 放大 2 倍跑 OCR：标签是小字，不放大读不到（真机实测）
        big = cv2.resize(sub, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        res, _ = ocr(big)
        print(f"\n===== {lab}")
        rows = []
        for box, txt, score in (res or []):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            bx0, by0 = int(min(xs) / 2), int(min(ys) / 2)
            bx1, by1 = int(max(xs) / 2), int(max(ys) / 2)
            # 缩到框内，避开边缘（描边/抗锯齿）
            ix0, iy0 = bx0 + args.pad, by0 + args.pad
            ix1, iy1 = max(ix0 + 1, bx1 - args.pad), max(iy0 + 1, by1 - args.pad)
            if ix1 - ix0 < 2 or iy1 - iy0 < 2:
                continue
            crop = sub[iy0:iy1, ix0:ix1]
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
            H = hsv[..., 0].astype(int)
            S = hsv[..., 1].astype(int)
            V = hsv[..., 2].astype(int)
            # 只统计"亮像素"（文字本体的高光），背景是暗的
            lit = V >= max(120, int(np.percentile(V, 80)))
            cls = {}
            if lit.sum() >= 4:
                for h, s, v in zip(H[lit], S[lit], V[lit]):
                    k = nearest(int(h), int(s), int(v))
                    cls[k] = cls.get(k, 0) + 1
            n = max(1, int(lit.sum()))
            cls_pct = {k: round(v * 100.0 / n) for k, v in sorted(cls.items(),
                                                                  key=lambda kv: -kv[1])}
            hmed = int(np.median(H[lit])) if lit.sum() else -1
            smed = int(np.median(S[lit])) if lit.sum() else -1
            vmed = int(np.median(V[lit])) if lit.sum() else -1
            print(f"  「{txt}」 框=({bx0},{by0})-({bx1},{by1}) "
                  f"亮像素{n:>4}  中位 HSV=({hmed},{smed},{vmed})  {cls_pct}")
            rows.append(dict(text=txt, box=[bx0, by0, bx1, by1], score=float(score),
                             h=hmed, s=smed, v=vmed, cls=cls_pct, n_lit=int(lit.sum())))
        report.append(dict(label=lab, path=path, texts=rows))

    json.dump(report, open(os.path.join(OUT, "text_color.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'text_color.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
