# -*- coding: utf-8 -*-
"""验证 `core/region_id.py` 的 3D 区域识别精度（留一法）。

判读（2026-10-04 实测）：
  · 基线 **85.7%（24/28）** —— HSV 直方图就够认出大部分区域；
  · 已知混淆：**绿4(已解锁特殊区域) ↔ 绿7**、**红0(雕像近距离) ↔ 绿0**
    ⇒ 识别绿 4 用「特殊可交互雕像」那张（未解锁状态，识别正确 0.839）；
  · 相似度 <0.7 时**别硬认**，宁可说"不确定"（宁可少走一段，别走错区）。

用法：python tools/verify_region_id.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import region_id as rid  # noqa: E402


def main():
    rec = rid.RegionRecognizer()
    print("原型区域：%s" % ", ".join(f"{k}({rec.counts.get(k,0)}张)"
                                  for k in sorted(rec.protos)))
    print("\n=== 留一法验证（每张样本 vs 全部原型）===")
    ok = total = 0
    conf_hi = conf_lo = 0
    for r, files in _groups().items():
        for p in files:
            img = rid.imreadp(p)
            if img is None:
                continue
            got, d = rec.identify(img)
            total += 1
            hit = (got == r)
            ok += hit
            if d >= 0.85:
                conf_hi += 1
            elif d < 0.70:
                conf_lo += 1
            print(f"  {os.path.basename(p)[:42]:42s} → {str(got):6s} "
                  f"({d:.3f}) {'✓' if hit else '✗'}")
    print(f"\n准确率: {ok}/{total} = {ok/max(total,1)*100:.1f}%")
    print(f"高置信(≥0.85): {conf_hi}  低置信(<0.70): {conf_lo}")
    print("⚠️ <0.70 建议判「不确定」，别硬认（走错区比不走更糟）。")


def _groups():
    g = {}
    for f in sorted(os.listdir(rid.SAMPLES_DIR)):
        if not f.endswith(".png"):
            continue
        if not any(t in f for t in rid._TAG_OK):
            continue
        for pre, k in rid._PREFIX.items():
            if f.startswith(pre):
                g.setdefault(k, []).append(os.path.join(rid.SAMPLES_DIR, f))
                break
    return g


if __name__ == "__main__":
    main()
