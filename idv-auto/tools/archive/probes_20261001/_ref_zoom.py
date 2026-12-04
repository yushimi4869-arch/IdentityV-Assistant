# -*- coding: utf-8 -*-
"""临时探针 B：把指引图的地图主体放大 + 叠加 MapReader 读出的框，供目视核对。

只读 `logs/route_guide/**`，只写同目录。不改任何生产判据。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL

orig = cv2.imread(os.path.join(OUT, "guide_original.png"))
route = cv2.imread(os.path.join(OUT, "guide_route.webp"))

mr = hud.MapReader()
d = mr.read(orig)

# ---------- 地图主体裁剪框（屏幕坐标）----------
CX1, CY1, CX2, CY2 = 760, 190, 1460, 860
K = 2

vis = orig.copy()
for r in d["rooms"]:
    x1, y1, x2, y2 = r["box"]
    cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 2)
    cv2.putText(vis, str(r["area"]), (x1 + 3, y1 + 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
for c in d["chests"]:
    cv2.circle(vis, c["center"], 16, (0, 0, 255), 2)
cv2.rectangle(vis, (X1, Y1), (X2, Y2), (255, 0, 255), 2)


def crop(img, k=K):
    sub = img[CY1:CY2, CX1:CX2]
    return cv2.resize(sub, None, fx=k, fy=k, interpolation=cv2.INTER_LANCZOS4)


cv2.imwrite(os.path.join(OUT, "v_sub_orig.png"), crop(orig))
cv2.imwrite(os.path.join(OUT, "v_sub_route.png"), crop(route))
cv2.imwrite(os.path.join(OUT, "v_sub_rooms.png"), crop(vis))
print("写入 v_sub_*.png  裁剪 %dx%d → x%d"
      % (CX2 - CX1, CY2 - CY1, K))

# ---------- 只放大「大房间」那一段（含紫箱图标）----------
for name, (a, b, c, e, kk) in {
    "zoom_bigroom": (1040, 440, 1330, 700, 4),
    "zoom_toproom": (1030, 195, 1290, 400, 4),
    "zoom_green": (850, 700, 1160, 830, 4),
    "zoom_gold_mark": (1000, 720, 1180, 830, 5),
}.items():
    sub = route[b:e, a:c]
    if sub.size:
        cv2.imwrite(os.path.join(OUT, name + ".png"),
                    cv2.resize(sub, None, fx=kk, fy=kk,
                               interpolation=cv2.INTER_LANCZOS4))
print("写入 zoom_*.png")

# ---------- 面板内「亮块」统计：地图内容整体亮度范围 ----------
hsv = cv2.cvtColor(orig[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
v = hsv[:, :, 2]
print("\n面板 HSV-V 分位：p50=%d p90=%d p99=%d max=%d"
      % (np.percentile(v, 50), np.percentile(v, 90), np.percentile(v, 99), v.max()))
for lo, hi in ((0, 40), (40, 80), (80, 120), (120, 160), (160, 200), (200, 256)):
    m = (v >= lo) & (v < hi)
    print("  V %3d-%3d : %7d px" % (lo, hi, int(m.sum())))
