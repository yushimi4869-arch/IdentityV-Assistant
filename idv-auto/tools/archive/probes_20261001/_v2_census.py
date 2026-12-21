# -*- coding: utf-8 -*-
"""临时探测：用户新样本目录（随机箱子位置&路线指引样本）全量普查。

要回答：
  Q1 闸（map_fullview_btns.png）在新样本上表现如何？非地图帧（雕像/背包）会不会误开？
  Q2 这些全览帧里玩家标记面积是多少？——继续给 hud.py MAP_PLAYER_BAND.min_area=400 施压。
  Q3 宝箱图标（map_bigchest.png）在多尺度下的真实峰值在哪？全览尺度到底是不是 0.40？
  Q4 暖棕房间面积跨局是否稳定？（验证"骨架固定、箱子随机"）

⚠️ 先出图、后下结论。判据以人眼看到 crop 为准。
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
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
PANEL = (470, 60, 1520, 1000)
os.makedirs(OUT, exist_ok=True)

from core import hud  # noqa: E402


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


def roi(img, box):
    return img[box[1]:box[3], box[0]:box[2]]


def band_mask(hsv, hue, sat_min, val_min, sat_max=255, val_max=255):
    return cv2.inRange(hsv,
                       np.array([hue[0], sat_min, val_min], np.uint8),
                       np.array([hue[1], sat_max, val_max], np.uint8))


# 放宽版玩家标记色段（比 MAP_PLAYER_BAND 宽），只用来找候选，不用来做判据
GOLD = dict(hue=(10, 40), sat_min=100, val_min=130)


def gold_blobs(img, min_area=15):
    sub = roi(img, PANEL)
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = band_mask(hsv, GOLD["hue"], GOLD["sat_min"], GOLD["val_min"])
    n, lab, st, cen = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        a = int(st[i, 4])
        if a < min_area:
            continue
        x, y, w, h = (int(v) for v in st[i, :4])
        sel = (lab[y:y + h, x:x + w] == i)
        med = np.median(hsv[y:y + h, x:x + w][sel], axis=0)
        out.append(dict(area=a, w=w, h=h,
                        cx=x + w // 2 + PANEL[0], cy=y + h // 2 + PANEL[1],
                        hsv=[int(v) for v in med]))
    out.sort(key=lambda d: -d["area"])
    return out


def rooms(img):
    sub = roi(img, PANEL)
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    b = hud.MAP_ROOM_BAND
    m = band_mask(hsv, b["hue"], b["sat_min"], b["val_min"], b["sat_max"], b["val_max"])
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    blobs = []
    for i in range(1, n):
        a = int(st[i, 4])
        if a < 300:
            continue
        x, y, w, h = (int(v) for v in st[i, :4])
        blobs.append(dict(area=a, w=w, h=h,
                          cx=x + w // 2 + PANEL[0], cy=y + h // 2 + PANEL[1]))
    blobs.sort(key=lambda d: -d["area"])
    return int(m.sum()), blobs


def chest_multiscale(img, tpl):
    """返回 (best_score, best_scale, best_center, 各尺度曲线)"""
    sub = roi(img, PANEL)
    curve = {}
    best = (-1.0, None, None)
    for sc in np.arange(0.25, 1.35, 0.05):
        t = cv2.resize(tpl, None, fx=float(sc), fy=float(sc),
                       interpolation=cv2.INTER_AREA)
        if t.shape[0] >= sub.shape[0] or t.shape[1] >= sub.shape[1]:
            continue
        res = cv2.matchTemplate(sub, t, cv2.TM_CCOEFF_NORMED)
        _, mx, _, ml = cv2.minMaxLoc(res)
        curve[round(float(sc), 2)] = round(float(mx), 3)
        if mx > best[0]:
            best = (round(float(mx), 3), round(float(sc), 2),
                    [ml[0] + t.shape[1] // 2 + PANEL[0],
                     ml[1] + t.shape[0] // 2 + PANEL[1]])
    return best, curve


def crop_px(img, cx, cy, pad, size):
    a, b = max(0, cx - pad), min(1920, cx + pad)
    d, e = max(0, cy - pad), min(1080, cy + pad)
    c = img[d:e, a:b].copy()
    if c.size == 0:
        return np.zeros((size, size, 3), np.uint8)
    return cv2.resize(c, (size, size), interpolation=cv2.INTER_NEAREST)


def main():
    files = sorted(glob.glob(os.path.join(SRC, "*.png")))
    # 加上已知全览 baseline
    g = os.path.join(OUT, "guide_original.png")
    if os.path.exists(g):
        files.append(g)
    print(f"候选 {len(files)} 张\n")

    reader = hud.MapReader()
    bank = reader.bank
    tpl = bank.load("map_bigchest.png")
    print(f"宝箱模板 {tpl.shape[1]}x{tpl.shape[0]}\n")

    recs = []
    tiles = []
    for f in files:
        img = imread_u(f)
        name = os.path.basename(f)
        if img is None or img.shape[:2] != (1080, 1920):
            recs.append(dict(file=name, skip="size"))
            continue
        s, _ = bank.best_score(img, hud.MAP_OPEN_GATE["tpl"],
                               roi=hud.MAP_OPEN_GATE["roi"])
        open_ = bool(s >= hud.MAP_OPEN_GATE["threshold"])
        rec = dict(file=name, gate=round(float(s), 4), is_map=open_)
        if open_:
            gb = gold_blobs(img)
            tot, rb = rooms(img)
            (cs, csc, cct), curve = chest_multiscale(img, tpl)
            rec.update(gold=[{k: v for k, v in d.items() if k != "hsv"} for d in gb[:4]],
                       gold_hsv=[d["hsv"] for d in gb[:4]],
                       warm=tot, rooms=rb[:6],
                       chest=dict(score=cs, scale=csc, center=cct, curve=curve))
            if gb:
                d = gb[0]
                t = crop_px(img, d["cx"], d["cy"], 70, 200)
                cv2.putText(t, str(d["area"]), (4, 18), cv2.FONT_HERSHEY_SIMPLEX,
                            0.55, (0, 0, 255), 2)
                cv2.putText(t, f"{d['w']}x{d['h']}", (4, 190),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 2)
                tiles.append(t)
        recs.append(rec)

    with open(os.path.join(OUT, "v2_census.json"), "w", encoding="utf-8") as fh:
        json.dump(recs, fh, ensure_ascii=False, indent=1)

    print("file                                          gate    map  gold(area@cx,cy)      warm      chest(sc@scale)")
    for r in recs:
        n = r["file"]
        if not r.get("is_map"):
            print(f"{n[:44]:44s} {r.get('gate', 0):6.3f}   -")
            continue
        a = r["gold"]
        gs = "--" if not a else f"{a[0]['area']}@({a[0]['cx']},{a[0]['cy']})"
        c = r["chest"]
        print(f"{n[:44]:44s} {r['gate']:6.3f}   Y  {gs:22s} {r['warm']:8d}  "
              f"{c['score']:.3f}@{c['scale']}  n_room={len(r['rooms'])}")

    if tiles:
        cols = 6
        rows_n = (len(tiles) + cols - 1) // cols
        sheet = np.zeros((rows_n * 200, cols * 200, 3), np.uint8)
        for i, t in enumerate(tiles):
            rr, cc = divmod(i, cols)
            sheet[rr * 200:(rr + 1) * 200, cc * 200:(cc + 1) * 200] = t
        p = os.path.join(OUT, "v2_gold_sheet.png")
        imwrite_u(p, sheet)
        print(f"\n→ 玩家标记核对拼图 {p}  ({len(tiles)} 块)")

    # 宝箱尺度曲线（只打地图帧）
    print("\n宝箱多尺度曲线：")
    for r in recs:
        if r.get("is_map"):
            print(f"  {r['file'][:40]:40s} {r['chest']['curve']}")


main()
