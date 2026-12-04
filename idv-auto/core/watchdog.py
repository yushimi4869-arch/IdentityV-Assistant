# -*- coding: utf-8 -*-
"""画面「僵死」看门狗 —— **超过 N 秒画面几乎不变 → 分级自救**。

主人 ground truth（2026-09-29 真机）：
    「进入等待房间开始的时候卡在门的边缘，在那个角度进不去。
      加一个卡死检测，如果当前画面超过 N 秒没有变化，
      就进入下一步或者说**重新感知画面进行调整**。」

为什么项目里已有 `Explore._stuck_check` 还不够（**两者互补，不是替代**）：

| | `Explore._stuck_check` | 本看门狗 |
|---|---|---|
| 判据 | **帧间**差（相邻两帧 < 2.5） | **时间窗**（对窗口起点那帧比，连续 N 秒没变） |
| 出场 | 只在 `_search_tick==1` 且 SCAN/MOVE 相位 | **每一拍、任何状态**都能用 |
| 动作 | 只转向（±90/180） | 分级：退开 → 掉头 → **重感知** |

⇒ 帧间判据**灵但脆**：只要有一点点抖动（镜头微晃 / 粒子 / 走路动画）就 < 2.5 不成立，
  于是"顶着门框按 W"这种**极小抖动但零位移**的死角永远判不出来。
  时间窗判据**钝但稳**：它问的是"这 4 秒里画面到底动过没有"。

⚠️ 阈值的方向性：`th_frac` 取小 → 容易误判（把"在空旷走廊直走"当成僵死）；
  所以要配 `dead_sec`（要僵**够久**才算）与 `clear_sec`（真的走起来了就把阶梯清零）。

⚠️⚠️ 2026-09-29 真机标定 —— **度规换过一次**，别再用"灰度均值差"：
   真机跑 420s、角色贴墙 6 分钟，看门狗**一次都没触发**；离线复算发现
   **零输入的静止画面**灰度均值差就有 **3.98~6.19**（树叶摆动+待机动画），
   而当初的 `th=2.2` 比它还小 ⇒ 判据恒为"在动"，等于**没接线**。
   现改用「**灰度差 > `diff_px` 的像素占比**」：整幅平移 vs 局部抖动分得很开
   （真协议实测空档：静止 ≤0.0365 / 前进 ≥0.0856；标定工具 `tools/stall_baseline_probe.py`）。
   **已知盲区**：本判据抓不到"顶着墙原地蹭"（那时画面照样在晃）—— 那要靠
   位移/进展判据，见 `__init__` 里的说明。
   ★ 2026-09-29 补的**半解**：`lock_level` / `push_locked`（"卡死记忆"）——
     不去改判据，而是**在阶梯到 `lock_level` 之后禁止一切"前进"**，直到真的走起来
     （阶梯清零）。依据是真机日志里"救出来→立刻撞回去"的死循环，见 `push_locked`。
"""

import numpy as np

try:                                # cv2 只在位时才用；测试桩可以只喂 ndarray
    import cv2
except Exception:                   # pragma: no cover
    cv2 = None


# 自救阶梯的**语义**（具体动作由调用方决定，各状态不一样）
LADDER = (
    "L1 退开半步+侧移+微转（脱离门框/墙角）",
    "L2 后退一大步+转 90°（拉开距离换角度）",
    "L3 掉头 180°+长距离前进 + **重感知**（重开图 / 重扫）",
)


class StallWatchdog:
    """画面时间窗僵死检测 + 分级计数。**纯逻辑，不发任何输入。**

    用法（每拍调一次，`now` 用 `time.time()`）：

        lvl = ctx.stall.tick(ctx.frame, now)
        if lvl:
            ...执行第 lvl 级自救...

    返回 0 = 正常；1/2/3 = **应当执行第几级自救**（同一僵局不会重复报同一级，
    而是按 `cool_sec` 冷却后升级，直到 `max_level`）。
    """

    def __init__(self, enabled=True, dead_sec=4.0, th_frac=0.060, diff_px=40.0,
                 cool_sec=2.5, clear_sec=5.0, max_level=3, size=(64, 48),
                 lock_level=2, lock_max_sec=0.0, l3_turn_seq=(180.0, 90.0),
                 l3_turn_dir=1.0):
        self.enabled = bool(enabled)
        self.dead_sec = float(dead_sec)     # 画面连续多久不变 → 判僵死
        # ★★ 2026-09-29 真机标定后**换了度规**（原 `th=2.2` = 灰度均值差）：
        #   真机跑 420s，角色贴墙 6 分钟，看门狗**一次都没触发**。离线复算：
        #   脚本已退出、**一根键都没按**（角色完全静止）时，灰度均值差却是
        #   **3.98 ~ 6.19** —— 远超 2.2 ⇒ **永远判"在动"**，判据实际是**死的**。
        #   噪声源 = **树叶/植被摆动 + 待机动画 + 镜头微晃**（与角色无关）。
        #   实采对照（`tools/stall_baseline_probe.py`，局内同一机位）：
        #     ┌──────────────┬──────────────────┬──────────────────┬──────────┐
        #     │ 度规          │ 静止（零输入）      │ 前进（按住 W）      │ 空档      │
        #     ├──────────────┼──────────────────┼──────────────────┼──────────┤
        #     │ 灰度均值差     │ 3.98 ~ 6.19       │ 4.45 ~ 10.37      │ **重叠**  │
        #     │ 像素差>40 占比 │ ≤ 0.0365          │ ≥ 0.0856          │ ✔ 干净   │
        #     └──────────────┴──────────────────┴──────────────────┴──────────┘
        #   ⚠️ 量法必须按**本类真协议**：参照帧会在 `dead_sec` 内**老化**（噪声随时间累积），
        #     所以要比"当前帧 vs 最多 4s 前那帧"，**不是**相邻帧 —— 相邻帧会高估空档
        #     （第一版 `th_frac=0.040` 就是这么栽的：相邻帧看着宽松，真协议回放卡在 0.041）。
        #   ⇒ 改用「**变化幅度 > `diff_px` 的像素占比**」：≥ `th_frac` = 画面在动。
        #     取 `diff_px=40 / th_frac=0.060`（空档 (0.0365, 0.0856] 的中部）。
        #   为什么这个度规更稳：风吹树叶是**局部小幅**变化（均值被拉高但没几个像素超过 40），
        #     而"人真的在走"是**整幅平移**（大比例像素剧变）。
        #   ⚠️ **判据盲区（已知，未解决）**：拿不到"顶着墙原地蹭"——那种情况镜头照样
        #     晃、画面照样在动（实测按 W 顶着墙也有 0.047~0.089）⇒ 本度规判"在动"。
        #     要抓"按着 W 却没位移"，得用**位移/进展判据**（地图上的玩家标记坐标、
        #     或背包价值/探索目标长时间不涨）。见 MEMORY 待办 —— 不要指望像素差。
        self.th_frac = float(th_frac)       # 「大变化像素」占比阈值（0~1）
        self.diff_px = float(diff_px)       # 多大的灰度差算"一个大变化像素"（0~255）
        self.cool_sec = float(cool_sec)     # 两次自救之间的冷却（防疯狂刷）
        self.clear_sec = float(clear_sec)   # 连续动多久 → 阶梯清零（说明真脱困了）
        self.max_level = int(max_level)
        self.size = tuple(size)
        # ★★ 2026-09-29 新增：**推进锁**（"卡死记忆"）——
        #   真机实锤（`logs/run.log` 17:56:53~17:57:10）：看门狗**确实**在救
        #   （L1 退开 → L2 转90° → L3 掉头180° 全触发了），可**每次救完，
        #   `FollowLine` 一拿回控制权就朝同一根指引线继续按 W** → 又顶回同一堵墙。
        #   帧差从头到尾恒 **0.05**（角色零位移）⇒ "救出来 → 立刻撞回去"的死循环。
        #   ⇒ 光有"分级自救"不够，还要有人**记住卡过**：阶梯到了 `lock_level` 就
        #     认定"这是真卡住、不是误判"，**在真正走起来之前，谁也不许再往前顶**。
        #   · `lock_level=0` → **本功能关闭**（回到旧行为，一个字节都不变）—— 灰度开关。
        #   · 解锁条件 = 阶梯被清零（`clear_sec` 连续动 或 `reset()`）——
        #     也就是"真的脱困了"，而不是"自救动作做完了"。
        self.lock_level = int(lock_level or 0)
        # ★★ 2026-09-29 夜场 C 班：**锁的最长时长**（`0` = 不限时 = 旧行为）。
        #   为什么必须有它（真机实锤 `logs/run.log` 23:29~23:31）：解锁条件写的是
        #   "阶梯清零 = 真的走起来"，可本锁自己**禁止前进** ⇒ 走不起来 ⇒ 阶梯永不清零
        #   ⇒ **永久锁死**（那一局 `寻路前进` 0 次、僵死 16 次，而通道实验证明转向+前进都好）。
        #   超时后**强制放行一次**（清阶梯、重新观察并计数）。
        self.lock_max_sec = float(lock_max_sec or 0.0)
        # ★★ 2026-09-29 夜场 C 班（**主人指定的修法**）：L3 的转角**单调同向累积**。
        #   真机实锤（`--from Explore` 150s）：僵死 **17 次**、产出 0 ——
        #   原来**每次 L3 都掉头 180°**，连续触发时**互相抵消**：
        #     掉头 180° → 前进 2.5s → 松键 → 静止 4s → 又判僵死 → **再掉头 180°**（转回原朝向）
        #     ⇒ **净位移 ≈ 0**（原地打转）。
        #   这正是前任在 `Explore._stuck_turn_dir` 注释里记过的**乒乓球**老毛病
        #   （当时修的是 Explore 的卡住脱离；**看门狗 L3 是同一形态**）。
        #   ⇒ 序列 `(180, 90)` = **首次掉头 180°，之后每次固定同向 90°**
        #     （3 次 270°、4 次 360° —— 净旋转真的累积，一定扫得出死角）。
        #   ⚠️ `l3_turn_seq=()` → 恒 180°（**旧行为一个字节不变**，D006 可回退）。
        self.l3_turn_seq = tuple(l3_turn_seq or ())
        self.l3_turn_dir = 1.0 if float(l3_turn_dir) >= 0 else -1.0   # 固定同向（别交替）


        # ★ 自救动作的**剩余拍数**。放在**看门狗**上而不是各状态里 ——
        #   这样 Explore 发起的自救动作即使中途切到 FollowLine 也会照常倒数并松键
        #   （键盘是**有状态**的，没人松手角色会一直倒退/前进）。
        self.maneuver_left = 0
        self.reset()

    def reset(self):
        """清空窗口、阶梯与自救动作（跨状态/跨局调用；也用于"刻意原地等"的场合）。"""
        self._ref = None
        self._t0 = 0.0
        self._level = 0
        self._next_at = 0.0
        self._moving_since = None
        self.maneuver_left = 0
        self.fires = 0                      # 累计触发次数（日志/回归用）
        self.pushes_blocked = 0             # 「推进锁」挡下的次数（日志/回归用）
        self.last_diff = None               # 最近一次"大变化像素占比"（判据值）
        self.last_mean = None               # 最近一次灰度均值差（旧度规，只做观测）
        self._locked_since = None            # ★ 锁开始时（None = 当前没锁）
        self.lock_timeouts = 0               # ★ 锁超时强制放行的次数（日志/回归用）
        self.l3_count = 0                    # ★ 本局已做过几次 L3（决定"同向累积"转多少度）

    def l3_turn_deg(self, nth):
        """第 `nth` 次 L3 该转多少度（正数；方向由调用方乘 `l3_turn_dir`）。

        `l3_turn_seq=(180, 90)` ⇒ 首次 180°、之后都是 90°（**同向累积**，见 `__init__` 注释）。
        `l3_turn_seq=()` ⇒ 恒 180°（**旧行为**）。序列用尽后就停在最后一项（不越界）。
        """
        seq = self.l3_turn_seq
        if not seq:
            return 180.0
        return abs(float(seq[min(int(nth), len(seq) - 1)]))



    def rearm(self):
        """只清**观察窗口**、保留阶梯等级 —— 用于"刚做完一个大动作，重新开始观察"。"""
        self._ref = None
        self._t0 = 0.0
        self._moving_since = None

    def exempt(self):
        """★★ 2026-10-02（真机实锤）：**「本次判定不适用」—— 清窗口**与阶梯**，保留累计计数**。

        为什么需要它（`logs/run_viewfix4.log` 第 7 局，室内路线的**决定性**证据）：
          · 本判据量的是**全屏帧差**，前提是"角色移动 ⇒ 画面大幅变化"。
            而**地图界面是全覆盖层**，且室内路线**跨拍保持地图开着**（设计如此）
            —— 全览视图下地图**固定不滚**，角色走动时**只有玩家标记动几个像素**
            ⇒ 帧差实测 **0.00~0.05**（< `th_frac`）⇒ **必然判"僵死"**，纯误判。
          · 该局 16 次触发全部如此：19:40:07~09 玩家还在 `(1091,701)→(1071,713)`
            正常推进（余距 84→62px），19:40:09 就判僵死并**转 90° 后退**，
            19:40:12 玩家被带到 `(1355,748)`（余距 **327px**，跳变 270px）
            ⇒ 自救动作**把角色带偏**，反过来毁掉室内路线正在做的走位。
          · ⇒ 调用方一旦知道"帧差判据此刻不成立"，就该**作废这一轮判定**：
            用本方法而不是 `reset()`，因为 `reset()` 会把 `fires` / `l3_count` /
            `pushes_blocked` 这些**观测与局内累计**一起抹掉（复盘时需要它们）。
        为什么**连阶梯一起清**（`_level=0`）：触发几轮后阶梯会到 `lock_level`
          ⇒ `push_locked` 变 True ⇒ `FollowLine` 拒绝跟线、`Explore` 拒绝前进。
          可这个阶梯**是建立在假阳之上的** ⇒ 不清掉就等于"用错判据把前进锁死"。
        为什么**清 `_locked_since`**：同上 —— 锁的开始时刻也是假信息。
        ⚠️ 调用方必须**自己**确认"判据真的不适用"（例如地图闸读到 `True`）；
           闸读不出来（`None`）时**不许**调本方法（那是"不知道"，不是"不适用"）。
        """
        self._ref = None
        self._t0 = 0.0
        self._level = 0
        self._next_at = 0.0
        self._moving_since = None
        self._locked_since = None
        self.maneuver_left = 0

    # ---------- 内部 ----------
    def _gray(self, frame):
        if frame is None:
            return None
        try:
            g = np.asarray(frame)
            if g.ndim == 3:
                if cv2 is None:
                    # 没 cv2 时用均值近似灰度（够用：只比"变没变"）
                    g = g.mean(axis=2)
                else:
                    g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
            if cv2 is not None:
                return cv2.resize(g, self.size)
            # 无 cv2：手写最近邻缩放（避免为一个测试依赖引入 opencv）
            h, w = g.shape[:2]
            th, tw = self.size[1], self.size[0]
            ys = (np.arange(th) * h / th).astype(int)
            xs = (np.arange(tw) * w / tw).astype(int)
            return g[ys][:, xs]
        except Exception:
            return None

    # ---------- 主循环 ----------
    def tick(self, frame, now):
        if not self.enabled:
            return 0
        # ★★ 2026-09-29 夜场 C 班：**锁超时强制放行**（每拍先判，早于一切分支）。
        #   依据：解锁条件（阶梯清零 = 真的走起来）与"禁止前进"互斥 ⇒ 会自锁死。
        #   超时 → 清阶梯（相当于"重新给一次机会"）并记一笔，下一拍 `push_locked` 即为 False。
        #   ⚠️ `lock_max_sec=0` → 这段完全不生效（旧行为一个字节不变，D006）。
        if (self.lock_max_sec > 0 and self._locked_since is not None
                and float(now) - self._locked_since >= self.lock_max_sec):
            self._level = 0
            self._locked_since = None
            self.lock_timeouts += 1
        g = self._gray(frame)
        if g is None:
            return 0
        if self._ref is None:               # 首帧：起窗
            self._ref = g
            self._t0 = float(now)
            return 0
        try:
            dd = np.abs(g.astype(np.int16) - self._ref.astype(np.int16))
            d = float((dd > self.diff_px).mean())     # ← 判据：「大变化像素」的**占比**
            self.last_mean = float(dd.mean())         # 观测用（旧度规，只打日志）
        except Exception:
            return 0
        self.last_diff = d

        if d >= self.th_frac:               # ---- 画面在动 ----
            if self._moving_since is None:
                self._moving_since = float(now)
            elif now - self._moving_since >= self.clear_sec:
                self._level = 0             # 真的走起来了 → 阶梯清零
            self._ref = g                   # 窗口跟着动，永远以"最后一帧有变化"为起点
            self._t0 = float(now)
            return 0

        # ---- 画面没变：窗口还在长 ----
        self._moving_since = None
        if now - self._t0 < self.dead_sec or now < self._next_at:
            return 0
        # 触发：升级 + 冷却 + 重新起窗（否则同一个僵局每拍都报）
        self._level = min(self._level + 1, self.max_level)
        if (self.lock_level > 0 and self._level >= self.lock_level
                and self._locked_since is None):
            self._locked_since = float(now)      # ★ 记下"锁开始"的时刻（超时放行用）
        self._next_at = float(now) + self.cool_sec
        self._ref = g
        self._t0 = float(now)
        self.fires += 1
        return self._level

    @property
    def level(self):
        return self._level

    @property
    def push_locked(self):
        """★ 「别再往前顶」—— 阶梯到了 `lock_level` 就是**真卡住**，不是误判。

        真机依据：`logs/run.log` 17:56:53~17:57:10，看门狗 L1/L2/L3 全触发了，
        可 `FollowLine` 每次拿回控制权就朝同一根指引线继续按 W → 帧差恒 0.05（零位移）。
        ⇒ 在"真的走起来"（阶梯清零）之前，**任何"前进"动作都不许发**。

        `lock_level=0` → 恒 False（功能关闭，旧行为不变）。
        """
        return bool(self.enabled and self.lock_level > 0
                    and self._level >= self.lock_level)

    def note_push_blocked(self):
        """调用方挡下一次"前进"时记一笔（只计数，供日志与回归断言）。"""
        self.pushes_blocked += 1

    def describe(self, lvl):
        """把级别翻成人话（日志用）。"""
        i = int(lvl) - 1
        return LADDER[i] if 0 <= i < len(LADDER) else "L? 未知级别"
