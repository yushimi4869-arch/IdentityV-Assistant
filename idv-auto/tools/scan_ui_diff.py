# -*- coding: utf-8 -*-
"""真机受控实验：**按 Q 前 vs 按 Q 后**逐帧差分，确定扫描 UI 的 ROI 与存活时间。

为什么必须做这个（而不是继续拿离线样本调参）：
    2026-10-01 真机第一次跑 `tools/scan_probe.py` 发现 —— 我们**离线定稿的判据在真机上
    完全失效**：38/38 帧"闸开"、全部判"否决词"。逐帧文本显示读到的是
    `['旧衣架' ×6, '总价值：' ×1]`。
    其中「旧衣架」是一个**真实物件名**，而我们的词表里**根本没有这两个字**
    （`ITEM_WORDS` 只列了 木箱/瓷瓶/柜子/箱子/宝箱/容器/梳妆/… + 单字 箱厢柜瓶镜桶坛）。

    ⇒ 这暴露了一个**方向性错误**：我们把"Q 扫描"当成了"另一种找箱子的手段"，
      于是拿**已知容器名单**去白名单匹配。但 Q 扫描的语义是
      **"显示视野内任意可交互物件的名字"** —— 物件全集远超容器名单。
      正确做法是**判"扫描 UI 出现了没有"，而不是判"名字像不像箱子"**。

本脚本回答三个问题：
    1. 按下 Q 后，屏幕上**哪些像素**变了？（⇒ 扫描 UI 的确切 ROI）
    2. 这些变化**持续多久**？（⇒ 检测窗口 / 何时该采帧）
    3. 「总价值：」是**扫描 UI 的一部分**，还是**一直在的 HUD**？
       （决定它能不能当判据 —— 之前的否决词表把它当"非扫描证据"，很可能是**反的**）

用法：
    python tools/scan_ui_diff.py --burst 3          # 按 Q 一次，采 3 秒的帧
    python tools/scan_ui_diff.py --burst 3 --n 4    # 做 4 轮（取并集，更稳）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import capture, hud                # noqa: E402
from core import input as idv_input          # noqa: E402
from scan_guard import add_guard_args, require_in_raid   # noqa: E402

OUT = os.path.join(config.LOG_DIR, "scan", "ui_diff")


def imwrite_u(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def main():
    ap = argparse.ArgumentParser(description="Q 扫描 UI 的按前/按后差分")
    ap.add_argument("--burst", type=float, default=3.0, help="按 Q 后采样多少秒")
    ap.add_argument("--hz", type=float, default=10.0, help="采样频率")
    ap.add_argument("--n", type=int, default=3, help="做几轮")
    ap.add_argument("--gap", type=float, default=1.6, help="轮间隔秒（≥ Q CD 1s）")
    ap.add_argument("--instance", type=int, default=None)
    add_guard_args(ap)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    os.makedirs(OUT, exist_ok=True)
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    # ★ 安全闸：不在局内就一个键都不发
    if not require_in_raid(cap, force=args.force, wait=args.wait_entry):
        cap.close()
        return 2
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_PANEL)

    dt = 1.0 / args.hz
    rounds = []
    print(f"实例 {inst} ｜ 每轮：按 Q → 采 {args.burst:.1f}s @ {args.hz:.0f}Hz ｜ {args.n} 轮")
    print("=" * 100)

    for k in range(args.n):
        # 基线：按 Q **之前**连采 5 帧取中位（压掉瞬时特效/动画）
        base = [cap.grab() for _ in range(5)]
        base_med = np.median(np.stack([b.astype(np.float32) for b in base]), axis=0)
        t0 = time.perf_counter()
        inp.key_tap("q")
        frames = []
        while time.perf_counter() - t0 < args.burst:
            frames.append((time.perf_counter() - t0, cap.grab()))
            time.sleep(dt)
        diffs = []
        for t, f in frames:
            d = np.abs(f.astype(np.float32) - base_med).max(axis=2)
            diffs.append((t, f, d))
        print(f"\n--- 第 {k+1} 轮：{len(frames)} 帧")
        for t, f, d in diffs:
            # 变化像素比例（>35 灰度）与最大变化区域
            m = (d > 35).astype(np.uint8)
            frac = m.mean()
            ys, xs = np.where(m > 0)
            bbox = None
            if len(xs):
                bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
            print(f"   t={t:5.2f}s  变化像素 {frac*100:5.2f}%  包围盒 {bbox}")
            if t <= 0.45 and frac > 0.005:
                imwrite_u(os.path.join(OUT, f"r{k}_t{t:.2f}.png"), f)
                imwrite_u(os.path.join(OUT, f"r{k}_t{t:.2f}_diff.png"),
                          np.clip(d * 3, 0, 255).astype(np.uint8))
        rounds.append(dict(round=k, diffs=[
            dict(t=round(t, 3), frac=round(float(((d > 35).mean())), 5),
                 bbox=(list(map(int, [np.where(d > 35)[1].min(), np.where(d > 35)[0].min(),
                                     np.where(d > 35)[1].max(), np.where(d > 35)[0].max()]))
                       if (d > 35).any() else None))
            for t, f, d in diffs]))
        try:
            inp.key_tap("q")           # 关掉可能的残留（Q 是 toggle 与否未知，这里只按一次）
        except Exception:              # noqa: BLE001
            pass
        time.sleep(max(0.0, args.gap))

    json.dump(rounds, open(os.path.join(OUT, "diff.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"\n→ {os.path.join(OUT, 'diff.json')}")
    print(f"→ 帧图 {OUT}")
    inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
