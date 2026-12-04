# -*- coding: utf-8 -*-
"""变异测试：证明「室内位移来源」那批断言**真的会红**。

铁律（本项目 `STATE.md` 七条实锤里三条是"全绿却在骗人"）：
  断言必须①会被跑到 ②真的抓得住 —— 所以每条新机制都要配变异测试。

本文件针对 2026-10-01 修的「室内零产出」：
  病根 = `NavBrain` 用玩家标记的屏幕位移 ΔP 当"我走了多远"，
        而室内「我的位置」地图是**相机跟随的滚动视图**，玩家标记被钉死、ΔP 恒 0
        ⇒ 5/6 次采样误判「位移≈0」→ 退回盲扫 → 产出 0。

⚠️ **变异必须真的改变行为**：`mutate_escape_revisit.py` 的 M5 曾只删注释
   ⇒ 等价变异，套件当然全绿，却被误读成"断言是摆设"。下面每条都在动逻辑。

用法：
    $PY tools/mutate_nav_shift.py            # 全部变异
    $PY tools/mutate_nav_shift.py --keep     # 不还原（调试用）
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SUITE = "tools/test_nav_shift.py"

# (名字, 相对路径, 原文, 变异后)
MUTATIONS = [
    # ── 抓「室内不再误判卡住」这条主断言 ──────────────────────────────
    ("M1 融合退化成「永远用 ΔP」（= 回到本期要修的病：室内恒判卡住）",
     "core/nav.py",
     "    nd, nc = math.hypot(*dp), math.hypot(*cp)\n"
     "    if nc > nd:\n"
     "        return cp, \"content\", \"内容位移 %.1fpx > ΔP %.1fpx → 用内容位移\" % (nc, nd)\n"
     "    return dp, \"delta_p\", \"ΔP %.1fpx ≥ 内容位移 %.1fpx → 用 ΔP\" % (nd, nc)",
     "    nd, nc = math.hypot(*dp), math.hypot(*cp)\n"
     "    return dp, \"delta_p\", \"ΔP %.1fpx ≥ 内容位移 %.1fpx → 用 ΔP\" % (nd, nc)"),

    # ── 抓「符号写反」（越走越远，真机表现为"转错方向"）─────────────
    ("M2 内容位移不取负号（方向反了 ⇒ 转向会反向）",
     "core/nav.py",
     "    if shift is None:\n"
     "        return None\n"
     "    return (-float(shift[0]), -float(shift[1]))",
     "    if shift is None:\n"
     "        return None\n"
     "    return (float(shift[0]), float(shift[1]))"),

    # ── 抓「回退开关失效」────────────────────────────────────────────
    ("M3 回退开关失效（shift_source=delta_p 也照样用内容位移）",
     "core/nav.py",
     "    if src == \"delta_p\":\n"
     "        if dp is None:\n"
     "            return None, \"none\", \"指定只用 ΔP，但读不到玩家标记\"\n"
     "        return dp, \"delta_p\", \"只用 ΔP（回退模式）\"",
     "    if src == \"delta_p\" and False:\n"
     "        if dp is None:\n"
     "            return None, \"none\", \"指定只用 ΔP，但读不到玩家标记\"\n"
     "        return dp, \"delta_p\", \"只用 ΔP（回退模式）\""),

    # ── 抓「真卡住仍要判出」这条不伪报的保证 ────────────────────────
    #   把"两边都为 0"也当成有读数放行 ⇒ 真卡住再也抓不到（危险的假绿）。
    ("M4 两边都为 0 时硬造一个非零位移（真卡住再也抓不到）",
     "core/nav.py",
     "    if dp is None and cp is None:\n"
     "        return None, \"none\", \"两条来源都测不出位移\"",
     "    if dp is None and cp is None:\n"
     "        return (9.0, 9.0), \"none\", \"伪造位移（危险）\""),

    # ── 抓「接线」：生产路径真的调用内容位移吗 ──────────────────────
    ("M5 READ1 不再调用 content_shift（函数写好但没接上）",
     "core/nav.py",
     "            _cp = player_shift_from_content(\n"
     "                content_shift(self._prev_panel, panel,",
     "            _cp = player_shift_from_content(\n"
     "                None and content_shift(self._prev_panel, panel,"),

    # ── 抓「基准面板必须在关图前取」这个顺序 ────────────────────────
    ("M6 基准面板挪到 _close_map 之后取（关图会重抓帧 ⇒ 基准变成局内画面）",
     "core/nav.py",
     "            panel = panel_gray(getattr(ctx, \"frame\", None))\n"
     "            if not self._close_map(ctx, act):     # 同 READ0：关不上就什么都不做",
     "            if not self._close_map(ctx, act):     # 同 READ0：关不上就什么都不做"),

    # ── 抓「置信下限」：不设门槛会让无纹理面板给出随机位移 ──────────
    ("M7 去掉 resp 置信下限（无纹理时相位相关给随机位移，冒充'走了'）",
     "core/nav.py",
     "        if resp < float(min_resp):\n"
     "            return None",
     "        if resp < float(min_resp) and False:\n"
     "            return None"),

    # ── 抓「上限」：不设上限会让假峰被当成大位移 ────────────────────
    ("M8 去掉位移上限（假峰被当成真实大位移）",
     "core/nav.py",
     "        if math.hypot(dx, dy) > float(max_px):\n"
     "            return None",
     "        if math.hypot(dx, dy) > float(max_px) and False:\n"
     "            return None"),

    # ── 抓「配置默认值」：默认必须 auto，否则新机制默认不生效 ────────
    ("M9 配置默认值改回 delta_p（新机制默认不生效 = 等于没修）",
     "config.py",
     '    shift_source="auto",',
     '    shift_source="delta_p",'),

    # ── 抓「reset 同步失效」──────────────────────────────────────────
    ("M10 reset 不再清 _prev_panel（基准跨采样残留 ⇒ 位移算成跨很久的量）",
     "core/nav.py",
     "        self._prev_panel = None\n"
     "        self._shift_note = \"\"",
     "        self._shift_note = \"\""),
]


def _read(path):
    """读文本，**保留原始行尾**（本项目源码是 LF，别让这个工具改成 CRLF）。"""
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def _write(path, text):
    """按 UTF-8 无 BOM + **原样行尾**写回。

    ⚠️⚠️ 必须用 `newline=""` 或二进制写：`open(..., "w")` 在 Windows 上会把
      每个 `\\n` 变成 `\\r\\n`，而本项目源码在 git 里是 **LF** ——
      结果是**整个文件**在 diff 里变成"全改"，真实的 179 行改动被 1707 行噪音淹没
      （本班已踩到两次，`mutate_escape_revisit.py` 那次也是这个坑）。
    """
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def run_suite(path):
    p = subprocess.run([PY, path], cwd=ROOT, capture_output=True,
                       text=True, errors="replace")
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def main():
    ap = argparse.ArgumentParser(description="室内位移来源改动的变异测试")
    ap.add_argument("--keep", action="store_true", help="不还原（调试用）")
    args = ap.parse_args()

    ok, out = run_suite(SUITE)
    if not ok:
        print("!! 基线就是红的，先修好再跑变异\n" + out[-1500:])
        return 2

    caught, escaped = [], []
    for name, rel, old, new in MUTATIONS:
        path = os.path.join(ROOT, rel)
        src = _read(path)
        n = src.count(old)
        if n != 1:
            print("!! [%s] 原文匹配 %d 次（应为 1）—— 变异没注入，结果不可信" % (name, n))
            escaped.append(name + "（注入失败）")
            continue
        try:
            _write(path, src.replace(old, new, 1))
            passed, out = run_suite(SUITE)
        finally:
            if not args.keep:
                _write(path, src)
        if passed:
            print("✘ [%s] 变异后套件**仍然全绿** ⇒ 断言抓不住它！" % name)
            escaped.append(name)
        else:
            first = [ln for ln in out.splitlines()
                     if "FAIL:" in ln or "ERROR:" in ln][:1]
            print("✔ [%s] 被抓（%s）" % (name, first[0].strip() if first else "红"))

    print("\n" + "=" * 62)
    print("变异共 %d 项：抓住 %d，逃逸 %d"
          % (len(MUTATIONS), len(MUTATIONS) - len(escaped), len(escaped)))
    if escaped:
        print("逃逸项（断言是摆设，必须补）：")
        for e in escaped:
            print("   · " + e)
    print("=" * 62)
    return 1 if escaped else 0


if __name__ == "__main__":
    sys.exit(main())
