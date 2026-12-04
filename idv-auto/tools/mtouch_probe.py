"""minitouch 转向标定探针 —— 定出「多小的位移还能被游戏认成**拖动**」。

★★ 为什么要它（2026-09-29 夜场 C 班）：
  IPC 那条路发的拖动**一律**被读成点击=挥刀（真机 attack_probe 实测 dx=13 与 dx=350
  都是挥刀、视角不转）。改走 minitouch 后**大位移确实能转**（真机 POC：400px 视角真的转了），
  但**小位移**仍是未知：
    · Android 的 click/drag 判定有 **touchSlop**（距离阈值）；
    · 跟线伺服每拍只发 **13px**（`TURN_PX_PER_CMD(120) × cmd(-0.11)`）——
      低于 slop 的话，它**还会是挥刀**，`config.TOUCH["min_step_px"]` 就得抬上去。
  ⇒ 这个探针在**局内**跑：同一 dx 发 N 次，抓前后帧 + 算变化，
    人看图判「视角转了」还是「只是挥了刀」。扫几个 dx 就能把阈值框出来。

判定提示（**别只看数字**）：本工具打印**整帧变化**与**边缘带变化**两个数 ——
  · 转向：**整帧大范围变**（背景换了），边缘带也会明显变；
  · 挥刀：主要动的是**画面中心的角色**，边缘带（贴边 15%）变化明显更小。
⚠️ 口径仅供参考，最终以**看图**为准（`--out` 会给 before/after 两张）。

用法（**必须在局内**，脚本收工后角色还在局内时跑）::

    $PY tools/mtouch_probe.py --dx 13  --repeat 6
    $PY tools/mtouch_probe.py --dx 60  --repeat 4
    $PY tools/mtouch_probe.py --dx 200 --repeat 2
    # 每个 dx 都会存 logs/mtprobe/dx<NN>_before.png / _after.png
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2                                                    # noqa: E402
import numpy as np                                            # noqa: E402

import config                                                 # noqa: E402
from core import capture, mtouch                              # noqa: E402

OUT_DIR = os.path.join("logs", "mtprobe")


def _diff_frac(a, b):
    """两帧的差异占比（灰度缩略图 absdiff > 12 的像素比例，%）。

    与 `tools/attack_probe.py` 同口径（同尺寸、同阈值），便于互相比较。
    """
    g1 = cv2.cvtColor(cv2.resize(a, (160, 90)), cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(cv2.resize(b, (160, 90)), cv2.COLOR_BGR2GRAY)
    d = cv2.absdiff(g1, g2)
    return float((d > 12).sum()) / d.size * 100.0


def _edge_frac(a, b):
    """**边缘带**的差异占比（贴边 15% 的框），用来区分"背景换了"与"只是角色在动"。"""
    h, w = a.shape[:2]
    bh, bw = int(h * 0.15), int(w * 0.15)
    mask = np.ones((h, w), bool)
    mask[bh:h - bh, bw:w - bw] = False          # 去掉中心 → 只留边缘
    g1 = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.int16)
    g2 = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.int16)
    d = np.abs(g1 - g2) > 12
    return float(d[mask].sum()) / float(mask.sum()) * 100.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dx", type=int, default=13,
                    help="水平位移（px）。13=跟线微调 / 60~120=扫描单步 / 200+=明确转向")
    ap.add_argument("--repeat", type=int, default=4, help="连发几次（同向；转向会累积）")
    ap.add_argument("--steps", type=int, default=4, help="每次拖动中间的 move 点数")
    ap.add_argument("--ms", type=int, default=None, help="每次拖动总时长；默认取 config.TOUCH")
    ap.add_argument("--anchor", default=None, help="拖动锚点 x,y；默认取 config.MOTION['turn_anchor']")
    ap.add_argument("--settle", type=float, default=0.45, help="发完后等画面稳定（秒）")
    ap.add_argument("--inst", type=int, default=None)
    ap.add_argument("--out", default=OUT_DIR)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.inst is None else args.inst
    tc = dict(getattr(config, "TOUCH", {}) or {})
    ms = args.ms if args.ms is not None else int(tc.get("swipe_ms", 250))
    anchor = args.anchor or config.MOTION.get("turn_anchor", (1400, 540))
    if isinstance(anchor, str):
        ax, ay = (int(v) for v in anchor.split(","))
    else:
        ax, ay = int(anchor[0]), int(anchor[1])

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    try:
        mt = mtouch.MiniTouch(adb=tc.get("adb"), serial=tc.get("serial"),
                              binary=tc.get("binary"), inst=inst,
                              port=int(tc.get("port", 1111)), log=print)
        if not mt.ensure_started():
            print("[FAIL] minitouch 起不来：%s" % mt.last_error)
            return 1

        print("实例 %d ｜ 拖动锚点 (%d,%d) ｜ dx=%d ×%d ｜ 每次 %dms/%d 点 ｜ 设备 %s"
              % (inst, ax, ay, args.dx, args.repeat, ms, args.steps, mt._dev_max))

        cap.grab()
        before = cap.grab()
        for i in range(args.repeat):
            mt.swipe((ax, ay), (ax + args.dx, ay), ms=ms, steps=args.steps)
            time.sleep(0.08)
        time.sleep(args.settle)
        for _ in range(3):                     # 丢掉过渡帧
            cap.grab()
        after = cap.grab()

        os.makedirs(args.out, exist_ok=True)
        tag = "dx%04d" % args.dx
        p1 = os.path.join(args.out, tag + "_before.png")
        p2 = os.path.join(args.out, tag + "_after.png")
        cv2.imwrite(p1, before)
        cv2.imwrite(p2, after)
        full = _diff_frac(before, after)
        edge = _edge_frac(before, after)

        print("\n===== 结果 =====")
        print("  整帧变化   %.2f%%" % full)
        print("  边缘带变化 %.2f%%   ← 转向会让它一起大；只挥刀时它明显更小" % edge)
        print("  边缘/整帧  %.2f" % (edge / full if full > 0.01 else 0.0))
        print("  存帧: %s / %s" % (p1, p2))
        print("\n  判定请**看图**：视角换了 = 转向成立；只是角色挥武器 = 仍被读成点击。")
        print("  扫法：13 → 30 → 60 → 120 → 200，哪个 dx 开始「边缘带也大」就是阈值。")
        return 0
    finally:
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
