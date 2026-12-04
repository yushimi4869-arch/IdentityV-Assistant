# -*- coding: utf-8 -*-
"""一次性诊断：`logs/viewfix4/` 真机复测帧的**逐对差异 + 金盘几何**。

回答两件事：
  ① 「全览 ⇄ 我的位置」在活局里到底改了多少像素（给 `probe_viewfix4.CHANGED_PX` 定阈值）；
  ② 同一视图（myloc）在**不同缩放**下，盘面积能差多少（证明面积带判的不是视图）。
"""
import hashlib
import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

from core import hud

ORDER = ["01_initial", "02_tap_fullview", "03_tap_mylocation", "04_tap_fullview_again"]
NOTE = {"01_initial": "开图首拍（应 myloc/缩放最大）",
        "02_tap_fullview": "点「全览」后",
        "03_tap_mylocation": "点「我的位置」后（**假阳现场**）",
        "04_tap_fullview_again": "再点「全览」后"}


def load(tag):
    p = os.path.join("logs", "viewfix4", "%s.png" % tag)
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR) \
        if os.path.exists(p) else None


def main():
    imgs = {t: load(t) for t in ORDER}
    x1, y1, x2, y2 = hud.MAP_PANEL
    reader = hud.MapReader()

    print("=== 各帧：view() + 最佳金盘 + 面板区指纹 ===")
    for t in ORDER:
        img = imgs[t]
        if img is None:
            print("  %-22s ✗ 缺帧" % t)
            continue
        panel = img[y1:y2, x1:x2]
        fp = hashlib.md5(panel.tobytes()).hexdigest()[:12]
        v = reader.view(img)
        best = None
        for rec in reader._gold_blobs(img):
            if any(reader._in_band(rec, b) for b in hud.MAP_PLAYER_BANDS.values()):
                k = (rec["white"], rec["area"])
                if best is None or k > best[0]:
                    bands = [n for n, b in hud.MAP_PLAYER_BANDS.items()
                             if reader._in_band(rec, b)]
                    best = (k, rec, bands)
        g = ("area=%-4d center=(%d,%d) → %s"
             % (best[1]["area"], best[1]["center"][0], best[1]["center"][1], best[2])) \
            if best else "无候选落带"
        print("  %-22s view=%-9s panel=%s  %s" % (t, v, fp, g))
        print("  %-22s   %s" % ("", NOTE[t]))

    print()
    print("=== 逐对差异（面板区内 |Δ|>10 的像素数 + bbox）===")
    for a, b in itertools.combinations(ORDER, 2):
        ia, ib = imgs[a], imgs[b]
        if ia is None or ib is None:
            continue
        d = np.abs(ia[y1:y2, x1:x2].astype(np.int16) -
                   ib[y1:y2, x1:x2].astype(np.int16)).max(axis=2)
        ys, xs = np.where(d > 10)
        fp_same = hashlib.md5(ia[y1:y2, x1:x2].tobytes()).hexdigest() == \
            hashlib.md5(ib[y1:y2, x1:x2].tobytes()).hexdigest()
        if len(xs) == 0:
            print("  %-22s vs %-22s  完全相同 ✓" % (a, b))
            continue
        print("  %-22s vs %-22s  %7d px   bbox x[%d..%d] y[%d..%d]   面板指纹相同=%s"
              % (a, b, len(xs), xs.min() + x1, xs.max() + x1,
                 ys.min() + y1, ys.max() + y1, fp_same))

    print()
    print("=== 读法 ===")
    print("  · 01 与 03 **都是 myloc**（盘心同为 (1086,539)）但面积 502 vs 87")
    print("    ⇒ 差异来自**缩放被继承**，不是视图不同 ⇒ 面积带判的不是视图。")
    print("  · 02 与 04 指纹相同 ⇒ 「全览」是**幂等**的稳定态。")


if __name__ == "__main__":
    main()
