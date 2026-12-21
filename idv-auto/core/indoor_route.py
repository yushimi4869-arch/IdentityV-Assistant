# -*- coding: utf-8 -*-
"""室内**路线导航**：按用户手绘的路线图（153 点闭环）在室内走位。

═══ 需求源头（用户 2026-10-02 真机原话）═══
    「现在卡在大厅一直在这绕路，**完全没有一点路线规划**」
    ⇒ 「选1（新建），并且我之前给过你我亲手画的路线图，**照那个走**，
       要既能**识别地图**又能**识别建筑死胡同**」

═══ 为什么不能靠现有逻辑（真机实锤）═══
`logs/run_indoor.log` 01:20 段：`寻路扫描` **154 次** vs `寻路前进` **10 次**
—— 角色绝大部分时间在**原地转圈扫视**，几乎不前进（这是本项目反复出现的老病，
见 `config.EXPLORE` 的注释："是它自己转坏的"）。

═══ 本模块给什么 ═══
把三个**已有**资产拼起来（不重造轮子）：
  · **路线**：`logs/route_guide/v2_waypoints.json`（用户画的 153 点闭环，步长 30）
  · **可走面**：`core/indoormap.py`（`walkable` / `legal_target` / `free_rays`）
  · **闭环走位**：`core/node_nav.MapWalker`（开图 → 读玩家 → 纠偏；已真机跑通）

提供一个状态机友好的 `IndoorRoute`：
    adv = IndoorRoute(log=...)      # 模块级单例（同 NavBrain 先例）
    handled = adv.tick(ctx, now, act)   # 返回 True = 这一拍被它占用

═══ 设计要点（别改坏）═══
① **路点合法性**：路点若落在地图可走面之外（墙里/栅栏后/未探明黑区），
   用 `indoormap.legal_target()` **吸附到玩家连通域内**；吸附不到 ⇒ **跳过该点**
   （宁可少走一个点，也不给非法靶 —— 这正是"识别死胡同"）。
② **推进判据**：到点半径 `arrive_px`（默认 55，比 NODE_NAV 的 40 宽松 —— 153 点
   不需要每个都精确压中）；连续 `max_miss` 拍读不到玩家 ⇒ 退回盲扫（不死磕）。
③ **闭环**：走完 153 点回到起点 ⇒ 默认**重新绕一圈**（用户："先跑通绕整圈"）。
④ **可回退**：`config.INDOOR_ROUTE["enabled"]=False` ⇒ 本模块 `tick` 立刻返回 False，
   调用方落到原来的 `NavBrain`/盲扫，**行为一字不变**（D006）。
"""
from __future__ import annotations

import json
import math
import os
import time

import config

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_ROUTE_JSON = os.path.join(_ROOT, "logs", "route_guide", "v2_waypoints.json")

# ★★ 2026-10-20 晚班：motion 位移探针（ViewPinGate 层2 的 moving 证据源）。
#   「钉死 vs 游走」的完整语义 = **玩家在被移动而盘心不动** —— 没有移动证据的
#   静止是歧义态（真 fullview 玩家恰好站在钉位投影点），不许猜
#   （EndToEndSwitchTests 实锤：桩的恒定盘心曾被层2 误判 → 多点一次「全览」）。
class _MotionProbe(object):
    """motion 代理：透传 move（记录**非零位移指令**的时刻）与其余属性。

    包装是幂等的（`_route_probe` 类属性做标记）；ctx.motion 被同 ctx 内其他
    模块共享 ⇒ 除 move 外全部走 `__getattr__` 透传，行为不变。
    """

    _route_probe = True

    def __init__(self, inner):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "last_move_t", None)

    def move(self, forward=0, strafe=0, run=False):
        if forward or strafe:
            object.__setattr__(self, "last_move_t", time.monotonic())
        return self._inner.move(forward=forward, strafe=strafe, run=run)

    def __getattr__(self, name):
        # 仅在常规查找失败时触发（_inner/last_move_t/move 都直接命中）
        return getattr(object.__getattribute__(self, "_inner"), name)


def load_waypoints(path=None):
    """读用户画的路线（面板坐标，153 点闭环）。读不到返回 []（调用方自行降级）。"""
    p = path or _ROUTE_JSON
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        wps = [tuple(float(v) for v in pt) for pt in (d.get("waypoints") or [])]
        return wps
    except Exception:
        return []


def nearest_waypoint(wps, bx, by):
    """离 (bx,by) **最近的路点索引与距离**（纯函数，钉子测的就是它）。

    用途（2026-10-03，用户"先把路线优化到位"）：进楼落点与路点 1 不一定衔接，
    而 153 点是**闭环**（见文件头）⇒ 从最近的点接上、跳过已在身后的点。
    返回 `(idx, dist)`；`wps` 为空时返回 `(0, 0.0)`（调用方另有空表守卫）。
    """
    best_i, best_d = 0, None
    for i, (wx, wy) in enumerate(wps or ()):
        d = math.hypot(float(wx) - bx, float(wy) - by)
        if best_d is None or d < best_d:
            best_i, best_d = i, d
    return best_i, (best_d if best_d is not None else 0.0)


class IndoorRoute:
    """室内路线导航（模块级单例，跨状态/跨局复用 —— 同 `NavBrain` 先例）。"""

    def __init__(self, cfg=None, log=None, waypoints=None):
        c = dict(cfg or {})
        self.enabled = bool(c.get("enabled", True))
        self.arrive_px = float(c.get("arrive_px", 55.0))
        # ★ 前瞻点数（pure pursuit）：目标 = 前方第 lookahead 个路点。
        #   必须 > 每步脉冲位移/点距 ≈ 2.2，否则一步跨过目标 → 方向横跳。
        self.lookahead = int(c.get("lookahead", 4))
        self.max_miss = int(c.get("max_miss", 4))
        self.open_wait = float(c.get("open_wait", 0.8))
        self.loop = bool(c.get("loop", True))
        # ★★ 2026-10-02（真机实锤：`Loot` **0 次触发**，背包 0）：
        #   「**每 N 个路点关图一拍看一眼世界**」。
        #   为什么必须（机制）：地图是**不透明覆盖层**，开着图时
        #     `ctx.badge()`（世界锚定的 F 徽章模板）**检测不到** ⇒ `Explore` 里
        #     那条 `should_engage(...) → "Loot"` 的判据**永远不会成立** ⇒
        #     走完整圈也开不到一个箱（route2 实测：153 点走完、背包价值 **0**）。
        #   ⇒ 每走完 `peek_every` 个路点，**主动关图一拍**（`release`），把控制权交还
        #     `Explore` 正常逻辑（那里会 poll_pickup / 判徽章 / 判指引线）。
        #     代价：每 N 点多一次开关图（~1s），换来"路上能看见箱子"。
        #   `0` = 从不关图（旧行为，D006 可回退）。
        self.peek_every = int(c.get("peek_every", 6))
        self.log = log
        # ★★★★ 2026-10-02 C 班补（端到端桩测试抓到的**潜伏崩溃 bug**）：
        #   `tick` 里用 `self.calib_enabled / calib_min_px / calib_angle_tol`
        #   （见 `_calib_tick` 与 tick 的标定段），但 `__init__` **从未定义**它们
        #   ⇒ 只要 `enabled=True` 且真的进室内，第一拍必然 `AttributeError` 崩掉
        #      整个状态机。此前没炸纯属侥幸：route8 从没进过室内逐拍、
        #      回归桩没有 `motion` 全部早退 —— **两层覆盖都没碰到这行**。
        #   教训：**新增配置键时，`__init__` 的读取与 tick 的使用必须同一次提交成对出现**。
        self.calib_enabled = bool(c.get("calib", True))
        self.calib_min_px = float(c.get("calib_min_px", 6.0))
        # ★★★★★ 2026-10-04（本班**死结真因**）：**标定探针按住时长** ★★★★★
        #   `_calib_tick` 的三拍原本只 `motion.move()` 后**立刻 return** ⇒ 按住时长
        #   = 一个主循环 tick（`LOOP_TICK=0.04` + 一帧 ≈ 0.05~0.1s）⇒ 位移 0~2px
        #   ⇒ 永远过不了 `calib_min_vec_px=15` ⇒ **室内标定 141 次 0 成功**。
        #   而室外 `EntryNode` 用 `walker.pulse(..., calib_probe_sec=0.6)` **阻塞按住
        #   0.6s** ⇒ 位移中位 37px、98% 达标。**同一个标定，差在探针时长。**
        #   ⚠️ 这是「配置加了但没读」的**第 4 例**：`ENTRY_NODE` 段早有本键，
        #      但 `INDOOR_ROUTE` 段没有、`__init__` 也没读 ⇒ 静默失效、日志里
        #      还被误诊成"玩家标记未跟手（视图/重绘滞后）"。
        #   ⇒ 加配置**必须**同一次提交里：config 定义 + 这里读取 + `_calib_tick` 使用
        #      + **接线钉子**（断言 `IndoorRoute` 真的读到了它）。
        self.calib_probe_sec = float(c.get("calib_probe_sec", 0.60))
        # ★★ 2026-10-03 凌晨（Q 班·执行层真因）：室内标定的**向量幅值下限**。
        #   为什么要它：室内标定曾跑在 myloc（相机跟随）视图里，玩家标记钉死
        #   ⇒ 量到的"位移"是重绘抖动（实测 W 幅值 10），而健康值 ≈38~40
        #   （EntryNode 室外标定两局一致）⇒ 垃圾向量进 planner ⇒ 角色朝反方向走
        #   （真机 `_p1b` 点 17：目标左上、角色 +x 走 53px，余距 255→291）。
        #   取 15：健康值 (~38) 的 40%，抖动值 (10) 的 1.5 倍 —— 两侧都留余量。
        #   ⚠️ 它比 `calib_min_px`（6）严格：`resolve_vectors` 的 min_px 只挡
        #      "两边都太短"，挡不住"一边是抖动一边是真位移"的混合污染。
        self.calib_min_vec_px = float(c.get("calib_min_vec_px", 15.0))
        # ★ 2026-10-03（依 `_p14`）：**单边可接受下限** —— 与 `calib_min_vec_px` 分工：
        #   `calib_min_vec_px`(15) = **健康向量**参考值（日志/诊断）；
        #   `calib_min_accept_px`(8) = **最低可接受**，低于它（两键都）才算污染。
        #   取 8 的依据（`_p14` 实测）：抖动 ≈0~1px（W=1px 那次）、真位移 ≥11px
        #   （按 d 脱困后 W=11px）⇒ 8 在中间，两侧余量都足。
        self.calib_min_accept_px = float(c.get("calib_min_accept_px", 15.0))
        self.calib_angle_tol = float(c.get("calib_angle_tol_deg", 25.0))
        # ★★★ 2026-10-03（用户拍板）：**绝不沿用室外向量** —— 修「向量不跨场景」★★★
        #   真因（`logs/_p9.stdout.log` 17:31:4x，ground truth 直量）：进楼后室内标定
        #   失败（两次 W=0px D=3px）⇒ 旧行为**沿用 EntryNode 的室外向量** ⇒
        #   `vec_d=(-10,+36)` 说按 d 走**下偏左**，玩家实测位移却是 **(+22,+16) 右下**
        #   ⇒ 走反 ⇒ 点 1~14 全部"卡住→跳过"。
        #   ⚠️ `core/node_nav.py:170` 早就记着：「**W 的方向 = 相机前方，不是地图固定轴**」
        #      —— 进楼后相机朝向已变，室外向量**结构性**不适用，不是偶发误差。
        #   修法（用户拍板"按你的建议来"）：
        #     ① **给足重试 + 等待**（主要收益）：重试 `calib_retry_max` 次，每次间隔
        #        `calib_retry_wait_sec`，给地图重绘/玩家标记跟手留时间
        #        （_p9 就是 4 秒内连试 2 次都撞在重绘滞后上）；
        #     ② **用尽后不沿用**（兜底）：`calib_reuse_entry_vector=False` ⇒ 不把
        #        室外向量喂给 planner，改判"方向不明"并**停住不乱走**。
        #   ⚠️ **可回退**（D006）：`calib_reuse_entry_vector=True` ⇒ 逐字节旧行为
        #      （失败就沿用 EntryNode 向量）。
        self.calib_retry_max = int(c.get("calib_retry_max", 3))
        self.calib_retry_wait_sec = float(c.get("calib_retry_wait_sec", 1.5))
        self.calib_reuse_entry_vector = bool(c.get("calib_reuse_entry_vector", False))
        # ★★★ 2026-10-03（用户"做脱困试步"）：**标定前先脱困** ★★★
        #   真因（`logs/_p11.stdout.log` 19:20:1x）：进楼后三次标定 **W=0px**、D=2~9px
        #   ⇒ 按键是生效的（D 有位移），但 **W 方向前方被挡**（现场帧
        #   `_p11_frames/frame_00052.png`：角色在走廊、**前方一片黑暗**）。
        #   ⇒ 死结：**标定需要位移 → 位移需要脱困 → 脱困需要方向 → 方向需要标定**。
        #   修法：重试**不是干等**，先按 S/A/D 挪开（脱困试步）再标 ——
        #   标定一旦成功就证明脱困了；全试过仍不行才走"停住不乱走"的兜底。
        #   ⚠️ **可回退**（D006）：`calib_unstick_enabled=False` ⇒ 回到"干等 1.5s"旧行为。
        self.calib_unstick_enabled = bool(c.get("calib_unstick_enabled", True))
        self.calib_unstick_keys = tuple(c.get("calib_unstick_keys", ("d", "a", "s")))
        #   保持时长：脱困要**真的挪开**，只发一拍常常不够（`_p12` 实测 W 从 0 只涨到 11px）。
        self.calib_unstick_hold_sec = float(c.get("calib_unstick_hold_sec", 0.35))
        # ★★★★★ 2026-10-04 晚班·续：**按自由行程定走位时长**（脱困只走 15% 的修法）★★★★★
        #   `free_rays` 量到自由行程 140px，但固定 0.35s 只走 21.6px（15%）⇒ 挪不出死角
        #   ⇒ 点 84~92「坐标冻结」（`走位=动` 但坐标不动 = 局部撞墙）。
        #   ⇒ `find_open_direction` 现在**带回 `dist`**，走位时长 = `dist/速度`（封顶）。
        #   ⚠️ **可回退**（D006）：`calib_unstick_dist_sec=False` ⇒ 固定 0.35s 旧行为。
        #   ⚠️ 加配置**必须**同一次提交：config 定义 + 这里读取 + `_calib_unstick_pulse` 使用
        #      + **接线钉子**（防「配置加了但没读」第 5 例，本坑已踩 4 次）。
        self.calib_unstick_dist_sec = bool(c.get("calib_unstick_dist_sec", True))
        self.calib_unstick_speed_px_s = float(c.get("calib_unstick_speed_px_s", 60.0))
        self.calib_unstick_hold_cap_sec = float(c.get("calib_unstick_hold_cap_sec", 2.0))
        # ★ 2026-10-03（依 `_p15` frame_00018）：脱困**要含转身** —— 角色正面贴墙时
        #   只平移脱不开，先转身面向开阔。交替左右转。0 ⇒ 不转身（旧行为）。
        self.calib_unstick_turn_deg = float(c.get("calib_unstick_turn_deg", 180.0))
        # ★★★ 2026-10-03（用户拍板）：**主脱困 = 边走边跳（w + space）** ★★★
        #   用户原话：「你可以加跳跃，边走边跳（w+space）这样脱困概率大很多」。
        #   跳跃能越过低矮障碍/台阶/门槛 —— 贴墙时平移被挡死，跳一下往往就过去。
        #   ⚠️ **可回退**：`calib_unstick_jump=False` ⇒ 退回"平移脱困"（D006）。
        self.calib_unstick_jump = bool(c.get("calib_unstick_jump", True))
        self.calib_unstick_jump_key = str(c.get("calib_unstick_jump_key", "space"))
        # ★ 2026-10-04（用户拍板）：脱困**先用地图定位找开阔方向**，失败再盲试。
        #   ⚠️ 我一开始只改了 config、**忘了在这里读** => getattr 默认 False => 一直盲试。
        self.calib_unstick_maplocate = bool(c.get("calib_unstick_maplocate", True))
        # ★ 脱困后缓冲：让地图重绘/玩家标记跟上再标定（真机 _q5「连续读不到玩家」）。
        self.calib_unstick_settle_sec = float(c.get("calib_unstick_settle_sec", 1.0))
        # ★★★ 2026-10-03（用户："先把路线优化到位"）：**从最近路点接上** ★★★
        #   真因（`logs/_p9.stdout.log` 的 `余 155px` 反推 + `v2_waypoints.json` 对照）：
        #     进楼落点 base≈(1120,664)，而**路点 1=(1071,811) 在落点下方 147px**；
        #     落点 y=664 其实对应**路点 10=(951,661)** 的高度。固定从路点 1 起步
        #     ⇒ 被要求"回头往下走"，方向矛盾 ⇒ 在第一个区域来回跳点
        #     （用户观察：「开局还是在室内第一个区域窜来窜去」）。
        #   修法：首次拿到玩家位置时，从**离落点最近的路点**接上（`begin` 本就支持指定
        #     起点），跳过已在身后的点。153 点是闭环，从哪进都通。
        #   ⚠️ **可回退**（D006）：`auto_start_nearest=False` ⇒ 逐字节旧行为（固定从路点 1）。
        self.auto_start_nearest = bool(c.get("auto_start_nearest", True))
        # ★★★★ 2026-10-16 深夜：**`start_at` 起步点覆盖**（1-based 点号；0=关闭）。
        #   绿4 可达性实验用：8 局实锤每局只推进到 114~119，绿4（≈点 140+）
        #   单局不可达 ⇒ 强制从绿4 前的区段起步。优先于 auto_start_nearest。
        self.start_at = int(c.get("start_at", 0) or 0)
        #   同病同修：`_calib_done / _calib_state` 原先**只在 `reset()` 里有**，
        #   `__init__` 没有 ⇒ 未经 `Prepare.enter()` 的首次 tick 同样崩。
        #   `__init__` 与 `reset()` 的初始化集合必须**对称**（本班新钉子盯着）。
        self._calib_state = None
        self._calib_done = False
        self._calib_next_t = 0.0      # ★ 重试前的等待截止时刻（给地图重绘留时间）
        self._calib_blocked = False   # ★ 标定彻底失败且不许沿用 ⇒ 方向不明、停住不乱走
        self._start_resolved = False  # ★ 起点是否已按"最近路点"解析过（只做一次）
        self.wps = list(waypoints) if waypoints is not None else load_waypoints()
        self.idx = 0
        self.miss = 0
        self._last_log = 0.0
        self._last_wp_log = -1
        self.done_rounds = 0
        self._map_open = False      # ★ 跨拍持有"地图开着"的状态（见 tick 注释）
        self._no_move = 0           # 连续"按了键但位置没动"的拍数（卡死判据）
        self._pos_hist = []         # 最近几拍的玩家地图坐标（卡死判据用）
        # ★★★★ 2026-10-02（真因 C）：**「同一坐标已持续多久」的起算时刻**（`None` = 没冻结）。
        #   为什么需要它：见 `tick` 里卡死判据段的长注释 —— 旧代码用"是否与上一拍相同"
        #   判断"地图还没重绘"，可**地图完全冻结**时它恒为真 ⇒ 零位移与 dwell **双双冻结**
        #   ⇒ 卡死判据彻底失效（真机 481 拍死循环）。正解 = 按**时间**区分：
        #   持续 < `redraw_sec` = 重绘滞后（不计）；≥ `redraw_sec` = 真的没动（照常计）。
        self._frozen_t0 = None
        # 「同一坐标持续超过多久」才算**真的没动**（而不是 tick 快于地图重绘）。
        #   route6 的证据是"同一秒内 4 拍同坐标"（≈0.4s，正常移动中的重绘滞后）
        #   ⇒ 取 0.8s 留 2 倍余量。
        self.redraw_sec = float(c.get("redraw_sec", 0.8))
        self._diag_wp = -1          # 诊断日志去重（每个路点每拍最多一条）
        self.max_stuck = int(c.get("max_stuck", 5))
        # ★ 单点停留上限（秒）：超时即跳过 —— 防"贴墙滑动让零位移计数清零"
        self.wp_timeout = float(c.get("wp_timeout", 12.0))
        self._wp_t0 = None
        # ★★★★ 2026-10-21 凌晨（Bug D，_s38 实锤·余距 191→382px 翻倍才发现）：
        #   **余距发散检测**——位移一直在发生 ⇒ 零位移/冻结判据全盲，系统对
        #   "越走越远"无感。dwell ≥ walk_regress_dwell 且余距比进点基准涨超
        #   walk_regress_dist ⇒ 判走位系统性反向 ⇒ 清向量强制三拍重标定 + 并入
        #   卡住管线。进点基准 `_wp_dist0` 在 `_wp_t0` 起算处记录。
        #   ⚠️ **可回退**（D006）：`walk_regress_dist=0` ⇒ 关闭检测（旧行为）。
        self.walk_regress_dist = float(c.get("walk_regress_dist", 120.0))
        self.walk_regress_dwell = float(c.get("walk_regress_dwell", 6.0))
        self._wp_dist0 = None
        # ★★★★★ 2026-10-22 夜班：**夹角反向观察**（只记日志、不触发动作）。
        #   依据 `HANDOFF ⑰`（544 段实测：夹角≥120°+moved≥25px 精度 97%）与
        #   `⑱`（干净样本组=0 ⇒ 结论含污染、不足以直接上线）。
        #   ⇒ 本班只记账，用真机数据决定是否上线。语义见 tick 里同名注释块。
        #   ⚠️ **可回退**（D006）：`angle_observe=False` ⇒ 连算都不算。
        self.angle_observe = bool(c.get("angle_observe", True))
        self.angle_observe_deg = float(c.get("angle_observe_deg", 120.0))
        self.angle_observe_min_px = float(c.get("angle_observe_min_px", 25.0))
        self.angle_observe_min_dwell = float(
            c.get("angle_observe_min_dwell", 6.0))
        self._angle_said = -1        # 同点去重游标
        self._angle_observe_n = 0    # 累计触发次数（诊断/回归用）
        # ★★★★ 2026-10-21（方案 B，用户拍板）：**不可达路点拉黑**（语义照抄
        #   `core/nav.py` 的 block/is_blocked；P2 判定文档：栏杆/楼层高差地图
        #   不可见，只能拉黑兜底）。卡住跳点时拉黑吸附目标；进点时同片 ±px
        #   直接跳过（不进绕障/门F/试步管线）。**跨局保留**（地图固有障碍，
        #   上限自动淘汰）；reset() 刻意不清（同 Nav 的 new_round/reset 之分）。
        #   ⚠️ **可回退**（D006）：`wp_block_sec=0` ⇒ 关闭（旧行为）。
        self.wp_block_sec = float(c.get("wp_block_sec", 90.0))
        self.wp_block_px = float(c.get("wp_block_px", 40.0))
        self.wp_block_max = int(c.get("wp_block_max", 8))
        self._wp_blocked = []
        # ★★★★★ 2026-10-22 夜班（_s46/_s48 两局实锤·**拉黑链式传播**）：
        #   `wp_block_px=40` 而 153 点**相邻间距中位 21.2px / 最大 30.0px**
        #   （`v2_waypoints.json` 实测：152 段间距 **100% ≤ 40px**）⇒ 拉黑一个点
        #   = 它的**所有邻居全落在同一黑名单圆内** ⇒ 一进点立刻 `_blk` 命中
        #   ⇒ 绕障/试步/门F 全短路 → 立即跳点 → 又拉黑邻居 ⇒ **整片路线被吃掉**。
        #   实测（_s48）：20 次「卡住」里 **14 次 `dwell=0s 零位移=0 拍`**，
        #   且这 14 次的点号与「拉黑区命中」**14/14 完全一致、零例外**
        #   （_s46：8/8 一致）⇒ 这些点从没走过一步，却被判"卡住"。
        #   更糟的是「连续跳过」兜底只冷却 8s，**带着黑名单继续跳**，
        #   于是 5 分 20 秒连跳 20 点直到「迷失」。
        #   ⇒ 修法：`max_skip_streak` 触发时**一并清空黑名单**——它的语义本来就是
        #     "连续跳这么多 = 怀疑判据系统性坏了"，那就不能继续信这份黑名单。
        #     （与 P0-2 的教训同源：**新增分支要与既有分支对称**。）
        #   ⚠️ **可回退**（D006）：`wp_block_chain_reset=False` ⇒ 旧行为（不清）。
        self.wp_block_chain_reset = bool(c.get("wp_block_chain_reset", True))
        # ★ 2026-10-22 夜班：拉黑是否**单独构成卡住判据**（旧行为，已证伪）。
        #   False（默认）= 拉黑只短路绕障/试步，不判卡；True = 旧行为（D006）。
        self.wp_block_triggers_stuck = bool(c.get("wp_block_triggers_stuck", False))
        # ★★★★ 2026-10-16（_s4/_s5 实锤）：**跨事件累计停留上限**（wp_dwell_max）。
        #   `wp_timeout` 的 dwell 会被 Loot/试步/绕障/开图事件重置（真机 dwell 在
        #   5~9s 循环、点 128 磨 8 分钟无出口）⇒ 按 idx **跨事件累计**，超限强跳。
        #   `0` = 关闭（旧行为，D006）。语义见 config 同名段。
        self.wp_dwell_max = float(c.get("wp_dwell_max", 60.0))
        self._dwell_acc = 0.0       # 当前路点的跨事件累计停留秒
        self._dwell_idx = -1        # 累计属于哪个路点（idx 变了就归零）
        self._dwell_last_t = None   # 上次累计的时刻（算 dt 用）
        # ★★★★ 2026-10-19（_s19 实锤·「迷失」根因）：**卡门 → 关图按 F 开门**。
        #   语义见 config 同名段。`_door_tried`：已按过 F 的 wp idx（同点只试一次）。
        self.door_f_on = bool(c.get("door_f_on", True))
        self.door_f_wait = float(c.get("door_f_wait", 1.2))
        self._door_tried = set()
        # ★★★★ 2026-10-19 深夜（_s20 实锤）：读不到玩家时的「点全览强切」一次性机会。
        self._miss_view_fix = False
        # ★★★★ 2026-10-20 凌晨（_s21 实锤）：裸 tap 被无鼠标模式吞 ⇒ 强切升级用 ~ 呼鼠标。
        self._miss_tilde = False
        # ★★★★ 2026-10-19 深夜（③主动开门·用户拍板）：全览图读「黄色竖线」门状态。
        #   本拍只做**扫描+日志**（不改走位），真机验证检测可靠后再接「接近关门先开」。
        #   语义见 config 同名段与 core/door_state.py docstring。
        self.door_scan_on = bool(c.get("door_scan_on", True))
        self.door_scan_every = float(c.get("door_scan_every", 3.0))
        self._door_last_scan = 0.0
        # ★★★★ 2026-10-20 下午（_s31 实锤·策略反转）：切视图**默认先 ~ 呼鼠标**。
        #   无鼠标模式 tap 恒吞（4 处实锤）⇒ 视图回不到全览档 ⇒ 一切地图判据失效。
        #   ⚠️ **可回退**（D006）：`view_switch_tilde=False` ⇒ 恢复裸 tap 旧行为。
        self.view_switch_tilde = bool(c.get("view_switch_tilde", True))
        # ★★★★ 2026-10-20 凌晨（③第二步·真机数据支撑）：**接近关门 → 主动 F**。
        #   _s22/_s23 实锤：133~151 是门阵（两局共 14 次卡门 F），每门耗 15~25s
        #   （卡住判据 5 拍 + 关图重开图），两局都 720s 超时迷失在终点前 2 点。
        #   _s23 🚪 日志实锤门标记在地图上远距可见（900px 外检出关门）。
        #   ⇒ 扫描读到关门（Δ 相对玩家，**平移不变量**）且玩家进入 `door_open_px`
        #     带内 ⇒ 直接走「release 关图 + F」，不等卡死判据。
        #   ⚠️ 误触发无害：门推开永久开（用户实锤），早开晚开都行；
        #      已开门（斜）被 `open` 滤掉不会触发。
        #   ⚠️ 防抖：`door_open_cooldown` 秒冷却 + 每局 `door_open_max_count` 次上限；
        #      F 没开成 ⇒ 门仍关 ⇒ 冷却后可再试；仍失败有卡住分支兜底。
        self.door_open_on = bool(c.get("door_open_on", True))
        self.door_open_px = float(c.get("door_open_px", 60.0))
        self.door_open_cooldown = float(c.get("door_open_cooldown", 6.0))
        self.door_open_max_count = int(c.get("door_open_max_count", 20))
        self._doors_live = []        # 最近一次扫描的门 [(Δx,Δy,open)]，Δ=门-玩家
        self._door_open_until = 0.0  # 冷却到期时刻
        self._door_open_count = 0    # 本局主动开门次数
        self._door_log_sig = None    # 上次日志的门集合签名（日志节流用）
        self._door_scale = 1.0       # 当前缩放档比例尺（玩家面积/基准，见 _scan_doors）
        # ★★★★ 2026-10-20 傍晚（T3 用户知识·_s32「4 按全废」破案）：**气泡门控 + 朝向走位**。
        #   用户明确：F 开门要「面朝门的方向，能交互时会出现开门提示气泡」。
        #   _s32 吻合：4 次裸 F dist 49~53px（≈有效案例 48px）0 开——玩家朝北走、
        #   门在正东，按 F 时**背对门** ⇒ 无气泡 ⇒ F 无效。
        #   ⇒ 关图后先读 `DoorPromptReader`（固定屏位三模板）：气泡在且可按才按 F；
        #     无气泡就朝门 Δ 方向走一小步（把角色转向门）再读，有界重试；
        #     `indoor_opened` 字形绝不按（会关门）；到上限仍无气泡 ⇒ 放弃本轮。
        #   ⚠️ **可回退**（D006）：`door_bubble_gate=False` ⇒ 恢复裸按 F 旧行为。
        self.door_bubble_gate = bool(c.get("door_bubble_gate", True))
        self.door_bubble_settle_sec = float(c.get("door_bubble_settle_sec", 0.6))
        self.door_bubble_tries = int(c.get("door_bubble_tries", 6))
        self.door_face_step_sec = float(c.get("door_face_step_sec", 0.35))
        # ★★★★ 2026-10-20 深夜（门卡点取证·frame_00110/118 离线重放实锤）：
        #   卡住/主动开门共用的 `_face_door_and_press` 六步循环，读取前提是
        #   `hud_present(frame) is True`（Tab 白字亮度 ≥120）——而室内路线**跨拍
        #   保持地图开着**，关图动画+地图层残留期间 hud_ref 掉到 27~34
        #   （局内 185+）⇒ **六步全部跳过读数** ⇒ giveup，一次气泡都没读过。
        #   s36 两次 giveup（点 49/52）都是这个形态。
        #   ⇒ ① hud 未就绪的步**不盲走**（画面未知时朝门走步是盲走），改为等
        #      `door_bubble_hud_wait_sec` 重抓；② 每步记取证日志（hud/ref/气泡）。
        #   ⚠️ **可回退**（D006）：`door_bubble_hud_wait_sec=0` ⇒ 旧行为
        #      （hud=False 的步照走步、无取证日志）。
        self.door_bubble_hud_wait_sec = float(
            c.get("door_bubble_hud_wait_sec", 0.35))
        # ★ 等待步独立上限（_s37 点 43：六步里 5 步耗在关图动画上，只剩 1 次真读
        #   ⇒ 等待不消耗 tries，但要有界防异常画面死等）。0.35s×10=3.5s。
        #   ⚠️ **可回退**（D006）：`door_bubble_wait_tries=0` ⇒ 等待即放弃（近似旧行为）。
        self.door_bubble_wait_tries = int(c.get("door_bubble_wait_tries", 10))
        # ★★★★ 2026-10-21 凌晨（Bug D 根因闭环）：标定 view 闸的钉位复核——
        #   p0 读图若 view 报 fullview 但盘心钉死 myloc 特征位 ⇒ 假阳，先切全览。
        #   堵住"重标轮在 myloc 软跟随坐标系探针 ⇒ 镜像垃圾向量"的洞（_s38/s39/s41）。
        #   ⚠️ **可回退**（D006）：`calib_pin_check=False` ⇒ 信裸 view()（旧行为）。
        self.calib_pin_check = bool(c.get("calib_pin_check", True))
        # ★★★★ 2026-10-21（方案③，用户拍板）：标定后闭环验证开关（语义见
        #   `_calib_tick` 裁决段与 `_calib_verify_tick`）。
        #   ⚠️ **可回退**（D006）：`calib_verify=False` ⇒ 直接收向量（旧行为）。
        self.calib_verify = bool(c.get("calib_verify", True))
        # ★★★★★ 2026-10-22 夜班（真机 4 局 4/4·标定被"没开成图"误判失败）：
        #   见 `_calib_tick` 里同名注释块。True = 读图 `found=False` 时不计 miss。
        #   ⚠️ **可回退**（D006）：False ⇒ 旧行为（把"没开成图"算成"读不到玩家"）。
        self.calib_miss_skip_map_closed = bool(
            c.get("calib_miss_skip_map_closed", True))
        self._calib_miss_skip_said = False
        self._door_prompt = None     # DoorPromptReader 惰性单例（读模板一次，跨拍复用）
        self._statue_recheck_pending = False   # 门 F 后待做的稳定帧雕像识别
        # ★★★★ 2026-10-20 晚班（_s33 双 bug·视图假阳复核）：view() 面积带在
        #   "myloc 继承全览缩小倍率"时假阳报 fullview ⇒ myloc 读数喂全览路点
        #   （读数钉 (1086,539/540)、门扫描 Δ 全错）。用「钉死 vs 游走」跨帧
        #   语义复核（hud.ViewPinGate）：钉位/静止窗命中 ⇒ 当拍 view 修正为
        #   myloc —— 既有切全览路径与门扫描 gate 自动联动。
        #   ⚠️ **可回退**（D006）：`view_pin_gate=False` ⇒ 不复核（假阳旧行为）。
        self.view_pin_gate = bool(c.get("view_pin_gate", True))
        if self.view_pin_gate:
            from .hud import ViewPinGate as _VPG
            self._pin_gate = _VPG(dict(
                xy=c.get("view_pin_xy", (1086, 539)),
                radius_px=c.get("view_pin_radius_px", 8.0),
                drift_px=c.get("view_pin_drift_px", 10.0),
                band_px=c.get("view_pin_band_px", 24.0),
                static_min_run=c.get("view_pin_static_min_run", 3)))
        else:
            self._pin_gate = None    # D006：不创建（tick 侧按 None 短路）
        self._pin_warned = False     # ★ 钉死假阳告警只发一次（每局复位）
        # ★ 2026-10-22 夜班：**只记账不改行为**的钉位读数计数器（见 tick 同名注释）
        #   True = 每拍检查「盘心是否落钉位」并计数（纯诊断，零行为变化）。
        #   ⚠️ **可回退**（D006）：False ⇒ 连计数都不做。
        self.view_pin_observe = bool(c.get("view_pin_observe", True))
        self.view_pin_xy = tuple(c.get("view_pin_xy", (1086, 539)))
        self.view_pin_radius_px = float(c.get("view_pin_radius_px", 8.0))
        self._pin_observe_n = 0
        # ★ 2026-10-22：拉黑区日志「同点只记一次」的去重游标（日志噪音修复）
        self._blk_said = -1
        # ★★ Bug A 真机取证轮（实验值 config.viewbtn_diag_on，取证完回 False）：
        #   首轮切视图前自动跑一次输入通道对照矩阵（每局至多一次）。
        self.viewbtn_diag_on = bool(c.get("viewbtn_diag_on", False))
        self._viewbtn_diag_done = False
        # ★★★★ 2026-10-20 晚（_s34 矩阵+日志复盘·冷却假说）：生效案例
        #   （21:32:02 标定第1击、21:32:54 生产第1击）前都有 ≥2s 无点击窗口；
        #   无效案例（矩阵 8 步步间 1~1.5s、_s33 十九连败每 1~1.5s 重试）全部
        #   落在密集连打里 ⇒ 全览按钮疑似有 ~2s 点击冷却。切全览重试加最小
        #   间隔：距上次点击不足 view_switch_gap 先补足再点。
        #   ⚠️ **可回退**（D006）：`view_switch_gap=0` ⇒ 恢复密集重试旧行为。
        self.view_switch_gap = float(c.get("view_switch_gap", 2.5))
        self._last_viewbtn_t = None  # 上次「全览」点击时刻（monotonic；None=未点过）
        # ★★★★ 2026-10-02 P0-2：**推进确认**（"站着吞点"的修复，见 config 的同名段）。
        #   `_last_adv_pos`：上一次**确认推进**时的玩家坐标（`None` = 还没基准）。
        #   `_last_adv_t`：那次确认的时刻（用于"在同一处待够久 ⇒ 放行"）。
        #   ⚠️ 与 `_frozen_t0` / `_pos_hist` **不是一回事**：那两个是"卡死判据"的输入，
        #      会在每次推进时被清零（这正是 bug 的一部分）；本对只在**真的推进**时更新。
        self.advance_confirm = bool(c.get("advance_confirm", True))
        self.advance_confirm_min_ratio = float(c.get("advance_confirm_min_ratio", 0.5))
        self.advance_confirm_stuck_sec = float(c.get("advance_confirm_stuck_sec", 1.5))
        self._last_adv_pos = None
        self._last_adv_t = None
        self._adv_rejected = 0      # 「站着吞点」被拒的次数（诊断/回归用）
        # ★★★★ 2026-10-02 P0-2 第二条：**连续跳过必须有界**（见 config 同名段）。
        #   为什么"推进确认"不够：推进 idx 还有第二条路 —— `不可达 → 跳过`，
        #   它**不经过"到达"判据**（真机 22:35:42~47 连跳 19 个点就是它）。
        self.max_skip_streak = int(c.get("max_skip_streak", 12))
        self.skip_cooldown_sec = float(c.get("skip_cooldown_sec", 8.0))
        self._skip_streak = 0       # 连续跳过（不可达 + 卡住）计数
        self._skip_until = 0.0      # 冷却到什么时候之前不再接管
        # ★★★ 2026-10-16（坑②）：peek 触发改**累计制**的基准（上次关图时的 idx）。
        #   旧判据 `idx % peek_every == 0` 会被批量跳整段越过（_s3 实锤：批量跳 6 次、
        #   关图看世界 0 次）⇒ `_check_statue` 几乎不跑 ⇒ 绿4 漏检。
        self._last_peek_idx = 0
        # ★★★ 2026-10-16（坑①）：局内闸挡下时的日志节流时刻（防刷屏）。
        self._statue_gate_t = 0.0
        # ★★ 2026-10-03 凌晨（Q 班）：**绕障**状态（卡住时先绕、绕不动才跳点）
        self.detour_on = bool(c.get("detour_on", True))
        self.detour_sec = float(c.get("detour_sec", 2.5))
        self._detour_target = None      # 当前绕行点（屏幕坐标）；None = 没在绕
        self._detour_until = 0.0        # 绕障截止时刻
        # ★★★ 2026-10-03 凌晨（Q 班·第二道修法）：**试步解卡**（见 `_unstick_probe`）。
        #   优先级在 mask 绕障**之前** —— 卡住归因显示 36% 发生在"mask 说能走"处，
        #   64% 贴路点 ⇒ 都该信"实测位移"而不是会说谎的 mask。
        self.unstick_on = bool(c.get("unstick_on", True))
        self.unstick_step_sec = float(c.get("unstick_step_sec", 0.6))
        self.unstick_moved_px = float(c.get("unstick_moved_px", 8.0))
        self.unstick_max_try = int(c.get("unstick_max_try", 3))
        # ★★★★★ 2026-10-04 晚班·续四：**真死角要转身**（平移出不去）★★★★★
        #   真机实锤（`logs/_w2.log` 点 98~105）：试步「均未动（**最大 0px**）」——
        #   与「6px 卡门槛」不同，是**物理围死**：`escape_candidates` 全是**平移键**
        #   （WASD 组合），角色**面向墙**时平移全被挡 ⇒ 试步怎么试都 0px ⇒ 只能跳点。
        #   ⇒ 平移耗尽后**转身再走**（面向墙时转身才走得动）。
        #   ⚠️ 安全：脱困时**地图已关**（`find_open_direction` 的 finally 关图）
        #      ⇒ 不违反用户红线「**打开地图时不能移动视角**」。
        #   ⚠️ **可回退**（D006）：`unstick_turn_deg=0` ⇒ 不转身（只平移旧行为）。
        self.unstick_turn_deg = float(c.get("unstick_turn_deg", 180.0))
        # ★★★★★ 2026-10-05 凌晨：**连续卡住 ⇒ 批量跳点**（省逐点开销）★★★★★
        #   真机实锤（`logs/_w4.log` 点 99~105）：一段物理障碍 8 个点，逐点跳 ≈2 分钟。
        #   ⇒ 连续跳过 `skip_batch_streak` 次后，一次跳 `1 + skip_batch_extra` 个点。
        #   ⚠️ **可回退**：`skip_batch_extra=0` ⇒ 逐点跳（旧行为）。
        self.skip_batch_streak = int(c.get("skip_batch_streak", 3))
        self.skip_batch_extra = int(c.get("skip_batch_extra", 2))
        # ★★★ 2026-10-02（**方向反了的真根因线索**，本班离线复核得出）：
        #   `v2_waypoints.json` 的 153 点是从 `路线指引V2.png` 抠出来的，那张图
        #   经 `hud.MapReader.view()` 判定是 **fullview（全览）** 口径；
        #   而本模块此前**从不检查 `view`** —— 视图一旦不是全览，
        #   "目标 − 玩家读数"就**不是同一个坐标系里的误差向量**，走反是必然。
        #   证据链（本项目文档 + 本班两处独立探针）：
        #     · 本班探针（22 张用户室内地图帧）：fullview 21 张 player 散布
        #       523×532px（视窗固定、读数有效）；myloc 仅 1 张且恰为 (1086,540)。
        #     · 真机 route5/route6 的室内逐拍读数**大量钉在 (1086,539)/(1086,540)**
        #       （route5 51/58 条），与那个 myloc 样本中心**逐像素相同**；
        #       而 route7 读数又在变化（1098→1177）⇒ 口径并不稳定。
        #     · `core/indoormap.py` 模块头自称读的是「我的位置」地图
        #       ⇒ 两条链路的历史前提本就不同，混用没有告警。
        #   ⇒ 本班只做**观测加固**（零行为变更）：每拍日志带 `view=`，
        #     并在视图与路线口径不一致时**打一条明确告警**（只打一次）。
        #     ⚠️ **刻意不动走位逻辑**：`view` 与"能不能走"的关系尚未证实，
        #        贸然加 return 会让本模块在未知视图下彻底停摆（比现状更差）。
        #        这条告警的唯一目的是：**下一次真机一眼就能证伪/证实本假设**。
        #   `expect_view=None` 或 `""` ⇒ 关闭告警（D006 回退口）。
        self.expect_view = c.get("expect_view", "fullview")
        if self.expect_view is not None:
            self.expect_view = str(self.expect_view).strip() or None
        self._view_warned = False
        self.last_view = None
        self._calib_view_logged = False
        # ★★★★ 2026-10-02（C 班真机抓帧实测，**本模块最关键的一处修复**）：
        #   **视图不一致时自动切到全览**（此前只告警不纠正）。
        #
        #   为什么必须切（完整证据链，全部真机实测）：
        #     ① 路线 153 点抠自 `路线指引V2.png`，该帧 `view=fullview`
        #        ⇒ **路点是全览口径**；
        #     ② 全览视图是**固定画布坐标系**：部分揭示帧 vs 完整全览的
        #        相位相关平移量恒为 **(0, 0)**（4 张样本 resp 0.17~0.22），
        #        且玩家标记随位置变化（1071,761 / 1204,849 / 1225,533）；
        #     ③ 而真机室内 205 帧（C 班抓帧 `logs/calib_20261002`）**全部是 myloc**
        #        ⇒ **从未切过全览**；
        #     ④ `myloc` 是**相机跟随滚动视图**：同段连续帧内容平移 −183.6px、
        #        玩家标记**钉死**在 (1086,540)（205 帧里 115 帧就是这一个值）
        #        ⇒ 它的"屏幕坐标"与全览的绝对坐标**不是一回事**。
        #     ⇒ 结论：把全览口径的路点，喂给 myloc 口径的玩家读数，
        #        `(目标 − 玩家)` **不是同一个坐标系里的误差向量** ⇒ 走位必然乱。
        #        这就是"室内走不动 / 方向乱"的**真因**（不是标定、不是方向符号）。
        #
        #   切法：复用 `config.MAP_UI["fullview"]`（注释原文
        #     "★局部视图下才有，点它切全览"）—— 坐标**项目早就解出来了**，
        #     只是从没有人把它接进室内路线。
        #   ⚠️ 2026-10-02 真机双向实测修正了落点：必须是**图标**中心（y≈975），
        #     旧值 (1656,1034) 落在**文字**上 ⇒ 连点 3 次不生效（`logs/run_viewfix3.log`）。
        #     详见 `config.MAP_UI` 与 `tools/probe_view_btn.py`。
        #   ⚠️ **有界重试**：`view_switch_max_try` 次后仍不是全览 ⇒ 不再点，
        #      退回原行为（继续用当前读数走）并**诚实记日志**；绝不死循环点按钮。
        #   ⚠️ **可回退**（D006）：`view_switch=False` ⇒ 与改动前**逐字节相同**
        #      （只告警、不点击）。
        self.view_switch = bool(c.get("view_switch", True))
        self.view_switch_max_try = int(c.get("view_switch_max_try", 3))
        self.view_switch_wait = float(c.get("view_switch_wait", 0.6))
        self._view_try = 0
        self._switched = False
        self._switch_exhausted = False   # 重试用尽提示只打一次
        # ★★★★ 2026-10-02（真因 B，真机实锤）：**「地图刚被重新打开」标记**。
        #
        #   为什么必须有它 —— `view()` **不能单独作为判据**，它在缩小态会**假阳**：
        #     真机 `logs/viewfix4`（同地点、只点视图按钮、零移动）：
        #       01 初始            view()=myloc     盘 area=502 @(1086,539)
        #       02 点「全览」       view()=fullview  盘 area=81  @(1066,799)
        #       03 点「我的位置」   view()=**fullview** ❌ 盘 area=87 @**(1086,539)**
        #       04 再点「全览」     view()=fullview  盘 area=81  @(1066,799)（与 02 逐像素同）
        #     ⇒ 03 的盘心 `(1086,539)` 与 01 **逐点相同**（= myloc 钉死点），
        #       而角色**没动过** ⇒ 若真是全览，盘心必然还在 `(1066,799)`。
        #       **03 真身是 myloc**，`view()` 报 fullview 是**假阳**
        #       （原因：面积带判的是**缩放**——切视图时缩放倍率被继承，502→87）。
        #
        #   为什么这个假阳**致命**：`nav.map_is_open()` 之外，本项目**多处**用
        #     `view == "myloc"` / `view != expect_view` 做决策 ⇒ 假阳会让它们
        #     "以为口径正确"而**静默不纠正**，把 myloc 读数喂给全览口径的路点
        #     （跨坐标系走位乱，且不报错 —— 比"点不动"更难查）。
        #
        #   ⇒ 修法（本班）：**不再"先看 view 再决定要不要切"**，改成
        #     「**每次地图从关到开，就无条件重切一次「全览」**」。依据：
        #       · 「点全览」是**幂等**的 —— 真机 01（全览态下点全览）与
        #         点前**逐像素完全相同**（`cyc_01` vs `00_initial`，diff=0.00）
        #         ⇒ 即使本来就在全览，点一下也**没有副作用**（只花 ~0.6s 重绘）。
        #       · 而"关图重开会把视图重置回 myloc"是**真机实测**的（真因 B）：
        #         `logs/run_viewfix4.log` 关图重开后第一条读数**必落** myloc 特征点
        #         `(1086,539/540)`，而期间**无任何移动指令** ⇒ 只能是视图变了。
        #     ⇒ 这样**完全不依赖 `view()`**，假阳再也不会让我们跳过纠正。
        #
        #   ⚠️ **有界**：每次开图后 `_view_try` 从 0 起，只点 `view_switch_max_try` 次
        #      （放在这里由调用方把守，`_switch_to_fullview` 自己不循环）。
        #   ⚠️ **可回退**（D006）：`view_switch=False` ⇒ 本标记再真也不点，
        #      逐字节回到"只看 view、不一致才切"的旧行为。
        self._view_dirty = False

    # ---------------- 生命周期 ----------------
    def reset(self):
        """新一局复位（`Prepare.enter()` 调用）。"""
        self.idx = 0
        self.miss = 0
        self._last_wp_log = -1
        self.done_rounds = 0
        self._map_open = False
        self._no_move = 0
        self._pos_hist = []
        self._frozen_t0 = None      # ★ 真因 C：「同一坐标已持续多久」的起算时刻
        self._diag_wp = -1
        self._wp_t0 = None
        self._dwell_acc = 0.0       # ★ wp_dwell_max：与 __init__ 对称
        self._dwell_idx = -1
        self._dwell_last_t = None
        self._door_tried = set()    # ★ door_f_on：新一局门全关，已试集合清空（对称）
        self._miss_view_fix = False # ★ 读不到玩家强切机会：每局复位（对称）
        self._miss_tilde = False    # ★ ~ 呼鼠标升级：每局复位（无鼠标模式是局属性）
        self._door_last_scan = 0.0  # ★ 门扫描节流基准：每局复位
        self._doors_live = []       # ★ 主动开门：门缓存（Δ相对玩家）每局清空
        self._door_open_until = 0.0 # ★ 主动开门冷却：每局复位
        self._door_open_count = 0   # ★ 主动开门计数：每局复位
        self._door_log_sig = None   # ★ 门日志签名：每局复位
        self._door_scale = 1.0      # ★ 缩放档比例尺：每局复位
        self._statue_recheck_pending = False  # ★ 门F稳定帧识别：每局复位
        # ★ P0-2：推进确认的基准也要每局复位（否则上一局的位置会被当成本局基准）
        self._last_adv_pos = None
        self._last_adv_t = None
        self._adv_rejected = 0
        self._skip_streak = 0
        self._skip_until = 0.0
        self._last_peek_idx = 0     # ★ 坑②：peek 累计判据基准（与 __init__ 对称）
        self._statue_gate_t = 0.0   # ★ 坑①：局内闸日志节流（与 __init__ 对称）
        self._detour_target = None
        self._detour_until = 0.0
        self._calib_state = None
        self._calib_done = False
        self._calib_next_t = 0.0      # ★ 与 `__init__` 对称（见那里的注释）
        self._calib_blocked = False   # ★ 与 `__init__` 对称
        self._calib_miss_skip_said = False   # ★ 2026-10-22：与 `__init__` 对称
        self._start_resolved = False  # ★ 与 `__init__` 对称
        self._view_warned = False
        self.last_view = None
        self._calib_view_logged = False
        self._view_try = 0
        self._switched = False
        self._switch_exhausted = False
        self._view_dirty = False        # ★ 见 `__init__`：地图重开 ⇒ 需无条件重切全览
        # ★ 视图假阳复核器：窗口/闩锁跨拍但**不跨局**（与 __init__ 对称）
        if self._pin_gate is not None:
            self._pin_gate.reset()
        self._pin_warned = False     # ★ 与 __init__ 对称
        self._pin_observe_n = 0      # ★ 2026-10-22：钉位读数计数（与 __init__ 对称）
        self._blk_said = -1          # ★ 2026-10-22：拉黑日志去重游标（与 __init__ 对称）
        self._viewbtn_diag_done = False   # ★ 取证矩阵每局至多一次（与 __init__ 对称）
        self._last_viewbtn_t = None       # ★ 新一局：全览点击冷却计时清零
        self._wp_dist0 = None             # ★ 新一局：余距发散基准清零（Bug D）
        self._angle_said = -1             # ★ 2026-10-22：夹角观察去重游标（与 __init__ 对称）
        self._angle_observe_n = 0         # ★ 2026-10-22：夹角观察计数（与 __init__ 对称）

    def _say(self, msg):
        if self.log:
            self.log(msg)

    def _note_map_reopened(self):
        """★ 地图**从关到开** ⇒ 视图可能已被重置（真因 B）⇒ 标记待重切 + **重置预算**。

        ⚠️ 为什么必须**重置** `_view_try`（而不是让它按"每局"计）：
          真机一局开图 **68 次**（`logs/run_viewfix4.log` 统计）。若预算按局算，
          3 次会**瞬间烧光** ⇒ 之后每次重开地图都**不再纠正** ⇒ 本修复等于没做。
          正解 = 每次"重开地图"这个**事件**各给一份预算（有界，防点成死循环）。
        """
        self._view_dirty = True
        self._view_try = 0
        self._switch_exhausted = False

    # ---------------- 室内方向标定（三拍，全自动）----------------
    def _calib_tick(self, ctx, now, act):
        """进室内后的**方向重新标定**。返回 True = 本拍被占用。

        流程（与 `EntryNode._calib_tick` 同源，取极简版）：
            ① 读 P0 → 按 W `probe_sec` 秒 → ② 读 P1 → 按 D `probe_sec` 秒 → ③ 读 P2
            → `resolve_vectors` 裁决 → `walker.set_vectors(vec_w, vec_d)` → 收工。
        ⚠️ 任何一步失败都**跳过标定、照常走**（沿用旧向量），绝不停摆。
        """
        from . import nav as _nav
        from .node_nav import resolve_vectors
        st = self._calib_state
        if st is None:
            st = self._calib_state = dict(stage="p0", p0=None, p1=None)
            self._say("[室内路线] 开始**室内方向标定**（三拍：读P0→按W→读P1→按D→读P2）")
        # 开图（标定必须在开图状态下做：玩家标记只有开图才有）
        if not self._map_open:
            if not _nav.open_map(ctx, act, log=self.log):
                return True                      # 开图失败 → 下拍再试
            self._map_open = True
            self._note_map_reopened()      # ★ 视图可能被重置 ⇒ 待重切 + 重置预算
            if self.open_wait > 0:
                time.sleep(self.open_wait)
        ctx.grab()
        rd = getattr(_nav, "_READER", None)
        if rd is None:
            from .hud import MapReader
            rd = MapReader()
        try:
            d = rd.read(getattr(ctx, "frame", None)) or {}
        except Exception as e:                                  # noqa: BLE001
            self._finish_calib(None, None, "读图异常 %s" % e)
            return True
        pl = d.get("player")
        if not pl:
            # ★★★★★ 2026-10-22 夜班（真机 4 局 4/4 实锤·**标定被"没开成图"误判失败**）：
            #   现场（`_n1` 01:29:46~48 / `_n4` / `_n5` / `_n6` **四局完全同型**）：
            #     `执行: 导航：开地图(g)` → 1~2s 后 `室内标定未通过（连续读不到玩家）`
            #     → 紧跟 `[Nav] 开图后 0.8s 内没等到地图闸 → 本拍作废`
            #   ⇒ 那一拍读到的是**关图状态的画面**（地图还没开出来），
            #     却被计进 `max_miss_calib`；`max_miss=4` 很快触顶 ⇒ 判标定失败
            #     ⇒ `_calib_blocked=True` ⇒ **整局室内路线永久停摆**（见 HANDOFF ⑮）。
            #   ⚠️ 不能用 `self._map_open` 判：`open_map` 返回 True 时它已被置 True，
            #      而"地图闸没等到"是 `open_map` 内部**事后**才判的（本班先试过这版，
            #      发现判据无效，已改）。
            #   ⇒ 正解：**读图时复核"地图真的开着"**（`MapReader.read` 的 `found`）。
            #      `found=False` = 地图层根本不在 ⇒ 这拍是"还没开始读"，
            #      不是"读到了但没有盘心" ⇒ **不计 miss、不判失败**，等下一拍。
            #   ⚠️ **可回退**（D006）：`calib_miss_skip_map_closed=False` ⇒ 旧行为。
            if self.calib_miss_skip_map_closed and not d.get("found"):
                if not getattr(self, "_calib_miss_skip_said", False):
                    self._calib_miss_skip_said = True
                    self._say("[室内路线] 标定：本拍**地图没开出来**（found=False）"
                              "→ 读数无效，**不计入「读不到玩家」**（否则会把"
                              "『没开成图』误判成『标定失败』整局停摆）")
                return True
            self.max_miss_calib = getattr(self, "max_miss_calib", 0) + 1
            if self.max_miss_calib >= self.max_miss:
                self._finish_calib(None, None, "连续读不到玩家")
            return True
        self.max_miss_calib = 0
        pos = (float(pl["center"][0]), float(pl["center"][1]))
        # ★ 2026-10-02：标定也必须报视图 —— 标定量的向量只有和路线同口径才有意义
        #   （若这里 view 与 `expect_view` 不同，标定"成功"反而会把方向钉死成错的）。
        if not getattr(self, "_calib_view_logged", False):
            self._calib_view_logged = True
            self._say("[室内路线] 标定读图：view=%s（路线口径=%s）player=(%d,%d)"
                      % (d.get("view"), self.expect_view, pos[0], pos[1]))
        # ★★★★ 2026-10-03 凌晨（Q 班·**执行层真因**）：**标定必须在 expect_view 口径下做**。
        #   真机实锤（`logs/_p1b.stdout.log` 01:26:33~35）：标定在 view=**myloc** 下跑，
        #   而室内 myloc = **相机跟随视图**（D 班 205 帧实锤：玩家标记钉死 (1086,540)，
        #   角色明明在走）⇒ 标定量到的"位移"是**重绘抖动**，不是按键位移：
        #     实测 W=(6.0,-8.0)（幅值 **10**）｜ 健康值 ≈ **39**（同局 EntryNode 室外标定
        #     vec_w=(39,-8)，以及历史 (38,-4)/(+36,+8)）。
        #   垃圾向量进 planner ⇒ 选键全错 ⇒ 真机表现：点 17 目标在**左上**（885,497），
        #   角色却向 **+x 走了 53px**（1045→1098，余距 255→291 **越走越远**）；
        #   点 15/18/19 干脆零位移。这就是"路线推进到 29/153 就卡死"的直接成因。
        #   ⚠️ 为什么会跑在 myloc：`_calib_tick` 在 tick() 的**视图切换块之前**执行，
        #      且它每拍 `return True` 占用本拍 ⇒ 视图切换块根本没机会跑。
        #   ⇒ 修法：读图后先查视图 —— 不是 `expect_view` 就**先切再标**（复用
        #      `_switch_to_fullview`，幂等已证）；切换预算用尽 ⇒ **放弃标定**沿用
        #      EntryNode 向量（健康），**绝不接受垃圾标定**。
        view = d.get("view")
        view0 = st.get("view0")
        if view0 is None:
            st["view0"] = view
        elif view is not None and view != view0:
            # 标定中途视图变了 ⇒ P0/P1 前后不在同一坐标系 ⇒ 全部作废重来
            self._say("[室内路线] 标定中途视图 %s→%s ⇒ 已量读数作废，重标"
                      % (view0, view))
            st.clear()
            st.update(stage="p0", p0=None, p1=None, view0=view)
            return True
        # ★★★★ 2026-10-21 凌晨（Bug D 根因闭环，_s38/s39/s41 三局同型实锤）：
        #   calib 的 view 闸此前信**裸 view()**，而 myloc 假阳（继承全览缩小态，
        #   hud.MAP_PLAYER_BANDS 2026-10-02 记账）会报 fullview ⇒ 闸放行 ⇒
        #   探针在软跟随坐标系读出**镜像垃圾向量**（W≈(-32,20) 三胞胎，实测按
        #   d+w 走出 +179,+154 反向 ⇒ 余距 191→382px）。重标轮（脱困关图后重开，
        #   开图默认 myloc）必中此坑；`_calib_view_logged` 一次置位又让重标轮的
        #   假阳在日志里隐身。⇒ p0 读图时**钉位复核**：盘心落在 myloc 特征位
        #   (1086,539)±8px 且 view 报 fullview ⇒ 判假阳，按 myloc 处置（走下面的
        #   切换分支先切全览）。
        #   ⚠️ **可回退**（D006）：`calib_pin_check=False` ⇒ 信裸 view()（旧行为）。
        if (self.calib_pin_check and st.get("stage") == "p0"
                and view == self.expect_view):
            _pdx, _pdy = pos[0] - 1086.0, pos[1] - 539.0
            if _pdx * _pdx + _pdy * _pdy <= 64.0:   # 8px 钉位（ViewPinGate 同参数）
                self._say("[室内路线] ⚠️ calib view=%s 但盘心钉死 myloc 特征位"
                          "(%d,%d) ⇒ **假阳**（重开图默认 myloc）→ 按 myloc 处置先切全览"
                          % (view, pos[0], pos[1]))
                view = "myloc"                       # 落到下面的切换分支
        if self.expect_view and view is not None and view != self.expect_view:
            if not getattr(self, "_calib_view_warned", False):
                self._calib_view_warned = True
                self._say("[室内路线] ⚠️ 标定在 view=%s 下**无意义**"
                          "（相机跟随视图玩家标记钉死，量到的是抖动）→ 先切 %s 再标"
                          % (view, self.expect_view))
            if self.view_switch and self._view_try < self.view_switch_max_try:
                self._view_try += 1
                if self._switch_to_fullview(ctx, act):
                    if self.view_switch_wait > 0:
                        time.sleep(self.view_switch_wait)   # 等画面重绘
                    return True                              # 本拍作废，下拍重读
            # 切换预算用尽 ⇒ 放弃标定（沿用 EntryNode 的健康向量），绝不用垃圾
            self._finish_calib(None, None,
                               "标定时视图=%s ≠ %s 且切换预算用尽 → 沿用旧向量"
                               % (view, self.expect_view))
            return True
        walker = getattr(ctx, "_route_walker", None) or getattr(ctx, "entry_walker", None)
        motion = getattr(ctx, "motion", None)

        if st["stage"] == "p0":
            st["p0"], st["stage"] = pos, "w"
            self._calib_probe_hold(motion, forward=1, strafe=0)   # ★ 按 W **probe_sec 秒**
            return True
        if st["stage"] == "w":
            st["p1"], st["stage"] = pos, "d"
            self._calib_probe_hold(motion, forward=0, strafe=1)   # ★ 按 D **probe_sec 秒**
            return True
        if st["stage"] == "verify":
            # ★ 方案③闭环验证拍（发起在 "d" 段尾部 resolve 之后）
            return self._calib_verify_tick(ctx, st, pos, walker,
                                           st.get("note", ""))
        # stage == "d"：读 P2 并裁决
        p0, p1, p2 = st["p0"], st["p1"], pos
        if motion is not None:
            motion.move(forward=0, strafe=0, run=False)          # 收尾松键
        d_w = (p1[0] - p0[0], p1[1] - p0[1])
        d_d = (p2[0] - p1[0], p2[1] - p1[1])
        # ★★★ 2026-10-03 凌晨（第二道防线）：**向量幅值下限** —— 防"钉死标记的
        #   残余抖动"混进裁决。健康幅值 ≈38~40px（EntryNode 室外标定两局一致）；
        #   抖动级 ≈10px（_p1b 的 W=(6,-8)）。`resolve_vectors` 自带的 `min_px=6`
        #   挡不住 10，而且它"只有 D 够长 ⇒ 用 left_of(D) 造 W"的兜底会把
        #   **半个垃圾**也当真 —— 对室内标定这两条都不成立 ⇒ 在这里先查，
        #   两键**任一**低于 `calib_min_vec_px` 就判污染：有界重标一次，再失败就放弃
        #   （沿用 EntryNode 向量），**绝不把半个垃圾喂给 planner**。
        mag_w = math.hypot(d_w[0], d_w[1])
        mag_d = math.hypot(d_d[0], d_d[1])
        # ★★★ 2026-10-03（依 `_p14` 真机数据，用户"专心破死结"）：**污染判据改成
        #   "两键都太小"**，别再 `min(W,D) < 15` 一刀切 ★★★
        #   实测（`logs/_p14.stdout.log` 20:38:2x）：脱困候选轮转 s→a→d→s，
        #   其中**按 d 之后** W=11px（**真位移**，不是 0~1px 的抖动）、D=3px。
        #   旧判据 `min(W,D) < calib_min_vec_px(15)` 把它**整批判污染** ⇒
        #   白白丢掉可用的单边向量，之后按 s 又退回 W=1px ⇒ 5 次全废、IndoorRoute 走不起来。
        #   ⚠️ `resolve_vectors` **本来就有**「只测到 W ⇒ D 取 right_of(W)」的正交兜底
        #      （优先级③④），只是我给它的 `min_px` 是 15，把 8~15 这段可用区间挡掉了。
        #   ⇒ 污染判据 = `max(W,D) < calib_min_accept_px`（**两键都太小**）；
        #      `min_px` 也换成 `calib_min_accept_px`，让单边向量能被正交推导用上。
        #   ⚠️ `calib_min_vec_px`（15）保留为**健康向量**的参考值（日志/诊断用），
        #      语义从"污染阈值"降为"健康阈值" —— 别再拿它一刀切。
        # ★★ 2026-10-03 复盘：**幅值方案走不通，已完全回退**（保留注释以免重蹈）★★
        #   我曾想把污染判据放宽成 `max(W,D) < accept(8)`、让 `_p14` 的 W=11px 通过。
        #   **失败**：`calib_min_vec_px=15` 的原始依据写着「抖动值 ≈10px」，
        #   而 `_p14` 真位移只有 11px ⇒ **抖动 10 与真位移 11 几乎重叠，幅值分不开**。
        #   钉子当场红 5 条（幅值 10 的抖动被当真向量）⇒ 回退到 `min(W,D)` 一刀切。
        #   ⇒ 破"标定过不了"的死结**别在幅值上做文章**，去用**脱困键序/重复性**。
        if min(mag_w, mag_d) < self.calib_min_vec_px:
            self._calib_polluted = getattr(self, "_calib_polluted", 0) + 1
            if self._calib_polluted < self.calib_retry_max:
                self._say("[室内路线] ⚠️ 标定量到 W=%.1fpx D=%.1fpx 低于 %.1fpx"
                          " ⇒ 疑似**角色被挡**（撞墙/死角）或标记未跟手"
                          " ⇒ **等 %.1fs 后重标**（第 %d/%d 次）"
                          % (mag_w, mag_d, self.calib_min_vec_px,
                             self.calib_retry_wait_sec,
                             self._calib_polluted, self.calib_retry_max - 1))
                self._calib_state = None          # 整个三拍重来
                # ★ 关键：**等一等再标**。`_p9` 就是 4 秒内连试 2 次、两次都撞在
                #   地图重绘滞后上（W=0px）⇒ 2 次就放弃太急。给重绘/挪开留时间。
                # ★★ 2026-10-03（用户"做脱困试步"）：等待**不是干等** ——
                #   `_p11` 三次 W=0px 是**被挡**（走廊前方黑暗），先按 S/A/D 挪开再标。
                self._calib_unstick_pulse(ctx, act)
                self._calib_next_t = now + self.calib_retry_wait_sec
                return True
            self._finish_calib(None, None,
                               "%d 次标定 W=%.0fpx D=%.0fpx 均低于 %.0fpx"
                               % (self._calib_polluted, mag_w, mag_d,
                                  self.calib_min_vec_px))
            return True
        vec_w, vec_d, note, ok = resolve_vectors(
            d_w, d_d, min_px=float(self.calib_min_vec_px),
            angle_tol_deg=self.calib_angle_tol)
        if not (ok and vec_w and vec_d):
            self._finish_calib(None, None, note or "裁决未通过")
            return True
        # ★★★★ 2026-10-21（方案③，用户拍板）：**标定后闭环验证** ★★★★
        #   _s38 教训：反向向量幅值 37、夹角 76°，**看起来完全合法**——幅值/夹角
        #   判据抓不住"语义颠倒"，只有真走一步对照才能抓。⇒ resolve 通过后加
        #   一步验证：按 w 一拍读实际位移，与 vec_w 夹角 >60° ⇒ 语义颠倒 ⇒
        #   作废重标（复用 calib_retry 机制）。成本 ~0.6s/标定轮。
        #   ⚠️ **可回退**（D006）：`calib_verify=False` ⇒ 直接收向量（旧行为）。
        if self.calib_verify:
            st["vectors"] = (vec_w, vec_d)
            st["note"] = note
            st["stage"] = "verify"
            st["verify_p0"] = pos
            self._calib_probe_hold(motion, forward=1, strafe=0)   # 闭环探针：按 w 一拍
            return True
        if walker is not None:
            walker.set_vectors(vec_w, vec_d)
        self._finish_calib(vec_w, vec_d, note)
        return True

    def _calib_verify_tick(self, ctx, st, pos, walker, note):
        """闭环验证拍：实测位移 vs vec_w 的方向一致性裁决（方案③，见 `_calib_tick`）。

        返回 True = 本拍已被消费（调用方 return True）。三种出口：
          · 位移 <6px（读数无效，可能又被挡）→ 计污染重标 / 上限后放弃；
          · 夹角 >60°（语义颠倒，_s38 形态）→ 计污染重标 / 上限后放弃；
          · 夹角 ≤60° → **收向量**（set_vectors + `_finish_calib`）。
        """
        vec_w, vec_d = st["vectors"]
        dx = pos[0] - st["verify_p0"][0]
        dy = pos[1] - st["verify_p0"][1]
        mag = math.hypot(dx, dy)
        na = math.hypot(*vec_w)
        ang = math.degrees(math.acos(max(-1.0, min(1.0,
              (vec_w[0] * dx + vec_w[1] * dy) / (na * mag))))) \
            if (na > 0 and mag > 0) else 180.0
        if mag < 6.0:
            # 验证探针自身没走动（验证点可能被挡）⇒ 读数无效，重标
            self._calib_polluted = getattr(self, "_calib_polluted", 0) + 1
            if self._calib_polluted < self.calib_retry_max:
                self._say("[室内路线] ⚠️ 闭环验证位移 %.1fpx 不足 ⇒ 读数无效，重标"
                          "（第 %d/%d 次）"
                          % (mag, self._calib_polluted, self.calib_retry_max - 1))
                self._calib_state = None
                self._calib_next_t = time.time() + self.calib_retry_wait_sec
                return True
            self._finish_calib(None, None,
                               "闭环验证 %d 次位移均不足（最后一次 %.1fpx）"
                               % (self._calib_polluted, mag))
            return True
        if ang > 60.0:
            # 语义颠倒（_s38 形态：向量合法但方向反）⇒ 作废重标
            self._calib_polluted = getattr(self, "_calib_polluted", 0) + 1
            if self._calib_polluted < self.calib_retry_max:
                self._say("[室内路线] ⚠️ 闭环验证：按 w 实际位移方向与 vec_w 夹角 "
                          "%.0f°（>60°）⇒ **向量语义颠倒** ⇒ 作废重标（第 %d/%d 次）"
                          % (ang, self._calib_polluted, self.calib_retry_max - 1))
                self._calib_state = None
                self._calib_next_t = time.time() + self.calib_retry_wait_sec
                return True
            self._finish_calib(None, None,
                               "闭环验证 %d 次方向均不符（最后一次 %.0f°）"
                               % (self._calib_polluted, ang))
            return True
        if walker is not None:
            walker.set_vectors(vec_w, vec_d)
        self._finish_calib(vec_w, vec_d,
                           "%s；闭环验证 ✓（夹角 %.0f°）" % (note, ang))
        return True

    def _calib_probe_hold(self, motion, forward, strafe):
        """标定探针：**按住一拍 `calib_probe_sec` 秒**再松键。

        ★★★★★ 这是室内标定的**关键量纲**（2026-10-04 本班死结真因）★★★★★
        原先三拍只 `motion.move()` 后**立刻 return**，按住时长 = 一个主循环 tick
        （`LOOP_TICK=0.04` + 一帧 ≈ 0.05~0.1s）⇒ 位移 0~2px ⇒
        永远过不了 `calib_min_vec_px=15` ⇒ **室内标定 141 次 0 成功**。
        而室外 `EntryNode` 用 `walker.pulse(..., 0.6s)` 阻塞按住 ⇒ 中位 37px。

        ⚠️ **松键放 `finally`**：键盘是**有状态**的（同 `NodeWalker._release` 的理由），
           异常退出时按着 W 会让角色一直走。
        """
        if motion is None:
            return
        sec = max(0.0, float(getattr(self, "calib_probe_sec", 0.60)))
        try:
            motion.move(forward=forward, strafe=strafe, run=False)
            if sec > 0:
                time.sleep(sec)          # ★ 按住探针时长（不是一个 tick！）
        finally:
            motion.move(forward=0, strafe=0, run=False)   # ★ 严格按时长松键

    def _tap_jump(self, ctx):
        """发一次跳跃（默认 `space`）—— 供「边走边跳」脱困用（用户 2026-10-03）。

        ⚠️ 跳跃走 `ctx.inp.key_tap`：`motion.move` 只管 WASD（前进/平移），
           不覆盖跳跃键（见 `core/input.py` 的 `jump="space"`）。
        """
        inp = getattr(ctx, "inp", None)
        if inp is None:
            return
        tap = getattr(inp, "key_tap", None)
        if tap is None:
            return
        try:
            tap(str(getattr(self, "calib_unstick_jump_key", "space")))
        except Exception as e:                                  # noqa: BLE001
            self._say("[室内路线] 跳跃发键异常（忽略）：%s" % e)

    def _unstick_hold_sec(self, dist):
        """脱困**走位时长**（秒）：按自由行程 `dist` 定，带上限。**纯函数**（钉子测它）。

        ★★★★★ 修「脱困只走 15%」（2026-10-04 真机 `_q5`/`_x1`）★★★★★
        `free_rays` 量到**自由行程 140px**，但原先固定 `calib_unstick_hold_sec=0.35s`
        ⇒ 实走 21.6px（**15%**）⇒ 挪不出死角 ⇒ 点 84~92「坐标冻结」（局部撞墙）。
        ⇒ 走位时长 = `dist / calib_unstick_speed_px_s`，**上限** `calib_unstick_hold_cap_sec`
          （别为一条窄道走十几秒）。140px @60px/s ⇒ 2.33s ⇒ 截到 2.0s（比旧 0.35s 长 5.7 倍）。

        ⚠️ **可回退**（D006）：`calib_unstick_dist_sec=False` ⇒ 固定 `calib_unstick_hold_sec`
           （0.35s 旧行为）。`dist=None`（旧二元组）/ 速度非法 ⇒ 同样退回固定值。
        """
        fixed = max(0.0, float(getattr(self, "calib_unstick_hold_sec", 0.0)))
        if not getattr(self, "calib_unstick_dist_sec", True):
            return fixed
        if dist is None:
            return fixed
        speed = float(getattr(self, "calib_unstick_speed_px_s", 0.0) or 0.0)
        if speed <= 0:
            return fixed
        sec = float(dist) / speed
        cap = float(getattr(self, "calib_unstick_hold_cap_sec", 2.0))
        return max(0.0, min(sec, cap))

    def _skip_batch_size(self):
        """卡住跳点时**一次跳几个路点**。**纯函数**（钉子测它）。

        ★★★★★ 2026-10-05 凌晨：**连续卡住 ⇒ 批量跳点**（省逐点开销）★★★★★
        真机实锤（`logs/_w4.log` 点 99~105）：一段物理障碍 8 个点，逐点跳 = 8 次 ×
        ~15s（卡住判据 + `release` + 重开图 + 切全览）≈ **2 分钟**耗在跳点上。
        ⇒ 连续跳过 `skip_batch_streak` 次后，一次跳 `1 + skip_batch_extra` 个点。

        ⚠️ **可回退**（D006）：`skip_batch_extra=0` ⇒ 恒返回 1（逐点跳，旧行为）。
        ⚠️ 只对**连续卡住**生效（`_skip_streak` 达标才批量），偶发单点卡仍逐点跳。
        """
        extra = int(getattr(self, "skip_batch_extra", 0) or 0)
        if extra <= 0:
            return 1
        if int(getattr(self, "_skip_streak", 0) or 0) < int(
                getattr(self, "skip_batch_streak", 3) or 3):
            return 1
        return 1 + extra

    def _calib_unstick_pulse(self, ctx, act=None):
        """标定失败后的**脱困试步**：按候选键挪开一下（可能被挡才量不到位移）。

        真因（`logs/_p11.stdout.log` 19:20:1x，用户"做脱困试步"）：进楼后三次标定
        **W=0px**、D=2~9px ⇒ 按键生效但 **W 方向前方被挡**（现场帧
        `_p11_frames/frame_00052.png`：角色在走廊、前方一片黑暗）。
        ⇒ 死结「标定需要位移 → 位移需要脱困 → 脱困需要方向 → 方向需要标定」。
        ⇒ 重试**不是干等**：先按 S/A/D 挪开再标。**标定一旦成功就证明脱困了**。

        ⚠️ 不在这里判"有没有挪动"（那要多读一拍图、复杂化状态机）：
           脱困与否由**随后的标定是否量到位移**来裁决 —— 干净且无需新判据。
        ⚠️ `calib_unstick_enabled=False` ⇒ 什么都不发（D006 回退）。
        """
        if not self.calib_unstick_enabled:
            return
        keys = tuple(self.calib_unstick_keys or ())
        if not keys:
            return
        motion = getattr(ctx, "motion", None)
        if motion is None:
            return
        # ★★★ 2026-10-04（用户拍板「脱困加地图定位」）：**先"看"再走** ★★★
        #   真因（logs/_q3 frame_00017）：角色进楼后落在**死角**（四周被墙包住），
        #   盲试脱困全废：平移 ❌ ｜+转身60° ❌ ｜+转身180° ❌ ｜+w+space 走+跳 ❌（跳不过墙）
        #   ⇒ 盲试出不去，得**用地图判断哪边开阔**，朝那边走。
        #   ⚠️ 用户红线「打开地图时不能移动视角」⇒ 地图定位**开图只看不动**、看完关图再走。
        #   ⚠️ 失败/出错 ⇒ 落回**盲试**（原行为），不硬走。
        if getattr(self, "calib_unstick_maplocate", False) and act is not None:
            _loc = None
            try:
                from .unstick_maplocate import find_open_direction
                _w = getattr(getattr(ctx, "entry_walker", None), "vec_w", None)
                _d = getattr(getattr(ctx, "entry_walker", None), "vec_d", None)
                _loc = find_open_direction(ctx, act, log=self.log,
                                           vec_w=_w, vec_d=_d)
            except Exception as _e:                          # noqa: BLE001
                self._say("[脱困] 地图定位异常（落回盲试）：%s" % _e)
            if _loc:
                # ★ 兼容**三元组** `(keys, note, dist)` 与旧**二元组** `(keys, note)`（回退口）
                if len(_loc) >= 3:
                    _keys, _note, _dist = _loc[0], _loc[1], _loc[2]
                else:
                    _keys, _note, _dist = _loc[0], _loc[1], None
                _hold = self._unstick_hold_sec(_dist)
                try:
                    motion.move(forward=1 if "w" in _keys else (-1 if "s" in _keys else 0),
                                strafe=1 if "d" in _keys else (-1 if "a" in _keys else 0),
                                run=False)
                    self._tap_jump(ctx)
                    if _hold > 0:
                        time.sleep(_hold)          # ★ 按自由行程走够，不是固定 0.35s
                    motion.move(forward=0, strafe=0, run=False)
                    # ★★★ 2026-10-05 凌晨：脱困后**转身**（面向墙时平移出不去）★★★
                    #   真机实锤（`logs/_x4.log` 01:24）：标定前脱困「按 a + 跳 2.0s」
                    #   触发了 4 次，但标定仍 W=14px（被挡）—— 脱困只平移，**面向墙**时
                    #   平移全被挡 ⇒ 出不去。⇒ 加转身（同 `_unstick_probe` 的思路）。
                    #   ⚠️ 转身不改标定正确性（标定测的是 W/D **位移向量**，与朝向无关）。
                    #   ⚠️ 脱困时**地图已关** ⇒ 不违反「开图不动视角」红线。
                    if self.unstick_turn_deg:
                        _t = getattr(motion, "turn_deg", None)
                        if _t is not None:
                            try:
                                _t(float(self.unstick_turn_deg))
                            except Exception as _te:          # noqa: BLE001
                                self._say("[室内路线] 脱困转身异常（忽略）：%s" % _te)
                    # ★★ 脱困后**同步地图状态**（2026-10-04 真机 _q5/_q6 真因）★★
                    #   `find_open_direction` 的 finally **关了图**，但 `IndoorRoute._map_open`
                    #   不知道 ⇒ 仍是 True ⇒ `_calib_tick` 以为图开着、**不重新开图**
                    #   ⇒ 读不到玩家标记（真机报「连续读不到玩家」）。**是状态同步 bug，
                    #   不是缓冲不够**（加 1s 缓冲没用，加 3s 也没用）。
                    #   ⇒ 关图后必须把 `_map_open` 置 False，让下一拍重新开图。
                    self._map_open = False
                    self._note_map_reopened()   # 视图可能被重置 ⇒ 待重切
                    time.sleep(float(getattr(self, "calib_unstick_settle_sec", 1.0)))
                    self._say("[室内路线] 标定前**脱困试步**：地图定位 → 按 %s + 跳 %.1fs"
                              "（自由行程 %s）（%s）"
                              % ("+".join(_keys), _hold,
                                 ("%.0fpx" % _dist) if _dist is not None else "未知",
                                 _note))
                except Exception as _e2:                     # noqa: BLE001
                    self._say("[脱困] 地图定位走位异常（忽略）：%s" % _e2)
                return
        i = getattr(self, "_unstick_i", 0)
        self._unstick_i = i + 1
        k = keys[i % len(keys)]
        f = {"w": 1, "s": -1}.get(k, 0)
        s = {"d": 1, "a": -1}.get(k, 0)
        try:
            # ★★★ 2026-10-03（依 `_p15` 真机帧 `frame_00018`）：**脱困要含转身** ★★★
            #   画面实锤：角色**正面贴着一面墙**（面前全是护墙板，看不到房间）⇒
            #   按 W 直接撞墙、位移 0（`W=0px` 的真根源）。
            #   而旧脱困**只平移（WASD）** —— 贴着墙平移当然脱不开 ⇒ 先**转身面向开阔**。
            #   交替左右转（别一直往一边转，免得转进另一个死角）。
            turn_deg = float(getattr(self, "calib_unstick_turn_deg", 0.0) or 0.0)
            if turn_deg:
                _turn = getattr(motion, "turn_deg", None)
                if _turn is not None:
                    _turn(turn_deg if (i % 2 == 0) else -turn_deg)
            # ★★★★ 2026-10-03（用户拍板）：**主脱困 = 边走边跳（w + space）** ★★★★
            #   用户原话：「你可以加跳跃，边走边跳（w+space）这样脱困概率大很多」。
            #   为什么比平移强：**跳跃能越过低矮障碍/台阶/门槛** —— 贴墙时平移被挡死，
            #   跳一下往往就过去了（这正是"卡在刚进室内的那个房间"的形态）。
            #   ⚠️ `calib_unstick_jump=False` ⇒ 退回"平移脱困"（D006 回退）。
            if self.calib_unstick_jump:
                motion.move(forward=1, strafe=0, run=False)     # w 按住（走）
                self._tap_jump(ctx)                              # space（跳）
                act_desc = "w+space（走+跳）"
            else:
                motion.move(forward=f, strafe=s, run=False)      # 旧：平移
                act_desc = "平移 %s" % k
            if self.calib_unstick_hold_sec > 0:
                time.sleep(self.calib_unstick_hold_sec)   # 保持一会儿，真的挪开
            # ★★ **必须松键**（2026-10-03 自查）：`motion.move` 是**状态式**（设按键
            #   状态、不自动松），不松的话脱困键会**一直按着** ⇒ 后续标定的 P0/P1
            #   读数被"角色还在动"污染（量到的是脱困位移，不是标定探针位移）。
            motion.move(forward=0, strafe=0, run=False)
        except Exception as e:                                  # noqa: BLE001
            self._say("[室内路线] 脱困试步发键异常（忽略，不影响后续）：%s" % e)
            return
        self._say("[室内路线] 标定前**脱困试步**：%s + 转身%.0f°（第 %d 个候选）"
                  % (act_desc, turn_deg, (i % len(keys)) + 1))

    def _finish_calib(self, vec_w, vec_d, note):
        self._calib_done = True
        if vec_w:
            self._calib_blocked = False
            self._say("[室内路线] ✔ 室内方向标定生效：W=%s D=%s（%s）"
                      % (tuple(vec_w), tuple(vec_d), note))
        elif self.calib_reuse_entry_vector:
            # ★ 旧行为（D006 回退开关打开）：失败就沿用 EntryNode 的室外向量。
            #   ⚠️ 真机 `_p9` 证明这会**方向反**（室外向量进楼后不适用）。
            self._calib_blocked = False
            self._say("[室内路线] ⚠️ 室内标定未通过（%s）→ 沿用旧向量（可能方向仍反）"
                      % note)
        else:
            # ★ 新行为（用户拍板"绝不沿用室外向量"）：进楼后相机朝向已变，
            #   室外向量**结构性**不适用（`node_nav.py:170`：W = 相机前方，非地图固定轴）
            #   ⇒ 喂给 planner 必然走反（`_p9` 实测 vec_d 说左下、实际右下）。
            #   ⇒ 判"方向不明"，**停住不乱走**，交还上层重新定位。
            self._calib_blocked = True
            self._say("[室内路线] ⚠️ 室内标定未通过（%s）→ **不沿用室外向量**"
                      "（进楼后相机朝向已变，沿用必反）⇒ 判「方向不明」，停住不乱走"
                      % note)

    def _wp_block_add(self, pt):
        """把一个**走不到**的路点吸附目标拉黑（`wp_block_sec` 秒内同片直接跳过）。

        语义照抄 `core/nav.py::MapWalker.block`（同片 ±`wp_block_px` 合并刷新、
        惰性过期、上限淘汰最早过期）。`wp_block_sec=0`（D006）⇒ 不拉黑。
        ⚠️ **跨局保留**（reset 不清）：栏杆/楼层高差是**地图固有**——
           这一片这局走不到，下局大概率也走不到；上限 `wp_block_max` 自动淘汰。
        """
        if self.wp_block_sec <= 0 or pt is None:
            return False
        x, y = float(pt[0]), float(pt[1])
        until = time.time() + self.wp_block_sec
        for i, (bx, by, _t) in enumerate(self._wp_blocked):
            if math.hypot(bx - x, by - y) <= self.wp_block_px:
                self._wp_blocked[i] = (bx, by, until)
                return True
        if len(self._wp_blocked) >= self.wp_block_max:
            self._wp_blocked.sort(key=lambda r: r[2])
            self._wp_blocked.pop(0)
        self._wp_blocked.append((x, y, until))
        return True

    def _wp_block_hit(self, pt):
        """这个位置（附近 `wp_block_px` 内）是否在拉黑窗口内。"""
        if self.wp_block_sec <= 0 or pt is None or not self._wp_blocked:
            return False
        x, y = float(pt[0]), float(pt[1])
        now = time.time()
        for (bx, by, until) in self._wp_blocked:
            if until <= now:
                continue                      # 已过期（惰性清理）
            if math.hypot(bx - x, by - y) <= self.wp_block_px:
                return True
        return False

    def _unstick_probe(self, ctx, rd, cx, cy, tgt, clear):
        """卡住时的**试步解卡**：按候选键序逐个试步、用**实测位移**裁决。

        返回 `"unstuck"`（某候选真挪动了，键已停在该组合）或 `"exhausted"`
        （全部候选都不动 / 无法试）。**绝不返回猜测** —— 一切以复读位置为准。

        ⚠️ 为什么信实测不信 mask：卡住归因（`diag_stuck_attribution.py`）显示
           36% 的卡住发生在"mask 说能走"的地方 ⇒ mask 在 relative 口径下
           分不开"未探明走廊/墙"。而**位移**是世界给的硬信号（EntryNode 的
           绕障试步已真机验证：`d 移动 38px → 回到走位`）。
        ⚠️ 试步会阻塞主循环（每候选 `unstick_step_sec` 秒），有界：
           最多 `unstick_max_try` 个候选。全部失败 ⇒ 调用方走跳点老路。
        ⚠️ 试步用 `motion.move`（长按键模型）+ 同拍 sleep + 重读 —— 与
           `EntryNode._escape_tick` 的"pulse → 下拍复读"同型，只是收进单拍内完成，
           免去跨拍状态机的复杂度（拍间隔不稳，单拍内闭环更可复现）。
        """
        from .node_nav import escape_candidates
        walker = getattr(ctx, "_route_walker", None) or getattr(ctx, "entry_walker", None)
        motion = getattr(ctx, "motion", None)
        if motion is None:
            return "exhausted"
        toward = (float(tgt[0]) - float(cx), float(tgt[1]) - float(cy))
        cur_keys = sorted(getattr(ctx, "_route_held", set()) or [])
        cands = escape_candidates(getattr(walker, "vec_w", None),
                                  getattr(walker, "vec_d", None),
                                  cur_keys, toward, backing=True)
        if not cands:
            return "exhausted"
        p0 = (float(cx), float(cy))
        _d0 = math.hypot(tgt[0] - p0[0], tgt[1] - p0[1])   # ★ 起点到目标的余距（循环外算一次）
        best = 0.0
        best_keys = None
        best_score = None          # ★ (是否真进展, 朝目标进展, 位移) 三元比较
        best_prog = 0.0            # ★ 所选候选的朝目标进展（px）
        for keys in cands[: max(1, int(self.unstick_max_try))]:
            fw = 1 if "w" in keys else (-1 if "s" in keys else 0)
            st_ = 1 if "d" in keys else (-1 if "a" in keys else 0)
            try:
                motion.move(forward=fw, strafe=st_, run=False)
            except Exception as exc:                        # noqa: BLE001
                self._say("[室内路线] 试步按键失败：%s: %s" % (type(exc).__name__, exc))
                return "exhausted"
            if self.unstick_step_sec > 0:
                time.sleep(self.unstick_step_sec)
            try:
                ctx.grab()
                d2 = rd.read(getattr(ctx, "frame", None)) or {}
            except Exception:                               # noqa: BLE001
                continue
            pl = d2.get("player")
            if not pl:
                continue
            p1 = (float(pl["center"][0]), float(pl["center"][1]))
            mv = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            # ★★★★★ 2026-10-04 晚班·续三：**选键看「朝目标进展」，不只看位移大小** ★★★★★
            #   真机实锤（`logs/_z1.log` 点 84 **循环 9 分钟**）：走位把余距 249→197px，
            #   卡住后试步「d 移动 23px」却把角色挪到 (1093,693)、**余距回到 238px（更远）**
            #   ⇒ 旧裁决 `if mv > best` 选**位移最大**的候选，`d` 挪得最多但**是往回走**。
            #   ⇒ 改成先看 **`prog` = 余距减少**（朝目标进展），只有所有候选都倒退时
            #      才退回"挪得最多"（至少先离开卡点）。
            _d1 = math.hypot(tgt[0] - p1[0], tgt[1] - p1[1])
            prog = _d0 - _d1            # >0 = 朝目标前进，<0 = 倒退
            _score = (1 if prog > 0.5 else 0, prog, mv)   # 优先真进展，其次挪动幅度
            if best_score is None or _score > best_score:
                best_score, best_keys = _score, list(keys)
                best, best_prog = mv, prog
            if mv >= self.unstick_moved_px and prog > 0.5:
                break                    # 既挪动又朝目标 ⇒ 不用再试
        if best >= self.unstick_moved_px:
            self._no_move = 0
            self._frozen_t0 = None
            self._wp_t0 = None
            self._detour_target = None
            _verdict = "朝目标 +%.0fpx" % best_prog if best_prog > 0 else "挪开 %.0fpx（朝向倒退 %.0fpx）" % (best, -best_prog)
            self._say("[室内路线] 点 %d/%d 卡住 → **试步解卡奏效**（%s 移动 %.0fpx，%s）"
                      "→ 回到走位"
                      % (self.idx + 1, len(self.wps), "+".join(best_keys or []), best, _verdict))
            return "unstuck"
        # ★★★★★ 2026-10-04 晚班·续四：**真死角要转身**（平移出不去）★★★★★
        #   平移候选全试完仍 0px ⇒ 角色**面向墙**（`escape_candidates` 只给平移键）。
        #   ⇒ **转身再走**（面向墙时转身才走得动）。成功即解卡，失败才跳点。
        #   ⚠️ 脱困时**地图已关** ⇒ 不违反「打开地图时不能移动视角」红线。
        if self.unstick_turn_deg:
            _turn = getattr(motion, "turn_deg", None)
            if _turn is not None:
                try:
                    _turn(float(self.unstick_turn_deg))
                    # ★★ 2026-10-04 晚班·续四：转身后**等稳定**再走 ★★
                    #   真机实锤（`logs/_w3.log`）：转身后立即读位移 = **353px**
                    #   （2.0s ⇒ 176px/s，远超室内 7~10.4px/s）—— 不是真走了那么远，
                    #   是**转身过程读数不稳**（视角/地图重绘未完，或视图被重置回 myloc
                    #   导致玩家标记钉死跳变）。⇒ 先等一拍再走，位移才可信。
                    if self.unstick_step_sec > 0:
                        time.sleep(min(0.5, float(self.unstick_step_sec)))
                    motion.move(forward=1, strafe=0, run=False)      # 转身后朝前走
                    # ★★ 2026-10-04 晚班·续五：转身脱困走**短步** ★★
                    #   真机实锤（`logs/_w4.log` 点 84 **每 30s 循环**）：
                    #     转身脱困（挪开 51px、**倒退 44px**）→ 试步解卡（朝目标 +23px）
                    #     ⇒ 净效果 **-21px**（倒退）—— 转 180° 后**背对目标**走 2.0s 太远。
                    #   ⇒ 转身脱困的目的只是**离开卡点**（不是走到目标）⇒ 走**短步**够脱困即可，
                    #     剩下的交给走位（会重新规划朝目标）。
                    if self.unstick_step_sec > 0:
                        time.sleep(min(0.5, float(self.unstick_step_sec)))
                    motion.move(forward=0, strafe=0, run=False)
                    # ★ 复读两次取**稳定值**（一次可能仍是转身余波）
                    _p3 = None
                    for _ in range(2):
                        ctx.grab()
                        _d3 = rd.read(getattr(ctx, "frame", None)) or {}
                        _pl3 = _d3.get("player")
                        if _pl3:
                            _p3 = (float(_pl3["center"][0]), float(_pl3["center"][1]))
                        time.sleep(0.2)
                    if _p3:
                        _mv3 = math.hypot(_p3[0] - p0[0], _p3[1] - p0[1])
                        _prog3 = _d0 - math.hypot(tgt[0] - _p3[0], tgt[1] - _p3[1])
                        # ★★★ 2026-10-05 凌晨：**倒退太多 ⇒ 判失败（跳点）** ★★★
                        #   真机实锤（`logs/_x2.log` 点 84 **循环不跳**）：
                        #     转身脱困（挪开 52px、**倒退 47px**）→ 试步解卡（+23px）→ 又卡
                        #   ⇒ 脱困「奏效」只看 `mv >= moved_px`，**倒退也算奏效** ⇒ 永远不跳点
                        #   ⇒ 路线卡在 84（比逐点跳的 105 还差）。
                        #   ⚠️ 与试步选键（`24cef74`）**同型教训**：只看位移不看**朝向进展**。
                        #   ⇒ 倒退超过 `3×moved_px` 就别算脱困（跳点更划算）。
                        _max_regress = 3.0 * float(self.unstick_moved_px)
                        if (_mv3 >= self.unstick_moved_px
                                and _prog3 > -_max_regress):
                            self._no_move = 0
                            self._frozen_t0 = None
                            self._wp_t0 = None
                            self._detour_target = None
                            self._say("[室内路线] 点 %d/%d 卡住 → **转身脱困奏效**"
                                      "（转 %.0f° + w 移动 %.0fpx，%s）→ 回到走位"
                                      % (self.idx + 1, len(self.wps),
                                         float(self.unstick_turn_deg), _mv3,
                                         ("朝目标 +%.0fpx" % _prog3) if _prog3 > 0
                                         else "挪开（朝向倒退 %.0fpx）" % (-_prog3)))
                            return "unstuck"
                except Exception as _e3:                      # noqa: BLE001
                    self._say("[室内路线] 转身脱困异常（忽略）：%s" % _e3)
        self._say("[室内路线] 点 %d/%d 试步 %d 个候选均未动（最大 %.0fpx）→ 跳点"
                  % (self.idx + 1, len(self.wps),
                     min(len(cands), int(self.unstick_max_try)), best))
        return "exhausted"

    def _switch_to_fullview(self, ctx, act, use_tilde=False):
        """**点一次「全览」按钮**，把地图切到与路点同口径的视图。返回 True = 已发出点击。

        `use_tilde=True`（_s21 升级路径）：先按 ~ 呼出鼠标再 tap —— 无鼠标模式下
        IPC tap 被吞（用户 21:27 点破；_s19 结算页、_s21 全览按钮两处实锤）。
        ~ 是 **toggle**：调用方只在"裸 tap 已确认失败"后升级用它，防翻转。
        ★★★★ 为什么必须切（C 班真机抓帧实锤，证据链见 `__init__` 注释块）：
          路点 153 点是**全览口径**（固定画布、绝对坐标）；而真机室内开图默认
          是「我的位置」= **相机跟随滚动视图** —— 205 帧里玩家标记 115 帧恒为
          `(1086,540)`（角色明明在走）⇒ 两套坐标系的 `(目标 − 玩家)` 没有意义。

        ★★★★ 2026-10-02（真因 B）**为什么可以无条件点**：「点全览」是**幂等**的
          —— 真机在全览态下点它，帧与点前**逐像素完全相同**（`logs/viewfix4/`：
          `cyc_01_全览图标.png` vs `00_initial.png`，面板 diff **0.00**）。
          ⇒ 即使判据假阳、本来就在全览，点一下也**没有副作用**（只花 `view_switch_wait`）。
          这正是"不再依赖 `view()`"的底气（`view()` 在缩小态会假阳，见 `__init__`）。
          ⚠️ 这条前提**改变了就得改回条件判定**（有回归钉子盯着本 docstring）。

        ★★★★ 2026-10-20 晚（_s34 复盘）**幂等前提已被实锤动摇**：全览按钮点击
          实为 **toggle**（myloc⇄fullview；21:32:54 生效后玩家标记脱离钉位持续
          游走 + pin gate 误判后的乱重切把视图来回切）。而 10-02 的"全览态点击
          帧不变"更可能是**点击被按钮冷却吞掉**（见下 view_switch_gap）——
          "幂等"从未被证明，只是"无效"被误读。补救：tap 前强制距上次点击
          ≥ `view_switch_gap`（默认 2.5s，D006 可回退）；条件判定待 s35 验证。

        纪律：
          · 动作走 `act` 的 READY 闸（用 `nav_map`，与 `nav.py` 切视图**同闸**
            —— 同类"图上纯 UI 动作"复用同一权限）；
          · **有界**：重试上限由调用方把守（`_view_try < view_switch_max_try`），
            本方法不自我重试、不循环；
          · 点击后必须**等画面重绘**，本拍读数已作废 ⇒ 调用方收到 True 必须
            `return True`（本拍占用，下一拍重读）；
          · 未配置按钮坐标 / 无 act 通道 ⇒ 不点（沿用旧行为），诚实记日志。
        """
        btn = (getattr(config, "MAP_UI", {}) or {}).get("fullview") or ()
        if len(btn) != 2:
            self._say("[室内路线] ⚠️ 未配置「全览」按钮坐标（config.MAP_UI['fullview']）"
                      "→ 无法自动切视图，沿用当前读数走")
            return False
        if act is None or getattr(ctx, "inp", None) is None:
            self._say("[室内路线] ⚠️ 无 act/输入通道 → 无法切视图，沿用当前读数走")
            return False
        try:
            from tasks.states import READY
            ready = bool(READY.get("nav_map", True))
        except Exception:
            ready = True
        ix, iy = int(btn[0]), int(btn[1])
        # ★ 冷却间隔（_s34 冷却假说）：距上次「全览」点击不足 view_switch_gap
        #   先补足再点——密集重试疑似全被按钮冷却吞掉（_s33 十九连败的形态）。
        if self.view_switch_gap > 0 and self._last_viewbtn_t is not None:
            more = self.view_switch_gap - (time.monotonic() - self._last_viewbtn_t)
            if more > 0:
                self._say("[室内路线] 距上次「全览」点击不足 %.1fs → 补等 %.1fs"
                          "（防按钮冷却吞点击）" % (self.view_switch_gap, more))
                time.sleep(more)
        self._last_viewbtn_t = time.monotonic()
        if use_tilde:
            # ★ 无鼠标模式：~ 呼出鼠标（toggle；调用方保证只在裸 tap 失败后升级）。
            #   ready 传 True：~ 是全局键盘键，不依赖地图状态（同 F/G 的待遇）。
            act(ctx, "室内路线：~ 呼出鼠标（无鼠标模式 tap 被吞，用户 21:27 点破）",
                True, ctx.inp.key_tap, "~")
            if self.view_switch_wait > 0:
                time.sleep(self.view_switch_wait * 0.5)
        act(ctx, "室内路线：切『全览』视图（第 %d/%d 次）"
            % (self._view_try, self.view_switch_max_try),
            ready, ctx.inp.tap, ix, iy)
        if self.view_switch_wait > 0:
            time.sleep(self.view_switch_wait)
        try:
            ctx.grab()
        except Exception:
            pass
        self._switched = True
        # ★ 脏标记已处理 ⇒ 清掉。**必须在这里清**（而不是调用方）：
        #   否则"点了但没生效"会让它**每拍**都点一次，把重试上限瞬间烧光。
        #   真正的兜底是 `view_switch_max_try` —— 脏标记只负责"多给一次机会"。
        self._view_dirty = False
        self._say("[室内路线] 已点「全览」(%d,%d) → 等重绘后重读"
                  "（**本拍读数作废**，旧视图坐标系不可用）" % (ix, iy))
        return True

    # ---------------- 主入口 ----------------
    def _viewbtn_diag(self, ctx):
        """★★ Bug A 真机取证矩阵 v2（实验开关 `viewbtn_diag_on`，每局至多一次）。

        v1（_s34）结论：8 步全部 btn±60px 零变化 = 无一命中按钮；但同日生产
        路径 21:32:54 的同坐标点击**生效了**（玩家标记脱离钉位持续游走 +
        view=fullview 稳定 + toggle 行为）⇒ 坐标/通道都没错，差异只剩**点击
        节奏**：生效案例（21:32:02 标定第1击、21:32:54 生产第1击）前都有
        ≥2s 无点击窗口，无效案例（v1 步间 1~1.5s、_s33 十九连败每 1~1.5s
        重试）全是密集连打 ⇒ **冷却假说**：全览按钮有 ~2s 点击冷却，冷却窗
        内的点击被静默吞掉（10-02 的"全览态点击幂等"也是同一误读）。

        v2 验证法：每步 tap 前**冷等 3.0s**（清空假想冷却窗），tap 后等 2.5s
        抓帧；任一步 btn 区 diff 显著 = 生效 = 假说证实（**立即终止**，防后续
        步骤把 toggle 切回 myloc）。3s 冷等下仍全零 → 再测 hitbox 偏移点
        （图标下沿/文字中心）。每步日志带"距上次 tap X.Xs"。

        ⚠️ 纪律偏差声明：矩阵直发 `ctx.inp`（**不走 act 闸**）——act 的 quota/
        READY 拦截会让矩阵缺步、对照失效；补偿 = 实验开关默认关（D006）+
        每局至多一次 + 动作全为纯 UI 点击（全览按钮），无游戏内行为。
        取证轮回 False。
        """
        try:
            import cv2
            import numpy as np
        except Exception as e:                    # noqa: BLE001
            self._say("[室内路线] 视图取证矩阵缺 cv2/numpy（跳过）：%s" % e)
            return
        inp = getattr(ctx, "inp", None)
        if inp is None:
            return
        out_dir = os.path.join(_ROOT, "logs", "_s35_diag")
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception:                         # noqa: BLE001
            out_dir = None
        btn = (getattr(config, "MAP_UI", {}) or {}).get("fullview") or (1656, 975)
        ix, iy = int(btn[0]), int(btn[1])
        self._say("[室内路线] ★视图取证矩阵 v2 开始（冷却假说：每步 tap 前冷等 3s，~45s）")

        def _shot(tag):
            img = None
            try:
                r = ctx.grab()
                img = r if (r is not None and hasattr(r, "shape")) \
                    else getattr(ctx, "frame", None)
            except Exception:                     # noqa: BLE001
                pass
            if img is not None and out_dir:
                try:
                    cv2.imencode(".png", img)[1].tofile(
                        os.path.join(out_dir, "%s.png" % tag))
                except Exception:                 # noqa: BLE001
                    pass
            if img is None:
                return None
            if img.ndim == 2:                     # 测试注入的 2D 灰图直取
                return img.astype(np.int16)
            return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.int16)

        def _diff(a, b):
            if a is None or b is None:
                return None
            d = np.abs(a - b)
            return (float(d[iy - 60:iy + 60, ix - 60:ix + 60].mean()),
                    int((d > 12).sum()))

        def _cooldown(sec=3.0):
            """冷等（清空假想冷却窗），返回距上次 tap 的实际秒数（日志用）。"""
            if self._last_viewbtn_t is None:
                time.sleep(sec)
                return float(sec)
            since = time.monotonic() - self._last_viewbtn_t
            time.sleep(max(0.0, sec - since))
            return max(since, sec)

        _shot("v2_d00_base")
        hit_step = None
        # (标签, 点击点, 序号, tap 后等待秒)——④⑤ 是 hitbox 偏移备选点。
        steps = (
            ("② 冷等3s→单击图标", (ix, iy), 1, 2.5),
            ("③ 冷等3s→复测单击", (ix, iy), 2, 2.5),
            ("④ 冷等3s→图标下沿", (ix, iy + 35), 3, 2.5),
            ("⑤ 冷等3s→文字中心", (ix, iy + 58), 4, 2.5),
            ("⑥ 冷等3s→长重绘等待", (ix, iy), 5, 4.0),
        )
        for tag, (tx, ty), seq, post_wait in steps:
            since = _cooldown()
            pre = _shot("v2_d%02d_pre" % seq)
            try:
                inp.tap(tx, ty)
            except Exception as e:                # noqa: BLE001
                self._say("[室内路线] 取证步骤 %s 发键异常（继续）：%s" % (tag, e))
            self._last_viewbtn_t = time.monotonic()
            time.sleep(post_wait)
            post = _shot("v2_d%02d_post" % seq)
            r = _diff(pre, post)
            if r is None:
                self._say("[室内路线][视图取证v2] %s（距上次tap %.1fs）帧不可用"
                          % (tag, since))
                continue
            bmean, px = r
            hit = bmean > 2.0 and px > 2000
            self._say("[室内路线][视图取证v2] %s（距上次tap %.1fs）btn %.2f / px %d%s"
                      % (tag, since, bmean, px, " → **生效**" if hit else ""))
            if hit:
                hit_step = tag
                break
        if hit_step:
            self._say("[室内路线] ★矩阵 v2 判读：%s 生效 ⇒ **冷却假说证实**"
                      "（全览按钮 ~2s 点击冷却；生产已加 view_switch_gap=%.1fs）"
                      % (hit_step, self.view_switch_gap))
        else:
            self._say("[室内路线] ★矩阵 v2 判读：5 步全零 ⇒ 冷却假说**不成立**"
                      "（3s 冷等下仍吞点击）→ 下一步查 hitbox 几何 / 换输入后端")

    def _probe_motion(self, ctx):
        """给 ctx.motion 套位移探针（**幂等**，已包装不重复套）。包装失败静默——
        探针拿不到只是层2 失去 moving 证据（判据退回"不许猜"），不能拖垮 tick。"""
        if self._pin_gate is None:
            return
        m = getattr(ctx, "motion", None)
        if m is None or getattr(m, "_route_probe", False):
            return
        try:
            ctx.motion = _MotionProbe(m)
        except Exception:                    # noqa: BLE001
            pass

    def _recently_moved(self, ctx, sec=1.5):
        """近期（默认 1.5s）是否发过**非零位移指令**（ViewPinGate 的 moving 语义）。"""
        m = getattr(ctx, "motion", None)
        t = getattr(m, "last_move_t", None)
        return bool(t) and (time.monotonic() - t) <= sec

    def tick(self, ctx, now, act):
        """一拍室内路线导航。返回 True = 本拍被占用（调用方 return None）。"""
        if not self.enabled or not self.wps:
            return False
        # ★ 需要 `motion` 层（真机路径）。桩/老工具（motion=None）**直接不接管** ——
        #   否则会推进到需要 motion 的分支把既有测试带崩（本班踩过）。
        if getattr(ctx, "motion", None) is None:
            return False
        self._probe_motion(ctx)      # ★ ViewPinGate 层2 的 moving 证据源（幂等包装）
        # 只在"没线没怪"的探索阶段走路线：有指引线/怪时交给上层逻辑
        #   ⚠️ `perceive()` 的返回**既可能是 dict，也可能是对象**（selftest 的
        #      `_StubPercept` 就是对象）⇒ 两种形态都要读得动，别假定 dict。
        try:
            p = ctx.perceive()
        except Exception:
            return False

        def _get(obj, key, default=None):
            if obj is None:
                return default
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        if _get(p, "guide") or _get(_get(p, "radar", {}) or {}, "threats"):
            return False

        # ★★★ 2026-10-02（**方向反了的正解**）：**进室内后重新标定一次**。
        #   为什么必须：`EntryNode` 的标定发生在**刚出准备房间**（地图是**室外图**），
        #   而室内开的是**室内图** —— 若两图的视图朝向/坐标系不同，室外向量在室内
        #   **方向就是反的**（真机 route6/7 实测：`plan_keys` 给 `['s','d']` 是对的，
        #   但角色朝**远离目标**方向走，余距 211→249px 越来越大）。
        #   做法 = 复用 `EntryNode` 那套**三拍标定**的极简版（读 P0 → 按 W → 读 P1 →
        #   按 D → 读 P2 → `resolve_vectors`），**全自动、不需要用户**。
        #   ⚠️ 2026-10-03 起**不再"沿用旧向量往下走"**（用户拍板）：室外向量进楼后
        #      结构性不适用，沿用必反（`_p9` 实测）。失败 ⇒ 判"方向不明"并停住。
        #   ⚠️ **可回退**：`config.INDOOR_ROUTE["calib"]=False` ⇒ 跳过本段（旧行为）；
        #      `calib_reuse_entry_vector=True` ⇒ 回到"失败就沿用"的旧行为。
        if self.calib_enabled and not self._calib_done:
            # ★ 重试前的等待：给地图重绘 / 玩家标记跟手留时间
            #   （`_p9` 的两次失败都撞在重绘滞后上，4 秒内连试 2 次太急）。
            if now < getattr(self, "_calib_next_t", 0.0):
                return True
            if self._calib_tick(ctx, now, act):
                return True
        # ★ 标定彻底失败且不许沿用 ⇒ **方向不明，停住不乱走**，交还上层重新定位。
        #   为什么不是"照样走"：`_p9` 证明沿用室外向量会**走反**（点 1~14 全卡住跳过），
        #   乱走比不走更糟 —— 上层（Explore）拿到控制权后会重开图/重决策。
        if self.calib_enabled and getattr(self, "_calib_blocked", False):
            return False

        # ★★★★ 2026-10-02 P0-2：**连续跳过超限 ⇒ 冷却期不接管**（见 `_skipped`）。
        #   冷却的意义：把控制权真的让给上层（它会重新定位/重开图/重决策），
        #   而不是"交还一拍又立刻抢回来"（那样等于没让权）。
        if self._skip_until and now < self._skip_until:
            return False
        if self._skip_until:
            self._skip_until = 0.0
            self._say("[室内路线] 冷却结束 → 从点 %d/%d 继续" % (self.idx + 1, len(self.wps)))

        from . import nav as _nav
        from . import indoormap as _imap

        # 取当前路点
        if self.idx >= len(self.wps):
            if not self.loop:
                return False
            self.idx = 0
            self.done_rounds += 1
            self._say("[室内路线] ★ 已绕完一整圈（第 %d 圈）→ 从头再来"
                      % self.done_rounds)
        # ★★★ 2026-10-02（**离线推演定论**，见 `tools/simulate_indoor_route.py`）：
        #   实测数据：路点间距**中位 21px**（153 点、总长 2735px），
        #   而每步脉冲走 **~39px** ⇒ **一步跨过 2.2 个路点**。
        #   又：`MapWalker.plan` 在**标定后**走 `plan_keys` —— 它**刻意不设死区**
        #   （误差非零就按键）。两者叠加 ⇒ 目标一步落到身后 ⇒ 下一拍反向 ⇒
        #   **方向来回翻、净位移≈0** ⇒ 真机表现正是 `走位=停` + 反复 `d ↔ d+s`。
        #   ⇒ **前瞻（pure pursuit）**：目标始终取**前方第 `lookahead` 个点**
        #     （默认 4 个 ≈ 72px > 39px 步长），保证目标总在步长之外 ⇒ 不横跳。
        #   `lookahead=1` ⇒ 退化成"逐个点"（旧行为，D006）。
        la = max(1, int(self.lookahead))
        tgt_i = min(self.idx + la - 1, len(self.wps) - 1)
        tgt = self.wps[tgt_i]

        # ---- ★★★ 2026-10-03 凌晨（Q 班）：**绕障覆盖** ----
        #   卡住时挑的**绕行点**在 `detour_sec` 内**替代**路点作为走位目标
        #   （绕行点不是路点 ⇒ 绕障期间**不许**推进 idx —— 见到达分支的守卫）。
        #   真机实锤（`logs/_p2.stdout.log`，76 次卡住）：**每个路点卡 1 次**
        #   （点 1~72 各一次，无集中热点）⇒ 不是"某处有物理障碍"，而是
        #   **系统性每点一卡**；且每次卡住的代价链 =
        #     卡住 → 跳点 → `release()`（松键+**关图**）→ 重开图 → 切全览 ≈ **5~8s**
        #   ⇒ 72 个点把 15 分钟一局的大半耗在"跳点开销"上（余距中位 304px = idx
        #      跳得比人走得快）。
        #   ⇒ 先**绕**：绕成了就不跳点（同一个点继续去）；绕不动（有界）才跳。
        detour_active = False
        if self._detour_target is not None:
            if now < self._detour_until:
                tgt = self._detour_target
                detour_active = True
            else:
                self._detour_target = None
                self._say("[室内路线] 绕障结束 → 回到路点 %d/%d" % (self.idx + 1, len(self.wps)))

        # ---- ★ 门 F 后的稳定帧雕像识别（2026-10-20 下午·_s28 实锤）----
        #   门 F 拍里 release 后 0.35s 识别**仍被 hud_present=False 挡**（关图动画
        #   没走完）⇒ 挪到**下一拍开图前**：距 release 已 ~2s，画面必稳。
        #   此刻地图关着 = 识别的唯一合法时机（hud_present=True）。
        if self._statue_recheck_pending:
            self._statue_recheck_pending = False
            try:
                ctx.grab()
                if self._check_statue(ctx, act):
                    return True          # 绿4 命中：雕像交互占用本拍
            except Exception as e:       # noqa: BLE001
                self._say("[室内路线] 稳定帧雕像识别异常（忽略）：%s" % e)

        # ---- 开图读玩家（复用 node_nav 的闭环机制）----
        #   ★★ 2026-10-02 自查修：**地图跨拍保持开着**（不每拍关开）。
        #     本游戏"地图开着才能按 WASD 位移"（已实测），且每次开关图 ~1s
        #     —— 153 点若每拍关开，整局时间全耗在开关图上。
        #     只有"让位/收尾"才关（`release()`）。
        if not self._map_open:
            if not _nav.open_map(ctx, act, log=self.log):
                self._say("[室内路线] 开图失败 → 本拍退回上层逻辑")
                return False
            self._map_open = True
            self._note_map_reopened()      # ★ 视图可能被重置 ⇒ 待重切 + 重置预算
            if self.open_wait > 0:
                time.sleep(self.open_wait)
        ctx.grab()
        rd = getattr(_nav, "_READER", None)
        if rd is None:
            from .hud import MapReader
            rd = MapReader()
        try:
            d = rd.read(getattr(ctx, "frame", None)) or {}
        except Exception as e:                              # noqa: BLE001
            self.release(ctx, act)
            self._say("[室内路线] 地图读取异常：%s" % e)
            return False
        pl = d.get("player")
        if not pl:
            self.miss += 1
            # ★★★★ 2026-10-19 深夜（_s20 实锤；_s14 同症）：**读不到玩家先怀疑视图被切走** ★★★★
            #   现场：点 152 门F后视图落在「我的位置」小地图（帧 frame_00150：玩家标记
            #   肉眼可见 (1381,540)），但本模块按 fullview 口径找 ⇒ pl=None ⇒
            #   **永远走不到下面的视图核查段**（那段在读到玩家之后）⇒
            #   「连续4拍读不到玩家→盲扫」死循环 8 分钟到局末（_s14 同型报废）。
            #   ⇒ 达到放弃阈值时，先试一次「点全览」强切：点全览**幂等**（同
            #      `_view_dirty` 的理由，_switch_to_fullview docstring），
            #      点了就作废本拍重读；点不了/已试过才走放弃老路。
            #      玩家重新读到 ⇒ `_miss_view_fix` 复位（下次再丢还能救）。
            #   ⚠️ **可回退**（D006）：`view_switch=False` ⇒ 恒走旧行为。
            #   ★★★★ 2026-10-20 凌晨（_s21 实锤·第二次迭代）：
            #     _s21 现场：门F后 nav 的「开地图(定位)」与本模块互殴（同用 g 键），
            #     视图落进**中间缩放档**（滑条中位；MapReader 两条金盘面积带都
            #     不命中 ⇒ view=None、player=None，玩家标记肉眼可见 (1085,540)）；
            #     强切 tap (1656,975) **没生效** —— 无鼠标模式（用户 21:27 点破：
            #     tap 被吞，按 ~ 呼出鼠标才行；结算页 _s19 同款）。
            #     且放弃路径不复位 `_miss_view_fix` ⇒ 强切机会一次烧光 ⇒
            #     「放弃→盲扫→重开图→又读不到」**无限循环**（00:00:33 起刷屏 4 分钟）。
            #   ⇒ 两刀修复：
            #     ① **放弃路径复位 `_miss_view_fix` + 升级 `_miss_tilde`**——
            #        放弃 = 一轮 miss 周期结束，强切机会必须回来；且已证明裸 tap
            #        没用 ⇒ 下一轮强切升级成「~ 呼鼠标 → 再 tap」。
            #     ② `_switch_to_fullview(use_tilde=True)`：先 `key_tap("~")` 再 tap。
            #        ~ 是 **toggle**：本局默认鼠标隐藏（tap 失败已证明），~ 后呼出；
            #        若此前已被呼出，~ 会收起 → tap 又失效 → 下轮放弃再复位再试，
            #        每步有界、最多 3s 一轮，可自愈。
            if (self.expect_view and self.view_switch
                    and self.miss >= self.max_miss and not self._miss_view_fix):
                self._miss_view_fix = True
                self._say("[室内路线] 连续 %d 拍读不到玩家（view=%s）→ 先怀疑**视图被切走**："
                          "点「全览」强切%s" % (self.miss, d.get("view"),
                                              "（~ 先呼鼠标）" if self._miss_tilde else ""))
                if self._switch_to_fullview(ctx, act, use_tilde=self._miss_tilde):
                    return True
            if self.miss >= self.max_miss:
                self.miss = 0
                # 连续读不到玩家 ⇒ 交还控制权（关图松键），让上层逻辑接手
                self.release(ctx, act)
                self._say("[室内路线] 连续 %d 拍读不到玩家 → 本轮放弃，退回盲扫"
                          % self.max_miss)
                # ★ 修复①：强切机会复位 + 升级 ~ 呼鼠标（否则 _s21 无限循环）
                self._miss_view_fix = False
                self._miss_tilde = True
            return False
        self.miss = 0
        self._miss_view_fix = False     # ★ 读到了 ⇒ 强切机会复位（下次再丢还能救）
        # ---- ★★★★ 视图假阳复核（钉死 vs 游走，_s33 双 bug）----
        #   view() 面积带在「myloc 继承全览缩小倍率」时假阳报 fullview（hud
        #   MAP_PLAYER_BANDS 2026-10-02 记账）：myloc 读数钉 (1086,539/540)，
        #   喂给全览路点 = 跨坐标系走位 + 门扫描 Δ 全错（_s33 盲 F 7 次 0 开）。
        #   单帧 UI 锚已证伪（两视图 UI 外壳同布局：导航提示条/缩放滑杆/右下
        #   按钮全都有）⇒ 跨帧语义复核（hud.ViewPinGate）：盘心钉在特征位 ±8px
        #   （层1）或拍间位移 ≤10px 连续 ≥3 拍（层2）⇒ 当拍 view 修正为 myloc
        #   ⇒ 下面既有切全览路径与门扫描 gate 自动联动。
        #   误伤面：真 fullview 静止在钉位投影点 ⇒ 幂等重切一次图，无实质代价。
        #   ⚠️ **可回退**（D006）：`view_pin_gate=False` ⇒ 不复核（假阳旧行为）。
        if (self._pin_gate is not None and isinstance(pl, dict)
                and pl.get("center")):
            _pin_view = self._pin_gate.observe(
                pl["center"], moving=self._recently_moved(ctx))
            if _pin_view == "myloc" and d.get("view") == self.expect_view:
                d = dict(d)
                d["view"] = "myloc"
                if not self._pin_warned:
                    self._pin_warned = True
                    self._say("[室内路线] ⚠️ view() 报 %s 但盘心**钉死在 myloc "
                              "特征位/静止窗**（跟随视图假阳，_s33 同款）→ "
                              "按 myloc 处置：重切全览、拒绝本坐标系判读"
                              % self.expect_view)
        # ★★★★★ 2026-10-22 夜班（**只记账、不改行为**的观察计数器）：
        #   本班在 `HANDOFF ⑰/⑱` 量化出"视图假阳污染无处不在"，但**从来没有过
        #   一句直接计数**：到底每局有多少拍是"盘心落在钉位、却仍被当合法坐标
        #   用于走位"？没有这个数，就既无法判断"视图假阳修法"值多少精力，
        #   也无法验证修好之后是否真的降下来。
        #   ⇒ 这里只做三件事：命中就 +1、每 20 次记一行、计数留在实例上可读。
        #   ⚠️ 绝不改判定、绝不 return、绝不动 view（与上面 ViewPinGate 的处置互不干扰）。
        #   ⚠️ **可回退**（D006）：`view_pin_observe=False` ⇒ 连计数都不做。
        if (self.view_pin_observe and isinstance(pl, dict) and pl.get("center")):
            _ox = float(pl["center"][0])
            _oy = float(pl["center"][1])
            _odx = _ox - float(self.view_pin_xy[0])
            _ody = _oy - float(self.view_pin_xy[1])
            if _odx * _odx + _ody * _ody <= self.view_pin_radius_px ** 2:
                self._pin_observe_n += 1
                if self.log and (self._pin_observe_n == 1
                                 or self._pin_observe_n % 20 == 0):
                    self._say("[室内路线][观察] 钉位读数被放行 **%d** 次"
                              "（盘心(%.0f,%.0f)，距钉位 %.1fpx，view 报 %s）"
                              "—— 仅计数，不改变任何判定"
                              % (self._pin_observe_n, _ox, _oy,
                                 (_odx * _odx + _ody * _ody) ** 0.5,
                                 d.get("view")))
        # ★★★★★ 2026-10-22 夜班（_s46/_s48 实锤）：**视图口径盲区（只取证，不改行为）**。
        #   本班逐行核对 _s48 的 24 次进点首拍（子代理独立复核，零例外）：
        #     · 「点全览**第 1 次**」后 ≤2s 读到的首拍 = **固定标示位 (1086,539/540)±1**；
        #     · 「点全览**第 2 次**后」或「等 ≥12s」读到的才是真实帧；
        #     · 那些假读数算出的余距**逐个可精确复现** = |目标 − (1086,539)|
        #       （点 32→164、点 52→146、点 73→187… 全在 0.5px 内），而玩家真实
        #       位置下余距应在 300~450px ⇒ **系统性低估 150~240px**。
        #   ⇒ 机制判读：全览按钮是 **toggle**（与 _s34 补丁一致），第 1 次点击把
        #     本来就在 fullview 的视图**翻成了 myloc**。ViewPinGate 的两层判据都
        #     要求 `moving=True`，而"刚切完视图那一拍"恰好没有位移指令 ⇒ 门不表态
        #     ⇒ 钉死位读数被当合法坐标喂进路点比较。
        #   ⚠️⚠️ **本班未改这条链路**（理由，别当成遗漏）：
        #     ① 它是**关键路径**（视图口径决定一切坐标判读），夜间只量化不重构
        #        （skill §7 同源纪律）；
        #     ② 试过的"钉位读数硬拒绝"当场带崩 **6 个既有测试**，其中
        #        `test_reopen_forces_switch_even_when_view_reads_fullview` 保护的
        #        正是「重开必切一次」这条**既有结论** —— 本班数据与它直接冲突，
        #        属于需要用户裁决的分歧，不许擅自推翻；
        #     ③ 离线无法确认"第 1 次点击到底生效没有"（要真机帧对比）。
        #   ⇒ 证据与修法建议已写入 HANDOFF 的「等用户决策清单」（含一段可回退的
        #     `view_pin_reject_reading` 实现草案，本班试过并回退，见 HANDOFF）。

        if d.get("view") == self.expect_view:
            # ★★★ 2026-10-20 凌晨（_s24 实锤）：~ 升级**只在视图真回 fullview 时撤销**。
            #   旧版"读到玩家就复位"会被 myloc/中间档的**短暂可读**骗到（重开图后
            #   myloc 帧玩家带内可读）⇒ 升级被提前抹掉 ⇒ 下轮强切又裸 tap ⇒
            #   ~ 永远轮不到（_s24 全程没按过一次 ~）。
            self._miss_tilde = False
        cx, cy = pl["center"]

        # ---- ★★★★ 视图口径核查 + **自动切全览**（C 班修复；见 __init__ 注释块）----
        #   为什么放在读图后、走位前：视图是**读图**的属性，而它决定
        #   `(cx,cy)` 与 `tgt` 是否在同一坐标系 —— 这正是"走不动/方向乱"的真因。
        #   ⚠️ 本条**返回 True**（占用本拍）只在"真的点了按钮"时，
        #      因为点击后必须等画面重绘、且**本拍的读数已作废**（旧视图的）。
        #
        #   ★★★★ 2026-10-02（真因 B 修复）：**两条触发条件，`_view_dirty` 优先**。
        #
        #   为什么不能只看 `view != expect_view`：`view()` 在缩小态**假阳**
        #     （真机：同地点同视图 area 502 vs 87，跨缩放分不开 ⇒ 见 `__init__`）。
        #     假阳 ⇒ 条件不成立 ⇒ **静默不纠正** ⇒ myloc 读数喂全览路点
        #     （跨坐标系走位乱、且**不报错**，比"点不动"更难查）。
        #   ⇒ 第一条触发 = **`_view_dirty`**（地图刚被重新打开）：
        #     真机实测"关图重开会把视图重置回 myloc"（`logs/run_viewfix4.log`：
        #     重开后第一条读数**必落** myloc 特征点 `(1086,539/540)`，期间**无移动指令**）。
        #     而「点全览」**幂等**（全览态下点它，帧逐像素不变）⇒ 无条件重切**没有副作用**。
        #   ⇒ 第二条触发 = 旧的 `view != expect_view`（**保留**）：
        #     它覆盖"地图一直是开着的、但视图被别处改掉"（如 `nav.py` 切「我的位置」）。
        #     两条是**或**关系，`_view_dirty` 只让"该不该切"多一个**不依赖 view()** 的理由。
        _view = d.get("view")
        self.last_view = _view
        _need_switch = False
        _why = ""
        if self.expect_view and self._view_dirty:
            _need_switch, _why = True, "地图刚重新打开（视图可能被重置，且 view() 有假阳）"
        elif self.expect_view and _view is not None and _view != self.expect_view:
            _need_switch, _why = True, "view=%s ≠ 路点口径 %s" % (_view, self.expect_view)
            if not self._view_warned:
                self._view_warned = True
                self._say("[室内路线] ⚠️ 视图口径不一致：view=%s，而路点是 **%s** 口径"
                          "（`v2_waypoints.json` 抠自 `路线指引V2.png`）"
                          % (_view, self.expect_view))

        if _need_switch:
            # ★★ Bug A 取证矩阵（实验开关 viewbtn_diag_on，每局至多一次）：
            #   首次需要切视图时先跑输入通道对照，再交回正常切换路径。
            if self.viewbtn_diag_on and not self._viewbtn_diag_done:
                self._viewbtn_diag_done = True
                self._viewbtn_diag(ctx)
                # 矩阵动过 ~ 与按钮 ⇒ 鼠标/视图态未知 ⇒ 强制下拍重读+重切
                self._view_dirty = True
                return True
            if self.view_switch and self._view_try < self.view_switch_max_try:
                self._view_try += 1
                # ★★★★ 2026-10-20 下午（_s31 实锤·策略反转）：**常规路径默认 ~ 呼鼠标**。
                #   无鼠标模式下裸 tap **恒被吞**（_s19 结算页 / _s21 全览按钮 /
                #   _s26~s31 每局切图，全部实锤）⇒ 视图永远回不到全览档 ⇒
                #   缩小态下门标记/雕像识别全废（frame_00097：玩家就站在雕像旁，
                #   左下角露出暖色世界画面，但地图缩到最小、一切判据失效）。
                #   ⇒ 切视图**先 ~ 呼出鼠标再 tap**（config 可回退）。
                #   ~ 是 toggle：若鼠标已呼出会被收起 ⇒ tap 失败 ⇒ 下拍再 ~ 呼出
                #   ——最坏两拍收敛，好过「从不 ~」的永不收敛。
                _use_tilde = self.view_switch_tilde or self._miss_tilde
                if self._switch_to_fullview(ctx, act, use_tilde=_use_tilde):
                    # 已点击 → 本拍作废（画面要重绘，旧读数不可用）
                    return True
            elif self.view_switch:
                # ★ 预算用尽 ⇒ 诚实告知一次，然后**沿用当前读数走**（绝不停摆）
                #   ⚠️ 这里也要把 `_view_dirty` 清掉：它是**待处理事件**语义，
                #     留着会让"已用尽"这个状态每拍都重新判一遍（虽然不再点击）。
                self._view_dirty = False
                if not self._switch_exhausted:
                    self._switch_exhausted = True
                    self._say("[室内路线] ⚠️ 切「全览」已试 %d 次仍是 view=%s → "
                              "**沿用当前读数走**（⚠️ 读数与路点**不同坐标系**，"
                              "走位可能乱；请人工核查 `MAP_UI['fullview']` 坐标）"
                              % (self.view_switch_max_try, _view))
            else:
                # 回退口：`view_switch=False` ⇒ 一个字节都不点（D006）。
                #   同样要消化掉脏标记，否则它会**每拍**都进这个分支。
                self._view_dirty = False
        elif self.expect_view and _view is None and not self._view_warned:
            self._view_warned = True
            self._say("[室内路线] ⚠️ 视图判别为 None（两条金盘面积带都不命中）"
                      "⇒ 无法确认 %s 口径，读数可能有假阳（只告警一次）"
                      % self.expect_view)

        # ---- ★③ 门状态扫描（黄色竖线：直=未开启 / 斜=已开启）----
        #   放视图核查**之后**：坐标口径确认了，门读数才有意义。
        self._scan_doors(ctx, d, cx, cy)

        # ---- ★③ 主动开门：近距关门直接 F，不等卡死判据（_s22/_s23 门阵数据）----
        if self.door_open_on and self._try_open_nearby_door(ctx, act, cx, cy):
            return True

        # ---- ★ 死胡同识别：路点不可走就吸附/跳过 ----
        clear = float(getattr(ctx, "route_min_clear", 12))
        try:
            mask, origin = _imap.walkable(getattr(ctx, "frame", None))
            want = (tgt[0] - origin[0], tgt[1] - origin[1])   # 面板 → mask 坐标
            # ★★★ 2026-10-03（用户："先把路线优化到位"）：**从最近路点接上** ★★★
            #   真因（`logs/_p9.stdout.log` 的 `余 155px` 反推 + `v2_waypoints.json` 对照）：
            #     进楼落点 base≈(1120,664)，而**路点 1=(1071,811) 在落点下方 147px**；
            #     落点 y=664 其实对应**路点 10=(951,661)** 的高度。固定从路点 1 起步
            #     ⇒ 被要求"回头往下走"，方向矛盾 ⇒ 在第一个区域来回跳点
            #     （用户观察：「开局还是在室内第一个区域窜来窜去」）。
            #   153 点是**闭环**，从哪进都通 ⇒ 首次定位就从**离落点最近的路点**接上。
            #   ⚠️ **可回退**（D006）：`auto_start_nearest=False` ⇒ 逐字节旧行为（固定从 1）。
            # ★★★★ 2026-10-16 深夜：**`start_at` 起步点覆盖**（绿4 可达性实验）★★★★
            #   8 局实锤（_s4~_s11）：进楼接 84 后每局只能推进到 114~119 就倒计时耗尽，
            #   而绿4（红4→绿4，路线区域映射推算 ≈ 点 140+）**单局不可达**。
            #   ⇒ `start_at=135`（1-based 点号）强制从绿4 前的区段起步 ——
            #     落点 (577,707) 到点 135 (963,766) 直线 ≈390px，**一局实测物理可达性**。
            #   ⚠️ 优先于 auto_start_nearest（显式覆盖）。⚠️ **可回退**（D006）：
            #     `start_at=0`（默认）⇒ 恒走 auto_start_nearest（旧行为）。
            #   ⚠️ 只解析一次（`_start_resolved` 共用），中途不重拨。
            if (self.start_at > 0 and not self._start_resolved
                    and self.idx == 0 and len(self.wps) > 1):
                self._start_resolved = True
                _sa = min(int(self.start_at) - 1, len(self.wps) - 1)
                if _sa != 0:
                    self.idx = _sa
                    _la = max(1, int(self.lookahead))
                    tgt = self.wps[min(self.idx + _la - 1, len(self.wps) - 1)]
                    # ★★★★ 2026-10-19（_s17 实锤，**不对称初始化第 5 例**）：
                    #   重拨 idx 必须**同步重算 tgt_i**——到达分支推进用的是
                    #   `min(tgt_i + 1, len)`，而 tgt_i 是 1101 行在**接上之前**
                    #   （idx=0 时）算好的旧值 ⇒ 第一拍把 idx 从 139 打到 1，
                    #   接上完全作废（角色又从点 2 开始走 → 卡起点 → 迷雾吞）。
                    tgt_i = min(self.idx + _la - 1, len(self.wps) - 1)
                    want = (tgt[0] - origin[0], tgt[1] - origin[1])
                    self._wp_t0 = None
                    self._no_move = 0
                    self._say("[室内路线] **start_at=%d 生效** ⇒ 从路点 %d/%d 起步"
                              "（绿4 可达性实验；落点距它 %.0fpx）"
                              % (self.start_at, self.idx + 1, len(self.wps),
                                 math.dist((cx, cy), self.wps[self.idx])))
            elif (self.auto_start_nearest and not self._start_resolved
                    and self.idx == 0 and len(self.wps) > 1):
                self._start_resolved = True
                # ★★★★ 2026-10-16 深夜（`_s12` start_at 实验的**意外破案**）：
                #   接上距离必须用**全览读数 (cx,cy)**，不能用 mask 坐标 (bx,by)！
                #   实锤：_s12 里玩家全览读数离点 135 只有 **60px**（角色真的在
                #   绿4 区段旁），而旧代码用 base=玩家−origin 对全览路点算距离
                #   → **坐标系错配**（差一个 origin 平移 ≈368px）→ 每局被拨到
                #   点 84 → 8 局（_s4~_s11）都在"错误的位置感"里挣扎，
                #   绿4 就在落点旁边却永远走不到。
                #   ⚠️ walkable 的 mask 走位侧用 origin 换算是**对的**（mask 是
                #      面板坐标）；唯独这段"找最近路点"必须与 wps 同口径（全览）。
                bx, by = cx, cy
                best_i, best_d = nearest_waypoint(self.wps, bx, by)
                d0 = math.hypot(self.wps[0][0] - bx, self.wps[0][1] - by)
                if best_i != 0 and best_d < d0:
                    self.idx = best_i
                    _la = max(1, int(self.lookahead))
                    tgt = self.wps[min(self.idx + _la - 1, len(self.wps) - 1)]
                    # ★★★★ 2026-10-19（_s17 实锤，**不对称初始化第 5 例**）：
                    #   同 start_at 分支——重拨 idx 必须同步重算 tgt_i，
                    #   否则第一拍到达推进把 idx 打回旧值+1（139→1，接上作废）。
                    tgt_i = min(self.idx + _la - 1, len(self.wps) - 1)
                    want = (tgt[0] - origin[0], tgt[1] - origin[1])
                    self._wp_t0 = None
                    self._no_move = 0
                    self._say("[室内路线] 进楼落点 read(%.0f,%.0f) 离路点 %d/%d 最近"
                              "（%.0fpx），而离路点 1 有 %.0fpx ⇒ **从路点 %d 接上**"
                              "（全览口径；不再硬从 1 起步）"
                              % (bx, by, best_i + 1, len(self.wps), best_d, d0,
                                 best_i + 1))
            _snap = _imap.legal_target(mask, want, min_clear=clear)
            # ★ `legal_target` 返回 **`(point, info)`** 二元组（不是光秃秃的点）。
            #   `point=None` ⇒ 判定不可达（死胡同）；`info['snapped']` 是吸附距离。
            snap = _snap[0] if isinstance(_snap, tuple) else _snap
            _info = _snap[1] if isinstance(_snap, tuple) and len(_snap) > 1 else {}
        except Exception as e:                              # noqa: BLE001
            snap, _info = None, {}
            if self.log:
                self._say("[室内路线] 可走面识别异常（本拍只用原路点）：%s" % e)
        if snap is not None and (snap[0] != want[0] or snap[1] != want[1]):
            moved = (_info or {}).get("snapped")
            if moved is None:
                moved = math.dist(snap, want)
            tgt = (snap[0] + origin[0], snap[1] + origin[1])
            if self.idx != self._last_wp_log:
                self._last_wp_log = self.idx
                self._say("[室内路线] 点 %d/%d 不可走 → 吸附到可走面（挪 %.0fpx）"
                          % (self.idx + 1, len(self.wps), moved))
        elif snap is None and self.idx != self._last_wp_log:
            # 吸附不到 = 死胡同/不可达 ⇒ 跳过（宁可少走一个点，不给非法靶）
            self._last_wp_log = self.idx
            self._say("[室内路线] 点 %d/%d **不可达（死胡同/全被挡）→ 跳过**"
                      % (self.idx + 1, len(self.wps)))
            self.idx += 1
            self._wp_t0 = None
            self._no_move = 0
            # ★ P0-2：跳过也要计数（这条路径不经过"到达"判据 ⇒ 推进确认管不住它）
            if self._skipped(ctx, act):
                return False
            return True

        # ---- ★★★★ 2026-10-16：**同一点「跨事件累计停留」上限**（wp_dwell_max）----
        #   真机实锤（`logs/_s4.log` / `_s5.log` 两局）：点 128 磨 **8+ 分钟**到局末
        #   —— `wp_timeout` 的 dwell（`_wp_t0` 起算）被 Loot/试步/绕障/开图事件
        #   **反复重置**（日志 dwell 在 5~9s 循环），而每秒 1~3px 的微动又让
        #   「零位移 5 拍」判据不断清零 ⇒ **两个既有判据都够不着，卡点无出口**。
        #   绿4 就在点 128 之后的紧邻区段（红4→绿4）⇒ 这个卡点 = 产出主力
        #   （缪斯盒子 1 万）的**唯一阻塞点**。
        #   ⇒ 按路点 idx **跨事件累计**停留秒，超限**强制跳过**（有界出口，
        #     判据见 `_dwell_tick`）。累计点放在死胡同分支之后：那里可能改 idx
        #     （吸附/起点解析），本拍最终 idx 确定后才好归属。
        #   ⚠️ **可回退**（D006）：`wp_dwell_max=0` ⇒ 恒不触发（旧行为）。
        if self._dwell_tick(now):
            self._say("[室内路线] 点 %d/%d **累计停留 %.0fs 超上限 %.0fs**"
                      "（dwell 被事件反复重置的无出口卡点）→ **强制跳过**"
                      % (self.idx + 1, len(self.wps), self._dwell_acc,
                         self.wp_dwell_max))
            # ★ 2026-10-16 晚（_s7 实锤的**不对称缺口**）：强制跳过也要走**批量**——
            #   卡点区（114~118）每点卡满 60s 才跳 1 个，5 个点耗 5 分钟；
            #   连续跳过 `skip_batch_streak`(3) 次后本该批量跳（同"卡住跳过"分支的
            #   纪律），漏了它 = 新增分支与既有分支**不对称**（本项目踩过 3 次的坑）。
            _extra = self._skip_batch_size() - 1
            self.idx = min(self.idx + 1 + _extra, max(0, len(self.wps)))
            if _extra:
                self._say("[室内路线]   ↳ 连续跳过 %d 次 ⇒ **批量跳过 %d 点**"
                          % (self._skip_streak, 1 + _extra))
            self._wp_t0 = None
            self._no_move = 0
            self._dwell_acc = 0.0
            self.release(ctx, act)
            # 与死胡同跳过分支同纪律：跳过也计数（连续跳过超限要交还）
            if self._skipped(ctx, act):
                return False
            return True

        ex, ey = tgt[0] - cx, tgt[1] - cy
        dist = math.hypot(ex, ey)

        # ---- ★ 卡死判据（**必须在读到玩家坐标之后**）----
        #   ★★★ 2026-10-02 第三次修（route6 每拍诊断给出的**决定性证据**）：
        #     同一秒内连续 tick，玩家坐标**完全相同**（`(1053,560)` ×4，
        #     `零位移 1→2→3→4→5`）⇒ **误判"卡死"跳过**；
        #     而紧邻的几拍明明在正常移动（`1083→1067→1060→1055→1053`）。
        #     ⇒ 根因：**tick 频率（~10Hz）远高于地图重绘频率** ⇒ 同一帧被读多次 ⇒
        #       "零位移"计数被**重复读同一帧**刷爆。
        #   ⇒ 当时的修法：**坐标与上一拍完全相同 ⇒ 视为"这一帧还没重绘"**，
        #     **不计零位移、也不重复入栈**。
        #
        #   ★★★★ 2026-10-02 第四次修（**真因 C**，真机 `logs/run_viewfix5.log` 实锤）：
        #     上面那条保护**会反噬** —— 当地图**完全冻结**时（角色真卡死、地图不再重绘），
        #     `_same_frame` **恒为真** ⇒ 零位移**永不增长**、`dwell` **冻结**在上一拍的值
        #     ⇒ `max_stuck` 与 `wp_timeout` **两个判据同时失效** ⇒ **死循环**。
        #     真机 v5 实测：坐标 `(1029,775)` **连续 481 拍不变**
        #     （地图面板 md5 **逐字节相同**，`54322b60b9` ×6 次抓帧），
        #     `dwell` 恒 5s / `零位移` 恒 1、日志每拍重刷同一行、**脚本永远等下去**
        #     （角色明明卡死，却被当成"只是帧没重绘"）。
        #     ⚠️ 为什么本班才暴露：修复 A（僵死豁免）+ B（重切全览）之后，脚本**第一次**
        #       真正长时间停在室内路线上 ⇒ 才走到这条判据的盲区（此前早被僵死自救打断了）。
        #   ⇒ 正解 = **按时间（墙钟）区分两种"坐标不变"**，而不是按"是否与上一拍相同"：
        #       · 持续 < `redraw_sec`（默认 0.8s）⇒ 地图重绘滞后，**不计**（原保护意图保住）；
        #       · 持续 ≥ `redraw_sec`              ⇒ **真的没动**，照常累计零位移 + 推进 dwell。
        #     为什么 0.8s：route6 的证据是"同一秒内 4 拍同坐标"（≈0.4s，正常移动中的重绘滞后）
        #     ⇒ 阈值必须明显大于它；取 0.8s = 2 倍余量。
        #   ⚠️ `dwell` 改为**无条件按墙钟推进**（`now - _wp_t0`）：它量的是"为这个路点
        #     耗了多久"，本来就是**时间**量 —— 冻结它只会让超时判据一并失效。
        _same = bool(self._pos_hist and self._pos_hist[-1] == (cx, cy))
        if _same:
            if self._frozen_t0 is None:
                self._frozen_t0 = now           # 刚发现"同一坐标" → 起算冻结
        else:
            self._pos_hist.append((cx, cy))
            if len(self._pos_hist) > 4:
                self._pos_hist.pop(0)
            self._frozen_t0 = None              # 坐标变了 ⇒ 冻结计时清零
            self._no_move = 0
        if self._wp_t0 is None:
            self._wp_t0 = now
            self._wp_dist0 = dist      # ★ 进点余距基准（Bug D 发散判据的锚）
            # ★ 方案 B：拉黑区**不在进点处拦**——门 F 是"打破物理挡路"的手段，
            #   拉黑区内未试过门 F 的点必须给一次 F 机会（`_door_tried` 每点一次）；
            #   短路发生在**卡住管线**内（绕障/试步免掉，见 `_stuck_now` 段）。
        _frozen = (now - self._frozen_t0) if self._frozen_t0 is not None else 0.0
        # 「真的没动」= 同一坐标已持续**超过重绘周期**（不是"tick 快于重绘"的假象）
        if _frozen >= self.redraw_sec:
            self._no_move += 1
        _dwell = now - self._wp_t0
        # ★ 诊断日志：**每拍都打**（2026-10-02：只在换点打会掩盖"同点反复横跳"，
        #   复盘时看不到"这几拍到底动没动"）。带 `now` 便于核对 dwell 时序。
        #   ★ 第四次修：`冻结=%.1fs` 是新加的关键中间量 —— 真因 C 那次死循环里
        #     它是**唯一**能看到"同一坐标持续了多久"的数（旧的 `dwell` 被冻住了）。
        if self.log:
            self._say("[室内路线] 点 %d/%d t=%.0f 玩家(%d,%d) 目标(%d,%d) 余 %.0fpx "
                      "dwell=%.0fs 冻结=%.1fs 零位移=%d 走位=%s view=%s"
                      % (self.idx + 1, len(self.wps), now, cx, cy, tgt[0], tgt[1], dist,
                         _dwell, _frozen, self._no_move,
                         "停" if self._no_move else "动", _view))
        # ★★★★ 2026-10-21 凌晨（Bug D，_s38 实锤）：**余距发散检测**。
        #   _s38 全场：标定 W=(-32,20) D=(-21,-20)（垃圾但过了 76°±25 正交容差），
        #   玩家按 d+w 从 (1086,540) 走到 (1265,694)，**余距 191→382px 翻倍**——
        #   位移一直在发生 ⇒ 零位移/冻结/推进确认**全都抓不到**，系统对
        #   "越走越远"全盲，一路跳点 12 个直到迷失。
        #   ⇒ dwell ≥ walk_regress_dwell 且 余距比进点基准涨超 walk_regress_dist
        #     ⇒ 判「走位方向系统性反向」：**清向量强制三拍重标定**（唯一自愈路径）
        #     + 并入卡住管线（绕障/试步/门F/跳点照常）。
        #   ⚠️ **可回退**（D006）：`walk_regress_dist=0` ⇒ 关闭检测（旧行为）。
        _regressed = False
        if (self.walk_regress_dist > 0 and self._wp_dist0 is not None
                and _dwell >= self.walk_regress_dwell
                and dist - self._wp_dist0 > self.walk_regress_dist):
            _regressed = True
            self._say("[室内路线] ⚠️ 点 %d/%d 余距发散 %.0f→%.0fpx（dwell %.0fs）"
                      "⇒ **走位方向系统性反向（Bug D）⇒ 清向量强制重标定**"
                      % (self.idx + 1, len(self.wps), self._wp_dist0, dist, _dwell))
            self._calib_done = False         # ★ 下一拍 `_calib_tick` 三拍重标
            self._calib_state = None
            self._wp_dist0 = None            # 重标后新点重新起算（跳点后也安全）
        # ★★★★★ 2026-10-22 夜班（**只记日志、不触发动作**的夹角观察）：
        #   背景：`HANDOFF ⑰` 用 544 段实测出「夹角 ≥120° 且 moved≥25px」精度 97%，
        #   但**漏检 20 段真实存在**、且样本含视图假阳污染（`⑱`：干净样本组 = 0 段），
        #   所以本班**不启用动作**，只把"若启用会触发几次、什么形态"记下来，
        #   让下一班/用户拿真机数据决定要不要上线（避免"没取证就改阈值"重蹈覆辙）。
        #   实现纪律（**必须零行为变化**）：
        #     · 只用**已有**的 `_pos_hist` 算位移方向，不新增读图、不新增阻塞；
        #     · 只在 `_dwell >= 阈值` 时比较（不每拍算）；
        #     · **绝不改** `_regressed`/`_calib_done`/`_wp_dist0`/`idx`；
        #     · 同一路点最多记一次（`_angle_said` 去重，防刷屏）。
        #   ⚠️ **可回退**（D006）：`angle_observe=False` ⇒ 连算都不算。
        if (self.angle_observe and not _regressed
                and _dwell >= self.angle_observe_min_dwell
                and len(self._pos_hist) >= 2 and self._angle_said != self.idx):
            _ax0, _ay0 = self._pos_hist[0]
            _ax1, _ay1 = self._pos_hist[-1]
            _adx, _ady = float(_ax1 - _ax0), float(_ay1 - _ay0)
            _amoved = (_adx * _adx + _ady * _ady) ** 0.5
            if _amoved >= self.angle_observe_min_px:
                _atx = float(tgt[0] - _ax1)
                _aty = float(tgt[1] - _ay1)
                _atn = (_atx * _atx + _aty * _aty) ** 0.5
                if _atn > 1e-6:
                    _acos = (_adx * _atx + _ady * _aty) / (_amoved * _atn)
                    _acos = max(-1.0, min(1.0, _acos))
                    _aang = math.degrees(math.acos(_acos))
                    if _aang >= self.angle_observe_deg:
                        self._angle_said = self.idx
                        self._angle_observe_n += 1
                        self._say("[室内路线][观察] 点 %d/%d **夹角反向 %.0f°**"
                                  "（位移(%.0f,%.0f)模长%.0fpx vs 目标向(%.0f,%.0f)）"
                                  "⇒ 若启用夹角判据，这里会触发重标（**当前仅记账**）"
                                  % (self.idx + 1, len(self.wps), _aang,
                                     _adx, _ady, _amoved, _atx, _aty))
        # ★★★★ 2026-10-21（方案 B，用户拍板）：**拉黑区短路**——目标在已知
        #   "走不到"的片内（90s 窗口）⇒ 卡住管线里的**绕障/试步免掉**（它们对
        #   栏杆/高差无效，_s38/s43 各耗大半局），直接落跳点尾段。**门 F 不短路**
        #   （`_door_tried` 每点一次，门是"打破挡路"的正道；门开自然能走）。
        _blk = self._wp_block_hit(tgt)
        if _blk:
            # ★ 2026-10-22 夜班：**同一点只记一次**（日志噪音修复）。
            #   旧版写在这里=每拍判定处 ⇒ `_n1` 里同一句「点 32 在拉黑区」
            #   连刷十几行（真机日志 422 行大半是重复句），把真正的推进信息
            #   （余距/视角/走位）全冲淡了。改用与 `_lock_said` 同款的
            #   「同点去重」（`_blk_said`，idx 变了自动重置）。
            if self._blk_said != self.idx:
                self._blk_said = self.idx
                self._say("[室内路线] 点 %d/%d 目标(%d,%d) 在**拉黑区**（%.0fs 窗口内同片"
                          "反复卡过）⇒ 绕障/试步短路，直接跳点（门 F 仍按每点一次保留）"
                          % (self.idx + 1, len(self.wps), tgt[0], tgt[1],
                             self.wp_block_sec))
        # ★★★★★ 2026-10-22 夜班（_s46/_s48 两局 22 次事件实锤·**拉黑变自证预言**）：
        #   旧代码 `_stuck_now = ... or _blk or ...` 把「目标在黑名单里」当成
        #   **卡住的证据**——这是错的，而且会造成**链式自我传播**：
        #     ① 判“卡住”只需要“目标在拉黑区”，**一拍都不用走**；
        #     ② `wp_block_px=40` 而 153 点相邻间距**中位 21.2px / 最大 30.0px**
        #        （`v2_waypoints.json` 实测 152/152 段 ≤ 40px）⇒ 拉黑一个点，
        #        它的**邻居全在同一黑名单圆内** ⇒ 跳过去立刻又“卡住” ⇒ 再拉黑下一片。
        #   实测证据（铁证，零例外）：
        #     · _s48：20 次「卡住」中 **14 次 `dwell=0s / 零位移=0 拍`**（刚进点、
        #       一步没走就判卡），这 14 次与「拉黑区命中」的点号 **14/14 完全一致**；
        #     · _s46：12 次卡住中 8 次立即判卡，与拉黑命中 **8/8 完全一致**；
        #     · 5 分 20 秒连跳 20 个点（16s/点）→ `迷失` 结算。
        #   ⇒ **正解：拉黑只做“短路”，不做“判据”**（与本文件反复强调的
        #     「新增分支要与既有分支对称」同源教训）。语义回到 design 本意：
        #       目标在黑名单 ⇒ 一旦**真的**卡住（零位移/超时/发散），
        #       就免掉绕障+试步的昂贵开销，直接落跳点尾段；
        #       但**不许**因为“在名单里”就判卡 —— 该走的路仍然要走。
        #   ⚠️ **可回退**（D006）：`wp_block_triggers_stuck=True` ⇒ 旧行为（立即判卡）。
        if self.wp_block_triggers_stuck:
            _stuck_now = _regressed or _blk or (self._no_move >= self.max_stuck) or \
                         (self.wp_timeout > 0 and _dwell >= self.wp_timeout)
        else:
            _stuck_now = _regressed or (self._no_move >= self.max_stuck) or \
                         (self.wp_timeout > 0 and _dwell >= self.wp_timeout)
        if _stuck_now:
            _no_move_at_stuck = self._no_move   # ★ 清零前留档（否则日志恒显 0，误导诊断）
            self._no_move = 0
            self._frozen_t0 = None
            # ★★★★ 2026-10-03 凌晨（Q 班）：**先绕障，别急着跳点**。
            #   真机实锤（`logs/_p2.stdout.log` 76 次卡住）：**每个路点卡 1 次**
            #   （点 1~72 各一次、无集中热点）⇒ 不是某处有物理障碍，而是**系统性每点一卡**
            #   （角色贴到墙/栅栏就停）。而旧的"卡住→跳点"代价链 =
            #     `release()`（松键+**关图**）→ 重开图 → 切全览 ≈ **5~8s/点**
            #   ⇒ 72 个点的大半时间耗在跳点开销上（整局余距中位 304px）。
            #   ⇒ 卡住时先用 `detour_point` 挑一个**绕行点**（朝目标一侧自由行程最大的方向），
            #     在 `detour_sec` 内**替代**路点作为走位目标 —— 绕成了就不跳点。
            #     绕障期间再次卡住 ⇒ 不再叠绕（防无限套娃），走跳点老路。
            #   ⚠️ `detour_on=False` ⇒ 回到旧行为（直接跳点，D006）。
            if self.detour_on and not detour_active and not _blk:
                ppt = (cx - origin[0], cy - origin[1])
                gpt = (tgt[0] - origin[0], tgt[1] - origin[1])
                det, dinfo = _imap.detour_point(mask, ppt, gpt, min_clear=clear)
                if det is not None:
                    self._detour_target = (det[0] + origin[0], det[1] + origin[1])
                    self._detour_until = now + self.detour_sec
                    self._wp_t0 = None
                    self._say("[室内路线] 点 %d/%d 卡住（零位移 %d 拍 / 停留 %.0fs / "
                              "坐标冻结 %.1fs）→ **绕障不跳点**（绕行 %s，%.1fs）"
                              % (self.idx + 1, len(self.wps), _no_move_at_stuck,
                                 _dwell, _frozen, self._detour_target, self.detour_sec))
                    return True                     # 下拍走向绕行点
                self._say("[室内路线] 点 %d/%d 卡住且**挑不出绕行点**（%s）→ 跳过该点"
                          % (self.idx + 1, len(self.wps),
                             (dinfo or {}).get("reason", "")))
            # ★★★★ 2026-10-03 凌晨（Q 班·第二道修法）：**试步解卡**（优先于 mask 绕障）。
            #   证据：卡住归因（`tools/diag_stuck_attribution.py`，76 次事件）——
            #     ①贴路点(<30px) **64%** ｜ ②mask 可走但物理被挡 **36%** ｜ ③误判不可走 **0%**
            #   ⇒ 判据修复后，卡住全是**物理贴墙**；而 mask 在 relative 口径下分不开
            #      "未探明走廊/墙"（同族色已证）⇒ mask 绕障已证伪（`detour_on=False`）。
            #   ⇒ 正解 = **不信 mask，信实测位移**：按 `node_nav.escape_candidates`
            #      （EntryNode 已真机验证的候选序列：原方向→目标侧切→反侧→后退）逐个
            #      **试步**，每步**复读玩家标记**量真实位移，动了 ≥`unstick_moved_px`
            #      就算解卡（键停在该组合上，下一拍 plan 重规划）。
            #      真机先例：`_p3` 02:46:59 `绕障奏效：d 移动 38px → 回到走位`。
            #   ⚠️ 试步**有界**（`unstick_max_try` 个候选 × `unstick_step_sec` 秒）；
            #      全失败 ⇒ 走跳点老路。`unstick_on=False` ⇒ 旧行为（D006）。
            # ★★★★ 2026-10-19（_s19 实锤·「迷失」根因）：**关着的门挡路 → 关图按 F** ★★★★
            #   现场：点 20~26 被「黄色竖线（直=未开启）」门挡死：零位移/wheel dwell
            #   轮番触发、试步 3 候选全 0px（门是实体，WASD 全被挡），720s 耗完
            #   →「迷失」整局报废。素材与用户双实锤：
            #     ① 门交互**必须关掉地图**（无鼠标模式下 UI tap 被吞、键盘不受影响）；
            #     ② 推开一次**永久保持开启**（不存在"开了又关"的重复开销）。
            #   ⇒ 卡住且本路点没试过 F：`release()`（松键+关图；若顺带触发绿4 雕像
            #      交互则**不再重复按 F**）→ `key_tap("f")` → 等 `door_f_wait` 秒
            #      → 返回，下一拍重评（门开了自然走过去；没开落回试步/跳点老路）。
            #   ⚠️ 同路点只试一次（`_door_tried`），防"F→没开→再 F"死循环。
            #   ⚠️ **可回退**（D006）：`door_f_on=False` ⇒ 旧行为（D006）。
            if (getattr(self, "door_f_on", False)
                    and self.idx not in self._door_tried and not detour_active):
                self._door_tried.add(self.idx)
                # ★ 公告日志保留 _s19 以来原指纹（日志审计与 DoorFTests 正则都依赖
                #   「点 N/153 卡住 → **疑似关着的门挡路**」）；真按没按 F 由
                #   _stuck_door_f 的结果日志补充（气泡在→按 F / 未见气泡→不按）。
                self._say("[室内路线] 点 %d/%d 卡住 → **疑似关着的门挡路**：已关图按 F 开门"
                          "（黄色竖线门推开一次永久开启；等待 %.1fs 后重评）"
                          % (self.idx + 1, len(self.wps), self.door_f_wait))
                try:
                    _fx, _fy = float(tgt[0]), float(tgt[1])
                    _fallback = (_fx - cx, _fy - cy)
                except Exception:                 # noqa: BLE001
                    _fallback = None
                _df = self._stuck_door_f(ctx, act, fallback_xy=_fallback)
                if _df == "giveup":
                    # ★ T3 气泡门控：无气泡 ⇒ F 必无效（_s33 实锤：本分支盲 F
                    #   7 次/局 0 开）⇒ 不按、不占拍，**落回下面的脱困/跳点老路**。
                    self._say("[室内路线]   ↳ **未见开门气泡** → 本拍不按 F，"
                              "落回脱困/跳点")
                else:
                    if _df in ("statue", "opened") and self.door_f_wait > 0:
                        time.sleep(self.door_f_wait)   # 与旧行为同节律（pressed 已在门控内部睡过）
                    return True                         # 下拍重评：门开 → 自然走过去
            if self.unstick_on and not detour_active and not _blk:
                _res = self._unstick_probe(ctx, rd, cx, cy, tgt, clear)
                if _res == "unstuck":
                    return True                     # 解卡：下一拍重规划走位
                # "exhausted" / 不可用 ⇒ 落到跳点老路
            self.release(ctx, act)
            self._say("[室内路线] 点 %d/%d 卡住（零位移 %d 拍 / 停留 %.0fs / 坐标冻结 %.1fs）→ "
                      "**跳过该点**并交还控制权"
                      % (self.idx + 1, len(self.wps), _no_move_at_stuck, _dwell, _frozen))
            # ★ 关键：卡住的点**直接跳过**（否则下一拍又回到同一个走不到的点，
            #   形成"卡→交还→上层跑一会→再卡"的循环 —— 真机上正是这个形状）
            # ★★★ 2026-10-05 凌晨：**连续卡住 ⇒ 批量跳点** ★★★
            #   真机实锤（`logs/_w4.log` 点 99~105）：一段物理障碍 8 个点，
            #   逐点跳 = 8 次 × ~15s ≈ **2 分钟**耗在跳点开销上（卡住判据 + release
            #   + 重开图 + 切全览）。⇒ 连续跳过 `skip_batch_streak` 次后批量跳。
            #   ⚠️ **可回退**：`skip_batch_extra=0` ⇒ 逐点跳（旧行为）。
            #   ⚠️ 只对**连续卡住**生效（`_skip_streak` 达标才批量），偶发单点卡仍逐点跳。
            _extra = self._skip_batch_size() - 1
            # ★ 封顶：批量跳别越过终点（`len(wps)`），否则 idx 越界
            self.idx = min(self.idx + 1 + _extra, max(0, len(self.wps)))
            if _extra:
                self._say("[室内路线]   ↳ 连续卡住 %d 次 ⇒ **批量跳过 %d 点**"
                          "（省逐点开销）"
                          % (self._skip_streak, 1 + _extra))
            # ★★★★ 2026-10-21（方案 B）：**卡住跳点 ⇒ 拉黑吸附目标**——
            #   同一片（±`wp_block_px`）的路点在 `wp_block_sec` 内直接跳过
            #   （进点检查处），不再"冷却 8s 又回来撞"。语义照抄 nav.py 的
            #   block/is_blocked（P2 判定：栏杆/高差地图不可见，只能拉黑兜底）。
            self._wp_block_add(tgt)
            # ★★★★ 2026-10-02 P0-2（真机第 10 局实锤的**第三个同型 bug**）：
            #   **必须复位 `_wp_t0`** —— 它就是"这个路点从什么时候开始计时"。
            #   不复位的话 `dwell` 会**跨点继续累加**（`_wp_t0` 仍是**旧点**起算的时刻），
            #   于是下一个点**一进来就 ≥ `wp_timeout`** ⇒ 立刻"卡住→跳过"⇒ 再下一个更久…
            #   ⇒ **级联秒跳**（真机日志：`停留 82s / 85s / 89s … 151s` 而
            #      `零位移 0 拍 / 坐标冻结 0.0s` —— 明明在正常走，却被"停留超时"连跳 12 个点）。
            #   ⚠️ 为什么只有这条路径漏了：另一条"不可达 → 跳过"分支**本来就有**
            #      `self._wp_t0 = None`（见上面死胡同段）—— 本班照抄漏了，属于**不对称初始化**。
            #      （教训与 D 班 ④ 的两处崩溃 bug 同源：**新增分支要与既有分支对称**。）
            self._wp_t0 = None
            # ★ P0-2：卡住跳过同样计入"连续跳过"（同一条泄漏路径）
            if self._skipped(ctx, act):
                return False
            return False

        # ---- 到位/越过 → 推进进度 ----
        #   ★ 用**前瞻目标**的距离判"这一段到位"；同时**按"越过后面那些点"推进** idx
        #     （否则 idx 会卡在身后、目标永远指向前方同一点）。
        #
        # ★★★★ 2026-10-02 P0-2：**到达必须先过「推进确认」**（真机实锤的"站着吞点"）。
        #   事故（`logs/_p0_live1.stdout.log` 22:33:53 / 22:35:47）：日志打了
        #   `★ 已绕完一整圈（第 1 圈）`，可量化复核（`tools/diag_route_lap_quality.py`）显示
        #   **60 次 `✔ 点到` 里 0 次伴随真实位移**、玩家坐标只覆盖 7 个 20px 网格、
        #   `点 21 → 64` 一跳 43 个点 —— 角色其实**一直站着没动**。
        #   机制（两条叠加）：
        #     ① 153 点相邻间距**中位 21.2px、100% < `arrive_px`(55)** ⇒ 到达事件极廉价；
        #     ② 吸附/不可达分支会把目标挪到**玩家附近**（实拍吸附后 `余 29px`）
        #        ⇒ 此后每拍 `dist ≤ arrive_px` ⇒ 每拍吞 4 个点。
        #     而每次到达都会 `_no_move=0` / `_wp_t0=now` ⇒ **卡死计数永远涨不上去**
        #     ⇒ 与真因 C（判据被自己重置）**完全同型**。
        #   ⇒ 修法：到达要**同时**满足 ① 空间上到了 ② 自上次**确认推进**以来坐标真的变过
        #     （或已在同一处停留 `advance_confirm_stuck_sec` ⇒ 有意的原地等待）。
        #     ②不满足 ⇒ **不推进**，落回下面的卡死判据（该点会被 `wp_timeout` 跳过）。
        #   ⚠️ `advance_confirm=False` ⇒ 旧行为一字不变（D006 可回退）。
        # ★ 到达判定只对**真路点**生效 —— 绕行点不是路点，到了也不许推进 idx
        if dist <= self.arrive_px and not detour_active:
            if self.advance_confirm and not self._advance_ok(cx, cy, now):
                # ★ 站着被"判到点" ⇒ **不推进、也什么都不重置**，直接落到下面的走路分支。
                #   ⚠️⚠️ 这里曾经写成"顺手 `_no_move += 1`"，被 `test_redraw_lag_is_not_counted`
                #   当场抓住：那会**破坏"重绘滞后不算没动"的老保护**（route6 的教训，
                #   短时同坐标是正常的）。正解 = **什么都不做**：
                #     · `_wp_t0` 不动 ⇒ `dwell` 按墙钟继续走 ⇒ `wp_timeout` 仍会到；
                #     · `_no_move` 交给上面的卡死段（它只在 `冻结 ≥ redraw_sec` 时累加）
                #       ⇒ `max_stuck` 仍会到。
                #   也就是说：**只要不推进，"卡住"这条既有回路本来就抓得住** ——
                #   旧 bug 的根源正是"每拍都推进 ⇒ 每拍把两个计数器清零"。
                self._adv_rejected += 1
                if self._adv_rejected == 1:
                    self._say("[室内路线] 点 %d/%d ⚠️ **站着被『判到点』**（余 %.0fpx，"
                              "自上次确认推进以来位移 %.0fpx < %.0fpx）→ **拒绝推进**"
                              "（该点必须真的走到；到不了就交给卡死判据跳过）"
                              % (self.idx + 1, len(self.wps), dist, self._adv_dist(cx, cy),
                                 self.arrive_px * self.advance_confirm_min_ratio))
                # 落到下面「朝路点走一步」——继续试着走过去
            else:
                # 一次推进到"前瞻目标之后"（跳过已越过的密集点）
                self.idx = min(tgt_i + 1, len(self.wps))
                self._wp_t0 = None
                self._no_move = 0
                self._adv_rejected = 0
                self._skip_streak = 0      # ★ P0-2：真的推进过 ⇒ 连续跳过计数清零
                # ★ 只有**确认过**的推进才更新基准（它就是"上一次我真的动了"的锚）
                self._last_adv_pos = (cx, cy)
                self._last_adv_t = now
                if self.idx < len(self.wps) and self.idx != self._last_wp_log:
                    self._last_wp_log = self.idx
                    self._say("[室内路线] ✔ 点到（余 %.0fpx）→ 下一个 点 %d/%d"
                              % (dist, self.idx + 1, len(self.wps)))
            if self._adv_rejected:
                pass          # ★ 被拒的那一拍**不许走"关图看世界"**（那会把 idx 的语义搅乱）
            elif self._peek_due():
                # ★ 每 `peek_every` 个点**关图一拍**（让徽章/拾取面板/指引线有机会被看见）
                # ★★★★ 2026-10-16（坑②修复）：判据从 `idx % peek_every == 0` 改**累计制**
                #   （「距上次关图已推进 ≥ peek_every 个点」，见 `_peek_due`）。
                #   为什么（_s3 实锤，交接坑②）：批量跳一次 `idx += 1+extra`（≥3），
                #   常常**整段越过**所有模 6 的点 ⇒ "关图看世界"一次不触发 ⇒
                #   `_check_statue`（只在关图时机跑）几乎不跑 ⇒ 绿4 漏检。
                #   累计制下**跳得越猛越快触发**；正常逐点推进时行为与旧判据几乎一致。
                self._last_peek_idx = self.idx
                self.release(ctx, act)
                self._say("[室内路线] 点 %d/%d：**关图看世界一拍**"
                          "（徽章只有地图关着才检测得到）" % (self.idx, len(self.wps)))
                return False
            else:
                return True

        # ---- 朝路点走一步（复用 MapWalker 的方向规划 + 行进间保持）----
        # ★★★ 2026-10-02 真机修（route4 实锤"**只有一个轴动**"）：
        #   路线模块原来自己 `MapWalker(log=...)` —— **吃不到 `EntryNode` 每局做的
        #   方向自校准**（那局的标定结果是 `W=(+39,-1) D=(+1,+30)`，即 W 走 x、D 走 y）。
        #   后果（route4 诊断日志）：**玩家 y 恒为 539~540**、只有 x 在变，
        #   余距一直 220~250px 不收敛 ⇒ 每点都"超时"⇒ 32 次空跳过。
        #   ⇒ **必须复用 `EntryNode` 那个带标定的 walker**：优先从 ctx 上取
        #     （`EntryNodeState` 会把它的 walker 挂上来，见 `_share_walker`）。
        walker = getattr(ctx, "_route_walker", None) or getattr(ctx, "entry_walker", None)
        if walker is None:
            from .node_nav import MapWalker
            walker = MapWalker(log=self.log)
            try:
                ctx._route_walker = walker
            except Exception:
                pass
            self._say("[室内路线] ⚠️ 没拿到节点导航的 walker（含每局方向标定）"
                      "→ 本模块用**默认键位映射**（可能只有一个轴生效）")
        elif self.idx != self._diag_wp and self.log:
            self._say("[室内路线] 复用节点导航的 walker："
                      "vec_w=%s vec_d=%s" % (getattr(walker, "vec_w", None),
                                             getattr(walker, "vec_d", None)))
        keys = walker.plan(ex, ey, float(getattr(walker, "dead_px", 9.0)))
        if not keys:
            return True
        # ★★ 2026-10-02（自查发现的硬 bug）：**地图保持开着**，别每拍关开。
        #   旧写法是「读完就 `close_map`，按键前又 `open_map`」——同一拍内关了又开，
        #   纯无用功（每次开关图 ~1s，153 点会把整局时间耗光），
        #   而且**地图关着的瞬间按 WASD 不产生位移**（本游戏"地图开着才能按 WASD 走"）。
        #   正解 = `MapWalker.walk_to` 已验证的模式：**一次开图 → 连续多拍走位 → 收尾才关**。
        #   实现：`self._map_open` 标记跨拍持有；只有"让位/收尾"才关（见 `release`）。
        if not self._map_open:
            if not _nav.open_map(ctx, act, log=self.log):
                return True
            self._map_open = True
            self._note_map_reopened()      # ★ 视图可能被重置 ⇒ 待重切 + 重置预算
            if self.open_wait > 0:
                time.sleep(self.open_wait)
        motion = getattr(ctx, "motion", None)
        if motion is not None:
            want_k = set(keys)
            if want_k != getattr(ctx, "_route_held", set()):
                motion.move(forward=int("w" in want_k) - int("s" in want_k),
                            strafe=int("d" in want_k) - int("a" in want_k), run=False)
            try:
                ctx._route_held = set(want_k)
            except Exception:
                pass
            act(ctx, "[室内路线] 点 %d/%d 前进（%s）"
                % (self.idx + 1, len(self.wps), "+".join(sorted(want_k))),
                True, lambda *a, **k: True)
        return True

    def _scan_doors(self, ctx, d, cx, cy):
        """★③ 门状态扫描 ——「主动开门」的情报层。

        ★★★★ 2026-10-20 凌晨（_s24 实锤·节流错配）：**每拍都扫，只节流日志**。
          旧版 3s 节流连缓存一起节流 ⇒ 玩家走进 `door_open_px` 带内的瞬间往往
          没有新鲜门位 ⇒ 主动开门轮不到、卡住分支（3.5s）先触发。
          `read_doors` 是 ~2ms 的 cv2 运算 ⇒ 每拍跑无压力；**日志**才需要节流：
          门集合（状态+24px 网格坐标）没变 ⇒ 距上次日志 >`door_scan_every` 秒
          才再报；变了（新门/开门翻转）⇒ 立即报。
        门控：`door_scan_on`；视图口径 = 路点口径（坐标不一致的读数没意义）。
        ⚠️ 全览图**随玩家平移**（两样本同门坐标差 ~106px）⇒ 日志里连同
           当帧玩家位置一起报「相对偏移」，跨帧可比的是**相对量**（Δ 平移不变）。
        ⚠️ 异常吞掉：门情报**不是主线必要环节**，不能拖垮路线（同 `_check_statue` 纪律）。
        """
        if not self.door_scan_on:
            return
        if self.expect_view and d.get("view") != self.expect_view:
            return
        from .door_state import read_doors, REF_PLAYER_AREA
        # ★ 缩放档比例尺（_s25 真因修复）：门/玩家标记随地图缩放档等比缩放，
        #   面积窗按当帧玩家标记面积换算（玩家 area 读不到 ⇒ 保守用样本档 1.0）。
        pl = d.get("player") or {}
        pl_area = float(pl.get("area") or 0) if isinstance(pl, dict) else 0.0
        scale = (pl_area / REF_PLAYER_AREA) if pl_area > 0 else 1.0
        try:
            doors = read_doors(getattr(ctx, "frame", None), scale=scale)
        except Exception as e:                              # noqa: BLE001
            self._say("[室内路线] 门状态扫描异常：%s" % e)
            return
        if not doors:
            self._doors_live = []       # 本拍画面无门 ⇒ 缓存清空（别拿旧 Δ 乱开门）
            return
        # ★ 主动开门的情报：Δ=门-玩家（同帧读出，**平移不变**——地图平移时
        #   门标记与玩家标记同步移动，Δ 跨拍可比；玩家真实移动才改变 Δ）。
        self._doors_live = [(door["xy"][0] - cx, door["xy"][1] - cy, bool(door["open"]))
                            for door in doors]
        self._door_scale = scale   # ★ 触发带 door_open_px 也要按缩放档换算（见下）
        # ---- 日志节流：门集合没变 ⇒ 距上次 >door_scan_every 秒才再报 ----
        sig = tuple(sorted((door["open"], int(door["xy"][0]) // 24,
                            int(door["xy"][1]) // 24) for door in doors))
        now = time.time()
        if sig == self._door_log_sig and now - self._door_last_scan < self.door_scan_every:
            return
        self._door_log_sig = sig
        self._door_last_scan = now
        parts = ["%s@(%.0f,%.0f)Δ(%.0f,%.0f)轴%.0f°"
                 % ("开" if door["open"] else "关",
                    door["xy"][0], door["xy"][1],
                    door["xy"][0] - cx, door["xy"][1] - cy, door["angle"])
                 for door in doors]
        self._say("[室内路线] 🚪 门×%d：%s（玩家(%.0f,%.0f)）"
                  % (len(doors), " ".join(parts), cx, cy))

    def _try_open_nearby_door(self, ctx, act, cx, cy):
        """★③ 主动开门：扫描缓存里有**关门**且玩家进入带内 ⇒ 关图按 F。

        返回 True = 本拍占用（F 已按，等 `door_f_wait` 后下一拍重评）。
        ⚠️ 与卡住分支（door_f）互补：那里是**撞门才开**（每门多耗 ~10s 判据），
           这里是**接近就开**（_s22/_s23 门阵 14 次卡门的两局数据支撑）。
        ⚠️ 防抖三件套：冷却 `door_open_cooldown` / 每局上限 `door_open_max_count`
           / 已开门（open=True）天然不触发。F 失败 ⇒ 门仍关 ⇒ 冷却后再试。
        """
        if self._door_open_count >= self.door_open_max_count:
            return False
        now = time.time()
        if now < self._door_open_until:
            return False
        best = None
        # ⚠️ door_open_px 是**屏幕距离**口径（与 arrive_px=55 同源）——路点档下
        #   60px 屏幕 ≈ 贴脸世界距离（_s25 frame_00081 实测 dist=48 命中）。
        #   缩放换算只作用于 read_doors 的**面积窗**，不作用于此距离带。
        for (dx, dy, open_) in self._doors_live:
            if open_:
                continue                      # 已开的门（斜）不触发
            dist = math.hypot(dx, dy)
            if dist > self.door_open_px:
                continue
            if best is None or dist < best[0]:
                best = (dist, dx, dy)
        if best is None:
            return False
        dist, dx, dy = best
        self._door_open_count += 1
        self._door_open_until = now + self.door_open_cooldown
        self._say("[室内路线] 🚪 **主动开门**：关门在 Δ(%.0f,%.0f) 距 %.0fpx（≤%.0f）"
                  "→ 关图%s（本局第 %d 次，冷却 %.0fs）"
                  % (dx, dy, dist, self.door_open_px,
                     "按 F" if not self.door_bubble_gate else "对门读气泡",
                     self._door_open_count, self.door_open_cooldown))
        self.release(ctx, act)                # 门交互必须关图（用户 21:06 实锤）
        if not self.door_bubble_gate:
            # D006 旧行为：裸按 F（_s32 实锤：玩家背对门时无气泡、F 无效——仅作回退保留）。
            if getattr(ctx, "inp", None) is not None:
                ctx.inp.key_tap("f")          # 键盘事件不受无鼠标模式影响
            if self.door_f_wait > 0:
                time.sleep(self.door_f_wait)
            return True
        # ★ T3 用户知识：面朝门 + 气泡在才按 F（无气泡就朝门走一小步再读）。
        self._face_door_and_press(ctx, dx, dy)
        return True

    def _face_door_and_press(self, ctx, dx, dy, fallback_xy=None):
        """★ T3 用户知识落地：F 开门要「**面朝门的方向** + **开门提示气泡**出现」。

        _s32 破案：4 次「关图裸按 F」同一门 0 开（dist 49~53px ≈ 有效案例 48px）
        ——玩家朝北走位、门在正东（Δ(48..52,0)），裸 F 时**背对门** ⇒ 没气泡
        ⇒ F 无效一拍。修法 = 关图后先读气泡、不在就**朝门走一小步**再读：

          循环（有界 `door_bubble_tries` 步）：
            ① 抓帧 → `hud.hud_present` 局内闸（同 `_check_statue` 纪律）
              → `DoorPromptReader.read`（固定屏位手形/门形三模板）；
            ② `present` 且 kind ∈ `DOOR_PRESSABLE`（gate/indoor_shut）→ 按 F 收工；
               kind == "indoor_opened"（已开门字形）→ **绝不按**（会把门关回去，
               2026-09-28 真机实锤），收工；
            ③ 无气泡/字形不认 → `walker.plan(dx,dy)` 选键朝门走一小步
              （角色转向移动方向 ⇒ 转向门；距离已在 `door_open_px` 带内，
              方向才是主变量）→ 回 ①。
          上限仍无气泡 ⇒ 诚实放弃本轮（冷却已设，不会贴身重试风暴）。

        返回："pressed"（按了 F）/ "opened"（门已开）/ "giveup"（放弃不按）。
        ⚠️ 走位发生在**地图已关**之后（release 已完成）⇒ 不违反「开图只发 WASD」。
        """
        from .hud import DoorPromptReader, DOOR_PRESSABLE
        from . import hud as _hud
        if self._door_prompt is None:
            self._door_prompt = DoorPromptReader()
        if self.door_bubble_settle_sec > 0:
            # 等关图动画走完再读（门F稳定帧同款教训：0.35s 后仍 hud_present=False）。
            time.sleep(self.door_bubble_settle_sec)
        walker = getattr(ctx, "_route_walker", None) or getattr(ctx, "entry_walker", None)
        motion = getattr(ctx, "motion", None)
        inp = getattr(ctx, "inp", None)
        grab = getattr(ctx, "grab", None)
        tries = max(1, int(self.door_bubble_tries))
        # ★★★★ 2026-10-21 凌晨（_s37 取证日志上线即破案，两种形态分清）：
        #   ① 等待步**不消耗读数预算**：点 43 的六步里 5 步耗在关图动画上
        #     （hud_ref 116→103→90→100→114 渐变），只剩 1 次真读数——tries 是
        #     「读数机会」，不该被动画吃掉。等待步独立上限 `door_bubble_wait_tries`
        #     （0.35s×10=3.5s，防关图动画异常时死等）。
        #   ② 无近门 Δ 时的走步方向：点 34/37/40 门扫描缓存里没有 ≤150px 关门
        #     （dx=dy=0 不走步）⇒ 角色没转向门 ⇒ 气泡必不出现。改用 **fallback
        #     方向**（卡住路点的目标 Δ）——朝目标走一步 = 自然转向挡路的门。
        wait_max = max(0, int(self.door_bubble_wait_tries))
        reads_left = tries
        wait_used = 0
        _i = 0
        _walk_dx, _walk_dy = dx, dy
        if (abs(_walk_dx) <= 1 and abs(_walk_dy) <= 1) and fallback_xy:
            try:
                _walk_dx, _walk_dy = float(fallback_xy[0]), float(fallback_xy[1])
            except Exception:                 # noqa: BLE001
                pass
        while reads_left > 0:
            if callable(grab):
                try:
                    grab()                    # 门F稳定帧同款：先重抓，别读旧帧
                except Exception:             # noqa: BLE001
                    pass
            frame = getattr(ctx, "frame", None)
            out = None
            _hud_state = None
            _ref = None
            if frame is not None:
                try:
                    _hud_state = _hud.hud_present(frame)
                    if _hud_state is True:
                        out = self._door_prompt.read(frame)
                except Exception as e:        # noqa: BLE001
                    self._say("[室内路线] 门气泡读取异常（本步跳过）：%s" % e)
                try:
                    _ref = _hud.hud_ref(frame)   # 只为取证日志；炸了不碰读数主链
                except Exception:             # noqa: BLE001
                    _ref = None
            # ★ 取证日志（每步一行）：hud/ref/气泡三要素 + 等待计数。
            #   hud=False + ref 30~50 = 地图层残留实锤（局内 185+）——没有这行，
            #   "六步未见气泡"到底是没气泡还是没读上，永远无法从日志分辨。
            if self.door_bubble_hud_wait_sec > 0:
                _bubble_txt = ("在(%s,%.2f)" % (out.get("kind"),
                                                float(out.get("kind_score") or 0.0))
                               if out is not None and out.get("present")
                               else ("无(score %.2f)" % float(out.get("kind_score") or 0.0)
                                     if out is not None else "未读"))
                self._say("[室内路线] 🚪 门读数 %d/%d（等 %d/%d）：hud=%s ref=%s 气泡=%s"
                          % (_i, tries, wait_used, wait_max, _hud_state,
                             "%.0f" % _ref if _ref is not None else "?",
                             _bubble_txt))
            # ★ hud 未就绪（关图动画/地图层残留）⇒ 不盲走，等一拍重抓：
            #   画面未知时朝门走步是盲走（可能顶门框/撞怪）。等待**不消耗**
            #   读数预算（_s37 点 43：六步里 5 步耗在动画上，只剩 1 次真读）。
            if out is None and _hud_state is not True \
                    and self.door_bubble_hud_wait_sec > 0:
                if wait_used >= wait_max:
                    break                       # 等待预算耗尽，诚实放弃
                wait_used += 1
                time.sleep(self.door_bubble_hud_wait_sec)
                continue
            reads_left -= 1
            _i += 1
            if out is not None and out.get("present"):
                kind = out.get("kind")
                if kind == "indoor_opened":
                    self._say("[室内路线] 🚪 气泡=**已开门**字形（分 %.2f）→ 不按"
                              "（防把刚开的门关回去）"
                              % float(out.get("kind_score") or 0.0))
                    return "opened"
                if kind in DOOR_PRESSABLE:
                    if inp is not None:
                        inp.key_tap("f")      # 键盘事件不受无鼠标模式影响
                    if self.door_f_wait > 0:
                        time.sleep(self.door_f_wait)
                    self._say("[室内路线] 🚪 **气泡在**（%s，字形分 %.2f）→ 按 F"
                              % (kind, float(out.get("kind_score") or 0.0)))
                    return "pressed"
                # kind=None：亮度够但字形不认 ⇒ 保守不按（同 interact 的纪律），继续对门。
            # 无气泡 ⇒ 朝门走一小步：把角色转向门（面朝门是气泡出现的先决条件）。
            #   ★ 无近门 Δ 时用 fallback 方向（卡住路点的目标 Δ）——朝目标走一步
            #     = 自然转向挡路的门（_s37 点 34/37/40：dx=dy=0 不走步 ⇒ 气泡必不出现）。
            if motion is not None and walker is not None \
                    and (abs(_walk_dx) > 1 or abs(_walk_dy) > 1):
                try:
                    keys = walker.plan(float(_walk_dx), float(_walk_dy), 0.0)
                except Exception:             # noqa: BLE001
                    keys = None
                if keys:
                    want_k = set(keys)
                    motion.move(forward=int("w" in want_k) - int("s" in want_k),
                                strafe=int("d" in want_k) - int("a" in want_k),
                                run=False)
                    if self.door_face_step_sec > 0:
                        time.sleep(self.door_face_step_sec)
                    motion.move(forward=0, strafe=0, run=False)
        self._say("[室内路线] ⚠️ 对门 %d 步仍**未见开门气泡**（等待 %d 步）→ 本轮不按 F"
                  "（可能未朝向/距离不足/门类型不同；冷却后再试，卡住分支兜底）"
                  % (tries, wait_used))
        return "giveup"

    def _stuck_door_f(self, ctx, act, fallback_xy=None):
        """★★ 卡住分支的「疑似门挡路 → 开门」（2026-10-19 _s19 立项），
        2026-10-20 傍晚升级为**气泡门控**（T3 用户知识）。

        _s33 实锤：本分支沿用旧盲 F，一局 7 次「已关图按 F」**0 开** —— 盲 F
        无气泡必无效（玩家哪怕贴着门，背对/侧对都不出气泡）。

        流程：
          ① `release()`（松键 + 关图；若顺带触发绿4 雕像交互 ⇒ 不再按 F）；
          ② 挂起 `_statue_recheck_pending`（_s25/_s28 结论：下一拍开图前补识别）；
          ③ `door_bubble_gate` 开（T3 默认）⇒ 复用 `_face_door_and_press`：
             `_doors_live` 里有 Δ≤150px 的关门才做朝向走位（方向不明就只读气泡
             不盲走）；气泡在且可按才按 F；无气泡 ⇒ "giveup"（调用方落回
             脱困/跳点，**不再盲按**）。
             `door_bubble_gate` 关（D006）⇒ 原裸按 F（旧行为逐字节保留）。
        返回："statue"（release 顺带做了雕像交互）/ "pressed" / "opened" / "giveup"。
        """
        _statue_hit = self.release(ctx, act)             # 松键 + 关图（门交互前提）
        if _statue_hit:
            return "statue"
        # ★★ 2026-10-20 下午（_s25/_s28 实锤·两次迭代）：门阵段（点 20~31）推进全靠
        #   门 F/跳点 ⇒ 「关图看世界」整段不触发 ⇒ 绿4 识别没有时机。release 后立即
        #   识别读到**关图过渡帧** ⇒ **挂起标志**，下一拍开图前（画面必稳）补识别。
        if self.door_f_wait > 0:
            self._statue_recheck_pending = True
        if not self.door_bubble_gate:
            # D006 旧行为：公告日志（调用方已发）+ 裸按 F + 等 door_f_wait，
            # 与 2026-10-19 版逐拍对齐；不再额外发日志（旧指纹 = 每卡点一行公告）。
            _tap = getattr(getattr(ctx, "inp", None), "key_tap", None)
            if callable(_tap):
                try:
                    _tap("f")
                except Exception as _e:                  # noqa: BLE001
                    self._say("[室内路线] F 开门发键异常（忽略，走跳点老路）：%s" % _e)
                if self.door_f_wait > 0:
                    time.sleep(self.door_f_wait)         # 旧行为：按完等 door_f_wait 再重评
            else:
                self._say("[室内路线] ⚠️ 想按 F 开门但 ctx.inp.key_tap 不可用 → 跳过")
            return "pressed"
        # ★ T3 气泡门控：取扫描缓存里最近的关门 Δ 做朝向（方向不明则只读气泡）。
        best = None
        for (ddx, ddy, open_) in (self._doors_live or []):
            if open_:
                continue
            d = math.hypot(ddx, ddy)
            if best is None or d < best[0]:
                best = (d, ddx, ddy)
        if best is not None and best[0] <= 150.0:
            return self._face_door_and_press(ctx, best[1], best[2])
        # ★ 无 ≤150px 近门 Δ（_s37 点 34/37/40 形态）：走步方向交给 fallback
        #   （卡住路点的目标 Δ——朝目标走一步 = 自然转向挡路的门）。
        return self._face_door_and_press(ctx, 0.0, 0.0, fallback_xy=fallback_xy)

    def _peek_due(self):
        """★ 该不该「关图看世界一拍」？—— 距上次关图**已推进 ≥ peek_every 个点**。

        ★★★★ 2026-10-16（坑②修复）：旧判据 `idx % peek_every == 0` 是**对齐模**，
          批量跳（卡住批量跳 `idx += 1+extra`、lookahead 前瞻推进、越过终点封顶）
          常常**整段越过**所有模 6 的点 ⇒ 永不触发 ⇒ `_check_statue` 几乎不跑
          ⇒ 绿4 漏检（`_s3` 实锤：批量跳 6 次、关图看世界 0 次）。
        累计制 = 「自上次关图以来推进了几个点」，**跳得越猛越快触发**；
        正常逐点推进时与旧判据几乎一致（每 6 个点一拍）。
        ⚠️ 触发方（tick 到达分支）负责把 `_last_peek_idx` 推到当前 `idx`。
        """
        return self.peek_every > 0 and \
            self.idx - self._last_peek_idx >= self.peek_every

    def _dwell_tick(self, now):
        """★ 跨事件累计停留（wp_dwell_max）—— 返回 True = 超限（调用方强制跳过）。

        ★★★★ 2026-10-16（_s4/_s5 实锤）：`wp_timeout` 的 dwell（`_wp_t0` 起算）
          会被 Loot/试步/绕障/开图事件**反复重置**，加上微动不断清零零位移判据
          ⇒ 卡点**无出口**（点 128 磨 8 分钟）。本判据按路点 idx **跨事件累计**，
          **不被任何事件重置**（只有 idx 推进才归零）。
        ⚠️ 时钟跳变/长阻塞（dt<0 或 >10s）不累计，防一次异常冲爆累计值。
        ⚠️ `wp_dwell_max=0` ⇒ 恒 False（旧行为，D006）。
        """
        if self.wp_dwell_max <= 0:
            return False
        if self._dwell_idx != self.idx:
            self._dwell_idx = self.idx
            self._dwell_acc = 0.0
            self._dwell_last_t = now
            return False
        dt = now - (self._dwell_last_t
                    if self._dwell_last_t is not None else now)
        self._dwell_last_t = now
        if 0.0 <= dt <= 10.0:
            self._dwell_acc += dt
        return self._dwell_acc >= self.wp_dwell_max

    def _adv_dist(self, cx, cy):
        """自上次**确认推进**以来，玩家在地图上移动了多少 px。

        ⚠️ 与 `_pos_hist`（卡死判据的输入）**分开算**：那个会被每次推进清零，
        而本量要回答的是"**这次**推进到底有没有走过路" —— 用它自己那条链才不会被污染。
        没有基准（本局第一次）时返回 `+inf` ⇒ **第一次到达永远放行**
        （否则开局那一下会被误判成"站着吞点"，把首点也跳过）。
        """
        if self._last_adv_pos is None:
            return float("inf")
        return math.hypot(cx - self._last_adv_pos[0], cy - self._last_adv_pos[1])

    def _advance_ok(self, cx, cy, now):
        """这次"到达"能不能算数（P0-2「推进确认」，语义见 config 同名段）。

        **唯一条件**：自上次**确认推进**以来，玩家在地图上真的移动过
        （位移 ≥ `arrive_px × advance_confirm_min_ratio`，默认 **27.5px**）。
        没有基准（本局第一次到达）⇒ 放行。

        ⚠️ 为什么阈值取 27.5px 而不是别的：
          · 路点相邻间距**中位 21.2px** ⇒ 必须明显大于它，否则"一路走到底"
            会被判成"没动"（正常走位一步 ≈39px，留有余量）；
          · 又必须明显小于 `arrive_px`(55)，否则"在到达带内绕小圈"也算数。
          27.5 = 21.2×1.3，落在两者中间。

        ⚠️⚠️ 曾经这里**还有一条**"在同一处待够 `advance_confirm_stuck_sec` 也放行"
           —— 被本班自己的回归**证伪并删掉**：
             · 那是给"合法的原地停留路点"留的口子，但**它同时是卡死时的泄漏口**：
               真卡住时每 1.5s 就放行一次 ⇒ 153 点 ≈ 4 分钟照样被"站着吞完"；
             · 而且它**没有必要** —— 真的走不到的点，既有 `max_stuck`（连续零位移）
               与 `wp_timeout`（单点停留上限）**本来就会把它跳过**（有界、且会记日志），
               跳过密集路点里的一个（间距 21px）对整圈毫无影响。
          ⇒ **少一条放行条件 = 少一条泄漏路径**。`now` 参数保留（签名稳定 + 将来可用）。
        """
        return self._adv_dist(cx, cy) >= \
            self.arrive_px * self.advance_confirm_min_ratio

    def _skipped(self, ctx, act):
        """记一次"跳过路点"，并在**连续跳过超限**时停手。返回 True = 本拍应结束。

        ★★★★ 2026-10-02 P0-2 第二条（见 config `max_skip_streak` 段）：

        为什么要它：推进 idx 有两条路 —— ① `到达`（已由「推进确认」管住）
        ② `跳过`（不可达 / 卡住），而 ②**不经过"到达"判据**。
        真机实锤（`logs/_p0_live1.stdout.log` 22:35:42~47）：`点 45..63` **连跳 19 个**
        全是"不可达（死胡同/全被挡）"，7 秒刷完 19 个点 —— 这同样能制造"绕完一圈"的假象。

        语义：连续跳过 N 个 ⇒ 说明**地图判据/定位出了系统性问题**（不是"这一个点走不到"）
        ⇒ 停止接管、交还上层（让它重新定位/重开图），冷却 `skip_cooldown_sec` 后再接着走。
        ⚠️ **不重置进展**：冷却后从**当前 idx** 继续，不是从 0 重来（否则永远在原地）。
        ⚠️ **真实推进过的点会把计数清零**（在到达分支里），所以正常走位不会误触发。
        ⚠️ `max_skip_streak=0` ⇒ 恒不触发（旧行为，D006）。
        """
        self._skip_streak += 1
        if self.max_skip_streak <= 0 or self._skip_streak < self.max_skip_streak:
            return False
        if self.log:
            self._say("[室内路线] ⚠️ **连续跳过 %d 个路点**（不可达/卡住）"
                      "⇒ 怀疑地图判据或定位出了系统性问题 → "
                      "**交还控制权**，冷却 %.0fs 后从点 %d/%d 继续"
                      % (self._skip_streak, self.skip_cooldown_sec,
                         self.idx + 1, len(self.wps)))
        self._skip_streak = 0
        # ★★★★★ 2026-10-22 夜班（_s46/_s48 实锤）：**连续跳过 ⇒ 黑名单一起作废**。
        #   为什么必须清：这条兜底的语义是「连跳这么多 = 判据/定位系统性坏了」，
        #   而黑名单正是**由那些判据产出的**。带着它冷却 8s 再继续，等于
        #   「用坏掉的判据的下游产物去继续判」——_s48 实测：18:44:35 触发过一次
        #   本兜底，之后仍从点 61 一路连跳到 76，直到迷失。
        #   ⚠️ **可回退**（D006）：`wp_block_chain_reset=False` ⇒ 旧行为（保留黑名单）。
        if self.wp_block_chain_reset and self._wp_blocked:
            _n = len(self._wp_blocked)
            self._wp_blocked = []
            if self.log:
                self._say("[室内路线]   ↳ **黑名单一并作废**（%d 条）—— 连续跳过说明"
                          "产出它的判据已不可信，不许继续用它短路" % _n)
        self._skip_until = time.time() + self.skip_cooldown_sec
        self.release(ctx, act)
        return True

    def _check_statue(self, ctx, act):
        """★ 关图时机：**主动识别区域**，绿4 ⇒ 雕像交互（流程 01+04）。

        ⚠️ 识别**不确定**（相似度 < 0.70）⇒ 不动（不硬认，同 `_is_statue` 的纪律）。
        ⚠️ 异常一律吞掉（绿4 检测**不是主线必要环节**，不能拖垮路线）。
        ★★★★ 2026-10-16（坑①修复）：**局内前置闸 + 新鲜帧**。
          离线探针实锤（交接坑①）：`_s3_frames/frame_00003` 是**归宿大厅**，
          却被识别器判成 绿7（相似度 0.744 且"可信"）——区域直方图原型
          **只为 1920x1080 局内画面而造**，非局内帧喂进去就是乱认 ⇒ 会乱按 F。
          ⇒ 识别前必须过 `hud.hud_present`：
            `False`（大厅/桌面/菜单/**地图覆盖层**）或 `None`（尺寸不对、读不到基准）
            都**跳过识别**（不硬认）。`None` 别当 True 用 —— 尺寸不对时
            直方图原型同样不可信（同一套写死像素的思路，见 `hud.py` 顶部铁律）。
        """
        try:
            from core.region_nav import RegionNav
            if getattr(self, "_region_nav", None) is None:
                self._region_nav = RegionNav()
            # ★ 新鲜帧：`release`/`close_map` 的成功路径虽会重抓，但**不依赖调用方契约**
            #   —— 自己 grab 一帧（地图刚关的话，拿到的才是关图后的 3D 世界画面）。
            grab = getattr(ctx, "grab", None)
            if callable(grab):
                grab()
            frame = getattr(ctx, "frame", None)
            if frame is None:                     # 没帧 ⇒ 闸挡下（hud_present 会炸）
                self._gate_say(None)
                return False
            from core import hud
            try:
                hp = hud.hud_present(frame)
            except Exception:                     # 非画面帧（尺寸不对等）⇒ 读不到基准
                hp = None
            if hp is not True:
                self._gate_say(hp)
                return False
            rid, d, ok = self._region_nav.locate(frame)
            if not (ok and rid == "绿4"):
                return False
            from core import statue
            self._say("[室内路线] 识别到 **绿4（雕像房间）** 相似度 %.2f → 雕像交互"
                      "（流程 01+04：按 F → 等外圈）" % d)
            statue.interact_statue(ctx, act, log=self._say)
            return True
        except Exception as _e:                          # noqa: BLE001
            self._say("[室内路线] 绿4 检测异常（忽略，不影响路线）：%s" % _e)
            return False

    def _gate_say(self, hp):
        """★ 坑①：局内闸挡下时的日志（**节流 10s**，防刷屏）。"""
        now = time.time()
        if now - getattr(self, "_statue_gate_t", 0.0) < 10.0:
            return
        self._statue_gate_t = now
        self._say("[室内路线] 区域识别被**局内闸**挡下（hud_present=%s）→ 不识别不硬认" % hp)

    def release(self, ctx, act):
        """收尾/让位：关掉地图并松开按着的键（本模块持有的资源必须交还）。

        调用时机：① 走完整圈 ② 要让位给跟线/战斗 ③ 本局结束/异常退出。
        返回：本次关图**是否触发了雕像交互**（绿4 → `interact_statue` 已按过 F），
              供调用方避免紧接着重复按 F（2026-10-19 门 F 开门分支用；旧调用点忽略返回值）。
        """
        from . import nav as _nav
        held = getattr(ctx, "_route_held", set())
        if held:
            motion = getattr(ctx, "motion", None)
            if motion is not None:
                try:
                    motion.move(forward=0, strafe=0, run=False)
                except Exception:
                    pass
            try:
                ctx._route_held = set()
            except Exception:
                pass
        if self._map_open:
            try:
                _nav.close_map(ctx, act, log=self.log)
            except Exception:
                pass
            self._map_open = False
            # ★★★★★ 2026-10-05：**关图时机主动识别区域**（绿4 ⇒ 雕像交互）★★★★★
            #   gap：`Loot._is_statue` 只在**按 F 时**检测（被动）⇒ 没遇到箱子就漏掉绿4。
            #   ⇒ 关图后的 3D 帧是**天然的识别窗口**（零额外开销）⇒ 主动识别。
            #   ⚠️ 用户流程 01→05：绿4 是**产出主力**（雕像解锁 → 刷宝箱）。
            return bool(self._check_statue(ctx, act))
        return False


_ROUTE = None


def route(cfg=None, log=None):
    """模块级单例（同 `NavBrain.brain()` 先例：跨状态/跨局复用，避免重复读盘）。"""
    global _ROUTE
    if _ROUTE is None:
        # ★★★★ 2026-10-03 14:2x（真机三局 _p4/_p5/_p6 同形态的**真因**，推翻"旧文件"猜想）：
        #   三局共同症状：`绕障不跳点` 触发 44 次/局、试步解卡**零触发**、
        #   `单例创建` 自标识**无输出**。同文件 885 行（绕障）与 1154 行（自标识）
        #   一有一无 ⇒ 排除"加载旧模块"；再查调用点发现：
        #   `Prepare.enter()` 里 `_ir.route().reset()`（states.py:749）以**空 cfg**
        #   **先创建**单例 ⇒ `IndoorRoute(cfg=None)` → `c={}` → `detour_on` 取
        #   `__init__` 默认值 **True**（config 里明明 `False`）；且创建时 `log=None`
        #   使自标识静默丢失；此后带 cfg 的调用（states.py:2082）走 `elif` **只更新 log，
        #   cfg 永远灌不进去** ⇒ 整局 detour_on=True ⇒ detour 分支先 `return True`
        #   ⇒ 试步解卡（排在其后）永远轮不到。
        #   ⇒ 修法①（本处，治本）：**创建单例时把 `config.INDOOR_ROUTE` 当基底**，
        #     传入 cfg 覆盖 —— 无参调用不再是"空 cfg"，参数永远有单一真源。
        #   ⇒ 修法②：自标识用 `print` 保底（独立于 `self.log`，铁定可见）。
        #   ⚠️ 教训（第三次同类"不对称初始化"）：**单例的参数注入要有单一真源**；
        #      "先到先得"的初始化就是定时炸弹。
        base = dict(getattr(config, "INDOOR_ROUTE", None) or {})
        if cfg:
            base.update(dict(cfg))
        _ROUTE = IndoorRoute(cfg=base, log=log)
        try:
            print("[室内路线] 单例创建：detour_on=%s unstick_on=%s calib_min_vec_px=%s "
                  "advance_confirm=%s lookahead=%s"
                  % (_ROUTE.detour_on, _ROUTE.unstick_on, _ROUTE.calib_min_vec_px,
                     _ROUTE.advance_confirm, _ROUTE.lookahead))
        except Exception:                                    # noqa: BLE001
            pass
    elif log is not None:
        _ROUTE.log = log
    return _ROUTE
