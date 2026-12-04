# -*- coding: utf-8 -*-
"""视野扇形：**极坐标剖面**实测，不猜色段参数。

## 上一版为什么错

`_v2_cone.py` 用 `S<=60 & V in [90,200]` 找「离盘心最近的连通域」，结果：
绿色的 bbox 全是 150x115 这种**整片走廊**（见 cone_calib.png），
方位角 157/140/-132 全是走廊左下角的几何产物，与扇形无关。

根因：走廊也是近无色（meanS 50.1 vs 扇形区同量级）⇒ **色段分不开**。
这正是 `hud.py:559-566` 记的那条失败。别再走色段这条路。

## 换法：以盘心为极点的径向剖面

扇形是「盘心正上方一片比走廊**更亮**的近白区域」。不猜 S/V 阈值，
而是量出来：对每个角度 θ（1° 一档），沿该方向在 r∈[10,55] 采样，
取 V 的**均值**与**最大值**曲线，再问「哪个 θ 最亮 / 亮区张角多大」。

同时输出极坐标热图（θ × r 的 V 矩阵）供目视核对 —— 扇形在图上应该是
一块明显的亮楔形。**先出图，再上数字。**

⚠️ 只读。修正了金盘判据（加 long<=22 形状门，排除黄色标注长条）。
"""
import cv2
import numpy as np
import os
import sys
import json
import math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud                                   # noqa: E402


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


SAMPLES = [
    ("N1", "MuMu-20261001-191358-359.png"),
    ("N2", "MuMu-20261001-191811-731.png"),
    ("V2", "路线指引V2.png"),
    ("S1", "路线指引原图&随机箱子样本1.png"),
    ("S2", "随机箱子样本2（新手局只会刷两个大箱子）.png"),
    ("S3", "随机箱子样本3.png"),
    ("S5", "随机箱子样本5.png"),
    ("X4", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"),
    ("X1", "附加：特殊区域雕像交互位置(全览模式）.png"),
]

RMAX = 60
NTH = 360


def gold_center(img, expect=None):
    """金黄盘心。**加了 long<=22 形状门** —— 否则会选中「⚠这个区域有可能不刷箱子！」
    那条 120x5 的黄色标注长条（V2 上实测过：area=292 white=0 排到第一）。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) &
         (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    P = hud.MAP_PANEL
    inbox = np.zeros_like(m)
    inbox[P[1]:P[3], P[0]:P[2]] = 1
    m &= inbox
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    cand = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        short, long_ = min(w, h), max(w, h)
        if not (60 <= a <= 340 and 6 <= short <= 18 and long_ <= 22):
            continue
        cand.append((int(a), int(ce[i][0]), int(ce[i][1])))
    if not cand:
        return None
    if expect is not None:
        cand.sort(key=lambda c: (c[1] - expect[0]) ** 2 + (c[2] - expect[1]) ** 2)
    else:
        cand.sort(reverse=True)
    return cand[0]


EXPECT = {"N1": (1069.6, 759.4), "N2": (1070.0, 762.5), "V2": (1072.0, 772.0),
          "S1": (1071.8, 772.1), "S2": (1066.0, 774.6), "S3": (1067.3, 750.8),
          "S5": (1071.0, 759.3), "X4": (1157.3, 800.9), "X1": (1130.0, 317.0)}

report = {}
heat = []
print("=" * 90)
print("极坐标剖面：每个角度的 V 均值 / 最大值（r 10..55，盘心为极点）")
for tag, nm in SAMPLES:
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        print("  MISSING", nm); continue
    img = load(p)
    g = gold_center(img, EXPECT.get(tag))
    if g is None:
        print("  %-3s 没找到金盘" % tag); continue
    ga, cx, cy = g
    print("-" * 90)
    print("  %-3s 盘心=(%d,%d) area=%d  (期望 %s，偏差 %.1fpx)"
          % (tag, cx, cy, ga, EXPECT.get(tag),
             math.hypot(cx - EXPECT[tag][0], cy - EXPECT[tag][1]) if tag in EXPECT else -1))

    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    S = hsv[..., 1].astype(np.float32)
    V = hsv[..., 2].astype(np.float32)
    H = hsv[..., 0].astype(np.float32)

    prof_v = np.zeros(NTH, np.float32)
    prof_vmax = np.zeros(NTH, np.float32)
    prof_s = np.zeros(NTH, np.float32)
    mat = np.zeros((NTH, RMAX + 1), np.float32)          # θ × r 的 V
    for ti in range(NTH):
        th = math.radians(ti)
        ct, st_ = math.cos(th), math.sin(th)
        vs, ss = [], []
        for r in range(10, RMAX + 1):
            x = int(round(cx + r * ct)); y = int(round(cy + r * st_))
            if not (0 <= x < img.shape[1] and 0 <= y < img.shape[0]):
                continue
            v = V[y, x]
            mat[ti, r] = v
            if r <= 55:
                vs.append(v); ss.append(S[y, x])
        if vs:
            prof_v[ti] = float(np.mean(vs))
            prof_vmax[ti] = float(np.max(vs))
            prof_s[ti] = float(np.mean(ss))

    # 屏幕坐标系 y 向下 ⇒ 方位角用 atan2(dy,dx)，0°=右，90°=下，-90°=上
    imax = int(np.argmax(prof_v))
    az_best = (imax + 180) % 360 - 180
    # 亮楔形：V 均值超过 (中位数 + 0.5*IQR) 的角度集合
    med = float(np.median(prof_v)); q75 = float(np.percentile(prof_v, 75))
    q25 = float(np.percentile(prof_v, 25))
    thr = med + 0.5 * (q75 - q25)
    hot = prof_v > thr
    idx = np.where(hot)[0]
    if len(idx):
        # 环形连续性：取绕圈最长的一段
        runs, cur = [], [idx[0]]
        for a, b in zip(idx, idx[1:]):
            if b == a + 1:
                cur.append(b)
            else:
                runs.append(cur); cur = [b]
        runs.append(cur)
        if len(runs) > 1 and runs[0][0] == 0 and runs[-1][-1] == NTH - 1:
            runs[0] = runs[-1] + runs[0]; runs.pop()
        run = max(runs, key=len)
        span = len(run)
        ctr = (run[len(run) // 2] + 180) % 360 - 180
    else:
        span, ctr = 0, None
    mid = float(np.median(prof_v))
    print("     V 剖面: 中位 %.1f  p25 %.1f  p75 %.1f  最亮角度 %d°(V=%.1f)"
          % (mid, q25, q75, az_best, prof_v[imax]))
    print("     亮楔形(>med+0.5IQR=%.1f): 张角 %d°  中心 %s°  (环形最长连续段)" % (thr, span, ctr))
    # 上/下/左/右 四点对比（帮助判断扇形到底朝哪）
    def at(deg):
        i = (deg + 360) % 360
        return float(prof_v[i])
    print("     方向 V 均值: 上(-90)=%.1f  下(+90)=%.1f  左(180)=%.1f  右(0)=%.1f"
          % (at(-90), at(90), at(180), at(0)))

    report[tag] = dict(cx=cx, cy=cy, area=ga,
                       v_med=round(mid, 1), v_max_at=az_best,
                       wedge_span=span, wedge_center=ctr,
                       v_up=round(at(-90), 1), v_down=round(at(90), 1),
                       v_left=round(at(180), 1), v_right=round(at(0), 1))
    heat.append((tag, prof_v, cx, cy))

# ---- 出图：极坐标热图（θ 横轴 0..359 展开，r 纵轴），每条样本一行 ----
rows = []
for tag, prof_v, cx, cy in heat:
    # 画成极坐标图：θ 为横轴、V 为纵轴的曲线，外加一个极坐标扇形示意
    w, h = 480, 120
    canvas = np.full((h, w, 3), 24, np.uint8)
    pv = prof_v
    lo, hi = float(pv.min()), float(pv.max())
    for i in range(w - 1):
        t0 = int(i * NTH / w); t1 = int((i + 1) * NTH / w)
        y0 = int(h - 1 - (pv[t0] - lo) / max(1e-6, hi - lo) * (h - 24))
        y1 = int(h - 1 - (pv[t1 % NTH] - lo) / max(1e-6, hi - lo) * (h - 24))
        cv2.line(canvas, (i, y0), (i + 1, y1), (0, 220, 255), 1)
    # 角度刻度：-90(上) 在 270? 我们用 i 就是 az 的 (i+180)%360-180 映射
    for deg, lab in ((-90, "up"), (0, "rt"), (90, "dn"), (180, "lf")):
        i = deg if deg >= 0 else deg + 360
        xx = int(i * w / NTH)
        cv2.line(canvas, (xx, 0), (xx, h), (70, 70, 70), 1)
        cv2.putText(canvas, lab, (xx + 2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.3, (150, 150, 150), 1)
    cv2.putText(canvas, tag, (4, h - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1)
    rows.append(canvas)
sheet = np.vstack(rows)
imwrite_u(os.path.join(OUT, "cone_profile.png"), sheet)

json.dump(report, open(os.path.join(OUT, "cone_profile.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("=" * 90)
print("saved cone_profile.png / cone_profile.json")
