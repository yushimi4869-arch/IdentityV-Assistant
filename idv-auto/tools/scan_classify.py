# -*- coding: utf-8 -*-
"""**扫描结果分类器**：用 OCR 标签定位，再采「文字色 + 描边色」→ 判物件类别。

════════════════════════════════════════════════════════════════════
用户给的 ground truth（2026-10-01 22:4x，已确认）
════════════════════════════════════════════════════════════════════
  描边色 → 类别：
      · **金色** = 箱子 / 能敲出物品的瓷瓶   ← 走过去开/敲（有收益）
      · **白蓝** = 散落在地上的物品         ← 走过去捡
      · **红色** = 怪物                     ← 战斗（配合雷达定位法）
  文字色：
      · **紫色** = **大箱子**（= 上锁的古董柜子这类大柜子，**用户已确认**）
      · **白蓝** = 其余物品

════════════════════════════════════════════════════════════════════
为什么不能用"在世界区撒 HSV 阈值"（我在 `scan_outline_color.py` 上踩过）
════════════════════════════════════════════════════════════════════
撒阈值的结果是**抓到背景**：木质家具落在金色域、发光墙饰/UI 落在白蓝色域，
每张图四类都非零 ⇒ 完全分不开。
**教训（与本项目"容器白名单"同类）：没有定位就撒阈值 = 捡垃圾。**

⇒ 本脚本的做法：**先 OCR 拿到标签框**（已被本项目大量使用，比手写阈值可靠），
  再**只在标签正下方的一段区域**内找发光描边（标签有竖直连接线指向物件本体）。

用法：
    python tools/scan_classify.py                 # 在已知类别帧上验证
    python tools/scan_classify.py --save          # 存采样区域可视化供复核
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
OUT = os.path.join(HOME, "logs", "scan", "classify")

WORLD = (300, 150, 1700, 820)          # 标签都在这里
SRCH_DOWN = (60, 260)                  # 标签框下沿之下多少像素内找描边
SRCH_SIDE = 90                         # 左右各外扩多少像素

# ── 颜色锚（OpenCV HSV，H 0~179）────────────────────────────────────
#   文字：紫 vs 白蓝。实测中位「柜子」H=135/S=65/V=248｜「木箱」H=104/S=86/V=222
TEXT_PURPLE = dict(h=(125, 155), s=(35, 130), v=(200, 255))
TEXT_BLUE = dict(h=(98, 118), s=(55, 130), v=(190, 255))
#   描边：金 / 白蓝 / 红（发光 = 高 V）
OUT_GOLD = dict(h=(14, 40), s=(120, 255), v=(185, 255))
OUT_BLUE = dict(h=(95, 160), s=(0, 120), v=(195, 255))
OUT_RED = dict(h=(0, 9), s=(130, 255), v=(150, 255))


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, i):
    ok, b = cv2.imencode(".png", i)
    if ok:
        b.tofile(p)


def mask_of(hsv, spec):
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lo, hi = spec["h"]
    hm = ((H >= lo) & (H <= hi)) if lo <= hi else ((H >= lo) | (H <= hi))
    return hm & (S >= spec["s"][0]) & (S <= spec["s"][1]) \
        & (V >= spec["v"][0]) & (V <= spec["v"][1])


def classify_text(crop_hsv):
    """文字色：紫 vs 白蓝。只看亮像素（文字本体）。"""
    V = crop_hsv[..., 2]
    lit = V >= max(150, int(np.percentile(V, 80)))
    if lit.sum() < 6:
        return None, 0.0
    n = int(lit.sum())
    pur = float(mask_of(crop_hsv, TEXT_PURPLE)[lit].sum()) / n
    blu = float(mask_of(crop_hsv, TEXT_BLUE)[lit].sum()) / n
    if pur > 0.5:
        return "purple", pur
    if blu > 0.5:
        return "blue", blu
    return None, max(pur, blu)


def classify_outline(region_bgr):
    """描边色：金 / 白蓝 / 红。找发光像素并归主色。"""
    hsv = cv2.cvtColor(region_bgr, cv2.COLOR_BGR2HSV)
    V = hsv[..., 2]
    # 发光描边 = 区域内最亮的那一撮
    lit = V >= max(170, int(np.percentile(V, 97)))
    n = int(lit.sum())
    if n < 12:
        return None, 0.0, n
    scores = {
        "gold": float(mask_of(hsv, OUT_GOLD)[lit].sum()) / n,
        "blue": float(mask_of(hsv, OUT_BLUE)[lit].sum()) / n,
        "red": float(mask_of(hsv, OUT_RED)[lit].sum()) / n,
    }
    best = max(scores, key=lambda k: scores[k])
    if scores[best] < 0.35:
        return None, scores[best], n
    return best, scores[best], n


def main():
    ap = argparse.ArgumentParser(description="扫描结果分类器（文字色 + 描边色）")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--scale", type=float, default=2.0, help="OCR 放大倍数")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    ocr = hud.get_ocr(hud.OCR_PANEL)

    # 期望类别（用于验证）：用户给的分类
    CASES = [
        (os.path.join(ROOT, "扫描（Q键）样本", "MuMu-20261001-192333-224.png"),
         "上锁的古董柜子（大箱子）", "purple", "gold"),
        (os.path.join(ROOT, "扫描（Q键）样本", "MuMu-20261001-192416-456.png"),
         "木箱 + 小瓷瓶", "blue", "gold"),
        (os.path.join(ROOT, "扫描（Q键）样本", "MuMu-20261001-192452-663.png"),
         "上锁的古董柜子（大箱子）", "purple", "gold"),
        (os.path.join(ROOT, "扫描（Q键）样本", "MuMu-20261001-192519-470.png"),
         "小梳妆镜（地面物）", "blue", None),
        (os.path.join(ROOT, "扫描（Q键）样本", "扫描完成小木箱轮廓.png"),
         "木箱", "blue", "gold"),
    ] + [(p, "旧衣架（地面散落物，真机）", "blue", "blue")
         for p in sorted(glob.glob(os.path.join(HOME, "logs", "scan", "ui_live",
                                                "*.png")))[10:11]]

    report, ok_t, ok_o, n_t, n_o = [], 0, 0, 0, 0
    for path, lab, want_t, want_o in CASES:
        if not os.path.isfile(path):
            print(f"⚠️ 跳过（不存在）: {os.path.basename(path)}")
            continue
        img = imread_u(path)
        x0, y0, x1, y1 = WORLD
        sub = np.ascontiguousarray(img[y0:y1, x0:x1])
        if args.scale != 1:
            big = cv2.resize(sub, None, fx=args.scale, fy=args.scale,
                             interpolation=cv2.INTER_CUBIC)
        else:
            big = sub
        res, _ = ocr(big)
        print(f"\n===== {lab}   ← 期望 文字={want_t}  描边={want_o}")
        for box, txt, score in (res or []):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            bx0, by0 = int(min(xs) / args.scale), int(min(ys) / args.scale)
            bx1, by1 = int(max(xs) / args.scale), int(max(ys) / args.scale)
            # ① 文字色：框内缩
            pad = 3
            tc = sub[max(0, by0 + pad):by1 - pad, max(0, bx0 + pad):bx1 - pad]
            if tc.size < 12:
                continue
            tcls, tconf = classify_text(cv2.cvtColor(tc, cv2.COLOR_BGR2HSV))
            # ② 描边色：标签框**正下方**一段区域（连接线指向物件本体）
            oy0 = min(sub.shape[0], by1 + SRCH_DOWN[0])
            oy1 = min(sub.shape[0], by1 + SRCH_DOWN[1])
            ox0 = max(0, bx0 - SRCH_SIDE)
            ox1 = min(sub.shape[1], bx1 + SRCH_SIDE)
            reg = sub[oy0:oy1, ox0:ox1]
            ocls, oconf, on = (None, 0.0, 0)
            if reg.size:
                ocls, oconf, on = classify_outline(reg)
            mark = ""
            if tcls is not None:
                n_t += 1
                if tcls == want_t:
                    ok_t += 1
                else:
                    mark += "  ⚠文字色与期望不符"
            if ocls is not None:
                n_o += 1
                if ocls == want_o:
                    ok_o += 1
                else:
                    mark += "  ⚠描边色与期望不符"
            print(f"  「{txt}」 文字={tcls}({tconf:.2f})  描边={ocls}({oconf:.2f},"
                  f"n={on})  框=({bx0},{by0})-({bx1},{by1}){mark}")
            report.append(dict(label=lab, text=txt, text_cls=tcls, text_conf=tconf,
                               outline_cls=ocls, outline_conf=oconf, n_lit=on,
                               box=[bx0, by0, bx1, by1], want_t=want_t, want_o=want_o))
            if args.save and reg.size:
                imwrite_u(os.path.join(
                    OUT, f"{lab[:12]}_{txt[:8]}_region.png".replace("/", "_")), reg)

    print("\n" + "=" * 100)
    if n_t:
        print(f"文字色命中 {ok_t}/{n_t} = {ok_t/n_t*100:.0f}%")
    if n_o:
        print(f"描边色命中 {ok_o}/{n_o} = {ok_o/n_o*100:.0f}%")
    if n_o and ok_o / n_o < 0.7:
        print("⚠️ 描边色判据**不够可靠** —— 别急着接决策，先扩样本或改方法。")
    json.dump(report, open(os.path.join(OUT, "classify.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'classify.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
