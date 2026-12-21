# -*- coding: utf-8 -*-
"""键盘通道探针：验证 IPC 键盘事件是否生效（**走不走 MuMu 的键位映射**）。

背景（2026-09-27）：
    用户指出「MuMu 的第五人格键位和 PC 一样，按下 G 就能开地图，其他按钮同理」。
    查证后确认 DLL 里确实导出 `nemu_input_event_key_down/_up`，
    且键值是 **PC 扫描码**（esc=1, Q=16, G=34, Shift=42…）——
    **不是 Android keycode**，说明 MuMu 把它当"宿主键盘输入"处理，
    理论上会经过它自己的**键位映射**，等价于真人按键。

    如果这一点成立，整个动作层就不需要标定屏幕坐标了。
    **所以必须实测这一点，而不是靠推论。**

原理：截图 → 发一次真实按键 → 再截图 → 比较差异。
    · 差异明显 → 通道生效 ✔（例如按 G 开出地图）
    · 差异为零 → 两种可能，**不能只凭像素区分**：
        (a) 事件没生效（或游戏不认这个键）
        (b) 生效了但当前界面按这个键本来就没反应（比如大厅里按 G）
      → 所以**一定要挑一个当前界面必然有反应的键**再下结论。

⚠️ 本工具会**发出真实输入**。灰度 observe 阶段（D006：零输入）下不要跑，
   需要用户明确同意。这也正是"输入通道标定"该做的事，属 L1 范畴。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/key_probe.py --dry                 # 只截图，零输入（可随时跑）
    $PY tools/key_probe.py --key g               # 按一下 G（期望：打开地图）
    $PY tools/key_probe.py --key tab             # 按一下 Tab（期望：开背包）
    $PY tools/key_probe.py --key w --hold 1.0    # 按住 W 一秒（期望：角色前进）
    $PY tools/key_probe.py --combo shift,w       # 组合键
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                # noqa: E402
from core import capture, input as idv_input, vision         # noqa: E402


def diff_score(a, b):
    d = cv2.absdiff(a, b).max(axis=2)
    m = d > 25
    return float(m.mean()), m


def main():
    ap = argparse.ArgumentParser(description="IPC 键盘通道探针")
    ap.add_argument("--key", help="单键，如 g / tab / w")
    ap.add_argument("--combo", help="组合键，逗号分隔，如 shift,w")
    ap.add_argument("--tap", help="触摸点击，格式 x,y。用来验证"
                                  "「游戏里绑到鼠标左键的动作，能不能用触摸点击等效触发」")
    ap.add_argument("--hold", type=float, default=0.0,
                    help=">0 则按住该秒数（用 key_hold），否则按一下（key_tap）")
    ap.add_argument("--dry", action="store_true", help="只截图，不发输入")
    ap.add_argument("--wait", type=float, default=0.6, help="按键后等多久再截 after")
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--out", default="logs/keyprobe")
    args = ap.parse_args()

    out = os.path.join(ROOT, args.out)
    os.makedirs(out, exist_ok=True)
    cap = inp = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"实例 {args.inst}  分辨率 {cap.width}x{cap.height}")
        has_key = hasattr(cap.lib, "nemu_input_event_key_down")
        print(f"IPC 键盘接口: {'存在 ✔' if has_key else '缺失 ✘'}")
        if not has_key:
            print("该 DLL 没有键盘接口。")
            return 1

        before = cap.grab()
        vision.save_png(os.path.join(out, "before.png"), before)

        if args.dry or not (args.key or args.combo or args.tap):
            print("--dry（或未指定按键/点击）：不发输入，结束。")
            return 0

        inp = idv_input.IpcInput(cap)
        t0 = time.perf_counter()
        if args.tap:
            tx, ty = (int(v) for v in args.tap.split(","))
            print(f"触摸点击 ({tx},{ty})")
            inp.tap(tx, ty, human=False)
            label = f"tap{tx}x{ty}"
        elif args.combo:
            keys = [k.strip() for k in args.combo.split(",") if k.strip()]
            print(f"发送组合键 {keys}（按 {args.hold or 0.09}s）")
            inp.key_combo(*keys, hold_ms=int((args.hold or 0.09) * 1000))
            label = "+".join(keys)
        else:
            if args.hold > 0:
                print(f"按住 {args.key} {args.hold}s")
                inp.key_hold(args.key, args.hold)
            else:
                print(f"按一下 {args.key}")
                inp.key_tap(args.key, human=False)
            label = args.key
        print(f"输入耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")

        time.sleep(args.wait)
        after = cap.grab()
        vision.save_png(os.path.join(out, f"after_{label}.png"), after)

        score, mask = diff_score(before, after)
        print(f"\n变化像素占比: {score * 100:.2f}%")
        if score > 0.005:
            ys, xs = np.where(mask)
            print(f"变化区域: x {xs.min()}-{xs.max()}, y {ys.min()}-{ys.max()}")
            print("=> **通道生效 ✔**：按键确实让画面变了 —— 说明事件经过了键位映射。")
        else:
            print("=> 画面无变化。**不能就此断定通道坏了**，两种可能：")
            print("   (a) 事件没送达 / 游戏不认这个键")
            print("   (b) 送达了，但当前界面按这个键本来就没反应（例如大厅里按 G）")
            print("   → 换一个当前界面**必然有反应**的键重试（局内按 Tab 开背包最稳）。")
        vision.save_png(os.path.join(out, f"diff_{label}.png"),
                        np.stack([(mask * 255).astype(np.uint8)] * 3, axis=2))
        print(f"前后图与差异图 -> {os.path.relpath(out, ROOT)}/")
        return 0
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        if inp:
            inp.close()
        if cap:
            cap.close()


if __name__ == "__main__":
    sys.exit(main())
