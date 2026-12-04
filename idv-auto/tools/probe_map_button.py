# -*- coding: utf-8 -*-
"""「导航至出口」按钮存在性检测的**标定 / 复现**工具。

用途：
  1. 单帧诊断 —— 看清某张图上按钮在不在、分数多少、匹配框落在哪。
  2. 全量扫描 —— 重算分数分布直方图与中间区间样本图。
     换模板 / 改 ROI / 怀疑阈值时，**先跑一遍这个**，看空档还在不在，
     再决定动 core/hud.py::MAP_NAV_BUTTON。不要凭感觉调阈值。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_map_button.py --frame pngshots/evac2/s03_012939.png
    $PY tools/probe_map_button.py --scan                 # 全部 shots/ + pngshots/
    $PY tools/probe_map_button.py --scan "shots/run5/*.jpg"

输出落在 logs/btnprobe/。
"""
import argparse
import glob
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUT = os.path.join(ROOT, "logs", "btnprobe")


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


def frame_mode(paths):
    from core import hud
    os.makedirs(OUT, exist_ok=True)
    mr = hud.MapPanelReader()
    print(f"模板：{mr.cfg['tpl']}   ROI：{mr.cfg['roi']}   阈值：{mr.cfg['threshold']}")
    rows = []
    for p in paths:
        img = imread_u(p)
        if img is None:
            print(f"MISS {p}")
            continue
        r = mr.read(img)
        flag = "有按钮" if r["found"] else "无按钮"
        print(f"{rel(p):46s} {flag}  score={r['score']:.3f}  center={r['center']}")
        x1, y1, x2, y2 = mr.cfg["roi"]
        crop = cv2.resize(img[y1:y2, x1:x2], None, fx=2.5, fy=2.5,
                          interpolation=cv2.INTER_NEAREST)
        crop = cv2.copyMakeBorder(crop, 22, 4, 4, 4, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(crop, f"{r['score']:.3f} {'HIT' if r['found'] else 'miss'} "
                          f"{os.path.basename(p)}", (6, 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(crop)
    if rows:
        wid = max(r.shape[1] for r in rows)
        rows = [cv2.copyMakeBorder(r, 0, 0, 0, wid - r.shape[1],
                                   cv2.BORDER_CONSTANT, value=(40, 40, 40)) for r in rows]
        # 每行之间加间隔线，避免看串
        sheet = np.vstack([np.vstack([r, np.full((3, wid, 3), 90, np.uint8)]) for r in rows])
        out = os.path.join(OUT, "frames.png")
        imwrite_u(out, sheet)
        print("联系表 →", rel(out))


def scan_mode(pattern):
    from core import hud
    os.makedirs(OUT, exist_ok=True)
    mr = hud.MapPanelReader()
    if pattern:
        files = sorted(glob.glob(os.path.join(ROOT, pattern)))
    else:
        files = sorted(glob.glob(os.path.join(ROOT, "shots", "*", "*.jpg")))
        files += sorted(glob.glob(os.path.join(ROOT, "pngshots", "**", "*.png"),
                                  recursive=True))
    files = [f for f in files if "_grid" not in os.path.basename(f)]
    res = []
    for p in files:
        img = imread_u(p)
        if img is None:
            continue
        s, loc = mr.bank.best_score(img, mr.cfg["tpl"], roi=mr.cfg["roi"])
        res.append((float(s), rel(p), loc))
    if not res:
        print("没有扫到任何帧")
        return
    sc = np.array([r[0] for r in res])
    print(f"总帧数 {len(res)}  min={sc.min():.3f} max={sc.max():.3f} "
          f"阈值={mr.cfg['threshold']}")
    bins = [0, 0.3, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.8, 0.9, 1.01]
    hist, _ = np.histogram(sc, bins=bins)
    for i in range(len(bins) - 1):
        tag = "  <-- 阈值" if bins[i] < mr.cfg["threshold"] <= bins[i + 1] else ""
        print(f"  [{bins[i]:.2f},{bins[i+1]:.2f}) : {hist[i]:5d} "
              f"{'#' * min(60, hist[i] // 8)}{tag}")

    lo = float(sc[sc < mr.cfg["threshold"]].max()) if (sc < mr.cfg["threshold"]).any() else -1
    hi = float(sc[sc >= mr.cfg["threshold"]].min()) if (sc >= mr.cfg["threshold"]).any() else -1
    print(f"\n  负样本最高 {lo:.3f}  |  正样本最低 {hi:.3f}  |  空档 {hi - lo:.3f}"
          f"   {'✅ 安全' if hi - lo >= 0.2 else '⚠️ 太窄，别动阈值！'}")

    mid = sorted([r for r in res if lo - 0.15 <= r[0] < hi], reverse=True)[:30]
    x1, y1, x2, y2 = mr.cfg["roi"]
    rows = []
    for s, tag, loc in mid:
        img = imread_u(os.path.join(ROOT, tag))
        crop = cv2.resize(img[y1:y2, x1:x2], None, fx=2, fy=2,
                          interpolation=cv2.INTER_NEAREST)
        crop = cv2.copyMakeBorder(crop, 22, 4, 4, 4, cv2.BORDER_CONSTANT, value=(40, 40, 40))
        cv2.putText(crop, f"{s:.3f} {'HIT' if s >= mr.cfg['threshold'] else 'miss'} {tag[-30:]}",
                    (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1, cv2.LINE_AA)
        rows.append(crop)
    if rows:
        wid = max(r.shape[1] for r in rows)
        rows = [cv2.copyMakeBorder(r, 0, 0, 0, wid - r.shape[1],
                                   cv2.BORDER_CONSTANT, value=(40, 40, 40)) for r in rows]
        out = os.path.join(OUT, "gap_samples.png")
        imwrite_u(out, np.vstack(rows))
        print("空档邻域样本 →", rel(out))


if __name__ == "__main__":
    from core import hud  # noqa: F401  提前触发导入错误
    ap = argparse.ArgumentParser(description="导航按钮存在性：标定 / 复现")
    ap.add_argument("--frame", nargs="+", help="单帧或多帧诊断")
    ap.add_argument("--scan", nargs="?", const="", default=None,
                    help="全量扫描（可跟 glob，如 'shots/run5/*.jpg'）")
    a = ap.parse_args()
    if a.scan is not None:
        scan_mode(a.scan)
    elif a.frame:
        frame_mode(a.frame)
    else:
        ap.print_help()
