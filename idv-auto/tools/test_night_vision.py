# -*- coding: utf-8 -*-
"""★ P3：夜视仪（Alt）—— **进楼后自动开一次**（`core/nightvision.py`）。

需求源头（用户 2026-10-01 真机原话）：
    「……**而且夜视仪没有打开**」

离线复核的事实（本文件的背景）：**不是"没生效"，是整条链此前根本不存在** ——
全仓扫 `.py` 找夜视仪 / `alt`，只有三类命中，**没有一个在局内**：
    core/input.py:104   `IDV_KEYS["torch"] = "alt"`   ← 键位表（没人用）
    core/hud.py:1763    `class NightVisionReader`     ← 只读判据
    tools/selftest.py   `test_night_vision`           ← 只跑 `pngshots/` 样本
`logs/_f11.log` 里 `alt` / `夜视` **零命中**。

⇒ 本文件的断言分三层：
  ① 判据（`plan_enable`）：什么时候算"真的开了"，以及**归因保护**；
  ② 接线：`Explore.update` 真的调它、`Prepare.enter` 真的复位；
  ③ 端到端：假采集器 + 真亮度样本，证明"按了 alt → 验证通过 → 不再按第二次"。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import nightvision as nvmod  # noqa: E402

# 真机标定样本（**同机位同场景、只差夜视仪**，`core/hud.py::NightVision` 段的来源）
P2 = os.path.join(ROOT, "pngshots", "p2_indoor")
NV_OFF = os.path.join(P2, "nv_off.jpg")
NV_ON = os.path.join(P2, "nv_on.jpg")


def _true(path):
    """按生产口径读真彩图（Windows 中文路径必须走 imdecode）。"""
    from core import capture
    return capture.imread_true(path)


def _func_calls(rel, fn_name=None, cls_name=None):
    """AST：某个函数里**真的被调用**的名字（含 `self.x` / `mod.x` / `x`）。

    ★★ 为什么不用字符串断言（本班被变异测试抓到的真事）：
      `assertIn("entry_node_done", seg)` 会被**注释**满足 —— 本项目注释里大量出现
      标识符（`Explore.update` 里那段解释就写了 `entry_node_done`）
      ⇒ 把真代码改成 `_nv_indoor = True`、注释不动，断言**照样全绿**
      （变异 P3-M12 就是这样逃逸的）。
      ⚠️ 与项目已记录的教训同源：`tools/selftest.py` 那条
         「替换成了 AST call-node + ordering checks」。
    """
    import ast as _ast
    path = os.path.join(ROOT, *rel.split("/"))
    src = open(path, encoding="utf-8").read()
    tree = _ast.parse(src)

    root = tree
    if cls_name:
        root = next((n for n in _ast.walk(tree)
                     if isinstance(n, _ast.ClassDef) and n.name == cls_name), None)
        if root is None:
            raise AssertionError("找不到类 %s" % cls_name)
    if fn_name:
        root = next((n for n in _ast.walk(root)
                     if isinstance(n, _ast.FunctionDef) and n.name == fn_name), None)
        if root is None:
            raise AssertionError("找不到方法 %s" % fn_name)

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


def _calls_on(rel, fn_name, cls_name, mod_alias):
    """AST：`foo.bar(...)` 里 `foo` 为**指定别名**时的 `.bar` 名字集合。

    ★★ 为什么需要它（变异 P3-M8 逃逸的**真因**，查清楚了才改）：
      `Prepare.enter` 里**本来就有另一个** `reset_raid()` —— 嗅盒策略的
      `_sn.policy(...).reset_raid()`（项目原有代码）。所以
      「源码里出现过 `reset_raid`」这个判据**根本分不清是哪一个**：
      把夜视仪那两行删掉，嗅盒那行照样让断言全绿。
      ⇒ 判据必须精确到"**调用的对象是哪个模块的别名**"，用 AST 的
        `Call.func.value.id` 判（`_nvm.policy(...)` 的 value 是 `Name("_nvm")`）。
      ⚠️ 与项目已记录的教训同源：「回归全绿 ≠ 没缺陷，先问这条改动的断言在哪」。
    """
    import ast as _ast
    path = os.path.join(ROOT, *rel.split("/"))
    tree = _ast.parse(open(path, encoding="utf-8").read())
    cls = next(n for n in _ast.walk(tree)
               if isinstance(n, _ast.ClassDef) and n.name == cls_name)
    fn = next(n for n in _ast.walk(cls)
              if isinstance(n, _ast.FunctionDef) and n.name == fn_name)
    out = set()
    for node in _ast.walk(fn):
        if not isinstance(node, _ast.Call):
            continue
        f = node.func
        # 形如 `_nvm.policy(...)`：需要的内层调用名是 `policy`，
        # 但真正要钉的是"这条链的**终点**方法" —— 见 `_call_chain_on`
        if isinstance(f, _ast.Attribute) and isinstance(f.value, _ast.Name) \
                and f.value.id == mod_alias:
            out.add(f.attr)
    return out


def _call_chain_on(rel, fn_name, cls_name, mod_alias):
    """AST：`alias ... .method(...)` 的**完整调用链尾名**（含嵌套调用）。

    处理 `_nvm.policy(log=...).reset_raid()` 这类"先在模块上取单例、再调方法"的形状：
    递归下钻 `Call.func.value`，只要链上出现过 `Name(mod_alias)` 就认。
    """
    import ast as _ast
    path = os.path.join(ROOT, *rel.split("/"))
    tree = _ast.parse(open(path, encoding="utf-8").read())
    cls = next(n for n in _ast.walk(tree)
               if isinstance(n, _ast.ClassDef) and n.name == cls_name)
    fn = next(n for n in _ast.walk(cls)
              if isinstance(n, _ast.FunctionDef) and n.name == fn_name)

    def touches_alias(node):
        """这个表达式里用到 `mod_alias` 这个名字吗（穿透嵌套 Call）。"""
        for sub in _ast.walk(node):
            if isinstance(sub, _ast.Name) and sub.id == mod_alias:
                return True
        return False

    out = set()
    for node in _ast.walk(fn):
        if not isinstance(node, _ast.Call):
            continue
        f = node.func
        if isinstance(f, _ast.Attribute) and touches_alias(f.value):
            out.add(f.attr)
    return out


class PlanEnableTests(unittest.TestCase):
    """判据纯函数：**零副作用**，所以能逐条钉死。"""

    def test_on_when_ratio_clears_threshold(self):
        """★ 实测比值 ×1.303 ⇒ 必须判成功。"""
        ok, why = nvmod.plan_enable(True, False, False, 1.303, enabled=True,
                                    done=False, tries=0, max_try=3)
        self.assertTrue(ok, why)
        self.assertIn("1.303", why, "日志要带原始比值（便于复盘）：%s" % why)

    def test_threshold_is_hud_constant_not_a_new_number(self):
        """★ 阈值必须复用 `hud.NV_RATIO_ON`，**不许**在这里另写一个常数。"""
        from core import hud
        ok, why = nvmod.plan_enable(True, False, False, hud.NV_RATIO_ON - 0.001,
                                    enabled=True, done=False, tries=0, max_try=3)
        self.assertFalse(ok, "刚好差一点点也必须判失败（不许放宽）：%s" % why)
        ok2, _ = nvmod.plan_enable(True, False, False, hud.NV_RATIO_ON,
                                   enabled=True, done=False, tries=0, max_try=3)
        self.assertTrue(ok2, "达到阈值即算成功（≥ 而非 >，与 hud 口径一致）")

    def test_sniff_attribution_guard(self):
        """★★ 归因保护：采样窗口里**嗅盒状态变了** ⇒ 不下结论。

        为什么必须有（`tools/selftest.py:2577` 已记过这个坑）：**开嗅盒也让世界区变亮**
        （实测 ×1.14 ≥ `NV_RATIO_ON=1.12`）⇒ 只凭"变亮"会把嗅盒误判成夜视仪。
        本闸是**结构性**的，不是靠调阈值。
        """
        ok, why = nvmod.plan_enable(True, False, True, 1.5,
                                    enabled=True, done=False, tries=0, max_try=3)
        self.assertFalse(ok, "嗅盒在采样窗口里开了 ⇒ 亮度变化不能归因给 alt：%s" % why)
        self.assertIn("归因不清", why)
        # 反向：嗅盒状态没变（都关着 / 都开着）⇒ 正常判
        ok2, _ = nvmod.plan_enable(True, False, False, 1.5,
                                   enabled=True, done=False, tries=0, max_try=3)
        ok3, _ = nvmod.plan_enable(True, True, True, 1.5,
                                   enabled=True, done=False, tries=0, max_try=3)
        self.assertTrue(ok2 and ok3, "嗅盒状态前后一致 ⇒ 归因清楚，应正常判定")

    def test_unknown_ratio_is_not_a_pass(self):
        """★ 读数不可信（`ratio=None`）⇒ **不许**当成功（安全方向）。"""
        ok, why = nvmod.plan_enable(True, False, False, None,
                                    enabled=True, done=False, tries=0, max_try=3)
        self.assertFalse(ok, why)
        self.assertIn("不可信", why)

    def test_not_indoor_sends_nothing(self):
        """★ 没确认进楼 ⇒ 一个动作都不发（绝不在室外白开夜视仪）。"""
        ok, why = nvmod.plan_enable(False, False, False, 1.9,
                                    enabled=True, done=False, tries=0, max_try=3)
        self.assertFalse(ok, why)
        self.assertIn("室外", why)

    def test_done_blocks_second_press(self):
        """★ 用户指定「开一次就够」⇒ 已开过**绝不再按**（alt 是 toggle，按第二下会关掉）。"""
        ok, why = nvmod.plan_enable(True, False, False, 1.9,
                                    enabled=True, done=True, tries=0, max_try=3)
        self.assertFalse(ok, why)
        self.assertIn("已经开过", why)

    def test_max_try_is_bounded_and_gives_up_honestly(self):
        """★ 有界：试满 `max_try` 就**诚实停用**，绝不改成"假设它开了"。"""
        ok, why = nvmod.plan_enable(True, False, False, 1.0,
                                    enabled=True, done=False, tries=3, max_try=3)
        self.assertFalse(ok, why)
        self.assertIn("停用", why)
        self.assertNotIn("已打开", why, "★ 绝不能出现「已打开」这种伪报：%s" % why)

    def test_disabled_switch_is_inert(self):
        """★★ D006 可回退：`enabled=False` ⇒ 不碰。"""
        ok, why = nvmod.plan_enable(True, False, False, 9.9,
                                    enabled=False, done=False, tries=0, max_try=3)
        self.assertFalse(ok, why)
        self.assertIn("总闸", why)


class CalibrationIsRealTests(unittest.TestCase):
    """★★ 判据**建立在真机样本上**（不是自造的假数）：用 `pngshots/p2_indoor/` 标定。

    ⚠️ 缺样本必须 **fail 而不是 skip** —— 项目铁律：样本不在就等于这条判据没有证据，
       静默跳过会让"没样本"伪装成"全绿"。
    """

    def _pair(self):
        for p in (NV_OFF, NV_ON):
            self.assertTrue(os.path.exists(p),
                            "标定样本缺失：%s（夜视仪判据的证据链断了）" % p)
        return _true(NV_OFF), _true(NV_ON)

    def test_real_pair_clears_threshold(self):
        """★ 真样本对（只差夜视仪）必须过阈值 —— 这是阈值的**唯一**来源。"""
        from core import hud
        off, on = self._pair()
        r = hud.NightVisionReader()
        b = r.signal(off)[1]
        a = r.signal(on)[1]
        ratio = r.ratio(b, a)
        self.assertGreaterEqual(ratio, hud.NV_RATIO_ON,
                                "实测对必须过阈值（否则阈值定错了）：×%.3f" % ratio)
        self.assertEqual(r.compare(b, a), "on")
        ok, why = nvmod.plan_enable(True, False, False, ratio,
                                    enabled=True, done=False, tries=0, max_try=3)
        self.assertTrue(ok, "端到端：真样本对喂进 `plan_enable` 必须判成功：%s" % why)

    def test_reverse_pair_is_not_on(self):
        """★ 反向对照：**把"开"当基准、"关"当结果** ⇒ 必须**不**判成功。

        没有这条，上面那条可能是"`ratio` 恒 ≥ 阈值"造成的假绿。
        """
        from core import hud
        off, on = self._pair()
        r = hud.NightVisionReader()
        b = r.signal(on)[1]
        a = r.signal(off)[1]
        self.assertEqual(r.compare(b, a), "off", "反向必须是 off：×%.3f" % (a / b))
        ok, _ = nvmod.plan_enable(True, False, False, r.ratio(b, a),
                                  enabled=True, done=False, tries=0, max_try=3)
        self.assertFalse(ok, "反向（变暗）绝不能判成「打开了」")


class WiringTests(unittest.TestCase):
    """静态接线：东西真的挂上了，而且挂对了地方。"""

    def test_explore_calls_nv_tick_before_stall_watchdog(self):
        """★ `Explore.update` 必须调夜视仪，且**在看门狗之前**。

        为什么顺序重要：开夜视仪要连采 `2 × sample_n` 帧（≈0.5s **画面本来就不动**），
        若先跑 `stall_step` 会被误判成"卡死"而触发自救乱走（L1 退开半步 + 侧移 + 微转）。

        ★ 本条的"调用"用 AST 的 `Call` 节点判（字符串会被注释满足 —— 见 `_func_calls`）；
          "顺序"才用源码位置（`Call` 节点的行号比位置更稳，这里是同一段源码，都可靠）。
        """
        import ast
        calls = _func_calls("tasks/states.py", "update", "Explore")
        self.assertIn("_nv_tick", calls,
                      "`Explore.update` 必须真的调 `_nv_tick()`；实际的调用=%s"
                      % sorted(calls))
        self.assertIn("_nv_enabled", calls, "必须有总闸短路（可回退）")
        self.assertIn("stall_step", calls, "看门狗必须仍在（不能在改的时候弄丢）")

        # ---- 顺序：夜视仪 < 看门狗；夜视仪 > _prep_hold ----
        src = open(os.path.join(ROOT, "tasks", "states.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        cls = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.ClassDef) and n.name == "Explore")
        fn = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef) and n.name == "update")
        lines = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                f = node.func
                nm = f.id if isinstance(f, ast.Name) else (
                    f.attr if isinstance(f, ast.Attribute) else None)
                if nm in ("_nv_tick", "stall_step", "_nv_enabled"):
                    lines.setdefault(nm, node.lineno)
        self.assertLess(lines["_nv_tick"], lines["stall_step"],
                        "★ 夜视仪必须在 `stall_step` **之前**"
                        "（否则采样静止被误判成卡死）")
        self.assertLess(lines["_nv_enabled"], lines["_nv_tick"],
                        "总闸判断必须在真正 tick 之前（否则关掉也照样采样）")

    def test_indoor_signal_comes_from_entry_node_done(self):
        """★ `indoor` 判据必须**真的读** `ctx.entry_node_done`（= 唯一"已确认进楼"的信号）。

        为什么（同源优先）：`EntryNodeState._verify_tick` 对它的定义就是
        「门交互完成 **且** 开图已经**不是室外那张图**」—— 与用户说的"进楼"完全同义，
        且已有 48 号回归钉着。**不许**在这里另造一个 indoor 判据。

        ⚠️ 判据必须精确到"**给 `_nv_indoor` 赋值的那个表达式**" ——
           `Explore.update` 里本来就有**另一处** `entry_node_done`
           （行 ~1559 的路由分支 `and not getattr(ctx, "entry_node_done", False)`），
           「整个函数里出现过 `entry_node_done`」会被那一处满足
           （变异 P3-M12 逃逸的真因）。
        """
        import ast
        src = open(os.path.join(ROOT, "tasks", "states.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        cls = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.ClassDef) and n.name == "Explore")
        fn = next(n for n in ast.walk(cls)
                  if isinstance(n, ast.FunctionDef) and n.name == "update")

        # 找到所有给 `_nv_indoor` 赋值的语句（顶层 + 嵌套 if 体内）
        assigns = [a for a in ast.walk(fn)
                   if isinstance(a, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "_nv_indoor"
                           for t in a.targets)]
        self.assertTrue(assigns, "没找到 `_nv_indoor` 的赋值（接线被删了？）")

        # ① 必须**有条件**地用 `entry_node_done`（不能只保留 `_nv_indoor = True`）
        reads_entry = False
        for a in assigns:
            names = {n.value for n in ast.walk(a.value)
                     if isinstance(n, ast.Constant) and isinstance(n.value, str)}
            names |= {n.attr for n in ast.walk(a.value)
                      if isinstance(n, ast.Attribute)}
            if "entry_node_done" in names:
                reads_entry = True
        self.assertTrue(
            reads_entry,
            "★ `_nv_indoor` 必须**真的读** `ctx.entry_node_done`，"
            "不许直接写死 `_nv_indoor = True`（= 与进楼语义脱钩，室外也会开）；"
            "实际赋值=%s" % [ast.dump(a.value)[:80] for a in assigns])

        # ② 交互项：真正的 tick 调用必须**传** `_nv_indoor`（不是传 True/省略）
        tick_args = [c for c in ast.walk(fn)
                     if isinstance(c, ast.Call)
                     and (getattr(c.func, "id", None) == "_nv_tick"
                          or getattr(c.func, "attr", None) == "_nv_tick")]
        self.assertTrue(tick_args, "没找到 `_nv_tick(...)` 调用")
        passed = set()
        for c in tick_args:
            for a in c.args:
                if isinstance(a, ast.Name):
                    passed.add(a.id)
        self.assertIn("_nv_indoor", passed,
                      "★ `_nv_tick(...)` 必须把 `_nv_indoor` **传进去**"
                      "（传 `True` 或省略 = `plan_enable` 的进楼闸形同虚设）；"
                      "实际实参=%s" % sorted(passed))

    def test_prepare_enter_resets_raid(self):
        """★★ 跨局复位：不回退会出的错 = **第二局永远不会开夜视仪**。

        `done` 是"本局已开"的记忆，如果不在回大厅时清掉，第二局它还是 True。
        根因与 `ctx.loadout_armed` 同类（那一个是"一局按了两次 4"，
        这一个是"第二局一次都不按"）。
        ⚠️ 判据必须精确到"**是nightvision 那个模块的** `reset_raid`" ——
           `Prepare.enter` 里本来就有另一个 `reset_raid()`
           （嗅盒策略的 `_sn.policy(...).reset_raid()`），
           「源码里出现过 `reset_raid`」根本分不清是哪一个（变异 P3-M8 逃逸的真因）。
        """
        calls = _call_chain_on("tasks/states.py", "enter", "Prepare", "_nvm")
        self.assertIn("reset_raid", calls,
                      "`Prepare.enter()` 必须真的调**夜视仪的** `reset_raid()`；"
                      "`_nvm.*` 链上的调用=%s" % sorted(calls))

    def test_ready_gate_exists(self):
        """★ `READY["night_vision"]` 必须在，且默认 True（= 标定过，可以发）。"""
        from tasks.states import READY
        self.assertIn("night_vision", READY, "缺 READY 闸 → `act` 会拦下按键")
        self.assertTrue(READY["night_vision"], "闸默认必须是开的（否则等于没修）")

    def test_key_and_semantics_are_the_calibrated_ones(self):
        """★ 键位必须是 `alt`，且三处口径一致（键位表 / hud 槽注释 / sniff 常量）。"""
        import config
        from core import input as inpmod
        self.assertEqual(config.NIGHT_VISION["key"], "alt")
        self.assertEqual(inpmod.IDV_KEYS.get("torch"), "alt",
                         "`core/input.py` 的键位表必须仍是 alt")
        self.assertIn(inpmod.SCANCODE.get("alt"), (56,), "扫描码必须是 alt(56)")

    def test_modules_agree_alt_is_night_vision(self):
        """★ 语义一致：`hud` 的槽位注释与本模块的键位是同一个东西（防被误当"照明"）。"""
        from core import sniff
        self.assertNotIn("alt", sniff.SNIFF_SLOTS,
                         "★ alt 是夜视仪，**不是**嗅盒槽（123 才是嗅盒）")


class EndToEndTests(unittest.TestCase):
    """端到端：假采集器喂**真机样本帧**，跑完整条"采样→按键→验证"。"""

    class _Cap:
        """假采集器：`grab()` 按当前模式返回真机帧（off / on）。"""

        def __init__(self, off, on):
            self.off, self.on = off, on
            self.mode = "off"
            self.quarantined = False
            self.n = 0

        def grab(self):
            self.n += 1
            return self.on if self.mode == "on" else self.off

    class _Inp:
        def __init__(self, cap):
            self.cap = cap
            self.taps = []

        def key_tap(self, k, **kw):
            self.taps.append(k)
            if k == "alt":
                # 模拟游戏：按一下 alt → 世界变亮（真实的 toggle 语义）
                self.cap.mode = "on" if self.cap.mode == "off" else "off"

        def tap(self, x, y, **kw):
            pass

    def _mk(self, enabled=True):
        off, on = _true(NV_OFF), _true(NV_ON)
        cap = self._Cap(off, on)
        inp = self._Inp(cap)

        class _Ctx:
            def __init__(self):
                self.cap = cap
                self.inp = inp
                self.frame = off
                self.logs = []

            def grab(self):
                self.frame = cap.grab()
                return self.frame

            def log(self, m):
                self.logs.append(m)

        return _Ctx(), cap, inp

    @staticmethod
    def _act(ctx, label, ready, fn, *a, **kw):
        """绕过闸门执行动作（同时照生产口径记 label，便于断言）。"""
        ctx.log(label)
        if fn is not None:
            fn(*a)
        return True

    def test_end_to_end_opens_once_and_verifies(self):
        """★★ 端到端：进楼 → 按一次 alt → **验到真的开了** → 之后**再也不按**。"""
        ctx, cap, inp = self._mk()
        p = nvmod.NightVisionPolicy(enabled=True, settle=0.0, sample_n=2,
                                    max_try=3, retry_sec=0.0, log=ctx.log)
        handled, _ = p.tick(ctx, 1000.0, self._act, indoor=True)
        self.assertTrue(handled, "按了 alt 的那一拍必须占用（调用方让出）")
        self.assertTrue(p.done, "真样本对必须验到「已打开」：%s" % p.why)
        self.assertEqual(inp.taps, ["alt"], "必须按且只按一次 alt：%r" % inp.taps)
        # 之后：无论调用多少次，都不许再按（alt 是 toggle，第二下会关掉）
        for t in (1001.0, 1002.0, 1003.0):
            h, _ = p.tick(ctx, t, self._act, indoor=True)
            self.assertFalse(h, "已开过 ⇒ 不许再占用画面：t=%s" % t)
        self.assertEqual(inp.taps, ["alt"], "★ 后续绝不能再按：%r" % inp.taps)

    def test_end_to_end_does_not_press_when_outdoor(self):
        """★ 没进楼时**一个动作都不发**（室外开夜视仪没意义，还会污染亮度读数）。"""
        ctx, cap, inp = self._mk()
        p = nvmod.NightVisionPolicy(enabled=True, settle=0.0, sample_n=2,
                                    max_try=3, retry_sec=0.0, log=ctx.log)
        for t in (1000.0, 1001.0, 1002.0):
            h, _ = p.tick(ctx, t, self._act, indoor=False)
            self.assertFalse(h, "还没进楼 ⇒ 不该发动作")
        self.assertEqual(inp.taps, [], "★ 室外一步都不许发：%r" % inp.taps)

    def test_end_to_end_disabled_switch_presses_nothing(self):
        """★ D006 可回退：`enabled=False` ⇒ 一次都不按。"""
        ctx, cap, inp = self._mk()
        p = nvmod.NightVisionPolicy(enabled=False, settle=0.0, sample_n=2,
                                    max_try=3, retry_sec=0.0, log=ctx.log)
        for t in (1000.0, 1001.0):
            h, _ = p.tick(ctx, t, self._act, indoor=True)
            self.assertFalse(h)
        self.assertEqual(inp.taps, [], "关掉总闸后一个动作都不许发：%r" % inp.taps)

    def test_failed_verification_is_bounded_and_not_reported_as_success(self):
        """★★ 按了 alt 但**画面没变**（游戏不吃这个键 / 被别的东西挡着）⇒
        **有界重试、诚实失败**，绝不把 `done` 置成 True。

        这条防的是最坏的一种伪报：`done=True` 会让整局都不再尝试，
        而用户看到的仍是"夜视仪没打开"。
        """
        off, _on = _true(NV_OFF), _true(NV_ON)
        cap = self._Cap(off, off)          # 永远返回 off 帧 ⇒ 按 alt 后亮度不变

        class _Inp2:
            def __init__(self):
                self.taps = []

            def key_tap(self, k, **kw):
                self.taps.append(k)        # 按了，但**画面不变**（模拟没生效）

            def tap(self, x, y, **kw):
                pass

        inp = _Inp2()

        class _Ctx:
            def __init__(self):
                self.cap = cap
                self.inp = inp
                self.frame = off
                self.logs = []

            def grab(self):
                self.frame = cap.grab()
                return self.frame

            def log(self, m):
                self.logs.append(m)

        ctx = _Ctx()
        p = nvmod.NightVisionPolicy(enabled=True, settle=0.0, sample_n=2,
                                    max_try=2, retry_sec=0.0, log=ctx.log)
        for t in (1000.0, 1005.0, 1010.0, 1015.0):
            p.tick(ctx, t, self._act, indoor=True)
        self.assertFalse(p.done, "★ 没验到就绝不许置 done（伪报比失败更糟）")
        self.assertLessEqual(len(inp.taps), 2,
                             "★ 必须有界：试满 max_try 就停，不能无限按：%r" % inp.taps)
        self.assertTrue(any("停用" in m for m in ctx.logs),
                        "用尽重试后必须诚实记一笔：%r" % ctx.logs)

    def test_reset_raid_allows_next_round(self):
        """★★ 下一局必须重新开（不回退 = 第二局永远不开）。"""
        ctx, cap, inp = self._mk()
        p = nvmod.NightVisionPolicy(enabled=True, settle=0.0, sample_n=2,
                                    max_try=3, retry_sec=0.0, log=ctx.log)
        p.tick(ctx, 1000.0, self._act, indoor=True)
        self.assertTrue(p.done)
        cap.mode = "off"                      # 下一局：夜视仪又关着
        p.reset_raid()
        self.assertFalse(p.done, "回大厅必须复位")
        self.assertEqual(p.tries, 0, "重试计数也要复位")
        h, _ = p.tick(ctx, 2000.0, self._act, indoor=True)
        self.assertTrue(h, "第二局必须重新开一次")
        self.assertTrue(p.done)
        self.assertEqual(inp.taps, ["alt", "alt"], "两局各按一次：%r" % inp.taps)

    def test_quarantined_capture_sends_nothing(self):
        """★ 采集被隔离（旧帧不可信）⇒ 不发动作（同 `_verify_tick` 的口径）。"""
        ctx, cap, inp = self._mk()
        cap.quarantined = True
        p = nvmod.NightVisionPolicy(enabled=True, settle=0.0, sample_n=2,
                                    max_try=3, retry_sec=0.0, log=ctx.log)
        h, _ = p.tick(ctx, 1000.0, self._act, indoor=True)
        self.assertFalse(h)
        self.assertEqual(inp.taps, [], "采集隔离时不许发动作：%r" % inp.taps)


if __name__ == "__main__":
    unittest.main(verbosity=2)
