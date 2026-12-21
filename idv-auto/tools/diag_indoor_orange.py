# -*- coding: utf-8 -*-
"""室内地图**橙色区域（暖棕房间）结构普查** —— 只读，零输入。

要回答的问题（用户的设想"每个橙色区域做成一个节点"能不能成立）：
  ① 室内地图里**有没有**橙色区域？（`MAP_ROOM_BAND` 是**室外**标定的，文献里
     一处说"室内没有暖棕房间"、另一处说"暖棕=有宝箱的房间" ⇒ **必须实测，不许猜**）
  ② 如果有：**几个**连通域？各自面积/中心/bbox？**逐帧是否稳定**（能不能当节点锚）？
  ③ 橙色区域与**未探明黑区**的边界是否可分（决定"走到橙色区域"是不是可判定的到达）？
  ④ 橙色的**HSV 实测范围**（用室外标定 (6,20)/S30-80/V85-165 能不能覆盖）。

用法：
    python tools/diag_indoor_orange.py logs/calib_20261002
    python tools/diag_indoor_orange.py logs/_p0_live3_frames --every 3
"""
import argparse
import glob
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2      # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402


def load_true(path):
    """真彩读入（PNG 走 imdecode；**必须先过 imreadp 的判色**，见 capture.imread_true）。"""
    try:
        from core import capture
        return capture.imread_true(path)
    except Exception:
        buf = np.fromfile(path, dtype=np.uint8)
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def orange_blobs(img, band):
    """面板内橙色连通域 → [(area, (x,y,w,h), center, (h,s,v) 中位)]，面积降序（屏幕系）。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    m = ((H >= band["hue"][0]) & (H <= band["hue"][1]) &
         (S >= band["sat_min"]) & (S <= band.get("sat_max", 255)) &
         (V >= band["val_min"]) & (V <= band.get("val_max", 255))).astype(np.uint8)
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for k in range(1, n):
        bx, by, bw, bh = (int(v) for v in st[k, :4])
        area = int(st[k, 4])
        if area < band.get("min_area", 1500):
            continue
        sel = (lab == k)
        out.append(dict(area=area,
                        box=(bx + x1, by + y1, bw, bh),
                        center=(int(ce[k][0]) + x1, int(ce[k][1]) + y1),
                        hsv_med=(float(np.median(H[sel])), float(np.median(S[sel])),
                                 float(np.median(V[sel])))))
    out.sort(key=lambda d: -d["area"])
    return out, m


def hue_hist(img):
    """面板内"橙/黄橙"像素的 H 直方图（S、V 门槛放到很低，只为看色相分布）。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    sel = (S >= 60) & (V >= 60)
    return np.bincount(H[sel].ravel(), minlength=180) if sel.any() else np.zeros(180, int)


def luminance_stats(img):
    """黑区（未探明）/ 亮描边占比 —— 用来判断"黑区当墙"的规模。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    V = hsv[:, :, 2]
    n = V.size
    return dict(black=float((V <= 55).sum()) / n,
                bright=float((V >= 200).sum()) / n,
                mid=float(((V > 55) & (V < 200)).sum()) / n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--every", type=int, default=10, help="每 N 帧取一帧（默认 10）")
    ap.add_argument("--min-area", type=int, default=1500)
    ap.add_argument("--top", type=int, default=6)
    a = ap.parse_args()

    band = dict(hud.MAP_ROOM_BAND)
    band["min_area"] = a.min_area
    print("MAP_PANEL = %s（%dx%d）" % (hud.MAP_PANEL,
                                      hud.MAP_PANEL[2] - hud.MAP_PANEL[0],
                                      hud.MAP_PANEL[3] - hud.MAP_PANEL[1]))
    print("橙色色段（= hud.MAP_ROOM_BAND，**室外标定**）= H%s S%d~%d V%d~%d  min_area=%d"
          % (band["hue"], band["sat_min"], band.get("sat_max"),
             band["val_min"], band.get("val_max"), band["min_area"]))

    files = []
    for d in a.dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    if not files:
        print("没有可测帧")
        return 1
    files = files[::max(1, a.every)]
    print("\n共测 %d 帧\n" % len(files))

    cnt_hist = Counter()      # 每帧橙块个数分布
    max_hist = Counter()      # 最大块面积分档
    tot_hist = Counter()
    hue_acc = np.zeros(180, int)
    lum = []
    print("%-26s %5s %8s %8s  %s" % ("帧", "橙块", "最大块", "橙总px", "最大块中心"))
    print("-" * 78)
    for p in files:
        img = load_true(p)
        if img is None:
            continue
        blobs, _ = orange_blobs(img, band)
        cnt_hist[len(blobs)] += 1
        tot = sum(b["area"] for b in blobs)
        tot_hist[tot // 5000 * 5] += 1
        if blobs:
            max_hist[blobs[0]["area"] // 5000 * 5] += 1
        hue_acc += hue_hist(img)
        lum.append(luminance_stats(img))
        if blobs:
            print("%-26s %5d %8d %8d  %s"
                  % (os.path.basename(p), len(blobs), blobs[0]["area"], tot,
                     blobs[0]["center"]))
        else:
            print("%-26s %5d %8d %8d  -" % (os.path.basename(p), 0, 0, 0))

    print("\n=== ① 室内有没有橙色区域 ===")
    n_with = sum(v for k, v in cnt_hist.items() if k > 0)
    print("有橙块的帧: %d / %d  (%.0f%%)"
          % (n_with, sum(cnt_hist.values()),
             100.0 * n_with / max(1, sum(cnt_hist.values()))))
    print("每帧橙块个数分布（个数:帧数）:", dict(sorted(cnt_hist.items())))

    print("\n=== ② 橙块规模 ===")
    print("最大块面积分档（≥N千px : 帧数）:", dict(sorted(max_hist.items())))
    print("橙总px 分档（≥N千px : 帧数）:", dict(sorted(tot_hist.items())))

    print("\n=== ③ 黑区/亮描边占比（『黑区当墙』的规模）===")
    if lum:
        print("未探明黑区(V≤55) 中位 %.1f%% ｜ 中间带 %.1f%% ｜ 亮描边(V≥200) %.1f%%"
              % (100 * float(np.median([d["black"] for d in lum])),
                 100 * float(np.median([d["mid"] for d in lum])),
                 100 * float(np.median([d["bright"] for d in lum]))))

    print("\n=== ④ 橙/黄橙像素 H 直方图（前 12 峰）===")
    idx = np.argsort(hue_acc)[::-1][:12]
    for i in sorted(idx):
        if hue_acc[i] > 0:
            print("  H=%3d : %9d px" % (i, hue_acc[i]))

    print("\n判读：")
    print("  · ①若占比高 ⇒ 室内**有**橙色区域，可作节点锚；若≈0 ⇒ 用户说的橙色"
          "可能是**另一种颜色**（需换色段重测，别硬套室外判据）。")
    print("  · ②若每帧个数少且最大块面积稳定 ⇒ 可当**节点**；个数/面积乱跳 ⇒ 先定标。")
    print("  · ③黑区占比就是「walkable 把未探明区判成墙」的规模。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
