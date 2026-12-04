# -*- coding: utf-8 -*-
"""全量跑一遍主人样本目录：视图判别 + 金盘 + 两尺度宝箱 + 暖棕房间。

★ 归档脚本（从 tools/ 移到 tools/archive/）：它是
  `logs/route_guide/v2_full_scan.json` 的**生成者**，而那份证据被
  `core/hud.py` 的 `MAP_BIGCHEST` 注释、`docs/路线规划计划.md` §2.15、
  `docs/context/DECISIONS.md` 三处引用 ⇒ **不能只留 json 不留脚本**，
  否则后人无法复现/重标定双尺度。

用法（在项目根跑）：
    python tools/archive/v2_full_scan.py
产物：`logs/route_guide/v2_full_scan.json`（每张样本的
      is_open / view / player / 两尺度宝箱数 / 暖棕房间 / 多尺度分值曲线）。
"""
import os, sys, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
import cv2
import numpy as np
from core import hud, vision

D = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = r"D:\IDV-auto\logs\route_guide"
TROOT = r"D:\IDV-auto\templates"


def imread_true(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


bank = vision.TemplateBank(TROOT)
reader = hud.MapReader(bank=bank)
TPL = bank.load("map_bigchest.png")


def chests_scale(img, scale, thr=0.70, rad=45):
    tpl = TPL if scale == 1.0 else cv2.resize(
        TPL, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    res = vision.TemplateBank.score_map(vision.roi(img, hud.MAP_PANEL), tpl)
    if res is None:
        return []
    ys, xs = np.where(res >= thr)
    keep = []
    for y, x in sorted(zip(ys, xs), key=lambda t: -res[t[0], t[1]]):
        if all(abs(int(x) - px) > rad or abs(int(y) - py) > rad for px, py in keep):
            keep.append((int(x), int(y)))
    ox, oy = hud.MAP_PANEL[0], hud.MAP_PANEL[1]
    return [dict(center=(x + ox + tpl.shape[1] // 2, y + oy + tpl.shape[0] // 2),
                 score=round(float(res[y, x]), 3)) for x, y in keep]


def top_scores(img, scales=(1.0, 0.40, 0.45, 0.5, 0.6, 0.8, 1.2)):
    out = {}
    for s in scales:
        tpl = TPL if s == 1.0 else cv2.resize(
            TPL, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        res = vision.TemplateBank.score_map(vision.roi(img, hud.MAP_PANEL), tpl)
        out[round(s, 2)] = round(float(res.max()), 3) if res is not None else None
    return out


def main():
    if not os.path.isdir(D):
        print("样本目录不存在（主人可能已移动）：" + D)
        return 1
    names = sorted(f for f in os.listdir(D) if f.lower().endswith(".png"))
    rep = {}
    for name in names:
        p = os.path.join(D, name)
        try:
            img = imread_true(p)
        except (OSError, FileNotFoundError):
            # ⚠️ 主人可能**正在往这个目录里加截图** ⇒ 列目录与读文件之间文件会消失。
            #    这不是 bug，跳过即可（2026-10-01 实测踩到）。
            print("skip（读不到，可能正被主人移动）:", name)
            continue
        if img is None:
            rep[name] = {"error": "imread None"}
            continue
        d = reader.read(img)
        rep[name] = dict(shape=list(img.shape), is_open=d["found"],
                         gate=round(d["score"], 3), view=d["view"],
                         player=d["player"],
                         n_chest_100=len(chests_scale(img, 1.0)),
                         n_chest_040=len(chests_scale(img, 0.40)),
                         n_rooms=len(d["rooms"]),
                         room_boxes=[list(x["box"]) + [x["area"]]
                                     for x in d["rooms"][:4]],
                         scores=top_scores(img))
        print(json.dumps({name: rep[name]}, ensure_ascii=False))
    with open(os.path.join(OUT, "v2_full_scan.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    print("DONE", len(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
