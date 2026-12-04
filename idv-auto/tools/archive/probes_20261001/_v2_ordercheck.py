# -*- coding: utf-8 -*-
"""复核 v2_waypoints 的顺序是否真的正确。
上一轮用「反转角>120° 占比 17%」判它有往复 —— 但那可能是**亚像素锯齿**（骨架在
粗线上左右摆 1px，方向就翻转 ~180°）。
判据升级：只在**位移 >= 6px** 的段之间算转折角（滤掉锯齿）。
另加：单调性检查 —— 沿路线累计「绕地图质心的方位角」，一圈应单调增/减约 360°。
"""
import cv2, numpy as np, os, sys, json, math

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "route_guide")
GOLD = (1072, 772)
P = json.load(open(os.path.join(OUT, "v2_waypoints.json"), encoding="utf-8"))
pts = [(float(a), float(b)) for a, b in P["waypoints"]]
n = len(pts)
print("v2_waypoints n=%d  step_px=%s" % (n, P.get("step_px")))

# ---- 判据1：滤锯齿后的转折角 ----
for minseg in [0, 3, 6, 10, 15, 20]:
    idx = [0]
    for i in range(1, n):
        d = math.hypot(pts[i][0] - pts[idx[-1]][0], pts[i][1] - pts[idx[-1]][1])
        if d >= minseg:
            idx.append(i)
    if idx[-1] != n - 1:
        idx.append(n - 1)
    turns = []
    for k in range(1, len(idx) - 1):
        a, b, c = pts[idx[k - 1]], pts[idx[k]], pts[idx[k + 1]]
        v1 = math.atan2(b[1] - a[1], b[0] - a[0])
        v2 = math.atan2(c[1] - b[1], c[0] - b[0])
        turns.append(abs((math.degrees(v2 - v1) + 540) % 360 - 180))
    turns = np.array(turns) if turns else np.array([0.0])
    big = (turns > 120).sum()
    print("  minseg=%2d → 段数%4d  转折 med=%5.1f  p90=%5.1f  >120°: %d (%.0f%%)"
          % (minseg, len(idx) - 1, np.median(turns), np.percentile(turns, 90),
             big, 100.0 * big / max(1, len(turns))))

# ---- 判据2：绕质心方位角单调性 ----
cx = np.mean([p[0] for p in pts]); cy = np.mean([p[1] for p in pts])
print("\n质心 = (%.0f, %.0f)" % (cx, cy))
seq = [math.degrees(math.atan2(p[1] - cy, p[0] - cx)) for p in pts]
tot = 0.0
mono_bad = 0
for i in range(1, n):
    d = (seq[i] - seq[i - 1] + 540) % 360 - 180
    tot += d
    if abs(d) > 90:
        mono_bad += 1
print("  绕质心累计转角 = %.1f°（%s）" % (tot, "单调绕一圈 ✔" if abs(abs(tot) - 360) < 120 else "不单调 ✘"))
print("  单步 |转角|>90° 的次数 = %d / %d" % (mono_bad, n - 1))

# ---- 判据3：与「真金盘→依次」的方位角序列是否连续 ----
angs = [math.degrees(math.atan2(p[1] - GOLD[1], p[0] - GOLD[0])) for p in pts]
jumps = 0
for i in range(1, n):
    d = abs((angs[i] - angs[i - 1] + 540) % 360 - 180)
    if d > 90:
        jumps += 1
print("\n  相对金盘方位角单步跳变>90° 次数 = %d / %d" % (jumps, n - 1))

# ---- 判据4：把 30px 步长的点画在图上（大圆点），人眼核顺序 ----
SRC = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本\路线指引V2.png"
img = cv2.imdecode(np.fromfile(SRC, dtype=np.uint8), cv2.IMREAD_COLOR)
vis = img.copy()
for i in range(n - 1):
    t = i / float(n - 1)
    col = (int(255 * t), 40, int(255 * (1 - t)))
    cv2.line(vis, (int(pts[i][0]), int(pts[i][1])), (int(pts[i + 1][0]), int(pts[i + 1][1])), col, 4)
for i in range(0, n, 6):
    p = (int(pts[i][0]), int(pts[i][1]))
    cv2.circle(vis, p, 6, (0, 0, 0), -1)
    cv2.circle(vis, p, 5, (0, 255, 255), -1)
    cv2.putText(vis, str(i), (p[0] + 7, p[1] - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (0, 0, 0), 3)
    cv2.putText(vis, str(i), (p[0] + 7, p[1] - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (255, 255, 255), 1)
cv2.circle(vis, (int(pts[0][0]), int(pts[0][1])), 13, (0, 255, 0), 3)
cv2.drawMarker(vis, GOLD, (0, 0, 255), cv2.MARKER_CROSS, 41, 3)
cv2.imwrite(os.path.join(OUT, "v2_order_check.png"), vis[300:840, 800:1440])
print("\nsaved v2_order_check.png")
