# -*- coding: utf-8 -*-
"""极坐标展开图：把盘心邻域摊成「角度 × 半径」的图，扇形直接可见。

## 前面的教训（照抄，别再犯）

  · `_v2_cone.py`（色段 S<=60 & V 90-200）→ 抓到整片走廊（bbox 150x115），
    方位角 157/140 全是走廊几何。**近无色是走廊和扇形的共同点，分不开。**
  · `_v2_coneprof.py`（径向剖面 r∈[14,50]）→ N1 峰值 97°（下方），与目视矛盾。
  · `_v2_rawpx.py` 逐像素读数**破案**：垂直过盘心的那一列
        dy=-8  V=131 S=18   ← 最白
        dy=-10 V=123 S=25
        dy=-12 V=113 S=34
        dy=-14 V=104 S=42
        dy=-16 V= 97 S=53
        dy=-18 V= 90 S=62   ← 已回到走廊
    ⇒ **扇形只有 ~18px 长**（从盘心朝外），不是 45px。
      之前 r∈[14,50] 把绝大部分采样点放在扇形**外面** ⇒ 被走廊稀释成噪声。

## 这次

  ① 展开半径只到 60，但**判据用 r∈[9,20]**（扇形真实长度）；
  ② 用「白度」W = V·(255−S)/255 而不是 V（半透明白 ⇒ V↑ 且 S↓，双管齐下）；
  ③ **减掉同环带中位数**，去掉走廊的全局偏置；
  ④ 出极坐标展开图，扇形应呈一块**楔形亮斑**，人眼可判。

⚠️ 只读。所有数字都附展开图，先看图再看数。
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

NTH, RMAX = 360, 60
R_IN = (9, 20)                 # 扇形真实长度（rawpx 实测 ~18px）

# 角度索引：0 => 屏幕右(0°)，90 => 屏幕下(+90°)，270 => 屏幕上(-90°)
TH = np.deg2rad(np.arange(NTH))
CT, ST = np.cos(TH), np.sin(TH)

rows, report = [], {}
for tag, nm in FILES.items():
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        continue
    img = load(p)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    V, S = hsv[..., 2], hsv[..., 1]
    W = V * (255.0 - S) / 255.0
    Hh = hsv[..., 0]
    cx, cy = MARK[tag]

    pol = np.zeros((NTH, RMAX + 1), np.float32)
    for ri in range(RMAX + 1):
        xs = np.clip(np.round(cx + ri * CT).astype(np.int32), 0, img.shape[1] - 1)
        ys = np.clip(np.round(cy + ri * ST).astype(np.int32), 0, img.shape[0] - 1)
        pol[:, ri] = W[ys, xs]
    # 盘体本身要排除（金黄：H 14-34 & S>=110 & V>=140）
    polg = np.zeros_like(pol, bool)
    for ri in range(RMAX + 1):
        xs = np.clip(np.round(cx + ri * CT).astype(np.int32), 0, img.shape[1] - 1)
        ys = np.clip(np.round(cy + ri * ST).astype(np.int32), 0, img.shape[0] - 1)
        polg[:, ri] = ((Hh[ys, xs] >= 14) & (Hh[ys, xs] <= 34) &
                       (S[ys, xs] >= 110) & (V[ys, xs] >= 140))

    band = pol[:, R_IN[0]:R_IN[1] + 1].copy()
    band_m = np.where(polg[:, R_IN[0]:R_IN[1] + 1], np.nan, band)
    with np.errstate(all="ignore"):
        prof = np.nanmean(band_m, axis=1)
    prof = np.nan_to_num(prof, nan=float(np.nanmedian(prof)))
    base = float(np.median(prof))
    dev = prof - base
    imax = int(np.argmax(dev))
    az = (imax + 180) % 360 - 180

    # 楔形张角：dev 连续 > 一半峰值的角度跨度
    half = dev[imax] * 0.5
    if dev[imax] > 0:
        lo = imax; hi = imax
        while dev[(lo - 1) % NTH] > half and (imax - lo) % NTH < 90:
            lo -= 1
        while dev[(hi + 1) % NTH] > half and (hi - imax) % NTH < 90:
            hi += 1
        span = (hi - lo) % NTH + 1
    else:
        span = 0

    # 对比另一条独立证据：不扣中位数，直接取「最白方向」
    imax_raw = int(np.argmax(prof))
    az_raw = (imax_raw + 180) % 360 - 180

    report[tag] = dict(cx=cx, cy=cy, base=round(base, 1),
                       peak_az=int(az), peak_dev=round(float(dev[imax]), 1),
                       span_half=int(span), raw_az=int(az_raw),
                       dev_up=round(float(dev[270]), 1), dev_dn=round(float(dev[90]), 1),
                       dev_lf=round(float(dev[180]), 1), dev_rt=round(float(dev[0]), 1))
    print("### %-3s 盘心(%d,%d)  W基准=%.1f" % (tag, cx, cy, base))
    print("    峰值方位 %+4d°  dev=%+.1f  半高张角 %d°   |  不扣基准的最白方向 %+d°"
          % (az, dev[imax], span, az_raw))
    print("    dev 上=%+.1f 下=%+.1f 左=%+.1f 右=%+.1f" %
          (dev[270], dev[90], dev[180], dev[0]))

    # 极坐标展开图（θ 横轴，r 纵轴，上=小 r）—— 垂直翻转让盘心在底部
    pv = np.clip((pol - np.percentile(pol, 5)) /
                 max(1e-6, np.percentile(pol, 99) - np.percentile(pol, 5)) * 255,
                 0, 255).astype(np.uint8)
    pv = cv2.applyColorMap(pv, cv2.COLORMAP_INFERNO)
    pv = cv2.resize(pv, (720, 180), interpolation=cv2.INTER_NEAREST)
    # 标出 -90(上) / 0(右) / +90(下) / 180(左)
    for deg, lab in ((-90, "UP(-90)"), (0, "RT(0)"), (90, "DN(+90)"), (180, "LF(180)")):
        xx = int((deg % 360) * 720 / NTH)
        cv2.line(pv, (xx, 0), (xx, 180), (255, 255, 255), 1)
        cv2.putText(pv, lab, (min(xx + 2, 640), 14), cv2.FONT_HERSHEY_SIMPLEX, 0.35,
                    (255, 255, 255), 1)
    cv2.putText(pv, "%s peak=%+d dev=%+.1f span=%d" % (tag, az, dev[imax], span),
                (4, 174), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)

    R = 60
    sub = img[max(0, cy - R):cy + R, max(0, cx - R):cx + R].copy()
    lx, ly = cx - max(0, cx - R), cy - max(0, cy - R)
    rad = math.radians(az)
    cv2.arrowedLine(sub, (lx, ly),
                    (int(lx + 45 * math.cos(rad)), int(ly + 45 * math.sin(rad))),
                    (0, 0, 255), 2, tipLength=0.28)
    sub = cv2.resize(sub, (240, 240), interpolation=cv2.INTER_NEAREST)
    cv2.putText(sub, "az=%+d" % az, (4, 236), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)

    row = np.zeros((max(pv.shape[0], sub.shape[0]) + 6,
                    pv.shape[1] + sub.shape[1] + 8, 3), np.uint8)
    row[:pv.shape[0], :pv.shape[1]] = pv
    row[:sub.shape[0], pv.shape[1] + 8:] = sub
    rows.append(row)

sheet = np.vstack(rows)
imwrite_u(os.path.join(OUT, "cone_polar.png"), sheet)
json.dump(report, open(os.path.join(OUT, "cone_polar.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("\n方位角汇总：", {k: v["peak_az"] for k, v in report.items()})
print("不扣基准：  ", {k: v["raw_az"] for k, v in report.items()})
print("saved cone_polar.png / cone_polar.json")
