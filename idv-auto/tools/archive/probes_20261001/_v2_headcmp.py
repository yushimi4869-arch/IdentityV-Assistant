# -*- coding: utf-8 -*-
"""对拍：`hud.MapReader.heading()` vs `_v2_polar.py` 的独立实现，逐项定位差异。

同时打印 myloc 那条带为什么没命中（`附加：特殊区域雕像交互位置.png`）。
"""
import cv2
import numpy as np
import os
import sys
import math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud, vision                            # noqa: E402

FILES = {
    "N1": ("MuMu-20261001-191358-359.png", (1069, 759)),
    "S3": ("随机箱子样本3.png", (1067, 750)),
    "X2": ("附加：特殊区域雕像交互位置.png", (1085, 536)),
    "N2": ("MuMu-20261001-191811-731.png", (1070, 762)),
}


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


mr = hud.MapReader()
for tag, (nm, mark) in FILES.items():
    img = load(os.path.join(DIR, nm))
    print("=" * 100)
    print("### %s" % tag)

    # ---- A: hud 的金盘候选，看形状量 ----
    blobs = mr._gold_blobs(img)
    for r in sorted(blobs, key=lambda d: -d["area"])[:4]:
        inb = [n for n, b in hud.MAP_PLAYER_BANDS.items() if mr._in_band(r, b)]
        print("   blob area=%4d w=%3d h=%3d short=%3d long=%3d ar=%.2f white=%2d @%s  带=%s"
              % (r["area"], r["w"], r["h"], r["short"], r["long"], r["ar"],
                 r["white"], r["center"], inb or "无"))

    p = mr.player(img)
    print("   hud.player  =", p)
    h_hud = mr.heading(img, center=p["center"]) if p else None
    print("   hud.heading = %s" % ("%+.1f" % h_hud if h_hud is not None else None))

    # ---- B: 独立实现（照抄 _v2_polar.py）----
    cx, cy = mark
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    V, S, H = hsv[..., 2], hsv[..., 1], hsv[..., 0]
    W = V * (255.0 - S) / 255.0
    NTH, RMAX = 360, 60
    TH = np.deg2rad(np.arange(NTH))
    CT, ST = np.cos(TH), np.sin(TH)
    pol = np.zeros((NTH, RMAX + 1), np.float32)
    polg = np.zeros_like(pol, bool)
    for ri in range(RMAX + 1):
        xs = np.clip(np.round(cx + ri * CT).astype(np.int32), 0, img.shape[1] - 1)
        ys = np.clip(np.round(cy + ri * ST).astype(np.int32), 0, img.shape[0] - 1)
        pol[:, ri] = W[ys, xs]
        polg[:, ri] = ((H[ys, xs] >= 14) & (H[ys, xs] <= 34) &
                       (S[ys, xs] >= 110) & (V[ys, xs] >= 140))
    band = pol[:, 9:21].copy()
    band_m = np.where(polg[:, 9:21], np.nan, band)
    with np.errstate(all="ignore"):
        prof = np.nanmean(band_m, axis=1)
    nnan = int(np.isnan(prof).sum())
    prof = np.nan_to_num(prof, nan=float(np.nanmedian(prof)))
    dev = prof - float(np.median(prof))
    i = int(np.argmax(dev))
    az_ind = (i + 180) % 360 - 180
    print("   indep.heading = %+.1f   (半径全被金盘挡住的角数 %d)" % (az_ind, nnan))

    # ---- C: hud 的逐角剖面（重算，打印对比）----
    cx2, cy2 = p["center"]
    cfg = hud.CONE_HEADING
    prof2 = np.zeros(NTH, np.float32)
    for a in range(NTH):
        acc = []
        for r in range(cfg["r_in"], cfg["r_max_band"] + 1):
            x = int(round(cx2 + r * CT[a])); y = int(round(cy2 + r * ST[a]))
            if 0 <= x < img.shape[1] and 0 <= y < img.shape[0]:
                if 14 <= H[y, x] <= 34 and S[y, x] >= 110 and V[y, x] >= 140:
                    continue
                acc.append(W[y, x])
        prof2[a] = float(np.mean(acc)) if acc else 0.0
    dev2 = prof2 - float(np.median(prof2))
    j = int(np.argmax(dev2))
    print("   hud  剖面峰值 = %+d  dev=%+.1f   (hud中心 (%d,%d) vs 标定中心 (%d,%d))"
          % ((j + 180) % 360 - 180, dev2[j], cx2, cy2, cx, cy))
    print("   两者剖面最大差 = %.2f   (逐角)" % float(np.abs(prof - prof2).max()))
    # 前 5 名角度
    ord1 = np.argsort(-dev)[:5]
    ord2 = np.argsort(-dev2)[:5]
    print("   indep 前5: %s" % [(int((k + 180) % 360 - 180), round(float(dev[k]), 1)) for k in ord1])
    print("   hud   前5: %s" % [(int((k + 180) % 360 - 180), round(float(dev2[k]), 1)) for k in ord2])
