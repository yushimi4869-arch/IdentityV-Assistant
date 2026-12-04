# -*- coding: utf-8 -*-
"""从 `logs/scan/scan_ocr_probe.json` 汇总 Q 扫描提示的可读性与词表。

只读 JSON，不下新结论；输出一张按「是否含相机图标语义的物件名」分类的表。
"""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(HERE, "logs", "scan", "scan_ocr_probe.json")

# UI 噪音词（HUD 常驻元素），不算扫描提示
NOISE = re.compile(r"^(ESC|Ctrl|Shift|Tab|Alt|R|E|Q|C|Z|P|T|G|H|三H|100|\d+ms|"
                   r"倒计时|探索目标|0/15000|拾取列表|总价值|[\d:：]+|O|0)$")

KEY = re.compile(r"(木箱|瓷瓶|柜子|箱子|宝箱|容器|瓶|镜|灯具|酒|桶|書|书|钟|瓶)")


def main() -> int:
    rows = json.load(open(P, encoding="utf-8"))
    print(f"{'file':<34}{'全屏ms':>8}{'条目':>5}{'窄带ms':>8}  扫描提示（非 HUD 噪音的条目）")
    n_hit = 0
    for r in rows:
        hits = []
        for it in r["items"]:
            t = it["txt"].strip()
            if NOISE.match(t) or len(t) < 2:
                continue
            # 屏幕中部（y<800）的文字才算世界内提示；底部是 HUD
            if it["y"] > 800:
                continue
            hits.append(it)
        if hits:
            n_hit += 1
        txt = " ｜ ".join(f"({h['x']},{h['y']}) 「{h['txt']}」{h['score']:.2f}" for h in hits)
        print(f"{r['file']:<34}{r['ms_full']:>8.0f}{r['n']:>5}{r.get('ms_band', -1):>8.0f}  {txt}")
        if "band_items" in r:
            print(f"{'':<34}{'':>8}{'':>5}{'':>8}    窄带读到: {r['band_items']}")
    print(f"\n有世界内文字的样本: {n_hit}/{len(rows)}")

    allt = []
    for r in rows:
        for it in r["items"]:
            t = it["txt"].strip()
            if not NOISE.match(t) and len(t) >= 2 and it["y"] <= 800:
                allt.append(t)
    print("\n世界内文字全集（去重）:", sorted(set(allt)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
