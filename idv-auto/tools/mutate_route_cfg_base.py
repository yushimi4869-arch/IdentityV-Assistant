# -*- coding: utf-8 -*-
"""变异测试：把 `route()` 的"config 基底合并"删掉（回到真因形态）⇒ 钉子必须红。

变异 = `IndoorRoute(cfg=base, ...)` 改回 `IndoorRoute(cfg=cfg, ...)`。
"""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "core", "indoor_route.py")
PY = sys.executable


def main():
    raw = open(TARGET, encoding="utf-8").read()
    backup = raw + ""
    mut = raw.replace("        _ROUTE = IndoorRoute(cfg=base, log=log)",
                      "        _ROUTE = IndoorRoute(cfg=cfg, log=log)  # MUTANT")
    if mut == raw:
        print("变异点没找到（代码形态变了？）⇒ 退出不改文件")
        return 1
    try:
        open(TARGET, "w", encoding="utf-8", newline="").write(mut)
        print("已注入变异：IndoorRoute(cfg=cfg) —— 真因形态（无 config 基底）")
        r = subprocess.run([PY, "-m", "unittest", "test_indoor_route.RouteSingletonCfgTests",
                            "-v"], cwd=os.path.join(ROOT, "tools"),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        red = r.returncode != 0 and ("FAIL" in out or "AssertionError" in out)
        print(out[-800:])
        print("\n=== 判定 ===")
        if red:
            print("✅ MUTANT-DETECTED：变异后钉子变红（钉子有效）")
            return 0
        print("❌ 钉子没抓住变异（钉子失效，必须修）")
        return 1
    finally:
        open(TARGET, "w", encoding="utf-8", newline="").write(backup)
        print("已恢复原文件")


if __name__ == "__main__":
    sys.exit(main())
