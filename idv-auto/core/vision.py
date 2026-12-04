"""感知层：HSV 分割 · 条状检测 · 模板匹配 · 可视化。

设计原则（来自实测教训）：
  - 指引线/脚印跟随必须是**视觉伺服**（找线 → 算偏移 → 修正），不是模板匹配
  - 血条/体力/负重/耐久用**像素比例 + 滞后阈值**，不要 OCR（快 100 倍且更稳）
  - 数值文本只在需要时**局部** OCR（全屏 OCR 一帧 100ms+，会拖垮闭环）
"""
import cv2
import numpy as np


# ---------------- 基础 ----------------
def to_hsv(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2HSV)


def mask_range(img, lo, hi, blur=0):
    """BGR 图 → 指定 HSV 区间的白黑掩码。lo/hi 形如 (h, s, v)。"""
    hsv = to_hsv(img)
    if blur:
        hsv = cv2.GaussianBlur(hsv, (blur | 1, blur | 1), 0)
    return cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))


def roi(img, box):
    x1, y1, x2, y2 = box
    return img[y1:y2, x1:x2]


def as_contiguous(img):
    """喂 rapidocr 前必须做：numpy 切片是非连续视图，会导致 OCR 静默返回 0 结果。"""
    return np.ascontiguousarray(img)


# ---------------- 条状检测（体力/负重/耐久） ----------------
def find_bar(img, box, hue_lo, hue_hi, vertical=False, min_sat=60, min_val=60):
    """在 ROI 内找出「有颜色的填充条」占整条的比例。

    做法：把 ROI 按饱和度阈值二值化，取每列（或行）的占比，超过 50% 视为填充。
    返回 (ratio, filled_box)。ratio=0 表示空条或未找到。

    ⚠️ 阈值必须用 fill_bar(self_test) 同款合成条校准；上线后用真实截图复校。
    """
    r = roi(img, box)
    if r.size == 0:
        return 0.0, None
    hsv = to_hsv(r)
    lo = np.array((hue_lo, min_sat, min_val), np.uint8)
    hi = np.array((hue_hi, 255, 255), np.uint8)
    m = cv2.inRange(hsv, lo, hi) > 0

    if vertical:
        frac = m.mean(axis=1)          # 每行
        ratio = float((frac > 0.5).mean())
        idx = np.where(frac > 0.5)[0]
        fb = (box[0], box[1] + int(idx.min()), box[2], box[1] + int(idx.max()) + 1) if idx.size else None
    else:
        frac = m.mean(axis=0)          # 每列
        ratio = float((frac > 0.5).mean())
        idx = np.where(frac > 0.5)[0]
        fb = (box[0] + int(idx.min()), box[1], box[0] + int(idx.max()) + 1, box[3]) if idx.size else None
    return ratio, fb


class Hysteresis:
    """滞后阈值：避免比例在阈值附近抖动导致状态反复横跳。"""

    def __init__(self, high=0.35, low=0.20, state=False):
        self.high, self.low, self.state = high, low, state

    def update(self, ratio):
        if self.state and ratio < self.low:
            self.state = False
        elif not self.state and ratio > self.high:
            self.state = True
        return self.state


class Debounce:
    """**布尔信号**的计数式去抖（`Hysteresis` 是比例式，管不了"有/无"这种量）。

    `update(flag)` 返回去抖后的状态：
        · 连续 `on_k` 帧为真 → 置位
        · 连续 `off_k` 帧为假 → 复位
        置位与复位之间**保持不变** —— 这就是去抖。

    ⚠️ **单位是帧** ⇒ 永远要连着"主循环多少 Hz"一起读它。本项目 in-match
       实测 ≈22–27 Hz（`tools/probe_tick_rate.py`：每 tick 44–45ms，`guides` 检测是大头）
       ⇒ **1 帧 ≈ 40–45ms**。若以后大幅改了每 tick 的感知成本，帧数要按秒重算。

    ★ 为什么需要它（**2026-09-27 真机实测，数字写进注释免得以后被"优化"掉**）：
      `p.guides`（`vision.trace_any_guide`）是**逐帧闪断**的。局内连抓 300 帧统计：
        · 有线帧只有 **68/300（23%）**
        · 「有线」共 33 段，其中 **19 段长度只有 1 帧**（58% 是单帧闪断）
      主循环里 `tasks/states.py` 的 `Explore ↔ FollowLine` 在单帧闪断上**反复横跳**。
      **后果是致命的**：每次转移都会调 `_Base.exit() → release() → motion.stop()`，
      于是 W 键被"按 1 拍、松 1 拍"反复打断 ——
      **即使 `READY["motion"]=True`，角色也只会原地抽动，根本走不起来。**
      ⇒ `on_k=2`：把那些**单帧闪现**滤掉（19/33 个"有线段"只有 1 帧）。

    ★★ 2026-09-28 真机试跑后**重标 `off_k`**（旧值 5 只 ≈0.2s，真机上**仍横跳**）：
      改用 `tools/probe_guide_gaps.py` 扫**整局**录制帧（`shots/route_0928`，2094 帧 ×≈0.5s）：
        · 有线 1187/2094（57%）
        · 「无线」间隙（= 该跨过去的闪断）：**约 2/3 ≤0.5s**，少量 1–3s，
          另有一批 **≥5s 的真消失**（最长 76s）。
      ⇒ 分布连续、**没有干净空档可卡** ⇒ 宽度只能是个**取舍**（已上报主人拍板）：
        取 **40 帧 ≈ 1.8s @22.5Hz** —— 跨掉 ≤1.5s 那一档（累计 63.8%），
        真机试跑观测到的 0.2–0.5s 断点有充足余量；**≥5s 的真消失照旧会退出**。
        （未取"3–5s 那个最浅的谷"：那要 ≈72 帧，闭眼直走 ≈2m，太贪。）
      ⚠️ 代价：闪断期间 `FollowLine` 走的是"**保持按键**"那条分支 → 角色沿最后朝向
        **继续直走**（`motion.turn()` 是一次性拖动脉冲、不是持续键 ⇒ 不会原地打转）。
        `off_k` 再往上调 = 闭眼直走更久 → 有撞墙风险，别贪。
    """

    def __init__(self, on_k=2, off_k=5, state=False):
        self.on_k = max(1, int(on_k))
        self.off_k = max(1, int(off_k))
        self.state = bool(state)
        self._on = 0
        self._off = 0

    def update(self, flag):
        if flag:
            self._on += 1
            self._off = 0
        else:
            self._off += 1
            self._on = 0
        if not self.state and self._on >= self.on_k:
            self.state = True
        elif self.state and self._off >= self.off_k:
            self.state = False
        return self.state

    def reset(self, state=False):
        self.state = bool(state)
        self._on = self._off = 0



# ---------------- 线跟随（视觉伺服的核心） ----------------
# ✅ 2026-09-27 二次标定完成，改用**无损 PNG**（pngshots/p03,p05,p06,p08，主人用 MuMu 截图键抓的）
#
# 智者技能会生成**两种**指引线，用途不同，颜色/粗细都不同：
#   金色线 = 指向**大宝箱**：H≈17, S 148-200, V≈229，较**粗**（厚度 ~14px），亮金色
#   蓝色线 = 指向**小木箱**：H≈94, S **77-94**（淡青，饱和度不高）, V **157-212**，较**细**（厚度 ~6px）
#
# ⚠️ 上一轮失败的原因（记录以免重犯）：
#   原判据用了 `S<=100 & V>=210`。而蓝色线的 V 只有 157-212 —— **V 门槛设高了，把真线挡在外面**；
#   同时"角色自己的白帽白衣"又亮又低饱和，正好落进判据，导致 54.3% 假阳性。
#   进一步：**近白/淡青像素的色相 H 不稳定**，加死色相区间会漏线。
#
# 当前策略：**分别给两条线各自的色带 + 形态学开运算剔粗块（只留细结构）+ 厚度上限**。
GUIDE_BANDS = {
    "gold": dict(hue=(12, 32), sat_min=110, sat_max=255, val_min=170),   # 大宝箱
    "blue": dict(hue=(80, 135), sat_min=60, sat_max=110, val_min=150),   # 小木箱
}
GUIDE_ROI_Y = (0.05, 0.97)          # 下界放宽到 0.97：实测线会贴到屏幕底部(y≈983-1046)
# ★ 横向 ROI（2026-09-28 新增，修**89.7% 的那条假阳性**「静止 UI 条」）
#   症状：`route_0928` 整局 1174 次 blue 检出里 **1053 次（89.7%）是同一个静止 UI 条**，
#         框恒为 `(1763,180,18,80)`（局内右侧「导航至出口」/ 备战厅「任务」卡片左边缘），
#         `th=3.73 / dx=0.32 / len=80` 全程不变 —— **它同时骗过颜色、细度、轨迹平滑三道闸**。
#   量化（1174 次检出的 cx=(x+bw/2)/w 分布，见 TABLE 取证 `shots/route_0928/_guide_blue`）：
#         非主框 121 次：cx 0.05–0.802 **连续**（真线/世界里的其它亮结构）
#                       → **0.85–0.90 干净空档，0 个** ←
#                       → 0.92–1.00 共 11 次（全是右栏 UI，x≥1767）
#         真线（无损正样本）cx 落在 0.44–0.74w，**最高右边缘 0.797w**。
#   ⇒ 取右界 **0.88w**：距最右真线 0.083w(=159px)、距左最近的右栏 UI 0.044w(=78px)，
#        两侧余量都够；左界 0.03w 只用来避开屏幕最左边缘的过曝反光。
#   ⛔ 注意：这是**位置单帧判据**，只对「位置固定的 UI」有效。UI 若换位置/换界面会失效，
#        将来更稳的是加**时间维**判据（同一框连续 N 帧落在同一像素 且 画面在变 ⇒ UI）。
GUIDE_ROI_X = (0.03, 0.88)
GUIDE_MIN_AREA = 150
GUIDE_MAX_THICK = 20.0              # 平均每行像素数上限（角色人形约 50+）
GUIDE_OPEN_K = 13                   # 开运算核：粗于此的结构被当成"块"剔除
# ★ 轨迹平滑度上限（2026-09-27 新增，修一个**真实误检**）
#   症状：**角色自己的草帽**是金黄色 + 边缘有锯齿状毛边，能完整通过 gold 的
#         颜色判据（H[12,32] S≥110 V≥170）与细度判据（面积/最长边 ≤20）——
#         实测 evac2/s02 与 s06 的 gold 检出框里，**是草帽不是线**。
#   区别：真指引线是**一条平滑延伸的带**；草帽毛边是**锯齿**。
#   度量：`dx_std` = trace 里**相邻行 x 偏移的标准差**。
#   实测分布（⚠️ 样本量小：正 2 / 负 2，够用但不够厚，日后要补样本复验）：
#         真线 p03 dx_std=1.31 ｜ p05 dx_std=1.44（p05 还是条弧线，弯的也照样过）
#         草帽 s02 dx_std=3.27 ｜ s06 dx_std=4.67
#         → **空档 1.44~3.27**，阈值取中间的 2.5（两侧余量都 >0.7）
GUIDE_MAX_DX_STD = 2.5


def trace_guide_line(img, kind="blue", roi_y=None, roi_x=None, min_area=None,
                     max_thick=None, open_k=None, max_dx_std=None):
    """提取并追踪指引线。kind = 'gold'（大宝箱）/ 'blue'（小木箱）。

    roi_y / roi_x：归一化 ROI（(lo,hi)），只在此窗内取像素。默认见 GUIDE_ROI_Y/X。
    roi_x 右界默认 0.88w —— 排掉右侧那条位置固定的 UI（占 route_0928 blue 检出的 89.7%）。

    返回 dict:
        found / kind / box / area / trace[(y,x)] / top / bottom
        dir_dx    top_x - bottom_x   ← **负 = 目标在左，正 = 目标在右**
        dir_norm  dir_dx / (屏幕半宽) → 直接喂 PID
        length / thickness / dx_std / mask / axis
        axis      'v' 竖向（逐行扫）/ 'h' 横向（逐列扫）—— 见下方"主轴自适应"
        top / bottom  取「远端（目标端）/ 近端（靠角色端）」，由离屏幕底中的距离定；
                      **竖向线与原实现逐字等价**（top=上端、bottom=下端）
    """
    b = GUIDE_BANDS.get(kind)
    if b is None:
        raise ValueError(f"未知的线类型 {kind!r}，可选 {list(GUIDE_BANDS)}")
    roi_y = roi_y or GUIDE_ROI_Y
    roi_x = roi_x or GUIDE_ROI_X
    min_area = GUIDE_MIN_AREA if min_area is None else min_area
    max_thick = GUIDE_MAX_THICK if max_thick is None else max_thick
    open_k = GUIDE_OPEN_K if open_k is None else open_k
    max_dx_std = GUIDE_MAX_DX_STD if max_dx_std is None else max_dx_std
    h, w = img.shape[:2]

    hsv = to_hsv(img)
    m = cv2.inRange(hsv,
                    np.array((b["hue"][0], b["sat_min"], b["val_min"]), np.uint8),
                    np.array((b["hue"][1], b["sat_max"], 255), np.uint8))
    roi = np.zeros_like(m)
    y0, y1 = int(h * roi_y[0]), int(h * roi_y[1])
    x0, x1 = int(w * roi_x[0]), int(w * roi_x[1])
    roi[y0:y1, x0:x1] = m[y0:y1, x0:x1]

    # 开运算：只有"粗块"能存活 → 从 roi 里减掉它们，剩下的就是"细结构"
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_k, open_k))
    thick = cv2.morphologyEx(roi, cv2.MORPH_OPEN, k)
    thin = cv2.bitwise_and(roi, cv2.bitwise_not(thick))

    n, labels, stats, _ = cv2.connectedComponentsWithStats(thin, 8)
    cands = []
    for i, s in enumerate(stats[1:], 1):
        x, y, bw, bh, area = (int(v) for v in s)
        longest = max(bw, bh)
        # ⚠️ 2026-09-28 去掉 `bh < 30`（D036）：它是个**隐含"竖向为主"**的假设，
        #    把 s26 那种「横向为主」的线整个毙掉（连通域 (238,509,128,21)：area/th 全合格）。
        #    ⇒ 门槛挪到下面对**扫描轴**的选择里（`bh>=30` 逐行 / `bh<30` 逐列），
        #    这里只留「最长边 ≥ 80」（横向线的 longest = bw，同样成立）。
        if area < min_area or longest < 80:
            continue
        # 细度 = 面积 / 最长边。线是"细"的（6~20），角色人形是"粗"的（50+）。
        # 注意：金色线的包围盒是**横宽**的（如 147x69），所以不能用"纵向为主"来筛。
        th = area / max(1, longest)
        if th > max_thick:
            continue
        cands.append((area, i, x, y, bw, bh, th))
    if not cands:
        return {"found": False, "kind": kind, "mask": thin, "box": None,
                "trace": [], "dir_dx": 0, "dir_norm": 0.0, "length": 0,
                "thickness": 0.0}

    area, i, x, y, bw, bh, th = max(cands)
    sel = (labels == i)
    # ★ 2026-09-28 主轴自适应（D036）：原实现**只逐行扫** ⇒ `length = bh`、
    #   `dir_dx = top_x - bot_x` 天生只认竖向线；横向线的 dir_dx 会退化成噪声。
    #   **分水岭用 `bh`（不是宽高比）**：实测「宽高比 ≈1.9 的草帽」与「真横向线 s26」都
    #   是 bw>bh，靠宽高比分不开；但 `bh` 分得开 —— 草帽 bh=55/78（够高，逐行追踪仍能
    #   量出锯齿 → 靠 GUIDE_MAX_DX_STD 挡下），s26 bh=21（太扁，逐行追踪无意义、必切逐列）。
    #   ⇒ `bh >= 30` 一律逐行（**与旧实现逐字等价**，草帽等负样本回归全靠它）；
    #      `bh < 30` 切逐列 —— 这正是旧 `bh < 30` 门槛误杀的那一类（s26），现在被救回。
    #   trace 一律保持 [(y, x)] 格式，调用方/画图不用改。
    vertical = bh >= 30
    trace = []
    if vertical:
        for yy in range(y, y + bh):
            xs = np.where(sel[yy])[0]
            if xs.size:
                trace.append((float(yy), float(xs.mean())))
        length = bh
    else:
        for xx in range(x, x + bw):
            ys = np.where(sel[:, xx])[0]
            if ys.size:
                trace.append((float(ys.mean()), float(xx)))
        length = bw
    if len(trace) < 4:
        return {"found": False, "kind": kind, "mask": thin, "box": (x, y, bw, bh),
                "trace": trace, "dir_dx": 0, "dir_norm": 0.0, "length": length,
                "thickness": th, "dx_std": 0.0, "axis": "v" if vertical else "h"}

    # ★ 轨迹平滑度：锯齿状结构（角色草帽的毛边）在这里被挡下 —— 见 GUIDE_MAX_DX_STD
    #   竖向看"相邻行的 x 抖动"；横向看"相邻列的 y 抖动"（同一个判据，换个轴）。
    offs = np.array([p[1] if vertical else p[0] for p in trace], dtype=np.float64)
    dx_std = float(np.std(np.diff(offs))) if offs.size > 1 else 0.0
    if max_dx_std is not None and dx_std > max_dx_std:
        return {"found": False, "kind": kind, "mask": thin, "box": (x, y, bw, bh),
                "trace": trace, "dir_dx": 0, "dir_norm": 0.0, "length": length,
                "thickness": th, "dx_std": dx_std, "reject": "jagged",
                "axis": "v" if vertical else "h"}

    # 方向：**近端 = 离角色（屏幕底中 (w/2, h)）更近的那端**，远端 = 目标所在端。
    #   · 竖向线：近端必是 trace[-1]（y 大 = 靠屏幕下）⇒ dir_dx = trace[0].x - trace[-1].x，
    #     **与原实现逐字等价**（已用 selftest 的合成线核对）。
    #   · 横向线：近端是离屏幕中轴更近的那端 ⇒ dir_dx 指向目标所在的一侧。
    (a_y, a_x), (b_y, b_x) = trace[0], trace[-1]
    da = (a_x - w / 2.0) ** 2 + (a_y - h) ** 2
    db = (b_x - w / 2.0) ** 2 + (b_y - h) ** 2
    (top_y, top_x), (bot_y, bot_x) = ((a_y, a_x), (b_y, b_x)) if da >= db else ((b_y, b_x), (a_y, a_x))
    dir_dx = top_x - bot_x
    return {
        "found": True, "kind": kind, "mask": thin, "box": (x, y, bw, bh),
        "area": int(area), "trace": trace,
        "top": (top_y, top_x), "bottom": (bot_y, bot_x),
        "dir_dx": dir_dx, "dir_norm": dir_dx / (w / 2.0),
        "length": length, "thickness": float(th), "dx_std": dx_std,
        "axis": "v" if vertical else "h",
    }


def trace_any_guide(img, **kw):
    """两条线都试，返回检出结果列表（可能同时有 gold 与 blue）。"""
    return [r for r in (trace_guide_line(img, k, **kw)
                        for k in GUIDE_BANDS) if r.get("found")]



def servo_command(res, dead_zone=0.03, gain=1.0):
    """把追踪结果转成转向指令 [-1, 1]（负=左，正=右）。

    用**线的走向**而不是线的位置：走向才代表"目标在哪个方向"。
    """
    if not res.get("found"):
        return 0.0
    cmd = res["dir_norm"] * gain
    if abs(cmd) < dead_zone:
        return 0.0
    return max(-1.0, min(1.0, cmd))



class PidController:
    """把「线偏离中心的像素」转成「转向量」。

    输出约束在 [-1, 1]，由调用方乘以灵敏度。带积分限幅与输出平滑，
    避免抖动 —— 抖动的控制信号本身就是非人类特征。
    """

    def __init__(self, kp=1.0, ki=0.15, kd=0.25, integral_limit=0.5, smooth=0.35):
        self.kp, self.ki, self.kd = kp, ki, kd
        self.ilim, self.smooth = integral_limit, smooth
        self._i = 0.0
        self._last = 0.0
        self._out = 0.0

    def step(self, err, dt=0.05):
        p = self.kp * err
        self._i = max(-self.ilim, min(self.ilim, self._i + err * dt))
        i = self.ki * self._i
        d = self.kd * (err - self._last) / max(dt, 1e-3)
        self._last = err
        raw = p + i + d
        raw = max(-1.0, min(1.0, raw))
        self._out = self._out * (1 - self.smooth) + raw * self.smooth
        return self._out

    def reset(self):
        self._i = self._last = self._out = 0.0


# ---------------- 模板匹配 ----------------
class TemplateBank:
    """COCO 风格模板库：按文件名索引，支持多分辨率缩放。"""

    def __init__(self, root="templates"):
        self.root = root
        self._cache = {}

    def load(self, name):
        if name in self._cache:
            return self._cache[name]
        import os
        p = os.path.join(self.root, name)
        # Windows 中文路径必须走 imdecode，cv2.imread 会静默返回 None
        img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise FileNotFoundError(f"模板读取失败: {p}")
        self._cache[name] = img
        return img

    def match(self, img, name, threshold=0.8, scale_to=None, roi=None):
        """在 img（或 roi 限定的区域内）找模板。

        roi=(x1,y1,x2,y2) 时只在区域内搜索，**返回坐标已换算回全图坐标**。
        区域的用处：把「按钮在不在」这种位置已知的检测限制在几万像素内，
        既快，又能避免画面别处的相似纹理来抢最高分。

        ⚠️ 极暗/纯色区域上 TM_CCOEFF_NORMED 的分母为 0 → 产出 NaN。
           必须 nan_to_num，否则 minMaxLoc 的行为不可预期（可能给出假高分）。
        """
        tpl = self.load(name)
        if scale_to:
            r = scale_to[0] / tpl.shape[1]
            tpl = cv2.resize(tpl, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
        ox = oy = 0
        region = img
        if roi:
            x1, y1, x2, y2 = roi
            region = img[y1:y2, x1:x2]
            ox, oy = x1, y1
        res = self.score_map(region, tpl)
        if res is None:
            return None
        _, mx, _, ml = cv2.minMaxLoc(res)
        if mx < threshold:
            return None
        return {"score": float(mx),
                "box": (ml[0] + ox, ml[1] + oy,
                        ml[0] + tpl.shape[1] + ox, ml[1] + tpl.shape[0] + oy),
                "center": (ml[0] + tpl.shape[1] // 2 + ox,
                           ml[1] + tpl.shape[0] // 2 + oy)}

    @staticmethod
    def score_map(region, tpl):
        """模板匹配的**原始分数图**（带 NaN 清理）。区域比模板小则返回 None。"""
        if region is None or region.size == 0:
            return None
        if tpl.shape[0] > region.shape[0] or tpl.shape[1] > region.shape[1]:
            return None
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        return np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)

    def best_score(self, img, name, roi=None, scale_to=None):
        """只要最高分，不设阈值、不过滤 —— 标定/诊断用。

        返回 (score, loc)。loc 是**全图坐标**下匹配框左上角；失败返回 (-1.0, None)。
        """
        tpl = self.load(name)
        if scale_to:
            r = scale_to[0] / tpl.shape[1]
            tpl = cv2.resize(tpl, None, fx=r, fy=r, interpolation=cv2.INTER_AREA)
        ox = oy = 0
        region = img
        if roi:
            x1, y1, x2, y2 = roi
            region = img[y1:y2, x1:x2]
            ox, oy = x1, y1
        res = self.score_map(region, tpl)
        if res is None:
            return -1.0, None
        _, mx, _, ml = cv2.minMaxLoc(res)
        return float(mx), (ml[0] + ox, ml[1] + oy)


# ---------------- 可视化（调试用） ----------------
def draw_grid(img, step=80, label=True, color=(0, 255, 255)):
    out = img.copy()
    h, w = out.shape[:2]
    for x in range(0, w, step):
        cv2.line(out, (x, 0), (x, h), color, 1)
        if label:
            cv2.putText(out, str(x), (x + 3, 16), cv2.FONT_HERSHEY_SIMPLEX,
                        0.42, color, 1, cv2.LINE_AA)
    for y in range(0, h, step):
        cv2.line(out, (0, y), (w, y), color, 1)
        if label:
            cv2.putText(out, str(y), (3, y + 14), cv2.FONT_HERSHEY_SIMPLEX,
                        0.42, color, 1, cv2.LINE_AA)
    return out


def overlay_mask(img, mask, color=(0, 0, 255), alpha=0.5):
    out = img.copy()
    m = mask > 0
    out[m] = (out[m] * (1 - alpha) + np.array(color) * alpha).astype(np.uint8)
    return out


def save_png(path, img):
    ok, enc = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    enc.tofile(path)
    return path


def zoom(img, box, scale=2):
    x1, y1, x2, y2 = box
    c = img[y1:y2, x1:x2]
    return cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_LANCZOS4)
