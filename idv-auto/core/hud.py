"""HUD 读数层：把画面上的数字/条状 UI 变成状态机可用的量。

坐标全部来自实测（1920×1080，MuMu 15.0 实例 2），标定证据见：
    shots/run3/hud_zoom.jpg   底部 HUD 特写
    shots/run3/bagval.jpg     背包价值取值序列
    shots/run4/monster_cmp.jpg 雷达有标记 / 无标记对比

已实测确认的位置：
    背包价值 💧        数字中心 ≈(549, 1010)   ← ★撤离判据的来源
    ── 实测取值序列（run3）：0 → 5000 → 15000 → 32000 → 47000
    背包图标            ≈(549, 964)    Tab 键提示 ≈(553, 1053)
    夜视仪槽(1)         ≈(733, 1001)   槽内耐久条 real y≈1032, x 684-782（蓝色）
    宝箱槽(2)           ≈(898, 1005)   槽内耐久条 x 850-950（金色）
    法杖槽(4)           ≈(1224, 999)
    Alt 槽              ≈(1397, 992)   Alt 键提示 ≈(1396, 1056)
    R 拾取              ≈(1511, 1007)  R 键 ≈(1614, 1056)
    E 数量(如 84)       ≈(1720, 999)   E 键 ≈(1717, 1056)
    Q                   ≈(1861, 1056)
    生命条（HP）         real y 915-925, x 445-1080，左端标签「100」≈(427, 918) 蓝色长条
                        ★ 2026-09-27 18:4x 用户纠正：**这是生命条**，不是体力/负重条
                          （此前误标为「体力/负重条」——已更正）。
    体力/负重弧（角色旁）x[1018..1033] y[711..789] 附近，黄色圆弧，形心 (1027,753)
                        ★ 2026-09-27 18:2x 用户纠正：**这才是体力条**（圆弧、黄色），
                          **不是**交互提示气泡。`p1_door` 四张 555/557/489/502（跑动帧），
                          `p2_*` 四张（不跑）全 0。
                        ⚠️ 18:5x **修正**（用户）：**体力弧只表体力，不展现负重** ——
                          我先前写的"弧色随负重变"是**测错**（把旁边的小人形剪影串进弧的 ROI 了）。
    负重指示（角色旁）  位置 ≈**(979, 750)**，一个**小人形剪影**：
                          红 H≈175 → **严重负重**｜黄 H≈22 → **中等负重**｜无 → **未负重**
                          （`p1_door2` 实测：s07 红 1037px cen(979,746) / s08 黄 580px
                            cen(977,753) / s09 无 0px / s05 无 / s10 红 1020px —— 红黄互斥）
                          ★ 判据口径由用户给定（红=严重 / 黄=中等）。固定屏位。
                          ⚠️ 每态仅 1 帧 → **先记不判（D018）**，等更多帧再定阈值。
    探索目标 💧 x/15000  ≈(1030, 55)   ← **已提交量**（用户确认：没提交就不变）
    倒计时               ≈(1080, 25)
    雷达（**金黄**圆盘 H≈24 + 白「1」 + 上方视场锥）  ≈(125-135, 168-192)
                          ⚠️ 2026-09-28 更正：这里原来是"青色圆盘"—— 那是 IPC 帧的**通道互换产物**。

⚠️ 已知限制：
  - 背包价值为 **0** 时 OCR 读不稳（实测 3/3 返回 None）。
    这是**安全的失败模式**：None 绝不会被误判成"已达标"，只会让撤离决策更保守。
  - 逐帧读有随机性 → 用 `read_value_stable()` 多帧取 **max**（价值单调不减）。
"""
import contextlib
import os
import re
import sys
import time
import warnings

import numpy as np
import cv2

try:                      # 包内导入（正常路径）
    from . import vision
except ImportError:       # 万一被当作顶层模块直接 import
    import vision  # type: ignore

# ---------- 实测坐标 ----------
BACKPACK_VALUE_BOX = (498, 970, 662, 1050)      # (x1, y1, x2, y2)
BACKPACK_VALUE_CENTER = (549, 1010)

RADAR_BOX = (30, 60, 300, 300)                  # 雷达所在区域
# ★ 2026-09-28 更正：圆盘在**真彩**下是**金黄/琥珀**，不是青色。
#   旧值 (90,104) 是在**录制帧（IPC，红蓝通道被互换过）**上标的 —— 见 core/capture.py 文件头。
#   证据：把 run4 的三张 F10 帧用 capture.legacy_swap() 换回真彩，
#         旧段 (90,104) 最大连通域 **0 px**；新段 (14,34) **772 / 684 / 674 px**。
#   真彩样本 pngshots/p01.png 的雷达区主导色相也是 H=23~26。
RADAR_DISC_BAND = dict(hue=(14, 34), sat_min=110, val_min=140)   # 金黄圆盘 H≈23-26（真彩）


def hue_mask(hsv, hue, sat_min, val_min, sat_max=255, val_max=255):
    """按色相取掩码。`hue` 支持 **单段 (lo,hi)** 或 **多段 [(lo,hi), ...]**。

    多段是必需的：HSV 里**红色跨 0**（H∈[0,14] ∪ [168,180]），单段表达不了。
    """
    rngs = hue if isinstance(hue[0], (tuple, list)) else [hue]
    m = np.zeros(hsv.shape[:2], np.uint8)
    for lo, hi in rngs:
        m |= cv2.inRange(hsv,
                         np.array((lo, sat_min, val_min), np.uint8),
                         np.array((hi, sat_max, val_max), np.uint8))
    return m


def _band_mask(hsv, b, sat_max=255, val_max=255):
    return hue_mask(hsv, b["hue"], b["sat_min"], b["val_min"],
                    b.get("sat_max", sat_max), val_max)


# ==================== 体力弧（角色旁，跑动消耗） ====================
# 位置与像素证据见 `pngshots/p1_door/*`：跑动帧 623~692 px、不跑帧 0 px；
# 用户 2026-09-27 确认「黄色圆弧、满时自动隐藏」。弧实际是低饱和白/灰蓝，
# 所以不用黄色色相带，而用「高亮 + 低饱和」；满时 present=False ⇒ 按满体力处理。
STAMINA_ARC_BOX = (1000, 690, 1060, 812)
STAMINA_REF_SIZE = (1920, 1080)
STAMINA_FULL_PX = 700.0


class StaminaReader:
    """读角色旁的体力弧。

    返回：
        {'present': bool, 'raw_px': int, 'ratio': float, 'hidden': bool, 'reason': str}
    - `present=False` = 弧隐藏：按用户机制「满时自动隐藏」记 `ratio=1.0`；
      但调用方必须知道**单帧有歧义**（HUD 被遮挡/画面切换也会读不到），
      所以本项目只把它当旁证，主动作仍由位移速度判断。
    - `ratio` = 弧像素 / 满弧基准（0~1），用于发现「体力低」。

    性能：只裁 60×122 的 ROI 再做 HSV，不碰全帧。
    """

    def __init__(self, box=STAMINA_ARC_BOX, v_min=170, s_max=80,
                 full_px=STAMINA_FULL_PX, present_px=80,
                 ref_size=STAMINA_REF_SIZE):
        self.box = tuple(box)
        self.v_min = int(v_min)
        self.s_max = int(s_max)
        self.full_px = max(1.0, float(full_px))
        self.present_px = max(1.0, float(present_px))
        self.ref_size = tuple(ref_size)

    def read(self, img):
        empty = {"present": False, "raw_px": 0, "ratio": 1.0,
                 "hidden": True, "reason": "frame_missing"}
        if img is None or getattr(img, "size", 0) == 0:
            return empty
        h, w = img.shape[:2]
        rx = w / float(self.ref_size[0])
        ry = h / float(self.ref_size[1])
        x1, y1, x2, y2 = self.box
        x1, x2 = int(round(x1 * rx)), int(round(x2 * rx))
        y1, y2 = int(round(y1 * ry)), int(round(y2 * ry))
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 4 or y2 - y1 < 4:
            return {"present": False, "raw_px": 0, "ratio": 1.0,
                    "hidden": True, "reason": "roi_outside_frame"}
        crop = img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array((0, 0, self.v_min), np.uint8),
                           np.array((180, self.s_max, 255), np.uint8))
        raw = int((mask > 0).sum())
        scale_area = max(1.0, rx * ry)
        present = raw >= self.present_px * scale_area
        if not present:
            # 弧隐藏：按「满时自动隐藏」记满体力；但 reason 保留歧义标记。
            return {"present": False, "raw_px": raw, "ratio": 1.0,
                    "hidden": True, "reason": "hidden_full_or_occluded"}
        ratio = min(1.0, raw / (self.full_px * scale_area))
        return {"present": True, "raw_px": raw, "ratio": float(ratio),
                "hidden": False, "reason": "visible",
                "bbox": (x1, y1, x2, y2)}


# ==================== 背包价值（撤离判据） ====================
class BackpackReader:
    """读底部背包图标下的 💧 价值数字。

    用法：
        r = BackpackReader()
        v = r.read(frame)                 # 单帧，可能 None
        v = r.read_value_stable(frames)   # 多帧取 max，稳得多
        if r.should_extract(frame, 30000): ...
    """

    def __init__(self, ocr=None, box=BACKPACK_VALUE_BOX, upscale=3.0, thresh=150):
        self.box = box
        self.upscale = upscale
        self.thresh = thresh
        self._ocr = ocr

    @property
    def ocr(self):
        if self._ocr is None:
            # 统一走 get_ocr：同参复用 + 免掉"CUDA 不可用"刷屏 + 吃到 rec_batch_num=6 的加速。
            # 这里用 OCR_FULLSCREEN 是**刻意**的：det 档与包内 yaml 完全相同（min/736），
            # 所以这些已标定 reader 的读数口径一个字都不变。
            self._ocr = get_ocr(OCR_FULLSCREEN)
        return self._ocr

    def read(self, img):
        """返回 int 或 None（读不出）。数值 0 常见读不出，属正常。"""
        x1, y1, x2, y2 = self.box
        c = img[y1:y2, x1:x2]
        if c.size == 0:
            return None
        c = cv2.resize(c, None, fx=self.upscale, fy=self.upscale,
                       interpolation=cv2.INTER_LANCZOS4)
        g = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
        _, g = cv2.threshold(g, self.thresh, 255, cv2.THRESH_BINARY)
        g = np.ascontiguousarray(cv2.cvtColor(g, cv2.COLOR_GRAY2BGR))
        res, _ = self.ocr(g)
        if not res:
            return None
        nums = []
        for r in res:
            digits = "".join(ch for ch in r[1] if ch.isdigit())
            if digits:
                nums.append(int(digits))
        if not nums:
            return None
        val = max(nums)
        # ★ 2026-12-16 b39（D006 可回退）：水滴图标反光 OCR 误读为极小非零数（如 1/10/20/60），
        #   既污染开箱价值基准又误触发有产出判断；< bag_value_min_valid 一律归 0。
        if val > 0:
            try:
                import config as _cfg
                min_v = int((getattr(_cfg, "EXPLORE", {}) or {}).get(
                    "bag_value_min_valid", 100) or 0)
            except Exception:
                min_v = 100
            if min_v > 0 and val < min_v:
                return 0
        return val

    def read_value_stable(self, frames):
        """多帧取 max —— 背包价值单调不减，max 即最优估计。"""
        vals = [v for v in (self.read(f) for f in frames) if v is not None]
        return max(vals) if vals else None

    def should_extract(self, img, threshold):
        """达标即撤离。读不出时返回 False（保守：继续探索，绝不误撤）。"""
        v = self.read(img)
        return bool(v is not None and v >= threshold)

    def fill_ratio(self, img):
        """白色像素占比，仅作 sanity check，不替代 OCR。"""
        x1, y1, x2, y2 = self.box
        c = img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        m = (hsv[:, :, 2] >= 165) & (hsv[:, :, 1] <= 95)
        return float(m.mean())


# ==================== 雷达怪物标记 ====================
# ✅ 2026-09-27 实测标定（run4，用户按 F10 标记的遇怪帧）—— **2026-09-28 修正色彩空间**
#    ★ 标记是**红色**。用户当初就说的"红色标记"，当时按红色扫不到，于是把色段改成了
#      "紫罗兰 H≈116" —— **那个结论是错的**：录制帧（IPC）的红蓝通道被互换过（见
#      core/capture.py 文件头），**红色在互换后看起来就是紫罗兰**。用户一直是对的。
#    真彩下的实测值：H≈**4**（红），V 顶格；
#    验证：把 run4 三张 F10 帧换回真彩，新段 红[0,14]∪[168,180] 得到 542 / 612 / 622 px，
#          与旧段在互换帧上的 530 / 612 / 622 px 一一对应；两段 F10 之间的非怪帧（#196）
#          **两边都是 0** ⇒ 正负样本都成立。
#    圆盘（金黄 H≈24）与本标记（红 H≈4）由 H≥168 / ≤14 与 H∈[14,34] 分开。
RADAR_THREAT_BAND = dict(hue=[(0, 14), (168, 180)],
                         sat_min=80, val_min=200, min_area=150)


class RadarReader:
    """读雷达：**金黄**圆盘定位 + **红色**威胁标记检测（含方位/远近估计）。"""

    def __init__(self, box=RADAR_BOX, band=None, disc_band=None):
        self.box = box
        self.band = dict(band or RADAR_THREAT_BAND)
        self.disc_band = dict(disc_band or RADAR_DISC_BAND)
        self._last_disc = None

    def disc_center(self, img):
        """定位雷达圆盘中心（金黄，真彩 H≈24）—— 用于算标记的方位与远近。"""
        x1, y1, x2, y2 = self.box
        hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        m = _band_mask(hsv, self.disc_band)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            return self._last_disc
        c = max(cnts, key=cv2.contourArea)
        M = cv2.moments(c)
        if M["m00"] == 0:
            return self._last_disc
        self._last_disc = (x1 + M["m10"] / M["m00"], y1 + M["m01"] / M["m00"])
        return self._last_disc

    def detect_threat(self, img):
        """检测雷达上的**红色**怪物标记。

        返回 dict 或 None:
            found / area / box / center(绝对坐标)
            dx, dy     相对雷达圆盘的偏移（图像坐标，dy<0 = 标记在圆盘上方）
            bearing_deg 方位角（0=正右，-90=正上），仅作参考
            radius     距圆盘中心的像素距离 → **远近代理量**（越小越近）
        """
        x1, y1, x2, y2 = self.box
        hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        b = self.band
        m = _band_mask(hsv, b)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
        big = [s for s in st[1:] if s[4] >= b["min_area"]]
        if not big:
            # ★ 2026-12-06 b29 P0-1（D006 可回退）：主判据空 → PC 降亮补检（见下）。
            return self._detect_threat_pc_fallback(img, hsv)
        mx = max(big, key=lambda s: s[4])
        ax, ay, aw, ah, area = (int(mx[0]) + x1, int(mx[1]) + y1,
                                int(mx[2]), int(mx[3]), int(mx[4]))
        cx, cy = ax + aw / 2.0, ay + ah / 2.0
        out = {"found": True, "area": area, "box": (ax, ay, aw, ah),
               "center": (cx, cy), "n": len(big)}
        disc = self.disc_center(img)
        if disc:
            dx, dy = cx - disc[0], cy - disc[1]
            out.update(disc_center=disc, dx=dx, dy=dy,
                       bearing_deg=float(np.degrees(np.arctan2(dy, dx))),
                       radius=float(np.hypot(dx, dy)))
        return out

    def has_threat(self, img):
        return self.detect_threat(img) is not None

    def _detect_threat_pc_fallback(self, img, hsv):
        """★ 2026-12-06 b29 P0-1（D006 可回退）：主判据空时的 **PC 降亮补检**。

        真机 223318：PC 端红标被场景光压暗（S≥80/V≥200 主判据 0 px），但金盘还在。
        仅在**本帧新鲜金盘存在**时补检（绝不用上一帧缓存盘心，保证结算/换色道帧 0 误报）：
        `(H≤12|H≥168) & S≥sat_min & V≥val_min` → 3×3 闭运算 → 150≤area≤2000
        且形心距金盘 `10px ≤ dist ≤ 115px`（圆形小雷达外框半径 ~105-112px，排除矩形 ROI
        外角 3D 场景暖棕误报，如 `run4#156 dist=125.9px`）的最大连通域，返回与主判据**完全同构**的 dict。
        D006：`FIGHT["radar_threat_pc_fallback_enabled"]=False` ⇒ 主判据空直接 None（旧行为）。
        """
        try:
            import config as _cfg
            _f = dict(getattr(_cfg, "FIGHT", {}) or {})
        except Exception:                                  # noqa: BLE001
            return None
        if not bool(_f.get("radar_threat_pc_fallback_enabled", True)):
            return None
        val_min = int(_f.get("radar_threat_pc_val_min", 115) or 115)
        sat_min = int(_f.get("radar_threat_pc_sat_min", 95) or 95)
        # 本帧新鲜金盘：临时清缓存，读不到就还原（绝不让陈旧盘心放行补检）。
        prev_disc = self._last_disc
        self._last_disc = None
        fresh_disc = self.disc_center(img)
        if fresh_disc is None:
            self._last_disc = prev_disc
            return None
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        v = hsv[:, :, 2]
        m = (((h <= 12) | (h >= 168)) & (s >= sat_min)
             & (v >= val_min)).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
        x1, y1 = self.box[0], self.box[1]
        valid = []
        for k in range(1, n):
            area = int(st[k, cv2.CC_STAT_AREA])
            if area < 150 or area > 2000:
                continue
            ccx = x1 + float(ce[k][0])
            ccy = y1 + float(ce[k][1])
            dist = float(np.hypot(ccx - fresh_disc[0], ccy - fresh_disc[1]))
            if dist < 10.0 or dist > 115.0:
                continue
            valid.append((area, ccx, ccy, st[k]))
        if not valid:
            return None
        area, cx, cy, row = max(valid, key=lambda it: it[0])
        ax, ay = x1 + int(row[0]), y1 + int(row[1])
        aw, ah = int(row[2]), int(row[3])
        dx, dy = cx - fresh_disc[0], cy - fresh_disc[1]
        return {"found": True, "area": int(area), "box": (ax, ay, aw, ah),
                "center": (cx, cy), "n": len(valid),
                "disc_center": fresh_disc, "dx": dx, "dy": dy,
                "bearing_deg": float(np.degrees(np.arctan2(dy, dx))),
                "radius": float(np.hypot(dx, dy))}


# ---------- 雷达方向箭头（撤离导航的主信号）----------
# ✅ 2026-09-27 实测（pngshots/evac1，1920x1080 无损 PNG）
#    点了地图上的「导航至出口」之后，雷达**金黄**圆盘旁出现**一串白色小箭头（"◄"形）**，
#    从圆盘向外排成一条链，**箭头尖端朝外** → 链的走向即撤离点方位。
#    实测：s03/s04/s05（点完 11~19 秒）有，tip 在圆盘左下方；s08~s11（走远后）没有
#          → 疑似「朝向已正确 / 超出范围」时隐藏，**需更多样本确认**。
#    ⚠️ 左下角「G」键图标（≈(90,315)，面积 60~90）与箭头同量级，
#       不排除就会**每帧稳定误判 1 个箭头** —— 这是本轮踩的坑。
RADAR_ARROW = dict(
    # ★ 2026-12-03 fix_210532（PC 端 360° 覆盖）：roi 放开小地图上半区 y=60..150，
    #   旧 y1=150 会把朝北/朝东的箭头链切掉半截。
    roi=(20, 60, 260, 330),            # 箭头链搜索区（含小地图上半区，覆盖完整 360°）
    disc=(125, 168),                   # 雷达**金黄**圆盘中心（实测）
    # 排除框 (x1,y1,x2,y2)：PC 端 G 键 (46,267)、模拟器 G 键 (42,310) 与左上 ESC 键。
    exclude=((18, 235, 78, 342), (0, 55, 75, 115)),
    # ★ 2026-12-03：改为 0.0 —— 保留圆盘白字「1」作近终点 2 箭头链的锚点，防 evac1/s06 退化为 n=2。
    min_radius=0.0,
    sat_max=75, val_min=165,           # 白色 = 低饱和 + 高亮
    area=(12, 95),                     # 单个箭头面积区间
    min_count=3,                       # 至少几个才算「箭头链」
    min_span=40,                       # 链首尾最小跨度（防"点全挤在圆盘边"的误检）
)


class RadarArrowReader:
    """读「导航至出口」的方向箭头链 —— 撤离导航的主信号。

    为什么以它为主而不是脚印：
        脚印**必须低头**才看得见（用户已确认），低头会丢掉前方视野；
        雷达箭头是**常驻 UI**，不依赖视角，而且是二值化白色小箭头，
        比地面纹理/光照稳得多。

    read() 返回:
        found    是否检出箭头链
        n        箭头个数
        chain    [(x, y, area), ...] 按「离圆盘的距离」**降序**（最远=Tip 在前）
        bearing  方位角（度，0=正右，+90=正上，屏幕坐标换算后）
        tip      最远箭头的中心 —— 即方向所指的一端
    """

    def __init__(self, cfg=None):
        self.cfg = dict(cfg or RADAR_ARROW)

    def read(self, img):
        c = self.cfg
        x1, y1, x2, y2 = c["roi"]
        sub = img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        m = ((hsv[:, :, 1] <= c["sat_max"]) &
             (hsv[:, :, 2] >= c["val_min"])).astype(np.uint8) * 255
        n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
        amin, amax = c["area"]
        ex = c["exclude"]
        dcx, dcy = c["disc"]
        min_r = float(c.get("min_radius", 0.0) or 0.0)

        cand = []
        for i, s in enumerate(st[1:], 1):
            a = int(s[4])
            if not (amin <= a <= amax):
                continue
            gx, gy = ce[i][0] + x1, ce[i][1] + y1
            if any(ex0 <= gx <= ex2 and ey0 <= gy <= ey1 for ex0, ey0, ex2, ey1 in ex):
                continue
            # 过滤金盘自身边缘像素（210532 PC 实测盘沿高光会被当箭头；min_radius=0 等价旧版）
            if min_r > 0 and np.hypot(gx - dcx, gy - dcy) < min_r:
                continue
            cand.append((round(gx), round(gy), a))

        if len(cand) < c["min_count"]:
            return {"found": False, "n": len(cand), "chain": cand,
                    "bearing": None, "tip": None}

        cand.sort(key=lambda t: (t[0] - dcx) ** 2 + (t[1] - dcy) ** 2, reverse=True)
        far, near = cand[0], cand[-1]
        span = float(np.hypot(far[0] - near[0], far[1] - near[1]))
        if span < c.get("min_span", 0):
            # 点全挤在一处 → 是圆盘边缘/文字残渣，不是箭头链
            return {"found": False, "n": len(cand), "chain": cand,
                    "bearing": None, "tip": None, "span": span}

        tip = far
        dx, dy = tip[0] - dcx, tip[1] - dcy
        bearing = float(np.degrees(np.arctan2(-dy, dx)))   # 0=正右, +90=正上
        return {"found": True, "n": len(cand), "chain": cand, "span": span,
                "bearing": bearing, "tip": (tip[0], tip[1])}

    def has_arrow(self, img):
        return self.read(img)["found"]


# ---------- 撤离点「眼睛光标」（路径终点标记）----------
# ✅ 2026-09-27 实测（pngshots/evac2/s06、pngshots/evac1/s06 两张独立样本）
#    外观：**白/淡粉圆盘 + 中心一只红色放射状眼睛**，外径约 33~46px（1920x1080 下）。
#    实测位置：(957,498) evac2/s06；(887,318) evac1/s06 —— **随角色位置变化**，
#    说明它是**世界空间里的目标标记**（屏幕位置 = 撤离点方向 + 距离），不是固定 UI。
#    实测 HSV：外圈 ≈ H 7~10 / S 67~72 / V 156~193（暖白偏粉）。
#    ★ 它比脚印好用：脚印只是"一段路径"，眼睛是**明确的点目标**，
#      而且两张样本里**白色脚印串都指向眼睛** → 二者是"路径 / 终点"关系。
EYE_MARKER = dict(
    roi_y=(0.08, 0.85),          # 避开顶栏与底部 HUD
    exclude=((1830, 0, 1920, 1080),),   # 右侧固定 UI 栏（实测会误检于此）
    disc_sat_max=85,             # 圆盘：低饱和
    disc_val_min=150,            #          中高亮
    disc_area=(150, 3000),       # 圆盘面积
    aspect=(0.6, 1.7),           # 近似圆形
    eye_sat_min=90,              # 圆心：红色眼睛（高饱和）
    eye_val_min=90,
    # ⚠️ 实测标定：正样本内红 140 / 424 px；误检样本只有 7~84 px
    #    → 阈值取 100 可把四个误检全排掉（白圆+淡红的地板反光骗不过去）
    eye_px_min=100,
    eye_ratio_min=0.06,          # 红像素 / 圆盘面积 的下限（双重保险）
)


class EyeMarkerReader:
    """检测撤离点的「眼睛光标」（白盘 + 红眼）。

    read() 返回 dict:
        found      是否检出
        center     (x, y) 屏幕坐标 —— 直接当**目标方向**用
        radius     外盘半径 → 远近代理量
        dx_norm    (cx - 屏宽/2) / (屏宽/2) → 直接喂 PID
        inner_red  圆内红色像素数（区分强度）

    设计说明：
        "白盘 + 内部红眼"是**组合特征** —— 单看白色会撞上脚印/地板反光，
        单看红色会撞上红地毯。两个条件同时满足才认，误检率低得多
        （上一轮脚印就是败在"只用粉色"这一条上）。
    """

    def __init__(self, cfg=None):
        self.cfg = dict(cfg or EYE_MARKER)

    def read(self, img):
        c = self.cfg
        h, w = img.shape[:2]
        y0, y1 = int(h * c["roi_y"][0]), int(h * c["roi_y"][1])
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        band = np.zeros((h, w), np.uint8)
        band[y0:y1] = 1

        # 1) 白/淡粉圆盘
        disc = (((hsv[:, :, 1] <= c["disc_sat_max"]) &
                 (hsv[:, :, 2] >= c["disc_val_min"])).astype(np.uint8) * 255)
        disc *= band
        disc = cv2.morphologyEx(disc, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

        amin, amax = c["disc_area"]
        ar0, ar1 = c["aspect"]
        ex = c.get("exclude", ())
        n, lab, st, ce = cv2.connectedComponentsWithStats(disc, 8)

        best = None
        for i, s in enumerate(st[1:], 1):
            a = int(s[4])
            if not (amin <= a <= amax):
                continue
            bw, bh = int(s[2]), int(s[3])
            r = bw / max(1, bh)
            if not (ar0 <= r <= ar1):
                continue
            cx, cy = ce[i][0], ce[i][1]
            if any(ex0 <= cx <= ex2 and ey0 <= cy <= ey1 for ex0, ey0, ex2, ey1 in ex):
                continue
            # 2) 圆盘内部必须有点"红眼"
            pad = max(2, int(min(bw, bh) * 0.35))
            x0, x2 = int(max(0, cx - pad)), int(min(w, cx + pad))
            yy0, yy2 = int(max(0, cy - pad)), int(min(h, cy + pad))
            if x2 <= x0 or yy2 <= yy0:
                continue
            patch = hsv[yy0:yy2, x0:x2]
            red = (((patch[:, :, 0] <= 20) | (patch[:, :, 0] >= 160)) &
                   (patch[:, :, 1] >= c["eye_sat_min"]) &
                   (patch[:, :, 2] >= c["eye_val_min"]))
            nr = int(red.sum())
            if nr < c["eye_px_min"]:
                continue
            if nr / max(1, a) < c.get("eye_ratio_min", 0.0):
                continue
            score = min(bw, bh) * nr ** 0.5
            if best is None or score > best[0]:
                best = (score, cx, cy, bw, bh, a, nr)

        if best is None:
            return {"found": False, "center": None, "radius": 0,
                    "dx_norm": 0.0, "inner_red": 0}

        _, cx, cy, bw, bh, a, nr = best
        return {"found": True, "center": (cx, cy), "radius": min(bw, bh) / 2.0,
                "dx_norm": (cx - w / 2.0) / (w / 2.0), "inner_red": nr,
                "box": (int(cx - bw / 2), int(cy - bh / 2), bw, bh)}

    def has_eye(self, img):
        return self.read(img)["found"]


# ---------- 地板白色指引脚印串（CHEST_NATIVE 低头视觉伺服主信号）----------
# ★ 2026-12-03 fix_210532（D006 回退：config.GLOBAL_ROUTE["chest_native_footprint_enabled"]=False）：
#   PC 室内点了「宝箱原生导航」后，游戏在地板铺一串白色小脚印（".." 形）；
#   低头 +26° 俯视即可看到。本 reader 检测脚印链并给出水平偏移 dx_norm 供慢步伺服。
#   与 EyeMarkerReader（终点标记）/雷达箭头（常驻方向）互补：脚印给出「下一步往哪踩」。
#   ⚠️ 旧版只用粉色单通道已被判负（EYE_MARKER 注释：会撞红地毯/地板反光）；
#      本版用「低饱和 + 局部亮差」双条件，兼容深色瓷砖/红地毯/浅色大理石地面。
FOOTPRINT_TRAIL = dict(
    roi=(0.14, 0.18, 0.995, 0.92),   # 地板 ROI（全图比例 x0/y0/x1/y1）：避开顶栏与底部 HUD
    diff_min=21.0,                   # 局部亮差下限（V - 高斯背景）
    sat_max=85,                      # 低饱和（白/灰脚印）
    val_min=68,                      # 绝对亮度下限
    area=(95.0, 3800.0),             # 单脚印面积区间（× scale_area）
    aspect_max=2.6,                  # max(bw,bh)/min(bw,bh) 上限（脚印为扁椭圆，细长条不算）
    fill_min=0.36,                   # 连通域填充率下限（防虚线/纹理碎片）
    step_dy=(22.0, 165.0),           # 相邻两脚印纵向步距区间（× sy，防跨房间误连）
    step_dx=125.0,                   # 相邻步水平容差基数（× sx）
    step_dx_dy_factor=1.45,          # 透视发散：实际容差 max(基数, dy*1.45)，越远越宽
    area_ratio=(1.70, 4.20),         # 透视面积平滑：远端 aj<=近端 ai*1.70 且近端 ai<=远端 aj*4.20（远端不突增/近端不断崖）
    min_chain=3,                     # 至少几枚才认「脚印串」
    min_anchor_y_ratio=0.56,         # 链近端锚点下限（gy/h）：防只看到远处几枚就误认整串
    min_y_span_px=120.0,             # 链纵向最小跨度（1080p 基准，按 sy 缩放）
)


class FootprintTrailReader:
    """检测地板白色指引脚印串（原生导航「脚印」链）—— CHEST_NATIVE 低头伺服主信号。

    read() 返回 dict（键固定，100% 结构稳定）:
        found     是否检出 >=min_chain 枚透视一致的脚印链
        n         链内脚印数
        dx_norm   (target_x - 屏宽/2) / (屏宽/2)，直接喂水平纠偏
        target    (x, y) 全图坐标：链上的前瞻目标点（近端→远端链的中位偏远端），未检出 None
        chain     [(gx, gy, area), ...] 全图坐标，按「近端→远端」排列
        y_span    (近端 y - 远端 y) / 屏高（0..1，链的纵向跨度）

    设计说明：
        候选按 gy 降序（屏幕下方=近端）做 DP，找「最长透视一致链」：
        相邻步纵向 22..165px(1080p)、横向 |dx| <= max(125px, dy*1.45)、
        面积比 aj<=ai*1.70 且 ai<=aj*4.20（ai=近端/aj=远端，越往远处脚印越小，但不允许突增/断崖）。
    """

    def __init__(self, cfg=None):
        self.cfg = dict(cfg or FOOTPRINT_TRAIL)

    def read(self, img):
        c = self.cfg
        empty = {"found": False, "n": 0, "dx_norm": 0.0, "target": None,
                 "chain": [], "y_span": 0.0}
        if img is None or getattr(img, "shape", None) is None or len(img.shape) != 3:
            return dict(empty)
        h, w = img.shape[:2]
        if h < 240 or w < 320:
            return dict(empty)
        sx, sy = w / 1920.0, h / 1080.0
        scale_area = sx * sy

        rx0, ry0, rx1, ry1 = c["roi"]
        x0, y0 = int(w * rx0), int(h * ry0)
        x1, y1 = int(w * rx1), int(h * ry1)
        if x1 - x0 < 64 or y1 - y0 < 64:
            return dict(empty)
        sub = img[y0:y1, x0:x1]
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)

        # 1) 低饱和 + 局部亮差（对暗瓷砖/红毯/浅大理石都稳）
        v = hsv[:, :, 2].astype(np.float32)
        s = hsv[:, :, 1]
        bg = cv2.GaussianBlur(v, (0, 0), 33)
        diff = v - bg
        mask = ((diff >= float(c["diff_min"])) &
                (s <= int(c["sat_max"])) &
                (v >= float(c["val_min"]))).astype(np.uint8) * 255

        # 2) 剔除静态遮挡区（全图比例 → ROI 局部坐标）
        mh, mw = mask.shape[:2]

        def _cut(fx0, fy0, fx1, fy1):
            ix0 = max(0, min(mw, int(round(fx0 * w)) - x0))
            iy0 = max(0, min(mh, int(round(fy0 * h)) - y0))
            ix1 = max(0, min(mw, int(round(fx1 * w)) - x0))
            iy1 = max(0, min(mh, int(round(fy1 * h)) - y0))
            if ix1 > ix0 and iy1 > iy0:
                mask[iy0:iy1, ix0:ix1] = 0

        _cut(0.28, 0.44, 0.46, 1.0)   # 角色人形（中央偏左下）
        _cut(0.00, 0.87, 0.92, 1.0)   # 底部道具栏
        _cut(0.69, 0.85, 0.90, 1.0)   # 右下技能按钮带
        _cut(0.95, 0.00, 1.0, 0.61)   # 右侧键位栏（0.93/0.66 会切掉右下瓷砖脚印 (1809,689)）
        _cut(0.51, 0.62, 0.55, 0.79)  # 体力弧细条

        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

        amin = float(c["area"][0]) * scale_area
        amax = float(c["area"][1]) * scale_area
        aspect_max = float(c["aspect_max"])
        fill_min = float(c["fill_min"])
        n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)

        cand = []
        for i in range(1, n):
            s_i = st[i]
            a = int(s_i[4])
            if not (amin <= a <= amax):
                continue
            bw, bh = int(s_i[2]), int(s_i[3])
            if max(bw, bh) > aspect_max * max(1, min(bw, bh)):
                continue
            if a / max(1, bw * bh) < fill_min:
                continue
            gx = float(ce[i][0] + x0)
            gy = float(ce[i][1] + y0)
            if gy < h * 0.35 and a > 900.0 * scale_area:
                continue   # 顶部亮窗/吊灯/大字残渣
            sel = lab == i
            md = float(diff[sel].mean()) if sel.any() else 0.0
            cand.append({"x": gx, "y": gy, "a": float(a), "d": md})

        min_chain = int(c.get("min_chain", 2))
        if len(cand) < min_chain:
            return dict(empty)

        # 3) DP 找最长透视一致链（按 gy 降序：近端在前，远端在后）
        cand.sort(key=lambda p: -p["y"])
        nc = len(cand)
        dy_min = float(c["step_dy"][0]) * sy
        dy_max = float(c["step_dy"][1]) * sy
        dx_base = float(c["step_dx"]) * sx
        dx_k = float(c["step_dx_dy_factor"])
        ar_lo = float(c["area_ratio"][0])
        ar_hi = float(c["area_ratio"][1])
        anchor_y_min = h * float(c.get("min_anchor_y_ratio", 0.56))
        min_yspan_px = float(c.get("min_y_span_px", 120.0)) * sy

        best_len = [1] * nc      # best_len[j] = 以 j 为**最远端**的最长链长
        best_diff = [p["d"] for p in cand]   # 链上亮度差累计
        prev = [-1] * nc
        best_chain = None
        best_score = -1.0
        for j in range(1, nc):               # j = 更远（y 更小）
            pj = cand[j]
            for i in range(j):               # i = 更近（y 更大）
                pi = cand[i]
                dy = pi["y"] - pj["y"]       # > 0
                if dy < dy_min or dy > dy_max:
                    continue
                if abs(pj["x"] - pi["x"]) > max(dx_base, dy * dx_k):
                    continue
                ai, aj = pi["a"], pj["a"]
                if aj > ai * ar_lo or ai > aj * ar_hi:
                    continue                 # 远端 aj<=近端 ai*1.70 且近端 ai<=远端 aj*4.20
                if (best_len[i] + 1, best_diff[i] + pj["d"]) > (best_len[j], best_diff[j]):
                    best_len[j] = best_len[i] + 1
                    best_diff[j] = best_diff[i] + pj["d"]
                    prev[j] = i

            if best_len[j] < min_chain:
                continue
            chain_far = []                   # 由远到近回溯
            k = j
            while k >= 0:
                p = cand[k]
                chain_far.append((int(round(p["x"])), int(round(p["y"])), int(round(p["a"]))))
                k = prev[k]
            chain = list(reversed(chain_far))  # 输出统一为「近端→远端」
            if chain[0][1] < anchor_y_min:
                continue                     # 近端锚点太靠上 = 只看到远处几枚，不像铺到脚下的整串
            yspan_px = chain[0][1] - chain[-1][1]
            if yspan_px < min_yspan_px:
                continue                     # 纵向跨度不足 = 不像一条通向屏幕下方的脚印串
            score = len(chain) * 100.0 + yspan_px * 0.5 + best_diff[j]
            if score > best_score:
                best_score = score
                best_chain = chain

        if best_chain is None:
            return dict(empty)

        tgt = best_chain[min(len(best_chain) - 1, max(1, len(best_chain) // 2))]
        tx, ty = float(tgt[0]), float(tgt[1])
        y_span = (best_chain[0][1] - best_chain[-1][1]) / float(h)
        return {"found": True, "n": len(best_chain),
                "dx_norm": (tx - w / 2.0) / (w / 2.0),
                "target": (tx, ty),
                "chain": best_chain,
                "y_span": float(y_span)}


# ==================== 地图界面：「导航至出口」按钮存在性 ====================
# ✅ 2026-09-27 实测标定（**必须做存在性检测，不能硬编码点击顺序** —— 见 DECISIONS D008）
#
# 外观：地图右上角一个**暗底圆形按钮 + 白色「门 + 箭头」线稿**。
#        它和下方文字「导航至出口」是**同一个按钮**的两部分，点击用图标（不是文字）。
#
# 位置实测：两次独立采集（run4#308 的 OCR、evac2/s03 的无损 PNG）吻合到 1px，
#          匹配最优位置稳定落在 (1780,190)，与模板裁剪原点完全一致 → 位置几乎不抖。
#
# 阈值来历（**这里有完整证据链，别凭感觉改**）：
#   全量 2876 帧（shots/run2..run6 + newbie1 + pngshots 全部 PNG）跑模板匹配，分数分布：
#       [0.90, 1.00]  109 帧   ← 全是「有按钮」的地图帧（正样本）
#       [0.70, 0.80)    1 帧   ← run4/map308_grid.jpg（就是正样本，但被人加了黄色网格标注线）
#       [0.50, 0.70)    0 帧   ← ★★ 完全空白
#       [0.45, 0.50)    3 帧   ← 游戏内「C 交互」提示（负样本）
#       [0.40, 0.45)   25 帧   ← 游戏内杂项（负样本）
#       < 0.40       2738 帧
#   → 正样本真实最低 0.758（且是被网格线污染的），负样本最高 0.474。
#   → **0.50~0.75 之间一个样本都没有**，阈值取正中间的 0.60，两侧余量 ±0.13 以上。
#
# ⚠️ 已知边界（未验证，不要当成已解决）：
#   - 只测过「地图全览 / 室内 / 建筑外」三种状态，**没测过按钮被弹窗遮挡**的情形。
#     若按钮被挡，会判为「不存在」→ 按 D008 的约定**不盲点**，是保守的失败方向，可接受。
#   - 只有一份模板（s03 裁的 86x68）。若日后游戏更新 UI 皮肤，需要重裁模板。
MAP_NAV_BUTTON = dict(
    tpl="nav_to_exit.png",
    roi=(1764, 174, 1882, 274),     # 搜索区 = 模板框 ±16px（实测位置几乎不抖）
    threshold=0.60,                 # 见上方分布表：0.50~0.75 是空档
    click=(1820, 222),              # 匹配成功时的点击点（与 config.MAP_UI 一致）
)


class MapPanelReader:
    """检测地图界面上的「导航至出口」按钮**在不在**。

    为什么要有它：D008 已拍板 —— 两个按钮的**存在性**会变
    （用户在建筑外时地图上根本没有「导航至出口」），硬编码点击顺序会点空。
    所以流程改成：G 开图 → **先问它在不在** → 在才点，不在就不动。

    read() 返回:
        found    是否存在（score >= threshold）
        score    模板匹配最高分（**永远返回**，便于记录/调阈值）
        center   匹配到的按钮中心（全图坐标）；未匹配到为 None
        click    建议点击点；found=False 时为 None（**调用方不该拿到坐标去点**）
    """

    def __init__(self, cfg=None, bank=None, root=None):
        self.cfg = dict(cfg or MAP_NAV_BUTTON)
        if bank is None:
            root = root or os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")
            bank = vision.TemplateBank(root)
        self.bank = bank

    def read(self, img):
        s, loc = self.bank.best_score(img, self.cfg["tpl"], roi=self.cfg["roi"])
        if s < self.cfg["threshold"] or loc is None:
            return {"found": False, "score": float(s), "center": None, "click": None}
        tpl = self.bank.load(self.cfg["tpl"])
        center = (loc[0] + tpl.shape[1] // 2, loc[1] + tpl.shape[0] // 2)
        return {"found": True, "score": float(s), "center": center,
                "click": tuple(self.cfg["click"])}

    def nav_button_present(self, img):
        return self.read(img)["found"]


# ==================== 地图全览（G 键）====================
# ★★ 2026-09-28 落地。**语义**由用户两次当面纠正确定，别再按字面猜：
#   - **只要有路 = 走过 / 已探索**（与颜色无关）；
#   - **暖棕地板 = 有宝箱的房间**（实测 H 9-14 / S 42-49 / V 107-112）；
#   - **冷蓝灰**（H≈105-114） = 非宝箱房 / 空白 / 未探明。
#   ⇒ 所以「房间走没走满」**不是**判据，「**这个房间有没有大宝箱**」才是。
#
# 面板：地图内容区。左右两边要留出 HUD —— 左上雷达盘与顶部「探索目标」金币**同为金黄**，
#       会被玩家标记的色段抓到（实测 (130,170) 雷达盘 545px、(453,81) 金币 369px）。
MAP_PANEL = (470, 60, 1520, 1000)

# --- 闸：地图 UI 开着吗 ---
# 取右下角「全览 / 我的位置」按钮组做模板（templates/map_fullview_btns.png，286x74）。
# 实测（2026-09-28）：
#   91 张真机 F9 截图：4 张地图帧 **1.000**（按钮组是静态的，像素级一致），
#                       其余 87 张最高 **0.219**；
#   2230 帧全量扫描：>=0.90 共 270 帧（最低 0.998）；<0.90 最高 0.323
#                     —— **[0.40, 0.90) 一个样本都没有，空档 0.675**。
# → 阈值 0.60 落在空档里（两侧余量 ≥0.28）。
# ⚠️ 闸只回答"地图 UI 开着"，**分不出「全览 / 我的位置」两种视图**：
#    分视图要靠 `MAP_PLAYER_BAND` 的两段面积带（见 `view()`）。
#
# ⚠️⚠️ 2026-10-01 **更正**：本行原先写「全览视图下**没有玩家标记** → `player` 返回
#    None，这是正常的不是漏检」—— **那是错的**（该说法已在此前一轮的 `_f11` 复查处
#    被推翻，只是注释没改）。实测：全览视图**有**玩家标记，只是**缩小到约 0.4×**：
#      真机全览帧 MuMu-20261001-191358 / -191811：金盘 area=101 / 103 px；
#      我的位置帧：area 568~655 px。
#    `MAP_PLAYER_BAND["min_area"]=400` 是照「我的位置」标定的 ⇒ 全览下**必然漏检**。
#    ⇒ 两段面积带 + `view()` 见下。
MAP_OPEN_GATE = dict(tpl="map_fullview_btns.png", roi=(1580, 910, 1919, 1050),
                     threshold=0.60,
                     # 全库 32 张 fullview 实测按钮组左上角固定为 (1612,938)，最低分 0.9999998；
                     # 锚点窗只用于省匹配面积，分值阈值不变；删 anchor 自动退回旧 roi。
                     anchor=dict(x=1612, y=938, template_size=(286, 74), pad=8))

# --- 大宝箱的地图标记：**淡紫色立体小箱图标** ---
# 模板 templates/map_bigchest.png（62x40，从真机帧 (925,646)-(987,686) 裁的那个干净图标）。
# ⚠️ **不是**图例里的 `[IX]`「容器」；用户 2026-09-28 17:4x 确认「四角那些淡紫小箱 = 大宝箱」。
# 实测（15 张地图帧 + 4 张真机帧）：
#   有箱的帧最高分 0.896 / 0.915 / 0.937 / 0.937（真机源帧 1.000）
#   无箱的帧最高分 ≤ 0.460（11 帧）
#   ⇒ **空档 [0.460, 0.896] = 0.436**，阈值取 0.70（两侧余量 ≥0.24）。
# ⚠️ 玩家标记会**压住**脚下的箱子图标 → 那个图标检不出（真机帧 4 个箱子只给出 3 个，
#    少的正是被金黄盘盖住的那个）。**这是物理遮挡，不是阈值问题，别去调阈值。**
# ⚠️ 模板只有**一个尺度**（= 「我的位置」视图）。**全览视图**下图标会变小 ⇒ 单尺度必然漏检。
#
# ✅ **2026-10-01 双尺度标定完成（空档流程已走，18 张用户样本全量）**：
#    尺度曲线（`logs/route_guide/v2_full_scan.json` 的 `scores`）**每种视图都是单峰**：
#      全览 12 帧：0.40 → 0.803~0.968（峰）；0.45 → 0.775~0.859；0.50 → 0.496~0.620；
#                  1.00 → 0.404~0.478（谷）
#      我的位置（附加：特殊区域雕像交互位置.png）：1.00 → **0.933**（峰）；
#                  0.40 → 0.497；0.45 → 0.473
#    ⇒ **两视图零串扰**，各自取峰值尺度：全览 0.40、我的位置 1.00。
#    空档：正样本最低峰 0.803；同尺度负样本（我的位置帧 + 6 张非地图帧）≤ 0.580
#          ⇒ **空档 [0.580, 0.803] = 0.223**，阈值仍取 0.70（两侧余量 ≥0.11）。
#    ⚠️ **残留风险**：负样本里**没有一张"全览且无宝箱"的帧**（用户样本每张都有箱）。
#       0.70 在 0.40 尺度上的假阳率**尚未实测**，真机跑图时若出现"凭空宝箱"先看这里。
#    ⚠️ 玩家标记会压住脚下的箱子图标（物理遮挡）—— 那个图标永远检不出，别调阈值。
MAP_BIGCHEST = dict(tpl="map_bigchest.png", threshold=0.70, nms_px=45,
                    scale=dict(fullview=0.40, myloc=1.00))
# PC 端全览紫箱模板（2026-11-30 实机 235626_034 `[|O|]` 图标，仅 fullview 生效；D006：map_bigchest_pc_enabled=False 停用）
MAP_BIGCHEST_PC = dict(tpl="map_bigchest_pc.png", threshold=0.72, nms_px=35,
                       scale=dict(fullview=1.00))
# PC 端全览紫箱「亮区」模板（2026-12-03 002711 实机完全点亮房高对比 [|O|] 图标；
#   D006：map_bigchest_pc_lit_enabled=False 退回仅暗雾边单模板）
MAP_BIGCHEST_PC_LIT = dict(tpl="map_bigchest_pc_lit.png", threshold=0.56, nms_px=35,
                           scale={"fullview": 1.0})
# ★ 2026-12-06 b28 P0-3：全览半迷雾紫箱 7×7 局部高通去雾边检测默认口径。
#   D006：config.GLOBAL_ROUTE.map_bigchest_pc_fog_hp_enabled=False 停用。
MAP_BIGCHEST_PC_FOG_HP_TH = 0.56
MAP_BIGCHEST_PC_FOG_HP_MIN_STD = 4.0

# --- 玩家标记：金黄圆盘 ---
# 色段与 HUD 雷达盘同源（都是金黄）→ 只能靠 MAP_PANEL 把它排除在外。
# 实测面积：真机 517px；记录帧 498~579px（12 帧）。min_area 取 400 与金币图标(369)分开。
# ⚠️ 盘里的**白竖条不是朝向**：跨 12 帧测角度，10 帧在 86~96°（竖直）、2 帧 121/122°
#    （与白色宝箱图标糊在一起）⇒ 它是**固定朝向的玩家剪影**。
# ⚠️⚠️ **min_area=400 只适用于「我的位置」视图。全览视图下金盘只有 60~340px**
#    （真机实测 101/103；用户样本 84~119）⇒ 用 400 会**必然漏检**。
#    `view()` 会按两段面积带自动判别，`player()` 也接受 `band=` 参数。
MAP_PLAYER_BAND = dict(hue=(14, 34), sat_min=110, val_min=140, min_area=400)

# --- 两条互斥的「金盘尺寸带」= 视图判别器（2026-10-01 落地）---
# 依据：16 张用户样本 + 91 帧真机开图帧，**零跨带误判**。
#   全览    面积 60~340 ｜ 短边 6~18  ｜ 长边 6~22   ｜ 长宽比 0.45~2.2
#   我的位置 面积 400~1400｜ 短边 20~48 ｜ 长边 20~60  ｜ 长宽比 0.45~2.2
# `white` = bbox 内 (S<70 & V>170) 的像素数 = **盘里的白剪影**，只用于**排序**，
# ⚠️ **绝不能当硬阈值**：`路线指引.png`(a=103) / `路线指引V2.png`(a=115) /
#    样本3(w=2) 都是白的为 0 或 2 的**真金盘**，硬卡 ≥4 会误杀（踩过）。
#
# ⚠️ 真机帧里还有一批落不进任何带的（`logs/_f11_frames` 50/56 落「我的位置」、
#    6 帧 unknown；`logs/_mapref` 4/12 unknown、2 帧**两带都命中**）
#    ⇒ 「两者都不是」时 `view()` 返回 **None，不许猜**。
#
# ⚠️⚠️ **2026-10-02 真机双向实测：这条带判的是「地图缩放」，不是「视图模式」** ——
#    两个**独立**信号，只是**恰好**在历史样本里同向变化，所以一直被当成同一个。
#    证据（`tools/probe_view_btn.py --cycle 2`，A/B 两态逐像素幂等可复现）：
#      · A 态（点「全览」图标）  ：盘 area=**81**  @(1066,799)  → 落 fullview 带 ✅
#      · B 态（点「我的位置」图标）：盘 area=**87**  @(1086,539)  → 落 fullview 带 ❌
#        但 B **确实是「我的位置」**（点击后帧变化 18205px、且两次点击逐像素完全相同；
#        其盘心 (1086,539) 与 `logs/calib_20261002` 那 205 帧 myloc 的 (1086~1096,529~540)
#        几乎同一点）⇒ **同一视图、面积差 6 倍**（87 vs 507），面积带必然失效。
#    **为什么会这样**：切视图时**缩放倍率被继承** —— 从「全览」切回「我的位置」，
#      画面仍是全览的缩小倍率 ⇒ 盘也小。所以 `area` 反映的是**当前缩放**，
#      而 myloc 只有在**缩放到最大**时盘才够 400。
#    **后果（必须知道）**：myloc 若处于「缩小」状态，`view()` 会**假阳报 fullview**
#      ⇒ `indoor_route` 会以为"已是全览口径"，把 myloc 的读数喂给全览路点
#      ⇒ 跨坐标系走位乱，**且不会触发它自己的切视图纠正**。
#    **为什么暂时不改判据**：单帧下**没有**已验证的替代信号可用（见下），
#      贸然换判据可能引入更大的假阳。**先记账，不猜。**
#    ★ **下一步该走的方向**（本班已定位，未实现）：**用「钉死 vs 游走」替代面积** ——
#      myloc 的玩家标记**钉死在屏幕固定点**（205 帧里 115 帧恒为 (1086,540)），
#      而 fullview 的玩家坐标**随世界位置变**（实测 1071,761 / 1204,849 / 1225,533 各不同）。
#      这是**跨缩放**都成立的语义差异（B 态缩到 87px 时盘心仍是 (1086,539)）。
#      实现需要**跨帧状态**（`nav.py` 已有 `content_min_resp` 等内容位移量可复用），
#      `view()` 是**单帧**接口 ⇒ 接线方案需单独设计，别在 `view()` 里塞状态。
MAP_PLAYER_BANDS = dict(fullview=dict(area=(60, 340), short=(6, 18), long=(6, 22),
                                      ar=(0.45, 2.2)),
                        myloc=dict(area=(400, 1400), short=(20, 48), long=(20, 60),
                                   ar=(0.45, 2.2)))

# --- ★★ 视图假阳的「钉死」复核器（2026-10-20 晚班，_s33 双 bug 实锤）---
# 面积带判的是「缩放」不是「视图模式」（见上方 2026-10-02 记账）：myloc 继承
# 全览的缩小倍率时 view() **假阳报 fullview** ⇒ 室内路线把 myloc 读数喂给全览
# 路点（_s33：玩家读数钉 (1086,539/540)，门扫描 Δ 全错、盲 F 7 次 0 开）。
# 单帧 UI 锚已证伪：全览与 myloc 的 **UI 外壳同布局**（「点击地图并导航」提示条、
# 右侧缩放滑杆、右下「全览/我的位置」按钮两视图都有）⇒ 只剩**跨帧语义**：
#   myloc = 跟随视图，玩家标记**钉死在屏幕特征位 (1086,539)**（205 帧里 115 帧
#   严格相等；10-02 双向实测 B 态 87px @ (1086,539)；_s33 标定读图同位）；
#   fullview = 固定地图，盘心随世界位置大幅游走（1071,761 / 1204,849 / 1225,533）。
# 两层判据（全部实测背书）：
#   层1 特征钉（单帧）：fullview 判定 + 盘心距 (1086,539) ≤ radius_px ⇒ 假阳；
#   层2 静止窗（跨帧）：最近窗口内盘心拍间位移 ≤ drift_px 连续 ≥ min_run 拍
#      ⇒ 跟随视图（_s33 17:41:04~05 的 myloc 平滑漂移帧拍间位移仅 4~9px）。
# 误伤面：真 fullview 玩家**静止**在投影恰为 (1086,539) 的世界点 ⇒ 幂等重切一次
#   图，无实质代价（「点全览」在全览态逐像素幂等）；雕像房行走带 (1100~1146,
#   322~333) 距钉位 200px+，正常跑图不会撞上。解除条件：盘心拍间位移 > drift_px
#   （真游走）或盘心丢失（断链）。
# ★ 2026-10-20 晚（_s34 实锤补丁）：层2 原判据（拍间位移 ≤10px 连续 3 拍）在
#   **真 fullview 跑图**下也会命中——全览缩放下角色 1 拍位移仅 1.4~4.5px
#   （_s34 21:32:54 玩家 (1063,749)→(1064,748)→(1064,745)）⇒ 真全览被误判
#   myloc → 乱重切（每次点击都是 toggle！）把视图切乱。补**钉位带约束**：
#   段内每个盘心必须都在钉位邻域 band_px 内——myloc 漂移帧距钉位 ≤10px，
#   全览跑图盘心距钉位 100~200px，一刀分开。
VIEW_PIN = dict(xy=(1086, 539), radius_px=8.0, drift_px=10.0, band_px=24.0,
                window=4, min_run=3, static_min_run=3)


class ViewPinGate:
    """「钉死 vs 游走」跨帧视图复核器（修正 view() 的 myloc→fullview 假阳）。

    用法（每拍读图后、消费盘心之前）：
        v = gate.observe(player_center, moving=is_moving)
        # v == "myloc" ⇒ 当拍 fullview 判定**不可信**（跟随视图假阳），
        #                调用方应按 myloc 处置（重切全览 / 拒绝坐标系敏感判读）。

    ★ moving 语义（EndToEndSwitchTests 实锤，2026-10-20 晚）：**前两层判据都要求
      moving=True** —— "玩家在被移动（~1.5s 内发过位移指令）而盘心不动"才构成
      跟随视图的证据；**没有移动证据的单帧/两帧静止是歧义态**（真 fullview 玩家
      恰好站在钉位投影点 / 端到端桩的恒定盘心），**不许猜**，维持原判定。
      2026-11-23 第三层：无 moving 时连续 static_min_run（默认 3）帧仍钉在
      radius 内才确认 myloc，堵切图后无位移指令的 _s48 盲区；0 可完整回退。
    状态：窗口 ≤ VIEW_PIN["window"] 个盘心；一旦判出**持续生效**（_pin_active），
    直到盘心拍间位移 > drift_px（真游走）或盘心丢失（断链）才解除——
    否则同一假阳态会每拍重判、刷爆切图预算。
    """

    def __init__(self, cfg=None):
        c = dict(VIEW_PIN)
        if isinstance(cfg, dict):
            c.update(cfg)
        self.xy = tuple(float(v) for v in c["xy"])
        self.radius = float(c["radius_px"])
        self.drift = float(c["drift_px"])
        self.band = float(c.get("band_px", 3.0 * self.radius))
        self.window = max(2, int(c["window"]))
        self.min_run = max(2, int(c["min_run"]))
        # 无 moving 证据时的静帧确认：连续 N 帧仍在特征钉位才判 myloc。
        # 0 = D006 回退到旧行为（静止永远是歧义态）。
        self.static_min_run = max(0, int(c.get("static_min_run", 3)))
        self.hist = []          # [(x, y, moving)] 最近盘心
        self._static_pin_run = 0
        self._pin_active = False
        self.hits = 0           # 触发次数（False→True 跳变计数）

    def reset(self):
        """新一局：窗口与闩锁清空。"""
        self.hist = []
        self._static_pin_run = 0
        self._pin_active = False
        self.hits = 0

    def _pin_hit(self, center):
        dx = float(center[0]) - self.xy[0]
        dy = float(center[1]) - self.xy[1]
        return (dx * dx + dy * dy) <= self.radius * self.radius

    def _still_run(self):
        """层2：最近读数里 **moving 连续段**内拍间位移 ≤ drift 达 min_run 拍。

        段长只数 moving=True 的拍（"被移动而没动"的读数）；
        moving=False 的拍把段清零（静止歧义态不许充当跟随视图的证据）。
        ★ 钉位带约束（_s34 实锤补丁）：段内每个盘心都必须在钉位邻域
        `band_px` 内——全览缩放下角色 1 拍位移仅 1~5px（≤drift）但盘心距
        钉位 100~200px；没有这条，真 fullview 跑图会被误判成 myloc。
        """
        pts = self.hist[-self.window:]
        if len(pts) < self.min_run:
            return False
        run, best = (1 if (pts[0][2] and self._in_band(pts[0])) else 0), 0
        for i in range(1, len(pts)):
            if not pts[i][2] or not self._in_band(pts[i]):
                run = 0                    # 无移动证据 / 出钉位带 ⇒ 段清零
                continue
            dx = pts[i][0] - pts[i - 1][0]
            dy = pts[i][1] - pts[i - 1][1]
            if dx * dx + dy * dy <= self.drift * self.drift:
                run += 1
            else:
                run = 1
            best = max(best, run)
        return best >= self.min_run

    def _in_band(self, pt):
        """盘心是否在钉位邻域带内（层2 的"跟随视图盘心不离位"约束）。"""
        dx = float(pt[0]) - self.xy[0]
        dy = float(pt[1]) - self.xy[1]
        return (dx * dx + dy * dy) <= self.band * self.band

    def observe(self, center, moving=False):
        """返回 "myloc"（当拍 fullview 判定假阳，**持续到解除**）/ None（维持原判定）。

        moving：**近期**（~1.5s 内）是否发过位移指令（调用方用 motion 探针判）。
        """
        if not center:
            # 盘心丢了 ⇒ 连续性断链，全部清空（下一拍重新累计）
            self.hist = []
            self._static_pin_run = 0
            self._pin_active = False
            return None
        self.hist.append((float(center[0]), float(center[1]), bool(moving)))
        self.hist = self.hist[-self.window:]
        if len(self.hist) >= 2:
            dx = self.hist[-1][0] - self.hist[-2][0]
            dy = self.hist[-1][1] - self.hist[-2][1]
            if dx * dx + dy * dy > self.drift * self.drift:
                self._pin_active = False       # 盘心真的游走了 ⇒ 解除闩锁
        # 切图后常没有 moving 证据（_s48 的结构性盲区）：不能用单帧钉位硬拒绝，
        # 但连续 static_min_run 帧仍钉在特征位时，已构成独立的跟随视图证据。
        self._static_pin_run = (self._static_pin_run + 1
                                if self._pin_hit(self.hist[-1]) else 0)
        _static_hit = (self.static_min_run >= 2
                       and self._static_pin_run >= self.static_min_run)
        hit = ((moving and self._pin_hit(self.hist[-1]))
               or self._still_run() or _static_hit)
        if hit and not self._pin_active:
            self.hits += 1                     # 只在 False→True 跳变计一次
        self._pin_active = self._pin_active or hit
        return "myloc" if self._pin_active else None

# --- 玩家视野扇形（**朝向**）—— ⚠️⚠️ 2026-10-01 **判负，勿用于决策** ---
# 本常量保留**只为记录负结果**，防止后人重复踩坑。`MapReader.heading()` 同理。
#
# 试过的三套判据与结论（全部实测，证据在 `logs/route_guide/`）：
#   ① 全局灰段（S≤60 & V∈[90,200]）→ 抓到**整片走廊**（bbox 150×115），
#      方位角 157/140 全是走廊几何。因走廊与扇形**同为低饱和**，分不开。
#   ② 近环带白度 − 同环带**中位数**（W=V(255−S)/255，r∈[9,20]）
#      → 肉眼在极坐标展开图上**能看到楔形**（`cone_polar.png`），9 样本方位角
#      −36°~−52°、半高张角 25°，看着像成功。
#      **但一测稳定性就垮**：盘心挪 ±3px，只有 2/9 样本仍落同一 ±15° 簇；
#      峰−次峰中位只有 2.4~7.8（峰值 ~48）⇒ **两个几乎等高的峰，挪 1px 就换峰**。
#      例：N1 盘心 (1070,759) 与 (1069,759) 只差 1px，方位角从 −41° 翻到 −123°，
#      两者 dev 只差 0.4（47.5 vs 45.7）。
#   ③ 近环带 − **远环带**（环带对比度，去径向梯度）→ 略好，仍只有 3/9 稳定。
#  ⇒ **结论：这个"扇形"不是可提取的朝向信号**（至少不是这种色度/亮度对比度能提的）。
#     要拿朝向得换**完全不同的信号源**（模板/形状/多帧差分），别在这条路上再调参。
#  ⇒ 这也解释了 `hud.py` 原注释里"15 个样本从 7° 散到 356°"——不是色段太脏，是**信号本身弱**。
#
# ✅ **可用的替代（已具备条件，尚未接线）**：**位置差分求朝向**。
#    全览视图坐标跨局固定（真机 N1/N2 vs 离线 7 图相位相关 |dx|,|dy| ≤ 0.07px），
#    且盘心可读（`player()`）⇒ 「走一小步 → 前后两次盘心之差」就是**地图系前进方向**。
#    这条路只需要已在用的盘心检测，不引入新判据。**落地前仍要先标定。**
CONE_HEADING = None         # 判负；不给参数，免得有人照着填

# --- 暖棕地板 = **有宝箱的房间**（不是"已探索"）---
# 实测：H 9-14 / S 42-49 / V 107-112；单帧最大两个连通域 42516 / 29291 px。
MAP_ROOM_BAND = dict(hue=(6, 20), sat_min=30, val_min=85, sat_max=80, val_max=165,
                     min_area=1500)


class MapReader:
    """读「G 全览地图」：**在不在 + 玩家在哪 + 哪几个房间有大宝箱**。

    用法：
        r = MapReader()
        if r.is_open(frame):          # 最便宜，只跑闸
            d = r.read(frame)
            if d["player"]: ...
            for c in d["chests"]: ...

    read() 返回:
        found   地图 UI 是否开着（闸）
        score   闸的模板分（**永远返回**，便于记录/调阈值）
        view    "fullview" / "myloc" / None（两条金盘面积带判出；None = **不许猜**）
        player  玩家标记 {"center", "box", "area"}；被遮住/尺寸落带外时为 None
        heading 玩家**朝向**（度，屏幕坐标：0°=右、+90°=下、−90°=上）；读不到时 None
        chests  大宝箱图标列表 [{"center", "score"}]（可能为空）
        rooms   暖棕房间列表 [{"box", "area"}]（= **有宝箱的房间**），按面积降序

    ⚠️ 输入必须是**真彩 BGR**（`core/capture.py` 的 `imread_true` / IPC 通道）。
       历史 `shots/**` 的 JPEG 是**互换色**的，直接喂进来颜色判据会全错。
    ⚠️ **阈值都有实测空档**，改之前先回看上面的常量注释，别凭感觉调。

    ⚠️⚠️ **朝向（视野扇形）2026-10-01 判定为不可用** —— 三套判据全试过且实测失败，
       详见 `CONE_HEADING` 常量注释与 `logs/route_guide/cone_stability*.json`。
       简版：极坐标展开图上肉眼看得到楔形，但盘心只挪 1px 方位角就从 −41° 翻到
       −123°（两个几乎等高的峰）⇒ **是在双峰噪声里挑数，不是在读数**。
       `heading()` 保留但**不要拿它做决策**；要朝向请走「位置差分」（见常量注释末段）。
    """

    def __init__(self, bank=None, root=None):
        if bank is None:
            root = root or os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")
            bank = vision.TemplateBank(root)
        self.bank = bank

    # ---------- 闸（最便宜，先跑它） ----------
    def is_open(self, img):
        """地图 UI 开着吗。只跑闸，不做任何颜色/模板的后续工作。"""
        anchor = MAP_OPEN_GATE.get("anchor")
        roi = MAP_OPEN_GATE["roi"]
        if anchor:
            pad = int(anchor["pad"])
            tw, th = anchor["template_size"]
            roi = (anchor["x"] - pad, anchor["y"] - pad,
                   anchor["x"] + tw + pad, anchor["y"] + th + pad)
        s, _ = self.bank.best_score(img, MAP_OPEN_GATE["tpl"], roi=roi)
        return bool(s >= MAP_OPEN_GATE["threshold"])

    # ---------- 金盘候选（两块共用） ----------
    def _gold_blobs(self, img, roi=None):
        """ROI 内所有金黄连通域 + 形状量；坐标始终换算回全屏。"""
        region = MAP_PANEL if roi is None else roi
        x1, y1 = region[0], region[1]
        hsv = cv2.cvtColor(vision.roi(img, region), cv2.COLOR_BGR2HSV)
        b = MAP_PLAYER_BAND
        lower = np.array([b["hue"][0], b["sat_min"], b["val_min"]], dtype=np.uint8)
        upper = np.array([b["hue"][1], 255, 255], dtype=np.uint8)
        m = cv2.inRange(hsv, lower, upper)
        S, V = hsv[..., 1], hsv[..., 2]
        area_ranges = [(band["area"][0], band["area"][1]) for band in MAP_PLAYER_BANDS.values()]

        def _extract(mask):
            n, lab, st, ce = cv2.connectedComponentsWithStats(mask, 8)
            out = []
            for k in range(1, n):
                bx, by, bw, bh = (int(v) for v in st[k, :4])
                area = int(st[k, 4])
                if not any(lo <= area <= hi for lo, hi in area_ranges):
                    continue
                sub_s = S[by:by + bh, bx:bx + bw]
                sub_v = V[by:by + bh, bx:bx + bw]
                out.append(dict(area=area, w=bw, h=bh,
                                short=min(bw, bh), long=max(bw, bh),
                                ar=bw / float(bh) if bh else 0.0,
                                white=int(((sub_s < 70) & (sub_v > 170)).sum()),
                                center=(bx + x1 + bw // 2, by + y1 + bh // 2),
                                box=(bx + x1, by + y1, bx + x1 + bw, by + y1 + bh)))
            return out

        out = _extract(m)
        # ★ 2026-12-04 Step6 P0（D006：config.GLOBAL_ROUTE["map_player_debridge_enabled"]）：
        #   玩家金盘贴着 1~2px 黄色门线时，inRange 会把两者焊成一个连通域 ⇒ 面积/
        #   长宽全部落带外（104517.log：0 候选 → view()=None）。仅当整帧没有任何候选
        #   落带时，才对掩码做开运算剥离细桥接后重算；正常帧零额外计算、
        #   输出逐像素不变。
        # ★ 2026-12-07 b34（D006：`map_player_debridge_2x2_first_enabled`）：
        #   真机 1080p 全览的 1px 竖直黄色关门线焊住 12×13 空心“1”金盘时，
        #   3×3 开运算会把空心环腐蚀到面积 58+21（<60）也落带外；2×2 只切断
        #   1px 桥接、保面积 ~91（11×13）落带。故先试 2×2，命中即返回；
        #   2px 厚桥 2×2 切不断时回落 3×3（非空即返回，旧兜底不变）。
        if not any(self._in_band(r, band) for r in out
                   for band in MAP_PLAYER_BANDS.values()):
            import config
            cfg = getattr(config, "GLOBAL_ROUTE", {}) or {}
            if bool(cfg.get("map_player_debridge_enabled", True)):
                if bool(cfg.get("map_player_debridge_2x2_first_enabled", True)):
                    _out3 = []
                    for ksize in ((2, 2), (3, 3)):
                        m_open = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                                                  np.ones(ksize, np.uint8))
                        out2 = _extract(m_open)
                        if any(self._in_band(r, band) for r in out2
                               for band in MAP_PLAYER_BANDS.values()):
                            return out2
                        if ksize == (3, 3):
                            _out3 = out2
                    if _out3:
                        return _out3
                else:
                    m_open = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                                              np.ones((3, 3), np.uint8))
                    out2 = _extract(m_open)
                    if out2:
                        return out2
        return out

    @staticmethod
    def _in_band(rec, band):
        return (band["area"][0] <= rec["area"] <= band["area"][1] and
                band["short"][0] <= rec["short"] <= band["short"][1] and
                band["long"][0] <= rec["long"] <= band["long"][1] and
                band["ar"][0] <= rec["ar"] <= band["ar"][1])

    def view(self, img):
        """`"fullview"` / `"myloc"` / `None`。**None 就是"不知道"，不许猜。**

        判据 = 取**最佳金盘候选**（排序：白剪影数 ↓，面积 ↓），返回它所属的
        **互斥面积带**（`MAP_PLAYER_BANDS`）。

        ⚠️ **不能写成"两带都命中就返回 None"**：实测 `附加：特殊区域雕像交互位置.png`
           （我的位置）里，除真盘（area=529 / white=65）外还有一个 area=66 的
           小块落进 fullview 带 ⇒ 集合式判据会把它误判成 None。**踩过。**
        ⚠️ 候选一个都不落带 → None（真机帧里确有这种：`logs/_mapref` 4/12）。
        """
        best, best_band = None, None
        for rec in self._gold_blobs(img):
            band = None
            for name, b in MAP_PLAYER_BANDS.items():
                if self._in_band(rec, b):
                    band = name            # 两带互斥，至多命中一个
                    break
            if band is None:
                continue
            key = (rec["white"], rec["area"])
            if best is None or key > best:
                best, best_band = key, band
        return best_band

    # ---------- 玩家标记 ----------
    def player(self, img, band=None):
        """金黄圆盘（玩家）在哪儿。没有就返回 None。

        `band` = "fullview" / "myloc" / None：
            None（默认）→ **两条带都试**，命中即返回（自动适配缩放）；
            显式传视图名 → 只认那条带（调用方已判过视图时更快更严）。
        """
        cands = self._gold_blobs(img)
        bands = ([MAP_PLAYER_BANDS[band]] if band in MAP_PLAYER_BANDS
                 else list(MAP_PLAYER_BANDS.values()))
        pick = None
        for rec in cands:
            if not any(self._in_band(rec, b) for b in bands):
                continue
            # 同带多候选（真盘 + 黄色标注长条）时：白剪影优先，再比面积。
            # ⚠️ `white` 只用于排序（硬阈值会误杀 w=0 的真盘，见常量注释）。
            key = (rec["white"], rec["area"])
            if pick is None or key > pick[0]:
                pick = (key, rec)
        if pick is None:
            return None
        r = pick[1]
        return {"center": r["center"], "box": r["box"], "area": r["area"]}

    # ---------- 玩家朝向（视野扇形）—— ⚠️ 判负，勿用于决策 ----------
    def heading(self, img, center=None, band=None):
        """玩家**朝向**（度，屏幕坐标：0°=右、+90°=下、−90°=上）。读不到返回 None。

        ⚠️⚠️ **2026-10-01 判定不可用，不要拿它做决策。** 保留实现只为留痕。
           盘心挪 1px 结果就从 −41° 翻到 −123°（详见 `CONE_HEADING` 常量注释）。
           要朝向请走「位置差分」：全览坐标跨局固定 + 盘心可读 ⇒ 前后两次盘心之差
           就是地图系前进方向。**落地前要先标定。**
        """
        if CONE_HEADING is None:
            return None
        if center is None:
            p = self.player(img, band=band)
            if p is None:
                return None
            center = p["center"]
        cx, cy = int(center[0]), int(center[1])
        cfg = CONE_HEADING
        r0, r1 = cfg["r_in"], cfg["r_max_band"]
        n_th = 360
        th = np.deg2rad(np.arange(n_th))
        ct, st = np.cos(th), np.sin(th)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
        H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        W = V * (255.0 - S) / 255.0
        Hh, Hw = img.shape[:2]
        prof = np.zeros(n_th, np.float32)
        for i in range(n_th):
            acc = []
            for r in range(r0, r1 + 1):
                x = int(round(cx + r * ct[i])); y = int(round(cy + r * st[i]))
                if 0 <= x < Hw and 0 <= y < Hh:
                    # 排除盘体本身（金黄）
                    if 14 <= H[y, x] <= 34 and S[y, x] >= 110 and V[y, x] >= 140:
                        continue
                    acc.append(W[y, x])
            prof[i] = float(np.mean(acc)) if acc else 0.0
        if not np.any(prof):
            return None
        if cfg["median_subtract"]:
            prof = prof - float(np.median(prof))
        i = int(np.argmax(prof))
        return float((i + 180) % 360 - 180)

    # ---------- 大宝箱图标 ----------
    def chests(self, img, view=None):
        """淡紫立体小箱图标 / PC 全览 `[|O|]` 大箱图标的**全部**位置，按分数降序。

        `view` = "fullview" / "myloc" / None：
            "fullview" / "myloc" → 用该视图的模板尺度（`MAP_BIGCHEST["scale"]`）；
            **None → 沿用单尺度 1.00**（= 改动前的行为，逐字节回退）。
        ⚠️ 为什么 None 不"两个尺度都跑"：那会把假阳面翻倍，而 0.40 尺度上的
           假阳率**尚未实测**（负样本里没有一张"全览且无宝箱"的帧）⇒ 宁可漏、
           不可凭空多。`read()` 会把判出的视图传进来，所以生产路径仍有双尺度。

        NMS：`nms_px` 内视为同一个图标（模板匹配在图标附近会连片高分）。
        """
        tpl0 = self.bank.load(MAP_BIGCHEST["tpl"])
        scales = [MAP_BIGCHEST["scale"].get(view, 1.00)]
        thr, r = MAP_BIGCHEST["threshold"], MAP_BIGCHEST["nms_px"]
        hits = []
        for sc in dict.fromkeys(scales):        # 去重保序
            tpl = (tpl0 if sc == 1.0 else cv2.resize(
                tpl0, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA))
            res = vision.TemplateBank.score_map(vision.roi(img, MAP_PANEL), tpl)
            if res is None:
                continue
            ys, xs = np.where(res >= thr)
            for y, x in zip(ys, xs):
                hits.append((float(res[y, x]), int(x), int(y),
                             int(tpl.shape[1]), int(tpl.shape[0])))
        pc_on = False
        if view == "fullview":
            try:
                import config
                pc_on = bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                    "map_bigchest_pc_enabled", True))
            except Exception:
                pc_on = True
        if pc_on:
            try:
                tpl_pc = self.bank.load(MAP_BIGCHEST_PC["tpl"])
            except Exception:
                tpl_pc = None
            if tpl_pc is not None:
                res_pc = vision.TemplateBank.score_map(
                    vision.roi(img, MAP_PANEL), tpl_pc)
                if res_pc is not None:
                    ys, xs = np.where(
                        res_pc >= MAP_BIGCHEST_PC["threshold"])
                    for y, x in zip(ys, xs):
                        hits.append((float(res_pc[y, x]), int(x), int(y),
                                     int(tpl_pc.shape[1]),
                                     int(tpl_pc.shape[0])))
            # ★ 2026-12-03 002711：并行加扫亮区高对比 [|O|] 模板（救完全点亮房漏检），
            #   命中追加进同一 hits，由下方统一 NMS 去重合并；D006 可用配置关回单模板。
            try:
                pc_lit_on = bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                    "map_bigchest_pc_lit_enabled", True))
            except Exception:
                pc_lit_on = True
            if pc_lit_on:
                try:
                    tpl_lit = self.bank.load(MAP_BIGCHEST_PC_LIT["tpl"])
                except Exception:
                    tpl_lit = None
                if tpl_lit is not None:
                    res_lit = vision.TemplateBank.score_map(
                        vision.roi(img, MAP_PANEL), tpl_lit)
                    if res_lit is not None:
                        lit_thr = float((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                            "map_bigchest_pc_lit_threshold",
                            MAP_BIGCHEST_PC_LIT["threshold"]) or MAP_BIGCHEST_PC_LIT["threshold"])
                        ys, xs = np.where(res_lit >= lit_thr)
                        for y, x in zip(ys, xs):
                            hits.append((float(res_lit[y, x]), int(x), int(y),
                                         int(tpl_lit.shape[1]),
                                         int(tpl_lit.shape[0])))
            # ★ 2026-12-06 b28 P0-3（全览半迷雾紫箱 7×7 局部高通去雾边检测 ·
            #   D006 可回退）：半迷雾紫箱存在斜向暗光梯度，常规 TM_CCOEFF 仅
            #   0.543/<0.56 漏检。对 MAP_PANEL 与模板做同口径 7×7 高斯高通残差后
            #   匹配，再用局部高通标准差 ≥4.0 滤除纯暗雾底噪；395 张实拍 0 误报。
            #   False = 禁用本路检测（逐字节回退旧双模板行为）。
            try:
                fog_hp_on = bool((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                    "map_bigchest_pc_fog_hp_enabled", True))
                hp_thr = float((getattr(config, "GLOBAL_ROUTE", {}) or {}).get(
                    "map_bigchest_pc_fog_hp_threshold",
                    MAP_BIGCHEST_PC_FOG_HP_TH) or MAP_BIGCHEST_PC_FOG_HP_TH)
            except Exception:                             # noqa: BLE001
                fog_hp_on = True
                hp_thr = MAP_BIGCHEST_PC_FOG_HP_TH
            if fog_hp_on and tpl_pc is not None:
                roi_pc = vision.roi(img, MAP_PANEL)
                if (roi_pc is not None and roi_pc.size > 0
                        and roi_pc.shape[0] >= tpl_pc.shape[0]
                        and roi_pc.shape[1] >= tpl_pc.shape[1]):
                    hp_tpl = getattr(self, "_pc_fog_hp_tpl", None)
                    if hp_tpl is None:
                        tg = cv2.cvtColor(
                            tpl_pc, cv2.COLOR_BGR2GRAY).astype(np.float32)
                        hp_tpl = tg - cv2.GaussianBlur(tg, (7, 7), 0)
                        self._pc_fog_hp_tpl = hp_tpl
                    g = cv2.cvtColor(
                        roi_pc, cv2.COLOR_BGR2GRAY).astype(np.float32)
                    hp_img = g - cv2.GaussianBlur(g, (7, 7), 0)
                    res_hp = cv2.matchTemplate(
                        hp_img, hp_tpl, cv2.TM_CCOEFF_NORMED)
                    res_hp = np.nan_to_num(res_hp, nan=-1.0,
                                           posinf=-1.0, neginf=-1.0)
                    th, tw = hp_tpl.shape[:2]
                    mean = cv2.boxFilter(
                        hp_img, -1, (tw, th), normalize=True,
                        borderType=cv2.BORDER_REPLICATE)
                    mean2 = cv2.boxFilter(
                        hp_img * hp_img, -1, (tw, th), normalize=True,
                        borderType=cv2.BORDER_REPLICATE)
                    std = np.sqrt(np.maximum(mean2 - mean * mean, 0.0))
                    std_c = std[th // 2: th // 2 + res_hp.shape[0],
                                tw // 2: tw // 2 + res_hp.shape[1]]
                    res_hp = np.where(
                        std_c >= MAP_BIGCHEST_PC_FOG_HP_MIN_STD,
                        res_hp, -1.0)
                    ys, xs = np.where(res_hp >= hp_thr)
                    for y, x in zip(ys, xs):
                        hits.append((float(res_hp[y, x]), int(x), int(y),
                                     int(tw), int(th)))
        keep = []
        for s, x, y, tw, th in sorted(hits, key=lambda t: -t[0]):
            if all(abs(x - px) > r or abs(y - py) > r
                   for px, py, _, _, _ in keep):
                keep.append((x, y, s, tw, th))
        ox, oy = MAP_PANEL[0], MAP_PANEL[1]
        return [{"center": (x + ox + tw // 2, y + oy + th // 2),
                 "score": float(s)} for x, y, s, tw, th in keep]

    # ---------- 暖棕房间（= 有宝箱的房间） ----------
    def rooms(self, img):
        hsv = cv2.cvtColor(vision.roi(img, MAP_PANEL), cv2.COLOR_BGR2HSV)
        m = _band_mask(hsv, MAP_ROOM_BAND, val_max=MAP_ROOM_BAND["val_max"])
        n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
        ox, oy = MAP_PANEL[0], MAP_PANEL[1]
        out = []
        for k in sorted(range(1, n), key=lambda q: -st[q, 4]):
            if st[k, 4] < MAP_ROOM_BAND["min_area"]:
                break
            bx, by, bw, bh = (int(v) for v in st[k, :4])
            out.append({"box": (bx + ox, by + oy, bx + ox + bw, by + oy + bh),
                        "area": int(st[k, 4])})
        return out

    def view_player(self, img, roi=None):
        """一次金盘扫描同时返回 view/player；与分开调用 view()+player() 同口径。"""
        best = None
        for rec in self._gold_blobs(img, roi=roi):
            band = None
            for name, b in MAP_PLAYER_BANDS.items():
                if self._in_band(rec, b):
                    band = name
                    break
            if band is None:
                continue
            key = (rec["white"], rec["area"])
            if best is None or key > best[0]:
                best = (key, band, rec)
        if best is None:
            return None, None
        _key, band, rec = best
        player = {"center": rec["center"], "box": rec["box"], "area": rec["area"]}
        return band, player

    def read_location(self, img, roi=None):
        """定位专用轻读取：地图闸 + view + player，不扫宝箱/房间。"""
        if not self.is_open(img):
            return {"found": False, "view": None, "player": None}
        view, player = self.view_player(img, roi=roi)
        return {"found": True, "view": view, "player": player}

    def mask(self, img):
        """全览面板的真实地板掩码，供主图定位使用；不展开未知区域。"""
        from core.map_align import floor_mask
        return floor_mask(vision.roi(img, MAP_PANEL))

    # ---------- 一次读全 ----------
    def read(self, img):
        s, _ = self.bank.best_score(img, MAP_OPEN_GATE["tpl"],
                                    roi=MAP_OPEN_GATE["roi"])
        out = {"found": bool(s >= MAP_OPEN_GATE["threshold"]), "score": float(s),
               "view": None, "player": None, "heading": None,
               "chests": [], "rooms": []}
        if not out["found"]:
            return out                      # 闸没过 → 不在读地图，别再花钱
        out["view"] = self.view(img)
        out["player"] = self.player(img, band=out["view"])
        out["chests"] = self.chests(img, view=out["view"])
        out["rooms"] = self.rooms(img)
        return out


# ==================== 结算界面（「真相揭示」） ====================
# ✅ 2026-09-27 实测 —— **成功 / 失败两种结局、三种样式全抓到了**：
#    成功 A（pngshots/evac1/s14_012031.png，用户给的截图同帧）：
#        真相揭示 ｜ 厄运之女-新手-求生者 ｜ 本局提交 ｜ 44200 ｜ **点击任意区域继续**
#    成功 B（pngshots/settle2/settle_b.png，键盘探针期间实拍）：
#        真相揭示 ｜ 带出价值 ｜ 41200 ｜ 本局记录 ｜ 生存时长 240秒 ｜ 总阅历点
#        ｜ 击败异象 2个 ｜ **点击继续**
#    失败 判决页（pngshots/settle_fail/f1.png，用户提供的倒计时超时实拍）：
#        **迷失**（大红标题）｜ 厄运之女-新手-求生者 ｜ 迷失在加页手记的未篇 ｜ 点击任意区域继续
#    失败 结算详情（pngshots/settle_fail/f2.png）：
#        **迷失 ??** ｜ 带出价值 **0** ｜ 本局记录 ｜ 生存时长 720秒 ｜ 总阅历点 +0
#        ｜ 击败异象 0个 ｜ 点击继续
#    → **「真相揭示」是成功两式的共同关键词，最稳**；其余按样式各异。
#    所以判据是"**命中 SETTLE_KEYS 里任意一条**"而不是"全中"（当初这么写是对的）。
#    画面特征（各式一致）：**HUD 全灭** —— 底部 HUD 亮点数为 0（局内 369~5978）。
#    ⚠️ 判据用**文字**而不是"HUD 全灭"：后者分不出「结算 / 加载中 / 大厅 / 掉线」。
SETTLE_KEYS = ("真相揭示", "迷失", "点击任意区域继续", "点击继续",
               "本局提交", "带出价值", "本局记录", "生存时长")
# 「带出价值 / 本局提交」后面跟的数字 —— 两式标签不同，都要认
SETTLE_VALUE_TAGS = ("本局提交", "带出价值")

# ---- 成败判决（2026-09-27 用户提供的倒计时超时失败素材实证）----
#   成功：`真相揭示` —— 样本 evac1/s14、settle2/settle_b，**2/2 命中，失败 0/2 误命中**
#   失败：`迷失`     —— 样本 settle_fail/f1、f2，     **2/2 命中，成功 0/2 误命中**
#   ⚠️ **「带出价值」在成败两边都出现**（成功 41200 / 失败 0）→ **绝对不能当判据**。
#   ⚠️ 两者都命中时**优先判成功**（矛盾样本没见过，先偏向不误报失败）。
#   ⚠️ 样本量仍薄（成 2 / 败 2）。更隐蔽的结局（被淘汰 / 掉线判负）文案可能不同
#      → 遇到就往这里加，**别硬塞进对方那一栏**。
SETTLE_VERDICT_SUCCESS = ("真相揭示",)
SETTLE_VERDICT_FAIL = ("迷失",)

# ★★★ 2026-10-16（真机 _s4/_s5 两局实锤）：结算后的「获得新记忆」弹窗层 ★★★
#   现场：点掉「继续」后弹出「获得新记忆」（战斗掉落上限 2/999999，按钮
#   「确认记录」+ 勾选「今日不再显示」）。这一层**没有**任何结算判据词
#   ⇒ Settle 30s 兜底超时 → 交还 Explore → 在弹窗上乱开图（真机实锤）。
#   ⇒ read() 顺带认出这一层（文本就在全屏 OCR 结果里，**零额外开销**），
#     给出「确认记录」的文本框中心，供 Settle 优先点掉它。
#   ⚠️ 弹窗层**不是**结算页（found 不因此变 True）——别让它进记账。
SETTLE_MEMORY_KEYS = ("获得新记忆", "确认记录")


def extract_settle_value(items, tags=None):
    """从 OCR 条目里抠出「本局提交 / 带出价值」后面的数字（读不出给 None）。

    抽成独立函数是**刻意的**：这样它能**离线、确定性**地被回归测到，
    不用依赖"某台机器上 OCR 这一次到底怎么断词"。

    两种形态都要认（**这是 2026-09-29 抓到的真 bug**）：
      ① **并词**：标签与数字挤在**同一条** —— 实测样式A 读成 `'本局提交·44200'`
         （旧实现只找"另一条纯数字条目" ⇒ `value=None`，而且**只吞样式A**，静默）
      ② **分词**：标签与数字是两条 —— 样式B：`带出价值` / `41200`
         且两式相对位置不同（A 同行右侧、B 右下方约 62px）⇒ 不能只按"同行"匹配，
         放宽成"同高或下方 150px 内、偏右"，再取**欧氏距离最近**的纯数字条目。

    `items` 每项需含 `text` / `cx` / `cy`（`SettleReader.read` 里那种结构）。
    """
    tags = tuple(tags or SETTLE_VALUE_TAGS)
    for it in items:
        if not any(t in it["text"] for t in tags):
            continue
        # ① 并词：标签后面的尾巴里直接抠数字
        tail = it["text"]
        for t in tags:
            if t in tail:
                tail = tail.split(t, 1)[1]
                break
        m = re.search(r"\d+", tail)
        if m:
            return int(m.group(0))
        # ② 分词：找另一条纯数字、位置合理的条目，取最近
        cands = [o for o in items
                 if o is not it
                 and o["text"].strip().isdigit()
                 and -20 <= (o["cy"] - it["cy"]) <= 150
                 and o["cx"] >= it["cx"] - 60]
        if cands:
            best = min(cands, key=lambda o: (o["cx"] - it["cx"]) ** 2
                       + (o["cy"] - it["cy"]) ** 2)
            return int(best["text"])
    return None


class SettleReader:
    """认出「本局已结束」的结算界面（真相揭示 / 迷失）。

    read() 返回:
        found   是否结算界面（命中 SETTLE_KEYS 里任意一条）
        keys    命中的关键词
        verdict 成败判决：'success' / 'fail' / None（认不出时给 None，**不猜**）
        value   「本局提交 / 带出价值」后面的数字（读得出时给 int，否则 None）—— 记账用
        texts   本次 OCR 的全部文本（诊断用）
        anchors {命中键: (cx, cy)} —— 该键的**文本框中心**（原图像素），用于按框点击

    ⚠️ **全屏 OCR，慢**（CPU 上约 1.7s/次）→ 调用方必须节流，别每帧查。
    ⚠️ 已实测：成功 2 式 + 失败 2 式（见上方注释）；结算界面若还有别的文案
       （被淘汰 / 掉线判负）→ 遇到了加进 SETTLE_KEYS / 判决表即可。
    """

    def __init__(self, ocr=None):
        self._ocr = ocr

    @property
    def ocr(self):
        if self._ocr is None:
            # 统一走 get_ocr：同参复用 + 免掉"CUDA 不可用"刷屏 + 吃到 rec_batch_num=6 的加速。
            # 这里用 OCR_FULLSCREEN 是**刻意**的：det 档与包内 yaml 完全相同（min/736），
            # 所以这些已标定 reader 的读数口径一个字都不变。
            self._ocr = get_ocr(OCR_FULLSCREEN)
        return self._ocr

    def read(self, img, raw=None):
        """`raw`（可选）= 已由 `Percept` 共享跑过的全屏 OCR 原始结果（`(box, txt, conf)` 列表）。

        ★ 2026-12-07 b30：单帧共享 OCR —— `raw is not None` 时**不再**调 `self.ocr(...)`
          （同一帧上 settle/submit/ui_mode 共用一次全屏 OCR，IVA CPU-ORT 下省 4~5×1.7s）。
          `raw is None` ⇒ 逐字节旧行为（自己跑一次 OCR）。
        """
        if raw is None:
            res, _ = self.ocr(np.ascontiguousarray(img))
        else:
            res = raw
        items = []
        for r in (res or []):
            box, txt = r[0], r[1]
            items.append({
                "text": txt,
                "conf": float(r[2]) if not isinstance(r[2], str) else float(r[2]),
                "cx": sum(p[0] for p in box) / 4.0,
                "cy": sum(p[1] for p in box) / 4.0,
            })
        blob = " ".join(it["text"] for it in items)
        keys = [k for k in SETTLE_KEYS if k in blob]
        # 每个命中键的**文本框中心**（原始像素）—— 供调用方按文字框点击，别硬编码落点。
        # ★ RapidOCR 返回的 box 已是**原图坐标**（det 只缩放中间张量，后处理缩回来了）；
        #   实证：core/lobby.py 的维修链就是拿 `it["cx"]/["cy"]` 直接 `inp.tap` 的，真机跑通。
        # ⚠️ 精确子串找不到时**退一步找含「点击」的框** —— 全屏 OCR 会把「点击继续」拆成
        #    两条（如「点击」+「继续」），那时子串匹配会全军覆没（已知会丢字/拆词）。
        def _anchor(key):
            for it in items:
                if key in it["text"]:
                    return (int(round(it["cx"])), int(round(it["cy"])))
            cands = [it for it in items if "点击" in it["text"]]
            if cands:
                hit = next((it for it in cands if "继续" in it["text"]), cands[0])
                return (int(round(hit["cx"])), int(round(hit["cy"])))
            return None

        anchors = {}
        for k in keys:
            a = _anchor(k)
            if a is not None:
                anchors[k] = a
        # 成败判决：**成功优先**（矛盾时偏向不误报失败，见上方注释）
        verdict = None
        if any(k in blob for k in SETTLE_VERDICT_SUCCESS):
            verdict = "success"
        elif any(k in blob for k in SETTLE_VERDICT_FAIL):
            verdict = "fail"
        # ★ 数值提取抽成 `extract_settle_value()`（可离线确定性回归）—— 见它的 docstring：
        #   同时认「标签与数字并成一条」（样式A 实测 `'本局提交·44200'`）与
        #   「分成两条」（样式B）两种形态。
        value = extract_settle_value(items)
        # ★★★ 2026-10-16：「获得新记忆」弹窗层（见 SETTLE_MEMORY_KEYS 的注释）。
        #   ⚠️ anchor 只认**「确认记录」按钮**的框（可点）；「获得新记忆」是标题
        #      （不可点，只用来**判存在**——OCR 拆词丢掉按钮文字时仍能认出这层）。
        #      按钮框没读到 ⇒ anchor=None，调用方用兜底坐标（弹窗按钮实测 (958,963)）。
        mem_anchor = None
        for it in items:
            if "确认记录" in it["text"]:
                mem_anchor = (int(round(it["cx"])), int(round(it["cy"])))
                break
        mem_popup = any(k in blob for k in SETTLE_MEMORY_KEYS)
        return {"found": bool(keys), "keys": keys, "verdict": verdict,
                "value": value, "texts": [it["text"] for it in items],
                "anchors": anchors,
                "memory_popup": mem_popup, "memory_anchor": mem_anchor}

    def is_settle(self, img):
        return self.read(img)["found"]


# ==================== OCR 引擎（统一构建：参数已实测标定 + 真实 provider 自检） =====
# ✅ 2026-09-27 CPU 实测。两个**互相独立**的加速杠杆，都靠"改参后重跑真帧、逐字比判定"定的：
#
# ① Det 的 `limit_type`：包内 yaml 是 `min` = 把**短边补到 736**（会放大！）。
#    面板 ROI 只有 530x270 → 得先放大 2.7 倍才进网络，**小 ROI 反而比全屏还慢**。
#    改用 `max`（只缩不放）后：面板 379ms → 172ms。
#    ⚠️ 全屏**必须**留 `min`：1080 短边 > 736 ⇒ 等价于不缩放。实测改 max/736 会缩到 736，
#       文本条数 27→22 / 25→24 / 23→18，且 `e08_submit_early.jpg` 上的**「一键提交」直接读没了**
#       （5/5 → 4/5）→ 这是真会漏判，不是"差不多"。
#
# ② Rec 的 `rec_batch_num`：yaml 里是 **32**，注释写"整屏约 30 块一次跑完，620ms→147ms"
#    —— 那是**在 GPU 上**量的。CPU 上大 batch 反而慢（一次 padded 大张量、线程利用率差）：
#        全屏 min/736（4 帧 mean-of-3）：32 → **6** 使 1588ms → 969ms（e08 2179→1217）
#        面板 max/736（171 张历史命中帧配对）：32 → **6** 使 172ms → 127ms/帧
#    ⚠️ `rec_batch_num` 可以当 kwarg 直传（yaml 键名就叫这个，不踩前缀剥离的坑）；
#       但 `rec_use_cuda` **不行** —— 见 `get_ocr()` 函数头第 2 条，那是包自身的 bug。
#
# ③ 精度复核（改完必须验，不能只看快）：
#    · 面板：171 张历史命中帧**同图配对**跑 旧/新 → **0 漏判、0 新误报**，13 帧文本有差异（都是
#      物品名/NMS 顺序层面的抖动，命中键不变）；另在 29 张标定帧上 max vs min 判定零分歧。
#    · 全屏：`min/736+bn6` 在两张提交帧上真阳性不变（5/5、4/5），9 张非提交帧误报 0。
#    · 瓶颈仍是 **rec 段（占 ~80%）**，det 只占 ~10% —— 所以 ② 的收益比 ① 更本质。
OCR_PANEL = dict(det_limit_type="max", det_limit_side_len=736, use_angle_cls=False,
                 rec_batch_num=6)
OCR_FULLSCREEN = dict(det_limit_type="min", det_limit_side_len=736, use_angle_cls=False,
                      rec_batch_num=6)

_OCR_CACHE = {}
_CUDA_PROBE = None      # CUDA 探针结果只算一次（探针本身要真建一次 session，几百 ms）
_DML_PROBE = None       # ★ 2026-12-07 b30：DirectML 探针（同 CUDA 口径，只算一次）
_CUDA_DLL_PRIMED = False   # CUDA 依赖 DLL 目录是否已前置进 PATH（见 _prime_cuda_dll_dirs）


def ocr_model_path(name=None):
    """rapidocr 自带模型的路径。★ 2026-10-01 修：默认名会**随包版本变**。

    rapidocr-onnxruntime 1.4.4 自带的是 **PP-OCRv4**（`ch_PP-OCRv4_det_infer.onnx`），
    而旧默认 `ch_PP-OCRv3_det_infer.onnx` **已不存在** —— 之前 `cuda_available()`
    一直返回 False 的真实原因是探针把**不存在的模型路径**喂给了 InferenceSession，
    抛 `NoSuchFile` 后被 `except: ok=False` 吞掉，**伪装成"CUDA 不可用"**。
    ⇒ 现在默认**自动探测包内实际存在的模型文件**；找不到才落回指定名。
    """
    import pathlib
    import rapidocr_onnxruntime as _r
    mdir = pathlib.Path(_r.__file__).parent / "models"
    if name is None:
        # 探测顺序：v4 det（1.4.4 实际自带）→ 任意 *_det_*.onnx → 旧默认名
        for cand in ("ch_PP-OCRv4_det_infer.onnx", "ch_PP-OCRv3_det_infer.onnx"):
            if (mdir / cand).is_file():
                return str(mdir / cand)
        hits = sorted(mdir.glob("*det*.onnx"))
        if hits:
            return str(hits[0])
        name = "ch_PP-OCRv3_det_infer.onnx"     # 都没有 → 用旧名让调用方拿到明确报错
    return str(mdir / name)


# ★ 2026-12-06（b17b）：**onnxruntime 的"CUDA 不可用"警告必须静音**。
#   真机启动日志（`logs/2026-12-06.jsonl` L1044，被引擎 stderr 抬成红色 error）：
#     UserWarning: Specified provider 'CUDAExecutionProvider' is not in available
#     provider names. Available providers: 'AzureExecutionProvider, CPUExecutionProvider'
#   本机装的是 **CPU 版 onnxruntime** ⇒ 这条是**预期内、零信息量**（我们靠
#   `cuda_available()` 的返回值判断，不靠日志）。旧过滤器只写了
#   "CUDAExecutionProvider is not avaiable"（还带拼写错误），**匹配不到这条新文案**
#   ⇒ 每次启动仍漏 1~2 行红字，和真错误混在一起。
#   ⇒ 统一成常量表，新增文案只加一行；`test_ocr_warn` 钉住"真实文案必须被匹配"。
_ORT_QUIET_PATTERNS = (
    r".*CUDAExecutionProvider is not avaiable.*",                    # 旧 RapidOCR 文案
    r".*Specified provider 'CUDAExecutionProvider'.*",               # ★ 2026-12-06 真机这条
    r".*Failed to create CUDAExecutionProvider.*",                   # 建 session 失败
)


@contextlib.contextmanager
def _quiet_ort():
    """临时把 onnxruntime 全局日志压到 FATAL，并忽略 RapidOCR 的「CUDA 不可用」RuntimeWarning。

    ⚠️ 这是**全局**副作用、非线程安全 —— 只在**已确认 CUDA 不可用**的地方用。
       那时的 "Failed to create CUDAExecutionProvider … cublasLt64_12.dll is missing"
       是**预期内**的、零信息量（我们靠函数返回值判断，不靠日志）。本机实测：
       一次引擎构建刷 4 行、探针再 2 行 → 每次启动约 10 行红字，在实战控制台里看着像出事了。
       调用点都在 `Assist.__init__` 里，早于后台 OCR 线程启动 → 无并发风险。

    另：本版本 `set_default_logger_severity()` **返回 None**（不回旧值，实测），
    所以恢复只能回落到 ORT 默认的 2（WARNING）。
    """
    prev = None
    ort = None
    try:
        import onnxruntime as ort                     # noqa: F811
        prev = ort.set_default_logger_severity(4)
    except Exception:
        ort = None
    try:
        with warnings.catch_warnings():
            for _pat in _ORT_QUIET_PATTERNS:
                warnings.filterwarnings("ignore", message=_pat)
            yield
    finally:
        if ort is not None:
            try:
                ort.set_default_logger_severity(prev if isinstance(prev, int) else 2)
            except Exception:
                pass


def _prime_cuda_dll_dirs():
    """把 CUDA 12 依赖 DLL 的目录**前置进 PATH**（只在首次 OCR 构建前做一次）。

    ★★ 为什么必须有这一步（2026-10-01 真机定位，用户问"为什么 CPU 飙 90%"引出）：
        换上 `onnxruntime-gpu` 后 provider 列表里**有** `CUDAExecutionProvider`，
        但建 session 时仍报 `LoadLibrary failed with error 126` —— **error 126 =
        依赖 DLL 找不到**。`onnxruntime_providers_cuda.dll` 要的
        `cudart64_12.dll / cublasLt64_12.dll / cudnn64_9.dll` **全都在
        `site-packages/torch/lib/`（torch-cu128 自带）**，但那个目录**不在 Windows
        的 DLL 搜索路径里**（torch 自己能用是因为它启动时自己注册，onnxruntime 不会）。
        ⚠️ 实测 `os.add_dll_directory()` **不够**（内部 LoadLibrary 走默认搜索序），
           必须**改 `PATH` 环境变量**且在 `import onnxruntime` **之前**。
    """
    global _CUDA_DLL_PRIMED
    if _CUDA_DLL_PRIMED:
        return
    _CUDA_DLL_PRIMED = True
    if sys.platform != "win32":
        return
    # 用解释器自己的 site-packages 推导（不依赖当前工作目录）
    cands = [os.path.join(sys.prefix, "Lib", "site-packages", "torch", "lib"),
             os.path.join(sys.prefix, "Lib", "site-packages", "ctranslate2"),
             os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "cublas", "bin"),
             os.path.join(sys.prefix, "Lib", "site-packages", "nvidia", "cudnn", "bin"),
             os.path.join(sys.prefix, "Lib", "site-packages", "onnxruntime", "capi")]
    for p in cands:
        if p and os.path.isdir(p):
            os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(p)          # 双保险，两者都做
            except Exception:
                pass


def cuda_available(model_path=None, force=False, log=None):
    """CUDA 到底**能不能用**？必须实建一次 session 才知道。结果缓存（探针有成本）。

    ⚠️ `ort.get_available_providers()` 里出现 'CUDAExecutionProvider' **不代表可用** ——
       那只表示"这个 wheel 把 provider 编进来了"。缺 cublasLt64_12.dll / cudnn64_9.dll
       时建 session 会失败并**静默退回 CPU**。
       （★ 2026-10-01 状态更新：本机原是"CUDA 13.2 vs onnxruntime 要 12"的不匹配；
         现在缺的只是 **PATH 里的依赖 DLL** —— 已由 `_prime_cuda_dll_dirs()` 解决，
         torch/lib 里的 `*_12.dll` 齐全。所以本函数现在应返回 True。）
    """
    global _CUDA_PROBE
    if model_path is None and not force and _CUDA_PROBE is not None:
        return _CUDA_PROBE
    _prime_cuda_dll_dirs()      # ★ 探针往往是进程里第一个碰 onnxruntime 的地方
    try:
        import onnxruntime as ort
    except Exception:
        return False
    # ★ 2026-12-06（b17b）：**快速否定**——这个 wheel 根本没编进 CUDA provider 时，
    #   建 session 只会在 stderr 刷一行
    #   "Specified provider 'CUDAExecutionProvider' is not in available provider names"。
    #   本机就是 CPU 版 onnxruntime ⇒ 直接判 False（探针缓存），零噪音、少建一次 session。
    try:
        if "CUDAExecutionProvider" not in ort.get_available_providers():
            if model_path is None:
                _CUDA_PROBE = False
            return False
    except Exception:
        pass
    ok = False
    with _quiet_ort():
        try:
            s = ort.InferenceSession(model_path or ocr_model_path(), ort.SessionOptions(),
                                     providers=["CUDAExecutionProvider"])
            ok = "CUDAExecutionProvider" in s.get_providers()
        except Exception as e:                       # noqa: BLE001
            ok = False
            # ★ 2026-10-01：失败**必须归因**。之前这里把 `NoSuchFile`（模型路径不存在）
            #   也吞成 False，伪装成"CUDA 不可用"，白白卡住 GPU 灰度好几天。
            if log:
                log(f"[ocr] CUDA 探针失败：{type(e).__name__}: {str(e)[:160]}")
    if model_path is None:
        _CUDA_PROBE = ok
    return ok


def ocr_providers(ocr):
    """读回 RapidOCR 各子模块**实际**跑在哪个 provider 上（不猜；读不到就不列这一项）。

    ★ 2026-12-07 b30：属性路径要兼容**两代** RapidOCR（旧结论只覆盖了上一代）：
        · 旧版：Det `ocr.text_detector.infer.session` /
          Rec `ocr.text_recognizer.session.session` / Cls `ocr.text_classifier`
        · rapidocr 1.4.4（`onnxruntime-directml` 版本实测）：`ocr.text_det` /
          `ocr.text_rec` / `ocr.text_cls` —— 旧代码只找 `text_detector/...`，
          在 1.4.4 上一个都读不到 ⇒ 日志永远不报 provider（"静默失明"）。
    逐项读 `node.get_providers()` → 报 "CUDA" / "DML" / "CPU"（DML 是 b30 新增后端）。
    """
    out = {}
    for tag, attrs in (("det", ("text_detector", "text_det")),
                       ("rec", ("text_recognizer", "text_rec")),
                       ("cls", ("text_classifier", "text_cls"))):
        node = None
        for attr in attrs:
            obj = getattr(ocr, attr, None)
            if obj is None:
                continue
            node = obj
            for _ in range(3):                    # 往下剥一到两层包装
                if node is None or hasattr(node, "get_providers"):
                    break
                node = getattr(node, "session", None) or getattr(node, "infer", None)
            if node is not None and hasattr(node, "get_providers"):
                break
        if node is not None and hasattr(node, "get_providers"):
            try:
                provs = list(node.get_providers())
            except Exception:                     # noqa: BLE001
                continue
            if "CUDAExecutionProvider" in provs:
                out[tag] = "CUDA"
            elif "DmlExecutionProvider" in provs:
                out[tag] = "DML"
            else:
                out[tag] = "CPU"
    return out


def dml_available(model_path=None, force=False, log=None):
    """DirectML（`DmlExecutionProvider`）到底**能不能用**？同 CUDA 口径：实建 session 才知道。

    ★ 2026-12-07 b30：`onnxruntime-directml` 在 Windows 上不依赖 CUDA/cuDNN DLL，
      是 CPU 之外的第二条 GPU 路径（IVA 引擎已切到该 wheel，IDV-auto 同源共享代码）。
      与 `cuda_available()` 完全同构：
        ① 快速否定：`ort.get_available_providers()` 里没有 DmlExecutionProvider ⇒
           直接判 False（缓存，零 session、零警告）；
        ② 否则 `_quiet_ort()` 里真建一次 `InferenceSession(..., providers=["DmlExecutionProvider"])`
           并核验 `s.get_providers()`（wheel 编进了名字 ≠ 真能建会话）。
      缓存与 `cuda_available()` 一致：`model_path=None` 时才写 `_DML_PROBE`。
    """
    global _DML_PROBE
    if model_path is None and not force and _DML_PROBE is not None:
        return _DML_PROBE
    _prime_cuda_dll_dirs()      # 与 CUDA 探针同口径（DML wheel 也不碰 CUDA，纯无害）
    try:
        import onnxruntime as ort
    except Exception:
        return False
    try:
        if "DmlExecutionProvider" not in ort.get_available_providers():
            if model_path is None:
                _DML_PROBE = False
            return False
    except Exception:
        pass
    ok = False
    with _quiet_ort():
        try:
            s = ort.InferenceSession(model_path or ocr_model_path(), ort.SessionOptions(),
                                     providers=["DmlExecutionProvider"])
            ok = "DmlExecutionProvider" in s.get_providers()
        except Exception as e:                       # noqa: BLE001
            ok = False
            if log:
                log(f"[ocr] DML 探针失败：{type(e).__name__}: {str(e)[:160]}")
    if model_path is None:
        _DML_PROBE = ok
    return ok


def gpu_provider_available(log=None):
    """按 `config.OCR_GPU_PROVIDER` 返回实际可用的 GPU provider：`"cuda"` / `"dml"` / `None`。

    ★ 2026-12-07 b30（D006 可回退）：
        "cpu"  → 恒 None（纯 CPU）
        "cuda" → CUDA 可用才 "cuda"，否则 None
        "dml"  → DML 可用才 "dml"，否则 None
        "auto" → CUDA 优先，其次 DML，都不可用 → None
      探测结果由 `cuda_available()` / `dml_available()` 各自缓存，这里不额外建 session。
    """
    try:
        import config as _cfg
        choice = str(getattr(_cfg, "OCR_GPU_PROVIDER", "auto") or "auto").strip().lower()
    except Exception:                                # noqa: BLE001
        choice = "auto"
    if choice == "cpu":
        return None
    if choice == "cuda":
        return "cuda" if cuda_available(log=log) else None
    if choice == "dml":
        return "dml" if dml_available(log=log) else None
    if cuda_available(log=log):
        return "cuda"
    return "dml" if dml_available(log=log) else None


def get_ocr(tuning, use_gpu=None, log=None):
    """按 `tuning` 构建/复用 RapidOCR（同参复用，避免重复加载模型）。

    ★ `use_gpu` 的默认值（2026-10-01 改）：`None` = **读 `config.OCR_USE_GPU`**。
      为什么改：这个开关原来默认硬 `False`，而**状态机主链路的 6 处调用点全都没传
      `use_gpu`**（`tasks/states.py:732` 等）⇒ `config.OCR_USE_GPU=True` 形同虚设。
      现在默认跟随 config；显式传 `False` 仍可强制 CPU（回退口子保留）。
      ⚠️ 循环导入注意：config 里 import 本模块吗？—— **不**（config 是纯常量），
        所以这里延迟 import 是安全的。

    关于 GPU —— 三条实测事实（2026-09-27；★ 2026-10-01 已随环境更新，见下）：
    1. 包内 `config.yaml` 默认 `use_cuda: true`，且 `onnxruntime.get_device() == 'GPU'`
       ⇒ **不显式关就会自己去试 CUDA**。缺依赖 DLL → 每次都刷一堆失败报错。
    2. 想真正"关掉"是关不干净的：`update_det_params` 会剥 `det_` 前缀（`det_use_cuda` 有效），
       但 `update_rec_params` 的白名单**只有** `rec_model_path` ⇒ **`rec_use_cuda` 是无效参数**
       （原样塞进 config，`Rec.use_cuda` 仍是 yaml 的 true）；`cls_use_cuda` 还额外要求
       `cls_model_path`，否则 `KeyError('model_path')`。**这是包自身的锅**，不是我们写错。
       （★ 2026-10-01 更新：rapidocr-onnxruntime 1.4.4 的白名单**已含**
         `det_use_cuda / cls_use_cuda / rec_use_cuda` —— 旧结论已过时，这次三个都生效了。）
    3. 所以本函数的立场是：**不假装**。请求 GPU 时先 `cuda_available()` 实测；
       构建完再 `ocr_providers()` **读回真实 provider** 写日志 —— 日志说事实，不说愿望。

    ★★ 2026-10-01（用户问"为什么 CPU 飙 90%"引出）：真正缺的一环是 **CUDA 依赖 DLL 的
       搜索路径**。`onnxruntime_providers_cuda.dll` 加载时要找的
       `cudart64_12/cublasLt64_12/cudnn64_9` 全在 `site-packages/torch/lib/`
       （torch-cu128 自带），但**不在 Windows DLL 搜索路径** ⇒ `LoadLibrary error 126`
       ⇒ 静默退回 CPU。修法 = `import onnxruntime` **之前**把目录前置进 `PATH`
       （`os.add_dll_directory` 实测**不够**，内部 `LoadLibrary` 走默认搜索序）。
       见 `_prime_cuda_dll_dirs()`。实测（全屏 OCR）：CPU 档 1326ms / CPU 时间 **9266ms**；
       GPU 档 463ms / CPU 时间 **453ms** ⇒ CPU 占用降到 1/20。
    """
    tkey = tuple(sorted(tuning.items()))
    if use_gpu is None:                       # ★ 默认跟随 config（灰度总闸）
        import config as _cfg
        use_gpu = bool(getattr(_cfg, "OCR_USE_GPU", False))
    _prime_cuda_dll_dirs()          # ★ 必须在任何 onnxruntime import/session 之前
    # ★ 2026-12-07 b30（D006 可回退）：按 `config.OCR_GPU_PROVIDER` 实测选择后端：
    #   "auto" = CUDA 优先 → DirectML 兜底 → CPU；prov=None 即 CPU。
    #   旧行为（CUDA 不可用 ⇒ CPU）等价于 prov=None 分支，逐字节不变。
    prov = gpu_provider_available(log=log) if use_gpu else None
    key = (tkey, prov or "cpu")    # ★ 用**生效后**的 provider 当 key：同参同后端复用引擎
    if key in _OCR_CACHE:
        return _OCR_CACHE[key]
    from rapidocr_onnxruntime import RapidOCR
    kw = dict(tuning)
    # ⚠️ UpdateParameters 的坑：只要传了任一 det_*/rec_*，它内部就会读
    #    det_dict['model_path'] → 必须同时给 *_model_path，否则直接 KeyError。
    kw["det_model_path"] = None
    kw["rec_model_path"] = None
    if prov == "cuda":
        kw.update(det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True)
    elif prov == "dml":
        # rapidocr-onnxruntime 1.4.4 的 UpdateParameters 白名单同时接受
        # det_use_dml / cls_use_dml / rec_use_dml（与 *_use_cuda 同构，b30 实测）。
        kw.update(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
    # 已确认 GPU 不可用（prov=None）→ 构建过程必然刷"provider 不可用"警告，静音掉；
    # 反之（我们就是要 CUDA/DML）**不静音** —— 那时任何报错都得看见。
    scope = contextlib.nullcontext() if prov is not None else _quiet_ort()
    with scope:
        ocr = RapidOCR(**kw)
    if log:
        label = {"cuda": "GPU/CUDA", "dml": "GPU/DML"}.get(prov or "", "CPU")
        log(f"[ocr] 构建 {label} 档 → 实际 provider {ocr_providers(ocr)}"
            f"｜tuning {dict(tuning)}"
            + ("｜⚠️ 请求了 GPU 但 CUDA/DML 均不可用（缺 CUDA 12 / cuDNN 9 的 DLL 或"
               " DirectML）→ 退回 CPU"
               if use_gpu and prov is None else ""))
    _OCR_CACHE[key] = ocr
    return ocr


# ==================== 提交界面（回到等待大厅后「一键提交」） ====================
# ✅ 2026-09-27 实测（P0 录像 shots/p0_run1 拆帧，样本归档 pngshots/p0_evac/）：
#    用户实操一局**成功撤离**：走到发光出口门 → 回到等待大厅 → 打开提交清单，画面为：
#      左上「达标探索进度」｜左栏「可提交辞章 0/6」/「可带出辞章 6/6」｜「公共辞章 0/12」
#      ｜中列「合计金额」｜右列物品列表（缪斯的秘密 10000 / 单筒望远镜 10000 / …）
#      ｜右下角 **「一键提交」**
#    → 判据用**文字**：命中 SUBMIT_KEYS 任一即为真（比像素/模板抗 UI 皮肤变化）。
#    ⚠️ 前置流程（用户确认，D027）：**必须先回到等待大厅**，局内交不了。
#    ⚠️ 之后**按 `L`「揭示真相」**才进结算 —— 即 `提交界面 →（按L）→ Settle`。
#    ⚠️ 样本量薄（3 帧，全部来自同一局）；换活动/换皮肤可能变 → 遇到再扩。
SUBMIT_KEYS = ("可提交辞章", "可带出辞章", "公共辞章", "一键提交", "达标探索进度")

# --- 「可带出辞章 N/M」= **本人已带出件数**（提交成功的**正面锚**）---
# ✅ 2026-09-29 实测（同局前后两帧）：
#      e08（未提交）`可带出辞章 0/6` + `合计金额 :0`   → 手上 0 件
#      e09（已提交）`可带出辞章 6/6` + `合计金额 ：37700` → 6 件全进"可带出"栏
#   ⇒ N 由 0 变 6 就是"**提交真的生效了**"的直接证据。
# ⚠️ 两帧里 `可带出辞章0/6` / `可带出辞章6/6` 都是**一个 OCR 框**（没被拆开），
#    但别赌这个 —— 正则写成"标签与数字之间允许 ≤4 个非数字字符"，
#    并**在拼成一整串的 blob 上搜**（拆开也能接上）。铁律 #21。
CARRY_RE = re.compile(r"可带出辞章\D{0,4}(\d{1,3})\s*/\s*(\d{1,3})")


def parse_carry(texts):
    """从提交清单的全屏 OCR 文本里抠「可带出辞章 N/M」→ `(N, M)`。

    N = **本人已带出/已提交进"可带出"栏的件数**（不是队伍量，也不是价值）。
    读不到返回 `(None, None)` —— **绝不当 0**（读不到 ≠ 没有；当 0 会把
    "OCR 丢字"误判成"没提交"，方向虽然保守，但会让调用方永远等下去）。
    """
    blob = "".join(t.replace(" ", "") for t in (texts or []))
    m = CARRY_RE.search(blob)
    if not m:
        return (None, None)
    return (int(m.group(1)), int(m.group(2)))


class SubmitReader:
    """认出「回到等待大厅后的提交清单」界面（`SUBMIT_KEYS` 命中任一即为真）。

    read() 返回:
        found  是否提交界面
        keys   命中的关键词
        texts  本次 OCR 的全部文本（诊断用）
        carry  `parse_carry(texts)` 的结果 `(已带出件数, 总件数)`（读不到 = (None, None)）

    ⚠️ **全屏 OCR，慢**（CPU 上约 **0.8~1.2s/次**：`OCR_FULLSCREEN` = min/736 + 关角度分类 +
        `rec_batch_num=6`；改 bn 之前 ~1.6s）→ 调用方必须节流，别每帧查。
        ⚠️ 该值是 GPU provider 上量的；本机已退化成 CPU-only（见工程笔记），实测约 2 倍。
    ⚠️ 样本 3 帧（`pngshots/p0_evac/e08_submit_early.jpg` / `e09_submit_ready.jpg` + 一帧早期）。
    """

    def __init__(self, ocr=None, use_gpu=None, log=None):
        self._ocr = ocr
        # ★ 2026-12-07 b30：默认 None = 跟随 `config.OCR_USE_GPU`（本机 GPU 档复用同一引擎）；
        #   显式 False 仍强制 CPU（D006 回退口子保留）。
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_FULLSCREEN, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def read(self, img, raw=None):
        # ★ 2026-12-07 b30：`raw` = `Percept` 已共享跑过的全屏 OCR 结果（不重复跑 OCR）。
        if raw is None:
            res, _ = self.ocr(np.ascontiguousarray(img))
        else:
            res = raw
        texts = [r[1] for r in (res or [])]
        blob = " ".join(texts)
        keys = [k for k in SUBMIT_KEYS if k in blob]
        return {"found": bool(keys), "keys": keys, "texts": texts,
                "carry": parse_carry(texts)}

    def is_submit(self, img):
        return self.read(img)["found"]


# --- 「一键提交」按钮（提交清单界面**右下角**）---
# ✅ 2026-09-29 实测标定（正 `pngshots/p0_evac/e08_submit_early.jpg` 未提交 /
#    负 `pngshots/p0_evac/e09_submit_ready.jpg` 已提交，**同一局**）：
#    未提交帧：OCR 文字框 box=(1574,939,1725,986) → 中心 **(1650,963)**；
#              `OCR_FULLSCREEN` 与 `OCR_PANEL` 两条路读数**完全一致**（同图对照，抖 ±1.5px）。
#    已提交帧：该条**整条消失** —— 6 件物品挪进左栏「可带出辞章 6/6」、
#              「总价值：」由 37700 变 **0**。这正是我们要的存在性信号。
#   ⇒ 判据 = **窄带 OCR 命中「一键」/「提交」**（铁律 #17 模糊多键；
#      文字比模板抗 UI 皮肤变化 —— 同 `SUBMIT_KEYS` 的取舍）。
# ★★ 边界**扫过空档**（铁律 #20，工具 `.probe_submit_band.py`，40 个候选、逐档同图对照）：
#      x0 ≥ 1574 → 读成「**键**提交」（「一」被裁掉）—— **静默失败、无报错**；
#      x1 = 1700 → 读成「一键提**牙**」（「交」被裁掉）；
#      y0 = 960 → **整条读不出**（把字全裁了）。
#    ⇒ 取 `x0=1500 / x1=1780 / y0=900 / y1=1020`（四边余量 34~58px）→ 40/40 双绿。
# ⚠️ 窄带上沿**必须 ≤ 900**、且**绝不能**做成"右半屏"：面板右上 y≈218 有
#    「**可提交辞章**」标题（含「提交」二字）→ 整个右半屏拿去匹配会**假阳性**
#    （`.probe_submit_btn.py` 当场踩到：`可提交辞章 c=(1633,218)` 被误标成按钮）。
# ⚠️ **别改成全屏 `OCR_PANEL`**：本文档上面第 ① 条实测记过 —— max/736 会把这张图上的
#    「一键提交」**直接读没**（命中 5/5 → 4/5）。窄带是"小 ROI 被放大"，反而是对的。
# ⚠️ 样本薄（2 帧、同一局、同一活动）→ 换活动/换皮肤可能移位；遇到新样本再扩边界。
# ⚠️⚠️ **键的语义是「全部命中」（AND），不是「任一命中」（OR）** —— 这里踩过一次：
#   第一版写成"命中 `一键`/`提交` 任一即为真"，全量扫 9584 帧抓到**两类真·假阳性**
#   （`.probe_submit_fp.py`，4713 张过预筛、129 张命中）：
#     · `shots/p0_run1/b_00099.jpg` → **`一键放入`**（背包/仓库界面右下角的紫按钮）
#     · `shots/newbie1/f_00001..` → **`提交任务`**（**等待大厅**右下角的蓝按钮）
#   两个都是**右下角固定按钮** —— 跟「一键提交」同一块地皮，光靠 band 分不开。
#   ⇒ 改 AND：`一键放入` 只有「一键」、`提交任务` 只有「提交」、真按钮**两者都有**。
#   ⚠️ 别图省事退回 OR，也别把键拼成整串 `一键提交`（铁律 #17：OCR 会掉字，
#      整串匹配一掉就全丢）。两个 2 字键各留一次容错机会，是这里的最优折中。
SUBMIT_BTN_BAND = (1500, 900, 1780, 1020)
SUBMIT_BTN_KEYS = ("一键", "提交")


class SubmitButtonReader:
    """检测提交清单界面的「一键提交」按钮**在不在**，在则给出文字框中心。

    为什么要有它：D008 —— **不盲点**。已提交之后按钮就消失了（`e09` 实测），
    此时再点就是点空气。与 `MapPanelReader` 同一套契约：
    **先问它在不在，在才点；不在 → 连坐标都拿不到**。

    ★ 判据 = 窄带 OCR 的文本里 **`SUBMIT_BTN_KEYS` 全部出现**（AND，见上方注释）。
      命中后 `click` = **所有命中框的并集中心**（单框时就是框中心；
      若 OCR 把 4 字切成 2 个框，并集中心仍落在按钮上）。

    read() 返回:
        found  是否存在
        click  命中文字框（并集）中心（全图坐标，**int**）；found=False 时为 **None**
               （**调用方在接口层面就拿不到坐标去点** —— 想盲点也点不了）
        text   命中框文本拼起来（诊断用）
        texts  本次窄带 OCR 的全部文本（诊断用）
        box    命中文字框并集 (x0,y0,x1,y1)（全图坐标，诊断用）
        miss   **没命中的键**（诊断用：一眼看出是"按键错了"还是"压根没字"）

    ⚠️ OCR 走 `OCR_PANEL`（窄 ROI 用 max/736 是"放大"，~127ms/次）。
       ⚠️ 该值是 GPU provider 上量的；本机 `onnxruntime` 已退化成 CPU-only
       （见工程笔记），实测约 **2 倍**。调用方仍应节流。
    """

    def __init__(self, band=None, keys=None, ocr=None, use_gpu=None, log=None):
        self.band = tuple(band or SUBMIT_BTN_BAND)
        self.keys = tuple(keys or SUBMIT_BTN_KEYS)
        self._ocr = ocr
        # ★ 2026-12-07 b30：默认 None = 跟随 `config.OCR_USE_GPU`；显式 False 仍强制 CPU。
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def read(self, img):
        x0, y0, x1, y1 = self.band
        crop = np.ascontiguousarray(img[y0:y1, x0:x1])
        res, _ = self.ocr(crop)
        texts = [r[1] for r in (res or [])]
        blob = "".join(t.replace(" ", "") for t in texts)
        miss = [k for k in self.keys if k not in blob]
        if miss:
            return {"found": False, "click": None, "text": None, "texts": texts,
                    "box": None, "miss": miss}
        boxes, hit_texts = [], []
        for r in (res or []):
            t = r[1].replace(" ", "")
            if any(k in t for k in self.keys):
                boxes.append(r[0])
                hit_texts.append(t)
        bx0 = min(min(pt[0] for pt in b) for b in boxes) + x0
        by0 = min(min(pt[1] for pt in b) for b in boxes) + y0
        bx1 = max(max(pt[0] for pt in b) for b in boxes) + x0
        by1 = max(max(pt[1] for pt in b) for b in boxes) + y0
        click = (int(round((bx0 + bx1) / 2.0)), int(round((by0 + by1) / 2.0)))
        return {"found": True, "click": click, "text": "".join(hit_texts),
                "texts": texts, "box": (bx0, by0, bx1, by1), "miss": []}

    def button_present(self, img):
        return self.read(img)["found"]


# ==================== 可拾取面板（物品拾取判据） ====================
# ✅ 2026-09-27 实测标定（会话#2 的 132605_047 / 132432_015 / 132535_046 / 132616_048
#    ＋ run4 的 13 帧，共 17 张真面板）。几何**跨批次完全一致**：
#      标题     '可拾取'    [1136,260 - 1235,298]
#      关闭提示 'ESC'       [1498,262 - 1547,293]
#      物品名   如'金汤勺'   [1245,342 - 1329,373]
#      价值     '8000'      [1274,382 - 1337,408]
#      拾取全部 'H拾取全部'  [1402,454 - 1567,494]
#    → 判据：**面板 ROI 内 OCR 命中 '可拾取' 或 '拾取全部'**。
#    ⚠️ 为什么不用廉价结构特征（ROI 内白像素占比）：实测**完全分不开** ——
#       真面板白占比 min=0.000、负样本 max=0.649，全域重叠；只能上 OCR。
#    ⚠️ 试过就记下：`*_before_keyF.jpg` 这类**文件名不可当正样本标签** ——
#       26 张里只有 4 张真有面板，其余多是另一个面板（ROI 里读到 `['取消','ESC']`）。
#       曾被脏标签误导过一次，别再犯。
#    ⚠️ 精度：381 张负样本误报 0（那 13 张"疑似 FP"人工核对**全是真面板**）。
#    ⚠️ 注意 '拾取列表'（f_00284~287）是**另一个** UI，两个 key 都不命中它，不冲突。
PICKUP_PANEL = dict(
    roi=(1090, 240, 1620, 510),              # 整块面板（标题 + 物品行 + 拾取全部条）
    keys=("可拾取", "拾取全部"),
)
# ★ 2026-12-07 b30 P0-1：「拾取列表」**折叠态**表头关键字。
#   第 2 箱（journal_20261207_001354.log L806-833）6.5s 早按 ESC 把刚弹出的拾取面板
#   折叠成 `拾取列表H`（实拍 shots/run4/f_00284..287）。它**不是**可拾取面板
#   （`PICKUP_PANEL["keys"]` 两个 key 都不命中它，found 必须保持 False），
#   只作为"按 H 可展开"的独立信号 → `PickupReader.read()["folded"]`。
PICKUP_FOLDED_KEYS = ("拾取列表",)
PICKUP_CANCEL_ESC_KEYS = ("取消", "ESC")


def pickup_has_cancel_esc(res):
    """判定 PickupReader.read() 结果是否为「取消 ESC」交互激活态（且无拾取列表）。"""
    if not isinstance(res, dict) or res.get("found"):
        return False
    texts = res.get("texts") or ()
    if not texts:
        return False
    joined = " ".join(str(t) for t in texts)
    return ("取消" in joined) and ("ESC" in joined.upper())


# ==================== 背包满（特殊区域解锁流程 02） ====================
# ★ 2026-10-05 用户流程 02：「识别到背包已满的情况」⇒ 才走丢弃分支（03）。
#   提示文本（`tools/scan_fulltext_probe.py` 的 `PICKUP_KEYS` 里已见过）：
#     「背包已满」/「背包内道具数量已达上限」
#   ⚠️ **不盲点**（D008）：必须**识别到**才动手丢弃，别"假设背包满了"就丢东西。
BAG_FULL_PANEL = dict(
    roi=(430, 150, 1490, 560),               # 屏幕中上（「背包已满」大字提示区）
    keys=("背包已满", "背包内道具数量已达上限"),
)


class PickupReader:
    """读右上角「可拾取」面板 —— **局内物品/交互提示**的信号。

    命中 = "站在可拾取物前、面板已弹出"，此时按 `F`（拾取当前项）或
    `H`（拾取全部）才有效。→ 这是 `IDV_KEYS["loot_one"] / ["loot_all"]` 的触发判据。

    read() 返回:
        found  面板是否在
        keys   命中的关键词
        texts  本次 OCR 的全部文本（诊断用）
        folded ★ 2026-12-07 b30：是否读到**折叠态**「拾取列表」表头（`PICKUP_FOLDED_KEYS`）。
               folded=True 时 found 必为 False（两者 key 不重叠）；只有 `Loot` 用它按 H 展开。

    ⚠️ OCR 在 CPU 上 **~127ms/次**（2026-09-27 标定：`OCR_PANEL` = max/736 + 关角度分类 +
        `rec_batch_num=6`；比包内默认的 379ms 快 3 倍。171 张历史命中帧**同图配对**验证：
        0 漏判 / 0 新误报）→ **调用方仍应节流**，别每帧查。
        另见 `get_ocr()` 的注释：瓶颈在 rec 段（占 ~80%），而 yaml 的 `rec_batch_num=32` 是 GPU 值。
    """

    def __init__(self, cfg=None, ocr=None, use_gpu=None, log=None):
        self.cfg = dict(cfg or PICKUP_PANEL)
        self._ocr = ocr
        # ★ 2026-12-07 b30：默认 None = 跟随 `config.OCR_USE_GPU`（与 get_ocr 同口径）；
        #   显式 False 仍可强制 CPU（D006 回退口子保留）。
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def read(self, img):
        x1, y1, x2, y2 = self.cfg["roi"]
        sub = img[y1:y2, x1:x2]
        if sub.size == 0:
            return {"found": False, "keys": [], "texts": [], "folded": False}
        res, _ = self.ocr(np.ascontiguousarray(sub))
        texts = [r[1] for r in (res or [])]
        keys = [k for k in self.cfg["keys"] if any(k in t for t in texts)]
        folded = bool(any(k in t for k in PICKUP_FOLDED_KEYS for t in texts))
        return {"found": bool(keys), "keys": keys, "texts": texts, "folded": folded}

    def read_cancel_esc(self, img):
        """只读检测右上交互提示是否处于「取消 ESC」激活态（且无拾取列表）。"""
        return pickup_has_cancel_esc(self.read(img))

    def is_open(self, img):
        return self.read(img)["found"]


# ==================== 界面模式识别（大厅 / 准备阶段 / 局内） ====================
# ✅ 2026-09-27 实测（用户给的三张 1920x1080 截图，已归档 pngshots/lobby/）：
#    大厅    lobby_a —— **开始推演** ｜ 商城/背包/智者/时装 ｜ 档案/好友/辑录/段位/排行/设置
#    准备    lobby_b —— **准备倒计时15s** ｜ **进入准备阶段，请在倒计时结束前购买装备**
#                       ｜ 探索目标 0/15000 ｜ 购买道具(V) ｜ 切换职业(B) ｜ 封绒柜 ｜ 修谜箱
#    大门开  lobby_c —— **倒计时11:58** ｜ 探索目标 0/15000 ｜ 封绒柜 ｜ 修谜箱
#
#    ⚠️ 注意「探索目标」和「揭示真相」在**准备阶段就已经出现**了，
#       所以判 in_raid **不能只靠它们** —— 判决顺序必须是 lobby → prepare → in_raid。
#    ⚠️ 也别指望"底部 HUD 亮度"来分：实测大厅 1276、准备 376、局内 619~958 —— 全都很亮。
MODE_KEYS = dict(
    lobby=("开始推演",),
    prepare=("准备倒计时", "进入准备阶段"),
    in_raid=("探索目标", "揭示真相"),
)


class BagFullReader(PickupReader):
    """检测**背包满**（特殊区域解锁流程 02）：OCR 命中「背包已满」/「背包内道具数量已达上限」。

    继承 `PickupReader` 的 OCR 骨架，只换 ROI（`BAG_FULL_PANEL`）+ 词表。
    命中 = 背包已满 ⇒ 调用方走**丢弃分支**（流程 03：按 TAB 找辞章最低价值 → 长按拖出）。
    ⚠️ **不盲点**（D008）：必须**识别到**才动手丢弃。
    """

    def __init__(self, cfg=None, ocr=None, use_gpu=None, log=None):
        super().__init__(cfg=cfg or BAG_FULL_PANEL, ocr=ocr,
                         use_gpu=use_gpu, log=log)


class UiModeReader:
    """认出当前界面是 **大厅 / 准备阶段 / 局内** —— 状态机"我在哪"的真判据。

    为什么需要它：`tasks/states.py::in_match()` 之前只能靠"有没有局内特征"投票**猜**，
    而大厅从来没有样本。有了这三张，`Prepare` 终于能"看"而不是"猜"。

    read() 返回:
        mode   'lobby' | 'prepare' | 'in_raid' | 'unknown'
        hit    每个模式命中的关键词
        texts  本次 OCR 的全部文本（诊断用）

    ⚠️ 全屏 OCR，慢（约 1.7s）→ **调用方必须节流**，别每帧查。
    ⚠️ 只测过三张样本。界面迭代后要补样本重标。
    ⚠️ `lobby_c`（大门开启）也会被判成 `in_raid` —— 这**是对的**：那时人已经能走了。
    """

    def __init__(self, ocr=None):
        self._ocr = ocr

    @property
    def ocr(self):
        if self._ocr is None:
            # 统一走 get_ocr：同参复用 + 免掉"CUDA 不可用"刷屏 + 吃到 rec_batch_num=6 的加速。
            # 这里用 OCR_FULLSCREEN 是**刻意**的：det 档与包内 yaml 完全相同（min/736），
            # 所以这些已标定 reader 的读数口径一个字都不变。
            self._ocr = get_ocr(OCR_FULLSCREEN)
        return self._ocr

    def read(self, img, raw=None):
        # ★ 2026-12-07 b30：`raw` = `Percept` 已共享跑过的全屏 OCR 结果（不重复跑 OCR）。
        if raw is None:
            res, _ = self.ocr(np.ascontiguousarray(img))
        else:
            res = raw
        texts = [r[1] for r in (res or [])]
        blob = " ".join(texts)
        hit = {m: [k for k in ks if k in blob] for m, ks in MODE_KEYS.items()}
        if hit["lobby"]:
            mode = "lobby"
        elif hit["prepare"]:
            mode = "prepare"
        elif hit["in_raid"]:
            mode = "in_raid"
        else:
            mode = "unknown"
        return {"mode": mode, "hit": hit, "texts": texts}


# ==================== 游戏设置页误触识别（220447） ====================
# 220447 真机复盘：Explore 中偶发误开游戏设置页（右下「退出战斗 / 退出游戏 / 脱离卡点」），
# 角色被锁在设置页里空转。这里只做**识别**（双锚才算），补按 ESC 由状态机执行 —— 不点任何按钮。
# ROI 按 1920×1080 基准；对其它分辨率等比缩放并 clamp。
SETTINGS_PAGE_ROI = (1020, 830, 1840, 970)
SETTINGS_PAGE_REF_SIZE = (1920, 1080)
SETTINGS_PAGE_ANCHORS = ("退出战斗", "退出游戏", "脱离卡点")
SETTINGS_PAGE_MIN_BRIGHT = 60


class SettingsPageReader:
    """读右下角「游戏设置页」的锚点文字 —— 黑帧/空帧**零 OCR 开销**。

    read() 返回:
        found    是否设置页（「退出战斗」+「退出游戏」双锚，或任意两锚）
        anchors  命中的锚点词
        texts    本次 OCR 的全部文本（诊断用）
    """

    def __init__(self, roi=SETTINGS_PAGE_ROI, anchors=SETTINGS_PAGE_ANCHORS,
                 ref_size=SETTINGS_PAGE_REF_SIZE, ocr=None, use_gpu=None, log=None):
        self.roi = tuple(roi)
        self.anchors = tuple(anchors)
        self.ref_size = tuple(ref_size)
        self._ocr = ocr
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def read(self, img):
        empty = {"found": False, "anchors": [], "texts": []}
        if img is None or getattr(img, "size", 0) == 0:
            return dict(empty)
        h, w = img.shape[:2]
        rw, rh = self.ref_size
        x1 = max(0, min(w, int(self.roi[0] * w / rw)))
        y1 = max(0, min(h, int(self.roi[1] * h / rh)))
        x2 = max(0, min(w, int(self.roi[2] * w / rw)))
        y2 = max(0, min(h, int(self.roi[3] * h / rh)))
        crop = img[y1:y2, x1:x2]
        if crop.size == 0 or int(crop.max()) < SETTINGS_PAGE_MIN_BRIGHT:
            # 黑帧 / 空帧 / 全暗（全览开图过渡）→ 不跑 OCR
            return dict(empty)
        res, _ = self.ocr(np.ascontiguousarray(crop))
        texts = [r[1] for r in (res or [])]
        blob = "".join(t.replace(" ", "") for t in texts)
        matched = [k for k in self.anchors if k in blob]
        found = (("退出战斗" in matched and "退出游戏" in matched)
                 or len(matched) >= 2)
        return {"found": bool(found), "anchors": matched, "texts": texts}


# ==================== 槽1 上方血量识别（220447） ====================
# 220447 真机复盘：槽1 上方血条右侧的血量数字。灰度通道为主，红字（低血量）走红色掩码兜底；
# 全黑/无亮点/无红字 → 零 OCR，直接 `found=False, value=None`（安全失败方向）。
HP_ROI = (700, 880, 845, 945)
HP_REF_SIZE = (1920, 1080)
HP_BRIGHT_TH = 110
HP_VALID_RANGE = (1, 200)


class HpReader:
    """读槽1 上方血量数字（1~200）—— 供 Explore 低血量按 E 回血。

    read() 返回:
        found   是否读到合法血量
        value   血量整数（读不出为 None）
        text    原始 OCR 文本
        channel "gray"（灰度通道）/ "red"（红字兜底）/ None
        score   OCR 置信度（无则 0.0）
    """

    def __init__(self, roi=HP_ROI, ref_size=HP_REF_SIZE, ocr=None, use_gpu=None, log=None):
        self.roi = tuple(roi)
        self.ref_size = tuple(ref_size)
        self._ocr = ocr
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def _pick_hp(self, res):
        """从 OCR 结果里挑**最可信的合法整数**（1~200）。返回 (val, text, score) / None。"""
        return _pick_hp_ocr(res)

    def read(self, img):
        empty = {"found": False, "value": None, "text": "", "channel": None, "score": 0.0}
        if img is None or getattr(img, "size", 0) == 0:
            return dict(empty)
        h, w = img.shape[:2]
        rw, rh = self.ref_size
        x1 = max(0, min(w, int(self.roi[0] * w / rw)))
        y1 = max(0, min(h, int(self.roi[1] * h / rh)))
        x2 = max(0, min(w, int(self.roi[2] * w / rw)))
        y2 = max(0, min(h, int(self.roi[3] * h / rh)))
        crop = img[y1:y2, x1:x2]
        if crop.size == 0:
            return dict(empty)
        gray0 = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        n_bright = int((gray0 >= HP_BRIGHT_TH).sum())
        b = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        r = crop[:, :, 2].astype(np.int16)
        m_red = (r > 90) & (r > g + 35) & (r > b + 35)
        n_red = int(m_red.sum())
        if n_bright == 0 and n_red == 0:
            # 全览开图遮挡 / 黑帧 / 空槽 → 不跑 OCR（安全失败：value=None）
            return dict(empty)
        if n_bright > 0:
            big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            g3 = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
            try:
                res, _ = self.ocr(np.ascontiguousarray(g3))
            except Exception:                        # noqa: BLE001
                res = None
            hit = self._pick_hp(res)
            if hit is not None:
                return {"found": True, "value": hit[0], "text": hit[1],
                        "channel": "gray", "score": hit[2]}
        if n_red > 0:
            m = m_red.astype(np.uint8) * 255
            m = cv2.resize(m, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
            m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
            try:
                res2, _ = self.ocr(np.ascontiguousarray(255 - m))
            except Exception:                        # noqa: BLE001
                res2 = None
            hit = self._pick_hp(res2)
            if hit is not None:
                return {"found": True, "value": hit[0], "text": hit[1],
                        "channel": "red", "score": hit[2]}
        return dict(empty)


# ==================== 开图左上角血量识别（154123） ====================
# 154123 真机实拍标定（1920×1080 全览图）：左上角角色名左侧、小人剪影正下方的血量数字，
# y=83..112 刻意裁掉上方小人脚部（y<=82）。实测 154123 全量 37 帧：
#   100(12/12)、70(12/12)、40(3/3)、15(1/1)、4(1/1)、28(1/1) 全部 1.00 命中；
#   关图/大厅/结算/阵亡骷髅帧 0 误报。
MAP_HP_ROI = (308, 83, 360, 112)
MAP_HP_REF_SIZE = (1920, 1080)
MAP_HP_MIN_CONTRAST = 18


def _pick_hp_ocr(res):
    """从 OCR 结果里挑**最可信的合法整数**（1~200）。返回 (val, text, score) / None。

    `HpReader` 与 `MapHpReader` 共用同一整数校验规则（正则 `\\d{1,3}` +
    `HP_VALID_RANGE`，按 `(score, val)` 选最优），避免两条通道判据漂移。
    """
    best = None
    for item in (res or []):
        try:
            t = str(item[1]).strip()
            sc = float(item[2]) if len(item) > 2 else 1.0
        except Exception:                        # noqa: BLE001
            continue
        if not re.fullmatch(r"\d{1,3}", t):
            continue
        val = int(t)
        if not (HP_VALID_RANGE[0] <= val <= HP_VALID_RANGE[1]):
            continue
        if best is None or (sc, val) > (best[2], best[0]):
            best = (val, t, sc)
    return best


class MapHpReader:
    """读全览地图左上角的血量数字（1~200）—— 供开图 NAV_WALK 期间低血量按 E。

    read() 返回（与 HpReader.read **完全一致**）:
        found   是否读到合法血量
        value   血量整数（读不出为 None）
        text    原始 OCR 文本
        channel "map_tl" / None
        score   OCR 置信度（无则 0.0）
    """

    def __init__(self, roi=MAP_HP_ROI, ref_size=MAP_HP_REF_SIZE,
                 min_contrast=MAP_HP_MIN_CONTRAST, ocr=None, use_gpu=None, log=None):
        self.roi = tuple(roi)
        self.ref_size = tuple(ref_size)
        self.min_contrast = int(min_contrast)
        self._ocr = ocr
        self.use_gpu = use_gpu
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, use_gpu=self.use_gpu, log=self.log)
        return self._ocr

    def read(self, img):
        empty = {"found": False, "value": None, "text": "", "channel": None, "score": 0.0}
        try:
            if img is None or getattr(img, "size", 0) == 0:
                return dict(empty)
            h, w = img.shape[:2]
            rw, rh = self.ref_size
            x1 = max(0, min(w, int(self.roi[0] * w / rw)))
            y1 = max(0, min(h, int(self.roi[1] * h / rh)))
            x2 = max(0, min(w, int(self.roi[2] * w / rw)))
            y2 = max(0, min(h, int(self.roi[3] * h / rh)))
            crop = img[y1:y2, x1:x2]
            if crop.size == 0:
                return dict(empty)
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            mn, mx = int(gray.min()), int(gray.max())
            if (mx - mn) < self.min_contrast:
                # 空图 / 黑帧 / 低对比（无血量数字）→ 不跑 OCR（安全失败方向）
                return dict(empty)
            # 对比度拉伸到 [0,255] 后 3× 放大，再反色为白底黑字并加白边，喂 OCR_PANEL。
            norm = ((gray.astype(np.float32) - mn) * (255.0 / max(1, mx - mn)))
            norm = norm.clip(0, 255).astype(np.uint8)
            big = cv2.resize(norm, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            pad = cv2.copyMakeBorder(255 - big, 40, 40, 60, 60,
                                     cv2.BORDER_CONSTANT, value=255)
            try:
                res, _ = self.ocr(np.ascontiguousarray(cv2.cvtColor(pad, cv2.COLOR_GRAY2BGR)))
            except Exception:                    # noqa: BLE001
                res = None
            hit = _pick_hp_ocr(res)
            if hit is not None:
                return {"found": True, "value": hit[0], "text": hit[1],
                        "channel": "map_tl", "score": hit[2]}
        except Exception:                        # noqa: BLE001
            return dict(empty)
        return dict(empty)


# ==================== 整备房间「准备倒计时」窄带（判门开了没） ====================
# ★★ 2026-09-29 用户 ground truth：「**在整备房间里得等倒计时结束再穿门**，
#    这样稳定一些；穿过门后按下 G 打开地图，就会有角色标记了。」
#    —— 两帧归档实拍（`pngshots/lobby/`，1920x1080）把这件事钉死了：
#      `lobby_b`（准备阶段）顶部「进入准备阶段，请在倒计时结束前购买装备」+「准备倒计时 15s」
#                            → **墙上没有门**（只有书架），门是**关着**的；
#      `lobby_c`（大门开）  顶部只剩「倒计时 11:58」+「探索目标 0/15000」
#                            → **正中出现一道亮蓝传送门**，人已经能走过去。
#
#    ⇒ 判据 = 顶部有没有「**准备**」二字。**「准备」在 = 整备房间、门未开 → 一步都不许走。**
#
#   ⚠️ 为什么**不能用** `MODE_KEYS.in_raid`（「探索目标」）当放行判据（那是 09-28 的 bug 根因）：
#      「探索目标」在**准备房间就已经在画面上了** ⇒ 它是**正判据**，OCR 丢一次字就误判进局；
#      而本判据是**负判据**（「准备」消失），且配一条**正面锚**（「探索目标」出现）→ **两侧判据**
#      ⇒ 单帧丢字只会让我们**多等**，不会早走（安全的失败方向）。
#
#   ⚠️ 为什么必须**窄带**：`OCR_FULLSCREEN`（limit_type=min / 736）把 1920x1080 压到 1308x736，
#      这两行只有 ~12px 高的小字被压没 —— 实测全屏 OCR 在 lobby_b / lobby_c **都没读出「探索目标」**。
#      窄带 + `OCR_PANEL`（limit_type=max / 736）≈ **30ms**（比全屏快 ~30 倍）。
#   ⚠️ ROI 是**实测**的（不是目测）：lobby_b 的亮字块 y∈[72,99]、x∈[688,1314]。
#      取 y66..104 / x700..1250 ＝ 550px 宽，落在工程笔记「带必须窄（≈500~700px）」的结论内。
#   ✅ 四帧实拍验证（2026-09-29，OCR_PANEL）：
#        lobby_a（大厅）  → 空                              prep=False raid=False
#        lobby_b（整备房）→ 进入准备阶段，请在倒计时结束前购买装备   prep=**True** raid=False
#        lobby_c（门已开）→ 探索目标0/15000                    prep=False raid=**True**
#        局内实拍 base_00  → 人探索目标0/15000                  prep=False raid=**True**
#
#   ⚠️⚠️ **判据必须模糊**：离线回归当场抓到 OCR 把「探索目**标**」读成「探索**且**标」
#        （`texts=['探索且标0/15000']`）—— 精确字串匹配会**整批失效**。
#        这正是工程笔记那条"OCR 会概率性丢字/错字，单帧结论不能当转移依据"的形态。
#        ⇒ 每侧给**多个**关键词，命中任一即可；且两侧的字面互不重叠（保证"准备在 ⇒ 门没开"）。
#        另：窄一点的裁带曾把「准备」读成「**佳**备」⇒ `prep_keys` 特意带上「阶段」「购买」
#        这两条**只在整备房间那一行**出现的词做冗余。
PREP_BAND = dict(
    roi=(66, 104, 700, 1250),               # y1, y2, x1, x2（半开）
    prep_keys=("准备", "阶段", "购买"),      # 命中任一 = 还在整备房间（门未开 → 不许走）
    raid_keys=("探索", "15000"),            # 命中任一 = 顶部已是局内 HUD（正面锚）
)

# 「探索目标 💧 x/15000」里的那个分数。
# ⚠️⚠️ **它不是"我的产出"** —— 用户 2026-09-29 当面纠正（原话）：
#     「顶部的计数**只算已提交的数量**，或者是你把东西**放进箱子没提交也会计数**。
#       多人模式下**队友揭示真相、提交完辞章也会涨**，你的判断标准是**背包**才对。」
#   ⇒ 它是**队伍已提交 / 已放入箱子的量**（`pngshots/p0_evac/e09_submit_ready.jpg`
#     上「探索目标 37700/15000」就是那一刻已放入的总量）。
#   ⇒ **产出判据只用背包**（`hud.BackpackReader` → `config.BACKPACK_VALUE_BOX`）。
#     曾经我把它当实时产出读数用过（"取 max"），那会让**队友的进度**冒充我的产出 →
#     在背包还空着的时候就去撤离。**已回退**，别再这么接。
# ⚠️ 留在 `read()` 里只是为了**诊断**（同一条带子本来就每 2s 读一次判门开没开 ⇒
#    这个分数是白拿的，≈0 额外成本），日志里会**明确标注**它是"已提交"。
GOAL_RE = re.compile(r"(\d{1,7})\s*/\s*(\d{2,7})")
GOAL_RE = re.compile(r"(\d{1,7})\s*/\s*(\d{2,7})")


def parse_goal(texts):
    """从顶部窄带的 OCR 文本里抠出 `(已提交量, 目标值)`。读不到返回 `(None, None)`。

    ⚠️ **只在诊断里用** —— 它是**队伍已提交/已放入**的量（含队友的），不是本人产出。
    ⚠️ **读不到绝不当成 0** —— "读到 0" 和 "没读到" 是两回事，混淆会污染任何峰值判断。
    """
    for t in texts or []:
        m = GOAL_RE.search(str(t).replace(" ", ""))
        if m:
            try:
                return int(m.group(1)), int(m.group(2))
            except Exception:
                continue
    return None, None


class PrepCountdownReader:
    """整备房间「准备倒计时」窄带 OCR —— 判 **门开了没**（★ 用户的核心 ground truth）。

    read() 返回:
        prep    bool  顶部读到「准备」→ 还在整备房间，门关着 → **一步都不许走**
        raid    bool  顶部读到「探索目标」→ 已经是局内 HUD（正面锚）
        cur/tot int   顶部「探索目标 x/15000」的当前值 / 目标值
                      ⚠️ 这是**队伍已提交/已放入的量**，**不是本人产出** → 只做诊断，别当判据
        texts   本次 OCR 的全部文本（诊断用）

    ⚠️ 便宜（≈30ms）但**仍应节流到 ≥0.5s** —— 一次 OCR 也是 OCR。
    ⚠️ OCR 会概率性丢字 ⇒ **单帧结论不能当转移依据**，调用方必须"连续 N 次"+ 够时长。
    ⚠️ 只测过 4 张（3 张用户归档 + 1 张局内实拍）。`lobby_b` 那帧 OCR 只吐出了**上**一行
       （「进入准备阶段…」），**下**一行「准备倒计时 15s」没被检出 ——
       这不影响判据（两行都含「准备」），但提醒我们：**别指望这一带能读全**。
    """

    def __init__(self, cfg=None, ocr=None, log=None):
        self.cfg = dict(cfg or PREP_BAND)
        self._ocr = ocr
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            # 同 PickupReader：窄带用 OCR_PANEL（limit_type=max）才读得全。
            self._ocr = get_ocr(OCR_PANEL)
        return self._ocr

    def read(self, img):
        y1, y2, x1, x2 = self.cfg["roi"]
        sub = img[y1:y2, x1:x2]
        if sub.size == 0:
            return {"prep": False, "raid": False, "cur": None, "tot": None, "texts": []}
        res, _ = self.ocr(np.ascontiguousarray(sub))
        texts = [r[1] for r in (res or [])]
        blob = " ".join(texts)
        # 多键取"任一"（OCR 会错字：实测把「探索目标」读成「探索且标」）→ 别用精确整串。
        prep = any(k in blob for k in self.cfg["prep_keys"])
        raid = any(k in blob for k in self.cfg["raid_keys"])
        # ★ 同一条带子**白拿**一个实时产出读数（≈0 额外成本）—— 见 `parse_goal` 的注释。
        cur, tot = parse_goal(texts)
        return {"prep": prep, "raid": raid, "cur": cur, "tot": tot, "texts": texts}


# ==================== 对局「倒计时 mm:ss」窄带（真实剩余时间的唯一来源） ====================
# ★ 2026-12-03 批次1A（D006 可回退：`config.raid_countdown_evac_enabled=False` 整条闸关闭）：
#   实拍证据（1920x1080，OCR_PANEL）：
#     `logs/live_snaps_20261203_140658/141521_fsm_014_Loot.jpg` → 「倒计时4：59」→ 299s
#     `logs/live_snaps_20261203_140658/124304_*`               → 「倒计时5：49」→ 349s（归档口径）
#     开图帧（全览打开）→ 空 → None（地图盖住顶部条带）
#   ⚠️ 它是**真实对局剩余时间**，比本地预算计时权威；但 OCR 会丢字 ⇒ 调用方仍要节流+容错。
RAID_COUNTDOWN_BAND = dict(roi=(12, 66, 780, 1140))   # y1, y2, x1, x2（半开）

# 「倒计时 4：59」的分数（兼容半角/全角冒号）。
COUNTDOWN_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})")


def parse_countdown_sec(texts):
    """从顶部窄带 OCR 文本里解析「倒计时 mm:ss」→ 剩余秒数；读不到/越界返回 None。

    ⚠️ 必须含「倒计时」或「计时」才算数（防把别的 mm:ss 数字当倒计时）；
       「准备倒计时」（整备房间）**明确排除** —— 那不是对局剩余时间。
    ⚠️ 读不到绝不当 0；`1 <= sec <= 1200`（20 分钟上限）之外的读数一律 None。
    """
    blob = "".join(str(t) for t in (texts or []))
    if "准备倒计时" in blob:
        return None
    if ("倒计时" not in blob) and ("计时" not in blob):
        return None
    m = COUNTDOWN_RE.search(blob)
    if not m:
        return None
    try:
        sec = int(m.group(1)) * 60 + int(m.group(2))
    except Exception:                            # noqa: BLE001
        return None
    if 1 <= sec <= 1200:
        return int(sec)
    return None


class RaidCountdownReader:
    """对局顶部「倒计时 mm:ss」窄带 OCR —— 给撤离闸提供真实剩余时间。

    read() 返回 {"found": bool, "sec": int|None, "texts": list}
    ⚠️ 空帧/OCR 异常一律安全返回 {"found": False, "sec": None, "texts": []}（不抛）。
    ⚠️ 便宜（≈30ms）但仍应节流（生产侧 `config.raid_countdown_poll_sec` 默认 15s）。
    """

    def __init__(self, cfg=None, ocr=None, log=None):
        self.cfg = dict(cfg or RAID_COUNTDOWN_BAND)
        self._ocr = ocr
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            # 同 PrepCountdownReader：窄带用 OCR_PANEL（limit_type=max）才读得全。
            self._ocr = get_ocr(OCR_PANEL)
        return self._ocr

    def read(self, img):
        empty = {"found": False, "sec": None, "texts": []}
        try:
            y1, y2, x1, x2 = self.cfg["roi"]
            sub = img[y1:y2, x1:x2]
            if sub is None or getattr(sub, "size", 0) == 0:
                return empty
            res, _ = self.ocr(np.ascontiguousarray(sub))
            texts = [r[1] for r in (res or [])]
            sec = parse_countdown_sec(texts)
            return {"found": sec is not None, "sec": sec, "texts": texts}
        except Exception:                        # noqa: BLE001
            return empty


# ==================== 准备房间的「大门 / 传送门」（判朝向 + 对准） ====================
# ★★ 2026-09-29 用户 ground truth（这条判据的需求源头，原话）：
#   「开局的应对方式我认为还是**等倒计时结束了再走**，然后走之前**以准心为基准
#     对准大门再走**，不然老是撞角落。」
#   ⇒ 本读数就是"**大门在屏幕的哪个水平位置**、我的**准心**有没有对上它"的唯一来源。
#   为什么必须"对准再走"（真机实证，`logs/run.log` 10:32 那段）：
#     `LobbyWait` 正确放行（门确实开了）之后，`Explore` 的盲扫/`NavBrain.BREAKOUT`
#     立刻在原地乱转 → 角色面朝墙角时每拍都判"撞墙"→ 转 90° → 再撞 …… 6 轮全白费，
#     人卡在**封闭的整备房间角落**里（`now2.png`：倒计时 11:06、门已开，人贴墙）。
#
# 判据 = **真彩下传送门是蓝色的**（H 95~135, S≥100, V≥150）的**最大连通域**，
#   在**前向 ROI** 内量。实拍空档（2026-09-29，`.probe_portal_scan.py` + 定向取样）：
#     正样本（准备房间·门已开）：lobby_c 90817 ｜ gate_018/019/020 = 68408/119598/125416
#                                 ｜ now3 22185 ｜ walkin/w_000_before 42637
#     负样本（备战大厅 / 准备房间·门关 / 卡在角落）：
#         lobby_a 0 ｜ lobby_b 24 ｜ gate_012 24 ｜ gate_016 39 ｜ now2 0 ｜ cur_state 0
#     ⇒ 空档 = **(39, 6875)**，取阈 **3000**（离两侧都远）。
#   ★ 走进关卡的全过程剖面（`.probe_out/walkin/`，按住 W 5s / 每 0.4s 一帧）：
#     w_000 42637 → w_001 78006 → w_002 106223 → w_003 92072 → w_004 97802
#     → **w_005 起恒为 0**（w_005..w_011、w_999_after 全是 0）
#     ⇒ 「蓝带**连续归 0**」= **已经穿过门、进了关卡**（关卡那边不蓝）。
#       这是"进关卡了没"的**正面锚** —— 不用开地图，省掉 ~2s 的 `MapReader` 闭环。
#
# ⚠️⚠️ **适用范围（必须写清，否则一定会被误用）**：这条判据**只在准备房间成立**。
#   在**关卡内**，天空 / 水面 / 蓝色灯光都会命中这条色带 —— 全量扫 8334 帧，
#   前向 ROI 上有上千帧 ≥ 20000（例如 `shots/p0_run1/b_00859.jpg` 220642、
#   `shots/p1_door2/b_00096.jpg` 239782）。
#   ⇒ 它**只能**用在「刚离开准备房间」那一刻（见 `tasks/states.py::EnterGate`），
#     绝不能当成"关卡内有没有蓝色"的通用判据。
#
# ⚠️ 真彩前提：`pngshots/p1_gate` 是 **swapped** 目录（整段投票 9/9）——
#   在那批帧上直接量会得到"**橙色**门"的假象（红蓝通道互换）。分析前必须
#   `capture.imread_true(p, space="swapped")`。运行时 IPC 帧由 capture 层保证真彩。
PORTAL_BAND = dict(hue=(95, 135), sat_min=100, val_min=150)
# ★★★ 2026-12-20 b50：左边界 **300 → 0** ★★★
#   b49 真机两局（journal_20261220_220822.log）第 1 局 22:10:00~22:10:04 的 11 步扫视，
#   prep_diag 216 帧回放实测：`(300,…)` 把贴在屏幕左缘的门裁成一条 105~2849px 细边
#   （8/11 帧 found=False；22:09:59_009 面积 133），同批帧 `(0,…)` 全部 found=True、
#   面积 50k~64k、中心 x≈120~215 —— 门一直在视野里，是 ROI 把「门在左边」读成「门丢了」，
#   于是 ALIGN 判丢门 → SEEK 11 步扫空 → 交还 Explore 在准备房死循环。
#   回放 24 帧真正不在视野的 seek 帧（022~045）：wide 读全部 found=False（最大 76px，≪3000），
#   左缘 ESC/G/Y 灰色图标不命中蓝色带 → 无新增误检。
PORTAL_ROI = (0, 150, 1920, 900)        # (x1, y1, x2, y2)：前向区域，避开顶/底 HUD（b50 含左缘；b53 含右缘 1920）
PORTAL_MIN_AREA = 3000                  # 最大连通域面积下限（空档 (39, 6875) 内取 3000）
CROSSHAIR_XY = (960, 540)               # 准心 = 屏幕正中（实测：白横线中点 x=960 / y=540）


class PortalReader:
    """准备房间「传送门」的**存在性 + 屏幕水平位置**（对准大门的唯一来源）。

    read() 返回:
        found   bool      门开着、且在前向视野里画出来了
        center  (x,y)     最大蓝色连通域的中心（屏幕坐标）；找不到 = None
        box     (x,y,w,h) 同上的外接框；找不到 = None
        area    int       最大连通域面积（像素）—— 与 `PORTAL_MIN_AREA` 比
        n       int       命中色带的像素总数（诊断用）

    ⚠️ 便宜（一次 `cvtColor` + 一次 `findContours`，实测 ~4ms）但仍应**按需**调 ——
       只在「刚离开准备房间、还没穿门」那几秒里用（见 `tasks/states.py::EnterGate`）。
    ⚠️ 只看**最大**连通域：门是"一整块"，取最大块天然抗零散噪点（不必再开运算）。
    """

    def __init__(self, cfg=None, log=None):
        c = dict(cfg or {})
        self.band = tuple(c.get("band", (PORTAL_BAND["hue"],
                                         PORTAL_BAND["sat_min"],
                                         PORTAL_BAND["val_min"])))
        self.roi = tuple(c.get("roi", PORTAL_ROI))
        self.min_area = int(c.get("min_area", PORTAL_MIN_AREA))
        # ★★★ 2026-12-07 b37 P0-1（D006 可回退）：**分裂块并集中心**。
        #   角色走近门时身体把蓝带切成左右两块，旧逻辑只取最大连通域 ⇒ 最大块在
        #   两块之间切换、`center x` 跳 ±400px。并集参数只在 `read()` 的并集路径用；
        #   `union_center_enabled=False` ⇒ 逐字节退回旧逻辑（只取最大连通域）。
        self.union_enabled = bool(c.get("union_center_enabled", True))
        self.union_min_area = int(c.get("union_min_area", 600))
        self.union_gap_px = int(c.get("union_gap_px", 320))
        self.union_v_overlap = float(c.get("union_v_overlap", 0.5))
        self.union_max_parts = int(c.get("union_max_parts", 6))
        self.log = log

    def read(self, img):
        empty = {"found": False, "center": None, "box": None, "area": 0, "n": 0}
        if img is None:
            return dict(empty)
        h, w = img.shape[:2]
        x1, y1, x2, y2 = self.roi
        x1, y1 = max(0, min(int(x1), w)), max(0, min(int(y1), h))
        x2, y2 = max(x1, min(int(x2), w)), max(y1, min(int(y2), h))
        sub = img[y1:y2, x1:x2]
        if sub.size == 0:
            return dict(empty)
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        (hlo, hhi), smin, vmin = self.band
        m = cv2.inRange(hsv, np.array((hlo, smin, vmin), np.uint8),
                        np.array((hhi, 255, 255), np.uint8))
        n = int(m.sum() // 255)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            return dict(empty, n=n)
        if not self.union_enabled:
            return self._largest(cnts, x1, y1, n)
        try:
            return self._union(cnts, x1, y1, n)
        except Exception:                  # noqa: BLE001 —— 数值异常绝不外抛
            return self._largest(cnts, x1, y1, n)

    def _largest(self, cnts, x1, y1, n):
        """旧逻辑（逐字节）：只取面积最大的连通域。也是并集路径的异常兜底。"""
        c = max(cnts, key=cv2.contourArea)
        area = int(cv2.contourArea(c))
        bx, by, bw, bh = cv2.boundingRect(c)
        box = (bx + x1, by + y1, bw, bh)
        center = ((box[0] + bw // 2), (box[1] + bh // 2))
        return {"found": area >= self.min_area, "center": center, "box": box,
                "area": area, "n": n}

    def _union(self, cnts, x1, y1, n):
        """b37 P0-1：把被角色/门框切成多块的同一扇门并成一个框。

        合并条件（全部满足）：
          · 单块面积 ≥ `union_min_area`（滤掉零散噪点）；
          · 与当前并集框的垂直重叠 / 两者较小高度 ≥ `union_v_overlap`；
          · 与当前并集框的水平间隙（重叠记 0）≤ `union_gap_px`。
        只有 1 块参与时**直接返回旧「最大连通域」结果**（逐字节一致）。
        """
        parts = []
        for c in cnts:
            area = int(cv2.contourArea(c))
            if area < self.union_min_area:
                continue
            bx, by, bw, bh = cv2.boundingRect(c)
            parts.append((area, int(bx), int(by), int(bw), int(bh)))
        if not parts:
            return self._largest(cnts, x1, y1, n)
        parts.sort(key=lambda t: (-t[0], t[1], t[2]))
        keep = max(1, int(self.union_max_parts))
        parts = parts[:keep]
        if len(parts) == 1:
            return self._largest(cnts, x1, y1, n)
        merged = [0]
        x0, y0 = parts[0][1], parts[0][2]
        x1_, y1_ = x0 + parts[0][3], y0 + parts[0][4]
        area_sum = parts[0][0]
        v_overlap = max(0.0, min(1.0, float(self.union_v_overlap)))
        gap_max = int(self.union_gap_px)
        changed = True
        while changed:
            changed = False
            for i in range(1, len(parts)):
                if i in merged:
                    continue
                _a, bx, by, bw, bh = parts[i]
                bx1, by1 = bx + bw, by + bh
                ov = max(0, min(y1_, by1) - max(y0, by))
                min_h = min(y1_ - y0, bh)
                if min_h <= 0 or (ov / float(min_h)) < v_overlap:
                    continue
                gap = max(0, max(x0, bx) - min(x1_, bx1))
                if gap > gap_max:
                    continue
                x0, y0 = min(x0, bx), min(y0, by)
                x1_, y1_ = max(x1_, bx1), max(y1_, by1)
                area_sum += _a
                merged.append(i)
                changed = True
        if len(merged) == 1:
            return self._largest(cnts, x1, y1, n)
        bw, bh = x1_ - x0, y1_ - y0
        box = (x0 + x1, y0 + y1, bw, bh)
        center = ((box[0] + bw // 2), (box[1] + bh // 2))
        return {"found": area_sum >= self.min_area, "center": center, "box": box,
                "area": int(area_sum), "n": n}


# ==================== 大厅「当前背包为空」确认弹窗 ====================
# ★★ 2026-09-29 实拍落地（样本 `pngshots/lobby_dlg/bag_empty.png`，1920x1080）。
#   触发场景：大厅点「开始推演」后，**当背包为空**时弹出的**模态**确认框：
#       当前背包为空，是否继续匹配？
#       ☐ 本次登录不再提示
#       [ 取消 ]            [ 确定 ]
#   ⚠️ 这曾是状态机**完全没处理**的分支 —— 点完「开始推演」就干等，**永久卡在大厅**。
#      更隐蔽的是：弹窗**没有遮住**右下角的「开始推演」文字，全屏 OCR 照样读得到
#      ⇒ `UiModeReader` 一直返回 `lobby` ⇒ 状态机以为"还没点进去"，反复点一个被
#      模态挡住的按钮（点不动），最后撞上时间兜底 → 卡死。**症状和"OCR 丢字"一模一样**。
#
#   为什么用**固定带 + 二级 OCR**而不是全屏 OCR：
#     全屏 OCR（`OCR_FULLSCREEN` = min/736）在本帧**整个漏掉了「确定」**（只读到「取消」），
#     而那个字压根不在结果里 —— **没有分数可以放宽**。这正是 `core/lobby.py` 维修弹窗
#     踩过的同一个坑（见其文件头「第四次」）⇒ 同一修法：**窄带二级 OCR**。
#     带 `(560,430)-(1400,690)`＝840x260，实测**一次就读全**（OCR_PANEL，约 0.1s）：
#       当前背包为空，是否继续匹配？@(951,459) ｜ 本次登录不再提示@(963,526)
#       取消@(730,647) ｜ 确定@(1191,648)
#     ★ 与 adb 实点 (1191,643) 吻合，而那一点**真机点下去确实进了匹配**（ground truth）。
#   ⚠️ 模态弹窗是**真·固定 HUD**（居中），所以固定带成立 —— 与「世界锚定元素不能写死框」不冲突。
#   ⚠️ 认它的条件是**读到标题关键词**（见 `BAG_DIALOG_TITLE_KEYS`），不是"带里有按钮"
#      —— 大厅还会弹别的模态（如维修花费），只认按钮会认错。
BAG_DIALOG_BAND = (560, 430, 1400, 690)
BAG_DIALOG_TITLE_KEYS = ("背包为空", "是否继续匹配")


class BagEmptyDialogReader:
    """认出大厅「当前背包为空，是否继续匹配？」弹窗，并给出「确定」的点击点。

    read() 返回:
        found    是否该弹窗（**必须读到标题关键词**；只有按钮不算 → 防止认错别的弹窗）
        title    带内 OCR 拼出的全部文本（诊断用）
        buttons  {"确定": (x,y), "取消": (x,y)}（读到才给；坐标已换算回整屏）
        items    带内 OCR 条目 [{text, cx, cy}]
        ms       二级 OCR 耗时（毫秒）

    ⚠️ 「确定」必须**精确等于**两个字才认（同排还有「取消」，且别的弹窗也有这两个字）。
    ⚠️ 读不到「确定」→ `buttons` 里没有它 → 调用方**不点**（D008 不盲点）。
    """

    BAND = BAG_DIALOG_BAND
    TITLE_KEYS = BAG_DIALOG_TITLE_KEYS

    def read(self, img):
        out = {"found": False, "title": "", "buttons": {}, "items": [], "ms": 0.0}
        if img is None:
            return out
        h, w = img.shape[:2]
        x1, y1, x2, y2 = self.BAND
        x1, y1 = max(0, min(int(x1), w - 1)), max(0, min(int(y1), h - 1))
        x2, y2 = max(x1 + 1, min(int(x2), w)), max(y1 + 1, min(int(y2), h))
        if (x2 - x1) < 32 or (y2 - y1) < 32:
            return out
        t0 = time.perf_counter()
        try:
            res, _ = get_ocr(OCR_PANEL)(np.ascontiguousarray(img[y1:y2, x1:x2]))
        except Exception:
            return out                       # OCR 挂了 → 当作"没认出来"，绝不当"没有"
        out["ms"] = (time.perf_counter() - t0) * 1000.0
        for r in (res or []):
            box = r[0]
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            out["items"].append({"text": r[1],
                                 "cx": sum(xs) / 4.0 + x1, "cy": sum(ys) / 4.0 + y1})
        blob = " ".join(it["text"] for it in out["items"])
        if not any(k in blob for k in self.TITLE_KEYS):
            return out                       # ★ 标题没读到 → 不认（别把别的弹窗当它）
        out["found"] = True
        out["title"] = blob
        for it in out["items"]:
            for name in ("确定", "取消"):
                if it["text"].strip() == name:
                    out["buttons"][name] = (int(round(it["cx"])), int(round(it["cy"])))
        return out


# ==================== 低帧率提示弹窗（2026-12-24 b54 真机新增） ====================
# 真机首局截图（1920×1080）：
#   左侧中部（x≈0..550, y≈330..550）弹出：
#     「检测到您当前帧率过低，是否要降低画面精度？」
#     「部分配置于更换场景后生效」
#     按钮「取消」@(126,522)、「确定」@(386,521)
# 模态弹窗会吞掉地图/移动输入；必须读全标题关键词 + 精确「确定」才允许点击。
LOW_FPS_DIALOG_BAND = (0, 250, 650, 650)
LOW_FPS_DIALOG_TITLE_KEYS = ("帧率过低", "降低画面精度")


class LowFpsDialogReader:
    """认出「检测到您当前帧率过低」模态弹窗，并给出「确定」点击点。"""

    BAND = LOW_FPS_DIALOG_BAND
    TITLE_KEYS = LOW_FPS_DIALOG_TITLE_KEYS

    def __init__(self, band=None, title_keys=None, confirm="确定"):
        self.band = tuple(band or self.BAND)
        self.title_keys = tuple(title_keys or self.TITLE_KEYS)
        self.confirm = str(confirm or "确定")

    def read(self, img):
        out = {"found": False, "title": "", "buttons": {}, "items": [], "ms": 0.0}
        if img is None or not hasattr(img, "shape") or int(getattr(img, "ndim", 0) or 0) < 2:
            return out
        h, w = img.shape[:2]
        x1, y1, x2, y2 = self.band
        x1, y1 = max(0, min(int(x1), w - 1)), max(0, min(int(y1), h - 1))
        x2, y2 = max(x1 + 1, min(int(x2), w)), max(y1 + 1, min(int(y2), h))
        if (x2 - x1) < 32 or (y2 - y1) < 32:
            return out
        t0 = time.perf_counter()
        try:
            res, _ = get_ocr(OCR_PANEL)(np.ascontiguousarray(img[y1:y2, x1:x2]))
        except Exception:                       # noqa: BLE001
            return out                          # OCR 挂了按没认出来，不发点击
        out["ms"] = (time.perf_counter() - t0) * 1000.0
        for r in (res or []):
            box = r[0]
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            out["items"].append({"text": str(r[1] or ""),
                                 "cx": sum(xs) / 4.0 + x1,
                                 "cy": sum(ys) / 4.0 + y1})
        blob = " ".join(it["text"] for it in out["items"]).replace(" ", "")
        if not any(k in blob for k in self.title_keys):
            return out                          # 标题没读到就不认，防误点别的弹窗
        out["found"] = True
        out["title"] = blob
        for it in out["items"]:
            if it["text"].strip() == self.confirm:
                out["buttons"][self.confirm] = (
                    int(round(it["cx"])), int(round(it["cy"])))
        return out


# ==================== 底部道具槽（提神嗅盒三态 + 修理标记） ====================
# ★ 2026-09-27 用户给的四张 P0-8 样本标定，**文件名里就带着真值标签**：
#     pngshots/p2_indoor/nv_off.jpg             夜视仪 关 + 嗅盒 **未打开**
#     pngshots/p2_indoor/nv_on.jpg              夜视仪 开 + 嗅盒 **未打开**
#     pngshots/p2_sniffbox/sniff_open.jpg       嗅盒 **已打开**
#     pngshots/p2_sniffbox/sniff_0durability.jpg 嗅盒 **0 耐久**
#
# 槽位：用户 2026-09-27 确认「**123 都是提神嗅盒，4 是武器**」，Alt = 夜视仪。
#   ⚠️ 本文件顶部的老注释写「夜视仪槽(1)」是**上一轮的误标**（那一轮 1 号槽放的确实是夜视仪），
#      现在 1/2/3 槽都是提神嗅盒 —— 槽位含义**按道具走、不按位置**，别再把槽号写进名字。
ITEM_SLOT_CX = {"1": 733, "2": 898, "3": 1063, "4": 1224, "alt": 1397, "e": 1720}
ITEM_BAR_Y = (1038, 1043)        # 耐久条所在行区间（半开）。⚠️ 是 1038 不是 1032：
                                 #   踩过坑 —— 按老注释 y≈1032 取，四张全返回"没有条"。
ITEM_BAR_HALF = 76               # 条 ROI 半宽（槽心 ±76，实测能完整覆盖槽2 的 832..970）
ITEM_BAR_MIN_PX = 40             # 蓝/黄像素少于这么多 → 判"没有条"
SNIFF_SLOTS = ("1", "2", "3")    # 提神嗅盒所在槽（4 是武器，alt 是夜视仪）

# 耐久条三态（实测像素数，`蓝px/黄px`，y=1038..1043）：
#     状态              槽1        槽2      槽3
#     嗅盒未打开       蓝109         蓝138    蓝138
#     嗅盒未打开(NV开) 蓝108         蓝137    蓝139
#     嗅盒已打开       黄103(蓝3)    蓝139    蓝139
#     嗅盒 0 耐久      无            蓝141    蓝138
# ⇒ **颜色（蓝/黄）与有无是可靠判据**（正负之间是 0 与 103 的绝对空档）。
# ⇒ ⚠️ **条长不能当耐久百分比**！槽1 的条长 109/138 ≈ 79%，但大厅背包里同批嗅盒的
#    明文耐久是 `100/100`、`72/100`、`5/100`（见 pngshots/lobby_repair/2_bag.png），
#    对不上线性关系。⇒ 耐久**数字**去大厅背包 OCR，局内只取"颜色 + 有无"。
ITEM_BADGE_TPL = "templates/item_repair_badge.png"
ITEM_BADGE_TH = 0.64             # 模板匹配阈值 = 空档 [负最高 0.279, 正 1.000] 的中点
ITEM_BADGE_SEARCH = (-62, -8, 946, 996)   # 搜索窗（相对槽心的 dx 区间 + 绝对 y 区间）
# 修理标记（锤+扳手）实测：
#   "亮且低饱和"像素占比（槽心-50..-16, y955..990）
#     槽1：nv_off 0.00 / nv_on 0.00 / sniff_open 0.00 / sniff_0dur **18.82**
#     其他槽本底最高 alt 7.31 → 所以这个比例**只能按槽位各自比**，不能全屏一个门限
#   TM_CCOEFF_NORMED 六槽取最高分
#     nv_off 0.272 / nv_on 0.279 / sniff_open 0.260 / sniff_0dur **1.000**
# ⇒ 用模板匹配（形状判据，比"亮且低饱和"更抗 HUD 底色变化）。
# ⚠️ 正样本 1.000 是**自匹配**（模板就从它身上裁的），**跨帧分数没测过** →
#    用户下次再录一张 0 耐久样本才能复核。空档宽（0.28 → 1.00），先按 0.64 用。


class ItemSlotReader:
    """读底部道具槽：耐久条三态（`active` 启用中 / `idle` 有条未启用 / `none` 没有条）
    + 修理标记（耐久耗尽的锤+扳手图标）。

    read(img) 返回:
        {
          "bars":   {槽名: {"state": "active"|"idle"|"none", "blue_px": int,
                            "yellow_px": int, "len_px": int}},
          "badges": [命中修理标记的槽名...],
          "sniff":  {"active": bool,      # 有没有嗅盒正开着（buff 在）
                     "depleted": bool},   # 有没有嗅盒耐久耗尽/没有条（不可用）
        }

    用途（都不是我猜的，是用户明确要的）：
      · `sniff["active"]` ——用户原话「**切武器会把嗅盒 buff 顶掉** → 接战后要重新启用嗅盒」。
        没有这个读数，`tools/assist.py` 就只能**盲按**（按了不知道成没成）。
      · `sniff["depleted"]` —— 耗尽了就别再按（那是空按），并且它正是大厅「维修全部」的动因。

    ⚠️ 全部是**不透明 HUD 图形** → 夜视仪/嗅盒的全屏罩层**染不到它**（已实测，见 NightVisionReader）。
    ⚠️ 只测过 4 张样本、6 个槽；只有 1/2/3 槽的语义被验证过（4/alt 只在样本里"没有条"）。
    """

    def __init__(self, root=None, tpl_path=None, th=None, log=None):
        self.root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.tpl_path = tpl_path or os.path.join(self.root, ITEM_BADGE_TPL)
        self.th = ITEM_BADGE_TH if th is None else th
        self.log = log
        self._tpl = None

    @property
    def tpl(self):
        if self._tpl is None:
            # Windows 中文路径必须走 imdecode（cv2.imread 会静默返回 None）
            self._tpl = cv2.imdecode(np.fromfile(self.tpl_path, dtype=np.uint8),
                                     cv2.IMREAD_COLOR)
            if self._tpl is None:
                raise FileNotFoundError("读不到修理标记模板：%s" % self.tpl_path)
        return self._tpl

    # ---------- 耐久条 ----------
    @staticmethod
    def _bar(img, cx):
        y1, y2 = ITEM_BAR_Y
        a = img[y1:y2, max(0, cx - ITEM_BAR_HALF):cx + ITEM_BAR_HALF].astype(np.int16)
        if a.size == 0:
            return {"state": "none", "blue_px": 0, "yellow_px": 0, "len_px": 0}
        b, g, r = a[:, :, 0], a[:, :, 1], a[:, :, 2]
        v = a.max(axis=2)
        m_blue = (b > g + 10) & (b > r + 10) & (v > 80)
        m_yel = (r > g + 10) & (g > b + 10) & (v > 130)
        n_blue, n_yel = int(m_blue.any(0).sum()), int(m_yel.any(0).sum())

        def longest(m):
            best = cur = 0
            for x in m.any(0):
                cur = cur + 1 if x else 0
                best = max(best, cur)
            return best

        if n_yel >= ITEM_BAR_MIN_PX:
            state = "active"
        elif n_blue >= ITEM_BAR_MIN_PX:
            state = "idle"
        else:
            state = "none"
        return {"state": state, "blue_px": n_blue, "yellow_px": n_yel,
                "len_px": max(longest(m_blue), longest(m_yel))}

    # ---------- 修理标记 ----------
    def badge_score(self, img, slot):
        """该槽"修理标记"的模板匹配最高分（0~1）。"""
        cx = ITEM_SLOT_CX[slot]
        dx1, dx2, y1, y2 = ITEM_BADGE_SEARCH
        roi = img[y1:y2, max(0, cx + dx1):cx + dx2]
        t = self.tpl
        if roi.shape[0] < t.shape[0] or roi.shape[1] < t.shape[1]:
            return -1.0
        res = cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED)
        return float(res.max())

    def read(self, img, slots=None):
        slots = slots or tuple(ITEM_SLOT_CX)
        bars, badges = {}, []
        for k in slots:
            bars[k] = self._bar(img, ITEM_SLOT_CX[k])
            try:
                if self.badge_score(img, k) >= self.th:
                    badges.append(k)
            except FileNotFoundError as e:
                if self.log:
                    self.log("[ItemSlotReader] %s → 跳过修理标记检测" % e)
                break
        # ★ 2026-11-29 Step5/P4：只遍历**本次真正检测过**的嗅盒槽子集。
        #   旧代码无条件 `bars[k] for k in SNIFF_SLOTS` ⇒ `read(img, slots=("1","2"))`
        #   必抛 `KeyError('3')`（core/inventory.py 就是这么调的）。`slots=None`
        #   时 `bars` 覆盖全部槽，与原逻辑完全等价（D006）。
        sniff_keys = tuple(k for k in SNIFF_SLOTS if k in bars)
        sniff_active = any(bars[k]["state"] == "active" for k in sniff_keys)
        sniff_depleted = any((k in badges) or bars[k]["state"] == "none"
                             for k in sniff_keys)
        return {"bars": bars, "badges": badges,
                "sniff": {"active": sniff_active, "depleted": sniff_depleted}}


# ==================== 夜视仪（只能用"相对变化"判） ====================
# ★ 2026-09-27 两张 p2_indoor 样本标定（同机位、同场景、只差夜视仪开关）。
#
# ① **夜视仪是"只作用于 3D 世界的全屏色调增益"，HUD 不透明部分一个像素都不变。**
#    证据：不透明 HUD 图形的 top5% 亮像素 BGR，四张样本跨状态比：
#       Tab 键白字   (186.8,183.5,189.2)｜(188.3,185.4,185.3)｜(190.6,184.2,186.8)｜(190.0,186.7,182.4)
#       槽4 法杖图标 (152.5,157.1,166.2)｜(152.7,157.5,165.4)｜(154.1,157.0,165.8)｜(154.3,158.7,162.5)
#       → 全部在 ±5 以内。
#    （坑：Alt 双筒望远镜图标**会**变色 —— 因为它自己是**半透明**的，背后被染色的世界透上来了。
#      别拿它当判据。）
#    两个推论：(a) 判据**只能取世界区**；(b) 静态 HUD 白字可以当**免费的光度基准**，
#    用来除掉"采集端增益漂移"这个共模量 —— 见 `hud_ref()`。
#
# ② **单帧判定不了，这不是我偷懒**：世界区绝对亮度同时受"场景本身明暗"和"夜视仪"影响，
#    亮场景关着灯 ≈ 暗场景开着灯 —— 信息论上不可分。
#    唯一可靠判据是**按 Alt 前后的相对变化**。
#    实测（同机位同场景，只差夜视仪）：世界区 luma **40.19 → 52.35 = ×1.303**
#      （用 HUD 白字归一化后：0.2151 → 0.2780 = ×1.292，同一个数）
#    空间指纹：夜视仪是一条**色调曲线**，不是乘性增益也不是加性偏移 ——
#      它把中低亮度抬起来、**同时压低整体对比**：std 25.84 → 23.19（×0.897），
#      p90/p10 3.67 → 2.93。而嗅盒是**加性雾罩**：std 23.19 → 24.89（×1.073），
#      p90/p10 2.93 → 2.71。
#      ⚠️ `std比/mean比` 这个量能分开两者（NV 0.689 vs 嗅盒 0.884），但**每态只有 1 张样本**
#         → **先记不判**（D018：薄样本的空档可能是巧合）。判据阈值等用户补样本。
NV_WORLD = (0.02, 0.09, 0.98, 0.90)   # 世界区（剔上 9% / 下 10% / 左右 2% 的 HUD）
NV_RATIO_ON = 1.12     # 相对变化 ≥ 它 → 判"刚把夜视仪打开"（实测 +30%，留一半余量）
NV_RATIO_OFF = 0.89    # 相对变化 ≤ 它 → 判"刚把夜视仪关掉"（≈1/1.12，与上面关于 1.0 对称）
HUD_REF_BOX = (520, 1040, 596, 1068)  # "Tab" 键提示白字：四张样本实测 186.8/188.3/190.6/190.0
HUD_REF_SPREAD_MAX = 10.0             # 基准漂移超过这么多 → 说明采集端变了，读数不可信


def world_luma(img, frac=None):
    """世界区（剔除 HUD）的平均亮度。用于夜视仪/嗅盒这类**全屏罩层**的相对比较。"""
    h, w = img.shape[:2]
    x1, y1, x2, y2 = NV_WORLD if frac is None else frac
    a = img[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)].astype(np.float32)
    return float((0.114 * a[:, :, 0] + 0.587 * a[:, :, 1] + 0.299 * a[:, :, 2]).mean())


def hud_ref(img):
    """静态 HUD 白字的亮度 —— **免费的光度基准**，用来归一化世界区读数。

    为什么能当基准：它是不透明 HUD 白字，实测四张样本跨状态只差 1.9（186.8~190.6），
    而采集端的增益漂移会**同时**改白字和世界区 → 相除就把它除掉了。
    返回 None 表示该帧取不到基准（调用方应退回未归一化的 world_luma）。
    """
    x1, y1, x2, y2 = HUD_REF_BOX
    a = img[y1:y2, x1:x2].reshape(-1, 3).astype(np.float32)
    if a.size == 0:
        return None
    lum = 0.114 * a[:, 0] + 0.587 * a[:, 1] + 0.299 * a[:, 2]
    k = max(1, int(len(lum) * 0.05))
    return float(np.sort(lum)[-k:].mean())


# ==================== 「局内 HUD 在不在」（接战前的一道闸） ====================
# ★ 2026-09-27 17:5x 顺手抓到的洞：**`RadarReader` 在安卓桌面上也会报 found=True**
#   （实测那帧：`area=546, box=(137,247,108,22), r=10.6, bearing=-19.9°`）。
#   ⇒ `tools/assist.py` 旧注释"雷达只在对局内存在，所以这同时把'大厅里乱点 UI'挡在门外"
#     是**错的**；没有这道闸，主循环会在桌面上按 4、并点 (960,500)（**盲点坐标**，铁律禁止）。
#
# 判据 = `hud_ref()`（底部中央「Tab」键位提示**白字**）的亮度。实测分布**空档极宽**：
#     非游戏 / 菜单   桌面 36.3｜大厅 50.8｜背包 13.3｜确认弹窗 3.3｜键位表 17.5｜黑帧 0.0
#     局内（P0-8 四张）185.5 / 185.7 / 185.7 / 185.8
#   ⇒ 阈值 **120**（空档 [51, 185] 的中间偏安全侧）。
#   ⚠️ 为什么**不**用"底部道具栏有没有耐久条"当判据：**没条 ≠ 不在局内** —— 三个嗅盒
#      全 0 耐久时也没条，而"全 0 耐久"恰恰是本项目要处理的常见情况（会误判成不在局内）。
#   ⚠️ 只测过 1920x1080（坐标是写死像素，与 `ItemSlotReader` 同一套路）。
HUD_PRESENT_MIN = 120.0


def hud_present(img):
    """画面里有没有**局内 HUD**？`True`/`False`；读不到基准时返回 `None`（别当 False 用）。"""
    ref = hud_ref(img)
    return None if ref is None else (ref >= HUD_PRESENT_MIN)


class NightVisionReader:
    """夜视仪开关的**变化量**判据（不能单帧判，原因见本节顶部）。

    用法（**必须静止时测**，且建议多帧取中位）：
        nv = NightVisionReader()
        before = nv.sample(cap, n=5)
        inp.key_tap("alt")
        after = nv.sample(cap, n=5)
        v = nv.compare(before, after)      # 'on' / 'off' / 'nochange'
    """

    def __init__(self, on_ratio=None, off_ratio=None):
        self.on_ratio = NV_RATIO_ON if on_ratio is None else on_ratio
        self.off_ratio = NV_RATIO_OFF if off_ratio is None else off_ratio

    @staticmethod
    def signal(img):
        """一帧的读数：(世界亮度, 归一化后的世界亮度)。归一化能除了采集端增益漂移。"""
        w = world_luma(img)
        ref = hud_ref(img)
        return w, (w / ref if ref else w)

    def sample(self, cap, n=5, grab=None):
        """连抓 n 帧取**中位**（中位比均值抗瞬间遮挡/闪白）。返回归一化读数。"""
        g = grab or (lambda: cap.grab())
        vals = []
        for _ in range(max(1, n)):
            f = g()
            if f is None:
                continue
            vals.append(self.signal(f)[1])
        if not vals:
            return None
        return float(np.median(vals))

    def compare(self, before, after):
        """'on' | 'off' | 'nochange'。两侧任一是 None → 'nochange'（读数不可信，别下结论）。"""
        if not before or not after:
            return "nochange"
        r = after / before
        if r >= self.on_ratio:
            return "on"
        if r <= self.off_ratio:
            return "off"
        return "nochange"

    def ratio(self, before, after):
        """原始比值（写日志/写证据用）。"""
        if not before or not after:
            return None
        return after / before


# ==================== 负重（角色旁小人形剪影） ====================
# ★ 2026-09-27 18:5x 用户给定**口径**（不是我拿样本猜的）：
#     红 = **严重负重** ｜ 黄 = **中等负重** ｜ **无红黄 = 轻负重**（默认档）
#   动机（用户）：「**负重越大 → 体力条消耗越快、移动速度越慢**，这个时候就可以使用
#   **提神嗅盒**来抵消体力消耗」→ 所以状态机需要**知道当前负重档**（决定要不要开嗅盒）。
# ★ 形态：角色手边一个**小人形剪影**，**固定屏位**。实测（`pngshots/p1_door2/`，1920x1080 局内）：
#     帧    状态      剪影    bbox             cen        面积
#     s07   严重负重  红 H≈175 (959,729,46,37)  (979,746)  1037
#     s10   严重负重  红       (956,729,49,37)  (979,746)  1020
#     s11   严重负重  红       —                           1095
#     s12   严重负重  红       —                            995
#     s13   严重负重  红       —                           1028
#     s14   严重负重  红       —                           1024
#     s08   中等负重  黄 H≈22  (960,736,39,34)  (977,753)   580
#     s01~s06 / s09  轻负重   无                              0
#   ⇒ 空档**绝对**（0 vs 580 / 1020+）→ 阈值 **250**（远低于最小正值 580，又远高于 0）。
#   ⚠️ 红黄**互斥**（实测从不共存）；万一都超阈值 → **红优先**（严重 > 中等）。
#   ⚠️ ROI 右边界 **1014** 是刻意的：体力弧在 x≥1018 且本身就是黄色，会串味。
#   ⚠️ 只测过 1920x1080 局内；**非局内画面必须先用 `hud_present` 挡掉** ——
#      大厅/准备房间的角色站位不同，这个写死 ROI 会读到别的东西。
#   ⚠️ 每态仅 1 帧（D018）→ **口径来自用户**、阈值来自空档；等更多帧再复核。
LOAD_BOX = (934, 706, 1014, 788)          # (x1, y1, x2, y2)
LOAD_RED_H = (160, 179)                   # 红/品红色相
LOAD_YEL_H = (12, 45)                     # 黄/橙色相
LOAD_S_MIN = 90
LOAD_RED_V_MIN = 110
LOAD_YEL_V_MIN = 80
LOAD_MIN_PX = 250                         # 红/黄像素数门槛（空档 [0, 580]）


class LoadReader:
    """读角色旁负重剪影：`'heavy'`（红）/ `'medium'`（黄）/ `'light'`（无红黄）。

    用法：
        r = LoadReader()
        out = r.read(frame)
        # {'load': 'heavy'|'medium'|'light'|None, 'red_px': int, 'yellow_px': int}
    ⚠️ 只在**局内**画面用（先用 `hud.hud_present` 挡掉非局内）。
    `load=None` 只在一小块都裁不出来时出现（画面尺寸异常），别当 'light' 用。
    """

    def __init__(self, box=LOAD_BOX, min_px=LOAD_MIN_PX):
        self.box = box
        self.min_px = min_px

    def read(self, img):
        x1, y1, x2, y2 = self.box
        h, w = img.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if x2 - x1 < 8 or y2 - y1 < 8:
            return {"load": None, "red_px": 0, "yellow_px": 0}
        hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        red = int((((H >= LOAD_RED_H[0]) & (H <= LOAD_RED_H[1]))
                   & (S >= LOAD_S_MIN) & (V >= LOAD_RED_V_MIN)).sum())
        yel = int((((H >= LOAD_YEL_H[0]) & (H <= LOAD_YEL_H[1]))
                   & (S >= LOAD_S_MIN) & (V >= LOAD_YEL_V_MIN)).sum())
        if red >= self.min_px:
            st = "heavy"          # 严重负重（红优先）
        elif yel >= self.min_px:
            st = "medium"
        else:
            st = "light"
        return {"load": st, "red_px": red, "yellow_px": yel}


# ==================== 门的交互提示（固定屏位「手形图标 + 环形进度」） ====================
# ★ 2026-09-27 18:5x 落地（`pngshots/p1_door2/`：用户给的门 / 室内门 / 出门样本）。
# 用户描述的进门流程：**交互提示气泡 → 按 F → 等几秒（图标转一圈的加载提示）→ 进室内**。
# 实测形态 = 一个**固定屏位**的「白色手形图标 + 环形进度圈」，环心 ≈(1467,662)。
# 两个量（1920x1080 局内实测）：
#   ① 图标"在不在"（≈ 附近有可交互的门）：图标 bbox 内 luma>200 的占比
#        有：s01 31.26% / s02 31.26% / s05 47.01% / s06 66.19% / s10 31.28% / s11 31.28%
#        无：其余 8 张全 **0.00%**                      ⇒ 阈值 **10%**（空档 [0, 31.26]）
#   ② 环"在不在转"（≈ 正在交互/加载）：环带（半径 58..80）内 luma>200 的占比
#        交互中：s02 7.95% / s11 7.96%
#        未按/无：s01 0.00% / s05 0.36% / s06 0.01% / s10 0.00% / 其余 0.00%
#                                                       ⇒ 阈值 **3%**（空档 [0.36, 7.95]）
#   ⚠️ **绝对 luma 不可用**：室内门未按也有 87.0（s05）、交互中 108.4（s11）—— 会撞。
#      只有"**高亮像素占比**"分得开；这也是为什么这里用占比不用均值。
#   ⚠️ 封缄柜那类**物件**的交互提示是**另一套 UI**：世界锚定（跟镜头动）的
#      「名称 + 图标 + F 徽章」（`p1_door2` s13/s14 名称亮度 51→121）。
#      **本 Reader 只管门**（固定屏位）；物件那种还没落地。
#   ⚠️ 只测过 1920x1080 局内。
DOOR_ICON_BOX = (1441, 631, 1497, 708)   # 手形图标 bbox（"有可交互"的证据）
DOOR_RING_C = (1467, 662)                # 环心
DOOR_RING_R = (58, 80)                   # 环带半径（内, 外）
DOOR_LUMA = 200.0                        # "高亮"的判据
DOOR_ICON_MIN = 0.10                     # 图标亮占比 ≥ 此值 → 有交互提示
DOOR_RING_MIN = 0.03                     # 环亮占比 ≥ 此值 → 正在交互/加载
# ★★ 2026-09-28 用户点破：**门有两类，交互机制不同** —— 判定必须分开：
#   · **大门 / 等待房间门**：图标 = **手形**，且环要**转完整一圈**（就是个进度条）
#     → 按 F 之后**必须等它转完**，进度没走完**不能重复按**。
#   · **室内门**：图标 = **门形**，且**开/关是两个不同字形**（用户实测点名）：
#       `indoor_shut`   **未开门**（有交互气泡）→ **可以按**（按了就把门推开）
#       `indoor_opened` **已开门** → **绝对不许按**：会把刚打开的门**又关上**
#     ⚠️ 2026-09-28 真机实据：未分清这两态 → 10:37:02 按一次(图标0.47/未开) 开门，
#        10:37:03 又按一次(图标0.66/已开) **把门关回去了**。
#   三模板 TM_CCOEFF_NORMED（灰度，ROI 比 icon_box 外放 10px）实测：
#     正样本 **全 1.000**：手形 s01/s02/s10/s11 ｜ 门形未开 s05 ｜ 门形已开 s06
#     无气泡帧 s03/s04/s07~s09/s12~s14 最高 **0.397** ｜ 箱子样本 30 张最高 **0.534**
#   ⇒ **绝对空档 [0.534, 1.000]** → 阈值 **0.75**（两侧各留 ~0.2）。
#   ⚠️ 三个模板在小样本里都是**逐像素相同**（1.000 而非 0.99x）→ 说明这类图标是
#      **固定屏位 HUD**（不随世界光照变化），所以"字形分"天生稳定，可以放心当硬判据。
DOOR_KIND_TH = 0.75
DOOR_KIND_ROI = (1431, 621, 1507, 718)
DOOR_ICON_TPLS = (("gate", "templates/door_icon_hand.png"),
                  ("indoor_shut", "templates/door_icon_indoor_shut.png"),
                  ("indoor_opened", "templates/door_icon_indoor_opened.png"))
#: 哪些 kind **可以按 F**（其余一律不动：`indoor_opened` 会关门、`None` 是没认出来）
DOOR_PRESSABLE = ("gate", "indoor_shut")


class DoorPromptReader:
    """门的交互提示，**固定屏位**。两种门共用一套位置、**图标不同**（2026-09-28 用户点破）：

        kind="gate"           **大门 / 等待房间门** → 手形图标，环要**转完整一圈**（进度条）
                              ⇒ 按 F 后**必须等**，进度没转完不能重复按
                              （见 assist.try_interact 的边沿触发 + `active` 保护）
        kind="indoor_shut"    **室内门·未开** → 门形图标 → **可以按**（按了把门推开）
        kind="indoor_opened"  **室内门·已开** → 另一个门形图标 → **绝对不许按**，
                              否则会把刚打开的门**又关上**（2026-09-28 真机踩到）
        kind=None             图标对不上（无提示 / 亮度够但字形不像）→ 调用方**保守不动**

    用法：
        r = DoorPromptReader()
        out = r.read(frame)
        # {'present': bool, 'active': bool, 'kind': 'gate'|'indoor_shut'|'indoor_opened'|None,
        #  'kind_score': float, 'icon_bright': float, 'ring_bright': float}
    ⚠️ 只在**局内**画面用（先用 `hud.hud_present` 挡掉非局内）。
    ⚠️ 模板缺失 → `kind` 恒 None（**不抛异常**，调用方仍可用 present/active）。
    """

    def __init__(self, icon_box=DOOR_ICON_BOX, ring_c=DOOR_RING_C, ring_r=DOOR_RING_R,
                 luma=DOOR_LUMA, icon_min=DOOR_ICON_MIN, ring_min=DOOR_RING_MIN,
                 kind_th=DOOR_KIND_TH, kind_roi=DOOR_KIND_ROI, root=None):
        self.icon_box = icon_box
        self.ring_c = ring_c
        self.ring_r = ring_r
        self.luma = luma
        self.icon_min = icon_min
        self.ring_min = ring_min
        self.kind_th, self.kind_roi = kind_th, kind_roi
        self.root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._rmkey = None
        self._ktpls = None

    def _kind_templates(self):
        """懒加载图标模板（手形 / 门形开 / 门形关）。缺文件 → 少一个，不报错。"""
        if self._ktpls is None:
            out = []
            for kind, rel in DOOR_ICON_TPLS:
                t = cv2.imdecode(np.fromfile(os.path.join(self.root, rel), dtype=np.uint8),
                                 cv2.IMREAD_GRAYSCALE)
                if t is not None:
                    out.append((kind, t))
            self._ktpls = out
        return self._ktpls

    @staticmethod
    def _gray(img):
        return 0.114 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.299 * img[:, :, 2]

    def _crop_box(self):
        """判据真正用到的三块区域（图标框 / 环带 / 字形 ROI）的**并集** bbox。

        ★ 2026-09-28 性能修复：`_gray()` 是 **float64 逐通道全帧**运算，
          1920x1080 实测 **29.9ms/次**（`read()` 全程 30.9ms）—— 占 22.5Hz 主循环
          （≈44ms/tick）预算的 **2/3**。也就是说"固定屏位、最便宜"这个说法，
          只有在**裁到这块 160×160 之后**才成立；整帧跑会把主循环直接砍半。
          ⚠️ `tools/assist.py` 里"门：固定屏位（主循环里直接读，~0.1ms）"那句注释
             **是错的**，它一直在主循环里付 30.9ms —— 同一次修复 2026-09-28 一并纠正。
        """
        x1, y1, x2, y2 = self.icon_box
        kx1, ky1, kx2, ky2 = self.kind_roi
        cx, cy = self.ring_c
        r2 = self.ring_r[1]
        # ⚠️ 右/下界 **+1**：`np.mgrid[a:b]` 是半开区间，而 `d2 <= r2*r2` 会把
        #    `dx=+r2` / `dy=+r2` 上恰好等于 r2 的那两个点算进环里（实测少 2 个像素）。
        return (min(x1, kx1, cx - r2), min(y1, ky1, cy - r2),
                max(x2, kx2, cx + r2) + 1, max(y2, ky2, cy + r2) + 1)

    def _ring_mask(self, ch, cw, ox, oy):
        """**裁剪块内**的环带掩码；按 (块高, 块宽, 偏移) 缓存 → 别每帧重建 mgrid。

        ⚠️ 参数是**块**尺寸与块左上角在整帧里的偏移 `(ox, oy)`，
           不是整帧尺寸（2026-09-28 改成小块灰度时一并改的签名）。
        """
        key = (ch, cw, ox, oy)
        if self._rmkey != key:
            cx, cy = self.ring_c
            r1, r2 = self.ring_r
            yy, xx = np.mgrid[oy:oy + ch, ox:ox + cw]
            d2 = (xx - cx) ** 2 + (yy - cy) ** 2
            self._rmask = (d2 >= r1 * r1) & (d2 <= r2 * r2)
            self._rmkey = key
        return self._rmask

    def read(self, img):
        h, w = img.shape[:2]
        # ---- 只在并集小块上做灰度（见 `_crop_box` 的性能注释）；坐标一律换算到块内 ----
        bx1, by1, bx2, by2 = self._crop_box()
        bx1, by1 = max(0, bx1), max(0, by1)
        bx2, by2 = min(w, bx2), min(h, by2)
        if bx2 - bx1 <= 8 or by2 - by1 <= 8:
            return {"present": False, "active": False, "kind": None, "kind_score": -1.0,
                    "icon_bright": 0.0, "ring_bright": 0.0}
        g = self._gray(img[by1:by2, bx1:bx2])
        gh, gw = g.shape[:2]

        x1, y1, x2, y2 = self.icon_box
        ix1, iy1 = max(0, min(gw, x1 - bx1)), max(0, min(gh, y1 - by1))
        ix2, iy2 = max(0, min(gw, x2 - bx1)), max(0, min(gh, y2 - by1))
        ib = float((g[iy1:iy2, ix1:ix2] > self.luma).mean()) if (ix2 > ix1 and iy2 > iy1) else 0.0
        m = self._ring_mask(gh, gw, bx1, by1)
        rb = float((g[m] > self.luma).mean()) if m.any() else 0.0
        # ★ 图标**字形**分类（手形=大门 / 门形=室内门）：三模板取最高分，低于阈值 → None
        #   ⚠️ 这里**必须**从 BGR 现转 uint8 灰度：上面的 `g` 是 float64，
        #      而模板来自 `imdecode(..., IMREAD_GRAYSCALE)` 是 uint8 → matchTemplate 会因为
        #      "template 与 image 类型不一致"直接抛断言（2026-09-28 被 selftest 抓到）。
        kind, kscore = None, -1.0
        tpls = self._kind_templates()
        if tpls:
            kx1, ky1, kx2, ky2 = self.kind_roi
            rx1, ry1 = max(0, kx1), max(0, ky1)
            rx2, ry2 = min(w, kx2), min(h, ky2)
            if rx2 - rx1 > 8 and ry2 - ry1 > 8:
                roi = cv2.cvtColor(img[ry1:ry2, rx1:rx2], cv2.COLOR_BGR2GRAY)
                for k, t in tpls:
                    if roi.shape[0] <= t.shape[0] or roi.shape[1] <= t.shape[1]:
                        continue
                    s = float(cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED).max())
                    if s > kscore:
                        kscore, kind = s, k
                if kscore < self.kind_th:
                    kind = None
        return {"present": ib >= self.icon_min, "active": rb >= self.ring_min,
                "kind": kind, "kind_score": round(kscore, 4),
                "icon_bright": round(ib, 4), "ring_bright": round(rb, 4)}


# ==================== 世界锚定「F 交互」徽章（箱子等可交互物） ====================
# ★ 2026-09-27 23:2x 用户给样本（`pngshots/chest_door/`，30 张 F9 无损 PNG）标定。
#   形态：**深色圆角方块 + 细亮边 + 白「F」**，挂在可交互物旁边（大箱子 / 小木箱都有）。
#   ⚠️ **世界锚定**（跟镜头动，实测四帧落点 (1397,677)/(1189,520)/(1471,804)×2 全不相同）
#      → 绝不能用固定屏位。门用的是**另一套**（固定屏位手形+环，见 DoorPromptReader）。
#   ⚠️ 为什么用**模板匹配**而不是"深底亮字"的颜色/形态判据：右侧「C/T/P/Z 键位列」
#      同为"深底字母方块"，颜色上撞车；只有**字形**能分开 → 实测 26 张负样本（含键位列）
#      最高分 **0.605**，正样本最低 **0.875** ⇒ **绝对空档 [0.605, 0.875]**，阈值 0.75。
#   实测（灰度 + 半分辨率 div=2 + 尺度 0.85/1.0/1.15）：
#      正：s18 1.000（自匹配）/ s15 0.875 / s19 0.875 / s20 0.878
#      负：26 张最高 0.605
#   ⚠️ 已打开的箱子**不再有徽章**（s21 0.588 / s22 0.562）→ 天然不会重复触发。
#   ⚠️ 开销 **21.4ms/次**（1080p → 半分辨率）→ **别塞主循环**，放后台线程（见 assist._ocr_loop）。
F_BADGE_TPL = "templates/f_badge.png"
F_BADGE_TH = 0.75
F_BADGE_DIV = 2
F_BADGE_SCALES = (0.85, 1.00, 1.15)
F_BADGE_ROI = (0.20, 0.22, 0.92, 0.88)   # (x1,y1,x2,y2) 占比：世界区（剔 HUD 边带 + 右侧键位列）


class InteractBadgeReader:
    """读世界锚定的「F 交互」徽章。**固定模板 + 小幅多尺度**匹配。

    用法：
        r = InteractBadgeReader()
        out = r.read(frame)
        # {'found': bool, 'score': float, 'center': (x, y) | None, 'scale': float | None}
    ⚠️ 只在**局内**画面用（先用 `hud.hud_present` 挡掉非局内）。
    ⚠️ `FileNotFoundError` 时由调用方降级（模板缺失 → 整条功能停用），别让它冒到主循环。
    """

    def __init__(self, root=None, tpl_path=None, th=F_BADGE_TH, div=F_BADGE_DIV,
                 scales=F_BADGE_SCALES, roi=F_BADGE_ROI, log=None):
        self.root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.tpl_path = tpl_path or os.path.join(self.root, F_BADGE_TPL)
        self.th, self.div = th, div
        self.scales, self.roi = scales, roi
        self.log = log
        self._tpls = None          # [(scale, 灰度模板), ...]：懒加载 + 按尺度预缩放

    def _templates(self):
        if self._tpls is None:
            t = cv2.imdecode(np.fromfile(self.tpl_path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if t is None:
                raise FileNotFoundError("读不到 F 徽章模板：%s" % self.tpl_path)
            d = self.div
            self._tpls = [(s, cv2.resize(t, None, fx=s / d, fy=s / d,
                                         interpolation=cv2.INTER_AREA)) for s in self.scales]
        return self._tpls

    def read(self, img):
        h, w = img.shape[:2]
        small = cv2.resize(img, (max(1, w // self.div), max(1, h // self.div)),
                           interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        hh, ww = g.shape[:2]
        x1, y1, x2, y2 = self.roi
        ox, oy = int(x1 * ww), int(y1 * hh)
        roi = g[oy:int(y2 * hh), ox:int(x2 * ww)]
        best, bc, bs = -1.0, None, None
        for s, t in self._templates():
            if roi.shape[0] <= t.shape[0] or roi.shape[1] <= t.shape[1]:
                continue
            r = cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, ml = cv2.minMaxLoc(r)
            if mx > best:
                best = float(mx)
                bc = ((ox + ml[0] + t.shape[1] / 2.0) * self.div,
                      (oy + ml[1] + t.shape[0] / 2.0) * self.div)
                bs = s
        return {"found": best >= self.th, "score": round(best, 4),
                "center": bc, "scale": bs}


# ==================== E 技能冷却读数（右下角 E 按钮上的冷却数字） ====================
# ★ 2026-12-03（D006 可回退，开关 `config.HEAL["e_cd_reader_enabled"]`）：
#   按 E 回血后按钮上会盖冷却数字；冷却中再反复关图/按 E 纯属白费（还要付 OCR 代价）。
#   这里只读**右下角 E 按钮**框内白色数字（`config.HEAL["e_cd_box"]`，1920×1080 标定）；
#   白像素太少即毫秒级快拒，绝不为此付 OCR 的 ~127ms。
E_CD_BOX = (1688, 956, 1764, 1028)


class HealCdReader:
    """读右下角 E 技能冷却数字 —— 给回血闸判断「冷却中，别再关图/按 E」。

    read() 返回 {"found": bool, "cd_sec": int|None, "score": float, "text": str}
    ⚠️ 空帧/OCR 异常一律安全返回 {"found": False, "cd_sec": None, "score": 0.0, "text": ""}（不抛）。
    """

    def __init__(self, ocr=None, box=None, log=None, min_white_px=40, min_score=0.70):
        self._ocr = ocr
        if box is None:
            import config
            box = (getattr(config, "HEAL", {}) or {}).get("e_cd_box", E_CD_BOX)
        box = box or E_CD_BOX
        self.box = tuple(int(v) for v in box[:4])
        self.min_white_px = int(min_white_px)
        self.min_score = float(min_score)
        self.log = log

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_ocr(OCR_PANEL, log=self.log)
        return self._ocr

    def read(self, frame):
        empty = {"found": False, "cd_sec": None, "score": 0.0, "text": ""}
        try:
            if frame is None or not isinstance(frame, np.ndarray):
                return empty
            if frame.ndim not in (2, 3) or frame.size == 0:
                return empty
            h, w = frame.shape[:2]
            x1, y1, x2, y2 = self.box
            x1, x2 = max(0, min(x1, w)), max(0, min(x2, w))
            y1, y2 = max(0, min(y1, h)), max(0, min(y2, h))
            if x2 <= x1 or y2 <= y1:
                return empty
            crop = frame[y1:y2, x1:x2]
            if crop is None or getattr(crop, "size", 0) == 0:
                return empty
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
            mask = (gray >= 170)
            if int(mask.sum()) < self.min_white_px:      # 空白 → 快拒，不付 OCR
                return empty
            up = cv2.resize(np.repeat((mask.astype(np.uint8) * 255)[..., None], 3, axis=2),
                            None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            res, _ = self.ocr(up)
            best, bt = -1.0, None
            for r in (res or []):
                try:
                    txt, score = str(r[1]).strip(), float(r[2])
                except (IndexError, TypeError, ValueError):
                    continue
                if not re.fullmatch(r"\d{1,3}", txt):
                    continue
                if not (1 <= int(txt) <= 180) or score < self.min_score:
                    continue
                if score > best:
                    best, bt = score, txt
            if bt is None:
                return empty
            return {"found": True, "cd_sec": int(bt), "score": round(best, 4), "text": bt}
        except Exception:                        # noqa: BLE001
            return empty


# ---------- 左下角跑步图标读取（2026-12-04 Step6 P0 · D006 可回退） ----------
# 104517.log 实证：金盘 0 候选时 MapReader.view()=None，速度又被墙钟稀释成假低速，
# run_retry 反复补右键把「奔跑」反切成「走路」，叠加定位失败形成 18 轮原地死循环。
# 左下角图标是权威真源：暖黄小人=奔跑中 / 灰蓝小人=走路中（1920×1080 标定，按帧缩放）。
RUN_ICON_FIG_ROI = (122, 978, 178, 1036)      # 跑步小人图标框
RUN_ICON_MOUSE_ROI = (136, 1038, 166, 1072)   # 鼠标右键键帽小图标框


class RunIconReader:
    """读左下角跑步状态图标：暖黄=奔跑 / 灰蓝=走路（读不到就 present=False）。"""

    def read(self, frame):
        empty = {"present": False, "running": None, "warm_frac": 0.0,
                 "rb_diff": 0.0, "fg_ratio": 0.0, "m_ratio": 0.0, "bg_v": 0.0}
        if frame is None or not isinstance(frame, np.ndarray):
            return empty
        if frame.ndim != 3 or frame.shape[2] != 3:
            return empty
        try:
            h, w = frame.shape[:2]
            sx, sy = w / 1920.0, h / 1080.0

            def _crop(roi):
                x1, y1, x2, y2 = roi
                x1, x2 = max(0, min(int(x1 * sx), w)), max(0, min(int(x2 * sx), w))
                y1, y2 = max(0, min(int(y1 * sy), h)), max(0, min(int(y2 * sy), h))
                if x2 <= x1 or y2 <= y1:
                    return None
                sub = frame[y1:y2, x1:x2]
                if sub is None or getattr(sub, "size", 0) == 0:
                    return None
                return sub

            m_sub = _crop(RUN_ICON_MOUSE_ROI)
            fig = _crop(RUN_ICON_FIG_ROI)
            if m_sub is None or fig is None:
                return empty
            mhsv = cv2.cvtColor(m_sub, cv2.COLOR_BGR2HSV)
            fhsv = cv2.cvtColor(fig, cv2.COLOR_BGR2HSV)
            # 鼠标键帽白占比：图标存在性判据（0.10~0.35 = 图标在位）
            m_ratio = float(((mhsv[..., 1] < 55) & (mhsv[..., 2] >= 170)).mean())
            if not (0.10 <= m_ratio <= 0.35):
                return empty
            # 图标四边中位亮度：>105 视为白/橙加载屏，拒读
            bg_v = float(np.median(np.concatenate(
                [fhsv[0, :, 2], fhsv[-1, :, 2], fhsv[:, 0, 2], fhsv[:, -1, 2]])))
            if bg_v > 105.0:
                return empty
            # 前景小人轮廓：亮度显著高于背景
            fg = fhsv[..., 2] >= max(95.0, bg_v + 25.0)
            fg_ratio = float(fg.mean())
            if not (0.04 <= fg_ratio <= 0.55):
                return empty
            fg_sum = float(fg.sum())
            if fg_sum <= 0:
                return empty
            # 暖黄占比（奔跑态） + R-B 差均值（暖黄应显著偏红）
            warm_fg = (fg & (fhsv[..., 0] >= 12) & (fhsv[..., 0] <= 36)
                       & (fhsv[..., 1] >= 45) & (fhsv[..., 2] >= 100))
            warm_frac = float(warm_fg.sum()) / fg_sum
            rb_diff = float((fig[..., 2].astype(float)
                             - fig[..., 0].astype(float))[fg].mean())
            running = bool(warm_frac >= 0.35 and rb_diff >= 15.0)
            return {"present": True, "running": running,
                    "warm_frac": round(warm_frac, 3), "rb_diff": round(rb_diff, 1),
                    "fg_ratio": round(fg_ratio, 3), "m_ratio": round(m_ratio, 3),
                    "bg_v": round(bg_v, 1)}
        except Exception:                        # noqa: BLE001
            return empty
