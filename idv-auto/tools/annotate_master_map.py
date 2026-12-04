# -*- coding: utf-8 -*-
"""把既有路线与已核实节点投影到 P1 主图；只读素材，不连接游戏。"""
import argparse
from collections import deque
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from skimage.morphology import skeletonize

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config


def panel_to_canvas(point, meta):
    ox, oy = meta["canvas_origin_in_reference_panel"]
    return (float(point[0]) - ox, float(point[1]) - oy)


def screen_to_canvas(point, meta):
    px0, py0, _, _ = meta["panel"]
    return panel_to_canvas((float(point[0]) - px0, float(point[1]) - py0), meta)


def _node(node_id, kind, name, point, space, meta, evidence):
    convert = screen_to_canvas if space == "screen_1920x1080" else panel_to_canvas
    return {
        "id": node_id,
        "kind": kind,
        "name": name,
        "source_space": space,
        "source_xy": [float(point[0]), float(point[1])],
        "canvas_xy": list(convert(point, meta)),
        "evidence": evidence,
        "verification": "offline_evidence_only",
    }


def _longest_skeleton_path(mask):
    """返回无分支主线的最长端点路径，坐标为 (x,y)。"""
    skeleton = skeletonize(mask > 0)
    points = {(int(x), int(y)) for y, x in np.argwhere(skeleton)}
    if len(points) < 2:
        raise ValueError("红色路线骨架不足")

    def neighbours(point):
        x, y = point
        return [(x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                if (dx or dy) and (x + dx, y + dy) in points]

    endpoints = [point for point in points if len(neighbours(point)) == 1]

    def bfs(start):
        distance = {start: 0}
        previous = {start: None}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            for nxt in neighbours(current):
                if nxt not in distance:
                    distance[nxt] = distance[current] + 1
                    previous[nxt] = current
                    queue.append(nxt)
        return distance, previous

    candidates = endpoints or [next(iter(points))]
    best = None
    for start in candidates:
        distance, previous = bfs(start)
        for end in candidates:
            if end == start or end not in distance:
                continue
            item = (distance[end], start, end, previous)
            if best is None or item[0] > best[0]:
                best = item
    if best is None or best[0] == 0:
        raise ValueError("红色路线没有可连接端点")
    _distance, _start, end, previous = best
    path = []
    current = end
    while current is not None:
        path.append(current)
        current = previous[current]
    return list(reversed(path))


def _resample_path(path, step_px):
    if len(path) < 2:
        raise ValueError("路线过短")
    cumulative = [0.0]
    for a, b in zip(path, path[1:]):
        cumulative.append(cumulative[-1] + float(np.hypot(b[0] - a[0], b[1] - a[1])))
    targets = list(np.arange(0.0, cumulative[-1], float(step_px)))
    if cumulative[-1] - targets[-1] > 5.0:
        targets.append(cumulative[-1])
    result = []
    for target in targets:
        index = min(int(np.searchsorted(cumulative, target, side="right") - 1), len(path) - 2)
        span = max(1e-6, cumulative[index + 1] - cumulative[index])
        ratio = (target - cumulative[index]) / span
        a, b = path[index], path[index + 1]
        result.append([float(a[0] + ratio * (b[0] - a[0])),
                       float(a[1] + ratio * (b[1] - a[1]))])
    return result


def extract_red_route(image, step_px=None):
    """从 v2 手绘图提取右半红色主线；返回底部→顶部的全屏采样点。"""
    step_px = float(step_px or config.MASTER_MAP.get("route_step_px", 30.0))
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    h, s, v = cv2.split(hsv)
    mask = (((h < 10) | (h > 170)) & (s > 120) & (v > 140)).astype(np.uint8)
    roi = np.zeros_like(mask)
    roi[230:840, 850:1420] = 1
    mask &= roi
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    ids = sorted(range(1, count), key=lambda i: int(stats[i, cv2.CC_STAT_AREA]), reverse=True)[:2]
    if len(ids) != 2:
        raise ValueError("未找到上下两段红色主路线")
    paths = [_longest_skeleton_path(labels == index) for index in ids]
    paths.sort(key=lambda path: float(np.mean([point[1] for point in path])))
    top, bottom = paths

    def endpoint_distance(a, b):
        return float(np.hypot(a[0] - b[0], a[1] - b[1]))

    top_candidates = [(min(endpoint_distance(top[0], bottom[0]), endpoint_distance(top[0], bottom[-1])), 0),
                      (min(endpoint_distance(top[-1], bottom[0]), endpoint_distance(top[-1], bottom[-1])), -1)]
    if min(top_candidates)[1] == 0:
        top = list(reversed(top))
    if endpoint_distance(top[-1], bottom[-1]) < endpoint_distance(top[-1], bottom[0]):
        bottom = list(reversed(bottom))
    bottom_to_top = list(reversed(bottom)) + list(reversed(top))
    return _resample_path(bottom_to_top, step_px)


def snap_to_clear_floor(point, distance, min_clearance=6.0, max_radius=24):
    """吸附到最近净空地板；返回安全点、吸附距离、净空的审计信息。"""
    height, width = distance.shape
    x0, y0 = float(point[0]), float(point[1])
    xr, yr = int(round(x0)), int(round(y0))
    if 0 <= xr < width and 0 <= yr < height and float(distance[yr, xr]) >= min_clearance:
        return [x0, y0], 0.0, float(distance[yr, xr])
    best = None
    for y in range(max(0, yr - max_radius), min(height, yr + max_radius + 1)):
        for x in range(max(0, xr - max_radius), min(width, xr + max_radius + 1)):
            clearance = float(distance[y, x])
            if clearance < min_clearance:
                continue
            delta = float(np.hypot(x - x0, y - y0))
            item = (delta, -clearance, y, x)
            if best is None or item < best[0]:
                best = (item, [float(x), float(y)], clearance)
    if best is None:
        raise ValueError(f"{max_radius}px 内无 ≥{min_clearance}px 净空地板：{point}")
    return best[1], best[0][0], best[2]


def _safe_canvas(point, walkable, distance=None):
    raw = [float(point[0]), float(point[1])]
    cfg = config.MASTER_MAP
    if walkable is None or not cfg.get("snap_to_walkable", True):
        return raw, raw, None, 0.0
    if distance is None:
        distance = cv2.distanceTransform((walkable > 0).astype(np.uint8), cv2.DIST_L2, 5)
    safe, snapped, clearance = snap_to_clear_floor(raw, distance, cfg["min_clearance_px"])
    return safe, raw, clearance, snapped


def _line_inside_walkable(a, b, walkable):
    """相邻路线点的连续插值必须整段落在地板；端点与中段都不得穿墙。"""
    if walkable is None:
        return True
    height, width = walkable.shape[:2]
    steps = max(1, int(np.ceil(np.hypot(b[0] - a[0], b[1] - a[1]) * 2.0)))
    for t in np.linspace(0.0, 1.0, steps + 1):
        x = int(round(a[0] + (b[0] - a[0]) * t))
        y = int(round(a[1] + (b[1] - a[1]) * t))
        if not (0 <= x < width and 0 <= y < height and walkable[y, x] > 0):
            return False
    return True


def _nearest_clear_pixel(point, distance, min_clearance, radius=24):
    x0, y0 = int(round(point[0])), int(round(point[1]))
    height, width = distance.shape
    best = None
    for y in range(max(0, y0 - radius), min(height, y0 + radius + 1)):
        for x in range(max(0, x0 - radius), min(width, x0 + radius + 1)):
            if float(distance[y, x]) < min_clearance:
                continue
            item = (float(np.hypot(x - point[0], y - point[1])), -float(distance[y, x]), y, x)
            if best is None or item < best[0]:
                best = (item, (x, y))
    if best is None:
        raise ValueError(f"{radius}px 内找不到 ≥{min_clearance}px 净空桥接点：{point}")
    return best[1]


def _walkable_bridge(a, b, distance, min_clearance, max_expand=24):
    """在净空地板内搜一条四邻接桥；只用于修复两原始点间的穿墙直线。"""
    start = _nearest_clear_pixel(a, distance, min_clearance, max_expand)
    end = _nearest_clear_pixel(b, distance, min_clearance, max_expand)
    parent = {start: None}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        if (x, y) == end:
            break
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nxt = (x + dx, y + dy)
            if not (0 <= nxt[0] < distance.shape[1] and 0 <= nxt[1] < distance.shape[0]):
                continue
            if nxt in parent or float(distance[nxt[1], nxt[0]]) < min_clearance:
                continue
            parent[nxt] = (x, y)
            queue.append(nxt)
    if end not in parent:
        raise ValueError(f"净空地板内无桥接路径：{(x, y)} -> {end}")
    path = []
    current = end
    while current is not None:
        path.append(current)
        current = parent[current]
    return list(reversed(path))


def _bridged_loop(waypoints, meta, walkable):
    """按顺序接成单圈；只对穿墙段插入地板内桥点，返回新点序和审计计数。

    不改变原始路线证据点；桥点 source_space 标为 synthetic_walkable_bridge。
    """
    if walkable is None:
        return waypoints, 0
    cfg = config.MASTER_MAP
    min_clearance = float(cfg["min_clearance_px"])
    distance = cv2.distanceTransform((walkable > 0).astype(np.uint8), cv2.DIST_L2, 5)
    px0, py0, _, _ = meta["panel"]
    ox, oy = meta["canvas_origin_in_reference_panel"]

    def synthetic(x, y):
        return {
            "source_space": "synthetic_walkable_bridge",
            "source_xy": [float(x) + px0 + ox, float(y) + py0 + oy],
            "raw_canvas_xy": [float(x), float(y)],
            "canvas_xy": [float(x), float(y)],
            "clearance_px": float(distance[int(y), int(x)]),
            "snap_distance_px": 0.0,
            "is_bridge": True,
        }

    def repaired(a, b, append_end):
        if _line_inside_walkable(a["canvas_xy"], b["canvas_xy"], walkable):
            return [b] if append_end else []
        path = _walkable_bridge(a["canvas_xy"], b["canvas_xy"], distance, min_clearance)
        out = [synthetic(x, y) for x, y in path[1:]]
        if not append_end and out:
            out.pop()
        return out

    points = [waypoints[0]]
    bridge_count = 0
    for a, b in zip(waypoints, waypoints[1:]):
        segment = repaired(a, b, append_end=True)
        bridge_count += sum(bool(p.get("is_bridge")) for p in segment)
        points.extend(segment)
    # 闭环的最后一段不能把首点重复放进列表，只补中间桥点。
    closure = repaired(points[-1], points[0], append_end=False)
    bridge_count += sum(bool(p.get("is_bridge")) for p in closure)
    points.extend(closure)
    for index, point in enumerate(points):
        point["index"] = index
    return points, bridge_count


def _orientation(a, b, c):
    return ((b[0] - a[0]) * (c[1] - a[1])
            - (b[1] - a[1]) * (c[0] - a[0]))


def _on_segment(a, b, c):
    return (abs(_orientation(a, b, c)) < 1e-9
            and min(a[0], b[0]) <= c[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= c[1] <= max(a[1], b[1]))


def _segments_intersect(a, b, c, d):
    for p, q, r in ((a, b, c), (a, b, d), (c, d, a), (c, d, b)):
        if abs(_orientation(p, q, r)) < 1e-9 and _on_segment(p, q, r):
            return True
    return (_orientation(a, b, c) * _orientation(a, b, d) < 0
            and _orientation(c, d, a) * _orientation(c, d, b) < 0)


def _route_self_intersections(points):
    """返回闭环中所有非相邻段交点对；含共线重叠，不含首尾闭合对。"""
    count = len(points)
    hits = []
    for i in range(count):
        for j in range(i + 2, count):
            if i == 0 and j == count - 1:
                continue
            if _segments_intersect(points[i], points[(i + 1) % count],
                                   points[j], points[(j + 1) % count]):
                hits.append((i, j))
    return hits


def _prune_closed_route_loops(waypoints, walkable, max_loop_span=15):
    """擦除闭环中的小环和首尾尖刺，返回清理后点序与被删证据点。

    只删除导致自交的冗余原点；每次改接前都用 _line_inside_walkable 验证，
    不做穿墙捷径。清理后仍有自交则抛错，不输出假绿资产。
    """
    if walkable is None:
        return waypoints, []
    points = list(waypoints)
    pruned = []

    def record(point, reason):
        pruned.append({
            "source_space": point.get("source_space"),
            "source_xy": point.get("source_xy"),
            "canvas_xy": point.get("canvas_xy"),
            "reason": reason,
        })

    for _ in range(128):
        hits = _route_self_intersections([p["canvas_xy"] for p in points])
        if not hits:
            break
        changed = False
        first = points[0]["canvas_xy"]
        last = points[-1]["canvas_xy"]
        count = len(points)
        for i, j in hits:
            # 终点越过起点 1–2px 再折回，是桥点收尾尖刺；删除越界末点。
            if (i == 0 and j == count - 2
                    and float(np.hypot(last[0] - first[0], last[1] - first[1])) <= 2.0):
                record(points.pop(), "closure_endpoint_spike")
                changed = True
                break
        if changed:
            continue
        for i, j in hits:
            # 起点段与后段形成空腔时，若 p0→p2 全在地板内，删掉第一枚折返点。
            if i == 0 and j < count - 2:
                second = points[2]["canvas_xy"]
                if _line_inside_walkable(first, second, walkable):
                    record(points.pop(1), "closure_start_spike")
                    changed = True
                    break
        if changed:
            continue
        candidates = [(j - i, i, j) for i, j in hits if 2 <= j - i <= max_loop_span]
        if not candidates:
            break
        _span, i, j = min(candidates)
        splice = points[(j + 1) % count]["canvas_xy"]
        if not _line_inside_walkable(points[i]["canvas_xy"], splice, walkable):
            break
        for point in points[i + 1:j + 1]:
            record(point, "self_intersection_loop")
        del points[i + 1:j + 1]
    for index, point in enumerate(points):
        point["index"] = index
    remaining = _route_self_intersections([p["canvas_xy"] for p in points])
    if remaining:
        raise ValueError(f"闭环仍有非相邻段自交：{remaining[:12]}")
    return points, pruned



def build_annotation(meta, route, walkable=None, right_route=None):
    """仅纳入有文件证据的点；未知楼梯/二楼不猜填，安全坐标全部可审计。"""
    slot_evidence = "logs/route_guide/slot_vs_chest.json + docs/context/DECISIONS.md"
    nodes = [
        _node("route_start", "start", "早局真实入口盘心", (1068.0, 746.0),
              "screen_1920x1080", meta, "pngshots/regions/红色区域0.png：早局玩家盘心 (1068,746)"),
        _node("exit", "exit", "出口图标旁安全接近点", (1068.0, 798.5),
              "screen_1920x1080", meta,
              "随机箱子样本10.png：出口图标 ROI(1045,780)-(1092,817)；节点为净空接近点"),
        _node("wood_1", "fixed_slot", "固定木箱点1", (755, 461),
              "reference_panel", meta, slot_evidence),
        _node("wood_2", "fixed_slot", "固定木箱点2", (715, 444),
              "reference_panel", meta, slot_evidence),
        _node("mixed_1", "fixed_slot", "固定箱/瓶点1", (882, 414),
              "reference_panel", meta, slot_evidence),
        _node("mixed_2", "fixed_slot", "固定箱/瓶点2", (896, 375),
              "reference_panel", meta, slot_evidence),
        _node("statue", "statue", "雕像交互中心", (1132.5, 317.2),
              "screen_1920x1080", meta, "docs/context/HANDOFF.md：v2 雕像圆心配准"),
        _node("hidden_room_south", "door", "雕像隐藏房南侧安全入口", (1132.5, 333.0),
              "screen_1920x1080", meta,
              "docs/context/HANDOFF.md：入口南侧 x≈1119–1146、y≈333；中心为区间中点"),
        _node("random_chest_green1", "random_chest_room", "随机大箱子候选房·绿色区域1（3选1或不刷）", (1195, 556),
              "screen_1920x1080", meta, "pngshots/regions/绿色区域1-橙色房间-打开地图G样本-概率三个位置刷新一个宝箱或者不刷宝箱（详细见专门讲箱子分布的文件夹）.png：玩家盘心"),
        _node("random_chest_green3", "random_chest_room", "随机大箱子候选房·绿色区域3（2选1或不刷）", (1263, 382),
              "screen_1920x1080", meta, "pngshots/regions/绿色区域3-打开地图G样本-2个随机点位概率刷一个箱子.png：玩家盘心"),
        _node("no_chest_green0", "no_chest_room", "新手不刷随机大箱子房·绿色区域0", (1199, 726),
              "screen_1920x1080", meta, "pngshots/regions/绿色区域0-橙色房间-开启地图G全览样本-新手难度不会刷箱子（但是会刷掉地上的物品）.png"),
        _node("red1_trap_corridor", "hazard", "红色区域1·概率夹子短走廊", (1132, 773),
              "screen_1920x1080", meta, "pngshots/regions/红色区域1-非常短的走廊-开启地图G全览样本（概率走廊中间刷新夹子，需要贴着墙走）.png：玩家盘心"),
    ]
    door_samples = [
        ("door_ne", (1324.857142857143, 344.57142857142856), "随机箱子样本10.png", True),
        ("door_east", (1234.1904761904761, 402.3333333333333), "随机箱子样本10.png", True),
        ("door_south_e", (1149.9, 764.7), "随机箱子样本10.png", True),
        ("door_south_w", (1029.0, 767.1052631578947), "随机箱子样本10.png", True),
        ("door_mid_w", (1025.5, 615.0), "pngshots/map_f9/map_overview.png", False),
    ]
    for node_id, point, evidence, opened in door_samples:
        node = _node(node_id, "door", f"黄线门·{node_id}", point, "screen_1920x1080", meta,
                     f"{evidence}：core.door_state.read_doors；样本 open={opened}；canvas_xy 为安全接近点")
        node["interaction_source_xy"] = [float(point[0]), float(point[1])]
        nodes.append(node)

    for node in nodes:
        safe, raw, clearance, snapped = _safe_canvas(node["canvas_xy"], walkable)
        node["raw_canvas_xy"] = raw
        node["canvas_xy"] = safe
        node["clearance_px"] = clearance
        node["snap_distance_px"] = snapped
        if node["kind"] == "door" and "interaction_source_xy" in node:
            node["interaction_canvas_xy"] = raw

    left_points = [list(map(float, point)) for point in route["waypoints"]]
    include_right = right_route is not None and config.MASTER_MAP.get("include_right_half", True)
    top_split_index = None
    bridge_to_top_px = None
    if include_right:
        # 右半红线是“底部→顶部”；左半是底部出发的闭合往返。只取左半
        # “顶部→底部”的**单程**，再接回右半底部，避免把旧闭环末点硬接到雕像。
        right_canvas = [screen_to_canvas(point, meta) for point in right_route]
        left_canvas = [screen_to_canvas(point, meta) for point in left_points]
        endpoint = right_canvas[-1]
        top_split_index = min(
            range(len(left_canvas)),
            key=lambda i: float(np.hypot(left_canvas[i][0] - endpoint[0],
                                         left_canvas[i][1] - endpoint[1])),
        )
        bridge_to_top_px = float(np.hypot(
            left_canvas[top_split_index][0] - endpoint[0],
            left_canvas[top_split_index][1] - endpoint[1]))
        source_points = list(right_route) + left_points[top_split_index:]
    else:
        source_points = left_points

    distance = None
    if walkable is not None:
        distance = cv2.distanceTransform((walkable > 0).astype(np.uint8), cv2.DIST_L2, 5)
    waypoints = []
    for index, point in enumerate(source_points):
        canvas = screen_to_canvas(point, meta)
        safe, raw, clearance, snapped = _safe_canvas(canvas, walkable, distance)
        waypoints.append({
            "index": index,
            "source_space": "screen_1920x1080",
            "source_xy": [float(point[0]), float(point[1])],
            "raw_canvas_xy": raw,
            "canvas_xy": safe,
            "clearance_px": clearance,
            "snap_distance_px": snapped,
            "is_bridge": False,
        })
    waypoints, bridge_points = _bridged_loop(waypoints, meta, walkable)
    pruned_points = []
    if include_right:
        # 右半+左半的主闭环必须是单圈：擦除原始点序在窄走廊内的折返小环，
        # 以及底部桥点越过起点再折回的 1px 尖刺。D006 仅作旧左半证据回退，
        # 其原始往返走廊在几何上无法成为无重叠闭环，因此不做假绿清理。
        waypoints, pruned_points = _prune_closed_route_loops(waypoints, walkable)
    bridge_points_retained = sum(bool(p.get("is_bridge")) for p in waypoints)
    bridge_points_pruned = bridge_points - bridge_points_retained
    closed_points = [p["canvas_xy"] for p in waypoints]
    self_intersections = _route_self_intersections(closed_points)
    if include_right and self_intersections:
        raise ValueError(f"主闭环仍有非相邻段自交：{self_intersections[:12]}")
    spacings = [float(np.hypot(b[0] - a[0], b[1] - a[1]))
                for a, b in zip(closed_points, closed_points[1:] + closed_points[:1])]
    wall_crossing = [index for index, (a, b) in enumerate(
        zip(closed_points, closed_points[1:] + closed_points[:1])) if not _line_inside_walkable(a, b, walkable)]
    if wall_crossing:
        raise ValueError(f"路线仍有穿墙段：{wall_crossing[:12]}")
    room_screen = [1086.0, 236.0, 1180.0, 333.0]
    room_canvas = list(screen_to_canvas(room_screen[:2], meta)) + list(
        screen_to_canvas(room_screen[2:], meta))
    return {
        "schema": 2,
        "map": meta["map"],
        "difficulty": meta["difficulty"],
        "floor": meta["floor"],
        "canvas_size": meta["canvas_size"],
        "canvas_origin_in_reference_panel": meta["canvas_origin_in_reference_panel"],
        "floor_scope": {
            "included": ["f1"],
            "excluded": [{"floor": "f2", "reason": "首版无可靠楼梯坐标和二楼主图，不做二维连线，不纳入路线"}],
            "stairs_status": "unresolved_not_guessed",
        },
        "source_coordinate_note": "v2 路线/门/房样本是 1920×1080 全屏坐标；固定槽位是全览面板坐标；raw_canvas_xy 为未吸附原始投影，synthetic_walkable_bridge 为穿墙段的地板内桥点。",
        "coverage_note": "coverage 只表示真实观测，不等于可走区域；walkable 来自独立真实地板掩码，路线不得用 coverage 重画。",
        "nodes": nodes,
        "special_regions": [{
            "id": "statue_hidden_room",
            "name": "雕像隐藏房",
            "source_space": "screen_1920x1080",
            "source_bbox": room_screen,
            "canvas_bbox": room_canvas,
            "evidence": "docs/context/HANDOFF.md：隐藏房范围 (1086,236)-(1180,333)",
        }],
        "route": {
            "source": "logs/route_guide/v2_waypoints.png（右半底→顶）+ logs/route_guide/v2_waypoints.json（左半单程顶→底）+ 净空地板上桥接闭环" if include_right else "logs/route_guide/v2_waypoints.json（D006 旧左半，净空地板上桥接闭环）",
            "closed_loop": True,
            "simple_closed_loop": len(self_intersections) == 0,
            "self_intersection_count": len(self_intersections),
            "self_intersection_pairs": [[int(i), int(j)] for i, j in self_intersections[:32]],
            "loop_pruned_points": len(pruned_points),
            "pruned_source_points": pruned_points,
            "right_half_included": include_right,
            "right_top_split_index": top_split_index,
            "bridge_to_top_px": bridge_to_top_px,
            "bridge_points_inserted": bridge_points,
            "bridge_points_retained": bridge_points_retained,
            "bridge_points_pruned": bridge_points_pruned,
            "spacing_median_px": float(np.median(spacings)),
            "spacing_max_px": max(spacings),
            "wall_crossing_segments": len(wall_crossing),
            "waypoints": waypoints,
            "d006": {"include_right_half": include_right,
                     "config_switch": "MASTER_MAP['include_right_half']",
                     "simple_closed_loop_supported": len(self_intersections) == 0,
                     "self_intersection_count": len(self_intersections),
                     "note": "旧左半原始点序是同一条走廊的往返采样，单独闭合必然自重叠；不用于默认主路线。" if not include_right else ""},
        },
        "unresolved": [
            "楼梯与二楼：无可靠坐标和主图，首版明确排除；不得把楼梯当二维节点连线。",
            "门两侧拓扑、节点和路线尚未经过 PC 真机闭环验收。",
        ],
    }


def render_overlay(master_path, annotation, output_path):
    image = cv2.imread(str(master_path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"无法读取主图：{master_path}")
    points = np.rint([p["canvas_xy"] for p in annotation["route"]["waypoints"]]).astype(np.int32)
    cv2.polylines(image, [points.reshape(-1, 1, 2)], True, (255, 230, 40), 1, cv2.LINE_AA)
    for region in annotation["special_regions"]:
        x0, y0, x1, y1 = np.rint(region["canvas_bbox"]).astype(int)
        cv2.rectangle(image, (x0, y0), (x1, y1), (0, 215, 255), 1)
    colors = {
        "start": (255, 120, 40), "exit": (80, 230, 80),
        "fixed_slot": (40, 170, 255), "statue": (230, 80, 230), "door": (0, 215, 255),
        "random_chest_room": (80, 255, 160), "no_chest_room": (140, 140, 140),
        "hazard": (30, 60, 255),
    }
    labels = {
        "route_start": "S", "exit": "E", "wood_1": "W1", "wood_2": "W2",
        "mixed_1": "M1", "mixed_2": "M2", "statue": "T", "hidden_room_south": "D",
    }
    for node in annotation["nodes"]:
        x, y = np.rint(node["canvas_xy"]).astype(int)
        color = colors.get(node["kind"], (255, 255, 255))
        cv2.circle(image, (x, y), 5, color, 1, cv2.LINE_AA)
        cv2.putText(image, labels.get(node["id"], node["id"][:3].upper()), (x + 6, y - 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1, cv2.LINE_AA)
    if not cv2.imwrite(str(output_path), image):
        raise OSError(f"写入失败：{output_path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--master-dir", type=Path, default=ROOT / "maps" / "emo_novice")
    parser.add_argument("--route", type=Path, default=ROOT / "logs" / "route_guide" / "v2_waypoints.json")
    args = parser.parse_args()
    meta = json.loads((args.master_dir / "f1_master.json").read_text(encoding="utf-8"))
    route = json.loads(args.route.read_text(encoding="utf-8"))
    walkable = cv2.imread(str(args.master_dir / "f1_walkable.png"), cv2.IMREAD_GRAYSCALE)
    if walkable is None:
        raise ValueError("缺少 f1_walkable.png；先运行干净主图重建")
    guide_path = ROOT / "logs" / "route_guide" / "v2_waypoints.png"
    right_route = None
    if config.MASTER_MAP.get("include_right_half", True):
        guide = cv2.imread(str(guide_path), cv2.IMREAD_COLOR)
        if guide is None:
            raise ValueError(f"无法读取右半路线证据：{guide_path}")
        right_route = extract_red_route(guide)
    annotation = build_annotation(meta, route, walkable=walkable, right_route=right_route)
    width, height = meta["canvas_size"]
    outside = [p["index"] for p in annotation["route"]["waypoints"]
               if not (0 <= p["canvas_xy"][0] < width and 0 <= p["canvas_xy"][1] < height)]
    annotation["route"]["outside_canvas_indices"] = outside
    distance = cv2.distanceTransform((walkable > 0).astype(np.uint8), cv2.DIST_L2, 5)
    failures = []
    for point in annotation["nodes"] + annotation["route"]["waypoints"]:
        x, y = np.rint(point["canvas_xy"]).astype(int)
        clearance = float(distance[y, x]) if 0 <= x < width and 0 <= y < height else 0.0
        if clearance < config.MASTER_MAP["min_clearance_px"]:
            failures.append({"id": point.get("id", point.get("index")), "clearance_px": clearance})
    annotation["validation"] = {
        "min_clearance_px": config.MASTER_MAP["min_clearance_px"],
        "outside_canvas_count": len(outside),
        "insufficient_clearance_count": len(failures),
        "insufficient_clearance": failures,
        "all_nodes_clear": not failures and not outside,
    }
    if failures or outside:
        raise ValueError(f"路线净空验收失败：{failures[:8]}，画布外 {outside}")
    nodes_path = args.master_dir / "f1_nodes.json"
    overlay_path = args.master_dir / "f1_nodes.png"
    nodes_path.write_text(json.dumps(annotation, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8", newline="\n")
    render_overlay(args.master_dir / "f1_master.png", annotation, overlay_path)
    print(json.dumps({
        "nodes": len(annotation["nodes"]),
        "route_points": len(annotation["route"]["waypoints"]),
        "route_outside_canvas": len(outside),
        "clearance_failures": len(failures),
        "nodes_json": str(nodes_path),
        "overlay": str(overlay_path),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
