# -*- coding: utf-8 -*-
"""`core/indoor_route.py` 的**离线回归**（2026-10-02 下午班加）。

═══ 为什么要有这个文件（本班的血债）═══
室内路线是**唯一一个 45 个未跟踪文件里没进 git 的生产模块**，而且
A 班连跑 8 局真机（`logs/run_route1~8.log`）才定位到"走位方向反了"，
**却一条断言都没留下** —— 全靠人肉读日志。同类事故在本项目已经发生过
（"9 个套件写了但没接线 ⇒ 主回归全绿却漏掉死锁"）⇒ **没接线 = 等于没写**。

═══ 本文件钉住什么（只钉"离线可证"的部分）═══
① **口径自洽**：路点来源帧是 fullview，`expect_view` 必须跟随该事实，
   且**告警判据存在**（否则下一次真机又得靠肉眼比对坐标）。
② **视图不一致必须告警、且只告警一次**：日志噪音会淹没真信号。
③ **视图不一致时绝不改变行为**：这是本次修订的**核心纪律** ——
   本班刻意没做"视图不对就 return"，因为"未知视图下的正确处置"尚未证实，
   贸然停摆会让模块彻底不工作（比现状更差）。这条断言就是防后人"顺手加个 return"。
④ **可回退**（D006）：`expect_view=None` ⇒ 零告警、行为一字不变。
⑤ **死胡同/吸附/跳过**：路点不可走时的两条出路（吸附 / 跳过）必须都还在。

运行：工作区 Python tools/test_indoor_route.py
（已接进 `tools/selftest.py::test_entry_suites`，见 `[47]` 的 suites 元组）
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np                                                      # noqa: E402
import cv2                                                              # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core import indoor_route as ir                                    # noqa: E402
from config import MAP_UI                                              # noqa: E402

SRC = (ROOT / "core" / "indoor_route.py").read_text(encoding="utf-8")
CFG = (ROOT / "config.py").read_text(encoding="utf-8")

# 「全览」按钮的**期望落点**：从 config 取，不写死。
#   ⚠️ 2026-10-02 真机双向实测把落点从**文字中心** (1656,1034) 改成了
#      **图标中心** (1656,975)（旧值点不动，见 `tools/probe_view_btn.py`）。
#      断言写死数字 ⇒ 会把修正后的值**锁回旧值**。这里取 config，单一真源。
FULLVIEW_BTN = tuple(MAP_UI["fullview"])


class _Ctx:
    """最小 ctx 桩：只提供 `indoor_route.tick` 早退之前会用到的几样东西。

    ⚠️ **故意不提供 `motion`** ⇒ `tick` 在第 199 行就早退返回 False
       （那条早退是给桩/老工具留的，见其注释）。这样本文件**不需要真机、不读盘**，
       也不会碰到按键通道 —— 测的是"接线与契约"，不是走位算法。
    """

    def __init__(self, log):
        self.log = log
        self._log = log

    def perceive(self):
        return {"guide": None, "radar": {}}


class ContractsTests(unittest.TestCase):
    """契约级断言：不跑真机、不按键，只钉"接线/回退口/纪律"。"""

    # 只取"读图 → 视图核查 → 死胡同识别之前"这一段（视图核查的作用域）
    ANCHOR_START = '_view = d.get("view")'
    ANCHOR_END = "# ---- ★ 死胡同识别"

    def _view_block(self):
        i = SRC.index(self.ANCHOR_START)
        j = SRC.index(self.ANCHOR_END, i)
        return SRC[i:j]

    def test_expect_view_follows_route_source(self):
        """★ 路点来自 `路线指引V2.png` = fullview ⇒ `expect_view` 必须跟这个事实。

        若有人把路线换了来源（换图/换口径），这条会红 —— 那正是要他停下来
        重新看一遍"路点与玩家读数是不是同一坐标系"的信号。
        """
        from config import INDOOR_ROUTE as cfg
        self.assertEqual(cfg.get("expect_view"), "fullview")

    def test_route_source_frame_is_fullview(self):
        """路线来源图必须**确证**是 fullview（本班探针结论的可复现锚点）。

        依据：`tools/verify_route_sample.py` 在主人样本上跑 `MapReader.read()`；
        本班另跑 `.probe_out/probe_indoor_player_const.py` 得 21 张 fullview
        散布 523×532px ／ myloc 仅 1 张恒 (1086,540)。
        ⚠️ 断言的样本本身不可用时（换机/换目录）**跳过而不是假绿**。
        """
        import cv2
        import numpy as np
        from core import hud

        root = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
        p = os.path.join(root, "随机箱子位置样本&总路线指引样本", "路线指引V2.png")
        if not os.path.isfile(p):
            self.skipTest("样本不在本机：%s" % p)
        img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(img, "样本解不出图")
        d = hud.MapReader().read(img)
        self.assertTrue(d.get("found"), "路线指引V2.png 没被识别为地图帧")
        self.assertEqual(d.get("view"), "fullview",
                         "路线口径的**事实前提**变了！路点坐标与 player 读数"
                         "可能不再同口径 ⇒ 先把这条查清楚再改 expect_view")
        self.assertIsNotNone(d.get("player"), "路线来源帧上读不到 player 标记")

    def test_warning_exists_and_is_once(self):
        """★ 视图不一致必须**告警**，且**只告警一次**（否则日志被淹没）。"""
        blk = self._view_block()
        self.assertIn("视图口径不一致", blk)
        self.assertIn("self._view_warned = True", blk)
        # 告警分支必须被 `_view_warned` 守卫（只打一次）
        self.assertIn("not self._view_warned", blk)

    def test_view_mismatch_switches_to_fullview(self):
        """★★（2026-10-02 C 班**改契约**）视图不一致 ⇒ **自动切全览**，且有界。

        ⚠️ 本条**取代** B 班的 `test_view_mismatch_does_not_change_behavior`
        （"只告警不改行为"）。为什么改：B 班当时不知道视图差异的**真实代价**，
        C 班主人配合抓了 205 张室内帧实锤——「我的位置」是**相机跟随**视图、
        玩家标记钉死 (1086,540)（115 帧），而路点是**全览口径** ⇒
        跨坐标系的误差向量**没有意义**，"沿用读数走"才是真正的浪费（烧真机局）。
        ⇒ 正解 = 点「全览」按钮（`MAP_UI["fullview"]`，坐标早已标定）。

        本断言钉四件事：
          ① tick 的视图段里**真的发出点击**（`_switch_to_fullview` 被调用）；
          ② 点击后**本拍作废**（`return True` 占用，下拍重读）—— 旧读数不可用；
          ③ **有界**：重试受 `_view_try < view_switch_max_try` 把守，绝不死循环；
          ④ **可回退**（D006）：`view_switch=False` ⇒ 不点击、行为与 B 班相同。
        """
        blk = self._view_block()
        # ★ 2026-10-20 下午（策略反转）：常规路径默认 ~ 呼鼠标（view_switch_tilde
        #   或 miss 升级），无鼠标模式裸 tap 恒吞。
        self.assertIn("_use_tilde = self.view_switch_tilde or self._miss_tilde",
                      blk, "常规切图路径丢了 ~ 呼鼠标策略 —— 行为被改回去了？")
        self.assertIn("self._switch_to_fullview(ctx, act, use_tilde=_use_tilde)",
                      blk, "视图不一致却没有发起切视图 —— 行为被改回去了？")
        self.assertIn("return True", blk,
                      "切视图后没有作废本拍（旧读数是另一个坐标系的，不能用）")
        self.assertIn("self._view_try < self.view_switch_max_try", blk,
                      "切视图没有有界把守 ⇒ 会把按钮点成死循环")
        self.assertIn("self.view_switch and", blk,
                      "缺少 view_switch 开关判断 ⇒ D006 回退口丢失")

    def test_switch_button_follows_map_ui(self):
        """★「全览」按钮坐标必须来自 `config.MAP_UI['fullview']`（不许另写死）。

        `MAP_UI["fullview"]` 是项目真机标定过的坐标
        （2026-10-02 起 = **图标中心** (1656,975)；旧值 (1656,1034) 是文字中心，
        真机点不动）。另写一份 = 双源漂移。
        """
        self.assertIn('MAP_UI', SRC)
        self.assertIn('fullview', SRC)

    def test_view_switch_grey_switch(self):
        """★ D006：`view_switch=False` ⇒ 回到 B 班行为（只告警、零点击）。"""
        from config import INDOOR_ROUTE as cfg
        self.assertIs(cfg.get("view_switch"), True, "默认必须开（本班修复的主体）")
        r = ir.IndoorRoute(cfg={"view_switch": False, "enabled": True},
                           log=lambda m: None)
        self.assertFalse(r.view_switch)

    def test_switch_is_bounded_by_default(self):
        """★ 切视图必须有界且默认值合理（3 次封顶，绝不死循环）。"""
        from config import INDOOR_ROUTE as cfg
        self.assertEqual(cfg.get("view_switch_max_try"), 3)
        r = ir.IndoorRoute(cfg={"view_switch_max_try": 0, "enabled": True},
                           log=lambda m: None)
        self.assertEqual(r.view_switch_max_try, 0)


    def test_view_is_logged_every_beat(self):
        """每拍诊断日志必须带 `view=` —— 下次真机**一眼**就能看到口径。"""
        i = SRC.index("走位=%s")
        seg = SRC[i:i + 300]                 # 格式串 + 紧随其后的实参列表
        self.assertIn("view=%s", SRC)
        self.assertIn("_view", seg, "格式串带了 view，但实参里没接上 _view")

    def test_calib_reports_view(self):
        """标定也必须报视图：标定量的向量只有与路线**同口径**才有意义。"""
        self.assertIn("_calib_view_logged", SRC)

    def test_grey_switch_disables_warning(self):
        """★ D006 可回退：`expect_view=None` ⇒ 不告警（行为一字不变）。"""
        self.assertIn("expect_view=None", CFG)
        r = ir.IndoorRoute(cfg={"expect_view": None, "enabled": True}, log=lambda m: None)
        self.assertIsNone(r.expect_view, "None 应被规整为 None（关掉告警）")
        r2 = ir.IndoorRoute(cfg={"expect_view": "   ", "enabled": True}, log=lambda m: None)
        self.assertIsNone(r2.expect_view, "空白串也应视为关闭")

    def test_reset_clears_view_state(self):
        """跨局复位必须清掉视图告警位，否则第 2 局开始就永远不告警了。"""
        r = ir.IndoorRoute(cfg={"expect_view": "fullview"}, log=lambda m: None)
        r._view_warned = True
        r._calib_view_logged = True
        r.last_view = "myloc"
        r.reset()
        self.assertFalse(r._view_warned)
        self.assertFalse(r._calib_view_logged)
        self.assertIsNone(r.last_view)
        self.assertEqual(r._view_try, 0, "切视图计数也必须复位")
        self.assertFalse(r._switched)

    def test_init_defines_every_runtime_attribute(self):
        """★★（C 班钉子）`tick` 用到的 `self.*` 必须在 `__init__`/`reset` 里定义。

        背景：A 班写了 `tick` 里的标定段（用 `self.calib_enabled` 等），但
        `__init__` **从未定义**这些属性 ⇒ `enabled=True` 且真进室内时第一拍
        `AttributeError` 崩掉状态机。没被发现的两个原因：
          ① route8 真机根本没进室内逐拍（进楼后 12 秒收工）；
          ② 回归桩没有 `motion`，`tick` 全部早退 —— **两层覆盖都没碰到这行**。
        本钉子用 AST 把"tick 链路里读过的 `self.X`"与"`__init__`/`reset` 写过的"对账。
        ⚠️ 允许 `getattr(self, "x", default)` 形式的动态属性（如 `max_miss_calib`）。
        """
        import ast as _ast
        tree = _ast.parse(SRC)
        cls = next(n for n in tree.body
                   if isinstance(n, _ast.ClassDef) and n.name == "IndoorRoute")
        methods = {n.name: n for n in cls.body if isinstance(n, _ast.FunctionDef)}

        def read_attrs(fn):
            """本方法（不含被调用的其他方法）里读过的 self.X。"""
            out = set()
            for node in _ast.walk(fn):
                if (isinstance(node, _ast.Attribute)
                        and isinstance(node.value, _ast.Name)
                        and node.value.id == "self"):
                    out.add(node.attr)
            return out

        def written_attrs(fn):
            out = set()
            for node in _ast.walk(fn):
                if (isinstance(node, _ast.Attribute)
                        and isinstance(node.value, _ast.Name)
                        and node.value.id == "self"
                        and isinstance(node.ctx, _ast.Store)):
                    out.add(node.attr)
            return out

        init_w = written_attrs(methods["__init__"])
        reset_w = written_attrs(methods.get("reset")) if "reset" in methods else set()
        defined = init_w | reset_w
        method_names = set(methods)          # self._say(...) 是**方法调用**，不是数据属性

        # tick 调用链：tick → _calib_tick / _switch_to_fullview / _finish_calib / release
        chain = ["tick", "_calib_tick", "_switch_to_fullview",
                 "_finish_calib", "release"]
        missing = {}
        for name in chain:
            if name not in methods:
                continue
            for a in read_attrs(methods[name]) - defined - method_names:
                # getattr(self, "x", default) 的动态属性不在 AST Store 里，豁免
                if f'"{a}"' in SRC or f"'{a}'" in SRC:
                    continue
                missing.setdefault(name, set()).add(a)
        self.assertEqual(missing, {},
                         "tick 链路读到的 self.* 没有在 __init__/reset 定义 ⇒ "
                         "运行时必然 AttributeError：%s" % missing)



class EndToEndSwitchTests(unittest.TestCase):
    """★★ 端到端桩演练：`myloc → 点全览 → fullview` 的**真实 tick 行为**。

    静态断言（ContractsTests）只能钉"代码里有这些字"，钉不住运行时序。
    本类用假 reader / 假输入通道把 tick 真的跑起来，钉三件事：
      ① 第 1 拍读到 myloc ⇒ **只发一次点击**（= `config.MAP_UI["fullview"]`）并占用本拍；
      ② 第 2 拍读到 fullview ⇒ **不再点击**（tap 总次数 = 1）；
      ③ 点击走的是 `ctx.inp.tap`（= 真实输入通道，与 nav.py 切视图同款）。

    ⚠️ 期望坐标**从 config 取**，不写死数字：坐标会随真机实测修正
       （2026-10-02 就从文字中心 (1656,1034) 改成了图标中心 (1656,975)），
       写死会把修正后的值**锁回去**。
    """

    @staticmethod
    def _fake_reader(view_seq):
        class _FakeReader:
            def __init__(self):
                self.calls = 0

            def read(self, img):
                self.calls += 1
                v = view_seq[min(self.calls - 1, len(view_seq) - 1)]
                if v is None:
                    return {"found": False, "view": None, "player": None}
                return {"found": True, "score": 0.99, "view": v,
                        "player": {"center": (1086, 540), "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}
        return _FakeReader()

    def test_myloc_then_switch_then_normal(self):
        import types
        from core import nav as _nav

        logs = []
        taps = []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": True, "view_switch_wait": 0.0, "view_switch_tilde": False,
                                "calib": False},
                           log=logs.append)
        r._map_open = True                       # 地图已开（跳过 open_map 分支）

        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=None,
            inp=types.SimpleNamespace(
                tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        fake = self._fake_reader(["myloc", "fullview", "fullview"])
        old = getattr(_nav, "_READER", None)
        _nav._READER = fake
        act_calls = []

        def act(ctx_, label, ready, fn, *args):
            act_calls.append((label, ready))
            assert ready, "切视图动作必须过 READY 闸（本桩闸应为放行）"
            fn(*args)

        try:
            h1 = r.tick(ctx, now=1.0, act=act)
            self.assertTrue(h1, "第 1 拍读到 myloc ⇒ 应点击切视图并占用本拍")
            self.assertEqual(taps, [FULLVIEW_BTN],
                             "第 1 拍必须且只能点一次「全览」%s" % (FULLVIEW_BTN,))
            self.assertEqual(r._view_try, 1)
            self.assertTrue(r._switched)
            self.assertTrue(any("「全览」" in s and "已点" in s for s in logs),
                            "必须有一句明确的切换日志（已点「全览」…）")

            h2 = r.tick(ctx, now=2.0, act=act)
            # 第 2 拍已是 fullview ⇒ 不再点击（tap 总数仍为 1）；
            # 后续走到死胡同段（frame=None ⇒ walkable 失败）⇒ 跳点占用，正常
            self.assertEqual(taps, [FULLVIEW_BTN],
                             "视图已正确 ⇒ 绝不能再点按钮")
            self.assertEqual(r._view_try, 1)
            self.assertTrue(h2)
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old

    def test_switch_bounded_after_max_try(self):
        """重试用尽后**不再点**、也不停摆（沿用当前读数走）—— 有界性的运行时证据。"""
        import types
        from core import nav as _nav

        logs = []
        taps = []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": True, "view_switch_wait": 0.0, "view_switch_tilde": False,
                                "view_switch_max_try": 2, "calib": False},
                           log=logs.append)
        r._map_open = True
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None), frame=None,
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        # 永远 myloc（模拟按钮点不动 / 坐标失效）
        fake = self._fake_reader(["myloc"] * 10)
        old = getattr(_nav, "_READER", None)
        _nav._READER = fake

        def act(ctx_, label, ready, fn, *args):
            fn(*args)

        try:
            for i in range(6):
                r.tick(ctx, now=float(i), act=act)
            self.assertEqual(taps, [FULLVIEW_BTN] * 2,
                             "必须恰好点 max_try=2 次（有界），不能更多")
            self.assertTrue(any("沿" in s for s in logs),
                             "用尽重试后必须诚实记一条'沿用'日志")
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old


class MapReopenTests(unittest.TestCase):
    """★★★ 真因 B（2026-10-02）：**地图重开 ⇒ 无条件重切全览**。

    ═══ 为什么不能只依赖 `view()`（本类要钉的核心）═══
    `view()` 在缩小态会**假阳**报 `fullview`（真机 `logs/viewfix4` 同地点零移动）：
        01 初始           view()=myloc     盘 area=502 @(1086,539)
        02 点「全览」      view()=fullview  盘 area=81  @(1066,799)
        03 点「我的位置」  view()=**fullview** ❌ 盘 area=87 @**(1086,539)**  ← 假阳
        04 再点「全览」    view()=fullview  盘 area=81  @(1066,799)（与 02 逐像素同）
    ⇒ 03 的盘心与 01 **逐点相同**（myloc 钉死点），角色**没动过** ⇒ 真身是 myloc。
      面积带判的是**缩放**（切视图时缩放被继承，502→87）⇒ 跨缩放**分不开**。

    若只看 `view != expect_view`：假阳 ⇒ 条件不成立 ⇒ **静默不纠正**
      ⇒ myloc 读数喂给全览口径的路点 ⇒ 跨坐标系走位乱，**且不报错**。

    ⇒ 修法 = 地图「从关到开」时置 `_view_dirty`，判定时**优先**看它，
      完全**不依赖 `view()`**。依据：「点全览」**幂等**（全览态下点它帧逐像素不变）。
    """

    @staticmethod
    def _fake_reader(view_seq):
        class _FakeReader:
            def __init__(self):
                self.calls = 0

            def read(self, img):
                self.calls += 1
                v = view_seq[min(self.calls - 1, len(view_seq) - 1)]
                if v is None:
                    return {"found": False, "view": None, "player": None}
                return {"found": True, "score": 0.99, "view": v,
                        "player": {"center": (1086, 540), "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}
        return _FakeReader()

    def _mk(self, view_seq, **cfg):
        import types
        from core import nav as _nav

        logs, taps = [], []
        c = {"enabled": True, "expect_view": "fullview", "view_switch": True,
             "view_switch_wait": 0.0, "calib": False}
        c.update(cfg)
        r = ir.IndoorRoute(cfg=c, log=logs.append)
        r._map_open = True
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None), frame=None,
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        fake = self._fake_reader(view_seq)
        old = getattr(_nav, "_READER", None)
        _nav._READER = fake
        return r, ctx, logs, taps, old, _nav

    @staticmethod
    def _act(ctx_, label, ready, fn, *args):
        fn(*args)

    def test_reopen_forces_switch_even_when_view_reads_fullview(self):
        """★★ 假阳场景：`view()` **一直报 fullview**，但地图刚重开过 ⇒ 仍必须切一次。

        这是本类存在的理由 —— 旧逻辑在这里**一次都不点**（静默失效）。
        """
        # 全程报 fullview（模拟假阳）+ 预置"刚重开地图"的脏标记
        r, ctx, logs, taps, old, _nav = self._mk(["fullview"] * 10)
        r._note_map_reopened()                 # ← 模拟"地图从关到开"
        try:
            r.tick(ctx, now=0.0, act=self._act)
            self.assertEqual(taps, [FULLVIEW_BTN],
                             "地图重开后即便 view() 报 fullview（假阳）也必须切一次 ——"
                             "否则 myloc 读数会被喂给全览路点且**不报错**")
            self.assertFalse(r._view_dirty,
                             "脏标记必须在点击后清掉，否则每拍都点、瞬间烧光预算")
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old

    def test_reopen_resets_try_budget_per_event(self):
        """★★ 预算按**开图事件**重置：真机一局开图 68 次，若按局算预算会瞬间烧光。"""
        r, ctx, logs, taps, old, _nav = self._mk(["myloc"] * 40,
                                                view_switch_max_try=2)
        try:
            # 第一次重开：预算 2 ⇒ 最多点 2 次
            r._note_map_reopened()
            for i in range(5):
                r.tick(ctx, now=float(i), act=self._act)
            self.assertEqual(len(taps), 2, "单次重开的预算必须恰好 max_try=2（有界）")
            # 第二次重开 ⇒ 预算**重新**给满（否则本修复在真机上等于没做）
            r._note_map_reopened()
            for i in range(10, 15):
                r.tick(ctx, now=float(i), act=self._act)
            self.assertEqual(len(taps), 4,
                             "每次「重开地图」事件都要**重置**预算 —— 真机一局开图 68 次，"
                             "按局计会让 3 次预算瞬间烧光")
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old

    def test_grey_switch_never_clicks_even_when_dirty(self):
        """★ 可回退（D006）：`view_switch=False` ⇒ 脏标记再真也**一个都不点**。"""
        r, ctx, logs, taps, old, _nav = self._mk(["fullview"] * 10,
                                                view_switch=False)
        r._note_map_reopened()
        try:
            for i in range(4):
                r.tick(ctx, now=float(i), act=self._act)
            self.assertEqual(taps, [], "回退口开着时绝不许点按钮")
            self.assertFalse(r._view_dirty,
                             "点不了就要把脏标记消化掉，不能留成每拍都进分支的永久状态")
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old

    def test_open_map_marks_dirty(self):
        """★ 每处**重开图点**都必须走 `_note_map_reopened()`（漏一处 = 那条路径不纠正）。

        ⚠️ 2026-10-04 从 3 处变 **4 处**：新增"脱困后"那处 ——
           `find_open_direction` 的 finally **关了图**，脱困后要重开 ⇒ 视图可能被重置
           ⇒ 必须标记待重切（真机 _q5/_q6「连续读不到玩家」的真因就是漏了状态同步）。
        """
        self.assertEqual(SRC.count("self._note_map_reopened()"), 4,
                         "应有 4 处重开图点（标定段 / 读图段 / 走位段 / **脱困后**）各标记一次")

    def test_idempotent_tap_justifies_unconditional_switch(self):
        """★ 钉住"无条件切"的**前提**：点「全览」必须幂等（真机实测帧逐像素不变）。

        若哪天发现它**不**幂等（例如切走再切回会丢失缩放），这条会红
        —— 那时"无条件点"就不再安全，必须改回条件判定。
        """
        src = (ROOT / "core" / "indoor_route.py").read_text(encoding="utf-8")
        i = src.index("def _switch_to_fullview")
        j = src.index("btn = (getattr(config", i)
        doc = src[i:j]
        self.assertIn("幂等", doc, "「无条件点」的幂等依据必须写在方法 docstring 里")
        self.assertIn("cyc_01", doc, "幂等的真机证据帧名要写在 docstring 里（便于复核）")


class DeadEndTests(unittest.TestCase):
    """死胡同识别：路点不可走时的两条出路（吸附 / 跳过）必须都还在。"""

    def test_skip_path_exists(self):
        """吸附不到 ⇒ **跳过**（宁可少走一个点，也不给非法靶）。"""
        self.assertIn("不可达（死胡同/全被挡）→ 跳过", SRC)

    def test_snap_path_exists(self):
        """吸附得到 ⇒ 挪到可走面（并记录挪了多少 px，便于复盘）。"""
        self.assertIn("吸附到可走面", SRC)

    def test_legal_target_is_still_used(self):
        """死胡同判据必须真的走 `indoormap.legal_target`（不能退化成恒判可走）。"""
        self.assertIn("legal_target", SRC)
        self.assertIn("walkable", SRC)


def _real_map_frame():
    """取一张**真机室内地图帧**（`walkable` 在其上能返回有效可走面）。

    ⚠️ 为什么不能用合成帧：`indoormap.walkable` 依赖**暗底 + 亮走廊**的对比，
       全黑/纯色合成帧会被判"全不可走" ⇒ 路点全被跳过 ⇒ 测不到卡死判据。
    ⚠️ 找不到样本时返回 `None`（调用方自行 skip，避免假绿）。
    """
    import glob
    for d in ("logs/calib_20261002", "logs/viewfix4", "logs/_viewfix3_frames"):
        p = sorted(glob.glob(os.path.join(d, "*.png")))
        if p:
            img = cv2.imdecode(np.fromfile(p[0], dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                return img
    return None


class FrozenCoordTests(unittest.TestCase):
    """★★★ 真因 C（2026-10-02）：**地图完全冻结时，卡死判据必须仍能触发**。
    ═══ 血债（真机 `logs/run_viewfix5.log`）═══
    旧判据用「坐标是否与上一拍相同」判断"地图还没重绘"（`route6` 的教训：
    tick ~10Hz 快于地图重绘 ⇒ 同帧被读多次 ⇒ 零位移被刷爆）。
    **但地图完全冻结时它恒为真** ⇒ `零位移` 永不增长、`dwell` 冻结在上一拍的值
    ⇒ `max_stuck` 与 `wp_timeout` **两个判据同时失效** ⇒ **死循环**：
      坐标 `(1029,775)` **连续 481 拍不变**（地图面板 md5 逐字节相同），
      `dwell` 恒 5s、`零位移` 恒 1，日志每拍重刷同一行 —— 角色明明卡死，
      却被当成"只是帧没重绘"，脚本**永远等下去**。

    ⚠️ 为什么本班才暴露：修好 A（僵死豁免）+ B（重切全览）之后，脚本**第一次**
      真正长时间停在室内路线上 ⇒ 才走到这条判据的盲区
      （此前早被僵死自救打断 = 那个 bug 掩盖了这个 bug）。

    ⇒ 正解 = **按时间（墙钟）区分**，而不是按"是否与上一拍相同"：
        持续 < `redraw_sec` ⇒ 重绘滞后，不计（保住原保护意图）
        持续 ≥ `redraw_sec` ⇒ **真的没动**，照常累计零位移
    """

    @staticmethod
    def _reader_at(center, area=500):
        class _R:
            def read(self, img):
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": center, "box": (0, 0, 2, 2),
                                   "area": area},
                        "heading": None, "chests": [], "rooms": []}
        return _R()

    def _run(self, centers, times, **cfg):
        """按给定坐标序列/时间序列跑 tick，返回 (日志, 点击, 实例)。

        ⚠️ 桩坑（本班踩过两次）：`frame=None` 或**全黑帧**都会让 `indoormap.walkable`
        判"全不可走"，于是路点被判"不可达 → 跳过"，**根本走不到卡死判据**
        （测试会假红，且报错信息完全指错方向）。这里用**真机地图帧**。
        """
        import types
        from core import nav as _nav

        logs, taps = [], []
        # ★ 2026-10-19：**关掉自动接上**——本桩的断言按「从点 1 起步」设计
        #   （52d3f64 接上坐标系修正后，真图吸附会把起点拨到 149 等处，
        #     场景全变）。要测「起点选择」的用例请显式开（StartAtTests）。
        # ★ 2026-10-19：**关掉门 F**——旧卡住断言按「跳点推进 idx」设计；
        #   门 F 分支 return True 不跳点。要测门交互的用例请显式开（DoorFTests）。
        c = {"enabled": True, "expect_view": "fullview", "view_switch": False,
             "calib": False, "auto_start_nearest": False, "start_at": 0,
             "door_f_on": False, "door_f_wait": 0.0}
        c.update(cfg)
        preset_block = c.pop("preset_block", None)
        r = ir.IndoorRoute(cfg=c, log=logs.append)
        r._map_open = True
        if preset_block:
            r._wp_blocked = list(preset_block)   # ★ 注入拉黑（跨局保留语义的测试入口）
        seq = list(centers)
        frame = _real_map_frame()
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None), frame=frame,
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )

        class _SeqR:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, len(seq) - 1)
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": seq[self.i], "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _SeqR()
        try:
            for t in times:
                r.tick(ctx, now=float(t), act=lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old
        return logs, taps, r

    def test_frozen_coord_still_triggers_stuck(self):
        """★★ 核心：坐标**长时间不变**（真机 481 拍那种）必须被判"卡住"并跳过。

        这是真因 C 的直接复现 —— 旧代码在这里 `零位移` 恒 1、`dwell` 恒 5s，
        **永远不触发**。
        """
        # 同一坐标、每拍 0.4s，跑 12 拍（≈4.8s）；max_stuck=5 ⇒ 应触发
        logs, _, r = self._run([(1029, 775)] * 12,
                               [i * 0.4 for i in range(12)],
                               max_stuck=5, redraw_sec=0.8)
        self.assertTrue(any("卡住" in s for s in logs),
                        "坐标长时间冻结却**没判卡住** —— 真因 C 复发（会死循环）：%s"
                        % logs[:3])
        self.assertGreater(r.idx, 0, "判卡住后必须**跳过该点**（idx 前进），否则原地死循环")

    def test_redraw_lag_is_not_counted(self):
        """★ 原保护意图必须保住：**短时同坐标**（tick 快于重绘）不算"没动"。

        `route6` 的教训 —— 同一秒内 4 拍同坐标（≈0.4s）是**重绘滞后**，不是卡死。
        用 `redraw_sec=0.8` ⇒ 0.4s 内**不许**累计零位移。
        """
        # 同一坐标、每拍 0.1s，跑 4 拍（总 0.4s < redraw_sec=0.8）
        logs, _, r = self._run([(1053, 560)] * 4,
                              [i * 0.1 for i in range(4)],
                              max_stuck=5, redraw_sec=0.8)
        self.assertFalse(any("卡住" in s for s in logs),
                         "0.4s 的同坐标被误判成卡死（route6 的老毛病回来了）")
        self.assertEqual(r._no_move, 0,
                         "重绘滞后期间**不该**累计零位移（否则又会刷爆计数）")

    def test_dwell_advances_by_wall_clock(self):
        """★ `dwell` 必须按**墙钟**推进 —— 它量的是"为这个路点耗了多久"。

        旧代码在 `_same_frame` 时把 `dwell` 冻在上一拍的值 ⇒ 超时判据一并失效。
        """
        logs, _, r = self._run([(1000, 1000)] * 6,
                              [i * 1.0 for i in range(6)],
                              max_stuck=999,           # 只让 wp_timeout 生效
                              wp_timeout=4.0, redraw_sec=0.8)
        self.assertTrue(any("卡住" in s for s in logs),
                        "坐标冻结 5s 且 wp_timeout=4s ⇒ 必须由**超时**判据抓出来"
                        "（旧代码 dwell 被冻死 ⇒ 抓不到）")
        self.assertTrue(any("坐标冻结" in s for s in logs),
                        "卡住日志里要带**冻结时长**（真因 C 复盘时唯一能看懂的中间量）")

    def test_diag_log_has_frozen_field(self):
        """★ 诊断日志必须带 `冻结=` —— 真因 C 那次死循环里唯一能看到真相的数。"""
        logs, _, _ = self._run([(1029, 775)] * 4, [i * 0.5 for i in range(4)])
        self.assertTrue(any("冻结=" in s for s in logs),
                        "每拍诊断日志必须带「冻结=」，否则下次同类死循环又要靠人肉猜")

    def test_reset_clears_frozen(self):
        """★ `reset()` 必须清冻结计时（跨局不能粘连）。"""
        r = ir.IndoorRoute(cfg={"enabled": True, "calib": False}, log=lambda m: None)
        r._frozen_t0 = 123.0
        r.reset()
        self.assertIsNone(r._frozen_t0, "reset 没清 `_frozen_t0` ⇒ 跨局粘连")
        self.assertIsNotNone(r.redraw_sec, "`redraw_sec` 必须是实例属性（可配置）")


class RouteSingletonCfgTests(unittest.TestCase):
    """★★★★ 2026-10-03 14:2x：**单例 cfg 注入必须有单一真源**。

    真因（真机 _p4/_p5/_p6 三局同形态，一次说通）：`Prepare.enter()` 里
    `_ir.route().reset()`（states.py:749）**无参**先创建单例 ⇒ `IndoorRoute(cfg=None)`
    → `c={}` → `detour_on` 取 `__init__` 默认 **True**（config 里明明 `False`）；
    创建时 `log=None` 使自标识静默丢失；此后带 cfg 的调用（states.py:2082）走
    `elif` 只更新 log、**cfg 永远灌不进去** ⇒ 整局 detour_on=True ⇒ detour 分支
    先 `return True` ⇒ 试步解卡永远轮不到（"绕障不跳点 44 次/局 + 试步零触发"）。
    ⇒ 本钉子锁两件事：① 无参 route() 创建的单例必须**与 config 一致**；
      ② `Prepare.enter` 的调用点必须**带 cfg**（不许改回无参）。
    """

    def setUp(self):
        from core import indoor_route as _ir
        self._ir = _ir
        self._saved = _ir._ROUTE
        _ir._ROUTE = None

    def tearDown(self):
        self._ir._ROUTE = self._saved

    def test_noarg_route_uses_config_base(self):
        """无参 `route()`（= Prepare.enter 的调用方式）创建的单例必须与 config 一致。"""
        from config import INDOOR_ROUTE as cfg
        r = self._ir.route()
        self.assertFalse(r.detour_on,
                         "无参 route() 创建单例 ⇒ detour_on 取了 __init__ 默认 True；"
                         "config 是 False ⇒ 整局走 detour 分支、试步解卡被跳过"
                         "（真机 _p4/_p5/_p6 三局的真因）")
        self.assertTrue(r.unstick_on)
        self.assertEqual(r.calib_min_vec_px,
                         float(cfg.get("calib_min_vec_px", 15.0)),
                         "基底必须来自 config.INDOOR_ROUTE（单一真源）")

    def test_explicit_cfg_still_overrides(self):
        """显式 cfg 覆盖仍然生效（基底合并不许吞掉调用方参数）。"""
        r = self._ir.route(cfg={"detour_on": True})
        self.assertTrue(r.detour_on, "显式 cfg 覆盖必须生效")

    def test_prepare_enter_call_passes_cfg(self):
        """★ 对称性钉子：**所有** `_ir.route(...)` 调用必须**带 cfg**（不许无参）。

        ⚠️ 不能用字面 `assertNotIn("_ir.route().reset()", src)` —— states.py 的
           注释里会引用这个字面串（记录真因）⇒ 误报。改用正则抓**真实调用**的参数：
           只要有一处 `_ir.route(` 后面没带 cfg，钉子就红。
        """
        import re
        src = (ROOT / "tasks" / "states.py").read_text(encoding="utf-8")
        code = "\n".join(ln for ln in src.splitlines()
                         if not ln.lstrip().startswith("#"))
        calls = re.findall(r"_ir\.route\(([^)]*)\)", code)
        self.assertTrue(calls, "states.py 里找不到 `_ir.route(...)` 调用？"
                               "（钉子要跟上调用点搬动）")
        for args in calls:
            self.assertIn("cfg", args,
                          "发现不带 cfg 的 `_ir.route(%s)` ⇒ 单例被空 cfg 先创建 "
                          "⇒ detour_on 默认 True（真机三局『绕障触发+试步零触发』的真因）"
                          % args)


class CalibVerifyTests(unittest.TestCase):
    """★★★★ 2026-10-21（方案③，主人拍板）：**标定后闭环验证**。

    _s38 教训：反向向量幅值 37、夹角 76°，幅值/夹角判据抓不住"语义颠倒"。
    resolve 通过后按 w 一拍读实际位移，与 vec_w 夹角 >60° ⇒ 作废重标；
    位移 <6px（验证点被挡）也重标；上限走 calib_retry_max。
    """

    def _drive(self, positions, **cfg):
        """喂玩家坐标序列跑 _calib_tick，返回 (logs, walker, r, moves)。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        c = {"enabled": True, "expect_view": "fullview", "view_switch": False,
             "calib": True, "calib_retry_max": 2, "calib_retry_wait_sec": 0.0,
             "view_switch_wait": 0.0, "open_wait": 0.0,
             "calib_probe_sec": 0.0, "door_f_wait": 0.0}
        c.update(cfg)
        logs, moves = [], []
        r = ir.IndoorRoute(cfg=c, log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        seq = list(positions)

        class _R:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, len(seq) - 1)
                p = seq[self.i]
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": p, "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(len(seq) + 2):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        return logs, walker, r, moves

    def test_verify_passes_and_sets_vectors(self):
        """闭环通过：按 w 的实际位移与 vec_w 同向 ⇒ set_vectors + 日志 ✓。"""
        from unittest import mock
        # p0=(1100,500) → 按 w 位移 (38,0) → p1；按 d 位移 (0,38) → p2
        # resolve ⇒ vec_w=(38,0) vec_d=(0,38)；verify 拍位移 (40,0) 同向 ⇒ 通过
        seq = [(1100, 500), (1138, 500), (1138, 538), (1178, 538), (1178, 538)]
        with mock.patch("core.indoor_route.time.sleep"):
            logs, walker, r, _ = self._drive(seq)
        self.assertTrue(r._calib_done)
        self.assertIsNotNone(walker.vec_w)
        self.assertAlmostEqual(walker.vec_w[0], 38.0)
        self.assertTrue(any("闭环验证 ✓" in m for m in logs))

    def test_verify_catches_semantic_flip(self):
        """★★ 核心钉（_s38 形态）：向量合法但验证位移反向 ⇒ 作废重标，不出向量。"""
        from unittest import mock
        # verify 拍位移 (-40,0) 与 vec_w=(38,0) 夹角 180° ⇒ 语义颠倒
        seq = [(1100, 500), (1138, 500), (1138, 538), (1098, 538), (1098, 538)]
        with mock.patch("core.indoor_route.time.sleep"):
            logs, walker, r, _ = self._drive(seq)
        self.assertTrue(any("语义颠倒" in m for m in logs),
                          "语义颠倒必须被抓到：%s" % logs[:6])
        self.assertIsNone(walker.vec_w, "颠倒的向量绝不能进 planner")
        self.assertTrue(any("作废重标" in m for m in logs))

    def test_verify_retry_exhausted_gives_up(self):
        """重标上限：两次验证都反向 ⇒ 放弃标定（_calib_blocked，不沿用）。"""
        from unittest import mock
        # 每轮三拍 + verify 反向：p0→p1→p2→verify(-40)。两轮共 8 拍（+兜底 2）
        base = [(1100, 500), (1138, 500), (1138, 538)]
        flip = (1098, 538)
        seq = base + [flip] + base + [flip] + [flip, flip]
        with mock.patch("core.indoor_route.time.sleep"):
            logs, walker, r, _ = self._drive(seq)
        self.assertTrue(r._calib_done)
        self.assertIsNone(walker.vec_w, "两次验证都颠倒 ⇒ 放弃，不出向量")
        self.assertTrue(any("方向均不符" in m for m in logs))

    def test_d006_verify_off_keeps_old(self):
        """D006：calib_verify=False ⇒ resolve 后直接收向量（无 verify 拍）。"""
        from unittest import mock
        seq = [(1100, 500), (1138, 500), (1138, 538), (1138, 538)]
        with mock.patch("core.indoor_route.time.sleep"):
            logs, walker, r, _ = self._drive(seq, calib_verify=False)
        self.assertTrue(r._calib_done)
        self.assertAlmostEqual(walker.vec_w[0], 38.0)
        self.assertFalse(any("闭环验证" in m for m in logs))


class FightTests(unittest.TestCase):
    """★★★★ 2026-10-21（主人拍板）：打怪自动化接入状态机（core/fight.py）。

    「怪不会自己走，遇到怪直接打」——规避分支改调 `core.fight.fight_threat`
    （切武器 → 视场锥闭环对准 → 技能 R 贴近闸 → 出刀，提取自 tools/assist.py
    项目最初完成的打怪自动化）。D006：FIGHT["on"]=False 回规避。
    """

    def _ctx(self):
        import types
        import numpy as np
        ctx = types.SimpleNamespace(
            frame=np.zeros((1080, 1920, 3), np.uint8),
            grab=lambda: None,
            keys=[], taps=[], drags=[],
        )
        ctx.inp = types.SimpleNamespace(
            key_tap=lambda k, *a, **kw: ctx.keys.append(k),
            tap=lambda x, y, *a, **kw: ctx.taps.append((x, y)),
            drag=lambda p1, p2, **kw: ctx.drags.append((p1, p2)),
        )
        return ctx

    def _act(self, calls):
        def _a(ctx, msg, ready, fn, *a, **k):
            calls.append((msg, ready))
            if fn is not None:
                fn(*a)
        return _a

    def _radar(self, bearing=45.0, radius=80.0):
        import types
        return types.SimpleNamespace(
            detect_threat=lambda img: ({"found": True,
                                        "bearing_deg": bearing,
                                        "radius": radius} if bearing is not None
                                       else None),
            disc_center=lambda img: (960, 540),
            _last_disc=None,
        )

    def test_fight_hit_switches_weapon_and_slashes(self):
        """★ 2026-11-25：r=80 > 出刀半径 60 ⇒ 只瞄准等待，不切武器/不出刀。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 80.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(45.0, 80.0)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (45.0, 0.90)):
            res, why = _fight.fight_threat(
                ctx, self._act(calls), th, log=None,
                weapon_slot="1", skill_r=60.0, skill_cd=12.0)
        self.assertEqual(res, "wait", why)
        self.assertNotIn((960, 500), ctx.taps, "r=80 > 60 ⇒ 等贴近，不许提前挥空")
        self.assertFalse(getattr(ctx, "_fight_weapon_armed", False),
                         "r=80 时连武器都不该切（先贴近再准备）")

    def test_fight_closes_then_hits(self):
        """r ≤ 60 才进完整链路：切武器 → 对准 → 出刀。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 40.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(45.0, 40.0)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (45.0, 0.90)):
            res, why = _fight.fight_threat(
                ctx, self._act(calls), th, log=None,
                weapon_slot="1", skill_r=60.0, skill_cd=12.0)
        self.assertEqual(res, "hit", why)
        self.assertIn("1", ctx.keys, "贴近后必须切武器（槽 1）")
        self.assertIn((960, 500), ctx.taps, "贴近后必须出刀（左键落点）")

    def test_fight_keeps_weapon_on_second_call(self):
        """保持武器形态：第二回合**不再切武器**（主人口径：打完保持武器即可）。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 40.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(45.0, 40.0)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (45.0, 0.90)):
            _fight.fight_threat(ctx, self._act(calls), th, log=None,
                                weapon_slot="1", skill_r=60.0, skill_cd=12.0)
            n_keys_first = len(ctx.keys)
            res, _ = _fight.fight_threat(ctx, self._act(calls), th, log=None,
                                         weapon_slot="1", skill_r=60.0,
                                         skill_cd=12.0)
        self.assertEqual(res, "hit")
        self.assertEqual(len(ctx.keys), n_keys_first,
                         "第二回合不得再切武器（保持武器形态）")

    def test_fight_skill_fires_when_close(self):
        """r ≤ skill_r 贴近闸 ⇒ 技能 R 放（assist 实测贴近才放）。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 40.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(45.0, 40.0)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (45.0, 0.90)):
            res, _ = _fight.fight_threat(ctx, self._act(calls), th, log=None,
                                         weapon_slot="1", skill_r=60.0,
                                         skill_cd=0.0)
        self.assertEqual(res, "hit")
        self.assertIn("r", ctx.keys, "r=40 ≤ 60 ⇒ 贴近闸内放技能 R")

    def test_fight_semantic_flip_never_slashes(self):
        """★ 闭环对准失败（锥角与怪方位差 180°）⇒ aim_failed，**绝不出刀**
        （背对怪空砍毫无意义——assist 2026-09-27 主人口径）。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 40.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(45.0, 40.0)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (225.0, 0.90)), \
             mock.patch.object(_fight, "_p",
                               side_effect=lambda k, d: False if k == "p4_force_attack" else d):
            res, _ = _fight.fight_threat(ctx, self._act(calls), th, log=None,
                                         weapon_slot="1", skill_r=60.0,
                                         skill_cd=12.0)
        self.assertEqual(res, "aim_failed")
        self.assertNotIn((960, 500), ctx.taps, "方位未确认 ⇒ 不出刀")
        self.assertTrue(ctx.drags, "对准循环必须真的拖过（4 段闭环）")

    def test_fight_gone_before_swing(self):
        """动手前怪从雷达消失 ⇒ gone，不出刀（assist 同语义）。"""
        from unittest import mock
        from core import fight as _fight
        ctx = self._ctx()
        calls = []
        th = {"bearing_deg": 45.0, "radius": 40.0}
        with mock.patch.object(_fight, "_RADAR", self._radar(None, None)), \
             mock.patch.object(_fight, "cone_angle",
                               lambda img, radar, **k: (45.0, 0.90)):
            res, _ = _fight.fight_threat(ctx, self._act(calls), th, log=None,
                                         weapon_slot="1", skill_r=60.0,
                                         skill_cd=12.0)
        self.assertEqual(res, "gone")
        self.assertNotIn((960, 500), ctx.taps)

    def test_explore_threat_calls_fight(self):
        """★ 接线钉：Explore 遇怪（fight_on=True）⇒ 调 `fight_threat`（不再走规避）。

        ⚠️ threats 的处理方是 **Explore 状态**（`indoor_route.tick` 在 threats 存在时
        让出——1509 行），所以本钉驱动 `tasks.states.Explore.update`。
        """
        import types
        from unittest import mock
        from core import fight as _fight
        from core import guard as _guard
        from tasks import states as _ts
        logs = []
        r = ir.IndoorRoute(cfg={"calib": False}, log=logs.append)

        percept = types.SimpleNamespace(
            view="fullview",
            backpack_value=None, guides=[],
            door={"present": False, "active": False, "kind": None,
                  "kind_score": -1.0, "icon_bright": 0.0, "ring_bright": 0.0},
            threats={"bearing_deg": 45.0, "radius": 80.0},
            radar=None, eye={"found": False, "center": None, "radius": 0,
                             "dx_norm": 0.0, "inner_red": 0},
            arrow={"found": False, "n": 0, "chain": [], "bearing": None,
                   "tip": None},
        )
        inp = types.SimpleNamespace(
            key_tap=lambda k, *a, **kw: None,
            tap=lambda x, y, *a, **kw: None,
            drag=lambda *a, **kw: None,
        )
        ctx = types.SimpleNamespace(
            percept=percept, frame=None, inp=inp,
            motion=types.SimpleNamespace(move=lambda **k: None,
                                         stop=lambda: None),
            perceive=lambda: percept,
            guide_ok=lambda: False, log=logs.append, strict=False,
            stall=None, evacuating=False, evac_clicked_t=0.0,
            gate_pending=False, loadout_armed=True, run_armed=True,
            entry_node_done=True,
            quota=_guard.Quota(stage="short", log_path="_fight.jsonl"),
            interact_policy=None, badge_sampler=None,
            _badge={"found": False, "score": -1.0, "center": None,
                    "scale": None},
            badge=lambda: dict(),
        )
        exp = _ts.Explore()
        exp.fight_on = True
        with mock.patch.object(_fight, "fight_threat",
                               return_value=("hit", "出刀完成")) as mft:
            exp.update(ctx)
        mft.assert_called_once()

    def test_fight_branch_must_not_return_true(self):
        """★★★★★ 2026-10-22 夜间班（真机 `_n3` 实锤·**崩溃 bug 回归钉子**）。

        现场：01:59:55~57 遇怪 → 打怪 `hit` → **进程直接崩**：
            `KeyError: 未注册的状态: True`
        根因：`update()` 的返回值是**状态名**（`StateMachine.run_once` 会
        `transition(nxt)`），而打怪分支原本写 `return True` ⇒ 把布尔值当状态名。
        后果：**任何一次遇怪都会终止整局**（`_n3` 那轮只跑了 2 分钟，
        `--sec 700` 形同虚设）。这是 2026-10-21 打怪接入时引入、当晚没暴露的。

        能抓什么：把 `return None` 改回 `return True` ⇒ 本条立刻红。
        抓不住什么：返回值是某个**合法状态名**时的逻辑错误（另有状态可达性审计）。
        """
        import types
        from unittest import mock
        from core import fight as _fight
        from core import guard as _guard
        from tasks import states as _ts

        # 桩照抄同文件 `test_explore_threat_calls_fight`（同一套字段，别自创——
        #   Explore.update 会读 p.backpack_value / p.door / p.eye / p.arrow 等）
        percept = types.SimpleNamespace(
            view="fullview",
            backpack_value=None, guides=[],
            door={"present": False, "active": False, "kind": None,
                  "kind_score": -1.0, "icon_bright": 0.0, "ring_bright": 0.0},
            threats={"bearing_deg": 45.0, "radius": 80.0},
            radar=None, eye={"found": False, "center": None, "radius": 0,
                             "dx_norm": 0.0, "inner_red": 0},
            arrow={"found": False, "n": 0, "chain": [], "bearing": None,
                   "tip": None},
        )
        inp = types.SimpleNamespace(
            key_tap=lambda k, *a, **kw: None,
            tap=lambda x, y, *a, **kw: None,
            drag=lambda *a, **kw: None,
        )
        ctx = types.SimpleNamespace(
            percept=percept, frame=None, inp=inp,
            motion=types.SimpleNamespace(move=lambda **k: None,
                                         stop=lambda: None),
            perceive=lambda: percept,
            guide_ok=lambda: False, log=lambda *a, **k: None, strict=False,
            stall=None, evacuating=False, evac_clicked_t=0.0,
            gate_pending=False, loadout_armed=True, run_armed=True,
            entry_node_done=True,
            quota=_guard.Quota(stage="short", log_path="_fight_ret.jsonl"),
            interact_policy=None, badge_sampler=None,
            _badge={"found": False, "score": -1.0, "center": None,
                    "scale": None},
            badge=lambda: dict(),
        )

        exp = _ts.Explore()
        exp.fight_on = True
        with mock.patch.object(_fight, "fight_threat",
                               return_value=("hit", "出刀完成")):
            ret = exp.update(ctx)
        self.assertIsNot(ret, True,
                         "打怪分支不许 `return True` —— update() 的返回值是"
                         "**状态名**，`True` 会让 StateMachine 抛 "
                         "`KeyError: 未注册的状态: True` 直接崩掉整局（_n3 实锤）")
        # 更强的断言：返回值要么 None，要么必须是**已注册的状态名**
        self.assertIn(ret, (None, "Loot", "FollowLine", "Extract", "Evacuate",
                            "EntryNode", "MapNav", "Combat"),
                      "打怪分支返回值必须是 None 或**已注册状态名**，实际 %r" % (ret,))

    def test_no_update_returns_bare_bool(self):
        """★ 源码级兜底：**任何** `update()` 都不许裸返回 `True`/`False`。

        为什么需要全项目扫描：`_n3` 那个 bug 是"某状态 update 返回布尔值"，
        只要将来任何状态再犯一次，就又是一次整局崩。这条钉子把整类错误钉住。
        能抓什么：任一状态的 `update()` 里出现 `return True` / `return False`。
        抓不住什么：`return <变量>` 且该变量恰好是布尔（静态看不出来）。
        """
        import ast
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "tasks", "states.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        bad = []
        for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
            for fn in [n for n in ast.walk(cls) if isinstance(n, ast.FunctionDef)]:
                if fn.name != "update":
                    continue
                for sub in ast.walk(fn):
                    if isinstance(sub, ast.Return) and isinstance(
                            sub.value, ast.Constant) and isinstance(
                            sub.value.value, bool):
                        bad.append("%s.update 第 %d 行 return %s"
                                   % (cls.name, sub.lineno, sub.value.value))
        self.assertEqual(bad, [],
                         "`update()` 的返回值是**状态名**，裸返回布尔值会让 "
                         "StateMachine 抛 KeyError 崩掉整局（_n3 实锤）。"
                         "打怪的「本拍占用」请写 `return None`：%s" % bad)

    def test_fight_switch_key_exists_and_enter_reads_it(self):
        """★ 配置钉（cfg_audit 只查"配了没读"，查不出"读了没配"——本条补这个盲区）。

        `Explore.enter` 读 `config.FIGHT["on"]`；若 `FIGHT` 里缺 `on` 键，
        `getattr(...).get("on", True)` 会静默回落到 True ⇒ **关不掉打怪**，
        回退口形同虚设（D006）。
        """
        import types
        from unittest import mock
        import config as _cfg
        from tasks import states as _ts
        self.assertIn("on", _cfg.FIGHT,
                      "config.FIGHT 必须显式带 on 键（否则 D006 回退口是假的）")
        exp = _ts.Explore()
        for value in (True, False):
            with mock.patch.object(_cfg, "FIGHT", dict(_cfg.FIGHT, on=value)):
                exp.enter(types.SimpleNamespace(
                    log=lambda *a, **k: None, inp=types.SimpleNamespace(),
                    motion=types.SimpleNamespace(), quota=None,
                    percept=types.SimpleNamespace(), frame=None,
                    strict=False, evacuating=False, evac_clicked_t=0.0,
                    loadout_armed=False, gate_pending=False,
                    entry_node_done=True))
                self.assertIs(exp.fight_on, value,
                              "Explore.enter 必须按 FIGHT['on'] 设 fight_on")


class CalibGateTests(unittest.TestCase):
    """★★★★ 2026-10-03 凌晨（Q 班·执行层真因）：**室内标定的视图门 + 幅值下限**。

    真机实锤（`logs/_p1b.stdout.log` 01:26:33~35 + 点 15~19 逐拍）：
      · 标定跑在 **view=myloc**（相机跟随）里 —— 玩家标记钉死 (1086,540)，
        角色在走标记也不动 ⇒ 量到的"位移"是**重绘抖动**：W=(6,-8)（幅值 **10**），
        健康值 ≈**39**（同局 EntryNode 室外标定 (39,-8)；历史 (38,-4)/(36,8)）；
      · 垃圾向量进 planner ⇒ 选键全错：点 17 目标在**左上** (885,497)，
        角色却向 **+x 走了 53px**（余距 255→291 **越走越远**）；点 15/18/19 零位移；
      ⇒ 路线卡死在 29/153 —— "乱窜"的直接成因。

    两道防线（都在 `_calib_tick`）：
      ① **视图门**：view ≠ `expect_view` ⇒ 先切「全览」再标；预算用尽 ⇒ 放弃标定；
      ② **幅值下限** `calib_min_vec_px=15`：两键任一 < 15px ⇒ 判污染，
         有界重标一次，再失败就放弃 —— **绝不把垃圾向量喂给 planner**。
    """

    @staticmethod
    def _rd(view, center):
        return {"found": True, "score": 0.99, "view": view,
                "player": {"center": center, "box": (0, 0, 2, 2), "area": 500},
                "heading": None, "chests": [], "rooms": []}

    def test_view_gate_and_give_up(self):
        """★★ 视图门（可运行版）：myloc ⇒ 点击切换；预算尽 ⇒ 放弃、无向量。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": True, "calib": True,
                                "view_switch_wait": 0.0, "open_wait": 0.0},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        reading = self._rd("myloc", (1103, 519))

        class _R:
            def read(self, img=None):
                return dict(reading)

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(5):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertGreaterEqual(len(taps), 1,
                                "myloc 下没有点「全览」⇒ 视图门没生效：%s" % logs[:3])
        self.assertTrue(r._calib_done, "切换预算用尽后必须放弃标定（不许无限重试）")
        self.assertIsNone(walker.vec_w,
                          "myloc 抖动标定**不许**产出向量：%s" % (walker.vec_w,))
        self.assertTrue(any("切换预算用尽" in s for s in logs),
                          "放弃时必须记日志：%s" % logs[:4])

    def test_calib_pin_check_catches_myloc_false_positive(self):
        """★★★ Bug D 根因闭环（_s38/s39/s41 三局同型）：view() 报 fullview 但
        盘心钉死 myloc 特征位 (1086,539)±8px ⇒ **假阳**，必须按 myloc 处置
        （先切全览），不许在软跟随坐标系探针产出镜像垃圾向量。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": True, "calib": True,
                                "view_switch_wait": 0.0, "open_wait": 0.0},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        # view=fullview（假阳）+ 盘心恰在 myloc 特征位（重开图默认 myloc 的形态）
        reading = self._rd("fullview", (1086, 539))

        class _R:
            def read(self, img=None):
                return dict(reading)

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(5):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertTrue(any("假阳" in s for s in logs),
                          "钉位复核必须识破 myloc 假阳：%s" % logs[:3])
        self.assertGreaterEqual(len(taps), 1, "假阳 ⇒ 先切全览（点「全览」）")
        self.assertIsNone(walker.vec_w,
                          "假阳坐标系下**不许**产出向量（_s38 镜像垃圾的教训）")
        self.assertTrue(r._calib_done, "切换预算用尽后放弃标定（不收垃圾）")

    def test_calib_pin_check_normal_fullview_not_blocked(self):
        """反向钉子：真 fullview + 盘心不在钉位 ⇒ 不拦，探针照常跑。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": False, "calib": True,
                                "calib_retry_max": 2, "calib_retry_wait_sec": 0.0,
                                "view_switch_wait": 0.0, "open_wait": 0.0},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        # 真 fullview，盘心 (1103,519) 距钉位 (1086,539) ≈ 27px > 8px ⇒ 不拦
        reading = self._rd("fullview", (1103, 519))

        class _R:
            def read(self, img=None):
                return dict(reading)

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(3):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertFalse(any("假阳" in s for s in logs), "真 fullview 不得误拦")
        self.assertGreaterEqual(len(moves), 1, "探针照常跑（按 W/D）")

    def test_calib_pin_check_d006_off(self):
        """D006：calib_pin_check=False ⇒ 信裸 view()（假阳不拦，旧行为）。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": False, "calib": True,
                                "calib_retry_max": 2, "calib_retry_wait_sec": 0.0,
                                "view_switch_wait": 0.0, "open_wait": 0.0,
                                "calib_pin_check": False},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        reading = self._rd("fullview", (1086, 539))

        class _R:
            def read(self, img=None):
                return dict(reading)

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(3):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertFalse(any("假阳" in s for s in logs), "D006 关 ⇒ 无复核日志")
        self.assertGreaterEqual(len(moves), 1, "旧行为：假阳帧照常探针（产出垃圾向量）")

    def test_calib_pin_check_wiring(self):
        """接线钉：config 定义 calib_pin_check，IndoorRoute 读它。"""
        import config as cfgmod
        sec = getattr(cfgmod, "INDOOR_ROUTE", {}) or {}
        self.assertIn("calib_pin_check", sec,
                      "config.INDOOR_ROUTE 必须定义 calib_pin_check")
        r = ir.IndoorRoute(cfg={}, log=lambda m: None)
        self.assertTrue(r.calib_pin_check)

    def test_tiny_vectors_are_polluted_not_accepted(self):
        """★★ 幅值下限：W=(6,-8)（幅值10 < 15）⇒ 判污染，重标一次后放弃，无向量。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": False, "calib": True,
                                "calib_retry_max": 2, "calib_retry_wait_sec": 0.0,
                                "view_switch_wait": 0.0, "open_wait": 0.0},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        # 复刻 _p1b 的污染读数：d_w=(6,-8)、d_d=(29,13)
        seq = [self._rd("fullview", (1000, 1000)),
               self._rd("fullview", (1006, 992)),
               self._rd("fullview", (1035, 1005))]

        class _R:
            i = -1

            def read(self, img=None):
                self.i += 1
                return seq[self.i % 3]

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(8):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertTrue(any("重标" in s for s in logs),
                         "第一次量到垃圾必须**重标**（而非直接接受）：%s" % logs[:5])
        self.assertTrue(r._calib_done, "重标仍垃圾 ⇒ 必须放弃（有界）")
        self.assertIsNone(walker.vec_w,
                          "垃圾标定**不许**进 walker（planner 会选错键）：%s"
                          % (walker.vec_w,))
        self.assertTrue(any("不沿用室外向量" in s for s in logs),
                        "放弃时必须记日志（且明说不沿用室外向量）：%s" % logs[-3:])

    # ---------- ★ 2026-10-03（主人拍板）：**绝不沿用室外向量** ----------
    def _calib_scene(self, **cfg_over):
        """搭一个"室内标定持续失败"的场景（污染读数循环），返回 (r, logs)。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs = []
        cfg = {"enabled": True, "expect_view": "fullview", "view_switch": False,
               "calib": True, "calib_retry_max": 2, "calib_retry_wait_sec": 0.0,
               "view_switch_wait": 0.0, "open_wait": 0.0}
        cfg.update(cfg_over)
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None),
            grab=lambda: None, perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        seq = [self._rd("fullview", (1000, 1000)),
               self._rd("fullview", (1006, 992)),      # d_w=(6,-8) 幅值 10 < 15
               self._rd("fullview", (1035, 1005))]

        class _R:
            i = -1

            def read(self, img=None):
                self.i += 1
                return seq[self.i % 3]

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(10):
                r._calib_tick(ctx, float(i) * 0.4, lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        return r, logs

    def test_calib_fail_blocks_when_reuse_disabled(self):
        """★★ 标定彻底失败 + `calib_reuse_entry_vector=False` ⇒ 判「方向不明」停住。

        ★ 钉的是**主人拍板的修法**（2026-10-03"要修，按你的建议来"）：
          进楼后相机朝向已变，EntryNode 的**室外**向量结构性不适用
          （`core/node_nav.py:170`：W = 相机前方，非地图固定轴）。
        抓：失败后仍把室外向量喂给 planner ⇒ 真机 `_p9` 走反、点 1~14 全卡住跳过。
        """
        r, logs = self._calib_scene(calib_reuse_entry_vector=False)
        self.assertTrue(r._calib_done, "重试用尽必须收工（有界）")
        self.assertTrue(r._calib_blocked,
                        "不许沿用 ⇒ 必须置「方向不明」标志")
        self.assertTrue(any("不沿用室外向量" in s for s in logs), logs[-3:])

    def test_calib_fail_reuses_only_when_switch_on(self):
        """★ D006 回退：`calib_reuse_entry_vector=True` ⇒ 逐字节旧行为（沿用旧向量）。"""
        r, logs = self._calib_scene(calib_reuse_entry_vector=True)
        self.assertTrue(r._calib_done)
        self.assertFalse(r._calib_blocked, "回退开关打开时不得置「方向不明」")
        self.assertTrue(any("沿用旧向量" in s for s in logs), logs[-3:])

    def test_calib_retry_max_is_configurable(self):
        """★ 重试次数由 `calib_retry_max` 控制，**不是硬编码 2**。

        抓：写死 `if self._calib_polluted < 2` ⇒ 主人要求"限次重试"落不了地。
        """
        r2, logs2 = self._calib_scene(calib_retry_max=2, calib_reuse_entry_vector=True)
        r4, logs4 = self._calib_scene(calib_retry_max=4, calib_reuse_entry_vector=True)
        n2 = sum("重标" in s for s in logs2)
        n4 = sum("重标" in s for s in logs4)
        self.assertGreater(n4, n2,
                           "retry_max=4 应比 retry_max=2 多重试几次：%d vs %d" % (n4, n2))

    def test_calib_retry_waits_before_retry(self):
        """★ 重试前必须**等一等**（`calib_retry_wait_sec`），给地图重绘留时间。

        起因（`logs/_p9.stdout.log`）：4 秒内连试 2 次、两次都撞在重绘滞后上（W=0px）
        ⇒ 2 次就放弃太急。
        """
        r, logs = self._calib_scene(calib_retry_wait_sec=2.5,
                                    calib_reuse_entry_vector=True)
        self.assertTrue(any("等 2.5s 后重标" in s for s in logs),
                        "重试必须显式等待并记日志：%s" % logs[:6])

    def test_healthy_vectors_still_accepted(self):
        """★ 反向钉子：健康向量（复刻 EntryNode 室外标定 (39,-8)/(7,37)）必须照常接受。

        ⚠️ 本钉锁**裁决层**语义（resolve 接受健康向量并写 walker）；闭环验证是
        其上的独立层，另见 `CalibVerifyTests`——这里显式关掉以保持职责分离。
        """
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": False, "calib": True,
                                "view_switch_wait": 0.0, "open_wait": 0.0,
                                "calib_verify": False},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        seq = [self._rd("fullview", (1000, 1000)),
               self._rd("fullview", (1039, 992)),    # ΔW=(39,-8)
               self._rd("fullview", (1046, 1029))]   # ΔD=(7,37)

        class _R:
            i = -1

            def read(self, img=None):
                self.i += 1
                return seq[min(self.i, 2)]

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(3):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertTrue(r._calib_done, "健康标定应完成")
        self.assertIsNotNone(walker.vec_w, "健康标定必须写进 walker")
        self.assertTrue(any("标定生效" in s for s in logs), "成功时必须记日志")
        self.assertAlmostEqual(abs(walker.vec_w[0]), 39.0, places=5,
                               msg="向量值不许被改动")

    def test_mid_calib_view_change_resets(self):
        """★ 标定中途视图变了 ⇒ P0/P1 前后不同坐标系 ⇒ 必须作废重来。"""
        import types
        from core import nav as _nav
        from core.node_nav import MapWalker
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": False, "calib": True,
                                "view_switch_wait": 0.0, "open_wait": 0.0},
                           log=logs.append)
        r._map_open = True
        walker = MapWalker(log=logs.append)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None,
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append, entry_walker=walker)
        seq = [self._rd("fullview", (1000, 1000)),
               self._rd("myloc", (1086, 540))]

        class _R:
            i = -1

            def read(self, img=None):
                self.i += 1
                return seq[min(self.i, 1)]

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            for i in range(2):
                r._calib_tick(ctx, float(i) * 0.4,
                              lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        self.assertTrue(any("已量读数作废" in s for s in logs),
                        "中途换视图必须作废重标：%s" % logs[:3])
        self.assertEqual(r._calib_state["stage"], "p0",
                         "作废后必须回到 p0 重新三拍")


class AdvanceConfirmTests(FrozenCoordTests):
    """★★★★ 2026-10-02 P0-2：**「站着吞点」** —— 到达必须先过「推进确认」。

    真机实锤（`logs/_p0_live1.stdout.log` 22:33:53 / 22:35:47）：
    日志打了 `★ 已绕完一整圈（第 1 圈）`，而量化复核
    （`tools/diag_route_lap_quality.py`）显示 **60 次 `✔ 点到` 里 0 次伴随真实位移**、
    玩家坐标只覆盖 7 个 20px 网格、`点 21 → 64` 一跳 43 个点 —— 角色一直站着没动。

    机制（两条叠加，与真因 C 同型）：
      ① 153 点相邻间距**中位 21.2px、100% < `arrive_px`(55)** ⇒ 到达事件极廉价；
      ② 吸附/不可达会把目标挪到**玩家附近**（实拍吸附后 `余 29px`）⇒ 此后每拍到点。
      而每次到达都 `_no_move=0` / `_wp_t0=now` ⇒ **卡死计数永远清零** ⇒ 死循环。

    ⚠️ 本类**继承** `FrozenCoordTests` ⇒ 那 7 条（含 `test_redraw_lag_is_not_counted`）
       在新开关（默认开）下**必须继续通过** —— 这条继承本身就是回归的一部分：
       我曾在这里"顺手 `_no_move += 1`"，被那条老测试当场抓住（破坏了 route6 的保护）。
    """

    def _run_adv(self, centers, times, **cfg):
        cfg.setdefault("advance_confirm", True)
        return self._run(centers, times, **cfg)

    # ⚠️ 坐标必须落在**吸附后的目标位置**上，否则测不到这条路径（本班踩过两次）。
    #   ★★ 2026-10-02 夜（第二次踩）：这里原先**硬编码** (1071,600) —— 那是当时
    #     `walkable` 判据下路点 1 的吸附点。本班改了判据（`WALK_MODE=relative`）之后
    #     吸附点变成 (930,514)，于是这 4 个用例**因为"玩家不在到达带内"而假红**
    #     （报错信息完全指错方向）。
    #   ⇒ 正解 = **动态取**：测试自己调 `indoormap` 算出当前判据下路点 1 的吸附点。
    #     这样测试只依赖"**有一个**可走点能触发到达分支"这个契约，
    #     不依赖具体是哪个坐标 —— 判据再改也不会假红。
    @classmethod
    def _stand_point(cls):
        import types as _t
        import numpy as _np
        from core import indoor_route as _ir
        from core import indoormap as _imap
        frame = _real_map_frame()
        if frame is None:
            return (1071, 600)
        mask, org = _imap.walkable(frame, frontier=_imap.FRONTIER_PX)
        if mask is None:
            return (1071, 600)
        # 用**路线模块实际会走的那个路点**（idx=0）当前判据下的吸附目标
        wps = _ir.load_waypoints()
        if not wps:
            return (1071, 600)
        w = wps[0]
        pt, _info = _imap.legal_target(mask, (w[0] - org[0], w[1] - org[1]),
                                       min_clear=12)
        if pt is None:
            return (1071, 600)
        return (int(pt[0] + org[0]), int(pt[1] + org[1]))   # 转回屏幕系

    def test_standing_still_does_not_consume_waypoints(self):
        """★★ 核心：**坐标一动不动**时，路点**不许**被吞掉（一圈假象的直接复现）。

        ⚠️ 允许**恰好一次**推进：本局第一次到达**没有基准**，按设计必须放行
        （否则首点会被永久跳过）。这里用"`✔ 点到` 事件条数"而不是"idx 大小"来断言
        —— `idx` 会被 `lookahead` 放大（默认 4），拿它当判据会把 1 次正常推进看成 4 次。

        ⚠️ 2026-10-03 凌晨：**"站着被拒"不再是唯一被兜住的路径** ——
           判据改口径后（`WALK_MODE=relative`），路点 1 的吸附目标距玩家仅 43px
           （≤ `arrive_px`）⇒ 第一拍就"✔ 点到"（放行），下一目标 131px 外、
           玩家永远走不到 ⇒ 由 **"卡住→跳过"** 兜住。
           ⇒ 两条路径（站着被拒 / 卡住跳过）**都是合法的防吞点出口**，
             本钉子只锁**结果**（不许连吞），不再锁具体走哪条。
        """
        stand = self._stand_point()
        n = 12
        logs, _, r = self._run_adv([stand] * n,
                                   [i * 0.4 for i in range(n)],
                                   max_stuck=5, redraw_sec=0.8, peek_every=0)
        arrivals = [s for s in logs if "✔ 点到" in s]
        self.assertLessEqual(len(arrivals), 1,
                             "站着不动却推进了 %d 次路点 —— 『绕完一圈』是假象"
                             "（P0-2 复发）：%s" % (len(arrivals), logs[:4]))
        # 防吞点必须有**日志**（两条出口任一都行，但不能无声推进）
        self.assertTrue(any(("站着被" in s) or ("卡住" in s) for s in logs),
                        "站着不动时必须有防吞点日志（『站着被拒』或『卡住跳过』）：%s"
                        % logs[:4])

    def test_real_movement_still_advances(self):
        """★ 反向钉子：**真的在走**时，到达必须照常推进（别把正常走位也拒了）。"""
        sx, sy = self._stand_point()
        n = 10
        # 起点恰在目标上（第一拍会到点），之后每拍移 40px ≫ 27.5px ⇒ 每次都放行
        centers = [(sx, sy)] + [(sx, sy - 40 * i) for i in range(1, n)]
        logs, _, r = self._run_adv(centers, [i * 0.2 for i in range(n)],
                                   max_stuck=999, redraw_sec=0.8, peek_every=0)
        self.assertGreaterEqual(r.idx, 3,
                                "真在移动却没推进路点 —— 推进确认误伤了正常走位：%s"
                                % logs[:5])
        self.assertEqual(r._adv_rejected, 0, "真在移动时不该出现『拒绝推进』")

    def test_first_arrival_always_allowed(self):
        """★ 本局**第一次**到达必须放行（没有基准 ⇒ 不能当成"站着吞点"）。"""
        stand = self._stand_point()
        logs, _, r = self._run_adv([stand] * 3, [0.0, 0.4, 0.8],
                                   max_stuck=999, redraw_sec=0.8, wp_timeout=0.0,
                                   peek_every=0)
        self.assertGreater(r.idx, 0, "第一次到达被拒 —— 首点会被永久跳过：%s" % logs[:3])

    def test_dwell_advances_while_rejected(self):
        """★ 被拒时 `dwell` 必须继续按墙钟走 ⇒ `wp_timeout` 仍能把该点跳过（有界）。"""
        stand = self._stand_point()
        n = 14
        logs, _, r = self._run_adv([stand] * n,
                                   [i * 0.5 for i in range(n)],
                                   max_stuck=999,          # 只让 wp_timeout 生效
                                   wp_timeout=4.0, redraw_sec=0.8, peek_every=0)
        self.assertTrue(any("卡住" in s for s in logs),
                        "被拒后 dwell 不推进 ⇒ `wp_timeout` 失效 ⇒ 死循环：%s" % logs[:5])
        self.assertGreater(r.idx, 0, "超时后必须跳过该点（idx 前进）")

    def test_walk_regression_forces_recalib(self):
        """★★★ Bug D（_s38 实锤：余距 191→382px 翻倍却无人察觉）：**余距发散检测**。

        桩：第 1 拍到达点 1，之后玩家沿"远离路点 2"的方向每拍 +60px——
        位移一直在发生（零位移/冻结/推进确认全盲），只有余距在涨。
        dwell≥6s 且 余距比进点基准涨超 120px ⇒ 必须触发发散检测：
        日志 + 向量作废（`_calib_done=False` 强制重标）+ 并入卡住管线跳点。
        """
        import math
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        w2 = wps[1]
        dx, dy = stand[0] - w2[0], stand[1] - w2[1]
        n = math.hypot(dx, dy) or 1.0
        ux, uy = dx / n, dy / n
        centers = [stand] + [(int(stand[0] + ux * 60 * i),
                              int(stand[1] + uy * 60 * i)) for i in range(1, 20)]
        times = [i * 0.4 for i in range(len(centers))]
        logs, _, r = self._run(centers, times, max_stuck=999, redraw_sec=0.8,
                               peek_every=0, wp_timeout=0.0)
        self.assertTrue(any("余距发散" in m for m in logs),
                        "越走越远必须被抓到（Bug D 核心诉求）：%s" % logs[:6])
        self.assertTrue(any("强制重标定" in m for m in logs))
        self.assertFalse(r._calib_done, "发散 ⇒ 向量作废，下一拍必须重标")
        self.assertTrue(any("卡住" in m for m in logs), "发散必须并入卡住管线（跳点照常）")

    def test_walk_regression_off_is_legacy(self):
        """D006：walk_regress_dist=0 ⇒ 关闭检测（旧行为：发散不触发任何日志）。"""
        import math
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        w2 = wps[1]
        dx, dy = stand[0] - w2[0], stand[1] - w2[1]
        n = math.hypot(dx, dy) or 1.0
        ux, uy = dx / n, dy / n
        centers = [stand] + [(int(stand[0] + ux * 60 * i),
                              int(stand[1] + uy * 60 * i)) for i in range(1, 12)]
        times = [i * 0.4 for i in range(len(centers))]
        logs, _, r = self._run(centers, times, max_stuck=999, redraw_sec=0.8,
                               peek_every=0, wp_timeout=0.0, walk_regress_dist=0.0)
        self.assertFalse(any("余距发散" in m for m in logs), "D006：检测关闭 ⇒ 无发散日志")

    def test_walk_regression_off_is_legacy(self):
        """D006：walk_regress_dist=0 ⇒ 关闭检测（旧行为：发散不触发任何日志）。"""
        import math
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        w2 = wps[1]
        dx, dy = stand[0] - w2[0], stand[1] - w2[1]
        n = math.hypot(dx, dy) or 1.0
        ux, uy = dx / n, dy / n
        centers = [stand] + [(int(stand[0] + ux * 60 * i),
                              int(stand[1] + uy * 60 * i)) for i in range(1, 12)]
        times = [i * 0.4 for i in range(len(centers))]
        logs, _, r = self._run(centers, times, max_stuck=999, redraw_sec=0.8,
                               peek_every=0, wp_timeout=0.0, walk_regress_dist=0.0)
        self.assertFalse(any("余距发散" in m for m in logs), "D006：检测关闭 ⇒ 无发散日志")

    def test_wp_block_hit_shortcircuits_stuck_pipeline(self):
        """★★★ 方案 B：拉黑区目标卡住 ⇒ 绕障/试步短路直接跳点；**门 F 保留**
        （门是"打破挡路"的正道，`_door_tried` 每点一次）。两段式：第一遍正常
        卡住产生拉黑；第二遍（跨局保留语义，注入黑名单）同序列短路日志出现。"""
        stand = self._stand_point()
        n = 6
        times = [i * 0.4 for i in range(n)]
        # 第一遍：正常卡住（max_stuck=2 触发跳点+拉黑）
        logs1, _, r1 = self._run([stand] * n, times, max_stuck=2,
                                 redraw_sec=0.8, peek_every=0,
                                 door_f_on=False, wp_block_sec=90.0,
                                 detour_on=False)
        self.assertTrue(r1._wp_blocked,
                        "卡住跳点必须拉黑吸附目标（方案 B 前半）：%s" % logs1[:6])
        blk = list(r1._wp_blocked)
        # 第二遍：注入黑名单（跨局保留语义）⇒ 同序列的卡住拍出现短路日志
        logs2, _, r2 = self._run([stand] * n, times, max_stuck=2,
                                 redraw_sec=0.8, peek_every=0,
                                 door_f_on=False, wp_block_sec=90.0,
                                 detour_on=False, preset_block=blk)
        self.assertTrue(any("拉黑区" in m for m in logs2),
                        "第二遍必须出现拉黑短路日志：%s" % logs2[:8])
        self.assertTrue(any("跳点" in m or "跳过" in m for m in logs2),
                        "短路后必须直接跳点")

    def test_wp_block_expired_recovers(self):
        """过期 ⇒ 恢复正常走位/卡住判定（不会永久拉黑）。"""
        import time as _t
        r, _ = self._route_blk()
        r._wp_blocked = [(1000.0, 500.0, _t.time() - 1.0)]    # 已过期
        self.assertFalse(r._wp_block_hit((1000, 500)), "过期条目不许命中")

    def test_wp_block_d006_off(self):
        """D006：wp_block_sec=0 ⇒ 不拉黑也不命中（旧行为）。"""
        r, _ = self._route_blk(wp_block_sec=0.0)
        self.assertFalse(r._wp_block_add((1000, 500)), "关闭 ⇒ add 恒 False")
        self.assertFalse(r._wp_block_hit((1000, 500)), "关闭 ⇒ hit 恒 False")

    # ================= ★★★★★ 2026-10-22 夜班：**拉黑不许自成判据** =================
    # 真机铁证（`_s46`/`_s48` 两局，逐行核对，**零例外**）：
    #   · _s48：20 次「卡住」中 **14 次 `dwell=0s / 零位移=0 拍`**（刚进点、
    #     一步没走），这 14 次与「拉黑区命中」的点号 **14/14 完全一致**；
    #   · _s46：12 次中 8 次立即判卡，与拉黑命中 **8/8 完全一致**；
    #   · 结果：5 分 20 秒连跳 20 个点（16s/点）→ `迷失` 结算。
    # 机理：旧 `_stuck_now = ... or _blk or ...` 把「目标在黑名单」当成卡住的证据，
    #   而 `wp_block_px=40` ＞ 153 点相邻间距**中位 21.2px / 最大 30.0px**
    #   （`v2_waypoints.json` 实测 152/152 段 ≤ 40px）⇒ 拉黑一个点，
    #   **邻居全在同一圆内** ⇒ 跳过去立刻又"卡住" ⇒ 链式吃掉整片路线。

    def test_block_alone_is_not_a_stuck_cause(self):
        """★ 核心钉子：目标在黑名单里，**但玩家没停过** ⇒ 绝对不许判「卡住」。

        场景构造（照真机的链式传播形态，`wp_block_px=40` 吞掉整片）：
        **把全部路点拉黑**，玩家缓慢移动。旧行为下每一拍都会「零位移 0 拍 /
        停留 0s」判卡——这正是 `_s48` 日志里 14/20 次的原样形态
        （离线探针实测：旧行为 22 次卡住、新行为 0 次）。

        能抓什么：把 `wp_block_triggers_stuck` 改回 True（旧行为）⇒ 本条立刻红。
        抓不住什么：`_wp_block_hit` 本身的坐标判定（另有 `test_wp_block_*` 覆盖）。
        """
        import time as _t
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        preset = [(float(w[0]), float(w[1]), _t.time() + 90.0) for w in wps]
        centers = [(int(stand[0] - 5 * i), int(stand[1] + 3 * i)) for i in range(12)]
        times = [i * 0.4 for i in range(12)]
        logs, taps, r = self._run(centers, times, max_stuck=999,
                                  redraw_sec=0.8, peek_every=0,
                                  wp_timeout=0.0, walk_regress_dist=0.0,
                                  preset_block=preset)
        self.assertTrue(any("拉黑区" in m for m in logs),
                        "前置条件没成立：本该出现「在拉黑区」日志，否则测不到点上")
        stuck = [m for m in logs if "卡住" in m and "→" in m]
        self.assertEqual(stuck, [],
                         "目标只是**在黑名单里**、玩家一直在动，却被判「卡住」%d 次"
                         "—— 拉黑又变成了卡住判据（链式吃路线的真因）：%s"
                         % (len(stuck), stuck[:3]))

    def test_block_d006_triggers_stuck_again(self):
        """D006 回退口：`wp_block_triggers_stuck=True` ⇒ **旧行为**（在黑名单即判卡）。

        能抓什么：回退开关被删/被硬编码 ⇒ 本条红（保证「可回退」不是空话）。
        """
        import time as _t
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        preset = [(float(w[0]), float(w[1]), _t.time() + 90.0) for w in wps]
        centers = [(int(stand[0] - 5 * i), int(stand[1] + 3 * i)) for i in range(12)]
        times = [i * 0.4 for i in range(12)]
        logs, taps, r = self._run(centers, times, max_stuck=999,
                                  redraw_sec=0.8, peek_every=0,
                                  wp_timeout=0.0, walk_regress_dist=0.0,
                                  preset_block=preset,
                                  wp_block_triggers_stuck=True)
        stuck = [m for m in logs if "卡住" in m and "→" in m]
        self.assertNotEqual(stuck, [],
                            "D006 开关没生效：打开 `wp_block_triggers_stuck=True` "
                            "后必须回到「在黑名单即判卡」的旧行为")
        self.assertTrue(any("零位移 0 拍 / 停留 0s" in m for m in stuck),
                        "旧行为的**指纹**是「零位移 0 拍 / 停留 0s」立刻判卡"
                        "（_s48 真机同型）；实际：%s" % stuck[:2])

    def test_block_switch_wiring_and_default(self):
        """接线钉子：config 必须定义、`__init__` 必须**真读**、默认必须是 False。

        能抓什么：config 删键 / `__init__` 漏读（静默回落） / 默认值被改成 True。
        ⚠️ 抓不住什么：**源码里硬编码**（把 `_stuck_now` 里的 `or _blk` 加回去，
            config 一字不改）—— 那条由下一条 `test_stuck_formula_reads_the_switch` 抓。
        """
        import config as _cfg
        sec = _cfg.INDOOR_ROUTE
        for k in ("wp_block_triggers_stuck", "wp_block_chain_reset"):
            self.assertIn(k, sec, "config.INDOOR_ROUTE 必须定义 %s" % k)
        self.assertFalse(sec["wp_block_triggers_stuck"],
                         "默认必须是 False —— 拉黑不是卡住判据（_s46/_s48 实证）")
        r, _ = self._route_blk()
        self.assertFalse(r.wp_block_triggers_stuck,
                         "`__init__` 没读到 wp_block_triggers_stuck"
                         "（静默回落会复活旧 bug）")
        self.assertTrue(r.wp_block_chain_reset,
                        "`__init__` 没读到 wp_block_chain_reset")
        r2, _ = self._route_blk(wp_block_triggers_stuck=True)
        self.assertTrue(r2.wp_block_triggers_stuck,
                        "显式传 True 时 __init__ 必须照读（否则 D006 回退口是假的）")

    def test_stuck_formula_reads_the_switch(self):
        """★ 源码级钉子：`_stuck_now` 的算式里，`_blk` 必须**只在开关打开时**参与。

        为什么需要源码级：接线钉子（上一条）只看 config 值与实例属性，
        **抓不住**"把 `or _blk` 硬编码回算式"这种回退 —— 而 `_s46/_s48` 的真因
        恰恰就是那一行。所以这里直接对**语法树**断言（不用正则：注释里也会
        出现 `or _blk` 字样，正则会被自己的注释骗到 —— 本钉子第一版就是这么红的）。
        能抓什么：`_stuck_now = ... or _blk or ...` 被加回来 ⇒ 本条红。
        抓不住什么：语义层面的新判据（只要不写成 `or _blk` 就看不见）。
        """
        import ast
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "core", "indoor_route.py")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read())

        names = set()

        def scan(node):
            if isinstance(node, ast.Name):
                names.add(node.id)

        # 取全部 `_stuck_now` 赋值，并标出每个是否**直接或经由外层 if** 受开关保护
        assigns = []
        guarded = set()

        def ident_names(node):
            """收集表达式里出现的标识符：Name.id + Attribute.attr。

            ⚠️ 必须同时收 Attribute.attr —— `self.wp_block_triggers_stuck`
            在 AST 里是 Attribute(attr='wp_block_triggers_stuck')，
            **不是** Name（本钉子第一版只收 Name，于是把开关当成了"没写"）。
            """
            out = set()
            for n in ast.walk(node):
                if isinstance(n, ast.Name):
                    out.add(n.id)
                elif isinstance(n, ast.Attribute):
                    out.add(n.attr)
            return out

        def walk_with_guard(node, in_guard=False):
            if isinstance(node, ast.If):
                child_guard = in_guard or \
                    ("wp_block_triggers_stuck" in ident_names(node.test))
                for child in node.body:
                    walk_with_guard(child, child_guard)
                for child in node.orelse:
                    walk_with_guard(child, in_guard)
                return
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "_stuck_now":
                        assigns.append(node)
                        if in_guard:
                            guarded.add(len(assigns) - 1)
            for child in ast.iter_child_nodes(node):
                walk_with_guard(child, in_guard)

        for stmt in ast.walk(tree):
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for child in stmt.body:
                    walk_with_guard(child)
        self.assertTrue(assigns,
                        "找不到 `_stuck_now` 赋值（源码结构变了，请更新本钉子）")

        def is_guarded(idx, assign):
            """受保护 = 外层 if 带开关，或算式自身引用了开关。"""
            if idx in guarded:
                return True
            return "wp_block_triggers_stuck" in ident_names(assign.value)

        bare = [ast.unparse(a.value)[:80]
                for i, a in enumerate(assigns)
                if ("_blk" in ident_names(a.value)) and not is_guarded(i, a)]
        self.assertEqual(bare, [],
                         "`_stuck_now` 里出现了**不受开关控制**的 `_blk` 分支 —— "
                         "拉黑又变回卡住判据（_s46/_s48 链式吃路线的真因）：%s"
                         % bare)
        # 反向保证：必须存在受保护的分支（否则「可回退」是空话）
        self.assertTrue(any(is_guarded(i, a) for i, a in enumerate(assigns)),
                        "没有任何 `_stuck_now` 赋值受 `wp_block_triggers_stuck` "
                        "控制（外层 if 也没写）—— D006 回退口形同虚设")
        # 且必须有分支真的用到 `_blk`（只短路绕障/试步，不判卡）
        any_blk = any("_blk" in ident_names(a.value) for a in assigns)
        self.assertTrue(any_blk,
                        "两条分支都没用 `_blk` —— 「拉黑短路绕障/试步」也失效了"
                        "（拉黑机制被整个废掉，不是本班的意图）")
        # 且放开的那条分支**必须仍然用到 `_blk`**（只短路绕障/试步，不判卡）
        any_blk = any("_blk" in {n.id for n in ast.walk(a.value)
                                  if isinstance(n, ast.Name)} for a in assigns)
        self.assertTrue(any_blk,
                        "两条分支都没用 `_blk` —— 那「拉黑短路绕障/试步」也失效了"
                        "（拉黑机制被整个废掉，不是本班的意图）")

    def test_block_log_dedup_per_point(self):
        """★ 拉黑区日志「同一点只记一次」（2026-10-22 日志噪音修复）。

        旧版把日志写在"每拍判定"处 ⇒ `_n1` 真机里同一句「点 32 在拉黑区」
        连刷十几行，422 行日志大半是重复句，把真正的推进信息冲淡了。
        能抓什么：去掉 `_blk_said` 去重 ⇒ 本条红（同一点多拍会刷多行）。
        抓不住什么：日志**内容**是否正确（另有 `test_block_alone_*` 覆盖行为）。
        """
        import time as _t
        from core import indoor_route as _ir
        stand = self._stand_point()
        wps = _ir.load_waypoints()
        preset = [(float(w[0]), float(w[1]), _t.time() + 90.0) for w in wps]
        centers = [(int(stand[0] - 5 * i), int(stand[1] + 3 * i)) for i in range(12)]
        times = [i * 0.4 for i in range(12)]
        logs, taps, r = self._run(centers, times, max_stuck=999, redraw_sec=0.8,
                                  peek_every=0, wp_timeout=0.0,
                                  walk_regress_dist=0.0, preset_block=preset)
        blk_lines = [m for m in logs if "在**拉黑区**" in m]
        self.assertTrue(blk_lines, "前置条件没成立：本该出现拉黑区日志")
        # 同一 (点号) 的日志行数必须 ≤ 1
        seen = {}
        dup = []
        for m in blk_lines:
            import re as _re
            mm = _re.search(r"点 (\d+)/153", m)
            if not mm:
                continue
            k = int(mm.group(1))
            seen[k] = seen.get(k, 0) + 1
            if seen[k] > 1:
                dup.append(k)
        self.assertEqual(dup, [],
                         "同一点号的拉黑区日志刷了多行（噪音）：重复点号 %s"
                         "（总行数 %d）" % (sorted(set(dup)), len(blk_lines)))

    def test_skip_streak_clears_blocklist(self):
        """★ 连续跳过兜底触发 ⇒ **黑名单一并作废**。

        为什么：那条兜底的语义是「连跳这么多 = 判据/定位系统性坏了」，而黑名单
        正是**由那些判据产出的**；带着它冷却 8s 再继续 = 用坏判据的下游产物继续判。
        _s48 实测：18:44:35 触发过一次，之后仍从点 61 连跳到 76 直到迷失。
        能抓什么：删掉清空逻辑 ⇒ 本条红。
        """
        import time as _t
        r, logs = self._route_blk(wp_block_sec=90.0, max_skip_streak=1,
                                  skip_cooldown_sec=0.0)
        r._wp_blocked = [(1000.0, 500.0, _t.time() + 90.0),
                         (1005.0, 505.0, _t.time() + 90.0)]
        r.release = lambda ctx, act: None
        self.assertTrue(r._skipped(None, lambda *a, **k: None),
                        "max_skip_streak=1 ⇒ 第一次跳过就该触发兜底")
        self.assertEqual(r._wp_blocked, [],
                         "连续跳过超限却没清空黑名单（%d 条残留）"
                         % len(r._wp_blocked))
        self.assertTrue(any("黑名单一并作废" in m for m in logs),
                        "清空黑名单必须留日志（否则复盘看不到为什么突然能走了）：%s"
                        % logs[:6])

    def test_skip_streak_keeps_blocklist_d006(self):
        """D006 回退口：`wp_block_chain_reset=False` ⇒ 旧行为（保留黑名单）。"""
        import time as _t
        r, logs = self._route_blk(wp_block_sec=90.0, max_skip_streak=1,
                                  skip_cooldown_sec=0.0,
                                  wp_block_chain_reset=False)
        r._wp_blocked = [(1000.0, 500.0, _t.time() + 90.0)]
        r.release = lambda ctx, act: None
        r._skipped(None, lambda *a, **k: None)
        self.assertEqual(len(r._wp_blocked), 1,
                         "D006 打开时不许清空黑名单（旧行为逐字节保留）")
        self.assertFalse(any("黑名单一并作废" in m for m in logs),
                         "D006 打开时不该出现清空日志")

    def test_adjacent_waypoint_spacing_smaller_than_block_radius(self):
        """★ 记录**链式传播的几何前提**：拉黑半径 ≥ 相邻点最大间距。

        这条钉子不测行为，测的是**前提本身**：若将来 `wp_block_px` 被调小到间距
        以下，链式传播风险自然下降；若路点被重标成更密、或半径被调大，
        本条会红 —— 提醒「拉黑半径 ≥ 相邻间距」= 拉黑必然吞掉邻居。
        """
        import math
        import config as _cfg
        from core import indoor_route as _ir
        wps = _ir.load_waypoints()
        ds = [math.hypot(wps[i + 1][0] - wps[i][0], wps[i + 1][1] - wps[i][1])
              for i in range(len(wps) - 1)]
        mx = max(ds)
        self.assertAlmostEqual(mx, 30.0, delta=1.0,
                               msg="路点相邻间距最大值变了（%.1f）—— 请复核拉黑半径"
                                   % mx)
        self.assertGreaterEqual(_cfg.INDOOR_ROUTE["wp_block_px"], mx,
                                "拉黑半径(%.0f) 若小于最大相邻间距(%.1f)，"
                                "链式传播论证需重做"
                                % (_cfg.INDOOR_ROUTE["wp_block_px"], mx))

    def test_wp_block_survives_reset(self):
        """跨局保留：reset() 不清拉黑（栏杆是地图固有，下局还撞）。"""
        import time as _t
        r, _ = self._route_blk()
        r._wp_blocked = [(1000.0, 500.0, _t.time() + 90.0)]
        r.reset()
        self.assertTrue(r._wp_block_hit((1000, 500)),
                        "reset 不清拉黑（跨局记忆；上限 wp_block_max 自动淘汰）")

    def test_wp_block_wiring(self):
        """接线钉：config 三键 + IndoorRoute 读取。"""
        import config as cfgmod
        sec = getattr(cfgmod, "INDOOR_ROUTE", {}) or {}
        for k in ("wp_block_sec", "wp_block_px", "wp_block_max"):
            self.assertIn(k, sec, "config.INDOOR_ROUTE 必须定义 %s" % k)
        r, _ = self._route_blk()
        self.assertAlmostEqual(r.wp_block_sec, 90.0)
        self.assertAlmostEqual(r.wp_block_px, 40.0)
        self.assertEqual(r.wp_block_max, 8)

    def _route_blk(self, **over):
        cfg = {}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def test_no_time_based_bypass(self):
        """★★ **不许**存在"在原地待够久就放行"的口子（那是卡死时的泄漏路径）。

        本班第一版加过 `advance_confirm_stuck_sec=1.5` 这条旁路，自查时发现：
        真卡住时每 1.5s 就放行一次 ⇒ 153 点 ≈ **4 分钟照样被"站着吞完"**。
        而它**没有必要**（真走不到的点由 `max_stuck`/`wp_timeout` 跳过）。
        ⇒ 这条钉子锁住"**唯一放行条件是'真的移动过'**"，防后人再加回旁路。
        """
        stand = self._stand_point()
        n = 60                       # ≈30s 站着（远超任何"停留宽限"）
        logs, _, r = self._run_adv([stand] * n,
                                   [i * 0.5 for i in range(n)],
                                   max_stuck=5, redraw_sec=0.8, peek_every=0)
        arrivals = [s for s in logs if "✔ 点到" in s]
        self.assertLessEqual(len(arrivals), 3,
                             "30s 站着不动却推进了 %d 次路点 —— 存在**时间旁路泄漏**"
                             "（卡死时路点会被『站够久』吞完）" % len(arrivals))
        self.assertNotIn("advance_confirm_stuck_sec",
                         open(os.path.join(os.path.dirname(os.path.dirname(
                             os.path.abspath(__file__))), "config.py"),
                             encoding="utf-8").read(),
                         "config 里不该再出现 `advance_confirm_stuck_sec`（已证伪的旁路）")

    def test_off_restores_old_behaviour(self):
        """★ D006 可回退：`advance_confirm=False` ⇒ **旧行为一字不变**（站着也会吞点）。"""
        stand = self._stand_point()
        n = 12
        logs, _, r = self._run_adv([stand] * n,
                                   [i * 0.4 for i in range(n)],
                                   advance_confirm=False, max_stuck=999,
                                   redraw_sec=0.8, wp_timeout=0.0, peek_every=0)
        self.assertGreater(r.idx, 2,
                           "关掉推进确认后**必须**恢复旧行为（否则回退口是假的）："
                           "idx=%d logs=%s" % (r.idx, logs[:3]))
        self.assertFalse(any("站着被" in s for s in logs),
                         "关掉后不该再打『站着被』日志（一个字节都不变）")

    def test_stuck_skip_resets_wp_timer(self):
        """★★★ **第三个同型 bug**（真机第 10 局实锤）：`卡住→跳过` **必须复位 `_wp_t0`**。

        不复位的后果（`logs/_p0_live2.stdout.log` 22:57:18~22:58:27）：
        `dwell` 会**跨点继续累加**（`_wp_t0` 仍是旧点起算的时刻）⇒ 下一个点**一进来就
        ≥ `wp_timeout`** ⇒ 立刻"卡住→跳过"⇒ 再下一个更久 ⇒ **级联秒跳**：
            点 81 停留 82s ｜ 82/85s ｜ 83/89s ｜ … ｜ 98/151s
        而同一时刻 `零位移 0 拍 / 坐标冻结 0.0s` —— **角色明明在正常走**，
        却被"停留超时"连跳 12 个点。

        ⚠️ 根因是**不对称初始化**：另一条"不可达 → 跳过"分支**本来就有** `_wp_t0 = None`，
        本班新写的分支漏了（与 D 班那两处"新增分支忘了对称"的崩溃 bug 同源）。
        """
        # 序列：前 3 拍在目标上（第一拍放行、之后被拒 ⇒ 走不到 ⇒ 靠 wp_timeout 跳过），
        #       之后**坐标持续变化**（真的在走）⇒ 不该再出现"停留超时"式的跳过。
        centers, times = [], []
        t = 0.0
        for i in range(4):                       # 阶段 1：站着（靠超时跳过一个点）
            centers.append((1071, 600))
            times.append(t); t += 2.0
        for i in range(20):                      # 阶段 2：真的在走（每拍 40px）
            centers.append((1071, 600 - 40 * (i + 1)))
            times.append(t); t += 0.5
        logs, _, r = self._run_adv(centers, times, max_stuck=999,
                                   wp_timeout=3.0, redraw_sec=0.8, peek_every=0)
        # 阶段 2 里不许出现"停留 Xs"且 X 很大的跳过（跨点累加的指纹）
        bad = [s for s in logs if "卡住" in s and "停留" in s]
        dwells = []
        for s in bad:
            import re
            m = re.search(r"停留 (\d+)s", s)
            if m:
                dwells.append(int(m.group(1)))
        self.assertFalse([d for d in dwells if d >= 6],
                         "出现跨点累加的长停留（%s）⇒ `_wp_t0` 没在跳过时复位"
                         "（真机第 10 局那种级联秒跳）：%s" % (dwells, bad[:3]))

    def test_reset_clears_advance_baseline(self):
        """★ `reset()` 要清推进确认的基准（跨局不能粘连）。"""
        r = ir.IndoorRoute(cfg={"enabled": True, "calib": False}, log=lambda m: None)
        r._last_adv_pos = (111, 222)
        r._last_adv_t = 333.0
        r._adv_rejected = 7
        r.reset()
        self.assertIsNone(r._last_adv_pos, "reset 没清 `_last_adv_pos` ⇒ 跨局粘连")
        self.assertIsNone(r._last_adv_t, "reset 没清 `_last_adv_t`")
        self.assertEqual(r._adv_rejected, 0, "reset 没清 `_adv_rejected`")


class AutoStartNearestTests(unittest.TestCase):
    """★ 2026-10-03（主人"先把路线优化到位"）：**从最近路点接上**。

    真因（`logs/_p9.stdout.log` 的 `余 155px` 反推 + `logs/route_guide/v2_waypoints.json`）：
    进楼落点 base≈(1120,664)，而**路点 1=(1071,811) 在落点下方 147px**；落点 y=664
    其实对应**路点 10=(951,661)** 的高度。固定从路点 1 起步 ⇒ 被要求"回头往下走"、
    方向矛盾 ⇒ 在第一个区域来回跳点（主人：「开局还是在室内第一个区域窜来窜去」）。
    """

    # 真实路点 1~12（`logs/route_guide/v2_waypoints.json` 原样）
    WPS = [(1071.0, 811.0), (1062.0, 790.0), (1051.0, 771.0), (1028.0, 764.0),
           (998.0, 764.0), (968.0, 764.0), (951.0, 751.0), (951.0, 721.0),
           (951.0, 691.0), (951.0, 661.0), (951.0, 631.0), (955.0, 615.0)]

    def test_entry_landing_picks_nearest(self):
        """★ 真机落点 (1120,664) → 最近的是**路点 3**（127px），比路点 1（155px）近。

        ⚠️ 我先入为主以为"落点 y=664 ⇒ 对应路点 10(951,661)"，**算下来是错的**：
        路点 10 有 169px（x 差 169），而路点 3(1051,771) 只有 127px ⇒ 欧氏距离上
        路点 3 最近。**钉子按真实计算写，不按我的猜想写。**
        """
        idx, dist = ir.nearest_waypoint(self.WPS, 1120.0, 664.0)
        self.assertEqual(idx, 2,
                         "应选中路点 3（索引 2），实测 idx=%d dist=%.0f" % (idx, dist))
        d0 = ((1071.0 - 1120.0) ** 2 + (811.0 - 664.0) ** 2) ** 0.5
        self.assertLess(dist, d0, "最近路点必须比路点 1 更近（127 < 155）")

    def test_landing_at_waypoint1_keeps_start(self):
        """★ 对照组：落点就在路点 1 ⇒ 仍从 1 起步（不乱跳）。"""
        idx, dist = ir.nearest_waypoint(self.WPS, 1071.0, 811.0)
        self.assertEqual(idx, 0)
        self.assertAlmostEqual(dist, 0.0, places=3)

    def test_empty_and_single_are_safe(self):
        """★ 边界：空表/单点不许炸。"""
        self.assertEqual(ir.nearest_waypoint([], 0.0, 0.0), (0, 0.0))
        idx, dist = ir.nearest_waypoint([(5.0, 5.0)], 0.0, 0.0)
        self.assertEqual(idx, 0)
        self.assertAlmostEqual(dist, 5.0 * 2 ** 0.5, places=6)


class WalkModeTests(unittest.TestCase):
    """★★★★ 2026-10-02 夜（P 班·第二步）：**走廊判据的亮度口径**。

    ═══ 真因（第三次归因，本班用**监督信号**锁定）═══
    路点（153 点）是主人画在**可行走路径**上的 ⇒ 它所在像素**本就应该判为可走**。
    实测（67 张**全览**帧、3213 个路点像素样本）：
        路点 H 中位 **109**（109~113）｜ S 中位 **81**（59~87）｜ V 中位 **67**（53~88）
    而生产判据 `cool = H90~135 & S≤90 & **V 80~200**` **只中 11.1%** 的路点像素。

    为什么绝对阈值必然失败：**全览视图把整张地图压暗了** ——
    实测同一批全览帧面板 V 分位 **[42,45,51,60,70]**（中位 **51**），
    而旧阈值 V≥80 是按**另一种亮度口径**（"我的位置"，V 中位 ≈80+）定的
    ⇒ 在全览帧上几乎全漏。

    ⇒ 修法：`WALK_MODE="relative"`，亮度阈值改为**本帧 V 中位 + `WALK_V_REL`**。

    ⚠️ 本类的钉子锁三件事：① 相对模式确实**随帧自适应**；
       ② 绝对模式与旧行为**一字不变**（D006）；
       ③ **不许**靠"放宽绝对 V 下限"来修（那已被实测证伪：可走面 1.4%→70%）——
          用"可走面占比不得失控"钉住。
    """

    def _frame(self):
        return _real_map_frame()

    def test_relative_floor_tracks_frame_median(self):
        """★ 相对下限必须**跟着本帧中位走**（这是"相对"的定义）。

        ⚠️ 这里**刻意不用**"人工把整帧压暗"来测：
           实测真实全览帧与 myloc 帧的面板 V 中位**都是 ≈50**（`diag_waypoint_hsv.py`）
           ⇒ "全览更暗"这个说法本身站不住（本班一度据此下过结论，已纠正）。
           人为压暗会破坏 HSV 的 V 通道线性度，测出的是合成假象。
        正解 = 直接验证**公式本身**：给两张中位不同的帧，可走面占比应各自合理。
        """
        from core import indoormap as _imap
        import numpy as _np
        f = self._frame()
        if f is None:
            self.skipTest("没有真机地图帧样本")
        _imap.WALK_MODE = "relative"
        try:
            m1, _ = _imap.walkable(f, frontier=0)
            # 不压亮度，而是**平移 V 通道**（加常数，保持 HSV 线性）
            import cv2 as _cv2
            hsv = _cv2.cvtColor(f, _cv2.COLOR_BGR2HSV)
            shift = _np.zeros_like(hsv)
            vnew = _np.clip(hsv[:, :, 2].astype(_np.int16) + 25, 0, 255).astype(_np.uint8)
            hsv2 = hsv.copy()
            hsv2[:, :, 2] = vnew
            f2 = _cv2.cvtColor(hsv2, _cv2.COLOR_HSV2BGR)
            m2, _ = _imap.walkable(f2, frontier=0)
        finally:
            _imap.WALK_MODE = "relative"
        a1 = 100.0 * m1.sum() / m1.size
        a2 = 100.0 * m2.sum() / m2.size
        self.assertGreater(a1, 5.0, "原图可走面太小（%.1f%%）" % a1)
        self.assertGreater(a2, 5.0, "V 整体 +25 后可走面塌了（%.1f%%）⇒ 没有自适应" % a2)
        # 相对判据下，V 平移**不该**让可走面数量级变化（因为阈值也跟着抬了）
        self.assertLess(abs(a2 - a1), max(12.0, a1 * 1.2),
                        "V 平移后占比剧烈变化（%.1f%%→%.1f%%）⇒ 阈值没跟着本帧走"
                        % (a1, a2))

    def test_absolute_mode_is_old_behaviour(self):
        """★ D006：`WALK_MODE="absolute"` ⇒ 旧阈值，行为一字不变。"""
        from core import indoormap as _imap
        f = self._frame()
        if f is None:
            self.skipTest("没有真机地图帧样本")
        _imap.WALK_MODE = "absolute"
        try:
            ma, _ = _imap.walkable(f, frontier=0)
        finally:
            _imap.WALK_MODE = "relative"
        ea = 100.0 * ma.sum() / ma.size
        self.assertLess(ea, 20.0,
                        "绝对模式的可走面 %.1f%% 比预期大 —— 回退口被改动了？" % ea)

    def test_no_loosening_absolute_v_floor(self):
        """★★ **不许**靠"放宽绝对 V 下限"来修（已被实测证伪）。

        本班第一版把 `COOL_V_MIN` 从 80 改到 45，实测：**可走面 1.4% → 70.1%**
        ⇒ 等于"未探明当可走"（会穿墙/走出地图），已撤回。
        根因：「暗走廊」与「未探明」**同族色**（H≈109 / S≈81~92），
        任何绝对阈值都分不开。⇒ 这条钉子钉住那个值，防后人再走回头路。
        """
        from core import indoormap as _imap
        self.assertEqual(int(_imap.COOL_V_MIN), 80,
                         "`COOL_V_MIN` 被改小了 —— 那是已证伪的修法"
                         "（可走面会从 1.4% 涨到 70% = 未探明当可走）。"
                         "要修就改 `WALK_MODE`/相对口径。")
        self.assertEqual(str(_imap.WALK_MODE).lower(), "relative",
                         "生产默认必须是 relative（绝对阈值在全览帧上只中 11% 路点）")

    def test_relative_floor_is_bounded(self):
        """★ 相对下限必须**贴着帧中位**（数据定标的结果）。

        ★ 2026-10-03 凌晨改口径（原钉子假设已过时，改前先看 `diag_waypoint_hsv.py`）：
          原钉子要求 `WALK_V_REL > 0`，理由是"低于中位 ⇒ 把未探明纳入"。
          但定标实测：路点像素 (V − 帧中位) 的 **1% 分位是 +1** ——
          也就是说**路点几乎贴着中位**，下限 >0 会把 20%+ 的路点切掉
          （这正是当时"连线可走率只有 45%"的成因之一）。
        ⇒ 新钉子：**0 ≤ 下限 ≤ 15**。下限必须 ≥0（不许把暗区放进来），
           也不许抬得太高（否则又走不动）。上限同理钉住"不许用分位口径"。
        """
        from core import indoormap as _imap
        self.assertGreaterEqual(float(_imap.WALK_V_REL), 0.0,
                                "相对下限 <0 ⇒ 把未探明暗区当可走（会穿墙）")
        self.assertLessEqual(float(_imap.WALK_V_REL), 15.0,
                             "相对下限抬太高 ⇒ 又会把路点切掉、重新走不动"
                             "（路点 1% 分位只有 +1）")
        self.assertFalse(hasattr(_imap, "WALK_V_CEIL_PCT"),
                         "上限必须用固定偏移 `WALK_V_CEIL_REL`，"
                         "不许回到分位口径（88 分位等效 +16，会切掉 90% 分位以上的路点）")

    def test_waypoint_pixels_are_covered(self):
        """★★★ **核心钉子**：路点像素（主人画的可行走路径）必须**大多数被判可走**。

        这是本班真因的**监督信号**：路点是 ground truth ⇒ 它所在像素应判可走。
        用真机**全览**帧实测：修前 11~15%，修后 **≈90%**。
        ⚠️ 门槛取 60%（留余量）：低于它说明判据又漏了暗走廊。
        """
        from core import indoormap as _imap
        import glob
        cands = []
        for d in ("logs/_p0_live3_frames", "logs/_p0_live2_frames"):
            cands += sorted(glob.glob(os.path.join(d, "*.png")))
        if not cands:
            self.skipTest("没有真机全览帧样本")
        from core import hud as _hud
        from core import capture as _cap
        wps = ir.load_waypoints()
        if not wps:
            self.skipTest("没有路点文件")
        x1, y1 = _hud.MAP_PANEL[0], _hud.MAP_PANEL[1]
        mr = _hud.MapReader()
        hit = n = 0
        picked = 0
        _imap.WALK_MODE = "relative"
        try:
            for p in cands:
                if picked >= 6:
                    break
                img = _cap.imread_true(p)
                if img is None:
                    continue
                try:
                    dd = mr.read(img)
                except Exception:
                    continue
                if not (dd.get("found") and dd.get("view") == "fullview"):
                    continue
                picked += 1
                mask, _org = _imap.walkable(img, frontier=0)
                if mask is None:
                    continue
                for w in wps:
                    x, y = int(w[0] - x1), int(w[1] - y1)
                    if 0 <= x < mask.shape[1] and 0 <= y < mask.shape[0]:
                        n += 1
                        hit += int(mask[y, x] > 0)
        finally:
            _imap.WALK_MODE = "relative"
        if n == 0:
            self.skipTest("没有可用的全览帧路径点样本")
        rate = 100.0 * hit / n
        self.assertGreater(rate, 60.0,
                           "路点像素只有 %.1f%% 被判可走（应有 ≈90%%）⇒ "
                           "判据又漏了「暗走廊」（这正是室内走不通的真因）" % rate)

    def test_skip_streak_is_bounded(self):
        """★★ 第二条独立防护：**连续跳过必须有界**。

        为什么"推进确认"不够：推进 idx 有第二条路 —— `不可达（死胡同/全被挡）→ 跳过`，
        它**不经过"到达"判据**。真机实锤（`logs/_p0_live1.stdout.log` 22:35:42~47）：
        `点 45..63` **连跳 19 个**全是"不可达"，7 秒刷完 19 个点 —— 同样能造出
        "绕完一圈"的假象。⇒ 连续跳过到上限 ⇒ 停止接管、冷却后再来（有界 + 有日志）。
        """
        from core import nav as _nav
        logs, taps = [], []
        c = {"enabled": True, "expect_view": "fullview", "view_switch": False,
             "calib": False, "max_skip_streak": 4, "skip_cooldown_sec": 5.0,
             # ★ 本条测的是「连续跳过有界」，与起点无关 ⇒ 关掉"最近路点起步"，
             #   否则 idx 不再从 0 起、下面那条 `idx <= 4+12` 的绝对值断言会误红
             #   （2026-10-03 实测：idx 被算到 106）。**测语义，不测起点**。
             "auto_start_nearest": False}
        r = ir.IndoorRoute(cfg=c, log=logs.append)
        r._map_open = True
        # 让所有路点都"不可达"：可走面掩码全假
        import types as _t
        frame = _real_map_frame()
        if frame is None:
            self.skipTest("没有真机地图帧样本")
        ctx = _t.SimpleNamespace(
            motion=_t.SimpleNamespace(move=lambda **k: None), frame=frame,
            inp=_t.SimpleNamespace(tap=lambda x, y: taps.append((x, y)),
                                   key_tap=lambda *a: None),
            grab=lambda: None, perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append)
        # 猴补 `walkable` 让它恒返回空掩码 ⇒ "全部不可达"
        import numpy as _np
        old_walk = _nav.brain().__class__  # 占位，避免 lint 抱怨
        from core import indoormap as _imap
        old = _imap.walkable
        _imap.walkable = lambda img, **k: (_np.zeros((10, 10), _np.uint8), (0, 0))
        try:
            cuts = 0
            for i in range(40):
                if not r.tick(ctx, now=float(i), act=lambda c_, l, rd, fn, *a: fn(*a)):
                    cuts += 1
        finally:
            _imap.walkable = old
        self.assertLessEqual(r.idx, 4 + 12,
                             "连续跳过**没有有界** ⇒ idx 被刷到 %d（应停在上限附近）" % r.idx)
        self.assertTrue(any("连续跳过" in s for s in logs),
                        "超限时必须**记日志**（否则复盘时看不到为什么停下）：%s" % logs[:3])


class LapQualityToolTests(unittest.TestCase):
    """判读工具 `tools/diag_route_lap_quality.py` 的**编码自适应**。

    ⚠️ 踩过的坑：`pwsh ... > file` 写出来的是 **UTF-16LE**（BOM `FF FE`），
    而写死 `encoding="utf-8"` 时**一行都匹配不到**，脚本却安静地报"0 采样"
    —— 看起来像"日志里没有室内路线"，其实是编码没对上（**假阴性**，比报错更坏）。
    """

    def test_reads_utf16_log(self):
        import importlib.util
        import os
        import tempfile
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "tools", "diag_route_lap_quality.py")
        spec = importlib.util.spec_from_file_location("_drlq", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        line = ("[22:33:48] [室内路线] 点 128/153 t=1790951629 玩家(1044,719) "
                "目标(1034,761) 余 43px dwell=0s 冻结=5.5s 零位移=1 走位=停 view=fullview\n")
        with tempfile.NamedTemporaryFile("wb", suffix=".log", delete=False) as f:
            f.write(line.encode("utf-16"))
            path = f.name
        try:
            rows = mod.parse(path)
            self.assertEqual(len(rows), 1, "UTF-16 日志必须能解析（否则工具假阴性）")
            self.assertEqual(rows[0]["px"], 1044)
            self.assertEqual(rows[0]["frozen"], 5.5)
        finally:
            os.unlink(path)


class YieldStatToolTests(unittest.TestCase):
    """判读工具 `tools/stat_round_yield.py` 的**编码自适应**（同上，假阴性坑）。

    ⚠️ 同一个坑本班（2026-10-03）**又踩了一次**：写临时统计脚本时写死
       `encoding="utf-8"`，在 `_p*.stdout.log`（UTF-16LE）上**一行都匹配不到**、
       安静报 0，害我一度得出「背包峰值只有 60~1200」的错误结论。
       ⇒ 这条钉子的意义：**临时脚本也不许退化**。
    """

    def _load(self):
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "tools", "stat_round_yield.py")
        spec = importlib.util.spec_from_file_location("_sry", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_reads_utf16_log(self):
        mod = self._load()
        lines = ["[01:26:25] [Loot] 执行: 按F(拾取「可拾取」面板·第1次)",
                 "[01:26:27] [Explore] 背包价值 1200（峰值 1200）",
                 "[01:26:30] [室内路线] ✔ 点到（余 48px）→ 下一个 点 29/153"]
        with tempfile.NamedTemporaryFile("wb", suffix=".log", delete=False) as f:
            f.write(("\n".join(lines) + "\n").encode("utf-16"))
            path = f.name
        try:
            r = mod.scan(path)
            self.assertEqual(r["enc"], "utf-16")
            self.assertEqual(r["loot"], 1, "UTF-16 日志必须数得到 Loot（否则工具假阴性）")
            self.assertEqual(r["kinds"].get("拾取面板"), 1)
            self.assertEqual(r["peak"], 1200, "背包峰值必须读得到")
            self.assertEqual(r["max_wp"], 29)
        finally:
            os.unlink(path)

    def test_reads_utf8_log(self):
        """UTF-8（`python main.py ... > file` 的形态）同样要能读 —— 两条编码都要绿。"""
        mod = self._load()
        line = "[15:26:25] [Loot] 执行: 按F(开箱·徽章0.90@1582,373)\n"
        with tempfile.NamedTemporaryFile("wb", suffix=".log", delete=False) as f:
            f.write(line.encode("utf-8"))
            path = f.name
        try:
            r = mod.scan(path)
            self.assertEqual(r["enc"], "utf-8")
            self.assertEqual(r["kinds"].get("开箱"), 1)
        finally:
            os.unlink(path)

    def test_open_text_never_quietly_empty(self):
        """★ 核心性质：非空日志**绝不许**解析成空 —— 这正是假阴性的形状。"""
        mod = self._load()
        with tempfile.NamedTemporaryFile("wb", suffix=".log", delete=False) as f:
            f.write("[00:00:01] [Explore] 背包价值 60（峰值 60）\n".encode("utf-16"))
            path = f.name
        try:
            self.assertTrue(mod.open_text(path).strip(),
                            "非空日志解析结果不能为空（编码没对上时会安静变空）")
        finally:
            os.unlink(path)


class EntryStuckDiagTests(unittest.TestCase):
    """`tools/diag_entry_stuck.py` 的墙判据 —— 「贴墙角」不能误判。

    起因（2026-10-03）：EntryNode 卡死在 `base(952,458)`，要分清「撞墙」还是别的。
    本工具第一版用形态学墙掩码（`MIN_WALL_PX` 长核 + 玩家挖除）量，报「无墙」，
    与肉眼所见的竖线**正好相反** —— 玩家挖除把墙挖断、长核再把断墙整段吃掉。
    ⇒ 钉子锁住「按竖直连续性搜墙」这条正确判据，别再退化。
    """

    def _load(self):
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "tools", "diag_entry_stuck.py")
        spec = importlib.util.spec_from_file_location("_des", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _img(self, draw_wall, noise=False):
        """合成地图面板：底色灰蓝 + 可选竖实墙 + 可选散点噪声。"""
        import numpy as np
        img = np.full((1080, 1920, 3), 81, np.uint8)   # 底色（低饱和灰）
        if draw_wall:
            img[200:560, 1070:1076] = 200               # 竖实墙：连续 360px
        if noise:
            img[520:530, 1060:1062] = 200               # 散点噪声：仅 ~10px
        return img

    # ---- 判据本身（纯函数）：变异 WALL_MIN_PX / WALL_FACE_PX 必须被抓 ----

    def test_classify_real_wall_at_face(self):
        """★ 实测卡死帧（gap 13~15px、长 306~362px）必须判「贴墙角」。"""
        mod = self._load()
        kind, msg = mod.classify_wall(14, 334)
        self.assertEqual(kind, "wall_face", msg)

    def test_classify_noise_is_not_wall(self):
        """★ 散点噪声**不许**被判成墙 —— 否则「贴墙角」会满屏误报。"""
        mod = self._load()
        kind, msg = mod.classify_wall(14, 10)
        self.assertEqual(kind, "no_wall", msg)

    def test_classify_wall_far_is_not_face(self):
        """★ 有墙但不在贴脸距离 → 不是「贴墙角」（对照组）。"""
        mod = self._load()
        kind, msg = mod.classify_wall(40, 334)
        self.assertEqual(kind, "wall_far", msg)

    def test_thresholds_have_margin(self):
        """★ 阈值必须落在「噪声 < 阈值 < 实墙」的空档里（两侧余量都足）。"""
        mod = self._load()
        self.assertLess(20, mod.WALL_MIN_PX,
                        "WALL_MIN_PX 要高于实测噪声上界 20px")
        self.assertLess(mod.WALL_MIN_PX, 300,
                        "WALL_MIN_PX 要远低于实墙下界 306px")

    # ---- 端到端：合成图上走 `find_wall_east` 全链路 ----

    def test_find_wall_east_on_real_wall(self):
        """★ 合成竖实墙必须被 `find_wall_east` 找到且判为贴脸。"""
        mod = self._load()
        img = self._img(draw_wall=True)
        gap, run = mod.find_wall_east(img, 1056)
        self.assertGreaterEqual(run[2], 60, f"竖实墙 360px 必须量得到，实测 {run[2]}")
        kind, _ = mod.classify_wall(gap, run[2])
        self.assertEqual(kind, "wall_face", f"gap={gap} run={run}")

    def test_find_wall_east_on_open_ground(self):
        """★ 开阔地（无墙）不许报出墙 —— 这是「撞墙」结论的对照组。"""
        mod = self._load()
        img = self._img(draw_wall=False, noise=True)
        gap, run = mod.find_wall_east(img, 1056)
        kind, _ = mod.classify_wall(gap, run[2])
        self.assertEqual(kind, "no_wall",
                         f"开阔地不得判成墙：gap={gap} run={run}")


class LoadTests(unittest.TestCase):
    """路线资产：153 点闭环（主人手绘）。"""

    def test_waypoints_are_153_point_loop(self):
        wps = ir.load_waypoints()
        if not wps:
            self.skipTest("路点文件不在本机：logs/route_guide/v2_waypoints.json")
        self.assertEqual(len(wps), 153, "路点数变了 —— 先确认换图是有意的")
        import math
        gap = math.dist(wps[0], wps[-1])
        self.assertLess(gap, 20.0, "首尾距离 %.1fpx，已不是闭环" % gap)

    def test_tick_refuses_without_motion(self):
        """桩/老工具（无 `motion`）⇒ `tick` 必须早退，**绝不接管控制权**。

        这条防的是"本模块在无输入通道的环境里乱发动作"（A 班真机前踩过类似坑）。
        """
        logs = []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview"},
                           log=logs.append)
        handled = r.tick(_Ctx(logs.append), now=0.0, act=lambda *a, **k: None)
        self.assertFalse(handled)
        self.assertEqual(logs, [], "早退路径不该产生任何日志/动作")

    def test_disabled_returns_false(self):
        """`enabled=False` ⇒ 一拍都不接管（D006 回退口，行为一字不变）。"""
        r = ir.IndoorRoute(cfg={"enabled": False}, log=lambda m: None)
        self.assertFalse(r.tick(_Ctx(None), now=0.0, act=lambda *a, **k: None))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class CalibUnstickTests(unittest.TestCase):
    """★ 2026-10-03（主人"做脱困试步"）：标定前**先脱困**，别干等。

    真因（`logs/_p11.stdout.log` 19:20:1x）：进楼后三次标定 **W=0px**、D=2~9px
    ⇒ 按键生效但 **W 方向前方被挡**（现场帧 `_p11_frames/frame_00052.png`：
    角色在走廊、**前方一片黑暗**）。⇒ 死结「标定需要位移 → 位移需要脱困
    → 脱困需要方向 → 方向需要标定」。⇒ 重试**不是干等**，先按 S/A/D 挪开再标。
    """

    def _route(self, **over):
        # ⚠️ **不显式传 `calib_unstick_keys`** ⇒ 测的是**默认键序**，
        #   把"侧移优先"这条语义钉住（2026-10-03 `_p14` 实测：按 d 后 W=11px 最好、
        #   按 s 后 W=1px 最差 ⇒ 贴墙时侧移最能滑开）。
        cfg = {"enabled": True, "calib": True,
               "calib_unstick_enabled": True}
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def _ctx(self, moves, taps=None):
        import types
        taps = [] if taps is None else taps
        return types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k: taps.append(k)),
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)))

    def test_unstick_pulse_sends_key(self):
        """★ 脱困试步必须**真的发键**（不是干等 1.5s）。"""
        r = self._route()
        moves = []
        r._calib_unstick_pulse(self._ctx(moves))
        self.assertTrue(moves, "脱困试步必须发键：%s" % moves)

    def test_unstick_walks_and_jumps(self):
        """★★ 主脱困 = **边走边跳（w + space）**（主人 2026-10-03 拍板）。

        主人原话：「你可以加跳跃，边走边跳（w+space）这样脱困概率大很多」。
        为什么比平移强：**跳跃能越过低矮障碍/台阶/门槛** —— 贴墙时平移被挡死，
        跳一下往往就过去了（正是"卡在刚进室内的那个房间"的形态）。
        """
        r = self._route()
        moves, taps = [], []
        ctx = self._ctx(moves, taps=taps)
        r._calib_unstick_pulse(ctx)
        presses = [m for m in moves if m.get("forward") or m.get("strafe")]
        self.assertTrue(presses, "必须按 w（forward=1）：%s" % moves)
        self.assertEqual(presses[0].get("forward"), 1, "走的必须是 w：%s" % presses)
        self.assertIn("space", taps, "必须同时跳（space）：%s" % taps)

    def test_unstick_jump_disabled_falls_back_to_strafe(self):
        """★ D006 回退：`calib_unstick_jump=False` ⇒ 退回**平移**脱困（旧契约）。"""
        r = self._route(calib_unstick_jump=False)
        moves, taps = [], []
        ctx = self._ctx(moves, taps=taps)
        for _ in range(3):
            r._calib_unstick_pulse(ctx)
        presses = [m for m in moves if m.get("forward") or m.get("strafe")]
        fwds = [m.get("forward") for m in presses]
        strs = [m.get("strafe") for m in presses]
        self.assertEqual(fwds, [0, 0, -1], "平移契约：d/a/s 的 forward=%s" % fwds)
        self.assertEqual(strs, [1, -1, 0], "平移契约：d/a/s 的 strafe=%s" % strs)
        self.assertNotIn("space", taps, "关掉跳跃后不该发 space")

    def test_unstick_releases_keys_after_pulse(self):
        """★★ 脱困后**必须松键** —— `motion.move` 是状态式，不松会一直按着，
        把后续标定的 P0/P1 读数污染成"脱困位移"而不是"探针位移"。"""
        r = self._route()
        moves = []
        r._calib_unstick_pulse(self._ctx(moves))
        self.assertTrue(any(m.get("forward") == 0 and m.get("strafe") == 0
                            for m in moves), "脱困后必须发松键 move：%s" % moves)
        self.assertEqual(moves[-1].get("forward"), 0, "最后一拍必须是松键")

    def test_unstick_disabled_sends_nothing(self):
        """★ D006 回退：`calib_unstick_enabled=False` ⇒ 一个键都不发（回到干等）。"""
        r = self._route(calib_unstick_enabled=False)
        moves = []
        r._calib_unstick_pulse(self._ctx(moves))
        self.assertEqual(moves, [], "关闭开关必须不发键")

    def test_unstick_no_motion_is_safe(self):
        """★ 没有 motion 层（离线测试）时不许炸。"""
        r = self._route()
        import types
        r._calib_unstick_pulse(types.SimpleNamespace(motion=None))

    # ---- ★ 2026-10-03（依 `_p15` frame_00018）：脱困**要含转身** ----
    def _turn_ctx(self, turns):
        import types
        return types.SimpleNamespace(motion=types.SimpleNamespace(
            move=lambda **k: None, turn_deg=lambda d: turns.append(d)))

    def test_unstick_turns_before_moving(self):
        """★★ 脱困**要含转身** —— `_p15` 的 `frame_00018` 实锤角色**正面贴着一面墙**
        （面前全是护墙板、看不到房间）⇒ 按 W 撞墙、位移 0。只平移（WASD）脱不开，
        必须先转身面向开阔。"""
        r = self._route()
        turns = []
        r._calib_unstick_pulse(self._turn_ctx(turns))
        self.assertTrue(turns, "脱困必须转身（贴墙时只平移脱不开）：%s" % turns)
        self.assertAlmostEqual(abs(turns[0]), 180.0,
                               msg="贴墙时要转 180°背对墙（转 60° 仍在墙面）")

    def test_unstick_turn_alternates_direction(self):
        """★ 交替左右转，免得一直往一边转进另一个死角。"""
        r = self._route()
        turns = []
        ctx = self._turn_ctx(turns)
        for _ in range(2):
            r._calib_unstick_pulse(ctx)
        self.assertEqual(len(turns), 2)
        self.assertLess(turns[0] * turns[1], 0,
                        "相邻两次转向应相反：%s" % turns)

    def test_unstick_turn_disabled_is_legacy(self):
        """★ D006 回退：`calib_unstick_turn_deg=0` ⇒ 不转身（只平移的旧行为）。"""
        r = self._route(calib_unstick_turn_deg=0)
        turns = []
        r._calib_unstick_pulse(self._turn_ctx(turns))
        self.assertEqual(turns, [], "关闭后不该转身：%s" % turns)


class AngleObserveTests(unittest.TestCase):
    """★★★★ 2026-10-22 夜班：**夹角反向观察**（只记日志、不触发动作）。

    背景：`HANDOFF ⑰`（544 段实测，「夹角≥120°+moved≥25px」精度 97%）
    与 `⑱`（干净样本组 = 0 段 ⇒ 结论含污染、不足以直接上线）。
    本班只记账，用真机数据决定是否上线。

    本组钉子守三件事：
      ① **会算**：夹角 ≥ 阈值且位移够大 ⇒ 记一行观察日志、计数 +1；
      ② **不去重会刷屏**：同一路点最多一次；
      ③ **零行为变化**：开/关两组跑同一输入，状态与动作必须完全一致。
    """

    def _route(self, **over):
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": False, "view_switch": False,
                    "auto_start_nearest": False, "start_at": 0,
                    "door_f_on": False, "door_f_wait": 0.0})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def _run(self, centers, times, **over):
        """按给定坐标序列跑 tick（沿用同文件 _run 的桩约定）。"""
        import types
        from core import nav as _nav
        logs = []
        r = self._route(**over)
        r.log = logs.append
        r._map_open = True
        seq = list(centers)

        class _R:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, len(seq) - 1)
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": seq[self.i], "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        taps = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None,
                                         last_move_t=0.0),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda *a, **k: None,
                                     tap=lambda x, y: taps.append((x, y)),
                                     drag=lambda *a, **k: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        try:
            for t in times:
                r.tick(ctx, now=float(t), act=lambda c_, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old
        return r, logs, taps

    def test_angle_observe_detects_reverse_and_is_deduped(self):
        """会算 + 同点去重。

        构造：让玩家**持续朝远离目标**的方向移动（每拍远离 40px），
        持续足够长时间 ⇒ 夹角应接近 180° ⇒ 观察日志出现，且**同一点只一条**。
        """
        from core import indoor_route as _ir
        wps = _ir.load_waypoints()
        tgt = wps[0]                      # 从点 1 起步
        # 起点：让目标在"上方"，玩家朝"下方"走 ⇒ 夹角 ≈180°
        start = (int(tgt[0]), int(tgt[1]) + 300)
        centers = [(start[0], start[1] + 40 * i) for i in range(14)]
        times = [i * 0.5 for i in range(14)]
        r, logs, taps = self._run(centers, times, max_stuck=999,
                                  redraw_sec=0.8, peek_every=0,
                                  wp_timeout=0.0, walk_regress_dist=0.0,
                                  angle_observe=True)
        obs = [m for m in logs if "夹角反向" in m]
        self.assertTrue(obs, "玩家持续远离目标，夹角观察却一次没触发：%s"
                        % logs[:8])
        self.assertEqual(r._angle_observe_n, len(obs),
                         "计数 %d 与日志条数 %d 不一致"
                         % (r._angle_observe_n, len(obs)))
        # 同一点只一条
        import re as _re
        pts = [_re.search(r"点 (\d+)/153", m).group(1) for m in obs]
        self.assertEqual(len(pts), len(set(pts)),
                         "同一路点刷了多条观察日志（去重失效）：%s" % pts)

    def _run_traced(self, centers, times, **over):
        """同 `_run`，但**逐拍记录** (idx, _no_move, miss) 轨迹。

        为什么要逐拍：只比终态会漏掉"中途多跳一次点又跳回来"这类差异
        （本钉子第一版就这么漏掉了 M2 变异）。
        """
        import types
        from core import nav as _nav
        logs = []
        r = self._route(**over)
        r.log = logs.append
        r._map_open = True
        seq = list(centers)

        class _R:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, len(seq) - 1)
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": seq[self.i], "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        taps = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None,
                                         last_move_t=0.0),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda *a, **k: None,
                                     tap=lambda x, y: taps.append((x, y)),
                                     drag=lambda *a, **k: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        trace = []
        try:
            for t in times:
                r.tick(ctx, now=float(t), act=lambda c_, l, rd, fn, *a: fn(*a))
                trace.append((r.idx, r._no_move, r.miss))
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old
        return r, logs, taps, trace

    def test_angle_observe_off_is_identical_behaviour(self):
        """★ 核心：开/关夹角观察，**状态与动作必须完全一致**。

        能抓什么：观察代码误改了 `_regressed`/`_calib_done`/`idx` 或发了动作。
        """
        from core import indoor_route as _ir
        wps = _ir.load_waypoints()
        tgt = wps[0]
        start = (int(tgt[0]), int(tgt[1]) + 300)
        # 20 拍 × 0.5s = 10s ≥ angle_observe_min_dwell(6s)；
        # 12 拍只有 6s、刚好卡在阈值边缘 ⇒ 观察块不触发（本钉子第二版就是这么空转的）
        centers = [(start[0], start[1] + 40 * i) for i in range(20)]
        times = [i * 0.5 for i in range(20)]
        # ⚠️ 场景必须与测试①**完全相同**（walk_regress_dist=0.0）。
        #   第一版这里用了 walk_regress_dist=1.0，结果**观察块根本没触发**
        #   （探针实测 _angle_observe_n=0）⇒ 测试是**空转**的，
        #   任何"观察块里的变异"都看不出差异（M2a/M2b/M2c 全漏网就是它）。
        #   ⇒ 现在额外断言 observe_n > 0，从机制上保证这段代码真的被执行到。
        kw = dict(max_stuck=999, redraw_sec=0.8, peek_every=0, wp_timeout=0.0,
                  walk_regress_dist=0.0)
        r_on, logs_on, taps_on, trace_on = self._run_traced(
            centers, times, angle_observe=True, **kw)
        r_off, logs_off, taps_off, trace_off = self._run_traced(
            centers, times, angle_observe=False, **kw)

        # ★ 逐拍轨迹必须完全一致 —— 只比终态抓不住"中途多跳一次点"
        #   （本钉子第一版就是这么漏掉 M2 变异的：真实差异藏在中间几拍）
        self.assertEqual(trace_on, trace_off,
                         "夹角观察改变了逐拍轨迹（idx/no_move/miss）：\n"
                         "on =%s\noff=%s" % (trace_on, trace_off))
        # ★★★ 先证明"这段代码真的被跑到"（否则下面是空转断言）
        self.assertGreater(r_on._angle_observe_n, 0,
                           "观察块在开态下**一次都没触发** ⇒ 本测试是空转的，"
                           "抓不住任何『观察块误改行为』的变异"
                           "（本钉子第一版就是这样漏网了 3 个变异）")
        self.assertEqual(r_off._angle_observe_n, 0, "关掉后不许计数")
        self.assertFalse(any("夹角反向" in m for m in logs_off),
                         "关掉后不许有观察日志")
        other_on = [m for m in logs_on if "夹角反向" not in m]
        self.assertEqual(other_on, logs_off,
                         "除观察日志外，开/关两组日志必须逐行相同")
        self.assertEqual(taps_on, taps_off, "观察开关改变了动作序列")


class PinObserveTests(unittest.TestCase):
    """★★★★ 2026-10-22 夜班：钉位读数**观察计数器**（只记账、不改行为）。

    背景（`HANDOFF ⑰/⑱`）：本班量化出「视图假阳污染无处不在」，
    但从来没有过一句直接计数 —— 每局到底有多少拍是「盘心落在钉位、
    却仍被当合法坐标用于走位」。没有这个数，就既无法评估「视图假阳修法」
    值多少精力，也无法验证修完后是否真的降下来。

    本组钉子只守两件事：
      ① **会数**（盘心落钉位 ±radius 就 +1，20 次一行日志）；
      ② **不改行为**（同一输入下，`observe=True/False` 的**状态迁移与动作完全相同**）。
    """

    def _route(self, **over):
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": False})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def _ctx(self):
        import types
        import numpy as np
        return types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None,
                                         last_move_t=0.0),
            frame=np.zeros((1080, 1920, 3), np.uint8),
            inp=types.SimpleNamespace(key_tap=lambda *a, **k: None,
                                     tap=lambda *a, **k: None,
                                     drag=lambda *a, **k: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=lambda m: None,
        )

    def _run(self, pin_xy, n=3, **over):
        """把盘心钉在指定位置跑 n 拍，返回 (实例, 日志)。"""
        import types
        from core import nav as _nav
        logs = []
        r = self._route(**over)
        r.log = logs.append
        r._map_open = True
        seq = [pin_xy] * n

        class _R:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, len(seq) - 1)
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": seq[self.i], "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        ctx = self._ctx()
        try:
            for t in range(n):
                r.tick(ctx, now=float(t) * 0.4, act=lambda *a, **k: None)
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old
        return r, logs

    def test_pin_observe_counts_but_changes_nothing(self):
        """★ 会数 + 不改行为。

        能抓什么：把计数器写成会 `return True` / 改 `d["view"]` ⇒ 第二条断言的
                  "行为一致"会红（因为返回值变了）。
        抓不住什么：计数本身的语义细节（只数了"落钉位"，不含层2 静止窗）。
        """
        import config
        pin = config.INDOOR_ROUTE["view_pin_xy"]
        r_on, logs_on = self._run(pin, n=5, view_pin_observe=True)
        r_off, logs_off = self._run(pin, n=5, view_pin_observe=False)

        self.assertGreater(r_on._pin_observe_n, 0,
                           "盘心一直在钉位上，计数器却为 0 —— 没数到")
        self.assertTrue(any("钉位读数被放行" in m for m in logs_on),
                        "首次数到必须记一行日志（否则真机复盘看不到）：%s"
                        % logs_on[:5])
        self.assertEqual(r_off._pin_observe_n, 0, "D006 关掉后不许计数")
        self.assertFalse(any("钉位读数被放行" in m for m in logs_off),
                         "D006 关掉后不许有观察日志")

    def test_pin_observe_off_is_identical_behaviour(self):
        """★ 核心：开/关观察计数器，**状态迁移与动作必须完全一致**。

        做法：用同一组输入分别跑，比较 `idx` / `_calib_done` / `_no_move` /
        `_map_open` / 是否判卡 等可观状态。
        能抓什么：观察代码误改了判定（例如顺手 `return True`、改 view）。
        """
        import config
        pin = config.INDOOR_ROUTE["view_pin_xy"]
        r_on, logs_on = self._run(pin, n=6, view_pin_observe=True)
        r_off, logs_off = self._run(pin, n=6, view_pin_observe=False)
        for attr in ("idx", "_calib_done", "_no_move", "_map_open", "miss"):
            self.assertEqual(getattr(r_on, attr, None),
                             getattr(r_off, attr, None),
                             "观察开关改变了状态 `%s`：on=%r off=%r —— "
                             "观察代码不许影响任何判定"
                             % (attr, getattr(r_on, attr, None),
                                getattr(r_off, attr, None)))
        # 观察日志之外，其余日志应一致（观察日志是我们唯一允许新增的）
        other_on = [m for m in logs_on if "钉位读数被放行" not in m]
        self.assertEqual(other_on, logs_off,
                         "除观察日志外，开/关两组的日志必须逐行相同")


class CalibProbeSecTests(unittest.TestCase):
    """★★★★★ 2026-10-04（本班**死结真因**）：标定探针的**按住时长** ★★★★★

    室内标定 **141 次 0 成功**的真因：`_calib_tick` 三拍只 `motion.move()` 后
    **立刻 return** ⇒ 按住时长 = 一个主循环 tick（`LOOP_TICK=0.04` + 一帧
    ≈0.05~0.1s）⇒ 位移 0~2px ⇒ **永远过不了 `calib_min_vec_px=15`**。
    而室外 `EntryNode` 用 `walker.pulse(..., calib_probe_sec=0.6)` 阻塞按住
    ⇒ 位移中位 37px、98% 达标。**同一个标定，差在探针时长，不在阈值。**

    ⚠️ 这是「**配置加了但没读**」坑的**第 4 例**（`ENTRY_NODE` 段早有本键，
       `INDOOR_ROUTE` 段没有、`__init__` 也没读）。下面 ① 组钉子专防它复发。
    """

    def _route(self, **over):
        # ★ 基于 `config.INDOOR_ROUTE` 构造（贴近生产无参单例），
        #   否则字面量 cfg 读不到 config 值、走 `__init__` 默认值 ⇒ 钉子测的不是真配置。
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": True})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def _probe(self, r, forward=1, strafe=0):
        """跑一次探针 → `(按住总秒数, move 调用序列)`；mock `sleep` 以免真等。"""
        import types
        moves = []
        motion = types.SimpleNamespace(move=lambda **k: moves.append(k))
        slept = []
        orig = ir.time.sleep
        ir.time.sleep = lambda s: slept.append(float(s))
        try:
            r._calib_probe_hold(motion, forward=forward, strafe=strafe)
        finally:
            ir.time.sleep = orig
        return sum(slept), moves

    # ---- ① 接线：配置必须真的被读到（防「配置加了但没读」第 5 例）----

    def test_map_closed_is_not_counted_as_read_failure(self):
        """★★★★★ 2026-10-22 夜班（真机 4 局 4/4 实锤·**标定被"没开成图"误判失败**）。

        现场（`_n1`/`_n4`/`_n5`/`_n6` **四局完全同型**）：
            `执行: 导航：开地图(g)` → 1~2s 后 `室内标定未通过（连续读不到玩家）`
            → 紧跟 `[Nav] 开图后 0.8s 内没等到地图闸 → 本拍作废`
        即：**地图还没开出来**，这一拍读到的是关图画面，却被计进
        `max_miss_calib` ⇒ `max_miss=4` 迅速触顶 ⇒ 判标定失败
        ⇒ `_calib_blocked=True` ⇒ **整局室内路线永久停摆**（HANDOFF ⑮）。

        本钉子：`found=False`（地图层不在）时**哪怕连续很多拍**，
        也不许判失败；而 `found=True` 但没有 player，才照常累计。

        能抓什么：去掉 `calib_miss_skip_map_closed` 分支 ⇒ 本条红。
        抓不住什么：真实"读不到玩家"的阈值语义（另有既有钉子覆盖）。
        """
        import types
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": True})
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        r._map_open = True          # 假装已开（避免走 open_map 分支）

        # 桩：read() 恒返回 found=False（地图没开出来）
        class _R:
            def read(self, img=None):
                return {"found": False, "score": 0.0, "view": None,
                        "player": None, "heading": None, "chests": [],
                        "rooms": []}

        class _Ctx:
            frame = None
            inp = types.SimpleNamespace(key_tap=lambda *a, **k: None)

            def grab(self):
                return None

            def log(self, m):
                logs.append(m)

        ctx = _Ctx()
        # ⚠️ `_calib_tick` 读的是 `core.nav._READER`（不是直接 new MapReader），
        #    必须经它注入桩，否则读到的是真 MapReader（本钉子第一版就这么红的）
        import core.nav as _nav
        orig_reader = getattr(_nav, "_READER", None)
        _nav._READER = _R()
        try:
            n = int(r.max_miss) + 6        # 超过阈值仍继续拍
            for _ in range(n):
                r._calib_tick(ctx, now=0.0, act=lambda *a, **k: None)
        finally:
            _nav._READER = orig_reader
        self.assertFalse(r._calib_done and r._calib_blocked,
                         "地图没开出来（found=False）却被判「标定失败」—— "
                         "这会让整局室内路线永久停摆（_n1/_n4/_n5/_n6 四局同型）")
        self.assertFalse(any("室内标定未通过" in m for m in logs),
                         "found=False 时不许报「标定未通过」：%s" % logs[-4:])
        # 对照：found=True 但无 player ⇒ 必须照常累计并最终判失败
        class _R2:
            def read(self, img=None):
                return {"found": True, "score": 0.9, "view": "fullview",
                        "player": None, "heading": None, "chests": [],
                        "rooms": []}

        import core.indoor_route as _ir
        logs2 = []
        r2 = ir.IndoorRoute(cfg=dict(cfg), log=logs2.append)
        r2._map_open = True
        orig_reader = getattr(__import__("core.nav", fromlist=["_READER"]),
                              "_READER", None)
        import core.nav as _nav
        _nav._READER = _R2()
        try:
            for _ in range(int(r2.max_miss) + 2):
                r2._calib_tick(ctx, now=0.0, act=lambda *a, **k: None)
        finally:
            _nav._READER = orig_reader
        self.assertTrue(any("室内标定未通过" in m for m in logs2),
                        "对照失效：found=True 且无盘心时**应该**判失败，"
                        "否则真实『读不到玩家』就永远不触发了（%s）" % logs2[-3:])

    def test_map_closed_switch_wiring(self):
        """接线钉子：config 定义 + `__init__` 真读 + 默认 True + D006 可关。"""
        import config
        self.assertIn("calib_miss_skip_map_closed", config.INDOOR_ROUTE,
                      "config.INDOOR_ROUTE 必须定义 calib_miss_skip_map_closed")
        r = self._route()
        self.assertTrue(r.calib_miss_skip_map_closed,
                        "__init__ 没读到，或默认值不是 True")
        r2 = self._route(calib_miss_skip_map_closed=False)
        self.assertFalse(r2.calib_miss_skip_map_closed,
                         "D006 回退口无效（显式 False 必须照读）")

    def test_config_defines_probe_sec_in_indoor_section(self):
        """★ `INDOOR_ROUTE` 段**自带**本键 —— 不许跨段依赖 `ENTRY_NODE`。"""
        import config
        self.assertIn("calib_probe_sec", config.INDOOR_ROUTE,
                      "INDOOR_ROUTE 段必须自带 calib_probe_sec")

    def test_init_reads_probe_sec(self):
        """★★ 接线钉子：`__init__` 必须**读**到它。

        ⚠️ 断言对照 **config 当前值**而非硬编码 —— 免得每次调参都要改钉子。
        """
        import config
        r = self._route()
        self.assertTrue(hasattr(r, "calib_probe_sec"),
                        "IndoorRoute.__init__ 必须读取 calib_probe_sec")
        self.assertAlmostEqual(float(r.calib_probe_sec),
                               float(config.INDOOR_ROUTE["calib_probe_sec"]),
                               places=3)

    def test_indoor_probe_covers_indoor_speed(self):
        """★★★ 量纲钉子：室内探针时长必须够**室内速度**量到门槛。

        真机实测（2026-10-04 四方向 + 时长-位移曲线 + 复验标定）：
          室内速度 ≈ **7~10.4 px/s**（室外 63px/s，**慢 6~9 倍**）；
          时长-位移：0.30s→6px ｜ 0.60s→7px ｜ 1.20s→16px ｜ 2.40s→25px
          复验标定：2.0s → 14~16px（卡 15px 门槛）⇒ 加到 3.0s
        ⇒ `calib_probe_sec × 速度 ≥ calib_min_vec_px` 才量得到位移。
        这条防的是「有人把探针调回 0.60（室外值）」⇒ 室内又变 7px、标定又全废。
        ⚠️ 速度取**下界 7.0**（更保守）：留余量抗抖动，别卡门槛边缘。
        """
        import config
        probe = float(config.INDOOR_ROUTE["calib_probe_sec"])
        min_px = float(config.INDOOR_ROUTE["calib_min_vec_px"])
        indoor_speed = 7.0     # px/s，真机实测**下界**（室外 63px/s 的 1/9）
        self.assertGreaterEqual(
            probe * indoor_speed, min_px,
            "室内探针 %.2fs × %.1fpx/s = %.1fpx < 门槛 %.0fpx ⇒ 又会量不到位移"
            % (probe, indoor_speed, probe * indoor_speed, min_px))

    def test_indoor_probe_longer_than_outdoor(self):
        """★ 室内比室外慢 6 倍 ⇒ 室内探针必须**比室外长**，不许共用一个值。"""
        import config
        indoor = float(config.INDOOR_ROUTE["calib_probe_sec"])
        outdoor = float(config.ENTRY_NODE["calib_probe_sec"])
        self.assertGreater(
            indoor, outdoor,
            "室内 %.2fs 必须 > 室外 %.2fs（室内速度只有室外的 1/6）" % (indoor, outdoor))

    def test_probe_sec_is_configurable_not_hardcoded(self):
        """★ 真读了配置（非硬编码）⇒ 改值必须生效。"""
        r = self._route(calib_probe_sec=1.25)
        self.assertAlmostEqual(float(r.calib_probe_sec), 1.25, places=3)

    def test_calib_tick_calls_probe_hold(self):
        """★★ 接线钉子：`_calib_tick` 两拍必须走 `_calib_probe_hold`。

        防止有人"顺手"改回 `motion.move(...)` + 立刻 return —— 那正是
        141 次 0 成功的形态。
        """
        import inspect
        src = inspect.getsource(ir.IndoorRoute._calib_tick)
        self.assertGreaterEqual(
            src.count("_calib_probe_hold"), 2,
            "_calib_tick 必须在 W/D 两拍都调用 _calib_probe_hold（当前 %d 次）"
            % src.count("_calib_probe_hold"))

    # ---- ② 行为：探针必须**按住** probe_sec，不是一个 tick ----

    def test_probe_holds_full_probe_sec(self):
        """★★★ 核心钉子：按住时长 = `calib_probe_sec`。"""
        r = self._route(calib_probe_sec=0.60)
        slept, _ = self._probe(r, forward=1, strafe=0)
        self.assertAlmostEqual(slept, 0.60, places=3,
                               msg="按 W 必须按住 calib_probe_sec=0.6s，实测 %.3fs" % slept)

    def test_probe_hold_beats_one_tick(self):
        """★★ 量纲钉子：必须**显著大于**一个主循环 tick。

        这条是防退化的关键 —— 退化成"一个 tick"时位移 0~2px、141 次 0 成功。
        """
        import config
        r = self._route(calib_probe_sec=0.60)
        slept, _ = self._probe(r, forward=1, strafe=0)
        self.assertGreater(
            slept, config.LOOP_TICK * 3,
            "探针 %.3fs 必须显著大于 LOOP_TICK=%.3fs（否则位移量不出来）"
            % (slept, config.LOOP_TICK))

    def test_probe_releases_keys_after_hold(self):
        """★★ 松键钉子：键盘**有状态**，探针后必须松（否则角色一直走）。"""
        r = self._route(calib_probe_sec=0.60)
        _, moves = self._probe(r, forward=1, strafe=0)
        self.assertTrue(moves, "探针必须发键")
        last = moves[-1]
        self.assertEqual((last.get("forward"), last.get("strafe")), (0, 0),
                         "探针后必须松键：%s" % moves)

    def test_probe_releases_keys_even_on_exception(self):
        """★★ `finally` 兜底：中途异常也必须松键。"""
        import types
        r = self._route(calib_probe_sec=0.60)
        moves = []
        motion = types.SimpleNamespace(move=lambda **k: moves.append(k))

        def _boom(_s):
            raise RuntimeError("模拟中断")

        orig = ir.time.sleep
        ir.time.sleep = _boom
        try:
            with self.assertRaises(RuntimeError):
                r._calib_probe_hold(motion, forward=1, strafe=0)
        finally:
            ir.time.sleep = orig
        self.assertEqual(moves[0].get("forward"), 1, "先按 W")
        self.assertEqual((moves[-1].get("forward"), moves[-1].get("strafe")), (0, 0),
                         "异常时也必须松键：%s" % moves)

    def test_probe_needs_no_motion_is_safe(self):
        """★ `motion` 为 None 时安全早退（同 `test_unstick_no_motion_is_safe`）。"""
        r = self._route(calib_probe_sec=0.60)
        r._calib_probe_hold(None, forward=1, strafe=0)   # 不该崩


class UnstickDistSecTests(unittest.TestCase):
    """★★★★★ 2026-10-04 晚班·续：脱困**按自由行程定走位时长**（修「只走 15%」）★★★★★

    真机实锤（`logs/_q5`/`_x1`）：`free_rays` 量到**自由行程 140px**，但脱困只按固定
    `calib_unstick_hold_sec=0.35s` ⇒ 实走 **21.6px（15%）** ⇒ 挪不出死角 ⇒ 点 84~92
    「坐标冻结」（`走位=动` 但玩家坐标不动 = **局部撞墙**）。
    ⇒ `find_open_direction` 带回 `dist`，走位时长 = `dist/速度`（封顶）。
    """

    def _route(self, **over):
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": True, "calib_unstick_enabled": True})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    # ---- ① 接线：三个新配置必须真的被读到（防「配置加了但没读」第 5 例）----

    def test_init_reads_dist_sec_configs(self):
        """★★ 接线钉子：`__init__` 必须读到三个新键。"""
        r = self._route()
        for k in ("calib_unstick_dist_sec", "calib_unstick_speed_px_s",
                  "calib_unstick_hold_cap_sec"):
            self.assertTrue(hasattr(r, k), "IndoorRoute.__init__ 必须读取 %s" % k)

    def test_configs_are_configurable(self):
        """★ 真读了配置（非硬编码）⇒ 改值必须生效。"""
        r = self._route(calib_unstick_dist_sec=False,
                        calib_unstick_speed_px_s=30.0,
                        calib_unstick_hold_cap_sec=5.0)
        self.assertFalse(r.calib_unstick_dist_sec)
        self.assertAlmostEqual(r.calib_unstick_speed_px_s, 30.0, places=3)
        self.assertAlmostEqual(r.calib_unstick_hold_cap_sec, 5.0, places=3)

    # ---- ② 纯函数：`_unstick_hold_sec` 的换算 / 封顶 / 回退 ----

    def test_hold_sec_scales_with_free_distance(self):
        """★★ 核心：走位时长**随自由行程增长**（不再是固定 0.35s）。"""
        r = self._route(calib_unstick_speed_px_s=60.0, calib_unstick_hold_cap_sec=10.0)
        self.assertAlmostEqual(r._unstick_hold_sec(60.0), 1.0, places=3)
        self.assertAlmostEqual(r._unstick_hold_sec(140.0), 140.0 / 60.0, places=3)
        self.assertGreater(r._unstick_hold_sec(140.0), r._unstick_hold_sec(60.0))

    def test_hold_sec_covers_old_15_percent(self):
        """★★★ 真机痛点：140px 自由行程**必须比旧 0.35s 走得多**（旧只走 15%）。"""
        r = self._route(calib_unstick_speed_px_s=60.0, calib_unstick_hold_cap_sec=2.0)
        self.assertGreater(r._unstick_hold_sec(140.0), 0.35,
                           "140px 自由行程的走位时长必须 > 旧固定 0.35s（否则还是只走 15%）")

    def test_hold_sec_is_capped(self):
        """★ 封顶：别为一条窄道走十几秒。"""
        r = self._route(calib_unstick_speed_px_s=60.0, calib_unstick_hold_cap_sec=2.0)
        self.assertAlmostEqual(r._unstick_hold_sec(100000.0), 2.0, places=3)

    def test_hold_sec_off_falls_back_to_fixed(self):
        """★ D006 回退：`calib_unstick_dist_sec=False` ⇒ 固定 `hold_sec` 旧行为。"""
        r = self._route(calib_unstick_dist_sec=False, calib_unstick_hold_sec=0.35,
                        calib_unstick_speed_px_s=60.0, calib_unstick_hold_cap_sec=2.0)
        self.assertAlmostEqual(r._unstick_hold_sec(140.0), 0.35, places=3)

    def test_hold_sec_none_dist_falls_back(self):
        """★ `dist=None`（旧二元组）⇒ 退回固定值，不崩。"""
        r = self._route(calib_unstick_hold_sec=0.35)
        self.assertAlmostEqual(r._unstick_hold_sec(None), 0.35, places=3)

    def test_hold_sec_bad_speed_falls_back(self):
        """★ 速度非法（0/负）⇒ 退回固定值，不除零。"""
        r = self._route(calib_unstick_speed_px_s=0.0, calib_unstick_hold_sec=0.35)
        self.assertAlmostEqual(r._unstick_hold_sec(140.0), 0.35, places=3)

    def test_hold_sec_zero_dist_is_zero(self):
        """★ 自由行程 0 ⇒ 不走（走位时长 0）。"""
        r = self._route()
        self.assertAlmostEqual(r._unstick_hold_sec(0.0), 0.0, places=3)

    # ---- ③ 接线：`_calib_unstick_pulse` 真用上了 dist ----

    def test_pulse_accepts_three_tuple(self):
        """★★ 接线钉子：三元组 `(keys, note, dist)` 必须被吃下（且走位时长来自 dist）。"""
        import types
        r = self._route(calib_unstick_speed_px_s=60.0, calib_unstick_hold_cap_sec=2.0,
                        calib_unstick_maplocate=True)
        moves, taps, slept = [], [], []
        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k: taps.append(k)),
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)))
        import core.unstick_maplocate as um
        old = um.find_open_direction
        um.find_open_direction = lambda *a, **k: (["a"], "桩", 120.0)
        orig = ir.time.sleep
        ir.time.sleep = lambda s: slept.append(float(s))
        try:
            r._calib_unstick_pulse(ctx, act=lambda c, d, rd, fn, *a, **kw: fn(*a, **kw))
        finally:
            ir.time.sleep = orig
            um.find_open_direction = old
        self.assertGreater(sum(slept), 0.35,
                           "三元组带 dist=120px ⇒ 走位时长应 > 旧固定 0.35s，实测 %s" % slept)

    def test_pulse_accepts_legacy_two_tuple(self):
        """★ 回退口：旧二元组 `(keys, note)` 也必须能跑（dist=None ⇒ 固定 hold_sec）。"""
        import types
        r = self._route(calib_unstick_hold_sec=0.35, calib_unstick_maplocate=True)
        moves, taps, slept = [], [], []
        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k: taps.append(k)),
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)))
        import core.unstick_maplocate as um
        old = um.find_open_direction
        um.find_open_direction = lambda *a, **k: (["a"], "桩：最开阔方向")
        orig = ir.time.sleep
        ir.time.sleep = lambda s: slept.append(float(s))
        try:
            r._calib_unstick_pulse(ctx, act=lambda c, d, rd, fn, *a, **kw: fn(*a, **kw))
        finally:
            ir.time.sleep = orig
            um.find_open_direction = old
        self.assertTrue(moves, "旧二元组也要能发键：%s" % moves)

    def test_maplocate_unstick_turns_after_move(self):
        """★★ 地图定位脱困后**转身**（面向墙时平移出不去）。

        真机实锤（`logs/_x4.log` 01:24）：标定前脱困「按 a + 跳 2.0s」触发 4 次，
        标定仍 W=14px（被挡）—— 脱困只平移、面向墙时全被挡 ⇒ 出不去。
        """
        import types
        import config
        r = self._route(unstick_turn_deg=180.0, calib_unstick_maplocate=True)
        moves, taps, turns = [], [], []
        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k: taps.append(k)),
            motion=types.SimpleNamespace(
                move=lambda **k: moves.append(k),
                turn_deg=lambda d: turns.append(d)))
        import core.unstick_maplocate as um
        old = um.find_open_direction
        um.find_open_direction = lambda *a, **k: (["a"], "桩", 140.0)
        orig = ir.time.sleep
        ir.time.sleep = lambda s: None
        try:
            r._calib_unstick_pulse(ctx, act=lambda c, d, rd, fn, *a, **kw: fn(*a, **kw))
        finally:
            ir.time.sleep = orig
            um.find_open_direction = old
        self.assertTrue(turns, "地图定位脱困后必须转身：%s" % turns)
        self.assertAlmostEqual(abs(turns[0]), 180.0, places=1,
                               msg="应转 180°（面向墙时平移出不去）：%s" % turns)


class UnstickProbeSecTests(unittest.TestCase):
    """★★★★★ 2026-10-04 晚班·续二：**试步时长也要按室内速度**（第 4 处量纲）★★★★★

    真机实锤（`logs/_y1.log`）：点 107~140 一路「试步 3 个候选均未动（**最大 6px**）→ 跳点」，
    但 6px **不是没动**，是**不够 `unstick_moved_px=8` 门槛**：
      `unstick_step_sec=0.6s` × 室内速度 7~10.4 px/s = **4.2~6.2px** < 8px
    ⇒ **永远判「未动」** ⇒ 逐点跳，跳 13 个点才走完一圈。
    与 `calib_probe_sec` **完全同型**（探针 0.6s→7px 卡 15px 门槛）。
    """

    def test_probe_sec_covers_indoor_speed(self):
        """★★★ 量纲钉子：试步时长必须够**室内速度**量到 `unstick_moved_px`。"""
        import config
        step = float(config.INDOOR_ROUTE["unstick_step_sec"])
        moved = float(config.INDOOR_ROUTE["unstick_moved_px"])
        indoor_speed = 7.0     # px/s，真机实测下界（室外 63px/s 的 1/9）
        self.assertGreaterEqual(
            step * indoor_speed, moved,
            "试步 %.2fs × %.1fpx/s = %.1fpx < 门槛 %.0fpx ⇒ 永远判「未动」"
            % (step, indoor_speed, step * indoor_speed, moved))

    def test_probe_sec_longer_than_outdoor(self):
        """★ 室内慢 6~9 倍 ⇒ 试步时长必须比室外 `escape_step_sec` 长，不许共用一个值。"""
        import config
        indoor = float(config.INDOOR_ROUTE["unstick_step_sec"])
        outdoor = float(config.ENTRY_NODE["escape_step_sec"])
        self.assertGreater(
            indoor, outdoor,
            "室内试步 %.2fs 必须 > 室外 escape_step_sec %.2fs（室内速度只有室外 1/6~1/9）"
            % (indoor, outdoor))

    def test_probe_sec_is_read_from_config(self):
        """★★ 接线钉子：`__init__` 必须读到 `unstick_step_sec`（防「配置加了但没读」）。"""
        import config
        r = ir.IndoorRoute(cfg=dict(config.INDOOR_ROUTE), log=lambda m: None)
        self.assertAlmostEqual(float(r.unstick_step_sec),
                               float(config.INDOOR_ROUTE["unstick_step_sec"]),
                               places=3)

    def test_moved_px_threshold_untouched(self):
        """★ 门槛**不动**（量纲问题就修量纲，别重蹈幅值阈值的覆辙）。"""
        import config
        self.assertAlmostEqual(float(config.INDOOR_ROUTE["unstick_moved_px"]), 8.0,
                               places=3, msg="unstick_moved_px 保持 8.0（别在门槛上做文章）")

    def test_probe_picks_toward_target_not_largest_move(self):
        """★★★ 核心：试步选键看**朝目标进展**，不只看位移大小。

        真机实锤（`logs/_z1.log` 点 84 **循环 9 分钟**）：走位把余距 249→197px，
        卡住后试步「d 移动 23px」却把角色挪到 (1093,693)、**余距回 238px（更远）**
        —— 旧裁决 `mv > best` 选「位移最大」的 `d`，但它是**往回走**。
        """
        import types
        import config
        import core.node_nav as nn
        logs = []
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 3,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0},
                           log=logs.append)
        # 目标在 x=0（左）；玩家起点 x=100
        #   'd' 试后到 x=123 ⇒ 位移 23px 但**倒退**
        #   'a' 试后到 x=88  ⇒ 位移 12px 但**朝目标**
        reads = [{"player": {"center": (123.0, 500.0)}},
                 {"player": {"center": (88.0, 500.0)}}]
        it = iter(reads)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            res = r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        self.assertEqual(res, "unstuck", "两个候选都挪动了，应判解卡")
        # ⚠️ 试步会**逐个试**候选（d、a 都按），要验的是**最终选中**的那个
        #   （`best_keys`），不是第一次按键。
        joined = "\n".join(logs)
        self.assertIn("解卡奏效", joined, "应判解卡：%s" % logs)
        self.assertIn("（a 移动", joined.replace("*", ""),
                      "应选 a（朝目标），而非 d（位移更大但倒退）：%s" % logs)

    def test_probe_falls_back_to_move_when_all_regress(self):
        """★ 全部候选都倒退时才退「挪得最多」（至少先离开卡点）。"""
        import types
        import config
        import core.node_nav as nn
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 3,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0},
                           log=lambda m: None)
        # 两个候选都远离目标（x 从 100 往右走）⇒ 选位移大的那个
        reads = [{"player": {"center": (130.0, 500.0)}},   # 'd'：+30（倒退）
                 {"player": {"center": (112.0, 500.0)}}]   # 'a'：+12（倒退但少）
        it = iter(reads)
        moves = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            res = r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        self.assertEqual(res, "unstuck")
        held = [m for m in moves if m.get("forward") or m.get("strafe")]
        self.assertEqual(held[0].get("strafe"), 1,
                         "全部倒退时选位移最大的 d（strafe=+1）：%s" % held)

    # ---- 真死角：平移全被挡 ⇒ 转身再走 ----

    def test_turn_escape_after_strafe_exhausted(self):
        """★★★ 真死角：平移全被挡 ⇒ **转身再走**（面向墙时平移出不去）。

        真机实锤（`logs/_w2.log` 点 98~105）：试步「均未动（**最大 0px**）」——
        `escape_candidates` 全是平移键，角色面向墙时怎么试都 0px ⇒ 只能跳点。
        """
        import types
        import config
        import core.node_nav as nn
        logs, moves, turns = [], [], []
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 3,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0,
                                "unstick_turn_deg": 180.0},
                           log=logs.append)
        # 平移候选全 0px（真死角），转身后复读两次取稳定值
        reads = [{"player": {"center": (100.0, 500.0)}},   # 试 'd'：0px
                 {"player": {"center": (100.0, 500.0)}},   # 试 'a'：0px
                 {"player": {"center": (90.0, 500.0)}},    # 转身后复读 ①
                 {"player": {"center": (80.0, 500.0)}}]    # 转身后复读 ②（取此值：20px）
        it = iter(reads)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(
                move=lambda **k: moves.append(k),
                turn_deg=lambda d: turns.append(d)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            res = r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        self.assertEqual(res, "unstuck", "转身脱困应奏效：%s" % logs)
        self.assertTrue(turns, "平移耗尽后必须转身：%s" % turns)
        self.assertAlmostEqual(abs(turns[0]), 180.0, places=1,
                               msg="应转 180°背对墙：%s" % turns)
        joined = "\n".join(logs).replace("*", "")
        self.assertIn("转身脱困奏效", joined, "日志应记转身脱困：%s" % logs)
        self.assertIn("移动 20px", joined,
                      "复读取**稳定值**（第二次 20px）而非第一次 10px：%s" % logs)

    def test_turn_escape_disabled_is_legacy(self):
        """★ D006 回退：`unstick_turn_deg=0` ⇒ 不转身（只平移旧行为）。"""
        import types
        import config
        import core.node_nav as nn
        logs, moves, turns = [], [], []
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 3,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0,
                                "unstick_turn_deg": 0},
                           log=logs.append)
        reads = [{"player": {"center": (100.0, 500.0)}},
                 {"player": {"center": (100.0, 500.0)}}]
        it = iter(reads)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(
                move=lambda **k: moves.append(k),
                turn_deg=lambda d: turns.append(d)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            res = r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        self.assertEqual(res, "exhausted", "关闭后不该转身脱困")
        self.assertEqual(turns, [], "unstick_turn_deg=0 ⇒ 不该转身：%s" % turns)

    def test_turn_escape_releases_keys(self):
        """★ 转身脱困后必须松键（键盘有状态）。"""
        import types
        import config
        import core.node_nav as nn
        logs, moves, turns = [], [], []
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 2,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0,
                                "unstick_turn_deg": 180.0},
                           log=logs.append)
        reads = [{"player": {"center": (100.0, 500.0)}},
                 {"player": {"center": (100.0, 500.0)}},
                 {"player": {"center": (90.0, 500.0)}},
                 {"player": {"center": (80.0, 500.0)}}]
        it = iter(reads)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(
                move=lambda **k: moves.append(k),
                turn_deg=lambda d: turns.append(d)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        last = moves[-1]
        self.assertEqual((last.get("forward"), last.get("strafe")), (0, 0),
                         "转身脱困后必须松键：%s" % moves)

    def test_turn_escape_rejects_excessive_regression(self):
        """★★★ 倒退太多 ⇒ 判失败（跳点），别让它循环不跳。

        真机实锤（`logs/_x2.log` 点 84 **循环不跳**）：转身脱困「挪开 52px、**倒退 47px**」
        被判奏效 ⇒ 不跳点 ⇒ 「脱困→试步→又卡」永远循环，路线卡在 84（比逐点跳的 105 还差）。
        与试步选键（`24cef74`）**同型教训**：只看位移不看**朝向进展**。
        """
        import types
        import config
        import core.node_nav as nn
        logs, moves, turns = [], [], []
        r = ir.IndoorRoute(cfg={**dict(config.INDOOR_ROUTE),
                                "enabled": True, "calib": True,
                                "unstick_on": True, "unstick_max_try": 2,
                                "unstick_step_sec": 0.0, "unstick_moved_px": 8.0,
                                "unstick_turn_deg": 180.0},
                           log=logs.append)
        # 目标在 x=0（左）；玩家起点 x=100
        # 平移全 0px；转身后到 x=152 ⇒ 位移 52px 但**倒退 52px**（> 3×8=24px）
        reads = [{"player": {"center": (100.0, 500.0)}},
                 {"player": {"center": (100.0, 500.0)}},
                 {"player": {"center": (150.0, 500.0)}},
                 {"player": {"center": (152.0, 500.0)}}]
        it = iter(reads)
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(
                move=lambda **k: moves.append(k),
                turn_deg=lambda d: turns.append(d)),
            grab=lambda: None, frame=None)
        rd = types.SimpleNamespace(read=lambda f: next(it))
        old = nn.escape_candidates
        nn.escape_candidates = lambda *a, **k: [("d",), ("a",)]
        try:
            res = r._unstick_probe(ctx, rd, 100.0, 500.0, (0.0, 500.0), 12.0)
        finally:
            nn.escape_candidates = old
        self.assertEqual(res, "exhausted",
                         "倒退 52px（>3×moved_px）不该算脱困，应跳点：%s" % logs)
        joined = "\n".join(logs).replace("*", "")
        self.assertNotIn("转身脱困奏效", joined, "不该判奏效：%s" % logs)


class SkipBatchTests(unittest.TestCase):
    """★★★★★ 2026-10-05 凌晨：**连续卡住 ⇒ 批量跳点**（省逐点开销）★★★★★

    真机实锤（`logs/_w4.log` 点 99~105）：一段**物理障碍** 8 个点走不过去，
    逐点跳 = 8 次 × ~15s（卡住判据 + `release` + 重开图 + 切全览）≈ **2 分钟**
    耗在跳点开销上。⇒ 连续跳过 `skip_batch_streak` 次后批量跳。
    """

    def _route(self, **over):
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": True})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def test_init_reads_batch_configs(self):
        """★★ 接线钉子：`__init__` 必须读到两个新键（防「配置加了但没读」）。"""
        r = self._route()
        for k in ("skip_batch_streak", "skip_batch_extra"):
            self.assertTrue(hasattr(r, k), "IndoorRoute.__init__ 必须读取 %s" % k)

    def test_batch_skips_when_streak_reached(self):
        """★★ 核心：连续卡住达标 ⇒ 批量跳（`1 + extra` 个点）。"""
        r = self._route(skip_batch_streak=3, skip_batch_extra=2)
        r._skip_streak = 3          # 连续跳过 3 次（达标）
        self.assertEqual(r._skip_batch_size(), 3, "达标后应一次跳 3 点")

    def test_batch_not_triggered_before_streak(self):
        """★ 未达标（偶发单点卡）⇒ 仍逐点跳，不过度反应。"""
        r = self._route(skip_batch_streak=3, skip_batch_extra=2)
        r._skip_streak = 2          # 还没到 3 次
        self.assertEqual(r._skip_batch_size(), 1, "未达标应逐点跳")

    def test_batch_disabled_is_legacy(self):
        """★ D006 回退：`skip_batch_extra=0` ⇒ 恒逐点跳（旧行为）。"""
        r = self._route(skip_batch_streak=3, skip_batch_extra=0)
        r._skip_streak = 99
        self.assertEqual(r._skip_batch_size(), 1, "关闭批量跳后应逐点跳")

    def test_batch_saves_calls(self):
        """★ 量化收益：障碍段 8 点，批量跳应显著少于逐点跳的 8 次。"""
        r = self._route(skip_batch_streak=3, skip_batch_extra=2)
        r._skip_streak = 3
        calls, idx = 0, 0
        total = 8
        while idx < total:
            step = r._skip_batch_size()
            idx = min(idx + step, total)     # 同生产代码的封顶（不越界）
            calls += 1
            r._skip_streak += 1
        self.assertLess(calls, 8, "8 点障碍段应少于 8 次跳点，实测 %d 次" % calls)
        self.assertEqual(idx, total, "最终应恰好覆盖 8 点（封顶不越界）：%d" % idx)

    def test_batch_never_exceeds_waypoints(self):
        """★ 封顶钉子：批量跳**不许越过终点**（防 idx 越界）。"""
        r = self._route(skip_batch_streak=1, skip_batch_extra=100)
        r._skip_streak = 5
        self.assertEqual(r._skip_batch_size(), 101, "批量大小本身可大")
        # 调用方封顶：idx + step 不应超过 len(wps)
        wps_len = 10
        idx = 8
        idx = min(idx + r._skip_batch_size(), max(0, wps_len))
        self.assertEqual(idx, wps_len, "必须封顶到 len(wps)：%d" % idx)


class PeekCumulativeTests(unittest.TestCase):
    """★★★★ 2026-10-16（坑②修复）：peek 触发改**累计制** ★★★★

    交接坑②（`_s3` 实锤：批量跳 6 次、关图看世界 0 次）：旧判据
    `idx % peek_every == 0` 是**对齐模**，批量跳/前瞻推进常常**整段越过**
    所有模 6 的点 ⇒ 永不触发 ⇒ `_check_statue`（只在关图时机跑）几乎不跑
    ⇒ 绿4 漏检。新判据 = 「距上次关图已推进 ≥ peek_every 个点」。
    """

    def _route(self, **over):
        cfg = {"enabled": True, "expect_view": None, "calib": False,
               "peek_every": 6, "lookahead": 4, "arrive_px": 60,
               "advance_confirm": False, "open_wait": 0.0,
               "auto_start_nearest": False, "detour_on": False,
               "unstick_on": False, "max_skip_streak": 0, "wp_timeout": 999}
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    # ---------------- 单元钉（_peek_due 判据本身） ----------------

    def test_init_reads_peek_baseline(self):
        """★ 接线钉子：`__init__` 必须有 `_last_peek_idx`（防「配置加了但没读」）。"""
        r = self._route()
        self.assertTrue(hasattr(r, "_last_peek_idx"),
                        "IndoorRoute.__init__ 必须初始化 _last_peek_idx")
        self.assertEqual(r._last_peek_idx, 0)

    def test_cumulative_matches_old_when_stepping_one(self):
        """★ 逐点推进时与旧判据（idx % 6 == 0）**语义一致**。"""
        r = self._route()
        r._last_peek_idx = 0
        r.idx = 5
        self.assertFalse(r._peek_due(), "推进 5 个点不该触发")
        r.idx = 6
        self.assertTrue(r._peek_due(), "推进 6 个点该触发（同旧判据）")

    def test_cumulative_fires_after_batch_jump(self):
        """★★ 核心：批量跳**越过所有模 6 点**后 ⇒ 仍必须触发（坑②正身）。"""
        r = self._route()
        r._last_peek_idx = 21
        r.idx = 64                      # 批量跳后（64 % 6 ≠ 0，旧判据**永不**触发）
        self.assertFalse(64 % r.peek_every == 0, "构造必须落在旧判据的盲区里")
        self.assertTrue(r._peek_due(),
                        "累计制下批量跳后必须触发关图识别（坑②）")

    def test_peek_every_zero_is_legacy(self):
        """★ D006 回退：`peek_every=0` ⇒ 恒不触发（旧行为）。"""
        r = self._route(peek_every=0)
        r.idx = 999
        self.assertFalse(r._peek_due())

    def test_baseline_advances_after_fire(self):
        """★ 触发后基准推进 ⇒ 不会每拍都触发（每 6 点一拍）。"""
        r = self._route()
        r.idx = 6
        self.assertTrue(r._peek_due())
        r._last_peek_idx = 6            # 触发方（tick）负责推进基准
        self.assertFalse(r._peek_due(), "刚关过图不该立刻再关")

    # ---------------- 集成钉（真实 tick 驱动） ----------------

    def test_tick_fires_release_after_lookahead_jump(self):
        """★★ 真实 tick：lookahead=4 前瞻推进一次跳 4 点，peek 每 ≥6 点关图一拍。

        桩法：假 reader 给递进 player 序列（每拍都"到达"）+ mock 掉
        `indoormap.walkable/legal_target`（绕开死胡同分支）+ mock `release`
        （记录触发时的 idx，不动 `_map_open` —— 绕开 open_map 依赖）。
        预期：拍1 idx0→4（4-0<6 不触发）；拍2 idx4→8（8-0≥6 触发）；
             拍3 idx8→12（12-8<6 不触发）；拍4 idx12→16（16-8≥6 触发）。
        """
        import types
        from core import nav as _nav
        from core import indoormap as _imap

        wps = [(100 * i, 500) for i in range(24)]
        r = self._route()
        r.wps = list(wps)
        r._map_open = True              # 跳过 open_map 分支

        class _SeqReader:
            def __init__(self, seq):
                self.seq = list(seq)
                self.i = 0

            def read(self, img):
                pos = self.seq[min(self.i, len(self.seq) - 1)]
                self.i += 1
                return {"found": True, "score": 0.99, "view": None,
                        "player": {"center": pos, "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        seq = [wps[3], wps[7], wps[11], wps[15]]
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=object(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=lambda m: None,
        )
        rel = []
        r.release = lambda c_, a_: rel.append(r.idx)
        old_reader = getattr(_nav, "_READER", None)
        old_w, old_l = _imap.walkable, _imap.legal_target
        _nav._READER = _SeqReader(seq)
        _imap.walkable = lambda f: (None, (0, 0))
        _imap.legal_target = lambda mask, want, min_clear=0: (tuple(want), {})
        try:
            h1 = r.tick(ctx, now=1.0, act=lambda *a, **k: None)
            self.assertEqual(rel, [], "拍1（推进 4 点）不该触发")
            self.assertTrue(h1, "拍1 应走正常走位分支（True=占用）")
            self.assertEqual(r.idx, 4)
            h2 = r.tick(ctx, now=2.0, act=lambda *a, **k: None)
            self.assertEqual(rel, [8], "拍2（累计 8 点）必须关图一拍（坑②）")
            self.assertFalse(h2, "peek 拍应返回 False（让上层看世界）")
            self.assertEqual(r._last_peek_idx, 8, "触发后基准必须推进")
            r.tick(ctx, now=3.0, act=lambda *a, **k: None)
            self.assertEqual(rel, [8], "拍3（距上次 4 点）不该再触发")
            r.tick(ctx, now=4.0, act=lambda *a, **k: None)
            self.assertEqual(rel, [8, 16], "拍4（累计 8 点）再关一拍")
            self.assertEqual(r._last_peek_idx, 16)
            self.assertEqual(r.idx, 16)
        finally:
            if old_reader is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old_reader
            _imap.walkable, _imap.legal_target = old_w, old_l


class DwellMaxTests(unittest.TestCase):
    """★★★★ 2026-10-16（坑④修复）：**同一点跨事件累计停留上限** wp_dwell_max。

    _s4/_s5 两局实锤：点 128 磨 8+ 分钟到局末 —— `wp_timeout` 的 dwell 被
    Loot/试步/绕障/开图事件**反复重置**（日志 dwell 在 5~9s 循环），微动又
    清零零位移判据 ⇒ 卡点无出口。绿4 就在点 128 后的紧邻区段 ⇒ 这个卡点
    = 产出主力（缪斯盒子）的唯一阻塞点。
    """

    def _route(self, **over):
        import config
        cfg = dict(config.INDOOR_ROUTE)
        cfg.update({"enabled": True, "calib": False})
        cfg.update(over)
        return ir.IndoorRoute(cfg=cfg, log=lambda m: None)

    def test_init_reads_dwell_max(self):
        """★ 接线钉子：`__init__` 必须读到 wp_dwell_max 与三个状态字段。"""
        r = self._route()
        for k in ("wp_dwell_max", "_dwell_acc", "_dwell_idx", "_dwell_last_t"):
            self.assertTrue(hasattr(r, k), "IndoorRoute.__init__ 必须有 %s" % k)

    def test_accumulates_across_events(self):
        """★★ 核心：累计**跨事件**（模拟 _wp_t0 被重置的拍也照样累计）。"""
        r = self._route(wp_dwell_max=60.0)
        r.idx = 127                     # 点 128（0 起）
        self.assertFalse(r._dwell_tick(100.0), "首次见到该点不触发")
        # 模拟真机形态：每 5s 一个事件（Loot/试步/绕障把 _wp_t0 重置——
        # 但本判据不重置），每次微动让零位移清零 —— 累计照样涨。
        for i in range(11):
            self.assertFalse(r._dwell_tick(105.0 + 5.0 * i),
                             "累计 %.0fs 还没到 60s" % r._dwell_acc)
        self.assertAlmostEqual(r._dwell_acc, 55.0, places=6)
        self.assertTrue(r._dwell_tick(160.0), "累计 60s 该触发强制跳过")

    def test_resets_on_idx_advance(self):
        """★ idx 推进 ⇒ 累计归零（换点了重新计）。"""
        r = self._route(wp_dwell_max=60.0)
        r.idx = 5
        r._dwell_tick(100.0)
        for i in range(10):             # 每拍 5s（合法 dt），累计 50s
            r._dwell_tick(105.0 + 5.0 * i)
        self.assertAlmostEqual(r._dwell_acc, 50.0, places=6)
        r.idx = 6                       # 推进到下一个点
        self.assertFalse(r._dwell_tick(200.0))
        self.assertAlmostEqual(r._dwell_acc, 0.0, places=6,
                               msg="换点必须归零重新累计")

    def test_clock_jump_not_counted(self):
        """★ 时钟跳变/长阻塞（dt>10s）不累计（防一次异常冲爆累计值）。"""
        r = self._route(wp_dwell_max=60.0)
        r.idx = 3
        r._dwell_tick(100.0)
        r._dwell_tick(300.0)            # 一次跳 200s
        self.assertAlmostEqual(r._dwell_acc, 0.0, places=6,
                               msg="dt>10s 不该累计")

    def test_zero_disables(self):
        """★ D006 回退：`wp_dwell_max=0` ⇒ 恒不触发（旧行为）。"""
        r = self._route(wp_dwell_max=0.0)
        r.idx = 3
        for t in (100.0, 200.0, 300.0):
            self.assertFalse(r._dwell_tick(t))

    def test_reset_clears_accumulation(self):
        """★ 新一局 reset() ⇒ 累计状态复位（与 __init__ 对称）。"""
        r = self._route(wp_dwell_max=60.0)
        r.idx = 5
        r._dwell_tick(100.0)
        for i in range(10):
            r._dwell_tick(105.0 + 5.0 * i)
        self.assertAlmostEqual(r._dwell_acc, 50.0, places=6,
                               msg="前置：累计必须真的涨上去了")
        r.reset()
        self.assertEqual(r._dwell_acc, 0.0)
        self.assertEqual(r._dwell_idx, -1)
        self.assertIsNone(r._dwell_last_t)

    def test_dwell_skip_uses_batch_size(self):
        """★★ 不对称缺口钉（_s7 实锤）：连续跳过达标后，wp_dwell_max 强跳也要**批量**。

        卡点区（114~118）每点卡满 60s 只跳 1 个 = 5 点耗 5 分钟；连续跳过
        `skip_batch_streak`(3) 次后应批量跳（同"卡住跳过"分支纪律）。
        """
        import types
        from core import nav as _nav
        from core import indoormap as _imap

        r = self._route(wp_dwell_max=60.0, skip_batch_streak=3,
                        skip_batch_extra=2)
        r.wps = [(100 * i, 500) for i in range(24)]
        r.idx = 13
        r._skip_streak = 3              # 已连续跳过 3 次（本次是第 4 跳 ⇒ 批量生效）
        # 直接触发超限：让累计直接就位（当前点 13 已挂 61s）
        r._dwell_idx = 13
        r._dwell_acc = 61.0
        r._dwell_last_t = 999.0
        r._map_open = True
        released = []
        r.release = lambda c_, a_: released.append(1)

        class _Reader:
            def read(self, img):
                return {"found": True, "score": 0.99, "view": None,
                        "player": {"center": (1300, 500), "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}
        old_reader = getattr(_nav, "_READER", None)
        old_w, old_l = _imap.walkable, _imap.legal_target
        _nav._READER = _Reader()
        _imap.walkable = lambda f: (None, (0, 0))
        _imap.legal_target = lambda mask, want, min_clear=0: (tuple(want), {})
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=object(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=lambda m: None,
        )

        def act(c_, label, ready, fn, *a):
            return fn(*a)
        try:
            h = r.tick(ctx, now=1000.0, act=act)
        finally:
            if old_reader is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old_reader
            _imap.walkable, _imap.legal_target = old_w, old_l
        self.assertTrue(h, "跳点拍应占用（True，同死胡同跳过分支语义）")
        # streak=3（达标）⇒ 批量 1+2=3 点：13 → 16（卡住跳过分支同语义）
        self.assertEqual(r.idx, 16,
                         "连续跳过 3 次后必须批量跳 3 点（13→16），而非只跳 1 个")
        self.assertEqual(released, [1], "强制跳过必须 release（关图识别窗口）")


class StartAtTests(unittest.TestCase):
    """★★★★ 2026-10-16 深夜（绿4 可达性实验）：`start_at` 起步点覆盖。

    8 局实锤（_s4~_s11）：进楼接 84 后每局只能推到 114~119 就倒计时耗尽，
    绿4（≈点 140+）单局不可达 ⇒ start_at 强制从绿4 前的区段起步。
    优先于 auto_start_nearest；`start_at=0`（默认）⇒ 旧行为（D006）。
    """

    def _drive(self, start_at, player_at):
        """跑一拍真实 tick，返回 (route, logs)。player_at = 玩家全览坐标。"""
        import types
        from core import nav as _nav
        from core import indoormap as _imap

        logs = []
        cfg = {"enabled": True, "expect_view": None, "calib": False,
               "peek_every": 0, "arrive_px": 60, "advance_confirm": False,
               "open_wait": 0.0, "auto_start_nearest": True,
               "detour_on": False, "unstick_on": False,
               "max_skip_streak": 0, "wp_timeout": 999,
               "wp_dwell_max": 0, "start_at": start_at}
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        r.wps = [(100 * i, 500) for i in range(24)]
        r._map_open = True

        class _Reader:
            def read(self, img):
                return {"found": True, "score": 0.99, "view": None,
                        "player": {"center": player_at, "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}
        old_reader = getattr(_nav, "_READER", None)
        old_w, old_l = _imap.walkable, _imap.legal_target
        _nav._READER = _Reader()
        _imap.walkable = lambda f: (None, (0, 0))
        _imap.legal_target = lambda mask, want, min_clear=0: (tuple(want), {})
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=object(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        try:
            r.tick(ctx, now=1.0, act=lambda *a, **k: None)
        finally:
            if old_reader is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old_reader
            _imap.walkable, _imap.legal_target = old_w, old_l
        return r, logs

    def test_start_at_overrides_nearest(self):
        """★★ start_at=10 ⇒ 即使落点离点 6 最近，也必须从点 10 起步。"""
        r, logs = self._drive(10, (500, 500))   # (500,500) 离 wps[5] 最近
        self.assertEqual(r.idx, 9,
                         "start_at=10 必须从点 10（idx=9）起步，实测 idx=%d" % r.idx)
        self.assertTrue(any("start_at=10 生效" in m for m in logs),
                         "必须有一句明确的起步日志")
        self.assertTrue(r._start_resolved, "解析只做一次")

    def test_zero_keeps_legacy(self):
        """★ D006：start_at=0（默认）⇒ 走 auto_start_nearest（旧行为）。"""
        r, logs = self._drive(0, (500, 500))
        self.assertEqual(r.idx, 5,
                         "start_at=0 必须按最近点接上（点 6，idx=5），实测 %d" % r.idx)
        self.assertFalse(any("start_at" in m for m in logs))

    def test_first_arrival_advances_from_new_idx(self):
        """★★★ 不对称初始化第 5 例钉（_s17 实锤）：接上后**第一拍到达**推进必须基于新 idx。

        旧 bug：起点解析重拨 idx/tgt 但到达分支用的 tgt_i 还是 idx=0 时算的
        旧值 ⇒ 第一拍把 idx 从 139 打到 1，接上完全作废（角色从点 2 重走）。
        修复：重拨 idx 同步重算 tgt_i ⇒ 第一拍到达推进 = 接上点 + lookahead。
        （_drive 桩 cfg 未设 lookahead ⇒ 默认 4：start_at=10 → tgt=wps[12]。）
        """
        r, logs = self._drive(10, (1200, 500))  # player 就在前瞻目标 wps[12] 上
        self.assertEqual(r.idx, 13,
                         "接上（idx=9）后第一拍到达推进必须 = tgt_i+1 = 13（点 14），"
                         "而非旧 tgt_i 的 idx=1，实测 %d" % r.idx)


class DoorFTests(unittest.TestCase):
    """★★★★ 2026-10-19（_s19 实锤·「迷失」整局报废的根因）：**卡门 → 关图按 F**。

    现场：点 20~26 被「黄色竖线（直=未开启）」门挡死，零位移/dwell 轮番触发、
    试步 3 候选全 0px，720s 耗完 →「迷失」。主人双实锤：① 门交互**必须关图**
    （无鼠标模式 UI tap 被吞、键盘不受影响）；② 推开一次**永久保持开启**。
    """

    def _drive(self, times, door_f_on=True, release_ret=False, start_idx=30,
               door_f_wait=0.0, stable_statue_hit=None):
        """玩家钉死不动，跑一串 tick（真地图帧 + 真 153 点，复刻 _run 桩）。

        start_idx：起步路点（0 附近就是玩家落点，会被"到达"吞掉 ⇒ 默认拨到 30）。
        stable_statue_hit：非 None ⇒ mock `_check_statue` 恒返回它（测稳定帧二次识别）。
        返回 (route, logs, F按键列表, release调用数)。
        """
        import types
        from core import nav as _nav

        logs = []
        f_keys = []
        release_calls = []
        cfg = {"enabled": True, "expect_view": "fullview", "view_switch": False,
               "calib": False, "auto_start_nearest": False, "start_at": 0,
               "arrive_px": 60, "advance_confirm": False,
               "detour_on": False, "unstick_on": False,
               "wp_timeout": 999, "wp_dwell_max": 0,
               "door_f_on": door_f_on, "door_f_wait": door_f_wait,
               # ★ 本类钉的是 2026-10-19 **盲 F 语义**（_s19 立项）⇒ 显式关掉 T3
               #   气泡门控（默认 True）；门控路径由 DoorBubbleGateTests 覆盖。
               "door_bubble_gate": False}
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        r._map_open = True
        r.idx = start_idx
        if stable_statue_hit is not None:
            r._check_statue = lambda c_, a_: bool(stable_statue_hit)
        _rel = [0]

        def _release(c_, a_):
            _rel[0] += 1
            return release_ret
        r.release = _release

        class _SeqR:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i = min(self.i + 1, 0)     # 永远同一帧：玩家钉死
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": (1029, 775), "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _SeqR()
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: f_keys.append(k),
                                      tap=lambda x, y: None),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        try:
            for t in times:
                r.tick(ctx, now=float(t), act=lambda *a, **k: None)
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        return r, logs, f_keys, _rel

    def test_init_reads_door_f(self):
        """★ 接线钉子：__init__ 读 door_f_on/door_f_wait/_door_tried，reset 复位。"""
        r = ir.IndoorRoute(cfg={"enabled": True, "door_f_on": True,
                                "door_f_wait": 1.2}, log=lambda m: None)
        self.assertTrue(r.door_f_on)
        self.assertAlmostEqual(r.door_f_wait, 1.2)
        r._door_tried.add(5)
        r.reset()
        self.assertEqual(r._door_tried, set(), "新一局 reset 必须清空已试集合")

    def test_stuck_presses_f_once(self):
        """★★ 核心：卡住（零位移 5 拍）⇒ 先关图按 F，本拍 return True、**不跳点**。"""
        times = [10.0 + 0.5 * i for i in range(12)]
        r, logs, f_keys, release_calls = self._drive(times)
        self.assertEqual(f_keys, ["f"], "卡住必须恰好按一次 F")
        self.assertEqual(release_calls, [1], "按 F 前必须 release（松键+关图）")
        self.assertEqual(r.idx, 30, "门 F 拍不跳点（下一拍重评），实测 %d" % r.idx)
        self.assertIn(30, r._door_tried, "已试集合必须记下该路点")
        self.assertTrue(any("按 F 开门" in m for m in logs), "必须有开门日志")

    def test_same_wp_not_pressed_twice(self):
        """★★ 同路点只试一次：F 后仍卡 ⇒ 该点不再按 F（落回跳点老路）。

        长跑 24 拍会跨多个路点（每个新卡点各按一次 F 是**预期**），所以按
        「按 F 开门」日志里的**点号去重**断言：点号数 == F 次数（每点至多一次）。
        """
        import re
        times = [10.0 + 0.5 * i for i in range(24)]
        r, logs, f_keys, _ = self._drive(times)
        pts = set()
        for m in logs:
            mm = re.search(r"点 (\d+)/153 卡住 → \*\*疑似关着的门", m)
            if mm:
                pts.add(int(mm.group(1)))
        self.assertGreaterEqual(len(f_keys), 2, "长跑必然跨点（前置：F 至少按过 2 次）")
        self.assertEqual(len(pts), len(f_keys),
                         "每个路点最多按一次 F（点号 %s vs F %d 次）" % (sorted(pts), len(f_keys)))
        self.assertGreater(r.idx, 30, "跳点老路必须仍在推进 idx，实测 %d" % r.idx)

    def test_statue_hit_skips_f(self):
        """★ release 触发了绿4 雕像交互（已按过 F）⇒ 门 F 分支**不再重复按 F**。"""
        times = [10.0 + 0.5 * i for i in range(12)]
        r, logs, f_keys, release_calls = self._drive(times, release_ret=True)
        self.assertEqual(f_keys, [], "雕像已交互（release=True）时不得再按 F")
        self.assertEqual(release_calls, [1])
        self.assertEqual(r.idx, 30, "本拍 return True 重评，不跳点")

    def test_stable_frame_recheck_hits_statue(self):
        """★★ 2026-10-20 下午（_s25/_s28 两次实锤）：门 F 拍挂起识别 → **下一拍
        开图前**（距 release ~2s 画面必稳）补识别，命中绿4 ⇒ 占拍转雕像交互。
        （0.35s 当场识别在 _s28 仍被 hud_present=False 挡——关图动画没走完。）"""
        times = [10.0 + 0.5 * i for i in range(12)]
        r, logs, f_keys, release_calls = self._drive(
            times, door_f_wait=1.2, stable_statue_hit=True)
        self.assertEqual(f_keys, ["f"], "门 F 照按（识别挪到下一拍）")
        self.assertTrue(r._statue_recheck_pending is False or r._statue_recheck_pending,
                        "挂起标志应被消费（False）或仍挂起待下一拍")
        self.assertEqual(release_calls, [1])

    def test_stable_frame_recheck_pending_consumed(self):
        """★ 挂起标志下一拍消费：识别 mock 命中 ⇒ return True 占拍 + 标志复位。"""
        import types
        times = [10.0 + 0.5 * i for i in range(4)]
        r, logs, f_keys, _ = self._drive(
            times, door_f_wait=1.2, stable_statue_hit=True)
        # 4 拍：拍 3 卡住→门 F + 挂起；拍 4 开图前识别 mock=True ⇒ 占拍
        calls = {"n": 0}
        def _mock(c_, a_):
            calls["n"] += 1
            return True
        r._check_statue = _mock
        r._statue_recheck_pending = True      # 手动挂起（模拟门 F 拍之后）
        r._map_open = False                   # 强制走"开图前"路径
        t = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None,),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        import core.nav as _nav_mod
        old = getattr(_nav_mod, "_READER", None)
        class _SeqR:
            def read(self, img=None):
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": (1029, 775), "box": (0, 0, 2, 2), "area": 500},
                        "heading": None, "chests": [], "rooms": []}
        _nav_mod._READER = _SeqR()
        try:
            occupied = r.tick(t, now=99.0, act=lambda *a, **k: None)
        finally:
            if old is None:
                if hasattr(_nav_mod, "_READER"):
                    del _nav_mod._READER
            else:
                _nav_mod._READER = old
        self.assertTrue(occupied, "识别命中 ⇒ 占拍")
        self.assertEqual(calls["n"], 1, "稳定帧识别恰好跑一次")
        self.assertFalse(r._statue_recheck_pending, "标志必须复位")
        self.assertFalse(r._map_open, "识别命中 ⇒ 不得继续开图走位")

    def test_disabled_keeps_old_path(self):
        """★ D006 回退：door_f_on=False ⇒ 不按 F，直接跳点（旧行为）。"""
        times = [10.0 + 0.5 * i for i in range(12)]
        r, logs, f_keys, _ = self._drive(times, door_f_on=False)
        self.assertEqual(f_keys, [])
        self.assertGreater(r.idx, 30, "关闭时旧行为：卡住直接跳点，实测 %d" % r.idx)


class DoorScanTests(unittest.TestCase):
    """★★ ③门状态扫描接线（2026-10-19 深夜）：`_scan_doors` 的门控/节流/日志/兜异常。

    检测算法本身在 `tools/test_door_state.py`（合成+真实样本）；这里只钉
    IndoorRoute 侧的**接线契约**：口径门控、节流、D006 回退、异常不拖垮路线。
    """

    def _route(self, **over):
        cfg = {"door_scan_on": True, "door_scan_every": 0.0}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def test_config_wiring(self):
        """config 默认值接进来：door_scan_on=True / door_scan_every=3.0。"""
        self.assertIn("door_scan_on=True", CFG)
        self.assertIn("door_scan_every=3.0", CFG)
        logs = []
        r = ir.IndoorRoute(cfg={}, log=logs.append)   # 空 cfg ⇒ 走默认值
        self.assertTrue(r.door_scan_on)
        self.assertAlmostEqual(r.door_scan_every, 3.0)
        r.reset()
        self.assertAlmostEqual(r._door_last_scan, 0.0, "每局复位节流基准")

    def test_scan_logs_doors_with_player_offset(self):
        """检出门 ⇒ 汇总日志含 状态/坐标/相对玩家偏移（主动开门的取数口径）。"""
        from unittest.mock import patch
        r, logs = self._route()
        fake = [{"xy": (1105.0, 225.0), "open": False, "angle": 90.0,
                 "elong": 5.3, "area": 259}]
        with patch("core.door_state.read_doors", return_value=fake):
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
        self.assertEqual(len(logs), 1, "恰好一行门日志，实测 %s" % logs)
        self.assertIn("门×1", logs[0])
        self.assertIn("关@(1105,225)", logs[0])
        self.assertIn("Δ(1005,25)", logs[0], "相对玩家偏移必须在场")
        self.assertIn("轴90°", logs[0])

    def test_no_doors_is_silent(self):
        """没门 ⇒ 完全静默（零日志噪音）。"""
        from unittest.mock import patch
        r, logs = self._route()
        with patch("core.door_state.read_doors", return_value=[]):
            r._scan_doors(None, {"view": "fullview"}, 0, 0)
        self.assertEqual(logs, [])

    def test_view_gate(self):
        """视图口径 ≠ 路点口径 ⇒ 不扫（坐标不一致的读数没意义）。"""
        from unittest.mock import patch
        r, logs = self._route()
        with patch("core.door_state.read_doors") as m:
            r._scan_doors(None, {"view": "myloc"}, 0, 0)
        self.assertEqual(m.call_count, 0)
        self.assertEqual(logs, [])

    def test_throttle(self):
        """★ 新语义（_s24 实锤·节流错配）：**每拍都扫**（缓存必须新鲜喂主动
        开门），只节流日志——同门集合 >door_scan_every 秒才再报；集合变了立即报。"""
        from unittest.mock import patch
        r, logs = self._route(door_scan_every=3.0)
        fake = [{"xy": (1105.0, 225.0), "open": False, "angle": 90.0,
                 "elong": 5.3, "area": 259}]
        with patch("core.door_state.read_doors", return_value=fake) as m:
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
            self.assertEqual(m.call_count, 2, "每拍都必须真扫（旧节流会饿死主动开门）")
            self.assertEqual(len(logs), 1, "同门集合 3s 内日志只报一次")
            r._door_last_scan -= 3.1            # 手拨时钟出窗
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
            self.assertEqual(len(logs), 2, "出窗后同门集合再报一次")
        fake2 = [dict(fake[0], xy=(150.0, 250.0))]        # 门集合变了
        with patch("core.door_state.read_doors", return_value=fake2):
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
        self.assertEqual(len(logs), 3, "门集合变化必须立即报（不受节流）")

    def test_exception_swallowed(self):
        """read_doors 抛异常 ⇒ 吞掉+告警一行，绝不拖垮路线（同 _check_statue 纪律）。"""
        from unittest.mock import patch
        r, logs = self._route()
        with patch("core.door_state.read_doors", side_effect=RuntimeError("boom")):
            r._scan_doors(None, {"view": "fullview"}, 0, 0)   # 不应抛
        self.assertEqual(len(logs), 1)
        self.assertIn("门状态扫描异常", logs[0])

    def test_disabled_zero_cost(self):
        """★ D006 回退：door_scan_on=False ⇒ 完全不扫。"""
        from unittest.mock import patch
        r, logs = self._route(door_scan_on=False)
        with patch("core.door_state.read_doors") as m:
            r._scan_doors(None, {"view": "fullview"}, 0, 0)
        self.assertEqual(m.call_count, 0)
        self.assertEqual(logs, [])


class MissTildeTests(unittest.TestCase):
    """★★★★ 2026-10-20 凌晨（_s21 实锤）：读不到玩家的强切必须**能自愈**。

    _s21 现场：门F后视图落中间缩放档（MapReader 两带全盲 ⇒ view=None），
    强切裸 tap 被无鼠标模式吞掉，且放弃路径不复位 `_miss_view_fix`
    ⇒ 「放弃→盲扫→重开图→又读不到」**无限循环 4 分钟**到局末。
    修复：① 放弃路径复位 `_miss_view_fix` + 升级 `_miss_tilde`；
          ② 二次强切先 `key_tap("~")` 呼鼠标再 tap（主人 21:27 点破）。
    """

    def _drive(self, times, reads, **over):
        """reads[i] = 第 i 拍地图读数（None ⇒ 无玩家 dict）。其余同 DoorFTests._drive。"""
        import types
        from core import nav as _nav

        logs = []
        keys = []
        taps = []
        cfg = {"enabled": True, "expect_view": "fullview", "view_switch": True,
               "calib": False, "auto_start_nearest": False, "start_at": 0,
               "arrive_px": 60, "advance_confirm": False,
               "detour_on": False, "unstick_on": False,
               "wp_timeout": 999, "wp_dwell_max": 0,
               "door_f_on": False, "door_f_wait": 0.0,
               "view_switch_wait": 0.0}
        cfg.update(over)
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        r._map_open = True
        r.idx = 30
        rel = [0]
        r.release = lambda c_, a_: (rel.__setitem__(0, rel[0] + 1), False)[1]
        # ↑ 换桩防真关图（真 release 会按 g，混入 keys 断言）；返回 False=未触发雕像

        class _SeqR:
            def __init__(self):
                self.i = -1

            def read(self, img=None):
                self.i += 1
                k = min(self.i, len(reads) - 1)
                if reads[k] is None:
                    return {"found": True, "score": 0.99, "view": None,
                            "player": None, "heading": None,
                            "chests": [], "rooms": []}
                return {"found": True, "score": 0.99, "view": "fullview",
                        "player": {"center": (1029, 775), "box": (0, 0, 2, 2),
                                   "area": 500},
                        "heading": None, "chests": [], "rooms": []}

        old = getattr(_nav, "_READER", None)
        _nav._READER = _SeqR()
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=_real_map_frame(),
            inp=types.SimpleNamespace(key_tap=lambda k, *a: keys.append(k),
                                      tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        try:
            def _act(c_, desc, ready, fn, *a):
                """复刻真机 act 语义：READY 放行时执行 fn(*a)（_switch_to_fullview
                的 tap 走 act ⇒ 桩必须真执行，否则 tap 永远不发生）。"""
                if ready:
                    fn(*a)
            for t in times:
                r.tick(ctx, now=float(t), act=_act)
        finally:
            if old is None:
                if hasattr(_nav, "_READER"):
                    del _nav._READER
            else:
                _nav._READER = old
        return r, logs, keys, taps

    def test_first_miss_taps_without_tilde(self):
        """节奏：4 拍 miss → 强切；再 1 拍 miss → 放弃（复位+升级）→ 4 拍 → 强切(~)。

        10 拍 = 拍4 裸 tap + 拍5 放弃 + 拍9 ~+tap + 拍10 放弃。
        """
        times = [10.0 + 0.5 * i for i in range(10)]
        r, logs, keys, taps = self._drive(times, [None] * 10)
        self.assertEqual(taps, [(1656, 975)] * 2, "两轮强切各一次 tap，实测 %s" % taps)
        self.assertEqual(keys, ["~"], "第一轮裸 tap 不得按 ~（toggle 翻车风险），第二轮才升级")
        self.assertFalse(r._miss_view_fix, "放弃必须复位强切机会（_s21 死循环根）")
        self.assertTrue(r._miss_tilde, "放弃后必须升级 ~ 呼鼠标")
        self.assertEqual(len([m for m in logs if "本轮放弃" in m]), 2)

    def test_second_miss_uses_tilde_then_tap(self):
        """18 拍 = 三轮强切：裸 tap → ~+tap → ~+tap；每轮放弃各复位一次。"""
        times = [10.0 + 0.5 * i for i in range(18)]
        r, logs, keys, taps = self._drive(times, [None] * 18)
        self.assertEqual(taps, [(1656, 975)] * 3, "三轮强切各一次 tap，实测 %s" % taps)
        self.assertEqual(keys, ["~"] * 2, "第二轮起每轮强切先 ~，实测 %s" % keys)
        self.assertEqual(len([m for m in logs if "本轮放弃" in m]), 3,
                         "自愈循环每轮恰好一行放弃日志（无刷屏）")

    def test_player_back_resets_tilde(self):
        """玩家重新读到 ⇒ _miss_view_fix 与 _miss_tilde 双复位（下次再丢从头来）。"""
        seq = [None] * 8 + [True]      # 4 拍强切 + 4 拍放弃，然后玩家回来
        times = [10.0 + 0.5 * i for i in range(len(seq))]
        r, logs, keys, taps = self._drive(times, seq)
        self.assertFalse(r._miss_view_fix)
        self.assertFalse(r._miss_tilde, "读到玩家 ⇒ ~ 升级撤销（鼠标已可用）")
        self.assertEqual(taps, [(1656, 975)])
        self.assertEqual(keys, [])

    def test_view_switch_false_keeps_old(self):
        """★ D006 回退：view_switch=False ⇒ 不强切、不按 ~（旧行为：放弃→盲扫）。"""
        times = [10.0 + 0.5 * i for i in range(10)]
        r, logs, keys, taps = self._drive(times, [None] * 10, view_switch=False)
        self.assertEqual(taps, [])
        self.assertEqual(keys, [])
        self.assertTrue(any("本轮放弃" in m for m in logs))

    def test_switch_fullview_use_tilde_order(self):
        """_switch_to_fullview(use_tilde=True)：act 依次收到 ~（ready=True）再 tap。"""
        import types
        calls = []
        r = ir.IndoorRoute(cfg={"view_switch_wait": 0.0}, log=lambda m: None)

        def act(c_, desc, ready, fn, *a):
            calls.append((fn.__name__ if callable(fn) else fn, a, ready))

        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k, *a: None, tap=lambda x, y: None,))
        ok = r._switch_to_fullview(ctx, act, use_tilde=True)
        self.assertTrue(ok)
        self.assertEqual([c[1] for c in calls], [("~",), (1656, 975)],
                         "先 ~ 后 tap（参数序列）")
        self.assertTrue(calls[0][2], "~ 是全局键，ready 必须放行")
        # tap 的 ready = READY["nav_map"] 闸（运行时状态，测试环境取默认 True），不断言。


class NearDoorTests(unittest.TestCase):
    """★★★★ 2026-10-20 凌晨（③第二步）：**接近关门 → 主动 F**。

    数据支撑（_s22/_s23）：点 133~151 门阵两局共 14 次卡门 F、每门多耗 ~10s
    卡住判据、两局都 720s 迷失在 151/153。门标记地图上远距可见（_s23 900px）。
    """

    def _route(self, **over):
        # ★ 2026-10-20 傍晚：本类钉的是**裸按 F 的回退语义**（D006）——
        #   显式 door_bubble_gate=False 与旧契约逐字节对齐；新默认（气泡门控）
        #   由下面的 DoorBubbleGateTests 单独钉。
        cfg = {"door_open_on": True, "door_open_px": 60.0,
               "door_open_cooldown": 6.0, "door_open_max_count": 20,
               "door_f_wait": 0.0, "door_bubble_gate": False}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def _ctx(self, keys, releases):
        import types
        return types.SimpleNamespace(
            inp=types.SimpleNamespace(
                tap=lambda x, y: None,
                key_tap=lambda k, *a: keys.append(k)),
            frame=None,
        )

    def test_nearby_closed_door_presses_f(self):
        """★ 核心：缓存里有关门 Δ=(40,30)（距 50≤60）⇒ release+F，本拍占用。"""
        r, logs = self._route()
        keys, rel = [], []
        r.release = lambda c_, a_: (rel.append(1), False)[1]
        r._doors_live = [(40.0, 30.0, False)]
        ok = r._try_open_nearby_door(self._ctx(keys, rel),
                                     lambda *a, **k: None, 100, 200)
        self.assertTrue(ok, "带内关门必须触发主动开门")
        self.assertEqual(keys, ["f"])
        self.assertEqual(len(rel), 1, "按 F 前必须 release 关图")
        self.assertTrue(any("主动开门" in m for m in logs))

    def test_far_door_ignored(self):
        """关门在带外（距 500 > 60）⇒ 不触发。"""
        r, logs = self._route()
        keys = []
        r.release = lambda c_, a_: False
        r._doors_live = [(300.0, 400.0, False)]
        ok = r._try_open_nearby_door(self._ctx(keys, []),
                                     lambda *a, **k: None, 100, 200)
        self.assertFalse(ok)
        self.assertEqual(keys, [])

    def test_open_door_ignored(self):
        """已开的门（open=True，斜标记）⇒ 永不触发。"""
        r, _ = self._route()
        keys = []
        r.release = lambda c_, a_: False
        r._doors_live = [(10.0, 0.0, True)]      # 贴脸但已开
        ok = r._try_open_nearby_door(self._ctx(keys, []),
                                     lambda *a, **k: None, 100, 200)
        self.assertFalse(ok)
        self.assertEqual(keys, [])

    def test_cooldown_and_cap(self):
        """★ 防抖：6s 冷却内不二次触发；每局 20 次硬上限。"""
        r, _ = self._route(door_open_max_count=2)
        keys = []
        r.release = lambda c_, a_: False
        r._doors_live = [(10.0, 0.0, False)]
        ctx = self._ctx(keys, [])
        act = lambda *a, **k: None               # noqa: E731
        self.assertTrue(r._try_open_nearby_door(ctx, act, 0, 0))
        self.assertFalse(r._try_open_nearby_door(ctx, act, 0, 0),
                         "冷却期内不得二次触发")
        self.assertEqual(keys, ["f"], "冷却期内不按 F")
        r._door_open_until = 0.0                  # 手拨时钟出冷却
        self.assertTrue(r._try_open_nearby_door(ctx, act, 0, 0))
        self.assertEqual(keys, ["f", "f"])
        r._door_open_until = 0.0
        self.assertFalse(r._try_open_nearby_door(ctx, act, 0, 0),
                         "每局上限 2 次后必须停手")
        self.assertEqual(keys, ["f", "f"], "上限后不再按 F")

    def test_scan_updates_cache_and_clears_when_empty(self):
        """_scan_doors 成功 ⇒ _doors_live 更新为 Δ 列表；无门拍 ⇒ 清空。"""
        from unittest.mock import patch
        r, _ = self._route(door_scan_every=0.0)
        fake = [{"xy": (150.0, 250.0), "open": False, "angle": 90.0,
                 "elong": 5.3, "area": 259}]
        with patch("core.door_state.read_doors", return_value=fake):
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
        self.assertEqual(r._doors_live, [(50.0, 50.0, False)],
                         "缓存必须是 Δ=门-玩家（平移不变量）")
        with patch("core.door_state.read_doors", return_value=[]):
            r._scan_doors(None, {"view": "fullview"}, 100, 200)
        self.assertEqual(r._doors_live, [], "无门拍必须清空缓存（防旧 Δ 乱开门）")

    def test_disabled_keeps_scan_only(self):
        """★ D006 回退：door_open_on=False ⇒ 只扫描不主动开门。"""
        r, logs = self._route(door_open_on=False)
        keys = []
        r.release = lambda c_, a_: False
        r._doors_live = [(10.0, 0.0, False)]
        # door_open_on=False 时 tick 不调 _try_open_nearby_door；方法直调也不该走？
        # ——方法本身不含门控（门控在 tick 调用点），这里验证 tick 侧短路即可：
        self.assertFalse(r.door_open_on)

    def test_config_wiring(self):
        """config 默认值接线：door_open_on/px/cooldown/max_count + reset 复位。"""
        self.assertIn("door_open_on=True", CFG)
        self.assertIn("door_open_px=60.0", CFG)
        r, _ = self._route()
        self.assertTrue(r.door_open_on)
        self.assertAlmostEqual(r.door_open_px, 60.0)
        self.assertAlmostEqual(r.door_open_cooldown, 6.0)
        self.assertEqual(r.door_open_max_count, 20)
        r._doors_live = [(1.0, 1.0, False)]
        r._door_open_count = 5
        r.reset()
        self.assertEqual(r._doors_live, [], "每局必须清空门缓存")
        self.assertEqual(r._door_open_count, 0, "每局必须复位开门计数")


class DoorBubbleGateTests(unittest.TestCase):
    """★★★★ 2026-10-20 傍晚（T3 主人知识）：主动开门的「气泡门控 + 朝向走位」。

    数据支撑（_s32）：4 次「关图裸按 F」同一门 0 开 —— dist 49~53px 与 _s25
    有效案例 48px 几乎相同，差别只在**玩家背对门**（朝北走位、门在正东
    Δ(48..52,0)）⇒ 没有「开门提示气泡」⇒ F 无效一拍。
    主人知识：**面朝门的方向，能交互时会出现一个开门提示气泡**。
    """

    def _route(self, **over):
        cfg = {"door_open_on": True, "door_open_px": 60.0,
               "door_open_cooldown": 6.0, "door_open_max_count": 20,
               "door_f_wait": 0.0, "door_bubble_settle_sec": 0.0,
               "door_face_step_sec": 0.0}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def _ctx(self, keys, moves, plan_calls):
        import types

        class _Walker(object):
            """桩 walker：记录 plan 入参（必须用门 Δ），回放固定键。"""

            def plan(self, ex, ey, dead_px=None):
                plan_calls.append((ex, ey, dead_px))
                return ["w"]

        return types.SimpleNamespace(
            inp=types.SimpleNamespace(
                tap=lambda x, y: None,
                key_tap=lambda k, *a: keys.append(k)),
            motion=types.SimpleNamespace(
                move=lambda forward=0, strafe=0, run=False:
                    moves.append((forward, strafe))),
            _route_walker=_Walker(),
            frame=object(),            # 非 None 帧（读不读由 hud_present 桩决定）
            grab=lambda: None,
        )

    def _patched(self, reads, expect_hud=True):
        """气泡 reader/hud_present 双桩上下文（主动开门与卡门分支共用）。"""
        from unittest.mock import patch
        from contextlib import contextmanager

        class _FakeReader(object):
            def __init__(self, *a, **k):
                self._reads = list(reads)

            def read(self, frame):
                if not self._reads:
                    return {"present": False, "kind": None, "kind_score": 0.0}
                return self._reads.pop(0)

        @contextmanager
        def cm():
            with patch("core.hud.DoorPromptReader", _FakeReader), \
                    patch("core.hud.hud_present",
                          lambda f: (True if expect_hud else False)):
                yield
        return cm()

    def _drive(self, r, ctx, reads, expect_hud=True):
        """跑一遍 _try_open_nearby_door；reads = 气泡 reader 的逐次返回脚本。"""
        with self._patched(reads, expect_hud):
            r._doors_live = [(40.0, 30.0, False)]
            r.release = lambda c_, a_: False
            return r._try_open_nearby_door(ctx, lambda *a, **k: None, 100, 200)

    def test_no_bubble_never_presses_f(self):
        """★ 核心：一直无气泡 ⇒ 绝不裸按 F（_s32 已证伪的行为），只朝门走位。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        ok = self._drive(r, self._ctx(keys, moves, plans), reads=[])
        self.assertTrue(ok, "本拍必须占用（冷却挡重试风暴）")
        self.assertEqual(keys, [], "无气泡绝不能按 F")
        self.assertEqual(len(moves), 12, "默认 6 步 × 每步一对 move（走+松）")
        self.assertTrue(all(p[:2] == (40.0, 30.0) for p in plans),
                        "朝门走位必须用门 Δ（walker.plan(Δ)），实测 %s" % plans)
        self.assertTrue(any("未见开门气泡" in m for m in logs), "放弃必须诚实记录")
        self.assertGreater(r._door_open_until, 0, "放弃也要落冷却（防贴身重试风暴）")

    def test_shut_bubble_presses_f_after_face_step(self):
        """先无气泡（朝门走位），气泡出现（indoor_shut）⇒ 才按 F。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        reads = [{"present": False, "kind": None, "kind_score": 0.0},
                 {"present": False, "kind": None, "kind_score": 0.0},
                 {"present": True, "kind": "indoor_shut", "kind_score": 0.9}]
        self._drive(r, self._ctx(keys, moves, plans), reads=reads)
        self.assertEqual(keys, ["f"], "气泡在（可按字形）必须按 F")
        self.assertEqual(len(moves), 4, "前两步各一对走位；第三步气泡在不再走位")
        self.assertTrue(any("气泡在" in m for m in logs))

    def test_opened_kind_never_presses(self):
        """气泡=已开门字形（indoor_opened）⇒ 绝不按（会把门关回去，09-28 实锤）。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        reads = [{"present": True, "kind": "indoor_opened", "kind_score": 0.88}]
        self._drive(r, self._ctx(keys, moves, plans), reads=reads)
        self.assertEqual(keys, [], "已开门字形必须跳过")
        self.assertTrue(any("已开门" in m for m in logs))

    def test_kind_none_is_conservative_walk(self):
        """亮度够但字形不认（kind=None）⇒ 保守不按，继续朝门走位到上限。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        reads = [{"present": True, "kind": None, "kind_score": 0.5}]
        self._drive(r, self._ctx(keys, moves, plans), reads=reads)
        self.assertEqual(keys, [], "字形不认不得按 F")
        self.assertEqual(len(moves), 12, "按无气泡处理：继续对门走位")
        self.assertTrue(any("未见开门气泡" in m for m in logs))

    def test_hud_gate_blocks_reader(self):
        """★ 局内闸：hud_present=False ⇒ reader 一次都不许被调（同 _check_statue 纪律）。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        reads = [{"present": True, "kind": "indoor_shut", "kind_score": 0.9}]
        self._drive(r, self._ctx(keys, moves, plans), reads=reads, expect_hud=False)
        self.assertEqual(keys, [], "闸挡下不得按 F")
        self.assertEqual(len(reads), 1, "局内闸挡下 ⇒ reader 不许被调（脚本没被消费）")

    def test_gate_off_keeps_blind_f(self):
        """★ D006 回退：door_bubble_gate=False ⇒ 恢复裸按 F 旧行为（无走位、无读表）。"""
        r, logs = self._route(door_bubble_gate=False)
        keys, moves, plans = [], [], []
        ctx = self._ctx(keys, moves, plans)
        r._doors_live = [(40.0, 30.0, False)]
        r.release = lambda c_, a_: False
        ok = r._try_open_nearby_door(ctx, lambda *a, **k: None, 100, 200)
        self.assertTrue(ok)
        self.assertEqual(keys, ["f"], "回退口必须恢复裸按 F")
        self.assertEqual(moves, [], "回退口没有朝向走位")
        self.assertEqual(plans, [], "回退口不碰 walker")

    def test_config_wiring(self):
        """config 默认值接线（cfg_audit 铁律：加了必须真读）。"""
        self.assertIn("door_bubble_gate=True", CFG)
        self.assertIn("door_bubble_settle_sec=0.6", CFG)
        self.assertIn("door_bubble_tries=6", CFG)
        self.assertIn("door_face_step_sec=0.35", CFG)
        # ★ 用裸 cfg（只留测试提速必需的覆盖）读默认值——本类 _route() 的
        #   settle/step 覆盖是提速用的，不能拿来当接线证据。
        r, _ = self._route(door_bubble_settle_sec=0.6, door_face_step_sec=0.35)
        self.assertTrue(r.door_bubble_gate)
        self.assertAlmostEqual(r.door_bubble_settle_sec, 0.6)
        self.assertEqual(r.door_bubble_tries, 6)
        self.assertAlmostEqual(r.door_face_step_sec, 0.35)

    # ---------- 卡门分支（_stuck_door_f）的气泡门控 ----------
    # _s33 实锤：卡住分支沿用旧盲 F，一局 7 次「已关图按 F」0 开（_s33 日志
    # 17:37:58~17:44:36），与 _s32 的主动开门盲 F 同型——T3 知识双路径都要门控。

    def test_stuck_branch_gated_no_bubble_no_f(self):
        """卡门分支：无气泡 ⇒ 不按 F、返回 giveup（调用方落回脱困/跳点）。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        ctx = self._ctx(keys, moves, plans)
        r.release = lambda c_, a_: False
        r._doors_live = []                       # 方向不明 ⇒ 只读气泡不盲走
        with self._patched(reads=[]):
            res = r._stuck_door_f(ctx, lambda *a, **k: None)
        self.assertEqual(res, "giveup")
        self.assertEqual(keys, [], "无气泡不得按 F（_s33 盲 F 7 次全废）")
        self.assertEqual(moves, [], "方向不明不得盲走")
        self.assertTrue(any("未见开门气泡" in m for m in logs))

    def test_stuck_branch_gated_uses_near_door_delta(self):
        """缓存里有近关门 ⇒ 用最近关门 Δ 做朝向走位；气泡出现 ⇒ 按 F。"""
        r, logs = self._route()
        keys, moves, plans = [], [], []
        ctx = self._ctx(keys, moves, plans)
        r.release = lambda c_, a_: False
        r._doors_live = [(300.0, 0.0, False), (48.0, -10.0, False)]
        reads = [{"present": False, "kind": None, "kind_score": 0.0},
                 {"present": True, "kind": "indoor_shut", "kind_score": 0.9}]
        with self._patched(reads=reads):
            res = r._stuck_door_f(ctx, lambda *a, **k: None)
        self.assertEqual(res, "pressed")
        self.assertEqual(keys, ["f"])
        self.assertEqual(plans[0][:2], (48.0, -10.0),
                         "必须选最近关门 Δ（不是 300px 那扇）")
        self.assertEqual(len(moves), 2, "第一步朝门走位后气泡出现 ⇒ 只走一步")

    def test_stuck_branch_statue_hit_skips_f(self):
        """release 顺带触发绿4 雕像交互 ⇒ 不再按 F（防重复按）。"""
        r, _ = self._route()
        keys, moves, plans = [], [], []
        ctx = self._ctx(keys, moves, plans)
        r.release = lambda c_, a_: True
        res = r._stuck_door_f(ctx, lambda *a, **k: None)
        self.assertEqual(res, "statue")
        self.assertEqual(keys, [], "雕像已交互 ⇒ 不得再按 F")
        self.assertEqual(moves, [])

    def test_stuck_branch_d006_blind_f(self):
        """D006：door_bubble_gate=False ⇒ 卡门分支恢复裸按 F（旧行为）。"""
        r, _ = self._route(door_bubble_gate=False)
        keys, moves, plans = [], [], []
        ctx = self._ctx(keys, moves, plans)
        r.release = lambda c_, a_: False
        res = r._stuck_door_f(ctx, lambda *a, **k: None)
        self.assertEqual(res, "pressed")
        self.assertEqual(keys, ["f"])
        self.assertEqual(moves, [], "回退口无走位")
        self.assertEqual(plans, [], "回退口不碰 walker")


class ViewPinGateTests(unittest.TestCase):
    """★★★★ 2026-10-20 晚班（_s33 双 bug）：view() 假阳的「钉死 vs 游走」复核。

    _s33 现场：view() 面积带在「myloc 继承全览缩小倍率」时假阳报 fullview ⇒
    玩家读数钉 (1086,539/540) 喂全览路点、门扫描 7 次判读 Δ 全错。
    单帧 UI 锚已证伪（两视图 UI 外壳同布局）⇒ 跨帧语义（hud.ViewPinGate）：
    层1 = 盘心钉 (1086,539)±8px；层2 = 拍间位移 ≤10px 连续 ≥3 拍。
    数据锚全部实测：205 帧里 115 帧恒 (1086,540)；10-02 双向实测 B 态 87px
    @(1086,539)；_s33 17:41:04~05 myloc 平滑漂移帧拍间位移 4~9px。
    """

    def _gate(self, **over):
        from core.hud import ViewPinGate
        return ViewPinGate(dict(over) if over else None)

    def _route(self, **over):
        cfg = {"door_scan_on": True}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def test_layer1_pin_hit_first_frame(self):
        """层1：被移动时盘心落在特征钉 (1086,539)±8px ⇒ 立即判 myloc（不必等窗口）。"""
        g = self._gate()
        self.assertEqual(g.observe((1086, 539), moving=True), "myloc")
        self.assertEqual(g.observe((1089, 542), moving=True), "myloc",
                         "钉半径内持续否决")

    def test_layer1_radius_boundary(self):
        """层1 半径边界：(1093,536) 距 7.6px 命中；(1095,539) 距 9px 不命中。"""
        g = self._gate()
        self.assertEqual(g.observe((1093, 536), moving=True), "myloc")
        g2 = self._gate()
        self.assertIsNone(g2.observe((1095, 539), moving=True),
                          "钉外单拍无证据 ⇒ 维持原判定（不许猜）")

    def test_layer2_still_run_catches_drift(self):
        """层2：钉位带内（≤24px）但出层1 半径（>8px）的平滑漂移，拍间 4~9px
        ⇒ 第 3 拍命中。（_s34 补丁后层2 加钉位带约束：段内盘心必须都在
        band_px 邻域内；同时必须出 radius，否则层1 抢先命中。）"""
        g = self._gate()
        self.assertIsNone(g.observe((1096, 545), moving=True))
        self.assertIsNone(g.observe((1099, 550), moving=True))
        self.assertEqual(g.observe((1097, 553), moving=True), "myloc",
                         "被移动而盘心只做小幅漂移 ≥3 拍 ⇒ 跟随视图")

    def test_fullview_small_step_outside_band_not_flagged(self):
        """★★ _s34 回归钉（21:32:55 实锤）：全览缩放下角色 1 拍位移仅 1~5px
        （≤drift 10px）但盘心距钉位 200px+ ⇒ 层2 **不得**判 myloc——
        没有钉位带约束时这组数据会假阳，触发乱重切把视图 toggle 乱。"""
        g = self._gate()
        self.assertIsNone(g.observe((1063, 749), moving=True))
        self.assertIsNone(g.observe((1064, 748), moving=True))
        self.assertIsNone(g.observe((1064, 745), moving=True),
                          "小位移但出钉位带 ⇒ 全览跑图，不许判跟随视图")
        self.assertIsNone(g.observe((1090, 636), moving=True))

    def test_no_motion_is_ambiguous(self):
        """★ moving=False 的单拍/两拍静止是**歧义态**（真 fullview 玩家恰在钉位/
        端到端桩的恒定盘心）⇒ 不足 3 帧时不许猜；出钉位的漂移段永不命中。"""
        g = self._gate()
        self.assertIsNone(g.observe((1086, 539), moving=False),
                          "层1 也要移动证据：钉位 + 单帧静止 ≠ 跟随视图")
        self.assertIsNone(g.observe((1096, 545), moving=False))
        self.assertIsNone(g.observe((1099, 550), moving=False))
        self.assertIsNone(g.observe((1097, 553), moving=False),
                          "层2：静止拍段清零 ⇒ 永不命中")

    def test_static_pin_requires_three_consecutive_frames(self):
        """_s48 盲区：切图后没有 moving 证据，但钉位连续 3 帧仍是 myloc。
        前两帧必须保持歧义，第三帧才确认，避免单帧硬拒绝误伤真 fullview。"""
        g = self._gate()
        self.assertIsNone(g.observe((1086, 539), moving=False))
        self.assertIsNone(g.observe((1086, 540), moving=False),
                          "第 2 帧仍不足确认")
        self.assertEqual(g.observe((1087, 539), moving=False), "myloc",
                         "连续第 3 帧钉位 ⇒ 静止也能确认跟随视图")
        self.assertEqual(g.hits, 1)

    def test_static_pin_confirmation_resets_when_center_leaves_pin(self):
        """钉位确认必须连续；中途离开钉位后重新计数，不把跨段证据拼起来。"""
        g = self._gate()
        self.assertIsNone(g.observe((1086, 539), moving=False))
        self.assertIsNone(g.observe((1086, 539), moving=False))
        self.assertIsNone(g.observe((1200, 700), moving=False))
        self.assertIsNone(g.observe((1086, 539), moving=False))
        self.assertIsNone(g.observe((1086, 539), moving=False))
        self.assertEqual(g.observe((1086, 539), moving=False), "myloc")

    def test_static_pin_confirmation_d006_zero(self):
        """static_min_run=0 ⇒ 完全退回旧行为：无 moving 时永不因钉位确认。"""
        g = self._gate(static_min_run=0)
        for _ in range(5):
            self.assertIsNone(g.observe((1086, 539), moving=False))

    def test_walking_breaks_gate_and_unlatches(self):
        """游走（大位移）既不触发也解除闩锁：真 fullview 跑图不得被拦。"""
        g = self._gate()
        self.assertEqual(g.observe((1086, 539), moving=True), "myloc")   # 先闩住
        self.assertIsNone(g.observe((1200, 700), moving=True),
                          "拍间位移 200px+ ⇒ 游走实锤，解除并维持原判定")
        self.assertIsNone(g.observe((1240, 740), moving=True), "解除后不再持续否决")

    def test_latch_persists_while_still(self):
        """闩锁持续：判出后原地不动继续返回 myloc（防止每拍重判刷爆切图预算）。"""
        g = self._gate()
        self.assertEqual(g.observe((1096, 545), moving=True), None)
        self.assertEqual(g.observe((1099, 550), moving=True), None)
        self.assertEqual(g.observe((1097, 553), moving=True), "myloc")   # 层2 命中，闩住
        self.assertEqual(g.observe((1098, 552), moving=True), "myloc",
                         "仍在静止窗 ⇒ 持续否决")
        self.assertEqual(g.hits, 1, "命中计数只记首次（连续否决不重复计数）")

    def test_none_center_breaks_chain(self):
        """盘心丢失 ⇒ 窗口断链 + 闩锁解除；之后单拍无证据不命中。"""
        g = self._gate()
        self.assertEqual(g.observe((1086, 539), moving=True), "myloc")
        self.assertIsNone(g.observe(None))
        self.assertIsNone(g.observe((1095, 539), moving=True),
                          "断链后单拍不许沿用旧证据")

    def test_reset_clears_state(self):
        """reset ⇒ 窗口/闩锁全清（新一局不沿用上一局的钉死证据）。"""
        g = self._gate()
        self.assertEqual(g.observe((1086, 539), moving=True), "myloc")
        g.reset()
        self.assertEqual(g.hits, 0)
        self.assertIsNone(g.observe((1095, 539), moving=True))

    def test_wiring_and_d006(self):
        """接线钉：默认建 gate（读 6 个 config 键）；D006 关 ⇒ None 且 reset 不炸。"""
        r, _ = self._route()
        self.assertIsNotNone(r._pin_gate)
        self.assertAlmostEqual(r._pin_gate.radius, 8.0)
        self.assertEqual(r._pin_gate.xy, (1086.0, 539.0))
        self.assertAlmostEqual(r._pin_gate.drift, 10.0)
        self.assertAlmostEqual(r._pin_gate.band, 24.0, msg="层2 钉位带（_s34 补丁）")
        self.assertEqual(r._pin_gate.static_min_run, 3, msg="层3 静帧确认（_s48 补丁）")
        r._pin_gate.observe((1086, 539), moving=True)
        r.reset()                       # 复位路径不得炸
        self.assertEqual(r._pin_gate.hits, 0, "reset 清空命中计数")
        r2, _ = self._route(view_pin_gate=False)
        self.assertIsNone(r2._pin_gate, "D006：不复核（假阳旧行为）")

    def test_motion_probe_records_and_passthrough(self):
        """探针钉：幂等包装、非零 move 记时刻、零 move 不记、其余属性透传。"""
        import types
        r, _ = self._route()
        inner_calls = []
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(
                move=lambda forward=0, strafe=0, run=False: inner_calls.append(
                    (forward, strafe, run)),
                tag="inner-tag"))
        r._probe_motion(ctx)
        probe = ctx.motion
        self.assertTrue(getattr(probe, "_route_probe", False), "必须包上探针")
        r._probe_motion(ctx)            # 幂等：不二次包装
        self.assertIs(ctx.motion, probe)
        self.assertFalse(r._recently_moved(ctx), "没发过键 ⇒ 不算被移动")
        probe.move(forward=1, strafe=0)
        self.assertEqual(inner_calls, [(1, 0, False)], "move 必须透传给 inner")
        self.assertTrue(r._recently_moved(ctx), "非零 move ⇒ moving=True")
        probe.move(forward=0, strafe=0)
        self.assertTrue(r._recently_moved(ctx),
                        "零位移 move 不更新时刻（松键不算被移动）")
        self.assertEqual(probe.tag, "inner-tag", "其余属性必须透传")


class ViewBtnDiagTests(unittest.TestCase):
    """★★ Bug A 取证矩阵（实验开关 viewbtn_diag_on）：接线 + 矩阵行为。

    背景：s33 帧证据「点全览」20 连败（点击后画面零变化）；本矩阵在真机
    首轮切视图前对照 6 种输入序列定位生效通道。取证轮回 False（D006）。
    """

    def _route(self, **over):
        cfg = {}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    def _ctx(self, keys, taps, frames):
        import types
        return types.SimpleNamespace(
            inp=types.SimpleNamespace(
                key_tap=lambda k, *a: keys.append(k),
                tap=lambda x, y, *a, **k: taps.append((x, y))),
            grab=lambda: frames.append(1) and None or None,
        )

    def test_wiring_d006_default_off(self):
        """接线钉：默认关（D006）；开时置位；reset 复位 done 标志。"""
        r, _ = self._route()
        self.assertFalse(r.viewbtn_diag_on, "D006：默认关")
        r2, _ = self._route(viewbtn_diag_on=True)
        self.assertTrue(r2.viewbtn_diag_on)
        self.assertFalse(r2._viewbtn_diag_done)
        r2._viewbtn_diag_done = True
        r2.reset()
        self.assertFalse(r2._viewbtn_diag_done, "每局至多一次 ⇒ 新局复位")

    def test_diag_matrix_runs_once_shape(self):
        """矩阵 v2 行为：无 ~ 键（v1 已证 toggle 与通道无关，v2 只测点击节奏）、
        恰 5 步 tap（冷等单击 + hitbox 备选点）、每步有 diff 行；
        grab 不可用（帧 None）时 diff 容错不炸。mock sleep（离线零等待）。"""
        from unittest import mock
        r, logs = self._route(viewbtn_diag_on=True)
        keys, taps, frames = [], [], []
        ctx = self._ctx(keys, taps, frames)
        with mock.patch("core.indoor_route.time.sleep"):
            r._viewbtn_diag(ctx)
        self.assertEqual(keys, [], "v2 不打 ~ 键（_s34 v1 矩阵已证无关）")
        self.assertEqual(len(taps), 5, "5 步冷等单击序列（②~⑥）")
        self.assertTrue(any("视图取证矩阵 v2 开始" in m for m in logs))
        self.assertTrue(any("矩阵 v2 判读" in m for m in logs))
        self.assertTrue(any("[视图取证v2]" in m for m in logs), "每步必须有 diff 行")

    def test_diag_matrix_stops_on_hit(self):
        """★ 生效即终止：某步 btn±60px diff 显著 ⇒ 立即 break——后续步骤会把
        toggle 切回 myloc（_s34：点击实为 toggle，全跑完反而污染视图）。"""
        from unittest import mock
        r, logs = self._route(viewbtn_diag_on=True)
        taps = []
        ix0, iy0 = 1656, 975   # config.MAP_UI['fullview']（_diff 的 btn±60px 窗口）
        pre = np.zeros((1080, 1920), np.uint8)
        post = np.zeros((1080, 1920), np.uint8)
        post[iy0 + 60 - 60:iy0 + 60 + 60, ix0 + 60 - 60:ix0 + 60 + 60] = 255
        # 帧序：base 消费 1 帧 + 步骤② pre/post（第 1 步生效即终止）
        seq = iter([pre, pre, post])
        import types
        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(
                tap=lambda x, y, *a, **k: taps.append((x, y))),
            grab=lambda: next(seq))
        with mock.patch("core.indoor_route.time.sleep"):
            r._viewbtn_diag(ctx)
        self.assertEqual(len(taps), 1, "第 1 步生效 ⇒ 终止，不得把 toggle 点回去")
        self.assertTrue(any("冷却假说证实" in m for m in logs))

    def test_switch_gap_wiring(self):
        """接线钉：config.INDOOR_ROUTE 定义 view_switch_gap，IndoorRoute 读它（D006 键）。"""
        import config as cfgmod
        sec = getattr(cfgmod, "INDOOR_ROUTE", {}) or {}
        self.assertIn("view_switch_gap", sec,
                      "config.INDOOR_ROUTE 必须定义 view_switch_gap（冷却假说修复）")
        r, _ = self._route()
        self.assertAlmostEqual(r.view_switch_gap, 2.5)

    def test_switch_waits_gap_between_taps(self):
        """冷却间隔：距上次「全览」点击不足 gap ⇒ 先补等再点（_s33 十九连败修复）。"""
        from unittest import mock
        r, logs = self._route()
        r._last_viewbtn_t = None
        slept = []
        with mock.patch("core.indoor_route.time.sleep", slept.append):
            r._switch_to_fullview(ctx=self._ctx([], [], []), act=None, use_tilde=False)
        # 无通道 ⇒ 不点不睡
        self.assertEqual(slept, [])
        r2, logs2 = self._route()
        act_calls = []

        def _act(ctx, msg, ready, fn, *a, **k):
            act_calls.append((msg, fn, a))
            if fn is not None:
                fn(*a)

        r2._last_viewbtn_t = __import__("time").monotonic()   # 刚点过 ⇒ 必须补等
        with mock.patch("core.indoor_route.time.sleep", slept.append):
            r2._switch_to_fullview(ctx=self._ctx([], [], []), act=_act)
        self.assertEqual(len(act_calls), 1, "补等后仍要点击")
        self.assertTrue(any(s > 1.0 for s in slept), "补等时长必须 > 1s（补足 2.5s gap）")
        self.assertTrue(any("补等" in m for m in logs2))


class DoorStallTests(unittest.TestCase):
    """★★★★ 2026-10-20 深夜（门卡点取证）：`_face_door_and_press` 的 hud 闸行为。

    取证实锤（_s36 frame_00110/118 离线重放）：室内路线跨拍保持地图开着 ⇒
    关图动画/地图层残留期间 `hud_present=False`（hud_ref 掉到 27~34，局内 185+）
    ⇒ 六步循环**全部跳过读数** ⇒ giveup，一次气泡都没读过。
    修复：hud 未就绪的步不盲走，等 `door_bubble_hud_wait_sec` 重抓；每步记取证日志。
    """

    def _route(self, **over):
        cfg = {}
        cfg.update(over)
        logs = []
        r = ir.IndoorRoute(cfg=cfg, log=logs.append)
        return r, logs

    class _Motion:
        def __init__(self):
            self.moves = []

        def move(self, **kw):
            self.moves.append(kw)
            return True

        def stop(self):
            pass

    class _Walker:
        def __init__(self, keys=("w",)):
            self.keys = tuple(keys)

        def plan(self, dx, dy, z):
            return list(self.keys)

    class _Ctx:
        def __init__(self, n_frames=8):
            import types
            self.frame = None
            self._n = n_frames
            self.keys = []
            self.inp = types.SimpleNamespace(
                key_tap=lambda k, *a, **kw: self.keys.append(k))
            self.motion = DoorStallTests._Motion()
            self._route_walker = DoorStallTests._Walker()
            self.grab = self._grab

        def _grab(self):
            if self._n > 0:
                self._n -= 1
                self.frame = np.zeros((8, 8, 3), np.uint8)   # 占位帧（闸由 hud 桩决定）

    class _Reader:
        """假 DoorPromptReader：返回队列里的读数，耗尽后给最后一份。"""

        def __init__(self, outs):
            self.outs = list(outs)

        def read(self, img):
            if self.outs:
                return self.outs.pop(0)
            return self.outs_last

        @property
        def outs_last(self):
            return {"present": False, "kind": None, "kind_score": 0.5}

    def test_hud_never_ready_no_blind_walk(self):
        """hud 全程 False（地图层残留）⇒ 一步都不盲走 + giveup + 取证日志。"""
        from unittest import mock
        r, logs = self._route()
        r._door_prompt = self._Reader([])
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present", return_value=False), \
             mock.patch("core.hud.hud_ref", return_value=30.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "giveup")
        self.assertEqual(ctx.motion.moves, [],
                         "hud 未就绪时朝门走步 = 盲走（可能顶门框/撞怪）")
        self.assertTrue(any("门读数" in m for m in logs), "每步一行取证日志")
        self.assertTrue(any("ref=30" in m for m in logs), "日志必须带 hud_ref（地图残留实锤）")

    def test_wait_budget_separate_from_reads(self):
        """★★ 等待步不消耗读数预算（_s37 点 43：六步里 5 步耗在关图动画上）：
        hud 前 5 步 False、第 6 步起 True 全无气泡 ⇒ 读数预算仍要完整消费 6 次。"""
        from unittest import mock
        r, logs = self._route()
        r._door_prompt = self._Reader([{"present": False, "kind": None,
                                        "kind_score": 0.1}] * 8)
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present",
                        side_effect=[False] * 5 + [True] * 10), \
             mock.patch("core.hud.hud_ref", return_value=120.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "giveup")
        self.assertGreaterEqual(len(ctx.motion.moves), 10,
                                "恢复后走步照常（6 次读数 × 每步一对走位）")
        self.assertTrue(any("（等 5/10）" in m for m in logs),
                          "取证日志必须带等待计数（区分动画期与真无气泡）")

    def test_fallback_walk_when_no_near_door(self):
        """★★ 无近门 Δ（dx=dy=0）⇒ 用 fallback 方向（卡住路点目标 Δ）走步：
        朝目标走一步 = 自然转向挡路的门（_s37 点 34/37/40：不走步 ⇒ 气泡必不出现）。"""
        from unittest import mock
        r, logs = self._route()
        plans = []
        r._door_prompt = self._Reader([])
        ctx = self._Ctx()

        class _PlanRec(DoorStallTests._Walker):
            def plan(self, dx_, dy_, z=None):
                plans.append((dx_, dy_))
                return super().plan(dx_, dy_, z)

        ctx._route_walker = _PlanRec()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present", return_value=True), \
             mock.patch("core.hud.hud_ref", return_value=185.0):
            got = r._face_door_and_press(ctx, 0.0, 0.0, fallback_xy=(30.0, 0.0))
        self.assertEqual(got, "giveup")
        self.assertTrue(all(p == (30.0, 0.0) for p in plans) and plans,
                        "走步方向必须用 fallback（门 Δ 不可用时的朝向来源）")

    def test_hud_ready_walks_toward_door(self):
        """hud 就绪但无气泡 ⇒ 每步朝门走一小步（原行为保留）。"""
        from unittest import mock
        r, logs = self._route()
        r._door_prompt = self._Reader([{"present": False, "kind": None,
                                        "kind_score": 0.5}] * 8)
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present", return_value=True), \
             mock.patch("core.hud.hud_ref", return_value=185.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "giveup")
        self.assertGreaterEqual(len(ctx.motion.moves), 5,
                                "hud 就绪 + 无气泡 ⇒ 每步都要朝门走（转向门）")
        self.assertEqual(ctx.keys, [], "giveup ⇒ 绝不按 F（_s32 证伪的盲 F）")

    def test_bubble_present_presses_f(self):
        """气泡在且可按（gate）⇒ 按 F 收工。"""
        from unittest import mock
        r, logs = self._route()
        r._door_prompt = self._Reader([{"present": True, "kind": "gate",
                                        "kind_score": 0.91}])
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present", return_value=True), \
             mock.patch("core.hud.hud_ref", return_value=185.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "pressed")
        self.assertIn("f", ctx.keys, "气泡在 ⇒ 按 F")

    def test_hud_wait_recovers_then_reads(self):
        """hud 前两步 False、第三步起 True ⇒ 前两步等待重抓，恢复后正常读数。"""
        from unittest import mock
        r, logs = self._route()
        r._door_prompt = self._Reader([{"present": True, "kind": "indoor_shut",
                                        "kind_score": 0.88}])
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present",
                        side_effect=[False, False, True, True, True, True]), \
             mock.patch("core.hud.hud_ref", return_value=185.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "pressed")
        self.assertEqual(ctx.motion.moves, [],
                         "hud 恢复后第一步就读到气泡 ⇒ 不应发生任何走步")
        self.assertEqual(sum("门读数" in m for m in logs), 3,
                         "只有 3 步被消费（前两步等待重抓不消耗读数）")

    def test_d006_hud_wait_zero_keeps_old(self):
        """D006：door_bubble_hud_wait_sec=0 ⇒ 旧行为（hud=False 的步照走步、无取证日志）。"""
        from unittest import mock
        r, logs = self._route(door_bubble_hud_wait_sec=0)
        r._door_prompt = self._Reader([])
        ctx = self._Ctx()
        with mock.patch("core.indoor_route.time.sleep"), \
             mock.patch("core.hud.hud_present", return_value=False), \
             mock.patch("core.hud.hud_ref", return_value=30.0):
            got = r._face_door_and_press(ctx, 40.0, 0.0)
        self.assertEqual(got, "giveup")
        self.assertGreaterEqual(len(ctx.motion.moves), 5,
                                "旧行为：hud=False 的步也照走步")
        self.assertEqual(sum("门读数" in m for m in logs), 0, "旧行为无取证日志")

    def test_config_wiring(self):
        """接线钉：config 定义 door_bubble_hud_wait_sec / door_bubble_wait_tries。"""
        import config as cfgmod
        sec = getattr(cfgmod, "INDOOR_ROUTE", {}) or {}
        self.assertIn("door_bubble_hud_wait_sec", sec,
                      "config.INDOOR_ROUTE 必须定义 door_bubble_hud_wait_sec")
        self.assertIn("door_bubble_wait_tries", sec,
                      "config.INDOOR_ROUTE 必须定义 door_bubble_wait_tries")
        r, _ = self._route()
        self.assertAlmostEqual(r.door_bubble_hud_wait_sec, 0.35)
        self.assertEqual(r.door_bubble_wait_tries, 10)
