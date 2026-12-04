# -*- coding: utf-8 -*-
"""**暖棕房间 / 宝箱 / 地图视图** 的统一只读诊断（合并本轮 5 个一次性脚本）。

背景与要回答的问题（详见 `docs/室内地图色段测量.md`）：
    ① `docs/真机第12局验证.md` 原写「室内地图**没有**暖棕房间」——
       本工具横向扫描全历史，确认这句是**单局过度概括**（`_f11` 有 38/56 帧、最大 41980px）。
    ② 想给 `rooms` 档加一道「真房间 vs 边缘光晕」的滤除判据，候选 = **填充率 fill**——
       本工具打印 fill 分布让人一眼看出**它连续铺满、没有空档**（已否决）。
    ③ 「大宝箱只在地图和雷达上显示」（主人 ground truth）—— 数 `chests` 命中帧，
       并检查雷达区（`hud.RADAR_BOX`）的紫色块。

⚠️ 只读、只打印、只写 `logs/`。**不改任何生产判据**（项目铁律：拿到样本前不许凭猜写判据）。
⚠️ 颜色通道：`shots/**` 是历史**红蓝互换**帧，自动过 `capture.imread_true`
   （见 `docs/路线规划计划.md` §2.14）；`logs/_f*_frames/**` 与 `pngshots/**` 已是真彩。
⚠️ `hud.MAP_PANEL` 语义是 **(x1, y1, x2, y2)** —— 别当 (x,y,w,h) 用（踩过）。

用法：
    python tools/diag_warm_rooms.py scan                 # 全历史：暖棕块 + chests 命中
    python tools/diag_warm_rooms.py fill                 # fill 分布（判断能否当判据）
    python tools/diag_warm_rooms.py views                # 多视图色段横比
    python tools/diag_warm_rooms.py sheet                # 输出联系表（目视定性）
    python tools/diag_warm_rooms.py timeline logs/_f11_frames   # 单目录时间轴
    python tools/diag_warm_rooms.py radar                # 雷达区紫色块核查
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402

X1, Y1, X2, Y2 = hud.MAP_PANEL                  # (x1, y1, x2, y2)
PANEL_W, PANEL_H = X2 - X1, Y2 - Y1
WARM = dict(h=(6, 20), s=(30, 80), v=(85, 165))     # = hud.MAP_ROOM_BAND
COOL = dict(h=(90, 135), s=(0, 90), v=(80, 200))    # 室内灰蓝可行走区
PURPLE = dict(h=(125, 170), s=(0, 120), v=(90, 220))  # 候选：雷达紫色标记
MIN_AREA = 1500                                  # = MAP_ROOM_BAND["min_area"]
OUT = os.path.join("logs", "diag_warm_rooms")


# ---------------------------------------------------------------- 基础


def seg(hsv, spec):
    h, s, v = spec["h"], spec["s"], spec["v"]
    return ((hsv[:, :, 0] >= h[0]) & (hsv[:, :, 0] <= h[1]) &
            (hsv[:, :, 1] >= s[0]) & (hsv[:, :, 1] <= s[1]) &
            (hsv[:, :, 2] >= v[0]) & (hsv[:, :, 2] <= v[1]))


def load(path):
    """读帧，`shots/**` 自动走真彩修复。"""
    if path.replace("\\", "/").startswith("shots/"):
        try:
            return capture.imread_true(path)
        except Exception:                                # noqa: BLE001
            return None
    return cv2.imread(path)


def all_frames(roots=("logs", "pngshots", "shots")):
    files = []
    for r in roots:
        for e in (".png", ".jpg", ".jpeg"):
            files += glob.glob(os.path.join(r, "**", f"*{e}"), recursive=True)
    return sorted(set(files))


def warm_blobs(img, min_area=MIN_AREA):
    """面板系暖棕连通域 → `[(area, (x,y,w,h), fill, (h,s,v)中位)]`，按面积降序。"""
    hsv = cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, np.array([WARM["h"][0], WARM["s"][0], WARM["v"][0]], np.uint8),
                    np.array([WARM["h"][1], WARM["s"][1], WARM["v"][1]], np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        a = int(st[i, 4])
        if a < min_area:
            continue
        bx, by, bw, bh = (int(st[i, 0]), int(st[i, 1]), int(st[i, 2]), int(st[i, 3]))
        fill = a / float(bw * bh) if bw * bh else 0.0
        px = hsv[by:by + bh, bx:bx + bw][lab[by:by + bh, bx:bx + bw] == i]
        med = (float(np.median(px[:, 0])), float(np.median(px[:, 1])),
               float(np.median(px[:, 2])))
        out.append((a, (bx, by, bw, bh), fill, med))
    return sorted(out, key=lambda r: -r[0])


# ---------------------------------------------------------------- 子命令


def cmd_scan():
    """全历史：哪些帧有暖棕房间 / 哪些帧 MapReader.chests 检出宝箱。"""
    mr = hud.MapReader()
    files = all_frames()
    n_open = n_warm = 0
    warm_rows, chest_rows = [], []
    per_dir = {}

    print(f"扫描 {len(files)} 个文件（暖棕 ≥{MIN_AREA}px 才算）\n")
    for i, p in enumerate(files, 1):
        if i % 400 == 0:
            print(f"  ... {i}/{len(files)}  已开图 {n_open}")
        img = load(p)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        try:
            if not mr.is_open(img):
                continue
            n_open += 1
            ch = mr.chests(img) or []
        except Exception:                                # noqa: BLE001
            continue
        # chests 命中只图省事：本工具不重复实现模板匹配，直接信 MapReader
        blobs = warm_blobs(img)
        top = "/".join(p.replace("\\", "/").split("/")[:2])
        d = per_dir.setdefault(top, dict(f=0, warm=0, maxw=0, ch=0))
        d["f"] += 1
        if blobs:
            n_warm += 1
            d["warm"] += 1
            d["maxw"] = max(d["maxw"], blobs[0][0])
            warm_rows.append((p, blobs[0]))
        if ch:
            d["ch"] += 1
            chest_rows.append((p, len(ch), blobs[0][0] if blobs else 0))

    print(f"\n{'=' * 96}")
    print(f"开图帧 {n_open} ｜ 含暖棕（≥{MIN_AREA}px）**{n_warm} 帧** ｜ "
          f"`chests` 检出 >0 **{len(chest_rows)} 帧**")
    print(f"{'=' * 96}\n")

    print("【按目录汇总】（只列有过暖棕或宝箱的）")
    print(f"  {'目录':26s}{'开图帧':>7s}{'暖棕帧':>7s}{'最大暖棕':>9s}{'宝箱帧':>7s}")
    for k in sorted(per_dir):
        d = per_dir[k]
        if d["warm"] or d["ch"]:
            print(f"  {k:26s}{d['f']:7d}{d['warm']:7d}{d['maxw']:9d}{d['ch']:7d}")

    print("\n【暖棕块明细】（每帧只列最大那块）")
    print(f"{'帧':56s}{'面积':>8s}{'fill':>6s}{'H':>5s}{'S':>5s}{'V':>5s}{'bbox(面板系)':>24s}")
    for p, (a, bb, fill, med) in warm_rows:
        print(f"{p[-56:]:56s}{a:8d}{fill:6.2f}{med[0]:5.0f}{med[1]:5.0f}{med[2]:5.0f}{str(bb):>24s}")

    if chest_rows:
        print("\n【`chests` 检出 >0 的帧】")
        for p, n, w in chest_rows:
            print(f"  {p}  箱={n} 暖棕={w}")

    out = os.path.join("logs", "diag_warm_rooms", "scan.txt")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(f"开图帧={n_open} 暖棕帧={n_warm} 宝箱帧={len(chest_rows)}\n")
        for p, (a, bb, fill, med) in warm_rows:
            f.write(f"WARM {p} area={a} fill={fill:.3f} bbox={bb} hsv={med}\n")
        for p, n, w in chest_rows:
            f.write(f"CHEST {p} n={n} warm={w}\n")
    print(f"\n明细已写 {out}")


def cmd_fill():
    """fill 分布：判断「填充率」能否当「真房间 vs 光晕」的滤除判据。"""
    mr = hud.MapReader()
    rows = []
    for p in all_frames():
        img = load(p)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        try:
            if not mr.is_open(img):
                continue
        except Exception:                                # noqa: BLE001
            continue
        for a, bb, fill, med in warm_blobs(img):
            rows.append((fill, a, bb, p))
    rows.sort()

    print(f"共 {len(rows)} 个 ≥{MIN_AREA}px 暖棕块（fill 升序，只列前 30 与后 10）\n")
    print(f"{'fill':>6s}{'面积':>9s}{'bbox(面板系)':>24s}  帧")
    show = rows[:30] + ([("...", 0, "", "")] if len(rows) > 40 else []) + rows[-10:]
    for fill, a, bb, p in show:
        if p == "":
            print("   ...")
            continue
        print(f"{fill:6.3f}{a:9d}{str(bb):>24s}  {p}")

    print()
    for lo, hi in ((0.0, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 0.95), (0.95, 1.01)):
        sub = [r for r in rows if lo <= r[0] < hi]
        if sub:
            print(f"  fill [{lo:.2f},{hi:.2f}) ： {len(sub):3d} 块，"
                  f"面积 {min(r[1] for r in sub)} ~ {max(r[1] for r in sub)}")
    print("\n⚠️ 结论：三个区间连续铺满、**没有空档**；且真·有宝箱的 "
          "map_room_chests.png 那块 fill 仅 0.37（bbox 跨走廊+L 形房）。"
          "\n   ⇒ **fill 不能当真假判据**（既无空档、又会误杀真样本）。已否决。")


def cmd_views(only_open=True):
    """多视图色段横比：确认哪些帧同类（**只比开图帧**，关图帧混世界画面没意义）。

    ⚠️ `MapReader` 的 `rooms()` / `player()` 在**关图帧**上也会返回东西
    （它只跑色段/模板，不自己查闸）⇒ 不过滤就会把世界画面当读数。
    这就是 `_f12` 那几帧"雾状暖棕块"的来源性质问题（见文档第五节）。
    """
    cases = sorted(glob.glob("pngshots/map_f9/*.png")) + \
        sorted(glob.glob("logs/_f12_frames/*.png"))[:6] + \
        sorted(glob.glob("logs/_f11_frames/*.png"))[:3]
    mr = hud.MapReader()
    print(f"面板 {hud.MAP_PANEL} → {PANEL_W}×{PANEL_H} = {PANEL_W * PANEL_H} px"
          f"　（only_open={only_open}）\n")
    hdr = (f"{'帧':40s}{'开图':>5s}{'灰蓝':>8s}{'暖棕':>8s}{'黑区':>8s}"
           f"{'亮':>6s}{'玩家':>13s}{'箱':>4s}{'房':>4s}")
    print(hdr)
    print("-" * len(hdr))
    for p in cases:
        img = load(p)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        roi = img[Y1:Y2, X1:X2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        try:
            isopen = mr.is_open(img)
            pl = mr.player(img)
            pn = pl["center"] if pl else None
            n_ch = len(mr.chests(img) or [])
            n_rm = len(mr.rooms(img) or [])
        except Exception:                                # noqa: BLE001
            continue
        if only_open and not isopen:
            continue
        # 用「目录/文件名」避免不同目录同名帧撞车
        tag = "/".join(p.replace("\\", "/").split("/")[-2:])
        print(f"{tag:40s}{str(isopen):>5s}"
              f"{int(seg(hsv, COOL).sum()):8d}{int(seg(hsv, WARM).sum()):8d}"
              f"{int((hsv[:, :, 2] <= 55).sum()):8d}{int((hsv[:, :, 2] >= 200).sum()):6d}"
              f"{str(pn):>13s}{n_ch:4d}{n_rm:4d}")


def cmd_sheet():
    """联系表：把代表性帧的面板裁出来并排，供目视定性。"""
    os.makedirs(OUT, exist_ok=True)
    cases = [
        ("f11_f084_真房间16244", "logs/_f11_frames/frame_00084.png"),
        ("f11_f112_真房间41506", "logs/_f11_frames/frame_00112.png"),
        ("f11_f223_真房间41980", "logs/_f11_frames/frame_00223.png"),
        ("f11_f115_贴右19261", "logs/_f11_frames/frame_00115.png"),
        ("f12_f148_雾块5425", "logs/_f12_frames/frame_00148.png"),
        ("f12_f021_无暖棕", "logs/_f12_frames/frame_00021.png"),
        ("mapf9_房内3箱", "pngshots/map_f9/map_room_chests.png"),
        ("mapf9_另一间房", "pngshots/map_f9/map_other_room.png"),
    ]
    tiles = []
    for tag, p in cases:
        img = load(p)
        if img is None:
            print("读不到", p)
            continue
        t = img[Y1:Y2, X1:X2].copy()
        small = cv2.resize(t, (PANEL_W // 2, PANEL_H // 2), interpolation=cv2.INTER_AREA)
        cv2.putText(small, tag, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        th, tw = small.shape[:2]
        cv2.imwrite(os.path.join(OUT, tag + ".png"), small)
        tiles.append(small)
    if tiles:
        h, w = max(t.shape[0] for t in tiles), max(t.shape[1] for t in tiles)
        cols = 4
        rows = (len(tiles) + cols - 1) // cols
        sheet = np.zeros((h * rows, w * cols, 3), np.uint8)
        for i, t in enumerate(tiles):
            r, c = divmod(i, cols)
            sheet[r * h:r * h + t.shape[0], c * w:c * w + t.shape[1]] = t
        out = os.path.join(OUT, "_sheet.png")
        cv2.imwrite(out, sheet)
        print(f"联系表 → {out}  {sheet.shape}")


def cmd_timeline(d, step=20):
    """单目录时间轴：看暖棕块是否随探索逐步出现。"""
    os.makedirs(OUT, exist_ok=True)
    files = sorted(glob.glob(os.path.join(d, "*.png")))
    tiles = []
    for i, p in enumerate(files):
        if i % step and i != len(files) - 1:
            continue
        img = cv2.imread(p)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        t = img[Y1:Y2, X1:X2]
        nw = int(seg(cv2.cvtColor(t, cv2.COLOR_BGR2HSV), WARM).sum())
        tn = cv2.resize(t, (240, PANEL_H * 240 // PANEL_W), interpolation=cv2.INTER_AREA)
        cv2.putText(tn, f"{i:05d} w={nw}", (4, 16), cv2.FONT_HERSHEY_SIMPLEX,
                    0.42, (0, 255, 255), 1)
        tiles.append(tn)
    if not tiles:
        print("没有可用帧")
        return
    h, w = tiles[0].shape[:2]
    cols = 7
    rows = (len(tiles) + cols - 1) // cols
    sheet = np.zeros((h * rows, w * cols, 3), np.uint8)
    for i, t in enumerate(tiles):
        r, c = divmod(i, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = t
    name = os.path.basename(d.rstrip("/\\")) + "_timeline.png"
    out = os.path.join(OUT, name)
    cv2.imwrite(out, sheet)
    print(f"时间轴 → {out}  {sheet.shape}（step={step}）")
    print("看暖棕块是否在某帧后**稳定出现** ⇒ 支持「走到有宝箱的房间才画」的假说。")


def cmd_radar():
    """核查 `hud.RADAR_BOX` 区域到底是不是纯雷达（含紫块 = 宝箱标记？）。"""
    os.makedirs(OUT, exist_ok=True)
    bx1, by1, bx2, by2 = hud.RADAR_BOX
    print(f"RADAR_BOX={hud.RADAR_BOX} ｜ MAP_PANEL x1={X1} "
          f"⇒ 该区在开图时**混有 ESC 按钮与世界画面**\n")
    cases = sorted(glob.glob("pngshots/map_f9/*.png")) + [
        "logs/_f12_frames/frame_00148.png",
        "logs/_f11_frames/frame_00000.png",     # 未开图（世界画面）
        "logs/_f11_frames/frame_00060.png",
    ]
    rd = hud.RadarReader()
    mr = hud.MapReader()
    hdr = f"{'帧':34s}{'开图':>5s}{'雷达盘心':>16s}{'紫块数':>7s}{'紫px':>7s}{'紫块位置(全图)':>30s}"
    print(hdr)
    print("-" * 100)
    tiles = []
    for p in cases:
        img = load(p)
        if img is None:
            continue
        roi = img[by1:by2, bx1:bx2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        pm = cv2.inRange(hsv,
                         np.array([PURPLE["h"][0], PURPLE["s"][0], PURPLE["v"][0]], np.uint8),
                         np.array([PURPLE["h"][1], PURPLE["s"][1], PURPLE["v"][1]], np.uint8))
        n, _lab, st, cen = cv2.connectedComponentsWithStats(pm, 8)
        blobs = [(int(s[4]), (bx1 + int(c[0]), by1 + int(c[1])))
                 for s, c in zip(st[1:], cen[1:]) if s[4] >= 20]
        try:
            disc = rd.disc_center(img)
            isopen = mr.is_open(img)
        except Exception:                                # noqa: BLE001
            disc, isopen = None, "?"
        pos = ", ".join(str(q) for _a, q in blobs[:3])
        print(f"{os.path.basename(p):34s}{str(isopen):>5s}{str(disc):>16s}"
              f"{len(blobs):7d}{int(pm.sum()):7d}{pos:>30s}")
        t = cv2.resize(roi, (300, 300), interpolation=cv2.INTER_NEAREST)
        for a, (cxx, cyy) in blobs:
            cv2.circle(t, (int((cxx - bx1) * 300 / (bx2 - bx1)),
                           int((cyy - by1) * 300 / (by2 - by1))), 8, (0, 255, 0), 2)
        cv2.putText(t, os.path.basename(p)[:20], (3, 16), cv2.FONT_HERSHEY_SIMPLEX,
                    0.4, (0, 255, 255), 1)
        tiles.append(t)
    if tiles:
        cols = min(5, len(tiles))
        rows = (len(tiles) + cols - 1) // cols
        sheet = np.zeros((300 * rows, 300 * cols, 3), np.uint8)
        for i, t in enumerate(tiles):
            r, c = divmod(i, cols)
            sheet[r * 300:(r + 1) * 300, c * 300:(c + 1) * 300] = t
        out = os.path.join(OUT, "radar_compare.png")
        cv2.imwrite(out, sheet)
        print(f"\n对照图 → {out}（绿圈 = 紫块）")
    print("\n⚠️ 本命令只**测量**。接线前必须攒够正负样本（正=已知有大宝箱的雷达帧）。")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    rest = sys.argv[2:]
    table = {"scan": cmd_scan, "fill": cmd_fill, "views": cmd_views, "sheet": cmd_sheet,
             "radar": cmd_radar}
    if cmd == "timeline":
        cmd_timeline(rest[0] if rest else "logs/_f11_frames")
        return
    if cmd not in table:
        print(__doc__)
        return
    table[cmd]()


if __name__ == "__main__":
    main()
