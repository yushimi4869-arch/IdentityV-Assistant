"""首入楼节点的地图段与门交互段，逐拍执行。

调用方只在 EnterGate 已确认室外 player 后 begin(ctx)。节点期间不运行指引线、
开箱或盲扫；每拍最多一个短 WASD 脉冲，便于主循环检查结算与截止时间。

status: running / at_gate / interaction_complete / failed。
到地图目标只算门外到位；观察到进度环 active→消失只算门交互完成。
两者都不证明已经进楼，entered 始终 False。调用方取得独立进楼证据后，
才可置 ctx.entry_node_done=True；Prepare 应在下一局重置该跨状态标志。
"""
import math
import time

import config
from . import nav
from .gate_visual import gate_visual_from_cfg
from .map_landmark import MapLandmarkReader
from .node_nav import (MapWalker, resolve_vectors, vector_report, backward_turn_plan,
                       key_quant_residual_deg, left_of, right_of)


def _readable_player(data):
    """从 `MapReader.read()` 的结果里取**可用的**盘心；不可用返回 None。

    ★ 2026-10-01 新增，三处调用点共用一份判据（`_calib_tick` / `_walk_tick` / 绕障）。

    为什么需要这层：全览视图**也画**玩家标记（旧注释写"不画"已被实测推翻），
    但本模块的盘心是配着**地标锚**用的 —— `MapLandmarkReader` 的模板是按
    「我的位置」/室外尺度标的 ⇒ 拿全览盘心去减它的 `offset` 是**混尺度**，
    算出来的位移没有意义。⇒ 视图不是 myloc 时，**当作读不到**（走既有的 miss/abort 路径）。

    ⚠️ 由 `config.MAP_VIEW_MYPOS_GATE` 控制，**默认 False** = 不加这条约束。
      为什么不默认开：修好 `read()["player"]` 恒 None 那个回归之前（见 `core/hud.py`），
      本模块一直停在"连续读不到玩家标记 ⇒ skip"，这些分支**从未真正生效过** ——
      一次性全开风险太集中。先修 bug，等真机确认读数可靠再逐个开。
    """
    if not isinstance(data, dict):
        return None
    if getattr(config, "MAP_VIEW_MYPOS_GATE", False) and data.get("view") != "myloc":
        return None
    return data.get("player")


def resume_waypoint_index(player_xy, waypoints, start=0, fallback=0, enabled=True):
    """重试/重入时按**玩家当前地图坐标**选最近的前向航点（纯函数，便于回归）。

    ── 为什么需要它（`journal_20261205_174437.log` 17:47:11~17:47:28）────────
      玩家已经走到 base≈(1351,524)（门外一带），节点"连续读不到玩家标记"失败 →
      `tasks/states.py::_fail_or_retry`（L3788）重试时 `controller.begin(
      waypoint=ctx.entry_start_waypoint)`，而 `entry_start_waypoint` 只在
      `main.py:242` 从 CLI 取一次（默认 0）⇒ `begin`（L78）把 `self.waypoint`
      归零 ⇒ 目标跳回 `path[0]`（走廊起点）⇒ 角色**倒着走回 400~600px**。

    ── 规则（D006：`enabled=False` ⇒ 直接返回 `fallback`，逐字节旧行为）───────
      · 只在 `start..len-1` 里选 —— `start` = 上次失败前的航点序号，
        **不许跳回已走过的段**；当前位置离更后面的航点明显更近时，允许跳段；
      · 取距离最近者；且必须满足 `dist(候选) < dist(0 号航点)` ——
        否则保持原序号（`fallback`），绝不为了"最近"把目标拉到身后；
      · `player_xy` 不可用（None / NaN / 越界）⇒ `fallback`
        （调用方传"上次失败前的航点序号"，再拿不到才 0）。

    返回 `int` 航点序号（恒在 `[0, len-1]`）。
    """
    wps = list(waypoints or ())
    if not wps:
        return max(0, int(fallback))
    fb = min(max(0, int(fallback)), len(wps) - 1)
    if not enabled or player_xy is None:
        return fb
    try:
        px, py = float(player_xy[0]), float(player_xy[1])
    except (TypeError, IndexError, ValueError):
        return fb
    if not (math.isfinite(px) and math.isfinite(py)):
        return fb
    lo = min(max(0, int(start)), len(wps) - 1)

    def dist(i):
        try:
            return math.hypot(float(wps[i][0]) - px, float(wps[i][1]) - py)
        except (TypeError, IndexError, ValueError):
            return float("inf")

    d0 = dist(0)
    best = min(range(lo, len(wps)), key=dist)
    if dist(best) < d0:
        return int(best)
    return fb


def seg_circle_clear(p, q, center, radius):
    """线段 `p→q` 是否**不**穿过圆（障碍区）。纯函数，便于回归。

    ★ 2026-12-20（b45）：雪天圣诞树把喷泉点堵死后，需要判断「从当前位置直接
      走向门外点」这条直线会不会穿过树区 —— 穿不过去才需要绕行三角形。

    读不到坐标 / 参数非法 / 非有限值 ⇒ **返回 False（保守：不跳段）**，
    绝不因为读数脏了就放行一条穿树的直线。
    """
    try:
        px, py = float(p[0]), float(p[1])
        qx, qy = float(q[0]), float(q[1])
        cx, cy = float(center[0]), float(center[1])
        r = float(radius)
    except (TypeError, IndexError, ValueError):
        return False
    for v in (px, py, qx, qy, cx, cy, r):
        if not math.isfinite(v):
            return False
    if r <= 0.0:
        return True
    dx, dy = qx - px, qy - py
    den = dx * dx + dy * dy
    if den < 1e-9:
        return math.hypot(px - cx, py - cy) > r
    t = ((cx - px) * dx + (cy - py) * dy) / den
    t = min(1.0, max(0.0, t))
    nx, ny = px + t * dx, py + t * dy
    return math.hypot(nx - cx, ny - cy) > r


def tree_skip_to_gate(player_xy, waypoints, cur, center, radius,
                      enabled=True, min_x=None):
    """「玩家→最后一个航点（门外点）」连线不穿树区 ⇒ 返回最后一个航点序号。

    ★ 2026-12-20（b45）：修 15:56:45 那种「节点重入 → 目标跳回起点 → 倒着走回树里」。

    纯函数，便于回归。`enabled=False` / 读不到坐标 / 只有一个航点 / 已在最后一段
    ⇒ 原样返回 `cur`。`min_x` 给定时，玩家 base x 小于它（还在内墙西侧）一律不跳
    —— 否则会斜穿内墙。
    """
    wps = list(waypoints or ())
    if not enabled or len(wps) < 2 or center is None:
        return int(cur)
    last = len(wps) - 1
    if int(cur) >= last or player_xy is None:
        return int(cur)
    try:
        px = float(player_xy[0])
    except (TypeError, IndexError, ValueError):
        return int(cur)
    if not math.isfinite(px):
        return int(cur)
    if min_x is not None:
        try:
            if px < float(min_x):
                return int(cur)
        except (TypeError, ValueError):
            return int(cur)
    if not seg_circle_clear(player_xy, wps[last], center, radius):
        return int(cur)
    return last


def gate_face_east_deg(vec_w, min_deg=35.0):
    """`vec_w` 要转多少度才能面向**正东**（大门方向，纯函数，便于回归）。

    ★ 2026-12-06（b21）P0-C②：11:53 局第 2 次重试标定 `W=(+5,-14)`（角 -70°）——
      侧身面北看墙，关图量正前方棕色面积只有 0.5%；而大门在**正东**（地图 +x）。
      先按本函数算出的角度单次转镜头面向大门，再量面积，比"判远→原地小步"可靠。

    坐标系（与 `node_nav.right_of` / `backward_turn_plan` 同源）：地图 `+x`=东、`+y`=南。
      带符号顺时针转角 `deg = degrees(atan2(-wy, wx))`，`+` = 右转/顺时针
      （与 `KeyMotion.turn_deg` 同符号）：
        · `W=(+5,-14)` 朝北偏东 → **+70.3°**（右转面东）；
        · `W=(0,+1)`  朝南     → **-90°**（左转面东）；
        · `W=(+1,0)`  已朝东   → 0°。

    `abs(deg) <= min_deg`（默认 35°，基本已朝东）或向量无效/为零 ⇒ 返回 `0.0`
    （调用方据此"不转"），绝不返回 None。
    """
    try:
        wx, wy = float(vec_w[0]), float(vec_w[1])
    except (TypeError, IndexError, ValueError):
        return 0.0
    if not (math.isfinite(wx) and math.isfinite(wy)):
        return 0.0
    if abs(wx) < 1e-9 and abs(wy) < 1e-9:
        return 0.0
    deg = math.degrees(math.atan2(-wy, wx))
    if abs(deg) > float(min_deg):
        return deg
    return 0.0


class EntryNode:
    def __init__(self, cfg=None, map_reader=None, landmark_reader=None, door_reader=None,
                 log=None, stop_check=None, panel_reader=None):
        from .hud import MapReader, DoorPromptReader, MapPanelReader
        self.cfg = dict(cfg or getattr(config, "ENTRY_NODE", {}) or {})
        self.map_reader = map_reader or MapReader()
        self.landmarks = landmark_reader or MapLandmarkReader(self.cfg)
        self.doors = door_reader or DoorPromptReader()
        self.panel_reader = panel_reader if panel_reader is not None else MapPanelReader()
        self.walker = MapWalker(dict(sidestep_sec=0), log=log)
        self.log = log
        self.stop_check = stop_check
        self.phase = "idle"
        self.result = self._result("running", "尚未开始")

    def _result(self, status, reason="", **kwargs):
        out = dict(status=status, phase=self.phase, reason=reason, entered=False,
                   map_closed=False, waypoint=getattr(self, "waypoint", 0),
                   steps=getattr(self, "steps", 0), player=None, target=None,
                   offset=None, dist=None)
        out.update(kwargs)
        return out

    def _publish(self, ctx, status, reason="", **kwargs):
        self.result = self._result(status, reason, **kwargs)
        ctx.entry_node_result = dict(self.result)
        ctx.entry_node_phase = self.phase
        return dict(self.result)

    def begin(self, ctx, waypoint=0):
        """本局初始化一次；waypoint 仅供人工确认过当前航段的真机探针选择。

        状态重入应复用同一 EntryNode，不重新 begin。进楼完成标志存 ctx，
        不存 FSM 状态实例，避免 Explore/Loot 往返把本局完成记忆清掉。
        """
        # ★ 2026-12-05（b12b，D006）：**重试/重入航点续跑**的记账。
        #   重入（`_fail_or_retry`/`tasks/states.py:3788` 再调 begin）时，先把
        #   "上次停下的航点"记进 `_resume_from`，再允许首次有效读帧按玩家坐标精修；
        #   拿不到玩家坐标这一段就沿用 `_resume_from`，绝不回到 0（首局 begin 时
        #   `phase` 还是 `idle`/无旧值 ⇒ 不触发，行为与改动前逐字节相同）。
        #   ⚠️ 必须在 `self.phase = "open_map"` **之前**读旧相位。
        _prev_phase = getattr(self, "phase", "idle")
        _prev_wp = getattr(self, "waypoint", None)
        self.phase = "open_map"
        self._resume_from = None
        self._resume_pending = False
        if (bool(self.cfg.get("resume_nearest_waypoint_on_retry", True))
                and _prev_wp is not None and _prev_phase not in ("idle", None)):
            self._resume_from = int(_prev_wp)
            self._resume_pending = True
        self.waypoint = int(waypoint)
        if self._resume_pending:
            self.waypoint = max(self.waypoint, self._resume_from)
        # ★ 2026-12-05（b12b）：目标在身后转身的每节点配额（begin 复位）。
        self._backward_turns = 0
        # ★ 2026-12-19（b41）：同点反复卡死的「转身重标定」翻盘配额（begin 复位）。
        self._revisit_recalib_used = 0
        # ★ 2026-12-05 夜（b17）：位置可信度 / 单帧锚暂态 / 身后看门狗（begin 复位）。
        self._landmark_miss = 0     # 连续"同帧锚读不到"的拍数（达上限才失败）
        self._approx_n = 0          # 连续"位置跳变不可信"的拍数（3 拍后接受新基准）
        self._behind_n = 0          # 身后连续"没更近"的拍数（达 6 → 进绕障）
        self._behind_d0 = None      # 身后看门狗：上一拍的距离
        self._held_keys = set()
        self.steps = 0
        self._t0 = time.monotonic()
        self._next_read = 0.0
        self._miss = 0
        self._stuck = 0
        self._last_position = None
        self._moved = False
        # ★ 2026-12-06（b23）：跳变自适应用的上一拍时刻 / 短向量纠偏状态 /
        #   上一拍实际发出的键（固定脉冲与连续按住两条路径都要记）。
        self._last_pos_t = None
        self._calib_needs_heal = False
        self._last_step_keys = ()
        self._door_sent = False
        self._door_sent_t = 0.0
        self._door_retries = 0
        self._saw_active = False
        self._door_gone = 0
        # ★ 2026-12-04 修 `133111.log`（门进度环漏采）：漏采兜底的计数器。
        #   语义见 `_probe_indoor_after_f` 的注释；`begin` 每局必须复位。
        self._door_sent_gone = 0          # 已按 F 后门提示**连续消失**的拍数
        self._missed_ring_probed = False  # 本轮门交互是否已开图探过（防重复开图）
        self._missed_ring_probe_tries = 0 # 探图次数（< 2 有界；开图失败可再试 1 次）
        self._door_t0 = 0.0
        # ★★ 2026-09-30 真机（第 3 局）后新增：**到门外点后提示不出现 → 有界逼近**。
        #   真机事实：34 步走到门外点、等 10 秒全程 present=False → 判失败，
        #   可**同一时刻画面里大门就在正前方**（`logs/_mapref/frame44_judge_drawn.png`），
        #   而门判据区那块实际是**右侧石柱底座**（最大亮度 76~120 < 阈值 200）；
        #   全帧匹配手形图标最高 0.685 且落在画面顶部 ⇒ **提示压根没弹出来**。
        #   ⇒ 等满之后**不许立刻失败**，要有界地再逼近几步（每步复查提示）。
        self._approach_tries = 0
        self._approach_stuck = False
        self._approach_watch = None
        # ★ 2026-12-06（b18）：门口视觉判定（棕色大门面积 → 近/远）。
        #   到位后先记地图距门外点，再关图量面积；判近就不再奔跑、直接按 F。
        self._gate_visual_last = None   # 最近一次量面积的结果 dict
        self._gate_visual_at = 0.0      # 上次量面积的 monotonic 时刻（限频）
        self._gate_visual_tries = 0     # 判远后补小步的次数
        self._gate_map_dist = None      # 点3 到位时的地图距门外点（px）
        self._gate_visual_fired = False # 本局是否已由视觉判定按过 F（日志追溯）
        # ★ 2026-12-06（b23）：视觉近判据命中但门提示仍不弹时的补按次数（≤1）。
        self._gate_visual_near_retries = 0
        # ★ 2026-12-06（b21）P0-C②：门口视觉侧视 → 转面向大门**每节点最多 1 次**。
        #   11:53 局标定 W=(+5,-14)（侧身面北看墙）时，正前方棕色面积只有 0.5%，
        #   先转镜头面向大门再量；置位后绝不二次转（防"转来转去"）。`begin` 复位。
        self._gate_visual_faced = False
        # ★★ 2026-09-30 16:xx：**每局开图后的就地方向标定**（修 run 3 事故）。
        #   为什么必须每局做：W 的方向 = **相机前方**，而相机在开图前刚被 `EnterGate`
        #   转过（run 3 日志 16:23:56~58 净 +21°）⇒ 每局都不同。固定 `KEY_AXIS`
        #   在 run 3 让脚本"以为在向东、其实斜向东北"，两次撞在同一世界点。
        #   ⚠️ 关图/重开图后 `_pin` 与相位一起复位（见 `_close`）。
        self._calib = None          # 标定中间态：None=未做，dict=进行中/已完成
        self._calib_note = ""
        # ★★ 2026-09-30 真机后新增：**绕障相位**的中间态（卡死时用）。
        #   第一轮真机在 base(1051,593) 连续 4 拍零位移就 abort 了；
        #   而受控实验证明方向本来就对 ⇒ 卡死是障碍 ⇒ 该绕，且有界地绕。
        self._escape = None
        self._escape_watch = None
        # ★★★ 2026-10-01 新增：**同一位置反复卡死**的计数（修 20 轮死循环）。
        #   为什么需要：每轮绕障都"成功"（真的动了 18px，只是**沿墙滑动**），
        #   位置始终不离开 base(948,565)，于是 20 轮全被放行、耗尽 100 步上限。
        #   ⇒ 记住**上一次绕障的起点**，位置没挪窝就累加 `_revisit`。
        self._escape_spot = None     # 上一次卡死的位置（base，去视窗平移）
        self._revisit = 0            # 同一地点连续卡死次数
        # ★★ 2026-09-30：**本次开图内已由双锚验证过的平移量**（`pin`）。
        #   为什么需要它：人物自己的视野扇形会盖住"右墙双门形"，而终点就在那个
        #   方向上 ⇒ 越靠近门，那个锚越读不到（真机 0.973 → 0.876 < 0.90）。
        #   但 `read()` 原先在第一个不达标的锚处短路，于是**连活着的喷泉锚也不问**
        #   ⇒ 在离门外 45px 处判失败。这里把"早先验过的平移量"记下来交给 `read`，
        #   由后者用**并存活的锚**做交叉校验后沿用（详见 `map_landmark.read` 的注释）。
        #   ⚠️ 一旦**关图/重开图**必须清掉：视窗平移发生在两次开图之间（本模块顶部
        #      ②④ 两节有实测），跨开图沿用旧平移量就是"猜目标"。
        self._pin = None
        # ★ 2026-12-19（b42）：地图相对定位的基准记忆。
        #   首局（`phase` 还是 idle）用配置的假定出门点；**重试/重入沿用上一拍可信
        #   base** —— 角色已经走过一段了，再拿"出门点"当基准会把整套坐标拽回起点。
        #   `_rel_offset` 每次开图都必须重来（视窗平移发生在两次开图之间）。
        if _prev_phase in ("idle", None) or getattr(self, "_rel_base", None) is None:
            self._rel_base = self._rel_start_base()
        elif self._rel_enabled() and self.log:
            # ⚠️ 已知代价（写进日志便于真机复核）：相对模式**没有绝对参考**，重入时
            #   沿用的 base 是"上一拍可信读数"。若节点失败期间角色被别处（Explore）
            #   带走，这套坐标会整体偏移 ⇒ 靠卡死/绕障/门提示兜底，不靠猜。
            self.log("[首入节点] 地图相对定位：重入沿用上一拍 base(%.0f,%.0f)"
                     "（无绝对参考；若期间角色被带走，坐标会偏）"
                     % (float(self._rel_base[0]), float(self._rel_base[1])))
        self._rel_offset = None
        if not hasattr(ctx, "entry_node_done"):
            ctx.entry_node_done = False
        ctx.entry_node_pending = True
        ctx.entry_node_at_gate = False
        ctx.entry_node_interaction_complete = False
        # ★ 2026-12-04 Step6 P0（D006 可回退：删掉本段即旧行为）：新一局开局把交互
        #   策略的室内/撤离记忆同步复位，防上一局残留 indoor=True / evacuating=True
        #   让门策略误判（开局该按 G 却进入撤离/室内分支）。
        if not bool(getattr(ctx, "entry_node_done", False)):
            pol = getattr(ctx, "interact_policy", None)
            if pol is not None:
                try:
                    pol.indoor = False
                    pol.evacuating = False
                    pol._door_armed = True
                    pol._suppress_until = 0.0
                except Exception:
                    pass
        errors = self.walker._release(ctx)
        if errors:
            self.phase = "failed"
            return self._publish(ctx, "failed", "开始前无法松键：" + "; ".join(errors))
        return self._publish(ctx, "running", "节点开始：先确认地图与室外玩家")

    def _close(self, ctx, act):
        """关图后重抓并独立复读；地图未知时不允许进入门交互段。"""
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return False                 # 原生采集已隔离：旧图不能授权 G/ESC
        if not nav.close_map(ctx, act, log=self.log):
            return False
        # ★ 关图 = 本次开图结束 ⇒ 已验的平移量**立即作废**（视窗平移就发生在两次
        #   开图之间，见本模块顶部 ②④；跨开图沿用旧值 = 猜目标）。
        self._pin = None
        # ★ b42：相对定位的本次开图平移量同样**立即作废**；下次开图按「上一拍可信
        #   base」（`_rel_base`，关图期间角色不动）重新定标。
        self._rel_offset = None
        ctx.grab()
        check = getattr(self.map_reader, "is_open", None)
        if check is None:
            return False
        return check(getattr(ctx, "frame", None)) is False

    def abort(self, ctx, act, reason="外部请求停止"):
        self.phase = "failed"
        errors = self.walker._release(ctx)
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            if errors:
                reason += "；" + "; ".join(errors)
            return self._publish(ctx, "failed", reason + "；采集已隔离，仅松键，不凭旧帧关图",
                                 map_closed=False)
        try:
            closed = self._close(ctx, act)
        except KeyboardInterrupt:
            self.phase = "failed"
            errors = self.walker._release(ctx)
            if errors and self.log:
                self.log("[首入节点] 中断后的松键失败：" + "; ".join(errors))
            raise
        except Exception as exc:
            closed = False
            errors.append("关图异常：%s" % exc)
        if errors:
            reason += "；" + "; ".join(errors)
        if not closed:
            reason += "；地图未确认关闭，禁止后续动作"
        return self._publish(ctx, "failed", reason, map_closed=closed)

    def tick(self, ctx, act, now=None):
        """跑一拍。act 必须为真实 _Base.act（READY/阶段/配额的统一出口）。"""
        if self.phase in ("failed", "await_confirmation"):
            return dict(self.result)
        if self.phase == "idle":
            raise RuntimeError("EntryNode.tick 前必须 begin")
        try:
            if getattr(getattr(ctx, "cap", None), "quarantined", False):
                return self.abort(ctx, act, "采集已隔离，旧帧不授权节点输入")
            if not self.cfg.get("enabled", False):
                return self.abort(ctx, act, "首入节点总闸关闭")
            if self.stop_check and self.stop_check():
                return self.abort(ctx, act)
            if time.monotonic() - self._t0 >= float(self.cfg.get("max_sec", 90.0)):
                return self.abort(ctx, act, "首入节点超时，停止而非退回盲扫")
            if self.phase == "open_map":
                if not self.map_reader.is_open(getattr(ctx, "frame", None)):
                    if not nav.open_map(ctx, act, log=self.log):
                        return self.abort(ctx, act, "开图失败")
                self.phase = "calib" if self._calib_enabled() else "walk"
                return self._publish(ctx, "running", "地图已打开，下一拍同帧定位")
            if self.phase == "calib":
                return self._calib_tick(ctx, act)
            if self.phase == "walk":
                return self._walk_tick(ctx, act)
            if self.phase == "escape":
                return self._escape_tick(ctx, act)
            if self.phase == "close_map":
                if not self._close(ctx, act):
                    return self.abort(ctx, act, "到门外后关图失败")
                self.phase = "door"
                self._door_t0 = time.monotonic()
                ctx.entry_node_at_gate = True
                return self._publish(ctx, "at_gate", "门外到位且地图已确认关闭；等待门提示",
                                     map_closed=True)
            if self.phase == "door":
                return self._door_tick(ctx, act, time.time() if now is None else now)
            return self.abort(ctx, act, "未知节点相位")
        except KeyboardInterrupt:
            self.phase = "failed"
            errors = self.walker._release(ctx)
            if errors and self.log:
                self.log("[首入节点] 中断后的松键失败：" + "; ".join(errors))
            raise
        except Exception as exc:
            return self.abort(ctx, act, "首入节点异常：%s: %s" % (type(exc).__name__, exc))

    # ---------------- ★ 2026-12-19（b42）：室外「以地图为参考」的相对定位 ----------------
    def _rel_enabled(self):
        """D006 开关：True = 室外定位只用**地图上的玩家标记**（一个地标锚都不读）。"""
        return bool(self.cfg.get("map_relative_nav_enabled", False))

    def _rel_start_base(self):
        """首局假定的出门点 base（配置 `map_relative_start_base`，坏值退 (0,0)）。"""
        base = self.cfg.get("map_relative_start_base") or (0.0, 0.0)
        try:
            return (float(base[0]), float(base[1]))
        except (TypeError, IndexError, ValueError):
            return (0.0, 0.0)

    def _rel_commit(self, base_xy):
        """把"这一拍**可信**的 base 位置"记成下次开图反推平移量的基准。

        ⚠️ 只在读数被采纳时调用（位置跳变拍不调用）：相对模式**没有第二个锚**能把
           一次视图抖动拽回来，基准一旦被带偏，后面整套 base 坐标都跟着偏。
        """
        if not self._rel_enabled() or base_xy is None:
            return
        try:
            self._rel_base = (float(base_xy[0]), float(base_xy[1]))
        except (TypeError, IndexError, ValueError):
            pass

    def _read_offset(self, frame, data):
        """取本次开图的**视窗平移量**（`base = 屏坐标 − offset`），两种来源二选一。

        · `map_relative_nav_enabled=False`（D006 回退）：原样走 `MapLandmarkReader`
          —— 双锚一致 / pin / solo 那套证据链**一个字节都不变**。
        · True：以**地图上的玩家标记**为唯一连续参考（雪天版地图把喷泉这些装饰换了，
          锚整局读不到；室外航线又是一条直线，装饰本来就只是定位手段）：
            每次开图的**首个有效读数**由 `_resolve_offset` 裁决（★ b43）：
              ① **绝对锚**（「右墙双门形」，雪天地图上仍达标的**结构**锚）本帧可用
                 ⇒ 直接用它当 offset —— **绝对**，不受 base 漂移影响；
              ② 锚不可用（被玩家自己的视野扇形遮挡 / 假峰 / 读不到）⇒ 沿用 b42 的
                 「上一拍可信 base」反推；
              ③ base 反推值与**视图先验**（`map_view_offset`）差超过
                 `map_view_offset_tol_px` ⇒ 判 base 已漂移，改用先验。
            **同一次开图内 offset 恒定**（视窗平移只发生在两次开图之间，见
            `map_landmark` 顶部实测）⇒ 之后每拍的 base 坐标都由玩家标记位移推出。
          返回 `pinned=True` ⇒ 调用方**不会**把它写进 `_pin`（pin 是地标锚证据链的
          概念，相对模式不用它）。
        """
        if not self._rel_enabled():
            return self.landmarks.read(frame, data, pin=self._pin)
        player = _readable_player(data)
        if player is None:
            return dict(found=False, offset=None, target=None, anchors=[],
                        reason="地图上读不到玩家标记（相对定位没有参考）",
                        pinned=True, solo=False, relative=True)
        cx, cy = float(player["center"][0]), float(player["center"][1])
        if getattr(self, "_rel_offset", None) is None:
            self._rel_offset = self._resolve_offset(frame, cx, cy)
        dx, dy = self._rel_offset
        return dict(found=True, offset=(dx, dy), target=None, anchors=[],
                    reason="地图相对定位（玩家标记反推视窗平移）",
                    pinned=True, solo=False, relative=True)

    # ---------------- ★ 2026-12-20（b43）：首读 offset 的绝对再对齐 ----------------
    def _view_offset_prior(self):
        """视图平移先验（`map_view_offset`）；未配置/坏值 ⇒ None。"""
        prior = self.cfg.get("map_view_offset")
        if not prior:
            return None
        try:
            return (float(prior[0]), float(prior[1]))
        except (TypeError, IndexError, ValueError):
            return None

    def _absolute_anchor_offset(self, frame, cx, cy):
        """用**结构锚**（默认「右墙双门形」）取本帧的**绝对**视窗平移量。

        返回 `(offset, note)`；不可用时 `(None, 原因)`。

        ⚠️ 它**不做证据链裁决**（那是 `MapLandmarkReader.read()` 的事，相对模式也不
           走那条链），只问「这个锚本帧在哪、响应多少、峰有多独特」，再由本模块加两道闸：
             · 响应 ≥ 该锚阈值 **且** 峰−次峰 ≥ `map_absolute_anchor_min_margin`
               （右墙锚历史上不给 solo 授权，就是因为峰不够独特 ⇒ 这里用下限挡假峰）；
             · 按它反推的**玩家 base** 必须落在 `map_player_base_bounds` 内
               （假峰会把玩家推到地图外面去 —— 这一条专门挡它）。
        ⚠️ D006：`map_absolute_anchor_enabled=False` ⇒ 恒返回 `(None, "开关关闭")`，
           相对模式**一个锚都不读**（b42 逐字节行为）。
        """
        if not bool(self.cfg.get("map_absolute_anchor_enabled", False)):
            return None, "绝对锚开关关闭"
        name = self.cfg.get("map_absolute_anchor_name") or None
        try:
            probe = self.landmarks.probe_anchor(frame, name=name)
        except Exception as exc:      # 模板缺失 / 桩不支持 / 解码失败：一律按不可用处理
            return None, "绝对锚探针异常：%s: %s" % (type(exc).__name__, exc)
        if not isinstance(probe, dict) or not probe.get("found"):
            return None, str((probe or {}).get("reason") or "绝对锚不可用")
        label = str(probe.get("name") or name or "锚")
        score = float(probe.get("score", 0.0) or 0.0)
        thr = float(probe.get("threshold", 0.0) or 0.0)
        if not math.isfinite(score) or score < thr:
            return None, "%s 响应 %.3f < %.3f" % (label, score, thr)
        need = float(self.cfg.get("map_absolute_anchor_min_margin", 0.0) or 0.0)
        margin = float(probe.get("margin", 0.0) or 0.0)
        if not math.isfinite(margin) or margin < need:
            return None, "%s 峰−次峰 %.3f < %.3f（疑似假峰）" % (label, margin, need)
        off = probe.get("offset")
        try:
            off = (float(off[0]), float(off[1]))
        except (TypeError, IndexError, ValueError):
            return None, "%s offset 不可用" % label
        bounds = self.cfg.get("map_player_base_bounds")
        if bounds:
            try:
                x0, y0, x1, y1 = (float(v) for v in bounds)
                bx, by = cx - off[0], cy - off[1]
                if not (x0 <= bx <= x1 and y0 <= by <= y1):
                    return None, ("%s 反推玩家 base(%.0f,%.0f) 越出室外合法范围 "
                                  "(%.0f,%.0f)-(%.0f,%.0f)（疑似假峰）"
                                  % (label, bx, by, x0, y0, x1, y1))
            except (TypeError, ValueError):
                pass
        return off, "%s 响应 %.3f（阈值 %.3f）峰−次峰 %.3f" % (label, score, thr, margin)

    def _resolve_offset(self, frame, cx, cy):
        """本次开图**首读**的 offset 裁决：绝对锚 > base 反推（与先验一致）> 视图先验。

        ⚠️ D006：`map_absolute_anchor_enabled=False` 且未配 `map_view_offset`
           （或 `map_view_offset_tol_px<=0`）⇒ **逐字节**回到 b42：offset = 首读屏坐标
           − 基准 base，日志也是 b42 那一句。
        """
        base = getattr(self, "_rel_base", None) or self._rel_start_base()
        base = (float(base[0]), float(base[1]))
        base_off = (cx - base[0], cy - base[1])
        prior = self._view_offset_prior()
        tol = float(self.cfg.get("map_view_offset_tol_px", 0.0) or 0.0)
        anchor_off, note = self._absolute_anchor_offset(frame, cx, cy)
        if anchor_off is not None:
            drift = max(abs(anchor_off[0] - base_off[0]), abs(anchor_off[1] - base_off[1]))
            if self.log:
                self.log("[首入节点] 地图相对定位：本次开图首读 (%.0f,%.0f)；**绝对锚** %s"
                         " ⇒ 视窗平移 (%.0f,%.0f)；基准 base(%.0f,%.0f) 反推 (%.0f,%.0f)"
                         " 差 %.0fpx%s"
                         % (cx, cy, note, anchor_off[0], anchor_off[1],
                            base[0], base[1], base_off[0], base_off[1], drift,
                            "（基准已漂移，采用绝对锚）" if drift > max(tol, 1.0)
                            else "（两者一致）"))
            return anchor_off
        if prior is not None and tol > 0.0:
            drift = max(abs(base_off[0] - prior[0]), abs(base_off[1] - prior[1]))
            # ★ b58（D006）：锚不可用 ⇒ 恒信「上次可信 base 反推」。地图每次开图视窗
            #   都会平移（12-20 b43 实测），先验只是首开图的兜底，不能因差>tol 就把
            #   玩家 base 拽回 150px 外（真机门口因此追不可达点、顶门框 90s）。
            if bool(self.cfg.get("map_view_offset_prefer_base_inversion", False)):
                if self.log:
                    self.log("[首入节点] 地图相对定位：本次开图首读 (%.0f,%.0f)；绝对锚不可用（%s）；"
                             "沿用上次可信 base 反推 (%.0f,%.0f)（视图已平移；与首开先验 (%.0f,%.0f) "
                             "差 %.0fpx，不套先验）"
                             % (cx, cy, note, base_off[0], base_off[1],
                                prior[0], prior[1], drift))
                return base_off
            if drift > tol:
                if self.log:
                    self.log("[首入节点] 地图相对定位：本次开图首读 (%.0f,%.0f)；绝对锚不可用（%s）；"
                             "基准 base(%.0f,%.0f) 反推 (%.0f,%.0f) 与视图先验 (%.0f,%.0f)"
                             " 差 %.0fpx > %.0fpx ⇒ **判基准漂移，改用视图先验**"
                             % (cx, cy, note, base[0], base[1], base_off[0], base_off[1],
                                prior[0], prior[1], drift, tol))
                return prior
        if self.log:
            if prior is None and tol <= 0.0:
                # ★ D006 逐字节：b42 原句（绝对锚开关关闭时 note 就是"绝对锚开关关闭"）
                self.log("[首入节点] 地图相对定位：本次开图首读 (%.0f,%.0f) − 基准 base(%.0f,%.0f)"
                         " ⇒ 视窗平移 (%.0f,%.0f)（不读地标锚）"
                         % (cx, cy, base[0], base[1], base_off[0], base_off[1]))
            else:
                self.log("[首入节点] 地图相对定位：本次开图首读 (%.0f,%.0f) − 基准 base(%.0f,%.0f)"
                         " ⇒ 视窗平移 (%.0f,%.0f)（不读地标锚；绝对锚不可用：%s）"
                         % (cx, cy, base[0], base[1], base_off[0], base_off[1], note))
        return base_off


    # ---------------- 每局方向自校准（修 run 3 真机事故）----------------
    def _calib_enabled(self):
        return bool(self.cfg.get("calib_enabled", True))

    def _calib_tick(self, ctx, act):
        """开图后**就地量出**"按 W / 按 D 分别把角色推往哪个方向"，喂给选键。

        为什么必须在**每局、开图后**做（`logs/run_v2.log` 16:24 事故）：
          按 W 的位移方向 = **相机前方**，而相机在开图前刚被 `EnterGate` 转过
          （该局日志净 +21°）⇒ POC 的 W 朝东偏南 9.6°、run 3 的 W 朝东偏北 34°，
          **同一个键差 43°**。固定 `KEY_AXIS` 于是让脚本"以为在向东、其实斜向东北"。
        为什么不能"转视角让 W 对准目标"：用户 2026-09-30 明令
          「**打开地图时不能移动视角**」，而本段全程开着图 ⇒ 只能**挑按键组合**。

        三拍流程（每拍最多一段脉冲，仍走 `self.act` 过 READY/配额）：
          ① 读起点 P0 → 按 W `probe_sec` 秒；
          ② 复读 P1（**须在脉冲后新帧**）→ 按 D `probe_sec` 秒；
          ③ 复读 P2 → `resolve_vectors` 裁决两读数 → `walker.set_vectors`。
        坐标一律用**去视窗平移**的 `center − offset`，否则平移会混进位移。
        ⚠️ 量不出来**照样往下走**：`set_vectors(None, None)` ⇒ `plan` 回退 `keys_for`，
           行为与该特性引入前**逐字节相同**（D006）。**绝不因为标定失败就 abort 节点**。
        ⚠️ 探针**只发 WASD**（`walker.pulse` 里已断言），不碰视角。
        """
        if self._calib is None:
            self._calib = dict(stage="start", p0=None, p1=None, p2=None,
                               probe=float(self.cfg.get("calib_probe_sec",
                                                        self.walker.probe_sec)))
        state = self._calib
        if not self._calib_enabled():
            self.phase = "walk"
            return self._publish(ctx, "running", "方向自校准已关闭（回退固定映射）")
        if state.get("stage") == "done":
            self.phase = "walk"
            return self._publish(ctx, "running", "方向标定已收工")
        if time.monotonic() < self._next_read:
            return dict(self.result)

        frame = getattr(ctx, "frame", None)
        data = self.map_reader.read(frame)
        if not data.get("found"):
            # 地图 UI 丢了：这不是标定的错，交给行走相位去按既有判据 abort。
            self.phase = "walk"
            return self._publish(ctx, "running", "标定前地图 UI 丢失，转行走相位判定")
        player = _readable_player(data)
        if player is None:
            state.setdefault("miss", 0)
            state["miss"] += 1
            if state["miss"] >= int(self.cfg.get("max_player_miss", 3)):
                return self._calib_finish(ctx, act, "标定时连续读不到玩家标记", skip=True)
            return self._publish(ctx, "running", "标定：读不到玩家标记，原地重读")
        state["miss"] = 0
        center = (float(player["center"][0]), float(player["center"][1]))
        # 视窗平移会混进 `center` ⇒ 逐拍扣掉同一开图内的 offset（同 `_walk_tick` 的做法）
        # ★ b42：offset 来源由 `_read_offset` 统一给（相对模式 = 玩家标记反推；
        #   D006 关闭 = 原样的地标锚）。
        landmark = self._read_offset(frame, data)
        # ★ 单锚（`solo`）读数**不许建立 pin**：pin 的含义是"本次开图已由**双锚**
        #   验证过的平移量"，而 solo 只有一个锚点头 ⇒ 不能当后续沿用的依据
        #   （同 `pinned` 不自我刷新，都是同一套证据链规则）。
        if landmark.get("found") and not landmark.get("pinned") \
                and not landmark.get("solo"):
            self._pin = tuple(landmark["offset"])
        if landmark.get("found"):
            off = landmark["offset"]
            center = (center[0] - float(off[0]), center[1] - float(off[1]))
            # ★ b42：标定每拍都会真的挪位置 ⇒ 把这一拍的 base 记成下次开图的基准。
            self._rel_commit(center)
        else:
            # 没有定位锚 ⇒ 位移里可能掺着视窗平移 ⇒ **不敢用**（宁可回退固定映射）
            return self._calib_finish(ctx, act, "标定时无可用地标锚：" +
                                      str(landmark.get("reason", "")), skip=True)

        if state["stage"] == "start":
            state["p0"] = center
            state["stage"] = "w"
            return self._pulse(ctx, act, ["w"], state, "标定：按 W 探本局前方")
        if state["stage"] == "w":
            state["p1"] = center
            state["stage"] = "d"
            return self._pulse(ctx, act, ["d"], state, "标定：按 D 探本局右方")
        if state["stage"] == "d":
            state["p2"] = center
            state["stage"] = "done"
            return self._calib_finish(ctx, act, "两拍实测完成")
        if state["stage"] == "nudge":
            # ★ 换位置重试：挪开之后的那一拍重新当 P0（这一拍不再单独发键）
            state["p0"] = center
            state["stage"] = "w"
            return self._pulse(ctx, act, ["w"], state, "标定重试：按 W 探前方")
        return self._calib_finish(ctx, act, "标定相位异常：%s" % state.get("stage"),
                                  skip=True)

    def _pulse(self, ctx, act, keys, state, why):
        """发一段探针脉冲并设定"下拍才复读"的间隔。"""
        if not self.walker.pulse(ctx, act, keys, state["probe"], stop_check=self.stop_check):
            return self.abort(ctx, act, "标定移动被权限或停止条件拦下")
        self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
        return self._publish(ctx, "running", why, steps=self.steps)

    def _calib_finish(self, ctx, act, why, skip=False):
        """把两拍读数裁决成向量并登记；**任何失败都只回退，不 abort**。

        ★★ 2026-09-30 真机后新增：**量不到就换个位置再来一次**（有界）。
        为什么必须这么做（已确证，两个独立证据）：
          · 真机第 2 轮 `W 位移 3.0px 不足 6` —— 角色**正贴着墙**，按 W 被挡住；
          · 受控四方向实验里 `w` 走 7px、`a` 走 16.5px（`s`/`d` 都是 39px）
            ⇒ 那两次**也被挡了一半**。
        探针是**在原地直接开跑**的，所以起步位置可能正好贴着障碍
        ⇒ 单边被挡时 `resolve_vectors` 还能用正交模型兜（真机那次结果碰巧是对的），
          但**双边都被挡**就只能整局回退固定映射。挪一步换个位置再来，成本很低。
        ⚠️ 只对"两拍都量不到"重试；`skip=True`（读不到玩家 / 没锚）**不重试** ——
           那是环境不对，换位置也白搭。
        """
        state = self._calib or {}
        vec_w = vec_d = None
        ok = False
        if not skip and state.get("p0") and state.get("p1") and state.get("p2"):
            p0, p1, p2 = state["p0"], state["p1"], state["p2"]
            d_w = (p1[0] - p0[0], p1[1] - p0[1])
            d_d = (p2[0] - p1[0], p2[1] - p1[1])
            vec_w, vec_d, note, ok = resolve_vectors(
                d_w, d_d, min_px=float(self.cfg.get("calib_min_px", 6.0)),
                angle_tol_deg=float(self.cfg.get("calib_angle_tol_deg", 25.0)))
            self._calib_note = note
            if not ok:
                vec_w = vec_d = None
        else:
            self._calib_note = why

        # ★ 换位置重试（有界）：只在"真的量了但量不到"时做
        if (not ok and not skip
                and self.cfg.get("calib_retry_on_fail", True)
                and int(state.get("retry", 0)) < int(self.cfg.get("calib_max_retry", 1))):
            state["retry"] = int(state.get("retry", 0)) + 1
            state["stage"] = "nudge"
            state["p0"] = state["p1"] = state["p2"] = None
            keys = ["d"] if len(state.get("cands", [])) % 2 == 0 else ["a"]
            state["cands"] = list(state.get("cands", [])) + keys
            if self.log:
                self.log("[首入节点] 方向标定量不到（%s）→ 换位置重试 %d/%d（按 %s 挪开）"
                         % (self._calib_note, state["retry"],
                            self.cfg.get("calib_max_retry", 1), "+".join(keys)))
            if not self.walker.pulse(ctx, act, keys, state["probe"],
                                     stop_check=self.stop_check):
                # ⚠️ 这里**不 abort**：标定是可选优化，挪不动就回退固定映射。
                #   本函数必须守住"标定区绝不 abort"这条红线
                #   （`test_calibration_failure_never_aborts` 会盯着）——
                #   否则"标定挪不动"会升级成"整局节点失败"。
                self._calib_note = (self._calib_note or "") + "；挪位被权限拦下"
                vec_w = vec_d = None
                if self.log:
                    self.log("[首入节点] 标定挪位被拦下 → 直接回退固定映射（不 abort）")
            else:
                self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
                return self._publish(ctx, "running", "标定量不到 → 换位置重试")

        self.walker.set_vectors(vec_w, vec_d)
        # ★ 2026-12-06（b23 · D006 可回退）：单键短向量在线纠偏的布防。
        #   标定只测到单键（note 含"只测到"）或双键夹角异常（含"夹角"）时，正交基
        #   是由一段很短（< `calib_short_vec_heal_px`）的位移推出来的，方向误差会被
        #   后续连续走位放大；布防后下一拍单键实走够长即用实测位移重建正交基。
        #   0.0 = 关闭（逐字节旧行为）。
        self._calib_needs_heal = False
        if ok and vec_w and vec_d:
            _heal_px = float(self.cfg.get("calib_short_vec_heal_px", 0.0) or 0.0)
            _note = self._calib_note or ""
            if (_heal_px > 0.0
                    and ("只测到" in _note or "夹角" in _note)
                    and math.hypot(float(vec_w[0]), float(vec_w[1])) < _heal_px):
                self._calib_needs_heal = True
                if self.log:
                    self.log("[首入节点] 标定短向量 |vec_w|=%.1fpx < %.0fpx（%s）"
                             "→ 布防在线纠偏"
                             % (math.hypot(float(vec_w[0]), float(vec_w[1])),
                                _heal_px, _note))
        if self.log:
            self.log("[首入节点] 方向标定：%s ⇒ %s（%s）" % (
                self._calib_note or why,
                vector_report(self.walker.vec_w, self.walker.vec_d),
                "已启用自校准" if self.walker.vec_w else "标定失败，回退固定映射"))
        self._calib = dict(self._calib or {}, stage="done", done=True)
        self.phase = "walk"
        return self._publish(ctx, "running", "方向标定收工；下一拍开始行走")

    def _resolve_path(self):
        """按 `waypoint_set` 选路线（`stable` / `slim` / **b45 `tree`**）。

        ⚠️ **作用域规则（防止测试桩被全局开关带崩）**：只有 `cfg` 里**显式带
          `waypoint_set` 键**（= 真正来自 `config.ENTRY_NODE`）才生效；
          测试桩自建的 cfg（只传 `waypoints_base`）**不传这个键** → 一律走
          `waypoints_base`（桩传什么用什么，行为可预期）。
        """
        if "waypoint_set" not in self.cfg:
            return tuple(self.cfg.get("waypoints_base") or ())
        _wset = str(self.cfg.get("waypoint_set") or "stable")
        if _wset == "tree" and self.cfg.get("waypoints_tree"):
            return tuple(self.cfg.get("waypoints_tree") or ())
        if _wset == "slim" and self.cfg.get("waypoints_slim"):
            return tuple(self.cfg.get("waypoints_slim") or ())
        return tuple(self.cfg.get("waypoints_base") or ())

    def _tree_skip(self, base_xy, path, log_tag=""):
        """b45：到门外点直线不穿树区 ⇒ 跳到最后一个航点。返回**是否跳了**。

        `tree_zone_skip_enabled` / `tree_zone_enabled` 任一为假 ⇒ 永不跳（逐字节旧行为）。
        """
        if not bool(self.cfg.get("tree_zone_skip_enabled", False)):
            return False
        if not bool(self.cfg.get("tree_zone_enabled", False)):
            return False
        if len(path) < 2 or self.waypoint >= len(path) - 1:
            return False
        _new = tree_skip_to_gate(
            base_xy, path, self.waypoint,
            self.cfg.get("tree_zone_center"),
            self.cfg.get("tree_zone_radius", 0.0),
            enabled=True,
            min_x=self.cfg.get("tree_skip_min_x"))
        if _new == self.waypoint:
            return False
        if self.log:
            self.log("[首入节点] 树区跳段%s：玩家 base(%.0f,%.0f) → 门外点连线不穿树区"
                     " ⇒ 航点 %d → %d（不再回头穿树）"
                     % (log_tag, float(base_xy[0]), float(base_xy[1]),
                        int(self.waypoint), int(_new)))
        self.waypoint = int(_new)
        self._stuck = 0
        return True

    def _zone_ok(self, base_x, enabled_key, zone_key):
        """b45：约束的 **x 作用域** —— 只在开口那一条生效。

        `enabled_key` 不存在/为假 ⇒ 一律 True（逐字节旧行为，D006）。
        """
        if not bool(self.cfg.get(enabled_key, False)):
            return True
        try:
            lo, hi = (float(v) for v in self.cfg.get(zone_key, (0.0, 1e9)))
        except (TypeError, ValueError):
            return True
        try:
            return lo <= float(base_x) <= hi
        except (TypeError, ValueError):
            return True

    def _walk_tick(self, ctx, act):
        if time.monotonic() < self._next_read:
            return dict(self.result)
        frame = getattr(ctx, "frame", None)
        data = self.map_reader.read(frame)
        if not data.get("found"):
            return self.abort(ctx, act, "行走时地图 UI 丢失")
        player = _readable_player(data)
        if player is None:
            self._miss += 1
            if self._miss >= int(self.cfg.get("max_player_miss", 3)):
                return self.abort(ctx, act, "连续读不到室外玩家标记，零移动")
            return self._publish(ctx, "running", "读不到玩家标记，原地重读")
        self._miss = 0
        landmark = self._read_offset(frame, data)
        if not landmark.get("found"):
            # ★ 2026-12-05 夜（b17）：**单帧锚失败不再立刻判死**。
            #   23:09 局在"刚转过镜头"的同一帧连吃 4 次 `同帧入口定位失败`，
            #   每次都把整个节点打回 Explore。相机刚动过时锚响应 0.463 是暂态
            #   （下一拍重抓帧才是新画面），⇒ 连续 miss 达 `landmark_miss_max`
            #   才失败；中间只重读，不计步、不判死。
            #   ⚠️ 测试桩的 cfg 不带此键 ⇒ 默认 1 = 逐字节旧行为（D006）。
            self._landmark_miss = int(getattr(self, "_landmark_miss", 0)) + 1
            _miss_max = max(1, int(self.cfg.get("landmark_miss_max", 1) or 1))
            if self._landmark_miss < _miss_max:
                self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
                if self.log:
                    self.log("[首入节点] 入口锚暂未读到（%s）→ 第 %d/%d 拍，重读（不判失败）"
                             % (landmark.get("reason", ""), self._landmark_miss, _miss_max))
                return self._publish(ctx, "running",
                                     "入口锚暂未读到 → 原地重读（%d/%d）"
                                     % (self._landmark_miss, _miss_max))
            return self.abort(ctx, act, "同帧入口定位失败：" + landmark.get("reason", ""))
        self._landmark_miss = 0
        # 只有**严格双锚一致**（`pinned=False`）才建立/刷新 pin；沿用来的值不自我刷新
        # （否则一次沿用会变成下一次沿用的依据 —— 证据链就断了）。
        # ★ 单锚（`solo=True`）同理**不许**建立 pin：它只有一个锚点头。
        if not landmark.get("pinned") and not landmark.get("solo"):
            self._pin = tuple(landmark["offset"])
        # ★★ 2026-10-01（用户）：检查点**两版并存**，`waypoint_set` 选版本
        #   （b45 新增 `tree` = 圣诞树直角三角形绕行；作用域规则见 `_resolve_path`）。
        path = self._resolve_path()
        if not path or self.waypoint < 0 or self.waypoint >= len(path):
            return self.abort(ctx, act, "入口路线或当前航段无效")
        cx, cy = (float(v) for v in player["center"])
        dx, dy = landmark["offset"]
        # ★ 2026-12-05（b12b，D006）：**重试/重入航点续跑** —— 只在重开图后的首个
        #   有效读帧里选一次（选完即清 `_resume_pending`，同一次开图内不许再跳段）。
        #   坐标用**去掉视窗平移的 base**（`cx-dx, cy-dy`），与 `path` 同一坐标系。
        if getattr(self, "_resume_pending", False):
            _old_wp = int(self.waypoint)
            self.waypoint = resume_waypoint_index(
                (cx - float(dx), cy - float(dy)), path,
                start=int(getattr(self, "_resume_from", 0) or 0),
                fallback=_old_wp,
                enabled=bool(self.cfg.get("resume_nearest_waypoint_on_retry", True)))
            self._resume_pending = False
            if self.log:
                self.log("[首入节点] 重试续跑：上次航点 %d → 玩家 base(%.0f,%.0f) ⇒ 选航点 %d/%d"
                         % (_old_wp, cx - float(dx), cy - float(dy),
                            self.waypoint, len(path) - 1))
        # ★ 2026-12-20（b45）：**树区跳段** —— 到门外点直线不穿树区就直接去门外点，
        #   不再按航点表回头穿树（15:56:45「重入 → 目标跳回起点 → 倒着走回树里」）。
        #   开关默认假 ⇒ 旧测试桩逐字节不变（D006）。
        self._tree_skip((cx - float(dx), cy - float(dy)), path)
        bx, by = path[self.waypoint]
        tx, ty = float(bx) + dx, float(by) + dy
        ex, ey = tx - cx, ty - cy
        dist = math.hypot(ex, ey)
        detail = dict(player=(cx, cy), target=(tx, ty), offset=(dx, dy), dist=dist)
        # ★ C（2026-10-03，用户拍板方案 C+A）：**走位过程中**的 y 软约束 ——
        #   出了开口安全带就把走位目标的 y 拉回安全带中心。
        #
        #   ⚠️⚠️ 为什么不是"到达点0 时检查 y"（我第一版写错的形态）：
        #     `arrive_px=25` ⇒ 玩家到达点0(940,508) 时 y 必然落在 483~533，
        #     **天然就在安全带 (470,545) 内** ⇒ 那个检查**一次都不会触发**。
        #     真数据（`tools/diag_entry_stuck.py`）也印证：到达点0 时 base y=491 是
        #     合格的，**是走向点1 的途中 y 漂到 424~458** 才撞上内墙开口上沿。
        #     ⇒ 约束必须作用在**走位过程中**，不是只在"到位"那一刻。
        #
        #   不满足时改写 ey 朝安全带走，dist 变大 ⇒ **不会误判到位**，走位自然先对齐。
        #   ⚠️ `gate_align_enabled=False` ⇒ 逐字节旧行为（只看 dist，D006）。
        if self.cfg.get("gate_align_enabled", True) and "gate_align_y" in self.cfg:
            y_lo, y_hi = (float(v) for v in self.cfg["gate_align_y"])
            base_y = cy - dy
            # ★★ 作用域（**必须限定**，否则会红一批）：只在**目标本身就在安全带内**的
            #   航段上生效 —— 这条带是**内墙开口的专用几何**（开口 y=458~559），
            #   只适用于"走开口轴线 y≈508"的路径；别的 y 的航段不该被它绑架。
            #   ⚠️ 反例（2026-10-03 实测，4 条现有钉子当场变红）：单点航段 `(1238,182)`
            #      的 base y=182 不在带内，若无条件施加就把它的 ey 改写、永不判到位。
            #   ★ b45：再加 **x 作用域** —— 只在**内墙开口那一条**（`gate_align_zone_x`）
            #      生效；出了开口（树区/斜边段）再按 y≈508 拉就是**横穿圣诞树**。
            if (y_lo <= (ty - dy) <= y_hi and not (y_lo <= base_y <= y_hi)
                    and self._zone_ok(cx - float(dx), "gate_align_zone_enabled",
                                      "gate_align_zone_x")):
                want_y = 0.5 * (y_lo + y_hi)
                ey = (want_y + dy) - cy
                dist = math.hypot(ex, ey)
                detail = dict(player=(cx, cy), target=(tx, want_y + dy),
                              offset=(dx, dy), dist=dist, align_y=base_y)
        # 比较去掉视窗平移后的玩家坐标，避免把地图平移当成角色移动。
        position = (cx - dx, cy - dy)
        # ★ 2026-12-05 夜（b17）：**位置可信度闸**（单拍跳变不决策）。
        #   跳变 > `pos_jump_px` 只可能是"视图平移被重估 / 粗定位换锚"，不是角色瞬移；
        #   这一拍照常走，就会拿错基准判"到位/卡死/身后"。⇒ 只记读数，下一拍再比。
        #   ⚠️ 测试桩 cfg 不带此键 ⇒ 默认 1e9 = 永不触发（D006）。
        jump = None
        if self._last_position is not None:
            jump = math.hypot(position[0] - self._last_position[0],
                              position[1] - self._last_position[1])
        _jump_lim = float(self.cfg.get("pos_jump_px", 1e9) or 1e9)
        # ★ 2026-12-06（b23 · D006 可回退）：**跳变阈值按真实 dt 自适应**。
        #   b17 固定 40px 是按 0.2~0.3s 快拍标的；偶发慢帧（OCR/重规划卡 2s+）时
        #   真走位 100px 会被误判为视图平移而整拍不决策。只在 dt > 0.8s 时放宽到
        #   max(40, dt × 65px/s)，硬顶 220px；`pos_jump_dt_px_per_sec=0.0`（旧测试桩
        #   不传此键）⇒ 逐字节保持 b17 固定阈值。
        _dt_rate = float(self.cfg.get("pos_jump_dt_px_per_sec", 0.0) or 0.0)
        _prev_t = getattr(self, "_last_pos_t", None)
        if _prev_t is not None and _dt_rate > 0.0:
            _dt = max(0.0, time.monotonic() - float(_prev_t))
            if _dt > 0.8:
                _jump_lim = min(220.0, max(_jump_lim, _dt * _dt_rate))
        if jump is not None and jump > _jump_lim:
            self._approx_n = int(getattr(self, "_approx_n", 0)) + 1
            # 连续 3 拍都跳 ⇒ 不是暂态，是新基准（粗定位换锚后的稳定结果）。
            # 必须接受，否则会永远停在"只重读"，等 FSM 超时。
            if self._approx_n >= 3:
                self._approx_n = 0
                self._last_position = position
                self._last_pos_t = time.monotonic()
                if self.log:
                    self.log("[首入节点] 位置连续 3 拍跳变 > %.0fpx → 接受新基准继续"
                             % _jump_lim)
            else:
                # ★ 2026-12-06（b21）P0-B：**跳变这一拍必须松开持续按住的 WASD**。
                #   11:53 局 11:56:27 行进间保持按住 `d+w`，离门外点仅 9px 时触发
                #   单拍跳变 124px（> `pos_jump_px=40`）→ 本拍"只重读不决策"，
                #   但旧代码没松键 ⇒ 角色继续按住冲过头、丢标记 ⇒ 第 1/2 次失败。
                #   ⚠️ D006 回退：`pos_jump_release_keys=False` ⇒ 逐字节 b17 旧行为。
                if (bool(self.cfg.get("pos_jump_release_keys", True))
                        and getattr(self, "_held_keys", None)):
                    errors = self.walker._release(ctx)
                    self._held_keys = set()
                    if errors and self.log:
                        self.log("[首入节点] 位置跳变松键失败：" + "; ".join(errors))
                self._moved = False
                self._last_position = position
                self._last_pos_t = time.monotonic()
                self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
                if self.log:
                    self.log("[首入节点] 位置单拍跳变 %.0fpx > %.0f → 视为视图平移/粗定位，"
                             "本拍只重读、不决策" % (jump, _jump_lim))
                return self._publish(ctx, "running",
                                     "位置跳变 %.0fpx（不可信）→ 本拍只重读" % jump, **detail)
        else:
            self._approx_n = 0
        # ★ b42：这一拍的 base 读数**已被采纳**（跳变拍在上面就 return 了）⇒ 记成
        #   下次开图反推视窗平移的基准（相对模式没有第二个锚能纠偏，基准必须只收可信读数）。
        self._rel_commit(position)
        if self._moved and self._last_position is not None:
            changed = jump
            # ★ 2026-12-06（b23 · D006 可回退）：**单键短向量在线纠偏**。
            #   标定只测到单键/夹角异常时，正交基是由 < `calib_short_vec_heal_px`
            #   的短位移推的；这拍仍是**同一个单键**且实走够长（且不是跳变拍），
            #   就用实测位移反推该键的真实方向，并按 `right_of` 重建正交基。
            #   0.0 / 旧测试桩不传此键 ⇒ 不纠偏（逐字节旧行为）。
            _heal_px = float(self.cfg.get("calib_short_vec_heal_px", 0.0) or 0.0)
            if (getattr(self, "_calib_needs_heal", False) and _heal_px > 0.0
                    and (jump is None or jump <= _jump_lim)):
                _keys = tuple(getattr(self, "_last_step_keys", ()) or ())
                _dx = position[0] - self._last_position[0]
                _dy = position[1] - self._last_position[1]
                if len(_keys) == 1 and math.hypot(_dx, _dy) >= _heal_px:
                    _key = str(_keys[0]).lower()
                    if _key == "w":
                        _vw = (_dx, _dy)
                    elif _key == "s":
                        _vw = (-_dx, -_dy)
                    elif _key == "d":
                        _vw = left_of((_dx, _dy))      # d 实测 = vec_d
                    elif _key == "a":
                        _vw = left_of((-_dx, -_dy))    # a 实测 = -vec_d
                    else:
                        _vw = None
                    if _vw is not None:
                        _vd = right_of(_vw)
                        self.walker.vec_w = _vw
                        self.walker.vec_d = _vd
                        self._calib_needs_heal = False
                        if self.log:
                            self.log("[首入节点] 短向量在线纠偏：按 %s 实走 "
                                     "(%.1f,%.1f)px ≥ %.0fpx → vec_w=(%.1f,%.1f)、"
                                     "vec_d=(%.1f,%.1f)"
                                     % (_key, _dx, _dy, _heal_px,
                                        _vw[0], _vw[1], _vd[0], _vd[1]))
            self._stuck = self._stuck + 1 if changed <= float(self.cfg.get("stuck_px", 3)) else 0
            if self._stuck >= int(self.cfg.get("max_stuck_steps", 4)):
                # ★★★ 2026-09-30 真机后改：**不再直接失败，先进绕障相位**。
                #   第一轮真机就是这样白跑的（连续 4 拍零位移 → abort）。
                #   而受控四方向实验证明：**方向本来就对**（斜走合成差 0.4°），
                #   卡死是障碍 ⇒ 该做的是"绕"，不是"放弃"。
                keys0 = self.walker.plan(ex, ey, float(self.cfg.get("dead_px", 9.0)))
                if not self.cfg.get("escape_enabled", True):
                    # 灰度开关：关掉 ⇒ 与改动前**逐字节相同**（直接 abort，D006）
                    return self.abort(ctx, act, "地图玩家连续不动；停止，不盲目侧移穿墙")
                return self._enter_escape(ctx, act, keys0, (ex, ey), detail)
        self._moved = False
        self._last_position = position
        self._last_pos_t = time.monotonic()
        final = self.waypoint == len(path) - 1
        radius = float(self.cfg.get("gate_arrive_px" if final else "arrive_px", 18 if final else 25))
        if dist <= radius:
            if final:
                self.phase = "close_map"
                # ★ 2026-12-06（b18）：记下「地图双检①」的距门读数，关图后量棕色面积。
                self._gate_map_dist = float(dist)
                if self.log and bool(self.cfg.get("gate_visual_enabled", False)):
                    self.log("[首入节点] 门口双检①地图：玩家距门外点 %.1fpx"
                             "（≤%.0f 即贴门）→ 关图量棕色大门面积"
                             % (float(dist), float(radius)))
                return self._publish(ctx, "running", "地图门外点到位；下一拍确认关图", **detail)
            self.waypoint += 1
            self._stuck = 0
            return self._publish(ctx, "running", "中间点到位；下一拍重新定位下一点", **detail)
        if self.steps >= int(self.cfg.get("max_steps", 100)):
            return self.abort(ctx, act, "地图行走步数达到上限")
        dead = float(self.cfg.get("dead_px", 9.0))
        keys = self.walker.plan(ex, ey, dead)
        # ★ 2026-12-05（b12b，D006）：**目标在身后 → 先转镜头，不按 s**。
        #   决策在纯函数 `node_nav.backward_turn_plan` 里（三条同时成立才转：
        #   组合含 s + 「目标方向 vs vec_w」夹角 > 阈值 + 配额/原语可用）。
        #   关闭开关 / 超限 / 原语不可用 ⇒ 该函数返回原组合 ⇒ 本拍逐字节旧行为。
        turn = backward_turn_plan(
            ex, ey, keys, self.walker.vec_w, self.walker.vec_d,
            enabled=bool(self.cfg.get("backward_turn_enabled", True)),
            deg_threshold=float(self.cfg.get("backward_turn_deg_threshold", 120.0)),
            max_deg=float(self.cfg.get("backward_turn_max_deg", 180.0)),
            turns_used=int(getattr(self, "_backward_turns", 0)),
            max_per_node=int(self.cfg.get("backward_turn_max_per_node", 2)),
            turn_available=self._turn_primitive_available(ctx))
        if turn["turn"]:
            # ★ 2026-12-05 夜（b17）：**身后不转镜头**（默认 "stuck_only"）。
            #   23:09 局：单拍过冲 56px 判「身后 128°」→ 关图硬转 128°、把唯一
            #   可靠的资产（刚测出的双轴）作废 → 重开图锚 0.463×4 → 节点两连败。
            #   ⇒ 默认只后退/横移；连续 6 拍不更近才交**绕障**（那里的转向是
            #   "关图后仍不动"的硬证据）。"always" = b12b 旧行为（D006 可回退）。
            _mode = str(self.cfg.get("backward_turn_mode") or "always").lower()
            if _mode == "stuck_only":
                if self._behind_d0 is None or dist < float(self._behind_d0) - 2.0:
                    self._behind_d0 = float(dist)
                    self._behind_n = 0
                self._behind_n = int(getattr(self, "_behind_n", 0)) + 1
                if self._behind_n == 1 and self.log:
                    self.log("[首入节点] 目标在身后 %.0f° 但 mode=stuck_only → 按 %s "
                             "后退/横移（不转镜头；连续 6 拍不靠近转绕障）"
                             % (float(turn.get("angle", 0.0)), "+".join(keys)))
                if self._behind_n >= 6:
                    self._behind_n = 0
                    self._behind_d0 = None
                    self._held_keys = set()
                    return self._enter_escape(ctx, act, keys, (ex, ey), detail)
                return self._send_walk_keys(ctx, act, keys, dist, detail, final)
            return self._backward_turn_tick(ctx, act, turn, keys, dist, detail, final)
        # 目标已不在身后 ⇒ 身后看门狗归零（否则下一次"身后"会被旧计数直接推去绕障）
        self._behind_n = 0
        self._behind_d0 = None
        return self._send_walk_keys(ctx, act, keys, dist, detail, final)

    def _send_walk_keys(self, ctx, act, keys, dist, detail, final):
        """把这一拍的走位键真正发出去（原 `_walk_tick` 尾部，一处不改动语义）。

        抽出来是为了让「转身回退」这条路径也能**逐字节复用**旧的发送/节流逻辑。
        """
        maximum = float(self.cfg.get("gate_max_step_sec" if final else "step_sec", 0.40 if final else 0.8))
        minimum = min(maximum, float(self.cfg.get("min_step_sec", 0.15)))
        rate = max(1.0, float(self.cfg.get("control_px_per_sec", 32.0)))
        seconds = max(minimum, min(maximum, dist / rate * 0.5))
        # ★ 2026-12-05 夜（b17）：**量化残差限幅**。
        #   相机轴向与 8 向键位不对齐（如 W 偏 −19°）时，每拍都有系统性侧向误差，
        #   误差 ∝ 步长；23:09 局 2 秒 `a+w` 冲过目标 y 整整 56px 就是这么来的。
        #   残差 > `skew_step_shrink_deg` ⇒ 单拍 ×factor（仍 ≥ min_step_sec），
        #   并且**这一拍退回定长脉冲**（continuous 模式会一直按住，
        #   方向不变就不松键 ⇒ 越线后还在冲，正是 56px 过冲的形态）。
        _shrink = False
        _skew_max_d = float(self.cfg.get("skew_step_shrink_max_dist_px", 0.0) or 0.0)
        _skew_in_range = (_skew_max_d <= 0.0) or (dist <= _skew_max_d)
        if (bool(self.cfg.get("skew_step_shrink", False)) and _skew_in_range
                and self.walker.vec_w is not None):
            resid = None
            try:
                tgt, ply = detail.get("target"), detail.get("player")
                if tgt and ply:
                    resid = key_quant_residual_deg(float(tgt[0]) - float(ply[0]),
                                                   float(tgt[1]) - float(ply[1]),
                                                   self.walker.vec_w)
            except (TypeError, ValueError, IndexError):
                resid = None
            if resid is not None and resid > float(self.cfg.get("skew_step_shrink_deg", 15.0)):
                seconds = max(minimum, seconds * float(
                    self.cfg.get("skew_step_shrink_factor", 0.6)))
                _shrink = True
                if self.log and int(getattr(self, "steps", 0)) % 10 == 0:
                    self.log("[首入节点] 键位量化残差 %.0f° → 单拍限幅 %.2fs（防过冲，退出连续按住）"
                             % (resid, seconds))
        # ★★ 2026-10-02（用户："按一下停一下，效率太低"）：**行进间保持**。
        #   旧行为 = `walker.pulse(...)`，其 `finally` **每步必松键** + `settle 0.25s`
        #   ⇒ W 占空比 ≈ 0.8/(0.8+0.25+定位) ≈ **40%** ⇒ "按一下停一下"。
        #   新行为（`continuous`，默认开）：方向没变 → **什么都不发**（W 还按着），
        #   只把"本步截止时刻"往后推；方向变了 → `KeyMotion.move` 只发差量（松旧按新）。
        #   精度不降：每拍仍重抓帧、仍按同帧读数闭环；松键只在 ①方向变化 ②到位
        #   ③卡死进绕障 ④abort/完成（`close_map` 相位会显式 `_release`）时发生。
        #   ⚠️ **可回退**：`continuous=False` → 逐字节回到 `pulse` 旧行为（D006）。
        if (self.cfg.get("continuous", True) and not _shrink
                and getattr(ctx, "motion", None) is not None):
            # ★ 仅在**有 motion 层**时启用（真机路径）。测试桩（`motion=None`）
            #   与老工具继续走旧 `pulse` —— 它们的断言钉着 pulse 的事件契约，
            #   别让生产开关把它们带崩（本班踩过：一处分支，13 条红）。
            from tasks.states import READY as _READY      # ★ 函数内导入（同 pulse）
            motion = getattr(ctx, "motion", None)
            want = self.walker.wanted_from(keys)
            changed = (want != getattr(self, "_held_keys", set()))
            # ★ 走 `act` 的 **READY 闸**（与 pulse 同契约）：权限不给 ⇒ 这一拍
            #   **一个键都不发**、也不推进（返回由 abort 路径接管）。
            sent = act(ctx, "节点导航：按 %s（行进间保持）" % "+".join(sorted(want)),
                       bool(_READY.get("motion")),
                       self._hold_step, ctx, motion, want, changed)
            if not sent:
                return self.abort(ctx, act, "地图移动被权限或停止条件拦下")
            self._held_keys = set(want)
            # ★ 2026-12-06（b23）：记下本拍实际发出的键，供短向量在线纠偏反推方向。
            self._last_step_keys = tuple(keys)
            self.steps += 1
            self._moved = True
            # ★ 复读节奏与旧行为**一致**（`settle_sec`）—— 只去掉"松键"这一件事。
            #   卡死/绕障的时序全靠这个间隔（测试钉着），别动它。
            self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
            return self._publish(ctx, "running",
                                 "行进间复读（按住 %s）" % "+".join(sorted(want)), **detail)
        if _shrink and getattr(self, "_held_keys", None):
            # 从"连续按住"切回"定长脉冲"：先把 motion 状态清成中立，否则
            # `move` 以为键还按着 → 不再发事件，而脉冲的 key_up 已把键松开。
            self.walker._release(ctx)
            self._held_keys = set()
        if not self.walker.pulse(ctx, act, keys, seconds, stop_check=self.stop_check):
            return self.abort(ctx, act, "地图移动被权限或停止条件拦下")
        self._last_step_keys = tuple(keys)
        self.steps += 1
        self._moved = True
        self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
        return self._publish(ctx, "running", "短步后等待新帧复读", **detail)

    # ---------------- 绕障相位（2026-09-30 真机后新增）----------------
    def _hold_step(self, ctx, motion, want, changed):
        """行进间保持的一拍：**只在方向变化时发差量键**（W 连续按住不中断）。

        ⚠️ 与 `walker.pulse` 的区别：这里**不松键**（那是"按一下停一下"的根源）；
           松键只发生在 ①方向变化（`move` 自动发差量）②到位 ③绕障 ④完成/abort
           （这些路径都会显式 `_release`）。
        """
        if motion is not None and changed:
            motion.move(forward=int("w" in want) - int("s" in want),
                        strafe=int("d" in want) - int("a" in want), run=False)
        return True

    # ---------------- 目标在身后：转镜头（2026-12-05 b12b，D006）----------------
    def _turn_primitive_available(self, ctx):
        """转镜头原语可用吗：`ctx.motion.turn_deg` 存在且 `turn_ready=True`。

        ⚠️ 只看**原语**；`READY["motion"]` 的闸由 `act` 在真正发动作时再拦一次
           （被拦 ⇒ `act` 返回 False ⇒ 走"关图后失败"的兜底，见 `_backward_turn_tick`）。
        """
        motion = getattr(ctx, "motion", None)
        if motion is None or not callable(getattr(motion, "turn_deg", None)):
            return False
        return bool(getattr(motion, "turn_ready", False))

    def _backward_turn_tick(self, ctx, act, plan, keys, dist, detail, final):
        """目标在身后：**关图 → 转镜头 → 作废标定 → 下拍重开图重定位**（本拍不发 s）。

        ⚠️ 必须先关图：地图开着时的鼠标位移 = **平移地图**（`core/nav.py::_close_map`
           注释里的「划到最左边」），不是转镜头。
        ⚠️ 关图失败 ⇒ 地图还开着、画面状态未变 ⇒ **本拍照旧按 s**（逐字节旧行为）。
        ⚠️ 关图成功但转向没发出去（READY 被拦 / 原语抛错）⇒ 先把本节点转身配额
           用满（防"关了又开、开了又关"的死循环），本拍**不动**，下拍重开图后按
           旧组合走（日志留痕）。
        """
        from tasks.states import READY as _READY
        errors = self.walker._release(ctx)
        self._held_keys = set()
        if errors and self.log:
            self.log("[首入节点] 转身前松键失败：" + "; ".join(errors))
        if not self._close(ctx, act):
            if self.log:
                self.log("[首入节点] ⚠️ 想转镜头但地图没关掉 → 本拍不转，按旧组合 %s"
                         % "+".join(keys))
            return self._send_walk_keys(ctx, act, keys, dist, detail, final)
        motion = getattr(ctx, "motion", None)
        deg = float(plan["deg"])
        self._backward_turns = int(getattr(self, "_backward_turns", 0)) + 1
        try:
            sent = act(ctx, "首入节点：目标在身后 → 转镜头 %+.0f°" % deg,
                       bool(_READY.get("motion")), motion.turn_deg, deg)
        except Exception as exc:                    # noqa: BLE001
            sent = False
            if self.log:
                self.log("[首入节点] 转镜头异常：%s: %s" % (type(exc).__name__, exc))
        if not sent:
            # 关图已成功：不能留在 walk（下一帧是关着的图 ⇒ 会被判"地图 UI 丢失"）。
            self._backward_turns = int(self.cfg.get("backward_turn_max_per_node", 2))
            self.phase = "open_map"
            self._next_read = 0.0
            if self.log:
                self.log("[首入节点] ⚠️ 目标在身后但转镜头被拦/失败 → 关图收尾，"
                         "下拍重开图按旧组合（本节点不再尝试转身）")
            return self._publish(ctx, "running",
                                 "目标在身后但转镜头被拦/失败 → 关图收尾，下拍重开图按旧组合",
                                 **detail)
        self.walker.invalidate_vectors("entry_backward_turn")
        self._calib = None
        self._stuck = 0
        self._moved = False
        self.phase = "open_map"
        self._next_read = 0.0
        if self.log:
            self.log("[首入节点] 目标在身后 %.0f°（原组合 %s）→ 已关图转镜头 %+.0f°"
                     "（第 %d/%d 次），旧标定作废，下拍重开图重标定"
                     % (float(plan.get("angle", 0.0)), "+".join(keys), deg,
                        self._backward_turns,
                        int(self.cfg.get("backward_turn_max_per_node", 2))))
        return self._publish(ctx, "running",
                             "目标在身后 → 转镜头 %+.0f°（本拍不发 s；下拍重开图重定位）" % deg,
                             **detail)

    # ---------------- 同点反复卡死：放弃前的一次翻盘（2026-12-19 b41，D006）----------------
    def _revisit_recalib(self, ctx, act, detail):
        """同点连卡到 abort 阈值前的一次翻盘：关图 → 转 90° → 作废标定 → 重开图重标定。

        ★ 2026-12-19 b41（D006 回退：`escape_revisit_recalib_enabled=False`）。
        12-18 夜四连败现场：标定退化（`只测到 D ⇒ W=left_of(D)`、`夹角 17° ⇒
        W=(-1,+20)`）后角色在 `x≈1187..1206` 同点连卡 5 次，旧逻辑直接 abort，
        整局 0 收益、每局重买 45000 墨迹。这里复刻 `_backward_turn_tick` 已验收的
        原语（松键 → 关图 → `turn_deg` → `invalidate_vectors` → `open_map`），
        转头 90° 换个视角重标定再试；每节点一次（`begin` 复位），仍卡死才诚实 abort。
        """
        from tasks.states import READY as _READY
        errors = self.walker._release(ctx)
        self._held_keys = set()
        if errors and self.log:
            self.log("[首入节点] 翻盘前松键失败：" + "; ".join(errors))
        player = detail.get("player") or (0.0, 0.0)
        if not self._close(ctx, act):
            self._escape = None
            self._escape_watch = None
            if self.log:
                self.log("[首入节点] ⚠️ 同点翻盘要转镜头但地图没关掉 → 放弃翻盘")
            return self.abort(
                ctx, act, "同一点 base(%.0f,%.0f) 连续 %d 次卡死且关图失败；停止"
                % (float(player[0]), float(player[1]), self._revisit))
        motion = getattr(ctx, "motion", None)
        self._revisit_recalib_used = int(getattr(self, "_revisit_recalib_used", 0)) + 1
        deg = 90.0 if self._revisit_recalib_used % 2 == 1 else -90.0
        sent = False
        try:
            sent = act(ctx, "首入节点：同点卡死 → 转镜头 %+.0f° 换视角重标定" % deg,
                       bool(_READY.get("motion")), motion.turn_deg, deg)
        except Exception as exc:                    # noqa: BLE001
            if self.log:
                self.log("[首入节点] 翻盘转镜头异常：%s: %s"
                         % (type(exc).__name__, exc))
        self.walker.invalidate_vectors("entry_revisit_recalib")
        self._calib = None
        self._calib_note = "同点卡死翻盘：作废旧标定"
        self._stuck = 0
        self._moved = False
        self._revisit = 1
        self._escape = None
        self._escape_watch = None
        self.phase = "open_map"
        self._next_read = 0.0
        if self.log:
            self.log("[首入节点] 同点连续卡死 → 翻盘：关图转镜头 %+.0f°（%s），"
                     "作废标定，下拍重开图重标定（本节点第 %d 次）"
                     % (deg, "已发" if sent else "被拦/失败",
                        self._revisit_recalib_used))
        return self._publish(ctx, "running",
                             "同点卡死 → 关图转身重标定（翻盘 1 次）", **detail)

    def _enter_escape(self, ctx, act, keys0, toward, detail):
        """卡死 → 进入绕障相位，**逐候选试探**（每拍试一个，并复读位置验证）。

        ⚠️ `act` 是 2026-10-01 新增的参数：同点反复卡死要**诚实 abort**，
           而 `abort` 需要 `act` 才能关图/松键。
           （本参数由回归 `test_same_spot_repeated_stuck_aborts` 抓出来过 ——
            当时漏传，真机一卡就是 `NameError`，整节点异常收场。）

        ★★★ 2026-10-01 新增「**同一位置反复卡死**」判据 ★★★
        事故形状（`logs/_speed.log` 00:16:03~00:21:37，**同一局重复约 20 轮**）：
            卡住4拍 → 绕障试 a(0px 被墙) → 试 d(+18px **沿墙滑动**) → 判"奏效"
            → 回走位 → 又用同一误差向量朝东撞同一墙角 → 净位移≈0 → 再卡4拍 …
          ⇒ 每一轮绕障**都"成功"了**（真的动了 18px），可**一步都没离开墙角**。
            位置在 `base(948,565)` 与 `(1037,559)` 间摆动，最终耗尽 100 步上限。

        ⚠️ 为什么**不用**"到目标的距离必须缩短"当判据（我先想错的那个）：
           正当绕障的本质就是"先横向离开障碍再绕过去"，过程中到目标的**直线距离
           本来就会先增大**。加那条会**误杀正常绕障**。
        ⚠️ 判据改成「**同一地点反复卡死**」：位置落在上次绕障起点的
           `escape_revisit_px` 内 ⇒ `_revisit += 1`。它既能杀死本死循环
           （真机卡了约 20 次），又不误杀单次正常绕障（第 1 次完全不受影响）。
           达到 `escape_revisit_max` ⇒ 候选里加「**后退**」（用户：「后退多一点
           再对准朝向就绕障成功了」）；达到 `escape_revisit_abort` ⇒ 诚实 abort。
        """
        from .node_nav import escape_candidates
        # 本次卡死的位置（去视窗平移后的 base 坐标）
        cx, cy = (float(v) for v in (detail.get("player") or (0.0, 0.0)))
        off = detail.get("offset") or (0.0, 0.0)
        spot = (cx - float(off[0]), cy - float(off[1]))

        # ★ 2026-12-20（b45）：卡住时先看「玩家→门外点」连线**穿不穿树区** ——
        #   不穿就直接跳到门外点，别原地试 6 个绕障候选（那些候选是按"朝开口中心"
        #   评的，在树区边上全灭：15:56:20~15:56:26 实测 6/6 未奏效）。
        #   开关默认假 ⇒ 旧测试桩逐字节不变（D006）。
        if self._tree_skip(spot, self._resolve_path(), log_tag="（卡住时）"):
            self._escape = None
            self._escape_watch = None
            self.phase = "walk"
            return self._publish(ctx, "running",
                                 "卡住但门外点直线可达 → 跳段直奔门外点", **detail)

        # ★ `_revisit` 语义：**本次是同一地点第几次卡死**（从 1 起算）。
        #   换了地点 ⇒ 归 1（而不是 0）—— 因为"这次卡死"本身就算第 1 次。
        if (self._escape_spot is not None
                and math.hypot(spot[0] - self._escape_spot[0],
                               spot[1] - self._escape_spot[1])
                <= float(self.cfg.get("escape_revisit_px", 40.0))):
            self._revisit += 1
        else:
            self._revisit = 1
        self._escape_spot = spot

        # 有界升级：同点反复卡死到上限 ⇒ **诚实 abort**，绝不无限绕
        # （这正是本次死循环的病：20 轮全"成功"，没有一条兜底线拦住它）
        # ⚠️ `escape_revisit_abort_enabled=False` ⇒ **这条兜底整个失效**（回退开关）
        if (self.cfg.get("escape_revisit_abort_enabled", True)
                and self._revisit >= int(self.cfg.get("escape_revisit_abort", 5))):
            # ★ 2026-12-19 b41（D006：`escape_revisit_recalib_enabled=False` 回旧 abort）：
            #   真机 12-18 四连败：标定退化成 `只测到 D ⇒ W=left_of(D)` / `夹角 17°`
            #   之后角色在同一点连卡 5 次，旧逻辑直接 abort ⇒ 整局 0 收益重买 45000 墨迹。
            #   这里在放弃前给一次「关图转身 90° + 作废标定 + 重开图重标定」的翻盘机会，
            #   每节点一次（`begin` 复位），仍卡死才诚实 abort。
            if (self.cfg.get("escape_revisit_recalib_enabled", True)
                    and int(getattr(self, "_revisit_recalib_used", 0)) < 1):
                return self._revisit_recalib(ctx, act, detail)
            self._escape = None
            self._escape_watch = None
            return self.abort(
                ctx, act, "同一点 base(%.0f,%.0f) 连续 %d 次卡死，"
                          "绕障始终没离开该处；停止，不无限绕"
                % (spot[0], spot[1], self._revisit))

        backing = self._revisit >= int(self.cfg.get("escape_revisit_max", 2))
        # ★ A（2026-10-03，用户拍板方案 C+A）：**贴在开口边缘时先朝开口中心拉**。
        #   真因（`tools/diag_entry_stuck.py` 直量）：角色贴在内墙开口上沿的墙角，
        #   旧候选 [原方向, 侧切, 反侧切] 全都贴着墙蹭 —— 每个都"动了几 px"、
        #   却一步都没离开墙角。正解是先退到开口轴线（y≈508）再穿。
        #   ⚠️ `escape_pull_enabled=False` ⇒ `pull=None`，候选序列逐字节回旧行为（D006）。
        #   ⚠️ 只在**偏出开口中心够远**时才拉（`escape_pull_min_px`），
        #      免得把"只是慢了一拍"的正常卡顿也强行换向。
        pull = None
        if self.cfg.get("escape_pull_enabled", True):
            pull_y = float(self.cfg.get("escape_pull_y", 508.5))
            off_y = abs(spot[1] - pull_y)
            # ★ b45：只在**内墙开口那一条**（`escape_pull_zone_x`）拉向开口中心；
            #   树区在 x>1085，再按 y≈508 拉就是**把角色往圣诞树里拽**（15:56:20 实测）。
            if (off_y > float(self.cfg.get("escape_pull_min_px", 25.0))
                    and self._zone_ok(spot[0], "escape_pull_zone_enabled",
                                      "escape_pull_zone_x")):
                pull = (0.0, 1.0 if spot[1] < pull_y else -1.0)
                if self.log:
                    self.log("[首入节点] 贴开口边缘（base y=%.0f，偏离中心 %.0fpx）"
                             "→ 绕障候选**优先朝开口中心** y=%.0f 拉"
                             % (spot[1], off_y, pull_y))
        cands = escape_candidates(self.walker.vec_w, self.walker.vec_d,
                                  keys0, toward, backing=backing, pull=pull)
        # 「后退」那一拍要**退得比普通试探远**（用户：「后退**多一点**」）
        step = float(self.cfg.get("escape_back_step_sec", 1.2)) if backing \
            else float(self.cfg.get("escape_step_sec", 0.6))
        self._escape = dict(cands=cands, index=0, tried=0, step=step,
                            backing=backing, pull=pull,
                            max_try=int(self.cfg.get("escape_max_try", 6)))
        self._escape_watch = None            # 下一拍要复查的"试前位置"
        self.phase = "escape"
        if self.log:
            self.log("[首入节点] 卡住 %d 拍（位置不动）→ 进入**绕障**："
                     "同点第 %d 次%s，候选 %s（试步 %.2fs）"
                     % (self._stuck, self._revisit,
                        "，**升级为后退**" if backing else "",
                        ["+".join(c) for c in cands], step))
        self._stuck = 0
        return self._publish(ctx, "running", "卡住 → 绕障试步", **detail)

    def _escape_tick(self, ctx, act):
        """绕障一拍：试候选 → 下一拍复读**是否真的动了** → 决定继续/换向/交还。

        ⚠️ 判据是"**位置真的变了**"（`escape_moved_px`），不是"按了键"——
           这正是 D008 不盲点：绕障**必须复读验证**，不能按完就当绕过去了。
        ⚠️ 试满 `escape_max_try` 仍走不动 → **回到原设计**：abort 交还。
           绕障是**有界尝试**，不是无限乱走（那正是当年"原地打转 5 分钟"的病）。
        """
        if time.monotonic() < self._next_read:
            return dict(self.result)
        state = self._escape or {}
        cands = state.get("cands") or []
        if not cands:
            return self.abort(ctx, act, "绕障无候选方向")
        frame = getattr(ctx, "frame", None)
        data = self.map_reader.read(frame)
        if not data.get("found"):
            return self.abort(ctx, act, "绕障时地图 UI 丢失")
        player = _readable_player(data)
        if player is None:
            return self.abort(ctx, act, "绕障时读不到玩家标记")
        landmark = self._read_offset(frame, data)
        if not landmark.get("found"):
            return self.abort(ctx, act, "绕障时同帧定位失败：" +
                              str(landmark.get("reason", "")))
        if not landmark.get("pinned") and not landmark.get("solo"):
            self._pin = tuple(landmark["offset"])
        cx, cy = (float(v) for v in player["center"])
        dx, dy = landmark["offset"]
        position = (cx - dx, cy - dy)
        # ★ b42：绕障每拍都在真的挪位置 ⇒ 记成下次开图的基准。
        self._rel_commit(position)

        # ① 先复查**上一拍试探**有没有真的挪动
        watch = self._escape_watch
        if watch is not None:
            moved = math.hypot(position[0] - watch[0], position[1] - watch[1])
            # ★ 2026-12-20（b43；D006：`escape_pull_progress_enabled=False` ⇒ 逐字节旧行为）：
            #   贴开口边缘时，"奏效"必须是**朝开口中心推进**，不是"随便动了 8px"。
            #   真机 12-20（app-20261220）：候选沿墙滑动 20~40px 每次都判奏效 → 回到走位
            #   又撞同一处 → 同点连卡 5 次才 abort。改成按拉向量的投影量判定。
            ok = moved >= float(self.cfg.get("escape_moved_px", 8.0))
            prog, need = None, 0.0
            pull = state.get("pull")
            if pull is not None and bool(self.cfg.get("escape_pull_progress_enabled", False)):
                need = float(self.cfg.get("escape_pull_progress_px", 15.0) or 15.0)
                prog = ((position[0] - watch[0]) * float(pull[0])
                        + (position[1] - watch[1]) * float(pull[1]))
                ok = prog >= need
            if ok:
                if self.log:
                    self.log("[首入节点] 绕障奏效：%s %s → 回到走位"
                             % ("+".join(watch[2]),
                                ("朝开口中心推进 %.0fpx" % prog) if prog is not None
                                else ("移动 %.0fpx" % moved)))
                self._escape = None
                self._escape_watch = None
                self._moved = False          # 走位相位重新建立基线
                self._last_position = None
                self._last_pos_t = None
                self.phase = "walk"
                return self._publish(ctx, "running", "绕障成功，回到走位")
            state["index"] = int(state.get("index", 0)) + 1
            if self.log:
                self.log("[首入节点] 绕障候选 %s 未奏效（移动 %.0fpx%s）→ 换下一个"
                         % ("+".join(watch[2]), moved,
                            ("，朝开口中心只推进 %.0fpx < %.0fpx" % (prog, need))
                            if prog is not None else ""))

        if int(state.get("tried", 0)) >= int(state.get("max_try", 6)):
            self._escape = None
            self._escape_watch = None
            return self.abort(ctx, act, "绕障试满 %d 次仍走不动；停止，不无限乱走"
                              % state.get("max_try", 6))
        cands = state["cands"]
        keys = cands[int(state.get("index", 0)) % len(cands)]
        state["tried"] = int(state.get("tried", 0)) + 1
        # 试步时长：默认 `escape_step_sec`；「后退」那一轮用更长的 `step`
        #   （用户：「后退**多一点**」）—— 由 `_enter_escape` 存进 state。
        seconds = float(state.get("step") or self.cfg.get("escape_step_sec", 0.6))
        if not self.walker.pulse(ctx, act, keys, seconds, stop_check=self.stop_check):
            return self.abort(ctx, act, "绕障移动被权限或停止条件拦下")
        self._escape_watch = (position[0], position[1], list(keys))
        self._next_read = time.monotonic() + float(self.cfg.get("settle_sec", 0.25))
        return self._publish(ctx, "running", "绕障试步 %s" % "+".join(keys))

    def _door_tick(self, ctx, act, now):
        from tasks.states import READY
        from .interact import InteractPolicy, no_badge
        # 地图闸在每次 F 前复查：出现覆盖层时门提示读数不能当成真实 HUD。
        if self.map_reader.is_open(getattr(ctx, "frame", None)):
            return self.abort(ctx, act, "门交互前地图又打开了")
        door = self.doors.read(getattr(ctx, "frame", None))
        # ★★★ 2026-12-06（b18）：**门口视觉双检**（D006 可回退：gate_visual_enabled=False
        #   ⇒ 整段不执行，逐字节走旧「等 4s → 3 轮对点逼近」）。
        #   只在「无门提示 + 还没按过 F + 没见过进度环」时量：门已经弹提示就照旧按提示按。
        #   判近（棕色面积 ≥ near_ratio）→ 最多再等 gate_visual_wait_sec 就**直接按 F**，
        #   不再做「目标 base+16n、4px 到达半径」的来回奔跑（真机 40 秒白跑的根因）。
        if (bool(self.cfg.get("gate_visual_enabled", False))
                and not door.get("present")
                and not self._door_sent
                and not self._saw_active):
            # ⚠️ 时间基准：`_door_tick` 的 `now` 是 **time.time()（墙钟）**，而
            #   `_door_t0/_gate_visual_at` 是 **time.monotonic()**（见 L307 / begin）。
            #   两者绝不能相减（差 1.7e9 会"立刻判等满"）⇒ 视觉计时一律用 monotonic。
            now_m = time.monotonic()
            probe_iv = float(self.cfg.get("gate_visual_probe_sec", 0.5))
            if now_m - float(self._gate_visual_at) >= probe_iv:
                self._gate_visual_at = now_m
                m = gate_visual_from_cfg(getattr(ctx, "frame", None), self.cfg)
                m["at"] = now_m
                self._gate_visual_last = m
                if self.log:
                    if m.get("ok"):
                        self.log(
                            "[首入节点] 门口双检②视觉：棕色门面积 %.1f%%"
                            "（近≥%.0f%% / 远≤%.0f%%）→ %s"
                            % (float(m["ratio"]) * 100.0,
                               float(self.cfg.get("gate_visual_near_ratio", 0.45)) * 100.0,
                               float(self.cfg.get("gate_visual_far_ratio", 0.20)) * 100.0,
                               "近·贴门" if m.get("near")
                               else ("远" if m.get("far") else "中")))
                    else:
                        self.log("[首入节点] 门口双检②视觉：量面积失败（%s），回退等门提示"
                                 % m.get("reason"))
            m = self._gate_visual_last or {}
            if m.get("ok") and m.get("near"):
                waited = max(0.0, now_m - float(self._door_t0))
                wait_need = float(self.cfg.get("gate_visual_wait_sec", 1.2))
                if waited >= wait_need:
                    ratio = float(m.get("ratio", 0.0)) * 100.0
                    if not act(ctx, "按F(门口视觉贴门·棕色面积%.0f%%)" % ratio,
                               bool(READY.get("interact")), ctx.inp.key_tap, "f"):
                        return self.abort(ctx, act, "门口视觉按 F 被权限拦下")
                    self._door_sent = True
                    self._door_sent_t = float(now)
                    self._door_sent_gone = 0
                    self._missed_ring_probed = False
                    self._missed_ring_probe_tries = 0
                    self._gate_visual_fired = True
                    return self._publish(
                        ctx, "at_gate",
                        "视觉贴门（棕色面积 %.0f%% ≥ 近阈 %.0f%%）→ 已按 F；"
                        "等待门进度证据"
                        % (ratio,
                           float(self.cfg.get("gate_visual_near_ratio", 0.45)) * 100.0),
                        map_closed=True)
            # ★ 2026-12-06（b21）P0-C②：**门口侧视 → 单次转镜头面向大门**。
            #   11:53 局第 2 次重试标定 `W=(+5,-14)`（角 -70°，侧身面北看墙），
            #   关图量正前方棕色面积只有 0.5%；大门在**正东**（地图 +x）⇒ 先转镜头
            #   让门进视野，再重测面积（比"判远→原地小步"可靠）。
            #   每节点最多转 1 次（`_gate_visual_faced` 闸死，绝不循环）；
            #   转成功 ⇒ 作废旧轴向标定（后续小步自动回落面东 `KEY_AXIS`）。
            #   ⚠️ D006 回退：`gate_visual_face_east_enabled=False` ⇒ b18 旧行为。
            if (m.get("ok") and not m.get("near")
                    and bool(self.cfg.get("gate_visual_face_east_enabled", False))
                    and not self._gate_visual_faced
                    and self._turn_primitive_available(ctx)):
                deg = gate_face_east_deg(
                    self.walker.vec_w,
                    min_deg=float(self.cfg.get("gate_visual_face_east_min_deg", 35.0)))
                if abs(deg) > 1e-6:
                    # 先置闸再发动作：单次到达最多转 1 次，绝不循环（顺序不能反）。
                    self._gate_visual_faced = True
                    try:
                        sent = act(ctx, "首入节点：门口视觉侧视 → 转面向大门 %+.0f°" % deg,
                                   bool(READY.get("motion")), ctx.motion.turn_deg, deg)
                    except Exception as exc:                  # noqa: BLE001
                        sent = False
                        if self.log:
                            self.log("[首入节点] 门口视觉转镜头异常：%s: %s"
                                     % (type(exc).__name__, exc))
                    if sent:
                        # 转向后旧 vec_w 不再可信 ⇒ 作废（下拍重开图重标定/回落固定映射）。
                        self.walker.invalidate_vectors("gate_visual_face_east")
                        self._gate_visual_last = None
                        self._gate_visual_at = 0.0
                        self._door_t0 = time.monotonic()
                        return self._publish(
                            ctx, "at_gate",
                            "门口视觉侧视 → 已转镜头 %+.0f° 面向大门，重测棕色面积" % deg,
                            map_closed=True)
        if door.get("present") and door.get("kind") == "gate":
            self._door_gone = 0
            self._door_sent_gone = 0
            if door.get("active"):
                self._saw_active = True
                return self._publish(ctx, "at_gate", "门进度环正在运行；原地等待，不重复 F",
                                     map_closed=True)
            retry_max = int(self.cfg.get("door_retry_max", 0))
            retry_iv = float(self.cfg.get("door_retry_interval_sec", 1.5))
            want_first = not self._door_sent
            want_retry = (
                not want_first
                and not self._saw_active
                and retry_max > 0
                and self._door_retries < retry_max
                and (float(now) - float(self._door_sent_t)) >= retry_iv
            )
            if want_first or want_retry:
                policy = getattr(ctx, "interact_policy", None)
                if policy is None:
                    policy = ctx.interact_policy = InteractPolicy(log=self.log)
                if want_retry:
                    # 仅针对「进楼大门提示仍在且从未起过进度环」的漏按兜底：
                    # 绝不触及室内门（防关门）或已起环门。
                    policy._door_armed = True
                # ★ 2026-12-04 Step6 P0：单一真源同步——门策略的 indoor/evacuating
                #   每拍从 ctx 现状对齐，避免 EntryNode 与 Explore 各持过期副本。
                if hasattr(policy, "indoor"):
                    policy.indoor = bool(getattr(ctx, "entry_node_done", False))
                if hasattr(policy, "evacuating"):
                    policy.evacuating = bool(getattr(ctx, "evacuating", False))
                decision = policy.decide(door, no_badge(), now)
                if decision.get("act") and decision.get("target") == "door":
                    label = decision["label"] if want_first else (
                        "重试%s（第%d/%d次）" % (
                            decision["label"], self._door_retries + 1, retry_max))
                    if not act(ctx, label, bool(READY.get("interact")),
                               ctx.inp.key_tap, "f"):
                        return self.abort(ctx, act, "门交互被权限拦下")
                    self._door_sent = True
                    self._door_sent_t = float(now)
                    # ★ 2026-12-04：新一轮 F = 新一轮"漏采进度环"证据窗口 ⇒ 清零复位，
                    #   否则上一轮探图的 `_missed_ring_probed=True` 会挡住这一轮的兜底。
                    self._door_sent_gone = 0
                    self._missed_ring_probed = False
                    self._missed_ring_probe_tries = 0
                    if want_retry:
                        self._door_retries += 1
                        self._door_t0 = time.monotonic()
                        return self._publish(
                            ctx, "at_gate",
                            "门提示仍在且未起进度环 → 重试按 F（第%d/%d次）"
                            % (self._door_retries, retry_max),
                            map_closed=True)
                    return self._publish(ctx, "at_gate", "已按 F；等待门进度证据", map_closed=True)
        elif not door.get("present"):
            if self._saw_active:
                self._door_gone += 1
                if self._door_gone >= int(self.cfg.get("door_gone_need", 2)):
                    self.phase = "await_confirmation"
                    ctx.entry_node_interaction_complete = True
                    return self._publish(ctx, "interaction_complete",
                                         "观察到门进度环后提示连续消失；尚无独立进楼证据",
                                         map_closed=True)
            else:
                self._door_gone = 0
                policy = getattr(ctx, "interact_policy", None)
                if policy is not None:
                    policy.decide(door, no_badge(), now)  # 仅恢复门边沿，不碰箱子
                # ★ 2026-12-04 修 `133111.log`：**漏采短暂进度环兜底**。
                #   真机形状：进度环只闪 ~0.1~0.25s，主循环可能整拍跳过 `active=True`；
                #   此时"已按 F 且门提示连续消失"就是唯一可用的门交互证据线索。
                #   触发条件 = 已按过 F + 连续消失满 `door_gone_need` 拍 + 距最近按 F
                #   满 `door_missed_ring_probe_delay_sec` 秒（给进度环起转留时间）。
                #   ⚠️ 只读探图，且 `tries < 2` 有界；开关关掉 ⇒ 逐字节旧行为（D006）。
                if self._door_sent:
                    self._door_sent_gone += 1
                else:
                    self._door_sent_gone = 0
                if (self._door_sent
                        and bool(self.cfg.get("door_missed_ring_probe_enabled", True))
                        and not self._missed_ring_probed
                        and self._missed_ring_probe_tries < 2
                        and self._door_sent_gone >= int(self.cfg.get("door_gone_need", 2))
                        and (float(now) - float(self._door_sent_t))
                        >= float(self.cfg.get("door_missed_ring_probe_delay_sec", 1.0))):
                    probed = self._probe_indoor_after_f(ctx, act)
                    if probed is not None:
                        return probed
        if time.monotonic() - self._door_t0 >= float(self.cfg.get("door_wait_sec", 10)):
            # ★★★ 2026-09-30 真机后改：**不再干等就失败**，改成有界逼近。
            #   真机（第 3 局）：等满 10 秒、present 全程 False，可画面里**大门就在正前方**
            #   ⇒ 大概率只是"还不够近"（`gate_outside_base` 是纸面推演值）。
            #   ⚠️ 仍然**不许伪报**：逼近期间每一步都复查提示，只有真的读到 gate 提示才按 F。
            # ★ 2026-12-04：同款漏采兜底 —— 若"门提示消失"路径因 tick 间隔/抖动没凑满
            #   计数条件，等满 `door_wait_sec` 时再给最后一次只读探图机会（仍 < 2 有界）。
            if (self._door_sent and not self._saw_active and not door.get("present")
                    and bool(self.cfg.get("door_missed_ring_probe_enabled", True))
                    and not self._missed_ring_probed
                    and self._missed_ring_probe_tries < 2):
                probed = self._probe_indoor_after_f(ctx, act)
                if probed is not None:
                    return probed
            if bool(self.cfg.get("gate_visual_enabled", False)):
                # b18：视觉优先。判「远/中」只补**有界小步**（默认 3 次@b21），不 3 轮对点跑。
                m = self._gate_visual_last or {}
                # ★ 2026-12-06（b23 · D006 可回退）：**贴门反转报错修复**。
                #   旧版只看 `m.get("ok")`，于是读数「近（如 58% ≥ 45%）」时也落进
                #   下面的「棕色门面积不足近阈」abort —— 判近却按不近报原因，且不补按。
                #   近判据命中但门提示仍不弹：True = 有界补按一次 F 再等确认；仍失败
                #   则按「视觉已贴门…仍缺进楼证据」准确报因。False / 旧测试桩不传此键
                #   ⇒ 逐字节保持 b21 旧行为（近读数也报「不足近阈」）。
                if m.get("ok") and m.get("near"):
                    if bool(self.cfg.get("gate_visual_near_retry_enabled", False)):
                        ratio = float(m.get("ratio", 0.0)) * 100.0
                        near_ratio = float(
                            self.cfg.get("gate_visual_near_ratio", 0.45)) * 100.0
                        if self._gate_visual_near_retries < 1:
                            self._gate_visual_near_retries += 1
                            self._door_t0 = time.monotonic()
                            self._door_sent = True
                            self._door_sent_t = self._door_t0
                            self._missed_ring_probed = False
                            if not act(
                                    ctx,
                                    "按F(门口视觉贴门补按·棕色面积%.0f%%)" % ratio,
                                    bool(READY.get("interact")),
                                    ctx.inp.key_tap, "f"):
                                return self.abort(ctx, act, "门口视觉贴门补按 F 被权限拦下")
                            return self._publish(
                                ctx, "at_gate",
                                "视觉已贴门（棕色面积 %.1f%% ≥ 近阈 %.0f%%）→ "
                                "补按 F 一次，等待门进度证据"
                                % (ratio, near_ratio), map_closed=True)
                        if (bool(self.cfg.get("gate_visual_near_abort_on_stuck_approach_enabled", False))
                                and getattr(self, "_approach_stuck", False)):
                            return self.abort(
                                ctx, act,
                                "视觉已贴门（棕色面积 %.1f%% ≥ %.0f%%）但补按与逼近后"
                                "仍卡死且仍缺进楼证据；禁止伪报进楼" % (ratio, near_ratio))
                        if self._approach_tries < int(
                                self.cfg.get("door_approach_max", 3)):
                            return self._approach_step(ctx, act, door)
                        return self.abort(
                            ctx, act,
                            "视觉已贴门（棕色面积 %.1f%% ≥ %.0f%%）但补按与逼近后"
                            "仍缺进楼证据；禁止伪报进楼" % (ratio, near_ratio))
                vmax = int(self.cfg.get("gate_visual_retry_max", 1))
                if m.get("ok") and not m.get("near") and self._gate_visual_tries < vmax:
                    return self._visual_approach_step(ctx, act, door)
                # ★ 2026-12-06（b21）P0-C③：视觉小步次数耗尽仍判远 ⇒ **回落旧逼近链**，
                #   而不是一锤 abort。11:53 局 2 步就从 0.5% 走到 19.4%（距门 101→53px），
                #   方向是对的、只是步数不够 ⇒ 还有配额就继续逼近，别直接判死。
                #   ⚠️ D006 回退：`gate_visual_fallback_approach_enabled=False` ⇒
                #      逐字节保持 b18「一锤 abort」（既有
                #      `test_far_brown_does_not_press_even_if_wait_full` 不传此键即旧行为）。
                if (m.get("ok") and not m.get("near")
                        and self._gate_visual_tries >= vmax
                        and bool(self.cfg.get("gate_visual_fallback_approach_enabled", False))
                        and self._approach_tries < int(self.cfg.get("door_approach_max", 3))):
                    if self.log:
                        self.log("[首入节点] 门口视觉小步已达上限仍远 → 回落传统逼近链")
                    return self._approach_step(ctx, act, door)
                if m.get("ok"):
                    return self.abort(
                        ctx, act,
                        "门外到位但棕色门面积 %.1f%% 不足近阈 %.0f%%；小步 %d 次仍远；"
                        "禁止伪报进楼"
                        % (float(m.get("ratio", 0.0)) * 100.0,
                           float(self.cfg.get("gate_visual_near_ratio", 0.45)) * 100.0,
                           self._gate_visual_tries))
                # 量面积失败（无帧 / ROI 异常）⇒ 老实退回旧的「等提示→有界逼近」链
            need = int(self.cfg.get("door_approach_max", 3))
            if self._approach_tries < need:
                return self._approach_step(ctx, act, door)
            return self.abort(ctx, act, "门外到位但缺少完整门交互证据；"
                                        "已逼近 %d 次仍未见提示；禁止伪报进楼"
                              % self._approach_tries)
        if door.get("present") and door.get("kind") == "gate" and self._door_sent:
            return self._publish(
                ctx, "at_gate",
                "门提示仍在、已按 F 等候进度环（未起环将按间隔重试）",
                map_closed=True)
        return self._publish(ctx, "at_gate", "等候手形门提示；没有证据不按 F", map_closed=True)

    # ---------------- 漏采短暂进度环兜底（2026-12-04 修 `133111.log`）----------------
    def _probe_indoor_after_f(self, ctx, act):
        """已按 F 且门提示连续消失后，**只读**开图一次，探「室内出口按钮」。

        为什么需要（`logs/local_normal_route_20261204_133111.log` 13:32:57~13:33:20）：
          PC 端进楼大门进度环只闪 ~0.1~0.25s（`121553.log` 五局均只采到 1 拍）。
          13:32:59 重试按 F 后角色已瞬移进楼（`133309_fsm_013_EntryNode.jpg`
          站在绿0红毯上），但主循环恰好整拍漏采 `active=True` ⇒ `_saw_active`
          恒 False ⇒ 节点拒转 `await_confirmation`，还在室内连开 4 次图匹配室外锚
          失败（`右墙双门形 0.375 < 0.900`），最终 `entry_node_done=False`
          退回 Explore 盲扫且不开夜视仪/不启 GlobalRoute。

        判据（以下条件**全部**成立才置门交互完成）：
          ① 地图闸读到了（`map_data.found`）；
          ② 视图是「我的位置」（`view == "myloc"`）；
          ③ 读得到**本人**玩家标记（`player is not None`）；
          ④ 导航至出口按钮存在（`panel.found`）；
          ⑤ 室外地标锚**读不到**（`lm.found=False`，否则大概率还在室外）。
        ⚠️ `entered` 仍恒 False —— 本方法只补"门交互完成"证据；进楼仍交
           `EntryVerifier` 两帧独立确认（绝不伪报进楼）。
        ⚠️ **有界**：`_missed_ring_probe_tries < 2`。开图失败**不**置
           `_missed_ring_probed`，留给 `door_wait_sec` 兜底再试 1 次。
        ⚠️ 探图后**必须确认关图**：关不掉 ⇒ fail-closed abort，
           绝不拿被地图 UI 污染的读数判门。
        """
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return None
        self._missed_ring_probe_tries += 1
        if self.log:
            self.log("[首入节点] 已按 F 且门提示连续消失 %d 拍 → 开图只读探室内出口按钮"
                     "（第 %d/2 次）"
                     % (self._door_sent_gone, self._missed_ring_probe_tries))
        if not nav.open_map(ctx, act, log=self.log):
            return None                      # 开图失败不置 probed ⇒ 兜底可再试 1 次
        self._missed_ring_probed = True
        ctx.grab()
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return self.abort(ctx, act, "按F后探图期间采集隔离")
        frame = getattr(ctx, "frame", None)
        map_data, panel = {}, {"found": False, "score": 0.0}
        lm = {"found": False}
        error = None
        try:
            map_data = self.map_reader.read(frame) or {}
            panel = self.panel_reader.read(frame) or {"found": False, "score": 0.0}
            # ⚠️ 只读探针**不写** `self._pin`：本次开图只用于判断"是不是室内"，
            #   不是为走位建立平移量（也不许把跨开图的旧平移量带进来）。
            lm = self.landmarks.read(frame, map_data, pin=None) or {"found": False}
        except Exception as exc:                              # noqa: BLE001
            error = "%s: %s" % (type(exc).__name__, exc)
        # 无论读数是否异常，都先把图关掉并独立复读（不关图绝不判门）。
        closed = self._close(ctx, act)
        if not closed:
            return self.abort(ctx, act, "按F后探图未能确认关图，禁止继续判门")
        if error is not None:
            if self.log:
                self.log("[首入节点] 按F后漏采进度环探图读数异常：%s → 留 at_gate 继续"
                         % error)
            return None
        indoor = (bool(map_data.get("found"))
                  and map_data.get("view") == "myloc"
                  and map_data.get("player") is not None
                  and bool(panel.get("found"))
                  and not bool(lm.get("found")))
        if indoor:
            self.phase = "await_confirmation"
            ctx.entry_node_interaction_complete = True
            return self._publish(
                ctx, "interaction_complete",
                "已按 F 后门提示消失且探图检出室内出口按钮（漏采短暂进度环）；"
                "尚无独立进楼证据", map_closed=True)
        if self.log:
            self.log("[首入节点] 按F后漏采进度环探图未确认室内（map=%s view=%s "
                     "player=%s panel=%s 室外锚=%s）→ 留 at_gate 继续"
                     % (bool(map_data.get("found")), map_data.get("view"),
                        map_data.get("player") is not None,
                        bool(panel.get("found")), bool(lm.get("found"))))
        return None

    def _visual_approach_step(self, ctx, act, door):
        """b18：门口视觉判「远/中」→ **只补一小步**（默认 +16px / 0.22s），再量一次。

        与 `_approach_step` 的区别（真机 `journal_20261206_002557.log` 00:29:05~47）：
          · 不做 `base+16n` 多轮 + `arrive_px=4` 的对点奔跑 —— 0.5s 脉冲在门口实际走
            ~54px，**永远落不进 4px**（三轮末距 31.1/28.6/21.6px），白跑 40 秒；
          · 这里只朝门 +x 走一步：16px 目标、`arrive_px=8`、`max_steps=2`、
            `step_sec=0.22`，走完回 `_door_tick` **重新量棕色面积**，不连走。
        """
        self._gate_visual_tries += 1
        base = tuple(self.cfg.get("gate_outside_base") or ())
        if len(base) != 2:
            return self.abort(ctx, act, "门口视觉逼近需要 gate_outside_base 才能定方向")
        step = float(self.cfg.get("gate_visual_step_px", 16.0))
        target_base = (float(base[0]) + step, float(base[1]))
        if self.log:
            self.log("[首入节点] 门口视觉判远 → 第 %d/%d 次小步"
                     "（朝门 +%.0fpx，脉冲 %.2fs）"
                     % (self._gate_visual_tries,
                        int(self.cfg.get("gate_visual_retry_max", 1)), step,
                        float(self.cfg.get("gate_visual_step_sec", 0.22))))

        def resolve(frame, map_read):
            """base→屏坐标：`walk_to` 用 player（屏坐标）与 target 直接相减。"""
            lm = self._read_offset(frame, map_read)
            if not lm.get("found"):
                return None
            if not lm.get("pinned") and not lm.get("solo"):
                self._pin = tuple(lm["offset"])
            dx, dy = lm["offset"]
            _pl = _readable_player(map_read)
            if _pl is not None:
                # ★ b42：小步每拍都在挪位置 ⇒ 记成下次开图的基准。
                self._rel_commit((float(_pl["center"][0]) - float(dx),
                                  float(_pl["center"][1]) - float(dy)))
            return (target_base[0] + dx, target_base[1] + dy)

        walker = self.walker
        _orig_plan = walker.plan
        # 逼近段禁 s：倒退只会远离门，y 向小偏差交给 arrive/dead 吸收。
        walker.plan = lambda ex, ey, dead: (
            lambda ks: tuple(k for k in ks if k != "s"))(_orig_plan(ex, ey, dead))
        try:
            res = walker.walk_to(ctx, act, resolve, reader=self.map_reader,
                                 open_map=True, close_map=True,
                                 stop_check=self.stop_check,
                                 arrive_px=8.0,
                                 # ★ b21 P0-C③：步数配置化（默认兼容旧值 2，生产为 4）。
                                 max_steps=max(1, int(self.cfg.get("gate_visual_step_max_steps", 2))),
                                 step_sec=float(self.cfg.get("gate_visual_step_sec", 0.22)),
                                 max_diverge_steps=int(self.cfg.get("gate_approach_max_diverge_steps", 0)))
        finally:
            walker.plan = _orig_plan
        # ★ 2026-12-06（b21）P0-C①：`walk_to(close_map=True)` 自己关图、**不经过**
        #   `self._close()` ⇒ 本次开图期间的 `_pin` 必须在这里立即作废，否则会带着
        #   旧视窗平移量进入下一次开图（"跨开图沿用平移量 = 猜目标"）。
        self._pin = None
        # ★ b42：相对定位的本次开图平移量同理作废（下次开图按 `_rel_base` 重定标）。
        self._rel_offset = None
        if self.log:
            self.log("[首入节点] 门口视觉小步 %d 结果：ok=%s steps=%s 走到 %s ｜ %s"
                     % (self._gate_visual_tries, res.get("ok"), res.get("steps"),
                        res.get("dist"), str(res.get("reason"))[:80]))
        if not res.get("map_closed"):
            return self.abort(ctx, act, "视觉小步后地图未确认关闭，禁止读门提示")
        # 位置变了 ⇒ 若还没起过进度环，允许重新按一次 F（同 `_approach_step` 口径）。
        if not self._saw_active and int(self.cfg.get("door_retry_max", 0)) > 0:
            self._door_sent = False
            self._door_sent_t = 0.0
            self._door_sent_gone = 0
            self._missed_ring_probed = False
            self._missed_ring_probe_tries = 0
            pol = getattr(ctx, "interact_policy", None)
            if pol is not None:
                pol._door_armed = True
        # 位置变了 ⇒ 作废旧面积，下一拍重测
        self._gate_visual_last = None
        self._gate_visual_at = 0.0
        self._door_t0 = time.monotonic()
        return self._publish(ctx, "at_gate",
                             "视觉小步 %d 完成；下一拍重新量棕色门面积"
                             % self._gate_visual_tries, map_closed=True)

    def _approach_step(self, ctx, act, door):
        """有界逼近：开图 → 朝门方向走一小段 → 关图 → **下一拍复查提示**。

        为什么要开图再走：关着图只能盲走（`Explore` 的老病），而门外点已经由地标
        闭环定位好了；开图走一小段是**可验证**的（能读出走了多少 px）。
        ⚠️ 每步都**先关图再复查**：地图是不透明覆盖层，开着图读不到门提示。
        ⚠️ 只朝"门外点再往东 `door_approach_px`"的方向走 —— 门在东侧墙上，
           这个方向来自地图结构（`measure_wall_door.py`：右墙 x=1427~1443）。
        """
        from . import nav as _nav
        self._approach_tries += 1
        if self.log:
            self.log("[首入节点] 门外点等满未见门提示 → 第 %d/%d 次逼近（朝门走 %.0fpx）"
                     % (self._approach_tries,
                        self.cfg.get("door_approach_max", 3),
                        self.cfg.get("door_approach_px", 16.0)))
        base = tuple(self.cfg.get("gate_outside_base") or ())
        if len(base) != 2:
            return self.abort(ctx, act, "逼近需要 gate_outside_base 才能定方向")
        step = float(self.cfg.get("door_approach_px", 16.0))
        # 目标 = 门外点再往**东**（+x）推一步：门在东侧墙上
        #   （依据 `measure_wall_door.py`：右墙 x=1427~1443，门在西侧墙上开门）
        # ★★ 2026-10-02（用户真机观察"贴到门又后退前进反复"）：**目标单调向东**。
        #   旧行为 target = base + step×tries，而玩家上一轮可能**已走到更东**：
        #     例：round1 走到 base+24（过冲，arrive_px=4 兜不住 0.5s×~39px 的脉冲），
        #         round2 target=base+32 看似没回头，但 round1 的 **最后一步** 常常已
        #         冲到 base+35 ⇒ round2 的第一拍误差就是**负的** ⇒ 按 s 后退。
        #   修法：target 取 max(base+step×tries, 上轮实际最东到达位)；再配合
        #   `door_approach_sec` 缩短（脉冲位移 < 过冲余量），w/s 交替就没了。
        _prev_east = float(getattr(self, "_approach_east_max", 0.0))
        base_target = (max(float(base[0]) + step * self._approach_tries,
                           _prev_east + step), float(base[1]))

        def resolve(frame, map_read):
            """★ 必须把 **base 坐标**转成**屏坐标**：`walk_to` 拿 `player`（屏坐标）
            与 `target` 直接相减，量纲不一致就会走飞（视窗平移 ~103px 量级）。"""
            lm = self._read_offset(frame, map_read)
            if not lm.get("found"):
                return None
            if not lm.get("pinned") and not lm.get("solo"):
                self._pin = tuple(lm["offset"])
            dx, dy = lm["offset"]
            _pl = _readable_player(map_read)
            if _pl is not None:
                # ★ b42：逼近每拍都在挪位置 ⇒ 记成下次开图的基准。
                self._rel_commit((float(_pl["center"][0]) - float(dx),
                                  float(_pl["center"][1]) - float(dy)))
            return (base_target[0] + dx, base_target[1] + dy)

        walker = self.walker
        # ★★ 2026-10-02（用户第二反馈"还在进退反复"）：**逼近段禁用后退**。
        #   上一刀的"目标单调向东"没拦住，因为振荡不是目标回头，而是
        #   **门附近读图 y 抖动（±10px）× dead_px=9 太小** ⇒ plan 在 w/s 间横跳。
        #   逼近的语义就是"往东够到门"，**倒退没有任何意义**（退只会远离门）；
        #   y 向小偏差交给 arrive/dead 吸收。实现 = 给 walker 换一个"无 s"的 plan。
        _orig_plan = walker.plan
        walker.plan = lambda ex, ey, dead: (
            lambda ks: tuple(k for k in ks if k != "s"))(_orig_plan(ex, ey, dead))
        try:
            # ★★ 2026-09-30 真机（第 6 局）：三个参数**必须**显式传，否则逼近一步都走不了。
            #   · `arrive_px`：实例默认 40（NODE_NAV）比 16px 的目标还大 ⇒ 一设好就
            #     "已到达"，`steps=0`（第 6 局日志 22:12:51 正是这个形状）；
            #   · `max_steps`：16px 的小步不需要 24 拍；
            #   · `step_sec`：实例默认 1.2s 每拍走 ~39px ⇒ 对 16px 是**越冲**（会撞门框），
            #     用 `door_approach_sec`（此前**定义了却全项目没人用**，同"没接线"）。
            res = walker.walk_to(ctx, act, resolve, reader=self.map_reader,
                                 open_map=True, close_map=True,
                                 stop_check=self.stop_check,
                                 arrive_px=float(self.cfg.get("door_approach_arrive_px", 4.0)),
                                 max_steps=int(self.cfg.get("door_approach_max_steps", 6)),
                                 step_sec=float(self.cfg.get("door_approach_sec", 0.5)),
                                 max_diverge_steps=int(self.cfg.get("gate_approach_max_diverge_steps", 0)))
        finally:
            walker.plan = _orig_plan            # ★ 只在逼近段禁 s，恢复原 plan
        # ★ 2026-12-06（b21）P0-C①：`walk_to(close_map=True)` 关图不经过 `self._close()`
        #   ⇒ 本次开图期间的 `_pin` 必须立即作废，防旧平移量泄漏进下一次开图。
        #   ⚠️ 下面的"最东到达位"估计还要用这个值（先存局部再清，两者都要）。
        _pin_hist = self._pin
        if _pin_hist is None:
            # ★ b42：相对模式不写 `_pin`，但"本轮实际最东到达位"仍要靠**本次开图**的
            #   平移量换算 ⇒ 用 `_rel_offset` 顶上（关图后同样必须作废）。
            _pin_hist = getattr(self, "_rel_offset", None)
        self._pin = None
        self._rel_offset = None
        if self.log:
            self.log("[首入节点] 逼近 %d 结果：ok=%s steps=%s 走到 %s ｜ %s"
                     % (self._approach_tries, res.get("ok"), res.get("steps"),
                        res.get("dist"), str(res.get("reason"))[:80]))
        if not res.get("map_closed"):
            # 图没关掉 → 本拍绝不能继续（门提示读数会被地图 UI 污染）
            return self.abort(ctx, act, "逼近后地图未确认关闭，禁止读门提示")
        _reason = str(res.get("reason") or "")
        self._approach_stuck = (not res.get("ok")) and (
            "位置没变" in _reason or "偏离" in _reason or "发散" in _reason)
        # ★ 记下这轮**实际到达的最东位**（屏坐标 → base 坐标要减 offset；
        #   用 hist 里最后一点的玩家屏坐标近似 —— 差一个 offset 但单调性不变）
        _hist = res.get("hist") or []
        if _hist and _pin_hist is not None:
            _last_player_x = float(_hist[-1][0])
            _this_east = _last_player_x - float(_pin_hist[0])
            self._approach_east_max = max(float(getattr(self, "_approach_east_max", 0.0)),
                                          _this_east)
        # 下一拍复查提示（`_door_t0` 重置，给这一轮重新计时）
        # ★ 若尚未见过门进度环且启用重试开关，逼近移位后允许重新按 1 次 F
        if not self._saw_active and int(self.cfg.get("door_retry_max", 0)) > 0:
            self._door_sent = False
            self._door_sent_t = 0.0
            # ★ 2026-12-04：逼近 = 位置变了 ⇒ 旧的"门提示消失拍数"与探图窗口作废，
            #   与 `_door_sent` 同步复位，允许新一轮漏采兜底（仍受 tries < 2 限界）。
            self._door_sent_gone = 0
            self._missed_ring_probed = False
            self._missed_ring_probe_tries = 0
            pol = getattr(ctx, "interact_policy", None)
            if pol is not None:
                pol._door_armed = True
        self._door_t0 = time.monotonic()
        return self._publish(ctx, "at_gate",
                             "逼近 %d 次完成；下一拍复查门提示" % self._approach_tries,
                             map_closed=True)
