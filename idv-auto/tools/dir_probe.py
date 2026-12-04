# -*- coding: utf-8 -*-
"""**真机四方向诊断**：分清「位移小是撞墙还是标记不跟手」+ 哪个方向能走。

━━ 为什么要有它 ━━
2026-10-04 用它一举推翻了「角色被挡」的假设：真机四方向各按 0.6s 都能走、
**方向正交、等距 8px** ⇒ 不是撞墙，而是**室内速度慢 6~9 倍**（7~10.4 vs 63 px/s）
⇒ 直接导出「探针时长量纲」那一族修复（`calib_probe_sec` / `unstick_step_sec`）。

━━ 判读口径 ━━
在同一位置量 W/A/S/D 各按 `--sec`（默认 0.6s）的**地图位移**：
  · 某方向能走（≥10px）⇒ 该方向开阔；W 走不动 = **W 方向撞墙**（不是标定问题）
  · 四方向**都走不动** ⇒ 查按键通道 / 玩家标记跟手
  · 四方向**等距且正交** ⇒ 不是撞墙，是**速度慢**（量纲问题，加长时长即可）
顺带跑 `free_rays` 量地图自由行程，对照脱困走位是否走够。

⚠️ 只发 WASD（主人红线：「打开地图时不能移动视角」），不动视角。
⚠️ 走 `IndoorRoute._calib_probe_hold` 本身 —— 测的就是生产路径。

用法：
    python tools/dir_probe.py            # 默认各按 0.6s
    python tools/dir_probe.py --sec 2.0  # 长按（量速度量纲）
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config  # noqa: E402
from core import capture, motion as mo, input as idv_input, nav as _nav  # noqa: E402
from core import state as st  # noqa: E402
from core.hud import MapReader  # noqa: E402
from core.indoor_route import IndoorRoute  # noqa: E402

DEFAULT_SEC = 0.6


def act_passthrough(ctx, desc, ready, fn, *a, **kw):
    return fn(*a, **kw)


def read_player(ctx, rd):
    ctx.grab()
    d = rd.read(getattr(ctx, "frame", None)) or {}
    pl = d.get("player") or {}
    c = pl.get("center")
    return (float(c[0]), float(c[1])) if c else None, d.get("view"), d


def main():
    sec = DEFAULT_SEC
    if "--sec" in sys.argv:
        try:
            sec = float(sys.argv[sys.argv.index("--sec") + 1])
        except Exception:
            pass

    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    try:
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)
    except Exception:
        cap.close()
        raise
    try:
        motion = mo.KeyMotion.from_config(inp, config.MOTION,
                                          touch_cfg=config.TOUCH, log=print)
        ctx = st.Context(cap, inp, log_path=os.path.join(ROOT, "logs", "_dir_live.log"),
                         motion=motion)
        rd = MapReader()
        r = IndoorRoute(cfg={"enabled": True, "calib": True,
                             "calib_probe_sec": sec, "expect_view": "fullview"},
                        log=lambda m: None)

        print("=== 四方向位移诊断（各按 %.1fs，fullview 口径）===" % sec)
        if not _nav.open_map(ctx, act_passthrough, log=lambda m: None):
            print("开图失败")
            return 1
        try:
            time.sleep(0.8)
            try:
                r._switch_to_fullview(ctx, act_passthrough)
            except Exception as e:                          # noqa: BLE001
                print("切全览异常：%s" % e)
            time.sleep(0.9)

            # 地图自由行程（对照脱困走位是否走够）
            try:
                from core import indoormap as _imap
                ctx.grab()
                frame = getattr(ctx, "frame", None)
                mask, origin = _imap.walkable(frame)
                p0, v0, d0 = read_player(ctx, rd)
                if mask is not None and p0:
                    pt = (p0[0] - float(origin[0]), p0[1] - float(origin[1]))
                    rays = _imap.free_rays(mask, pt)
                    if rays:
                        best = max(rays, key=lambda t: t[1])
                        print("  地图自由行程：最开阔 %.0f° ⇒ %.0fpx" % (best[0], best[1]))
            except Exception as e:                          # noqa: BLE001
                print("  free_rays 异常：%s" % e)

            dirs = [("W", 1, 0), ("S", -1, 0), ("A", 0, -1), ("D", 0, 1)]
            print("")
            mags = []
            for name, f, s in dirs:
                p0, v0, _ = read_player(ctx, rd)
                if p0 is None:
                    print("  %s：读不到玩家" % name)
                    continue
                r._calib_probe_hold(motion, forward=f, strafe=s)
                time.sleep(0.25)
                p1, v1, _ = read_player(ctx, rd)
                if p1 is None:
                    print("  %s：收尾读不到玩家" % name)
                    continue
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                mag = (dx * dx + dy * dy) ** 0.5
                mags.append(mag)
                verdict = "✅ 可走" if mag >= 10 else ("⚠️ 基本不动" if mag >= 3 else "❌ 走不动")
                print("  %s：位移 %.1fpx (d=%+.0f,%+.0f)  %s" % (name, mag, dx, dy, verdict))
            print("")
            if mags:
                print("判读：")
                if max(mags) >= 10 and min(mags) < 3:
                    print("  → 某方向能走、某方向不动 ⇒ **撞墙**（去脱困，不是标定问题）")
                elif max(mags) < 3:
                    print("  → 四方向都不动 ⇒ 查**按键通道 / 玩家标记跟手**")
                elif max(mags) < 15:
                    print("  → 四方向等距但都 <15px ⇒ **速度慢**（量纲问题，加长探针时长）")
                else:
                    print("  → 四方向正常 ⇒ 标定应能过门槛")
        finally:
            _nav.close_map(ctx, act_passthrough, log=lambda m: None)
        return 0
    finally:
        try:
            inp.close()
        except Exception:
            pass
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
