# -*- coding: utf-8 -*-
"""定稿实验：**闸门参数 × 词表** 的端到端结果（最后一轮）。

前两轮的教训：
  * `probe_scan_gate_tune.py` 只扫 `EXCL_Y`，而真凶是 `WORLD` 下界 —— **网格开错了维度**。
  * `probe_scan_gate_sweep.py` 打印的"假阳"是**闸开**帧数，不是**最终判真**——
    闸的作用只是挡帧，收口在 OCR 词表。**别拿闸开数当结论。**

本脚本把「闸开 → 局部 OCR → 词表」跑完整，只比**最终判真**：
  真阳集合 = 15 张（肉眼核过有扫描提示标签），其中 `固定刷木箱点1.png` 是
  唯一被现役 `MIN_FILL=0.45` 滤掉的帧（标签压在体力条上，fill 掉到 0.41）。
  干净负样本 = 其余 81 张，最终判真期望 **0**。

输出：每档的（真阳完整率 / 最终假阳 / 闸开数 / OCR 中位耗时）。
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
MIN_AREA, MIN_H, MAX_H, MIN_W = 500, 16, 46, 36

ITEM_WORDS = ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱", "容器",
              "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "椅子",
              "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")

PADS = [(30, 10, 14, 10), (60, 25, 30, 20)]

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


def gate(img, ke, min_fill):
    sub = img[WY0:WY1, WX0:WX1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones(ke, np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H):
            continue
        if a / float(w * h) < min_fill or w < MIN_W:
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


def main() -> int:
    ocr = hud.get_ocr(hud.OCR_PANEL)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    frames = []
    for d in dirs:
        for f in sorted(x for x in os.listdir(os.path.join(ROOT, d))
                        if x.lower().endswith((".png", ".jpg"))):
            frames.append((d, f, imread_u(os.path.join(ROOT, d, f))))
    n = len(frames)
    print(f"{n} 帧；真阳 {len(TRUE_POS)}，负样本 {n - len(TRUE_POS)}\n")

    report = []
    for ke, fill in [((5, 21), 0.45), ((5, 21), 0.40), ((5, 21), 0.35),
                     ((9, 41), 0.45), ((9, 41), 0.35)]:
        for pl, pu, pr, pd in PADS:
            tp = fn = fp = 0
            open_n = 0
            ocr_ms, misses, fps_ = [], [], []
            for d, f, img in frames:
                b = gate(img, ke, fill)
                texts, oms = [], 0.0
                if b:
                    open_n += 1
                    x, y, w, h, _ = b[0]
                    bx0, by0 = max(0, x - pl), max(0, y - pu)
                    bx1, by1 = min(1920, x + w + pr), min(1080, y + h + pd)
                    t1 = time.perf_counter()
                    res, _ = ocr(np.ascontiguousarray(img[by0:by1, bx0:bx1]))
                    oms = (time.perf_counter() - t1) * 1000
                    ocr_ms.append(oms)
                    texts = [t for _, t, _ in (res or [])]
                ok = verdict(texts)
                if (d, f) in TRUE_POS:
                    if ok:
                        tp += 1
                    else:
                        fn += 1
                        misses.append((d, f, texts, b[:1]))
                elif ok:
                    fp += 1
                    fps_.append((d, f, texts))
            rec = dict(ke=list(ke), fill=fill, pad=[pl, pu, pr, pd], tp=tp, fn=fn,
                       fp=fp, open=open_n, ocr_n=len(ocr_ms),
                       ocr_med=round(float(np.median(ocr_ms)), 1) if ocr_ms else 0.0)
            report.append(rec)
            print(f"close{ke} fill≥{fill} pad{pl}/{pu}：真阳 {tp}/{tp+fn}"
                  f" ｜ 最终假阳 {fp} ｜ 闸开 {open_n}/{n} ｜ OCR {len(ocr_ms)} 次"
                  f" 中位 {rec['ocr_med']}ms")
            for d, f, t, bb in misses:
                print(f"     ✗漏 {d[:12]:<14}/{f[:32]:<32} 闸{'开' if bb else '关'}"
                      f" {t}")
            for d, f, t in fps_:
                print(f"     ⚠假阳 {d[:12]:<14}/{f[:32]:<32} {t}")
            print()

    json.dump(report, open(os.path.join(OUT, "scan_end2end.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_end2end.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
