# -*- coding: utf-8 -*-
"""变异测试：**证明新断言真的会红**（本项目铁律：断言必须会被跑到、且真的抓得住）。

为什么必须做：`STATE.md` 里记着七条实锤，其中三条是"全绿却在骗人"：
  · 零靶冷却没断言 → 865/865 全绿漏掉 `NameError`；
  · 9 个测试文件没接进入口 → 899/899 全绿漏掉**产出归零的死锁**；
  · 断言字符串太宽 → 被函数体别处的同名字符串蒙混。

做法：对**生产代码**逐个注入变异（改回错误行为），跑对应套件，
**期望它变红**；若仍是绿的，说明这条断言是摆设。跑完自动还原。

用法：
    $PY tools/mutate_escape_revisit.py            # 全部变异
    $PY tools/mutate_escape_revisit.py --keep     # 不还原（调试用）
"""
import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

# (名字, 相对路径, 原文, 变异后, 该跑哪个套件)
MUTATIONS = [
    # ── 抓「同点反复卡死」这条兜底线本身 ────────────────────────────
    ("M1 去掉同点 abort 判据（回到真机 20 轮死循环）",
     "core/entry_node.py",
     'if (self.cfg.get("escape_revisit_abort_enabled", True)\n'
     '                and self._revisit >= int(self.cfg.get("escape_revisit_abort", 5))):',
     'if False:',
     "tools/test_entry_node.py"),

    # ── 抓「计数归零」：不归零则不同地点的卡死被累加 ────────────────
    ("M2 换地点不归零（不同石头的卡死被算成同一处）",
     "core/entry_node.py",
     "            self._revisit += 1\n        else:\n            self._revisit = 1",
     "            self._revisit += 1\n        else:\n            self._revisit += 1",
     "tools/test_entry_node.py"),

    # ── 抓「naive 距离判据」这个我先想错的方案 ──────────────────────
    #   把它注进去，期望**新断言仍绿**（说明我没把错方案钉进断言），
    #   同时老断言也不该因此变红 —— 这条用来证明"改进退开关是有效的"。
    ("M3 回退开关失效（关掉也照样 abort）",
     "core/entry_node.py",
     'self.cfg.get("escape_revisit_abort_enabled", True)',
     'True',
     "tools/test_entry_node.py"),

    # ── 抓「后退候选」有没有真的接上 ────────────────────────────────
    ("M4 去掉后退候选（候选序列只给侧切）",
     "core/node_nav.py",
     "    if backing:\n        # 「沿来路后退」= 当前前进键取反（w↔s、a↔d）。放在**最后**：",
     "    if False:\n        # 「沿来路后退」= 当前前进键取反（w↔s、a↔d）。放在**最后**：",
     "tools/test_node_nav.py"),

    # ── 抓「后退必须排在最后」 ──────────────────────────────────────
    #   ⚠️ 这条我第一次写错了：只删注释不改顺序 ⇒ **等价变异**，
    #     套件当然全绿，却会被误读成"断言是摆设"。变异必须真的改变行为。
    ("M5 后退插到最前（每次卡死先白退一步，而不是先试便宜的侧切）",
     "core/node_nav.py",
     "        back = sorted(set(back))\n"
     "        if back and back not in out:\n"
     "            out.append(back)\n"
     "    return out",
     "        back = sorted(set(back))\n"
     "        if back and back not in out:\n"
     "            out.insert(0, back)\n"
     "    return out",
     "tools/test_node_nav.py"),

    # ── 抓「未达阈值不许升级」（过度反应） ──────────────────────────
    ("M6 首次卡死就升级为后退（过度反应）",
     "core/entry_node.py",
     'backing = self._revisit >= int(self.cfg.get("escape_revisit_max", 2))',
     'backing = self._revisit >= 1',
     "tools/test_entry_node.py"),

    # ── 抓「后退脉冲要更长」 ────────────────────────────────────────
    ("M7 后退脉冲没加长（退得不够远）",
     "core/entry_node.py",
     'step = float(self.cfg.get("escape_back_step_sec", 1.2)) if backing \\\n'
     '            else float(self.cfg.get("escape_step_sec", 0.6))',
     'step = float(self.cfg.get("escape_step_sec", 0.6))',
     "tools/test_entry_node.py"),

    # ── 抓航点：把首点挪回墙里 ──────────────────────────────────────
    ("M8 首点 y 挪到 565（正是那堵墙的 y 带）",
     "config.py",
     "waypoints_base=((940, 508), (1050, 508), (1270, 508), (1395, 508)),",
     "waypoints_base=((940, 565), (1050, 508), (1270, 508), (1395, 508)),",
     "tools/test_entry_node.py"),

    # ── 抓航点：把已验证的后三点改掉 ────────────────────────────────
    ("M9 改动真机验证过的点0",
     "config.py",
     "waypoints_base=((940, 508), (1050, 508), (1270, 508), (1395, 508)),",
     "waypoints_base=((940, 508), (1060, 508), (1270, 508), (1395, 508)),",
     "tools/test_entry_node.py"),

    # ── 抓航点：删掉首点（回到斜穿墙角） ────────────────────────────
    ("M10 删掉新增首点（回到旧的斜穿路径）",
     "config.py",
     "waypoints_base=((940, 508), (1050, 508), (1270, 508), (1395, 508)),",
     "waypoints_base=((1050, 508), (1270, 508), (1395, 508)),",
     "tools/test_entry_node.py"),
]


def run_suite(path):
    """跑一个套件，返回 (是否通过, 尾部输出)。"""
    p = subprocess.run([PY, path], cwd=ROOT, capture_output=True,
                       text=True, errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode == 0, out


def main():
    ap = argparse.ArgumentParser(description="绕障/航点改动的变异测试")
    ap.add_argument("--keep", action="store_true", help="不还原（调试用）")
    args = ap.parse_args()

    ok, out = run_suite("tools/test_entry_node.py")
    if not ok:
        print("!! 基线就是红的，先修好再跑变异\n" + out[-1500:])
        return 2

    caught, escaped = [], []
    for name, rel, old, new, suite in MUTATIONS:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        if src.count(old) != 1:
            print("!! [%s] 原文匹配 %d 次（应为 1）—— 变异没注入，结果不可信"
                  % (name, src.count(old)))
            escaped.append(name + "（注入失败）")
            continue
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(src.replace(old, new))
            passed, out = run_suite(suite)
        finally:
            if not args.keep:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(src)
        if passed:
            print("✘ [%s] 变异后套件**仍然全绿** ⇒ 断言抓不住它！" % name)
            escaped.append(name)
        else:
            first = [ln for ln in out.splitlines()
                     if "FAIL:" in ln or "AssertionError" in ln][:2]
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
