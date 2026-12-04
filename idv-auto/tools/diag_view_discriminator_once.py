# -*- coding: utf-8 -*-
"""一次性诊断：找一个**单帧**就能区分「全览」/「我的位置」的判据。

════════════════════════════════════════════════════════════════
为什么（真因 B）
════════════════════════════════════════════════════════════════
`MapReader.view()` 现判据 = 玩家金盘的**面积带**（互斥两带）。真机实测证明它
判的是**地图缩放**、不是**视图模式**：

    帧                      view()      金盘 area   盘心
    viewfix4/01_initial     myloc       502        (1086,539)   ← myloc，缩放到最大
    viewfix4/02_tap_fullview fullview    81        (1066,799)   ← fullview ✅
    viewfix4/03_tap_mylocation ~~fullview~~ **87**  (1086,539)   ← 真身是 myloc ❌假阳
    viewfix4/04_tap_fullview fullview    81        (1066,799)   ← 同 02，逐像素相同

⇒ 03 与 01 **同为 myloc**（盘心都钉在 (1086,539)），面积却 502 vs 87
  —— 因为**切视图时缩放倍率被继承** ⇒ 面积带分不开。

本脚本**只读已存帧**（零输入），量若干候选特征，找**空档最宽**的那个：
  ① 金盘 area / short（已知：**分不开**，作为对照）
  ② 面板亮区**外接框**（fullview = 整张图缩放进面板、四周留黑；
     myloc = 放大后**被面板边缘裁切** ⇒ 外接框贴边）
  ③ 外接框是否**触到面板边界**（布尔，最省）
  ④ 面板亮度分位（fullview 有大片黑边 ⇒ 低分位更暗）

用法：python tools/diag_view_discriminator_once.py
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud

# 分组（**真身**由真机实测确定，见上面表格）
GROUPS = [
    ("myloc@大", ["logs/viewfix4/01_initial.png",
                  "logs/calib_20261002"]),
    ("myloc@小", ["logs/viewfix4/03_tap_mylocation.png",
                  "logs/viewfix4/cyc_02_我的位置图标.png",
                  "logs/viewfix4/cyc_04_我的位置图标.png"]),
    ("fullview", ["logs/viewfix4/02_tap_fullview.png",
                  "logs/viewfix4/04_tap_fullview_again.png",
                  "logs/viewfix4/tap_fullview_icon.png"]),
]
EXTRA = ["logs/route_guide/slot_random_路线指引V2.png"]


def load(p):
    if not os.path.exists(p):
        return None
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def expand(items):
    out = []
    for it in items:
        if os.path.isdir(it):
            out += sorted(glob.glob(os.path.join(it, "*.png")))
        elif os.path.exists(it):
            out.append(it)
    return out


def features(img, reader):
    """返回一帧的候选特征 dict（全部在 MAP_PANEL 内量）。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    panel = img[y1:y2, x1:x2]
    gray = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape

    # ---- ① 金盘 ----
    area = short = None
    pcx = pcy = None
    for rec in reader._gold_blobs(img):
        if any(reader._in_band(rec, b) for b in hud.MAP_PLAYER_BANDS.values()):
            area, short = rec["area"], rec["short"]
            pcx, pcy = rec["center"]
            break

    # ---- ② 亮区外接框（地图内容大概就是暗底上的亮区）----
    #   阈值用**相对**分位，避免依赖绝对亮度（不同局光照不同）
    thr = int(np.percentile(gray, 55))
    mask = (gray > thr).astype(np.uint8)
    #   去掉零星噪点：只留够大的连通域
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, 8)
    keep = np.zeros_like(mask)
    for k in range(1, n):
        if st[k, 4] >= 200:
            keep[lab == k] = 1
    ys, xs = np.where(keep > 0)
    if len(xs) == 0:
        bx0 = by0 = bx1 = by1 = -1
        touch = 0.0
    else:
        bx0, bx1, by0, by1 = xs.min(), xs.max(), ys.min(), ys.max()
        # 触边程度：外接框离面板边缘的最小距离（归一化）
        touch = min(bx0, by0, (w - 1) - bx1, (h - 1) - by1)

    return dict(area=area, short=short, pcx=pcx, pcy=pcy,
                bbox=(bx0, by0, bx1, by1),
                box_w=(bx1 - bx0) if bx0 >= 0 else -1,
                box_h=(by1 - by0) if by0 >= 0 else -1,
                edge_gap=touch,
                v50=int(np.percentile(gray, 50)),
                v90=int(np.percentile(gray, 90)),
                dark_frac=float((gray < np.percentile(gray, 55)).mean()))


def main():
    print("MAP_PANEL = %s" % (hud.MAP_PANEL,))
    print("面板尺寸 = %dx%d" % (hud.MAP_PANEL[2] - hud.MAP_PANEL[0],
                              hud.MAP_PANEL[3] - hud.MAP_PANEL[1]))
    reader = hud.MapReader()

    rows = {}
    for name, items in GROUPS:
        files = expand(items)
        print("\n=== %s：%d 帧 ===" % (name, len(files)))
        feats = []
        for f in files:
            img = load(f)
            if img is None:
                continue
            try:
                if not reader.is_open(img):
                    continue                      # 不是地图帧
            except Exception:
                continue
            feats.append(features(img, reader))
        if not feats:
            print("  （无地图帧）")
            continue
        rows[name] = feats
        v = reader.view(load(files[0])) if files else None
        print("  view() 对首帧 = %s" % v)
        for k in ("area", "short", "box_w", "box_h", "edge_gap", "v50", "v90"):
            vals = [f[k] for f in feats if isinstance(f[k], (int, float)) and f[k] is not None]
            if not vals:
                print("  %-10s n/a" % k)
                continue
            print("  %-10s min=%-6s 中位=%-6s max=%-6s"
                  % (k, min(vals), sorted(vals)[len(vals) // 2], max(vals)))

    # ---- 判读：哪个特征在「myloc@小」与「fullview」之间有空档 ----
    print()
    print("=" * 66)
    print("判读：找「myloc@小」与「fullview」之间的**空档**")
    print("=" * 66)
    for k in ("area", "short", "box_w", "box_h", "edge_gap", "v50", "v90"):
        a = [f[k] for f in rows.get("myloc@小", []) if f[k] is not None]
        b = [f[k] for f in rows.get("fullview", []) if f[k] is not None]
        if not a or not b:
            continue
        # 空档：两组的区间是否分离
        a_lo, a_hi = min(a), max(a)
        b_lo, b_hi = min(b), max(b)
        sep = (max(a_lo, b_lo) > min(a_hi, b_hi))
        print("  %-10s myloc@小 [%s..%s]  fullview [%s..%s]   %s"
              % (k, a_lo, a_hi, b_lo, b_hi,
                 "★ 分离（可作判据）" if sep else "重叠（分不开）"))

    print()
    print("⚠️ 单帧判据若仍分不开 ⇒ **必须走跨帧信号**（myloc 是相机跟随：")
    print("   内容滚动 + 玩家钉死；fullview 是固定画布）—— 见 nav.content_shift()。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
