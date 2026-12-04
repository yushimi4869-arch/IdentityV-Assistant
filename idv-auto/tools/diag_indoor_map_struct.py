# -*- coding: utf-8 -*-
"""只读诊断：室内地图到底画了些什么（**为"地图识别"寻路定方案**）。

背景（主人 2026-10-01 真机反馈）：
    「卡在了一个房间的**栅栏**处，**不能只靠地图雷达，也要靠地图识别才行**」

本工具回答四个问题，全部基于真机已录帧 `logs/_f11_frames`（不碰游戏、不发输入）：
  ① 地图面板里到底有几种颜色区域（暖棕 / 冷蓝灰 / 纯黑 / 亮色描边），各占多少像素？
  ② 玩家标记落在哪一类里？它是"房间内部"还是"房间边界"？
  ③ 暖棕房间与冷蓝灰区域之间**有没有一条可识别的分隔带**（= 墙/栅栏/门框）？
  ④ 把"非纯黑"当成「已探明区域」，它是不是一个连通域？连通域之间的缺口在哪？

用法：
    python tools/diag_indoor_map_struct.py                 # 扫全部地图帧，打统计
    python tools/diag_indoor_map_struct.py --ascii 114     # 额外把第 114 帧打成字符画
    python tools/diag_indoor_map_struct.py --overlay 114   # 存一张分类着色图便于目视
"""
import argparse
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import hud, vision                                   # noqa: E402

FRAMES = os.path.join("logs", "_f11_frames")


def classify(img):
    """把地图面板分成 5 类，返回 (标签图, 各占比 dict)。

    类别（阈值来源见下方实测记录，**改之前先回看 `--ascii` 的输出**）：
        W 暖棕地板   —— `hud.MAP_ROOM_BAND`（= 有宝箱的房间），实测 HSV ≈ (10~17, 33~64, 100~149)
        c 冷蓝灰地板 —— 低饱和 + 中亮度，H 落在 90~130（蓝青一侧）
        L 亮描边     —— 高亮度低饱和（墙线 / 门窗框 / 房间轮廓）
        K 纯黑       —— 未探明 / 地图外
        . 其他
    """
    x1, y1, x2, y2 = hud.MAP_PANEL
    roi = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    warm = ((H >= 6) & (H <= 22) & (S >= 25) & (S <= 90) & (V >= 80) & (V <= 175))
    cool = ((H >= 90) & (H <= 135) & (S <= 90) & (V >= 80) & (V <= 200))
    bright = (V >= 195) & (S <= 90)
    dark = (V < 55)

    lab = np.zeros(H.shape, np.uint8)          # 0 = 其他
    lab[warm] = 1
    lab[cool] = 2
    lab[bright] = 3
    lab[dark] = 4
    n = float(H.size)
    frac = {"warm": float(warm.sum()) / n, "cool": float(cool.sum()) / n,
            "bright": float(bright.sum()) / n, "dark": float(dark.sum()) / n}
    return lab, frac


def explored_mask(lab):
    """「已探明区域」= 暖棕 ∪ 冷蓝灰 ∪ 亮描边（**纯黑 = 未探明**，这是地图的语义）。"""
    return np.isin(lab, (1, 2, 3)).astype(np.uint8)


def ascii_map(lab, cols=88, rows=46):
    chars = {0: " ", 1: "W", 2: "c", 3: "=", 4: "."}
    h, w = lab.shape
    out = []
    for r in range(rows):
        y0, y1 = int(r * h / rows), max(int(r * h / rows) + 1, int((r + 1) * h / rows))
        line = ""
        for c in range(cols):
            x0, x1 = int(c * w / cols), max(int(c * w / cols) + 1, int((c + 1) * w / cols))
            blk = lab[y0:y1, x0:x1].ravel()
            # 亮描边优先显示（它才是"墙/框"的线索），其次暖棕、冷蓝、黑
            for code, ch in ((3, "="), (1, "W"), (2, "c"), (4, ".")):
                if (blk == code).mean() >= 0.30:
                    line += ch
                    break
            else:
                line += " "
        out.append(line)
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=FRAMES)
    ap.add_argument("--ascii", type=int, default=None, help="把该帧号打成字符画")
    ap.add_argument("--overlay", type=int, default=None, help="把该帧号存分类着色图")
    ap.add_argument("--limit", type=int, default=0, help="只扫前 N 张地图帧（0=全部）")
    args = ap.parse_args()

    mr = hud.MapReader()
    files = sorted(f for f in os.listdir(args.dir) if f.endswith(".png"))
    rows = []
    for f in files:
        img = cv2.imread(os.path.join(args.dir, f))
        if img is None or not mr.is_open(img):
            continue
        lab, frac = classify(img)
        exp = explored_mask(lab)
        n, _, st, _ = cv2.connectedComponentsWithStats(exp, 8)
        # 最大连通域（跳掉背景 0）
        areas = sorted((int(st[k, 4]) for k in range(1, n)), reverse=True)
        big = areas[0] if areas else 0
        plume = mr.player(img)
        inside = None
        if plume:
            px, py = plume["center"]
            inside = int(exp[py - hud.MAP_PANEL[1], px - hud.MAP_PANEL[0]])
        rows.append((f, frac, len(areas), big, int(exp.sum()), plume and plume["center"], inside))
        if args.limit and len(rows) >= args.limit:
            break

    print("帧            暖棕%   冷蓝%   亮描边% 纯黑%  连通域数 最大连通 已探明px 玩家      在已探明内")
    for f, fr, nc, big, tot, pc, ins in rows:
        print("%-14s %6.2f %6.2f %7.2f %6.2f %7d %9d %8d %-10s %s"
              % (f, fr["warm"] * 100, fr["cool"] * 100, fr["bright"] * 100,
                 fr["dark"] * 100, nc, big, tot, str(pc), ins))

    if rows:
        agg = {k: float(np.mean([r[1][k] for r in rows])) for k in ("warm", "cool", "bright", "dark")}
        print("\n均值：暖棕 %.2f%% / 冷蓝 %.2f%% / 亮描边 %.2f%% / 纯黑 %.2f%%（共 %d 帧地图帧）"
              % (agg["warm"] * 100, agg["cool"] * 100, agg["bright"] * 100,
                 agg["dark"] * 100, len(rows)))
        nb = [r[2] for r in rows]
        print("「已探明区域」连通域数：min %d / max %d（>1 说明地图上本来就有**分离的房间块**）"
              % (min(nb), max(nb)))

    if args.ascii is not None:
        f = "frame_%05d.png" % args.ascii
        img = cv2.imread(os.path.join(args.dir, f))
        lab, frac = classify(img)
        print("\n=== %s 分类字符画（W 暖棕 / c 冷蓝灰 / = 亮描边 / . 纯黑）===" % f)
        print(ascii_map(lab))
        plume = mr.player(img)
        if plume:
            px, py = plume["center"]
            print("玩家标记 center=%s box=%s" % (plume["center"], plume["box"]))

    if args.overlay is not None:
        f = "frame_%05d.png" % args.overlay
        img = cv2.imread(os.path.join(args.dir, f))
        lab, frac = classify(img)
        colors = {0: (40, 40, 40), 1: (60, 130, 240), 2: (200, 160, 60),
                  3: (60, 255, 60), 4: (0, 0, 0)}
        show = np.zeros(lab.shape + (3,), np.uint8)
        for k, v in colors.items():
            show[lab == k] = v
        out = os.path.join("logs", "diag_struct_%05d.png" % args.overlay)
        cv2.imwrite(out, show)
        print("\n分类着色图已存：%s（暖棕=橙 / 冷蓝=蓝青 / 亮描边=绿 / 黑=黑）" % out)


if __name__ == "__main__":
    main()
