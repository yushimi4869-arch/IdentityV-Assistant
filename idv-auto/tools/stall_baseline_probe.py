# -*- coding: utf-8 -*-
"""僵死看门狗的**阈值标定**探针（`core/watchdog.StallWatchdog`）。

背景（2026-09-29 真机发现）：
    真机跑了 420s，角色**贴着墙/植被 6 分钟**，看门狗却**一次都没触发**。
    离线复算：脚本已退出、一根键都没按（角色**完全静止**），画面帧差却是
    **4.1 ~ 6.8**，而 `th=2.2` ⇒ 看门狗永远判"画面在动"。
    噪声源 = **树叶/植被摆动 + 待机动画 + 镜头微晃**（不是角色移动）。
    而 `th=2.2` 当初是拿"纯色测试帧"离线定的（`np.zeros` 那种），**不是真机噪声基线**。

本工具干一件事：**现场采两组样本**，把"静止"与"在走"的帧差分布打出来，
    让阈值取在**空档**里（而不是拍脑袋）。

用法（游戏须在**局内**、且角色**当前没被脚本控制**）：
    python tools/stall_baseline_probe.py                # 只采"静止"组（安全，零输入）
    python tools/stall_baseline_probe.py --walk         # 再采一组"前进中"（**真的会走 3 秒**）

输出：逐帧的 ① 64x48 灰度均值差（看门狗当前度规）② 变化像素占比（备选度规）
      并把帧存到 `logs/stall_probe/`。
"""

import argparse
import os
import sys
import time

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import config                                   # noqa: E402
from core import capture                        # noqa: E402
from core import watchdog as wd                 # noqa: E402
import core.input as idv_input                  # noqa: E402
import core.motion as mo                        # noqa: E402
from core import vision                         # noqa: E402

OUT = os.path.join(_ROOT, "logs", "stall_probe")


def _small(frame, size):
    import cv2
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, size)


def measure(frames, size=(64, 48)):
    """逐对帧算两种度规，返回列表。"""
    out = []
    prev = None
    for i, f in enumerate(frames):
        s = _small(f, size)
        if prev is not None:
            d = np.abs(s.astype(np.int16) - prev.astype(np.int16))
            out.append({"pair": (i - 1, i),
                        "mean": float(d.mean()),          # ← 看门狗当前用的度规
                        "p95": float(np.percentile(d, 95)),
                        "frac20": float((d > 20).mean()),  # ← 备选：变化像素占比
                        "frac40": float((d > 40).mean())})
        prev = s
    return out


def grab_series(cap, n, gap, walk=False, inp=None, motion=None):
    frames = []
    if walk and motion is not None:
        motion.move(forward=1)
    try:
        for i in range(n):
            f = cap.grab()
            if f is None:
                print("  ⚠️ 第 %d 帧抓失败" % i)
            frames.append(f)
            time.sleep(gap)
    finally:
        if walk and motion is not None:
            motion.stop()
    return [f for f in frames if f is not None]


def report(tag, rows):
    print("\n==== %s ====" % tag)
    if not rows:
        print("  （无样本）")
        return
    ms = [r["mean"] for r in rows]
    print("  均值差(看门狗度规) : min %.2f  中位 %.2f  max %.2f"
          % (min(ms), sorted(ms)[len(ms) // 2], max(ms)))
    print("  p95 像素差         : min %.1f  中位 %.1f  max %.1f"
          % (min(r["p95"] for r in rows), sorted(r["p95"] for r in rows)[len(rows) // 2],
             max(r["p95"] for r in rows)))
    print("  像素差>20 的占比   : min %.4f  中位 %.4f  max %.4f"
          % (min(r["frac20"] for r in rows), sorted(r["frac20"] for r in rows)[len(rows) // 2],
             max(r["frac20"] for r in rows)))
    print("  像素差>40 的占比   : min %.4f  中位 %.4f  max %.4f"
          % (min(r["frac40"] for r in rows), sorted(r["frac40"] for r in rows)[len(rows) // 2],
             max(r["frac40"] for r in rows)))


def replay(args):
    """用**已存**的 still_*/walk_* 帧回放当前 `config.STALL`，看判据还对不对。

    为什么要有这一步（项目纪律）：**改完阈值必须拿实拍帧回放**——
    "合成帧过了"不等于"真机帧过了"（本项目已经栽过好几次）。
    """
    import glob
    import cv2
    from core import watchdog as wdmod

    cfg = dict(getattr(config, "STALL", {}) or {})
    print("回放 config.STALL = %s" % cfg)
    # ⚠️ 时间轴必须**按采集间隔**推进：帧是每 0.7s 采一张的。
    #    推快了等于"参照帧老化得比真实更快"→ 静止组会被判成在动（第一版就这么假红）。
    for tag, expect in (("still", True), ("walk", False)):
        fs = sorted(glob.glob(os.path.join(OUT, "%s_*.png" % tag)))
        if len(fs) < 2:
            print("  %s：样本不足（%d），先不带 --replay 采一组" % (tag, len(fs)))
            continue
        w = wdmod.StallWatchdog(**cfg)
        w.reset()
        fires = 0
        t = 0.0
        for i, p in enumerate(fs):
            b = np.fromfile(p, dtype=np.uint8)
            img = cv2.imdecode(b, cv2.IMREAD_COLOR)
            if img is None:
                continue
            if w.tick(img, t):
                fires += 1
            t += args.gap
        ok = "✔" if bool(fires) == expect else "✘"
        print("  %-6s %d 帧（%.1fs）→ 触发 %d 次（期望 %s）%s  last_diff=%.4f"
              % (tag, len(fs), len(fs) * args.gap, fires,
                 "触发" if expect else "不触发", ok,
                 w.last_diff if w.last_diff is not None else -1.0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8, help="每组采几帧")
    ap.add_argument("--gap", type=float, default=0.7, help="帧间隔（秒）")
    ap.add_argument("--walk", action="store_true", help="额外采一组『按住 W 前进』")
    ap.add_argument("--replay", action="store_true",
                    help="不连模拟器：用已存的帧回放当前 config.STALL（改完阈值必做）")
    args = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    if args.replay:
        replay(args)
        return

    os.makedirs(config.LOG_DIR, exist_ok=True)
    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    print("采集: %s %dx%d" % (type(cap).__name__, cap.width, cap.height))

    still = grab_series(cap, args.n, args.gap)
    for i, f in enumerate(still):
        vision.save_png(os.path.join(OUT, "still_%02d.png" % i), f)
    report("静止（零输入）", measure(still))

    if args.walk:
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)
        motion = mo.KeyMotion.from_config(inp, config.MOTION)
        print("\n前进组：按住 W %d 帧（%.1fs）…" % (args.n, args.n * args.gap))
        mv = grab_series(cap, args.n, args.gap, walk=True, motion=motion)
        for i, f in enumerate(mv):
            vision.save_png(os.path.join(OUT, "walk_%02d.png" % i), f)
        report("前进中（按住 W）", measure(mv))

    print("\n阈值应取在两组之间的**空档**里；看门狗当前 th=%.2f"
          % wd.StallWatchdog().th)
    print("帧已存到 %s" % OUT)


if __name__ == "__main__":
    main()
