"""`core/node_nav.py` 自校准纯函数的**离线回归**（2026-09-30 加）。

为什么要有这个文件（不是多余的重复）：
  这批纯函数原先只有 `logs/_mapref/verify_plan_keys.py` 在验证，而 **`logs/` 被
  `.gitignore` 排除**、也没有任何入口去跑它 ⇒ 它对主回归**不可见**。
  STATE.md 里那三条实锤教训（零靶冷却没断言 / 9 个套件没接线 / 测试把"永远停留"
  写成预期）说的都是同一件事：**没接线 = 等于没写**。所以这里把同一批断言
  搬进 `tools/`（`selftest.py::[47]` 会跑到），并加上接线检查本身。

两个**真实数据集**（不是构造的漂亮数字，是解释得通的事故现场）：
  · POC（9/30 凌晨）：w=(+77,+13) 东偏南 9.6°，实测 d=(−13,+78) ⇒ 正交模型成立；
  · run 3（16:24）  ：w 角 −34°（相机朝东北），而脚本按"W=正东"发键 ⇒ 撞墙。
第二个数据集是**这次修法的理由**，它必须留在回归里 —— 否则有人把自校准删掉时，
所有断言还会是绿的。

运行：工作区 Python tools/test_node_nav.py
"""
import math
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core import node_nav as nn

# ── 两个真实数据集 ───────────────────────────────────────────────────
# POC：README 原记 w=(+39,+13)，那是**撞墙吃掉一半 x 的残值**；
#      由 S=(−77,−13) 反推得全值 (+77,+13)。d 是实测。
POC_W = (77.0, 13.0)
POC_D = (-13.0, 78.0)
# run 3：`logs/_mapref/run3_vectors.py` 最小二乘反解（前 11 拍干净样本）。
RUN3_W = (23.3, -15.7)
# ⚠️ 线性拟合给出的"假 d"：只用来验证"**不该信它**"（斜走有速度惩罚，
#    线性叠加模型会把惩罚全压到 d 上，解出夹角 149.9°，物理上不可能）。
RUN3_D_FIT = (-8.9, 18.3)
RUN3_D = nn.right_of(RUN3_W)        # 正交模型推导值


class OrthogonalModelTests(unittest.TestCase):
    """`right_of` / `left_of`：正交模型（方向推导**必须**走它，不是线性回归）。"""

    def test_poc_prediction_matches_measurement(self):
        pred = nn.right_of(POC_W)
        self.assertAlmostEqual(pred[0], POC_D[0], delta=1.0)
        self.assertAlmostEqual(pred[1], POC_D[1], delta=1.0)

    def test_right_of_preserves_length(self):
        pred = nn.right_of(POC_W)
        self.assertAlmostEqual(math.hypot(*pred), math.hypot(*POC_W), places=9)

    def test_left_of_is_inverse_of_right_of(self):
        back = nn.left_of(nn.right_of(POC_W))
        self.assertAlmostEqual(back[0], POC_W[0], places=9)
        self.assertAlmostEqual(back[1], POC_W[1], places=9)

    def test_right_of_is_exactly_ninety_degrees(self):
        self.assertAlmostEqual(nn._angle_between(RUN3_W, RUN3_D), 90.0, places=6)


class CombosTests(unittest.TestCase):
    """`combos_for`：恒定速度模型（斜走**不会更快**，所以比方向不比长度）。"""

    def test_exactly_eight_unit_combos(self):
        for vw, vd in ((POC_W, POC_D), (RUN3_W, RUN3_D)):
            cs = nn.combos_for(vw, vd)
            self.assertEqual(len(cs), 8)
            self.assertEqual(len({k for k, _ in cs}), 8)
            for _, v in cs:
                self.assertAlmostEqual(math.hypot(*v), 1.0, places=9)

    def test_diagonal_not_longer_than_straight(self):
        """若改用"向量直接相加"，双键组合会被算得更长而**被错误地优先**。"""
        for vw, vd in ((POC_W, POC_D), (RUN3_W, RUN3_D)):
            cs = nn.combos_for(vw, vd)
            self.assertLessEqual(max(math.hypot(*v) for _, v in cs), 1.0 + 1e-9)

    def test_forward_right_is_angle_bisector(self):
        for vw, vd in ((POC_W, POC_D), (RUN3_W, RUN3_D)):
            cs = dict(nn.combos_for(vw, vd))
            got = math.degrees(math.atan2(cs[("w", "d")][1], cs[("w", "d")][0]))
            want = math.degrees(math.atan2((vw[1] + vd[1]) / 2.0,
                                           (vw[0] + vd[0]) / 2.0))
            diff = abs(((got - want + 180) % 360) - 180)
            self.assertLess(diff, 2.0, "%+.1f vs %+.1f" % (got, want))

    def test_run3_bisector_matches_real_measurement(self):
        """★ 正交模型预测 `w+d` 方向必须贴近**实测** +9.8°（run 3 原始记录）。"""
        cs = dict(nn.combos_for(RUN3_W, RUN3_D))
        got = math.degrees(math.atan2(cs[("w", "d")][1], cs[("w", "d")][0]))
        self.assertLess(abs(got - 9.8), 3.0, "预测 %+.1f°" % got)

    def test_fitted_d_would_be_wrong(self):
        """反证：若误用线性拟合的 d，`w+d` 方向会偏离实测 31° ⇒ 这条修法必要。"""
        cs = dict(nn.combos_for(RUN3_W, RUN3_D_FIT))
        got = math.degrees(math.atan2(cs[("w", "d")][1], cs[("w", "d")][0]))
        self.assertGreater(abs(got - 9.8), 15.0, "拟合值给出 %+.1f°" % got)


class PlanKeysTests(unittest.TestCase):
    """`plan_keys`：本次事故的**核心回归**（目标正东时必须带 D 纠偏）。"""

    def test_run3_east_target_must_include_d(self):
        """run 3 的 W 朝东北 ⇒ 想走正东**必须**带 D；只按 W 正是撞墙那个键。"""
        for ex, ey in ((100.0, 0.0), (200.0, 0.0), (400.0, 20.0), (200.0, -30.0)):
            keys = nn.plan_keys(ex, ey, RUN3_W, RUN3_D, dead_px=9.0)
            self.assertIn("d", keys, "(%+.0f,%+.0f) → %s" % (ex, ey, keys))
            self.assertNotEqual(keys, ["w"])

    def test_old_logic_would_have_chosen_the_wall_key(self):
        """证明这条修法**真的必要**：固定映射下目标正东就只按 w。"""
        self.assertEqual(nn.plan_keys(400.0, 0.0, None, None, dead_px=9.0), ["w"])

    def test_poc_east_target_uses_w_only(self):
        """POC 的 w 确实朝东（偏南 9.6°）⇒ 那种局面按 w 是对的，别改坏。"""
        self.assertEqual(nn.plan_keys(100.0, 0.0, POC_W, POC_D, dead_px=9.0), ["w"])

    def test_fallback_is_untouched_by_dead_zone(self):
        """⚠️ `vec=None` ⇒ 与 `keys_for` **逐字节等价**（D006 的硬承诺）。"""
        for ex, ey in ((100, 0), (-100, 0), (0, -100), (0, 100), (10, 10),
                       (100, 100), (9, 9), (5, -200)):
            self.assertEqual(nn.plan_keys(ex, ey, None, None, dead_px=25),
                             nn.keys_for(ex, ey, 25), "(%d,%d)" % (ex, ey))

    def test_autocalibrated_path_ignores_dead_zone_on_purpose(self):
        """逐轴死区**恰恰会关掉纠偏**（run 3 就是这样漂的）⇒ 自校准路径不设死区。"""
        keys = nn.plan_keys(0.0, 30.0, RUN3_W, RUN3_D, dead_px=100.0)
        self.assertTrue(keys, "误差非零就该有键，不能因为死区大就静止")


class ResolveVectorsTests(unittest.TestCase):
    """`resolve_vectors`：正交模型兜住单边失败（真机上 d 更容易被墙吃掉）。"""

    def test_both_orthogonal_uses_measurements(self):
        vw, vd, note, ok = nn.resolve_vectors(RUN3_W, RUN3_D)
        self.assertTrue(ok)
        self.assertEqual(vw, RUN3_W)
        self.assertEqual(vd, RUN3_D)

    def test_bad_angle_trusts_w(self):
        vw, vd, note, ok = nn.resolve_vectors(RUN3_W, RUN3_D_FIT)
        self.assertTrue(ok)
        self.assertEqual(vw, RUN3_W)
        self.assertAlmostEqual(vd[0], RUN3_D[0], places=9)
        self.assertAlmostEqual(vd[1], RUN3_D[1], places=9)

    def test_only_w_measured(self):
        vw, vd, note, ok = nn.resolve_vectors(RUN3_W, (1.0, 1.0))
        self.assertTrue(ok)
        self.assertEqual(vw, RUN3_W)
        self.assertAlmostEqual(vd[0], RUN3_D[0], places=9)

    def test_only_d_measured(self):
        vw, vd, note, ok = nn.resolve_vectors((1.0, 1.0), POC_D)
        self.assertTrue(ok)
        self.assertEqual(vd, POC_D)
        self.assertAlmostEqual(vw[0], nn.left_of(POC_D)[0], places=9)

    def test_both_too_short_falls_back(self):
        vw, vd, note, ok = nn.resolve_vectors((1.0, 1.0), (2.0, 2.0))
        self.assertFalse(ok)
        self.assertIsNone(vw)
        self.assertIsNone(vd)

    def test_nan_and_inf_never_become_vectors(self):
        """⚠️ `nan < 6.0` 是 **False** ⇒ 只写 `hypot < min_px` 会让 NaN 混进选键。"""
        self.assertIsNone(nn.resolve_vectors((float("nan"), 0.0), (1.0, 1.0))[0])
        for bad in ((float("nan"), float("nan")), (float("inf"), 0.0),
                    (-float("inf"), 1.0)):
            self.assertIsNone(nn.resolve_vectors(bad, (1.0, 1.0))[0], bad)

    def test_none_input_does_not_crash(self):
        vw, vd, note, ok = nn.resolve_vectors(None, None)
        self.assertIsNone(vw)
        self.assertIsNone(vd)
        self.assertFalse(ok)

    def test_legacy_fit_vectors_still_works(self):
        vw, vd, note = nn.fit_vectors(RUN3_W, (1.0, 1.0))
        self.assertEqual(vw, RUN3_W)
        self.assertIsNotNone(vd)

    def test_vector_report_is_readable(self):
        self.assertIn("W=", nn.vector_report(RUN3_W, RUN3_D))
        self.assertIn("未标定", nn.vector_report(None, None))


class EscapeTests(unittest.TestCase):
    """★ 卡死绕障的纯函数（2026-09-30 18:37 真机后新增）。

    这一批覆盖的缺陷形态：**第一轮真机在 base(1051,593) 连续 4 拍零位移就整局放弃**。
    同一次真机的受控实验证明"方向本来就对、卡死是障碍"（斜走合成差 0.4°/2.6°）
    ⇒ 该做的是**有界地绕**，而不是立刻认输。
    """

    # 真机受控实验重建的正交基（`logs/_mapref/f2_calib.json`）
    W = (39.0, 6.0)      # 前：东偏南 8.7°
    D = (-5.0, 39.0)     # 右：南偏西 97.3°（与 W 夹角 91.4°）

    def test_escape_picks_left_when_target_is_north_of_forward(self):
        """目标在东北（W 本身东偏南）⇒ 必须压向 A 侧，正是真机那一轮选的键。"""
        keys, why = nn.plan_escape(self.W, self.D, (0.873, -0.488))
        self.assertEqual(keys, ["a"], why)

    def test_escape_picks_right_when_target_is_south(self):
        keys, why = nn.plan_escape(self.W, self.D, (0.0, 1.0))
        self.assertEqual(keys, ["d"], why)

    def test_escape_collinear_target_has_no_side(self):
        """目标与前方几乎共线 ⇒ 没有侧向可分，返回 None（不硬编一个方向）。"""
        keys, why = nn.plan_escape(self.W, self.D, (39.0, 6.0))
        self.assertIsNone(keys, why)
        self.assertIn("共线", why)

    def test_escape_zero_toward_is_safe(self):
        self.assertIsNone(nn.plan_escape(self.W, self.D, (0.0, 0.0))[0])

    def test_candidates_start_with_current_direction(self):
        """★ 顺序有意固定：**先原方向**（有时只是慢了一拍），不要一卡住就换向。"""
        cands = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488))
        self.assertEqual(cands[0], ["w", "a"])
        self.assertIn(["a"], cands)

    def test_candidates_fall_back_without_calibration(self):
        """没标定也要给候选（固定映射下按目标分两侧），不能返回空。"""
        cands = nn.escape_candidates(None, None, ["w"], (100.0, 0.0))
        self.assertTrue(cands, "无标定时必须仍有候选可试")
        self.assertEqual(cands[0], ["w"])
        self.assertIn(["a"], cands)
        self.assertIn(["d"], cands)

    def test_candidates_fall_back_when_forward_collinear(self):
        """标定了但目标与前方共线 ⇒ `plan_escape` 无解 ⇒ 仍要退回两向侧移。"""
        cands = nn.escape_candidates(self.W, self.D, ["w"], (39.0, 6.0))
        self.assertEqual(cands[0], ["w"])
        self.assertIn(["a"], cands)
        self.assertIn(["d"], cands)

    def test_candidates_are_deduplicated(self):
        cands = nn.escape_candidates(self.W, self.D, ["a"], (0.873, -0.488))
        self.assertEqual(len(cands), len({tuple(c) for c in cands}), cands)

    # ---------- ★ 2026-10-03：`pull`（贴墙角先朝开口中心拉，用户拍板方案 C+A）----------
    def test_pull_none_is_byte_identical_to_legacy(self):
        """★ D006 回退：`pull=None` ⇒ 候选序列与不传 pull **逐字节一致**。"""
        legacy = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488))
        explicit = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488),
                                        pull=None)
        self.assertEqual(legacy, explicit,
                         "pull=None 必须回旧行为，不许悄悄改变候选顺序")

    def test_pull_puts_pull_direction_first(self):
        """★ 方案 A：给 `pull` ⇒ 朝它的候选排**最前**（墙角要先退到开口轴线再穿）。"""
        cands = nn.escape_candidates(self.W, self.D, ["w"], (0.873, -0.488),
                                     pull=(0.0, 1.0))
        expect, _ = nn.plan_escape(self.W, self.D, (0.0, 1.0))
        self.assertTrue(expect, "pull=(0,1) 在该基下应有解")
        self.assertEqual(cands[0], expect,
                         "朝 pull 的候选必须排最前，实测 %s" % (cands,))

    def test_pull_only_reorders_never_adds_or_drops(self):
        """★ 只调顺序、**不增删候选** —— 这正是"现有钉子不会红"的依据。"""
        plain = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488))
        pulled = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488),
                                      pull=(0.0, 1.0))
        self.assertEqual(sorted(map(tuple, plain)), sorted(map(tuple, pulled)),
                         "pull 只许重排，不许增删候选：%s vs %s" % (plain, pulled))

    def test_pull_same_as_current_does_not_duplicate(self):
        """★ pull 方向恰好等于原方向时**不许**产生重复候选。"""
        cands = nn.escape_candidates(self.W, self.D, ["d"], (0.873, -0.488),
                                     pull=(0.0, 1.0))     # 该基下 (0,1) → ["d"]
        self.assertEqual(len(cands), len({tuple(c) for c in cands}),
                         "候选出现重复：%s" % (cands,))

    def test_pull_without_calibration_is_safe(self):
        """★ 没标定时 `pull` 不许炸、也不许返回空（老回退路径仍在）。"""
        cands = nn.escape_candidates(None, None, ["w"], (100.0, 0.0), pull=(0.0, 1.0))
        self.assertTrue(cands, "无标定 + pull 仍要有候选")
        self.assertEqual(len(cands), len({tuple(c) for c in cands}), cands)

    # ---------- ★★ 2026-10-01：`backing`（「沿来路后退」候选）----------
    def test_backing_off_by_default(self):
        """默认**不加**后退候选 ⇒ 与改动前**逐字节相同**（D006 灰度）。

        抓：把 `backing` 写成默认 True（那样每次卡死都多一条候选，
        单次正常绕障的轨迹会变 —— 那是未经真机验证的行为漂移）。
        """
        cands = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488))
        back = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488),
                                    backing=False)
        self.assertEqual(cands, back)

    def test_backing_adds_reverse_of_current_keys(self):
        """`backing=True` ⇒ 候选里出现"当前前进键取反"的那一条。

        ★ 钉的是**用户指定的修法**（2026-10-01 原话）：
          「**但凡后退多一点再对准朝向就绕障成功了**」。
        抓：候选里没加倒退（只给侧切 ⇒ 永远贴着墙蹭，真机 20 轮白绕）。
        """
        cands = nn.escape_candidates(self.W, self.D, ["w"], (0.873, -0.488),
                                     backing=True)
        back = [c for c in cands if set(c) == {"s"}]        # w 的反向 = s
        self.assertTrue(back, "必须含 w 的反向候选 s：%s" % (cands,))
        self.assertNotIn(["w"], cands[len(cands) - 1:])     # 来路本身不算"后退"

    def test_backing_handles_combos_and_is_last(self):
        """斜走组合的后退 = 逐键取反；且**排在最后**（先试绕、再退）。

        为什么排最后：退开是**成本最高**的动作（要走两遍），
        应当先把便宜的侧切试完。抓：把后退插到最前 ⇒ 每次卡死都先白退一步。
        ⚠️ 断言用 **set** 比较键集合，不依赖 `sorted` 后的书写顺序
           （按键顺序对脉冲语义无影响，写死顺序会变成假脆弱断言）。
        """
        cands = nn.escape_candidates(self.W, self.D, ["w", "a"], (0.873, -0.488),
                                     backing=True)
        self.assertIn({"s", "d"}, [set(c) for c in cands])   # w+a 的反向 = s+d
        self.assertEqual(set(cands[-1]), {"s", "d"},
                         "后退候选必须排在**最后**：%s" % (cands,))

    def test_backing_safe_when_no_current_keys(self):
        """空 `cur_keys` + `backing=True` ⇒ **不许崩、不许瞎塞候选**。

        抓：`backing` 分支没做空值保护（真机上"卡死那拍没选出键"是可能的，
        崩掉就是整节点异常收场）。
        """
        cands = nn.escape_candidates(self.W, self.D, [], (0.873, -0.488),
                                     backing=True)
        self.assertTrue(cands)                    # 仍有侧切可用
        self.assertNotIn([], cands)               # 不许出现空键候选


class WiringTests(unittest.TestCase):
    """★ 接线检查：**生产路径真的会走到自校准**吗（防止它被静默摘掉）。"""
    def test_walker_plan_uses_plan_keys_when_calibrated(self):
        from core.node_nav import MapWalker
        walker = MapWalker()
        walker.set_vectors(RUN3_W, RUN3_D)
        keys = walker.plan(400.0, 0.0, 9.0)
        self.assertEqual(keys, nn.plan_keys(400.0, 0.0, RUN3_W, RUN3_D,
                                            dead_px=9.0))

    def test_entry_node_calls_walker_plan(self):
        """`EntryNode._walk_tick` 必须经 `walker.plan`（不是直接 `keys_for`）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn("self.walker.plan(", src)
        self.assertNotIn("keys_for(ex, ey, dead", src)

    def test_walker_walk_to_calls_plan(self):
        src = (ROOT / "core" / "node_nav.py").read_text(encoding="utf-8")
        self.assertIn("keys = self.plan(ex, ey, self.dead_px)", src)

    def test_entry_node_has_calibration_phase(self):
        """标定相位必须真的挂在相位机上（只写函数不接线 = 等于没写）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn('self.phase = "calib"', src)
        self.assertIn("_calib_tick(ctx, act)", src)

    def test_calibration_phase_is_reachable_from_open_map(self):
        """`open_map` 之后必须**有条件地**转入 `calib` —— 否则标定永远跑不到。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn('self.phase = "calib" if self._calib_enabled() else "walk"', src)

    def test_calibration_registers_into_walker(self):
        """量出来的向量必须经 `set_vectors` 存进 walker（否则选键读不到）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn("self.walker.set_vectors(vec_w, vec_d)", src)

    def test_calibration_failure_never_aborts(self):
        """标定失败**只回退**，绝不 abort —— 否则"量不到方向"会变成"节点失败"。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _calib_finish")[1].split("def ")[0]
        self.assertNotIn("self.abort(", body)

    def test_calibration_probe_uses_act(self):
        """探针必须经 `walker.pulse`（它内部走 `self.act` 的 READY/配额）—— 不许直接按键。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _pulse")[1].split("def ")[0]
        self.assertIn("self.walker.pulse(", body)
        self.assertNotIn("key_down", body)

    def test_escape_phase_is_wired(self):
        """绕障相位必须真的挂上（只写函数不接线 = 等于没写）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn('self.phase = "escape"', src)
        self.assertIn("self._escape_tick(ctx, act)", src)
        self.assertIn("_enter_escape", src)

    def test_escape_has_grey_switch(self):
        """卡死时的绕障必须有灰度开关：关掉 ⇒ 恢复原来的 abort（D006）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        self.assertIn('self.cfg.get("escape_enabled", True)', src)
        self.assertIn("escape_enabled", (ROOT / "config.py").read_text(encoding="utf-8"))

    def test_escape_is_bounded(self):
        """★ 绕障**必须有界**（当年 Explore 盲扫 = 原地打转 5 分钟 / 0 产出）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _escape_tick")[1].split("def ")[0]
        self.assertIn("escape_max_try", body)
        self.assertIn("self.abort(", body)          # 试满要放弃
        cfg = (ROOT / "config.py").read_text(encoding="utf-8")
        self.assertIn("escape_max_try=", cfg)

    def test_escape_verifies_movement_by_reread(self):
        """★ 绕障必须**复读位置**验证真的动了，不能按完就当绕过去了（D008）。"""
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _escape_tick")[1].split("def ")[0]
        self.assertIn("escape_moved_px", body)
        self.assertIn("_escape_watch", body)


if __name__ == "__main__":
    unittest.main(verbosity=2)
