"""Step 4（P3）`core/node_nav.GlobalNavigator` 的多朝向 2D 碰撞仿真回归。

为什么需要这一套（不是重复劳动）：
  · `test_node_nav.py` 只钉纯函数与接线，**不证明**「8 个初始朝向 × 5 个目标」都能
    在真实 `f1_walkable.png` 上到达；
  · 真机每局相机朝向都不同（MEMORY §3.3 已证伪 ❌「W=+x 世界轴固定」），
    离线必须先把 40 种组合扫一遍，否则 Step 5 上真机就是拿命试。

仿真器纪律（全部按真实 `f1_walkable.png` 逐像素判定）：
  · 移动按 **0.5 px 步长**前进，撞墙即截断在最后一个可走像素；
  · 撞墙后允许沿 x/y 轴**切向微滑**（真机贴墙走就是这个形态）；
  · 物理上**不可能穿墙**（每个接受的位置都先验过 `walkable[y, x]`）；
  · 可选定位抖动（`±2 px`）与途中相机旋转注入（theta 是唯一真值，导航器不知道）。

运行：`py -3.12 tools/test_global_nav_sim.py`
"""
import ast
import math
import os
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import config                                                  # noqa: E402
from core import node_nav as nn                                # noqa: E402
from core.map_graph import MapGraph                             # noqa: E402

GRAPH = None
START = None
SWEEP_THETAS = (0, 45, 90, 135, 180, 225, 270, 315)
SWEEP_TARGETS = ("wood_1", "wood_2", "mixed_1", "mixed_2", "exit")
STEP_PX = 28.0            # ≥ reverse_min_moved_px(25)，否则静默 180° 判据永远不触发


def setUpModule():
    global GRAPH, START
    GRAPH = MapGraph.load()
    START = GRAPH.get_node("route_start")["xy"]


class WalkSim:
    """真实掩码 2D 碰撞仿真器（相机朝向 `theta` 是唯一真值）。"""

    def __init__(self, theta_deg=0.0, step_px=STEP_PX, jitter_px=0.0, seed=0,
                 start=None):
        self.graph = GRAPH
        self.step_px = float(step_px)
        self.theta = math.radians(float(theta_deg))
        self.jitter_px = float(jitter_px)
        self.rng = random.Random(seed)
        self.pos = tuple(float(v) for v in (start or START))
        self.wall_hits = 0
        self.wall_penetrations = 0
        self.max_jump = 0.0
        self.trajectory = [self.pos]

    # ---- 真值基 ----
    def vec_w(self):
        return (math.cos(self.theta) * self.step_px,
                math.sin(self.theta) * self.step_px)

    def vec_d(self):
        return nn.right_of(self.vec_w())

    def set_theta_deg(self, deg):
        self.theta = math.radians(float(deg)) % (2 * math.pi)

    def rotate_deg(self, deg):
        self.theta = (self.theta + math.radians(float(deg))) % (2 * math.pi)

    def predicted(self, keys):
        f, s = nn._signs(keys)
        if f == 0 and s == 0:
            return None
        w, d = self.vec_w(), self.vec_d()
        ux, uy = nn._unit(w)
        rx, ry = nn._unit(d)
        vx, vy = f * ux + s * rx, f * uy + s * ry
        n = math.hypot(vx, vy)
        if n <= 0:
            return None
        return vx / n, vy / n

    # ---- 碰撞 ----
    def _walkable(self, x, y):
        xi, yi = int(math.floor(x)), int(math.floor(y))
        if not (0 <= xi < self.graph.width and 0 <= yi < self.graph.height):
            return False
        return bool(self.graph.walkable[yi, xi])

    def _try_segment(self, dx, dy):
        """从当前位置沿 (dx,dy) 逐 0.5px 前进；返回 (是否撞墙, 实际位移)。"""
        x0, y0 = self.pos
        dist = math.hypot(dx, dy)
        if dist <= 0:
            return False, (0.0, 0.0)
        steps = max(1, int(math.ceil(dist / 0.5)))
        last = self.pos
        hit = False
        for k in range(1, steps + 1):
            f = float(k) / steps
            q = (x0 + dx * f, y0 + dy * f)
            if self._walkable(q[0], q[1]):
                last = q
            else:
                hit = True
                break
        self.pos = (x0 + (last[0] - x0), y0 + (last[1] - y0))
        moved = (self.pos[0] - x0, self.pos[1] - y0)
        self.max_jump = max(self.max_jump, math.hypot(*moved))
        return hit, moved

    def apply(self, keys):
        """按导航器给的键移动；返回真实位移（世界坐标）。"""
        pred = self.predicted(keys)
        if pred is None:
            return (0.0, 0.0)
        dx, dy = pred[0] * self.step_px, pred[1] * self.step_px
        hit, moved = self._try_segment(dx, dy)
        if hit:
            self.wall_hits += 1
            # 沿墙切向微滑：先补 x 分量、再补 y 分量（各自仍逐像素验墙）。
            rem_x = dx - moved[0]
            rem_y = dy - moved[1]
            _h2, mx = self._try_segment(rem_x, 0.0)
            _h3, my = self._try_segment(0.0, rem_y)
            moved = (moved[0] + mx[0], moved[1] + my[1])
        if not self._walkable(self.pos[0], self.pos[1]):
            self.wall_penetrations += 1
        self.trajectory.append(self.pos)
        return moved

    def observe(self):
        j = self.jitter_px
        x = self.pos[0] + (self.rng.uniform(-j, j) if j > 0 else 0.0)
        y = self.pos[1] + (self.rng.uniform(-j, j) if j > 0 else 0.0)
        return {"ok": True, "x": float(x), "y": float(y), "mode": "global",
                "reason": None}


def drive(nav, sim, max_ticks=600, on_tick=None):
    """推进仿真：导航器只吐键，仿真器负责物理移动。返回 (最后动作, 历史)。"""
    hist = []
    for tick in range(max_ticks):
        if on_tick is not None:
            on_tick(tick, nav, sim)
        action = nav.step(sim.observe())
        hist.append(action)
        if action["status"] in ("arrived", "failed"):
            return action, hist
        sim.apply(action.get("keys") or [])
    return hist[-1], hist


class PureFunctionTests(unittest.TestCase):
    """单拍反解与反向判据（不跑仿真，先钉公式）。"""

    def test_infer_roundtrip_eight_orientations(self):
        for theta_deg in SWEEP_THETAS:
            theta = math.radians(theta_deg)
            w = (math.cos(theta), math.sin(theta))
            d = nn.right_of(w)
            for keys in (("w",), ("d",), ("w", "d"), ("s", "a"), ("w", "a")):
                f, s = nn._signs(keys)
                vx, vy = f * w[0] + s * d[0], f * w[1] + s * d[1]
                n = math.hypot(vx, vy)
                delta = (vx / n * 30.0, vy / n * 30.0)
                vw, vd = nn.infer_vectors_from_step(keys, delta, min_px=10.0)
                self.assertIsNotNone(vw, (theta_deg, keys))
                self.assertIsNotNone(vd, (theta_deg, keys))
                got = math.atan2(vw[1], vw[0])
                diff = abs(((got - theta + math.pi) % (2 * math.pi)) - math.pi)
                self.assertLess(math.degrees(diff), 0.01,
                                "theta=%s keys=%s" % (theta_deg, keys))
                self.assertAlmostEqual(
                    nn._angle_between(vw, vd), 90.0, places=6)

    def test_infer_rejects_short_or_mixed_keys(self):
        self.assertEqual(nn.infer_vectors_from_step((), (10.0, 0.0)), (None, None))
        self.assertEqual(nn.infer_vectors_from_step(("w", "s"), (10.0, 0.0)),
                         (None, None))
        self.assertEqual(nn.infer_vectors_from_step(("w",), (5.0, 0.0), 10.0),
                         (None, None))
        self.assertEqual(nn.infer_vectors_from_step(("w",), (float("nan"), 0.0)),
                         (None, None))

    def test_pure_direction_is_unit_and_reverse_angle(self):
        w, d = (1.0, 0.0), (0.0, 1.0)
        pred = nn.predicted_unit_vector(("w", "d"), w, d)
        self.assertAlmostEqual(math.hypot(*pred), 1.0, places=9)
        self.assertAlmostEqual(nn.movement_angle_error_deg(("w",), (-1.0, 0.0), w, d),
                               180.0, places=6)
        self.assertFalse(nn.is_reverse_movement(("w",), (-10.0, 0.0), w, d,
                                                min_moved_px=25.0)[0],
                         "位移不足 25 px 不许判反向（防单帧抖动）")


class SweepTests(unittest.TestCase):
    """★ 任务单场景 1：8 朝向 × 5 目标 = 40 次完整仿真。"""

    def test_40_combinations_all_arrive_without_wall_penetration(self):
        results = []
        failures = []
        for theta in SWEEP_THETAS:
            for target in SWEEP_TARGETS:
                sim = WalkSim(theta_deg=theta)
                nav = nn.GlobalNavigator(GRAPH, log=None)
                plan = nav.set_goal(sim.pos, target)
                self.assertTrue(plan.get("ok"), "%s/%s 规划失败：%s"
                                % (theta, target, plan.get("reason")))
                action, hist = drive(nav, sim, max_ticks=400)
                # 仿真器每个接受点都验过掩码 ⇒ 这里再独立复核一遍轨迹。
                results.append((theta, target, action, nav, plan, sim, len(hist)))
                if action.get("status") != "arrived":
                    failures.append((theta, target, action.get("status"),
                                     action.get("reason"), nav.self_heal_count))
        self.assertEqual(failures, [], "40/40 未达标：%r" % (failures,))
        self.assertEqual(len(results), 40)
        for theta, target, action, nav, plan, sim, ticks in results:
            self.assertEqual(action["status"], "arrived", (theta, target))
            self.assertEqual(plan.get("wall_clips"), 0, (theta, target))
            self.assertLessEqual(nav.calib_steps, 2,
                                 "初始标定超过 2 步：%s/%s → %d"
                                 % (theta, target, nav.calib_steps))
            self.assertLessEqual(nav.self_heal_count, 3,
                                 "自愈超 3：%s/%s → %d" % (theta, target,
                                                          nav.self_heal_count))
            self.assertEqual(nav.angle_reverse_count, 0,
                             "无旋转注入却出现反向：%s/%s" % (theta, target))
            self.assertEqual(sim.wall_penetrations, 0,
                             "出现穿墙：%s/%s" % (theta, target))
            self.assertTrue(all(sim._walkable(px, py) for px, py in sim.trajectory),
                            "轨迹中存在不可走像素：%s/%s" % (theta, target))
            self.assertLessEqual(sim.wall_hits, 6,
                                 "切向蹭墙次数异常偏高：%s/%s → %d"
                                 % (theta, target, sim.wall_hits))

    def test_jitter_plus_minus_2px_still_arrives(self):
        """可选定位抖动 ±2 px（4 个朝向 × exit）——验证标定与闭环抗噪。"""
        for theta in (0, 90, 180, 270):
            sim = WalkSim(theta_deg=theta, jitter_px=2.0, seed=theta + 7)
            nav = nn.GlobalNavigator(GRAPH)
            self.assertTrue(nav.set_goal(sim.pos, "exit").get("ok"))
            action, _hist = drive(nav, sim, max_ticks=400)
            self.assertEqual(action["status"], "arrived",
                             "抖动下未到达 theta=%s：%s" % (theta, action))
            self.assertLessEqual(nav.calib_steps, 2)
            self.assertLessEqual(nav.self_heal_count, 3)


class RotationTests(unittest.TestCase):
    """★ 任务单场景 2/3：关图重开 +135°，与静默 180° 纯夹角判据自愈。"""

    def test_map_reopen_plus_135_recalibrates_within_two_steps(self):
        sim = WalkSim(theta_deg=0.0)
        nav = nn.GlobalNavigator(GRAPH)
        self.assertTrue(nav.set_goal(sim.pos, "wood_2").get("ok"))
        state = {"reopened": False, "calib_at_reopen": None}

        def on_tick(tick, nav_, sim_):
            if tick == 12 and not state["reopened"]:
                sim_.rotate_deg(135.0)
                nav_.on_map_reopened("sim_reopen")
                state["reopened"] = True
                state["calib_at_reopen"] = nav_.calib_steps

        action, _hist = drive(nav, sim, max_ticks=500, on_tick=on_tick)
        self.assertTrue(state["reopened"])
        self.assertEqual(action["status"], "arrived", action)
        self.assertGreaterEqual(nav.reopen_count, 1)
        self.assertLessEqual(nav.calib_steps, 2,
                             "重开后标定 %d 步" % nav.calib_steps)
        self.assertLessEqual(nav.self_heal_count, 3)
        self.assertGreaterEqual(nav.reopen_count, 1)
        self.assertEqual(sim.wall_penetrations, 0)
        self.assertTrue(sim._walkable(sim.pos[0], sim.pos[1]))
        self.assertTrue(all(sim._walkable(px, py) for px, py in sim.trajectory))

    def test_silent_180_is_caught_by_angle_criterion(self):
        sim = WalkSim(theta_deg=30.0)
        nav = nn.GlobalNavigator(GRAPH)
        self.assertTrue(nav.set_goal(sim.pos, "mixed_1").get("ok"))
        state = {"flipped": False}

        def on_tick(tick, nav_, sim_):
            if tick == 12 and not state["flipped"]:
                sim_.rotate_deg(180.0)          # 不通知 on_map_reopened
                state["flipped"] = True

        action, hist = drive(nav, sim, max_ticks=500, on_tick=on_tick)
        self.assertTrue(state["flipped"])
        self.assertEqual(action["status"], "arrived", action)
        self.assertGreater(nav.angle_reverse_count, 0,
                           "静默 180° 没被夹角判据抓到：%s" % (nav.last_observe,))
        self.assertLessEqual(nav.self_heal_count, 2,
                             "静默 180° 自愈 %d 次（上限 2）"
                             % nav.self_heal_count)
        self.assertIn("angle_reverse", nav.last_heal_reason or "angle_reverse")
        self.assertEqual(sim.wall_penetrations, 0)
        self.assertTrue(sim._walkable(sim.pos[0], sim.pos[1]))
        self.assertTrue(all(sim._walkable(px, py) for px, py in sim.trajectory))


class _LyingWalker(nn.MapWalker):
    """对抗传感器：每拍都宣称「走反了」（trigger_heal=True），验证自愈硬上限。"""

    def observe_step(self, keys, prev_xy, curr_xy, target_xy=None, **kwargs):
        self._reverse_streak += 1
        return {"moved_px": 30.0, "angle_err_deg": 180.0, "angle_reverse": True,
                "dist_regress": False, "reverse_streak": self._reverse_streak,
                "trigger_heal": True, "dist_now": None, "dist_best": None}


class DriftAndObstacleTests(unittest.TestCase):
    """★ 2026-11-29 真机缺陷 C：系统性角度漂移自愈 + 临时家具阻塞圆保留。"""

    @staticmethod
    def _rotated_basis(deg, step_px=28.0):
        """把真实 basis（theta=0）人为旋转 `deg`，模拟贴墙 1 步滑移的错标定。"""
        th = math.radians(float(deg))
        w = (step_px * math.cos(th), step_px * math.sin(th))
        return w, nn.right_of(w)

    def test_systematic_angle_drift_triggers_recalibration_and_d006_rollback(self):
        """70°（55°~119° 之间）系统旋转误差走 3 步有效位移 → 必须就地重反解并到达。"""
        sim = WalkSim(theta_deg=0.0, step_px=28.0, start=START)
        walker = nn.MapWalker()
        self.assertTrue(walker.set_vectors(*self._rotated_basis(70.0)))
        nav = nn.GlobalNavigator(GRAPH, walker=walker,
                                 cfg={"angle_drift_deg": 55.0,
                                      "angle_drift_steps": 3})
        self.assertTrue(nav.set_goal(sim.pos, "wood_1",
                                     reset_vectors=False).get("ok"))
        action, _hist = drive(nav, sim, max_ticks=400)
        self.assertEqual(action["status"], "arrived", action)
        self.assertGreaterEqual(nav.self_heal_count, 1)
        self.assertEqual(nav.last_heal_reason, "angle_drift",
                         "70° 系统漂移必须由 angle_drift 分支重反解，实测：%s"
                         % (nav.last_heal_reason,))
        self.assertEqual(sim.wall_penetrations, 0)

        # D006 回退：angle_drift_deg=0.0 → 该分支绝不触发（仍可能被其它判据自愈）。
        sim2 = WalkSim(theta_deg=0.0, step_px=28.0, start=START)
        walker2 = nn.MapWalker()
        self.assertTrue(walker2.set_vectors(*self._rotated_basis(70.0)))
        nav2 = nn.GlobalNavigator(GRAPH, walker=walker2,
                                  cfg={"angle_drift_deg": 0.0,
                                       "angle_drift_steps": 3})
        self.assertTrue(nav2.set_goal(sim2.pos, "wood_1",
                                      reset_vectors=False).get("ok"))
        drive(nav2, sim2, max_ticks=120)
        self.assertNotEqual(nav2.last_heal_reason, "angle_drift")
        self.assertEqual(nav2._angle_drift_streak, 0,
                         "开关关闭时漂移连击计数必须恒 0")

    def test_preserve_dynamic_blocked_across_same_goal_replan(self):
        """同目标卡死重规划：preserve=True 保留临时圆并喂给 A*；默认 False 清空。"""
        graph = _PlanSpyGraph()
        nav = nn.GlobalNavigator(graph, walker=nn.MapWalker())
        circle = (400.0, 300.0, 14.0)
        self.assertTrue(nav.add_dynamic_obstacle((400.0, 300.0), 14.0))
        self.assertEqual(nav.dynamic_blocked[-1], circle)
        self.assertFalse(nav.add_dynamic_obstacle((1.0, 2.0), 0.0),
                         "半径 0 必须拒绝注入（D006 关闸语义）")
        self.assertFalse(nav.add_dynamic_obstacle((float("nan"), 2.0), 14.0),
                         "NaN 坐标必须拒绝注入")

        self.assertTrue(nav.set_goal((280.0, 300.0), "wood_1",
                                     preserve_dynamic_blocked=True).get("ok"))
        self.assertEqual(nav.dynamic_blocked, [circle],
                         "preserve=True 必须保留已注入的临时家具圆")
        self.assertIn(circle, graph.blocked_seen[-1],
                      "重规划必须把临时圆交给 A* 绕开")

        # 默认（旧调用）清空 dynamic_blocked，完全兼容旧行为（D006）。
        self.assertTrue(nav.set_goal((280.0, 300.0), "wood_1").get("ok"))
        self.assertEqual(nav.dynamic_blocked, [])
        self.assertNotIn(circle, graph.blocked_seen[-1])

        # 最多保留最新 6 条：防狭窄走廊被 3 次重规划封死。
        for i in range(8):
            nav.add_dynamic_obstacle((float(i), 0.0), 14.0)
        self.assertEqual(len(nav.dynamic_blocked), 6)
        self.assertEqual(nav.dynamic_blocked[-1][0], 7.0)


class _PlanSpyGraph:
    """最小图谱桩：记录 blocked_zones，plan 返回固定路点（不碰真实掩码）。"""

    def __init__(self, goal=(400.0, 300.0), waypoints=None):
        self.goal = tuple(float(v) for v in goal)
        self.waypoints = [tuple(float(v) for v in p) for p in
                          (waypoints or ((300.0, 300.0), self.goal))]
        self.blocked_seen = []

    def _plan(self, _start, blocked_zones=None):
        self.blocked_seen.append([tuple(z) for z in (blocked_zones or [])])
        return {"ok": True, "waypoints": list(self.waypoints),
                "goal": self.goal, "reason": None, "wall_clips": 0}

    def plan_to_node(self, start, _node, blocked_zones=None):
        return self._plan(start, blocked_zones)

    def plan(self, start, _goal, blocked_zones=None):
        return self._plan(start, blocked_zones)

    def line_of_sight(self, _a, _b, min_clearance_px=0.0):
        return True


class SafetyTests(unittest.TestCase):
    """★ 任务单场景 4/5/6：对抗传感器 / 连续定位失败 / D006 与无阻塞核验。"""

    def test_persistent_bad_sensor_hits_heal_cap_and_fails_honestly(self):
        graph = GRAPH
        walker = _LyingWalker()
        nav = nn.GlobalNavigator(graph, walker=walker)
        self.assertTrue(nav.set_goal(START, "mixed_1").get("ok"))
        pos = [(START[0], START[1]), (START[0] + 30.0, START[1])]
        action = None
        for tick in range(200):
            # 两拍一个来回，保证 `_handle_heal` 有 ≥10px 实测位移可重反解
            obs = {"ok": True, "x": pos[tick % 2][0], "y": pos[tick % 2][1],
                   "mode": "global"}
            action = nav.step(obs)
            if action["status"] == "failed":
                break
        self.assertIsNotNone(action)
        self.assertEqual(action["status"], "failed", action)
        self.assertIn("max_self_heals", action.get("reason") or "",
                      "必须诚实报自愈上限，实际：%s" % action.get("reason"))
        self.assertLessEqual(nav.self_heal_count, nav.max_self_heals + 1)
        self.assertLessEqual(nav.steps, nav.max_steps + 1,
                            "死循环：跑了 %d 拍" % nav.steps)

    def test_locate_failure_two_holds_then_fallback(self):
        nav = nn.GlobalNavigator(GRAPH)
        self.assertTrue(nav.set_goal(START, "wood_1").get("ok"))
        statuses = []
        for _ in range(3):
            act = nav.step({"ok": False, "x": None, "y": None,
                            "reason": "low_score", "mode": "unavailable"})
            statuses.append((act["status"], list(act["keys"])))
        self.assertEqual(statuses[0], ("hold_stop", []))
        self.assertEqual(statuses[1], ("hold_stop", []))
        self.assertEqual(statuses[2], ("fallback_same_frame", []),
                         "第 3 拍必须转 same_frame_relative 回退：%r" % (statuses,))

    def test_same_frame_mode_falls_back_immediately(self):
        nav = nn.GlobalNavigator(GRAPH)
        self.assertTrue(nav.set_goal(START, "wood_1").get("ok"))
        act = nav.step({"ok": False, "reason": "player_missing",
                        "mode": "same_frame_relative"})
        self.assertEqual(act["status"], "fallback_same_frame")
        self.assertEqual(act["keys"], [])

    def test_d006_switches_and_non_blocking_source(self):
        self.assertIs(config.GLOBAL_ROUTE.get("enabled"), False)
        self.assertIs(config.PC_MOTION.get("turn_ready"), True)
        # AST 核验：GlobalNavigator 类体内禁止出现 time.sleep / key_down / SendInput
        source = (ROOT / "core" / "node_nav.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        body = None
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "GlobalNavigator":
                body = node
                break
        self.assertIsNotNone(body, "node_nav.py 里找不到 GlobalNavigator")
        banned_calls = {"sleep", "key_down", "key_up", "SendInput", "tap"}
        banned_attrs = {"SendInput"}
        for node in ast.walk(body):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Attribute) and fn.attr in banned_calls:
                    self.fail("GlobalNavigator 内出现阻塞/输入调用：%s" % fn.attr)
                if isinstance(fn, ast.Name) and fn.id in banned_attrs:
                    self.fail("GlobalNavigator 内出现输入调用：%s" % fn.id)

    def test_walk_regress_still_works_when_angle_switch_off(self):
        """D006：关掉夹角判据后，`walk_regress_dist` 仍须独立触发。"""
        walker = nn.MapWalker()
        walker.set_vectors((1.0, 0.0), (0.0, 1.0))
        # 先建立历史最近距离 10 px（目标 (0,0)，起点 (10,0) 附近）
        first = walker.observe_step(("w",), (10.0, 0.0), (10.0, 0.0),
                                    target_xy=(0.0, 0.0),
                                    reverse_angle_enabled=False)
        self.assertFalse(first["trigger_heal"])
        # 退到 (120,0)：距目标 120，比历史最近 10 退远 110 ≥ 90 ⇒ 必须触发
        second = walker.observe_step(("s",), (10.0, 0.0), (120.0, 0.0),
                                     target_xy=(0.0, 0.0),
                                     reverse_angle_enabled=False)
        self.assertFalse(second["angle_reverse"], "开关关闭时不许报夹角反向")
        self.assertTrue(second["dist_regress"])
        self.assertTrue(second["trigger_heal"])
        # 同一组数据把开关打开：s 的预测方向是 −x，实测 +x ⇒ 180° 反向
        third = walker.observe_step(("s",), (10.0, 0.0), (120.0, 0.0),
                                    target_xy=(0.0, 0.0),
                                    reverse_angle_enabled=True)
        self.assertTrue(third["angle_reverse"])

    def test_ping_pong_oscillation_triggers_escape_and_reaches_goal(self):
        """复现 (509,240.5)<->(509,250.5) 墙角拉锯：第 4 拍识破 ABAB 震荡后脱困并到达 mixed_1。"""
        walker = nn.MapWalker()
        walker.set_vectors((0.0, -14.0), (14.0, 0.0))
        nav = nn.GlobalNavigator(GRAPH, walker=walker)
        self.assertTrue(nav.set_goal((509.0, 240.5), "mixed_1", reset_vectors=False).get("ok"))

        bounce = [(509.0, 240.5), (509.1, 250.5), (509.0, 240.5), (509.1, 250.5)]
        acts = [
            nav.step({"ok": True, "x": x, "y": y, "mode": "global"})
            for x, y in bounce
        ]
        self.assertEqual(acts[-1]["status"], "moving")
        self.assertEqual(acts[-1]["reason"], "escape_oscillation")

        # 脱困后按真实 2D 碰撞仿真继续走到 mixed_1，不得再撞进 max_steps
        sim = WalkSim(theta_deg=-90.0, step_px=14.0, seed=21, start=bounce[-1])
        act = acts[-1]
        for _ in range(40):
            if act["status"] in ("arrived", "failed", "fallback_same_frame"):
                break
            sim.apply(act["keys"])
            act = nav.step(sim.observe())
        self.assertEqual(act["status"], "arrived", f"震荡脱困后应到达 mixed_1: {act}")
        self.assertEqual(sim.wall_penetrations, 0)

    def test_unmapped_3d_furniture_uses_perpendicular_escape_and_replan(self):
        """复现大厅 (441,275) 未建图 3D 家具阻挡：禁止原样重发卡死键，2D 正交侧移/重规划 <35 步到达。"""
        walker = nn.MapWalker()
        walker.set_vectors((0.0, -14.0), (14.0, 0.0))
        nav = nn.GlobalNavigator(GRAPH, walker=walker)
        start = (415.7, 277.8)
        self.assertTrue(nav.set_goal(start, "mixed_1", reset_vectors=False).get("ok"))

        sim = WalkSim(theta_deg=-90.0, step_px=14.0, seed=22, start=start)
        act = nav.step(sim.observe())
        seen_escape = False
        steps_taken = 0
        for _ in range(35):
            if act["status"] in ("arrived", "failed", "fallback_same_frame"):
                break
            steps_taken += 1
            if act.get("reason") in ("escape", "escape_oscillation"):
                seen_escape = True
            prev_pos = sim.pos
            # 先尝试在碰撞箱内推进；若撞到 (440..455, 266..285) 未建图家具则返回原位
            sim.apply(act["keys"])
            if 440.0 <= sim.pos[0] <= 455.0 and 266.0 <= sim.pos[1] <= 285.0:
                sim.pos = prev_pos
            act = nav.step(sim.observe())
        self.assertTrue(seen_escape, "碰到未建图家具后应触发 2D 逃逸/重规划")
        self.assertEqual(act["status"], "arrived", f"应绕过未建图家具到达 mixed_1: {act}")
        self.assertLess(steps_taken, 35)
        self.assertEqual(sim.wall_penetrations, 0)

    def test_narrow_corridor_dynamic_obstacle_guard_and_d006(self):
        """窄走廊注入临时障碍圆若堵死唯一通道，应缩半/弹出回退保通（D006 可关）。"""
        walker = nn.MapWalker()
        walker.set_vectors((0.0, -14.0), (14.0, 0.0))
        nav = nn.GlobalNavigator(GRAPH, walker=walker,
                                 cfg={"stuck_obstacle_guard_enabled": True})
        start = (353.3, 513.2)
        plan0 = nav.set_goal(start, "wood_1", reset_vectors=False)
        self.assertTrue(plan0.get("ok"))
        choke = plan0["waypoints"][0]  # (354.0, 518.0) 真实窄走廊喉口

        # 注入 r=14.0 堵死走廊 → guard 开启时自动缩半/弹出并保证规划 ok=True
        self.assertTrue(nav.add_dynamic_obstacle(choke, radius_px=14.0))
        replan_ok = nav.set_goal(start, "wood_1", reset_vectors=False,
                                 preserve_dynamic_blocked=True)
        self.assertTrue(replan_ok.get("ok"), f"窄道护栏应防堵死：{replan_ok}")

        # D006 回退：stuck_obstacle_guard_enabled=False 保持原状（堵死即 plan 失败）
        nav_off = nn.GlobalNavigator(GRAPH, walker=walker,
                                     cfg={"stuck_obstacle_guard_enabled": False})
        self.assertTrue(nav_off.add_dynamic_obstacle(choke, radius_px=14.0))
        replan_fail = nav_off.set_goal(start, "wood_1", reset_vectors=False,
                                       preserve_dynamic_blocked=True)
        self.assertFalse(replan_fail.get("ok"))


class RailBandSimTests(unittest.TestCase):
    """改动A（2026-11-30 agent-6）：绿7 栏杆静态带在碰撞仿真中不可穿越。

    玩家真机卡死区（带北侧 x≈150–188, y≈357/358）→ exit：轨迹与规划路点都不得
    落入被封矩形，物理 0 穿墙，且仍能到达（带未把绿7侧与 exit 断路）。
    """

    def _rects(self):
        return tuple(config.GLOBAL_ROUTE.get("rail_block_rects", ()) or ())

    def _inside(self, px, py):
        return any(x1 <= px <= x2 and y1 <= py <= y2
                   for (x1, y1, x2, y2) in self._rects())

    def test_trajectory_never_enters_rail_rect_and_still_arrives_exit(self):
        self.assertTrue(self._rects(), "rail_block_rects 初值不应为空")
        for theta in (0, 90, 180, 270):
            sim = WalkSim(theta_deg=theta, start=(160.0, 350.0))
            nav = nn.GlobalNavigator(GRAPH, log=None)
            plan = nav.set_goal(sim.pos, "exit")
            self.assertTrue(plan.get("ok"), (theta, plan.get("reason")))
            self.assertEqual(plan.get("wall_clips"), 0, theta)
            for (px, py) in plan["waypoints"]:
                self.assertFalse(self._inside(px, py),
                                 "规划路点入栏杆矩形: (%.1f,%.1f) theta=%s"
                                 % (px, py, theta))
            action, _hist = drive(nav, sim, max_ticks=600)
            self.assertEqual(action.get("status"), "arrived",
                             (theta, action.get("reason")))
            self.assertEqual(sim.wall_penetrations, 0, theta)
            for (px, py) in sim.trajectory:
                self.assertFalse(self._inside(px, py),
                                 "轨迹穿入栏杆矩形: (%.1f,%.1f) theta=%s"
                                 % (px, py, theta))
                self.assertTrue(sim._walkable(px, py), theta)


class WpLosPassAdvanceTests(unittest.TestCase):
    """b35 P0-2：略偏越过中间路点且直视下一点时平滑推进，绝不穿墙也不跳过终局目标。"""

    def _stub_graph(self, los_ok=True):
        class _G:
            clearance = None

            def line_of_sight(self, _a, _b, min_clearance_px=0.0):
                return los_ok

        return _G()

    def test_passed_mid_waypoint_with_los_advances_smoothly(self):
        nav = nn.GlobalNavigator(self._stub_graph(True),
                                 cfg={"arrive_px": 18.0, "wp_los_pass_advance_enabled": True})
        nav.waypoints = [(100.0, 100.0), (140.0, 100.0), (180.0, 100.0)]
        nav.goal_xy = (180.0, 100.0)
        nav.wp_idx = 0
        # 玩家在 (105, 122)：距 wp0 约 22.6px > 18px，但已越过 wp0 沿 wp0→wp1 的垂面且直视 wp1
        self.assertFalse(nav._advance_waypoints(105.0, 122.0))
        self.assertEqual(nav.wp_idx, 1)

    def test_blocked_los_or_far_or_final_goal_never_skips(self):
        nav_wall = nn.GlobalNavigator(self._stub_graph(False),
                                      cfg={"arrive_px": 18.0, "wp_los_pass_advance_enabled": True})
        nav_wall.waypoints = [(100.0, 100.0), (140.0, 100.0)]
        nav_wall.goal_xy = (140.0, 100.0)
        nav_wall.wp_idx = 0
        nav_wall._advance_waypoints(105.0, 122.0)
        self.assertEqual(nav_wall.wp_idx, 0, "LOS 不通绝不得切点穿墙")

        # 距离超过 2*arrive_px(36px) 不得远距乱跳
        nav_far = nn.GlobalNavigator(self._stub_graph(True),
                                     cfg={"arrive_px": 18.0, "wp_los_pass_advance_enabled": True})
        nav_far.waypoints = [(100.0, 100.0), (140.0, 100.0)]
        nav_far.goal_xy = (140.0, 100.0)
        nav_far.wp_idx = 0
        nav_far._advance_waypoints(105.0, 145.0)
        self.assertEqual(nav_far.wp_idx, 0)

        # 终局目标点绝不靠越点跳过
        nav_end = nn.GlobalNavigator(self._stub_graph(True),
                                     cfg={"arrive_px": 18.0, "goal_arrive_px": 20.0,
                                          "wp_los_pass_advance_enabled": True})
        nav_end.waypoints = [(100.0, 100.0)]
        nav_end.goal_xy = (100.0, 100.0)
        nav_end.wp_idx = 0
        self.assertFalse(nav_end._advance_waypoints(125.0, 100.0))
        self.assertEqual(nav_end.wp_idx, 0)

    def test_d006_off_restores_strict_radius_only(self):
        nav = nn.GlobalNavigator(self._stub_graph(True),
                                 cfg={"arrive_px": 18.0, "wp_los_pass_advance_enabled": False})
        nav.waypoints = [(100.0, 100.0), (140.0, 100.0), (180.0, 100.0)]
        nav.goal_xy = (180.0, 100.0)
        nav.wp_idx = 0
        nav._advance_waypoints(105.0, 122.0)
        self.assertEqual(nav.wp_idx, 0, "D006 False 必须保持旧逻辑，不越点")


class WalkModeCalibFallbackTests(unittest.TestCase):
    """b36 P0-4：走路态双正交探针（6~9.5px）联合标定容错 + D006 回退。"""

    def _stub_graph(self):
        import numpy as np

        class _G:
            walkable = np.ones((700, 700), dtype=bool)
            clearance = np.full((700, 700), 20.0, dtype=np.float32)

            def plan(self, start, goal, blocked_zones=None, **_kw):
                gxy = tuple(goal)
                return {"ok": True, "goal": gxy, "waypoints": [tuple(start), gxy]}

            def line_of_sight(self, _a, _b, min_clearance_px=0.0):
                return True

        return _G()

    def test_two_orthogonal_walk_probes_succeed_without_deadlock(self):
        # 复刻 211644#R1：走路态 w 移动 (+6,-3)=6.7px，d 移动 (+6,+7)=9.2px（均 <10px 但正交一致）
        nav = nn.GlobalNavigator(self._stub_graph(),
                                 cfg={"calib_min_px": 10.0, "calib_walk_fallback_min_px": 5.5})
        nav.set_goal((584.0, 124.0), (664.0, 124.0), reset_vectors=True)
        r1 = nav.step({"ok": True, "x": 584.0, "y": 124.0})
        self.assertEqual(r1["status"], "calibrating")
        self.assertEqual(r1["keys"], ["w"])
        r2 = nav.step({"ok": True, "x": 590.0, "y": 121.0})
        self.assertEqual(r2["status"], "calibrating")
        self.assertEqual(r2["keys"], ["d"])
        r3 = nav.step({"ok": True, "x": 593.0, "y": 129.0})
        self.assertEqual(r3["status"], "moving", "双正交走路探针应立即联合标定成功")
        self.assertIsNotNone(nav.walker.vec_w)
        self.assertIsNotNone(nav.walker.vec_d)

    def test_wall_stuck_short_probes_still_fail_calibration(self):
        """贴墙 1px/拍：旧行为 5 拍即 `calibration_failed`。

        ★ 2026-12-13（P1 累积位移反解，`calib_cum_min_enabled` 默认开）后行为变为
        **先多跑 `calib_cum_rounds` 轮累积（默认 3 轮）再判死** —— 因为慢速滑墙
        （真机 4~9px/拍）单拍永远够不到 `calib_min_px`，只探一轮必死会把这类场景
        一律错杀。这里守两条：① 5 拍内不再草率失败；② **有界**，最终仍会
        `calibration_failed`，绝不停在 calibrating。D006 回退见下一条测试。
        """
        nav = nn.GlobalNavigator(self._stub_graph(),
                                 cfg={"calib_min_px": 10.0, "calib_walk_fallback_min_px": 5.5})
        nav.set_goal((584.0, 124.0), (664.0, 124.0), reset_vectors=True)
        seq = [(584.0, 124.0), (585.0, 124.0), (585.0, 125.0), (584.0, 125.0), (584.0, 124.0)]
        res = None
        for i in range(5):
            xy = seq[i % len(seq)]
            res = nav.step({"ok": True, "x": xy[0], "y": xy[1]})
        self.assertEqual(res["status"], "calibrating",
                         "累积反解开着时，5 拍不该草率判死（应继续累积）")
        # 有界：继续走同一圈，最多 `calib_cum_rounds` 轮后必须失败
        rounds = int(getattr(nav, "calib_cum_rounds", 3) or 3)
        budget = 5 * (rounds + 2)
        for i in range(5, budget):
            xy = seq[i % len(seq)]
            res = nav.step({"ok": True, "x": xy[0], "y": xy[1]})
            if res.get("status") == "failed":
                break
        self.assertEqual(res["status"], "failed",
                         "累积轮数用尽后必须判 calibration_failed（不许无限 calibrating）")
        self.assertEqual(res["reason"], "calibration_failed")

    def test_d006_cum_off_restores_old_immediate_failure(self):
        """`calib_cum_min_enabled=False` ⇒ 逐字节旧行为：5 拍即失败。"""
        nav = nn.GlobalNavigator(self._stub_graph(),
                                 cfg={"calib_min_px": 10.0,
                                      "calib_walk_fallback_min_px": 5.5,
                                      "calib_cum_min_enabled": False})
        nav.set_goal((584.0, 124.0), (664.0, 124.0), reset_vectors=True)
        for xy in [(584.0, 124.0), (585.0, 124.0), (585.0, 125.0), (584.0, 125.0), (584.0, 124.0)]:
            res = nav.step({"ok": True, "x": xy[0], "y": xy[1]})
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "calibration_failed")

    def test_d006_zero_walk_fallback_restores_strict_calib_min_px(self):
        nav = nn.GlobalNavigator(self._stub_graph(),
                                 cfg={"calib_min_px": 10.0, "calib_walk_fallback_min_px": 0.0})
        nav.set_goal((584.0, 124.0), (664.0, 124.0), reset_vectors=True)
        nav.step({"ok": True, "x": 584.0, "y": 124.0})
        nav.step({"ok": True, "x": 590.0, "y": 121.0})
        r3 = nav.step({"ok": True, "x": 593.0, "y": 129.0})
        self.assertEqual(r3["status"], "calibrating", "D006=0.0 时必须严守 calib_min_px=10")


if __name__ == "__main__":
    unittest.main(verbosity=2)
