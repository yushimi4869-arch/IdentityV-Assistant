# -*- coding: utf-8 -*-
"""「可拾取」面板 → 按 F 拾取的**离线回归**（2026-10-01 加）。

为什么有它（这是「室内产出为 0」的**第二条**根因）：
  第 10 局 `logs/_f10_frames/frame_00034~00047` 实锤：角色**正前方就是一件可拾取物**
  （「可拾取」面板｜旧衣架 x1｜价值 **1200**），面板**连续开了 9 帧（≈45 秒）**，
  而同一秒的日志是：
      [10:06:37] [FSM] -> Loot
      [10:06:38] [Loot] 「可拾取」面板开着 → 不碰箱子（面板右侧那格 F 徽章会被误检成箱子）
      [10:06:39] [Explore] 背包价值 0（峰值 0）
  ⇒ 脚本**识别出了"我面前有东西"**，却把它当"护栏"绕开，**没有任何人按 F**。

  而且是一处**死锁**（两处缺陷叠加，缺一不可）：
    ① `should_engage` 里"面板开着 → return False" ⇒ `Explore` 永远不转 `Loot`；
    ② `poll_pickup()`（写 `_pickup_open` 的唯一入口）**只在 `Loot.update` 里调** —
       可 `should_engage` 恰恰要读这个结论才决定去不去 `Loot` ⇒ 鸡生蛋，
       `_pickup_open` **恒为 False**。
  ⇒ 修法：`should_engage` 改成"面板开着 ⇒ **该进 Loot**"，
    且 `Explore` **自己**每帧 `poll_pickup`；`decide` 里新增"按 F 拾取"分支。

夹具：`logs/_f10_frames/frame_00034~00049.png`（真机原帧，直接读 `logs/`，
与 `test_entry_node.py` 同一约定；**缺文件直接失败，不 SkipTest**）。

运行：工作区 Python tools/test_pickup.py
"""
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core import capture                # noqa: E402
from core import hud                    # noqa: E402  （b30：PickupReader 折叠态直测）
from core import interact as I          # noqa: E402

# ★ 真机原帧：面板确实开着的 9 帧（由 `tools/diag_pickup_scan.py` 全量扫出）
FRAMES_DIR = "logs/_f10_frames"
PANEL_FRAMES = (34, 37, 40, 41, 42, 44, 45, 46, 47)
# 面板明确不在的帧（用来验"不该乱按"）
NOPANEL_FRAMES = (0, 5, 10, 20, 55, 60)


def _img(n):
    p = ROOT / FRAMES_DIR / ("frame_%05d.png" % n)
    if not p.exists():
        raise AssertionError(
            "实拍样本缺失：%s —— 这批断言靠真机的「可拾取」面板帧钉住"
            "（第 10 局 frame_00034~00047），请从原始素材恢复后重跑" % p)
    return capture.imread_true(str(p))


def _mk(**kw):
    c = dict(pickup_poll=0.0, pickup_enabled=True)
    c.update(kw)
    return I.InteractPolicy(**c)


class ShouldEngageTests(unittest.TestCase):
    """★ 该死锁判据本身：面板开着时**必须**愿意进交互状态。"""

    def test_panel_open_engages(self):
        """★★ 面板开着 ⇒ `should_engage` 必须 True。

        这是死锁①的直接断言。旧实现返回 False ⇒ `Explore` 永远不转 `Loot`
        ⇒ 那 45 秒里一次 F 都没按。
        """
        pol = _mk()
        pol._pickup_open = True
        self.assertTrue(pol.should_engage(None, None, now=time.time()),
                        "面板开着 = 我站在可拾取物前 ⇒ 必须愿意进交互状态")

    def test_panel_closed_no_badge_does_not_engage(self):
        """面板关着、也没徽章 ⇒ 不该进交互状态（别空转）。"""
        pol = _mk()
        pol._pickup_open = False
        self.assertFalse(pol.should_engage(None, None, now=time.time()))

    def test_disabled_falls_back_to_guardrail(self):
        """★ D006 回退：`pickup_enabled=False` ⇒ 回到旧的"只当护栏"语义。"""
        pol = _mk(pickup_enabled=False)
        pol._pickup_open = True
        self.assertFalse(pol.should_engage(None, None, now=time.time()),
                         "回退模式下必须保持旧的「面板开着 → 不进交互状态」")

    def test_door_takes_priority_over_panel(self):
        """门提示在时，拾取面板**不该**抢走优先权（门是必须处理的硬障碍）。"""
        pol = _mk()
        pol._pickup_open = True
        pol._door_armed = True
        door = {"present": True, "active": False, "kind": "indoor_shut"}
        self.assertTrue(pol.should_engage(door, None, now=time.time()))
        # 已开的门 → 不碰（按了会把门关上），此时也不该因面板而 True
        door2 = {"present": True, "active": False, "kind": "indoor_opened"}
        self.assertFalse(pol.should_engage(door2, None, now=time.time()))


class DecidePressTests(unittest.TestCase):
    """★ `decide` 真的产出"按 F 拾取"这个动作。"""

    def test_decide_presses_f_on_panel(self):
        pol = _mk()
        pol._pickup_open = True
        d = pol.decide(None, None, now=1000.0)
        self.assertTrue(d["act"], "面板开着必须按 F 拾取")
        self.assertEqual(d["target"], "pickup")
        self.assertIn("拾取", d["label"])

    def test_cooldown_between_presses(self):
        """连按之间要有冷却（`pickup_cd`），别一拍一按把 F 点爆。"""
        pol = _mk(pickup_cd=1.0)
        pol._pickup_open = True
        self.assertTrue(pol.decide(None, None, now=1000.0)["act"])
        self.assertFalse(pol.decide(None, None, now=1000.5)["act"], "0.5s < 冷却 1.0s")
        self.assertTrue(pol.decide(None, None, now=1001.1)["act"], "1.1s > 冷却 1.0s")

    def test_give_up_after_threshold(self):
        """连按到阈值仍无效 ⇒ 收手（**防死循环**，这条不能少）。"""
        pol = _mk(pickup_cd=0.0, pickup_give_up=3, give_up_sec=8.0)
        pol._pickup_open = True
        n = 0
        t = 1000.0
        for _ in range(10):
            d = pol.decide(None, None, now=t)
            if d["act"]:
                n += 1
            t += 0.1
        self.assertEqual(n, 3, "只该按 3 次（= 阈值），实际 %d" % n)
        self.assertFalse(pol.should_engage(None, None, now=t),
                         "收手后 should_engage 必须 False ⇒ Explore 继续走路")

    def test_give_up_is_bounded_not_permanent(self):
        """收手是**有时限**的（不是永久停用）—— 过了抑制期还能再试。"""
        pol = _mk(pickup_cd=0.0, pickup_give_up=2, give_up_sec=5.0)
        pol._pickup_open = True
        t = 1000.0
        for _ in range(4):
            pol.decide(None, None, now=t)
            t += 0.1
        self.assertFalse(pol.should_engage(None, None, now=t))
        self.assertTrue(pol.should_engage(None, None, now=t + 6.0),
                        "抑制期过后必须能再试（否则一个物品按不动就永久哑了）")

    def test_panel_open_does_not_press_chest(self):
        """★ 面板开着时**绝不当成箱子**（旧的护栏语义要保留）。

        真机在 (1582,373) 连按过 22 次 —— 那是面板右侧那格 F 徽章被误检成箱子。
        """
        pol = _mk(pickup_enabled=False)      # 关掉拾取，单独看护栏
        pol._pickup_open = True
        badge = {"found": True, "center": (1582, 373), "score": 0.9}
        d = pol.decide(None, badge, now=1000.0)
        self.assertFalse(d["act"], "面板开着时不许把它当箱子按")
        self.assertEqual(d["target"], "chest")


class PollWiringTests(unittest.TestCase):
    """★ 死锁②：`poll_pickup` 必须**在 Explore 里**也被调用。

    `_pickup_open` 只由 `poll_pickup()` 写；若只在 `Loot.update` 里调，
    而进 `Loot` 又要先读 `_pickup_open` ⇒ 鸡生蛋，恒为 False。
    这条**静态扫源码**，防它被改回去。
    """

    def test_explore_polls_pickup(self):
        """★★ 死锁②：`Explore` 必须**真的调用** `poll_pickup`（不是"文件里有这个词"）。

        ⚠️ 为什么不能用 `assertIn("poll_pickup(", 源码)`：那是**字符串存在性**检查 ——
           把调用换成 `pass` 之后，`def poll_pickup(...)` 的定义、`Loot` 里那份调用
           都还在文件里 ⇒ 断言照样绿（本班变异 M2 第一版就是这么逃掉的）。
        做法：解析 AST，在 `Explore` 类里找出对 `poll_pickup` 的**调用节点**。
        """
        import ast
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls = None
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "Explore":
                cls = node
                break
        self.assertIsNotNone(cls, "找不到 Explore 类")
        calls = []
        for node in ast.walk(cls):
            if isinstance(node, ast.Call):
                f = node.func
                name = getattr(f, "attr", None) or getattr(f, "id", None)
                if name == "poll_pickup":
                    calls.append(node.lineno)
        self.assertTrue(calls,
                        "Explore 里必须**真的调用** poll_pickup —— 否则 `_pickup_open` "
                        "恒为 False，`should_engage` 永远看不到面板（死锁②）")

    def test_explore_poll_happens_before_should_engage(self):
        """★ 顺序也重要：**先轮询、再判定**。

        反了的话，`should_engage` 用的是上一拍的结论（可能已经过期/还没建立），
        极端情况下第一拍永远进不去。
        """
        import ast
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        cls = next(n for n in tree.body
                   if isinstance(n, ast.ClassDef) and n.name == "Explore")
        poll_ln = engage_ln = None
        for node in ast.walk(cls):
            if isinstance(node, ast.Call):
                f = node.func
                name = getattr(f, "attr", None) or getattr(f, "id", None)
                if name == "poll_pickup" and poll_ln is None:
                    poll_ln = node.lineno
                if name == "should_engage" and engage_ln is None:
                    engage_ln = node.lineno
        self.assertIsNotNone(poll_ln, "Explore 里没有 poll_pickup 调用")
        self.assertIsNotNone(engage_ln, "Explore 里没有 should_engage 调用")
        self.assertLess(poll_ln, engage_ln,
                        "必须先 `poll_pickup`（写结论）再 `should_engage`（读结论）")

    def test_policy_passes_pickup_enabled(self):
        """配置必须真的传进策略对象（否则开关是摆设）。"""
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        self.assertIn("pickup_enabled=", src)
        m = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("pickup_enabled=config.INTERACT", m,
                      "main.py 这条真机入口也必须传，否则跑起来仍是旧行为")

    def test_config_knobs(self):
        import config
        self.assertTrue(config.INTERACT.get("pickup_enabled"),
                        "默认必须是 True —— 否则新机制默认不生效（等于没修）")
        self.assertIn("pickup_cd", config.INTERACT)
        self.assertIn("pickup_give_up", config.INTERACT)


class RealFrameTests(unittest.TestCase):
    """★★★ **真机原帧端到端**：9 帧真面板必须全部触发出"按 F"。"""

    def test_real_panel_frames_all_trigger(self):
        """★ 那 9 帧真面板，每一帧都必须被认出来并按 F。

        ⚠️ 每帧用**独立的时间戳**（而不是全部 `now=1000.0`）：
           否则第 7 帧起会正确地撞上 `pickup_give_up=6` 而收手 ——
           那是**代码对、测试错**（本班第一版就这么写错过）。
           这里要验的是"每一帧都**认得出**面板并愿意按"，收手行为另有专测。
        """
        pol = _mk(pickup_cd=0.0, pickup_give_up=0)   # 关掉收手，单独验"认得出来"
        fired = []
        t = 1000.0
        for n in PANEL_FRAMES:
            img = _img(n)
            pol.poll_pickup(img, now=t)
            if pol.should_engage(None, None, now=t):
                d = pol.decide(None, None, now=t)
                if d["act"]:
                    fired.append(n)
            t += 10.0
        self.assertEqual(fired, list(PANEL_FRAMES),
                         "这 9 帧真面板必须全部触发按 F；实际只有 %s" % fired)

    def test_real_nonpanel_frames_do_not_fire(self):
        """★ 面板不在的帧**不许**乱按（D008：不盲点）。"""
        pol = _mk(pickup_cd=0.0)
        bad = []
        for n in NOPANEL_FRAMES:
            img = _img(n)
            pol.poll_pickup(img, now=1000.0)
            if pol.should_engage(None, None, now=1000.0):
                bad.append(n)
        self.assertEqual(bad, [], "这些帧没有面板，不该进交互状态；实际 %s" % bad)

    def test_detection_survives_ocr_jitter(self):
        """★ 连按计数必须能**跨过 OCR 抖动**累积到阈值（否则收手机制失效）。

        实测那 9 帧里 00036/00038/00043 漏读 —— 若一漏读就清零，
        `pickup_give_up` 永远达不到，按不动的物品会造成反复重进 Loot。
        """
        pol = _mk(pickup_cd=0.0, pickup_give_up=6)
        # 全序列走一遍（含漏读帧），统计总按次数
        acts = 0
        t = 1000.0
        for n in range(34, 50):
            pol.poll_pickup(_img(n), now=t)
            d = pol.decide(None, None, now=t)
            if d["act"]:
                acts += 1
            t += 1.0
        self.assertLessEqual(acts, 6,
                             "连按次数必须被 `pickup_give_up` 卡住（实际 %d）" % acts)
        self.assertGreaterEqual(acts, 5,
                                "但也不能因为 OCR 抖动就几乎不按（实际 %d）" % acts)


class NoRegressionTests(unittest.TestCase):
    """★ 旧语义不许被改坏（门/箱子的触发方式是这个项目最容易改错的地方）。"""

    def test_door_is_still_edge_triggered(self):
        pol = _mk()
        door = {"present": True, "active": False, "kind": "indoor_shut"}
        self.assertTrue(pol.decide(door, None, now=1000.0)["act"], "第一次按")
        self.assertFalse(pol.decide(door, None, now=1001.0)["act"],
                         "提示没消失就不再按（边沿触发）")

    def test_chest_is_still_level_triggered(self):
        pol = _mk()
        badge = {"found": True, "center": (100, 100), "score": 0.9}
        self.assertTrue(pol.decide(None, badge, now=1000.0)["act"])
        self.assertTrue(pol.decide(None, badge, now=1000.7)["act"],
                        "徽章还在就继续按（电平触发），只受 chest_cd 节流")

    def test_pickup_disabled_keeps_old_chest_guard(self):
        """★ 回退模式下，面板开着 + 徽章在 ⇒ 仍是旧的"不碰箱子"（逐字回退）。"""
        pol = _mk(pickup_enabled=False)
        pol._pickup_open = True
        badge = {"found": True, "center": (1582, 373), "score": 0.9}
        d = pol.decide(None, badge, now=1000.0)
        self.assertFalse(d["act"])
        self.assertIn("可拾取", d["why"])


class GateDoorGuardTests(unittest.TestCase):
    """★ 2026-10-03（用户"进室内后就别出门了"）：大门门禁的**三分语义**。

    语义（**别搞错**，我第一版就错了）：
      · 进楼前（`indoor=False`）        ⇒ **开**（进楼要开大门）
      · 进楼后未撤离（`indoor=True`）   ⇒ **不开**（开了就跑出室外，前面的路白走）
      · 撤离（`evacuating=True`）       ⇒ **开**（出去撤离）
    ⚠️ 我第一版写成"非撤离不开大门"，把**进楼**也拦掉了 ——
       被 `test_entry_node.NodeTests.test_progress_complete_is_not_entered` 当场抓住。
    """

    def _gate(self):
        from core.interact import InteractPolicy
        return InteractPolicy(gate_only_when_evac=True)

    def test_gate_open_before_indoor(self):
        """★ 进楼前 ⇒ 开大门（对照组：进楼本身要开门）。"""
        pol = self._gate()
        pol.indoor, pol.evacuating = False, False
        d = pol.decide(dict(present=True, active=False, kind="gate"), None, now=1000.0)
        self.assertTrue(d["act"], "进楼前必须能开大门：%s" % (d,))

    def test_gate_blocked_after_indoor(self):
        """★★ 进楼后未撤离 ⇒ **不开**（用户的核心诉求：别出门）。"""
        pol = self._gate()
        pol.indoor, pol.evacuating = True, False
        d = pol.decide(dict(present=True, active=False, kind="gate"), None, now=1000.0)
        self.assertFalse(d["act"], "进楼后未撤离开大门会跑出室外：%s" % (d,))
        self.assertIn("不开", d["why"])

    def test_gate_allowed_when_evacuating(self):
        """★ 撤离 ⇒ 恢复开门（出去撤离）。"""
        pol = self._gate()
        pol.indoor, pol.evacuating = True, True
        d = pol.decide(dict(present=True, active=False, kind="gate"), None, now=1000.0)
        self.assertTrue(d["act"], "撤离时必须恢复开大门：%s" % (d,))

    def test_gate_guard_off_is_legacy(self):
        """★ D006 回退：`gate_only_when_evac=False` ⇒ 旧行为（随时可开）。"""
        from core.interact import InteractPolicy
        pol = InteractPolicy(gate_only_when_evac=False)
        pol.indoor, pol.evacuating = True, False
        d = pol.decide(dict(present=True, active=False, kind="gate"), None, now=1000.0)
        self.assertTrue(d["act"], "回退开关必须恢复旧行为：%s" % (d,))

    def test_indoor_door_is_not_blocked(self):
        """★ 室内门**不受门禁**（用户：室内部分空间的门要手动交互开）。"""
        pol = self._gate()
        pol.indoor, pol.evacuating = True, False
        d = pol.decide(dict(present=True, active=False, kind="indoor_shut",
                            kind_score=1.0), None, now=1000.0)
        self.assertTrue(d["act"], "室内门不该被门禁拦住：%s" % (d,))

    def test_should_engage_matches_gate_guard_for_loot_entry(self):
        """★ Wave 2C：进楼未撤离面对大门时 should_engage 必须 False，防 Explore↔Loot 空转 320 拍。"""
        from core.interact import InteractPolicy
        gate_door = dict(present=True, active=False, kind="gate", kind_score=0.98)
        pol = self._gate()
        pol.indoor, pol.evacuating = False, False
        self.assertTrue(pol.should_engage(gate_door, None, now=1000.0))
        pol.indoor, pol.evacuating = True, False
        self.assertFalse(pol.should_engage(gate_door, None, now=1001.0))
        pol.indoor, pol.evacuating = True, True
        self.assertTrue(pol.should_engage(gate_door, None, now=1002.0))
        pol_off = InteractPolicy(gate_only_when_evac=False)
        pol_off.indoor, pol_off.evacuating = True, False
        self.assertTrue(pol_off.should_engage(gate_door, None, now=1003.0))


class ChestDedupTests(unittest.TestCase):
    """★★★★★ 2026-10-05 凌晨：**开箱空间去重**（产出链真因）★★★★★

    真机实锤（HANDOFF ⑤b）：`_p10` **Loot 29 次**却与 `_p9`（4 次）同为背包 **1200**
    ⇒ **重复按 F 是空转**；对照 `run_gpu_test`（Loot 13 次 → **18000**，开箱位置
    各不相同）⇒ **开箱位置去重**是产出主线的关键。
    """

    def _ctx(self):
        import types
        return types.SimpleNamespace()

    def test_records_and_detects_same_position(self):
        """★★ 核心：同一位置按两次 ⇒ 第二次被识别为「已按过」。

        ⚠️ **显式设去重配置**（不依赖默认值）—— 否则调参会让钉子假红
           （曾因 `chest_dedup_sec` 30→5 导致 10s 间隔被判过期）。
        """
        import config
        import tasks.states as ts
        old = (config.INTERACT.get("chest_dedup_px"), config.INTERACT.get("chest_dedup_sec"))
        config.INTERACT["chest_dedup_px"] = 30.0
        config.INTERACT["chest_dedup_sec"] = 30.0
        try:
            ctx = self._ctx()
            ts._record_opened_chest(ctx, (100.0, 200.0), 1000.0)
            self.assertTrue(ts._near_opened_chest(ctx, (105.0, 203.0), 1010.0),
                            "同位置（±30px）应判已按过")
        finally:
            config.INTERACT["chest_dedup_px"], config.INTERACT["chest_dedup_sec"] = old

    def test_different_position_not_deduped(self):
        """★ 不同位置 ⇒ 不去重（不同箱子都要按）。"""
        import tasks.states as ts
        ctx = self._ctx()
        ts._record_opened_chest(ctx, (100.0, 200.0), 1000.0)
        self.assertFalse(ts._near_opened_chest(ctx, (500.0, 600.0), 1010.0),
                         "远位置不该判已按过")

    def test_expired_record_not_deduped(self):
        """★ 超过时间窗 ⇒ 重新按（同位置也可能刷新）。"""
        import tasks.states as ts
        ctx = self._ctx()
        ts._record_opened_chest(ctx, (100.0, 200.0), 1000.0)
        self.assertFalse(ts._near_opened_chest(ctx, (100.0, 200.0), 2000.0),
                         "超过 chest_dedup_sec 该重新按")

    def test_dedup_disabled_by_zero_px(self):
        """★ D006 回退：`chest_dedup_px<=0` ⇒ 关闭去重（旧行为）。"""
        import config
        import tasks.states as ts
        old = config.INTERACT.get("chest_dedup_px")
        config.INTERACT["chest_dedup_px"] = 0.0
        try:
            ctx = self._ctx()
            ts._record_opened_chest(ctx, (100.0, 200.0), 1000.0)
            self.assertFalse(ts._near_opened_chest(ctx, (100.0, 200.0), 1010.0),
                             "关闭去重后不该判已按过")
        finally:
            config.INTERACT["chest_dedup_px"] = old

    def test_record_none_center_is_safe(self):
        """★ `center=None`（徽章没位置）⇒ 记录安全、不崩。"""
        import tasks.states as ts
        ctx = self._ctx()
        ts._record_opened_chest(ctx, None, 1000.0)     # 不该崩
        self.assertFalse(ts._near_opened_chest(ctx, None, 1010.0),
                         "center=None 不该判已按过")


class BagFullTests(unittest.TestCase):
    """★ 特殊区域解锁流程 02：识别**背包已满** ⇒ 才走丢弃分支（03）。

    用户 2026-10-05：「只丢辞章那六个格子里的最低价值物品，道具栏不用动」。
    ⚠️ **不盲点**（D008）：必须**识别到**背包满才动手丢弃。
    """

    def test_bag_full_config_has_keys(self):
        """★ 词表必须含两个提示文本（`scan_fulltext_probe` 实测见过）。"""
        import core.hud as hud
        self.assertIn("背包已满", hud.BAG_FULL_PANEL["keys"])
        self.assertIn("背包内道具数量已达上限", hud.BAG_FULL_PANEL["keys"])

    def test_bag_full_reader_inherits_ocr(self):
        """★ 复用 `PickupReader` 的 OCR 骨架（只换 ROI + 词表）。"""
        import core.hud as hud
        self.assertTrue(issubclass(hud.BagFullReader, hud.PickupReader),
                        "BagFullReader 应继承 PickupReader（复用 OCR）")

    def test_bag_full_reader_uses_its_roi(self):
        """★ ROI 必须用 `BAG_FULL_PANEL`（不是拾取面板的）。"""
        import core.hud as hud
        r = hud.BagFullReader()
        self.assertEqual(r.cfg.get("roi"), hud.BAG_FULL_PANEL["roi"],
                         "背包满检测要用自己的 ROI")


class PostChestPickupGraceTests(unittest.TestCase):
    """★ 2026-11-29 真机缺陷（201403.log 20:18:05-06）：开箱后留等「可拾取」面板再退出。"""

    def _loot_ctx(self, pol):
        import types
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(),
            inp=inp,
            motion=None,
            strict=False,
            quota=None,
            interact_policy=pol,
            badge_sampler=None,
            evacuating=False,
            entry_node_done=True,
            _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps,
            logs=logs,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    def test_poll_pickup_accepts_custom_interval(self):
        pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True)
        reads = []

        class _MockPickup:
            def read(self, _frame):
                reads.append(True)
                return {"found": False, "keys": [], "texts": []}

        pol._pickup = _MockPickup()
        pol.poll_pickup(object(), now=1000.0)
        self.assertEqual(len(reads), 1)
        pol.poll_pickup(object(), now=1000.5)
        self.assertEqual(len(reads), 1, "interval=None 时保持默认 2.0s 节流")
        pol.poll_pickup(object(), now=1000.5, interval=0.4)
        self.assertEqual(len(reads), 2, "显式传 interval=0.4 应放行快轮询")

    def test_loot_waits_for_pickup_panel_after_chest_badge_disappears_and_collects_items(self):
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        panel_open = [False]
        reads = []

        class _MockPickup:
            def read(self, _frame):
                reads.append(now[0])
                return {"found": panel_open[0], "keys": ["可拾取"] if panel_open[0] else [], "texts": []}

        pol = I.InteractPolicy(pickup_poll=2.0, pickup_cd=1.0, pickup_enabled=True, chest_cd=0.0)
        pol._pickup = _MockPickup()
        ctx = self._loot_ctx(pol)
        chest_badge = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
        no_badge = {"found": False, "score": -1.0, "center": None, "scale": None}
        old = (
            config.INTERACT.get("chest_post_pickup_wait_sec"),
            config.INTERACT.get("chest_post_pickup_poll_sec"),
            config.INTERACT.get("chest_keep_pressing_on_badge_gap"),
        )
        config.INTERACT["chest_post_pickup_wait_sec"] = 3.0
        config.INTERACT["chest_post_pickup_poll_sec"] = 0.4
        # ★ 2026-12-02 220447：本旧用例钉的是"徽章消失后**静默**留等"，
        #   显式关掉新开关（D006 回退口径）→ 留等期间不得再按 F。
        config.INTERACT["chest_keep_pressing_on_badge_gap"] = False
        try:
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)

                # t=1000.0: 按 F 开箱（徽章在）
                ctx._badge = chest_badge
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])

                # t=1000.5: 徽章消失但面板尚未弹出 -> 必须留在 Loot 等待
                now[0] = 1000.5
                ctx._badge = no_badge
                self.assertIsNone(lo.update(ctx), "徽章消失后必须留停等面板，不得立即退出")

                # t=1001.2: 「可拾取」面板弹出 -> 快轮询检出并按 F 拾取第 1 件
                now[0] = 1001.2
                panel_open[0] = True
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(len(ctx.taps), 2, "见到面板应按 F 拾取第 1 件")

                # t=1002.3: 冷却过后按 F 拾取第 2 件
                now[0] = 1002.3
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(len(ctx.taps), 3, "冷却后应按 F 拾取第 2 件")

                # t=1002.8: 面板关闭第 1 次快轮询（miss=1）-> 先容忍一次抖动留等
                now[0] = 1002.8
                panel_open[0] = False
                self.assertIsNone(lo.update(ctx))

                # t=1003.3: 面板关闭第 2 次快轮询（miss=2）-> 确认拾完交还 Explore
                now[0] = 1003.3
                self.assertEqual(lo.update(ctx), "Explore")
        finally:
            (config.INTERACT["chest_post_pickup_wait_sec"],
             config.INTERACT["chest_post_pickup_poll_sec"],
             config.INTERACT["chest_keep_pressing_on_badge_gap"]) = old

    def test_loot_exits_after_post_chest_grace_timeout_when_empty(self):
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]

        class _MockPickup:
            def read(self, _frame):
                return {"found": False, "keys": [], "texts": []}

        pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.0)
        pol._pickup = _MockPickup()
        ctx = self._loot_ctx(pol)
        old = (
            config.INTERACT.get("chest_post_pickup_wait_sec"),
            config.INTERACT.get("chest_post_pickup_poll_sec"),
            config.INTERACT.get("chest_min_open_total_sec"),
        )
        config.INTERACT["chest_post_pickup_wait_sec"] = 2.5
        config.INTERACT["chest_post_pickup_poll_sec"] = 0.4
        # ★ 2026-12-07 b30：本用例钉的是 legacy 2.5s 留等窗口 → 隔离开箱总保底
        #   （生产默认 chest_min_open_total_sec=10.0 会把窗口拉长）。
        config.INTERACT["chest_min_open_total_sec"] = 0.0
        try:
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
                self.assertIsNone(lo.update(ctx))
                ctx._badge = {"found": False, "score": -1.0, "center": None, "scale": None}
                now[0] = 1000.5
                self.assertIsNone(lo.update(ctx))
                now[0] = 1002.9
                self.assertIsNone(lo.update(ctx), "未满 2.5s 应继续等待")
                now[0] = 1003.0
                self.assertEqual(lo.update(ctx), "Explore", "超时满 2.5s 应退出 Explore")
        finally:
            (config.INTERACT["chest_post_pickup_wait_sec"],
             config.INTERACT["chest_post_pickup_poll_sec"],
             config.INTERACT["chest_min_open_total_sec"]) = old

    def test_loot_d006_zero_grace_exits_immediately_and_door_unaffected(self):
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]

        class _MockPickup:
            def read(self, _frame):
                return {"found": False, "keys": [], "texts": []}

        old = (
            config.INTERACT.get("chest_post_pickup_wait_sec"),
            config.INTERACT.get("chest_post_pickup_poll_sec"),
        )
        config.INTERACT["chest_post_pickup_wait_sec"] = 0.0
        config.INTERACT["chest_post_pickup_poll_sec"] = 0.4
        try:
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.0)
                pol._pickup = _MockPickup()
                ctx = self._loot_ctx(pol)
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
                self.assertIsNone(lo.update(ctx))
                ctx._badge = {"found": False, "score": -1.0, "center": None, "scale": None}
                now[0] = 1000.5
                self.assertEqual(lo.update(ctx), "Explore", "D006=0.0 应恢复徽章消失即退出")

                # 门（_acts == 0）：即使宽限打开也应按后即刻交还 Explore
                config.INTERACT["chest_post_pickup_wait_sec"] = 3.0
                pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True)
                pol2._pickup = _MockPickup()
                ctx2 = self._loot_ctx(pol2)
                ctx2._door = {"present": True, "active": False, "kind": "indoor_shut"}
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                self.assertEqual(lo2.update(ctx2), "Explore", "开门后不应受开箱宽限影响")
        finally:
            config.INTERACT["chest_post_pickup_wait_sec"], config.INTERACT["chest_post_pickup_poll_sec"] = old


class MapOpenPickupGateTests(unittest.TestCase):
    """★ 2026-11-30 绿3.5：全览开着但「可拾取」面板已开时，允许进 Loot（D006）。"""

    def test_config_and_states_have_d006_gate(self):
        import config
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        self.assertTrue(bool(config.GLOBAL_ROUTE.get(
            "pickup_while_map_open_enabled", False)))
        self.assertIn("pickup_while_map_open_enabled", src)
        self.assertIn("if gr_map_open:", src)
        self.assertIn('bool(getattr(pol, "_pickup_open", False))', src)
        self.assertIn('not bool((p.door or {}).get("present"))', src)
        self.assertIn('return "Loot"', src)

    def test_map_closed_keeps_legacy_should_engage_gate(self):
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        # ★ b32 P0-1：map 关闭时仍走 should_engage，只是徽章参数经准备房间闸过滤
        #   （`_badge_arg` 默认 = ctx.badge()，关闸时逐字节等价旧行为）。
        self.assertIn("elif pol.should_engage(p.door, _badge_arg, now):", src)
        self.assertIn("_badge_arg = None if _skip_pre_entry_chest else ctx.badge()", src)
        self.assertIn("pickup_while_map_open_enabled=False",
                      (ROOT / "config.py").read_text(encoding="utf-8").replace(" ", ""),
                      "config.py D006 注释须保留关闭旧闸说明")


class ChestChain210342Tests(unittest.TestCase):
    """210342 问题② 开箱链 D006：新交互徽章位移重置连按计数、上限提到 chest_chain_max_acts、
    徽章消失留等窗口取 max(post_wait, chest_chain_wait_sec)。False 回退旧 6 次收手。"""

    def _loot_ctx(self, pol):
        import types
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol):
        class _MockPickup:
            def read(self, _frame):
                return {"found": False, "keys": [], "texts": []}
        pol._pickup = _MockPickup()

    def test_config_chest_chain_keys(self):
        import config
        it = config.INTERACT
        self.assertIs(it["chest_chain_enabled"], True)
        self.assertEqual(it["chest_chain_max_acts"], 12)
        self.assertEqual(it["chest_chain_new_badge_px"], 120.0)
        self.assertIs(it["chest_progress_no_giveup_enabled"], True)
        self.assertIs(it["chest_cancel_esc_on_exit_enabled"], True)

    def test_chain_new_badge_displacement_resets_acts(self):
        from unittest import mock
        import tasks.states as ts
        pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
        self._stub_pickup(pol)
        ctx = self._loot_ctx(pol)
        lo = ts.Loot()
        lo.enter(ctx)
        now = [1000.0]
        with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
            # 首个箱徽章 → 锚点 (848,663)，连按到接近旧阈值
            ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
            for _ in range(5):
                lo.update(ctx)
                now[0] += 0.7
            self.assertEqual(lo._acts, 5)
            # 新交互徽章位移到 (1471,804)（>120px）→ 重置计数
            ctx._badge = {"found": True, "center": (1471.0, 804.0), "score": 0.83}
            lo.update(ctx)
            self.assertEqual(lo._acts, 1, "位移新交互徽章应重置连按计数，不沿用旧 5 次")
            self.assertTrue(any("开箱链" in s for s in ctx.logs))

    def test_chain_off_keeps_legacy_give_up(self):
        from unittest import mock
        import config
        import tasks.states as ts
        pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
        self._stub_pickup(pol)
        ctx = self._loot_ctx(pol)
        lo = ts.Loot()
        lo.enter(ctx)
        now = [1000.0]
        old = dict(config.INTERACT)
        config.INTERACT["chest_chain_enabled"] = False
        config.INTERACT["chest_progress_no_giveup_enabled"] = False
        config.INTERACT["chest_cancel_esc_on_exit_enabled"] = False
        try:
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
                nxt = None
                for _ in range(8):
                    nxt = lo.update(ctx)
                    now[0] += 0.7
                    if nxt == "Explore":
                        break
                self.assertEqual(nxt, "Explore", "D006 关闭 → 旧 6 次收手")
                self.assertLessEqual(lo._acts, 6)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_progress_no_giveup_keeps_pressing_f_past_old_chain_cap(self):
        # 122816：开箱是键盘连续 F 推进度条，默认不得 12 次就 give_up。
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT["chest_chain_enabled"] = True
        config.INTERACT["chest_progress_no_giveup_enabled"] = True
        config.INTERACT["chest_cancel_esc_on_exit_enabled"] = False
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            lo = ts.Loot()
            lo.enter(ctx)
            now = [1000.0]
            ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                for _ in range(20):
                    self.assertIsNone(lo.update(ctx), "进度条未推满前不应按固定次数收手")
                    now[0] += 0.7
            self.assertGreater(lo._acts, 12)
            self.assertEqual(ctx.taps, ["f"] * 20)
            self.assertFalse(any("判定「这一下没用」" in s for s in ctx.logs))
            self.assertTrue(any("连续 F 推满" in s for s in ctx.logs))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_progress_no_giveup_d006_off_keeps_fixed_cap(self):
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT["chest_chain_enabled"] = True
        config.INTERACT["chest_progress_no_giveup_enabled"] = False
        config.INTERACT["chest_cancel_esc_on_exit_enabled"] = False
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            lo = ts.Loot()
            lo.enter(ctx)
            now = [1000.0]
            ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
            nxt = None
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                for _ in range(20):
                    nxt = lo.update(ctx)
                    now[0] += 0.7
                    if nxt == "Explore":
                        break
            self.assertEqual(nxt, "Explore", "D006 关闭 → 仍按 chest_chain_max_acts 收手")
            self.assertEqual(lo._acts, 12)
            self.assertEqual(ctx.taps, ["f"] * 12)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_abnormal_exit_sends_esc_once_after_chest_f(self):
        # 122816：异常交还 Explore 前必须经 _Base.act() 发 ESC 取消激活交互。
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT["chest_chain_enabled"] = False
        config.INTERACT["chest_progress_no_giveup_enabled"] = False
        config.INTERACT["chest_cancel_esc_on_exit_enabled"] = True
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            lo = ts.Loot()
            lo.enter(ctx)
            now = [1000.0]
            ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
            nxt = None
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                for _ in range(8):
                    nxt = lo.update(ctx)
                    now[0] += 0.7
                    if nxt == "Explore":
                        break
            self.assertEqual(nxt, "Explore")
            self.assertEqual(ctx.taps.count("f"), 6)
            self.assertEqual(ctx.taps[-1], "esc")
            self.assertEqual(ctx.taps.count("esc"), 1)
            self.assertTrue(any("按 ESC 取消激活交互" in s for s in ctx.logs))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_esc_d006_off_keeps_old_exit(self):
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT["chest_chain_enabled"] = False
        config.INTERACT["chest_progress_no_giveup_enabled"] = False
        config.INTERACT["chest_cancel_esc_on_exit_enabled"] = False
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            lo = ts.Loot()
            lo.enter(ctx)
            now = [1000.0]
            ctx._badge = {"found": True, "center": (848.0, 663.0), "score": 0.79}
            nxt = None
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                for _ in range(8):
                    nxt = lo.update(ctx)
                    now[0] += 0.7
                    if nxt == "Explore":
                        break
            self.assertEqual(nxt, "Explore")
            self.assertNotIn("esc", ctx.taps)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class ChestFast143153Tests(unittest.TestCase):
    # 143153 A：开箱链 F 连按提速（D006 可回退，不改徽章坐标/不引入点击）。

    def _fresh_policy(self):
        import types
        import tasks.states as ts
        ctx = types.SimpleNamespace()  # 不带 interact_policy → 强制走构造分支
        return ts._policy(ctx)

    def test_config_fast_keys(self):
        import config
        self.assertTrue(config.INTERACT.get("chest_progress_fast_enabled", False))
        self.assertAlmostEqual(
            float(config.INTERACT.get("chest_progress_cd_sec", 0.0)), 0.18)
        self.assertAlmostEqual(
            float(config.INTERACT.get("pickup_fast_cd_sec", 0.0)), 0.30)

    def test_fast_policy_uses_short_cd(self):
        pol = self._fresh_policy()
        self.assertAlmostEqual(pol.chest_cd, 0.18)
        self.assertAlmostEqual(pol.pickup_cd, 0.30)

    def test_fast_d006_off_restores_legacy_cd(self):
        import config
        old = dict(config.INTERACT)
        config.INTERACT["chest_progress_fast_enabled"] = False
        try:
            pol = self._fresh_policy()
            self.assertAlmostEqual(pol.chest_cd, 0.6)
            self.assertAlmostEqual(pol.pickup_cd, 1.0)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class Fix220447LootTests(unittest.TestCase):
    """★ 220447 四项修复之①：F 连点提速**接线** + 开箱徽章抖动继续连按（D006 可回退）。

    根因：`main.py` 构造 `InteractPolicy` 时硬编码 `config.INTERACT["chest_cd"]`，
    而 `tasks.states._policy` 已按开箱链压到 0.18/0.30 ⇒ 真机 F 仍 0.6s 一次。
    修法：两处共用 `core.interact.resolve_interact_cds`（单一真源）。
    另：徽章消失后的 post_wait 留等窗口内按 chest_cd 继续点按 F（不重置起点、有界退出）。
    """

    def _loot_ctx(self, pol):
        import types
        taps = []
        logs = []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None,
        )
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, panel=False, reads=None, clock=None):
        class _MockPickup:
            def read(self, _frame):
                if reads is not None:
                    reads.append(clock[0] if clock else 0.0)
                return {"found": bool(panel), "keys": ["可拾取"] if panel else [],
                        "texts": []}
        pol._pickup = _MockPickup()

    def test_resolve_interact_cds_default_fast_and_d006_rollback(self):
        """默认 (0.18, 0.30)；关提速或关开箱链 ⇒ 旧 (0.6, 1.0)。"""
        import config
        from core.interact import resolve_interact_cds
        old = dict(config.INTERACT)
        try:
            self.assertEqual(resolve_interact_cds(config.INTERACT), (0.18, 0.30))
            config.INTERACT["chest_progress_fast_enabled"] = False
            self.assertEqual(resolve_interact_cds(config.INTERACT), (0.6, 1.0),
                             "D006：关提速必须逐字节回退旧冷却")
            config.INTERACT["chest_progress_fast_enabled"] = True
            config.INTERACT["chest_chain_enabled"] = False
            self.assertEqual(resolve_interact_cds(config.INTERACT), (0.6, 1.0),
                             "D006：关开箱链也必须回退旧冷却")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_main_wiring_uses_single_source(self):
        """接线钉子：`main.py` 必须调用 `resolve_interact_cds(`，不得再硬编码旧 chest_cd。"""
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("resolve_interact_cds(", src)
        self.assertIn("chest_cd=_chest_cd", src)
        self.assertIn("pickup_cd=_pickup_cd", src)
        self.assertNotIn('chest_cd=config.INTERACT["chest_cd"]', src)

    def test_badge_gap_keeps_pressing_then_pickup_and_bounded_exit(self):
        """徽章抖动窗口续按 F：面板弹出立即转拾取；无面板仍 post_wait 准时退出。"""
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_chain_enabled": True,
            "chest_progress_fast_enabled": True,
            "chest_progress_no_giveup_enabled": True,
            "chest_keep_pressing_on_badge_gap": True,
            "chest_post_pickup_wait_sec": 3.0,
            "chest_post_pickup_poll_sec": 0.4,
            # ★ b30：legacy 3.0s 留等窗口 → 隔离开箱总保底（生产默认 10.0s）。
            "chest_min_open_total_sec": 0.0,
            "chest_cancel_esc_on_exit_enabled": False,
        })
        chest = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
        gone = {"found": False, "score": -1.0, "center": None, "scale": None}
        try:
            # ---- 场景 A：徽章消失 0.5s 后继续按 F；面板 1001.2 弹出 → 转拾取 ----
            now = [1000.0]
            panel = [False]
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_cd=0.3,
                                   pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol, panel=False)
            pol._pickup.read = lambda _f: {"found": panel[0],
                                           "keys": ["可拾取"] if panel[0] else [],
                                           "texts": []}
            ctx = self._loot_ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = chest
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"], "首拍按一次开箱 F")

                now[0] = 1000.5
                ctx._badge = gone
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(len(ctx.taps), 2,
                                 "徽章消失进留等窗口后应继续按 F（0.5s >= 0.18s）")
                self.assertEqual(lo._chest_gone_at, 1000.5)

                now[0] = 1000.6
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(len(ctx.taps), 2, "chest_cd=0.18 节流内不得连按")

                now[0] = 1000.7
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(len(ctx.taps), 3, "冷却过后继续按 F")

                panel[0] = True
                now[0] = 1001.2
                self.assertIsNone(lo.update(ctx))
                self.assertTrue(lo._pickup_seen_after_chest,
                                "面板弹出必须立即转拾取（不得继续盲按箱子）")
                self.assertEqual(ctx.taps[-1], "f")

            # ---- 场景 B：始终无面板 → 严格 post_wait 3.0s 退出，起点不被续按重置 ----
            now2 = [1000.0]
            pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol2, panel=False)
            ctx2 = self._loot_ctx(pol2)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                ctx2._badge = chest
                self.assertIsNone(lo2.update(ctx2))
                ctx2._badge = gone
                now2[0] = 1000.5
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1001.5
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1002.5
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1003.4
                self.assertIsNone(lo2.update(ctx2), "未满 3.0s 应继续留等")
                now2[0] = 1003.5
                self.assertEqual(lo2.update(ctx2), "Explore",
                                 "一直无面板必须按 post_wait 3.0s 准时退出")
                self.assertEqual(lo2._chest_gone_at, 1000.5,
                                 "续按绝不许重置 _chest_gone_at（否则永不退出）")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_badge_gap_d006_off_silently_waits(self):
        """D006：`chest_keep_pressing_on_badge_gap=False` ⇒ 徽章消失后静默留等、不再按 F。"""
        from unittest import mock
        import config
        import tasks.states as ts
        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_chain_enabled": True,
            "chest_progress_fast_enabled": True,
            "chest_keep_pressing_on_badge_gap": False,
            "chest_post_pickup_wait_sec": 3.0,
            "chest_post_pickup_poll_sec": 0.4,
            # ★ b30：legacy 3.0s 留等窗口 → 隔离开箱总保底（生产默认 10.0s）。
            "chest_min_open_total_sec": 0.0,
            "chest_cancel_esc_on_exit_enabled": False,
        })
        chest = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
        gone = {"found": False, "score": -1.0, "center": None, "scale": None}
        now = [1000.0]
        try:
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol, panel=False)
            ctx = self._loot_ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = chest
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])
                now[0] = 1000.5
                ctx._badge = gone
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"], "关闭新开关后徽章消失不得再按 F")
                now[0] = 1003.5
                self.assertEqual(lo.update(ctx), "Explore")
                self.assertEqual(ctx.taps, ["f"])
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class Fix154123LootCompleteAndNoFalseEscTests(unittest.TestCase):
    """★ 2026-12-03 154123 真机：上锁古董柜开箱慢 + 面板 [F] 徽章 + 背包增量 → 不再空等/误按 ESC。

    三个现场缺陷都在 `Loot` 的退出路径上（D006 全部可回退）：
      ① 上锁柜要 ~5.5s（约 23 下 F）才弹「可拾取」面板，旧 `post_wait=3.0s` 太短
         ⇒ 第 1 箱开完未捡就退回全局路线；现默认 6.5s + `loot_max_ticks=320`。
      ② 面板右侧 `[F] @(1582,373)` 会被 `InteractBadgeReader` 误检成箱子、0.3s 内被
         按掉收起，`poll_pickup` 来不及看到 ⇒ 用面板区徽章直接确认「已见拾取面板」
         （并同步重查一次 OCR，跳过 0.4s 节流）。
      ③ 退出前背包价值已较进 Loot 时上涨 ⇒ 物品其实已捡进包，直接确认已拾取、
         **免按 ESC**（ESC 会弹出游戏设置页）；真卡死（没涨、没面板）仍按一次 ESC
         （保留 122816 防交互锁死保护）。
    """

    _CHEST = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
    _PANEL_BADGE = {"found": True, "score": 0.66, "center": (1582, 373), "scale": 1.0}
    _GONE = {"found": False, "score": -1.0, "center": None, "scale": None}

    def _loot_ctx(self, pol, backpack_peak=None):
        import types
        taps, logs = [], []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None,
        )
        if backpack_peak is not None:
            ctx.backpack_peak = backpack_peak
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, panel=False):
        """可开关的「可拾取」面板 OCR 桩（返回 `state`，改 `state["panel"]` 即开/关）。"""
        state = {"panel": bool(panel)}

        class _MockPickup:
            def read(self, _frame):
                return {"found": state["panel"],
                        "keys": ["可拾取"] if state["panel"] else [], "texts": []}
        pol._pickup = _MockPickup()
        return state

    def test_config_defaults_and_65s_post_wait_catches_late_pickup(self):
        """默认 6.5s/320 拍；154123 第 1 箱 3.1s 未弹面板仍留等，1004.5 弹出 → 拾取后退出。"""
        from unittest import mock
        import config
        import tasks.states as ts

        it = config.INTERACT
        self.assertEqual(float(it["chest_post_pickup_wait_sec"]), 6.5,
                         "154123：默认留等窗口必须 6.5s（旧 3.0s 抓不到 ~5.5s 才弹面板的上锁柜）")
        self.assertEqual(int(it["loot_max_ticks"]), 320,
                         "154123：Loot 拍数上限须 320（@25Hz 约 13s，覆盖 5.5s 开箱 + 拾取）")
        self.assertIs(it["chest_panel_badge_confirm_enabled"], True)
        self.assertIs(it["chest_bag_delta_confirm_enabled"], True)

        now = [1000.0]
        pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                               chest_cd=0.18, pickup_cd=0.3)
        panel = self._stub_pickup(pol)
        ctx = self._loot_ctx(pol)
        with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
            lo = ts.Loot()
            lo.enter(ctx)
            ctx._badge = self._CHEST
            self.assertIsNone(lo.update(ctx))
            self.assertEqual(ctx.taps, ["f"], "首拍按一次开箱 F")

            now[0] = 1000.5
            ctx._badge = self._GONE
            self.assertIsNone(lo.update(ctx), "徽章消失后必须留在 Loot 留等面板")
            self.assertEqual(lo._chest_gone_at, 1000.5)

            now[0] = 1003.6   # 距徽章消失 3.1s：超过旧 3.0s、仍在 6.5s 内
            self.assertIsNone(lo.update(ctx),
                              "6.5s 内（1003.6）不得退回 Explore —— 旧 3.0s 正是第 1 箱漏捡的成因")
            self.assertFalse(lo._pickup_seen_after_chest)
            self.assertEqual(lo._chest_gone_at, 1000.5, "留等期间续按 F 不得重置起点")

            now[0] = 1004.5
            panel["panel"] = True
            self.assertIsNone(lo.update(ctx))
            self.assertTrue(lo._pickup_seen_after_chest, "面板弹出必须立即转拾取")
            self.assertEqual(ctx.taps[-1], "f", "面板弹出应按 F 拾取")

            now[0] = 1005.0
            self.assertIsNone(lo.update(ctx))
            self.assertEqual(ctx.taps[-1], "f", "冷却后继续按 F 捡下一件")

            now[0] = 1005.1
            panel["panel"] = False
            self.assertIsNone(lo.update(ctx))

            now[0] = 1005.6
            self.assertIsNone(lo.update(ctx))

            now[0] = 1006.1
            self.assertEqual(lo.update(ctx), "Explore", "捡完按短收尾退回 Explore")
            self.assertNotIn("esc", ctx.taps,
                             "已见过面板绝不许误按 ESC（ESC 会弹游戏设置页）")

    def test_panel_f_badge_confirm_and_d006(self):
        """面板区 (1582,373) 徽章 = 已拾取（同步 poll_pickup）；D006 关掉 → 旧行为空等后按 ESC。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        try:
            # ---- 场景 A：面板区徽章确认已见拾取面板 + 免按 ESC ----
            config.INTERACT.update({
                "chest_panel_badge_confirm_enabled": True,
                "chest_cancel_esc_on_exit_enabled": True,
                "chest_post_pickup_wait_sec": 6.5,
            })
            now = [1000.0]
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                   chest_cd=0.18, pickup_cd=0.3)
            self._stub_pickup(pol)
            polls = []
            _real_poll = pol.poll_pickup

            def _rec(frame, now=None, interval=None):
                polls.append(interval)
                return _real_poll(frame, now=now, interval=interval)
            pol.poll_pickup = _rec
            ctx = self._loot_ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                # 先按普通世界徽章：不得触发面板区快查
                ctx._badge = self._CHEST
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])
                self.assertNotIn(0.0, polls, "普通世界徽章不得触发面板区快查")

                # 面板区徽章 (1582,373)：即使 pol._pickup_open 仍 False 也算已见拾取面板
                now[0] = 1000.5
                ctx._badge = self._PANEL_BADGE
                self.assertIsNone(lo.update(ctx))
                self.assertFalse(pol._pickup_open, "夹具前提：OCR 门此时读不到面板")
                self.assertIn(0.0, polls,
                              "命中面板区 [F] 徽章必须同步 poll_pickup(interval=0.0)")
                self.assertTrue(lo._pickup_seen_after_chest,
                                "面板区徽章 = 已见拾取面板（防 6.5s 空等 + 误按 ESC）")
                self.assertEqual(ctx.taps[-1], "f")

                # 徽章消失 → 短收尾退回 Explore，且绝不按 ESC
                now[0] = 1001.0
                ctx._badge = self._GONE
                r = lo.update(ctx)
                if r is None:
                    now[0] = 1002.3
                    r = lo.update(ctx)
                self.assertEqual(r, "Explore", "徽章消失后按短收尾退回 Explore")
                self.assertNotIn("esc", ctx.taps, "已确认拾取后绝不按 ESC")

            # ---- 场景 B：D006 关掉面板区徽章确认/背包增量确认 → 旧行为空等 2.0s 并按 ESC ----
            config.INTERACT.update({
                "chest_panel_badge_confirm_enabled": False,
                "chest_bag_delta_confirm_enabled": False,
                "chest_post_pickup_wait_sec": 2.0,
                # ★ b30：legacy 2.0s 留等窗口 → 隔离开箱总保底（生产默认 10.0s）。
                "chest_min_open_total_sec": 0.0,
            })
            now2 = [1000.0]
            pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                    chest_cd=0.18, pickup_cd=0.3)
            self._stub_pickup(pol2)
            polls2 = []
            _real_poll2 = pol2.poll_pickup

            def _rec2(frame, now=None, interval=None):
                polls2.append(interval)
                return _real_poll2(frame, now=now, interval=interval)
            pol2.poll_pickup = _rec2
            ctx2 = self._loot_ctx(pol2)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                ctx2._badge = self._CHEST
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1000.5
                ctx2._badge = self._PANEL_BADGE
                self.assertIsNone(lo2.update(ctx2))
                self.assertFalse(lo2._pickup_seen_after_chest,
                                 "D006 关闭面板区确认 ⇒ (1582,373) 仍按普通箱子处理")
                self.assertNotIn(0.0, polls2, "D006 关闭后不得走面板区快查分支")

                now2[0] = 1001.0
                ctx2._badge = self._GONE
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1002.9
                self.assertIsNone(lo2.update(ctx2), "未满 2.0s 应继续留等")
                now2[0] = 1003.0
                self.assertEqual(lo2.update(ctx2), "Explore")
                self.assertEqual(ctx2.taps.count("esc"), 1,
                                 "D006 关闭后旧行为：退出前仍按一次 ESC")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_bag_delta_confirm_skips_false_esc_and_d006(self):
        """背包 5000→15000 ⇒ 确认已拾取、免按 ESC；D006 关掉后同样场景仍按 ESC。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        try:
            # ---- 场景 A：背包价值已涨 ⇒ 免按 ESC ----
            config.INTERACT.update({
                "chest_cancel_esc_on_exit_enabled": True,
                "chest_bag_delta_confirm_enabled": True,
                "chest_post_pickup_wait_sec": 2.0,
                # ★ b30：legacy 2.0s 留等窗口 → 隔离开箱总保底（生产默认 10.0s）。
                "chest_min_open_total_sec": 0.0,
            })
            now = [1000.0]
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                   chest_cd=0.18, pickup_cd=0.3)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = self._CHEST
                self.assertIsNone(lo.update(ctx))
                now[0] = 1000.5
                ctx._badge = self._GONE
                self.assertIsNone(lo.update(ctx))
                ctx.backpack_peak = 15000        # 物品其实已捡进包（价值已涨）
                now[0] = 1002.4
                self.assertIsNone(lo.update(ctx), "未满 2.0s 应继续留等")
                now[0] = 1002.5
                self.assertEqual(lo.update(ctx), "Explore")
                self.assertNotIn("esc", ctx.taps, "背包价值已涨 ⇒ 绝不按 ESC")
                self.assertTrue(any("免按 ESC" in m for m in ctx.logs),
                                "日志必须留下「免按 ESC」的确认证据")
                self.assertFalse(lo._esc_sent)

            # ---- 场景 B：D006 关掉背包增量确认 ⇒ 同样 5000→15000 仍按 ESC ----
            config.INTERACT["chest_bag_delta_confirm_enabled"] = False
            now2 = [1000.0]
            pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                    chest_cd=0.18, pickup_cd=0.3)
            self._stub_pickup(pol2)
            ctx2 = self._loot_ctx(pol2, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                ctx2._badge = self._CHEST
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1000.5
                ctx2._badge = self._GONE
                self.assertIsNone(lo2.update(ctx2))
                ctx2.backpack_peak = 15000
                now2[0] = 1002.4
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 1002.5
                self.assertEqual(lo2.update(ctx2), "Explore")
                self.assertEqual(ctx2.taps.count("esc"), 1,
                                 "D006 关闭后即使背包价值已涨，仍按旧行为按一次 ESC")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_truly_stuck_unlooted_chest_still_presses_esc(self):
        """真卡死（背包未涨、从未见面板/面板区徽章）⇒ 仍按一次 ESC（122816 防交互锁死）。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": True,
            "chest_post_pickup_wait_sec": 2.0,
            # ★ b30：legacy 2.0s 留等窗口 → 隔离开箱总保底（生产默认 10.0s）。
            "chest_min_open_total_sec": 0.0,
        })
        now = [1000.0]
        try:
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                   chest_cd=0.18, pickup_cd=0.3)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = self._CHEST
                self.assertIsNone(lo.update(ctx))
                now[0] = 1000.5
                ctx._badge = self._GONE
                self.assertIsNone(lo.update(ctx))
                now[0] = 1002.4
                self.assertIsNone(lo.update(ctx), "未满 2.0s 应继续留等")
                now[0] = 1002.5
                self.assertEqual(lo.update(ctx), "Explore")
                self.assertFalse(lo._pickup_seen_after_chest, "从未见过拾取面板")
                self.assertEqual(ctx.taps.count("esc"), 1,
                                 "真卡死必须按一次 ESC 取消激活交互（防 WASD 锁死）")
                self.assertTrue(lo._esc_sent)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class Fix1028LootFalsePositiveGuardTests(unittest.TestCase):
    """★ 2026-12-06 P0-1：10:28 局（journal_20261206_102836.log）Loot 假阳性连按 166s + 1s 重入。

    现场：假阳性 F 徽章 @1255,652（score 0.80~0.86）被连按 F；
    `loot_max_ticks=320` 按 25Hz 估算 ~13s，但实机 `Loot.update` 拍率仅 ~1.9Hz ⇒ 320 拍耗
    **166 秒**；`chest_progress_no_giveup_enabled=True` 绕过 `GIVE_UP` 后，拍数上限退出既没
    `pol.give_up(now)` 也无坐标冷却 ⇒ 退出后 **1 秒即重入同一箱**，最终被监管者击杀「迷失」。

    修法（D006 全可回退）：
      · `loot_max_sec` 墙钟总上限（与 `loot_max_ticks` 取先到者）；
      · `chest_stale_badge_sec/px` 同一静止徽章 + 无面板/无背包增量 → 判假阳性提前收手；
      · `chest_blacklist_sec/px` 异常退出拉黑该徽章坐标，`should_engage/decide/_badge` 三重拦截；
      · `loot_give_up_on_timeout_enabled` 超限退出补 `pol.give_up(now)`。
    """

    _CHEST = {"found": True, "score": 0.85, "center": (800.0, 700.0), "scale": 1.0}
    _GONE = {"found": False, "score": -1.0, "center": None, "scale": None}

    def _loot_ctx(self, pol, backpack_peak=None):
        import types
        taps, logs = [], []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None,
        )
        if backpack_peak is not None:
            ctx.backpack_peak = backpack_peak
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, panel=False):
        state = {"panel": bool(panel)}

        class _MockPickup:
            def read(self, _frame):
                return {"found": state["panel"],
                        "keys": ["可拾取"] if state["panel"] else [], "texts": []}
        pol._pickup = _MockPickup()
        return state

    def test_config_defaults_and_red_lines_intact(self):
        """6 个新键默认值精确匹配；钉死红线键（320 拍 / 6.5s 留等）保持原值。"""
        import config
        it = config.INTERACT
        self.assertAlmostEqual(float(it["loot_max_sec"]), 25.0, places=6)
        self.assertAlmostEqual(float(it["chest_stale_badge_sec"]), 14.0, places=6)
        self.assertAlmostEqual(float(it["chest_stale_badge_px"]), 12.0, places=6)
        self.assertAlmostEqual(float(it["chest_blacklist_sec"]), 75.0, places=6)
        self.assertAlmostEqual(float(it["chest_blacklist_px"]), 45.0, places=6)
        self.assertIs(it["loot_give_up_on_timeout_enabled"], True)
        # 红线键一个都不许动
        self.assertEqual(int(it["loot_max_ticks"]), 320)
        self.assertAlmostEqual(float(it["chest_post_pickup_wait_sec"]), 6.5, places=6)
        self.assertIs(it["chest_bag_delta_confirm_enabled"], True)

    def test_wall_clock_cap_preempts_tick_cap_and_blocks_reentry(self):
        """~0.52s/拍：25s（约 50 拍 << 320）先退出；1 次 ESC + give_up + 拉黑；t+1/t+10 不重入。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "loot_max_sec": 25.0,
            "chest_stale_badge_sec": 0.0,      # 隔离：本用例只验墙钟闸
            "chest_blacklist_sec": 75.0,
            "chest_blacklist_px": 45.0,
            "loot_give_up_on_timeout_enabled": True,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": False,
            "chest_chain_enabled": True,
            "chest_progress_no_giveup_enabled": True,
        })
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            now = [1000.0]
            lo = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo.enter(ctx)
                nxt = None
                for i in range(80):
                    # 徽章微小闪烁（±30px，<120px 开箱链阈值）→ 静止检测不参与
                    ctx._badge = {"found": True, "score": 0.84,
                                  "center": (1251.0 + (i % 2) * 30.0, 652.0)}
                    nxt = lo.update(ctx)
                    if nxt == "Explore":
                        break
                    now[0] += 0.52
                self.assertEqual(nxt, "Explore", "墙钟上限必须交还 Explore")
                self.assertLess(lo._ticks, 320,
                                "实机 ~1.9Hz 下 320 拍 = 166s；墙钟闸必须提前（本例约 50 拍）")
                elapsed = now[0] - 1000.0
                self.assertGreaterEqual(elapsed, 25.0)
                self.assertLess(elapsed, 26.0)
                self.assertEqual(ctx.taps.count("esc"), 1,
                                 "异常退出须经 _Base.act() 按 1 次 ESC 取消激活交互")
                self.assertTrue(any("时间上限" in s for s in ctx.logs))

                exit_t = now[0]
                self.assertEqual(len(pol._chest_blacklist), 1, "异常退出必须拉黑当前徽章坐标")
                bx, by = pol._chest_blacklist[0][0], pol._chest_blacklist[0][1]
                self.assertLessEqual(abs(bx - 1251.0), 30.0, "拉黑坐标应取最近徽章位置")
                self.assertAlmostEqual(by, 652.0)
                self.assertTrue(pol.is_chest_blacklisted((bx, by), now=exit_t))
                self.assertGreater(pol._suppress_until, exit_t,
                                   "loot_give_up_on_timeout_enabled=True 必须调 give_up(now)")

                same = {"found": True, "center": (bx, by)}
                self.assertFalse(pol.should_engage(None, same, now=exit_t + 1.0),
                                 "t+1s 绝不许重入同一假阳性箱")
                self.assertFalse(pol.decide(None, same, now=exit_t + 1.0)["act"])
                self.assertFalse(pol.should_engage(None, same, now=exit_t + 10.0),
                                 "t+10s 已超过 give_up_sec=8s，但仍须被 75s 坐标黑名单挡住")
                # 远处箱子（>45px）/ 未开门 / 拾取面板不受影响
                self.assertTrue(pol.should_engage(
                    None, {"found": True, "center": (bx + 60.0, by)}, now=exit_t + 10.0))
                door = {"present": True, "active": False, "kind": "indoor_shut",
                        "kind_score": 1.0, "icon_bright": 0.3, "ring_bright": 0.0}
                self.assertTrue(pol.should_engage(door, same, now=exit_t + 10.0))
                pol._pickup_open = True
                self.assertTrue(pol.should_engage(None, same, now=exit_t + 10.0))
                pol._pickup_open = False
                # 75s 黑名单过期后恢复
                self.assertTrue(pol.should_engage(None, same, now=exit_t + 76.0))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_static_false_positive_badge_early_stop(self):
        """复刻 10:28 轨迹 (768,395)→(1251,652)→(1255,652)：13.x s 不误杀，满 14.0s 收手拉黑。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "loot_max_sec": 25.0,
            "chest_stale_badge_sec": 14.0,
            "chest_stale_badge_px": 12.0,
            "chest_blacklist_sec": 75.0,
            "chest_blacklist_px": 45.0,
            "loot_give_up_on_timeout_enabled": True,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": False,
        })
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            now = [1000.0]
            lo = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo.enter(ctx)
                ctx._badge = {"found": True, "score": 0.80, "center": (768.0, 395.0)}
                self.assertIsNone(lo.update(ctx))
                now[0] += 0.52
                ctx._badge = {"found": True, "score": 0.82, "center": (1251.0, 652.0)}
                self.assertIsNone(lo.update(ctx))
                now[0] += 0.52
                ctx._badge = {"found": True, "score": 0.86, "center": (1255.0, 652.0)}
                self.assertIsNone(lo.update(ctx))
                now[0] += 0.52
                anchor_t = lo._stale_since
                self.assertEqual(lo._stale_anchor_xy, (1251.0, 652.0),
                                 "1255,652 距 1251,652 仅 4px ≤12 → 判同一静止徽章")

                static = {"found": True, "score": 0.86, "center": (1255.0, 652.0)}
                while (now[0] - anchor_t) < 13.9:
                    ctx._badge = dict(static)
                    self.assertIsNone(lo.update(ctx),
                                      "满 14.0s 前（当前 %.1fs）不得判假阳性"
                                      % (now[0] - anchor_t))
                    now[0] += 0.52
                self.assertGreaterEqual(lo._acts, 12, "约 13.5s 内已按 12+ 次 F")
                self.assertFalse(any("判定假阳性收手" in s for s in ctx.logs))

                now[0] = anchor_t + 14.0
                ctx._badge = dict(static)
                self.assertEqual(lo.update(ctx), "Explore",
                                 "同一静止徽章满 14.0s 无进度必须提前收手（不等 320 拍/166s）")
                self.assertEqual(ctx.taps.count("esc"), 1)
                self.assertTrue(any("判定假阳性收手" in s for s in ctx.logs))
                self.assertEqual(lo._last_chest_badge_xy, (1255.0, 652.0))
                self.assertTrue(pol.is_chest_blacklisted((1255.0, 652.0), now=now[0]))
                self.assertFalse(pol.is_chest_blacklisted((768.0, 395.0), now=now[0]),
                                 "黑名单只屏蔽该坐标 ±45px，绝不波及其它箱子")
                self.assertFalse(pol.should_engage(
                    None, {"found": True, "center": (1255.0, 652.0)}, now=now[0] + 1.0))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_real_chest_protections_and_panel_no_false_esc(self):
        """真紫箱保护：背包增量/徽章位移重置静止计时；已见面板时超限不按 ESC、不拉黑。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "loot_max_sec": 25.0,
            "chest_stale_badge_sec": 14.0,
            "chest_stale_badge_px": 12.0,
            "chest_blacklist_sec": 75.0,
            "chest_blacklist_px": 45.0,
            "loot_give_up_on_timeout_enabled": True,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": True,
        })
        try:
            # ---- A：背包价值上涨（backpack_peak 增长）重置静止计时，不早停 ----
            now = [1000.0]
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol, backpack_peak=5000)
            lo = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo.enter(ctx)
                badge = {"found": True, "score": 0.85, "center": (800.0, 700.0)}
                for _ in range(26):            # ≈13.5s（超过 12 次 F）
                    ctx._badge = dict(badge)
                    self.assertIsNone(lo.update(ctx))
                    now[0] += 0.52
                ctx.backpack_peak = 12000     # 真箱已开、物品入包
                ctx._badge = dict(badge)
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(lo._stale_bag_ref, 12000)
                self.assertAlmostEqual(lo._stale_since, now[0])
                now[0] += 5.0
                ctx._badge = dict(badge)
                self.assertIsNone(lo.update(ctx), "背包价值上涨重置静止起点 → 不得早停")
                self.assertFalse(any("判定假阳性收手" in s for s in ctx.logs))

            # ---- B：徽章位移 >12px 重置静止计时 ----
            now2 = [1000.0]
            pol2 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol2)
            ctx2 = self._loot_ctx(pol2)
            lo2 = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2.enter(ctx2)
                for _ in range(25):            # ≈13.0s
                    ctx2._badge = {"found": True, "score": 0.82, "center": (900.0, 700.0)}
                    self.assertIsNone(lo2.update(ctx2))
                    now2[0] += 0.52
                ctx2._badge = {"found": True, "score": 0.82, "center": (920.0, 700.0)}
                self.assertIsNone(lo2.update(ctx2), "位移 20px > 12px 应重置而非收手")
                self.assertEqual(lo2._stale_anchor_xy, (920.0, 700.0))
                self.assertAlmostEqual(lo2._stale_since, now2[0])
                now2[0] += 6.0
                ctx2._badge = {"found": True, "score": 0.82, "center": (920.0, 700.0)}
                self.assertIsNone(lo2.update(ctx2), "重置后 6s 未满 14s → 不得早停")
                self.assertFalse(any("判定假阳性收手" in s for s in ctx2.logs))

            # ---- C：已见拾取面板徽章 → 撞 loot_max_sec 不按 ESC、不拉黑 ----
            now3 = [1000.0]
            pol3 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol3)
            ctx3 = self._loot_ctx(pol3)
            lo3 = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now3[0]):
                lo3.enter(ctx3)
                panel_badge = {"found": True, "score": 0.66, "center": (1582.0, 373.0)}
                nxt = None
                for _ in range(60):
                    ctx3._badge = dict(panel_badge)
                    nxt = lo3.update(ctx3)
                    if nxt == "Explore":
                        break
                    now3[0] += 0.52
                self.assertEqual(nxt, "Explore")
                self.assertTrue(lo3._pickup_seen_after_chest,
                                "面板区 [F] 徽章 = 已见拾取面板")
                self.assertNotIn("esc", ctx3.taps, "已确认拾取绝不误按 ESC（会弹游戏设置页）")
                self.assertEqual(pol3._chest_blacklist, [], "已见面板不拉黑箱子坐标")
                self.assertGreater(pol3._suppress_until, now3[0],
                                   "超限退出仍须 give_up 防重入死循环")
                self.assertTrue(any("时间上限" in s for s in ctx3.logs))

            # ---- D：背包价值已涨后撞墙钟上限 → 不按 ESC、不拉黑，但仍须 give_up 防 1s 重入 ----
            now4 = [1000.0]
            pol4 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol4)
            ctx4 = self._loot_ctx(pol4, backpack_peak=5000)
            lo4 = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now4[0]):
                lo4.enter(ctx4)
                ctx4._badge = {"found": True, "score": 0.85, "center": (800.0, 700.0)}
                self.assertIsNone(lo4.update(ctx4))
                ctx4.backpack_peak = 12000
                now4[0] = 1025.0
                self.assertEqual(lo4.update(ctx4), "Explore")
                self.assertNotIn("esc", ctx4.taps, "背包已涨超限退出绝不按 ESC")
                self.assertEqual(pol4._chest_blacklist, [], "背包已涨超限退出不拉黑坐标")
                self.assertGreater(pol4._suppress_until, now4[0],
                                   "背包已涨超限退出也须 give_up 防残留徽章 1s 重入")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_global_route_badge_respects_blacklist_and_reset(self):
        """`GlobalRouteController._badge` 黑名单期内返回 None；`_reset_interact_policy` 清空不跨局。"""
        import types
        import config
        import tasks.states as ts
        from core.global_route import GlobalRouteController

        pol = I.InteractPolicy()
        # `_badge(ctx)` 内部按真实 time.time() 查黑名单 → 这里也用真实时刻拉黑。
        pol.blacklist_chest((1255.0, 652.0), sec=75.0, px=45.0)
        ctx_same = types.SimpleNamespace(
            badge=lambda: {"found": True, "score": 0.86, "center": (1255.0, 652.0)},
            interact_policy=pol)
        self.assertIsNone(GlobalRouteController._badge(ctx_same),
                          "黑名单期内 GlobalRoute 不得把同一徽章再交给 Loot")
        ctx_other = types.SimpleNamespace(
            badge=lambda: {"found": True, "score": 0.86, "center": (960.0, 500.0)},
            interact_policy=pol)
        self.assertEqual(GlobalRouteController._badge(ctx_other)["center"], (960.0, 500.0),
                         "异点徽章必须放行")
        ctx_no_pol = types.SimpleNamespace(
            badge=lambda: {"found": True, "score": 0.86, "center": (1255.0, 652.0)})
        self.assertIsNotNone(GlobalRouteController._badge(ctx_no_pol),
                             "没有 interact_policy 的桩保持旧行为")

        ts._reset_interact_policy(types.SimpleNamespace(interact_policy=pol))
        self.assertEqual(pol._chest_blacklist, [], "新一局必须清空坐标黑名单")
        self.assertIsNotNone(GlobalRouteController._badge(ctx_same),
                             "清空后同坐标徽章恢复放行")
        # 测试桩没有 clear_chest_blacklist → 不得抛异常
        ts._reset_interact_policy(
            types.SimpleNamespace(interact_policy=types.SimpleNamespace()))

    def test_d006_all_off_reproduces_old_166s_tick_cap(self):
        """D006 全关：14s/25s 都不退出，直到 320 拍（≈166s）才退；不 give_up、不拉黑。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "loot_max_sec": 0.0,
            "chest_stale_badge_sec": 0.0,
            "chest_blacklist_sec": 0.0,
            "loot_give_up_on_timeout_enabled": False,
            "chest_cancel_esc_on_exit_enabled": False,
            "chest_bag_delta_confirm_enabled": False,
        })
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol)
            now = [1000.0]
            lo = ts.Loot()
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo.enter(ctx)
                badge = {"found": True, "score": 0.80, "center": (1255.0, 652.0)}
                nxt = None
                for i in range(320):
                    ctx._badge = dict(badge)
                    nxt = lo.update(ctx)
                    if i < 319:
                        self.assertIsNone(nxt, "D006 全关不得在 14s/25s 提前退出（第 %d 拍）" % (i + 1))
                    now[0] += 0.52
                self.assertEqual(nxt, "Explore", "必须到 320 拍上限才退出")
                self.assertGreaterEqual(now[0] - 1000.0, 166.0,
                                "逐字节复现旧行为：实机拍率下 320 拍 ≈166s")
                self.assertEqual(ctx.taps, ["f"] * 320, "D006 全关：每一步照旧按 F，不插 ESC")
                self.assertFalse(any("时间上限" in s for s in ctx.logs))
                self.assertFalse(any("判定假阳性收手" in s for s in ctx.logs))
                self.assertEqual(pol._chest_blacklist, [])
                self.assertEqual(pol._suppress_until, 0.0,
                                 "loot_give_up_on_timeout_enabled=False → 不调 give_up")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class FixB30LootFoldedPickupTests(unittest.TestCase):
    """★ 2026-12-07 b30 P0-1：第 2 箱早按 ESC 把「拾取列表」折叠 + 开箱总保底 + 按 H 展开。

    现场（`journal_20261207_001354.log` L806-833）：Chest 2 的 F 徽章 0.4s 就消失，
    起算 `chest_post_pickup_wait_sec=6.5s`；6.5s 到点 Loot 恰好超时按 ESC，而上锁柜
    刚开完、拾取面板刚弹出 ⇒ 被 ESC 折叠成表头「拾取列表H」
    （实拍 `shots/run4/f_00284..287` 即该折叠态：`可拾取/拾取全部` 都不命中）。

    修法（D006 全可回退）：
      ① `hud.PickupReader` 识别折叠表头（`folded`），`found` 语义 100% 不变；
      ② `chest_min_open_total_sec=10.0`：进 Loot 后至少等该秒数（与 post_wait 取「或」）；
      ③ 检出折叠 → 按 `H` 展开（每访问 ≤ `chest_unfold_pickup_h_max=2` 次，0.8s 节流）；
      ④ 退出前 ESC 前置检查：面板开着/折叠 → 免按 ESC；折叠且还有额度 → 留在 Loot。
    """

    _CHEST = {"found": True, "score": 0.85, "center": (800.0, 700.0), "scale": 1.0}
    _GONE = {"found": False, "score": -1.0, "center": None, "scale": None}

    def _loot_ctx(self, pol, backpack_peak=None):
        import types
        taps, logs = [], []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None,
        )
        if backpack_peak is not None:
            ctx.backpack_peak = backpack_peak
        ctx.log = lambda m: logs.append(m)
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, found=False, folded=False):
        """可开关的面板 OCR 桩（`state["found"]/["folded"]`）。"""
        state = {"found": bool(found), "folded": bool(folded)}

        class _MockPickup:
            def read(self, _frame):
                return {"found": state["found"],
                        "keys": ["可拾取"] if state["found"] else [],
                        "texts": (["拾取列表"] if state["folded"] else []),
                        "folded": state["folded"]}
        pol._pickup = _MockPickup()
        return state

    @staticmethod
    def _reader(texts):
        """用固定 OCR 文本构造 `hud.PickupReader`（零真实 OCR、零引擎构建）。"""
        box = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]

        class _Ocr:
            def __call__(self, _img):
                return ([(box, t, 0.9) for t in texts], 0.0)
        return hud.PickupReader(ocr=_Ocr())

    # ------------------------------------------------------------------ 配置
    def test_config_defaults_and_red_lines_intact(self):
        """4 个新键默认值精确匹配；红线键（320 拍 / 6.5s / 背包增量确认）一个不动。"""
        import config
        it = config.INTERACT
        self.assertAlmostEqual(float(it["chest_min_open_total_sec"]), 10.0, places=6)
        self.assertIs(it["chest_unfold_pickup_h_enabled"], True)
        self.assertEqual(int(it["chest_unfold_pickup_h_max"]), 2)
        self.assertIs(it["chest_esc_skip_if_pickup_panel_enabled"], True)
        # 红线键
        self.assertEqual(int(it["loot_max_ticks"]), 320)
        self.assertAlmostEqual(float(it["chest_post_pickup_wait_sec"]), 6.5, places=6)
        self.assertIs(it["chest_bag_delta_confirm_enabled"], True)

    # ------------------------------------------------------ PickupReader.folded
    def test_pickup_reader_folded_key_and_found_semantics_unchanged(self):
        """折叠表头 → folded=True/found=False；真面板 → found=True/folded=False。"""
        import numpy as np
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(tuple(hud.PICKUP_FOLDED_KEYS), ("拾取列表",))
        self.assertEqual(tuple(hud.PICKUP_PANEL["keys"]), ("可拾取", "拾取全部"))

        r = self._reader(["拾取列表", "H"]).read(frame)
        self.assertFalse(r["found"], "折叠表头绝不等于可拾取面板（found 必须保持 False）")
        self.assertTrue(r["folded"])
        self.assertEqual(r["keys"], [])

        r2 = self._reader(["可拾取", "金汤勺", "8000"]).read(frame)
        self.assertTrue(r2["found"])
        self.assertFalse(r2["folded"])

        # 空 ROI → 安全失败：found=False 且 folded=False（新字段必须存在）
        empty = hud.PickupReader(cfg=dict(roi=(0, 0, 0, 0)), ocr=None).read(frame)
        self.assertEqual(empty, {"found": False, "keys": [], "texts": [], "folded": False})

    def test_pickup_reader_real_folded_frames_run4(self):
        """实拍 `shots/run4/f_00284..287`：found 必须仍为 False，folded 必须为 True。"""
        import config
        names = ("f_00284.jpg", "f_00285.jpg", "f_00286.jpg", "f_00287.jpg")
        paths = [ROOT / "shots" / "run4" / n for n in names]
        missing = [str(p) for p in paths if not p.exists()]
        if missing:
            self.skipTest("实拍折叠帧缺失：%s" % (missing,))
        reader = hud.PickupReader(use_gpu=False)   # 固定 CPU 档，避免测试里抢 GPU 引擎
        got = []
        for p in paths:
            img = capture.imread_true(str(p))
            self.assertIsNotNone(img, "帧读取失败：%s" % (p,))
            r = reader.read(img)
            got.append((p.name, r["found"], r["folded"]))
            self.assertFalse(r["found"], "%s 是折叠态，found 必须 False（run4 基线）" % (p.name,))
            self.assertTrue(r["folded"], "%s 必须识别出折叠「拾取列表」" % (p.name,))
        self.assertEqual(len(got), 4)
        self.assertEqual(config.INTERACT["chest_unfold_pickup_h_enabled"], True)

    # ------------------------------------------------- InteractPolicy.poll_pickup
    def test_poll_pickup_sets_folded_without_engaging(self):
        """`poll_pickup` 一次 read 同时写 open/folded；折叠单独绝不触发 should_engage/decide。"""
        pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        self.assertFalse(pol._pickup_folded, "__init__ 必须初始化 _pickup_folded=False")
        self._stub_pickup(pol, folded=True)
        pol.poll_pickup(object(), now=1000.0)
        self.assertFalse(pol._pickup_open)
        self.assertTrue(pol._pickup_folded)
        self.assertFalse(pol.should_engage(None, None, now=1000.0),
                         "折叠表头 ≠ 可拾取面板：不得让 Explore 进 Loot")
        self.assertFalse(pol.decide(None, None, now=1000.0)["act"],
                         "折叠表头绝不能触发按 F")

        # OCR 异常 → open/folded 双 False + 停用护栏
        class _Boom:
            def read(self, _frame):
                raise RuntimeError("ocr boom")
        pol2 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        pol2._pickup = _Boom()
        pol2._pickup_folded = True
        pol2.poll_pickup(object(), now=1001.0)
        self.assertFalse(pol2._pickup_open)
        self.assertFalse(pol2._pickup_folded, "异常必须把 folded 一并清 False")
        self.assertTrue(pol2._pickup_disabled)

    # --------------------------------------------- Loot 最小开箱总时长（10s 保底）
    def test_loot_min_total_10s_keeps_waiting_past_post_wait_and_d006(self):
        """默认 min_total=10：徽章 1000.5 消失后 1009.9 仍留等、1010.0 才退；D006 0.0 恢复 6.5s。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_min_open_total_sec": 10.0,
            "chest_post_pickup_wait_sec": 6.5,
            "chest_post_pickup_poll_sec": 0.4,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": True,
            "chest_esc_skip_if_pickup_panel_enabled": True,
            "chest_stale_badge_sec": 0.0,
            "loot_max_sec": 25.0,
        })
        try:
            now = [1000.0]
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol)
            ctx = self._loot_ctx(pol, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                ctx._badge = self._CHEST
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])
                ctx._badge = self._GONE
                now[0] = 1000.5
                self.assertIsNone(lo.update(ctx), "徽章消失必须进入留等")
                self.assertEqual(lo._chest_gone_at, 1000.5)
                now[0] = 1006.9
                self.assertIsNone(lo.update(ctx), "post_wait 6.4s 未满 → 留等")
                now[0] = 1007.1
                self.assertIsNone(lo.update(ctx),
                                  "post_wait 已满但 min_total 10s 未满 → 仍留等（b30 核心）")
                now[0] = 1009.9
                self.assertIsNone(lo.update(ctx), "9.4s < 10.0s → 仍留等")
                now[0] = 1010.1
                self.assertEqual(lo.update(ctx), "Explore", "满 10.0s 才允许交还 Explore")

            # D006：min_total=0.0 → 严格按 post_wait 6.5s 退出
            now2 = [2000.0]
            pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol2)
            ctx2 = self._loot_ctx(pol2, backpack_peak=5000)
            config.INTERACT["chest_min_open_total_sec"] = 0.0
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                ctx2._badge = self._CHEST
                self.assertIsNone(lo2.update(ctx2))
                ctx2._badge = self._GONE
                now2[0] = 2000.5
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 2006.9
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 2007.0
                self.assertEqual(lo2.update(ctx2), "Explore",
                                 "D006 0.0：徽章消失满 6.5s 即退出（旧行为）")

            # D006：post_wait=0.0 → 徽章消失即退出（can_wait_pickup 的 post_wait>0 闸不变）
            now3 = [3000.0]
            pol3 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol3)
            ctx3 = self._loot_ctx(pol3, backpack_peak=5000)
            config.INTERACT["chest_post_pickup_wait_sec"] = 0.0
            with mock.patch("tasks.states.time.time", side_effect=lambda: now3[0]):
                lo3 = ts.Loot()
                lo3.enter(ctx3)
                ctx3._badge = self._CHEST
                self.assertIsNone(lo3.update(ctx3))
                ctx3._badge = self._GONE
                now3[0] = 3000.5
                self.assertEqual(lo3.update(ctx3), "Explore",
                                 "post_wait=0.0 的 D006 语义必须 100% 不变")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    # --------------------------------------------------- Loot 按 H 展开（上限 2）
    def test_loot_unfolds_folded_pickup_with_h_capped_at_2_and_d006(self):
        """折叠 → 按 H（0.8s 节流、≤2 次）；D006 False → 一次都不按、照旧超时退出。"""
        from unittest import mock
        import config
        import tasks.states as ts

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_min_open_total_sec": 0.0,
            "chest_post_pickup_wait_sec": 6.5,
            "chest_unfold_pickup_h_enabled": True,
            "chest_unfold_pickup_h_max": 2,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": True,
            "chest_esc_skip_if_pickup_panel_enabled": True,
            "chest_stale_badge_sec": 0.0,
        })
        try:
            now = [1000.0]
            pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            state = self._stub_pickup(pol, found=False, folded=True)
            ctx = self._loot_ctx(pol, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                self.assertEqual(lo._unfold_h_presses, 0)
                self.assertEqual(lo._last_unfold_h, 0.0)
                ctx._badge = self._CHEST
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])

                # 第 1 次：徽章消失 + 折叠表头 → 按 H 展开
                ctx._badge = self._GONE
                now[0] = 1000.5
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps.count("h"), 1)
                self.assertEqual(lo._unfold_h_presses, 1)
                self.assertAlmostEqual(lo._last_unfold_h, 1000.5)
                self.assertEqual(pol._pickup_polled, 0.0, "按 H 后必须清节流下拍重查")
                self.assertFalse(pol._pickup_folded, "按 H 后先按已展开处理")
                self.assertTrue(any("检出折叠「拾取列表」→ 按 H 展开（1/2）" in s
                                    for s in ctx.logs))

                # 0.5s 后 < 0.8s 节流 → 不按（但重查已把 folded 重新写回 True）
                now[0] = 1001.0
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(pol._pickup_folded, True, "重查又读到折叠（面板还没展开）")
                self.assertEqual(ctx.taps.count("h"), 1, "0.8s 节流内不得连按 H")

                # 0.9s 后 → 第 2 次（达上限）
                now[0] = 1001.4
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps.count("h"), 2)
                self.assertEqual(lo._unfold_h_presses, 2)

                # 再久也不会按第 3 次
                now[0] = 1002.5
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps.count("h"), 2, "chest_unfold_pickup_h_max=2 必须封顶")

                # 展开成功 → 面板 found=True → 转拾取
                state["found"] = True
                state["folded"] = False
                now[0] = 1003.0
                self.assertIsNone(lo.update(ctx))
                self.assertTrue(lo._pickup_seen_after_chest)

            # D006：chest_unfold_pickup_h_enabled=False → 不按 H
            now2 = [2000.0]
            config.INTERACT["chest_unfold_pickup_h_enabled"] = False
            pol2 = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True, chest_cd=0.18)
            self._stub_pickup(pol2, folded=True)
            ctx2 = self._loot_ctx(pol2, backpack_peak=5000)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now2[0]):
                lo2 = ts.Loot()
                lo2.enter(ctx2)
                ctx2._badge = self._CHEST
                self.assertIsNone(lo2.update(ctx2))
                ctx2._badge = self._GONE
                now2[0] = 2000.5
                self.assertIsNone(lo2.update(ctx2))
                now2[0] = 2001.5
                self.assertIsNone(lo2.update(ctx2))
                self.assertEqual(ctx2.taps.count("h"), 0, "D006 False 绝不许按 H")
                now2[0] = 2007.0
                self.assertEqual(lo2.update(ctx2), "Explore", "D006 False 照旧 post_wait 退出")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    # --------------------------------------- 退出前 ESC 前置检查（面板/折叠）
    def test_leave_explore_esc_guard_on_open_and_folded_and_d006(self):
        """ESC 前置检查：可拾取 → 免 ESC；折叠 → 按 H 留 Loot / 额度尽免 ESC；D006 照旧 ESC。"""
        import numpy as np
        from unittest import mock
        import config
        import tasks.states as ts
        from core import hud

        old = dict(config.INTERACT)
        config.INTERACT.update({
            "chest_min_open_total_sec": 0.0,
            "chest_post_pickup_wait_sec": 6.5,
            "chest_unfold_pickup_h_enabled": True,
            "chest_unfold_pickup_h_max": 2,
            "chest_esc_skip_if_pickup_panel_enabled": True,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": False,
        })
        try:
            # A：面板开着（_pickup_open=True）→ 免 ESC，标记已拾取
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
            ctx = self._loot_ctx(pol)
            lo = ts.Loot()
            lo.enter(ctx)
            lo._acts = 1
            pol._pickup_open = True
            self.assertEqual(lo._leave_explore(ctx, "test"), "Explore")
            self.assertEqual(ctx.taps, [], "面板开着绝不许按 ESC")
            self.assertTrue(lo._pickup_seen_after_chest)
            self.assertTrue(any("退出前检出「可拾取」面板 → 免按 ESC" in s for s in ctx.logs))

            # B：折叠（策略已读到）→ 按 H 展开、return None 留在 Loot
            pol2 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
            ctx2 = self._loot_ctx(pol2)
            lo2 = ts.Loot()
            lo2.enter(ctx2)
            lo2._acts = 1
            pol2._pickup_folded = True
            self.assertIsNone(lo2._leave_explore(ctx2, "test"))
            self.assertEqual(ctx2.taps, ["h"], "折叠表头必须按 H 展开后留在 Loot")
            self.assertEqual(lo2._unfold_h_presses, 1)
            self.assertEqual(pol2._pickup_polled, 0.0)
            self.assertFalse(pol2._pickup_folded)
            self.assertTrue(any("退出前检出折叠「拾取列表」→ 按 H 展开，免按 ESC" in s
                                for s in ctx2.logs))

            # C：折叠但额度已用尽 → 免 ESC、交还 Explore
            pol3 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
            ctx3 = self._loot_ctx(pol3)
            lo3 = ts.Loot()
            lo3.enter(ctx3)
            lo3._acts = 1
            lo3._unfold_h_presses = 2
            pol3._pickup_folded = True
            self.assertEqual(lo3._leave_explore(ctx3, "test"), "Explore")
            self.assertEqual(ctx3.taps, [], "额度用尽也必须免 ESC")
            self.assertTrue(any("展开额度已用尽" in s for s in ctx3.logs))

            # D：策略没结论时用**当前帧**补查一次（真实 ndarray 路径，桩掉 OCR reader）
            pol4 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
            ctx4 = self._loot_ctx(pol4)
            ctx4.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            lo4 = ts.Loot()
            lo4.enter(ctx4)
            lo4._acts = 1

            class _FoldedStub:
                def read(self, _frame):
                    return {"found": False, "keys": [], "texts": ["拾取列表"], "folded": True}
            with mock.patch.object(hud, "PickupReader", lambda *a, **kw: _FoldedStub()):
                with mock.patch.object(ts.Loot, "_bag_value_increased",
                                       lambda self, _ctx: (False, 0, None)):
                    self.assertIsNone(lo4._leave_explore(ctx4, "test"))
            self.assertEqual(ctx4.taps, ["h"], "当前帧补查检出折叠 → 按 H 展开")
            self.assertEqual(lo4._unfold_h_presses, 1)

            # E：D006 chest_esc_skip_if_pickup_panel_enabled=False → 面板开着也照旧 ESC
            config.INTERACT["chest_esc_skip_if_pickup_panel_enabled"] = False
            pol5 = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
            ctx5 = self._loot_ctx(pol5)
            lo5 = ts.Loot()
            lo5.enter(ctx5)
            lo5._acts = 1
            pol5._pickup_open = True
            self.assertEqual(lo5._leave_explore(ctx5, "test"), "Explore")
            self.assertEqual(ctx5.taps, ["esc"], "D006 False 必须逐字节回退旧行为（按 ESC）")
            self.assertFalse(lo5._pickup_seen_after_chest)
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class FixB32PrepRoomLootLoopTests(unittest.TestCase):
    """★ 2026-12-07 b32 P0-1（`journal_20261207_115303.log` L346-1034）。

    准备房间 Safebox/Recall 的 `[F]` 徽章 @(1022,393) 在 `entry_node_done=False`
    时被 Explore 当箱子进 Loot：按 F 打开非容器 UI → 徽章消失 → 空等 ~9.5s 无面板
    → `_leave_explore` 按 ESC 关 UI（既不拉黑坐标也不 give_up）→ 0.5s 后徽章重现
    → **无限循环**。

    两把闸（D006 全部可回退）：
      ① `INTERACT["explore_skip_chest_before_entry_enabled"]`：未进楼前给
         `should_engage` 传 `badge=None` —— 门（`kind="gate"`）与 `_pickup_open`
         面板照常触发 Loot（b21 P0-A 的 gate_f 恢复保留），非门箱子徽章严格忽略。
      ② `INTERACT["chest_post_wait_timeout_blacklist_enabled"]`：留等空等超时退出
         时 `blacklist_chest(坐标)` + 按 `loot_give_up_on_timeout_enabled` 决定
         `give_up(now)`；背包已涨 / 检出拾取面板 / 按 H 展开时一律不拉黑。
    """

    _CHEST = {"found": True, "score": 0.85, "center": (1022.0, 393.0), "scale": 1.0}
    _GONE = {"found": False, "score": -1.0, "center": None, "scale": None}

    # ------------------------------------------------------------------ 配置
    def test_config_defaults_and_red_lines_intact(self):
        """两个新键默认 True；六条红线键一个不动。"""
        import config
        it = config.INTERACT
        self.assertIs(it["explore_skip_chest_before_entry_enabled"], True)
        self.assertIs(it["chest_post_wait_timeout_blacklist_enabled"], True)
        # 红线键（本任务明令禁止改动）
        self.assertAlmostEqual(float(it["chest_post_pickup_wait_sec"]), 6.5, places=6)
        self.assertEqual(int(it["loot_max_ticks"]), 320)
        self.assertAlmostEqual(float(it["chest_blacklist_sec"]), 75.0, places=6)
        self.assertAlmostEqual(float(it["chest_blacklist_px"]), 45.0, places=6)
        self.assertEqual(int(config.ENTER_GATE["explore_prep_reentry_max"]), 2)
        self.assertAlmostEqual(
            float(config.ENTER_GATE["explore_prep_reentry_cooldown_sec"]), 12.0, places=6)

    # ------------------------------------------------------ Explore 准备房间闸
    @staticmethod
    def _explore_ctx(pol, *, done=False, badge=None, door=None):
        """最小 Explore 桩：只让 `update()` 安稳走到 should_engage 那一段。"""
        import types
        taps, logs = [], []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp,
            motion=types.SimpleNamespace(turn_deg=lambda *a, **k: None),
            strict=False, quota=None, record_intent=lambda *a, **k: None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            evac_clicked_t=0.0, entry_node_done=done,
            entry_node_requested=False, entry_node_pending=False,
            entry_node_ever_run=False, gate_pending=False,
            initial_walk_t0=None, stall=None, q_loot_badge=None,
            backpack_peak=None, loadout_armed=True, weapon_slot=None,
            _door=dict(door or {}),
            _badge=(dict(badge) if badge else {"found": False, "score": -1.0,
                                               "center": None, "scale": None}),
            _explore_gate_f_at=0.0, _explore_indoor_probe_at=0.0,
            _explore_indoor_probes=0, _explore_nav_player_probes=0,
            _nav_player_seen_at=0.0, _last_nav_player_at=0.0,
            cap=types.SimpleNamespace(quarantined=False), taps=taps, logs=logs)
        ctx.log = lambda m: logs.append(str(m))
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(
            door=dict(ctx._door), guides=[], prep={"prep": False},
            settings_page={"found": False}, hp={"found": False},
            backpack_value=None, eye={"found": False}, arrow={"found": False},
            nav_button={"found": False}, radar_present=False,
            ui_mode={"mode": "in_raid"}, threats=[])
        # 过了 should_engage 就立刻转 FollowLine，避免进旧寻路分支（本测试只钉闸门）。
        ctx.guide_ok = lambda: True
        ctx.push_locked = lambda: False
        return ctx

    def _run_explore(self, pol, *, done=False, badge=None, door=None, skip=None):
        import types
        from unittest import mock
        import config
        import tasks.states as ts
        from contextlib import ExitStack

        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                config, "GLOBAL_ROUTE", {"enabled": True, "evac_via_astar": False}))
            stack.enter_context(mock.patch.object(config, "ENTRY_NODE", {"enabled": True}))
            stack.enter_context(mock.patch.object(config, "SNIFF", {"enabled": False}))
            stack.enter_context(mock.patch.object(config, "HEAL", {"enabled": False}))
            stack.enter_context(mock.patch.object(
                config, "NIGHT_VISION", {"enabled": False}))
            if skip is not None:
                stack.enter_context(mock.patch.object(
                    config, "INTERACT",
                    dict(config.INTERACT,
                         explore_skip_chest_before_entry_enabled=skip)))
            if done:
                # 进楼后 Explore 会先问 P4 控制器；用空转桩让它落到经典交互闸。
                stub = types.SimpleNamespace(map_open=False,
                                            tick=lambda *a, **k: (False, None))
                stack.enter_context(mock.patch("core.global_route.controller",
                                               return_value=stub))
            ctx = self._explore_ctx(pol, done=done, badge=badge, door=door)
            state = ts.Explore()
            state.enter(ctx)
            return state.update(ctx), ctx

    def test_pre_entry_non_door_badge_is_skipped_but_door_still_loots(self):
        from core.interact import InteractPolicy

        # ① 非门徽章 @(1022,393)：未进楼 + skip on ⇒ 不得进 Loot、不得按 F
        pol = InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        pol.poll_pickup = lambda *a, **k: False
        nxt, ctx = self._run_explore(pol, done=False, badge=dict(self._CHEST))
        self.assertNotEqual(nxt, "Loot", "准备房间非门 F 徽章不得再进 Loot（P0-1 核心）")
        self.assertEqual(ctx.taps, [], "被忽略的徽章不得产生任何按键")

        # ② 门 kind="gate"：badge=None 仍必须进 Loot（b21 P0-A gate_f 恢复保留）
        pol2 = InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        pol2.poll_pickup = lambda *a, **k: False
        pol2._door_armed = True
        nxt2, _ = self._run_explore(
            pol2, done=False, badge=dict(self._CHEST),
            door={"present": True, "active": False, "kind": "gate",
                  "icon_bright": 0.9, "ring_bright": 0.1, "kind_score": 0.99})
        self.assertEqual(nxt2, "Loot", "未进楼前的门（kind=gate）必须照常进 Loot")

    def test_d006_and_post_entry_chest_badge_still_enter_loot(self):
        from core.interact import InteractPolicy

        # ③ D006：skip=False ⇒ 逐字节旧行为，准备房间非门徽章仍进 Loot
        pol = InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        pol.poll_pickup = lambda *a, **k: False
        nxt, _ = self._run_explore(pol, done=False, badge=dict(self._CHEST), skip=False)
        self.assertEqual(nxt, "Loot", "D006 False 必须逐字节回退旧行为")

        # ④ entry_node_done=True：同一徽章照常进 Loot（闸只看「尚未进楼」）
        pol2 = InteractPolicy(pickup_poll=0.0, pickup_enabled=True)
        pol2.poll_pickup = lambda *a, **k: False
        nxt2, _ = self._run_explore(pol2, done=True, badge=dict(self._CHEST))
        self.assertEqual(nxt2, "Loot", "进楼确认后箱子徽章必须照常进 Loot")

    # ------------------------------------------- Loot 留等超时拉黑（P0-1 第二闸）
    @staticmethod
    def _loot_ctx(pol, backpack_peak=None):
        import types
        taps, logs = [], []
        inp = types.SimpleNamespace(key_tap=lambda key, **kw: taps.append(key))
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge={"found": False, "score": -1.0, "center": None, "scale": None},
            taps=taps, logs=logs, q_loot_badge=None)
        if backpack_peak is not None:
            ctx.backpack_peak = backpack_peak
        ctx.log = lambda m: logs.append(str(m))
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, found=False, folded=False):
        state = {"found": bool(found), "folded": bool(folded)}

        class _MockPickup:
            def read(self, _frame):
                return {"found": state["found"],
                        "keys": ["可拾取"] if state["found"] else [],
                        "texts": ["拾取列表"] if state["folded"] else [],
                        "folded": state["folded"]}
        pol._pickup = _MockPickup()
        return state

    @staticmethod
    def _b32_interact(on=True):
        return {
            "chest_post_pickup_wait_sec": 6.5,
            "chest_post_pickup_poll_sec": 0.4,
            "chest_min_open_total_sec": 0.0,
            "chest_stale_badge_sec": 0.0,
            "loot_max_sec": 0.0,
            "chest_cancel_esc_on_exit_enabled": True,
            "chest_bag_delta_confirm_enabled": True,
            "chest_esc_skip_if_pickup_panel_enabled": True,
            "chest_blacklist_sec": 75.0,
            "chest_blacklist_px": 45.0,
            "loot_give_up_on_timeout_enabled": True,
            "chest_post_wait_timeout_blacklist_enabled": on,
        }

    def _post_wait_timeout(self, on=True, bag_jump=None):
        """跑一箱：1000.0 按 F → 1000.5 徽章消失 → 1007.1 留等超时退出。"""
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
        self._stub_pickup(pol)
        ctx = self._loot_ctx(pol, backpack_peak=5000)
        with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
            lo = ts.Loot()
            lo.enter(ctx)
            ctx._badge = dict(self._CHEST)
            self.assertIsNone(lo.update(ctx))
            self.assertEqual(ctx.taps, ["f"])
            ctx._badge = dict(self._GONE)
            now[0] = 1000.5
            self.assertIsNone(lo.update(ctx))
            now[0] = 1007.1
            if bag_jump is not None:
                ctx.backpack_peak = int(bag_jump)
            nxt = lo.update(ctx)
        return nxt, lo, pol, ctx

    def test_post_wait_timeout_blacklists_badge_and_gives_up(self):
        """徽章消失 + 无面板 + 背包未涨 ⇒ 拉黑 (1022,393) 并 give_up(now)。"""
        import config
        old = dict(config.INTERACT)
        config.INTERACT.update(self._b32_interact(on=True))
        try:
            nxt, lo, pol, ctx = self._post_wait_timeout()
            self.assertEqual(nxt, "Explore")
            self.assertIn("esc", ctx.taps, "空等超时仍按旧路径 ESC 交还 Explore")
            self.assertEqual(len(pol._chest_blacklist), 1)
            entry = pol._chest_blacklist[0]
            self.assertAlmostEqual(entry[0], 1022.0)
            self.assertAlmostEqual(entry[1], 393.0)
            self.assertAlmostEqual(entry[2], 1007.1 + 75.0)
            self.assertAlmostEqual(entry[3], 45.0)
            self.assertGreater(pol._suppress_until, 1007.1,
                               "loot_give_up_on_timeout_enabled=True → 必须 give_up(now)")
            self.assertFalse(pol.should_engage(None, dict(self._CHEST), now=1008.1),
                             "拉黑 + 收手后 1s 不得重入同一徽章（P0-1 核心）")
            self.assertTrue(any("拉黑徽章坐标 (1022,393)" in s for s in ctx.logs))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_bag_increase_confirms_pickup_and_skips_blacklist(self):
        """退出前背包价值已涨 ⇒ `_leave_explore` 先确认已拾取：不拉黑、不 give_up。"""
        import config
        old = dict(config.INTERACT)
        config.INTERACT.update(self._b32_interact(on=True))
        try:
            nxt, lo, pol, ctx = self._post_wait_timeout(bag_jump=12000)
            self.assertEqual(nxt, "Explore")
            self.assertNotIn("esc", ctx.taps, "背包已涨绝不按 ESC（ESC 会弹设置页）")
            self.assertTrue(lo._pickup_seen_after_chest)
            self.assertEqual(pol._chest_blacklist, [], "已确认拾取绝不拉黑坐标")
            self.assertEqual(pol._suppress_until, 0.0, "已确认拾取不 give_up")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_d006_post_wait_timeout_never_blacklists(self):
        """D006：`chest_post_wait_timeout_blacklist_enabled=False` ⇒ 只 ESC，不拉黑不收手。"""
        import config
        old = dict(config.INTERACT)
        config.INTERACT.update(self._b32_interact(on=False))
        try:
            nxt, _lo, pol, ctx = self._post_wait_timeout()
            self.assertEqual(nxt, "Explore")
            self.assertIn("esc", ctx.taps)
            self.assertEqual(pol._chest_blacklist, [], "D006 False 必须逐字节旧行为")
            self.assertEqual(pol._suppress_until, 0.0)
            self.assertTrue(pol.should_engage(None, dict(self._CHEST), now=1008.1),
                            "旧行为下同一徽章仍可立即重入")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class ChestRepositionNoPromptTests(unittest.TestCase):
    """★ TODO-1212（2026-12-12）：贴身紫箱无 `[F]`/可拾取 → 后撤/侧移有界重试。

    闭环口径：每步 = 移动一小步 → 下一拍重抓帧重检；最多 3 步；仍无提示 →
    记 `chest_no_prompt` 诊断、转下一目标。禁止原地长按 F / 空按不记诊断。
    """

    _CHEST = {"found": True, "score": 0.85, "center": (800, 700), "scale": 1.0}
    _GONE = {"found": False, "score": -1.0, "center": None, "scale": None}

    def _ctx(self, pol):
        import types
        downs, ups, taps, logs = [], [], [], []
        inp = types.SimpleNamespace(
            key_tap=lambda key, **kw: taps.append(key),
            key_down=lambda key: downs.append(key),
            key_up=lambda key: ups.append(key),
        )
        ctx = types.SimpleNamespace(
            frame=object(), inp=inp, motion=None, strict=False, quota=None,
            interact_policy=pol, badge_sampler=None, evacuating=False,
            entry_node_done=True, _door={},
            _badge=dict(self._GONE), taps=taps, downs=downs, ups=ups, logs=logs,
            # Q 交接票据已过期（age>2s）→ 首拍不再拿旧徽章顶替；但「确有紫箱目标」
            # 标记在 enter() 快照时已置位。
            q_loot_badge={"badge": dict(self._CHEST), "at": 900.0},
        )
        ctx.log = lambda m: logs.append(str(m))
        ctx.badge = lambda: dict(ctx._badge)
        ctx.perceive = lambda refresh=False: types.SimpleNamespace(door=ctx._door)
        return ctx

    @staticmethod
    def _stub_pickup(pol, found=False):
        class _MockPickup:
            def read(self, _frame):
                return {"found": found, "keys": [], "texts": []}
        pol._pickup = _MockPickup()

    @staticmethod
    def _base_cfg(**over):
        cfg = dict(
            chest_reposition_enabled=True,
            chest_reposition_max_steps=3,
            chest_reposition_retreat_sec=0.0,
            chest_reposition_side_sec=0.0,
            chest_post_pickup_wait_sec=0.0,
            chest_post_pickup_poll_sec=0.0,
            chest_min_open_total_sec=0.0,
            chest_stale_badge_sec=0.0,
            loot_max_sec=0.0,
            chest_cancel_esc_on_exit_enabled=True,
            chest_bag_delta_confirm_enabled=True,
            chest_esc_skip_if_pickup_panel_enabled=True,
            chest_blacklist_sec=0.0,
            chest_blacklist_px=0.0,
            loot_give_up_on_timeout_enabled=False,
        )
        cfg.update(over)
        return cfg

    def _run(self, ctx, lo, now):
        import tasks.states as ts  # noqa: F401  (保证状态类可解析)
        return lo.update(ctx)

    def test_policy_plan_sequence_retreat_then_sides(self):
        """纯策略：步骤序列 = 后撤 S → 侧 A → 侧 D；超限 exhausted。"""
        from core.interact import ChestRepositionPolicy
        rep = ChestRepositionPolicy(max_steps=3, retreat_sec=0.35, side_sec=0.2)
        self.assertEqual(rep.plan(), {"kind": "retreat", "key": "s", "sec": 0.35})
        rep.advance()
        self.assertEqual(rep.plan(), {"kind": "side", "key": "a", "sec": 0.2})
        rep.advance()
        self.assertEqual(rep.plan(), {"kind": "side", "key": "d", "sec": 0.2})
        rep.advance()
        self.assertTrue(rep.exhausted)
        self.assertIsNone(rep.plan())

    def test_retreat_recovers_prompt_then_presses_f(self):
        """后撤一步后徽章重现 → 退出重试链，按 F 开箱。"""
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        old = dict(config.INTERACT)
        config.INTERACT.update(self._base_cfg())
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                # 第 1 拍：无门/面板/徽章 → 后撤 S 一小步，留停重检
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.downs, ["s"], "第 1 步必须后撤 S")
                self.assertEqual(ctx.ups, ["s"])
                self.assertEqual(ctx.taps, [], "重试期间禁止按 F")
                # 第 2 拍：徽章重现 → 既有开箱链接管，按 F
                ctx._badge = dict(self._CHEST)
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_sidestep_recovers_prompt_after_retreat(self):
        """后撤仍无按钮 → 侧移微调；侧移后徽章重现 → 按 F。"""
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        old = dict(config.INTERACT)
        config.INTERACT.update(self._base_cfg())
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.downs, ["s"])
                # 第 2 拍：后撤无效 → 侧移（徽章票据中心偏左 → 先 A）
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.downs, ["s", "a"])
                # 第 3 拍：徽章重现 → 按 F
                ctx._badge = dict(self._CHEST)
                self.assertIsNone(lo.update(ctx))
                self.assertEqual(ctx.taps, ["f"])
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_exhausted_logs_chest_no_prompt_and_leaves_without_f(self):
        """3 步仍无按钮 → 记 chest_no_prompt 诊断、转下一目标；全程不按 F。"""
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        old = dict(config.INTERACT)
        config.INTERACT.update(self._base_cfg())
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                self.assertIsNone(lo.update(ctx))   # 后撤 S
                self.assertIsNone(lo.update(ctx))   # 侧移 A
                self.assertIsNone(lo.update(ctx))   # 侧移 D
                nxt = lo.update(ctx)                # 超限 → 诊断退出
            self.assertEqual(nxt, "Explore")
            self.assertEqual(ctx.taps, [], "超限放弃全程禁止按 F（禁止空按）")
            self.assertEqual(ctx.downs, ["s", "a", "d"])
            self.assertEqual(ctx.ups, ["s", "a", "d"])
            self.assertTrue(any("chest_no_prompt" in s for s in ctx.logs),
                            "超限必须落 chest_no_prompt 诊断日志")
            self.assertEqual(getattr(ctx, "_chest_no_prompt_count", 0), 1)
            self.assertGreater(pol._suppress_until, now[0],
                               "放弃后应 give_up 短时抑制，防 1s 内重入同一箱")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)

    def test_d006_off_keeps_legacy_immediate_exit(self):
        """D006：chest_reposition_enabled=False ⇒ 旧行为，无后撤/侧移，一拍交还 Explore。"""
        from unittest import mock
        import config
        import tasks.states as ts

        now = [1000.0]
        old = dict(config.INTERACT)
        config.INTERACT.update(self._base_cfg(chest_reposition_enabled=False))
        try:
            pol = I.InteractPolicy(pickup_poll=0.0, pickup_enabled=True, chest_cd=0.0)
            self._stub_pickup(pol)
            ctx = self._ctx(pol)
            with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]):
                lo = ts.Loot()
                lo.enter(ctx)
                nxt = lo.update(ctx)
            self.assertEqual(nxt, "Explore", "D006 关闭必须逐字节旧行为（立即退出）")
            self.assertEqual(ctx.downs, [], "旧行为不得发任何后撤/侧移")
            self.assertEqual(ctx.taps, [])
            self.assertFalse(any("chest_no_prompt" in s for s in ctx.logs))
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


class B87PanelBadgePriorChestTests(unittest.TestCase):
    """2026-12-31 b87：首按落在面板区 [F] 徽章且无前置世界开箱/OCR 面板时不得跳过留等。"""

    def test_first_chest_in_panel_box_waits_and_d006_restores_legacy(self):
        import types
        from unittest import mock
        import config
        import tasks.states as ts

        panel_badge = {"found": True, "score": 0.90, "center": (1582.0, 373.0)}
        gone = {"found": False, "score": 0.0, "center": None}
        old = dict(config.INTERACT)
        try:
            for req_prior, expect_seen in ((True, False), (False, True)):
                config.INTERACT.update({
                    "chest_panel_badge_confirm_enabled": True,
                    "chest_panel_badge_require_prior_chest_enabled": req_prior,
                    "chest_panel_badge_box": (1530, 330, 1625, 420),
                    "chest_post_pickup_wait_sec": 6.5,
                    "chest_min_open_total_sec": 10.0,
                    "chest_cancel_esc_on_exit_enabled": True,
                    "chest_bag_delta_confirm_enabled": False,
                })
                now = [1000.0]
                pol = I.InteractPolicy(pickup_poll=2.0, pickup_enabled=True,
                                       chest_cd=0.18, pickup_cd=0.3)
                pol.poll_pickup = lambda frame, now=None, interval=None: False
                pol._pickup_open = False
                pol._pickup_folded = False
                taps = []
                logs = []
                ctx = types.SimpleNamespace(
                    frame=types.SimpleNamespace(shape=(1080, 1920, 3), size=0),
                    inp=types.SimpleNamespace(key_tap=lambda k: taps.append(k),
                                              key_down=lambda *_: None,
                                              key_up=lambda *_: None),
                    log=lambda m: logs.append(str(m)),
                    perceive=lambda: types.SimpleNamespace(door={"present": False}),
                    badge=lambda: ctx._badge,
                    q_loot_badge=None,
                    backpack_peak=0,
                    quota=None,
                    _badge=panel_badge,
                    interact_policy=pol,
                )
                with mock.patch("tasks.states.time.time", side_effect=lambda: now[0]), \
                        mock.patch.dict(ts.READY, {"interact": True}, clear=False):
                    lo = ts.Loot()
                    lo.enter(ctx)
                    self.assertIsNone(lo.update(ctx))
                    self.assertEqual(lo._pickup_seen_after_chest, expect_seen)
                    now[0] = 1000.5
                    ctx._badge = gone
                    r1 = lo.update(ctx)
                    self.assertIsNone(r1)
                    now[0] = 1003.0
                    r2 = lo.update(ctx)
                    if req_prior:
                        self.assertIsNone(r2, "首按面板区且未见拾取面板必须留在 Loot 等开箱完成")
                    else:
                        self.assertEqual(r2, "Explore", "D006 关闭恢复旧短收尾退出")
        finally:
            config.INTERACT.clear()
            config.INTERACT.update(old)


if __name__ == "__main__":
    unittest.main(verbosity=2)
