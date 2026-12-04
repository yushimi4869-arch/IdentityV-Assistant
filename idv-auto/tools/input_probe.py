"""输入通道探针：验证 IPC 触摸是否真的生效，并**校准坐标映射**。

原理：截图 → 发一次真实触摸 → 再截图 → 比较差异。
    - 差异明显  → 通道生效，且从落点位置可反推坐标映射是否正确
    - 差异为零  → 通道没生效（别急着怀疑游戏，先怀疑通道）
    ⚠️ 必须对比"变化区域"，否则会把"没生效"误判成"生效了但游戏没反应"

安全用法：先在**空白区域**试（桌面空白/标题栏），别在图标上试。

    # 只看不发输入
    python tools/input_probe.py --dry
    # 从 (1000,360) 拖到 (200,360)（横向滑页，可逆）
    python tools/input_probe.py --x1 1000 --y1 360 --x2 200 --y2 360
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, input as idv_input, vision    # noqa: E402


def diff_score(a, b):
    d = cv2.absdiff(a, b).max(axis=2)
    m = d > 25
    return float(m.mean()), m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--x1", type=int, default=1000)
    ap.add_argument("--y1", type=int, default=360)
    ap.add_argument("--x2", type=int, default=200)
    ap.add_argument("--y2", type=int, default=360)
    ap.add_argument("--transform", default="direct", choices=["direct", "rotate"])
    ap.add_argument("--dry", action="store_true", help="只截图，不发输入")
    ap.add_argument("--wait", type=float, default=0.45)
    ap.add_argument("--emu", default=capture.DEFAULT_EMU_ROOT)
    ap.add_argument("--inst", type=int, default=0)
    args = ap.parse_args()

    cap = None
    inp = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"分辨率 {cap.width}x{cap.height}")

        has_ipc_input = hasattr(cap.lib, "nemu_input_event_touch_down")
        print(f"IPC 触摸接口: {'存在' if has_ipc_input else '缺失'}")

        before = cap.grab()
        vision.save_png("probe_before.png", before)
        print("已存 before -> probe_before.png")

        if args.dry:
            print("--dry：不发送输入，结束。")
            return 0

        if not has_ipc_input:
            print("[FAIL] DLL 无触摸接口，只能走 minitouch")
            return 1

        inp = idv_input.IpcInput(cap, transform=args.transform)
        print(f"发送拖动 ({args.x1},{args.y1}) -> ({args.x2},{args.y2})  transform={args.transform}")
        t0 = time.perf_counter()
        inp.drag((args.x1, args.y1), (args.x2, args.y2), human=False)
        print(f"输入耗时 {(time.perf_counter() - t0) * 1000:.0f}ms")

        time.sleep(args.wait)
        after = cap.grab()
        vision.save_png("probe_after.png", after)

        score, mask = diff_score(before, after)
        print(f"\n变化像素占比: {score * 100:.2f}%")
        if score > 0.005:
            ys, xs = np.where(mask)
            print(f"变化区域: x {xs.min()}-{xs.max()}, y {ys.min()}-{ys.max()}")
            print("=> 通道生效 ✔（且该操作确实产生了画面变化）")
        else:
            print("=> 画面无变化。两种可能，无法仅凭像素区分：")
            print("   (a) 输入没送达 —— 换一个「必然改变画面」的目标重试（如下拉通知栏）")
            print("   (b) 输入送达了，但这个操作本就不该改变画面（点空白/已收起状态再收一次）")
            print("   ⚠️ 别把 (b) 误判成 (a) —— 故意挑一个一定会变的动作做验证。")
        vision.save_png("probe_diff.png",
                        np.stack([(mask * 255).astype(np.uint8)] * 3, axis=2))
        print("差异图 -> probe_diff.png")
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
