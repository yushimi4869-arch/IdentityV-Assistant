"""Step 4（P3）主图**干净掩码** A* 规划器（`core/map_graph.py`）。

单一真值源（严禁混用其它掩码）：
  · `maps/emo_novice/f1_walkable.png`（622×577，单连通域 117,167 px）
  · `maps/emo_novice/f1_nodes.json`（17 节点，全部落在连通域 1）
  ⚠️ **禁止**读取 `f1_coverage.png`、`f1_master.png` 的平均烘图，或
     `core/indoormap.py::walkable()` —— 那三者都把面板中央空雾当成地板
     （MEMORY §3.3 已证伪，旧 A* 会直接穿雾）。

设计要点（与 `GlobalNavigator` 的分工）：
  · 本模块**只做静态几何**：网格化、净空距离变换、8 邻域 A*、拉直 + 重采样。
  · **不做**任何走位、不读帧、不 sleep —— 单步决策在 `core/node_nav.GlobalNavigator`。
  · 走廊居中 = **软惩罚**（离墙越近代价越高），不是硬约束：
    窄门（`door_mid_w` 净空 6.0 px、`exit` 6.2 px）必须仍然可通行。
  · 对角移动**禁止切墙角**：`(dx,dy)` 两个正交邻格都必须可走且不被动态障碍占用。

接口（测试可直接传内存 `np.ndarray` 掩码，不必落盘）：
  `MapGraph(walkable_mask, nodes=None, *, grid_px=4, ...)`
  `MapGraph.load(maps_root=None, floor="f1", cfg=None)`
  `snap_to_walkable(xy, max_radius_px=None, blocked_zones=None) -> (gx, gy) | None`
  `line_of_sight(p0, p1, *, min_clearance_px=None, blocked_zones=None) -> bool`
  `verify_path_clear(waypoints, *, ...) -> dict`
  `plan(start_xy, goal_xy, *, ...) -> dict`
  `plan_to_node(start_xy, node_id, *, ...) -> dict`
  `plan_tour(start_xy, target_ids, *, return_to=None, ...) -> dict`

D006：参数全部来自 `config.GLOBAL_ROUTE`（`enabled=False` 为总闸，Step 4 阶段不接线），
       `clearance_weight=0.0` 回退纯最短路。
"""
import heapq
import json
import math
import time
from pathlib import Path

import cv2
import numpy as np

import config

_DEFAULT_MAPS_ROOT = Path(__file__).resolve().parents[1] / "maps" / "emo_novice"

# 8 邻域：(dx, dy, 是否对角)。顺序固定，便于 A* 复现。
_NEIGHBORS8 = (
    (1, 0, False), (-1, 0, False), (0, 1, False), (0, -1, False),
    (1, 1, True), (1, -1, True), (-1, 1, True), (-1, -1, True),
)
_LOS_STEP_PX = 0.75          # 线段采样步长（≤1.0 px，任务单硬要求）
_EPS = 1e-9


def _as_xy(value):
    """把 `(x, y)` / `[x, y]` / `{"x":..,"y":..}` 归一成浮点二元组；非法返回 None。"""
    if value is None:
        return None
    if isinstance(value, dict):
        value = (value.get("x"), value.get("y"))
    try:
        x, y = float(value[0]), float(value[1])
    except (TypeError, IndexError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return x, y


def _zone_fields(zone):
    """动态圆区 `(bx, by, br[, weight])` / dict → `(x, y, r, weight)`；非法返回 None。"""
    if zone is None:
        return None
    if isinstance(zone, dict):
        x = zone.get("x", zone.get("bx"))
        y = zone.get("y", zone.get("by"))
        r = zone.get("r", zone.get("radius", zone.get("br")))
        w = zone.get("weight", zone.get("penalty", 1.0))
    else:
        try:
            x, y, r = zone[0], zone[1], zone[2]
            w = zone[3] if len(zone) > 3 else 1.0
        except (TypeError, IndexError):
            return None
    try:
        x, y, r, w = float(x), float(y), float(r), float(w)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x, y, r, w)) or r <= 0:
        return None
    return x, y, r, w


def _normalize_zones(zones):
    out = []
    for zone in (zones or ()):
        fields = _zone_fields(zone)
        if fields is not None:
            out.append(fields)
    return out


class MapGraph:
    """干净掩码 + 净空距离场 + 4px 网格 A*。

    ⚠️ 网格**只决定搜索粒度**，最终路点仍是全分辨率像素坐标：
       格心 `(min(gx*grid+grid//2, W-1), min(gy*grid+grid//2, H-1))`，
       可走判据 `clearance[py, px] >= min_clearance_px`。
       `door_mid_w=(239,379)` 净空 6.0 px 恰好卡在 4px 格边界附近 ——
       **必须靠 `snap_to_walkable()` 吸附到相邻可走格**，否则 16/17。
    """

    def __init__(self, walkable_mask, nodes=None, *, grid_px=4,
                 min_clearance_px=3.0, smooth_clearance_px=8.0,
                 preferred_clearance_px=14.0,
                 clearance_weight=1.5, max_waypoint_spacing_px=36.0,
                 snap_radius_px=24.0, meta=None, static_block_rects=(),
                 static_clear_rects=()):
        mask = np.asarray(walkable_mask)
        if mask.ndim == 3:
            mask = mask[..., 0]
        if mask.ndim != 2:
            raise ValueError("walkable_mask 必须是二维掩码，收到 shape=%r" % (mask.shape,))
        # ★ 2026-12-04 fix_140751（D006 可回退）：静态**清除带**（掩码置可走）。
        #   `f1_walkable.png` 把红0 出口深色图标 (275..291, 553..573) 误判不可走，
        #   exit 节点被挤到偏东 (296,562)。这里在 distanceTransform **之前**把矩形内
        #   像素置 1，恢复红毯净空（A* 与碰撞滑移同源）；仅在内存掩码叠加，不改资产。
        #   优先级：先清除、后阻挡 ⇒ 同一像素被两者覆盖时**阻挡带胜出**（保持旧钉子）。
        #   元素 = (x1,y1,x2,y2) 画布像素闭区间；默认 () = 旧行为一字节不变。
        if static_clear_rects:
            mask = mask.copy()
            h0, w0 = mask.shape
            for rect in static_clear_rects:
                try:
                    x1, y1, x2, y2 = (int(v) for v in rect)
                except (TypeError, ValueError):
                    continue
                xa, xb = max(0, min(x1, x2)), min(w0 - 1, max(x1, x2))
                ya, yb = max(0, min(y1, y2)), min(h0 - 1, max(y1, y2))
                if xa <= xb and ya <= yb:
                    mask[ya:yb + 1, xa:xb + 1] = True
        # ★ 2026-11-30 agent-6（改动A · D006 可回退）：静态不可走带。
        #   绿7 栏杆处 A* 反复把路点落在 y≈357/358，玩家直顶物理栏杆过不去；
        #   f1_walkable.png 把该带判可走（config 已记「场景栏杆地图不画」），掩码
        #   未表达物理栏杆/楼层高差。这里在 distanceTransform **之前**把矩形内像素
        #   置 0，使净空同步生效（A* 与碰撞滑移都看不到这条带）。
        #   元素 = (x1,y1,x2,y2) 画布像素闭区间；默认 () = 旧行为一字节不变。
        #   不改共享资产 f1_walkable.png / f1_nodes.json，只在内存掩码上叠加。
        if static_block_rects:
            mask = mask.copy()
            h0, w0 = mask.shape
            for rect in static_block_rects:
                try:
                    x1, y1, x2, y2 = (int(v) for v in rect)
                except (TypeError, ValueError):
                    continue
                xa, xb = max(0, min(x1, x2)), min(w0 - 1, max(x1, x2))
                ya, yb = max(0, min(y1, y2)), min(h0 - 1, max(y1, y2))
                if xa <= xb and ya <= yb:
                    mask[ya:yb + 1, xa:xb + 1] = 0
        self.walkable = mask > 0
        self.height, self.width = int(self.walkable.shape[0]), int(self.walkable.shape[1])
        self.grid_px = max(1, int(grid_px))
        self.min_clearance_px = float(min_clearance_px)
        self.smooth_clearance_px = float(smooth_clearance_px)
        self.preferred_clearance_px = float(preferred_clearance_px)
        self.clearance_weight = float(clearance_weight)
        self.max_waypoint_spacing_px = float(max_waypoint_spacing_px)
        self.snap_radius_px = float(snap_radius_px)
        self.meta = dict(meta or {})

        # 欧氏距离变换：每个可走像素到最近墙面/黑区的距离（px）。
        self.clearance = cv2.distanceTransform(
            self.walkable.astype(np.uint8), cv2.DIST_L2, 5).astype(np.float32)

        # 网格：gh/gw 取 ceil，保证地图右下边角也被覆盖（格心钳到 W-1/H-1）。
        self.grid_h = int(math.ceil(self.height / float(self.grid_px)))
        self.grid_w = int(math.ceil(self.width / float(self.grid_px)))
        gx = np.arange(self.grid_w, dtype=np.int32)
        gy = np.arange(self.grid_h, dtype=np.int32)
        px = np.minimum(gx * self.grid_px + self.grid_px // 2, self.width - 1)
        py = np.minimum(gy * self.grid_px + self.grid_px // 2, self.height - 1)
        self.cell_px = np.broadcast_to(px[None, :], (self.grid_h, self.grid_w)).copy()
        self.cell_py = np.broadcast_to(py[:, None], (self.grid_h, self.grid_w)).copy()
        # 全分辨率净空在格心处的采样值（A* 的走廊居中代价直接用这张表）。
        self.grid_clearance = self.clearance[self.cell_py, self.cell_px]
        self.grid_walkable = self.grid_clearance >= self.min_clearance_px

        # 扁平视图：A* 用一维索引 + Python list（比 numpy 标量索引快一倍以上）。
        self._walk_flat = self.grid_walkable.ravel()
        self._clr_flat = self.grid_clearance.ravel().astype(np.float64)
        self._cpx_flat = self.cell_px.ravel().astype(np.float64)
        self._cpy_flat = self.cell_py.ravel().astype(np.float64)
        self._walk_bytes = self._walk_flat.astype(np.uint8).tobytes()
        self._clr_list = self._clr_flat.tolist()
        self._cpx_list = self._cpx_flat.tolist()
        self._cpy_list = self._cpy_flat.tolist()
        ratio = np.maximum(0.0, (max(1.0, self.preferred_clearance_px)
                                 - self._clr_flat) / max(1.0, self.preferred_clearance_px))
        self._ratio2_list = (ratio * ratio).tolist()
        self._mul_cache = {}
        # 8 邻域描述符：(dx, dy, 扁平索引偏移, 是否对角, 步长 px)
        orth = float(self.grid_px)
        diag = float(self.grid_px) * math.sqrt(2.0)
        self._neighbors = tuple(
            (dx, dy, dy * self.grid_w + dx, diagonal, diag if diagonal else orth)
            for dx, dy, diagonal in _NEIGHBORS8)

        self.nodes = []
        self.nodes_by_id = {}
        for node in (nodes or ()):
            item = dict(node)
            xy = _as_xy(item.get("canvas_xy", item.get("xy")))
            if xy is not None:
                item["xy"] = xy
            node_id = item.get("id")
            if node_id:
                self.nodes_by_id[node_id] = item
            self.nodes.append(item)

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, maps_root=None, floor="f1", cfg=None):
        root = Path(maps_root) if maps_root is not None else _DEFAULT_MAPS_ROOT
        walk_path = root / ("%s_walkable.png" % floor)
        nodes_path = root / ("%s_nodes.json" % floor)
        gray = cv2.imread(str(walk_path), cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise FileNotFoundError("找不到/读不出可走掩码：%s" % walk_path)
        meta = {}
        nodes = []
        if nodes_path.exists():
            meta = json.loads(nodes_path.read_text(encoding="utf-8"))
            nodes = meta.get("nodes", [])
        params = dict(getattr(config, "GLOBAL_ROUTE", {}) or {})
        params.update(cfg or {})
        # ★ 2026-11-30 agent-6（改动A）：栏杆静态不可走带（键缺失/空列表=不叠加）。
        # ★ 2026-11-30 lead（bug④）：合并中央死路口袋不可走带 deadend_block_rects，
        #   逼 A* 绕西侧橙线（与栏杆带同一内存掩码叠加机制，不改资产）。
        rects = list(params.get("rail_block_rects", ()) or ())
        rects += list(params.get("deadend_block_rects", ()) or ())
        # ★ 2026-12-03 批次1A（D006 回退：config 侧整键置 ()）：隐藏房墙体静态不可走带。
        rects += list(params.get("hidden_room_wall_rects", ()) or ())
        # ★ 2026-12-16 b39（D006 回退：config 侧整键置 ()）：撤离西侧死房玻璃隔墙。
        rects += list(params.get("west_room_wall_rects", ()) or ())
        # ★ 2026-12-04 fix_140751（D006 回退：整键 ()）：出口红毯静态清除带。
        #   默认 `GLOBAL_ROUTE` 不设 `static_clear_rects` 键 ⇒ 默认 `MapGraph.load()`
        #   与历史离线钉子逐字节不变；只有生产控制器显式传 cfg 才生效。
        clear_rects = tuple(tuple(int(v) for v in r)
                            for r in (params.get("static_clear_rects", ()) or ()))
        return cls(
            gray > 0, nodes,
            grid_px=int(params.get("grid_px", 4)),
            min_clearance_px=float(params.get("min_clearance_px", 3.0)),
            smooth_clearance_px=float(params.get("smooth_clearance_px", 8.0)),
            preferred_clearance_px=float(params.get("preferred_clearance_px", 14.0)),
            clearance_weight=float(params.get("clearance_weight", 1.5)),
            max_waypoint_spacing_px=float(params.get("max_waypoint_spacing_px", 36.0)),
            snap_radius_px=float(params.get("snap_radius_px", 24.0)),
            meta=meta,
            static_block_rects=tuple(tuple(int(v) for v in r) for r in rects),
            static_clear_rects=clear_rects,
        )

    # ------------------------------------------------------------------ query
    def get_node(self, node_id):
        return self.nodes_by_id.get(node_id)

    def list_nodes(self, kind=None):
        if kind is None:
            return list(self.nodes)
        return [n for n in self.nodes if n.get("kind") == kind]

    def cell_center(self, gx, gy):
        return float(self.cell_px[gy, gx]), float(self.cell_py[gy, gx])

    # ------------------------------------------------------------ zone masks
    def _zone_cells(self, zone):
        x, y, r, _w = zone
        gx0 = max(0, int(math.floor((x - r) / self.grid_px)))
        gx1 = min(self.grid_w - 1, int(math.ceil((x + r) / self.grid_px)))
        gy0 = max(0, int(math.floor((y - r) / self.grid_px)))
        gy1 = min(self.grid_h - 1, int(math.ceil((y + r) / self.grid_px)))
        for gy in range(gy0, gy1 + 1):
            for gx in range(gx0, gx1 + 1):
                if math.hypot(float(self.cell_px[gy, gx]) - x,
                              float(self.cell_py[gy, gx]) - y) <= r + _EPS:
                    yield gy, gx

    def _zones_to_mask(self, zones):
        mask = np.zeros((self.grid_h, self.grid_w), dtype=bool)
        for zone in _normalize_zones(zones):
            for gy, gx in self._zone_cells(zone):
                mask[gy, gx] = True
        return mask

    def _hazard_penalties(self, zones):
        zones = _normalize_zones(zones)
        if not zones:
            return None
        pen = np.zeros((self.grid_h, self.grid_w), dtype=np.float64)
        for zone in zones:
            _x, _y, _r, weight = zone
            for gy, gx in self._zone_cells(zone):
                pen[gy, gx] += float(weight)
        return pen.ravel()

    # ------------------------------------------------------------------ snap
    def _snap_cell(self, xy, max_radius_px, blocked_mask=None):
        point = _as_xy(xy)
        if point is None:
            return None
        x, y = point
        radius = float(self.snap_radius_px if max_radius_px is None else max_radius_px)
        if radius < 0:
            return None
        gx = min(max(int(math.floor(x / self.grid_px)), 0), self.grid_w - 1)
        gy = min(max(int(math.floor(y / self.grid_px)), 0), self.grid_h - 1)
        if self.grid_walkable[gy, gx] and (
                blocked_mask is None or not blocked_mask[gy, gx]):
            return gx, gy
        reach = int(math.ceil(radius / self.grid_px)) + 1
        best = None
        for dy in range(-reach, reach + 1):
            ny = gy + dy
            if not (0 <= ny < self.grid_h):
                continue
            for dx in range(-reach, reach + 1):
                nx = gx + dx
                if not (0 <= nx < self.grid_w):
                    continue
                if not self.grid_walkable[ny, nx]:
                    continue
                if blocked_mask is not None and blocked_mask[ny, nx]:
                    continue
                cx, cy = self.cell_center(nx, ny)
                dist = math.hypot(cx - x, cy - y)
                if dist > radius + _EPS:
                    continue
                key = (round(dist, 6), -float(self.grid_clearance[ny, nx]))
                if best is None or key < best[0]:
                    best = (key, (nx, ny))
        return None if best is None else best[1]

    def snap_to_walkable(self, xy, max_radius_px=None, blocked_zones=None):
        """`(x, y)` → 最近可走网格格 `(gx, gy)`；半径外**诚实返回 None**（绝不穿墙吸附）。"""
        mask = self._zones_to_mask(blocked_zones) if blocked_zones else None
        return self._snap_cell(xy, max_radius_px, mask)

    # -------------------------------------------------------------- geometry
    def _point_clear(self, x, y, min_clearance_px, blocked=None):
        if not (0.0 <= x <= self.width - 1.0 and 0.0 <= y <= self.height - 1.0):
            return False
        xi = int(round(x))
        yi = int(round(y))
        if not (0 <= xi < self.width and 0 <= yi < self.height):
            return False
        if not self.walkable[yi, xi]:
            return False
        if float(self.clearance[yi, xi]) + _EPS < float(min_clearance_px):
            return False
        if blocked:
            for bx, by, br, _w in blocked:
                if math.hypot(x - bx, y - by) <= br + _EPS:
                    return False
        return True

    def _segment_samples(self, p0, p1):
        x0, y0 = float(p0[0]), float(p0[1])
        x1, y1 = float(p1[0]), float(p1[1])
        dist = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, int(math.ceil(dist / _LOS_STEP_PX)))
        for i in range(steps + 1):
            f = float(i) / float(steps)
            yield x0 + (x1 - x0) * f, y0 + (y1 - y0) * f

    def line_of_sight(self, p0, p1, *, min_clearance_px=None, blocked_zones=None):
        """按 `step <= 1.0 px` 全分辨率采样；任一点出界/净空不足/进阻塞圆 ⇒ False。"""
        a, b = _as_xy(p0), _as_xy(p1)
        if a is None or b is None:
            return False
        threshold = (self.min_clearance_px if min_clearance_px is None
                     else float(min_clearance_px))
        blocked = _normalize_zones(blocked_zones)
        for x, y in self._segment_samples(a, b):
            if not self._point_clear(x, y, threshold, blocked):
                return False
        return True

    def verify_path_clear(self, waypoints, *, min_clearance_px=None, blocked_zones=None):
        """逐段复核路点：`wall_clips` = 净空不足/出界/撞阻塞圆的段数（应为 0）。"""
        pts = [_as_xy(p) for p in (waypoints or ())]
        pts = [p for p in pts if p is not None]
        threshold = (self.min_clearance_px if min_clearance_px is None
                     else float(min_clearance_px))
        blocked = _normalize_zones(blocked_zones)
        result = {"ok": True, "wall_clips": 0, "min_clearance_px": float("inf"),
                  "max_spacing_px": 0.0, "segments": 0}
        if len(pts) < 2:
            if pts:
                x, y = pts[0]
                xi, yi = int(round(x)), int(round(y))
                inside = (0 <= xi < self.width and 0 <= yi < self.height)
                result["min_clearance_px"] = (float(self.clearance[yi, xi])
                                              if inside else 0.0)
                result["ok"] = bool(inside and self._point_clear(
                    x, y, threshold, blocked))
                result["wall_clips"] = 0 if result["ok"] else 1
            return result
        for p0, p1 in zip(pts, pts[1:]):
            spacing = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            result["max_spacing_px"] = max(result["max_spacing_px"], spacing)
            result["segments"] += 1
            if not self.line_of_sight(p0, p1, min_clearance_px=threshold,
                                      blocked_zones=blocked):
                result["wall_clips"] += 1
            local = float("inf")
            for x, y in self._segment_samples(p0, p1):
                xi, yi = int(round(x)), int(round(y))
                if 0 <= xi < self.width and 0 <= yi < self.height:
                    value = float(self.clearance[yi, xi])
                    if not self.walkable[yi, xi]:
                        value = 0.0
                else:
                    value = 0.0
                local = min(local, value)
            result["min_clearance_px"] = min(result["min_clearance_px"], local)
        result["wall_clips"] = int(result["wall_clips"])
        result["ok"] = bool(result["wall_clips"] == 0)
        if not math.isfinite(result["min_clearance_px"]):
            result["min_clearance_px"] = 0.0
        return result

    # ------------------------------------------------------------------- A*
    def _cost_multipliers(self, clearance_weight):
        """每格 `1 + cw * ratio^2`（与邻格无关，按 cw 缓存）。"""
        cw = float(clearance_weight)
        cached = self._mul_cache.get(cw)
        if cached is not None:
            return cached
        if cw == 0.0:
            values = [1.0] * len(self._ratio2_list)
        else:
            values = [1.0 + cw * r for r in self._ratio2_list]
        self._mul_cache[cw] = values
        return values

    def _astar_cells(self, start_cell, goal_cell, blocked_mask=None, hazard=None,
                     clearance_weight=None):
        """8 邻域 A*（扁平索引 + list）；返回 `(cells, ok, reason)`。"""
        gw, gh = self.grid_w, self.grid_h
        sx, sy = int(start_cell[0]), int(start_cell[1])
        gx_, gy_ = int(goal_cell[0]), int(goal_cell[1])
        start = sy * gw + sx
        goal = gy_ * gw + gx_
        blocked = None if blocked_mask is None else blocked_mask.ravel().tolist()
        cw = self.clearance_weight if clearance_weight is None else float(clearance_weight)
        mul = self._cost_multipliers(cw)

        goal_x = self._cpx_list[goal]
        goal_y = self._cpy_list[goal]
        # Octile 启发式：8 邻域 + 对角代价 √2 下比欧氏更紧（仍 admissible）。
        hx_arr = np.abs(self._cpx_flat - goal_x)
        hy_arr = np.abs(self._cpy_flat - goal_y)
        hint = np.maximum(hx_arr, hy_arr) + (math.sqrt(2.0) - 1.0) * np.minimum(hx_arr, hy_arr)
        heuristic = hint.tolist()

        inf = float("inf")
        gscore = [inf] * (gw * gh)
        came = [-1] * (gw * gh)
        closed = bytearray(gw * gh)
        gscore[start] = 0.0
        heap = [(float(heuristic[start]), start)]
        walk = self._walk_bytes
        cpx = self._cpx_list
        cpy = self._cpy_list
        neighbors = self._neighbors

        while heap:
            _f, cur = heapq.heappop(heap)
            if closed[cur]:
                continue
            closed[cur] = 1
            if cur == goal:
                break
            cy, cx = divmod(cur, gw)
            g_cur = gscore[cur]
            for dx, dy, offset, diagonal, step_len in neighbors:
                nx, ny = cx + dx, cy + dy
                if nx < 0 or nx >= gw or ny < 0 or ny >= gh:
                    continue
                nidx = cur + offset
                if not walk[nidx]:
                    continue
                if blocked is not None and nidx != start and blocked[nidx]:
                    continue
                if diagonal:
                    # 禁止对角切墙角：两个正交邻格都必须可走且不在阻塞区。
                    i1 = cy * gw + nx
                    i2 = ny * gw + cx
                    if not walk[i1] or not walk[i2]:
                        continue
                    if blocked is not None and (
                            (blocked[i1] and i1 != start)
                            or (blocked[i2] and i2 != start)):
                        continue
                ng = g_cur + step_len * (mul[nidx] + (0.0 if hazard is None else hazard[nidx]))
                if ng < gscore[nidx] - 1e-9:
                    gscore[nidx] = ng
                    came[nidx] = cur
                    heapq.heappush(heap, (ng + heuristic[nidx], nidx))

        if not math.isfinite(gscore[goal]):
            return [], False, "no_path"
        cells = []
        cur = goal
        while cur != -1:
            cells.append(cur)
            if cur == start:
                break
            cur = came[cur]
        else:
            return [], False, "no_path"
        cells.reverse()
        return cells, True, None

    def _cells_to_points(self, cells):
        """格 → 像素路点；对角步插入一个**净空更高**的正交拐点，避免直线切墙角。"""
        pts = []
        prev = None
        for idx in cells:
            gy, gx = divmod(int(idx), self.grid_w)
            if prev is None:
                pts.append(self.cell_center(gx, gy))
            else:
                py, px = divmod(prev, self.grid_w)
                if gx != px and gy != py:
                    elbows = ((gx, py), (px, gy))
                    best = max(elbows, key=lambda c: float(self.grid_clearance[c[1], c[0]]))
                    pts.append(self.cell_center(best[0], best[1]))
                pts.append(self.cell_center(gx, gy))
            prev = idx
        return pts

    def _smooth_clearance(self, clearance_weight=None):
        del clearance_weight
        if self.smooth_clearance_px <= 0.0:
            return self.min_clearance_px
        return max(self.min_clearance_px, self.smooth_clearance_px)

    def _string_pull(self, pts, blocked_zones=None, *, min_clearance_px=None):
        """防穿墙拉直：按走廊净空保留居中拐点，仅 `line_of_sight` 达标才合并。"""
        if len(pts) <= 2:
            return list(pts)
        threshold = (self._smooth_clearance() if min_clearance_px is None
                     else float(min_clearance_px))
        out = [pts[0]]
        i = 0
        total = len(pts)
        while i < total - 1:
            j = i + 1
            if not self.line_of_sight(pts[i], pts[j], min_clearance_px=threshold,
                                      blocked_zones=blocked_zones):
                # 净空不足（如窄门口/拐角）⇒ 保留原始格心，绝不斜切贴墙
                out.append(pts[j])
                i = j
                continue
            while j + 1 < total and self.line_of_sight(
                    pts[i], pts[j + 1], min_clearance_px=threshold,
                    blocked_zones=blocked_zones):
                j += 1
            out.append(pts[j])
            i = j
        return out

    def _resample(self, pts, max_spacing_px):
        max_spacing = float(max_spacing_px or self.max_waypoint_spacing_px)
        if max_spacing <= 0 or len(pts) <= 1:
            return list(pts)
        out = [pts[0]]
        for p0, p1 in zip(pts, pts[1:]):
            d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            if d <= max_spacing + _EPS:
                out.append(p1)
                continue
            pieces = int(math.ceil(d / max_spacing))
            for k in range(1, pieces):
                f = float(k) / float(pieces)
                out.append((p0[0] + (p1[0] - p0[0]) * f,
                            p0[1] + (p1[1] - p0[1]) * f))
            out.append(p1)
        return out

    def _path_length(self, pts):
        return float(sum(math.hypot(b[0] - a[0], b[1] - a[1])
                         for a, b in zip(pts, pts[1:])))

    # ----------------------------------------------------------------- plan
    def plan(self, start_xy, goal_xy, *, blocked_zones=None, hazard_zones=None,
             smooth=True, max_spacing_px=None, clearance_weight=None):
        """从 `start_xy` 到精确 `goal_xy` 规划一条**0 穿墙**路点序列。"""
        started = time.perf_counter()
        blocked = _normalize_zones(blocked_zones)
        blocked_mask = self._zones_to_mask(blocked) if blocked else None
        # ★ 2026-12-02 201209 Batch2（D006 可回退）：软避让代价区只喂 A* 软惩罚与
        #   `_string_pull` 防拉直回穿；**绝不**参与 goal 吸附 / verify_path_clear /
        #   精确起终点段 ⇒ 软区内的节点（如 wood_1 (442,284)）仍 100% 可达。
        #   `hazard_zones=None/()` ⇒ hazard_norm 为空，下面的 pull_blocked 即 blocked，
        #   与旧行为逐字节等价。
        hazard_norm = _normalize_zones(hazard_zones)
        hazard = self._hazard_penalties(hazard_norm)

        start_point = _as_xy(start_xy)
        goal_point = _as_xy(goal_xy)
        if start_point is None:
            return self._fail("start_invalid", started)
        if goal_point is None:
            return self._fail("goal_invalid", started)

        # 起点吸附**不排除动态障碍**：角色可能正贴着临时障碍，不能因此判死。
        start_cell = self._snap_cell(start_point, self.snap_radius_px, None)
        if start_cell is None:
            return self._fail("start_not_walkable", started)
        # 终点吸附排除动态障碍：宁可诚实失败，不把目标吸进阻塞圆里。
        goal_cell = self._snap_cell(goal_point, self.snap_radius_px, blocked_mask)
        if goal_cell is None:
            return self._fail("goal_not_walkable", started)

        scx, scy = self.cell_center(*start_cell)
        gcx, gcy = self.cell_center(*goal_cell)
        snapped_start = math.hypot(scx - start_point[0], scy - start_point[1]) > 0.5
        snapped_goal = math.hypot(gcx - goal_point[0], gcy - goal_point[1]) > 0.5

        if start_cell == goal_cell:
            cells = [start_cell[1] * self.grid_w + start_cell[0]]
            ok, reason = True, None
        else:
            cells, ok, reason = self._astar_cells(
                start_cell, goal_cell, blocked_mask, hazard, clearance_weight)
        if not ok:
            return self._fail(reason or "no_path", started,
                              snapped_start=snapped_start, snapped_goal=snapped_goal,
                              start=start_point, goal=goal_point)

        pts = self._cells_to_points(cells)
        smooth_clear = self._smooth_clearance(clearance_weight)
        if smooth:
            # ★ 2026-12-02 201209 Batch2：软代价区并进拉直的黑名单，防止
            #   `_string_pull` 把路径拉直直接回穿「门后口袋」；hazard_norm 为空时
            #   pull_blocked 就是 blocked（旧行为逐字节等价，D006）。
            pull_blocked = (list(blocked) + list(hazard_norm)) if hazard_norm else blocked
            pts = self._string_pull(pts, pull_blocked, min_clearance_px=smooth_clear)

        # 精确起点：玩家真实位置就在可走掩码上、且到首格心视线干净 ⇒ 接上（距离更真）。
        if len(pts) >= 1 and self._point_clear(
                start_point[0], start_point[1], self.min_clearance_px) and \
                self.line_of_sight(start_point, pts[0], blocked_zones=blocked):
            if math.hypot(pts[0][0] - start_point[0], pts[0][1] - start_point[1]) > _EPS:
                pts.insert(0, start_point)
        # 精确终点：末段视线干净才换成精确坐标；**若会拉出新捷径且贴墙，
        # 就保留末格心并追加精确 goal**（两段各自 LOS 已验证，绝不制造新 clip）。
        if len(pts) >= 1 and self.line_of_sight(pts[-1], goal_point, blocked_zones=blocked):
            if len(pts) >= 2 and not self.line_of_sight(pts[-2], goal_point,
                                                        min_clearance_px=smooth_clear,
                                                        blocked_zones=blocked):
                pts.append(goal_point)
            else:
                pts[-1] = goal_point

        # ★ 重采样放在精确端点接入**之后**：否则最后一段会多出 1~3 px，
        #   `max_spacing_px` 会以 36.18 这种形态越界（2026-11-24 实测）。
        pts = self._resample(pts, max_spacing_px)

        check = self.verify_path_clear(pts, blocked_zones=blocked)
        ok = bool(check["wall_clips"] == 0)
        return {
            "ok": ok,
            "reason": None if ok else "wall_clips",
            "waypoints": [(float(x), float(y)) for x, y in pts],
            "length_px": self._path_length(pts),
            "min_clearance_px": float(check["min_clearance_px"]),
            "max_spacing_px": float(check["max_spacing_px"]),
            "wall_clips": int(check["wall_clips"]),
            "snapped_start": bool(snapped_start),
            "snapped_goal": bool(snapped_goal),
            "start": (float(pts[0][0]), float(pts[0][1])),
            "goal": (float(pts[-1][0]), float(pts[-1][1])),
            "goal_id": None,
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
            "grid_start": tuple(int(v) for v in start_cell),
            "grid_goal": tuple(int(v) for v in goal_cell),
        }

    def _fail(self, reason, started, **extra):
        result = {
            "ok": False, "reason": str(reason), "waypoints": [], "length_px": 0.0,
            "min_clearance_px": 0.0, "max_spacing_px": 0.0, "wall_clips": 0,
            "snapped_start": bool(extra.pop("snapped_start", False)),
            "snapped_goal": bool(extra.pop("snapped_goal", False)),
            "start": extra.pop("start", None), "goal": extra.pop("goal", None),
            "goal_id": None,
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }
        result.update(extra)
        return result

    def plan_to_node(self, start_xy, node_id, *, blocked_zones=None, **kwargs):
        node = self.get_node(node_id)
        if node is None or node.get("xy") is None:
            started = time.perf_counter()
            return self._fail("unknown_node:%s" % node_id, started)
        result = self.plan(start_xy, node["xy"], blocked_zones=blocked_zones, **kwargs)
        result["goal_id"] = node_id
        return result

    def plan_tour(self, start_xy, target_ids, *, return_to=None, blocked_zones=None,
                  **kwargs):
        """串联多目标（可选回程）；合并**无重复连接点**的总路点序列并整条复核。"""
        started = time.perf_counter()
        ids = [str(v) for v in (target_ids or [])]
        sequence = list(ids)
        if return_to is not None:
            sequence.append(str(return_to))
        legs = []
        merged = []
        cur = _as_xy(start_xy)
        if cur is None:
            return self._fail("start_invalid", started)
        total = 0.0
        for target in sequence:
            leg = self.plan_to_node(cur, target, blocked_zones=blocked_zones, **kwargs)
            legs.append({
                "goal_id": target, "ok": bool(leg.get("ok")),
                "reason": leg.get("reason"),
                "length_px": float(leg.get("length_px") or 0.0),
                "waypoints_count": len(leg.get("waypoints") or []),
                "start": leg.get("start"), "goal": leg.get("goal"),
            })
            if not leg.get("ok"):
                result = self._fail("leg_failed:%s:%s" % (target, leg.get("reason")),
                                    started)
                result["legs"] = legs
                result["target_ids"] = ids
                return result
            wp = list(leg.get("waypoints") or [])
            if merged and wp and math.hypot(wp[0][0] - merged[-1][0],
                                            wp[0][1] - merged[-1][1]) <= 0.51:
                wp = wp[1:]
            merged.extend(wp)
            total += float(leg.get("length_px") or 0.0)
            cur = leg.get("goal")
        check = self.verify_path_clear(merged, blocked_zones=blocked_zones)
        return {
            "ok": bool(merged) and bool(check["ok"]),
            "reason": None if check["ok"] else "wall_clip",
            "waypoints": [(float(x), float(y)) for x, y in merged],
            "length_px": self._path_length(merged),
            "legs": legs,
            "target_ids": ids,
            "return_to": return_to,
            "wall_clips": int(check["wall_clips"]),
            "min_clearance_px": float(check["min_clearance_px"]),
            "max_spacing_px": float(check["max_spacing_px"]),
            "elapsed_ms": (time.perf_counter() - started) * 1000.0,
        }
