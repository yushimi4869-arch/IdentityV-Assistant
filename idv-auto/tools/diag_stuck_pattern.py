# -*- coding: utf-8 -*-
"""卡住事件分布分析：卡在哪、往哪走、动了没有 —— 定位执行层残余瓶颈。

用法：python tools/diag_stuck_pattern.py logs/_p2.stdout.log
"""
import os
import re
import sys
from collections import Counter

RE_ROW = re.compile(
    r"\[室内路线\] 点 (\d+)/\d+ t=\d+ 玩家\((-?\d+),(-?\d+)\) 目标\((-?\d+),(-?\d+)\) "
    r"余 (\d+)px dwell=(\d+)s 冻结=([\d.]+)s 零位移=(\d+) 走位=(\S+)")
RE_STUCK = re.compile(r"\[室内路线\] 点 (\d+)/\d+ 卡住.*?停留 (\d+)s / 坐标冻结 ([\d.]+)s")


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "logs/_p2.stdout.log"
    text = open(path, "rb").read().decode("utf-16") if open(path, "rb").read(2) in (b"\xff\xfe", b"\xfe\xff") \
        else open(path, encoding="utf-8", errors="replace").read()
    stuck = [(int(m.group(1)), int(m.group(2)), float(m.group(3)))
             for m in RE_STUCK.finditer(text)]
    rows = [dict(idx=int(m.group(1)), px=int(m.group(2)), py=int(m.group(3)),
                 tx=int(m.group(4)), ty=int(m.group(5)), dist=int(m.group(6)),
                 dwell=int(m.group(7)), frozen=float(m.group(8)),
                 nomove=int(m.group(9)), move=(m.group(10) == "动"))
            for m in RE_ROW.finditer(text)]
    print("采样 %d ｜ 卡住 %d 次" % (len(rows), len(stuck)))
    if stuck:
        c = Counter(s[0] for s in stuck)
        print("\n卡住路点分布（点号:次数，前 20）:")
        for k, v in sorted(c.items()):
            print("  点 %3d : %d 次" % (k, v))
        dwell = [s[1] for s in stuck]
        fro = [s[2] for s in stuck]
        import statistics
        print("\n卡住时 停留 中位 %.0fs（p90 %.0f）｜ 坐标冻结 中位 %.1fs（p90 %.1f）"
              % (statistics.median(dwell), sorted(dwell)[int(len(dwell)*0.9)],
                 statistics.median(fro), sorted(fro)[int(len(fro)*0.9)]))
        n_zero_fro = sum(1 for f in fro if f < 0.5)
        print("其中『坐标冻结 <0.5s』= 角色在动但没到点的: %d/%d (%.0f%%)"
              % (n_zero_fro, len(fro), 100.0 * n_zero_fro / len(fro)))
    if rows:
        moved = sum(1 for r in rows if r["move"])
        print("\n逐拍『走位=动』占比: %.0f%%（%d/%d）" % (100.0 * moved / len(rows), moved, len(rows)))
        dists = [r["dist"] for r in rows]
        print("余距 中位 %dpx ｜ 最大 %dpx" % (statistics.median(dists), max(dists)))


if __name__ == "__main__":
    sys.exit(main())
