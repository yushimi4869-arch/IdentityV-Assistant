# -*- coding: utf-8 -*-
"""Q 扫描通道的**最终判据**与全目录假阳率实测。

三级流水线（成本从低到高，前级负责挡掉绝大多数帧）：
  ① **青蓝闸**（~9ms，O(像素)）：世界区 (300,150)-(1700,880) 内出现
     H∈[92,148] / S≥25 / V≥180 的青蓝连通域，形态学横向 close 后
     h∈[16,46] / w≥36 / fill≥0.45。
     ⚠️ 这一条**只挡不判**：非扫描场景里的青蓝数字（「合计章0/」「8000」）
     也能过闸 ⇒ 必须靠第 ③ 步的词表收口。
  ② **局部 OCR**（~48ms 中位）：闸开时，取面积最大那块向左右外扩，
     跑 `OCR_PANEL`。
  ③ **词表判定**：OCR 文本命中「物件名」词表才算"扫到了东西"。

本脚本在**全部 6 个样本目录**上跑完整流水线，给出每级的命中率与总成本。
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

WORLD = (300, 150, 1700, 880)
H_LO, H_HI = 92, 148
S_MIN, V_MIN = 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36
EXCL_X, EXCL_Y = 1300, 845

# 物件名词表（Q 扫描提示的**物件**，不是「已提交/合计」这类数字文本）
ITEM_WORDS = ("木箱", "瓷瓶", "柜子", "箱子", "宝箱", "容器", "梳妆", "汤勺", "花灯",
              "灯具", "酒桶", "饮料桶", "秘言", "钟", "书", "椅子", "画", "银器",
              "餐具", "烛台", "摆件", "古玩", "藏品", "坛", "瓶")
# 明确**不是**物件的 UI 词（命中即否决）
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量")


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def gate(img):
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
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H) or a / float(w * h) < MIN_FILL:
            continue
        if w < MIN_W or X >= EXCL_X or Y >= EXCL_Y:
            continue
        out.append((int(X), int(Y), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def verdict(texts):
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False, "命中否决词"
    hit = [k for k in ITEM_WORDS if k in blob]
    return bool(hit), ("命中词表 " + "/".join(hit) if hit else "词表未命中")


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    ocr = hud.get_ocr(hud.OCR_PANEL)
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    report, tot_gate_ms, tot_ocr_ms, n_ocr = {}, 0.0, 0.0, 0

    for d in dirs:
        files = sorted(f for f in os.listdir(os.path.join(ROOT, d))
                       if f.lower().endswith((".png", ".jpg")))
        if not files:
            continue
        rows, g_open, v_yes = [], 0, 0
        print(f"\n===== {d}  ({len(files)} 帧)")
        for f in files:
            try:
                img = imread_u(os.path.join(ROOT, d, f))
            except Exception as e:                       # noqa: BLE001
                print(f"  跳过 {f}: {e}")
                continue
            t0 = time.perf_counter()
            blobs = gate(img)
            t_gate = (time.perf_counter() - t0) * 1000
            tot_gate_ms += t_gate
            texts, t_o = [], 0.0
            ok, why = False, "闸关"
            if blobs:
                g_open += 1
                x, y, w, h, _ = blobs[0]
                bx0, by0 = max(0, x - 30), max(0, y - 10)
                bx1, by1 = min(1920, x + w + 14), min(1080, y + h + 10)
                crop = np.ascontiguousarray(img[by0:by1, bx0:bx1])
                t1 = time.perf_counter()
                res, _ = ocr(crop)
                t_o = (time.perf_counter() - t1) * 1000
                tot_ocr_ms += t_o
                n_ocr += 1
                texts = [t for _, t, _ in (res or [])]
                ok, why = verdict(texts)
                if ok:
                    v_yes += 1
            rows.append(dict(file=f, gate_open=bool(blobs), n_blobs=len(blobs),
                             gate_ms=round(t_gate, 1), ocr_ms=round(t_o, 1),
                             texts=texts, hit=ok, why=why))
            tag = "★命中" if ok else ("闸开" if blobs else "闸关")
            if blobs:
                print(f"  {tag} {f[:44]:<44} gate={t_gate:>4.0f} ocr={t_o:>5.0f} "
                      f"{why:<18}{texts}")
        report[d] = dict(total=len(rows), gate_open=g_open, verdict_yes=v_yes, rows=rows)
        print(f"  → 总 {len(rows)} ｜ 闸开 {g_open} ｜ 词表判定为真 {v_yes}")

    print("\n\n================ 汇总 ================")
    print(f"{'目录':<26}{'帧数':>6}{'闸开':>6}{'词表命中':>9}")
    for d, r in report.items():
        print(f"{d[:24]:<26}{r['total']:>6}{r['gate_open']:>6}{r['verdict_yes']:>9}")
    n_tot = sum(r["total"] for r in report.values())
    print(f"\n闸总成本 {tot_gate_ms:.0f}ms / {n_tot} 帧 = {tot_gate_ms/max(1,n_tot):.1f}ms/帧")
    if n_ocr:
        print(f"局部 OCR {tot_ocr_ms:.0f}ms / {n_ocr} 次 = {tot_ocr_ms/n_ocr:.1f}ms/次"
              f"（只占总帧数 {n_ocr/max(1,n_tot)*100:.1f}%）")
    print(f"全屏 OCR 对照 ≈ 1000ms/帧 ⇒ 本通道 **快 {1000/(tot_gate_ms/max(1,n_tot)):.0f} 倍**（闸档）")

    json.dump(report, open(os.path.join(OUT, "scan_pipeline.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_pipeline.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
