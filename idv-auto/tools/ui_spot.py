# -*- coding: utf-8 -*-
"""临时：量一张实拍帧里某个亮色 UI 的精确落点（只读、只存图）。用完可删。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402


def save(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)


def main():
    src = sys.argv[1]
    x0, x1, y0, y1 = (int(v) for v in sys.argv[2:6])
    out = sys.argv[6] if len(sys.argv) > 6 else "logs/live/crop.png"

    img = capture.imread_true(src)
    h, w = img.shape[:2]
    print("源图 %dx%d" % (w, h))
    sub = img[y0:y1, x0:x1]
    save(out.replace(".png", "_x2.png"),
         cv2.resize(sub, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))

    # 高亮区（浅蓝按钮 / 白字）：在 ROI 里找"比局部背景亮"的连通域
    g = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    thr = max(150, int(np.percentile(g, 92)))
    m = cv2.inRange(g, thr, 255)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    rows = sorted([(int(st[i, 4]), (round(ce[i][0] + x0, 1), round(ce[i][1] + y0, 1)),
                    (int(st[i, 0] + x0), int(st[i, 1] + y0),
                     int(st[i, 2]), int(st[i, 3])))
                   for i in range(1, n) if st[i, 4] > 300], reverse=True)
    print("阈值 %d ｜ 亮斑（面积, 全局质心, 全局bbox）:" % thr)
    for r in rows[:10]:
        print("   ", r)


if __name__ == "__main__":
    main()
