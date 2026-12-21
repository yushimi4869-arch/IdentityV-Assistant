# -*- coding: utf-8 -*-
"""临时探测：游戏「全览」地图上到底画不画玩家标记？

要回答的唯一问题：
  Q1 全览视图（固定整层平面图）里有没有一个金色标记 = 玩家位置 + 朝向？
  Q2 若有 —— 它和我手上 `MapReader.player`（MAP_PLAYER_BAND hue14-34 橙棕）是不是两种颜色？
  Q3 「我的位置」视图里的玩家标记长什么样？和全览里的是不是同一个东西？

为什么必须先问：用户画的路线指引图 = 一张「全览」地图截图 + 手绘红线。
若全览上有玩家标记 ⇒ 可以「读我在全览图的哪里 → 对照红线 → 得到下一个航点」，
这条路比相机跟随视图做定位简单一个数量级。

⚠️ 只做测量与出图，不做结论；结论以人眼看到 crop 为准。
"""
import os
import sys
import glob
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
PANEL = (470, 60, 1520, 1000)          # (x1,y1,x2,y2) = hud.MAP_PANEL


def imread_u(path):
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(path, im):
    cv2.imencode(".png", im)[1].tofile(path)


def hsv_of(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2HSV)


def gold_mask(hsv):
    """金色带（黄 + 橙黄）。故意放宽，先看有没有东西。"""
    return cv2.inRange(hsv, (18, 90, 150), (75, 255, 255))


def blobs(mask, min_area=60, top=6):
    n, lab, st, cen = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < min_area:
            continue
        out.append(dict(x=int(x), y=int(y), w=int(w), h=int(h), area=int(a),
                        cx=float(cen[i][0]), cy=float(cen[i][1])))
    out.sort(key=lambda d: -d["area"])
    return out[:top]


def report(tag, img, panel=True, crop_pad=90, save_top=True):
    if img is None:
        print(f"[{tag}] 读不到图")
        return None
    H, W = img.shape[:2]
    x1, y1, x2, y2 = PANEL if panel else (0, 0, W, H)
    sub = img[y1:y2, x1:x2]
    hsv = hsv_of(sub)
    m = gold_mask(hsv)
    bs = blobs(m)
    print(f"\n[{tag}] {W}x{H}  面板内金色像素 {int(m.sum())}  组件(>=60px) {len(bs)}")
    for b in bs:
        # 该块在**屏幕**坐标 + 块内 HSV 中位
        sx, sy = b["cx"] + x1, b["cy"] + y1
        sub_m = m[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]] > 0
        px = hsv[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]][sub_m]
        hmed = np.median(px, axis=0) if len(px) else [0, 0, 0]
        print(f"    area={b['area']:6d} bbox_screen=({b['x']+x1},{b['y']+y1},"
              f"{b['w']}x{b['h']}) 中心screen=({sx:.0f},{sy:.0f})  "
              f"HSV中位=({hmed[0]:.0f},{hmed[1]:.0f},{hmed[2]:.0f})")
    if save_top and bs:
        b = bs[0]
        cx, cy = int(b["cx"]) + x1, int(b["cy"]) + y1
        a = max(0, cx - crop_pad); c = min(W, cx + crop_pad)
        d = max(0, cy - crop_pad); e = min(H, cy + crop_pad)
        crop = img[d:e, a:c]
        big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
        p = os.path.join(OUT, f"gold_{tag}.png")
        imwrite_u(p, big)
        print(f"    → 最大块 3x 放大图存 {p}  ({big.shape[1]}x{big.shape[0]})")
    # 顺带存一张「面板 + 金块框」的缩略
    vis = sub.copy()
    for b in bs:
        cv2.rectangle(vis, (b["x"], b["y"]), (b["x"] + b["w"], b["y"] + b["h"]), (0, 0, 255), 3)
    p2 = os.path.join(OUT, f"gold_mask_{tag}.png")
    imwrite_u(p2, vis)
    return bs


print("=" * 72)
print("目录盘点（只列含 frame_*.png 的目录）")
hits = []
for pat in ["logs/**/frame_*.png", "pngshots/**/frame_*.png", "**/_f1?/frame_*.png"]:
    hits += glob.glob(os.path.join(ROOT, pat), recursive=True)
dirs = sorted({os.path.dirname(h) for h in hits})
for d in dirs:
    n = len(glob.glob(os.path.join(d, "frame_*.png")))
    print(f"    {os.path.relpath(d, ROOT)}  ({n} 帧)")

print("\n" + "=" * 72)
print("A. 用户指引图原图（全览）")
report("guide", imread_u(os.path.join(OUT, "guide_original.png")))

print("\n" + "=" * 72)
print("B. 同帧 pngshots/map_f9/map_overview.png")
for p in [os.path.join(ROOT, "pngshots", "map_f9", "map_overview.png")]:
    if os.path.exists(p):
        report("map_f9", imread_u(p))
    else:
        print("  (缺)", p)

print("\n" + "=" * 72)
print("C. 各 frame_* 目录抽 3 帧（看「我的位置」视图里的玩家标记）")
for d in dirs[:6]:
    fs = sorted(glob.glob(os.path.join(d, "frame_*.png")))
    if not fs:
        continue
    tag = os.path.relpath(d, ROOT).replace("\\", "_").replace("/", "_")
    for p in [fs[0], fs[len(fs) // 2], fs[-1]]:
        report(f"{tag}__{os.path.basename(p)[:-4]}", imread_u(p))
