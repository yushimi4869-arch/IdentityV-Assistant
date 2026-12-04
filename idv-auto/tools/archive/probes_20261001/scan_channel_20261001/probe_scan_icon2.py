# -*- coding: utf-8 -*-
"""精确抠出「扫描名牌」左侧的相机/物件徽标，并做**多帧一致性**检查。

上一版 `probe_scan_camera_icon.py` 判负的原因已经查到：模板裁的框
(1015,576)-(1043,604) **根本没盖住徽标**（导出的 `tpl_camera.png` 只是一块
深色背景 + 一道斜光），所以 12 张峰值全落在 0.62~0.72 的平谱里 —— 那是
**模板错了**，不是"图标不固定"。

本脚本：
  1. 以已知名牌框为准，把**徽标那一段**单独裁出来放大导出；
  2. 取 4 张正样本的徽标做两两 `matchTemplate`，看它们是否**互为同一精灵**；
  3. 给出正确的模板框与所需阈值。
"""
from __future__ import annotations

import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")

# 名牌框（全屏坐标 x,y,w,h）来自 scan_ocr_probe.json / scan_cyan_blobs.json
CASES = [
    ("扫描完成小木箱轮廓.png", 1044, 581, 224, 28),
    ("扫描技能按下的一瞬间.png", 1095, 587, 173, 22),
    ("MuMu-20261001-192447-863.png", 803, 606, 223, 27),
    ("MuMu-20261001-194703-474.png", 811, 485, 224, 27),
]


def imread_u(p):
    buf = np.fromfile(p, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(p)
    return img


def imwrite_u(p, img):
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(p)
    buf.tofile(p)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    crops = {}
    for f, x, y, w, h in CASES:
        img = imread_u(os.path.join(SAMPLE, f))
        # 向左多留 12px（徽标可能比色块左边界更靠左）
        x0, y0 = max(0, x - 12), max(0, y - 8)
        x1, y1 = min(1920, x + w + 6), min(1080, y + h + 8)
        crop = img[y0:y1, x0:x1]
        crops[f] = (crop, (x0, y0, x1, y1))
        big = cv2.resize(crop, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
        imwrite_u(os.path.join(OUT, "lblfull_" + f), big)
        print(f"{f}: 裁 ({x0},{y0})-({x1},{y1}) = {crop.shape[1]}x{crop.shape[0]}"
              f"  → lblfull_{f}")

    # 两两互匹配（灰度为佳，徽标是白色线稿）
    print("\n== 徽标区两两 matchTemplate（取**左端 44px** 作为徽标候选）")
    tmpl = {}
    for f, (crop, box) in crops.items():
        icon = crop[:, 6:6 + 44]
        tmpl[f] = icon
        g = cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY)
        print(f"  {f:<34} 徽标 {icon.shape[1]}x{icon.shape[0]} "
              f"灰度均值={g.mean():.1f} std={g.std():.1f}")

    names = list(tmpl)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ga = cv2.cvtColor(tmpl[a], cv2.COLOR_BGR2GRAY)
            gb = cv2.cvtColor(tmpl[b], cv2.COLOR_BGR2GRAY)
            hh = min(ga.shape[0], gb.shape[0])
            ww = min(ga.shape[1], gb.shape[1])
            r = cv2.matchTemplate(ga[:hh, :ww], gb[:hh, :ww], cv2.TM_CCOEFF_NORMED)
            print(f"  {a[:22]:<24} vs {b[:22]:<24} = {r.max():.3f}")

    # 用第一个当模板，去全图找（排除底栏/左栏）
    src = tmpl[names[0]]
    g = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY)
    print(f"\n== 以「{names[0]}」徽标为模板全样本匹配（ROI 世界区）")
    ROI = (330, 200, 1600, 860)
    rx0, ry0, rx1, ry1 = ROI
    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))
    res_rows = []
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        roi = cv2.cvtColor(img[ry0:ry1, rx0:rx1], cv2.COLOR_BGR2GRAY)
        r = cv2.matchTemplate(roi, g, cv2.TM_CCOEFF_NORMED)
        _, mx, _, ml = cv2.minMaxLoc(r)
        res_rows.append((float(mx), f, (ml[0] + rx0, ml[1] + ry0)))
        print(f"  {mx:.3f}  ({ml[0]+rx0},{ml[1]+ry0})  {f}")
    res_rows.sort(reverse=True)
    print(f"\n  最高 {res_rows[0][0]:.3f}  最低 {res_rows[-1][0]:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
