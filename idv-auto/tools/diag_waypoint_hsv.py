# -*- coding: utf-8 -*-
"""定标：相对亮度的**上下限偏移**该取多少（用路点当 ground truth）。

路点是用户画在**可行走路径**上的 ⇒ 路点像素的 V（相对本帧中位）分布，
就是"可走面亮度"的**实测分布**：
  · 下限偏移应取在分布**低端之外**（覆盖绝大多数路点）；
  · 上限偏移应取在分布**高端之外**（挡住比地板更亮的墙线/UI，又不切掉路点）。
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from core import capture, hud, indoor_route  # noqa: E402


def main():
    dirs = sys.argv[1:] or ["logs/_p0_live3_frames", "logs/_p0_live2_frames"]
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(d, "*.png")))
    x1, y1, x2, y2 = hud.MAP_PANEL
    wps = indoor_route.load_waypoints()
    mr = hud.MapReader()

    pt_delta = []      # 路点像素 V − 本帧中位
    link_delta = []    # 连线中点 V − 本帧中位
    frame_median = []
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
        hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        V = hsv[:, :, 2]
        h, w = V.shape
        med = float(np.median(V))
        frame_median.append(med)
        for wp in wps:
            xx, yy = int(wp[0] - x1), int(wp[1] - y1)
            if 0 <= xx < w and 0 <= yy < h:
                pt_delta.append(int(V[yy, xx]) - med)
        for i in range(len(wps) - 1):
            x0, y0 = wps[i][0] - x1, wps[i][1] - y1
            x3, y3 = wps[i + 1][0] - x1, wps[i + 1][1] - y1
            for t in (0.25, 0.5, 0.75):
                xx, yy = int(x0 + (x3 - x0) * t), int(y0 + (y3 - y0) * t)
                if 0 <= xx < w and 0 <= yy < h:
                    link_delta.append(int(V[yy, xx]) - med)

    if not pt_delta:
        print("没有样本")
        return 1
    pt = np.array(pt_delta)
    lk = np.array(link_delta)
    print("全览帧 %d ｜ 帧 V 中位 %s" % (len(frame_median),
                                    np.median(frame_median).round(0)))
    print("\n路点像素 (V − 帧中位) 分位 (n=%d):" % pt.size)
    for q in (1, 5, 25, 50, 75, 90, 95, 99):
        print("  %2d%%: %+.0f" % (q, np.percentile(pt, q)))
    print("  最小/最大: %+d / %+d" % (pt.min(), pt.max()))
    print("\n连线中点 (V − 帧中位) 分位 (n=%d):" % lk.size)
    for q in (1, 5, 25, 50, 75, 90, 95, 99):
        print("  %2d%%: %+.0f" % (q, np.percentile(lk, q)))
    print("\n=== 建议 ===")
    lo = np.percentile(pt, 2)
    hi = np.percentile(pt, 98)
    print("  下限偏移 ≥ %+.0f（覆盖路点 98%%）｜ 上限偏移 ≥ %+.0f（覆盖路点 98%%）"
          % (lo, hi))
    print("  当前生产值：WALK_V_REL=+10，上限=88 分位（等效偏移随帧变）")
    print("  ⇒ 若路点 98%% 落在 [+%.0f, +%.0f] 内，则上下限都要放宽到覆盖它。"
          % (lo, hi))
    return 0


if __name__ == "__main__":
    sys.exit(main())
