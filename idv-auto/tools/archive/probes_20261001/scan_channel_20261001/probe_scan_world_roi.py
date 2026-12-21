# -*- coding: utf-8 -*-
"""Q 扫描闸门：**世界 ROI 下界**才是真凶，不是 `EXCL_Y`。

上一版 `probe_scan_gate_tune.py` 只网格化了 `EXCL_Y`，却把 `WORLD` 固定在
`(300,150,1700,880)` —— 那样无论 `EXCL_Y` 怎么调都**看不到 y>880 的标签**。
本脚本把 **世界 ROI 下界 `wy1`** 与 **排除带 `excl_y`** 一起网格化，回答：

  * 用户样本 `多次试验总结出的固定刷新点/固定刷木箱点1.png` 的扫描提示
    落在 **y≈912**（被 `wy1=880` 结构性截掉）⇒ 扩到 900/960/1080 各会怎样？
  * 扩展下界会把**底部 HUD**（体力条 / 道具栏 / 快捷键 / Tab 价值）纳入扫描范围
    ⇒ 闸开帧数与 OCR 次数涨多少？**干净负样本**上会不会出现假阳？

口径：真阳只应出现在 `扫描（Q键）样本`（12 张，其中 `未扫描状态.png` 应闸关）；
干净负样本 = `负重状态和箱子样本` + `9月28日晚上9点44样本集` + `按下L揭示真相后的样本画面`
（52 张，假阳期望 0）；`随机箱子位置样本&总路线指引样本` 单列观察（含 UI 文本干扰）。
"""
from __future__ import annotations

import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import hud  # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WX0, WY0, WX1 = 300, 150, 1700
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
EXCL_X = 1920

POS_DIR = "扫描（Q键）样本"
NEG_DIRS = ("负重状态和箱子样本", "9月28日晚上9点44样本集", "按下L揭示真相后的样本画面")
WATCH_DIR = "随机箱子位置样本&总路线指引样本"

ITEM_WORDS = ("木箱", "瓷瓶", "柜子", "箱子", "宝箱", "容器", "梳妆", "汤勺", "花灯",
              "灯具", "酒桶", "饮料桶", "秘言", "钟", "书", "椅子", "画", "银器",
              "餐具", "烛台", "摆件", "古玩", "藏品", "坛", "瓶")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")

PAD_L, PAD_U, PAD_R, PAD_D = 30, 10, 14, 10

# (世界 ROI 下界, 排除带下界)  —— excl_y 必须 ≥ wy1 才不是恒真/恒假
GRID = [(880, 845), (880, 880), (900, 960), (960, 960), (1080, 960), (1080, 1080)]

# 只对"有争议的那几档"打印逐帧明细（否则输出太吵）
VERBOSE = True


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def gate(img, wy1, excl_y):
    sub = img[WY0:wy1, WX0:WX1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        X, Y = x + WX0, y + WY0
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H):
            continue
        if a / float(w * h) < MIN_FILL or w < MIN_W:
            continue
        if Y >= excl_y or X >= EXCL_X:
            continue
        out.append((int(X), int(Y), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def verdict(texts):
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False
    return any(k in blob for k in ITEM_WORDS)


def main() -> int:
    ocr = hud.get_ocr(hud.OCR_PANEL)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    frames = {}
    for d in dirs:
        files = sorted(f for f in os.listdir(os.path.join(ROOT, d))
                       if f.lower().endswith((".png", ".jpg")))
        frames[d] = [(f, imread_u(os.path.join(ROOT, d, f))) for f in files]
    n_tot = sum(len(v) for v in frames.values())
    print(f"共 {n_tot} 帧 / {len(frames)} 目录")

    rows = []
    for wy1, excl_y in GRID:
        t0 = time.perf_counter()
        per, open_n, ocr_n, tp, fp, watch = {}, 0, 0, 0, 0, 0
        for d, fs in frames.items():
            o = y = 0
            for f, img in fs:
                blobs = gate(img, wy1, excl_y)
                if not blobs:
                    continue
                o += 1
                open_n += 1
                x, yy, w, h, _ = blobs[0]
                bx0, by0 = max(0, x - PAD_L), max(0, yy - PAD_U)
                bx1, by1 = min(1920, x + w + PAD_R), min(1080, yy + h + PAD_D)
                ocr_n += 1
                res, _ = ocr(np.ascontiguousarray(img[by0:by1, bx0:bx1]))
                texts = [t for _, t, _ in (res or [])]
                ok = verdict(texts)
                if VERBOSE:
                    mark = "★真" if ok else " 否"
                    if ok and d != POS_DIR:
                        mark = "⚠️假阳"
                    print(f"       {mark} {d[:10]:<12}/{f[:32]:<32} y={yy:>3} blobs={len(blobs)} {texts}")
                if ok:
                    y += 1
                    if d == POS_DIR:
                        tp += 1
                    elif d == WATCH_DIR:
                        watch += 1
                    else:
                        fp += 1
            per[d] = [len(fs), o, y]
        ms = (time.perf_counter() - t0) * 1000
        rows.append(dict(wy1=wy1, excl_y=excl_y, per=per, open=open_n, ocr=ocr_n,
                         tp=tp, fp=fp, watch=watch, ms=round(ms, 1)))
        pos = per[POS_DIR]
        print(f"\n  ▶ ROI 下界 {wy1:>4} / 排除带 {excl_y:>4} ｜ 闸开 {open_n:>3}/{n_tot}"
              f" ｜ OCR {ocr_n:>3} 次 ｜ 真阳 {tp}/{pos[0]}"
              f" ｜ 干净负样本假阳 {fp} ｜ 观察目录假阳 {watch} ｜ {ms/1000:.1f}s")
        for d, v in per.items():
            if v[1]:
                print(f"       {d[:22]:<24} 总{v[0]:>3} 闸开{v[1]:>3} 判真{v[2]:>3}")

    json.dump(rows, open(os.path.join(OUT, "scan_world_roi.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_world_roi.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
