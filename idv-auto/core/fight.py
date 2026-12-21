# -*- coding: utf-8 -*-
"""打怪自动化（2026-10-21 用户拍板：「怪不会自己走，遇到怪直接打」）。

从 `tools/assist.py::AssistedRunner` 提取的最小打怪核心——该项目**最初完成的
打怪自动化**就在那边（F4 独立辅助工具，未接状态机）。本模块把
「切武器 → 闭环对准（视场锥）→ 技能 R（贴近闸）→ 出刀」接成**状态机可调用**
的一回合（`fight_threat`），由 `tasks.states.Explore` 的威胁分支调用。

依赖（全部已在 core/）：`hud.RadarReader`（雷达/圆盘读数）、`hud.hue_mask`、
`hud.RADAR_DISC_BAND/RADAR_THREAT_BAND`（真彩基准色段）、`config.MOTION`
（转向增益/锚点，与 assist.py 字面一致）。
⚠️ `cone_angle`/`_loose_hue`/常量与 `tools/assist.py` **同源副本**（改要两边）——
   同 `config.MOTION` 与 assist 的"字面一致"先例。

流程（一回合阻塞 ~2-6s，调用方下一拍重评 threats）：
  ① 武器未切 → 按槽位键切武器（用户拍板：武器 1 号位，**保持武器形态不切回**）；
  ② `aim_at_threat` 闭环：读视场锥 → 拖拽转向 → 重读（最多 AIM_MAX_STEPS 段，
     含"拖拽被游戏吞"检查——assist 2026-09-30 实锤的同锚点去重问题）；
  ③ aligned/追身 lost ⇒ 技能 R（r ≤ SKILL_R 贴近闸）+ 出刀（tap ATTACK_PT）；
  ④ unreliable/timeout/stuck ⇒ **不出刀**（背对怪空砍毫无意义），下一拍再试。

保底（用户指定）：六件套买「被遗忘的信仰」（武器，槽 1）+「谎言之眼」（夜视仪，
Alt 独立键）——见 `core/loadout.py::WANT` 与 `config.LOADOUT`。
"""
import math
import time

import cv2
import numpy as np

from . import hud

# ---------------- 参数（默认值与 tools/assist.py 字面一致，改要两边）----------------
# ★ 2026-10-21：可调参数集中到 `config.FIGHT`（单一真源），此处只是兜底默认值；
#   模块级常量保留供直接调用/测试使用。
_CFG = {}


def _cfg():
    """读 `config.FIGHT`（每次读，测试可 patch；缺失键回落模块默认）。"""
    global _CFG
    try:
        import config as _c
        _CFG = dict(getattr(_c, "FIGHT", {}) or {})
    except Exception:                                     # noqa: BLE001
        _CFG = {}
    return _CFG


ATTACK_PT = (960, 500)      # 攻击落点（config.FIGHT["attack_pt"] 可覆盖）
ATTACK_SETTLE = 0.5         # 出刀后等命中反馈（秒）
AIM_TOL_DEG = 12.0          # |Δ| ≤ 此值 ≈ 已对准，允许砍
AIM_MIN_R = 0.60            # 视场锥集中度低于此 = 读数不可信 → 不许硬转
AIM_MAX_STEPS = 4           # 闭环修正最多转几段；超了直接砍（assist 同款）
AIM_CHUNK = 350             # 单段拖动上限（assist.AIM_CHUNK）
SKILL_KEY = "r"             # 武器技能键
SKILL_R = 60.0              # 技能贴近闸：r ≤ 此值才放（assist 实测"开太早=空放"）
SKILL_CD = 12.0             # 技能冷却（真机标定数据不足，先保守值）
SKILL_SETTLE = 0.4
AIM_SWALLOW_MIN_DEG = 3.0   # 拖拽吞没检查：预期锥动 ≥3° 才算"该动"
AIM_SWALLOW_LIMIT = 2       # 连续 2 次拖了没动 ⇒ 放弃本轮（受击硬直/动作锁）


def _p(key, default):
    """从 config.FIGHT 取参数（缺失 → 模块默认）。"""
    return _cfg().get(key, default)


def _loose_hue(hue, pad):
    """hue 区间两端各放宽 pad（assist 同源副本）。"""
    rngs = hue if isinstance(hue[0], (tuple, list)) else [hue]
    return [(max(0, lo - pad), min(179, hi + pad)) for lo, hi in rngs]


_DISC_HUE = _loose_hue(hud.RADAR_DISC_BAND["hue"], 2)      # 金黄圆盘（剔）
_THREAT_HUE = _loose_hue(hud.RADAR_THREAT_BAND["hue"], 3)  # 红怪标记（剔）


def cone_angle(img, radar, R0=14, R1=48, k_mad=2.5):
    """读雷达「视场锥」的朝向。返回 `(角度deg, 集中度R)` 或 None。

    角度用**图像坐标**：0=右、+90=下 —— 与 `RadarReader.bearing_deg` 同一套。
    （assist 同源副本：剔除金黄圆盘与红怪光晕后，取环带亮像素的圆均值。）
    """
    prev_disc = getattr(radar, "_last_disc", None)
    radar._last_disc = None                  # 禁止用上一帧的陈旧圆盘中心
    dc = radar.disc_center(img)
    if dc is None:
        radar._last_disc = prev_disc
        return None
    cx, cy = dc
    x0, y0 = int(cx - R1), int(cy - R1)
    x1, y1 = int(cx + R1) + 1, int(cy + R1) + 1
    if x0 < 0 or y0 < 0 or x1 > img.shape[1] or y1 > img.shape[0]:
        return None
    p = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    V = hsv[:, :, 2].astype(float)
    ys, xs = np.mgrid[y0:y1, x0:x1]
    dist = np.hypot(xs - cx, ys - cy)
    m = (dist >= R0) & (dist <= R1)
    m &= ~(hud.hue_mask(hsv, _DISC_HUE, 100, 120) > 0)       # 剔金黄圆盘
    pur = hud.hue_mask(hsv, _THREAT_HUE, 60, 140)            # 剔红怪光晕
    pur = cv2.dilate(pur, np.ones((5, 5), np.uint8))
    m &= ~(pur > 0)
    if m.sum() < 50:
        return None
    v = V[m]
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med))) + 1e-6
    sel = m & (V > med + k_mad * mad)
    if sel.sum() < 20:
        return None
    a = np.arctan2(ys[sel] - cy, xs[sel] - cx)
    ang = float(np.degrees(np.arctan2(np.sin(a).mean(), np.cos(a).mean())))
    R = float(np.hypot(np.sin(a).mean(), np.cos(a).mean()))
    return ang, R


def _cone_angle_sector(img, radar, R0=12, R1=36, half_width=32.0, min_dv=6.0):
    """★ 2026-12-06 b29 P0-2（D006 可回退）：**角扇区亮区兜底朝向**。

    `cone_angle` 是「环带亮像素圆均值」——暗场/贴脸时亮区分散，集中度 R<0.60 判不可信。
    本兜底改判「哪一侧更亮」：在环带 `[R0,R1]` 内剔金盘与红标后，以 5° 为步长滑
    `-180..175` 的扇区中心，取**扇区内 V 中位 − 全环带 V 中位**最大的扇区；
    `>= min_dv` 才可信（返回 `(best_deg, 0.75)`，R 固定 0.75 以过 `AIM_MIN_R`）。
    全程不用陈旧盘心：先清 `radar._last_disc` 再读本帧金盘。
    """
    prev_disc = getattr(radar, "_last_disc", None)
    radar._last_disc = None                  # 禁止用上一帧的陈旧圆盘中心
    dc = radar.disc_center(img)
    if dc is None:
        radar._last_disc = prev_disc
        return None
    cx, cy = dc
    x0, y0 = int(cx - R1), int(cy - R1)
    x1, y1 = int(cx + R1) + 1, int(cy + R1) + 1
    if x0 < 0 or y0 < 0 or x1 > img.shape[1] or y1 > img.shape[0]:
        return None
    p = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    V = hsv[:, :, 2].astype(float)
    ys, xs = np.mgrid[y0:y1, x0:x1]
    dist = np.hypot(xs - cx, ys - cy)
    m = (dist >= R0) & (dist <= R1)
    m &= ~(hud.hue_mask(hsv, _DISC_HUE, 90, 100) > 0)       # 剔金黄圆盘
    red = hud.hue_mask(hsv, [(0, 14), (165, 180)], 55, 60)  # 剔红怪标记
    red = cv2.dilate(red, np.ones((5, 5), np.uint8))
    m &= ~(red > 0)
    if m.sum() < 25:
        return None
    med = float(np.median(V[m]))
    ang_pix = np.degrees(np.arctan2(ys - cy, xs - cx))
    best_deg, best_sc = None, None
    for deg in range(-180, 180, 5):
        adiff = np.abs((ang_pix - float(deg) + 180.0) % 360.0 - 180.0)
        sm = m & (adiff <= half_width)
        if int(sm.sum()) < 25:
            continue
        sc = float(np.median(V[sm]) - med)
        if best_sc is None or sc > best_sc:
            best_sc, best_deg = sc, deg
    if best_sc is None or best_sc < float(min_dv):
        return None
    return float(best_deg), 0.75


def _cone_with_fallback(img, radar):
    """读主视场锥；不可信（None 或 R<阈值）且开关开时用角扇区兜底（b29）。"""
    c = cone_angle(img, radar)
    if (c is None or c[1] < AIM_MIN_R) \
            and bool(_p("fight_cone_sector_fallback_enabled", True)):
        c2 = _cone_angle_sector(img, radar)
        if c2 is not None:
            return c2, True
    return c, False


_RADAR = None


def _radar():
    """雷达读数器惰性单例（同 nightvision._nv_reader 的先例）。"""
    global _RADAR
    if _RADAR is None:
        _RADAR = hud.RadarReader()
    return _RADAR


def _aim_at_threat(ctx, img, log=None):
    """闭环把视场锥转到怪方位（assist.aim_at_threat 的**分步提取版**）。

    返回 `(状态, 最新威胁dict或None)`；状态 ∈ aligned/lost/unreliable/stuck。
    每段拖拽走 `ctx.inp.drag`（锚点/增益用 `config.MOTION` 标定值）。
    """
    import config as _config
    gain = float(_config.MOTION.get("deg_per_px", 0.092))
    anchor = tuple(_config.MOTION.get("turn_anchor", (1400, 540)))
    chunk = int(_config.MOTION.get("max_step_px", 350))
    inp = getattr(ctx, "inp", None)
    motion = getattr(ctx, "motion", None)
    use_pc_turn = (
        str(getattr(_config, "PLATFORM", "mumu")).lower() == "pc"
        and callable(getattr(motion, "turn_deg", None))
    )
    if inp is None or (not use_pc_turn and not hasattr(inp, "drag")):
        return "lost", None
    radar = _radar()
    tol = float(_p("aim_tol_deg", AIM_TOL_DEG))
    max_steps = int(_p("aim_max_steps", AIM_MAX_STEPS))
    prev_cone, expect, swallowed = None, None, 0
    aim_last = None
    for i in range(max_steps):
        th = radar.detect_threat(img)
        if not th or th.get("bearing_deg") is None:
            return "lost", aim_last
        aim_last = th
        bearing = th["bearing_deg"]
        c = cone_angle(img, radar)
        # ★ 2026-12-06 b29 P0-2（D006）：主锥不可信（None 或 R<AIM_MIN_R）→ 角扇区兜底。
        if (c is None or c[1] < AIM_MIN_R) \
                and bool(_p("fight_cone_sector_fallback_enabled", True)):
            c2 = _cone_angle_sector(img, radar)
            if c2 is not None:
                if log:
                    log("[打怪] 主视场锥不可信 → 角扇区兜底朝向 %+.0f°" % c2[0])
                c = c2
        if not c:
            if log:
                log("[打怪] 读不到视场锥 → 本轮不转向")
            return "lost", aim_last
        cone, R = c
        if prev_cone is not None and expect is not None \
                and abs(expect) >= AIM_SWALLOW_MIN_DEG:
            moved = abs((cone - prev_cone + 180.0) % 360.0 - 180.0)
            if moved < AIM_SWALLOW_MIN_DEG:
                swallowed += 1
                if log:
                    log("[打怪] ⚠️ 第%d步拖拽疑似被吞（预期 %+0.0f° 实动 %.0f°，%d/%d）"
                        % (i, expect, moved, swallowed, AIM_SWALLOW_LIMIT))
                if swallowed >= AIM_SWALLOW_LIMIT:
                    if log:
                        log("[打怪] ✘ 连续 %d 次拖拽没生效 → 本轮不出刀（下一拍再试）"
                            % swallowed)
                    return "stuck", aim_last
            else:
                swallowed = 0
        prev_cone, expect = cone, None
        d = (bearing - cone + 180.0) % 360.0 - 180.0
        if R < AIM_MIN_R:
            if log:
                log("[打怪] 锥集中度 R=%.2f < %.2f → 朝向不可信，本轮不出刀" % (R, AIM_MIN_R))
            return "unreliable", aim_last
        if abs(d) <= tol:
            return "aligned", aim_last
        if use_pc_turn:
            # ★ 2026-12-06 b29 P0-2（D006）：PC 单步上限由 45° 放宽到
            #   `FIGHT["pc_aim_max_step_deg"]`（默认 90°，最多 4 段闭环仍 ≤360°）。
            max_step = max(10.0, float(_p("pc_aim_max_step_deg", 90.0) or 90.0))
            step_deg = max(-max_step, min(max_step, float(d)))
            expect = step_deg
            try:
                motion.turn_deg(step_deg)
            except Exception:
                return "lost", aim_last
        else:
            dx = int(round(d / gain))
            dx = max(-chunk, min(chunk, dx))
            if dx == 0:
                dx = 1 if d > 0 else -1
            expect = dx * gain
            ax, ay = anchor
            try:
                inp.drag((ax, ay), (ax + dx, ay),
                         total_ms=min(450, 150 + abs(dx)))
            except Exception:
                return "lost", aim_last
        try:
            r2 = ctx.grab()
            img = r2 if (r2 is not None and hasattr(r2, "shape")) else img
        except Exception:
            pass
    return "timeout", aim_last


_last_skill = 0.0


def _approach_threat(ctx, act, threats, *, log=None):
    """★ 2026-11-30 lead（bug③ · D006）：怪在出刀半径外徘徊时朝其方位主动前移一步。

    有界：调用方按 approach_max_steps 限步、approach_max_r 限距、fight_giveup_sec 限时。
    转向复用雷达 bearing_deg（图像坐标 0=右+90=下）与视场锥 cone_angle；读不到锥时
    退化为只前移（怪通常就在前方附近）。返回一句 note。所有动作经 act() 闸。
    """
    import config as _config
    motion = getattr(ctx, "motion", None)
    bearing = (threats or {}).get("bearing_deg")
    step_sec = float(_p("approach_step_sec", 0.4))
    turned = False
    if bearing is not None and motion is not None \
            and callable(getattr(motion, "turn_deg", None)):
        try:
            img = getattr(ctx, "frame", None)
            try:
                ctx.grab()
                img = getattr(ctx, "frame", None)
            except Exception:                             # noqa: BLE001
                pass
            c = cone_angle(img, _radar()) if img is not None else None
            if c:
                cone, _R = c
                d = (float(bearing) - cone + 180.0) % 360.0 - 180.0
                step_deg = max(-45.0, min(45.0, d))
                if abs(step_deg) >= 2.0:
                    act(ctx, "打怪接近：转向怪方位 %+0.0f°" % step_deg,
                        True, motion.turn_deg, step_deg)
                    turned = True
        except Exception:                                 # noqa: BLE001
            pass
    if motion is not None and callable(getattr(motion, "move", None)):
        try:
            act(ctx, "打怪接近：前移 %.2fs" % step_sec, True, motion.move, 1, 0, False)
            time.sleep(step_sec)
            try:
                motion.stop()
            except Exception:                             # noqa: BLE001
                pass
        except Exception:                                 # noqa: BLE001
            pass
    return "转向+前移" if turned else "前移"


def _attack_click(ctx, act, inp, label, apt):
    """出刀左键：PC 3D 锁鼠态优先原地左键（不移动光标），否则回退旧 tap(attack_pt)。

    ★ 2026-12-03 175228（D006 可回退）：`FIGHT["pc_inplace_attack_click"]=True`
    且输入通道具备 `left_click` 时走原地左键，避免 `tap(960,500)` 相对屏幕中心
    y=540 绝对移动导致每次抬视角 40px；MuMu/无 `left_click` 的单测桩自动回退
    旧的 `inp.tap(*attack_pt)`，行为逐项一致。
    """
    if (bool(_p("pc_inplace_attack_click", True))
            and callable(getattr(inp, "left_click", None))):
        act(ctx, label, True, inp.left_click)
        return
    act(ctx, label, True, inp.tap, apt[0], apt[1])


def fight_threat(ctx, act, threats, *, log=None, weapon_slot=None,
                 weapon_confident=True, skill_r=None, skill_cd=None):
    """对雷达上的怪执行**一次打怪回合**（阻塞 ~2-6s）。返回 `(结果, note)`。

    结果 ∈ {"hit", "gone", "aim_failed", "gate"}：
      hit        出刀完成（怪死没死下一拍由 threats 重评）；
      gone       动手前怪就消失（雷达抖动/已死）——**武器已切**，这一刀未发；
      aim_failed 方位没确认（unreliable/timeout/stuck）——不出刀，下一拍再试；
      gate       动作闸拦下（没真按）。

    `weapon_confident=False`（全局路线识别到的是 unknown 兜底猜测槽）时**不按槽位键**：
    已 armed 的保持当前手持直接瞄准/出刀；从未 armed 的也不赌槽位，日志写明
    「无可靠武器槽 → 不切槽」。默认 True = 旧行为（现有直接调用方不受影响）。

    `skill_r`/`skill_cd` 为 None 时从 `config.FIGHT` 读（单一真源）。
    """
    global _last_skill
    if weapon_slot is None:
        weapon_slot = str(_p("weapon_slot", "1"))
    if skill_r is None:
        skill_r = float(_p("skill_r", SKILL_R))
    if skill_cd is None:
        skill_cd = float(_p("skill_cd", SKILL_CD))
    attack_r = float(_p("attack_r_px", 60.0))
    inp = getattr(ctx, "inp", None)
    if inp is None:
        return "gate", "无输入通道"
    # ★ 2026-11-25 run7：雷达半径 74/75/89 时三刀全空，25/23/16 才命中。
    #   先按雷达半径做“贴近闸”，不贴近只瞄准/等待，不切武器也不出刀。
    r0 = (threats or {}).get("radius")
    if r0 is not None and float(r0) > attack_r:
        # ★ 2026-11-30 lead（bug③ · D006）：怪徘徊不冲脸 → 干等超过 idle_sec 后主动接近。
        #   有界步数/限距；怪半径>approach_max_r 视为太远/逃跑不追。False=旧纯等待。
        if bool(_p("approach_when_idle_enabled", False)):
            now = time.time()
            since = getattr(ctx, "_fight_wait_since", None)
            if since is None:
                try:
                    ctx._fight_wait_since = now
                except Exception:                         # noqa: BLE001
                    pass
                since = now
            steps = int(getattr(ctx, "_fight_approach_steps", 0) or 0)
            idle = float(_p("approach_idle_sec", 6.0))
            max_r = float(_p("approach_max_r", 160.0))
            max_steps = int(_p("approach_max_steps", 10))
            if (now - since) >= idle and float(r0) <= max_r and steps < max_steps:
                note = _approach_threat(ctx, act, threats, log=log)
                try:
                    ctx._fight_approach_steps = steps + 1
                except Exception:                         # noqa: BLE001
                    pass
                if log:
                    log("[打怪] 雷达 r=%.0f>%.0f 怪徘徊 → 主动接近 %d/%d（%s）"
                        % (float(r0), attack_r, steps + 1, max_steps, note))
                return "wait", "r=%.0f>%.0f，主动接近%d/%d" % (
                    float(r0), attack_r, steps + 1, max_steps)
        if log:
            log("[打怪] 雷达 r=%.0f > 出刀半径 %.0f → 等怪贴近，本拍不出刀"
                % (float(r0), attack_r))
        return "wait", "r=%.0f>%.0f，等贴近" % (float(r0), attack_r)
    # 进入出刀流程：清零接近计数，下次遭遇重新计时
    try:
        ctx._fight_wait_since = None
        ctx._fight_approach_steps = 0
    except Exception:                                     # noqa: BLE001
        pass
    # ① 切武器（保持形态：ctx 级标记防重复——用户口径"打完保持武器即可"）
    if not getattr(ctx, "_fight_weapon_armed", False):
        if not weapon_confident:
            # ★ 2026-12-05 idv_b13_stability（D006 可回退）：槽位来自 unknown 猜测
            #   （如 4:0.44 空槽）→ 绝不按槽位键，避免把空槽/道具当武器切走丢刀。
            if log:
                log("[打怪] 无可靠武器槽 → 不切槽（沿用当前手持，槽位猜测=%s）"
                    % weapon_slot)
        else:
            try:
                act(ctx, "打怪①：切武器（按槽位 %s）" % weapon_slot,
                    True, inp.key_tap, weapon_slot)
            except Exception as e:                        # noqa: BLE001
                return "gate", "切武器异常 %s" % e
            try:
                ctx._fight_weapon_armed = True
            except Exception:                             # noqa: BLE001
                pass
            time.sleep(0.35)           # 切槽位后等界面反应（assist SNIFF_SETTLE 同量级）
    # ★ 2026-11-30 agent-6（改动B · D006）：大地图贴身红标兜底威胁。
    #   关图后小雷达不报（RadarReader 与 map_red 是两套独立源），旧逻辑会因
    #   detect_threat=None 返回 lost/None → 判 gone 从不出刀。这里对**所有**
    #   source=="map_red" 的贴身威胁直接强出刀保命（attack_r=60）；
    #   ★ 2026-12-06 b29：带 bearing_deg 的先按大地图方位转向再出刀（见下）。
    #   仅 p4_force_on_map_red=True 生效；False=完全恢复旧行为（交给 _aim_at_threat）。
    if (bool(_p("p4_force_on_map_red", True))
            and isinstance(threats, dict)
            and threats.get("source") == "map_red"):
        near = threats.get("radius")
        if near is not None and float(near) <= attack_r:
            # ★ 2026-12-06 b29 P0-2（D006 可回退）：**出刀前按大地图方位转向**。
            #   b28 前 map_red 只认 bearing=None 盲挥；b29 让 _detect_map_threat 带方位角，
            #   有方位角 → 读锥（角扇区兜底）按差值转向（≤pc_aim_max_step_deg/步、最多 2 步）；
            #   无锥可读/无方位角且非首刀（blind_hit_idx≥1）→ 每刀右转 90° 扫射。
            #   首刀且无方位角（blind_hit_idx=0）保持 0 转向，逐字节兼容旧 selftest。
            _bearing = threats.get("bearing_deg")
            _turn_on = bool(_p("map_red_turn_before_attack_enabled", True))
            _motion = getattr(ctx, "motion", None)
            try:
                import config as _config
                _pc = str(getattr(_config, "PLATFORM", "mumu")).lower() == "pc"
            except Exception:                             # noqa: BLE001
                _pc = False
            if (_turn_on and _pc
                    and callable(getattr(_motion, "turn_deg", None))):
                _tol = float(_p("aim_tol_deg", AIM_TOL_DEG))
                _max_step = max(10.0, float(_p("pc_aim_max_step_deg", 90.0) or 90.0))
                _c = None
                if _bearing is not None:
                    _img = getattr(ctx, "frame", None)
                    try:
                        _r = ctx.grab()
                        _img = (_r if (_r is not None and hasattr(_r, "shape"))
                                else getattr(ctx, "frame", _img))
                    except Exception:                     # noqa: BLE001
                        pass
                    if _img is not None:
                        try:
                            _c = _cone_with_fallback(_img, _radar())[0]
                        except Exception:                 # noqa: BLE001
                            _c = None
                if _c and float(_c[1]) >= AIM_MIN_R:
                    for _i in range(2):
                        _d = (float(_bearing) - _c[0] + 180.0) % 360.0 - 180.0
                        if abs(_d) <= _tol:
                            break
                        _step = max(-_max_step, min(_max_step, _d))
                        try:
                            act(ctx,
                                "打怪④：map_red 按大地图方位转向 %+.0f°" % _step,
                                True, _motion.turn_deg, _step)
                        except Exception:                 # noqa: BLE001
                            break
                        if log:
                            log("[打怪] map_red 按大地图方位 %+.0f° 转向 %+.0f°"
                                % (float(_bearing), _step))
                        if abs(_d) <= _max_step:
                            break
                        # 第二步前重抓一帧并重读锥（上一段转完后朝向已变）。
                        try:
                            _r2 = ctx.grab()
                            _img2 = (_r2 if (_r2 is not None and hasattr(_r2, "shape"))
                                     else getattr(ctx, "frame", None))
                            _c2 = (_cone_with_fallback(_img2, _radar())[0]
                                   if _img2 is not None else None)
                        except Exception:                 # noqa: BLE001
                            _c2 = None
                        if not _c2 or float(_c2[1]) < AIM_MIN_R:
                            break
                        _c = _c2
                elif int(threats.get("blind_hit_idx") or 0) >= 1:
                    # 连刀盲挥（无锥可读 / 无方位角）：每刀右转 90°，扫射而非重复同一朝向。
                    try:
                        act(ctx, "打怪④：map_red 盲挥换向 +90°", True,
                            _motion.turn_deg, 90.0)
                    except Exception:                     # noqa: BLE001
                        pass
            _apt = tuple(_p("attack_pt", ATTACK_PT))
            try:
                _attack_click(ctx, act, inp,
                              "打怪④：大地图贴身红标(r=%.0f)→强制出刀保命" % float(near),
                              _apt)
            except Exception as e:                        # noqa: BLE001
                return "gate", "强制出刀异常 %s" % e
            time.sleep(ATTACK_SETTLE)
            return "hit", "大地图贴身红标兜底 → 强制出刀保命（map_red r=%.0f）" % float(near)
        return "wait", "map_red r=%.0f>%.0f，等贴近" % (float(near or 0.0), attack_r)
    # ② 闭环对准
    img = getattr(ctx, "frame", None)
    try:
        ctx.grab()
        img = getattr(ctx, "frame", None)
    except Exception:                                     # noqa: BLE001
        pass
    if img is None:
        return "aim_failed", "拿不到帧"
    status, aim_last = _aim_at_threat(ctx, img, log=log)
    if status == "lost" and aim_last is None:
        return "gone", "动手前怪已从雷达消失（武器已切，未出刀）"
    if status not in ("aligned", "lost"):
        # 瞄准锥读数失败（历史真机 84% aim_failed）；怪已经贴脸时不能站着挨打。
        # 用户 2026-11-25：这个模式的怪会追着打，必须先迎战保命。
        force = bool(_p("p4_force_attack", False))
        near = (aim_last or {}).get("radius")
        if force and near is not None and float(near) <= attack_r:
            _apt = tuple(_p("attack_pt", ATTACK_PT))
            try:
                _attack_click(ctx, act, inp,
                              "打怪④：瞄准失败但怪贴近(r=%.0f)→强制出刀" % float(near),
                              _apt)
            except Exception as e:                    # noqa: BLE001
                return "gate", "强制出刀异常 %s" % e
            time.sleep(ATTACK_SETTLE)
            return "hit", "瞄准失败但怪贴近 → 强制出刀保命（aim=%s）" % status
        return "aim_failed", "方位未确认（aim=%s）→ 不出刀" % status
    # ③ 技能 R（贴近闸；assist 实测"开太早=对空气放格挡"）
    r_now = (aim_last or {}).get("radius")
    if r_now is not None and float(r_now) > attack_r:
        if log:
            log("[打怪] 对准完成但 r=%.0f > 出刀半径 %.0f → 等贴近，不出刀"
                % (float(r_now), attack_r))
        return "wait", "r=%.0f>%.0f，等贴近" % (float(r_now), attack_r)
    skill_note = ""
    if r_now is not None and r_now <= skill_r \
            and (time.time() - _last_skill) >= skill_cd:
        try:
            act(ctx, "打怪③：武器技能（按 R，r=%.0f）" % r_now,
                True, inp.key_tap, SKILL_KEY)
            _last_skill = time.time()
            time.sleep(SKILL_SETTLE)
        except Exception:                                 # noqa: BLE001
            pass
    elif r_now is not None:
        skill_note = "（R 未放：r=%.0f>%s 或 CD 中）" % (r_now, skill_r)
    # ④ 出刀
    _apt = tuple(_p("attack_pt", ATTACK_PT))
    try:
        _attack_click(ctx, act, inp, "打怪④：出刀（左键）%s" % skill_note, _apt)
    except Exception as e:                                # noqa: BLE001
        return "gate", "出刀异常 %s" % e
    time.sleep(ATTACK_SETTLE)
    return "hit", "出刀完成%s" % skill_note
