# -*- coding: utf-8 -*-
"""按 G 开图后做**时间序列**抓帧，看地图是什么时候画完的、会不会还在变。

背景（2026-09-29）：曾怀疑「`open_wait=0.8s` 抓到的是加载中快照」。
实测结论：**t=0.3s 起地图面板内就逐像素静止**（平均差 0.00 / 最大 0），
0.8s 足够。所以「读不到 player」与"抓太早"无关 —— 真因是**角色还没进关卡**。

判据：按 G 之后在 t=0.3/0.6/1.0/1.5/2.2/3.0s 各抓一帧 → 相邻帧差分 + 每帧跑 MapReader。
      若后段帧之间仍有差异 ⇒ 地图在继续加载/动画；若后段完全静止 ⇒ 已画完。
只按 G（开关图）。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import capture, hud                # noqa: E402
from core import input as idv_input          # noqa: E402

TS = [0.3, 0.6, 1.0, 1.5, 2.2, 3.0]


def main():
    outdir = os.path.join(config.LOG_DIR, "nav_series")
    os.makedirs(outdir, exist_ok=True)
    nav = getattr(config, "NAV", {}) or {}
    key = nav.get("open_key", "g")

    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    reader = hud.MapReader()
    x0, y0, x1, y1 = hud.MAP_PANEL

    try:
        inp.key_tap(key)
        t0 = time.perf_counter()
        frames = []
        for t in TS:
            while time.perf_counter() - t0 < t:
                time.sleep(0.01)
            f = cap.grab().copy()
            frames.append(f)
            d = reader.read(f)
            ok, buf = cv2.imencode(".png", f)
            if ok:
                buf.tofile(os.path.join(outdir, "t%03d.png" % int(t * 100)))
            print("t=%.2fs 闸=%s player=%s 宝箱=%d"
                  % (t, d.get("found"), d.get("player") and d["player"]["center"],
                     len(d.get("chests") or [])))
        inp.key_tap(key)

        print("\n---- 相邻帧差分（全图 / MAP_PANEL内）----")
        for i in range(1, len(frames)):
            da = cv2.absdiff(frames[i - 1], frames[i])
            pa = cv2.absdiff(frames[i - 1][y0:y1, x0:x1], frames[i][y0:y1, x0:x1])
            print("t%.2f→t%.2f  全图 平均%.2f 最大%d  ｜ 面板内 平均%.2f 最大%d"
                  % (TS[i - 1], TS[i], da.mean(), da.max(), pa.mean(), pa.max()))
        # 末两帧（应该都画完了）
        da = cv2.absdiff(frames[-2], frames[-1])
        print("\n末段(t%.1f→t%.1f) 全图 平均%.2f 最大%d  → 接近 0 说明已画完"
              % (TS[-2], TS[-1], da.mean(), da.max()))
    finally:
        try:
            cap.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
