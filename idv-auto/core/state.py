"""决策层：分层状态机骨架。

加页手记一局的顶层状态（按用户的流程描述）：
    备战(选装备/修耐久/选智者/难度/开始)
      → 预备厅等待 → 进大门
      → 探索 ←──────────────┐
          ├ 搜刮(捡物/开箱)   │
          ├ 遭遇(识别怪物)    │
          ├ 机动(跳跃/闪避)   │
          └ 跟线(视觉伺服) ───┘
      → 撤离(G开地图/点引导/跟脚印)
      → 提交(回大厅提交)
      → 结算 → 循环

每个状态实现 enter / update / exit，update 返回下一个状态名或 None（停留）。
"""


class State:
    name = "State"

    def enter(self, ctx):
        pass

    def update(self, ctx):
        return None

    def exit(self, ctx):
        pass


class StateMachine:
    def __init__(self, ctx, initial, states=None, max_errors=5):
        self.ctx = ctx
        self.states = states or {}
        self.current = initial
        self.history = []
        self.errors = 0
        self.max_errors = max_errors
        self.running = False
        self._entered = False

    def register(self, state):
        self.states[state.name] = state
        return self

    def transition(self, name):
        if name not in self.states:
            raise KeyError(f"未注册的状态: {name}")
        cur = self.states.get(self.current)
        if cur:
            cur.exit(self.ctx)
        self.history.append(self.current)
        if len(self.history) > 200:
            self.history = self.history[-200:]
        self.current = name
        self.ctx.log(f"[FSM] -> {name}")
        self.states[name].enter(self.ctx)
        self._entered = True

    def run_once(self):
        # 保证进入状态时 enter() 一定被调用一次（无论从 run() 还是直接 run_once() 驱动）
        if not self._entered:
            self.states[self.current].enter(self.ctx)
            self._entered = True

        # ★ 2026-12-24（b54 真机）：先处理会吞掉游戏输入的全局模态弹窗
        #   （如「检测到您当前帧率过低，是否要降低画面精度？」）。
        #   本拍若认出了弹窗就直接跳过状态更新，避免角色在弹窗背后空转/误判卡死。
        dialog = getattr(self.ctx, "poll_blocking_dialog", None)
        if callable(dialog) and dialog():
            return self.current

        # ★ 全局检查：**本局是否已结束**（结算界面）。任何状态都可能撞上 ——
        #   状态机卡在等坐标/等样本时，游戏那边可能早就打完了（回放已复现该漏洞）。
        #   `Context.poll_settle` 里做了"便宜预筛（HUD 亮度）+ 节流"，所以每 tick 调也不贵。
        #   getattr 保护：离线测试用的鸭子类型 ctx 可能没有这个方法。
        watch = getattr(self.ctx, "poll_settle", None)
        if watch and self.current != "Settle" and "Settle" in self.states:
            if watch():
                self.ctx.log("[FSM] 全局检查命中：本局已结束（结算界面）→ Settle")
                self.transition("Settle")
                return self.current

        st = self.states[self.current]
        nxt = st.update(self.ctx)
        if nxt and nxt != self.current:
            self.transition(nxt)
        return self.current

    def run(self, tick=0.05, until=None):
        import time
        self.running = True
        while self.running:
            t0 = time.perf_counter()
            try:
                self.run_once()
            except Exception as e:
                self.errors += 1
                self.ctx.log(f"[FSM] 状态 {self.current} 异常: {type(e).__name__}: {e}")
                if self.errors >= self.max_errors:
                    self.ctx.log("[FSM] 连续异常过多，中止（避免把异常行为刷进游戏）")
                    break
            if until and until(self.ctx):
                break
            dt = time.perf_counter() - t0
            if dt < tick:
                time.sleep(tick - dt)


class Context:
    """贯穿所有状态的共享上下文。

    除了传数据，它还承载**安全闸门的记账**：
      · `quota`        —— 守护层（阶段/配额/强制休息，见 core/guard.py）
      · `strict`       —— True 时被拦的动作抛异常；False（observe 灰度）时只记录
      · `intents`      —— "想做但被拦"的清单。**observe 阶段的主要产物就是它**：
                          用户据此审阅"它打算干什么"，再决定是否晋级。
    """

    def __init__(self, cap, inp=None, cfg=None, log_path=None,
                 quota=None, motion=None, strict=False):
        self.cap = cap
        self.inp = inp
        self.cfg = cfg or {}
        self.frame = None
        self.session_start = None
        self.rounds = 0
        self.log_path = log_path
        self.notes = []

        # ---- 安全 / 感知（2026-09-27 随状态机一起落地）----
        self.quota = quota            # core.guard.Quota 实例；None = 不设闸（仅离线测试）
        self.motion = motion          # core.motion.KeyMotion 实例（键盘移动 + 拖动转向）
        self.strict = strict          # 见类 docstring
        self.blocked = 0              # 被拦下的动作次数
        self.intents = []             # [(state, what, why)]
        self._percept = None
        self._settle_t = 0.0          # 「本局已结束」全局轮询的时间戳
        self._settle_last = False
        # ★ 2026-12-24（b54 真机）：全局模态提示（低帧率弹窗）轮询状态。
        self._dialog_poll_t = 0.0
        self._lowfps_dialog_reader = None
        # ★ 2026-12-06（b25 · D006 可回退）：开图态预筛用的 `MapReader` 惰性单例。
        #   见 `poll_settle` / `config.SETTLE["poll_skip_map_open"]`：只读模板匹配
        #   （实测 1.79ms），比 1920×1080 全屏 CPU OCR（1.70~4.63s）便宜三个数量级。
        self._map_open_reader = None
        # ★ 2026-12-06（b29 P0-3 · D006 可回退）：小雷达金盘预筛用的 `RadarReader` 惰性单例。
        #   见 `poll_settle` / `config.SETTLE["poll_skip_radar_disc"]`：单次 HSV+连通域
        #   （毫秒级），见金盘 = 局内 HUD 只是被挡，绝不可能是结算页。
        self._radar_disc_reader = None
        # 指引线信号的**去抖**（见 core/vision.py::Debounce 与 config.GUIDE_DEBOUNCE）。
        # ★ 放在 Context 而不是各状态里：**信号是共享的**，Explore 与 FollowLine
        #   必须看到**同一个**去抖后的值，否则又会出现"一边说有、一边说没有"的横跳。
        self._guide_db = None
        self._guide_val = False
        self._guide_have = False      # 本帧是否已经推进过去抖器
        # 鼠标模式：'nomouse' | 'withmouse' | None(未探测)。
        # ★ 为什么要有它：**只有在无鼠标模式下，IPC 触摸点击才等于鼠标左键**
        #   （= 游戏内攻击）。有鼠标模式点击**静默失效** —— 不报错、不生效，
        #   状态机会以为打了怪其实站着发呆。所以攻击前必须先确认它（D024/D025）。
        self.mouse_mode = None

        # ---- 可交互物（门 / 箱子），见 core/interact.py ----
        # ★ `interact_policy` **必须跨状态存活**（挂在这里而不是各状态里）：
        #   门是**边沿触发**，`_door_armed` 这类记忆一旦随状态 enter() 重建，
        #   就会把刚推开的门又关回去（真机踩过）。
        self.interact_policy = None       # core.interact.InteractPolicy（由 main.py 建）
        # ★ 箱子的「F」徽章是**世界锚定模板匹配，21.4ms/次** → 项目硬约定不许塞主循环，
        #   由这个后台线程采样；主循环只 `push()` 帧、`badge()` 读结论。
        self.badge_sampler = None         # core.interact.BadgeSampler（可无 → 开箱静默停用）

        # ---- 画面「僵死」看门狗（core/watchdog.StallWatchdog）----
        # ★ 挂在 Context 上而不是各状态里：**画面是共享的** —— Explore / FollowLine
        #   都要看到**同一个**窗口计数，否则"Explore 觉得没卡、FollowLine 从头起窗"
        #   就会互相把对方的窗口清零（等于没有看门狗）。
        #   见 config.STALL（含用户 ground truth 与阈值来由）。
        #
        # ★★ 2026-10-02（**真机启动即崩**，本班踩过并修）：`config.STALL` 里
        #    **不只是**看门狗自己的构造参数 —— 它是"僵死机制"这一块的**总配置块**，
        #    也放**调用方策略**键（例：`exempt_when_map_open` 是 `_Base.stall_step`
        #    的豁免开关，看门狗自己**不管**这件事）。
        #    旧写法 `StallWatchdog(**config.STALL)` 会把**每一个**键都当构造参数
        #    ⇒ 一加策略键就 `TypeError: unexpected keyword argument`
        #    **在 `Context.__init__` 里炸**，而那时**日志文件都还没建**
        #    （真机表现：脚本瞬间退出、`logs/run_*.log` 完全不存在，极难查）。
        #    ⇒ 修法：**按构造函数的签名过滤**（只传它认识的），
        #      而不是把整块配置倒进去 —— 这样 config 能继续容纳策略键。
        #    ⚠️ 用**签名过滤**而不是 `**kwargs` 兜底：签名过滤会让**拼错的键**照旧报错
        #      （`**kwargs` 会把 `dead_secc` 这种笔误静默吞掉 = 阈值悄悄没生效）。
        import config as _cfg
        from . import watchdog as _wd
        import inspect as _inspect
        _stall_cfg = dict(getattr(_cfg, "STALL", {}) or {})
        _accepts = set(_inspect.signature(_wd.StallWatchdog.__init__).parameters)
        _accepts.discard("self")
        self.stall = _wd.StallWatchdog(
            **{k: v for k, v in _stall_cfg.items() if k in _accepts})

        # ---- 开局手持（4 号位武器）做过没 ----
        # ★ 必须挂在 Context 上（**跨状态**），不能放 `Explore.enter()` 里：
        #   真机 2026-09-29 13:36 抓到过 —— `Explore → FollowLine → Explore` 来回切换，
        #   每次 `enter()` 都会重置这个标记 → **一局里按了两次 4**（`run_nosniff.log`
        #   13:36:16 与 13:36:27 两行）。按 4 虽幂等，但若嗅盒正开着，
        #   切手持会把 buff **自己顶掉**（用户 ground truth）⇒ 必须"一局一次"。
        #   复位点：`Prepare.enter()`（回大厅 = 上一局结束）。原因同 `stall`：共享量别放状态里。
        self.loadout_armed = False

        # ---- 方案 A：开局前**实测**的武器槽号（`"1"`~`"6"`；None = 没测到）----
        # ★★ 2026-10-21（用户拍板"做方案 A + 开局前检查背包物品位置"）：
        #   为什么不能只信 `config.WEAPON_ON_ENTRY["slot"]`：局内物品栏的槽位顺序是
        #   **上一局的遗留状态**（真机 `logs/_cf.png`：槽1=谎言之眼、槽2=谎言之眼、
        #   槽3=被遗忘的信仰）⇒ 硬编码按"槽1"切到的是**夜视仪**，遇到怪左键**不是攻击**。
        #   `Prepare._run_loadout` 摆完位后把实测值写进这里，`_Base._arm_weapon` 优先用它。
        #   复位点：`Prepare.enter()`（回大厅 = 新一局，要重新测）。
        self.weapon_slot = None

        # ---- 「刚从准备房间放行、还没穿门」的凭据（跨状态）----
        # ★ 由 `LobbyWait._release()` 置位 → `EnterGate.enter()` 取走并立刻翻回 False。
        #   ⚠️ 必须挂 Context：`LobbyWait` 与 `EnterGate` 是**两个状态**（`EnterGate` 自己的
        #      `enter()` 会重置实例属性）—— 放状态里就传不过去。
        #   为什么要这个凭据：`hud.PortalReader` 的蓝带判据**只在准备房间成立**
        #     （关卡内蓝天/水面也命中）⇒ `EnterGate` 靠它区分"刚出门"与"人在局内被 --from 拉起"。
        self.gate_pending = False

        # ---- 「本局正在撤离」的记忆（跨状态）----
        # ★★ 2026-09-29 新增（修「撤离链打圈」）。需求源头（用户真机）：
        #   「撤离链会**打圈**空转，**永远走不到 Submit**」。
        #   真机实锤 `logs/run.log` 17:26:49~17:27:41 五轮：
        #     Explore(达标) → Extract(开图) → MapNav(点导航) → Evacuate
        #     → **1~2 拍后**信号短暂丢失 → 回 Explore → 又被达标判据弹回 Extract …
        #   错在"没人记得**已经点过导航**"：`Explore` 每拍都重新看背包阈值，
        #   于是每次回来都白开合一圈地图（5~7s），永不到 Submit。
        #   ⇒ 由 `MapNav` **点成导航按钮**时置位（那一刻才叫"真的在撤离"，
        #     只是"开过图"不算），`Explore` 见它就不再重开图。
        #   ⚠️ 必须挂 Context（跨状态）：`Explore ⇄ Evacuate` 来回切时各状态的
        #      `enter()` 会把实例属性重置 —— 放状态里就传不过去（同 `loadout_armed` 的坑）。
        #   复位点：`Prepare.enter()`（回大厅 = 上一局结束）。
        #   见 `config.EVAC`（`enabled=False` → 本记忆一个字节都不生效，D006 可回退）。
        self.evacuating = False
        # 点成导航按钮的**时刻**（`config.EVAC["remember_retry_sec"]` 的兜底基准）。
        self.evac_clicked_t = 0.0

    def badge(self):
        """箱子的「F 徽章」读数（结论来自 `badge_sampler` 后台线程，**过期当没有**）。

        ⚠️ 刻意**不走 `Perception`**：它是**时间维度**的缓存结论（21.4ms/次、按 0.5s 采样），
           不是"这一帧的读数"。塞进 `Perception` 会破坏"惰性 + 按帧"的语义。
        ⚠️ 采样器没接（离线测试 / 模板缺失）→ 恒返回 `no_badge()`，
           "找不到" 与 "读不出" 在这里都走**安全的失败方向**（不按 F）。
        """
        s = getattr(self, "badge_sampler", None)
        if s is None:
            from .interact import no_badge
            return no_badge()
        return s.latest()

    def log(self, msg):
        from datetime import datetime
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line)
        if self.log_path:
            import os
            os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def grab(self):
        self.frame = self.cap.grab()
        self._percept = None      # 帧换了 → 上一帧的感知快照作废（否则会读到陈旧读数）
        self._guide_have = False  # 新的一帧 → 去抖器可以再推进一次
        # 顺手把这帧交给徽章后台采样线程（`push` 只换引用、立即返回，不阻塞主循环）。
        # `cap.grab(copy=True)` 每帧都是**新数组** → 线程异步读它不会被下一帧写花。
        s = getattr(self, "badge_sampler", None)
        if s is not None:
            s.push(self.frame)
        return self.frame

    def guide_ok(self):
        """**去抖后**的「指引线在不在」。同帧内多次调用返回同一个值。

        为什么要经它而不是直接用 `p.guides`：`p.guides` 逐帧闪断
        （实测 300 帧里 58% 的"有线段"只有 1 帧长），直接喂状态机 →
        `Explore ↔ FollowLine` 在每个单帧闪断上横跳，而每次转移都会
        `release()` 松掉移动键 → 角色走不起来。详见 `core/vision.py::Debounce`。

        ★ 复位侧（`off_k=40`，见 `config.GUIDE_DEBOUNCE`）现在是 **≈1.8s 的宽限期**：
          闪断期间这里仍返回 True → 状态机**不转移、不松键** → `FollowLine`
          走"保持按键"分支 → 角色沿最后朝向**继续直走**一小段等线回来。
          这是 2026-09-28 真机试跑后按实测分布重标的（旧值 ≈0.2s 仍横跳）。

        ⚠️ 每帧只推进一次：否则同帧里 Explore 与 FollowLine 各调一次，
        计数器会被翻倍推进，去抖窗口就不是我们标定的那个了。
        """
        if self._guide_have:
            return self._guide_val
        if self._guide_db is None:
            from .vision import Debounce
            self._guide_db = Debounce(**self.cfg.get("guide_debounce",
                                                     dict(on_k=2, off_k=5)))
        self._guide_val = self._guide_db.update(bool(self.perceive().guides))
        self._guide_have = True
        return self._guide_val

    def perceive(self, refresh=False):
        """取当前帧的感知快照（同一帧内只构造一次）。

        **只读**：不发任何输入。observe 阶段可以对真实画面放心地整帧跑它。
        """
        if refresh or self._percept is None:
            if self.frame is None:
                self.grab()
            from .percept import Perception
            self._percept = Perception(self.frame, self.cfg)
        return self._percept

    # 「本局已结束」轮询间隔（秒）。全屏 OCR 贵，必须节流。
    SETTLE_POLL_SEC = 3.0

    def poll_blocking_dialog(self):
        """全局处理会吞输入的模态提示弹窗（当前：低帧率降画质提示）。

        返回 True = 本拍认出了弹窗（已点击或等待按钮出现）→ 调用方跳过本拍状态更新。
        仅在识别到标题关键词 + 精确「确定」时才点击（D008 不盲点）。
        D006：config.GAME_DIALOG["enabled"/"low_fps_enabled"] 关闭即完全回退旧行为。
        """
        import time
        try:
            import config as _cfg
            dcfg = dict(getattr(_cfg, "GAME_DIALOG", {}) or {})
        except Exception:                        # noqa: BLE001
            return False
        if not bool(dcfg.get("enabled", False)) or not bool(dcfg.get("low_fps_enabled", False)):
            return False
        now = time.time()
        interval = max(0.2, float(dcfg.get("poll_sec", 1.0) or 1.0))
        if now - self._dialog_poll_t < interval:
            return False
        self._dialog_poll_t = now
        frame = self.frame
        if frame is None or not (hasattr(frame, "shape")
                                 and int(getattr(frame, "ndim", 0) or 0) >= 2):
            return False
        reader = self._lowfps_dialog_reader
        if reader is None:
            from . import hud as _hud
            reader = _hud.LowFpsDialogReader(
                band=dcfg.get("low_fps_band"),
                title_keys=dcfg.get("low_fps_title_keys"),
                confirm=dcfg.get("confirm_text", "确定"))
            self._lowfps_dialog_reader = reader
        try:
            r = reader.read(frame)
        except Exception as exc:                 # noqa: BLE001
            self.log("[弹窗] 低帧率弹窗识别异常（按无弹窗继续）：%s: %s"
                     % (type(exc).__name__, exc))
            return False
        if not r.get("found"):
            return False
        pt = (r.get("buttons") or {}).get(reader.confirm)
        if pt is None:
            self.log("[弹窗] 认出「帧率过低」提示，但没读到「确定」→ 不盲点、暂不动作")
            return True
        # 先松开所有移动/转向输入，避免点击后角色带着旧按键乱跑。
        try:
            m = getattr(self, "motion", None)
            if m is not None:
                m.stop()
        except Exception as exc:                 # noqa: BLE001
            self.log("[弹窗] motion.stop 失败：%s: %s" % (type(exc).__name__, exc))
        try:
            inp = getattr(self, "inp", None)
            rel = getattr(inp, "release_all", None)
            if callable(rel):
                rel()
        except Exception as exc:                 # noqa: BLE001
            self.log("[弹窗] inp.release_all 失败：%s: %s" % (type(exc).__name__, exc))
        try:
            self.inp.tap(pt[0], pt[1])
        except Exception as exc:                 # noqa: BLE001
            self.log("[弹窗] 点击「确定」失败：%s: %s" % (type(exc).__name__, exc))
            return True
        self.log("[弹窗] 检测到「帧率过低」提示 → 点「确定」降低画面精度 @(%d,%d)（OCR %.0fms）"
                 % (pt[0], pt[1], float(r.get("ms", 0.0) or 0.0)))
        if getattr(self, "stall", None) is not None:
            try:
                self.stall.reset()
            except Exception:                    # noqa: BLE001
                pass
        return True

    def poll_settle(self):
        """全局「本局已结束吗」检查 —— 返回 True 表示当前帧是结算界面。

        为什么放在 Context（全局）而不是各状态里：
            状态机可能卡在**任何**状态（等坐标标定、等用户补样本……），
            而游戏那边早就打完了。散在各状态里查一定会漏（回放已复现：
            卡在 Extract 时对结算帧视而不见）。

        为什么这么写（成本控制）：
            **先用毫秒级的 `hud_bright` 预筛**，只有"HUD 不亮"时才跑全屏 OCR（1.7s）。
            局内帧 HUD 是亮的 → 连 OCR 都不进。实测 HUD 亮点数：
            结算=0 / 地图=0 / 局内 369~5978。
            ★ b25：HUD 不亮还可能是**全览地图盖住**（开图时 `hud_alive=False`）——
            先跑 1.79ms 的 `MapReader.is_open`，开图就短路，不跑全屏结算 OCR。
        """
        import time
        now = time.time()
        if now - self._settle_t < self.SETTLE_POLL_SEC:
            return self._settle_last
        self._settle_t = now
        self._settle_last = False
        if self.frame is None:
            return False
        p = self.perceive()
        if p.hud_alive:
            return False
        # ★★★ 2026-12-06（b25 · D006 可回退）：**开图态毫秒级预筛** ★★★
        #   事故（`journal_20261206_155415.log`，IVA 纯 CPU-ORT）：开全览地图时
        #   `hud_alive=False`（地图盖住 HUD）⇒ 每 3.0s 强跑全屏 `p.settle` OCR
        #   （1.70~4.63s/次），与单步 WASD 形成「≥3.8s > 3.0s」正反馈，每步吃 4s。
        #   `MapReader.is_open` 实测 1.79ms，且全仓 7/7 结算图全返 False、
        #   本局 46/46 开图帧全返 True ⇒ 开图时直接短路，绝不漏真结算。
        #   D006：`SETTLE["poll_skip_map_open"]=False` ⇒ 不预筛，逐字节旧行为。
        try:
            import config as _cfg
            skip_map = bool((getattr(_cfg, "SETTLE", {}) or {})
                            .get("poll_skip_map_open", True))
        except Exception:                            # noqa: BLE001
            skip_map = True
        if skip_map:
            # 只对真实图像（numpy 桩：有 shape 且 ndim≥2）预筛；离线 mock 的
            # `object()` 桩没有 shape ⇒ 安全短路，绝不抛异常或误判开图。
            frame = self.frame
            if (hasattr(frame, "shape")
                    and int(getattr(frame, "ndim", 0) or 0) >= 2):
                try:
                    reader = self._map_open_reader
                    if reader is None:
                        from .hud import MapReader
                        reader = MapReader()
                        self._map_open_reader = reader
                    if reader.is_open(frame):
                        return False
                except Exception:                    # noqa: BLE001
                    # 宁可不跳过也不漏结算：预筛异常一律按「不是开图」继续走 OCR。
                    pass
        # ★★★ 2026-12-06（b29 P0-3 · D006 可回退）：**小雷达金盘毫秒级预筛** ★★★
        #   同一次事故的第二道闸：全览/3D 帧 `hud_alive=False` 时若小雷达金黄圆盘还在，
        #   说明只是 HUD 被挡（局内），不可能是结算页 ⇒ 见盘直接短路，不跑全屏 OCR。
        #   ⚠️ 每拍都强制清 `_last_disc`：绝不用上一帧陈旧盘心放行/误跳。
        #   D006：`SETTLE["poll_skip_radar_disc"]=False` ⇒ 不预筛，逐字节旧行为。
        try:
            import config as _cfg2
            skip_disc = bool((getattr(_cfg2, "SETTLE", {}) or {})
                             .get("poll_skip_radar_disc", True))
        except Exception:                            # noqa: BLE001
            skip_disc = True
        if skip_disc:
            frame = self.frame
            if (hasattr(frame, "shape")
                    and int(getattr(frame, "ndim", 0) or 0) >= 2):
                try:
                    reader = self._radar_disc_reader
                    if reader is None:
                        from .hud import RadarReader
                        reader = RadarReader()
                        self._radar_disc_reader = reader
                    reader._last_disc = None         # 本帧必须新鲜盘心（禁用陈旧缓存）
                    if reader.disc_center(frame) is not None:
                        return False
                except Exception:                    # noqa: BLE001
                    # 预筛异常 → 按「没看到盘」继续走 OCR（宁可不跳也不漏结算）。
                    pass
        self._settle_last = p.settle["found"]
        return self._settle_last

    def record_intent(self, state, what, why):
        """记下"想做但被拦"的动作。同一(状态,动作)只在首次打日志，避免刷屏。"""
        self.blocked += 1
        self.intents.append((state, what, why))
        if sum(1 for s, w, _ in self.intents if (s, w) == (state, what)) == 1:
            self.log(f"[意图·被拦] {state}: {what}   ←  {why}")
        return self.intents[-1]

    def intent_table(self):
        """按 (状态, 动作, 拦截原因) 汇总 —— 给用户看"它到底想干什么"。"""
        from collections import Counter
        return [{"state": s, "action": w, "blocked_by": y, "count": n}
                for (s, w, y), n in
                Counter(self.intents).most_common()]
