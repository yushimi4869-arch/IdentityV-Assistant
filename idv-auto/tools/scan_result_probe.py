# -*- coding: utf-8 -*-
"""决定性对照实验：**「总价值：」到底是扫描结果读数，还是一直在的 HUD？**

背景（2026-10-01 真机第一次跑 `tools/scan_probe.py` 得到的反直觉结果）：
    · 38/38 帧"闸开"，且**每帧**都读到 `「旧衣架」×6 + 「总价值：」×1`
    · 我们的词表把「旧衣架」判"未命中"（词表里没有"衣架"），
      又把「总价值：」判"否决词"（否决词表里有"价值"）⇒ **全判否决**
    · 但同一批帧里，第 1 帧的画面**肉眼可见**「旧衣架 1200」标签
      ⇒ **扫描是真的成功了，是判定逻辑错了**

两个必须现在分清的问题（**离线样本永远分不清**）：
    Q1. 「总价值：N」是**按下 Q 才出现**（⇒ 可当"扫描已生效"的正面信号），
        还是**一直在**的 HUD（⇒ 完全不能用，甚至是干扰源）？
    Q2. 扫描标签（「旧衣架」那块白蓝字）**持续多久**？按一次 Q 之后，
        1 秒后还在吗？3 秒后还在吗？（决定检测窗口该多长）

做法：**完全不按键**采 3 秒作 A 组，再按一次 Q 采 5 秒作 B 组，
逐帧分别 OCR **世界区** 与 **底部 HUD 带**，对比两组里两个区域各自读到了什么。
A 组出现的东西 = 环境自带；只有 B 组出现的东西 = 扫描产生。

用法：
    python tools/scan_result_probe.py                 # 默认 A 3s + B 5s
    python tools/scan_result_probe.py --a 4 --b 6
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

OUT = os.path.join(config.LOG_DIR, "scan", "result_probe")

# 世界区（**排除底部 HUD**）：真机实测「总价值」在 y≈830~865，
# 所以下界取 820 把它切出去 —— 两个区域必须分开 OCR 才能分清 Q1。
WORLD = (300, 150, 1700, 820)
HUD_TOP, HUD_BOT = 820, 900          # 底部「总价值 / 体力条」带
OCR_PAD = 60                          # 汇总文本用：把世界区整体缩到 OCR 友好的尺寸


def imwrite_u(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def ocr_region(ocr, img, box, scale):
    x0, y0, x1, y1 = box
    c = np.ascontiguousarray(img[y0:y1, x0:x1])
    if c.size == 0:
        return [], 0.0
    if scale != 1:
        c = cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    t = time.perf_counter()
    res, _ = ocr(c)
    return [z for _, z, _ in (res or [])], (time.perf_counter() - t) * 1000


def main():
    ap = argparse.ArgumentParser(description="Q 扫描「总价值」归属对照实验")
    ap.add_argument("--a", type=float, default=3.0, help="A 组（不按键）时长")
    ap.add_argument("--b", type=float, default=5.0, help="B 组（按一次 Q 后）时长")
    ap.add_argument("--hz", type=float, default=2.0, help="采样频率")
    ap.add_argument("--scale", type=float, default=2.0,
                    help="世界区 OCR 放大倍数（小块白蓝字要放大才认得出）")
    ap.add_argument("--instance", type=int, default=None)
    ap.add_argument("--save", action="store_true")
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

    def sample(tag, n_sec):
        dt = 1.0 / args.hz
        out, t0 = [], time.perf_counter()
        while time.perf_counter() - t0 < n_sec:
            img = cap.grab()
            w, wms = ocr_region(ocr, img, WORLD, args.scale)
            h, hms = ocr_region(ocr, img, (0, HUD_TOP, 1920, HUD_BOT), 2)
            t = time.perf_counter() - t0
            out.append(dict(t=round(t, 2), world=w, hud=h,
                            ms=round(wms + hms, 1)))
            print(f"   [{tag} {t:5.2f}s] 世界区 {w}  ｜ 底部 {h}")
            # 汇总用：全 ROI 一次 OCR（含两侧），看整体
            time.sleep(dt)
        return out

    print("=" * 100)
    print(f"★ A 组：**不按任何键**，采 {args.a:.0f}s —— 这组读到的东西 = 环境自带")
    print("=" * 100)
    A = sample("A无键", args.a)

    print()
    print("=" * 100)
    print(f"★ B 组：**按一次 Q**，紧接采 {args.b:.0f}s —— 只有这组出现的东西 = 扫描产生")
    print("=" * 100)
    inp.key_tap("q")
    B = sample("B按Q", args.b)

    # ── 判定 ────────────────────────────────────────────────────────
    def bag(rows, key):
        c = {}
        for r in rows:
            for t in r[key]:
                c[t] = c.get(t, 0) + 1
        return c

    wa, ha = bag(A, "world"), bag(A, "hud")
    wb, hb = bag(B, "world"), bag(B, "hud")
    print("\n" + "=" * 100)
    print("【世界区】(y<820)")
    print(f"  A 组（不按键）读到：{wa if wa else '（空）'}")
    print(f"  B 组（按 Q 后）读到：{wb if wb else '（空）'}")
    only_b = {k: v for k, v in wb.items() if k not in wa}
    print(f"  ⇒ **只在按 Q 后出现**：{only_b if only_b else '（无）'}")
    print("\n【底部带】(y 820~900) —— 「总价值」在这里")
    print(f"  A 组（不按键）：{ha if ha else '（空）'}")
    print(f"  B 组（按 Q 后）：{hb if hb else '（空）'}")
    print(f"  ⇒ 结论：总价值『{'按 Q 才出现 ⇒ 可当扫描信号' if (hb and not ha) else ('两组都有 ⇒ 是常驻 HUD，不能当扫描信号' if ha and hb else '数据不足')}』")

    path = os.path.join(OUT, f"result_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(dict(args=vars(args), A=A, B=B), open(path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"\n→ {path}")
    inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
