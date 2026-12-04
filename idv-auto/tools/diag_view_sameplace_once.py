# -*- coding: utf-8 -*-
"""一次性判定：`viewfix4/03`（view() 报 fullview 的那帧）**真身**是什么？

════════════════════════════════════════════════════════════════
假设
════════════════════════════════════════════════════════════════
`probe_viewfix4 --tap` 在**同一地点**（只点视图按钮、不发移动）拍了 4 帧：

    01_initial        view()=myloc     金盘 area=502  center=(1086,539)
    02_tap_fullview   view()=fullview  金盘 area=81   center=(1066,799)
    03_tap_mylocation view()=fullview  金盘 area=87   center=(1086,539)   ← 争议帧
    04_tap_fullview   view()=fullview  金盘 area=81   center=(1066,799)   （与 02 逐像素同）

两种假设：
  **H1（视图回退了）**：03 真身是 **myloc**，只是**缩放被继承**（area 502→87）
      ⇒ 则 01 与 03 = **同一视图、同一地点、只差缩放** ⇒ 01 按 k=√(87/502)≈0.416
        缩放后应与 03 **高度相关**（纯缩放变换）。
  **H2（还是 fullview、只是缩放不同）**：03 真身在 fullview 模式下另一缩放倍率
      ⇒ 则 01(myloc) 与 03 是**两种不同视图**（一个显示全图、一个相机跟随）
        ⇒ 任何缩放都对不上（内容布局根本不同）。

判定方法：在 k∈[0.2, 1.0] 上滑窗，把 01 的面板缩放到 03 的尺寸后做
**归一化互相关**（去均值、去增益），取最佳 k 与其相关值。
  · 相关值高（≳0.5）且 k 接近 √(area 比) ⇒ **H1 成立**（同视图，纯缩放）
  · 相关值低 ⇒ H2

用法：python tools/diag_view_sameplace_once.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud

D = "logs/viewfix4"
FRAMES = ["01_initial.png", "02_tap_fullview.png",
          "03_tap_mylocation.png", "04_tap_fullview_again.png"]


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def panel(path):
    img = load(os.path.join(D, path))
    if img is None:
        return None
    x1, y1, x2, y2 = hud.MAP_PANEL
    g = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return g.astype(np.float32)


def ncc(a, b):
    """归一化互相关（去均值）—— 对亮度/增益不敏感，只看**结构**是否一致。"""
    a = a - a.mean()
    b = b - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-9 else 0.0


def fit_scale(src, dst, pad=0.35):
    """把 `src`（面板灰度）按倍率 k 缩放后与 `dst` 比，返回 (最佳 k, 该 k 的 ncc)。

    只取**中心区**比 —— 缩放会改变边缘内容，中心最稳。
    """
    h, w = dst.shape
    cx0, cy0 = int(w * pad), int(h * pad)
    cx1, cy1 = int(w * (1 - pad)), int(h * (1 - pad))
    center_d = dst[cy0:cy1, cx0:cx1]
    best = (None, -1.0)
    for k in np.arange(0.20, 1.001, 0.02):
        # 把 src 缩放到 (h/k?)  —— 直接按 k 缩放 src 的**中心区**再比
        sh, sw = src.shape
        # 取 src 中心、大小 = 目标中心区 / k 的窗口
        win_w = int(center_d.shape[1] / k)
        win_h = int(center_d.shape[0] / k)
        if win_w < 8 or win_h < 8 or win_w > sw or win_h > sh:
            continue
        sx0 = (sw - win_w) // 2
        sy0 = (sh - win_h) // 2
        crop = src[sy0:sy0 + win_h, sx0:sx0 + win_w]
        crop_r = cv2.resize(crop, (center_d.shape[1], center_d.shape[0]),
                            interpolation=cv2.INTER_AREA)
        v = abs(ncc(crop_r, center_d))
        if v > best[1]:
            best = (float(k), v)
    return best


def main():
    ps = {}
    for f in FRAMES:
        p = panel(f)
        if p is None:
            print("缺帧 %s" % f)
            return 1
        ps[f] = p

    print("=" * 66)
    print("判定 viewfix4/03 的真身（H1=同视图纯缩放 / H2=不同视图）")
    print("=" * 66)
    print()
    print("先看几个已知对的对照（用来确认本方法有效）：")
    print("  02 vs 04 应≈1.0（逐像素同）；01 vs 02 应较低（两种视图）")
    for a, b in (("02_tap_fullview.png", "04_tap_fullview_again.png"),
                 ("01_initial.png", "02_tap_fullview.png")):
        k, v = fit_scale(ps[a], ps[b])
        print("  %-24s vs %-24s  ncc=%.3f @k=%s" % (a, b, v, k))

    print()
    print("★ 关键：01(myloc,area502) vs 03(争议,area87)")
    k1, v1 = fit_scale(ps["01_initial.png"], ps["03_tap_mylocation.png"])
    print("  最佳 ncc = %.3f @ k = %s" % (v1, k1))
    # 面积比推出的期望缩放
    k_exp = float(np.sqrt(87.0 / 502.0))
    print("  面积比推出的期望 k = √(87/502) = %.3f" % k_exp)

    print()
    print("★ 再对照：02(fullview) vs 03(争议)")
    k2, v2 = fit_scale(ps["02_tap_fullview.png"], ps["03_tap_mylocation.png"])
    print("  最佳 ncc = %.3f @ k = %s" % (v2, k2))

    print()
    print("★ 以及：01(myloc) vs 02(fullview) 的基线（两种视图，应低）")
    k3, v3 = fit_scale(ps["01_initial.png"], ps["02_tap_fullview.png"])
    print("  最佳 ncc = %.3f @ k = %s" % (v3, k3))

    print()
    print("=" * 66)
    if v1 > 0.5 and v1 > v2 + 0.15:
        print("⇒ **H1 成立**：03 与 01 同视图（纯缩放），即 03 真身是 **myloc**")
        print("   ⇒ `view()` 对 03 报 fullview 是**假阳**（真因 B 的判据缺陷确证）")
        print("   ⇒ 修法方向：**开图后无条件重切「全览」**（不依赖 view()）")
    elif v2 > 0.5 and v2 > v1 + 0.15:
        print("⇒ **H2 成立**：03 与 02 同视图（fullview 的另一缩放）")
        print("   ⇒ 则读数 (1086,539) 是**有效全览坐标**，但**缩放与路点源图不同**")
        print("   ⇒ 修法方向：同样要**开图后重切「全览」**（把它拉回路点源图的缩放）")
    else:
        print("⇒ 两者都不高（v01=%.3f v02=%.3f）⇒ 03 既不匹配 01 也不匹配 02" % (v1, v2))
        print("   需人工看帧判定（logs/viewfix4/03_tap_mylocation.png）")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
