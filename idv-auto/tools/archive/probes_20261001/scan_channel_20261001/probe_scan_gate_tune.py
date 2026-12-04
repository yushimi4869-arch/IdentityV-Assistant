# -*- coding: utf-8 -*-
"""Q 扫描闸门的**排除带调参**：`EXCL_Y` / `EXCL_X` 该取多少？

背景：`probe_scan_pipeline.py` 用 `EXCL_Y=845`（排除底部"总价值"条带）、
`EXCL_X=1300`（排除右上"拾取列表"表头）压假阳。但主人样本
`多次试验总结出的固定刷新点/固定刷木箱点1.png` **确实带扫描提示**
（「有些陈旧的木箱」+ 1000 标记），标签落在 y≈912 的**底部分区**，
被 `EXCL_Y=845` 误杀 ⇒ 这是**漏检**，不是假阳。

本脚本把两个排除带做成网格，在**全部 6 个样本目录**上重跑
"闸 → 局部 OCR → 词表判定"，并**把所有闸开帧的裁剪图 dump 出来**
供肉眼复核（口径之争靠图说话）。每组给出：

  * 闸开帧数 / OCR 次数 / 总耗时
  * 「扫描（Q键）样本」判真数（真阳期望 10~11）
  * **干净负样本**目录上的判真数（假阳，期望 0）
    ＝ `负重状态和箱子样本` + `9月28日晚上9点44样本集` + `按下L揭示真相后的样本画面`

⚠️ 只做**离线**统计，不改生产参数；结论写进文档由主人/真机定夺。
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
DUMP = os.path.join(OUT, "gate_tune_crops")

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36

POS_DIR = "扫描（Q键）样本"
NEG_DIRS = ("负重状态和箱子样本", "9月28日晚上9点44样本集", "按下L揭示真相后的样本画面")

ITEM_WORDS = ("木箱", "瓷瓶", "柜子", "箱子", "宝箱", "容器", "梳妆", "汤勺", "花灯",
              "灯具", "酒桶", "饮料桶", "秘言", "钟", "书", "椅子", "画", "银器",
              "餐具", "烛台", "摆件", "古玩", "藏品", "坛", "瓶")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量")

PAD_L, PAD_U, PAD_R, PAD_D = 30, 10, 14, 10

GRID = [(845, 1300), (845, 1920), (900, 1300), (900, 1920),
        (960, 1920), (1080, 1920)]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(p)


def gate(img, excl_y, excl_x):
    x0, y0, x1, y1 = WORLD
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        X, Y = x + x0, y + y0
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H):
            continue
        if a / float(w * h) < MIN_FILL or w < MIN_W:
            continue
        if Y >= excl_y or X >= excl_x:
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
    os.makedirs(DUMP, exist_ok=True)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    frames = {}
    for d in dirs:
        files = sorted(f for f in os.listdir(os.path.join(ROOT, d))
                       if f.lower().endswith((".png", ".jpg")))
        frames[d] = [(f, imread_u(os.path.join(ROOT, d, f))) for f in files]
    n_tot = sum(len(v) for v in frames.values())
    print(f"共 {n_tot} 帧 / {len(frames)} 个目录")
    print(f"正样本目录 = {POS_DIR}（{len(frames[POS_DIR])} 张，其中『未扫描状态』应闸关）")
    print(f"干净负样本 = {' + '.join(NEG_DIRS)}"
          f"（{sum(len(frames[d]) for d in NEG_DIRS)} 张，假阳期望 0）\n")

    rows = []
    for excl_y, excl_x in GRID:
        t0 = time.perf_counter()
        per, tot_open, tot_ocr, fp, tp = {}, 0, 0, 0, 0
        detail = []
        for d, fs in frames.items():
            o = y = 0
            for f, img in fs:
                blobs = gate(img, excl_y, excl_x)
                if not blobs:
                    continue
                o += 1
                tot_open += 1
                x, yy, w, h, _ = blobs[0]
                bx0, by0 = max(0, x - PAD_L), max(0, yy - PAD_U)
                bx1, by1 = min(1920, x + w + PAD_R), min(1080, yy + h + PAD_D)
                tot_ocr += 1
                crop = np.ascontiguousarray(img[by0:by1, bx0:bx1])
                res, _ = ocr(crop)
                texts = [t for _, t, _ in (res or [])]
                ok = verdict(texts)
                if ok:
                    y += 1
                    if d == POS_DIR:
                        tp += 1
                    else:
                        fp += 1
                detail.append(dict(dir=d, file=f, blob=[x, yy, w, h],
                                   crop=[bx0, by0, bx1, by1], texts=texts, ok=ok))
                tag = "真" if ok else "否"
                if ok and d != POS_DIR:
                    tag = "⚠️假阳"
                print(f"      {tag} {d[:10]}/{f[:34]:<34} y={yy:>3} {texts}")
                if (excl_y, excl_x) == GRID[-1]:
                    imwrite_u(os.path.join(DUMP, f"{d[:6]}_{f[:-4][:28]}.png"), crop)
            per[d] = [len(fs), o, y]
        ms = (time.perf_counter() - t0) * 1000
        rows.append(dict(excl_y=excl_y, excl_x=excl_x, per=per, open=tot_open,
                         ocr=tot_ocr, tp=tp, fp=fp, ms=round(ms, 1)))
        pos = per[POS_DIR]
        print(f"\n  ▶ EXCL_Y={excl_y:>4} EXCL_X={excl_x:>4} ｜ 闸开 {tot_open:>3}/{n_tot}"
              f" ｜ OCR {tot_ocr:>3} 次 ｜ 真阳 {tp}/{pos[0]}"
              f" ｜ 干净负样本假阳 {fp} ｜ {ms/1000:.1f}s\n")

    json.dump(rows, open(os.path.join(OUT, "scan_gate_tune.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_gate_tune.json')}")
    print(f"→ {DUMP}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
