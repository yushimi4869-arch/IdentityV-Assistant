# -*- coding: utf-8 -*-
"""各局产出/交互统计 —— 回答「拾取链到底有没有坏、差距的大头在哪」。

起因（2026-10-03 下午班，`docs/context/HANDOFF.md` 文首「下午班·续」节）：
    我先用一段**截断**的 grep（`Select-Object -First 60`）得出「背包峰值只有 60~1200、
    古董柜子一个没开到」的结论 —— **是错的**。全量统计后真值是：
    `run_gpu_test`（10-01）那局 **Loot 13 次、背包 0→18000、撤离 success**，
    「背包 ≥16000」的目标**曾经全自动达成过**。
    两处假阴性：① 截断 grep；② Python 写死 `encoding="utf-8"` 在 UTF-16LE 日志上零匹配。
    本工具把这次统计**固化下来**，并让编码自适应成为默认行为。

判读（怎么读输出）：
  · `Loot次` = `[Loot] 执行: 按F(...)` 次数 = **交互机会**的直接指标。
    实测：交互次数 13/14（10-01）→ 2~7（10-03）→ **0**（`_p7`/`_p8`），
    产出随它塌方 —— 这是差距的大头，不是拾取链故障。
  · `开箱`/`拾取面板`/`开门` 是动作类型。**产出主力是「开箱」**（9 次开箱 = 18000；
    11 次开箱 = 3800 ⇒ 单箱价值方差极大，关键在"开了几个箱、开到什么箱"）。
  · `背包峰值` = `背包价值 X（峰值 Y）` 中 Y 的最大值。
    ⚠️ **只认背包** —— 顶部「探索目标 x/15000」是**队伍已提交量（含队友）**，
       主人 2026-09-29 当面纠正过，不能当本人产出。
  · `最大路点` = 日志里出现过的 `N/153` 的最大 N。
    ⚠️ **不能当"真走到了"的证据** —— 「站着吞点」会一拍跳一点（玩家坐标恒定、
       余距恒定）。判真假推进要看位移，用 `tools/diag_route_lap_quality.py`。
       （2026-10-03 实例：`run_route2` 报 153 点却 Loot 0，因为角色根本没动。）
  · `enc` 列 = 该日志的实际编码。看到 `utf-16` 而统计为 0，先怀疑解析而不是"日志里没有"。

用法：
    python tools/stat_round_yield.py             # 各局全表
    python tools/stat_round_yield.py --bag       # 附背包读数分布
    python tools/stat_round_yield.py --files logs/_p8.stdout.log   # 指定日志
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

RE_VALUE = re.compile(r"背包价值\s+(\d+)（峰值\s+(\d+)）")
RE_LOOT_ACT = re.compile(r"\[Loot\]\s+执行:\s+按F\((.+?)\)")
RE_WAYPOINT = re.compile(r"(\d+)/153")

#: 默认统计的日志（各阶段代表局；找不到就跳过，不报错）
DEFAULT_LOGS = [
    "run_gpu_test.log", "run_a2_test.log", "run_stable.log", "run_verify2.log",
    "run_route1.log", "run_route2.log", "run_route3.log", "run_route4.log",
    "run_route5.log", "run_route6.log", "run_route7.log", "run_route8.log",
    "_f10.log", "_f11.log", "_f12.log",
    "_p0_live1.stdout.log", "_p0_live2.log", "_p0_live3.log",
    "_p1_route.log", "_p1b.stdout.log", "_p2.stdout.log", "_p3.stdout.log",
    "_p4.stdout.log", "_p5.stdout.log", "_p6.stdout.log", "_p7.stdout.log",
    "_p8.stdout.log",
]


def open_text(path):
    """读日志全文，**自动判编码**（返回 str）。

    ⚠️ 这是本工具存在的第一理由。踩过的坑（2026-10-03，且 `docs/context/HANDOFF.md`
       早在 2026-10-02 就警告过）：`pwsh ... > file` 写出来的是 **UTF-16LE**
       （BOM `FF FE`），而 `python main.py ... > file` 是 UTF-8。
       写死 `encoding="utf-8"` 时**一行都匹配不到**，脚本却安静地报"0"
       —— 看起来像"日志里没有这一项"，其实是编码没对上（**假阴性，比报错更坏**）。
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def encoding_of(path):
    """该日志的实际编码标签（只看 BOM，够区分 utf-16 / 其他）。"""
    with open(path, "rb") as fh:
        head = fh.read(2)
    return "utf-16" if head in (b"\xff\xfe", b"\xfe\xff") else "utf-8"


def loot_kind(action):
    """把 `按F(...)` 的动作归类成 开箱 / 拾取面板 / 开门 / 其他。"""
    if action.startswith("开箱"):
        return "开箱"
    if action.startswith("拾取"):
        return "拾取面板"
    if action.startswith("开门"):
        return "开门"
    return "其他"


def scan(path):
    """统计一个日志文件，返回 dict。

    返回键：`name` / `loot` / `kinds` / `peak` / `max_wp` / `enc` / `values`。
    `values` 是全部背包读数（供分布统计）。
    """
    text = open_text(path)
    kinds: dict = {}
    values = []
    peak = 0
    max_wp = 0
    for line in text.splitlines():
        m = RE_LOOT_ACT.search(line)
        if m:
            k = loot_kind(m.group(1))
            kinds[k] = kinds.get(k, 0) + 1
        m = RE_VALUE.search(line)
        if m:
            v, p = int(m.group(1)), int(m.group(2))
            values.append(v)
            if p > peak:
                peak = p
        for wm in RE_WAYPOINT.finditer(line):
            n = int(wm.group(1))
            if n > max_wp:
                max_wp = n
    return {
        "name": os.path.basename(path),
        "loot": sum(kinds.values()),
        "kinds": kinds,
        "peak": peak,
        "max_wp": max_wp,
        "enc": encoding_of(path),
        "values": values,
    }


def _kind_str(kinds):
    return "  ".join(f"{k}={v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])) or "-"


def main(argv=None):
    ap = argparse.ArgumentParser(description="各局产出/交互统计（编码自适应）")
    ap.add_argument("--logs-dir", default=os.path.join(ROOT, "logs"))
    ap.add_argument("--files", nargs="*", default=None,
                    help="只统计这些日志（相对 logs/ 或绝对路径）")
    ap.add_argument("--bag", action="store_true", help="附背包读数分布")
    args = ap.parse_args(argv)

    names = args.files or DEFAULT_LOGS
    rows = []
    for name in names:
        path = name if os.path.isabs(name) else os.path.join(args.logs_dir, name)
        if not os.path.isfile(path):
            alt = path.replace(".stdout.log", ".log")
            if os.path.isfile(alt):
                path = alt
            else:
                continue
        rows.append(scan(path))

    if not rows:
        print("没有可统计的日志。")
        return 1

    print(f"{'日志':30s}{'Loot':>6s}{'背包峰值':>10s}{'最大路点':>9s}  {'编码':8s}动作类型")
    print("-" * 82)
    for r in rows:
        flag = "  ★≥16000 达标" if r["peak"] >= 16000 else ""
        print(f"{r['name']:30s}{r['loot']:6d}{r['peak']:10d}{r['max_wp']:9d}  "
              f"{r['enc']:8s}{_kind_str(r['kinds'])}{flag}")

    if args.bag:
        cnt = {}
        for r in rows:
            for v in r["values"]:
                cnt[v] = cnt.get(v, 0) + 1
        print("\n=== 背包价值读数分布 ===")
        for v, n in sorted(cnt.items()):
            print(f"  {v:8d}  {n:5d} 次")
        mx = max(cnt) if cnt else 0
        print(f"\n历史最大背包读数 = {mx}"
              f"  （≥16000 出现 {sum(n for v, n in cnt.items() if v >= 16000)} 次）")
        print("⚠️ 接管局启动第一拍就读到的高值是「玩家自带」，不是脚本产出 —— "
              "判「脚本产出」要看 Loot 动作之后的跳变。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
