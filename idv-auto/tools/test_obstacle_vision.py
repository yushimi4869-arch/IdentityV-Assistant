# -*- coding: utf-8 -*-
"""201209 三层避障升级 Batch 1：`core/obstacle_vision.py` 单元测试。

覆盖：
* 无效/None 帧守卫（打分 + 光流）；
* 合成场景：贴脸纯色墙、正中立柱、左侧斜纹地板 vs 右侧竖条墙；
* 可插拔 `FreeSpaceEstimator` 注入；
* 光流步进：静止帧 `moved=False`、>=4px 平移 `moved=True`；
* `yaw_delta_deg` 正交模型符号（E→S +90、NW→SW ~-90、反向 180、零向量 0）；
* 真实 `MapGraph.load()` 在 `(441, 285)` 的逃生方向（135°~225°）；
* 真实 3D 帧回归（文件缺失自动 skip）。
"""
import math
import os
import sys
import unittest

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import obstacle_vision as ov  # noqa: E402

SNAP_Q_LOOT = os.path.join(
    ROOT, "logs", "live_snaps_20261202_201209", "201551_012_tick_Q_LOOT.jpg")
SNAP_DOOR_OPEN = os.path.join(
    ROOT, "logs", "live_snaps_20261202_184617", "185221_034_tick_DOOR_OPEN.jpg")

INVALID_FREE_SPACE = {
    "valid": False,
    "sectors": [],
    "center_score": 0.0,
    "center_blocked": False,
    "best_idx": 2,
    "best_score": 0.0,
    "best_turn_deg": 0.0,
    "ranked_turns": [],
    "reason": "invalid_frame",
}
INVALID_STEP = {
    "valid": False,
    "moved": False,
    "flow_mag": 0.0,
    "floor_flow_y": 0.0,
    "diff_frac": 0.0,
}


# ---------------------------------------------------------------- 合成帧工具
def _diag_floor_frame():
    """下半屏 45° 斜纹"地板"，上半屏纯色"墙"。"""
    yy, xx = np.mgrid[0:180, 0:320]
    img = np.full((180, 320, 3), 80, np.uint8)
    stripes = (((xx + yy) % 16) < 8) & (yy >= 50)
    img[stripes] = 160
    return img


def _center_pillar_frame():
    """斜纹地板 + 正中 x132..190 竖条立柱 + 右侧 x244..300 竖条墙柜。"""
    yy, xx = np.mgrid[0:180, 0:320]
    img = _diag_floor_frame()
    pillar = (xx >= 132) & (xx < 190)
    stripes = (xx % 12) < 6
    img[pillar & stripes] = 175
    img[pillar & ~stripes] = 65
    right = (xx >= 244) & (xx < 300)
    rstripes = (xx % 10) < 5
    img[right & rstripes] = 150
    img[right & ~rstripes] = 60
    return img


def _left_floor_right_wall_frame():
    """左侧开阔斜纹地板，正中左半墙板（x132..160），右侧竖条墙（x244..300）。"""
    yy, xx = np.mgrid[0:180, 0:320]
    img = _diag_floor_frame()
    mid_wall = (xx >= 132) & (xx < 160)
    mstripes = (xx % 10) < 5
    img[mid_wall & mstripes] = 150
    img[mid_wall & ~mstripes] = 70
    right = (xx >= 244) & (xx < 300)
    rstripes = (xx % 10) < 5
    img[right & rstripes] = 150
    img[right & ~rstripes] = 60
    return img


def _noise_frame(seed=0, size=(180, 320)):
    rng = np.random.RandomState(seed)
    return rng.randint(30, 220, (size[0], size[1], 3), dtype=np.uint8)


class _FixedEstimator(ov.FreeSpaceEstimator):
    """自定义插件：固定输出，验证注入是否生效。"""

    def __init__(self):
        self.calls = 0

    def _analyze_gray(self, gray, *, center_blocked_th, sector_margin):
        self.calls += 1
        sectors = [0.10, 0.20, 0.90, 0.30, 0.40]
        return {
            "valid": True,
            "sectors": list(sectors),
            "center_score": sectors[2],
            "center_blocked": False,
            "best_idx": 2,
            "best_score": sectors[2],
            "best_turn_deg": 0.0,
            "ranked_turns": sorted(
                zip(ov.SECTOR_ANGLES_DEG, sectors), key=lambda it: it[1],
                reverse=True),
            "details": [],
            "reason": "custom",
        }


class TestObstacleVision(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(ov.SECTOR_ANGLES_DEG, (-36.0, -18.0, 0.0, 18.0, 36.0))
        self.assertEqual(ov.DEFAULT_FRAME_SIZE, (320, 180))
        self.assertEqual(ov.DEFAULT_FLOW_SIZE, (160, 90))

    def test_analyze_free_space_rejects_none(self):
        self.assertEqual(ov.analyze_free_space(None), INVALID_FREE_SPACE)

    def test_analyze_free_space_rejects_bad_frames(self):
        bad_frames = (
            np.zeros((180, 320), dtype=np.uint8),          # 非 3 通道（2D）
            np.zeros((180, 320, 4), dtype=np.uint8),       # 4 通道
            np.zeros((39, 80, 3), dtype=np.uint8),         # 高 < 40
            np.zeros((40, 59, 3), dtype=np.uint8),         # 宽 < 60
            "not-a-frame",
        )
        for frame in bad_frames:
            with self.subTest(frame=type(frame).__name__):
                self.assertEqual(ov.analyze_free_space(frame), INVALID_FREE_SPACE)

    def test_measure_step_motion_rejects_invalid(self):
        good = _noise_frame()
        self.assertEqual(ov.measure_step_motion(None, good), INVALID_STEP)
        self.assertEqual(ov.measure_step_motion(good, None), INVALID_STEP)
        self.assertEqual(
            ov.measure_step_motion(np.zeros((180, 320), np.uint8), good),
            INVALID_STEP)
        self.assertEqual(
            ov.measure_step_motion(good, np.zeros((90, 160, 3), np.uint8)),
            INVALID_STEP)
        self.assertEqual(ov.measure_step_motion(good, "not-a-frame"), INVALID_STEP)

    def test_flush_solid_wall_blocks_center(self):
        res = ov.analyze_free_space(np.full((180, 320, 3), 128, np.uint8))
        self.assertTrue(res["valid"])
        self.assertEqual(len(res["sectors"]), 5)
        self.assertLess(res["sectors"][2], 0.34)
        self.assertLessEqual(res["sectors"][2], 0.10)  # 纯色墙只剩平坦惩罚
        self.assertTrue(res["center_blocked"])

    def test_center_pillar_blocks_center(self):
        res = ov.analyze_free_space(_center_pillar_frame())
        self.assertTrue(res["valid"])
        self.assertLess(res["sectors"][2], 0.34)
        self.assertTrue(res["center_blocked"])
        # 开阔的左/右扇区分数应显著高于正中
        self.assertGreater(max(res["sectors"][0], res["sectors"][1]),
                           res["sectors"][2] + 0.5)

    def test_left_diag_floor_beats_right_wall_and_turns_left(self):
        res = ov.analyze_free_space(_left_floor_right_wall_frame())
        self.assertTrue(res["valid"])
        self.assertGreater(res["sectors"][0], res["sectors"][4] + 0.5)
        self.assertEqual(res["best_idx"], 0)
        self.assertTrue(res["center_blocked"])
        self.assertAlmostEqual(res["best_turn_deg"], -36.0, places=6)
        self.assertEqual(res["ranked_turns"][0][0], -36.0)

    def test_pluggable_estimator_injection(self):
        frame = _diag_floor_frame()
        estimator = _FixedEstimator()
        res = ov.analyze_free_space(frame, estimator=estimator)
        self.assertEqual(estimator.calls, 1)
        self.assertEqual(res["sectors"], [0.10, 0.20, 0.90, 0.30, 0.40])
        self.assertEqual(res["reason"], "custom")
        # 与默认实现明显不同，证明确实走了注入路径
        default_res = ov.analyze_free_space(frame)
        self.assertGreater(default_res["sectors"][0], 0.5)
        # 无效帧仍由基类守卫拦截，不会调用插件
        self.assertEqual(
            ov.analyze_free_space(None, estimator=estimator), INVALID_FREE_SPACE)
        self.assertEqual(estimator.calls, 1)

    def test_step_motion_static_false_and_shift_true(self):
        base = _noise_frame(seed=7)
        static = ov.measure_step_motion(base, base.copy())
        self.assertTrue(static["valid"])
        self.assertFalse(static["moved"])
        self.assertLess(static["flow_mag"], 0.05)
        self.assertEqual(static["diff_frac"], 0.0)

        for dx, dy in ((4, 0), (6, 3), (-5, 0)):
            with self.subTest(dx=dx, dy=dy):
                mat = np.float32([[1, 0, dx], [0, 1, dy]])
                shifted = cv2.warpAffine(
                    base, mat, (320, 180), borderMode=cv2.BORDER_REFLECT)
                res = ov.measure_step_motion(base, shifted)
                self.assertTrue(res["valid"])
                self.assertTrue(res["moved"])
                self.assertGreaterEqual(res["flow_mag"], 1.2)
                self.assertGreaterEqual(res["diff_frac"], 0.04)
                self.assertIsInstance(res["floor_flow_y"], float)

    def test_yaw_delta_deg_signs_and_orthogonal_model(self):
        # E(1,0) → S(0,1)：顺时针右转 +90°
        self.assertAlmostEqual(ov.yaw_delta_deg((1, 0), (0, 1)), 90.0, places=6)
        # NW(-16.8,-16.5) → SW(-1,1)：约 -90°（左转）
        self.assertAlmostEqual(ov.yaw_delta_deg((-16.8, -16.5), (-1, 1)),
                               -90.0, delta=1.0)
        # 反向约 180°（范围 (-180, 180]，返回 +180）
        self.assertAlmostEqual(abs(ov.yaw_delta_deg((1, 0), (-1, 0))), 180.0,
                               places=6)
        # 零向量/非法向量 → 0.0
        self.assertEqual(ov.yaw_delta_deg((0, 0), (1, 0)), 0.0)
        self.assertEqual(ov.yaw_delta_deg(None, (1, 0)), 0.0)
        self.assertEqual(ov.yaw_delta_deg((1, 0), (0, 0)), 0.0)
        # 正交模型：right_of(v)=(-vy, vx)，右转 +90 后应恰好指向 right_of(v)
        for vec in ((1, 0), (0, 1), (-1, 0), (0, -1), (3, -4), (-7, 2)):
            right = (-vec[1], vec[0])
            self.assertAlmostEqual(ov.yaw_delta_deg(vec, right), 90.0, delta=1e-6)

    def test_compute_map_open_direction_real_map(self):
        from core.map_graph import MapGraph
        try:
            graph = MapGraph.load()
        except Exception as exc:  # 地图资产缺失时跳过
            self.skipTest("MapGraph.load() 不可用：%s" % (exc,))
        res = ov.compute_map_open_direction(graph, (441, 285))
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["best_deg"], 135.0)
        self.assertLessEqual(res["best_deg"], 225.0)
        self.assertEqual(len(res["ranked_dirs"]), 8)
        self.assertEqual(res["ranked_dirs"][0][0], res["best_deg"])
        self.assertGreater(res["ranked_dirs"][0][1],
                           res["ranked_dirs"][1][1])
        self.assertAlmostEqual(math.hypot(*res["best_vec"]), 1.0, places=6)

    def test_compute_map_open_direction_invalid(self):
        self.assertFalse(ov.compute_map_open_direction(None, (441, 285))["ok"])
        self.assertFalse(ov.compute_map_open_direction(object(), (441, 285))["ok"])
        from core.map_graph import MapGraph
        try:
            graph = MapGraph.load()
        except Exception as exc:
            self.skipTest("MapGraph.load() 不可用：%s" % (exc,))
        for bad_xy in (None, (float("nan"), 10.0), ("x", 3)):
            with self.subTest(xy=bad_xy):
                self.assertFalse(
                    ov.compute_map_open_direction(graph, bad_xy)["ok"])

    def test_real_q_loot_left_floor_above_right_wall(self):
        if not os.path.exists(SNAP_Q_LOOT):
            self.skipTest("真实帧缺失：%s" % SNAP_Q_LOOT)
        frame = cv2.imread(SNAP_Q_LOOT)
        self.assertIsNotNone(frame)
        res = ov.analyze_free_space(frame)
        self.assertTrue(res["valid"])
        left = min(res["sectors"][0], res["sectors"][1])
        right = max(res["sectors"][3], res["sectors"][4])
        self.assertGreater(left, right)

    def test_real_door_open_center_pillar_blocked(self):
        if not os.path.exists(SNAP_DOOR_OPEN):
            self.skipTest("真实帧缺失：%s" % SNAP_DOOR_OPEN)
        frame = cv2.imread(SNAP_DOOR_OPEN)
        self.assertIsNotNone(frame)
        res = ov.analyze_free_space(frame)
        self.assertTrue(res["valid"])
        self.assertLess(res["center_score"], 0.34)
        self.assertTrue(res["center_blocked"])


class DetectLowObstacleTests(unittest.TestCase):
    """b36 P0-1：低矮障碍（桌椅/沙发/矮柜）纯 OpenCV 视觉判别回归测试。"""

    def test_detect_low_obstacle_hits_lower_furniture_with_open_upper(self):
        frame = np.zeros((180, 320, 3), dtype=np.uint8)
        for yy in range(180):
            frame[yy, :, :] = int(55 + (yy / 180.0) * 60)
        for k in range(-100, 400, 28):
            cv2.line(frame, (k, 20), (k + 40, 88), (145, 145, 145), 1)
        cv2.rectangle(frame, (50, 112), (270, 165), (70, 55, 45), -1)
        for yy in (112, 116, 128, 142, 156):
            cv2.line(frame, (50, yy), (270, yy), (210, 195, 180), 2)
        res = ov.detect_low_obstacle(frame)
        self.assertTrue(res["valid"])
        self.assertTrue(res["is_low_obstacle"], res)
        self.assertGreaterEqual(res["lower_blocked"], 0.42)
        self.assertGreaterEqual(res["upper_open"], 0.38)

    def test_detect_low_obstacle_rejects_solid_wall_and_tall_bars(self):
        solid = np.full((180, 320, 3), 90, dtype=np.uint8)
        r_solid = ov.detect_low_obstacle(solid)
        self.assertTrue(r_solid["valid"])
        self.assertFalse(r_solid["is_low_obstacle"], r_solid)

        tall = np.full((180, 320, 3), 80, dtype=np.uint8)
        for xx in range(20, 300, 8):
            cv2.line(tall, (xx, 10), (xx, 170), (220, 220, 220), 2)
        r_tall = ov.detect_low_obstacle(tall)
        self.assertTrue(r_tall["valid"])
        self.assertFalse(r_tall["is_low_obstacle"], r_tall)

    def test_detect_low_obstacle_rejects_uniform_checkerboard_symmetry(self):
        y, x = np.indices((180, 320))
        g = (((x // 14 + y // 10) % 2) * 170 + 40).astype(np.uint8)
        checker = np.dstack([g, g, g])
        res = ov.detect_low_obstacle(checker)
        self.assertTrue(res["valid"])
        self.assertFalse(res["is_low_obstacle"], res)

    def test_detect_low_obstacle_invalid_inputs_fail_closed(self):
        for bad in (None, np.zeros((20, 20, 3), dtype=np.uint8), np.zeros((180, 320), dtype=np.uint8)):
            res = ov.detect_low_obstacle(bad)
            self.assertFalse(res["valid"])
            self.assertFalse(res["is_low_obstacle"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
