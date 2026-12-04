# -*- coding: utf-8 -*-
"""室内路线"是否真的走完一圈"的**量化判定**（只读日志，零输入）。

背景（P0-2 复盘纪律）：真机 `logs/_p0_live1.stdout.log` 里出现了
    `★ 已绕完一整圈（第 1 圈）→ 从头再来`
但同一段时间的日志形如：
    点 128/153 玩家(1044,719) 余 43px 冻结=5.5s 零位移=1 走位=停
    ✔ 点到（余 43px）→ 下一个 点 132/153
即：**玩家坐标一格没动，路点却一跳 4 个**。

⇒ 不许把"路点计数到 153"当成"真的绕完一圈"。本脚本按**玩家位移**重算：
  · 每次"点到"推进时，玩家坐标相对**上一次推进**移动了多少 px；
  · 位移 < `arrive_px`（判定半径）的推进记为 **可疑（站着也被判到点）**；
  · 另统计"最大冻结时长""零位移计数是否被推进清零"。

输出判读：真实走过的路点数 / 可疑推进数 / 圈数（按真实位移累计）。
"""
import argparse
import math
import re

RE_ROW = re.compile(
    r"\[室内路线\] 点 (\d+)/(\d+) t=(\d+) 玩家\((\d+),(\d+)\) 目标\((\d+),(\d+)\) "
    r"余 (\d+)px dwell=(\d+)s 冻结=([\d.]+)s 零位移=(\d+) 走位=(\S+) view=(\S+)")
RE_ARR = re.compile(r"\[室内路线\] ✔ 点到（余 (\d+)px）→ 下一个 点 (\d+)/\d+")
RE_LAP = re.compile(r"\[室内路线\] ★ 已绕完一整圈（第 (\d+) 圈）")
RE_STUCK = re.compile(r"\[室内路线\] 点 (\d+)/\d+ 卡住")


def _open_text(path):
    """打开日志并**自动判编码**。

    ⚠️ 踩过的坑（2026-10-02）：`pwsh ... > file` 重定向写出来的是 **UTF-16LE**
    （带 BOM `FF FE`），而 `python main.py ... > file` 才是 UTF-8。
    写死 `encoding="utf-8"` 时**一行都匹配不到**，而脚本会安静地输出"0 采样"
    —— 看起来像"日志里没有室内路线"，其实是编码没对上（**假阴性**）。
    """
    raw = open(path, "rb").read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse(path):
    rows = []
    for line in _open_text(path).splitlines():
        m = RE_ROW.search(line)
        if m:
            rows.append(dict(
                idx=int(m.group(1)), total=int(m.group(2)), t=float(m.group(3)),
                px=int(m.group(4)), py=int(m.group(5)),
                tx=int(m.group(6)), ty=int(m.group(7)), dist=float(m.group(8)),
                dwell=float(m.group(9)), frozen=float(m.group(10)),
                nomove=int(m.group(11)), move=(m.group(12) == "动"),
                view=m.group(13), raw=line.rstrip()))
        elif RE_LAP.search(line):
            rows.append(dict(kind="lap", n=int(RE_LAP.search(line).group(1)), raw=line.rstrip()))
        elif RE_STUCK.search(line):
            rows.append(dict(kind="stuck", idx=int(RE_STUCK.search(line).group(1)),
                             raw=line.rstrip()))
        elif RE_ARR.search(line):
            rows.append(dict(kind="arrive", idx=int(RE_ARR.search(line).group(2)),
                             raw=line.rstrip()))
    return rows


def analyze(rows, arrive_px):
    print("总行（含事件）: %d" % len(rows))
    samples = [r for r in rows if "px" in r]
    laps = [r for r in rows if r.get("kind") == "lap"]
    stucks = [r for r in rows if r.get("kind") == "stuck"]
    arrives = [r for r in rows if r.get("kind") == "arrive"]
    print("采样行: %d ｜ ✔点到: %d ｜ ★绕完一圈: %d ｜ 卡住跳过: %d"
          % (len(samples), len(arrives), len(laps), len(stucks)))
    if not samples:
        return

    # 逐"到达事件"核对：这次推进之前，玩家相对**上一次推进**动了多少
    prev_pos = None
    prev_idx = None
    real_moves, susp = [], []
    for r in arrives:
        # 找到该 idx 之前最近的一条采样
        cand = [s for s in samples if s["idx"] == r["idx"]]
        if not cand:
            continue
        s = cand[0]
        if prev_pos is not None:
            d = math.hypot(s["px"] - prev_pos[0], s["py"] - prev_pos[1])
            (real_moves if d >= arrive_px else susp).append((r["idx"], round(d, 1)))
        prev_pos = (s["px"], s["py"])
        prev_idx = r["idx"]
    print("\n【推进质量】按『两次推进之间的玩家位移』分档（判定半径 %.0fpx）" % arrive_px)
    print("  真实移动过: %d 次" % len(real_moves))
    print("  站着也被判到点（可疑）: %d 次" % len(susp))
    if susp:
        print("  可疑明细（idx, 位移px）:", susp[:40])

    # 位置多样性：真的走过一圈应该覆盖很多不同坐标
    uniq = {(s["px"] // 20, s["py"] // 20) for s in samples}
    print("\n【坐标覆盖】不同位置格（20px 网格）: %d 个" % len(uniq))
    xs = [s["px"] for s in samples]
    ys = [s["py"] for s in samples]
    print("  x 范围 %d~%d（跨度 %d）｜ y 范围 %d~%d（跨度 %d）"
          % (min(xs), max(xs), max(xs) - min(xs), min(ys), max(ys), max(ys) - min(ys)))

    # 冻结统计
    froz = [s for s in samples if s["frozen"] >= 1.0]
    print("\n【冻结】冻结 ≥1s 的采样: %d 条；最长冻结 %.1fs"
          % (len(froz), max((s["frozen"] for s in samples), default=0.0)))
    # 「走位=停」但**紧接着又判点到**的地方 → 就是那个 bug 的指纹
    finger = []
    for i, s in enumerate(samples[:-1]):
        nxt = samples[i + 1]
        if (not s["move"]) and nxt["idx"] > s["idx"]:
            finger.append((s["idx"], nxt["idx"], s["frozen"]))
    print("\n【指纹】『走位=停』的下一拍**路点却前进了**: %d 处" % len(finger))
    for f in finger[:20]:
        print("   点 %d → %d（冻结 %.1fs）" % f)
    print("\n判读：")
    print("  · 若『站着也被判到点』与『指纹』数量可观 ⇒ **『绕完一圈』是假象**"
          "（点被冻结期间吞掉，并非真的走过）。")
    print("  · 若『坐标覆盖』格数很少（< 20）⇒ 角色其实一直在原地附近。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log", help="真机 stdout 日志路径")
    ap.add_argument("--arrive-px", type=float, default=55.0,
                    help="室内路线的 arrive_px（默认 config.INDOOR_ROUTE['arrive_px']）")
    a = ap.parse_args()
    analyze(parse(a.log), a.arrive_px)


if __name__ == "__main__":
    main()
