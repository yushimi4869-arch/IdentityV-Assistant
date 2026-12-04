# -*- coding: utf-8 -*-
"""离线：**室内地图帧上 `player` 读数的散布**（判定"相机跟随钉死"还是"视窗固定"）。

═══ 这个脚本解决什么问题（2026-10-02 B 班）═══
A 班把室内"走位方向反了"归因于「室外标定向量拿到室内用」。
B 班复核**不认这条**，提出的新假设是 **「视图口径混用」**：

  · 路线 `logs/route_guide/v2_waypoints.json` 抠自 `路线指引V2.png` = **fullview 口径**；
  · 若真机开的是 **myloc（「我的位置」，相机跟随）**，玩家标记会被**钉在面板固定点**，
    而 `(目标 − 玩家读数)` 里的两个数**不是同一个坐标系** ⇒ 走反是必然。
  · 更糟：`_calib_tick` 用**同一套读数**量向量 ⇒ 反号在差分里**抵消**，
    "室内再标定一次"**救不回来**。

═══ 判据 ═══
在一批**来自不同位置**的室内地图帧上量 `player['center']`：
  · 坐标**几乎恒定** ⇒ 相机跟随（读数不能当绝对位置用）
  · 坐标**散布**     ⇒ 视窗固定（读数可当绝对位置用）

═══ 2026-10-02 实测结果（22 张主人样本，见 `logs/_night_probe_player_const.txt`）═══
  · `fullview` **21 张**：x∈[843,1366] y∈[317,849]，**散布 523×532px** ⇒ 视窗固定 ✅
  · `myloc`    **1 张** ：恰为 **(1086,540)**（单张测不出散布）
  ⇒ 结论：**fullview 与 myloc 读数不可混用**；真机 route5/route6 里那批
     `(1086,539)/(1086,540)`（51/58 条、27/52 条）**极可能就是 myloc 读数**。

⚠️ **局限（别把它当结论的全部）**：`myloc` 只有 1 张样本 ⇒ "钉死"这一点
   **不是**由本脚本证到的，而由 `config.NAV` 里既有的真机实测支撑
   （2026-10-01 修「室内零产出」时，同局三帧恒为 (1087,540)）。
   要彻底钉死需**再补几张不同位置的 myloc 帧**。

用法：工作区 Python tools/verify_indoor_view_scale.py
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud

ROOT = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
DIRS = ["随机箱子位置样本&总路线指引样本", "多次试验总结出的固定刷新点", "9月28日晚上9点44样本集"]


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def main():
    mr = hud.MapReader()
    rows = []
    for d in DIRS:
        for p in sorted(glob.glob(os.path.join(ROOT, d, "*.png"))):
            img = imread_u(p)
            if img is None:
                continue
            try:
                r = mr.read(img) or {}
            except Exception:                                  # noqa: BLE001
                continue
            if not r.get("found"):
                continue                    # 非地图帧 → 不是本实验对象（踩过：拿错帧得出错结论）
            pl = r.get("player")
            c = None if pl is None else (round(float(pl["center"][0]), 1),
                                         round(float(pl["center"][1]), 1))
            rows.append((r.get("view"), c, os.path.basename(p)))

    print("view       player(center)        文件")
    for v, c, n in rows:
        print(f"  {str(v):<10} {str(c):<22} {n[:52]}")

    by_view = {}
    for v, c, n in rows:
        by_view.setdefault(v, []).append(c)

    print("\n== 按视图聚合 ==")
    for v, cs in by_view.items():
        xs = [c[0] for c in cs if c]
        ys = [c[1] for c in cs if c]
        if not xs:
            print(f"  {v}: 无 player")
            continue
        print(f"  {v}: n={len(cs)}  x∈[{min(xs):.0f},{max(xs):.0f}] 跨度 {max(xs)-min(xs):.0f}px"
              f" ｜ y∈[{min(ys):.0f},{max(ys):.0f}] 跨度 {max(ys)-min(ys):.0f}px")

    print("\n== 判据 ==")
    for v, cs in by_view.items():
        xs = [c[0] for c in cs if c]
        ys = [c[1] for c in cs if c]
        if not xs:
            continue
        if len(xs) < 3:
            same = len(set(zip(xs, ys))) == 1
            print(f"  {v}: 样本仅 {len(xs)} 张 ⇒ **不足以判定散布**"
                  + (f"（但各帧取值完全相同 {xs[0],ys[0]}，倾向于钉死）" if same else ""))
            continue
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        verdict = ("★ 几乎恒定 ⇒ **相机跟随 / 钉死**（读数不能当绝对位置）"
                   if span <= 12 else
                   "散布 ⇒ 视窗固定 ⇒ 读数可当绝对位置")
        print(f"  {v}: 最大跨度 {span:.0f}px ⇒ {verdict}")


if __name__ == "__main__":
    main()
