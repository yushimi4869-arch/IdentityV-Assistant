# -*- coding: utf-8 -*-
"""「**配置加了但没读**」静默失效审计器（人工诊断工具，**不进 selftest**）。

━━ 为什么要有它 ━━
本项目已踩 **4 次**同一个坑：`config` 里加了键，但负责读它的 `__init__` 忘了读
⇒ 默认值恒定 ⇒ 行为永不触发 ⇒ **日志一行都不报**，看起来像"逻辑没生效"。
2026-10-04 那次最贵：`INDOOR_ROUTE.calib_probe_sec` 没接线 ⇒ 标定探针只按一个
tick ⇒ **室内标定 141 次 0 成功**，而日志误诊成"玩家标记未跟手"。

━━ 口径（很重要，别当铁证）━━
本工具做的是**静态筛选**：扫全项目 `.py`，找「config 定义了、但源码里
**完全没出现该键名字面量**」的键。它是**候选生成器**：
  · 模块若用 `getattr(cfg, k)` / `cfg[k]` 动态取用 ⇒ **会误报**
  · 键被拼接/常量化 ⇒ **会误报**
⇒ 报出来的每一项都要**人工确认**（grep 一次就知道真假），确认后才动手。
反过来，它**抓不到**「读了但读错地方/读了没用」，那要靠**接线钉子**（见
`tools/test_indoor_route.py::CalibProbeSecTests` 的 ① 组）。

用法：
    python tools/cfg_audit.py            # 扫全部 config 段
    python tools/cfg_audit.py INDOOR_ROUTE ENTRY_NODE   # 只扫指定段
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

#: 这些段不参与审计（非"配置字典"，或由外部进程读取）
SKIP_SECTIONS = set()

#: 扫描时跳过的目录（样本/日志/工具产出里常有同名键，会造成假阴性）
SKIP_DIRS = {".git", "__pycache__", "logs", "pngshots", "mobshots", "shots",
             "templates", "docs", ".tmp_selftest", ".tmp_test", ".probe_out"}

KEY_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def section_keys(cfg, section):
    d = getattr(cfg, section, None)
    if not isinstance(d, dict):
        return []
    return [k for k in d if isinstance(k, str) and KEY_RE.match(k)]


def project_sources():
    """收集全项目 `.py` 源码文本（跳过样本/日志目录）。"""
    blobs = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            try:
                blobs.append((os.path.relpath(p, ROOT).replace("\\", "/"),
                              open(p, encoding="utf-8", errors="replace").read()))
            except Exception:
                pass
    return blobs


def main(argv):
    import config
    sections = [s for s in dir(config)
                if s.isupper() and isinstance(getattr(config, s, None), dict)]
    if argv:
        sections = [s for s in argv if s in sections]
    sections = sorted(s for s in sections if s not in SKIP_SECTIONS)

    srcs = project_sources()
    # config.py 里 `键名=值` 的定义**不算引用**，否则每个键都自我命中
    srcs = [(p, b) for p, b in srcs if p != "config.py"]
    print("=== 「配置加了但没读」静默失效审计 ===")
    print("扫描 %d 个 config 段 / %d 个 .py 源文件\n" % (len(sections), len(srcs)))

    total = 0
    for section in sections:
        ks = section_keys(config, section)
        if not ks:
            continue
        suspects = []
        for k in ks:
            pats = ('"%s"' % k, "'%s'" % k)
            # ★ 2026-10-20 晚班修复：原 genexpr 引用了未定义的 `pat`（pats 构造
            #   后从未使用）⇒ 工具自建立起一跑就 NameError。键命中 = 两种引号
            #   字面量任一出现在任一源文件。
            if not any(p in b for p in pats for _, b in srcs):
                suspects.append(k)
        flag = "⚠️ " if suspects else "  "
        print("%s%-18s 键 %3d  未见引用 %2d" % (flag, section, len(ks), len(suspects)))
        for k in suspects:
            print("      ↳ 候选：%s.%s" % (section, k))
        total += len(suspects)
    print("")
    print("候选合计：%d 个 —— **逐个人工确认**（grep 键名；动态取用/常量化会误报）" % total)
    print("确认为真的处理原则：补 `__init__` 读取 + **接线钉子**（防复发），同一次提交。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
