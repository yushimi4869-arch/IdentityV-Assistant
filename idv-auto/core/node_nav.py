"""节点式地图导航 —— **开着地图**按 WASD 把角色走到指定地图坐标。

★★ 需求源头（用户 2026-09-30 原话）──────────────────────────────
    「我明白了，这样，我们做**节点式的程序**，现在这段**从准备房间（无雷达）
      走到室外，再走到建筑物内**的**单独做一个节点**，这样就不会受什么指引线、
      什么宝箱影响，而且**室外是没有怪物的**，不用担心」

    「不能纯靠盲走，**就用地图走**，**可以开着地图操纵 WASD 移动角色**
      （只是**打开地图时不能移动视角**），也就是说只要**雷达没有卡死**，
      理论上来说**一次就能走到门**」
    「图标我之前不是给你发过吗？用那个当参考」

── 为什么这条路能绕开"卡在室外石头旁"（前任的病）─────────────────
`Explore._do_search` 的旧模型是**盲扫**（原地转 120px × N → 走一段），
它**不看位置**、只靠画面差判"动了没" ⇒ 真机上钻进死角后**帧差 ≈0**，
看门狗分级自救也全是"转向+前进"（同样盲），于是**原地打转 5 分钟**：
`寻路扫描` 44 次 vs `寻路前进` 3 次、背包峰值 0。
⇒ 本模块换成**绝对位置闭环**：地图上读得到"我在哪"，误差是可测的，
  每一步都在**缩小**它 —— 死角也能靠"误差没变小"立刻发现并换向。

── 本班真机验证（2026-09-30 凌晨；证据目录 `logs/wasd_map_gt/`）──────
① **地图开着按 WASD 角色真的会移动** ✔
   准备房间内开图 `player=None`（**符合**用户另一条 ground truth：
   「没出那个房间就没有黄色角色雷达」）→ **地图一直开着**连按 W 12s
   → `player=(908,557)` **出现了** ⇒ 真的走出了准备房间。
   ⚠️ 这条推翻了我此前的担心（"开图时按键会被 UI 吃掉"）—— **不会**。
② **WASD → 地图位移 = 世界轴固定映射**（**不是**"相对视角"）：
   地图保持开着，逐键按住 2.5s 重读 `MapReader.player`，实测：
     W  (+39, +13)  → **x+（东/右）**      S  (−77, −13)  → **x−（西/左）**
     A  (+13, −78)  → **y−（北/上）**      D  (−13, +78)  → **y+（南/下）**
   ⇒ 地图坐标 **y 向下为正**；映射与用户原话「**地图是从左到右的，
     一路按 W 直走就能到**」完全吻合（W 恒向地图右侧走）。
   ⚠️ 这几个数是**位移速率**（≈39px/2.5s，但被墙挡时会变小），
     所以本模块**不做速度前馈**，只做"误差 → 按键"的**纯闭环**（慢一点但稳）。
③ **闭环可行**：`184px → 7px`，**6 步收敛**（证据 `logs/nav_probe/node_poc_end.png`，
   轨迹 (974,540)→(1005,517)→(1043,524)→(1082,531)→(1120,537)→(1152,515)）。
④ **地图图幅固定、无缩放**：六帧两两 NCC **0.936~0.990**、ECC scale=**1.0000**、
   θ≈0° ⇒ 同一张固定地图，**尺寸与角度不随帧变化**。
   ⚠️⚠️ **但"地图内容画在帧内的哪个位置"会变**（2026-09-30 本班实测，
     证据 `logs/_mapref/PROOF_01_prep_no_player.png` / `PROOF_04_cal_s.png`）：
       同一局、**图一直开着**的 01→02 两帧，位移 **(0, 0)**（模板响应 1.000）；
       **重新开过图**的 03~06 四帧相对 01，位移 **(+103, −18)**（响应掉到 0.662），
       而这四帧彼此之间仍为 **(0, 0)** ⇒ **图开着期间视窗是稳的**。
     ⇒ 两层结论，**别混**：
       (a) **地图坐标**（世界意义上的位置）是稳的 —— 图幅固定；
       (b) **屏内像素坐标**（`MapReader.player` 给的就是这个）会随视窗**整体平移**，
           平移发生在**两次开图之间**（成因样本不足，**无定论**）。
     ⇒ 对本模块的含义：`target` 与 `player` 必须取自**同一帧**（同一次开图）。
       闭环本身没问题；但**绝不要把某一帧量到的屏内绝对坐标硬编码成 `target`**
       —— 换个开图时刻它就差了 ~103px（远大于 `arrive_px=40`，会走歪）。

── 与既有 `core/nav.NavBrain` 的关系（**别重复造**）──────────────
`NavBrain` 是**旧范式**：`开图 → 读 → **关图** → 走 → 再开图`，一个决策要开合两次图
（实测 2~3s/次），且**每次决策之间是"盲走"**。本模块是**新范式**：
**图开着不放**，每拍读一次位置（≈模板匹配 + 色段，几十 ms），**全程闭环**。
⇒ 两者**并存**、由 `config.NODE_NAV["enabled"]` 切换；旧路径一个字节不变（D006）。

⚠️ 本模块**只负责"从 A 走到 B"**（一段直线意义的节点），**不含**：
   · "怎么判断走到建筑物里了"（完成判据）—— 由调用方给 `target` 或另设判据；
   · 准备房间内的导航（那里**没有玩家标记**，地图帮不上忙）——
     仍走 `EnterGate`（准心对准大门 + 直走），出房间后才交给本模块。

⚠️⚠️ **接入状态：✅ 已接入（2026-09-30 昼 E 班），走的是 `tasks.states.EntryNodeState`**
（**不是**内联进 `Explore`）。本节保留为历史；现状与验收标准见下。

   · 用户 2026-09-30 已明确三条 ground truth：
     **同心圆 = 喷泉**（**不是**终点）；**节点 1 的终点 = 地图上"最右边那个入口"**
     （经 `ASK2` 指认为 4 号、即**右墙门形**，本班又用他给的 72x133 裁图交叉确认）；
     停止条件 = **要过一下「进建筑大门」的交互**。
   · **进楼判据（用户原话）**：「**按下交互键转一圈即可认为进入建筑物，
     并且打开地图已经不是室外地图。**」
     ⇒ 两条**都要**：① 门进度环完成；② 开图后**不再是室外那张图**。
   · 落地位置：`tasks/states.py::EntryNodeState`
     （地图走位 → 门外 → 门交互 → **独立进楼确认**），
     配 `core/entry_node.EntryNode` + `core/map_landmark.MapLandmarkReader`
     + `core/entry_verify.EntryVerifier`。
   · 总闸 `config.ENTRY_NODE["enabled"]`；真机回退开关 `main.py run --entry-node off`。
   · ⚠️ **本模块自己从来没在真机上替 `Explore` 做过决策** ——
     `MapWalker` 只被上面那条节点链路间接用到；`MapWalker` 的**真机闭环**证据是
     POC/生产各一次（见上文 ③），**换局仍要重标**。

   ⚠️ 命门提醒（本班踩过的血债）：`EntryNodeState` 曾因**没有出口边**
   （`ctx.entry_node_done` 全项目无人写 True）而**只进不出** ⇒ 产出归零。
   现在有三条出路，且都有回归：
     ① 进楼确认成立 → 置位回 `Explore`（`_verify_tick`）；
     ② 确认始终不成立 → 有界重试后回 `Explore`（**不伪报**）；
     ③ 节点自身失败 → 有界重试后回 `Explore`（`_fail_or_retry`）。
   独立复核（真状态机驱动、非单测桩）：
   `logs/_mapref/verify_entry_exits_after.py` → **三条出路 3/3**。

── 后续确认与实现（2026-09-30）───────────────────────────────
用户已指认 ASK2 的 **4（右上方墙角入口）**。上段“未指认”保留为历史原因。
`core.map_landmark.MapLandmarkReader` 用右墙双门形 + 喷泉上弧做同帧配准；
`core.entry_node.EntryNode` 逐拍走到门外点。地图到位和门进度完成均不伪报进楼。
`walk_to` 现在接受动态 target(frame,map_read)，移动必须经 act 的 READY/配额检查；
清理失败会撤销 ok，图未确认关闭时禁止调用方继续场景动作。
"""
import inspect
import math
import time

import config

# WASD → 地图方向的**世界轴映射**（标定见模块 docstring ②）。
# ⚠️ 这里是"键 → 该轴往哪个方向走"，不是"键 → 角度"：地图 y 向下为正。
#
# ⚠️⚠️ **2026-09-30 16:24 真机（run 3）推翻了"世界轴固定"这个说法** ──────────
#   `logs/run_v2.log` 逐拍读数 + 同帧双锚平移量（offset 恒 `(103,38)`，可直接相减）
#   反解出的**按键 → 地图位移**：
#       POC（9/30 凌晨）:  w=(+77,+13) 即**东偏南 9.6°**（README 记的 (+39,+13)
#                          是撞墙吃掉一半 x 的残值；由 S=(−77,−13) 反推得全值）
#       run 3（16:24）  :  按 w 的位移方向 ≈ **东偏北 30°+**，与 POC 差约 50°
#   而地图本身没转过（双锚同帧一致到 `anchor_agree_px=3.0` 以内，相距 255px 的
#   两个锚若图幅转过 50° 不可能同时对得上）⇒ **不是地图旋转，是按键方向变了**。
#   成因：W 的方向 = **相机前方**，而相机在开图前刚被 `EnterGate` 转过
#   （日志 16:23:56~58 净 +21°，`对齐大门：转 -3/+16/-2/+10`）⇒ 每局都可能不同。
#   ⇒ `KEY_AXIS` 只在"人物朝向恰好与地图轴对齐"时成立，**不能再当固定事实用**。
#     生产路径已改为**每局开图后就地标定**（`EntryNode._calib_tick` 量 →
#     `MapWalker.set_vectors` 存 → `MapWalker.plan` 选键 → `plan_keys`）；
#     `KEY_AXIS` / `keys_for` 保留为**标定失败时的回退**（D006）。
#     ⚠️ 接线检查在 `tools/test_node_nav.py::WiringTests` —— 只写函数不接线，
#        这些断言照样全绿（本项目踩过三次「没接线 = 等于没写」）。
KEY_AXIS = {
    "x_pos": "w",     # 按 W → 地图 x 增大（向右）
    "x_neg": "s",     # 按 S → 地图 x 减小（向左）
    "y_neg": "a",     # 按 A → 地图 y 减小（向上）
    "y_pos": "d",     # 按 D → 地图 y 增大（向下）
}


def keys_for(ex, ey, dead_px=25, key_map=None):
    """误差 `(ex, ey)` → 这一拍该按的键（**纯函数**，离线可测）。

    `ex = target_x - player_x`、`ey = target_y - player_y`（地图坐标，y 向下为正）。
    `|轴误差| ≤ dead_px` 的轴**不按键**（死区：避免在目标附近左右横跳）。

    ⚠️ 两轴可同时按（斜走），但**不拐弯**：地图上的移动是**屏幕空间平移**，
       所以"同时按 W+D"= 右下斜走（真机已由 ② 的标定隐含：两轴独立且可加）。
    ⚠️ 死区**不能设太小**：真机每拍位移 ≈39px（≥2.5s），死区若 10px 会
       在目标附近反复过冲；`arrive_px=40` + `dead_px=25` 是一组实测收敛值。
    """
    km = dict(KEY_AXIS)
    km.update(key_map or {})
    ks = []
    if abs(ex) > dead_px:
        ks.append(km["x_pos"] if ex > 0 else km["x_neg"])
    if abs(ey) > dead_px:
        ks.append(km["y_pos"] if ey > 0 else km["y_neg"])
    return ks


def describe(ex, ey, dead_px=25):
    """给日志用的一句话（"往右/左 + 上/下"），不参与判据。"""
    parts = []
    if abs(ex) > dead_px:
        parts.append("右(东)" if ex > 0 else "左(西)")
    if abs(ey) > dead_px:
        parts.append("下(南)" if ey > 0 else "上(北)")
    return "+".join(parts) if parts else "已在死区内"


# ══════════════════════════════════════════════════════════════════════
#  ★★ 每局方向自校准（2026-09-30 昼，修 run 3 真机事故）★★
# ══════════════════════════════════════════════════════════════════════
#  事故形状（`logs/run_v2.log` 16:24，证据 `logs/_mapref/run3_vectors.py`）：
#    `keys_for` 按"W=正东"发键，但那一局 W 实际朝**东偏北 34°**（最小二乘反解，
#    前 11 拍干净样本）。于是脚本以为自己在一路向东，其实在斜向东北：
#      第一次尝试卡死在 base(953, 458)，重试后卡死在 base(953, 501)
#      —— **去平移后是同一个世界点**（地图视窗平移 (0,+43) 已扣除），不是偶发。
#    而 POC（9/30 凌晨）四方向标定是**正交**的（W 与 D 差 89.9°），W 朝东偏南 9.6°。
#    两局同一个键差了 43° ⇒ **W 的方向 = 相机前方，不是地图固定轴**；
#    相机在本局开图前刚被 `EnterGate` 转过（`对齐大门：转 -3/+16/-2/+10`）。
#  ⇒ 结论：`KEY_AXIS` 不能当固定事实。本段给出"**就地量出本局向量再选键**"的纯函数，
#    由 `EntryNode._calib_tick` 在**开图后**喂实测向量；量不出来就回退 `keys_for`
#    （`vec_w=None` ⇒ 与改动前**逐字节等价**，D006）。
#  ⚠️ 为什么不干脆"朝目标转视角再按 W"：用户 2026-09-30 明令
#    「**打开地图时不能移动视角**」，而这段全程开着图（`MapWalker` 的硬约束）。
#     所以只能靠**挑按键组合**逼近目标方向，不能靠转相机。

# 8 个按键组合 = (forward, strafe) 的非零取值（forward: +1=w/−1=s；strafe: +1=d/−1=a）
_COMBOS = tuple((f, s) for f in (-1, 0, 1) for s in (-1, 0, 1) if (f, s) != (0, 0))


def combo_keys(forward, strafe):
    """(forward, strafe) → 键列表（**纯函数**，只产出 WASD）。"""
    keys = []
    if forward > 0:
        keys.append("w")
    elif forward < 0:
        keys.append("s")
    if strafe > 0:
        keys.append("d")
    elif strafe < 0:
        keys.append("a")
    return keys


def combos_for(vec_w, vec_d):
    """由实测向量生成 (键列表, 单位方向) 的 8 个候选。

    `vec_w` = 按住 W 一拍的地图位移；`vec_d` = 按住 D 一拍的位移。

    ★ **恒定速度模型**：真机实测斜走**不会更快** ——
      run 3 里 `w` 单键 28.1px/拍、`w+d` 27.4px/拍（`logs/_mapref/run3_vectors.py`），
      POC 亦然。所以"方向"由 `前/右` 的**合成再归一化**决定，长度不参与比较。
      若改用"向量直接相加"，双键组合会被算得更长而**被错误地优先**。
    ⚠️ 该模型只用来**选方向**，不当"会走多远"的承诺 ——
       本模块仍旧**不做速度前馈**，只做"误差 → 按键"的纯闭环。
    """
    ux, uy = _unit(vec_w)
    rx, ry = _unit(vec_d)
    out = []
    for f, s in _COMBOS:
        vx = f * ux + s * rx
        vy = f * uy + s * ry
        n = math.hypot(vx, vy)
        if n <= 0:
            continue
        out.append((tuple(combo_keys(f, s)), (vx / n, vy / n)))
    return out


def _unit(v):
    n = math.hypot(float(v[0]), float(v[1]))
    if n <= 0:
        raise ValueError("向量长度为 0，不能归一化")
    return float(v[0]) / n, float(v[1]) / n


def right_of(vec_w):
    """由"前方"推"右方"：地图 y 向下，右 = 前旋转 +90°（atan2 意义）⇒ (x,y)→(−y,x)。

    依据（两个独立数据集，别再凭感觉改符号）：
      · POC 四方向标定 `w=(+77,+13)` → 本式给 `(−13,+77)`，实测 `d=(−13,+78)` ✔
      · run 3 实测：本式预测 `w+d` 方向 **+11.0°**，实测 **+9.8°** ✔
        （`logs/_mapref/run3_vectors.py`）
    ⚠️ 为什么不能"用最小二乘从 `w`/`w+d` 反解 d"：**斜走有约 0.72 的速度惩罚**
       （实测 |w|=26.4px，|w+d|=27.0px；等速正交本应 ~37px），线性叠加模型会把
       这个惩罚全压到 `d` 上 ⇒ 解出 `d` 与 `w` 夹角 149.9°（物理上不可能）。
       方向推导必须走**正交模型**，别用线性回归。
    """
    return (-float(vec_w[1]), float(vec_w[0]))


def left_of(vec_d):
    """`right_of` 的逆：由"右方"推"前方" ⇒ (x,y)→(y,−x)。"""
    return (float(vec_d[1]), -float(vec_d[0]))


def resolve_vectors(w_measured, d_measured, min_px=6.0, angle_tol_deg=25.0):
    """两拍标定读数 → `(vec_w, vec_d, note, ok)`；**正交模型兜住单边失败**。

    优先级（每一步都在 `note` 里留痕，诊断时先看它）：
      ① 两者都够长 且 夹角在 `90° ± angle_tol_deg` 内 → **都用实测值**；
      ② 两者都够长 但 夹角不对 → 信 `w`，`d = right_of(w)`（判实测 `d` 被挡/被污染）；
      ③ 只有 `w` 够长 → `d = right_of(w)`；
      ④ 只有 `d` 够长 → `w = left_of(d)`；
      ⑤ 都不够长 → `(None, None)` ⇒ 调用方回退 `keys_for`（D006：行为不变）。

    ⚠️ 为什么夹角不对时信 `w` 而不是信 `d`：`w` 是**前进**，几乎总会先被试按；
      而 `d` 的实测在真机上更容易被"贴墙/贴栅栏"吃掉半个分量（run 3 就是）。
    ⚠️ 返回的向量**只用来选方向**，不承诺步长（见 `combos_for` 的恒定速度模型）。
    """
    w_ok = _big_enough(w_measured, min_px)
    d_ok = _big_enough(d_measured, min_px)
    if w_ok and d_ok:
        gap = _angle_between(w_ok, d_ok)
        if abs(gap - 90.0) <= float(angle_tol_deg):
            return w_ok, d_ok, ("双键实测均有效且正交（夹角 %.0f°）" % gap), True
        return w_ok, right_of(w_ok), (
            "双键实测夹角 %.0f° 偏离 90°（>%.0f°）⇒ 判 D 被遮挡/污染，"
            "按正交模型取 right_of(W)" % (gap, angle_tol_deg)), True
    if w_ok:
        return w_ok, right_of(w_ok), (
            "只测到 W（D 位移 %.1fpx 不足 %.0f）⇒ D 取 right_of(W)"
            % (_len(d_measured or (0, 0)), min_px)), True
    if d_ok:
        return left_of(d_ok), d_ok, (
            "只测到 D（W 位移 %.1fpx 不足 %.0f）⇒ W 取 left_of(D)"
            % (_len(w_measured or (0, 0)), min_px)), True
    return None, None, (
        "两键位移都不足 %.0fpx（W %s，D %s）⇒ 本局不标定，回退固定映射"
        % (min_px, _fmt(w_measured), _fmt(d_measured))), False


def _len(v):
    return math.hypot(float(v[0]), float(v[1]))


def _angle_between(a, b):
    """两个向量的夹角（度，0~180；含符号方向无关紧要）。"""
    na, nb = _len(a), _len(b)
    if na <= 0 or nb <= 0:
        return 0.0
    cos = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / (na * nb)))
    return math.degrees(math.acos(cos))


def fit_vectors(w_delta, d_delta, min_px=6.0):
    """**兼容旧签名的薄封装**：等价于 `resolve_vectors` 的前两个返回值 + note。

    ⚠️ 保留它只为了不让既有调用点一次性全改；新代码请直接用 `resolve_vectors`
       （它多给一个 `ok`，调用方不必拿 `None` 反推）。
    """
    vw, vd, note, _ok = resolve_vectors(w_delta, d_delta, min_px=min_px)
    return vw, vd, note


def _big_enough(delta, min_px):
    """够长才算有效。⚠️ 必须显式查 `isfinite`：`nan < 6.0` 是 **False**，
    只写 `hypot < min_px` 会让 NaN 一路混进选键逻辑（本班实测踩到）。"""
    if delta is None:
        return None
    x, y = float(delta[0]), float(delta[1])
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    if math.hypot(x, y) < float(min_px):
        return None
    return (x, y)


def plan_keys(ex, ey, vec_w=None, vec_d=None, dead_px=25.0, key_map=None):
    """误差 `(ex, ey)` → 这一拍该按的键。**给了实测向量就走自校准路径**。

    自校准路径：8 个组合的**单位方向**里挑与"指向目标"夹角最小者（点积最大）。
    ⚠️ 这条路径**刻意不用 `dead_px`**：方向选择不需要死区，收敛由调用方的
       `arrive_px` 负责；而**逐轴死区恰恰会关掉纠偏** ——
       run 3 就是这样漂的：`dead_px=9` 一进死区就不再按 D，只剩朝东北 34° 的 W，
       y 一路漂到墙缝口北沿卡死（详见模块顶部 run 3 事故记录）。

    ⚠️ `vec_w is None`（标定失败 / 老工具）⇒ **完全退回 `keys_for`**，行为不变。
    """
    if vec_w is None or vec_d is None:
        return keys_for(ex, ey, dead_px, key_map)
    norm = math.hypot(ex, ey)
    if norm <= 0:
        return []
    ux, uy = ex / norm, ey / norm
    best_keys, best_dot = None, None
    for keys, (vx, vy) in combos_for(vec_w, vec_d):
        dot = vx * ux + vy * uy          # = cos(夹角)；8 个组合等速，比方向即可
        if best_dot is None or dot > best_dot:
            best_keys, best_dot = keys, dot
    # 最优组合的点积也可能 ≤ 0（目标在 8 个方向的反向扇面里）——仍返回它，
    # 由调用方的卡死判据去发现"真的走不动"，而不是在这里静默不按键（那就是干等）。
    return list(best_keys or [])


def key_quant_residual_deg(ex, ey, vec_w):
    """目标方向相对 **8 向键位**的量化残差（0~22.5°，纯函数，便于回归）。

    8 个组合的方向 = 相机基 (vec_w, right_of(vec_w)) 的 0°/±45°/±90°/±135°/180°。
    目标正好落在这 8 条线上 ⇒ 残差 0；落在两条线正中间 ⇒ 残差 22.5°（最坏）。

    ── 为什么需要它（`journal_20261205_230916.log` 23:11:36~39）─────────────
      相机残留 −19°（`W=(+35,-12)`）时，向东的目标只能用 `w`（偏 −19°）或
      `d+w`（偏 −64°）近似 ⇒ 每拍都有 ~19° 的系统性侧向误差；2 秒 `a+w` 把 y
      从 653 冲到 512、越过目标 568 整整 56px，随后被判「目标在身后 128°」。
      残差大 ⇒ **单拍必须缩短**（误差 ∝ 步长），否则"直走"必然变成锯齿+过冲。

    返回 `None` = 输入不可用（调用方按旧行为）。
    """
    if vec_w is None:
        return None
    try:
        wx, wy = float(vec_w[0]), float(vec_w[1])
        tx, ty = float(ex), float(ey)
    except (TypeError, IndexError, ValueError):
        return None
    wn = math.hypot(wx, wy)
    tn = math.hypot(tx, ty)
    if wn <= 0 or tn <= 0 or not (math.isfinite(wn) and math.isfinite(tn)):
        return None
    cross = (wx * ty - wy * tx) / (wn * tn)     # >0 = 目标在相机右侧（同 turn 符号）
    dot = (wx * tx + wy * ty) / (wn * tn)
    bearing = math.degrees(math.atan2(cross, dot))   # -180~180，右正左负
    return abs(bearing - 45.0 * round(bearing / 45.0))


def backward_turn_plan(ex, ey, keys, vec_w, vec_d=None, *, enabled=True,
                       deg_threshold=120.0, max_deg=180.0,
                       turns_used=0, max_per_node=2, turn_available=True):
    """**目标在身后**：这一拍该不该改成"先转镜头"（纯函数，便于回归）。

    触发条件（三条同时成立；任何一条不成立都返回原组合，D006 回退旧行为）：
      ① 本拍 `plan_keys` 给出的组合含 `s`（= 要倒着走/倒退）；
      ② 「目标方向 vs 当前 `vec_w`」夹角 **>** `deg_threshold`（默认 120°）；
      ③ 本节点已转 `turns_used` < `max_per_node`，且转向原语可用
         （`ctx.motion.turn_deg` 存在 + `turn_ready=True`）。

    返回 dict：
      · `turn`     是否该转；
      · `deg`      要转的角度（带符号；`+` = 右转/顺时针，与 `KeyMotion.turn` 同）；
      · `keys`     本拍要发的键（该转时恒为 `[]` —— **绝不发 s**）；
      · `angle`    目标方向与 `vec_w` 的夹角（0~180，日志用）；
      · `reason`   判定理由（日志用）。

    ── 为什么是"先转镜头"而不是"选个斜的 s 组合" ───────────────────────────
      事故（`journal_20261205_174437.log` 17:47:16~17:47:28）：相机朝东
      （`W=(+37,-0)`），目标在正后方 ⇒ `plan_keys` 只能选 `s`（或其斜组合）。
      游戏里 `s` = **倒退走**：速度慢、视野背对前进方向，随后在 (850,510)
      连做 2 次绕障才过。正解是**先把镜头转到目标方向**，再用 `w` 正常走。

    ── 角度符号怎么定（地图 y 向下，右 = 前旋转 +90°，见 `right_of`）──
      `cross = wx * ty - wy * tx`：> 0 表示目标在相机**右侧**（+vec_d 一侧）
      ⇒ 右转（`turn_deg` 正方向）；< 0 左转。恰好正后方（cross≈0）按右转处理
      （180° 两边等价，取符号恒定便于复现）。
      ⚠️ 只依赖 `vec_w`：`vec_d` 由 `resolve_vectors` 保证与 `vec_w` 正交（或
         `right_of(vec_w)`），再用实测 `vec_d` 求符号只会把标定误差引进来。
    """
    out = dict(turn=False, deg=0.0, keys=list(keys or []), angle=0.0, reason="")
    if not enabled:
        out["reason"] = "backward_turn_enabled=False → 按旧组合"
        return out
    if "s" not in (keys or ()):
        out["reason"] = "组合不含 s，无需转身"
        return out
    if vec_w is None or vec_d is None:
        out["reason"] = "未标定轴向（vec_w/vec_d 缺失）→ 按旧组合"
        return out
    try:
        wx, wy = float(vec_w[0]), float(vec_w[1])
        tx, ty = float(ex), float(ey)
    except (TypeError, IndexError, ValueError):
        out["reason"] = "向量/误差不可用 → 按旧组合"
        return out
    wn = math.hypot(wx, wy)
    tn = math.hypot(tx, ty)
    if wn <= 0 or tn <= 0 or not (math.isfinite(wn) and math.isfinite(tn)):
        out["reason"] = "零向量 → 按旧组合"
        return out
    ux, uy = wx / wn, wy / wn
    angle = math.degrees(math.acos(max(-1.0, min(1.0, ux * tx / tn + uy * ty / tn))))
    out["angle"] = angle
    if angle <= float(deg_threshold) + 1e-9:
        out["reason"] = "目标夹角 %.0f° ≤ %.0f° → 按旧组合" % (angle, float(deg_threshold))
        return out
    if int(turns_used) >= int(max_per_node):
        out["reason"] = "本节点已转 %d/%d 次 → 回退按旧组合" % (
            int(turns_used), int(max_per_node))
        return out
    if not turn_available:
        out["reason"] = "转向原语不可用（turn_deg 缺失 / turn_ready=False）→ 回退按旧组合"
        return out
    cross = ux * ty - uy * tx
    sign = 1.0 if cross >= 0 else -1.0
    deg = sign * min(angle, float(max_deg))
    if abs(deg) < 1e-9:
        out["reason"] = "转身角为 0 → 按旧组合"
        return out
    out.update(turn=True, deg=deg, keys=[],
               reason="目标在身后 %.0f°（>%.0f°）且 plan 选了 s ⇒ 先转镜头 %+.0f°"
                      % (angle, float(deg_threshold), deg))
    return out


def plan_escape(vec_w, vec_d, toward):
    """**卡住时**该往哪一侧试（纯函数）：把目标方向投影到本局的 (前, 右) 基上。

    返回 `(键列表, 理由)`；`toward` 是**单位**目标方向（地图坐标，y 向下为正）。

    ── 为什么需要它（2026-09-30 18:37 真机，本班第一次跑到自校准）──────────
    第一轮真机在 base(1051,593) 连续 **4 拍零位移**，第四拍触发卡死判据
    （`EntryNode` 原设计是"停止，不盲目侧移穿墙"）⇒ 节点失败、本局白跑。
    但同一次真机的**受控四方向实验**（`logs/_mapref/f2_calib.json`）给出两条
    硬事实，把"该不该绕障"翻了过来：
      · **斜走合成模型成立**：`w+d` 实测 +53.4° vs 两轴单位向量相加预测 +53.0°
        （差 **0.4°**）；`w+a` 实测 −39.6° vs 预测 −37.0°（差 **2.6°**）。
        ⇒ 当时选键（`w+a`，想往北纠偏）**方向本来就对**，卡死的原因是**障碍**
          —— 所以修的方向必须是"绕"。
      · **斜走几乎没有速度惩罚**：实测斜走长/单键长 ≈ **0.95~0.98**
        ⇒ 横向挪一步是**便宜的**（早前 run 3 推的 0.72 是撞墙残值）。
    ⚠️ 本函数**只挑候选**，不保证走得通 —— 能否移动由调用方**复读位置**验证
       （`EntryNode._escape_tick`）。这是 D008「不盲点」：先试、再看结果。
    """
    uf = _unit(vec_w)
    ur = _unit(vec_d)
    tx, ty = float(toward[0]), float(toward[1])
    n = math.hypot(tx, ty)
    if n <= 0:
        return None, "目标方向为零向量"
    tx, ty = tx / n, ty / n
    fwd = tx * uf[0] + ty * uf[1]
    right = tx * ur[0] + ty * ur[1]
    if abs(right) < 0.05:
        return None, "目标与当前前方几乎共线（前%+.2f/右%+.2f），无侧向可分" % (fwd, right)
    keys = ["d"] if right > 0 else ["a"]
    return keys, ("目标在基下 前%+.2f/右%+.2f ⇒ 压向 %s 侧绕" % (fwd, right, keys[0]))


def escape_candidates(vec_w, vec_d, cur_keys, toward, backing=False, pull=None):
    """卡住时的**候选序列**（纯函数）：先原方向、再目标侧切线、再反侧、再后退。

    顺序有意固定 —— **不要一卡住就换向**：有时只是那一拍慢/被瞬时挡住。
    返回 `[[键...], ...]`，调用方按序试，**试完复读位置**才决定下一个。

    ★★ 2026-10-03 新增 `pull`（用户拍板方案 A：贴墙角时先朝开口中心拉）★★
      事故形状（`logs/_p8.stdout.log`，`tools/diag_entry_stuck.py` 量出真因）：
        角色贴在**内墙开口上沿的墙角**（`base(952,458)`，墙底 457、开口 458~559），
        候选序列 [原方向, 侧切, 反侧切] 全都**贴着墙蹭**：w/a/d 各自"动了几 px"
        都被判"奏效"，可**一步都没离开墙角**，5 轮后诚实 abort。
      ⇒ 给一个 `pull` 方向（= 朝开口中心 `base y≈508`），把**朝它走**的候选排最前：
        墙角类卡死的正解是先退到开口轴线上，再向东穿，不是贴墙蹭。
      ⚠️ `pull=None` ⇒ **逐字节回到旧行为**（D006）。
      ⚠️ 只调**顺序**，不新增/删除候选 —— 现有钉子（候选集、backing 语义）都不会红。

    ★★ 2026-10-01 新增「后退」候选与 `backing` 开关 ★★
      需求源头（用户 2026-10-01 原话）：
        「**但凡后退多一点再对准朝向就绕障成功了**」
      事故形状（`logs/_speed.log` 00:16~00:21，同一局重复约 20 轮）：
        角色卡在 `base(948,565)` 的**墙角**上，候选序列只有 `[原方向, 侧切, 反侧切]`，
        侧切两根都**贴着墙滑**（沿墙南北向滑动 16~21px）—— 那些位移在"动没动"
        的意义上都算成功，却**一步都没离开墙角**。最终耗尽步数上限。
      ⇒ 加一个「**沿来路后退**」（`cur_keys` 取反）：
        墙角类卡死的正解是**先退开**再换角度，而不是贴着墙蹭。

      ⚠️ `backing=False` ⇒ **逐字节回到旧行为**（不加后退候选，D006 灰度）。
         生产端由 `EntryNode` 在"**同一位置反复卡死**"时才置 `True`
         （判据见 `entry_node._escape_tick` 的 `revisit`），
         而不是每次都加 —— 免得"只慢了一拍"的瞬时卡顿被过度反应。
    """
    out = []
    # ★ A（2026-10-03）：先朝 `pull`（开口中心方向）拉 —— **只调顺序，不增删候选**，
    #   现有钉子（候选集 / backing 语义）都不会红；`pull=None` 时这条一行都不进。
    if pull is not None and vec_w is not None and vec_d is not None:
        pk, _why = plan_escape(vec_w, vec_d, (float(pull[0]), float(pull[1])))
        if pk:
            out.append(pk)
    cur = list(cur_keys or [])
    #   ⚠️ `cur not in out` 这个去重只在 pull 生效时才有意义（pull 为空时 `out` 是空的，
    #      条件恒真 ⇒ 与旧行为逐字节一致）。挡的是"pull 方向恰好等于原方向"时重复。
    if cur and cur not in out:
        out.append(cur)
    toward = (float(toward[0]), float(toward[1]))
    if vec_w is not None and vec_d is not None:
        for sign in (1.0, -1.0):
            ks, _why = plan_escape(vec_w, vec_d, (toward[0] * sign, toward[1] * sign))
            if ks and ks not in out:
                out.append(ks)
    if len(out) <= 1:
        # 没标定（或目标共线）→ 退回固定映射下的两向侧移
        for k in ("a", "d"):
            if [k] not in out:
                out.append([k])
    if backing:
        # 「沿来路后退」= 当前前进键取反（w↔s、a↔d）。放在**最后**：
        # 先试"绕"，都绕不动才退 —— 退开是成本最高的动作（要走两遍）。
        back = []
        for k in cur:
            back.append({"w": "s", "s": "w", "a": "d", "d": "a"}.get(k, k))
        back = sorted(set(back))
        if back and back not in out:
            out.append(back)
    return out


def _fmt(v):
    return "未测" if v is None else "%+.0f,%+.0f" % (v[0], v[1])


def vector_report(vec_w, vec_d):
    """给日志用：两个向量的方向与长度（诊断时**先看这行**，别再靠猜）。"""
    def one(name, v):
        if v is None:
            return "%s=未标定" % name
        return "%s=(%+.0f,%+.0f) 长%.0f 角%+.0f°" % (
            name, v[0], v[1], math.hypot(*v),
            math.degrees(math.atan2(v[1], v[0])))
    return " ".join([one("W", vec_w), one("D", vec_d)])


# ══════════════════════════════════════════════════════════════════════
#  Step 4（P3）：**1–2 步动态轴向反解** + 夹角反向判据（纯函数）
# ══════════════════════════════════════════════════════════════════════
#  背景（MEMORY §3.3 已证伪 ❌「WASD 不是世界轴固定」）：
#    进图 / 关图重开 / 开箱拾取打怪后，相机朝向都会变 ⇒ 旧 `vec_w/vec_d` 全部作废。
#    旧 `EntryNode._calib_tick` 要 **两拍探针（先 W 再 D）** 才反解；
#    本段给出**单拍反解**：只要知道这一拍按了哪些键、位移是多少，
#    就能从「键组合的本地角」直接扣出相机前方角 theta，1 步收敛。
#
#  数学（地图 y 向下，右 = 前旋转 +90°）：
#    f = ("w" in keys) - ("s" in keys)；s = ("d" in keys) - ("a" in keys)
#    local = atan2(s, f)        # 键组合相对 W 的本地角（w=0°, d=90°, w+d=45°…）
#    alpha = atan2(dy, dx)      # 实测世界角
#    theta = alpha - local      # 相机前方角
#    vec_w = L * (cos theta, sin theta)，vec_d = right_of(vec_w)
#  ⚠️ 这条公式假设「恒定速度模型」（斜走不会更快）——`combos_for` 已用同一假设，
#     真机 POC/run3 两组数据都验证过（MEMORY §3.2）。

def _signs(keys):
    """WASD 键列表 → `(forward, strafe)`（各取 -1/0/+1；其它键忽略）。"""
    ks = list(keys or ())
    f = (1 if "w" in ks else 0) - (1 if "s" in ks else 0)
    s = (1 if "d" in ks else 0) - (1 if "a" in ks else 0)
    return f, s


def _delta_xy(actual_delta):
    """位移归一成有限浮点二元组；NaN/Inf/None ⇒ None。"""
    if actual_delta is None:
        return None
    try:
        dx, dy = float(actual_delta[0]), float(actual_delta[1])
    except (TypeError, IndexError, ValueError):
        return None
    if not (math.isfinite(dx) and math.isfinite(dy)):
        return None
    return dx, dy


def predicted_unit_vector(keys, vec_w, vec_d):
    """按 `combos_for` 的恒定速度模型，算 `keys` 的**单位**预测位移方向。

    返回 `(ux, uy)`；无按键 / 未标定 / 零向量 ⇒ `None`。
    """
    if vec_w is None or vec_d is None:
        return None
    f, s = _signs(keys)
    if f == 0 and s == 0:
        return None
    try:
        ux, uy = _unit(vec_w)
        rx, ry = _unit(vec_d)
    except ValueError:
        return None
    vx, vy = f * ux + s * rx, f * uy + s * ry
    n = math.hypot(vx, vy)
    if n <= 0 or not math.isfinite(n):
        return None
    return vx / n, vy / n


def movement_angle_error_deg(keys, actual_delta, vec_w, vec_d):
    """预测方向 vs 实测位移的夹角（0°~180°）；无法判定 ⇒ `None`。"""
    pred = predicted_unit_vector(keys, vec_w, vec_d)
    delta = _delta_xy(actual_delta)
    if pred is None or delta is None:
        return None
    moved = math.hypot(delta[0], delta[1])
    if moved <= 1e-9:
        return None
    cos = (pred[0] * delta[0] + pred[1] * delta[1]) / moved
    cos = max(-1.0, min(1.0, cos))
    return math.degrees(math.acos(cos))


def is_reverse_movement(keys, actual_delta, vec_w, vec_d, angle_deg=120.0,
                        min_moved_px=25.0):
    """夹角反向判据（HANDOFF ⑰ 544 段实测精度 97%）。

    返回 `(is_reverse, info)`；info 恒含 `moved_px / angle_err_deg / predicted`，
    `moved < min_moved_px` 或方向不可判时 **is_reverse=False**（防单帧抖动）。
    """
    delta = _delta_xy(actual_delta)
    moved = math.hypot(delta[0], delta[1]) if delta is not None else 0.0
    angle = movement_angle_error_deg(keys, actual_delta, vec_w, vec_d)
    info = {
        "moved_px": float(moved),
        "angle_err_deg": angle,
        "predicted": predicted_unit_vector(keys, vec_w, vec_d),
    }
    reverse = (delta is not None and moved >= float(min_moved_px)
               and angle is not None and angle >= float(angle_deg))
    return bool(reverse), info


def infer_vectors_from_step(keys, actual_delta, min_px=10.0):
    """**单拍反解** `(vec_w, vec_d)`：见本段顶部公式。

    `keys` 为这一拍发出的 WASD 组合，`actual_delta` 为同一拍实测位移。
    返回 `((wx, wy), (dx, dy))`；无按键 / 位移不足 / NaN ⇒ `(None, None)`。
    """
    f, s = _signs(keys)
    if f == 0 and s == 0:
        return None, None
    delta = _delta_xy(actual_delta)
    if delta is None:
        return None, None
    dx, dy = delta
    length = math.hypot(dx, dy)
    if length < float(min_px) or length <= 0:
        return None, None
    alpha = math.atan2(dy, dx)
    local = math.atan2(s, f)
    theta = alpha - local
    vec_w = (length * math.cos(theta), length * math.sin(theta))
    return vec_w, right_of(vec_w)



class MapWalker:
    """**开着地图**的闭环走位器：读 `MapReader.player` → 按键 → 复读，直到到位。

    用法（调用方只管给目标）：
        w = node_nav.walker(log=print)
        r = w.walk_to(ctx, act, target=(1155, 509))
        # r = {"ok": bool, "steps": n, "reason": str, "hist": [...]}

    ⚠️ **图开着期间绝不发"转向"**（用户：「打开地图时不能移动视角」）——
       本模块只发 `key_down/key_up`（WASD），**一次 turn/tap 都不发**。
       这也顺带绕开了"拖动落在开着的地图上 → 把地图划到最左边"那个老症状
       （见 `core/nav.py::_close_map` 的注释）。
    ⚠️ 无论成功失败，**图一定要关**：地图是不透明覆盖层，留着会让后续所有
       **固定屏位**判据（道具槽 / 负重 / 门提示）读到地图 UI（真机踩过）。
    """

    def __init__(self, cfg=None, log=None):
        c = dict(cfg or getattr(config, "NODE_NAV", {}) or {})
        self.arrive_px = float(c.get("arrive_px", 40.0))
        self.dead_px = float(c.get("dead_px", 25.0))
        self.step_sec = float(c.get("step_sec", 1.2))
        self.settle_sec = float(c.get("settle_sec", 0.35))
        self.max_steps = int(c.get("max_steps", 24))
        self.max_miss = int(c.get("max_miss", 3))
        self.stuck_steps = int(c.get("stuck_steps", 4))
        self.stuck_px = float(c.get("stuck_px", 3.0))
        self.max_sec = float(c.get("max_sec", 90.0))
        # ★ 换向"绕开障碍"用的侧移（真机室外有石头/栅栏）：
        #   连续走不动时，不是死等，而是**垂直方向挪一步**再试（见 _walk）。
        self.sidestep_sec = float(c.get("sidestep_sec", 1.0))
        # ★★ 2026-10-01（用户真机反馈"室外走一步停一步"）：**行进间复读**模式。
        #   旧行为（`continuous=False`）= 「按住 0.8s → finally 松键 → settle 0.35s →
        #   重抓帧读图 → 再按」⇒ W 占空比只有 ~45%，走一步停一步。
        #   新行为（True）= **按住不松**，每拍重抓帧复读地图，方向不变就继续按，
        #   方向变了才换键（复用 `KeyMotion.move` 的"只在变化时发事件"）。
        #   精度不受影响（还是每拍都读到玩家坐标、都在收敛），只是**不再每步松键**。
        #   ⚠️ **可回退**：`continuous=False` → 旧行为一字不变（D006）。
        self.continuous = bool(c.get("continuous", True))
        self.key_map = dict(c.get("key_map") or {})
        self.log = log
        self._pending_keys = set()
        # ★★ 本局实测的按键→地图位移向量（`EntryNode` 标定后塞进来）。
        #   `None` ⇒ `plan_keys` 自动回退 `keys_for`（行为一个字节不变，D006）。
        self.vec_w = None
        self.vec_d = None
        # Step 4：反向/回退自愈的观测状态（`observe_step` 维护）。
        #   ⚠️ 只增属性，不动 `__init__` 位置参数与既有语义（D006）。
        self._reverse_streak = 0
        self._best_target_dist = None
        self._best_target_xy = None
        # 标定用：探针秒数（要够长才量得准，但也要短到不浪费时间）
        self.probe_sec = float(c.get("probe_sec", 0.60))


    # ---------------- 选键（唯一的入口：标定过就用实测向量）----------------
    def set_vectors(self, vec_w, vec_d):
        """登记本局实测的按键向量；**两个都给不全就当没标定**（回退 `keys_for`）。

        ⚠️ 为什么"缺一个就整体作废"：`plan_keys` 的自校准路径要 `vec_w` 与 `vec_d`
           同时非 None 才启用（见其 docstring）；只塞一半会让调用方以为"已标定"。
        """
        if vec_w is None or vec_d is None:
            self.vec_w = None
            self.vec_d = None
            return False
        self.vec_w = (float(vec_w[0]), float(vec_w[1]))
        self.vec_d = (float(vec_d[0]), float(vec_d[1]))
        # 新向量=新坐标系：旧的反向连击必须清零，否则会拿旧账误触发自愈。
        self._reverse_streak = 0
        return True

    def invalidate_vectors(self, reason=""):
        """作废本局实测向量（关图重开 / 反向自愈时**必须**先丢旧朝向）。

        ⚠️ 只清向量 + 反向计数，不动 `arrive_px` 等走位参数；
           `plan()` 会自动回退 `keys_for`（D006 行为不变）。
        """
        self.vec_w = None
        self.vec_d = None
        self._reverse_streak = 0
        self._best_target_dist = None
        self._best_target_xy = None
        if self.log and reason:
            self.log("[节点导航] 作废轴向标定：%s" % reason)

    def observe_step(self, keys, prev_xy, curr_xy, target_xy=None, *,
                     reverse_angle_enabled=True, reverse_angle_deg=120.0,
                     reverse_min_moved_px=25.0, reverse_confirm_steps=2,
                     walk_regress_dist=90.0):
        """单拍观测：**并列**评估「夹角反向」与「距离回退」，给出是否触发自愈。

        返回 `{"moved_px", "angle_err_deg", "angle_reverse", "dist_regress",
                "reverse_streak", "trigger_heal"}`（另附 dist_now/best 供日志）。
        `reverse_angle_enabled=False` ⇒ 只用 `walk_regress_dist`（D006 回退口）。
        """
        prev = _delta_xy(prev_xy)
        curr = _delta_xy(curr_xy)
        moved = (math.hypot(curr[0] - prev[0], curr[1] - prev[1])
                 if prev is not None and curr is not None else 0.0)
        delta = ((curr[0] - prev[0], curr[1] - prev[1])
                 if prev is not None and curr is not None else None)
        angle = movement_angle_error_deg(keys, delta, self.vec_w, self.vec_d)
        reverse = (bool(reverse_angle_enabled)
                   and is_reverse_movement(keys, delta, self.vec_w, self.vec_d,
                                           angle_deg=reverse_angle_deg,
                                           min_moved_px=reverse_min_moved_px)[0])
        if reverse:
            self._reverse_streak += 1
        else:
            self._reverse_streak = 0

        dist_now = None
        best = None
        regress = False
        target = _delta_xy(target_xy)
        if target is not None and curr is not None:
            # 目标换了（新路点）就重置历史最小距离，别拿上一段的记录诬告回退。
            if self._best_target_xy is not None and math.hypot(
                    target[0] - self._best_target_xy[0],
                    target[1] - self._best_target_xy[1]) > 8.0:
                self._best_target_dist = None
            if self._best_target_xy is None or self._best_target_dist is None:
                self._best_target_xy = target
                self._best_target_dist = math.hypot(curr[0] - target[0],
                                                   curr[1] - target[1])
            dist_now = math.hypot(curr[0] - target[0], curr[1] - target[1])
            best = float(self._best_target_dist)
            if dist_now < best:
                best = dist_now
                self._best_target_dist = dist_now
            regress = (dist_now - best) >= float(walk_regress_dist)

        trigger = bool(regress) or (self._reverse_streak >= int(reverse_confirm_steps))
        return {
            "moved_px": float(moved),
            "angle_err_deg": angle,
            "angle_reverse": bool(reverse),
            "dist_regress": bool(regress),
            "reverse_streak": int(self._reverse_streak),
            "trigger_heal": trigger,
            "dist_now": dist_now,
            "dist_best": best,
        }

    def plan(self, ex, ey, dead_px=None):
        """误差 → 这一拍的键列表。**标定过走 `plan_keys`，否则与改动前逐字节相同**。

        ⚠️ 死区语义：自校准路径**刻意不设死区**（见 `plan_keys` docstring），
           回退路径沿用传进来的 `dead_px`。
        ⚠️ 自校准路径下"两轴都在死区"的空列表不会再出现（它按方向选，误差非零就有键），
           所以原来那段"只修最长轴"的补丁只对回退路径有意义 —— 保留原样。
        """
        dead = self.dead_px if dead_px is None else float(dead_px)
        if self.vec_w is None or self.vec_d is None:
            keys = keys_for(ex, ey, dead, self.key_map)
            if not keys:
                # 两轴都在死区、却没满足 arrive_px（对角线差）→ 只修最长的那轴
                full = keys_for(ex, ey, 0.0, self.key_map)
                if not full:
                    # ★★★ 2026-10-19：**零误差防御**（ex=ey=0 ⇒ 无键可按）。
                    #   真机 _s17 后的回归实锤：『站着被拒』拍 + 吸附把目标吸到
                    #   玩家脚下 ⇒ dist=0 却没走到达推进（被推进确认拒了）⇒
                    #   落到这里 ⇒ 旧代码 `[0]` 对空列表 IndexError。
                    #   语义：误差为零这一拍**没有键可按**，返回空列表交由上层
                    #   （到达/卡死判据本来就会处理重合的情形）。
                    return []
                keys = [full[0 if abs(ex) >= abs(ey) else -1]]
            return keys
        return plan_keys(ex, ey, self.vec_w, self.vec_d, dead_px=dead,
                         key_map=self.key_map)


    # ---------------- 对外入口 ----------------
    def walk_to(self, ctx, act, target, reader=None, open_map=True, close_map=True,
                stop_check=None, arrive_px=None, max_steps=None, step_sec=None,
                max_diverge_steps=0):
        """从当前位置走到地图坐标 `target=(x, y)`。返回结果字典。

        target 可为本次开图内的 tuple，或 callable(frame,map_read) 返回同帧坐标。
        返回 `{"ok":bool, "steps":int, "reason":str, "hist":[(x,y)...], "dist":float}`。
        `ok=False` 时 `reason` 说明原因（读不到玩家 / 卡死 / 超时 / 开图失败）——
        **调用方必须按失败处理**（别当成"到了"）。

        ⚠️ `arrive_px` / `max_steps` / `step_sec` 默认 `None` ⇒ 用实例配置
           （行为逐字节不变，D006）。**门外逼近必须三个都传**：
             · 实例 `arrive_px=40` 比 `door_approach_px=16` 还大 ⇒ 目标一设好就
               "已到达"，`steps=0` 一步不走（真机第 6 局形状）；
             · 实例 `step_sec=1.2` 每拍走 ~39px，对 16px 的小步是**越冲**（会撞门框）。
        """
        from core import hud as _hud
        from core import nav as _nav

        arrive = self.arrive_px if arrive_px is None else float(arrive_px)
        steps_cap = self.max_steps if max_steps is None else int(max_steps)
        pulse_sec = self.step_sec if step_sec is None else float(step_sec)
        rd = reader if reader is not None else _hud.MapReader()
        res = {"ok": False, "steps": 0, "reason": "", "hist": [], "dist": None,
               "map_closed": False, "target": None}
        # tuple 仅兼容同次开图内的探针；生产节点传 callable(frame, map_read)。
        # 动态目标与 player 必须来自同一帧，绝不复用前一次开图的屏坐标。
        resolver = target if callable(target) else lambda frame, data: target
        t0 = time.monotonic()
        miss = 0
        stuck = 0
        diverge = 0
        prev_dist = None
        diverge_cap = max(0, int(max_diverge_steps or 0))
        try:
            initial_errors = self._release(ctx)
            if initial_errors:
                res["reason"] = "开始导航前松键失败：" + "; ".join(initial_errors)
                return res
            if getattr(getattr(ctx, "cap", None), "quarantined", False):
                res["reason"] = "采集已隔离，旧帧不授权节点输入"
                return res
            if open_map:
                already_open = False
                check = getattr(rd, "is_open", None)
                if check and getattr(ctx, "frame", None) is not None:
                    already_open = bool(check(ctx.frame))
                if not already_open and not _nav.open_map(ctx, act, log=self.log):
                    res["reason"] = "开图失败（状态未知，绝不再发移动）"
                    return res
            for step in range(steps_cap):
                if stop_check and stop_check():
                    res["reason"] = "外部请求停止"
                    return res
                if self.max_sec > 0 and (time.monotonic() - t0) >= self.max_sec:
                    res["reason"] = "超时 %.0fs 未到位" % self.max_sec
                    return res
                if step > 0 and self.settle_sec > 0:
                    time.sleep(self.settle_sec)
                ctx.grab()                       # ★ 地图是覆盖层：必须重抓才读到当前帧
                try:
                    d = rd.read(getattr(ctx, "frame", None))
                except Exception as e:
                    res["reason"] = "地图读取异常：%s" % (e,)
                    return res
                if not (d or {}).get("found"):
                    res["reason"] = "地图 UI 已关闭或无法确认（零移动）"
                    return res
                point = resolver(getattr(ctx, "frame", None), d)
                if point is None:
                    res["reason"] = "同帧地标无法定位目标（零移动）"
                    return res
                tgt = (float(point[0]), float(point[1]))
                res["target"] = tgt
                # ★ 2026-10-01：**只认「我的位置」视图的盘心**（开关 `config.MAP_VIEW_MYPOS_GATE`，
                #   默认 False）。这里的目标 `tgt` 来自地标锚（按 myloc/室外尺度标的），
                #   拿全览盘心去减它是**混尺度**，算出的位移没意义；全览带假阳率亦未标定。
                #   理由与"为什么默认不开"详见 `entry_node._readable_player` 的 docstring。
                pl = (d or {}).get("player")
                if pl is not None and getattr(config, "MAP_VIEW_MYPOS_GATE", False) \
                        and (d or {}).get("view") != "myloc":
                    pl = None
                if not pl:
                    miss += 1
                    if self.log:
                        self.log("[节点导航] 第 %d 拍读不到玩家标记（%d/%d）"
                                 % (step, miss, self.max_miss))
                    if miss >= self.max_miss:
                        res["reason"] = ("连续 %d 次读不到玩家标记（雷达没画出来 / "
                                         "人不在地图上）" % miss)
                        return res
                    continue
                miss = 0
                cx, cy = pl["center"]
                ex, ey = tgt[0] - cx, tgt[1] - cy
                dist = (ex * ex + ey * ey) ** 0.5
                res["hist"].append((int(cx), int(cy)))
                res["steps"] = step + 1
                res["dist"] = float(dist)
                if self.log:
                    self.log("[节点导航] 第 %d 拍 玩家(%d,%d) 误差(%+d,%+d) 距离 %.0f "
                             "→ %s" % (step, cx, cy, ex, ey, dist,
                                       describe(ex, ey, self.dead_px)))
                if dist <= arrive:
                    res["ok"] = True
                    res["reason"] = "已到达（距离 %.0f ≤ %.0f）" % (dist, arrive)
                    return res
                # ★ b60：连续偏离目标（距离持续增大 >8px）→ 立即止步，防朝向漂移狂跑 300px。
                if prev_dist is not None and dist > prev_dist + 8.0:
                    diverge += 1
                else:
                    diverge = 0
                prev_dist = dist
                if diverge_cap > 0 and diverge >= diverge_cap:
                    res["reason"] = ("目标距离连续变大（%d 步，朝向可能已偏转）" % diverge)
                    return res
                # ★ 卡死判据：**位置没变**（"雷达没有卡死"是用户的前提）
                if len(res["hist"]) >= 2:
                    px, py = res["hist"][-2]
                    if abs(cx - px) <= self.stuck_px and abs(cy - py) <= self.stuck_px:
                        stuck += 1
                    else:
                        stuck = 0
                    if self.stuck_steps > 0 and stuck >= self.stuck_steps:
                        res["reason"] = ("连续 %d 拍位置没变（角色被挡住 / 雷达卡死）"
                                         % stuck)
                        return res
                keys = self.plan(ex, ey, self.dead_px)
                if self.continuous:
                    # ★★ 2026-10-01 行进间复读：**不松键**。
                    #   ① 上一拍按着的键还在（`_pending_keys`）；
                    #   ② 这一拍要的键如果一样 → 什么都不发（继续按住，W 连续）；
                    #   ③ 不一样 → 松旧的、按新的（`KeyMotion.move` 只发变化）。
                    #   读图照旧每拍做（精度不降），只是**按键不中断**。
                    motion = getattr(ctx, "motion", None)
                    want = self.wanted_from(keys)
                    if motion is not None:
                        motion.move(forward=int("w" in want) - int("s" in want),
                                    strafe=int("d" in want) - int("a" in want),
                                    run=False)
                        self._pending_keys = set(want)
                        # 占位计费：走 act 通道保留配额/审计语义，但**不松键**
                        act(ctx, "节点导航：按 %s（行进间保持）" % "+".join(want),
                            True, lambda *a, **k: True)
                        # 停留至下一步长（与 pulse 等价的墙钟预算）
                        _deadline = time.monotonic() + pulse_sec
                        while time.monotonic() < _deadline:
                            if stop_check and stop_check():
                                break
                            time.sleep(0.05)
                        if stop_check and stop_check():
                            res["reason"] = "外部请求停止"
                            self._release(ctx)
                            return res
                    else:
                        # 无 motion 层（老工具/桩）→ 退回旧 pulse 路径
                        if not self.pulse(ctx, act, keys, pulse_sec, stop_check=stop_check):
                            res["reason"] = "移动被权限或停止条件拦下"
                            return res
                else:
                    if not self.pulse(ctx, act, keys, pulse_sec, stop_check=stop_check):
                        res["reason"] = "移动被权限或停止条件拦下"
                        return res
                if stuck >= 1 and self.sidestep_sec > 0:
                    # ★ 已经有一次没走动 → 顺手**垂直方向挪一步**（绕过石头/栅栏）
                    side = self._side_keys(keys)
                    if side:
                        if self.log:
                            self.log("[节点导航] 本拍无位移 → 侧移一步绕障（%s）"
                                     % "+".join(side))
                        if not self.pulse(ctx, act, side, self.sidestep_sec,
                                          stop_check=stop_check):
                            res["reason"] = "绕障移动被权限或停止条件拦下"
                            return res
            res["reason"] = "走满 %d 步仍未到位" % steps_cap
            return res
        except Exception as exc:
            res["reason"] = "节点导航异常：%s: %s" % (type(exc).__name__, exc)
            return res
        finally:
            errors = self._release(ctx)
            if errors:
                res["ok"] = False
                res["reason"] += "；松键失败：" + "; ".join(errors)
            if close_map:
                if getattr(getattr(ctx, "cap", None), "quarantined", False):
                    res["map_closed"] = False
                    res["reason"] += "；采集已隔离，仅松键，不凭旧帧关图"
                else:
                    try:
                        res["map_closed"] = bool(_nav.close_map(ctx, act, log=self.log))
                    except Exception as exc:
                        res["map_closed"] = False
                        res["reason"] += "；关图异常：%s" % exc
                if not res["map_closed"]:
                    res["ok"] = False
                    res["reason"] += "；地图未确认关闭，禁止后续动作"

    # ---------------- 内部：按键 ----------------
    def wanted_from(self, keys):
        """把 `plan()` 给出的键列表归一成 WASD 单方向组合（行进间保持用）。"""
        want = set(k for k in keys if k in ("w", "a", "s", "d"))
        if not want:
            want = {"w"}                     # 兜底：plan 空时保持前进（不该发生）
        # 互斥：前与后、左与右只留一个（plan 已保证，这里防御）
        if "w" in want and "s" in want:
            want.discard("s")
        if "a" in want and "d" in want:
            want.discard("a")
        return want

    def pulse(self, ctx, act, keys, sec, stop_check=None):
        """发一段有界 WASD 脉冲。只有 act 真正通过 READY/配额才按键。

        EntryNode 每次 tick 只发一段，主循环可在拍间检查结算和运行截止。
        松键属于清理动作，始终执行，不因配额到期而留下长按。
        """
        from tasks.states import READY
        if getattr(getattr(ctx, "cap", None), "quarantined", False):
            self._release(ctx)
            return False
        if stop_check and stop_check():
            return False
        self._cancelled = False
        sent = act(ctx, "节点导航：按 %s %.2fs" % ("+".join(keys), sec),
                   bool(READY.get("motion")), self._press, ctx, keys, sec, stop_check)
        return bool(sent and not self._cancelled)

    def _press(self, ctx, keys, sec, stop_check=None):
        """按住 `keys` 共 `sec` 秒（**只发 WASD**，绝不发 turn/tap）。"""
        inp = getattr(ctx, "inp", None)
        if inp is None or not keys:
            raise RuntimeError("节点移动缺少输入通道或方向键")
        if any(k not in ("w", "a", "s", "d") for k in keys):
            raise ValueError("开图节点只允许 WASD")
        try:
            # 在原生调用前记录：调用可能接收了 down 后才报错，也必须尝试 up。
            self._pending_keys.update(keys)
            motion = getattr(ctx, "motion", None)
            if motion is not None:
                motion.move(forward=int("w" in keys) - int("s" in keys),
                            strafe=int("d" in keys) - int("a" in keys), run=False)
            else:
                for key in keys:
                    inp.key_down(key)
            deadline = time.monotonic() + max(0.0, float(sec))
            while time.monotonic() < deadline:
                quota = getattr(ctx, "quota", None)
                allowed = quota.can_act()[0] if quota is not None else True
                if (stop_check and stop_check()) or not allowed:
                    self._cancelled = True
                    break
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        finally:
            errors = self._release(ctx)
            if errors:
                raise RuntimeError("节点脉冲松键失败：" + "; ".join(errors))

    def _release(self, ctx):
        """兜底松键：键盘是**有状态**的，异常退出时按着 W 会让角色一直走。"""
        inp = getattr(ctx, "inp", None)
        errors = []
        motion = getattr(ctx, "motion", None)
        if motion is not None:
            for attempt in range(2):
                try:
                    motion.stop()
                    break
                except Exception as exc:
                    if attempt == 1:
                        errors.append("motion.stop: %s" % exc)
        if inp is not None:
            for key in sorted(self._pending_keys):
                for attempt in range(2):
                    try:
                        inp.key_up(key)
                        self._pending_keys.discard(key)
                        break
                    except Exception as exc:
                        if attempt == 1:
                            errors.append("key_up(%s): %s" % (key, exc))
        elif self._pending_keys:
            errors.append("缺少输入通道，仍有待释放键")
        return errors

    @staticmethod
    def _side_keys(keys):
        """把"前进键"换成**垂直方向**的侧移键（绕障用）。"""
        side = {"w": "d", "s": "a", "d": "s", "a": "w"}
        return [side[k] for k in keys if k in side]


# ══════════════════════════════════════════════════════════════════════
#  Step 4（P3）：**无阻塞单步**全局导航器（Step 5 / 未来 IVA asyncio 复用）
# ══════════════════════════════════════════════════════════════════════
#  契约（任务单硬要求）：
#    · `GlobalNavigator.step(obs)` **只吃一帧定位观测、只吐下一步按键**；
#    · 内部**禁止** `time.sleep` / Win32 / IPC —— 上层负责发键与等待；
#    · 定位失败：前 2 拍 `hold_stop`（keys=[] 零移动），第 3 拍转 `fallback_same_frame`；
#    · 每次进图 / 关图重开：`invalidate_vectors()` ⇒ `CALIBRATING`，
#      探测序 w→d→s→a，**单拍反解**、1~2 步收敛；
#    · 反向/回退：`observe_step` 并列判据 → 就地用本拍位移重反解（1 步纠正），
#      纠正不了才回 `CALIBRATING`；自愈有 **`max_self_heals` 硬上限**，绝不无限循环。
#
#  ⚠️ `obs` 与 `core.map_align.MapAlign.locate(frame)` 同构：
#     `{"ok", "x", "y", "reason", "mode", "map_reopened"(可选)}`。
#     `mode=="same_frame_relative"` 表示连续 3 拍失败后的**相对位移声明**，
#     本导航器不拿它当绝对坐标用，直接 `fallback_same_frame` 交回上层。

class GlobalNavigator:
    """单步状态机：`CALIBRATING → NAVIGATING → arrived/failed`，全程无阻塞。"""

    PROBE_SEQUENCE = (("w",), ("d",), ("s",), ("a",))

    def __init__(self, graph, walker=None, cfg=None, log=None):
        c = dict(getattr(config, "GLOBAL_ROUTE", {}) or {})
        c.update(cfg or {})
        self.cfg = c
        self.graph = graph
        self.log = log
        self.walker = walker if walker is not None else MapWalker(log=log)

        self.arrive_px = float(c.get("arrive_px", 18.0))
        self.goal_arrive_px = float(c.get("goal_arrive_px", 20.0))
        # ★ 2026-11-29 Step5/P4：最终到达的视线门禁。只看欧氏距离会在隔墙/隔楼梯
        #   栏杆外 24px 处提前判 arrived；必须同时有 line_of_sight 才收口。
        #   D006 回退：goal_los_required=False（只看距离，旧行为）。
        self.goal_los_required = bool(c.get("goal_los_required", True))
        # 每次 set_goal 可按目标类型覆盖（exit 20 / 普通房间锚点 45 / 精确目标 24）。
        self._active_goal_arrive_px = self.goal_arrive_px
        self.calib_min_px = float(c.get("calib_min_px", 10.0))
        # ★ 2026-12-07 b36 P0-4（D006 可回退）：走路态标定容错——0.60s 探针在
        #   走路态位移 6~9.5px 略低于 calib_min_px=10，旧逻辑四键全判失败连炸 76s；
        #   当两枚正交探针均 ≥ 该值且反解朝向一致（≤35°）时联合定标。0.0=回退旧严格模式。
        self.calib_walk_fallback_min_px = max(
            0.0, float(c.get("calib_walk_fallback_min_px", 5.5) or 0.0))
        self._calib_samples = []
        # ★ 2026-12-13 P1（D006 可回退）：**累积位移反解**。慢速滑墙时单拍位移恒
        #   < `calib_min_px`，旧逻辑四探针一轮探完就 `calibration_failed`。放开后允许
        #   探针多跑 `calib_cum_rounds` 轮，并按「同一按键」把多拍位移**矢量累加**：
        #   拍数 ≥ `calib_cum_steps` 且累计 ≥ `calib_cum_min_px` ⇒ 据此反解。
        #   `calib_cum_min_enabled=False` ⇒ 逐字节旧行为（只探一轮 PROBE_SEQUENCE）。
        self.calib_cum_min_enabled = bool(
            c.get("calib_cum_min_enabled", True))
        self.calib_cum_min_px = max(
            0.0, float(c.get("calib_cum_min_px", 10.0) or 0.0))
        self.calib_cum_steps = max(
            1, int(c.get("calib_cum_steps", 3) or 1))
        self.calib_cum_rounds = max(
            1, int(c.get("calib_cum_rounds", 3) or 1))
        # 运行态：{(按键...): [dx_sum, dy_sum, 拍数]}
        self._calib_cum = {}
        # ★ 2026-12-07 b35 P0-2（D006 可回退）：略偏越过中间路点、且从当前位置
        #   直视下一点净空可见时，平滑推进 `wp_idx`（不回头找旧点）。
        #   旧行为只认 arrive_px：玩家绕过当前路点 1~8px 就会被拉回旧点倒走。
        #   False = 逐字节旧逻辑（只按到达半径 + 视线推进）。
        self.wp_los_pass_advance_enabled = bool(
            c.get("wp_los_pass_advance_enabled", True))
        self.reverse_angle_enabled = bool(c.get("reverse_angle_enabled", True))
        self.reverse_angle_deg = float(c.get("reverse_angle_deg", 120.0))
        self.reverse_min_moved_px = float(c.get("reverse_min_moved_px", 25.0))
        self.reverse_confirm_steps = int(c.get("reverse_confirm_steps", 2))
        # ★ 2026-11-29 真机缺陷 C①（绿1 入口 1 步贴墙标定 ~45° 旋转误差乒乓 60s）：
        #   65~85° 夹角永远到不了 reverse_angle_deg=120°，需独立的「系统性角度漂移」
        #   连击判据：连续 N 步夹角 ≥ angle_drift_deg（<120°）就就地重反解。
        #   D006 回退：angle_drift_deg=0.0 或 angle_drift_steps=0 即关闭本判据。
        self.angle_drift_deg = float(c.get("angle_drift_deg", 55.0) or 0.0)
        self.angle_drift_steps = max(0, int(c.get("angle_drift_steps", 3) or 0))
        self._angle_drift_streak = 0
        self.stuck_obstacle_guard_enabled = bool(
            c.get("stuck_obstacle_guard_enabled", True))
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：绕路暴涨守卫。
        #   家具圆落在已被关门扇封死的窄门洞上时 A* **不失败**、却绕整圈（真机 70
        #   路点暴涨）；旧 narrow_guard 只处理 A* 失败 ⇒ 增设绝对增量 + 相对倍率判据。
        #   False = 逐字节旧 narrow_guard 行为（只处理 A* 失败）。
        self.stuck_obstacle_detour_guard_enabled = bool(
            c.get("stuck_obstacle_detour_guard_enabled", True))
        self.stuck_obstacle_detour_min_delta_px = float(
            c.get("stuck_obstacle_detour_min_delta_px", 180.0) or 0.0)
        self.stuck_obstacle_detour_max_ratio = float(
            c.get("stuck_obstacle_detour_max_ratio", 1.8) or 0.0)
        # ★ 2026-12-01 lead（115857 死路退避防循环 · D006）：弹出圆升级持久死路封带开关。
        self.stuck_deadend_persist_enabled = bool(
            c.get("stuck_deadend_persist_enabled", True))
        self.walk_regress_dist = float(c.get("walk_regress_dist", 90.0))
        self.stuck_px = float(c.get("stuck_px", 4.0))
        self.stuck_steps = int(c.get("stuck_steps", 3))
        self.probe_clearance_px = float(c.get("probe_clearance_px", 6.0))
        self.osc_window = int(c.get("osc_window", 6))
        self.osc_span_px = float(c.get("osc_span_px", 16.0))
        self.max_self_heals = int(c.get("max_self_heals", 6))
        self.max_steps = int(c.get("max_steps", 180))
        self.time_budget_sec = float(c.get("time_budget_sec", 420.0))

        self.status = "idle"              # idle / calibrating / navigating / arrived / failed
        self.fail_reason = None
        self.arrive_reason = None
        self.plan_result = None
        self.waypoints = []
        self.wp_idx = 0
        self.goal_xy = None
        self.goal_id = None
        self._goal_spec = None
        self.base_blocked = []
        self.dynamic_blocked = []
        # 持久死路阻塞圆（窄道保护弹出且确有绕路时升级；reset/撤离清空；D006 关恒空）。
        self.persistent_blocked = []
        # ★ 2026-12-02 201209 Batch2（D006 可回退）：绿1→红2 敞开门扇后方口袋软避让区。
        #   只经 `_plan` 传给 MapGraph 的 `hazard_zones`（A* 软惩罚 + 拉直防回穿），
        #   **绝不**混入 `blocked_zones`；`()` = 旧路径逐字节等价。
        self.hazard_zones = list(c.get("door_back_hazard_zones", ()) or ())
        # 本轮窄道障碍保护是否迫于窄道丢弃/清空临时圆（供 `STUCK_3D_ESCAPE` 即时升级）。
        self.last_narrow_guard_cleared = False
        # 旧桩图 plan/plan_to_node 可能不接受 `hazard_zones` 关键字：仅签名支持时透传。
        self._plan_hazard_kw = self._graph_accepts_hazard_kw()

        self.steps = 0
        self.calib_steps = 0
        self.self_heal_count = 0
        self.replan_count = 0
        self.locate_fail = 0
        self.reopen_count = 0
        self.angle_reverse_count = 0
        self.last_observe = None
        self.last_heal_reason = None

        self._t0 = None
        self._last_obs_xy = None
        self._prev_xy = None
        self._prev_target = None
        self._last_keys = None
        self._calib_prev = None
        self._calib_samples = []
        self._probe_idx = 0
        # ★ 2026-12-13 P1：累积位移反解运行态复位。
        self._cum_rounds_done = 0
        self._calib_cum = {}
        self._stuck_count = 0
        self._pos_hist = []
        self._stuck_anchor = None
        self._stuck_revisits = 0
        self._escape_candidates = None
        self._escape_idx = 0

    # ------------------------------------------------------------- 对外入口
    def set_goal(self, start_xy, goal, *, blocked_zones=None, reset_vectors=True,
                 goal_arrive_px=None, preserve_dynamic_blocked=False):
        """规划到节点 ID 或精确坐标，并进入 `CALIBRATING`（丢弃旧朝向）。

        `goal_arrive_px`：本轮最终到达半径；None → 用全局 `goal_arrive_px`。
        调用方（GlobalRouteController）按目标类型传 exit=20 / 普通房间锚点=45 /
        精确目标=24（D006 可回退：不传即旧行为）。
        `preserve_dynamic_blocked=True`：同一目标卡死重规划时保留临时家具阻塞圆
        （默认 False = 清空，完全兼容旧调用；D006 层面不传即旧行为）。
        """
        self.last_narrow_guard_cleared = False
        self._t0 = time.monotonic()
        self._active_goal_arrive_px = (
            float(goal_arrive_px) if goal_arrive_px is not None
            else self.goal_arrive_px)
        self.steps = 0
        self.calib_steps = 0
        self.self_heal_count = 0
        self.replan_count = 0
        self.locate_fail = 0
        self.fail_reason = None
        self.arrive_reason = None
        self.last_observe = None
        self.last_heal_reason = None
        self._last_obs_xy = None
        self._prev_xy = None
        self._prev_target = None
        self._last_keys = None
        self._calib_prev = None
        self._calib_samples = []
        self._probe_idx = 0
        # ★ 2026-12-13 P1：累积位移反解运行态复位。
        self._cum_rounds_done = 0
        self._calib_cum = {}
        self._stuck_count = 0
        self._clear_escape_memory()
        self._angle_drift_streak = 0
        self.base_blocked = list(blocked_zones or [])
        if not preserve_dynamic_blocked:
            self.dynamic_blocked = []
        self._goal_spec = goal
        self.goal_id = goal if isinstance(goal, str) else None

        plan = self._plan(start_xy, goal, self._all_blocked())
        if (not plan.get("ok") and preserve_dynamic_blocked
                and self.stuck_obstacle_guard_enabled and self.dynamic_blocked):
            # 窄走廊/门口注入临时障碍圆若把唯一通道堵死：先减半最新圆、再弹出、再清空兜底，
            # 绝不因避小障碍把目标或出口路径整个堵断。
            ox, oy, r = self.dynamic_blocked[-1]
            if float(r) > 6.5:
                self.dynamic_blocked[-1] = (ox, oy, max(6.0, float(r) * 0.5))
                plan = self._plan(start_xy, goal, self._all_blocked())
                if self.log:
                    self.log("[节点导航] 窄道障碍保护：最新圆半径 %.1f→%.1f ok=%s"
                             % (float(r), self.dynamic_blocked[-1][2], bool(plan.get("ok"))))
            if not plan.get("ok") and self.dynamic_blocked:
                popped = self.dynamic_blocked.pop()
                plan = self._plan(start_xy, goal, self._all_blocked())
                # ★ 2026-12-01 lead（115857 死路退避防循环 · D006）：弹出的圆堵的是永久死路
                #   （深橙斜纹楼梯/虚空），不是可绕家具；旧逻辑弹出即恢复原路 → 再撞 → 循环。
                #   仅当「持久封该圆后仍有可行绕路」时升级 persistent_blocked（窄道保护不再
                #   弹出），逼 A* 真正绕路；无绕路则回退旧清空行为。False=完全旧行为。
                kept_persistent = False
                if self.stuck_deadend_persist_enabled and plan.get("ok"):
                    self.persistent_blocked.append(popped)
                    detour = self._plan(start_xy, goal, self._all_blocked())
                    if detour.get("ok"):
                        plan = detour
                        kept_persistent = True
                    else:
                        self.persistent_blocked.pop()
                # ★ 2026-12-02 201209 Batch2（D006 可回退）：临时圆被弹出且没能被持久封带
                #   保留（迫于窄道丢弃才恢复可行路径）⇒ 记录，供 STUCK_3D_ESCAPE 即时升级。
                if plan.get("ok") and not kept_persistent:
                    self.last_narrow_guard_cleared = True
                if self.log:
                    self.log("[节点导航] 窄道障碍保护：弹出最新障碍圆，剩余 %d 个 ok=%s 持久死路圆=%d"
                             % (len(self.dynamic_blocked), bool(plan.get("ok")),
                                len(self.persistent_blocked)))
            if not plan.get("ok") and self.dynamic_blocked:
                cleared = list(self.dynamic_blocked)
                self.dynamic_blocked = []
                plan = self._plan(start_xy, goal, self._all_blocked())
                kept_persistent = False
                if self.stuck_deadend_persist_enabled and plan.get("ok") and cleared:
                    self.persistent_blocked.extend(cleared)
                    detour = self._plan(start_xy, goal, self._all_blocked())
                    if detour.get("ok"):
                        plan = detour
                        kept_persistent = True
                    else:
                        del self.persistent_blocked[-len(cleared):]
                # ★ 2026-12-02 201209 Batch2（D006 可回退）：清空全部临时圆才恢复可行路径且
                #   没能被持久封带保留 ⇒ 记录，供 STUCK_3D_ESCAPE 即时升级。
                if plan.get("ok") and not kept_persistent:
                    self.last_narrow_guard_cleared = True
                if self.log:
                    self.log("[节点导航] 窄道障碍保护：清空全部临时障碍圆 ok=%s 持久死路圆=%d"
                             % (bool(plan.get("ok")), len(self.persistent_blocked)))
        # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：绕路暴涨守卫（A* **成功**但
        #   绕整圈：家具圆封死已被关门扇堵住的窄门洞）。按「绝对增量 ≥ min_delta 且
        #   相对倍率 ≥ max_ratio」判暴涨，逐级减半 → 弹出 → 清空临时圆回退基线路径。
        #   **绝不**写入 persistent_blocked：这是待 3D 顺手开门的闭门/咽喉，永久封带
        #   会把 3D 逃生后的重规划也一并堵死。False / min_delta<=0 / ratio<=1.0 = 旧行为。
        if (plan.get("ok") and preserve_dynamic_blocked
                and self.stuck_obstacle_guard_enabled
                and self.stuck_obstacle_detour_guard_enabled
                and self.dynamic_blocked
                and self.stuck_obstacle_detour_min_delta_px > 0
                and self.stuck_obstacle_detour_max_ratio > 1.0):
            plan_len = float(plan.get("length_px") or 0.0)
            # 兼容不返回 length_px 的旧单测桩：<= min_delta 直接跳过，零额外 _plan 调用。
            if plan_len > self.stuck_obstacle_detour_min_delta_px:
                base_plan = self._plan(
                    start_xy, goal,
                    list(self.base_blocked) + list(self.persistent_blocked))
                base_len = float(base_plan.get("length_px") or 0.0)
                if base_plan.get("ok") and base_len > 0.0:
                    def _detour_exploded(cand):
                        try:
                            cand_len = float(cand.get("length_px") or 0.0)
                        except (TypeError, ValueError):
                            return False
                        return bool(
                            cand.get("ok") and cand_len > 0.0
                            and (cand_len - base_len)
                            >= self.stuck_obstacle_detour_min_delta_px
                            and (cand_len / base_len)
                            >= self.stuck_obstacle_detour_max_ratio)

                    if _detour_exploded(plan):
                        guarded = False
                        ox, oy, r = self.dynamic_blocked[-1]
                        # ① 减半最新圆：窄家具圆常只是「太胖」，缩一半即可恢复过门。
                        if float(r) > 6.5:
                            self.dynamic_blocked[-1] = (
                                ox, oy, max(6.0, float(r) * 0.5))
                            plan = self._plan(start_xy, goal, self._all_blocked())
                            if plan.get("ok") and not _detour_exploded(plan):
                                guarded = True
                                if self.log:
                                    self.log("[节点导航] 窄道绕路保护：最新圆半径 %.1f→%.1f"
                                             " ok=%s"
                                             % (float(r), self.dynamic_blocked[-1][2],
                                                bool(plan.get("ok"))))
                        # ② 弹出最新圆（恢复原路，**不**升级 persistent_blocked）。
                        if not guarded and self.dynamic_blocked:
                            popped = self.dynamic_blocked.pop()
                            plan = self._plan(start_xy, goal, self._all_blocked())
                            if plan.get("ok") and not _detour_exploded(plan):
                                guarded = True
                                self.last_narrow_guard_cleared = True
                                if self.log:
                                    self.log("[节点导航] 窄道绕路保护：弹出最新障碍圆 "
                                             "(%.1f,%.1f) r=%.1f，剩余 %d 个 ok=%s"
                                             % (float(popped[0]), float(popped[1]),
                                                float(popped[2]),
                                                len(self.dynamic_blocked),
                                                bool(plan.get("ok"))))
                        # ③ 清空全部临时圆，回退「只含静态 + 持久圆」的基线路径。
                        if not guarded and self.dynamic_blocked:
                            self.dynamic_blocked = []
                            plan = base_plan
                            self.last_narrow_guard_cleared = True
                            if self.log:
                                self.log("[节点导航] 窄道绕路保护：清空全部临时障碍圆 "
                                         "ok=%s 持久死路圆=%d"
                                         % (bool(plan.get("ok")),
                                            len(self.persistent_blocked)))
        self.plan_result = plan
        if not plan.get("ok"):
            self.status = "failed"
            self.fail_reason = "plan_failed:%s" % (plan.get("reason") or "unknown")
            self.waypoints = []
            return plan
        self.waypoints = [tuple(float(v) for v in p) for p in plan["waypoints"]]
        self.wp_idx = 0
        self.goal_xy = tuple(float(v) for v in plan["goal"])
        if reset_vectors:
            self.walker.invalidate_vectors("set_goal")
        if reset_vectors or self.walker.vec_w is None or self.walker.vec_d is None:
            self.status = "calibrating"
            self._calib_prev = None
            self._calib_samples = []
            self._probe_idx = 0
            self.calib_steps = 0
        else:
            self.status = "navigating"
        return plan

    def add_dynamic_obstacle(self, xy, radius_px=14.0):
        """追加一个临时家具阻塞圆（卡死重规划用）；最多保留最新 6 条防封死走廊。

        `preserve_dynamic_blocked=True` 的 `set_goal` 会保留这些圆参与 A*；
        默认 `set_goal` 仍清空（旧行为，D006）。
        """
        try:
            x = float(xy[0])
            y = float(xy[1])
            r = float(radius_px)
        except (TypeError, IndexError, ValueError):
            return False
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(r)) or r <= 0.0:
            return False
        self.dynamic_blocked.append((x, y, r))
        if len(self.dynamic_blocked) > 6:
            self.dynamic_blocked = self.dynamic_blocked[-6:]
        return True

    def clear_persistent_obstacles(self):
        """清空持久死路阻塞圆（GlobalRoute reset/撤离调用；D006 关时恒空）。"""
        self.persistent_blocked = []

    def on_map_reopened(self, reason="map_reopened"):
        """关图 → 重开图：旧朝向**必须**丢弃，1~2 步内重新标定。"""
        self.walker.invalidate_vectors(reason)
        self.reopen_count += 1
        self._calib_prev = None
        self._prev_xy = None
        self._prev_target = None
        self._last_keys = None
        self._probe_idx = 0
        self.calib_steps = 0
        self._stuck_count = 0
        self._clear_escape_memory()
        if self.status in ("navigating", "calibrating"):
            self.status = "calibrating"

    def step(self, obs):
        """★ 无阻塞单步：`obs` → 下一步按键。**本函数内没有 sleep / 输入调用**。"""
        obs = dict(obs or {})
        self.steps += 1
        if self.status == "failed":
            return self._result("failed", [], self.fail_reason)
        if self.status == "arrived":
            return self._result("arrived", [], self.arrive_reason)
        if self.status == "idle":
            return self._result("hold_stop", [], "goal_not_set")
        if self.max_steps > 0 and self.steps > self.max_steps:
            return self._fail("max_steps_exceeded")
        if (self._t0 is not None and self.time_budget_sec > 0
                and (time.monotonic() - self._t0) > self.time_budget_sec):
            return self._fail("time_budget_exceeded")

        # ---- 定位失败保护：先零移动，连续 3 拍才声明相对模式 ----
        if not obs.get("ok"):
            return self._on_locate_failure(obs)
        try:
            x, y = float(obs["x"]), float(obs["y"])
        except (KeyError, TypeError, ValueError):
            return self._on_locate_failure(obs)
        if not (math.isfinite(x) and math.isfinite(y)):
            return self._on_locate_failure(obs)
        self.locate_fail = 0
        self._last_obs_xy = (x, y)
        if obs.get("map_reopened"):
            self.on_map_reopened("obs_map_reopened")
            self._last_obs_xy = (x, y)

        # ---- CALIBRATING：单键探测，下一拍用实测位移单拍反解 ----
        if self.status == "calibrating":
            keys = self._calibration_tick(x, y)
            if self.status == "failed":
                return self._result("failed", [], self.fail_reason)
            if keys is not None:
                return self._result("calibrating", keys, "calibrating_probe")
            # 反解成功 ⇒ 本拍直接进入导航选键（不浪费一拍）

        # ---- NAVIGATING ----
        if not self.waypoints:
            return self._fail("no_waypoints")
        if self._goal_arrived(x, y):
            return self._arrive("goal_within_arrive")
        if self._advance_waypoints(x, y):
            return self._arrive("last_waypoint_reached")

        # ---- 反向 / 距离回退：并列判据 → 1 步自愈 ----
        if self._last_keys is not None and self._prev_xy is not None:
            observed = self.walker.observe_step(
                self._last_keys, self._prev_xy, (x, y), target_xy=self._prev_target,
                reverse_angle_enabled=self.reverse_angle_enabled,
                reverse_angle_deg=self.reverse_angle_deg,
                reverse_min_moved_px=self.reverse_min_moved_px,
                reverse_confirm_steps=self.reverse_confirm_steps,
                walk_regress_dist=self.walk_regress_dist)
            self.last_observe = observed
            if observed.get("angle_reverse"):
                self.angle_reverse_count += 1
            moved = float(observed.get("moved_px") or 0.0)
            if observed.get("trigger_heal"):
                if observed.get("angle_reverse"):
                    self.last_heal_reason = "angle_reverse"
                elif observed.get("dist_regress"):
                    self.last_heal_reason = "dist_regress"
                ok = self._handle_heal(x, y, observed.get("moved_px") or 0.0)
                if self.status == "failed":
                    return self._result("failed", [], self.fail_reason)
                if ok and self.status == "calibrating":
                    keys = self._issue_probe(x, y)
                    return self._result("calibrating", keys, "heal_recalibrate")
                if self.status == "navigating" and self._advance_waypoints(x, y):
                    return self._arrive("heal_replanned_to_goal")
            elif self.angle_drift_deg > 0.0 and self.angle_drift_steps > 0:
                # ★ 2026-11-29 真机缺陷 C①：55°~119° 的系统性标定漂移（贴墙 1 步滑移
                #   会把 W 解成 ~45° 旋转），连续 N 步都偏就重反解一次；不抢占 120° 反向判据。
                #   D006 回退：angle_drift_deg=0.0 或 angle_drift_steps=0 关闭本分支。
                ang = observed.get("angle_err_deg")
                in_drift_band = (
                    ang is not None
                    and float(ang) >= self.angle_drift_deg
                    and (not self.reverse_angle_enabled
                         or float(ang) < self.reverse_angle_deg)
                    and not observed.get("angle_reverse")
                )
                if moved >= max(12.0, self.calib_min_px) and in_drift_band:
                    self._angle_drift_streak += 1
                elif moved >= self.calib_min_px:
                    self._angle_drift_streak = 0
                if self._angle_drift_streak >= self.angle_drift_steps:
                    self._angle_drift_streak = 0
                    self.last_heal_reason = "angle_drift"
                    if self.log:
                        self.log("[全局导航] 连续 %d 步系统性角度漂移 ≥%.0f°"
                                 "→ 就地重反解" % (self.angle_drift_steps,
                                                   self.angle_drift_deg))
                    ok = self._handle_heal(x, y, moved)
                    if self.status == "failed":
                        return self._result("failed", [], self.fail_reason)
                    if ok and self.status == "calibrating":
                        keys = self._issue_probe(x, y)
                        return self._result("calibrating", keys,
                                            "angle_drift_recalibrate")
                    if self.status == "navigating" and self._advance_waypoints(x, y):
                        return self._arrive("angle_drift_replanned_to_goal")
            if moved <= self.stuck_px:
                self._stuck_count += 1
            else:
                self._stuck_count = 0
            if self.stuck_steps > 0 and self._stuck_count >= self.stuck_steps:
                self._pos_hist = []
                keys = self._escape_tick(x, y, reason="stuck")
                if self.status == "failed":
                    return self._result("failed", [], self.fail_reason)
                if keys is not None:
                    self._prev_xy = (x, y)
                    self._prev_target = self._current_waypoint()
                    self._last_keys = list(keys)
                    return self._result("moving", keys, "escape")
                if self._advance_waypoints(x, y):
                    return self._arrive("escape_replanned_to_goal")

        if self._detect_oscillation(x, y):
            self._pos_hist = []
            keys = self._escape_tick(x, y, reason="oscillation")
            if self.status == "failed":
                return self._result("failed", [], self.fail_reason)
            if keys is not None:
                self._prev_xy = (x, y)
                self._prev_target = self._current_waypoint()
                self._last_keys = list(keys)
                return self._result("moving", keys, "escape_oscillation")
            if self._advance_waypoints(x, y):
                return self._arrive("escape_replanned_to_goal")

        # ---- 正常选键（重规划后先推进近处路点，避免 28px 步长绕着 18px 到达圈转）----
        if self._advance_waypoints(x, y):
            return self._arrive("waypoint_advanced")
        wp = self._current_waypoint()
        keys = self._keys_toward(x, y, wp)
        keys = list(keys or [])
        self._prev_xy = (x, y)
        self._prev_target = wp
        self._last_keys = list(keys)
        return self._result("moving", keys)

    # ------------------------------------------------------------- 内部
    def _all_blocked(self):
        return (list(self.base_blocked) + list(self.dynamic_blocked)
                + list(self.persistent_blocked))

    def _graph_accepts_hazard_kw(self):
        """探测 `graph.plan` / `plan_to_node` 是否接受 `hazard_zones`（显式参数或 **kwargs）。

        旧桩图（如单测里的最小图谱）只接受 `blocked_zones`；不支持时不透传，
        保证 `door_back_hazard_zones=()` 之外的旧调用也逐字节旧行为（D006）。
        """
        for name in ("plan", "plan_to_node"):
            fn = getattr(self.graph, name, None)
            if fn is None:
                return False
            try:
                params = list(inspect.signature(fn).parameters.values())
            except (TypeError, ValueError):
                return False
            if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
                continue
            if any(p.name == "hazard_zones" for p in params):
                continue
            return False
        return True

    def _plan(self, start_xy, goal, blocked_zones=None):
        # ★ 2026-12-02 201209 Batch2（D006 可回退）：软避让区只透传给 MapGraph，
        #   参与 A* 软惩罚与 `_string_pull` 防回穿；为空/旧桩图不支持时不传 ⇒ 旧行为。
        hazard = self.hazard_zones or None
        kwargs = {}
        if hazard and self._plan_hazard_kw:
            kwargs["hazard_zones"] = hazard
        if isinstance(goal, str):
            return self.graph.plan_to_node(start_xy, goal,
                                           blocked_zones=blocked_zones, **kwargs)
        return self.graph.plan(start_xy, goal, blocked_zones=blocked_zones, **kwargs)

    def _clear_escape_memory(self):
        self._pos_hist = []
        self._stuck_anchor = None
        self._stuck_revisits = 0
        self._escape_candidates = None
        self._escape_idx = 0

    def _point_clearance(self, x, y):
        clr = getattr(self.graph, "clearance", None)
        if clr is None:
            return 0.0
        h, w = clr.shape[:2]
        xi = int(round(float(x)))
        yi = int(round(float(y)))
        if xi < 0 or yi < 0 or xi >= w or yi >= h:
            return 0.0
        return float(clr[yi, xi])

    def _required_clearance(self, x, y):
        if self.probe_clearance_px <= 0.0:
            return 0.0
        return min(self.probe_clearance_px, max(0.0, self._point_clearance(x, y) - 0.5))

    def _detect_oscillation(self, x, y):
        if self.osc_window <= 0:
            return False
        hist = self._pos_hist
        hist.append((float(x), float(y)))
        cap = max(int(self.osc_window), 6)
        if len(hist) > cap:
            del hist[:-cap]
        if len(hist) >= 4:
            d13 = math.hypot(hist[-1][0] - hist[-3][0], hist[-1][1] - hist[-3][1])
            d24 = math.hypot(hist[-2][0] - hist[-4][0], hist[-2][1] - hist[-4][1])
            d12 = math.hypot(hist[-1][0] - hist[-2][0], hist[-1][1] - hist[-2][1])
            if d13 <= 6.0 and d24 <= 6.0 and d12 > self.stuck_px:
                return True
        if len(hist) >= self.osc_window:
            tail = hist[-self.osc_window:]
            xs = [p[0] for p in tail]
            ys = [p[1] for p in tail]
            if math.hypot(max(xs) - min(xs), max(ys) - min(ys)) <= self.osc_span_px * 1.45:
                span = max(
                    math.hypot(a[0] - b[0], a[1] - b[1])
                    for i, a in enumerate(tail)
                    for b in tail[i + 1:]
                )
                if span <= self.osc_span_px:
                    return True
        return False

    def _replan(self, pos):
        plan = self._plan(pos, self._goal_spec, self._all_blocked())
        if plan.get("ok"):
            self.plan_result = plan
            self.waypoints = [tuple(float(v) for v in p) for p in plan["waypoints"]]
            self.wp_idx = 0
            self.goal_xy = tuple(float(v) for v in plan["goal"])
            self.replan_count += 1
            self._clear_escape_memory()
        return plan

    def _current_waypoint(self):
        if not self.waypoints:
            return self.goal_xy or (0.0, 0.0)
        idx = min(max(int(self.wp_idx), 0), len(self.waypoints) - 1)
        return self.waypoints[idx]

    def _advance_waypoints(self, x, y):
        """按到达半径推进路点；**下一个路点必须从当前位置按胶囊净空可见**才许跳过。"""
        total = len(self.waypoints)
        old_idx = self.wp_idx
        req_clear = self._required_clearance(x, y)
        while self.wp_idx < total:
            wp = self.waypoints[self.wp_idx]
            radius = (self._active_goal_arrive_px if self.wp_idx == total - 1
                      else self.arrive_px)
            d_wp = math.hypot(wp[0] - x, wp[1] - y)
            if d_wp > radius + 1e-9:
                # ★ 2026-12-07 b35 P0-2（D006）：略偏越过中间路点 + 直视下一点 → 平滑切点。
                if self._los_pass_advance(x, y, d_wp, req_clear):
                    self.wp_idx += 1
                    continue
                break
            if self.wp_idx >= total - 1:
                # ★ 最终路点：距离进圈还不够，必须真的有视线（隔墙不算到达，
                #   继续沿路点绕过去）。D006 回退：goal_los_required=False。
                if not self._goal_arrived(x, y):
                    break
                return True
            nxt = self.waypoints[self.wp_idx + 1]
            if not self.graph.line_of_sight((x, y), nxt, min_clearance_px=req_clear):
                break
            self.wp_idx += 1
        if self.wp_idx > old_idx:
            self._clear_escape_memory()
        return self.wp_idx >= total

    def _los_pass_advance(self, x, y, d_wp, req_clear):
        """★ 2026-12-07 b35 P0-2（D006 可回退）：略偏越过中间路点时平滑推进。

        三条同时满足才允许 `wp_idx += 1`：
          ① `d_wp <= max(arrive_px*2, 32px)` —— 只在近处略偏时切点，禁远距乱跳；
          ② 玩家已越过 `wp` 沿 `wp→nxt` 的垂面（点积 ≤0）—— 回头找 `wp` 等同倒走；
          ③ `line_of_sight((x,y), nxt, req_clear)` 通过 —— 胶囊净空 100% 不穿墙。
        最终目标点（`wp_idx+1 >= total`）绝不跳过；开关 False 逐字节旧行为。
        """
        if not self.wp_los_pass_advance_enabled:
            return False
        total = len(self.waypoints)
        if self.wp_idx + 1 >= total:
            return False
        if d_wp > max(self.arrive_px * 2.0, 32.0) + 1e-9:
            return False
        wp = self.waypoints[self.wp_idx]
        nxt = self.waypoints[self.wp_idx + 1]
        # 垂面判据：向量 (wp - 玩家) 与 (nxt - wp) 点积 ≤ 0 ⇒ 玩家已在 wp 前方。
        if ((wp[0] - x) * (nxt[0] - wp[0])
                + (wp[1] - y) * (nxt[1] - wp[1])) > 0.0:
            return False
        los = getattr(self.graph, "line_of_sight", None)
        if not callable(los):
            return False
        try:
            return bool(los((x, y), nxt, min_clearance_px=req_clear))
        except TypeError:
            # 老签名（无关键字参数）离线桩：fail-closed 不切点，绝不盲目越点。
            return False
        except Exception:                            # noqa: BLE001
            return False

    def _direction_open(self, x, y, keys, probe_px=10.0):
        """沿 `keys` 预测方向做 0.5 px 采样，校验可走且满足 3D 胶囊最小净空。"""
        d = predicted_unit_vector(keys, self.walker.vec_w, self.walker.vec_d)
        if d is None:
            return True
        walkable = self.graph.walkable
        clr = getattr(self.graph, "clearance", None)
        req_clear = self._required_clearance(x, y)
        h, w = walkable.shape[:2]
        steps = max(1, int(math.ceil(probe_px / 0.5)))
        for k in range(1, steps + 1):
            px = x + d[0] * probe_px * k / steps
            py = y + d[1] * probe_px * k / steps
            xi = int(math.floor(px)); yi = int(math.floor(py))
            if xi < 0 or yi < 0 or xi >= w or yi >= h:
                return False
            if not walkable[yi, xi]:
                return False
            if req_clear > 0.0 and clr is not None and float(clr[yi, xi]) + 1e-6 < req_clear:
                return False
        return True

    def _keys_toward(self, x, y, wp):
        """以 `walker.plan` 为主选键；主选方向 10 px 内撞墙时改取可行次优组合。"""
        dx, dy = wp[0] - x, wp[1] - y
        base = list(self.walker.plan(dx, dy) or [])
        if not base:
            return base
        vw, vd = self.walker.vec_w, self.walker.vec_d
        if vw is None or vd is None:
            return base
        norm = math.hypot(dx, dy)
        if norm <= 1e-9:
            return base
        if self._direction_open(x, y, base):
            return base
        ux, uy = dx / norm, dy / norm
        best = None
        for keys, (vx, vy) in combos_for(vw, vd):
            dot = vx * ux + vy * uy
            if dot <= 0.05:
                continue
            if not self._direction_open(x, y, keys):
                continue
            if best is None or dot > best[0]:
                best = (dot, list(keys))
        return best[1] if best is not None else base

    def _goal_dist(self, x, y):
        if self.goal_xy is None:
            return float("inf")
        return math.hypot(self.goal_xy[0] - x, self.goal_xy[1] - y)

    def _goal_arrived(self, x, y):
        """最终到达判据：距离进圈 **且** 到 goal 有视线（挡墙时继续绕路点）。

        `graph` 没有 `line_of_sight`（离线桩）时只查距离，保持旧桩可用。
        """
        if self._goal_dist(x, y) > self._active_goal_arrive_px + 1e-9:
            return False
        if not self.goal_los_required or self.goal_xy is None:
            return True
        los = getattr(self.graph, "line_of_sight", None)
        if not callable(los):
            return True
        try:
            return bool(los((float(x), float(y)), self.goal_xy,
                            min_clearance_px=0.0))
        except TypeError:
            return True

    def _on_locate_failure(self, obs):
        self.locate_fail += 1
        # 这一拍没有可信位移 ⇒ 不许拿旧基线算"走反了"。
        self._prev_xy = None
        self._prev_target = None
        self._last_keys = None
        reason = obs.get("reason") or "locate_failed"
        if self.locate_fail >= 3 or obs.get("mode") == "same_frame_relative":
            return self._result("fallback_same_frame", [], reason)
        return self._result("hold_stop", [], reason)

    def _try_walk_calib_fallback(self):
        """b36 P0-4：走路态双正交探针联合反解（两键位移均在 walk_min..calib_min 且朝向一致）。"""
        wmin = float(self.calib_walk_fallback_min_px or 0.0)
        if wmin <= 0.0 or len(self._calib_samples) < 2:
            return None
        for i in range(len(self._calib_samples)):
            k1, d1 = self._calib_samples[i]
            s1 = _signs(k1)
            v1 = infer_vectors_from_step(k1, d1, min_px=wmin)
            if v1[0] is None or v1[1] is None:
                continue
            for j in range(i + 1, len(self._calib_samples)):
                k2, d2 = self._calib_samples[j]
                s2 = _signs(k2)
                # 必须分属正交两轴（W/S 轴 vs D/A 轴），防止同轴反号噪声互证
                if not ((s1[0] != 0 and s2[1] != 0)
                        or (s1[1] != 0 and s2[0] != 0)):
                    continue
                v2 = infer_vectors_from_step(k2, d2, min_px=wmin)
                if v2[0] is None or v2[1] is None:
                    continue
                if _angle_between(v1[0], v2[0]) <= 35.0:
                    vw = (0.5 * (v1[0][0] + v2[0][0]),
                          0.5 * (v1[0][1] + v2[0][1]))
                    vd = (0.5 * (v1[1][0] + v2[1][0]),
                          0.5 * (v1[1][1] + v2[1][1]))
                    return vw, vd
        return None

    def _calibration_tick(self, x, y):
        """返回探测键（继续标定）；返回 None 表示已切 `NAVIGATING`。"""
        if self._calib_prev is None:
            return self._issue_probe(x, y)
        dx = x - self._calib_prev[0]
        dy = y - self._calib_prev[1]
        moved = math.hypot(dx, dy)
        if moved >= self.calib_min_px and self._last_keys:
            vw, vd = infer_vectors_from_step(self._last_keys, (dx, dy),
                                             min_px=self.calib_min_px)
            if vw is not None and vd is not None and self.walker.set_vectors(vw, vd):
                self.status = "navigating"
                self._calib_prev = None
                self._calib_samples = []
                self._prev_xy = (x, y)
                self._prev_target = None
                self._last_keys = None
                return None
        elif (self.calib_walk_fallback_min_px > 0.0
              and moved >= self.calib_walk_fallback_min_px
              and self._last_keys):
            self._calib_samples.append((list(self._last_keys), (dx, dy)))
            pair = self._try_walk_calib_fallback()
            if pair is not None:
                vw, vd = pair
                if self.walker.set_vectors(vw, vd):
                    self.status = "navigating"
                    self._calib_prev = None
                    self._calib_samples = []
                    self._prev_xy = (x, y)
                    self._prev_target = None
                    self._last_keys = None
                    if self.log:
                        self.log("[全局导航] 走路态双探针联合标定成功 %s"
                                 % vector_report(vw, vd))
                    return None
        # 撞墙 / 位移不足 / 反解异常 ⇒ 先试**累积位移反解**（P1），再换下一个单键。
        vw, vd, cum = self._try_cum_calib(dx, dy)
        if vw is not None and vd is not None:
            if self.walker.set_vectors(vw, vd):
                self.status = "navigating"
                self._calib_prev = None
                self._calib_samples = []
                self._calib_cum = {}
                self._prev_xy = (x, y)
                self._prev_target = None
                self._last_keys = None
                if self.log:
                    self.log("[全局导航] 累积位移反解标定成功（%d 拍累计 ≥%.1fpx）%s"
                             % (int(cum[2]), self.calib_cum_min_px,
                                vector_report(vw, vd)))
                return None
        # 一轮探完：累积反解还开着就再跑一轮（最多 calib_cum_rounds 轮）。
        self._probe_idx += 1
        if self._probe_idx >= len(self.PROBE_SEQUENCE):
            if self.calib_cum_min_enabled and self._cum_rounds_done < self.calib_cum_rounds - 1:
                self._cum_rounds_done += 1
                self._probe_idx = 0
                if self.log:
                    self.log("[全局导航] 四探针单拍位移均 < %.1fpx → 累积位移反解"
                             "：第 %d/%d 轮重探（累计需 ≥%d 拍且 ≥%.1fpx）"
                             % (self.calib_min_px, self._cum_rounds_done + 1,
                                self.calib_cum_rounds, self.calib_cum_steps,
                                self.calib_cum_min_px))
                return self._issue_probe(x, y)
            self._fail("calibration_failed")
            return []
        return self._issue_probe(x, y)

    def _try_cum_calib(self, dx, dy):
        """★ 2026-12-13 P1（D006 可回退）：**累积位移反解**。

        慢速滑墙场景（真机 4~9px/拍，恒 < `calib_min_px`=6~10）单拍永远反解不出，
        四探针一轮即 `calibration_failed`。这里按「同一按键」把多拍位移矢量累加：

        · 每个按键元组记 `[dx_sum, dy_sum, 拍数]`；
        · 当某键累计拍数 ≥ `calib_cum_steps` 且累计位移 ≥ `calib_cum_min_px`
          ⇒ 用**累加后的位移**反解 `(vec_w, vec_d)`（单位与单拍一致：每拍约一步）。

        返回 `(vw, vd, (dx_sum, dy_sum, n))`；不够条件返回 `(None, None, None)`。
        `calib_cum_min_enabled=False` ⇒ 恒返回 `(None, None, None)`（旧行为）。
        """
        if not self.calib_cum_min_enabled or not self._last_keys:
            return None, None, None
        if self.calib_cum_min_px <= 0.0 or self.calib_cum_steps <= 0:
            return None, None, None
        key = tuple(str(k).lower() for k in self._last_keys)
        rec = self._calib_cum.get(key)
        if rec is None:
            rec = [0.0, 0.0, 0]
            self._calib_cum[key] = rec
        rec[0] += float(dx)
        rec[1] += float(dy)
        rec[2] = int(rec[2]) + 1
        total = math.hypot(rec[0], rec[1])
        if int(rec[2]) < self.calib_cum_steps or total < self.calib_cum_min_px:
            return None, None, None
        vw, vd = infer_vectors_from_step(self._last_keys, (rec[0], rec[1]),
                                         min_px=self.calib_cum_min_px)
        return vw, vd, (rec[0], rec[1], rec[2])

    def _issue_probe(self, x, y):
        keys = list(self.PROBE_SEQUENCE[self._probe_idx])
        self._calib_prev = (float(x), float(y))
        self._prev_xy = (float(x), float(y))
        self._prev_target = None
        self._last_keys = list(keys)
        self.calib_steps += 1
        return keys

    def _handle_heal(self, x, y, moved_px):
        """自愈计数 + 就地重反解（1 步）或回 CALIBRATING；返回 False 表示已失败。"""
        self._angle_drift_streak = 0
        self.self_heal_count += 1
        if self.self_heal_count > self.max_self_heals:
            self._fail("max_self_heals_exceeded")
            return False
        fixed = False
        if (float(moved_px) >= self.calib_min_px and self._last_keys and self._prev_xy):
            dx = x - self._prev_xy[0]
            dy = y - self._prev_xy[1]
            vw, vd = infer_vectors_from_step(self._last_keys, (dx, dy),
                                             min_px=self.calib_min_px)
            if vw is not None and vd is not None and self.walker.set_vectors(vw, vd):
                fixed = True
        if not fixed:
            self.walker.invalidate_vectors("heal_recalibrate")
            self.status = "calibrating"
            self._calib_prev = None
            self._calib_samples = []
            self._probe_idx = 0
            self.calib_steps = 0
            # ★ 2026-12-13 P1：重标定时清累积反解记录。
            self._cum_rounds_done = 0
            self._calib_cum = {}
            self._prev_xy = (x, y)
            self._prev_target = None
            self._last_keys = None
            return True
        if self.log:
            self.log("[全局导航] 反向/回退自愈：就地重反解 %s"
                     % vector_report(self.walker.vec_w, self.walker.vec_d))
        plan = self._replan((x, y))
        if not plan.get("ok"):
            self._fail("replan_failed:%s" % (plan.get("reason") or "unknown"))
            return False
        self._stuck_count = 0
        self._clear_escape_memory()
        self._prev_xy = (x, y)
        self._prev_target = None
        self._last_keys = None
        return True

    def _build_escape_candidates(self, x, y, toward):
        """地图二维空间正交侧移 + 斜后退候选；永不原样重发刚刚卡死的同一键。"""
        tx, ty = float(toward[0]), float(toward[1])
        last_keyset = tuple(sorted(self._last_keys or []))
        vw, vd = self.walker.vec_w, self.walker.vec_d
        if vw is None or vd is None:
            raw = escape_candidates(None, None, self._last_keys or [], toward, backing=True)
            out = []
            for seq in raw or ():
                cand = list(seq)
                if cand and tuple(sorted(cand)) != last_keyset and cand not in out:
                    out.append(cand)
            return out[:3]

        out = []
        seen = set()

        def add_keys(keys):
            if not keys:
                return
            kset = tuple(sorted(keys))
            if kset == last_keyset or kset in seen:
                return
            seen.add(kset)
            out.append(list(keys))

        # 两条地图空间正交向量：优先“前方不撞且 12 px 净空更大”的一侧。
        perps = []
        for px, py in ((-ty, tx), (ty, -tx)):
            ks = plan_keys(px, py, vw, vd)
            if not ks or tuple(sorted(ks)) == last_keyset:
                continue
            opened = int(self._direction_open(x, y, ks))
            clr = self._point_clearance(x + px * 12.0, y + py * 12.0)
            perps.append(((opened, clr), ks))
        perps.sort(key=lambda item: item[0], reverse=True)
        for _score, ks in perps:
            add_keys(ks)

        # 斜后退与纯后退兜底（-135° / +135° / 180°）
        for bx, by in ((-tx - ty, -ty + tx), (-tx + ty, -ty - tx), (-tx, -ty)):
            bn = math.hypot(bx, by)
            if bn <= 1e-9:
                continue
            add_keys(plan_keys(bx / bn, by / bn, vw, vd))
            if len(out) >= 3:
                break
        return out[:3]

    def _escape_tick(self, x, y, *, reason="stuck"):
        """卡死/震荡逃逸：同锚点最多试 3 拍二维正交/后退，重访或耗尽则落临时阻塞圆重规划。"""
        wp = self._current_waypoint()
        tx, ty = wp[0] - x, wp[1] - y
        n = math.hypot(tx, ty)
        toward = (tx / n, ty / n) if n > 0 else (1.0, 0.0)
        if (self._stuck_anchor is None
                or math.hypot(x - self._stuck_anchor[0], y - self._stuck_anchor[1]) > 22.0):
            self._stuck_anchor = (float(x), float(y))
            self._stuck_revisits = 1
            self._escape_candidates = self._build_escape_candidates(x, y, toward)
            self._escape_idx = 0
        else:
            self._stuck_revisits += 1
            if self._escape_candidates is None:
                self._escape_candidates = self._build_escape_candidates(x, y, toward)
                self._escape_idx = 0

        repeated_osc = (reason == "oscillation" and self._stuck_revisits >= 2)
        if (self._escape_idx < len(self._escape_candidates)
                and self._stuck_revisits <= 3
                and not repeated_osc):
            keys = list(self._escape_candidates[self._escape_idx])
            self._escape_idx += 1
            self._stuck_count = 0
            return keys

        # 候选用尽或同点反复震荡/回访 ⇒ 在前方落临时障碍圆（r=10 px）并重规划
        self._clear_escape_memory()
        self._stuck_count = 0
        self.self_heal_count += 1
        if self.self_heal_count > self.max_self_heals:
            self._fail("max_self_heals_exceeded")
            return None
        ahead = min(12.0, max(6.0, n))
        zone = (x + toward[0] * ahead, y + toward[1] * ahead, 10.0)
        self.dynamic_blocked.append(zone)
        if len(self.dynamic_blocked) > 8:
            self.dynamic_blocked = self.dynamic_blocked[-8:]
        plan = self._replan((x, y))
        if not plan.get("ok"):
            # 重规划被窄门堵死时撤回刚加的临时圆再试一次；仍失败才诚实报错
            try:
                self.dynamic_blocked.remove(zone)
            except ValueError:
                pass
            plan = self._replan((x, y))
        if not plan.get("ok"):
            self._fail("replan_failed:%s" % (plan.get("reason") or "unknown"))
            return None
        return None

    def _arrive(self, reason):
        self.status = "arrived"
        self.arrive_reason = reason
        return self._result("arrived", [])

    def _fail(self, reason):
        self.status = "failed"
        self.fail_reason = str(reason)
        if self.log:
            self.log("[全局导航] 失败：%s" % self.fail_reason)
        return self._result("failed", [], self.fail_reason)

    def _result(self, status, keys, reason=None):
        wp = self._current_waypoint() if self.waypoints else self.goal_xy
        x = y = None
        if self._last_obs_xy is not None:
            x, y = self._last_obs_xy
        dist = (self._goal_dist(x, y) if x is not None else None)
        return {
            "status": status,
            "keys": list(keys or []),
            "pos": self._last_obs_xy,
            "target": wp,
            "waypoint_idx": int(self.wp_idx),
            "total_waypoints": len(self.waypoints),
            "dist_to_goal": dist,
            "calib_steps": int(self.calib_steps),
            "self_heal_count": int(self.self_heal_count),
            "replan_count": int(self.replan_count),
            "reason": reason,
        }


# ---------------- 模块级封装（给状态层复用；同 `nav.brain()` 的写法）----------------
_WALKER = None


def walker(cfg=None, log=None):
    """取（或惰性建）全局 `MapWalker`。"""
    global _WALKER
    if _WALKER is None:
        _WALKER = MapWalker(cfg, log)
    elif log is not None and _WALKER.log is None:
        _WALKER.log = log
    return _WALKER


def enabled():
    """总闸（`config.NODE_NAV["enabled"]`）；关掉 → 行为一个字节不变（D006）。"""
    return bool((getattr(config, "NODE_NAV", {}) or {}).get("enabled", False))
