# -*- coding: utf-8 -*-
"""朝向估计 · 稳定性改进尝试：**环带对比度**代替"减中位数"。

诊断（`_v2_stable.py`）：
  · 所有样本的角剖面都有**两个几乎等高**的峰（−45° 附近 与 −130° 附近），
    峰−次峰只有 2.4~7.8（峰值 ~48）⇒ 中心挪 1px 就换峰。
  · 只有 X4 是单峰主导（峰−次 24.7），也**只有 X4 稳定**（90%）。
  ⇒ 这是「双峰择一」问题，不是在读数。

可能病因：`减同环带中位数` 只能去掉**常量**偏置，去不掉**径向梯度**。
   扇形是「贴着盘往外 18px 亮、之后衰减」；走廊亮度则近似与 r 无关。
⇒ 改用**环带对比度**：
       D(θ) = mean W(r∈[9,18]) − mean W(r∈[28,45])
   这样"这片走廊整体更亮"会被减掉，只留下"离盘近处相对更亮"的方向性信号。

判据（与上一轮同样的口径，便于对比）：
  网格扫盘心 ±3px，报「落最大 ±15° 簇的比例」与「峰−次峰」。
  **若仍 <70%，就如实判负、不落地。**

⚠️ 只读。
"""
import cv2
import numpy as np
import os
import sys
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
R_NEAR = (9, 18)
R_FAR = (28, 45)
RMAX = 46


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def profiles(W, gold, cx, cy, hw, hh):
    """返回 (D, prof) —— D = 环带对比度剖面，prof = 近环带原始剖面。"""
    near = np.full(NTH, np.nan, np.float32)
    far = np.full(NTH, np.nan, np.float32)
    for a in range(NTH):
        accn, accf = [], []
        for r in range(RMAX + 1):
            x = int(round(cx + r * CT[a])); y = int(round(cy + r * ST[a]))
            if not (0 <= x < hw and 0 <= y < hh):
                continue
            if gold[y, x]:
                continue
            v = W[y, x]
            if R_NEAR[0] <= r <= R_NEAR[1]:
                accn.append(v)
            elif R_FAR[0] <= r <= R_FAR[1]:
                accf.append(v)
        near[a] = float(np.mean(accn)) if accn else np.nan
        far[a] = float(np.mean(accf)) if accf else np.nan
    D = near - far
    return D, near


def eval_file(nm, cx0, cy0, use_contrast):
    img = load(os.path.join(DIR, nm))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    V, S, H = hsv[..., 2], hsv[..., 1], hsv[..., 0]
    W = V * (255.0 - S) / 255.0
    gold = (H >= 14) & (H <= 34) & (S >= 110) & (V >= 140)
    hh, hw = img.shape[:2]

    azs, pks, secs = [], [], []
    for dy in range(-3, 4):
        for dx in range(-3, 4):
            D, near = profiles(W, gold, cx0 + dx, cy0 + dy, hw, hh)
            if use_contrast:
                sig = D
            else:
                good = ~np.isnan(near)
                if not good.any():
                    continue
                sig = np.where(good, near - np.nanmedian(near), np.nan)
            good = ~np.isnan(sig)
            if not good.any():
                continue
            j = int(np.nanargmax(sig))
            azs.append((j + 180) % 360 - 180)
            m = sig.copy()
            for d in range(-40, 41):
                m[(j + d) % NTH] = -np.inf
            pks.append(float(sig[j]))
            secs.append(float(np.nanmax(m)))
    if not azs:
        return None
    azs = np.array(azs, float)
    base = azs[4 * 7 // 2] if len(azs) == 49 else azs[0]
    # 最大簇占比
    best = max(((np.abs((azs - a + 180) % 360 - 180) <= 15).mean() for a in azs))
    return dict(n=len(azs), base=float(base), frac15=float(best),
                peak_minus_sec=float(np.median(np.array(pks) - np.array(secs))),
                peak_med=float(np.median(pks)))


print("=" * 104)
print("%-4s | %-38s | %-38s" % ("", "A) 近环带 − 中位数（当前实现）", "B) 近环带 − 远环带（环带对比度）"))
print("%-4s | %8s %8s %8s %8s | %8s %8s %8s %8s"
      % ("tag", "基准°", "簇15%", "峰-次", "峰", "基准°", "簇15%", "峰-次", "峰"))
print("-" * 104)
rep = {}
for tag, (nm, (cx, cy)) in FILES.items():
    A = eval_file(nm, cx, cy, False)
    B = eval_file(nm, cx, cy, True)
    rep[tag] = dict(median=A, contrast=B)
    print("%-4s | %8.1f %7.0f%% %8.1f %8.1f | %8.1f %7.0f%% %8.1f %8.1f"
          % (tag, A["base"], 100 * A["frac15"], A["peak_minus_sec"], A["peak_med"],
             B["base"], 100 * B["frac15"], B["peak_minus_sec"], B["peak_med"]))

good_a = sum(1 for v in rep.values() if v["median"]["frac15"] >= 0.70)
good_b = sum(1 for v in rep.values() if v["contrast"]["frac15"] >= 0.70)
print("-" * 104)
print("稳定样本数（簇15%% >= 70%%）： A) 减中位数 %d/9    B) 环带对比度 %d/9" % (good_a, good_b))
json.dump(rep, open(os.path.join(OUT, "cone_stability2.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("saved cone_stability2.json")
