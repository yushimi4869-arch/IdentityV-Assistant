# -*- coding: utf-8 -*-
"""把「总价值」判据做成**窄带**：只读 x∈[790,1110] y∈[820,885] 那一小块。

为什么值得单独做一次（成本账）：
    真机定稿判据 = 底部出现「总价值」。但当前实现读的是**整条 1920×95 的底部带**，
    用 `OCR_PANEL` 放大 2 倍 ⇒ **中位 ~390ms / 次**，而按 Q 是 1Hz
    ⇒ OCR 占掉了 40% 的墙钟时间，采样节奏被拖到 1.3s/次。
    真机实测「总价值：」的精确位置是 **x∈[845,953] y∈[835,870]**（4 个字，约 108×35）
    ⇒ 截这一小块**不用放大**就该读得出，且 det 输入尺寸小很多。

本脚本在**已存的命中帧**上离线对比四种 ROI/缩放的「速度 × 命中率」，
不需要真机（零风险），选出最省的组合后再回真机确认。

用法：
    python tools/scan_roi_tune.py
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import hud                         # noqa: E402

OUT = os.path.join(config.LOG_DIR, "scan")
SRC = os.path.join(OUT, "ui_live")
KEY = "总价值"

# (名称, 裁剪框, 放大倍数)  —— 全屏底部带作基准，其余是逐渐收窄的候选
ROIS = [
    ("基准 整条底部带 x2", (0, 795, 1920, 905), 2),
    ("半带 x2", (600, 795, 1400, 905), 2),
    ("窄带 x1", (790, 820, 1110, 885), 1),
    ("窄带 x2", (790, 820, 1110, 885), 2),
    ("最窄 x1", (830, 825, 1000, 880), 1),
    ("最窄 x2", (830, 825, 1000, 880), 2),
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def main() -> int:
    files = sorted(glob.glob(os.path.join(SRC, "*.png")))
    if not files:
        print(f"⚠️ {SRC} 里没有命中帧，先在真机跑一次 `scan_ui_probe.py --save`")
        return 1
    imgs = [(os.path.basename(f), imread_u(f)) for f in files[:30]]
    print(f"用 {len(imgs)} 张真机**命中帧**离线对比（这些帧都应有「总价值」）\n")

    ocr = hud.get_ocr(hud.OCR_PANEL)
    rows = []
    for name, (x0, y0, x1, y1), sc in ROIS:
        ms, hit, texts_all = [], 0, {}
        for _, img in imgs:
            c = np.ascontiguousarray(img[y0:y1, x0:x1])
            if sc != 1:
                c = cv2.resize(c, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
            t = time.perf_counter()
            res, _ = ocr(c)
            ms.append((time.perf_counter() - t) * 1000)
            tx = [z for _, z, _ in (res or [])]
            for z in tx:
                texts_all[z] = texts_all.get(z, 0) + 1
            if any(KEY in z for z in tx):
                hit += 1
        rows.append(dict(name=name, roi=[x0, y0, x1, y1], scale=sc,
                         hit=hit, n=len(imgs),
                         med=round(float(np.median(ms)), 1),
                         mx=round(max(ms), 1),
                         texts=texts_all))
        print(f"{name:<22} 命中 {hit:>2}/{len(imgs)} ｜ 中位 {np.median(ms):>6.1f}ms "
              f"最大 {max(ms):>6.1f}ms ｜ 读到 {texts_all}")

    print("\n" + "=" * 90)
    base = rows[0]["med"]
    print(f"{'方案':<24}{'命中率':>10}{'中位ms':>9}{'相对基准':>10}")
    for r in rows:
        print(f"{r['name']:<24}{r['hit']}/{r['n']:>7}{r['med']:>9.1f}"
              f"{base/r['med']:>9.1f}×")
    # 满分命中里**最快**的那个：max 是按 ms 取最大 —— 要的是最小，用 min
    full = [r for r in rows if r["hit"] == r["n"]]
    best = min(full, key=lambda r: r["med"], default=None)
    if best:
        print(f"\n★ 命中率满分里最快的一个：**{best['name']}** "
              f"（{best['med']}ms，比基准快 {base/best['med']:.1f} 倍）")
        print("  ⇒ 生产判据用这个 ROI 即可；回真机确认一次再落地。")
        print(f"  ⚠️ 但注意它是否还读得出**数值**（判据要的是'出现'，"
              f"数值只作诊断）：{best['texts']}")
    json.dump(rows, open(os.path.join(OUT, "roi_tune.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'roi_tune.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
