"""指引线「真值计分器」—— 拿**人工确认有线**的无损 PNG 去量检测器的漏检率（L2 关键工具）。

为什么必须做它（2026-09-28 的教训）：
    `probe_guide_gaps.py` 只统计"线在不在"的**时间模式**，它默认**检出=真线**。
    而 `probe_guide_shots.py` 的取证推翻了这条默认：
      · `route_0928` 的 1174 次 blue 检出里，**89.7% 是同一个静止 UI 条**
        `(1763,180,18,80)`（局内=右侧「导航至出口」按钮 / 备战厅=「任务」卡片左边缘）；
      · 剩下的按面积/长度各取 top，**没有一个是世界里的线**（传送门边框、自家镰刀刃、
        宝箱轮盘、蓝色扶手椅…）；
      · 而 `route_0928/marks.jsonl` 7 条里**一条「指引线」标记都没有**
        ⇒ 那局很可能从没按过职业技能 **E**（权威键位表见 pngshots/keymap，D023）。
    ⇒ 「有线 56.7%」测的是 UI，不是线。**统计正确 ≠ 检出正确。**

它做什么：
    输入 = 一批**人工确认有线**的无损 PNG（主人按 E 之后用 MuMu F9 抓的），
    输出 = 漏检率 + 每张的标注图 + 分类分布。**不猜、不调阈值，只报数。**

⚠️ 一定要用**无损 PNG**：录制器存 JPEG q=90，会毁掉 ~5px 宽的淡青细线
   （memory 2026-09-27 已记过，这轮才真正接上）。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"

    # 采集（主人在局内按 E 后按 F9）
    $PY tools/png_intake.py --tag line_truth --keep-name

    # 计分
    $PY tools/probe_guide_truth.py --pos pngshots/line_truth
    $PY tools/probe_guide_truth.py --pos pngshots/line_truth --neg pngshots/no_line
    $PY tools/probe_guide_truth.py --pos pngshots/line_truth --stats   # 顺带扫线的真实色相分布
"""
import argparse
import collections
import glob
import os
import re
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                    # noqa: E402
from core import capture, vision                 # noqa: E402

IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp")

# 世界区（排除顶栏/底栏/左右按钮列）—— 统计"像线的东西"时只看这里
WORLD_X = (0.06, 0.90)
WORLD_Y = (0.13, 0.90)


def list_imgs(d):
    """列出目录里的帧图。**跳过联系表/我们自己的产物**（sheet.jpg / _*.png），
    否则 `sheet.jpg` 会被当成样本，把命中率算错。"""
    if not d or not os.path.isdir(d):
        return []
    fs = []
    for e in IMG_EXT:
        fs += glob.glob(os.path.join(d, "*" + e))
    base = os.path.basename
    skip = ("sheet.jpg", "sheet.png")
    return sorted(f for f in fs
                  if base(f) not in skip and not base(f).startswith("_"))


def detect_all(img):
    """两色彩空间 × 两色带，返回 [(色彩, 线型, det)]。line 的判据必须是"真彩空间"。"""
    out = []
    for cs, im in (("真彩", img), ("互换", img[:, :, ::-1].copy())):
        for k in vision.GUIDE_BANDS:
            d = vision.trace_guide_line(im, k)
            out.append((cs, k, d))
    return out


def thin_candidates(img, top=5, min_len=60, max_fill=0.55, max_thick=22.0):
    """几何法找「细长 + 低填充」的结构，并报它的 HSV 中位数 —— 「先扫分布」那一步。

    不预设颜色：亮且饱和 → 形态学开运算剔粗块 → 剩下的细结构按长度排序。
    用途：在**已确认有线**的帧里，让线的真实色相自己浮出来（而不是猜阈值）。
    """
    h, w = img.shape[:2]
    x0, x1 = int(w * WORLD_X[0]), int(w * WORLD_X[1])
    y0, y1 = int(h * WORLD_Y[0]), int(h * WORLD_Y[1])
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[:, :, 1] >= 70) & (hsv[:, :, 2] >= 140)).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))
    thin = cv2.bitwise_and(m, cv2.bitwise_not(
        cv2.morphologyEx(m, cv2.MORPH_OPEN, k)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(thin, 8)
    out = []
    for i in range(1, n):
        x, y, bw, bh, a = (int(v) for v in st[i])
        longest = max(bw, bh)
        if longest < min_len or a < 120:
            continue
        th = a / max(1, longest)
        if th > max_thick or a / max(1, bw * bh) > max_fill:
            continue
        px = hsv[lab == i]
        out.append(dict(box=(x + x0, y + y0, bw, bh), area=a, longest=longest,
                        thick=round(th, 1),
                        H=int(np.median(px[:, 0])), S=int(np.median(px[:, 1])),
                        V=int(np.median(px[:, 2])),
                        Hlo=int(np.percentile(px[:, 0], 10)),
                        Hhi=int(np.percentile(px[:, 0], 90)),
                        Slo=int(np.percentile(px[:, 1], 10)),
                        Shi=int(np.percentile(px[:, 1], 90)),
                        Vlo=int(np.percentile(px[:, 2], 10)),
                        Vhi=int(np.percentile(px[:, 2], 90))))
    out.sort(key=lambda d: -d["longest"])
    return out[:top]


def annotate(img, hits, title, max_w=620):
    vis = img.copy()
    for cs, k, d in hits:
        if not d.get("found"):
            continue
        x, y, bw, bh = d["box"]
        col = (0, 0, 255) if k == "gold" else (255, 0, 0)
        cv2.rectangle(vis, (x, y), (x + bw, y + bh), col, 2)
        for (yy, xx) in d["trace"][::3]:
            cv2.circle(vis, (int(xx), int(yy)), 2, col, -1)
    h, w = vis.shape[:2]
    sc = min(max_w / w, 1.0)
    vis = cv2.resize(vis, (int(w * sc), int(h * sc)))
    lab = np.full((30, vis.shape[1], 3), 0, np.uint8)
    cv2.putText(lab, title[:80], (5, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([lab, vis])


def tile(imgs, cols, cell_w, cell_h, bg=24):
    rows = (len(imgs) + cols - 1) // cols
    canvas = np.full((rows * (cell_h + 6) + 6, cols * (cell_w + 6) + 6, 3), bg, np.uint8)
    for k, im in enumerate(imgs):
        r, c = divmod(k, cols)
        if im is None:
            continue
        ih, iw = im.shape[:2]
        sc = min((cell_w - 4) / iw, (cell_h - 4) / ih, 1.0)
        rs = cv2.resize(im, (max(1, int(iw * sc)), max(1, int(ih * sc))))
        y0 = 6 + r * (cell_h + 6) + (cell_h - rs.shape[0]) // 2
        x0 = 6 + c * (cell_w + 6) + (cell_w - rs.shape[1]) // 2
        canvas[y0:y0 + rs.shape[0], x0:x0 + rs.shape[1]] = rs
    return canvas


def score(files, label, kind_pref, stats, outdir):
    rows, tiles, hue_acc, miss = [], [], [], []
    for p in files:
        img = capture.imread_true(p)
        if img is None:
            print(f"  !! 读不出 {p}")
            continue
        hits = [t for t in detect_all(img) if t[2].get("found")]
        # 只认「真彩空间」的命中（色段判据的真值空间）
        good = [t for t in hits if t[0] == "真彩"]
        if kind_pref != "both":
            good = [t for t in good if t[1] == kind_pref]
        name = os.path.basename(p)
        flag = "OK  " if good else "MISS"
        if not good:
            miss.append(name)
        det = good[0][2] if good else None
        rows.append(f"  {flag} {name[:58]:<58} "
                    + (f"{good[0][1]:>4} {det['box']} a={det.get('area')} "
                       f"th={det.get('thickness'):.1f} dx={det.get('dx_std'):.2f}"
                       if det else f"（真彩空间 0 命中；其它空间 {len(hits)}）"))
        tiles.append(annotate(img, hits, f"{name[:34]}  {flag}"))
        if stats and not good:
            cs = thin_candidates(img)
            print(f"     └ 「细长亮结构」几何候选（不预设颜色）：")
            for c in cs:
                print(f"        box={c['box']} len={c['longest']} th={c['thick']} "
                      f"H {c['Hlo']}-{c['Hhi']}(中{c['H']}) "
                      f"S {c['Slo']}-{c['Shi']}(中{c['S']}) "
                      f"V {c['Vlo']}-{c['Vhi']}(中{c['V']})")
                hue_acc.append(c)
    return rows, tiles, hue_acc, miss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pos", required=True, help="确认**有**指引线的目录（无损 PNG）")
    ap.add_argument("--neg", default=None, help="确认**无**指引线的目录（算误检率）")
    ap.add_argument("--kind", default="both", choices=["both", "gold", "blue"])
    ap.add_argument("--stats", action="store_true",
                    help="对漏检帧顺带扫「细长亮结构」的真实 HSV 分布")
    a = ap.parse_args()

    pos = list_imgs(a.pos)
    if not pos:
        print(f"目录里没有图：{a.pos}")
        return 1

    print(f"= 指引线真值计分 ｜ 正样本 {len(pos)} 张 ｜ kind={a.kind} ｜ 只认真彩空间命中")
    rows, tiles, hue_acc, miss = score(pos, "pos", a.kind, a.stats, a.pos)
    print("\n".join(rows))
    hit = len(pos) - len(miss)
    print(f"\n★ 正样本命中 {hit}/{len(pos)} = {hit/len(pos)*100:.1f}%  "
          f"⇒ **漏检 {len(miss)/len(pos)*100:.1f}%**")
    if miss:
        print("  漏检帧：" + "、".join(miss))

    if a.neg:
        neg = list_imgs(a.neg)
        if neg:
            nrows, ntiles, _, nmiss = score(neg, "neg", a.kind, False, a.neg)
            print(f"\n= 负样本 {len(neg)} 张（不该有线）")
            print("\n".join(nrows))
            fp = len(neg) - len(nmiss)
            print(f"\n★ 负样本误检 {fp}/{len(neg)} = {fp/len(neg)*100:.1f}%")
            tiles += ntiles

    if hue_acc:
        print(f"\n★ 「像线的东西」真实色相汇总（{len(hue_acc)} 个几何候选）：")
        H = [c["H"] for c in hue_acc]
        hs = collections.Counter(H)
        print(f"  H 中位 {int(np.median(H))} ｜ 分布 {sorted(hs.items())}")
        print("  ⚠️ 这只是「几何候选」，不保证是线；要看图确认后再定阈值。")

    os.makedirs(os.path.dirname(a.pos.rstrip("/\\")) or ".", exist_ok=True)
    p = os.path.join(os.path.dirname(a.pos.rstrip("/\\")), "_truth_sheet.png")
    cv2.imencode(".png", tile(tiles, 3, 620, 380))[1].tofile(p)
    print(f"\n标注联系表 {os.path.abspath(p)}（{len(tiles)} 格）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
