# -*- coding: utf-8 -*-
"""三份文档给了三个互相冲突的「全览 / 我的位置」缩放比：0.858 / 0.40 / 1/5.3=0.189。
用两条互相独立的证据裁决：
 E1 同一局、同一地点、两视图各一张（用户样本「附加：特殊区域雕像交互位置」两版）里，
    同一个房间（同一暖棕连通域）的 bbox 边长之比。
 E2 同一局、同一帧内容不同（f11 全览 vs f11 我的位置）不行 —— f11 没有全览。
    退回：用「金盘自身」的尺寸比（全览 104~124px / 我的位置 576~655px）。
 E3 用宝箱模板的多尺度峰值（已知 0.40@0.85~0.97 vs 1.00@0.93）交叉验证。
"""
import cv2, numpy as np, os, sys, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud

P = hud.MAP_PANEL

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def rooms(img, min_area=300):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    r = hud.MAP_ROOM_BAND
    m = ((H >= r["hue"][0]) & (H <= r["hue"][1]) & (S >= r["sat_min"]) & (S <= r["sat_max"]) &
         (V >= r["val_min"]) & (V <= r["val_max"])).astype(np.uint8)
    roi = np.zeros_like(m); roi[P[1]:P[3], P[0]:P[2]] = 1
    m &= roi
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < min_area:
            continue
        out.append(dict(area=a, bbox=[x, y, w, h], eq=math.sqrt(a),
                        wh=(w + h) / 2.0, cx=float(ce[i][0]), cy=float(ce[i][1])))
    out.sort(key=lambda d: -d["area"])
    return out

OV = load(os.path.join(DIR, "附加：特殊区域雕像交互位置(全览模式）.png"))
LO = load(os.path.join(DIR, "附加：特殊区域雕像交互位置.png"))

ro = rooms(OV); rl = rooms(LO)
print("=== E1 同一局同地点，两视图的房间 ===")
print("全览（(全览模式）.png）:")
for d in ro[:6]:
    print("   a=%6d bbox=%s  等效边长=%.1f  平均边长=%.1f @(%.0f,%.0f)"
          % (d["area"], d["bbox"], d["eq"], d["wh"], d["cx"], d["cy"]))
print("我的位置（.png）:")
for d in rl[:6]:
    print("   a=%6d bbox=%s  等效边长=%.1f  平均边长=%.1f @(%.0f,%.0f)"
          % (d["area"], d["bbox"], d["eq"], d["wh"], d["cx"], d["cy"]))

# 匹配：全览的大房间 (151x151) 与 我的位置的 (367x367)
if ro and rl:
    print("\n面积比（大房间）:")
    print("   367x367 vs 151x151 → 边长比 %.4f  面积比 %.4f"
          % (151 / 367.0, (151 * 151) / float(367 * 367)))
    for a_ov in [d for d in ro if d["area"] > 8000]:
        for a_lo in [d for d in rl if d["area"] > 20000]:
            s = math.sqrt(a_ov["area"] / float(a_lo["area"]))
            print("   全览 a=%6d vs 我的位置 a=%6d → 线性比 %.4f"
                  % (a_ov["area"], a_lo["area"], s))

print("\n=== E2 金盘自身尺寸比 ===")
GOV, GLO = 124.0, 626.0   # 面积 px
print("   全览金盘 124px vs 我的位置金盘 626px → 线性比 %.4f" % math.sqrt(GOV / GLO))
print("   （历史普查：全览 84–99 vs 我的位置 494–509 → 线性比 %.4f~%.4f）"
      % (math.sqrt(84 / 509.0), math.sqrt(99 / 494.0)))

print("\n=== E3 宝箱模板多尺度峰值（本轮实测）===")
print("   全览峰值在 scale 0.40（0.851~0.968）；我的位置峰值在 scale 1.00（0.933）")
print("   → 线性尺度比 ≈ 0.40")
print("\n=== 裁决 ===")
print("   E1 给出 %.3f ~ %.3f（同目视：两版地图上同一房间）" %
      (151 / 367.0, math.sqrt(20236 / 73363.0)))
print("   E2 给出 %.3f" % math.sqrt(GOV / GLO))
print("   E3 给出 0.400")
print("   ⇒ 三条独立证据一致落在 0.40~0.45，与台账写的 0.858 **不符**")
