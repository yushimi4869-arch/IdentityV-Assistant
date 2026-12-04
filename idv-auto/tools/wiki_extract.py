# -*- coding: utf-8 -*-
"""把 `docs/wiki/raw/*.wiki` 里的 SMW 模板解析成结构化 JSON，供脚本/人直接查表。

输入：`docs/wiki/raw/*.wiki`（由 `tools/wiki_dump.py fetch` 落盘）
输出：`docs/wiki/data/`
  · items.json     辞章（44 件）：品质 / 重量 / 价值 / 特殊效果
  · mobs.json      异象（19 个）：血量 / 伤害 / 刷新难度 / 行为逻辑
  · tools.json     道具（13 件）：价格 / 耐久 / 伤害
  · roles.json     职业与角色（5 个）：主动 / 被动技能
  · skills.json    辅助技能（3 个）
  · narrations.json 叙事手法（12 种）：游戏内效果
  · map_eyun.md    厄运之女地图的分难度参数（手工整理，见本文件 MAP_NOTES）

用法：
    python tools/wiki_extract.py            # 解析并写 JSON
    python tools/wiki_extract.py --check    # 只统计，不写盘

注意：
- 本脚本只读 `raw/`、只写 `data/`；不碰仓库源码。
- 一律 UTF-8 + LF 写盘（`newline="\\n"`），避免 Windows 把 LF 变 CRLF。
- **不是权威数据**：wiki 数值为 BWIKI 编辑组测试推测，页内多处自注"仅供参考"。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "docs" / "wiki" / "raw"
DATA = ROOT / "docs" / "wiki" / "data"

TEMPLATES = {
    "辞章": ("加页手记辞章", "items.json"),
    "异象": ("加页手记异象", "mobs.json"),
    "道具": ("加页手记道具", "tools.json"),
    "职业与角色": ("加页手记职业与角色", "roles.json"),
    "辅助技能": ("加页手记辅助技能", "skills.json"),
    "叙事手法": ("加页手记叙事手法", "narrations.json"),
}

TAG_RE = re.compile(r"<[^>]+>")
INFO_RE = re.compile(r"\{\{#info:([^|}]*)(?:\|[^}]*)?\}\}")
LINK_RE = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]|]+)\]\]")


def clean(v: str) -> str:
    """把 wikitext 的值清成可读纯文本。"""
    v = v.strip()
    v = INFO_RE.sub(r"\1", v)
    v = v.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    v = TAG_RE.sub("", v)
    v = LINK_RE.sub(r"\1", v)
    v = v.replace("'''", "").replace("''", "")
    return v.strip()


def parse_template(text: str, tpl: str) -> dict | None:
    """从页面正文里抠出 `{{tpl |k=v ... }}` 的键值对（多行值用换行拼接）。"""
    m = re.search(r"\{\{" + re.escape(tpl) + r"\b(.*?)\n\}\}", text, re.S)
    if not m:
        return None
    body = m.group(1)
    out: dict[str, str] = {}
    key = None
    for line in body.splitlines():
        s = line.strip()
        if not s:
            continue
        km = re.match(r"^\|([^=]+)=(.*)$", s)
        if km:
            key = km.group(1).strip()
            out[key] = km.group(2)
        elif key:
            out[key] += "\n" + s          # 值的续行
    return {k: clean(v) for k, v in out.items()}


def load_all() -> dict[str, list[dict]]:
    res: dict[str, list[dict]] = {k: [] for k in TEMPLATES}
    pages: dict[str, str] = {}
    for path in sorted(RAW.glob("*.wiki")):
        text = path.read_text(encoding="utf-8")
        for label, (tpl, _) in TEMPLATES.items():
            d = parse_template(text, tpl)
            if d and d.get("名称"):
                d["_page"] = path.name
                res[label].append(d)
                pages.setdefault(label, "")
    # 辞章按价值降序，异象按难度降序，便于肉眼查表
    res["辞章"].sort(key=lambda d: -int(d.get("价值") or 0))
    res["异象"].sort(key=lambda d: (-int(d.get("难度") or 0), d["名称"]))
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="wiki 模板 → 结构化 JSON")
    ap.add_argument("--check", action="store_true", help="只统计不写盘")
    a = ap.parse_args()

    data = load_all()
    for k, v in data.items():
        print(f"{k}: {len(v)} 条")
    if a.check:
        return 0

    DATA.mkdir(parents=True, exist_ok=True)
    for label, (_, fname) in TEMPLATES.items():
        p = DATA / fname
        p.write_text(json.dumps(data[label], ensure_ascii=False, indent=2),
                     encoding="utf-8", newline="\n")
        print(f"  → {p.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
