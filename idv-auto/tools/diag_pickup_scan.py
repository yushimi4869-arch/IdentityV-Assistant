# -*- coding: utf-8 -*-
"""扫一批局内帧：有多少帧真的开着「可拾取」面板。**只读、只打印。**

为什么要它（2026-10-01，室内零产出排查）：
    第 10 局 `frame_00034.png`（10:06:36）里角色**正前方就是一件可拾取物**：
        「可拾取」面板｜旧衣架 x1｜价值 **1200**｜按 F 拾取 / H 拾取全部
    而同一秒的日志是：
        [10:06:37] [FSM] -> Loot
        [10:06:38] [Loot] 「可拾取」面板开着 → 不碰箱子（面板右侧那格 F 徽章会被误检成箱子）
        [10:06:39] [Explore] 背包价值 0（峰值 0）
    ⇒ **脚本识别出了"我面前有东西"，却把它当成"护栏"，没有任何人按 F。**
      角色走了，物品留在原地，背包价值恒为 0。

本脚本量化这个机会：逐帧跑 `hud.PickupReader`，数出
    · 有多少帧面板真的开着（= 有多少次"站在可拾取物前"的机会）
    · 每次机会持续多久（帧数 × 采样间隔）
    · 面板里读到什么文本（物品名/价值，用来估产出潜力）

⚠️ OCR 在 CPU 上 ~127ms/帧 ⇒ 68 帧约 9 秒。

用法：
    python tools/diag_pickup_scan.py logs/_f10_frames
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture  # noqa: E402
from core import hud      # noqa: E402


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "logs/_f10_frames"
    step = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    files = sorted(f for f in os.listdir(d) if f.lower().endswith(".png"))[::step]
    if not files:
        print("没有帧:", d)
        return 1

    r = hud.PickupReader()
    hits = []
    t0 = time.perf_counter()
    for i, f in enumerate(files):
        img = capture.imread_true(os.path.join(d, f))
        try:
            res = r.read(img)
        except Exception as e:
            print("!! OCR 失败 %s: %s" % (f, e))
            continue
        found = bool(res["found"])
        print("%-18s %s  keys=%s  texts=%s"
              % (f, "★面板开着" if found else "        ", res["keys"],
                 [t for t in res["texts"] if t.strip()][:6]))
        if found:
            hits.append((f, res["keys"], res["texts"]))
        if (i + 1) % 20 == 0:
            print("   …已扫 %d/%d 帧（%.0fs）" % (i + 1, len(files),
                                                time.perf_counter() - t0))

    print("\n" + "=" * 74)
    print("汇总")
    print("=" * 74)
    print("扫描 %d 帧，耗时 %.1fs" % (len(files), time.perf_counter() - t0))
    print("**面板开着的帧数 = %d / %d（%.0f%%）**"
          % (len(hits), len(files), 100.0 * len(hits) / max(1, len(files))))
    if hits:
        print("\n面板开着的那几帧：")
        for f, keys, texts in hits:
            print("  %-18s keys=%s" % (f, keys))
            print("      texts=%s" % [t for t in texts if t.strip()])
        print("\n⇒ 每一帧都是**一次「站在可拾取物前」的机会**。"
              "当前代码在这些帧上**一步都没做**（只把它当护栏）。")
    else:
        print("（这批帧里没有面板——说明机会在别的时段，或采样漏掉了）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
