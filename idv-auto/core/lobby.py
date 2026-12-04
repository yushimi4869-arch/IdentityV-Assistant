# -*- coding: utf-8 -*-
"""大厅（准备房间）固定流程：**维修物品**（开局例行）。

主人 2026-09-27 15:47 的原话：

    「开局在大厅的时候，每次开始要固定走一个维修物品的流程，
      在大厅点击背包 - 维修全部 - 确认 - 点左上角返回，然后才开始游戏。」

样本已归档在 `pngshots/lobby_repair/`（1920x1080，主人实拍）：
    1_lobby.png    大厅：底部「商城/背包/智者/时装」+ 右下红按钮「开始推演」
    2_bag.png      点开背包：左「随身背包/道具背包」，左下「维修全部」，左上有返回箭头
    3_confirm.png  弹窗：`是否花费6234墨迹修理?` + 「取消」「确定」
    4_done.png     toast：`修理成功`（会自己消失）

════════════════════════════════════════════════════════════════════
★ 铁律：**先 OCR 认出界面，再点 OCR 认出来的框** —— 绝不盲点坐标
════════════════════════════════════════════════════════════════════
这是本项目第一次**点 UI**（此前只有"点屏幕中心出刀"和"拖拽转视角"）。
盲点坐标的代价是实打实的：点到别的按钮可能**花掉资源 / 进错界面 / 关掉窗口**。
所以每一步都遵守同一条规则：

    ① 点之前：OCR 必须看到"我应该在这个界面"的判据词；看不到 → **立刻停手**，
       把当前整屏 OCR 文本打进日志，让人来判断，**不猜着往下走**。
    ② 点击坐标：用**判据词自己的 bbox 中心**（识别结果决定坐标）→ 换分辨率 /
       改字号都不用动代码。唯一写死的只有左上角那个**没有文字**的返回箭头。
    ③ 点之后再 OCR 确认界面**真的变了**（出现下一个判据词）→ 没变 = 上面那一步没生效，
       同样停手。

════════════════════════════════════════════════════════════════════
界面判据（全部实测自上面 4 张样本 + `5_bag_allrepaired.png` 真实帧）
════════════════════════════════════════════════════════════════════
  大厅     `开始推演`      ← 复用 `hud.MODE_KEYS["lobby"]`，该词只在大厅出现
  背包界面  `随身背包`      ← **背包真的打开了的判据**（样本与真实帧都有，位置都是 (384,162)）
  维修全部  `维修全部`      ← ⚠️ **只在有物品耐久不满时才出现**（见下），**不能**当"背包开了"的判据
  确认弹窗  `是否花费`      ← ⚠️ **金额每次都可能不同**（样本是 6234），所以只匹配前半句
  点确定    `确定`         ← ⚠️ 同排还有「取消」，两个是**独立的 det 框**（实测 y 都是 620），
                            所以必须**精确匹配**「确定」两个字，绝不能用"包含"（会撞上别的）
                            ⚠️ **全屏 OCR 会概率性漏掉它** → 走**两级 OCR**，见下面「第四次」
  修理成功  `修理成功`      ← 是个会消失的 toast → 等它走了再点返回，否则它吃掉点击

★★ 关键实测（2026-09-27 16:0x）：`维修全部` **不是常驻按钮** —— 只在**有物品耐久不满**时出现。
   证据：把主人 15:47 的样本 `2_bag.png` 与当时的真实帧逐行比对，两张图**是同一个界面**
   （`随身背包`@(384,162)、`道具背包`@(576,290)、`容量：39/120`、`一键放入`@(632,930)、
   `一键整理`@(1400,996) 位置**完全一致**），唯一实质差异是**耐久值**：
       样本：`5/100`、`72/100`、`61/100`、`100/100`  → **有** `维修全部`@(396,968)
       实时：`100/100`、`100/100`、`100/100`、`100/100` → **没有** `维修全部`（该处是空白）
   ⇒ 所以「没看到维修全部」= **没东西要修**，是**正常分支**，不是故障。
   ⇒ 我第一版把"背包打开了"绑在"看到维修全部"上是**错的** → 满耐久时会误判成"背包没打开"，
     于是**不进游戏**（真跑时被抓了个正着，见 STATE「⑥」的实录）。

★★ 第二次踩坑（2026-09-27 17:34，真机）：**「点了「维修全部」不弹窗」绝不能当"没东西要修"**。
   17:34 跑 `tools/lobby_repair.py --go`：OCR 认出了「维修全部」并点了 (396,968)，但 7s
   没等到「是否花费」→ 旧代码按"推测没有需要维修的物品"收尾（spent=0、**假装成功**）。
   事后 `tools/probe_bag.py`（0 点击探针 + 抓帧存档）拿到实证：那一刻背包里
   「维修全部」**确实在** @(396,968)（det score 0.79），耐久明文
   `45/120 / 40/100 / 8/100 / 0/100 / 0/100` ⇒ **"没东西要修"不成立**，
   真正的故障是**那一下点击没生效**（坐标 / 时序 / 两段式按键）。
   判据来自三张归档帧的 OCR（可复现，见 `tools/probe_bag.py` 的 WATCH 表）：
       `2_bag.png`              有「维修全部」@(396,968)     ← 有东西要修
       `5_bag_allrepaired.png`  **没有**「维修全部」          ← 全部满耐久
       `4_done.png`（修完）      **没有**「维修全部」          ← 修完按钮自己撤掉
   ⇒ **「维修全部」在 = 必有东西要修**；"按钮在"与"无需维修"不可能同时成立。
   ⇒ 现在的处理（`_repair_until_dialog`）：
        点了没弹窗 → ① 重扫：按钮**没了** → 这一下其实生效了 → 按成功收尾（金额记"未知"）
                     ② 按钮**还在** → **再点一次**（候选解释：两段式按键 / 首次点击被吃掉）
                     ③ 第 2 次仍无弹窗 → **停手**（`failed_at=repair_no_dialog`）+ 存帧 + dump
   ⇒ 每次失败都存帧到 `logs/lobby_repair/`（旧版**一张都不存** → 事后无从复盘，那才是真正的洞）。

★★ 第三次（2026-09-27 18:0x，主人复盘 + 逐像素复核）：**真因是"点错了地方"** ——
   点的是「维修全部」的**文字**，而真正可点的只有文字**上方那个圆形锤扳手图标**。
   主人原话：「我猜你点的是文字"维修全部"的坐标，而不是上面的圆形+扳手图标」。
   `2_bag.png` 实测（放大网格图 `logs/lobby_repair/zoom_repair_btn_grid.png`）：
       文字框  (335,947)-(457,988)，中心 **(396,968)**   ← 17:34 点的就是这个
       图标中心 **(372,898)** = 文字中心 + **(-24,-70)**  ← 真正要点的
   `5_bag_allrepaired.png`（修完）：**文字与图标同时消失** ⇒ 它们是**同一个按钮**。
   而「图标区 (340,855)-(410,935) 的暗像素占比」是个干净的判据：
       **有图标 0.359  vs  修完 0.000**
   ⇒ 所以现在**不从文字中心点**：**从文字框推图标位置 + 当场校验图标真在**，
     校验不过就**停手**（`failed_at=repair_icon_unverified`）。
     ⚠️ 图标**没有文字**，位置只能从文字框推 —— 推出来的点如果不再校验一次，
        就又成了一个**盲点坐标**（铁律禁止）。所以这一步的校验是**必需**的，不是保险。

★★ 第四次（2026-09-27 19:24，**真机首次走到"真的有东西要修"**）：全屏 OCR 会
   **概率性地整个漏掉「确定」按钮** → 流程卡在"找不到确定"、按铁律停手（点了「取消」，**0 花费**）。
   这不是"偶尔手气差"，是**假绿**：离线回放 7/7 全绿，是因为它喂的是老样本 `3_confirm.png`，
   而那一帧恰好读得到；同一天的真机帧读不到。逐帧对照（同一引擎、同一帧尺寸）：
       3_confirm.png                        全屏 OCR → 「确定」@(1191,620) score **0.63** ✔
       20260927-192414_05_dialog.jpg        全屏 OCR → 「确定」**整条都没有** ✘（「取消」在，0.544）
   ⇒ 根因：`OCR_FULLSCREEN` 是 `limit_type=min / 736` —— 1920x1080 被**缩到 1308x736**，
     按钮文字在 det 阶段就在阈值边缘；模态叠加的辉光/背景只要差一点，这个框就整个丢。
     ⚠️ **不能靠"换个阈值"解决**：字根本不在结果里，没有分数可以放宽。
   ⇒ 修法 = **两级 OCR**：先用全屏 OCR 认「是否花费」（这一步实测很稳，score 0.90），
     **再从那个文字框推出下方「按钮带」，单独裁出来识一次**（`OCR_PANEL` 档，实测 **65ms**）。
     按钮带**锚定在 OCR 出来的框上**，不是写死坐标 —— 所以它**不是盲点**。
     同一配方在两帧上的实测（带 = 文字框中心 ±260、+50..+230，520x180）：
       3_confirm.png                       → 「取消」0.665 ｜「确定」**0.618** ✔
       20260927-192414_05_dialog.jpg       → 「取消」0.665 ｜「确定」**0.659** ✔
   ⚠️ 顺带否掉一个"看着更省事"的写法：**整条全宽带（1920x200）一个字都读不出来**
     （长边被 max/736 缩到 736、短边被 min/736 补到 736 的两种档位都试过，结果都是 `[]`）。
     带必须**够窄**（≈500~700px 宽）才有效。

⚠️ **实测 OCR 会掉首字**，所以这些词**不能**当判据或点击目标：
  「一键放入」→ 读成「键放入」；「被遗忘的信仰」→ 读成「皮遗忘的信仰」/「忘的信仰」/「的信仰」。
  判据只挑**多字且实测稳定**的词。

════════════════════════════════════════════════════════════════════
安全阀
════════════════════════════════════════════════════════════════════
· `max_spend`：解析弹窗里的墨迹金额，**超过上限就不点「确定」**。
  默认 **None = 不设限**（主人 2026-09-27 18:0x：「弹窗上的数不是固定的，每一局用到的耐久度
  都不一样，墨迹的消耗数量当然也不一样，**不用给墨迹增加消耗限制**」）。
  ⇒ 所以默认直接按弹窗上的数走；金额**仍然记进日志与返回值**（`spent`），异常时看得见。
  ⚠️ 代价说清楚：**默认没有金额天花板了** —— 如果哪天修的东西特别贵，它会照修。
    想临时收口就传 `--max-spend N`（触发时会**点「取消」关掉弹窗**再停手）。
  ⚠️ 触发上限闸时必须**把弹窗关掉**（点「取消」，退路是单击 ESC）—— 否则弹窗留在屏幕上，
     下次启动时整个界面都是模态态，什么流程都走不了（旧版就是直接 return，留下这个洞）。
· 失败即停：任何一步对不上都**直接返回**（`failed_at` 指明卡在哪），不会"继续试试看"。
· 失败必留证：每一步失败都 `_dump()` 整屏 OCR + 存一张帧到 `logs/lobby_repair/`。
  没有帧就没法复盘 —— 17:34 那次吃亏就吃在这里。
· 「维修全部」**点之前必须校验图标在**（暗像素占比）→ 校验不过**不点**、直接停手。
  图标没有文字，位置是从文字框推的；不校验就等于盲点坐标（见上面「第三次」）。
· 每步之间检查 `stop_check()`（急停）→ 主人一按 END/ESC，这里立刻退出。
· 维修完 **两种收尾都走"返回大厅"**：有弹窗→确定；没弹窗（可能已全部修好）→直接返回。
  最后**用「开始推演」回来当收尾校验**，确认真的回到了大厅。
"""

import os
import re
import time

import cv2
import numpy as np

from . import hud

# ── 判据词（见文件头）──────────────────────────────────────────────────
KEY_LOBBY = "开始推演"      # 大厅
KEY_BAGBTN = "背包"         # 大厅底部的背包按钮（⚠️ 背包界面左侧标签也叫「背包」→ 只在已确认大厅时用）
KEY_BAGOPEN = "随身背包"     # ★背包**真的打开了**的判据（样本与真实帧位置都是 (384,162)）
KEY_REPAIR = "维修全部"      # 背包界面左下角；⚠️ **只在有物品耐久不满时出现** → 见文件头
KEY_DIALOG = "是否花费"      # 确认弹窗（金额会变，不匹配后半句）
KEY_CONFIRM = "确定"        # 弹窗右按钮（必须精确匹配，左边还有个「取消」）
KEY_CANCEL = "取消"         # 弹窗左按钮（上限闸触发时用它关掉弹窗，别把模态态留在屏幕上）
KEY_SUCCESS = "修理成功"     # 会消失的 toast

# 左上角返回箭头：**没有文字**，只能写死。实测 bbox ≈ x 20..103, y 12..100 → 中心 (62,58)。
# 按画面宽度/高度等比缩放，换分辨率也不会偏。
BACK_ARROW_1920 = (62, 58)
REF_W, REF_H = 1920, 1080

CLICK_SETTLE = 0.45        # 点击后先睡一下，给界面切场动画起手的时间
STEP_TIMEOUT = 7.0         # 单步"等界面变成预期样子"的上限（全屏 OCR ~1.0s，够跑 ~6 次）
RETRY_RESCAN = 1.2         # 「点了没弹窗」后重扫「维修全部」还在不在的等待上限（等它自己撤掉）
TOAST_TIMEOUT = 8.0        # 等「修理成功」toast 自己消失的上限
MAX_SPEND_DEFAULT = None   # 单次维修的花费上限；**None = 不设限**（金额每局不同，见文件头「安全阀」）
EVID_DIR_DEFAULT = os.path.join("logs", "lobby_repair")   # 失败证据帧落盘处
EVID_Q = 92                # 证据帧 JPEG 质量（1080p 约 95KB/张）

# ── 「维修全部」的**圆形图标**定位与校验（见文件头「第三次」）────────────────────
# 文字框中心 ≠ 可点位置：真正可点的只有文字**上方**那个圆图标。实测（2_bag.png）：
#     文字中心 (396,968)  →  图标中心 (372,898)  ⇒ 相对偏移 (-24,-70)
# ⚠️ 图标没有文字，位置是从文字框**推**出来的 → 推出来必须**当场校验**，否则是盲点坐标。
REPAIR_ICON_DXDY = (-24, -70)              # 图标中心（相对「维修全部」文字框中心）
REPAIR_ICON_BOX = (-56, -113, 14, -33)     # 图标"在不在"的校验区（相对文字框中心）
REPAIR_ICON_DARK_LUMA = 110                # "暗"的判据（灰度 < 110）
REPAIR_ICON_DARK_MIN = 0.10                # 暗像素占比下限：有图标 0.359 / 修完 0.000（空档极宽）

# ── 弹窗「按钮带」的**二级 OCR**（见文件头「第四次」）──────────────────────────
# 全屏 OCR（min/736 → 1920x1080 被缩到 1308x736）会**概率性整个漏掉「确定」**。
# 从 OCR 出来的「是否花费…」文字框**推出**下方那条按钮带，单独识一次（PANEL 档 ≈65ms）。
# 偏移 = 相对**弹窗文字框中心**（不是绝对坐标 → 换分辨率不用改）：
#     两帧实测按钮中心都在 文字中心 +(±230, +162) 附近。
# ★★ 2026-09-29 复跑发现**右边界 260 不够宽**（真 bug，不是 OCR 抖动）：
#     `OCR_PANEL` 是 `det_limit_type="max", det_limit_side_len=736` ⇒ 520 宽的带会被
#     **放大 ×1.415** 再送 det ⇒ 右边缘那个字被放大后**越界**、det 框被裁
#     ⇒ rec 只回 **「确」**（丢「定」）⇒ `_find(..., exact=True)` 匹配不上。
#     实拍两帧（`3_confirm.png` / `6_confirm_fullscreen_miss.jpg`）逐档扫描：
#         dx2 = 240 / 260 → 两帧都只读到「确」   ✘
#         dx2 = 280 / 300 / 320 / 360 / 400 / 440 → 两帧都读到「确定」 ✔
#     ⇒ 空档在 (260, 280]，取 **300**（留 20px 余量：弹窗文字框中心实测在 949~951 抖动）。
#     ⚠️ 危害：带那条路本来是**稳的**那条，被切字后它反而恒失败 → 只剩全屏赌运气。
DIALOG_BAND_DXDY = (-260, 50, 300, 230)
DIALOG_BAND_MIN_SIDE = 80                  # 带被画面边缘切得比这个还小 → 放弃（别识一条缝）


class LobbyRepair:
    """「维修物品」例行流程。用法：`LobbyRepair(cap, inp, log=...).run()`。

    构造参数：
        cap / inp     采集与输入通道（`core/capture.py` / `core/input.py`）
        log           日志函数（默认 print）
        dry=True      **零输入**：只 OCR、只打印"我会点哪里"，不点也不等
        max_spend     花费上限（墨迹），超过就不点「确定」
        stop_check    返回 True 表示"该停了"（急停）；每步之间查一次
        evid_dir      失败证据帧落盘目录（默认 `logs/lobby_repair`；传 None = 不存帧）
        step_timeout  单步等待上限（秒，默认 `STEP_TIMEOUT`）——
                      离线回放能传小值（0.5s）把"超时分支"跑快，真机保持 7s
    """

    def __init__(self, cap, inp, log=print, dry=False,
                 max_spend=MAX_SPEND_DEFAULT, stop_check=None, use_gpu=False,
                 evid_dir=EVID_DIR_DEFAULT, step_timeout=STEP_TIMEOUT):
        self.cap = cap
        self.inp = inp
        self.log = log
        self.dry = dry
        self.max_spend = max_spend
        self.stop_check = stop_check
        self.use_gpu = bool(use_gpu)
        self.evid_dir = evid_dir
        self.step_timeout = float(step_timeout)
        # 全屏 OCR（~1.0s）—— 复用 hud 的缓存，和别处同一个引擎实例
        self.ocr = hud.get_ocr(hud.OCR_FULLSCREEN, use_gpu=self.use_gpu, log=None)
        # 二级 OCR：弹窗**按钮带**（PANEL 档 ≈65ms）—— 全屏会漏「确定」，见文件头「第四次」
        self.ocr_band = hud.get_ocr(hud.OCR_PANEL, use_gpu=self.use_gpu, log=None)
        self.n_clicks = 0
        self._frame = None          # 最近一次抓到的帧（失败时拿去存证）

    # ---------------- 基础：抓帧 / OCR / 找字 ----------------
    def _grab(self):
        f = self.cap.grab()
        if f is not None:
            self._frame = f
        return None if f is None else f.copy()

    def _save(self, tag, img=None):
        """存一张证据帧（JPEG）。**存帧失败不抛** —— 存证不该拖垮流程。"""
        if not self.evid_dir:
            return None
        img = self._frame if img is None else img
        if img is None:
            return None
        try:
            os.makedirs(self.evid_dir, exist_ok=True)
            p = os.path.join(self.evid_dir,
                             "%s_%s.jpg" % (time.strftime("%Y%m%d-%H%M%S"), tag))
            ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, EVID_Q])
            if ok:
                enc.tofile(p)
                self.log("[repair] 存帧 %s" % p)
                return p
        except Exception as e:
            self.log("[repair] 存帧失败（%s）: %s" % (tag, e))
        return None

    def _scan(self, img):
        """整屏 OCR → `[{text, cx, cy, x1, y1, x2, y2}]`。"""
        res, _ = self.ocr(np.ascontiguousarray(img))
        items = []
        for r in (res or []):
            box, txt = r[0], r[1]
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append({"text": txt, "cx": sum(xs) / 4.0, "cy": sum(ys) / 4.0,
                          "x1": min(xs), "y1": min(ys), "x2": max(xs), "y2": max(ys)})
        return items

    def texts(self, img):
        """只给文本列表（诊断用）。"""
        return [it["text"] for it in self._scan(img)] if img is not None else []

    @staticmethod
    def _find(items, key, exact=False):
        """找**第一个**满足的行；找不到返回 None。

        `exact=True` 用全等（必须用于「确定」——同排还有个「取消」，且「背包」在背包界面
        左侧标签也会出现）；`exact=False` 用包含（用于「是否花费」这种**后半句会变**的判据）。
        """
        for it in items:
            if (it["text"] == key) if exact else (key in it["text"]):
                return it
        return None

    def _dump(self, items, limit=40):
        """把整屏 OCR 文本打进日志 —— 出问题时**现场证据**比猜测有用得多。"""
        self.log("[repair] —— 当前整屏 OCR（%d 行，用于人工核对）——" % len(items))
        for it in items[:limit]:
            self.log("[repair]   (%4.0f,%4.0f) %s" % (it["cx"], it["cy"], it["text"]))
        if len(items) > limit:
            self.log("[repair]   …（还有 %d 行没打）" % (len(items) - limit))

    def _size(self):
        return (int(getattr(self.cap, "width", REF_W)),
                int(getattr(self.cap, "height", REF_H)))

    # ---------------- 动作 ----------------
    def _click(self, x, y, label):
        x, y = int(round(x)), int(round(y))
        if self.dry:
            self.log("[repair·dry] 会点 %s @ (%d,%d)（零输入，不点也不等）" % (label, x, y))
            return False
        self.log("[repair] 点击 %s @ (%d,%d)" % (label, x, y))
        self.inp.tap(x, y)
        self.n_clicks += 1
        time.sleep(CLICK_SETTLE)
        return True

    def _click_item(self, it, label):
        return self._click(it["cx"], it["cy"], "%s「%s」" % (label, it["text"]))

    # ---------------- 「维修全部」：从文字框推图标 + 当场校验 ----------------
    def _repair_target(self, it, img):
        """从「维修全部」的 **OCR 文字框** 推出**圆形锤扳手图标**的位置，并**校验图标真在**。

        返回 `(x, y, 暗像素占比)`；**校验不过返回 `None`（调用方必须停手，不许点）**。

        为什么不能直接点文字中心：2026-09-27 17:34 点的就是文字中心 (396,968)，**点空**；
        真按钮是上方那个圆图标（`2_bag.png` 实测图标中心 (372,898)）。
        为什么推出来还要校验：图标**没有文字**，位置是从文字框推的 ——
        不校验就等于**盲点坐标**（铁律禁止）。校验量 = 图标区暗像素占比（有 0.359 / 无 0.000）。
        """
        cx, cy = float(it["cx"]), float(it["cy"])
        bx1 = int(round(cx + REPAIR_ICON_BOX[0]))
        by1 = int(round(cy + REPAIR_ICON_BOX[1]))
        bx2 = int(round(cx + REPAIR_ICON_BOX[2]))
        by2 = int(round(cy + REPAIR_ICON_BOX[3]))
        h, w = img.shape[:2]
        bx1, by1 = max(0, bx1), max(0, by1)
        bx2, by2 = min(w, bx2), min(h, by2)
        if bx2 - bx1 < 8 or by2 - by1 < 8:        # 校验区被画面边缘切没了 → 不算通过
            self.log("[repair] ⚠️ 图标校验区越界（文字@%.0f,%.0f → 区 (%d,%d)-(%d,%d)）→ "
                     "**不点**（推出来的点没被验证过 = 盲点）" % (cx, cy, bx1, by1, bx2, by2))
            return None
        reg = img[by1:by2, bx1:bx2].astype("int32")
        lum = 0.114 * reg[:, :, 0] + 0.587 * reg[:, :, 1] + 0.299 * reg[:, :, 2]
        share = float((lum < REPAIR_ICON_DARK_LUMA).sum()) / float(lum.size)
        tx = int(round(cx + REPAIR_ICON_DXDY[0]))
        ty = int(round(cy + REPAIR_ICON_DXDY[1]))
        self.log("[repair] 「维修全部」图标定位：文字中心 (%.0f,%.0f) → 目标 (%d,%d)"
                 "｜校验区 (%d,%d)-(%d,%d) 暗像素占比 **%.3f**（下限 %.2f）"
                 % (cx, cy, tx, ty, bx1, by1, bx2, by2, share, REPAIR_ICON_DARK_MIN))
        if share < REPAIR_ICON_DARK_MIN:
            self.log("[repair] ✘ 图标校验**不过**（%.3f < %.2f）→ 那个位置没有圆形图标 → "
                     "**坚决不点**（宁可停手，也不盲点）" % (share, REPAIR_ICON_DARK_MIN))
            return None
        return tx, ty, share

    def _click_repair(self, it, img, label="维修全部"):
        """点「维修全部」的**圆形图标**（不是文字）。返回 `(vfy, sent)`。

        `vfy` = 图标校验过没过（False → 调用方必须停手）；`sent` = 是否**真的**发出了点击
        （`dry=True` 时为 False，但 `vfy` 仍然反映校验结果）。
        """
        t = self._repair_target(it, img)
        if t is None:
            return False, False
        x, y, _ = t
        return True, self._click(x, y, "%s(圆形图标)" % label)

    # ---------------- 弹窗按钮带：二级 OCR（见文件头「第四次」） ----------------
    def _band_ocr(self, dlg_item, img):
        """把弹窗**按钮带**单独裁出来 OCR 一次 —— 补全屏 OCR 漏掉的「确定」。

        为什么需要（2026-09-27 19:24 真机实录）：`OCR_FULLSCREEN` 把 1920x1080 缩到
        1308x736，「确定」在 det 阶段就在阈值边缘，**模态辉光/背景差一点就整个丢框** ——
        老样本读得到 (0.63)、同一天的真机帧读不到，而**字根本不在结果里，没有分数可以放宽**。
        带的位置**由 OCR 出来的「是否花费…」文字框推出**（`DIALOG_BAND_DXDY`），
        所以这不是盲点坐标：它锚在一个**刚刚被 OCR 认出来的框**上。

        返回 `(items, note)`：`items` 的坐标**已换算回整屏**，可直接用于点击；
        `note` 是要打进日志的一行（读到哪些字 / 花了几毫秒 / 带的实际范围）。
        """
        cx, cy = float(dlg_item["cx"]), float(dlg_item["cy"])
        x1 = int(round(cx + DIALOG_BAND_DXDY[0]))
        y1 = int(round(cy + DIALOG_BAND_DXDY[1]))
        x2 = int(round(cx + DIALOG_BAND_DXDY[2]))
        y2 = int(round(cy + DIALOG_BAND_DXDY[3]))
        h, w = img.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(w, x2), min(h, y2)
        if (x2 - x1) < DIALOG_BAND_MIN_SIDE or (y2 - y1) < DIALOG_BAND_MIN_SIDE:
            return [], ("⚠️ 按钮带越界/太小（(%d,%d)-(%d,%d)）→ 不做二级 OCR"
                        % (x1, y1, x2, y2))
        t0 = time.time()
        try:
            res, _ = self.ocr_band(np.ascontiguousarray(img[y1:y2, x1:x2]))
        except Exception as e:                      # OCR 挂了 → 退回全屏结论，别拖垮流程
            return [], "⚠️ 按钮带 OCR 失败：%s" % e
        dt = time.time() - t0
        items = []
        for r in (res or []):
            box = r[0]
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append({"text": r[1], "cx": sum(xs) / 4.0 + x1, "cy": sum(ys) / 4.0 + y1,
                          "x1": min(xs) + x1, "y1": min(ys) + y1,
                          "x2": max(xs) + x1, "y2": max(ys) + y1})
        return items, ("按钮带二级 OCR (%d,%d)-(%d,%d)＝%dx%d｜%.0fms｜读到 %s"
                       % (x1, y1, x2, y2, x2 - x1, y2 - y1, dt * 1000.0,
                          [it["text"] for it in items] or "（无）"))

    def _find_confirm(self, dlg_item, items, img):
        """找弹窗的「确定」：**先按钮带（二级 OCR），再退回全屏**。返回 `(item, src, note)`。

        ★ 优先按钮带而不是全屏：全屏那条路是**概率性**的（见 `_band_ocr` 的头注释），
          而按钮带是**每次都能读到**的那条（两帧实测 score 0.618 / 0.659）。
          先跑稳的、贵的兜底 —— 反过来会让"手气好"变成流程的一部分。
        """
        band, note = self._band_ocr(dlg_item, img) if dlg_item is not None else ([], "无弹窗文字框")
        hit = self._find(band, KEY_CONFIRM, exact=True)
        if hit is not None:
            return hit, "按钮带", note
        hit = self._find(items, KEY_CONFIRM, exact=True)
        if hit is not None:
            return hit, "全屏", note + "｜按钮带没读到 → 退回全屏 OCR 的结果"
        return None, None, note + "｜**两路都没读到「%s」**" % KEY_CONFIRM

    def _wait(self, key, timeout=STEP_TIMEOUT, want=True, exact=False):
        """反复 OCR 直到 `key` 出现（want=True）或消失（want=False）。

        返回 `(ok, items, waited)`。`items` 是**最后一次**的 OCR 结果（诊断要用）。
        """
        t0 = time.time()
        items = []
        while True:
            img = self._grab()
            if img is not None:
                items = self._scan(img)
                if bool(self._find(items, key, exact=exact)) == bool(want):
                    return True, items, time.time() - t0
            if time.time() - t0 >= timeout:
                return False, items, time.time() - t0
            time.sleep(0.1)

    @staticmethod
    def _parse_amount(txt):
        """从 `是否花费6234墨迹修理?` 里抠出金额。抠不出返回 None（不当作 0）。"""
        m = re.search(r"(\d[\d,]*)", txt or "")
        return int(m.group(1).replace(",", "")) if m else None

    # ---------------- 弹窗收尾 ----------------
    def _dismiss_modal(self, items):
        """把确认弹窗**关掉**（上限闸触发时必须做）。

        为什么不直接 return：弹窗是个**模态态**，留在屏幕上时下次启动什么流程都走不了
        （探针会看到「是否花费」、大厅判据被遮），主人还得手动去点。
        优先点「取消」（弹窗左按钮，实测 @(730,620)）；找不到才退到**单击 ESC**
        （`IDV_KEYS["cancel"]="esc"`；注意**长按**才是本项目的急停，单击是游戏内的取消）。
        """
        cancel = self._find(items, KEY_CANCEL, exact=True)
        if cancel:
            self._click_item(cancel, "取消(关掉弹窗)")
            return "取消"
        if self.dry:
            return "dry(没点)"
        self.log("[repair] ⚠️ 弹窗里没看到「%s」→ 用单击 ESC 关（游戏内「取消操作」）" % KEY_CANCEL)
        self.inp.key_tap("esc")
        time.sleep(CLICK_SETTLE)
        return "esc"

    # ---------------- 「点维修全部 → 等弹窗」带重试 ----------------
    def _repair_until_dialog(self, btn):
        """点「维修全部」的**图标** → 等「是否花费」。**没弹窗时不许"推测没东西要修"**。

        返回 `(status, items, note)`，`status ∈ {"dialog", "gone", "novfy", "fail"}`：
            dialog  弹窗到了（`items` 里就有「是否花费」）→ 调用方走"校验金额 → 点确定"
            gone    没弹窗，但重扫发现「维修全部」**自己撤掉了** → 这一下其实生效了
                    （`4_done.png` 实测：修完按钮就没了）→ 按成功收尾，金额记"未知"
            novfy   **图标校验不过**（文字在、但那个位置没有圆图标）→ **一个点击都不发**、停手
            fail    **两次**点完都没弹窗、按钮也还在 → 停手（`failed_at=repair_no_dialog`）

        为什么要"再点一次"：17:34 那次按钮明明在、耐久也不满，点了却没弹窗 ——
        真正的解释（18:0x 主人复盘 + 逐像素复核）是**点错了位置**：点的是文字，
        可点的只有文字上方的圆图标。现在的第一次点击已经改成点图标 + 校验；
        剩下的"没弹窗"候选解释是时序 / 两段式按键，所以**再点一次**（幂等，修复后按钮就没了）。
        """
        # ★ 点击前**自己抓一帧**：调用方手上的 `img` 可能还是上一个界面的（背包是刚打开的）。
        img = self._grab()
        if img is None:
            self._dump([])
            return "fail", [], "抓不到画面（点不了「%s」）" % KEY_REPAIR
        vfy, _sent = self._click_repair(btn, img, "维修全部")
        if not vfy:
            self._save("05_icon_unverified")
            return "novfy", [], ("「%s」文字在 @(%.0f,%.0f)，但它**上方没有圆图标**"
                                 "（图标区校验不过）→ **一个点击都没发**"
                                 % (KEY_REPAIR, btn["cx"], btn["cy"]))
        ok, items, w = self._wait(KEY_DIALOG, timeout=self.step_timeout)
        if ok:
            return "dialog", items, "出现「%s」（等 %.1fs）" % (KEY_DIALOG, w)

        # ── 没弹窗：立刻存帧（旧版就是这里一张都不存 → 事后无从复盘）──
        self._save("05_no_dialog_1")
        self.log("[repair] ⚠️ 点完「%s」%.1fs 内没出现「%s」→ 重扫看这按钮还在不在"
                 % (KEY_REPAIR, self.step_timeout, KEY_DIALOG))
        gone, items2, w2 = self._wait(KEY_REPAIR, timeout=RETRY_RESCAN, want=False, exact=True)
        if gone:
            self.log("[repair] ★ 重扫发现「%s」**已消失**（%.1fs）→ 这一下其实生效了"
                     "（修完按钮自己撤掉；toast 可能已经过去）" % (KEY_REPAIR, w2))
            self._save("05_no_dialog_gone")
            return "gone", items2, ("「%s」已消失（%.1fs）→ 这一下已生效"
                                    % (KEY_REPAIR, w2))

        # 按钮还在 ⇒ 刚才那一下没生效 ⇒ 再点一次
        self._dump(items2)
        self._save("05_no_dialog_2")
        btn2 = self._find(items2, KEY_REPAIR, exact=True) or btn
        self.log("[repair] 「%s」**还在** ⇒ 刚才那一下没生效 → **再点一次**" % KEY_REPAIR)
        img2 = self._grab()
        vfy2, _s2 = self._click_repair(btn2, img2 if img2 is not None else img,
                                       "维修全部(第2次)")
        if not vfy2:
            return "novfy", items2, ("第 2 次点击前图标校验不过（「%s」却还在）→ 停手"
                                     % KEY_REPAIR)
        ok2, items3, w3 = self._wait(KEY_DIALOG, timeout=self.step_timeout)
        if ok2:
            self.log("[repair] ★ 第 2 次点「%s」弹窗出来了（等 %.1fs）" % (KEY_REPAIR, w3))
            return "dialog", items3, "第 2 次点击才弹窗（等 %.1fs）" % w3

        self._dump(items3)
        self._save("05_no_dialog_3")
        return "fail", items3, ("**两次**点「%s」都没弹出「%s」（各等 %.1fs）"
                                % (KEY_REPAIR, KEY_DIALOG, self.step_timeout))

    # ---------------- 零输入探针 ----------------
    def probe(self):
        """**零输入**探针：只 OCR 当前画面，报告"我在哪 + 我会点哪里、什么坐标"。

        用途：真点之前先确认坐标是对的（`tools/lobby_repair.py` 默认就跑这个）。
        返回 `{ok, reason, items, keys, plan, back_arrow}`。
        """
        img = self._grab()
        if img is None:
            return {"ok": False, "reason": "抓不到画面（模拟器没开 / 实例号不对）",
                    "items": [], "keys": {}, "plan": [], "back_arrow": None}
        items = self._scan(img)
        lobby = self._find(items, KEY_LOBBY, exact=True)
        bagtk = self._find(items, KEY_BAGBTN, exact=True)
        bagopen = self._find(items, KEY_BAGOPEN, exact=True)
        rep = self._find(items, KEY_REPAIR, exact=True)
        dlg = self._find(items, KEY_DIALOG)
        succ = self._find(items, KEY_SUCCESS)
        # ★ 「确定」的定位与 `run()` 走**同一条路**（按钮带优先 → 退回全屏），
        #   见文件头「第四次」；探针必须报**真正会点的那一个**，否则探针本身就成了假证据。
        conf, conf_src, conf_note = self._find_confirm(dlg, items, img)
        if dlg is not None:
            self.log("[probe] %s" % conf_note)
            self.log("[probe] 「%s」定位：%s" % (KEY_CONFIRM, conf_src or "**两路都没读到**"))

        plan = []
        icon = None
        if lobby and bagtk:
            plan.append({"what": "①大厅 → 点「背包」按钮",
                         "x": bagtk["cx"], "y": bagtk["cy"]})
        if bagopen and not rep:
            plan.append({"what": "②背包已打开，但**没有「%s」→ 没东西要修**，直接去返回"
                                 % KEY_REPAIR,
                         "x": None, "y": None})
        if rep:
            # ★ 「维修全部」点的是**图标**不是文字 —— 探针必须把这两个点都报出来，
            #   否则"看着像对的"其实点空（17:34 就是这么栽的）。
            t = self._repair_target(rep, img)
            if t is None:
                plan.append({"what": "②背包 → **「%s」图标校验不过 → 一个点击都不会发**"
                                     "（文字@(%.0f,%.0f) 上方没有圆图标）"
                                     % (KEY_REPAIR, rep["cx"], rep["cy"]),
                             "x": None, "y": None})
            else:
                icon = {"x": t[0], "y": t[1], "dark_share": t[2],
                        "text_x": rep["cx"], "text_y": rep["cy"]}
                plan.append({"what": "②背包 → 点「%s」的**圆形图标**（不是文字！）"
                                     % KEY_REPAIR, "x": t[0], "y": t[1]})
        if dlg and conf:
            plan.append({"what": "③弹窗 → 点「确定」（本次花费 %s 墨迹）"
                                 % self._parse_amount(dlg["text"]),
                         "x": conf["cx"], "y": conf["cy"]})
        bw, bh = self._size()
        return {
            "ok": bool(lobby),
            "reason": "" if lobby else "没看到「%s」→ 当前不在大厅" % KEY_LOBBY,
            "items": items,
            "keys": {"lobby(开始推演)": bool(lobby), "bagbtn(背包)": bool(bagtk),
                     "bagopen(随身背包)": bool(bagopen), "repair(维修全部)": bool(rep),
                     "dialog(是否花费)": bool(dlg),
                     "confirm(确定)": bool(conf), "success(修理成功)": bool(succ)},
            "plan": plan,
            "repair_icon": icon,      # 「维修全部」图标落点 + 校验占比（None = 没在背包/校验不过）
            "back_arrow": (int(round(BACK_ARROW_1920[0] * bw / float(REF_W))),
                           int(round(BACK_ARROW_1920[1] * bh / float(REF_H)))),
        }

    # ---------------- 主流程 ----------------
    def run(self):
        """跑完整套。返回 `{ok, steps, failed_at, reason, spent, dry}`。"""
        res = {"ok": False, "steps": [], "failed_at": None, "reason": "",
               "spent": None, "dry": bool(self.dry)}

        def rec(name, ok, note=""):
            res["steps"].append({"name": name, "ok": bool(ok), "note": note})
            self.log("[repair] %s %s%s" % ("✔" if ok else "✘", name,
                                           ("｜" + note) if note else ""))
            return bool(ok)

        def stopped():
            return bool(self.stop_check and self.stop_check())

        def abort(where, why):
            res["failed_at"] = where
            res["reason"] = why
            return res

        # ① 确认在大厅 —— 判据复用 `hud.UiModeReader` 用的那个词
        if stopped():
            return abort("stop", "启动前已急停")
        img = self._grab()
        if img is None:
            rec("①取帧", False, "抓不到画面（模拟器没开 / 实例号不对）")
            return abort("grab", "抓不到画面")
        items = self._scan(img)
        lobby = self._find(items, KEY_LOBBY, exact=True)
        if not lobby:
            rec("①确认在大厅", False, "没看到「%s」→ **一步都不点**" % KEY_LOBBY)
            self._dump(items)
            self._save("01_not_lobby")
            return abort("lobby", "当前不是大厅界面（没有「%s」）" % KEY_LOBBY)
        rec("①确认在大厅", True, "「%s」@ (%.0f,%.0f)"
            % (KEY_LOBBY, lobby["cx"], lobby["cy"]))

        # ② 点「背包」→ 等**背包界面判据**「随身背包」（⚠️ 不能用「维修全部」当判据，见文件头）
        bag = self._find(items, KEY_BAGBTN, exact=True)
        if not bag:
            rec("②找「背包」按钮", False, "大厅底部导航里没有「%s」" % KEY_BAGBTN)
            self._dump(items)
            self._save("02_no_bagbtn")
            return abort("bagbtn", "找不到背包按钮")
        self._click_item(bag, "背包按钮")
        if self.dry:
            res["failed_at"] = "dry"
            res["reason"] = "dry 模式：只验证到第一个点击，后续界面不会变化，故到此为止"
            self.log("[repair·dry] 到此为止（后面每一步都要靠界面真的变化才能走）")
            return res

        ok, items, w = self._wait(KEY_BAGOPEN, exact=True, timeout=self.step_timeout)
        if ok:
            rec("③背包已打开", True, "出现「%s」（等 %.1fs）" % (KEY_BAGOPEN, w))
        else:
            rec("③背包已打开", False,
                "点完「背包」%.1fs 内没出现「%s」 → 背包没打开（或点了没生效）"
                % (self.step_timeout, KEY_BAGOPEN))
            self._dump(items)
            self._save("03_open_bag_fail")
            return abort("open_bag", "背包没打开")

        if stopped():
            return abort("stop", "急停")

        # ③ 「维修全部」在不在？**不在 = 没东西要修**（正常分支，不是故障）——
        #    实测它只在有物品耐久不满时出现，见文件头的逐行比对证据。
        btn = self._find(items, KEY_REPAIR, exact=True)
        if not btn:
            res["spent"] = 0
            rec("④找「维修全部」", True,
                "界面**没有**「%s」→ 没有物品需要维修（实测：全满耐久时该按钮不出现）"
                "→ 跳过维修，直接返回" % KEY_REPAIR)
        else:
            # ★ 「点了没弹窗」的全部处理在 `_repair_until_dialog` 里（含图标校验 + 重扫 + 再点一次）
            st, items, note = self._repair_until_dialog(btn)
            if st == "novfy":
                rec("⑤确认弹窗", False, note + " → **停手**（不盲点、不猜）")
                return abort("repair_icon_unverified", note)
            if st == "fail":
                rec("⑤确认弹窗", False, note + " → **停手**（不猜，界面可能没修）")
                return abort("repair_no_dialog", note)
            if st == "gone":
                res["spent"] = None       # 修了，但没看到金额 → 如实记"未知"，不假记 0
                rec("⑤确认弹窗", True, note + "（金额未捕获 → 如实记『未知』）")
            else:
                # ── 弹窗出现 → 校验金额 → 点「确定」 ──
                line = self._find(items, KEY_DIALOG)
                amt = self._parse_amount(line["text"] if line else "")
                res["spent"] = amt
                self._save("05_dialog")
                # ★ 金额每局不同 → 默认**不设上限**（主人 2026-09-27 18:0x 明确要求）；
                #   传了 max_spend 才卡（见文件头「安全阀」）。
                if (self.max_spend is not None and amt is not None
                        and amt > self.max_spend):
                    rec("⑤确认弹窗", False,
                        "本次要花 **%d 墨迹** > 上限 %d → **绝不点确定**，停手"
                        % (amt, self.max_spend))
                    self._dump(items)
                    self._save("05_spend_cap")
                    how = self._dismiss_modal(items)
                    self.log("[repair] 已用「%s」关掉弹窗 → 界面不留模态态" % how)
                    return abort("spend_cap", "维修花费 %d 超过上限 %d" % (amt, self.max_spend))
                confirm, src, cnote = self._find_confirm(line, items, self._frame)
                self.log("[repair] %s" % cnote)
                if not confirm:
                    rec("⑤确认弹窗", False,
                        "弹窗里找不到精确的「确定」→ 停手（不盲点）｜%s" % cnote)
                    self._dump(items)
                    self._save("05_find_confirm")
                    how = self._dismiss_modal(items)
                    self.log("[repair] 已用「%s」关掉弹窗 → 界面不留模态态" % how)
                    return abort("find_confirm", "弹窗里没有「确定」")
                if src == "按钮带":
                    self._save("05_band_confirm")     # 把「带里确实有确定」这一刻存下来
                rec("⑤确认弹窗", True, "%s；花费 %s 墨迹；「确定」@ (%.0f,%.0f)（定位=%s）"
                    % (note, "?" if amt is None else amt, confirm["cx"], confirm["cy"], src))
                self._click_item(confirm, "确定")
                ok2, items, w2 = self._wait(KEY_SUCCESS, timeout=self.step_timeout)
                if ok2:
                    rec("⑥维修已执行", True, "看到「%s」（等 %.1fs）" % (KEY_SUCCESS, w2))
                else:
                    rec("⑥维修已执行", False,
                        "点完「确定」%.1fs 内没看到「%s」toast → 仍尝试返回收尾"
                        % (self.step_timeout, KEY_SUCCESS))
                    self._save("06_no_success_toast")

        # ④ 等「修理成功」toast 消失（不然它会把返回的点击吃掉）
        if self._find(items, KEY_SUCCESS):
            ok3, items, w3 = self._wait(KEY_SUCCESS, timeout=TOAST_TIMEOUT, want=False)
            self.log("[repair] 等「%s」toast 消失：%s（%.1fs）"
                     % (KEY_SUCCESS, "已消失" if ok3 else "超时仍在 → 照样返回", w3))

        # ⑤ 点左上角返回（唯一写死的坐标，按分辨率等比缩放）→ 校验回到大厅
        if stopped():
            return abort("stop", "急停")
        bw, bh = self._size()
        bx = int(round(BACK_ARROW_1920[0] * bw / float(REF_W)))
        by = int(round(BACK_ARROW_1920[1] * bh / float(REF_H)))
        self._click(bx, by, "左上角返回箭头")
        ok4, items, w4 = self._wait(KEY_LOBBY, exact=True, timeout=self.step_timeout + 1.0)
        if not ok4:
            rec("⑦回到大厅", False, "点返回后 %.1fs 内没看到「%s」→ 可能没点中，需要手动收尾"
                % (self.step_timeout + 1.0, KEY_LOBBY))
            self._dump(items)
            self._save("07_back_fail")
            return abort("back", "点返回后没回到大厅")
        rec("⑦回到大厅", True, "「%s」回来了（等 %.1fs）" % (KEY_LOBBY, w4))

        res["ok"] = True
        self.log("[repair] ★ 维修流程完成｜点击 %d 次｜花费 %s"
                 % (self.n_clicks,
                    "未知" if res["spent"] is None else "%d 墨迹" % res["spent"]))
        return res
