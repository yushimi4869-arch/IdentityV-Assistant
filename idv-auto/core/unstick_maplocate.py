# -*- coding: utf-8 -*-
"""脱困用：**开图找最开阔的方向**（主人 2026-10-04 拍板"脱困加地图定位"）。

━━ 为什么（真机 `_q3` 实锤）━━
角色进楼后落在**死角**（四周被墙包住），盲试脱困全废：
  平移(d/a/s) ❌ ｜ +转身60° ❌ ｜ +转身180° ❌ ｜ +w+space 走+跳 ❌（**跳不过墙**）
⇒ 盲试出不去，得"**看**" —— 用地图判断哪边开阔，朝那边走。

⚠️ 主人红线：「**打开地图时不能移动视角**」⇒ 本模块**开图只看不动**、看完就关图再走。
⚠️ 只读：不发任何移动键（`open_map`/`close_map` 属于开/关图，不是移动）。
"""
from __future__ import annotations

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

#: 自由行程低于它就认为「这个方向也窄」（px）
MIN_CLEAR_PX = 40.0

def find_open_direction(ctx, act, log=None, min_clear=MIN_CLEAR_PX,
                        vec_w=None, vec_d=None):
    """**开图找最开阔方向** → `(键列表, note)` 或 `None`（没找到/出错）。

    流程（**开图只看不动**，遵守主人红线「打开地图时不能移动视角」）：
        ① 开图 → ② 读玩家位置 + 可走面掩码 → ③ `free_rays` 量 24 方向自由行程
        → ④ 取最开阔方向 → ⑤ **关图** → ⑥ 返回该方向的按键

    ⚠️ 只读 + 开/关图，**不发任何移动键** —— 走位交给调用方（脱困试步）。
    ⚠️ 出错（开图失败/读不到玩家）⇒ 返回 `None`，调用方走原"盲试"路径（不硬走）。
    """
    from core import nav as _nav
    from core import indoormap as _imap

    def _say(m):
        if log:
            log(m)

    try:
        if not _nav.open_map(ctx, act, log=log):
            _say("[脱困] 开图失败 ⇒ 不用地图定位，走原盲试")
            return None
        frame = getattr(ctx, "frame", None)
        mask, origin = _imap.walkable(frame)
        if mask is None:
            _say("[脱困] 可走面识别不出 ⇒ 走原盲试")
            return None
        from core.hud import MapReader
        d = MapReader().read(frame) or {}
        pl = d.get("player") or {}
        pc = pl.get("center")
        if not pc:
            _say("[脱困] 读不到玩家标记 ⇒ 走原盲试")
            return None
        # 屏幕坐标 → mask 坐标（同 `core/indoor_route.py` 的口径）
        pt = (float(pc[0]) - float(origin[0]), float(pc[1]) - float(origin[1]))
        rays = _imap.free_rays(mask, pt)
        best = best_open_ray(rays, min_clear=min_clear)
        if best is None:
            _say("[脱困] 周围都窄（自由行程 < %.0fpx）⇒ 走原盲试" % min_clear)
            return None
        deg, dist = best
        dx, dy = ray_to_unit(deg)
        keys, note = unit_to_keys(dx, dy, vec_w=vec_w, vec_d=vec_d)
        _say("[脱困] **地图定位**：最开阔方向 %.0f°（自由行程 %.0fpx）⇒ 按 %s（%s）"
             % (deg, dist, "+".join(keys), note))
        # ★★★ 2026-10-04：**把自由行程 `dist` 带回调用方** ★★★
        #   原先只返回 `(keys, note)`，调用方只能用固定 `calib_unstick_hold_sec=0.35s`
        #   ⇒ 知道要走 140px 却只走 21.6px（**15%**）⇒ 挪不出死角、标定又撞墙。
        #   ⇒ 让调用方按 `dist` 定走位时长（见 `IndoorRoute._calib_unstick_pulse`）。
        #   ⚠️ 返回**三元组**；调用方兼容旧二元组（回退口，见那边的 `len(_loc)` 分支）。
        return (keys, note, float(dist))
    except Exception as e:                                  # noqa: BLE001
        _say("[脱困] 地图定位异常（走原盲试）：%s" % e)
        return None
    finally:
        # ★ 无论成败都**关图**（别把地图留着，影响后续标定读数）
        try:
            _nav.close_map(ctx, act, log=log)
        except Exception:                                  # noqa: BLE001
            pass




def best_open_ray(rays, min_clear=MIN_CLEAR_PX):
    """从 `free_rays` 的结果里挑**最开阔**的方向（纯函数，钉子测它）。

    `rays` = `[(角度°, 可走px), ...]`；返回 `(角度°, 可走px)` 或 `None`（都太窄）。
    """
    if not rays:
        return None
    best = max(rays, key=lambda t: t[1])
    if best[1] < float(min_clear):
        return None
    return best


def ray_to_unit(deg):
    """角度 → 单位向量（屏幕坐标，0°=右、顺时针、y 向下）。纯函数。"""
    rad = math.radians(float(deg))
    return (math.cos(rad), math.sin(rad))


def unit_to_keys(dx, dy, vec_w=None, vec_d=None):
    """单位向量 → 按键组合（WASD）。

    ⚠️ **有标定向量就用它**（准确）；没有就退回**固定映射**（估算，记日志说明）。
       因为脱困发生在**标定失败**时，往往没有向量 —— 此时固定映射是唯一选择。
    返回 `(键列表, note)`。
    """
    if vec_w is not None and vec_d is not None:
        try:
            from core.node_nav import plan_escape
            ks, why = plan_escape(vec_w, vec_d, (float(dx), float(dy)))
            if ks:
                return (ks, "按标定向量：%s" % why)
        except Exception as e:                              # noqa: BLE001
            pass
    # 固定映射（估算）：角度 → 8 方向键
    a = math.degrees(math.atan2(float(dy), float(dx))) % 360.0
    f = 0 if abs(math.cos(math.radians(a))) > 0.9 else (1 if math.sin(math.radians(a)) < 0 else -1)
    s = 0 if abs(math.sin(math.radians(a))) > 0.9 else (1 if math.cos(math.radians(a)) > 0 else -1)
    keys = []
    if f > 0:
        keys.append("w")
    elif f < 0:
        keys.append("s")
    if s > 0:
        keys.append("d")
    elif s < 0:
        keys.append("a")
    return (keys or ["w"], "固定映射估算（无标定向量）角度=%.0f°" % a)
