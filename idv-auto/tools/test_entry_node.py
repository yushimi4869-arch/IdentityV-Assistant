"""节点 1 离线回归：真实样本 + 输入拒绝 + 异常清理 + 进楼不伪报。

不连接模拟器、不加载原生输入库。缺失实拍样本直接失败，不跳过计数。
运行：工作区 Python tools/test_entry_node.py
"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import config
from core import hud
from core.entry_node import (EntryNode, gate_face_east_deg, seg_circle_clear,
                             tree_skip_to_gate)
from core.map_landmark import MapLandmarkReader
from core.node_nav import MapWalker, keys_for
from core.interact import InteractPolicy
from tasks.states import _Base, READY


def image(rel):
    data = np.fromfile(str(ROOT / rel), dtype=np.uint8)
    frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if frame is None:
        raise AssertionError("实拍样本不可解码：" + rel)
    return frame


class Input:
    def __init__(self):
        self.events = []
        self.held = set()
        self.fail_up = 0

    def key_down(self, key):
        self.events.append(("down", key))
        self.held.add(key)

    def key_up(self, key):
        self.events.append(("up", key))
        if self.fail_up:
            self.fail_up -= 1
            raise RuntimeError("模拟 up 失败")
        self.held.discard(key)

    def key_tap(self, key):
        self.events.append(("tap", key))


class _MotionStub:
    """`KeyMotion.move` 的最小替身：**只发差量**（与生产语义一致）。

    生产 `move(forward, strafe)` = "松掉不再想要的、按下新要的" ——
    行进间保持的测试**必须**用同款语义，否则测不出"松键中断"。
    """

    def __init__(self):
        self.inp = None            # 由测试注入（Input 实例）
        self._held = set()

    def move(self, forward=0, strafe=0, run=False):
        want = set()
        if forward > 0:
            want.add("w")
        elif forward < 0:
            want.add("s")
        if strafe > 0:
            want.add("d")
        elif strafe < 0:
            want.add("a")
        for k in sorted(self._held - want):
            self.inp.key_up(k)
            self._held.discard(k)
        for k in sorted(want - self._held):
            self._held.add(k)
            self.inp.key_down(k)


class Context:
    def __init__(self):
        self.inp = Input()
        self.motion = None
        self.quota = None
        self.strict = False
        self.logs = []
        self.intents = []
        self.map_open = True
        self.frame = np.zeros((8, 8, 3), np.uint8)
        self.position = (900, 540)
        self.map_found = True
        self.offset = (0, 0)
        self.interact_policy = InteractPolicy()

    def log(self, message):
        self.logs.append(message)

    def record_intent(self, *args):
        self.intents.append(args)

    def grab(self):
        return self.frame


class MapReader:
    def __init__(self, ctx):
        self.ctx = ctx

    def is_open(self, frame):
        return self.ctx.map_open

    def read(self, frame):
        p = self.ctx.position
        return dict(found=self.ctx.map_found, player=None if p is None else dict(center=p),
                    chests=[], rooms=[])


class Landmarks:
    def __init__(self, ctx):
        self.ctx = ctx
        self.found = True
        self.frames = []
        self.pins = []
        # ★ 2026-09-30：单锚（`solo`）与沿用（`pinned`）两种读数的开关，
        #   供"哪些读数**不许**建立 pin"的用例使用。
        self.solo = False
        self.pinned = False

    def read(self, frame, map_view, pin=None):
        self.frames.append((frame, map_view))
        self.pins.append(pin)
        return dict(found=self.found, offset=self.ctx.offset, reason="测试锚一致",
                    solo=self.solo, pinned=self.pinned)


class Doors:
    def __init__(self, sequence=()):
        self.sequence = list(sequence)
        self.index = 0

    def read(self, frame):
        if self.index >= len(self.sequence):
            return dict(present=False, active=False, kind=None)
        out = self.sequence[self.index]
        self.index += 1
        return dict(out)


def close_map(ctx, act, log=None):
    ctx.map_open = False
    return True


class LandmarkTests(unittest.TestCase):
    def test_real_outdoor_translation(self):
        rd = MapLandmarkReader()
        samples = [
            ("logs/wasd_map_gt/01_prep_no_player.png", (0, 0)),
            ("logs/wasd_map_gt/02_after_walk_player.png", (0, 0)),
            ("logs/wasd_map_gt/03_cal_w.png", (103, -17.5)),
            ("logs/wasd_map_gt/04_cal_s.png", (103, -17.5)),
            ("logs/wasd_map_gt/05_cal_a.png", (103, -17.5)),
            ("logs/wasd_map_gt/06_cal_d.png", (103, -17.5)),
            ("logs/nav_probe/node_poc_end.png", (103, -18)),
            ("logs/diag/map_live.png", (103, 33)),
        ]
        for rel, offset in samples:
            with self.subTest(sample=rel):
                hit = rd.read(image(rel), {"found": True})
                print(json.dumps(dict(sample=rel, result=hit), ensure_ascii=False))
                self.assertTrue(hit["found"], hit)
                self.assertLessEqual(max(abs(hit["offset"][i] - offset[i]) for i in (0, 1)), 1)
                # ⚠️ 别把门外点写成字面量：2026-09-30 配置把末点从 1238 挪到 1250
                #    （"真机停得过远，向门靠近 12px 再验"）时，这条断言也跟着断言值
                #    一起过期了 ⇒ 8 个样本全红。改成**跟随配置**，配置改了测试不再漂移。
                base = config.ENTRY_NODE["gate_outside_base"]
                self.assertEqual(hit["target"],
                                 (base[0] + hit["offset"][0], base[1] + hit["offset"][1]))

    def test_real_other_maps_rejected(self):
        rd = MapLandmarkReader()
        for rel in ("pngshots/map_f9/map_room_chests.png", "logs/evac_probe/map_00.png",
                    "logs/evac_probe/map_01.png", "logs/evac_probe/map_02.png"):
            with self.subTest(sample=rel):
                hit = rd.read(image(rel), {"found": True})
                print(json.dumps(dict(negative=rel, result=hit), ensure_ascii=False))
                self.assertFalse(hit["found"], hit)
                self.assertIsNone(hit["target"])

    def test_ui_gate_and_wrong_resolution(self):
        rd = MapLandmarkReader()
        self.assertFalse(rd.read(image("logs/wasd_map_gt/01_prep_no_player.png"), {"found": False})["found"])
        self.assertFalse(rd.read(np.zeros((720, 1280, 3), np.uint8), {"found": True})["found"])

    def test_two_anchors_disagree_no_target(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        base = image("logs/wasd_map_gt/01_prep_no_player.png")
        for x, y, w, h, dx in ((1385, 410, 90, 190, -50), (1130, 370, 140, 90, 50)):
            frame[y:y+h, x+dx:x+dx+w] = base[y:y+h, x:x+w]
        hit = MapLandmarkReader().read(frame, {"found": True})
        self.assertFalse(hit["found"], hit)
        self.assertIn("不一致", hit["reason"])
        self.assertIsNone(hit["target"])

    def test_blank_and_missing_template_no_target(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        self.assertFalse(MapLandmarkReader().read(frame, {"found": True})["found"])
        cfg = copy.deepcopy(config.ENTRY_NODE)
        cfg["anchors"][0]["template"] = "templates/does_not_exist.png"
        self.assertFalse(MapLandmarkReader(cfg).read(frame, {"found": True})["found"])

    # ---------------- 2026-09-30：玩家视野扇形盖住地标（真机事故的修法）----------------
    #
    # 现场形状（`logs/_live_frames/frame_00011.png` = 14:45:38，双锚都好）：
    #   角色一路往东走（按 w），**视野扇形**从黄盘朝他面朝的方向伸出 ~100px，
    #   而终点正好在东边 ⇒ 越靠近门，扇形越压在"右墙双门形"上：
    #     响应 0.973 → 0.941（x+80）→ 0.876 ★跌破 0.90（x+90）→ 0.552（x+81，含扇形）
    #   而"喷泉上弧"在西侧、扇形够不着 ⇒ **恒 0.935**（实测 `anchors_independent.txt`）。
    # `read()` 原先在第一个不达标的锚处短路 ⇒ 活着的喷泉锚**根本没人问** ⇒ 整次定位失败。
    def _frame_wedge_over_right_anchor(self):
        """复现失败那一拍：把「黄盘 + 向东的扇形」整块搬到东边 81px。

        ⚠️ 块宽必须**包含扇形**（西 46 / 东 200）：第一版只切 92×92 包住黄盘，
           漏掉扇形 ⇒ 读数假性正常，实验作废。
        """
        base = image("logs/_live_frames/frame_00011.png")
        mr = hud.MapReader()
        cx, cy = mr.read(base)["player"]["center"]
        west, east, hh = 46, 200, 48
        x1, x2 = int(cx - west), int(cx + east)
        y1, y2 = int(cy - hh), int(cy + hh)
        block = base[y1:y2, x1:x2].copy()
        fill = np.median(base[y1:y2, x1 - 340:x2 - 340].reshape(-1, 3),
                         axis=0).astype(np.uint8)
        out = base.copy()
        out[y1:y2, x1:x2] = fill
        nx = x1 + 81
        out[y1:y2, nx:nx + (x2 - x1)] = block
        return out

    def test_pin_none_keeps_original_short_circuit(self):
        """`pin=None` 必须保持旧行为：第一个锚失败就整次失败（D006 回退形状）。

        ⚠️ 2026-09-30：单锚唯一性闸（`solo_anchor_enabled`）也会改写 `pin=None` 这条路，
        所以这里**显式关掉它**才能测到本特性的灰度形状。两个机制各有各的开关、
        各有各的灰度断言（见 `test_solo_off_restores_original_short_circuit`）。
        """
        cfg = copy.deepcopy(config.ENTRY_NODE)
        cfg["solo_anchor_enabled"] = False
        rd = MapLandmarkReader(cfg)
        hit = rd.read(self._frame_wedge_over_right_anchor(), {"found": True})
        self.assertFalse(hit["found"], hit)
        self.assertIn("右墙双门形", hit["reason"])
        self.assertIsNone(hit["target"])
        self.assertFalse(hit.get("pinned", False))

    def test_pin_reuses_verified_offset_when_live_anchor_agrees(self):
        """带 pin 且**存活锚独立点头** ⇒ 沿用已验证的平移量（真机那个失败的修法）。

        断言三点：① 这次定位成立；② offset 就是早先双锚验证过的值（不是重算的）；
                  ③ `pinned=True` 标记出来了（调用方要靠它决定**不许自我刷新**）。
        """
        rd = MapLandmarkReader()
        pin = (103.5, 30.0)
        hit = rd.read(self._frame_wedge_over_right_anchor(), {"found": True}, pin=pin)
        self.assertTrue(hit["found"], hit)
        self.assertTrue(hit["pinned"], hit)
        self.assertEqual(tuple(hit["offset"]), pin)
        base = config.ENTRY_NODE["gate_outside_base"]
        self.assertEqual(hit["target"], (base[0] + pin[0], base[1] + pin[1]))
        self.assertIn("存活锚一致", hit["reason"])

    def test_pin_does_not_rescue_when_viewport_moved(self):
        """**反例（安全阀）**：活锚与旧平移量差得超过容差 ⇒ 仍必须失败，不许猜。

        没有这一条，"沿用旧值"就会在**视窗真的平移过**之后走到错的地方 ——
        而平移恰恰是常态（`node_nav` 顶部 ②④ 有实测：两次开图之间会差 ~103px）。
        """
        rd = MapLandmarkReader()
        pin = (103.5, 30.0)
        dx = int(config.ENTRY_NODE["anchor_agree_px"]) + 8
        moved = np.roll(self._frame_wedge_over_right_anchor(), dx, axis=1)
        hit = rd.read(moved, {"found": True}, pin=pin)
        self.assertFalse(hit["found"], hit)
        self.assertIn("视窗确实动过", hit["reason"])
        self.assertIsNone(hit["target"])

    def test_pin_ignored_on_healthy_double_anchor_frame(self):
        """双锚都好时，offset 由**本帧**算出，`pinned` 保持 False（pin 只是兜底）。"""
        rd = MapLandmarkReader()
        hit = rd.read(image("logs/_live_frames/frame_00011.png"),
                      {"found": True}, pin=(0.0, 0.0))
        self.assertTrue(hit["found"], hit)
        self.assertFalse(hit["pinned"], hit)
        self.assertNotEqual(tuple(hit["offset"]), (0.0, 0.0))

    # ---------------- 2026-09-30 真机（第 6 局）：单锚唯一性闸 ----------------
    #
    # 现场形状（`logs/gate_occlusion/`，**同一次开图**连续帧，双锚 offset 恒定）：
    #   角色一路往东走到门外点，**自己的视野扇形**从黄盘朝前伸出 ~100px，而门正好
    #   在东边 ⇒ 越靠近门，扇形越压在"右墙双门形"上。实测（`logs/_f7_frames/`）：
    #     帧 43 player x=1414 → 右墙 0.977 ✅ ｜ 帧 44 x=1454 → 0.949 ✅
    #     帧 45 x=**1490** → 右墙 **0.548 ❌**（喷泉仍 **0.951 ✅**，offset 两者一致）
    #   ⇒ 门外最后一步**必然**发生（结构性），而 `read()` 在第一个不达标锚处短路
    #     ⇒ 活着的喷泉锚没人问 ⇒ 逼近 3 次全部 `steps=0`，节点白跑。
    #   ⚠️ 也别指望 pin：`_close()` 关图必须清 pin（视窗平移发生在两次开图之间），
    #      而逼近要"关图读提示 → 开图定位"来回切 ⇒ 每次都是新开图，pin 用不上。
    def test_solo_anchor_rescues_at_gate_when_one_anchor_occluded(self):
        """门外被自己扇形遮挡那一帧：**活锚的唯一性**足以单独定位（真机修法）。

        断言四点：① 这次定位成立；② `solo=True` 标记出来（调用方据此不许自我刷新）；
                  ③ offset 是**本帧活锚算的**，与真值 (104,34) 一致（不是沿用旧值）；
                  ④ 被遮挡的右墙锚**没有**拿到 solo 授权（它的 margin 正负样本重叠）。
        """
        rd = MapLandmarkReader()
        hit = rd.read(image("logs/gate_occlusion/outside_occluded.png"), {"found": True})
        print(json.dumps({"solo_rescue": hit}, ensure_ascii=False))
        self.assertTrue(hit["found"], hit)
        self.assertTrue(hit["solo"], hit)
        self.assertFalse(hit["pinned"], hit)      # 本帧算的，不是沿用
        self.assertEqual(tuple(hit["offset"]), (104.0, 34.0), hit)
        base = config.ENTRY_NODE["gate_outside_base"]
        self.assertEqual(hit["target"], (base[0] + 104.0, base[1] + 34.0))
        by_name = {a["name"]: a for a in hit["anchors"]}
        self.assertIsNone(by_name["右墙双门形"]["solo_margin"],
                          "右墙锚正负样本 margin 重叠，绝不许单独定位")
        self.assertIsNotNone(by_name["喷泉上弧定位锚"]["solo_margin"])
        self.assertIn("单锚唯一性达标", hit["reason"])

    def test_solo_anchor_refuses_when_no_margin_anchor(self):
        """**反例（安全阀）**：没有锚达标、或达标锚峰不够独特 ⇒ 仍然失败。

        用局内画面（地图根本没开）当负样本：两锚分数都远低于阈值 ⇒ 不得凭空给目标。
        """
        rd = MapLandmarkReader()
        hit = rd.read(image("logs/gate_occlusion/gate_front_noprompt.png"),
                      {"found": True})
        print(json.dumps({"solo_negative": hit}, ensure_ascii=False))
        self.assertFalse(hit["found"], hit)
        self.assertFalse(hit["solo"], hit)
        self.assertIsNone(hit["target"])

    def test_solo_anchor_rejects_other_maps(self):
        """别的地图（负样本）在单锚闸开启下**依然**必须被拒（不许因为放宽而误定位）。"""
        rd = MapLandmarkReader()
        for rel in ("pngshots/map_f9/map_room_chests.png", "logs/evac_probe/map_00.png",
                    "logs/evac_probe/map_01.png", "logs/evac_probe/map_02.png"):
            with self.subTest(sample=rel):
                hit = rd.read(image(rel), {"found": True})
                self.assertFalse(hit["found"], hit)
                self.assertFalse(hit["solo"], hit)

    # ⚠️ 上面那条**测不到 `solo_margin`**：别的地图的锚**分数本身就不达标**
    #    （0.43/0.53 < 0.90）⇒ 走的是"分数闸"，与唯一性闸无关。
    #    变异 F（把 `solo_margin` 从 0.30 放宽到 0.01）穿过了全部断言 —— 证明这条闸
    #    当时**没有任何用例在守**。下面用一个**分数达标但不独特**的合成帧把它钉死。
    def _ambiguous_peak_frame(self, alpha=0.80, dy=210):
        """造"图案在地图上重复出现"的假峰：把喷泉图案混一份到下方 `dy` 处。

        真实形态 = 墙面砖 / 栅栏 / 同类门窗在地图上重复出现 ⇒ 两个高分峰。
        `alpha` 控制次峰高度：1.0 = 完美复制（两峰等高），越小次峰越低。
        实测（`logs/_mapref/probe_fake_peak.py`，dy=210）：
            alpha=1.00 → margin 0.000 ｜ 0.80 → **0.073** ｜ 0.70 → 0.148 ｜ 0.30 → 0.476
        ⇒ 取 0.80：**分数达标（0.951）但 margin 只有 0.073**，正好落在闸的拒绝区。
        """
        frame = image("logs/gate_occlusion/outside_occluded.png").copy()
        spec = [s for s in config.ENTRY_NODE["anchors"]
                if s["name"] == "喷泉上弧定位锚"][0]
        tpl = cv2.imdecode(np.fromfile(str(ROOT / spec["template"]), dtype=np.uint8),
                           cv2.IMREAD_GRAYSCALE)
        th, tw = tpl.shape
        hit = MapLandmarkReader().read(frame, {"found": True})
        x, y = (int(v) for v in
                [a for a in hit["anchors"] if a["name"] == spec["name"]][0]["top_left"])
        block = frame[y:y + th, x:x + tw].astype(np.float32)
        ny = y + dy
        dst = frame[ny:ny + th, x:x + tw].astype(np.float32)
        frame[ny:ny + th, x:x + tw] = np.clip(
            alpha * block + (1.0 - alpha) * dst, 0, 255).astype(np.uint8)
        return frame

    def test_solo_gate_blocks_ambiguous_peak(self):
        """**唯一性闸本身**：分数达标但峰不独特 ⇒ 必须拒绝单锚定位。

        没有这条，`solo_margin` 就是个**空转的配置**（变异 F 实测穿过了 62 条断言）。
        断言三点：① 该帧上喷泉锚**分数达标**（否则测的还是分数闸，不是唯一性闸）；
                  ② `margin` 确实低于配置阈值（构造有效）；
                  ③ 于是**拒绝**（found=False）。
        """
        frame = self._ambiguous_peak_frame(alpha=0.80)
        hit = MapLandmarkReader().read(frame, {"found": True})
        live = [a for a in hit["anchors"] if a["name"] == "喷泉上弧定位锚"][0]
        self.assertGreaterEqual(live["score"], live["threshold"],
                                "构造无效：这个峰的分数就没达标，测不到唯一性闸")
        self.assertLess(live["margin"], live["solo_margin"],
                        "构造无效：margin 没有低于阈值")
        self.assertFalse(hit["found"], "分数达标但峰不独特，仍被单锚定位了 ⇒ 闸空转")
        self.assertFalse(hit["solo"], hit)

    def test_solo_gate_admits_when_peak_is_unique(self):
        """对照组：同一张合成帧把次峰削掉（alpha 小）⇒ margin 回升 ⇒ 闸**必须**放行。

        与上一条成对：只测"挡住"会让闸退化成"永不放行"，那就等于没这功能。
        """
        frame = self._ambiguous_peak_frame(alpha=0.30)
        hit = MapLandmarkReader().read(frame, {"found": True})
        live = [a for a in hit["anchors"] if a["name"] == "喷泉上弧定位锚"][0]
        self.assertGreaterEqual(live["margin"], live["solo_margin"], live)
        self.assertTrue(hit["found"], hit)
        self.assertTrue(hit["solo"], hit)

    def test_solo_off_restores_original_short_circuit(self):
        """`solo_anchor_enabled=False` ⇒ 与被遮挡帧到来前的行为**逐字节相同**（D006）。

        同样的帧、同样的 `pin=None`：关掉闸就必须在右墙锚处短路失败，
        且**绝不**给出 target —— 这是一行回退的保证。
        """
        cfg = copy.deepcopy(config.ENTRY_NODE)
        cfg["solo_anchor_enabled"] = False
        rd = MapLandmarkReader(cfg)
        hit = rd.read(image("logs/gate_occlusion/outside_occluded.png"), {"found": True})
        self.assertFalse(hit["found"], hit)
        self.assertFalse(hit["solo"], hit)
        self.assertIsNone(hit["target"])
        self.assertIn("右墙双门形", hit["reason"])
        # 关掉闸时：一个锚都不该被"评估到底"——短路在第一个锚，连喷泉锚都不进列表
        self.assertEqual(len(hit["anchors"]), 1, hit)

    def test_solo_margin_threshold_has_headroom(self):
        """唯一性闸的门槛必须有安全余量：**活锚**实测 margin 远高于阈值。

        没有这条，改了阀值/换了模板就可能悄悄把闸放宽到负样本水平（自欺欺人）。
        真机实测（`logs/_mapref/diag_anchor_margin.py`）：
          喷泉上弧 正样本 margin [0.477, 0.477] ｜ 负样本 [0.000, 0.028]
        """
        rd = MapLandmarkReader()
        need = None
        for spec in config.ENTRY_NODE["anchors"]:
            if spec["name"] == "喷泉上弧定位锚":
                need = float(spec["solo_margin"])
        self.assertIsNotNone(need, "喷泉锚必须带 solo_margin 授权")
        hit = rd.read(image("logs/gate_occlusion/outside_occluded.png"), {"found": True})
        live = [a for a in hit["anchors"] if a["name"] == "喷泉上弧定位锚"][0]
        self.assertGreaterEqual(live["margin"], need + 0.10,
                                "活锚 margin 余量不足，闸可能误开或误关：%s" % live)


class WalkerTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Context()
        self.act = _Base().act

    def test_ready_false_zero_input(self):
        walker = MapWalker()
        with patch.dict(READY, motion=False):
            self.assertFalse(walker.pulse(self.ctx, self.act, ["w"], 0))
        self.assertEqual(self.ctx.inp.events, [])
        self.assertTrue(self.ctx.intents)

    def test_observe_or_expired_quota_zero_input(self):
        class Deny:
            def can_act(self):
                return False, "配额/observe 拒绝"
        self.ctx.quota = Deny()
        self.assertFalse(MapWalker().pulse(self.ctx, self.act, ["w"], 0))
        self.assertEqual(self.ctx.inp.events, [])

    def test_quota_expires_during_pulse_releases(self):
        class Expire:
            def __init__(self):
                self.calls = 0
            def can_act(self):
                self.calls += 1
                return self.calls == 1, "脉冲中到期"
        self.ctx.quota = Expire()
        self.assertFalse(MapWalker().pulse(self.ctx, self.act, ["w"], 1))
        self.assertEqual(self.ctx.inp.held, set())
        self.assertIn(("down", "w"), self.ctx.inp.events)

    def test_stop_inside_pulse_releases(self):
        stop = lambda: bool(self.ctx.inp.held)
        self.assertFalse(MapWalker().pulse(self.ctx, self.act, ["w"], 1, stop_check=stop))
        self.assertEqual(self.ctx.inp.held, set())

    def test_up_retry_and_persistent_failure(self):
        self.ctx.inp.fail_up = 1
        walker = MapWalker()
        self.assertTrue(walker.pulse(self.ctx, self.act, ["w"], 0))
        self.assertEqual(self.ctx.inp.held, set())
        self.ctx.inp.fail_up = 10
        with self.assertRaisesRegex(RuntimeError, "松键失败"):
            walker.pulse(self.ctx, self.act, ["w"], 0)
        self.assertIn("w", walker._pending_keys)

    def test_partial_down_failure_releases_all_attempted_keys(self):
        original = self.ctx.inp.key_down
        def fail_after_down(key):
            original(key)
            if key == "a":
                raise RuntimeError("down 已接受后报错")
        self.ctx.inp.key_down = fail_after_down
        with self.assertRaisesRegex(RuntimeError, "down 已接受"):
            MapWalker().pulse(self.ctx, self.act, ["w", "a"], 0)
        self.assertEqual(self.ctx.inp.held, set())

    def test_dynamic_target_and_final_close(self):
        class Reader:
            def __init__(self):
                self.index = 0
            def read(self, frame):
                positions = ((900, 540), (1045, 540), (1190, 540))
                targets = ((1100, 540), (1200, 540), (1200, 540))
                i = min(self.index, 2)
                self.index += 1
                return dict(found=True, player=dict(center=positions[i]), target=targets[i])
        frames = []
        def resolve(frame, data):
            frames.append(frame)
            return data["target"]
        walker = MapWalker(dict(step_sec=0, settle_sec=0, sidestep_sec=0, max_sec=0))
        with patch("core.nav.open_map", return_value=True), patch("core.nav.close_map", return_value=True):
            result = walker.walk_to(self.ctx, self.act, resolve, reader=Reader())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"], 3)
        self.assertTrue(result["map_closed"])
        self.assertEqual(len(frames), 3)
        self.assertEqual(self.ctx.inp.held, set())

    # ---------------- 2026-09-30 真机（第 6 局）：walk_to 的"到位阈值"必须可覆盖 ----------
    # 缺陷形状：`NODE_NAV.arrive_px=40` **大于** `door_approach_px=16` ⇒ 逼近目标一设好
    # 就判"已到达"，`steps=0` 一步都不走。真机日志 22:12:51 的 `steps=0` 就是这个形状
    # （当时先被地标定位失败挡住，所以只看到表象）。
    def _static_reader(self, player, target):
        class Reader:
            def read(self, frame):
                return dict(found=True, player=dict(center=player), target=target)
        return Reader()

    def test_arrive_px_override_lets_short_step_actually_move(self):
        """传小 `arrive_px` ⇒ 40px 内**不会**被当成已到达，真的按了键。"""
        # 玩家在 (1000,540)，目标 (1016,540)：距离 16px
        #   实例默认 arrive_px=40 ⇒ 判"已到达"（steps=0，一键不发）
        reader = self._static_reader((1000, 540), (1016, 540))
        walker = MapWalker(dict(step_sec=0, settle_sec=0, sidestep_sec=0, max_sec=0,
                                arrive_px=40.0))
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=True):
            default = walker.walk_to(self.ctx, self.act, (1016, 540),
                                     reader=reader, open_map=False)
        self.assertTrue(default["ok"], default)
        # ⚠️ `steps` 在**第一次读数**就被置 1（到达判断在其后），所以"一步没走"的正确
        #    信号是**按键事件为空**，不是 `steps==0`（本用例初版就栽在这个误判上）。
        self.assertEqual(self.ctx.inp.events, [], "默认阈值下不该按键（直接判到达）")

        self.ctx.inp.events.clear()
        reader2 = self._static_reader((1000, 540), (1016, 540))
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=True):
            overridden = walker.walk_to(self.ctx, self.act, (1016, 540),
                                        reader=reader2, open_map=False,
                                        arrive_px=4.0, max_steps=3)
        # 4px 阈值下 16px 不算到达 ⇒ 必须真的发键（本用例的核心：**键发出去了**）
        self.assertNotEqual(self.ctx.inp.events, [],
                            "传了小阈值却还是一键不发 ⇒ 覆盖没接线")
        self.assertTrue(any(k == "w" for _, k in self.ctx.inp.events), self.ctx.inp.events)

    def test_arrive_px_default_none_keeps_instance_config(self):
        """`arrive_px=None`（默认）⇒ 用实例配置，行为与改动前逐字节相同（D006）。"""
        reader = self._static_reader((1000, 540), (1030, 540))   # 30px
        walker = MapWalker(dict(step_sec=0, settle_sec=0, sidestep_sec=0, max_sec=0,
                                arrive_px=40.0))
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=True):
            result = walker.walk_to(self.ctx, self.act, (1030, 540),
                                    reader=reader, open_map=False)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.ctx.inp.events, [])

    def test_lost_landmark_or_map_no_movement(self):
        reader = MapReader(self.ctx)
        walker = MapWalker(dict(step_sec=0, settle_sec=0))
        with patch("core.nav.close_map", return_value=True):
            result = walker.walk_to(self.ctx, self.act, lambda f, d: None, reader=reader, open_map=False)
        self.assertFalse(result["ok"])
        self.assertEqual(self.ctx.inp.events, [])
        self.ctx.map_found = False
        with patch("core.nav.close_map", return_value=True):
            result = walker.walk_to(self.ctx, self.act, (1200, 540), reader=reader, open_map=False)
        self.assertFalse(result["ok"])
        self.assertEqual(self.ctx.inp.events, [])

    def test_close_failure_revokes_arrival(self):
        self.ctx.position = (1238, 182)
        with patch("core.nav.close_map", return_value=False):
            result = MapWalker().walk_to(self.ctx, self.act, self.ctx.position,
                                        reader=MapReader(self.ctx), open_map=False)
        self.assertFalse(result["ok"])
        self.assertFalse(result["map_closed"])

    def test_reader_exception_stops_and_closes(self):
        reader = MapReader(self.ctx)
        reader.read = lambda frame: (_ for _ in ()).throw(ValueError("读图失败"))
        with patch("core.nav.close_map", return_value=True) as closed:
            result = MapWalker().walk_to(self.ctx, self.act, (1238, 182),
                                        reader=reader, open_map=False)
        self.assertFalse(result["ok"])
        self.assertTrue(closed.called)
        self.assertEqual(self.ctx.inp.events, [])

    def test_quarantined_capture_never_closes_from_stale_frame(self):
        self.ctx.cap = SimpleNamespace(quarantined=True)
        self.ctx.position = (900, 540)
        with patch("core.nav.close_map") as closed:
            result = MapWalker().walk_to(self.ctx, self.act, (1238, 182),
                                        reader=MapReader(self.ctx), open_map=False)
        closed.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertFalse(result["map_closed"])
        self.assertEqual(self.ctx.inp.events, [])
        self.assertFalse(MapWalker().pulse(self.ctx, self.act, ["w"], 0))
        self.assertEqual(self.ctx.inp.events, [])


class NodeTests(unittest.TestCase):
    def make(self, doors=(), **cfg_changes):
        ctx = Context()
        # ⚠️ 单测**必须自己开闸**：`enabled` 是生产总闸（2026-09-30 因死锁关回 False），
        #    而本类测的是节点**内部**逻辑，不该被生产开关绑架 —— 否则关闸会把
        #    7 条与闸无关的断言一起弄红（本班踩过）。显式 enabled=True 再覆盖。
        # ⚠️ 2026-09-30 新增的方向自校准相位会**先发 w/d 两段探针**，
        #    它会把"这一拍该按什么键"的断言整体前移 ⇒ 既有用例一律显式关掉，
        #    标定本身另立 `CalibrationTests`（否则就是在测两件事）。
        # ⚠️ 本文件既有用例**一律钉 legacy 地标锚行为**（`map_relative_nav_enabled=False`）——
        #   它们的桩（`Landmarks` + `ctx.offset`）就是地标锚语义；相对模式由
        #   `MapRelativeNavTests` 单独覆盖（D006：关掉开关必须逐字节回退）。
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0,
                   settle_sec=0, waypoints_base=((1238, 182),),
                   waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(doors), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)
        return ctx, node, landmarks

    def test_waypoint_uses_same_frame_shift(self):
        ctx, node, landmarks = self.make()
        ctx.offset = (103, -18)
        ctx.position = (1341, 164)
        result = node.tick(ctx, _Base().act)
        self.assertEqual(result["phase"], "close_map")
        self.assertEqual(result["target"], (1341, 164))
        self.assertIs(landmarks.frames[-1][0], ctx.frame)
        self.assertFalse(ctx.entry_node_done)
        self.assertEqual(ctx.inp.events, [])

    # ---------- ★ 2026-10-03 方案 C：走位过程中的 y 软约束（用户拍板 C+A）----------
    def test_gate_align_in_band_is_noop(self):
        """y 在安全带内 ⇒ 不干预，走位目标 y 保持原值（只看 dist 的旧行为）。"""
        ctx, node, landmarks = self.make(
            waypoints_base=((940, 508), (1050, 508)),
            gate_align_enabled=True, gate_align_y=(470.0, 545.0))
        ctx.offset = (0, 0)
        ctx.position = (940, 500)          # base y=500 ∈ [470,545]
        r = node.tick(ctx, _Base().act)
        self.assertNotIn("align_y", r, "在带内不该触发 y 约束")
        self.assertEqual(r["target"][1], 508)

    def test_gate_align_out_of_band_pulls_target_back(self):
        """y 出安全带 ⇒ 走位目标 y 被拉回安全带中心 507.5，并留下 align_y 证据。"""
        ctx, node, landmarks = self.make(
            waypoints_base=((940, 508), (1050, 508)),
            gate_align_enabled=True, gate_align_y=(470.0, 545.0))
        ctx.offset = (0, 0)
        ctx.position = (940, 440)          # base y=440 < 470，出界（= 真机撞墙那一形态）
        r = node.tick(ctx, _Base().act)
        self.assertAlmostEqual(r["target"][1], 507.5,
                               msg="目标 y 必须拉回安全带中心")
        self.assertAlmostEqual(r["align_y"], 440.0)

    def test_gate_align_out_of_band_never_reports_arrived(self):
        """★ 关键：y 出界时**不许**判「到位」，哪怕 x 已压在点上 —— 防"站着吞点"复发。"""
        ctx, node, landmarks = self.make(
            waypoints_base=((940, 508), (1050, 508)),
            gate_align_enabled=True, gate_align_y=(470.0, 545.0))
        ctx.offset = (0, 0)
        ctx.position = (940, 440)          # x 正压点0、y 出界
        r = node.tick(ctx, _Base().act)
        self.assertNotIn("到位", r.get("reason", ""),
                         "y 出界不许判到位：%s" % (r,))
        self.assertEqual(r["waypoint"], 0, "不许推进到下一点")

    def test_gate_align_disabled_is_legacy(self):
        """★ D006 回退：`gate_align_enabled=False` ⇒ 逐字节旧行为（只看 dist）。"""
        ctx, node, landmarks = self.make(
            waypoints_base=((940, 508), (1050, 508)),
            gate_align_enabled=False, gate_align_y=(470.0, 545.0))
        ctx.offset = (0, 0)
        ctx.position = (940, 440)          # 同一帧：y 出界
        r = node.tick(ctx, _Base().act)
        self.assertNotIn("align_y", r, "关闭开关必须完全不干预")
        self.assertEqual(r["target"], (940, 508), "目标不许被改写")

    def test_landmark_disagreement_stops_and_closes(self):
        # b17：生产默认已改成"连续 3 拍读不到才判死"；本条钉的是旧行为 ⇒ 显式关新键。
        ctx, node, landmarks = self.make(landmark_miss_max=1)
        landmarks.found = False
        with patch("core.nav.close_map", side_effect=close_map):
            result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["map_closed"])
        self.assertEqual(ctx.inp.events, [])
        self.assertFalse(ctx.entry_node_done)

    def test_missing_player_no_blind_walk(self):
        ctx, node, _ = self.make()
        ctx.position = None
        with patch("core.nav.close_map", side_effect=close_map):
            for _ in range(3):
                result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(ctx.inp.events, [])

    # ---------------- 2026-09-30：哪些地标读数**不许**建立 pin ----------------
    # 为什么不许：`pin` 的含义是"本次开图已由**双锚**验证过的平移量"。单锚（`solo`）
    # 只有一个锚点头 ⇒ 不能当后续沿用的依据；沿用来的值（`pinned`）更不能自我刷新
    # —— 否则一次沿用会变成下一次沿用的依据，证据链就断了。
    # ⚠️ 这条规则原先**没有任何用例覆盖**（变异测试 C 暴露）：改掉 entry_node 里那句
    #    `and not landmark.get("solo")`，全套 62 条断言照样全绿。
    def test_solo_landmark_does_not_establish_pin(self):
        """单锚读数**不许**写 `_pin`（否则一次单锚会变成下一次沿用的依据）。"""
        ctx, node, landmarks = self.make()
        landmarks.solo = True
        ctx.offset = (104, 34)
        ctx.position = (1238, 182)
        node.tick(ctx, _Base().act)
        self.assertIsNone(node._pin, "单锚读数建立了 pin ⇒ 证据链断裂")

    def test_pinned_landmark_does_not_refresh_pin(self):
        """沿用来的读数（`pinned=True`）**不许**自我刷新（同一条证据链规则）。"""
        ctx, node, landmarks = self.make()
        landmarks.pinned = True
        ctx.offset = (999, 999)
        ctx.position = (1238, 182)
        node._pin = (103, 33)
        node.tick(ctx, _Base().act)
        self.assertEqual(node._pin, (103, 33), "沿用值不得自我刷新")

    def test_double_anchor_landmark_does_establish_pin(self):
        """对照组：严格双锚一致的读数**必须**建立 pin（否则 pin 永远建不起来）。"""
        ctx, node, landmarks = self.make()
        ctx.offset = (103, 33)
        ctx.position = (1238, 182)
        node.tick(ctx, _Base().act)
        self.assertEqual(node._pin, (103, 33), "双锚读数没建立 pin ⇒ pin 永不可用")

    def test_progress_complete_is_not_entered(self):
        gate = dict(present=True, active=False, kind="gate")
        active = dict(gate, active=True)
        gone = dict(present=False, active=False, kind=None)
        ctx, node, _ = self.make(doors=(gate, active, gone, gone))
        ctx.position = (1238, 182)
        with patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act)  # 地图到位
            self.assertFalse(ctx.entry_node_done)
            self.assertEqual(node.tick(ctx, _Base().act)["status"], "at_gate")
            for _ in range(4):
                result = node.tick(ctx, _Base().act, now=100)
        self.assertEqual(result["status"], "interaction_complete")
        self.assertFalse(result["entered"])
        self.assertFalse(ctx.entry_node_done)
        self.assertTrue(ctx.entry_node_interaction_complete)
        self.assertEqual(ctx.inp.events, [("tap", "f")])

    def test_no_ring_observed_cannot_complete(self):
        gate = dict(present=True, active=False, kind="gate")
        ctx, node, _ = self.make(doors=(gate,))
        ctx.position = (1238, 182)
        with patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act)
            node.tick(ctx, _Base().act)
            for _ in range(4):
                result = node.tick(ctx, _Base().act, now=100)
        self.assertEqual(result["status"], "at_gate")
        self.assertFalse(ctx.entry_node_done)
        self.assertFalse(ctx.entry_node_interaction_complete)

    def test_closed_map_must_be_confirmed_before_f(self):
        gate = dict(present=True, active=False, kind="gate")
        ctx, node, _ = self.make(doors=(gate,))
        ctx.position = (1238, 182)
        node.tick(ctx, _Base().act)
        with patch("core.nav.close_map", return_value=True):
            result = node.tick(ctx, _Base().act)  # 返回 True 但地图实际仍开着
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["map_closed"])
        self.assertEqual(ctx.inp.events, [])

    def test_stuck_escape_is_bounded_and_wasd_only(self):
        """卡住后的绕障**必须有界收工**，且**只发 WASD**。

        ⚠️ 2026-09-30 行为变更：原实现是"卡住即 abort、绝不侧移"
        （旧断言 `test_stuck_does_not_send_blind_sidestep` 就是钉这个）。
        真机 + 受控实验证明方向本来就对、卡死是障碍 ⇒ 改成"有界地绕"。
        本条守住**变更后**仍必须成立的两件事（旧值由 `escape_enabled=False` 那条覆盖）：
          · 一定会收工（不无限乱走 —— 当年 Explore 盲扫就是原地打转 5 分钟）；
          · 收工前只发过 WASD（用户：开图时不能移动视角）。
        """
        ctx, node, _ = self.make(max_stuck_steps=2, escape_max_try=2)
        with patch("core.nav.close_map", side_effect=close_map):
            result = None
            for _ in range(20):
                result = node.tick(ctx, _Base().act)
                if result["status"] == "failed":
                    break
        self.assertEqual(result["status"], "failed", "绕障必须有界收工")
        keys = [k for event, k in ctx.inp.events if event in ("down", "tap")]
        self.assertTrue(all(k in ("w", "a", "s", "d") for k in keys), keys)
        self.assertEqual(ctx.inp.held, set())

    def test_permission_denial_never_marks_reached(self):
        ctx, node, _ = self.make()
        with patch.dict(READY, motion=False), patch("core.nav.close_map", side_effect=close_map):
            result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(ctx.inp.events, [])
        self.assertFalse(ctx.entry_node_done)

    def test_continuous_hold_no_release_between_steps(self):
        """★★ 2026-10-02（用户："按一下停一下"）：**行进间保持**——方向不变不松键。

        真 Context（`motion` 非 None）走新分支：
          · 第 1 拍：按下 `w`（差量事件）
          · 第 2 拍：方向不变 → **零事件**（W 还按着，这就是"不停"的机制）
          · 结束（abort）→ 必须松干净
        ⚠️ 测试桩 `motion=None` 走旧 pulse（那些断言钉着旧契约）—— 所以这里
           **显式给 motion 桩**。
        """
        ctx, node, _ = self.make()
        ctx.motion = _MotionStub()
        ctx.motion.inp = ctx.inp
        # 喂 3 拍相同方位（方向恒定）→ 行进间保持；第 4 拍起喂"卡死"位置（零位移）
        # 触发卡死路径收尾 → 断言"行进期间没有 up w"（收尾松键是另一件事）。
        positions = [(900, 540), (900, 540), (900, 540), (900, 540),
                     (900, 540), (900, 540), (900, 540), (900, 540)]
        first_up_idx = None
        for i, p in enumerate(positions):
            ctx.calib_positions = [p]
            before = len(ctx.inp.events)
            node.tick(ctx, _Base().act)
            ups_now = [k for e, k in ctx.inp.events[before:] if e == "up"]
            if "w" in ups_now and first_up_idx is None:
                first_up_idx = i
        downs = [k for e, k in ctx.inp.events if e == "down"]
        self.assertTrue(downs, "至少要按下一次（首拍差量）")
        # ★ 核心：**前 3 拍（位置在动之前）绝不允许松 w** —— 松了就是"停一下"。
        self.assertTrue(first_up_idx is None or first_up_idx >= 3,
                        f"行进中（前3拍）就松了 w ⇒ 一顿一顿；up_idx={first_up_idx}")
        # 收尾（卡死/abort）→ 必须松干净
        self.assertEqual(ctx.inp.held, set(), "结束必须松干净")

    def test_continuous_changes_direction_sends_delta_only(self):
        """行进间**变向** → 只发差量（松旧按新），不整段重来。"""
        ctx, node, _ = self.make()
        ctx.motion = _MotionStub()
        ctx.motion.inp = ctx.inp
        # 目标先在东（按 w 一路走到），再挪到正北偏很多（y 差巨大）→ 必然换键
        positions = [(900, 540), (940, 540), (940, 540),
                     (940, 300), (940, 260), (940, 220)]
        for p in positions:
            ctx.calib_positions = [p]
            node.tick(ctx, _Base().act)
        downs = [k for e, k in ctx.inp.events if e == "down"]
        ups = [k for e, k in ctx.inp.events if e == "up"]
        self.assertTrue(downs, "至少按过一个键")
        # 变向 ⇒ 键集合变化 ⇒ 必须出现 up（差量语义；一直按住不松=错的）
        self.assertTrue(ups, "变向后必须松掉旧键（差量事件）")

    def test_capture_quarantine_abort_only_releases(self):
        ctx, node, _ = self.make()
        ctx.cap = SimpleNamespace(quarantined=True)
        ctx.inp.key_down("w")
        node.walker._pending_keys.add("w")
        def fail(frame):
            raise TimeoutError("原生采集超时")
        node.map_reader.read = fail
        with patch("core.nav.close_map") as closed:
            result = node.tick(ctx, _Base().act)
        closed.assert_not_called()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["map_closed"])
        self.assertEqual(ctx.inp.held, set())
        self.assertEqual(ctx.inp.events, [("down", "w"), ("up", "w")])

    def test_keyboard_interrupt_releases_and_propagates(self):
        ctx, node, _ = self.make()
        original = ctx.inp.key_down
        def interrupt(key):
            original(key)
            raise KeyboardInterrupt()
        ctx.inp.key_down = interrupt
        with self.assertRaises(KeyboardInterrupt):
            node.tick(ctx, _Base().act)
        self.assertEqual(ctx.inp.held, set())
        self.assertEqual(node.phase, "failed")


class CalibrationTests(unittest.TestCase):
    """★★ 2026-09-30：**每局方向自校准**的回归（修 run 3 事故）。

    这一条覆盖的缺陷形态：固定 `KEY_AXIS`（W→东）只在相机朝向恰好对齐地图轴时成立；
    run 3 里 W 实际朝**东偏北 34°**，脚本"以为在向东、其实斜向东北"，
    两次撞死在同一世界点。⇒ 开图后必须**就地量**本局的 W/D 向量再选键。
    """

    def make(self, positions=None, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=True,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0,
                   settle_sec=0, calib_probe_sec=0,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        ctx.calib_positions = list(positions if positions is not None
                                   else [(900, 540), (947, 553), (934, 631)])

        class CalibReader(MapReader):
            def read(self, frame):
                p = ctx.calib_positions[0] if ctx.calib_positions else None
                return dict(found=True,
                            player=None if p is None else dict(center=p),
                            chests=[], rooms=[])
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=CalibReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        return ctx, node, landmarks

    def drive(self, ctx, node, positions):
        """按拍喂位置并返回逐拍结果。

        ⚠️ 必须**把 `open_map` 那一拍算进去**（它只切相位、不读位置）：
        实际拍序 = ①open_map → 转 calib ②读 P0 按 W ③读 P1 按 D ④读 P2 裁决。
        """
        out = []
        for pos in positions:
            ctx.calib_positions = [pos]
            out.append(node.tick(ctx, _Base().act))
        return out

    def run_calib(self, ctx, node):
        """三拍探针（跳过 open_map 拍）⇒ 标定完成。"""
        return self.drive(ctx, node, [(900, 540), (900, 540),
                                      (947, 553), (934, 631)])

    def test_calibration_measures_vectors_and_enables_autocalibration(self):
        ctx, node, _ = self.make()
        results = self.run_calib(ctx, node)
        self.assertEqual(results[-1]["status"], "running")
        self.assertEqual(node.phase, "walk")
        # POC 形状的 w/d（东偏南 + 右转 90°）
        self.assertIsNotNone(node.walker.vec_w, node._calib_note)
        self.assertIsNotNone(node.walker.vec_d, node._calib_note)
        self.assertAlmostEqual(node.walker.vec_w[0], 47.0)
        self.assertAlmostEqual(node.walker.vec_d[1], 78.0)
        downs = [k for event, k in ctx.inp.events if event == "down"]
        self.assertEqual(downs, ["w", "d"])          # **只有 WASD 探针**
        self.assertEqual(ctx.inp.held, set())        # 探针必须松干净

    def test_calibration_probe_never_turns_view(self):
        """用户明令「打开地图时不能移动视角」——标定探针只许发 WASD。"""
        ctx, node, _ = self.make()
        self.run_calib(ctx, node)
        kinds = {event for event, _ in ctx.inp.events}
        self.assertEqual(kinds, {"down", "up"})
        self.assertEqual([k for _, k in ctx.inp.events], ["w", "w", "d", "d"])

    def test_calibration_uses_declipped_coordinates(self):
        """视窗平移必须扣掉：同一帧 offset 变了，位移读数不能跟着变。"""
        ctx, node, _ = self.make()
        ctx.offset = (100, 50)                       # 去平移后各减 (100,50)
        self.run_calib_offset(ctx, node)

    def run_calib_offset(self, ctx, node):
        self.drive(ctx, node, [(1000, 590), (1000, 590),
                               (1047, 603), (1034, 681)])
        self.assertAlmostEqual(node.walker.vec_w[0], 47.0, places=3)
        self.assertAlmostEqual(node.walker.vec_d[1], 78.0, places=3)

    def test_calibration_failure_falls_back_without_aborting(self):
        """量不出来 ⇒ **换位置重试一次**，仍量不到才**回退固定映射**，绝不 abort。"""
        ctx, node, _ = self.make()
        results = self.drive(ctx, node, [(900, 540)] * 8)     # 位置一直不动
        self.assertEqual(node.phase, "walk")         # 照样往下走
        self.assertNotEqual(results[-1]["status"], "failed")
        self.assertIsNone(node.walker.vec_w)
        self.assertTrue(any("换位置重试" in m for m in ctx.logs), ctx.logs[-4:])
        self.assertTrue(any("回退" in m for m in ctx.logs), ctx.logs[-2:])

    def test_calibration_retry_is_bounded_and_can_be_disabled(self):
        """换位置重试必须**有界**，且能被开关关掉（关掉 ⇒ 立刻回退，省时间）。"""
        ctx, node, _ = self.make(calib_max_retry=0)
        results = self.drive(ctx, node, [(900, 540)] * 4)
        self.assertEqual(node.phase, "walk")
        self.assertIsNone(node.walker.vec_w)
        self.assertFalse(any("换位置重试" in m for m in ctx.logs), ctx.logs[-3:])
        self.assertTrue(any("回退" in m for m in ctx.logs), ctx.logs[-2:])

    def test_calibration_retry_denied_still_does_not_abort(self):
        """★ 重试的"**挪位**"被拦下 ⇒ **仍然只回退，绝不 abort**（红线）。

        ⚠️ 与"常规探针被拦下"区分开：常规探针走 `_pulse`，被拦 → abort
           （与走位相位同处置，见 `test_calibration_denied_by_ready_aborts_not_walks`）。
           实测拍序（`settle_sec=0`）：①open_map ②按W ③按D ④**nudge 挪位** ⑤重试按W
           ⇒ 要拦的是**第 4 拍（index 3）**。
        """
        ctx, node, _ = self.make()
        ctx.calib_positions = [(900, 540)]
        node.tick(ctx, _Base().act)                    # ① open_map → calib
        r = None
        for i in (0, 1, 2):                            # ②③④（第 4 拍 = nudge，要拦）
            if i == 2:
                with patch.dict(READY, motion=False):
                    ctx.calib_positions = [(900, 540)]
                    r = node.tick(ctx, _Base().act)
            else:
                ctx.calib_positions = [(900, 540)]
                r = node.tick(ctx, _Base().act)
        self.assertNotEqual(r["status"], "failed", r)
        self.assertIsNone(node.walker.vec_w)
        self.assertEqual(node.phase, "walk", node.phase)
        self.assertTrue(any("挪位被拦下" in m for m in ctx.logs), ctx.logs[-3:])

    def test_calibration_retry_can_succeed_after_moving(self):
        """★ 换位置后**量到了** ⇒ 用重试的那组读数，不再回退（这条最要紧）。

        拍序（每拍一拍，重试会多消耗一拍）：
          ①open_map ②读 P0 按 W ③读 P1 按 D ④量不到 → nudge ⑤重试读 P0 按 W
          ⑥读 P1 按 D ⑦读 P2 裁决
        """
        ctx, node, _ = self.make()
        ctx.calib_positions = [(900, 540)]
        node.tick(ctx, _Base().act)                    # ① open_map → calib
        for pos in [(900, 540), (900, 540), (900, 540), (900, 540)]:
            ctx.calib_positions = [pos]                # ②③ 量不到 ④nudge ⑤重试 P0
            node.tick(ctx, _Base().act)
        self.assertTrue(any("换位置重试" in m for m in ctx.logs), ctx.logs[-6:])
        for pos in [(947, 553), (934, 631)]:           # ⑥ P1 ⑦ P2 → 裁决
            ctx.calib_positions = [pos]
            node.tick(ctx, _Base().act)
        self.assertIsNotNone(node.walker.vec_w, node._calib_note)
        # ⚠️ 只看**最终裁决**那条（重试那条日志里也含"回退固定映射"字样，别误判）
        finals = [m for m in ctx.logs if m.startswith("[首入节点] 方向标定：")]
        self.assertTrue(finals, ctx.logs[-6:])
        self.assertIn("已启用自校准", finals[-1])
        self.assertNotIn("回退固定映射", finals[-1])

    def test_calibration_skips_when_landmark_missing(self):
        """没有地标锚 ⇒ 位移里可能掺着视窗平移 ⇒ **不敢用**，回退固定映射。"""
        ctx, node, landmarks = self.make()
        landmarks.found = False
        results = self.drive(ctx, node, [(900, 540), (900, 540)])
        self.assertIsNone(node.walker.vec_w)
        self.assertEqual(node.phase, "walk")
        self.assertEqual(results[-1]["status"], "running")
        self.assertTrue(any("地标" in m for m in ctx.logs), ctx.logs[-3:])

    def test_calibration_disabled_matches_old_behaviour(self):
        """`calib_enabled=False` ⇒ 一拍都不发探针，行为与该特性引入前一致（D006）。"""
        ctx, node, _ = self.make(calib_enabled=False)
        with patch("core.nav.open_map", return_value=True):
            result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "running")
        self.assertEqual(node.phase, "walk")
        self.assertEqual(ctx.inp.events, [])

    def test_calibration_denied_by_ready_aborts_not_walks(self):
        """探针被 READY 拦下 ⇒ 与行走相位同一处置（abort），不能假装标定成功。"""
        ctx, node, _ = self.make()
        with patch("core.nav.open_map", return_value=True), \
                patch.dict(READY, motion=False), \
                patch("core.nav.close_map", side_effect=close_map):
            result = node.tick(ctx, _Base().act)
            self.assertEqual(result["status"], "running")
            result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "failed")
        self.assertIsNone(node.walker.vec_w)

    def test_walk_uses_measured_vectors_not_fixed_axis(self):
        """★ 核心回归：W 朝东北（run 3 形状）时，正东目标**必须带 D 纠偏**。

        用固定映射（`keys_for`）会只按 W —— 那正是 run 3 撞墙的按键。
        """
        ctx, node, _ = self.make()
        node.walker.set_vectors((23.3, -15.7), (15.7, 23.3))   # W 角 −34°（东北）
        keys = node.walker.plan(400.0, 0.0, 9.0)
        self.assertIn("d", keys, keys)
        self.assertNotEqual(keys, ["w"])

    def test_walk_falls_back_to_fixed_axis_byte_for_byte(self):
        """未标定 ⇒ `plan` 与**改动前的 `walk_to` 选键逻辑**逐点等价（D006）。

        ⚠️ 不能拿裸 `keys_for` 比：`walk_to` 原逻辑在两轴都进死区时还有一段
           「只修最长轴」的补丁（`plan` 刻意保留），裸 `keys_for` 会返回空列表。
        """
        def legacy(ex, ey, dead):
            keys = keys_for(ex, ey, dead)
            if not keys:
                keys = [keys_for(ex, ey, 0.0)[0 if abs(ex) >= abs(ey) else -1]]
            return keys
        walker = MapWalker()
        for ex, ey in ((100, 0), (-100, 0), (0, -100), (0, 100),
                       (10, 10), (100, 100), (9, 9), (5, -200), (-8, 9)):
            self.assertEqual(walker.plan(ex, ey, 25), legacy(ex, ey, 25),
                             "(%d,%d)" % (ex, ey))

    def test_set_vectors_rejects_half_calibration(self):
        """只给一半向量 ⇒ 必须当成"没标定"（否则 `plan_keys` 静默走回退，调用方误判）。"""
        walker = MapWalker()
        self.assertFalse(walker.set_vectors((10, 0), None))
        self.assertIsNone(walker.vec_w)
        self.assertIsNone(walker.vec_d)


class EscapeTests(unittest.TestCase):
    """★★ 卡死绕障的行为回归（2026-09-30 18:37 真机后新增）。

    覆盖的缺陷形态（真机原样）：角色在 `base(1051,593)` **连续 4 拍零位移**就
    整局 abort —— 而受控实验证明方向本来就对、卡死是**障碍**。
    这里钉三件事：
      ① 卡住 → **进绕障相位**（不再立刻 abort）；
      ② 绕障试步**真的动了** → 回走位；
      ③ 试满上限仍不动 → **仍然 abort**（有界，绝不无限乱走）；
      ④ `escape_enabled=False` → 与改动前逐字节相同（立刻 abort）。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   escape_enabled=True, step_sec=0, min_step_sec=0,
                   gate_max_step_sec=0, settle_sec=0, escape_step_sec=0,
                   # ★ b43：本类钉的是 **b42 及更早**的绕障行为（"动了就算奏效"），
                   #   新判据「朝开口中心推进」由 `EscapePullProgressTests` 独家覆盖。
                   escape_pull_progress_enabled=False,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)              # open_map 拍 → walk
        return ctx, node, landmarks

    def stuck_ticks(self, ctx, node, n, pos=(900, 540)):
        """跑 n 拍"位置不动"（触发卡死判据）。

        ⚠️ 卡死判据要求 `_moved` 为真才累积（见 `_walk_tick`）——
           `_moved` 由**上一拍真的发过键**置位，所以这里自然满足：
           第一拍发键、第二拍起位置不动 ⇒ 逐拍累积 `_stuck`。
        """
        ctx.position = pos
        out = None
        for _ in range(n):
            out = node.tick(ctx, _Base().act)
        return out

    def test_stuck_enters_escape_instead_of_aborting(self):
        """① 卡住 4 拍 → 进 `escape`，**不再**直接 failed。"""
        ctx, node, _ = self.make(max_stuck_steps=3)
        result = self.stuck_ticks(ctx, node, 5)
        self.assertEqual(node.phase, "escape", result)
        self.assertNotEqual(result["status"], "failed")
        self.assertTrue(any("绕障" in m for m in ctx.logs), ctx.logs[-3:])

    def test_escape_success_returns_to_walk(self):
        """② 绕障那一步**真的挪动**了 → 回走位相位。"""
        ctx, node, _ = self.make(max_stuck_steps=3, escape_moved_px=5.0)
        self.stuck_ticks(ctx, node, 6)           # 进 escape，并试出第一步
        self.assertEqual(node.phase, "escape")
        ctx.position = (960, 540)                # 下一拍复读：动了 60px
        result = node.tick(ctx, _Base().act)
        self.assertEqual(node.phase, "walk", result)
        self.assertTrue(any("绕障奏效" in m for m in ctx.logs), ctx.logs[-3:])

    def test_escape_is_bounded_then_aborts(self):
        """③ 试满上限仍不动 → **仍然 abort**（有界，绝不无限乱走）。"""
        ctx, node, _ = self.make(max_stuck_steps=3, escape_max_try=2,
                                 escape_moved_px=999.0)   # 永远算"没动"
        self.stuck_ticks(ctx, node, 6)
        self.assertEqual(node.phase, "escape")
        with patch("core.nav.close_map", side_effect=close_map):
            result = None
            for _ in range(15):
                result = node.tick(ctx, _Base().act)
                if result["status"] == "failed":
                    break
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("绕障", result["reason"])
        self.assertEqual(ctx.inp.held, set())    # 收工必须松键

    @staticmethod
    def pulses(events):
        """把按键事件切成"脉冲"（一次按住的键集合）—— 用于精确断言**发了什么组合**。

        ⚠️ 不能只看 `down` 序列：`w+a` 斜走的 `down w, down a` 与"先按 w 再按 a"
           在事件流上无法区分，必须用 held 集合切脉冲。
        """
        held, out = set(), []
        for ev, k in events:
            if ev == "down":
                if not held:
                    out.append(set())
                held.add(k)
                out[-1].add(k)
            elif ev == "up":
                held.discard(k)
        return [tuple(sorted(s)) for s in out]

    def test_escape_disabled_matches_old_behaviour(self):
        """④ 关掉开关 ⇒ 与改动前逐字节相同：卡住即 abort、**不做任何侧移试探**。"""
        ctx, node, _ = self.make(max_stuck_steps=3, escape_enabled=False)
        with patch("core.nav.close_map", side_effect=close_map):
            result = self.stuck_ticks(ctx, node, 6)
        self.assertEqual(result["status"], "failed")
        self.assertIn("不盲目侧移穿墙", result["reason"])
        # 旧行为 = 走位照旧（会发 w / w+a 等），但**绝不发纯侧移**（那是绕障才有的）
        got = self.pulses(ctx.inp.events)
        self.assertNotIn(("a",), got, got)
        self.assertNotIn(("d",), got, got)
        self.assertNotEqual(node.phase, "escape")
        self.assertEqual(ctx.inp.held, set())

    def test_escape_sends_side_step_when_enabled(self):
        """开着的**对照**：绕障确实会发纯侧移脉冲（证明上一条有区分度）。"""
        ctx, node, _ = self.make(max_stuck_steps=3, escape_max_try=3)
        self.stuck_ticks(ctx, node, 8)
        got = self.pulses(ctx.inp.events)
        self.assertTrue(any(p in (("a",), ("d",)) for p in got),
                        "绕障应当试过纯侧移，实际脉冲=%s" % (got,))

    def test_escape_never_turns_view(self):
        """绕障探针**只许发 WASD**（用户：「打开地图时不能移动视角」）。"""
        ctx, node, _ = self.make(max_stuck_steps=3)
        self.stuck_ticks(ctx, node, 5)
        kinds = {e for e, _ in ctx.inp.events}
        self.assertTrue(kinds <= {"down", "up"}, ctx.inp.events)
        for _e, k in ctx.inp.events:
            self.assertIn(k, ("w", "a", "s", "d"), k)


class EscapeRevisitTests(unittest.TestCase):
    """★★★ 「**同一位置反复卡死**」（2026-10-01 真机后新增）。

    覆盖的缺陷形态（`logs/_speed.log` 00:16:03~00:21:37，真机原样，**同一局 20 轮**）:
        卡住4拍 → 绕障试 a(0px 被墙) → 试 d(**+18px 沿墙滑动**) → 判"奏效"
        → 回走位 → 又用**同一误差向量**朝东撞同一墙角 → 净位移≈0 → 再卡 4 拍 …
    每一轮绕障**都"成功"了**（真动了 18px），可**一步都没离开那个墙角**；
    位置在 base(948,565)/(1037,559) 间摆动，最终耗尽 `max_steps=100` 才 abort。

    ★ 为什么**不**用"到目标距离必须缩短"当判据（设计笔记，别改回去）：
      正当绕障的本质就是"先横向离开障碍再绕过去"，过程中**直线距离本来就会先增大**
      （从障碍正面挪到侧面，到目标的距离必然先涨）。加那条会**误杀正常绕障**。

    本类钉五件事（每条都注明**能抓什么**）：
      ① 同点反复卡死到 `escape_revisit_abort` ⇒ **诚实 abort**（抓"20 轮死循环"）；
      ② 同点第 `escape_revisit_max` 次起 ⇒ 候选里**出现「后退」**（抓用户指定的修法）；
      ③ **未达阈值时行为不变**（抓"过度反应"：单次/两次卡死不该改变轨迹）；
      ④ `escape_revisit_abort_enabled=False` ⇒ 该兜底线失效（回退开关）；
      ⑤ 「后退」脉冲**比普通试探长**（用户：「后退**多一点**」）。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   escape_enabled=True, step_sec=0, min_step_sec=0,
                   gate_max_step_sec=0, settle_sec=0, escape_step_sec=0,
                   # ★ b43：本类钉的是 **b42 及更早**的绕障行为（"动了就算奏效"），
                   #   新判据「朝开口中心推进」由 `EscapePullProgressTests` 独家覆盖。
                   escape_pull_progress_enabled=False,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        # ⚠️ `cfg.update` 必须放最后 ⇒ 用例传的 `escape_step_sec` 等**真的生效**
        #   （否则它被上面那行默认值覆盖，断言读到 0 而以为是"没升级"）
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)              # open_map 拍 → walk
        return ctx, node, landmarks

    def stuck_round(self, ctx, node, pos):
        """一轮"卡死"：在 pos 反复不动，**直到进入 escape 或已经 failed**。

        ⚠️ 步数必须**按相位收敛**，不能写死：卡死判据要累积
           `max_stuck_steps` 拍（配置默认 4），且首拍只建基线不计数
           ⇒ 写死拍数会在改配置时静默失效（本项目踩过"测试值跟配置脱节"）。
        ⚠️ 必须同时接受 `failed`：**达到同点上限那一轮会直接 abort**，
           不会停在 escape —— 只等 escape 会死循环到 helper 超时。
        """
        ctx.position = pos
        for _ in range(40):
            node.tick(ctx, _Base().act)
            if node.phase in ("escape", "failed"):
                return node
        self.fail("在 %s 连卡 40 拍仍未进 escape / failed：%s" % (pos, node.result))

    def finish_round(self, ctx, node, pos, moved_px=18.0):
        """把本轮绕障**走完**：绕障那步"真的动了"（沿墙滑）⇒ 判奏效 ⇒ 回 walk。

        ⚠️ 绕障要**两拍**才收工：第 1 拍发脉冲并记下"试前位置"，
           第 2 拍**复读位置**验证是否真的动了（D008 不盲点）。
           所以这里也按相位收敛，不写死拍数。
        ⚠️ 这是死循环的关键：绕障判"**奏效**"（真的动了 18px），
           可下一轮卡死的位置**还是原处** ⇒ 靠"动没动"永远抓不住。
        """
        self.assertEqual(node.phase, "escape",
                         "finish_round 前应当正处于 escape：%s" % node.result)
        for _ in range(40):
            node.tick(ctx, _Base().act)               # 发试探脉冲
            if node.phase != "escape":
                break
            ctx.position = (pos[0], pos[1] + moved_px)  # 复读：真动了 18px
            node.tick(ctx, _Base().act)               # → 判"奏效" → 回 walk
            if node.phase != "escape":
                break
        self.assertEqual(node.phase, "walk", node.result)
        ctx.position = pos                           # 下一轮又回到原处
        return node

    def crash_round(self, ctx, node, pos):
        """真机那一轮的完整形状：卡死 → 绕障"动了"18px → 回走位（位置没挪窝）。

        ⚠️ 若这一轮**已经 abort**（同点达上限），就直接返回，不再走绕障收尾 ——
           `finish_round` 断言"此刻必须在 escape"，对已 failed 的状态不成立。
        """
        self.stuck_round(ctx, node, pos)
        if node.phase == "failed":
            return node
        self.finish_round(ctx, node, pos)
        return node

    def test_same_spot_repeated_stuck_aborts(self):
        """① 同点反复卡死到上限 ⇒ **诚实 abort**（抓真机 20 轮死循环）。

        没有这条兜底线时：每轮绕障都判"奏效" ⇒ 20 轮全放行 ⇒ 耗尽 100 步上限，
        整节点以"步数达上限"收场（真机原样）。
        """
        ctx, node, _ = self.make(escape_revisit_abort=3,
                                 escape_revisit_recalib_enabled=False)
        with patch("core.nav.close_map", side_effect=close_map):
            for _ in range(8):
                self.crash_round(ctx, node, (900, 540))
                if node.phase == "failed":
                    break
        self.assertEqual(node.phase, "failed",
                         "同点反复卡死必须最终 abort，不能无限绕：%s" % node.result)
        self.assertIn("同一点", node.result["reason"])
        self.assertIn("连续", node.result["reason"])
        # ★ 收工理由必须是「同点反复」，**不是**原来的"步数达上限"——
        #   后者说明兜底线没生效，死循环照样烧完 100 步。
        self.assertNotIn("步数达到上限", node.result["reason"])
        self.assertEqual(ctx.inp.held, set())     # 收工必须松键

    def test_same_spot_recalib_turns_once_before_abort(self):
        """★ 2026-12-19 b41（D006）：abort 前的一次翻盘——关图转身 + 作废标定。

        抓：12-18 夜四连败里标定退化（`只测到 D`/`夹角 17°`）后同点连卡 5 次，
        旧逻辑直接 abort ⇒ 整局 0 收益。新逻辑必须先用掉这一次翻盘名额，
        且**只翻一次**（第二次同点达阈值才诚实 abort）。
        """
        ctx, node, _ = self.make(escape_revisit_abort=3, escape_revisit_max=2)
        with patch("core.nav.close_map", side_effect=close_map):
            node._revisit = 3
            node._escape_spot = (900.0, 540.0)
            node._escape = dict(cands=[], index=0, tried=0, step=0.0,
                                backing=False, max_try=6)
            node._escape_watch = None
            node._revisit_recalib_used = 0
            node._enter_escape(ctx, _Base().act, ("w",), (0.0, -1.0),
                               {"player": (900.0, 540.0), "offset": (0.0, 0.0)})
        self.assertEqual(node._revisit_recalib_used, 1,
                         "同点达阈值必须先翻盘一次：%s" % node.result)
        self.assertEqual(node.phase, "open_map", "翻盘后应重开图重标定")
        self.assertNotEqual(node.phase, "failed")
        self.assertTrue(any("翻盘" in m for m in ctx.logs), ctx.logs[-5:])
        self.assertEqual(ctx.inp.held, set(), "翻盘前必须松键")
        # 第二次同点达阈值：翻盘名额已用 ⇒ 诚实 abort
        with patch("core.nav.close_map", side_effect=close_map):
            node.phase = "walk"
            node._revisit = 3
            node._enter_escape(ctx, _Base().act, ("w",), (0.0, -1.0),
                               {"player": (900.0, 540.0), "offset": (0.0, 0.0)})
        self.assertEqual(node.phase, "failed", "翻盘只给一次，第二次必须 abort")
        self.assertIn("同一点", node.result["reason"])

    def test_backing_appears_on_revisit(self):
        """② 同点第 `escape_revisit_max` 次起 ⇒ 候选里**出现「后退」**。

        ★ 这条钉的是**用户指定的修法**：「但凡后退多一点再对准朝向就绕障成功了」。
        抓：候选序列忘了加倒退（只给侧切 ⇒ 永远贴着墙蹭）。
        """
        ctx, node, _ = self.make(escape_revisit_max=2, escape_revisit_abort=99)
        self.crash_round(ctx, node, (900, 540))          # 第 1 次：不升级
        self.assertFalse(any("升级为后退" in m for m in ctx.logs),
                         "第 1 次同点卡死**不该**就后退（那是过度反应）")
        self.stuck_round(ctx, node, (900, 540))          # 第 2 次：应升级
        self.assertTrue(any("升级为后退" in m for m in ctx.logs), ctx.logs[-4:])
        # ★ 候选里必须真有「后退」= 当前前进键取反的**纯反向单键**
        cands = [list(c) for c in node._escape["cands"]]
        self.assertTrue(node._escape["backing"])
        self.assertTrue(any(len(c) == 1 for c in cands),
                        "升级后应含纯反向单键候选，实际=%s" % (cands,))

    def test_no_reaction_before_threshold(self):
        """③ **未达阈值时行为不变**（抓"过度反应"）。

        单次卡死的候选序列必须与改动前**完全一致**（不含后退）——
        否则"只慢了一拍"的瞬时卡顿会被当成墙角死循环，白退一大步。
        """
        ctx, node, _ = self.make(escape_revisit_max=2, escape_revisit_abort=99,
                                 escape_step_sec=0.6, escape_back_step_sec=1.9)
        self.stuck_round(ctx, node, (900, 540))          # 第 1 次卡死
        self.assertEqual(node.phase, "escape")
        self.assertFalse(node._escape["backing"],
                         "第 1 次**不许**升级为后退")
        self.assertFalse(any("升级为后退" in m for m in ctx.logs), ctx.logs[-3:])
        # ★ 试步时长必须是**普通**那个（0.6），不能是后退的 1.9 ——
        #   这条同时抓"升级判据写反"（第 1 次就用长脉冲 = 过度反应）
        self.assertEqual(float(node._escape["step"]), 0.6)

    def test_grey_switch_disables_revisit_abort(self):
        """④ `escape_revisit_abort_enabled=False` ⇒ 该兜底线**失效**（回退开关）。

        抓：回退开关写了但没接线（本项目踩过三次"没接线=等于没写"）。
        """
        ctx, node, _ = self.make(escape_revisit_abort=2,
                                 escape_revisit_abort_enabled=False)
        with patch("core.nav.close_map", side_effect=close_map):
            for _ in range(8):
                self.crash_round(ctx, node, (900, 540))
                if node.phase == "failed":
                    break
        # 关掉后**不许**因"同点反复"而收工
        self.assertNotIn("同一点", str(node.result.get("reason", "")))

    def test_backing_pulse_is_longer(self):
        """⑤ 「后退」那一拍脉冲**比普通试探长**（用户：「后退**多一点**」）。"""
        ctx, node, _ = self.make(escape_revisit_max=1, escape_revisit_abort=99,
                                 escape_step_sec=0.7, escape_back_step_sec=1.9)
        self.stuck_round(ctx, node, (900, 540))          # 第 1 次即升级
        self.assertTrue(node._escape["backing"])
        self.assertEqual(float(node._escape["step"]), 1.9)

    def test_revisit_counter_resets_when_moved_away(self):
        """⑥ 真的**挪开**了 ⇒ 计数回到 1（抓"把不同地点的卡死算成同一处"）。

        否则在一条路上连卡几次（每次都在不同石头上）会被误判成"同点死循环"，
        白白提前 abort 交还 —— 那是把能走通的路判死。
        """
        ctx, node, _ = self.make(escape_revisit_abort=3)
        self.stuck_round(ctx, node, (900, 540))
        self.assertEqual(node._revisit, 1)
        self.finish_round(ctx, node, (900, 540))
        # 下一次卡死挪到 500px 之外 ⇒ 必须重新计数（而不是累加到 abort）
        self.stuck_round(ctx, node, (1400, 900))
        self.assertEqual(node._revisit, 1, "换了地点必须重新计数")
        self.assertNotEqual(node.phase, "failed", node.result)


class DoorApproachTests(unittest.TestCase):
    """★★★ 「到门外点后提示不出现 → **有界逼近**」（2026-09-30 第 3 局真机后新增）。

    覆盖的缺陷形态（真机原样）：34 步走到门外点、等满 `door_wait_sec=10s` 全程
    `present=False` → 节点失败。可同一时刻**画面里大门就在正前方**
    （`logs/_mapref/frame44_judge_drawn.png`），门判据区那块实际是**右侧石柱底座**
    （最大亮度 76~120 < 阈值 200）；全帧匹配手形图标最高 0.685 且落在画面顶部
    ⇒ **门提示压根没弹出来**（不是判据位置算错）。

    钉四件事：
      ① 等满后**不再立刻失败**，而是进逼近（`_approach_step`）；
      ② 逼近**有界**：用完全部次数仍无提示 → 诚实失败（绝不无限逼近）；
      ③ 逼近期间**绝不伪报**（没读到 gate 提示就绝不按 F / 绝不置 done）；
      ④ 逼近后地图没关掉 → 立刻 abort（不许拿被地图 UI 污染的读数判门）。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                   door_wait_sec=0,          # 立刻触发"等满"分支
                   # ★ b18：本类钉**旧**「3 轮对点逼近」逐字节行为；门口视觉链
                   #   由 `GateVisualDoorTickTests` 单独测（D006 开关显式关）。
                   gate_visual_enabled=False,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)                 # open_map → walk
        ctx.position = (1238, 182)                  # 直接站在门外点
        node.tick(ctx, _Base().act)                 # → close_map
        with patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act)             # → door
        return ctx, node, landmarks

    def test_no_prompt_triggers_bounded_approach(self):
        """① 等满无提示 → 进逼近；② 用尽次数 → 诚实失败（不伪报）。"""
        ctx, node, _ = self.make(door_approach_max=2)
        self.assertEqual(node.phase, "door")
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", side_effect=close_map):
            result = None
            for _ in range(30):
                result = node.tick(ctx, _Base().act)
                if result["status"] == "failed":
                    break
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("逼近", result["reason"])
        self.assertEqual(node._approach_tries, 2, "逼近次数必须受 door_approach_max 限制")
        self.assertFalse(ctx.entry_node_done, "没读到门提示就绝不许置 done")
        self.assertFalse(ctx.entry_node_interaction_complete)
        # **没有按过 F**（没证据不按）
        self.assertNotIn(("tap", "f"), ctx.inp.events)
        self.assertEqual(ctx.inp.held, set())

    def test_approach_never_fakes_entry_without_prompt(self):
        """③ 逼近期间哪怕走到位，只要没有 gate 提示，**绝不**按 F / 置 done。"""
        ctx, node, _ = self.make(door_approach_max=1)
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", side_effect=close_map):
            for _ in range(20):
                r = node.tick(ctx, _Base().act)
                if r["status"] == "failed":
                    break
        self.assertFalse(ctx.entry_node_done)
        self.assertFalse(ctx.entry_node_interaction_complete)
        self.assertNotIn(("tap", "f"), ctx.inp.events)

    def test_approach_disabled_matches_old_behaviour(self):
        """`door_approach_max=0` ⇒ 恢复旧行为：等满即失败（D006 灰度）。"""
        ctx, node, _ = self.make(door_approach_max=0)
        with patch("core.nav.open_map") as opened:
            result = node.tick(ctx, _Base().act)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("禁止伪报进楼", result["reason"])
        opened.assert_not_called()               # 关掉后不该再开图去逼近
        self.assertEqual(node._approach_tries, 0)

    def test_approach_aborts_when_map_not_closed(self):
        """④ 逼近后地图没关掉 ⇒ 立刻 abort（不许拿被地图污染的读数判门）。

        ⚠️ `make()` 已经把前面几步跑完（准备阶段的关图用的是它自己的桩），
           所以进入本用例时**第一次**调 `nav.close_map` 就是**逼近那一步** ⇒
           桩直接返回 False 即可（本用例初版写"只有第一次成功"，恰好反了，
           于是走的是"逼近次数用尽"那条路，**这条分支根本没被覆盖** ——
           变异测试把这个问题抓了出来）。
        """
        ctx, node, _ = self.make(door_approach_max=3)
        self.assertEqual(node.phase, "door")
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=False):
            result = None
            for _ in range(30):
                result = node.tick(ctx, _Base().act)
                if result["status"] == "failed":
                    break
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("未确认关闭", result["reason"])
        self.assertEqual(node._approach_tries, 1, "应该在第一次逼近后就 abort")
        self.assertFalse(ctx.entry_node_done)

    def test_approach_step_requires_map_closed_check(self):
        """④b **接线钉子**：`_approach_step` 里必须有 `map_closed` 检查。

        上一条用例依赖桩的行为；这一条直接扫源码，确保那条检查**存在**，
        不会被静默删掉（变异测试 C 就是这么发现用例没覆盖到的）。
        """
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        # ⚠️ 不能用 `split("def ")[0]` 切函数体 —— `_approach_step` **内部**有
        #    嵌套的 `def resolve(...)`，会把函数体提前截断（本用例初版就栽在这里）。
        body = src.split("def _approach_step", 1)[1]
        end = body.find("\n    def ")
        if end > 0:
            body = body[:end]
        # ⚠️ 必须查**精确那一条**：函数体里别处还有 `map_closed=True`（发布结果时用），
        #    只查 `"map_closed"` 会被它蒙混过关（变异 C 实测）。
        self.assertIn('res.get("map_closed")', body)
        self.assertIn("self.abort(", body)

    def test_approach_step_overrides_walk_to_thresholds(self):
        """④c **接线钉子**：`_approach_step` 必须把三个参数**传进去**。

        为什么要扫源码而不是只靠行为用例：`door_approach_sec` 一度在 config 里
        定义了却**全项目无人引用**（同"没接线 = 等于没写"），行为用例当时也全绿 ——
        因为没人传它，逼近就退回实例默认（`step_sec=1.2` 每拍走 ~39px，对 16px
        的小步是**越冲**）。这三条断言确保"配置 ↔ 代码"真的连上。
        """
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _approach_step", 1)[1]
        end = body.find("\n    def ")
        if end > 0:
            body = body[:end]
        for key, arg in (("door_approach_arrive_px", "arrive_px="),
                         ("door_approach_max_steps", "max_steps="),
                         ("door_approach_sec", "step_sec=")):
            with self.subTest(config_key=key):
                self.assertIn(key, body, "%s 没被逼近用上（配置空转）" % key)
                self.assertIn(arg, body, "%s 没接到 walk_to(%s)" % (key, arg))

class EntryWaypointTests(unittest.TestCase):
    """★★★ 首入楼航点接线（2026-10-01，修「墙角死循环」后新增）。

    改动的实质（证据 `tools/diag_waypoint_clear.py`，99 帧室外图计数聚合）：
      内墙 base x=966~971，开口 y=(458,559)、中心≈509；
      玩家锁死于 base(948,565) = **开口下沿外侧约 6px 的墙角**；
      旧路径包络 x∈[640,1055] y∈[495,585] **有墙**（x905~909 y561~584），
      新路径四段包络（635→905→1055→1270→1400，y495~520）**全程无墙**。
    ⇒ 在墙西侧加首点 `(940,508)`，把"斜穿墙角"换成"先对齐开口再平穿"。

    钉四件事（每条注明**能抓什么**）：
      ① 首点存在且 y **与开口中心/门外点同源**（抓"把 y 调歪 ⇒ 又斜穿墙角"）；
      ② 后三点**一个数都没动**（抓"顺手改了真机验证过的值"）；
      ③ 新点**确实被 `_walk_tick` 的路径用上**（抓"改了配置但没接线"）；
      ④ 包络无墙的**结构性判据**仍成立（抓"以后有人把点挪回墙里"）。
    """

    def test_first_waypoint_aligns_with_gap_and_gate(self):
        """① 首点存在，且 y 与 `gate_outside_base[1]` **同值**。

        为什么必须同值：`y=508` 是**两条独立来源**共同指向的走廊轴线 ——
        ① 内墙开口中心实测 ≈509；② 右墙门形列剖面实测门心 y≈508
        （`config.py` 里 `gate_outside_base` 的注释）。
        抓：有人单独调首点的 y ⇒ 航线与开口轴线错开 ⇒ **又变成斜穿墙角**。
        """
        wps = tuple(config.ENTRY_NODE["waypoints_base"])
        gate = tuple(config.ENTRY_NODE["gate_outside_base"])
        self.assertGreaterEqual(len(wps), 4, "必须含新增的对齐首点：%s" % (wps,))
        first = wps[0]
        self.assertEqual(float(first[1]), float(gate[1]),
                         "首点 y 必须与门外点 y 同源（同为 508 一带）：%s" % (wps,))
        self.assertLess(float(first[0]), 966.0,
                        "首点必须在**内墙西侧**（墙 base x=966~971）：%s" % (wps,))
        self.assertLess(float(first[0]), float(wps[1][0]),
                        "首点必须在点0西侧（顺序由西向东）：%s" % (wps,))

    def test_existing_waypoints_unchanged(self):
        """② 后三点**一个数都没动**（真机验证过的路径）。

        抓：修墙角时"顺手"改了 `(1050,508)/(1270,508)/(1395,508)` ——
        那三点是 `cd8d838` 第 7 局真机跑通的，改动会让已验证结论作废。
        """
        wps = tuple(config.ENTRY_NODE["waypoints_base"])
        self.assertEqual(wps[-3:], ((1050, 508), (1270, 508), (1395, 508)), wps)
        self.assertEqual(tuple(config.ENTRY_NODE["gate_outside_base"]),
                         (1395, 508))

    def test_walk_uses_configured_waypoints(self):
        """③ 航点确实被 `_walk_tick` 用上（抓"改了配置但没接线"）。

        本项目已有三次"纯函数写了没接调用点 ⇒ 对主回归完全不可见"的实锤，
        这条就是防它：源码里 `_walk_tick` 必须读 `waypoints_base`。

        ★ 2026-12-20（b45）：路线选择抽进了 `_resolve_path()`（多了 `tree` 一版），
        所以判据改成两条：`_walk_tick` 必须**调用** `_resolve_path()`，
        且 `_resolve_path` 必须真的读 `waypoints_base` / `waypoints_slim` / `waypoints_tree`。
        """
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        body = src.split("def _walk_tick")[1].split("def ")[0]
        self.assertIn("_resolve_path()", body, "行走相位没走路线选择")
        resolver = src.split("def _resolve_path")[1].split("def ")[0]
        for key in ("waypoints_base", "waypoints_slim", "waypoints_tree"):
            self.assertIn(key, resolver, "路线选择没读 %s" % key)

    def test_first_segment_envelope_is_clear_of_walls(self):
        """④ 新首段（西侧→点0）的 y 带**避开了已知那堵墙**。

        结构性判据（来自跨帧实测，不依赖图像）：
          已知旧路径的墙在 y=561~584（x905~909）；
          新首段全程在 y=508 一带 ⇒ **必须明显高于 561**。
        抓：有人把首段 y 调到 561~584 ⇒ 又撞回同一堵墙。
        """
        wps = tuple(config.ENTRY_NODE["waypoints_base"])
        ys = [float(p[1]) for p in wps if float(p[0]) <= 1050]
        self.assertTrue(ys, wps)
        self.assertLess(max(ys), 561.0,
                        "首段 y 越过 561 就撞上实测那堵墙：%s" % (wps,))


class GateRetryAndLiveSnapTests(unittest.TestCase):
    """2026-11-29 进楼门未起进度环兜底重试 F + 全状态机 live_snaps 回归。"""

    def make(self, doors=(), **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                   door_wait_sec=10.0, door_approach_max=0,
                   door_retry_max=3, door_retry_interval_sec=1.5,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(doors), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)                 # open_map → walk
        ctx.position = (1238, 182)                  # 门外点到位
        node.tick(ctx, _Base().act)                 # → close_map
        with patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act)             # → door
        return ctx, node, landmarks

    def test_gate_prompt_persists_without_ring_retries_f_bounded(self):
        gate = dict(present=True, active=False, kind="gate",
                    icon_bright=0.32, ring_bright=0.0, kind_score=0.96)
        ctx, node, _ = self.make(doors=[gate] * 8)
        node.tick(ctx, _Base().act, now=100.0)      # 第1次 F
        f_taps = lambda: [ev for ev in ctx.inp.events if ev == ("tap", "f")]
        self.assertEqual(len(f_taps()), 1)

        r_wait = node.tick(ctx, _Base().act, now=100.8)  # 间隔未到 1.5s，不重试
        self.assertEqual(len(f_taps()), 1)
        self.assertIn("已按 F", r_wait["reason"])

        node.tick(ctx, _Base().act, now=101.6)      # 重试 1/3
        node.tick(ctx, _Base().act, now=103.2)      # 重试 2/3
        node.tick(ctx, _Base().act, now=105.0)      # 重试 3/3
        self.assertEqual(len(f_taps()), 4)
        self.assertEqual(node._door_retries, 3)

        node.tick(ctx, _Base().act, now=107.0)      # 已用满，不再按第 5 次
        node.tick(ctx, _Base().act, now=110.0)
        self.assertEqual(len(f_taps()), 4)

    def test_gate_retry_stops_once_ring_active(self):
        gate = dict(present=True, active=False, kind="gate")
        active = dict(present=True, active=True, kind="gate")
        ctx, node, _ = self.make(doors=[gate, active, gate, gate])
        node.tick(ctx, _Base().act, now=100.0)      # 第1次 F
        node.tick(ctx, _Base().act, now=100.5)      # 看到进度环 → _saw_active=True
        self.assertTrue(node._saw_active)
        node.tick(ctx, _Base().act, now=103.0)      # 环曾起过，哪怕又变 False 也不重试
        node.tick(ctx, _Base().act, now=106.0)
        f_taps = [ev for ev in ctx.inp.events if ev == ("tap", "f")]
        self.assertEqual(len(f_taps), 1)
        self.assertEqual(node._door_retries, 0)

    def test_gate_retry_disabled_d006_rollback(self):
        gate = dict(present=True, active=False, kind="gate")
        ctx, node, _ = self.make(doors=[gate] * 5, door_retry_max=0)
        for t in (100.0, 102.0, 105.0, 108.0):
            node.tick(ctx, _Base().act, now=t)
        f_taps = [ev for ev in ctx.inp.events if ev == ("tap", "f")]
        self.assertEqual(len(f_taps), 1)

    def test_approach_resets_door_sent_so_f_can_fire_again(self):
        gate = dict(present=True, active=False, kind="gate")
        ctx, node, _ = self.make(
            doors=[gate, gate, gate],
            door_wait_sec=0.0,
            door_approach_max=1,
        )
        node.tick(ctx, _Base().act, now=100.0)      # 首次 F
        self.assertTrue(node._door_sent)
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", side_effect=close_map):
            r = node.tick(ctx, _Base().act, now=100.1)  # 未满 1.5s 重试期 → 触发逼近
        self.assertIn("逼近 1 次完成", r["reason"])
        self.assertFalse(node._door_sent)
        self.assertTrue(ctx.interact_policy._door_armed)

        node.tick(ctx, _Base().act, now=102.0)      # 逼近后允许再次按 F
        f_taps = [ev for ev in ctx.inp.events if ev == ("tap", "f")]
        self.assertEqual(len(f_taps), 2)

    def test_main_fsm_live_snap_saves_and_respects_switch(self):
        import main as app_main
        frame = np.zeros((108, 192, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            state = {"count": 0, "last_at": 0.0, "last_state": None}
            with patch.dict(config.GLOBAL_ROUTE, {
                "live_snap_enabled": False,
                "live_snap_dir": tmp,
                "live_snap_interval_sec": 10.0,
                "live_snap_max_files": 5,
            }):
                self.assertFalse(
                    app_main._save_fsm_live_snap(frame, "EntryNode", state, now_ts=100.0))
                self.assertEqual(os.listdir(tmp), [])

            with patch.dict(config.GLOBAL_ROUTE, {
                "live_snap_enabled": True,
                "live_snap_dir": tmp,
                "live_snap_interval_sec": 10.0,
                "live_snap_max_files": 5,
            }):
                self.assertTrue(
                    app_main._save_fsm_live_snap(frame, "EntryNode", state, now_ts=100.0))
                self.assertFalse(
                    app_main._save_fsm_live_snap(frame, "EntryNode", state, now_ts=105.0))
                self.assertTrue(
                    app_main._save_fsm_live_snap(frame, "Explore", state, now_ts=105.0))
                self.assertTrue(
                    app_main._save_fsm_live_snap(frame, "Explore", state, now_ts=116.0))
                files = sorted(os.listdir(tmp))
                self.assertTrue((Path(tmp) / "latest.jpg").exists())
                fsm_jpgs = [f for f in files if "_fsm_" in f and f.endswith(".jpg")]
                self.assertEqual(len(fsm_jpgs), 3)
                self.assertIn("fsm_001_EntryNode", fsm_jpgs[0])
                self.assertIn("fsm_002_Explore", fsm_jpgs[1])


class Fix104517CrossRoundGateAndArmRunTests(unittest.TestCase):
    """104517 第 2 局大门前 36s 不按 F / 开局右键反切奔跑 专项回归（D006 钉住）。"""

    @staticmethod
    def _door_ctx():
        ctx = Context()
        ctx.map_open = False
        ctx.entry_node_done = False
        return ctx

    @staticmethod
    def _dirty_policy(pol):
        pol.indoor = True
        pol.evacuating = False
        pol._door_armed = False
        pol._suppress_until = 999999.0

    def _assert_policy_clean(self, pol):
        self.assertFalse(pol.indoor)
        self.assertFalse(pol.evacuating)
        self.assertTrue(pol._door_armed)
        self.assertEqual(pol._suppress_until, 0.0)

    def test_entry_node_cross_round_stale_indoor_policy_still_presses_gate_f(self):
        class _DoorStub:
            def __init__(self, payload):
                self.payload = dict(payload)

            def read(self, _frame):
                return dict(self.payload)

        door = {"present": True, "kind": "gate", "active": False,
                "icon_bright": 0.30, "ring_bright": 0.0, "kind_score": 0.99}
        ctx = self._door_ctx()
        pol = ctx.interact_policy
        self._dirty_policy(pol)
        node = EntryNode(cfg={"door_retry_max": 0, "door_wait_sec": 999.0},
                         map_reader=MapReader(ctx),
                         landmark_reader=object(),
                         door_reader=_DoorStub(door), log=ctx.log)
        # 生产入口叫 begin()；若将来补 start() 别名则优先走 start。
        start = getattr(EntryNode, "start", EntryNode.begin)
        start(node, ctx)
        self._assert_policy_clean(pol)

        # 第 2 局：模拟跨局残留 indoor=True（但门策略本身仍应允许按大门 F）。
        pol.indoor = True
        records = []

        def act(ctx_, label, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
                if getattr(fn, "__name__", "") == "key_tap":
                    records.append(("key_tap", a[0]))
            return True

        result = node._door_tick(ctx, act, 10.0)
        self.assertFalse(pol.indoor)
        self.assertEqual(result.get("status"), "at_gate")
        self.assertIn(("key_tap", "f"), records)
        self.assertTrue(node._door_sent)

    def test_prepare_enter_and_finish_round_reset_interact_policy(self):
        from tasks.states import Prepare, _finish_round

        ctx = Context()
        pol = ctx.interact_policy
        self._dirty_policy(pol)
        Prepare().enter(ctx)
        self._assert_policy_clean(pol)

        class _Quota:
            round_active = True
            rounds_today = 0

            def end_round(self, **_kw):
                return {"ok": True}

            def effective_max(self):
                return 10

        ctx.quota = _Quota()
        ctx._round_result = {}
        ctx.rounds = 0
        self._dirty_policy(pol)
        _finish_round(ctx)
        self._assert_policy_clean(pol)
        self.assertEqual(ctx.rounds, 1)

    @staticmethod
    def _synth_run_icon(running):
        frame = np.full((1080, 1920, 3), 30, np.uint8)
        frame[1046:1062, 142:158] = (255, 255, 255)
        frame[990:1022, 132:168] = (20, 180, 230) if running else (160, 150, 140)
        return frame

    @classmethod
    def _real_or_synth_frame(cls, name, running):
        root = Path(__file__).resolve().parents[1]
        img = cv2.imread(str(root / "logs" / "live_snaps_20261203_233036" / name))
        return img if img is not None else cls._synth_run_icon(running)

    @staticmethod
    def _arm_ctx(frame):
        clicks = []

        class _Inp:
            pass

        inp = _Inp()

        def right_click(x, y, hold_ms=70):
            clicks.append((int(x), int(y), int(hold_ms)))

        inp.right_click = right_click
        ctx = SimpleNamespace(inp=inp, frame=frame, run_armed=False, clicks=clicks)
        ctx.logs = []
        ctx.log = lambda msg: ctx.logs.append(msg)
        return ctx

    class _ArmHost:
        def __init__(self):
            self._run_icon_reader = None
            self.labels = []

        def act(self, ctx_, label, ready, fn=None, *a, **kw):
            self.labels.append(label)
            if fn is not None:
                fn(*a, **kw)
            return True

    def test_arm_run_skips_right_click_when_run_icon_already_yellow_and_d006(self):
        warm = self._real_or_synth_frame("234019_052_exit_door.jpg", True)
        walk = self._real_or_synth_frame("233554_fsm_013_Loot.jpg", False)
        with patch.dict(config.RUN_ON_ENTRY,
                        dict(enabled=True, check_icon_enabled=True,
                             method="right_click", right_click_xy=(960, 540),
                             right_click_hold_ms=70), clear=True):
            host = self._ArmHost()
            ctx = self._arm_ctx(warm)
            _Base._arm_run(host, ctx)
            self.assertTrue(ctx.run_armed)
            self.assertEqual(ctx.clicks, [])

            host2 = self._ArmHost()
            ctx2 = self._arm_ctx(walk)
            _Base._arm_run(host2, ctx2)
            self.assertTrue(ctx2.run_armed)
            self.assertEqual(ctx2.clicks, [(960, 540, 70)])

            # D006：check_icon_enabled=False 时不看图标，亮黄仍照旧发右键。
            with patch.dict(config.RUN_ON_ENTRY, {"check_icon_enabled": False}):
                host3 = self._ArmHost()
                ctx3 = self._arm_ctx(warm)
                _Base._arm_run(host3, ctx3)
                self.assertTrue(ctx3.run_armed)
                self.assertEqual(ctx3.clicks, [(960, 540, 70)])


class Fix133111MissedRingIndoorProbeTests(unittest.TestCase):
    """★★ 2026-12-04 修 `133111.log`：进楼大门进度环只闪 0.1~0.25s，被主循环整拍漏采。

    事故形状（`logs/local_normal_route_20261204_133111.log` 13:32:57~13:33:20）：
      13:32:59 重试按 F 后角色**已瞬移进楼**（`133309_fsm_013_EntryNode.jpg`
      站在绿0红毯上），但那一拍主循环恰好跳过 `active=True` ⇒ `_saw_active` 恒 False
      ⇒ 节点拒转 `await_confirmation`，在室内连开 4 次图匹配室外锚失败
      （`右墙双门形 0.375 < 0.900`）→ `entry_node_done=False` 退回 Explore 盲扫。

    钉六件事：
      ① 已按 F + 提示连续消失满拍满延迟 + 探图四重阳性 ⇒ 只置门交互完成（不伪报进楼）；
      ② 仍在室外 / 视图不对 / 出口按钮阴性 ⇒ 关图留 at_gate，且**不重复开图**；
      ③ 从未按过 F ⇒ **绝不**触发探图（没证据不探）；
      ④ 探图后关图失败 ⇒ fail-closed abort（status=failed）；
      ⑤ `door_missed_ring_probe_enabled=False` ⇒ 绝不开图（D006 逐字节回退）；
      ⑥ 与 `EntryNodeState` 端到端：探图置位后由 `EntryVerifier` 两帧确认 → 回 Explore。
    """

    class _ProbeMapReader:
        def __init__(self, ctx):
            self.ctx = ctx
            self.found = True
            self.view = "myloc"
            self.score = 0.92
            self.reads = 0

        def is_open(self, frame):
            return self.ctx.map_open

        def read(self, frame):
            self.reads += 1
            player = dict(center=self.ctx.position) if self.ctx.position else None
            return dict(found=self.found, score=self.score, view=self.view,
                        player=player, chests=[], rooms=[])

    class _PanelReader:
        def __init__(self):
            self.found = True
            self.reads = 0

        def read(self, frame):
            self.reads += 1
            center = (1100, 900) if self.found else None
            return dict(found=self.found, score=0.9, center=center, click=center)

    class _VerifyContext(Context):
        """`EntryVerifier` 只认真彩 1920x1080 BGR；探图/确认每拍换新帧。"""

        def grab(self):
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            self.frame = frame
            return frame

    class _IndoorVerifyMapReader:
        def __init__(self):
            self.closed = False
            self.reads = 0

        def is_open(self, frame):
            return not self.closed

        def read(self, frame):
            self.reads += 1
            if self.closed:
                return dict(found=False, score=0.0, view=None, player=None,
                            chests=[], rooms=[])
            return dict(found=True, score=0.96, view="myloc",
                        player=dict(center=(900.0, 540.0)), chests=[], rooms=[])

    class _IndoorVerifyPanelReader:
        def read(self, frame):
            return dict(found=True, score=0.92, center=(1100, 900), click=(1100, 900))

    _GATE = dict(present=True, active=False, kind="gate")
    _GONE = dict(present=False, active=False, kind=None)

    def make(self, doors=(), ctx_cls=Context, **cfg_changes):
        ctx = ctx_cls()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                   door_wait_sec=999.0, door_approach_max=0,
                   door_retry_max=0, door_retry_interval_sec=1.5,
                   door_gone_need=2, door_missed_ring_probe_enabled=True,
                   door_missed_ring_probe_delay_sec=1.0,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        map_reader = self._ProbeMapReader(ctx)
        panel = self._PanelReader()
        node = EntryNode(cfg, map_reader=map_reader, landmark_reader=landmarks,
                         door_reader=Doors(doors), log=ctx.log,
                         panel_reader=panel)
        node.begin(ctx)
        node.tick(ctx, _Base().act)                 # open_map → walk
        ctx.position = (1238, 182)                  # 站在门外点
        node.tick(ctx, _Base().act)                 # → close_map
        with patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act)             # → door
        self.assertEqual(node.phase, "door")
        return ctx, node, landmarks, map_reader, panel

    def test_probe_confirms_indoor_after_missed_ring(self):
        """① 已按 F + 提示连续消失满 2 拍 + 满 1s ⇒ 只读探图，四重阳性才置完成。"""
        ctx, node, landmarks, map_reader, panel = self.make(
            doors=[self._GATE, self._GONE, self._GONE, self._GONE])
        landmarks.found = False                     # 室内：室外锚读不到
        opened = {"n": 0}

        def _open(ctx_, act, log=None):
            opened["n"] += 1
            ctx_.map_open = True
            return True

        with patch("core.nav.open_map", side_effect=_open), \
                patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act, now=100.0)  # 第一次 F
            self.assertTrue(node._door_sent)
            r_gone1 = node.tick(ctx, _Base().act, now=101.0)   # 消失第 1 拍
            self.assertEqual(r_gone1["status"], "at_gate")
            self.assertFalse(node._missed_ring_probed)
            r = node.tick(ctx, _Base().act, now=101.2)          # 第 2 拍 + 满延迟 → 探图

        self.assertEqual(r["status"], "interaction_complete", r)
        self.assertEqual(r["phase"], "await_confirmation")
        self.assertFalse(r["entered"])
        self.assertTrue(r["map_closed"])
        self.assertTrue(ctx.entry_node_interaction_complete)
        self.assertFalse(ctx.entry_node_done, "探图不证明进楼，done 仍须 EntryVerifier")
        self.assertEqual(opened["n"], 1)
        self.assertEqual(node._missed_ring_probe_tries, 1)
        self.assertEqual([ev for ev in ctx.inp.events if ev == ("tap", "f")],
                         [("tap", "f")])

    def test_probe_stays_at_gate_when_still_outdoor_or_view_unknown(self):
        """② 室外锚仍命中 / 出口按钮阴性 / 全览 / 视图未知 ⇒ 留 at_gate 且不重复开图。"""
        cases = (
            ("室外锚仍命中", dict(lm=True, panel=True, view="myloc")),
            ("出口按钮阴性", dict(lm=False, panel=False, view="myloc")),
            ("全览视图", dict(lm=False, panel=True, view="fullview")),
            ("视图未知", dict(lm=False, panel=True, view=None)),
        )
        for label, tweak in cases:
            with self.subTest(case=label):
                ctx, node, landmarks, map_reader, panel = self.make(
                    doors=[self._GATE] + [self._GONE] * 5)
                landmarks.found = tweak["lm"]
                panel.found = tweak["panel"]
                map_reader.view = tweak["view"]
                opened = {"n": 0}

                def _open(ctx_, act, log=None, _c=opened):
                    _c["n"] += 1
                    ctx_.map_open = True
                    return True

                with patch("core.nav.open_map", side_effect=_open), \
                        patch("core.nav.close_map", side_effect=close_map):
                    node.tick(ctx, _Base().act, now=100.0)   # F
                    node.tick(ctx, _Base().act, now=101.0)   # 消失 1 拍
                    r = node.tick(ctx, _Base().act, now=101.2)  # 探图 → 非室内
                    self.assertEqual(r["status"], "at_gate", r)
                    self.assertFalse(ctx.entry_node_interaction_complete)
                    self.assertTrue(node._missed_ring_probed)
                    self.assertEqual(node.phase, "door")
                    self.assertEqual(opened["n"], 1)
                    r2 = node.tick(ctx, _Base().act, now=103.0)
                    self.assertEqual(r2["status"], "at_gate", r2)
                    self.assertEqual(opened["n"], 1, "已探过图不许重复开图")

    def test_never_pressed_f_never_probes(self):
        """③ 从未按过 F（doors 全为空）⇒ 绝不触发探图（没证据不探）。"""
        ctx, node, landmarks, map_reader, panel = self.make(doors=())
        with patch("core.nav.open_map") as opened:
            for t in (100.0, 105.0, 110.0, 120.0):
                r = node.tick(ctx, _Base().act, now=t)
        opened.assert_not_called()
        self.assertEqual(node._missed_ring_probe_tries, 0)
        self.assertFalse(node._missed_ring_probed)
        self.assertFalse(ctx.entry_node_interaction_complete)
        self.assertEqual(r["status"], "at_gate")

    def test_probe_close_failure_fails_closed(self):
        """④ 探图后关图失败 ⇒ fail-closed abort（不许拿开图读数判门）。"""
        ctx, node, landmarks, map_reader, panel = self.make(
            doors=[self._GATE, self._GONE, self._GONE, self._GONE])
        landmarks.found = False
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", return_value=False):
            node.tick(ctx, _Base().act, now=100.0)
            node.tick(ctx, _Base().act, now=101.0)
            r = node.tick(ctx, _Base().act, now=101.2)
        self.assertEqual(r["status"], "failed", r)
        self.assertIn("未能确认关图", r["reason"])
        self.assertFalse(r["map_closed"])
        self.assertFalse(ctx.entry_node_interaction_complete)
        self.assertEqual(node.phase, "failed")

    def test_probe_d006_switch_off_never_opens_map(self):
        """⑤ `door_missed_ring_probe_enabled=False` ⇒ 逐字节旧行为（D006）。"""
        ctx, node, landmarks, map_reader, panel = self.make(
            doors=[self._GATE, self._GONE, self._GONE, self._GONE],
            door_missed_ring_probe_enabled=False)
        landmarks.found = False
        with patch("core.nav.open_map") as opened:
            for t in (100.0, 101.0, 101.2, 103.0):
                r = node.tick(ctx, _Base().act, now=t)
        opened.assert_not_called()
        self.assertFalse(ctx.entry_node_interaction_complete)
        self.assertEqual(node.phase, "door")
        self.assertEqual(r["status"], "at_gate")

    def test_probe_then_entry_verifier_two_frames_completes(self):
        """⑥ 端到端：探图置 `await_confirmation` 后，`EntryVerifier` 两帧确认 → Explore。"""
        from core.entry_verify import EntryVerifier
        from tasks.states import EntryNodeState

        ctx, node, landmarks, map_reader, panel = self.make(
            doors=[self._GATE, self._GONE, self._GONE, self._GONE],
            ctx_cls=self._VerifyContext)
        landmarks.found = False
        opened = {"n": 0}

        def _open(ctx_, act, log=None):
            opened["n"] += 1
            ctx_.map_open = True
            return True

        with patch("core.nav.open_map", side_effect=_open), \
                patch("core.nav.close_map", side_effect=close_map):
            node.tick(ctx, _Base().act, now=100.0)
            node.tick(ctx, _Base().act, now=101.0)
            r = node.tick(ctx, _Base().act, now=101.2)
        self.assertEqual(r["status"], "interaction_complete", r)
        self.assertTrue(ctx.entry_node_interaction_complete)
        self.assertEqual(node.phase, "await_confirmation")

        vr = self._IndoorVerifyMapReader()
        vp = self._IndoorVerifyPanelReader()
        verifier = EntryVerifier(map_reader=vr, panel_reader=vp, log=ctx.log)
        ctx.cap = SimpleNamespace(quarantined=False)
        ctx.entry_node_requested = True
        ctx.entry_node_pending = True
        state = EntryNodeState()
        state.controller = node
        state._last_result = None
        state._verifier = None
        state._verify_stage = "open"
        state._verify_ticks = 0
        state._fails = 0

        def _verify_close(ctx_, act, log=None):
            vr.closed = True
            return True

        results = []
        with patch("core.nav.open_map", return_value=True), \
                patch("core.nav.close_map", side_effect=_verify_close), \
                patch("core.entry_verify.EntryVerifier", return_value=verifier):
            for _ in range(6):
                results.append(state.update(ctx))

        self.assertTrue(ctx.entry_node_done)
        self.assertTrue(ctx.entry_just_finished)
        self.assertEqual(results[-1], "Explore")
        self.assertFalse(ctx.entry_node_requested)
        self.assertFalse(ctx.entry_node_pending)
        self.assertEqual(ctx.inp.events, [("tap", "f")], "确认相位不许再发游戏输入")


class GateVisualDoorTickTests(unittest.TestCase):
    """b18 门口视觉双检（2026-12-06）：棕色门面积判近 → 直接按 F，不再对点奔跑。

    真机事故：`journal_20261206_002557.log` 00:29:05~47，点3 到位但门提示 4s 不弹，
    旧链 3 轮「base+16n / arrive 4px / 0.5s 脉冲」在门口过冲 54px，40 秒白跑。
    """

    @staticmethod
    def _brown_frame(ratio=1.0):
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        if ratio <= 0:
            return frame
        # ROI (360,180,1560,900) 内填棕色，面积占比 = ratio
        h = int(720 * ratio)
        frame[180:180 + h, 360:1560] = (42, 72, 120)
        return frame

    def _node(self, ctx, **cfg):
        node = EntryNode(cfg=cfg, map_reader=MapReader(ctx),
                         landmark_reader=Landmarks(ctx),
                         door_reader=Doors([dict(present=False, active=False,
                                                 kind=None)]),
                         log=ctx.log)
        node.begin(ctx)
        return node

    @staticmethod
    def _act(records):
        def act(ctx_, label, ready, fn=None, *a, **kw):
            if fn is not None:
                fn(*a, **kw)
                if getattr(fn, "__name__", "") == "key_tap":
                    records.append(("tap", a[0]))
            return True
        return act

    def test_near_brown_after_wait_presses_f_without_running(self):
        ctx = Context()
        ctx.map_open = False
        ctx.frame = self._brown_frame(1.0)     # 100% ≥ near_ratio
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_wait_sec=1.0,
                          gate_visual_probe_sec=0.0, door_wait_sec=999.0,
                          door_retry_max=0)
        node._door_t0 = time.monotonic() - 2.0   # 已等满视觉等待
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "at_gate")
        self.assertIn(("tap", "f"), records, "判近必须直接按 F")
        self.assertTrue(node._door_sent)
        self.assertTrue(node._gate_visual_fired)
        self.assertIn("视觉贴门", result.get("reason", ""))

    def test_near_brown_before_wait_does_not_press(self):
        ctx = Context()
        ctx.map_open = False
        ctx.frame = self._brown_frame(1.0)
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_wait_sec=1.2,
                          gate_visual_probe_sec=0.0, door_wait_sec=999.0,
                          door_retry_max=0)
        node._door_t0 = time.monotonic()          # 刚到，没等满
        records = []
        node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertNotIn(("tap", "f"), records)
        self.assertFalse(node._door_sent)

    def test_switch_off_keeps_old_wait_behavior(self):
        ctx = Context()
        ctx.map_open = False
        ctx.frame = self._brown_frame(1.0)     # 就算画面全棕，开关关也不许按
        node = self._node(ctx, gate_visual_enabled=False, door_wait_sec=999.0,
                          door_retry_max=0)
        node._door_t0 = time.monotonic() - 2.0
        records = []
        node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertNotIn(("tap", "f"), records)
        self.assertFalse(node._door_sent)
        self.assertFalse(node._gate_visual_fired)

    def test_far_brown_does_not_press_even_if_wait_full(self):
        ctx = Context()
        ctx.map_open = False
        ctx.frame = self._brown_frame(0.05)    # 5% ≤ far_ratio
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_wait_sec=0.0,
                          gate_visual_probe_sec=0.0, door_wait_sec=0.0,
                          door_retry_max=0, gate_visual_retry_max=0)
        node._door_t0 = time.monotonic() - 2.0
        records = []
        node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertNotIn(("tap", "f"), records, "面积不足不许伪按/伪报")
        self.assertFalse(node._door_sent)


class B21GateVisualAndPosJumpTests(unittest.TestCase):
    """b21（2026-12-06 11:53 局）：门口视觉侧视转向 / 小步上限回落 / 跳变松键。

    真机链条（`journal_20261206_115329.log`）：
      · 11:56:27 行进间按住 `d+w`，离门外点 9px 时单拍跳变 124px（>40）⇒
        旧代码"只重读不决策"却**没松键** ⇒ 角色冲过头丢标记（P0-B）；
      · 第 2 次重试标定 `W=(+5,-14)`（侧身面北看墙），正前方棕色面积 0.5%；
        小步 2 步已到 19.4%（距门 101→53px）却因 `retry_max=1/max_steps=2`
        直接判死（P0-C）。
    """

    @staticmethod
    def _brown_frame(ratio=1.0):
        return GateVisualDoorTickTests._brown_frame(ratio)

    @staticmethod
    def _node(ctx, **cfg):
        """生产默认 + 测试提速（所有等待/脉冲归零），**不裁剪** config 键。"""
        full = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                    enabled=True, calib_enabled=False,
                    step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                    door_wait_sec=999.0, door_retry_max=0,
                    waypoints_base=((1238, 182),), waypoint_set="stable")
        full.update(cfg)
        node = EntryNode(cfg=full, map_reader=MapReader(ctx),
                         landmark_reader=Landmarks(ctx),
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        return node

    @staticmethod
    def _act(records):
        return GateVisualDoorTickTests._act(records)

    def test_config_defaults_and_new_keys(self):
        """① 配置默认值：retry_max=3 / step_max_steps=4 + 9 个新键齐全。"""
        cfg = config.ENTRY_NODE
        self.assertEqual(int(cfg["gate_visual_retry_max"]), 3)
        self.assertEqual(int(cfg["gate_visual_step_max_steps"]), 4)
        expect = {
            "pos_jump_release_keys": True,
            "gate_visual_face_east_enabled": True,
            "gate_visual_face_east_min_deg": 35.0,
            "gate_visual_fallback_approach_enabled": True,
            "explore_indoor_recover_enabled": True,
            "explore_indoor_recover_delay_sec": 2.0,
            "explore_indoor_recover_interval_sec": 15.0,
            "explore_indoor_recover_max_probes": 6,
        }
        for key, val in expect.items():
            with self.subTest(key=key):
                self.assertIn(key, cfg, "b21 新键缺失：%s" % key)
                self.assertEqual(cfg[key], val)

    def test_gate_face_east_deg_quadrants(self):
        """② 纯函数全象限符号：与 `backward_turn_plan` 同号（+ = 右转/顺时针）。"""
        self.assertAlmostEqual(gate_face_east_deg((5, -14)), 70.3, places=1,
                               msg="W=(+5,-14) 朝北偏东 → 右转 +70.3° 面东")
        self.assertAlmostEqual(gate_face_east_deg((0, 1)), -90.0, places=1,
                               msg="W=(0,+1) 朝南 → 左转 -90° 面东")
        self.assertEqual(gate_face_east_deg((1, 0)), 0.0, "已朝东 → 不转")
        # 30° 偏角落在默认 35° 死区内 ⇒ 0；显式放宽 min_deg 后必须给出 30°。
        self.assertEqual(gate_face_east_deg((0.8660254, -0.5)), 0.0)
        self.assertAlmostEqual(gate_face_east_deg((0.8660254, -0.5), min_deg=20.0),
                               30.0, places=1)
        for bad in (None, (), (float("nan"), 1.0), (float("inf"), 0.0), (0.0, 0.0), "x"):
            with self.subTest(bad=bad):
                self.assertEqual(gate_face_east_deg(bad), 0.0)

    def test_side_view_turns_once_to_face_gate(self):
        """③ 侧视（vec_w=(+5,-14) + 棕色 0.5%）→ 单次 turn_deg(+70.3) 且作废向量。"""
        ctx = Context()
        ctx.map_open = False
        ctx.motion = _TurnMotion()
        ctx.frame = self._brown_frame(0.005)     # 0.5%，判远
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_wait_sec=999.0,
                          gate_visual_probe_sec=0.0, door_retry_max=0,
                          gate_visual_face_east_enabled=True,
                          gate_visual_face_east_min_deg=35.0)
        node.walker.vec_w = (5.0, -14.0)
        node._door_t0 = time.monotonic() - 5.0
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "at_gate", result)
        self.assertEqual(len(ctx.motion.turns), 1, "必须且只转一次")
        self.assertAlmostEqual(ctx.motion.turns[0], 70.3, places=1)
        self.assertTrue(node._gate_visual_faced)
        self.assertIsNone(node.walker.vec_w, "旧轴向标定必须作废")
        self.assertIn("面向大门", result.get("reason", ""))
        self.assertTrue(any("gate_visual_face_east" in m for m in ctx.logs),
                        "作废标定必须留日志：%s" % ctx.logs)
        # 第二次：`_gate_visual_faced` 已置位 ⇒ 绝不再转（防转来转去）。
        node._door_t0 = time.monotonic() - 5.0
        node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(len(ctx.motion.turns), 1, "单次到达最多转 1 次")

    def test_side_view_d006_switch_off_never_turns(self):
        """③b D006：`gate_visual_face_east_enabled=False` ⇒ 不转镜头（b18 旧行为）。"""
        ctx = Context()
        ctx.map_open = False
        ctx.motion = _TurnMotion()
        ctx.frame = self._brown_frame(0.005)
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_wait_sec=999.0,
                          gate_visual_probe_sec=0.0, door_retry_max=0,
                          gate_visual_face_east_enabled=False)
        node.walker.vec_w = (5.0, -14.0)
        node._door_t0 = time.monotonic() - 5.0
        node._door_tick(ctx, self._act([]), time.monotonic())
        self.assertEqual(ctx.motion.turns, [])
        self.assertFalse(node._gate_visual_faced)
        self.assertEqual(node.walker.vec_w, (5.0, -14.0))

    def test_visual_approach_clears_pin_and_uses_configured_max_steps(self):
        """④ 小步结束必须清 `_pin`（跨开图不泄漏），且 `max_steps` 吃配置。"""
        for steps_cfg in (4, 2):
            with self.subTest(gate_visual_step_max_steps=steps_cfg):
                ctx = Context()
                ctx.map_open = False
                node = self._node(ctx, gate_visual_enabled=True,
                                  gate_visual_step_max_steps=steps_cfg,
                                  gate_visual_step_px=16.0,
                                  gate_visual_step_sec=0.05, door_retry_max=0)
                node.phase = "door"
                node._pin = (103, -17)
                seen = {}

                def fake_walk_to(ctx_, act, target, **kw):
                    seen.update(kw)
                    return dict(ok=True, steps=2, dist=4.0, map_closed=True, hist=[])

                node.walker.walk_to = fake_walk_to
                node._visual_approach_step(ctx, _Base().act, dict(present=False))
                self.assertIsNone(node._pin, "walk_to(close_map=True) 后 pin 必须立即作废")
                self.assertEqual(seen.get("max_steps"), steps_cfg)
                self.assertEqual(node._gate_visual_tries, 1)

    def test_visual_steps_exhausted_falls_back_to_approach(self):
        """⑤ 视觉小步耗尽仍远 ⇒ 回落 `_approach_step`（不再一锤判死）。"""
        ctx = Context()
        ctx.map_open = False
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_probe_sec=999.0,
                          gate_visual_retry_max=3, gate_visual_wait_sec=0.0,
                          door_wait_sec=0.0, door_retry_max=0, door_approach_max=3,
                          gate_visual_fallback_approach_enabled=True)
        node.phase = "door"
        node._gate_visual_at = time.monotonic()
        node._gate_visual_last = dict(ok=True, ratio=0.05, near=False, far=True,
                                      mid=False, at=time.monotonic())
        node._gate_visual_tries = 3
        node._door_t0 = time.monotonic() - 5.0
        called = {}

        def fake_approach(ctx_, act, door):
            called["n"] = called.get("n", 0) + 1
            return dict(status="at_gate", reason="回落逼近", map_closed=True)

        node._approach_step = fake_approach
        result = node._door_tick(ctx, self._act([]), time.monotonic())
        self.assertEqual(called.get("n"), 1, "耗尽后必须回落传统逼近链")
        self.assertEqual(result.get("status"), "at_gate", result)
        self.assertTrue(any("回落传统逼近链" in m for m in ctx.logs), ctx.logs)

    def test_visual_steps_exhausted_d006_still_aborts(self):
        """⑤b D006：关闭回落 ⇒ 逐字节保持 b18「一锤 abort」。"""
        ctx = Context()
        ctx.map_open = False
        node = self._node(ctx, gate_visual_enabled=True, gate_visual_probe_sec=999.0,
                          gate_visual_retry_max=3, gate_visual_wait_sec=0.0,
                          door_wait_sec=0.0, door_retry_max=0, door_approach_max=3,
                          gate_visual_fallback_approach_enabled=False)
        node.phase = "door"
        node._gate_visual_at = time.monotonic()
        node._gate_visual_last = dict(ok=True, ratio=0.05, near=False, far=True,
                                      mid=False, at=time.monotonic())
        node._gate_visual_tries = 3
        node._door_t0 = time.monotonic() - 5.0
        node._approach_step = lambda *a, **kw: self.fail("D006 关闭时不许回落逼近")
        with patch("core.nav.close_map", side_effect=close_map):
            result = node._door_tick(ctx, self._act([]), time.monotonic())
        self.assertEqual(result.get("status"), "failed", result)
        self.assertIn("不足近阈", result.get("reason", ""))
        self.assertNotIn(("tap", "f"), ctx.inp.events)

    def test_pos_jump_releases_held_keys_and_d006(self):
        """⑥ 跳变拍松键：True 立即松键清空；False（D006）保持旧"继续按住"。"""
        for release in (True, False):
            with self.subTest(pos_jump_release_keys=release):
                ctx = Context()
                motion = _HoldMotion(ctx.inp)
                ctx.motion = motion
                node = self._node(ctx, pos_jump_px=40.0,
                                  pos_jump_release_keys=release,
                                  continuous=True, dead_px=9.0)
                node.tick(ctx, _Base().act)       # open_map → walk
                self.assertEqual(node.phase, "walk")
                # 先真的按住 w+d（走行进间保持的同款差量语义）
                motion.move(forward=1, strafe=1)
                self.assertEqual(ctx.inp.held, {"w", "d"})
                node._held_keys = {"d", "w"}
                node._last_position = (1200.0, 182.0)   # 跳变前基准
                node._approx_n = 0
                ctx.position = (1324.0, 182.0)          # 单拍 +124px > 40
                result = node.tick(ctx, _Base().act)    # 跳变分支：只重读不决策
                self.assertIn("跳变", result.get("reason", ""), result)
                if release:
                    self.assertEqual(ctx.inp.held, set(), "跳变拍必须真的松开 WASD")
                    self.assertEqual(node._held_keys, set())
                else:
                    self.assertEqual(ctx.inp.held, {"w", "d"}, "D006：旧行为保持按住")
                    self.assertEqual(node._held_keys, {"d", "w"})


class B23EntryNodeFixesTests(unittest.TestCase):
    """★ 2026-12-06 b23（全 D006 可回退）：贴门反转报错 / 跳变 dt 自适应 / 短向量纠偏。

    真机链条：门口视觉读数已「近（58% ≥ 45%）」却仍按「不足近阈」abort；
    慢帧 2s 的真走位 100px 被固定 40px 跳变闸误扔；单键短标定（16px）方向误差
    被连续走位放大。
    """

    @staticmethod
    def _brown_frame(ratio=1.0):
        return GateVisualDoorTickTests._brown_frame(ratio)

    @staticmethod
    def _node(ctx, **cfg):
        full = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                    enabled=True, calib_enabled=False,
                    step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                    waypoints_base=((1300, 500),), waypoint_set="stable")
        full.update(cfg)
        node = EntryNode(cfg=full, map_reader=MapReader(ctx),
                         landmark_reader=Landmarks(ctx),
                         door_reader=Doors([dict(present=False, active=False,
                                                 kind=None)]), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)
        return node

    @staticmethod
    def _act(records):
        return GateVisualDoorTickTests._act(records)

    def _door_near_node(self, ctx, **cfg):
        full = dict(gate_visual_enabled=True, gate_visual_probe_sec=999.0,
                    gate_visual_wait_sec=999.0, door_wait_sec=0.0,
                    door_retry_max=0, door_approach_max=3)
        full.update(cfg)
        # begin 首拍要求地图已开（Context 的 is_open 读 map_open），进门相位前再关。
        ctx.map_open = True
        node = self._node(ctx, **full)
        ctx.map_open = False
        node.phase = "door"
        node._gate_visual_at = time.monotonic()
        node._gate_visual_last = dict(ok=True, ratio=0.58, near=True, far=False,
                                      mid=False, at=time.monotonic())
        node._door_t0 = time.monotonic() - 0.5
        return node

    # ------------------------------------------------ ① 贴门 near=True 不再报「不足近阈」
    def test_near_visual_retries_f_once_instead_of_near_abort(self):
        ctx = Context()
        ctx.map_open = False
        node = self._door_near_node(ctx, gate_visual_near_retry_enabled=True)
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "at_gate", result)
        self.assertIn(("tap", "f"), records, "读数为近 ⇒ 必须补按 F，不得 abort")
        self.assertIn("补按", result.get("reason", ""))
        self.assertNotIn("不足近阈", result.get("reason", ""),
                         "near=True 严禁报「不足近阈」")
        self.assertEqual(node._gate_visual_near_retries, 1)
        self.assertTrue(node._door_sent)

    def test_near_visual_exhausted_reports_accurate_reason(self):
        ctx = Context()
        ctx.map_open = False
        node = self._door_near_node(ctx, gate_visual_near_retry_enabled=True,
                                    door_approach_max=3)
        node._gate_visual_near_retries = 1
        node._approach_tries = 3
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "failed", result)
        self.assertIn("视觉已贴门", result.get("reason", ""))
        self.assertIn("禁止伪报进楼", result.get("reason", ""))
        self.assertNotIn("不足近阈", result.get("reason", ""))
        self.assertNotIn(("tap", "f"), records)

    def test_near_visual_d006_off_keeps_old_abort(self):
        ctx = Context()
        ctx.map_open = False
        node = self._door_near_node(ctx, gate_visual_near_retry_enabled=False)
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "failed", result)
        self.assertIn("不足近阈", result.get("reason", ""),
                      "D006 关 ⇒ 逐字节保持 b21 旧报因")
        self.assertNotIn(("tap", "f"), records)

    def test_near_visual_aborts_immediately_when_approach_stuck(self):
        ctx = Context()
        ctx.map_open = False
        node = self._door_near_node(
            ctx,
            gate_visual_near_retry_enabled=True,
            gate_visual_near_abort_on_stuck_approach_enabled=True,
            door_approach_max=3,
        )
        node._gate_visual_near_retries = 1
        node._approach_tries = 1
        node._approach_stuck = True
        records = []
        result = node._door_tick(ctx, self._act(records), time.monotonic())
        self.assertEqual(result.get("status"), "failed", result)
        self.assertIn("视觉已贴门", result.get("reason", ""))
        self.assertIn("仍缺进楼证据", result.get("reason", ""))
        self.assertEqual(node._approach_tries, 1)

    # ------------------------------------------------ ② pos_jump 按真实 dt 自适应
    def _jump_node(self, ctx, **cfg):
        full = dict(pos_jump_px=40.0, pos_jump_dt_px_per_sec=65.0)
        full.update(cfg)
        node = self._node(ctx, **full)
        node._last_position = (1000.0, 500.0)
        node._last_pos_t = time.monotonic()
        node._approx_n = 0
        ctx.position = (1100.0, 500.0)      # 单拍 +100px
        return node

    def test_pos_jump_slow_frame_2s_widens_to_130px(self):
        ctx = Context()
        node = self._jump_node(ctx)
        node._last_pos_t = time.monotonic() - 2.0
        result = node.tick(ctx, _Base().act)
        self.assertNotIn("跳变", result.get("reason", ""),
                         "dt=2.0s ⇒ 上限放宽到 130px，100px 真走位必须接受")
        self.assertEqual(node._last_position, (1100.0, 500.0))
        self.assertEqual(node._approx_n, 0)

    def test_pos_jump_fast_frame_03s_still_blocks_100px(self):
        ctx = Context()
        node = self._jump_node(ctx)
        node._last_pos_t = time.monotonic() - 0.3
        result = node.tick(ctx, _Base().act)
        self.assertIn("跳变", result.get("reason", ""),
                      "常规快拍 <=0.8s 仍严格 40px")
        self.assertEqual(node._approx_n, 1)

    def test_pos_jump_dt_d006_off_keeps_fixed_40px(self):
        ctx = Context()
        node = self._jump_node(ctx, pos_jump_dt_px_per_sec=0.0)
        node._last_pos_t = time.monotonic() - 2.0
        result = node.tick(ctx, _Base().act)
        self.assertIn("跳变", result.get("reason", ""),
                      "D006 0.0 ⇒ 逐字节 b17 固定 pos_jump_px 行为")

    # ------------------------------------------------ ③ 单键短向量在线纠偏
    def _arm_short_w(self, node, ctx):
        node._calib = dict(p0=(500.0, 500.0), p1=(516.0, 500.0),
                           p2=(516.0, 500.0), stage="d")
        node._calib_note = ""
        node._calib_finish(ctx, self._act([]), "两拍实测完成")
        self.assertEqual(node.walker.vec_w, (16.0, 0.0),
                         "单键 W 实测 16px ⇒ 正交基按 right_of(W) 推出")
        self.assertEqual(node.walker.vec_d, (0.0, 16.0))

    def _step(self, node, ctx, last, position, key):
        node._last_position = tuple(float(v) for v in last)
        node._last_pos_t = time.monotonic()
        node._moved = True
        node._last_step_keys = (key,)
        node._approx_n = 0
        ctx.position = tuple(float(v) for v in position)
        return node.tick(ctx, _Base().act)

    def test_short_vec_heal_w_rebuilds_basis_with_measured_step(self):
        from core.node_nav import resolve_vectors
        ctx = Context()
        node = self._node(ctx, calib_short_vec_heal_px=20.0)
        self._arm_short_w(node, ctx)
        self.assertTrue(node._calib_needs_heal, "16px < 20px 且 note 含「只测到」⇒ 布防")
        self._step(node, ctx, (1200.0, 182.0), (1218.0, 206.0), "w")
        self.assertEqual(node.walker.vec_w, (18.0, 24.0))
        self.assertEqual(node.walker.vec_d, resolve_vectors((18.0, 24.0), (0, 0))[1],
                         "vec_d 必须与 resolve_vectors 同符号（right_of(W)）")
        self.assertFalse(node._calib_needs_heal)
        self.assertIn("短向量在线纠偏", "\n".join(ctx.logs))

    def test_short_vec_heal_d_uses_left_of_and_matches_resolve(self):
        from core.node_nav import resolve_vectors
        ctx = Context()
        node = self._node(ctx, calib_short_vec_heal_px=20.0)
        self._arm_short_w(node, ctx)
        node._calib_needs_heal = True       # 直接布防，专测 D 键符号
        self._step(node, ctx, (1200.0, 182.0), (1218.0, 206.0), "d")
        expect_w, expect_d, _note, ok = resolve_vectors((0, 0), (18.0, 24.0))
        self.assertTrue(ok)
        self.assertEqual(node.walker.vec_w, expect_w, "d 实测 ⇒ W = left_of(D)")
        self.assertEqual(node.walker.vec_d, expect_d)
        self.assertEqual(node.walker.vec_w, (24.0, -18.0))

    def test_short_vec_heal_d006_off_disabled(self):
        ctx = Context()
        node = self._node(ctx, calib_short_vec_heal_px=0.0)
        self._arm_short_w(node, ctx)
        self.assertFalse(node._calib_needs_heal, "0.0 ⇒ 关闭在线纠偏")
        self._step(node, ctx, (1200.0, 182.0), (1218.0, 206.0), "w")
        self.assertEqual(node.walker.vec_w, (16.0, 0.0), "D006 关 ⇒ 不改正交基")
        self.assertNotIn("短向量在线纠偏", "\n".join(ctx.logs))

    def test_config_new_keys_defaults(self):
        cfg = config.ENTRY_NODE
        self.assertIs(cfg["gate_visual_near_retry_enabled"], True)
        self.assertEqual(cfg["pos_jump_dt_px_per_sec"], 65.0)
        self.assertEqual(cfg["calib_short_vec_heal_px"], 20.0)


class _TurnMotion:
    """转镜头原语桩：记录每次 `turn_deg`，`turn_ready=True`。"""

    turn_ready = True

    def __init__(self):
        self.turns = []

    def turn_deg(self, deg):
        self.turns.append(float(deg))

    def stop(self):
        pass


class _HoldMotion:
    """行进间保持的最小运动层桩：差量按键 + `stop()` 全松（与生产语义一致）。"""

    turn_ready = True

    def __init__(self, inp):
        self.inp = inp
        self.held = set()

    def move(self, forward=0, strafe=0, run=False):
        want = set()
        if forward > 0:
            want.add("w")
        elif forward < 0:
            want.add("s")
        if strafe > 0:
            want.add("d")
        elif strafe < 0:
            want.add("a")
        for k in sorted(self.held - want):
            self.inp.key_up(k)
            self.held.discard(k)
        for k in sorted(want - self.held):
            self.held.add(k)
            self.inp.key_down(k)

    def stop(self):
        for k in sorted(self.held):
            self.inp.key_up(k)
            self.held.discard(k)

    def turn_deg(self, deg):
        pass


class MapRelativeNavTests(unittest.TestCase):
    """★ 2026-12-19（b42）：室外「**以地图为参考**」的相对定位（一个地标锚都不读）。

    现场：圣诞版本更新后室外**地图**换成雪天特供版，喷泉/右墙这些**装饰**全变 ⇒
    12-19 真机 50 次锚读数（0.463/0.468/0.482/0.837）全低于阈值，整局
    `同帧入口定位失败`；而室外航线本来就是一条直线（y≈508 一路向东）。
    改法：视窗平移量改由**地图上的玩家标记**反推 —— 每次开图首读把「上一次已知的
    base 位置」对齐到当前屏坐标；同一次开图内恒定；关图即作废、下次开图重定标。
    ⚠️ 本类**不经过** `Landmarks` 桩（断言 `frames == []`）—— 相对模式一个锚都不许读。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                   # ★ b43：本类钉的是 **b42** 的相对定位（一个锚都不读），
                   #   「绝对再对齐」由 `MapAbsoluteRealignTests` 独家覆盖。
                   map_absolute_anchor_enabled=False,
                   map_view_offset=None, map_view_offset_tol_px=0.0,
                   waypoints_base=((940, 508),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)          # open_map → walk
        return ctx, node, landmarks

    def test_production_default_is_map_relative(self):
        """生产默认必须走相对模式（用户拍板）；D006 开关与起点基准都在配置里。"""
        self.assertTrue(config.ENTRY_NODE["map_relative_nav_enabled"])
        base = config.ENTRY_NODE["map_relative_start_base"]
        self.assertEqual(len(base), 2)
        self.assertTrue(all(isinstance(v, (int, float)) for v in base),
                        "起点基准必须是两个数（实测出门点 base）")

    def test_first_read_derives_offset_from_start_base_without_anchors(self):
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0))
        ctx.position = (731, 540)            # 12-19 真机标定起点 P0 的屏坐标
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertEqual(tuple(r["target"]), (1043.0, 547.0))   # (940,508) + offset
        self.assertEqual(landmarks.frames, [], "相对模式**一个地标锚都不许读**")
        self.assertIsNone(node._pin, "相对模式不许写地标锚的 pin")
        self.assertEqual(node._rel_base, (628.0, 501.0))

    def test_offset_constant_within_one_opening(self):
        """同一次开图内 offset 恒定（视窗平移只发生在两次开图之间）。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0),
                                         pos_jump_px=1e9)
        ctx.position = (731, 540)
        node.tick(ctx, _Base().act)
        ctx.position = (800, 540)            # 角色真往东走了 69px，视图没动
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertEqual(node._rel_base, (697.0, 501.0), "base 必须跟着玩家标记走")

    def test_close_map_rebases_offset_from_last_base(self):
        """关图作废本次平移量；重开图按「上一拍可信 base」重新定标（视图平移了也不怕）。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0),
                                         pos_jump_px=1e9)
        ctx.position = (731, 540)
        node.tick(ctx, _Base().act)
        self.assertEqual(node._rel_base, (628.0, 501.0))
        with patch("core.nav.close_map", side_effect=close_map):
            self.assertTrue(node._close(ctx, _Base().act))
        self.assertIsNone(node._rel_offset, "关图必须作废本次开图的平移量")
        ctx.map_open = True
        ctx.position = (781, 550)            # 视图平移 (+50,+10)，角色一步没动
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (153.0, 49.0))
        self.assertEqual(tuple(r["target"]), (1093.0, 557.0))
        self.assertEqual(node._rel_base, (628.0, 501.0), "角色没动 ⇒ base 不许变")

    def test_broken_anchors_never_block_navigation(self):
        """雪天版地图：锚全废（`found=False`）也照走 —— 这正是本次改动的目的。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0),
                                         landmark_miss_max=1, pos_jump_px=1e9)
        landmarks.found = False
        ctx.position = (731, 540)
        r = node.tick(ctx, _Base().act)
        self.assertNotEqual(r["status"], "failed", r)
        self.assertEqual(landmarks.frames, [])

    def test_disabled_switch_is_legacy_anchor_path(self):
        """D006：关掉开关 ⇒ 逐字节回退地标锚（照旧读锚、offset 由锚给）。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=False,
                                         landmark_miss_max=1)
        ctx.offset = (103, 39)
        ctx.position = (1043, 547)
        r = node.tick(ctx, _Base().act)
        self.assertTrue(landmarks.frames, "关掉开关必须照旧读地标锚")
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertEqual(tuple(r["target"]), (1043.0, 547.0))
        self.assertIsNone(getattr(node, "_rel_offset", None))

    def test_jump_frame_does_not_move_base_memory(self):
        """位置跳变拍只重读、不决策 ⇒ **不许**把基准带偏（相对模式没有第二个锚纠偏）。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0),
                                         pos_jump_px=40.0,
                                         pos_jump_dt_px_per_sec=0.0)
        ctx.position = (731, 540)
        node.tick(ctx, _Base().act)
        self.assertEqual(node._rel_base, (628.0, 501.0))
        ctx.position = (900, 700)            # 单拍跳 200+px ⇒ 不可信
        r = node.tick(ctx, _Base().act)
        self.assertIn("跳变", r.get("reason", ""))
        self.assertEqual(node._rel_base, (628.0, 501.0), "跳变拍不许改基准")

    def test_reentry_keeps_last_base_instead_of_start_base(self):
        """重试/重入沿用上一拍 base —— 角色已经走过一段，不许把坐标拽回出门点。"""
        ctx, node, landmarks = self.make(map_relative_nav_enabled=True,
                                         map_relative_start_base=(628.0, 501.0),
                                         pos_jump_px=1e9)
        ctx.position = (731, 540)
        node.tick(ctx, _Base().act)          # 本次开图首读：base 必然等于基准
        ctx.position = (800, 540)
        node.tick(ctx, _Base().act)          # 真走 69px ⇒ base (697,501)
        self.assertEqual(node._rel_base, (697.0, 501.0))
        node.begin(ctx)
        self.assertEqual(node._rel_base, (697.0, 501.0))
        self.assertIsNone(node._rel_offset)


class _ProbeLandmarks(Landmarks):
    """带 `probe_anchor` 的桩 —— b43 的相对模式首读会问一次**结构锚**。"""

    def __init__(self, ctx):
        super().__init__(ctx)
        self.probes = []
        self.result = dict(found=False, name="右墙双门形", reason="桩：锚不可用")

    def probe_anchor(self, frame, name=None):
        self.probes.append(name)
        return dict(self.result)


def _anchor_hit(offset=(103.0, 39.0), score=0.93, threshold=0.90, margin=0.12):
    """一条"锚达标"的探针读数（默认就是 12-19/12-20 真机里右墙锚的量级）。"""
    return dict(found=True, name="右墙双门形", score=score, threshold=threshold,
                offset=offset, margin=margin, top_left=(1488, 449), reason="")


class MapAbsoluteRealignTests(unittest.TestCase):
    """★ 2026-12-20（b43）：相对定位首读的**绝对再对齐**。

    真机病根（app-20261220 两局都 fail「迷失」）：b42 的 base 在**关图期间**过期
    （角色被 Explore/FollowLine 兜底带走），`begin()` 又把它重置成出门点 ⇒ 首读反推的
    offset 偏 100px 以上（真机出现过 (369,137)/(520,39)/(-65,67)…）⇒ 贴墙卡死。
    b43：首读先问结构锚「右墙双门形」（雪天地图上仍达标）⇒ offset **绝对**；
    锚不可用才回退 base 反推；base 反推与视图先验差 >tol ⇒ 改用先验。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, enabled=True, calib_enabled=False,
                   step_sec=0, min_step_sec=0, gate_max_step_sec=0, settle_sec=0,
                   pos_jump_px=1e9,
                   waypoints_base=((940, 508),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = _ProbeLandmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)          # open_map → walk
        return ctx, node, landmarks

    def test_anchor_beats_drifted_base(self):
        """① 锚可用 ⇒ offset 用**绝对**值，哪怕引擎记的 base 已经被带偏。"""
        ctx, node, landmarks = self.make(
            map_absolute_anchor_enabled=True, map_absolute_anchor_name="右墙双门形",
            map_absolute_anchor_min_margin=0.04,
            map_player_base_bounds=(300.0, 150.0, 1700.0, 950.0),
            map_view_offset=(103.0, 39.0), map_view_offset_tol_px=60.0)
        landmarks.result = _anchor_hit(offset=(103.0, 39.0))
        node._rel_base = (685.0, 298.0)      # 真机 00:56:17 那条被带偏的 base
        ctx.position = (803, 540)            # 角色真在 base(700,501)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertEqual(tuple(r["target"]), (1043.0, 547.0))
        self.assertEqual(landmarks.probes, ["右墙双门形"])
        self.assertTrue(any("绝对锚" in m for m in ctx.logs), ctx.logs[-3:])

    def test_anchor_below_threshold_falls_back_to_base(self):
        """② 锚响应不到自己的阈值 ⇒ 弃用锚，沿用 base 反推（b42 行为）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=True)
        landmarks.result = _anchor_hit(offset=(300.0, 39.0), score=0.87)
        node._rel_base = (628.0, 501.0)
        ctx.position = (731, 540)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0), "必须回退 base 反推")

    def test_weak_peak_margin_falls_back_to_base(self):
        """③ 峰−次峰低于下限 ⇒ 疑似假峰，弃用锚（右墙锚历史上不给 solo 授权）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=True,
                                         map_absolute_anchor_min_margin=0.04)
        landmarks.result = _anchor_hit(offset=(300.0, 39.0), margin=0.01)
        node._rel_base = (628.0, 501.0)
        ctx.position = (731, 540)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertTrue(any("疑似假峰" in m for m in ctx.logs), ctx.logs[-3:])

    def test_anchor_implying_out_of_map_player_is_rejected(self):
        """④ 按锚反推的玩家 base 越出室外范围 ⇒ 假峰，弃用锚。"""
        ctx, node, landmarks = self.make(
            map_absolute_anchor_enabled=True,
            map_player_base_bounds=(300.0, 150.0, 1700.0, 950.0))
        landmarks.result = _anchor_hit(offset=(-1200.0, 39.0))   # base x = 1931 ⇒ 越界
        node._rel_base = (628.0, 501.0)
        ctx.position = (731, 540)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertTrue(any("越出室外合法范围" in m for m in ctx.logs), ctx.logs[-3:])

    def test_drifted_base_falls_back_to_view_prior(self):
        """⑤ D006：显式关掉 b58 新开关 ⇒ 旧行为（锚不可用+差>tol ⇒ 套视图先验）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=True,
                                         map_view_offset=(103.0, 39.0),
                                         map_view_offset_tol_px=60.0,
                                         map_view_offset_prefer_base_inversion=False)
        landmarks.result = dict(found=False, reason="桩：锚被玩家扇形挡住")
        node._rel_base = (685.0, 298.0)
        ctx.position = (803, 540)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (103.0, 39.0))
        self.assertTrue(any("改用视图先验" in m for m in ctx.logs), ctx.logs[-3:])

    def test_base_inversion_kept_when_view_panned_b58(self):
        """⑤b b58：锚不可用就信上次可信 base 反推（真机门口视图西移 154px 复原）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=True,
                                         map_view_offset=(103.0, 39.0),
                                         map_view_offset_tol_px=60.0,
                                         map_view_offset_prefer_base_inversion=True)
        landmarks.result = dict(found=False, reason="右墙双门形 响应 0.501 < 0.900")
        node._rel_base = (1374.0, 504.0)      # 门外点前已读到的可信 base
        ctx.position = (1323, 540)            # 重开图视图平移后屏坐标
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (-51.0, 36.0))
        self.assertTrue(any("沿用上次可信 base 反推" in m for m in ctx.logs), ctx.logs[-3:])
        self.assertFalse(any("改用视图先验" in m for m in ctx.logs))

    def test_base_close_to_prior_is_kept(self):
        """⑥ base 反推与先验差 ≤tol ⇒ 沿用 base（视图真的平移了，不能一律拽回先验）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=True,
                                         map_view_offset=(103.0, 39.0),
                                         map_view_offset_tol_px=60.0)
        landmarks.result = dict(found=False, reason="桩：锚不可用")
        node._rel_base = (628.0, 501.0)
        ctx.position = (781, 550)            # 反推 (153,49)，与先验差 50 ≤ 60
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (153.0, 49.0))
        self.assertFalse(any("改用视图先验" in m for m in ctx.logs))

    def test_switch_off_is_b42_byte_for_byte(self):
        """⑦ D006：两个开关都关 ⇒ 逐字节回到 b42（不读锚、纯 base 反推、原日志句）。"""
        ctx, node, landmarks = self.make(map_absolute_anchor_enabled=False,
                                         map_view_offset=None,
                                         map_view_offset_tol_px=0.0)
        node._rel_base = (685.0, 298.0)
        ctx.position = (803, 540)
        r = node.tick(ctx, _Base().act)
        self.assertEqual(tuple(r["offset"]), (118.0, 242.0))
        self.assertEqual(landmarks.probes, [], "D006 关闭时**一个锚都不许读**")
        self.assertTrue(any("− 基准 base(685,298)" in m for m in ctx.logs), ctx.logs[-3:])
        self.assertFalse(any("绝对锚" in m for m in ctx.logs))


class MapLandmarkProbeTests(unittest.TestCase):
    """★ b43：`MapLandmarkReader.probe_anchor` 的边界（它**不许**碰 read() 的证据链）。"""

    def test_probe_rejects_wrong_frame_size(self):
        rd = MapLandmarkReader()
        out = rd.probe_anchor(np.zeros((8, 8, 3), np.uint8), name="右墙双门形")
        self.assertFalse(out["found"])
        self.assertIn("1920x1080", out["reason"])

    def test_probe_unknown_anchor_name(self):
        rd = MapLandmarkReader()
        out = rd.probe_anchor(np.zeros((1080, 1920, 3), np.uint8), name="不存在的锚")
        self.assertFalse(out["found"])
        self.assertIn("不存在的锚", out["reason"])

    def test_probe_never_touches_read_state(self):
        """探针不许写 pin、不许改 read() 的任何状态（read() 回归由 LandmarkTests 守）。"""
        rd = MapLandmarkReader()
        before = getattr(rd, "_pin", None)
        rd.probe_anchor(np.zeros((1080, 1920, 3), np.uint8), name="右墙双门形")
        self.assertEqual(getattr(rd, "_pin", None), before)


class EscapePullProgressTests(unittest.TestCase):
    """★ 2026-12-20（b43）：贴开口边缘时，绕障"奏效"必须是**朝开口中心推进**。

    真机 12-20（app-20261220）：候选沿墙滑动 20~40px 每次都判奏效 → 回走位又撞同一处
    → 同点连卡 5 次才 abort。这里钉：
      ① 横向滑动（朝开口中心 0px）**不算奏效** ⇒ 换下一个候选；
      ② 朝开口中心推进 ≥`escape_pull_progress_px` ⇒ 奏效回走位；
      ③ D006 关闭 ⇒ 逐字节回到 b42（动了就算奏效）。
    """

    def make(self, **cfg_changes):
        ctx = Context()
        cfg = dict(config.ENTRY_NODE, map_relative_nav_enabled=False,
                   enabled=True, calib_enabled=False,
                   escape_enabled=True, step_sec=0, min_step_sec=0,
                   gate_max_step_sec=0, settle_sec=0, escape_step_sec=0,
                   escape_pull_enabled=True, escape_pull_y=508.5,
                   escape_pull_min_px=25.0,
                   waypoints_base=((1238, 182),), waypoint_set="stable")
        cfg.update(cfg_changes)
        landmarks = Landmarks(ctx)
        node = EntryNode(cfg, map_reader=MapReader(ctx), landmark_reader=landmarks,
                         door_reader=Doors(()), log=ctx.log)
        node.begin(ctx)
        node.tick(ctx, _Base().act)          # open_map → walk
        return ctx, node, landmarks

    def stuck_into_escape(self, ctx, node, pos=(900, 540)):
        """在 pos 连卡到进入 escape 并试出第一步（spot y=540 偏离开口中心 31.5px ⇒ 触发拉）。"""
        ctx.position = pos
        for _ in range(6):
            node.tick(ctx, _Base().act)
        self.assertEqual(node.phase, "escape", node.result)

    def test_sideways_slide_is_not_success(self):
        ctx, node, _ = self.make(max_stuck_steps=3, escape_pull_progress_enabled=True,
                                 escape_pull_progress_px=15.0, escape_moved_px=8.0,
                                 escape_max_try=6)
        self.stuck_into_escape(ctx, node)
        ctx.position = (960, 540)            # 横向滑 60px，朝开口中心 **0px**
        node.tick(ctx, _Base().act)
        self.assertEqual(node.phase, "escape", "横向滑动不许判奏效")
        self.assertTrue(any("朝开口中心只推进" in m for m in ctx.logs), ctx.logs[-3:])

    def test_pull_progress_is_success(self):
        ctx, node, _ = self.make(max_stuck_steps=3, escape_pull_progress_enabled=True,
                                 escape_pull_progress_px=15.0, escape_moved_px=8.0)
        self.stuck_into_escape(ctx, node)
        ctx.position = (900, 520)            # 朝开口中心（−y）真走了 20px
        node.tick(ctx, _Base().act)
        self.assertEqual(node.phase, "walk", node.result)
        self.assertTrue(any("朝开口中心推进" in m for m in ctx.logs), ctx.logs[-3:])

    def test_switch_off_matches_b42(self):
        ctx, node, _ = self.make(max_stuck_steps=3, escape_pull_progress_enabled=False,
                                 escape_moved_px=8.0)
        self.stuck_into_escape(ctx, node)
        ctx.position = (960, 540)            # 横向滑 60px
        node.tick(ctx, _Base().act)
        self.assertEqual(node.phase, "walk", "D006 关闭必须逐字节回到 b42")


class TreeDetourB45Tests(unittest.TestCase):
    """2026-12-20 b45：雪天圣诞树堵死喷泉点 ⇒ 直角三角形绕行 + 树区跳段 + 约束作用域。

    真机依据（`journal_20261220_155326.log` 15:55~16:24）：
      · 可走带 y≈443~494 / x 1084~1198 一路向东畅通；
      · 堵点 (1085,508)→(1130,508) 只走 1.4px、(1198,460)→(1130,508) 绕障 6/6 全灭；
      · 拟合障碍圆 圆心 (1150,545) 半径 ≈85（配置取 95 留余量）。
    """

    # ---------- 纯函数：线段是否穿圆 ----------
    def test_seg_clear_when_line_misses_circle(self):
        self.assertTrue(seg_circle_clear((1010, 380), (1395, 508), (1150, 545), 95.0))

    def test_seg_blocked_when_line_crosses_circle(self):
        # 旧 slim 路线：y=508 一路向东正好穿过树区
        self.assertFalse(seg_circle_clear((940, 508), (1395, 508), (1150, 545), 95.0))

    def test_seg_blocked_when_start_inside_circle(self):
        self.assertFalse(seg_circle_clear((1150, 545), (1395, 508), (1150, 545), 95.0))

    def test_seg_zero_radius_never_blocks(self):
        self.assertTrue(seg_circle_clear((940, 508), (1395, 508), (1150, 545), 0.0))

    def test_seg_degenerate_point(self):
        self.assertTrue(seg_circle_clear((1010, 380), (1010, 380), (1150, 545), 95.0))
        self.assertFalse(seg_circle_clear((1150, 545), (1150, 545), (1150, 545), 95.0))

    def test_seg_dirty_input_is_conservative(self):
        """读数脏了必须判"不清晰"（不跳段），绝不能放行一条穿树的直线。"""
        for bad in (None, ("x", 1), (float("nan"), 1.0), (1.0,)):
            self.assertFalse(seg_circle_clear(bad, (1395, 508), (1150, 545), 95.0), bad)

    # ---------- 纯函数：树区跳段 ----------
    def test_skip_jumps_to_gate_when_line_clear(self):
        wps = ((940, 508), (1010, 508), (1010, 380), (1395, 508))
        # 15:56:43 真机：人已在树东北侧 (1198,460) ⇒ 到门外点直线不穿树 ⇒ 跳到门外点
        self.assertEqual(
            tree_skip_to_gate((1198, 460), wps, 1, (1150, 545), 95.0, min_x=1000.0), 3)

    def test_skip_keeps_waypoint_when_line_crosses_tree(self):
        wps = ((940, 508), (1010, 508), (1010, 380), (1395, 508))
        # 人在开口西侧 (1010,508)：到门外点直线穿树 ⇒ 不跳，老老实实走三角形
        self.assertEqual(
            tree_skip_to_gate((1010, 508), wps, 1, (1150, 545), 95.0, min_x=1000.0), 1)

    def test_skip_respects_min_x(self):
        """人还在内墙西侧（x<1000）一律不跳 —— 否则会斜穿内墙。"""
        wps = ((940, 508), (1010, 508), (1010, 380), (1395, 508))
        self.assertEqual(
            tree_skip_to_gate((900, 400), wps, 0, (1150, 545), 95.0, min_x=1000.0), 0)

    def test_skip_disabled_or_already_last(self):
        wps = ((940, 508), (1010, 508), (1010, 380), (1395, 508))
        self.assertEqual(
            tree_skip_to_gate((1198, 460), wps, 1, (1150, 545), 95.0, enabled=False), 1)
        self.assertEqual(
            tree_skip_to_gate((1198, 460), wps, 3, (1150, 545), 95.0), 3)
        self.assertEqual(
            tree_skip_to_gate(None, wps, 1, (1150, 545), 95.0), 1)
        self.assertEqual(
            tree_skip_to_gate((1198, 460), wps, 1, None, 95.0), 1)

    # ---------- 配置几何：必须是直角三角形，且斜边净空 ----------
    def test_route_is_right_triangle_to_gate(self):
        wps = tuple(config.ENTRY_NODE["waypoints_tree"])
        self.assertEqual(len(wps), 4, wps)
        a = tuple(float(v) for v in wps[1])
        b = tuple(float(v) for v in wps[2])
        c = tuple(float(v) for v in wps[3])
        self.assertEqual(a[0], b[0], "直角边必须垂直（x 不变）：%s" % (wps,))
        self.assertLess(b[1], a[1], "绕行段必须向北（y 减小）离开 y=508 轴线：%s" % (wps,))
        self.assertEqual(c, tuple(float(v) for v in config.ENTRY_NODE["gate_outside_base"]),
                         "斜边终点必须是门外点：%s" % (wps,))
        # 直角在 A：AB ⊥ AC
        self.assertAlmostEqual((b[0] - a[0]) * (c[0] - a[0]) + (b[1] - a[1]) * (c[1] - a[1]),
                               0.0, places=6, msg="A 处不是直角：%s" % (wps,))

    def test_hypotenuse_clears_tree_zone_with_margin(self):
        wps = tuple(config.ENTRY_NODE["waypoints_tree"])
        center = config.ENTRY_NODE["tree_zone_center"]
        radius = float(config.ENTRY_NODE["tree_zone_radius"])
        b, c = wps[2], wps[3]
        self.assertTrue(seg_circle_clear(b, c, center, radius),
                        "斜边穿过树区：%s / %s" % (b, c))
        # 提前 25px（arrive_px）到位也必须净空
        self.assertTrue(seg_circle_clear((b[0], b[1] + 25.0), c, center, radius),
                        "斜边起点提前 25px 就不净空了")

    def test_old_slim_route_is_blocked_by_tree(self):
        """回归证据：旧 slim 路线确实穿树（否则这次改动就没必要）。"""
        center = config.ENTRY_NODE["tree_zone_center"]
        radius = float(config.ENTRY_NODE["tree_zone_radius"])
        slim = tuple(config.ENTRY_NODE["waypoints_slim"])
        self.assertFalse(seg_circle_clear(slim[1], slim[3], center, radius))

    def test_production_uses_tree_set(self):
        self.assertEqual(config.ENTRY_NODE["waypoint_set"], "tree")

    # ---------- 接线：路线选择 / 跳段 / 作用域 ----------
    def test_resolve_path_picks_tree_set(self):
        node = EntryNode(dict(waypoint_set="tree", waypoints_tree=((1, 2), (3, 4)),
                             waypoints_slim=((9, 9),), waypoints_base=((8, 8),)))
        self.assertEqual(node._resolve_path(), ((1, 2), (3, 4)))

    def test_resolve_path_falls_back_to_base(self):
        node = EntryNode(dict(waypoint_set="stable", waypoints_slim=((9, 9),),
                             waypoints_base=((8, 8),)))
        self.assertEqual(node._resolve_path(), ((8, 8),))
        # 没传 waypoint_set（测试桩）⇒ 一律 waypoints_base
        node2 = EntryNode(dict(waypoints_base=((7, 7),)))
        self.assertEqual(node2._resolve_path(), ((7, 7),))

    def test_tree_skip_helper_respects_switches(self):
        path = ((940, 508), (1010, 508), (1010, 380), (1395, 508))
        cfg = dict(waypoints_tree=path, tree_zone_enabled=True,
                   tree_zone_center=(1150.0, 545.0), tree_zone_radius=95.0,
                   tree_zone_skip_enabled=True, tree_skip_min_x=1000.0)
        node = EntryNode(dict(cfg))
        node.waypoint = 1
        self.assertTrue(node._tree_skip((1198, 460), path))
        self.assertEqual(node.waypoint, 3)
        # 开关关掉 ⇒ 永不跳（逐字节旧行为）
        off = EntryNode(dict(cfg, tree_zone_skip_enabled=False))
        off.waypoint = 1
        self.assertFalse(off._tree_skip((1198, 460), path))
        self.assertEqual(off.waypoint, 1)

    def test_zone_ok_limits_pull_to_opening(self):
        node = EntryNode(dict(escape_pull_zone_enabled=True,
                              escape_pull_zone_x=(900.0, 1015.0)))
        self.assertTrue(node._zone_ok(950.0, "escape_pull_zone_enabled", "escape_pull_zone_x"))
        self.assertFalse(node._zone_ok(1198.0, "escape_pull_zone_enabled", "escape_pull_zone_x"))
        # D006：开关不传/为假 ⇒ 一律 True（旧行为）。
        # ⚠️ 不能传空 dict —— `cfg or config.ENTRY_NODE` 会把空 dict 换成生产配置。
        legacy = EntryNode(dict(enabled=True))
        self.assertTrue(legacy._zone_ok(1198.0, "escape_pull_zone_enabled", "escape_pull_zone_x"))

    def test_production_zone_keys_on(self):
        self.assertTrue(config.ENTRY_NODE["escape_pull_zone_enabled"])
        self.assertTrue(config.ENTRY_NODE["gate_align_zone_enabled"])
        self.assertTrue(config.ENTRY_NODE["tree_zone_skip_enabled"])

    def test_skip_and_zones_are_wired(self):
        """接线钉子：本项目已有三次"纯函数写了没接调用点 ⇒ 主回归完全不可见"的实锤。

        `_tree_skip` 必须真的出现在 `_walk_tick`（每拍）与 `_enter_escape`（卡住时）；
        两个作用域开关必须真的出现在 `gate_align` 与 `escape_pull` 的判据里。
        """
        src = (ROOT / "core" / "entry_node.py").read_text(encoding="utf-8")
        walk = src.split("def _walk_tick")[1].split("def ")[0]
        esc = src.split("def _enter_escape")[1].split("def ")[0]
        self.assertIn("self._tree_skip(", walk, "行走相位没接树区跳段")
        self.assertIn("self._tree_skip(", esc, "绕障相位没接树区跳段")
        self.assertIn("gate_align_zone_enabled", walk, "走位 y 软约束没接作用域")
        self.assertIn("escape_pull_zone_enabled", esc, "绕障拉向开口中心没接作用域")


class B60ApproachDivergeGuardTests(unittest.TestCase):
    """b60：门外逼近连续偏离目标 ≥N 步立即止步，防朝向漂移狂走 300px。"""

    def _run_walk(self, positions, max_diverge_steps):
        from unittest import mock
        from core.node_nav import MapWalker
        idx = [0]
        ctx = mock.Mock()
        ctx.cap = mock.Mock(quarantined=False)
        ctx.frame = object()
        ctx.motion = None

        class _Reader:
            def is_open(self, _frame):
                return True

            def read(self, _frame):
                i = min(idx[0], len(positions) - 1)
                idx[0] += 1
                return {"found": True, "view": "myloc", "player": {"center": positions[i]}}

        walker = MapWalker(cfg=dict(
            arrive_px=4.0, max_steps=6, step_sec=0.0, settle_sec=0.0,
            dead_px=5.0, stuck_steps=10, continuous=False,
        ))
        walker.pulse = lambda *_a, **_k: True
        walker._release = lambda _ctx: []
        return walker.walk_to(
            ctx, lambda *_a, **_k: True, (1300, 500), reader=_Reader(),
            open_map=False, close_map=False, arrive_px=4.0, max_steps=6,
            step_sec=0.0, max_diverge_steps=max_diverge_steps,
        )

    def test_diverging_steps_abort_early(self):
        # Distance grows: 50 -> 100 -> 150 -> 200 -> 250
        res = self._run_walk(
            [(1250, 500), (1200, 500), (1150, 500), (1100, 500), (1050, 500)],
            max_diverge_steps=2,
        )
        self.assertFalse(res["ok"])
        self.assertIn("连续变大", res["reason"])
        self.assertLessEqual(res["steps"], 3)

    def test_d006_zero_disables_diverge_guard(self):
        res = self._run_walk(
            [(1250, 500), (1200, 500), (1150, 500), (1100, 500), (1050, 500), (1000, 500)],
            max_diverge_steps=0,
        )
        self.assertFalse(res["ok"])
        self.assertIn("走满 6 步", res["reason"])

    def test_b78_skew_shrink_distance_gate(self):
        from core.entry_node import EntryNode
        from types import SimpleNamespace
        # vec_w=(32,0) 配合 (100,40) 方向残差 ~21.8° > 15°
        def run_case(dist, max_dist):
            calls = []
            ctl = EntryNode(
                {"skew_step_shrink": True, "skew_step_shrink_deg": 15.0,
                 "skew_step_shrink_factor": 0.6, "skew_step_shrink_max_dist_px": max_dist,
                 "continuous": True, "step_sec": 0.8, "min_step_sec": 0.15,
                 "control_px_per_sec": 32.0},
                log=lambda _m: None,
            )
            ctl.walker.vec_w = (32.0, 0.0)
            ctl.steps = 0
            ctl.walker.pulse = lambda *_a, **_k: (calls.append("pulse") or True)
            ctl.walker._release = lambda _c: []
            ctl._publish = lambda _c, s, msg, **_kw: {"status": s, "msg": msg}
            ctx = SimpleNamespace(motion=SimpleNamespace(move=lambda **_k: None))
            act = lambda _c, _l, _r, fn, *a, **k: (calls.append("hold") or True)
            detail = {"target": (100.0, 40.0), "player": (0.0, 0.0)}
            ctl._send_walk_keys(ctx, act, ("w",), dist, detail, False)
            return calls

        self.assertEqual(run_case(250.0, 90.0), ["hold"])
        self.assertEqual(run_case(50.0, 90.0), ["pulse"])
        self.assertEqual(run_case(250.0, 0.0), ["pulse"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
