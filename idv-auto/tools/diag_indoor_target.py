# -*- coding: utf-8 -*-
"""只读诊断：用 `core/indoormap.py` 复核真机帧 —— 「旧靶合法吗 / 绕障点挑得出来吗」。

用法：
    python tools/diag_indoor_target.py                    # 全部地图帧
    python tools/diag_indoor_target.py --show 124         # 额外打印第 124 帧的 ASCII 可走面
"""
import argparse
import math
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import hud, indoormap as im                             # noqa: E402

D = os.path.join("logs", "_f11_frames")


def ascii_show(mask, pt=None, goal=None, cols=88, rows=46):
    h, w = mask.shape
    sx, sy = w / float(cols), h / float(rows)
    out = []
    for r in range(rows):
        line = ""
        for c in range(cols):
            x0, x1 = int(c * sx), max(int(c * sx) + 1, int((c + 1) * sx))
            y0, y1 = int(r * sy), max(int(r * sy) + 1, int((r + 1) * sy))
            blk = mask[y0:y1, x0:x1]
            ch = "#" if blk.mean() >= 0.4 else "."
            px, py = int(c * sx), int(r * sy)
            for tag, p, mark in (("player", pt, "P"), ("goal", goal, "G")):
                if p is None:
                    continue
                if abs(px - p[0]) <= int(sx) and abs(py - p[1]) <= int(sy):
                    ch = mark
            line += ch
        out.append(line)
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=D)
    ap.add_argument("--show", type=int, default=None)
    args = ap.parse_args()

    mr = hud.MapReader()
    files = sorted(f for f in os.listdir(args.dir) if f.endswith(".png"))
    print("帧             玩家       旧靶(rooms中心) 旧靶可走 旧靶净空 吸附后      吸附px 同域 绕障点       绕障角 绕障自由")
    n_illegal = n_ok = n_no = 0
    for f in files:
        img = cv2.imread(os.path.join(args.dir, f))
        if img is None or not mr.is_open(img):
            continue
        pl = mr.player(img)
        mask, org = im.walkable(img, player=(pl or {}).get("center"))
        if mask is None or not pl:
            continue
        pt = (pl["center"][0] - org[0], pl["center"][1] - org[1])
        comp = im.comp_of(mask, pt)
        rooms = mr.rooms(img)
        if not rooms:
            n_no += 1
            continue
        bx = rooms[0]["box"]
        want = ((bx[0] + bx[2]) // 2 - org[0], (bx[1] + bx[3]) // 2 - org[1])
        w_in = bool(mask[want[1], want[0]]) if (0 <= want[1] < mask.shape[0]
                                                and 0 <= want[0] < mask.shape[1]) else False
        dmap = im.clearance(mask)
        w_clr = float(dmap[want[1], want[0]]) if w_in else 0.0
        pt2, info = im.legal_target(mask, want, comp=comp)
        same = None
        if pt2 is not None:
            same = im.comp_of(mask, pt2) == comp
        dp, dinfo = im.detour_point(mask, pt, want, comp=comp)
        if not w_in:
            n_illegal += 1
        else:
            n_ok += 1
        print("%-16s %-10s %-14s %8s %8.1f %-12s %6s %5s %-12s %6s %7s"
              % (f, pt, want, w_in, w_clr, str(pt2), ("%.0f" % info["snapped"]) if info.get("snapped") is not None else "-",
                 same, str(dp), ("%.0f" % dinfo["angle"]) if "angle" in dinfo else "-",
                 ("%.0f" % dinfo["free"]) if "free" in dinfo else "-"))
    print("\n旧靶落在可走面里的 %d 张；**落在墙里/栅栏后的 %d 张**；没有 rooms 的 %d 张"
          % (n_ok, n_illegal, n_no))

    if args.show is not None:
        f = "frame_%05d.png" % args.show
        img = cv2.imread(os.path.join(args.dir, f))
        pl = mr.player(img)
        mask, org = im.walkable(img, player=(pl or {}).get("center"))
        pt = (pl["center"][0] - org[0], pl["center"][1] - org[1])
        rooms = mr.rooms(img)
        bx = rooms[0]["box"] if rooms else None
        want = ((bx[0] + bx[2]) // 2 - org[0], (bx[1] + bx[3]) // 2 - org[1]) if bx else None
        dp, dinfo = im.detour_point(mask, pt, want)
        print("\n=== %s 可走面（# = 可走 / . = 墙·栅栏·未探明；P = 玩家 / G = 旧靶 / D = 绕障点）"
              % f)
        print(ascii_show(mask, pt, want))
        print("玩家 %s  旧靶 %s  绕障点 %s" % (pt, want, dp))
        print("绕障信息：%r" % (dinfo,))
        print("自由行程（24 向，角度°:px）：")
        rays = im.free_rays(mask, pt)
        print("   " + "  ".join("%3.0f:%3.0f" % (a, r) for a, r in rays))


if __name__ == "__main__":
    main()
