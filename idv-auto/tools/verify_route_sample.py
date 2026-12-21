# -*- coding: utf-8 -*-
"""在**样本里的室内地图帧**上验证路线坐标口径（离线，不发输入）。

为什么必须换帧：`tools/verify_route_frame.py` 用真机实时帧，抓到的是
**没开地图**的一帧（`map.found=False`），可走面只有 4.7%，路点落点 2%
—— 那些数字**不能用来说"坐标错"**（帧本身就是错的）。

改用用户样本 `随机箱子位置样本&总路线指引样本/路线指引原图&随机箱子样本1.png`
（有地图的室内帧）来量：153 个路点有多少落在可走面上。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud, indoormap as im, indoor_route as ir

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置样本&总路线指引样本"
CANDIDATES = [
    "路线指引原图&随机箱子样本1.png",
    "路线指引.png",
    "路线指引V2.png",
    "随机箱子样本5.png",
    "随机箱子样本8.png",
]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


wps = ir.load_waypoints()
print(f"路线：{len(wps)} 点\n")

for name in CANDIDATES:
    p = os.path.join(ROOT, name)
    if not os.path.isfile(p):
        print(f"跳过（不存在）：{name}")
        continue
    img = imread_u(p)
    try:
        d = hud.MapReader().read(img) or {}
    except Exception as e:                                # noqa: BLE001
        d = {}
        print(f"{name}: MapReader 异常 {e}")
    mask, origin = im.walkable(img)
    if mask is None:
        print(f"{name}: 面板不在画面（walkable=None）")
        continue
    m = np.asarray(mask)
    ox, oy = origin
    inside = 0
    for x, y in wps:
        px, py = int(x - ox), int(y - oy)
        if 0 <= py < m.shape[0] and 0 <= px < m.shape[1] and m[py, px]:
            inside += 1
    print(f"{name}")
    print(f"   found={d.get('found')} view={d.get('view')} player={d.get('player')}")
    print(f"   可走占比={m.mean()*100:.1f}%  路点落可走面={inside}/{len(wps)}"
          f" ({inside/max(1,len(wps))*100:.0f}%)")
