# -*- coding: utf-8 -*-
"""嗅盒策略（提神嗅盒）：**只在负重时自动开** + 开了就跑。

主人的 ground truth（原话；跨 2026-09-27 / 2026-09-29 三次）：
  · 「**123 都是提神嗅盒，4 是武器**」 —— 槽位语义，**每局固定**
  · 「手持嗅盒时**点左键 = 启用 / 取消嗅盒**，**不是攻击**」
  · 「**切武器会把嗅盒 buff 顶掉**（加速 / 免体力消失）→ 接战后要重新启用」
  · 「负重（大）时体力消耗越快、移动速度越慢 → 用提神嗅盒**抵消体力消耗**」
  · 「**开启嗅盒时应该要跑动才对，不然浪费了**」（2026-09-29 真机反馈）
  · ★★ 2026-09-29 **第三次修正**：「**嗅盒还是别开局开，只有负重的时候再开**，
    开局默认检测道具选择 4 号位的武器，嗅盒**只是加速**，我们先测**无嗅盒的稳定路线**，
    再把加入嗅盒功能做成**可打开关闭的开关**。」
    ⇒ 三层落地：① 总闸 `config.SNIFF["enabled"]` **默认 False**（先跑无嗅盒路线）；
      ② 开局手持由 `config.WEAPON_ON_ENTRY` 切成 **4 号位武器**（不归本模块管，
        在 `tasks/states.py::Explore` 里做）；③ 本模块加 `min_enter_sec` 开局冷却 +
        `load_confirm` 负重去抖，把"开局误开"从根上掐掉（依据见 `config.SNIFF` 注释）。

⇒ 本模块干三件事：
  ① `tick()`：负重 ≥ 中等（**连续 `load_confirm` 次同档**）**且**已过 `min_enter_sec`
     开局冷却**且**嗅盒没开着 → 换上嗅盒（按 1/2/3）+ 点左键启用。
     纪律 = **读 → 判 → 按 → 复读校验**，**绝不盲按** —— 左键是 **toggle**，
     盲按会把**已经开着**的 buff 关掉（本项目吃过的亏，见 MEMORY「颜色/图像」段末那条）。
  ② `.active`：暴露"嗅盒此刻在不在生效"，供 `Explore` 决定**要不要按住 shift 跑**
     （`core/motion.py::Motion.move(..., run=True)` 早就支持，一直没人调用过）。
  ③ ★ 2026-09-29 真机实测后加的**两道"别把 buff 自己顶掉"的闸**（都只挡"动手"那一拍）：
     · `off_confirm`：`active` 必须**连续** N 次报"没开"才算真没了 ——
       因为条长会随耐久变短，短到 `ITEM_BAR_MIN_PX` 附近时读**就地抖**
       （真机上**没有任何按键**也翻了 12 次）；单看一拍动手＝拿噪声当信号。
     · `hold_sec`：刚开成功后的冷却期内**绝不重复按** —— 真机日志里
       `✔ 已启用` → 1 秒后 `buff 在 → 没了` → 立刻又 `换上嗅盒（按 1）`，
       而**按槽位键会切手持**（主人 ground truth：「切武器会把嗅盒 buff 顶掉」）
       ⇒ 开→被自己顶掉→再开，**白烧嗅盒**（主人原话：「嗅盒也浪费了」）。
     实证与完整推导见 `config.SNIFF` 那段注释（含四条独立验证 + 抖动时间线）。

⚠️ 与 `tools/assist.py::plan_load_sniff` / `_enable_sniff_for_load` **同源** ——
   那份是**真机跑过**的原型，本模块是"搬进状态机主链"的版本。
   两边各留一份回归（`tools/selftest.py` 的 `[38]` 段 / assist 的 `test_load_sniff`），
   **合并是待办**（理由同 MEMORY 里 `try_interact` 那条：两份等价实现迟早漂移）。
   ⚠️ 两边**已漂移**：本模块的 `min_enter_sec` / `load_confirm` 两道闸 assist 那份**没有**
      （它是"主人手动按开关"的原型，不存在开局窗口问题）。
"""

import time

import config

# ---- 常量（来源：tools/assist.py，主人指定）----
SNIFF_SLOTS = ("1", "2", "3")     # 提神嗅盒（4 = 武器、alt = 夜视仪）
WEAPON_SLOT = "4"
ATTACK_PT = (960, 500)            # 点左键的落点：屏幕中央，避开底部技能栏 (y>960) 与右侧 UI

_SLOTS = None
_LOADS = None


def _slots_reader():
    global _SLOTS
    if _SLOTS is None:
        from . import hud
        _SLOTS = hud.ItemSlotReader()
    return _SLOTS


def _load_reader():
    global _LOADS
    if _LOADS is None:
        from . import hud
        _LOADS = hud.LoadReader()
    return _LOADS


def _gate(name="sniff", default=True):
    """读 `tasks.states.READY[...]` 的闸门值。

    `tasks.states` 会 import 本模块的**调用方** → 顶层 import 会成环，
    所以在函数里回读（同 `core/nav.py::_gate` 的做法）。
    读不到时用 default：本链的动作全有 `config.SNIFF["enabled"]` 这道总闸兜底。
    """
    try:
        from tasks.states import READY
        return bool(READY.get(name, default))
    except Exception:
        return bool(default)


def plan_load_sniff(load, sniff, tiers=("heavy", "medium"), weapon_slot=WEAPON_SLOT,
                    load_streak=0, load_confirm=0, enter_sec=None, min_enter_sec=0.0):
    """纯函数（零副作用 → 可离线单测）：要不要"换上嗅盒并点左键"？返回 `(act, slot, why)`。

    `load`  = `hud.LoadReader.read()` → `{"load": "heavy"/"medium"/"light"/None, ...}`
    `sniff` = 本模块 `_read()` 的嗅盒读数 → `{"active","slot","usable","depleted",...}`

    ★ 为什么单独抽成纯函数：这条链有**一个危险方向** —— 左键是 toggle，按错了会把
      **开着**的 buff 关掉。所以"要不要按 / 按哪个槽"必须能被离线断言。
    ★ 为什么"已开着 → 不碰"写死在触发档判断之后、动手之前：这是危险方向的**结构性封堵**，
      只要嗅盒开着，本函数就不可能返回 act=True。

    ★★ 2026-09-29 新增**两道"别开局开"的闸**（主人原话：「**嗅盒还是别开局开**，
      只有负重的时候再开」）—— 都由调用方喂状态，本函数保持纯：
        · `load_streak` / `load_confirm`：负重档必须**连续** `load_confirm` 次读到同一档。
          为什么：`LoadReader` 在**非局内画面**上会误报 `medium`（离线复扫：大厅
          「开始推演」、整备房间帧一律读出黄 1800~4840 px），出生房间又**有**局内 HUD
          ⇒ 单拍读数不能当信号。
        · `enter_sec` / `min_enter_sec`：进局后这么久内**一律不开** —— 开局那一段
          （出生房间 / 门刚开）的负重读数整段不可信，直接把窗口封掉更省事。
      默认值 `(load_confirm=0, min_enter_sec=0.0)` = **关掉这两道闸**（老行为不变，
      保护既有离线用例）。
    """
    lv = (load or {}).get("load")
    if lv is None:
        return False, None, "负重读不到（非局内 / ROI 越界）→ 不碰"
    # ★ 闸一：开局冷却（进局后前 `min_enter_sec` 秒，怎么读都不算数）
    if min_enter_sec > 0 and enter_sec is not None and enter_sec < min_enter_sec:
        return False, None, ("进局才 %.1fs（< %.0fs 的开局冷却）→ **开局阶段不碰嗅盒**"
                             "（出生房间/门刚开时负重读数实测会误报 medium）"
                             % (enter_sec, min_enter_sec))
    # ★ 闸二：负重读数去抖（单拍不算数，必须连续同档）
    if load_confirm > 0 and load_streak < load_confirm:
        return False, None, ("负重=%s 只**连着**读到 %d 次（< %d 次）→ 先不用"
                             "（单拍可能是场景暖色误报，`LoadReader` 在非局内会假 medium）"
                             % (lv, load_streak, load_confirm))
    if lv not in tiers:
        return False, None, ("负重=%s（不在触发档 %s）→ 不用嗅盒抵消"
                             % (lv, tuple(tiers)))
    if (sniff or {}).get("active"):
        return False, None, ("嗅盒**已开着**（槽%s）→ 不碰"
                             "（左键是 toggle，盲按会把它关掉）"
                             % (sniff or {}).get("slot"))
    usable = list((sniff or {}).get("usable") or [])
    if not usable:
        return False, None, ("三个嗅盒槽**全耗尽**（%s）→ 换上去也没用：不空按；"
                             "**绝不误按武器槽 %s** —— 该去大厅点「维修全部」"
                             % ((sniff or {}).get("depleted") or "无条", weapon_slot))
    slot = usable[0]        # 三个槽是同一件道具（主人确认）→ 用第一个能用的
    return True, slot, ("负重=%s → 换上嗅盒（按 %s）并点左键启用，抵消体力消耗"
                        % (lv, slot))


class SniffPolicy:
    """嗅盒策略：自动开 + 开了就跑。跨状态复用（模块级单例，见 `policy()`）。"""

    def __init__(self, poll=0.6, settle=0.35, nochange_limit=2,
                 off_confirm=3, hold_sec=6.0,
                 load_confirm=3, min_enter_sec=20.0,
                 tiers=("heavy", "medium"), weapon_slot=WEAPON_SLOT, log=None):
        self.poll = float(poll)              # 读数节流（纯 cv2，单次 ~2ms）
        self.settle = float(settle)          # 按完键/点完左键等界面反应的秒数
        self.nochange_limit = int(nochange_limit)
        # ★ 2026-09-29 真机实测新增（见 config.SNIFF 那段长注释）：
        self.off_confirm = int(off_confirm)  # `active` 连续报 False 这么多次才算"真没了"
        self.hold_sec = float(hold_sec)      # 成功开起来后的冷却（期内不重复按）
        # ★★ 2026-09-29 主人第三次修正（「别开局开，只有负重的时候再开」）新增：
        self.load_confirm = int(load_confirm)      # 负重档必须连续同档这么多次才算数
        self.min_enter_sec = float(min_enter_sec)  # 进局后前这么多秒一律不开
        self.tiers = tuple(tiers)
        self.weapon_slot = str(weapon_slot)
        self.log = log

        # ---- 对外读数（Explore / FollowLine 读它们决定"跑不跑"）----
        self.active = False      # 嗅盒此刻在不在生效（黄条）
        self.slot = None         # 生效的槽
        self.usable = []         # 能用的嗅盒槽
        self.depleted = []       # 0 耐久 / 没有条的槽
        self.load = None         # 最近一次负重档
        self.why = ""            # 最近一次"为什么开 / 不开"

        # ---- 内部状态 ----
        self.disabled = False    # 连续失败 → 停用本链（不影响其余动作）
        self._at = 0.0           # 节流时间戳
        self._nochange = 0
        self._inited = False
        self._prev_active = False
        self._off_streak = 0     # `active` 连续报 False 的拍数（去抖）
        self._ok_at = 0.0        # 最近一次"确认开成功"的时间戳（冷却用）
        self._load_streak = 0    # 负重档**连续同档**的拍数（去抖，别拿单拍当信号）
        self._load_prev = None   # 上一拍的负重档
        self._enter_at = None    # 进局时刻（`Explore.enter` 通知；None = 还没进局）

    # ---------- 局生命周期（供状态机通知）----------
    def enter_raid(self, now=None):
        """**进局**通知：门刚开（`Explore.enter`）时调 —— 记录开局时刻。

        为什么需要它：`LoadReader` 在**出生房间 / 门刚开**那段会误报 `medium`
        （离线复扫：非局内画面一律读出黄 1800~4840 px）。`min_enter_sec` 冷却
        需要一个"现在离进局多久"的时间基准 —— 就是这里记的。
        ⚠️ **幂等**：只在"还没进局"时记一次。状态机里 `Explore → FollowLine → Explore`
           会反复进来，若每次都重置，冷却会无限顺延、嗅盒永远开不了。
        ⚠️ 回大厅/准备房间时由 `reset_raid()` 清空（下一局重新计时）。
        """
        if self._enter_at is None:
            self._enter_at = float(now) if now is not None else time.time()
            self._load_streak = 0
            self._load_prev = None
        return self._enter_at

    def reset_raid(self):
        """**离局**通知（回大厅/准备房间）：清掉进局时刻 → 下一局重新计冷却。"""
        self._enter_at = None
        self._load_streak = 0
        self._load_prev = None

    # ---------- 读数 ----------
    def _read(self, frame):
        """返回 `(load, sniff)`。任何异常都退化成"读不到"，**不抛**（主循环不能被读数打断）。"""
        sn = {"active": False, "slot": None, "usable": [], "depleted": [], "bars": {}}
        try:
            st = _slots_reader().read(frame)
        except Exception as e:
            if self.log:
                self.log("[嗅盒] 读道具槽失败: %s: %s" % (type(e).__name__, e))
            st = None
        if st:
            bars = st.get("bars") or {}
            badges = st.get("badges") or []
            sn["bars"] = bars
            sn["depleted"] = [s for s in SNIFF_SLOTS
                              if (s in badges)
                              or (bars.get(s) or {}).get("state") == "none"]
            sn["usable"] = [s for s in SNIFF_SLOTS if s not in sn["depleted"]]
            sn["slot"] = next((s for s in SNIFF_SLOTS
                               if (bars.get(s) or {}).get("state") == "active"), None)
            sn["active"] = bool(sn["slot"])
        try:
            load = _load_reader().read(frame)
        except Exception:
            load = {"load": None}
        return load, sn

    # ---------- 主循环 ----------
    def tick(self, ctx, now, act):
        """每帧调用（内部按 `poll` 节流）。返回 `(handled, note)`。

        `handled=True` = **这一拍发了动作**，调用方应让出这一帧
        （与 `core.nav.NavBrain.tick` 同契约）。
        """
        if self.disabled:
            return False, ""
        if now - self._at < self.poll:
            return False, ""
        self._at = now
        frame = getattr(ctx, "frame", None)
        if frame is None:
            return False, ""

        load, sn = self._read(frame)
        self.load = (load or {}).get("load")
        self.active = bool(sn.get("active"))
        self.slot = sn.get("slot")
        self.usable = list(sn.get("usable") or [])
        self.depleted = list(sn.get("depleted") or [])

        if self.log:
            if not self._inited:
                self._inited = True
                self.log("[嗅盒] 基线：%s｜可用槽 %s｜0 耐久槽 %s｜负重 %s"
                         % ("槽%s **启用中**" % self.slot if self.active else "没有嗅盒开着",
                            self.usable or "无", self.depleted or "无", self.load))
            elif self.active != self._prev_active:
                self.log("[嗅盒] ★ buff %s → %s"
                         % ("在" if self._prev_active else "没了",
                            "在" if self.active else "没了"))
        self._prev_active = self.active

        # ---- ★ 去抖：`active` 连续报 False 的拍数（2026-09-29 真机实测新增）----
        #   为什么必须去抖：条长会随耐久变短，短到 `ITEM_BAR_MIN_PX` 附近时
        #   `state` 就地在 active/none 之间翻 —— 真机上**没有任何按键**也翻（10:32:20~42 翻 12 次）。
        self._off_streak = 0 if self.active else self._off_streak + 1

        # ---- ★ 去抖：负重档**连续同档**的拍数（2026-09-29 主人「别开局开」）----
        #   `light` 也要计（它是"确实没负重"的**有效**读数）—— 只有换档才归零重数。
        #   注意：只在 `load_confirm` 开着时才需要，但计数本身很便宜（纯比较）。
        lv = (load or {}).get("load")
        self._load_streak = (self._load_streak + 1) if lv == self._load_prev else 1
        self._load_prev = lv

        enter_sec = None if self._enter_at is None else (now - self._enter_at)
        do, slot, why = plan_load_sniff(load, sn, self.tiers, self.weapon_slot,
                                        load_streak=self._load_streak,
                                        load_confirm=self.load_confirm,
                                        enter_sec=enter_sec,
                                        min_enter_sec=self.min_enter_sec)
        if do:
            since = now - self._ok_at
            if self._off_streak < self.off_confirm:
                do = False
                why = ("读数只连着报了 %d 次「没开」（< %d 次）→ **先不按**："
                       "`active` 会在阈值附近抖，拿噪声当信号只会白烧嗅盒"
                       % (self._off_streak, self.off_confirm))
            elif since < self.hold_sec:
                do = False
                why = ("刚开成功 %.1fs（< %.0fs 冷却）→ **不重复按**："
                       "按槽位键会切手持、把 buff **自己顶掉**" % (since, self.hold_sec))
        self.why = why
        if not do or act is None:
            return False, ""

        # ---- 执行：读→判→按→复读校验（绝不盲按）----
        if self.log:
            self.log("[嗅盒] %s" % why)

        # ① 换上手持（按槽位键是**幂等**的 → 无论当前手持啥都安全）
        if not act(ctx, "嗅盒①换上(按%s)" % slot, _gate(), ctx.inp.key_tap, slot):
            return False, ""            # 闸拦了 → 后面的步骤一个都不发

        time.sleep(self.settle)

        # ② 点左键 = toggle 启用（**唯一改状态的一步**）
        act(ctx, "嗅盒②点左键启用(槽%s)" % slot, _gate(),
            ctx.inp.tap, ATTACK_PT[0], ATTACK_PT[1])

        time.sleep(self.settle)

        # ③ 复读校验：黄条亮才算成。没亮**不许再点一次**（那是 toggle，会来回横跳）
        f3 = ctx.grab() if hasattr(ctx, "grab") else None
        if f3 is None:
            if self.log:
                self.log("[嗅盒] ⚠️ 校验帧抓不到 → 不下结论（下一轮重试）")
            return True, ""
        _, after = self._read(f3)
        self.active = bool(after.get("active"))
        self.slot = after.get("slot")
        self.usable = list(after.get("usable") or [])
        if self.active:
            self._nochange = 0
            self._off_streak = 0
            self._ok_at = now        # ★ 冷却计时从"确认开成功"那刻起算
            if self.log:
                self.log("[嗅盒] ✔ 已启用（槽%s 黄条亮）→ 探索期**按住 shift 跑**；"
                         "%.0fs 内不再碰它（防自己把 buff 顶掉）" % (slot, self.hold_sec))
            return True, ""
        self._nochange += 1
        if self.log:
            self.log("[嗅盒] ✘ 点了左键但没读到黄条（槽%s，现在可用槽 %s）→ **不连按**"
                     "；第 %d/%d 次" % (slot, self.usable, self._nochange, self.nochange_limit))
        if self._nochange >= self.nochange_limit:
            self.disabled = True
            if self.log:
                self.log("[嗅盒] ✗ 连续 %d 次没生效 → **停用嗅盒链**（其余动作照常）。"
                         "请主人看一眼手持物与底部 1/2/3 槽的黄条" % self._nochange)
        return True, ""


_POLICY = None


def policy(cfg=None, log=None):
    """模块级单例（跨状态复用）。

    同 `core.interact.InteractPolicy` / `core.nav.NavBrain` 的做法：
    状态机在 `Explore.enter()` 里重建实例，但嗅盒的"连续失败计数 / buff 状态"
    必须**跨状态活着**（否则 FollowLine→Explore 一切回就重新数、日志也重复报了）。
    """
    global _POLICY
    if _POLICY is None:
        c = dict(cfg if cfg is not None else (getattr(config, "SNIFF", {}) or {}))
        c.pop("enabled", None)          # 总闸不属于策略参数
        _POLICY = SniffPolicy(**c)
    if log is not None:
        _POLICY.log = log
    return _POLICY


def active():
    """便捷读法：嗅盒此刻在不在生效（策略还没建 → False）。"""
    return bool(_POLICY.active) if _POLICY is not None else False
