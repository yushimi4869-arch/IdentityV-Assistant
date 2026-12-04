# -*- coding: utf-8 -*-
"""闸门"取最大 blob"是个**策略缺陷**：一帧里可能有 2 类青蓝块。

实测（`logs/scan/gate_tune_crops/扫描（Q键）_MuMu-20261001-192354-666.png`）：
`扫描（Q键）样本/MuMu-20261001-192354-666.png` 过闸的最大块是**白色宝箱图标**
（40x28, area 1001，无任何文字）⇒ 对它 OCR 得到空串 ⇒ **漏检**。
而该帧的「小瓷瓶」文字标签是**另一块**（`probe_scan_pad_tune.py` 里 pad≥160 才覆盖到）。

本脚本对比三种收口策略，只跑**已闸开**的帧（省时）：
  A. 只 OCR 最大块（现役）
  B. 对前 K 个块依次 OCR，任一命中即真（K=3）
  C. B + 2× 双三次放大（救"标签被体力条切割"的帧）

并对**全部 96 帧**跑最终判定，给出真阳 / 最终假阳。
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

WX0, WY0, WX1, WY1 = 300, 150, 1700, 1080
EXCL_X = 1300
H_LO, H_HI, S_MIN, V_MIN = 92, 148, 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
PAD_L, PAD_U, PAD_R, PAD_D = 30, 10, 14, 10

ITEM_WORDS = ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱", "容器",
              "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "椅子",
              "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")

TRUE_POS = {
    ("扫描（Q键）样本", "MuMu-20261001-192333-224.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192338-925.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192354-666.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192416-456.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192447-863.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192452-663.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192519-470.png"),
    ("扫描（Q键）样本", "MuMu-20261001-192601-678.png"),
    ("扫描（Q键）样本", "MuMu-20261001-194703-474.png"),
    ("扫描（Q键）样本", "扫描完成小木箱轮廓.png"),
    ("扫描（Q键）样本", "扫描技能按下的一瞬间.png"),
    ("多次试验总结出的固定刷新点", "固定刷木箱点1.png"),
    ("多次试验总结出的固定刷新点", "固定刷木箱点2.png"),
    ("多次试验总结出的固定刷新点", "固定刷木箱&瓷瓶点1.png"),
    ("多次试验总结出的固定刷新点", "固定刷木箱&瓷瓶点2.png"),
}


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def gate(img):
    sub = img[WY0:WY1, WX0:WX1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H):
            continue
        if a / float(w * h) < MIN_FILL or w < MIN_W:
            continue
        if x + WX0 >= EXCL_X:
            continue
        out.append((int(x + WX0), int(y + WY0), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def verdict(texts):
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False
    return any(k in blob for k in ITEM_WORDS)


def crop_of(img, b):
    x, y, w, h, _ = b
    bx0, by0 = max(0, x - PAD_L), max(0, y - PAD_U)
    bx1, by1 = min(1920, x + w + PAD_R), min(1080, y + h + PAD_D)
    return np.ascontiguousarray(img[by0:by1, bx0:bx1])


def main() -> int:
    ocr = hud.get_ocr(hud.OCR_PANEL)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    frames = []
    for d in dirs:
        for f in sorted(x for x in os.listdir(os.path.join(ROOT, d))
                        if x.lower().endswith((".png", ".jpg"))):
            frames.append((d, f, imread_u(os.path.join(ROOT, d, f))))
    print(f"{len(frames)} 帧；真阳 {len(TRUE_POS)}\n")

    strategies = [("A_最大块", 1, 1), ("B_前3块", 3, 1),
                  ("C_前3块x2放大", 3, 2), ("D_前5块x2放大", 5, 2)]
    report, traces = [], {}
    for tag, k_blobs, scale in strategies:
        tp = fn = fp = 0
        open_n = ocr_n = 0
        ms = []
        misses, fps_ = [], []
        for d, f, img in frames:
            blobs = gate(img)
            texts_all, used = [], 0
            hit = False
            if blobs:
                open_n += 1
                for b in blobs[:k_blobs]:
                    c = crop_of(img, b)
                    if scale != 1:
                        c = cv2.resize(c, None, fx=scale, fy=scale,
                                       interpolation=cv2.INTER_CUBIC)
                    t1 = time.perf_counter()
                    res, _ = ocr(c)
                    ms.append((time.perf_counter() - t1) * 1000)
                    ocr_n += 1
                    t = [x for _, x, _ in (res or [])]
                    used += 1
                    texts_all += t
                    if verdict(t):
                        hit = True
                        break
                    if len(t) and any(w in " ".join(t) for w in NEG_WORDS):
                        break                       # 已拿到否决词，不必再读
            if (d, f) in TRUE_POS:
                if hit:
                    tp += 1
                else:
                    fn += 1
                    misses.append((d, f, texts_all, bool(blobs), used))
            elif hit:
                fp += 1
                fps_.append((d, f, texts_all))
            traces.setdefault(tag, []).append(dict(dir=d, file=f, open=bool(blobs),
                                                   texts=texts_all, hit=hit))
        rec = dict(strategy=tag, k_blobs=k_blobs, scale=scale, tp=tp, fn=fn, fp=fp,
                   open=open_n, ocr_n=ocr_n,
                   ocr_med=round(float(np.median(ms)), 1) if ms else 0.0,
                   ocr_max=round(float(max(ms)), 1) if ms else 0.0)
        report.append(rec)
        print(f"== {tag}：真阳 {tp}/{tp+fn} ｜ 最终假阳 {fp} ｜ 闸开 {open_n}/{len(frames)}"
              f" ｜ OCR {ocr_n} 次 中位 {rec['ocr_med']}ms 最大 {rec['ocr_max']}ms")
        for d, f, t, o, u in misses:
            print(f"     ✗漏 {d[:12]:<14}/{f[:32]:<32} 闸{'开' if o else '关'}"
                  f" 读了{u}块 {t}")
        for d, f, t in fps_:
            print(f"     ⚠假阳 {d[:12]:<14}/{f[:32]:<32} {t}")
        print()

    json.dump(dict(report=report, traces=traces),
              open(os.path.join(OUT, "scan_strategy.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_strategy.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
