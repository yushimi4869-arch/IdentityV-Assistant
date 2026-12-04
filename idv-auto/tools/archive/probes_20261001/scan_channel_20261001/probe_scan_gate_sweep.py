# -*- coding: utf-8 -*-
"""闸门判据的**参数扫描**：找一条既捞回 `固定刷木箱点1.png`、又不放假的判据。

已锁定的失败原因（`probe_scan_blob_why.py` 的实测）：
  `多次试验总结出的固定刷新点/固定刷木箱点1.png` 的提示标签 **压在体力条上**
  ⇒ ① `close(5x21)` 下被拆成 `30x24(area 270)` + `173x10(h=10)` 两块，
     高度块被 `h∈[16,46]` 滤掉；② `close(9x41)` 能合并成 `222x24 area=2198`，
     但**文字与条带交错使 fill 掉到 0.41**，被 `fill≥0.45` 滤掉。

所以只需在 **fill** 与 **close 核宽** 两个维度上扫描，其它参数（area/h/w/颜色）
保持不动，看能否同时满足「14 张真阳全中 + 干净负样本 0 假阳」。

⚠️ 真阳集合来自**肉眼核对**（画面里确实有扫描提示标签）。
"""
from __future__ import annotations

import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

WX0, WY0, WX1, WY1 = 300, 150, 1700, 1080
H_LO, H_HI, S_MIN, V_MIN = 92, 148, 25, 180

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

# (close 核, MIN_FILL, MIN_AREA, MIN_W, 备注)
CFG = [
    ((5, 21), 0.45, 500, 36, "现役（基准）"),
    ((5, 21), 0.35, 500, 36, "只降 fill"),
    ((9, 41), 0.45, 500, 100, "加宽核 + 只留横长条"),
    ((9, 41), 0.35, 1000, 100, "加宽核 + 降 fill + 提高 area"),
    ((9, 41), 0.30, 1000, 100, "更松"),
    ((13, 61), 0.30, 1000, 100, "核更宽"),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def gate(img, ke, min_fill, min_area, min_w, min_h=16, max_h=46):
    sub = img[WY0:WY1, WX0:WX1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones(ke, np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < min_area or not (min_h <= h <= max_h):
            continue
        if a / float(w * h) < min_fill or w < min_w:
            continue
        out.append((int(x + WX0), int(y + WY0), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def main() -> int:
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    frames = []
    for d in dirs:
        for f in sorted(x for x in os.listdir(os.path.join(ROOT, d))
                        if x.lower().endswith((".png", ".jpg"))):
            frames.append((d, f, imread_u(os.path.join(ROOT, d, f))))
    print(f"{len(frames)} 帧 / {len(dirs)} 目录；真阳集合 {len(TRUE_POS)} 张\n")

    rows = []
    for ke, fill, area, mw, tag in CFG:
        opens, misses, fps = [], [], []
        for d, f, img in frames:
            b = gate(img, ke, fill, area, mw)
            pos = (d, f) in TRUE_POS
            if pos:
                (opens if b else misses).append((d, f, b[:1]))
            elif b:
                fps.append((d, f, b[:1]))
        rows.append(dict(ke=list(ke), fill=fill, area=area, min_w=mw, tag=tag,
                         hit=len(opens), miss=len(misses), fp=len(fps)))
        print(f"== close{ke} fill≥{fill} area≥{area} w≥{mw}  [{tag}]"
              f"  → 真阳 {len(opens)}/{len(TRUE_POS)} ｜ 假阳 {len(fps)}")
        for d, f, b in misses:
            print(f"     ✗漏 {d[:12]:<14}/{f[:32]:<32} 最大块 {b}")
        for d, f, b in fps:
            print(f"     ⚠假阳 {d[:12]:<14}/{f[:32]:<32} 最大块 {b}")

    print()
    json.dump(rows, open(os.path.join(OUT, "scan_gate_sweep.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'scan_gate_sweep.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
