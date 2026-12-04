# -*- coding: utf-8 -*-
"""离线：**手绘路线图（路点坐标系）与真机室内帧是否同一坐标系**。

═══ 这个脚本解决什么问题（2026-10-02 B 班，两轮假设都被推翻后重建）═══

【为什么不能用"路点落可走面比例"（本班踩过，记下来）】
    最初我用「153 路点落在可走面上的比例」当判据，得到真机室内 = 19%、
    手绘路线图 = 98%，据此判定"坐标系不一致"。
    **这个判据是坏的** —— 它没扣掉随机基线：
      · f11 室外帧：可走面 62.9%，随机撒点也有 63.1% 命中 ⇒ 那 100% 毫无信息量；
      · state3 室内：可走面 9.5%，随机基线 9.6%，实得 19% ⇒ **只高了 9.4 个点**；
      · V2 手绘图  ：可走面 12.9%，随机基线 12.8%，实得 98% ⇒ **高了 85.2 个点**。
    ⇒ 有信息量的量是 **「命中率 − 同帧随机基线」的差值（提升）**，不是命中率本身。

【本脚本用的判据】`lift = 路点落可走面% − 同帧随机基线%`
    · lift 高（如 >50）⇒ 路点**贴着**这张图的地板结构 ⇒ 同坐标系
    · lift 低（如 <20）⇒ 路点与地板结构无关 ⇒ **不同坐标系**
    随机基线用固定种子、200 次重采样，保证可复现。

═══ 另有一条更基础的教训（同一个坑）═══
    判断"某帧是什么"之前，必须先确认**帧本身符合前提**：
      · `_f11_frames` 里可走面占 62.9% ⇒ 那是**室外图**（河流/桥/喷泉），
        我一度当成室内帧，于是所有推论都建立在错的前提上。
      · 室内帧的可走面只有 9~16%。
    ⇒ 本脚本把 `可走面占比` 一并打出来，就是为了让下一眼就能看出前提对不对。
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import hud, indoor_route as ir, indoormap as im

S = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
WPS = ir.load_waypoints()
N_RANDOM = 200
SEED = 0


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)


def lift_of(img):
    """返回 (可走面占比%, 路点命中率%, 随机基线%, lift) ；面板不在时返回 None。"""
    mask, origin = im.walkable(img)
    if mask is None:
        return None
    m = np.asarray(mask)
    ox, oy = origin
    avail = float(m.mean() * 100)
    inside = sum(
        1 for x, y in WPS
        if 0 <= int(y - oy) < m.shape[0] and 0 <= int(x - ox) < m.shape[1]
        and m[int(y - oy), int(x - ox)])
    hit = inside / len(WPS) * 100
    rng = np.random.default_rng(SEED)
    base = float(np.mean([
        np.mean([m[q[1], q[0]] for q in
                 rng.integers([0, 0], [m.shape[1], m.shape[0]], size=(len(WPS), 2))]) * 100
        for _ in range(N_RANDOM)]))
    return avail, hit, base, hit - base


def main():
    jobs = [
        ("手绘路线V2（路点来源）", os.path.join(S, "随机箱子位置样本&总路线指引样本", "路线指引V2.png")),
        ("手绘路线原图", os.path.join(S, "随机箱子位置样本&总路线指引样本", "路线指引.png")),
        ("随机箱子样本5", os.path.join(S, "随机箱子位置样本&总路线指引样本", "随机箱子样本5.png")),
        ("真机室内 state3", "logs/state3.png"),
        ("真机室内 state5", "logs/state5.png"),
        ("_f11_00020（★ 实为室外）", "logs/_f11_frames/frame_00020.png"),
    ]
    print(f"{'帧':<26} {'可走面':>7} {'路点命中':>9} {'随机基线':>9} {'lift':>8}  判读")
    for tag, p in jobs:
        if not os.path.isfile(p):
            print(f"{tag:<26}   文件不存在，跳过")
            continue
        img = imread_u(p)
        if img is None:
            print(f"{tag:<26}   解不出图，跳过")
            continue
        r = hud.MapReader().read(img)
        res = lift_of(img)
        if res is None:
            print(f"{tag:<26}   面板不在画面")
            continue
        avail, hit, base, lift = res
        if lift >= 50:
            verdict = "★ 同坐标系（路点贴着地板结构）"
        elif lift >= 25:
            verdict = "△ 弱相关，存疑"
        else:
            verdict = "❌ **不同坐标系**（路点与地板结构无关）"
        premise = "" if avail < 30 else "   ⚠️可走面>30% ⇒ 很可能是**室外图**，别当室内"
        print(f"{tag:<26} {avail:6.1f}% {hit:8.0f}% {base:8.1f}% {lift:+7.1f}  {verdict}{premise}")
    print()
    print("结论（2026-10-02 B 班实测）：")
    print("  · 手绘路线图 V2 的 lift ≈ +85 ⇒ 路点与它同坐标系（本来就该如此，路点从它抠出）")
    print("  · 真机室内帧 lift ≈ +9  ⇒ **路点与真机室内地图不同坐标系**")
    print("⇒ 「室内路线走不动/方向反」的**真因是坐标系不匹配**，")
    print("  而不是「室外标定向量拿到室内」或「视图判别器出错」（这两条本班已分别排除）。")


if __name__ == "__main__":
    main()
