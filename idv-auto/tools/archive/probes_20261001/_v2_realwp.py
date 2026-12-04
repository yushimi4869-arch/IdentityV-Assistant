# -*- coding: utf-8 -*-
"""真机全览帧 × 路线点：把 153 个 waypoint 画到**真机帧**上，看它们落在哪。

为什么必须用真机帧：此前所有路线几何都是在**主人手绘的标注图**上量的。
标注图上有主人的黄色/绿色笔画，可能覆盖或偏离真实地图纹理。现在手里有
两张**无标注的真机全览帧**（N1/N2）⇒ 可以做第一次"真机落地"核对。

本工具回答三个问题：
  Q1 真机全览帧上，153 个 waypoint 有没有落在**地图内容之外**（=深色背景）？
  Q2 落在"亮区"的点，颜色属于哪一类（暖棕房间 / 灰蓝走廊 / 其他）？
  Q3 两尺度宝箱模板在真机全览帧上检出什么？

⚠️ 只读。输出 PNG 供人眼核对（先出图，再上数字）。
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
import config                                     # noqa: E402
from core import hud, vision                      # noqa: E402

WP = json.load(open(os.path.join(OUT, "v2_waypoints.json"), encoding="utf-8"))
PTS = [(float(x), float(y)) for x, y in WP["waypoints"]]
print("waypoints n=%d  start_map=%s" % (len(PTS), WP.get("start_map")))

FRAMES = [("N1", "MuMu-20261001-191358-359.png"),
          ("N2", "MuMu-20261001-191811-731.png")]

READER = hud.MapReader()
BANK = vision.TemplateBank(os.path.join(ROOT, "templates"))


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def classify(hsv_px):
    """单像素归类。判据取 hud 里已登记的色段（暖棕房间 / 冷蓝灰）。"""
    h, s, v = int(hsv_px[0]), int(hsv_px[1]), int(hsv_px[2])
    b = hud.MAP_ROOM_BAND
    if (b["hue"][0] <= h <= b["hue"][1] and b["sat_min"] <= s <= b["sat_max"]
            and b["val_min"] <= v <= b["val_max"]):
        return "暖棕房间"
    if 100 <= h <= 120 and s < 60:
        return "冷蓝灰走廊"
    if v < 45:
        return "深色背景"
    return "其他"


for tag, nm in FRAMES:
    img = load(os.path.join(DIR, nm))
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    print("=" * 76)
    print("### %s  %s" % (tag, nm))
    d = READER.read(img)
    print("  闸 = %.3f  found=%s" % (d["score"], d["found"]))
    print("  player = %s" % (d["player"],))
    print("  chests(生产判据, 单尺度1.0) = %d 个" % len(d["chests"]))
    for c in d["chests"]:
        print("     %s score=%.3f" % (c["center"], c["score"]))
    print("  rooms = %d 个" % len(d["rooms"]))
    for r in d["rooms"][:6]:
        print("     %s area=%d" % (r["box"], r["area"]))

    # ---- 多点位宝箱尺度扫描（真机全览帧） ----
    tpl = BANK.load(hud.MAP_BIGCHEST["tpl"])
    panel = vision.roi(img, hud.MAP_PANEL)
    print("  --- 全览帧 chest 模板多尺度 ---")
    best_by_scale = []
    for sc in (0.30, 0.35, 0.40, 0.45, 0.50, 0.60, 0.80, 1.00):
        t = cv2.resize(tpl, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        if min(t.shape[:2]) < 5:
            continue
        res = vision.TemplateBank.score_map(panel, t)
        if res is None:
            continue
        mx = float(res.max())
        best_by_scale.append((sc, mx))
        print("     scale=%.2f  max=%.3f  #>=0.70=%d" % (sc, mx, int((res >= 0.70).sum())))

    # ---- waypoint 落点归类 ----
    tally = {}
    bad = []
    for i, (x, y) in enumerate(PTS):
        xi, yi = int(round(x)), int(round(y))
        if not (0 <= xi < img.shape[1] and 0 <= yi < img.shape[0]):
            bad.append((i, x, y, "帧外")); continue
        k = classify(hsv[yi, xi])
        tally[k] = tally.get(k, 0) + 1
        if k == "深色背景":
            bad.append((i, x, y, k))
    print("  --- 153 个 waypoint 落点归类 ---")
    for k, v in sorted(tally.items(), key=lambda t: -t[1]):
        print("     %-8s %3d  (%.1f%%)" % (k, v, 100.0 * v / len(PTS)))
    print("     落在深色背景/帧外的点数 = %d" % len(bad))
    for b in bad[:20]:
        print("        #%d (%.0f,%.0f) %s" % b)

    # ---- 出图 ----
    vis = img.copy()
    for i, (x, y) in enumerate(PTS):
        cv2.circle(vis, (int(round(x)), int(round(y))), 4, (0, 255, 255), -1)
    for a, b in zip(PTS, PTS[1:]):
        cv2.line(vis, (int(round(a[0])), int(round(a[1]))),
                 (int(round(b[0])), int(round(b[1]))), (255, 0, 255), 1)
    cv2.circle(vis, (int(round(PTS[0][0])), int(round(PTS[0][1]))), 9, (0, 255, 0), 2)
    for c in d["chests"]:
        cv2.rectangle(vis, (c["center"][0] - 30, c["center"][1] - 20),
                      (c["center"][0] + 30, c["center"][1] + 20), (0, 0, 255), 2)
    crop = vis[200:880, 760:1460]
    cv2.imwrite(os.path.join(OUT, "real_%s_wp.png" % tag), crop)
    print("  saved real_%s_wp.png" % tag)
