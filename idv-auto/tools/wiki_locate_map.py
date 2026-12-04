# -*- coding: utf-8 -*-
"""在《厄运之女地图介绍》长图里**自动定位**楼层布局图（深灰黑大块）的 bbox。

只读 + 只打坐标，不写图。用来给 `tools/wiki_slice_map.py` 的框位提供依据，
避免靠肉眼从缩略图上估 y 坐标（第一次就估错了）。

用法：
    python tools/wiki_locate_map.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "wiki" / "img" / "加页手记_厄运之女地图介绍.jpg"


def main() -> int:
    data = np.fromfile(str(SRC), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]

    # 布局图底色 = 低饱和 + 中低亮度（深灰黑）；纸张 = 高亮低饱和；照片 = 高饱和
    mask = ((v < 95) & (s < 70)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(mask, 8)
    blobs = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 60000:
            continue
        fill = area / float(bw * bh)
        blobs.append((area, x, y, bw, bh, fill))
    blobs.sort(reverse=True)

    print(f"图 {w}x{h}；深灰黑连通域（面积≥6万）{len(blobs)} 个：")
    print(f"{'area':>9} {'x':>5} {'y':>5} {'w':>5} {'h':>5} {'fill':>5}")
    for area, x, y, bw, bh, fill in blobs[:25]:
        print(f"{area:>9} {x:>5} {y:>5} {bw:>5} {bh:>5} {fill:>5.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
