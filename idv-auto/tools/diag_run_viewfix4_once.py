# -*- coding: utf-8 -*-
"""一次性诊断：`run_viewfix4.log`（E 班真机一局）到底发生了什么。

════════════════════════════════════════════════════════════════
要回答的问题
════════════════════════════════════════════════════════════════
主验收（D 班坐标修复）已通过：
    19:40:05 view=myloc → 点「全览」(1656,975) → 19:40:07 起 view=fullview
    （对照 D 班 `run_viewfix3.log`：172 行**全 myloc**，连点 3 次没切动）

但路线仍走不动。本脚本量化三条线索：
  ① **关图/开图频率** —— `indoor_route` 设计是"跨拍保持地图开着"，
     真机却在"卡住 → release() 关图 → 下拍重开"，量化这个乒乓；
  ② **玩家读数分段** —— 切全览后读数本应随世界位置变，
     若某时刻起**钉死**在某个值，说明视图又变了；
  ③ **钉死值是否为 myloc 特征点** —— `logs/calib_20261002` 的 205 帧
     全是 myloc，钉死点 (1086,539)/(1086,540)，用来判"读数是不是 myloc 口径"。

用法：python tools/diag_run_viewfix4_once.py
"""
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

LOG = os.path.join("logs", "run_viewfix4.log")

# myloc 特征钉死点（`logs/calib_20261002` 205 帧 myloc 的实测值）
MYLOC_PINS = {(1086, 539), (1086, 540), (1085, 539), (1086, 541), (1085, 540),
              (1087, 540), (1086, 529), (1096, 539), (1091, 524)}

RE_PT = re.compile(r"\[(\d+:\d+:\d+)\].*室内路线\] 点 (\d+)/153 t=\d+ "
                   r"玩家\((\d+),(\d+)\).*?余 (\d+)px dwell=(\d+)s "
                   r"零位移=(\d+) 走位=(\S+) view=(\S+)")


def main():
    if not os.path.exists(LOG):
        print("缺日志 %s" % LOG)
        return 1
    with open(LOG, encoding="utf-8-sig") as f:
        lines = [ln.rstrip("\n") for ln in f]

    # ---------- ① 地图开关频率 ----------
    print("=" * 62)
    print("① 地图 开/关 频率（indoor_route 设计是**跨拍保持开着**，看真机是否乒乓）")
    print("=" * 62)
    opens = [ln for ln in lines if "导航：开地图" in ln]
    closes = [ln for ln in lines if "导航：关地图" in ln]
    print("  开图指令 %d 次   关图指令 %d 次" % (len(opens), len(closes)))
    kinds = Counter()
    for ln in opens:
        m = re.search(r"导航：开地图(\(([^)]+)\))?", ln)
        kinds[(m.group(2) if m and m.group(2) else "g")] += 1
    print("  开图类型: %s" % dict(kinds))
    fail = [ln for ln in lines if "没等到地图闸" in ln]
    print("  ⚠️ 开图**失败**（0.8s 没等到闸）%d 次" % len(fail))
    if fail:
        for ln in fail[:3]:
            print("     " + ln)

    # ---------- ② 玩家读数分段 ----------
    print()
    print("=" * 62)
    print("② 室内路线玩家读数序列（看什么时候从「在动」变成「钉死」）")
    print("=" * 62)
    rows = []
    for ln in lines:
        m = RE_PT.search(ln)
        if m:
            rows.append(dict(t=m.group(1), pt=int(m.group(2)),
                             x=int(m.group(3)), y=int(m.group(4)),
                             dist=int(m.group(5)), dwell=int(m.group(6)),
                             nomove=int(m.group(7)), view=m.group(9)))
    print("  共 %d 条室内路线读数" % len(rows))
    if not rows:
        return 1

    # 用"坐标是否与上一条相同"切段：连续相同 = 钉死段
    segs = []
    cur = [rows[0]]
    for r in rows[1:]:
        if (r["x"], r["y"]) == (cur[-1]["x"], cur[-1]["y"]):
            cur.append(r)
        else:
            segs.append(cur)
            cur = [r]
    segs.append(cur)
    print("  读数被切成 %d 段（同坐标连续算一段）" % len(segs))
    print()
    print("  段号  起始时间   点数  坐标          落 myloc 特征点?")
    for i, s in enumerate(segs[:14], 1):
        p = (s[0]["x"], s[0]["y"])
        print("  %-4d  %s  %-4d  %-13s %s"
              % (i, s[0]["t"], len(s), str(p),
                 "★ 是（myloc 口径！）" if p in MYLOC_PINS else ""))

    # ---------- ③ 钉死点统计 ----------
    print()
    print("=" * 62)
    print("③ 全量坐标分布（前 8）与「落 myloc 特征点」的占比")
    print("=" * 62)
    cc = Counter((r["x"], r["y"]) for r in rows)
    for p, n in cc.most_common(8):
        print("  %-14s x%-4d %s" % (str(p), n,
                                    "★ myloc 特征点" if p in MYLOC_PINS else ""))
    hit = sum(n for p, n in cc.items() if p in MYLOC_PINS)
    print()
    print("  ⚠️ 落 myloc 特征点的读数：%d/%d = %.1f%%"
          % (hit, len(rows), 100.0 * hit / len(rows)))

    # ---------- ④ 三段对照 ----------
    print()
    print("=" * 62)
    print("④ 决定性对照：关图/开图的那一刻，读数有没有换口径")
    print("=" * 62)
    for i, ln in enumerate(lines):
        if "导航：关地图" in ln and i + 1 < len(lines):
            # 找这之后第一条室内路线读数
            for ln2 in lines[i + 1:i + 12]:
                m = RE_PT.search(ln2)
                if m:
                    p = (int(m.group(3)), int(m.group(4)))
                    print("  %s 关图 → %s 读数 %-13s view=%s %s"
                          % (ln[1:9], m.group(1), str(p), m.group(9),
                             "★ myloc 特征点" if p in MYLOC_PINS else ""))
                    break
    print()
    print("  读法：若「关图后的第一条读数」反复落 myloc 特征点，")
    print("        而 view() 仍报 fullview ⇒ **视图被重置 + 判据假阳** 同时成立。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
