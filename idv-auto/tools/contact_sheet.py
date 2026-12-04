"""把整局录下来的帧拼成一张「联系表」(contact sheet)，便于一眼扫完整局。

一局 8-10 分钟按 0.8s 间隔有 700+ 帧，逐帧读代价极高。
本工具均匀抽样 + 标注帧号/时间戳，输出单张总览图。

用法：
    python tools/contact_sheet.py --tag newbie1                 # 48 帧总览
    python tools/contact_sheet.py --tag newbie1 --count 96       # 更密
    python tools/contact_sheet.py --tag newbie1 --only-boost     # 只看突变帧（技能/结算）
    python tools/contact_sheet.py --tag newbie1 --range 100 200  # 只看某个帧号区间
    python tools/contact_sheet.py --tag route_0928 --after-key G # ★开地图后的帧（按 keys.jsonl 对齐）

关于 `--after-key`（2026-09-28）：
    record.py 把**帧表**（manifest.jsonl）和**按键表**（keys.jsonl）用**同一
    `time.strftime("%H:%M:%S")`** 写下。⚠️ 但 `t` 是**每次启动**从 0 计（manifest 是
    append 模式），同一 tag 被多次 `record.py` 追加时 `t` 会回绕 → **只能按 iso 排序**，
    不能拿 t 比大小。本函数因此按 `(iso, t)` 元组做**字典序**对齐（两个文件同序）。
    ⚠️ iso 只有秒级精度，同一秒内的帧/键无法区分 → 只用于"挑代表帧"，不用于精确定位。
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402


def load_manifest(out):
    p = os.path.join(out, "manifest.jsonl")
    recs = []
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        recs.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return recs


def _iso_key(rec):
    """排序键：`(iso, t)` 字典序。见文件头关于多段录制的说明。"""
    return (rec.get("iso", ""), float(rec.get("t", 0.0)))


def load_keys(out):
    """读 keys.jsonl，按 (iso, t) 排好序返回。"""
    p = os.path.join(out, "keys.jsonl")
    recs = []
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    recs.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    recs.sort(key=_iso_key)
    return recs


def frames_after_keys(recs, keys, key="G", delay=0.4):
    """挑出每个 `key` **按下之后**最近的那一帧。

    规则（一律按 `(iso, t)` 字典序，理由见文件头）：
      从第一条**不早于**按键的帧起往后扫，取第一条满足「`t` 差 ≥ `delay`」**或**
      「已经跨到更晚的秒」的帧 —— 前者保证躲开弹出动画，后者保证多段录制（`t` 回绕）
      不会把上一段的帧错当成"之后"。
      若整张帧表里都没有"不早于按键"的帧（按键在录制结束之后），退化为取最后一帧。

    返回去重后的 manifest 记录列表（保序）。
    """
    downs = [k for k in keys if k.get("key") == key.upper() and k.get("state") == "down"]
    recs = sorted(recs, key=_iso_key)
    if not recs or not downs:
        return []
    picked, seen = [], set()
    for d in downs:
        want = _iso_key(d)
        hit = recs[-1]                       # 兜底：真没有更晚的帧就用最后一帧
        for r in recs:
            if _iso_key(r) < want:
                continue
            hit = r
            if r.get("t", 0.0) - d.get("t", 0.0) >= delay or _iso_key(r)[0] > d.get("iso", ""):
                break
        if hit["i"] not in seen:
            seen.add(hit["i"])
            picked.append(hit)
    return picked


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--count", type=int, default=48)
    ap.add_argument("--cols", type=int, default=8)
    ap.add_argument("--thumb", type=int, default=240)
    ap.add_argument("--only-boost", action="store_true", help="只看画面突变帧")
    ap.add_argument("--range", nargs=2, type=int, default=None, help="帧号区间 lo hi")
    ap.add_argument("--after-key", default=None,
                    help="★挑出该键**按下后**的帧（需 keys.jsonl），如 G=开地图")
    ap.add_argument("--delay", type=float, default=0.4,
                    help="--after-key 的延迟（秒），躲开弹出动画")
    ap.add_argument("-o", "--out", default=None)
    args = ap.parse_args()

    out = os.path.join(config.SHOT_DIR, args.tag)
    if not os.path.isdir(out):
        print(f"目录不存在: {out}")
        return 1

    recs = load_manifest(out)
    if not recs:
        # 没 manifest 就退化为扫目录
        files = sorted(f for f in os.listdir(out) if f.endswith(".jpg"))
        recs = [{"i": i, "file": f, "iso": "", "diff": 0.0} for i, f in enumerate(files)]

    if args.only_boost:
        recs = [r for r in recs if r.get("kind") == "b"]
    if args.after_key:
        keys = load_keys(out)
        if not keys:
            print("没有 keys.jsonl —— 该录制没记按键，--after-key 用不了")
            return 1
        recs = frames_after_keys(recs, keys, key=args.after_key, delay=args.delay)
        print(f"[after-key {args.after_key}] 命中 {len(recs)} 帧")
    if args.range:
        lo, hi = args.range
        recs = [r for r in recs if lo <= r.get("i", 0) <= hi]
    if not recs:
        print("没有符合条件帧")
        return 1

    if len(recs) > args.count:
        step = len(recs) / args.count
        picked = [recs[min(len(recs) - 1, int(i * step))] for i in range(args.count)]
    else:
        picked = recs

    # 缩略图尺寸按首帧比例
    first = cv2.imdecode(np.fromfile(os.path.join(out, picked[0]["file"]),
                                     dtype=np.uint8), cv2.IMREAD_COLOR)
    if first is None:
        print("首帧读取失败")
        return 1
    h, w = first.shape[:2]
    th = int(args.thumb * h / w)
    tw = args.thumb
    label_h = 20
    cell_h = th + label_h
    cols = args.cols
    rows = (len(picked) + cols - 1) // cols

    sheet = np.full((rows * cell_h, cols * tw, 3), 18, np.uint8)
    for k, r in enumerate(picked):
        img = cv2.imdecode(np.fromfile(os.path.join(out, r["file"]), dtype=np.uint8),
                           cv2.IMREAD_COLOR)
        if img is None:
            continue
        thumb = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
        ry, rx = divmod(k, cols)
        y0, x0 = ry * cell_h, rx * tw
        sheet[y0:y0 + th, x0:x0 + tw] = thumb
        # 突变帧加红框
        color = (60, 60, 235) if r.get("kind") == "b" else (90, 90, 90)
        cv2.rectangle(sheet, (x0, y0), (x0 + tw - 1, y0 + th - 1), color, 1)
        txt = f"#{r.get('i')} {r.get('iso', '')} d{r.get('diff', 0):.2f}"
        cv2.putText(sheet, txt, (x0 + 4, y0 + th + 14), cv2.FONT_HERSHEY_SIMPLEX,
                    0.36, (230, 230, 230), 1, cv2.LINE_AA)

    out_p = args.out or os.path.join(out, f"sheet_{len(picked)}"
                                          f"{'_boost' if args.only_boost else ''}"
                                          f"{'_key' + args.after_key if args.after_key else ''}"
                                          f".jpg")
    ok, enc = cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if ok:
        enc.tofile(out_p)
    print(f"联系表: {os.path.abspath(out_p)}  ({sheet.shape[1]}x{sheet.shape[0]})")
    print(f"抽样 {len(picked)}/{len(recs)} 帧")
    print("帧号: " + ",".join(str(r.get("i")) for r in picked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
