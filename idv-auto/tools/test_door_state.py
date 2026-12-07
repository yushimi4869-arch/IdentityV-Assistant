# -*- coding: utf-8 -*-
"""core/door_state.read_doors 单测：合成图判据 + 真实样本回归。

真实样本缺失（pngshots 未随仓库分发）时 skipTest，合成用例仍覆盖判据链。
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)          # ⚠️ selftest 用子进程直跑本文件 ⇒ 必须自举（同 test_indoor_route.py）

import cv2
import numpy as np

from core.door_state import read_doors

YELLOW_BGR = (102, 201, 246)   # 门条实测 RGB(246,201,102) → BGR
REAL_CLOSED = os.path.join(
    "pngshots", "regions",
    "黄色竖线代表此出有需要交互才能打开的门-目前状态是直的代表未开启.png")
REAL_OPEN = os.path.join(
    "pngshots", "regions",
    "黄色竖线代表此出有需要交互才能打开的门-目前状态是斜的代表已开启（不推开永远进不去，只需要推开一次就能一直保持开启，注意别打开又关上了）.png")


def _blank():
    return np.zeros((1080, 1920, 3), np.uint8)


def _load(path):
    if not os.path.exists(path):
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


class DoorStateTests(unittest.TestCase):
    def test_empty_frame_returns_empty(self):
        self.assertEqual(read_doors(_blank()), [])

    def test_none_frame_returns_empty(self):
        self.assertEqual(read_doors(None), [])

    def test_closed_vertical_bar(self):
        img = _blank()
        cv2.line(img, (1055, 559), (1055, 595), YELLOW_BGR, 5)   # 竖条 长37
        doors = read_doors(img)
        self.assertEqual(len(doors), 1)
        d = doors[0]
        self.assertFalse(d["open"])                     # 轴对齐 = 直 = 未开启
        self.assertGreater(d["angle"], 72.0)            # ≈90°
        self.assertGreaterEqual(d["elong"], 3.0)

    def test_open_slanted_bar(self):
        img = _blank()
        cv2.line(img, (1148, 604), (1175, 574), YELLOW_BGR, 5)   # ≈45° 斜条
        doors = read_doors(img)
        self.assertEqual(len(doors), 1)
        d = doors[0]
        self.assertTrue(d["open"])                      # 斜 = 已开启
        self.assertLess(d["angle"], 72.0)               # ≈45°

    def test_horizontal_bar_is_closed(self):
        """横墙上的门：关闭时是水平黄条（轴对齐），同样算「直」。"""
        img = _blank()
        cv2.line(img, (900, 500), (937, 500), YELLOW_BGR, 5)
        doors = read_doors(img)
        self.assertEqual(len(doors), 1)
        self.assertFalse(doors[0]["open"])

    def test_player_marker_circle_filtered(self):
        """玩家标记（黄色圆盘，细长度≈1）必须被细长度下限滤掉。"""
        img = _blank()
        cv2.circle(img, (1055, 616), 20, YELLOW_BGR, 10)   # 圆环 面积~1000
        cv2.circle(img, (1300, 400), 10, YELLOW_BGR, -1)   # 实心盘 面积~314（窗内）
        self.assertEqual(read_doors(img), [])

    def test_large_blob_filtered(self):
        """超大黄块（面积>700，如玩家大标记 1215px）不能算门。"""
        img = _blank()
        cv2.circle(img, (1200, 560), 25, YELLOW_BGR, -1)   # 面积 ~1963
        self.assertEqual(read_doors(img), [])

    def test_real_sample_closed(self):
        img = _load(REAL_CLOSED)
        if img is None:
            self.skipTest("真实样本缺失（pngshots 不随仓库分发）")
        doors = read_doors(img)
        self.assertEqual(len(doors), 1, f"应恰好检出1门: {doors}")
        d = doors[0]
        self.assertFalse(d["open"])
        self.assertAlmostEqual(d["xy"][0], 1055, delta=6)
        self.assertAlmostEqual(d["xy"][1], 577, delta=6)

    def test_real_sample_open(self):
        img = _load(REAL_OPEN)
        if img is None:
            self.skipTest("真实样本缺失（pngshots 不随仓库分发）")
        doors = read_doors(img)
        self.assertEqual(len(doors), 1, f"应恰好检出1门: {doors}")
        d = doors[0]
        self.assertTrue(d["open"])
        self.assertAlmostEqual(d["xy"][0], 1161, delta=6)
        self.assertAlmostEqual(d["xy"][1], 589, delta=6)

    def test_waypoint_scale_small_door(self):
        """★★ 2026-10-20（_s25 真因）：路点档门标记 ~10x2px（真帧实测 area=20、
        细长度 5.74）——旧绝对面积窗全部漏检（主动开门 0 触发的根因）。
        scale=玩家面积/1215（路点档 ≈0.081）必须检出，同尺度圆环被细长度滤。"""
        img = _blank()
        cv2.line(img, (996, 671), (996, 680), YELLOW_BGR, 2)     # ≈20px²（真帧实测）
        cv2.circle(img, (951, 694), 6, YELLOW_BGR, 1)            # 路点档玩家环 ≈32px²
        doors = read_doors(img, scale=98.0 / 1215.0)
        self.assertEqual(len(doors), 1, f"路点档应只检出1门: {doors}")
        d = doors[0]
        self.assertFalse(d["open"])
        self.assertAlmostEqual(d["xy"][0], 996, delta=3)
        self.assertAlmostEqual(d["xy"][1], 676, delta=4)

    def test_scale_clamped(self):
        """比例尺护栏：scale 超界夹在 [SCALE_MIN, SCALE_MAX]（防异常面积炸开窗）。
        条尺寸与**夹紧后档位**的门大小匹配（门 ≈ 259×scale）。"""
        small = _blank()
        cv2.line(small, (996, 672), (996, 680), YELLOW_BGR, 1)   # ~11px²（0.04 档）
        self.assertEqual(len(read_doors(small, scale=0.001)), 1)  # 夹到 0.04
        big = _blank()
        cv2.line(big, (1000, 500), (1000, 560), YELLOW_BGR, 7)   # ~589px²（3.0 档）
        self.assertEqual(len(read_doors(big, scale=99.0)), 1)    # 夹到 3.0

    def test_scale_one_matches_legacy(self):
        """缺省 scale=1.0 与旧绝对窗行为一致（样本档校准不被破坏）。"""
        img = _blank()
        cv2.line(img, (1055, 559), (1055, 595), YELLOW_BGR, 5)
        self.assertEqual(read_doors(img), read_doors(img, scale=1.0))


class B22DoorStateRoiAndRelaxTests(unittest.TestCase):
    """★ 2026-12-06 b22（12:49 局真机 · 全 D006 可回退）：
    ① `map_roi=MAP_PANEL_ROI` 只扫大地图面板，排除小地图/左背景黄条假门（坐标原点不变）；
    ② PC 全览缩到最小档（scale<=0.15）的细黄线门偏暗低饱和（S≈80/V≈130），
       `small_scale_relax=True` 补检、False 逐字节旧阈值漏检；
    ③ 大尺度（scale=1.0）不受 `small_scale_relax` 影响；
    ④ 不传新参数 == 旧行为。
    """

    def test_map_roi_excludes_outside_bars_keeps_coordinates(self):
        from core.door_state import MAP_PANEL_ROI
        img = _blank()
        cv2.line(img, (1055, 559), (1055, 595), YELLOW_BGR, 5)   # 面板内真门
        cv2.line(img, (120, 480), (120, 516), YELLOW_BGR, 5)     # 左背景黄条（假门）
        cv2.line(img, (1000, 1040), (1000, 1076), YELLOW_BGR, 5) # 面板下方（假门）
        self.assertEqual(len(read_doors(img)), 3, "无 ROI 时全屏 3 条黄条都被当门")
        inside = read_doors(img, map_roi=MAP_PANEL_ROI)
        self.assertEqual(len(inside), 1, f"ROI 内应只剩真门: {inside}")
        self.assertAlmostEqual(inside[0]["xy"][0], 1055, delta=6)
        self.assertAlmostEqual(inside[0]["xy"][1], 577, delta=6)
        self.assertFalse(inside[0]["open"])

    def test_small_scale_relax_detects_low_saturation_thin_line(self):
        img = _blank()
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        cv2.line(hsv, (996, 670), (996, 683), (25, 80, 130), 2)   # S=80 V=130 细黄线
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        self.assertEqual(read_doors(img, scale=0.08), [],
                         "旧 HSV_LO(S>=100,V>=140) 必须漏检低饱和细黄线")
        relaxed = read_doors(img, scale=0.08, small_scale_relax=True)
        self.assertEqual(len(relaxed), 1, f"小尺度补检应检出: {relaxed}")
        self.assertFalse(relaxed[0]["open"])

    def test_small_scale_relax_ignored_at_large_scale(self):
        img = _blank()
        cv2.line(img, (1055, 559), (1055, 595), YELLOW_BGR, 5)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        cv2.line(hsv, (900, 500), (900, 513), (25, 80, 130), 2)   # 低饱和细线
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        legacy = read_doors(img, scale=1.0)
        relaxed = read_doors(img, scale=1.0, small_scale_relax=True)
        self.assertEqual(relaxed, legacy, "scale=1.0 不得因 relax 改变阈值/结果")
        self.assertEqual(len(legacy), 1, "只有高饱和真门在面积窗内")

    def test_default_args_equal_legacy(self):
        img = _blank()
        cv2.line(img, (1055, 559), (1055, 595), YELLOW_BGR, 5)
        cv2.line(img, (1148, 604), (1175, 574), YELLOW_BGR, 5)
        self.assertEqual(read_doors(img),
                         read_doors(img, scale=1.0, map_roi=None,
                                    small_scale_relax=False),
                         "缺省参数必须与旧 read_doors 完全一致")


if __name__ == "__main__":
    unittest.main()
