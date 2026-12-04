# -*- coding: utf-8 -*-
"""★ 决定性验证：「槽位固定 + 随机激活」到底成不成立？

判据：把**所有全览视图样本**里 `MapReader.chests()` 检出的淡紫箱子图标
（面板坐标）聚成点集，看它们是不是**落在**从「固定刷新点」样本独立推出的
4 个槽位附近；而不是均匀散布。

四个槽位（**面板坐标**，本轮由两路独立证据交叉验证，Δ ≤ 12px）：

    木箱固定刷新点1          (755, 461)
    木箱固定刷新点2          (715, 444)
    木箱&瓷瓶固定刷新点1      (882, 414)
    木箱&瓷瓶固定刷新点2      (896, 375)

若聚类成立 ⇒ 路线规划可以直接把「槽位坐标」当靶子先验。
"""
from __future__ import annotations

import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import hud  # noqa: E402

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "route_guide")

SLOTS = {
    "木箱点1": (755, 461),
    "木箱点2": (715, 444),
    "木箱&瓷瓶点1": (882, 414),
    "木箱&瓷瓶点2": (896, 375),
}


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    mr = hud.MapReader()
    dirs = [d for d in sorted(os.listdir(ROOT))
            if os.path.isdir(os.path.join(ROOT, d))]
    dets = []
    n_full = 0
    for d in dirs:
        for f in sorted(os.listdir(os.path.join(ROOT, d))):
            if not f.lower().endswith(".png"):
                continue
            img = imread_u(os.path.join(ROOT, d, f))
            try:
                d_ = mr.read(img)
            except Exception as e:                    # noqa: BLE001
                print(f"  读取失败 {f}: {e}")
                continue
            if not d_["found"]:
                continue
            if d_["view"] != "fullview":
                print(f"  [跳过·非全览] {d}/{f}  view={d_['view']}")
                continue
            n_full += 1
            for c in d_["chests"]:
                cx, cy = c["center"]
                dets.append(dict(dir=d, file=f, panel=[int(cx), int(cy)],
                                 score=round(float(c["score"]), 3)))

    print(f"\n全览视图样本 {n_full} 张，检出箱子图标 {len(dets)} 个\n")
    print(f"{'文件':<46}{'面板坐标':>16}{'分数':>7}  归属槽位(≤60px)")
    for t in dets:
        px, py = t["panel"]
        best, bd = None, 1e9
        for name, (sx, sy) in SLOTS.items():
            dd = ((px - sx) ** 2 + (py - sy) ** 2) ** 0.5
            if dd < bd:
                best, bd = name, dd
        t["nearest"] = best
        t["dist"] = round(bd, 1)
        tag = f"{best} Δ{bd:.0f}px" if bd <= 60 else f"—（最近 {best} Δ{bd:.0f}px）"
        print(f"{t['file'][:44]:<46}{str((px, py)):>16}{t['score']:>7.3f}  {tag}")

    if dets:
        arr = np.array([t["panel"] for t in dets], float)
        print(f"\n检出点集：n={len(arr)}  "
              f"x∈[{arr[:,0].min():.0f},{arr[:,0].max():.0f}] "
              f"y∈[{arr[:,1].min():.0f},{arr[:,1].max():.0f}]")
        # 就近槽位分布
        from collections import Counter
        cnt = Counter((t["nearest"] if t["dist"] <= 60 else f"散点(Δ{t['dist']:.0f})")
                      for t in dets)
        print("\n就近槽位分布（60px 内算归位）：")
        for k, v in cnt.most_common():
            print(f"  {k:<20}{v:>4} 个")
        inb = sum(v for k, v in cnt.items() if "散点" not in k)
        print(f"\n⇒ 落在某个槽位 60px 内的检出 {inb}/{len(dets)} = "
              f"{inb/len(dets)*100:.0f}%")

    json.dump(dict(n_full=n_full, slots=SLOTS, detections=dets),
              open(os.path.join(OUT, "slot_match_chests.json"), "w",
                   encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'slot_match_chests.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
