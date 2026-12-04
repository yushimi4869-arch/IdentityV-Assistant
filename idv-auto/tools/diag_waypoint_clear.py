# -*- coding: utf-8 -*-
"""只读：验证「对齐开口」中转点是否站得住 —— 在 base 坐标系里跨帧聚合墙线。

━━ 要回答的问题（2026-10-01，**不许猜**）━━
首入楼走位段卡死在 base(948,565)：内墙 base x=966~971、开口 y=(458,559)、
中心≈509，玩家正卡在**开口下沿外侧约 6px 的墙角**上（上一班跨 40+ 帧量出）。
拟在墙西侧加一个中转点，使路径变成「先纵向对齐 y=508 → 再向东穿开口」。
本脚本负责证明该中转点**在真机上确实站得住**：
  ① 墙西侧走廊 base x∈[860,966]、y∈[440,590] 有没有墙？
  ② 卡点(948,565) → 中转点的**纵向**路径通不通？
  ③ 沿开口轴线 y=508 横扫 860→1100 —— 是否全程无墙（= 航点 y 值的独立验证）？
  ④ **对照**：沿 y=565（卡死那一行）横扫，应当**能扫到内墙**；扫不到说明阈值失效。

━━ ★★ 本版为什么重写（第一版两个错，记在这里别再犯）★★ ━━
  ① **把帧目录无脑全叠加 ⇒ 室内地图污染室外地图**。
     `entry_success/02_inside_building.png` 等是**进楼后**的室内图，
     叠上来之后 y=508 那一行"到处是墙"，结论完全反了。
     ⇒ 修法 = **室外帧过滤**（见 `is_outdoor`）：只在能复现"内墙上下两段同时存在"
       的帧上统计。这条判据来自结构本身，不是猜。
  ② **用 `np.maximum` 叠加 ⇒ 任何单帧噪声永久留下**。
     ⇒ 改成**计数聚合**：每个 base 像素记"多少帧命中"，墙≈帧数、开阔≈0，
       天然抗噪，还能顺带给出**跨帧一致性**这个置信度。

⚠️ base 坐标定义：`offset = 锚点屏坐标 − 锚点 base_xy`，`base = 屏坐标 − offset`。
   每帧自己算 offset，所以不同帧的 base 可直接叠加（视窗平移已被扣掉）。
⚠️ 墙/玩家/底色的分离靠**采样出的阈值**（墙 val=126/sat=44，玩家 sat=166，
   底色 val=81/sat=62）—— 别改成拍脑袋值。
"""
import glob
import os
import sys
from collections import Counter

sys.path.insert(0, r"D:\IDV-auto")

import cv2
import numpy as np

import config
from core.hud import MapReader
from core.map_landmark import MapLandmarkReader

WALL_VAL = 100
WALL_SAT = 55
PAD = 24               # 挖掉玩家（黄盘+视野扇形），否则它自己会被当成"墙"
# 连续多长才算"墙"：实墙实测连续 266/341px；喷泉虚线圆环碎片仅几 px。
# 取 60 —— 远高于碎片、远低于实墙，两侧都有充足余量（别贴着任一侧取）。
MIN_WALL_PX = 60

X0, Wc = 700, 1000     # base x ∈ [700, 1700)
Y0, Hc = 100, 950      # base y ∈ [100, 1050)

DIRS = ("_f1_frames", "_f3_frames", "_f4_frames", "_f5_frames", "_f6_frames",
        "_f7_frames", "_f8_frames", "_v2_frames", "_live_frames",
        "entry_success", "runprobe")

# 已知内墙（上一班跨帧量出）
WALL_X1, WALL_X2 = 966.0, 971.0
GAP_Y1, GAP_Y2 = 458.0, 559.0
GAP_MID = 508.5

# 室外过滤：内墙的上段与下段必须**同时**出现在预期位置
UP_PROBE = (400.0, 958.0, 980.0)      # (base_y, x_lo, x_hi)
DN_PROBE = (620.0, 958.0, 980.0)


def imreadp(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def wall_mask(img, box):
    """墙 = 灰白 **且** 落在「长直线」上。

    ━━ ★★ 为什么必须加「长直线」这一层（本班第二次踩到的坑）★★ ━━
      只用「灰白亮」提取时，**喷泉的同心圆环是虚线**，单帧里只有几 px 的碎点，
      看着明显不是墙；可**计数聚合把 99 帧的碎点叠成了"实线"**
      ⇒ 报出 "base x=1140 y=496~520 有实墙 95/99" 的**假阳性**，
        而第 7 局真机明明 34 步零卡死直穿过去。
      ⇒ 修法 = 形态学**长核开运算**：连续长度 < `MIN_WALL_PX` 的碎片全被腐蚀掉。
        实墙（内墙实测连续 266/341px）原样保留，虚线圆环消失。
      ⚠️ 这一步是**在屏坐标上做**的（长度即真实像素长度），不是 base 画布上。
    """
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = ((g >= WALL_VAL) & (hsv[:, :, 1] <= WALL_SAT)).astype(np.uint8)
    if box is not None:
        # ⚠️ `MapReader.player["box"]` 是 **(x1,y1,x2,y2)**，不是 (x,y,w,h)
        #   （构造见 `core/hud.py:597/631`；实测 box=(1013,520,1040,548)
        #    而 center=(1026,534) ⇒ 端点式）。当 (x,y,w,h) 用会把右半张图挖空。
        x1, y1, x2, y2 = box
        m[max(0, y1 - PAD):y2 + PAD, max(0, x1 - PAD):x2 + PAD] = 0
    kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, MIN_WALL_PX))   # 竖墙
    kh = cv2.getStructuringElement(cv2.MORPH_RECT, (MIN_WALL_PX, 1))   # 横墙
    return np.maximum(cv2.morphologyEx(m, cv2.MORPH_OPEN, kv),
                      cv2.morphologyEx(m, cv2.MORPH_OPEN, kh))


def to_base(mask, dx, dy):
    canvas = np.zeros((Hc, Wc), np.uint8)
    Hs, Ws = mask.shape
    ix, iy = int(round(dx)), int(round(dy))
    sy0, sy1 = max(0, Y0 + iy), min(Hs, Y0 + Hc + iy)
    sx0, sx1 = max(0, X0 + ix), min(Ws, X0 + Wc + ix)
    if sy1 <= sy0 or sx1 <= sx0:
        return canvas
    cy0, cx0 = sy0 - (Y0 + iy), sx0 - (X0 + ix)
    canvas[cy0:cy0 + (sy1 - sy0), cx0:cx0 + (sx1 - sx0)] = mask[sy0:sy1, sx0:sx1]
    return canvas


def probe(canvas, y, xlo, xhi):
    """base 画布里 (y,xlo~xhi) 是否有墙像素。"""
    r = int(y - Y0)
    if r < 0 or r >= Hc:
        return False
    c1, c2 = max(0, int(xlo - X0)), min(Wc, int(xhi - X0))
    return bool(canvas[r, c1:c2].any())


def row_segs(canvas, y, x1, x2, min_px=3):
    r = int(y - Y0)
    if r < 0 or r >= Hc:
        return []
    b = max(0, int(x1 - X0))
    row = canvas[r, b:min(Wc, int(x2 - X0))]
    base = b + X0
    out, s = [], None
    for i in range(len(row) + 1):
        v = row[i] if i < len(row) else 0
        if v and s is None:
            s = i
        elif not v and s is not None:
            if i - s >= min_px:
                out.append((s + base, i + base))
            s = None
    return out


def frac_at(count, cx, cy, rad=6):
    """候选点 base(cx,cy) 半径 rad 内，"墙命中帧数"的最大值与均值。"""
    r1, r2 = max(0, int(cy - rad - Y0)), min(Hc, int(cy + rad - Y0))
    c1, c2 = max(0, int(cx - rad - X0)), min(Wc, int(cx + rad - X0))
    if r2 <= r1 or c2 <= c1:
        return 0, 0.0
    sub = count[r1:r2, c1:c2]
    return int(sub.max()), float(sub.mean())


def main(dirs):
    files = []
    for d in dirs:
        files += sorted(glob.glob(os.path.join(r"D:\IDV-auto\logs",
                                                d, "*.png")))
    mr, lm = MapReader(), MapLandmarkReader(config.ENTRY_NODE)
    count = np.zeros((Hc, Wc), np.int32)
    n_read, n_outdoor = 0, 0
    for f in files:
        img = imreadp(f)
        data = mr.read(img)
        if not data.get("found"):
            continue
        l = lm.read(img, data)
        if not l.get("found"):
            continue
        n_read += 1
        dx, dy = l["offset"]
        m = wall_mask(img, (data.get("player") or {}).get("box"))
        cv = to_base(m, dx, dy)
        # ★ 室外过滤：内墙上下两段必须同时出现（室内图/其它图不满足）
        if not (probe(cv, *UP_PROBE) and probe(cv, *DN_PROBE)):
            continue
        n_outdoor += 1
        count += cv

    print("扫描 %d 个 PNG → 读通 %d 帧 → **室外图 %d 帧**（其余为室内图/非开图）\n"
          % (len(files), n_read, n_outdoor))
    if n_outdoor == 0:
        print("!! 没有一帧通过室外过滤 —— 判据有问题，先别下任何结论")
        return 2
    N = n_outdoor
    print("已知结构：内墙 base x=%.0f~%.0f，开口 y=%.0f~%.0f（中心≈%.0f）\n"
          % (WALL_X1, WALL_X2, GAP_Y1, GAP_Y2, GAP_MID))

    def zh(x):
        return "（无墙）" if not x else " ".join("x %.0f~%.0f" % s for s in x)

    print("== 自检：内墙应被**每一帧**命中（命中帧数/%d）==" % N)
    for y in (400, 620):
        c = count[int(y - Y0), int(958 - X0):int(980 - X0)].max()
        print("    base y=%d → 命中 %d/%d %s" % (y, c, N, "✔" if c >= N * 0.9 else "✘ 判据失效"))

    def band(yc, half=6):
        """某行 ±half 带内，每列的命中帧数取最大 → 该带的墙段。"""
        r1, r2 = max(0, int(yc - half - Y0)), min(Hc, int(yc + half - Y0))
        col = count[r1:r2, :].max(axis=0)
        m = (col >= max(2, N * 0.5)).astype(np.uint8)
        segs, s = [], None
        for i in range(len(m) + 1):
            v = m[i] if i < len(m) else 0
            if v and s is None:
                s = i
            elif not v and s is not None:
                if i - s >= 3:
                    segs.append((s + X0, i + X0))
                s = None
        return segs

    print("\n== ③ 沿开口轴线 y=508（±6px 带）横扫 860→1100：**应有明显缺口** ==")
    b3 = [s for s in band(508) if s[1] > 860 and s[0] < 1100]
    print("   ", zh(b3))

    print("\n== ④ 对照：沿 y=565（卡死那一行，±6px）横扫 860→1100：**应命中内墙** ==")
    b4 = [s for s in band(565) if s[1] > 860 and s[0] < 1100]
    print("   ", zh(b4))

    print("\n== ① 墙西侧走廊 x∈[860,966]、y∈[440,590]：有墙吗 ==")
    sub = count[int(440 - Y0):int(590 - Y0), int(860 - X0):int(966 - X0)]
    print("    命中帧数 max=%d mean=%.2f（帧数 %d）" % (sub.max(), sub.mean(), N))
    hot = np.argwhere(sub >= max(2, N * 0.5))
    if len(hot) == 0:
        print("    → 该走廊**全程开阔** ✔")
    else:
        ys = sorted(set(int(h[0] + 440) for h in hot))
        xs = sorted(set(int(h[1] + 860) for h in hot))
        print("    → 有墙：y %d~%d，x %d~%d" % (min(ys), max(ys), min(xs), max(xs)))

    print("\n== ② 卡点(948,565) → 开口 的纵向路径 x∈[930,966]、y∈[500,585] ==")
    sub2 = count[int(500 - Y0):int(585 - Y0), int(930 - X0):int(966 - X0)]
    hot2 = np.argwhere(sub2 >= max(2, N * 0.5))
    print("    命中 max=%d mean=%.2f" % (sub2.max(), sub2.mean()))
    if len(hot2) == 0:
        print("    → 纵向路径**畅通** ✔")
    else:
        ys = sorted(set(int(h[0] + 500) for h in hot2))
        xs = sorted(set(int(h[1] + 930) for h in hot2))
        print("    → 有墙：y %d~%d，x %d~%d" % (min(ys), max(ys), min(xs), max(xs)))

    print("\n== ⑥ 新航点序列的路径包络（每段矩形内「命中帧数」必须接近 0）==")
    #   矩形取该段两端点 ± 余量；「有墙」= 命中帧数 ≥ 半数（常年存在，非单帧噪声）。
    boxes = [
        ("起点→中转(x900)", 635, 495, 905, 535),
        ("中转→点0(x1050)", 895, 495, 1055, 520),
        ("点0→点1 (x1270)", 1055, 495, 1270, 520),
        ("点1→门外(x1395)", 1270, 495, 1400, 520),
        ("★ 旧路径斜穿包络", 640, 495, 1055, 585),
    ]
    for name, x1, y1, x2, y2 in boxes:
        sub = count[max(0, int(y1 - Y0)):int(y2 - Y0),
                    max(0, int(x1 - X0)):int(x2 - X0)]
        if sub.size == 0:
            print("    %-18s 超出画布，跳过" % name)
            continue
        hot = np.argwhere(sub >= max(2, N * 0.5))
        if len(hot) == 0:
            print("    %-18s x %4d~%4d y %3d~%3d  → **全程无墙 ✔**"
                  % (name, x1, x2, y1, y2))
        else:
            ys = sorted(set(int(h[0] + y1) for h in hot))
            xs = sorted(set(int(h[1] + x1) for h in hot))
            print("    %-18s x %4d~%4d y %3d~%3d  → 有墙 %d 处：x %d~%d y %d~%d"
                  % (name, x1, x2, y1, y2, len(hot), min(xs), max(xs),
                     min(ys), max(ys)))

    print("\n== ⑤ 候选中转点探针（6px 邻域内「命中帧数」越低越安全）==")
    for cx, cy in ((900, 508), (920, 508), (940, 508), (948, 508), (955, 508),
                   (940, 520), (940, 540), (940, 555)):
        mx, mean = frac_at(count, cx, cy)
        tag = "开阔 ✔" if mx <= max(1, N * 0.1) else (
            "偶发（%d/%d）" % (mx, N) if mx < N * 0.5 else "**常年是墙 ✘**")
        print("    base(%3d,%3d)  max=%2d/%d mean=%5.2f  %s" % (cx, cy, mx, N, mean, tag))
    return 0


if __name__ == "__main__":
    ds = sys.argv[1:] or list(DIRS)
    sys.exit(main(ds))
