# -*- coding: utf-8 -*-
"""临时探测：地图帧里玩家标记（金黄圆盘+灰扇）的**全量普查** —— 全览 vs 我的位置。

要回答（按重要性）：
  Q1 全览视图（整层平面图）到底画不画玩家标记？
     hud.py L504-506 断言「全览视图下没有玩家标记 ⇒ player=None 是正常的」，
     但主人指引图 + pngshots/map_f9 放大后**都看得到金黄圆盘 + 灰扇**。
     这两条必须判一个死活。
  Q2 若画：面积分布是多少？（MAP_PLAYER_BAND.min_area=400 是否把它拒了）
  Q3 「全览 / 我的位置」怎么自动分？给路线执行做视图闸。

方法：过 hud.MapReader 的闸 → 放宽色段（hue14-40/sat≥120/val≥140）取**最大**金黄块 →
出 crop 人眼核对（网格图）。同时记录暖棕房间总面积（视缩放代理）。
⚠️ 先出图、后下结论；判据以人眼看到 crop 为准。
"""
import os
import sys
import glob
import json
import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "logs", "route_guide")
PANEL = (470, 60, 1520, 1000)
os.makedirs(OUT, exist_ok=True)

from core import hud  # noqa: E402

RELAX = dict(lo=(14, 120, 140), hi=(40, 255, 255))


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


def largest_gold(img, min_area=15):
    sub = img[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, RELAX["lo"], RELAX["hi"])
    n, lab, st, cen = cv2.connectedComponentsWithStats(m, 8)
    cands = [(int(st[i, 4]), int(st[i, 0]), int(st[i, 1]), int(st[i, 2]), int(st[i, 3]))
             for i in range(1, n) if st[i, 4] >= min_area]
    if not cands:
        return None
    cands.sort(reverse=True)
    a, x, y, w, h = cands[0]
    msk = (lab[y:y + h, x:x + w] == 0)
    px = sub[y:y + h, x:x + w]
    # 该组件自身的像素（用 label 定位）
    idx = [i for i in range(1, n) if st[i, 4] == a and st[i, 0] == x and st[i, 1] == y][0]
    sel = (lab[y:y + h, x:x + w] == idx)
    hsvpx = hsv[y:y + h, x:x + w][sel]
    med = np.median(hsvpx, axis=0)
    return dict(area=a, x=x + PANEL[0], y=y + PANEL[1], w=w, h=h,
                hsv=(float(med[0]), float(med[1]), float(med[2])),
                n_blobs=len(cands),
                other=[c[0] for c in cands[1:6]])


def warm_area(img):
    band = hud.MAP_ROOM_BAND
    sub = img[PANEL[1]:PANEL[3], PANEL[0]:PANEL[2]]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (band["hue"][0], band["sat_min"], band["val_min"]),
                    (band["hue"][1], band["sat_max"], band["val_max"]))
    return int(m.sum())


def crop_px(img, cx, cy, pad=80, size=200):
    a, b = max(0, cx - pad), min(1920, cx + pad)
    d, e = max(0, cy - pad), min(1080, cy + pad)
    c = img[d:e, a:b].copy()
    return cv2.resize(c, (size, size), interpolation=cv2.INTER_NEAREST)


def main():
    files = []
    for d in sorted(glob.glob(os.path.join(ROOT, "pngshots", "*"))):
        if os.path.isdir(d):
            files += sorted(glob.glob(os.path.join(d, "*.png")))
    files += sorted(glob.glob(os.path.join(OUT, "guide_original.png")))
    for d in sorted(glob.glob(os.path.join(ROOT, "logs", "_f*_frames"))):
        fs = sorted(glob.glob(os.path.join(d, "frame_*.png")))
        if fs:
            files += [fs[0], fs[len(fs) // 2], fs[-1]]
    print(f"候选 {len(files)} 张")

    reader = hud.MapReader()
    recs = []
    tiles = []
    for f in files:
        img = imread_u(f)
        if img is None or img.shape[:2] != (1080, 1920):
            continue
        if not reader.is_open(img):
            continue
        g = largest_gold(img)
        rec = dict(file=os.path.relpath(f, ROOT), warm=warm_area(img),
                   gold=None if g is None else dict(
                       area=g["area"], w=g["w"], h=g["h"], x=g["x"], y=g["y"],
                       hsv=[round(v) for v in g["hsv"]], n_blobs=g["n_blobs"],
                       other=g["other"]))
        recs.append(rec)
        if g is not None:
            t = crop_px(img, g["x"] + g["w"] // 2, g["y"] + g["h"] // 2)
            cv2.putText(t, str(g["area"]), (4, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)
            cv2.putText(t, f"{g['w']}x{g['h']}", (4, 190), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 2)
            tiles.append(t)

    print(f"过闸地图帧 {len(recs)}")
    with open(os.path.join(OUT, "gold_census.json"), "w", encoding="utf-8") as fh:
        json.dump(recs, fh, ensure_ascii=False, indent=1)

    print("\nfile                                          warm    gold area  w x h     @x,y")
    for r in recs:
        g = r["gold"]
        if g is None:
            print(f"{r['file'][:44]:44s} {r['warm']:7d}    --")
        else:
            print(f"{r['file'][:44]:44s} {r['warm']:7d} {g['area']:9d}  {g['w']:3d}x{g['h']:<3d}  "
                  f"({g['x']},{g['y']})  n={g['n_blobs']} HSV=({g['hsv'][0]},{g['hsv'][1]},{g['hsv'][2]})")

    if tiles:
        cols = 8
        rows_n = (len(tiles) + cols - 1) // cols
        sheet = np.zeros((rows_n * 200, cols * 200, 3), np.uint8)
        for i, t in enumerate(tiles):
            r, c = divmod(i, cols)
            sheet[r * 200:(r + 1) * 200, c * 200:(c + 1) * 200] = t
        p = os.path.join(OUT, "gold_census_sheet.png")
        imwrite_u(p, sheet)
        print(f"\n→ 核对拼图 {p}  ({len(tiles)} 块)")


main()
