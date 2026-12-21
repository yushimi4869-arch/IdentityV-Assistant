# -*- coding: utf-8 -*-
"""临时探针：读用户手绘的「路线指引图」，先看颜色与连通域。只读图，不改任何东西。"""
import os
import cv2
import numpy as np

ROOT = r"D:\IDV-auto"
OUT = os.path.join(ROOT, "logs", "route_guide")


def stat(path, name):
    img = cv2.imread(path)
    if img is None:
        print("!! 读不了", path)
        return None
    print("=== %s  shape=%s ===" % (name, img.shape))
    b = img[:, :, 0].astype(int)
    g = img[:, :, 1].astype(int)
    r = img[:, :, 2].astype(int)

    groups = {
        "红(线/红字)": ((r > 150) & (g < 110) & (b < 110)),
        "绿(起终点)": ((g > 150) & (r < 110) & (b < 110)),
        "黄(注释)": ((r > 170) & (g > 170) & (b < 110)),
    }
    for k, m in groups.items():
        m8 = m.astype(np.uint8)
        n, lab, st, cen = cv2.connectedComponentsWithStats(m8, 8)
        rows = sorted([(int(st[i, 4]), tuple(int(v) for v in st[i, :4]),
                        (round(float(cen[i][0]), 1), round(float(cen[i][1]), 1)))
                       for i in range(1, n)], key=lambda t: -t[0])
        print("  %-12s px=%-7d comps=%-4d top6=%s"
              % (k, int(m8.sum()), n - 1, rows[:6]))
    return img


a = stat(os.path.join(OUT, "guide_original.png"), "原图")
c = stat(os.path.join(OUT, "guide_route.webp"), "指引图(带红线)")

# 两张图是否同一张底图（差异应只在画线处）
if a is not None and c is not None:
    if a.shape == c.shape:
        d = cv2.absdiff(a, c)
        diff = int((d.max(axis=2) > 40).sum())
        print("\n两图差异像素 =", diff, "/", a.shape[0] * a.shape[1])
    else:
        print("\n尺寸不同", a.shape, c.shape)
