# -*- coding: utf-8 -*-
"""★ P1：不可达靶拉黑（`core.nav.NavBrain`）。

需求源头（主人 2026-10-01 真机原话）：
    「……问题在于**卡在了一个房间的栅栏处**，不能只靠地图雷达，也要靠地图识别才行」

病（`logs/_f11.log` 12:04:44~12:06:25，≈100 秒同一个死循环）：
    开图 → `目标(1136,537)·room 距离 50px` → 朝目标前进 → `位移≈0（卡住或贴墙）`
    → 退回盲扫 → 盲扫走回同一处 → 看门狗 L1/L2/L3（**32 次**）→ 再开图 → **同一个靶**
靶中心在 (1081,607)~(1136,537) 之间游走（同一个暖棕房间块的 bbox 中心随块形状变），
距离恒在 50~76px，**从未进入 `arrive_px=45`**。`_done` 只在"已抵达"时追加
（`core/nav.py` 的 READ1），"卡住"从不拉黑 ⇒ 下一轮又选回同一个点。

⚠️ 为什么"只靠地图识别"救不了这个卡点（离线实测，见 `docs/p2_map_recognition_verdict.md`）：
   游戏地图**根本没画那根栅栏**（扫 80 组参数 × 32 帧，玩家→靶直线穿越的
   非可走像素恒为 0），真障碍是场景栏杆 + 楼层高差。
⇒ 本文件的断言全部围绕**行为证据**：不依赖障碍是否在地图上可见。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import nav as navmod  # noqa: E402


def _brain(**cfg):
    """建一个不带任何 IO 的 `NavBrain`（只测拉黑判据本身）。"""
    base = dict(open_wait=0.0, close_wait=0.0, view_wait=0.0)
    base.update(cfg)
    return navmod.NavBrain(base, log=None)


def _func_calls(rel, fn_name=None, cls_name=None):
    """AST：收集某个函数里**真的被调用**的名字（含 `self.x` / `mod.x` / `x`）。

    ★★ 为什么不用 `assertIn("new_round", seg)`（本班被变异测试抓到的真事）：
      **字符串存在性会被注释满足** —— 本项目注释里大量出现标识符
      （我在 `Prepare.enter` 的解释注释里就写了「所以单独开一个 `new_round()`」）
      ⇒ 把真调用删掉、只留注释，断言**照样全绿**（变异 P1-M8 / P3-M12 就是这样逃逸的）。
      ⚠️ 与项目已记录的教训同源：`tools/selftest.py` 里那条
         「替换成了 AST call-node + ordering checks」。
      这里走 AST：只认真实的 `Call` 节点，注释一律不算。
    """
    import ast as _ast
    path = os.path.join(ROOT, *rel.split("/"))
    src = open(path, encoding="utf-8").read()
    tree = _ast.parse(src)

    cls = None
    if cls_name:
        cls = next((n for n in _ast.walk(tree)
                    if isinstance(n, _ast.ClassDef) and n.name == cls_name), None)
        if cls is None:
            raise AssertionError("找不到类 %s" % cls_name)
    root = cls if cls is not None else tree
    fn = None
    if fn_name:
        fn = next((n for n in _ast.walk(root)
                   if isinstance(n, _ast.FunctionDef) and n.name == fn_name), None)
        if fn is None:
            raise AssertionError("找不到方法 %s" % fn_name)
    root = fn if fn is not None else root

    names = set()
    for node in _ast.walk(root):
        if not isinstance(node, _ast.Call):
            continue
        f = node.func
        if isinstance(f, _ast.Name):
            names.add(f.id)
        elif isinstance(f, _ast.Attribute):
            names.add(f.attr)
    return names


class BlockTargetTests(unittest.TestCase):
    """拉黑判据本身（纯逻辑，零 IO）。"""

    def test_block_then_is_blocked(self):
        b = _brain(fail_block_after=2)
        b.now = 100.0
        self.assertFalse(b.is_blocked((500, 500)), "初始不该有任何拉黑")
        self.assertTrue(b.block((500, 500)), "首次拉黑应报告「新增」")
        self.assertTrue(b.is_blocked((500, 500)), "刚拉黑的点必须被认出来")

    def test_block_radius_merges_adjacent_wander_steps(self):
        """★ 真机形状：靶中心在同一块内游走，**相邻两拍**最远相距 ≈89px。

        `logs/_f11.log` 12:04:44~12:06:25 的靶序列（逐对算距离）：
            (1136,537)→(1081,607) 89.0 ｜ (1081,607)→(1109,608) 28.0
            (1109,608)→(1104,599) 10.2 ｜ (1104,599)→(1109,609) 11.2
            (1109,609)→(1082,607) 27.0 ｜ … ｜ (1135,596)→(1128,603) 9.9
        容差 `fail_block_px=90` 要能把**相邻两步**并成"同一处"——
        否则连败会不断开新记录（名单被同一片区域灌满）。
        ⚠️ **极端两点**（(1081,607)↔(1082,472)，相距 135px）**不是**靠单条容差覆盖的，
           靠的是 `_fail_pts` 把连败过程中出现过的靶**一起**拉黑 —— 见下一条。
        """
        b = _brain(fail_block_after=2, fail_block_px=90.0)
        b.now = 100.0
        b.block((1136, 537))
        steps = [(1081, 607), (1109, 608), (1104, 599), (1109, 609), (1082, 607),
                 (1095, 608), (1081, 607), (1135, 596), (1128, 603)]
        for pt in steps:
            self.assertTrue(b.is_blocked(pt),
                            "相邻游走步 %s 应落在同一条拉黑覆盖里" % (pt,))

    def test_wiring_blocks_every_target_seen_during_the_streak(self):
        """★★★ 覆盖**极端两点**的真实机制：连败期间出现过的靶**全部**进名单。

        为什么必须这样（本判据能否生效的**第二道门**）：真机靶序列跨越 135px，
        单一容差 `fail_block_px=90` 覆盖不了两端 ⇒ 若只拉黑"最后一次的那个坐标"，
        下一轮选中序列另一端的靶时**不会命中拉黑**，100 秒空转原样复现。
        ⇒ 所以 `READ1` 里是 `for pt in self._fail_pts: self.block(pt)`，
          而不是 `self.block(tgt["center"])`。

        ⚠️ 用 AST 判"真的是个 for 循环 + 循环体里调 block"：
           字符串断言（`assertIn("for pt in self._fail_pts", seg)`）会被**注释**满足
           —— 变异 P1-M5 就试过这条路（它当时被另一条抓到了，但这条本身是薄的）。
        """
        import ast
        src = open(os.path.join(ROOT, "core", "nav.py"), encoding="utf-8").read()
        fn = next(n for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.FunctionDef) and n.name == "tick")

        loops = [n for n in ast.walk(fn)
                 if isinstance(n, ast.For)
                 and isinstance(n.iter, ast.Attribute)
                 and n.iter.attr == "_fail_pts"]
        self.assertTrue(loops,
                        "★ 必须**真的用 for 循环**遍历 `self._fail_pts`"
                        "（只拉最后一个 → 选中游走序列另一端时不会被挡住）")
        inside = {x.func.attr for loop in loops for x in ast.walk(loop)
                  if isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute)}
        self.assertIn("block", inside,
                      "遍历的循环体里必须真的调 `self.block(...)`；实际调用=%s"
                      % sorted(inside))

        appends = [n for n in ast.walk(fn)
                   if isinstance(n, ast.Call)
                   and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "append"
                   and isinstance(n.func.value, ast.Attribute)
                   and n.func.value.attr == "_fail_pts"]
        self.assertTrue(appends, "连败期间必须把每个靶真的 append 进 `_fail_pts`")

    def test_block_radius_does_not_swallow_far_rooms(self):
        """容差不能大到把**另一间房**也吞掉（那会退化成"整张图都没靶"）。"""
        b = _brain(fail_block_after=2, fail_block_px=90.0)
        b.now = 100.0
        b.block((1081, 607))
        self.assertFalse(b.is_blocked((1450, 300)),
                         "距离 ≈430px 的另一个房间不该被拉黑")

    def test_block_expires(self):
        """★ 拉黑是**有期限**的：`fail_block_sec` 到期必须重新可选。

        为什么重要：室内探索是**移动**的，同一片区域过一会儿可能就换了个入口
        （下楼/另一侧进）。永久拉黑会让人卡在"没有靶子、只剩盲扫"。
        """
        b = _brain(fail_block_after=2, fail_block_sec=90.0)
        b.now = 100.0
        b.block((500, 500))
        self.assertTrue(b.is_blocked((500, 500)))
        b.now = 100.0 + 89.9
        self.assertTrue(b.is_blocked((500, 500)), "还没到期 → 仍然拉黑")
        b.now = 100.0 + 90.1
        self.assertFalse(b.is_blocked((500, 500)), "到期 → 必须重新可选")

    def test_block_refreshes_same_spot(self):
        """重复拉黑同一处 → 刷新有效期，**不新增记录**（防名单被同一处灌满）。"""
        b = _brain(fail_block_after=2, fail_block_max=12)
        b.now = 100.0
        b.block((500, 500))
        b.now = 150.0
        b.block((520, 510))          # 距前者 ≈22px < 90 ⇒ 同一处
        self.assertEqual(len(b._blocked), 1, "同一处不该占两条：%r" % (b._blocked,))
        b.now = 200.0
        self.assertTrue(b.is_blocked((500, 500)), "刷新后应仍然有效")

    def test_block_list_is_bounded(self):
        """名单上限：满了丢最早过期的（防无限增长）。"""
        b = _brain(fail_block_after=2, fail_block_max=3, fail_block_px=10.0,
                   fail_block_sec=1000.0)
        b.now = 100.0
        for i in range(10):
            b.block((1000 * i, 1000))
        self.assertLessEqual(len(b._blocked), 3, "名单必须有上限：%r" % (b._blocked,))

    def test_disabled_switch_is_inert(self):
        """★★ D006 可回退：`fail_block_after=0` ⇒ 一条都不拉黑。"""
        b = _brain(fail_block_after=0)
        b.now = 100.0
        self.assertFalse(b.block((500, 500)), "关掉后 `block` 必须什么都不做")
        self.assertFalse(b.is_blocked((500, 500)))
        self.assertEqual(b._blocked, [], "关掉后不该留下任何记录")

    def test_new_round_clears_but_reset_keeps(self):
        """★★★ **最要紧的一条**：`new_round()` 清空，但 `reset()` **必须保留**。

        为什么（这次修的核心约束）：
          · `reset()` 被 `_Base._stall_reperceive`（看门狗 L3 重感知）调用，
            而 L3 恰恰就在本次要修的那个死循环**里面**触发（真机 100 秒里
            L1/L2/L3 共 **32 次**）。若在 `reset()` 里清拉黑 ⇒ **刚学到就忘**
            ⇒ 又选回同一个栏杆，100 秒空转原样复现。
          · `new_round()` 只在回大厅（新一局）时调 —— 那才该清。
        """
        b = _brain(fail_block_after=2, fail_block_sec=1000.0)
        b.now = 100.0
        b.block((500, 500))
        b.reset()
        b.now = 101.0
        self.assertTrue(b.is_blocked((500, 500)),
                        "★ `reset()`（看门狗 L3 会调）**不许**清掉拉黑名单")
        b.new_round()
        self.assertFalse(b.is_blocked((500, 500)),
                         "`new_round()`（回大厅 = 新一局）必须清空")


class PickTargetTests(unittest.TestCase):
    """`_pick_target` 必须**在两档里都**遵守拉黑，且不吃"允许重选"那个兜底。"""

    HERE = {"center": (1000, 500)}

    def _d(self, chests=(), rooms=()):
        return {"player": dict(self.HERE), "chests": list(chests),
                "rooms": [{"box": (x - 10, y - 10, x + 10, y + 10), "area": 5000}
                          for (x, y) in rooms]}

    def test_blocked_chest_is_skipped_for_the_other(self):
        b = _brain(fail_block_after=2, fail_block_px=50.0)
        b.now = 100.0
        b.block((1050, 500))                # 更近的那个（50px）被拉黑
        tgt = b._pick_target(self._d(chests=[{"center": (1050, 500)},
                                            {"center": (1200, 500)}]), self.HERE)
        self.assertIsNotNone(tgt)
        self.assertEqual(tgt["center"], (1200, 500),
                         "被拉黑的近靶必须跳过，选没拉黑的远靶")

    def test_blocked_does_not_fall_back_to_itself(self):
        """★★★ 本文件最关键的一条：**"允许重选"的兜底也不许把拉黑的选回来**。

        真机那 100 秒的空转正是这个形状：`_done` 里**没有**那个靶
        （因为它**从未抵达**），所以 `nearest(items, False)` 这条兜底会**原样**
        把它再选一次 —— 拉黑必须挡在**这一层**，否则改了等于没改。
        """
        b = _brain(fail_block_after=2, fail_block_px=50.0)
        b.now = 100.0
        b.block((1050, 500))
        tgt = b._pick_target(self._d(chests=[{"center": (1050, 500)}]), self.HERE)
        self.assertIsNone(tgt,
                          "唯一的靶被拉黑 ⇒ 必须返回 None（退回盲扫去别处），"
                          "不许吃「允许重选」的兜底把它再选回来")

    def test_all_blocked_returns_none_then_recovers_after_expiry(self):
        """全被拉黑 → None；到期后**必须恢复**（别永久废弃整张图）。"""
        b = _brain(fail_block_after=2, fail_block_px=50.0, fail_block_sec=60.0)
        b.now = 100.0
        b.block((1050, 500))
        b.block((1200, 500))
        d = self._d(chests=[{"center": (1050, 500)}, {"center": (1200, 500)}])
        self.assertIsNone(b._pick_target(d, self.HERE), "两个都拉黑 ⇒ None")
        b.now = 100.0 + 61.0
        self.assertIsNotNone(b._pick_target(d, self.HERE),
                             "拉黑到期 ⇒ 必须重新可选（否则整局再无靶子）")

    def test_rooms_are_also_blockable(self):
        """两档（chest / room）**都要**受拉黑约束 —— 真机卡住的那个就是 `room`。"""
        b = _brain(fail_block_after=2, fail_block_px=50.0)
        b.now = 100.0
        b.block((1100, 600))                # room 的 bbox 中心
        tgt = b._pick_target(self._d(rooms=[(1100, 600)]), self.HERE)
        self.assertIsNone(tgt, "被拉黑的暖棕房间也不能再被选中")

    def test_chest_still_preferred_over_room_when_both_free(self):
        """旧优先级**没被改坏**：有未被拉黑的箱子时仍然优先选箱子。"""
        b = _brain(fail_block_after=2)
        tgt = b._pick_target(self._d(chests=[{"center": (1400, 500)}],
                                     rooms=[(1050, 505)]), self.HERE)
        self.assertEqual(tgt["kind"], "chest", "箱子档优先级必须仍在房间之上")


class WiringTests(unittest.TestCase):
    """静态接线：判据真的挂在 `READ1` 上，且跨局复位真的被调用。"""

    def test_read1_blocks_after_two_zero_shift(self):
        """★ `READ1` 的"位移≈0"分支里必须**连着数**并触发拉黑。

        ⚠️ 全部走 AST（不用字符串）：变异测试证明本项目注释里大量出现标识符，
           字符串断言会被注释满足（见 `_func_calls` 的注释）。
        """
        calls = _func_calls("core/nav.py", "tick", "NavBrain")
        self.assertIn("block", calls, "到阈值必须**真的调用** `self.block(...)`")

        import ast
        src = open(os.path.join(ROOT, "core", "nav.py"), encoding="utf-8").read()
        fn = next(n for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.FunctionDef) and n.name == "tick")
        # ★ 只扫**真实的读写节点**（注释不算）
        names, block_line = set(), None
        for node in ast.walk(fn):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "block"):
                block_line = node.lineno
        self.assertIn("_fail_streak", names, "READ1 必须维护连续卡住计数")
        self.assertIn("fail_block_after", names,
                      "阈值必须来自 config 开关（可回退）")
        self.assertIn("_fail_pts", names, "连败期间必须把出现过的靶记下来")
        self.assertIsNotNone(block_line, "必须真的调用 `self.block(...)`")

        # ---- 结构断言：拉黑与「位移≈0」必须**在同一条 `if` 分支体内** ----
        # ⚠️ 不能只比行号先后：实现是"先拉黑、再打日志"（拉黑在 583、日志在 586）
        #    ⇒ 比先后会写出一个**方向错**的断言（本班实际踩到）。
        #    真正的约束是"两者同属那条判据的内层"，用 AST 的 `If` 体判最贴切。
        # ⚠️ `_finish` 的第二个实参是**格式化表达式**（`"位移≈0（…%s）" % which`），
        #    不是裸 `Constant` ⇒ 必须穿透 `BinOp` 找左侧的字符串常量（第二处踩到）。
        def _has_zero_text(node):
            for c in ast.walk(node):
                if isinstance(c, ast.Constant) and isinstance(c.value, str) \
                        and "位移≈0" in c.value:
                    return True
            return False

        def _callee(node):
            """取调用名（`f(...)` → "f"；`self.f(...)` → "f"）。"""
            if isinstance(node.func, ast.Name):
                return node.func.id
            if isinstance(node.func, ast.Attribute):
                return node.func.attr
            return None

        branch = None
        for node in ast.walk(fn):
            if not isinstance(node, ast.If):
                continue
            if not any(isinstance(c, ast.Constant) and c.value == 4.0
                       for c in ast.walk(node.test)):
                continue
            body_calls = [c for st in node.body for c in ast.walk(st)
                          if isinstance(c, ast.Call)]
            block_here = any(_callee(c) == "block" for c in body_calls)
            zero_here = any(_callee(c) in ("_finish", "_block_target", "log")
                            and any(_has_zero_text(a) for a in c.args)
                            for c in body_calls)
            if block_here and zero_here:
                branch = node
                break
        self.assertIsNotNone(
            branch,
            "★ 拉黑与「位移≈0」必须**同在** `if (dx*dx+dy*dy) < 4.0` 那条分支体内"
            "（拉黑若跑到分支外，正常行走也会被拉黑）")

    def test_pick_target_filters_blocked_without_fresh_fallback(self):
        """★ `_pick_target` 的 `usable()` 必须与 `fresh` **无关**（写进 docstring 的约束）。

        ⚠️ 用 AST 检查**真实的布尔表达式结构**：`usable(c) and (...)`。
           只查"字符串里有没有 is_blocked"会被注释满足。
        """
        import ast
        src = open(os.path.join(ROOT, "core", "nav.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_pick_target")

        # 找到那个 `pool = [...]`，检查它的第一个条件是不是对 usable(...) 的调用
        found = False
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "pool"
                            for t in node.targets)
                    and isinstance(node.value, ast.ListComp)):
                continue
            cond = node.value.generators[0].ifs[0]
            self.assertIsInstance(cond, ast.BoolOp, "pool 的条件应是 `and` 组合")
            left = cond.values[0]
            self.assertTrue(
                isinstance(left, ast.Call) and isinstance(left.func, ast.Name)
                and left.func.id == "usable",
                "★ `pool` 的第一个条件必须是 `usable(...)`（= 拉黑闸）——"
                "写在 `fresh` 条件**之外**，否则 `fresh=False` 的兜底重选会绕过它；"
                "实际=%s" % ast.dump(cond)[:200])
            found = True
        self.assertTrue(found, "没找到 `_pick_target` 里的 `pool = [...]` 赋值")
        self.assertIn("is_blocked", _func_calls("core/nav.py", "usable", None),
                      "`usable()` 内部必须真的查 `is_blocked`")

    def test_prepare_enter_calls_new_round(self):
        """★ 跨局复位：`Prepare.enter()` 必须**真的调用** `new_round()`。

        ⚠️ 用 AST 的 `Call` 节点判，不用字符串（见 `_func_calls` 的注释：
           变异 P1-M8 曾靠"注释里恰好有 `new_round()`"逃逸）。
        """
        calls = _func_calls("tasks/states.py", "enter", "Prepare")
        self.assertIn("new_round", calls,
                      "`Prepare.enter()`（回大厅 = 新一局）必须真的调 `new_round()`；"
                      "实际的调用集合=%s" % sorted(calls))

    def test_reset_does_not_clear_blocked(self):
        """★★ 反向断言：`NavBrain.reset()` **不许**清拉黑名单（见 `test_new_round_clears...`）。"""
        import ast
        src = open(os.path.join(ROOT, "core", "nav.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        cls = next(n for n in tree.body
                   if isinstance(n, ast.ClassDef) and n.name == "NavBrain")
        fn = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef) and n.name == "reset")
        # ★ 只扫**真实的赋值节点**（注释里写 `self._blocked = []` 不算）
        assigns = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Attribute):
                        assigns.add(t.attr)
        self.assertNotIn("_blocked", assigns,
                         "★ `reset()` 被看门狗 L3 调用（就在死循环里）⇒ 不许给 "
                         "`_blocked` 赋值；实际赋值的属性=%s" % sorted(assigns))

    def test_config_knobs_exist(self):
        """★ config 开关齐全，且**默认必须是开的**（否则等于没修）。"""
        import config
        for k in ("fail_block_after", "fail_block_px", "fail_block_sec",
                  "fail_block_max"):
            self.assertIn(k, config.NAV, "config.NAV 缺 %s" % k)
        self.assertGreaterEqual(config.NAV["fail_block_after"], 1,
                                "默认必须开（0 = 功能关闭 = 没修这个病）")
        self.assertGreater(config.NAV["fail_block_px"], 61.0,
                           "容差必须大于真机靶中心的游走幅度（≈61px），否则拉不掉")


class EndToEndTests(unittest.TestCase):
    """★★★ **端到端动态钉子**：真机室内帧 + 真 `NavBrain` 跑完整链路，
    验证"连续两次走不动 → 拉黑 → 不再选它"。

    为什么必须有一条动态的（前面全是纯逻辑/静态接线，各自都可能"改了但不生效"）：
      真机那 100 秒的形状是 `READ0→CALIB→READ1` 反复循环，每次都在 `READ1` 判
      「位移≈0」然后退回盲扫，**再开图又选回同一个靶**。本条把它整条复现出来：
        · 真机帧当 `ctx.frame`（`cold` 模式：每次开图都给**同一张**帧 ⇒ 内容零位移）；
        · 假 reader 的 `player` 钉死不动（真机实测 (1087,540) 恒不变）⇒ ΔP 恒 0；
        · 靶恒为真机日志里那个暖棕房间的中心。
      ⇒ 两条来源都为 0 ⇒ 必须判"位移≈0"→ 累计到 `fail_block_after` → 拉黑
        ⇒ 下一次 `_pick_target` **返回 None**（= 退回盲扫去别处），不再冲同一个点。
    """

    # `logs/_f11.log` 12:04:44~12:06:25 那 100 秒里反复出现的靶（同一暖棕房间块）
    TARGET = (1136, 537)
    PLAYER = (1087, 540)

    def _run(self, same_frame, fail_block_after=2):
        from core import capture
        a = capture.imread_true(os.path.join(ROOT, "logs", "_f11_frames",
                                             "frame_00158.png"))
        b = capture.imread_true(os.path.join(ROOT, "logs", "_f11_frames",
                                             "frame_00170.png"))
        for img in (a, b):
            self.assertIsNotNone(img, "夹具帧缺失（`logs/_f11_frames/`）")

        frames = [a, a, a] if same_frame else [a, b, b]
        step = {"n": 0}

        class _M:
            def __init__(self):
                self.calls = []

            def move(self, forward=1, run=False):
                self.calls.append(("move", forward))

            def stop(self):
                self.calls.append(("stop",))

            def turn_deg(self, d):
                self.calls.append(("turn", round(float(d), 3)))

        class _INP:
            def key_tap(self, k, **kw):
                pass

            def tap(self, x, y, **kw):
                pass

        class _C:
            def __init__(self):
                self.frames = frames
                self.frame = frames[0]
                self.motion = _M()
                self.inp = _INP()
                self.logs = []

            def grab(self):
                return self.frame

            def log(self, m):
                self.logs.append(m)

        class _R:
            def read(self, img):
                c.frame = c.frames[step["n"] % len(c.frames)]
                step["n"] += 1
                return {"found": True,
                        "player": {"center": EndToEndTests.PLAYER},
                        "chests": [],
                        "rooms": [{"box": (EndToEndTests.TARGET[0] - 30,
                                           EndToEndTests.TARGET[1] - 30,
                                           EndToEndTests.TARGET[0] + 30,
                                           EndToEndTests.TARGET[1] + 30),
                                   "area": 6000}]}

        c = _C()
        orig = navmod._READER
        navmod._READER = _R()
        try:
            brain = navmod.NavBrain(dict(open_wait=0.0, sample_min_gap=0.0,
                                         calib_move_ticks=2, walk_ticks=2,
                                         max_steps=3, arrive_px=45, turn_gain=1.0,
                                         view_wait=0.0, close_wait=0.0,
                                         shift_source="auto",
                                         fail_block_after=fail_block_after,
                                         fail_block_px=90.0,
                                         fail_block_sec=90.0),
                                    log=c.log)
            t = 1000.0
            for _ in range(80):
                brain.tick(c, t, self._act)
                t += 0.05
            return brain, c
        finally:
            navmod._READER = orig

    @staticmethod
    def _act(ctx, label, ready, fn, *a, **kw):
        """绕过闸门执行动作 + 照生产口径记 label（`note` 只从 label 进日志）。"""
        ctx.log(label)
        if fn is not None:
            fn(*a)
        return True

    def test_stuck_loop_blacklists_the_target_end_to_end(self):
        """★★★ 真机死循环的端到端复现：必须从"反复冲同一个靶"变成"拉黑它"。"""
        brain, c = self._run(same_frame=True)
        joined = " | ".join(c.logs)
        self.assertIn("位移≈0", joined,
                      "两次开图之间内容与 ΔP 都不动 ⇒ 必须判出卡住；日志=%s" % joined)
        self.assertIn("拉黑", joined,
                      "★ 连续走不到 ⇒ 必须拉黑这一片；日志=%s" % joined)
        self.assertTrue(brain.is_blocked(self.TARGET),
                        "真机那个靶必须在拉黑名单里：%r" % (brain._blocked,))
        # 关键：拉黑之后选靶必须**换地方**（全部被挡 ⇒ None，退回盲扫）
        tgt = brain._pick_target(
            {"player": {"center": self.PLAYER}, "chests": [],
             "rooms": [{"box": (self.TARGET[0] - 30, self.TARGET[1] - 30,
                                self.TARGET[0] + 30, self.TARGET[1] + 30),
                        "area": 6000}]},
            {"center": self.PLAYER})
        self.assertIsNone(tgt,
                          "★ 拉黑后不许再选回同一个靶（真机那 100 秒就是因为这个）")

    def test_switch_off_keeps_the_old_loop(self):
        """★★ 反向对照：`fail_block_after=0` ⇒ **一次都不拉黑**（D006 逐字节回退）。

        没有这条，上面那条可能是"状态恰好没走到"或"别的原因"造成的假绿；
        有了它，两份断言在同一份真机数据上互为对照，**唯一变量就是这个开关**。
        """
        brain, c = self._run(same_frame=True, fail_block_after=0)
        joined = " | ".join(c.logs)
        self.assertIn("位移≈0", joined, "关掉开关后仍会判出卡住（判据本身没被改坏）")
        self.assertNotIn("拉黑", joined, "★ 关掉开关后不许有任何拉黑：%s" % joined)
        self.assertEqual(brain._blocked, [], "关掉开关后名单必须是空的")
        tgt = brain._pick_target(
            {"player": {"center": self.PLAYER}, "chests": [],
             "rooms": [{"box": (self.TARGET[0] - 30, self.TARGET[1] - 30,
                                self.TARGET[0] + 30, self.TARGET[1] + 30),
                        "area": 6000}]},
            {"center": self.PLAYER})
        self.assertIsNotNone(tgt, "★ 关掉开关后必须回到旧行为：仍然选得到那个靶")

    def test_walking_target_is_not_blacklisted(self):
        """★★ 保护性对照：**内容真的在动**（室内正常行走）⇒ 一次都不许拉黑。

        这条防的是本判据最危险的失效方向：把"室内正常行走"（ΔP 恒 0 但内容在动）
        误判成"走不到"⇒ 把**能走到的靶**挨个拉黑 ⇒ 退化成"没有靶子、只剩盲扫"。
        （正是 `4e9adde` 修好的那个病，不能被这次改动带回来。）
        """
        brain, c = self._run(same_frame=False)
        joined = " | ".join(c.logs)
        self.assertNotIn("拉黑", joined,
                         "★ 内容在平移（真的在走）⇒ 绝不能拉黑任何靶；日志=%s" % joined)
        self.assertEqual(brain._blocked, [], "名单必须是空的：%r" % (brain._blocked,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
