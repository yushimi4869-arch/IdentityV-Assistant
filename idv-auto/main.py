"""入口。

    python main.py fps            量化通道性能（可反复跑，不触发任何输入）
    python main.py snap --grid    截图 + 坐标网格
    python main.py dry --sec 10   只跑采集循环，测稳定性（不发输入，安全）
    python main.py run            跑状态机（当前只有骨架，会提示缺什么）

稳定性验证推荐顺序：fps → dry 跑 30 分钟 → 状态机。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config                                   # noqa: E402
from core import (capture, input as idv_input, state as st, vision,   # noqa: E402
                  guard, motion as mo, interact, pc_platform)
from tasks import states as task_states         # noqa: E402
from core.runtime import release_inputs         # noqa: E402


def _pc_enabled():
    return str(getattr(config, "PLATFORM", "mumu")).lower() == "pc"


def _open_capture():
    if _pc_enabled():
        return pc_platform.PcCapture(
            window_titles=config.PC_WINDOW_TITLES,
            expected_size=config.PC_CLIENT_SIZE,
            backend=config.PC_CAPTURE_BACKEND,
            timeout=config.PC_CAPTURE_TIMEOUT,
        ).connect()
    return capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()


def _open_input(cap):
    if _pc_enabled():
        if bool(getattr(config, "PC_INPUT_BACKGROUND", False)):
            return pc_platform.PcBackgroundInput(cap)
        return pc_platform.WindowsInput(cap)
    return idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                transform=config.INPUT_TRANSFORM)


def _save_fsm_live_snap(frame, state_name, snap_state, now_ts=None):
    """全状态机兜底实时诊断抓帧（复用 GLOBAL_ROUTE['live_snap_*']，默认关，D006）。

    在进入 GlobalRouteController 前（Prepare/LobbyWait/EnterGate/EntryNode 等）
    或 Explore 降级期间持续把主画面落盘到 `<live_snap_dir>/latest.jpg`，
    绝不抛异常、不阻塞主循环。
    """
    gr_cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
    if not bool(gr_cfg.get("live_snap_enabled", False)):
        return False
    try:
        max_files = max(1, int(gr_cfg.get("live_snap_max_files", 120)))
    except Exception:                                  # noqa: BLE001
        max_files = 120
    if int(snap_state.get("count", 0)) >= max_files:
        return False
    if not (hasattr(frame, "shape") and hasattr(frame, "dtype")
            and len(getattr(frame, "shape", ()) or ()) >= 2):
        return False
    ts_now = float(time.time() if now_ts is None else now_ts)
    try:
        interval = max(0.5, float(gr_cfg.get("live_snap_interval_sec", 10.0)))
    except Exception:                                  # noqa: BLE001
        interval = 10.0
    state_changed = (state_name != snap_state.get("last_state"))
    last_at = float(snap_state.get("last_at", 0.0) or 0.0)
    if not state_changed and last_at > 0.0 and (ts_now - last_at) < interval:
        return False
    try:
        import cv2
        d = str(gr_cfg.get("live_snap_dir") or "").strip() or os.path.join("logs", "live_snaps")
        if not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_"
                       for ch in str(state_name or "fsm"))[:32] or "fsm"
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        if not ok:
            return False
        data = buf.tobytes()
        idx = int(snap_state.get("count", 0)) + 1
        name = "%s_fsm_%03d_%s.jpg" % (
            time.strftime("%H%M%S", time.localtime(ts_now)), idx, safe)
        with open(os.path.join(d, name), "wb") as fh:
            fh.write(data)
        latest_path = os.path.join(d, "latest.jpg")
        tmp_path = os.path.join(d, "latest.tmp")
        try:
            with open(tmp_path, "wb") as fh:
                fh.write(data)
            os.replace(tmp_path, latest_path)
        except Exception:                              # noqa: BLE001
            with open(latest_path, "wb") as fh:
                fh.write(data)
        snap_state["count"] = idx
        snap_state["last_at"] = ts_now
        snap_state["last_state"] = state_name
        return True
    except Exception:                                  # noqa: BLE001
        return False


def cmd_fps(args):
    with _open_capture() as cap:
        print(f"分辨率 {cap.width}x{cap.height}")
        for _ in range(10):
            cap.grab()
        t0 = time.perf_counter()
        n = 0
        while n < args.frames:
            cap.grab()
            n += 1
        s = cap.stats()
        print(f"{s['avg_ms']:.2f} ms/帧 = {s['fps']:.1f} FPS "
              f"(中位 {s['med_ms']:.2f}, P95 {s['p95_ms']:.2f})，"
              f"含完整 BGRA→BGR 转换与翻转")


def cmd_dry(args):
    """只采集不输入 —— 这是灰度上线第一阶段的形态（风险最低）。"""
    os.makedirs(config.SHOT_DIR, exist_ok=True)
    with _open_capture() as cap:
        ctx = st.Context(cap, None, log_path=os.path.join(config.LOG_DIR, "dry.log"))
        os.makedirs(config.LOG_DIR, exist_ok=True)
        ctx.log(f"dry 开始，{args.sec}s，目标 {config.GRAB_HZ_TARGET}Hz")
        deadline = time.time() + args.sec
        interval = 1.0 / config.GRAB_HZ_TARGET
        frames = 0
        last = time.time()
        while time.time() < deadline:
            t = time.perf_counter()
            ctx.grab()
            frames += 1
            if frames % 300 == 0 and args.shot:
                vision.save_png(os.path.join(config.SHOT_DIR, f"dry_{frames}.png"), ctx.frame)
            dt = time.perf_counter() - t
            if dt < interval:
                time.sleep(interval - dt)
        el = time.time() - last
        ctx.log(f"dry 结束：{frames} 帧，实测 {frames / max(el, 1e-6):.1f} Hz")


def cmd_run(args):
    """跑**真实状态机**。

    默认就是灰度 `observe`：状态机在真实画面上**完整地跑**（感知、判据、转移都照跑），
    但守护层会拦下**每一个**动作 —— 一根手指都不伸出去。
    退出时打印「意图表」：它想做什么、被什么拦住。**这才是 observe 阶段的主要产物。**

    `--stage` 可显式指定灰度阶段。非 observe 阶段自动开 strict：
    "该动却动不了"会当场抛异常，而不是被静默跳过（那会变成更难查的假成功）。
    `--no-strict` 关掉它 —— 受控试跑时，撞到尚未开闸的动作（如 `Extract` 的 G）只记录、
    不中止，好让一局能完整跑下去。
    """
    os.makedirs(config.LOG_DIR, exist_ok=True)
    # ★ 嗅盒总闸的**命令行开关**（主人 2026-09-29：「把加入嗅盒功能做成**可打开关闭的开关**」）。
    #   `config.SNIFF["enabled"]` 默认 False（先跑"无嗅盒的稳定路线"）；
    #   想临时开一局试试：`--sniff on`。**不改代码**（也就不怕忘记改回来）。
    if getattr(args, "sniff", None) is not None:
        config.SNIFF["enabled"] = (args.sniff == "on")
    sniff_on = bool(config.SNIFF.get("enabled"))
    # ★ 首入楼节点的**命令行开关**（同 `--sniff` 的写法，2026-09-30）。
    #   为什么要有它：该节点刚补完"出口边"，**真机一次都没跑过**；
    #   现场发现不对时要能**立刻关掉回退**，不必改代码、不必重跑回归
    #   （也就不会忘记改回来）。`--entry-node off` → 与关闸时的行为完全一致（D006）。
    if getattr(args, "entry_node", None) is not None:
        config.ENTRY_NODE["enabled"] = (args.entry_node == "on")
    # ★ 每局方向自校准的**命令行开关**（同 `--sniff` / `--entry-node` 的写法）。
    #   为什么要单独一个：`--entry-node off` 会把**整个节点**关掉（没得测），
    #   而现场可能只想退掉"新加的标定那段"、保留节点本身。
    #   `--calib off` → `plan` 回退 `keys_for`，与该特性引入前**逐字节相同**（D006）。
    if getattr(args, "calib", None) is not None:
        config.ENTRY_NODE["calib_enabled"] = (args.calib == "on")
    # ★ 开局补道具的**命令行开关**（主人 2026-09-30）：
    #   「你测室外的话就别买道具了，要不然每次到时间都损失六个道具」
    #   ⇒ 室外段（准备房间→室外→门外）用不到任何道具，而**输一局道具全掉**，
    #     每局买六件就是**纯亏**。等测室内/产出段再开回来。
    #   ⚠️ 关掉只影响"进局前买不买"，**不影响**开局切武器（`_arm_weapon` 独立）
    #      与空背包弹窗处置（`_confirm_empty_bag` 照常点掉）。
    if getattr(args, "loadout", None) is not None:
        config.LOADOUT["enabled"] = (args.loadout == "on")
    # ★ P4：全局路线与打怪的运行期开关（不传 = 用 config 默认；D006 回退）。
    if getattr(args, "global_route", None) is not None:
        config.GLOBAL_ROUTE["enabled"] = (args.global_route == "on")
    if getattr(args, "fight", None) is not None:
        config.FIGHT["on"] = (args.fight == "on")
    cap = _open_capture()
    inp = None
    resources = {}
    try:
        inp = _open_input(cap)
        return _run_connected(args, cap, inp, sniff_on, resources)
    finally:
        # 初始化阶段失败也会经过这里；输入须先释放，最后才断开SDK句柄。
        log = getattr(resources.get("ctx"), "log", print)
        sampler = resources.get("sampler")
        if sampler is not None:
            try:
                sampler.stop()
            except Exception as e:
                log(f"[退出] 徽章线程停止失败：{type(e).__name__}: {e}")
        motion = resources.get("motion")
        release_inputs(motion, inp, log=log)
        try:
            if motion is not None:
                motion.close()
        except Exception as e:
            log(f"[退出] ⚠️ 转向通道关闭未完成：{type(e).__name__}: {e}")
        finally:
            if not cap.close():
                log("[退出] native采集仍未返回，句柄/缓冲区保留并延迟断连")


def _run_connected(args, cap, inp, sniff_on, resources):

    quota = guard.Quota(daily_max=config.DAILY_ROUND_LIMIT, stage=args.stage,
                        log_path=os.path.join(config.LOG_DIR, "rounds.jsonl"))
    pc_mode = isinstance(
        inp, (pc_platform.WindowsInput, pc_platform.PcBackgroundInput))
    m = config.PC_MOTION if pc_mode else config.MOTION
    touch_cfg = config.PC_TOUCH if pc_mode else config.TOUCH
    # MuMu 走 config.TOUCH；PC 走独立的相对鼠标通道，且增益未标定前 turn_ready=False。
    motion = mo.KeyMotion.from_config(inp, m, touch_cfg=touch_cfg, log=print)
    resources["motion"] = motion
    ctx = st.Context(cap, inp, log_path=getattr(args, "log_file", None) or os.path.join(config.LOG_DIR, "run.log"),
                     quota=quota, motion=motion,
                     cfg=dict(guide_debounce=config.GUIDE_DEBOUNCE),
                     strict=(args.stage != "observe" and not args.no_strict))
    resources["ctx"] = ctx
    # ★ 2026-11-27：中途从“准备房间”起跑时，没有 LobbyWait 的一次性凭据。
    #   显式 --from EnterGate 时必须补上，否则 EnterGate 第一拍就交还 Explore，
    #   然后 EntryNode 在准备房间开图读到 player=None → 两连败 → 整局报废。
    if getattr(args, "from_state", None) == "EnterGate":
        ctx.gate_pending = True
        ctx.log("[启动] --from EnterGate：补 gate_pending 凭据，先出准备房间")
    ctx.entry_start_waypoint = getattr(args, "entry_waypoint", 0)
    # ★ 2026-10-03（主人："角色在室外晃悠好几圈"）：真机**允许中途接管补进楼请求**。
    #   `Explore` 只在本标志为真时才补（默认不补，免得既有测试桩被抢占）——
    #   真因见 `tasks.states.request_entry_if_needed`：`entry_node_requested` 只在
    #   `LobbyWait._release()`（门开放行）置位，**中途接管的局不经过它** ⇒ 永不进楼
    #   ⇒ 角色一直在室外盲扫（`logs/_p16.stdout.log` 实锤）。
    ctx.entry_node_kick_needed = True
    # ★ 预热转向通道：`ensure_started()` 首次要 push 二进制 + 起进程 + 建转发（约 2~4s）。
    #   在这里（还在大厅）做掉，就不会在局内第一次转向时卡住主循环。
    ctx.log("[转向] 通道预热：%s" % motion.warm_up_touch())

    # ★ 可交互物（门 / 箱子），见 core/interact.py：
    #   · 箱子的「F」徽章是**世界锚定模板匹配 21.4ms/次** → 项目硬约定不许塞主循环
    #     ⇒ 后台线程采样，主循环只 `push()` 帧、`ctx.badge()` 读结论（过期当没有）。
    #   · 门 / 箱子的**触发方式不同**（门=边沿、箱=电平）⇒ 记在**跨状态**的策略对象上，
    #     挂在 ctx 上，别让任何状态的 enter() 把它重建掉。
    badge_sampler = interact.BadgeSampler(poll=config.INTERACT["chest_poll"],
                                          stale=config.INTERACT["chest_stale"],
                                          log=ctx.log)
    resources["sampler"] = badge_sampler
    ctx.badge_sampler = badge_sampler
    # ★ 2026-12-02 220447：冷却单一真源（与 `tasks.states._policy` 同一函数）——
    #   旧版这里取旧开箱冷却（0.6s），真机 F 连点仍是 0.6s。
    _chest_cd, _pickup_cd = interact.resolve_interact_cds(config.INTERACT)
    ctx.interact_policy = interact.InteractPolicy(
        door_cd=config.INTERACT["door_cd"],
        chest_cd=_chest_cd,
        chest_stale=config.INTERACT["chest_stale"],
        pickup_poll=config.INTERACT["pickup_poll"],
        # ★ 2026-10-01：拾取面板由"只当护栏"改成"真的按 F"
        #   （见 core/interact.py::decide 的长注释与 config.INTERACT 的注释）。
        pickup_enabled=config.INTERACT.get("pickup_enabled", False),
        pickup_cd=_pickup_cd,
        pickup_give_up=config.INTERACT.get("pickup_give_up", 6),
        log=ctx.log)
    badge_sampler.start()

    sm = st.StateMachine(ctx, getattr(args, "from_state", None) or config.INITIAL_STATE)
    for cls in task_states.ALL:
        sm.register(cls())

    ctx.log("=== 链路自检 ===")
    ctx.log(f"采集: {type(cap).__name__} {cap.width}x{cap.height} ~{cap.fps:.1f}FPS")
    ctx.log(f"输入: {inp.name}（最多 {inp.max_contacts} 指）")
    ctx.log(f"灰度阶段: {quota.stage} —— {quota.stage_desc()}")
    ctx.log(f"降险: 每日上限 {config.DAILY_ROUND_LIMIT} 局 / 疲劳半衰期 "
            f"{config.FATIGUE_HALF_LIFE_MIN}min / 失误率基数 {config.MISTAKE_RATE_BASE}")
    ready = [k for k, v in task_states.READY.items() if v]
    ctx.log(f"坐标已标定的动作: {ready or '（无）'}")
    ctx.log(f"未标定的动作: {[k for k, v in task_states.READY.items() if not v]}")
    wp = getattr(config, "WEAPON_ON_ENTRY", {}) or {}
    ctx.log("开局手持: %s" % (
        "门一开就按 **%s 号位（武器）**" % wp.get("slot") if wp.get("slot") else "不动"))
    ctx.log("补道具: %s" % (
        "**开**（进局前买六件套；输一局会掉光 ⇒ 每局都要补）"
        if (getattr(config, "LOADOUT", {}) or {}).get("enabled") else
        "**关** —— 不买（室外/导航试验用不到道具，省墨迹；`--loadout on` 可开）"))
    ctx.log("嗅盒: %s" % (
        ("**开**（负重 ≥ %s 且连续 %d 次同档、进局 %ds 后才触发；1/2/3=嗅盒）"
         % (tuple(config.SNIFF.get("tiers") or ()), config.SNIFF.get("load_confirm", 0),
            config.SNIFF.get("min_enter_sec", 0)))
        if sniff_on else
        "**关** —— 跑「无嗅盒」稳定路线（`--sniff on` 可开）"))
    ctx.log("首入楼节点: %s" % (
        "**开**（出准备房间后：地图走位 → 门外 → 门交互 → 独立进楼确认）"
        if config.ENTRY_NODE.get("enabled") else
        "**关** —— 出房间后直接交 `Explore` 探索（`--entry-node on` 可开）"))
    ctx.log("全局路线(P4): %s ｜ 打怪: %s" % (
        ("**开**（A* → 开图WASD → 关图Q扫描 → A*撤离；`--global-route off` 可回退）"
         if config.GLOBAL_ROUTE.get("enabled") else
         "**关** —— D006 默认锁定（`--global-route on` 可开）"),
        "**开**" if config.FIGHT.get("on") else "**关**（首局先验证搜刮/撤离）"))
    ctx.log("方向自校准: %s" % (
        "**开**（开图后按 W/D 各探一拍，量本局按键向量再选键）"
        if config.ENTRY_NODE.get("calib_enabled") else
        "**关** —— 用固定映射 key_map（`--calib on` 可开）"))

    # 大厅本来就没有攻击反馈，点一下无反应不能作为鼠标模式的证据。
    # 路线/门交互不依赖这条探测；以后接攻击策略时，在可攻击场景单独验证。
    ctx.log("鼠标模式未探测（大厅无攻击反馈，不能据此判定）；本轮先验证导航与交互")

    # 每帧抓一帧 → 跑一次状态机。感知全是惰性计算，用不到的不花钱。
    deadline = (time.time() + args.sec) if args.sec > 0 else None
    next_beat = time.time()
    next_frame_save = 0.0
    frame_number = 0
    fsm_snap_state = {"count": 0, "last_at": 0.0, "last_state": None}
    rounds_before = quota.rounds_today
    entry_seen = False          # 本局是否已经跑过首入楼节点（见 `--stop-after-entry`）
    try:
        while True:
            ctx.grab()
            # ★ 2026-11-28（主人要求）：正常模式的主循环守护前台；失焦时暂停并
            #   定点切回 IDV（不改进程/窗口样式）。后台通道的 ensure_foreground
            #   是 no-op，不会抢前台。
            fg_guard = getattr(inp, "ensure_foreground", None)
            if callable(fg_guard):
                fg_guard(log=ctx.log)
            if not (sm.current == "Explore"
                    and bool(getattr(ctx, "entry_node_done", False))
                    and bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False))):
                _save_fsm_live_snap(ctx.frame, sm.current, fsm_snap_state)
            frame_dir = getattr(args, "frames_dir", None)
            if frame_dir and time.monotonic() >= next_frame_save:
                os.makedirs(frame_dir, exist_ok=True)
                vision.save_png(os.path.join(frame_dir, f"frame_{frame_number:05d}.png"), ctx.frame)
                frame_number += 1
                next_frame_save = time.monotonic() + max(0.5, getattr(args, "frame_every", 5.0))
            sm.run_once()
            if getattr(args, "stop_after_round", False) and quota.rounds_today > rounds_before:
                ctx.log("本局结算与记账完成，停止本次试跑")
                break
            entry_result = getattr(ctx, "entry_node_result", None) or {}
            if sm.current == "EntryNode":
                entry_seen = True
            # ⚠️⚠️ 2026-09-30 修：判据**不能**用 `entry_result["status"]`。
            #   `entry_node_result` 是**节点控制器**（`core/entry_node.EntryNode`）发的，
            #   它在门交互完成时就是 `interaction_complete` —— 而那正是**进楼确认
            #   相位的开始**，确认还没跑。旧判据于是**必然在确认之前收工**，
            #   等于永远测不到新补的确认相位（本班真机联调时发现的）。
            #   正确语义 = "节点**已定论**"：三条出路（确认成立 / 确认不成立 / 节点失败）
            #   都会把 `ctx.entry_node_requested` 清掉 ⇒ 用它当判据最干净，
            #   且能同时覆盖成功与失败两侧。
            if getattr(args, "stop_after_entry", False) and entry_seen and \
                    not getattr(ctx, "entry_node_requested", False):
                ctx.log("首入节点已定论，试验收工：done=%s 状态=%s（%s）" %
                        (getattr(ctx, "entry_node_done", None),
                         entry_result.get("status", "?"),
                         entry_result.get("reason", "")))
                break
            if getattr(args, "stop_after_entry", False) and entry_result.get("status") == "failed" \
                    and sm.current != "EntryNode":
                ctx.log("首入节点失败并已交还 %s，试验收工：%s" %
                        (sm.current, entry_result.get("reason", "")))
                break
            if args.verbose and time.time() >= next_beat:
                next_beat = time.time() + 2.0        # 心跳节流：感知摘要 ~2s 一条
                ctx.log(f"[{sm.current}] " + ctx.perceive().summary())
            if deadline and time.time() >= deadline:
                ctx.log(f"到达 --sec {args.sec}s，收工")
                break
            time.sleep(config.LOOP_TICK)
    except KeyboardInterrupt:
        ctx.log("收到中断，收工")
    finally:
        # ★ 安全：键盘是**有状态**的 —— 主循环可能正按着 W（FollowLine 在赶路）。
        #   Ctrl+C / 异常退出时若不松键，那个 W 会**一直按着**，角色一直往前走
        #   （`release()` 只在状态转移时调，退出路径上没人调）。见 _Base.release 的警告。
        release_inputs(motion, inp, log=ctx.log)
        controller = getattr(ctx, "entry_node_controller", None)
        if controller is not None and not cap.quarantined \
                and controller.phase not in ("failed", "await_confirmation"):
            try:
                controller.abort(ctx, sm.states["EntryNode"].act, "主循环收工")
            except Exception as e:
                ctx.log(f"[退出] ⚠️ 首入节点关图未确认：{type(e).__name__}: {e}")
        # ★ P4：全局路线自己的地图兜底（先关它，再走下面 NavBrain 的通用兜底）。
        try:
            _gr_on = (getattr(args, "global_route", None) == "on"
                      or bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False)))
            if _gr_on and not cap.quarantined and 'sm' in locals():
                from core import global_route as _grmod
                _gc = _grmod.controller()
                if _gc.map_open:
                    _closed = _grmod.controller()._close_map(
                        ctx, sm.states[sm.current].act)
                    ctx.log("全局路线残留地图收工：%s"
                            % ("已确认关闭" if _closed else "未确认关闭"))
        except Exception as e:
            ctx.log(f"⚠️ 全局路线关图兜底失败：{type(e).__name__}: {e}")
        # ★ 地图兜底：`NavBrain` 可能正好停在"图开着"的中间相位（比如 OPEN0 刚发了
        #   开图键就撞上 --sec 到点）→ 图会留在屏幕上。收工时关掉它，免得下一段 /
        #   下一局所有**固定屏位**判据都读到地图 UI（2026-09-29 真机见过一次：
        #   道具槽那一行被地图盖成全黑 → 嗅盒读成"三槽全耗尽"）。
        try:
            from core import nav as _navmod
            _b = _navmod.brain()
            if _b.map_open and not cap.quarantined:
                ctx.grab()
                closed = _navmod.close_map(ctx, sm.states[sm.current].act, log=ctx.log)
                _b.map_open = not closed
                ctx.log("残留地图收工：%s" % ("已确认关闭" if closed else "未确认关闭"))
        except Exception as e:
            ctx.log(f"⚠️ 关图兜底失败：{type(e).__name__}: {e}")
        # 徽章采样线程是 daemon，stop 只是为了让它别再多跑几次匹配
        try:
            badge_sampler.stop()
        except Exception:
            pass
        tb = ctx.intent_table()
        ctx.log(f"=== 意图表（被拦下的动作 {ctx.blocked} 次，去重 {len(tb)} 条）===")
        for row in tb:
            ctx.log(f"  {row['state']:10s} {row['action']:44s} ×{row['count']:<4d} ← "
                    f"{row['blocked_by']}")
        if not tb:
            ctx.log("  （无 —— 本局没有被配额/闸门拦下的动作；已执行动作见上方 [执行] 日志）")


def cmd_snap(args):
    import subprocess
    argv = [sys.executable, os.path.join("tools", "snap.py")]
    if args.grid:
        argv.append("--grid")
    sys.exit(subprocess.call(argv))


def main():
    ap = argparse.ArgumentParser(description="加页手记自动化入口")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("fps", help="量化采集通道性能")
    p.add_argument("--frames", type=int, default=300)
    p.set_defaults(func=cmd_fps)

    p = sub.add_parser("snap", help="截图（转发给 tools/snap.py）")
    p.add_argument("--grid", action="store_true")
    p.set_defaults(func=cmd_snap)

    p = sub.add_parser("dry", help="只采集不输入，测稳定性（安全）")
    p.add_argument("--sec", type=float, default=10)
    p.add_argument("--shot", action="store_true", help="每 300 帧存一张图")
    p.set_defaults(func=cmd_dry)

    p = sub.add_parser("run", help="跑真实状态机（默认 observe：只感知，零输入）")
    p.add_argument("--sec", type=float, default=60,
                   help="跑多少秒；0 = 一直跑到手动中断")
    p.add_argument("--stage", default="observe",
                   choices=[s[0] for s in guard.STAGES],
                   help="灰度阶段；默认 observe **一根手指都不发**（所有动作被拦），"
                        "真机 P4 试跑请加 --stage short（每日 3 局完整对局）。")
    p.add_argument("--verbose", action="store_true",
                   help="每 2 秒打一条感知摘要（会多跑几个检测器，别在正式跑时开）")
    p.add_argument("--log-file", default=None, help="本次日志路径（默认 logs/run.log）")
    p.add_argument("--frames-dir", default=None, help="定期保存本次原始真彩帧的目录")
    p.add_argument("--frame-every", type=float, default=5.0, help="保存帧间隔秒数，最低0.5秒")
    p.add_argument("--stop-after-entry", action="store_true",
                   help="首入节点失败/门交互结束后收工，供独立节点试跑")
    p.add_argument("--entry-waypoint", type=int, default=0,
                   help="现场续测已确认的首入航段（0起；通常保持默认）")
    p.add_argument("--stop-after-round", action="store_true",
                   help="确认回大厅并完成本局记账后收工，不启动下一局")
    p.add_argument("--no-strict", action="store_true",
                   help="被拦动作只记录、不抛异常（受控试跑用）。"
                        "默认非 observe 会自动 strict —— 撞到未开闸动作（如 Extract 的 G）就中止。")
    p.add_argument("--from", dest="from_state", default=None,
                   choices=["Prepare", "LobbyWait", "EnterGate", "Explore", "FollowLine",
                            "Loot", "Combat", "Extract", "MapNav", "Evacuate",
                            "Submit", "Settle", "EntryNode"],
                   help="从哪个状态起跑（默认 config.INITIAL_STATE=%s）。"
                        "★ 用途：**在一局已经开打的对局中途接进来测某一段** —— "
                        "比如人已经在局内、不想再点一次「开始推演」，用 `--from Explore`。"
                        "⚠️ 只跳过**入口**，不跳过任何闸门/判据。"
                        % config.INITIAL_STATE)
    p.add_argument("--sniff", choices=["on", "off"], default=None,
                   help="嗅盒（提神嗅盒）总闸：on=负重时自动开，off=完全不用。"
                        "不传 = 用 config.SNIFF['enabled']（**默认 off**）。"
                        "★ 主人 2026-09-29：先测「无嗅盒」的稳定路线。")
    p.add_argument("--entry-node", choices=["on", "off"], default=None,
                   help="首入楼节点（地图走位→门外→门交互→独立进楼确认）总闸。"
                        "不传 = 用 config.ENTRY_NODE['enabled']。"
                        "★ 该节点 2026-09-30 刚补完出口边、**真机一次没跑过**；"
                        "现场不对时 `--entry-node off` 即可回退（不必改代码）。")
    p.add_argument("--calib", choices=["on", "off"], default=None,
                   help="开图后的**每局方向自校准**（按 W/D 各探一拍，量本局按键向量）。"
                        "不传 = 用 config.ENTRY_NODE['calib_enabled']（默认 on）。"
                        "★ 修 run 3 事故（W 方向每局不同，固定映射会斜走撞墙）；"
                        "只想退掉这一段、保留节点时用它（off = 回退固定映射）。")
    p.add_argument("--loadout", choices=["on", "off"], default=None,
                   help="开局**补道具**（买六件套）总闸。不传 = 用 config.LOADOUT['enabled']。"
                        "★ 主人 2026-09-30：「测室外就别买道具了，每局输掉损失六个」；"
                        "室外段用不到道具 ⇒ `--loadout off`（省墨迹，不影响切武器）。")
    p.add_argument("--global-route", choices=["on", "off"], default=None,
                   help="P4 全局路线（A* → 开图 WASD → 关图 Q 扫描 → A*撤离）。"
                        "不传 = 用 config.GLOBAL_ROUTE['enabled']（默认 off，D006 回退口）。")
    p.add_argument("--fight", choices=["on", "off"], default=None,
                   help="遇怪直接打的总闸。不传 = 用 config.FIGHT['on']（P4 默认 on；"
                        "--fight off 可回退为只规避）。")
    p.set_defaults(func=cmd_run)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
