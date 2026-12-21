# -*- coding: utf-8 -*-
"""钉子：脱困「地图定位找开阔方向」（`core/unstick_maplocate.py`）。

起因（2026-10-04 用户拍板"脱困加地图定位"）：
  真机 `logs/_q3` frame_00017 —— 角色进楼后落在**死角**（四周被墙包住），
  盲试脱困全废：平移 ❌ ｜+转身60° ❌ ｜+转身180° ❌ ｜+w+space 走+跳 ❌（跳不过墙）
  ⇒ 盲试出不去，得**用地图判断哪边开阔**，朝那边走。

⚠️ 用户红线「打开地图时不能移动视角」⇒ 地图定位**开图只看不动**、看完关图再走。
⚠️ 钉子锁**纯函数语义**（挑最开阔方向 / 角度→向量 / 向量→按键），不锁真机读数。
"""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import unstick_maplocate as um  # noqa: E402


class BestOpenRayTests(unittest.TestCase):
    def test_picks_farthest(self):
        """★ 挑**自由行程最远**的方向（最开阔）。"""
        rays = [(0.0, 10.0), (90.0, 200.0), (180.0, 5.0)]
        self.assertEqual(um.best_open_ray(rays), (90.0, 200.0))

    def test_all_narrow_returns_none(self):
        """★★ 周围都窄 ⇒ 返回 None（调用方走盲试，不硬走）。"""
        rays = [(0.0, 10.0), (90.0, 5.0)]
        self.assertIsNone(um.best_open_ray(rays, min_clear=40.0))

    def test_empty_rays_is_safe(self):
        self.assertIsNone(um.best_open_ray([]))
        self.assertIsNone(um.best_open_ray(None))

    def test_threshold_boundary(self):
        """恰好等于阈值 ⇒ 算开阔（边界语义钉住）。"""
        rays = [(45.0, 40.0)]
        self.assertEqual(um.best_open_ray(rays, min_clear=40.0), (45.0, 40.0))


class RayToUnitTests(unittest.TestCase):
    def test_zero_deg_is_right(self):
        dx, dy = um.ray_to_unit(0.0)
        self.assertAlmostEqual(dx, 1.0, places=6)
        self.assertAlmostEqual(dy, 0.0, places=6)

    def test_ninety_deg_is_down(self):
        """角度顺时针、y 向下 ⇒ 90° = 屏幕下方。"""
        dx, dy = um.ray_to_unit(90.0)
        self.assertAlmostEqual(dx, 0.0, places=6)
        self.assertAlmostEqual(dy, 1.0, places=6)

    def test_unit_length_is_one(self):
        for a in (0.0, 37.0, 90.0, 200.0, 359.0):
            dx, dy = um.ray_to_unit(a)
            self.assertAlmostEqual(math.hypot(dx, dy), 1.0, places=6)


class UnitToKeysTests(unittest.TestCase):
    def test_fixed_mapping_right_is_d(self):
        keys, note = um.unit_to_keys(1.0, 0.0)
        self.assertEqual(keys, ["d"])
        self.assertIn("固定映射", note)

    def test_fixed_mapping_up_is_w(self):
        keys, _ = um.unit_to_keys(0.0, -1.0)
        self.assertEqual(keys, ["w"])

    def test_with_vectors_uses_plan(self):
        """★ 有标定向量 ⇒ 用 `plan_escape`（准确），note 说明来源。"""
        vec_w = (39.0, 6.0)
        vec_d = (-5.0, 39.0)
        keys, note = um.unit_to_keys(0.0, 1.0, vec_w=vec_w, vec_d=vec_d)
        self.assertTrue(keys)
        self.assertIn("标定向量", note)

    def test_never_returns_empty(self):
        keys, _ = um.unit_to_keys(0.0, 0.0)
        self.assertTrue(keys, "按键不许为空（否则脱困白做）")


class ConfigWiringTests(unittest.TestCase):
    """★ 配置**必须被 `__init__` 读到** —— 只改 config、忘了读，就会静默失效。

    起因（2026-10-04 实测）：我给 config 加了 `calib_unstick_maplocate`，
    但**忘了在 `IndoorRoute.__init__` 里读** ⇒ `getattr(self, ..., False)` 恒 False
    ⇒ 脱困一直盲试、地图定位永不触发（真机 `_q4` 日志里一行都没有）。
    """

    def test_maplocate_flag_is_read(self):
        from core.indoor_route import IndoorRoute
        r = IndoorRoute(cfg={"calib_unstick_maplocate": True})
        self.assertTrue(getattr(r, "calib_unstick_maplocate", False),
                        "config 的 calib_unstick_maplocate 没被读到（会静默失效）")

    def test_maplocate_flag_off_is_legacy(self):
        from core.indoor_route import IndoorRoute
        r = IndoorRoute(cfg={"calib_unstick_maplocate": False})
        self.assertFalse(r.calib_unstick_maplocate)


class MapStateSyncTests(unittest.TestCase):
    """★★ 脱困后**必须同步地图状态**（2026-10-04 真机 _q5/_q6 真因）。

    `find_open_direction` 的 finally **关了图**，但 `IndoorRoute._map_open`
    不知道 ⇒ 仍是 True ⇒ `_calib_tick` 以为图开着、**不重新开图**
    ⇒ 读不到玩家标记（真机报「连续读不到玩家」）。
    **是状态同步 bug，不是缓冲不够**（加 1s/3s 缓冲都没用）。
    """

    def test_maplocate_clears_map_open(self):
        """★ 走完地图定位脱困后，`_map_open` 必须为 False（让下一拍重新开图）。"""
        import types
        from core.indoor_route import IndoorRoute

        r = IndoorRoute(cfg={"calib_unstick_maplocate": True,
                             "calib_unstick_hold_sec": 0.0,
                             "calib_unstick_settle_sec": 0.0})
        r._map_open = True          # 假装图开着
        moves = []
        ctx = types.SimpleNamespace(
            inp=types.SimpleNamespace(key_tap=lambda k: None),
            motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
            entry_walker=None)

        # monkey-patch 地图定位为"成功"，走脱困分支
        import core.unstick_maplocate as um
        old = um.find_open_direction
        um.find_open_direction = lambda *a, **k: (["a"], "桩：最开阔方向")
        try:
            r._calib_unstick_pulse(ctx, act=lambda *a, **k: True)
        finally:
            um.find_open_direction = old

        self.assertFalse(r._map_open,
                         "地图定位脱困后必须把 _map_open 置 False（否则标定读不到玩家）")

    def test_find_open_direction_returns_dist(self):
        """★★★ 行为钉子：`find_open_direction` 必须返回**三元组** `(keys, note, dist)`。

        修「脱困只走 15%」的关键一环：原先只返回 `(keys, note)`，调用方拿不到自由行程
        ⇒ 只能用固定 `calib_unstick_hold_sec=0.35s` ⇒ 知道要走 140px 却只走 21.6px。
        """
        import types
        import core.unstick_maplocate as um
        import core.indoormap as imap
        import core.hud as hud
        import core.nav as nmod

        old = (imap.walkable, imap.free_rays, hud.MapReader.read,
               nmod.open_map, nmod.close_map)
        imap.walkable = lambda frame: ("MASK", (100.0, 100.0))
        imap.free_rays = lambda mask, pt: [(180.0, 140.0)]
        hud.MapReader.read = lambda self, frame: {
            "player": {"center": (200.0, 200.0)}, "view": "fullview"}
        nmod.open_map = lambda *a, **k: True
        nmod.close_map = lambda *a, **k: True
        try:
            ctx = types.SimpleNamespace(frame=None)
            loc = um.find_open_direction(ctx, lambda *a, **k: True, log=lambda m: None)
        finally:
            (imap.walkable, imap.free_rays, hud.MapReader.read,
             nmod.open_map, nmod.close_map) = old

        self.assertIsNotNone(loc, "应能定位到最开阔方向")
        self.assertEqual(len(loc), 3,
                         "必须返回三元组 (keys, note, dist)，实际 %r" % (loc,))
        _keys, _note, _dist = loc
        self.assertAlmostEqual(float(_dist), 140.0, places=3,
                               msg="dist 必须是 free_rays 量到的自由行程")
        self.assertTrue(_keys, "必须给出按键")


if __name__ == "__main__":
    unittest.main()
