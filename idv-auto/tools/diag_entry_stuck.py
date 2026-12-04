# -*- coding: utf-8 -*-
"""只读：EntryNode「卡死在墙角」诊断 —— 量玩家与内墙开口的相对位置。

━━ 要回答的问题（2026-10-03，**不许猜**）━━
`_p8` 的 EntryNode 点 1 连续 5 次卡死在 `base(952,458)`、绕障离不开，
但**方向标定健康**（W/D 正交 91°）⇒ 不是"选键错"。要分清是「撞墙」还是「别的」。
2026-09-30 也卡在 `base(953,458)`（`core/node_nav.py:167`）—— **同一个世界点**。

结论（本工具实测 `logs/_p8_frames/frame_00023.png`）：
  · 屏幕 x=1070 有一条**连续 334px 的竖实墙**（y 204~538），换算 base `x≈967, y∈[123,457]`；
  · 玩家 `base(952,458)` = 紧贴该墙的**下端点**（墙底 base y=457、开口 y≥458）；
  · 与 `config.ENTRY_NODE` 注释记的「内墙 base x=966~971，开口 y=(458,559)、中心≈509」吻合。
  ⇒ **卡死真因 = 贴在内墙开口上沿的墙角**，向东走撞墙底端；
    要过去得**先向南到开口中心 y≈508，再向东穿**（这正是 config 里
    「先对齐开口高度、再向东平穿开口」的既有结论，首点 (940,508) 就是为此设计的）。

━━ ⚠️⚠️ 判墙必须按**竖直连续性**直量原图，别过形态学掩码（本班踩过的两个坑）━━
  ① 第一版在 base 画布上用 `diag_waypoint_clear.wall_mask`（`MIN_WALL_PX` 长核
     + 玩家 box±PAD 挖除）量，报「卡死高度无墙」，与肉眼所见的竖线**正好相反**：
       · 玩家 box 挖除把墙在玩家高度处**挖断**；
       · 长核开运算再把被打断的墙段**整段吃掉**（<60px 就不算墙）。
  ② 第二版改成「第一个灰白像素 ≥20 的列」，又先撞上散点噪声（frame_00022 选中
     x=1060 的杂块、真墙在 x=1069），把真墙判成"不是墙"。
  ⇒ 正解：**在窗口内搜「竖直连续最长」的那一列**，再用 `classify_wall()` 判读。
     形态学只适合**跨帧聚合找墙的稳定位置**（那是 `diag_waypoint_clear` 的用途）。

用法：
    python tools/diag_entry_stuck.py logs/_p8_frames/frame_00023.png
    python tools/diag_entry_stuck.py logs/_p8_frames/*.png      # 多帧
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import config  # noqa: E402
from core.hud import MapReader  # noqa: E402
from core.map_landmark import MapLandmarkReader  # noqa: E402

#: 墙 = 灰白且低饱和（与 `diag_waypoint_clear` 同阈值，**别拍脑袋改**）
WALL_VAL = 100
WALL_SAT = 55
#: 竖直连续多少 px 才算「墙」—— 实墙实测连续 306~362px，散点噪声 <20px。
#: 取 60：远高于噪声、远低于实墙，两侧余量都足（**别贴着任一侧取**）。
WALL_MIN_PX = 60
#: 玩家正东多少 px 内算「贴脸」—— 实测卡死帧 gap=13~15px。
WALL_FACE_PX = 16


def imreadp(p):
    """按字节读图 —— 中文路径下 `cv2.imread` 会返回 None。"""
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def classify_wall(gap, run_len):
    """墙判据（**纯函数**，钉子测的就是它，别把逻辑埋进 `analyze`）。

    `gap`     玩家到最长竖段的水平距离（px）；
    `run_len` 该竖段的竖直连续长度（px）。

    返回 `(kind, 一句话)`，`kind ∈ {"no_wall", "wall_face", "wall_far"}`。
    """
    if run_len < WALL_MIN_PX:
        return ("no_wall",
                "正东有灰白块但竖直连续最长仅 %dpx —— 不是墙（散点/轮廓噪声）" % run_len)
    if gap <= WALL_FACE_PX:
        return ("wall_face",
                "★ 贴墙角（正东 %dpx 处有竖实墙，长 %dpx）" % (gap, run_len))
    return ("wall_far",
            "正东 %dpx 处有竖实墙（长 %dpx）—— 不在贴脸距离" % (gap, run_len))


def wall_mask_pixels(img):
    """墙的布尔掩码（屏幕坐标，**不做形态学**）。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    return (g >= WALL_VAL) & (hsv[:, :, 1] <= WALL_SAT)


def longest_run(img, x):
    """整列最长连续灰白段 → `(y0, y1, 长度)`。"""
    col = wall_mask_pixels(img)[:, x].astype(np.uint8)
    best = cur = y0 = ybest = 0
    for y in range(len(col)):
        if col[y]:
            if cur == 0:
                y0 = y
            cur += 1
            if cur > best:
                best, ybest = cur, y0
        else:
            cur = 0
    return (ybest, ybest + best, best)


def longest_run_near(img, x, span=3):
    """`x±span` 列里最长的那一段 → `(y0, y1, 长度)`。

    ⚠️ 为什么要取邻近列：玩家**视野扇形**是半透明白色，会把正前方那几列的墙
       灰度压下去 ⇒ 单列看会得到「竖直连续只有 8~10px」的**假阴性**
       （2026-10-03 实测 frame_00020/22 就是这样，而 frame_00023 同一堵墙量到 334px）。
       墙是**竖直连续**的，取邻近列不会把散点误判成墙（散点过不了连续性）。
    """
    best = (0, 0, 0)
    for xx in range(max(0, x - span), x + span + 1):
        r = longest_run(img, xx)
        if r[2] > best[2]:
            best = r
    return best


def find_wall_east(img, px, span=0, reach=90):
    """玩家正东方 `reach` px 内**竖直连续最长**的那一列。

    返回 `(gap, run)`：`gap` = 到玩家的水平距离；`run` = `(y0, y1, 长度)`。
    找不到达标的墙时 `gap` 给 `reach`（当作"不在贴脸距离"，`classify_wall` 会落到 no_wall）。

    ⚠️ 别退回去用「第一个灰白像素 ≥20 的列」—— 那会先撞上散点/轮廓噪声
       （实测 frame_00022 就选中 x=1060 的杂块、真墙在 x=1069）。
       墙的定义就是**竖直连续**，直接按它搜。
    """
    best_run, best_x = (0, 0, 0), None
    for x in range(px, px + reach):
        r = longest_run_near(img, x, span=span)
        if r[2] > best_run[2]:
            best_run, best_x = r, x
    gap = (best_x - px) if (best_x is not None and best_run[2] >= WALL_MIN_PX) else reach
    return gap, best_run


def analyze(path):
    """量一帧，返回结论 dict（`found` / `player` / `base` / `kind` / `verdict`）。"""
    img = imreadp(path)
    if img is None:
        return {"found": False, "why": "读不出图"}
    mr, lm = MapReader(), MapLandmarkReader(config.ENTRY_NODE)
    d = mr.read(img)
    if not d.get("found"):
        return {"found": False, "why": "地图没读通"}
    l = lm.read(img, d)
    dx, dy = (l["offset"] if l.get("found") else (None, None))
    p = d.get("player") or {}
    pc = p.get("center")
    if not pc:
        return {"found": False, "why": "没读到玩家标记"}
    px, py = int(pc[0]), int(pc[1])
    base = (round(pc[0] - dx, 1), round(pc[1] - dy, 1)) if dx is not None else None

    gap, run = find_wall_east(img, px)
    kind, verdict = classify_wall(gap, run[2])

    return {"found": True, "player": (px, py), "base": base, "offset": (dx, dy),
            "wall_gap": gap, "wall_run": run, "kind": kind, "verdict": verdict}


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__)
        return 1
    for path in argv:
        r = analyze(path)
        print(f"\n=== {os.path.basename(path)} ===")
        if not r["found"]:
            print(f"  {r['why']}")
            continue
        print(f"  玩家屏幕 = {r['player']}   base = {r['base']}   offset = {r['offset']}")
        print(f"  判读：{r['verdict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
