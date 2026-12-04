"""主循环 tick 频率探针 —— `GUIDE_DEBOUNCE` 用帧做单位时必须钉住的那个数。

为什么需要它：`config.GUIDE_DEBOUNCE` 的窗口是**帧数**，而现象（指引线闪断）是
**物理时间**。换算系数就是主循环频率 `1 / (每 tick 耗时)`。这个数不是恒定的 ——
它由**感知成本**决定（`ctx.perceive()` 的 `guides` 检测 ≈37ms，是大头）。

做法：拿真机帧离线跑「一个 tick 真正会碰的那几路感知」，量每 tick 毫秒数。
      **不连模拟器、不发输入。**

⚠️ 只有在**局内**（HUD 亮）这个数才稳定：`Context.poll_settle` 的预筛会因 HUD 不亮
   而触发整屏 OCR（≈1.7s），在**大厅/结算**会把 tick 拖到秒级。局内 HUD 亮 → 不跑 OCR。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_tick_rate.py --pics logs/trial/in2 logs/trial/post
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                    # noqa: E402
from core.percept import Perception              # noqa: E402


def load(path):
    if os.path.isdir(path):
        path = os.path.join(path, "before.png")
    if not os.path.exists(path):
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pics", nargs="+", default=["logs/trial/in2", "logs/trial/post"],
                    help="帧文件或含 before.png 的目录")
    ap.add_argument("--n", type=int, default=20, help="每帧重复测几次取平均")
    a = ap.parse_args()

    cfg = dict(guide_debounce=config.GUIDE_DEBOUNCE)
    print(f"LOOP_TICK = {config.LOOP_TICK*1000:.0f} ms "
          f"（主循环的下限，实际 = max(LOOP_TICK, 每 tick 感知耗时)）")
    for spec in a.pics:
        img = load(spec)
        if img is None:
            print(f"  {spec}: 读不到，跳过")
            continue
        t0 = time.perf_counter()
        for _ in range(a.n):
            p = Perception(img, cfg)
            p.guides         # FollowLine / Explore 每 tick 都读
            p.threats        # Explore 每 tick 都读
            p.hud_bright     # poll_settle 的廉价预筛每 tick 都读
        dt = (time.perf_counter() - t0) / a.n
        print(f"  {spec:22s} 每 tick {dt*1000:6.1f} ms → {1/dt:5.1f} Hz"
              f"  （1 帧 = {dt*1000:.0f} ms）")
    print("\n⇒ 用这个数把 `GUIDE_DEBOUNCE` 的窗口从秒换算成帧：帧数 = 秒 × Hz。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
