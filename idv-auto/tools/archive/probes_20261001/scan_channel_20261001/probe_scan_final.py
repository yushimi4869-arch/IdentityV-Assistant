# -*- coding: utf-8 -*-
"""Q 扫描通道**定稿口径**：先按"画面里到底有没有扫描提示标签"重划真阳集合。

上一轮口径错了两处，本脚本纠正：

  1. ★ **`多次试验总结出的固定刷新点` 目录里也有带扫描提示的帧**
     （`固定刷木箱点1/点2.png`、`固定刷木箱&瓷瓶点2.png`），
     它们不是"假阳"，是**真阳**。上一版把它们算进负样本 ⇒ 结论反了。
  2. ★ **`EXCL_Y` 不是主因，`WORLD` 下界才是**。主人样本 `固定刷木箱点1.png`
     的提示标签落在 **y≈874 / y≈912**，被 `WORLD=(...,880)` **结构性截掉**，
     不是在排除带里被滤掉。所以 `probe_scan_gate_tune.py` 那组网格全都没碰到它。

本脚本对**每一张**图打印"闸开 / 文本 / 判定"，用肉眼可核的方式定稿，
并给出三档 padding 的联合结果（读全 vs 读快）。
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

# ── 闸门参数（定稿候选）──────────────────────────────────────────────
WX0, WY0, WX1, WY1 = 300, 150, 1700, 1080     # ← 下界放到屏幕底（底部 HUD 不产生命中）
EXCL_X = 1300                                  # 右上「拾取列表」表头
H_LO, H_HI, S_MIN, V_MIN = 92, 148, 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.45, 36

# ── 词表（拟落地）────────────────────────────────────────────────────
ITEM_WORDS = ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱", "容器",
              "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "椅子",
              "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")

PADS = [(30, 10, 14, 10), (90, 30, 30, 20), (160, 48, 48, 40)]

# ── 真阳集合（肉眼核过"画面里确实有扫描提示标签"）────────────────────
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
# 「未扫描状态.png」＝ 确实没扫到东西，闸必须关 ⇒ 不在真阳集合里


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def gate(img, excl_y):
    sub = img[WY0:WY1, WX0:WX1]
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
    frames = []
    for d in dirs:
        for f in sorted(x for x in os.listdir(os.path.join(ROOT, d))
                        if x.lower().endswith((".png", ".jpg"))):
            frames.append((d, f, imread_u(os.path.join(ROOT, d, f))))
    n_tot = len(frames)
    print(f"共 {n_tot} 帧 / {len(dirs)} 目录；真阳集合 {len(TRUE_POS)} 张\n")

    # ── 只用最大 blob、三档 padding，逐帧打表 ──────────────────────
    rows, gate_ms = [], []
    for d, f, img in frames:
        t0 = time.perf_counter()
        blobs = gate(img, WY1)
        gms = (time.perf_counter() - t0) * 1000
        gate_ms.append(gms)
        rec = dict(dir=d, file=f, is_pos=(d, f) in TRUE_POS,
                   gate_open=bool(blobs), n_blobs=len(blobs), gate_ms=round(gms, 2),
                   blob=list(blobs[0][:4]) if blobs else None)
        for i, (pl, pu, pr, pd) in enumerate(PADS):
            if not blobs:
                rec[f"p{i}"] = dict(texts=[], ok=False, ms=0.0, crop=None)
                continue
            x, y, w, h, _ = blobs[0]
            bx0, by0 = max(0, x - pl), max(0, y - pu)
            bx1, by1 = min(1920, x + w + pr), min(1080, y + h + pd)
            t1 = time.perf_counter()
            res, _ = ocr(np.ascontiguousarray(img[by0:by1, bx0:bx1]))
            oms = (time.perf_counter() - t1) * 1000
            texts = [t for _, t, _ in (res or [])]
            rec[f"p{i}"] = dict(texts=texts, ok=verdict(texts), ms=round(oms, 1),
                                crop=[bx0, by0, bx1, by1])
        rows.append(rec)

    for i, (pl, pu, pr, pd) in enumerate(PADS):
        tp = [r for r in rows if r["is_pos"] and r[f"p{i}"]["ok"]]
        fn = [r for r in rows if r["is_pos"] and not r[f"p{i}"]["ok"]]
        fp = [r for r in rows if (not r["is_pos"]) and r[f"p{i}"]["ok"]]
        ms = [r[f"p{i}"]["ms"] for r in rows if r[f"p{i}"]["ms"]]
        print(f"===== pad L{pl}/U{pu}/R{pr}/D{pd}：真阳 {len(tp)}/{len(tp)+len(fn)}"
              f" ｜ 假阳 {len(fp)} ｜ OCR {len(ms)} 次，中位 {np.median(ms):.1f}ms"
              f"，最大 {max(ms):.1f}ms")
        for r in tp:
            print(f"     ✔ {r['dir'][:10]:<12}/{r['file'][:30]:<30} blob={r['blob']}"
                  f" {r[f'p{i}']['texts']}")
        for r in fn:
            print(f"     ✗漏 {r['dir'][:10]:<12}/{r['file'][:30]:<30}"
                  f" 闸{'开' if r['gate_open'] else '关'} {r[f'p{i}']['texts']}")
        for r in fp:
            print(f"     ⚠假阳 {r['dir'][:10]:<12}/{r['file'][:30]:<30} {r[f'p{i}']['texts']}")
        print()

    n_open = sum(1 for r in rows if r["gate_open"])
    print(f"闸：{n_open}/{n_tot} 帧打开 ｜ 中位 {np.median(gate_ms):.2f}ms"
          f" ｜ 最大 {max(gate_ms):.2f}ms")
    print("※ 真阳集合里闸关的帧 = 结构性漏检，必须在文档里点名")
    for r in rows:
        if r["is_pos"] and not r["gate_open"]:
            print(f"     ⚠ 真阳但闸关：{r['dir']}/{r['file']}")

    json.dump([{k: v for k, v in r.items()} for r in rows],
              open(os.path.join(OUT, "scan_final.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_final.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
