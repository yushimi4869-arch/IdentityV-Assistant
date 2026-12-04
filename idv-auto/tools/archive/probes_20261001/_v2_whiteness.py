# -*- coding: utf-8 -*-
"""用「白度」而非 V 通道找视野扇形。

上一版 `_v2_vgrid.py` 打 V 矩阵失败：盘窗 V 范围 [8,251]（含黑墙与高亮 UI），
把那 5~10 灰阶的扇形信号压平了，矩阵上看不出扇形。

扇形是**半透明白**叠加在走廊上 ⇒ 三通道同向提升、饱和下降。
⇒ 候选量 = 白度 W = V * (255 - S) / 255（半透明白会使 V↑ 且 S↓，双管齐下）。

判据这次不猜阈值，改成**相对同一环带的中位数**：
以盘心为极点，对每个角度 θ 取 r∈[14,50] 的 W 均值，再看
  · 最亮的 θ（峰值方位）
  · 亮区是否呈**单峰楔形**（要求峰外两侧单调下降）
这样"走廊比别处亮"这种全局偏置会被中位数减掉。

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
from core import hud                                    # noqa: E402


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


MARK = {"N1": (1069, 759), "N2": (1070, 762), "S1": (1071, 772),
        "S2": (1066, 774), "S3": (1067, 750), "S5": (1071, 759),
        "X4": (1157, 800), "X1": (1130, 317), "X2": (1085, 536)}
FILES = {"N1": "MuMu-20261001-191358-359.png", "N2": "MuMu-20261001-191811-731.png",
         "S1": "路线指引原图&随机箱子样本1.png",
         "S2": "随机箱子样本2（新手局只会刷两个大箱子）.png",
         "S3": "随机箱子样本3.png", "S5": "随机箱子样本5.png",
         "X4": "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png",
         "X1": "附加：特殊区域雕像交互位置(全览模式）.png",
         "X2": "附加：特殊区域雕像交互位置.png"}

RAMP = " .:-=+*#%@"
NTH = 360
R0, R1 = 14, 50

prof = {}
for tag, nm in FILES.items():
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        continue
    img = load(p)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    V = hsv[..., 2].astype(np.float32)
    S = hsv[..., 1].astype(np.float32)
    W = V * (255.0 - S) / 255.0
    cx, cy = MARK[tag]

    # 排除金盘本身（金黄：H 14-34 且 S>=110）
    H = hsv[..., 0].astype(np.int16)
    gold = ((H >= 14) & (H <= 34) & (S >= 110) & (V >= 140))

    vals = np.zeros(NTH, np.float32)
    for ti in range(NTH):
        th = math.radians(ti)
        ct, st_ = math.cos(th), math.sin(th)
        acc = []
        for r in range(R0, R1 + 1):
            x = int(round(cx + r * ct)); y = int(round(cy + r * st_))
            if 0 <= x < img.shape[1] and 0 <= y < img.shape[0] and not gold[y, x]:
                acc.append(W[y, x])
        vals[ti] = float(np.mean(acc)) if acc else 0.0

    med = float(np.median(vals))
    dev = vals - med                       # **去掉全局偏置**，只看方向性差异
    imax = int(np.argmax(dev))
    az = (imax + 180) % 360 - 180
    prof[tag] = vals.copy()

    print("=" * 92)
    print("### %-3s 盘心(%d,%d)  W 中位=%.1f  dev 范围 [%.1f, %.1f]"
          % (tag, cx, cy, med, dev.min(), dev.max()))
    # 打印 24 个方位的 dev（每 15°），方便看结构
    line = "  "
    for k in range(24):
        a = -180 + k * 15
        i = a % 360
        line += "%+6.1f" % dev[i]
    print("  dev(每15°, 从-180°到+165°):")
    print(line)
    print("  峰值方位 %d°  dev=%.1f" % (az, dev[imax]))
    # 对比四方向
    def at(deg):
        return float(dev[deg % 360])
    print("  四向 dev: 上(-90)=%+.1f  下(+90)=%+.1f  左(180)=%+.1f  右(0)=%+.1f"
          % (at(-90), at(90), at(180), at(0)))

    # 出图：极坐标 dev 曲线 + 原图叠加最大方向
    w, h = 540, 130
    cv = np.full((h, w, 3), 20, np.uint8)
    lo, hi = float(dev.min()), float(dev.max())
    for i in range(w - 1):
        t0 = int(i * NTH / w); t1 = int((i + 1) * NTH / w)
        y0 = int(h - 12 - (dev[t0] - lo) / max(1e-6, hi - lo) * (h - 30))
        y1 = int(h - 12 - (dev[(t1) % NTH] - lo) / max(1e-6, hi - lo) * (h - 30))
        cv2.line(cv, (i, y0), (i + 1, y1), (0, 220, 255), 1)
    for deg, lab in ((-90, "up"), (0, "rt"), (90, "dn"), (180, "lf")):
        xx = int((deg % 360) * w / NTH)
        cv2.line(cv, (xx, 0), (xx, h - 22), (80, 80, 80), 1)
        cv2.putText(cv, lab, (xx + 2, 11), cv2.FONT_HERSHEY_SIMPLEX, 0.32, (160, 160, 160), 1)
    cv2.putText(cv, "%s  %+.0f  peak=%d" % (tag, med, az), (4, h - 5),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)

    R = 56
    vis = img[max(0, cy - R):cy + R, max(0, cx - R):cx + R].copy()
    lx, ly = cx - max(0, cx - R), cy - max(0, cy - R)
    rad = math.radians(az)
    cv2.arrowedLine(vis, (lx, ly), (int(lx + 48 * math.cos(rad)), int(ly + 48 * math.sin(rad))),
                    (0, 0, 255), 2, tipLength=0.25)
    vis = cv2.resize(vis, (vis.shape[1] * 3, vis.shape[0] * 3), interpolation=cv2.INTER_NEAREST)
    cv2.putText(vis, "az=%d" % az, (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    imwrite_u(os.path.join(OUT, "wd_%s.png" % tag), np.vstack([
        cv, np.zeros((6, vis.shape[1], 3), np.uint8), vis]))

json.dump({k: [float(x) for x in v] for k, v in prof.items()},
          open(os.path.join(OUT, "cone_w.json"), "w", encoding="utf-8"), indent=1)
print("\nsaved wd_*.png / cone_w.json")
