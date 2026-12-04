# -*- coding: utf-8 -*-
"""玩家标记放大普查 + 新闭环路径在真机帧上的落点。

两件事：
 ① **放大玩家标记看有没有朝向信息**（视野锥 / 箭头 / 方向盘）。
    `hud.py` 里「扇形视野测朝向」试过两种信号都失败（色段会抓到 2k~21k px 的其他
    灰元素）。但那是从**色段连通域**角度试的；这里换**放大目视**先看一眼，别急着上算法。
 ② 把 `v2_loop.json`（新闭环，97.7% 覆盖）画到**真机全览帧 N1** 上，确认整圈覆盖
    （旧 `v2_waypoints` 只有左半圈，见 real_N1_wp.png）。

⚠️ 只读 + 只写 logs/route_guide/。
"""
import cv2
import numpy as np
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud, vision                          # noqa: E402
import json                                            # noqa: E402


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, im):
    cv2.imencode(".png", im)[1].tofile(p)


SAMPLES = [
    ("N1", "MuMu-20261001-191358-359.png", (1069.6, 759.4)),
    ("N2", "MuMu-20261001-191811-731.png", (1070.0, 762.5)),
    ("V2", "路线指引V2.png", (1072.0, 772.0)),
    ("S1", "路线指引原图&随机箱子样本1.png", (1071.8, 772.1)),
    ("S2", "随机箱子样本2（新手局只会刷两个大箱子）.png", (1066.0, 774.6)),
    ("S3", "随机箱子样本3.png", (1067.3, 750.8)),
    ("S5", "随机箱子样本5.png", (1071.0, 759.3)),
    ("X4", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png", (1157.3, 800.9)),
]

# ============ ① 玩家标记放大 ============
R = 60          # 裁 ±60px
Z = 4           # 放大 4x
tiles, rows = [], []
print("=" * 78)
print("① 玩家标记放大普查（裁 ±%dpx，放大 %dx）" % (R, Z))
for tag, nm, (cx, cy) in SAMPLES:
    p = os.path.join(DIR, nm)
    if not os.path.exists(p):
        print("  MISSING", nm)
        continue
    img = load(p)
    x, y = int(round(cx)), int(round(cy))
    x1, y1 = max(0, x - R), max(0, y - R)
    t = img[y1:y1 + 2 * R, x1:x1 + 2 * R].copy()
    if t.size == 0:
        continue
    hsv = cv2.cvtColor(t, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0].astype(int), hsv[..., 1].astype(int), hsv[..., 2].astype(int)
    r = hud.MAP_PLAYER_BAND
    gm = ((H >= r["hue"][0]) & (H <= r["hue"][1]) &
          (S >= r["sat_min"]) & (V >= r["val_min"]))
    # 灰区（候选视野锥）：S 低 + V 中
    gray = ((S <= 60) & (V >= 60) & (V <= 150))
    print("  %-3s 裁(box %d..%d, %d..%d)  金黄 %4d px  灰(S<=60,60<=V<=150) %5d px  V中位 %d"
          % (tag, x1, x1 + 2 * R, y1, y1 + 2 * R, gm.sum(), gray.sum(), int(np.median(V))))
    vis = t.copy()
    cv2.drawMarker(vis, (x - x1, y - y1), (0, 0, 255), cv2.MARKER_CROSS, 15, 1)
    big = cv2.resize(vis, (2 * R * Z, 2 * R * Z), interpolation=cv2.INTER_NEAREST)
    cv2.putText(big, tag, (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    tiles.append(big)

COLS = 4
while len(tiles) % COLS:
    tiles.append(np.zeros_like(tiles[0]))
rows = [np.hstack(tiles[i:i + COLS]) for i in range(0, len(tiles), COLS)]
sheet = np.vstack(rows)
imwrite_u(os.path.join(OUT, "marker_zoom.png"), sheet)
print("  saved marker_zoom.png  %dx%d" % (sheet.shape[1], sheet.shape[0]))

# ============ ② 新闭环 × 真机帧 ============
LOOP = json.load(open(os.path.join(OUT, "v2_loop.json"), encoding="utf-8"))
PTS = [(float(a), float(b)) for a, b in LOOP["waypoints"]]
print()
print("=" * 78)
print("② v2_loop 航点 n=%d step=%s  覆盖 %.1f%%  长度 %.0fpx  首尾缝 %.0fpx"
      % (len(PTS), LOOP["step_px"], LOOP["coverage"], LOOP["curve_len_px"],
         np.hypot(LOOP["start"][0] - LOOP["end"][0], LOOP["start"][1] - LOOP["end"][1])))

for tag, nm, _ in SAMPLES[:2]:
    img = load(os.path.join(DIR, nm))
    hsvfull = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    d = hud.MapReader().read(img)
    print("  [%s] 闸=%.3f  生产 chests(1.0)=%d  多尺度0.40 ="
          % (tag, d["score"], len(d["chests"])), end=" ")
    tpl = vision.TemplateBank(os.path.join(ROOT, "templates")).load(hud.MAP_BIGCHEST["tpl"])
    res = vision.TemplateBank.score_map(vision.roi(img, hud.MAP_PANEL),
                                        cv2.resize(tpl, None, fx=0.40, fy=0.40,
                                                   interpolation=cv2.INTER_AREA))
    print("%d 个 @thr0.70" % int((res >= 0.70).sum()))

    vis = img.copy()
    for a, b in zip(PTS, PTS[1:]):
        cv2.line(vis, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (255, 0, 255), 2)
    for i, p in enumerate(PTS):
        cv2.circle(vis, (int(p[0]), int(p[1])), 3, (0, 255, 255), -1)
    cv2.circle(vis, (int(PTS[0][0]), int(PTS[0][1])), 9, (255, 0, 0), 2)
    # 落点亮度
    dark = 0
    for i, (x, y) in enumerate(PTS):
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < img.shape[1] and 0 <= yi < img.shape[0]:
            if hsvfull[yi, xi, 2] < 45:
                cv2.circle(vis, (xi, yi), 5, (0, 0, 255), 2)
                dark += 1
    print("     航点落在 V<45（深色/墙）的个数 = %d / %d" % (dark, len(PTS)))
    imwrite_u(os.path.join(OUT, "loop_%s_wp.png" % tag), vis[280:860, 780:1480])
    print("     saved loop_%s_wp.png" % tag)

print("\ndone")
