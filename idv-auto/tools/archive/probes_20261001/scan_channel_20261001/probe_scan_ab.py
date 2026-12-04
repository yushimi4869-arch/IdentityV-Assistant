# -*- coding: utf-8 -*-
"""Q 扫描「未扫描 vs 已扫描」同场景 A/B 差分探针（最关键的一组对照）。

`未扫描状态.png` 与 `扫描完成小木箱轮廓.png` 是**同一房间、同一角度、
同一金币 1200** 的一对帧：唯一差别是**有没有按过 Q**。
⇒ 两帧差分出来的像素，就是「扫描标记」本身。

输出：
  1. 差分连通域（框 + 面积）——定位扫描标记；
  2. 这些像素的 BGR/HSV 分布——给出可直接用的色域常量；
  3. 顺带统计左上角「已扫到物件」图标区在两种状态下的差异。
"""
from __future__ import annotations

import json
import os
import sys

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")
A = "未扫描状态.png"
B = "扫描完成小木箱轮廓.png"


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
    a = imread_u(os.path.join(SAMPLE, A))
    b = imread_u(os.path.join(SAMPLE, B))
    print(f"A={A} {a.shape}  B={B} {b.shape}")

    # 1) 全屏差分
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.int16)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.int16)
    d = np.abs(gb - ga).astype(np.uint8)
    print(f"差分: mean={d.mean():.2f} max={d.max()} >25 的像素={int((d > 25).sum())}")

    m = (d > 25).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, lab, stats, cents = cv2.connectedComponentsWithStats(m, 8)
    blobs = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 150:
            continue
        blobs.append(dict(x=int(x), y=int(y), w=int(w), h=int(h), area=int(area),
                          cx=float(cents[i][0]), cy=float(cents[i][1])))
    blobs.sort(key=lambda t: -t["area"])
    print(f"\n差分连通域（area>=150）共 {len(blobs)} 个，前 12：")
    for t in blobs[:12]:
        print(f"  ({t['x']:>4},{t['y']:>4}) {t['w']:>4}x{t['h']:<4} area={t['area']:<7} "
              f"center=({t['cx']:.0f},{t['cy']:.0f})")

    # 2) 找「B 新增的亮金色像素」—— 即扫描描边
    hsv_a = cv2.cvtColor(a, cv2.COLOR_BGR2HSV)
    hsv_b = cv2.cvtColor(b, cv2.COLOR_BGR2HSV)
    hb, sb, vb = hsv_b[..., 0], hsv_b[..., 1], hsv_b[..., 2]
    ha, sa, va = hsv_a[..., 0], hsv_a[..., 1], hsv_a[..., 2]
    gold_b = (hb >= 12) & (hb <= 42) & (sb >= 90) & (vb >= 150)
    gold_a = (ha >= 12) & (ha <= 42) & (sa >= 90) & (va >= 150)
    new_gold = gold_b & ~gold_a
    print(f"\nB 新增金黄色像素 {int(new_gold.sum())} 个（A 同色域 {int(gold_a.sum())}）")
    ys, xs = np.nonzero(new_gold)
    if len(xs):
        print(f"  包围盒 x[{xs.min()},{xs.max()}] y[{ys.min()},{ys.max()}]")
        print(f"  B 中新增金黄色像素的 HSV median = "
              f"H{np.median(hb[new_gold]):.0f} S{np.median(sb[new_gold]):.0f} "
              f"V{np.median(vb[new_gold]):.0f}")
        bgr = b[new_gold]
        print(f"  B 中新增金黄色像素的 BGR median = {np.median(bgr, axis=0)}")

        blobimg = np.zeros_like(new_gold, dtype=np.uint8)
        blobimg[new_gold] = 255
        blobimg = cv2.morphologyEx(blobimg, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        n2, _, st2, ce2 = cv2.connectedComponentsWithStats(blobimg, 8)
        rings = []
        for i in range(1, n2):
            x, y, w, h, area = st2[i]
            if area < 400:
                continue
            rings.append(dict(x=int(x), y=int(y), w=int(w), h=int(h), area=int(area),
                              fill=round(area / float(w * h), 3),
                              cx=float(ce2[i][0]), cy=float(ce2[i][1])))
        rings.sort(key=lambda t: -t["area"])
        print(f"  成环候选 {len(rings)} 个：")
        for t in rings:
            print(f"    ({t['x']:>4},{t['y']:>4}) {t['w']:>4}x{t['h']:<4} area={t['area']:<7} "
                  f"fill={t['fill']} center=({t['cx']:.0f},{t['cy']:.0f})")

    # 3) 左上角图标区对比
    for name, img in (("A 未扫描", a), ("B 已扫描", b)):
        box = img[170:250, 55:215]
        hv = cv2.cvtColor(box, cv2.COLOR_BGR2HSV)
        print(f"\n左上图标区(55,170)-(215,250) {name}: "
              f"亮像素(V>170)={int((hv[...,2]>170).sum())} "
              f"彩像素(S>70)={int((hv[...,1]>70).sum())}")
        imwrite_u(os.path.join(OUT, f"lefticon_{name[0]}.png"),
                  cv2.resize(box, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST))

    # 4) 差分热图与 B 的标记特写
    heat = cv2.applyColorMap(cv2.convertScaleAbs(d, alpha=4), cv2.COLORMAP_JET)
    imwrite_u(os.path.join(OUT, "diff_heat.png"), heat)
    imwrite_u(os.path.join(OUT, "diff_mask.png"), m)
    if blobs:
        t = blobs[0]
        x0, y0 = max(0, t["x"] - 60), max(0, t["y"] - 60)
        x1, y1 = min(1920, t["x"] + t["w"] + 60), min(1080, t["y"] + t["h"] + 60)
        for tag, img in (("A", a), ("B", b)):
            imwrite_u(os.path.join(OUT, f"pair_{tag}.png"),
                      cv2.resize(img[y0:y1, x0:x1], None, fx=2, fy=2,
                                 interpolation=cv2.INTER_CUBIC))
        print(f"\n成对特写写到 logs/scan/pair_A.png / pair_B.png  区域=({x0},{y0})-({x1},{y1})")

    json.dump(dict(blobs=blobs), open(os.path.join(OUT, "scan_ab_diff.json"), "w",
                                      encoding="utf-8"), ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
