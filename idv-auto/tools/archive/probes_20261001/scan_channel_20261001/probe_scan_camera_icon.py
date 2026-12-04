# -*- coding: utf-8 -*-
"""Q 扫描名牌左侧「相机图标」的模板匹配验证。

为什么走这条路：名牌**文字位置不固定**（实测 y 280~787、x 467~1344），
窄带 OCR 只覆盖到 5/12；全屏 OCR ~1000ms/次，与 ~4.6ms 的采集节奏差 200 倍。
但**相机图标是固定 UI 精灵**（约 30x30），比文字更适合模板匹配。

本脚本：
  1. 从 `扫描完成小木箱轮廓.png` 手工框定的名牌左侧抠出图标做模板；
  2. 对 12 张样本全屏匹配，看能否稳定命中且**不给假阳**（未扫描样本应 0 命中）。
"""
from __future__ import annotations

import json
import os

import cv2
import numpy as np

SAMPLE = (r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\扫描（Q键）样本")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "logs", "scan")
# 名牌在「扫描完成小木箱轮廓.png」上位于 (1041,578) 231x36 ⇒ 图标在其左侧
TPL_SRC = "扫描完成小木箱轮廓.png"
TPL_BOX = (1015, 576, 1043, 604)   # x0,y0,x1,y1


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
    src = imread_u(os.path.join(SAMPLE, TPL_SRC))
    x0, y0, x1, y1 = TPL_BOX
    tpl = src[y0:y1, x0:x1]
    imwrite_u(os.path.join(OUT, "tpl_camera.png"),
              cv2.resize(tpl, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))
    print(f"模板 {tpl.shape[1]}x{tpl.shape[0]} 取自 {TPL_SRC} @({x0},{y0})")
    print(f"模板 BGR 均值 = {tpl.reshape(-1,3).mean(axis=0).round(1)}  "
          f"std = {tpl.reshape(-1,3).std(axis=0).round(1)}")

    # 只在「世界区」匹配（排除 HUD 底栏与左/右按钮列）
    ROI = (330, 200, 1600, 860)
    rx0, ry0, rx1, ry1 = ROI

    files = sorted(f for f in os.listdir(SAMPLE) if f.lower().endswith(".png"))
    print(f"\n{'file':<34}{'峰值':>8}{'位置':>16}{'次峰':>8}{'命中>0.80':>10}")
    rows = []
    for f in files:
        img = imread_u(os.path.join(SAMPLE, f))
        roi = img[ry0:ry1, rx0:rx1]
        res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, mx, _, mloc = cv2.minMaxLoc(res)
        # 次峰：掩掉主峰附近 40px 再取
        r2 = res.copy()
        cx, cy = mloc
        r2[max(0, cy - 40):cy + 40, max(0, cx - 40):cx + 40] = -1
        _, mx2, _, mloc2 = cv2.minMaxLoc(r2)
        hits = int((res >= 0.80).sum())
        rows.append(dict(file=f, peak=round(float(mx), 3),
                         loc=[int(mloc[0] + rx0), int(mloc[1] + ry0)],
                         second=round(float(mx2), 3),
                         loc2=[int(mloc2[0] + rx0), int(mloc2[1] + ry0)], hits=hits))
        print(f"{f:<34}{mx:>8.3f}{str((mloc[0]+rx0, mloc[1]+ry0)):>16}"
              f"{mx2:>8.3f}{hits:>10}")
        # 标出主峰
        vis = img.copy()
        cv2.rectangle(vis, (mloc[0] + rx0, mloc[1] + ry0),
                      (mloc[0] + rx0 + tpl.shape[1], mloc[1] + ry0 + tpl.shape[0]),
                      (0, 255, 0) if mx >= 0.8 else (0, 0, 255), 2)
        imwrite_u(os.path.join(OUT, "matchcam_" + f), vis)

    json.dump(rows, open(os.path.join(OUT, "scan_camera_match.json"), "w",
                         encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'scan_camera_match.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
