"""把无损样本帧做成「可标注的大图」—— 给主人逐张打标签 / 判框用（L2 配套工具）。

为什么单独做一个（2026-09-28 D033 之后）：
    `probe_guide_truth.py` 只**报数**（命中率、漏检率），它的联系表每格 620px，
    主人要看「红框到底压没压在线身上」「漏检帧里线在哪」时**太小看不清**。
    本工具只做**放**：紧裁 / 世界区裁 / 带百分比刻度，输出**足够大**的图。

两种模式：
    zoom   每张围绕**检出框**紧裁（原生分辨率，不插值放大 = 真放大）
           —— 用来判「框有没有咬住线」。
    sheet  每张按同样规则裁（--world = 世界区，否则整帧）后拼成网格
           —— 用来给主人逐张指位置（带 10% 网格，方便口述坐标）。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"

    # 判框：紧放大某几张（按文件名前缀 s15 / s17 / s19）
    $PY tools/guide_label_sheet.py --dir pngshots/line_truth_raw \
        --only s15,s17,s19 --mode zoom --out logs/trial/_lt_hit_zoom.png

    # 逐张标：世界区大图，2 列
    $PY tools/guide_label_sheet.py --dir pngshots/line_truth_raw \
        --only s12,s20,s22,s23,s24 --mode sheet --world --cols 2 --cell 1160 \
        --out logs/trial/_lt_miss_a.png

⚠️ 输入必须是**无损 PNG**（录制器的 JPEG q=90 会毁掉 ~5px 的淡青细线）。
⚠️ `--only` 匹配**文件名第一段**（`s15_195812__MuMu-...png` → `s15`）。
"""
import argparse
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, vision  # noqa: E402

WORLD_X = (0.06, 0.90)
WORLD_Y = (0.13, 0.90)
IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp")


def stem(path):
    """`s15_195812__MuMu-....png` → `s15`"""
    return os.path.splitext(os.path.basename(path))[0].split("_")[0]


def find(dirpath, only=None, want=None):
    """列出目录里的帧（可被 --only 过滤），按 stem 排序。

    `--only` / `--want` 匹配**文件名第一段**（`s15_195812__MuMu-…png` → `s15`）。
    给了 `--want` 就按它给的顺序排，否则按 sNN 的数字排。
    """
    fs = []
    for e in IMG_EXT:
        fs += [os.path.join(dirpath, f) for f in os.listdir(dirpath)
               if f.lower().endswith(e)]
    fs = [f for f in fs
          if not os.path.basename(f).startswith("_")
          and os.path.basename(f) not in ("sheet.jpg", "sheet.png")]
    if only:
        keys = {k.strip() for k in only.split(",") if k.strip()}
        fs = [f for f in fs if stem(f) in keys]

    def num(f):
        s = stem(f)
        return int(s[1:]) if s[1:].isdigit() else 10 ** 9

    if want:
        order = {k.strip(): i for i, k in enumerate(want.split(",")) if k.strip()}
        fs.sort(key=lambda f: order.get(stem(f), 10 ** 9))
    else:
        fs.sort(key=num)
    return fs


def best_box(img, kind=None):
    """真彩空间里面积最大的一条检出 → (kind, det) 或 None。"""
    best = None
    for k in vision.GUIDE_BANDS:
        if kind and k != kind:
            continue
        d = vision.trace_guide_line(img, k)
        if d.get("found") and (best is None or d.get("area", 0) > best[1].get("area", 0)):
            best = (k, d)
    return best


def draw_box(vis, det, kind):
    x, y, bw, bh = det["box"]
    col = (0, 0, 255) if kind == "gold" else (255, 0, 0)
    cv2.rectangle(vis, (x, y), (x + bw, y + bh), col, 2)
    for yy, xx in det.get("trace", [])[::2]:
        cv2.circle(vis, (int(xx), int(yy)), 2, col, -1)
    return col


def bar(text, w, h=38, fs=0.8):
    b = np.full((h, w, 3), 18, np.uint8)
    cv2.putText(b, text, (10, int(h * 0.72)), cv2.FONT_HERSHEY_SIMPLEX, fs,
                (255, 255, 255), 2, cv2.LINE_AA)
    return b


def crop(img, x0, y0, hw, hh):
    h, w = img.shape[:2]
    a = max(0, int(x0 - hw))
    b = min(w, int(x0 + hw))
    c = max(0, int(y0 - hh))
    d = min(h, int(y0 + hh))
    return img[c:d, a:b].copy(), (a, c)


def grid(vis, step=0.1):
    """在裁切图上画 10% 刻度（相对**整帧**的口述坐标不方便，这里只画满格）。"""
    h, w = vis.shape[:2]
    for i in range(1, 10):
        x = int(w * i / 10)
        y = int(h * i / 10)
        cv2.line(vis, (x, 0), (x, h), (90, 90, 90), 1, cv2.LINE_AA)
        cv2.line(vis, (0, y), (w, y), (90, 90, 90), 1, cv2.LINE_AA)
    return vis


def tile(items, cols, gap=8, bg=20, cell=None):
    """items = [(img, label)] → 网格大图。cell=(w,h) 给定时每格统一缩放。"""
    n = len(items)
    rows = (n + cols - 1) // cols
    if cell:
        cw, ch = cell
    else:
        cw = max(im.shape[1] for im, _ in items)
        ch = max(im.shape[0] for im, _ in items) + 38
    canvas = np.full((rows * (ch + 6) + 6, cols * (cw + 6) + 6, 3), bg, np.uint8)
    for k, (im, lb) in enumerate(items):
        r, c = divmod(k, cols)
        ih, iw = im.shape[:2]
        sc = min((cw - 4) / iw, (ch - 38 - 4) / ih, 1.0) if cell else 1.0
        rs = cv2.resize(im, (max(1, int(iw * sc)), max(1, int(ih * sc)))) \
            if cell else im
        y0 = 6 + r * (ch + 6)
        x0 = 6 + c * (cw + 6)
        canvas[y0:y0 + 38, x0:x0 + min(cw, rs.shape[1])] = bar(lb, min(cw, rs.shape[1]))
        canvas[y0 + 40:y0 + 40 + rs.shape[0], x0:x0 + rs.shape[1]] = rs
    return canvas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--only", default=None, help="逗号分隔的文件名前缀，如 s15,s17,s19")
    ap.add_argument("--want", default=None, help="按给定顺序排列（可选）")
    ap.add_argument("--mode", default="sheet", choices=["zoom", "sheet"])
    ap.add_argument("--kind", default=None, choices=["gold", "blue"])
    ap.add_argument("--pad", type=float, default=2.2, help="zoom 模式：裁框相对检出框的倍数")
    ap.add_argument("--min-hw", type=int, default=260)
    ap.add_argument("--min-hh", type=int, default=340)
    ap.add_argument("--world", action="store_true", help="sheet 模式：只裁世界区")
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--cols", type=int, default=2)
    ap.add_argument("--cell", type=int, default=0, help="每格最大宽（0=原生不缩放）")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    fs = find(a.dir, a.only, a.want)
    if not fs:
        print("没有匹配的帧")
        return 1

    items = []
    for p in fs:
        img = capture.imread_true(p)
        if img is None:
            print(f"  !! 读不出 {p}")
            continue
        h, w = img.shape[:2]
        if a.mode == "zoom":
            b = best_box(img, a.kind)
            if b:
                kind, det = b
                x, y, bw, bh = det["box"]
                hw = max(bw * a.pad, a.min_hw)
                hh = max(bh * a.pad, a.min_hh)
                sub, (ox, oy) = crop(img, x + bw / 2, y + bh / 2, hw, hh)
                d2 = dict(det)
                d2["box"] = (x - ox, y - oy, bw, bh)
                d2["trace"] = [(yy - oy, xx - ox) for yy, xx in det.get("trace", [])]
                draw_box(sub, d2, kind)
                lb = f"{stem(p)}  {kind} OK  box=({x},{y},{bw},{bh})  裁自原生"
            else:
                hw, hh = a.min_hw * 2, a.min_hh * 2
                sub, _ = crop(img, w / 2, h / 2, hw, hh)
                lb = f"{stem(p)}  无检出（中心裁）"
        else:
            if a.world:
                x0, x1 = int(w * WORLD_X[0]), int(w * WORLD_X[1])
                y0, y1 = int(h * WORLD_Y[0]), int(h * WORLD_Y[1])
                sub = img[y0:y1, x0:x1].copy()
                lb = f"{stem(p)}  世界区 x{WORLD_X[0]}-{WORLD_X[1]} y{WORLD_Y[0]}-{WORLD_Y[1]}"
            else:
                sub = img.copy()
                lb = f"{stem(p)}  整帧 {w}x{h}"
            b = best_box(img, a.kind)
            if b:
                kind, det = b
                x, y, bw, bh = det["box"]
                if a.world:
                    x -= int(w * WORLD_X[0]); y -= int(h * WORLD_Y[0])
                draw_box(sub, dict(det, box=(x, y, bw, bh),
                                   trace=[(yy - (int(h * WORLD_Y[0]) if a.world else 0),
                                           xx - (int(w * WORLD_X[0]) if a.world else 0))
                                          for yy, xx in det.get("trace", [])]), kind)
                lb += f"  [检出 {kind}]"
            else:
                lb += "  [无检出]"
            if a.grid:
                sub = grid(sub)
        items.append((sub, lb))

    sheet = tile(items, a.cols, cell=(a.cell, int(a.cell * 0.62)) if a.cell else None)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    cv2.imencode(".png", sheet)[1].tofile(a.out)
    print(f"{len(items)} 格 → {os.path.abspath(a.out)}  ({sheet.shape[1]}x{sheet.shape[0]})")
    for im, lb in items:
        print(f"    {lb}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
