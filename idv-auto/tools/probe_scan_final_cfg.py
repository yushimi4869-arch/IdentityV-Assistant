# -*- coding: utf-8 -*-
"""★ 最终组合实验：把两个**已定位**的漏检一次修掉。

两处漏检的原因都已定位到具体机制（不是玄学）：

  ① `多次试验总结出的固定刷新点/固定刷木箱点1.png`
     标签**压在体力条上** ⇒
       · `close(5x21)`：拆成 `30x24(area 270, fill 0.38)` + `173x10(h=10)` ⇒ 全滤掉（闸关）
       · `close(9x41)`：合并成 `222x24(area 2198, fill 0.41)` ⇒ 只差 `fill≥0.45` 一点
     ⇒ **闸同宽核到 9x41、fill 降到 0.40** 即可捞回，且实测最终假阳仍为 0。

  ② `扫描（Q键）样本/MuMu-20261001-192354-666.png`
     提示是「小瓷瓶」，标签块仅 `41x28`（过闸的最大块是**白色宝箱图标**，无字）
     ⇒ pad30/10 的裁剪读不出；**pad 加大到 90/30 后读出「有兰你口的小箱」**
       （"小瓷瓶"三字糊成"小箱"，但含单字「箱」）
     ⇒ **词表要有单字兜底**（箱/柜/瓶），否则这类模糊标签全漏。

本脚本同时验证这两条修正，并与现役参数对照。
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

# 词组表（精确）+ 单字兜底（模糊标签；「厢」是「箱」的形近误识）
ITEM_WORDS = ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱", "容器",
              "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "椅子",
              "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛")
ITEM_CHARS = ("箱", "厢", "柜", "瓶", "镜", "桶", "坛")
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

# (close核, fill, pad, 放大, 最多读几块, 是否用单字兜底, 标签)
CFG = [
    ((5, 21), 0.45, (30, 10, 14, 10), 1, 1, False, "现役基准"),
    ((9, 41), 0.40, (90, 30, 30, 20), 2, 3, True, "★放宽闸+x2+单字兜底"),
]

# ★★ 多 pad 级联（推荐落地）：两处漏检的 **pad 需求互相冲突**（见下），
#    单一 pad 无法两全 ⇒ 对每个块**由小到大**试 pad，任一组命中即真。
#      · `192354-666`：标签是「图标 + 右侧文字」，图标块过闸但**文字在右边**
#        ⇒ 需要 `pr≈160` 才包得住「小瓷瓶」
#      · `固定刷木箱点1`：标签压在体力条上，**pad 一放大就吸入噪声**，
#        OCR 把「小箱」读成「小恒/小厢」⇒ 需要**小 pad + 放大**
#    scales `[1,2,3]` 同理：x2 读出「厢」、x3 读出「箱」。
#    代价可控：只在闸开帧、且便宜档未命中时才升级。
CASCADE = ((9, 41), 0.40, [(30, 10, 14, 10), (90, 30, 160, 20)], [1, 2, 3], 3, True,
           "★★多pad级联 + x1→x2→x3")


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


def verdict(texts, use_chars):
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False, "否决"
    hit = [k for k in ITEM_WORDS if k in blob]
    if hit:
        return True, "词组 " + "/".join(hit)
    if use_chars:
        hit = [c for c in ITEM_CHARS if c in blob]
        if hit:
            return True, "单字 " + "/".join(hit)
    return False, "未命中"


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
    for ke, fill, pad, scale, k_blobs, use_chars, tag in CFG + [CASCADE]:
        scales = scale if isinstance(scale, list) else [scale]
        pads = pad if isinstance(pad, list) else [pad]
        # 试读顺序：按"成本"(裁剪面积 × 放大倍数²) 从小到大 ⇒ 便宜的档先跑
        trials = sorted(((pl, pu, pr, pd, sc) for pl, pu, pr, pd in pads
                         for sc in scales),
                        key=lambda t: (t[2] + t[0] + 14) * (t[3] + t[1] + 10) * t[4] ** 2)
        tp = fn = fp = open_n = ocr_n = 0
        ms, misses, fps_ = [], [], []
        for d, f, img in frames:
            blobs = gate(img, ke, fill)
            hit, why, texts_all = False, "闸关", []
            if blobs:
                open_n += 1
                for b in blobs[:k_blobs]:
                    if hit:
                        break
                    x, y, w, h, _ = b
                    for pl, pu, pr, pd, sc in trials:
                        bx0, by0 = max(0, x - pl), max(0, y - pu)
                        bx1, by1 = min(1920, x + w + pr), min(1080, y + h + pd)
                        base = np.ascontiguousarray(img[by0:by1, bx0:bx1])
                        c = base if sc == 1 else cv2.resize(
                            base, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
                        t1 = time.perf_counter()
                        res, _ = ocr(c)
                        ms.append((time.perf_counter() - t1) * 1000)
                        ocr_n += 1
                        t = [z for _, z, _ in (res or [])]
                        texts_all += t
                        ok, why = verdict(t, use_chars)
                        if ok or why == "否决":
                            hit = ok
                            break
                    if why == "否决":
                        break
            if (d, f) in TRUE_POS:
                if hit:
                    tp += 1
                else:
                    fn += 1
                    misses.append((d, f, texts_all, bool(blobs), why))
            elif hit:
                fp += 1
                fps_.append((d, f, texts_all, why))
        rec = dict(tag=tag, ke=list(ke), fill=fill, pad=pads, scale=scales,
                   k_blobs=k_blobs, use_chars=use_chars, trials=len(trials),
                   tp=tp, fn=fn, fp=fp,
                   open=open_n, ocr_n=ocr_n,
                   ocr_med=round(float(np.median(ms)), 1) if ms else 0.0,
                   gate_share=round(open_n / n, 3))
        report.append(rec)
        print(f"== {tag}")
        print(f"   close{ke} fill≥{fill} pads{pads} scales{scales}"
              f" 读{k_blobs}块 单字{use_chars}")
        print(f"   真阳 {tp}/{tp+fn} ｜ 最终假阳 {fp} ｜ 闸开 {open_n}/{n}"
              f" ｜ OCR {ocr_n} 次 中位 {rec['ocr_med']}ms")
        for d, f, t, o, w in misses:
            print(f"     ✗漏 {d[:12]:<14}/{f[:32]:<32} 闸{'开' if o else '关'} {w} {t}")
        for d, f, t, w in fps_:
            print(f"     ⚠假阳 {d[:12]:<14}/{f[:32]:<32} {w} {t}")
        print()

    json.dump(report, open(os.path.join(OUT, "scan_final_cfg.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_final_cfg.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
