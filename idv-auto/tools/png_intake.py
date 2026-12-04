"""把 MuMu 官方截图（F9 → 共享目录 PNG）按批次收进来。

用法:
    python tools/png_intake.py --tag evac1          # 只收新增的
    python tools/png_intake.py --tag evac1 --all    # 忽略状态，全部重收
    python tools/png_intake.py --tag evac1 --list   # 只列出新增，不复制

为什么做成工具:
    MuMu 的 F9 截图是**无损 PNG**，是标定视觉阈值唯一干净的样本来源
    —— 录制器存的是 JPEG，块效应会污染 5px 宽的发光细线（这是 L2 卡了一轮的根因）。
    但截图目录是跨局累积的，必须"只取新增"，否则每次都重复处理一堆旧图。

落盘布局:
    pngshots/<tag>/s01_011435.png ...   ← 名字带截图时刻，方便与录制器时间轴对齐
    pngshots/<tag>/sheet.jpg            ← 联系表（一次看完）
    pngshots/.intake.json               ← 已收至哪个 mtime
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time

import cv2
import numpy as np

SHARED = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_ROOT = os.path.join(ROOT, "pngshots")
STATE = os.path.join(OUT_ROOT, ".intake.json")


def load(p):
    """中文路径下 cv2.imread 会静默返回 None，必须用 imdecode + fromfile。"""
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def save(p, img, quality=90):
    ok, buf = cv2.imencode(os.path.splitext(p)[1] or ".jpg", img,
                           [cv2.IMWRITE_JPEG_QUALITY, quality])
    if ok:
        buf.tofile(p)
    return ok


def load_state():
    if os.path.exists(STATE):
        try:
            with open(STATE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=None, help="批次名，默认用时间戳")
    ap.add_argument("--src", default=SHARED, help="共享截图目录")
    ap.add_argument("--all", action="store_true", help="忽略状态，重收全部")
    ap.add_argument("--list", action="store_true", help="只列出新增，不复制")
    ap.add_argument("--baseline", action="store_true",
                    help="把当前最新一张记为基线（吃掉存量，之后只收新增）")
    ap.add_argument("--cols", type=int, default=3, help="联系表列数")
    ap.add_argument("--cell", type=int, default=620, help="联系表单元格宽")
    ap.add_argument("--keep-name", action="store_true",
                    help="目标文件名后缀上**原文件名**（主人给截图起了语义名时用，"
                         "如 s03_183014__进入建筑物开始探索（未打开夜视仪）.png）")
    args = ap.parse_args()

    os.makedirs(OUT_ROOT, exist_ok=True)
    state = load_state()

    fs = sorted(glob.glob(os.path.join(args.src, "*.png")), key=os.path.getmtime)

    if args.baseline:
        if not fs:
            print(f"[intake] 源目录为空，无法建立基线：{args.src}")
            return 1
        state["last_mtime"] = os.path.getmtime(fs[-1])
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        print(f"[intake] 基线已建立：吃掉存量 {len(fs)} 张，"
              f"此后仅收 mtime 更新的文件")
        return 0

    last = 0.0 if args.all else float(state.get("last_mtime", 0.0))
    new = [f for f in fs if os.path.getmtime(f) > last + 1e-6]

    seen = time.strftime('%H:%M:%S', time.localtime(last)) if last else "从未"
    if not new:
        print(f"[intake] 无新增截图（源目录 {len(fs)} 张，上次收至 {seen}）")
        return 0

    if args.list:
        print(f"[intake] 新增 {len(new)} 张：")
        for f in new:
            t = time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(f)))
            print(f"  {t}  {os.path.basename(f)}")
        return 0

    tag = args.tag or time.strftime("batch_%Y%m%d_%H%M%S")
    outdir = os.path.join(OUT_ROOT, tag)
    os.makedirs(outdir, exist_ok=True)

    items = []
    for k, f in enumerate(new, 1):
        tstr = time.strftime("%H:%M:%S", time.localtime(os.path.getmtime(f)))
        base = f"s{k:02d}_{tstr.replace(':', '')}"
        if args.keep_name:
            # 主人会给截图起中文语义名 → 后缀上去，别丢。
            # Windows 非法字符（\ / : * ? " < > |）换成 `_`，免得起不出文件。
            raw = os.path.splitext(os.path.basename(f))[0]
            safe = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in raw).strip()
            if safe:
                base += "__" + safe
        dst = os.path.join(outdir, base + ".png")
        shutil.copy2(f, dst)
        im = load(dst)
        if im is None:
            print(f"  !! 读取失败 {os.path.basename(f)}")
            continue
        items.append((k, tstr, dst, im))
        print(f"  s{k:02d}  {tstr}  {im.shape[1]}x{im.shape[0]}  <- {os.path.basename(f)}")

    if items:
        cw = args.cell
        ch = int(cw * items[0][3].shape[0] / items[0][3].shape[1])
        cells = []
        for k, tstr, dst, im in items:
            c = cv2.resize(im, (cw, ch), interpolation=cv2.INTER_AREA)
            cv2.rectangle(c, (0, 0), (cw - 1, ch - 1), (90, 90, 90), 1)
            cv2.putText(c, f"s{k:02d} {tstr}", (8, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 255, 255), 2, cv2.LINE_AA)
            cells.append(c)
        while len(cells) % args.cols:
            cells.append(np.zeros_like(cells[0]))
        rows = [np.hstack(cells[i:i + args.cols]) for i in range(0, len(cells), args.cols)]
        sheet = np.vstack(rows)
        sheetp = os.path.join(outdir, "sheet.jpg")
        save(sheetp, sheet, 90)
        print(f"\n[intake] {len(items)} 张 -> {outdir}")
        print(f"[intake] 联系表: {sheetp}  {sheet.shape[1]}x{sheet.shape[0]}")

    state["last_mtime"] = max(os.path.getmtime(f) for f in new)
    state.setdefault("batches", []).append(
        {"tag": tag, "n": len(items), "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
