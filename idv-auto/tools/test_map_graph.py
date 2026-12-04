"""Step 4（P3）`core/map_graph.py` 干净掩码 A* 规划器离线单测。

覆盖项（均用真实 `f1_walkable.png` + `f1_nodes.json` 与合成对抗掩码）：
  1. 单一真值源核查：仅加载 `f1_walkable.png` 与 `f1_nodes.json`，不读取 `f1_coverage.png` 或 `indoormap`；
  2. 17/17 全部标注节点从 `route_start` 可达、`wall_clips == 0`、`max_spacing_px <= 36.0`；
  3. 走廊居中软惩罚：净空均值严格优于纯最短路（`clearance_weight=0.0` D006 回退）；
  4. 规划性能：真实地图多目标规划中位耗时 `< 25 ms`；
  5. 动态 `blocked_zones` 绕行与全封死诚实失败；
  6. 黑区超限坐标 `snap_to_walkable` 拒绝穿墙吸附；
  7. 对角移动严禁切墙角；
  8. `line_of_sight` / `verify_path_clear` 准确检出穿墙段；
  9. `plan_tour(["wood_1", "wood_2", "mixed_1", "mixed_2"], return_to="exit")` 整条无重复点、0 穿墙；
 10. `list_nodes` / `get_node` / `GLOBAL_ROUTE` 与 `PC_MOTION["turn_ready"]` 红线核验；
 11. `Fix201209DoorBackHazardTests`：绿1→红2 门后口袋软避让（`door_back_hazard_zones`）
     只做 A* 软惩罚 + 拉直防回穿，`wood_1` 仍可达，`()` 逐字节旧行为；
     `GlobalNavigator.last_narrow_guard_cleared` 窄道清圆置位与正常 `set_goal` 复位。
 12. `Fix140751ExitDoorClearMaskTests`：`static_clear_rects` 恢复红0 出口红毯
     `(285,560)` 净空（0.0 → >=10px）与三向直达；默认 `MapGraph.load()` 零改变，
     阻挡带优先级高于清除带。

运行：`py -3.12 tools/test_map_graph.py`
"""
import ast
import math
import os
import statistics
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import config                                                  # noqa: E402
import core.node_nav as nn                                     # noqa: E402
from core.map_graph import MapGraph                            # noqa: E402


class MapGraphRealMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = MapGraph.load()
        cls.start = cls.graph.get_node("route_start")["xy"]

    def test_single_truth_source_and_node_queries(self):
        source = (ROOT / "core" / "map_graph.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for alias in node.names:
                    imported.add(f"{mod}.{alias.name}".strip("."))
        self.assertFalse(any("indoormap" in item for item in imported), imported)
        self.assertNotIn("f1_coverage.png", source.split('"""')[2])
        nodes = self.graph.list_nodes()
        self.assertEqual(len(nodes), 17)
        fixed = self.graph.list_nodes(kind="fixed_slot")
        self.assertEqual({n["id"] for n in fixed},
                         {"wood_1", "wood_2", "mixed_1", "mixed_2"})
        self.assertIsNone(self.graph.get_node("nonexistent"))

    def test_all_17_nodes_reachable_zero_wall_clips_and_bounded_spacing(self):
        nodes = self.graph.list_nodes()
        self.assertEqual(len(nodes), 17)
        for node in nodes:
            plan = self.graph.plan_to_node(self.start, node["id"])
            self.assertTrue(plan["ok"], (node["id"], plan.get("reason")))
            self.assertEqual(plan["wall_clips"], 0, node["id"])
            self.assertGreaterEqual(plan["min_clearance_px"], 3.0, node["id"])
            self.assertLessEqual(plan["max_spacing_px"], 36.0 + 1e-6, node["id"])
            self.assertGreaterEqual(len(plan["waypoints"]), 1, node["id"])

    def test_corridor_centering_improves_clearance_over_d006_shortest_path(self):
        def mean_clr(wps):
            vals = [float(self.graph.clearance[int(round(y)), int(round(x))])
                    for x, y in wps]
            return statistics.mean(vals)

        improved = 0
        for nid in ("exit", "mixed_1", "mixed_2", "random_chest_green3", "door_mid_w"):
            centered = self.graph.plan_to_node(self.start, nid)
            shortest = self.graph.plan_to_node(self.start, nid, clearance_weight=0.0)
            self.assertTrue(centered["ok"], nid)
            self.assertTrue(shortest["ok"], nid)
            self.assertGreaterEqual(mean_clr(centered["waypoints"]),
                                    mean_clr(shortest["waypoints"]) - 1e-6, nid)
            if mean_clr(centered["waypoints"]) > mean_clr(shortest["waypoints"]) + 1e-3:
                improved += 1
        self.assertGreaterEqual(improved, 4)

    def test_median_planning_latency_under_25ms(self):
        targets = ("wood_1", "wood_2", "mixed_1", "mixed_2", "exit",
                   "statue", "random_chest_green1", "random_chest_green3",
                   "door_ne", "door_mid_w")
        # 预热 cache
        self.graph.plan_to_node(self.start, "wood_1")
        timings = []
        for nid in targets:
            res = self.graph.plan_to_node(self.start, nid)
            self.assertTrue(res["ok"], nid)
            timings.append(float(res["elapsed_ms"]))
        med = statistics.median(timings)
        self.assertLess(med, 25.0, f"median={med:.2f}ms timings={timings}")

    def test_dynamic_blocked_zone_detours_without_clipping(self):
        baseline = self.graph.plan_to_node(self.start, "wood_1")
        self.assertTrue(baseline["ok"])
        wps = baseline["waypoints"]
        mid = wps[len(wps) // 2]
        block = (mid[0], mid[1], 14.0)
        detour = self.graph.plan_to_node(self.start, "wood_1", blocked_zones=[block])
        self.assertTrue(detour["ok"], detour.get("reason"))
        self.assertEqual(detour["wall_clips"], 0)
        check = self.graph.verify_path_clear(detour["waypoints"], blocked_zones=[block])
        self.assertTrue(check["ok"], check)
        for px, py in detour["waypoints"]:
            self.assertGreater(math.hypot(px - mid[0], py - mid[1]), 14.0 - 0.5)

    def test_sealed_goal_by_blocked_zones_fails_honestly(self):
        goal_xy = self.graph.get_node("wood_1")["xy"]
        seal = [(goal_xy[0], goal_xy[1], 45.0)]
        res = self.graph.plan_to_node(self.start, "wood_1", blocked_zones=seal)
        self.assertFalse(res["ok"])
        self.assertEqual(res["waypoints"], [])
        self.assertEqual(res["reason"], "goal_not_walkable")

    def test_void_coordinates_rejected_without_wall_snap(self):
        # (20, 20) 位于面板左上纯黑虚空，远离 f1_walkable 区域 >> 24px
        self.assertIsNone(self.graph.snap_to_walkable((20.0, 20.0)))
        res = self.graph.plan(self.start, (20.0, 20.0))
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "goal_not_walkable")
        res2 = self.graph.plan((20.0, 20.0), self.start)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["reason"], "start_not_walkable")

    def test_plan_tour_four_fixed_slots_and_exit_has_no_duplicates_or_clips(self):
        tour = self.graph.plan_tour(
            self.start,
            ["wood_1", "wood_2", "mixed_1", "mixed_2"],
            return_to="exit",
        )
        self.assertTrue(tour["ok"], tour.get("reason"))
        self.assertEqual(tour["wall_clips"], 0)
        self.assertLessEqual(tour["max_spacing_px"], 36.0 + 1e-6)
        self.assertEqual(len(tour["legs"]), 5)
        self.assertTrue(all(leg["ok"] for leg in tour["legs"]))
        wps = tour["waypoints"]
        for a, b in zip(wps, wps[1:]):
            self.assertGreater(math.hypot(b[0] - a[0], b[1] - a[1]), 0.5)
        verify = self.graph.verify_path_clear(wps)
        self.assertTrue(verify["ok"], verify)
        self.assertEqual(verify["wall_clips"], 0)


class MapGraphSyntheticGeometryTests(unittest.TestCase):
    def test_diagonal_corner_cut_is_forbidden(self):
        # 构造带对角接角墙的合成地图（grid_px=4）：仅靠右上-左下斜对角接通是不允许斜穿的
        mask = np.ones((80, 80), dtype=np.uint8)
        # 在 (0..39, 40..79) 和 (40..79, 0..39) 置为墙 ⇒ 左上与右下块仅在 (40,40) 碰角
        mask[:40, 40:] = 0
        mask[40:, :40] = 0
        g = MapGraph(mask, grid_px=4, min_clearance_px=1.0, snap_radius_px=8.0)
        res = g.plan((20.0, 20.0), (60.0, 60.0))
        self.assertFalse(res["ok"], f"对角碰角墙不应被斜穿过: {res}")

    def test_line_of_sight_and_verify_path_clear_detect_walls(self):
        mask = np.ones((80, 80), dtype=np.uint8)
        mask[32:48, 35:45] = 0  # 中间阻挡块
        g = MapGraph(mask, grid_px=4, min_clearance_px=1.0, snap_radius_px=12.0)
        self.assertFalse(g.line_of_sight((15.0, 40.0), (65.0, 40.0)))
        check = g.verify_path_clear([(15.0, 40.0), (65.0, 40.0)])
        self.assertFalse(check["ok"])
        self.assertGreaterEqual(check["wall_clips"], 1)
        detour = g.plan((15.0, 40.0), (65.0, 40.0))
        self.assertTrue(detour["ok"], detour.get("reason"))
        self.assertEqual(detour["wall_clips"], 0)

    def test_unknown_node_returns_failure(self):
        g = MapGraph(np.ones((40, 40), dtype=np.uint8), grid_px=4, min_clearance_px=1.0)
        res = g.plan_to_node((20.0, 20.0), "missing_id")
        self.assertFalse(res["ok"])
        self.assertIn("unknown_node", res["reason"])

    def test_d006_defaults_and_turn_ready_redline(self):
        gr = config.GLOBAL_ROUTE
        self.assertIs(gr.get("enabled"), False)
        self.assertEqual(gr.get("grid_px"), 4)
        self.assertEqual(gr.get("min_clearance_px"), 3.0)
        self.assertEqual(gr.get("smooth_clearance_px"), 8.0)
        self.assertEqual(gr.get("probe_clearance_px"), 6.0)
        self.assertEqual(gr.get("osc_window"), 6)
        self.assertIs(config.PC_MOTION.get("turn_ready"), True)

    def test_smooth_clearance_preserves_corridor_centerline_and_d006_rollback(self):
        g_center = MapGraph.load()
        res = g_center.plan_to_node((415.7, 277.8), "mixed_1")
        self.assertTrue(res["ok"], res.get("reason"))
        self.assertEqual(res["wall_clips"], 0)
        mid_wps = res["waypoints"][1:-1]
        self.assertGreaterEqual(len(mid_wps), 3)
        center_min = min(
            float(g_center.clearance[int(round(y)), int(round(x))])
            for x, y in mid_wps
        )
        self.assertGreaterEqual(
            center_min, 9.0,
            f"走廊居中拉直不应贴着(509,241)擦墙切角: min={center_min:.2f}, wps={res['waypoints']}",
        )

        # D006 回退：smooth_clearance_px=0.0 退回按 min_clearance_px=3.0 拉直
        g_old = MapGraph.load(cfg={"smooth_clearance_px": 0.0})
        res_old = g_old.plan_to_node((415.7, 277.8), "mixed_1")
        self.assertTrue(res_old["ok"], res_old.get("reason"))
        old_min = min(
            float(g_old.clearance[int(round(y)), int(round(x))])
            for x, y in res_old["waypoints"][1:-1]
        )
        self.assertLess(old_min, 9.0, f"D006 回退应恢复贴角拉直特征: wps={res_old['waypoints']}")


class RailBlockRectTests(unittest.TestCase):
    """改动A（2026-11-30 agent-6）：绿7 栏杆静态不可走带 static_block_rects。

    验收：① 矩形内像素在 walkable / distanceTransform 之前置 0（净空同步生效）；
    ② 加载 rail_block_rects 后 plan() 不再穿过被封矩形，且仍能从绿7/红7侧（带北侧
    玩家卡死区 x≈150–188）规划出到 exit 的可行路径（非空、不抛异常、0 穿墙）；
    ③ D006 回退：rail_block_rects=() 完全恢复旧掩码与旧路径。
    """

    @classmethod
    def setUpClass(cls):
        cls.rects = tuple(config.GLOBAL_ROUTE.get("rail_block_rects", ()) or ())
        cls.g_on = MapGraph.load()                       # 默认透传 config 矩形
        cls.g_off = MapGraph.load(cfg={"rail_block_rects": ()})   # D006 关闭
        cls.exit_xy = cls.g_on.get_node("exit")["xy"]

    def _inside_any_rect(self, px, py):
        return any(x1 <= px <= x2 and y1 <= py <= y2
                   for (x1, y1, x2, y2) in self.rects)

    def test_config_has_rail_rects_and_pixels_zeroed_before_clearance(self):
        self.assertTrue(self.rects, "rail_block_rects 初值不应为空（真机调参可改配置）")
        for (x1, y1, x2, y2) in self.rects:
            sub = self.g_on.walkable[y1:y2 + 1, x1:x2 + 1]
            self.assertFalse(bool(sub.any()),
                             "被封矩形内 walkable 必须全 0: (%d,%d,%d,%d)"
                             % (x1, y1, x2, y2))
            clr = self.g_on.clearance[y1:y2 + 1, x1:x2 + 1]
            self.assertEqual(float(clr.max()), 0.0,
                             "distanceTransform 净空必须同步置 0")
            # D006 关闭：同一区域恢复旧掩码（可走）
            self.assertTrue(bool(self.g_off.walkable[y1:y2 + 1, x1:x2 + 1].any()),
                            "rail_block_rects=() 应恢复旧可走掩码")

    def test_plan_from_green7_red7_side_to_exit_avoids_rects_and_stays_feasible(self):
        # 玩家真机卡死区：带北侧 x≈150–188, y≈357/358（直顶物理栏杆）
        for start in ((160.0, 350.0), (178.0, 355.0), (150.0, 356.0)):
            res = self.g_on.plan(start, self.exit_xy)
            self.assertTrue(res["ok"], (start, res.get("reason")))
            self.assertGreater(len(res["waypoints"]), 0, start)
            self.assertEqual(res["wall_clips"], 0, start)
            for (px, py) in res["waypoints"]:
                self.assertFalse(self._inside_any_rect(px, py),
                                 "路径不得穿过被封栏杆矩形: (%.1f,%.1f) start=%s"
                                 % (px, py, start))
            verify = self.g_on.verify_path_clear(res["waypoints"])
            self.assertTrue(verify["ok"], verify)

    def test_d006_empty_rects_restores_old_path(self):
        # 关闭后带内像素可走，plan 仍可行（旧行为），且与开启路径不同（确实改道）
        start = (160.0, 350.0)
        on = self.g_on.plan(start, self.exit_xy)
        off = self.g_off.plan(start, self.exit_xy)
        self.assertTrue(on["ok"] and off["ok"])
        self.assertEqual(off["wall_clips"], 0)
        # 旧掩码下带内可走 ⇒ 至少存在一个旧路径点落在矩形内（证明开关真实生效）
        off_inside = [p for p in off["waypoints"] if self._inside_any_rect(*p)]
        on_inside = [p for p in on["waypoints"] if self._inside_any_rect(*p)]
        self.assertEqual(on_inside, [], "开启后路径不得入矩形")
        self.assertTrue(off_inside or off["length_px"] != on["length_px"],
                        "D006 关闭应恢复旧路径特征（入矩形或长度不同）")

    def test_red7_enters_green7_through_north_doorway_not_red8_wall(self):
        """2026-12-03 201113：红7→绿7 走北真门洞，红7/红8 实心竖墙封死不可穿（D006 可回退）。"""
        walls = ((150, 359, 192, 364), (204, 353, 214, 364),
                 (210, 332, 214, 433), (150, 480, 162, 484),
                 (174, 480, 214, 484))
        for rect in walls:
            self.assertIn(rect, self.rects,
                          "config 必须包含 201113 真墙矩形 %r" % (rect,))
        self.assertIs(bool(self.g_on.walkable[361, 198]), True,
                      "绿7 北真门洞 (198,361) 必须敞开")
        self.assertIs(bool(self.g_on.walkable[482, 170]), True,
                      "绿7 南真门洞 (170,482) 必须敞开")
        self.assertIs(bool(self.g_on.walkable[346, 212]), False,
                      "红7/红8 实心竖墙 (212,346) 必须封死")
        for start in ((120.0, 348.0), (180.0, 348.0), (206.0, 346.0)):
            res = self.g_on.plan(start, self.exit_xy)
            self.assertTrue(res["ok"], (start, res.get("reason")))
            self.assertEqual(res["wall_clips"], 0, start)
            wps = res["waypoints"]
            self.assertTrue(
                any(193 <= px <= 203 and 358 <= py <= 366 for (px, py) in wps),
                "必须经绿7 北真门洞 (198,361): %s" % (start,))
            for (px, py) in wps:
                self.assertFalse(
                    210 <= px <= 214 and 332 <= py <= 433,
                    "路径不得穿红7/红8 实心竖墙: (%.1f,%.1f) start=%s"
                    % (px, py, start))
            self.assertTrue(
                any(163 <= px <= 173 and 478 <= py <= 486 for (px, py) in wps),
                "必须经绿7 南真门洞 (170,482): %s" % (start,))


class Fix201209DoorBackHazardTests(unittest.TestCase):
    """2026-12-02 201209 Batch2：绿1→红2 门后口袋软避让 + 窄道清圆标记（D006 可回退）。

    实测定界：`(444.0, 279.0, 14.0, 12.0)` 只做 A* 软惩罚与 `_string_pull` 防拉直回穿，
    绝不参与 goal 吸附 / `verify_path_clear` / 精确起终点段 ⇒ `wood_1 (442,284)` 仍可达；
    `hazard_zones=()` 与不传时逐字节等价（旧行为）。
    """

    HAZARD = ((444.0, 279.0, 14.0, 12.0),)
    START = (386.0, 288.0)
    GOAL = (555.0, 225.0)
    POCKET = (444.0, 279.0)

    @classmethod
    def setUpClass(cls):
        cls.graph = MapGraph.load()

    def _in_door_back_pocket(self, px, py):
        """门口区间 x∈[434..454] 内：`y > 266` 且距 `(444,279)` ≤ 12px 即落进门后口袋。"""
        return (434.0 <= px <= 454.0 and py > 266.0
                and math.hypot(px - self.POCKET[0], py - self.POCKET[1]) <= 12.0)

    def test_door_back_hazard_avoids_pocket_and_verifies_clear(self):
        res = self.graph.plan(self.START, self.GOAL, hazard_zones=self.HAZARD)
        self.assertTrue(res["ok"], res.get("reason"))
        self.assertEqual(res["wall_clips"], 0)
        check = self.graph.verify_path_clear(res["waypoints"])
        self.assertTrue(check["ok"], check)
        for px, py in res["waypoints"]:
            if 434.0 <= px <= 454.0:
                self.assertFalse(
                    self._in_door_back_pocket(px, py),
                    "软避让后门口区间路点仍落进门后口袋: (%.1f, %.1f)" % (px, py))
        # 正常通行应压到 y≈254..262 门洞中线（至少 1 个门口路点 y<=266）
        crossing = [p for p in res["waypoints"] if 434.0 <= p[0] <= 454.0]
        self.assertTrue(crossing, "路径必须经过 x∈[434..454] 门口区间")
        self.assertTrue(any(p[1] <= 266.0 for p in crossing), crossing)

    def test_plan_to_node_wood_1_reachable_inside_hazard_zone(self):
        res = self.graph.plan_to_node(self.START, "wood_1", hazard_zones=self.HAZARD)
        self.assertTrue(res["ok"], res.get("reason"))
        self.assertEqual(res["goal_id"], "wood_1")
        self.assertEqual(res["wall_clips"], 0)
        self.assertEqual(tuple(res["goal"]), tuple(self.graph.get_node("wood_1")["xy"]))
        self.assertTrue(self.graph.verify_path_clear(res["waypoints"])["ok"],
                        res["waypoints"])

    def test_empty_hazard_zones_keep_legacy_path(self):
        legacy = self.graph.plan(self.START, self.GOAL)
        empty = self.graph.plan(self.START, self.GOAL, hazard_zones=())
        self.assertEqual(legacy["waypoints"], empty["waypoints"],
                         "hazard_zones=() 必须逐字节等价旧路径（D006）")
        self.assertEqual(legacy["length_px"], empty["length_px"])
        self.assertEqual(legacy["max_spacing_px"], empty["max_spacing_px"])
        self.assertEqual(legacy["wall_clips"], empty["wall_clips"])
        # 旧路径确实穿门后口袋 ⇒ 新软区才有避让效果（D006 回退对照）
        self.assertTrue(any(self._in_door_back_pocket(px, py)
                            for px, py in legacy["waypoints"]),
                        legacy["waypoints"])

    def test_door_two_circles_do_not_force_narrow_guard_clear(self):
        # 实测定界：指定两个堵门圆在真实掩码下仍保留 y≈254..262 门洞与西侧绕行，
        # A* 始终可行 ⇒ 窄道保护不会清圆（这正是软避让区的设计前提）。
        nav = nn.GlobalNavigator(self.graph,
                                 cfg={"stuck_obstacle_guard_enabled": True})
        self.assertFalse(nav.last_narrow_guard_cleared)
        self.assertTrue(nav.add_dynamic_obstacle((435.2, 271.1), 14.0))
        self.assertTrue(nav.add_dynamic_obstacle((444.2, 269.9), 14.0))
        plan = nav.set_goal((441.0, 285.0), (555.0, 225.0),
                            preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"), plan.get("reason"))
        self.assertFalse(nav.last_narrow_guard_cleared)
        self.assertEqual(len(nav.dynamic_blocked), 2)

    def test_narrow_guard_clear_sets_flag_and_set_goal_resets_it(self):
        # 真实切点窄道（(354,518) 咽喉：r=14 与减半 r=7 都封死唯一通道），
        # 窄道保护弹圆并清空后才恢复可行路径 ⇒ 必须置位。
        nav = nn.GlobalNavigator(self.graph,
                                 cfg={"stuck_obstacle_guard_enabled": True})
        self.assertTrue(nav.add_dynamic_obstacle((354.0, 518.0), 14.0))
        plan = nav.set_goal((353.3, 513.2), "wood_1", preserve_dynamic_blocked=True)
        self.assertTrue(plan.get("ok"), plan.get("reason"))
        self.assertTrue(nav.last_narrow_guard_cleared)
        self.assertEqual(nav.dynamic_blocked, [])
        # 正常无清圆 set_goal 后复位 False
        plan2 = nav.set_goal((353.3, 513.2), "wood_1")
        self.assertTrue(plan2.get("ok"), plan2.get("reason"))
        self.assertFalse(nav.last_narrow_guard_cleared)


class Fix123535HiddenRoomWallTests(unittest.TestCase):
    """2026-12-03 Batch2A（123535）/ fix_210532：隐藏房墙体不可走带 + 绕行回归。

    `hidden_room_wall_rects`（config 6 条）由 `MapGraph.load()` 与
    rail/deadend 同一内存掩码叠加：绿4 东西竖墙 + 底部展柜两段把中央封成倒 U，
    只能从壁画顶部走廊（y<=25）进出；绿3.5 房中房南侧玻璃墙
    (455,120,516,123) 与东南门柱 (512,111,516,123) 只留北侧真门洞 y=95..110，
    禁止直穿南玻璃墙 / 东南门柱。
    D006：`cfg={"hidden_room_wall_rects": ()}` 整键置空即恢复旧掩码。
    """

    WALL_RECTS = (
        (336, 28, 338, 66),     # 绿4 西竖墙
        (304, 62, 338, 66),     # 底展柜西段
        (359, 28, 361, 66),     # 绿4 东竖墙
        (359, 62, 393, 66),     # 底展柜东段
        (455, 120, 516, 123),   # 绿3.5 房中房南侧玻璃墙（210532 实测）
        (512, 111, 516, 123),   # 绿3.5 房中房东南门柱（留北侧真门洞 y=95..110）
    )
    STATUE = (349.5, 80.2)

    @classmethod
    def setUpClass(cls):
        cls.graph = MapGraph.load()

    # ------------------------------------------------------------- helpers
    @staticmethod
    def _inside_rect(px, py, rect, pad=0.0):
        x0, y0, x1, y1 = rect
        return (x0 - pad <= px <= x1 + pad) and (y0 - pad <= py <= y1 + pad)

    @classmethod
    def _wall_hit(cls, px, py):
        for rect in cls.WALL_RECTS:
            if cls._inside_rect(px, py, rect):
                return rect
        return None

    @staticmethod
    def _interp(waypoints, step=1.0):
        """整条路径按 <= step px 线性插值（跨段采样，含首末端点）。"""
        out = []
        for p0, p1 in zip(waypoints, waypoints[1:]):
            dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            steps = max(1, int(math.ceil(dist / float(step))))
            for i in range(steps + 1):
                f = i / float(steps)
                out.append((p0[0] + (p1[0] - p0[0]) * f,
                            p0[1] + (p1[1] - p0[1]) * f))
        if waypoints:
            out.append(tuple(waypoints[-1]))
        return out

    @staticmethod
    def _crossing_xs(waypoints, y):
        """路径与水平线 y 的全部交点 x（含恰好落在路点上的情形）。"""
        xs = []
        for p0, p1 in zip(waypoints, waypoints[1:]):
            y0, y1 = float(p0[1]), float(p1[1])
            if abs(y1 - y0) < 1e-9:
                continue
            lo, hi = (y0, y1) if y0 <= y1 else (y1, y0)
            if not (lo <= y <= hi):
                continue
            f = (y - y0) / (y1 - y0)
            if -1e-9 <= f <= 1.0 + 1e-9:
                xs.append(float(p0[0]) + (float(p1[0]) - float(p0[0])) * f)
        return xs

    def _assert_clean(self, res, label):
        """ok=True + wall_clips=0 + verify_path_clear 通过 + 插值点不落进 6 条墙带。"""
        self.assertTrue(res["ok"], (label, res.get("reason")))
        self.assertEqual(res["wall_clips"], 0, label)
        check = self.graph.verify_path_clear(res["waypoints"])
        self.assertTrue(check["ok"], (label, check))
        for px, py in self._interp(res["waypoints"]):
            hit = self._wall_hit(px, py)
            self.assertIsNone(hit, "%s 路径穿隐藏房墙体 %r @ (%.2f, %.2f)"
                              % (label, hit, px, py))
        return res["waypoints"]

    # --------------------------------------------------------------- tests
    def test_hidden_room_wall_rects_config_and_d006_rollback(self):
        rects = tuple(config.GLOBAL_ROUTE["hidden_room_wall_rects"])
        self.assertEqual(len(rects), 6, rects)
        self.assertEqual(rects, self.WALL_RECTS,
                         "config 墙带被改动：需同步本测试的几何钉")
        # 实拍钉点：绿4 东竖墙 (360,50)、绿4 东底展柜 (375,64)、
        # 绿3.5 南侧玻璃墙 (490,121)、绿3.5 东南门柱 (514,116)。
        pins = ((360, 50), (375, 64), (490, 121), (514, 116))
        for (x, y) in pins:
            self.assertFalse(bool(self.graph.walkable[y, x]),
                             "隐藏房墙带像素应不可走: (%d,%d)" % (x, y))
            self.assertEqual(float(self.graph.clearance[y, x]), 0.0, (x, y))
        # 210532 真机：南玻璃墙在 y=120..123，玻璃窗外 (484,124) / 南墙外 (490,134)
        # 到箱口 (486.6,114.6) 的视线必须被玻璃墙阻断，绝不隔墙直通。
        self.assertFalse(
            self.graph.line_of_sight((484.0, 124.0), (486.6, 114.6)),
            "玻璃窗外 (484,124) -> 箱口 (486.6,114.6) 必须被南玻璃墙阻断")
        self.assertFalse(
            self.graph.line_of_sight((490.0, 134.0), (486.6, 114.6)),
            "南墙外 (490,134) -> 箱口 (486.6,114.6) 必须被南玻璃墙阻断")
        # 房内贴箱点绝不在任一新墙带里；箱口像素本身被地图家具图标占黑，
        # 8px 内必须仍能吸附到绿3.5 房内的可走格（可走到箱前）。
        self.assertIsNone(self._wall_hit(486.0, 114.0),
                          "箱口 (486,114) 不得落进隐藏房墙带")
        self.assertTrue(bool(self.graph.walkable[115, 486]),
                        "贴箱站位 (486,115) 必须可走")
        snap = self.graph.snap_to_walkable((486.0, 114.0), max_radius_px=8.0)
        self.assertIsNotNone(snap, "房内贴箱点 8px 内须有可走格")
        bx, by = self.graph.cell_center(*snap)
        self.assertTrue(454.0 <= bx <= 514.0 and 94.0 <= by <= 120.0,
                        "贴箱可走格须仍在绿3.5 房内: (%.1f,%.1f)" % (bx, by))
        self.assertTrue(bool(self.graph.walkable[104, 514]),
                        "北侧真门洞 (514,104) 必须可走")
        # 开启：6 条矩形中心均不可走，净空同步归零（掩码在 distanceTransform 前置 0）。
        for rect in self.WALL_RECTS:
            cx = int((rect[0] + rect[2]) // 2)
            cy = int((rect[1] + rect[3]) // 2)
            self.assertFalse(bool(self.graph.walkable[cy, cx]),
                             "隐藏房墙内像素应不可走: %r" % (rect,))
            self.assertEqual(float(self.graph.clearance[cy, cx]), 0.0, rect)
        # D006 回退：整键置 () 恢复旧掩码（上述 4 个实拍钉点及 6 条矩形中心均应恢复可走）。
        graph_off = MapGraph.load(cfg={"hidden_room_wall_rects": ()})
        for (x, y) in pins:
            self.assertTrue(bool(graph_off.walkable[y, x]),
                            "D006 关闭后应恢复可走: (%d,%d)" % (x, y))
        for rect in self.WALL_RECTS:
            cx = int((rect[0] + rect[2]) // 2)
            cy = int((rect[1] + rect[3]) // 2)
            self.assertTrue(bool(graph_off.walkable[cy, cx]),
                            "D006 关闭后墙内中心应恢复可走: %r" % (rect,))

    def test_green4_inverted_u_routes_north_then_turns_into_east_and_west_wings(self):
        # 雕像 -> 绿4 东翼两箱 / 西翼：底部展柜只能走 y=64 缺口 (338,359)，
        # 整体必须呈倒 U：先北上到壁画顶部走廊，再横向进两翼。
        goals = (
            ((386.8, 38.7), "ch123535"),
            ((367.6, 39.5), "ch002711"),
            ((318.0, 39.0), "west_chest"),
        )
        for goal_xy, label in goals:
            res = self.graph.plan(self.STATUE, goal_xy)
            wps = self._assert_clean(res, label)
            min_y = min(p[1] for p in wps)
            self.assertLessEqual(min_y, 25.0,
                                 "%s 必须先北上到壁画顶部走廊: min_y=%.1f" % (label, min_y))
            xs = self._crossing_xs(wps, 64.0)
            self.assertTrue(xs, "%s 必须经 y=64 展柜缺口，实际未穿越: %r" % (label, wps))
            for x in xs:
                self.assertTrue(338.0 < x < 359.0,
                                "%s 穿越 y=64 处 x=%.2f 不在展柜缺口 (338,359)"
                                % (label, x))

    def test_green4_inverted_u_exit_reverses_through_top_and_center_corridor(self):
        # 从东翼回来 / 去出口：原路绕回顶部走廊再沿中轴南下，不穿西/东底墙。
        start = (386.8, 38.7)
        for goal_xy, label in (((318.0, 88.0), "green4_sw"),
                               ((296.0, 562.0), "exit")):
            res = self.graph.plan(start, goal_xy)
            wps = self._assert_clean(res, label)
            min_y = min(p[1] for p in wps)
            self.assertLessEqual(min_y, 25.0,
                                 "%s 应原路绕回顶部再南下: min_y=%.1f %r"
                                 % (label, min_y, wps))
            for x in self._crossing_xs(wps, 64.0):
                self.assertTrue(338.0 < x < 359.0,
                                "%s 穿越 y=64 处 x=%.2f 不在展柜缺口 (338,359)"
                                % (label, x))

    def test_green35_routes_through_east_doorway_not_south_wall(self):
        # 210532 真机：南侧玻璃墙 (455..516, y=120..123) + 东南门柱
        # (512..516, y=111..123) 封死，唯一通道是北侧真门洞 y=95..110。
        routes = (
            ((520.0, 148.0), (486.6, 114.6), "green3.5_in_from_south"),
            ((484.0, 124.0), (486.6, 114.6), "green3.5_in_from_glass"),
            ((486.6, 114.6), (522.0, 105.0), "green3.5_out_to_gate"),
            ((490.0, 113.0), (370.0, 113.0), "green3.5_out_to_west"),
        )
        for start, goal, label in routes:
            res = self.graph.plan(start, goal)
            wps = self._assert_clean(res, label)
            # 穿东墙线 x=512/516 且落在墙带 y=94..123 内时，必须走北侧真门洞 y<=111。
            ys = []
            for p0, p1 in zip(wps, wps[1:]):
                x0, y0 = float(p0[0]), float(p0[1])
                x1, y1 = float(p1[0]), float(p1[1])
                if abs(x1 - x0) < 1e-9:
                    continue
                for wall_x in (512.0, 516.0):
                    f = (wall_x - x0) / (x1 - x0)
                    if -1e-9 <= f <= 1.0 + 1e-9:
                        y = y0 + (y1 - y0) * f
                        if 94.0 <= y <= 123.0:
                            ys.append(y)
            self.assertTrue(ys, "%s 必须实际穿越 x=512..516 东墙线: %r"
                            % (label, wps))
            self.assertLessEqual(max(ys), 111.0,
                                 "%s 穿东墙线 y=%.1f > 111，未走北侧真门洞: %r"
                                 % (label, max(ys), wps))
            for px, py in self._interp(wps):
                for idx in (4, 5):
                    self.assertFalse(
                        self._inside_rect(px, py, self.WALL_RECTS[idx]),
                        "%s 不得直穿绿3.5 南玻璃墙/东南门柱[%d]: (%.2f, %.2f)"
                        % (label, idx, px, py))


class Fix140751ExitDoorClearMaskTests(unittest.TestCase):
    """2026-12-04 fix_140751：红0 出口红毯静态清除带（`static_clear_rects`）。

    真机 `logs/local_normal_route_20261204_140751.log`：`f1_walkable.png` 把深色出口图标
    (275..291, 553..573) 误判不可走 `#`，exit 节点被挤到偏东 (296,562)，角色在右侧墙角
    x=297..306 提前判到达、贴南墙顶门柱重试 5 轮 1m50s。仅生产控制器图恢复红毯。
    """

    CLEAR = (274, 552, 293, 573)
    CENTER = (285.0, 560.0)
    STARTS = (((170.0, 517.0), "绿7"),
              ((302.0, 569.0), "右侧墙角"),
              ((270.0, 569.0), "左侧墙角"))

    @classmethod
    def setUpClass(cls):
        cls.base = MapGraph.load()
        cls.cleared = MapGraph.load(
            cfg={"static_clear_rects": config.GLOBAL_ROUTE["exit_door_clear_rects"]})

    def test_clear_rect_restores_carpet_clearance_and_three_way_reachability(self):
        self.assertEqual(
            tuple(config.GLOBAL_ROUTE.get("exit_door_clear_rects") or ()),
            (self.CLEAR,))
        # 旧掩码：红毯中心是墙，净空 0.0（真机坑位）。
        self.assertFalse(bool(self.base.walkable[560, 285]))
        self.assertEqual(float(self.base.clearance[560, 285]), 0.0)
        # 清除带生效：中心净空 >= 10px，A* 与碰撞滑移同源（distanceTransform 之前置可走）。
        self.assertTrue(bool(self.cleared.walkable[560, 285]))
        self.assertGreaterEqual(float(self.cleared.clearance[560, 285]), 10.0)
        for start, label in self.STARTS:
            res = self.cleared.plan(start, self.CENTER)
            self.assertTrue(res["ok"], (label, res.get("reason")))
            self.assertEqual(res["wall_clips"], 0, label)
            self.assertGreaterEqual(res["min_clearance_px"], 3.0, label)
            # 末路点必须真的是红毯中心（不再被吸附到偏东 exit 节点 (296,562)）。
            self.assertAlmostEqual(res["goal"][0], self.CENTER[0], places=6)
            self.assertAlmostEqual(res["goal"][1], self.CENTER[1], places=6)
            self.assertLessEqual(res["max_spacing_px"], 36.0 + 1e-6, label)

    def test_default_load_and_assets_unaffected_without_clear_rects(self):
        # 默认 MapGraph.load() 不得改变：键缺失 ⇒ 不叠加任何清除带（历史离线钉子）。
        self.assertNotIn("static_clear_rects", config.GLOBAL_ROUTE)
        base2 = MapGraph.load()
        for rect in (self.CLEAR,):
            cx = int((rect[0] + rect[2]) // 2)
            cy = int((rect[1] + rect[3]) // 2)
            self.assertFalse(bool(base2.walkable[cy, cx]), rect)
            self.assertEqual(float(base2.clearance[cy, cx]), 0.0, rect)
        # exit 节点资产没被改：仍是被吸附的偏东 (296,562)（本修复只在内存掩码上做）。
        self.assertEqual(tuple(self.base.get_node("exit")["xy"]), (296.0, 562.0))
        # 显式 () = 逐字节旧掩码。
        off = MapGraph.load(cfg={"static_clear_rects": ()})
        self.assertFalse(bool(off.walkable[560, 285]))
        self.assertEqual(float(off.clearance[560, 285]), 0.0)

    def test_block_rects_win_over_clear_rects_on_same_pixels(self):
        # 阻挡带优先级高于清除带：先清除、后置 0，同像素被两者覆盖时必须仍不可走。
        mask = np.zeros((60, 60), dtype=np.uint8)
        mask[20:40, 20:40] = 1
        g = MapGraph(mask, grid_px=4, min_clearance_px=1.0, snap_radius_px=8.0,
                     static_clear_rects=((10, 10, 50, 50),),
                     static_block_rects=((30, 30, 35, 35),))
        self.assertTrue(bool(g.walkable[15, 15]), "清除带应把岛上外黑区恢复可走")
        self.assertFalse(bool(g.walkable[32, 32]), "同像素阻挡带必须胜出")
        self.assertEqual(float(g.clearance[32, 32]), 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
