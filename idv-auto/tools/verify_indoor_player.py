# -*- coding: utf-8 -*-
"""离线：**室内地图帧上 `player()` 读数是否可靠**（这是路线走位的地基）。

背景（2026-10-02 route4/route5 真机疑点）：
    室内路线日志里玩家坐标**恒为 (1086,539)**、`走位=停`、反复判卡死跳过；
    而**同一局的 `EntryNode` 室外段**玩家坐标在正常变化（569→548→537）。
    ⇒ 差异只能在"室内地图帧的 player 读数"上。

做法：用用户样本里的**室内地图帧**，量 `MapReader.read()` 的 `view`/`player`；
      再对照 `indoormap.walkable` 的可走面，看玩家是否**落在可走面上**
      （若玩家标记读到的是**墙里/图外**，那走位必然失败）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import glob

import cv2
import numpy as np

from core import hud, indoormap as im

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
DIRS = ["随机箱子位置样本&总路线指引样本", "多次试验总结出的固定刷新点", "9月28日晚上9点44样本集"]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


mr = hud.MapReader()
n_ok = n_bad = n_none = 0
rows = []
for d in DIRS:
    for p in sorted(glob.glob(os.path.join(ROOT, d, "*.png"))):
        img = imread_u(p)
        try:
            r = mr.read(img) or {}
        except Exception as e:                                  # noqa: BLE001
            rows.append((os.path.basename(p), "read异常", str(e)[:40], None))
            continue
        if not r.get("found"):
            continue                          # 非地图帧，跳过（不是本实验对象）
        view = r.get("view")
        pl = r.get("player")
        # 玩家是否落在可走面上？
        on_floor = None
        if pl is not None:
            mask, origin = im.walkable(img)
            if mask is not None:
                px, py = int(pl["center"][0] - origin[0]), int(pl["center"][1] - origin[1])
                m = np.asarray(mask)
                if 0 <= py < m.shape[0] and 0 <= px < m.shape[1]:
                    on_floor = bool(m[py, px])
        rows.append((os.path.basename(p), view,
                     "有" if pl is not None else "**无**",
                     on_floor))
        if pl is None:
            n_none += 1
        elif on_floor:
            n_ok += 1
        else:
            n_bad += 1

print(f"地图帧共 {len(rows)} 张：player 有 {len(rows)-n_none} ｜ 无 {n_none}")
print("（'落在可走面' 只对有 player 的帧统计）")
print(f"  玩家在可走面上：{n_ok} ｜ **不在可走面上**：{n_bad}")
print()
print("逐帧：")
for name, view, has, onf in rows:
    flag = "" if onf is not False else "   ← ★玩家不在可走面！"
    print(f"  {name[:44]:<46} view={str(view):<9} player={has:<5} 可走面={onf}{flag}")
