# -*- coding: utf-8 -*-
"""一次性诊断：真机 205 地图帧的视图语义（内容平移 vs 玩家位移）。只读，不写生产代码。

判据（互斥）：
  · 相机跟随（myloc）：内容必须整体平移，且玩家标记**钉死**在屏幕同一处
  · 固定画布（fullview）：内容**不**整体平移，玩家标记**随角色走**
"""
import sys, os, glob, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cv2
import numpy as np
from core import hud

SRC = "logs/calib_20261002"
ORDER = sorted(glob.glob(os.path.join(SRC, "*.png")))
rows = [json.loads(l) for l in open(os.path.join(SRC, "timeline.jsonl"), encoding="utf-8") if l.strip()]
map_rows = [r for r in rows if r.get("is_map")]
# timeline 的 wall 形如 "14:31:41"，与文件名 143141_772.png 对应
by_wall = {}
for r in map_rows:
    by_wall.setdefault(r["wall"], []).append(r)

reader = hud.MapReader()


def rd(p):
    d = np.fromfile(p, dtype=np.uint8)
    return cv2.imdecode(d, cv2.IMREAD_COLOR)


def panel_gray(im):
    x1, y1, x2, y2 = hud.MAP_PANEL
    return cv2.cvtColor(im[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype(np.float32)


def shift(a, b):
    """b 相对 a 的整体平移（正=内容向右/下）。"""
    h = min(a.shape[0], b.shape[0])
    w = min(a.shape[1], b.shape[1])
    a, b = a[:h, :w], b[:h, :w]
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    try:
        (dx, dy), resp = cv2.phaseCorrelate(a, b, win)
        return dx, dy, resp
    except Exception as e:
        return None, None, 0.0


print("is_map 帧数 =", len(map_rows))
print("按 wall 分组的时刻数 =", len(by_wall))

# 取文件（按名字排序）对着 timeline 的 wall 找
samples = []
for p in ORDER:
    name = os.path.basename(p)
    hhmmss = name.split("_")[0]
    wall = "%s:%s:%s" % (hhmmss[0:2], hhmmss[2:4], hhmmss[4:6])
    if wall in by_wall:
        samples.append((p, wall))

print("能对上 timeline 的帧 =", len(samples))
if len(samples) < 2:
    print("!! 对不上，改为直接比较所有帧")
    samples = [(p, "?") for p in ORDER]

# 相邻帧两两算：内容平移 与 玩家位移
print()
print("%-26s %-9s %-9s %-8s %s" % ("帧对", "内容平移", "玩家位移", "resp", "判读"))
n_moved = n_same = 0
res = []
for i in range(0, len(samples) - 1):
    pa, wa = samples[i]
    pb, wb = samples[i + 1]
    ia, ib = rd(pa), rd(pb)
    if ia is None or ib is None:
        continue
    da = reader.read(ia) or {}
    db = reader.read(ib) or {}
    pl_a, pl_b = da.get("player"), db.get("player")
    if not pl_a or not pl_b:
        continue
    ga, gb = panel_gray(ia), panel_gray(ib)
    dx, dy, resp = shift(ga, gb)
    if dx is None:
        continue
    dpa = (pl_b["center"][0] - pl_a["center"][0], pl_b["center"][1] - pl_a["center"][1])
    cmag = (dx * dx + dy * dy) ** 0.5
    pmag = (dpa[0] ** 2 + dpa[1] ** 2) ** 0.5
    if cmag < 1.0 and pmag < 1.0:
        n_same += 1
        verdict = "两者都静止"
    elif cmag >= 2.0 and pmag < 2.0:
        n_moved += 1
        verdict = "★内容动+玩家钉死 ⇒ myloc"
    elif cmag < 2.0 and pmag >= 2.0:
        verdict = "玩家动+内容不动 ⇒ fullview"
    else:
        verdict = "混合"
    res.append((os.path.basename(pa), dx, dy, dpa, resp, cmag, pmag, verdict))

for r in res:
    if r[6] >= 2.0 or r[5] >= 2.0:
        print("%-26s (%+6.1f,%+6.1f) (%+4d,%+4d) %.3f %s"
              % (r[0], r[1], r[2], r[3][0], r[3][1], r[4], r[7]))

print()
from collections import Counter
print("判读汇总:", Counter(r[7] for r in res).most_common())
print("内容大幅动(>=2px) 的帧对数 =", sum(1 for r in res if r[5] >= 2.0))
print("玩家大幅动(>=2px) 的帧对数 =", sum(1 for r in res if r[6] >= 2.0))
print("玩家位移最大值 =", max((r[6] for r in res), default=0.0))
print("内容平移最大值 =", max((r[5] for r in res), default=0.0))
