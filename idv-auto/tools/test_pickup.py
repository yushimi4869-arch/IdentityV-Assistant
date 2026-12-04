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
    """★ 2026-10-03（主人"进室内后就别出门了"）：大门门禁的**三分语义**。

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
        """★★ 进楼后未撤离 ⇒ **不开**（主人的核心诉求：别出门）。"""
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
        """★ 室内门**不受门禁**（主人：室内部分空间的门要手动交互开）。"""
        pol = self._gate()
        pol.indoor, pol.evacuating = True, False
        d = pol.decide(dict(present=True, active=False, kind="indoor_shut",
                            kind_score=1.0), None, now=1000.0)
        self.assertTrue(d["act"], "室内门不该被门禁拦住：%s" % (d,))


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

    主人 2026-10-05：「只丢辞章那六个格子里的最低价值物品，道具栏不用动」。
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
        )
        config.INTERACT["chest_post_pickup_wait_sec"] = 2.5
        config.INTERACT["chest_post_pickup_poll_sec"] = 0.4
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
            config.INTERACT["chest_post_pickup_wait_sec"], config.INTERACT["chest_post_pickup_poll_sec"] = old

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
        self.assertIn("elif pol.should_engage(p.door, ctx.badge(), now):", src)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
