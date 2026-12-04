# -*- coding: utf-8 -*-
"""室内地图**识别**：把「我的位置」地图读成一张**可走面**，用它选靶与绕障。

═══ 需求源头（主人 2026-10-01 真机原话）═══
    「这次脚本确实有了很大进步，室内能走动很多距离并且自动拾取也生效了，
      问题在于**卡在了一个房间的栅栏处**，**不能只靠地图雷达，也要靠地图识别才行**，
      而且**夜视仪没有打开**」

═══ 为什么"只靠雷达"必然卡在栅栏上（本次离线复盘的硬证据）═══
真机日志 `logs/_f11.log` 12:04:44~12:06:25（≈100 秒）是同一个死循环：
    开图 → `目标(1136,537)·room 距离 50px` → 朝目标前进 → `位移≈0（卡住或贴墙）`
    → 退回盲扫 → 盲扫走回同一根栅栏 → 看门狗 L1/L2/L3 → 再开图 → **同一个靶**
`NavBrain._pick_target` 选靶用的是 `MapReader.rooms()` 的 `box` **中心**，而
`rooms()` 给的是**一整个连通的暖棕地板块**（实测 bbox 可跨走廊+房间，如
`(971,457,1118,750)` = `147x293`）。它的**几何中心**可能落在：
  · 墙里 / 栅栏后面 / 地板块之外的空隙 —— 玩家永远走不到；
  · 或者走过得去但**要穿过一根栅栏**（本次就是）。
⇒ 于是"闭环"在骗自己：距离一直在 50~70px，永远到不了 `arrive_px=45`。

═══ 本模块给什么 ═══
把地图面板里的**地板像素**（暖棕 ∪ 冷蓝灰，判据沿用 `hud.MAP_ROOM_BAND` 那套色段
家族）连起来，做形态学闭运算补掉描边细缝，得到一张 `mask`：
    **1 = 能走（地板）/ 0 = 不能走（墙、栅栏、未探明黑区）**
在此之上提供四个**纯函数**（全部离线可测、不发任何输入）：

  · `walkable(img)`        —— 一帧 → `(mask, origin)`；origin 是面板在屏幕上的左上角
  · `legal_target(mask, want)` —— 把"想要的靶"吸附到**玩家所在连通域内、离墙 ≥ min_clear**
                                的最近点；找不到返回 `None`（**宁可放弃，也不给非法靶**）
  · `free_rays(mask, pt)`  —— 以玩家为心向 24 个方向量"还能走多少 px"
  · `detour_point(mask, pt, goal)` —— 卡住时挑一个**绕障点**（朝目标方向里自由行程最大的那条）

═══ 关键设计（别改坏）═══
① **玩家标记必须先填掉**：地图上的金黄圆盘 + 视野扇形是 **UI 覆盖**，不是墙。
   不填的话从玩家出发的每一根射线在 r≈6 就撞上自己 ⇒ 所有方向都"不可走"。
   （本次踩过：`clearance` 全方向返回 4 —— 那不是墙，是我自己。）
② **闭运算核 `CLOSE_K=9`**：实测地图上地板片之间有一条描边细缝（水平扫描宽度
   p50≈5px）。不开闭运算，一整片房间会被切成一堆小连通域，`comp` 判定就没意义了。
③ **射线从 `FREE_R0=24` 起量**：躲开①填掉的那块（半径 20）与角色自身的脚位。
④ **`legal_target` 只吸附、不放宽**：吸附后的点仍然**严格在可走面里**且离墙有净空。
   做不到就返回 `None`，由调用方走"这一拍不导航"的保守分支（D008 不盲动）。
"""
import math

import cv2
import numpy as np

from . import hud, vision

# 形态学闭运算核边长（补掉地板片之间的描边细缝；见模块头 ②）
CLOSE_K = 9
# 连通域最小面积（滤掉噪声小块）
MIN_AREA = 400
# 靶必须离"非可走面"至少这么多 px（距离变换口径）
CLEAR_MIN = 6.0
# 吸附搜索半径：只在 `want` 周围这么大一块里找合法点（够用且便宜）
SEARCH_R = 220
# 自由行程测量的起量半径与上限（见模块头 ③）
FREE_R0 = 24
FREE_MAX = 140
FREE_STEP = 2
FREE_DIRS = 24
# 玩家标记（金盘 + 视野扇形）的填充半径
PLAYER_FILL_R = 20

# ══════════════════════════════════════════════════════════════════════════
# ★★★★ 2026-10-02 夜（P 班·第二步）：**未探明 ≠ 墙** —— 修「黑区当墙」
# ══════════════════════════════════════════════════════════════════════════
# 真机实锤（本班离线量化，`tools/diag_waypoint_zone.py` / `diag_black_zone.py`）：
#   · 室内地图面板里 **66.4% 是未探明黑区**（V≤55），**已成图可走面只有 9.9%**；
#   · 路线 153 点里 **88.1% 落在黑区**（正确口径：67 张**全览**帧统计；
#     用 myloc 帧会得到 77%，两种口径结论一致）；
#   · 真机三局 `不可达（死胡同/全被挡）→ 跳过` = **293 / 48 / 57 次**
#     —— 就是这 88% 被 `legal_target` 判成"附近没有可走点"。
#
# 为什么"黑区"不能一律当墙：
#   地图是**逐步探明**的 —— 开局只画已走过的一小片，其余全黑。而路点抠自
#   `路线指引V2.png`（**整张图已探明**时画的）。用"已探明"当可走面，
#   等价于**要求玩家先到过某处才能规划去那里** ⇒ 新区域永远进不去（教科书式死锁）。
#
# 但也不能把黑区全当可走（会走出地图 / 穿墙）：
#   墙也是暗的。⇒ 采用**前沿带（frontier）**语义：
#     ① **已知可走**（暖棕 ∪ 冷蓝灰）           —— 高置信可走
#     ② **前沿带**（未探明，但**紧邻已知可走**，宽度 ≤ `FRONTIER_PX`）
#                                                —— **可通行（低置信）**：地图边界外
#                                                   一圈大概率仍是可走的，人也只能
#                                                   从已知区走过去
#     ③ **其余**（远离已知区的黑区 / 亮描边）    —— 不可走（墙/地图外）
#   ⇒ 于是"靶在未探明区"也能规划，但走位仍是**一步一探**（人只从已知区往外挪），
#     不会一步跳到地图外。
#
# ⚠️ **可回退**：`FRONTIER_PX = 0` ⇒ 回到旧语义（黑区一律不可走），行为一字不变（D006）。
# ⚠️ 这是**灰度修复**：`walkable()` 返回的 mask 语义要跟着改（见 `walkable` 的
#    `frontier` 参数与 `unknown` 第二返回值），调用方（`indoor_route` / `nav`）
#    要显式选择口径，不许隐式变化。
FRONTIER_PX = 14
#   为什么 14（实测拐点，`tools/diag_black_zone.py`）：可走面占比随扩张半径
#     r=0 → 9.9% ｜ r=4 → 12.3% ｜ r=8 → 14.0% ｜ **r=12 → 15.4%** ｜ r=16 → 16.8%
#   前 12px 收益陡（覆盖走廊半边），之后线性变缓（开始吃进真墙）。
#   ⇒ 取拐点附近的 14px（略宽于 r=12，留一点余量给"半格墙线"）。
#   量纲校验：面板 1050px 宽 ≈ 一栋楼的宽度 ⇒ 14px ≈ 楼的 1.3%，量级合理。

# ══════════════════════════════════════════════════════════════════════════
# ★★★★ 2026-10-02 夜（P 班·第二步·**真因修正**）：**走廊的 V 下限定错了**
# ══════════════════════════════════════════════════════════════════════════
# ⚠️ 上一版把"88% 路点不可达"归因为"黑区当墙"，**归因不完整**。本班用**监督信号**
#    复测（路点是主人画在**可行走路径**上的 ⇒ 它所在像素**本就应该判为可走**）：
#      67 张**全览**帧、3213 个路点像素样本的实测分布（`tools/diag_waypoint_hsv.py`）
#        H 中位 **109**（分位 109~113）｜ S 中位 **81**（59~87）｜ V 中位 **67**（53~88）
#    ⇒ 路点**不是黑区**，而是**冷蓝灰走廊的暗版本**（同一个 H/S 族！）。
#    生产判据 `cool = H90~135 & S≤90 & V 80~200` 卡了 `V≥80`
#    ⇒ **只覆盖 11.1% 的路点像素**，漏掉的那 88% 才被判"不可达"。
#    之前量到的"88% 落在 V≤55 黑区"是用**过窄的 cool 判据**算出来的二次结论，
#    把"暗走廊"错误地并进了"黑区" —— **判据错导致归因错**。
#
# ⚠️⚠️ 为什么**不能**靠 V 阈值修（实测证伪，别再试）：
#   背景（含未探明）里 `V<80` 的像素有 **552k**，其 S 分位 **[81,85,87,89,92]**，
#   与路点 S 中位 81 **几乎完全重叠**；H 也同在 109 一簇
#   ⇒ 「暗走廊」与「未探明」是**同一族色，亮度与饱和度都分不开**
#   （这正是该地图的画法：未探明 = **更暗的同一色系**）。
#   把 V 下限降到 53 能救回 94% 路点，但会把 **44% 的背景**也放进可走面
#   （= 把大片未探明/地图外当可走）—— 那是拿"穿墙"换"可走"，不是修复。
#
# ⇒ 正解 = **两条判据分工**（本班修法）：
#     ① **已知可走**：暖棕 ∪ 冷蓝灰，**V 下限放宽到 `COOL_V_MIN`** —— 把"暗走廊"
#        收回来（这是路点真正落在的地方）；
#     ② **未探明**：**不靠色段判**，改由 `frontier`（前沿带）**从已知区往外扩**
#        逐步接纳 —— 它天然排除"离已知区很远的大片未探明"（=地图外/厚墙）。
#   ⇒ 两者是**互补**的：① 修"暗走廊被漏"，② 修"未探明被当墙"。
#
# ⚠️⚠️ 2026-10-02 夜 **P 班第二步 · 第二次归因修正（本版）** ⚠️⚠️
#
# 上一版（同班稍早）把 V 下限放宽到 45，实测**证伪**：
#   面板可走面从 **1.4% 暴增到 70.1%** ⇒ 等于"未探明当可走" ⇒ 会穿墙/走出地图。
#   **该改动已撤回**（`COOL_V_MIN` 保持 80）。
#
# 为什么"放宽 V"必然失败（本班实测的硬结论，别再试）：
#   「暗走廊」与「未探明」**同族色**（H≈109 / S≈81~92），
#   实测背景 V<80 的 552k 像素 S 分位 [81,85,87,89,92] 与路点 S 中位 81 完全重叠
#   ⇒ **任何**基于 H/S/V 绝对阈值的判据都无法把两者分开。
#
# ★ 真因（第三次、也是最终的归因）：**全览视图把整张地图压暗了，绝对阈值失效。**
#   实测同一批**全览**帧：面板 V 分位 **[42,45,51,60,70]**（中位 **51**），
#   而"路点像素"V 中位 **67** —— 也就是说在全览口径下，**能走的地方反而更亮**，
#   但整体亮度比"我的位置"口径低了约 30~40。生产判据的绝对阈值（V≥80）
#   是按**另一种亮度口径**定的 ⇒ 在全览帧上**必然几乎全部漏检**（实测只中 1.4%）。
#
# ⇒ 正解 = **判据必须相对化**（对当前帧做自适应），有两个候选，本版都实现并验证：
#     · `relative`（默认）：按**本帧面板的亮度分位**划可走面 ——
#       "比本帧中位亮 + 低饱和 + 冷色" ⇒ 自动适配全览/我的位置两种口径；
#     · `absolute`：回到旧的绝对阈值（D006 回退口）。
#   ⚠️ 相对化**只对亮度**做；色相/饱和度仍用绝对区间（它们跨视图稳定，
#      实测 H 中位 109、S 中位 81 在两种口径下一致）。
WALK_MODE = "relative"
# 相对亮的定义：本帧面板 V 的**中位 + 该偏移** 以上算"亮区"。
#   ★★ 2026-10-03 凌晨定标（`tools/diag_waypoint_hsv.py`，67 张真机全览帧、
#      10251 个路点像素样本 —— 路点是主人画在**可行走路径**上的 ⇒ ground truth）：
#      路点像素 (V − 帧中位) 分位：1%:+1 ｜ 5%:+2 ｜ 25%:+14 ｜ 50%:+16 ｜ 75%:+18
#                                ｜ 90%:+35 ｜ 95%:+37 ｜ 99%:+57
#      ⇒ 取 **+0**（= 帧中位）：覆盖 99% 路点。旧值 +10 会切掉约 20% 的路点像素
#        （暗走廊的那半边），是"路点连线可走率只有 45%"的成因之一。
WALK_V_REL = 0.0
# 相对模式下**饱和度的上界**（低饱和 = 地板/走廊；高饱和 = 暖棕房间/金盘/红怪）。
#   实测路点 S 中位 81、分位 59~87 ⇒ 用 **95** 作上界（比旧值 90 略宽，
#   因为全览下饱和度也会有轻微压缩）。
WALK_S_MAX_REL = 95
# 相对模式下**色相**仍限定在"冷色"（与 `COOL_HUE` 同口径）
WALK_HUE_REL = (90, 135)
# ★★★ 亮度**上限**（相对模式）——**必须用固定偏移，不能用分位**。
#   ⚠️ 首版用「本帧 V 的 88 分位」（`WALK_V_CEIL_PCT`）当上限，实测在本帧上
#      等效偏移只有 **+16**（中位 51、88 分位 67），而路点 90% 分位在 **+35**
#      ⇒ **把 10% 以上的路点像素切掉了**，路点连线可走率只剩 **45.4%**
#      （这就是"走廊断成一段一段、角色走两步停一步"的成因）。
#      已删 `WALK_V_CEIL_PCT`，防再有人用它。
#   ★ 定标（同上 `diag_waypoint_hsv.py`）：路点 98% ≈ **+45**、99% = +57；
#     取 **+45**（覆盖 98% 路点）。
#   ⚠️ 它挡的是**比地板亮得多**的极端高光（绝对值 ≈ 中位51+45=96，仍远低于
#      V≥200 的 UI 高光带）。与下限配对：**下限挡未探明暗区、上限挡极端高光**。
WALK_V_CEIL_REL = 45.0

# ---- `WALK_MODE="absolute"`（回退口）用的**旧绝对阈值**，一字未改 ----
#   它们是 2026-10-01 按"我的位置"口径标定的；**在全览口径下会几乎全漏**
#   （实测只中 11~15% 的路点像素）—— 这就是本班要修的东西，保留只为 D006 回退。
COOL_HUE = (90, 135)
COOL_S_MAX = 90
COOL_V_MIN = 80
COOL_V_MAX = 200





def _bands(roi):
    """面板 ROI → `(暖棕, 冷蓝灰, 金黄玩家)` 三个布尔掩码。

    ⚠️ 冷蓝灰（走廊）的判据有**两种口径**，由 `WALK_MODE` 选：
      · `"relative"`（默认）：**亮度阈值相对本帧**（本帧 V 中位 + `WALK_V_REL`）
        —— 必需，因为**全览视图会把整张地图压暗**（实测中位 V=51 vs 我的位置 ≈80+），
           绝对阈值在全览帧上只中 1.4% ⇒ 那就是"室内走不通"的真因；
      · `"absolute"`：旧行为（V 80~200），D006 回退口。
    ⚠️ 色相/饱和度**仍用绝对区间** —— 实测它们跨视图稳定（H 中位 109、S 中位 81）。
    """
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    b = hud.MAP_ROOM_BAND
    warm = _band(H, S, V, b["hue"], b["sat_min"], b["val_min"],
                 b.get("sat_max", 255), b.get("val_max", 255))
    if str(WALK_MODE).lower() == "absolute":
        cool = _band(H, S, V, COOL_HUE, 0, COOL_V_MIN, COOL_S_MAX, COOL_V_MAX)
    else:
        v_floor = float(np.median(V)) + float(WALK_V_REL)
        v_ceil = float(np.median(V)) + float(WALK_V_CEIL_REL)
        cool = ((H >= WALK_HUE_REL[0]) & (H <= WALK_HUE_REL[1]) &
                (S <= WALK_S_MAX_REL) & (V >= v_floor) & (V <= v_ceil))
    pb = hud.MAP_PLAYER_BAND
    gold = _band(H, S, V, pb["hue"], pb["sat_min"], pb["val_min"], 255, 255)
    return warm, cool, gold


def _band(H, S, V, hue, sat_min, val_min, sat_max, val_max):
    return ((H >= hue[0]) & (H <= hue[1]) & (S >= sat_min) & (S <= sat_max)
            & (V >= val_min) & (V <= val_max))


def walkable(img, close=CLOSE_K, min_area=MIN_AREA, player=None, frontier=FRONTIER_PX):
    """一帧真彩 BGR → `(mask, origin)`；读不到面板返回 `(None, None)`。

    `mask` 是 `hud.MAP_PANEL` 尺寸的 `uint8`（1 = 可走），`origin` = 面板左上角屏幕坐标。
    `player`（屏幕坐标 `(x, y)`，可选）给了就把玩家标记那块**当可走**填平 ——
    没有它就现场用金黄掩码找（找不到就不填，见模块头 ①）。

    ★★★★ 2026-10-02 夜（P 班·第二步）：`frontier` 参数 = **未探明区怎么算**。

    | `frontier` | 语义 | 何时用 |
    |---|---|---|
    | `0` | **旧语义**：只有"已知可走"（暖棕 ∪ 冷蓝灰）算可走，未探明一律当墙 | D006 回退口 |
    | `>0`（默认 `FRONTIER_PX`） | **新语义**：已知可走 ∪ **紧邻已知区 ≤ frontier px 的未探明像素**（前沿带） | 生产默认 |

    为什么必须有新语义（真机实锤，见 `FRONTIER_PX` 段的完整证据链）：
      室内地图 **66% 是未探明黑区**，而**88% 的路点落在黑区** ⇒ 旧语义下这些点
      一律被判"不可达 → 跳过"（真机三局 293/48/57 次）⇒ 153 点路线走不通。
      根因是**逻辑死锁**：要求"先到过才能规划去那里"。

    ⚠️ 语义变化**只在 `frontier>0` 时发生**，且**调用方显式传参**才生效 ——
    默认值改了，但所有既有调用点都在 `frontier` 上走同一份 `FRONTIER_PX`，
    回退只需在 `config` 里把它设成 0（或调用方显式传 0）。
    """
    if img is None:
        return None, None
    try:
        x1, y1, x2, y2 = hud.MAP_PANEL
        roi = img[y1:y2, x1:x2]
        if roi.size == 0:
            return None, None
        warm, cool, gold = _bands(roi)
        known = (warm | cool).astype(np.uint8)
        m = known
        if frontier and int(frontier) > 0:
            # ★ 前沿带：把"已知可走"**膨胀** frontier px 得到可通行上界，
            #   但它**只容许"未探明"被纳入** —— 明确判为墙的东西（亮描边）
            #   不该被吃掉。实测亮描边只占 0.1%（58/987000），影响极小，
            #   但语义上必须写清：**膨胀只在未探明像素上生效**。
            k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                          (2 * int(frontier) + 1,) * 2)
            grown = cv2.dilate(known, k)
            m = np.where(known > 0, 1, 0).astype(np.uint8)
            m = np.maximum(m, ((grown > 0) & _unknown_mask(roi)).astype(np.uint8))
        if player is not None:
            px, py = int(player[0]) - x1, int(player[1]) - y1
            if 0 <= px < m.shape[1] and 0 <= py < m.shape[0]:
                cv2.circle(m, (px, py), PLAYER_FILL_R, 1, -1)
        elif gold.any():
            m = m.copy()
            m[gold] = 1
        if close and close >= 3:
            m = cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                                 np.ones((int(close), int(close)), np.uint8))
        if min_area and min_area > 0:
            m = _keep_big(m, int(min_area))
        return m, (x1, y1)
    except Exception:
        return None, None


def _unknown_mask(roi):
    """「未探明」像素：**低亮度**且**不属于已知可走色段**。

    ⚠️ 判据只能**看亮度**，不能再加别的条件 —— 实测「暗走廊」与「未探明」
       是同一族色（H109/S81~92），靠饱和度/H 分不开（见 `COOL_V_MIN` 段）。
       所以"未探明"的定义**只能是**"亮度比已知可走更低"，
       而"它到底能不能走"由 `frontier` 前沿带（是否紧邻已知区）决定。
    ⚠️ 阈值 `UNKNOWN_V_MAX`：路点 V 的 5% 分位是 53 ⇒ 未探明取 **< 53**，
       与 `COOL_V_MIN=45` 有意留一段**重叠带（45~53）**：那段既算"暗走廊可走"
       （被 ① 纳入）又算"未探明"（被 ② 准备纳入），二者取并集，不会漏。
    """
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    return hsv[:, :, 2] < UNKNOWN_V_MAX


# 「未探明」的亮度上限（见 `_unknown_mask` 的注释）
UNKNOWN_V_MAX = 53


def _keep_big(mask, min_area):
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, 8)
    keep = np.zeros_like(mask)
    for i in range(1, n):
        if st[i, 4] >= min_area:
            keep[lab == i] = 1
    return keep


def components(mask):
    """`(标签图, 面积降序的 [面积, ...])`；标号 0 = 背景。"""
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask, 8)
    areas = [(int(st[i, 4]), i) for i in range(1, n)]
    areas.sort(reverse=True)
    return lab, [a for a, _ in areas], {i: a for a, i in areas}


def comp_of(mask, pt):
    """`pt` 所在的连通域标号（0 = 不在可走面里）。"""
    lab, _a, _d = components(mask)
    x, y = int(pt[0]), int(pt[1])
    if not (0 <= y < lab.shape[0] and 0 <= x < lab.shape[1]):
        return 0
    return int(lab[y, x])


def clearance(mask):
    """到最近"不可走像素"的距离（L2）。可走面之外的像素为 0。"""
    return cv2.distanceTransform(mask.astype(np.uint8), cv2.DIST_L2, 3)


def legal_target(mask, want, comp=None, min_clear=CLEAR_MIN, search_r=SEARCH_R):
    """把 `want` 吸附到**合法靶**：可走面内、净空 ≥ `min_clear`、与 `comp` 同连通域。

    返回 `(point, info)`；**找不到就返回 `(None, info)`** —— 宁可不导航，也不给
    一个玩家永远走不到的靶（那正是"卡在栅栏却以为还差 50px"的成因）。
    `info` = `{"snapped": px, "clear": px, "reason": str}`，只用于日志。
    """
    if mask is None or want is None:
        return None, {"snapped": None, "clear": None, "reason": "没有可走面"}
    h, w = mask.shape
    wx, wy = int(round(float(want[0]))), int(round(float(want[1])))
    x0, x1 = max(0, wx - int(search_r)), min(w, wx + int(search_r) + 1)
    y0, y1 = max(0, wy - int(search_r)), min(h, wy + int(search_r) + 1)
    if x1 <= x0 or y1 <= y0:
        return None, {"snapped": None, "clear": None, "reason": "搜索窗为空"}
    sub = mask[y0:y1, x0:x1]
    want_in = bool(0 <= wy < h and 0 <= wx < w and mask[wy, wx])
    if not want_in and not sub.any():
        return None, {"snapped": None, "clear": None, "reason": "附近没有可走面"}
    d = clearance(mask)[y0:y1, x0:x1]
    ok = (sub > 0) & (d >= float(min_clear))
    if comp:
        lab, _a, _d2 = components(mask)
        ok = ok & (lab[y0:y1, x0:x1] == int(comp))
    ys, xs = np.where(ok)
    if xs.size == 0:
        return None, {"snapped": None, "clear": None,
                      "reason": "附近没有净空 ≥%.0fpx 的可走点" % min_clear}
    dx = xs + x0 - wx
    dy = ys + y0 - wy
    k = int(np.argmin(dx.astype(np.int64) ** 2 + dy.astype(np.int64) ** 2))
    px, py = int(xs[k] + x0), int(ys[k] + y0)
    snap = math.hypot(px - wx, py - wy)
    return (px, py), {"snapped": snap, "clear": float(d[ys[k], xs[k]]),
                      "reason": "合法（已吸附 %.0fpx）" % snap if snap > 1.5 else "合法"}


def free_rays(mask, pt, n_dir=FREE_DIRS, r0=FREE_R0, max_r=FREE_MAX, step=FREE_STEP):
    """以 `pt` 为心向 `n_dir` 个方向量自由行程。

    返回 `[(角度°, 可走 px), ...]`，角度 0° = 屏幕右（x+），顺时针增大（y 向下）。
    **第一格就撞墙 → 返回 0**（"这个方向连 r0 都出不去"）。
    """
    if mask is None or pt is None:
        return []
    h, w = mask.shape
    cx, cy = int(pt[0]), int(pt[1])
    out = []
    for k in range(int(n_dir)):
        a = 360.0 * k / float(n_dir)
        rad = math.radians(a)
        dx, dy = math.cos(rad), math.sin(rad)
        r = float(r0)
        while r <= float(max_r):
            x = int(round(cx + dx * r))
            y = int(round(cy + dy * r))
            if not (0 <= x < w and 0 <= y < h) or mask[y, x] == 0:
                break
            r += float(step)
        out.append((a, max(0.0, r - float(step))))
    return out


def ang_diff(a, b):
    """两个角度之差，归一到 `(-180, 180]`。"""
    d = (float(a) - float(b)) % 360.0
    if d > 180.0:
        d -= 360.0
    return d


def detour_point(mask, pt, goal, rays=None, max_angle_deg=100.0,
                 reach=0.7, max_reach=120.0, min_clear=CLEAR_MIN, comp=None):
    """卡住时挑一个**绕障点**：朝目标方向那一侧的扇面里，自由行程最大的那条。

    返回 `(point, info)`；挑不出（哪儿都堵）返回 `(None, info)`。

    规则（**纯几何，不含任何"猜"**）：
      ① 只考虑与"玩家→目标"夹角 ≤ `max_angle_deg` 的方向（不能绕到反方向去）；
      ② 在这些方向里取自由行程**最大**者（平局取更靠近目标方向的）；
      ③ 步长 = `reach × 自由行程`，但不超过 `max_reach`；
      ④ 落点必须过 `legal_target`（净空 ≥ `min_clear` 且与玩家同连通域）。
      ⇒ 所以绕障点**一定站得住**，而不是"朝那个方向硬顶"。
    """
    if mask is None or pt is None or goal is None:
        return None, {"reason": "缺可走面/玩家/目标"}
    rays = rays if rays is not None else free_rays(mask, pt)
    if not rays:
        return None, {"reason": "量不出自由行程"}
    gx, gy = float(goal[0]) - float(pt[0]), float(goal[1]) - float(pt[1])
    if math.hypot(gx, gy) <= 0:
        return None, {"reason": "目标与玩家重合"}
    ang_goal = math.degrees(math.atan2(gy, gx))
    best = None
    for a, free in rays:
        if free < FREE_R0:
            continue                      # 这个方向连起步都出不去
        dev = abs(ang_diff(a, ang_goal))
        if dev > float(max_angle_deg):
            continue
        # 先比自由行程（越大越好），再比"更贴目标方向"（偏差越小越好）
        key = (round(free, 1), -dev)
        if best is None or key > best[0]:
            best = (key, a, free, dev)
    if best is None:
        return None, {"reason": "朝目标一侧 100° 扇面内没有可走方向（三面堵住）"}
    _k, ang, free, dev = best
    step = min(float(max_reach), float(reach) * float(free))
    rad = math.radians(ang)
    want = (int(round(float(pt[0]) + math.cos(rad) * step)),
            int(round(float(pt[1]) + math.sin(rad) * step)))
    pt2, info = legal_target(mask, want, comp=comp, min_clear=min_clear)
    info = dict(info)
    info.update({"angle": ang, "free": free, "dev": dev, "step": step})
    if pt2 is None:
        info["reason"] = "绕障落点不合法：" + str(info.get("reason"))
    return pt2, info
