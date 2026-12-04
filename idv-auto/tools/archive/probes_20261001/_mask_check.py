# -*- coding: utf-8 -*-
"""临时探针 S：确认「地图内容 mask」是否干净（地图是半透明覆盖层！）。

踩过：`V>=62` 会抓到面板背后透出的 3D 世界（石墙/家具），不是地图内容。
本版把两种 mask 并排可视化，**只靠眼睛**判断哪个干净。

只读，只写 `logs/route_guide/`。
"""
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL

CASES = [
    ("FULL_全览", os.path.join(OUT, "guide_original.png")),
    ("MY_f11", "logs/_f11_frames/frame_00114.png"),
    ("MY_f12", "logs/_f12_frames/frame_00163.png"),
]

tiles = []
for name, path in CASES:
    img = cv2.imread(path)
    p = img[Y1:Y2, X1:X2]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    m_light = (v >= 62).astype(np.uint8)                      # 旧判据（疑似脏）
    m_cool = ((h >= 90) & (h <= 140) & (s <= 130) & (v >= 60) & (v <= 165)).astype(np.uint8)
    m_warm = ((h >= 6) & (h <= 20) & (s >= 30) & (s <= 80) &
              (v >= 85) & (v <= 165)).astype(np.uint8)

    for tag, m in (("light", m_light), ("cool", m_cool), ("warm", m_warm)):
        print("%-10s %-6s %7d px" % (name, tag, int(m.sum())))

    vis = p.copy()
    # 亮蓝=light 判据，绿=cool(hue受限)，红=warm
    vis[m_light > 0] = (vis[m_light > 0] * 0.4 + np.array([80, 80, 0]) * 0.6).astype(np.uint8)
    vis[m_cool > 0] = (vis[m_cool > 0] * 0.4 + np.array([0, 200, 0]) * 0.6).astype(np.uint8)
    vis[m_warm > 0] = (vis[m_warm > 0] * 0.4 + np.array([0, 0, 220]) * 0.6).astype(np.uint8)
    k = 470 / float(p.shape[0])
    t = cv2.resize(vis, (int(p.shape[1] * k), 470), interpolation=cv2.INTER_AREA)
    cv2.putText(t, name, (6, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    tiles.append(t)
    tiles.append(cv2.resize(p, (int(p.shape[1] * k), 470), interpolation=cv2.INTER_AREA))

# 每行：原图 | mask 叠加
rows = []
for i in range(0, len(tiles), 4):
    grp = tiles[i:i + 4]
    while len(grp) < 4:
        grp.append(np.zeros_like(tiles[0]))
    rows.append(np.hstack(grp))
cv2.imwrite(os.path.join(OUT, "sheet_mask_check.png"), np.vstack(rows))
print("\n写入 logs/route_guide/sheet_mask_check.png")
print("格式：每两列一组 = [mask叠加 | 原图]")
print("  灰色块 = V>=62 判据；绿色 = hue受限的走廊判据；红色 = 暖棕房间")
