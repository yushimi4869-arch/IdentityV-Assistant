"""截图工具：抓一帧 + 可选坐标网格 / 裁剪放大，供人工标定点位用。

标定点位的标准姿势（避免估算坐标差 40-80px 点错）：
    python tools/snap.py --grid                # 全屏 + 80px 网格标尺
    python tools/snap.py --box 300,540,900,700 --zoom 3   # 局部放大 3 倍看细节

坐标一律是**截图绝对像素**（横向分辨率即 MuMu 分辨率），可直接喂 input。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import capture, vision          # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default="snap.png")
    ap.add_argument("--grid", action="store_true", help="叠加坐标网格")
    ap.add_argument("--step", type=int, default=80)
    ap.add_argument("--box", default=None, help="裁剪区域 x1,y1,x2,y2")
    ap.add_argument("--zoom", type=float, default=3.0)
    ap.add_argument("--frames", type=int, default=1, help=">1 时顺便统计帧率")
    ap.add_argument("--emu", default=capture.DEFAULT_EMU_ROOT)
    ap.add_argument("--inst", type=int, default=0)
    args = ap.parse_args()

    cap = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"分辨率 {cap.width}x{cap.height}  (DLL: {os.path.basename(cap.dll_path)})")

        if args.frames > 1:
            for _ in range(5):
                cap.grab()
            for _ in range(args.frames):
                cap.grab()
            s = cap.stats()
            print(f"帧率统计：{s['avg_ms']:.2f}ms/帧 = {s['fps']:.1f} FPS "
                  f"(中位 {s['med_ms']:.2f}, P95 {s['p95_ms']:.2f})")

        img = cap.grab()
        if args.box:
            x1, y1, x2, y2 = (int(v) for v in args.box.split(","))
            img = vision.zoom(img, (x1, y1, x2, y2), args.zoom)
            print(f"裁剪 ({x1},{y1})-({x2},{y2}) 放大 {args.zoom}x -> {img.shape[1]}x{img.shape[0]}")
        elif args.grid:
            img = vision.draw_grid(img, step=args.step)

        p = vision.save_png(args.out, img)
        print(f"已保存: {os.path.abspath(p)}")
        return 0
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        if cap:
            cap.close()


if __name__ == "__main__":
    sys.exit(main())
