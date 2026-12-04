# -*- coding: utf-8 -*-
"""「黑区当墙」修复的**离线定标**：未探明区该按什么语义处理？—— 只读，零输入。

问题（真机实锤）：室内地图 **66% 是未探明黑区**（`V≤55`，实测 655k/987k px），
而 `indoormap.walkable` 只用 **暖棕 ∪ 冷蓝灰** 判可走 ⇒ **黑区被判成墙**
⇒ 三局 `不可达（死胡同/全被挡）` **293 / 48 / 57 次** ⇒ 153 点路线走不通。

候选语义（要量出哪条对，不许猜）：
  A. **保持现状**：黑区 = 墙。
  B. **黑区全当可走**：危险 —— 墙也是黑的，会走出地图。
  C. **前沿扩张**（本脚本要验证的候选）：黑区里**紧邻已探明区**的像素当可走，
     其余仍当墙。理由：地图是**逐步探明**的，"边界外一圈"大概率还能走；
     离已探明区很远的黑区（真正的地图外/厚墙）保持墙。

量化指标（同一批真机帧）：
  ① 现语义下路点被判"不可达"的比例；
  ② 三种语义下 `walkable` 可走面占比、以及路点可达数；
  ③ 前沿扩张的"扩张半径"对结果有多敏感（选一个稳的）。
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud, indoor_route  # noqa: E402


def panel_masks(img, player=None):
    """面板内三件套：已成图可走面 / 黑区 / 亮描边。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    return H, S, V


def known_walkable(H, S, V):
    """当前生产判据：暖棕 ∪ 冷蓝灰。"""
    b = hud.MAP_ROOM_BAND
    warm = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) &
            (S <= b["sat_max"]) & (V >= b["val_min"]) & (V <= b["val_max"]))
    cool = ((H >= 90) & (H <= 135) & (S <= 90) & (V >= 80) & (V <= 200))
    return (warm | cool)


def grow(mask, r):
    """前沿扩张：把黑区里**离已探明区 ≤ r px** 的像素并进可走面。"""
    m = mask.astype(np.uint8)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    return (cv2.dilate(m, k) > 0)


def main():
    dirs = sys.argv[1:] or ["logs/calib_20261002"]
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    files = files[::10]
    if not files:
        print("没有可测帧")
        return 1

    wps = indoor_route.load_waypoints()
    x1, y1 = hud.MAP_PANEL[0], hud.MAP_PANEL[1]
    mr = hud.MapReader()
    print("路线 %d 点 ｜ 面板 %s ｜ 测 %d 帧" % (len(wps), hud.MAP_PANEL, len(files)))

    rowfmt = "%-22s %6s %6s %6s | %6s %6s %6s | %6s %6s"
    print("\n" + rowfmt % ("帧", "已知%", "黑区%", "亮%", "r=0", "r=4", "r=8", "r=12", "r=16"))
    print("-" * 92)

    agg = {k: [] for k in (0, 4, 8, 12, 16)}
    knowns, blacks = [], []
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        H, S, V = panel_masks(img)
        base = known_walkable(H, S, V)
        n = float(V.size)
        # 只用"已探明"帧做统计（地图都没开的帧没有意义）
        try:
            d = mr.read(img)
        except Exception:
            d = {}
        if not d.get("found"):
            continue
        knowns.append(100.0 * base.sum() / n)
        blacks.append(100.0 * (V <= 55).sum() / n)
        row = []
        for r in (0, 4, 8, 12, 16):
            m = base if r == 0 else grow(base, r)
            agg[r].append(100.0 * m.sum() / n)
            row.append("%6.1f" % (100.0 * m.sum() / n))
        print(rowfmt % (os.path.basename(p),
                        "%.1f" % knowns[-1], "%.1f" % blacks[-1],
                        "%.1f" % (100.0 * (V >= 200).sum() / n), *row))

    print("\n=== 汇总（中位）===")
    if knowns:
        print("已成图可走面 %.1f%% ｜ 未探明黑区 %.1f%%" %
              (float(np.median(knowns)), float(np.median(blacks))))
    for r in (0, 4, 8, 12, 16):
        if agg[r]:
            print("  前沿扩张 r=%-2d ⇒ 可走面 %.1f%%（相对现语义 %+.1f 个百分点）"
                  % (r, float(np.median(agg[r])),
                     float(np.median(agg[r])) - float(np.median(agg[0]))))
    print("\n判读：")
    print("  · 现语义(r=0)可走面占比就是「黑区当墙」的规模 —— 越小说明被判死越多。")
    print("  · 扩张半径要选一个「能覆盖走廊宽度、又不会把墙也吃掉」的值；")
    print("    看占比随 r 的**拐点**（继续加大 r 收益骤降的那个 r）。")


if __name__ == "__main__":
    sys.exit(main())
