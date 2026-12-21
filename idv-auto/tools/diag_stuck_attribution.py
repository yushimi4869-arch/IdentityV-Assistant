# -*- coding: utf-8 -*-
"""卡住点的**区域归因**：给"执行层三候选方向"提供决策证据。

问题：`logs/_p2.stdout.log` 里 76 次卡住 = 每点一卡（系统性）。角色贴墙即停。
要回答：卡住时刻的**玩家位置**，落在——
  ① 离最近路点 <30px（贴着路点，= 路点本身难走 / 窄口）？
  ② 离最近路点 ≥30px 但在**已探明可走面**内（mask 说能走、物理走不了 ⇒ mask 精度问题）？
  ③ 在**未探明区**（mask 当可走的未探明 ⇒ "未探明当可走"代价的直接证据）？
三个桶的比例直接指向三个候选方向：
  ① 多 ⇒ 精化路点（候选一）；② 多 ⇒ 世界层避障（候选二）；③ 多 ⇒ 区域级导航（候选三）。
"""
import glob
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud  # noqa: E402

RE_ROW = re.compile(
    r"\[室内路线\] 点 (\d+)/\d+ t=\d+ 玩家\((-?\d+),(-?\d+)\) 目标\((-?\d+),(-?\d+)\) "
    r"余 (\d+)px dwell=(\d+)s 冻结=([\d.]+)s 零位移=(\d+) 走位=(\S+)")
RE_STUCK = re.compile(r"\[室内路线\] 点 (\d+)/\d+ 卡住.*?停留 (\d+)s / 坐标冻结 ([\d.]+)s")


def main():
    log = sys.argv[1] if len(sys.argv) > 1 else "logs/_p2.stdout.log"
    frames_dir = sys.argv[2] if len(sys.argv) > 2 else "logs/_p2_frames"
    raw = open(log, "rb").read()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") \
        else raw.decode("utf-8", errors="replace")

    # 卡住事件 → 该点卡住前**最后一次**的玩家坐标
    last_pos = {}
    for m in RE_ROW.finditer(text):
        last_pos[int(m.group(1))] = (int(m.group(2)), int(m.group(3)),
                                     int(m.group(6)))
    stuck = [(int(m.group(1)),) for m in RE_STUCK.finditer(text)]
    print("卡住事件 %d 次（涉及 %d 个不同路点）" % (len(stuck), len(last_pos)))

    # 用真机全览帧建"已探明可走面"（与生产同口径），量卡住点的归属
    from core import indoor_route, indoormap
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()
    files = sorted(glob.glob(os.path.join(frames_dir, "*.png")))
    frames = []
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        try:
            d = mr.read(img)
        except Exception:
            continue
        if d.get("found") and d.get("view") == "fullview":
            frames.append(img)
    if not frames:
        print("没有全览帧，无法做区域归因")
        return 1
    x1, y1 = hud.MAP_PANEL[0], hud.MAP_PANEL[1]

    bucket = Counter()
    detail = []
    for (idx,) in stuck:
        if idx not in last_pos:
            continue
        px, py, dist = last_pos[idx]
        # ① 离最近路点的距离（屏幕系，路点即屏幕系）
        d_wp = min(((wp[0] - px) ** 2 + (wp[1] - py) ** 2) ** 0.5 for wp in wps)
        # ②/③ 用**最后一帧**的 mask 判（卡住时刻的 mask 不可复得，取近似）
        img = frames[-1]
        mask, org = indoormap.walkable(img, frontier=indoormap.FRONTIER_PX)
        mx, my = int(px - org[0]), int(py - org[1])
        in_mask = bool(0 <= mx < mask.shape[1] and 0 <= my < mask.shape[0]
                       and mask[my, mx] > 0)
        if d_wp < 30:
            b = "①贴路点(<30px)"
        elif in_mask:
            b = "②mask可走但物理被挡"
        else:
            b = "③mask不可走(未探明/墙)"
        bucket[b] += 1
        detail.append((idx, px, py, round(d_wp), b))

    n = sum(bucket.values())
    print("\n=== 卡住点区域归因（%d 个有坐标的事件）===" % n)
    for k in ("①贴路点(<30px)", "②mask可走但物理被挡", "③mask不可走(未探明/墙)"):
        print("  %s : %d (%.0f%%)" % (k, bucket[k], 100.0 * bucket[k] / max(1, n)))
    print("\n明细（点号, 玩家x, y, 离最近路点px, 归因）前 20:")
    for d in detail[:20]:
        print("  ", d)
    print("\n判读（对应用户待决的三候选方向）：")
    print("  · ①多 ⇒ 精化路点/局部避障（候选一）")
    print("  · ②多 ⇒ mask 与物理不符 ⇒ 世界层避障（候选二）")
    print("  · ③多 ⇒ 未探明当可走的代价 ⇒ 区域级导航回避逐点走位（候选三）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
