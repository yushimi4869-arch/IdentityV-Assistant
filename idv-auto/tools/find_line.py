"""指引线检测器（L2 生死线的离线验证工具）。

目的：回答一个问题 —— 智者技能的**地上指引线**能不能用传统视觉方法提取？

方法：不预设颜色，改为搜「细长 + 低填充率 + 高饱和高亮度」的连通域。
      真正的"线"在几何上有硬特征：长宽比大、填充率低（细）；而物品/宝箱的发光是"块"。
      这样即使不知道线是什么颜色，也能把它从一团团光晕里筛出来。

用法：
    python tools/find_line.py --tag newbie1 --top 8
    python tools/find_line.py --tag newbie1 --range 380 460 --top 6
    python tools/find_line.py --tag newbie1 --dump            # 导出候选裁剪图
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402


def analyze(img, roi_y=(0.42, 0.96), min_sat=85, min_val=130,
            min_len=60, min_elong=2.5, max_fill=0.45, min_area=350):
    """返回 (best_candidate or None, mask, 全部候选列表)。"""
    h, w = img.shape[:2]
    y0, y1 = int(h * roi_y[0]), int(h * roi_y[1])
    hsv = cv2.cvtColor(img[y0:y1], cv2.COLOR_BGR2HSV)
    m = ((hsv[:, :, 1] >= min_sat) & (hsv[:, :, 2] >= min_val)).astype(np.uint8) * 255

    # 只保留「细」的结构：先腐蚀掉粗块，再找剩下的骨架
    thin = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(thin, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    cands = []
    for c in cnts:
        a = cv2.contourArea(c)
        if a < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        long_side, short_side = max(bw, bh), max(1, min(bw, bh))
        elong = long_side / short_side
        fill = a / (bw * bh)
        if elong >= min_elong and fill <= max_fill and long_side >= min_len:
            score = elong * (1.0 - fill) * float(np.log1p(a))
            cands.append({"score": score, "box": (x, y + y0, bw, bh),
                          "elong": round(elong, 2), "fill": round(fill, 3),
                          "area": int(a)})
    cands.sort(key=lambda d: -d["score"])
    return (cands[0] if cands else None), thin, cands


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--range", nargs=2, type=int, default=None)
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--fps-name", default="line_hits.jpg")
    ap.add_argument("--dump", action="store_true")
    args = ap.parse_args()

    out = os.path.join(config.SHOT_DIR, args.tag)
    mpath = os.path.join(out, "manifest.jsonl")
    if not os.path.exists(mpath):
        print("缺少 manifest.jsonl")
        return 1

    recs = [json.loads(l) for l in open(mpath, encoding="utf-8") if l.strip()]
    if args.range:
        lo, hi = args.range
        recs = [r for r in recs if lo <= r.get("i", 0) <= hi]
    print(f"扫描 {len(recs)} 帧 ...")

    hits = []
    for r in recs:
        p = os.path.join(out, r["file"])
        img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        best, mask, cands = analyze(img)
        if best:
            hits.append({"i": r.get("i"), "iso": r.get("iso"), "file": r["file"],
                         "score": round(best["score"], 1), "box": best["box"],
                         "elong": best["elong"], "fill": best["fill"],
                         "n_cand": len(cands)})
    hits.sort(key=lambda d: -d["score"])
    print(f"命中「细长亮色结构」的帧: {len(hits)}/{len(recs)} "
          f"({len(hits)/max(1,len(recs))*100:.1f}%)")
    for h in hits[:20]:
        print(f"  #{h['i']:<5} {h['iso']}  score={h['score']:<8} "
              f"elong={h['elong']:<6} fill={h['fill']} box={h['box']} 候选数={h['n_cand']}")

    if not hits:
        print("\n结论：整局没有出现「细长低填充的亮色地面结构」——"
              "要么这一局没用智者技能，要么指引线不适合用几何特征提取。")
        return 0

    # 候选帧拼图（画框）
    top = hits[:args.top]
    thumbs = []
    for h in top:
        img = cv2.imdecode(np.fromfile(os.path.join(out, h["file"]), dtype=np.uint8),
                           cv2.IMREAD_COLOR)
        x, y, bw, bh = h["box"]
        cv2.rectangle(img, (x, y), (x + bw, y + bh), (0, 0, 255), 4)
        cv2.putText(img, f"#{h['i']} s={h['score']} e={h['elong']}",
                    (x, max(30, y - 10)), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                    (0, 0, 255), 3, cv2.LINE_AA)
        thumbs.append(cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA))
        if args.dump:
            x2, y2 = x + bw, y + bh
            crop = img[max(0, y - 120):y2 + 120, max(0, x - 200):x2 + 200]
            cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tofile(
                os.path.join(out, f"line_{h['i']}.jpg"))

    while len(thumbs) % 2:
        thumbs.append(thumbs[-1])
    rows = [np.hstack(thumbs[i:i + 2]) for i in range(0, len(thumbs), 2)]
    sheet = np.vstack(rows)
    p = os.path.join(out, args.fps_name)
    cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tofile(p)
    print(f"\n候选帧拼图: {os.path.abspath(p)}  ({sheet.shape[1]}x{sheet.shape[0]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
