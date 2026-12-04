# -*- coding: utf-8 -*-
"""Q 键「加页手记」扫描 UI 探针（离线，只读样本，不碰真机）。

目的：把「扫描」这条**从未研究过**的感知通道量化成可落地的常量。

观察到的三个候选信号（来自 `扫描（Q键）样本`）：
  1. **物品名牌**：屏幕中部偏右的蓝白小字（如「有些陈旧的木箱」「上锁的古董柜子」），
     左侧带一个相机小图标；
  2. **金色轮廓环**：被标中的物件外围一圈金色描边；
  3. **左侧图标**：小地图左下方（约 60~200, 180~240）出现被扫到的物件图标。

本脚本只做**统计与裁图**，不下结论、不改生产代码。

用法：
    PY tools/probe_scan_ui.py            # 打印统计表
    PY tools/probe_scan_ui.py --crop     # 额外导出裁图到 logs/scan/
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SAMPLE_DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本"
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "logs", "scan")

# 名牌所在的大致带状区域（全屏坐标）——先给宽范围，再由实测收紧
LABEL_BAND = (900, 500, 1560, 640)
# 左侧「已扫到物件」图标区
LEFT_ICON_BOX = (60, 175, 210, 245)


def imread_u(path: str) -> np.ndarray:
    """OpenCV 的 imread 在 Windows 上读不了中文路径，必须走 imdecode。"""
    buf = np.fromfile(path, dtype=np.uint8)
    if buf.size == 0:
        raise RuntimeError(f"读不到图: {path}")
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"解码失败: {path}")
    return img


def imwrite_u(path: str, img: np.ndarray) -> None:
    """imwrite 同样吃不了中文路径，走 imencode + tofile。"""
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"编码失败: {path}")
    buf.tofile(path)


def _label_mask(img: np.ndarray, box) -> np.ndarray:
    """名牌是**白字 + 淡蓝底**：高亮度、低饱和（发蓝）像素。"""
    x0, y0, x1, y1 = box
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    bright = (v >= 190) & (s <= 90)
    # 蓝白：色相落在蓝青区间，或近乎无色但极亮
    bluish = ((h >= 85) & (h <= 130))
    return (bright & (bluish | (s <= 35))).astype(np.uint8) * 255


def _gold_mask(img: np.ndarray) -> np.ndarray:
    """金色描边：HSV 色相 15~40、饱和高、亮度高。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (15, 140, 175), (40, 255, 255))
    return m


def probe(path: str):
    img = imread_u(path)
    h, w = img.shape[:2]

    lm = _label_mask(img, LABEL_BAND)
    lm = cv2.morphologyEx(lm, cv2.MORPH_CLOSE, np.ones((5, 25), np.uint8))
    lm = cv2.morphologyEx(lm, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, _, stats, cents = cv2.connectedComponentsWithStats(lm, 8)
    label_boxes = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if area < 250 or bh < 8 or bw < 30:
            continue
        label_boxes.append(dict(
            x=int(x + LABEL_BAND[0]), y=int(y + LABEL_BAND[1]),
            w=int(bw), h=int(bh), area=int(area),
            cx=float(cents[i][0] + LABEL_BAND[0]), cy=float(cents[i][1] + LABEL_BAND[1]),
        ))
    label_boxes.sort(key=lambda d: -d["area"])

    gm = _gold_mask(img)
    gm = cv2.morphologyEx(gm, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n2, _, stats2, cents2 = cv2.connectedComponentsWithStats(gm, 8)
    gold = []
    for i in range(1, n2):
        x, y, bw, bh, area = stats2[i]
        if area < 120:
            continue
        gold.append(dict(x=int(x), y=int(y), w=int(bw), h=int(bh), area=int(area),
                         cx=float(cents2[i][0]), cy=float(cents2[i][1]),
                         fill=round(area / float(bw * bh), 3)))
    gold.sort(key=lambda d: -d["area"])

    li = img[LEFT_ICON_BOX[1]:LEFT_ICON_BOX[3], LEFT_ICON_BOX[0]:LEFT_ICON_BOX[2]]
    li_hsv = cv2.cvtColor(li, cv2.COLOR_BGR2HSV)
    li_nonbg = int((li_hsv[..., 2] > 150).sum())

    return dict(
        file=os.path.basename(path), size=[w, h],
        label_count=len(label_boxes), labels=label_boxes[:3],
        gold_count=len(gold), gold_top=gold[:3],
        left_icon_bright_px=li_nonbg,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--crop", action="store_true", help="导出裁图便于肉眼看")
    args = ap.parse_args()

    files = sorted(f for f in os.listdir(SAMPLE_DIR) if f.lower().endswith(".png"))
    rows = []
    for f in files:
        rows.append(probe(os.path.join(SAMPLE_DIR, f)))

    print(f"{'file':<44}{'名牌':>5}{'最大名牌宽':>11}{'金块数':>7}{'最大金块面积':>13}{'金块填充率':>11}{'左图标亮像素':>13}")
    for r in rows:
        lb = r["labels"][0] if r["labels"] else None
        gd = r["gold_top"][0] if r["gold_top"] else None
        print(f"{r['file']:<44}{r['label_count']:>5}"
              f"{(lb['w'] if lb else 0):>11}"
              f"{r['gold_count']:>7}"
              f"{(gd['area'] if gd else 0):>13}"
              f"{(gd['fill'] if gd else 0):>11}"
              f"{r['left_icon_bright_px']:>13}")
        if lb:
            print(f"    名牌@({lb['x']},{lb['y']}) {lb['w']}x{lb['h']} area={lb['area']}")
        if gd:
            print(f"    金块@({gd['x']},{gd['y']}) {gd['w']}x{gd['h']} area={gd['area']} fill={gd['fill']}")

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "scan_ui_probe.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT_DIR, 'scan_ui_probe.json')}")

    if args.crop:
        for f in files:
            img = imread_u(os.path.join(SAMPLE_DIR, f))
            x0, y0, x1, y1 = LABEL_BAND
            cv2.imwrite(os.path.join(OUT_DIR, "label_" + f), img[y0:y1, x0:x1])
            imwrite_u(os.path.join(OUT_DIR, "left_" + f),
                      cv2.resize(img[60:300, 40:260], None, fx=2, fy=2,
                                 interpolation=cv2.INTER_NEAREST))
        print(f"→ 裁图 {len(files)*2} 张到 {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
