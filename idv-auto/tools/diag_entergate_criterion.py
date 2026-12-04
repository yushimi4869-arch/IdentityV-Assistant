# -*- coding: utf-8 -*-
"""EnterGate「穿门判据」离线取证 —— 只读，零输入。

背景（P0-1）：真机 `logs/run_viewfix6.log` 21:45:38~21:45:46 的 WALK 段里
    · 门一直在视野（面积 16813 → 16017，**几乎没变**）；
    · `walk_servo` 每拍发的微调在 **-1.00 / +1.00 之间来回跳**（10 条命令/3.2s）；
    · 3.2s 兜底到点 → 交还 `Explore` → `EntryNode` 在**准备房间**开图 → 玩家标记 None
      → 节点两连败 → 整局报废。
本脚本回答三个**必须先钉住**的问题（不许猜）：

  ① 「蓝带连续归 0」到底是不是"已穿门"的可靠判据？
     —— 量 `.probe_out/walkin/`（按 W 穿门的全过程剖面 w_000..w_011 + after）。
  ② 门（蓝色最大连通域）在**准备房间**里的形状/位置稳不稳？
     —— 量 `pngshots/p1_gate/`、`lobby_c`、`now3` 等已归档正样本。
  ③ 关卡内（室外）帧上这条色带会不会**假阳**？
     —— 量 `shots/p0_run1`、`shots/p1_door2` 的若干帧（docstring 里点名过两帧）。

输出：每帧一行 `name area box center n`，最后给判读结论。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import glob

import cv2

from core import capture, hud


def read_frame(path):
    """真彩读入（PNG 用 imdecode，jpg 走 imread_true 判色空间）。"""
    if path.lower().endswith(".png"):
        buf = open(path, "rb").read()
        img = cv2.imdecode(_np_from(buf), cv2.IMREAD_COLOR)
        return capture.to_true(img) if img is not None else None
    return capture.imread_true(path)


def _np_from(buf):
    import numpy as np
    return np.frombuffer(buf, dtype=np.uint8)


def measure(pr, path):
    img = read_frame(path)
    if img is None:
        return None
    if img.shape[0] != 1080 or img.shape[1] != 1920:
        img = cv2.resize(img, (1920, 1080))
    r = pr.read(img)
    return img, r


def show(title, paths, pr):
    print("\n=== %s （%d 帧）===" % (title, len(paths)))
    print("%-34s %6s %6s %-16s %-8s" % ("frame", "found", "area", "center", "n"))
    rows = []
    for p in paths:
        got = measure(pr, p)
        if got is None:
            print("%-34s  读取失败" % os.path.basename(p))
            continue
        img, r = got
        rows.append((os.path.basename(p), r))
        print("%-34s %6s %6d %-16s %-8d"
              % (os.path.basename(p), r["found"], r["area"],
                 str(r["center"]), r["n"]))
    return rows


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pr = hud.PortalReader()
    print("PortalReader: band=%s roi=%s min_area=%d crosshair=%s"
          % (pr.band, pr.roi, pr.min_area, hud.CROSSHAIR_XY))

    # ① 穿门全过程剖面
    walkin = sorted(glob.glob(os.path.join(root, ".probe_out", "walkin", "w_*.png")))
    show("① 按 W 穿门全过程（.probe_out/walkin/）", walkin, pr)

    # ② 准备房间正样本（门已开）
    prep = []
    for pat in ("pngshots/p1_gate/*.png", "pngshots/p1_gate/*.jpg",
                "pngshots/lobby/*lobby_c*", "pngshots/*/*lobby_c*",
                ".probe_out/now3.png", ".probe_out/now4.png",
                ".probe_out/cur_state.png", ".probe_out/now2.png"):
        prep += sorted(glob.glob(os.path.join(root, pat)))
    prep = sorted(set(prep))
    show("② 准备房间（正样本：门已开 / 负样本：门未开或卡墙角）", prep, pr)

    # ③ 关卡内（室外）—— 文档点名过的两帧 + 周边
    raid = []
    for pat in ("shots/p0_run1/*0085*.jpg", "shots/p0_run1/*00859*.jpg",
                "shots/p1_door2/*009*.jpg", "shots/p0_run1/b_0086*.jpg",
                "shots/p1_door2/b_0097*.jpg"):
        raid += sorted(glob.glob(os.path.join(root, pat)))
    raid = sorted(set(raid))
    show("③ 关卡内（室外）—— 检查这条色带是否假阳", raid, pr)

    print("\n判读口径：")
    print("  · 若 walkin 里 w_005.. 之后仍 ≥ min_area ⇒ 「连续归 0」这条判据**不成立**"
          "（或仅在那一次的机缘下成立），需要换判据。")
    print("  · 若关卡内帧大面积 ≥ min_area ⇒ 文档里「关卡内不蓝」的断言不成立。")
    print("  · 若准备房间内 center 在不同帧差异很大 ⇒ `walk_servo` 拿它当反馈会震荡。")


if __name__ == "__main__":
    main()
