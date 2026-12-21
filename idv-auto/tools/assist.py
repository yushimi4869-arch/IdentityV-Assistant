# -*- coding: utf-8 -*-
"""受控实测助手：用户实战时，由 Fairy 代按的几个动作。

════════════════════════════════════════════════════════════════════
为什么需要它（而不是直接开状态机）
════════════════════════════════════════════════════════════════════
状态机的 `Combat` / `Evacuate` 还是 `_Uncalibrated`（一个输入都不发），
`READY` 开关**当时也几乎全 False**（注：`motion` 已于 2026-09-28 真机验证后开闸 —— 但那是
**状态机**用的，本助手不驱动 `KeyMotion`）—— 直接开闸 = 一次性放开一堆没验证的动作。
用户要测的是**屈指可数的几个键**，所以这里做的是**外科手术式**的放闸：
一个独立的、白名单只有 4 个输出的守护进程，和状态机互不干扰。

════════════════════════════════════════════════════════════════════
★ 白名单（除这几个，一行输入都不发）
════════════════════════════════════════════════════════════════════
    【接战序列】雷达见怪 → ①切武器 → ②转身瞄准 → ③武器技能 → ④出刀
      key_tap("4")        ① 切武器        ← **每局固定第 4 栏**（用户 2026-09-27 确认）
                                            ★ **必须最先做**：手持提神嗅盒时点左键 =
                                              「启用/取消嗅盒」，**不是攻击**（用户原话
                                              "没切换到武器就遭了"）。按 4 是幂等的，安全。
      tap(ATTACK_PT)      ④ 攻击（**无鼠标模式**下 = 鼠标左键）
      key_tap("r")        ③ 武器技能 R    ← ★ 用户指定「优先级最高，怪一逼近就用」
                                            原先是**只**挂 F6 热键、接战从不按（日志核实：
                                            整场 46 刀 / R 仅 1 次手动）。现按 SKILL_CD 节流。
        出刀细节：**两档** —— 近=r≤ENGAGE_R 轻刀(点一下)｜中距=瞄准后**长按鼠标出蓄力斩**
                  （见 CHARGE_R / CHARGE_MS；`--no-charge` 可关；`--no-skill` 关 R）
    key_tap("f")          拾取 / 交互     ← ① 用户按 cue 热键 F5 点名
                                          ② ★ 检出「可拾取」面板时**自动**（见 try_pickup；`--no-pick` 可关）
    key_tap("h")          拾取全部       ← 仅 `--pick-all` 时（★ 该键尚未实测，默认不碰）
    key_tap("l")          揭示真相        ← **只在检出提交界面 + 画面静止**时

    ── 嗅盒 buff 回归（接战**会把 buff 顶掉**，打完要换回来；2026-09-27 用户指定）──
      key_tap("1"/"2"/"3")  换回手持嗅盒   ← 用户确认「123 都是提神嗅盒」→ 按槽位键幂等、安全
      tap(ATTACK_PT)        点左键**启用**  ← ⚠️ 这是 **toggle**，不是"开"！
      ★ 顺序铁律：**读 → 判 → 按 → 复读校验**，绝不盲按（盲按会把**开着**的嗅盒关掉）
         · 读数 = `hud.ItemSlotReader`（纯 cv2，1.9ms/次）：黄条=启用中｜蓝条=有条未启用｜
           无条+锤扳手=0 耐久。黄/蓝/无之间的空档是 **103px vs 0px**（绝对空档）
         · 动手**前** buff 就没开 → 什么都不做（不主动制造新状态）
         · 三个嗅盒槽**全耗尽** → 不换回、不空按，**更不许误按武器槽**（该去大厅修）
         · 点完左键复读：没读到黄条 → 如实报"没成"；连续 `SNIFF_NOCHANGE_LIMIT` 次 → 停用
         · 时机卡死：**雷达上没怪 ≥ `SNIFF_PEACE_SEC`** 才动手 —— 怪在旁边时手持嗅盒
           点左键**不攻击**，等于把自己挂上去。`--sniff off` 可整条关掉
         · ⚠️ 本机**尚未实机验证**（只过了离线样本与决策单测）→ 真机第一次跑请盯日志

    ── 负重 → **主动**启用嗅盒（2026-09-27 用户指定；与上面「打完换回」同源）──
      key_tap("1"/"2"/"3")  换上嗅盒    ← 负重 ≥ 中等时**主动**开，抵消体力消耗
      tap(ATTACK_PT)        点左键**启用**
      ★ 用户原话：「**没有出现红黄提示一律判定为轻负重**；加这个的判定是因为**负重越大体力条
        消耗越快、移动速度越慢**，这个时候就可以使用提神嗅盒来抵消体力消耗。」
      ★ 判据 = `hud.LoadReader`（角色旁**小人形剪影**，固定屏位 ≈(979,750)）：
        红=严重(heavy) / 黄=中等(medium) / 无红黄=轻(light·默认)。纪律同上面那条：
        **读 → 判 → 按 → 复读校验，绝不盲按**（决策在纯函数 `plan_load_sniff`）。
      ★ 与「打完换回」的**关键区别**：这条**只在嗅盒没开时才按**（纯函数卡死）⇒ 唯一危险
        方向（盲按 toggle 把**开着**的 buff 关掉）**结构上不存在** —— 它只会把 buff 打开。
        `--load-sniff off` 可关（只记录、不自动开）。
      ⚠️ 负重三态**每态仅 1 帧**（D018）→ 真机第一次跑请盯 `[load]` 那几行核对 tier。

    ── 开局例行（在上面这些**之前**先跑一遍，2026-09-27 15:47 用户指定）──
      tap(...)  大厅「维修物品」：点「背包」→「维修全部」→「确定」→ 左上角返回
                ★ 逻辑在 `core/lobby.py`。铁律：**先 OCR 认出界面，再点 OCR 认出来的框**
                  （唯一写死的坐标是没有文字的左上角返回箭头，且按分辨率缩放）
                ★ 花费超过 `--lobby-repair-max-spend`（默认 20000 墨迹）→ **不点确定**
                ★ `--lobby-repair auto(默认)/on/off`；不在大厅就跳过（人已经进局了）

════════════════════════════════════════════════════════════════════
触发条件（为什么这么卡）
════════════════════════════════════════════════════════════════════
· 接战：`RadarReader` 检出**雷达上的紫色怪物标记** → **过远近闸**（分两档，见上）
  → **①切武器(按4) → ②自动转向对准该方位 → ③按R → ④点屏幕中心出刀**（全在 `_engage()`）。
  —— 雷达只在对局内存在，所以这同时把"大厅里乱点 UI"挡在门外。
  —— ⚠️ 游戏**没有**"自动锁定最近的怪"这个功能（这是会话#1 的误区，已修正）：
     必须**先把视角转到怪那一侧**，挥刀才可能命中。朝向靠雷达**视场锥**（=朝向指示器，见 cone_angle），
     `Δ = 怪方位 − 锥方位`，闭环拖拽收敛（见 aim_at_threat）。
  —— ⚠️ **转向途中怪从雷达消失 ≠ 别出刀**（2026-09-27 修的 bug）：只有"一段都没拖就没了"
     才放弃；"已经转过身才没了"多半是它贴到身上 → 照砍。详见 `tick()` 第 5 步注释。
· OCR（拾取面板 + 提交界面）：**全在后台线程**（见 `_ocr_loop`），主循环只"发帧 / 读结论"，
  一次都不阻塞 —— 2026-09-27 用户反馈「OCR 太慢」后改的架构（原先面板同步 OCR 每 1.5s 吃 379ms）。
  另外把 OCR 参数也调快了（见 `hud.OCR_PANEL / OCR_FULLSCREEN`）：
  面板 **127ms**（原 379ms）、全屏提交界面 **~1.0s**（原 ~1.6s）—— 关键杠杆是 `rec_batch_num`
  （yaml 默认 32 是 **GPU** 调的，CPU 上改 6 反而快 1.6~3 倍），不是 det 缩放。
  ⚠️ **GPU 加速这条路本机走不通**：onnxruntime-gpu 1.26 要 CUDA 12 ABI，机器上是 CUDA 13.2
     → 必然静默退回 CPU。`hud.cuda_available()` 会实建 session 去核验，`--gpu` 可现场试。
· 拾取：`PickupReader` 检出右上角**「可拾取」面板**才按 `F` ——
  —— 「面板弹出」= 人站在可拾取物前，此时 `F` 才是"拾取当前项"（不然 F 是别的交互）。
  —— **不是**靠 3D 模型/物品识别：那玩意儿在光照/距离/遮挡下没法标定（见 STATE「已否决」的教训）。
· `L`：**只在提交界面**。设置页里 `L` 写的是「中止探索」——
  在局内乱按**可能直接放弃本局**，所以这条闸卡得最死：`SubmitReader` 命中
  **且** 画面静止 ≥IDLE_SEC。其余任何时候都不按。
· `F`：用户用 cue 热键点名，我不瞎猜时机（否则分不清是哪一方的按键生效）。
· `R`：**两条路**都在 —— 接战时自动按（③，见上），也可用 cue 热键 F6 点名。

════════════════════════════════════════════════════════════════════
安全（灰度第一次真发输入）
════════════════════════════════════════════════════════════════════
1. ~~启动前 `probe_mouse_mode()` 必须是 nomouse，否则拒绝启动~~ ← **已废弃（会话#1 血的教训）**
   启动那会儿人多半还在**大厅/菜单**，而探测靠"点击→见攻击动画"，大厅里点击本就没动画
   → **必然误判成"有鼠标模式"** → 把整场会话静默废掉。用户也确认「进游戏后默认就是无鼠标模式」。
   → 改为：**默认不探、直接开跑**；改用 "攻击前后画面有没有变化" 的**证据式自检**（`_check_hit`）兜底。
      真想要启动探测就加 `--probe`（仅打印参考，**不再拦启动**）。
2. 急停三保险：**END 单击 / ESC 长按**（见 KillWatcher）+ `--sec` + `--max-actions`
   + 文件哨兵 `logs/ASSIST_STOP`（出现即停）。
3. `--dry`：全程**零输入**，只跑感知与打印 —— 用来在开跑前自检链路。
4. 每个动作**前 1 帧 + 后 N 帧**存盘 → 这就是"这一刀/这一下有没有生效"的铁证。
   攻击还**当场**比对前后帧：连续 `ATTACK_NOCHANGE_LIMIT` 次画面纹丝不动 → 自动**停用攻击**并告警。

用法：
    $PY tools/assist.py --dry                 # 自检，零输入（随时可跑）
    $PY tools/assist.py --sec 900 --max-actions 40
    $PY tools/assist.py --lobby-repair off    # 开局不修物品，直接进主循环
    $PY tools/lobby_repair.py                 # 单独跑维修（**默认零输入探针**，--go 才真点）
"""
import argparse
import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2                                      # noqa: E402
import numpy as np                               # noqa: E402

import config                                   # noqa: E402
from core import capture, hud, hotkey as hk, input as idv_input, lobby, probe  # noqa: E402

JPEG_Q = 92                                     # 证据帧用 JPEG（PNG 太大：1080p 约 1.5MB/张）

# ── 参数 ────────────────────────────────────────────────────────────
ATTACK_PT = (960, 500)          # 攻击落点：屏幕中央，避开底部技能栏 (y>960) 与右侧 UI (x>1830)
ATTACK_INTERVAL = 0.6           # 两刀最小间隔（秒）：攻击动画约 0.5~0.8s
# ★★ 用户 2026-09-27 23:0x 指出：**挥武器有僵直** —— 上一刀的挥砍/收招动画期间，
#    新一轮「瞄准→拖拽」会被吞。22:10:44 实测铁证：蓄力斩后 ~1s 就开瞄，
#    4 段拖拽锥角总共只动 ~30°（正常 ±128°），Δ 永远卡 ±180° → 对空气连砍。
#    → 攻击后按**刀种**等收招，收招期内**只读不动**（连转向拖拽都不发）：
#        light  = 轻刀（点击）                          → 1.0s
#        charge = 蓄力斩（长按 CHARGE_MS + 挥砍 + 收招）→ 2.0s
#    ⚠️ 首版估计值（各刀种僵直时长没实测）→ 实战后按 `[assist] 上一刀…收招中` 日志的
#       频率校准：太保守=缩手缩脚，太激进=回到"拖拽被吞"。
ATTACK_RECOVER = {"light": 1.0, "charge": 2.0}
SUBMIT_POLL = 2.5               # 提交界面 OCR 的最小间隔（全屏 OCR 在 CPU 上 ~0.8~1.2s）
IDLE_SEC = 1.0                  # "画面静止"阈值：静止这么久才可能查提交界面
IDLE_DIFF = 2.0                 # 降采样灰度差的静止判据（0~255）
L_COOLDOWN = 30.0               # 按过 L 之后的冷却（防连按；之后画面已进结算）
AROUND_N = 6                    # 动作前后各存几帧作证据
ATTACK_MIN_DIFF = 0.8           # 攻击后画面灰度平均差低于此 → 判"这一刀没生效"（0~255）
ATTACK_NOCHANGE_LIMIT = 3       # 连续这么多次"没生效" → 停用攻击（几乎可以断定不是无鼠标模式）
STOP_FILE = os.path.join(config.LOG_DIR, "ASSIST_STOP")
FRAME_DIR = os.path.join(config.LOG_DIR, "assist_frames")

CUE_F, CUE_R, CUE_L = "F5", "F6", "F7"   # 用户用的 cue 热键（见 core/hotkey.py 安全区说明）
CUE_CALIB = "F4"                # ★ 转向标定（站定不动时按一下；见 _calibrate_turn）

# 转向拖拽（标定用）：右半屏、避开底部技能栏 (y>960) 与右侧 UI (x>1830)
# ★ 这里是**转向参数的真源**；`config.MOTION`（给状态机用的 KeyMotion）与它字面一致。
#   改这里 → 记得同步 `config.MOTION["turn_anchor"] / ["deg_per_px"]`。
TURN_ANCHOR = (1400, 540)
CALIB_DX = 200                  # 标定用的拖拽像素

# ── 自动瞄准（怪出现时先转向、对准了再砍）────────────────────────────
# 依据：2026-09-27 会话#2 实测 —— **右拖 dx>0 ⇒ 视角顺时针转**；200px ⇒ +18.4°
#   ⇒ 增益 ≈ 0.092 °/px（转 1° 约 11px）；左拖回位基本可逆（−26.4° vs 起始 −28.0°）。
# 要转的角度 Δ = **怪方位 − 锥方位**（雷达固定北向，两者同坐标系，直接相减）。
# ⚠️ 只有 **一次** 标定样本，线性未经复核 → 所以这里一律**闭环迭代**：
#   一次只转一段 → 重读锥角 → 再修正。增益就算偏 20% 也能收敛，比开环赌准得多。
AIM_GAIN = 0.092        # °/px（右拖为正）= F4 标定值
AIM_TOL_DEG = 12.0      # |Δ| ≤ 此值 ≈ 已对准，允许砍
AIM_CHUNK = 350         # 单次拖拽像素上限（拖太远会出屏 / 被当成别的动作）
AIM_MIN_R = 0.60        # 视场锥集中度低于此 = 读数不可信（实测怪物贴脸那帧掉到 0.47）→ 不许硬转
AIM_SETTLE = 0.35       # 拖完等视角稳定的秒数
AIM_MAX_STEPS = 4       # 闭环修正最多转几段（每段都重读锥角）；超了就别再空转，直接砍
                        # 每段上限 AIM_CHUNK(350px) × 0.092 ≈ 32° → 4 段约 128°/tick，
                        # 背面 180° 大概两个 tick 收敛（实测远怪 Δ=−129° 那批就是这种）

# ── 拖拽吞没检查（2026-09-27 22:5x 背后绕背实战暴露）─────────────────────────
# 实测：怪绕到背后时连拖 4 段、锥角总共只动了 ~30°（正常 4 段该 ±128°）→ Δ 永远卡在
# ±180°，工具对着空气连砍。逐帧核对：**有的步骤拖拽被游戏吞了**（受击硬直/动作锁期间
# 相机输入无效），锥角只在受击抖动时随机挪一点。
# → 每次拖完**复读锥角**：预期该动 ≥AIM_SWALLOW_MIN_DEG、实际只动了更少 = 这一拖被吞；
#   连续 AIM_SWALLOW_LIMIT 次 → **放弃本轮对准**（新状态 `stuck` → 不出刀，背对怪空砍毫无意义）。
AIM_SWALLOW_MIN_DEG = 10.0
AIM_SWALLOW_LIMIT = 2

# ── 接战远近闸（2026-09-27，用户选「只在 r 小于阈值时才接战」）──────────────
# r = 雷达怪标记到盘心的像素距离（越小越近，见 hud.RadarReader.detect_threat）。
# 实测 r 分布（87 个检出怪帧：assist 49 + run4 24 + run5 14）：
#     13..23 密集簇（27 个）= 贴脸 ｜ 26..60 中距 ｜ 65..163 长尾（远）
#   **没有干净空档** → 阈值必然带裁量，取 60：
#   · 远尾（>60）正是用户抱怨的"朝远处怪转视角"那批，整批排除；
#   · 保留 13..60（约 63%），怪一接近就转身 —— 转向要 ~1s，这段时间它还在靠近，
#     到脸前基本已对准（实测"贴脸"帧 r=15~18 就是这么来的）。
# ⚠️ 首版估计值。每次接战/跳过都打日志（含 r）→ 实测后按数据调，或 `--engage-r` 现场调。
ENGAGE_R = 60.0
FAR_LOG_SEC = 2.0       # "怪还太远 → 不接战"的告警节流（秒）

# ── 蓄力攻击（2026-09-27 用户：「距离还不近的时候瞄准然后蓄力也是可以的」）──────
# 无鼠标模式下 **按住左键不放 = 蓄力斩**（长按鼠标）。于是攻击分两档：
#     r ≤ ENGAGE_R            → 轻刀（tap 一下）
#     ENGAGE_R < r ≤ CHARGE_R → 先瞄准对准，再**长按 CHARGE_MS** 出蓄力斩
#     r > CHARGE_R            → 连蓄力都够不着，不接战（只节流告警）
# CHARGE_R 的依据（不是拍脑袋）：r 实测分布里 61..115 是**一整段密集带**，
#   之后直接跳到 163（=雷达扫描区边缘，见 ENGAGE_R 注释）。取 110 = 把 61..115
#   整段纳入蓄力圈，同时排除 163 那种贴边缘的读数。⚠️ 首版估计，`--charge-r` 可调。
CHARGE_R = 110.0
# ⚠️ **CHARGE_MS 完全未标定** —— 没人知道这游戏蓄满要多久。取 800ms 的理由是
#    "宁可长按到满、也别短按成轻刀"（多数游戏蓄到顶会自己出刀）。
#    实测后按表现调（`--charge-ms`）；**若长按过久变成了别的动作，立刻调小告诉 Fairy**。
CHARGE_MS = 800
ATTACK_HOLD_MS = 60     # 轻刀的按下时长（原先写死在调用处）

# ── 接战序列：切武器(4) → 武器技能(R) → 轻刀/蓄力 ─────────────────────────
# ★ 2026-09-27 15:3x 用户**明确指出**（原话）：
#   ·「如果识别到怪物进入接战状态，且当时手持物不是武器，要**立马**切换到武器」
#   ·「123 都是提神嗅盒，**4 是武器**」（→ 我已追问：**每局固定不变**，之后所有自动化按此槽位）
#   ·「遇到怪按 R 没用，**这个优先级最高**（怪物距离一逼近就用）」→ 接战要按武器技能 R
#   ·⚠️「用嗅盒时如果遇到怪物没切换到武器就遭了」—— **手持嗅盒时点左键 = 启用/取消嗅盒，
#     不是攻击**。所以"切武器"必须发生在**点左键之前**，否则这一刀会变成开关道具。
#   用户还确认：**切武器会把嗅盒 buff 顶掉**（加速/免体力消失）→ 接战后要重新启用嗅盒。
#   因为 4 恒为武器栏 ⇒ **按 4 = 手持武器**，幂等、安全 → **不需要先做视觉识别**，无条件按。
SWITCH_ITEM4 = "4"      # 武器栏位（`--weapon-slot` 可改；用户确认恒为第 4 栏）
SWITCH_SETTLE = 0.30    # 按 4 之后等武器"上手"的秒数（太短 → 第一刀可能还拿着嗅盒）
SKILL_KEY = "r"         # 武器技能（`IDV_KEYS["weapon_skill"]`）
SKILL_CD = 6.0          # ★**未标定**：武器技能的冷却秒数。日志每按一次都打"距上次R Ns"，
                        #   用户可据此实测真实 CD 再改（`--skill-cd`）。
                        #   取偏小值是有意的：用户要"一逼近就用"，撞到 CD 顶多是空按一次。
SKILL_SETTLE = 0.20     # 按 R 后等技能起手的秒数
# ★★ 2026-09-27 20:0x 用户真机反馈：「R 键开得太早了，改成**怪贴近雷达后**再按。」
#   原先 R 在接战第③步**无条件**按（只要过了 CD）→ 实测按在 r=109 / r=67 那种远距，
#   等于对着空气放技能（该技能是**格挡**，怪没贴上来时毫无意义，还白吃一次 CD）。
#   `r` = 雷达怪标记到**盘心**的像素距离（见 hud.RadarReader.detect_threat）。
#   实测 r 分布（本仓 316 帧 + 历史）：**13~23 贴脸簇** ｜ 26~60 中距 ｜ >60 远尾
#   → "贴近"取 **45**（用户 2026-09-27 20:0x 确认）：
#     · 落在中距带内、明显已靠近； · 又留出余量，不至于等它真贴上脸才放（格挡就晚了）。
#   ⚠️ 首版估计，`--skill-r` 可现场调；日志会写「R 等怪贴近(r=..>..)」方便对照。
#   读不到 r（`None`）→ **不按**（宁可不放，也不对着不确定的方位空按）。
SKILL_R = 45.0

# ── 提神嗅盒：手持 buff 的**回归**（切武器会顶掉，打完要换回来）─────────────
# 依据见 `core/hud.py` 的 `ItemSlotReader`（★ 用户 2026-09-27 给的 4 张 P0-8 样本标定）：
#   槽 1/2/3 = 提神嗅盒（4 = 武器、alt = 夜视仪）；**黄条 = 启用中**、蓝条 = 有条未启用、
#   没有条 + 锤扳手「维修」标记 = 0 耐久。三态之间是 **103px vs 0px** 的绝对空档，
#   所以"颜色 + 有无"是可靠判据（⚠️ 但**条长 ≠ 耐久百分比**，别拿它算）。
# 用户原话：「**切武器会把嗅盒 buff 顶掉**（加速/免体力消失）→ 接战后要重新启用嗅盒」。
SNIFF_POLL = 0.6        # 嗅盒槽位轮询间隔（纯 cv2、**不碰 OCR**；单次 read 实测 **1.9ms**）
SNIFF_SETTLE = 0.35     # 按槽位键 / 点左键之后等界面反应的秒数
SNIFF_PEACE_SEC = 1.5   # 雷达上**连续这么久没怪** → 才算"打完了"，才去换回嗅盒
SNIFF_NOCHANGE_LIMIT = 2  # 连续这么多次"点了左键却没读到黄条" → 停用嗅盒恢复并告警

# ── 负重 → **主动**启用嗅盒（用户 2026-09-27 的原文与理据）────────────────────
# 用户原话：「**没有出现红黄提示一律判定为轻负重**；加这个的判定是因为**负重越大体力条
#   消耗越快、移动速度越慢**，这个时候就可以使用提神嗅盒来抵消体力消耗。」
# 判据：`core/hud.py::LoadReader` —— 角色旁**小人形剪影**（固定屏位 ≈(979,750)）：
#   红 H≈175 → `heavy`(严重)｜黄 H≈22 → `medium`(中等)｜无红黄 → `light`(轻·**默认档**)。
# ★ 触发档 = heavy / medium（light 与"读不到"都不动）。
# ★ 与「打完换回嗅盒」的区别（也是它更安全的原因）：恢复是"打完把顶掉的 buff 换回来"
#   （动手前 buff **开着**）；这条是"负重上来了主动开"（动手前 buff **没开**，纯函数卡死）
#   ⇒ 唯一危险方向（盲按 toggle 把开着的 buff 关掉）**结构上不存在**。
# ⚠️ 三态门槛 `LOAD_MIN_PX=250` 落在 [0, 580+] 的**绝对空档**里；但**每态仅 1 帧**(D018)
#   → 真机第一次跑请盯 `[load]` 基线/变化两行，核对 tier 与红黄 px 数。
# ⚠️⚠️ 2026-09-27 20:0x **真机把这条判据证伪了** → 默认已切成 `off`（只记录、不按）：
#   `LoadReader` 用的是**固定屏位** `LOAD_BOX=(934,706,1014,788)` + 颜色阈值。真机实据：
#     · **漏报**：负重剪影是挂在角色**手边**、随角色姿态/站位移动的 —— 角色一动，固定框就
#       指到了墙/柱子上 → 整局 56 帧全读 `light`（red_px=0）。见 `logs/diag/full_real.jpg`。
#     · **误报**：颜色判据会被**场景**骗 —— 13:25 拾取那几帧框住的是**红墙**（read 成 heavy）、
#       13:23 那帧框住的是**木地板**（read 成 medium）。见 `logs/diag/roi_fp_*.jpg`。
#   ⇒ 结论：**固定 ROI + 颜色**这套对负重不可用（这是设计错，不是阈值没调好）。
#     重新标定前默认 `off`（只把 `[load]` 变化写进日志攒样本）。
#     ⚠️ 本轮没出事故**纯属侥幸**：那几次假 `heavy` 恰好撞上"嗅盒开着/全耗尽"，
#       被 tick 5.6 的 `not active and usable` 挡住了才没误按；换个状态就会真按键。
#   → 要重新启用：`--load-sniff auto`（**等判据重标定后**）。
LOAD_SNIFF = "off"                       # "auto"=负重≥中等就主动启用嗅盒｜"off"=只记录不动手
LOAD_SNIFF_TIERS = ("heavy", "medium")   # 触发档（light / 读不到 → 不触发）
LOAD_POLL = SNIFF_POLL                   # 负重读数节流（同一个 ROI 级 cv2 ~1ms，不碰 OCR）
LOAD_SNIFF_CD = 8.0                      # 两次"负重启用嗅盒"尝试的最小间隔（防日志刷屏 / 连按）

# ── 接战前的一道闸：**画面里没有局内 HUD → 不接战** ────────────────────────
# 依据见 `core/hud.py::hud_present`（★ 2026-09-27 17:5x 实测：`RadarReader` 在**安卓桌面**上
# 也报 `found=True`）。判据 = 底部中央「Tab」键位提示白字的亮度（非局内 0~51 vs 局内 ~185）。
HUD_GATE = True         # `--no-hud-gate` 可整条关掉（只在非局内画面上试动作时用）

# ── 自动拾取（2026-09-27 用户要求「自动检测到物品并拾取」）──────────────────
# 判据见 hud.PickupReader（右上「可拾取」面板，OCR 命中 '可拾取'/'拾取全部'）。
# ★ 2026-09-27 15:2x 用户反馈「物品检测间隔能短一些吗，体感还是有点慢」→ 收紧：
#   面板 OCR 实测只有 ~127ms（bn6 后），原 1.5s 的轮询**纯粹是浪费**。
#   端到端延迟 ≈ 发帧节流(PUBLISH_SEC 0.15 / 2 均值) + 轮询间隔(PICKUP_POLL) + OCR(0.127)
#     原值 1.5s → 最坏 ~1.75s；现值 0.4s → 最坏 ~0.65s。
#   ⚠️ PICKUP_CD 只敢从 3.0 收到 2.5：面板刷新要时间，压太狠会连按 →
#     自检判"按了没变化" → 3 次就把自动拾取停掉。这条改小需先看实战日志。
PICKUP_POLL = 0.4       # 面板 OCR 轮询间隔（OCR ~127ms ⇒ 占空比 ~32%，安全）
PICKUP_CD = 2.5         # 两次按 F/H 的冷却（面板会停留，防连按）
PICKUP_MIN_DIFF = 0.5   # 按完后面板 ROI 灰度差低于此 → 判"这一下没生效"（0~255）
PICKUP_NOCHANGE_LIMIT = 3   # 连续这么多次没生效 → 停用自动拾取并告警
PICKUP_STALE = 1.5      # 后台 OCR 的拾取结论超过这么久没刷新 → 当"没有面板"（别用旧结论）
PUBLISH_SEC = 0.15      # 主循环把帧"发"给后台 OCR 线程的节流（别每帧 memcpy 6MB）

# ── 自动「开箱 / 开门」交互（★ 用户 2026-09-28 要求：识别箱子并交互 + 识别门并交互）──
# 两组判据（都从用户给的 F9 无损样本标定）：
#   · **箱子/物件** = `hud.InteractBadgeReader`（**世界锚定**的「F」徽章，模板匹配；
#     绝对空档 [0.605, 0.875]，阈值 0.75；21.4ms/次 → **跑在后台线程**）。
#   · **门** = `hud.DoorPromptReader`（**固定屏位**「手形图标 + 环形进度」，早已落地；
#     在 pngshots/p1_door2 上 6/14 命中，全是有气泡的门帧）。
# ⚠️ **开箱是连续点按 F**（进度才推进，实拍 s19「按下F进度还是0」→ s20「连续点按开箱中」）
#    → 只要徽章还在就按，用 `CHEST_CD` 节流；门按一次即可（`active` = 环在转 = 已在交互）。
# ⚠️ F 与自动拾取**共用**键 → 本功能按完 F 也刷新 `last_pickup`，避免同一下里连按两次。
CHEST_POLL = 0.5        # 后台线程跑徽章匹配的间隔（21.4ms/次 → 占空比 ~4%，安全）
CHEST_CD = 0.6          # 两次按 F 的冷却（★未标定：开箱动画多快能吃掉一次按键）
CHEST_STALE = 1.5       # 徽章结论超过这么久没刷新 → 当"没有徽章"（别用旧结论）
CHEST_MIN_DIFF = 0.5    # 按完后徽章 ROI 灰度差低于此 → 判"这一下没生效"（0~255）
CHEST_NOCHANGE_LIMIT = 5   # 连续这么多次没生效 → 停用本功能并告警
DOOR_CD = 1.2           # 门的两次按 F 冷却（开门有"环转一圈"的动画，别连点）
INTERACT_R = 0.10       # 证据帧 ROI：以徽章/环心为中心的方框半径（占比，看画面短边）
# 门的两种类型 → 中文标签（日志用；判据见 core/hud.py::DoorPromptReader，3 模板 0.75 阈）
#   ⚠️ `indoor_opened`（已开门）**不在可按名单里** —— 按了会把刚开的门又关上（真机踩过）。
DOOR_KIND_ZH = {"gate": "大门/等待房间门·**需等进度环**",
                "indoor_shut": "室内门·**未开**（可推）",
                "indoor_opened": "室内门·**已开**（禁按）"}


def wrap180(d):
    """把角度差折到 **[−180, 180)**（边界 ±180 归到 −180）。"""
    return ((d + 180.0) % 360.0) - 180.0


# ── 嗅盒回归的纯决策（零副作用 → 可在 tools/selftest.py 里单测）────────────
def plan_sniff_restore(pre, now, weapon_slot=SWITCH_ITEM4):
    """打完怪要不要把嗅盒换回来重新启用？返回 `(act, slot, why)`。

    `pre` = **动手（按 4 切武器）之前**的嗅盒读数；`now` = 现在（打完）的读数，
    两者都是 `Assist._read_sniff()` 的返回：
        {"active": 有没有正开着(黄条), "slot": 开着的槽, "usable": [有条可用的槽], "depleted": [...]}

    为什么单独抽成纯函数：这段逻辑踩一次就是**盲按 toggle 把 buff 关掉**，
    所以它必须能被离线断言（见 `tools/selftest.py::test_sniff_plan`）。

        act=False           什么都不做（`why` 说明理由）
        act=True, slot="1"  按 `slot` 换回手持 → 再点一次左键（toggle 启用）
    """
    if not (pre or {}).get("active"):
        return False, None, "动手前嗅盒就**没开**（没有 buff 需要恢复）→ 不碰"
    if (now or {}).get("active"):
        return False, None, "切武器后 buff **仍在**（读数说还开着）→ 无需恢复（不盲按 toggle）"
    usable = list((now or {}).get("usable") or [])
    if not usable:
        return False, None, ("三个嗅盒槽**全部耗尽**（%s）→ 换回去也没用：不空按；"
                            "**绝不误按武器槽 %s** —— 该去大厅点「维修全部」"
                            % ((now or {}).get("depleted") or "无条", weapon_slot))
    slot = (pre or {}).get("slot")
    if slot not in usable:
        # 原手持那个槽打坏了 / 读到别的槽去了 → 退到第一个能用的嗅盒（三个是同一件道具）
        slot = usable[0]
    return True, slot, ("把嗅盒换回手持（按 %s）再点左键重新启用"
                        "（动手前的手持槽 %s）" % (slot, (pre or {}).get("slot") or "?"))


# ── 负重 → 嗅盒 的纯决策（零副作用 → 可在 tools/selftest.py 里单测）────────────
def plan_load_sniff(load, sniff, tiers=LOAD_SNIFF_TIERS, weapon_slot=SWITCH_ITEM4):
    """负重 ≥ 中等、且嗅盒**没开着** → 要不要主动换上嗅盒并点左键启用？返回 `(act, slot, why)`。

    `load`  = `hud.LoadReader.read()` 的返回：`{"load": "heavy"/"medium"/"light"/None, ...}`
    `sniff` = `Assist._read_sniff()` 的返回：`{"active","slot","usable","depleted",...}`
    `tiers` = 触发档（默认 heavy/medium）。

    为什么单独抽成纯函数：这条虽然**只在没开时才按**（安全方向单一），但"按哪个槽 /
    什么时候按"错了就是白耗耐久、或在大厅乱按。逻辑要能离线断言
    （见 `tools/selftest.py::test_load_sniff`）。

        act=False           什么都不做（`why` 说明理由）
        act=True, slot="1"  按 `slot` 换上嗅盒 → 再点一次左键（toggle **启用**）
    """
    lv = (load or {}).get("load")
    if lv is None:
        return False, None, "负重读不到（非局内 / ROI 越界）→ 不碰"
    if lv not in tiers:
        return False, None, ("负重=%s（%s）→ 不用嗅盒抵消"
                            % (lv, "轻负重·默认档" if lv == "light" else lv))
    if (sniff or {}).get("active"):
        # ★ 关键：已经开着就别按 —— 左键是 toggle，按下去会把**开着**的 buff 关掉（危险方向）
        return False, None, ("嗅盒**已开着**（槽%s）→ 不碰"
                            "（盲按 toggle 会把它关掉）" % (sniff or {}).get("slot"))
    usable = list((sniff or {}).get("usable") or [])
    if not usable:
        return False, None, ("三个嗅盒槽**全耗尽**（%s）→ 换上去也没用：不空按；"
                            "**绝不误按武器槽 %s** —— 该去大厅点「维修全部」"
                            % ((sniff or {}).get("depleted") or "无条", weapon_slot))
    slot = usable[0]        # 三个槽是同一件道具（用户确认）→ 用第一个能用的
    return True, slot, ("负重=%s → 主动换上嗅盒（按 %s）并点左键启用，抵消体力消耗"
                        % (lv, slot))


# ── 雷达「视场锥」= 朝向指示器（★ 2026-09-27 实测，原型）────────────────
# 依据：core/hud.py 顶部注释早就写着雷达含「上方视场锥」。
#   对 shots/run4/f_*.jpg 扫 30 帧验证：以圆盘中心为极点，环形区域里"亮度显著高于中位数"
#   的像素在角度上高度集中（集中度 R=0.72~0.90 ≈ 一个 90° 宽的扇形），且角度随转身平滑变化
#   （f136 −161° → f159 −91° → f163 −121°）。把角度画回图上肉眼核对
#   （logs/cone_verify.png）：f_00159 锥朝上、箭头朝上 → 吻合。
# ⚠️ 这仍是**原型**，只为标定服务，**尚未**并进 core/hud.py（避免过早固化）。
# ★★ 2026-09-27 22:5x 真机收紧（背后绕背实战暴露）：
#   旧环 R0=18..66 太大 → **怪贴脸时它的紫色光晕暗边 + 三格道具小部件**都落进环里，
#   一起被算进"亮像素"平均 → 锥角被拉偏、集中度掉到 0.55~0.70（贴着不可信线）。
#   实测（pngshots/aim_behind/ 6 帧）：收紧后集中度 0.55~0.70 → **0.76~0.85**，
# ★ 2026-09-28：这两个"剔除带"不再硬编码，**从 core.hud 的真彩基准色段派生**。
#   原因：原来它们写死在 (88,106)/(105,135)，那是**录制帧（IPC 红蓝互换）空间**的值，
#   而 IPC 通道已修（core/capture.py 文件头）⇒ 真彩下圆盘是金黄 H≈24、怪标记是红 H≈4。
#   派生 + 加宽（留 pad 兜光晕的暗边），基准一改这里自动跟。
def _loose_hue(hue, pad):
    rngs = hue if isinstance(hue[0], (tuple, list)) else [hue]
    return [(max(0, lo - pad), min(179, hi + pad)) for lo, hi in rngs]

_DISC_HUE = _loose_hue(hud.RADAR_DISC_BAND["hue"], 2)          # (12,36)
_THREAT_HUE = _loose_hue(hud.RADAR_THREAT_BAND["hue"], 3)      # [(0,17),(165,180)]


#   干净帧读数不动（±3°）→ 只剔了噪声、没动信号。
def cone_angle(img, radar, R0=14, R1=48, k_mad=2.5):
    """读雷达「视场锥」的朝向。返回 `(角度deg, 集中度R)` 或 None。

    角度用**图像坐标**：0=右、+90=下 —— 与 `RadarReader.bearing_deg` 同一套，
    所以「该转多少」= 怪方位 − 锥方位，可以直接相减。
    """
    radar._last_disc = None                      # 禁止用上一帧的陈旧圆盘中心
    dc = radar.disc_center(img)
    if dc is None:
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
    m &= ~(hud.hue_mask(hsv, _DISC_HUE, 100, 120) > 0)           # 剔**金黄**圆盘
    # ★ 剔**红**怪标记：基准带（S≥80/V≥200）兜不住光晕的**暗边**（半透明部分 V 更低）
    #   → 放宽到 S≥60/V≥140，再**膨胀 5px** 把光晕整圈剔掉（实据见文件头）。
    pur = hud.hue_mask(hsv, _THREAT_HUE, 60, 140)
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


class KillWatcher(threading.Thread):
    """急停监听：**END 单击** 或 **ESC 长按** → 置位。

    为什么不直接拿 ESC 单击当急停：ESC 同时是游戏里的「取消操作 / 返回」，
    用户平常关背包、关地图都会按到 → 单击当急停会**频繁误停**。
    所以 ESC 要求**按住**（>ESC_HOLD_S）才算，单击照旧给游戏用。
    END 单击即可（MuMu 不占用它）。
    """

    ESC_HOLD_S = 0.6

    def __init__(self, on_kill):
        super().__init__(daemon=True)
        self.on_kill = on_kill
        self._stop = threading.Event()
        self.u32 = ctypes.windll.user32

    def run(self):
        esc_t0 = None
        end_prev = False
        while not self._stop.is_set():
            end_down = bool(self.u32.GetAsyncKeyState(hk.VK_CODES["END"]) & 0x8000)
            if end_down and not end_prev:
                self.on_kill("END 单击")
                return
            end_prev = end_down

            esc_down = bool(self.u32.GetAsyncKeyState(0x1B) & 0x8000)   # VK_ESCAPE
            if esc_down:
                if esc_t0 is None:
                    esc_t0 = time.time()
                elif time.time() - esc_t0 >= self.ESC_HOLD_S:
                    self.on_kill("ESC 长按")
                    return
            else:
                esc_t0 = None
            time.sleep(0.02)

    def stop(self):
        self._stop.set()


class Assist:
    def __init__(self, cap, inp, dry=False, auto_l=True, auto_pick=True, pick_all=False,
                 auto_interact=True, chest_cd=CHEST_CD,
                 engage_r=ENGAGE_R, charge_r=CHARGE_R, charge_ms=CHARGE_MS, allow_charge=True,
                 pick_poll=PICKUP_POLL, pick_cd=PICKUP_CD,
                 weapon_slot=SWITCH_ITEM4, use_skill=True, skill_cd=SKILL_CD,
                 skill_r=SKILL_R,
                 sniff="auto", sniff_poll=SNIFF_POLL, hud_gate=HUD_GATE,
                 load_sniff=LOAD_SNIFF, load_poll=LOAD_POLL,
                 use_gpu=None, log=print):
        self.cap = cap
        self.inp = inp
        self.dry = dry
        self.auto_l = auto_l           # False → 只走 F7 点名那条路按 L（见 --no-auto-l）
        self.auto_pick = auto_pick     # False → 关自动拾取（见 --no-pick）
        self.pick_all = pick_all       # True → 按 H「拾取全部」；False → 按 F（见 --pick-all）
        self.engage_r = engage_r       # 接战远近闸：r > 此值 = 怪还太远，不进近身接战
        self.charge_r = max(charge_r, engage_r)   # 蓄力外圈（不能比接战阈还小）
        self.charge_ms = charge_ms     # 蓄力长按时长（★未标定）
        self.allow_charge = allow_charge   # False → 关蓄力（`--no-charge`），中距也不接战
        # 拾取节流（`--pick-poll` / `--pick-cd`，2026-09-27 用户要「检测间隔短一点」）
        self.pick_poll = pick_poll
        self.pick_cd = pick_cd
        # 结论保鲜期跟着轮询间隔走：至少 3 个轮询周期，否则轮询一变慢，结论就全被判过期
        self.pick_stale = max(PICKUP_STALE, pick_poll * 3.0)
        # 接战序列（2026-09-27 15:3x 用户指定）：切武器(4) → 武器技能(R) → 出刀
        self.weapon_slot = str(weapon_slot)   # 武器栏位（用户确认恒为第 4 栏）
        self.use_skill = use_skill            # 接战时是否按武器技能 R（`--no-skill` 可关）
        self.skill_cd = skill_cd              # ★未标定的武器技能冷却
        self.skill_r = skill_r                # ★R 的贴近闸：r ≤ 此值 才按（详见 SKILL_R 注释）
        # 嗅盒 buff 回归（`--sniff auto/off`，见 SNIFF_* 与 plan_sniff_restore）
        self.sniff = sniff                    # "auto" | "off"
        self.sniff_poll = sniff_poll
        self.slots = hud.ItemSlotReader()     # 纯 cv2，不建 OCR 引擎（构造时零开销）
        self._sniff_now = {"active": False, "slot": None, "usable": [], "depleted": [], "bars": {}}
        self._sniff_inited = False            # 首次读只入账、不报"状态变化"（免得开跑就喊一句）
        self._sniff_at = 0.0
        self._sniff_pre = {}                  # ★动手（按 4）**之前**的读数 —— 唯一"有无 buff"的证据
        self._sniff_need_restore = False      # 这一串接战把 buff 顶掉了 → 打完之后要换回来
        self._sniff_nochange = 0              # 连续"点左键却没读到黄条"次数
        self.sniff_disabled = False           # 判定"换回嗅盒"这条链没效果 → 停用（同攻击/拾取的做法）
        # 负重 → **主动**启用嗅盒（`--load-sniff auto/off`，见 LOAD_* 与 plan_load_sniff）
        self.load_sniff = load_sniff          # "auto" | "off"
        self.load_poll = load_poll
        self.loads = hud.LoadReader()         # 纯 cv2，固定屏位；构造零开销
        self._load_now = {"load": None, "red_px": 0, "yellow_px": 0}
        self._load_inited = False             # 首次读只入账、不报"状态变化"
        self._load_at = 0.0
        self._load_sniff_at = 0.0             # 上次"负重启用嗅盒"尝试时间（LOAD_SNIFF_CD 节流）
        self._load_nochange = 0               # 连续"点了左键却没读到黄条"次数（这条链的自检）
        # 接战前的一道闸：画面里没有局内 HUD（`hud.hud_present`）→ 不接战
        self.hud_gate = hud_gate              # `--no-hud-gate` 关掉
        self.last_hudwarn = 0.0               # "没有局内 HUD → 不接战"的告警节流
        if use_gpu is None:               # 不给就用 config（`--gpu` / `--no-gpu` 可现场覆盖）
            use_gpu = bool(config.OCR_USE_GPU)
        self.use_gpu = use_gpu
        self.log = log
        if self.sniff == "auto":
            try:                              # 模板读不到 = 只剩"没有条"这一条路判 0 耐久
                _ = self.slots.tpl
            except Exception as e:
                self.log("[sniff] ⚠️ 修理标记模板读不到（%s）→ 『0 耐久』只能靠"
                         "『该槽没有耐久条』判（仍然可用，只是判据少一条）" % e)
        self.radar = hud.RadarReader()
        self.cone_radar = hud.RadarReader()   # 独立一个：cone_angle 会清它的 _last_disc
        self.submit = hud.SubmitReader(use_gpu=use_gpu, log=log)
        self.pickup = hud.PickupReader(use_gpu=use_gpu, log=log)

        self.kill = threading.Event()
        self.kill_why = ""
        self.killed = False

        self.cue_f = threading.Event()
        self.cue_r = threading.Event()
        self.cue_l = threading.Event()
        self.cue_calib = threading.Event()

        self.n_actions = 0
        self.last_attack = 0.0
        self.last_attack_kind = None  # 上一刀的刀种（"light"/"charge"）→ 收招闸用，见 ATTACK_RECOVER
        self.last_l = 0.0
        self.last_skill = 0.0          # 上次按武器技能 R 的时间（`SKILL_CD` 节流用）
        self.n_skill = 0               # 本场按过几次 R（日志里标"本场首次 / 距上次 Ns"）
        self.nochange_streak = 0       # 连续"攻击后画面没变化"次数（证据式自检）
        self.attack_disabled = False   # 判定不是无鼠标模式后，停用攻击（F/R/L 照常）
        self.last_far_log = 0.0        # "怪太远不接战"告警节流
        self.last_recover_log = 0.0    # "上一刀收招中"告警节流（同上，防刷屏）
        self.last_pickup = 0.0         # 上次按拾取键的时间
        self.pick_nochange_streak = 0  # 连续"按拾取键后面板没变化"次数
        self.pick_disabled = False     # 判定拾取键无效后，停用自动拾取
        self.aim_steps = 0             # 本轮对准实际拖了几段（0 = 一段都没拖）
        self.aim_last = None           # 本轮对准最后读到的怪（判断"消失前 r=?"）
        self._last_threat_at = 0.0     # 最近一次"雷达上见怪"的时间（嗅盒回归的时机闸）
        # ── 开箱 / 开门（★ 2026-09-28 用户要求，见 CHEST_* 常量块）──────────────
        self.auto_interact = auto_interact   # False → 整条关（`--no-interact`）
        self.door = hud.DoorPromptReader()   # 门：固定屏位（主循环里直接读，~0.1ms）
        self.badge = None              # 箱子：世界锚定徽章（懒建，模板缺失 → 降级为 None）
        try:
            self.badge = hud.InteractBadgeReader(log=log)
        except Exception as e:         # 模板缺失/损坏 → 只关这条，别炸整场
            self.log("[chest] ⚠️ F 徽章模板不可用（%s）→ **停用自动开箱**"
                     "（开门/攻击/拾取照常）" % e)
        self.interact_disabled = False  # 判定按 F 无效后，停用本功能
        self.interact_nochange = 0      # 连续"按F后可交互物区域无变化"次数
        self.chest_cd = chest_cd        # 开箱两次按 F 的冷却（`--chest-cd` 可调）
        self._door_armed = True         # 门的**边沿触发**开关：按过一次 → False，提示消失再武装
        self._door_wait_log = 0.0       # "进度环在转，等着"的日志节流
        self.last_chest = 0.0           # 上次为**箱子**按 F 的时间
        self.last_door = 0.0            # 上次为**门**按 F 的时间
        self._badge_hit = None          # 后台线程给的徽章结论（dict 或 None）
        self._badge_at = 0.0            # 该结论的时间戳
        self._badge_polled = 0.0        # 后台线程的徽章匹配置流

        # ★ 所有 OCR 都放**后台线程**（2026-09-27 用户反馈「OCR 太慢」）：
        #   全屏 ~1.0s、面板 ~127ms，塞进主循环会拖垮攻击响应。
        #   主循环只负责"发帧"和"读结论"，一次都不阻塞在 OCR 上。
        self._lock = threading.Lock()
        self._latest = None            # 最新帧副本（供 OCR 线程取）
        self._published = 0.0          # 上次发帧时间（节流拷贝，别每帧 memcpy 6MB）
        self._submit_seen_at = 0.0     # 最近一次"确认是提交界面"的时间
        self._pickup_at = 0.0          # 最近一次"拾取面板 OCR 结论"的时间
        self._pickup_keys = []         # 该结论命中的关键词
        self._submit_polled = 0.0      # 后台线程自己的两个节流
        self._pickup_polled = 0.0
        self._idle_sec = 0.0           # 主循环算出的"画面静止了多少秒"，供 OCR 线程判断
        self._ocr_stop = threading.Event()
        self._ocr_thread = None

        # 静止检测
        self._prev_small = None
        self._last_change = time.time()

    # ---------- 证据 ----------
    def _save(self, tag, img):
        os.makedirs(FRAME_DIR, exist_ok=True)
        ts = time.strftime("%H%M%S")
        path = os.path.join(FRAME_DIR, f"{ts}_{self.n_actions:03d}_{tag}.jpg")
        try:
            # ⚠️ 不能用 vision.save_png：它**写死 PNG 编码**，塞进 .jpg 名会文不对题。
            ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])
            if ok:
                enc.tofile(path)
        except Exception as e:                   # 存证失败不该拖垮主流程
            self.log(f"[assist] 存帧失败 {tag}: {e}")

    def _do(self, what, slug, img, fn, *a, evidenced=True, **kw):
        """**唯一的动作出口**：先存 before、动作、再存 after。

        返回 `(sent, afters)`：`sent` = 是否真的发出了输入；`afters` = 动作后的证据帧列表。
        （`afters` 会被 `_check_hit` 用来判断"这一刀到底有没有生效"。）
        `slug` = 文件名用的 ASCII 短标签（中文/度号/括号不能进文件名）。

        `evidenced=False` = **不存前后帧**，只发输入 + 记日志 + 计数。
        用于「切武器 / 按技能」这类**不需要画面证据**的过渡动作 ——
        证据帧抓取本身要 ~0.3s（`AROUND_N` 帧各 sleep 0.05s + grab 开销），
        接战里这两步白等不起（原话："怪物距离一逼近就用"）。
        """
        if self.dry:
            self.log(f"[assist·dry] 想执行: {what}")
            return False, []
        if evidenced:
            self._save(f"before_{slug}", img)
        fn(*a, **kw)
        self.n_actions += 1
        self.log(f"[assist] 执行 #{self.n_actions}: {what}  (t={time.strftime('%H:%M:%S')})")
        if not evidenced:
            return True, []
        afters = []
        for i in range(AROUND_N):
            f = self.cap.grab()
            if f is not None:
                afters.append(f.copy())
                if i == 0:
                    self._save(f"after_{slug}", f.copy())
                time.sleep(0.05)
        return True, afters

    # ---------- 提神嗅盒（buff 回归） ----------
    def _hud_ok(self, img, now, what="接战"):
        """接战 / 嗅盒恢复**之前**的一道闸：**画面里有没有局内 HUD**（判据见 `hud.hud_present`）。

        为什么必须卡：2026-09-27 17:5x 实测 `RadarReader` 在**安卓桌面**上也报
        `found=True, r=10.6`，且 `ItemSlotReader` 在大厅把底部导航图标误读成
        「槽2 黄条(45px) / alt 黄条(38px)」→ 两个读取器在非局内都会给**假结论**。
        没有这道闸，主循环会在别的界面上按 4、点 `ATTACK_PT=(960,500)`，
        嗅盒恢复也会在那上面盲点 —— 都是**盲点坐标**（铁律禁止）。

        `None`（读不到基准）**不拦** —— 别把"读不到"当成"不在局内"，那会静默废掉接战。
        `--no-hud-gate` 可整条关掉（只在你想在非局内画面上试动作时用）。
        """
        if not self.hud_gate:
            return True
        hp = hud.hud_present(img)
        if hp is not False:
            return True
        if now - self.last_hudwarn > FAR_LOG_SEC:
            self.last_hudwarn = now
            self.log(f"[assist] ⚠️ 画面里没有局内 HUD → 判定不在对局内，**不{what}**"
                     f"（否则会在别的界面上盲点 {ATTACK_PT}）；`--no-hud-gate` 可关")
        return False

    def _read_sniff(self, img, now=None, force=False):
        """读底部 1/2/3 槽的嗅盒状态（**纯 cv2，不碰 OCR**；单次实测 1.9ms）。

        返回 `{"active", "slot", "usable", "depleted", "bars"}`
            active    有没有嗅盒**正开着**（黄条）—— 这就是"buff 在不在"
            slot      开着的那个槽（复读校验 + "换回哪一个"都用它）
            usable    有条、且没带修理标记的槽 → **能用的嗅盒**；空 = 三个全耗尽
            depleted  没有条 / 带修理标记的槽（0 耐久）

        节流：`sniff_poll`（默认 0.6s）；要"当场下结论"的地方传 `force=True`。
        状态**变化**时打一行日志（这行就是"buff 什么时候掉的 / 什么时候回来的"的证据）。
        """
        now = time.time() if now is None else now
        if not force and (now - self._sniff_at) < self.sniff_poll:
            return self._sniff_now
        try:
            st = self.slots.read(img)
        except Exception as e:
            if self.log:
                self.log("[sniff] 读道具槽失败: %s" % e)
            return self._sniff_now
        bars, badges = st["bars"], st["badges"]
        depleted = [s for s in hud.SNIFF_SLOTS
                    if (s in badges) or bars[s]["state"] == "none"]
        usable = [s for s in hud.SNIFF_SLOTS if s not in depleted]
        active = next((s for s in hud.SNIFF_SLOTS if bars[s]["state"] == "active"), None)
        prev = self._sniff_now
        cur = {"active": bool(active), "slot": active,
               "usable": usable, "depleted": depleted, "bars": bars}
        self._sniff_now = cur
        self._sniff_at = now
        if self._sniff_inited and bool(prev.get("active")) != cur["active"]:
            tail = ("启用中（槽 %s 黄条）" % active if active
                    else ("有条未启用，可用槽 %s" % usable if usable
                          else "**三个嗅盒全耗尽**"))
            self.log("[sniff] ★ 状态变化：buff %s → %s ｜ %s"
                     % ("在" if prev.get("active") else "没了",
                        "在" if cur["active"] else "没了", tail))
        elif not self._sniff_inited:
            # 第一次读到就报一行基线 —— 否则"日志里一次 sniff 都没有"分不清是
            # "没变化"还是"根本没读"，这种"看不出跑没跑"是最难查的（本项目吃过的亏）
            self.log("[sniff] 基线读数：%s｜可用槽 %s｜0 耐久槽 %s"
                     % (("槽 %s **启用中**（黄条）" % active if active else "没有嗅盒开着"),
                        usable or "无", depleted or "无"))
        self._sniff_inited = True
        return cur

    def _read_load(self, img, now=None, force=False):
        """读角色旁的**负重剪影**（纯 cv2、固定屏位 ≈(979,750)；**不碰 OCR**）。

        返回 `hud.LoadReader.read()` 的字典：
            `{"load": "heavy"/"medium"/"light"/None, "red_px", "yellow_px"}`
            红 = **严重负重**｜黄 = **中等负重**｜无红黄 = **轻负重（默认档）**
            （用户 2026-09-27 给的判据；理由 = 负重越大体力条消耗越快、移速越慢）

        节流 `load_poll`（默认同嗅盒 0.6s）；**首次 / 状态变化**各打一行日志 ——
        这行就是"负重什么时候变的"的证据（同 `_read_sniff` 的做法）。
        """
        now = time.time() if now is None else now
        if not force and (now - self._load_at) < self.load_poll:
            return self._load_now
        try:
            cur = self.loads.read(img)
        except Exception as e:
            if self.log:
                self.log("[load] 读负重剪影失败: %s" % e)
            return self._load_now
        prev = self._load_now
        self._load_now = cur
        self._load_at = now
        zh = {"heavy": "**严重负重**（红）", "medium": "**中等负重**（黄）",
              "light": "轻负重（无红黄·默认）"}
        tail = "红 %d px / 黄 %d px" % (cur["red_px"], cur["yellow_px"])
        if not self._load_inited:
            self.log("[load] 基线读数：%s｜%s（门槛 %d px）"
                     % (zh.get(cur["load"], "**读不到**"), tail, self.loads.min_px))
        elif prev.get("load") != cur["load"]:
            self.log("[load] ★ 负重变化：%s → %s｜%s"
                     % (zh.get(prev.get("load"), "读不到"),
                        zh.get(cur["load"], "读不到"), tail))
        self._load_inited = True
        return cur

    def _restore_sniff(self):
        """打完怪 → 把嗅盒换回手持并**重新启用**（用户 2026-09-27 指定）。

        为什么必须"打完"：怪在旁边时手持嗅盒点左键**不攻击**（是 toggle）→ 等于把自己挂上去。
        所以调用时机由 `tick()` 卡死（雷达上没怪 ≥ `SNIFF_PEACE_SEC`）。

        ★ **绝不盲按**：点左键是 toggle，盲按会把"已经开着"的嗅盒**关掉**。
        顺序 = **读 → 判 → 按 → 复读校验**；"要不要按 / 按哪个槽"在纯函数
        `plan_sniff_restore` 里（可离线单测，见 tools/selftest.py::test_sniff_plan）。
        """
        self._sniff_need_restore = False
        if self.sniff != "auto" or self.sniff_disabled:
            return False
        if self.dry:
            self.log("[sniff·dry] 想执行：把嗅盒换回手持并点左键重新启用（零输入）")
            return False
        f = self.cap.grab()
        if f is None:
            return False
        nowst = self._read_sniff(f, force=True)
        act, slot, why = plan_sniff_restore(self._sniff_pre, nowst, self.weapon_slot)
        if not act:
            self.log("[sniff] %s" % why)
            return False
        self.log("[sniff] %s" % why)

        # ① 换回手持：按嗅盒槽位键（`evidenced=False` —— 与"切武器"同理，过渡动作不存帧）
        self._do("嗅盒①换回手持(按%s)" % slot, "sniff_switch_%s" % slot, f,
                 self.inp.key_tap, slot, evidenced=False)
        time.sleep(SNIFF_SETTLE)

        # ② 点左键 = toggle 启用（存前后帧作证据：这一步是唯一"改了状态"的动作）
        f2 = self.cap.grab()
        if f2 is None:                      # ⚠️ 别写成 `grab() or f` —— ndarray 的 or 会炸
            f2 = f
        self._do("嗅盒②点左键启用(buff 回归·槽%s)" % slot, "sniff_toggle", f2,
                 self.inp.tap, ATTACK_PT[0], ATTACK_PT[1], hold_ms=ATTACK_HOLD_MS)
        time.sleep(SNIFF_SETTLE)

        # ③ 复读校验：黄条亮才算成（没亮就**不许**再点一次 —— 那是 toggle，会来回横跳）
        f3 = self.cap.grab()
        if f3 is None:
            self.log("[sniff] ⚠️ 校验帧抓不到 → 不下结论（下一次打完后重试）")
            return False
        after = self._read_sniff(f3, force=True)
        if after["active"]:
            self.log("[sniff] ✔ 嗅盒 buff 已换回（槽%s 黄条亮）" % slot)
            self._sniff_nochange = 0
            return True
        self._sniff_nochange += 1
        self.log("[sniff] ✘ 点了左键但没读到黄条（槽%s，现在可用槽 %s）→ **不连按**"
                 "（toggle 盲按会再把它关掉）；第 %d/%d 次"
                 % (slot, after["usable"], self._sniff_nochange, SNIFF_NOCHANGE_LIMIT))
        if self._sniff_nochange >= SNIFF_NOCHANGE_LIMIT and not self.sniff_disabled:
            self.sniff_disabled = True
            self.log("[sniff] ✗ 连续 %d 次『换回嗅盒』没生效 → **停用嗅盒恢复**"
                     "（攻击/拾取/技能照常）。请用户看一眼手持物与底部 1/2/3 槽的黄条"
                     % self._sniff_nochange)
        return False

    def _enable_sniff_for_load(self):
        """负重 ≥ 中等 → **主动**换上嗅盒并点左键启用（用户 2026-09-27 指定）。

        理据（用户原话）：**负重越大体力条消耗越快、移动速度越慢** → 负重上来时用
        提神嗅盒（加速 / 免体力）抵消消耗。

        ★ 与 `_restore_sniff` 的**区别**（也是它更安全的原因）：
          · 恢复 = "打完把顶掉的 buff 换回来" → 动手前 buff 是**开着**的；
          · 这条 = "负重上来了主动开" → 动手前 buff **没开**（`plan_load_sniff` 卡死）。
          ⇒ 唯一危险方向（盲按 toggle 把**开着**的 buff 关掉）在这里**结构上不存在**。
        但纪律相同：**读 → 判 → 按 → 复读校验**，绝不盲按；没成**不连按**。

        时机 / 在不在局内**都不在这里**卡 —— 由 `tick()` 第 5.6 步统一卡（同 `_restore_sniff`）。
        """
        self._load_sniff_at = time.time()          # 无论成不成，先记一次尝试（LOAD_SNIFF_CD 节流）
        if self.load_sniff != "auto" or self.sniff != "auto" or self.sniff_disabled:
            return False
        if self.dry:
            self.log("[load·dry] 想执行：负重≥中等 → 换上嗅盒并点左键启用（零输入）")
            return False
        f = self.cap.grab()
        if f is None:
            return False
        nowst = self._read_sniff(f, force=True)    # 按之前**当场**再读一次（绝不用旧结论判 toggle）
        act, slot, why = plan_load_sniff(self._load_now, nowst, weapon_slot=self.weapon_slot)
        if not act:
            self.log("[load] %s" % why)
            return False
        self.log("[load] %s" % why)

        # ① 换上嗅盒：按槽位键（过渡动作，不存帧 —— 与"切武器"同理）
        self._do("嗅盒①按负重换上(按%s)" % slot, "load_sniff_switch_%s" % slot, f,
                 self.inp.key_tap, slot, evidenced=False)
        time.sleep(SNIFF_SETTLE)

        # ② 点左键 = toggle 启用（唯一"改了状态"的动作 → 存前后帧作证据）
        f2 = self.cap.grab()
        if f2 is None:                             # ⚠️ 别写成 `grab() or f` —— ndarray 的 or 会炸
            f2 = f
        self._do("嗅盒②点左键启用(负重触发·槽%s)" % slot, "load_sniff_toggle", f2,
                 self.inp.tap, ATTACK_PT[0], ATTACK_PT[1], hold_ms=ATTACK_HOLD_MS)
        time.sleep(SNIFF_SETTLE)

        # ③ 复读校验：黄条亮才算成（没亮**不许**再点一次 —— 那是 toggle，会来回横跳）
        f3 = self.cap.grab()
        if f3 is None:
            self.log("[load] ⚠️ 校验帧抓不到 → 不下结论（下次再试）")
            return False
        after = self._read_sniff(f3, force=True)
        if after["active"]:
            self.log("[load] ✔ 嗅盒已启用（槽%s 黄条亮）→ 抵消体力消耗" % slot)
            self._load_nochange = 0
            return True
        self._load_nochange += 1
        self.log("[load] ✘ 点了左键但没读到黄条（槽%s，现在可用槽 %s）→ **不连按**"
                 "（toggle 盲按会再把它关掉）；第 %d/%d 次"
                 % (slot, after["usable"], self._load_nochange, SNIFF_NOCHANGE_LIMIT))
        if self._load_nochange >= SNIFF_NOCHANGE_LIMIT:
            self.load_sniff = "off"
            self.log("[load] ✗ 连续 %d 次『负重启用嗅盒』没生效 → **停用这条**"
                     "（攻击/拾取/技能/『打完换回』照常）。请用户看一眼手持物与底部 "
                     "1/2/3 槽的黄条" % self._load_nochange)
        return False

    def _recover_left(self, now):
        """上一刀的**收招剩余秒数**（★ 用户 23:0x：挥武器有僵直，收招期拖拽会被吞）。

        `last_attack_kind` 为 None（本场还没砍过）→ 恒 0（不拦）。
        """
        return ATTACK_RECOVER.get(self.last_attack_kind, 0.0) - (now - self.last_attack)

    def _engage(self, img, threat, charge, why, r):
        """接战**总入口**：先给手持物拍快照，再跑接战序列（序列本体在 `_engage_seq`）。

        为什么快照必须在这里、且必须**在按 4 之前**：第 ① 步就是切武器，而用户确认
        「切武器会把嗅盒 buff 顶掉」→ 一旦按下去，"本来有没有 buff"就再也看不出来了。
        恢复动作**不在这里**做 —— 见 `_restore_sniff`（要等雷达上的怪消失 ≥`SNIFF_PEACE_SEC`）。
        """
        if self.sniff == "auto" and not self.sniff_disabled:
            pre = self._read_sniff(img, force=True)
            if not self._sniff_need_restore:
                # 只记"这一串接战**最开始**"的状态；后续每个 tick 再进来不覆盖它
                self._sniff_pre = pre
                self._sniff_need_restore = bool(pre["active"])
                if pre["active"]:
                    self.log("[sniff] 动手前嗅盒是**开着**的（槽%s）→ 打完要把 buff 换回来"
                             % pre["slot"])
        return self._engage_seq(img, threat, charge, why, r)

    def _engage_seq(self, img, threat, charge, why, r):
        """**接战序列（用户 2026-09-27 15:3x 指定，优先级最高）**：

            ① 切武器(按 4) → ② 转身瞄准 → ③ 武器技能(按 R) → ④ 轻刀 / 蓄力

        ⚠️ 调用入口是 `_engage()`（它负责在按 4 **之前**给嗅盒状态拍快照，见那里）。
        顺序理由：
        ① 为什么**无条件**按 4、而且必须排在**最前**：
           · 用户确认「123 是提神嗅盒、**4 是武器**」且**每局固定** ⇒ 按 4 恒等于
             "手持武器"，**幂等、安全** → 不需要先做视觉识别"当前手持是不是武器"。
           · ⚠️ 手持**提神嗅盒**时点左键 = **启用/取消嗅盒**，不是攻击 →
             不先切武器，这一刀会变成"把嗅盒关了"（用户原话："没切换到武器就遭了"）。
           · 用户还确认：**切武器会把嗅盒 buff 顶掉**（加速/免体力消失）→ 接战结束后
             要重新启用嗅盒（后续功能，见 STATE.md 下一步）。
        ② 瞄准放在切武器之后：用户要"**立马**切换"，且武器越早到手越安全。
        ③ 为什么按 R：用户「遇到怪按 R 没用，**这个优先级最高**（怪物距离一逼近就用）」。
           原先 R **只**挂在 F6 热键上，接战从不按 —— 日志核实：整场 46 刀 / R 仅 1 次手动。
           ★ 2026-09-27 20:0x 加**贴近闸**：r ≤ SKILL_R 才按（远距按 = 对空气放格挡）。
        ④ 出刀沿用轻刀/蓄力两档，并**保留证据帧**（`_check_hit` 靠它兜底）。

        返回 True = 这一轮接战已处理（调用方直接进下一个 tick）。
        """
        # ① 切武器 —— `evidenced=False`：不存前后帧（省 ~0.3s，接战里白等不起）
        self._do(f"接战①切武器(按{self.weapon_slot})", "engage_weapon", img,
                 self.inp.key_tap, self.weapon_slot, evidenced=False)
        time.sleep(SWITCH_SETTLE)

        # ② 转身瞄准（怪出现 → 转向它 → 对准了再出刀）
        status, img = self.aim_at_threat(img)
        if status == "stuck":
            # ★★ 拖拽被游戏吞了（受击硬直/动作锁）→ **不出刀**：背对怪空砍毫无意义，
            #    还会喂给行为签名一个"永远砍空"的记录。下一轮 tick 会再试。
            return True
        if status == "lost" and self.aim_steps == 0:
            # 一段都没拖怪就没了 → 这轮**确实不该出刀**（雷达抖动 / 它刚死）。
            # ⚠️ 诚实说明：这时武器**已经切了**，嗅盒 buff 已丢（用户确认切武器会顶掉 buff）。
            #    极少数误报的代价，可接受。
            self.log("[assist] 雷达怪在**动手之前**就消失了 → 这轮不出刀"
                     "（radar 抖动，或它已经死了；武器已切，这一刀未发）")
            return True
        if status == "lost":
            # ★ 已经转身追过去了才消失 = 多半贴到身上 → 照砍（旧版就是漏在这里）
            lr = (self.aim_last or {}).get("radius", r)
            lr_s = "—" if lr is None else format(lr, ".0f")
            self.log(f"[assist] 怪在转向途中从雷达消失（消失前 r={lr_s}）"
                     f"——已转身 {self.aim_steps} 段，多半是它贴到身上了 → **照砍这一刀**")

        # ③ 武器技能 R（节流 **+ 贴近闸**；CD 未标定 → 每次把"距上次多久"写进日志当标定数据）
        #    ★ 2026-09-27 20:0x 用户真机反馈：「R 开得太早了」→ 只在怪**贴近**时按
        #      （`r ≤ SKILL_R`，见 SKILL_R 注释）。远距按 R = 对空气放格挡、白吃 CD。
        #      读不到 r（None）→ 也**不按**（宁可少放一次，不赌方位）。
        #      被闸挡住时把原因写进 `skill_note` → 会附在下面第④步的出刀日志里，方便对照实距。
        skill_note = ""
        if self.use_skill:
            since = time.time() - self.last_skill
            if r is None or r > self.skill_r:
                r_s = "—" if r is None else format(r, ".0f")
                skill_note = f"·R等怪贴近(r={r_s}> {self.skill_r:.0f})"
            elif since >= self.skill_cd:
                tag = "本场首次" if self.n_skill == 0 else f"距上次R {since:.0f}s"
                self._do(f"接战③武器技能(按R·{tag}·r={r:.0f})", "engage_skill", img,
                         self.inp.key_tap, SKILL_KEY, evidenced=False)
                self.last_skill = time.time()
                self.n_skill += 1
                time.sleep(SKILL_SETTLE)
            else:
                skill_note = f"·R在CD({since:.0f}s<{self.skill_cd:.0f}s)"

        # ④ 出刀（带证据帧 → `_check_hit` 能判"这一刀到底有没有生效"）。
        #    ★ 出刀条件见下面新闸（用户 23:0x：确认方位再攻击）——旧版
        #      "aligned/unreliable/timeout 都出刀"已废：unreliable/timeout = 方位没确认。
        # ④ 出刀 —— ★★ 用户 2026-09-27 23:0x：**每次攻击前确认方位**（挥刀有僵直，
        #    盲砍 = 背对怪挥空，既打不中又喂行为签名）。只在这些情况出刀：
        #      · aligned             已对准（|Δ|≤12°）→ 砍
        #      · lost 且**已转身**    怪贴到身上雷达才消失 → 照砍（正是补刀时机，沿用旧规则）
        #      · timeout/unreliable → **不出刀**：方位没确认，下一轮 tick 再试。
        #        （旧版这两种也砍——用户 23:0x 明确改为「确认方位再进行攻击」）
        if status not in ("aligned", "lost"):
            self.log(f"[assist] 方位未确认（aim={status}）→ 本轮**不出刀**（先确认方位再攻击）")
            return True
        th = self.radar.detect_threat(img) or threat
        r2 = th.get("radius", r)
        b2 = th.get("bearing_deg")
        b_s = f" bearing={b2:.0f}°" if b2 is not None else ""
        r_s = f" r={'—' if r2 is None else format(r2, '.0f')}"
        mode = f"蓄力{self.charge_ms}ms" if charge else "轻刀"
        self.last_attack = time.time()
        self.last_attack_kind = "charge" if charge else "light"   # 收招闸按刀种计时
        _, afters = self._do(
            f"接战④攻击(雷达怪{b_s}{r_s}·{status}·{why}·{mode}{skill_note})",
            "attack_charge" if charge else "attack", img, self.inp.tap,
            ATTACK_PT[0], ATTACK_PT[1],
            hold_ms=self.charge_ms if charge else ATTACK_HOLD_MS)
        self._check_hit(img, afters)
        return True

    def _check_hit(self, before, afters):
        """证据式自检：这一刀画面上到底有没有变化？

        为什么不用启动探测（见文件头教训）：探测要求"静止场景 + 点击有动画"，
        而启动时人多半在大厅 —— 两个条件都不满足，必然误判。
        改成**在真正的挥刀之后当场比对前后帧**，这比任何前置探测都诚实：
        连续 `ATTACK_NOCHANGE_LIMIT` 次画面纹丝不动 → 停用攻击（保留 F/R/L）。
        """
        if not afters:
            return
        bg = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY).astype("int16")
        d = max(float(np.abs(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype("int16") - bg).mean())
                for a in afters)
        if d < ATTACK_MIN_DIFF:
            self.nochange_streak += 1
            self.log(f"[assist] ⚠️ 第{self.nochange_streak}次「挥刀后画面无变化」"
                     f"（差 {d:.2f} < {ATTACK_MIN_DIFF}）")
            if self.nochange_streak >= ATTACK_NOCHANGE_LIMIT and not self.attack_disabled:
                self.attack_disabled = True
                self.log(f"[assist] ✗ 连续 {self.nochange_streak} 次攻击画面纹丝不动 → **停用攻击**"
                         f"（F/R/L 照常）。极可能不是无鼠标模式：到 MuMu 窗口动一下鼠标、"
                         f"按 `/~ 切回无鼠标模式，再重开本工具。")
        else:
            if self.nochange_streak:
                self.log(f"[assist] ✔ 攻击已生效（画面差 {d:.2f}），恢复正常")
            self.nochange_streak = 0

    def _calibrate_turn(self, img, dx=CALIB_DX):
        """★ 转向标定：一次按键量出「拖多少像素 = 转多少度」和「拖哪边 = 往哪转」。

        做法：读锥角 → 右拖 dx → 读锥角 → 左拖 dx 回位 → 读锥角。
        · 三次角度几乎不变  → **触摸拖拽根本转不了视角**（无鼠标模式下 触摸→鼠标 不覆盖"移动"），方案得换。
        · A1 与 A0 有差      → 差就是"右拖 dx 像素"的转角 → 得方向 + 增益。
        要求：**站定别动、手离开鼠标**（鼠标一动锥角就变，读数作废）。
        """
        def read(im):
            if im is None:
                return None, None
            r = cone_angle(im, self.cone_radar)
            return r if r else (None, None)

        if self.dry:
            self.log("[calib·dry] 想执行转向标定（零输入）")
            return

        a0, R0 = read(img)
        if a0 is None:
            self.log("[calib] 读不到视场锥（不在对局内 / 雷达被挡）→ 放弃本次标定")
            return
        ax, ay = TURN_ANCHOR
        self._save("calib_a0", img)
        self.log(f"[calib] 起始锥角 {a0:+.1f}° (R={R0:.2f})｜右拖 {dx}px …")

        self.inp.drag((ax, ay), (ax + dx, ay), total_ms=300, human=False)
        time.sleep(0.40)
        f1 = self.cap.grab()
        if f1 is not None:
            self._save("calib_a1", f1)
        a1, R1 = read(f1)
        s1 = "None" if a1 is None else f"{a1:+.1f}°"
        self.log(f"[calib] 右拖后锥角 {s1} (R={R1 if R1 is None else round(R1, 2)})")

        self.inp.drag((ax + dx, ay), (ax, ay), total_ms=300, human=False)
        time.sleep(0.40)
        a2, R2 = read(self.cap.grab())
        s2 = "None" if a2 is None else f"{a2:+.1f}°"
        self.log(f"[calib] 左拖回位后锥角 {s2} (R={R2 if R2 is None else round(R2, 2)})")

        if None not in (a0, a1):
            d = ((a1 - a0 + 180) % 360) - 180
            self.log(f"[calib] ★右拖 {dx}px ⇒ 视角转了 {d:+.1f}°（{'向右/顺时针' if d > 0 else '向左/逆时针'}）"
                     f"｜增益 ≈ {abs(d) / dx:.3f} °/px ⇒ 转 1° 约需 {dx / max(abs(d), 1e-6):.0f}px")
            if abs(d) < 3.0:
                self.log("[calib] ⚠️ 转角几乎为 0 → **触摸拖拽很可能转不了视角**，"
                         "需要改走别的通道（例如宿主层注入鼠标）")
        else:
            self.log("[calib] ⚠️ 中间帧读不到锥角，本次只拿到起始值")
        self.n_actions += 1

    # ---------- 自动瞄准（怪出现 → 先转身对准 → 再砍） ----------
    def aim_at_threat(self, img):
        """闭环把**视角锥**转到**怪方位**上。返回 `(状态, 最新帧)`。

        状态 ∈ {aligned, unreliable, timeout, lost, stuck, dry}：
            aligned    |Δ| ≤ AIM_TOL_DEG → 已对准，可以砍
            unreliable 锥集中度 R < AIM_MIN_R → 朝向读数不可信（实测怪贴脸那帧掉到 0.47）
            timeout    转了 AIM_MAX_STEPS 段仍未收敛 → 增益模型可能不准
            lost       ★怪从雷达上消失了（或读不到锥/取帧失败）。**注意：这不是"别砍"** ——
                       怪在"已转身追过去"之后消失，多半是**贴到身上/进入战斗**，
                       正是该补刀的时刻。调用方用 `self.aim_steps` / `self.aim_last`
                       来判断该不该照砍（2026-09-27 修的 bug，见 tick 第 5 步注释）。
            stuck      ★★**拖拽被游戏吞了**（连续 2 次拖完锥角没动）→ **本轮不出刀**。
                       背对怪空砍毫无意义，还会教坏行为签名。调用方见 `_engage_seq`。
            dry        自检模式，零输入

        为什么闭环：`AIM_GAIN` 只有**一次**标定样本（0.092 °/px），线性未复核；
        开环一次算准是赌博，闭环每步重读锥角再修正 —— 增益偏 20% 也能收敛。
        Δ = 怪方位 − 锥方位（雷达固定北向，两者同坐标系，直接相减）。
        """
        if self.dry:
            self.log("[aim·dry] 想执行自动转向对准（零输入）")
            return "dry", img

        self.aim_steps = 0            # 本轮拖了几段（调用方要用它判断"是不是已经转过身了"）
        self.aim_last = None          # 本轮最后读到的怪（用于"消失前 r=?"）
        ax, ay = TURN_ANCHOR
        prev_cone = None              # 上一步**拖拽前**的锥角（算"这一拖到底动没动"用）
        expect = None                 # 上一步预期锥角该转多少度（拖了 d°）
        swallowed = 0                 # 连续"拖了没动"计数
        for i in range(AIM_MAX_STEPS):
            th = self.radar.detect_threat(img)
            if not th or th.get("bearing_deg") is None:
                lr = (self.aim_last or {}).get("radius")
                self.log(f"[aim] ⚠️ 第{i + 1}步前雷达上的怪**不见了**"
                         f"（消失前 r={'—' if lr is None else format(lr, '.0f')}"
                         f"，本轮已拖 {self.aim_steps} 段）→ 交回主循环判断是否照砍")
                return "lost", img
            self.aim_last = th
            bearing, radius = th["bearing_deg"], th.get("radius")
            r_s = f" r={radius:.0f}" if radius is not None else ""
            c = cone_angle(img, self.cone_radar)
            if not c:
                self.log("[aim] 读不到视场锥（雷达被挡/不在对局）→ 这轮不转向")
                return "lost", img
            cone, R = c
            # ★★ 拖拽生效检查：上一步拖了 expect°，这一步锥角只动了 <AIM_SWALLOW_MIN_DEG
            #     → 这一拖被游戏吞了（受击硬直/动作锁）。连续 2 次 → 放弃本轮（`stuck`）。
            if prev_cone is not None and expect is not None and abs(expect) >= AIM_SWALLOW_MIN_DEG:
                moved = abs(wrap180(cone - prev_cone))
                if moved < AIM_SWALLOW_MIN_DEG:
                    swallowed += 1
                    self.log(f"[aim] ⚠️ 第{i}步拖拽**疑似被吞**：预期锥动 {expect:+.0f}°，"
                             f"实际只动 {moved:.0f}°（{swallowed}/{AIM_SWALLOW_LIMIT}）"
                             f"—— 多半是受击硬直/动作锁在吞相机输入")
                    if swallowed >= AIM_SWALLOW_LIMIT:
                        self.log(f"[aim] ✘ 连续 {swallowed} 次拖拽没生效 → **放弃本轮对准，不出刀**"
                                 f"（背对怪空砍毫无意义；下一轮 tick 再试）")
                        return "stuck", img
                else:
                    swallowed = 0
            prev_cone, expect = cone, None          # 先记"拖拽前锥角"，下面拖完补 expect
            d = wrap180(bearing - cone)
            if R < AIM_MIN_R:
                self.log(f"[aim] 锥集中度 R={R:.2f} < {AIM_MIN_R} → 朝向读数不可信，"
                         f"放弃本轮对准（怪 {bearing:+.0f}°{r_s}）")
                return "unreliable", img
            if abs(d) <= AIM_TOL_DEG:
                self.log(f"[aim] ✔ 已对准：怪 {bearing:+.0f}° ｜ 锥 {cone:+.0f}° ｜ "
                         f"Δ={d:+.1f}° ≤ {AIM_TOL_DEG}°")
                return "aligned", img
            dx = int(round(d / AIM_GAIN))                    # 右拖 dx>0 ⇒ 视角顺时针(+) ⇒ Δ>0 就右拖
            dx = max(-AIM_CHUNK, min(AIM_CHUNK, dx))
            if dx == 0:
                dx = 1 if d > 0 else -1
            expect = dx * AIM_GAIN                 # 这一拖**预期**锥角该转多少度（吞没检查用）
            self.log(f"[aim] 第{i + 1}步：怪 {bearing:+.0f}° 锥 {cone:+.0f}°{r_s} → "
                     f"Δ={d:+.1f}° ⇒ 拖 {dx:+d}px（R={R:.2f}）")
            self._do(f"转向对准 Δ={d:+.0f}° 拖{dx:+d}px", "aim", img,
                     self.inp.drag, (ax, ay), (ax + dx, ay),
                     total_ms=min(450, 150 + abs(dx)), human=False)
            self.aim_steps += 1
            time.sleep(AIM_SETTLE)
            f = self.cap.grab()
            if f is None:
                self.log("[aim] ⚠️ 取帧失败 → 结束本轮对准")
                return "lost", img
            img = f.copy()
        return "timeout", img

    # ---------- 自动拾取（「可拾取」面板弹出 → 按 F/H） ----------
    @staticmethod
    def _roi_diff(before, afters, roi):
        """`roi` 区域内 before 与各 after 的灰度平均差（取最大）。"""
        if not afters:
            return 0.0
        x1, y1, x2, y2 = roi
        b = cv2.cvtColor(before[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype("int16")
        return max(float(np.abs(
            cv2.cvtColor(a[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype("int16") - b).mean())
            for a in afters)

    def try_pickup(self, img, now):
        """检出「可拾取」面板 → 按 `F`（`--pick-all` 则按 `H`）。返回是否发出了动作。

        ⚠️ 本函数**不再自己调 OCR**：面板结论由后台 OCR 线程写在 `self._pickup_keys`
        / `self._pickup_at` 上（2026-09-27 改，见 `_ocr_loop`）。

        证据式自检（同 `_check_hit` 的思路）：按完立刻比对**面板 ROI** 的前后帧；
        面板区域纹丝不动 ⇒ 这一下没生效（`F` 可能不是拾取键 / 面板得用鼠标点）；
        连续 `PICKUP_NOCHANGE_LIMIT` 次 ⇒ 停用自动拾取并告警。
        """
        if self.pick_disabled:
            return False
        if now - self.last_pickup < self.pick_cd:
            return False
        # 刚确认过提交界面 → 别按 F（怕把物品提交出去）。
        # ⚠️ 诚实说明：`_submit_seen_at` 只由**后台 OCR 线程**写，而该线程只在
        #   `auto_l=True` 且画面静止时才查提交界面 → 挂 `--no-auto-l` 时这道闸**实际不生效**
        #   （退化为"无提交界面知识"）。之所以仍留着：① 开 auto_l 时它是真的；
        #   ② 残余风险本来就低 —— 提交界面上不会弹「可拾取」面板（3957 帧 0 误报）。
        if (now - self._submit_seen_at) <= 5.0:
            return False
        # ★ 结论由**后台 OCR 线程**给，主循环不再自己调 OCR。
        #   （2026-09-27：用户反馈"OCR 太慢"—— 原来这里每 1.5s 在主循环里阻塞 379ms，
        #    占掉约 25% 的循环时间，直接拖慢攻击反应。现在整个 OCR 都搬出主循环。）
        if now - self._pickup_at > self.pick_stale:
            return False           # 结论太旧 → 当"没有面板"，别拿过期信息按键
        if not self._pickup_keys:
            return False
        keys = list(self._pickup_keys)
        key = "h" if self.pick_all else "f"
        sent, afters = self._do(f"按{key.upper()}(拾取·面板={keys})",
                                f"key{key.upper()}_pick", img, self.inp.key_tap, key)
        if not sent:                 # dry 模式：只打印，不算生效
            return False
        self.last_pickup = now
        d = self._roi_diff(img, afters, self.pickup.cfg["roi"])
        if d < PICKUP_MIN_DIFF:
            self.pick_nochange_streak += 1
            self.log(f"[assist] ⚠️ 第{self.pick_nochange_streak}次「按{key.upper()}后面板无变化」"
                     f"（差 {d:.2f} < {PICKUP_MIN_DIFF}）")
            if self.pick_nochange_streak >= PICKUP_NOCHANGE_LIMIT and not self.pick_disabled:
                self.pick_disabled = True
                self.log(f"[assist] ✗ 连续 {self.pick_nochange_streak} 次拾取键无效果 → **停用自动拾取**"
                         f"（攻击/F/R/L 照常）。面板可能需要鼠标点击，或该键不是拾取键。")
        else:
            if self.pick_nochange_streak:
                self.log(f"[assist] ✔ 拾取已生效（面板差 {d:.2f}），恢复正常")
            self.pick_nochange_streak = 0
        return True

    # ---------- 自动开箱 / 开门（可交互物 → 按 F） ----------
    def _interact_roi(self, center, img):
        """以 `center` 为中心的方形 ROI（绝对像素，占比 = `INTERACT_R` × 画面短边）。"""
        h, w = img.shape[:2]
        r = max(8, int(INTERACT_R * min(h, w)))
        cx, cy = int(center[0]), int(center[1])
        return (max(0, cx - r), max(0, cy - r), min(w, cx + r), min(h, cy + r))

    def _interact_do(self, img, now, what, center, label, slug):
        """按 F + 证据式自检（比 `center` 周围前后帧；纹丝不动 → 判"这一下没生效"）。"""
        sent, afters = self._do(label, slug, img, self.inp.key_tap, "f")
        if not sent:
            return False
        if what == "门":
            self.last_door = now
        else:
            self.last_chest = now
        self.last_pickup = now      # ★ F 与拾取共用键 → 按完刷新，避免同一瞬间连按两下
        d = self._roi_diff(img, afters, self._interact_roi(center, img))
        if d < CHEST_MIN_DIFF:
            self.interact_nochange += 1
            self.log(f"[{slug}] ⚠️ 第{self.interact_nochange}次「按F后{what}区域无变化」"
                     f"（差 {d:.2f} < {CHEST_MIN_DIFF}）")
            if (self.interact_nochange >= CHEST_NOCHANGE_LIMIT
                    and not self.interact_disabled):
                self.interact_disabled = True
                self.log(f"[{slug}] ✗ 连续 {self.interact_nochange} 次按 F 无反应 → "
                         f"**停用自动开箱/开门**（攻击/拾取/嗅盒照常）。"
                         f"若用户看到 F 其实有效，报我改判据（`--no-interact` 也可手动关）")
        else:
            if self.interact_nochange:
                self.log(f"[{slug}] ✔ 按 F 已见效（{what}区域差 {d:.2f}），恢复正常")
            self.interact_nochange = 0
        return True

    def try_interact(self, img, now):
        """可交互物（**门** / **箱子**）→ 按 F。返回是否发出了动作。

        两组判据（都标定自用户给的 F9 无损样本）：
          · **门** `hud.DoorPromptReader`：**固定屏位**「图标 + 环」——主循环直接读
            （~0.3ms）。★ 2026-09-28 用户点破**门有两类、机制不同**：
              - `kind="gate"` **大门/等待房间门** → 环要**转完整一圈**（进度条）→ 按 F 后**必须等**；
              - `kind="indoor"` **室内门** → 无转圈进度，只有"推开门"小动画 → 按**一次**即可。
          · **箱子** `hud.InteractBadgeReader`：**世界锚定**「F 徽章」—— 结论由**后台线程**
            给（21.4ms/次），主循环只读 `self._badge_hit`（`CHEST_STALE` 拒过期结论）。

        ★★ 触发方式**故意不同**（这是本函数最容易改错的地方）：
          · **门 = 边沿触发**：按一次 → 不再按，直到提示消失。理由：门的提示按完后**照留**
            （室内门开门后图标还在，实拍 s06）→ 电平触发会把门反复开/关。
          · **箱子 = 电平触发**：徽章还在就按（`CHEST_CD` 节流）。理由：开箱要靠
            **连续点按**推进度（实拍 s19「按下F进度还是0」→ s20「连续点按开箱中」）。

        ★ 调用位置在 tick 第 6.5 步 —— **接战之后**：雷达见怪时第 5 步已经 return 走了，
          所以"边打架边开箱"不会发生（这是白拿的护身符，别随手挪到第 5 步前面）。
        """
        if self.interact_disabled or not self.auto_interact:
            return False
        if (now - self._submit_seen_at) <= 5.0:   # 提交界面别按 F（怕把物品交出去）
            return False

        # ① 门（固定屏位、最便宜 → 先看；**门提示在就完全不碰箱子**，见下）
        dr = self.door.read(img)
        kind, zh = dr["kind"], DOOR_KIND_ZH.get(dr["kind"])
        if not dr["present"]:
            self._door_armed = True      # 提示消失 → 重新武装（见下面的"边沿触发"说明）
        elif dr["active"]:
            # 环在转 = **大门/等待房间门**正在走进度（用户 2026-09-28 点破：这种要等它转完）
            # → 绝不重复按 F：会把进度打断/重来。
            if now - self._door_wait_log > FAR_LOG_SEC:
                self._door_wait_log = now
                self.log(f"[door] 交互进度环在转（{zh or '类型未识别'}）→ 等着，不重复按 F")
        elif kind == "indoor_opened":
            # ★★ **已开的室内门：一个字都不按**（用户 2026-09-28 点名）。
            #   真机实据：10:37:02 按一次(未开图标) 把门推开 → 10:37:03 又按(已开图标)
            #   把门**又关上了**。两态字形不同，用 `kind` 分清就不会再犯。
            if now - self._door_wait_log > FAR_LOG_SEC:
                self._door_wait_log = now
                self.log(f"[door] 门是**已开**状态（字形{dr['kind_score']:.2f}）→ 不按 F"
                         f"（按了会把门又关上）")
        elif kind not in hud.DOOR_PRESSABLE:
            # 字形没认出来 → 保守不动（宁可少开一次门，也别把门关上）
            if now - self._door_wait_log > FAR_LOG_SEC:
                self._door_wait_log = now
                self.log(f"[door] 门提示在但**字形没认出来**（字形{dr['kind_score']:.2f}）"
                         f"→ 保守不按；若用户看到这是可开的门，报我补模板")
        elif self._door_armed and now - self.last_door >= DOOR_CD:
            # ★★ **边沿触发**（不是"有提示就按"）：门的提示按完之后**不会立刻消失**
            #    ⇒ 若按电平反复按，会把门**反复开/关**。
            #    ⇒ 按一次 → `_door_armed=False` → 直到提示消失才重新武装。
            sent = self._interact_do(
                img, now, "门", self.door.ring_c,
                f"按F(开门·{zh}·图标{dr['icon_bright']:.2f}/环{dr['ring_bright']:.2f}"
                f"/字形{dr['kind_score']:.2f})", "door")
            if sent:
                self._door_armed = False
            return sent
        if dr["present"]:
            # 门提示在（含"按过了但提示还没消失"）→ 别去碰箱子，免得这一按 F 干扰门
            return False

        # ② 箱子（世界锚定徽章；结论来自后台线程，主循环不阻塞）
        #   ⚠️⚠️ **「可拾取」面板开着时绝不当成箱子**：那面板自己右侧就有一格「F」徽章行
        #      （实据：2026-09-28 真机在 (1582,373) 按了 22 次 F —— 那是面板的 F，
        #        不是箱子；面板本身由上面的 `try_pickup` 按 F 处理）。
        if self._pickup_keys and (now - self._pickup_at) <= self.pick_stale:
            return False
        if self.badge is None or now - self._badge_at > CHEST_STALE:
            return False                # 模板不可用 / 结论过期 → 当"没有徽章"
        b = self._badge_hit
        if not b or not b.get("found") or not b.get("center"):
            return False
        if now - self.last_chest < self.chest_cd:
            return False
        # ⚠️ 箱子**保持电平触发**（有徽章就按）—— 与门相反：开箱要靠**连续点按**推进度
        #    （实拍 s19「按下F进度还是0」→ s20「连续点按开箱中」），停手就停进度。
        return self._interact_do(
            img, now, "箱子", b["center"],
            f"按F(开箱·徽章{b['score']:.2f}@{b['center'][0]:.0f},{b['center'][1]:.0f})",
            "chest")

    # ---------- OCR 后台线程（拾取面板 + 提交界面，两个都在这里跑） ----------
    def _ocr_loop(self):
        """**所有 OCR 都搬到这个线程**：主循环只发帧、只读结论，一次都不阻塞。

        策略（按"主循环此刻需不需要这个结论"排序）：
        · 画面**静止**且开了 `auto_l` → 优先查**提交界面**（全屏 ~1.0s，慢；
          可主循环这时候本来也没在动，正是该确认"能不能按 L"的时机）；
        · 其余时候 → 查**拾取面板**（局部 ~127ms，快），结论给主循环按 F/H 用。
        两个结论都带时间戳，主循环用 `PICKUP_STALE` 拒绝过期结论。

        为什么搬（2026-09-27 用户反馈"OCR 识别太慢"）：拾取面板原来是在主循环里
        同步跑的，每 1.5s 阻塞 379ms ≈ 吃掉 25% 的循环时间，直接拖慢攻击反应。
        """
        while not self._ocr_stop.is_set():
            with self._lock:
                frame = self._latest
                self._latest = None
            if frame is None:
                time.sleep(0.05)
                continue
            now = time.time()
            try:
                if (self.auto_l and self._idle_sec >= IDLE_SEC
                        and now - self._submit_polled >= SUBMIT_POLL):
                    self._submit_polled = now
                    if self.submit.read(frame)["found"]:
                        self._submit_seen_at = time.time()
                        self.log(f"[assist] 检出**提交界面** (t={time.strftime('%H:%M:%S')})")
                        continue
                if self.auto_pick and now - self._pickup_polled >= self.pick_poll:
                    self._pickup_polled = now
                    pk = self.pickup.read(frame)
                    self._pickup_keys = pk["keys"]
                    self._pickup_at = time.time()
                # ★ 箱子「F 徽章」（世界锚定，模板匹配 **21.4ms**）—— 同样只写结论，
                #   主循环读（`CHEST_STALE` 拒过期）。放这里是为了**不阻塞战斗主循环**。
                if (self.auto_interact and self.badge is not None
                        and now - self._badge_polled >= CHEST_POLL):
                    self._badge_polled = now
                    self._badge_hit = self.badge.read(frame)
                    self._badge_at = time.time()
            except Exception as e:
                self.log(f"[assist] OCR 线程异常: {e}")
                time.sleep(0.3)
            time.sleep(0.02)

    def start_ocr(self):
        self._ocr_thread = threading.Thread(target=self._ocr_loop, daemon=True)
        self._ocr_thread.start()

    # ---------- 主循环 ----------
    def tick(self, img):
        now = time.time()

        # 1) 急停
        if self.kill.is_set():
            self.log(f"[assist] ★急停：{self.kill_why}")
            return False

        # 2) 静止检测（提交界面判据要用）
        small = None
        try:
            small = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (160, 90))
        except Exception:
            pass
        if small is not None:
            if self._prev_small is not None:
                d = float(np.abs(small.astype("int16") - self._prev_small.astype("int16")).mean())
                if d > IDLE_DIFF:
                    self._last_change = now
            self._prev_small = small
        idle_sec = now - self._last_change
        self._idle_sec = idle_sec      # 后台 OCR 线程靠它决定"现在该查提交界面吗"

        # 2.5) 把帧**节流**发给后台 OCR 线程（提交界面 / 拾取面板都由它跑）。
        #      只拷一次 1080p ≈ 6MB，别每帧 memcpy（PUBLISH_SEC=0.15s ≈ 6.7fps 足够 OCR）。
        if now - self._published >= PUBLISH_SEC:
            self._published = now
            with self._lock:
                self._latest = img.copy()

        # 2.7) 嗅盒槽位（纯 cv2、1.9ms/次，**不碰 OCR**）—— 只读不按，仅状态变化打日志。
        #      动作（换回手持 + 点左键启用）在**打完之后**，见下面第 5.5 步。
        #      ⚠️ 读取 + 日志也上**同一道 HUD 闸**（2026-09-27 19:xx 补，原先只有 2.8 有）：
        #        不上闸时 `ItemSlotReader` 会在**大厅**把底部导航图标误读成
        #        「槽2 黄条(45px)」= 假 active（实据 = selftest [20]④ 的 `lb` 读数）
        #        → 日志刷出假 `[sniff] 基线读数：槽2 **启用中**`。
        #        这行假日志正好污染「打完换回嗅盒」那条链的验证证据（看的是
        #        `[sniff] ★ 状态变化：buff 在 → 没了`）→ 必须挡在局外。判据同第 2.8 步。
        #       ⚠️ 这道**读取**闸与 2.8 一样**不受 `--no-hud-gate` 影响**（那个开关只管
        #          `_hud_ok` 护着的**动作**；读取只是"别刷假日志"，没有放行的理由）。
        if (self.sniff == "auto" and not self.sniff_disabled
                and hud.hud_present(img) is not False):
            self._read_sniff(img, now)

        # 2.8) 负重剪影（纯 cv2、固定屏位 ≈(979,750)；同嗅盒一样**只读不按**）。
        #      ⚠️ 该屏位**只在局内有效** —— 大厅/桌面读到的是别的 UI。本项目吃过
        #        "非局内假结论"的亏（见 `_hud_ok` 顶部注释：RadarReader 在安卓桌面上也报
        #        found=True）→ 这里用**同一道判据** `hud.hud_present` 把"读取 + 日志"
        #        一起挡在局外，免得刷出假负重。动作在下面第 5.6 步。
        if (self.load_sniff == "auto" and self.sniff == "auto"
                and not self.sniff_disabled and hud.hud_present(img) is not False):
            self._read_load(img, now)

        # 3) cue 热键：F / R / L
        if self.cue_f.is_set():
            self.cue_f.clear()
            self._do("按F(拾取/交互)", "keyF", img, self.inp.key_tap, "f")
            return True
        if self.cue_r.is_set():
            self.cue_r.clear()
            self._do("按R(武器技能)", "keyR", img, self.inp.key_tap, "r")
            return True
        if self.cue_l.is_set():
            # 用户**点名**按 L → 无条件执行（用户是 ground truth，自己会停在提交界面）。
            # 自动那条路（下面第 4 步）才卡"必须检出提交界面"，因为它没人兜底。
            self.cue_l.clear()
            self._do("按L(揭示真相·用户点名)", "keyL_cue", img, self.inp.key_tap, "l")
            self.last_l = now
            return True
        if self.cue_calib.is_set():
            self.cue_calib.clear()
            self._calibrate_turn(img)
            return True

        # 4) L「揭示真相」—— **自动**：只在提交界面 + 画面静止（`--no-auto-l` 可关）
        #    慢的全屏 OCR（~1.0s）在后台线程跑，主循环只读它的结论 `_submit_seen_at`
        #    —— 这里**一次都不阻塞**（2026-09-27 用户反馈"OCR 太慢"的那次重构）。
        if self.auto_l and now - self.last_l > L_COOLDOWN and idle_sec >= IDLE_SEC:
            # 结论"新鲜"才按 —— 结算界面不会有 SUBMIT_KEYS，所以老了自然不会命中。
            if (now - self._submit_seen_at) < (SUBMIT_POLL + 3.0):
                sent, _ = self._do("按L(揭示真相)", "keyL", img, self.inp.key_tap, "l")
                if sent:
                    self.last_l = now
                    return True

        # 5) 攻击：雷达见怪 → **两档**（近=轻刀 / 中距=瞄准后蓄力）→ 先转身对准 → 再出刀
        #    ⚠️ 2026-09-27 修 bug：原先这里 `status == "lost"` 直接 `return True`
        #       ⇒「转身途中怪从雷达消失」= **白转一圈、不出刀**。用户看到的
        #       「同时识别到可拾取物品和怪物就不攻击」就是它 ——
        #       可拾取面板 ROI 在**右上**(1090,240,1620,510)，雷达盘在**左上**(30,60,300,300)，
        #       两者**根本不重叠**，从不是遮挡问题，纯控制流；`detect_threat` 还缓存
        #       `_last_disc`（能扛 ~6 帧遮挡）。日志铁证：14:33:24 / 14:33:39 两次
        #       `lost`（r=16 / r=14，怪已贴脸）= 两次被吞掉的刀。
        #    现在只有「**动手之前**怪就没了」才放弃出刀；「已经转过身后才没的」
        #    多半是它贴到身上了 → 照砍（这正是该补刀的时刻）。
        #    ★★ 收招闸（用户 23:0x）：**挥武器有僵直** —— 上一刀收招期间拖拽会被吞
        #       （22:10:44 实测：蓄力斩后 1s 开瞄，4 段只动 30°）→ 收招期内**只读不动**。
        #       ⚠️ 雷达读数与 `_last_threat_at` **照常刷新**（在闸外）——不然收招 1.5s 后
        #          第 5.5 步会误判"雷达上没怪了"→ 打架中途去换嗅盒。
        threat = self.radar.detect_threat(img)
        if threat:
            self._last_threat_at = now      # 嗅盒回归的时机闸：见下面第 5.5 步
        recover_left = self._recover_left(now)
        if recover_left > 0:
            if now - self.last_recover_log > FAR_LOG_SEC:
                self.last_recover_log = now
                self.log(f"[assist] 上一刀（{self.last_attack_kind}）收招中还剩 {recover_left:.1f}s "
                         f"→ 不接战（此时拖拽会被吞，见 22:10:44 实测）")
        elif not self.attack_disabled and now - self.last_attack >= ATTACK_INTERVAL:
            # 刚确认过提交界面时不攻击（避免在大厅/结算误点）
            # ★ 接战前**最后一道闸**：画面里没有局内 HUD → 不接战。见 `_hud_ok` /
            #   `hud.hud_present`。依据 = 2026-09-27 17:5x 实测：`RadarReader` 在**安卓桌面**
            #   上也报 `found=True` ⇒ 没这道闸，主循环会在桌面上按 4、并盲点 ATTACK_PT（铁律禁止）。
            if threat and (now - self._submit_seen_at) > 5.0 and self._hud_ok(img, now):
                r = threat.get("radius")
                # ── 选档：light(近) / charge(中距) / None(太远) ──
                if r is None:
                    charge, why = True, "r=未知"
                elif r <= self.engage_r:
                    charge, why = False, f"r={r:.0f}≤{self.engage_r:.0f}"
                elif self.allow_charge and r <= self.charge_r:
                    charge, why = True, f"{self.engage_r:.0f}<r={r:.0f}≤{self.charge_r:.0f}"
                else:
                    charge, why = None, f"r={r:.0f}"
                if charge is None:
                    # ★ 远超蓄力圈：不进接战（既不转视角也不出刀）
                    if now - self.last_far_log > FAR_LOG_SEC:
                        self.last_far_log = now
                        lim = self.charge_r if self.allow_charge else self.engage_r
                        self.log(f"[assist] 雷达见怪但 r={r:.0f} > "
                                 f"{'蓄力圈' if self.allow_charge else '接战阈'} {lim:.0f} "
                                 f"→ 太远，不接战（等它靠近）")
                else:
                    # ★★ 接战：切武器(4) → 瞄准 → 武器技能(R) → 轻刀/蓄力
                    #    整条序列在 `_engage()` 里（2026-09-27 15:3x 用户指定，**优先级最高**）。
                    #    这里只负责"该不该接战"和档位选择，动作细节不外泄。
                    return self._engage(img, threat, charge, why, r)

        # 5.5) 嗅盒 buff 回归（用户 2026-09-27 指定）：接战第 ① 步按 4 切武器**会顶掉**
        #     嗅盒 buff（加速/免体力），所以**打完**要换回来重新启用。
        #     ★ 时机闸：雷达上**连续 ≥SNIFF_PEACE_SEC 没怪**才动手 —— 怪在旁边时手持
        #       嗅盒点左键**不是攻击**（是 toggle）→ 等于把自己挂上去。宁可少恢复一次。
        #     ★ 决策在纯函数 `plan_sniff_restore`（读 → 判 → 按 → 复读校验，绝不盲按）。
        #     ★ 还要卡"在不在局内"：恢复会**按槽位键 + 盲点 ATTACK_PT** —— 一局打完回到
        #       大厅时 `_sniff_need_restore` 可能还挂着（雷达/槽位读取器在非局内都报过假结论），
        #       不卡就会在大厅盲点。同一道闸：`_hud_ok`。
        if (self._sniff_need_restore and (now - self._last_threat_at) >= SNIFF_PEACE_SEC
                and self._hud_ok(img, now, "换回嗅盒")):
            self._restore_sniff()

        # 5.6) 负重 → **主动**启用嗅盒（用户 2026-09-27 指定）：负重 ≥ 中等时用提神嗅盒
        #      抵消体力消耗（负重越大体力条消耗越快、移速越慢）。
        #      ★ 纪律同 5.5（读→判→按→复读校验），但**只在嗅盒没开时才动**
        #        → 结构上不可能把开着的 buff 关掉（toggle 的危险方向不存在）。
        #      ★ 时机 / HUD 闸也同 5.5：怪在旁边时手持嗅盒点左键**不是攻击** → 等到没怪、
        #        且在局内才按（否则会在别界面上盲点 ATTACK_PT）。
        #      ★ `LOAD_SNIFF_CD` 节流：避免条件一直成立时每 tick 重复尝试 + 刷日志。
        if (self.load_sniff == "auto" and self._load_now.get("load") in LOAD_SNIFF_TIERS
                and not self._sniff_now.get("active") and self._sniff_now.get("usable")
                and (now - self._load_sniff_at) >= LOAD_SNIFF_CD
                and (now - self._last_threat_at) >= SNIFF_PEACE_SEC
                and self._hud_ok(img, now, "负重启用嗅盒")):
            self._enable_sniff_for_load()

        # 6) 拾取：右上「可拾取」面板弹出 → 按 F/H（节流 + 冷却 + 证据式自检）
        if self.auto_pick and self.try_pickup(img, now):
            return True

        # 6.5) 开箱 / 开门（★ 2026-09-28 用户要求）—— 可交互物 → 按 F。
        #      ★ 位置在**接战之后**：雷达见怪时第 5 步已经 return 走了 ⇒ 不会边打架边开箱。
        #      ⚠️ 箱子结论来自**后台线程**（模板匹配 21.4ms，绝不塞这里）。
        if self.try_interact(img, now):
            return True
        return True


def lobby_repair_prestep(cap, inp, log, mode, max_spend, use_gpu=False,
                         stop_check=None, dry=False):
    """开局例行：大厅「维修物品」→ 回到大厅。返回 True = 可以进游戏主循环。

    用户 2026-09-27 15:47 的原话：
        「开局在大厅的时候，每次开始要固定走一个维修物品的流程，
          在大厅点击背包 - 维修全部 - 确认 - 点左上角返回，然后才开始游戏。」

    逻辑在 `core/lobby.py`（铁律：**先 OCR 认界面，再点 OCR 认出来的框**）。
    这里只管**策略**：什么时候跑、失败了怎么办。

    `mode`（`--lobby-repair`）：
        off   从不跑
        auto  默认：**只在大厅时**跑；不在大厅 = 跳过（例如人已经进局了）
        on    必须在大厅并修完（不在大厅 / 中途失败 → 停手）

    为什么 auto 下"失败也停手"：维修一旦点到一半，界面**已经不是**大厅了
    （背包 / 确认弹窗还开着）→ 此时进主循环就是在未知界面上乱按（主循环会
    点屏幕中心出刀、按 F/H 拾取）。宁可停下让用户看一眼日志。
    """
    if dry:
        log("[repair] dry 模式：**跳过**开局维修（dry 必须零输入）")
        return True
    if mode == "off":
        log("[repair] 开局维修已关闭（`--lobby-repair off`）")
        return True

    r = lobby.LobbyRepair(cap, inp, log=log, dry=False, max_spend=max_spend,
                          stop_check=stop_check, use_gpu=use_gpu)
    in_lobby = bool(r.probe()["keys"].get("lobby(开始推演)"))
    if not in_lobby:
        if mode == "on":
            log("[repair] ✘ `--lobby-repair on`，但当前**不在大厅**"
                "（没看到「%s」）→ 停手" % lobby.KEY_LOBBY)
            return False
        log("[repair] 当前不在大厅（没看到「%s」）→ 跳过开局维修，照常进主循环。"
            % lobby.KEY_LOBBY)
        log("[repair]    （要在开局就修，请先回大厅再启动；`--lobby-repair on` 可强制要求）")
        return True

    # ⚠️ 别再写 `%d`！`--lobby-repair-max-spend` 默认 None（= 不设限，金额每局不同）
    #    → `%d % None` 抛 TypeError，**整个进程在进主循环之前就死**。
    #    2026-09-27 19:47 真机首跑就是这么炸的：离线从没覆盖过本函数（`--dry` 在上面
    #    1326 行就 return 了；回放又直调 `LobbyRepair`）→ 冒烟给的假绿。
    #    回归见 `tools/selftest.py::test_repair_prestep`。
    log("[repair] ★开局例行：大厅「维修物品」（花费上限 %s；"
        "`--lobby-repair off` 可关）"
        % ("无上限" if max_spend is None else "%d 墨迹" % max_spend))
    res = r.run()
    if res["ok"]:
        log("[repair] ✔ 维修完成：点击 %d 次，花费 %s → **已回到大厅**，可以开始游戏了"
            % (r.n_clicks, "未知" if res["spent"] is None else "%d 墨迹" % res["spent"]))
        return True

    log("[repair] ✘ 维修未完成：卡在「%s」｜原因：%s"
        % (res["failed_at"], res["reason"]))
    log("[repair] ★**不进主循环** —— 界面可能停在半路（背包 / 弹窗），此时乱按有风险。")
    log("[repair]   请照上面的整屏 OCR 手动收尾后重启 assist；"
        "或用 `--lobby-repair off` 跳过这一步。")
    return False


def main():
    ap = argparse.ArgumentParser(description="受控实测助手（攻击/转向对准/自动拾取 / F / R / L）")
    ap.add_argument("--sec", type=float, default=1800, help="最长运行秒数（硬上限）")
    ap.add_argument("--max-actions", type=int, default=40, help="动作数硬上限")
    ap.add_argument("--dry", action="store_true", help="零输入自检：只感知、只打印")
    ap.add_argument("--no-auto-l", dest="auto_l", action="store_false",
                    help="关掉「检出提交界面就自动按 L」；L 只走 F7 点名（最保守）")
    ap.add_argument("--no-pick", dest="auto_pick", action="store_false",
                    help="关掉「检出可拾取面板就自动按 F」")
    ap.add_argument("--pick-all", dest="pick_all", action="store_true",
                    help="拾取改成按 H「拾取全部」（★ H 尚未实测；默认按已验证的 F）")
    ap.add_argument("--no-interact", dest="auto_interact", action="store_false",
                    help="关掉「自动开箱 / 开门」（可交互物 → 按 F）。"
                         "默认开：**门**用固定屏位手形+环判据、**箱子**用世界锚定 F 徽章"
                         "（模板匹配，跑在后台线程）")
    ap.add_argument("--chest-cd", type=float, default=CHEST_CD,
                    help=f"开箱两次按 F 的冷却（秒，默认 {CHEST_CD}）—— ★未标定："
                         f"开箱要**连续点按**推进度，这个值决定点多快")
    ap.add_argument("--pick-poll", type=float, default=PICKUP_POLL,
                    help=f"物品面板检测间隔（秒，默认 {PICKUP_POLL}）—— "
                         f"端到端延迟 ≈ 0.075(发帧)+此值+0.127(OCR) 秒")
    ap.add_argument("--pick-cd", type=float, default=PICKUP_CD,
                    help=f"两次拾取键之间的冷却（秒，默认 {PICKUP_CD}）—— "
                         f"压太狠会连按 → 自检判「没生效」→ 3 次就把自动拾取停掉")
    ap.add_argument("--engage-r", type=float, default=ENGAGE_R,
                    help=f"接战远近闸：雷达怪 r 大于此值就不接战（默认 {ENGAGE_R:.0f}）")
    ap.add_argument("--charge-r", type=float, default=CHARGE_R,
                    help=f"蓄力外圈：engage-r<r≤此值 → 瞄准后长按鼠标出蓄力斩"
                         f"（默认 {CHARGE_R:.0f}；必须 ≥ engage-r）")
    ap.add_argument("--charge-ms", type=int, default=CHARGE_MS,
                    help=f"蓄力长按时长（ms，默认 {CHARGE_MS}）★完全未标定，"
                         f"若长按过久变成别的动作立刻调小")
    ap.add_argument("--no-charge", dest="allow_charge", action="store_false",
                    help="关掉蓄力：中距(=蓄力圈内)也不再接战，只有 r≤engage-r 才出轻刀")
    ap.add_argument("--weapon-slot", default=SWITCH_ITEM4,
                    help=f"武器所在道具栏（默认 {SWITCH_ITEM4}；用户确认每局固定）。"
                         f"接战时先按它切武器，再出刀 —— 改这个不改代码")
    ap.add_argument("--no-skill", dest="use_skill", action="store_false",
                    help="接战时**不按**武器技能 R（默认按，用户指定为最高优先级）")
    ap.add_argument("--skill-cd", type=float, default=SKILL_CD,
                    help=f"武器技能 R 的最小间隔秒数（默认 {SKILL_CD}）★未标定 —— "
                         f"日志每次都打「距上次R Ns」，可据此实测真实 CD")
    ap.add_argument("--skill-r", type=float, default=SKILL_R,
                    help=f"★R 的**贴近闸**：雷达怪 r ≤ 此值 才按 R（默认 {SKILL_R:.0f}）。"
                         f"r = 怪标记到盘心的像素距离，越小越近（实测 13~23 贴脸 / 26~60 中距 / "
                         f">60 远）。用户 2026-09-27：「R 开得太早」→ 加此闸，远离时不放")
    ap.add_argument("--sniff", choices=("auto", "off"), default="auto",
                    help="嗅盒 buff 回归（用户 2026-09-27 指定）：切武器会顶掉嗅盒 buff → "
                         "**打完怪**再换回来重新启用（auto=默认）｜off=完全不碰")
    ap.add_argument("--sniff-poll", type=float, default=SNIFF_POLL,
                    help=f"嗅盒槽位轮询间隔秒数（默认 {SNIFF_POLL}；纯 cv2、单次约 2ms，不碰 OCR）")
    ap.add_argument("--load-sniff", choices=("auto", "off"), default=LOAD_SNIFF,
                    help="负重 → **主动**启用嗅盒（用户 2026-09-27 指定）：负重≥中等时用提神嗅盒"
                         "抵消体力消耗（负重越大体力消耗越快、移速越慢）。"
                         "auto=默认｜off=负重**只记录、不自动开**。"
                         "判据 hud.LoadReader（角色旁小人形剪影·固定屏位）")
    ap.add_argument("--load-poll", type=float, default=LOAD_POLL,
                    help=f"负重剪影读数节流秒数（默认 {LOAD_POLL}；纯 cv2、固定 ROI，不碰 OCR）")
    ap.add_argument("--no-hud-gate", dest="hud_gate", action="store_false",
                    help="关掉「接战前画面里有没有局内 HUD」这道闸（**危险**：实测雷达在安卓桌面上"
                         "也报 found=True，关掉会在别的界面上盲点攻击坐标）。只在非局内画面上试动作时用")
    ap.add_argument("--gpu", dest="gpu", action="store_true", default=None,
                    help="OCR 走 CUDA（仅在 onnxruntime-gpu 的 CUDA provider 真能建 session 时生效，"
                         "否则自动退回 CPU）。不给 = 用 config.OCR_USE_GPU")
    ap.add_argument("--no-gpu", dest="gpu", action="store_false",
                    help="强制 OCR 走 CPU（覆盖 config.OCR_USE_GPU）")
    ap.add_argument("--probe", action="store_true",
                    help="启动时探一次鼠标模式（仅打印参考，**不再拦启动**）")
    ap.add_argument("--inst", type=int, default=None)
    ap.add_argument("--lobby-repair", choices=("auto", "on", "off"), default="auto",
                    help="开局大厅「维修物品」例行（用户 2026-09-27 指定）："
                         "auto=只在大厅时跑(默认)｜on=必须跑成，否则不进游戏｜off=不跑")
    ap.add_argument("--lobby-repair-max-spend", type=int, default=None,
                    help="维修允许花掉的墨迹上限。**默认不设限**（金额每局都不同）；"
                         "给了才卡：弹窗金额超过它 → 点「取消」关掉弹窗、**不点确定**")
    ap.add_argument("--lobby-repair-only", action="store_true",
                    help="★只跑开局维修，跑完就退出（**不进战斗主循环**）—— 单独验证这一步用")
    args = ap.parse_args()

    os.makedirs(config.LOG_DIR, exist_ok=True)
    if os.path.exists(STOP_FILE):
        os.remove(STOP_FILE)

    logf = open(os.path.join(config.LOG_DIR, "assist.log"), "a", encoding="utf-8")
    lock = threading.Lock()

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        with lock:
            print(line, flush=True)
            logf.write(line + "\n")
            logf.flush()

    inst = args.inst if args.inst is not None else config.EMU_INSTANCE
    hk.assert_no_conflict({CUE_F: "cue:F", CUE_R: "cue:R", CUE_L: "cue:L",
                           CUE_CALIB: "cue:CALIB"})  # 别撞 MuMu

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND, transform=config.INPUT_TRANSFORM)
    log(f"=== assist 启动 === 采集 {cap.width}x{cap.height}｜输入 {inp.name}｜"
        f"{'DRY(零输入)' if args.dry else '★真实输入'}")

    a = Assist(cap, inp, dry=args.dry, auto_l=args.auto_l,
               auto_pick=args.auto_pick, pick_all=args.pick_all,
               auto_interact=args.auto_interact, chest_cd=args.chest_cd,
               engage_r=args.engage_r, charge_r=args.charge_r, charge_ms=args.charge_ms,
               allow_charge=args.allow_charge, pick_poll=args.pick_poll, pick_cd=args.pick_cd,
               weapon_slot=args.weapon_slot, use_skill=args.use_skill, skill_cd=args.skill_cd,
               skill_r=args.skill_r,
               sniff=args.sniff, sniff_poll=args.sniff_poll, hud_gate=args.hud_gate,
               load_sniff=args.load_sniff, load_poll=args.load_poll,
               use_gpu=args.gpu, log=log)

    # 鼠标模式：**启动时不再硬拦**（会话#1 的教训，见文件头「安全」第 1 条）。
    # 启动那会儿人多半在大厅/菜单，探测必误判 → 一次误判就能静默废掉整场。
    # 用户确认「进游戏后默认就是无鼠标模式」→ 默认直接开跑，用**攻击后证据帧自检**兜底。
    if args.dry:
        log("[assist] dry 模式：零输入，跳过一切探测")
    elif args.probe:
        mode = probe.probe_mouse_mode(cap, inp, log=log)
        log(f"[assist] 启动探测={mode}（**仅供参考，不拦启动**）；真判据是攻击后画面有没有变化")
    else:
        log("[assist] 跳过启动鼠标模式探测（默认信任无鼠标模式）——"
            "若攻击连续无效，会由证据帧自检自动停用攻击并告警")

    def on_kill(why):
        a.kill_why = why
        a.kill.set()

    kw = KillWatcher(on_kill)
    kw.start()

    cue_keys = {CUE_F: a.cue_f, CUE_R: a.cue_r, CUE_L: a.cue_l, CUE_CALIB: a.cue_calib}
    listener = hk.HotkeyListener(
        lambda n, l: cue_keys[n].set() if n in cue_keys else None,
        mapping={k: f"cue:{k}" for k in cue_keys})
    listener.start()

    # ★★ 开局例行：大厅「维修物品」—— 放在**主循环之前**、急停监听**之后**（见函数注释）。
    #    也放在 `a.start_ocr()` **之前**：维修自己要同步做全屏 OCR，而它和 Assist 的
    #    reader 共用同一个 RapidOCR 引擎实例（`hud.get_ocr` 按参数缓存）→ 不并发跑。
    #    没通过就不进主循环：用 kill 走主循环自己的收尾路径（日志一样带「急停」原因）。
    _lr_ok = lobby_repair_prestep(cap, inp, log, args.lobby_repair,
                                 args.lobby_repair_max_spend, use_gpu=a.use_gpu,
                                 stop_check=a.kill.is_set, dry=args.dry)
    if args.lobby_repair_only:
        a.kill_why = ("只跑开局维修（`--lobby-repair-only`）｜%s"
                      % ("通过" if _lr_ok else "未通过"))
        a.kill.set()
    elif not _lr_ok:
        a.kill_why = f"开局维修流程未通过（--lobby-repair {args.lobby_repair}）"
        a.kill.set()

    a.start_ocr()
    log(f"[assist] cue 热键：{CUE_F}=我来按 F｜{CUE_R}=我来按 R｜{CUE_L}=我来按 L"
        f"｜★{CUE_CALIB}=转向标定（站定不动时按）｜急停：END 单击 / ESC 长按")

    if a.allow_charge:
        atk_desc = (f"r≤{a.engage_r:.0f}=轻刀{ATTACK_HOLD_MS}ms｜"
                    f"{a.engage_r:.0f}<r≤{a.charge_r:.0f}=**蓄力长按{a.charge_ms}ms**｜"
                    f"r>{a.charge_r:.0f}=太远不接战")
    else:
        atk_desc = (f"r≤{a.engage_r:.0f}=轻刀{ATTACK_HOLD_MS}ms｜"
                    f"r>{a.engage_r:.0f}=太远不接战（蓄力已关 `--no-charge`）")
    skill_desc = (f"按R(武器技能·**怪贴近才按** r≤{a.skill_r:.0f}·间隔≥{a.skill_cd:.0f}s★未标定)"
                  if a.use_skill else "**不按R**(`--no-skill`)")
    log(f"[assist] 接战序列=**①切武器(按{a.weapon_slot}) → ②转身瞄准 → ③{skill_desc} → ④出刀**"
        f"｜①必须最先做：手持提神嗅盒时点左键=开关嗅盒、**不是攻击**")
    if a.sniff == "auto":
        log(f"[assist] 嗅盒 buff 回归=**开**（切武器会顶掉 buff → 打完换回手持再点左键启用）："
            f"槽位轮询 {a.sniff_poll:.1f}s（纯 cv2、不碰 OCR）｜时机闸=雷达上没怪 ≥"
            f"{SNIFF_PEACE_SEC:.1f}s｜**读→判→按→复读校验，绝不盲按**（左键是 toggle）｜"
            f"连续 {SNIFF_NOCHANGE_LIMIT} 次没读到黄条 → 自动停用｜`--sniff off` 可关")
    else:
        log("[assist] 嗅盒 buff 回归=**关**（`--sniff off`）→ 切武器后不会换回嗅盒")
    if a.load_sniff == "auto" and a.sniff == "auto" and not a.sniff_disabled:
        log(f"[assist] 负重→嗅盒=**开**（负重 ≥ 中等 → 主动换上嗅盒 + 点左键启用，抵消体力消耗）："
            f"触发档 {LOAD_SNIFF_TIERS}｜判据 hud.LoadReader（角色旁**小人形剪影**·固定屏位）｜"
            f"**只在嗅盒没开时才按**（不会误关开着的 buff）｜间隔 ≥{LOAD_SNIFF_CD:.0f}s｜"
            f"`--load-sniff off` 可关")
    elif a.sniff == "auto" and not a.sniff_disabled:
        log("[assist] 负重→嗅盒=**关**（`--load-sniff off`）→ 负重只记录（`[load]` 日志），不自动开嗅盒")
    log(f"[assist] 出刀=**先自动转向对准**"
        f"(Δ=怪−锥, 增益{AIM_GAIN}°/px, 容差{AIM_TOL_DEG}°) → 再点{ATTACK_PT}｜分两档：{atk_desc}")
    log(f"[assist] 接战闸=**{'开' if a.hud_gate else '关(`--no-hud-gate`)'}**"
        f"（画面里没有局内 HUD → 不接战：实测雷达在安卓桌面上也报 found=True，"
        f"否则会在别的界面上盲点 {ATTACK_PT}；判据见 hud.hud_present）")
    log(f"[assist] 拾取={'自动' if a.auto_pick else '关'}"
        f"（**后台线程**每 {a.pick_poll:.2f}s 扫一次面板 → 命中按 "
        f"{'H 拾取全部' if a.pick_all else 'F'}，冷却 {a.pick_cd:.1f}s，"
        f"结论超 {a.pick_stale:.1f}s 即作废；{PICKUP_NOCHANGE_LIMIT} 次无效应即停用）｜"
        f"L={'自动(仅提交界面+静止) 或 ' if args.auto_l else '仅 '}{CUE_L} 点名｜"
        f"OCR={'GPU(请求)' if a.use_gpu else 'CPU'}"
        f"（主循环零阻塞，见 _ocr_loop）｜上限 {args.sec:.0f}s / {args.max_actions} 动作")
    if a.auto_interact:
        _badge_txt = ("**世界锚定** F 徽章（模板匹配 0.75 阈、后台线程 21ms）"
                      if a.badge is not None else "**关**（F 徽章模板读不到）")
        log(f"[assist] 开箱/开门=**自动**：箱子={_badge_txt}｜"
            f"门=固定屏位手形图标+环（hud.DoorPromptReader）｜"
            f"**开箱连续点按 F**（冷却 {a.chest_cd:.1f}s）/ 门冷却 {DOOR_CD:.1f}s｜"
            f"{CHEST_NOCHANGE_LIMIT} 次无效应即停用｜`--no-interact` 可关")
    else:
        log("[assist] 开箱/开门=**关**（`--no-interact`）")


    t0 = time.time()
    try:
        while True:
            if os.path.exists(STOP_FILE):
                a.kill_why = f"文件哨兵 {STOP_FILE}"
                a.kill.set()
            if time.time() - t0 > args.sec:
                a.kill_why = f"到达 --sec {args.sec:.0f}s"
                a.kill.set()
            if a.n_actions >= args.max_actions:
                a.kill_why = f"到达 --max-actions {args.max_actions}"
                a.kill.set()

            f = cap.grab()
            if f is None:
                time.sleep(0.1)
                continue
            img = f.copy()
            if not a.tick(img):
                break
            time.sleep(config.LOOP_TICK)
    except KeyboardInterrupt:
        a.kill_why = "Ctrl-C"
    finally:
        a._ocr_stop.set()
        kw.stop()
        listener.stop()
        log(f"=== assist 结束 === 共发出 {a.n_actions} 个动作｜原因：{a.kill_why or '正常退出'}")
        cap.close()
        logf.close()


if __name__ == "__main__":
    main()
