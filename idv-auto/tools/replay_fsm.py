# -*- coding: utf-8 -*-
"""离线回放状态机：把一批实拍帧喂给**真实的状态机 + 真实的感知链**，不连模拟器。

为什么要有它：
    · observe 验证不该依赖"模拟器恰好开着、恰好在对局里"。
    · 感知链（Perception）与决策链（tasks/states.py）都是纯函数式的读图 → 判断，
      完全可以离线跑。**这是唯一能"零风险 + 可重复"地验证整条链的办法。**
    · 它跑的是**真检测器**（真模板匹配、真 HSV、真 OCR），只是帧来自磁盘。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/replay_fsm.py --pics pngshots/evac2
    $PY tools/replay_fsm.py --pics pngshots/evac2 --stage short --repeat 20
    $PY tools/replay_fsm.py --glob "shots/run5/f_0038*.jpg"

输出：状态迁移轨迹 + 每帧感知摘要 + 意图表（被拦下的动作）。
默认 `--stage observe` → 一个动作都不会真的发出去（本来也没有模拟器可发）。
"""
import argparse
import glob
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                  # noqa: E402
from core import guard, motion as mo, state as st               # noqa: E402
from tasks import states as ts                                  # noqa: E402


def imread_u(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


class _ReplayCap:
    """把一串帧当采集源。最后一帧之后会一直重复它（状态机可能还要多跑几 tick）。"""

    width, height, fps = 1920, 1080, 0.0

    def __init__(self, frames):
        self.frames = frames
        self.i = 0

    def grab(self):
        f = self.frames[min(self.i, len(self.frames) - 1)]
        self.i += 1
        return f

    def close(self):
        pass


class _NullInput:
    """**故意不发任何输入**：回放的意义是验证"它打算做什么"，不是真的去做。"""
    name = "null(回放不输入)"
    max_contacts = 0

    def __init__(self):
        self.calls = []

    def tap(self, x, y, **kw):
        self.calls.append(("tap", x, y))

    def drag(self, p1, p2, **kw):
        self.calls.append(("drag", p1, p2))

    def hold(self, x, y, s, **kw):
        self.calls.append(("hold", x, y, s))

    # ---- 键盘（2026-09-27 键盘化之后，移动层会走这些）----
    def key_down(self, k, **kw):
        self.calls.append(("key_down", k))

    def key_up(self, k, **kw):
        self.calls.append(("key_up", k))

    def key_tap(self, k, **kw):
        self.calls.append(("key_tap", k))

    def key_hold(self, k, s, **kw):
        self.calls.append(("key_hold", k, s))

    def sleep_or_wait(self, s):
        pass

    def close(self):
        pass


def main():
    ap = argparse.ArgumentParser(description="离线回放状态机")
    ap.add_argument("--pics", help="目录里的 PNG 按文件名排序回放")
    ap.add_argument("--glob", dest="pat", help="glob 模式，如 'shots/run5/f_0038*.jpg'")
    ap.add_argument("--stage", default="observe",
                    choices=[s[0] for s in guard.STAGES])
    ap.add_argument("--repeat", type=int, default=8,
                    help="每帧重复喂几次（给状态机留出转移的 tick）")
    a = ap.parse_args()

    if a.pics:
        files = sorted(glob.glob(os.path.join(ROOT, a.pics, "*.png")))
    elif a.pat:
        files = sorted(glob.glob(os.path.join(ROOT, a.pat)))
    else:
        ap.error("要给 --pics 或 --glob")
    files = [f for f in files if "_grid" not in os.path.basename(f)]
    if not files:
        ap.error("没找到帧")

    frames = [imread_u(p) for p in files]
    frames = [f for f in frames if f is not None]
    print(f"回放 {len(frames)} 帧 × {a.repeat} tick，阶段 {a.stage}")

    cap = _ReplayCap(frames)
    inp = _NullInput()
    m = config.MOTION
    motion = mo.KeyMotion.from_config(inp, m)
    ctx = st.Context(cap, inp, log_path=None, motion=motion,
                     cfg=dict(guide_debounce=config.GUIDE_DEBOUNCE),
                     quota=guard.Quota(stage=a.stage, log_path="_replay.jsonl"),
                     strict=False)
    sm = st.StateMachine(ctx, config.INITIAL_STATE)
    for cls in ts.ALL:
        sm.register(cls())

    trace = []
    for idx, _ in enumerate(frames):
        ctx.grab()                        # ★ 每帧只换一次帧
        # 回放的"时间"是压缩的（几秒跑完几十帧），而各处的 OCR 节流是按真实秒算的
        # → 必须手动解除，否则整段回放只会查一次结算/界面模式。
        # ⚠️ 这是**回放专用**的调整，别照抄到正式运行。
        ctx._settle_t = 0.0
        for stobj in sm.states.values():
            for attr in ("_last_check", "_last_mode"):
                if hasattr(stobj, attr):
                    setattr(stobj, attr, 0.0)
        for _ in range(a.repeat):         # 同一帧跑多个 tick，给状态机留转移时间
            sm.run_once()
        trace.append((idx, os.path.basename(files[idx]), sm.current))
        print(f"  帧{idx + 1:3d} {os.path.basename(files[idx]):28s} → {sm.current:10s} "
              f"| {ctx.perceive().summary()}")

    print("\n=== 状态迁移轨迹 ===")
    prev = None
    for idx, name, cur in trace:
        if cur != prev:
            print(f"  帧{idx + 1} ({name}) → {cur}")
            prev = cur

    tb = ctx.intent_table()
    print(f"\n=== 意图表（被拦 {ctx.blocked} 次，去重 {len(tb)} 条）===")
    for row in tb:
        print(f"  {row['state']:10s} {row['action']:46s} ×{row['count']:<4d} ← {row['blocked_by']}")
    if not tb:
        print("  （无）")
    print(f"\n实际发出的输入调用：{len(inp.calls)} 次"
          f"{'  ← 必须为 0（回放不输入）' if not inp.calls else '  ⚠️ 不该有！'}"
          f"   实际点击坐标表：{sorted(set((c[1], c[2]) for c in inp.calls if c[0] == 'tap'))}")

    for p in ("_replay.jsonl",):
        if os.path.exists(os.path.join(ROOT, p)):
            os.remove(os.path.join(ROOT, p))


if __name__ == "__main__":
    main()
