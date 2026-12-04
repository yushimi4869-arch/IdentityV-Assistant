# -*- coding: utf-8 -*-
"""变异测试：验证 `test_stuck_skip_resets_wp_timer` **真能抓到**那个 bug。

做法：把 `core/indoor_route.py` 里"卡住→跳过"分支的 `self._wp_t0 = None` 删掉，
跑那条钉子 —— **必须变红**；跑完无论成败都还原。

⚠️ 为什么要做（项目纪律）：回归全绿 ≠ 钉子有效。钉子必须能"抓住"它要防的那个改动
   （本项目已有 `tools/mutate_*.py` 先例：`mutate_nav_shift` 10/10、`mutate_pickup` 等）。
"""
import os
import shutil
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "core", "indoor_route.py")
BACKUP = os.path.join(ROOT, ".tmp_mutate_wp_t0.bak")

# 变异点：卡住分支里那一行"复位本点计时"。删掉它 ⇒ dwell 跨点累加 ⇒ 级联秒跳。
ANCHOR = "            self._wp_t0 = None\n            # ★ P0-2：卡住跳过同样计入"
MUTANT = "            # [MUTANT] self._wp_t0 = None 已删除\n            # ★ P0-2：卡住跳过同样计入"


def main():
    src = open(TARGET, encoding="utf-8").read()
    if ANCHOR not in src:
        print("变异锚点没找到 —— 源码改了？先核对 ANCHOR")
        return 2
    shutil.copy2(TARGET, BACKUP)
    try:
        open(TARGET, "w", encoding="utf-8").write(src.replace(ANCHOR, MUTANT, 1))
        print("已变异：删除卡住分支的 `self._wp_t0 = None`")
        sys.path.insert(0, ROOT)
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        for m in ("test_indoor_route", "core.indoor_route"):
            sys.modules.pop(m, None)
        suite = unittest.TestLoader().loadTestsFromName(
            "test_indoor_route.AdvanceConfirmTests.test_stuck_skip_resets_wp_timer")
        res = unittest.TextTestRunner(verbosity=0).run(suite)
        if res.wasSuccessful():
            print("❌ MUTANT-SURVIVED —— 钉子抓不住这个 bug，钉子无效")
            return 1
        print("✔ MUTANT-DETECTED —— 钉子有效（变异被抓住）")
        return 0
    finally:
        shutil.move(BACKUP, TARGET)
        print("已还原 core/indoor_route.py")


if __name__ == "__main__":
    sys.exit(main())
