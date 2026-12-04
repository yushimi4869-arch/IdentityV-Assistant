# -*- coding: utf-8 -*-
"""**方向标定健康度**审计器：从历史日志统计室内外标定的位移读数分布。

━━ 为什么要有它 ━━
2026-10-04 用它一举破了「室内标定 141 次 0 成功」的死结真因：**探针按住时长量纲**
（`calib_probe_sec` 加了但 `indoor_route` 没读 ⇒ 只按一个 tick ≈0.05s ⇒ 位移 0px
⇒ 过不了 15px 门槛）。当时在幅值阈值上打转了两班都没解，因为**变量根本不在那里**。

它是「**位移量纲**」的度量手段 —— 标定不健康时，一眼看出是"没按够时间"还是"真撞墙"：
  · 室外健康基线：W/D 中位 ≈ **37px**（`pulse(calib_probe_sec=0.6)` 按住 0.6s）
  · 位移 0~2px ⇒ **探针太短**（量纲问题，查 `calib_probe_sec` 有没有接线）
  · 位移 0px 且探针已按够 ⇒ **角色撞墙**（查脱困/位置，不是标定的问题）

用法：
    python tools/calib_audit.py            # 扫 logs/*.log 全部历史
    python tools/calib_audit.py logs/_v1.log logs/_v2.log   # 只看指定日志

⚠️ 口径：只统计**日志里明确打出读数**的标定；被跳过/未启动的标定不计入。
   因此"成功 0 次"要看 `室内标定成功` 那一行，别只看位移分布。
"""
from __future__ import annotations

import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 室外：「方向标定：... W=(+39,+6) 长39 ... D=(-6,+37) 长37 ...」
RE_OUT = re.compile(
    r'方向标定[^\n]*?W=\(([-+0-9.]+),([-+0-9.]+)\)\s*长([0-9.]+)'
    r'[^\n]*?D=\(([-+0-9.]+),([-+0-9.]+)\)\s*长([0-9.]+)')
# 室内污染：「标定量到 W=0px D=0px 低于 15px」/「N 次标定 W=.. D=.. 均低于 ..」
RE_IN = re.compile(
    r'标定量到 W=([0-9.]+)px D=([0-9.]+)px|(\d+) 次标定 W=([0-9.]+)px D=([0-9.]+)px')
# 室内成功：`_finish_calib` 带向量收工
RE_IN_OK = re.compile(r'室内方向标定[^\n]*?(?:收工|完成|通过)')


def scan(paths):
    out_w, out_d = [], []
    in_w, in_d = [], []
    in_ok = 0
    for fp in paths:
        try:
            txt = open(fp, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        for m in RE_OUT.finditer(txt):
            out_w.append(float(m.group(3)))
            out_d.append(float(m.group(6)))
        for m in RE_IN.finditer(txt):
            if m.group(1) is not None:
                in_w.append(float(m.group(1)))
                in_d.append(float(m.group(2)))
            else:
                in_w.append(float(m.group(4)))
                in_d.append(float(m.group(5)))
        in_ok += len(RE_IN_OK.findall(txt))
    return out_w, out_d, in_w, in_d, in_ok


def dist(name, xs):
    if not xs:
        return "%s: (无样本)" % name
    xs = sorted(xs)
    n = len(xs)
    return ("%s: n=%d min=%.0f p25=%.0f 中位=%.0f p75=%.0f max=%.0f"
            % (name, n, xs[0], xs[n // 4], xs[n // 2], xs[(3 * n) // 4], xs[-1]))


def main(argv):
    if argv:
        paths = []
        for a in argv:
            paths.extend(glob.glob(a) if any(c in a for c in "*?[") else [a])
    else:
        paths = sorted(glob.glob(os.path.join(ROOT, "logs", "*.log")))
    out_w, out_d, in_w, in_d, in_ok = scan(paths)
    print("=== 方向标定健康度审计（扫 %d 个日志）===" % len(paths))
    print("")
    print("室外（EntryNode，probe_sec=0.6s 阻塞按住）")
    print("  " + dist("W 位移 px", out_w))
    print("  " + dist("D 位移 px", out_d))
    print("")
    print("室内（IndoorRoute._calib_tick）")
    print("  " + dist("W 位移 px", in_w))
    print("  " + dist("D 位移 px", in_d))
    print("  室内标定成功（收工/通过）次数: %d" % in_ok)
    print("")
    if out_w and in_w:
        om = sorted(out_w)[len(out_w) // 2]
        im = sorted(in_w)[len(in_w) // 2]
        print("★ 中位比 室外/室内 = %.0f/%.0f" % (om, im))
    if in_w:
        below = sum(1 for x in in_w if x < 15.0)
        print("★ 室内 W 低于 15px 的比例: %d/%d = %.0f%%"
              % (below, len(in_w), 100.0 * below / len(in_w)))
    if out_w:
        above = sum(1 for x in out_w if x >= 15.0)
        print("★ 室外 W 达到 15px 的比例: %d/%d = %.0f%%"
              % (above, len(out_w), 100.0 * above / len(out_w)))
    print("")
    print("判读：位移 0~2px ⇒ 探针太短（查 calib_probe_sec 有没有接线）；")
    print("      探针按够仍 0px ⇒ 角色撞墙（查脱困/落点，不是标定的问题）。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
