"""指引线「检出取证器」—— 把检测器说"有线"的帧全部摊出来给人眼看（L2 关键工具）。

为什么需要它：
  `probe_guide_gaps.py` 只回答"线在不在"的**时间模式**（统计），
  但**统计正确 ≠ 检出正确** —— 2026-09-28 抽样 `route_0928/f_00587` 发现：
  blue 检出框 `(982,56,39,110)` 咬的是**顶部「探索目标 💧0/15000」HUD 文字**。
  即检测器可能在**大量误检**，而这些误检在"有线 56.7%"里是看不见的。

本工具做**目视取证**：把每一次检出都按"框在屏幕的哪个区域"分类，
  并输出可直接看的拼图（整帧 + 紧裁 + 掩膜），供人裁断"这到底是不是一条线"。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_guide_shots.py --tag route_0928 --kind blue
    $PY tools/probe_guide_shots.py --tag route_0928 --kind blue --stride 2 --top 24
    $PY tools/probe_guide_shots.py --tag route_0928 --kind gold

输出（写到 shots/<tag>/_guide_<kind>/）：
    table.txt     全部检出的表格（帧号/时间/框/面积/长/粗/平滑度/区域）
    sheet.png     紧裁拼图（每格 = 检出框 + 40px 边距，3× 放大）
    frames.png    整帧拼图（缩到 0.5，框画上）
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                    # noqa: E402
from core import capture, vision                 # noqa: E402

ZONES = [                                        # (名字, y 上界比例) —— 按框**中心 y** 判
    ("①顶部HUD带", 0.13),
    ("②世界(上)", 0.40),
    ("③世界(中)", 0.72),
    ("④世界(下)", 0.90),
    ("⑤底部HUD带", 1.01),
]


def zone_of(cx, cy, w, h):
    ry = cy / h
    for name, hi in ZONES:
        if ry < hi:
            z = name
            break
    else:
        z = "?"
    if 0.13 <= ry < 0.90:                        # 世界区再分左右 HUD 竖带
        if cx / w < 0.09:
            z += "/左栏"
        elif cx / w > 0.91:
            z += "/右栏"
    return z


def detect(img_true, kind):
    """真彩 + R↔B 互换各跑一次；返回 [(det, which)]。

    两个都试是必须的：全部色段判据现在标在真彩空间，但**历史互换帧若因顶栏缺失
    而判不出色彩空间**（`stamp_color_space` 返回 None），`to_true` 不会换回来，
    此时真彩那一路会漏检 —— 所以两路都跑，谁命中算谁，并把 which 记下来。
    which ∈ {'真彩', '互换'}，是**相对于显示图（真彩）**说的。
    """
    out = []
    for which, im in (("真彩", img_true), ("互换", img_true[:, :, ::-1].copy())):
        d = vision.trace_guide_line(im, kind)
        if d.get("found"):
            out.append((d, which))
    return out


def label(img, lines, scale=0.6, pad=4):
    """在图上写多行文字（黑底白字，避免看不清）。"""
    fs = 0.42
    lh = int(16 * scale)
    for i, s in enumerate(lines):
        y = pad + lh * (i + 1)
        cv2.putText(img, s, (pad + 1, y + 1), cv2.FONT_HERSHEY_SIMPLEX, fs,
                    (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, s, (pad, y), cv2.FONT_HERSHEY_SIMPLEX, fs,
                    (255, 255, 255), 1, cv2.LINE_AA)
    return img


def tile(imgs, cols, cell_w, cell_h, bg=24):
    """把图按 cols 列拼成一张大图（等比缩放进 cell，居中）。"""
    rows = (len(imgs) + cols - 1) // cols
    canvas = np.full((rows * (cell_h + 6) + 6, cols * (cell_w + 6) + 6, 3),
                     bg, np.uint8)
    for k, im in enumerate(imgs):
        r, c = divmod(k, cols)
        if im is None:
            continue
        ih, iw = im.shape[:2]
        sc = min((cell_w - 4) / iw, (cell_h - 4) / ih)
        nw, nh = max(1, int(iw * sc)), max(1, int(ih * sc))
        rs = cv2.resize(im, (nw, nh), interpolation=cv2.INTER_AREA)
        y0 = 6 + r * (cell_h + 6) + (cell_h - nh) // 2
        x0 = 6 + c * (cell_w + 6) + (cell_w - nw) // 2
        canvas[y0:y0 + nh, x0:x0 + nw] = rs
    return canvas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--kind", default="blue", choices=list(vision.GUIDE_BANDS))
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--top", type=int, default=18, help="拼图里放几张（按面积降序）")
    ap.add_argument("--pad", type=int, default=40, help="紧裁外扩像素")
    ap.add_argument("--frames", type=int, default=6, help="整帧拼图放几张")
    ap.add_argument("--out", default="", help="输出目录（默认 shots/<tag>/_guide_<kind>）；"
                                              "改判据后做**修前/修后对照**时用来换个目录，别覆盖旧证据")
    a = ap.parse_args()

    out = os.path.join(config.SHOT_DIR, a.tag)
    mpath = os.path.join(out, "manifest.jsonl")
    if not os.path.exists(mpath):
        print(f"缺少 {mpath}")
        return 1
    recs = [json.loads(l) for l in open(mpath, encoding="utf-8") if l.strip()]
    recs = recs[::a.stride]

    dstdir = a.out or os.path.join(out, f"_guide_{a.kind}")
    os.makedirs(dstdir, exist_ok=True)

    hits = []
    for r in recs:
        p = os.path.join(out, r["file"])
        # ★ 录制帧可能是互换色（见 core/capture.py）：取证图要**真彩**
        raw = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        if raw is None:
            continue
        img = capture.to_true(raw)
        for d, which in detect(img, a.kind):
            x, y, bw, bh = d["box"]
            hits.append(dict(i=r["i"], t=float(r.get("t", 0.0)), iso=r.get("iso", ""),
                             box=d["box"], area=int(d.get("area", 0)),
                             length=int(d.get("length", 0)),
                             thick=round(float(d.get("thickness", 0)), 2),
                             dx=round(float(d.get("dx_std", 0)), 2),
                             which=which, img=img))
    if not hits:
        print(f"{a.kind}：整段 {len(recs)} 帧**一次检出都没有**")
        return 0

    for hh in hits:
        x, y, bw, bh = hh["box"]
        hh["zone"] = zone_of(x + bw / 2, y + bh / 2,
                             hh["img"].shape[1], hh["img"].shape[0])

    # ---- 表格 ----
    lines = [f"tag={a.tag} kind={a.kind} stride={a.stride} 检出 {len(hits)} 次",
             f"{'帧':>7} {'t':>8} {'iso':>9} {'色彩':>5} {'box':>20} "
             f"{'area':>6} {'len':>4} {'th':>5} {'dx':>5}  区域"]
    for hh in hits:
        lines.append(f"{hh['i']:>7} {hh['t']:>8.2f} {hh['iso']:>9} {hh['which']:>6} "
                     f"{str(hh['box']):>20} {hh['area']:>6} {hh['length']:>4} "
                     f"{hh['thick']:>5} {hh['dx']:>5}  {hh['zone']}")
    # 区域直方图
    import collections
    cz = collections.Counter(hh["zone"] for hh in hits)
    lines.append("")
    lines.append("区域分布：")
    for z, c in cz.most_common():
        lines.append(f"  {z:<18} {c:>4}  ({c/len(hits)*100:.1f}%)")
    tab_path = os.path.join(dstdir, "table.txt")
    open(tab_path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    print("\n".join(lines[:3]))
    print(f"... 表已写 {tab_path}")
    print("\n区域分布：")
    for z, c in cz.most_common():
        print(f"  {z:<18} {c:>4}  ({c/len(hits)*100:.1f}%)")

    # ---- 紧裁拼图（按面积降序）----
    order = sorted(hits, key=lambda h: -h["area"])[:a.top]
    crops = []
    for hh in order:
        img = hh["img"]
        h, w = img.shape[:2]
        x, y, bw, bh = hh["box"]
        x0, y0 = max(0, x - a.pad), max(0, y - a.pad)
        x1, y1 = min(w, x + bw + a.pad), min(h, y + bh + a.pad)
        c = img[y0:y1, x0:x1].copy()
        cv2.rectangle(c, (x - x0, y - y0), (x - x0 + bw, y - y0 + bh), (0, 0, 255), 1)
        c = cv2.resize(c, (c.shape[1] * 3, c.shape[0] * 3),
                       interpolation=cv2.INTER_NEAREST)
        c = label(c, [f"#{hh['i']} {hh['which']} a={hh['area']}",
                      f"len={hh['length']} th={hh['thick']} dx={hh['dx']}",
                      hh["zone"]])
        crops.append(c)
    sheet = tile(crops, 4, 400, 300)
    sp = os.path.join(dstdir, "sheet.png")
    cv2.imencode(".png", sheet)[1].tofile(sp)
    print(f"紧裁拼图 {sp}  ({len(order)} 格)")

    # ---- 整帧拼图 ----
    frames = []
    for hh in order[:a.frames]:
        img = hh["img"].copy()
        x, y, bw, bh = hh["box"]
        cv2.rectangle(img, (x, y), (x + bw, y + bh), (0, 0, 255), 2)
        frames.append(label(img, [f"#{hh['i']} {hh['which']} {hh['zone']}",
                                  f"a={hh['area']} len={hh['length']} th={hh['thick']}"]))
    fs = tile(frames, 2, 660, 380)
    fp = os.path.join(dstdir, "frames.png")
    cv2.imencode(".png", fs)[1].tofile(fp)
    print(f"整帧拼图 {fp}  ({len(frames)} 格)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
