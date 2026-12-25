# -*- coding: utf-8 -*-
"""移动意图层：**键盘长按 WASD** 移动 + **触摸拖动**转向。

★★ 2026-09-27 第二次重写（这次是**结构性**的，不是调参）★★
    第一版 `TapRunMotion` 把移动建模成「点按 toggle 奔跑 + 右半屏滑动转向」，
    依据是当时以为「加页手记手游端**没有摇杆长按式自动奔跑**，只有点按 toggle」。
    **那个前提已经作废**：MuMu 的第五人格**键位和 PC 一样**，而 `core/input.py`
    早就有 IPC 键盘通道（`nemu_input_event_key_down/_up`，传的是 **PC 扫描码**，
    经 MuMu 自己的键位映射 → **等价真人按键**）。
    → 移动的正解就是**按住 W/A/S/D**、`Shift` 奔跑，**全程不需要任何屏幕坐标**。
      （`w` 已实测：按住 1.2s → 场景整体向前推进；见 `input.IDV_KEYS["forward"]`。）

    ── 转向仍然是**触摸拖动**，这一点没变，而且**已经真机标定过** ──
    IPC 导出符号只有 `touch / key / text`，**没有 mouse 事件**
    → 视角只能靠**在无鼠标模式下拖动屏幕**（用户 2026-09-27 确认）。
    这不是猜测：`tools/assist.py::_calibrate_turn`（F4）在真机上量过
    「右拖 200px ⇒ 视角顺时针转约 18.4°」→ `AIM_GAIN = 0.092 °/px`，
    之后 `aim_at_threat` 用它对准雷达上的怪再出刀，**用户实战确认可用**。
    → 本文件把**同一个通道**收进一层供状态机共用。⚠️ 不要把 assist 的实现再抄一份：
      真源是 `tools/assist.py::TURN_ANCHOR / AIM_GAIN`，`config.MOTION` 与它对齐。

⚠️ 键盘事件是**有状态**的：按下去不松，键就一直按着。
   所以 `move()` 只在「该按的键集合」发生变化时才发事件，并且
   **`stop()` 必须能被调用**（上层异常/退出时一定要松手，否则角色会一直往前走）。
"""
import time
from dataclasses import dataclass

import config

from . import humanize
from .input import IDV_KEYS, InputError

# 移动键：**单一真源**在 core/input.py::IDV_KEYS（MuMu 键位映射，PC 扫描码）
MOVE_KEYS = dict(
    forward=IDV_KEYS["forward"],   # w
    back=IDV_KEYS["back"],         # s
    left=IDV_KEYS["left"],         # a
    right=IDV_KEYS["right"],       # d
)
RUN_KEY = IDV_KEYS["run"]          # shift
_DIR_KEYS = frozenset(MOVE_KEYS.values())


# ---------- 奔跑切换键：统一可配置解析（2026-12-07 b33） ----------
# 四处「切奔跑态」共用（tasks/states.py::_arm_run / core/global_route.py 三处）：
#   RUN_ON_ENTRY["key"] 优先（shell/CLI 可注入 shift/capslock/c/mouse_*），
#   None/"" 回退旧 `method`（right_click | shift），再空回退 right_click。
_RUN_MOUSE_ALIASES = {
    "right_click": "right", "right": "right",
    "mouse_right": "right", "rmb": "right",
    "middle_click": "middle", "middle": "middle",
    "mouse_middle": "middle", "mmb": "middle",
    "mouse_x1": "x1", "x1": "x1", "mouse4": "x1", "xbutton1": "x1",
    "mouse_x2": "x2", "x2": "x2", "mouse5": "x2", "xbutton2": "x2",
}
_RUN_KEY_ALIASES = {
    "lshift": "shift", "rshift": "shift",
    "lctrl": "ctrl", "rctrl": "ctrl", "control": "ctrl",
    "lalt": "alt", "ralt": "alt",
}


def resolve_run_toggle_binding(rcfg=None, fallback_key="shift") -> tuple[str, str]:
    """把 RUN_ON_ENTRY 的 key/method 解析成 ("mouse", 键) 或 ("key", 键)。

    纯函数（不碰 ctx/不读全局）：`key` 优先，空则回退 `method`，再空回退
    `right_click`（旧默认）。鼠标别名 → ("mouse", right/middle/x1/x2)；
    其余非空令牌 → ("key", 小写键名，l/r 修饰键与 control 归一)。
    """
    cfg = rcfg if isinstance(rcfg, dict) else {}
    raw = cfg.get("key") or cfg.get("method") or "right_click"
    token = str(raw).strip().lower()
    if token in _RUN_MOUSE_ALIASES:
        return ("mouse", _RUN_MOUSE_ALIASES[token])
    if token:
        return ("key", _RUN_KEY_ALIASES.get(token, token))
    key = str(fallback_key or "").strip().lower() or "shift"
    return ("key", _RUN_KEY_ALIASES.get(key, key))


def trigger_run_toggle(ctx, act, gate, label, rcfg=None, *,
                       with_xy=True) -> tuple[bool, bool]:
    """按绑定发一次「切奔跑态」动作；返回 `(dispatched_ok, available)`。

    available=False ⇒ `ctx.inp` 没有对应 callable（调用方回退 shift/直接放弃）。
    with_xy=True 用 `right_click_xy`/`right_click_hold_ms` 带坐标调用；
    with_xy=False 保持旧零参调用签名（`fn.__name__ == "right_click"` 的旧断言不变）。
    键盘键（shift 等）走 `inp.key_tap(token)`。
    """
    cfg = rcfg if isinstance(rcfg, dict) else {}
    fallback_key = (getattr(config, "IDV_KEYS", None) or {}).get("run", "shift")
    kind, token = resolve_run_toggle_binding(cfg, fallback_key=fallback_key)
    xy = tuple(cfg.get("right_click_xy", (960, 540)) or (960, 540))
    try:
        hold_ms = int(cfg.get("right_click_hold_ms", 70) or 70)
    except (TypeError, ValueError):
        hold_ms = 70
    inp = getattr(ctx, "inp", None)
    if kind == "mouse" and token == "right":
        fn = getattr(inp, "right_click", None)
        if not callable(fn):
            return (False, False)
        if with_xy:
            ok = act(ctx, label, gate, fn, xy[0], xy[1], hold_ms=hold_ms)
        else:
            ok = act(ctx, label, gate, fn)
        return (bool(ok), True)
    if kind == "mouse":
        mc = getattr(inp, "mouse_click", None)
        if not callable(mc):
            return (False, False)
        ok = act(ctx, label, gate, mc, token, xy[0], xy[1], hold_ms=hold_ms)
        return (bool(ok), True)
    kt = getattr(inp, "key_tap", None)
    if not callable(kt):
        return (False, False)
    ok = act(ctx, label, gate, kt, token)
    return (bool(ok), True)


@dataclass
class Intent:
    """移动意图。各分量**互不排斥**（可以边走边转）。

    与旧版的区别：旧的 `running/turn_dx/target_norm` 是"点按 toggle / 点地面寻路"
    那套语义，已作废。现在是键盘语义 —— **按住方向键走，松开停**。
    """
    forward: int = 0          # +1 前进(w) / 0 不动 / -1 后退(s)
    strafe: int = 0           # +1 右移(d) / 0 不动 / -1 左移(a)
    run: bool = False         # 同时按住 shift（奔跑）。只在真的要移动时才按
    turn_dx: int = 0          # 横向拖动像素：**正 = 右转（顺时针）**
    turn_deg: float | None = None   # 给了度数就用它（按真机增益换算），**优先于** turn_dx


class KeyMotion:
    """键盘长按移动 + 触摸拖动转向。

    两个闸**分开**（旧版只有一个 `coords_ready`，语义已经不对了）：
        keys_ready  —— 键位通道是否可用。默认 **True**：`w` 已实测通过。
        turn_ready  —— 转向锚点与增益是否已标定。默认 **True**：真机 F4 标定过。
    任一为 False → 对应动作**抛异常**（不是静默），由上层 `_Base.act()` 的
    `READY` 闸门在更早的地方拦住 —— 见 `tasks/states.py`。
    """

    def __init__(self, inp, novice=None, fatigue=None,
                 turn_anchor=(1400, 540), deg_per_px=0.092, dead_zone_px=8,
                 max_step_px=350, keys_ready=True, turn_ready=True,
                 touch_cfg=None, log=None, turn_anchor_jitter_px=60,
                 step_sleep_s=0.0):
        self.inp = inp
        self.novice = novice or humanize.NoviceBehavior({})
        self.fatigue = fatigue or humanize.Fatigue()
        self.turn_anchor = (int(turn_anchor[0]), int(turn_anchor[1]))
        self.deg_per_px = float(deg_per_px)
        self.dead_zone_px = int(dead_zone_px)
        self.max_step_px = int(max_step_px)
        self.keys_ready = bool(keys_ready)
        self.turn_ready = bool(turn_ready)
        self._held = set()            # 当前**真的按着**的键（有状态，必须能对上）
        self.turn_count = 0
        self.pitch_count = 0          # 纵向俯仰拖动次数（与 turn_count 对称）
        self.pause_count = 0
        # ★★ 转向通道（2026-09-29 夜场 C 班）：`config.TOUCH` 传进来才启用 minitouch。
        #   `touch_cfg=None` ⇒ **旧行为一字不变**（转向走 `inp.drag`，即"反复 touch_down"
        #   那条已知会失效的路）—— 离线回归与老工具都走这条，所以它们不受影响。
        self.touch_cfg = dict(touch_cfg or {})
        self.log = log or (lambda m: print(m))
        self._mt = None               # MiniTouch 实例（惰性构造）
        self._mt_tried = False        # 只尝试启动一次（失败就别每拍都去折腾 adb）
        self._touch_error = None      # 失败后禁止回退到已知会挥刀的 IPC 拖动
        self.min_step_px = int(self.touch_cfg.get("min_step_px", 0) or 0)
        self.swipe_ms = int(self.touch_cfg.get("swipe_ms", 250) or 250)
        self.swipe_steps = int(self.touch_cfg.get("swipe_steps", 4) or 4)
        self.touch_backend = "ipc"    # 实际生效的通道（日志/回归用）
        # ★★★ 锚点抖动（2026-09-30 真机）：同一起点的重复 swipe **会被游戏忽略**
        #   （`logs/_mapref/exp_turn_dedup.py`：同锚点第二次 Δ=0，**换锚点立刻恢复**）。
        #   `0` ⇒ 永远用基准锚点（旧行为，D006 可回退）。
        self.turn_anchor_jitter_px = int(turn_anchor_jitter_px or 0)
        # ★★★ 帧间节流（2026-11-24 真机）：单次大位移（>=80~160px）会被游戏引擎尖峰滤波
        #   **整包吞掉**（实测位移 0.0px、NCC=0.979），拆成 <=20px 且段间留 20ms 后 200+ 步 0 丢包。
        #   `0.0` ⇒ 不发 sleep（旧紧循环，D006 可回退）。
        self.step_sleep_s = float(step_sleep_s or 0.0)
        # ★ A5b 转向速率上限（2026-12-11）：1s 滑动窗口内累计角度（D006 可回退）。
        self._turn_deg_pts = []


    # ---------- 构造 ----------
    @classmethod
    def from_config(cls, inp, cfg, novice=None, fatigue=None, touch_cfg=None, log=None):
        """按 `config.MOTION` 构造（`touch_cfg=config.TOUCH` 时才启用 minitouch 转向）。

        为什么要有它：`main.py` 与 `tools/replay_fsm.py` 各写一遍构造参数 =
        迟早会出现"线上和回放用的不是同一套参数"。走这个口子就不会。
        （`core/` 不 import 根目录的 `config`，所以 `cfg` 由调用方传进来。）
        ⚠️ `touch_cfg=None` ⇒ 转向走 IPC（旧行为）—— 老工具/离线回归不受影响。
        """
        c = dict(cfg or {})
        return cls(inp, novice=novice, fatigue=fatigue,
                   turn_anchor=c.get("turn_anchor", (1400, 540)),
                   deg_per_px=c.get("deg_per_px", 0.092),
                   dead_zone_px=c.get("dead_zone_px", 8),
                   max_step_px=c.get("max_step_px", 350),
                   keys_ready=c.get("keys_ready", True),
                   turn_ready=c.get("turn_ready", True),
                   touch_cfg=touch_cfg, log=log,
                   turn_anchor_jitter_px=c.get("turn_anchor_jitter_px", 60),
                   step_sleep_s=c.get("step_sleep_s", 0.0))

    # ---------- 移动（长按 / 松开） ----------
    def wanted_keys(self, forward=0, strafe=0, run=False):
        """把「想往哪走」翻译成「该按哪些键」。纯函数，便于自测。"""
        ks = set()
        if forward > 0:
            ks.add(MOVE_KEYS["forward"])
        elif forward < 0:
            ks.add(MOVE_KEYS["back"])
        if strafe > 0:
            ks.add(MOVE_KEYS["right"])
        elif strafe < 0:
            ks.add(MOVE_KEYS["left"])
        if run and ks:               # 不移动时不空按 shift（没意义且更容易露馅）
            ks.add(RUN_KEY)
        return ks

    def move(self, forward=0, strafe=0, run=False):
        """按住/松开方向键。**只在变化时发事件**。返回 True 表示这次真的改了按键状态。

        为什么不是每次 `key_hold(w, 0.1)`：那会在每个 tick 松开又按下，
        角色会一顿一顿的，而且"周期性 down/up"本身就是很强的机器签名。
        """
        if not self.keys_ready:
            raise RuntimeError("键盘通道未就绪（keys_ready=False）：拒绝发移动键")
        want = self.wanted_keys(forward, strafe, run)
        release, press = self._held - want, want - self._held
        # 先松后按：避免出现「w 和 d 同时按着」的中间态（斜着走 vs 直着走会不同）
        try:
            for k in sorted(release):
                self.inp.key_up(k)
                self._held.discard(k)
            for k in sorted(press):
                # down 异常时无法保证宿主未收到事件，保留到 stop 确认释放。
                self._held.add(k)
                self.inp.key_down(k)
        except BaseException as original:
            try:
                self.stop()
            except Exception as cleanup:
                original.add_note(f"移动输入清理失败，需重试 stop(): {cleanup}")
            raise
        return bool(press or release)

    def stop(self):
        """尽力松键；失败键保留在 held 中并抛错，允许上层再次调用。"""
        errors = []
        for k in sorted(self._held):
            try:
                self.inp.key_up(k)
            except Exception as error:
                errors.append((k, error))
            else:
                self._held.discard(k)
        # 不在停止路径启动 minitouch；只清理已经存在的独立触摸通道。
        if self._mt is not None and hasattr(self._mt, "release_all"):
            try:
                self._mt.release_all()
            except Exception as error:
                errors.append(("minitouch", error))
        if errors:
            detail = "; ".join(f"{key}: {error}" for key, error in errors)
            raise InputError(f"移动键未全部释放 ({detail})") from errors[0][1]

    @property
    def held(self):
        return set(self._held)

    @property
    def is_moving(self):
        return bool(self._held & _DIR_KEYS)

    # ---------- 转向（PC 相对鼠标 / MuMu 触摸拖动） ----------
    def _windows_touch(self):
        backend = str(dict(self.touch_cfg or {}).get("backend", "ipc")).lower()
        return backend in ("windows", "pc", "relative")

    def _mtouch(self):
        """惰性构造 minitouch；配置要求该通道时，失败必须停止并报错。

        ★ 为什么要惰性 + 只试一次：`ensure_started()` 首次要 push 二进制、起进程、
        建转发（约 2~4s）。放在构造期会拖慢每次启动；每拍重试则会卡死主循环。
        失败一次就**记住**（本局不再折腾），不把转向变成 IPC 点击/挥刀。
        """
        tc = dict(self.touch_cfg or {})
        if str(tc.get("backend", "ipc")).lower() != "minitouch":
            return None
        if self._touch_error is not None:
            self._fail_touch(self._touch_error)
        if self._mt is not None:
            return self._mt
        if self._mt_tried:
            self._fail_touch("minitouch 已尝试但不可用；停止转向")
        self._mt_tried = True
        try:
            from .mtouch import MiniTouch
            mt = MiniTouch(adb=tc.get("adb"), serial=tc.get("serial"),
                           binary=tc.get("binary"), inst=tc.get("inst", 2),
                           port=tc.get("port", 1111), log=self.log)
            if not mt.ensure_started():
                raise InputError("minitouch 启动失败：%s；停止转向，禁止 IPC 拖动" %
                                 getattr(mt, "last_error", "原因未知"))
            self._mt = mt
            self.touch_backend = "minitouch"
            return self._mt
        except Exception as e:
            self._fail_touch("minitouch 不可用：%s；停止转向，禁止 IPC 拖动" % e, e)

    def _fail_touch(self, reason, cause=None):
        """保留已存在的触摸对象供清理，松移动键并报告通道失败。"""
        self._touch_error = reason
        self.touch_backend = "unavailable"
        error = InputError(reason)
        self.log("[转向] ⚠️ " + reason)
        try:
            self.stop()
        except Exception as cleanup:
            error.add_note("停止清理也失败，需重试：%s" % cleanup)
        raise error from cause

    def warm_up_touch(self):
        """提前把 minitouch 拉起来（可选）。返回实际生效的通道名。

        ★ 为什么要预热：`ensure_started()` 首次约 2~4s（push + 起进程 + 转发）。
        在**大厅阶段**预热，就不会在局内第一次转向时卡住主循环。
        """
        if self._windows_touch():
            self.touch_backend = "windows"
            return "windows"
        return "minitouch" if self._mtouch() is not None else "ipc"

    def turn(self, dx, human=False):
        """横向拖动 `dx` 像素转视角（正 = 右转/顺时针）。

        长距离拆成多段（单段 ≤ `max_step_px`）：一次拖过半个屏幕会被
        当成别的动作 / 出屏。`human=True` 时走贝塞尔轨迹（更像人，但精度略低）。

        配置 minitouch 时失败会松键并抛 InputError；只有显式 IPC 配置保留旧路径。
        """
        if not self.turn_ready:
            raise RuntimeError("转向未标定（turn_ready=False）：拒绝发转向拖动")
        dx = int(dx)
        if abs(dx) < self.dead_zone_px:
            return False
        if self._windows_touch():
            return self._turn_windows(dx)
        mt = self._mtouch()
        if mt is not None:
            return self._turn_minitouch(mt, dx)
        return self._turn_ipc(dx, human)

    def _recenter_after_turn(self):
        """b59: silently pull the cursor back to centre once a turn finishes.

        The child-session ``SetCursorPos`` path is denied, so the adapter uses a
        temporary ClipCursor snap (only ~4px of raw delta).  Never uses the
        SendInput absolute fallback here: that would cancel the turn itself.
        """
        cfg = dict(getattr(config, "PC_MOTION", {}) or {})
        if not bool(cfg.get("cursor_recenter_after_turn_enabled", False)):
            return
        recenter = getattr(self.inp, "recenter_cursor", None)
        if not callable(recenter):
            return
        try:
            recenter(allow_synthetic=False)
        except Exception:                      # noqa: BLE001
            pass

    def _turn_windows(self, dx):
        """PC 鼠标相对位移：不点击、不借用 MuMu 的触摸锚点。"""
        if not hasattr(self.inp, "move_relative"):
            self._fail_touch("Windows 输入缺少 move_relative；拒绝退到左键拖动")
        remaining = dx
        cfg = dict(getattr(config, "PC_MOTION", {}) or {})
        park_enabled = bool(cfg.get("cursor_park_enabled", False))
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            try:
                self.inp.move_relative(step, 0)
            except Exception as error:
                self._fail_touch("Windows 相对鼠标转向失败：%s；剩余 %dpx 已取消" %
                                 (error, remaining), error)
            remaining -= step
            self.turn_count += 1
            # ★ b55：每小步后静默把光标拉回屏幕中心，避免相对位移累积到屏幕边缘
            #   后镜头被「光标偏移」持续带偏（真机无输入漂移根因）。
            if park_enabled:
                park = getattr(self.inp, "park_cursor", None)
                if callable(park):
                    try:
                        ok = bool(park())
                    except Exception:              # noqa: BLE001
                        ok = False
                    if not ok and not getattr(self, "_park_fail_logged", False):
                        self._park_fail_logged = True
                        if self.log:
                            self.log("[转向] ⚠️ 光标居中复位未生效（SetCursorPos 被拒）；"
                                     "相对转向可能继续累积到屏幕边缘")
            # 拆段帧间节流：最后一段发完不再等；step_sleep_s=0.0 时完全不调用（D006 回退）。
            if remaining != 0 and self.step_sleep_s > 0:
                if hasattr(self.inp, "sleep_or_wait"):
                    self.inp.sleep_or_wait(self.step_sleep_s)
                else:
                    time.sleep(self.step_sleep_s)
        self._recenter_after_turn()
        return True

    def _turn_minitouch(self, mt, dx):
        """走 minitouch：`d → m… → u`（**真 move**）。"""
        # ① 「最小可识别位移」抬升（只做一次，避免下面拆段循环来回抵消 = 死循环）。
        #    依据：Android 的 click/drag 有 touchSlop，位移太小的拖动仍会被读成**点击**
        #    （= 无鼠标模式下的左键 = 挥刀）——跟线伺服每拍只有 13px。
        #    ⚠️ 标定前 `min_step_px=0`（不抬升，先保持原样）。
        if self.min_step_px > 0 and abs(dx) < self.min_step_px:
            dx = self.min_step_px if dx > 0 else -self.min_step_px
        ax, ay = self._next_anchor()
        remaining = dx
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            try:
                sent = mt.swipe((ax, ay), (ax + step, ay),
                                ms=self.swipe_ms, steps=self.swipe_steps)
            except Exception as error:
                self._fail_touch("minitouch 转向发送异常：%s；剩余 %dpx 已取消" %
                                 (error, remaining), error)
            if not sent:
                self._fail_touch("minitouch 转向发送失败：%s；剩余 %dpx 已取消" %
                                 (getattr(mt, "last_error", "原因未知"), remaining))
            remaining -= step
            self.turn_count += 1
        return True

    def _next_anchor(self):
        """给这一条 swipe 选一个锚点：**在基准锚点附近轮换**，避开"同点重复手势"。

        ★★★ 2026-09-30 真机实测（`logs/_mapref/exp_turn_dedup.py`）──────────
        现象：**同一方向连续发两次 swipe，第二次完全无效**（Δ=0），
        而**换一个锚点后立刻恢复**（Δ=+82）：
            命令 +6° → Δ = **-325**（动了）
            命令 +6°（紧接，同锚点） → Δ = **0**   ← 无效
            命令 -6° → Δ = **+327**（换方向又动了）
            命令 +6°（**等 1.5s** 后，同锚点） → Δ = **0**   ← 等也没用
            命令 +6°（**换锚点**） → Δ = **+82**  ← 恢复！
        ⇒ 不是"等得不够久"，也不是"游戏限位"，而是**同一个起点的重复手势被去重**。
        为什么这条特别致命：`EnterGate.ALIGN` 的偏差**经常需要连续同向修正**
        （门一直在准心同一侧），于是第二、第三条命令**静默失效、偏差纹丝不动**，
        而循环还在转 → 看起来就是"越转越僵、转到超时"（真机第 4 局 32 条命令未收敛）。
        ⚠️ **可回退**：`turn_anchor_jitter_px=0` ⇒ 永远用基准锚点（旧行为，D006）。
        """
        j = int(self.turn_anchor_jitter_px)
        if j <= 0:
            return self.turn_anchor
        seq = self._anchor_seq = getattr(self, "_anchor_seq", 0) + 1
        # 在 [-j, +j] 上按固定序列轮换（不用随机，便于复现与回归）
        offset = ((seq % 3) - 1) * j          # → -j, 0, +j 循环
        ax = max(1, min(1919, self.turn_anchor[0] + offset))
        return (ax, self.turn_anchor[1])

    def _turn_ipc(self, dx, human=False):
        """旧路径（IPC 反复 touch_down）。⚠️ 真机实测：游戏读成**点击 = 挥刀**，视角不转。"""
        ax, ay = self.turn_anchor
        remaining = dx
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            self.inp.drag((ax, ay), (ax + step, ay),
                          total_ms=min(450, 150 + abs(step)), human=human)
            remaining -= step
            self.turn_count += 1
        return True

    def turn_deg(self, deg, human=False):
        """按度数转（用真机标定的 `deg_per_px` 换算）。"""
        deg = self._cap_turn_deg(float(deg))
        return self.turn(int(round(deg / self.deg_per_px)), human=human)

    def _cap_turn_deg(self, deg):
        """A5b：1s 滑动窗口内累计转角不超 `turn_deg_per_sec_cap`；超限截断记 `turn_cap`。

        D006：`turn_rate_cap_enabled=False` ⇒ 原样返回，旧行为一字不变。
        """
        sg = getattr(config, "STOP_GATE", None) or {}
        if not bool(sg.get("turn_rate_cap_enabled", True)):
            return deg
        cap = float(sg.get("turn_deg_per_sec_cap", 720.0) or 0.0)
        if cap <= 0 or deg == 0:
            return deg
        now = time.monotonic()
        self._turn_deg_pts = [(t, d) for (t, d) in self._turn_deg_pts if now - t < 1.0]
        used = sum(d for _, d in self._turn_deg_pts)
        raw = deg
        if abs(raw) + abs(used) > cap:
            allowed = max(0.0, cap - abs(used))
            deg = -allowed if raw < 0 else allowed
            self.log("[turn_cap] 转向速率截断: 原始 %+.1f° → 截断 %+.1f°"
                     "（1s 已用 %.1f°/上限 %.1f°）" % (raw, deg, used, cap))
        self._turn_deg_pts.append((now, deg))
        return deg

    # ---------- 俯仰（纵向视角；与 turn 系列完全对称） ----------
    # 方向约定（2026-12-03 PC 3D 实拍坐实）：
    #   dy > 0 / deg > 0 = 低头向下看（鼠标向下）；
    #   dy < 0 / deg < 0 = 抬头向上看（鼠标向上）。
    # 通道与 turn 一致，只把位移换到 y 轴；俯仰不改水平朝向，上层无需重标定 WASD。
    def pitch(self, dy, human=False):
        """纵向拖拽 `dy` 像素调俯仰（正 = 低头向下看）。

        长距离同样按 `max_step_px` 拆段；`human=True` 仅 IPC 路径生效。
        配置 minitouch 时失败会松键并抛 InputError；只有显式 IPC 配置保留旧路径。
        """
        if not self.turn_ready:
            raise RuntimeError("转向未标定（turn_ready=False）：拒绝发俯仰拖动")
        dy = int(dy)
        if abs(dy) < self.dead_zone_px:
            return False
        if self._windows_touch():
            return self._pitch_windows(dy)
        mt = self._mtouch()
        if mt is not None:
            return self._pitch_minitouch(mt, dy)
        return self._pitch_ipc(dy, human)

    def _pitch_windows(self, dy):
        """PC 鼠标相对位移（纵向）：不点击、不借用 MuMu 的触摸锚点。"""
        if not hasattr(self.inp, "move_relative"):
            self._fail_touch("Windows 输入缺少 move_relative；拒绝退到左键拖动")
        remaining = dy
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            try:
                self.inp.move_relative(0, step)
            except Exception as error:
                self._fail_touch("Windows 相对鼠标俯仰失败：%s；剩余 %dpx 已取消" %
                                 (error, remaining), error)
            remaining -= step
            self.pitch_count += 1
            # 拆段帧间节流：最后一段发完不再等；step_sleep_s=0.0 时完全不调用（D006 回退）。
            if remaining != 0 and self.step_sleep_s > 0:
                if hasattr(self.inp, "sleep_or_wait"):
                    self.inp.sleep_or_wait(self.step_sleep_s)
                else:
                    time.sleep(self.step_sleep_s)
        self._recenter_after_turn()
        return True

    def _pitch_minitouch(self, mt, dy):
        """走 minitouch：`d → m… → u`，仅沿 y 轴（同 `_turn_minitouch`）。"""
        if self.min_step_px > 0 and abs(dy) < self.min_step_px:
            dy = self.min_step_px if dy > 0 else -self.min_step_px
        ax, ay = self._next_anchor()
        remaining = dy
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            try:
                sent = mt.swipe((ax, ay), (ax, ay + step),
                                ms=self.swipe_ms, steps=self.swipe_steps)
            except Exception as error:
                self._fail_touch("minitouch 俯仰发送异常：%s；剩余 %dpx 已取消" %
                                 (error, remaining), error)
            if not sent:
                self._fail_touch("minitouch 俯仰发送失败：%s；剩余 %dpx 已取消" %
                                 (getattr(mt, "last_error", "原因未知"), remaining))
            remaining -= step
            self.pitch_count += 1
        return True

    def _pitch_ipc(self, dy, human=False):
        """旧 IPC 路径（同 `_turn_ipc`，仅沿 y 轴）。"""
        ax, ay = self.turn_anchor
        remaining = dy
        while remaining:
            step = max(-self.max_step_px, min(self.max_step_px, remaining))
            self.inp.drag((ax, ay), (ax, ay + step),
                          total_ms=min(450, 150 + abs(step)), human=human)
            remaining -= step
            self.pitch_count += 1
        return True

    def pitch_deg(self, deg, human=False):
        """按度数调俯仰（用与 `turn_deg` 相同的 `deg_per_px` 换算）。"""
        return self.pitch(int(round(float(deg) / self.deg_per_px)), human=human)

    # ---------- 意图执行 ----------
    def apply(self, intent, guard=None):
        """执行一个意图。返回实际做了什么（字符串），便于日志与自测。

        顺序：**先扫视 → 再转向 → 最后走**。
        「先转向再走」是有意的：边走边转画的是弧线，真人过门/绕柱子时是"先看准再直走"。
        """
        if guard is not None:
            ok, why = guard.can_act()
            if not ok:
                raise RuntimeError(f"守护层拦截：{why}")

        wants_move = bool(intent.forward or intent.strafe)

        # 1) 偶尔"停下来看方向"（真人特征，只在真的要移动时才有意义）
        if wants_move:
            p = self.novice.pause_seconds()
            if p > 0:
                self.pause_count += 1
                self.stop()
                self.inp.sleep_or_wait(p * self.fatigue.speed_factor)
                return "pause"
        elif not intent.turn_dx and intent.turn_deg is None:
            # 不走也不转 → 一定松手（别让键卡住往前走）
            self.stop()
            return "idle"

        # 2a) 偶尔左右扫视 —— 扫完**回正**，净转角为 0（只是"看了一眼"）
        look = self.novice.look_around_dx()
        if look:
            self.turn(look)
            self.turn(-look)

        # 2b) 转向到目标
        dx = 0
        if intent.turn_deg is not None:
            dx = int(round(float(intent.turn_deg) / self.deg_per_px))
        elif intent.turn_dx:
            dx = int(intent.turn_dx)
        if dx:
            over = self.novice.overshoot_offset()      # "修正不及时"：转过头一点
            dx += int(over or 0)
            dx = int(dx * self.fatigue.speed_factor)
            turned = self.turn(dx)
        else:
            turned = False

        # 3) 移动：长按 / 松开
        #    返回值看的是「现在是不是真的在走」，不是「这一拍有没有新按下去」——
        #    键盘是有状态的，第二拍 onward 都不再有键盘事件，但它确实一直在走。
        moved = False
        if wants_move:
            self.move(intent.forward, intent.strafe, intent.run)
            moved = self.is_moving

        if moved and turned:
            return "move+turn"
        if moved:
            return "move"
        if turned:
            return "turn"
        return "idle"

    def close(self):
        """退出前务必调到 —— 否则角色会一直按着 W 往前走。"""
        try:
            self.stop()
        finally:
            if self._mt is not None:
                self._mt.close()
