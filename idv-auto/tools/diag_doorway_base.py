# -*- coding: utf-8 -*-
"""只读：跨全部历史开图帧，聚合量出「内墙开口」的 base 坐标范围。

要回答的问题（不许凭单帧猜）：
  玩家反复卡死的 base(948,565) 附近，那堵南北向墙的**开口到底在哪一段**？
做法：
  ① 逐帧读地标 offset → 把帧像素换算到 base；
  ② 在 base x∈[WALL_X±8] 的**竖带上**找"墙的亮段"，取补集 = 开口；
  ③ 所有帧的开口区间叠起来看是否稳定。
"""
import glob
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2
import numpy as np

import config
from core.hud import MapReader
from core.map_landmark import MapLandmarkReader

WALL_X = 968          # 目标内墙的 base x（本帧实测 966~971）
BAND = 8
MIN_RUN = 10          # 亮/暗段短于此的忽略（噪声）


def imreadp(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def mask_of(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    return ((g >= 100) & (hsv[:, :, 1] <= 55)).astype(np.uint8)


def runs(flags, min_len=MIN_RUN):
    out, s = [], None
    for i, v in enumerate(flags):
        if v and s is None:
            s = i
        elif not v and s is not None:
            if i - s >= min_len:
                out.append((s, i))
            s = None
    if s is not None and len(flags) - s >= min_len:
        out.append((s, len(flags)))
    return out


def main(patterns):
    files = []
    for pat in patterns:
        files += sorted(glob.glob(pat))
    mr, lm = MapReader(), MapLandmarkReader(config.ENTRY_NODE)
    print("共 %d 个候选帧\n" % len(files))
    hits = []
    for f in files:
        img = imreadp(f)
        data = mr.read(img)
        if not data.get("found"):
            continue
        l = lm.read(img, data)
        if not l.get("found"):
            continue
        dx, dy = l["offset"]
        m = mask_of(img)
        # base x∈[WALL_X-BAND, WALL_X+BAND] 的列 → 屏 x
        x0, x1 = int(WALL_X - BAND + dx), int(WALL_X + BAND + dx)
        if x0 < 0 or x1 > m.shape[1]:
            continue
        col = m[:, x0:x1].max(axis=1)          # 该竖带上每一行是否有墙
        lit = runs(col.astype(bool))
        base_lit = [(a - dy, b - dy) for a, b in lit]
        # 只在 "跨过 y=509 一带" 的帧里统计（即该墙确实出现在画面里）
        if not any(a <= 509 <= b or (a < 509 < b) for a, b in base_lit):
            pass
        # 找 300~800 范围内的墙段与缺口
        seg = [s for s in base_lit if s[1] > 300 and s[0] < 800]
        if len(seg) < 2:
            continue
        seg.sort()
        gap = (seg[0][1], seg[1][0])
        if not (350 <= gap[0] <= 700 and 350 <= gap[1] <= 800):
            continue
        pb = None
        if data.get("player"):
            pb = (data["player"]["center"][0] - dx, data["player"]["center"][1] - dy)
        hits.append((os.path.basename(f), dx, dy, seg[0], seg[1], gap, pb))

    print("=== 命中 %d 帧（该内墙在画面内）===" % len(hits))
    for n, dx, dy, s0, s1, gap, pb in hits:
        print("  %-26s offset=(%6.0f,%6.0f)  墙上段至 y=%6.0f  墙下段自 y=%6.0f"
              "  ⇒ **开口 %.0f~%.0f**  玩家base=%s"
              % (n, dx, dy, s0[1], s1[0], gap[0], gap[1],
                 None if pb is None else "(%.0f,%.0f)" % pb))
    if hits:
        lo = [g[5][0] for g in hits]
        hi = [g[5][1] for g in hits]
        print("\n开口上沿：min=%.0f max=%.0f 中位=%.0f" % (min(lo), max(lo), np.median(lo)))
        print("开口下沿：min=%.0f max=%.0f 中位=%.0f" % (min(hi), max(hi), np.median(hi)))
        print("⇒ 开口中心 y ≈ %.0f" % np.median([(a + b) / 2.0 for a, b in zip(lo, hi)]))
    return 0


if __name__ == "__main__":
    pats = sys.argv[1:] or [
        r"D:\IDV-auto\logs\_f8_frames\*.png",
        r"D:\IDV-auto\logs\_f3_frames\*.png",
        r"D:\IDV-auto\logs\_f7_frames\*.png",
        r"D:\IDV-auto\logs\_f4_frames\*.png",
        r"D:\IDV-auto\logs\_f1_frames\*.png",
    ]
    sys.exit(main(pats))
