"""指引线 HSV 标定器（L2 关键工具）。

用途：对已录下的某一帧，测出「指引线」这类发光结构在 HSV 空间里的真实分布，
      并给出可用的阈值 + 提取效果可视化。**不靠猜颜色，靠测。**

用法：
    python tools/probe_guide_line.py --tag run2 --i 147
    python tools/probe_guide_line.py --tag run2 --i 147 --roi 0.05 0.85
    python tools/probe_guide_line.py --tag run2 --i 147 --hue 88 108 --sat 90 --val 150
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402


def find_frame(out, idx):
    for line in open(os.path.join(out, "manifest.jsonl"), encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("i") == idx:
            return r["file"], r
    return None, None


def hue_histogram(hsv, sat_min, val_min, top=12, bin_w=2):
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    m = (s >= sat_min) & (v >= val_min)
    if not m.any():
        return []
    hues = h[m]
    hist = np.zeros(180, np.int64)
    np.add.at(hist, hues, 1)
    # 按 bin 宽度聚合
    agg = [(h0, int(hist[h0:h0 + bin_w].sum())) for h0 in range(0, 180, bin_w)]
    agg.sort(key=lambda t: -t[1])
    tot = int(m.sum())
    return [(h0, n, n / tot) for h0, n in agg[:top]]


def shape_stats(mask, min_area=120):
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        long_side, short_side = max(bw, bh), max(1, min(bw, bh))
        out.append({"area": int(a), "box": (x, y, bw, bh),
                    "elong": round(long_side / short_side, 2),
                    "fill": round(a / (bw * bh), 3),
                    "len": long_side})
    out.sort(key=lambda d: -d["area"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--i", type=int, required=True, help="帧号")
    ap.add_argument("--roi", nargs=2, type=float, default=[0.05, 0.85],
                    help="纵向 ROI 比例，默认避开顶栏与底部 HUD")
    ap.add_argument("--sat", type=int, default=0, help="若给定则直接测该阈值")
    ap.add_argument("--val", type=int, default=0)
    ap.add_argument("--hue", nargs=2, type=int, default=None)
    args = ap.parse_args()

    out = os.path.join(config.SHOT_DIR, args.tag)
    fn, rec = find_frame(out, args.i)
    if not fn:
        print(f"找不到帧 #{args.i}")
        return 1
    img = cv2.imdecode(np.fromfile(os.path.join(out, fn), dtype=np.uint8),
                       cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    y0, y1 = int(h * args.roi[0]), int(h * args.roi[1])
    print(f"帧 #{args.i} {rec['iso']}  {fn}  {w}x{h}  ROI y {y0}-{y1}")

    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)

    # 1) 先看"亮且饱和"像素的色相分布 —— 不预设颜色
    print("\n[色相分布] S>=110 且 V>=150 的像素（占比）：")
    for h0, n, frac in hue_histogram(hsv, 110, 150, top=10):
        print(f"  H {h0:3d}-{h0+1:3d}   {n:7d} px   {frac*100:5.2f}%")
    print("\n[色相分布] S>=60 且 V>=170（含较淡的线）：")
    for h0, n, frac in hue_histogram(hsv, 60, 170, top=10):
        print(f"  H {h0:3d}-{h0+1:3d}   {n:7d} px   {frac*100:5.2f}%")

    # 2) 用给定/推测阈值提取
    if args.hue:
        hlo, hhi = args.hue
    else:
        top = hue_histogram(hsv, 110, 150, top=1)
        hlo, hhi = (top[0][0], top[0][0] + 8) if top else (90, 105)
    sat = args.sat or 110
    val = args.val or 150
    print(f"\n[提取测试] H {hlo}-{hhi}, S>={sat}, V>={val}")

    m = cv2.inRange(hsv, np.array((hlo, sat, val), np.uint8),
                    np.array((hhi, 255, 255), np.uint8))
    roi_m = np.zeros_like(m)
    roi_m[y0:y1] = m[y0:y1]
    roi_m = cv2.morphologyEx(roi_m, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))

    st = shape_stats(roi_m)
    print(f"  连通域 {len(st)} 个，覆盖率 {roi_m.mean()/255*100:.2f}%")
    for d in st[:6]:
        print(f"    area={d['area']:<7} box={str(d['box']):<22} "
              f"elong={d['elong']:<6} fill={d['fill']:<6} len={d['len']}")

    # 3) 可视化
    vis = img.copy()
    vis[roi_m > 0] = (0, 0, 255)
    overlay = np.hstack([img, vis])
    p = os.path.join(out, f"probe_{args.i}.jpg")
    cv2.imencode(".jpg", overlay, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tofile(p)
    p2 = os.path.join(out, f"probe_{args.i}_mask.jpg")
    cv2.imencode(".png", roi_m)[1].tofile(p2)
    print(f"\n左右对比图: {os.path.abspath(p)}")
    print(f"掩码图    : {os.path.abspath(p2)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
