# -*- coding: utf-8 -*-
"""扫描**描边/文字颜色**的分类标定：颜色 → 物件类别。

════════════════════════════════════════════════════════════════════
为什么要专门做一次（主人在 2026-10-01 22:4x 纠正了我的错）
════════════════════════════════════════════════════════════════════
我只凭**一张**帧（`旧衣架` —— 散落在地上的物品）就写下了
「描边是白蓝、**不是金色**（我一开始猜金色，错了）」——
**这是过度概括**：那张恰好是**地面散落物**。主人给的完整分类是：

    · **箱子 / 能敲出物品的瓷瓶** → **金色**描边
    · **散落在地上的物品**       → **白蓝色**描边
    · **怪物**                   → **红色**描边（配合雷达定位法）
    · **文字**：**大箱子是紫色文本**，其余物品是**白蓝色**文本

我最初的猜测（金色）**对箱子是对的**，是我"纠正"错了。
（同一类错误在本会话已出现两次：离线那次是"容器白名单"—— 都是**从有限样本外推**。）

⇒ 本脚本在**已知类别**的帧上量化这四类颜色，产出**可复用的阈值表**，
  并回答一个关键问题：**"描边色"能不能当物件分类器**（能，就能顶掉一部分模型工作）。

用法：
    python tools/scan_outline_color.py            # 跑内置的已知类别帧
    python tools/scan_outline_color.py --save     # 把描边掩码图也存下来供肉眼复核
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
HOME = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(HOME, "logs", "scan", "outline_color")

# 世界区（排除底部 HUD / 左右侧边 UI）
WORLD = (300, 150, 1700, 820)

# ── 颜色类（OpenCV HSV：H 0~179, S/V 0~255）─────────────────────────
#   阈值是我按"发光描边"的特点粗设的**起点**，本脚本的目的就是拿真值去校准它们。
CLASSES = {
    "gold":   dict(name="金色描边（箱/瓷瓶）", h=(12, 45), s=(100, 255), v=(170, 255)),
    "blue":   dict(name="白蓝描边（地面物）", h=(95, 160), s=(0, 115), v=(185, 255)),
    "red":    dict(name="红色描边（怪物）", h=(0, 8), s=(110, 255), v=(140, 255)),
    "purple": dict(name="紫色文字（大箱子）", h=(120, 168), s=(60, 255), v=(150, 255)),
}
MIN_BLOB_AREA = 120                      # 小于此的块当噪声

# ── 已知类别的帧（主人给的那批样本 + 本轮真机命中帧）────────────────
FRAMES = [
    ("扫描（Q键）样本", "MuMu-20261001-192333-224.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192338-925.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192354-666.png", "小瓷瓶"),
    ("扫描（Q键）样本", "MuMu-20261001-192416-456.png", "木箱 + 小瓷瓶"),
    ("扫描（Q键）样本", "MuMu-20261001-192447-863.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192452-663.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "MuMu-20261001-192519-470.png", "小梳妆镜"),
    ("扫描（Q键）样本", "MuMu-20261001-192601-678.png", "木箱"),
    ("扫描（Q键）样本", "MuMu-20261001-194703-474.png", "上锁的古董柜子"),
    ("扫描（Q键）样本", "扫描完成小木箱轮廓.png", "木箱"),
    ("扫描（Q键）样本", "扫描技能按下的一瞬间.png", "木箱"),
    ("多次试验总结出的固定刷新点", "固定刷木箱点1.png", "木箱"),
    ("负重状态和箱子样本", "大箱子交互气泡样本.png", "大箱子（紫色文本？）"),
    ("9月28日晚上9点44样本集", "夹子样本-近距离纯净版无怪物样本.png", "地面物"),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, i):
    ok, b = cv2.imencode(".png", i)
    if ok:
        b.tofile(p)


def blobs_of(img, spec, world=WORLD):
    """在 world 区内找满足 spec 的连通块，返回 [(area,x,y,w,h,fill), ...]。"""
    x0, y0, x1, y1 = world
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    h_lo, h_hi = spec["h"]
    if h_lo <= h_hi:
        hm = (H >= h_lo) & (H <= h_hi)
    else:                                     # 红色跨 0 界
        hm = (H >= h_lo) | (H <= h_hi)
    m = (hm & (S >= spec["s"][0]) & (S <= spec["s"][1])
         & (V >= spec["v"][0]) & (V <= spec["v"][1])).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < MIN_BLOB_AREA:
            continue
        out.append((int(a), int(x + x0), int(y + y0), int(w), int(h),
                    float(a) / max(1, w * h)))
    out.sort(reverse=True)
    return out, m


def main():
    ap = argparse.ArgumentParser(description="扫描描边/文字颜色分类标定")
    ap.add_argument("--save", action="store_true", help="存描边掩码图供复核")
    ap.add_argument("--top", type=int, default=3, help="每类显示前几块")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    report = {}

    # 真机命中帧（绝对路径）：旧衣架 = 地面散落物，按主人分类应是**白蓝**
    live = sorted(__import__("glob").glob(os.path.join(HOME, "logs", "scan", "ui_live", "*.png")))
    cases = [(os.path.join(ROOT, d, f), f"{lab}｜{f[:36]}") for d, f, lab in FRAMES]
    if live:
        cases.append((live[10], "旧衣架（地面散落物，真机）"))

    for path, label in cases:
        if not os.path.isfile(path):
            print(f"⚠️ 跳过（不存在）: {path}")
            continue
        img = imread_u(path)
        if img is None:
            print(f"⚠️ 跳过（读不出）: {path}")
            continue
        print(f"\n===== {label}")
        row = {}
        for ck, spec in CLASSES.items():
            bl, mask = blobs_of(img, spec)
            tot = sum(b[0] for b in bl)
            row[ck] = dict(n=len(bl), total=tot,
                           top=[[b[1], b[2], b[3], b[4], b[0]] for b in bl[:args.top]])
            print(f"  {spec['name']:<24} 块≥{MIN_BLOB_AREA}px: {len(bl):>3}  总面积 {tot:>6}",
                  end="")
            if bl:
                b = bl[0]
                print(f"   最大 ({b[1]},{b[2]}) {b[3]}x{b[4]} area={b[0]} fill={b[5]:.2f}")
            else:
                print()
            if args.save and tot > 0:
                fn = (label.replace("｜", "_").replace("/", "_").replace(" ", "")
                      .replace("（", "(").replace("）", ")")[:40] + f"_{ck}.png")
                imwrite_u(os.path.join(OUT, fn), mask)
        report[label] = row

    # ── 汇总：每类在"该有它的帧"上是否出现 ────────────────────────────
    print("\n" + "=" * 104)
    print("【判读】主人给的分类：箱子/能敲出物品的瓷瓶=金｜地面物=白蓝｜怪物=红｜大箱子文字=紫")
    print(f"{'帧':<44}{'金':>7}{'白蓝':>7}{'红':>7}{'紫':>7}")
    for label, row in report.items():
        print(f"{label[:42]:<44}{row['gold']['total']:>7}{row['blue']['total']:>7}"
              f"{row['red']['total']:>7}{row['purple']['total']:>7}")
    json.dump(report, open(os.path.join(OUT, "outline_color.json"), "w",
                           encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'outline_color.json')}")
    if args.save:
        print(f"→ 掩码图 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
