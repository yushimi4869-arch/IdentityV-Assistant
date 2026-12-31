"""状态实现 —— **真实状态机**（2026-09-27 落地，替换此前的纯占位版）。

设计原则（骨架里那句"宁可 NotImplemented，也不瞎写坐标"现在有了执行机制）：

  1. **有实测判据的转移，才写真判断。** 没有判据的一律走 `_Uncalibrated`：
     进入即告警、**不发任何输入**、把"缺什么"写清楚。
  2. **所有动作只有一个出口：`_Base.act()`。** 它同时检查
     ① 守护层（阶段 / 每日配额 / 强制休息，D006+D007）
     ② 该动作的坐标是否已标定
     任一不过 → 不发输入，把"想做但被拦"记进 `ctx.intents`（**observe 阶段的主要产物**）。
     这正是灰度 observe 模式该有的样子：状态机在真实画面上**完整地跑**，
     但一根手指都不伸出去，用户拿到的是一张"它打算干什么"的清单。

  ── 当前能真正执行的动作 ───────────────────────────────────────
      · `MapNav` 点「导航至出口」：坐标两次独立采集吻合 1px，
        且带**存在性检测**（正 0.989 / 负 0.474 / 空档 0.515，阈值 0.60）——
        连"按钮不在时拿不到 click 坐标"都做进了接口。这是全项目判据最硬的一处。
      · **移动/转向**：`KeyMotion` 已落地（2026-09-27 重写，见 core/motion.py）；
        `READY["motion"]` **2026-09-28 真机验证（五键全绿）后已晋级为 True** →
        Explore/FollowLine/Evacuate 现在**会真的发 WASD**。⚠️ 这已不再有"只记意图"这层保护，
        真正的护栏只剩 `stage` 配额（observe 阶段零输入）。

  ── 动作通道到底是什么（★ 2026-09-27 修正，此前这里写错了一整段）────
      ⚠️ **旧注释说「core/input.py 只有 tap/drag/hold，没有 key()」—— 这是事实错误的**，
         而且它把整个移动层的设计带偏了（害得"寻路"被当成"要标定屏幕坐标"的事）。
      真实情况是**两条通道都有**：
        · **键盘**（`key_down/key_up/key_tap/key_hold/key_combo`，传 **PC 扫描码**）
          → 走 MuMu 的键位映射，**等价真人按键，不需要任何屏幕坐标**。
          STATE 里写的"G 开地图""R 拾取"**本来就是按键**，可以直接发，不用找落点。
        · **触摸**（`tap/drag/hold`）→ 只留给**没有键**的东西：目前**只有转视角**
          （IPC 没有 mouse 事件，所以只能在无鼠标模式下拖屏幕）。
      所以现在的分工是：
        · **移动** = `core/motion.py::KeyMotion`（WASD 长按 + Shift 奔跑，无坐标）；
        · **转向** = 同一个 KeyMotion 的 `turn()`（触摸拖动，锚点/增益真机标定过）；
        · **点 UI** = 触摸（`lobby.py` 那套"OCR 认出框再点框中心"的铁律）。
"""
import time
from contextlib import contextmanager

import cv2
import numpy as np

import config
from core import state as st, vision
from core.motion import trigger_run_toggle

# ---------------------------------------------------------------- 闸门开关
# 各动作的坐标标定状态。**False → act() 只记录意图、绝不发输入。**
# ★ 把某项改成 True 等于给自动化"开闸"，属于灰度晋级动作 → 见 D006，别顺手改。
READY = dict(
    # 移动/转向。★ 2026-09-28 18:2x **真机验证 + 灰度晋级**（D006）→ True。
    #   五键全绿（`tools/motion_probe.py`，退出码全 0；证据帧 `logs/motionprobe/`）：
    #     w   --forward 1                held=['w']         14.84%  目视：石台/铁门视差逼近（前进）
    #     s   --forward -1               held=['s']         13.07%  往返抵消 P2≈P0（后退）
    #     a   --forward 0 --strafe -1    held=['a']         30.18%  相机左移（左）
    #     d   --forward 0 --strafe 1     held=['d']         28.97%  相机右移（右）
    #     run --forward 1 --run          held=['shift','w'] 21.44%  位移更大
    #   ⚠️ 工具坑：`motion_probe` 的 `--forward` **默认值是 1** → 只传 `--strafe` 是**斜走**，
    #      纯平移必须显式 `--forward 0`（本轮据此作废过两次 a/d 读数）。
    #   ⚠️ 前提：`core/vision.py::Debounce` 已在 —— 没它状态机会逐帧
    #      在 Explore↔FollowLine 横跳、每拍 release() 松键 → 角色原地抽动走不起来。
    #      开闸时窗口是 `on_k=2/off_k=5`（≈0.2s）；**同日 18:5x 试跑发现 0.2s 在真机上不够**
    #      （照样横跳 → 走路一顿一顿）→ 已重标 `off_k=40`（≈1.8s，见 `config.GUIDE_DEBOUNCE`）。
    #   ⚠️ 转向（turn_ready）仍是 2026-09-27 F4 那一次标定，本次**没重验**。
    motion=True,
    # 按 G 开地图。★ 2026-09-29 **开闸**（用户指定"先做产出、然后保证撤离链稳定"）。
    #   键位 2026-09-27 实测通过（`tools/key_probe.py --key g`），且 `NavBrain` 已经
    #   在**同一局真机**里用 G 开/关图几十次（`logs/live/run_nosniff.log`
    #   的 `导航：开地图(定位)` / `导航：关地图(g)`）⇒ 数据源与动作都验过了。
    #   ⚠️ 这一闸曾经拦着整条撤离链：`Extract` 发不出 G ⇒ 背包一过阈值就**空转**。
    #   ⚠️ 配套已就位：`Extract` 走 `core.nav.open_map()`（**闭环**：按 G → 等闸真的为真），
    #      `MapNav` 点完按钮走 `core.nav.close_map()`（**闭环**：已关着就绝不再按 G）。
    open_map=True,
    q_scan=True,        # ★ P4：关图后 Q 扫描（键位已真机验证，Step 3-B 解锁）
    nav_button=True,    # 点「导航至出口」：(1820,222) 实测 + 存在性检测，唯一敢放开的
    # 结算界面「继续」。★ 2026-09-29 实测 + 改为**按 OCR 框点击** → True。
    #   为什么改：结算有两类文案 ——
    #     · 「点击任意区域继续」（判决页 f1 / evac1-s14）→ 点哪都算，屏幕中央也行；
    #     · 「点击继续」= **一个具体按钮**（详情页 f2 / settle_b / 死亡镜头 f3）→ 中心**点不动**。
    #   证据：旧硬编码 (960,540) 在详情页零反应；adb 点真按钮中心 **(965,946) 成功推进**两次。
    #   落点来源（离线跑 `SettleReader` 4 帧，全部 1920×1080）：
    #     now.png / f2 / settle_b → 「点击继续」框中心 **恒为 (965,954)**（成败两式同坐标）
    #     f1 / s14 → 「点击任意区域继续」框中心 (962,1028)
    #   ⇒ 结算状态按 `s["anchors"]` 点击，读不到框才退到 `config.SETTLE_CONTINUE_PT`。
    settle_continue=True,
    # 大厅「当前背包为空，是否继续匹配？」模态确认框 → 点「确定」。
    # ★ 2026-09-29 落地 + 开闸。证据：实拍帧 `pngshots/lobby_dlg/bag_empty.png`，
    #   窄带二级 OCR 一次读全（标题 + 取消@(730,648) + 确定@(1191,648)），
    #   与 adb 实点 (1191,643)**成功进匹配**吻合（ground truth）。
    #   为什么必须处理：弹窗是模态，但**没遮住**右下「开始推演」，全屏 OCR 照样读得到
    #   → `ui_mode` 仍是 `lobby` → 状态机反复点那个被挡住的按钮 → 最终卡死（真机已复现）。
    #   ⚠️ 必须有 `hud` 的标题校验才算认出；**没读到「确定」字样就不点**（D008 不盲点）。
    lobby_dialog=True,
    # 提交清单右下角「一键提交」（**本局的战利品就靠这一下入库**）。
    # ★ 2026-09-29 落地 + 开闸。为什么敢开（与 `nav_button` 同一套理由，D008）：
    #   · 目标是**固定屏位 UI 按钮**（不是世界锚定 UI，铁律 #4 不适用）；
    #   · **存在性先过 OCR**才给坐标 —— `hud.SubmitButtonReader` 的 `found=False`
    #     时 `click` 直接是 **None**，接口层面就点不了（想盲点也点不了）；
    #   · 窄带边界**扫过空档**（`.probe_submit_band.py` 40 候选 40/40 双绿）；
    #   · 正/负样本同局对照：「一键提交」在未提交帧有、已提交帧**整条消失**。
    #   ⇒ 唯一会点的情况 = 画面上**确实读到了**那四个字。误点的前提是 OCR 凭空造字。
    submit_click=True,
    # 提交后按 L「揭示真相」（**撤离链的最后一环**：L → 真相揭示判决 → 结算）。
    # ★ 2026-09-29 **开闸**（D006 灰度晋级）。此前只知语义（D027）、不知按下去发生什么；
    #   用户手采了 7 帧真彩样本（归档 `pngshots/p0_L_sample/`，来源
    #   `…/Screenshots/按下L揭示真相后的样本画面`）把整条链路钉成实证：
    #     L1 提交清单·已提交态（可带出辞章 6/6，按钮已消失）
    #       ──按 L──▶ L2「真相揭示」判决页（`本局提交 39700` + `点击任意区域继续`）
    #       ──几秒后**自动**──▶ L3 详细结算（带出价值 38000/39700）─▶ L4 结算人数 ─▶ L5 回大厅
    #   ⇒ ① 键位对（L 真的把界面推进了）；② L 之后**不需要**再按任何键（自动进结算）；
    #     ③ 顺序有代码死锁兜底（`Submit` 只在"按钮连消失 2 拍 + 证据闸"之后才可能按 L，
    #        见该状态的注释 + selftest [16c]/[16d]）—— 开闸不会让它在错误时机按 L。
    #   ⚠️ 仍然**不可逆**：只有 `Submit` 状态会按 L，且必须已判定"提交生效"。
    reveal_truth=True,
    # 按 F 开箱 / 开门。判据全是**实拍标定 + 已单独回归**的：
    #   · 门   `hud.DoorPromptReader`  固定屏位，字形三模板，空档 [0.534, 1.000] → 阈 0.75
    #   · 箱子 `hud.InteractBadgeReader` 世界锚定，模板匹配，空档 [0.605, 0.875] → 阈 0.75
    #   · 触发方式（门=边沿 / 箱=电平）由 `core.interact.InteractPolicy` 管，
    #     行为等价于 `tools/assist.py::try_interact`（selftest [31] 已钉 11 条）。
    # ★ 2026-09-29 00:2x **用户点头 → 开闸**（"123一起做了吧"）。
    #   selftest [31]/[33] 已把行为钉死（门=边沿 / 箱=电平 / 进度环不按 / 已开门禁按 /
    #   拾取面板护栏 / 连按 6 次收手 8s）。开闸即真发 `key_tap("f")`。
    #   ⚠️ 门是**边沿触发**：`_door_armed` 记忆挂在 ctx 上（跨状态），不要改回 per-state。
    interact=True,
    # 开局维修物品（`core.lobby.LobbyRepair` 的 OCR→点图标→校验 链）。
    # ★ 2026-09-29 开闸：用户原话流程（背包→维修全部→确认→返回）。
    #   每一步都先 OCR 认出界面才点，认不出**一个点击都不发**（D008 不盲点）。
    repair=True,
    # 导航决策层（`core.nav.NavBrain`）用的**纯 UI 动作**：开/关地图(G)、切「我的位置」视图。
    # ★ 全是 UI 开关 —— 不改位置、不耗资源、不开箱、不出刀。
    #   G 的键位 2026-09-27 已实测通过。
    #   ⚠️ 2026-09-29 纠正：「我的位置」**不需要点**（G 的默认视图就是它，实测 player 2/2
    #      不点任何按钮就能读到）；`config.NAV["mypos_icon"]` 默认留空 = 该分支不触发。
    #      详见 config.NAV 那段注释（含一条被作废的误诊）。
    #   ⚠️ 本闸之外的**总闸**是 `config.NAV["enabled"]` —— 关着时 NavBrain 根本不被调用。
    nav_map=True,
    # 提神嗅盒（`core/sniff.py`）：按 1/2/3 换手持（**幂等**）+ 点左键启用（**toggle**）。
    # ★ 2026-09-29 用户指定「全自动：自动开 + 开了就跑」→ 开闸。
    #   本链有**两道**结构保护（都在 `core/sniff.py` 里，且有离线断言）：
    #     ① `plan_load_sniff` 在嗅盒**已开着**时**必返回不动作** ——
    #        唯一危险方向（盲按 toggle 把开着的 buff 关掉）被结构性封死；
    #     ② 点完左键**复读校验**（黄条亮才算成），没亮**不连按**；
    #        连续 `nochange_limit` 次失败 → **整套停用**并告警。
    #   ⚠️ 本闸之外的**总闸**是 `config.SNIFF["enabled"]`（关着时连读数都不做）。
    #   ⚠️ 同源实现 `tools/assist.py::_enable_sniff_for_load` 真机跑过；本版是"搬进主链"的
    #      版本 → **首次真机使用必须盯 `[嗅盒]` 日志行**，确认读数与实况一致。
    sniff=True,
    # 开局手持 = **4 号位武器**（`config.WEAPON_ON_ENTRY`，用户 2026-09-29 指定）。
    #   按槽位键是**幂等**的（只是"选槽"）→ 不存在"按错把东西换掉"的风险；
    #   唯一副作用是"会顶掉嗅盒 buff"，而此刻**还没开嗅盒**（开局 light + 冷却）
    #   ⇒ 这一拍做最安全。见 `_Base._arm_weapon` 那段注释。
    weapon_default=True,
    # ★★ 2026-10-01 夜视仪（按 Alt 开/关）。**这是"有没有标定过"的闸**，不是"要不要用"。
    #   标定链路的证据（三处独立一致）：
    #     · 键位：`core/input.py:104` `IDV_KEYS["torch"]="alt"`、`SCANCODE["alt"]=56`；
    #     · 语义：`core/hud.py:1557` 槽位注释「alt = 夜视仪」、`core/sniff.py:48` 同口径；
    #     · 判据：`core/hud.py::NightVisionReader` 已用 `pngshots/p2_indoor/nv_off.jpg`
    #       vs `nv_on.jpg`（**同机位同场景、只差夜视仪**）标定：世界区 luma ×1.303，
    #       阈值 `NV_RATIO_ON=1.12`（留一半余量），回归在 `tools/selftest.py::[18]`。
    #   ⚠️ 它**只**允许"按 alt"这一个动作；"什么时候按"由 `NIGHT_VISION["enabled"]`
    #      与进楼判定决定（见 `core/nightvision.py`）。
    night_vision=True,
    # ★ 2026-12-02 220447：Explore 中检出「游戏设置页」→ 补按 ESC 退出（D006 可回退）。
    settings_esc=True,
    # ★ 2026-12-02 220447：槽1 上方血量 <= 阈值 → 点按一次 E 回血（D006 可回退）。
    heal=True,
)


class ActionBlocked(RuntimeError):
    """strict 模式下被闸门拦下的动作。"""


def _motion(ctx):
    if ctx.motion is None:
        raise RuntimeError("ctx.motion 未接（core.motion.KeyMotion 未创建）")
    return ctx.motion


def _rel_mouse_set(ctx, enable, reason):
    """软调用 engine 侧 `ctx.relative_mouse(enable: bool) -> bool`。

    缺失/不可调用 → 视为不支持，继续旧行为（vendored 旧版不能崩）；
    调用失败吞异常并记日志，绝不抛到状态机。返回是否成功置位。
    """
    fn = getattr(ctx, "relative_mouse", None)
    if not callable(fn):
        return False
    try:
        ok = bool(fn(bool(enable)))
    except Exception as e:                      # noqa: BLE001
        try:
            ctx.log(f"relative_mouse {'on' if enable else 'off'} 失败: "
                    f"{type(e).__name__}: {e}")
        except Exception:                       # noqa: BLE001
            pass
        return False
    try:
        ctx.log(f"relative_mouse {'on' if enable else 'off'} reason={reason}")
    except Exception:                           # noqa: BLE001
        pass
    return ok


@contextmanager
def _relative_mouse(ctx, reason):
    """转向窗口：进入前开相对鼠标，finally 一律关（含任何异常兜底路径）。"""
    activated = False
    if callable(getattr(ctx, "relative_mouse", None)):
        activated = _rel_mouse_set(ctx, True, reason)
    try:
        yield
    finally:
        if activated:
            _rel_mouse_set(ctx, False, reason)


def _begin_round(ctx, origin):
    """收纳已进入的对局；Observe/输入探针不写对局台账。"""
    q = getattr(ctx, "quota", None)
    if q is None or not q.allows_input() or q.effective_max() <= 0:
        return
    if origin == "settle" and getattr(ctx, "_round_closed", False):
        return                    # 结算多页或缓存回跳不能另开一局
    was_active = q.round_active
    rec = q.start_round(observed=True, origin=origin)
    if not was_active:
        ctx._round_closed = False
        ctx._round_result = {}
        ctx.log(f"[对局] 收纳当前局 {rec['round_id'][:8]}（{origin}）")


def _reset_interact_policy(ctx):
    """新一局/新回合：复位交互策略的室内/撤离记忆，防跨局残留（D006 可回退）。"""
    pol = getattr(ctx, "interact_policy", None)
    if pol is None:
        return
    try:
        pol.indoor = False
        pol.evacuating = False
        pol._door_armed = True
        pol._suppress_until = 0.0
        # ★ 2026-12-06 P0-1（D006 可回退）：坐标黑名单不跨局残留。
        #   ⚠️ 测试桩可能没有这个方法 → `callable` 兼容，绝不抛。
        _clear_bl = getattr(pol, "clear_chest_blacklist", None)
        if callable(_clear_bl):
            _clear_bl()
    except Exception:
        pass


def _finish_round(ctx):
    """确认回大厅后才记账；最后一局的结算点击仍可完成。"""
    q = getattr(ctx, "quota", None)
    if q is None or not q.round_active:
        return
    row = q.end_round(**getattr(ctx, "_round_result", {}))
    if row is not None:
        ctx._round_closed = True
        ctx.rounds = getattr(ctx, "rounds", 0) + 1
        ctx._idv_repair_done = False
        ctx._idv_loadout_done = False
        ctx._idv_loadout_ok = None
        ctx._idv_loadout_attempts = 0
        ctx._last_heal_at = None
        # ★ 2026-12-03 190633：E 共享冷却到期时间戳（HUD 冷却识别写入；跨局必须复位）。
        ctx._heal_ready_at = None
        # ★ 2026-12-04 Step6 P0：本局收尾把交互策略的室内/撤离记忆复位。
        _reset_interact_policy(ctx)
        ctx.log(f"[对局] 本局记账完成，今日 {q.rounds_today}/{q.effective_max()} 局")


def _turn(ctx, cmd):
    """把 servo 的 [-1,1] 转向指令交给移动层（**只转，不走**）。"""
    return _motion(ctx).turn(int(cmd * config.TURN_PX_PER_CMD))


def _evade_pulse(ctx, forward, strafe, sec):
    """规避停滞自救：WASD 位移脉冲（按住 `sec` 秒后**必松键**，异常也松）。

    为什么必须是 WASD 而不是继续 turn（Bug C，_s35 实锤 2026-10-20 深夜）：
    威胁出现时室内路线让位（`indoor_route.tick` 拒绝接管）⇒ 没人发 WASD；
    规避的 `_turn` 是**屏幕拖动**，被开着的地图界面吞掉（室内路线跨拍保持
    地图开着，威胁不解除图不关）⇒ 角色纹丝不动 ⇒ r/bearing 恒定 7.8 分钟；
    僵死看门狗又被「地图开着」结构性豁免 ⇒ 死循环到怪自己走散。
    而 **WASD 走位在开图状态已真机验证有效**（`core/node_nav.py` 闭环 POC：
    184px→7px、6 步收敛）。位移打破几何僵局后，下一观察窗重新评估。
    """
    m = _motion(ctx)
    try:
        m.move(forward=int(forward), strafe=int(strafe), run=True)
        deadline = time.monotonic() + max(0.0, float(sec))
        while time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    finally:
        try:
            m.stop()        # ★ 松**全部**键：自救期间不许有任何残留长按
        except Exception as e:                        # noqa: BLE001
            try:
                ctx.log("[规避] ⚠️ 位移自救松键异常：%s" % e)
            except Exception:
                pass


def _drive(ctx, cmd, forward=1, run=False):
    """跟线/赶路的共用出口：**先转向到位，再按住前进键**。

    为什么单独有它：转向只是"朝向对了"，**不按前进键人是不会动的**。
    旧模型里"走"是点一下 toggle 奔跑（`run_on`），所以旧代码只转向不按键；
    键盘模型下"走"= 按住 W，必须有人去按。
    `forward=+1` 前进 / `-1` 后退；`run=True` 同时按住 shift。
    """
    m = _motion(ctx)
    m.turn(int(cmd * config.TURN_PX_PER_CMD))
    if forward:
        m.move(forward=forward, run=run)


# ---------- 嗅盒策略的薄封装（`core/sniff.py`）----------
def _nv_enabled():
    """夜视仪链是否开着（`config.NIGHT_VISION["enabled"]`）。读不到 → False（安全方向）。"""
    try:
        return bool((getattr(config, "NIGHT_VISION", {}) or {}).get("enabled", False))
    except Exception:
        return False


def _nv_tick(ctx, now, act, indoor):
    """夜视仪一拍（内部节流 + 本局一次）。返回 True = 这一拍被它占用。

    ⚠️ 与 `_sniff_tick` 同契约：**只返回 handled 布尔**，让调用方 `return None`。
    ⚠️ 任何异常都吞掉并返回 False —— 夜视仪**不是主线的必要环节**，
       它失败不该把整局拖下水（同 `_sniff_tick` 的取向）。
    """
    try:
        from core import nightvision as _nv
        handled, _note = _nv.policy(log=getattr(ctx, "log", None)).tick(
            ctx, now, act, indoor)
        return bool(handled)
    except Exception as e:
        ctx.log("[夜视仪] 异常（跳过这一拍）：%s: %s" % (type(e).__name__, e))
        return False


def _sniff_tick(ctx, now, act):
    """嗅盒策略跑一帧（**自动开 + 开了就跑**）。返回 `handled`。

    `config.SNIFF["enabled"]` 关着 → 直接 False，**连读数都不做**（连纯 cv2 的那 2ms 也省）。
    """
    if not (getattr(config, "SNIFF", {}) or {}).get("enabled", False):
        return False
    from core import sniff as _sn
    handled, _note = _sn.policy(log=getattr(ctx, "log", None)).tick(ctx, now, act)
    return bool(handled)


def _sniff_active():
    """嗅盒此刻在不在生效 —— 供移动处决定**要不要按住 shift 跑**。

    用户原话：「**开启嗅盒时应该要跑动才对，不然浪费了**」（2026-09-29 真机反馈）。
    `core/motion.py::Motion.move(..., run=True)` 早就能跑，只是从来没人调用过。
    """
    if not (getattr(config, "SNIFF", {}) or {}).get("enabled", False):
        return False
    from core import sniff as _sn
    return _sn.active()


def in_match(p):
    """「已经在对局内」的启发式证据 —— **多信号投票**，不是单一条件。

    判定依据是"只有局内才会出现的东西"：
        指引线 / 雷达方向箭头 / 撤离点眼睛光标 / 地图导航按钮
    这几个检测器的误检率（2026-09-27 复扫后的**真实**数字，别再用旧的）：
      · 雷达方向箭头：负样本 6/6 零误检；
      · 地图导航按钮：正负空档 0.515；
      · 眼睛光标：**不是"13/13 零误检"** —— 旧测试 glob 写窄漏扫了 s10~s14。
        真实是**扫 18 帧、误检 2 个**（提交界面 s12/s13）；更大范围还有
        大厅/结算/死亡镜头误检（见 STATE「风险」）。
    → 仍然"任意一个出现就很可能在局内"，但**眼睛这一票明显没那么干净**，别高估它。

    ⚠️ **未在真实大厅帧上验证过**（从来没有大厅样本）—— 所以它是启发式，不是判据。
    ⚠️ 之所以不用"雷达圆盘存在"当判据：**2026-09-27 回放实测，
       `radar_present` 在 evac2 全部 6 帧都是 False**（圆盘色带是在别的光照下标定的），
       拿它当唯一出口会让状态机**永久卡死在 Prepare**。
       现在它只是证据之一。
    ⚠️ 误判的代价：`READY["motion"]` **2026-09-28 已开闸** → Explore 现在**会真的走动**
       （不再是"只记意图"）。仅剩 `stage` 配额闸兜底（observe 阶段零输入）。
    """
    return bool(p.radar_present or p.guides or p.arrow["found"]
                or p.eye["found"] or p.nav_button["found"])


def _policy(ctx):
    """取（或惰性建）**跨状态**的交互策略对象（`core.interact.InteractPolicy`）。

    ★ 为什么必须挂在 `ctx` 上、由所有状态共用：
       门是**边沿触发** —— "按过一次就不再按"这条记忆（`_door_armed`）一旦随状态
       `enter()` 重建，就会把刚推开的门**又关回去**（真机实锤，见 hud.DoorPromptReader）。
       `main.py` 正常启动时会先建好；这里的惰性兜底是给离线测试 / 别的入口用的。
    """
    pol = getattr(ctx, "interact_policy", None)
    if pol is None:
        from core.interact import InteractPolicy, resolve_interact_cds
        c = config.INTERACT
        # ★ 2026-12-02 220447：冷却**单一真源**（与 main.py 共用 resolve_interact_cds）。
        #   旧版这里与 main.py 各写一份提速推导，main.py 硬编码旧冷却 ⇒ 真机 F 连点
        #   仍是 0.6s（开箱提速接线失效）。现在两处都从同一函数取。
        #   D006：chest_progress_fast_enabled/chest_chain_enabled 任一 False ⇒ 旧冷却。
        _chest_cd, _pickup_cd = resolve_interact_cds(c)
        pol = InteractPolicy(door_cd=c["door_cd"], chest_cd=_chest_cd,
                             chest_stale=c["chest_stale"],
                             pickup_poll=c["pickup_poll"],
                             # ★ 2026-12-06 P0-1：接线修正 —— `config.INTERACT.give_up_sec`
                             #   此前从未被任何源码读取（cfg_audit 唯一候选），惰性构造
                             #   一直吃 `InteractPolicy` 的默认 8.0。此处显式读取（值不变）。
                             give_up_sec=c.get("give_up_sec", 8.0),
                             # ★ 2026-10-01：拾取面板由"只当护栏"改成"真的按 F"
                             #   （见 core/interact.py::decide 里的长注释）。
                             #   `.get(...)` 兜底：老配置/老桩没有这两个键时按**关**处理
                             #   —— 宁可退回旧行为，也别因为少个键就崩。
                             pickup_enabled=c.get("pickup_enabled", False),
                             pickup_cd=_pickup_cd,
                             pickup_give_up=c.get("pickup_give_up", 6),
                             # ★ 2026-10-03（用户"进室内后就别出门"）：大门只在撤离时开。
                             #   `.get` 兜底：老配置没有该键时按**开**（= 新默认行为）。
                             gate_only_when_evac=c.get("gate_only_when_evac", True),
                             log=None)
        try:
            ctx.interact_policy = pol
        except Exception:              # 鸭子类型 ctx 可能不让设属性
            pass
    # ★ 每拍同步「是否撤离」「是否已进楼」—— **单一真源**：只从 ctx 读，别处不许各写各的
    #   （这是"不对称初始化"那一族的教训，见 HANDOFF ⑦h）。
    #   大门门禁的三分语义：进楼前**开**（进楼）｜进楼后未撤离**不开**（别出门）｜撤离**开**。
    if hasattr(pol, "evacuating"):
        pol.evacuating = bool(getattr(ctx, "evacuating", False))
    if hasattr(pol, "indoor"):
        pol.indoor = bool(getattr(ctx, "entry_node_done", False))
    return pol


# ---------------------------------------------------------------- 基类
def request_entry_if_needed(ctx, enabled=True):
    """中途接管时**补进楼请求**（纯函数，钉子直接测它）。

    ★ 2026-10-03（用户："角色在室外晃悠好几圈"）
    真因：`entry_node_requested` **只在 `LobbyWait._release()`（门开放行）置位**
    ⇒ **中途接管的局根本不经过它** ⇒ EntryNode 永不触发 ⇒ 角色一直在室外盲扫
    （`logs/_p16.stdout.log` 实锤：EntryNode **零动作**、Explore 盲扫 8 分钟、Loot 0）。

    ⚠️ **必须有界**：只在「本局从没跑过 EntryNode」（`entry_node_ever_run`，
       由 `EntryNodeState.enter()` 置位）时补**一次** ⇒ 失败后**不再反复进节点**，
       保持"不滞留"契约（`test_gate_progress_never_fakes_entry_...` 钉着）。
    ⚠️ 安全性：EntryNode 自己会开图判"是不是室外那张图" —— **已在室内就直接
       确认进楼**、不乱走（见 `EntryNodeState._verify_tick`）。

    返回 True = 本次真的置位了请求。
    """
    if not enabled:
        return False
    # ★ 默认**不补**（保守）：只有调用方显式说"这是中途接管、需要补"才补。
    #   为什么：`Explore.enter()` 会被一堆**既有测试桩**走到（它们没设过相关属性），
    #   若默认补，就会抢占那些测试的既有逻辑（卡死自救/地图豁免被跳过）。
    #   `main.py` 在**真机中途接管**时置 `ctx.entry_node_kick_needed=True`。
    if not getattr(ctx, "entry_node_kick_needed", False):
        return False
    if getattr(ctx, "entry_node_done", False):
        return False
    if getattr(ctx, "entry_node_requested", False):
        return False
    if getattr(ctx, "entry_node_ever_run", False):
        return False
    ctx.entry_node_requested = True
    return True


class _Base(st.State):
    note = ""

    def enter(self, ctx):
        ctx.log(f"[{self.name}] 进入" + (f" —— {self.note}" if self.note else ""))

    def update(self, ctx):
        return None

    def release(self, ctx):
        """松开所有移动键。**任何"离开走路状态"的地方都必须调它。**

        键盘是**有状态**的：按下去的键不会自己弹回来。少了这一步，
        状态切走之后角色会**一直按着 W 往前走**，撞墙/掉坑/跑出地图。
        （旧的点按 toggle 模型没这个问题，所以旧代码里没有这一步 —— 这是键盘化的代价。）
        """
        m = getattr(ctx, "motion", None)
        if m is not None:
            try:
                m.stop()
            except Exception as e:
                ctx.log(f"[停止失败] {self.name}: {type(e).__name__}: {e}")
                raise

    def exit(self, ctx):
        self.release(ctx)
        # 状态出局兜底：相对鼠标回到 false（try/finally 之外的出边也不漏关）。
        _rel_mouse_set(ctx, False, "state_exit")

    # ---------------- ★ 停止终闸（2026-12-11 · D006 可回退） ----------------
    @staticmethod
    def _stop_gate_cfg():
        return getattr(config, "STOP_GATE", None) or {}

    def _stop_requested(self, ctx):
        """读跨进程停止信号。

        契约（与 IVA 生命周期子代理对齐）：`ctx.task_stop_requested` 是无参
        可调用、返回 bool；属性缺失 / 调用抛异常一律按「未停止」处理 —— 这样
        IDV-auto 单独跑（无该属性）时行为不变。
        """
        sig = getattr(ctx, "task_stop_requested", None)
        if sig is None:
            return False
        if callable(sig):
            try:
                return bool(sig())
            except Exception:              # noqa: BLE001
                return False
        return bool(sig)

    def _release_on_stop(self, ctx):
        """停止时先释放：`motion.stop()` → `inp.release_all()`，顺序在任何转向之前。

        幂等：重复调用安全；单个通道失败只记日志、不抛 —— 停止路径上再抛异常
        会掩盖原始停止信号。
        """
        m = getattr(ctx, "motion", None)
        if m is not None:
            try:
                m.stop()
            except Exception as e:          # noqa: BLE001
                try:
                    ctx.log(f"[停止闸] motion.stop 失败: {type(e).__name__}: {e}")
                except Exception:           # noqa: BLE001
                    pass
        inp = getattr(ctx, "inp", None)
        release_all = getattr(inp, "release_all", None)
        if callable(release_all):
            try:
                release_all()
            except Exception as e:          # noqa: BLE001
                try:
                    ctx.log(f"[停止闸] inp.release_all 失败: {type(e).__name__}: {e}")
                except Exception:           # noqa: BLE001
                    pass
        # 停止兜底：相对鼠标一并回到 false。
        _rel_mouse_set(ctx, False, "task_stop")

    # ---------- 开局：每局一次「切到 4 号位武器」----------
    # ⚠️ 类级默认 **True** = "当作已经做过" —— 与 `Explore._prep_hold` 的取向一致：
    #   类级默认必须是**宽松**的，否则所有"直接构造状态再 update()"的老用例
    #   都会被塞一个 `key_tap("4")`（它们模拟的是"已经在局内"，不是"刚进门"）。
    #   真正的"每局一次"由 `EnterGate.enter()` / `Explore.enter()` 置 False 起算。
    _weapon_armed = True

    def _arm_weapon(self, ctx):
        """把手持切到 4 号位武器（`config.WEAPON_ON_ENTRY`），**每局只做一次**。

        ★★ 放在 `_Base` 上是因为它必须在**两个**状态里都被调用：
          · `EnterGate` —— **第一个发转向拖动**的地方（SEEK 扫视 / ALIGN 对准）；
          · `Explore`  —— 从 `--from Explore` 起步（`gate_pending=False`，不走 EnterGate）
                          时的第一条路径，也是首入节点路由的入口。
        ⚠️⚠️ 2026-09-30 真机事故：这段代码原先内联在 `Explore.update()` 的**中后段**，
          而 `update()` 开头就是 `return "EntryNode"` ⇒ **切武器一次都没跑过**
          （两局日志里都没有那一行；不是"跑了没生效"，是根本没跑）。
          后果：角色握着**槽 1 嗅盒**出门，而 minitouch 的短位移拖动会被读成点击、
          无鼠标模式下点击 = 左键 ⇒ **一次没跑的切武器 = 一整盒嗅盒被烧掉**
          （实拍耐久条 138px→3px + 修理标记，见 `logs/_mapref/measure_bars_wide.txt`）。
        幂等性：按槽位键只是"选槽"，无论当前手持什么都安全。

        ⚠️ 标志位叫 `_weapon_armed`（**不是** `_armed`）：`EnterGate._armed` 是
           "刚从准备房间放行"的凭据闩，两者语义完全不同，**不能共用一个名字**
           （共用会让 EnterGate 的对准逻辑被武器闩静默短路）。
        """
        if self._weapon_armed or bool(getattr(ctx, "loadout_armed", False)):
            return
        self._weapon_armed = True
        # ★ 记在 **ctx** 上（跨状态）：`Explore → FollowLine → Explore` 来回切时
        #   `enter()` 会把实例属性重置 —— 只记实例属性就会**一局按好几次 4**
        #   （真机 2026-09-29 13:36:16 / 13:36:27 两次，见 `run_nosniff.log`）。
        #   复位点 = `Prepare.enter()`（回大厅 = 新一局）。
        try:
            ctx.loadout_armed = True
        except Exception:
            pass
        wcfg = getattr(config, "WEAPON_ON_ENTRY", None) or {}
        wslot = wcfg.get("slot") if wcfg.get("enabled", True) else None
        # ★★★ 方案 A（2026-10-21 用户拍板"做方案 A"）：**优先用开局前实测的槽位**。
        #   为什么必须这样：`WEAPON_ON_ENTRY["slot"]` 是**配置里的猜测**，
        #   而局内物品栏的槽位顺序是**上一局的遗留状态**（真机 `logs/_cf.png`：
        #   槽1=谎言之眼、槽2=谎言之眼、槽3=被遗忘的信仰 ⇒ 按"槽1"切到的是**夜视仪**，
        #   遇到怪按左键**不是攻击**）。`Prepare._run_loadout` 摆完位后会把
        #   「武器实际在哪一格」写进 `ctx.weapon_slot`（= `arrange["armed_slot"]`），
        #   本函数优先用它；没有实测值（摆位没跑/没读到）才退回配置值。
        #   ⚠️ 实测值只用一次：它绑定的是**这一局**的背包摆位，回大厅后由
        #      `Prepare.enter()` 清空（与 `ctx.loadout_armed` 同一个复位点）。
        measured = getattr(ctx, "weapon_slot", None)
        if measured not in (None, "") and str(measured) != str(wcfg.get("slot")):
            wslot = str(measured)
            try:
                ctx.log("[arm] 手持→武器：用**实测**槽位 %s（配置写的是 %s）"
                        % (wslot, wcfg.get("slot")))
            except Exception:
                pass
        if wslot:
            self.act(ctx, "开局①手持→武器(按%s)" % wslot,
                     READY.get("weapon_default", False), ctx.inp.key_tap, wslot)

    def _arm_run(self, ctx):
        """**进入奔跑态**：PC 端点一次鼠标右键（★ 用户 2026-11-24 真机纠正）。

        用户原话：「开局点一次鼠标右键进入到奔跑状态」。加页手记的奔跑是
        「**状态切换**」—— 点一次切入后保持，**不需要按住**，再点一次会切回走路。
        为什么一局一次：防重按把奔跑切回走路；标志挂 `ctx.run_armed`（跨状态），
        复位点 = `Prepare.enter()`（新一局）。
        ⚠️ `RUN_ON_ENTRY["method"]="shift"` 是 D006 回退（MuMu/IPC 无右键）；
           `enabled=False` → 一个键都不发。
        """
        if bool(getattr(ctx, "run_armed", False)):
            return
        rcfg = getattr(config, "RUN_ON_ENTRY", None) or {}
        if not rcfg.get("enabled", False):
            return
        # ★ 2026-12-05 fix_b8（journal_20261205_144828 真机 · D006 可回退）：
        #   开局「先开图确认是否真的出了准备房间」还没关图时发右键 (960,540)
        #   → 落在地图 UI 上被吞；`act` 仍返回 True → `run_armed` 置位 → 整局不重试。
        #   ⇒ 发右键前先用仓库现成地图闸（`core.nav.map_is_open`）确认：真开着就
        #   复用 `core.nav.close_map()` 闭环关图（含重按/ESC 兜底）；关不掉本拍
        #   不发右键（防再被吞），留给下一拍/全局路线自愈重试。
        #   D006 回退：`RUN_ON_ENTRY["run_arm_close_map_first_enabled"]=False` = 旧行为。
        closed_for_run = False
        if bool(rcfg.get("run_arm_close_map_first_enabled", True)):
            try:
                from core import nav as _navmod
                grab = getattr(ctx, "grab", None)
                if callable(grab):
                    grab()                       # 地图是覆盖层：先取最新帧再判闸
                if _navmod.map_is_open(ctx) is True:
                    if not _navmod.close_map(ctx, self.act,
                                             log=getattr(ctx, "log", None)):
                        try:
                            ctx.log("[arm] 开局②奔跑态：地图关不掉 → 本拍不发右键"
                                    "（防被地图吞），下一拍重试")
                        except Exception:
                            pass
                        return
                    closed_for_run = True
            except Exception:                    # noqa: BLE001
                pass
        # ★ 2026-12-04 Step6 P0（D006：check_icon_enabled=False 即旧无条件右键）：
        #   点右键前先查左下角跑步图标，已亮黄(奔跑中)再点一次会反切回走路 → 跳过。
        if bool(rcfg.get("check_icon_enabled", True)):
            # ★ 2026-12-05 fix_b8v2 F1：关图成功后的 `ctx.frame` 还是地图覆盖层旧帧，
            #   图标必然读不到/读错 ⇒ 必须重抓一帧再做防反切检查（防旧帧误判）。
            if closed_for_run:
                grab_new = getattr(ctx, "grab", None)
                if callable(grab_new):
                    try:
                        grab_new()
                    except Exception:        # noqa: BLE001
                        pass
            try:
                frame = getattr(ctx, "frame", None)
                if (isinstance(frame, np.ndarray) and frame.ndim == 3
                        and frame.shape[2] == 3):
                    reader = getattr(self, "_run_icon_reader", None)
                    if reader is None:
                        from core import hud as _hud
                        reader = self._run_icon_reader = _hud.RunIconReader()
                    res = reader.read(frame)
                    if (isinstance(res, dict) and res.get("present") is True
                            and res.get("running") is True):
                        try:
                            ctx.run_armed = True
                            ctx.log("[arm] 左下角跑步图标已亮黄(奔跑中) → 跳过开局右键防反切")
                        except Exception:
                            pass
                        return
            except Exception:
                pass
        # ★ 2026-12-07 b33（统一可配置奔跑切换键 · D006 可回退）：
        #   跑键 = RUN_ON_ENTRY["key"]（shift/capslock/c/mouse_right/mouse_middle/
        #   mouse_x1/mouse_x2 ...），None/"" 回退 method。False = 逐字节旧行为
        #   （只认 method 的三个右键别名，其余走 shift 回退）。
        if bool(rcfg.get("run_key_unified_enabled", True)):
            _run_label = ("开局②奔跑态(先关图防右键被地图吞)"
                          if closed_for_run else
                          "开局②奔跑态(点一次鼠标右键，状态切换保持)")
            ok, available = trigger_run_toggle(
                ctx, self.act, READY.get("motion", False), _run_label,
                rcfg=rcfg, with_xy=True)
            if available:
                # 鼠标右键/中键/侧键/键盘键同一口径：动作真的发出去才置位。
                if ok:
                    try:
                        ctx.run_armed = True
                    except Exception:
                        pass
                return
            try:
                ctx.log("[arm] 当前输入层无右键（IPC/MuMu）→ 回退按一次 shift")
            except Exception:
                pass
            self.act(ctx, "开局②奔跑态(回退：按一次shift，状态切换保持)",
                     READY.get("motion", False), ctx.inp.key_tap,
                     (getattr(config, "IDV_KEYS", None) or {}).get("run", "shift"))
            return
        method = str(rcfg.get("method", "right_click") or "right_click").lower()
        if method in ("right_click", "right", "mouse_right"):
            right_click = getattr(ctx.inp, "right_click", None)
            if callable(right_click):
                xy = tuple(rcfg.get("right_click_xy", (960, 540)) or (960, 540))
                hold_ms = int(rcfg.get("right_click_hold_ms", 70) or 70)
                _run_label = ("开局②奔跑态(先关图防右键被地图吞)"
                              if closed_for_run else
                              "开局②奔跑态(点一次鼠标右键，状态切换保持)")
                ok = self.act(ctx, _run_label,
                              READY.get("motion", False), right_click,
                              xy[0], xy[1], hold_ms=hold_ms)
                # ★ 只有动作真的发出去才置位。旧代码先置 `run_armed=True` 再发；
                #   一旦前台/闸门失败，整局都不会再重试（run6 室内全程走路的一个真因）。
                if ok:
                    try:
                        ctx.run_armed = True
                    except Exception:
                        pass
                return
            try:
                ctx.log("[arm] 当前输入层无右键（IPC/MuMu）→ 回退按一次 shift")
            except Exception:
                pass
        self.act(ctx, "开局②奔跑态(回退：按一次shift，状态切换保持)",
                 READY.get("motion", False), ctx.inp.key_tap,
                 (getattr(config, "IDV_KEYS", None) or {}).get("run", "shift"))

    # ---------- 画面僵死看门狗（core/watchdog.py）----------
    # ★ 2026-09-29 用户 ground truth：「进入等待房间开始的时候卡在门的边缘，
    #   在那个角度进不去。加一个卡死检测，如果当前画面**超过 N 秒没有变化**，
    #   就进入下一步或者说**重新感知画面进行调整**。」
    # ⚠️ 放在 `_Base` 上而不是只放 `Explore`：用户踩到的正是"顶着门框一路按 W"，
    #   那一刻状态机停在 **FollowLine**（指引线还在），`Explore._stuck_check`
    #   根本轮不到跑 ⇒ 必须全状态共享。
    _stall_lvl = 0
    _lock_said = False          # 「卡死记忆」日志去重（每状态实例一份，enter 里复位）
    # ★ 2026-10-02：「地图开着 ⇒ 帧差判据不成立」的去重位（与 `_lock_said` **分开**，
    #   借用会互相压制两条日志）。复位点同 `_lock_said`（`enter()` 里）。
    _map_exempt_said = False

    def stall_step(self, ctx, now):
        """每拍调一次。返回 True = **这一拍被自救占用，调用方直接 return None**。

        三件事：
          ① 自救动作**进行中** → 倒数，到点松键（键盘有状态，必须有人松手）
          ② 问看门狗「画面是不是僵够久了」
          ③ 是 → 按级别发动作
        """
        wd = getattr(ctx, "stall", None)
        if wd is None:
            return False

        # ① 上一级的自救动作还没做完 → 只倒数，不接管别的逻辑
        if wd.maneuver_left > 0:
            wd.maneuver_left -= 1
            if wd.maneuver_left == 0:
                self.release(ctx)                       # ★ 一定会松键
                ctx.log("[僵死] 自救动作结束 → 交还正常逻辑")
            return True

        # ② 问门狗
        lvl = wd.tick(ctx.frame, now)
        if not lvl:
            return False

        # ★★★★ 2026-10-02（真机实锤 `logs/run_viewfix4.log` 第 7 局）：
        #   **地图开着时，本判据不成立** —— 直接作废这一轮，绝不自救。
        #
        #   为什么（这次是**反向**的坑，比"判据不灵"更危险）：
        #     看门狗量的是**全屏帧差**，隐含前提"角色移动 ⇒ 画面大幅变化"。
        #     而**地图界面是全覆盖层**，室内路线又**跨拍保持地图开着**（设计如此，
        #     否则 153 个点光开关图就把整局耗光）。全览视图下地图**固定不滚**，
        #     角色走动时**只有玩家标记动几个像素** ⇒ 帧差 **0.00~0.05** < `th_frac=0.060`
        #     ⇒ 看门狗**必然**判"僵死"。这不是"偶尔误判"，是**结构性必然**。
        #   真机后果（该局 16 次触发全是这个）：
        #     19:40:07~09 玩家 `(1091,701)→(1071,713)` 正常推进（余距 84→62px）
        #     19:40:09    [僵死] 帧差 0.01 → L2 **转 90° + 后退一大步**
        #     19:40:12    玩家 `(1355,748)`（余距 **327px**，跳变 270px）
        #     ⇒ 自救把角色**带偏**，反过来毁掉室内路线正在走的位；随后室内路线判
        #       "卡住"→`release()` 关图→重开→`view()` 假阳不报 ⇒ **自我维持的死循环**。
        #
        #   为什么判定放在**这一拍**（`lvl` 非 0 之后）而不是每拍：
        #     `map_is_open()` 是**模板匹配，4.4ms/次**（实测）。放在这里 ⇒ 只在
        #     "本来就要触发自救"时才付这个成本（正常走路那 200+ 拍一分钱不花）。
        #
        #   ⚠️ 只认**闸读到 True**（明确"地图开着"）。闸读不出来（`None`）⇒ **照旧自救**
        #      —— 那是"不知道"，不是"不适用"；宁可照旧误判也不能漏掉真卡死。
        #   ⚠️ 用 `wd.exempt()`（清窗口**与阶梯**，保留 `fires`/`push_locked` 观测计数）
        #      而不是 `reset()`：假阳堆出来的阶梯会把**前进**锁死（`push_locked`），
        #      必须一起清掉，否则"用错判据把角色锁在原地"。
        #   ⚠️ **可回退**（D006）：`config.STALL["exempt_when_map_open"]=False`
        #      ⇒ 一个字节都不变（照旧在这里触发自救）。
        if self._stall_exempt_by_map(ctx):
            try:
                wd.exempt()
            except Exception:
                pass
            # 去重记日志：同一段"地图开着"里只提示一次，别刷屏。
            #   ⚠️ 用**独立**标志（`_map_exempt_said`），别借用 `_lock_said`
            #      —— 那个是「卡死记忆」的去重位，借用会互相压制两条日志。
            if not self._map_exempt_said:
                self._map_exempt_said = True
                ctx.log("[僵死] 地图开着 ⇒ **帧差判据不成立**（地图是全覆盖层、"
                        "全览视图固定不滚）→ 作废本轮判定，不自救")
            return False

        # ③ 触发
        self._stall_lvl = lvl
        ctx.log("[僵死] 画面已 ≥%.1fs 几乎不变（帧差 %.2f）→ %s"
                % (wd.dead_sec, (wd.last_diff if wd.last_diff is not None else 0.0),
                   wd.describe(lvl)))
        return self._stall_act(ctx, lvl)

    def _stall_exempt_by_map(self, ctx):
        """「地图开着 ⇒ 帧差判据不成立」吗？**三态压成两态**，只在明确 True 时豁免。

        ⚠️ `map_is_open()` 是三态（True/False/None）：
             True  → 豁免（明确地图开着，帧差反映不了位移）
             False → 不豁免（地图关着，帧差判据照常成立）
             None  → 不豁免（闸读不出来 = **不知道**，宁可照旧误判也别漏掉真卡死）
        异常 / 开关关掉 → 不豁免（退回旧行为，一个字节不变）。
        """
        if not bool((getattr(config, "STALL", {}) or {})
                    .get("exempt_when_map_open", True)):
            return False           # ★ 可回退开关（D006）
        if ctx.frame is None:
            return False
        try:
            from core import nav as _navmod
            return _navmod.map_is_open(ctx) is True
        except Exception:
            return False


    def _stall_act(self, ctx, lvl):
        """按级别发自救动作。返回 True = 这一拍别做别的。"""
        wd = getattr(ctx, "stall", None)
        if wd is None:
            return False
        m = getattr(ctx, "motion", None)
        if m is None or not READY.get("motion", False):
            self.act(ctx, "僵死自救（移动未晋级/无移动层，只记录）", False,
                     why_not="READY['motion'] 未开或无 motion")
            return True

        if lvl <= 1:
            # L1 **退开半步 + 侧移 + 微转** —— 用户的原话是"在那个角度进不去"，
            #    所以第一反应不是硬顶，而是**先换角度、先退出门框**再重进。
            self.act(ctx, "僵死L1：退开半步+侧移+微转（脱离门框/墙角）", True,
                     _drive, ctx, 0.6, -1)
            wd.maneuver_left = 22                        # ≈1.0s @22.5Hz
        elif lvl == 2:
            # L2 **后退一大步 + 转 90°** —— 拉开距离，换一个进入角重来。
            self.act(ctx, "僵死L2：转 90° 换角", True, m.turn_deg, 90.0)
            self.act(ctx, "僵死L2：后退一大步", True, _drive, ctx, 0.0, -1)
            wd.maneuver_left = 30                        # ≈1.3s
        else:
            # L3 **换角 + 长走 + 重感知** —— 用户要的"进入下一步 / 重新感知画面调整"。
            # ★★ 2026-09-29 夜场 C 班（**用户指定的修法**）：转角改**单调同向累积**。
            #   原来每次 L3 都掉头 180°，连续触发会**互相抵消**（掉头→前进→松键→静止→
            #   又判僵死→再掉头 180° 转回原朝向）⇒ **净位移 ≈ 0**（真机 150s 僵死 17 次、产出 0）。
            #   现在：**首次 180°、之后每次同向 90°**（3 次 270°、4 次 360°，净旋转真的累积）。
            #   ⚠️ `config.STALL["l3_turn_seq"]=()` → 恒 180°（旧行为一字不变，D006）。
            #   ⚠️ 计数挂在**看门狗**上（跨状态存活）：`Explore ⇄ FollowLine` 来回切不会清零
            #      （放状态实例里会被每次 `enter()` 重置，那就又变回"每次都 180°"了）。
            # ⚠️ 防御性调用：`l3_turn_deg` 是**新加的**接口，鸭子类型的看门狗（测试桩/旧实现）
            #    可能没有它 → 拿不到就退回旧的"恒 180°"，绝不因为一个可选接口把自救链崩掉。
            _f = getattr(wd, "l3_turn_deg", None)
            _base = float(_f(getattr(wd, "l3_count", 0))) if callable(_f) else 180.0
            deg3 = _base * float(getattr(wd, "l3_turn_dir", 1.0))
            nth = int(getattr(wd, "l3_count", 0)) + 1
            try:
                wd.l3_count = nth
            except Exception:
                pass
            self.act(ctx, "僵死L3：换角 %+.0f°（第 %d 次·**同向累积**）+ 长距离前进（先离开死角）"
                     % (deg3, nth), True, m.turn_deg, deg3)
            self.act(ctx, "僵死L3：长距离前进", True, _drive, ctx, 0.0, 1)
            self._stall_reperceive(ctx)                  # ★ 先把缓存/相位复位
            wd.maneuver_left = 55                        # ≈2.5s（放在复位**之后**，别被 reset 抹掉）
        return True

    def _stall_reperceive(self, ctx):
        """L3 附带的**重感知**：复位寻路相位 + 图脑缓存 + 看门狗窗口。

        ⚠️ 只清**缓存与相位**，一个判据常量都不动（D006 灰度纪律）。
        """
        ctx.log("[僵死] L3 重感知：复位寻路相位 + 图脑缓存 + 重开观察窗")
        for k, v in (("_search_mode", 0), ("_search_tick", 0), ("_search_turns", 0),
                     ("_search_cycle", 0), ("_stuck_streak", 0), ("_stuck_cd", 0),
                     ("_ref_gray", None)):
            try:
                setattr(self, k, v)
            except Exception:
                pass
        try:
            from core import nav as _navmod
            _navmod.brain(log=getattr(ctx, "log", None)).reset()
        except Exception:
            pass
        try:
            ctx.stall.rearm()                            # 只清窗，**保留阶梯等级**
        except Exception:
            pass

    def push_locked(self, ctx):
        """★ 「禁止继续前进」—— 看门狗已自救到 `lock_level`（=**真卡住**，不是误判）。

        2026-09-29 用户 ground truth（真机）：卡死后看门狗 L1/L2/L3 都触发了，
        可"跟线/寻路"一拿回控制权就朝同一方向继续按 W → 又撞回同一堵墙，
        帧差恒 0.05、角色零位移（`logs/run.log` 17:56:53~17:57:10）。

        语义：**在真的走起来（阶梯清零）之前，一个"前进"都不许发。**
        `config.STALL["lock_level"]=0` → 恒 False（功能关闭，旧行为不变，D006）。
        """
        wd = getattr(ctx, "stall", None)
        return bool(wd is not None and getattr(wd, "push_locked", False))

    def _note_push_lock(self, ctx, where):
        """推进锁挡下时记一笔日志 + 计数（同一段只打一次，别刷屏）。"""
        wd = getattr(ctx, "stall", None)
        if wd is not None:
            try:
                wd.note_push_blocked()
            except Exception:
                pass
        if not self._lock_said:
            self._lock_said = True
            lvl = getattr(wd, "level", "?")
            ctx.log("[卡死记忆] %s：看门狗已自救到 L%s → **禁止继续前进**，"
                    "改为停 + 重决策（重开图重选方向）" % (where, lvl))

    def act(self, ctx, what, ready, fn=None, *args, why_not="动作未标定/未晋级", **kwargs):
        """★ 所有动作的唯一出口。返回 True 表示**动作真的发出去了**。

        两道闸：① 守护层 ② 该动作是否已标定 / 已晋级（`READY`）。
        被拦时**不抛异常**（observe 阶段全程被拦是预期行为，不是故障），
        只记录意图并返回 False —— 这样状态机能一直在真实画面上跑下去。
        `ctx.strict=True`（进 dry_run 之后）才改成抛异常，
        因为那时"该动却动不了"确实是故障。
        """
        # ★★★ 停止终闸（D006 可回退）：任务已停止 → 先释放再拒绝，绝不发任何原语。
        #   `STOP_GATE.enabled=False` 时整段跳过，与旧行为逐字节等价。
        if (bool(self._stop_gate_cfg().get("enabled", True))
                and self._stop_requested(ctx)):
            self._release_on_stop(ctx)
            ctx.record_intent(self.name, what, "task_stop_requested")
            ctx.log(f"[act] 已停止，拒绝动作: {what}")
            return False
        q = ctx.quota
        if q is not None:
            ok, why = q.can_act()
            if not ok:
                self.release(ctx)
                ctx.record_intent(self.name, what, why)
                if ctx.strict:
                    raise ActionBlocked(f"{self.name}: {what} ← {why}")
                return False
        if not ready:
            self.release(ctx)
            ctx.record_intent(self.name, what, why_not)
            if ctx.strict:
                raise ActionBlocked(f"{self.name}: {what} ← {why_not}")
            return False
        if fn is None:
            return False
        fn(*args, **kwargs)
        ctx.log(f"[{self.name}] 执行: {what}")
        return True


class _Uncalibrated(_Base):
    """缺判据/缺坐标的状态：**只记录，不动作**。"""

    note = "未标定"


# ---------------------------------------------------------------- 备战 / 入局
class Prepare(_Base):
    """备战大厅（选装备 / 修耐久 / 选智者 / 难度 / 开始游玩）。

    ✅ **判据已实测**（`hud.UiModeReader`，基于用户给的三张 1920x1080 截图）：
       OCR 读界面文字 → `lobby`（命中「开始推演」）/ `prepare`（「准备倒计时」）/
       `in_raid`（「探索目标」「揭示真相」）。判决顺序 lobby → prepare → in_raid。
       这比 `in_match()` 的"局内特征投票"硬得多 —— 后者从来没见过大厅长什么样。

    ★ **2026-09-28 新增：全自动入局**（此前是 `_Uncalibrated`，只记录不动作）：
       在 `lobby` 模式下用右下角**窄带 OCR** 找「开始推演」按钮并点击。
       坐标来自 `core/lobby.py::LobbyRepair` 多次真机验证的 (1665,1007)，
       窄带 OCR 仅 ~40-65ms，不是全屏 OCR 的 1.7s。
       `core/hud.py::MODE_KEYS["lobby"] = ("开始推演",)` 也是现成的。

    ⚠️ 仅当 `ui_mode` 每 4s 节流判定为 `lobby` 时才尝试点击，
       不是盲点。—— 按钮不存在（例如界面已在别处）时 OCR 找不到文字，
       根本不会发点击。这正是 D008 的"不盲点"铁律的精神。

    退出条件：
      ① 首次进来查一次**结算界面**（上一局刚打完就启动的话，先去 Settle）；
      ② OCR 判定已进准备阶段 / 局内 → 交棒。
    """

    name = "Prepare"
    CHECK_EVERY = 4.0          # 界面模式 OCR 的节流间隔（秒）
    LOG_EVERY = 20.0           # 同一结论最多每 20s 重报一次（见 _note）
    START_BTN_RETRY = 2.0      # 点「开始推演」的重试间隔：OCR 偶尔闪读不到时自动重试
    START_MAX_CLICKS = 3       # 每局最多点几次「开始推演」（点生效后界面就变了 → 不会连点）
    # ★ 2026-09-29：点过按钮后**至少**等这么久才允许"OCR 认不出"的兜底放行。
    #   覆盖 加载屏 + 大厅→准备房间 的过渡段（这一段 OCR 常读不出）。
    #   ⚠️ 与 `LobbyWait.MIN_WAIT` 相加 ≈23s 才是最终放行点 —— 必须 ≥ 准备倒计时时长，
    #      否则会重现 09-28 那个"倒计时里越过大门"的 bug。
    ENTER_MIN_WAIT = 8.0
    # ★ 2026-09-29：「背包为空」弹窗检测的节流间隔（秒）。
    #   为什么必须节流：`BagEmptyDialogReader` 走的是二级窄带 OCR（**约 0.1s/次**，
    #   首次含模型加载约 0.8s）。而 `lobby` 这个结论会**持续 CHECK_EVERY=4s**，
    #   期间 `update()` 每 tick（≈44ms）都会走到这个分支 → 不节流就是每 44ms 一次 OCR，
    #   把主循环拖垮。1s 一次足够（弹窗出现 → 最多 1s 后必被点掉）。
    BAG_DLG_EVERY = 1.0
    _last_bag_dlg = 0.0
    _bag_dlg_hot = False       # 上次检测结论（节流期内复用，避免重复 OCR）
    _settle_checked = False
    _last_mode = 0.0
    _mode = "unknown"          # 上次 OCR 的结论 —— **节流期间要复用它**，见 update()
    _last_msg = ""
    _last_log = 0.0
    _clicked_start = False     # 是否已在本局点过「开始推演」（点到就行，不计成败）
    _click_attempt_t = 0.0     # 上次尝试点按钮的时间戳
    _start_clicks = 0          # 累计点了几次（允许重试，但设上限）
    _first_click_t = 0.0       # 第一次点按钮的时间（兜底时间闸的基准）
    _loadout_retry_t = 0.0     # 开局补齐失败后的下一次重试时间戳
    _loadout_block_log_t = None
    _loadout_blocked_at = None
    _loadout_recover_rounds = 0

    def enter(self, ctx):
        super().enter(ctx)
        self._settle_checked = False
        self._last_mode = 0.0
        self._mode = "unknown"
        self._last_msg = ""
        self._last_log = 0.0
        self._clicked_start = False
        self._click_attempt_t = 0.0
        self._loadout_retry_t = 0.0
        self._loadout_block_log_t = None
        self._loadout_blocked_at = None
        self._loadout_recover_rounds = 0
        # 大厅/备战阶段的画面长时间静止是**正常**的（菜单不动）→ 清掉僵死窗口，
        # 别让上一局残留的计数在大厅里触发自救（大厅里乱按会点坏东西）。
        if getattr(ctx, "stall", None) is not None:
            ctx.stall.reset()
        # ★ 回到大厅 = **上一局结束了** → 通知嗅盒策略清掉"进局时刻"，
        #   下一局（门再开时）重新计 `min_enter_sec` 开场冷却。
        #   不加这一步的话，第二次进局的冷却会拿"上一局的进局时刻"算 → 冷却形同虚设。
        if (getattr(config, "SNIFF", {}) or {}).get("enabled", False):
            try:
                from core import sniff as _sn
                _sn.policy(log=getattr(ctx, "log", None)).reset_raid()
            except Exception:
                pass
        # ★ 同理：「开局按 4」的标记也在这里复位 —— 新一局要重新切一次武器。
        try:
            ctx.loadout_armed = False
        except Exception:
            pass
        # ★★ 2026-10-21（方案 A）：**实测武器槽位**也在这里清空 —— 它绑定的是
        #   "这一局的背包摆位"，回大厅后下一局要重新测（摆位可能变）。
        #   不复位就会拿上一局的槽号去按，比硬编码还糟（槽号对不上时左键不是攻击）。
        try:
            ctx.weapon_slot = None
        except Exception:
            pass
        # ★★ 2026-10-02 同理：**奔跑态标记**也在这里复位（新一局重新按一次 shift）。
        try:
            ctx.run_armed = False
        except Exception:
            pass
        # ★★ 2026-12-02：**回血冷却时间戳**也在这里复位 —— 未经过 `_finish_round`
        #   的重开新局（如手动重开）若残留上一局的 `_last_heal_at`，
        #   会让本局第一次残血回血被旧时间戳挡掉。
        try:
            ctx._last_heal_at = None
            # ★ 2026-12-03 190633：E 技能共享冷却到期时间戳同样复位（否则新局按不动 E）。
            ctx._heal_ready_at = None
        except Exception:
            pass
        # ★★ 2026-10-02：**室内路线进度**复位（新一局从头绕）。
        #   ★★★ 2026-10-03 14:2x 修对称：这里必须**带 cfg** 与 2082 行一致 ——
        #     原来是 `_ir.route().reset()` 无参调用，会以**空 cfg 先创建单例**
        #     ⇒ `detour_on` 取默认 True（config 是 False）、自标识静默丢失、
        #     之后的 cfg 永远灌不进去（真机 _p4/_p5/_p6 三局"绕障触发+试步零触发"的真因）。
        #     `route()` 本身已改为"以 config.INDOOR_ROUTE 为基底"（治本），
        #     这里传 cfg 是**对称性**修（新增调用点必须与既有调用点同型）。
        try:
            from core import indoor_route as _ir
            _ir.route(cfg=getattr(config, "INDOOR_ROUTE", None)).reset()
        except Exception:
            pass
        # ★★ 2026-10-01（用户真机反馈"室外的路走得一顿一顿"后裁决 A2）：
        #   「开局直走」窗口改为**一局只走一次** —— 标记挂在 `ctx`（同 `loadout_armed` 先例），
        #   在这里（`Prepare.enter()`，新一局的入口）复位。
        #   为什么必须改（实证，`logs/run_gpu_test.log` 23:17 那局）：
        #     旧行为 = 每次 `Explore.enter()` 都重开 6 秒直走窗口 ⇒ 本局
        #     `开局直走` 被执行 **132 次**，`Explore⇄FollowLine/Loot` 每次切换都把角色
        #     拽回"按 W 6 秒" ⇒ **走两步、停、再走两步** —— 这就是"一顿一顿"的直接来源。
        #   原注释认为"每次回 Explore 再直走一小段是安全的"——方向对，但**不该重开整窗**；
        #   折中：一局只直走一次，之后回 Explore 直接进正常决策（线/扫描/导航都在）。
        try:
            ctx.initial_walk_done = False
            ctx.initial_walk_t0 = None
        except Exception:
            pass
        # ★★ 2026-10-01 同理：**导航的"不可达靶拉黑名单"也在这里复位**。
        #   为什么必须（不回退会出的错）：`core.nav.NavBrain` 是模块级单例
        #     （`brain()` 跨状态、跨**局**复用），而拉黑记录是"这一局这一片走不到"的
        #     记忆 —— 不复位的话**下一局的靶会被上一局的拉黑名单挡住**，
        #     表现成"地图上有房间却永远没有靶子 → 只剩盲扫"。
        #   ⚠️ 它**不能**放在 `NavBrain.reset()` 里清：`reset()` 会被看门狗 L3 重感知
        #     调用（`_Base._stall_reperceive`），而 L3 恰恰就在本次要修的死循环**里面**
        #     触发（真机 100 秒里 L1/L2/L3 共 32 次）⇒ 在那里清等于"刚学到就忘"，
        #     又会选回同一个栏杆。所以单独开一个 `new_round()`。
        try:
            from core import nav as _navmod2
            _navmod2.brain(log=getattr(ctx, "log", None)).new_round()
        except Exception:
            pass
        # ★★ 同理：**夜视仪的"本局已开"也要在这里复位** —— 不复位的话第二局
        #   永远不会开夜视仪（`done` 还是上一局的 True）。根因与 `ctx.loadout_armed`
        #   完全同类（那一个是"一局按了两次 4"，这一个是"第二局一次都不按"）。
        try:
            from core import nightvision as _nvm
            _nvm.policy(log=getattr(ctx, "log", None)).reset_raid()
        except Exception:
            pass
        # ★ 同理：「本局正在撤离」的记忆也在这里复位（见 `core/state.py::Context.evacuating`）。
        #   回到大厅 = 上一局结束 ⇒ 下一局要重新走"达标 → 开图 → 点导航"这条链。
        #   不复位的话，第二局一达标就会因为"记忆里还在撤离"而**不再开图**（走不出去）。
        try:
            ctx.evacuating = False
            ctx.evac_clicked_t = 0.0
            ctx.entry_node_requested = False
            ctx.entry_node_pending = False
            ctx.entry_node_done = False
            ctx.entry_just_finished = False
            # ★ 2026-12-03 fix_210532 批次2：进楼刚完成标志复位（绿0 预走预转只消费一次）。
            ctx.entry_node_controller = None
            ctx.entry_node_result = None
            ctx.entry_node_phase = "idle"
            ctx.entry_node_at_gate = False
            ctx.entry_node_interaction_complete = False
            # ★ 2026-12-06（b21）P0-A：Explore 兜底进楼的跨局计数一并复位 ——
            #   不复位的话上一局的 `_explore_gate_f_at/_explore_indoor_probes`
            #   会让新一局刚进 Explore 就立刻开图探室内（或直接探图次数耗尽）。
            ctx._explore_gate_f_at = 0.0
            ctx._explore_indoor_probe_at = 0.0
            ctx._explore_indoor_probes = 0
            # ★ 2026-12-06（b24）P0-3：室外自动重拉 EntryNode 的跨局计数/信号复位。
            #   漏了任何一项都会让新一局沿用上一局的"失败时刻/重拉次数/玩家信号"，
            #   表现成"刚进 Explore 就误判室外、立刻重拉节点"。
            ctx._entry_failed_at = 0.0
            ctx._entry_outdoor_reentry_count = 0
            ctx._nav_player_seen_at = 0.0
            ctx._last_nav_player_at = 0.0
            ctx._explore_nav_player_probes = 0
            # ★ 2026-12-06（b26）P0-4：准备房间重返 EnterGate 的跨局计数/信号复位。
            #   漏了会让新一局沿用上一局的"重返次数/上次时刻/pending"，刚进 Explore
            #   就误判可以重返穿门。
            ctx._explore_prep_reentry_count = 0
            ctx._explore_prep_reentry_at = 0.0
            ctx._explore_prep_reentry_pending = False
            # ★ 2026-12-07 b37 P0-5：准备房间指纹时刻跨局复位（Explore 的禁直走闸读它）。
            ctx._prep_room_seen_at = 0.0
        except Exception:
            pass
        # ★ 2026-12-04 Step6 P0：新一局把交互策略的室内/撤离记忆一并复位。
        _reset_interact_policy(ctx)
        # ★ P4：新一局复位全局路线控制器与背包峰值（跨局不粘连）。
        try:
            ctx.backpack_peak = None
            if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False):
                from core import global_route as _gr
                _gr.controller(cfg=getattr(config, "GLOBAL_ROUTE", None),
                               log=getattr(ctx, "log", None)).reset()
        except Exception:
            pass
        self._start_clicks = 0
        self._first_click_t = 0.0
        self._last_bag_dlg = 0.0
        self._bag_dlg_hot = False

    def _note(self, ctx, msg):
        """同一结论不要每 tick 都写日志。

        ⚠️ 实测（2026-09-27 16:42 大厅 observe 40s）：不加这个的话
           「OCR 确认在备战大厅」**每 tick 打一行 → 40 秒刷了 619 行**，
           把 `logs/run.log` 淹掉，真正要看的东西（转移/意图）反而找不到。
        """
        now = time.time()
        if msg == self._last_msg and now - self._last_log < self.LOG_EVERY:
            return
        self._last_msg, self._last_log = msg, now
        ctx.log(msg)

    def _click_start_game(self, ctx):
        """用右下角窄带 OCR 找「开始推演」按钮并点击。

        为什么不复用 `ctx.perceive().ui_mode` 已有的全屏 OCR 结果：
            全屏 OCR ≈1.7s，且 `ui_mode` 只返回 mode 字符串，不返回文字位置。
            这里用**右下窄带**（x≥60%, y≥83%）≈ 40-65ms，快 25-40 倍。

        坐标验证链路：
            `core/lobby.py::LobbyRepair` 在多次真机运行中通过 OCR 确认
            「开始推演」@ (1665,1007)，与 `hud.MODE_KEYS["lobby"]` 一致。

        安全：
            OCR 找不到「开始推演」→ 不发任何点击（D008 不盲点）。
            也就是说**不在大厅时不会误点**（例如退出后还在结算界面）。
        """
        if ctx.frame is None:
            return False
        h, w = ctx.frame.shape[:2]
        x1, y1 = int(w * 0.60), int(h * 0.83)
        band = ctx.frame[y1:h, x1:w]
        if band.size == 0:
            return False
        from core import hud as _hud
        ocr = _hud.get_ocr(_hud.OCR_PANEL)
        try:
            raw, _ = ocr(band)
        except Exception as e:
            ctx.log(f"[Prepare] 窄带 OCR 异常: {e}")
            return False
        if not raw:
            return False
        for box, text, score in raw:
            if "开始推演" in text:
                cx = x1 + (box[0][0] + box[2][0]) // 2
                cy = y1 + (box[0][1] + box[2][1]) // 2
                self.act(ctx, f"点击「开始推演」@({cx},{cy})",
                         True, ctx.inp.tap, cx, cy)
                self._clicked_start = True
                ctx.log(f"[Prepare] 已点「开始推演」@({cx},{cy}) → 等待进局")
                return True
        ctx.log(f"[Prepare] 窄带 OCR 未找到「开始推演」（当前界面不是大厅 / OCR 闪读失败）")
        return False

    def _run_repair(self, ctx):
        """跑一次**开局维修物品**流程（`core.lobby.LobbyRepair`，**阻塞** 约 10~30s）。

        ★ 为什么放在这里而不是 `main.py` 启动流程：
            维修的前提是"**当前在大厅**"，而这个结论只有 `Prepare` 的 OCR 给得出。
            启动时无脑跑，会在加载屏/结算界面上开跑 —— 那条链第一步就停手（无功而返），
            更糟的是**上一局刚结束时大厅判据可能被结算界面遮住**。
        ★ 为什么标志挂 `ctx` 而不是实例（见 `update` 的注释）：
            必须**整局只做一次**。`Prepare` 会被反复 enter（`LobbyWait→Prepare` 回退），
            标志若随 `enter()` 重建 → 反复维修 → **白烧墨迹**。
        ★ 失败不阻断：维修是"例行公事"，失败就记日志继续进局 —— 绝不因为修不了装备
            而卡在大厅（那比不维修更糟）。
        """
        cfg = getattr(config, "REPAIR", {}) or {}
        if not cfg.get("enabled", True):
            ctx.log("[Prepare] 维修流程已关闭（config.REPAIR.enabled=False）→ 跳过")
            return None
        # ★ 2026-11-25：`LobbyRepair` 是**直发点击**，不经过 `_Base.act` 的配额闸。
        #   observe 阶段必须“一根手指都不发”；否则会在观察跑里白花墨迹/改背包。
        #   这里先挡掉，用户真跑请用 `--stage short`（或更高）。
        quota = getattr(ctx, "quota", None)
        try:
            if quota is not None and not quota.allows_input():
                ctx.log("[Prepare] 灰度 %s 阶段禁止输入 → 跳过开局维修（不伸手指）"
                        % getattr(quota, "stage", "?"))
                return None
        except Exception:                            # noqa: BLE001
            pass
        cap = getattr(ctx, "cap", None)
        inp = getattr(ctx, "inp", None)
        if cap is None or inp is None:
            ctx.log("[Prepare] ⚠️ 缺采帧/输入通道 → 跳过维修")
            return None
        try:
            from core.lobby import LobbyRepair
        except Exception as e:
            ctx.log(f"[Prepare] ⚠️ 维修模块导入失败：{type(e).__name__}: {e} → 跳过")
            return None

        t0 = time.time()
        limit = float(cfg.get("timeout", 90.0))

        def _over_time():
            return (time.time() - t0) >= limit

        ctx.log("[Prepare] ▶ 开始开局维修流程（背包→维修全部→确认→返回）")
        try:
            r = LobbyRepair(cap, inp, log=ctx.log, dry=False,
                            max_spend=cfg.get("max_spend"),
                            stop_check=_over_time,
                            evid_dir=cfg.get("evid_dir")).run()
        except Exception as e:
            ctx.log(f"[Prepare] ⚠️ 维修流程异常：{type(e).__name__}: {e} → 继续（不阻断进局）")
            return None
        spent = (r or {}).get("spent")
        ctx.log("[Prepare] ◀ 维修收尾：ok=%s failed_at=%s 花费=%s（%.1fs）"
                % ((r or {}).get("ok"), (r or {}).get("failed_at"),
                   "未知" if spent is None else "%d 墨迹" % spent, time.time() - t0))
        return r

    def _run_loadout(self, ctx):
        """跑一次**开局补齐道具**流程（`core.loadout.LoadoutFiller`，**阻塞** 约 20~40s）。

        ★★ 需求源头（用户 2026-09-30 凌晨原话）：
            「购买的六件套肯定是正常的，肯定是因为你**输了一局又清空背包了**，
              **你每次输掉一局都得补**」

        ★ 为什么放在 `Prepare`（与 `_run_repair` 同理）：前提是"**当前在大厅**"，
          而那个结论只有 `Prepare` 的 OCR 给得出（启动时无脑跑会在加载屏上开跑）。
        ★ 为什么标志挂 `ctx`：整局只做一次 —— `LobbyWait→Prepare` 回退很常见，
          挂实例会重复买（**白花墨迹**，还可能把槽位买串）。
        ★ 失败不阻断：补不齐就记日志继续进局 —— **卡在大厅比少一件道具更糟**。

        **返回三态**（调用方按它决定"要不要等这一拍"）：
          · `False` —— **压根没跑**（缺采帧/输入通道、模块导入失败、功能关掉）⇒ 调用方**不许阻断**；
          · `dict`  —— 真的跑过（含跑失败的 `{"ok": False, ...}`）⇒ 界面已经动过，等一拍再点按钮；
          · `None`  —— 跑的过程抛异常 ⇒ 同"跑过"（界面可能已经动过）。
        """
        cfg = getattr(config, "LOADOUT", {}) or {}
        cap = getattr(ctx, "cap", None)
        inp = getattr(ctx, "inp", None)
        if cap is None or inp is None:
            ctx.log("[Prepare] ⚠️ 缺采帧/输入通道 → 跳过道具补齐")
            return False
        # ★ 2026-11-25：同维修——`LoadoutFiller` 直发点击，不经过 `_Base.act`。
        #   observe 阶段禁止任何输入，否则会白买/白摆背包；真跑用 `--stage short`。
        quota = getattr(ctx, "quota", None)
        try:
            if quota is not None and not quota.allows_input():
                ctx.log("[Prepare] 灰度 %s 阶段禁止输入 → 跳过道具补齐（不伸手指）"
                        % getattr(quota, "stage", "?"))
                return False
        except Exception:                            # noqa: BLE001
            pass
        try:
            from core.loadout import LoadoutFiller
        except Exception as e:
            ctx.log("[Prepare] ⚠️ 道具补齐模块导入失败：%s: %s → 跳过" % (type(e).__name__, e))
            return False

        t0 = time.time()
        ctx.log("[Prepare] ▶ 开始开局补齐道具（背包→购买→检测六格→按需买→结算→回大厅）")
        try:
            r = LoadoutFiller(cap, inp, log=ctx.log, dry=False,
                              evid_dir=cfg.get("evid_dir")).run()
        except Exception as e:
            ctx.log("[Prepare] ⚠️ 道具补齐异常：%s: %s → 继续（不阻断进局）"
                    % (type(e).__name__, e))
            return None
        ctx.log("[Prepare] ◀ 道具补齐收尾：ok=%s 买入=%s 花费=%s ｜ %s（%.1fs）"
                % ((r or {}).get("ok"), (r or {}).get("bought") or "无",
                   (r or {}).get("spent"), (r or {}).get("reason"), time.time() - t0))
        # ★★ 方案 A：把**实测**的武器槽号交给 `_arm_weapon`（跨状态，挂 ctx）。
        #   来源 = `BagArranger._fill_armed`（摆完位后回读背包，认准武器落在第几格）。
        #   `None` = 没测到（摆位没跑/读不出）⇒ `_arm_weapon` 退回配置值，不猜。
        slot = (r or {}).get("armed_slot")
        if slot:
            try:
                ctx.weapon_slot = str(slot)
                ctx.log("[Prepare] 实测武器槽位 = %s（开局手持按这一格，覆盖配置值）" % slot)
            except Exception:
                pass
        return r

    def _confirm_empty_bag(self, ctx):
        """认出并点掉大厅的「当前背包为空，是否继续匹配？」**模态**确认框。

        返回 True = **本拍认出了这个弹窗**（不论有没有点成功）→ 调用方本拍就不要再点
        「开始推演」了。返回 False = 没有这个弹窗（或闸没开）→ 调用方照常走下一步。

        ★ 为什么必须拦在"点开始推演"**前面**：
            弹窗是模态的，但**没遮住**右下角的「开始推演」文字 —— 全屏 OCR 照样读得到
            ⇒ `UiModeReader` 一直返回 `lobby` ⇒ 状态机以为"还没点进去"，反复去点一个
            **被模态挡住、点不动**的按钮，`START_MAX_CLICKS` 用完后撞时间兜底 → **卡死**。
            真机已复现（2026-09-29）：症状和"OCR 丢字"一模一样，但根因是这条**没处理的流程分支**。
        ★ 遵守 D008（不盲点）：**没读到「确定」的文字框就一个点击都不发** ——
            宁可卡一下让日志说清楚，也不点一个没被验证过的坐标。
        """
        if not READY["lobby_dialog"]:
            return False
        if ctx.frame is None:
            return False
        now = time.time()
        if now - self._last_bag_dlg < self.BAG_DLG_EVERY:
            return bool(self._bag_dlg_hot)      # 节流期内复用上次结论
        self._last_bag_dlg = now
        from core import hud as _hud
        r = _hud.BagEmptyDialogReader().read(ctx.frame)
        self._bag_dlg_hot = bool(r["found"])
        if not r["found"]:
            return False
        loadout_cfg = getattr(config, "LOADOUT", {}) or {}
        loadout_on = bool(loadout_cfg.get("enabled", True))
        require_ok = bool(loadout_cfg.get("require_success", True))
        # 仅当开启补齐且真有 cap（非纯离线弹窗桩）时，拒绝“确定”空包匹配并点“取消”重采购。
        if loadout_on and require_ok and getattr(ctx, "cap", None) is not None:
            cancel_pt = r["buttons"].get("取消")
            if cancel_pt is not None:
                self.act(ctx, "点「背包为空」弹窗的「取消」@(%d,%d)" % cancel_pt,
                         True, ctx.inp.tap, cancel_pt[0], cancel_pt[1])
                ctx.log("[Prepare] 检测到「背包为空」弹窗 → require_success=True 拒绝空包匹配，已点「取消」@(%d,%d)"
                        % (cancel_pt[0], cancel_pt[1]))
                max_retries = max(0, int(loadout_cfg.get("max_retries", 2) or 0))
                attempts = int(getattr(ctx, "_idv_loadout_attempts", 0) or 0) + 1
                try:
                    ctx._idv_loadout_attempts = attempts
                    ctx._idv_loadout_ok = False
                    ctx._idv_loadout_done = (attempts > max_retries)
                except Exception:
                    pass
                self._loadout_retry_t = 0.0
                self._bag_dlg_hot = False
                self._last_bag_dlg = 0.0
            else:
                self._note(ctx, "[Prepare] ⚠️ 认出「背包为空」弹窗（require_success=True），"
                                "但没读到「取消」字样 → 不点「确定」（D008 不盲点）")
            return True
        pt = r["buttons"].get("确定")
        if pt is None:
            self._note(ctx, "[Prepare] ⚠️ 认出「背包为空」弹窗，但**没读到「确定」字样** "
                            "→ 不点（D008 不盲点）")
            return True
        self.act(ctx, "点「背包为空」弹窗的「确定」@(%d,%d)" % pt,
                 True, ctx.inp.tap, pt[0], pt[1])
        ctx.log("[Prepare] 已点「背包为空」弹窗「确定」@(%d,%d)（二级 OCR %.0fms，"
                "带内读到「%s」）" % (pt[0], pt[1], r["ms"], r["title"]))
        return True

    def update(self, ctx):
        if not self._settle_checked:
            self._settle_checked = True
            s = ctx.perceive().settle
            if s["found"]:
                ctx.log(f"[Prepare] 启动时就在结算界面（{s['keys']}）→ 交棒 Settle")
                return "Settle"

        now = time.time()
        if now - self._last_mode >= self.CHECK_EVERY:
            self._last_mode = now
            self._mode = ctx.perceive().ui_mode["mode"]

        # ★ 关键：用 `self._mode`（**上次结论**）做判断，而不是"这次有没有查"。
        #   踩过的坑（2026-09-27 回放）：原先写成"节流期间跳过整个判断"，
        #   于是同一帧的第 2 个 tick 直接掉到下面的兜底投票，
        #   而大厅画面里**误检了眼睛光标/蓝线** → 状态机在大厅里跳进了 Explore。
        #   节流只应该省掉 OCR，**不该把结论也一起省掉**。
        m = self._mode
        if m == "lobby":
            self._note(ctx, "[Prepare] OCR 确认在备战大厅")
            # ★ 2026-09-29：**开局维修**（放在"点开始推演"之前；整局只做一次）。
            #   标志挂 `ctx` 而非实例：`Prepare` 会被反复 enter，若随 enter 重建
            #   → `LobbyWait→Prepare` 回退就会**再修一次**（白烧墨迹）。
            if READY["repair"] and not getattr(ctx, "_idv_repair_done", False):
                try:
                    ctx._idv_repair_done = True
                except Exception:
                    pass                      # 鸭子类型 ctx 不让设属性 → 仍跑一次，可接受
                self._run_repair(ctx)
                # 维修跑完（阻塞）后，界面刚从背包切回大厅 → **这一拍不点按钮**，
                # 等下一拍 OCR 稳定再点（避免点在动画中间）。
                return None
            # ★★ 2026-09-30：**开局补齐道具**（用户 ground truth：「**每次输掉一局都得补**」）。
            #   需求源头（用户原话）：
            #     「购买的六件套肯定是正常的，肯定是因为你**输了一局又清空背包了**，
            #       **你每次输掉一局都得补**」
            #   位置与维修同一条：确认在大厅之后、点「开始推演」之前，**整局只做一次**。
            #   标志同样挂 `ctx`（`Prepare` 被反复 enter 时不能重复买 → 白花墨迹）。
            loadout_cfg = getattr(config, "LOADOUT", {}) or {}
            loadout_on = bool(loadout_cfg.get("enabled", True))
            require_ok = bool(loadout_cfg.get("require_success", True))
            max_retries = max(0, int(loadout_cfg.get("max_retries", 2) or 0))
            retry_gap = max(0.0, float(loadout_cfg.get("retry_interval_sec", 3.0) or 0.0))
            if loadout_on and not getattr(ctx, "_idv_loadout_done", False):
                if self._loadout_retry_t > 0 and now < self._loadout_retry_t:
                    return None
                r = self._run_loadout(ctx)
                # ⚠️ 只有**真的跑过**才等这一拍（界面刚从购买页切回大厅，点按钮容易点在动画中间）。
                #    `False` = 压根没跑（缺采帧/输入通道、模块导入失败、灰度禁止输入）→ **不能阻断**：
                #    否则桩 ctx / 缺通道的场景会卡在 Prepare（离线回归就是这么抓到这条的）。
                if r is False:
                    try:
                        ctx._idv_loadout_done = True
                        ctx._idv_loadout_ok = None
                    except Exception:
                        pass
                elif isinstance(r, dict) and r.get("ok"):
                    try:
                        ctx._idv_loadout_done = True
                        ctx._idv_loadout_ok = True
                    except Exception:
                        pass
                    self._loadout_retry_t = 0.0
                    return None
                else:
                    attempts = int(getattr(ctx, "_idv_loadout_attempts", 0) or 0) + 1
                    try:
                        ctx._idv_loadout_attempts = attempts
                    except Exception:
                        pass
                    if require_ok and attempts <= max_retries:
                        try:
                            ctx._idv_loadout_done = False
                            ctx._idv_loadout_ok = False
                        except Exception:
                            pass
                        self._loadout_retry_t = now + retry_gap
                        ctx.log("[Prepare] ⚠️ 道具补齐未达标（第 %d/%d 次）→ %.1fs 后自动重试，不进空背包对局"
                                % (attempts, max_retries + 1, retry_gap))
                        return None
                    try:
                        ctx._idv_loadout_done = True
                        ctx._idv_loadout_ok = False if require_ok else None
                    except Exception:
                        pass
                    if require_ok:
                        ctx.log("[Prepare] ✗ 道具补齐连续 %d 次失败 → 按 require_success=True 拦截「开始推演」（绝不空背包开局）"
                                % attempts)
                    return None
            # ★ 2026-09-29：**先处理模态确认框**（「当前背包为空，是否继续匹配？」）。
            #   必须排在"点开始推演"之前 —— 理由见 `_confirm_empty_bag` 的 docstring：
            #   模态挡着时全屏 OCR 仍读得到背后的「开始推演」，会反复点一个点不动的按钮。
            if self._confirm_empty_bag(ctx):
                return None
            if (loadout_on and require_ok
                    and getattr(ctx, "_idv_loadout_ok", None) is False):
                log_gap = max(0.0, float(
                    loadout_cfg.get("fail_block_log_interval_sec", 15.0) or 0.0))
                rec_sec = max(0.0, float(
                    loadout_cfg.get("fail_recover_retry_sec", 30.0) or 0.0))
                rec_max = max(0, int(
                    loadout_cfg.get("fail_recover_max_rounds", 3) or 0))
                if getattr(self, "_loadout_blocked_at", None) is None:
                    self._loadout_blocked_at = now
                if (rec_sec > 0.0 and rec_max > 0
                        and getattr(self, "_loadout_recover_rounds", 0) < rec_max
                        and (now - self._loadout_blocked_at) >= rec_sec):
                    self._loadout_recover_rounds = int(
                        getattr(self, "_loadout_recover_rounds", 0)) + 1
                    self._loadout_blocked_at = None
                    self._loadout_retry_t = 0.0
                    try:
                        ctx._idv_loadout_done = False
                        ctx._idv_loadout_ok = None
                        ctx._idv_loadout_attempts = 0
                    except Exception:
                        pass
                    self._note(ctx, "[Prepare] ↻ 采购拦截 %.0fs 超时，触发自愈重购（第 %d/%d 轮）"
                               % (rec_sec, self._loadout_recover_rounds, rec_max))
                    return None
                last_log = getattr(self, "_loadout_block_log_t", None)
                if log_gap <= 0.0 or last_log is None or (now - last_log) >= log_gap:
                    self._loadout_block_log_t = now
                    self._note(ctx, "[Prepare] ✗ 道具未购齐（require_success=True），拦截「开始推演」防空背包开局")
                return None
            self._loadout_blocked_at = None
            # ★ 2026-09-28 新增：全自动点「开始推演」
            # ★ 2026-09-29 改：**允许重试**。原版 `_clicked_start=True` 之后就永不再点 ——
            #   万一第一次点击被 toast / 界面动画吃掉，会**永久卡在大厅**（真机暴露）。
            #   判据很干净：OCR 还判 `lobby` = 界面还在大厅 = 那一下没生效 → 再点。
            #   上限 `START_MAX_CLICKS` 防连点（点击真生效后界面就变了，不会到上限）。
            if (self._start_clicks < self.START_MAX_CLICKS
                    and now - self._click_attempt_t >= self.START_BTN_RETRY):
                self._click_attempt_t = now
                self._start_clicks += 1
                if self._first_click_t == 0.0:
                    self._first_click_t = now
                self._click_start_game(ctx)
            return None
        if m == "prepare":
            _begin_round(ctx, "prepare")
            self._note(ctx, "[Prepare] OCR 判定已进准备阶段 → LobbyWait")
            return "LobbyWait"
        if m == "in_raid":
            _begin_round(ctx, "in_raid")
            self._note(ctx, "[Prepare] OCR 判定已在局内 → Explore")
            return "Explore"

        # ---- OCR 认不出（加载屏 / 丢字）→ **必须**有兜底，但要分级放行 ----
        # ★★ 2026-09-29 真机实锤（这一版是被打脸后改的）：
        #   上一版写成"**点过按钮之后就永不兜底**"。结果 `UiModeReader` 的全屏 OCR
        #   一丢字（**项目已知坑**）→ 状态机**永久卡在 Prepare**（日志 `0 次 FSM 转移`），
        #   而那一局其实**早就进局了**（摘要里 `线=gold左 眼=有` = 局内特征）——
        #   角色在局内站着不动 40+ 秒，白烧局内时间。
        #   ⇒ 教训：**闸门不能把正常路径一起堵死**（第 11 条铁律的又一例）。
        #   现在的形状 = **时间闸 + 分级放行**：
        #     ① 点过按钮后至少等 `ENTER_MIN_WAIT` 秒（覆盖 加载 + 界面过渡）；
        #     ② 时间到了，退到 `LobbyWait` —— **不直接进 Explore**。
        #        因为 `in_match` 的多信号（指引线 / 眼睛光标）在**准备房间就已经是真的**，
        #        它分不出"门开了没"（那正是 09-28 那个 bug 的成因）。
        #        `LobbyWait` 有更长的 `MIN_WAIT` + 连击闸，把"等倒计时"这件事交给它。
        if not self._first_click_t:
            # 本局**还没点过**「开始推演」→ 沿用旧行为（仅首局启动且尚未结算过时允许兜底）。
            # ★ 2026-12-26 b67（D006 可回退）：若本会话已完成 ≥1 局结算（ctx.rounds > 0），
            #   Prepare 必是从 Settle 大厅确认后交回的，绝不可能处于“启动时上一局未结束”。
            #   此时若退出背包/出售页淡入导致单帧 OCR 未定论，盲信 in_match() 会把大厅当 Explore 乱走。
            if (bool(getattr(config, "SETTLE", {}).get(
                    "post_round_skip_unknown_in_match_enabled", False))
                    and int(getattr(ctx, "rounds", 0) or 0) > 0):
                return None
            if in_match(ctx.perceive()):
                self._note(ctx, "[Prepare] OCR 未定论，但检出局内特征 → 交棒 Explore")
                return "Explore"
            return None
        if now - self._first_click_t >= self.ENTER_MIN_WAIT:
            if in_match(ctx.perceive()):
                self._note(ctx, "[Prepare] OCR 未定论（丢字/加载中），但检出局内特征 "
                                "→ 交给 LobbyWait 继续把关")
                return "LobbyWait"
        return None


class LobbyWait(_Base):
    """等待房间（准备阶段）。

    ✅ 判据已实测（`lobby_b` 样本）：OCR 命中「准备倒计时」/「进入准备阶段」→ `prepare`。
       该界面还有：探索目标 0/15000、**购买道具(V)**、**切换职业(B)**、封缄柜、修谜箱。

    ⚠️ **这里其实"能做点事"** —— 截图上有键位提示，V 买道具、B 换职业都能用键盘按。
       但"买什么、选什么职业"是**策略**问题，不是坐标问题，
       而且会真实影响对局结果（D011 要的是"操作一般的普通玩家"，不是最优解）。
       → 当前**一个输入都不发**，把决策留给人。

    ★ 2026-09-28 二次修复「倒计时里就开走」（上一版没修干净）：
      上一版只删了 `in_match()` 兜底，且 `MIN_WAIT` 被写成了**两个分支都 `return None`**
      ⇒ 那行 `MIN_WAIT` 是**死代码**，`in_raid` 分支**根本没有闸门**。
      而全屏 OCR 是**已知会"概率性丢字"**的 ⇒ 只要有一帧读丢「准备倒计时」，
      `mode` 就翻成 `in_raid`（因为「探索目标」在**准备房间就已经在画面上了**）
      ⇒ 秒跳 Explore ⇒ 门没开就走。
      现在改成**三重闸**：
        ① `MIN_WAIT` 闸**所有**出口（含 `in_raid`，不再有名无实）；
        ② `in_raid` 必须**连续 `CONFIRM_N` 次新鲜 OCR** 都点头 → 杀单帧丢字误判；
        ③ 连击**只在刷新 OCR 的那一拍**计数（否则 22.5Hz 主循环会在 4s 内自己凑满连击）。

    ★★ 2026-09-29 **第三次**修「倒计时里就开走」——这次按**用户的 ground truth** 重写闸门：
       「在整备房间里**得等倒计时结束再穿门**，这样稳定一些；穿过门后按 G 打开地图，
        就会有角色标记了。很多次在准备大厅直接卡死在房间角落。」
       前两次的毛病都出在**拿「探索目标」当进局判据**（它是**正判据**，而「探索目标」
       在准备房间就已经在画面上了 ⇒ 全屏 OCR 丢一次字就误判进局）。
       现在改用**窄带 + 两侧判据**：顶部「**准备**」二字在不在 = 门开没开。
         · 「准备」在        → 整备房间、门关着 → **硬否决**（连时间兜底都不放行）；
         · 「准备」不在 **且**「探索目标」在（连续 `CONFIRM_N` 次 + 等够 `MIN_WAIT`）→ 门已开。
       单帧丢字只会让我们**多等**，不会早走。实拍依据见 `hud.PREP_BAND` 那段注释。
    """

    name = "LobbyWait"
    CHECK_EVERY = 3.0           # 全屏界面模式 OCR 节流（慢，~1.7s）
    PREP_EVERY = 1.0            # 「准备倒计时」窄带 OCR 节流（≈30ms，可以勤一点）
    MIN_WAIT = 15.0             # 最短等待：准备倒计时约 15s，门开之前一律不许走
    CONFIRM_N = 2               # 放行需连续 N 次新鲜读数
    FALLBACK_EXTRA = 20.0       # 窄带 OCR 全程定不了论时的**兜底加时**（只在 prep=False 时生效）
    _last_check = 0.0
    _last_prep = 0.0
    _entered_at = 0.0
    _mode = "unknown"
    _in_raid_streak = 0
    _prep = False               # 最近一次窄带结论：还在整备房间（门未开）？
    _raid = False               # 最近一次窄带结论：已见局内 HUD（正面锚）？
    _prep_clear = 0             # 「准备」连续消失 + 见到局内 HUD 的次数
    _prep_said = None           # 上一条 prep 日志（只记变化，防每秒刷屏）

    def enter(self, ctx):
        super().enter(ctx)
        self._entered_at = time.time()
        _begin_round(ctx, "lobby_wait")
        self._last_check = 0.0
        self._last_prep = 0.0
        self._mode = "unknown"
        self._in_raid_streak = 0
        self._prep = False
        self._raid = False
        self._prep_clear = 0
        self._prep_said = None
        # ★ 本状态**刻意原地等倒计时**（画面静止十来秒是预期行为）
        #   → 清掉僵死窗口，否则"等门开"会被看门狗当成"卡死了"。
        if getattr(ctx, "stall", None) is not None:
            ctx.stall.reset()

    @staticmethod
    def _next_state():
        """放行后交给谁：`EnterGate`（对准大门再走）或 `Explore`（旧行为）。

        ⚠️ `config.ENTER_GATE["enabled"]=False` 时**一个字节都不变** —— 直接回 `Explore`。
           这就是 D006 灰度纪律要求的"可回退开关"形状。
        """
        return "EnterGate" if (getattr(config, "ENTER_GATE", {}) or {}).get("enabled", True) \
            else "Explore"

    def _release(self, ctx):
        """放行出口的**唯一**一处：置 `ctx.gate_pending` 并给出下一个状态名。

        为什么要置位（而不是让 `EnterGate` 自己猜）：`hud.PortalReader` 的色带
        **只在准备房间成立**（关卡内蓝天/水面也命中）⇒ 必须有"我刚从准备房间出来"
        这个凭据，`EnterGate` 才不会在局内（`--from Explore`）乱走。
        """
        try:
            ctx.gate_pending = True
            ctx.entry_node_requested = bool((getattr(config, "ENTRY_NODE", {}) or {}).get("enabled", False))
        except Exception:
            pass
        return self._next_state()

    def update(self, ctx):
        now = time.time()

        # ==== ① 门开没开 —— **用户 ground truth 的主判据**（窄带，两侧判据）====
        #  ⚠️ 这条**先于**全屏模式 OCR。旧的全屏那条是"概率性丢字"的，只留作"退回大厅"用。
        if now - self._last_prep >= self.PREP_EVERY:
            self._last_prep = now
            try:
                r = ctx.perceive().prep
            except Exception as e:                  # 读数炸了 → 按"门没开"处理（安全方向）
                r = {"prep": True, "raid": False, "texts": ["<err:%s>" % e]}
            self._prep = bool(r.get("prep"))
            self._raid = bool(r.get("raid"))
            if self._prep:
                self._prep_clear = 0
                msg = "[LobbyWait] 顶部读到「准备」→ 整备房间、**门未开** → 一步都不走"
            elif self._raid:
                self._prep_clear += 1
                msg = ("[LobbyWait] 「准备」消失 + 读到局内 HUD（%d/%d）"
                       % (self._prep_clear, self.CONFIRM_N))
            else:
                self._prep_clear = 0
                msg = ("[LobbyWait] 窄带 OCR 没读到关键行（%s）→ 按「门没开」处理，继续等"
                       % (r.get("texts") or "空"))
            if msg != self._prep_said:              # 只在结论变化时打日志
                self._prep_said = msg
                ctx.log(msg)

        waited = now - self._entered_at
        if self._prep:
            return None                             # ★ 硬否决：门没开 → 不走（含时间兜底）
        if self._raid and self._prep_clear >= self.CONFIRM_N and waited >= self.MIN_WAIT:
            ctx.log("[LobbyWait] **门已开**（「准备」消失 + 局内 HUD 连续 %d 次，已等 %.0fs）"
                    " → %s" % (self._prep_clear, waited, self._next_state()))
            return self._release(ctx)
        if waited >= self.MIN_WAIT + self.FALLBACK_EXTRA and in_match(ctx.perceive()):
            ctx.log("[LobbyWait] 窄带 OCR 全程未定论，但已等 %.0fs（≥%.0fs）且检出局内特征"
                    " → 兜底放行" % (waited, self.MIN_WAIT + self.FALLBACK_EXTRA))
            return self._release(ctx)

        # ==== ② 旧的全屏模式 OCR：只留「退回大厅」这一条 ====================
        #  同 Prepare：节流只省 OCR，**结论用上次的**（`_mode`），不要连判断一起省掉。
        if now - self._last_check >= self.CHECK_EVERY:
            self._last_check = now
            self._mode = ctx.perceive().ui_mode["mode"]
            if self._mode == "lobby":
                self._in_raid_streak = 0
                q = getattr(ctx, "quota", None)
                if q is not None:
                    q.cancel_round()
                ctx.log("[LobbyWait] OCR 判定回到大厅 → Prepare")
                return "Prepare"
        return None


class EnterGate(_Base):
    """开局**对准大门再走** —— 「等倒计时结束」之后的第一步。

    ★★ 2026-09-29 用户 ground truth（需求源头，原话）：
       「开局的应对方式我认为还是**等倒计时结束了再走**，然后走之前**以准心为基准
        对准大门再走**，不然老是撞角落。」
       · 「等倒计时结束再走」= `LobbyWait` 的三重闸（已落地）+ 本状态里的
         `_prep_hold` 兜底（顶部还读得到「准备」→ 一步不动）；
       · 「对准大门再走」= 本状态的主体：**先转视角把传送门挪到准心，再按 W 直走**。

    ── 为什么非做不可（真机实证，不是猜的）─────────────────────────
    `logs/run.log` 10:32 那一段：门**确实开了**、`LobbyWait` 也**正确放行**了
    （「连续 2 次确认已进局内（已等 33s）」），可接下来 `Explore` 的
    `NavBrain.BREAKOUT` 一上来就直走 + 撞墙转 90°，**6 轮全白费**：
        10:32:22 穿门：直走（第 1/6 轮）→ 同一秒「撞墙 → 转 +90°」→ ……
    原因是角色**面朝整备房间的墙角**：直走时画面几乎不动 → 每拍都判"撞墙" →
    转 90° → 又撞 → 净位移≈0。样本 `.probe_out/now2.png` 就是那一刻：
    顶部「倒计时 11:06」（门已开）、人贴在书架上（角落）。
    ⇒ 破法不是"更聪明的自救"，而是**一开始就别走错方向**：先把门对准准心。

    ── 判据（唯一来源：`hud.PortalReader`，证据链见 `hud.PORTAL_BAND`）─────
      · 门（真彩蓝、前向 ROI 最大连通域 ≥ `PORTAL_MIN_AREA`）在屏幕的**水平中心**；
      · 准心 = 屏幕正中 `hud.CROSSHAIR_XY`（实测白横线中点 960,540）；
      · **蓝带连续归 0** = 已经穿过门、进了关卡（`walkin` 全过程剖面实拍：
        42637 → 78006 → 106223 → 92072 → 97802 → **0,0,0,…**）。

    ── 相位 ────────────────────────────────────────────────────
      `SEEK`  看不到门 → 原地转 `look_step_deg`，最多 `look_max_steps` 步（≈一整圈）；
              扫满一圈仍没有 → 交还 `Explore`（绝不无限转）。
      `ALIGN` 把门中心转到准心（|偏差| ≤ `align_dead_px` 就算对上）；
              `align_max_ticks` 拍还不收敛 → 先走（别把时间烧在对准上）。
      `WALK`  按 W 直走；**边走边微调**（门还在视野里才修）；门从视野消失连续
              `lost_need` 拍 → 收工。
      整段有 `max_sec` 兜底，**任何情况下都不会无限走**。

    ── ★★★ 2026-10-02 P0-1：WALK 段的两处硬故障（真机第 8 局 `run_viewfix6`）──────
      现象：门**一直在视野**（面积 16813→16017，几乎不变）、WALK 3.2s 到点 →
      交还 `Explore` → `EntryNode` 在**准备房间**开图读到 `player=None` → 两连败 → 整局报废。

      ① **量纲错（振荡，人根本没往前走）**：旧式 `cmd = off/TURN_PX_PER_CMD` 而
         `_drive` 又乘回 120 ⇒ 等价于 `motion.turn(off)`，**把屏幕像素当拖动像素**。
         屏幕 35px/° ÷ 拖动 0.092°/px ⇒ **3.22× 过冲** ⇒ 每拍发满幅 ±1.00 来回
         （真机 10 条命令/3.2s，值在 -1.00/+1.00 之间跳）。
         ⇒ 修法：`walk_servo_mode="px"`，走 `deg = off/px_per_deg` + `turn_deg`（同 ALIGN）。
         ⇒ 并加 `walk_servo_every`：一次转向阻塞 ~0.25s，每拍发时反馈读的是旧帧。

      ② **确认只在"蓝带归 0"那一刻做**：蓝带没归 0 ⇒ 唯一能证明"人真出了房间"的判据
         一次都不跑 ⇒ 出边只剩“兜底交还”。**这才是整局报废的直接机制**。
         ⇒ 修法：`_finish_walk()` 统一收口 —— **一轮走满先开图确认**（`nav.confirm_player`
         三态）：True→交还（成功）/ False→再走一轮（有界 `walk_extend_max`）/ None→交还（旧行为）。

    ⚠️ 触发闸：只有 `ctx.gate_pending`（由 `LobbyWait` 放行时置位）为真才做。
       为什么：`hud.PortalReader` 的色带**只在准备房间成立**（关卡内蓝天/水面也会命中）
       —— 必须有"我刚从准备房间出来"这个凭据才不会在局内乱走。
       `--from Explore`（人在局内）时 `gate_pending=False` → 本状态立刻让路。
    ⚠️ 可回退：`config.ENTER_GATE["enabled"]=False` → `LobbyWait` 直接转 `Explore`。
    """

    name = "EnterGate"
    SEEK, ALIGN, WALK = "seek", "align", "walk"

    PREP_EVERY = 1.0            # 「准备」窄带 OCR 节流（≈30ms/次）
    # 类级默认值（即使调用方漏了 enter() 也不崩；enter 里会重置实例属性）
    _armed = False              # ★ 触发凭据的**实例闩**（enter 时从 ctx.gate_pending 取一次）
    _phase = SEEK
    _steps = 0
    _align_ticks = 0
    _walk_t0 = 0.0
    _last_cmd = None
    _lost = 0
    # ★ 2026-12-06（b24）：蓝带首次消失的时刻（monotonic 秒；0 = 本段没在等）。
    #   供 `lost_hold_sec` 的"最小穿门保持时间"轮询计剩余时间。
    _lost_mono_t0 = 0.0
    _walk_rounds = 0            # ★★ 2026-09-30：WALK 后"确认没出房间 → 回 SEEK 重来"的轮数
    _walk_extend = 0            # ★★★ 2026-10-02：一轮走满后"确认还在房间 → 再走一轮"的轮数
    _last_servo_t = 0.0         # ★ WALK 伺服上次发转向的时刻（见 walk_servo_every）
    _t0 = 0.0
    _last_prep = 0.0
    _prep_hold = True           # ★ 初值保守：还没读数 → 先当"门没开"，一步不走
    _prep_false_streak = 0      # ★ C. 连续 `prep=False` 采样计数（三连闸，见 config.STOP_GATE）
    _last_msg = ""
    _just_turned = False        # ★ 刚发过转向 ⇒ 下一拍先等画面稳定（修震荡）
    # ★ 2026-12-07 b32 P0-2（D006 可回退）：ALIGN 丢门宽限 + SEEK 转向方向跟随。
    _align_lost_streak = 0      # ALIGN 连续 not found 拍数（未满 align_lost_grace_ticks 先留等）
    _last_align_deg = 0.0       # 最近一条真正发出的 ALIGN 转角（丢门时定 SEEK 方向）
    _seek_dir = 1.0             # SEEK 下一拍的转向符号（+1=顺时针/+look_step_deg）
    # ★ 2026-12-06（b19）：**转向比例自标定** 与 WALK 中止（D006 均可回退）。
    _ppd_est = None             # 实测 px/°（ALIGN 命令→位移样本的滑动估计）
    _ppd_prev_off = None        # 上一条 ALIGN 命令发出时的门偏（px）
    _ppd_prev_deg = None        # 上一条 ALIGN 命令的转角（°，None=无待收样本）
    _ppd_prev_box = None        # ★ b26：上一条命令发出时的门外接框（裁边样本过滤用）
    _ppd_prev_area = None       # ★ b26：上一条命令发出时的门面积（面积突变样本过滤用）
    # ★ 2026-12-07 b37 P0-3（D006 可回退）：连续"转向零变化"拍数（enter 复位）。
    _turn_no_effect_ticks = 0
    # ★ b37 P0-3 加固：这条转向命令发出时的 off。零变化必须同时满足
    #   「settle 首末不动」+「相对转向前的 off 也没动」，否则慢拍下"转完才进窗口"
    #   会把每一次成功转向都误判成零变化（窗口首末都在新位置）。
    _last_turn_off = None
    # ★ 2026-12-07 b37 P0-4（D006 可回退）：本轮已完成"证伪回 SEEK / WALK 停步回 ALIGN"轮数。
    _seek_rounds = 0
    # ★★★ 2026-12-11 b38 P0（D006 可回退）：**穿门单向锁**。
    #   过夜实测：穿门后蓝门从反侧重新出现，WALK 伺服反向追门又走回准备房。
    #   `_walk_commit=True` 后本段 WALK 不再读门/转向，只保持 W 直到开图确认。
    _walk_commit = False
    _walk_commit_t0 = 0.0
    _walk_commit_sent = False
    _walk_prev_off = None
    _walk_prev_area = None
    _walk_seen_frames = 0

    @staticmethod
    def _cfg():
        return getattr(config, "ENTER_GATE", {}) or {}

    # ---------------- ★ 2026-12-06（b26）P0-1：PC 通道初始 px/° ----------------
    @staticmethod
    def _is_pc_motion(ctx):
        """`ctx.motion` 是否走 PC 相对鼠标通道（只看后端名，**绝不看 `deg_per_px` 数值**）。

        ⚠️ 为什么要看后端名而不是量纲：`tools/test_entry_fsm.py` 的 b24/b19 离线桩
          显式设了 `deg_per_px=0.2336`（PC 量纲）但**没有** `touch_backend="windows"`
          —— 用 `deg_per_px >= 0.15` 判定会把它们误认成 PC、破坏既有基准；
          只认 `touch_backend` / `touch_cfg["backend"]` 可保证 b24 与既有断言零破坏，
          同时生产 PC（`PC_TOUCH={"backend":"windows"}`）100% 命中。
        """
        try:
            mo = getattr(ctx, "motion", None)
            backend = getattr(mo, "touch_backend", None)
            if isinstance(backend, str) and backend.lower() in ("windows", "pc", "relative"):
                return True
            tcfg = getattr(mo, "touch_cfg", None)
            if isinstance(tcfg, dict):
                name = str(tcfg.get("backend", "")).lower()
                if name in ("windows", "pc", "relative"):
                    return True
        except Exception:                              # noqa: BLE001
            return False
        return False

    def _base_px_per_deg(self, ctx, c):
        """本通道的初始 `px/°`：PC 相对鼠标通道优先 `pc_px_per_deg`，否则 `px_per_deg`。

        ⚠️ D006：`pc_px_per_deg<=0` ⇒ 回退沿用 `px_per_deg=35.0`（MuMu/旧行为）。
        """
        base = float(c.get("px_per_deg", 35.0)) or 35.0
        if self._is_pc_motion(ctx):
            pc_ppd = float(c.get("pc_px_per_deg", 0.0) or 0.0)
            if pc_ppd > 0.0:
                return pc_ppd
        return base

    def enter(self, ctx):
        super().enter(ctx)
        from core import hud as _hud
        c = self._cfg()
        # ★ 2026-12-07 b37 P0-1：把 ENTER_GATE 段整体透传（PortalReader 只读它认识的键：
        #   band/roi/min_area/union_*；未知键一律忽略，既有默认值不变）。
        self._rd = _hud.PortalReader(cfg=c, log=getattr(ctx, "log", None))
        self._cx = int(_hud.CROSSHAIR_XY[0])
        # ★ 触发凭据**只在 enter 取一次**（然后立刻把 ctx 上的置回 False）。
        #   ⚠️ 不能在 update() 里每拍检查 `ctx.gate_pending` —— 那样第一拍消费掉、
        #      第二拍就"缺凭据 → 交还 Explore"，整个状态只跑一拍（等于没做）。
        self._armed = bool(getattr(ctx, "gate_pending", False))
        try:
            ctx.gate_pending = False
        except Exception:
            pass
        self._phase = self.SEEK
        self._steps = 0
        self._align_ticks = 0
        self._walk_t0 = 0.0
        self._last_cmd = None
        self._lost = 0
        self._lost_mono_t0 = 0.0     # ★ b24：蓝带消失计时起点（每局复位）
        self._walk_rounds = 0       # ★ 每次进本状态重置"走一轮→确认→重来"的轮数
        self._walk_extend = 0       # ★ P0-1：重置"走满一轮→确认还在房间→再走"的轮数
        self._last_servo_t = 0.0    # ★ P0-1：WALK 伺服上次发转向的时刻
        self._t0 = time.time()
        self._last_prep = 0.0
        self._prep_hold = True
        self._prep_false_streak = 0
        self._last_msg = ""
        self._just_turned = False   # ★ 修震荡：enter 时复位"刚转过"标记
        # ★ 2026-12-07 b32 P0-2：宽限/方向跟随状态每次进本状态复位（不跨局沿用）。
        self._align_lost_streak = 0
        self._last_align_deg = 0.0
        self._seek_dir = 1.0
        # ★ 2026-12-06（b19）：自标定样本/估计每局复位（不跨局沿用）。
        self._ppd_est = None
        self._ppd_prev_off = None
        self._ppd_prev_deg = None
        self._ppd_prev_box = None   # ★ b26：裁边/面积突变过滤样本生命周期同 prev_deg
        self._ppd_prev_area = None
        # ★ 2026-12-07 b37 P0-3/P0-4：零变化守卫计数 + 轮次双闸计数（每轮 enter 复位）。
        self._turn_no_effect_ticks = 0
        self._seek_rounds = 0
        self._last_turn_off = None
        # ★ b50 P0-3：转向实测遥测的"每条命令只打一次"签名（每局复位）。
        self._b50_tele_sig = None
        # ★ b53 P0-1/P0-2：开场镜头稳定闸 + 扫视帧差核验（每局复位）。
        self._seek_stable_ok = False        # 本局已过「开场镜头稳定」闸（之后不再等）
        self._stable_t0 = 0.0               # 「画面还在动」连续等待起点（等稳上限计时）
        self._align_stable_skip = False     # 旧 b53 兼容字段；b54 不再因超时永久跳过
        self._seek_dead_streak = 0          # 扫视后画面零变化的连续步数
        self._seek_unlock_retries = 0       # 死通道「换向 + 等待重扫」已重试次数
        self._seek_sig_before = None        # 上一步扫视发令前的缩略图（帧差核验基准）
        self._seek_last_deg = 0.0           # 上一步扫视发出的转角（仅日志）
        # ★ b54 P0（2026-12-24）：无输入镜头漂移守卫。
        #   真机 prep_diag 实证：进入准备房后脚本未发任何转向，蓝门却在画面里连续
        #   整圈扫过（x 1118→1011→…→45→消失，再 1714→1205→…）。旧 b53 先 `if found`
        #   后等稳，首帧就切 ALIGN；ALIGN 等稳 5s 超时又把 `_align_stable_skip` 永久
        #   置 True，拿运动中的画面算偏差，整局迷失。b54 改为：先等稳/复位输入再读门，
        #   超时不永久放行；持续漂移有界退出；门面积过小不做候选；读数两帧不一致拒绝。
        self._drift_reset_t = 0.0           # 本次漂移等待里最近一次复位输入的 now
        self._cam_drift_detected = False    # 本局是否已记录过「无输入持续漂移」
        self._guard_probed = False          # 本拍等稳探针是否真的抓过第二帧
        self._last_probe_t = 0.0
        # ★ b38：穿门单向锁每局/每段 WALK 复位。
        self._reset_walk_commit()
        # ★ 2026-12-05 夜（b17）：交接**双确认**的计数（enter 复位）。
        self._handoff_ok = 0
        # ★ 每局复位"切到 4 号位武器"闩 —— 本状态是全流程**第一个发转向拖动**的地方，
        #   切武器必须在这里做掉（见 `_Base._arm_weapon`；`_weapon_armed` ≠ `_armed`）。
        self._weapon_armed = False
        # 本状态里"原地等倒计时/对方向"都是**预期**行为，别被看门狗当成卡死
        if getattr(ctx, "stall", None) is not None:
            ctx.stall.reset()

    def _reset_walk_commit(self):
        """复位一段 WALK 的穿门单向锁（进入 WALK / 回 ALIGN / 重试时调用）。"""
        self._walk_commit = False
        self._walk_commit_t0 = 0.0
        self._walk_commit_sent = False
        self._walk_prev_off = None
        self._walk_prev_area = None
        self._walk_seen_frames = 0

    def _maybe_begin_walk_commit(self, ctx, c, off_px, area, now):
        """WALK 中判断"已经穿门"并锁单向前进（b38，D006 可回退）。

        两种独立证据，任一命中即锁：
          ① 门偏反侧跳变（+31→-245 / +338→-172）——同一扇门从正面滑到背面；
          ② 门面积骤降（130k→17k）——门框已被身体/门洞遮掉大半。
        锁定后不再让 PortalReader 参与转向；走满 `walk_commit_hold_sec` 后由
        `_finish_walk` 开图三态确认（True=出门 / False=回 SEEK / None=交还）。
        """
        if not bool(c.get("walk_commit_enabled", True)):
            return False
        if self._walk_t0 <= 0:
            return False
        min_fwd = float(c.get("walk_commit_min_forward_sec", 0.45) or 0.0)
        if now - self._walk_t0 < min_fwd:
            self._walk_prev_off = float(off_px)
            self._walk_prev_area = int(area)
            self._walk_seen_frames += 1
            return False

        min_frames = int(c.get("walk_commit_min_frames", 1) or 0)
        prev_off = self._walk_prev_off
        prev_area = self._walk_prev_area
        reason = None
        if self._walk_seen_frames >= min_frames and prev_off is not None:
            flip_px = float(c.get("walk_commit_flip_px", 120.0) or 0.0)
            d_off = float(off_px) - float(prev_off)
            if (flip_px > 0.0 and float(prev_off) * float(off_px) < 0.0
                    and abs(d_off) >= flip_px):
                reason = ("反侧跳变 %+d→%+dpx（Δ%d）"
                          % (int(prev_off), int(off_px), int(d_off)))
        if (reason is None and self._walk_seen_frames >= min_frames
                and prev_area is not None):
            min_area = float(c.get("walk_commit_min_area", 20000.0) or 0.0)
            ratio = float(c.get("walk_commit_area_drop_ratio", 0.5) or 0.0)
            if (min_area > 0.0 and ratio > 0.0
                    and float(prev_area) >= min_area
                    and float(area) <= float(prev_area) * ratio):
                reason = ("面积骤降 %d→%d（%.0f%%）"
                          % (int(prev_area), int(area),
                             100.0 * float(area) / max(float(prev_area), 1.0)))
        if reason is not None:
            self._walk_commit = True
            self._walk_commit_t0 = now
            self._lost = 0
            self._lost_mono_t0 = 0.0
            self._last_cmd = None
            self._last_servo_t = 0.0
            hold = float(c.get("walk_commit_hold_sec", 0.9) or 0.0)
            ctx.log("[对准大门] 已穿门：%s → 锁定前进 %.2fs，不再反向追门"
                    % (reason, hold))
            return True

        self._walk_prev_off = float(off_px)
        self._walk_prev_area = int(area)
        self._walk_seen_frames += 1
        return False

    def _note(self, ctx, msg):
        """同一结论只打一次日志（这一状态会每拍调，别刷屏）。"""
        if msg != self._last_msg:
            self._last_msg = msg
            ctx.log("[对准大门] " + msg)

    # --------------------------------------------------------------- b53
    @staticmethod
    def _frame_sig(frame):
        """★ b53：把一帧压成 64×36 灰度模糊缩略图（float32 ndarray）；不可用 → None。

        不可用（离线桩 `object()`/None/Mock/小图）一律 None ⇒ 所有 b53 新逻辑自动跳过，
        既有单测零受影响。
        """
        try:
            import cv2
            import numpy as np
            if frame is None or not hasattr(frame, "shape"):
                return None
            shp = tuple(int(v) for v in frame.shape)
            if len(shp) < 2 or shp[0] < 108 or shp[1] < 192:
                return None
            g = frame if len(shp) == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            sm = cv2.resize(g, (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
            return cv2.GaussianBlur(sm, (3, 3), 0)
        except Exception:                      # noqa: BLE001
            return None

    @staticmethod
    def _sig_corr(a, b):
        """两个缩略图的零均值归一化相关 [-1,1]；退化（全平/空）→ 1.0（视为没动）。"""
        try:
            import numpy as np
            fa = a.ravel().astype(np.float64)
            fb = b.ravel().astype(np.float64)
            fa = fa - fa.mean()
            fb = fb - fb.mean()
            den = float(np.sqrt(float((fa * fa).sum()) * float((fb * fb).sum())))
            if den <= 1e-9:
                return 1.0
            return float((fa * fb).sum() / den)
        except Exception:                      # noqa: BLE001
            return 1.0

    def _probe_frames_moving(self, ctx, c):
        """★ b53：抓两帧（间隔 `entry_stable_gap_sec`）比缩略图相关。

        返回 `(moving, corr)`：`moving=None` ⇒ 无可用帧（不判断、照常往下走）；
        `True` ⇒ 画面还在动；`False` ⇒ 已静止。阈值按 b52/b49 prep_diag 实测：
        静止对 0.92~0.998、转动/滑移对 ≤0.83 ⇒ `entry_stable_corr=0.90` 居中。
        """
        sig0 = self._frame_sig(getattr(ctx, "frame", None))
        if sig0 is None:
            return None, None
        gap = max(0.05, float(c.get("entry_stable_gap_sec", 0.20) or 0.20))
        time.sleep(gap)
        if callable(getattr(ctx, "grab", None)):
            try:
                ctx.grab()
            except Exception:                  # noqa: BLE001
                return None, None
        sig1 = self._frame_sig(getattr(ctx, "frame", None))
        if sig1 is None:
            return None, None
        corr = self._sig_corr(sig0, sig1)
        thr = float(c.get("entry_stable_corr", 0.90) or 0.90)
        return (corr < thr), corr

    def _wait_scene_stable(self, ctx, c, now, tag):
        """★ b53 P0-1：开场镜头滑入（约 3~4s）/转场期间画面在动 ⇒ 先不发转向，等稳。

        返回 `"stable"`（已稳，`ctx.frame` 是刚抓的新帧）/ `"moving"`（还在动，本拍别做事）/
        `"skip"`（无可用帧 ⇒ 调用方照常往下走）/ `"timeout"`（等满
        `entry_stable_max_wait_sec` 仍动 ⇒ 记一行日志后放行，有界）。
        """
        moving, corr = self._probe_frames_moving(ctx, c)
        if moving is None:
            return "skip"
        if not moving:
            if self._stable_t0 > 0.0:
                _w = max(0.0, float(now) - float(self._stable_t0))
                ctx.log("[对准大门] 镜头已稳（corr=%.3f，等了 %.1fs）→ 继续（%s）"
                        % (corr, _w, tag))
            self._stable_t0 = 0.0
            return "stable"
        if self._stable_t0 <= 0.0:
            self._stable_t0 = float(now)
            self._last_msg = ""                # 允许本轮等稳重新打一行提示
        waited = max(0.0, float(now) - float(self._stable_t0))
        max_wait = float(c.get("entry_stable_max_wait_sec", 5.0) or 0.0)
        if max_wait > 0.0 and waited >= max_wait:
            ctx.log("[对准大门] 等镜头稳定超时 %.1fs（corr=%.3f）→ 照常开始（有界）"
                    % (waited, corr))
            self._stable_t0 = 0.0
            return "timeout"
        self._note(ctx, "镜头还在动（开场镜头滑入/转场中）→ 先不发转向，等稳（%s）" % tag)
        return "moving"

    # --------------------------------------------------------------- b54
    def _reset_camera_inputs(self, ctx, reason):
        """★ b54：释放所有按键/鼠标并确保相对鼠标为 false（软调用，幂等）。

        真机 b53 四连败时准备房镜头无输入连续整圈自转；b54 在检测到运动时
        先尝试清掉可能残留的输入通道状态，再继续等稳。任何失败都只记日志不抛。
        """
        m = getattr(ctx, "motion", None)
        stop = getattr(m, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception as exc:               # noqa: BLE001
                try:
                    ctx.log("[对准大门] 漂移复位 motion.stop 失败：%s: %s"
                            % (type(exc).__name__, exc))
                except Exception:                  # noqa: BLE001
                    pass
        inp = getattr(ctx, "inp", None)
        release_all = getattr(inp, "release_all", None)
        if callable(release_all):
            try:
                release_all()
            except Exception as exc:               # noqa: BLE001
                try:
                    ctx.log("[对准大门] 漂移复位 inp.release_all 失败：%s: %s"
                            % (type(exc).__name__, exc))
                except Exception:                  # noqa: BLE001
                    pass
        _rel_mouse_set(ctx, False, reason)
        # ★ b55/b59：把光标移回屏幕中心（优先 SetCursorPos 静默；分身子会话被拒时
        #   改走临时 ClipCursor 夹回中心，仅 ~4px 原始位移，不反向带偏镜头）。
        #   真机 b54f 19:05~19:11 的“无输入漂移”实锤：光标停在屏幕右侧边缘，
        #   游戏按光标相对中心的偏移持续带偏镜头。复位后等稳闸才有机会通过。
        pm = dict(getattr(config, "PC_MOTION", {}) or {})
        want_park = bool(pm.get("cursor_park_enabled", False))
        want_recenter = bool(pm.get("cursor_recenter_enabled", False))
        if want_park or want_recenter:
            park = getattr(inp, "park_cursor", None)
            if callable(park):
                try:
                    ok = bool(park())
                except Exception as exc:       # noqa: BLE001
                    ok = False
                    try:
                        ctx.log("[对准大门] 光标居中复位异常：%s: %s"
                                % (type(exc).__name__, exc))
                    except Exception:          # noqa: BLE001
                        pass
                now_p = time.monotonic()
                last_p = float(getattr(self, "_cursor_park_log_t", 0.0) or 0.0)
                if (not ok) or (now_p - last_p) >= 5.0:
                    self._cursor_park_log_t = now_p
                    method = str(getattr(inp, "last_recenter_method", "none") or "none")
                    try:
                        ctx.log("[对准大门] 光标居中复位%s（%s，方法=%s）"
                                % ("成功" if ok else "失败：SetCursorPos/ClipCursor 均被拒",
                                   reason, method))
                    except Exception:          # noqa: BLE001
                        pass

    def _gate_scene_stable(self, ctx, c, now, tag, after_turn=False):
        """★ b54：镜头稳定/无输入漂移守卫（替换 b53 在 SEEK 里「先 found 后等稳」）。

        返回：
          `"ok"`    已稳定（或探针不可用）→ 调用方可读门；
          `"wait"`  画面还在动/持续漂移 → 本拍什么都不做，先等；
          `"abort"` 持续漂移超过 `camera_drift_timeout_sec` → 有界交还 Explore。

        与 b53 的区别：
          1. 由调用方在读门/切 ALIGN **之前**调用，首帧 `found` 也必须先过闸；
          2. `entry_stable_max_wait_sec` 超时不再「照常开始」，更不记永久 skip；
             先复位输入并继续等稳，持续漂移才在 `camera_drift_timeout_sec` 退出；
          3. `self._guard_probed=True` 表示本拍真的抓过第二帧，调用方可做读数一致性比较；
          4. D006：`camera_guard_enabled=False` 退回 b53 `_wait_scene_stable` 旧语义。
        """
        if not bool(c.get("entry_stable_enabled", False)):
            return "ok"
        legacy = not bool(c.get("camera_guard_enabled", False))
        if legacy:
            if tag == "align" and self._align_stable_skip:
                return "ok"
            st = self._wait_scene_stable(ctx, c, now, tag)
            if st == "skip":
                return "ok"
            if st == "stable":
                return "ok"
            if st == "moving":
                return "wait"
            # timeout：旧 b53 有界放行；ALIGN 记一次永久跳过（仅 legacy）
            if tag == "align":
                self._align_stable_skip = True
            return "ok"

        self._guard_probed = False
        moving, corr = self._probe_frames_moving(ctx, c)
        if moving is None:
            return "ok"
        self._guard_probed = True
        self._last_probe_t = float(now)
        if not moving:
            if self._stable_t0 > 0.0:
                waited = max(0.0, float(now) - float(self._stable_t0))
                ctx.log("[对准大门] 镜头已稳（corr=%.3f，等了 %.1fs）→ 继续（%s）"
                        % (corr, waited, tag))
            self._stable_t0 = 0.0
            self._drift_reset_t = 0.0
            self._seek_stable_ok = True
            return "ok"

        if after_turn and self._stable_t0 <= 0.0:
            # 本拍刚消费完自己发的扫视转向：画面还在动属于正常到位过程，
            # 先不判漂移、不复位输入，下一拍再探（避免把自家转向误报成漂移）。
            self._stable_t0 = float(now)
            self._drift_reset_t = 0.0
            self._last_msg = ""
            self._note(ctx, "刚发过转向，镜头还在到位中 → 先不发令（%s）" % tag)
            return "wait"
        if self._stable_t0 <= 0.0:
            self._stable_t0 = float(now)
            self._drift_reset_t = 0.0
            self._last_msg = ""
            self._note(ctx, "镜头还在动（开场镜头滑入/转场/无输入漂移）"
                             "→ 先不发转向，等稳（%s）" % tag)
        waited = max(0.0, float(now) - float(self._stable_t0))
        interval = max(0.05, float(c.get("camera_guard_reset_interval_sec", 1.0) or 1.0))
        if self._drift_reset_t <= 0.0 or (float(now) - self._drift_reset_t) >= interval:
            self._drift_reset_t = float(now)
            self._reset_camera_inputs(ctx, "camera_drift_reset")
            ctx.log("[对准大门] 无输入运动检测：复位输入并关闭相对鼠标"
                    "（%s，corr=%.3f）" % (tag, corr))
        max_wait = float(c.get("entry_stable_max_wait_sec", 5.0) or 0.0)
        if max_wait <= 0.0 or waited < max_wait:
            return "wait"
        if not self._cam_drift_detected:
            self._cam_drift_detected = True
            ctx.log("[对准大门] 等镜头稳定超时 %.1fs（corr=%.3f）→ 判定无输入镜头漂移，"
                    "继续复位并等待（不进入对准）" % (waited, corr))
        drift_timeout = float(c.get("camera_drift_timeout_sec", 12.0) or 0.0)
        if drift_timeout > 0.0 and waited >= drift_timeout:
            ctx.log("[对准大门] 镜头持续漂移 %.1fs 未恢复（corr=%.3f）"
                    "→ 放弃本轮对准（camera_drift），交还 Explore" % (waited, corr))
            self._stable_t0 = 0.0
            self._drift_reset_t = 0.0
            return "abort"
        return "wait"

    def _settle_align(self, ctx, r, c, now):
        """**发完一条转向后，等画面读数稳定**（2026-09-30 真机第 4 局后新增）。

        为什么必须有（真机实锤，见 `config.ENTER_GATE` 的 `align_settle_sec` 注释）：
          `ALIGN` 原先**每拍都发**一条转向命令，而一次转向（minitouch swipe）
          要阻塞 ~0.25s ⇒ 主循环在转向**还没走完**时就发下一条，
          反馈读到的是**旧帧**的偏差 ⇒ 命令基于过期读数 ⇒ 转过头 → 又被转回来
          ⇒ 11.5 秒 32 条命令、偏差在 −85~−292 之间振荡、**从未进入 dead 区**。
        判据：连续两次读数相差 ≤ `align_settle_tol` 就算稳定（一次转向实测 ~0.39s 稳定）。
        ⚠️ 只在**刚发过命令**（`self._just_turned`）时才等 —— 否则门刚进视野时白等。
        ⚠️ **有界**：最多等 `align_settle_sec` 秒，超了就走（绝不死等）。
        ⚠️ 等稳定期间**重新抓帧**（`ctx.grab()`）—— 否则读的还是同一张旧帧，等于没等。
        """
        if not getattr(self, "_just_turned", False):
            return
        settle = float(c.get("align_settle_sec", 0.45))
        self._just_turned = False
        if settle <= 0:
            return
        tol = float(c.get("align_settle_tol", 4.0))
        poll = max(0.02, float(c.get("align_settle_poll", 0.10)))
        # ★ 2026-12-07 b37 P0-3（D006 可回退）：转向零变化守卫的**窗口首末读数**。
        #   只有"进 settle 时门已在视野"（was_found=True）的窗口才计数：
        #   `was_found=False`（刚发 -30° 转向、门还没进视野）的窗口按旧路径返回。
        guard_on = bool(c.get("align_zero_change_guard_enabled", True))
        t0 = time.monotonic()
        prev = None
        first_x = None
        last_x = None
        valid_n = 0
        was_found = bool((r or {}).get("found"))
        while time.monotonic() - t0 < settle:
            time.sleep(poll)
            try:
                ctx.grab()                      # ★ 必须重抓，否则读的是同一张旧帧
            except Exception as exc:
                ctx.log("[对准大门] 等稳定时抓帧失败：%s: %s" % (type(exc).__name__, exc))
                return
            cur = self._rd.read(getattr(ctx, "frame", None))
            if not cur["found"]:
                # ★ b32 P0-2（Lead 加固）：若进 settle 时门本来还没进视野（刚发 -30° 转向），
                #   不能在第 1 次 0.10s 轮询就提前退，等满 settle 或等到门进视野再交上层。
                if not was_found:
                    continue
                return                          # 门转出视野 → 让上层回 SEEK（本窗口不计入）
            x = int(cur["center"][0])
            if first_x is None:
                first_x = x
            last_x = x
            valid_n += 1
            if prev is not None and abs(x - prev) <= tol:
                # 稳定判据成立 ⇒ 本窗口结束。首末零变化 = 转向很可能没生效。
                # ⚠️ 还必须和「转向前的 off」比：慢拍下转向已经完成、窗口首末都在
                #   新位置时，只看首末会把每一次成功转向都误判成零变化。
                if (guard_on and was_found and valid_n >= 2
                        and first_x is not None and last_x is not None
                        and self._last_turn_off is not None
                        and abs((first_x - self._cx) - float(self._last_turn_off)) <= tol):
                    if abs(last_x - first_x) <= 1:
                        self._turn_no_effect_ticks += 1
                    else:
                        self._turn_no_effect_ticks = 0
                elif guard_on:
                    self._turn_no_effect_ticks = 0
                return                          # 稳定了
            prev = x
        if (guard_on and was_found and valid_n >= 2
                and first_x is not None and last_x is not None
                and self._last_turn_off is not None
                and abs((first_x - self._cx) - float(self._last_turn_off)) <= tol):
            if abs(last_x - first_x) <= 1:
                self._turn_no_effect_ticks += 1
            else:
                self._turn_no_effect_ticks = 0
        elif guard_on:
            self._turn_no_effect_ticks = 0

    def _align_lost(self, ctx, c):
        """★ 2026-12-07 b32 P0-2（D006 可回退）：ALIGN 里「门不见了」的统一出口。

        现场（`journal_20261207_115303.log` L278-314）：ALIGN 单帧丢门（角色身体挡住
        门中心 / 1 帧 shimmer）旧逻辑**立刻**回 SEEK，且 SEEK 固定 +35° 把刚做的
        -30° 对左转抹掉 ⇒ 左右 ping-pong。这里先按 `align_lost_grace_ticks` 宽限
        补抓帧；真丢了才按 `_last_align_deg` 的符号定下一步 SEEK 方向。
        ⚠️ D006：`align_lost_grace_ticks<=1` = 1 拍即回 SEEK；
           `seek_follow_last_turn_dir_enabled=False` = SEEK 永远 +look_step_deg。
        """
        grace = max(0, int(c.get("align_lost_grace_ticks", 2) or 0))
        if grace > 1 and (self._align_lost_streak + 1) < grace:
            self._align_lost_streak += 1
            # 补抓一帧再判：单帧遮挡/闪光抖动时下一拍门常已回来。
            if callable(getattr(ctx, "grab", None)):
                try:
                    time.sleep(0.08)
                    ctx.grab()
                except Exception:                  # noqa: BLE001
                    pass
            return None
        self._align_lost_streak = 0
        # ★ b37 P0-3：回 SEEK 换向 ⇒ 零变化计数清零（下一段对准从干净状态起）。
        self._turn_no_effect_ticks = 0
        self._last_turn_off = None
        if (bool(c.get("seek_follow_last_turn_dir_enabled", True))
                and self._last_align_deg != 0.0):
            self._seek_dir = -1.0 if self._last_align_deg < 0.0 else 1.0
        self._phase = self.SEEK
        return None

    def update(self, ctx):
        c = self._cfg()

        # ==== ① 触发闸：只有「刚从准备房间放行」才做（`LobbyWait` 置位，enter 取走）====
        if not self._armed:
            ctx.log("[对准大门] 缺『刚离开准备房间』的凭据（gate_pending=False）"
                    "→ 跳过对准，直接交还 Explore")
            self._turn_no_effect_ticks = 0
            return "Explore"
        if not c.get("enabled", True):
            self._turn_no_effect_ticks = 0
            return "Explore"

        # ==== ★ 停止终闸（D006 可回退）：停止后不进 SEEK/ALIGN、不发扫视/对准转向 ====
        #   每拍开头复查同一停止信号；已停止则先释放，再走既有超时交还分支
        #   （`return "Explore"`，与兜底超时同一出边，不新造状态转移）。
        sg = self._stop_gate_cfg()
        if (bool(sg.get("enabled", True))
                and bool(sg.get("entry_gate_stop_guard_enabled", True))
                and self._stop_requested(ctx)):
            self._release_on_stop(ctx)
            self._note(ctx, "任务已停止 → 交还 Explore（不再对准/转向）")
            return "Explore"

        now = time.time()
        # ★★★ 2026-12-07 b37 P0-4（D006 可回退）：**轮次 + 墙钟双闸** ★★★
        #   事故（`journal_20261207_221931.log`）：`max_sec=28` 按墙钟一刀切，
        #   本局 4 次对准+WALK 已烧 25s，第 1/3 轮重试刚开头（22:50:25）就被切走。
        #   现在：`max_sec` 到点但 `_seek_rounds < verify_min_rounds` ⇒ 不交还，
        #   继续完成下一轮；`max_sec_abs` 是绝对墙钟上限（防死循环），到点无条件交还。
        #   ⚠️ D006：`verify_min_rounds=0` ⇒ 逐字节旧纯墙钟行为；
        #      `max_sec_abs=0.0` ⇒ 不设绝对上限。
        _elapsed = now - self._t0
        _max_abs = float(c.get("max_sec_abs", 0.0) or 0.0)
        if _max_abs > 0.0 and _elapsed >= _max_abs:
            self._turn_no_effect_ticks = 0
            self._note(ctx, "兜底超时 %.0fs → 交还 Explore（绝不无限走）" % _elapsed)
            return "Explore"
        if _elapsed >= float(c.get("max_sec", 12.0)):
            _min_rounds = int(c.get("verify_min_rounds", 0) or 0)
            if _min_rounds <= 0 or self._seek_rounds >= _min_rounds:
                self._turn_no_effect_ticks = 0
                self._note(ctx, "兜底超时 %.0fs → 交还 Explore（绝不无限走）" % _elapsed)
                return "Explore"
            self._note(ctx, "墙钟已满 %.0fs 但仅完成 %d 轮 → 继续完成第 %d 轮"
                       % (_elapsed, self._seek_rounds, self._seek_rounds + 1))

        # ==== ② 「准备」还在 → 门没开 → 一步都不走（与 LobbyWait 同一判据）====
        prep_n = int((getattr(config, "STOP_GATE", None) or {})
                     .get("entry_prep_confirm_n", 3) or 0)
        if now - self._last_prep >= self.PREP_EVERY:
            self._last_prep = now
            try:
                hold = bool((getattr(ctx.perceive(), "prep", None) or {}).get("prep"))
            except Exception:
                hold = True                     # 读数炸了 → 按"门没开"处理（安全方向）
            if hold != self._prep_hold:
                ctx.log("[对准大门] 顶部%s读到「准备」→ %s"
                        % ("" if hold else "已不",
                           "**门未开 → 原地等倒计时**" if hold else "门已开 → 开始对准"))
            self._prep_hold = hold
            # ★ C. 三连闸：prep=True 立即清零；prep=False 累计计数（D006：n≤1 旧行为）。
            if hold:
                self._prep_false_streak = 0
            elif prep_n > 1:
                self._prep_false_streak += 1
        # 放行判据：旧行为（prep_n≤1）只看 hold；新行为要求连续 n 次 prep=False。
        released = (self._prep_false_streak >= prep_n) if prep_n > 1 \
            else (not self._prep_hold)
        if not released:
            if getattr(ctx, "stall", None) is not None:
                ctx.stall.reset()               # 刻意原地等（画面当然不动）
            if prep_n > 1:
                ctx.log("[对准大门] prep_hold %d/%d · relative_mouse=off → 暂不放行，继续等待"
                        % (self._prep_false_streak, prep_n))
            return None

        # ==== ③ 量门 + 相位推进 ====
        r = self._rd.read(getattr(ctx, "frame", None))
        found = bool(r["found"])
        area = int(r["area"])
        # ★ b46 P0-3：准备房现场帧 + 读数落盘（默认关；绝不抛异常/不阻塞）。
        self._prep_diag(ctx, c, r)

        # ★★ 2026-09-30 真机事故：**出手转向/走动之前，先把手持切到武器。**
        #   为什么必须在这里、而不是等 `Explore`：
        #     本状态是全流程**第一个发转向拖动**的地方（SEEK 的扫视 / ALIGN 的对准），
        #     而 `minitouch` 的短位移拖动会被 Android 读成**点击**；
        #     无鼠标模式下点击 = **鼠标左键**；开局手持是**槽 1 嗅盒**（用户配的道具栏）
        #     ⇒ 左键落在嗅盒上 = **打开嗅盒**，buff 一路烧、没人按 shift 跑
        #     ⇒ 一整盒 8000 墨迹的嗅盒被烧光（真机 14:44:45→14:45:46 实拍耐久条
        #        138px → 3px + 修理标记 0.989，`logs/_mapref/measure_bars_wide.txt`）。
        #   ⚠️ 位置：放在 `_prep_hold` **之后**（整备房间里一步都不发）、
        #      `_rd.read` **之前**（第一拍就可能转向）。`key_tap` 是同步收发，
        #      不占用拍子、不会与后续移动/拖动交错。
        #   ⚠️ 幂等：`key_tap("4")` 只是"选槽"，无论当前手持什么都安全；
        #      且此刻**还没开嗅盒**（开局 light + `min_enter_sec` 冷却）。
        self._arm_weapon(ctx)

        if self._phase == self.SEEK:
            _b54_after_turn = bool(self._just_turned)
            # ★ 2026-12-06（b24）P0-2a：**扫视一步后先等画面稳定，再重抓帧**。
            #   事故（`journal_20261206_144543.log`）：常驻 WGC 取帧 <5ms 后，旧逻辑
            #   发完 +35° 只置 `_just_turned`、不等相机转到位 ⇒ 1 秒内连发 5~6 步、
            #   11 步扫空直接交还 Explore。等 `seek_settle_sec`（生产 0.25s ≈ 一次
            #   转向阻塞耗时）并重抓帧重读：门若已进视野，**本拍就切 ALIGN**，不盲转。
            #   `seek_settle_sec=0.0` ⇒ 旧行为（不等待、不重抓；`_just_turned` 留给
            #   ALIGN 的 `_settle_align` 消费，与旧代码逐字节一致，D006）。
            if self._just_turned:
                seek_settle = float(c.get("seek_settle_sec", 0.25) or 0.0)
                if seek_settle > 0.0:
                    time.sleep(seek_settle)
                    if callable(getattr(ctx, "grab", None)):
                        try:
                            ctx.grab()                 # 等完再抓**新帧**（旧帧没意义）
                        except Exception:              # noqa: BLE001
                            pass
                    r = self._rd.read(getattr(ctx, "frame", None))
                    found = bool(r["found"])
                    area = int(r["area"])
                    self._just_turned = False
                    # ★ b53 P0-2（D006 可回退）：**扫视帧差核验** —— 发令前存的缩略图
                    #   与 settle 后刚抓的新帧比相关：转 35° 后画面几乎没变 ⇒ 转向没生效。
                    if (bool(c.get("seek_turn_verify_enabled", False))
                            and self._seek_sig_before is not None):
                        _b53_sig1 = self._frame_sig(getattr(ctx, "frame", None))
                        if _b53_sig1 is not None:
                            _b53_corr = self._sig_corr(self._seek_sig_before, _b53_sig1)
                            _b53_thr = float(c.get("seek_turn_verify_corr", 0.90) or 0.90)
                            if not found and _b53_corr >= _b53_thr:
                                self._seek_dead_streak += 1
                                ctx.log("[对准大门] 扫视实测：转 %+.0f° 后画面几乎没变"
                                        "（corr=%.3f ≥ %.2f）→ 转向没生效（连续 %d 步）"
                                        % (self._seek_last_deg, _b53_corr, _b53_thr,
                                           self._seek_dead_streak))
                            else:
                                self._seek_dead_streak = 0
                        self._seek_sig_before = None
            # ★ b54：先过镜头稳定/无输入漂移闸，再读门决定是否切 ALIGN。
            _b54_prev_r = r
            _b54_prev_found = found
            _b54_prev_area = area
            _b54_st = self._gate_scene_stable(ctx, c, now, "seek",
                                               after_turn=_b54_after_turn)
            if _b54_st == "wait":
                return None
            if _b54_st == "abort":
                self._turn_no_effect_ticks = 0
                return "Explore"
            if _b54_st == "ok" and self._guard_probed:
                r = self._rd.read(getattr(ctx, "frame", None))
                found = bool(r["found"])
                area = int(r["area"])
                _b54_min_area = int(c.get("seek_accept_min_area", 0) or 0)
                if (_b54_prev_found and found and _b54_min_area > 0
                        and _b54_prev_area >= _b54_min_area
                        and area >= _b54_min_area):
                    _b54_dx = abs(int(r["center"][0]) - int(_b54_prev_r["center"][0]))
                    _b54_dx_lim = float(c.get("seek_confirm_dx_px", 0.0) or 0.0)
                    _b54_ratio_lim = float(c.get("seek_confirm_area_ratio", 0.0) or 0.0)
                    _b54_a0 = max(float(_b54_prev_area), 1.0)
                    _b54_ratio = abs(float(area) - float(_b54_prev_area)) / _b54_a0
                    if ((_b54_dx_lim > 0.0 and _b54_dx > _b54_dx_lim)
                            or (_b54_ratio_lim > 0.0
                                and _b54_ratio > _b54_ratio_lim)):
                        ctx.log("[对准大门] 门读数两帧不一致（x %d→%d，面积 %d→%d）"
                                "→ 暂不接受，下一拍复读"
                                % (int(_b54_prev_r["center"][0]),
                                   int(r["center"][0]), _b54_prev_area, area))
                        return None
            if found:
                _b54_min_area = int(c.get("seek_accept_min_area", 0) or 0)
                if _b54_min_area > 0 and area < _b54_min_area:
                    self._note(ctx, "蓝色候选面积过小（%d < %d）→ 不当作大门，继续扫视"
                               % (area, _b54_min_area))
                else:
                    self._phase = self.ALIGN
                    self._note(ctx, "看到大门了（面积 %d、屏幕 x=%d；准心 x=%d）→ 开始对准"
                               % (area, r["center"][0], self._cx))
                    return None
            if self._steps >= int(c.get("look_max_steps", 11)):
                self._note(ctx, "原地转了 %d 步仍看不到大门（门还没开？/ 不在视野）"
                           "→ 交还 Explore" % self._steps)
                self._turn_no_effect_ticks = 0
                return "Explore"
            # ★★★ 2026-12-21 b53 P0-2（D006 可回退）：**死通道处置** ★★★
            #   b54：纯色墙面转 35° 也可能 corr≥0.90；不再据此反向/提前放弃，
            #   默认保持原方向扫满 `look_max_steps`（385° 覆盖整圈）。
            #   `seek_dead_keep_direction_enabled=False` ⇒ 退回 b53 旧语义（D006）。
            if (bool(c.get("seek_turn_verify_enabled", False))
                    and self._seek_dead_streak >= int(c.get("seek_dead_steps", 2) or 2)):
                _b53_n = int(c.get("seek_dead_steps", 2) or 2)
                self._seek_dead_streak = 0
                if bool(c.get("seek_dead_keep_direction_enabled", False)):
                    ctx.log("[对准大门] 扫视连续 %d 步帧差偏低（可能纯色墙面）"
                            "→ 保持原方向继续扫满一圈（不反向）" % _b53_n)
                else:
                    _b53_retries = max(0, int(c.get("seek_dead_max_retries", 2) or 0))
                    if self._seek_unlock_retries < _b53_retries:
                        self._seek_unlock_retries += 1
                        self._seek_dir = -float(self._seek_dir or 1.0)
                        _b53_wait = max(0.0, float(c.get("seek_dead_wait_sec", 1.5) or 0.0))
                        self._steps = 0
                        ctx.log("[对准大门] 扫视连续 %d 步画面零变化 ⇒ 转向没生效 → 等 %.1fs "
                                "并换向 %+.0f° 重扫（第 %d/%d 次）"
                                % (_b53_n, _b53_wait,
                                   float(c.get("look_step_deg", 35.0)) * self._seek_dir,
                                   self._seek_unlock_retries, _b53_retries))
                        if _b53_wait > 0.0:
                            time.sleep(_b53_wait)
                        if callable(getattr(ctx, "grab", None)):
                            try:
                                ctx.grab()
                            except Exception:          # noqa: BLE001
                                pass
                        self._stable_t0 = 0.0
                        return None
                    ctx.log("[对准大门] 换向等待重扫后转向仍无响应（画面零变化）"
                            "→ 提前交还 Explore（不再白烧扫视步数）")
                    self._turn_no_effect_ticks = 0
                    return "Explore"
            # ★★★ 2026-12-07 b32 P0-2（D006 可回退）：**SEEK 跟随最近一次 ALIGN 转向方向**。
            #   现场（`journal_20261207_115303.log` L278-314）：ALIGN 刚向左转 -30°
            #   （门在 off=-426px）就丢门掉回 SEEK，而旧 SEEK **永远 +35°（顺时针）**
            #   ⇒ 立刻把刚才的左转抹掉、左右 ping-pong 7 次直到 11 步耗尽。
            #   现在：丢门时按 `_last_align_deg` 的符号定方向（-30° → 继续 -35°）。
            #   `seek_follow_last_turn_dir_enabled=False` ⇒ 逐字节旧行为（D006）。
            step_mag = float(c.get("look_step_deg", 35.0))
            deg = step_mag * (self._seek_dir
                              if bool(c.get("seek_follow_last_turn_dir_enabled", True))
                              else 1.0)
            self._steps += 1
            # ★ b53 P0-2：发令前存缩略图（下一步 settle 后比对是否真转了）。
            _b53_sig0 = None
            if bool(c.get("seek_turn_verify_enabled", False)):
                _b53_sig0 = self._frame_sig(getattr(ctx, "frame", None))
            with _relative_mouse(ctx, "enter_seek"):
                sent = self.act(ctx, "对准大门：扫视第 %d/%d 步（转 %+.0f°）"
                                % (self._steps, int(c.get("look_max_steps", 11)), deg),
                                READY["motion"], ctx.motion.turn_deg, deg)
            # ★ 2026-12-06（b19）：扫视命令后也记"刚转过"。
            #   事故（`journal_20261206_102836.log` 10:30:26~28）：第 10 步（350°）看到门
            #   （x=1344），但相机**还在完成那 35° 扫视**，ALIGN 读到瞬时 +591px 又发 +17°
            #   ⇒ 两条命令叠加 ~52°，门直接转出视野 ⇒ 第 11 步再转空 ⇒ 交还 Explore。
            self._just_turned = bool(sent)
            self._seek_last_deg = float(deg)
            self._seek_sig_before = _b53_sig0 if sent else None
            self._last_turn_off = None          # ★ b37 P0-3：SEEK 的转向不参与零变化判据
            return None

        if self._phase == self.ALIGN:
            # ★★★ 2026-12-07 b32 P0-2（D006 可回退）：**判定丢门前先等最近一条转向稳定**。
            #   现场（`journal_20261207_115303.log` L278-314）：WGC 取帧 <5ms，发完
            #   `turn_deg(-30)` 立刻读到 unsettled 瞬时帧（found=False）⇒ 旧逻辑在
            #   `_settle_align` **之前**就 `if not found: SEEK` ⇒ 转向还没走完就掉回盲扫。
            #   现在：首帧 not found 且 `_just_turned` 时先等稳定并重抓重读。
            #   `align_settle_before_lost_enabled=False` ⇒ 旧行为（D006）。
            if (not found and self._just_turned
                    and bool(c.get("align_settle_before_lost_enabled", True))):
                self._settle_align(ctx, r, c, now)
                r = self._rd.read(getattr(ctx, "frame", None))
                found = bool(r["found"])
                area = int(r["area"])
            if not found:
                return self._align_lost(ctx, c)
            self._align_lost_streak = 0
            # ★★★ 2026-09-30 真机（第 4 局）后新增：**先等上一条命令转到位**。
            #   真机事故：11.5 秒发 32 条命令、偏差在 −85~−292 振荡、从未收敛
            #   （`logs/_mapref/diag_align_osc.py`：20 次命令间隔 **0 秒**，而一次转向
            #    要阻塞 0.25s ⇒ 命令基于**旧帧**的偏差 ⇒ 转过头又被转回来）。
            #   受控 A/B（`logs/_mapref/exp_align_ab.py`，同一转偏起点）：
            #     连发 4 条 → 终点 −78px **未收敛**；等稳定 **2 条 0.59s 收敛**。
            #   ⚠️ `align_settle_sec=0` ⇒ 一步都不等（恢复旧行为，D006）。
            _b50_r0_cx = (r.get("center") or [None])[0] if bool(r.get("found")) else None
            self._settle_align(ctx, r, c, now)
            r = self._rd.read(getattr(ctx, "frame", None))
            if not r["found"]:
                return self._align_lost(ctx, c)
            self._align_lost_streak = 0
            # ★★★ 2026-12-21 b53 P0-1（D006 可回退）：**对准前镜头稳定闸** ★★★
            #   b54：改走 `_gate_scene_stable`；不再因一次超时永久跳过等稳。
            _b54_ast = self._gate_scene_stable(ctx, c, now, "align")
            if _b54_ast == "wait":
                return None
            if _b54_ast == "abort":
                self._turn_no_effect_ticks = 0
                return "Explore"
            if _b54_ast == "ok" and self._guard_probed:
                # `ctx.frame` 已被等稳探针刷新（刚抓的新帧）⇒ 重读
                r = self._rd.read(getattr(ctx, "frame", None))
                if not r["found"]:
                    return self._align_lost(ctx, c)
            off = int(r["center"][0]) - self._cx      # >0 = 门在准心右边
            # ★★★ 2026-12-20 b50 P0-2（D006 可回退）：**同拍读数跳变 → 再等一次重读** ★★★
            #   b49 真机 prep_diag 实录（journal_20261220_220822.log 22:09:57~59）：
            #   同一拍里拍首读门 x=1117（off +157），`_settle_align` 复读却拿到 x=724
            #   （off −236，0.45s 内跳 393px≈41°）⇒ 旧代码拿复读直接发转向 ⇒ 命令建在
            #   "镜头还在动"的读数上 ⇒「越转越远守卫」随即判失效 → 停转直接走 → WALK
            #   0.45s 又 rebreak 回 ALIGN……循环直到丢门。
            #   现在：复读与拍首读数相差 > `align_read_jump_px` ⇒ sleep + grab + 重读
            #   （最多 `align_read_jump_tries` 次）；重读稳定就按新读数算，仍跳变也照常
            #   往下走（有界，绝不死等）。`align_read_jump_reread_enabled=False` ⇒ 旧行为。
            if (bool(c.get("align_read_jump_reread_enabled", True))
                    and _b50_r0_cx is not None):
                _b50_jpx = float(c.get("align_read_jump_px", 160.0) or 0.0)
                _b50_jump = abs(off - (int(_b50_r0_cx) - self._cx))
                if _b50_jpx > 0.0 and _b50_jump > _b50_jpx:
                    _b50_tries = max(1, int(c.get("align_read_jump_tries", 2) or 1))
                    _b50_wait = max(0.05, float(c.get("align_read_jump_wait_sec", 0.25) or 0.25))
                    ctx.log("[对准大门] 同拍读数跳变 %dpx（拍首 %+d → 复读 %+d，> %.0fpx）"
                            "→ 再等 %.2fs 重读（最多 %d 次）"
                            % (_b50_jump, int(_b50_r0_cx) - self._cx, off, _b50_jpx,
                               _b50_wait, _b50_tries))
                    for _b50_k in range(_b50_tries):
                        time.sleep(_b50_wait)
                        if callable(getattr(ctx, "grab", None)):
                            try:
                                ctx.grab()
                            except Exception:          # noqa: BLE001
                                pass
                        _b50_r2 = self._rd.read(getattr(ctx, "frame", None))
                        if not _b50_r2["found"]:
                            return self._align_lost(ctx, c)
                        r = _b50_r2
                        off = int(r["center"][0]) - self._cx
                        if abs(off - (int(_b50_r0_cx) - self._cx)) <= _b50_jpx:
                            break
                    ctx.log("[对准大门] 重读后偏差 %+dpx（拍首 %+dpx）"
                            % (off, int(_b50_r0_cx) - self._cx))
            # ★★★ 2026-12-20 b50 P0-3（D006 可回退）：**转向实测遥测** ★★★
            #   b49 两局 ALIGN 的「命令角 vs 实际门移」只有"转过/没转"的定性日志，
            #   事后无法判定转向通道到底给了多少位移。这里每条命令**只用一次**：
            #   `转向实测：命令 −15° · off −472 → −561（Δ−89px，预期 +240px）`。
            #   `align_turn_telemetry_enabled=False` ⇒ 不打（旧行为）。
            _b50_pv_deg = getattr(self, "_b46_prev_deg", None)
            _b50_pv_off = getattr(self, "_b46_prev_off", None)
            if (bool(c.get("align_turn_telemetry_enabled", True))
                    and _b50_pv_deg is not None and _b50_pv_off is not None):
                _b50_sig = (float(_b50_pv_deg), float(_b50_pv_off))
                if getattr(self, "_b50_tele_sig", None) != _b50_sig:
                    self._b50_tele_sig = _b50_sig
                    try:
                        _b50_pd = self._base_px_per_deg(ctx, c)
                        if bool(c.get("align_auto_calib", True)) and self._ppd_est:
                            _b50_pd = float(self._ppd_est)
                        _b50_exp = int(round(-float(_b50_pv_deg) * float(_b50_pd)))
                        ctx.log("[对准大门] 转向实测：命令 %+.0f° · off %+d → %+d"
                                "（Δ%+dpx，预期 %+dpx）"
                                % (float(_b50_pv_deg), int(_b50_pv_off), off,
                                   off - int(_b50_pv_off), _b50_exp))
                    except Exception:                  # noqa: BLE001
                        pass
            # ★ 2026-12-06（b19）：**转向比例自标定**（下面 `_update_ppd` 有真机依据）。
            #   先消费上一条命令的样本，再决定这一拍转多少。
            self._update_ppd(ctx, c, off, r=r)
            # ★★★ 2026-12-20 b46 P0-1（D006 可回退）：**确定性放行** ★★★
            #   用户红线：「加页手记蓝门为**固定位置**，需**确定性对准**，不得依赖蓝检测/
            #   自标定随机发挥」。真机 17:22:29：SEEK 首读门在 x=950（准心 960，偏差 −10px，
            #   **本来就正对**），ALIGN 复读却拿到 −100px ⇒ 发 −6° ⇒ −366px ⇒ −524px
            #   ⇒ 门转出视野 ⇒ 11 步扫空 ⇒ 角色卡在准备房（用户肉眼确认）。
            #   根因＝**读数反馈不可信时还在按反馈转**。蓝门实测宽 ≈213px（面积 45357），
            #   宽容差内**一步都不转**、直接按 W 走。
            _walk_off = float(c.get("align_walk_off_px", 0.0) or 0.0)
            if (bool(c.get("align_walk_off_enabled", False)) and _walk_off > 0.0
                    and abs(off) <= _walk_off):
                self._note(ctx, "门在宽容差内（偏差 %+dpx ≤ %.0fpx）→ 蓝门固定位置，"
                                "**不转直接走**" % (off, _walk_off))
                self._enter_walk_b46(ctx, c, now)
                return None
            # ★★★ b46 P0-2：**越转越远守卫** ★★★
            #   上一条转向命令发出后 |off| 反而比发令时涨了 > `align_worsen_px`
            #   ⇒ 反馈方向与命令不符（视角漂移 / 读数跳变 / 检测换了块），继续转只会把门
            #   彻底转出视野 ⇒ **立刻停转、直接走**。
            _prev_deg = getattr(self, "_b46_prev_deg", None)
            _prev_off = getattr(self, "_b46_prev_off", None)
            if (bool(c.get("align_worsen_guard_enabled", False))
                    and _prev_deg is not None and _prev_off is not None
                    and abs(off) > abs(_prev_off) + float(c.get("align_worsen_px", 120.0) or 120.0)):
                self._note(ctx, "转向后偏差反而变大（%+.0f° → |%+d|px > |%+d|px）"
                                "→ 反馈不可信，**停转直接走**"
                           % (_prev_deg, off, _prev_off))
                self._enter_walk_b46(ctx, c, now)
                return None
            dead = int(c.get("align_dead_px", 70))
            lim = float(c.get("align_max_step_deg", 30.0))
            # ★★ 2026-09-29 夜场 C 班：**量纲修正**（真机实锤，见 `config.ENTER_GATE` 注释）。
            #   旧代码是 `deg = off * motion.deg_per_px` —— 把「屏幕像素偏差」乘上了
            #   「拖动像素→度」的系数 ⇒ off=489 算出 45°（clamp 30°），而实际只需 ≈14°
            #   ⇒ **2~3.4× 过冲** ⇒ 转过去→偏差反向→再转回来→**无限震荡**
            #   （真机 23:26:37~23:26:42：5 秒转 16 次、偏差 +489↔-598 来回跳、从未收敛）。
            #   ⚠️ 这个 bug 一直被"IPC 转向根本不生效"掩盖；minitouch 让转向真的生效后才暴露。
            #   正确关系：**度 = 屏幕像素偏差 ÷ (屏幕像素/度)**，实测 ≈35 px/°（1920 宽）。
            #   `align_mode="legacy"` 可回退旧算法（D006：一个字节都不变）。
            px_per_deg = self._base_px_per_deg(ctx, c)
            # ★ b19：一旦量到本局真实比例，就用实测值（见 `_update_ppd`）。
            if bool(c.get("align_auto_calib", True)) and self._ppd_est:
                px_per_deg = float(self._ppd_est)
            # ★★ 2026-12-06（b24）P0-1：**硬件死区守卫**（D006 可回退）。
            #   事故（`journal_20261206_144543.log`）：`ENTER_GATE["align_dead_px"]=30`，
            #   但 PC 运动通道 `PC_MOTION["dead_zone_px"]=8`、`deg_per_px=0.2336`
            #   ⇒ 最小可执行转角 `8×0.2336=1.87°`（屏上约 38~65px）。偏差 +33px 时按
            #   px_per_deg=20.4 算出 +1.62°（`dx=7<8`）被 `KeyMotion.turn_deg()` **静默
            #   丢弃**，而 `_Base.act()` 照打「执行: 对准大门：转 +2°」⇒ 连空转 30 拍 / 9 秒。
            #   修法两条（都用**硬件量纲**，不是配置猜测）：
            #     ① 近距（|off| ≤ eff_dead）：连最小一步都会过冲得更远 ⇒ 直接放行 WALK；
            #        eff_dead = max(dead, min(70, ceil(0.5×最小单步屏上位移)+2))。
            #        ppd < 30 时它与 dead 相等（真机实测 20.4 → 30px 零放宽；b19 的 30px 死区不受影响）。
            #     ② 远距：若换算出的转角 `int(round(|deg|/deg_per_px)) < dead_zone_px`，
            #        抬到最小可执行角 `(dead_zone_px+0.1)×deg_per_px` ⇒ 1 拍落进 eff_dead。
            #   ⚠️ `dz_px/dpd ≤ 0`（离线桩不带这两个属性）⇒ 守卫不改变行为；
            #      `align_mode="legacy"` 或本开关 False ⇒ 旧算法一个字节都不变。
            eff_dead = dead
            min_step_deg = 0.0
            dz_px = 0.0
            dpd = 0.0
            if (str(c.get("align_mode", "px")).lower() != "legacy"
                    and bool(c.get("align_deadband_guard_enabled", True))):
                try:
                    mo = getattr(ctx, "motion", None)
                    dz_px = float(getattr(mo, "dead_zone_px", 0) or 0)
                    dpd = float(getattr(mo, "deg_per_px", 0.0) or 0.0)
                except (TypeError, ValueError):
                    # 离线桩（如 `ctx.motion=Mock()`）没设这两个真数值 → 守卫不生效。
                    dz_px, dpd = 0.0, 0.0
                if dz_px > 0.0 and dpd > 0.0:
                    import math as _math
                    min_step_deg = (dz_px + 0.1) * dpd
                    # 有效死区按**物理最小位移**（整 `dead_zone_px`）算：`+0.1` 只是
                    # 把抬升角向上取整到 ≥dz 的数值保险，不应把对准死区也放宽 1px
                    # （按 (dz+0.1) 算，ppd=35 会得到 36 而不是规格里的 35）。
                    min_step_px = dz_px * dpd * px_per_deg
                    eff_dead = max(dead, min(70, int(_math.ceil(0.5 * min_step_px)) + 2))
            if abs(off) <= eff_dead:
                self._phase = self.WALK
                # ★ b54b：`now` 是拍首时间，等稳/抓帧可能已过去数秒；WALK 计时必须在
                #   真正按下 W 的那一刻起算（`_drive_walk`/`_hold_walk` 里置位），否则
                #   下一拍一发 W 就被判 `walk_sec` 超时 → 同拍「停步」。
                self._walk_t0 = 0.0
                self._last_cmd = None
                self._ppd_prev_deg = None       # 走路会改 off ⇒ 清掉待收样本
                self._ppd_prev_box = None       # ★ b26：同生命周期清掉裁边过滤样本
                self._ppd_prev_area = None
                self._lost_mono_t0 = 0.0        # ★ b24：新一段走路，蓝带计时从头
                # ★ 2026-12-07 b32 P0-2：进 WALK 清掉对准遗留（下一段 SEEK 回 +35° 默认）。
                self._seek_dir = 1.0
                self._last_align_deg = 0.0
                self._align_lost_streak = 0
                self._turn_no_effect_ticks = 0      # ★ b37 P0-3：进 WALK 清零变化计数
                self._last_turn_off = None
                self._reset_walk_commit()       # ★ b38：新一段 WALK，单向锁从头
                # ★ 2026-12-06（b26）P0-3b：ALIGN 已找到门并切 WALK ⇒ 重置 SEEK 步数。
                #   旧逻辑 `_steps` 跨轮累计（前 3 次已耗满 11/11），第 4 次闪丢 1 帧回
                #   SEEK 就"0 步秒退"。总耗时仍由 `max_sec`/`verify_max_rounds` 封顶。
                if bool(c.get("reset_seek_steps_on_walk_enabled", True)):
                    self._steps = 0
                self._note(ctx, "准心已对上大门（偏差 %+dpx ≤ %dpx）→ 按 W 直走"
                           % (off, eff_dead))
                return None
            self._align_ticks += 1
            if self._align_ticks > int(c.get("align_max_ticks", 40)):
                self._phase = self.WALK
                self._walk_t0 = 0.0      # ★ b54b：按下 W 时才起算（同 `eff_dead` 分支）
                self._last_cmd = None
                self._ppd_prev_deg = None
                self._ppd_prev_box = None       # ★ b26：同生命周期清掉裁边过滤样本
                self._ppd_prev_area = None
                self._lost_mono_t0 = 0.0        # ★ b24：新一段走路，蓝带计时从头
                # ★ 2026-12-07 b32 P0-2：`align_max_ticks` 兜底进 WALK 同样清对准遗留。
                self._seek_dir = 1.0
                self._last_align_deg = 0.0
                self._align_lost_streak = 0
                self._turn_no_effect_ticks = 0      # ★ b37 P0-3：兜底进 WALK 同样清
                self._last_turn_off = None
                self._reset_walk_commit()       # ★ b38：兜底进 WALK 同样从头
                # ★ 2026-12-06（b26）P0-3b：`align_max_ticks` 兜底进 WALK 同样要清步数
                #   （否则兜底边也会把 SEEK 额度带进下一次重扫，复现"0 步秒退"）。
                if bool(c.get("reset_seek_steps_on_walk_enabled", True)):
                    self._steps = 0
                self._note(ctx, "对准 %d 拍仍未收敛（偏差 %+dpx）→ 先走，边走边修"
                           % (self._align_ticks, off))
                return None
            # 符号：`motion.turn` 正 = 右转（顺时针）→ 画面里的东西**往左**移。
            #       门在准心右边（off>0）→ 右转 → 门左移靠向准心 ⇒ 转角符号同 off。✔
            # ★★★ 2026-12-07 b37 P0-3（D006 可回退）：**转向零变化守卫** ★★★
            #   事故（`journal_20261207_221931.log` 22:50:14–18）：连续 5 拍发 -9°，
            #   偏差 -438/-439/-439/-440/-427 纹丝不动 —— 转向被吞/延迟时画面本来就
            #   不动，`_settle_align` 误判"稳定"后用同一读数再发同角指令。
            #   现在：settle 首末读数零变化 ⇒ 计一拍；下一拍按指数增益放大转角
            #   （仍受 `align_max_step_deg` 封顶）；连续 `align_zero_change_max_ticks`
            #   拍仍零变化 ⇒ 回 SEEK 换向重扫（绝不直接交还 Explore，避免丢失出门路径）。
            guard_on = bool(c.get("align_zero_change_guard_enabled", True))
            gain = float(c.get("align_gain", 1.0))
            if guard_on and self._turn_no_effect_ticks > 0:
                max_zero = int(c.get("align_zero_change_max_ticks", 3) or 0)
                if max_zero > 0 and self._turn_no_effect_ticks >= max_zero:
                    ctx.log("[对准大门] 转向通道疑似失效（连续 %d 拍零变化）→ 回 SEEK 换向重扫"
                            % self._turn_no_effect_ticks)
                    # `_align_lost` 的宽限只针对"门不见了"；这里门仍在视野，强制直接进 SEEK。
                    self._align_lost_streak = max(
                        self._align_lost_streak,
                        int(c.get("align_lost_grace_ticks", 2) or 0))
                    return self._align_lost(ctx, c)
                gain_mult = float(c.get("align_zero_change_gain", 1.6) or 1.0) ** \
                    int(self._turn_no_effect_ticks)
                ctx.log("[对准大门] 转向疑似未生效（连续 %d 拍零变化）→ 增益 ×%.1f"
                        % (self._turn_no_effect_ticks, gain_mult))
                gain *= gain_mult
            _is_legacy = str(c.get("align_mode", "px")).lower() == "legacy"
            if _is_legacy:
                deg_raw = off * float(getattr(ctx.motion, "deg_per_px", 0.092))
                # D006：legacy 分支必须保持旧行为（旧配置上限 30°），
                # 不能被 b38 的 15° 近距防过冲上限改变。
                _lim_cmd = 30.0
            else:
                deg_raw = (off / px_per_deg) * gain
                _lim_cmd = lim
            deg = max(-_lim_cmd, min(_lim_cmd, deg_raw))
            # ★ b24 P0-1：抬升"会被硬件死区静默丢弃"的转角（只在守卫生效时）。
            #   保证 `KeyMotion.turn_deg()` 绝不静默丢包：1 拍即落入 ±eff_dead。
            if (min_step_deg > 0.0 and deg != 0.0
                    and int(round(abs(deg) / dpd)) < dz_px):
                import math as _math
                deg = _math.copysign(min(_lim_cmd, min_step_deg), deg)
            with _relative_mouse(ctx, "enter_align"):
                sent = self.act(ctx, "对准大门：转 %+.0f°（偏差 %+dpx%s）"
                                % (deg, off, "" if str(c.get("align_mode", "px")).lower() != "legacy"
                                   else "·legacy"),
                                READY["motion"], ctx.motion.turn_deg, deg)
            # ★ 2026-12-07 b32 P0-2：记下最近一条真正发出的 ALIGN 转角 —— 丢门时
            #   SEEK 按它的符号继续转（-30° → -35°），绝不反手 +35° ping-pong。
            if sent:
                self._last_align_deg = float(deg)
                # ★ b37 P0-3 加固：记下这条命令发出时的 off（settle 零变化判据的基准）。
                self._last_turn_off = float(off)
                # ★ b46 P0-2：记下「发令时的 off/deg」，下一拍用它判「越转越远」。
                self._b46_prev_off = float(off)
                self._b46_prev_deg = float(deg)
            # ★ b19：记下"这条命令发出时的 off/deg"，下一拍稳定后算实测 px/°。
            if sent and str(c.get("align_mode", "px")).lower() != "legacy" \
                    and bool(c.get("align_auto_calib", True)):
                self._ppd_prev_off = float(off)
                self._ppd_prev_deg = float(deg)
                # ★ b26：同步记下本帧门外接框/面积（供下一次 `_update_ppd` 判裁边/突变）。
                self._ppd_prev_box = r.get("box") if isinstance(r, dict) else None
                self._ppd_prev_area = r.get("area") if isinstance(r, dict) else None
            # ★ 记下"刚发过转向"：下一拍**先等画面稳定**再读（修震荡，见 `_settle_align`）。
            #   ⚠️ 只在**真的发出去了**才置位（被闸拦下时不该白等）。
            self._just_turned = bool(sent)
            return None

        # ---- WALK：穿门。蓝带连续归 0 即"已进关卡" ----
        lost_need = int(c.get("lost_need", 2))
        off_px = None             # ★ 本拍的屏幕偏差 px（**只供日志**；不许把别的量冒充它）
        # ★★★ 2026-12-11 b38 P0（D006 可回退）：**已锁穿门 ⇒ 只走不追门**。
        #   锁定后连 PortalReader 都不再看：门外侧残留的蓝门（-245/-172）不再
        #   触发 `_servo_cmd` 反向修正，保持 W 到 `walk_commit_hold_sec` 结束，
        #   再由 `_finish_walk` 开图三态确认。
        if self._walk_commit:
            self._hold_walk(ctx)
            now = time.time()      # ★ b54b：按真实按下 W 的时刻计时，不用拍首旧时间
            if (self._walk_t0 > 0.0
                    and (now - self._walk_t0)
                    >= float(c.get("walk_commit_hold_sec", 0.9) or 0.0)):
                return self._finish_walk(ctx, c, why_lost=True, area=area)
            return None
        if not found:
            self._lost += 1
            if self._lost == 1:
                self._lost_mono_t0 = time.monotonic()   # ★ b24：记本段消失起点
                self._note(ctx, "大门已从视野消失（蓝带 %d < %d）→ 多半已穿过门，"
                           "再走 %d 拍确认" % (area, self._rd.min_area, lost_need))
            if self._lost >= lost_need:
                # ★ 2026-12-06（b24）P0-2b：**蓝带消失最小保持时间**。
                #   常驻 WGC 帧间隔 <5ms，`lost_need=2` 按帧数计只相当于 ~80ms
                #   （旧慢 WGC 约 1.2s）⇒ 角色还没跨过门框就停步开图确认。这里在
                #   判定消失后**仍保持 W 按住**、同一拍内轮询补等满 `lost_hold_sec`：
                #     · 中途蓝带重新出现（只是短暂抖动）⇒ 清 lost，按 found 分支继续走；
                #     · 满 hold 仍消失 ⇒ 本拍立刻 `_finish_walk`（不拖到下一拍）。
                #   `lost_hold_sec=0.0` ⇒ 旧行为（只按 lost_need 拍，D006）。
                hold_s = float(c.get("lost_hold_sec", 0.0) or 0.0)
                if hold_s > 0.0 and self._lost_mono_t0 > 0.0:
                    import math as _math
                    # 上限轮数防 mock/时钟异常导致死循环（0.12s 粒度 + 2 拍余量）。
                    max_rounds = max(1, int(_math.ceil(hold_s / 0.12)) + 2)
                    for _ in range(max_rounds):
                        rem = hold_s - (time.monotonic() - self._lost_mono_t0)
                        if rem <= 0.0:
                            break
                        time.sleep(min(0.12, rem))
                        if callable(getattr(ctx, "grab", None)):
                            try:
                                ctx.grab()
                            except Exception:          # noqa: BLE001
                                pass
                        cur = self._rd.read(getattr(ctx, "frame", None))
                        if cur.get("found"):
                            # ★ 2026-12-06（b26）P0-2：**极边缘侧光残片不算"门重现"**（D006）。
                            #   事故：角色走近门洞、蓝带归 0 进入 `lost_hold_sec` 轮询，
                            #   `PORTAL_ROI` 左边界 x1=300 扫到门侧残片（面积 7866~7902、
                            #   x=333、off=-614~-634px）⇒ 旧逻辑取消收口，紧接着
                            #   `abs(off)>walk_rebreak_off_px` 急刹停步、左转 -30° 追墙角蓝光。
                            #   极边缘蓝块不重置 `_lost`、不 `break`，继续等满 hold 后正常收口。
                            _edge_skip = False
                            if bool(c.get("lost_hold_ignore_edge_enabled", True)):
                                _brk_edge = float(c.get("walk_rebreak_off_px", 260.0) or 0.0)
                                _center = cur.get("center")
                                if _brk_edge > 0.0 and _center:
                                    try:
                                        _edge_skip = (abs(int(_center[0]) - self._cx)
                                                      > _brk_edge)
                                    except (TypeError, ValueError, IndexError):
                                        _edge_skip = False
                            if _edge_skip:
                                continue        # 继续走完 hold，随后进 `_finish_walk`
                            # 蓝带只是短暂抖动、大门重新出现 ⇒ 取消收口继续走。
                            self._lost = 0
                            self._lost_mono_t0 = 0.0
                            r = cur
                            found = True
                            area = int(cur["area"])
                            break
                if not found:
                    return self._finish_walk(ctx, c, why_lost=True, area=area)
                now = time.time()     # hold 等了真实时间 ⇒ 刷新本拍时间戳
        if not found:
            cmd, cmd_deg = 0.0, None
        else:
            self._lost = 0
            self._lost_mono_t0 = 0.0
            cmd, cmd_deg = 0.0, None
            off_px = int(r["center"][0]) - self._cx
            # ★★★ 2026-12-11 b38 P0：先判"是否已穿门"，再谈门偏急刹/伺服。
            #   反侧跳变或面积骤降 ⇒ 锁单向前进，绝不让 PortalReader 把方向拉回去。
            if self._maybe_begin_walk_commit(ctx, c, off_px, area, now):
                self._hold_walk(ctx)
                return None
            # ★★★ 2026-12-06（b19）：**门偏过大 → 停步回 ALIGN，不许继续擦过去**。
            #   本局实锤（`journal_20261206_102836.log` 10:30:14~18）：WALK 起步 +50px，
            #   随后 +146 / +267 / +482 —— 人从门左侧擦过、门滑出视野，地图确认仍在
            #   准备房间。旧逻辑仍按满 `walk_sec=3s` 直走，越走越偏。
            #   `walk_rebreak_off_px=0` ⇒ 关闭（D006 可回退）。
            brk = float(c.get("walk_rebreak_off_px", 260.0) or 0.0)
            if (brk > 0.0 and self._walk_t0 > 0
                    and (now - self._walk_t0) >= 0.45
                    and abs(off_px) > brk):
                self._stop_walk(ctx)
                self._phase = self.ALIGN
                self._align_ticks = 0
                self._last_cmd = None
                self._ppd_prev_deg = None
                self._ppd_prev_box = None      # ★ b26：重新对准 ⇒ 裁边过滤样本同清
                self._ppd_prev_area = None
                self._lost = 0
                self._lost_mono_t0 = 0.0      # ★ b24：重新对准 ⇒ 蓝带计时清零
                # ★ 2026-12-07 b32 P0-2：重新对准从干净状态起（清丢门宽限/方向跟随）。
                self._seek_dir = 1.0
                self._last_align_deg = 0.0
                self._align_lost_streak = 0
                self._turn_no_effect_ticks = 0      # ★ b37 P0-3：回 ALIGN 重新起算
                self._last_turn_off = None
                self._reset_walk_commit()           # ★ b38：回 ALIGN 清单向锁
                self._seek_rounds += 1              # ★ b37 P0-4：WALK 停步回 ALIGN 计一轮
                self._note(ctx, "门偏 %+dpx > %.0fpx（快走出画面）→ 停步重新对准"
                           % (off_px, brk))
                return None
            if c.get("walk_servo", True):
                cmd, cmd_deg = self._servo_cmd(ctx, c, r, now)

        # ★ 只在"修正量变了"时才发键：键盘是**有状态**的，W 按着就一直走，
        #   不需要每拍重发（也免得把 run.log 刷满）。见 core/motion.py::move。
        #   ⚠️ 两条量纲的"变了"口径不同，别混用：
        #     · 旧（`deg is None`）：比的是 [-1,1] 的 cmd；
        #     · 新（有 deg）：`_servo_cmd` 已经用 `walk_servo_every` 限频，它**说有**就该发。
        if cmd_deg is not None:
            changed = True
        elif self._lost > 0:
            changed = self._last_cmd is None
        else:
            changed = (self._last_cmd is None
                       or abs(cmd - float(self._last_cmd)) > 0.05)
        if changed:
            self._last_cmd = cmd
            self._drive_walk(ctx, cmd, cmd_deg, off_px=off_px)
        # ★ b54b：转向/发键可能阻塞数秒，必须用动作完成后的真实时间判走满。
        now = time.time()
        if self._walk_t0 > 0 and now - self._walk_t0 >= float(c.get("walk_sec", 3.0)):
            # ★★★ 2026-10-02 P0-1：**一轮走满不再无脑交还**（真机 v6 第 8 局的报废形态）。
            #   旧行为：门还在视野 ⇒ 直接 `return "Explore"` —— 而**一次独立确认都没做过**，
            #   于是"人还在准备房间"这件事没被任何判据拦下，`EntryNode` 接着开图读到
            #   `player=None` ⇒ 两连败 ⇒ 整局报废。
            #   现在：先开图确认一次（三态），再决定走还是交还。
            return self._finish_walk(ctx, c, why_lost=False, area=area)
        return None

    # ---------------- P0-1：WALK 的两个新相位 ----------------
    def _hold_walk(self, ctx):
        """穿门单向锁激活后：只保持 W，不做任何转向（b38）。"""
        if self._walk_commit_sent:
            return
        self._walk_commit_sent = True
        sent = self.act(ctx, "对准大门：已穿门保持直走", READY["motion"],
                        _motion(ctx).move, forward=1)
        # ★ b54b：以真实按下 W 的时刻起算（供 `walk_commit_hold_sec` 判走满）。
        if sent and self._walk_t0 <= 0.0:
            self._walk_t0 = time.time()

    def _stop_walk(self, ctx):
        """停步（松 W）：WALK 中止/回 ALIGN 前必须调用，否则 W 是有状态按键会继续走。"""
        try:
            self.act(ctx, "对准大门：停步", READY["motion"],
                     _motion(ctx).stop)
        except Exception:
            pass
        # ★ b54b：停步后允许再次 `_hold_walk` 重新按下 W（双确认复核会用到）。
        self._walk_commit_sent = False

    def _drive_walk(self, ctx, cmd, deg, off_px=None):
        """把 WALK 这一拍的动作发出去（**先转到位，再按住 W**）。

        · 新量纲（`deg is not None`）→ `act(..., turn_deg)` + `act(..., move)`；
        · 旧量纲（`deg is None`）→ 原样走 `_drive`（D006：一个字节都不变）。

        ⚠️ 为什么新量纲不能只调 `_drive(cmd)`：`_drive` 里是 `int(cmd*120)`，
        而 `cmd` 就是按 120 归一化出来的 ⇒ 只能表达"120 的整数倍"的拖动像素，
        **量纲本身就是错的**（见 `_servo_cmd` 的注释）。新路径必须走 `turn_deg`。
        ⚠️ 两条动作**都走 `act()`**（不绕开）—— 全项目"动作只有一个出口"的纪律
        （`READY` / 阶段配额 / strict 都要在那一处生效），绕开就等于给自己开了后门。
        ⚠️ `motion.move(forward=1)` 是**有状态**的：重复调用只会在键集合变化时发事件，
        所以"每拍发一次"不会刷键盘事件，也不会打断走路。
        ⚠️ **日志纪律**：`off_px` 是**门中心相对准心的屏幕像素偏差**（判据的原始量）。
        第一版这里错打成了 `cmd`（恒 0.0）⇒ 日志显示"门偏 +0px"而实际门偏了几十像素，
        属"假日志"，会把后来人带进沟里。**不许再用别的量冒充它。**
        """
        if deg is not None:
            with _relative_mouse(ctx, "enter_walk_servo"):
                sent = self.act(ctx, "对准大门：穿门微调 %+.1f°（门偏 %+dpx）"
                                % (deg, int(off_px or 0)),
                                READY["motion"], _motion(ctx).turn_deg, float(deg))
            if sent:
                self._last_servo_t = time.time()   # 只在这条命令**真发出去**后才计节流
            moved = self.act(ctx, "对准大门：穿门直走", READY["motion"],
                             _motion(ctx).move, forward=1)
            if moved and self._walk_t0 <= 0.0:
                self._walk_t0 = time.time()   # ★ b54b：真正按下 W 才开始计 walk_sec
            return moved
        moved = self.act(ctx, "对准大门：穿门直走" + ("（微调 %+.2f）" % cmd if cmd else ""),
                         READY["motion"], _drive, ctx, cmd, 1)
        if moved and self._walk_t0 <= 0.0:
            self._walk_t0 = time.time()
        return moved

    def _update_ppd(self, ctx, c, off, r=None):
        """用「上一条 ALIGN 转角 vs 本次门偏变化」实测本局 `px/°`（b19）。

        为什么要自标定（`journal_20261206_102836.log` 10:30:10~16）：
          配置按 35px/° 换算，可本局实测 **≈16.4px/°**：
            +8°  → off 264→133（Δ131；131/8=16.4）
            +4°  → off 133→83 （Δ50；12.5，含稳定噪声）
            +2°  → off 83→50  （Δ33；16.5）
          ⇒ ALIGN 每步只转到位所需角度的 **一半**，靠 4 拍慢慢蹭还能对上；
            可 WALK 贴着门时 off 从 +50 一路涨到 +482，WALK 伺服同样只转一半
            ⇒ 人从门的**左侧**擦过去、门滑出视野、地图确认仍在准备房间（本局实锤）。
          根因是「投影比例」不是常量（换 FOV/分辨率/灵敏度都会变），**不许写死**。
          这里只在方向正确（正转让 off 变小）且幅度可信时收样本，首个样本直接采用，
          之后 0.5/0.5 滑动；样本越界（8~60）一律丢弃。
        ⚠️ `align_auto_calib=False` 或 `align_mode="legacy"` ⇒ 一个字节都不改（D006）。
        """
        if str(c.get("align_mode", "px")).lower() == "legacy":
            self._ppd_prev_deg = None
            self._ppd_prev_off = None
            self._ppd_prev_box = None
            self._ppd_prev_area = None
            return
        if not bool(c.get("align_auto_calib", True)):
            self._ppd_prev_deg = None
            self._ppd_prev_off = None
            self._ppd_prev_box = None
            self._ppd_prev_area = None
            return
        prev_deg = self._ppd_prev_deg
        prev_off = self._ppd_prev_off
        prev_box = self._ppd_prev_box
        prev_area = self._ppd_prev_area
        self._ppd_prev_deg = None
        self._ppd_prev_off = None
        self._ppd_prev_box = None
        self._ppd_prev_area = None
        if prev_deg is None or prev_off is None:
            return
        # ★ 2026-12-06（b26）P0-1：**丢弃 ROI 裁边 / 面积突变的假标定样本**（D006 可回退）。
        #   事故：出生巨大蓝门右缘贴 `PORTAL_ROI` 右边界 x2=1700，前两拍 +8°/+6° 只移
        #   -42/-43px（<8.0 被丢弃），第三拍 +5° 解除裁切瞬间跳 -164px ⇒ `_ppd_est`
        #   毒化为 32.2 px/°（PC 实测 11~16）⇒ ALIGN/WALK 全按错比例换算。
        if bool(c.get("align_calib_filter_clipped_enabled", True)):
            roi = getattr(self._rd, "roi", None)
            if not (isinstance(roi, (list, tuple)) and len(roi) == 4):
                # ★ b50：回退值跟 `hud.PORTAL_ROI` 走（b50 左界=0；b53 右界=1920）。
                try:
                    from core import hud as _hud_roi
                    roi = tuple(_hud_roi.PORTAL_ROI)
                except Exception:                  # noqa: BLE001
                    roi = (0, 150, 1920, 900)
            cur_box = r.get("box") if isinstance(r, dict) else None
            cur_area = r.get("area") if isinstance(r, dict) else None
            for box in (prev_box, cur_box):
                if isinstance(box, (list, tuple)) and len(box) == 4:
                    bx, bw = float(box[0]), float(box[2])
                    if bx <= float(roi[0]) + 4.0 or bx + bw >= float(roi[2]) - 4.0:
                        return              # 外接框贴 ROI 左右边界 ⇒ 样本被裁过，丢
            try:
                pa, ca = float(prev_area), float(cur_area)
            except (TypeError, ValueError):
                pa, ca = 0.0, 0.0
            if pa > 0.0 and ca > 0.0 and max(pa, ca) / min(pa, ca) > 1.8:
                return                      # 面积突变（头部分裂/裁切）⇒ 位移不可信，丢
        pg = float(prev_deg)
        d_off = float(off) - float(prev_off)
        if abs(pg) < 2.0 or abs(d_off) < 6.0:
            return
        # 符号校验：正转（右转）→ 画面里的门左移 ⇒ off 变小 ⇒ d_off 与 pg 反号。
        if d_off * pg >= 0:
            return
        sample = abs(d_off) / abs(pg)
        if not (8.0 <= sample <= 60.0):
            return
        # ★★★ 2026-12-07 b37 P0-2（D006 可回退）：**跳变样本闸** ★★★
        #   事故（`journal_20261207_221931.log` 22:50:08~18）：+5° → Δoff=-221px
        #   （44.2px/°）、+4° → Δoff=-218px（54.5px/°）全通过旧闸，`_ppd_est` 被毒化
        #   到 **46–48**（22:50:08 自标定实测 18.3）⇒ 转角只剩 38%、eff_dead 放宽到 47px
        #   （22:50:12 日志「偏差 -25px ≤ 47px」反推 ppd≈47.1–48.2，互相印证）。
        #   三条闸（任一命中即丢）：
        #     ① 中心跨准心（prev_off 与 off 异号）= 检测跳变，不是转向效果；
        #     ② 单拍位移 > ratio×当前偏差本身 = 跳变（含首样本）；
        #     ③ 样本偏离已收敛估计 > ratio 倍（`_ppd_est is None` 的首个样本不受约束）。
        #   ⚠️ 必须放在既有 8~60 范围闸**之后**（旧范围语义不变）。
        if bool(c.get("align_calib_reject_jump_enabled", True)):
            _ratio = float(c.get("align_calib_jump_ratio", 2.0) or 0.0)
            if _ratio > 0.0:
                if float(prev_off) * float(off) < 0.0:
                    return
                if abs(d_off) > _ratio * max(abs(float(prev_off)), 1.0):
                    return
                if self._ppd_est is not None:
                    _est = float(self._ppd_est)
                    if sample > _est * _ratio or sample < _est / _ratio:
                        return
        est = self._ppd_est
        if est is None:
            self._ppd_est = sample
            try:
                ctx.log("[对准大门] 转向比例自标定：实测 %.1f px/°（配置 %.1f）"
                        % (sample, self._base_px_per_deg(ctx, c)))
            except Exception:
                pass
        else:
            self._ppd_est = 0.5 * float(est) + 0.5 * sample

    def _servo_cmd(self, ctx, c, r, now):
        """算 WALK 的修正量，返回 `(cmd[-1,1], deg|None)`。

        ★★★ 2026-10-02 P0-1：**量纲修正**（与 ALIGN 同型 bug，此前只修了 ALIGN）。

        旧式（`walk_servo_mode="legacy"`）：
            `cmd = off / TURN_PX_PER_CMD(120)`，而 `_drive` 又把它乘回 120
            ⇒ 等价于 `motion.turn(off)` —— **把「屏幕像素偏差」当「拖动像素」**。
            真实关系：屏幕 `px_per_deg`=35 ｜ 拖动 `deg_per_px`=0.092
            ⇒ 拖动 1px 的视角效果 = 屏幕 3.22px ⇒ **旧式过冲 3.22 倍** ⇒ 振荡。
            真机证据（`logs/run_viewfix6.log` 21:45:44~46）：3.2s 发 10 条微调，
            值在 **-1.00/+1.00 满幅来回**，而门的面积 16813→16017 **几乎不变**（零位移）。

        新式（`"px"`，默认）：`deg = off / px_per_deg × gain` ⇒ 再由 `turn_deg` 换算拖动量。
        ⚠️ 返 `deg` 而不是 `cmd`：`_drive` 那条路**只能**表达 [-1,1]×120px，量纲是错的，
        所以新路径必须走 `motion.turn_deg`（同 ALIGN 段，那里已经修好并有回归钉着）。
        """
        off = int(r["center"][0]) - self._cx
        if str(c.get("walk_servo_mode", "px")).lower() == "legacy":
            lim_px = float(config.TURN_PX_PER_CMD) or 120.0
            return max(-1.0, min(1.0, off / lim_px)), None
        # ★ 节流：一次转向要阻塞 ~0.25s，主循环 40ms ⇒ 每拍都发时反馈读的是旧帧
        #   （真机 y 就是"命令间隔≈0.29s"）⇒ 按 `walk_servo_every` 限频。
        every = float(c.get("walk_servo_every", 0.0) or 0.0)
        if every > 0 and self._last_servo_t > 0 and (now - self._last_servo_t) < every:
            return 0.0, None
        px_per_deg = self._base_px_per_deg(ctx, c)
        # ★ b19：与 ALIGN 共用本局实测比例（没量到才用配置值）。
        if bool(c.get("align_auto_calib", True)) and self._ppd_est:
            px_per_deg = float(self._ppd_est)
        gain = float(c.get("walk_gain", 1.0))
        deg = (off / px_per_deg) * gain
        # 复用 ALIGN 的单步上限：别一下拖过半个屏幕
        lim = float(c.get("align_max_step_deg", 30.0))
        deg = max(-lim, min(lim, deg))
        # ★ 死区：`motion.turn` 自己在 `|dx| < dead_zone_px`（拖动像素）时**静默返回 False**。
        #   换算到度：dead_zone_px × deg_per_px（8 × 0.092 ≈ 0.74°）。
        #   不设这条的话，日志会打出一堆"微调 +0.3°"而实际什么都没发生（假日志）。
        dz_px = float(getattr(getattr(ctx, "motion", None), "dead_zone_px", 8) or 0)
        dpd = float(getattr(getattr(ctx, "motion", None), "deg_per_px", 0.092) or 0.092)
        if abs(deg) <= dz_px * dpd:
            return 0.0, None
        return 0.0, deg

    # --------------------------------------------------------------- b46
    def _prep_diag(self, ctx, c, r):
        """★ b46 P0-3：准备房对准诊断落盘（默认关 ⇒ 逐字节旧行为）。

        每拍存一帧 JPG + `PortalReader` 原始读数，专供真机排查「越转越远」。
        `live_snaps` 只在 `GlobalRoute` 里写，准备房**一张现场帧都没有**，
        没有帧就只能靠日志猜。**绝不抛异常、绝不阻塞主循环**（写盘失败静默返回）。
        """
        if not bool(c.get("prep_diag_enabled", False)):
            return False
        try:
            import json
            import os

            import cv2
            frame = getattr(ctx, "frame", None)
            if frame is None or not hasattr(frame, "shape"):
                return False
            n = int(getattr(self, "_prep_diag_n", 0)) + 1
            if n > int(c.get("prep_diag_max_files", 160) or 160):
                return False
            d = str(c.get("prep_diag_dir") or "").strip() or os.path.join("logs", "prep_diag")
            if not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            if not getattr(self, "_prep_diag_logged", False):
                self._prep_diag_logged = True
                try:
                    ctx.log("[对准大门] b46 诊断落盘目录 → %s" % os.path.abspath(d))
                except Exception:                      # noqa: BLE001
                    pass
            self._prep_diag_n = n
            ts = time.strftime("%H%M%S")
            base = "%s_%03d_%s" % (ts, n, str(self._phase or "na"))
            ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok:
                with open(os.path.join(d, base + ".jpg"), "wb") as fh:
                    fh.write(buf.tobytes())
            meta = {
                "t": ts, "phase": str(self._phase or ""),
                "found": bool(r.get("found")), "center": r.get("center"),
                "box": r.get("box"), "area": int(r.get("area") or 0),
                "n": int(r.get("n") or 0), "cx": int(getattr(self, "_cx", 0) or 0),
                "steps": int(getattr(self, "_steps", 0) or 0),
                "align_ticks": int(getattr(self, "_align_ticks", 0) or 0),
                "prev_deg": getattr(self, "_b46_prev_deg", None),
                "prev_off": getattr(self, "_b46_prev_off", None),
            }
            with open(os.path.join(d, base + ".json"), "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False)
            return True
        except Exception:                              # noqa: BLE001
            return False

    def _enter_walk_b46(self, ctx, c, now):
        """★ b46：进 WALK。

        与既有 dead-zone / `align_max_ticks` 两个分支**同语义**，但**独立成方法**
        —— 刻意不去动那两个旧分支（D006：旧路径一个字节都不变）。
        """
        self._phase = self.WALK
        self._walk_t0 = 0.0      # ★ b54b：按下 W 时才起算（`now` 可能已过期数秒）
        self._last_cmd = None
        self._ppd_prev_deg = None
        self._ppd_prev_box = None
        self._ppd_prev_area = None
        self._lost_mono_t0 = 0.0
        self._seek_dir = 1.0
        self._last_align_deg = 0.0
        self._align_lost_streak = 0
        self._turn_no_effect_ticks = 0
        self._last_turn_off = None
        self._b46_prev_deg = None
        self._b46_prev_off = None
        self._reset_walk_commit()
        if bool(c.get("reset_seek_steps_on_walk_enabled", True)):
            self._steps = 0

    def _finish_walk(self, ctx, c, why_lost, area):
        """WALK 的唯一收口：**先独立确认，再决定去留**。返回下一个状态名或 None。

        ★★★ 2026-10-02 P0-1 的**主体**。三条输入，三条出边：

        | 触发 | 确认结果 | 动作 |
        |---|---|---|
        | 蓝带连续归 0（`why_lost`） | True / None | 交还 `Explore`（旧行为） |
        | 蓝带连续归 0 | False（还在房间） | 回 `SEEK` 重来，最多 `verify_max_rounds` 轮 |
        | 一轮走满（门还在视野） | **True** | 交还 `Explore`（**新：兜底边也能成功**） |
        | 一轮走满 | False（还在房间） | **再走一轮**，最多 `walk_extend_max` 轮 |
        | 一轮走满 | None（读不出） | 交还 `Explore`（旧行为，不伪报） |

        ⚠️ 为什么"读不出"要交还而不是继续走：`confirm_player` 读不出有三种原因
        （开图失败 / 视图不是「我的位置」/ 闸读不到），**都无法区分**"已出门"与"还在房间"。
        继续盲走的代价是"在准备房间里绕圈"（历史实锤：寻路扫描 88 次 / 前进 0 次 / 产出 0），
        比"交还 Explore 让上游重判"更糟。⇒ **宁可交还，不可盲走**。
        """
        # ★ 2026-12-06（b24）P0-2c：**开图确认 / 回 SEEK / 交还 Explore 前先松 W**。
        #   事故（`journal_20261206_144543.log`）：穿门后按住 W 进本函数调
        #   `confirm_player()`（开图期间不许移动/转向），确认失败回 SEEK 时也全程不松手
        #   ⇒ 角色一边按着 W 撞墙前冲、一边被 SEEK/ALIGN 对准大门，彻底跑偏
        #   （`config.py` 注释早已写明开图前应松手，却漏实现）。
        #   `stop_walk_before_confirm_enabled=False` ⇒ 逐字节旧行为（D006）。
        if bool(c.get("stop_walk_before_confirm_enabled", True)):
            self._stop_walk(ctx)
            self._last_cmd = None
            self._last_servo_t = 0.0
            self._lost_mono_t0 = 0.0
        ok = None
        if bool(c.get("verify_player", True)) and \
                (why_lost or bool(c.get("verify_on_walk_timeout", True))):
            try:
                from core import nav as _navmod
                ctx.log("[对准大门] 先开图确认一次是否真的出了准备房间…")
                ok = _navmod.confirm_player(ctx, self.act, log=ctx.log)
            except Exception as e:
                ctx.log("[对准大门] 出房间确认异常（不下结论）：%r" % (e,))
                ok = None
            # ★ 确认期间图是开着的（`confirm_player` 自己关图），而**开图时不许发移动/转向**
            #   （用户明令）⇒ 强制下一拍重发一次前进键，别以为"W 还按着"。
            self._last_cmd = None
            self._last_servo_t = 0.0

        # ★ 2026-12-07 b37 P0-5：出房间确认**明确证伪**（开图无玩家标记）⇒ 记下
        #   "准备房间指纹"时刻，供 Explore 的「开局直走 / 切 FollowLine」闸立即生效
        #   （否则 Explore 自己的定期探图要 15s 后才第一次看到）。开关关闭时该字段
        #   无人读取，行为逐字节不变。
        if ok is False and bool((getattr(config, "EXPLORE", {}) or {}).get(
                "explore_block_walk_in_prep_enabled", True)):
            try:
                ctx._prep_room_seen_at = time.monotonic()
            except Exception:                      # noqa: BLE001
                pass

        if ok is True:
            # ★ 2026-12-05 夜（b17）：**交接双确认**（默认开）。
            #   23:09 局只用了 10 秒就交棒，相机还残留 −19°；单帧"读到玩家标记"
            #   不足以证明"已离开门口且可控"。⇒ 连续两次独立开图都读到标记才交还，
            #   中间再走一段（多离开门口一点）。`handoff_double_confirm=False`
            #   ⇒ 逐字节旧行为（D006）。
            _need = 2 if bool(c.get("handoff_double_confirm", True)) else 1
            self._handoff_ok = int(getattr(self, "_handoff_ok", 0)) + 1
            if self._handoff_ok < _need:
                self._note(ctx, "读到玩家标记（第 %d/%d 次）→ 再走一拍复核后交还"
                           % (self._handoff_ok, _need))
                self._last_cmd = None
                self._last_servo_t = 0.0
                return None
            self._note(ctx, "✔ 已确认出了准备房间（开图读到玩家标记 ×%d）→ 交还 Explore"
                       % self._handoff_ok)
            self._turn_no_effect_ticks = 0
            return "Explore"

        if ok is False:
            self._reset_walk_commit()       # ★ b38：证伪回 SEEK / 再走一轮都从头计
            if why_lost:
                # 旧路径：蓝带归 0 却被证伪 ⇒ 回 SEEK 重新对准大门（有界）
                self._walk_rounds += 1
                max_r = int(c.get("verify_max_rounds", 3))
                if self._walk_rounds < max_r:
                    # ★ b37 P0-4：蓝带归 0 被证伪 ⇒ 回 SEEK 重新对准 = 完成一轮。
                    self._seek_rounds += 1
                    self._note(ctx, "⚠️ 蓝带归 0 但**地图上没有玩家标记** ⇒ 还在准备房间里！"
                               "→ 回 SEEK 重新对准大门（第 %d/%d 轮）"
                               % (self._walk_rounds, max_r))
                    self._phase = self.SEEK
                    self._steps = 0
                    self._lost = 0
                    self._lost_mono_t0 = 0.0      # ★ b24：回 SEEK ⇒ 蓝带计时清零
                    self._align_ticks = 0
                    return None
                self._note(ctx, "⚠️ 走了 %d 轮仍确认不了已出房间 → 交还 Explore（别再耗在门口）"
                           % self._walk_rounds)
                self._turn_no_effect_ticks = 0
                return "Explore"
            # 新路径：一轮走满 + 确认"还在房间" ⇒ **再走一轮**（v6 的报废形态就是死在这）
            self._walk_extend += 1
            max_e = int(c.get("walk_extend_max", 0))
            if self._walk_extend <= max_e:
                self._note(ctx, "⚠️ 走了 %.1fs 但**地图上仍没有玩家标记** ⇒ 还在准备房间里，"
                           "门没进去 → **继续往前走一轮**（第 %d/%d 轮）"
                           % (float(c.get("walk_sec", 3.0)), self._walk_extend, max_e))
                # ★ b54b：重走一轮也等下一拍真正按下 W 时再起算（确认开图耗时不算走路）。
                self._walk_t0 = 0.0
                self._lost_mono_t0 = 0.0      # ★ b24：重走一轮 ⇒ 蓝带计时清零
                self._last_cmd = None
                return None
            self._note(ctx, "⚠️ 走了 %d 轮仍确认不了已出房间 → 交还 Explore（别再耗在门口）"
                       % (self._walk_extend + 1))
            self._turn_no_effect_ticks = 0
            return "Explore"

        # ok is None —— 读不出
        if why_lost:
            self._note(ctx, "已穿过大门、进了关卡（蓝带连续 %d 拍归 0%s）→ 交还 Explore"
                       % (self._lost, "（⚠️ 出房间确认读不出，按旧逻辑走）"))
            self._turn_no_effect_ticks = 0
            return "Explore"
        self._note(ctx, "已直走 %.1fs（门仍在视野，面积 %d；⚠️ 出房间确认读不出）"
                   "→ 交还 Explore 重判" % (self._drive_sec(ctx, c), area))
        self._turn_no_effect_ticks = 0
        return "Explore"

    def _drive_sec(self, ctx, c):
        """本轮已经走了多少秒（仅为日志，`_walk_t0<=0` 时退化为配置值）。"""
        if self._walk_t0 > 0:
            return max(0.0, time.time() - self._walk_t0)
        return float(c.get("walk_sec", 3.0))


# ---------------------------------------------------------------- 探索
class Explore(_Base):
    """探索主循环。

    判据齐全（都是实测的）：
      · 背包价值 —— `BackpackReader`，实测序列 0→5000→15000→32000→47000 ✅
      · 指引线   —— `trace_guide_line` gold/blue 双判据 ✅
      · 雷达怪物 —— `RadarReader` 紫色标记，含方位/远近 ✅
    动作层 `KeyMotion`（键盘移动 + 拖动转向）已落地并**真机验证**（2026-09-28，
    `tools/motion_probe.py` 五键全绿）→ `READY["motion"]=True`，**本状态会真的走动。**

    背包 OCR 慢（CPU 约 1.7s）→ 按 `CHECK_EVERY` 秒节流，不是每帧读。
    价值**单调不减**，所以多帧取 max 是比单帧更稳的估计。
    """

    name = "Explore"
    CHECK_EVERY = 5.0
    PREP_EVERY = 2.0            # 「准备倒计时」窄带 OCR 节流（兜底保险用，≈30ms/次）
    # 类级默认值：即使调用方漏了 enter() 也不会崩（enter 里会重置实例属性）
    _last_check = 0.0
    _last_prep = 0.0
    _prep_hold = False          # 顶部还读得到「准备」→ 整备房间，门没开 → 一步都不动
    _peak = None                # **本人背包价值**的峰值（产出判据，唯一来源）
    # ★ 2026-12-07 b31 P0-3（D006 可回退）：背包价值单帧 OCR 毛刺的挂起值（enter 复位）。
    _bag_spike_pending = None
    # ★ 2026-12-07 b37 P0-5（D006 可回退）：最近一次只读探图命中"准备房间指纹"的时刻
    #   （monotonic 秒；0 = 本局还没见过）。权威副本挂 `ctx._prep_room_seen_at`
    #   （`Prepare.enter` 跨局复位），实例上这份只做兜底/单测注入。
    _prep_room_seen_at = 0.0
    _prep_block_said = False
    # 顶部「探索目标 = 已提交/已放入（含队友）」的上一拍读数。
    # ⚠️ **只用于日志去重**，绝不参与产出判据（用户 2026-09-29 明确纠正，见 update 里的注释）。
    _last_goal = None
    # ⚠️ 「开局切武器」的闩已上移到 `_Base._weapon_armed`（两个状态都要用，见那里的注释）。
    # ★★ 2026-09-30：进本状态的时刻 —— 用于"开局先直走、别乱转"（用户 ground truth）。
    _enter_t = 0.0
    # ★★ 2026-09-30：**"开局直走"的计时起点**（`None` = 还没起算）。
    #   ⚠️ 刻意**不是 `enter()` 时刻**：真机实测 `enter()` 到"第一次真正决策"之间
    #      隔着几十秒初始化（OCR 引擎加载/开图/感知预热），按 enter 起算会让窗口**直接过期**
    #      （表现：新逻辑一次都没触发）。现在改为"第一次真的走到该分支"才起算。
    _initial_walk_t0 = None
    # ★ 撤离链记忆（`ctx.evacuating`）的日志去重（见 `_evac_step`）。
    #   类级默认 False = 保守（第一次真遇到"撤离中没信号"时**要**报一行）。
    _evac_said = False
    # ★★ 2026-10-20 深夜（Bug C）：规避停滞检测的状态（enter 复位，语义见规避分支）。
    _evade_t0 = None        # 本段规避的观察窗起点（None = 不在规避段）
    _evade_ref_r = None     # 观察窗起点时的 radius（窗首尾差 = 停滞判定量）
    # ★★ 2026-10-21（用户拍板）：**遇怪直接打**开关——类级默认 True（宽松取向，
    #   同 `_prep_hold` 的先例）；`enter()` 按 `config.FIGHT["on"]` 覆盖。
    fight_on = True
    # ★ 2026-12-02 220447：设置页 ESC / 血量回血 的节流与冷却记忆（enter 复位）。
    _last_settings = None
    _last_hp = None
    _last_heal_at = None

    def enter(self, ctx):
        super().enter(ctx)
        _begin_round(ctx, "explore")
        self._last_check = 0.0
        self._last_prep = 0.0
        # ⚠️ 初值取 **True**（保守）：`enter()` 时还没读数，先假定"门没开"，
        #    等第一次窄带 OCR 落地再放开 —— 否则从准备房间起跑的第一拍就会开始走。
        self._prep_hold = True
        self._peak = (getattr(ctx, "backpack_peak", None)
                      if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False)
                      else None)   # P4：切态回来时接住全局峰值，避免清零后重开图遮挡背包
        # ★ b31 P0-3：每次进 Explore 清空毛刺挂起值（防上一段残留误确认）。
        self._bag_spike_pending = None
        # ★ b37 P0-5：日志去重标记复位（指纹时刻本身**不**在这里清 —— 它属于本局）。
        self._prep_block_said = False
        self._last_goal = None     # 顶部已提交量的上拍读数（只用于日志去重）
        self._weapon_armed = False  # ★ 每局复位"切武器"闩（定义在 `_Base`）
        # ★ 通知嗅盒策略"进局了"（`min_enter_sec` 开局冷却的时间基准）。
        #   幂等：Explore ⇄ FollowLine 反复进出不会顺延冷却；回大厅时由 `Prepare` 复位。
        if (getattr(config, "SNIFF", {}) or {}).get("enabled", False):
            try:
                from core import sniff as _sn
                _sn.policy(log=getattr(ctx, "log", None)).enter_raid()
            except Exception:
                pass
        # ★ 寻路子状态全部归零 —— 否则从 FollowLine/Loot 打回来时会带着上一段的
        #   残留 tick/mode，第一次 `_stuck_check` 可能立刻误判卡住。
        self._search_tick = 0
        self._search_turns = 0
        self._search_cycle = 0
        self._search_mode = 0
        self._ref_gray = None
        self._stuck_cd = 0
        self._stuck_streak = 0
        self._lock_said = False     # 「卡死记忆」日志去重（每次进入重新有机会报一次）
        self._map_exempt_said = False   # ★「地图开着⇒豁免」日志去重（同上，独立位）
        self._evac_said = False     # 「撤离链记忆」日志去重（同上）
        self._evade_t0 = None       # ★ 规避停滞检测状态复位（Bug C，2026-10-20 深夜）
        self._evade_ref_r = None
        # ★ 2026-12-02 220447：设置页 ESC / 血量回血 的节流与冷却记忆复位。
        self._last_settings = None
        self._last_hp = None
        self._last_heal_at = getattr(ctx, "_last_heal_at", None)
        # ★★ 2026-10-21（用户拍板）：**遇怪直接打**开关（每局从 config 读，
        #   测试可 patch config.FIGHT 控制行为；D006 = `FIGHT["on"]=False` 回规避）。
        self.fight_on = bool((getattr(config, "FIGHT", {}) or {}).get("on", True))
        # ★★ 2026-09-30：本状态进入时刻 —— "开局直走"（用户 ground truth）用它计时。
        #   ⚠️ 刻意**不在 enter 里重置成 0**，而是每次 enter 都刷新成"现在"：
        #     `Explore ⇄ FollowLine` 来回切时，每次回 Explore 都会重开这 6 秒直走窗口 ——
        #     这是**有意的**：用户说的是"**进建筑物**的路一路按 W 就能到"，
        #     而每次从跟线回来都意味着"刚被别的事打断过"，再直走一小段是安全的方向。
        #     （真机上表现为"走两步、看一眼、再走两步"—— 比"原地转圈 44 次"好得多。）
        self._enter_t = time.time()
        self._initial_walk_t0 = None    # ★ "开局直走"的计时起点：本状态里第一次真的决策时起算
        # ★★★ 2026-10-03（用户："角色在室外晃悠好几圈"）：**中途接管也要进楼** ★★★
        #   真因：`entry_node_requested` **只在 `LobbyWait._release()`（门开放行）置位**
        #   ⇒ **中途接管的局根本不经过它** ⇒ EntryNode 永不触发 ⇒ 角色一直在室外盲扫
        #   （`logs/_p16.stdout.log` 实锤：EntryNode **零动作**、Explore 盲扫 8 分钟、
        #    Loot 0 次、背包 0 —— 用户观察"在室外晃悠好几圈"完全属实）。
        #   ⚠️ 我先前的"大门门禁"没错（防出门），但**修的不是这个主问题**：
        #      门禁要求 `entry_node_done=True` 才拦门，而这里压根**没进过楼**。
        #   ⚠️⚠️ **必须放 `enter()`（做一次），不能放 `update` 开头**（selftest 两轮当场
        #     抓住）：放 update 开头会**抢占一切后续逻辑**（撤离/卡死自救/地图豁免）。
        #   ⚠️ 有界：只在"本局从没跑过 EntryNode"时补一次（`entry_node_ever_run`），
        #     失败后不再反复进节点（保持"不滞留"契约）。
        if request_entry_if_needed(
                ctx, (getattr(config, "ENTRY_NODE", {}) or {}).get("enabled", False)):
            if getattr(ctx, "log", None):
                ctx.log("[Explore] 尚未进楼确认（中途接管/没走 LobbyWait）→ **请求进楼**")

    def exit(self, ctx):
        # P4：离开 Explore 只做安全清零（WASD 全松 + 置位“下次重开图”），绝不发键。
        if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False):
            try:
                from core import global_route as _gr
                _gr.controller(cfg=getattr(config, "GLOBAL_ROUTE", None),
                               log=getattr(ctx, "log", None)).on_state_exit(ctx)
            except Exception:
                pass
        super().exit(ctx)

    # ---------------- ★ 2026-12-06（b21）P0-A：Explore 兜底确认进楼 ----------------
    def _try_recover_indoor_entry(self, ctx, now):
        """EntryNode 失败交还 Explore 后，若角色已**实际进楼** → 自动接管 GlobalRoute。

        11:53 局（`journal_20261206_115329.log`）：EntryNode 两连败交还 Explore 仅
        29 秒后，`Explore→Loot` 已按 F 开了大门、人真的进楼了，可
        `ctx.entry_node_done` 永远是 `False` ⇒ `GlobalRoute` 整局 **1 拍未启**，
        退回旧 Explore 盲走 10 分钟。

        触发（三选一；全部前置条件满足才动作）：
          · `gate_f`：Loot 按过 `kind="gate"` 的大门 F，且距那一拍 ≥
            `explore_indoor_recover_delay_sec`（给进楼加载留时间）；
          · `periodic`：未见门按 F 时，距上次只读探图 ≥
            `explore_indoor_recover_interval_sec`（首拍只"起表"、不探图）。

        判据（**严格双检 fail-closed**）：开图只读 → 地图闸 `found` + 本人玩家标记
        `player is not None` + 导航至出口按钮 `panel.found` + 室外地标锚
        `lm.found=False`，四条**同时**成立才置 `entry_node_done=True`；任何一条
        不成立就关图返回 False（绝不伪报进楼）。

        ⚠️ **有界**：`_explore_indoor_probes < explore_indoor_recover_max_probes`；
        ⚠️ **只在 EntryNode 已跑过并交还后**兜底（`entry_node_ever_run=True` 且
           没有 pending/requested），绝不抢跑正常 EntryNode；
        ⚠️ D006：`explore_indoor_recover_enabled=False` ⇒ **室内边**不存在（旧行为）；
           若 `explore_prep_reentry_enabled=True`，准备房间定期只读探图/重返仍可走。

        ★ 2026-12-06（b26）P0-4：同一入口新增**准备房间重返 `EnterGate`**边。
          · 只在 `trigger=="periodic"` 且探图明确命中准备房间指纹
            （`map=True, player=None, panel=False`）时触发；
          · 有界 `explore_prep_reentry_max` + 冷却 `explore_prep_reentry_cooldown_sec`
            （上次重返或上次 `EntryNode` 失败起算）+ 未达撤离阈值；
          · `Explore.update` 消费 `_explore_prep_reentry_pending` 同拍让位 `EnterGate`。
          · D006：`ENTER_GATE["explore_prep_reentry_enabled"]=False` ⇒ 整条边不存在。

        ★ 2026-12-06（b24）P0-3：同一入口新增**室外重拉 `EntryNode`**边。
          · `nav_player`：`NavBrain` 刚在地图上读到玩家标记（`ctx._nav_player_seen_at`
            前进），走**独立配额** `_explore_nav_player_probes < max(2, re_max+2)`，
            **不消耗** `_explore_indoor_probes`（准备房间耗尽也不阻断）；
          · `periodic`：b21 既有的定期只读探图；
          · 两者都必须探出**室外**（地图有 player 且非"panel 有 + 室外锚无"的室内形态），
            且未达撤离阈值、未超 `explore_outdoor_reentry_max`、距 `_entry_failed_at`
            已过 `explore_outdoor_reentry_cooldown_sec`，才置 `entry_node_requested=True`。
          · ⚠️ `gate_f` **绝不走**室外重拉（刚按完大门 F、进楼加载未完，拉回室外=误判）。
          · D006：`explore_outdoor_reentry_enabled=False` ⇒ 上述整条边不存在。
        """
        en_cfg = getattr(config, "ENTRY_NODE", {}) or {}
        gr_en = bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False))
        indoor_en = bool(en_cfg.get("explore_indoor_recover_enabled", False)) and gr_en
        # ★ 2026-12-06（b24）P0-3：室外有界重拉 EntryNode（独立开关，D006 可回退；不强依赖 GLOBAL_ROUTE）。
        outdoor_en = bool(en_cfg.get("explore_outdoor_reentry_enabled", False))
        # ★ 2026-12-06（b26）P0-4：**准备房间指纹 → 有界重返 `EnterGate`**（独立开关，
        #   D006 可回退；不要求 GLOBAL_ROUTE，也不与室内/室外两条边混用）。
        eg_cfg = getattr(config, "ENTER_GATE", {}) or {}
        prep_en = bool(eg_cfg.get("enabled", True)) and bool(
            eg_cfg.get("explore_prep_reentry_enabled", False))
        if not indoor_en and not outdoor_en and not prep_en:
            return False
        if not bool(en_cfg.get("enabled", False)):
            return False
        if bool(getattr(ctx, "entry_node_done", False)):
            return False
        if not bool(getattr(ctx, "entry_node_ever_run", False)):
            return False
        if (bool(getattr(ctx, "entry_node_requested", False))
                or bool(getattr(ctx, "entry_node_pending", False))):
            return False
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return False
        if getattr(ctx, "frame", None) is None or not callable(getattr(ctx, "grab", None)):
            return False
        max_p = int(en_cfg.get("explore_indoor_recover_max_probes", 6) or 0)
        indoor_budget_ok = (max_p > 0
                            and int(getattr(ctx, "_explore_indoor_probes", 0) or 0) < max_p)
        # ★ b24：`nav_player` 有**独立配额** —— 绝不能沿用已在准备房间耗尽的
        #   `_explore_indoor_probes`（那正是"室外迷路 8 分钟"的直接机制）。
        re_max = int(en_cfg.get("explore_outdoor_reentry_max", 2) or 0)
        nav_max = max(2, re_max + 2)
        nav_seen = float(getattr(ctx, "_nav_player_seen_at", 0.0) or 0.0)
        nav_last = float(getattr(ctx, "_last_nav_player_at", 0.0) or 0.0)
        has_nav_player = bool(outdoor_en and nav_seen > nav_last)
        nav_budget_ok = (int(getattr(ctx, "_explore_nav_player_probes", 0) or 0)
                         < nav_max)

        gate_f_at = float(getattr(ctx, "_explore_gate_f_at", 0.0) or 0.0)
        delay = float(en_cfg.get("explore_indoor_recover_delay_sec", 2.0) or 0.0)
        trigger = None
        if indoor_en and indoor_budget_ok and gate_f_at > 0.0:
            if (now - gate_f_at) >= delay:
                trigger = "gate_f"
            else:
                # 刚按完大门 F、`delay` 还没到 ⇒ 专心等进楼加载，不让 nav_player/periodic 抢跑。
                return False
        if trigger is None and has_nav_player and nav_budget_ok and gate_f_at <= 0.0:
            trigger = "nav_player"
        if trigger is None and (indoor_en or prep_en) and indoor_budget_ok and gate_f_at <= 0.0:
            last_p = float(getattr(ctx, "_explore_indoor_probe_at", 0.0) or 0.0)
            iv = float(en_cfg.get("explore_indoor_recover_interval_sec", 15.0) or 0.0)
            if iv > 0.0 and (now - last_p) >= iv:
                if last_p == 0.0:
                    # 刚从 EntryNode 失败出来：先"起表"，15s 后才第一次探图。
                    try:
                        ctx._explore_indoor_probe_at = now
                    except Exception:                  # noqa: BLE001
                        pass
                    return False
                trigger = "periodic"

        if trigger is None:
            return False

        # 先记账（有界），再开图；`gate_f` 用掉即清，防同一次 F 反复触发。
        # ★ b24：`nav_player` 走**独立账本**，绝不消耗 `_explore_indoor_probes`
        #   （b21 的计数断言与"准备房间耗尽"语义都不能被它污染）。
        try:
            if trigger == "nav_player":
                ctx._last_nav_player_at = nav_seen
                ctx._explore_nav_player_probes = int(
                    getattr(ctx, "_explore_nav_player_probes", 0) or 0) + 1
            else:
                ctx._explore_indoor_probes = int(
                    getattr(ctx, "_explore_indoor_probes", 0) or 0) + 1
                ctx._explore_indoor_probe_at = now
                if trigger == "gate_f":
                    ctx._explore_gate_f_at = 0.0
        except Exception:                              # noqa: BLE001
            return False

        from core import nav as _nav
        from core import hud as _hud
        from core.map_landmark import MapLandmarkReader

        # 离线单测注入点：`self._recover_readers`（dict）可替换三个读者；
        # 真机默认走生产类（与 `EntryNode` 的判据同源）。
        readers = getattr(self, "_recover_readers", None)
        if not isinstance(readers, dict):
            readers = {}
        map_reader = readers.get("map_reader") or _hud.MapReader()
        panel_reader = readers.get("panel_reader") or _hud.MapPanelReader()
        landmarks = readers.get("landmarks") or MapLandmarkReader(en_cfg)

        if not _nav.open_map(ctx, self.act, log=getattr(ctx, "log", None)):
            return False
        map_data, panel, lm = {}, {"found": False}, {"found": False}
        error = None
        try:
            ctx.grab()
            map_data = map_reader.read(ctx.frame) or {}
            panel = panel_reader.read(ctx.frame) or {}
            lm = landmarks.read(ctx.frame, map_data, pin=None) or {}
        except Exception as exc:                       # noqa: BLE001
            error = "%s: %s" % (type(exc).__name__, exc)
        # 无论读数是否异常，都先关图并重抓（不关图绝不判室内）。
        closed = False
        try:
            closed = bool(_nav.close_map(ctx, self.act, log=getattr(ctx, "log", None)))
        except Exception as exc:                       # noqa: BLE001
            if error is None:
                error = "close_map %s: %s" % (type(exc).__name__, exc)
        if not closed:
            if getattr(ctx, "log", None):
                ctx.log("[Explore] 兜底探图关图失败 → fail-closed（绝不凭开图读数判室内）")
            return False
        try:
            ctx.grab()
        except Exception:                              # noqa: BLE001
            return False
        if error is not None:
            if getattr(ctx, "log", None):
                ctx.log("[Explore] 兜底探图读数异常：%s → 不判室内" % error)
            return False

        # ★ 2026-12-07 b37 P0-5（D006 可回退）：**记录准备房间指纹**。
        #   `map=True + player=None + panel=False` = 还在准备房间（用户 ground truth：
        #   只有出了准备房间地图上才有黄色玩家标记）。供 `_prep_walk_block` 在
        #   「开局直走 / 切 FollowLine」前拦一拍，避免在准备房间里把人带离门口
        #   （`journal_20261207_221931.log` 22:50:30–36 的实锤：门面积 122306→6299）。
        if (bool(map_data.get("found"))
                and map_data.get("player") is None
                and not bool(panel.get("found"))):
            try:
                self._prep_room_seen_at = time.monotonic()
                ctx._prep_room_seen_at = self._prep_room_seen_at
            except Exception:                      # noqa: BLE001
                pass

        # ★ b24：`indoor_en` 为 False（只开了室外重拉）时，**绝不越权置**
        #   `entry_node_done=True` —— 室内/室外两条通路必须严格正交。
        indoor = (indoor_en
                  and bool(map_data.get("found"))
                  and map_data.get("player") is not None
                  and bool(panel.get("found"))
                  and not bool(lm.get("found")))
        if indoor:
            ctx.entry_node_done = True
            # 只有"按完大门 F"这条才像刚进楼、需要走红毯；定期兜底时人已在室内
            # 游走，不盲目再走 1.15s 红毯（交给 GlobalRoute 正常导航）。
            if trigger == "gate_f":
                ctx.entry_just_finished = True
            pol = _policy(ctx)
            pol.indoor = True
            if getattr(ctx, "log", None):
                ctx.log("[Explore] ✔ 兜底探图确认已在室内（触发=%s，player=有 "
                        "panel=True 室外锚=False）→ 置 entry_node_done=True 激活 GlobalRoute"
                        % trigger)
            return True
        # ★ 2026-12-06（b24）P0-3：**误出室外 → 有界重拉 EntryNode 进楼**。
        #   背景（`journal_20261206_144543.log`）：`EnterGate` 放弃时人还在准备房间，
        #   `EntryNode` 在准备房间 4s 耗尽 `MAX_FAIL=2` 后永久清请求；3 分钟后角色
        #   误沿蓝光出到室外，`NavBrain` 正常读到 `player`（宝箱图标 0、暖棕房间 0，
        #   地图读数正常），可 b21 兜底只认室内、6 次探图额度已在准备房间用光
        #   ⇒ 永不重启 `EntryNode`，室外迷路 8 分钟。
        #   只在 `trigger ∈ {nav_player, periodic}` 时做 —— **故意排除 `gate_f`**：
        #   刚按完大门 F、进楼加载还没完，这时候"拉回室外"就是新的误判。
        if outdoor_en and trigger in ("nav_player", "periodic"):
            re_cnt = int(getattr(ctx, "_entry_outdoor_reentry_count", 0) or 0)
            failed_at = float(getattr(ctx, "_entry_failed_at", 0.0) or 0.0)
            re_cd = float(en_cfg.get("explore_outdoor_reentry_cooldown_sec", 8.0) or 0.0)
            # "室外" = 地图读得出玩家标记，但**不是**"panel 有且室外锚无"的室内形态。
            outdoor_confirmed = (bool(map_data.get("found"))
                                 and map_data.get("player") is not None
                                 and (not bool(panel.get("found"))
                                      or bool(lm.get("found"))))
            below_peak = (self._peak is None
                          or self._peak < config.EXTRACT_VALUE_THRESHOLD)
            if (outdoor_confirmed and re_cnt < re_max
                    and (failed_at <= 0.0 or (now - failed_at) >= re_cd)
                    and below_peak):
                try:
                    ctx._entry_outdoor_reentry_count = re_cnt + 1
                    ctx.entry_node_controller = None
                    ctx.entry_node_requested = True
                    ctx.entry_node_pending = False
                except Exception:                      # noqa: BLE001
                    return False
                if getattr(ctx, "log", None):
                    ctx.log("[Explore] ✔ 兜底探图确认已在室外（触发=%s，player=有 "
                            "panel=%s 室外锚=%s）→ 重启 EntryNode 进楼（第 %d/%d 次）"
                            % (trigger, bool(panel.get("found")),
                               bool(lm.get("found")), re_cnt + 1, re_max))
                return False
        # ★ 2026-12-06（b26）P0-4：**准备房间指纹 → 有界重返 `EnterGate` 穿门**。
        #   事故：`journal_20261206_170910.log` 17:12:02~17:13:20 Explore 连续 6 次
        #   探出准备房间指纹（map=True player=None panel=False），但 b21 兜底只认室内、
        #   失败后没有任何路径回到 EnterGate ⇒ 整局 11 分半钟困在准备房间空转。
        #   只认 `trigger=="periodic"`：`gate_f` 刚按完大门 F（可能进楼加载中）、
        #   `nav_player` 已读到玩家标记，二者都**不是**准备房间形态，绝不抢跑。
        if prep_en and trigger == "periodic":
            prep_confirmed = (bool(map_data.get("found"))
                              and map_data.get("player") is None
                              and not bool(panel.get("found")))
            prep_max = int(eg_cfg.get("explore_prep_reentry_max", 2) or 0)
            prep_cnt = int(getattr(ctx, "_explore_prep_reentry_count", 0) or 0)
            prep_cd = float(eg_cfg.get("explore_prep_reentry_cooldown_sec", 12.0) or 0.0)
            last_prep_re = float(getattr(ctx, "_explore_prep_reentry_at", 0.0) or 0.0)
            failed_at = float(getattr(ctx, "_entry_failed_at", 0.0) or 0.0)
            below_peak = (self._peak is None
                          or self._peak < config.EXTRACT_VALUE_THRESHOLD)
            if (prep_confirmed and not bool(self._prep_hold) and below_peak
                    and prep_max > 0 and prep_cnt < prep_max
                    and (last_prep_re <= 0.0 or (now - last_prep_re) >= prep_cd)
                    and (failed_at <= 0.0 or (now - failed_at) >= prep_cd)):
                try:
                    ctx._explore_prep_reentry_count = prep_cnt + 1
                    ctx._explore_prep_reentry_at = now
                    ctx._explore_prep_reentry_pending = True
                    ctx.gate_pending = True
                    ctx.entry_node_controller = None
                    ctx.entry_node_requested = True
                    ctx.entry_node_pending = False
                except Exception:                  # noqa: BLE001
                    return False
                if getattr(ctx, "log", None):
                    ctx.log("[Explore] ✔ 兜底探图确认仍在准备房间（触发=%s，"
                            "map=True player=False panel=False）→ 重返 EnterGate "
                            "穿门（第 %d/%d 次）" % (trigger, prep_cnt + 1, prep_max))
                return False
        if getattr(ctx, "log", None):
            ctx.log("[Explore] 兜底探图未确认室内（触发=%s，map=%s player=%s "
                    "panel=%s 室外锚=%s）→ 保持 entry_node_done=False"
                    % (trigger, bool(map_data.get("found")),
                       map_data.get("player") is not None,
                       bool(panel.get("found")), bool(lm.get("found"))))
        return False

    # ------------------------------------------- b37 P0-5：准备房间禁直走闸
    def _prep_walk_block(self, ctx, now):
        """准备房间指纹新鲜期内，禁「开局直走 W」/切 `FollowLine`。

        返回 `"EnterGate"` = 已置位并同拍让位（走 b26 `explore_prep_reentry` 通道，
        计入其既有配额 `max` / 冷却 `cooldown_sec`）；`"HOLD"` = 配额/冷却不足，
        原地待命（绝不再退回直走/跟线）；`None` = 没命中指纹（或开关关闭）⇒ 旧行为。

        ⚠️ D006：`EXPLORE["explore_block_walk_in_prep_enabled"]=False` ⇒ 整闸不存在
           （逐字节旧行为）；b26 通道关闭时本闸也不拦（否则只会原地罚站）。
        """
        exp = getattr(config, "EXPLORE", {}) or {}
        if not bool(exp.get("explore_block_walk_in_prep_enabled", True)):
            return None
        eg_cfg = getattr(config, "ENTER_GATE", {}) or {}
        if not (bool(eg_cfg.get("enabled", True))
                and bool(eg_cfg.get("explore_prep_reentry_enabled", False))):
            return None
        if bool(getattr(ctx, "entry_node_done", False)):
            return None
        ts = getattr(ctx, "_prep_room_seen_at", None)
        if ts is None:
            ts = getattr(self, "_prep_room_seen_at", 0.0)
        try:
            ts = float(ts or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        ttl = float(exp.get("explore_block_walk_ttl_sec", 20.0) or 0.0)
        try:
            age = time.monotonic() - ts
        except Exception:                          # noqa: BLE001
            age = ttl + 1.0
        if ts <= 0.0 or ttl <= 0.0 or age > ttl:
            self._prep_block_said = False          # 指纹过期 ⇒ 允许下一次再报
            return None
        # 「准备」还在（门没开）/ 已到撤离阈值 ⇒ 不抢 b26 通道（各有各的闸）。
        if bool(self._prep_hold):
            return None
        if self._peak is not None and self._peak >= config.EXTRACT_VALUE_THRESHOLD:
            return None
        prep_max = int(eg_cfg.get("explore_prep_reentry_max", 2) or 0)
        prep_cnt = int(getattr(ctx, "_explore_prep_reentry_count", 0) or 0)
        prep_cd = float(eg_cfg.get("explore_prep_reentry_cooldown_sec", 12.0) or 0.0)
        last_re = float(getattr(ctx, "_explore_prep_reentry_at", 0.0) or 0.0)
        failed_at = float(getattr(ctx, "_entry_failed_at", 0.0) or 0.0)
        reason = ""
        if prep_max <= 0 or prep_cnt >= prep_max:
            reason = "quota"
        elif last_re > 0.0 and (now - last_re) < prep_cd:
            reason = "cooldown"
        elif failed_at > 0.0 and (now - failed_at) < prep_cd:
            reason = "cooldown"
        if reason:
            if not self._prep_block_said:
                self._prep_block_said = True
                if reason == "quota":
                    ctx.log("[Explore] 准备房间禁直走：重返 EnterGate 配额已尽 → "
                            "原地待命（不发 W）")
                else:
                    ctx.log("[Explore] 准备房间禁直走：重返 EnterGate 冷却中 → "
                            "原地待命（不发 W）")
            if getattr(ctx, "stall", None) is not None:
                try:
                    ctx.stall.reset()              # 刻意原地等 ⇒ 不许僵死看门狗抢动作
                except Exception:                  # noqa: BLE001
                    pass
            return "HOLD"
        try:
            ctx._explore_prep_reentry_count = prep_cnt + 1
            ctx._explore_prep_reentry_at = now
            # 本闸同拍直接返回 EnterGate ⇒ pending 置 False（防下一次 Explore 误消费）。
            ctx._explore_prep_reentry_pending = False
            ctx.gate_pending = True
            ctx.entry_node_controller = None
            ctx.entry_node_requested = True
            ctx.entry_node_pending = False
        except Exception:                          # noqa: BLE001
            return "HOLD"
        self._prep_block_said = False
        ctx.log("[Explore] 准备房间禁直走（%.0fs 内见准备房间指纹）→ 重返 EnterGate "
                "穿门（第 %d/%d 次）" % (age, prep_cnt + 1, prep_max))
        self.release(ctx)
        return "EnterGate"

    # ------------------------------------------- P4 交互相位：僵死看门狗接口
    def _stall_exempt_by_global_route(self, ctx):
        """P4 处于 Q/门交互相位时，旧画面僵死看门狗判据不成立 → 豁免。

        ★ 2026-11-28 真机（`logs/local_normal_route_20261128_002308.log`）：
          Q 扫描两次锁到「上锁的古董柜子」并收敛到 `+99px`/`-82px`、以及
          `DOOR_OPEN` 逼近门期间，画面本来就几乎不动（徽章高亮/开门动画），
          `Explore.update` 里 4.0s 帧差看门狗把正确动作打断成 L1/L2 强行转向。
          结论由控制器 `should_exempt_stall()` 按相位给出（D006 可回退）。

        ⚠️ 任何异常都返回 False（退回旧行为，绝不让豁免本身崩掉主循环）。
        """
        try:
            if not bool((getattr(config, "GLOBAL_ROUTE", {}) or {})
                        .get("enabled", False)):
                return False
            if not bool(getattr(ctx, "entry_node_done", False)):
                return False
            from core import global_route as _gr
            ctrl = _gr.controller(cfg=getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  log=getattr(ctx, "log", None))
            return bool(ctrl.should_exempt_stall())
        except Exception:                            # noqa: BLE001
            return False

    def _notify_global_route_camera_turned(self, ctx, reason="camera_turn"):
        """真实卡死自救（stall 看门狗）会转向 → 通知 P4 作废旧 WASD 向量。

        ★ 2026-11-28 缺陷 3：L1/L2/L3 的转向会改变 3D 镜头朝向，旧 `vec_w/vec_d`
          必须作废，否则撤离/续走沿用错轴（`wood_2` 切 `exit` 时真机实锤）。
        ⚠️ 异常静默忽略：通知失败不能影响自救链本身。
        """
        try:
            if not bool((getattr(config, "GLOBAL_ROUTE", {}) or {})
                        .get("enabled", False)):
                return
            if not bool(getattr(ctx, "entry_node_done", False)):
                return
            from core import global_route as _gr
            ctrl = _gr.controller(cfg=getattr(config, "GLOBAL_ROUTE", {}) or {},
                                  log=getattr(ctx, "log", None))
            ctrl.mark_camera_turned(reason)
        except Exception:                            # noqa: BLE001
            pass

    @staticmethod
    def _global_route_map_open(ctx):
        """P4 全览地图是否开着（开图期间画面被地图遮挡 → 血量检测必须跳过）。

        ★ 2026-12-02 220447：只在 `GLOBAL_ROUTE["enabled"]` 且已进楼确认时询问控制器；
          `map_open` 读不出/异常一律 False（退回检测，绝不因查询失败阻断探索）。
        """
        try:
            gr_cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
            if not bool(gr_cfg.get("enabled", False)):
                return False
            if not bool(getattr(ctx, "entry_node_done", False)):
                return False
            from core import global_route as _gr
            return bool(_gr.controller(cfg=gr_cfg,
                                       log=getattr(ctx, "log", None)).map_open)
        except Exception:                            # noqa: BLE001
            return False

    @staticmethod
    def _global_route_fight_pending(ctx):
        """P4 迎战锁是否生效（战斗期 HUD 被遮挡 → 跳冗余 OCR）。

        ★ 2026-12-06 b29 P0-3：与 `_global_route_map_open` 同口径 —— 只在
          `GLOBAL_ROUTE["enabled"]` 且已进楼确认时询问控制器；读不出/异常一律
          False（退回检测，绝不因查询失败阻断探索）。
        """
        try:
            gr_cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
            if not bool(gr_cfg.get("enabled", False)):
                return False
            if not bool(getattr(ctx, "entry_node_done", False)):
                return False
            from core import global_route as _gr
            return bool(getattr(
                _gr.controller(cfg=gr_cfg, log=getattr(ctx, "log", None)),
                "_fight_pending", False))
        except Exception:                            # noqa: BLE001
            return False

    @staticmethod
    def _global_route_exit_submit_wait(ctx):
        """P4 是否处于 `EXIT_SUBMIT_WAIT`（准备房间待提交，HUD 被准备房 UI 遮挡）。

        ★ 2026-12-07 b30 P0-2：与 `_global_route_map_open` 同口径 —— 只在
          `GLOBAL_ROUTE["enabled"]` 且已进楼确认时询问控制器；读不出/异常一律
          False（退回检测，绝不因查询失败阻断探索）。
        """
        try:
            gr_cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
            if not bool(gr_cfg.get("enabled", False)):
                return False
            if not bool(getattr(ctx, "entry_node_done", False)):
                return False
            from core import global_route as _gr
            return bool(getattr(
                _gr.controller(cfg=gr_cfg, log=getattr(ctx, "log", None)),
                "phase", None) == _gr.EXIT_SUBMIT_WAIT)
        except Exception:                            # noqa: BLE001
            return False

    def update(self, ctx):
        # ★★★ 2026-10-03（用户："角色在室外晃悠好几圈"）：**中途接管也要进楼** ★★★
        #   真因：`entry_node_requested` **只在 `LobbyWait._release()`（门开放行）置位**
        #   ⇒ **中途接管的局根本不经过它** ⇒ EntryNode 永不触发 ⇒ 角色一直在室外盲扫
        #   （`logs/_p16.stdout.log` 实锤：EntryNode **零动作**、Explore 盲扫 8 分钟，
        #    Loot 0 次、背包 0 —— 用户观察"在室外晃悠好几圈"完全属实）。
        #   ⚠️ 我先前做的"大门门禁"没错（防出门），但它**修的不是这个主问题**：
        #      门禁要求 `entry_node_done=True` 才拦门，而这里压根**没进过楼**。
        #   ⇒ 这里补：只要还没进楼确认就**请求进楼**（见 `request_entry_if_needed`，
        #     纯函数 + 有界：只在"本局从没跑过 EntryNode"时补一次）。
        #   ⚠️⚠️ **位置必须在 `enter()`，不能放 `update` 开头**（2026-10-03 selftest 两轮
        #     当场抓住）：放 update 开头会**抢占一切后续逻辑** ——
        #       ① 抢占撤离（达标该转 Extract 却转了 EntryNode，红 2 项）；
        #       ② 抢占卡死自救/地图豁免（红 4 项，日志里只剩"切武器/奔跑"）。
        #     ⇒ 正确做法是**进状态时做一次**（enter），下一拍 update 走完整逻辑。
        # 只承接本局从 LobbyWait 放行的首次入楼；状态切换不能重新导航。
        # ⚠️⚠️ **必须让位给撤离**（2026-10-03 selftest 当场抓住，5 项红）：
        #   达标（`_peak ≥ EXTRACT_VALUE_THRESHOLD`）该转 `Extract`，而本检查在
        #   update 开头、优先于撤离 ⇒ 不加排除就会把撤离**整条抢占**（r=EntryNode）。
        #   ⇒ **未达标**才允许进节点。要撤离了还进什么楼。
        if (getattr(config, "ENTRY_NODE", {}) or {}).get("enabled", False) \
                and getattr(ctx, "entry_node_requested", False) \
                and not getattr(ctx, "entry_node_done", False) \
                and (self._peak is None or self._peak < config.EXTRACT_VALUE_THRESHOLD):
            # ★★ 2026-09-30：切武器**必须在交节点之前**（原因见 `_Base._arm_weapon`）。
            #   正常路径下它已在 `EnterGate` 里做过（那里是第一处转向）；
            #   这里是兜底：`--from Explore` / `gate_pending` 丢失等"没走 EnterGate"
            #   的入口也从这条走一次。
            self._arm_weapon(ctx)
            # ★★ 2026-10-02（用户机制纠正）：**室外段切奔跑态**（按一次 shift 保持）。
            #   只在 EntryNode 起步时做（室外），一局一次（`ctx.run_armed` 防重按）。
            #   ⚠️ 顺带修认知：加页手记的奔跑是**状态切换**，不是"按住 shift"。
            self._arm_run(ctx)
            return "EntryNode"
        p = ctx.perceive()
        now = time.time()

        # ★★★ 2026-12-06（b25 · D006 可回退）：开全览地图跳过被遮挡的冗余 OCR ★★★
        #   事故（`journal_20261206_155415.log`，IVA 纯 CPU-ORT）：全览地图覆盖 HUD 期间
        #   `Explore.update()` 仍每 5s 读 `p.backpack_value`（CPU OCR 516ms，必返 None）
        #   与 `p.prep`（20ms，读被地图盖住的顶部准备栏）⇒ 纯浪费且挤占单步预算。
        #   只跳这两处；`pol.poll_pickup`（绿3.5 拾取面板）与 `settings_page`（误开设置页
        #   ESC 保护）100% 不跳，`_try_extract` 仍用既有 `_peak` 判撤离。
        #   D006：`GLOBAL_ROUTE["explore_skip_map_ocr_enabled"]=False` ⇒ 逐字节旧行为。
        skip_map_ocr = bool(
            (getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                "explore_skip_map_ocr_enabled", True)
            and self._global_route_map_open(ctx))
        # ★ 2026-12-06（b29 P0-3 · D006 可回退）：迎战锁期间同样跳过被遮挡的冗余 OCR。
        skip_fight_ocr = bool(
            (getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                "explore_skip_fight_ocr_enabled", True)
            and self._global_route_fight_pending(ctx))
        # ★ 2026-12-07 b30（P0-2 · D006 可回退）：准备房间（EXIT_SUBMIT_WAIT）同样
        #   跳过被遮挡的冗余 OCR（001354 局每拍 4~5 次全屏 OCR 7~9s 的元凶之一）。
        skip_exit_submit_ocr = bool(
            (getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                "explore_skip_exit_submit_ocr_enabled", True)
            and self._global_route_exit_submit_wait(ctx))
        skip_map_ocr = skip_map_ocr or skip_fight_ocr or skip_exit_submit_ocr

        # ---- ★ 2026-12-02 220447：误触「游戏设置页」→ 补按 ESC 退出（D006 可回退）----
        #   真机 220447 复盘：Explore 中偶发误开设置页（「退出战斗 / 退出游戏 / 脱离卡点」），
        #   角色被锁在设置页里空转。双锚识别后补按一次 ESC；`poll_sec` 节流防连发。
        #   D006：`SETTINGS["esc_on_detect"]=False` ⇒ 不识别、不按 ESC（旧行为）。
        scfg = getattr(config, "SETTINGS", {}) or {}
        if bool(scfg.get("esc_on_detect", False)):
            spoll = float(scfg.get("poll_sec", 2.0) or 0.0)
            if self._last_settings is None or (now - self._last_settings) >= spoll:
                self._last_settings = now
                sp = getattr(p, "settings_page", None)
                if isinstance(sp, dict) and sp.get("found") is True:
                    _raw_anc = sp.get("anchors")
                    anc = ("+".join(str(x) for x in _raw_anc)
                           if isinstance(_raw_anc, (list, tuple)) and _raw_anc else "设置页")
                    self.act(ctx, f"按ESC(退出设置页·{anc})", READY["settings_esc"],
                             ctx.inp.key_tap, "esc")
                    ctx.log(f"[Explore] 检测到游戏设置页（{anc}）→ 按 ESC 退出")
                    if getattr(ctx, "stall", None) is not None:
                        ctx.stall.reset()
                    return None

        # ★ 嗅盒（**自动开 + 开了就跑**）—— 每帧调，内部按 `config.SNIFF["poll"]` 节流。
        #   真要开嗅盒的那一拍会让出这一帧（`handled`），免得和移动/转向动作打架。
        if _sniff_tick(ctx, now, self.act):
            return None

        # ★★ 2026-09-29 用户 ground truth 的**兜底保险**：
        #   「在整备房间里得等倒计时结束再穿门，这样稳定一些；很多次在准备大厅
        #    直接卡死在房间角落」。正常路径已由 `LobbyWait` 把关（读到「准备」就不放行）；
        #   这里再兜一层 —— **万一从准备房间中途起跑**（`--from Explore` / 退出重进 /
        #   OCR 在 LobbyWait 那边全体失明被时间兜底放行），只要顶部还读得到「准备」，
        #   本状态就**一步都不动**（连寻路/跟线都不启动），把"卡死在角落"从根上掐掉。
        #   ⚠️ 节流 2s；读数异常按"门没开"处理（安全方向）。
        # ★ b25（D006）：开图且已不处于「准备」⇒ 顶部条被全览地图盖住，本拍不读
        #   `p.prep`。刻意不刷新 `_last_prep`：关图后下一拍立即补读，结论最多滞后一拍。
        prep_due = (now - self._last_prep >= self.PREP_EVERY
                    and not (skip_map_ocr and not self._prep_hold))
        if prep_due:
            self._last_prep = now
            pr = getattr(p, "prep", None) or {}
            try:
                hold = bool(pr.get("prep"))
            except Exception:
                hold = True
            if hold != self._prep_hold:             # 只在结论变化时打日志
                ctx.log("[Explore] 顶部%s读到「准备」→ %s"
                        % ("" if hold else "已不",
                           "**整备房间、门未开 → 原地等倒计时**（不做任何移动）"
                           if hold else "门已开 → 开始探索"))
            self._prep_hold = hold
            # ⚠️⚠️ 顶部那条「探索目标 x/15000」**不是我的产出** —— 用户 2026-09-29 当面纠正：
            #   「顶部的计数**只算已提交的数量**，或者是你把东西**放进箱子没提交也会计数**。
            #     多人模式下**队友揭示真相、提交完辞章也会涨**，你的判断标准是**背包**才对。」
            #   ⇒ 它是**队伍已提交/已放入**的量。**产出判据只用背包**（`p.backpack_value`，
            #     `hud.BackpackReader` → `config.BACKPACK_VALUE_BOX`）。
            #   我曾把它接进 `_peak`（"取 max 更保险"）—— **那是个真错**：队友的进度会
            #   冒充我的产出，背包还空着就触发撤离。已回退。
            #   这里仍然读它：同一条带子、零额外成本，但**只打日志**（能看出队伍提交到哪了）。
            gv = pr.get("cur")
            if isinstance(gv, int) and gv != self._last_goal:
                self._last_goal = gv
                ctx.log("[Explore] 顶部「探索目标」（= **已提交/已放入·含队友**，非本人产出）"
                        " %d/%s" % (gv, pr.get("tot")
                                    if pr.get("tot") is not None else "?"))
        if self._prep_hold:
            # ⚠️ 这里是在**刻意原地等倒计时**（画面当然不动）→ 必须把僵死看门狗的
            #    窗口清掉，否则一进 Explore 就会被误判成"卡死"而开始自救乱走。
            if getattr(ctx, "stall", None) is not None:
                ctx.stall.reset()
            return None

        # ★★ 开局：把手持切到 **4 号位武器**（用户 2026-09-29 指定：
        #    「开局默认检测道具选择 4 号位的武器」）。
        #    ⚠️⚠️ 2026-09-30 移到 `_Base._arm_weapon` 并**提前到本函数开头**
        #       （与首入节点路由同处）：原先它在这里（中后段），而正常路径
        #       第一拍就被上面的 `return "EntryNode"` 接走了 ⇒ **一次都没跑过**，
        #       角色握着嗅盒出门 + 拖动被读成左键 ⇒ **烧掉一整盒嗅盒**。
        #       现在这里保留调用，是为了 `--from Explore` / `gate_pending` 丢失
        #       这类"不走 EnterGate"的入口也从这条走一次（幂等，`ctx.loadout_armed` 兜住）。
        #    ⚠️ 放在 `_prep_hold` **之后**：整备房间（门没开）里一步都不发，
        #       免得在准备阶段就把手持换来换去。
        self._arm_weapon(ctx)

        # ---- ★ 2026-12-02 220447：槽1 上方血量 → 低血量按 E 回血（D006 可回退）----
        #   位置刻意在 `_prep_hold` 与 `_arm_weapon` **之后**：整备房间里一步都不发、
        #   持武器前绝不误按 E。开全览地图（画面被遮挡）时跳过，防把地图 OCR 当血量。
        #   D006：`HEAL["enabled"]=False` ⇒ 不识别、不按 E（旧行为）。
        hcfg = getattr(config, "HEAL", {}) or {}
        if bool(hcfg.get("enabled", False)) and not self._global_route_map_open(ctx):
            hpoll = float(hcfg.get("poll_sec", 1.5) or 0.0)
            if self._last_hp is None or (now - self._last_hp) >= hpoll:
                self._last_hp = now
                hr = getattr(p, "hp", None)
                val = (hr.get("value")
                       if isinstance(hr, dict) and hr.get("found") is True
                       else None)
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    val = None
                thresh = int(hcfg.get("hp_threshold", 50) or 50)
                cd_sec = float(hcfg.get("cooldown_sec", 15.0) or 0.0)
                last_h = getattr(ctx, "_last_heal_at", self._last_heal_at)
                if (val is not None and int(val) <= thresh
                        and (last_h is None or (now - float(last_h)) >= cd_sec)):
                    # ★ 2026-12-03 190633：共享冷却闸 —— 开图回血链路把 E 到期时间写在
                    #   `ctx._heal_ready_at`；未到期 ⇒ 本拍不按 E（同一技能两条链路不得连按）。
                    ready_at = getattr(ctx, "_heal_ready_at", None)
                    skip_press = bool(
                        ready_at is not None and not isinstance(ready_at, bool)
                        and isinstance(ready_at, (int, float))
                        and now < float(ready_at))
                    cd_sec_now = 0
                    if not skip_press and bool(hcfg.get("e_cd_reader_enabled", True)):
                        # ★ 2026-12-03 190633：按 E 前先读右下角 E 按钮冷却数字；
                        #   仍在冷却 ⇒ 写共享冷却并跳过按 E（D006：开关关掉即旧行为）。
                        try:
                            cd_reader = getattr(ctx, "_heal_cd_reader", None)
                            frame = getattr(ctx, "frame", None)
                            if cd_reader is None:
                                try:
                                    readable_frame = bool(isinstance(frame, np.ndarray)
                                                          and frame.size > 0)
                                except Exception:        # noqa: BLE001
                                    readable_frame = False
                                if readable_frame:
                                    cd_reader = getattr(self, "_heal_cd_reader", None)
                                    if cd_reader is None:
                                        from core import hud
                                        cd_reader = hud.HealCdReader()
                                        self._heal_cd_reader = cd_reader
                            if cd_reader is not None:
                                cd_res = cd_reader.read(frame)
                                cd_v = (cd_res.get("cd_sec")
                                        if isinstance(cd_res, dict)
                                        and cd_res.get("found") is True else None)
                                if (not isinstance(cd_v, bool)
                                        and isinstance(cd_v, (int, float))
                                        and int(cd_v) > 0):
                                    cd_sec_now = int(cd_v)
                        except Exception:                # noqa: BLE001
                            cd_sec_now = 0
                    if cd_sec_now > 0:
                        # 冷却中 ⇒ 写共享冷却（开图回血链路同源），本拍不按 E。
                        until = float(now) + float(cd_sec_now)
                        old_ready = getattr(ctx, "_heal_ready_at", None)
                        if (old_ready is not None and not isinstance(old_ready, bool)
                                and isinstance(old_ready, (int, float))):
                            until = max(float(old_ready), until)
                        try:
                            ctx._heal_ready_at = until
                        except Exception:                # noqa: BLE001
                            pass
                        ctx.log(f"[Explore] 血量 {int(val)} <= {thresh}"
                                f" 但 E 技能仍在冷却 {cd_sec_now}s → 跳过按 E")
                    elif not skip_press:
                        self.act(ctx, f"按E(回血·血量{int(val)})", READY["heal"],
                                 ctx.inp.key_tap, "e")
                        self._last_heal_at = now
                        try:
                            ctx._last_heal_at = now
                        except Exception:                # noqa: BLE001
                            pass
                        ctx.log(f"[Explore] 血量 {int(val)} <= {thresh}"
                                f"（{hr.get('channel') or 'ocr'}）→ 按 E 回血")
                        return None

        # ---- ★★ 夜视仪：**进楼后自动开一次**（用户 2026-10-01 指定）----
        # 需求源头（用户原话）：「……**而且夜视仪没有打开**」。
        # 离线复核：不是"没生效"，是**整条链此前根本不存在**（全仓扫 `.py` 只有
        #   键位表 / 只读判据 / 只跑样本的回归三类命中，局内零调用；
        #   `logs/_f11.log` 里 `alt`/`夜视` 零命中）。详见 `core/nightvision.py` 模块头。
        #
        # `indoor`（= "首次 indoor 判定成立"）取哪个信号：
        #   · `ENTRY_NODE["enabled"]=True` → `ctx.entry_node_done`。
        #     这是项目里**唯一**"已独立确认进楼"的信号，它的定义就是
        #     「门交互完成 **且** 开图已经**不是室外那张图**」（见
        #     `EntryNodeState._verify_tick`，有 48 号回归钉着）—— 与用户这句话的
        #     "进楼"完全同义，所以**直接复用它**，不另造一个 indoor 判据（同源优先）。
        #   · `ENTRY_NODE["enabled"]=False` → 没有更细的信号可用 ⇒ 退化成
        #     `indoor=True`（"进局即开"）。**这是刻意的、写在注释里的退化**，不是漏判。
        #
        # ⚠️ 放在**看门狗之前**：开夜视仪要连采 10 帧（≈0.5s 画面本来就不动），
        #    若先跑 `stall_step` 会被误判成"卡死"而触发自救乱走。
        # ⚠️ 放在 `_prep_hold` 之后：准备房间里一步都不发（同 `_arm_weapon` 的口径）。
        # ⚠️ **可回退**（D006）：`config.NIGHT_VISION["enabled"]=False` ⇒ 这一段
        #    直接 `return False, ""`，一个字节都不变。
        if _nv_enabled():
            _nv_indoor = True
            if bool((getattr(config, "ENTRY_NODE", {}) or {}).get("enabled", False)):
                _nv_indoor = bool(getattr(ctx, "entry_node_done", False))
            if _nv_tick(ctx, now, self.act, _nv_indoor):
                return None         # 这一拍已被夜视仪占用（采样/按键），让出

        # ---- 画面僵死看门狗（超过 N 秒不动 → 分级自救 / 重感知）----
        # ★ 2026-09-29 用户：「卡在门的边缘，在那个角度进不去……超过 N 秒没有变化，
        #   就进入下一步或者说重新感知画面进行调整」。放在**寻路之前**：真卡住了就先救，
        #   别让寻路/图脑在死角里空转。
        # ★★ 2026-11-27（用户真机："走出准备房间后是直线，一路 W 就能进室内，
        #   结果它开始转视角，方向全转没了"）：**开局直走窗口内禁止看门狗转向**。
        #   出房后 `EnterGate` 的朝向就是地面真值；头 4 秒画面几乎不变（人物还在
        #   门口/被门框挡一下）会被 L1/L2/L3 误判成卡死，先转 90°/180°，把正确
        #   朝向毁掉。窗口内只重置 stall，不许发任何转向；窗口结束后才交还看门狗。
        _iw_guard = float((getattr(config, "EXPLORE", {}) or {})
                          .get("initial_walk_sec", 6.0) or 0.0)
        _once_guard = bool((getattr(config, "EXPLORE", {}) or {})
                           .get("initial_walk_once", True))
        _t0_guard = (getattr(ctx, "initial_walk_t0", None) if _once_guard
                     else getattr(self, "_initial_walk_t0", None))
        if (_iw_guard > 0 and _t0_guard is not None
                and (now - _t0_guard) < _iw_guard):
            if getattr(ctx, "stall", None) is not None:
                ctx.stall.reset()
        # ★ 2026-11-28 真机缺陷 1（logs/local_normal_route_20261128_002308.log）：
        #   P4 的 Q/门交互相位里画面本来就几乎不动（徽章高亮/开门动画），4.0s
        #   帧差看门狗会把正确的 Q 对准、DOOR_OPEN 逼近打断成 L1/L2 强行转向。
        #   这里按控制器相位豁免：只清窗口/阶梯（`exempt()` 保留 fires 观测计数），
        #   **绝不发任何动作**。D006 回退：GLOBAL_ROUTE["stall_exempt_interactive"]=False。
        elif self._stall_exempt_by_global_route(ctx):
            wd = getattr(ctx, "stall", None)
            if wd is not None:
                if getattr(wd, "maneuver_left", 0) > 0:
                    self.release(ctx)
                    wd.maneuver_left = 0
                if hasattr(wd, "exempt"):
                    wd.exempt()
                else:
                    wd.reset()
        elif self.stall_step(ctx, now):
            # ★ 缺陷 3：真实卡死自救会转向 → 先通知 P4 作废旧 WASD 向量，再让出本拍。
            self._notify_global_route_camera_turned(ctx, "stall_watchdog")
            return None

        # ---- ★★ 撤离链记忆（2026-09-29 修「打圈」，`config.EVAC`）----
        #   导航按钮**点成过** = 本局正在撤离（`ctx.evacuating`，由 `MapNav` 置位）
        #   ⇒ 从这里开始**不再重开地图**：否则每次被 `Evacuate` 交还回来，
        #     都在下一拍被下面的达标判据弹回 `Extract`，白开合一圈地图（真机 5~7s/圈）、
        #     **永远走不到 Submit**。信号回来了就直接回 Evacuate（跳过开图）。
        evr = self._evac_step(ctx, p)
        if evr == "HOLD":
            # ★ HOLD = 撤离中、只是这一拍没读到信号 → **停住等它回来**（刻意停，不瞎走）。
            #   ⚠️⚠️ 绝不能落到下面的"正常探索 / 图脑"分支：`NavBrain` 会**开 G 看地图**
            #      来决定往哪走 —— 那等于换个地方继续"白开一圈地图"（正是本次要修的病），
            #      而且撤离中往箱子的方向走 = **越走离出口越远**。
            #   ⚠️ 看门狗照常 tick（没被跳过）：刻意停住 4s 后它会分级自救（退开半步/转向），
            #      而**转身恰好可能让箭头/眼睛重新进入视野** —— 信号一回来就回 Evacuate。
            return None
        if evr:
            return evr

        # ---- 撤离判据（**只看背包**）----
        # ⚠️ 判据只有一个来源：`p.backpack_value`（`hud.BackpackReader`）。
        #   顶部「探索目标」是**队伍已提交量（含队友）**，**不能**当产出 —— 用户纠正。
        r = self._try_extract(ctx)
        if r:
            return r
        if now - self._last_check >= self.CHECK_EVERY:
            self._last_check = now
            # ★ b25（D006）：全览地图盖住背包条 ⇒ CPU OCR 516ms 且必返 None，本拍
            #   跳过读取；`_try_extract` 仍用既有 `_peak`（每 CHECK_EVERY 照旧判撤离）。
            v = None if skip_map_ocr else p.backpack_value
            if v is not None:
                # ★★★ 2026-12-07 b31 P0-3（D006 可回退）：背包价值单帧 OCR 毛刺闸 ★★★
                #   单帧误读（17000→617000）不许直接拉高峰值/写 `ctx.backpack_peak`，
                #   否则早局直接污染阈值撤离与开箱确认。跳变超阈先挂起，下一拍读数
                #   与挂起值相差 ≤ 阈才复核确认（双拍一致才认）。False = 旧立即 max。
                _exp = getattr(config, "EXPLORE", {}) or {}
                guard_on = bool(_exp.get("bag_value_spike_guard_enabled", True))
                try:
                    max_jump = int(_exp.get("bag_value_max_single_jump", 80000) or 0)
                except (TypeError, ValueError):
                    max_jump = 0
                base = int(self._peak or 0)
                if guard_on and max_jump > 0 and (int(v) - base) > max_jump:
                    if (self._bag_spike_pending is not None
                            and abs(int(v) - int(self._bag_spike_pending)) <= max_jump):
                        self._bag_spike_pending = None
                        self._peak = max(self._peak or 0, int(v))
                        ctx.log(f"[Explore] 背包价值 {v}（峰值 {self._peak}，双拍复核通过）")
                    else:
                        self._bag_spike_pending = int(v)
                        ctx.log(f"[Explore] 背包价值突增异常 {base}→{int(v)}"
                                f"（+{int(v) - base} > {max_jump}）→ 暂不拉高峰值，待下拍复核")
                else:
                    self._bag_spike_pending = None
                    self._peak = max(self._peak or 0, v)
                    ctx.log(f"[Explore] 背包价值 {v}（峰值 {self._peak}）")
            r = self._try_extract(ctx)
            if r:
                return r

        # ---- 手边有可交互物（宝箱 / 未开的门 / 可拾取物）→ 先按了再赶路 ----
        # ★ **每帧判**（不能放进上面那个 5s 节流块里 —— 那会 5 秒才看一眼手边的箱子）。
        # ★ 为什么放在跟线**之前**：指引线的终点本来就是箱子/门
        #   （blue=小木箱、gold=大宝箱），而且室内门可能就横在路中间 ——
        #   路过顺手开了，比"错过再绕回来"划算。
        # ★ 判定用 `should_engage()`（**只读**、无副作用）；真正的"按不按"
        #   与记账（门的边沿触发记忆）都在 `Loot` 里做。
        # ⚠️⚠️ 2026-10-01 修掉一处**死锁**（室内产出为 0 的成因之一）：
        #   拾取面板的结论 `_pickup_open` 只由 `poll_pickup()` 写，而**旧代码只在
        #   `Loot.update` 里调它** —— 可 `should_engage` 恰恰要看这个结论才决定
        #   要不要进 `Loot`。于是：面板开着 → `_pickup_open` 永远是 False（没人轮询）
        #   → `should_engage` 走"箱子"分支也拿不到徽章 → 返回 False → **永远进不去
        #   Loot** → **没有任何人按 F**。真机第 10 局就卡在这：面板连开 9 帧（≈45 秒）。
        #   ⇒ 必须**在这里**轮询（`poll_pickup` 内部有 `pickup_poll` 节流，
        #     127ms/次、占空比 ~6%，每帧调不亏）。
        pol = _policy(ctx)
        pol.poll_pickup(ctx.frame, now)
        # ---- ★ 2026-12-06（b21）P0-A：首入节点失败后的**进楼兜底** ----
        #   EntryNode 失败交还 Explore 后，Loot 可能已按开大门、人已实际进楼，
        #   但 `entry_node_done` 仍是 False ⇒ GlobalRoute 永不接管（11:53 局整局
        #   1 拍未启、旧 Explore 盲走 10 分钟）。这里在 `gr_active` 判定之前只读
        #   探图确认室内，成立即置位 ⇒ **同一拍**让 GlobalRoute 接管。
        #   ⚠️ 有界（`explore_indoor_recover_max_probes`）+ 只读 + fail-closed；
        #   D006：`explore_indoor_recover_enabled=False` ⇒ 本调用立即返回 False。
        self._try_recover_indoor_entry(ctx, now)
        # ★ 2026-12-06（b26）P0-4：上一步探图确认"仍在准备房间" ⇒ **同拍让位 EnterGate**。
        #   只消费一次 pending；`entry_node_done` / 撤离阈值再核一遍，绝不抢撤离/抢进楼。
        if (bool(getattr(ctx, "_explore_prep_reentry_pending", False))
                and not bool(getattr(ctx, "entry_node_done", False))
                and (self._peak is None
                     or self._peak < config.EXTRACT_VALUE_THRESHOLD)):
            try:
                ctx._explore_prep_reentry_pending = False
            except Exception:                      # noqa: BLE001
                pass
            self.release(ctx)
            return "EnterGate"
        # ★ 2026-12-06（b24）P0-3：兜底探图**确认为室外**并已重启 EntryNode ⇒ 同拍
        #   让位（补齐 `_arm_weapon`/`_arm_run`，进节点第一拍就能按 W/武器）。
        #   与 b21 的室内兜底共用同一入口；这里只处理"重新拉回 EntryNode"这一条边。
        #   ⚠️ `entry_node_done` / 撤离阈值都再核一遍，绝不抢撤离。
        en_b24 = getattr(config, "ENTRY_NODE", {}) or {}
        if (bool(en_b24.get("enabled", False))
                and bool(en_b24.get("explore_outdoor_reentry_enabled", False))
                and bool(getattr(ctx, "entry_node_requested", False))
                and not bool(getattr(ctx, "entry_node_done", False))
                and (self._peak is None
                     or self._peak < config.EXTRACT_VALUE_THRESHOLD)):
            self._arm_weapon(ctx)
            self._arm_run(ctx)
            return "EntryNode"
        # ---- P4 全局路线：只在不与 3D 交互/跟线/转向打架时接管 ----
        gr_cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
        gr_active = bool(gr_cfg.get("enabled", False)
                         and getattr(ctx, "entry_node_done", False))
        gr_ctrl = None
        gr_map_open = False
        if gr_active:
            try:
                from core import global_route as _gr
                gr_ctrl = _gr.controller(cfg=gr_cfg, log=getattr(ctx, "log", None))
                gr_map_open = bool(gr_ctrl.map_open)
            except Exception:
                gr_active = False
        if gr_active:
            try:
                _handled, _nxt = gr_ctrl.tick(ctx, now, self.act, percept=p, ready=READY)
                if _nxt in ("Loot", "Extract", "MapNav", "Submit", "Settle"):
                    return _nxt
                if _handled:
                    return None
                # 控制器本拍主动退回（如定位退避）：只要 P4 仍启用，3D 动作就一律
                # 不许发，避免旧 Explore/室内路线在同一张图上继续抢方向盘。
                if gr_cfg.get("evac_via_astar", True):
                    return None
                if gr_ctrl.map_open:
                    return None
            except Exception as e:                   # noqa: BLE001
                ctx.log("[GlobalRoute] tick 异常（本拍交回 Explore）：%r" % (e,))
                # 异常也不能让旧路线在 P4 启用时抢动作；下一拍控制器会重试。
                if gr_cfg.get("evac_via_astar", True):
                    return None

        # ★★★ 2026-12-07 b32 P0-1（D006 可回退）：**准备房间未进楼前跳过非门 F 徽章**。
        #   现场（`journal_20261207_115303.log` L346-1034）：`entry_node_done=False` 时
        #   准备房间 Safebox/Recall 的 `[F]` 徽章 @(1022,393) 被当箱子进 Loot →
        #   按 F 开非容器 UI → 徽章消失 → 空等 9.5s → ESC 关 UI（不拉黑/不收手）→
        #   0.5s 后徽章重现 → **无限循环**。
        #   这里只把 `badge` 换成 None：`should_engage` 对 `p.door`（含 `kind="gate"`）
        #   与 `pol._pickup_open` 的分支完全不变（b21 P0-A 的 gate_f 恢复保留），
        #   但室内确认前的一切非门箱子徽章严格不触发 Loot。
        #   ⚠️ D006：`explore_skip_chest_before_entry_enabled=False` ⇒ 逐字节旧行为。
        _it_cfg = getattr(config, "INTERACT", {}) or {}
        _en_cfg = getattr(config, "ENTRY_NODE", {}) or {}
        _skip_pre_entry_chest = bool(
            _it_cfg.get("explore_skip_chest_before_entry_enabled", True)
            and gr_cfg.get("enabled", False)
            and _en_cfg.get("enabled", False)
            and not getattr(ctx, "entry_node_done", False))
        _badge_arg = None if _skip_pre_entry_chest else ctx.badge()
        # ★ 2026-11-30 绿3.5：旧闸「地图开着一律不进 Loot」会让「可拾取」面板
        #   在全览覆盖层下永远没人按 F。D006 只放开拾取面板，门/箱子仍走旧闸。
        if gr_map_open:
            if (bool(gr_cfg.get("pickup_while_map_open_enabled", False))
                    and bool(getattr(pol, "_pickup_open", False))
                    and not bool((p.door or {}).get("present"))):
                return "Loot"
        elif pol.should_engage(p.door, _badge_arg, now):
            return "Loot"

        # ---- 有指引线 → 交给跟线状态 ----
        # ★ 用**去抖后**的信号（ctx.guide_ok），不要用 p.guides 原值
        # ★★ 2026-09-29「卡死记忆」：真卡住时**不许跟线**（跟线只会把人顶回同一堵墙），
        #    直落到下面的"重决策"分支（重开地图重选方向）。见 `push_locked`。
        if not gr_map_open and ctx.guide_ok():
            if self.push_locked(ctx):
                self._note_push_lock(ctx, "Explore 暂停跟线")
            else:
                # ★ 2026-12-07 b37 P0-5（D006 可回退）：准备房间指纹新鲜期内禁切 FollowLine。
                _blk = self._prep_walk_block(ctx, now)
                if _blk == "EnterGate":
                    return "EnterGate"
                if _blk == "HOLD":
                    return None
                self._search_mode = 0   # 见到线了就重置寻路
                return "FollowLine"

        # ---- 有怪 → 规避（不主动打，见骨架约定）----
        # ★★★★ 2026-10-20 深夜（Bug C，_s35 实锤）：旧规避只有 `_turn`（原地转，
        #   **无位移**）。威胁出现时室内路线让位（`indoor_route.tick` 拒绝接管）
        #   ⇒ 没人发 WASD；`_turn` 是屏幕拖动，又被开着的地图界面吞掉（室内路线
        #   跨拍保持地图开着，威胁不解除图不关）⇒ r/bearing **恒定**
        #   （22:17:35~22:25:18 恒 -104°/104px 共 **7.8 分钟**）；僵死看门狗又被
        #   「地图开着」结构性豁免 ⇒ 死循环直到怪自己走散，随后迷失结算。
        #   ⇒ **停滞兜底**：规避持续 ≥ `threat_evade_stall_sec` 且窗首尾 radius 差
        #      ≤ `threat_evade_stall_r_px`（= 角色没产生相对位移）⇒ 发**远离怪方向**
        #      的 WASD 位移脉冲（雷达反方向八向映射；位移本身即可打破几何僵局，
        #      下一观察窗重新评估）。
        #   ⚠️ **可回退**（D006）：`EXPLORE["threat_evade_stall_sec"]=0` ⇒ 旧行为
        #      （只转身，无兜底）。
        if p.threats and not gr_map_open:
            bearing = p.threats.get("bearing_deg")
            radius = p.threats.get("radius")
            if radius is not None and radius < 120:
                self._search_mode = 0
                # ★★★★ 2026-10-21（用户拍板）：**遇怪直接打**（怪不会自己走，
                #   规避死等无意义——_s48 点 76 停滞自救首触发即此教训）。
                #   打怪自动化提取自 tools/assist.py（项目最初完成的打怪自动化）
                #   → `core/fight.py`：切武器（槽 1）→ 视场锥闭环对准 → 技能 R
                #   贴近闸 → 出刀，一回合阻塞 ~2-6s，下一拍重评 threats。
                #   保底道具：被遗忘的信仰（武器，槽 1）+ 谎言之眼（夜视仪）。
                #   ⚠️ **可回退**（D006）：`fight_on=False` ⇒ 回到规避+停滞兜底。
                if self.fight_on:
                    from core import fight as _fight
                    _res, _why = _fight.fight_threat(
                        ctx, self.act, p.threats, log=ctx.log)
                    ctx.log("[室内路线][打怪] %s（%s）" % (_res, _why))
                    # ★★★★★ 2026-10-22 夜间班（真机 `_n3` 实锤·**崩溃 bug**）：
                    #   `update()` 的返回值是**状态名**（`StateMachine.run_once`
                    #   会 `transition(nxt)`），这里原本写 `return True` ⇒
                    #   `KeyError: 未注册的状态: True` ⇒ **整个进程崩掉**。
                    #   现场：01:59:55~57 遇怪 → 打怪 hit → 立刻 exit code 1，
                    #   那一轮只跑了 2 分钟（`--sec 700` 形同虚设）。
                    #   ⇒ 打怪是**本拍占用**语义，正确写法是 `return None`
                    #     （下一拍照常重评 threats），与同文件其它"本拍已做动作"
                    #     的分支一致。⚠️ 别改回 True：那会让任何一次遇怪都崩。
                    return None          # 打怪回合阻塞占用；下一拍重评 threats
                _exp = getattr(config, "EXPLORE", {}) or {}
                _stall_sec = float(_exp.get("threat_evade_stall_sec", 8.0) or 0.0)
                _stall_r = float(_exp.get("threat_evade_stall_r_px", 8.0) or 0.0)
                _rescue = False
                if _stall_sec > 0:
                    if self._evade_t0 is None:          # 新规避段：起表
                        self._evade_t0 = now
                        self._evade_ref_r = radius
                    elif now - self._evade_t0 >= _stall_sec:
                        _ref = self._evade_ref_r
                        # 窗首尾差 ≤ 阈值 = 8s 内角色与怪的相对距离没变过 = 停滞
                        _rescue = (_ref is not None
                                   and abs(radius - _ref) <= _stall_r)
                        self._evade_t0 = now            # 窗口重开（救没救都重新观察）
                        self._evade_ref_r = radius
                if _rescue:
                    import math as _math
                    _eb = ((bearing if bearing is not None else 0.0)
                           + 180.0 + 180.0) % 360.0 - 180.0
                    _rad = _math.radians(_eb)
                    _fw = 0 if abs(_math.sin(_rad)) < 0.382 \
                        else (-1 if _math.sin(_rad) > 0 else 1)
                    _st = 0 if abs(_math.cos(_rad)) < 0.382 \
                        else (1 if _math.cos(_rad) > 0 else -1)
                    _keys = "".join([
                        "w" if _fw > 0 else "s" if _fw < 0 else "",
                        "d" if _st > 0 else "a" if _st < 0 else "",
                    ]) or "s"       # |sin|、|cos| 至少一个 ≥0.707>0.382 ⇒ 实际不会为空
                    self.act(ctx, "[规避] 停滞 ≥%.0fs（r 窗差 ≤%.0fpx）→ **位移自救**"
                                  "（远离怪方向 %s 1.2s）"
                                  % (_stall_sec, _stall_r, "+".join(_keys)),
                             READY["motion"], _evade_pulse, ctx, _fw, _st, 1.2)
                    return None
                self.act(ctx, f"规避怪物(bearing={bearing:.0f}° r={radius:.0f}px)",
                         READY["motion"], _turn, ctx, -1.0 if bearing > 0 else 1.0)
        else:
            self._evade_t0 = None       # ★ 威胁消失：规避段状态清零（下段重新起表）
            self._evade_ref_r = None
            # ★★★ 2026-09-30 **用户 ground truth（原话）**：
            #   「其实**进建筑物的路很好走，直接一路按 W 直走就能到**，不过**地图是从左到右的**」
            #   真机反证：本局 `寻路扫描` **44 次** vs `寻路前进` **3 次** —— 脚本绝大部分时间
            #   在**原地转圈**（`turn_px=180` ≈ 16.6°/次），把"刚出准备房间时本来正确的朝向"
            #   **转没了** ⇒ 一路都走不到建筑物。这跟用户的话正好对上：**是它自己转坏的**。
            #   ⇒ 刚进本状态（= 刚出准备房间）**先直走** `initial_walk_sec` 秒，**这一步不扫描**。
            #   ⚠️ 只在"没线没怪"时直走 —— 有指引线就交给 `FollowLine`（线指向箱子/门）、
            #      有怪就规避（上面那条分支已经处理）。
            #   ⚠️ **可回退**：`config.EXPLORE["initial_walk_sec"]=0` → 旧行为一字不变（D006）。
            _iw = float((getattr(config, "EXPLORE", {}) or {}).get("initial_walk_sec", 6.0) or 0.0)
            # ⚠️ 必须带 `ctx.motion is not None`：离线回归里的桩常常**没有 motion 层**
            #    （只测状态转移），`_drive` 会直接抛 RuntimeError —— 那不该是"开局直走"的锅。
            # ⚠⚠️ 计时**从"第一次真的走到这里"开始**，不是从 `enter()` 开始 ——
            #    真机实测（00:34 那局）：`enter()` 到"第一次决策"之间隔着**几十秒初始化**
            #    （OCR 引擎加载 / 开图 / 感知预热），按 `enter()` 起算的话 6 秒窗口**早就过期**，
            #    表现就是"新逻辑一次都没触发"（`开局直走` 0 次）。
            #   `initial_walk_once=True` 时 t0 也挂 ctx：窗口内被 FollowLine/Loot 打断并
            #   换一个 Explore 实例回来，仍沿用同一局的起点，不会因 enter() 清零而无限续窗。
            #   灰度回退为 False 时仍用实例属性，保留"每次 enter 重开窗口"的旧行为。
            if _iw > 0 and getattr(ctx, "motion", None) is not None:
                # ★★ 2026-10-01（A2 裁决落地）：**一局只直走一次** —— 标记挂 `ctx`，
                #    `Prepare.enter()` 复位（见上文）。回 `Explore` 不再重开窗口。
                #    语义：① 这局还没直走过 → 起表直走；② 窗口内 → 继续直走；
                #         ③ 窗口走满 → 置 done、落回正常决策；④ 已 done → 直接决策。
                #    ⚠️ **可回退**：`config.EXPLORE["initial_walk_once"]=False` → 旧行为
                #    （每次 enter 重开 6 秒窗口）；`initial_walk_sec=0` 仍可整体关掉（D006）。
                _once = bool((getattr(config, "EXPLORE", {}) or {})
                             .get("initial_walk_once", True))
                _done = getattr(ctx, "initial_walk_done", False)
                _t0 = (getattr(ctx, "initial_walk_t0", None) if _once
                       else self._initial_walk_t0)
                _in_window = (_t0 is not None and (now - _t0) < _iw)
                if not (_once and _done) and (_in_window or _t0 is None):
                    # ★ 2026-12-07 b37 P0-5（D006 可回退）：准备房间指纹新鲜期内
                    #   禁「开局直走 W」（事故：在准备房间里直走 3s 把人带离门口）。
                    _blk = self._prep_walk_block(ctx, now)
                    if _blk == "EnterGate":
                        return "EnterGate"
                    if _blk == "HOLD":
                        return None
                    if _t0 is None:
                        _t0 = now
                        if _once:
                            ctx.initial_walk_t0 = _t0
                        else:
                            self._initial_walk_t0 = _t0
                    self.act(ctx, "开局直走（**先别乱转** —— 用户：一路按 W 就能到建筑物）",
                             READY["motion"], _drive, ctx, 0.0, 1)
                    if (now - _t0) >= _iw:
                        ctx.initial_walk_done = True     # 这局的直走配额用完
                    return None
                if _once:
                    ctx.initial_walk_done = True         # 窗口已过 → 兜底标记，防再进

            # ---- 没线没怪 → **导航决策**（新）或盲扫（旧兜底）----
            # ★ 2026-09-29：`core.nav.NavBrain` 定期"抬头看地图"（开 G → 读我在哪/
            #   箱子在哪 → 决定往哪走）；**空闲期不浪费**，交给原来的盲扫填空。
            #   `config.NAV["enabled"]=False` 时一个字都不变（纯盲扫），所以这是
            #   可回退的开关 —— 见 D006 灰度纪律。
            #
            # ★★★ 2026-09-30 用户指定的**节点式**方向（`core/node_nav.MapWalker`）：
            #   机制**已真机验证**（地图开着按 WASD 闭环走位，184px→7px、生产模块 2 步收敛，
            #   证据 `logs/wasd_map_gt/`）。
            #   ✅ **已接入**——但**不在本函数里**：走的是**独立状态** `EntryNodeState`
            #      （见 `update()` 最上面那条早退分支 + 下面的 `class EntryNodeState`）。
            #      为什么不在这里内联：节点一跑就要**独占**控制权（开图走位期间不能
            #      同时跟线/开箱/盲扫），做成独立状态才能让"进/出"有明确边界与回归。
            #   ⚠️ 本状态**只负责放行一次**（`config.ENTRY_NODE["enabled"]` +
            #      `ctx.entry_node_requested` + `not ctx.entry_node_done`，见 update 开头）；
            #      节点跑完/失败都把 `entry_node_requested` 清掉，所以**不会反复进节点**。
            #   ⚠️ 下面这段 `NavBrain` 与盲扫**保持原样**：节点**不做**探索/开箱，
            #      它是"从准备房间走到建筑物内"那一段，出来之后仍然走这里的老逻辑。
            nav_on = bool((getattr(config, "NAV", {}) or {}).get("enabled", False))
            # ★★★ 2026-10-02（用户："卡在大厅一直绕路，完全没有一点路线规划"）：
            #   **室内路线导航**优先于 NavBrain/盲扫 —— 走用户手绘的 153 点闭环
            #   （`logs/route_guide/v2_waypoints.json`），配 `core/indoormap` 判死胡同。
            #   `config.INDOOR_ROUTE["enabled"]=False` ⇒ 本块直接跳过（回退口，D006）。
            # ★★★★ 2026-10-02 D 班补（真机 run_viewfix2 实锤的结构性缺陷）：**必须已进楼**
            #   事故链：EnterGate 对准大门超时 → 角色没穿门 → EntryNode 读不到玩家标记
            #     （准备房间开图 `player=None`，历史标定帧 `wasd_map_gt/01_prep_no_player.png`
            #      早就记录过这个事实）→ 节点两连败交还 Explore
            #     → **室内路线在室外就按 153 点路点走位**（用户看到"走歪了"）。
            #   根因：本模块的设计前提是"人在楼内"，但 `enabled` 是唯一闸门，
            #     **从未检查"是否真的进楼了"**。route1~8 没暴露，只因当时
            #     EntryNode 都成功进楼后才轮到 Explore。
            #   修法：加 `ctx.entry_node_done` 前置闸 —— 它是项目里唯一的
            #     "已独立确认进楼"信号（门交互完成 + 开图已不是室外图，
            #     `ENTRY_NODE` 的定义本体，有回归钉着）。节点失败/没跑 ⇒
            #     `entry_node_done=False` ⇒ 室内路线不接管 ⇒ 落回 NavBrain/盲扫
            #     （**旧行为，一个字节都不变**，D006）。
            #   ⚠️ `Prepare.enter()` 每局复位 `entry_node_done=False` ⇒ 不会跨局粘连。
            indoor_gate = bool(getattr(ctx, "entry_node_done", False))
            route_on = (bool((getattr(config, "INDOOR_ROUTE", {}) or {}).get("enabled", False))
                        and indoor_gate)
            if route_on:
                from core import indoor_route as _route
                if _route.route(cfg=getattr(config, "INDOOR_ROUTE", None),
                                log=ctx.log).tick(ctx, now, self.act):
                    return None
            if nav_on:
                from core import nav as _navmod
                handled, _note = _navmod.brain(log=ctx.log).tick(ctx, now, self.act)
                if not handled:
                    self._do_search(ctx)
            else:
                self._do_search(ctx)

        return None

    def _evac_step(self, ctx, p):
        """★ 撤离链记忆的一拍决策（2026-09-29 修「打圈」；见 `config.EVAC`）。

        需求源头（用户真机）：「撤离链会**打圈**空转，**永远走不到 Submit**」。
        真机实锤 `logs/run.log` 17:26:49~17:27:41 五轮 —— 每轮都是
        `Explore(背包≥16000) → Extract(开图) → MapNav(点导航) → Evacuate`
        →（信号短暂丢失）→ `Explore` → **立刻又被达标判据弹回 Extract**。

        返回值（四种，调用方按 `"HOLD"` 单独处理）：
          · `"Evacuate"` —— 正在撤离 + 撤离信号（眼睛/箭头）回来了 → **直接回去**
                            （跳过开图。这是弹回环的另一半：信号本来就在，别绕远路）。
          · `"Extract"`  —— 撤离记忆**兜底超时**（`remember_retry_sec`）→ 清记忆、
                            放行重开图重试一次（防"导航其实失效"时把记忆变成死锁）。
          · `"HOLD"`     —— 正在撤离但没读到信号 → **本拍不许转 Extract**（继续正常
                            探索找路，等信号回来；绝不重开地图）。
          · `None`       —— 不在撤离记忆里（或功能被 `config.EVAC` 关掉）→ 老逻辑。

        ⚠️ 这里读 `p.eye` / `p.arrow` 是**有代价**的（模板匹配），所以只在
           `ctx.evacuating` 为真时才走到这一步（前面的 return None 把它挡在外面）。
        """
        ev = getattr(config, "EVAC", {}) or {}
        if not (ev.get("enabled", True) and ev.get("remember", True)):
            return None
        if not bool(getattr(ctx, "evacuating", False)):
            return None
        eye = getattr(p, "eye", None) or {}
        arrow = getattr(p, "arrow", None) or {}
        # ① 撤离信号回来了 → 直接回 Evacuate（不重开地图）
        if eye.get("found") or arrow.get("found"):
            self._evac_said = False
            ctx.log("[Explore] 正在撤离中 + 撤离信号（眼睛/箭头）回来了 → "
                     "**直接回 Evacuate**（不重开地图）")
            return "Evacuate"
        # ② 兜底：撤离记忆**不能变成"永远不开图"的死锁**（人走岔/导航失效时要能重试）
        t0 = float(getattr(ctx, "evac_clicked_t", 0.0) or 0.0)
        retry = float(ev.get("remember_retry_sec", 0.0) or 0.0)
        if t0 <= 0:
            # ⚠️ 没有时间基准（正常不会发生：`MapNav` 置位 `evacuating` 时**同时**写时间戳）
            #    → 用"现在"起算并回写，保证兜底计时**一定会走**。
            #    不这么做的话，这个分支会变成**永久 HOLD**（再也不会重开地图）= 真死锁。
            t0 = time.time()
            try:
                ctx.evac_clicked_t = t0
            except Exception:
                pass
        if retry > 0 and (time.time() - t0) >= retry:
            ctx.log("[Explore] 撤离记忆兜底：点完「导航至出口」已 %.0fs 仍未到提交 → "
                    "清记忆、允许重开地图重试" % (time.time() - t0))
            ctx.evacuating = False
            ctx.evac_clicked_t = 0.0
            self._evac_said = False
            return "Extract"
        # ③ 正常情况：在撤离中、只是这一拍没信号 → **停住等**（去重日志）
        if not self._evac_said:
            self._evac_said = True
            ctx.log("[Explore] 正在撤离中（「导航至出口」已点过）+ 本拍没读到撤离信号 → "
                     "**停住等信号**（不重开地图、不落到图脑/盲扫，防打圈）")
        return "HOLD"

    def _try_extract(self, ctx):
        """背包价值峰值 ≥ 阈值 → 返回 `"Extract"`，否则 None。

        ★ 抽成方法是为了让"读表→判阈值"只有一处（`update` 里两个地方要判：
          进 `update` 时一次、TAB OCR 读完一次）。
        ⚠️ `_peak` 的**唯一来源是背包**（`p.backpack_value`）。别把顶部「探索目标」
          接进来 —— 那是队伍已提交量，含队友的（用户 2026-09-29 明确纠正）。
        """
        if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False):
            # P4：峰值挂 ctx，避免 Explore ⇄ Loot 切态时清零
            try:
                ctx.backpack_peak = self._peak
            except Exception:
                pass
        if self._peak is None or self._peak < config.EXTRACT_VALUE_THRESHOLD:
            return None
        if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False) \
                and bool((getattr(config, "GLOBAL_ROUTE", {}) or {})
                         .get("evac_via_astar", True)):
            try:
                from core import global_route as _gr
                _ctrl = _gr.controller(cfg=getattr(config, "GLOBAL_ROUTE", None),
                                       log=getattr(ctx, "log", None))
                if not _ctrl.evac_mode:
                    _defer = getattr(_ctrl, "should_defer_threshold_evac", None)
                    if callable(_defer) and _defer(bag_peak=self._peak):
                        return None
                    _ctrl.request_evac("threshold")
                return None          # 先走 A* 到 exit，由控制器交 MapNav/Extract
            except Exception:
                pass
        ctx.log(f"[Explore] 产出峰值 {self._peak} ≥ 阈值 "
                f"{config.EXTRACT_VALUE_THRESHOLD} → 转撤离")
        return "Extract"

    # ---------- 主动寻路 ----------
    _search_tick = 0
    _search_turns = 0
    _search_cycle = 0
    _search_mode = 0        # 0=idle 1=scan 2=move 3=rest
    _ref_gray = None
    # ★ 卡住脱离的**独立**方向计数器（+1/-1 交替）。
    #   ⚠️ 别改回去用 `_search_turns % 2`：`_search_turns` 在扫完/进入 MOVE 时会被清零，
    #      于是每次卡住时它都是 0 → 永远 -90°，实测那局 2 分钟里 3 次卡住全是同一个方向
    #      （2026-09-28 试跑日志实锤）。而且它曾经**根本没被定义**过 → 一卡住就
    #      `AttributeError`（被 FSM 的 max_errors 吞掉，看起来像"没反应"）。
    _stuck_turn_dir = 1
    # ★ 2026-09-29 真机实锤（本次修的乒乓 bug）：**连续卡住计数**。
    #   上一版用 `_stuck_turn_dir *= -1`（+90/-90 交替），真机跑出来是**乒乓球**：
    #   一局 300s 内卡住 9 次，方向严格 +90/-90/+90/-90… 交替 —— 转过去又被转回来，
    #   净位移 ≈ 0，角色在门口/墙角**原地打摆 5 分钟**（`探索目标 0/15000`）。
    #   ⇒ 改成**单调同向**（不再翻转），并在连续卡住 ≥3 次时**掉头 180°**，
    #     保证净旋转真的累积、能扫出死角。
    _stuck_streak = 0
    # ★ 2026-09-29：卡住脱离后的冷却帧数（防"疯狂旋转"）。
    #   真机实锤：画面完全静止（帧差 0.1~0.2）时，原版每 2 帧就判一次卡住 → 转 90°
    #   → 还是卡 → 再转，**1 秒内转两次**、无限刷，把主循环和 IPC 都拖死。
    _stuck_cd = 0

    def _stuck_check(self, ctx):
        # ★ 2026-10-02：**地图开着时本判据不成立**，理由与看门狗同源
        #   （`_stall_exempt_by_map` 的长注释 + `config.STALL["exempt_when_map_open"]`）：
        #   本判据也是**帧差**，而地图是全覆盖层、全览视图固定不滚
        #   ⇒ 角色走动时只有玩家标记动几像素 ⇒ 帧差自然 < 2.5 ⇒ **误判卡住**。
        #   ⚠️ 本局（`logs/run_viewfix4.log` 第 7 局）它触发 **0 次**（看门狗才是主犯），
        #      但那是**时序侥幸** —— 室内路线接管时 `_do_search` 轮不到跑；
        #      一旦室内路线 `release()` 让位，它就有机会在地图还开着时误判。
        #      同一根因就该同一处置，不给下一个班留雷。
        if self._stall_exempt_by_map(ctx):
            return False
        if self._ref_gray is None or ctx.frame is None:
            return False
        try:
            import cv2
            g = cv2.cvtColor(ctx.frame, cv2.COLOR_BGR2GRAY)
            g = cv2.resize(g, (64, 48))
            d = cv2.absdiff(g, self._ref_gray).mean()
            if d < 2.5:
                ctx.log(f"[Explore] 可能卡住了（帧差 {d:.1f}）")
                return True
        except Exception:
            pass
        return False

    def _save_ref(self, ctx):
        if ctx.frame is not None:
            try:
                import cv2
                g = cv2.cvtColor(ctx.frame, cv2.COLOR_BGR2GRAY)
                self._ref_gray = cv2.resize(g, (64, 48))
            except Exception:
                self._ref_gray = None

    def _do_search(self, ctx):
        """主动寻路：线丢了就扫一圈，找不到就走一段再扫。

        模式：1(SCAN) 左转扫 → 2(MOVE) 前进 → 3(REST) 歇 5s
        """
        s = config.EXPLORE_SEARCH
        self._search_tick += 1
        if self._stuck_cd > 0:
            self._stuck_cd -= 1

        # 卡住检测（刚发过 move/turn 后的第一帧；**带冷却**，见 `_stuck_cd` 注释）
        if (self._search_tick == 1 and self._search_mode in (1, 2)
                and self._stuck_cd <= 0):
            if self._stuck_check(ctx):
                self._stuck_streak += 1
                # 连卡 1~2 次 → 90°；≥3 次 → 掉头 180°。**方向单调（不来回翻）**，
                # 这样净旋转持续累积，最终能扫出墙角/门框那种死角。
                ang = 180 if self._stuck_streak >= 3 else 90
                deg = ang * self._stuck_turn_dir
                self.act(ctx, f"卡住脱离 {deg:+d}°（连卡 {self._stuck_streak} 次）",
                         READY["motion"], ctx.motion.turn_deg, deg)
                self._save_ref(ctx)
                self._search_mode = 2   # ★ 强制前进：立刻验证是否真的脱困（别原地再扫）
                self._search_tick = 0
                self._stuck_cd = int(s.get("stuck_cd", 40))
                return
            self._stuck_streak = 0      # 检查点在动 → 没卡，清零连卡计数

        if self._search_mode == 1:  # SCAN
            if self._search_tick % s["turn_hold"] == 0:
                if self._search_turns < s["max_turns"]:
                    self._save_ref(ctx)
                    self.act(ctx, f"寻路扫描 第{self._search_turns}次",
                             READY["motion"], ctx.motion.turn, s["turn_px"])
                    self._search_turns += 1
                else:
                    ctx.log(f"[Explore] 扫描完成 → 前进")
                    self._search_mode = 2
                    self._search_tick = 0
                    self._search_turns = 0
            return

        if self._search_mode == 2:  # MOVE
            # ⚠️⚠️ 必须是 **== 1**，不是 == 0 —— 这不是笔误：
            #   方法开头就 `self._search_tick += 1`，所以进入 MOVE 的**第一拍恒为 1**
            #   （这也是上面卡住检测用 `_search_tick == 1` 当"刚发过动作"检查点的原因）。
            #   2026-09-29 真机实锤：写成 `== 0` 时 **`寻路前进` 永不可达** ——
            #   一局 210 行日志里 `寻路扫描` 37 次、`寻路前进` **0 次**，
            #   角色在关卡里**只原地转圈、从不迈步**（"卡在室外铁门"的直接成因之一）。
            if self._search_tick == 1:
                # ★★ 2026-09-29「卡死记忆」（A）：真卡住时**不许再往前顶** ——
                #   真机实锤：寻路前进一头撞进死角，看门狗救出来，下一拍又"寻路前进"撞回去。
                #   这里直接**回到 SCAN**（左转扫 + `NavBrain` 重开地图重选方向），
                #   而不是继续按 W。`lock_level=0` 时恒不触发（旧行为不变）。
                if self.push_locked(ctx):
                    self._note_push_lock(ctx, "Explore 取消寻路前进")
                    self._search_mode = 1
                    self._search_tick = 0
                    self._search_turns = 0
                    return
                # ★ 嗅盒生效中 → **按住 shift 跑**（用户：「开了嗅盒要跑动，不然浪费」）
                _run = _sniff_active()
                self.act(ctx, f"寻路前进({self._search_cycle}){'·奔跑' if _run else ''}",
                         READY["motion"], _drive, ctx, 0.0, 1, _run)
                self._save_ref(ctx)
            if self._search_tick >= s["move_ticks"]:
                self._search_cycle += 1
                self._search_tick = 0
                if self._search_cycle >= s["max_cycles"]:
                    ctx.log("[Explore] 三圈扫描完毕，无指引线 → 休息")
                    self._search_mode = 3
                    self._search_cycle = 0
                else:
                    self._search_mode = 1
            return

        if self._search_mode == 3:  # REST
            if _sniff_active():
                # ★ 用户：「开了嗅盒要跑动，不然浪费」→ buff 在烧时**不休息**，立刻继续探索。
                #   原版这里会**站着歇 `rest_ticks` 拍**（≈5s），对限时 buff 是纯浪费。
                ctx.log("[Explore] 嗅盒生效中 → 跳过休息，继续寻路")
                self._search_mode = 1
                self._search_tick = 0
                self._search_turns = 0
                return
            if self._search_tick >= s["rest_ticks"]:
                ctx.log("[Explore] 休息结束 → 重新扫描")
                self._search_mode = 1
                self._search_tick = 0
                self._search_turns = 0
            return

        if self._search_mode == 0:  # IDLE → 首次启动
            ctx.log("[Explore] 线丢失 → 启动主动寻路")
            self._search_mode = 1
            self._search_tick = 0
            self._search_turns = 0
            self._search_cycle = 0


class FollowLine(_Base):
    """指引线跟随（视觉伺服）。线丢了回 Explore。

    用**线的走向**（`dir_norm`）而不是线在屏幕上的位置来决定转向 ——
    走向才代表"目标在哪个方向"。
    """

    name = "FollowLine"
    MAX_TICKS = 400            # 跟太久没进展就回去重判，避免卡死在一个状态
    _ticks = 0

    def enter(self, ctx):
        super().enter(ctx)
        self._ticks = 0
        self._lock_said = False
        self._map_exempt_said = False   # ★「地图开着⇒豁免」去重位（同 Explore，独立位）

    def update(self, ctx):
        # ★ 画面僵死看门狗（用户 2026-09-29：「卡在门的边缘，在那个角度进不去」）——
        #   "顶着门框一路按 W"时指引线**还在画面上**，状态机会一直停在 FollowLine
        #   按着 W 顶到底：画面几乎不动，可 `Explore._stuck_check` 轮不到跑。
        #   ⇒ 这里必须**先**看一眼门狗，真卡住就先自救（退开/掉头/重感知）。
        if self.stall_step(ctx, time.time()):
            return None
        # ★★ 2026-09-29「卡死记忆」（A）：**分级自救不够** —— 真机 17:56:53~17:57:10
        #   实锤：L1/L2/L3 都救过了，可本状态每次一拿回控制权就朝**同一根指引线**
        #   继续按 W → 又顶回同一堵墙，帧差恒 0.05（角色零位移），死循环。
        #   现在：看门狗阶梯到 `lock_level` = **真卡住** ⇒ 本状态**拒绝跟线**：
        #     ① 先松键（键盘有状态，不松手角色会一直往前顶）；
        #     ② 把决策权交还 `Explore`，由它**重开地图重选方向**（而不是继续顶）。
        #   `config.STALL["lock_level"]=0` → 恒 False，旧行为一个字节不变（D006）。
        if self.push_locked(ctx):
            self.release(ctx)                       # ★ 必须先松手，别顶着墙
            self._note_push_lock(ctx, "FollowLine 停止跟线")
            return "Explore"
        p = ctx.perceive()
        # ★ 退出判据用**去抖后**的信号：线被遮挡/短闪断不算丢，别急着回 Explore
        #   （回 Explore 会触发 exit() → release() → 松开 W）。见 core/vision.py::Debounce。
        #   宽限期 ≈1.8s（config.GUIDE_DEBOUNCE.off_k=40）—— 短于此的闪断根本不转移。
        if not ctx.guide_ok():
            return "Explore"
        self._ticks += 1
        if self._ticks > self.MAX_TICKS:
            ctx.log("[FollowLine] 跟线超时 → 回 Explore 重判")
            return "Explore"

        # 宽限期内但**这一帧恰好没看到线**（闪断）→ 什么都不做、**保持当前按键状态**：
        #   `motion.turn()` 是一次性拖动脉冲、不是持续键 ⇒ 按键不变 = 沿最后朝向
        #   **继续直走**（coast），等线回来。绝不能在这里去读 p.guides，它是空的。
        if not p.guides:
            return None

        g = max(p.guides, key=lambda r: r.get("length", 0))
        cmd = vision.servo_command(g, dead_zone=config.GUIDE_SERVO["dead_zone"])
        if abs(cmd) > 0:
            # ★ 用 `_drive` 而不是 `_turn`：跟线必须**一边转一边往前走**，
            #   只转向不按前进键的话线会一直在视野里、人却不动（键盘模型下的坑）。
            with _relative_mouse(ctx, "follow_line"):
                self.act(ctx, f"跟{g['kind']}线转向 {cmd:+.2f} 并前进",
                         READY["motion"], _drive, ctx, cmd, 1)
        else:
            # 朝向已经对了 → 保持直行（按键状态是有状态的，这里别去动它）
            self.act(ctx, f"沿{g['kind']}线直行", READY["motion"], _drive, ctx, 0.0, 1)
        return None


def _dedup_cfg():
    """开箱去重的配置（`config.INTERACT`，可回退）。"""
    it = getattr(config, "INTERACT", {}) or {}
    return (float(it.get("chest_dedup_px", 30.0) or 0.0),
            float(it.get("chest_dedup_sec", 30.0) or 0.0))


def _near_opened_chest(ctx, center, now):
    """`center` 附近、近 `DEDUP_SEC` 秒内**已按过**箱子？（开箱空间去重）"""
    dedup_px, dedup_sec = _dedup_cfg()
    if dedup_px <= 0 or not center:
        return False
    lst = getattr(ctx, "_opened_chests", None) or []
    for (x, y, t) in lst:
        if (abs(float(x) - float(center[0])) <= dedup_px
                and abs(float(y) - float(center[1])) <= dedup_px
                and (now - t) <= dedup_sec):
            return True
    return False


def _record_opened_chest(ctx, center, now):
    """记下按过的箱子位置（挂在 `ctx` 上，跨状态活着、跨局随 ctx 重建而清）。"""
    if not center:
        return
    lst = getattr(ctx, "_opened_chests", None)
    if lst is None:
        lst = []
        try:
            ctx._opened_chests = lst
        except Exception:                                   # noqa: BLE001
            return
    lst.append((float(center[0]), float(center[1]), float(now)))


class Loot(_Base):
    """可交互物（**门 / 箱子**）→ 按 F。由 `Explore` 在 `should_engage()` 为真时切进来。

    ★ 判据全是实拍的、且各自有独立回归：
      · **门**   `hud.DoorPromptReader`（**固定屏位**，字形三模板，空档 [0.534, 1.000]
        → 阈 0.75）。三态语义完全不同：
          `gate` 大门/等待房间门（环转一整圈=进度条，**按完必须等**）
          `indoor_shut` 室内门·未开（按一次把门推开）
          `indoor_opened` 室内门·已开（**禁按** —— 按了会把门又关上，真机实锤）
      · **箱子** `hud.InteractBadgeReader`（**世界锚定** F 徽章，模板匹配，
        空档 [0.605, 0.875] → 阈 0.75）。**21.4ms/次** → 走后台线程（`core.interact.BadgeSampler`）。
      · **护栏** `hud.PickupReader` 节流轮询：拾取面板开着时不碰箱子
        （面板右侧那格 F 徽章会被误检成箱子，真机在 (1582,373) 连按了 22 次）。

    ★★ 触发方式**故意不同**（全项目最容易改错的一处，见 `core.interact.InteractPolicy`）：
       门 = **边沿**（按一次 → 提示不消失就不再按）；箱 = **电平**（徽章还在就按，靠连续点按推进度）。

    ⚠️ 本状态**不会自己造动作**：`should_engage()` 说不该做 → 立刻交还 `Explore`。
       所以"进了 Loot 却什么都不按"的最长停留只有 1 拍，不会卡在这里。
    ⚠️ `READY["interact"]` 目前是 **False** → 这里只会记录意图、不真按 F（D006 灰度）。
    """

    name = "Loot"
    _ticks = 0
    _acts = 0            # 本状态里"决定要按 F"的次数（判断连按无效，见 chest_give_up）
    _chest_gone_at = 0.0
    _post_pickup_logged = False
    _pickup_seen_after_chest = False
    _world_chest_acted = False
    _pickup_gone_at = 0.0
    _chain_anchor_xy = None   # ★ 210342 开箱链：首个箱徽章锚点（新交互位移判定）
    _bag_val_enter = None     # ★ 154123：进入 Loot 时的背包价值（退出前判"已捡进包"）
    _esc_sent = False         # ★ 122816：本状态是否已发过 ESC 取消激活交互
    # ★ 2026-12-06 P0-1（D006 可回退）：假阳性连按 166s + 1s 重入的有界闸状态。
    _enter_at = 0.0           # 本状态进入时刻（update 首拍定锚；enter() 不调 time.time，兼容 mock 时钟）
    _stale_anchor_xy = None   # 非面板箱子徽章的静止锚点（像素）
    _stale_since = 0.0        # 该锚点开始静止的时刻
    _stale_bag_ref = 0        # 静止判定基准背包价值（进 Loot 时 = _bag_val_enter）
    _last_chest_badge_xy = None  # 最近一次非面板箱子徽章坐标（拉黑兜底）
    # ★ 2026-12-07 b30 P0-1（D006 可回退）：折叠「拾取列表」按 H 展开的配额/节流。
    _unfold_h_presses = 0     # 本次 Loot 已按 H 展开次数（上限 chest_unfold_pickup_h_max）
    _last_unfold_h = 0.0      # 上次按 H 的时刻（节流 0.8s，防连按把面板又折叠回去）
    # ★ 2026-12-12 TODO-1212（D006 可回退）：贴身紫箱无 [F]/可拾取 的后撤/侧移重试。
    _reposition = None        # core.interact.ChestRepositionPolicy（惰性建，enter 复位）
    _committed_chest = False  # 进入 Loot 时是否确有紫箱目标（Q 票据 / 入态徽章）

    @property
    def MAX_TICKS(self):
        return int(config.INTERACT.get("loot_max_ticks", 200))

    @property
    def GIVE_UP(self):
        return int(config.INTERACT.get("chest_give_up", 6))

    def _leave_explore(self, ctx, why="", allow_stay=True):
        # ★ 2026-12-01 122816：本状态按过箱子 F 后异常交还 Explore 前，
        # 先经 `_Base.act()` 闸发 ESC 取消仍激活的交互（右上角「取消 ESC」），
        # 否则角色会被锁在开箱进度交互里，后续 WASD 全失效（D006 可回退）。
        it_cfg = getattr(config, "INTERACT", {}) or {}
        # ★ 2026-12-16 b39（D006 可回退）：即使先前误把面板区 F 徽章当作已出拾取面板
        #   （`_pickup_seen_after_chest=True`），若退出 Loot 前当前真帧右上角仍直接显示
        #   「取消 ESC」且无拾取列表，说明交互仍被锁，必须强制按 ESC 解锁，绝不把锁态带回 Explore。
        if (
            bool(it_cfg.get("chest_cancel_esc_prompt_override_enabled", False))
            and self._acts > 0
            and not self._esc_sent
        ):
            frame = getattr(ctx, "frame", None)
            has_cancel = False
            if isinstance(frame, np.ndarray) and frame.size > 0:
                try:
                    from core import hud
                    pr = hud.PickupReader().read(frame)
                    has_cancel = hud.pickup_has_cancel_esc(pr)
                except Exception:                      # noqa: BLE001
                    has_cancel = False
            if has_cancel:
                self.act(ctx, "按ESC(取消开箱交互)", READY["interact"],
                         ctx.inp.key_tap, "esc")
                self._esc_sent = True
                self._pickup_seen_after_chest = False
                ctx.log(f"[Loot] 退出前实检「取消 ESC」提示 → 强制按 ESC 解锁（{why or '异常退出'}）")
                return "Explore"
        if (
            bool(it_cfg.get("chest_cancel_esc_on_exit_enabled", False))
            and self._acts > 0
            and not self._pickup_seen_after_chest
            and not self._esc_sent
        ):
            # ★ 154123：背包价值较进入 Loot 时已涨 ⇒ 物品其实已捡进包，
            #   直接确认已拾取，**绝不误按 ESC**（ESC 会弹出游戏设置页）。
            if bool(it_cfg.get("chest_bag_delta_confirm_enabled", False)):
                inc, base_v, now_v = self._bag_value_increased(ctx)
                if inc:
                    self._pickup_seen_after_chest = True
                    ctx.log(f"[Loot] 退出前检测到背包价值已增（{base_v}→{now_v}）"
                            f"→ 确认已拾取，免按 ESC")
                    return "Explore"
            # ★ 2026-12-07 b30 P0-1（D006 可回退）：**按 ESC 前先查拾取面板/折叠表头**。
            #   第 2 箱 6.5s 早按 ESC 把刚弹出的「拾取列表」折叠（001354 L806-833）。
            #   命中「可拾取」→ 确认已拾取、免 ESC；命中折叠表头 → 按 H 展开并**留在
            #   Loot**（return None），把展开后的面板捡完再走。
            #   D006：chest_esc_skip_if_pickup_panel_enabled=False ⇒ 逐字节旧行为。
            if bool(it_cfg.get("chest_esc_skip_if_pickup_panel_enabled", False)):
                pol = _policy(ctx)
                p_open = bool(getattr(pol, "_pickup_open", False))
                p_folded = bool(getattr(pol, "_pickup_folded", False))
                if not (p_open or p_folded):
                    # 面板结论可能来自旧帧（poll 节流 0.4~2s）→ 用当前帧补查一次
                    # （仅真实非空 ndarray 才跑 OCR；mock 桩跳过，绝不抛异常）。
                    frame = getattr(ctx, "frame", None)
                    if isinstance(frame, np.ndarray) and frame.size > 0:
                        try:
                            from core import hud
                            r = hud.PickupReader().read(frame)
                            p_open = bool(r.get("found"))
                            p_folded = bool(r.get("folded"))
                        except Exception:              # noqa: BLE001
                            pass
                if p_open:
                    self._pickup_seen_after_chest = True
                    try:
                        pol._pickup_open = True
                        pol._pickup_polled = 0.0
                    except Exception:                  # noqa: BLE001
                        pass
                    ctx.log("[Loot] 退出前检出「可拾取」面板 → 免按 ESC")
                    return "Explore"
                if p_folded:
                    h_max = max(0, int(it_cfg.get("chest_unfold_pickup_h_max", 2) or 0))
                    if (allow_stay
                            and bool(it_cfg.get("chest_unfold_pickup_h_enabled", False))
                            and self._unfold_h_presses < h_max):
                        self.act(ctx, "按H(展开拾取列表)", READY["interact"],
                                 ctx.inp.key_tap, "h")
                        self._unfold_h_presses += 1
                        self._last_unfold_h = time.time()
                        pol._pickup_polled = 0.0
                        pol._pickup_folded = False
                        ctx.log("[Loot] 退出前检出折叠「拾取列表」→ 按 H 展开，免按 ESC")
                        return None
                    ctx.log("[Loot] 退出前检出折叠「拾取列表」（%s）→ 免按 ESC"
                            % ("超限退出" if not allow_stay else "展开额度已用尽"))
                    return "Explore"
            self.act(ctx, "按ESC(取消开箱交互)", READY["interact"], ctx.inp.key_tap, "esc")
            self._esc_sent = True
            ctx.log(f"[Loot] 交还 Explore 前按 ESC 取消激活交互（{why or '异常退出'}）")
        return "Explore"

    def _leave_abnormal_timeout(self, ctx, pol, now, why, center=None):
        """★ 2026-12-06 P0-1（D006 可回退）：Loot **异常超限**退出的统一出口。

        10:28 局实锤：假阳性 F 徽章连按 166s；拍数上限退出既没 `give_up(now)`
        也无坐标冷却 ⇒ 1s 又重入同一箱。这里分三种情况：
          ① 已确认拾取（`_pickup_seen_after_chest`）→ 不拉黑、不按 ESC
             （`_leave_explore` 保证），仅按开关 `give_up` 防重入死循环；
          ② 未确认拾取但背包价值已涨 → 物品其实已入包，同样不拉黑、不按 ESC；
          ③ 确认无进度（假阳性/超时卡死）→ 拉黑该徽章坐标 + 按开关 `give_up`。
        `center`：优先使用最近一次非面板箱子徽章坐标（`_last_chest_badge_xy` 兜底）。
        """
        it_cfg = getattr(config, "INTERACT", {}) or {}
        _give_up_on_timeout = bool(
            it_cfg.get("loot_give_up_on_timeout_enabled", False))
        if self._pickup_seen_after_chest:
            if _give_up_on_timeout and callable(getattr(pol, "give_up", None)):
                pol.give_up(now)
            return self._leave_explore(ctx, why, allow_stay=False)
        if bool(it_cfg.get("chest_bag_delta_confirm_enabled", False)):
            inc, base_v, now_v = self._bag_value_increased(ctx)
            if inc:
                self._pickup_seen_after_chest = True
                ctx.log(f"[Loot] 超限退出前检测到背包价值已增（{base_v}→{now_v}）"
                        f"→ 确认已拾取，不拉黑、不按 ESC")
                if _give_up_on_timeout and callable(getattr(pol, "give_up", None)):
                    pol.give_up(now)
                return self._leave_explore(ctx, why, allow_stay=False)
        bl_sec = float(it_cfg.get("chest_blacklist_sec", 0.0) or 0.0)
        bl_px = float(it_cfg.get("chest_blacklist_px", 45.0) or 0.0)
        target_xy = (center or self._last_chest_badge_xy
                     or self._stale_anchor_xy or self._chain_anchor_xy)
        if (bl_sec > 0.0 and bl_px > 0.0 and target_xy
                and callable(getattr(pol, "blacklist_chest", None))):
            try:
                pol.blacklist_chest(target_xy, now=now, sec=bl_sec, px=bl_px)
                ctx.log("[Loot] 假阳性/超时拉黑徽章坐标 (%.0f,%.0f) ±%.0fpx，冷却 %.0fs"
                        % (float(target_xy[0]), float(target_xy[1]), bl_px, bl_sec))
            except Exception:                       # noqa: BLE001
                pass
        if _give_up_on_timeout and callable(getattr(pol, "give_up", None)):
            pol.give_up(now)
        return self._leave_explore(ctx, why, allow_stay=False)

    # ---------------- TODO-1212：贴身紫箱无按钮 → 后撤/侧移有界重试 ----------------
    def _reposition_check(self, ctx, pol, p, badge, badge_in_panel, hint, now):
        """贴身无提示：后撤/侧移有界重试闭环（D006 可回退）。

        返回值口径：
          · None     = 未介入，继续既有判据；
          · "stay"   = 本拍已发移动步，留停等下一拍重抓帧重检；
          · 状态名   = 已退出 Loot（转下一目标）。

        介入条件（全部满足）：进入时确有紫箱目标、尚未按过箱子 F、未见拾取面板、
        无门提示、无徽章/面板区徽章。每步移动后下一拍重抓帧重检；步数用尽仍无
        提示 → 记 `chest_no_prompt` 诊断、转下一目标。动作一律走 `self.act()` 闸门。
        """
        it_cfg = getattr(config, "INTERACT", {}) or {}
        if not bool(it_cfg.get("chest_reposition_enabled", False)):
            return None
        if not self._committed_chest:
            return None
        if self._acts > 0 or self._pickup_seen_after_chest:
            return None
        if bool((p.door or {}).get("present")):
            return None
        if bool(getattr(pol, "_pickup_open", False)):
            return None
        has_badge = (isinstance(badge, dict) and badge.get("found")
                     and badge.get("center"))
        if has_badge or badge_in_panel:
            return None

        from core.interact import ChestRepositionPolicy
        if self._reposition is None:
            side_hint = ChestRepositionPolicy.side_hint_from_badge(badge)
            if not side_hint and isinstance(hint, dict) and hint.get("badge"):
                side_hint = ChestRepositionPolicy.side_hint_from_badge(hint["badge"])
            self._reposition = ChestRepositionPolicy(
                max_steps=int(it_cfg.get("chest_reposition_max_steps", 3) or 0),
                retreat_sec=float(it_cfg.get("chest_reposition_retreat_sec", 0.35) or 0.0),
                side_sec=float(it_cfg.get("chest_reposition_side_sec", 0.2) or 0.0),
                side_hint=side_hint,
                log=ctx.log,
            )
        rep = self._reposition
        plan = rep.plan()
        if plan is None:
            # 步数用尽仍无提示 → 记诊断、转下一目标。
            # ⚠️ 禁止原地长按 F；禁止空按后不记诊断直接放弃。
            try:
                ctx._chest_no_prompt_count = int(
                    getattr(ctx, "_chest_no_prompt_count", 0)) + 1
            except Exception:                      # noqa: BLE001
                pass
            ctx.log("[Loot] chest_no_prompt: 后撤/侧移 %d 步后仍无 [F]/可拾取面板"
                    " → 转下一目标" % rep.attempts)
            if callable(getattr(pol, "give_up", None)):
                pol.give_up(now)
            return self._leave_explore(ctx, "贴身无按钮(chest_no_prompt)")

        label = "后撤 S" if plan["kind"] == "retreat" else "侧移 %s" % plan["key"].upper()
        sent = self.act(ctx, "贴身无按钮：%s %.2fs" % (label, plan["sec"]),
                        READY["motion"], self._reposition_pulse, ctx,
                        plan["key"], plan["sec"])
        if sent:
            rep.advance()
        return "stay"

    def _reposition_pulse(self, ctx, key, sec):
        """按住单个 WASD 键一小步（后撤/侧移），结束兜底松键。

        仅走 motion / 键盘通道；不发转向、不发 F。松键属清理动作，异常也必须执行。
        """
        inp = getattr(ctx, "inp", None)
        motion = getattr(ctx, "motion", None)
        pending = []
        try:
            if motion is not None:
                motion.move(forward=int("w" == key) - int("s" == key),
                            strafe=int("d" == key) - int("a" == key), run=False)
            else:
                if inp is None:
                    raise RuntimeError("贴身重试移动缺少输入通道")
                inp.key_down(key)
                pending.append(key)
            deadline = time.monotonic() + max(0.0, float(sec))
            while time.monotonic() < deadline:
                quota = getattr(ctx, "quota", None)
                allowed = quota.can_act()[0] if quota is not None else True
                if not allowed:
                    break
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        finally:
            if motion is not None:
                try:
                    motion.stop()
                except Exception:              # noqa: BLE001
                    pass
            if inp is not None:
                for k in pending:
                    try:
                        inp.key_up(k)
                    except Exception:          # noqa: BLE001
                        pass

    def enter(self, ctx):
        super().enter(ctx)
        self._ticks = 0
        self._acts = 0
        self._chest_gone_at = 0.0
        self._post_pickup_logged = False
        self._pickup_seen_after_chest = False
        self._world_chest_acted = False
        self._pickup_gone_at = 0.0
        self._chain_anchor_xy = None
        self._esc_sent = False
        # ★ 2026-12-06 P0-1：三重有界闸的每局/每次进入复位。
        #   ⚠️ `_enter_at` 在 `update()` 首拍才锚定 —— 既有测试在 mock 时钟**之前**
        #     调 `enter()`；这里调 `time.time()` 会让真实时刻 > 桩时刻，墙钟闸立刻误触发。
        self._enter_at = 0.0
        self._stale_anchor_xy = None
        self._stale_since = 0.0
        self._last_chest_badge_xy = None
        # ★ 2026-12-07 b30 P0-1：折叠「拾取列表」展开配额/节流每次进入复位。
        self._unfold_h_presses = 0
        self._last_unfold_h = 0.0
        # ★ 2026-12-12 TODO-1212：重试策略与「确有紫箱目标」标记每次进入复位。
        self._reposition = None
        hint = getattr(ctx, "q_loot_badge", None)
        badge0 = ctx.badge() if callable(getattr(ctx, "badge", None)) else None
        self._committed_chest = bool(
            (isinstance(hint, dict) and hint.get("badge"))
            or (isinstance(badge0, dict) and badge0.get("found") and badge0.get("center"))
        )
        # ★ 154123：记下进入时的背包价值（只读 ctx.backpack_peak，零成本；不做 OCR）。
        peak = getattr(ctx, "backpack_peak", None)
        self._bag_val_enter = (int(peak)
                               if (isinstance(peak, (int, float))
                                   and not isinstance(peak, bool)) else None)
        self._stale_bag_ref = int(self._bag_val_enter) if self._bag_val_enter is not None else 0

    @staticmethod
    def _is_panel_f_badge(frame, center, box):
        """徽章中心是否落在「可拾取」面板右侧 `[F]` 按钮框内。

        ★ 154123：箱门初开、面板刚弹出时，面板右侧那格 `[F]` 会被
          `InteractBadgeReader` 误检成 `chest` 徽章、并在 0.3s 内被按掉收起
          （`poll_pickup` 来不及看到）→ 用它把这次"假箱子"认成**拾取**。
        坐标按 `(1920, 1080)` 基准对 `frame` 实际尺寸等比换算。
        """
        if not center or len(center) < 2 or not box or len(box) < 4:
            return False
        try:
            cx, cy = float(center[0]), float(center[1])
            x1, y1, x2, y2 = [float(v) for v in box[:4]]
        except (TypeError, ValueError):
            return False
        try:
            h, w = float(frame.shape[0]), float(frame.shape[1])
        except (AttributeError, TypeError, ValueError, IndexError):
            h = w = 0.0
        if w > 0.0 and h > 0.0:
            x1 *= w / 1920.0
            x2 *= w / 1920.0
            y1 *= h / 1080.0
            y2 *= h / 1080.0
        return bool(min(x1, x2) <= cx <= max(x1, x2)
                    and min(y1, y2) <= cy <= max(y1, y2))

    def _bag_value_increased(self, ctx):
        """背包价值是否较进入 Loot 时上涨（= 物品已真正捡进背包）。

        ★ 154123：返回 `(increased, base, now)`；`now` 读不出时为 `None`。
          只用 `ctx.backpack_peak`（零成本）；仅当 `ctx.frame` 是**真实非空**
          `numpy.ndarray` 时才花一次 `BackpackReader` OCR（mock 测试不触发）。
        """
        base = (int(self._bag_val_enter)
                if (isinstance(self._bag_val_enter, (int, float))
                    and not isinstance(self._bag_val_enter, bool)) else 0)
        peak = getattr(ctx, "backpack_peak", None)
        if (isinstance(peak, (int, float)) and not isinstance(peak, bool)
                and int(peak) > base):
            return True, base, int(peak)
        frame = getattr(ctx, "frame", None)
        if isinstance(frame, np.ndarray) and frame.size > 0:
            try:
                from core import hud
                val = hud.BackpackReader().read(frame)
            except Exception:                      # noqa: BLE001
                val = None
            if (isinstance(val, (int, float)) and not isinstance(val, bool)
                    and int(val) > base):
                # ★★★ 2026-12-07 b31 P0-3（D006 可回退）：单帧 OCR 毛刺闸 ★★★
                #   单帧突增 > `bag_value_max_single_jump` 视为误读：不写
                #   `ctx.backpack_peak`、不算「已捡进背包」。False = 旧立即 max。
                _exp = getattr(config, "EXPLORE", {}) or {}
                guard_on = bool(_exp.get("bag_value_spike_guard_enabled", True))
                try:
                    max_jump = int(_exp.get("bag_value_max_single_jump", 80000) or 0)
                except (TypeError, ValueError):
                    max_jump = 0
                if guard_on and max_jump > 0 and (int(val) - base) > max_jump:
                    ctx.log("[Loot] 背包价值单帧突增异常 %d→%d（>%d）→ 忽略毛刺"
                            % (base, int(val), max_jump))
                    return False, base, None
                try:
                    ctx.backpack_peak = max(base, int(val))
                except Exception:                  # noqa: BLE001
                    pass
                return True, base, int(val)
        return False, base, None

    def _is_statue(self, ctx):
        """**绿4 雕像**？（区域识别）—— 雕像是「等外圈解锁」，不是「连按箱子」。

        ⚠️ 识别**不确定**（相似度 < 0.70）⇒ 返回 False（不硬认，走箱子分支）。
        """
        try:
            from core.region_nav import RegionNav
            if getattr(self, "_region_nav", None) is None:
                self._region_nav = RegionNav()
            rid, _d, ok = self._region_nav.locate(getattr(ctx, "frame", None))
            return bool(ok and rid == "绿4")
        except Exception:                                  # noqa: BLE001
            return False

    def update(self, ctx):
        self._ticks += 1
        pol = _policy(ctx)
        p = ctx.perceive()
        now = time.time()
        # ★ 2026-12-06 P0-1：墙钟闸首拍定锚（enter() 不调 time.time，兼容 mock 时钟）。
        if self._enter_at <= 0.0 or now < self._enter_at:
            self._enter_at = now
        # ★ 2026-11-25：Q 扫描交接的一次性徽章票据。Q_APPROACH 当拍读到的
        #   badge 可能比 Loot 第一拍的 BadgeSampler 新 0.5~1.5s；没有这张
        #   票据时，run7 出现过“Q 找到木箱 → 进 Loot → 立刻回 Explore”0 次 F。
        badge = ctx.badge()
        hint = getattr(ctx, "q_loot_badge", None)
        if isinstance(hint, dict) and hint.get("badge"):
            age = now - float(hint.get("at") or 0.0)
            if (not (badge or {}).get("found")) and age <= 2.0:
                badge = hint["badge"]
                ctx.log("[Loot] 使用 Q 交接徽章（%.2fs 前）→ 不再空手退出" % age)
            try:
                setattr(ctx, "q_loot_badge", None)
            except Exception:                          # noqa: BLE001
                pass

        # 「可拾取」面板开着时，面板右侧那格 F 徽章会被误检成箱子（真机踩过 22 次）
        it_cfg = getattr(config, "INTERACT", {}) or {}
        # ★ 154123：面板右侧 `[F]` 徽章防呆 —— 命中面板区徽章即确认「已见拾取面板」。
        _panel_confirm_on = bool(it_cfg.get("chest_panel_badge_confirm_enabled", False))
        _panel_box = tuple(it_cfg.get("chest_panel_badge_box",
                                      (1530, 330, 1625, 420)) or (1530, 330, 1625, 420))
        _badge_in_panel = bool(
            _panel_confirm_on
            and isinstance(badge, dict)
            and badge.get("found")
            and self._is_panel_f_badge(getattr(ctx, "frame", None),
                                       badge.get("center"), _panel_box)
        )
        post_wait = float(it_cfg.get("chest_post_pickup_wait_sec", 0.0) or 0.0)
        # ★ 210342 开箱链：仅提高连按上限 + 新徽章位移重置计数；不改 post_wait（保持 D006 零宽限语义）。
        _chain_on = bool(it_cfg.get("chest_chain_enabled", False))
        _no_giveup = bool(it_cfg.get("chest_progress_no_giveup_enabled", False))
        fast_poll = float(it_cfg.get("chest_post_pickup_poll_sec", 0.0) or 0.0)
        use_fast_poll = bool(
            self._acts > 0
            and post_wait > 0.0
            and fast_poll > 0.0
            and pol.pickup_enabled
            and not getattr(pol, "_pickup_disabled", False)
        )
        if use_fast_poll:
            try:
                pol.poll_pickup(ctx.frame, now, interval=fast_poll)
            except TypeError:
                pol.poll_pickup(ctx.frame, now)
        else:
            pol.poll_pickup(ctx.frame, now)
        # ★ 154123：命中面板区 F 徽章 ⇒ 立即以 interval=0.0 重查一次面板，
        #   让 `pol._pickup_open` 在 `pol.decide(...)` 之前同步刷新（跳过节流）。
        if (
            _badge_in_panel
            and pol.pickup_enabled
            and not getattr(pol, "_pickup_disabled", False)
        ):
            try:
                pol.poll_pickup(ctx.frame, now, interval=0.0)
            except TypeError:
                pol.poll_pickup(ctx.frame, now)
        # ★ 2026-12-07 b30 P0-1（D006 可回退）：检出**折叠**「拾取列表」表头 → 按 H 展开。
        #   第 2 箱 6.5s 早按 ESC 把刚弹出的面板折叠成表头（journal_20261207_001354.log
        #   L806-833）；折叠态 `可拾取/拾取全部` 两个 key 都不命中（found=False），
        #   只有 `PickupReader.read()["folded"]` 能识别。这张表只由 Loot 在开箱后处理，
        #   `should_engage/decide` 绝不据此触发（避免 Explore 对着折叠表头原地进 Loot）。
        if (
            bool(it_cfg.get("chest_unfold_pickup_h_enabled", False))
            and self._acts > 0
            and not getattr(pol, "_pickup_open", False)
            and getattr(pol, "_pickup_folded", False)
        ):
            h_max = max(0, int(it_cfg.get("chest_unfold_pickup_h_max", 2) or 0))
            if self._unfold_h_presses < h_max and (now - self._last_unfold_h) >= 0.8:
                self.act(ctx, "按H(展开拾取列表)", READY["interact"],
                         ctx.inp.key_tap, "h")
                self._unfold_h_presses += 1
                self._last_unfold_h = now
                self._pickup_gone_at = 0.0
                pol._pickup_polled = 0.0      # 下一拍立即重查面板（不等 pickup_poll 节流）
                pol._pickup_folded = False     # 已按 H，先按"已展开"处理；下拍再看真值
                ctx.log("[Loot] 检出折叠「拾取列表」→ 按 H 展开（%d/%d）"
                        % (self._unfold_h_presses, h_max))
                return None
        if self._acts > 0 and getattr(pol, "_pickup_open", False):
            self._pickup_seen_after_chest = True
            self._chest_gone_at = 0.0
            self._pickup_gone_at = 0.0

        # ★ 2026-12-12 TODO-1212（D006 可回退）：贴身紫箱无 [F]/可拾取 → 后撤/侧移
        #   有界重试。接在既有门/面板/徽章判据之后、decide 面板识别之前；不另起状态机。
        _repos = self._reposition_check(ctx, pol, p, badge, _badge_in_panel, hint, now)
        if _repos == "stay":
            return None
        if _repos is not None:
            return _repos

        d = pol.decide(p.door, badge, now)
        acted = False
        chain_moved = False
        if d["act"]:
            acted = True
            # ★★★★★ 2026-10-05：**绿4 雕像 = 等外圈解锁**（不是连按箱子）★★★★★
            #   用户流程 01→05：到雕像按 F → **等外圈转一圈**（流程 04，解锁完成的关键）
            #   → 走几步 → 开 G → 刷了宝箱就去开、没刷就继续走 153 点路线。
            #   ⚠️ 现有 `decide` 把雕像 F 徽章当**箱子**（连按推进度）—— 语义不同：
            #      **连按会打断解锁进度**（同门的教训）⇒ 雕像走**独立分支**。
            if d["target"] == "chest" and self._is_statue(ctx):
                from core import statue
                statue.interact_statue(ctx, self.act, log=ctx.log)
                return self._leave_explore(ctx, "雕像解锁完成")
            # ★★★★★ 2026-10-05 凌晨：**开箱空间去重**（产出链真因）★★★★★
            #   真机实锤（HANDOFF ⑤b）：`_p10` **Loot 29 次**却与 `_p9`（4 次）同为
            #   背包 **1200** ⇒ **重复按 F 是空转**；对照 `run_gpu_test`（Loot 13 次 →
            #   **18000**，开箱位置各不相同）⇒ **开箱位置去重**是产出主线的关键。
            #   ⚠️ **可回退**（D006）：`chest_dedup_px<=0` ⇒ 关闭去重（旧行为）。
            if d["target"] == "chest":
                _b = ctx.badge() or {}
                _c = _b.get("center")
                if _c and _near_opened_chest(ctx, _c, now):
                    _dpx, _dsec = _dedup_cfg()
                    ctx.log(f"[Loot] 箱子位置 ({_c[0]:.0f},{_c[1]:.0f}) 近 {_dsec:.0f}s "
                            f"内已按过 → **跳过**（防重复按 F 空转）")
                    return None
            self.act(ctx, d["label"], READY["interact"], ctx.inp.key_tap, "f")
            # ★ 2026-12-06（b21）P0-A：EntryNode 失败交还 Explore 后，Loot 可能已把
            #   大门按开（`kind="gate"`）—— 记下这次按 F 的时刻；Explore 兜底态下
            #   等 `explore_indoor_recover_delay_sec` 后再开图只读确认"已在室内"，
            #   一旦确认就置 `entry_node_done=True` 激活 GlobalRoute（11:53 局
            #   正是"人已进楼但 done 永远 False，GlobalRoute 整局 1 拍未启"）。
            #   只在"尚未确认进楼"时记；正常进楼路径不产生任何额外动作/开销。
            if (d["target"] == "door"
                    and not bool(getattr(ctx, "entry_node_done", False))):
                try:
                    _door_now = p.door or {}
                except Exception:                          # noqa: BLE001
                    _door_now = {}
                if isinstance(_door_now, dict) and _door_now.get("kind") == "gate":
                    try:
                        ctx._explore_gate_f_at = now
                    except Exception:                      # noqa: BLE001
                        pass
            # ⚠️ 只数**箱子**的连按（`_acts` 的语义是"开箱连按了几次"）。
            #   2026-10-01：加了拾取之后，若仍对所有动作都 `+= 1`，
            #   则「拾取 6 次 → 遇到箱子」会**立刻**触发 `GIVE_UP` 而白收手。
            #   （拾取自己的收手逻辑在 `InteractPolicy.decide` 里，用另一套计数。）
            if d["target"] == "chest":
                # ★ 210342 开箱链：新徽章位移>chest_chain_new_badge_px 视为「开启箱子的新
                #   交互」→ 重置连按计数（fresh chain），不因旧 6 次阈值误判假阳收手。
                if _chain_on:
                    _cc = (badge or {}).get("center")
                    _new_px = float(it_cfg.get("chest_chain_new_badge_px", 120.0) or 0.0)
                    if _cc:
                        if self._chain_anchor_xy is None:
                            self._chain_anchor_xy = (float(_cc[0]), float(_cc[1]))
                        else:
                            _dx = float(_cc[0]) - self._chain_anchor_xy[0]
                            _dy = float(_cc[1]) - self._chain_anchor_xy[1]
                            if (_dx * _dx + _dy * _dy) > (_new_px * _new_px):
                                self._acts = 0
                                self._chain_anchor_xy = (float(_cc[0]), float(_cc[1]))
                                chain_moved = True
                                ctx.log("[Loot] 开箱链：检出位移新交互徽章 → 重置连按计数")
                self._acts += 1
                self._post_pickup_logged = False
                _require_prior = bool(
                    it_cfg.get("chest_panel_badge_require_prior_chest_enabled", False)
                )
                _allow_panel_confirm = (
                    not _require_prior
                    or bool(getattr(pol, "_pickup_open", False))
                    or bool(self._world_chest_acted)
                    or self._acts >= 2
                )
                if _badge_in_panel and _allow_panel_confirm:
                    # ★ 154123：面板区 F 徽章被误检成 chest —— 这次按下实际是「拾取」。
                    #   只许把 `_pickup_seen_after_chest` 置 True（**绝不**改回 False），
                    #   否则会空等 post_wait 并在退出时误按 ESC 弹出游戏设置页。
                    if not self._pickup_seen_after_chest:
                        ctx.log("[Loot] 命中「可拾取」面板区 F 徽章 → 标记已见拾取面板"
                                "（防空等与误按 ESC）")
                    self._pickup_seen_after_chest = True
                    self._chest_gone_at = 0.0
                    self._pickup_gone_at = 0.0
                elif _badge_in_panel:
                    # ★ 2026-12-31 b87：尚无前置世界开箱且 OCR 未见拾取面板时，
                    #   不凭坐标直接跳过 post_wait/min_total，避免首按真宝箱提前退出。
                    ctx.log("[Loot] 面板区 F 徽章但无前置开箱且 OCR 未见拾取面板 → 按开箱留等续按")
                    self._chest_gone_at = 0.0
                    self._pickup_seen_after_chest = False
                    self._pickup_gone_at = 0.0
                else:
                    self._world_chest_acted = True
                    self._chest_gone_at = 0.0
                    self._pickup_seen_after_chest = False
                    self._pickup_gone_at = 0.0
                _record_opened_chest(ctx, (ctx.badge() or {}).get("center"), now)
                _give = (int(it_cfg.get("chest_chain_max_acts", 12) or 12)
                         if _chain_on else self.GIVE_UP)
                if _chain_on and _no_giveup:
                    if self._acts == _give:
                        ctx.log(
                            f"[Loot] 开箱进度条靠连续 F 推满 → 已按 {self._acts} 次不按固定次数收手，"
                            "继续到徽章消失/「可拾取」面板/拍数上限"
                        )
                elif self._acts >= _give:
                    ctx.log(f"[Loot] 连按 {self._acts} 次箱子仍在 → 判定「这一下没用」"
                            f"（可能还不够近 / 是假阳性）→ 收手 {pol.give_up_sec:.0f}s")
                    pol.give_up(now)
                    return self._leave_explore(ctx, "连按次数上限收手")
            elif d["target"] == "pickup" and self._acts > 0:
                self._pickup_seen_after_chest = True
                self._chest_gone_at = 0.0
                self._pickup_gone_at = 0.0
        elif d["why"] and self._ticks % 20 == 1:
            ctx.log(f"[Loot] {d['why']}")

        # ★★★★★ 2026-12-06 P0-1（D006 全可回退）：非面板箱子徽章的「静止无进度」计时 ★★★★★
        #   10:28 局假阳性徽章 @1255,652 一直静止、背包零增长，旧逻辑却按满 320 拍（166s）。
        #   面板/门/徽章消失/已确认拾取一律清零；徽章位移 > chest_stale_badge_px
        #   或背包价值上涨（真箱已入包）都重置静止起点 —— 绝不误杀真紫箱。
        _stale_reset = bool(
            self._pickup_seen_after_chest
            or _badge_in_panel
            or bool((p.door or {}).get("present"))
            or not (isinstance(badge, dict) and badge.get("found") and badge.get("center"))
        )
        if _stale_reset:
            self._stale_anchor_xy = None
            self._stale_since = 0.0
        else:
            bx, by = float(badge["center"][0]), float(badge["center"][1])
            self._last_chest_badge_xy = (bx, by)
            _peak = getattr(ctx, "backpack_peak", None)
            if (isinstance(_peak, (int, float)) and not isinstance(_peak, bool)
                    and int(_peak) > int(self._stale_bag_ref)):
                self._stale_bag_ref = int(_peak)
                self._stale_anchor_xy = (bx, by)
                self._stale_since = now
            if chain_moved:
                # 开箱链：位移新交互徽章 = 链在推进，不算「静止假阳性」。
                self._stale_anchor_xy = (bx, by)
                self._stale_since = now
            if self._acts > 0:
                if self._stale_anchor_xy is None:
                    self._stale_anchor_xy = (bx, by)
                    self._stale_since = now
                else:
                    stale_px = float(it_cfg.get("chest_stale_badge_px", 12.0) or 0.0)
                    _dx = bx - self._stale_anchor_xy[0]
                    _dy = by - self._stale_anchor_xy[1]
                    if (stale_px > 0.0
                            and (_dx * _dx + _dy * _dy) > stale_px * stale_px):
                        self._stale_anchor_xy = (bx, by)
                        self._stale_since = now

        # ★ 2026-12-06 P0-1 退出门禁①：同一静止徽章、已按箱子 F>=2 次、无面板/无背包增量
        #   ≥ chest_stale_badge_sec ⇒ 判假阳性提前收手（预留一次实时 OCR 复核防误杀）。
        stale_sec = float(it_cfg.get("chest_stale_badge_sec", 0.0) or 0.0)
        if (stale_sec > 0.0
                and self._acts >= 2
                and not self._pickup_seen_after_chest
                and self._stale_since > 0.0
                and (now - self._stale_since) >= stale_sec):
            _inc, _base_v, _now_v = self._bag_value_increased(ctx)
            if (_inc and _now_v is not None
                    and int(_now_v) > int(self._stale_bag_ref)):
                # 实时 OCR 背包已涨而 backpack_peak 还没更新 → 不早停，重置起点。
                self._stale_bag_ref = int(_now_v)
                self._stale_since = now
            else:
                ctx.log(
                    "[Loot] 同一徽章静止 %.1fs（位移≤%.0fpx，已按 %d 次无进度）→ 判定假阳性收手"
                    % (now - self._stale_since, float(it_cfg.get("chest_stale_badge_px", 12.0) or 0.0),
                       self._acts))
                return self._leave_abnormal_timeout(
                    ctx, pol, now, "静止徽章无进度(假阳性)",
                    center=self._last_chest_badge_xy or self._stale_anchor_xy)

        # ★ 2026-12-06 P0-1 退出门禁②：墙钟总时长上限（实机 ~1.9Hz 下 320 拍 = 166s）。
        max_sec = float(it_cfg.get("loot_max_sec", 0.0) or 0.0)
        if max_sec > 0.0 and (now - self._enter_at) >= max_sec:
            ctx.log("[Loot] 在 Loot 停留 %.1fs 达时间上限（%.1fs，%d 拍）→ 交还 Explore"
                    % (now - self._enter_at, max_sec, self._ticks))
            return self._leave_abnormal_timeout(ctx, pol, now, "Loot 时间上限")

        if self._ticks >= self.MAX_TICKS:
            ctx.log(f"[Loot] 待了 {self._ticks} 拍仍未结束 → 交还 Explore")
            return self._leave_abnormal_timeout(ctx, pol, now, "Loot 拍数上限")
        # 已经没有可做的事了 → 立刻交还（避免 Explore↔Loot 之间空转）
        # ★ 2026-11-25：只有**箱子** F 后多留一拍（等开箱动画/BadgeSampler 刷新）；
        #   门的边沿语义不变 —— 门按过就回 Explore，绝不在这里反复开/关门。
        # ★ 2026-11-29：开箱后 F 徽章一旦消失，不能 1s 就退回 Explore：箱盖动画与
        #   「可拾取」面板弹出需要 ~1~2.5s，且 pickup_poll=2.0s 来不及重查。
        #   在 post_wait 窗口内留停并快轮询（fast_poll），捡完再交还 Explore（D006 可回退）。
        acted_chest = bool(acted and d.get("target") == "chest")
        if not pol.should_engage(p.door, badge, now) and not acted_chest:
            suppressed = now < float(getattr(pol, "_suppress_until", 0.0) or 0.0)
            # ★ 2026-12-07 b32 P0-1：本次退出是否由「post_wait 空等超时」触发。
            _post_wait_empty_expired = False
            can_wait_pickup = bool(
                self._acts > 0
                and post_wait > 0.0
                and pol.pickup_enabled
                and not getattr(pol, "_pickup_disabled", False)
                and getattr(ctx, "frame", None) is not None
                and not suppressed
            )
            if can_wait_pickup:
                if not self._pickup_seen_after_chest:
                    if self._chest_gone_at <= 0.0:
                        self._chest_gone_at = now
                        if not self._post_pickup_logged:
                            self._post_pickup_logged = True
                            ctx.log(
                                f"[Loot] 开箱后徽章消失 → 留等「可拾取」面板（最多 {post_wait:.1f}s）"
                            )
                    # ★ 2026-12-07 b30 P0-1（D006 可回退）：开箱**总保底** =
                    #   「徽章消失后 post_wait」或「进 Loot 后 min_total」取「或」——
                    #   防上锁柜 6.5s 才开完时 Loot 恰好超时、把 ESC 压在面板弹出瞬间
                    #   （折叠「拾取列表」的成因）。0.0 = 旧行为。
                    #   ⚠️ can_wait_pickup 已要求 post_wait>0 ⇒ post_wait=0.0 的 D006
                    #   「徽章消失即退出」语义 100% 不变。
                    min_total = float(it_cfg.get("chest_min_open_total_sec", 0.0) or 0.0)
                    still_wait = (((now - self._chest_gone_at) < post_wait)
                                  or (min_total > 0.0 and self._enter_at > 0.0
                                      and (now - self._enter_at) < min_total))
                    if still_wait:
                        # ★ 2026-12-02 220447（徽章抖动继续连按 · D006）：
                        #   徽章消失≠开箱完成：箱盖动画/「可拾取」面板常晚 1~2s。
                        #   留等窗口内只要**面板未开、门不在**，就按 chest_cd 继续点按 F
                        #   推箱盖进度；**绝不重置 `_chest_gone_at`** —— 真无面板时仍严格
                        #   在 post_wait 后退出 Explore（有界）。False=静默留等（旧行为）。
                        if (
                            _chain_on
                            and bool(it_cfg.get("chest_keep_pressing_on_badge_gap", False))
                            and not getattr(pol, "_pickup_open", False)
                            and not bool((p.door or {}).get("present"))
                        ):
                            _ccd = float(getattr(pol, "chest_cd", 0.0) or 0.0)
                            if (now - float(getattr(pol, "_last_chest", 0.0) or 0.0)) >= _ccd:
                                pol._last_chest = now
                                self.act(ctx, "按F(开箱·徽章抖动续按)", READY["interact"],
                                         ctx.inp.key_tap, "f")
                                self._acts += 1
                        return None
                    ctx.log(
                        f"[Loot] 开箱后等待 {now - self._chest_gone_at:.1f}s 未见「可拾取」面板 → 交还 Explore"
                    )
                    _post_wait_empty_expired = True
                else:
                    # 已见过「可拾取」面板：容忍 1 次 OCR 抖动漏读（_pickup_miss < 2），
                    # 同时用有界时间上限兜底（防不更新 _pickup_miss 的桩或异常卡住）。
                    miss = int(getattr(pol, "_pickup_miss", 0) or 0)
                    if self._pickup_gone_at <= 0.0:
                        self._pickup_gone_at = now
                    settle_cap = min(
                        post_wait,
                        max(1.0, fast_poll * 3.0 if fast_poll > 0.0 else 1.5),
                    )
                    if miss < 2 and (now - self._pickup_gone_at) < settle_cap:
                        return None
            res = self._leave_explore(ctx, "无可交互目标/留等结束")
            # ★★★ 2026-12-07 b32 P0-1（D006 可回退）：**post_wait 空等超时 → 拉黑坐标**。
            #   现场（`journal_20261207_115303.log` L346-1034）：徽章消失 + 无面板 +
            #   背包未涨，留等耗尽后只按 ESC 交还 Explore ⇒ 0.5s 后同一徽章重现、
            #   立刻重入 Loot，无限循环。
            #   ⚠️ 顺序关键：`_leave_explore` **先跑** —— 若它确认了拾取（背包价值上涨 /
            #   检出「可拾取」面板）或为折叠「拾取列表」按 H 展开（返回 None），则
            #   `_pickup_seen_after_chest=True` 或 `res is None`，绝不拉黑、绝不 give_up。
            if (res == "Explore"
                    and _post_wait_empty_expired
                    and not self._pickup_seen_after_chest
                    and bool(it_cfg.get("chest_post_wait_timeout_blacklist_enabled", True))):
                bl_sec = float(it_cfg.get("chest_blacklist_sec", 0.0) or 0.0)
                bl_px = float(it_cfg.get("chest_blacklist_px", 45.0) or 0.0)
                _give_up = bool(it_cfg.get("loot_give_up_on_timeout_enabled", False))
                target_xy = (self._last_chest_badge_xy or self._stale_anchor_xy
                             or self._chain_anchor_xy)
                if (bl_sec > 0.0 and bl_px > 0.0 and target_xy
                        and callable(getattr(pol, "blacklist_chest", None))):
                    try:
                        pol.blacklist_chest(target_xy, now=now, sec=bl_sec, px=bl_px)
                        ctx.log("[Loot] 留等无拾取面板 → 拉黑徽章坐标 (%.0f,%.0f) ±%.0fpx，"
                                "冷却 %.0fs"
                                % (float(target_xy[0]), float(target_xy[1]), bl_px, bl_sec))
                    except Exception:               # noqa: BLE001
                        pass
                if _give_up and callable(getattr(pol, "give_up", None)):
                    pol.give_up(now)
            return res
        return None


class EntryNodeState(_Base):
    """本局首次入楼节点：**地图走位 → 门外 → 门交互 → 独立进楼确认**。

    ⚠️⚠️ **本类曾有一条"只进不出"的死锁，本班（2026-09-30 昼）修掉**。
    死锁形态（用可执行实验证实，`logs/_mapref/verify_entry_exit.py`）：
      `ctx.entry_node_done` **全项目无人写 `True`**（`Prepare.enter` 只写 False、
      本类与 `Explore` 只读、本该置位的 `core.entry_verify.EntryVerifier`
      自称不写它且**无任何实例化点**），而唯一出边就是"下一拍 done 为真"
      ⇒ 门一完成（或节点一失败）就**永久停在 EntryNode**：
      `Explore` 的探索/开箱/跟线一次都不跑、背包恒为 0、撤离链不可达 ⇒ **产出归零**。
    修法（三件事，缺一不可）：
      ① 补上**独立进楼确认相位**（`_verify_tick`）——它真的写 `entry_node_done=True`；
      ② 补上**失败出边**（`_fail_or_retry`）：有界重试 → 超限**交还 Explore**；
      ③ 补回归：`tools/test_entry_fsm.py` 的 `test_real_door_progress_completion_...`
         与 `selftest.py::[48]` 的动态钉子都断言"能走回 Explore"。
    归因永远保留：`~/.dsh` 那次的教训是「回归全绿 ≠ 没缺陷，先问这条改动的断言在哪」。

    ── 进楼判据（**用户 2026-09-30 原话**，这是验收标准）──────────────
        「**按下交互键转一圈即可认为进入建筑物，并且打开地图已经不是室外地图。**」
      ⇒ 两条**都要**成立才算进楼：
        ① 门进度环完成（`ctx.entry_node_interaction_complete`，由 `EntryNode` 置位）；
        ② 开图后**不再是室外那张图**（由 `EntryVerifier` 独立观察，见 `_verify_tick`）。
      ⚠️ 两条都**不**证明"人已经进楼"这句话本身 ——
        `EntryNode` 的 `entered` 恒为 `False` 就是为这个（不伪报）。
        本类只在 ① + ② 同时成立时才把 `ctx.entry_node_done` 置 True。

    ── 为什么确认相位要**自己**开图/关图 ─────────────────────────
      `EntryVerifier` 只负责"读"（它刻意不碰 `inp`/`motion`，见其 docstring）；
      开图/关图是**发输入**，必须走 `self.act`（READY/阶段/配额的统一出口），
      所以由本类代发，并在 `await_close` 时关图、下一拍复读确认真的关上了。
      ⚠️ 关图**不许**再开（`_verify_stage` 的 `closed` 态就是防这个：
        一旦关过就不再 `open_map`，否则"关了又开"永远等不到 complete）。

    ── 失败出边为什么不会"再穿一次门" ────────────────────────────
      `EnterGate` 的 `_armed` 只在 `enter()` 里从 `ctx.gate_pending` 取一次，
      而 `gate_pending` **只由** `LobbyWait._release()` 置位 ⇒ 交还 Explore 后
      **不会再进 EnterGate**，不会出现"门走一遍又走一遍"的循环。
    """

    name = "EntryNode"
    # 节点失败/进楼确认失败的有界重试次数：**超过就交还 Explore**（绝不永久停在节点）。
    MAX_FAIL = 2
    # 进楼确认相位的拍数上限（每拍含开图/读/关图三选一，不是三拍都做）。
    MAX_VERIFY_TICKS = 8

    def enter(self, ctx):
        super().enter(ctx)
        # ★ 2026-10-03：标记"本局跑过 EntryNode" —— `Explore` 据此**只补一次**进楼请求
        #   （中途接管场景），失败后不再反复进节点（保持"不滞留"契约）。
        try:
            ctx.entry_node_ever_run = True
        except Exception:              # 鸭子类型 ctx 可能不让设属性
            pass
        _begin_round(ctx, "entry_node")
        from core.entry_node import EntryNode
        self.controller = getattr(ctx, "entry_node_controller", None)
        if self.controller is None:
            self.controller = EntryNode(log=ctx.log)
            ctx.entry_node_controller = self.controller
            self.controller.begin(ctx, waypoint=getattr(ctx, "entry_start_waypoint", 0))
        self._last_result = None
        # 进楼确认相位的状态（跨 `update` 存活；`enter` 重置一次）
        self._verifier = None
        self._verify_stage = "open"      # open → read → closed（关过就不再开）
        self._verify_ticks = 0
        self._verify_view_switched = False   # ★ b54c：本确认相位是否已点过「我的位置」
        self._verify_zoom_taps = 0           # ★ b54e：本确认相位已点过几次缩放「+」
        self._verify_stepped_inside = False  # ★ b56：门交互完成后是否已迈进屋内
        self._last_verify_view = None        # ★ b58：记录关图前最后一次视图读数（供完成日志）
        self._fails = 0

    # ---------------- 对外：一拍 ----------------
    def update(self, ctx):
        # ① 已确认进楼 → 释放请求、回 Explore（**这是唯一的"成功出边"**）
        if getattr(ctx, "entry_node_done", False):
            ctx.entry_node_requested = False
            ctx.entry_node_pending = False
            return "Explore"

        phase = getattr(self.controller, "phase", None)
        # ② 节点自身失败 → 有界重试 → 超限交还 Explore（**这是"失败出边"**）
        if phase == "failed":
            return self._fail_or_retry(ctx, "节点失败：" +
                                       str((getattr(self.controller, "result", None) or {})
                                           .get("reason", "")))
        # ③ 门交互完成 → 独立进楼确认（写 `entry_node_done`）
        if phase == "await_confirmation" or \
                getattr(ctx, "entry_node_interaction_complete", False) is True:
            return self._verify_tick(ctx)

        # ④ 正常推进节点（地图走位 → 门外 → 门交互）
        result = self.controller.tick(ctx, self.act)
        message = (result["status"], result.get("waypoint"), result["reason"],
                   result.get("steps", 0))
        if message != self._last_result:
            ctx.log("[EntryNode] %s 点%d：%s（步%d，玩家%s，目标%s）" %
                    (message[0], message[1], message[2], message[3],
                     result.get("player"), result.get("target")))
            self._last_result = message
        return None

    # ---------------- 进楼确认相位 ----------------
    def _region_confirm(self, ctx):
        """★ 并存兜底（用户 2026-10-04"并存"）：验证失败时用**区域识别**确认进楼。

        逻辑：认出"我在某个室内区域"（绿X/红X）⇒ 判定**已在室内** ⇒ 直接置
        `entry_node_done`，不再死等全局锚点（它在中途接管/角色不在锚点附近时会崩）。

        ⚠️ **只在锚点失败时才走**（并存，不是替换）—— 锚点成功仍优先。
        ⚠️ 识别**不确定**（相似度 < 0.70）⇒ **返回 False**，走原来的失败路径
           （宁可交还 Explore，也不伪报进楼 —— 这是项目一贯的"不伪报"纪律）。
        ⚠️ **可回退**：`region_fallback=False` ⇒ 一个字节都不改（D006）。
        """
        if not (getattr(config, "ENTRY_NODE", {}) or {}).get("region_fallback", True):
            return False
        try:
            from core.region_nav import RegionNav
            if getattr(self, "_region_nav", None) is None:
                self._region_nav = RegionNav()
            plan = self._region_nav.fallback_plan(getattr(ctx, "frame", None))
        except Exception as e:                                  # noqa: BLE001
            if getattr(ctx, "log", None):
                ctx.log("[EntryNode] 区域兜底异常（忽略，走原失败路径）：%s" % e)
            return False
        if not plan.get("ok"):
            if getattr(ctx, "log", None):
                ctx.log("[EntryNode] 锚点失败 + %s → 仍走失败路径（不伪报进楼）"
                        % plan.get("guidance"))
            return False
        # 认出室内区域 ⇒ 已在室内 ⇒ 确认进楼
        ctx.entry_node_done = True
        try:
            ctx.entry_walker = getattr(self.controller, "walker", None)
        except Exception:                                      # noqa: BLE001
            pass
        if getattr(ctx, "log", None):
            ctx.log("[EntryNode] ✔ **区域兜底**确认进楼：认出【%s】(conf=%.2f) "
                    "⇒ 判定已在室内。%s"
                    % (plan.get("region"), plan.get("conf", 0.0),
                       plan.get("guidance")))
        return True

    def _verify_tick(self, ctx):
        """开图读一次"还是不是室外那张图"，据此写 `entry_node_done`。

        ⚠️ 判据**必须两条都在**：门交互完成（上面已检查）+ 开图读到
           "本人玩家标记 + 导航至出口按钮"（`EntryVerifier` 的两帧票）。
           **少任何一条都不许置位** —— 宁可交还 Explore，也不伪报进楼。
        """
        from core import nav as _nav
        from core.entry_verify import EntryVerifier

        if getattr(ctx, "entry_node_interaction_complete", False) is not True:
            return self._fail_or_retry(ctx, "尚无门交互完成证据，不确认进楼")
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return self._fail_or_retry(ctx, "采集已隔离，不凭旧帧确认进楼")

        # ★ b56（D006 可回退）：门交互完成只是**把门打开**，人还站在门外/门框下。
        #   真机 19:45 实证：此时开图仍是室外图（view=fullview）、金盘被门图标挡住
        #   player=None ⇒ 8 拍超时 ⇒ Explore 盲目“穿门直走”来回进出。先迈进屋里
        #   再开图确认，成功后再把 entry_node_done 置位。
        _en_pre = getattr(config, "ENTRY_NODE", {}) or {}
        _step_sec = float(_en_pre.get("verify_step_inside_sec", 1.40) or 0.0)
        if (bool(_en_pre.get("verify_step_inside", True)) and _step_sec > 0
                and getattr(ctx, "motion", None) is not None
                and self._verify_stage == "open"
                and not getattr(self, "_verify_stepped_inside", False)):
            self._verify_stepped_inside = True
            delay = float(_en_pre.get("verify_step_inside_delay_sec", 0.40) or 0.0)
            settle = float(_en_pre.get("verify_step_inside_settle_sec", 0.45) or 0.0)
            ctx.log("[EntryNode] 门已开 → 先向前迈进 %.1fs 走进门内，再开图确认进楼"
                    % _step_sec)
            if delay > 0:
                time.sleep(delay)
            try:
                self.act(ctx, "对准大门：进楼迈进", READY["motion"],
                         _motion(ctx).move, forward=1)
                time.sleep(min(_step_sec, 3.0))
            finally:
                try:
                    self.act(ctx, "对准大门：停步", READY["motion"],
                             _motion(ctx).stop)
                except Exception:                       # noqa: BLE001
                    pass
                try:
                    ctx.inp.release_all()
                except Exception:                       # noqa: BLE001
                    pass
            if settle > 0:
                time.sleep(settle)
            return None

        self._verify_ticks += 1
        if self._verify_ticks > self.MAX_VERIFY_TICKS:
            return self._fail_or_retry(ctx, "进楼确认超时（%d 拍）" % self.MAX_VERIFY_TICKS)

        if self._verifier is None:
            self._verifier = EntryVerifier(log=ctx.log)
            self._verifier.begin(ctx)
            self._verify_stage = "open"

        if self._verify_stage == "open":
            if not _nav.open_map(ctx, self.act, log=ctx.log):
                return self._fail_or_retry(ctx, "进楼确认前开图失败")
            self._verify_stage = "read"
            return None

        result = self._verifier.tick(ctx)
        if result.get("view"):
            self._last_verify_view = result.get("view")
        status = result.get("status")
        # ★ b54c（真机 17:21/17:50 实证）：上一局 GlobalRoute 把地图留在「全览」，
        #   下一局开图确认时 `EntryVerifier` 只认 view=myloc → 连续 unknown 8 拍超时，
        #   白耗 2~3 分钟甚至拖垮整局。先点一次「我的位置」再看票（D006 可回退）。
        if (status == "unknown"
                and not bool(result.get("fullview_accepted"))
                and str(result.get("view") or "") == "fullview"
                and bool((getattr(config, "ENTRY_NODE", {}) or {}).get(
                    "verify_switch_myloc", True))
                and not self._verify_view_switched):
            self._verify_view_switched = True
            try:
                ix, iy = (getattr(config, "MAP_UI", {}) or {}).get(
                    "my_location", (1820, 980))
                ctx.log("[EntryNode] 进楼确认地图停在「全览」→ 点「我的位置」(%d,%d) 后重读"
                        % (int(ix), int(iy)))
                self.act(ctx, "对准大门：确认进楼切「我的位置」",
                         READY["open_map"], ctx.inp.tap, int(ix), int(iy))
                time.sleep(float((getattr(config, "NAV", {}) or {}).get(
                    "view_wait", 0.6) or 0.0))
                # 切视图这一拍不消耗确认拍数（真机 18:09：第 8 拍才切完，下一拍直接被
                # `> MAX_VERIFY_TICKS` 判超时）。重置后最多再读 MAX_VERIFY_TICKS 拍；
                # 因 `_verify_view_switched` 只切一次，总拍数仍有界。
                self._verify_ticks = 0
            except Exception as exc:                        # noqa: BLE001
                ctx.log("[EntryNode] 切「我的位置」异常（继续原确认）：%s" % exc)
            return None
        # ★ b54e（真机 18:26 实证）：点「我的位置」只把视角切到跟随态（玩家标记钉在
        #   (1086,539)），但缩放倍率继承「全览」缩小档 ⇒ 金盘 area 仅 80，myloc 判据要
        #   400~1400，`MapReader.view()` 仍报 fullview → 8 拍超时。点右侧「+」逐级放大，
        #   每拍点一次并重置确认拍数（最多 verify_zoom_taps 次，总拍数仍有界）；
        #   放大到 myloc 带后 EntryVerifier 正常收两帧票。D006：verify_zoom_in=False 停用。
        _en = getattr(config, "ENTRY_NODE", {}) or {}
        _max_zoom = int(_en.get("verify_zoom_taps", 8) or 0)
        _zoom_taps = int(getattr(self, "_verify_zoom_taps", 0) or 0)
        if (status == "unknown"
                and not bool(result.get("fullview_accepted"))
                and str(result.get("view") or "") == "fullview"
                and bool(_en.get("verify_zoom_in", True))
                and self._verify_view_switched
                and _zoom_taps < _max_zoom):
            try:
                zx, zy = (getattr(config, "MAP_UI", {}) or {}).get(
                    "zoom_in", (1818, 379))
                self._verify_zoom_taps = _zoom_taps + 1
                ctx.log("[EntryNode] 进楼确认「我的位置」仍是缩小档（玩家标记偏小被认作全览）"
                        "→ 点「+」放大 %d/%d 后重读"
                        % (self._verify_zoom_taps, _max_zoom))
                self.act(ctx, "对准大门：确认进楼放大「我的位置」",
                         READY["open_map"], ctx.inp.tap, int(zx), int(zy))
                time.sleep(float(_en.get("verify_zoom_wait", 0.35) or 0.0))
                # 与切视图同理：放大这一拍不消耗确认拍数；次数受 verify_zoom_taps 限界。
                self._verify_ticks = 0
            except Exception as exc:                        # noqa: BLE001
                ctx.log("[EntryNode] 放大「我的位置」异常（继续原确认）：%s" % exc)
            return None
        if status == "complete":
            ctx.entry_node_done = True
            ctx.entry_just_finished = True
            # ★ 2026-12-03 fix_210532 批次2：只有真正经 EntryNode 门交互确认进楼才置 True；
            #   L3580 区域兜底不置，防中途接管误触发绿0 预走预转。
            # ★ 2026-11-25：**进楼后重置奔跑态标志**。run6 真机开局在室外点过一次
            #   右键（10:08:39），进楼后地图位移仍长期 4~10px/s（走路）；说明进楼
            #   会重置/没沿用奔跑态。置 False 让 P4/Explore 的“稳定走路→补右键”
            #   还能再发一次，而不是被一局一次的 `run_armed` 永久拦住。
            try:
                ctx.run_armed = False
            except Exception:
                pass
            # ★★ 2026-10-02：**把带方向标定的 walker 交给室内路线模块**。
            #   为什么必须（真机 route4 实锤）：节点导航每局做方向自校准
            #   （实测 `W=(+39,-1) D=(+1,+30)`），而室内路线模块原来自己 new 一个
            #   walker ⇒ 吃不到标定 ⇒ **只有一个轴生效**（玩家 y 恒 539、余距不收敛，
            #   每点都超时跳过）。共享同一个 walker 即可继承标定向量。
            try:
                ctx.entry_walker = getattr(self.controller, "walker", None)
                if ctx.entry_walker is not None and ctx.log:
                    ctx.log("[EntryNode] 把带标定的 walker 交给室内路线："
                            "vec_w=%s vec_d=%s"
                            % (getattr(ctx.entry_walker, "vec_w", None),
                               getattr(ctx.entry_walker, "vec_d", None)))
            except Exception:
                pass
            ctx.log("[EntryNode] ✔ 独立进楼确认成立：开图已不是室外那张图"
                    "（门交互完成 + 两帧玩家/出口按钮阳性；视图=%s%s）→ 节点完成，交还 Explore"
                    % (getattr(self, "_last_verify_view", None) or result.get("view") or "?",
                       "·全览+无室外锚" if result.get("fullview_accepted") else ""))
            return None
        if status == "await_close":
            if self._verify_stage == "closed":
                return None                       # 已关过 → 等下一拍复读（绝不再开）
            if not _nav.close_map(ctx, self.act, log=ctx.log):
                return self._fail_or_retry(ctx, "进楼确认后关图失败")
            self._verify_stage = "closed"
            return None
        if status == "failed":
            # ★★★ 2026-10-04（用户拍板"并存"）：**验证失败 → 区域识别兜底** ★★★
            #   真因（`logs/_q2.stdout.log`）：全局锚点「右墙双门形 响应 0.468 < 0.900」
            #   ⇒ 硬件级定位失败 ⇒ 交还 Explore，角色一直进不了楼。
            #   用户的区域编号图给了第二条路：**认出"我在哪个区域"就能确认已在室内**。
            #   ⚠️ **并存**（不是替换）：锚点成功仍走锚点（精确、已验证）；
            #      区域识别精度 85.7% 不是 100% ⇒ 只在锚点**失败**时兜底。
            #   ⚠️ **可回退**：`region_fallback=False` ⇒ 逐字节旧行为（失败就交还）。
            if self._region_confirm(ctx):
                return None
            return self._fail_or_retry(ctx,
                                       "进楼确认失败：" + str(result.get("reason", "")))
        return None            # unknown → 继续读，受 `MAX_VERIFY_TICKS` 限界

    # ---------------- 失败出边 ----------------
    def _ensure_closed(self, ctx):
        """把"可能还开着的地图"关掉（失败路径的兜底，绝不留覆盖层）。"""
        from core import nav as _nav
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            return False
        if self._verify_stage != "closed" and self._verifier is None:
            return True                        # 没开过图
        try:
            if _nav.close_map(ctx, self.act, log=ctx.log):
                self._verify_stage = "closed"
                return True
        except Exception as exc:
            ctx.log("[EntryNode] 关图异常：%s: %s" % (type(exc).__name__, exc))
        return False

    def _fail_or_retry(self, ctx, why):
        """有界重试；超限**交还 Explore**（绝不永久停在节点 —— 那会让产出归零）。"""
        en_cfg = getattr(config, "ENTRY_NODE", {}) or {}
        _why_s = str(why or "")
        # ★ b58（D006：gate_visual_fail_fast_handoff=False 退回旧重试）：
        #   门口视觉判贴门、按 F/逼近/探图仍无进楼证据时，节点重试只会重新导航到
        #   门内航点 3（真机被门框/墙挡住，同点卡死约 90s 后才交还）。此时立即交还
        #   Explore，由门提示 + F（Loot gate_f）兜底；仍不伪报进楼。
        _fast_gate = (
            bool(en_cfg.get("gate_visual_fail_fast_handoff", False))
            and "视觉已贴门" in _why_s
            and "仍缺进楼证据" in _why_s)
        if _fast_gate:
            self._fails = self.MAX_FAIL
            ctx.log("[EntryNode] %s → 视觉贴门无进展，跳过节点重试、立即交还 Explore"
                    "（b58，不伪报进楼）" % _why_s)
        else:
            self._fails += 1
            ctx.log("[EntryNode] %s（第 %d/%d 次）" % (why, self._fails, self.MAX_FAIL))
        if self._fails < self.MAX_FAIL:
            # 重试：先关图兜底，再让节点重新开始
            self._ensure_closed(ctx)
            self._verifier = None
            self._verify_stage = "open"
            self._verify_ticks = 0
            self._verify_view_switched = False
            self._verify_zoom_taps = 0
            try:
                self.controller.begin(ctx, waypoint=getattr(ctx, "entry_start_waypoint", 0))
            except Exception as exc:
                ctx.log("[EntryNode] 重试时节点初始化异常：%s: %s" % (type(exc).__name__, exc))
                return self._fail_or_retry(ctx, why)
            return None
        closed = self._ensure_closed(ctx)
        # ★ 2026-12-06（b24）P0-3：记下"失败交还"的时刻 —— Explore 的室外重拉
        #   用它做冷却（`explore_outdoor_reentry_cooldown_sec`），防止刚失败
        #   出来就被立刻拉回去、在门口原地抖动。
        try:
            ctx._entry_failed_at = time.time()
        except Exception:                      # noqa: BLE001
            pass
        ctx.entry_node_requested = False
        ctx.entry_node_pending = False
        ctx.log("[EntryNode] 节点未完成 → **交还 Explore**（不伪报进楼）%s"
                 % ("" if closed else "；⚠️ 地图未确认关闭"))
        return "Explore"

    def exit(self, ctx):
        if not getattr(ctx, "entry_node_done", False) and self.controller.phase not in \
                ("failed", "await_confirmation"):
            self.controller.abort(ctx, self.act, "状态机离开首入楼节点")
        super().exit(ctx)


class Combat(_Uncalibrated):
    """遭遇怪物。

    约定（骨架里就定下的）：**默认不主动打**，只识别与规避 —— 这也符合
    D011"落点在操作一般的普通玩家"，不是"永远完美的脚本"。
    规避动作依赖 `READY["motion"]`（`KeyMotion` 已真机验证，**2026-09-28 已开闸**）。
    """

    name = "Combat"


# ---------------------------------------------------------------- 撤离链路
class Extract(_Base):
    """撤离决策点：打开地图。

    ✅ **键位已实测通过**（2026-09-27，`tools/key_probe.py --key g`，用户在局内配合）：
       按 G → 地图打开（HUD 全灭 + OCR 读到地图图例「饮料瓶/秘言箱/容器/异象/出口」
       和「全览」「我的位置」）；**再按一次 G 关闭**并回到局内画面 —— 它是个 toggle。
       → 所以这里**用键盘**，不再需要触摸坐标。
         （`config.MAP_OPEN_BTN` 那套屏幕坐标方案已被 D021 取代，仅作备选保留。）

    ★★ 2026-09-29 真机后**重写为闭环开图**。原来这里是"裸按一下 G + 死等固定
       `SETTLE_TICKS` 拍"，**不校验地图真的开了**。而实测 G 是 **keyup toggle**、
       开窗时长**不稳**（一次 0.34s 就自关、一次稳开 5s+）⇒ 开图失败时会：
         · 读到局内画面 → 后面 `MapNav` 检不到按钮（白转一圈）；
         · 更糟：以为地图"开着"，`Evacuate` 一上来就发拖动 → 拖在**开着的地图**上
           = 平移地图（用户原话「**脚本一直划到地图最左边**」）。
       ⇒ 改走 `core.nav.open_map()`（按 G → **轮询等地图闸真的为真**）。
         开不成 → 本拍作废重试；连 `MAX_FAIL` 次 → **交还 Explore**
         （绝不带着"地图状态未知"继续往下走）。
       ⚠️ `READY["open_map"]` 闸保留：它拦的是"整个动作不许做"，与闭环互补。
    """

    name = "Extract"
    SETTLE_TICKS = 15          # 开图后等地图画完（~0.6s @22.5Hz），别急着判定
    MAX_FAIL = 3               # 连续这么多次没开成 → 交还 Explore（不盲走）
    _ticks = 0
    _opened = False
    _fails = 0

    def enter(self, ctx):
        super().enter(ctx)
        self._ticks = 0
        self._opened = False
        self._fails = 0

    def update(self, ctx):
        self._ticks += 1
        if not READY["open_map"]:
            self.act(ctx, "按 G 打开地图（键位已验证，等待灰度晋级）", False,
                     why_not="灰度未晋级（D006：observe 阶段零输入）")
            return None
        if self._opened:
            # 地图已经确认开着 → 等它画完（键位表见 core/input.py::IDV_KEYS, map='g'）
            return "MapNav" if self._ticks >= self.SETTLE_TICKS else None
        if self._ticks < 8:          # 真人不会瞬移式地按
            return None
        from core import nav as _navmod
        if not _navmod.open_map(ctx, self.act, log=ctx.log):
            self._fails += 1
            ctx.log("[Extract] 地图没开成（%d/%d）→ 重试" % (self._fails, self.MAX_FAIL))
            if self._fails >= self.MAX_FAIL:
                ctx.log("[Extract] 连 %d 次没开成地图 → 交还 Explore（不盲走）"
                        % self.MAX_FAIL)
                return "Explore"
            self._ticks = 0
            return None
        self._opened = True
        self._ticks = 0
        return None


class MapNav(_Base):
    """地图界面：**先问「导航至出口」在不在，再决定点不点**（D008 → D015）。

    全项目判据最硬的一处，也是**当前唯一敢真正放开执行**的动作：
      · 坐标实测吻合 1px（run4#308 的 OCR + evac2/s03 无损 PNG 两次独立采集）
      · 存在性：模板匹配，正样本最低 0.989 / 负样本最高 0.474 / 空档 0.515 → 阈值 0.60
      · `found=False` 时 `click` 直接是 None —— **想盲点也点不了**（接口层面兜住）

    检不到按钮**绝不盲点**：用户 ground truth 说「人在建筑外时地图上就没有这个按钮」，
    所以"检不到"是**合法状态**（不是故障），停住等待、若干次后交还 Explore。

    ★★ 2026-09-29 真机后补一刀：**点完按钮必须把地图关掉**再交给 `Evacuate`。
       `Evacuate` 的 `_drive` 里带**触摸拖动转向** —— 地图是**不透明覆盖层**，
       拖在开着的地图上 = **平移地图**（用户原话「脚本一直划到地图最左边」）。
       关图走 `core.nav.close_map()`（闭环：**已经关着就绝不再按 G** —— 再按就是开图）。
    """

    name = "MapNav"
    MAX_MISS = 3
    _miss = 0
    _clicked = False

    def enter(self, ctx):
        super().enter(ctx)
        self._miss = 0
        self._clicked = False

    def update(self, ctx):
        if self._clicked:
            from core import nav as _navmod
            if not _navmod.close_map(ctx, self.act, log=ctx.log):
                ctx.log("[MapNav] ⚠️ 地图关不掉 → 本拍零移动（绝不在地图上拖动）")
                return None
            ctx.log("[MapNav] 地图已关 → 转 Evacuate")
            return "Evacuate"
        nb = ctx.perceive().nav_button
        if not nb["found"]:
            self._miss += 1
            ctx.log(f"[MapNav] 未检出「导航至出口」(score={nb['score']:.3f}, "
                    f"{self._miss}/{self.MAX_MISS}) → 不点")
            if self._miss >= self.MAX_MISS:
                # ★ 交还 Explore 之前**先把地图关掉**：不然 Explore 的寻路/拖动会
                #   落在开着的地图上（同一个「划到最左边」的坑）。关不掉就留着——
                #   `NavBrain` 自己也会在 `_close_map` 里兜。
                from core import nav as _navmod
                _navmod.close_map(ctx, self.act, log=ctx.log)
                ctx.log("[MapNav] 连续未检出 → 关图 + 交还 Explore（D008：不盲点）")
                return "Explore"
            return None
        if self.act(ctx, f"点「导航至出口」{nb['click']}", READY["nav_button"],
                    ctx.inp.tap, *nb["click"]):
            self._clicked = True
            # ★★ 2026-09-29：**点成了才叫"本局正在撤离"**（记在 ctx 上，跨状态）。
            #   为什么是这里而不是 `Extract` 开图时：开图只是"看一眼"，可开完发现
            #   按钮不在（人在建筑外）→ 那是合法状态、不算在撤离；只有导航真点下去，
            #   `Evacuate` 的雷达箭头才指向出口。置位后 `Explore` 不再重开地图
            #   （否则回 Explore 就被达标判据弹回 Extract，白打圈、永不到 Submit）。
            #   依据与可回退开关见 `config.EVAC` / `core/state.py::Context.evacuating`。
            try:
                ctx.evacuating = True
                ctx.evac_clicked_t = time.time()
            except Exception:
                pass
            ctx.log("[MapNav] 已点导航按钮 → 关地图 → Evacuate")
        return None


class Evacuate(_Base):
    """跟雷达箭头 / 眼睛光标走向撤离点。

    信号优先级（**雷达箭头是主信号**，理由见 DECISIONS：脚印必须低头才看得见）：
      1. `eye`   —— 撤离点眼睛光标：明确的**点目标**，直接给屏幕坐标
      2. `arrow` —— 雷达箭头链：常驻 UI，给**方位**（bearing）
    两者都在时用 eye 定位、arrow 校验方向（一致才走，矛盾就停下重判）。

    ⚠️ **终点判定未标定**：没有"到了没有"的判据（"眼睛光标消失"是猜测，未验证）
       → 本状态**不会自己宣布撤离完成**。走到这一步就会停住并持续记录，
         等人补标定（或用户确认终点表现）后再接 Submit。
    ⚠️ 转向/前进走 `READY["motion"]`（`KeyMotion` 已真机验证，**2026-09-28 已开闸**）→ 会真的走。
    """

    name = "Evacuate"
    _ticks = 0
    _settle_checked = False
    # ★★ 2026-09-29 新增：「信号丢失」的计时（秒级时间戳）与日志去重。
    #   类级默认值必须有 —— 项目踩过"属性没定义 → 一进分支就 AttributeError、
    #   被 FSM 的 max_errors 吞掉、看起来像没反应"的坑（见 `_stuck_turn_dir`）。
    _lost_since = None
    _lost_said = False

    def enter(self, ctx):
        super().enter(ctx)
        self._ticks = 0
        self._settle_checked = False
        self._lost_since = None
        self._lost_said = False
        # ★★ 防御性兜底：地图**绝不能**开着进本状态。
        #   下面的 `_drive` 里有**触摸拖动转向** —— 拖在开着的地图上就是**平移地图**
        #   （用户真机症状：「脚本一直划到地图最左边」）。`MapNav` 已经关过一次，
        #   这里再验一次是因为"关图"这一步本身可能失败（G 被吞），而验证很便宜。
        try:
            from core import nav as _navmod
            ctx.grab()
            if _navmod.map_is_open(ctx) is True:
                ctx.log("[Evacuate] ⚠️ 地图还开着 → 先关掉（否则拖动 = 平移地图）")
                _navmod.close_map(ctx, self.act, log=ctx.log)
        except Exception as e:
            ctx.log("[Evacuate] 关图检查异常（本拍照常，不回退）：%r" % (e,))

    def update(self, ctx):
        # ★ 同 FollowLine：撤离路上也会"贴着墙角按 W" → 一样要看门狗
        #   （否则「眼睛/箭头都还在 + 人不动」会永远停在这里）。
        if self.stall_step(ctx, time.time()):
            return None
        self._ticks += 1
        p = ctx.perceive()
        # P4：撤离期顺路开大门（只处理 kind=="gate" 的可按门；室内门不碰）
        if (getattr(config, "GLOBAL_ROUTE", {}) or {}).get("enabled", False) \
                and bool((getattr(config, "GLOBAL_ROUTE", {}) or {})
                         .get("evac_open_gate", True)) \
                and bool(getattr(ctx, "evacuating", False)):
            _d = _policy(ctx).decide(p.door, None, time.time())
            if _d.get("act") and _d.get("target") == "door":
                self.act(ctx, _d.get("label", "按F(撤离开大门)"),
                         READY["interact"], ctx.inp.key_tap, "f")
                return None
        eye, arrow = p.eye, p.arrow

        if not eye["found"] and not arrow["found"]:
            # 撤离信号全没了 —— 可能是到终点进了出口、回了大厅，也可能只是走远了。
            # 这里**各查一次**结算/提交界面来区分（全屏 OCR 贵，每次进本状态只查一次）。
            if not self._settle_checked:
                self._settle_checked = True
                if ctx.perceive().settle["found"]:
                    ctx.log("[Evacuate] 信号消失 + 检出结算界面 → 本局已结束")
                    return "Settle"
                if ctx.perceive().submit["found"]:
                    ctx.log("[Evacuate] 信号消失 + 检出提交清单 → 已回到等待大厅 → Submit")
                    return "Submit"
            # ★★ 2026-09-29 撤离宽限（修「撤离链打圈」，`config.EVAC`）：
            #   真机 `logs/run.log` 17:26:59→17:27:01 只活 **2 拍**（`t=2`）就判"信号全没"、
            #   17:27:35→17:27:38 又一次 **`t=1`**；可**同一局**的 17:27:05~17:27:29（≈24s）
            #   里同样两个信号**连续稳定存在** ⇒ 那两次是**短暂丢失**（转向/遮挡/读数抖动），
            #   **不是到终点**。丢一拍就交还 Explore ⇒ 又被达标判据弹回 Extract ⇒
            #   白开合一圈地图（5~7s），**永远走不到 Submit**。
            #   ⇒ 丢信号后**先留在本状态停住等**（不发任何动作，语义同"停住重判，不瞎走"），
            #     连续超过 `signal_grace_sec` 仍无信号才交还 Explore。
            #   ⚠️ 信号回来时**立刻**继续跟（下面把计时清零），不惩罚。
            ev = getattr(config, "EVAC", {}) or {}
            grace = float(ev.get("signal_grace_sec", 0.0) or 0.0) \
                if ev.get("enabled", True) else 0.0
            if grace > 0:
                now_lost = time.time()
                if self._lost_since is None:
                    self._lost_since = now_lost
                    self._lost_said = False
                lost = now_lost - self._lost_since
                if lost < grace:
                    if not self._lost_said:
                        self._lost_said = True
                        ctx.log(f"[Evacuate] 信号短暂丢失（t={self._ticks}）→ 停住等它回来"
                                f"（宽限 {grace:.1f}s，**不回 Explore 白开一圈地图**）")
                    return None
                ctx.log(f"[Evacuate] 信号已丢失 {lost:.1f}s ≥ 宽限 {grace:.1f}s"
                        f"（t={self._ticks}）→ 交还 Explore 重判")
            ctx.log(f"[Evacuate] 眼睛与箭头都消失了（t={self._ticks}）→ 停住重判，不瞎走")
            return "Explore"

        # ★ 信号回来了 → 丢失计时清零（并报一次"回来了"，方便真机对日志）。
        if self._lost_since is not None:
            if self._lost_said:
                ctx.log(f"[Evacuate] 信号回来了（丢了 {time.time() - self._lost_since:.1f}s）"
                        f"→ 继续跟（t={self._ticks}）")
            self._lost_since = None
            self._lost_said = False

        if eye["found"]:
            self.act(ctx, f"朝眼睛光标走(dx_norm={eye['dx_norm']:+.2f} "
                          f"r={eye['radius']:.0f})", READY["motion"], _drive, ctx,
                     max(-1.0, min(1.0, eye["dx_norm"])), 1)
        elif arrow["found"]:
            # bearing: 0=正右, +90=正上。目标在"上"意味着要转身/前进，
            # 这里只把"左右分量"当转向量，**前进交给 `_drive` 的 forward=1**。
            import math
            cmd = math.cos(math.radians(arrow["bearing"]))
            self.act(ctx, f"跟雷达箭头(bearing={arrow['bearing']:.0f}°)",
                     READY["motion"], _drive, ctx, cmd, 1)

        if self._ticks > 600:
            ctx.log("[Evacuate] 超时仍未到终点 → 回 Explore（终点判定未标定）")
            return "Explore"
        return None


# ---------------------------------------------------------------- 结算
class Submit(_Base):
    """提交清单界面（回到等待大厅后）→ **一键提交** → 按 `L`「揭示真相」（D027 + D028）。

    ✅ **界面判据已实测**（`hud.SubmitReader`）：OCR 命中「可提交辞章」/「可带出辞章」/
       「公共辞章」/「一键提交」/「达标探索进度」任一即为真。
    ✅★ **按钮判据已实测**（`hud.SubmitButtonReader`，2026-09-29）：
       右下角「一键提交」，文字框中心 **(1650,963)**；判定走**窄带 OCR**（`SUBMIT_BTN_BAND`）。
       **已提交后该条整条消失** —— 正/负样本同一局：
       `e08_submit_early.jpg`（未提交，有按钮）→ `e09_submit_ready.jpg`（已提交，无按钮）。

    **流程（用户确认，D027）**：
        撤离到出口 → 回到等待大厅 → 打开提交清单 → **一键提交** → **按 `L` 揭示真相** → 结算。
    ⚠️ 两个硬约束：`L` 只在提交后才有效；**提交必须先回等待大厅**（局内交不了）。

    ★★ **顺序是硬的，且在代码层面兜住（不是靠闸门）**：
         `按 L` 只在 `self._submitted` 为真时才可能走到 —— 而 `_submitted` 要求
         **「① 连续 ≥2 拍看不到按钮（负判据）」且 「② 有'真的提交过'的证据（正判据）」**，
         证据 = **点过 ≥1 次按钮** 或 **「可带出辞章」读出 >0 件**；两者都没有 → **停手不按 L**。
         如果读得出件数且是 0 → 判「提交未生效」，继续等（也不按 L）（铁律 #16 两侧夹）。
         为什么这么绕：D027 那句「**L 只在提交后才有效**」本身是**未实测的假设**。
         万一假设反了（L 任何时候都有效），提前按 L 可能**直接结束本局、把战利品全丢**——
         不可逆。所以这里**宁可卡住等人工，也不赌**（卡住是可恢复的，丢局不是）。
         ⚠️ 注意 `_submitted` **不要求"点过按钮"这一条能单独成立**：本来就没东西可交时
           （`总价值: 0`）按钮一开始就不存在，但那时也**读得到"已带出 >0 件"**才放行。

    ✅ `READY["reveal_truth"]=True`（**2026-09-29 开闸**）：键位 + 按下后的表现都**已实测** ——
       用户手采 7 帧真彩样本（`pngshots/p0_L_sample/`）钉住了 L→真相揭示→结算 的完整链路，
       见 `READY["reveal_truth"]` 那段注释。顺序仍被上面的死锁兜住（开闸 ≠ 提前按）。
    ⚠️ 全屏 OCR 慢（CPU 上 ≈2s）→ 本状态按 `CHECK_EVERY` 节流，不每帧查。
       窄带按钮 OCR 便宜（约 0.3~0.6s），跟着同一拍走。
    ⚠️ **按 L 之后不用本状态自己转 `Settle`** —— `core/state.py::run_once` 有**全局**
       `poll_settle` 检查，任何状态都能拦到结算画面（它也是"L 到底生效没有"的观测点）。
    ⚠️ 别和 `Settle` 搞混：`Settle` 是提交完成**之后**的结算画面，本状态是它前面那一步。
    """

    name = "Submit"
    CHECK_EVERY = 2.0
    # 点完「一键提交」后的冷却（秒）：提交有动画/往返，按钮不会**立刻**消失。
    # 不冷却 → 下一拍（+2s）仍读到按钮残影 → 重复点（铁律 #18：不可逆动作后必须冷却）。
    CLICK_COOL = 6.0
    MAX_CLICKS = 4          # 连点这么多次按钮仍在 → 停手报错（别无限点空气）
    GONE_CONFIRM = 2        # 连续看到"按钮不见了"几拍才算提交生效（防单拍 OCR 闪断）

    _last_check = 0.0
    _reported = False
    _clicked_at = 0.0
    _clicks = 0
    _gone = 0
    _submitted = False
    _gave_up = False
    _no_ev = False
    _l_done = False
    _l_count = 0
    _l_last_at = 0.0
    _l_goal_warned = False

    def enter(self, ctx):
        super().enter(ctx)
        self._last_check = 0.0
        self._reported = False
        self._clicked_at = 0.0
        self._clicks = 0
        self._gone = 0
        self._submitted = False
        self._gave_up = False
        self._no_ev = False
        self._l_done = False
        self._l_count = 0
        self._l_last_at = 0.0
        self._l_goal_warned = False

    def update(self, ctx):
        now = time.time()
        if now - self._last_check < self.CHECK_EVERY:
            return None
        self._last_check = now
        p = ctx.perceive()
        s = p.submit
        if not s["found"]:
            return None
        if not self._reported:
            self._reported = True
            ctx.log(f"[Submit] 检出提交清单（命中 {s['keys']}）"
                    f"→ 流程：一键提交 → 按 L「揭示真相」")
        # 连点无效 → 已经停手。**这时也绝不按 L**：按钮还在说明东西没交出去，
        # 按 L 有可能直接结束本局（不可逆）→ 停在这里等人。
        if self._gave_up:
            return None

        # ---------------- ① 一键提交（**先问按钮在不在**，D008）----------------
        if not self._submitted:
            b = p.submit_btn
            if b["found"]:
                self._gone = 0
                if now - self._clicked_at < self.CLICK_COOL:
                    return None                    # 冷却中（按钮残影）→ 不动手
                if self._clicks >= self.MAX_CLICKS:
                    ctx.log(f"[Submit] ⚠️ 连点 {self._clicks} 次「一键提交」后按钮仍在"
                            f" → **停手等人**（点击没生效？界面变了？）")
                    self._gave_up = True
                    return None
                if self.act(ctx, f"点「一键提交」{b['click']}（第 {self._clicks + 1} 次）",
                            READY["submit_click"], ctx.inp.tap, *b["click"],
                            why_not="「一键提交」灰度未晋级（D006）"):
                    self._clicked_at = now
                    self._clicks += 1
                    ctx.log(f"[Submit] 已点「一键提交」(OCR 命中 {b['text']!r})"
                            f" → {self.CLICK_COOL:.0f}s 冷却")
                return None
            # 按钮不见了 —— 负判据推进
            self._gone += 1
            carry, tot = s.get("carry") or (None, None)
            ctx.log(f"[Submit] 「一键提交」未检出（{self._gone}/{self.GONE_CONFIRM}）"
                    f"｜已点 {self._clicks} 次｜可带出辞章 {carry}/{tot}")
            if self._gone < self.GONE_CONFIRM:
                return None
            # ★★ 证据闸（比正面锚更硬的一层）：**必须真的"提交过"才准往下走**。
            #   证据 = ① 至少成功点过 1 次按钮，或 ② 正面锚读出「已带出 >0 件」。
            #   两个都没有（按钮从没出现过、可带出还是 0 或读不出）→ **停手不按 L**。
            #   为什么：L 不可逆。宁可卡在这里等人工，也不能赌一把把整局战利品丢掉。
            if self._clicks == 0 and not (carry or 0) > 0:
                if not self._no_ev:
                    self._no_ev = True
                    ctx.log("[Submit] ⚠️ 按钮从未出现、也读不到「已带出」证据"
                            " → **停手、不按 L**（D027：L 之后不可逆）；需人工确认")
                return None
            # ★ 正面锚（铁律 #16）：读得出件数就要求 >0；读不出（None）**不阻拦**
            #   （丢字 ≠ 没提交；铁律 #7 单帧结论不能当转移依据 → 只做"不阻拦"而非硬门槛）
            if carry == 0:
                ctx.log("[Submit] ⚠️ 按钮消失了但「可带出辞章」仍是 0 件"
                        " → 疑提交未生效，继续等（不按 L）")
                return None
            self._submitted = True
            ctx.log(f"[Submit] ✔ 提交阶段结束（按钮消失×{self._gone}"
                    f"｜可带出辞章 {carry}/{tot}）→ 下一步按 L")
            # ⚠️ 这里**故意不 return** —— 直接落到下面 ② 的按 L 分支，省掉一整拍（2s）。

        # ---------------- ② 按 L「揭示真相」（顺序已被 ① 死锁兜住）----------------
        scfg = getattr(config, "SETTLE", {}) or {}
        retry_on = bool(scfg.get("submit_l_retry_enabled", False))
        retry_sec = max(0.5, float(scfg.get("submit_l_retry_sec", 8.0) or 8.0))
        retry_max = max(1, int(scfg.get("submit_l_retry_max", 6) or 6))
        if not self._l_done:
            if self.act(ctx, "按 L「揭示真相」", READY["reveal_truth"],
                        ctx.inp.key_tap, "l",
                        why_not="L 按下后的表现未实测 + 不可逆（D027）→ 灰度未晋级"):
                self._l_done = True
                self._l_count = 1
                self._l_last_at = now
                ctx.log("[Submit] 已按 L → 等结算（全局 poll_settle 会接手）")
        elif (retry_on
              and self._l_count < retry_max
              and now - self._l_last_at >= retry_sec):
            if bool(scfg.get("submit_l_goal_check_enabled", False)):
                import re as _re
                _blob = " ".join(str(x) for x in (s.get("texts") or ()))
                _gm = _re.search(r"(\d{1,6})\s*/\s*(\d{4,6})", _blob)
                if _gm and int(_gm.group(1)) < int(_gm.group(2)):
                    if not self._l_goal_warned:
                        self._l_goal_warned = True
                        ctx.log(
                            "[Submit] ⚠️ 探索目标未达标（%s/%s），"
                            "揭示真相(L)未解锁，停止继续重试按 L"
                            % (_gm.group(1), _gm.group(2)))
                    return None
            if self.act(ctx, "重试按 L「揭示真相」", READY["reveal_truth"],
                        ctx.inp.key_tap, "l",
                        why_not="L 按下后的表现未实测 + 不可逆（D027）→ 灰度未晋级"):
                self._l_count += 1
                self._l_last_at = now
                ctx.log("[Submit] ⏳ 仍未进入结算，第 %d/%d 次重试按 L"
                        % (self._l_count, retry_max))
        return None


class Settle(_Base):
    """结算界面（「真相揭示」成功 / 「迷失」失败）。

    ✅ **判据已实测**（`core/hud.py::SettleReader`）：OCR 命中
       「点击任意区域继续」/「本局提交」/「真相揭示」/「迷失」任意一条即为真。
       成功样本 `pngshots/evac1/s14` + `settle2/settle_b`，失败样本
       `pngshots/settle_fail/f1`（判决页）/`f2`（详情页）—— **四种样式全检出**。
    ✅ **成败判决**：真相揭示→success（2/2）、迷失→fail（2/2），互不误命中。
       ⚠️ 「带出价值」成败两边都出现，**不是判据**。见 `hud.SETTLE_VERDICT_*`。
    ✅ 反向证据：该帧**HUD 全灭**（背包价值区/雷达区/底部 HUD 的亮点数全为 0），
       四个感知检测器也全空 —— 与"局内"区分得很干净。

    ⚠️ 全屏 OCR 慢（约 1.7s）→ **按 CHECK_EVERY 节流**，不每帧查。
    ⚠️ 死亡镜头（「坠入故事深处」，settle_fail/f3）会被「点击继续」顺带命中 →
       也判为"本局已结束"。**无害**（人已死，本就该停手），但 `verdict` 会是 None。
    """

    name = "Settle"
    CHECK_EVERY = 2.0
    _last_check = 0.0
    _reported = False
    # ★★ 2026-09-30：「结算页消失」的连续确认次数（见 `update` 的出口判据）
    _gone = 0
    GONE_NEED = 2
    # ★★★★ 2026-10-19（_s19 实锤）：**无鼠标模式吞 UI 点击 → ~ 键兜底**。
    #   同一页点满 `STUCK_TAPS` 次没翻页 ⇒ 按一次 ~ 呼出鼠标再点。
    #   ~ 是 toggle（两个模式来回切，用户 2026-10-20 重申）⇒ 每页最多 `TILDE_MAX` 次。
    # ★★★★ 2026-10-20 凌晨（_s23 实锤）：同页判据不能用「指纹」——OCR 锚点逐拍
    #   ±4px 抖动跨 `//40` 桶边界 ⇒ 指纹每拍变 ⇒ ~ 14 分钟没触发。
    #   改**容差比较**（keys 相同 + 锚点位移 ≤6px = 同页，见 update 内注释）。
    STUCK_TAPS = 3
    TILDE_MAX = 2          # ~ 按 2 次上限：第一次呼出；若 toggle 误收起第二次补救
    _page_keys = None      # 上一拍判据词（跨页必变 ⇒ 同页判据的第一道）
    _page_anchors = None   # 上一拍 OCR 锚点（容差比较用）
    _page_taps = 0
    _tilde_count = 0       # 本页已按 ~ 次数（翻页清零）

    def enter(self, ctx):
        super().enter(ctx)
        self._last_check = 0.0
        self._reported = False
        self._gone = 0
        self._t0 = time.time()          # ★ 兜底计时（见 update 里的"误判兜底"）
        self._page_keys = None          # ★ ~ 兜底：同页判据/计数 每次进结算复位
        self._page_anchors = None
        self._page_taps = 0
        self._tilde_count = 0

    def _lobby_signal(self, ctx):
        """便宜地问一句"现在是不是在**备战大厅**"（`ui_mode == 'lobby'`）。

        ⚠️ 这走的是**全屏 OCR（≈1.7s）**，所以**只在 `settle.found=False` 时才调**，
           而且被 `CHECK_EVERY`(2s) 节流 ⇒ 代价可接受。
        """
        try:
            return (ctx.perceive().ui_mode or {}).get("mode") == "lobby"
        except Exception:
            return False

    def update(self, ctx):
        now = time.time()
        if now - self._last_check < self.CHECK_EVERY:
            return None
        self._last_check = now
        s = ctx.perceive().settle
        if not s["found"]:
            # ★★★★★ 2026-10-16（真机 _s4/_s5 两局实锤）：**先清「获得新记忆」弹窗** ★★★★★
            #   现场：点掉「继续」后弹「获得新记忆」（确认记录/今日不再显示）。
            #   这层没有任何结算判据词 ⇒ 走到下面 30s 兜底 → 交还 Explore →
            #   **在弹窗上乱开图**（真机实锤，两局都卡在这）。
            #   ⇒ 认出这层就**优先点「确认记录」**（OCR 框中心，读不到给实测兜底位），
            #     然后留在 Settle（弹窗后面可能还有下一层/本局记录页）。
            #   ⚠️ 放在**出口逻辑之前**：弹窗层时"结算消失+大厅"出口不成立，
            #      先清层再谈出口。
            if s.get("memory_popup"):
                pt = s.get("memory_anchor") or \
                    tuple(config.SETTLE_MEMORY_CONFIRM_PT)
                self.act(ctx, f"点「确认记录」（结算后掉落弹窗）{pt}",
                         READY["settle_continue"], ctx.inp.tap, pt[0], pt[1],
                         why_not="落点未实测验证")
                return None
            # ★★★ 2026-09-30 **出口判据**（真机实锤，两次）：
            #   ① 本班 23:53~23:58：脚本停在 `Settle` **整整 5 分钟**、吃掉 300s 的一局；
            #   ② 00:58 那局：`-> Settle` 之后**零转移**，把整局时间全耗光。
            #   根因：结算页会**自己超时回到备战大厅**，而旧代码在这里只是 `return None`
            #   ⇒ **永久停留**（`settle.found=False` 永远是 False）。
            #   ⇒ 交还 `Prepare` 的条件 = **两个都成立**：
            #       连续 `GONE_NEED` 次读不到结算判据 **且** 读到大厅判据（`开始推演`）。
            #   ⚠️ **不能只凭"读不到结算"就走**：结算动画/加载期也会读不到，
            #      那时跳走会**错过点「继续」**（结算可能连续两页）。
            #   ⚠️ **可回退**：`config.SETTLE["exit_to_lobby"]=False` → 旧行为（D006）。
            if not bool((getattr(config, "SETTLE", {}) or {}).get("exit_to_lobby", True)):
                return None
            self._gone += 1
            in_lobby = self._lobby_signal(ctx)
            if self._gone >= self.GONE_NEED and in_lobby:
                _finish_round(ctx)
                ctx.log("[Settle] 结算页已消失、且读到大厅「开始推演」→ 交还 Prepare"
                         "（本局收尾完成，不再干等）")
                return "Prepare"
            if in_lobby:
                return None       # 大厅出口正在确认，max_sec 不能抢走第一拍
            # ★★ 2026-09-30 **误判兜底** —— ⚠️ **本条暂无真机证据**（本班如实纠正：
            #   上一班注释写"真机实锤 01:0x / HUD 亮点 378 / 倒计时 6:33"，
            #   但全项目**找不到任何 `01:0x` 日志**，故那条证据不成立，已按**预防性**定性）。
            #   要防的残余情形：既不是结算、**又不**在大厅（加载 / 未知界面）⇒
            #   上面那条"结算消失 + 大厅"的出口**不成立** ⇒ 不补这一条就会**永久停留**。
            #   ⇒ 耗了 `max_sec` ⇒ 判"界面未定" → 交还 `Explore` 自行重判。
            #   **不回 Prepare** —— 不在大厅时点「开始推演」等于乱点。
            #   ⚠️ 只在**两种判据都不成立**时才走这条；真结算页(found=True)与真大厅各有正常出口。
            #   ⚠️ **可回退**：`config.SETTLE["max_sec"]=0` → 旧行为（D006）。
            #   ⚠️ 真机首次触发时，回来把"哪一帧、哪条日志"补进注释（别让预防性变成"假实证"）。
            _mx = float((getattr(config, "SETTLE", {}) or {}).get("max_sec", 30.0) or 0.0)
            if _mx > 0 and (time.time() - getattr(self, "_t0", time.time())) >= _mx:
                ctx.log("[Settle] ⚠️ 兜底：%.0fs 既读不到结算判据、也不在大厅 → 多半是**误判**，"
                        "交还 Explore 重新判断（不在大厅时绝不点「开始推演」）" % _mx)
                return "Explore"
            return None
        self._gone = 0
        if not self._reported:
            _begin_round(ctx, "settle")
            ctx._round_result = {"outcome": s.get("verdict") or "unknown",
                                 "value": s.get("value"), "settle_keys": list(s.get("keys") or [])}
            self._reported = True
            v = s.get("verdict")
            v_txt = {"success": "成功", "fail": "失败"}.get(v, "未知")
            ctx.log(f"[Settle] 本局结束 —— {v_txt}"
                    f"（命中 {s['keys']}，带出价值 {s['value']}）")
        else:
            # 死亡镜头可能先到、详情页才给出成败/价值；保留后来读到的明确结果。
            result = getattr(ctx, "_round_result", {})
            if s.get("verdict"):
                result["outcome"] = s["verdict"]
            if s.get("value") is not None:
                result["value"] = s["value"]
            result["settle_keys"] = list(dict.fromkeys(
                list(result.get("settle_keys") or []) + list(s.get("keys") or [])))
            ctx._round_result = result
        # 「点击任意区域继续」= 点哪都行；「点击继续」= **一个具体按钮**。
        # ★ 按 **OCR 框** 点击（`s["anchors"]`，不盲点）：优先点命中键自己的文字框中心。
        #   实测（2026-09-29 真机）：`迷失` 详情页「点击继续」文字框中心 ≈ (965,946)，
        #   adb 点下去**能推进**；而旧硬编码 (960,540) 在那一页**点不动** ——
        #   (960,540) 是屏幕正中，只对「点击任意区域继续」那种"点哪都算"的页有效。
        #   ⚠️ 结算可能是**连续两页**（判决页 → 详情页），所以本状态会**反复点** —— 这是对的。
        # ★★★★ 2026-10-19（_s19 实锤）：**无鼠标模式吞点击 → ~ 键兜底** ★★★★
        #   现场：迷失详情页「点击继续」点了 5 分钟纹丝不动（IPC tap/长按/拖动/
        #   屏幕中央/adb shell input tap **全部无效**——09-29 的"adb 能推进"是
        #   鼠标模式下的旧证据）。用户点破：**进对局后游戏是「无鼠标模式」，
        #   UI 点击全被吞；按 ~ 呼出鼠标才能点**（`core/input.py` SCANCODE["~"]=41
        #   早在 09-27 就标注了这个键位，但一直没接进流程）。
        #   ⇒ 同一页点满 `STUCK_TAPS` 次仍停在原页 ⇒ 按一次 ~ 再点。
        #   ⚠️ ~ 是 **toggle**：若当前其实有鼠标，按一下会**进入**无鼠标模式 ⇒
        #      每页最多按 `TILDE_MAX` 次，绝不盲目连按。
        # ★★★★ 2026-10-20 凌晨（_s23 实锤）：旧「指纹」判据**在真机上永不触发** ★★★★
        #   现场：结算页点「继续」14 分钟纹丝不动，~ 一次都没按 ——
        #   抓帧实锤：OCR 锚点逐拍 ±4px 抖（「迷失」x=598↔603），恰跨 `//40`
        #   桶边界（598→14，600→15）⇒ 旧指纹**每拍都变** ⇒ `_page_taps`
        #   永远清零 ⇒ ~ 兜底从未生效。
        #   ⇒ 同页判据改**容差比较**：keys 相同 + 每个锚点位移 ≤6px = 同页
        #      （跨页时 keys 必变 ⇒ 不会把两页误判成同页）。
        _cur_keys = tuple(sorted(s.get("keys") or []))
        _cur_anch = {k: (int(v[0]), int(v[1]))
                     for k, v in (s.get("anchors") or {}).items()}
        _same = (self._page_keys == _cur_keys
                 and self._page_anchors is not None
                 and set(self._page_anchors) == set(_cur_anch)
                 and all(abs(_cur_anch[k][0] - self._page_anchors[k][0]) <= 6
                         and abs(_cur_anch[k][1] - self._page_anchors[k][1]) <= 6
                         for k in _cur_anch))
        if not _same:
            self._page_keys = _cur_keys
            self._page_anchors = _cur_anch
            self._page_taps = 0
            self._tilde_count = 0
        self._page_taps += 1
        if self._page_taps > self.STUCK_TAPS and self._tilde_count < self.TILDE_MAX:
            self._tilde_count += 1
            self._page_taps = 0
            self.act(ctx, "同一页点 %d 次没翻页 → 第 %d 次按 ~ 呼出鼠标"
                          "（无鼠标模式吞点击）" % (self.STUCK_TAPS, self._tilde_count),
                     READY["settle_continue"], ctx.inp.key_tap, "~",
                     why_not="落点未实测验证")
            return None
        pt, src = self._continue_pt(s)
        self.act(ctx, f"点「继续」{pt}（{src}）",
                 READY["settle_continue"], ctx.inp.tap, pt[0], pt[1],
                 why_not="落点未实测验证")
        return None

    # 结算页两类"继续"文案。**按钮优先**（"点击继续"是实心按钮；"点击任意区域继续"点哪都算）。
    CONTINUE_KEYS = ("点击继续", "点击任意区域继续")


    @classmethod
    def _continue_pt(cls, s):
        """给出本次该点的 (x, y) 与来源说明。**按 OCR 框**，读不到才退到屏幕中央。"""
        anchors = s.get("anchors") or {}
        for k in cls.CONTINUE_KEYS:
            if k in anchors:
                return anchors[k], f"OCR框「{k}」"
        return config.SETTLE_CONTINUE_PT, "屏幕中央(兜底·OCR没给框)"


ALL = [Prepare, LobbyWait, EnterGate, Explore, EntryNodeState, FollowLine, Loot, Combat,
       Extract, MapNav, Evacuate, Submit, Settle]
