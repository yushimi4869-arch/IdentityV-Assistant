# -*- coding: utf-8 -*-
"""Q 扫描的**精确时间线**：按一次 Q，每 0.2s 抓一次底部带，量出「总价值」的
出现时刻与消失时刻（⇒ 检测窗口该开多长）。

已知（本轮真机实测）：
  · 不按 Q 时「总价值」**从不出现**（`tools/scan_ui_probe.py --never`：0/25）
  · 按 Q 后差分显示：~0.2s 全屏变化（扫描滤镜）、~0.6s 起局部标签稳定、
    **至少持续 3s**
  · 但按 Q 的 30 帧里只有 6 帧读到「总价值」（20%）⇒ 说明它**会消失**，
    而我们的抓帧时刻（按后 0.55s）**没卡在有效窗口上**

本脚本把这个窗口量准：按一次 Q，然后以 5Hz 连采 6 秒，
对**底部带**（「总价值」所在）与**世界区**（物件名所在）分别 OCR，逐 0.2s 打点。

用法：
    python tools/scan_timeline_probe.py --n 3        # 做 3 轮，取一致结论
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

OUT = os.path.join(config.LOG_DIR, "scan", "timeline")
HUD = (0, 795, 1920, 905)
WORLD = (300, 150, 1700, 820)


def main():
    ap = argparse.ArgumentParser(description="Q 扫描时间线测量")
    ap.add_argument("--n", type=int, default=3, help="轮数")
    ap.add_argument("--sec", type=float, default=6.0, help="每轮采多少秒")
    ap.add_argument("--hz", type=float, default=5.0, help="采样频率")
    ap.add_argument("--gap", type=float, default=2.5, help="轮间隔")
    ap.add_argument("--instance", type=int, default=None)
    add_guard_args(ap)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    os.makedirs(OUT, exist_ok=True)
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    # ★ 安全闸：不在局内就一个键都不发（抽在 `scan_guard`，别每个脚本各写一遍）
    if not require_in_raid(cap, force=args.force, wait=args.wait_entry):
        cap.close()
        return 2
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_PANEL)

    def r_ocr(img, box, scale):
        x0, y0, x1, y1 = box
        c = np.ascontiguousarray(img[y0:y1, x0:x1])
        c = cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        res, _ = ocr(c)
        return [z for _, z, _ in (res or [])]

    allrounds = []
    for k in range(args.n):
        # 基线：按之前先采一帧，确认此刻屏幕上没有「总价值」
        pre = r_ocr(cap.grab(), HUD, 2)
        pre_has = any("总价值" in z for z in pre)
        t0 = time.perf_counter()
        inp.key_tap("q")
        print(f"\n=== 第 {k+1} 轮（按 Q 前底部带：{pre}  含总价值={pre_has}）")
        rows = []
        while time.perf_counter() - t0 < args.sec:
            t = time.perf_counter() - t0
            img = cap.grab()
            hud_t = r_ocr(img, HUD, 2)
            world_t = r_ocr(img, WORLD, 2)
            has = any("总价值" in z for z in hud_t)
            rows.append(dict(t=round(t, 2), hud=hud_t, world=world_t, has=has))
            mark = "▇" if has else "·"
            print(f"  {t:5.2f}s {mark}  底部={hud_t}  世界={world_t}")
            time.sleep(max(0.0, 1.0 / args.hz - (time.perf_counter() - t0 - t)))
        on = [r["t"] for r in rows if r["has"]]
        print(f"  → 「总价值」出现 {len(on)}/{len(rows)} 次"
              f"{('，时间窗 ' + f'{min(on):.1f}~{max(on):.1f}s') if on else ''}")
        allrounds.append(dict(round=k, pre=pre, rows=rows))
        time.sleep(args.gap)

    print("\n" + "=" * 96)
    for r in allrounds:
        on = [x["t"] for x in r["rows"] if x["has"]]
        tot = len(r["rows"])
        print(f"第 {r['round']+1} 轮：出现 {len(on)}/{tot}"
              f"{('  窗口 %.1f~%.1fs' % (min(on), max(on))) if on else '  （整轮都没有）'}")
    json.dump(allrounds, open(os.path.join(OUT, "timeline.json"), "w",
                              encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"→ {os.path.join(OUT, 'timeline.json')}")
    inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
