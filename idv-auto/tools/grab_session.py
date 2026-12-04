# -*- coding: utf-8 -*-
"""**协作抓帧**：按固定间隔连拍并落盘，供人工操作角色时采集配准样本。

═══ 用途（2026-10-02 B 班，配准标定用）═══
人类操作角色（走位 / 开关地图），本脚本只**被动连拍存档**：
  · 不发任何输入（不碰游戏）—— 零风险；
  · 带 `--grep` 时顺手统计"这一帧是不是地图帧"（跑 MapReader 闸），
    便于抓完就知道采到多少张有用的；
  · 落盘用 `np.tofile/imencode`（中文路径安全）。

用法：
    # 连拍 120 秒、每 0.5 秒一张，存到指定目录
    python tools/grab_session.py --sec 120 --every 0.5 --out logs/calib_20261002

    # 只存"地图帧"（省盘），并打一张统计
    python tools/grab_session.py --sec 60 --every 0.4 --out logs/calib_x --only-map
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2

from core import capture, hud


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--sec", type=float, default=120.0, help="采集时长（秒）")
    ap.add_argument("--every", type=float, default=0.5, help="采样间隔（秒）")
    ap.add_argument("--inst", type=int, default=2, help="MuMu 实例号（本项目用 2）")
    ap.add_argument("--emu", default=capture.DEFAULT_EMU_ROOT)
    ap.add_argument("--only-map", action="store_true",
                    help="只保存判定为「地图 UI 开着」的帧（省盘）")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    mr = hud.MapReader()
    cap = None
    n_all = n_saved = 0
    t_end = time.time() + args.sec
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        print(f"分辨率 {cap.width}x{cap.height}  实例 {args.inst}")
        print(f"采集 {args.sec:.0f}s，间隔 {args.every}s → {args.out}")
        print("（本脚本**不发任何输入**，请直接操作游戏）\n")
        while time.time() < t_end:
            t0 = time.time()
            img = cap.grab()
            n_all += 1
            is_map = mr.is_open(img)
            if args.only_map and not is_map:
                pass
            else:
                name = time.strftime("%H%M%S") + f"_{int(t0 * 1000) % 1000:03d}.png"
                p = os.path.join(args.out, name)
                cv2.imencode(".png", img)[1].tofile(p)
                n_saved += 1
            if n_all % 10 == 0:
                el = t_end - time.time()
                print(f"\r  已采 {n_all} 帧 / 存 {n_saved} 张  地图帧 {is_map}  剩 {el:5.0f}s",
                      end="", flush=True)
            dt = t0 + args.every - time.time()
            if dt > 0:
                time.sleep(dt)
        print()
        print(f"\n完成：共采 {n_all} 帧，落盘 {n_saved} 张 → {os.path.abspath(args.out)}")
        return 0
    except Exception as e:
        print(f"\n[FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        if cap:
            cap.close()


if __name__ == "__main__":
    sys.exit(main())
