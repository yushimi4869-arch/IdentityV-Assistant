# -*- coding: utf-8 -*-
"""视野扇形（朝向）标定 —— 用「与盘心连通」约束，而不是全局色段。

## 为什么之前失败、这次为什么可能成

`hud.py:559-566` 记录了两条失败路径：
  ① 黄盘里的白竖条 → 12 帧角度恒定（86~96°）⇒ 是玩家剪影，不是朝向指针。
  ② 黄盘右侧的灰三角 → 色段（S≤45 / V 60-140 / 离盘心≤95px）**全局**扫，
     121 帧抽样里抓到 2k~21k px 的其他灰元素 ⇒ 朝向 7°~356° 无区分度。

失败根因不是"信号不存在"，而是**判据没有把扇形和走廊分开**：
走廊本身就是冷蓝灰（H≈105-114），全局色段必然把它一起抓进来。

放大目视（`marker_zoom.png`，8 个样本）显示扇形确实清晰存在：
从盘心向上张开的一片近无色灰白，长约 45~50px，张角约 35~45°。

## 这次的做法

三步收窄，每步都可目视核对：
  ① **锚**：金黄盘心 c（已有判据）；
  ② **近无色**：S 低 + V 在盘中高区间（走廊是**有色**的冷蓝灰 ⇒ S 明显更高）；
  ③ **连通**：只保留**从盘心邻域出发**能连到的像素 —— 扇形是贴着盘心长出来的。

输出每个样本的扇形质心方位角 + 叠加射线的核对图。**先出图，再上数字。**

⚠️ 只读 + 只写 logs/route_guide/。本轮不改任何生产常量。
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

R = 75          # 盘心邻域半径
Z = 4
report = {}


def gold_center(img):
    """金黄盘心。复用两段色带判据，只取「全览」带内 white 最高者。"""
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
    best = None
    for i in range(1, n):
        x, y, w, h, a = st[i]
        short, long_ = min(w, h), max(w, h)
        if not (60 <= a <= 340 and 6 <= short <= 18):
            continue
        white = int(((S[y:y + h, x:x + w] < 70) & (V[y:y + h, x:x + w] > 170)).sum())
        if best is None or (white, a) > (best[1], best[2]):
            best = (i, white, int(a), (int(ce[i][0]), int(ce[i][1])))
    return best


tiles = []
print("=" * 88)
print("视野扇形标定：盘心 → 近无色连通域 → 方位角")
for tag, nm in SAMPLES:
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        print("  MISSING", nm); continue
    img = load(p)
    g = gold_center(img)
    if g is None:
        print("  %-3s 没找到金盘" % tag); continue
    _, white, ga, (cx, cy) = g
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)

    # 邻域窗
    x1, y1 = max(0, cx - R), max(0, cy - R)
    x2, y2 = min(img.shape[1], cx + R + 1), min(img.shape[0], cy + R + 1)
    sv = S[y1:y2, x1:x2]; vv = V[y1:y2, x1:x2]; hv = H[y1:y2, x1:x2]
    lx, ly = cx - x1, cy - y1

    yy, xx = np.mgrid[0:sv.shape[0], 0:sv.shape[1]]
    rr = np.sqrt((xx - lx) ** 2 + (yy - ly) ** 2)
    # 金黄盘本身要排除
    is_gold = ((hv >= 14) & (hv <= 34) & (sv >= 110) & (vv >= 140))

    print("-" * 88)
    print("  %-3s 盘心=(%d,%d) area=%d white=%d" % (tag, cx, cy, ga, white))
    best_cfg = None
    for s_thr in (30, 40, 50, 60):
        for v_lo, v_hi in ((90, 200), (110, 210), (130, 220)):
            cand = ((sv <= s_thr) & (vv >= v_lo) & (vv <= v_hi) &
                    (rr <= R) & (rr >= 8) & (~is_gold)).astype(np.uint8)
            nc, lc, sc, cc = cv2.connectedComponentsWithStats(cand, 8)
            # 取「距盘心最近」的连通域（扇形贴着盘心长出来）
            pick = None
            for i in range(1, nc):
                if sc[i, 4] < 120:
                    continue
                d = math.hypot(cc[i][0] - lx, cc[i][1] - ly)
                score = (d, -sc[i, 4])
                if pick is None or score < pick[0]:
                    pick = (score, i)
            if pick is None:
                continue
            i = pick[1]
            bx, by, bw, bh, a = sc[i]
            cxx, cyy = cc[i]
            az = math.degrees(math.atan2(cyy - ly, cxx - lx))
            mean_s = float(sv[lc == i].mean()); mean_v = float(vv[lc == i].mean())
            rec = dict(s_thr=s_thr, v=(v_lo, v_hi), area=int(a), az=round(az, 1),
                       d=round(math.hypot(cxx - lx, cyy - ly), 1),
                       bbox=[int(bx + x1), int(by + y1), int(bw), int(bh)],
                       mean_s=round(mean_s, 1), mean_v=round(mean_v, 1))
            if best_cfg is None or a > best_cfg["area"]:
                best_cfg = rec
    if best_cfg is None:
        print("     所有参数组合都没找到连通域")
        continue
    print("     最优: S<=%d V%d-%d  area=%4d  方位角=%7.1f°  重心距盘心=%.1f  meanS=%.1f meanV=%.1f  bbox=%s"
          % (best_cfg["s_thr"], best_cfg["v"][0], best_cfg["v"][1], best_cfg["area"],
             best_cfg["az"], best_cfg["d"], best_cfg["mean_s"], best_cfg["mean_v"],
             best_cfg["bbox"]))
    report[tag] = best_cfg

    # 出图：叠加射线
    vis = img[y1:y2, x1:x2].copy()
    cv2.drawMarker(vis, (lx, ly), (0, 0, 255), cv2.MARKER_CROSS, 15, 1)
    rad = math.radians(best_cfg["az"])
    cv2.line(vis, (lx, ly), (int(lx + 55 * math.cos(rad)), int(ly + 55 * math.sin(rad))),
             (0, 0, 255), 2)
    cv2.rectangle(vis, (best_cfg["bbox"][0] - x1, best_cfg["bbox"][1] - y1),
                  (best_cfg["bbox"][0] - x1 + best_cfg["bbox"][2],
                   best_cfg["bbox"][1] - y1 + best_cfg["bbox"][3]), (0, 255, 0), 1)
    big = cv2.resize(vis, (vis.shape[1] * Z, vis.shape[0] * Z), interpolation=cv2.INTER_NEAREST)
    cv2.putText(big, "%s  az=%.0f" % (tag, best_cfg["az"]), (6, 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    tiles.append(big)

COLS = 3
while len(tiles) % COLS:
    tiles.append(np.zeros_like(tiles[0]))
sheet = np.vstack([np.hstack(tiles[i:i + COLS]) for i in range(0, len(tiles), COLS)])
imwrite_u(os.path.join(OUT, "cone_calib.png"), sheet)
json.dump(report, open(os.path.join(OUT, "cone_calib.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("=" * 88)
print("方位角汇总：", {k: v["az"] for k, v in report.items()})
print("saved cone_calib.png / cone_calib.json")
