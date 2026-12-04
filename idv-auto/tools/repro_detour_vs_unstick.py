# -*- coding: utf-8 -*-
"""微复现：完全按生产路径构建 IndoorRoute，喂"卡住"拍，看哪个分支触发。

背景：`logs/_p4.stdout.log`（03:21 进程）里 `绕障不跳点` 触发 44 次，
而 config.INDOOR_ROUTE['detour_on']=False —— 矛盾。本脚本复现决策路径。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import types

import config
from core import indoor_route as ir_mod
from core.indoor_route import IndoorRoute
from core.node_nav import MapWalker

r = IndoorRoute(cfg=config.INDOOR_ROUTE, log=lambda m: print("  LOG:", m))
print("route.detour_on =", r.detour_on, "| unstick_on =", r.unstick_on)
print("route.calib_min_vec_px =", r.calib_min_vec_px)
r._map_open = True
r._calib_done = True          # ★ 跳过标定（生产里标定已完成/已放弃）
r.idx = 0
walker = MapWalker(log=lambda m: None)
walker.set_vectors((37.0, -5.0), (5.0, 37.0))

moves = []
# ★ 用真机全览帧（frame=None 会让 walkable 判"全不可走"，走不到卡住分支）
import glob
import cv2
from core import capture as _cap
_fs = sorted(glob.glob("logs/_p2_frames/*.png"))
_frame = _cap.imread_true(_fs[60]) if _fs else None
print("frame:", None if _frame is None else _frame.shape)
ctx = types.SimpleNamespace(
    motion=types.SimpleNamespace(move=lambda **k: moves.append(k)),
    frame=_frame,
    inp=types.SimpleNamespace(tap=lambda x, y: None, key_tap=lambda *a: None),
    grab=lambda: None,
    perceive=lambda: {"guide": None, "radar": {}},
    log=lambda m: print("  LOG:", m),
    entry_walker=walker,
    _route_held={"a"})

# 喂一个"卡住"拍：dwell 12s、零位移 5 拍、冻结 2.4s
r._pos_hist = [(1001, 754)] * 4
r._no_move = 5
r._frozen_t0 = 100.0
r._wp_t0 = 88.0


class _R:
    def read(self, img=None):
        return {"found": True, "score": 0.99, "view": "fullview",
                "player": {"center": (1001, 754), "box": (0, 0, 2, 2), "area": 500},
                "heading": None, "chests": [], "rooms": []}


# 生产读数器注入路径：_nav._READER
from core import nav as _nav
_nav._READER = _R()
try:
    out = r.tick(ctx, now=100.0 + 3.0, act=lambda c, l, rd, fn, *a: fn(*a))
finally:
    if hasattr(_nav, "_READER"):
        del _nav._READER
print("tick 返回:", out)
print("moves:", moves)
print("detour_target:", r._detour_target)
