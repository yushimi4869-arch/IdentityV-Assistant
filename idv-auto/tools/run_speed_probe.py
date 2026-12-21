# -*- coding: utf-8 -*-
"""奔跑（Shift）语义裁决 + 速度增益实测 —— **一局两用**，不浪费局数。

★★ 要裁决的分歧（必须真机数据，不许读注释下结论）★★
  `core/input.py:115` 写着：
      run="shift",   # 奔跑（长按）—— 比旧方案的"点按 toggle"合理得多
  它**断言 shift 是长按**、还特意否定了 toggle。
  而用户 2026-09-30 明确说：**按一次 shift 就开始跑，再按一次取消**（toggle 语义）。

  这两者实现完全相反，而且**若真是 toggle，现有代码是错的**：
    `motion.move(run=True)` 发的是 `key_down(shift)` … 一段脉冲后 `key_up(shift)`。
    toggle 语义下这**恰好等于"切换一次"** ⇒ 每段带 run 的脉冲都把奔跑状态**翻转**：
      第 1 段 → 开，第 2 段 → 关，第 3 段 → 开 …（奇偶决定，完全不可预测）。
    这就是"开了 run 也没觉得快"的候选解释。

────────────────────────────────────────────────────────────────
★★★ 本版为什么重写（上一版两个错，记在这里别再犯）★★★
  ① **开环死按 = 撞墙污染结论**。上一版盲按 W 连走 18 秒测速，角色一路向北漂
     （该局标定 W=(+20,-4) = 东偏北 11°），最后撞死在 base(953,458)——那正是
     `core/node_nav.py` 里记着的 run 3 **两次撞死的同一个世界点**。
     后果（`logs/_speed.log` 88~103 行）：D/E/F 三段读数全是 `0.0 px/s`，
     看着像"没提速"，其实是**撞墙了根本动不了**。
     ⇒ 本版：**每段先闭环回到固定起点**，且**回不到就标 INVALID，绝不当 0 用**。
  ② 把 `0 px/s` 判成"确认是走（不是跑）"——**分不清「没在跑」和「动不了」**。
     ⇒ 本版：`_record` 要求 `dist >= VALID_MIN_PX`，否则整行标 **INVALID**。

  ★ 另外，控位这次**复用本局已标定的按键向量**（`EntryNode` 标定后存在
    `walker.vec_w / vec_d`），比"世界轴回退映射"准得多（那套在真机上差 30°+）。

────────────────────────────────────────────────────────────────
★ 为什么"一局两用" ★
  探针必须在**室外**才能测（准备房间内地图没有玩家标记）。
  而去室外要跑完 准备大厅→倒计时→对准大门→穿门 一整段（约 1 分钟）。
  所以本工具：先驱动**真状态机**到 `EntryNode`（那时已在室外、图已开），
  接管测速，测完**把控制权交还状态机**继续走完整链路（进楼 → 探索产出）。

⚠️ 会发真实输入、角色会真的走动。灰度 observe 阶段不要跑。
用法：
    系统 Python 3.12 唯一可用（托管 3.13 没 onnxruntime）：
    $PY = C:\\Users\\user\\AppData\\Local\\Programs\\Python\\Python312\\python.exe

    $PY tools/run_speed_probe.py --inst 2               # 测速 + 接着跑完整链路
    $PY tools/run_speed_probe.py --inst 2 --probe-only  # 只测速，跑完就停
    $PY tools/run_speed_probe.py --inst 2 --pulse 2.0   # 每段脉冲秒数

⚠️ 本局要跑室内产出 ⇒ 需要道具 ⇒ 配合 `--loadout on` 单独开局（本工具不开局）。
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                      # noqa: E402
from core import capture, input as idv_input, state as st, vision  # noqa: E402
from core import guard, motion as mo, interact, node_nav           # noqa: E402
from core.hud import MapReader                                     # noqa: E402
from core.map_landmark import MapLandmarkReader                    # noqa: E402
from tasks import states as task_states                            # noqa: E402

#: 「在跑」的速度门限（px/s）。走路实测 ~31.4 px/s（`logs/_speed.log` A 段），
#: 奔跑预期翻倍上下 ⇒ 取 45 当"明显不是走"的门槛。
RUN_THRESHOLD_PX_S = 45.0
#: 一段读数**至少**要走这么多 px 才算有效（否则是被挡/没动，绝不能当 0 px/s 用）。
VALID_MIN_PX = 20.0
#: 控位的到位死区（地图基线像素）
DEAD_PX = 16.0
#: 控位每小步按多久
STEP_SEC = 0.35
#: 控位单次超时（秒）—— 有界，避免一段卡死拖垮整局
GOTO_SEC = 14.0


def save(out, name, img):
    os.makedirs(out, exist_ok=True)
    try:
        vision.save_png(os.path.join(out, name), img)
    except Exception:
        cv2.imencode(".png", img)[1].tofile(os.path.join(out, name))


class Act:
    """动作出口：与 `tasks.states._Base.act` **同一口径**（先过配额闸）。

    探针自己发的脉冲也该受配额约束 —— 真机上额度用完还猛发输入是要出事的那种。
    """

    def __init__(self, quota, log=print):
        self.quota = quota
        self.log = log
        self.intents = []

    def __call__(self, ctx, what, ready, fn=None, *args, **kw):
        if self.quota is not None:
            ok, why = self.quota.can_act()
            if not ok:
                self.intents.append((what, why))
                return False
        if not ready:
            self.intents.append((what, "未晋级"))
            return False
        if fn is None:
            return False
        fn(*args, **kw)
        self.log("[Probe] 执行: %s" % what)
        return True

    def blocked(self):
        return len(self.intents)


class Probe:
    """在室外（地图已开）测 Shift 语义与走/跑速度。**闭环控位**，不许开环死按。"""

    def __init__(self, cap, inp, out, log=print, walker=None):
        self.cap = cap
        self.inp = inp
        self.out = out
        self.log = log
        self.walker = walker          # 本局已标定的 MapWalker（可用则用它选键）
        self._walker_local = node_nav.MapWalker(log=log)
        self.map_reader = MapReader()
        self.landmarks = MapLandmarkReader(config.ENTRY_NODE)
        self.rows = []
        self.start = None             # 测速起点（base 坐标）
        #: 跟踪"我认为奔跑是开还是关"（None=未知）—— 收尾要用它判断
        self.shift_state = None

    # ---------------- 基础 ----------------
    def frame(self):
        return self.cap.grab()

    def save(self, name, img):
        save(self.out, name, img)

    def map_open(self, img=None):
        return self.map_reader.is_open(img if img is not None else self.frame())

    def ensure_map(self, wait=1.6):
        if self.map_open():
            return True
        self.log("  开图（按 g）…")
        self.inp.key_tap("g")
        time.sleep(wait)
        ok = self.map_open()
        if not ok:
            self.log("  ⚠️ 地图未确认打开")
        return ok

    def position(self):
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
        """按住 keys 共 sec 秒；返回实际按住时长。"""
        for k in keys:
            self.inp.key_down(k)
        t0 = time.monotonic()
        try:
            time.sleep(sec)
        finally:
            for k in reversed(keys):
                self.inp.key_up(k)
        return time.monotonic() - t0

    def calibrate(self):
        """自己在原地量一遍"按 W / 按 D 把角色推往哪个方向"（本局按键向量）。

        ★ 为什么需要它（`--in-game` 场景）：本工具是**独立进程**，接管一局已经在跑的
          对局时，`EntryNode` 那份标定状态在另一次进程里，拿不到。
        而真机固定映射 `KEY_AXIS` 差过 30°+（`core/node_nav.py` 顶部 run 3 事故）⇒
          不标定就会**走偏**（上一版撞墙就是这么来的）。所以这里自己补一次。

        做法与 `EntryNode._calib_tick` **同一套**：读 P0 → 按 W `probe_sec` → 读 P1
          → 按 D `probe_sec` → 读 P2 → `resolve_vectors` 裁决。
        ⚠️ 量不出来就**回退固定映射**（`set_vectors(None, None)`），绝不 abort。
        """
        img = self.frame()
        data = self.map_reader.read(img)
        lm = self.landmarks.read(img, data)
        if not lm.get("found") or not data.get("player"):
            self.log("  标定：读不到玩家或地标 → 回退固定映射")
            return False
        off = lm["offset"]
        c0 = data["player"]["center"]
        p0 = (float(c0[0]) - float(off[0]), float(c0[1]) - float(off[1]))
        probe = 0.60
        self.pulse(["w"], probe)
        time.sleep(0.35)
        img = self.frame()
        data = self.map_reader.read(img)
        lm = self.landmarks.read(img, data)
        if not lm.get("found") or not data.get("player"):
            self.log("  标定：按 W 后读不到（按 D 那拍跳过）→ 回退固定映射")
            return False
        off = lm["offset"]
        c1 = data["player"]["center"]
        p1 = (float(c1[0]) - float(off[0]), float(c1[1]) - float(off[1]))
        self.pulse(["d"], probe)
        time.sleep(0.35)
        img = self.frame()
        data = self.map_reader.read(img)
        lm = self.landmarks.read(img, data)
        if not lm.get("found") or not data.get("player"):
            self.log("  标定：按 D 后读不到 → 回退固定映射")
            return False
        off = lm["offset"]
        c2 = data["player"]["center"]
        p2 = (float(c2[0]) - float(off[0]), float(c2[1]) - float(off[1]))

        d_w = (p1[0] - p0[0], p1[1] - p0[1])
        d_d = (p2[0] - p1[0], p2[1] - p1[1])
        vec_w, vec_d, note, ok = node_nav.resolve_vectors(d_w, d_d)
        if not ok:
            self.log("  标定：%s → 回退固定映射" % note)
            self._walker_local.set_vectors(None, None)
            return False
        self._walker_local.set_vectors(vec_w, vec_d)
        self.log("  标定完成（%s）：%s"
                 % (note, node_nav.vector_report(self._walker_local.vec_w,
                                                 self._walker_local.vec_d)))
        return True

    # ---------------- 选键（优先用本局标定向量）----------------
    def key_plan(self, ex, ey):
        for w in (self.walker, self._walker_local):
            if w is not None and getattr(w, "vec_w", None) and getattr(w, "vec_d", None):
                return w.plan(ex, ey)
        return node_nav.keys_for(ex, ey, DEAD_PX)

    # ---------------- 闭环控位 ----------------
    def goto(self, tx, ty, timeout=GOTO_SEC):
        """闭环走到 base(tx,ty)。返回 (是否到位, 最终位置, 是否被挡)。"""
        t0 = time.monotonic()
        blocked = 0
        p = None
        while time.monotonic() - t0 < timeout:
            p = self.position()
            if p is None:
                time.sleep(0.25)
                continue
            ex, ey = tx - p[0], ty - p[1]
            if (ex * ex + ey * ey) ** 0.5 <= DEAD_PX:
                return True, p, False
            keys = self.key_plan(ex, ey)
            if not keys:
                return True, p, False
            before = p
            self.pulse(keys, STEP_SEC)
            time.sleep(0.22)
            after = self.position()
            if after is not None:
                moved = ((after[0] - before[0]) ** 2 + (after[1] - before[1]) ** 2) ** 0.5
                if moved < 2.0:
                    blocked += 1
                    if blocked >= 3:
                        return False, after, True
                else:
                    blocked = 0
        return False, p, False

    def unstick(self):
        """脱困：依次试各方向一小步，谁真的动了就用谁继续。"""
        self.log("\n---- 脱困：试探各方向 ----")
        if not self.ensure_map():
            return False
        p0 = self.position()
        self.log("  起点 base=%s" % (None if p0 is None else "(%.0f,%.0f)" % p0,))
        for label, keys in (("s 后退", ["s"]), ("a 左移", ["a"]),
                            ("d 右移", ["d"]), ("w 前进", ["w"]),
                            ("s+d 斜后", ["s", "d"]), ("s+a 斜后", ["s", "a"])):
            p0 = self.position()
            if p0 is None:
                self.log("  读不到位置 → 停")
                return False
            self.pulse(keys, 1.2)
            time.sleep(0.4)
            p1 = self.position()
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
    def measure(self, label, mode, sec):
        """mode: none | hold | tap_short | tap_long | double_tap

        先闭环回到 `start`，再按 mode 发脉冲，量 Δ。
        **走不动标 INVALID**（这是上一版最大的错：把 0px/s 当成"确认在走"）。
        """
        ok, p, blocked = self.goto(*self.start)
        if not ok:
            self.log("  [%s] 回不到起点 %s（%s，停在 %s）"
                     % (label, self.start,
                        "被挡" if blocked else "超时",
                        None if p is None else "(%.0f,%.0f)" % p))
            return None
        p0 = self.position()
        if p0 is None:
            self.log("  [%s] 起点读不到 → 跳过" % label)
            return None

        if mode == "hold":
            # 旧代码的做法：整段按住 shift+w
            actual = self.pulse(["shift", "w"], sec)
            time.sleep(0.55)
            return self._record(label, mode, p0, actual)
        if mode == "tap_short":
            self.inp.key_tap("shift", hold_ms=50)
            time.sleep(0.30)
            if self.shift_state is not None:
                self.shift_state = not self.shift_state
        elif mode == "tap_long":
            # ★ 排除"tap 太短没被游戏当成一次完整按键"这个混淆项
            self.inp.key_tap("shift", hold_ms=250)
            time.sleep(0.30)
            if self.shift_state is not None:
                self.shift_state = not self.shift_state
        elif mode == "double_tap":
            self.inp.key_tap("shift", hold_ms=80)
            time.sleep(0.30)
            self.inp.key_tap("shift", hold_ms=80)
            time.sleep(0.30)

        actual = self.pulse(["w"], sec)
        time.sleep(0.55)
        return self._record(label, mode, p0, actual)

    def _record(self, label, mode, p0, actual):
        p1 = self.position()
        if p1 is None:
            self.log("  [%s] 终点读不到 → 跳过" % label)
            return None
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        dist = (dx * dx + dy * dy) ** 0.5
        v = dist / max(actual, 1e-6)
        valid = dist >= VALID_MIN_PX          # ★ 走不动 = 无效，绝不是"确认在走"
        row = dict(label=label, mode=mode, sec=round(actual, 2), dx=round(dx, 1),
                   dy=round(dy, 1), dist=round(dist, 1), px_s=round(v, 1),
                   valid=valid)
        self.rows.append(row)
        flag = "" if valid else "   ⚠️INVALID（走不动，疑被挡）"
        self.log("  [%-24s] %.2fs  Δ=(%+6.1f,%+6.1f)  |Δ|=%5.1fpx  **%5.1f px/s**%s"
                 % (label, actual, dx, dy, dist, v, flag))
        return row

    def speed_now(self, sec=1.4):
        """量一段纯走的实际速度（确认奔跑开关状态）。**走不动返回 None**。"""
        p0 = self.position()
        if p0 is None:
            return None
        t = self.pulse(["w"], sec)
        time.sleep(0.4)
        p1 = self.position()
        if p1 is None:
            return None
        d = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
        if d < 12.0:
            return None                  # 走不动 → 测不出，别当 0 用
        return d / max(t, 1e-6)

    def pick_start(self):
        """选定测速起点。**必须真的能走到**，否则整轮测速全是 INVALID。

        默认起点是实测过的开阔走廊（`--start`）；走不到就退化为**当前位置**
        （测速只要求"每段回同一个点"，点在哪儿不重要），再走不动就放弃。
        """
        ok, p, blocked = self.goto(*self.start)
        if ok:
            self.log("起点位于 %s（默认开阔走廊）" % (self.start,))
            return True
        self.log("默认起点 %s 走不到（%s）→ 退化为当前位置"
                 % (self.start, "被挡" if blocked else "超时"))
        p = self.position()
        if p is None:
            self.log("!! 连当前位置都读不到 → 放弃测速")
            return False
        self.start = (round(p[0]), round(p[1]))
        # 退化起点也得验一次"真的能从这里走"（否则第一段就是 INVALID）
        before = p
        self.pulse(["w"], 1.2)
        time.sleep(0.4)
        after = self.position()
        if after is None or ((after[0] - before[0]) ** 2
                             + (after[1] - before[1]) ** 2) ** 0.5 < 12.0:
            self.log("!! 退化起点也走不动（被挡）→ 放弃测速")
            return False
        if not self.goto(*self.start)[0]:
            self.log("!! 退化起点回不去 → 放弃测速")
            return False
        self.log("起点改用 %s（已验证能走）" % (self.start,))
        return True

    def run_sequence(self, sec):
        self.log("\n========== 速度测量（闭环控位，图保持开着）==========")
        if not self.pick_start():
            return False
        self.log("起点 = %s（每段先回位，杜绝上一版那种撞墙污染）" % (self.start,))
        self.save("10_outdoor.png", self.frame())

        # ① 基线：先确认此刻不是跑（若在跑，先关掉再往下测）
        v = self.speed_now(1.4)
        self.log("起始速度 %s px/s ⇒ %s" % (
            "None" if v is None else "%.1f" % v,
            "走" if (v is not None and v < RUN_THRESHOLD_PX_S)
            else ("**跑**（先关掉）" if v is not None else "测不出")))
        if v is not None and v >= RUN_THRESHOLD_PX_S:
            self.inp.key_tap("shift", hold_ms=80)
            time.sleep(0.35)

        a = self.measure("A 走（基线）", "none", sec)
        b = self.measure("B 按住 shift+w", "hold", sec)
        # ★ 早退：基线与长按都走不动 ⇒ 环境不适合测速，别再耗局内时间
        if (a is None or not a["valid"]) and (b is None or not b["valid"]):
            self.log("!! A/B 两段都无效（走不动）⇒ 本局测速作废，提前交还")
            self.save("11_after_measure.png", self.frame())
            return False
        self.measure("C 松开后再走", "none", sec)
        self.measure("D tap 50ms 后走", "tap_short", sec)
        self.measure("E tap 250ms 后走", "tap_long", sec)
        self.measure("F 再走（看E残留）", "none", sec)

        self.save("11_after_measure.png", self.frame())
        return True

    def verdict(self):
        self.log("\n================ 判读 ================")
        by = {}
        for r in self.rows:
            by.setdefault(r["label"], r)
        thr = RUN_THRESHOLD_PX_S

        for r in self.rows:
            self.log("  %-24s %6.1f px/s  %s" % (
                r["label"], r["px_s"],
                "有效" if r["valid"] else "**无效（走不动，不可用）**"))

        def ok(name):
            r = by.get(name)
            return r if (r is not None and r["valid"]) else None

        a = ok("A 走（基线）")
        b = ok("B 按住 shift+w")
        c = ok("C 松开后再走")
        d = ok("D tap 50ms 后走")
        e = ok("E tap 250ms 后走")
        f = ok("F 再走（看E残留）")

        def sp(r):
            return "None" if r is None else "%.1f" % r["px_s"]

        self.log("\n速度：A(走)=%s  B(按住)=%s  C(松后走)=%s  D(tap50)=%s  "
                 "E(tap250)=%s  F(E后走)=%s  px/s（门限 %.0f）"
                 % (sp(a), sp(b), sp(c), sp(d), sp(e), sp(f), thr))
        if not (a or b):
            self.log("⚠️ 连基线都测不到（可能不在室外 / 被挡）⇒ **本局结论不可用**")
            return

        # 长按语义：按住期间确实提了速
        b_fast = b is not None and b["px_s"] >= thr
        if b is not None:
            self.log("\n[长按语义] 按住 shift 那一整段：%.1f px/s ⇒ %s"
                     % (b["px_s"], "**在跑**" if b_fast else "**没跑起来**"))
            if a is not None and not b_fast:
                self.log("   ⚠️ 按住 shift **没有**提速（%.1f vs 走路 %.1f）"
                         "⇒ 要么 shift 不是奔跑键，要么还要别的条件"
                         % (b["px_s"], a["px_s"]))
        # 状态残留：松开 shift 之后还在不在跑
        if b_fast and c is not None:
            if c["px_s"] >= thr:
                self.log("[状态残留] 松开 shift 后仍 %.1f px/s ⇒ **奔跑状态不随松键取消**"
                         "（toggle 味道）" % c["px_s"])
            else:
                self.log("[状态残留] 松开 shift 后掉回 %.1f px/s ⇒ **松键即停**"
                         "⇒ 长按语义成立（现有代码是对的）" % c["px_s"])
        # tap 语义
        for nm, r in (("tap 50ms", d), ("tap 250ms", e)):
            if r is None:
                continue
            if r["px_s"] >= thr:
                self.log("[tap 语义] %s 之后 %.1f px/s ⇒ **tap 确实能开启奔跑**"
                         % (nm, r["px_s"]))
            elif a is not None:
                self.log("[tap 语义] %s 之后 %.1f px/s（≈走路 %.1f）⇒ **没开启**"
                         % (nm, r["px_s"], a["px_s"]))
        if f is not None and e is not None and e["px_s"] >= thr:
            self.log("[tap 持续性] E 之后不按任何键走：%.1f px/s ⇒ %s"
                     % (f["px_s"], "持续（toggle）" if f["px_s"] >= thr else "已取消"))

    def ensure_running_off(self):
        """收尾：确保奔跑是**关**的。返回 True/False（False = 没能确认）。

        ⚠️ 交还状态机前必须做 —— 键盘是有状态的，shift 没关掉角色会一路狂奔。
        ⚠️ **先确认能走再看速度**（上一版把 0 px/s 当"确认在走"就是这个错）。
        """
        self.log("\n---- 收尾：确认奔跑已关 ----")
        if self.goto(*self.start)[0]:
            pass
        else:
            self.log("  回不到起点 → 直接量当前速度")
        for i in range(3):
            v = self.speed_now(1.4)
            if v is None:
                self.log("  第 %d 次：走不动，测不出（**不是**「确认在走」）" % (i + 1))
                return False
            self.log("  第 %d 次复查：%.1f px/s" % (i + 1, v))
            if v < RUN_THRESHOLD_PX_S:
                self.log("  ✔ 已确认是走（不是跑）")
                self.shift_state = False
                return True
            self.log("  → 判定在跑，tap 一次关掉")
            self.inp.key_tap("shift", hold_ms=80)
            time.sleep(0.35)
        self.log("  ⚠️ 未能确认奔跑已关；交还前请人工看一眼")
        return False


# ---------------------------------------------------------------- 驱动状态机
def drive(sm, ctx, seconds, stop_when=None, log=print):
    """跑 FSM 一段时间；`stop_when()` 为真则提前返回 True。"""
    t0 = time.time()
    while time.time() - t0 < seconds:
        ctx.grab()
        if stop_when is not None and stop_when():
            return True
        try:
            sm.run_once()
        except Exception as exc:
            log("[FSM] 状态异常：%s: %s" % (type(exc).__name__, exc))
        time.sleep(config.LOOP_TICK)
    return bool(stop_when() if stop_when else False)


def main():
    ap = argparse.ArgumentParser(description="Shift 奔跑语义 + 速度增益实测（一局两用）")
    ap.add_argument("--pulse", type=float, default=2.0, help="每段脉冲秒数")
    ap.add_argument("--reach-sec", type=float, default=300.0, help="到室外的最长等待")
    ap.add_argument("--tail-sec", type=float, default=420.0, help="交还后继续跑完整链路的最长时间")
    ap.add_argument("--probe-only", action="store_true", help="测完就停，不接着跑完整链路")
    ap.add_argument("--in-game", action="store_true",
                    help="★ 接管模式：角色**已在局内室外**时用（不驱动状态机、不重跑"
                         "大厅→穿门那一分钟）。适合上一轮把局跑到一半崩掉后接着测。")
    ap.add_argument("--stage", default="limited")
    ap.add_argument("--start", default="790,540", help="测速起点（base 坐标 x,y）")
    ap.add_argument("--loadout", choices=("on", "off"), default="on",
                    help="进局前是否买六件套。本工具后半段要进楼探索产出，"
                         "按用户「等室内我们再买道具」的指令默认 **on**；"
                         "只想测速不想花墨迹就传 --loadout off")
    ap.add_argument("--entry-node", choices=("on", "off"), default="on",
                    help="首入楼节点总闸（回退开关，不必改代码）")
    ap.add_argument("--from", dest="from_state", default=None,
                    help="起始状态（默认 config.INITIAL_STATE=Prepare）。"
                         "现场若停在结算页，`run_once` 的全局检查会自动转 Settle 收尾")
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--out", default="logs/runprobe")
    ap.add_argument("--log-file", default="logs/_speed.log")
    args = ap.parse_args()

    sx, sy = (float(v) for v in args.start.split(","))
    # ★ 灰度开关：**与 `main.py run` 同一口径**（同一个 config 就地覆盖）
    config.LOADOUT["enabled"] = (args.loadout == "on")
    config.ENTRY_NODE["enabled"] = (args.entry_node == "on")
    out = os.path.join(ROOT, args.out)
    os.makedirs(out, exist_ok=True)
    cap = inp = motion = None
    probe = None

    def log(msg):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        print(line)
        try:
            lp = os.path.join(ROOT, args.log_file)
            with open(lp, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    open(os.path.join(ROOT, args.log_file), "w", encoding="utf-8").close()

    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        log("实例 %s  %sx%s" % (args.inst, cap.width, cap.height))
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)
        motion = mo.KeyMotion.from_config(inp, config.MOTION,
                                          touch_cfg=config.TOUCH, log=log)
        quota = guard.Quota(daily_max=config.DAILY_ROUND_LIMIT, stage=args.stage,
                            log_path=os.path.join(config.LOG_DIR, "rounds.jsonl"))
        ctx = st.Context(cap, inp, log_path=os.path.join(ROOT, args.log_file),
                         quota=quota, motion=motion,
                         cfg=dict(guide_debounce=config.GUIDE_DEBOUNCE),
                         strict=False)
        ctx.entry_start_waypoint = 0
        act = Act(quota, log=log)
        log("[转向] 通道预热：%s" % motion.warm_up_touch())
        sampler = interact.BadgeSampler(poll=config.INTERACT["chest_poll"],
                                        stale=config.INTERACT["chest_stale"], log=log)
        ctx.badge_sampler = sampler
        sampler.start()
        ctx.interact_policy = interact.InteractPolicy(
            door_cd=config.INTERACT["door_cd"], chest_cd=config.INTERACT["chest_cd"],
            chest_stale=config.INTERACT["chest_stale"],
            pickup_poll=config.INTERACT["pickup_poll"], log=log)

        sm = st.StateMachine(ctx, args.from_state or config.INITIAL_STATE)
        for cls in task_states.ALL:
            sm.register(cls())

        walker = None
        if args.in_game:
            # ---- ★ 接管模式：角色**已在局内**（上一轮就是把局跑到这一步崩掉的）----
            #   价值：不必再花一局重跑"大厅→准备→对准→穿门"那一分钟。
            #   代价：拿不到上一次进程里 `EntryNode` 的标定向量 ⇒ **自己补一次标定**
            #         （固定映射在真机上差过 30°，不标定就会走偏）。
            log("接管模式：假定角色已在局内室外（不驱动状态机）")
            # 接管时先记账，否则这局不在 rounds.jsonl 里（等于白跑）
            try:
                q = ctx.quota
                if not q.round_active:
                    log("[对局] 接管已存在的对局并记账：%s"
                        % q.start_round(observed=True, origin="probe_takeover")["round_id"][:8])
            except Exception as e:
                log("[对局] 接管记账失败（继续）：%s: %s" % (type(e).__name__, e))

        # ---- 阶段 2：等方向标定完成，立刻接管测速 ----
        # ★ 为什么要**卡在标定完成那一刻**接管，而不是固定等 9 秒：
        #   标定完 `EntryNode` 会接着往门外点走。等太久角色就贴到墙根/门框上了，
        #   那时控位会被挡（上一版就是这么把读数测成 0 的）⇒ 越早接管越好。
        #   判据用 `phase`（open_map → calib → walk）：一旦不再是"开图/标定"，
        #   说明标定环节已收工（成功、回退、或标定被关掉都算），且**还没开始行走**。
        if args.in_game:
            pass
        else:
            log("阶段1：驱动状态机到室外（最多 %.0fs）…" % args.reach_sec)
            reached = drive(sm, ctx, args.reach_sec,
                            stop_when=lambda: sm.current == "EntryNode", log=log)
            if not reached:
                log("!! %.0fs 内没到 EntryNode（当前 %s）→ 放弃" % (args.reach_sec, sm.current))
                return 1
            log("已在室外，当前状态 %s" % sm.current)

            def _calib_done():
                c = getattr(ctx, "entry_node_controller", None)
                if c is None:
                    return False
                return getattr(c, "phase", None) not in ("open_map", "calib", "idle")
            drive(sm, ctx, 30.0, stop_when=_calib_done, log=log)
            try:
                motion.stop()
            except Exception as e:
                log("松键异常：%s" % e)

            # 复用本局标定好的按键向量（比世界轴回退映射准；失败则 None 自动回退）
            ctrl = getattr(ctx, "entry_node_controller", None)
            if ctrl is not None:
                walker = getattr(ctrl, "walker", None)
        if walker is not None and getattr(walker, "vec_w", None):
            log("复用本局标定向量：%s" % node_nav.vector_report(walker.vec_w, walker.vec_d))
        elif not args.in_game:
            log("⚠️ 拿不到本局标定向量 → 控位回退固定映射（可能走偏，读数打折）")
        probe = Probe(cap, inp, out, log=log, walker=walker)
        probe.start = (sx, sy)
        allowed, why = quota.can_act()
        if not allowed:
            log("!! 配额不放行（%s）→ 跳过测速，直接交还" % why)
        elif not probe.ensure_map():
            log("!! 地图打不开 → 放弃测速")
        else:
            log("初始 base=%s" % (probe.position(),))
            if args.in_game:
                # 接管模式：拿不到旧进程的标定 ⇒ **自己补一次**
                log("接管模式：就地补一次方向标定（固定映射在真机差 30°+）")
                probe.calibrate()
            probe.unstick()
            save(out, "20_after_unstick.png", probe.frame())
            probe.run_sequence(args.pulse)
            probe.verdict()
            probe.ensure_running_off()

        if args.probe_only:
            log("--probe-only：测速结束。")
            return 0

        # ---- 阶段 3：交还状态机，继续跑完整链路 ----
        log("\n阶段3：交还状态机继续跑（最多 %.0fs）…" % args.tail_sec)
        try:
            motion.stop()
        except Exception:
            pass
        try:
            from core import nav as _nav
            if probe.map_open():
                log("关图后交还（地图是不透明覆盖层，留着会污染固定屏位判据）")
                _nav.close_map(ctx, act, log=log)
        except Exception as e:
            log("关图异常：%s: %s" % (type(e).__name__, e))
        if args.in_game:
            # ★ 接管模式的交接点：这局**还没进楼**就把控制权交回节点，
            #   让"测速之后接着走完整链路"真的发生（而不是从大厅重新开始）。
            #   `sm.transition("EntryNode")` → `EntryNodeState.enter()` 会自己
            #   建控制器并 `begin()`（本进程内没有旧状态，正好由它接管）。
            if not getattr(ctx, "entry_node_done", False):
                log("接管模式：进楼未完成 → 交回 EntryNode 继续（测速后接着走完整链路）")
                ctx.entry_node_requested = True
                try:
                    sm.transition("EntryNode")
                except Exception as e:
                    log("转 EntryNode 失败（改交 Explore）：%s: %s" % (type(e).__name__, e))
                    sm.current = "Explore"
            else:
                log("接管模式：已进楼 → 交回 Explore")
                sm.current = "Explore"
        drive(sm, ctx, args.tail_sec,
              stop_when=lambda: sm.current in ("Submit", "Settle"), log=log)
        log("收工：状态=%s entry_done=%s 被拦动作=%d"
            % (sm.current, getattr(ctx, "entry_node_done", None), act.blocked()))
        return 0
    except Exception as e:
        log("[FAIL] %s: %s" % (type(e).__name__, e))
        return 1
    finally:
        # ★ 键盘有状态：shift 忘了关会让角色一路狂奔。
        #   ⚠️ 这里**只松键、绝不再 tap** —— 若 shift 真是 toggle 语义，
        #      在收尾处补一次 tap 恰好会把奔跑**打开**（方向正好是反的）。
        #      真正的"确认奔跑已关"由 `ensure_running_off()` 闭环负责
        #      （先确认能走，再看速度，超门限才 tap）。
        if motion is not None:
            try:
                motion.stop()
            except Exception:
                pass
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
        log("证据目录 -> %s/" % os.path.relpath(out, ROOT))


if __name__ == "__main__":
    sys.exit(main())
