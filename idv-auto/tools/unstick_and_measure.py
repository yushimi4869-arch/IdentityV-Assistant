# -*- coding: utf-8 -*-
"""把卡住的角色**挪出来**，然后在本局内把奔跑语义测清楚。

★★ 为什么要写它（我的错误，记在这里别再犯）★★
  我用 `tools/run_speed_probe.py` 盲按 W 连走 18 秒测速，角色**一路向北漂**
  （该局标定 W=(+20,-4) = 东偏北 11°），最后撞死在 base(953,458) ——
  那正是 `core/node_nav.py` 里记着的 run 3 **两次撞死的同一个世界点**。
  ⇒ 教训：**测速必须闭环控位**（走一段就回到固定起点），不能开环死按。

★★ 另一个要修的错 ★★
  `ensure_not_running()` 把 0 px/s 判成"确认是走（不是跑）"——
  低于门限就通过 ⇒ **分不清「没在跑」和「动不了」**。
  本工具的做法：**先确认能走（|Δx| 足够），再看速度**；走不动就换方向脱困。

★★ 要裁决的分歧 ★★
  `core/input.py:115` 注释断言 shift 是**长按**；用户说是**切换**（按一次跑、再按停）。
  上一轮实测 tap 一次 shift **没有提速**（31.1 vs 31.4）—— 但那次已被撞墙污染，
  结论不可信，必须重测。

本工具**完全在局内操作**（不驱动状态机、不点开始推演）⇒ 不额外消耗局数。
    $PY tools/unstick_and_measure.py --inst 2
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                     # noqa: E402
from core import capture, input as idv_input, vision               # noqa: E402
from core.hud import MapReader                                     # noqa: E402
from core.map_landmark import MapLandmarkReader                    # noqa: E402

#: 「在跑」的速度门限（px/s）。走路实测 ~31，奔跑预期明显更高。
RUN_THRESHOLD_PX_S = 42.0
#: 一次脉冲的秒数（测速用）
PULSE_SEC = 2.0
#: 闭环控位：允许的到位误差（地图像素）
DEAD_PX = 14.0
#: 控位时每小步按多久
STEP_SEC = 0.35


class Tool:
    def __init__(self, cap, inp, out, log):
        self.cap = cap
        self.inp = inp
        self.out = out
        self.log = log
        self.map_reader = MapReader()
        self.landmarks = MapLandmarkReader(config.ENTRY_NODE)
        self.rows = []
        self.shift_state = None      # 跟踪"我认为奔跑是开还是关"（None=未知）

    # ---------------- 基础 ----------------
    def frame(self):
        return self.cap.grab()

    def save(self, name, img):
        os.makedirs(self.out, exist_ok=True)
        try:
            vision.save_png(os.path.join(self.out, name), img)
        except Exception:
            cv2.imencode(".png", img)[1].tofile(os.path.join(self.out, name))

    def map_open(self, img=None):
        return self.map_reader.is_open(img if img is not None else self.frame())

    def ensure_map(self):
        if self.map_open():
            return True
        self.log("  开图（按 g）…")
        self.inp.key_tap("g")
        time.sleep(1.6)
        ok = self.map_open()
        if not ok:
            self.log("  ⚠️ 地图未确认打开")
        return ok

    def pos(self):
        """返回 **base 坐标**（已扣掉视窗平移）；读不到返回 None。"""
        img = self.frame()
        data = self.map_reader.read(img)
        if not data.get("found"):
            return None
        pl = data.get("player")
        if not pl:
            return None
        lm = self.landmarks.read(img, data)
        if not lm.get("found"):
            return None
        off = lm["offset"]
        return (float(pl["center"][0]) - float(off[0]),
                float(pl["center"][1]) - float(off[1]))

    def pulse(self, keys, sec):
        for k in keys:
            self.inp.key_down(k)
        t0 = time.monotonic()
        try:
            time.sleep(sec)
        finally:
            for k in reversed(keys):
                self.inp.key_up(k)
        return time.monotonic() - t0

    # ---------------- 闭环控位 ----------------
    def keys_toward(self, ex, ey):
        """世界轴映射（回退映射；本局标定 W 与它一致到 11° 以内，够用）。"""
        keys = []
        if ex > DEAD_PX:
            keys.append("w")
        elif ex < -DEAD_PX:
            keys.append("s")
        if ey > DEAD_PX:
            keys.append("d")
        elif ey < -DEAD_PX:
            keys.append("a")
        return keys

    def goto(self, tx, ty, timeout=40.0):
        """闭环走到 base(tx,ty)。返回是否到位（并记录是否全程没被挡）。"""
        t0 = time.monotonic()
        blocked = 0
        while time.monotonic() - t0 < timeout:
            p = self.pos()
            if p is None:
                time.sleep(0.25)
                continue
            ex, ey = tx - p[0], ty - p[1]
            if (ex * ex + ey * ey) ** 0.5 <= DEAD_PX:
                return True, p
            keys = self.keys_toward(ex, ey)
            if not keys:
                return True, p
            before = p
            self.pulse(keys, STEP_SEC)
            time.sleep(0.22)
            after = self.pos()
            if after is not None:
                moved = ((after[0] - before[0]) ** 2 + (after[1] - before[1]) ** 2) ** 0.5
                if moved < 2.0:
                    blocked += 1
                    if blocked >= 3:
                        self.log("  ⚠️ 控位连续 %d 步没动（被挡）→ 交还" % blocked)
                        return False, after
                else:
                    blocked = 0
        return False, self.pos()

    def unstick(self):
        """脱困：依次试各方向一小步，谁真的动了就用谁继续。"""
        self.log("\n---- 脱困：试探各方向 ----")
        if not self.ensure_map():
            return False
        p0 = self.pos()
        self.log("  起点 base=%s" % (None if p0 is None else
                                 "(%.0f,%.0f)" % p0,))
        for label, keys in (("s 后退", ["s"]), ("a 左移", ["a"]),
                            ("d 右移", ["d"]), ("w 前进", ["w"]),
                            ("s+d 斜后", ["s", "d"]), ("s+a 斜后", ["s", "a"])):
            p0 = self.pos()
            if p0 is None:
                self.log("  读不到位置 → 停")
                return False
            self.pulse(keys, 1.2)
            time.sleep(0.4)
            p1 = self.pos()
            if p1 is None:
                continue
            d = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
            self.log("  %-10s 1.2s → 移动 %.1fpx" % (label, d))
            if d > 12.0:
                self.log("  ✔ 用「%s」脱困成功" % label)
                return True
        self.log("  ✘ 六个方向都动不了（可能画面不在局内 / 被完全卡住）")
        return False

    # ---------------- 测速 ----------------
    def measure(self, label, mode, start, sec=PULSE_SEC):
        """mode: walk | tap | double_tap | hold | none

        先闭环回到 `start`，再按 mode 发脉冲，量 Δ。**走不动就标 INVALID**
        （这是上一版最大的错：把 0px/s 当成"确认在走"）。
        """
        ok, p = self.goto(*start)
        if not ok:
            self.log("  [%s] 回不到起点 %s（停在 %s）→ 跳过" % (
                label, start, None if p is None else "(%.0f,%.0f)" % p))
            return None
        p0 = self.pos()
        if p0 is None:
            self.log("  [%s] 起点读不到 → 跳过" % label)
            return None

        if mode == "tap":
            self.inp.key_tap("shift")
            time.sleep(0.30)
            if self.shift_state is not None:
                self.shift_state = not self.shift_state
        elif mode == "double_tap":
            self.inp.key_tap("shift")
            time.sleep(0.30)
            self.inp.key_tap("shift")
            time.sleep(0.30)
        elif mode == "hold":
            actual = self.pulse(["shift", "w"], sec)
            time.sleep(0.55)
            self._record(label, mode, p0, actual, hold=True)
            return self.rows[-1]

        actual = self.pulse(["w"], sec)
        time.sleep(0.55)
        return self._record(label, mode, p0, actual)

    def _record(self, label, mode, p0, actual, hold=False):
        p1 = self.pos()
        if p1 is None:
            self.log("  [%s] 终点读不到 → 跳过" % label)
            return None
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        dist = (dx * dx + dy * dy) ** 0.5
        v = dist / max(actual, 1e-6)
        valid = dist >= 20.0            # ★ 走不动 = 无效，绝不是"确认在走"
        row = dict(label=label, mode=mode, sec=round(actual, 2), dx=round(dx, 1),
                   dy=round(dy, 1), dist=round(dist, 1), px_s=round(v, 1),
                   valid=valid, hold=hold)
        self.rows.append(row)
        flag = "" if valid else "   ⚠️INVALID（走不动，疑被挡）"
        self.log("  [%-22s] %.2fs  Δ=(%+6.1f,%+6.1f)  |Δ|=%5.1fpx  **%5.1f px/s**%s"
                 % (label, actual, dx, dy, dist, v, flag))
        return row

    def speed_now(self, sec=1.2):
        """量一段纯走的实际速度（用于确认奔跑开关状态）。走不动返回 None。"""
        p0 = self.pos()
        if p0 is None:
            return None
        t = self.pulse(["w"], sec)
        time.sleep(0.4)
        p1 = self.pos()
        if p1 is None:
            return None
        d = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
        if d < 12.0:
            return None                  # 走不动 → 测不出，别当 0 用
        return d / max(t, 1e-6)

    def ensure_running_off(self, start):
        """收尾：确保奔跑是**关**的。返回 True/False（False = 没能确认）。"""
        self.log("\n---- 收尾：确认奔跑已关 ----")
        if not self.goto(*start)[0]:
            self.log("  回不到起点 → 直接量当前速度")
        for i in range(3):
            v = self.speed_now(1.4)
            if v is None:
                self.log("  第 %d 次：走不动，测不出（不是「确认在走」）" % (i + 1))
                return False
            self.log("  第 %d 次复查：%.1f px/s" % (i + 1, v))
            if v < RUN_THRESHOLD_PX_S:
                self.log("  ✔ 已确认是走（不是跑）")
                self.shift_state = False
                return True
            self.log("  → 判定在跑，tap 一次关掉")
            self.inp.key_tap("shift")
            time.sleep(0.35)
        return False

    # ---------------- 流程 ----------------
    def run(self, start):
        if not self.ensure_map():
            self.log("!! 地图打不开 → 放弃")
            return 1
        img = self.frame()
        self.save("20_start.png", img)
        p = self.pos()
        if p is None:
            self.log("!! 读不到玩家位置（不在室外？）→ 放弃")
            return 1
        self.log("初始 base=(%.0f,%.0f)" % p)
        self.unstick()
        self.save("21_after_unstick.png", self.frame())

        # ★ 起点定在**开阔区**：base(790,540) —— 东西向都是空的（实测走过的走廊）。
        self.log("\n========== 测速（闭环控位，每段先回起点）==========")
        self.log("起点 = %s（开阔走廊，东/西向无遮挡）" % (start,))

        # ① 基线：先确认此刻不是跑
        v = self.speed_now(1.4)
        self.log("起始速度 %.1f px/s ⇒ %s" % (
            v if v is not None else -1,
            "走" if (v is not None and v < RUN_THRESHOLD_PX_S)
            else ("**跑**（先关掉）" if v is not None else "测不出")))
        if v is not None and v >= RUN_THRESHOLD_PX_S:
            self.inp.key_tap("shift")
            time.sleep(0.35)

        self.measure("A 走（基线）", "none", start)
        self.measure("B tap shift 后走", "tap", start)
        self.measure("C 续走（未再tap）", "none", start)
        self.measure("D 再 tap 后走", "tap", start)
        self.measure("E 按住 shift+w", "hold", start)
        self.measure("F E 之后续走", "none", start)

        self.save("22_after_measure.png", self.frame())
        self.verdict()
        self.ensure_running_off(start)
        return 0

    def verdict(self):
        self.log("\n================ 判读 ================")
        for r in self.rows:
            self.log("  %-22s %6.1f px/s  %s" % (
                r["label"], r["px_s"], "有效" if r["valid"] else "**无效（走不动）**"))
        by = {}
        for r in self.rows:
            by.setdefault(r["label"], r)
        a = by.get("A 走（基线）")
        b = by.get("B tap shift 后走")
        c = by.get("C 续走（未再tap）")
        d = by.get("D 再 tap 后走")
        e = by.get("E 按住 shift+w")
        f = by.get("F E 之后续走")
        thr = RUN_THRESHOLD_PX_S

        def ok(r):
            return r is not None and r["valid"]

        if ok(a) and ok(b):
            if b["px_s"] >= thr and b["px_s"] > a["px_s"] * 1.3:
                self.log("\n→ **toggle 语义成立**：tap 一次 shift 后速度升到 %.1f px/s" % b["px_s"])
            elif abs(b["px_s"] - a["px_s"]) <= max(4.0, a["px_s"] * 0.2):
                self.log("\n→ tap 一次 shift **没有**提速（%.1f vs %.1f）"
                         % (b["px_s"], a["px_s"]))
        if ok(b) and ok(c):
            if c["px_s"] > b["px_s"] * 0.8:
                self.log("→ 奔跑**持续**（C 仍 %.1f）⇒ toggle 语义" % c["px_s"])
            else:
                self.log("→ 奔跑**不持续**（C 掉到 %.1f）⇒ 更像长按语义" % c["px_s"])
        if ok(e):
            self.log("→ 按住 shift 一整段：%.1f px/s（%s）"
                     % (e["px_s"], "在跑" if e["px_s"] >= thr else "**没跑起来**"))
        if ok(f):
            self.log("→ 紧接着不按 shift 走：%.1f px/s" % f["px_s"])
        return 0


def main():
    ap = argparse.ArgumentParser(description="脱困 + 本局内测奔跑语义")
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--out", default="logs/runprobe2")
    ap.add_argument("--log-file", default="logs/_speed2.log")
    ap.add_argument("--start", default="790,540", help="测速起点（base 坐标 x,y）")
    args = ap.parse_args()

    sx, sy = (float(v) for v in args.start.split(","))
    log_path = os.path.join(ROOT, args.log_file)
    with open(log_path, "w", encoding="utf-8"):
        pass

    def log(msg):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        print(line)
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    cap = inp = None
    tool = None
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        log("实例 %s  %sx%s" % (args.inst, cap.width, cap.height))
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)
        tool = Tool(cap, inp, os.path.join(ROOT, args.out), log)
        return tool.run((sx, sy))
    except Exception as e:
        log("[FAIL] %s: %s" % (type(e).__name__, e))
        return 1
    finally:
        if inp is not None:
            for k in ("w", "a", "s", "d", "shift"):
                try:
                    inp.key_up(k)
                except Exception:
                    pass
            try:
                inp.close()
            except Exception:
                pass
        if cap is not None:
            cap.close()
        log("证据 -> %s/" % args.out)


if __name__ == "__main__":
    sys.exit(main())
