# -*- coding: utf-8 -*-
"""词表消融：用**已落盘的 OCR 文本**比较几套物件名词表，零重跑。

`logs/scan/scan_pad_tune.json` 里已经存了所有"闸开帧 × 5 档 padding"的
OCR 原始文本（110 行）⇒ 换词表不必再跑 OCR，直接对文本重判即可。

要回答的问题（来自真实误判）：
  * `多次试验总结出的固定刷新点/固定刷木箱&瓷瓶点2.png` 的提示是
    「有些陈旧的**木箱**」，OCR 读成「有些陈旧的**术箱**」（木→术 形近误识）
    ⇒ 现词表判**漏**。加"单字特征词"（箱/柜/瓶/镜/桶…）能不能救回来？
  * 加单字会不会把**非扫描场景**的蓝白 UI 文本（「背包已满」「可拾取」「道具」
    「合计金额」「346/1000」「H拾取全部」）误判成真？

输出：每套词表的（真阳 / 假阳 / 漏检）清单，并 dump 出全部参与判定的文本供复核。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAD = os.path.join(ROOT, "logs", "scan", "scan_pad_tune.json")
OUT = os.path.join(ROOT, "logs", "scan", "scan_vocab.json")

# 「扫描（Q键）样本」= 真阳目录；其余 = 不该判真的目录
POS_DIR = "扫描（Q键）样本"
# 该目录里唯一"确实按了 Q 但没扫到东西"的帧
POS_NEG_FILES = ("未扫描状态.png",)

NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")

# 三套词表：从"最保守（现役）"到"最激进（单字特征）"
VOCABS = {
    "V0_现役_词组": ("木箱", "瓷瓶", "柜子", "箱子", "宝箱", "容器", "梳妆", "汤勺",
                 "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "书", "椅子", "画",
                 "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛", "瓶"),
    "V1_词组+形近变体": ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱",
                    "容器", "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言",
                    "钟", "椅子", "银器", "餐具", "烛台", "摆件", "古玩", "藏品"),
    "V2_单字特征": ("箱", "柜", "瓶", "镜", "桶", "钟", "坛", "瓮", "罐", "灯",
                "梳妆", "瓷", "秘言", "容器", "宝箱", "烛台", "摆件", "藏品"),
}


def verdict(texts, words):
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False, "否决词"
    hit = [k for k in words if k in blob]
    return bool(hit), ("命中 " + "/".join(hit) if hit else "未命中")


def main() -> int:
    rows = json.load(open(PAD, encoding="utf-8"))
    keep = [r for r in rows if (r["padl"], r["padu"]) == (30, 14)]
    print(f"参与判定 {len(keep)} 行（pad=30/14 档，来自 {len(rows)} 行）\n")

    report = {}
    for name, words in VOCABS.items():
        tp, fp, fn = [], [], []
        for r in keep:
            pos = (r["dir"] == POS_DIR and r["file"] not in POS_NEG_FILES)
            ok, why = verdict(r["texts"], words)
            if pos and ok:
                tp.append(r)
            elif pos and not ok:
                fn.append((r, why))
            elif (not pos) and ok:
                fp.append((r, why))
        report[name] = dict(tp=len(tp), fp=len(fp), fn=len(fn))
        print(f"== {name}  真阳 {len(tp)}  假阳 {len(fp)}  漏检 {len(fn)}")
        for r in tp:
            print(f"     ✔ {r['file'][:34]:<34} {r['texts']}")
        for r, why in fn:
            print(f"     ✗漏 {r['file'][:34]:<34} {r['texts']}  ({why})")
        for r, why in fp:
            print(f"     ⚠假阳 {r['dir'][:10]}/{r['file'][:30]:<30} {r['texts']}  ({why})")
        print()

    json.dump(report, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
