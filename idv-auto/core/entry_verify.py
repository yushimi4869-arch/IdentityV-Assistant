"""首入楼的独立观察验证，不打开/关闭地图，也不发游戏输入。

前提是本局已观察到建筑门进度环完成（ctx.entry_node_interaction_complete）。
调用方先打开当前位置地图，再 begin(ctx)、逐拍 tick(ctx)。每拍在本模块内
重新 ctx.grab()，同一帧同时读取 MapReader 与 MapPanelReader。两个连续新帧
均有地图、本人玩家标记、导航至出口按钮时只返回 await_close；调用方经既有
权限出口关图，再 tick 重新采集、确认地图关闭，才返回 complete / entered=True。

按钮阴性、全览无玩家等都是 unknown，不反推室外，不根据暖棕房间分类。
本模块只发布 ctx.entry_verify_result，不写 entry_node_done 或 entry_node_result。
调用方在 complete 后承接节点完成记忆，Prepare 在下一局复位。

当前 Context 没有 frame_seq；生产 IpcCapture/AdbCapture 的每次成功 grab 均
返回新 ndarray。这里自己发起采集，保留上一帧引用，并缓存仍存活帧的弱引用，
拒绝同 ctx.frame 缓存重复计票。若以后提供 frame_seq，还额外要求严格递增。
像素内容完全相同的新采集允许计票，不拿帧差当 freshness。
"""
import math
from weakref import WeakValueDictionary

import numpy as np


class EntryVerifier:
    def __init__(self, map_reader=None, panel_reader=None, required_frames=2,
                 log=None, stop_check=None, accept_fullview=None,
                 landmark_reader=None):
        from .hud import MapReader, MapPanelReader
        if int(required_frames) < 2:
            raise ValueError("独立进楼验证至少需要两个新帧")
        self.map_reader = map_reader if map_reader is not None else MapReader()
        self.panel_reader = panel_reader if panel_reader is not None else MapPanelReader()
        # ★ b57（D006）：全览视图 + 玩家 + 室内独有「导航至出口」按钮 + 无室外锚
        #   同样证明「开图已不是室外那张图」；False 退回只认 myloc 的旧判据。
        if accept_fullview is None:
            try:
                import config as _cfg
                accept_fullview = bool((getattr(_cfg, "ENTRY_NODE", {}) or {}).get(
                    "verify_accept_fullview", True))
            except Exception:                              # noqa: BLE001
                accept_fullview = True
        self.accept_fullview = bool(accept_fullview)
        self.landmark_reader = landmark_reader
        self.required_frames = int(required_frames)
        self.log = log
        self.stop_check = stop_check
        self.phase = "idle"
        self._ctx = None
        self._armed = False
        self._capture_id = 0
        self._last_frame = None
        self._seen_frames = WeakValueDictionary()
        self._last_seq = None
        self._evidence = []
        self.result = self._result("unknown", "尚未开始")

    def _result(self, status, reason, **detail):
        out = dict(status=status, phase=self.phase, reason=reason,
                   entered=False, map_closed=False, positive_count=len(self._evidence),
                   required_frames=self.required_frames, capture_id=self._capture_id,
                   frame_object_id=None, frame_seq=self._last_seq, map_found=None,
                   map_score=None, player=None, nav_found=None, nav_score=None,
                   view=None, fullview_accepted=False, outdoor_anchor=None,
                   outdoor_anchor_score=None,
                   evidence_frames=[dict(item) for item in self._evidence])
        out.update(detail)
        return out

    def _landmarks(self):
        if self.landmark_reader is None:
            from .map_landmark import MapLandmarkReader
            self.landmark_reader = MapLandmarkReader()
        return self.landmark_reader

    def _fullview_ok(self, ctx, frame, data, player, detail):
        """★ b57：全览视图的室内等价判据（室内独有「导航至出口」+ 无室外锚）。

        返回 True 表示这一帧已满足进楼证据；否则返回 False 且已发布 unknown。
        """
        panel = self.panel_reader.read(frame)
        detail.update(nav_found=bool(panel.get("found")), nav_score=panel.get("score"))
        if not panel.get("found"):
            self._unknown(ctx, "全览视图未见「导航至出口」按钮；阴性不反推室内",
                          fullview_accepted=False, **detail)
            return False
        try:
            lm = self._landmarks().read(frame, data, pin=player) or {}
        except Exception as exc:                           # noqa: BLE001
            self._unknown(ctx, "室外锚读取异常，保持未确认：%s: %s"
                          % (type(exc).__name__, exc), **detail)
            return False
        detail.update(outdoor_anchor=bool(lm.get("found")),
                      outdoor_anchor_score=lm.get("score"))
        if lm.get("found"):
            self._unknown(ctx, "全览视图仍认出室外锚（score=%s）；不能确认进楼"
                          % lm.get("score"), fullview_accepted=False, **detail)
            return False
        return True

    def _publish(self, ctx, status, reason, **detail):
        self.result = self._result(status, reason, **detail)
        ctx.entry_verify_result = dict(self.result)
        ctx.entry_verify_phase = self.phase
        if self.log:
            self.log("[首入确认] " + reason)
        return dict(self.result)

    @staticmethod
    def _door_complete(ctx):
        # 只接受本局门控制器的显式 True，不把真值字符串/地图到位当完成。
        return getattr(ctx, "entry_node_interaction_complete", False) is True

    def begin(self, ctx):
        """在门完成后初始化一次；已有 ctx.frame 只作基线，不作阳性票。"""
        self._ctx = ctx
        self._capture_id = 0
        self._evidence = []
        self._seen_frames = WeakValueDictionary()
        self._last_frame = getattr(ctx, "frame", None)
        if isinstance(self._last_frame, np.ndarray):
            self._seen_frames[id(self._last_frame)] = self._last_frame
        self._last_seq = getattr(ctx, "frame_seq", None)
        self._armed = self._door_complete(ctx)
        self.phase = "observe_map" if self._armed else "blocked"
        return self._publish(ctx, "unknown", "等待两个新抓帧的当前位置地图证据"
                             if self._armed else "尚无本局门交互完成证据，禁止验证进楼")

    def _unknown(self, ctx, reason, reset=True, **detail):
        if reset:
            self._evidence = []
            self.phase = "observe_map" if self._armed else "blocked"
        return self._publish(ctx, "unknown", reason, **detail)

    def _failed(self, ctx, reason):
        self.phase = "failed"
        return self._publish(ctx, "failed", reason)

    @staticmethod
    def _own_player(player, frame):
        if not isinstance(player, dict):
            return None
        center = player.get("center")
        if not isinstance(center, (tuple, list)) or len(center) != 2:
            return None
        try:
            x, y = (float(value) for value in center)
        except (ValueError, TypeError):
            return None
        h, w = frame.shape[:2]
        return (x, y) if math.isfinite(x) and math.isfinite(y) and 0 <= x < w and 0 <= y < h else None

    def tick(self, ctx):
        """只采集和观察。await_close 时由调用方关图；本模块不触碰 inp/motion。"""
        if ctx is not self._ctx:
            return self._result("unknown", "必须先为当前 Context 调用 begin")
        if not self._door_complete(ctx):
            self._armed = False
            return self._unknown(ctx, "本局门完成前提消失；重新 begin 前禁止验证进楼")
        if not self._armed:
            return self._unknown(ctx, "门完成后必须重新 begin，旧帧不授权验证")
        if self.phase in ("complete", "failed"):
            return dict(self.result)
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return self._failed(ctx, "采集已隔离；不抓帧、不发关图或其他输入")
        if self.stop_check and self.stop_check():
            return self._failed(ctx, "外部请求停止观察验证")
        before = getattr(ctx, "frame", None)
        try:
            captured = ctx.grab()
        except KeyboardInterrupt:
            self._failed(ctx, "观察采集中断；输入清理由调用方负责")
            raise
        except Exception as exc:
            return self._failed(ctx, "新抓帧失败：%s: %s" % (type(exc).__name__, exc))
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return self._failed(ctx, "新抓帧后采集隔离，拒绝旧帧证据")
        frame = getattr(ctx, "frame", None)
        if not isinstance(frame, np.ndarray) or frame.shape != (1080, 1920, 3) or frame.dtype != np.uint8:
            return self._unknown(ctx, "抓帧为空或不是真彩 1920x1080 BGR，保持未确认")
        if captured is not frame:
            return self._unknown(ctx, "grab 返回值与 ctx.frame 不一致，拒绝来源未知的帧")
        cached = self._seen_frames.get(id(frame))
        if frame is before or frame is self._last_frame or cached is frame:
            return self._unknown(ctx, "仍是已消费的缓存帧，不能重复计票或确认关图", reset=False)
        seq = getattr(ctx, "frame_seq", None)
        if self._last_seq is not None:
            try:
                advanced = seq is not None and seq > self._last_seq
            except TypeError:
                advanced = False
            if not advanced:
                return self._unknown(ctx, "采集 frame_seq 未递增，拒绝重复或倒序帧", reset=False)
        self._last_seq = seq
        self._last_frame = frame       # 强引用防止只存 id 后被 Python 重用。
        self._seen_frames[id(frame)] = frame
        self._capture_id += 1
        detail = dict(capture_id=self._capture_id, frame_object_id=id(frame), frame_seq=seq)
        try:
            data = self.map_reader.read(frame)
            detail.update(map_found=bool(data.get("found")), map_score=data.get("score"))
            if not data.get("found"):
                if self.phase == "await_close" and self.map_reader.is_open(frame) is False:
                    self.phase = "complete"
                    return self._publish(ctx, "complete", "两帧独立进楼证据后，新抓帧已确认地图关闭",
                                         entered=True, map_closed=True, **detail)
                return self._unknown(ctx, "地图未打开或状态未知，保持未确认", **detail)
            player = self._own_player(data.get("player"), frame)
            view = data.get("view")
            detail["player"] = player
            detail["view"] = view
            detail["fullview_accepted"] = False
            # ★ 2026-10-01：myloc 视图 + 玩家 + 出口按钮 = 阳性。
            #   `view=None`（视图未知）不下结论 —— 与 `MapReader.view()` 的
            #   "None 就是不知道，不许猜"一致。
            # ★ 2026-12-24 b57（D006）：全览视图同样有玩家金盘（约 0.4×），且门后首开图
            #   默认就是全览；此时用「室内独有『导航至出口』按钮 + 无室外锚」做等价确认。
            #   accept_fullview=False ⇒ 退回 b56 旧行为（只认 myloc）。
            if player is None:
                return self._unknown(ctx, "当前地图读不到本人玩家（视图=%s）；"
                                     "遮挡或地图未画完不能确认进楼" % view, **detail)
            if view == "myloc":
                panel = self.panel_reader.read(frame)
                detail.update(nav_found=bool(panel.get("found")), nav_score=panel.get("score"))
                if not panel.get("found"):
                    return self._unknown(ctx, "导航至出口按钮未确认；阴性不反推室外", **detail)
            elif view == "fullview" and self.accept_fullview:
                if not self._fullview_ok(ctx, frame, data, player, detail):
                    return dict(self.result)
                detail["fullview_accepted"] = True
            else:
                return self._unknown(ctx, "当前地图视图=%s 不能确认进楼"
                                     "（全览需 verify_accept_fullview 开启）" % view, **detail)
        except Exception as exc:
            return self._unknown(ctx, "读图异常，保持未确认：%s: %s" % (type(exc).__name__, exc), **detail)
        if self.phase != "await_close":
            self._evidence.append(dict(capture_id=self._capture_id, frame_object_id=id(frame),
                                       frame_seq=seq, player=player, view=view,
                                       map_score=detail["map_score"],
                                       nav_score=detail["nav_score"]))
        if len(self._evidence) < self.required_frames:
            reason = ("全览视图已见玩家+导航至出口且无室外锚；还需另一新抓帧"
                      if detail.get("fullview_accepted") else
                      "当前位置地图与出口按钮阳性；还需另一新抓帧")
            return self._publish(ctx, "unknown", reason, **detail)
        self.phase = "await_close"
        return self._publish(ctx, "await_close",
                             "两个连续新抓帧证明位于可导航区域（视图=%s）；等待调用方关图并复读"
                             % view, **detail)
