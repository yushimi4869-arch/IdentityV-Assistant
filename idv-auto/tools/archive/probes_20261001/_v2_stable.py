# -*- coding: utf-8 -*-
"""决定性检验：朝向估计对**盘心位置**有多敏感？

`_v2_headcmp.py` 发现：N1 的 hud 中心 (1070,759) 与标定中心 (1069,759) 只差 **1px**，
峰值就从 −41° 跳到 −123°（两者 dev 只差 0.4 / 47.5 vs 45.7）。
X2 中心差 4px，峰从 −145° 跳到 −58°（61.1 vs 59.1）。

⇒ 怀疑「标定成功」是**在噪声里挑了个数**。做网格扫描给结论：
在盘心 ±N px 的每个格点重算朝向，统计
  · 落在同一 15° 桶里的比例（稳定性）
  · 峰高 vs 次峰高的比值（可分辨性）

判据：若 ±1px 内朝向就翻转 ⇒ **不可用**，别写进生产。
⚠️ 只读。
"""
import cv2
import numpy as np
import os
import sys
import math
import json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)

FILES = {
    "N1": ("MuMu-20261001-191358-359.png", (1070, 759)),
    "N2": ("MuMu-20261001-191811-731.png", (1070, 762)),
    "S1": ("路线指引原图&随机箱子样本1.png", (1072, 772)),
    "S2": ("随机箱子样本2（新手局只会刷两个大箱子）.png", (1066, 774)),
    "S3": ("随机箱子样本3.png", (1068, 750)),
    "S5": ("随机箱子样本5.png", (1071, 759)),
    "X4": ("随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png", (1157, 801)),
    "X1": ("附加：特殊区域雕像交互位置(全览模式）.png", (1131, 317)),
    "X2": ("附加：特殊区域雕像交互位置.png", (1086, 540)),
}

NTH = 360
TH = np.deg2rad(np.arange(NTH))
CT, ST = np.cos(TH), np.sin(TH)
R0, R1 = 9, 20


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def heading_at(W, gold, cx, cy, hw, hh):
    prof = np.zeros(NTH, np.float32)
    for a in range(NTH):
        acc = []
        for r in range(R0, R1 + 1):
            x = int(round(cx + r * CT[a])); y = int(round(cy + r * ST[a]))
            if 0 <= x < hw and 0 <= y < hh and not gold[y, x]:
                acc.append(W[y, x])
        prof[a] = float(np.mean(acc)) if acc else np.nan
    good = ~np.isnan(prof)
    if not good.any():
        return None, None, None, 0
    med = float(np.median(prof[good]))
    dev = np.where(good, prof - med, -1e9)
    i = int(np.argmax(dev))
    az = (i + 180) % 360 - 180
    # 次峰：屏蔽峰值 ±40° 后的最大 dev
    m = dev.copy()
    for d in range(-40, 41):
        m[(i + d) % NTH] = -1e9
    sec = float(m.max())
    return az, float(dev[i]), sec, int(good.sum())


report = {}
for tag, (nm, (cx, cy)) in FILES.items():
    img = load(os.path.join(DIR, nm))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    V, S, H = hsv[..., 2], hsv[..., 1], hsv[..., 0]
    W = V * (255.0 - S) / 255.0
    gold = (H >= 14) & (H <= 34) & (S >= 110) & (V >= 140)
    hh, hw = img.shape[:2]

    print("=" * 96)
    print("### %s  基准中心 (%d,%d)" % (tag, cx, cy))
    grid = []
    for dy in range(-3, 4):
        row = []
        for dx in range(-3, 4):
            az, pk, sec, n = heading_at(W, gold, cx + dx, cy + dy, hw, hh)
            row.append((dx, dy, az, pk, sec))
            grid.append((dx, dy, az, pk, sec))
        print("   dy=%+d : " % dy + " ".join(
            ("%+7.1f" % r[2]) if r[2] is not None else "   None" for r in row))

    azs = [g[2] for g in grid if g[2] is not None]
    if not azs:
        continue
    azs = np.array(azs, float)
    # 稳定性：与基准(中心点)朝向一致的比例（±20° 内）
    base = next((g[2] for g in grid if g[0] == 0 and g[1] == 0), azs[0])
    d = np.abs((azs - base + 180) % 360 - 180)
    frac = float((d <= 20).mean())
    # 最大跨度：落在最大 30° 窗口内的比例
    best_win = max(((azs - a + 180) % 360 - 180 for a in azs),
                   key=lambda w: (np.abs(w) <= 15).sum())
    frac30 = float((np.abs(best_win) <= 15).mean())
    pks = np.array([g[3] for g in grid if g[3] is not None], float)
    secs = np.array([g[4] for g in grid if g[4] is not None], float)
    ratio = float(np.median(pks - secs))
    print("   基准朝向 %+.1f°   ±3px 内落 ±20° 的比例 %.0f%%   最大簇(±15°)占比 %.0f%%"
          % (base, 100 * frac, 100 * frac30))
    print("   峰−次峰 中位 = %+.1f  (峰值中位 %.1f)  ⇒ %s"
          % (ratio, float(np.median(pks)),
             "可分辨" if ratio > 8 else ("勉强" if ratio > 3 else "**不可分辨**")))
    report[tag] = dict(base_az=base, frac20=round(frac, 3), frac30=round(frac30, 3),
                       peak_minus_sec=round(ratio, 1), peak_med=round(float(np.median(pks)), 1),
                       all_az=[round(float(a), 1) for a in azs])

json.dump(report, open(os.path.join(OUT, "cone_stability.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("=" * 96)
print("saved cone_stability.json")
