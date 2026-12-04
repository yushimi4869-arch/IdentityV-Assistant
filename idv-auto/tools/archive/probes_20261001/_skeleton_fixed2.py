# -*- coding: utf-8 -*-
"""临时探针 L2：**地图骨架逐局是否固定**（修正版）。

L1 的 bug：`cv2.phaseCorrelate` 要求两个输入**同尺寸**，我直接喂了不同尺寸 ⇒ 静默失败。
本版把缩放后的图放进与目标同尺寸的画布再做相位相关。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/`。
"""
import glob
import itertools
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
PW, PH = X2 - X1, Y2 - Y1
mr = hud.MapReader()
print("面板 %dx%d" % (PW, PH), flush=True)


def panel_v(img):
    return cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)[:, :, 2].astype(np.float32)


def ncc_same(a, b):
    if a.shape != b.shape:
        return -1.0
    return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0])


def fit_canvas(src, size=(PH, PW)):
    """把 src 缩放到不超过画布后**左上对齐**放入画布。"""
    h, w = src.shape[:2]
    k = min(1.0, size[0] / float(h), size[1] / float(w))
    if k < 1.0:
        src = cv2.resize(src, (max(2, int(w * k)), max(2, int(h * k))),
                         interpolation=cv2.INTER_AREA)
    c = np.zeros(size, np.float32)
    c[:src.shape[0], :src.shape[1]] = src
    return c, k


def align(a, b, scales):
    """a → b 的最佳缩放+平移；返回 (ncc, scale, offset)。"""
    best = (ncc_same(a, b), 1.0, (0.0, 0.0))
    for s in scales:
        h, w = max(8, int(a.shape[0] * s)), max(8, int(a.shape[1] * s))
        if h > 4 * PH or w > 4 * PW:
            continue
        aa = cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA)
        ca, _ = fit_canvas(aa)                    # a 缩放后放进 b 的画布
        try:
            (dx, dy), _ = cv2.phaseCorrelate(np.float32(ca), np.float32(b))
        except Exception:                                    # noqa: BLE001
            continue
        M = np.float32([[1, 0, -dx], [0, 1, -dy]])
        c2 = cv2.warpAffine(ca, M, (PW, PH))
        v = ncc_same(b, c2)
        if v > best[0]:
            best = (v, s, (round(float(dx), 1), round(float(dy), 1)))
    return best


def collect():
    groups = {
        "0928_1125": ["pngshots/map_f9/map_overview.png"],
        "★指引图": [os.path.join(OUT, "guide_original.png")],
        "0927_evac1": ["pngshots/evac1/s02_011907.png",
                       "pngshots/evac1/s03_011911.png"],
        "0928_1741": ["pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png"],
        "0929_f11": sorted(glob.glob("logs/_f11_frames/*.png")),
        "0929_f10": sorted(glob.glob("logs/_f10_frames/*.png")),
        "1001_f12": sorted(glob.glob("logs/_f12_frames/*.png")),
    }
    out = {}
    for name, files in groups.items():
        rows = []
        for f in files:
            img = cv2.imread(f)
            if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
                continue
            s, _ = mr.bank.best_score(img, hud.MAP_OPEN_GATE["tpl"],
                                      roi=hud.MAP_OPEN_GATE["roi"])
            if s < hud.MAP_OPEN_GATE["threshold"]:
                continue
            d = mr.read(img)
            rows.append(dict(f=f, v=panel_v(img), gate=float(s),
                             view="全览" if d["player"] is None else "我的位置",
                             warm=sum(r["area"] for r in d["rooms"]),
                             player=(d["player"] or {}).get("center"),
                             chests=len(d["chests"])))
        out[name] = rows
        ov = [r for r in rows if r["view"] == "全览"]
        my = [r for r in rows if r["view"] == "我的位置"]
        print("%-12s 过闸 %-4d ｜ 全览 %-3d 我的位置 %-3d" % (name, len(rows), len(ov), len(my)),
              flush=True)
    return out


G = collect()

# ---- 全览代表帧 ----
reps = {}
for name, rows in G.items():
    ov = [r for r in rows if r["view"] == "全览"]
    if ov:
        reps[name] = max(ov, key=lambda r: r["warm"])
print("\n全览代表帧：", flush=True)
for n, r in reps.items():
    print("  %-12s %-42s 暖棕 %6d 玩家 %s"
          % (n, os.path.basename(r["f"]), r["warm"], r["player"]), flush=True)

SC = [round(0.30 + 0.02 * i, 2) for i in range(96)]          # 0.30 ~ 2.20
names = list(reps)
print("\n==== 全览帧两两对齐后 NCC（同骨架应 ≥0.85）====", flush=True)
print("%-12s | %s" % ("", " ".join("%-8s" % n[:8] for n in names)), flush=True)
cache = {}
for a in names:
    cells = []
    for b in names:
        if a == b:
            cells.append("%-8s" % "1.000")
            continue
        key = (a, b) if a < b else (b, a)
        if key not in cache:
            cache[key] = align(reps[a]["v"], reps[b]["v"], SC)
        cells.append("%-8.3f" % cache[key][0])
    print("%-12s | %s" % (a, " ".join(cells)), flush=True)

print("\n各对细节：", flush=True)
for (a, b), (v, s, off) in sorted(cache.items(), key=lambda t: -t[1][0]):
    print("  %-12s ↔ %-12s NCC %.3f ｜ scale %.2f ｜ off %s" % (a, b, v, s, off),
          flush=True)
