"""可交互物（**门 / 箱子**）—— 触发策略 + 徽章的**后台采样**。

── 为什么单独一个模块 ─────────────────────────────────────────────
  1. 门 / 箱子的**触发方式故意不同**，这是全项目最容易改错的一处：

       · **门 = 边沿触发**：按一次 → 不再按，直到提示消失。
         理由：室内门推开后**图标照留**（实拍 s06）→ 电平触发会把门反复开/关。
         真机实据（2026-09-27/28，见 `hud.DoorPromptReader` 顶部注释）：
           10:37:02 按一次（未开图标 0.47）把门推开 → 10:37:03 又按一次（已开 0.66）
           → **把门又关回去了**。
       · **箱子 = 电平触发**：徽章还在就按（受 `chest_cd` 节流）。
         理由：开箱靠**连续点按**推进度 —— 实拍 s19「按下 F 进度还是 0」→ s20「连续点按开箱中」。

     `tools/assist.py::Assist.try_interact` 有一份**行为等价**的实现，已被
     `tools/selftest.py [31]` 的 11 条断言钉死。状态机要用**同一套语义**，
     所以把判定抽成纯逻辑 `InteractPolicy`，两边共用同一份规则。
     ⚠️ 两份实现**暂未合并**（assist 那份仍在跑真机），见 docs/context/DECISIONS.md。

  2. 箱子的「F 徽章」是**世界锚定**的模板匹配，实测 **21.4ms/次** ——
     项目硬约定「别塞主循环」→ `BadgeSampler` 做成后台线程：
     主循环只 `push(frame)`（换掉最近一帧，不阻塞）与 `latest()`（读结论 + 拒过期）。

── 判据（都是实拍的，各自有独立回归）──────────────────────────────
  · 门   `hud.DoorPromptReader`   **固定屏位**，字形三模板，空档 [0.534, 1.000] → 阈 0.75
  · 箱子 `hud.InteractBadgeReader` **世界锚定**，模板匹配，空档 [0.605, 0.875] → 阈 0.75
  · 拾取面板 `hud.PickupReader`   ~127ms OCR → 只做**节流**轮询，用来挡掉
    "面板右侧那格 F 徽章被误检成箱子"（真机在 (1582,373) 连按了 22 次）
"""
import threading
import time

from . import hud

#: 门提示「字形 → 中文」（日志 / 意图表用）
DOOR_KIND_ZH = {
    "gate": "大门/等待房间门",
    "indoor_shut": "室内门·未开",
    "indoor_opened": "室内门·已开",
}


def no_badge():
    """「没有徽章」的标准返回值。

    ⚠️ 每次都返回**新 dict** —— 别共用同一个实例，调用方可能往里塞字段。
    """
    return {"found": False, "score": -1.0, "center": None, "scale": None}


def no_action(target=None, why=""):
    """「这一拍不动作」的标准返回值（`InteractPolicy.decide` 的统一出口）。"""
    return {"act": False, "target": target, "label": "", "why": why}


def resolve_interact_cds(cfg):
    """开箱链提速后的**实际冷却**（`main.py` 与 `tasks.states._policy` 的单一真源）。

    ★ 2026-12-02 220447：这两处曾各写一份 `_fast/_chest_cd/_pickup_cd` 推导，
      结果 `main.py` 硬编码旧冷却、`_policy` 用新冷却 ⇒ 真机开箱 F 连点仍是 0.6s。
      现在统一从这里取，改一处即两处一致。

    返回 `(chest_cd, pickup_cd)`：
      · 开箱链（`chest_chain_enabled`）与提速（`chest_progress_fast_enabled`）都开
        → `chest_progress_cd_sec` / `pickup_fast_cd_sec`（默认 0.18 / 0.30）；
      · 任一关闭 → 旧 `chest_cd` / `pickup_cd`（逐字节回退，D006）。
    """
    c = cfg or {}
    fast = (bool(c.get("chest_progress_fast_enabled", False))
            and bool(c.get("chest_chain_enabled", False)))
    chest_cd = (float(c.get("chest_progress_cd_sec", 0.18) or 0.0)
                if fast else float(c["chest_cd"]))
    pickup_cd = (float(c.get("pickup_fast_cd_sec", 0.30) or 0.0)
                 if fast else float(c.get("pickup_cd", 1.0)))
    return chest_cd, pickup_cd


class InteractPolicy:
    """门 / 箱子的**触发决策** —— 纯逻辑：不读图、不发键、不依赖 ctx。

    典型用法（主循环里）：

        pol = ctx.interact_policy
        if pol.should_engage(door, badge, now):      # 只读探测：值不值得进交互状态
            -> 转移到 Loot
        ...
        d = pol.decide(door, badge, now)             # 有状态：这一拍到底按不按
        if d["act"]:
            ctx.inp.key_tap("f")

    ⚠️ 策略对象**必须跨状态存活**（挂在 `ctx.interact_policy` 上）：
       `_door_armed` 这类记忆一旦随状态 `enter()` 重建，门就会被反复开/关。
    """

    def __init__(self, door_cd=1.2, chest_cd=0.6, chest_stale=1.5,
                 pickup_poll=2.0, use_pickup=True, give_up_sec=8.0,
                 pickup_cd=1.0, pickup_give_up=6, pickup_enabled=True,
                 pickup_forget_miss=3, gate_only_when_evac=True, log=None):
        self.door_cd = float(door_cd)          # 门的两次按 F 冷却（秒）
        self.chest_cd = float(chest_cd)        # 箱子的两次按 F 冷却（秒）
        self.chest_stale = float(chest_stale)  # 徽章结论过期阈值（秒）
        self.pickup_poll = float(pickup_poll)  # 拾取面板 OCR 的节流间隔（秒）
        self.use_pickup = bool(use_pickup)
        # ★★ 2026-10-01「可拾取」面板 → **真的按 F 拾取**（见 `decide` 里的长注释）
        self.pickup_enabled = bool(pickup_enabled)   # 总闸（关掉 = 回到旧的"只当护栏"）
        self.pickup_cd = float(pickup_cd)            # 两次拾取按 F 的冷却（秒）
        self.pickup_give_up = int(pickup_give_up)    # 连按这么多次面板还在 → 收手
        # 连续这么多次轮询都没看到面板 → 才认定"面板真的消失"并清零连按计数。
        # ⚠️ 见 `_pickup_miss`：用**次数**而非秒，以对付 OCR 抖动 + 采样间隔变化。
        self.pickup_forget_miss = max(1, int(pickup_forget_miss))
        # 「连按无效就收手」的抑制时长 —— 见 give_up()。这是**新增**行为，assist 那份没有
        # （它用的是"连 5 次无变化 → 永久停用开箱"，对本状态机太狠）。
        self.give_up_sec = float(give_up_sec)
        # ★★★ 2026-10-03（用户："进室内后就别出门了"）：**大门只在撤离时开** ★★★
        #   观察：脚本把角色从大门又跑出室外（前面的路全白走）。用户澄清大门 =
        #   **进出各开一次**、室内门要手动开 ⇒ 门本身不是"重复空转"，但**非撤离时
        #   不该开大门** —— 开了就出楼。地图上**有大门图标** ⇒ 可识别（`kind=="gate"`）。
        #   撤离时由 `tasks.states._policy()` 每拍同步 `ctx.evacuating` 恢复开门。
        #   ⚠️ **可回退**（D006）：`gate_only_when_evac=False` ⇒ 旧行为（大门随时可开）。
        self.gate_only_when_evac = bool(gate_only_when_evac)
        self.evacuating = False       # 由 `_policy()` 每拍从 `ctx.evacuating` 同步（单一真源）
        self.indoor = False           # 由 `_policy()` 每拍从 `ctx.entry_node_done` 同步
        self._suppress_until = 0.0
        # ★ 2026-12-06 P0-1（D006 可回退）：假阳性/超时退出 Loot 后的箱子坐标短黑名单。
        #   元素 `(cx, cy, expire_at, radius_px)`；`sec/px` 由调用方动态读
        #   `config.INTERACT` 传入 ⇒ 本类**构造签名不变**，冻结运行的 IVA
        #   `engine/tasks/journal_task.py` 不传新关键字也能热同步生效。
        self._chest_blacklist = []
        self.log = log
        # ---- 门：边沿触发的"武装"记忆 ----
        self._door_armed = True
        self._last_door = 0.0
        # ---- 箱子：电平触发 + 冷却 ----
        self._last_chest = 0.0
        # ---- 拾取面板：电平触发 + 冷却 + 连按计数 ----
        self._last_pickup = 0.0
        self._pickup_acts = 0
        # 连续**没看到**面板的轮询次数 —— 用它判"面板真的消失了"，才清零连按计数。
        # ⚠️⚠️ 为什么用「次数」而不是「秒」：实测 OCR 会**抖动**
        #    （第 10 局那 9 帧里 00036/00038/00043 漏读），而采样间隔本身就会变
        #    （真机 2s 一次、离线回放 5s 一帧）。用秒做宽限时，
        #    "一次漏读" 在间隔大于宽限时会把计数清零 ⇒ `pickup_give_up` 永远达不到
        #    ⇒ 收手机制形同虚设。改成"连续 3 次都没看到"才是与采样率无关的判据。
        self._pickup_miss = 0
        # ---- 拾取面板护栏（~127ms OCR → 节流轮询，只写结论）----
        self._pickup = None
        self._pickup_open = False
        # ★ 2026-12-07 b30 P0-1（D006 可回退）：拾取面板**折叠态**（表头「拾取列表」）。
        #   只由 `poll_pickup` 写；`should_engage` / `decide` **绝不**据此触发 ——
        #   只有 `Loot` 在开箱后按 H 展开它（见 tasks/states.py::Loot）。
        self._pickup_folded = False
        self._pickup_polled = 0.0
        self._pickup_disabled = not self.use_pickup

    # ================= 只读探测 =================
    def should_engage(self, door, badge, now=None):
        """**只读**：现在值不值得进交互状态（`Explore` 用它决定要不要转 `Loot`）。

        与 `decide()` 的区别：本函数**不改任何记忆** → 可以每帧随便调。

        门那三个"不该按"的分支（进度环在转 / 已开 / 字形没认出来）在这里就挡掉，
        因为那些情况下**根本不该进交互状态**（进去也只是站着发呆）。

        ⚠️⚠️ 2026-10-01 修掉一处**死锁**：旧实现里"拾取面板开着 → return False"，
           而面板开着恰恰是**最该进交互状态**的时候（面板弹出 = 我站在可拾取物前）
           ⇒ `Explore` 永远不转 `Loot` ⇒ **没有任何人按 F** ⇒ 产出 0。
           真机实锤（第 10 局 `frame_00034~00047`）：面板连续开 **9 帧（≈45 秒）**，
           物品「旧衣架 x1 价值 **1200**」一直在那儿，角色一步没做。
           ⇒ 现在：面板开着且**允许拾取**时**必须**返回 True。
           ⚠️ 只有 `pickup_enabled=False`（回退）时才保留旧的"当护栏"语义。
        """
        now = time.time() if now is None else now
        if now < self._suppress_until:
            return False               # 刚连按无效收过手（见 give_up）→ 这段时间别再来
        d = door or {}
        if d.get("present"):
            if d.get("active"):
                return False            # 进度环在转 → 只需等它转完，不是"要做的事"
            if (d.get("kind") == "gate" and self.gate_only_when_evac
                    and self.indoor and not self.evacuating):
                return False            # 已进楼未撤离的大门禁止打开，避免进 Loot 后连待 320 拍
            if d.get("kind") not in hud.DOOR_PRESSABLE:
                return False            # 已开 / 字形未知 → 一律不动
            return bool(self._door_armed)   # 已按过、提示还没消失 → 不去打扰
        # 门提示不在 → 才轮到拾取面板 / 箱子
        if self._pickup_open:
            # ★★ 面板开着 = 站在可拾取物前 ⇒ **该进去按 F**
            #    （旧实现这里 return False，正是那段 45 秒空转的成因）
            return bool(self.pickup_enabled)
        b = badge or {}
        if not (b.get("found") and b.get("center")):
            return False
        # ★ 2026-12-06 P0-1（D006 可回退）：假阳性/超时退出的箱子坐标冷却期内不重入
        #   （仅箱子分支检查；门/拾取面板在上面已各自返回，绝不受影响）。
        if self.is_chest_blacklisted(b["center"], now):
            return False
        return True

    def give_up(self, now=None, sec=None):
        """「连按这么多次目标还在」→ 收手一段时间，**别再进交互状态**。

        ⚠️ 为什么必需：箱子的 F 徽章是**世界锚定**判据，会有假阳性（拾取面板那格、
           或者还离得不够近）。没有这道抑制的话，`Explore` 会一遍遍把我们送回 `Loot`
           继续按 F —— 真机上就是这么连按了 22 次（2026-09-28，见 hud.InteractBadgeReader）。
        ⚠️ 抑制而不是"永久停用"（assist 是永久停用）：箱子会随镜头移动，过一会儿
           换个位置/角度也许就真能开了，永久停用太狠。
        """
        now = time.time() if now is None else now
        self._suppress_until = now + (self.give_up_sec if sec is None else float(sec))
        return self._suppress_until

    # ================= 箱子坐标短黑名单（2026-12-06 P0-1 · D006 可回退）=================
    def blacklist_chest(self, center, now=None, sec=75.0, px=45.0):
        """把 `center` 附近的箱子徽章拉黑 `sec` 秒（欧氏半径 `px`）。

        ★ 为什么必需（10:28 局实锤）：`chest_progress_no_giveup_enabled=True` 绕过
          `GIVE_UP` 后，拍数上限退出既没 `give_up(now)` 也无坐标冷却 ⇒ 退出后
          **1 秒即重入同一假阳性箱**，最终被监管者击杀「迷失」。
        ★ 只屏蔽**该坐标附近的箱子徽章**（`is_chest_blacklisted` 只在箱子分支查），
          门 / 「可拾取」面板 / 其它位置的箱子都不受影响。
        ⚠️ `sec<=0` 或 `px<=0` ⇒ 不拉黑（D006 回退）。
        ⚠️ 顺手清理过期条目，列表不会无限增长。
        """
        if not center or len(center) < 2 or sec <= 0 or px <= 0:
            return False
        now = time.time() if now is None else float(now)
        self._chest_blacklist = [e for e in self._chest_blacklist
                                 if float(e[2]) > now]
        self._chest_blacklist.append((float(center[0]), float(center[1]),
                                      now + float(sec), float(px)))
        return True

    def is_chest_blacklisted(self, center, now=None):
        """`center` 是否落在黑名单冷却内的某个箱子徽章半径里。

        ⚠️ **纯只读**：不清理、不改 `self._chest_blacklist`（`should_engage`
           每帧都调，别让它有副作用）。
        """
        if not self._chest_blacklist or not center or len(center) < 2:
            return False
        now = time.time() if now is None else float(now)
        cx, cy = float(center[0]), float(center[1])
        for (bx, by, exp, rpx) in self._chest_blacklist:
            if now < exp and (cx - bx) ** 2 + (cy - by) ** 2 <= rpx * rpx:
                return True
        return False

    def clear_chest_blacklist(self):
        """清空坐标黑名单（新一局/新回合复位，防跨局残留）。"""
        self._chest_blacklist.clear()

    # ================= 有状态决策 =================
    def decide(self, door, badge, now=None):
        """这一拍到底按不按 F。

        返回 `{'act': bool, 'target': 'door'|'chest'|None, 'label': str, 'why': str}`。

        `act=True` 时**这里已经记好账**（门的边沿触发会当场解除武装）→
        调用方按完不需要再做任何登记。
        """
        now = time.time() if now is None else now
        if now < self._suppress_until:
            return no_action(None, "刚连按无效收过手（抑制中）")

        d = door or {}
        if d.get("present"):
            k = d.get("kind")
            zh = DOOR_KIND_ZH.get(k, "类型未识别")
            ib = d.get("icon_bright", 0.0)
            rb = d.get("ring_bright", 0.0)
            ks = d.get("kind_score", -1.0)
            if d.get("active"):
                # 环在转 = **大门/等待房间门**正在走进度 → 绝不重复按（会把进度打断/重来）
                return no_action("door", f"门({zh})交互进度环在转(环{rb:.2f}) → 等着，不重复按 F")
            # ★★★ 2026-10-03（用户："进室内后就别出门了"）：**进楼后才禁止开大门** ★★★
            #   ⚠️⚠️ 语义别搞错（我第一版就错了，被钉子 `test_progress_complete_is_not_entered`
            #      当场抓住）：不是"非撤离不开大门" —— **进楼时也要开大门**！
            #      正确三分：进楼前（`indoor=False`）**开**（进楼）｜进楼后未撤离
            #      **不开**（别出门，出去就白走了）｜撤离（`evacuating=True`）**开**（出去）。
            #   `indoor` 由 `tasks.states._policy()` 同步 `ctx.entry_node_done`（单一真源）。
            #   ⚠️ **可回退**（D006）：`gate_only_when_evac=False` ⇒ 旧行为。
            if k == "gate" and self.gate_only_when_evac and self.indoor and not self.evacuating:
                return no_action("door", f"门是**大门**(字形{ks:.2f}) 且已进楼、未在撤离 "
                                         f"⇒ **不开**（开了会跑出室外；撤离时才恢复）")
            if k == "indoor_opened":
                return no_action("door", f"门是**已开**状态(字形{ks:.2f}) → 不按 F"
                                         f"（按了会把刚打开的门又关上）")
            if k not in hud.DOOR_PRESSABLE:
                return no_action("door", f"门提示在但**字形没认出来**(字形{ks:.2f}) → 保守不按"
                                         f"（宁可少开一次门，也别把门关上）")
            if not self._door_armed:
                return no_action("door", "门已按过一次、提示还没消失 → 不再按（边沿触发）")
            if now - self._last_door < self.door_cd:
                return no_action("door", f"门按 F 冷却中（<{self.door_cd:.1f}s）")
            # ★★ 边沿触发：**当场解除武装**，直到提示消失才会重新武装
            self._door_armed = False
            self._last_door = now
            return {"act": True, "target": "door",
                    "label": f"按F(开门·{zh}·图标{ib:.2f}/环{rb:.2f}/字形{ks:.2f})",
                    "why": ""}

        # 门提示不在 → 重新武装（下次遇到门还能按，不会"一次之后就哑了"）
        self._door_armed = True

        # ①-b ★★ 拾取面板 → **按 F 拾取**（2026-10-01 新增，室内产出的第二条通路）
        #
        #   为什么必须在这里处理（真机第 10 局实锤，`logs/_f10_frames/frame_00034~00047`）：
        #     面板连续开 **9 帧（≈45 秒）**，内容一直是「旧衣架 x1｜价值 **1200**」，
        #     而角色**一步都没做** —— 旧代码只把这个面板当"护栏"
        #     （`should_engage` 直接 return False），**没有任何人按 F** ⇒ 产出 0。
        #   面板语义：`hud.PickupReader` 命中 = **面板已弹出** = 我正站在可拾取物前，
        #     此时 `F` 才是"拾取当前项"（否则 F 是别的交互）。
        #   触发方式 = **电平**（与箱子同类，与门的边沿触发相对）：
        #     面板还在就继续按，受 `pickup_cd` 节流；离开物品后面板自然消失。
        #   ⚠️ 按 `F`（拾取当前项）而不是 `H`（拾取全部）：H 是"一键两用"
        #      （还会展开拾取列表），语义更复杂、副作用更大。先按单件，稳妥。
        if self._pickup_open and self.pickup_enabled:
            if now - self._last_pickup < self.pickup_cd:
                return no_action("pickup", f"拾取按 F 冷却中（<{self.pickup_cd:.1f}s）")
            if self.pickup_give_up > 0 and self._pickup_acts >= self.pickup_give_up:
                # 连按这么多次面板还在 ⇒ 这一下不管用（面板可能要鼠标点 /
                # 物品不可拾取 / 已满）→ **收手**，别再按成死循环。
                # ★ 用与箱子同一套抑制机制（`give_up` → `_suppress_until`）：
                #   它同时让 `should_engage` 返回 False ⇒ `Loot` 立刻交还 `Explore`
                #   去继续走路，而不是站在原地耗满 `loot_max_ticks`。
                self.give_up(now)
                return no_action("pickup",
                                 f"已连按 {self._pickup_acts} 次面板仍在 → 收手"
                                 f"{self.give_up_sec:.0f}s（这段时间不再进交互状态）")
            self._pickup_acts += 1
            self._last_pickup = now
            return {"act": True, "target": "pickup",
                    "label": f"按F(拾取「可拾取」面板·第{self._pickup_acts}次)",
                    "why": ""}

        # ② 箱子
        if self._pickup_open:
            return no_action("chest", "「可拾取」面板开着 → 不碰箱子"
                                      "（面板右侧那格 F 徽章会被误检成箱子）")
        b = badge or {}
        if not (b.get("found") and b.get("center")):
            return no_action()
        # ★ 2026-12-06 P0-1（D006 可回退）：同一坐标的假阳性箱子在冷却内 → 不按 F，
        #   否则 Explore 刚退出 1s 又会被送回同一箱（10:28 局「迷失」的成因）。
        if self.is_chest_blacklisted(b["center"], now):
            cx, cy = b["center"]
            return no_action("chest",
                             f"箱子徽章 ({cx:.0f},{cy:.0f}) 在假阳性黑名单冷却内 → 跳过")
        if now - self._last_chest < self.chest_cd:
            return no_action("chest", f"开箱按 F 冷却中（<{self.chest_cd:.1f}s）")
        self._last_chest = now
        cx, cy = b["center"]
        return {"act": True, "target": "chest",
                "label": f"按F(开箱·徽章{b.get('score', -1.0):.2f}@{cx:.0f},{cy:.0f})",
                "why": ""}

    # ================= 拾取面板护栏（节流 OCR）=================
    def poll_pickup(self, frame, now=None, interval=None):
        """**节流**跑一次「可拾取」面板 OCR，只写 `self._pickup_open`。

        `interval`：可选覆盖节流间隔（如开箱后等待「可拾取」面板弹出时用较短轮询）；
        为 `None` 时沿用 `self.pickup_poll`（与旧行为完全一致）。

        ⚠️ `hud.PickupReader` 单次 **~127ms** → 只在**交互状态**里调，别放主循环。
        ⚠️ OCR 引擎缺失 / 读图异常 → **永久停用**这道护栏（退化成"不设防"），
           绝不把异常抛进状态机（那会变成整局中止）。
        """
        if self._pickup_disabled or frame is None:
            return self._pickup_open
        now = time.time() if now is None else now
        eff_poll = self.pickup_poll if interval is None else max(0.0, float(interval))
        if now - self._pickup_polled < eff_poll:
            return self._pickup_open
        self._pickup_polled = now
        try:
            if self._pickup is None:
                self._pickup = hud.PickupReader(log=self.log)
            # ★ 2026-12-07 b30：一次 read 同时取 found / folded（折叠「拾取列表」表头）。
            res = self._pickup.read(frame)
            self._pickup_open = bool(res.get("found"))
            self._pickup_folded = bool(res.get("folded"))
        except Exception as e:                                  # noqa: BLE001
            self._pickup_disabled = True
            self._pickup_open = False
            self._pickup_folded = False
            if self.log:
                self.log(f"[interact] 拾取面板判据不可用 → 停用这道护栏（{type(e).__name__}: {e}）")
        # ★ 面板**真的消失**了 → 连按计数归零（下一个物品重新给足尝试次数）。
        #   ⚠️ 判据是"**连续 N 次**轮询都没看到面板"，不是"这一次没看到" ——
        #      OCR 会抖动（实测第 10 局 9 帧里漏读 3 帧），单次清零会让
        #      `pickup_give_up` 永远达不到（收手机制失效）。
        #   ⚠️ 用**次数**而非秒：采样间隔会变（真机 2s、回放 5s），按秒算宽限
        #      在间隔大时等于没有宽限。详见 `_pickup_miss` 的注释。
        #   ⚠️ 必须放在**写 `_pickup_open` 之后**：放在前面会拿旧值判断。
        if self._pickup_open:
            self._pickup_miss = 0
        else:
            self._pickup_miss += 1
            if self._pickup_miss >= self.pickup_forget_miss:
                self._pickup_acts = 0
        return self._pickup_open


class ChestRepositionPolicy:
    """贴身无按钮：后撤/侧移有界重试的**纯策略**（不读图、不发键、不依赖 ctx）。

    背景（TODO-1212）：地图已扫到紫箱，但角色贴得太近时开箱按钮消失 —— HUD 既无
    `[F]` 徽章也无「可拾取」面板。旧 Loot 一拍即交还 Explore，等于放弃该箱。
    重试闭环在 `tasks.states.Loot` 里：每步 = 移动一小步 → 下一拍重抓帧 → 重新判定。

    步骤序列：
      ① 后撤 S（`retreat_sec`）
      ② 侧移：贴箱侧可推断 → 先朝该侧；推不出 → 两侧各一次（先 A 后 D）
      ③ 另一侧
    最多 `max_steps` 步；超限 `exhausted=True`，由 Loot 记 `chest_no_prompt` 转下一目标。

    ⚠️ 本类**不发任何输入**：动作必须经 `tasks.states._Base.act()` 闸门。
    """

    def __init__(self, max_steps=3, retreat_sec=0.35, side_sec=0.2,
                 side_hint=None, log=None):
        self.max_steps = max(0, int(max_steps))
        self.retreat_sec = float(retreat_sec)
        self.side_sec = float(side_sec)
        self.log = log
        self.attempts = 0          # 已执行的移动步数
        self.success = False       # 重检已见到提示（由调用方置位）
        self.exhausted = False     # 步数用尽仍无提示
        self._side_queue = self._build_side_keys(side_hint)

    @staticmethod
    def _build_side_keys(side_hint):
        if side_hint == "left":
            return ["a", "d"]
        if side_hint == "right":
            return ["d", "a"]
        return ["a", "d"]

    @staticmethod
    def side_hint_from_badge(badge):
        """徽章中心相对屏宽推断贴箱侧；读不到返回 None（两侧各一次）。

        屏宽基准 1920，中心 960：徽章偏左 ⇒ 箱子在左（先 A），偏右 ⇒ 先 D。
        """
        if not isinstance(badge, dict):
            return None
        c = badge.get("center")
        if not c or len(c) < 2:
            return None
        try:
            x = float(c[0])
        except (TypeError, ValueError):
            return None
        return "left" if x < 960.0 else "right"

    def plan(self):
        """返回下一步移动计划 `{"kind", "key", "sec"}`；无步可做返回 None。"""
        if self.success or self.exhausted:
            return None
        if self.attempts >= self.max_steps:
            self.exhausted = True
            return None
        if self.attempts == 0:
            return {"kind": "retreat", "key": "s", "sec": self.retreat_sec}
        if not self._side_queue:
            return None
        return {"kind": "side", "key": self._side_queue.pop(0), "sec": self.side_sec}

    def advance(self):
        """一步已执行（移动 + 重抓帧重检）→ 计步。返回是否仍有步可走。"""
        self.attempts += 1
        if self.attempts >= self.max_steps:
            self.exhausted = True
            return False
        return True

    def mark_found(self):
        """重检见到提示（徽章/面板/门）→ 重试结束，交既有开箱/拾取链。"""
        self.success = True


class BadgeSampler(threading.Thread):
    """箱子的「F 徽章」**后台采样线程**（21.4ms/次 → 不许塞主循环）。

    主循环只做两件事，都不阻塞：
        sampler.push(frame)   # 换掉"最近一帧"
        sampler.latest()      # 读结论；超过 `stale` 秒没刷新 → 当"没有徽章"

    ⚠️ `daemon=True` 是必须的：主循环 Ctrl+C 退出时不能被这个线程挂住。
    ⚠️ 模板缺失（`templates/f_badge.png` 不在）→ `enabled` 保持 False，
       整个开箱功能静默停用，**不抛异常**（与 `InteractBadgeReader` 的约定一致）。
    """

    def __init__(self, poll=0.5, stale=1.5, log=None):
        super().__init__(daemon=True, name="badge-sampler")
        self.poll = float(poll)
        self.stale = float(stale)
        self.log = log
        self.enabled = False           # 模板加载成功后才置 True
        self._lock = threading.Lock()
        self._frame = None
        self._hit = no_badge()
        self._at = 0.0
        self._stop = threading.Event()

    # ---- 主循环侧 ----
    def push(self, frame):
        """交一帧给采样线程（**立即返回**，只换引用、不做任何匹配）。"""
        with self._lock:
            self._frame = frame

    def latest(self):
        """读最近一次结论；无结论 / 已过期 / 未启用 → `no_badge()`。"""
        if not self.enabled:
            return no_badge()
        with self._lock:
            hit, at = self._hit, self._at
        if at <= 0.0 or time.time() - at > self.stale:
            return no_badge()
        return dict(hit)

    def stop(self):
        self._stop.set()

    # ---- 线程侧 ----
    def run(self):
        try:
            reader = hud.InteractBadgeReader(log=self.log)
            reader._templates()        # 提前把"模板缺失"暴露出来（FileNotFoundError）
        except Exception as e:                                  # noqa: BLE001
            if self.log:
                self.log(f"[badge] F 徽章模板不可用 → 停用自动开箱（{type(e).__name__}: {e}）")
            return
        self.enabled = True
        if self.log:
            self.log(f"[badge] 徽章后台采样已启动（{self.poll:.1f}s/次，单次 ~21ms）")
        last = 0.0
        while not self._stop.is_set():
            with self._lock:
                frame, self._frame = self._frame, None
            now = time.time()
            if frame is not None and now - last >= self.poll:
                last = now
                try:
                    hit = reader.read(frame)
                except Exception as e:                          # noqa: BLE001
                    hit = no_badge()
                    if self.log:
                        self.log(f"[badge] 匹配异常: {type(e).__name__}: {e}")
                with self._lock:
                    self._hit = hit
                    self._at = time.time()
            time.sleep(0.02)
