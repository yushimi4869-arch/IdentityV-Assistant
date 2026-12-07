# -*- coding: utf-8 -*-
"""**绿4 雕像交互**（特殊区域解锁）—— 主人 2026-10-05 给的流程 01→05。

━━ 流程（主人图片名为准）━━
  01 到雕像旁**按下交互键**（F）
  02 识别**背包是否已满**
  03 若满 → 按 TAB 查看仓库**辞章**里价值最低的物品（**道具栏不动**）
  03′ **长按拖出**丢弃 → 按 Esc 退出多余弹窗
  04 **F 交互 → 等外圈转一圈**（共通步骤，**这是解锁完成的关键**）
  05 成功解锁 → **往前走几步 → 开 G** → 没刷宝箱就走（继续 153 点路线）、刷了就去开

━━ 为什么单独一个模块 ━━
现有 `InteractPolicy.decide` 把雕像 F 徽章当**箱子**（电平触发、连按推进度），
但雕像是「**等外圈解锁**」—— 语义不同：连按会**打断进度**（同门的教训）。
⚠️ 主人 2026-10-05 明确：「**只丢辞章那六个格子里的最低价值物品，道具栏不用动**」。

━━ 等外圈的判据 ━━
复用 `hud.DoorPromptReader` 的 `ring_bright`（环亮占比）：
  `ring_bright > DOOR_RING_MIN(0.03)` ⇒ 环在转 → **等**
  `ring_bright ≤ 0.03`              ⇒ 环消失 → **转完，解锁完成**
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

#: 等外圈的默认超时（秒）—— 外圈转一圈约 2~3s，留余量但别无限等
RING_TIMEOUT = 6.0
#: 轮询间隔（秒）
POLL = 0.10
# PC 端雕像 [F] 浮标上方金色进度外圈判据（实拍 01=0.0009, 04=0.0678, 负帧=0.0000）
PC_STATUE_RING_MIN = 0.025
PC_STATUE_BADGE_ROI = (0.08, 0.18, 0.80, 0.76)
PC_STATUE_BADGE_TH = 0.62
PC_STATUE_DEFAULT_BADGE = (734.0, 487.0)
#: 清「可拾取」面板后等待 UI 刷新（秒）。测试可 monkeypatch 为 0 免睡。
PICKUP_CLEAR_SETTLE = 0.35
#: 惰性单例：PickupReader 的 OCR 模型初始化较重，全进程复用一份。
_PICKUP_READER = None


def _read_statue_pickup(frame):
    """读雕像 [F] 前是否压着「可拾取 · H 拾取全部」面板。

    ★ 2026-12-06 b28 P0-4：全黑/None/尺寸不足的测试桩直接返回空结果，
      零 OCR 开销；真实帧命中返回 ``{"found", "keys", "texts"}``。
      读取异常 fail-closed 返回 found=False（绝不因 OCR 故障误按键）。
    """
    empty = {"found": False, "keys": [], "texts": []}
    if frame is None or getattr(frame, "ndim", 0) != 3 \
            or frame.shape[0] < 600 or frame.shape[1] < 1000:
        return dict(empty)
    try:
        if int(frame.max()) == 0:
            return dict(empty)
    except Exception:                                      # noqa: BLE001
        pass
    global _PICKUP_READER
    try:
        if _PICKUP_READER is None:
            from core import hud
            _PICKUP_READER = hud.PickupReader()
        r = _PICKUP_READER.read(frame)
        if isinstance(r, dict):
            return {"found": bool(r.get("found")),
                    "keys": list(r.get("keys") or []),
                    "texts": list(r.get("texts") or [])}
    except Exception:                                      # noqa: BLE001
        return dict(empty)
    return dict(empty)


def _statue_cfg_flag(name, default=True):
    try:
        import config
        return bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
            name, default))
    except Exception:                                      # noqa: BLE001
        return bool(default)


def pc_statue_ring_ratio(frame, badge_xy=None):
    """测量 PC 端雕像 [F] 浮标上方环形区金色像素占比（未读出实拍帧给 0.0）。"""
    if getattr(frame, "ndim", 0) != 3 or frame.shape[0] < 600 \
            or frame.shape[1] < 1000:
        return 0.0
    try:
        import cv2
        import numpy as np
        bx, by = badge_xy if badge_xy else PC_STATUE_DEFAULT_BADGE
        cx, cy = float(bx), float(by) - 95.0
        h, w = frame.shape[:2]
        x1, x2 = max(0, int(round(cx - 80))), min(w, int(round(cx + 80)))
        y1, y2 = max(0, int(round(cy - 80))), min(h, int(round(cy + 80)))
        if x2 <= x1 or y2 <= y1:
            return 0.0
        hsv = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        gold = cv2.inRange(hsv, np.array([15, 90, 150], np.uint8),
                           np.array([36, 255, 255], np.uint8))
        yy, xx = np.ogrid[y1:y2, x1:x2]
        rr = np.hypot(xx - cx, yy - cy)
        ann = (rr >= 38.0) & (rr <= 72.0)
        ann_tot = int(ann.sum())
        return float((gold[ann] > 0).sum()) / float(ann_tot) \
            if ann_tot > 0 else 0.0
    except Exception:                                      # noqa: BLE001
        return 0.0


def _statue_badge_roi():
    """雕像 [F] 浮标 ROI：config.GLOBAL_ROUTE 可覆盖，非法值回退常量（184617）。"""
    try:
        import config
        raw = (getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
            "statue_badge_roi", PC_STATUE_BADGE_ROI)
        if isinstance(raw, (tuple, list)) and len(raw) == 4 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool)
                for v in raw):
            return tuple(float(v) for v in raw)
    except Exception:                                      # noqa: BLE001
        pass
    return PC_STATUE_BADGE_ROI


def _find_statue_badge(frame):
    """在世界区中央寻找雕像 [F] 浮标。

    ★ 2026-11-30 agent-6（改动C · D006 诊断）：返回 ``(center, score, scale)``。
    ``center`` 命中为 (x,y)、未命中为 None；``score``/``scale`` 始终保留 reader 的
    best 打分（含 found=False 时的最佳分），供按 F 诊断日志输出。帧不合格 →
    ``(None, 0.0, 0.0)``。调用方用 :func:`_norm_badge` 兼容旧 2-tuple/None 桩。
    """
    if getattr(frame, "ndim", 0) != 3 or frame.shape[0] < 600 \
            or frame.shape[1] < 1000:
        return (None, 0.0, 0.0)
    try:
        from core import hud
        r = hud.InteractBadgeReader(
            th=PC_STATUE_BADGE_TH, scales=(0.75, 0.85, 1.00),
            roi=_statue_badge_roi()).read(frame)
        if isinstance(r, dict):
            score = float(r.get("score", 0.0) or 0.0)
            scale = float(r.get("scale", 0.0) or 0.0)
            if r.get("found") and r.get("center"):
                c = r["center"]
                return ((float(c[0]), float(c[1])), score, scale)
            return (None, score, scale)
    except Exception:                                      # noqa: BLE001
        pass
    return (None, 0.0, 0.0)


def _norm_badge(res):
    """把 _find_statue_badge 的返回归一为 (center, score, scale)。

    兼容三种形态：新 3-tuple ``(center,score,scale)``、旧 2-tuple ``(x,y)``、None。
    旧桩（test_statue 的 monkeypatch）返回 2-tuple/None 时 score/scale 记 0.0。
    """
    if res is None:
        return (None, 0.0, 0.0)
    if isinstance(res, tuple):
        if len(res) == 3:
            c = res[0]
            center = (float(c[0]), float(c[1])) if c is not None else None
            return (center, float(res[1] or 0.0), float(res[2] or 0.0))
        if len(res) == 2:
            return ((float(res[0]), float(res[1])), 0.0, 0.0)
    return (None, 0.0, 0.0)


def _ring_reader():
    from core import hud
    return hud.DoorPromptReader()


def ring_bright(reader, ctx):
    """读一帧的环亮占比；读不到给 0.0（当"环没在转"）。"""
    try:
        ctx.grab()
        d = reader.read(getattr(ctx, "frame", None)) or {}
        return float(d.get("ring_bright", 0.0) or 0.0)
    except Exception:                                      # noqa: BLE001
        return 0.0


def wait_ring(ctx, timeout=RING_TIMEOUT, log=None, reader=None):
    """**等外圈转一圈**（流程 04）：环消失 = 解锁完成。返回 True=转完 / False=超时。

    ⚠️ 判据复用 `hud.DOOR_RING_MIN`（0.03）—— 别自己另发明阈值（同 `NightVisionReader` 的教训）；
       PC 端同步监测浮标上方金色外圈（`statue_pc_ring_enabled=False` 可回退仅门环）。
    ★ 2026-11-30 agent-6（改动C · D006 诊断）：累计 max_pc_rb / max_rb / seen / polls，
       超时与转完**两分支**都输出汇总（含 badge/环心坐标）。全部包在
       `statue_f_diag_enabled` 内：False=零新增日志，逐字节等同现状。
    """
    from core import hud
    r = reader or _ring_reader()
    pc_on = _statue_cfg_flag("statue_pc_ring_enabled", True)
    diag_on = _statue_cfg_flag("statue_f_diag_enabled", True)
    badge_xy = getattr(ctx, "_statue_badge_xy", None)
    t0 = time.time()
    seen = False          # 先看到"环在转"，才谈"转完"（防按 F 前就判转完）
    max_rb = 0.0
    max_pc_rb = 0.0
    last_pc = 0.0
    polls = 0

    def _summary():
        bx = float(badge_xy[0]) if badge_xy else PC_STATUE_DEFAULT_BADGE[0]
        by = float(badge_xy[1]) if badge_xy else PC_STATUE_DEFAULT_BADGE[1]
        return ("[雕像] 金环占比 max=%.4f cur=%.4f th=%.3f｜门环 max=%.4f th=%.3f"
                " seen=%s polls=%d badge=%s 环心=(%.0f,%.0f)"
                % (max_pc_rb, last_pc, PC_STATUE_RING_MIN, max_rb,
                   hud.DOOR_RING_MIN, seen, polls, badge_xy, bx, by - 95.0))

    while time.time() - t0 < timeout:
        rb = ring_bright(r, ctx)
        pc_rb = pc_statue_ring_ratio(getattr(ctx, "frame", None), badge_xy) \
            if pc_on else 0.0
        polls += 1
        last_pc = pc_rb
        if rb > max_rb:
            max_rb = rb
        if pc_rb > max_pc_rb:
            max_pc_rb = pc_rb
        if (rb > hud.DOOR_RING_MIN) or (pc_rb > PC_STATUE_RING_MIN):
            seen = True
        elif seen:
            if log:
                log("[雕像] 外圈转完（环亮 %.3f≤%.2f｜PC金环 %.4f≤%.3f）"
                    "→ 解锁完成"
                    % (rb, hud.DOOR_RING_MIN, pc_rb, PC_STATUE_RING_MIN))
                if diag_on:
                    log(_summary())
            return True
        time.sleep(POLL)
    if log:
        log("[雕像] 等外圈超时 %.1fs（没看到环消失）→ 交还，不硬闯" % timeout)
        if diag_on:
            log(_summary())
    return False


def interact_statue(ctx, act, log=None, timeout=RING_TIMEOUT, snap_cb=None):
    """**绿4 雕像交互**（流程 01+04）：扫寻浮标后按 F → 等外圈转一圈 → 解锁完成。

    返回 True=解锁完成 / False=失败（超时 / 没发出去）。
    ⚠️ 只发 F（不连按）—— 连按会打断进度（同门的教训）。
    ★ 2026-11-30 agent-6（改动C · D006 诊断）：新增可选 snap_cb；按 F 前调
       snap_cb("statue_f_pre")、按 F 返回后 ctx.grab()+snap_cb("statue_f_post")；
       [F] 浮标打分日志（命中/未命中都打，未命中输出 best score）。全部包在
       statue_f_diag_enabled 内：False=零新增日志/抓帧/读取，逐字节等同现状。
       纯观测，不新增任何 act/key_tap/turn_deg；ready=True 与按 F 仅一次保持不动。
    """
    pc_on = _statue_cfg_flag("statue_pc_ring_enabled", True)
    sweep_on = _statue_cfg_flag("statue_sweep_enabled", True)
    diag_on = _statue_cfg_flag("statue_f_diag_enabled", True)
    frame = getattr(ctx, "frame", None)
    badge_xy, bscore, bscale = _norm_badge(
        _find_statue_badge(frame) if pc_on else None)
    sweep_n = 0
    if pc_on and sweep_on and badge_xy is None and act is not None \
            and getattr(frame, "ndim", 0) == 3 and frame.shape[0] >= 600 \
            and frame.shape[1] >= 1000:
        turn_fn = getattr(getattr(ctx, "motion", None), "turn_deg", None)
        if not callable(turn_fn) and getattr(ctx, "inp", None) is not None:
            try:
                from core.motion import Motion
                turn_fn = Motion(ctx.inp).turn_deg
            except Exception:                              # noqa: BLE001
                turn_fn = None
        if callable(turn_fn):
            for _ in range(7):
                if not act(ctx, "雕像：扫寻交互浮标", True, turn_fn, 45.0):
                    break
                sweep_n += 1
                try:
                    ctx.grab()
                except Exception:                          # noqa: BLE001
                    pass
                badge_xy, bscore, bscale = _norm_badge(
                    _find_statue_badge(getattr(ctx, "frame", None)))
                if badge_xy is not None:
                    break
    try:
        ctx._statue_badge_xy = badge_xy
    except Exception:                                      # noqa: BLE001
        pass

    # ★ 2026-12-06 b28 P0-4（雕像按 F 前清「可拾取」面板 · D006 可回退）：
    #   雕像旁击杀怪掉落的「破裂木板(2000)」会弹出「可拾取 · H 拾取全部」面板并
    #   压在雕像 [F] 上，PC 端第一次 F 被面板抢去拾取木板 → 白等 6s 外圈超时并
    #   消耗 1/2 重试配额。检出面板时先按 H 拾取全部（顺手白拿掉落物）；若按过 H
    #   面板仍在（背包满无法拾取）才改按 ESC 关闭。无面板时零按键/零新增日志。
    clear_on = _statue_cfg_flag("statue_clear_pickup_before_f_enabled", True)
    try:
        import config
        clear_max = int((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
            "statue_clear_pickup_max_presses", 2) or 0)
    except Exception:                                      # noqa: BLE001
        clear_max = 2
    if clear_on and clear_max > 0:
        pu = _read_statue_pickup(getattr(ctx, "frame", None))
        if pu.get("found"):
            if log:
                log("[雕像] 雕像 [F] 前检出「可拾取」面板 keys=%s → 先清面板"
                    % (pu.get("keys") or []))
            pressed_h = False
            for _i in range(clear_max):
                key = "esc" if pressed_h else "h"
                label = ("雕像：清拾取面板（ESC 关闭）" if key == "esc"
                         else "雕像：清拾取面板（H 拾取全部）")
                if act is not None:
                    ok = act(ctx, label, True, ctx.inp.key_tap, key)
                    if not ok:
                        if log:
                            log("[雕像] 清拾取面板按 %s 被拦 → 停止清理"
                                % key.upper())
                        break
                else:
                    try:
                        ctx.inp.key_tap(key)
                    except Exception as e:                 # noqa: BLE001
                        if log:
                            log("[雕像] 清拾取面板按 %s 异常：%s"
                                % (key.upper(), e))
                        break
                pressed_h = pressed_h or key == "h"
                time.sleep(PICKUP_CLEAR_SETTLE)
                try:
                    ctx.grab()
                except Exception:                          # noqa: BLE001
                    pass
                pu = _read_statue_pickup(getattr(ctx, "frame", None))
                if not pu.get("found"):
                    if log:
                        log("[雕像] 「可拾取」面板已清除 → 继续按 F 解锁")
                    break
                if key == "h" and log:
                    log("[雕像] 按 H 后面板仍在（可能背包满）→ 下一拍改按 ESC 关闭")
            if pc_on:
                badge_xy, bscore, bscale = _norm_badge(
                    _find_statue_badge(getattr(ctx, "frame", None)))
                try:
                    ctx._statue_badge_xy = badge_xy
                except Exception:                          # noqa: BLE001
                    pass

    # ★ 改动C 诊断：[F] 浮标打分日志（命中/未命中都打，未命中输出 best score）。
    if diag_on and log:
        if badge_xy is not None:
            log("[雕像][F] 浮标 center=(%.1f,%.1f) score=%.3f scale=%.2f"
                " th=%.2f 扫寻次数=%d"
                % (badge_xy[0], badge_xy[1], bscore, bscale,
                   PC_STATUE_BADGE_TH, sweep_n))
        else:
            log("[雕像][F] 浮标未命中 best score=%.3f scale=%.2f th=%.2f"
                " 扫寻次数=%d → 仍按 F 兜底"
                % (bscore, bscale, PC_STATUE_BADGE_TH, sweep_n))

    ready = True
    # ★ 改动C 诊断：按 F 前抓帧（force 绕节流，受 live_snap_enabled/max_files 双闸）。
    if diag_on and callable(snap_cb):
        try:
            snap_cb("statue_f_pre")
        except Exception:                                  # noqa: BLE001
            pass
    if act is not None:
        ok = act(ctx, "雕像：按 F 解锁", ready, ctx.inp.key_tap, "f")
        if not ok:
            if log:
                log("[雕像] 按 F 被拦（闸门/配额）→ 不解锁")
            return False
    else:
        try:
            ctx.inp.key_tap("f")
        except Exception as e:                             # noqa: BLE001
            if log:
                log("[雕像] 按 F 异常：%s" % e)
            return False
    # ★ 改动C 诊断：按 F 返回后抓帧。
    if diag_on and callable(snap_cb):
        try:
            ctx.grab()
        except Exception:                                  # noqa: BLE001
            pass
        try:
            snap_cb("statue_f_post")
        except Exception:                                  # noqa: BLE001
            pass
    if log:
        log("[雕像] 已按 F → 等外圈转一圈（流程 04）")
    return wait_ring(ctx, timeout=timeout, log=log)
