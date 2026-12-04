# -*- coding: utf-8 -*-
import json
import pathlib
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import config  # noqa: E402

from tools.annotate_master_map import (  # noqa: E402
    build_annotation, panel_to_canvas, screen_to_canvas)


class CoordinateTests(unittest.TestCase):
    def setUp(self):
        self.meta = {
            "panel": [470, 60, 1520, 1000],
            "canvas_origin_in_reference_panel": [312, 176],
        }

    def test_screen_route_start_uses_panel_then_canvas_origin(self):
        self.assertEqual(screen_to_canvas((1261, 588), self.meta), (479.0, 352.0))

    def test_fixed_slot_panel_coordinate_uses_canvas_origin_only(self):
        self.assertEqual(panel_to_canvas((755, 461), self.meta), (443.0, 285.0))
    def test_annotation_preserves_actual_route_metadata_keys(self):
        meta = dict(self.meta, map="厄运之女", difficulty="新手", floor="f1",
                    canvas_size=[624, 578])
        route = {"start_map": [1261, 588],
                 "waypoints": [[1071.0, 811.0], [1074.0, 811.0], [1074.0, 815.0]]}
        result = build_annotation(meta, route)
        self.assertEqual(result["route"]["spacing_median_px"], 4.0)
        self.assertEqual(result["route"]["spacing_max_px"], 5.0)
        self.assertEqual(result["route"]["waypoints"][0]["canvas_xy"], [289.0, 575.0])


class CleanRouteTests(unittest.TestCase):
    root = pathlib.Path(__file__).resolve().parents[1]

    @staticmethod
    def _orientation(a, b, c):
        return ((b[0] - a[0]) * (c[1] - a[1])
                - (b[1] - a[1]) * (c[0] - a[0]))

    @classmethod
    def _on_segment(cls, a, b, c):
        return (abs(cls._orientation(a, b, c)) < 1e-9
                and min(a[0], b[0]) <= c[0] <= max(a[0], b[0])
                and min(a[1], b[1]) <= c[1] <= max(a[1], b[1]))

    @classmethod
    def _segments_intersect(cls, a, b, c, d):
        for p, q, r in ((a, b, c), (a, b, d), (c, d, a), (c, d, b)):
            if abs(cls._orientation(p, q, r)) < 1e-9 and cls._on_segment(p, q, r):
                return True
        return (cls._orientation(a, b, c) * cls._orientation(a, b, d) < 0
                and cls._orientation(c, d, a) * cls._orientation(c, d, b) < 0)

    @classmethod
    def _closed_self_intersections(cls, points):
        count = len(points)
        hits = []
        for i in range(count):
            for j in range(i + 2, count):
                if i == 0 and j == count - 1:
                    continue
                if cls._segments_intersect(points[i], points[(i + 1) % count],
                                           points[j], points[(j + 1) % count]):
                    hits.append((i, j))
        return hits

    @classmethod
    def assert_route_inside_walkable(cls, testcase, result, walkable, require_simple=True):
        points = [p["canvas_xy"] for p in result["route"]["waypoints"]]
        testcase.assertGreater(len(points), 180)
        for index, (a, b) in enumerate(zip(points, points[1:] + points[:1])):
            steps = max(1, int(np.ceil(np.hypot(b[0] - a[0], b[1] - a[1]) * 2.0)))
            for t in np.linspace(0.0, 1.0, steps + 1):
                x = int(round(a[0] + (b[0] - a[0]) * t))
                y = int(round(a[1] + (b[1] - a[1]) * t))
                testcase.assertEqual(int(walkable[y, x]), 255,
                                     f"路线段 {index} 在 ({x},{y}) 穿墙")
        hits = cls._closed_self_intersections(points)
        if require_simple:
            testcase.assertEqual(hits, [], f"闭环存在非相邻段自交：{hits[:12]}")
            testcase.assertEqual(result["route"]["self_intersection_count"], 0)
            testcase.assertTrue(result["route"]["simple_closed_loop"])
        else:
            testcase.assertEqual(result["route"]["self_intersection_count"], len(hits))
            testcase.assertFalse(result["route"]["simple_closed_loop"])
            testcase.assertFalse(result["route"]["d006"]["simple_closed_loop_supported"])
        testcase.assertLessEqual(result["route"]["spacing_max_px"], 45.0)
        testcase.assertEqual(result["route"]["wall_crossing_segments"], 0)

    def assets(self):
        meta = json.loads((self.root / "maps" / "emo_novice" / "f1_master.json").read_text(encoding="utf-8"))
        route = json.loads((self.root / "logs" / "route_guide" / "v2_waypoints.json").read_text(encoding="utf-8"))
        walkable = cv2.imread(str(self.root / "maps" / "emo_novice" / "f1_walkable.png"), 0)
        guide = cv2.imread(str(self.root / "logs" / "route_guide" / "v2_waypoints.png"), 1)
        return meta, route, walkable, guide

    def test_route_rebuild_has_d006_config_switches(self):
        self.assertIn("include_right_half", getattr(config, "MASTER_MAP", {}))
        self.assertIn("snap_to_walkable", getattr(config, "MASTER_MAP", {}))
        self.assertIn("min_clearance_px", getattr(config, "MASTER_MAP", {}))

    def test_red_route_extraction_covers_right_half(self):
        from tools.annotate_master_map import extract_red_route
        _meta, _route, _walkable, guide = self.assets()
        points = extract_red_route(guide)
        self.assertGreater(len(points), 40)
        self.assertLess(min(p[0] for p in points), 1080)
        self.assertGreater(max(p[0] for p in points), 1370)
        self.assertLess(min(p[1] for p in points), 330)
        self.assertGreater(max(p[1] for p in points), 800)

    def test_annotation_has_real_entry_complete_loop_and_clear_nodes(self):
        from tools.annotate_master_map import extract_red_route
        meta, route, walkable, guide = self.assets()
        right = extract_red_route(guide)
        result = build_annotation(meta, route, walkable=walkable, right_route=right)
        nodes = {n["id"]: n for n in result["nodes"]}
        self.assertEqual(nodes["route_start"]["source_xy"], [1068.0, 746.0])
        self.assertGreaterEqual(sum(n["kind"] == "random_chest_room" for n in result["nodes"]), 2)
        self.assertGreaterEqual(sum(n["kind"] == "door" for n in result["nodes"]), 4)
        self.assertGreater(len(result["route"]["waypoints"]), 180)
        self.assertGreater(max(p["source_xy"][0] for p in result["route"]["waypoints"]), 1370)
        distance = cv2.distanceTransform((walkable > 0).astype(np.uint8), cv2.DIST_L2, 5)
        for point in result["nodes"] + result["route"]["waypoints"]:
            x, y = np.rint(point["canvas_xy"]).astype(int)
            self.assertGreaterEqual(float(distance[y, x]), 6.0,
                                    f"{point.get('id', point.get('index'))} 不在净空地板")
        self.assert_route_inside_walkable(self, result, walkable)

    def test_d006_left_only_route_stays_inside_walkable(self):
        meta, route, walkable, _guide = self.assets()
        result = build_annotation(meta, route, walkable=walkable, right_route=None)
        self.assertTrue(result["route"]["d006"]["include_right_half"] is False)
        # D006 旧左半本身是同走廊往返采样，不能伪装成无重叠单圈；
        # 仍强制 0 穿墙/0 画布外，并明确标记不支持 simple_closed_loop。
        self.assert_route_inside_walkable(self, result, walkable, require_simple=False)


if __name__ == "__main__":
    unittest.main()
