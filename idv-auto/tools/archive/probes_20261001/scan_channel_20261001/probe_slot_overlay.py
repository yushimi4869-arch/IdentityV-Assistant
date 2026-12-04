"""把「固定刷新点槽位」与「随机激活的宝箱」叠到同一张干净全览底图上，供目视裁决。

本轮已实测（`logs/route_guide/overview_phase.json`）：
    19 张全览图与参照图 `phaseCorrelate` 的 (dx, dy) **全部 |·| ≤ 0.27 px**
    ⇒ **全览图跨局/跨样本完全同相位**，像素坐标 = 世界坐标。
    唯二例外：`随机箱子样本4-概率刷新宝藏房…` dy=−60.85（那张地图向下多出一块宝藏房）。

因此「固定刷新点」可以写成**全览面板坐标常量**，且已有 4 条互为印证的金盘读数：
    木箱点1       面板 (755, 473)   木箱点2       面板 (716, 447)
    木箱&瓷瓶点1  面板 (881, 416)   木箱&瓷瓶点2  面板 (896, 371)

本脚本只做可视化（不改生产代码）：
    底图 = `全览图-各个固定刷新点参照标记.png`（干净、无黄字）
    ⬤ 绿圈+编号 = 4 个固定槽位；⬤ 黄十字 = 出生点；⬤ 青点 = 各样本玩家盘；
    ⬤ 红点 = 各样本 `chests(view='fullview')` 检出的宝箱（= 随机激活的）。

用法：
    python tools/probe_slot_overlay.py
"""
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                        # noqa: E402
import core.hud as hud                               # noqa: E402

SAMPLES = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
FIXED_DIR = os.path.join(SAMPLES, "多次试验总结出的固定刷新点")
RAND_DIR = os.path.join(SAMPLES, "随机箱子位置样本&总路线指引样本")
OUT = os.path.join(config.LOG_DIR, "route_guide")

BASE = os.path.join(FIXED_DIR, "全览图-各个固定刷新点参照标记.png")

# 4 个固定槽位（**面板坐标**，即已减去 MAP_PANEL 左上角）
SLOTS = [
    ("木箱点1", (755, 473)),
    ("木箱点2", (716, 447)),
    ("木箱&瓷瓶点1", (881, 416)),
    ("木箱&瓷瓶点2", (896, 371)),
]
SPAWN_PANEL = (601, 700)        # 出生点（面板坐标，多张随机样本金盘均值）

RANDOM = [
    "路线指引.png", "路线指引V2.png",
    "随机箱子样本2（新手局只会刷两个大箱子）.png",
    "随机箱子样本3.png", "随机箱子样本4（无宝藏房版本）.png",
    "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png",
    "随机箱子样本5.png", "随机箱子样本6.png", "随机箱子样本7.png",
    "随机箱子样本8.png", "随机箱子样本9.png", "随机箱子样本10.png",
    "随机箱子样本11.png",
    "附加：特殊区域雕像交互位置(全览模式）.png",
]


def imread_true(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def to_panel(pt):
    return (int(pt[0] - hud.MAP_PANEL[0]), int(pt[1] - hud.MAP_PANEL[1]))


def main():
    os.makedirs(OUT, exist_ok=True)
    if not os.path.exists(BASE):
        print(f"底图不存在: {BASE}")
        return 1
    img = imread_true(BASE)
    x1, y1, x2, y2 = hud.MAP_PANEL
    panel = img[y1:y2, x1:x2].copy()
    F = 2
    big = cv2.resize(panel, None, fx=F, fy=F, interpolation=cv2.INTER_CUBIC)

    def P(p):
        return (int(p[0] * F), int(p[1] * F))

    # ---- 收集随机样本的玩家盘 + 宝箱 ----
    r = hud.MapReader()
    players, chests = [], []
    for n in RANDOM:
        p = os.path.join(RAND_DIR, n)
        if not os.path.exists(p):
            print(f"[skip] 不存在: {n}")
            continue
        im = imread_true(p)
        if im is None:
            continue
        d = r.read(im)
        if d.get("player"):
            players.append((n, to_panel(d["player"]["center"])))
        for c in d.get("chests", []):
            chests.append((n, to_panel(c["center"]), c["score"]))

    # ---- 画宝箱（红） ----
    for n, pt, sc in chests:
        cv2.circle(big, P(pt), 5, (60, 60, 235), -1, cv2.LINE_AA)
        cv2.circle(big, P(pt), 7, (60, 60, 235), 1, cv2.LINE_AA)
    # ---- 画玩家盘（青） ----
    for n, pt in players:
        cv2.circle(big, P(pt), 6, (230, 210, 40), 1, cv2.LINE_AA)
    # ---- 出生点（黄十字） ----
    sx, sy = P(SPAWN_PANEL)
    cv2.drawMarker(big, (sx, sy), (40, 220, 255), cv2.MARKER_CROSS, 26, 2, cv2.LINE_AA)
    cv2.putText(big, "SPAWN", (sx + 12, sy - 12), cv2.FONT_HERSHEY_SIMPLEX,
                0.6, (40, 220, 255), 2, cv2.LINE_AA)
    # ---- 固定槽位（绿圈 + 编号） ----
    for i, (name, pt) in enumerate(SLOTS, 1):
        c = P(pt)
        cv2.circle(big, c, 12, (80, 255, 80), 2, cv2.LINE_AA)
        cv2.drawMarker(big, c, (80, 255, 80), cv2.MARKER_TILTED_CROSS, 16, 2, cv2.LINE_AA)
        cv2.putText(big, f"#{i} {name}", (c[0] + 16, c[1] + 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (80, 255, 80), 2, cv2.LINE_AA)

    outp = os.path.join(OUT, "slot_overlay.png")
    cv2.imencode(".png", big)[1].tofile(outp)
    print(f"叠加图: {outp}  ({big.shape[1]}x{big.shape[0]})  放大 {F}x，"
          f"面板原点 = {hud.MAP_PANEL[:2]}")

    # ---- 文字统计：槽位附近有没有随机宝箱反复出现 ----
    print(f"\n随机样本玩家盘（面板坐标）{len(players)} 个：")
    for n, pt in players:
        print(f"   {pt}  {n}")
    print(f"\n随机样本宝箱检出（面板坐标，已去重保留全部）{len(chests)} 个：")
    pos = {}
    for n, pt, sc in chests:
        key = (round(pt[0] / 10) * 10, round(pt[1] / 10) * 10)
        pos.setdefault(key, []).append((n, pt, sc))
    for key in sorted(pos, key=lambda k: -len(pos[k])):
        hits = pos[key]
        if len(hits) >= 2:
            print(f"   ~{key} 出现 {len(hits)} 次："
                  f"{[f'{p}@{s:.2f}' for _, p, s in hits]}")
    print("\n只出现 1 次的宝箱（= 完全随机激活）：")
    for key in sorted(pos, key=lambda k: pos[k][0][1][1]):
        hits = pos[key]
        if len(hits) == 1:
            n, p, s = hits[0]
            print(f"   {p} score={s:.3f}  {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
