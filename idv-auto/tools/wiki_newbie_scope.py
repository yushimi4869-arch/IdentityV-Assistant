# -*- coding: utf-8 -*-
"""按「新手难度 + 单人生存者」筛出 wiki 素材里**真正会用到**的那一份。

背景：`docs/wiki/data/*.json` 是 wiki 全量。但本自动化只跑
**厄运之女-新手 / 单人生存者**（`README.md`），而 wiki 里大量条目是噩梦/监管者/
联动限时内容 —— 混在一起查表容易把「不会出现的东西」当成会出现的。

本脚本把全量 JSON 过滤/汇总成 `docs/wiki/data/newbie_solo.json`，
并顺带算几个自动化直接要用的量：
  · `mobs`       —— 新手难度会刷的异象
  · `containers` —— 新手难度的容器与产出品质下限（`加页手记地图组件` 页）
  · `loot_pool`  —— 上锁的古董柜子的产出池与期望价值（用于估算「几箱够 15000」）
  · `narration`  —— 新手难度叙事手法「无」（`厄运之女（地图）` 页，原文）

用法：
    python tools/wiki_newbie_scope.py             # 写 newbie_solo.json
    python tools/wiki_newbie_scope.py --print     # 打到屏幕
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "wiki" / "data"

DIFFICULTY = "厄运之女-新手"

# `加页手记地图组件` 页原文（2026-10-01 抓取）：容器 × 出现地图 × 产出品质下限
CONTAINERS = [
    {"名称": "上锁的古董柜子", "出现地图": "所有地图", "保底品质": "奇珍",
     "备注": "似乎无法产出缪斯的秘密和厄运的馈赠"},
    {"名称": "有些陈旧的木箱", "出现地图": "所有地图", "保底品质": "独特",
     "备注": "似乎无法产出缪斯的秘密、添页、厄运的馈赠、破裂木板和旧衣架"},
    {"名称": "小瓷瓶", "出现地图": "所有地图", "保底品质": "独特（有概率）",
     "备注": "似乎无法产出缪斯的秘密、添页、厄运的馈赠、破裂木板和旧衣架"},
    {"名称": "上锁的精致柜子", "出现地图": "厄运之女-困难、厄运之女-噩梦", "保底品质": "稀世"},
    {"名称": "秘言箱", "出现地图": "厄运之女-简单及以上", "保底品质": "合成"},
    {"名称": "《厄运之女》", "出现地图": "厄运之女-噩梦", "保底品质": "稀世"},
    {"名称": "壁龛", "出现地图": "厄运之女-噩梦", "保底品质": "独特（有概率）"},
    {"名称": "祭坛", "出现地图": "厄运之女-噩梦", "保底品质": "—"},
]

# `厄运之女（地图）` 页「新手」页签原文
NEWBIE_PAGE = {
    "刷新地图": "厄运之女-新手",
    "上锁的古董柜子": 2,
    "秘言箱": 0,                 # 原文「更多信息」里没有列秘言箱 ⇒ 新手不刷
    "叙事手法": "无",             # 原文：叙事手法：无
    "预估物资收益": 15000,        # 原文：预估物资收益 15000 墨迹
    "进入消耗": None,             # 原文新手页签**没有**「进入需消耗」一行（其他难度都有）
    "辞章池": ["瓶装幽火", "黄金残页", "茶壶", "银质的忒耳普西科瑞的雕像",
               "银质的夜莺烛台", "很大的油画", "幽灵水晶"],
}

# `厄运之女（地图）#物品掉落概率` 页「新手」行原文
DROP_RATES = {
    "小瓷瓶": {"蓝色": 0.40, "紫色": None, "金色": None},
    "有些陈旧的木箱": {"蓝色": 0.99, "紫色": 0.01, "金色": None},
    "上锁的古董柜子": {"蓝色": None, "紫色": 0.999, "金色": 0.001},
}


def expected_container_value() -> dict:
    """按 保底品质 算「开一个古董柜子」的期望价值（wiki 概率 × 辞章价值均值）。

    ⚠️ 只统计**常规**辞章：故宫观唐联动的 5 件是**限时**的（2026-09-30~10-22），
       混进均值会让"期望产出"随联动上下跳，不适合当工程参考。
    """
    items = json.loads((DATA / "items.json").read_text(encoding="utf-8"))
    regular = [x for x in items if not x.get("联动")]
    # 古董柜子：99.9% 紫色(奇珍) / 0.1% 金色(稀世)；排除页面注明不出产的
    qi = [int(x["价值"]) for x in regular
          if x["品质"] == "奇珍" and x["名称"] not in ("缪斯的秘密", "厄运的馈赠", "添页")]
    xi = [int(x["价值"]) for x in regular if x["品质"] == "稀世"]
    ev = 0.999 * (sum(qi) / len(qi)) + 0.001 * (sum(xi) / len(xi))
    return {
        "奇珍池件数": len(qi),
        "奇珍均值": round(sum(qi) / len(qi), 1),
        "稀世池件数": len(xi),
        "稀世均值": round(sum(xi) / len(xi), 1),
        "古董柜子期望价值": round(ev, 1),
        "覆盖_15000_需要几箱": round(15000 / ev, 2),
        "覆盖_16000_需要几箱": round(16000 / ev, 2),
    }


def collab_items(today: str = "2026-10-01") -> list[dict]:
    """把联动辞章按**当前是否生效**标注出来。

    `加页手记辞章` 页原文的两个联动窗口：
      · 盗墓笔记：**2026年7月16日维护后 - 2026年8月17日23点59分**（**已结束**）
      · 故宫观唐：**2026年9月30日维护后 - 2026年10月22日维护后**（抓取日进行中）
    两联动都注明会出现在**新手、简单、普通、困难**难度的【厄运之女】地图上。
    ⚠️ wiki **没给**它们在新手难度下从哪个容器出、概率多少 —— 别猜。
    """
    items = json.loads((DATA / "items.json").read_text(encoding="utf-8"))
    out = []
    for x in items:
        if not x.get("联动"):
            continue
        window = x.get("联动限时", "")
        end = window.split("-")[-1].strip()
        active = None
        if "2026年10月22日" in end:
            active = True
        elif "2026年8月17日" in end:
            active = False
        out.append({"名称": x["名称"], "品质": x["品质"], "重量": x["重量"],
                    "价值": int(x["价值"]), "联动": x["联动"], "联动限时": window,
                    "当前生效": active, "具体描述": x.get("具体描述")})
    out.sort(key=lambda d: (not d["当前生效"], -d["价值"]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="筛新手难度单人会用到的素材")
    ap.add_argument("--print", dest="show", action="store_true")
    a = ap.parse_args()

    items = json.loads((DATA / "items.json").read_text(encoding="utf-8"))
    mobs = json.loads((DATA / "mobs.json").read_text(encoding="utf-8"))
    tools = json.loads((DATA / "tools.json").read_text(encoding="utf-8"))

    newbie_mobs = [m for m in mobs if "新手" in (m.get("刷新地图") or "")]
    collab = collab_items()
    out = {
        "_note": "由 tools/wiki_newbie_scope.py 生成；只覆盖「厄运之女-新手 / 单人生存者」。",
        "_source": "docs/wiki/raw/（tools/wiki_dump.py 抓取的 BWIKI 原文）",
        "_caveat": ("wiki 数值为 BWIKI 编辑组测试推测，非官方数据；"
                    "联动辞章随活动上下线，写进常量前必须真机复核。"),
        "抓取日期": "2026-10-01",
        "地图": NEWBIE_PAGE,
        "掉落概率": DROP_RATES,
        "容器": CONTAINERS,
        "异象_新手": [
            {"名称": m["名称"], "难度": m.get("难度"), "血量": m.get("异象血量"),
             "伤害": m.get("异象伤害"), "行为逻辑": m.get("行为逻辑"),
             "淘汰记录": m.get("淘汰记录")}
            for m in sorted(newbie_mobs, key=lambda x: int(x.get("难度") or 0))
        ],
        "辞章_全量": items,
        "道具_全量": tools,
        "联动辞章": collab,
        "期望产出": expected_container_value(),
    }

    if a.show:
        print(json.dumps({k: v for k, v in out.items() if not k.startswith("_")},
                         ensure_ascii=False, indent=2)[:4000])
        return 0

    p = DATA / "newbie_solo.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    print(f"→ {p.relative_to(ROOT)}（{p.stat().st_size} 字节）")
    print(f"   新手难度异象 {len(out['异象_新手'])} 个："
          + "、".join(m["名称"] for m in out["异象_新手"]))
    ev = out["期望产出"]
    print(f"   古董柜子期望 {ev['古董柜子期望价值']} 墨迹（奇珍池 {ev['奇珍池件数']} 件均值 "
          f"{ev['奇珍均值']}）⇒ 覆盖 16000 约需 {ev['覆盖_16000_需要几箱']} 箱（新手图只有 2 个）")
    act = [x for x in collab if x["当前生效"]]
    inact = [x for x in collab if not x["当前生效"]]
    print(f"   联动辞章：当前生效 {len(act)} 件 / 已结束 {len(inact)} 件")
    print("     生效：" + "、".join(f"{x['名称']}({x['价值']})" for x in act))
    print("     过期：" + "、".join(f"{x['名称']}({x['联动']})" for x in inact))
    return 0


if __name__ == "__main__":
    sys.exit(main())
