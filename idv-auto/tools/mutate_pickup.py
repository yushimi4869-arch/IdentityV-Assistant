# -*- coding: utf-8 -*-
"""变异测试：「可拾取」面板拾取那批断言**真的会红**吗。

铁律（`STATE.md` 七条实锤里三条是"全绿却在骗人"）：
  断言必须①会被跑到 ②真的抓得住 ⇒ 每条新机制都要配变异测试。

针对 2026-10-01 修的「室内产出为 0 的第二条根因」：
  第 10 局真机帧 `frame_00034~00047` 里，角色**正前方就是一件价值 1200 的可拾取物**，
  面板连开 **9 帧（≈45 秒）**，而脚本把它当"护栏"绕开，**一次 F 都没按**。
  死锁由两处缺陷叠加而成（缺一不可）⇒ 两处都要有变异守着。

⚠️ **变异必须真的改变行为**：等价变异（只删注释/只改措辞）套件当然全绿，
   却会被误读成"断言是摆设"（`mutate_escape_revisit.py` 的 M5 就是这么错的）。

用法：
    $PY tools/mutate_pickup.py            # 全部变异
    $PY tools/mutate_pickup.py --keep     # 不还原（调试用）
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SUITE = "tools/test_pickup.py"

# (名字, 相对路径, 原文, 变异后)
MUTATIONS = [
    # ── 死锁①：面板开着却不进交互状态（= 回到本期要修的病）────────────
    ("M1 should_engage 面板开着时仍返回 False（回到死锁①）",
     "core/interact.py",
     "        if self._pickup_open:\n"
     "            # ★★ 面板开着 = 站在可拾取物前 ⇒ **该进去按 F**\n"
     "            #    （旧实现这里 return False，正是那段 45 秒空转的成因）\n"
     "            return bool(self.pickup_enabled)",
     "        if self._pickup_open:\n"
     "            return False"),

    # ── 死锁②：Explore 不再轮询 ⇒ _pickup_open 恒 False ──────────────
    #   ⚠️ 原文必须**唯一**：`pol.poll_pickup(ctx.frame, now)` 在 Explore 与 Loot
    #      里各有一处，只写这一行会匹配 2 次。所以带上**上一行** `pol = _policy(ctx)`
    #      来定位 Explore 那一处（Loot 里上一行是注释）。
    #   ⚠️ 不跨太多行：跨行拼接时缩进/引号差一个字符就匹配不上，
    #      而"匹配 N 次"会被误读成"断言是摆设"（本班 M2 第一版就踩到）。
    ("M2 Explore 不再 poll_pickup（回到死锁②：结论永远读不到）",
     "tasks/states.py",
     "        pol = _policy(ctx)\n        pol.poll_pickup(ctx.frame, now)\n",
     "        pol = _policy(ctx)\n        pass  # 变异：不再轮询\n"),

    # ── 动作：decide 不再真的产出"按 F 拾取" ────────────────────────
    ("M3 decide 不再按 F 拾取（面板开着却什么也不做）",
     "core/interact.py",
     "            self._pickup_acts += 1\n"
     "            self._last_pickup = now\n"
     "            return {\"act\": True, \"target\": \"pickup\",",
     "            self._pickup_acts += 1\n"
     "            self._last_pickup = now\n"
     "            return {\"act\": False, \"target\": \"pickup\","),

    # ── 收手：阈值失效 ⇒ 按不动的物品会无限重进 Loot（死循环）──────
    ("M4 收手阈值失效（按不动的物品会无限重进 Loot）",
     "core/interact.py",
     "            if self.pickup_give_up > 0 and self._pickup_acts >= self.pickup_give_up:",
     "            if False and self.pickup_give_up > 0 and self._pickup_acts >= self.pickup_give_up:"),

    # ── 抖动：一漏读就清零 ⇒ 收手永远达不到 ─────────────────────────
    ("M5 面板一漏读就清零计数（OCR 抖动使收手失效）",
     "core/interact.py",
     "        if self._pickup_open:\n"
     "            self._pickup_miss = 0\n"
     "        else:\n"
     "            self._pickup_miss += 1\n"
     "            if self._pickup_miss >= self.pickup_forget_miss:\n"
     "                self._pickup_acts = 0",
     "        if self._pickup_open:\n"
     "            self._pickup_miss = 0\n"
     "        else:\n"
     "            self._pickup_miss += 1\n"
     "            if True:\n"
     "                self._pickup_acts = 0"),

    # ── 护栏：面板开着时不许当成箱子（保持旧语义）────────────────────
    ("M6 面板开着时把它当箱子按（真机连按 22 次的那个坑）",
     "core/interact.py",
     "        # ② 箱子\n"
     "        if self._pickup_open:\n"
     "            return no_action(\"chest\", \"「可拾取」面板开着 → 不碰箱子\"\n"
     "                                      \"（面板右侧那格 F 徽章会被误检成箱子）\")",
     "        # ② 箱子\n"
     "        if False:\n"
     "            return no_action(\"chest\", \"「可拾取」面板开着 → 不碰箱子\"\n"
     "                                      \"（面板右侧那格 F 徽章会被误检成箱子）\")"),

    # ── 回退开关失效 ────────────────────────────────────────────────
    ("M7 回退开关失效（pickup_enabled=False 也照样按 F）",
     "core/interact.py",
     "        if self._pickup_open and self.pickup_enabled:",
     "        if self._pickup_open and True:"),

    # ── 配置默认值：默认关掉 = 新机制默认不生效（等于没修）───────────
    ("M8 配置默认改成 pickup_enabled=False（新机制默认不生效）",
     "config.py",
     "    pickup_enabled=True,",
     "    pickup_enabled=False,"),

    # ── 接线：main.py 那条真机入口没传开关 ──────────────────────────
    ("M9 main.py 不传 pickup_enabled（真机跑起来仍是旧行为）",
     "main.py",
     "        pickup_enabled=config.INTERACT.get(\"pickup_enabled\", False),",
     "        pickup_enabled=False,"),

    # ── 冷却：一拍一按把 F 点爆 ─────────────────────────────────────
    ("M10 拾取冷却失效（一拍一按，把 F 点爆）",
     "core/interact.py",
     "            if now - self._last_pickup < self.pickup_cd:\n"
     "                return no_action(\"pickup\", f\"拾取按 F 冷却中（<{self.pickup_cd:.1f}s）\")",
     "            if False:\n"
     "                return no_action(\"pickup\", f\"拾取按 F 冷却中（<{self.pickup_cd:.1f}s）\")"),
]


def _read(path):
    """读文本，保留原始行尾（本项目源码是 LF，别让工具改成 CRLF）。"""
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def _write(path, text):
    """按 UTF-8 无 BOM + 原样行尾写回。

    ⚠️⚠️ 必须二进制写：`open(..., "w")` 在 Windows 上会把每个 `\\n` 变成 `\\r\\n`，
      而本项目源码在 git 里是 **LF** ⇒ 整个文件在 diff 里变成"全改"
      （`mutate_escape_revisit.py` 那次踩到过，真实改动被 1000+ 行噪音淹没）。
    """
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def _norm(s, path):
    """把匹配串的行尾**对齐到该文件的实际行尾**（LF 或 CRLF）。

    ⚠️⚠️ 为什么需要它：本仓**不是所有文件都统一 LF** ——
      `tasks/states.py` 在工作区里就是 **CRLF**（2781 个 CRLF / 2781 个 LF），
      而 `core/interact.py` 是 LF。写死的 `"\\n"` 会在 CRLF 文件上**匹配 0 次**，
      而"注入失败"看起来跟"断言是摆设"一模一样 ⇒ 白白浪费一轮排查
      （本班 M2 连踩两次）。所以按**目标文件的实际行尾**归一化匹配串。
    """
    with open(path, "rb") as f:
        crlf = b"\r\n" in f.read()
    return s.replace("\n", "\r\n") if crlf else s


def run_suite(path):
    p = subprocess.run([PY, "-W", "ignore", path], cwd=ROOT, capture_output=True,
                       text=True, errors="replace")
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def main():
    ap = argparse.ArgumentParser(description="拾取面板改动的变异测试")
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
        old = _norm(old, path)
        new = _norm(new, path)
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
