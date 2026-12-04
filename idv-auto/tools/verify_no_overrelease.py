# -*- coding: utf-8 -*-
"""反向验证（**修正版**）：新判据会不会**过度放行**？

⚠️ 为什么要重写（首版的教训，写在这里防复犯）：
   首版用"亮描边（V≥200）应被拒"当指标，实测 **85% 通过** ⇒ 报"过度放行"。
   但**诊断后发现那个指标本身就是错的**：V≥200 的像素里 **60% 是玩家金盘高光**
   （世界锚定的 UI 覆盖，`hud.MAP_PLAYER_BAND` 同族色）—— 它**本来就该算可走**。
   同理"面板四角"在真机上落着**金盘图标区**（实测左上角 V 中位 64 > 阈值）
   ⇒ 也不是"地图外被判错"。
   ⇒ **拿亮度当"墙"的代理量是错的**（室内地图里"亮"多数是地板高光/UI）。

**正确做法 = 用与判据无关的量当反例**：
  ① **明确墙线的位置**：`hud.MAP_ROOM_BAND` 之外的**高饱和暖色**（H6~20 & S>80）
     不是地板（地板是低饱和冷色）；这类像素不该被放行；
  ② **路点之间的连线**（相邻路点连线上的像素）：主人画的路线是连续可行走的，
     连线上应**大部分**可走（一致性检验）；
  ③ **离任何路点 > 60px 的远景像素**：允许部分可走（未探明带），
     但**不该接近 100%**（那等于"未探明全放行"）。

判读：三条都在合理区间 ⇒ 修的是"漏检"而非"乱放行"。
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud, indoor_route, indoormap  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--every", type=int, default=4)
    ap.add_argument("--far-px", type=float, default=60.0)
    a = ap.parse_args()
    files = []
    for d in a.dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    files = files[::max(1, a.every)]
    x1, y1, x2, y2 = hud.MAP_PANEL
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()
    indoormap.WALK_MODE = "relative"

    # ① 明确"非地板"的高饱和暖色（H6~20 且 S>80）—— 那不是低饱和地板
    hi_sat_bad = hi_sat_tot = 0
    # ② 相邻路点连线的可走率
    link_hit = link_tot = 0
    # ③ 远离路点的像素
    far_hit = far_tot = 0
    cover = []
    frames = 0
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            continue
        try:
            d = mr.read(img)
        except Exception:
            continue
        if not (d.get("found") and d.get("view") == "fullview"):
            continue
        mask, _org = indoormap.walkable(img, frontier=indoormap.FRONTIER_PX)
        if mask is None:
            continue
        frames += 1
        cover.append(100.0 * mask.sum() / mask.size)
        hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        H, S = hsv[:, :, 0], hsv[:, :, 1]
        h, w = mask.shape

        # ① 高饱和暖色（不是地板色）
        band = (H >= 6) & (H <= 20) & (S > 80)
        ys, xs = np.where(band)
        if xs.size:
            k = min(40, xs.size)
            for i in np.linspace(0, xs.size - 1, k).astype(int):
                hi_sat_tot += 1
                hi_sat_bad += int(mask[ys[i], xs[i]] > 0)

        # ② 相邻路点连线（每段取 8 个中间点）
        for i in range(len(wps) - 1):
            x0, y0 = wps[i][0] - x1, wps[i][1] - y1
            x3, y3 = wps[i + 1][0] - x1, wps[i + 1][1] - y1
            for t in np.linspace(0.15, 0.85, 8):
                xx, yy = int(x0 + (x3 - x0) * t), int(y0 + (y3 - y0) * t)
                if 0 <= xx < w and 0 <= yy < h:
                    link_tot += 1
                    link_hit += int(mask[yy, xx] > 0)

        # ③ 远离路点的像素：先建"路点邻域"掩码，再在补集里采样
        near = np.zeros_like(mask)
        for wp in wps:
            xx, yy = int(wp[0] - x1), int(wp[1] - y1)
            if 0 <= xx < w and 0 <= yy < h:
                cv2.circle(near, (xx, yy), int(a.far_px), 1, -1)
        far = (near == 0)
        ys3, xs3 = np.where(far)
        if xs3.size:
            k = min(300, xs3.size)
            for i in np.linspace(0, xs3.size - 1, k).astype(int):
                far_tot += 1
                far_hit += int(mask[ys3[i], xs3[i]] > 0)

    if frames == 0:
        print("没有全览帧")
        return 1
    print("全览帧 %d ｜ 可走面中位 %.1f%% ｜ 路点 %d" % (frames, np.median(cover), len(wps)))
    print("\n=== 反向验证（修正版：反例用**与判据无关的量**）===")
    print("① 高饱和暖色（H6~20 & S>80，**非地板色**）被判可走: %d/%d = %.1f%%"
          % (hi_sat_bad, hi_sat_tot, 100.0 * hi_sat_bad / max(1, hi_sat_tot)))
    print("② **相邻路点连线**上被判可走: %d/%d = %.1f%%（应**高**，主人画的路线是连通的）"
          % (link_hit, link_tot, 100.0 * link_hit / max(1, link_tot)))
    print("③ 离路点 >%.0fpx 的远景像素被判可走: %d/%d = %.1f%%（**不该接近 100%%**）"
          % (a.far_px, far_hit, far_tot, 100.0 * far_hit / max(1, far_tot)))
    r1 = 100.0 * hi_sat_bad / max(1, hi_sat_tot)
    r2 = 100.0 * link_hit / max(1, link_tot)
    r3 = 100.0 * far_hit / max(1, far_tot)
    ok = (r1 < 50.0) and (r2 > 70.0) and (r3 < 70.0)
    print("\n⇒ 反向验证：%s" % ("✅ 通过（放行的是地板/走廊，没把非地板大片放进来）"
                                if ok else "❌ 失败（需检查）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
