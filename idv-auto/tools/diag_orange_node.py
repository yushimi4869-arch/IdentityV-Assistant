# -*- coding: utf-8 -*-
"""「橙色区域能不能当节点」的**可判定性**验证 —— 只读，零输入。

主人的设想：每个橙色区域 = 一个节点；进室内 → 调视角 → 朝目标区走 →
进区 → Q 扫描 → 自动拾取 → 规划下一区 → 循环到终点。

要成立，必须先满足**三条硬条件**（本脚本逐条量，不许猜）：
  ① **可识别**：橙色区域能用色段稳定检出（数量/面积/位置可复现）；
  ② **可定位**：区域中心与**玩家坐标在同一坐标系**（否则"朝它走"就是错的）；
  ③ **可判定到达**：踏入区域那一刻有信号（玩家坐标进 bbox / 颜色占比突变）。

⚠️ ③ 是主人方案的**关键依赖**——没有它，"进区了没"只能靠猜。
本脚本用**同一张帧**同时读区域与玩家，直接验证 ②③ 是否同坐标系。
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud  # noqa: E402


def orange_mask(img, band=None):
    b = dict(band or hud.MAP_ROOM_BAND)
    x1, y1, x2, y2 = hud.MAP_PANEL
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) &
         (S >= b["sat_min"]) & (S <= b.get("sat_max", 255)) &
         (V >= b["val_min"]) & (V <= b.get("val_max", 255))).astype(np.uint8)
    return m, (x1, y1)


def blobs(mask, min_area=1500):
    n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)
    out = []
    for k in range(1, n):
        if st[k, 4] < min_area:
            continue
        out.append(dict(area=int(st[k, 4]),
                        box=[int(v) for v in st[k, :4]],
                        center=(float(ce[k][0]), float(ce[k][1]))))
    out.sort(key=lambda d: -d["area"])
    return out


def main():
    dirs = sys.argv[1:] or ["logs/calib_20261002"]
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    if not files:
        print("没有可测帧")
        return 1
    # 只取有橙块的帧（按前缀分组，每组取 2 张）
    print("MAP_PANEL=%s  橙色段=H%s S%d~%d V%d~%d" %
          (hud.MAP_PANEL, hud.MAP_ROOM_BAND["hue"], hud.MAP_ROOM_BAND["sat_min"],
           hud.MAP_ROOM_BAND["sat_max"], hud.MAP_ROOM_BAND["val_min"],
           hud.MAP_ROOM_BAND["val_max"]))
    mr = hud.MapReader()
    print("\n%-24s %5s %5s %-22s %-16s %s"
          % ("帧", "橙块", "玩家", "玩家(屏幕)", "最大橙块bbox(屏幕)", "玩家在橙块内?"))
    print("-" * 100)
    n_in, n_tot = 0, 0
    for p in files[::12]:
        img = capture.imread_true(p)
        if img is None:
            continue
        m, (ox, oy) = orange_mask(img)
        bl = blobs(m)
        try:
            d = mr.read(img)
        except Exception:
            d = {}
        pl = (d.get("player") or {}).get("center")
        inside = "-"
        if pl and bl:
            bx, by, bw, bh = bl[0]["box"]
            for b in bl:                     # 屏幕系：盒 = 面板系 + 原点
                x0, y0 = ox + b["box"][0], oy + b["box"][1]
                if x0 <= pl[0] <= x0 + b["box"][2] and y0 <= pl[1] <= y0 + b["box"][3]:
                    inside = "★ 在块内"
                    break
            if inside != "★ 在块内":
                inside = "否（距最近块 x %.0fpx）" % min(
                    abs(pl[0] - (ox + b["box"][0] + b["box"][2] / 2.0)) for b in bl)
        if pl:
            n_tot += 1
            if inside == "★ 在块内":
                n_in += 1
        print("%-24s %5d %5s %-22s %-16s %s"
              % (os.path.basename(p), len(bl), "有" if pl else "**无**",
                 str(pl), str(bl[0]["box"]) if bl else "-", inside))

    print("\n=== ③ 可判定到达：玩家的屏幕坐标能否用橙色 bbox 判定 ===")
    print("有玩家标记的帧 %d，其中落在橙块内的 %d" % (n_tot, n_in))
    print("⚠️ 判读：若玩家坐标与橙块 bbox **同系且能判入**，"
          "则「进区」可用 bbox 判定；否则要先解决坐标系/缩放。")


if __name__ == "__main__":
    sys.exit(main())
