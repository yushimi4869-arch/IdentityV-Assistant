# -*- coding: utf-8 -*-
"""全屏文本对照：按 Q 前 vs 后，把**屏幕上所有文字**逐帧打出来。

为什么还要做这一步（前面两个实验留下了两个必须消除的疑点）：

  疑点 1 **「总价值」是不是"扫描专属"？**
       `tools/scan_result_probe.py` 的 A/B 对照里，A 组（不按键）2 帧全空、
       B 组（按 Q 后）3 帧都读到「总价值：」⇒ 看起来是扫描专属。
       但 `tools/scan_ui_probe.py` 按 Q 的那一轮里，「总价值」只出现 **6/30**
       ⇒ 20% 到底反映"视野内有东西的比例"，还是"OCR 漏读"，没分清。

  疑点 2 **「总价值」会不会是"拾取面板"的一部分？**
       按 Q 的那一轮里同时读到了 `可拾取` / `H拾取全部` / `背包内道具数量已达上限`
       ⇒ 画面里混进了**拾取面板**。若拾取面板也写「总价值」，那本判据就有**结构性假阳**。

做法：**全屏** OCR（`OCR_FULLSCREEN`），逐帧打印全部文本。
     · A 组：不按任何键，采 n 帧 → 屏幕基线
     · B 组：按一次 Q，在各时刻采 → 只看比基线**多出来**的文本
   这样"总价值"归谁、以及它旁边还有什么（拾取面板特征词），一眼可判。

用法：
    python tools/scan_fulltext_probe.py --a 4 --b 8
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

OUT = os.path.join(config.LOG_DIR, "scan", "fulltext")

# 拾取面板特征词（用来判断"这一帧是否混进了拾取面板"）
PICKUP_KEYS = ("可拾取", "拾取全部", "H拾取", "背包内道具数量已达上限", "快捷替换")


def main():
    ap = argparse.ArgumentParser(description="按 Q 前后全屏文本对照")
    ap.add_argument("--a", type=float, default=4.0, help="A 组（不按键）秒数")
    ap.add_argument("--b", type=float, default=8.0, help="B 组（按一次 Q 后）秒数")
    ap.add_argument("--interval", type=float, default=1.2, help="采样间隔秒")
    ap.add_argument("--instance", type=int, default=None)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    os.makedirs(OUT, exist_ok=True)
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_FULLSCREEN)          # 全屏档

    def snap(tag, secs):
        out, t0 = [], time.perf_counter()
        while time.perf_counter() - t0 < secs:
            t = time.perf_counter() - t0
            img = cap.grab()
            ts = time.perf_counter()
            res, _ = ocr(np.ascontiguousarray(img))
            texts = [z for _, z, _ in (res or [])]
            ms = (time.perf_counter() - ts) * 1000
            pickup = [k for k in PICKUP_KEYS if k in " ".join(texts)]
            out.append(dict(t=round(t, 2), texts=texts, pickup=pickup, ms=round(ms)))
            print(f"[{tag} {t:5.2f}s] ({ms:4.0f}ms) 共{len(texts)}条 "
                  f"{'⚠拾取面板:' + str(pickup) if pickup else ''}")
            for z in texts:
                print(f"        · {z}")
            time.sleep(max(0.0, args.interval - (time.perf_counter() - t0 - t)))
        return out

    print("=" * 96)
    print(f"★ A 组：**不按任何键** {args.a:.0f}s —— 基线（屏幕上本来就有的）")
    print("=" * 96)
    A = snap("A基线", args.a)

    print()
    print("=" * 96)
    print(f"★ B 组：**按一次 Q** 后 {args.b:.0f}s —— 多出来的就是扫描产生的")
    print("=" * 96)
    inp.key_tap("q")
    B = snap("B按Q", args.b)

    print("\n" + "=" * 96)
    a_all = {z for r in A for z in r["texts"]}
    b_all = {z for r in B for z in r["texts"]}
    only_b = sorted(b_all - a_all)
    print(f"A 组（不按键）共 {len(a_all)} 种文本：{sorted(a_all)}")
    print(f"B 组（按 Q）  共 {len(b_all)} 种文本：{sorted(b_all)}")
    print(f"\n★ **只在按 Q 之后出现**（{len(only_b)} 种）：")
    for z in only_b:
        print(f"    · {z}")
    print("\n【归属判定】")
    print(f"  「总价值」在 A 组：{'出现' if any('总价值' in z for z in a_all) else '**没有**'}")
    print(f"  「总价值」在 B 组：{'出现' if any('总价值' in z for z in b_all) else '没有'}")
    has_pick = any(r["pickup"] for r in B)
    print(f"  B 组是否混入拾取面板：{'是 ⚠' if has_pick else '否'}")
    if any("总价值" in z for z in b_all) and not any("总价值" in z for z in a_all):
        print("  ⇒ **「总价值」是扫描专属信号，可作主判据**"
              f"（{'注意：本轮同时有拾取面板，需再验一次' if has_pick else '且本轮无拾取面板干扰，结论干净'}）")

    path = os.path.join(OUT, f"fulltext_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(dict(args=vars(args), A=A, B=B, only_b=only_b),
              open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {path}")
    inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
