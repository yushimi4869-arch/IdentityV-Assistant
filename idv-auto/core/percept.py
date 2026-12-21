"""感知快照：把一帧的多路读数聚合成一个对象，供决策层使用。

为什么单独一层：
    core/hud.py 的每个 Reader 只回答一个问题（"背包值多少" / "雷达上有怪吗"）。
    决策层需要的是"这一帧整体上像什么"。聚合放在这里，
    状态代码就只剩判断，不必关心每个 Reader 的实例化与缓存细节。

两条硬约束：
  1. **只读**：本模块不发任何输入、不碰游戏。
     → 所以 observe 阶段可以安全地对真实画面整帧跑它。
  2. **惰性**：属性首次访问才计算（`cached_property`）。
     一个状态通常只关心一两路信号；没必要每帧把 OCR（CPU 上约 1.7s！）
     和全部检测器都跑一遍。`guides` / `arrow` / `eye` / `nav_button` 都是毫秒级，
     **只有 `backpack_value` 是 OCR，贵**，调用方要自己控制频率。

⚠️ 帧换了就要新建 Perception（不要复用一个对象喂不同帧）：
   它按帧缓存结果，复用会把上一帧的读数当成这一帧的。
   `core.state.Context.perceive()` 已经把这件事做对了，正常用法不用操心。
"""
from functools import cached_property

import cv2
import numpy as np

from . import hud, vision

# 底部 HUD 亮点数的下限 —— 用来判断"人在局内"。
# 实测（2026-09-27，区域 = 下 11% × 中 70%）：
#     结算界面 s14 ......  0
#     地图界面 s01/s03 ..  0     （地图是全屏覆盖，HUD 被隐藏）
#     撤离场景 ..........  369 ~ 872
#     探索场景 ..........  919 ~ 958；run4/run5 抽样 median≈850、max 5978
#   → **空档 0 ~ 369**，阈值取 50 就足够稳。
HUD_ALIVE_MIN = 50

#: 门提示 reader 的**模块级单例**。
#  ⚠️ 为什么要单例：`DoorPromptReader` 首次 `read()` 会 `imdecode` 3 个模板 PNG
#     （**文件 IO**），而 `Perception` 是**每帧新建**的 → 每帧重建 reader
#     等于每帧解码 3 个 PNG。缓存模板的那个 `_ktpls` 字段只在实例上。
_DOOR_READER = None


def _door_reader():
    global _DOOR_READER
    if _DOOR_READER is None:
        _DOOR_READER = hud.DoorPromptReader()
    return _DOOR_READER


#: 设置页 / 血量 reader 的**模块级单例**（同 `_door_reader`：OCR 引擎只建一次）。
_SETTINGS_READER = None
_HP_READER = None


def _settings_reader():
    global _SETTINGS_READER
    if _SETTINGS_READER is None:
        _SETTINGS_READER = hud.SettingsPageReader()
    return _SETTINGS_READER


def _hp_reader():
    global _HP_READER
    if _HP_READER is None:
        _HP_READER = hud.HpReader()
    return _HP_READER


#: 地板脚印串 reader 的**模块级单例**（纯 OpenCV、无重型初始化，仍与上同口径缓存）。
_FOOTPRINT_READER = None


def _footprint_reader():
    global _FOOTPRINT_READER
    if _FOOTPRINT_READER is None:
        _FOOTPRINT_READER = hud.FootprintTrailReader()
    return _FOOTPRINT_READER


class Perception:
    """一帧的感知快照。

        p = Perception(frame)
        if p.nav_button["found"]:
            tap(*p.nav_button["click"])
        print(p.summary())

    所有读数都是**安全的失败模式**：读不出/找不到 → None 或 found=False，
    绝不会把"没看见"说成"看见了"。
    """

    def __init__(self, frame, cfg=None):
        self.frame = frame
        self.cfg = dict(cfg or {})
        # ★ 2026-12-07 b30（D006 可回退）：**单帧共享全屏 OCR** 的惰性缓存。
        #   `OCR_SHARE_FULLSCREEN_PER_FRAME=True` 时 settle/submit/ui_mode 共用一次
        #   `OCR_FULLSCREEN`（IVA CPU-ORT 下每帧省 3~4 次 × 1.7s+）；`fullscreen_ocr_items`
        #   供准备房间「封缄柜」直接复用。False ⇒ 每个 reader 各跑各的（逐字节旧行为）。
        self._fs_ocr_done = False
        self._fs_ocr_raw = None

    # ---------- 单帧共享全屏 OCR（2026-12-07 b30 · D006 可回退） ----------
    def _fullscreen_ocr_raw(self):
        """本帧的全屏 OCR **原始结果**（`(box, txt, conf)` 列表），每帧只跑一次。

        返回 `None` 有两种含义（都**不**标记 `_fs_ocr_done`）：
          ① `config.OCR_SHARE_FULLSCREEN_PER_FRAME=False`（关闭共享）；
          ② `self.frame` 不是真实图像（离线 mock 的 `object()` 桩）。
        ⇒ 调用方拿到 `None` 时各自回退到 reader 自己的 OCR（100% 兼容旧行为）。
        OCR 异常 ⇒ 记「已跑过、结果为空列表」并返回 `[]`（避免同帧重试多次拖垮主循环）。
        """
        if self._fs_ocr_done:
            return self._fs_ocr_raw
        try:
            import config as _cfg
            share = bool(getattr(_cfg, "OCR_SHARE_FULLSCREEN_PER_FRAME", True))
        except Exception:                      # noqa: BLE001
            share = True
        f = self.frame
        if not share or not (hasattr(f, "shape")
                             and int(getattr(f, "ndim", 0) or 0) >= 2):
            return None
        try:
            res = hud.get_ocr(hud.OCR_FULLSCREEN)(np.ascontiguousarray(f))[0]
        except Exception:                      # noqa: BLE001
            res = None
        self._fs_ocr_raw = res if res is not None else []
        self._fs_ocr_done = True
        return self._fs_ocr_raw

    def fullscreen_ocr_items(self):
        """把本帧共享的全屏 OCR 结果转成 `{"text","cx","cy"}` 列表。

        ★ 2026-12-07 b30：`GlobalRoute._step_prep_safebox` 找「封缄柜」时直接复用
          这份结果（不额外抓帧、不再跑第二次 `OCR_FULLSCREEN`）。
        返回 `None` = 本帧没有可共享的 OCR（关闭共享 / 非真实帧）→ 调用方走旧路径。
        """
        raw = self._fullscreen_ocr_raw()
        if raw is None:
            return None
        items = []
        for r in raw:
            box, txt = r[0], r[1]
            items.append({"text": str(txt or ""),
                          "cx": sum(pt[0] for pt in box) / 4.0,
                          "cy": sum(pt[1] for pt in box) / 4.0})
        return items

    # ---------- 撤离链路 ----------
    @cached_property
    def backpack_value(self):
        """背包价值（**撤离判据**）。读不出返回 None。

        ⚠️ **慢**：走 OCR，CPU 上约 1.7s/帧 → 不要每帧读，按间隔读。
        ⚠️ 值为 0 时经常读不出（实测 3/3 返回 None）—— 这是**安全的失败方向**：
           None 永远不会被误判成"已达标"，只会让撤离决策更保守。
        """
        return hud.BackpackReader().read(self.frame)

    @cached_property
    def nav_button(self):
        """地图上「导航至出口」按钮的**存在性**（D008 / D015）。

        返回 dict(found, score, center, click)。
        `found=False` 时 `click` 是 None —— **拿不到坐标，想盲点也点不了**。
        """
        return hud.MapPanelReader().read(self.frame)

    @cached_property
    def map_view(self):
        """`G` 全览地图的读数：`found / score / view / player / chests / rooms`（`hud.MapReader`）。

        ⚠️⚠️ 2026-10-01 **更正**：本行原写「**全览视图不画玩家**（`player=None`），
           且宝箱图标会缩到 ~0.6× 而漏检」——**前半句是错的**。
           实测：全览视图**画**玩家标记，只是缩到约 **0.4×**（area 101 vs 我的位置 517~655）；
           旧代码是用 `MAP_PLAYER_BAND["min_area"]=400` 把它滤掉才显得"读不到"。
           现在用 `view`（"fullview"/"myloc"/None，两条互斥面积带判出）**显式区分**。
           ⚠️ 宝箱那半句仍成立，但已用**双尺度**解决（全览 0.40 / 我的位置 1.00）——
           `read()` 会把 `view` 传给 `chests()` 自动选尺度。
        ⚠️ 闸没过（没在读地图）时 **chests/rooms 为空、player/view 为 None**，不会再花钱跑颜色/模板。
        ⚠️ 输入必须**真彩**（`core/capture.py` 的 `imread_true()` / IPC 通道）。
        """
        return hud.MapReader().read(self.frame)

    @cached_property
    def arrow(self):
        """雷达方向箭头链 —— 撤离导航的**主信号**。

        found / n / chain / span / bearing（0=正右，+90=正上）/ tip
        """
        return hud.RadarArrowReader().read(self.frame)

    @cached_property
    def eye(self):
        """撤离点「眼睛光标」—— 路径终点。

        found / center / radius / dx_norm / inner_red
        """
        return hud.EyeMarkerReader().read(self.frame)

    @cached_property
    def footprints(self):
        """地板白色指引脚印串 —— CHEST_NATIVE 低头伺服主信号。

        found / n / dx_norm / target / chain / y_span
        """
        return hud.FootprintTrailReader().read(self.frame)

    @cached_property
    def settle(self):
        """是否处于**结算界面**（「真相揭示」）。

        ⚠️ **贵**：全屏 OCR（CPU 上约 1.7s/次）→ 调用方必须节流。
        返回 found / keys / verdict / value / anchors（命中键的文本框中心）/ texts。

        ★ 2026-12-07 b30：同帧共享全屏 OCR（`_fullscreen_ocr_raw`）—— 同一帧上
          settle/submit/ui_mode 只跑一次 OCR；`raw=None`（关闭共享/mock 帧）时
          自动回退到 `SettleReader` 自己的 OCR（100% 兼容旧行为与桩 reader）。
        """
        r = hud.SettleReader()
        raw = self._fullscreen_ocr_raw()
        if raw is not None:
            try:
                return r.read(self.frame, raw=raw)
            except TypeError:
                pass
        return r.read(self.frame)

    @cached_property
    def submit(self):
        """是否处于**提交清单界面**（回到等待大厅后，「一键提交」那个）。

        ⚠️ **贵**：全屏 OCR（≈1.7s）→ 调用方必须节流。
        返回 found / keys / texts。见 `hud.SubmitReader` 与 D028。

        ★ 2026-12-07 b30：同帧共享全屏 OCR（见 `settle` 的注释）。
        """
        r = hud.SubmitReader()
        raw = self._fullscreen_ocr_raw()
        if raw is not None:
            try:
                return r.read(self.frame, raw=raw)
            except TypeError:
                pass
        return r.read(self.frame)

    @cached_property
    def submit_btn(self):
        """提交清单右下角「一键提交」按钮的**存在性**（D008 —— 不盲点）。

        返回 dict(found, click, text, texts, box)。
        `found=False` 时 `click` 是 **None** —— **拿不到坐标，想盲点也点不了**。
        （已提交后按钮会消失，此时再点就是点空气 → 见 `hud.SubmitButtonReader`。）
        """
        return hud.SubmitButtonReader().read(self.frame)

    @cached_property
    def ui_mode(self):
        """界面模式：`lobby` / `prepare` / `in_raid` / `unknown`（见 hud.UiModeReader）。

        这是状态机"我在哪"的**真判据**（基于用户给的三张实拍截图），
        比 `in_match()` 那种"有没有局内特征"的投票硬得多。

        ⚠️ **贵**：全屏 OCR（约 1.7s）→ 调用方必须节流。
        ★ 2026-12-07 b30：同帧共享全屏 OCR（见 `settle` 的注释）。
        """
        r = hud.UiModeReader()
        raw = self._fullscreen_ocr_raw()
        if raw is not None:
            try:
                return r.read(self.frame, raw=raw)
            except TypeError:
                pass
        return r.read(self.frame)

    @cached_property
    def prep(self):
        """整备房间「准备倒计时」窄带 —— 判 **门开了没**（`hud.PrepCountdownReader`）。

        返回 `{"prep": bool, "raid": bool, "texts": [...]}`：
          · `prep=True`  → 顶部读到「准备」= 还在整备房间、门关着 → **不许走**；
          · `raid=True`  → 顶部读到「探索目标」= 已经是局内 HUD（正面锚）。

        ★ 用户 ground truth（2026-09-29）：「在整备房间里得等倒计时结束再穿门」。
        ⚠️ 便宜（≈30ms，窄带 OCR_PANEL）但仍应节流 ≥0.5s。
        """
        return hud.PrepCountdownReader().read(self.frame)

    # ---------- 探索链路 ----------
    @cached_property
    def door(self):
        """门的交互提示（`hud.DoorPromptReader`）—— **固定屏位**，毫秒级，可每帧读。

        `kind` 的三种取值**语义完全不同**，调用方必须分开处理（见 `core/interact.py`）：

            gate           **大门 / 等待房间门** → 手形图标，环要**转完整一圈**（进度条）
                           ⇒ 按 F 后**必须等**，进度没转完不能重复按
            indoor_shut    **室内门·未开** → 门形图标 → **可以按**（按了把门推开）
            indoor_opened  **室内门·已开** → 另一个门形图标 → **绝对不许按**，否则会关回去
            None           字形对不上（无提示 / 亮度够但字形不像）→ 调用方**保守不动**

        ⚠️ 2026-09-28 性能修复：这个 reader 原来对**整帧**做 float64 灰度（30.9ms/次，
           占 22.5Hz 主循环预算的 2/3）→ 现已裁到 160×160 小块，**0.55ms**，才真的能每帧读。
        """
        return _door_reader().read(self.frame)

    # ---------- 220447：设置页误触 / 血量回血 ----------
    @cached_property
    def settings_page(self):
        """右下角「游戏设置页」识别（`hud.SettingsPageReader`）—— 双锚才 found。

        ⚠️ OCR 窄带，但仍应节流（调用方 `config.SETTINGS["poll_sec"]`）。
        """
        return _settings_reader().read(self.frame)

    @cached_property
    def hp(self):
        """槽1 上方血量读数（`hud.HpReader`）—— `found=False, value=None` 是安全失败。"""
        return _hp_reader().read(self.frame)

    # ---------- fix_210532：CHEST_NATIVE 低头脚印伺服 ----------
    @cached_property
    def footprint(self):
        """地板白色指引脚印串（`hud.FootprintTrailReader`）—— CHEST_NATIVE 低头伺服主信号。

        `found=False` 是安全失败（调用方转入原地扫链/信号丢失宽限）。
        """
        return _footprint_reader().read(self.frame)

    @cached_property
    def guides(self):
        """当前可见的指引线（gold=大宝箱 / blue=小木箱，可能同时有两条）。

        每项含 dir_norm（直接喂 PID 的横向偏差）—— 用 `vision.servo_command(g)` 转指令。
        """
        return vision.trace_any_guide(self.frame)

    @cached_property
    def threats(self):
        """雷达上的怪物标记；无则 None。含 bearing_deg / radius（半径=远近代理）。"""
        return hud.RadarReader().detect_threat(self.frame)

    # ---------- 局内/局外 ----------
    @cached_property
    def hud_bright(self):
        """底部 HUD 区域里亮像素（V>200）的个数。**毫秒级**。

        用途：给贵的全屏 OCR 做**预筛**（见 `hud_alive` 与 `Context.poll_settle`）。
        阈值来历见模块顶部 `HUD_ALIVE_MIN`。
        """
        h, w = self.frame.shape[:2]
        g = cv2.cvtColor(self.frame[int(h * 0.89):h, int(w * 0.2):int(w * 0.9)],
                         cv2.COLOR_BGR2GRAY)
        return int((g > 200).sum())

    @cached_property
    def hud_alive(self):
        """底部 HUD 是否亮着 —— 「人在局内」的**廉价代理信号**。

        ⚠️ 只能单向用：**亮着 → 基本可以确定在局内**；
           不亮 **不能**断定局外（地图界面也不亮，那是全屏覆盖）。
        """
        return self.hud_bright >= HUD_ALIVE_MIN

    @cached_property
    def radar_present(self):
        """雷达圆盘是否可见 —— 「在对局内」的**弱证据**（实测不可靠，见 tasks/states.in_match）。

        ⚠️ **未验证**：从没确认过大厅/结算界面一定没有雷达。
           而且在 evac2 的 6 帧上**全部为 False**（圆盘色带是在别的光照下标定的）。
           **不要**拿它做"在不在局内"的判据。
        """
        return hud.RadarReader().disc_center(self.frame) is not None

    # ---------- 日志 ----------
    def summary(self):
        """一行摘要，写日志用。

        **不触发 OCR**：背包值与结算识别都只在**已经被读过**的情况下才报，
        否则日志会把主循环拖垮（两个都是秒级 OCR）。
        """
        b = self.__dict__.get("backpack_value", "未读")
        st = self.__dict__.get("settle")
        st_s = "未查" if st is None else ("结算!" if st["found"] else "-")
        mv = self.__dict__.get("map_view")
        mv_s = "未查" if mv is None else ("地图!" if mv["found"] else "-")
        kinds = []
        for g in self.guides:
            side = "右" if vision.servo_command(g) > 0 else "左"
            kinds.append(f"{g['kind']}{side}")
        dr = self.door
        dr_s = "-" if not dr["present"] else (
            "环!" if dr["active"] else (dr["kind"] or "?"))
        return (f"背包={b} 线={','.join(kinds) or '-'} "
                f"怪={'有' if self.threats else '-'} "
                f"箭头={'有' if self.arrow['found'] else '-'} "
                f"眼={'有' if self.eye['found'] else '-'} "
                f"门={dr_s} "
                f"导航键={'有' if self.nav_button['found'] else '-'} "
                f"地图={mv_s} "
                f"结算={st_s}")

    def __repr__(self):
        return f"<Perception {self.summary()}>"
