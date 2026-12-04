# -*- coding: utf-8 -*-
"""移动层探针：用**真实的 `KeyMotion`** 发一次移动，看画面是否整体位移。

与 `key_probe.py` 的分工：
    · `key_probe.py`  —— 测**通道**（IPC 键盘事件有没有经过 MuMu 键位映射）。
    · 本工具         —— 测**层**（状态机真正走的是 `core/motion.py::KeyMotion`，
      它自己维护"当前按着哪些键"的状态、只在键集合变化时发事件）。
      通道通 ≠ 层通：层里那套 `_held` 记账错了（漏发 up、重复 down）照样会卡键。

为什么必须"真机 + 看画面"，而不是单测 `move()` 返回值：
    `move()` 返回 True 只说明"键集合变了"，**不代表游戏里角色真在走**。
    唯一硬证据是**画面整体位移**（相机跟着人平移 → 大范围像素变化）。

原理：截 before → `KeyMotion.move(forward=1)` 按住 → **边走边连截** mid 帧 →
      `KeyMotion.stop()` → 截 after。逐帧算"变化像素占比"与变化区包围盒。
      · 位移 → 占比大（相机平移，拿静态场景实测常 >40%），且 mid 帧之间也在变。
      · 没走 → 占比 ~0（只有 UI 呼吸/倒计时那点零星变化）。

⚠️ 本工具**会发出真实输入、角色会真的走动**。
   灰度 observe 阶段（D006：零输入）下**不要跑**，需主人明确同意。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/motion_probe.py --inst 2 --dry              # 只截不动（随时可跑）
    $PY tools/motion_probe.py --inst 2 --forward 1 --hold 1.0
    $PY tools/motion_probe.py --inst 2 --strafe -1 --hold 0.6
    $PY tools/motion_probe.py --inst 2 --forward 1 --run --hold 1.0

退出码：0 = 画面发生位移（层通）；2 = 画面几乎没变（层可能不通）；1 = 出错。
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                       # noqa: E402
from core import capture, input as idv_input, motion, vision        # noqa: E402


def diff_score(a, b, thr=25):
    d = cv2.absdiff(a, b).max(axis=2)
    m = d > thr
    return float(m.mean()), m


def _save(d, name, img):
    try:
        vision.save_png(os.path.join(d, name), img)
    except Exception:
        cv2.imencode(".png", img)[1].tofile(os.path.join(d, name))


def main():
    ap = argparse.ArgumentParser(description="KeyMotion 移动层探针")
    ap.add_argument("--forward", type=int, default=1, help="+1 前进(w) / -1 后退(s) / 0 不动")
    ap.add_argument("--strafe", type=int, default=0, help="+1 右移(d) / -1 左移(a) / 0 不动")
    ap.add_argument("--run", action="store_true", help="同时按住 shift 奔跑")
    ap.add_argument("--hold", type=float, default=1.0, help="按住秒数")
    ap.add_argument("--mid", type=int, default=3, help="按住期间额外连截几帧（看位移是否连续）")
    ap.add_argument("--dry", action="store_true", help="只截 before，不发输入")
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--out", default="logs/motionprobe")
    args = ap.parse_args()

    out = os.path.join(ROOT, args.out)
    os.makedirs(out, exist_ok=True)

    cap = inp = None
    m = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"实例 {args.inst}  分辨率 {cap.width}x{cap.height}")
        print(f"色彩空间指纹: {capture.stamp_color_space(cap.grab()) or 'None（无 HUD/大厅）'}")

        before = cap.grab()
        _save(out, "before.png", before)

        if args.dry:
            print("--dry：不发输入，结束。")
            return 0

        inp = idv_input.IpcInput(cap)
        m = motion.KeyMotion.from_config(inp, config.MOTION)
        print(f"KeyMotion keys_ready={m.keys_ready} turn_ready={m.turn_ready}")

        print(f"发移动意图 forward={args.forward} strafe={args.strafe} run={args.run}，"
              f"按住 {args.hold}s（期间连截 {args.mid} 帧）")
        t0 = time.perf_counter()
        changed = m.move(forward=args.forward, strafe=args.strafe, run=args.run)
        print(f"  move() 改了按键状态: {changed}  → 现在按着: {sorted(m.held)}"
              f"  is_moving={m.is_moving}")

        mids = []
        for i in range(max(1, args.mid)):
            time.sleep(max(0.0, (args.hold / max(1, args.mid)) - 0.02))
            f = cap.grab()
            mids.append(f)
            _save(out, f"mid{i}.png", f)
        # 补足到 hold（上面的 sleep 已大致覆盖）
        rest = args.hold - (time.perf_counter() - t0)
        if rest > 0:
            time.sleep(rest)

        m.stop()
        print(f"  stop() → 现在按着: {sorted(m.held)}  is_moving={m.is_moving}")
        time.sleep(0.25)                       # 让游戏把"松键"渲染出来
        after = cap.grab()
        _save(out, "after.png", after)

        # ---- 判读 ----
        s_ba, mask_ba = diff_score(before, after)
        print(f"\n[before → after] 变化像素占比: {s_ba * 100:.2f}%")
        if s_ba > 0.005:
            ys, xs = np.where(mask_ba)
            print(f"  变化区域: x {xs.min()}-{xs.max()}, y {ys.min()}-{ys.max()}")
        _save(out, "diff_ba.png",
              np.stack([(mask_ba * 255).astype(np.uint8)] * 3, axis=2))

        # 走动过程中的连续性（mid 帧两两比较）
        seq = [before] + mids + [after]
        steps = [diff_score(seq[i], seq[i + 1])[0] for i in range(len(seq) - 1)]
        print("  逐帧变化: " + " ".join(f"{v * 100:.1f}%" for v in steps))

        moved = s_ba > 0.02 or max(steps) > 0.05
        print()
        if moved:
            print("=> **层通 ✔**：画面发生大范围位移 —— KeyMotion 发的长按真的让角色走了。")
            print("   把这结果落进 READY['motion'] 的晋级依据（配合主人目视确认角色在走）。")
            return 0
        print("=> 画面几乎没变。**别急着说层坏了**，两种可能：")
        print("   (a) 当前界面按 WASD 本来就不动（大厅 / 结算 / 过场）；")
        print("   (b) 角色前面正好是墙，1s 内位移极小。")
        print("   → 站到空地上、确认在局内再跑一次；仍为 0 才怀疑通道/层。")
        return 2
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        # ★ 无论如何都要松手：键盘是有状态的，漏了 up 角色会一直走
        if m is not None:
            try:
                m.stop()
            except Exception:
                pass
        if inp is not None:
            try:
                inp.close()
            except Exception:
                pass
        if cap is not None:
            cap.close()
        print(f"前后图/中间帧/差异图 -> {os.path.relpath(out, ROOT)}/")


if __name__ == "__main__":
    sys.exit(main())
