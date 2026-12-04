# -*- coding: utf-8 -*-
"""临时探针 K：三个必须先钉死的事实。

K1 `MapReader.is_open` 有没有**假阳性**？（H 帧 f12/frame_00102 肉眼看是 3D 世界，却过了闸）
K2 主人指引图 vs 09-28 的 `map_overview`：是**同一张底图**还是只是相似？
K3 `evac1/s02` 那张明显不同的地图，是不是**另一张地图/另一层**？

只读 `logs/**` + `pngshots/**` + `templates/**`，只写 `logs/route_guide/`。
"""
import glob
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
guide = cv2.imread(os.path.join(OUT, "guide_original.png"))

# ============================================ K1 is_open 假阳性
print("==== K1：is_open 分数分布（谁在假阳性）====")
gate = hud.MAP_OPEN_GATE
print("闸：tpl=%s roi=%s threshold=%.2f"
      % (gate["tpl"], gate["roi"], gate["threshold"]))
files = (sorted(glob.glob("logs/_f11_frames/*.png")) +
         sorted(glob.glob("logs/_f12_frames/*.png")) +
         sorted(glob.glob("logs/_f10_frames/*.png")))
rows = []
for f in files:
    img = cv2.imread(f)
    if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
        continue
    s, _ = mr.bank.best_score(img, gate["tpl"], roi=gate["roi"])
    rows.append((float(s), f))
rows.sort(key=lambda t: -t[0])
print("  总共 %d 帧，>=0.60 的 %d 帧" % (len(rows), sum(1 for s, _ in rows if s >= 0.60)))
print("  分数最高 12 帧：")
for s, f in rows[:12]:
    print("    %.4f  %s" % (s, f))
print("  分数 0.5~0.6 的帧数：%d" % sum(1 for s, _ in rows if 0.50 <= s < 0.60))
import collections
band = collections.Counter()
for s, _ in rows:
    band[round(s, 1)] += 1
print("  分数直方图：", dict(sorted(band.items(), reverse=True)))

# 对 H 帧做人工核对：把闸的 ROI 裁出来看
for f in ("logs/_f12_frames/frame_00102.png", "logs/_f12_frames/frame_00163.png"):
    img = cv2.imread(f)
    if img is None:
        continue
    x1, y1, x2, y2 = gate["roi"]
    sub = img[y1:y2, x1:x2]
    cv2.imwrite(os.path.join(OUT, "gate_roi_%s.png" % os.path.basename(f)[:-4]),
                cv2.resize(sub, None, fx=3, fy=3, interpolation=cv2.INTER_LANCZOS4))
    s, loc = mr.bank.best_score(img, gate["tpl"], roi=gate["roi"])
    print("  %s → %.4f @%s" % (os.path.basename(f), s, loc))

# ============================================ K2 逐像素
print("\n==== K2：指引图 vs 09-28 map_overview 逐像素 ====")
for other in ("pngshots/map_f9/map_overview.png", "pngshots/evac1/s02_011907.png",
              "pngshots/_misc_0928b/s11_174101__MuMu-20260928-174100-947.png"):
    if not os.path.exists(other):
        print("  缺 %s" % other)
        continue
    b = cv2.imread(other)
    a_p = guide[Y1:Y2, X1:X2]
    b_p = b[Y1:Y2, X1:X2]
    d = cv2.absdiff(a_p, b_p).max(axis=2)
    print("  %-52s 平均差 %6.2f ｜ 差异>15 的像素 %7d (%.1f%%)"
          % (os.path.basename(other), d.mean(), int((d > 15).sum()),
             100.0 * (d > 15).sum() / d.size))
    # 差异分布图
    vis = cv2.resize((np.clip(d, 0, 90) * 2).astype(np.uint8), None, fx=0.7, fy=0.7)
    cv2.imwrite(os.path.join(OUT, "diff_%s.png" % os.path.basename(other)[:-4]), vis)

# ============================================ K3 不同地图的身份
print("\n==== K3：把手上的『全览』帧按结构聚类 ====")
ovs = []
for f in (sorted(glob.glob("logs/**/*.png", recursive=True)) +
          sorted(glob.glob("pngshots/**/*.png", recursive=True)) +
          sorted(glob.glob("pngshots/**/*.jpg", recursive=True))):
    img = cv2.imread(f)
    if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
        continue
    try:
        if not mr.is_open(img):
            continue
    except Exception:                                        # noqa: BLE001
        continue
    d = mr.read(img)
    if d["player"] is not None:
        continue                                             # 只看全览
    p = img[Y1:Y2, X1:X2]
    g = cv2.cvtColor(p, cv2.COLOR_BGR2GRAY)
    ovs.append((f, g))

print("  全览帧 %d 张" % len(ovs))
ref = cv2.cvtColor(guide[Y1:Y2, X1:X2], cv2.COLOR_BGR2GRAY)
scored = []
for f, g in ovs:
    s = float(cv2.matchTemplate(g, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
    scored.append((s, f))
scored.sort(key=lambda t: -t[0])
for s, f in scored:
    print("    NCC=%.4f  %s" % (s, f))
