# -*- coding: utf-8 -*-
"""准备阶段「大门 / 传送门」**开启**判据的标定 / 复现工具。

背景（主人的原话，这是需求源头）：
    「准备房间的大门入口 —— 倒计时期间大门是关闭的，倒计时结束大门会变成
      一块**紫色的空间**，然后进去。」
    → 所以「倒计时是否结束」有一个**视觉等价物**：门那块区域从「关」变成「开」。
      能用颜色判据抓住它，就不必去读那串会跳秒、又贵又抖的倒计时数字。

它要怎么用（★ 改阈值 / 改 ROI / 怀疑判据之前，**先跑 --scan**，看空档还在不在）：
    1. --frame：单帧诊断 —— 这块区域到底有多少像素落进色带、最大连通域多大、长什么样。
    2. --scan ：全量扫描 —— 色带内像素数的分布 + 直方图 + 正负样本空档 + 邻域样本图。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_portal.py --frame pngshots/lobby/lobby_b.jpg pngshots/lobby/lobby_c.jpg
    $PY tools/probe_portal.py --scan                       # shots/* + pngshots/**
    $PY tools/probe_portal.py --scan "shots/run5/*.jpg"
    $PY tools/probe_portal.py --scan --pos lobby_c --neg lobby_b

⚠️ 现状（2026-09-27）：**只有 1 正 1 负两张样本**（lobby_c 门开 / lobby_b 门关）。
   按 `visual-threshold-calibration` 的规矩，**这么薄的空档可能是巧合**，不足以定阈值。
   这个工具先把「怎么测」固定下来，等主人这轮进游戏录到足够样本，再回填阈值与断言。

输出落在 logs/portalprobe/。
"""
import argparse
import glob
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "logs", "portalprobe")

# ---------- 判据参数（★ 标定对象）----------
# ROI：门所在的矩形。取自主人样例（lobby_b/lobby_c 均 1920x1080）。
#   上界 y=287 压在门框上沿之下、两侧墙面之内；下界 y=814 在大门地脚之上，
#   目的是**把墙、地砖、UI 排除在外**，只留门那一片。
ROI = (842, 287, 1524, 814)
# 色带：门开时那块「紫色空间」实测落在 H 110~112、S≈118、V 高。
#   收得很紧是**故意的** —— 为了把「智者技能」的蓝色指引线（H 80~135 但 S 只有 60~110）挡在门外。
HUE = (95, 120)
SAT_MIN = 120
VAL_MIN = 180
# 形态学开运算核：门开时是一整块，开运算只用来杀零散噪点，不影响整块面积。
OPEN_K = 5


def imread_u(p):
    """中文路径安全的读图（cv2.imread 在中文路径会静默返回 None）。"""
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite_u(p, img):
    ok, enc = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {p}")
    enc.tofile(p)


def rel(p):
    return os.path.relpath(p, ROOT).replace("\\", "/")


def measure(img, roi=ROI, band=(HUE, SAT_MIN, VAL_MIN), open_k=OPEN_K):
    """在 ROI 内量测色带像素数。返回 dict。

    先裁 ROI 再转 HSV —— 全图 cvtColor 是纯浪费（ROI 只占 1/4 面积）。
    """
    x1, y1, x2, y2 = roi
    h, w = img.shape[:2]
    cx2, cy2 = min(x2, w), min(y2, h)
    cx1, cy1 = min(x1, cx2), min(y1, cy2)
    sub = img[cy1:cy2, cx1:cx2]
    if sub.size == 0:
        return dict(n=0, n_open=0, biggest=0, box=None, mean_hsv=None, roi=roi,
                    fits=(w, h) == (x2 - x1 + cx1, y2 - y1 + cy1))
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    (hlo, hhi), smin, vmin = band
    m = cv2.inRange(hsv, np.array((hlo, smin, vmin), np.uint8),
                    np.array((hhi, 255, 255), np.uint8))
    n = int(m.sum() // 255)
    if open_k > 1:
        mo = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((open_k, open_k), np.uint8))
    else:
        mo = m
    n_open = int(mo.sum() // 255)
    # 最大连通域
    cnts, _ = cv2.findContours(mo, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    biggest, box = 0, None
    if cnts:
        c = max(cnts, key=cv2.contourArea)
        biggest = int(cv2.contourArea(c))
        bx, by, bw, bh = cv2.boundingRect(c)
        box = (bx + cx1, by + cy1, bw, bh)
    # 命中像素的平均 HSV（看色心偏移）
    mean_hsv = None
    if n > 0:
        px = hsv[m > 0]
        mean_hsv = (round(float(px[:, 0].mean()), 1),
                    round(float(px[:, 1].mean()), 1),
                    round(float(px[:, 2].mean()), 1))
    return dict(n=n, n_open=n_open, biggest=biggest, box=box, mean_hsv=mean_hsv,
                roi=roi, fits=(w == 1920 and h == 1080))


def frame_mode(paths):
    os.makedirs(OUT, exist_ok=True)
    print(f"ROI={ROI}  色带 H{HUE[0]}-{HUE[1]} S>={SAT_MIN} V>={VAL_MIN}  open_k={OPEN_K}")
    x1, y1, x2, y2 = ROI
    rows = []
    for p in paths:
        img = imread_u(p)
        if img is None:
            print(f"MISS {p}")
            continue
        r = measure(img)
        if not r["fits"]:
            print(f"  ⚠️ 分辨率不是 1920x1080：{img.shape[1]}x{img.shape[0]}")
        verdict = "开" if r["n_open"] > 0 else "关"
        print(f"{rel(p):46s} 像素={r['n']:7d} 开运算后={r['n_open']:7d} "
              f"最大连通域={r['biggest']:7d} 色心HSV={r['mean_hsv']} box={r['box']} → {verdict}")
        # 可视化：原 ROI（放大 2x） | 掩码（放大 2x）
        crop = img[y1:y2, x1:x2]
        m = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV),
                        np.array((HUE[0], SAT_MIN, VAL_MIN), np.uint8),
                        np.array((HUE[1], 255, 255), np.uint8))
        vis = crop.copy()
        vis[m > 0] = (0, 0, 255)
        pair = np.hstack([crop, vis])
        pair = cv2.resize(pair, None, fx=1.2, fy=1.2, interpolation=cv2.INTER_NEAREST)
        pair = cv2.copyMakeBorder(pair, 24, 4, 4, 4, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(pair, f"{os.path.basename(p)}  n={r['n_open']} {verdict}", (6, 17),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(pair)
    if rows:
        wid = max(r.shape[1] for r in rows)
        rows = [cv2.copyMakeBorder(r, 0, 3, 0, wid - r.shape[1],
                                   cv2.BORDER_CONSTANT, value=(40, 40, 40)) for r in rows]
        out = os.path.join(OUT, "frames.png")
        imwrite_u(out, np.vstack(rows))
        print("联系表 →", rel(out))


def scan_mode(pattern, pos_pat, neg_pat):
    os.makedirs(OUT, exist_ok=True)
    if pattern:
        files = sorted(glob.glob(os.path.join(ROOT, pattern)))
    else:
        files = sorted(glob.glob(os.path.join(ROOT, "shots", "*", "*.jpg")))
        files += sorted(glob.glob(os.path.join(ROOT, "pngshots", "**", "*.png"),
                                  recursive=True))
        files += sorted(glob.glob(os.path.join(ROOT, "pngshots", "**", "*.jpg"),
                                  recursive=True))
    files = [f for f in files if "_grid" not in os.path.basename(f)]
    files = sorted(set(files))
    res = []
    for p in files:
        img = imread_u(p)
        if img is None:
            continue
        r = measure(img)
        res.append((r["n_open"], r["biggest"], rel(p)))
    if not res:
        print("没有扫到任何帧")
        return
    ns = np.array([r[0] for r in res])
    print(f"ROI={ROI}  色带 H{HUE[0]}-{HUE[1]} S>={SAT_MIN} V>={VAL_MIN}  open_k={OPEN_K}")
    print(f"总帧数 {len(res)}  min={ns.min()}  max={ns.max()}  "
          f"中位={int(np.median(ns))}  mean={ns.mean():.1f}")
    # 直方图：0 单独一档，其余按对数分档（开/关差好几个数量级）
    edges = [0, 1, 10, 50, 100, 300, 1000, 3000, 10000, 30000, 100000, 10 ** 9]
    hist, _ = np.histogram(ns, bins=edges)
    print("\n[像素数分布]")
    for i in range(len(edges) - 1):
        lo = edges[i]
        hi = "+inf" if edges[i + 1] > 10 ** 8 else edges[i + 1]
        tag = "  <-- =0（完全没命中）" if edges[i] == 0 else ""
        print(f"  [{lo:>6},{hi:>6}) : {hist[i]:5d} {'#' * min(60, hist[i] // 8)}{tag}")

    # 正负样本空档：用路径子串标
    def pick(pat):
        if not pat:
            return None
        return [(n, t) for n, _, t in res if pat in t]

    pos = pick(pos_pat)
    neg = pick(neg_pat)
    if pos and neg:
        pos_min = min(n for n, _ in pos)
        neg_max = max(n for n, _ in neg)
        print(f"\n[空档]　正样本(--pos {pos_pat}) {len(pos)} 张：最低 {pos_min}")
        print(f"       负样本(--neg {neg_pat}) {len(neg)} 张：最高 {neg_max}")
        print(f"       空档 = {pos_min - neg_max}")
        thin = len(pos) < 5 or len(neg) < 20
        if thin:
            print("       ⚠️ 样本太薄 → 按 `visual-threshold-calibration`："
                  "**这可能是巧合，不足以定阈值**。"
                  f"（正 {len(pos)} / 负 {len(neg)}）")
        if pos_min - neg_max > 0:
            print("       ✅ 可分（但先看上面那句样本数的警告）")
        else:
            print("       ✘ 不可分：该色带在正负样本上有交叠，需要换判据或换 ROI")

    # 中间区间样本图：负样本里有命中的帧，最值得看（是不是误报）
    suspect = sorted([r for r in res if neg_max is not None and r[0] > 0],
                     reverse=True)[:24] if neg_max is not None else []
    suspect = sorted([r for r in res if r[0] > 0], reverse=True)[:24]
    x1, y1, x2, y2 = ROI
    rows = []
    for n, big, tag in suspect:
        img = imread_u(os.path.join(ROOT, tag))
        if img is None:
            continue
        crop = img[y1:y2, x1:x2]
        m = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV),
                        np.array((HUE[0], SAT_MIN, VAL_MIN), np.uint8),
                        np.array((HUE[1], 255, 255), np.uint8))
        vis = crop.copy()
        vis[m > 0] = (0, 0, 255)
        pair = np.hstack([crop, vis])
        pair = cv2.resize(pair, None, fx=0.55, fy=0.55, interpolation=cv2.INTER_NEAREST)
        pair = cv2.copyMakeBorder(pair, 20, 4, 4, 4, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(pair, f"n={n} big={big} {tag[-34:]}", (6, 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(pair)
    if rows:
        wid = max(r.shape[1] for r in rows)
        cols = 4
        rows = [cv2.copyMakeBorder(r, 0, 3, 0, wid - r.shape[1],
                                   cv2.BORDER_CONSTANT, value=(40, 40, 40)) for r in rows]
        # 4 列拼版，省得图太长
        sheet_rows = []
        for i in range(0, len(rows), cols):
            chunk = rows[i:i + cols]
            while len(chunk) < cols:
                chunk.append(np.full_like(rows[0], 40))
            sheet_rows.append(np.hstack(chunk))
        out = os.path.join(OUT, "hits.png")
        imwrite_u(out, np.vstack(sheet_rows))
        print("命中帧样本图 →", rel(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="准备阶段大门开启判据：标定 / 复现")
    ap.add_argument("--frame", nargs="+", help="单帧或多帧诊断")
    ap.add_argument("--scan", nargs="?", const="", default=None,
                    help="全量扫描（可跟 glob，如 'shots/run5/*.jpg'）")
    ap.add_argument("--pos", default="lobby_c", help="正样本路径子串（默认 lobby_c）")
    ap.add_argument("--neg", default="lobby_b", help="负样本路径子串（默认 lobby_b）")
    a = ap.parse_args()
    if a.scan is not None:
        scan_mode(a.scan, a.pos, a.neg)
    elif a.frame:
        frame_mode(a.frame)
    else:
        ap.print_help()
