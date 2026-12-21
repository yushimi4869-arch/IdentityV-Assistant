# -*- coding: utf-8 -*-
"""脚印（撤离路径地贴）判据探索 —— **结论：不可收敛，已否决（2026-09-27）**。

保留这个文件不是为了继续用，而是为了**让下一位不要再走这四条死路**。
它会打印正/负样本的候选块对照表；你会看到两边完全重叠。

================================ 结论 ================================
四条技术路线全部失败，失败方式一致：**负样本（无脚印场景）的候选数与正样本重叠**。
不是阈值调不好的问题，是"脚印"与地板/墙面/建筑结构在可用特征上**不可分**。

  ① HSV 绝对阈值（`S≤90 & V≥150`）—— 上一班就试过，混入地板反光。
     换成粉色更糟：被红地毯刷出 88 个假块。**脚印不是粉色**（那是同色地板的错觉）。
  ② white-top-hat（K=61）—— 响应最大值确实来自脚印，但**同时来自角色草帽、
     底部 HUD 图标、顶部文字**；掩码主体是"角色本人 + UI"。
  ③ ②+地面 ROI+形状判据（细长椭圆/面积/填充率）—— 正样本 12~36 块，
     负样本 5~35 块，**区间重叠**；且几乎每帧都稳定多出同一块 (46,316) = 左下 G 键。
  ④ 「半透明贴花」特征（局部变亮 `dV>10` 且饱和度不升 `dS<5`）——
     候选暴涨到 48~146 块，掩码主体是**门框/护墙板/地板纹理的结构边缘**。
     脚印的对比度低于建筑边缘。

============================ 为什么该否决 ============================
1. **它是冗余信号。** 撤离导航已有两个可用信号，都带方位/位置：
     - `core/hud.py::RadarArrowReader`  —— 常驻 UI 箭头链（4/4 检出，带 bearing）
     - `core/hud.py::EyeMarkerReader`   —— 撤离点眼睛光标（2/2 检出，带屏幕坐标）
2. **它本来就是坏信号。** 用户已确认：脚印**必须低头**才看得见，低头会丢前方视野。
   把主信号押在一个要求"盲开"的东西上，是设计错误。
3. **强行凑一个会害人。** 低阈值下每帧几十个误检，会污染状态机 → 比没有更糟。
4. **样本条件不够。** 没有"确认无脚印"的负样本 ground truth（p01/p05/p08 只是
   "用户没提到脚印"，不能证明没有）。在不可靠的负样本上抠阈值 = 白费功夫
   （这正是 L2 卡掉一整轮的根因，见 DECISIONS D010）。

⚠️ 唯一可能让它复活的情形：**雷达箭头在超出范围时会消失**（evac1 的 s08~s11 即如此，
证据还不够）。若确认"存在某段路既无箭头又看不到终点"，才值得回头考虑——
那时**先找用户确认**，不要凭样本猜。

用法（仅供复盘/量化）：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_footprint.py --method tophat
    $PY tools/probe_footprint.py --method satur
"""
import argparse
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "footprobe")

# 正样本：用户明确指认过有脚印的撤离帧。负样本：探索场景（**非**可靠 ground truth）。
SAMPLES = [
    ("evac2/s05", "pngshots/evac2/s05_013043.png", True),
    ("evac2/s02", "pngshots/evac2/s02_012933.png", True),
    ("evac2/s04", "pngshots/evac2/s04_013032.png", True),
    ("evac2/s06", "pngshots/evac2/s06_013052.png", True),
    ("evac1/s06", "pngshots/evac1/s06_011945.png", True),
    ("p01", "pngshots/p01.png", False),
    ("p05", "pngshots/p05.png", False),
    ("p08", "pngshots/p08.png", False),
]

ROI = (0, 150, 1700, 880)      # 排除顶栏 / 底部 HUD / 右侧 UI 栏
K = 61


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, img):
    ok, enc = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(p)
    enc.tofile(p)


def mask_of(img, method):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (K, K))
    if method == "hsv":
        # 路线①：绝对阈值（复现旧判据）
        S, V = hsv[:, :, 1], hsv[:, :, 2]
        return ((S <= 90) & (V >= 150)).astype(np.uint8) * 255
    if method == "tophat":
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        th = cv2.morphologyEx(g, cv2.MORPH_TOPHAT, k)
        return (th > 40).astype(np.uint8) * 255
    if method == "satur":
        S = hsv[:, :, 1].astype(np.int16)
        V = hsv[:, :, 2].astype(np.int16)
        dV = V - cv2.morphologyEx(V.astype(np.uint8), cv2.MORPH_OPEN, k).astype(np.int16)
        Sbase = cv2.morphologyEx(S.astype(np.uint8), cv2.MORPH_OPEN, k).astype(np.int16)
        return ((dV > 10) & (S - Sbase < 5)).astype(np.uint8) * 255
    raise ValueError(method)


def blocks(mask, shape_method):
    x1, y1, x2, y2 = ROI
    band = np.zeros(mask.shape, np.uint8)
    band[y1:y2, x1:x2] = 1
    m = (mask & band * 255)
    if shape_method:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i, s in enumerate(st[1:], 1):
        a = int(s[4])
        bw, bh = int(s[2]), int(s[3])
        lm = max(bw, bh)
        if not (25 <= a <= 900 and 14 <= lm <= 85):
            continue
        if shape_method and min(bw, bh) / max(1, lm) < 0.28:
            continue
        out.append((round(ce[i][0]), round(ce[i][1]), a))
    return out, m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--method", choices=["hsv", "tophat", "satur"], default="tophat")
    ap.add_argument("--shape", action="store_true", help="叠加形状判据（面积/长宽比）")
    ap.add_argument("--out", default="footprobe.png")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)

    rows = []
    print(f"方法={a.method}  形状判据={a.shape}  ROI={ROI}  K={K}")
    for tag, rel, pos in SAMPLES:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            print(f"MISS {rel}")
            continue
        img = imread_u(p)
        cands, m = blocks(mask_of(img, a.method), a.shape)
        print(f"  {tag:10s} pos={pos}  cand={len(cands):4d}  area_sum={sum(c[2] for c in cands):7d}")
        vis = img.copy()
        n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
        for i, s in enumerate(st[1:], 1):
            if int(s[4]) < 25:
                continue
            cv2.rectangle(vis, (int(s[0]), int(s[1])),
                          (int(s[0] + s[2]), int(s[1] + s[3])), (0, 0, 255), 2)
        small = cv2.resize(np.hstack([img, cv2.cvtColor(m, cv2.COLOR_GRAY2BGR), vis]),
                           None, fx=0.36, fy=0.36, interpolation=cv2.INTER_AREA)
        small = cv2.copyMakeBorder(small, 20, 4, 4, 4, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(small, f"{tag} pos={pos} cand={len(cands)}", (8, 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(small)
    if rows:
        wid = max(r.shape[1] for r in rows)
        rows = [cv2.copyMakeBorder(r, 0, 0, 0, wid - r.shape[1],
                                   cv2.BORDER_CONSTANT, value=(40, 40, 40)) for r in rows]
        out = os.path.join(OUT, a.out)
        imwrite_u(out, np.vstack(rows))
        print("→", os.path.relpath(out, ROOT))
    print("\n** 正负样本候选数必然重叠 —— 这就是本文件存在的意义：别再来一遍。**")


if __name__ == "__main__":
    sys.exit(main())
