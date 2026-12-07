# -*- coding: utf-8 -*-
"""导航决策层：**不是走录好的路线，而是每步都重新看、重新决定**。

问题（2026-09-28 试跑的实证）：
    `tasks/states.py::Explore._do_search` 是**盲扫** —— 原地转 165° → 直走 1.2m
    → 再转 → …。它对自己**在哪、要去哪**一无所知。线一丢，整局剩下的时间就交给运气。

本模块的答案：**把 G 地图当全局传感器**。
    `core/hud.py::MapReader` 能从**一张开图帧**里同时读出：
        · `player`  我在地图上的位置
        · `chests`  大宝箱图标的位置   ← **同一个坐标系**
    ⇒ 有"我"、有"目标" ⇒ 就有**向量** ⇒ 就有**决策**（而不是转圈撞运气）。

★ 难点：**朝向判据没有落地**。
   `MapReader` 头注释写得很死：视野扇形试过两种信号，**验证失败**（白竖条是玩家剪影；
   深灰三角色段在 15 个样本上从 7° 散到 356°）。没有朝向 ⇒ 算出来的"目标向量"是
   **地图坐标**里的，没法直接变成"该转多少度"。
★ 破法（本模块的核心）：**自校准** —— 不猜朝向，**量**出来：
     ① 开图记下 P0（我在地图上的位置）
     ② 按 W **前进一小步**
     ③ 再开图记下 P1
     ⇒ `ΔP = P1 - P0` 正是"**按着 W 时我在地图上往哪走**" = 当前朝向在地图上的方向。
     于是"从当前朝向转到目标"的角 = `angle(目标 - P1) - angle(ΔP)`。
   这**绕开了朝向判据**，而且对"地图是不是北朝上"**不敏感** ——
   只要地图在采样瞬间不自转（或转得慢），这个**差角**就成立。
   ⚠️ 前提是**地图坐标系与世界方向固定对齐**（地图不随玩家旋转）。若实际会转，
      本方法仍能收敛（差角只依赖两次采样之间地图没转），但收敛会慢 —— 见 `turn_sign` 自适应。

★ 闭环修正：
   每走一段就**再开图一次**，用"新的位置 - 上次的位置"当作新的 ΔP → 重新算转角。
   所以它不是"算一次走到底"，而是**边走边修**。若连续两轮离目标更远（`err_streak`），
   说明转向符号反了 → **自动翻转** `turn_sign`（这样连"哪个方向是左"都不用假设）。

⚠️ 本模块是**新机制**。首次真机使用前必须用 `tools/nav_probe.py` 标定：
   每次开图能不能**稳定**读到 `player` / `chests`。
   标定通过前 `config.NAV["enabled"]` 保持 **False** → `Explore` 继续走原来的盲扫。
"""

import math
import time

import config

# 地图 reader 是**单例**（模板解码是文件 IO，别每次采样都重建）。
_READER = None

# ★ 2026-10-01 **可回退开关（D006）**：导航要求"读到的视图必须是「我的位置」"。
#   为什么要有这个门：全览视图**也画**玩家标记（旧注释写"不画"已被实测推翻），
#   但全览那段面积带（60~340px）的**假阳率尚未标定**（手头没有"全览且人不在关卡"的帧）。
#   拿未标定的检测当导航的 `here` ⇒ 一旦假阳就是"朝错误位置寻路"。
#   ⚠️ **开关本体在 `config.MAP_VIEW_MYPOS_GATE`**（三个模块共读一处，免得漏改），
#      默认 **False** = 保持改动前行为。理由与打开条件写在 config 那段长注释里。
def _view_gate_on():
    return bool(getattr(config, "MAP_VIEW_MYPOS_GATE", False))


def _reader():
    global _READER
    if _READER is None:
        from . import hud
        _READER = hud.MapReader()
    return _READER


def _gate(name, default=True):
    """读 `tasks.states.READY[...]` 的闸门值。

    为什么要绕这一下：`tasks.states` 会 import 本模块的调用方，**顶层 import 会成环**
    （它是在函数里 `from core import nav` 的，所以这里也能对称地在函数里回读）。
    闸门读不到时用 default（导航动作全是纯 UI/键位，且本模块自己还有 `NAV["enabled"]`
    这道总闸 → 默认放行是安全的）。
    """
    try:
        from tasks.states import READY
        return bool(READY.get(name, default))
    except Exception:
        return bool(default)


# ══════════════════════════════════════════════════════════════════════════
#  ★★ 位移测量：玩家标记 ΔP  vs  地图内容平移（2026-10-01 修「室内零产出」）★★
# ══════════════════════════════════════════════════════════════════════════
#  病（真机第 10 局 `logs/_f10.log` 实锤，这是整局产出为 0 的直接原因）：
#    本类的自校准与卡死判据**一直用玩家标记的屏幕位移 ΔP** 当"我走了多远"。
#    而**室内「我的位置」地图是「相机跟随玩家」的滚动视图** —— 玩家标记被钉在
#    屏幕固定处（同局三帧恒为 (1087,540)），ΔP **恒为 0**
#    ⇒ 6 次采样里 5 次误判「位移≈0（卡住或贴墙）」→ 退回随机盲扫 → 产出 0、迷失。
#
#  证据（三重独立测量，原始数字 `logs/_diag_indoor_root_cause.json`）：
#    ① 相位相关测内容平移 (+47.7,-32.5) → (+108.4,-133.6)，与暖棕房间框位移
#       (+47,-34) → (+109,-134) **逐像素吻合**；0→2 帧累积一致性 **0.0px**。
#    ② ECC 给旋转 **-0.19°**、缩放 x1.0031/y0.9966 ⇒ 室内视图**不旋转不缩放**
#       ⇒ 纯平移模型成立，相位相关是正确估计器。
#    ③ 室外对照 `logs/wasd_map_gt/03_cal_w→05_cal_a`：内容平移 **(0,0)**
#       而 ΔP = **(-64,-91)** ⇒ 室外视窗固定、ΔP 有效。
#    ⇒ **室内外是两种视图语义，两个信号互补**（这正是 `fuse_shift` 的依据）：
#        · 相机跟随（未顶到地图边界）→ 内容位移有效、ΔP≈0
#        · 视窗固定（室外 / 顶到边界）→ ΔP 有效、内容位移≈0
#      「取模长较大者」在两种情形下都自动选中对的那个；**两个都≈0 时**
#      正确地判成"真的没走动" ⇒ 真卡住仍能抓到，不伪报（这条是设计要害，别改）。
#
#  ⚠️⚠️ **内容位移与玩家位移方向相反**（相机跟着人走 ⇒ 人向右，地图内容在屏幕
#     上向左移）⇒ `player_shift_from_content()` 取**负号**。这个符号由
#     `tools/diag_map_scroll.py` 的"叠图红=A 绿=B"与房间框位移**同向**实测确认
#     （内容右移 47px ⇒ 房间框也右移 47px ⇒ 玩家实际向左走 47px）。


def panel_gray(img):
    """裁地图面板并转灰度（相位相关的输入）。读不到面板返回 None。

    ⚠️ 用 `hud.MAP_PANEL` 而不是自己写框 —— 面板范围只有一处定义，
       两处各写一份必然漂（本文件里 `MapReader` 也是同一个来源）。
    """
    if img is None:
        return None
    try:
        import cv2
        from . import hud
        x1, y1, x2, y2 = hud.MAP_PANEL
        roi = img[y1:y2, x1:x2]
        if roi.size == 0:
            return None
        return cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    except Exception:
        return None


def content_shift(a_gray, b_gray, min_resp=0.20, max_px=500.0):
    """两张**面板灰度图**之间的整体平移 `(dx, dy, resp)`；测不出返回 `None`。

    `dx>0` = 内容向右移动。用 `cv2.phaseCorrelate`（纯平移模型，
    已由 ECC 实测"室内视图不旋转不缩放"验证前提成立 —— 见本节长注释）。

    ⚠️ **汉宁窗压边缘**：地图面板外圈有渐隐边框，不压窗会让相关峰被边缘主导。
    ⚠️ `max_px` 挡住假峰：相位相关在**内容几乎不变**时会给一个随机小位移，
       而真正的大位移不会超过地图半径；超限直接判"测不出"让调用方走 ΔP。
    """
    if a_gray is None or b_gray is None:
        return None
    if a_gray.shape != b_gray.shape or a_gray.size == 0:
        return None
    try:
        import cv2
        import numpy as np
        ga = a_gray.astype(np.float32)
        gb = b_gray.astype(np.float32)
        h, w = ga.shape[:2]
        win = cv2.createHanningWindow((w, h), cv2.CV_32F)
        (dx, dy), resp = cv2.phaseCorrelate(ga * win, gb * win)
        dx, dy, resp = float(dx), float(dy), float(resp)
        if not (math.isfinite(dx) and math.isfinite(dy) and math.isfinite(resp)):
            return None
        if resp < float(min_resp):
            return None
        if math.hypot(dx, dy) > float(max_px):
            return None
        return dx, dy, resp
    except Exception:
        return None


def player_shift_from_content(shift):
    """内容位移 → **玩家**在地图上的位移（取负号；依据见本节长注释）。"""
    if shift is None:
        return None
    return (-float(shift[0]), -float(shift[1]))


def fuse_shift(delta_p, content_player, source="auto", min_px=4.0):
    """融合两条位移来源，返回 `(shift, which, note)`。

    `delta_p`        = 玩家标记的屏幕位移（`P1 - P0`）；`None` 表示读不到玩家
    `content_player` = 由内容位移反推的玩家位移；`None` 表示测不出内容位移

    规则（`source="auto"`）：
        · 两边都有 → **取模长较大者**（见本节长注释：两种视图下恰好互补）
        · 只有一边 → 用它
        · 都没有   → `None`（调用方按"测不出"走保守分支，**不猜**）

    `source="delta_p"` ⇒ **只认 ΔP**，与改动前逐字节等价（D006 回退开关）。
    `source="content"` ⇒ 只认内容位移（诊断用）。
    """
    src = str(source or "auto").lower()
    dp = None if delta_p is None else (float(delta_p[0]), float(delta_p[1]))
    cp = None if content_player is None else (float(content_player[0]),
                                              float(content_player[1]))

    if src == "delta_p":
        if dp is None:
            return None, "none", "指定只用 ΔP，但读不到玩家标记"
        return dp, "delta_p", "只用 ΔP（回退模式）"
    if src == "content":
        if cp is None:
            return None, "none", "指定只用内容位移，但这一对面板测不出"
        return cp, "content", "只用内容位移（诊断模式）"

    if dp is None and cp is None:
        return None, "none", "两条来源都测不出位移"
    if dp is None:
        return cp, "content", "读不到玩家标记 → 用内容位移"
    if cp is None:
        return dp, "delta_p", "内容位移测不出 → 用 ΔP"
    nd, nc = math.hypot(*dp), math.hypot(*cp)
    if nc > nd:
        return cp, "content", "内容位移 %.1fpx > ΔP %.1fpx → 用内容位移" % (nc, nd)
    return dp, "delta_p", "ΔP %.1fpx ≥ 内容位移 %.1fpx → 用 ΔP" % (nd, nc)


class NavBrain:
    """地图导航决策状态机。

    用法（`Explore` 里）：
        if config.NAV["enabled"]:
            handled, note = _nav(ctx).tick(ctx, now, self.act)
            if not handled:
                self._do_search(ctx)      # 导航空闲期 → 盲扫填空，不浪费时间
        else:
            self._do_search(ctx)

    `tick()` 返回 `(handled, note)`：
        handled=True  → 本帧已被导航接管（**不要再盲扫**）
        handled=False → 导航在冷却/未启动 → 调用方走自己的兜底
    """

    # 相位（phase）
    IDLE = 0        # 空闲（等下一次采样）
    OPEN0 = 1       # 按 G 开图（第一次，取 P0）
    READ0 = 2       # 等地图画完 → 读 P0 + 目标 → 关图
    CALIB = 3       # 前进一小步（让 P0/P1 之间有位移）
    OPEN1 = 4       # 按 G 开图（取 P1 / 校正）
    READ1 = 5       # 等 → 读 P1 → 算 ΔP 与目标角 → 关图
    TURN = 6        # 转过去
    WALK = 7        # 朝目标走一段
    BREAKOUT = 8    # 穿门：出不了出生/准备房间时，主动走动直到地图上出现玩家标记

    def __init__(self, cfg=None, log=None):
        c = dict(cfg or getattr(config, "NAV", {}) or {})
        self.open_key = c.get("open_key", "g")
        self.open_wait = float(c.get("open_wait", 0.8))
        self.min_gap = float(c.get("sample_min_gap", 4.0))
        self.calib_ticks = int(c.get("calib_move_ticks", 12))
        self.walk_ticks = int(c.get("walk_ticks", 45))
        self.arrive_px = float(c.get("arrive_px", 45))
        self.max_steps = int(c.get("max_steps", 8))
        self.turn_gain = float(c.get("turn_gain", 0.35))
        # 「我的位置」切换按钮的**图标中心**（不是文字）。空 → 不自愈（见 `_read_map`）。
        self.mypos_icon = tuple(c.get("mypos_icon") or ())
        # 切视图后等画面重绘的时长（秒）
        self.view_wait = float(c.get("view_wait", 0.6))
        # ★★ 位移来源（见本节开头的长注释；"delta_p" ⇒ 逐字节回退到改动前）。
        self.shift_source = str(c.get("shift_source", "auto") or "auto")
        self.content_min_resp = float(c.get("content_min_resp", 0.20))
        self.content_max_px = float(c.get("content_max_px", 500.0))
        # 上一次采样时的**地图面板灰度**（内容位移的基准；`None` = 还没有基准）。
        self._prev_panel = None
        # 上一拍位移的来源与两条来源的原始值（诊断/日志用，不参与判据）。
        self._shift_note = ""
        # ---- 穿门（出不了出生/准备房间时的主动脱离；见 BREAKOUT）----
        self.breakout_ticks = int(c.get("breakout_ticks", 55))   # 每轮直走几拍（≈2.4s @22.5Hz）
        self.breakout_rounds = int(c.get("breakout_rounds", 6))  # 最多走几轮
        self.stuck_th = float(c.get("stuck_th", 2.5))            # 撞墙判据（64x48 灰度帧差）
        self.stuck_after = int(c.get("stuck_after", 20))         # 起步宽限拍数：刚走 1 拍画面还没
                                                                 #   变化，别当撞墙（真机踩到：起步即"撞墙"）
        self.stuck_cd = int(c.get("stuck_cd", 30))               # 转向后的冷却拍数（防疯狂转）
        self.close_wait = float(c.get("close_wait", 0.35))       # 关图后等画面恢复
        # 关图的**兜底键**：G 被吞时换它（地图右上角 X 旁边写的就是 ESC）
        self.esc_key = str(c.get("close_key_fallback", "esc"))
        self.log = log
        # ★★ 2026-09-30 零靶冷却的**阈值**（见 `tick` 开头的长注释）——
        #   必须在 `__init__` 里从 `c` 读进 self：`tick`/`reset` 的作用域里**都没有 `c`**。
        self.zero_cool_after = int(c.get("zero_cool_after", 0) or 0)
        self.zero_cool_sec = float(c.get("zero_cool_sec", 45.0))
        # ★★ 2026-10-01 零靶冷却**指数退避**（主人反馈"室外那段路还是一顿一顿"）：
        #   45 → 90 → 180 → 360s 封顶；读到靶复位。False = 固定时长（旧行为，D006）。
        self.zero_cool_backoff = bool(c.get("zero_cool_backoff", True))
        self._zero_lvl = 0              # 当前退避级（0 = 基准 45s）
        # ★★★ 2026-10-01 **不可达靶拉黑**（修「卡在栅栏处」的 100 秒空转）★★★
        #   事故形状（`logs/_f11.log` 12:04:44~12:06:25，≈100 秒同一个死循环）：
        #     开图 → `目标(1136,537)·room 距离 50px` → 朝目标前进 → `位移≈0（卡住或贴墙）`
        #     → 退回盲扫 → 盲扫走回同一处 → 看门狗 L1/L2/L3（32 次）→ 再开图 → **同一个靶**
        #   关键读数：这 100 秒里 `寻路前进` **2 次** vs `跟线` **180 次**、`僵死触发` **32 次**；
        #     靶中心一直在 (1081,607)~(1136,537) 之间游走（是**同一个暖棕房间块**的 bbox
        #     中心随块形状变），距离恒在 **50~76px**，**从未进入 `arrive_px=45`**。
        #   为什么"只靠地图识别"救不了这个卡点（本次离线实测，见
        #   `docs/p2_map_recognition_verdict.md`）：
        #     ① 地图上**没有那根栅栏** —— frame_00170 面板 y=481 行逐像素：房间地板
        #        x546~687、亮描边 x687~696、走廊 x700~800，玩家与靶**同在这个暖棕块内**，
        #        直线穿越的非可走像素 = **0**；
        #     ② 扫描 (V上限 × 闭运算核) 80 组参数 × 32 帧，`blocked` **恒为 0**
        #        ⇒ 不是阈值/核大小没调好，是**游戏地图根本没画它**；
        #     ③ 世界帧 frame_00174 显示角色站在**二楼木栏杆平台**上，身前是栏杆扶手
        #        ⇒ 真障碍 = ①场景栏杆（地图不画）+ ②楼层高差（2D 俯视投影表达不了）。
        #   ⇒ 唯一有效判据是**行为证据**，不依赖障碍是否在地图上可见：
        #     「**同一个靶反复走出"位移≈0"→ 这个靶（这一片）走不到 → 拉黑它，换别处**」。
        #   ⚠️ 为什么**不**用"到目标距离没缩短"当判据：靶中心在同一块内游走 ±40px，
        #      距离本来就会上下抖（真机 50→67→72→62…），会**误拉黑正常靠近中的远靶**。
        #      "位移≈0"是**已有且已信任**的信号（它就是"卡住或贴墙"那条分支）。
        #   ⚠️ **可回退**（D006）：`fail_block_after=0` ⇒ 一条都不拉黑，行为回到改动前。
        self.fail_block_after = int(c.get("fail_block_after", 2) or 0)
        self.fail_block_px = float(c.get("fail_block_px", 90.0))
        self.fail_block_sec = float(c.get("fail_block_sec", 90.0))
        self.fail_block_max = int(c.get("fail_block_max", 12))
        self._blocked = []       # [(x, y, 失效时刻)] —— 见 `_block_target`
        # 连续"位移≈0"的连败计数与这一串连败里出现过的靶位置 —— 到
        # `fail_block_after` 次就把它们一起拉黑（见 READ1）。走路成功即清零。
        self._fail_streak = 0
        self._fail_pts = []
        self._done = []          # 已抵达/放弃过的目标（避免反复选同一个）
        self.map_open = False    # 地图此刻是否开着（收工时兜底关图用；见 open/close 处）
        self.reset()

    # ---------------- 生命周期 ----------------
    def reset(self):
        self.phase = self.IDLE
        self.steps = 0
        # ⚠️ 实例属性**不能**叫 `self.tick` —— 那会覆盖 `tick()` 方法本身（真机一跑就
        #    TypeError: 'int' object is not callable，且会被 FSM 的 max_errors 吞掉，
        #    表现得像"导航没反应"）。2026-09-29 由 selftest 抓到。
        self.phase_tick = 0
        self.t0 = 0.0
        self.p0 = None           # 上一次读到的"我"（地图坐标）
        # ★★ 内容位移的基准面板：**必须跟着 `p0` 一起失效** ——
        #   两者是同一拍的两个观测量，基准不同步会让位移算成"跨了不知道多久"的量。
        #   视图切换（全览↔我的位置）会整体改变画面 ⇒ 也必须重新取基准。
        self._prev_panel = None
        self._shift_note = ""
        self.target = None       # 当前选中的目标 {"center": (x,y)}
        self.delta_deg = 0.0     # 本步要转的角度
        self.last_dist = None
        self.err_streak = 0
        self.turn_sign = 1.0     # 转向符号（自适应：连续变远就翻转）
        self.last_sample_t = 0.0
        # ★ 2026-12-06（b24）：最近一次**真的**在地图上读到玩家标记的时刻（0 = 还没读到）。
        #   与 `last_sample_t` 不同：后者是"开过一次图"，前者是"人真的在探索区里"。
        self.last_player_seen_at = 0.0
        self._last_view_retry = False   # 上一拍是否真的点过「我的位置」（用于日志措辞）
        self.player_miss = 0            # 连续几次开图读不到 player（≥2 → 判定还在出生房间）
        self.breakout_round = 0         # 穿门已走了几轮
        self.breakout_cd = 0            # 穿门里"撞墙转向"的冷却（防静态画面疯狂转圈）
        self._ref = None                # 穿门用的帧差参考（64x48 灰度）
        self.now = 0.0                  # 本拍 tick 收到的时间戳（统一基准）
        # ★★ 2026-09-30 零靶冷却（见 `tick` 开头的长注释）：连续读不到靶就停开图一段时间
        self.zero_hits = 0              # 连续"player 读到、但 chests/rooms 全 0"的次数
        self.zero_cool_until = 0.0      # 冷却截止时刻（期内**根本不开图**）
        # ⚠️ 阈值**不能**在这里读 `c` —— `reset()` 的作用域里没有 `c`（只有 `__init__` 有）。
        #    它俩在 `__init__` 里赋值（那里能拿到 cfg），这里只重置运行期状态。
        self.zero_hits = 0
        self.note = ""
        # ★ 不可达靶的**连续命中计数**：与 `p0` 同生命周期（每拍重算）。
        #   ⚠️ `_blocked`（拉黑名单）**刻意不在这里清** —— `reset()` 会被
        #      `_Base._stall_reperceive`（看门狗 L3 重感知）调用，而 L3 恰恰就在
        #      本次要修的那个死循环**里面**触发（真机 100 秒里 L1/L2/L3 共 32 次）。
        #      在这里清 ⇒ 一自救就把刚学到的"这一片走不到"忘掉 ⇒ 又选回同一个靶。
        #      跨局清空点 = `new_round()`（由 `Prepare.enter()` 调，回大厅 = 新一局）。
        self._fail_streak = 0
        self._fail_pts = []

    # ---------------- 对外入口 ----------------
    def tick(self, ctx, now, act):
        """每帧一次。`act` = `_Base.act`（签名 `act(ctx,label,ready,fn,*args)`）。"""
        ph = self.phase
        self.now = now                      # ★ 统一时间基准（见 `_finish` 的注释）
        self.phase_tick += 1

        # 持续走路期间也检查闸门；只在起步检查会把已有 W 留到整段结束。
        if ph in (self.CALIB, self.TURN, self.WALK, self.BREAKOUT) and not _gate("motion", False):
            act(ctx, "导航：移动闸关闭，停止", False, ctx.motion.stop)
            self._finish(ctx, act, "移动闸已关闭 → 停止导航")
            return True, ""

        # ★★★ 2026-09-30 **零靶冷却**（真机实锤，`logs/run.log` 00:46:52~00:47:26）：
        #   那段 34 秒的日志里开了 **8 次图**（每 4 秒一次，每次开+关 2~3 秒），
        #   而**每一次都读到「宝箱图标 0」** ⇒ 全是白开：
        #     · 地图上的宝箱图标**要先探索到才会显示**（鸡生蛋），所以在未探索区域必然 0；
        #     · 更要命的是**开图把 `_do_search` 的拍数切成碎片** ⇒ 那一局
        #       `寻路扫描` **44 次** : `寻路前进` **3 次**，角色**原地转圈、钻进死角**。
        #   ⇒ 连续 `zero_cool_after` 次"零靶"就**完全停止开图** `zero_cool_sec` 秒，
        #     把时间还给走路（`handled=False` → `Explore` 全速跑 `_do_search`）。
        #   ⚠️ **可回退**：`config.NAV["zero_cool_after"]=0` → 永不冷却（旧行为，D006）。
        if now < self.zero_cool_until:
            return False, ""

        if ph == self.IDLE:
            if now - self.last_sample_t < self.min_gap:
                return False, ""                 # 刚采样过 → 交给调用方的兜底
            self.steps = 0
            self.err_streak = 0
            self.last_dist = None
            self._goto(self.OPEN0)
            return True, ""

        # ---------- 穿门（出不了出生/准备房间时的主动脱离）----------
        # ★ 放在最前：一旦判定"读不到 player"就优先执行，别再白开图。
        #   策略 = 直走；**撞墙（帧差小）就转 +90°** 换个方向；走满 breakout_ticks
        #   就回去重新开图确认（`_finish` → IDLE → 到点再开图）。
        #   ⚠️ 每次转向**同向**（恒 +90°）而不是交替 —— 交替会像旧盲扫那样**乒乓球**
        #     （转过去又被转回来，净位移≈0，真机 300s 卡住 9 次就是这么来的）。
        if ph == self.BREAKOUT:
            if self.phase_tick == 1:
                if self.log:
                    self.log("[Nav] 穿门：直走（第 %d/%d 轮）—— 走出能开图读到 player 为止"
                             % (self.breakout_round + 1, self.breakout_rounds))
                act(ctx, "导航：穿门直走(第%d轮)" % (self.breakout_round + 1),
                    _gate("motion", False), ctx.motion.move, 1, False)
                self._save_ref(ctx)
                # ★ 起步宽限：刚走 1 拍画面几乎没变（帧差≈0）→ 会被误判成"撞墙"。
                #   真机实测（2026-09-29）：直走与"撞墙转向"在**同一秒**触发，
                #   于是每一轮只走 1 拍就转向，6 轮全白费。先静默 `stuck_after` 拍。
                self.breakout_cd = self.stuck_after
                return True, ""
            if self.breakout_cd > 0:
                self.breakout_cd -= 1
            elif self._stuck(ctx):
                if self.log:
                    self.log("[Nav] 穿门：撞墙 → 转 +90° 换方向")
                act(ctx, "导航：穿门撞墙 → 转 +90°", _gate("motion", False),
                    ctx.motion.turn_deg, 90.0)
                self.breakout_cd = self.stuck_cd     # ★ 冷却：画面静止（加载中/卡死）时
                self._save_ref(ctx)                  #   帧差也会≈0，不加冷却会疯狂转圈
                return True, ""
            if self.phase_tick >= self.breakout_ticks:
                act(ctx, "导航：停", _gate("motion", False), ctx.motion.stop)
                self.breakout_round += 1
                self.player_miss = 0
                self.breakout_cd = 0
                if self.breakout_round >= self.breakout_rounds:
                    self.breakout_round = 0
                    self._finish(ctx, act, "穿门走了 %d 轮仍读不到玩家标记 → 退回盲扫"
                                 % self.breakout_rounds)
                else:
                    self._finish(ctx, act, "穿门第 %d 轮走完 → 重新开图确认"
                                 % self.breakout_round)
            return True, ""

        # ---------- 第一次开图 ----------
        if ph == self.OPEN0:
            if act(ctx, "导航：开地图(定位)", _gate("nav_map"),
                   ctx.inp.key_tap, self.open_key):
                self.map_open = True
            self.t0 = now
            self._goto(self.READ0)
            return True, "导航：开图定位"

        if ph == self.READ0:
            if now - self.t0 < self.open_wait:
                return True, ""
            # ★ 先确认地图**真的开着**再读 —— 否则读到的是局内画面，
            #   `player` 恒为 None → 误判"人没进关卡" → BREAKOUT 瞎走（见 `_wait_map`）。
            if not self._wait_map(ctx, True):
                self._finish(ctx, act, "开图后 %.1fs 内没等到地图闸 → 本拍作废"
                             "（**不读、不关**，避免把「关图」那一下按成「开图」）"
                             % self.open_wait)
                return True, ""
            d = self._read_map(ctx, act)
            # ★★ 内容位移的**基准帧**：必须在 `_close_map` **之前**取 ——
            #   关图会重抓帧（地图是不透明覆盖层，见 `_close_map` 的注释），
            #   那之后的 `ctx.frame` 已经是局内画面，拿它当基准会算出垃圾位移。
            panel = panel_gray(getattr(ctx, "frame", None))
            if not self._close_map(ctx, act):
                return True, ""                   # ★ 没关上 → 这一拍什么都不做
            self.last_sample_t = now
            here = d.get("player")
            # ★ 2026-12-06（b24，D006 可回退）：把「地图上真的读到玩家标记」的时刻
            #   同时写到实例与 ctx（**零额外开图**）。Explore 靠它判断"人已在室外
            #   探索区"，从而有界重启 `EntryNode` 进楼（`explore_outdoor_reentry_enabled`）。
            #   ⚠️ 必须按 `ctx` 隔离：`NavBrain` 是模块级单例，跨状态/跨局/跨测试复用，
            #      只记 `self.last_player_seen_at` 会把上一局的信号污染到下一局。
            if here is not None:
                self.last_player_seen_at = now
                try:
                    ctx._nav_player_seen_at = now
                except Exception:                 # noqa: BLE001
                    pass
            tgt = self._pick_target(d, here)
            if here is None or tgt is None:
                # ★ 分清是"哪一条读不出" —— 两者的处置完全不同（MEMORY 教训 #10）：
                #   · player 无 → **看不见自己**（视图/阈值问题），不是"没有目标"
                #   · chests 空 → 是**真的这片区域没箱子图标**，属正常，退回盲扫即可
                if here is None:
                    self.player_miss += 1
                    if self.player_miss >= 2:
                        # ★★ 连续两次开图都读不到玩家标记 → 判定"人还卡在出生/准备房间"。
                        #   真机实证（2026-09-29 两局）：这个状态下地图上**不画玩家**
                        #   （准备/等候房间没有地图坐标），而 Explore 的盲扫只在**封闭
                        #   小房间**里打转 —— 300s 卡住 9~20 次、探索目标 0/15000、
                        #   Loot 0 次，纯浪费时间。
                        #   ⇒ 主动**穿门**（见 BREAKOUT）：直走 + 撞墙转向，走一段就
                        #     回 IDLE 重开图确认，直到地图上真出现玩家标记（= 进了探索区）。
                        self._goto(self.BREAKOUT)
                        return True, ""
                    self._finish(ctx, act, "读不到玩家标记（第 %d 次，地图可能还没画完）"
                                 "→ 本拍退回盲扫" % self.player_miss)
                    return True, ""
                else:
                    nc = len(d.get("chests") or [])
                    nr = len(d.get("rooms") or [])
                    if nc == 0 and nr == 0:
                        why = "宝箱图标 0、暖棕房间 0（地图读数正常）→ 盲扫填空"
                        # ★ 零靶计数 → 到阈值就进冷却（见 `tick` 开头的长注释）。
                        self.zero_hits += 1
                        if self.zero_cool_after > 0 and self.zero_hits >= self.zero_cool_after:
                            # ★★ 2026-10-01（主人真机反馈"室外那段路还是一顿一顿"）：
                            #   冷却改为**指数退避**：45 → 90 → 180 → 360s（封顶）。
                            #   为什么必须改（23:43 那局的日志）：
                            #     固定 45s 时，室外未探索区域**必然**空读数 ⇒
                            #     「开 3 次 → 冷却 45s → 再开 3 次」永远循环，
                            #     5 秒一次开关图（23:43:46/51/56），每轮都打断 W 长按
                            #     ⇒ 顿挫感换了个形式还在。
                            #   退避后：越扫越空 → 开图间隔越拉越长，时间还给走路；
                            #   一旦读到靶（进探索区了）→ 复位回 45s，不牺牲室内导航。
                            #   ⚠️ **可回退**：`config.NAV["zero_cool_backoff"]=False`
                            #     → 回到固定 45s（旧行为，D006）。
                            _base = self.zero_cool_sec
                            if getattr(self, "zero_cool_backoff", True):
                                _lvl = int(getattr(self, "_zero_lvl", 0))
                                _cool = min(_base * (2 ** min(_lvl, 3)), 360.0)
                                self._zero_lvl = min(_lvl + 1, 3)
                            else:
                                _cool = _base
                            self.zero_cool_until = now + _cool
                            self.zero_hits = 0
                            # ⚠️ 这里**只能用 `self.log`** —— `tick()` 的作用域里
                            #    **没有** `log` 这个局部名（它只存在于 `__init__` 的参数里）。
                            #   2026-09-30 实锤：写成裸 `log` 会 `NameError`，
                            #   而**只在零靶冷却真正触发时**才炸（首轮就崩在导航里）。
                            if self.log:
                                self.log("[Nav] ★ 连续 %d 次零靶 → **冷却 %.0fs 不再开图**"
                                         "（宝箱要先探索到才显示；这段时间全给走路）"
                                         % (self.zero_cool_after, _cool))
                    else:
                        self.zero_hits = 0        # 有靶 → 清零（别把"有效开图"也冷却掉）
                        self._zero_lvl = 0        # ★ 退避也复位（回到室内节奏 45s）
                        why = ("候选都做过了（宝箱 %d / 房间 %d）→ 盲扫填空"
                               % (nc, nr))
                self._finish(ctx, act, why)
                return True, ""
            # ★ 零靶计数清零的**第二条路径**（2026-09-30 由 `[45]` 回归抓到）：
            #   上面那个 `else` 只覆盖"有靶、但候选都做过了"；而**正常选到靶**
            #   是从这里往下走的 —— 若忘了清零，序列
            #     「零靶 ×2 → 有靶成功导航 → 零靶 ×1」会**立刻触发冷却**（计数残留 2）。
            #   现象不致命（偏保守），但与注释声称的"有靶就清零"不符 ⇒ 补上。
            self.zero_hits = 0
            self.p0, self.target = here, tgt
            # ★ 这一拍的面板成为**下一次**内容位移的基准（与 `p0` 同源同拍）。
            self._prev_panel = panel
            self.note = "目标(%d,%d)·%s" % (tgt["center"][0], tgt["center"][1],
                                            tgt.get("kind", "?"))
            self._goto(self.CALIB)
            return True, ""

        # ---------- 走一小步（制造可测量的位移）----------
        if ph == self.CALIB:
            if self.phase_tick == 1:
                act(ctx, "导航：校准走一小步", _gate("motion", False), ctx.motion.move, 1, False)
            if self.phase_tick >= self.calib_ticks:
                act(ctx, "导航：停", _gate("motion", False), ctx.motion.stop)
                self._goto(self.OPEN1)
            return True, ""

        # ---------- 再开图（读 P1 / 迭代校正）----------
        if ph == self.OPEN1:
            if act(ctx, "导航：开地图(校正)", _gate("nav_map"),
                   ctx.inp.key_tap, self.open_key):
                self.map_open = True
            self.t0 = now
            self._goto(self.READ1)
            return True, ""

        if ph == self.READ1:
            if now - self.t0 < self.open_wait:
                return True, ""
            if not self._wait_map(ctx, True):     # 同 READ0：先确认真的开着
                self._finish(ctx, act, "校正时开图超时（%.1fs 内没等到地图闸）→ 本拍作废"
                             "（不读、不关）" % self.open_wait)
                return True, ""
            d = self._read_map(ctx, act)
            # ★ 同 READ0：基准帧必须在关图**之前**取（关图会重抓帧）。
            panel = panel_gray(getattr(ctx, "frame", None))
            if not self._close_map(ctx, act):     # 同 READ0：关不上就什么都不做
                return True, ""
            self.last_sample_t = now
            here = d.get("player")
            if here is None:
                self._finish(ctx, act, "校正时读不到玩家标记 → 退回盲扫")
                return True, ""
            # 目标可以在这一步刷新（也许有更近的箱子出现了）
            tgt = self._pick_target(d, here) or self.target
            self.target = tgt

            px, py = here["center"]
            ox, oy = self.p0["center"]
            # ★★★ 位移来源（2026-10-01）：**不再无条件用玩家标记的 ΔP** ——
            #   室内「我的位置」地图是相机跟随的滚动视图，玩家标记被钉住、ΔP 恒 0，
            #   而地图**内容**的平移才是真实位移（符号相反）。见本节开头的长注释。
            #   ⚠️ fallback 链是**刻意**的：内容测不出就退回 ΔP（室外/贴边时 ΔP 本来就对），
            #      两条都测不出才判"没走动" —— 真卡住仍能抓到，不伪报。
            _dp = (px - ox, py - oy)
            _cp = player_shift_from_content(
                content_shift(self._prev_panel, panel,
                              min_resp=self.content_min_resp,
                              max_px=self.content_max_px))
            moved, which, self._shift_note = fuse_shift(
                _dp, _cp, source=self.shift_source)
            if moved is None:
                # 两条来源都测不出（例如室内、且这一对面板无纹理）→ **保守**：
                # 当作"没走动"退回盲扫，而不是硬猜一个方向（D008 不盲动）。
                self._finish(ctx, act, "位移测不出（ΔP 与内容位移都无读数）→ 退回盲扫")
                return True, ""
            dx, dy = moved
            if (dx * dx + dy * dy) < 4.0:
                # 走了一段却在图上没动 → 大概率被墙/障碍挡住
                # ⚠️ 判据用**融合后**的位移：室内 ΔP 恒 0 但内容在动 ⇒ 不会误报；
                #    真的两边都不动 ⇒ 仍在这里抓到（这条是"不伪报"的保证）。
                # ★★ 2026-10-01 新增：**连续 `fail_block_after` 次走不到就拉黑这一片**
                #   （见 `__init__` 的长注释）。为什么不第 1 次就拉黑：单次"位移≈0"
                #   可能是偶发（画面淡入/被别的角色挡住/相位相关这一对面板恰好无纹理），
                #   拉黑太快会把**能走到的靶**误拉黑 ⇒ 退化成"没有靶子、只剩盲扫"。
                #   ⚠️ 累计的是**这一带的位置**而不是"同一个坐标"：真机里靶中心会在
                #      (1081,607)~(1136,537) 之间游走（同一块房间的 bbox 中心随块形状变），
                #      只记坐标会一个都拉不掉。`_fail_pts` 收下整个连败过程里的靶。
                self._fail_streak += 1
                if tgt is not None:
                    self._fail_pts.append(tuple(tgt["center"]))
                if self.fail_block_after > 0 and self._fail_streak >= self.fail_block_after:
                    # 把这一串连败里出现过的靶**全部**拉黑（同一片区域，一起记住）
                    n = 0
                    for pt in self._fail_pts:
                        if self.block(pt):
                            n += 1
                    if self.log and n:
                        self.log("[Nav] ★ 连续 %d 次「位移≈0」都在这附近（靶 %s）→ "
                                 "**拉黑 %d 处 %.0fs**：这一片走不到，换别处"
                                 "（真机成因：室内二楼栏杆/楼层高差，游戏地图不画它，"
                                 "见 docs/p2_map_recognition_verdict.md）"
                                 % (self._fail_streak,
                                    [(int(p[0]), int(p[1])) for p in self._fail_pts], n,
                                    self.fail_block_sec))
                    self._fail_streak = 0
                    self._fail_pts = []
                self._finish(ctx, act, "位移≈0（卡住或贴墙，%s）→ 退回盲扫" % which)
                return True, ""
            # 真的走动了 → 连败清零（"这一片走不到"的判定必须是**连续**的）
            self._fail_streak = 0
            self._fail_pts = []

            tx, ty = tgt["center"]
            dist = math.hypot(tx - px, ty - py)
            if dist <= self.arrive_px:
                self._done.append(tgt["center"])
                self._finish(ctx, act, "已抵达目标（地图距离 %.0fpx）" % dist)
                return True, ""

            # ★ 自适应：连续两轮变远 → 转向符号反了
            if self.last_dist is not None:
                if dist > self.last_dist + 5.0:
                    self.err_streak += 1
                else:
                    self.err_streak = 0
                if self.err_streak >= 2:
                    self.turn_sign *= -1.0
                    self.err_streak = 0
                    self.log and self.log("[Nav] 连续两轮变远 → 翻转转向符号为 %+.0f"
                                          % self.turn_sign)

            ang_fwd = math.atan2(dy, dx)                 # 前进方向（地图）
            ang_tgt = math.atan2(ty - py, tx - px)       # 目标方向（地图）
            delta = math.degrees(ang_tgt - ang_fwd)
            while delta > 180.0:
                delta -= 360.0
            while delta < -180.0:
                delta += 360.0
            self.delta_deg = delta * self.turn_sign * self.turn_gain
            self.last_dist = dist
            self.p0 = here                                # 这一帧的位置成为下一次的基准
            self._prev_panel = panel                      # ★ 面板基准**同拍更新**（见 reset）
            self.note = ("目标(%d,%d)·%s 距离 %.0fpx｜前进向 %.0f° 目标向 %.0f° → 转 %+.0f°"
                         % (tx, ty, tgt.get("kind", "?"), dist, math.degrees(ang_fwd),
                            math.degrees(ang_tgt), self.delta_deg))
            # ★ 位移来源只打一行、且只在**用了内容位移**时打 —— 室外是 ΔP，
            #   每 4 秒刷一行会淹掉日志；而"用了内容位移"正是需要留痕的新行为。
            if which == "content" and self.log:
                self.log("[Nav] 位移取**内容平移** %.0fpx（%s）—— 室内地图是相机跟随的"
                         "滚动视图，玩家标记不动" % (math.hypot(dx, dy), self._shift_note))
            self._goto(self.TURN)
            return True, self.note

        # ---------- 转 + 走 ----------
        if ph == self.TURN:
            act(ctx, "导航：" + (self.note or "转向目标"), _gate("motion", False),
                ctx.motion.turn_deg, self.delta_deg)
            self._goto(self.WALK)
            return True, ""

        if ph == self.WALK:
            if self.phase_tick == 1:
                act(ctx, "导航：朝目标前进", _gate("motion", False), ctx.motion.move, 1, False)
            if self.phase_tick >= self.walk_ticks:
                act(ctx, "导航：停", _gate("motion", False), ctx.motion.stop)
                self.steps += 1
                if self.steps >= self.max_steps:
                    self._finish(ctx, act, "达到最大步数 %d → 交还 Explore" % self.max_steps)
                else:
                    self._goto(self.OPEN1)     # 再开图校正（闭环）
            return True, ""

        # 不该到这儿
        self._finish(ctx, act, "未知相位 %s → 复位" % ph)
        return True, ""

    # ---------------- 内部 ----------------
    # ---------------- ★ 不可达靶拉黑（2026-10-01，见 `__init__` 的长注释）----------------
    def block(self, pt):
        """把一个**走不到**的目标位置拉黑（`fail_block_sec` 秒内不再选它）。

        调用点只有一个：`READ1` 里"位移≈0"那条分支 —— 那是**已有且已信任**的
        "这一拍没走动"信号（`fuse_shift` 两条来源都≈0 才会成立，室内/室外都不伪报）。
        返回 True = 这次真的新增/刷新了一条拉黑记录（用于日志）。
        """
        if self.fail_block_after <= 0 or pt is None:
            return False
        x, y = float(pt[0]), float(pt[1])
        until = self.now + self.fail_block_sec
        for i, (bx, by, _t) in enumerate(self._blocked):
            if math.hypot(bx - x, by - y) <= self.fail_block_px:
                self._blocked[i] = (bx, by, until)
                return True
        # 上限：满了就丢**最早过期**的那条（它最可能是陈旧记忆）——
        # 不做 LRU 之类的花活，够用且不会无限长。
        if len(self._blocked) >= self.fail_block_max:
            self._blocked.sort(key=lambda r: r[2])
            self._blocked.pop(0)
        self._blocked.append((x, y, until))
        return True

    def is_blocked(self, pt):
        """这个位置（或它附近 `fail_block_px` 内）此刻是否在拉黑名单里。"""
        if self.fail_block_after <= 0 or pt is None or not self._blocked:
            return False
        x, y = float(pt[0]), float(pt[1])
        for (bx, by, until) in self._blocked:
            if until <= self.now:
                continue                      # 已过期（惰性清理，不主动删）
            if math.hypot(bx - x, by - y) <= self.fail_block_px:
                return True
        return False

    def new_round(self):
        """**新一局**：清空拉黑名单（回大厅时调，见 `tasks/states.py::Prepare.enter`）。

        ⚠️ 与 `reset()` **刻意分开**：`reset()` 被看门狗 L3 重感知调用（就在死循环里），
           在这里清拉黑会把刚学到的"这一片走不到"忘掉。见 `__init__` 的注释。
        """
        self._blocked = []
        self._fail_hits = 0
        self.zero_hits = 0
        self.zero_cool_until = 0.0

    def _block_target(self, act, ctx, tgt, why):
        """把当前靶拉黑并记日志（`READ1` 卡住分支的唯一出口）。返回拉黑是否新增。"""
        if tgt is None:
            return False
        fresh = self.block(tgt["center"])
        if fresh and self.log:
            self.log("[Nav] ★ 目标(%d,%d)·%s **反复走不到**（%s）→ **拉黑 %.0fs**，"
                     "换别处（不再选它，也不在它附近晃）"
                     % (tgt["center"][0], tgt["center"][1], tgt.get("kind", "?"),
                        why, self.fail_block_sec))
        return fresh

    # ---------------- 穿门辅助（帧差判"撞墙"） ----------------
    def _save_ref(self, ctx):
        """存一帧 64x48 灰度作参考（撞墙判据用；做法同 `Explore._save_ref`）。"""
        f = getattr(ctx, "frame", None)
        if f is None:
            self._ref = None
            return
        try:
            import cv2
            self._ref = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 48))
        except Exception:
            self._ref = None

    def _stuck(self, ctx):
        """画面几乎没变 ⇒ 多半撞墙了。阈值同 `Explore._stuck_check`（`stuck_th`=2.5）。"""
        f = getattr(ctx, "frame", None)
        if f is None or self._ref is None:
            return False
        try:
            import cv2
            g = cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (64, 48))
            if g.shape != self._ref.shape:
                return False
            return float(cv2.absdiff(g, self._ref).mean()) < self.stuck_th
        except Exception:
            return False

    # ---------------- 地图开关的**闭环**校验 ----------------
    # ★★ 2026-09-29 真机实测后加。这一条是两个真机症状的**共同根因**：
    #   旧版 `READ0` = 「按 G 开图 → **死等固定 `open_wait`** → 读 → 按 G 关图」，
    #   **从不校验地图真的开了 / 真的关了**。而实测（`tools/evac_probe.py --timeline`）
    #   地图的开窗时长**不稳定**：一次按完 0.34s 就自己关了、一次稳开 5s 以上 ⇒
    #     ① 读的时候地图已经关了 → 读到的是**局内画面** → `player=None`
    #        → 误判「角色还没进关卡」→ 触发 `BREAKOUT` **瞎走**
    #        （主人原话：「卡在门的边缘，在那个角度进不去」）；
    #     ② 紧接着那一下"关图"G 其实**把地图打开了**（它是 toggle），代码却记
    #        `map_open=False` → 后面 `move` / `turn_deg` 的**拖动全落在开着的地图上**，
    #        把地图拖到最左边（主人原话：「脚本一直划到地图最左边」）。
    #   ⇒ 所以：开图后**等闸为真**才读；关图后**等闸为假**才算关上，否则重按。
    def _map_is_open(self, ctx):
        """地图 UI 此刻开着吗（最便宜的闸，纯模板匹配）。

        返回 **True / False / None** —— `None` 表示**闸读不出来**
        （reader 不带 `is_open`，例如离线回归里的假 reader）。此时调用方
        **跳过闭环校验、退回旧行为**（见 `_wait_map` / `_close_map`）。
        ⚠️ 这个"三态"是有意为之：旧回归的假 reader 只有 `read()`，
           若在这里把"读不出来"当成 False，会让老用例全线假红。
        """
        if ctx.frame is None:
            return None
        try:
            r = _reader()
        except Exception:
            return None
        fn = getattr(r, "is_open", None)
        if fn is None:
            return None
        try:
            return bool(fn(ctx.frame))
        except Exception:
            return None

    def _wait_map(self, ctx, want_open, timeout=None):
        """轮询等地图**真的**变成"开着 / 关着"。返回是否达成。

        ⚠️ 闸读不出来（`None`）→ **直接返回 True**（不做校验，退回旧行为）。
        """
        to = self.open_wait if timeout is None else float(timeout)
        t0 = time.time()
        while True:
            ctx.grab()
            st = self._map_is_open(ctx)
            if st is None:
                return True
            if st == bool(want_open):
                return True
            if time.time() - t0 >= to:
                return False
            time.sleep(0.08)

    def _close_map(self, ctx, act, tries=3):
        """关地图，并**确认真的关上了**（最多试 `tries` 次）。

        ⚠️ 关图后必须重抓帧：地图是**不透明覆盖层**，会把底部 HUD 整片盖住（实测那条
           道具槽的行像素最大值只有 43 ≈ 全黑）。不重抓会让后续所有**固定屏位**判据
           （`ItemSlotReader` / `LoadReader` / 门提示）读到地图上 → 假读数。
        ⚠️ 返回 False = 没关上 → **调用方这一拍绝不能再发任何拖动/移动**
           （拖在开着的地图上 = 平移地图，就是「划到最左边」那个症状）。
        """
        for i in range(max(1, int(tries))):
            st = self._map_is_open(ctx)
            if st is None:
                # 闸读不出来 → 退回旧行为：按一次、等一等、重抓帧，不做校验
                if act(ctx, "导航：关地图", _gate("nav_map"),
                       ctx.inp.key_tap, self.open_key):
                    self.map_open = False
                time.sleep(self.close_wait)
                ctx.grab()
                return True
            if st is False:
                # ★ 已经关着 → **绝不再按 G**（它是 toggle，再按一下就是"开图"！
                #   这正是「拖动全落在开着的地图上、把地图划到最左边」的成因）
                if i > 0:                     # 刚按完才关上的 → 补一次重抓帧
                    time.sleep(self.close_wait)
                    ctx.grab()
                self.map_open = False
                return True
            # ★ 连按两次 G 都关不掉 → 换**独立通道** ESC
            #   （地图右上角那个 X 旁边写的就是 ESC；`IDV_KEYS["cancel"]="esc"`）。
            #   为什么需要：万一 G 被吞（焦点/输入法/动画期），只认死一个键就会**永久卡住**，
            #   而"地图开着 + 我们在拖动"正是「把地图划到最左边」那个症状。
            key = self.open_key if i < 2 else self.esc_key
            if act(ctx, "导航：关地图(%s)" % key, _gate("nav_map"),
                   ctx.inp.key_tap, key):
                self.map_open = False
            time.sleep(self.close_wait)
            ctx.grab()
        if self._map_is_open(ctx) is not True:
            self.map_open = False
            return True
        self.map_open = True                     # ★ 如实记录：地图还开着！
        if self.log:
            self.log("[Nav] ⚠️ 连按 %d 次 G 都没关掉地图 → 本拍作废（绝不在地图上拖动）" % tries)
        return False

    def _read_once(self, ctx):
        f = ctx.frame
        if f is None:
            return {"player": None, "chests": [], "rooms": []}
        try:
            return _reader().read(f)
        except Exception as e:
            if self.log:
                self.log("[Nav] 地图读取异常：%s: %s" % (type(e).__name__, e))
            return {"player": None, "chests": [], "rooms": []}

    def _gate_player(self, d):
        """★ 2026-10-01：把"非「我的位置」视图"的 `player` **就地清成 None**。

        为什么要在**一个地方**做，而不是每个调用点各判一次：
          `_read_map` 有多条返回路径（直读 / 切视图后重读 / 没配图标直接返回），
          每处各写一遍 `view == "myloc"` 必然漏一处 —— 而漏掉的那处就是
          "朝着错误位置寻路"。
        为什么**宁可清成 None**：`player=None` 会让调用方走既有的
          miss 计数 / BREAKOUT 自愈路径（**已经验过的老路**），
          而"用全览盘心去寻路"是**从未验证过的新路**（且全览带假阳率未标定）。
        ⚠️ 可回退（D006）：`config.MAP_VIEW_MYPOS_GATE = False`（**当前默认**）⇒ 本函数原样返回。
        """
        if not _view_gate_on() or not isinstance(d, dict):
            return d
        if d.get("player") is not None and d.get("view") != "myloc":
            d = dict(d)
            d["player"] = None
        return d

    def _read_map(self, ctx, act=None):
        """读地图。**读不到玩家标记时有两个嫌疑，且处置完全不同**：

          ① 视图不对 —— 地图停在**「全览」**。处置 = 点一次「我的位置」再读
             （`config.NAV["mypos_icon"]`）。
             ⚠️ 2026-09-29 的原注释写「全览视图**真的不画玩家**（金黄像素 = 0）」——
                **已被推翻**：全览视图**画**玩家，只是缩到约 0.4×（area 60~340 vs
                我的位置 400~1400）。当时的"金黄像素 0"是拿 `min_area=400` 去数
                ⇒ 小盘被面积闸滤掉了，不是没画。详见 `hud.MAP_PLAYER_BANDS`。
          ② 角色还没进关卡 —— 准备/等候房间**没有地图坐标**，地图上不画玩家。
             处置 = 由调用方数 miss，`≥2` 进 `BREAKOUT`。
             （证据 `logs/nav_probe_20260929-005315.json` 与 `.../095336.json`）

        ⚠️ 这两种情况的**画面表现**在修复前一样（都没 player）⇒ 本函数只做"尽力自愈"：
           点一次视图按钮，成不成由调用方按 miss 计数兜底。
        ⚠️ 点不动**不会更坏**：`player` 仍为 None → 走原来的 miss→BREAKOUT 路径。

        ★★ 2026-10-01 **改用显式视图判别**（`MapReader.view()`，`hud.MAP_PLAYER_BANDS`）：
           以前只能靠"读不到 player"**间接**猜是"视图不对"，现在能**直接**读出视图。
           ⇒ 判据变成：`view == "myloc"` 才算有效读数。
           ⚠️ 全览视图**也画**玩家标记，但全览那段面积带的**假阳率尚未标定**
              ⇒ **不拿它当导航的 `here`**（喂错了就是"朝着错误的位置寻路"）。
              **可回退**（D006）：`MYPOS_VIEW_GATE = False` ⇒ 退回"只看 player 有没有"。
        """
        d = self._gate_player(self._read_once(ctx))
        self._last_view_retry = False
        if d.get("player") is not None:
            return d

        if self.log:
            if d.get("view") == "fullview":
                self.log("[Nav] 地图停在**全览**视图（`view=fullview`）→ 点「我的位置」重读")
            else:
                self.log("[Nav] 读不到玩家标记（视图=%s）→ 多半是视图不对或角色还没进关卡"
                         % d.get("view"))

        icon = self.mypos_icon
        if len(icon) != 2:
            return d                      # 没配图标 → 不试（这是**默认**路径）
        if act is None:
            return d                      # 没有 act 通道 → 不敢点

        ix, iy = int(icon[0]), int(icon[1])
        if self.log:
            self.log("[Nav] 按配置尝试切「我的位置」视图 (%d,%d) 后重读" % (ix, iy))
        act(ctx, "导航：切『我的位置』视图", _gate("nav_map"), ctx.inp.tap, ix, iy)
        self._last_view_retry = True
        time.sleep(self.view_wait)
        ctx.grab()
        d2 = self._gate_player(self._read_once(ctx))
        if d2.get("player") is not None:
            if self.log:
                self.log("[Nav] ✔ 切视图成功，读到玩家标记 %s" % (list(d2["player"]["center"]),))
            return d2
        if self.log:
            self.log("[Nav] ✘ 切视图后仍读不到玩家标记 → 本次采样作废")
        return d2

    def _pick_target(self, d, here):
        """选**最近**的目标；跳过已抵达/放弃过的。没有靶子返回 None。

        优先级（★ 2026-09-29 加第二档 —— 直接冲着"产出"去的）：
          ① `chests` 大宝箱图标 —— 直接就是战利品，最准、优先级最高。
          ② `rooms` 暖棕地板房间 —— **= 有宝箱的房间**（`hud.MAP_ROOM_BAND` 的标定结论，
             不是"已探索"）。它比箱子图标**常见得多**，这才是有用的兜底：
             真机同一活局里 `map_00.png` 是「1 个箱子 + 1 个房间」，而 `nav_01_found1.png`
             是「箱子 0 个、房间也 0 个」—— 后者正是那条刷了 **68 次**的
             「无宝箱图标（地图读数正常）→ 退回盲扫」所在的情形。
             只认箱子图标 ⇒ 大片区域"没有靶子" ⇒ 退回**随机盲扫**（实测 6 分钟 0 拾取）。
             加上房间这一档 ⇒ **几乎总有靶子**，寻路才有意义。
        ⚠️ 房间的 `center` 由 `box` **现算**（`MapReader.rooms()` 只给 `box`/`area`）。
        ⚠️ `_done` 全占满时**允许重选**（各档各自兜底）—— 这是旧行为，
           别删：删了会退化成"走过一圈之后永远没靶子"。

        ★★ 2026-10-01 **不可达靶拉黑**（见 `__init__` 的长注释）：
          被 `READ1` 判"反复走不到"的位置（`is_blocked`）**在两档里都被剔除**，
          **且不吃"允许重选"那个兜底** —— 这一点是刻意的：
          真机那 100 秒的空转正是"兜底把刚卡住的那个靶又选回来了"
          （`_done` 里没有它，因为它**从未抵达**）。
          ⇒ 两档全被拉黑 → 返回 `None` → 上层退回盲扫去别处探索
            （比"再冲一次同一个栏杆"强），`fail_block_sec` 到期后自动重新可选用。
          ⚠️ **可回退**（D006）：`fail_block_after=0` ⇒ `is_blocked` 恒 False，
             本函数行为与改动前逐字节相同。
        """
        if here is None:
            return None
        px, py = here["center"]

        def far_from_done(c):
            for (qx, qy) in self._done:
                if math.hypot(c["center"][0] - qx, c["center"][1] - qy) <= self.arrive_px:
                    return False
            return True

        def usable(c):
            """这一档的**硬闸**：拉黑的不选（**与 `fresh` 无关**，见 docstring）。"""
            return not self.is_blocked(c.get("center"))

        def nearest(items, fresh):
            """`fresh=True` 只挑没做过的；`False` 允许重选。都没 → None。"""
            pool = [c for c in items
                    if usable(c) and (fresh is False or far_from_done(c))]
            if not pool:
                return None
            return min(pool, key=lambda c: math.hypot(c["center"][0] - px,
                                                      c["center"][1] - py))

        chests = list(d.get("chests") or [])
        if chests:
            hit = nearest(chests, True) or nearest(chests, False)
            if hit is not None:
                out = dict(hit)
                out["kind"] = "chest"
                return out

        rooms = []
        for r in (d.get("rooms") or []):
            bx = r.get("box")
            if not bx or len(bx) != 4:
                continue
            rooms.append({"center": ((bx[0] + bx[2]) // 2, (bx[1] + bx[3]) // 2),
                          "box": tuple(bx), "area": int(r.get("area") or 0)})
        if rooms:
            hit = nearest(rooms, True) or nearest(rooms, False)
            if hit is not None:
                out = dict(hit)
                out["kind"] = "room"
                return out
        return None

    def _goto(self, ph):
        self.phase = ph
        self.phase_tick = 0

    def _finish(self, ctx, act, why):
        if self.log:
            self.log("[Nav] %s" % why)
        self._goto(self.IDLE)
        # ★ 用**本拍 tick 收到的 `now`**，不要用 `time.time()`：
        #   两者基准必须一致，否则 "冷却" 判断（`now - last_sample_t < min_gap`）会算错。
        #   真机看不出（`Explore` 传进来的就是 `time.time()`），但**离线回归会假绿** ——
        #   2026-09-29 实测：测试桩喂 `now=1000.0` 而这里写 `time.time()`（≈1.7e9）⇒
        #   差值恒为负 ⇒ IDLE 永远不采样 ⇒ "phase 回 IDLE" 的断言**靠卡住通过**。
        self.last_sample_t = getattr(self, "now", time.time())


# 全局单例（各状态共用 —— `_done` 记忆要跨状态保持，和 `InteractPolicy` 同理）
_BRAIN = None


def brain(cfg=None, log=None):
    """取（或惰性建）全局 NavBrain。"""
    global _BRAIN
    if _BRAIN is None:
        _BRAIN = NavBrain(cfg, log)
    elif log is not None and _BRAIN.log is None:
        _BRAIN.log = log
    return _BRAIN


# ---------------- 地图开关的模块级封装（给**撤离链**复用） ----------------
# ★★ 为什么要给撤离链用同一套东西（而不是各自裸调 `key_tap("g")`）：
#   `Extract` / `MapNav` / `Evacuate` 原来**各自**按 G，**没有任何"真的开/真的关"的校验**。
#   而 G 是 **keyup toggle**、开窗时长不稳（实测一次 0.34s 就自关、一次稳开 5s+）⇒
#     · 关了图之后代码以为"关着"，其实那一下**把地图打开了** →
#       紧接着 `Evacuate` 的 `_drive` 里有**触摸拖动转向** → 拖在开着的地图上 = 平移地图
#       （主人原话：「**脚本一直划到地图最左边**」）；
#     · 反过来，以为开着其实已关 → 读到局内画面 → `player=None` → 瞎走。
#   ⇒ 撤离链**必须**走同一套闭环（实现在 `NavBrain._wait_map` / `_close_map`，
#     那两条已经被 6 条离线回归钉住）。
def map_is_open(ctx):
    """地图 UI 此刻开着吗。**三态** True / False / None（None = 闸读不出来）。"""
    return brain()._map_is_open(ctx)


def open_map(ctx, act, log=None):
    """按 G 开图，并**确认真的开了**（闭环）。返回 bool。

    ⚠️ 返回 False 时 **地图状态未知** → 调用方**不得**接着做任何依赖地图的事
       （既不读、也不发拖动）。本函数已把 `brain().map_open` 记成 False。
    """
    b = brain(log=log)
    # ★ 2026-11-25：G 是 toggle。地图可能已经被上一相位/上一拍打开，
    #   这时再 key_tap 一下会**把它关掉**，随后 `_wait_map(True)` 必然超时，
    #   真机表现为「每拍都开图失败、地图永远读不到」。
    #   ⇒ 开图必须是幂等的：闸已经说开着就直接返回，绝不再按 G。
    already = b._map_is_open(ctx)
    if already is True:
        b.map_open = True
        if log:
            log("[Nav] 地图已经开着（幂等开图）→ 不再按 G")
        return True
    if act(ctx, "导航：开地图(%s)" % b.open_key, _gate("nav_map"),
           ctx.inp.key_tap, b.open_key):
        b.map_open = True
    ok = b._wait_map(ctx, True)
    if not ok:
        b.map_open = False
        if log:
            log("[Nav] ⚠️ 按 G 后 %.1fs 内没等到地图闸 → 当作没开（不读、不关）"
                % b.open_wait)
    return ok


def close_map(ctx, act, log=None):
    """关地图并**确认真的关上了**（闭环）。返回 bool。

    ⚠️ 返回 False = 没关掉 → 调用方这一拍**绝不能发任何拖动/移动**。
    """
    return brain(log=log)._close_map(ctx, act)


def confirm_player(ctx, act, log=None):
    """★★ 开图读一次「玩家标记」—— 确认**人真的在关卡里**（主人 ground truth，2026-09-30）。

    为什么必须有它（主人原话）：
         「没有玩家标记是因为你**还在准备房间（有倒计时那个）**，
           只有**出了那个房间**才有**黄色角色雷达**」

    ⇒ `EnterGate` 原来拿"蓝带连续归 0"当"已穿门"的判据 —— 那**不等于**真的出去了
      （蓝带归 0 只说明"看不到那团蓝光了"）。真机后果：角色被交给 `Explore` 之后
      **在准备房间里乱走**（`寻路扫描` 88 次 / `寻路前进` 0 次 / 背包峰值 60 / 产出 0）。

    返回**三态**（⚠️ 别把三态压成两态，否则"读不出"会被误判成"没出去"）：
      · `True`  —— 读到玩家标记 ⇒ 确认在关卡里；
      · `False` —— 地图**开成了**、但**没有**玩家标记 ⇒ 确认**还在准备房间**；
      · `None`  —— 开图失败 / 地图闸都没读到 / **视图不是「我的位置」** ⇒ 不下结论。

    ⚠️⚠️ 2026-10-01 **行为变更（需真机灰度）**：`MapReader.read()` 此前因为一个
        回归把 `out["player"]` 永远写成 `None`（`blobs = self._gold_blobs(img)`
        顶掉了赋值，见 `core/hud.py` 的修复注释）⇒ **本函数在真机上一直恒返回
        `False`**，`EnterGate` 每次都判"还在准备房间"→ 回 SEEK 重试满 3 轮 → 交还
        `Explore`。修复后它会**真的开始判 True**。方向是对的，但属于"从没生效过
        的判据第一次生效"，**必须真机验证**再依赖它。

    ⚠️ **为什么视图不是「我的位置」就返回 `None`**（而不是照 `player` 判）：
        全览视图**也画**玩家标记（已实测，见 `hud.MAP_PLAYER_BANDS`），但全览那一段
        面积带（60~340px）的**假阳率尚未标定**（负样本里没有"全览且人不在关卡"的帧）。
        拿未标定的检测去放行 `Explore` ⇒ 一旦假阳就是"人还在准备房间却被放出去乱走"
        （那正是本函数存在的理由）。⇒ **宁可漏检（退回旧行为），不可误放行**。
        标定全览假阳率之后再放开这一条。
    """
    if not open_map(ctx, act, log=log):
        return None                     # 地图没开成 → 状态未知，绝不据此下结论
    try:
        ctx.grab()                      # 地图是**覆盖层**：必须重抓一帧再读，否则读到上一帧的场景
        mv = getattr(ctx.perceive(), "map_view", None) or {}
        if not mv.get("found"):
            return None                 # 连地图闸都没读到 → 还是"不下结论"
        if _view_gate_on() and mv.get("view") != "myloc":
            # 全览 / 视图未知：全览带假阳率未标定 ⇒ **不下结论**（见 docstring）
            if log:
                log("[Nav] 出房间确认：视图=%s（非「我的位置」）→ 不下结论"
                    % mv.get("view"))
            return None
        return bool(mv.get("player"))
    except Exception as e:
        if log:
            log("[Nav] confirm_player 读图异常（不下结论）：%r" % (e,))
        return None
    finally:
        close_map(ctx, act, log=log)    # ★ 无论读成没读成，都不能把图留着（开着图发拖动=平移地图）
