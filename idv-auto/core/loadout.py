# -*- coding: utf-8 -*-
"""准备大厅「道具背包」的**清单检测 + 按序补齐**（用户 2026-09-29 指定）。

═══ 用户原话（需求源头） ═══

    「你写一个检测背包道具是否齐全的程序。准备大厅-背包-购买-检测槽位是否为空-
      购买三个提神嗅盒（注意顺序，槽位为123）-购买一个被遗忘的信仰（槽位4）-
      再购买一个祝祷烟炉-最后购买一个谎言之眼（一共六个，最后两个槽位无要求）」

背景：**撤离失败会把道具全部掉落**（用户：「刚刚你失败了，东西会全部掉落」）
⇒ 每局开跑前要把这 6 件补回来。

═══ 期望清单（槽位语义，每局固定） ═══

    槽 1/2/3 = **提神嗅盒** ×3    ← 用户强调「**注意顺序，槽位为123**」
    槽 4     = **被遗忘的信仰**
    槽 5/6   = **祝祷烟炉** + **谎言之眼**（这两件**槽位无要求**）

═══ 界面链路与实测依据（2026-09-29 夜场 C 班真机） ═══

    备战大厅（`开始推演` 可见）→ 底部导航点「背包」→ 点左侧栏「购买」

  · 大厅 → 背包这条链**已存在**（`core/lobby.py::LobbyRepair` 走它去维修），本模块复用它的
    OCR/点击口径（**先 OCR 认出界面再点 OCR 认出来的框**，绝不盲点 —— 见那个文件的铁律）。
  · **购买页**实拍（`logs/bag_probe/*_2_purchase_*.jpg`）：
      左侧栏 背包/商城▾/**购买**/出售 ｜ 顶部页签 全部·进攻·探索·辅助·最近出售
      商品网格 4×3：名称 + 耐久 + **价格**（提神嗅盒 8000、被遗忘的信仰 20000、祝祷烟炉 4000）
      **右侧 = 随身背包 → 道具背包（6 格）**
  · **购买机制（实测，不是猜的）**：点商品卡片 = **加入购物车**（右侧格子立刻出现道具、
    负重 0.0→1.0kg、底部浮出「**总计购买 💧 金额**」），**墨迹此时还没扣**
    ⇒ **必须再点「总计购买」才真正到手**。
  · **格子填充顺序 = 购买顺序**（所以用户说"注意顺序"：先买 3 个嗅盒 → 正好落在槽 1/2/3）。

═══ 格子判据（实测标定，先扫分布看空档 —— 铁律） ═══

  取每格中心 124×124 的采样块，算 **HSV 饱和度 > 40 的像素占比（"有色%"）**：

      有道具：**37.61%**   ｜   空格子：**0.00 ~ 0.38%**   ⇒ **空档 37.23**（100 倍）
      （旁证：暗像素占比 66.86% vs ≤0.01%；均值 V 91.7 vs 166~188）

  ⇒ 阈值 `colored > 5.0`：离噪声上限（0.38）13 倍、离正样本（37.61）7.5 倍，**不可能误判**。
  ⚠️ 空格子是**纸面**（低饱和、亮），有道具时格子里是**深色卡片 + 图标** ⇒ 反差来自结构本身，
     不是靠某个道具的颜色 —— 换道具也稳。

═══ 坐标 ═══

  **锚定在 OCR 出来的「道具背包」标签上**（不是写死屏幕坐标）—— 换分辨率/改字号不用动代码。
  相对偏移实测（购买页）：列 `-184 / +18 / +220`，行 `+152 / +422`，采样半宽 62。
  ⚠️ 纯背包页（点左侧「背包」而不是「购买」）的布局**不同**（行偏移只有约 +110）
     ⇒ 本模块**只在购买页检测**（用户的流程本来就是"背包-购买-检测"）。
"""
import re
import time

# ---------------------------------------------------------------- 期望清单
# 用户 2026-09-29 指定；槽位语义每局固定（与 `core/sniff.py::SNIFF_SLOTS` 同一套）。
WANT = (
    # ★★★★ 2026-10-21（用户拍板，**购买清单改两件**）：武器放 **1 号位**（手持左键
    #   攻击打怪——「怪不会自己走，遇到怪直接打」，见 `core/fight.py`）；夜视仪
    #   槽位随意（**Alt 独立键启用**，不用切槽位）。**不买嗅盒**（室外负重件，
    #   现在全程室内）。合计 **45000 墨迹/局**（20000 信仰 + 25000 谎言之眼）。
    #   输一局道具全掉 ⇒ 每局补这两件。
    ("1", "被遗忘的信仰"),
    ("2", "谎言之眼"),
)

# 购买页商品价格（实拍 OCR 读数，用于**预算核对**；None = 那一行在屏幕底部没读到）
# ★ 2026-09-29 真机补齐实测：六件合计 **73000 墨迹**（3×8000 嗅盒 + 20000 信仰 + 4000 烟炉）
#   ⇒ 反推「**谎言之眼 = 25000**」（它那一行在屏幕底部，OCR 读不到价格，是**算**出来的）。
SHOP_PRICE = {
    "提灯": 4000, "急救针": 4000, "庇护者之杖": 15000, "被遗忘的信仰": 20000,
    "跃动的嘲弄": 3500, "祝祷烟炉": 4000, "祝祷铃": 6000, "提神嗅盒": 8000,
    "旧日回声": None, "燃烧的怨恨": None, "上膛的猎枪": None, "谎言之眼": 25000,
}
#: 六件套的**标定总价**（历史参考；**2026-10-21 起 WANT 改两件 = 45000**，
#: 见 `WANT` 注释——此项保留只作历史记账，动态价格以购物车核验为准）
WANT_TOTAL_PRICE = 73000       # 历史参考，不作为本次结算金额或动态价格的依据

# 2026-09-30 实拍同一张商品卡：「提神嗅盒」OCR 为「提神嗔盒」。
# 只接受完整名字的这一组等价项，不对其他字、其他商品使用模糊匹配。
ITEM_NAME_ALIASES = {"提神嗅盒": frozenset(("提神嗅盒", "提神嗔盒"))}


def same_item_name(actual, expected):
    actual, expected = str(actual).strip(), str(expected).strip()
    for canonical, aliases in ITEM_NAME_ALIASES.items():
        if expected in aliases:
            return actual in aliases
    return actual == expected


def parse_money_amount(text):
    """只解析完整金额；不把耐久、数量、万单位或 OCR 猜字当成金额。"""
    value = str(text).strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:[,，][0-9]{3})+)", value):
        return None
    return int(value.replace(",", "").replace("，", ""))

# 购买页格子的几何（相对「道具背包」标签中心；实测标定 2026-09-29）
SLOT_DX = (-184, 18, 220)      # 3 列
SLOT_DY = (152, 422)           # 2 行
SLOT_HALF = 62                 # 采样半宽（格子内缩，避开描边）
COLORED_MIN = 5.0              # 「有色%」阈值（空档 37.23，见文件头）
DARK_MIN = 5.0                 # 「暗%」阈值 —— 给**灰色道具**（信仰，有色%仅 4.1）兜底

KEY_LOBBY = "开始推演"
KEY_BAG_NAV = "背包"
KEY_BAG_OPEN = "随身背包"
KEY_PURCHASE = "购买"
KEY_ITEMBAG = "道具背包"
KEY_BUY_ALL = "总计购买"


def slot_centers(anchor):
    """由「道具背包」标签中心推出 6 个格子的中心（顺序 = 槽位 1..6）。"""
    ax, ay = float(anchor[0]), float(anchor[1])
    out = []
    for dy in SLOT_DY:
        for dx in SLOT_DX:
            out.append((int(round(ax + dx)), int(round(ay + dy))))
    return out


def _cell_stats(img, cx, cy, half=SLOT_HALF):
    """格子中心块的 `(有色%, 暗%)`。纯 cv2，**不碰 OCR**，约 0.4ms/格。

    · 有色% = HSV 饱和度 > 40 的占比（彩色道具的特征，空格子 0.00~0.38 / 彩色道具 ~37）；
    · 暗%   = V < 110 的占比（**卡片深色底**的特征，空格子 ≈0 / 有道具卡 ~67）
      —— 这一条是给**灰色道具**（被遗忘的信仰：有色% 只有 4.1）兜底的，见 `read_slots`。
    """
    import cv2
    h, w = img.shape[:2]
    x1, x2 = max(0, cx - half), min(w, cx + half)
    y1, y2 = max(0, cy - half), min(h, cy + half)
    if x2 - x1 < 8 or y2 - y1 < 8:
        return 0.0, 0.0
    hsv = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    n = float(sat.size)
    return (float((sat > 40).sum()) / n * 100.0,
            float((val < 110).sum()) / n * 100.0)


# ════════════════════════════════════════════════════════════════════
# 背包页（左侧「随身背包」）的场景几何 —— 2026-10-21 真机实测标定
# ════════════════════════════════════════════════════════════════════
# ⚠️⚠️ **背包页与购买页是两套完全不同的几何**，虽然两页都有「道具背包」四个字：
#   · 购买页：锚点「道具背包」在**右侧背包区上方**，列 `-184/+18/+220`、行 `+152/+422`；
#   · 背包页：锚点「道具背包」在**左侧面板顶部**（实测 (575.5,290.75)），
#             列 `-180.5/+5/+190.5`、行 `+134.2/+381.2`。
#   ⇒ 用同一套偏移去读另一页，会读出一屏**假读数**（不是报错，是静默读错）。
#     所以读格之前**必须先 `page_kind(items)` 判页**，两页各走各的读数函数。
#
# 标定方法（可复算，见 `.tmp_contour.py` / `.tmp_profile.py`，都在 `logs/_m8.png` 上跑）：
#   ① Canny + 外扩 + findContours，筛 `110~180` 见方、② 对卡片掩膜做列/行投影交叉验证。
# 实测卡片 **140×142**；**列距 185.5**、**行距 247.0**；
#   整页有轻微透视 ⇒ **每列 y 递减 11px、第二行整体右移 13px**，
#   所以必须逐格给偏移，不能"列距 × 列号"（那样最右一列会偏 13px，正好是半个描边）。
BAG_DX = ((-180.5, 5.0, 190.5),          # 第 1 行 3 列
          (-167.5, 18.0, 203.5))         # 第 2 行 3 列（整体右移 13）
BAG_DY = ((134.2, 124.2, 112.2),         # 第 1 行（每列 -11）
          (381.2, 371.2, 360.2))         # 第 2 行
#: 采样半宽：卡片 140 宽 ⇒ 半宽 70，取 50 内缩以避开描边与四角阴影。
#: 实测（`_m8.png`，half=50）有卡 **色 62.85~97.33**、空格 **0.00**，分离度足够。
BAG_HALF = 50
#: 道具名相对**卡片中心**的偏移（实测 10 张仓库卡 + 5 张背包卡，稳定 `(+?, +86)`）。
BAG_NAME_DY = 86.0
#: 名字反推回卡片中心后的匹配容差（行距 247 的一半是 123，取值必须远小于它，
#: 否则会把名字判给上一行 —— 实测名字偏移 86 已占掉一半，容差只能给 55）。
BAG_NAME_TOL = 55.0
#: `_name_score` 的"算同一件"阈值。
BAG_NAME_HIT = 0.6
#: 耐久/数量数字相对**卡片中心**的竖直偏移（实测 `dur_cy - card_cy ≈ -52`）。
#: 推导：卡片中心在道具名上方 `BAG_NAME_DY=86`，数字又印在名字上方约 34
#: ⇒ 相对卡片中心就是 `34 - 86 = -52`（**负 = 上方**）。
#: ⚠️⚠️ 这个判定必须**双侧收紧**（±`DUR_TOL`），否则会串到**上一行**的数字上：
#:   实测上一行数字相对下一行卡片中心恰好也是 `dx≈0, dy≈-52`（两行间距正好一行的偏移），
#:   ⇒ 宽松判据 + "取最近" 仍然会挑错。2026-10-21 真机踩到：槽 1 的小憩闲章抢走
#:   第二行燃烧的怨恨的 `100/100`，导致同名多张时**挑到半耐久那张**。
#:   ⇒ 现在要求**行内唯一命中**（同列同高度只允许一个候选），有歧义就不下结论。
DUR_DY = -52.0         # 数字相对**卡片中心**的竖直偏移（负 = 上方）
DUR_TOL = 20.0         # 双侧容差（行内数字自身抖动 <10px；给 20 仍远小于行距 215）
#: 耐久数字与本卡的横向容差（实测同列对齐，抖动 <8px；取 70 = 卡片半宽）。
DUR_DX = 70.0

KEY_TIDY = "整理"            # 「一键整理」（实测 OCR 掉字读成「键整理」）
KEY_WAREHOUSE = "仓库"        # 右侧仓库标题
DUR_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")   # 耐久/数量「100/100」「47/100」「24/24」
#: 购买页**独有的顶部商品分类页签**（2026-10-21 实测对照两页 OCR 差集得出）。
#: ⚠️ 这三个词是购买页最强的判据：背包页**一个都没有**（差集验证过）。
SHOP_TABS = ("进攻", "探索", "辅助")


def page_kind(items):
    """当前界面是**哪一页**：`'purchase'` / `'bag'` / `None`（认不出）。

    ⚠️⚠️ 判据演进（2026-10-21 真机踩到的坑，两版都错过）：
      · 只判「总计购买」**不够**：那个按钮**只在购物车非空时出现**
        ⇒ 购物车空着时购买页被判成"背包页"，随后的 `read_slots` 用购买页几何读
        背包页的画面 —— 读出来是**一屏假读数**（不是报错，是静默读错）。
      · 判「整理/仓库」也不够：**两页都有**（差集实测：`仓库`、`全部`、`随身背包`、
        `道具背包`、`键整理` 两页同时出现）。
      ⇒ 现在按**优先级**判，且每条都用**差集验证过**的独有特征：
        ① 购买页：`总计购买`（购物车非空）**或** 顶部页签 `进攻/探索/辅助`（恒在）；
        ② 背包页：`随身背包`（**只有**背包页有）或 `一键放入`（只有背包页有）。
      顺序不能颠倒：购买页的右侧也有「道具背包」，先判背包页会把它吞掉。
    """
    txts = [str(it.get("text") or "") for it in (items or [])]
    joined = " ".join(txts)
    if any(KEY_BUY_ALL in t for t in txts) or any(t in joined for t in SHOP_TABS):
        return "purchase"
    if any(KEY_BAG_OPEN in t for t in txts) or any("放入" in t for t in txts):
        return "bag"
    if any(KEY_TIDY in t for t in txts) or any(t.startswith(KEY_WAREHOUSE) for t in txts):
        return "bag"
    return None


def bag_slot_centers(anchor):
    """由背包页「道具背包」标签中心推出 6 格中心（顺序 = 槽位 1..6，**左→右、上→下**）。"""
    ax, ay = float(anchor[0]), float(anchor[1])
    out = []
    for r in range(2):
        for c in range(3):
            out.append((int(round(ax + BAG_DX[r][c])), int(round(ay + BAG_DY[r][c]))))
    return out


def _name_score(name, item):
    """OCR 名字与期望道具名的相似度（0~1）。**只用于同一件道具的容错**。

    为什么不能再走 `same_item_name` 的严格口径：真机 OCR **会掉字**
    （「被遗忘的信仰」→「被遗忘的信」、「一键整理」→「键整理」），
    严格比对把"其实有"判成"没有" ⇒ **重复购买、白花墨迹**
    （2026-10-21 就是这条亏了 25000 墨迹：槽 1/2 里都是谎言之眼，`check` 却只数占用）。
    ⇒ 口径 = 期望名的**字命中比例**（「被遗忘的信」对「被遗忘的信仰」= 5/6 = 0.83）。
    ⚠️ 仍然**不跨道具**（实测对照组）：「上膛的猎枪」对「被遗忘的信仰」= 1/6 = 0.17、
       「小憩闲章」对「谎言之眼」= 0/4 = 0 —— 离阈值 0.6 很远。
    """
    name, item = str(name or "").strip(), str(item or "").strip()
    if not name or not item:
        return 0.0
    if same_item_name(name, item):
        return 1.0
    return float(sum(1 for ch in item if ch in name)) / float(len(item))


def read_bag_slots(img, items=None, scan=None):
    """读**背包页**左侧「随身背包」6 格。返回 `{anchor, slots, n_occupied, free, reason}`。

    `slots` 与 `read_slots` 同形（`n/cx/cy/colored/dark/occupied/name`），可直接喂 `plan_bag`。

    ★ 三个判据与购买页同源（像素 + OCR），**没有新增阈值**：
        ① `colored > COLORED_MIN`（彩色道具）② `dark > DARK_MIN`（灰道具的深色卡片底）
        ③ 名字非空（OCR 读到格子里的字）
    ⚠️ 名字的归属**不能**用"名字落在格子矩形内"：名字中心在卡片中心下方 86px，
       而行距 247 ⇒ 名字其实**落在下一格的矩形里**。所以先按 `(0, -BAG_NAME_DY)`
       反推回卡片中心，再按距离归格（容差 `BAG_NAME_TOL`）。
    """
    if items is None:
        if scan is None:
            from . import hud
            ocr = hud.get_ocr(hud.OCR_FULLSCREEN, log=None)

            def scan(im):
                res, _ = ocr(im)
                out = []
                for r in (res or []):
                    box, txt = r[0], r[1]
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    out.append({"text": txt, "cx": sum(xs) / 4.0, "cy": sum(ys) / 4.0})
                return out
        items = scan(img)

    anchor = None
    for it in items:
        if it["text"] == KEY_ITEMBAG:
            anchor = (it["cx"], it["cy"])
            break
    if anchor is None:
        return {"anchor": None, "slots": [], "n_occupied": 0, "free": 0,
                "reason": "整屏 OCR 里没有「%s」→ 不在背包页？" % KEY_ITEMBAG}

    slots = []
    for i, (cx, cy) in enumerate(bag_slot_centers(anchor)):
        colored, dark = _cell_stats(img, cx, cy, half=BAG_HALF)
        slots.append({"n": i + 1, "cx": cx, "cy": cy,
                      "colored": round(colored, 2), "dark": round(dark, 2),
                      "occupied": bool(colored > COLORED_MIN or dark > DARK_MIN),
                      "name": None})

    skip = (KEY_ITEMBAG, KEY_BAG_OPEN, KEY_WAREHOUSE, KEY_TIDY)
    slot_hits = {s["n"]: [] for s in slots}
    for it in items:
        txt = str(it.get("text") or "").strip()
        if not txt or txt in skip or DUR_RE.match(txt):
            continue
        ry = float(it["cy"]) - BAG_NAME_DY
        best, bd = None, None
        for s in slots:
            d = ((float(it["cx"]) - s["cx"]) ** 2 + (ry - s["cy"]) ** 2) ** 0.5
            if bd is None or d < bd:
                best, bd = s, d
        if best is not None and bd <= BAG_NAME_TOL:
            slot_hits[best["n"]].append(it)
    for s in slots:
        hits = slot_hits.get(s["n"]) or []
        if hits:
            hits.sort(key=lambda it: (float(it["cx"]), float(it["cy"])))
            # 读到名字 = 一定有卡片（像素判据偶尔失效时用名字兜底，方向与购买页一致）；
            # 长名字跑马灯会被 OCR 拆成多段（如「忘的信仰」+「祁」），按坐标横向拼接防截断。
            s["name"] = "".join(str(it.get("text") or "").strip() for it in hits)
            s["occupied"] = True

    return {"anchor": anchor, "slots": slots,
            "n_occupied": sum(1 for s in slots if s["occupied"]),
            "free": sum(1 for s in slots if not s["occupied"]), "reason": ""}


def read_warehouse(items, x_min=1000, y_min=300, y_max=800):
    """读仓库（右侧）当前页的道具卡片：`[{"name","cx","cy","dur","full"}]`。

    ★ 不从硬坐标推卡片，而是**从 OCR 名字反推卡片中心**（`cy - BAG_NAME_DY`）——
      仓库是全屏网格，翻页/滚动后行列会变，硬坐标必错（实测列距 158、行距 215，
      每列 y 递减 8px，本身就是透视，不能"网格 × 索引"）。
    ★ `full` = 耐久/数量是满的（如 `100/100`）。**同名多张时优先满耐久的那张**
      （夜视仪/武器都是耗材，半耐久的撑不到局末）；读不到耐久时 `full=False`，
      仍可被选中（只是排在满耐久之后）。

    ⚠️⚠️ 耐久数字画在卡片的**上方**（实测 `dur_cy - name_cy ≈ -86`），所以归属判定
      不能只看"在卡片中心上方"——**上一行的道具名也在这个位置**。
      2026-10-21 实机踩到：槽 1 的「小憩闲章」(1091,379) 抢走了第二行「燃烧的怨恨」
      的 `100/100`(1071,456)，于是燃烧的怨恨被读成"读不到耐久"、小憩闲章被读成"满耐久"。
      真机后果：**同名多张时会挑错那张**（挑到半耐久的，撑不到局末）。
      ⇒ 判据改成：耐久必须在**本卡名字上方** `DUR_UP`（实测 86±8），且横向对齐；
        多个候选时取**最近**的那个（而不是"第一个命中"）。
    """
    items = list(items or [])
    cards = []
    for it in items:
        cx, cy = float(it["cx"]), float(it["cy"])
        if cx < x_min or not (y_min <= cy <= y_max):
            continue
        txt = str(it.get("text") or "").strip()
        if not txt or DUR_RE.match(txt):
            continue                      # 耐久数字属于**上方**那张卡，不是新卡片
        cards.append({"name": txt, "cx": int(round(cx - 6)), "cy": int(round(cy - BAG_NAME_DY)),
                      "dur": None, "full": False})
    dur = [it for it in items if DUR_RE.match(str(it.get("text") or "").strip())]
    for card in cards:
        # ⚠️ **行内唯一命中**才算数：上一行的数字相对本行卡片中心恰好也是
        #    `dx≈0, dy≈-52`（两行间距 = 一行偏移）⇒ 只要有**两个以上**候选落进窗口，
        #    分不清是谁的，就**不下结论**（`full=False`）。宁可"不知道"，
        #    也不要猜错 —— 猜错会让同名多张时挑到半耐久那张。
        hits = []
        for it in dur:
            dy = float(it["cy"]) - card["cy"]
            if abs(float(it["cx"]) - card["cx"]) > DUR_DX:
                continue
            if not (DUR_DY - DUR_TOL <= dy <= DUR_DY + DUR_TOL):
                continue
            hits.append(it)
        if len(hits) == 1:
            m = DUR_RE.match(str(hits[0]["text"]).strip())
            card["dur"] = str(hits[0]["text"]).strip()
            card["full"] = (m.group(1) == m.group(2))
    return cards


def _prefer_full(cands):
    """同名多张时挑一张：**满耐久优先**，其次按阅读顺序（上→下、左→右）。"""
    return sorted(cands, key=lambda w: (not w.get("full"), w["cy"], w["cx"]))[0]


def _spare_slots(by_n, targets):
    """"可以收回仓库"的槽（装着**不是清单里任何一件**的东西；收回不销毁，只是进仓库）。

    从**最大槽号**往回收：尽量不动清单要用的那几格，也尽量不动槽 1~4
    （用户原话「前四个槽位为物品栏可显示」，槽 5/6 只在 TAB 里可见 —— 拿它们当缓冲代价最小）。
    """
    return [n for n in sorted(by_n, reverse=True)
            if by_n[n]["occupied"]
            and not any(_name_score(by_n[n]["name"], it) >= BAG_NAME_HIT
                        for _, it in targets)]


def missing_items(want=WANT, slots=None):
    """清单里**背包中根本没有**的那几件（**集合语义，不看槽位顺序**）。

    ★ 为什么需要它，以及它与 `check()` 的分工（这层分工是 2026-10-21 理清的）：
      · `check()`      —— "**顺序对不对**"。槽位是用户指定的语义（槽1=武器…）
                          ⇒ 能发现串位；发现不了就会"按固定槽位切武器切到夜视仪"。
      · `missing_items()` —— "**东西在不在**"。购买只是把道具塞进第一个空槽，
                          落点不由我们决定 ⇒ 拿顺序当**结算门槛**会把该结的账拦死。
      两者都是真需求，混用任何一方都会出错（历史上两侧都出过错）。
    """
    names = [(s or {}).get("name") for s in (slots or []) if (s or {}).get("occupied")]
    out = []
    for _, item in want:
        if not any(_name_score(nm, item) >= BAG_NAME_HIT for nm in names):
            out.append(item)
    return out


def _clear_extra_on():
    """是否清空清单外的槽位（`config.LOADOUT["clear_extra"]`，默认 True，D006 可回退）。

    ★ 用户 2026-10-21 拍板的**真实理由**（原话 + 随后澄清）：
      「你槽位都带满了，你只需要带前面两个就行了，其他撤掉」；
      「我这里的'带了也出不来，浪费了'的意思是，**目前我们脚本还不具备跑完一局的能力**，
        你带进去不就浪费了吗」
      ⇒ 不是游戏机制限制，是**当前脚本还跑不完一局** ⇒ 大概率失败、道具全掉
        ⇒ 多带一件就是白亏一件。
    ⚠️ 全链路跑通后应改回 False（那时多带才有意义）。
    """
    try:
        import config as _cfg
        return bool((getattr(_cfg, "LOADOUT", {}) or {}).get("clear_extra", True))
    except Exception:
        return True


def plan_bag(want=WANT, slots=None, warehouse=None, clear_extra=None):
    """算**下一拍**该做的动作（**纯函数，一个输入都不发**）。

    返回 `{stage, ok, reclaims, adds, moves, missing, unknown, reason}`：
      · `stage="done"`    —— 已达标（槽 1/2 就位）；
      · `stage="reclaim"` —— `reclaims=[槽号…]`：点这些格里的道具 = **收回仓库**（免费、不销毁）；
      · `stage="add"`     —— `adds=[{"name","cx","cy"}…]`：点仓库卡片 = **加入随身背包**（免费）；
      · `stage="move"`    —— `moves=[(src, dst)…]`：**拖拽交换**（实测拖 A→B 就是互换）；
      · `stage="stop"`    —— 认不准 → 停手，`reason` 说明原因。

    ★★ 为什么**一次只做一类**动作：每一类都会**改变下一拍的读数**
      （收回让槽变空、加购自动填**第一个**空槽、拖拽交换两个格），
      一次算完必然与真实结果对不上 —— 这是真机实测出来的，不是保守估计。
    ★★ 为什么"收名字读不出的格"排在"补货"**前面**：那格里可能**正是**要补的那件；
      看不见名字就再买一份 = **重复花钱**（2026-10-21 谎言之眼重复买 25000 墨迹，
      根因就是"只判占用、不判身份"）。收回仓库是**免费**的，所以先收再按名字补，
      既消掉身份盲区，又不多花一分钱。
    ★★ 为什么"仓库里有的先补"排在"去买"前面：先买后补 = 白花墨迹；
      而且 6 格满了以后买来的东西**根本没地方放**（购买只填第一个空槽）。
    """
    slots = list(slots or [])
    warehouse = list(warehouse or [])
    targets = [(int(n), str(it)) for n, it in want]
    out = {"stage": "stop", "ok": False, "reclaims": [], "adds": [], "moves": [],
           "missing": [], "unknown": [], "reason": ""}
    by_n = {s["n"]: s for s in slots}
    if len(by_n) != 6:
        out["reason"] = "只读到 %d 个格子（应为 6）→ 不猜坐标" % len(by_n)
        return out

    # ① 有卡片但**读不出名字** → 先收回仓库（免费，且消除身份盲区）
    unknown = [n for n in sorted(by_n) if by_n[n]["occupied"] and not by_n[n].get("name")]
    if unknown:
        out.update(stage="reclaim", reclaims=unknown, unknown=unknown,
                   reason="槽 %s 有卡片但读不出名字 → 先收回仓库（免费），再按名字补"
                          % unknown)
        return out

    # ② 已有道具的身份 → 槽号（同名多份取**最小**槽号）
    where = {}
    for n in sorted(by_n):
        s = by_n[n]
        if not s["occupied"]:
            continue
        for _, item in targets:
            if item not in where and _name_score(s["name"], item) >= BAG_NAME_HIT:
                where[item] = n

    # ③ 分类：**仓库里有的**（免费补）与**仓库里没有的**（只能去买）
    adds, unavailable = [], []
    for _, item in targets:
        if item in where:
            continue
        cands = [w for w in warehouse if _name_score(w.get("name"), item) >= BAG_NAME_HIT]
        if cands:
            adds.append(_prefer_full(cands))
        else:
            unavailable.append(item)
    # ③a 先补仓库里有的（**免费**）
    if adds:
        free = [n for n in sorted(by_n) if not by_n[n]["occupied"]]
        if len(free) < len(adds):
            spare = _spare_slots(by_n, targets)
            need = len(adds) - len(free)
            if len(spare) < need:
                out["reason"] = ("空槽 %d 个、可收回的闲置道具 %d 格 → 放不下要补的 %d 件，停手"
                                 % (len(free), len(spare), len(adds)))
                return out
            out.update(stage="reclaim", reclaims=spare[:need],
                       reason="空槽 %d < 要补 %d 件 → 先收回槽 %s 的闲置道具（免费）"
                              % (len(free), len(adds), spare[:need]))
            return out
        out.update(stage="add", adds=adds,
                   reason="缺 %s → 点仓库卡片加入随身背包（免费）"
                          % [w["name"] for w in adds])
        return out

    # ③b 仓库里也没有 ⇒ **要先腾出空槽才买得进来**（购买只会填第一个空槽）。
    #     ⚠️ 6 格全满还去买 = 钱花了、东西进不来（真机实测：格子占用数不 +1 ⇒ 停手）。
    if unavailable:
        free = [n for n in sorted(by_n) if not by_n[n]["occupied"]]
        if len(free) < len(unavailable):
            spare = _spare_slots(by_n, targets)
            need = len(unavailable) - len(free)
            if len(spare) < need:
                out["reason"] = ("空槽 %d 个、可收回的闲置道具 %d 格 → 买来的 %d 件放不下，停手"
                                 % (len(free), len(spare), len(unavailable)))
                return out
            out.update(stage="reclaim", reclaims=spare[:need],
                       reason="买之前先腾空槽：收回槽 %s 的闲置道具（免费，进仓库不销毁）"
                              % spare[:need])
            return out
        out.update(stage="stop", missing=unavailable,
                   reason="仓库里没读到 %s → 必须去买（空槽已够）" % unavailable)
        return out

    # ④ 排序：**选择排序**（每次交换后前缀保持正确；拖拽 = 交换，真机实测）
    cur = {n: (by_n[n]["name"] if by_n[n]["occupied"] else None) for n in sorted(by_n)}
    moves = []
    for want_n, item in targets:
        src = next((n for n in sorted(cur)
                    if cur[n] and _name_score(cur[n], item) >= BAG_NAME_HIT), None)
        if src is None:
            out["missing"] = [item]
            out["reason"] = "补完之后仍找不到「%s」→ 停手" % item
            return out
        if src == want_n:
            continue
        moves.append((src, want_n))
        cur[want_n], cur[src] = cur[src], cur[want_n]
    if moves:
        out.update(stage="move", moves=moves,
                   reason="→ ".join("拖 槽%d→槽%d" % m for m in moves))
        return out

    # ⑤ **清掉清单外的多余道具**（用户 2026-10-21 拍板，原话：
    #    「你槽位都带满了，你只需要带前面两个就行了，其他撤掉，带了也出不来，浪费了」，
    #    随后澄清：「我这里的'带了也出不来，浪费了'的意思是，目前我们脚本还不具备
    #    跑完一局的能力，你带进去不就浪费了吗」）
    #    ⇒ **真实理由**：脚本目前还跑不完一局（大概率失败收场，而**输一局道具全掉**，
    #      见 `core/loadout.py` 文件头的用户 ground truth）⇒ 多带一件就是白亏一件。
    #      清单只要槽 1/2 两件，槽 3~6 空着最省。
    #    ⚠️ 等全链路（完整跑完一局 + 成功结算）跑通后，多带才有意义；
    #      在那之前**默认清空**，由 `config.LOADOUT["clear_extra"]` 控制（D006 可回退）。
    #    ⚠️ 这一步必须排在**排序之后**（否则可能把还要用的道具收走）、
    #      且要在"已经就位"之后才做 —— 先保证必需品齐，再清多余的。
    #    ⚠️ 收回仓库是**免费且不销毁**的（道具进仓库，不是丢掉），所以这一步零风险。
    extra = [n for n in sorted(cur) if cur[n] and n > len(targets)]
    if extra and (clear_extra or (clear_extra is None and _clear_extra_on())):
        out.update(stage="reclaim", reclaims=extra,
                   reason="槽 %s 里的 %s 是清单外的（现在跑不完一局，多带 = 白亏）"
                          "→ 收回仓库（免费，不销毁）"
                          % (extra, [cur[n] for n in extra]))
        return out

    out.update(stage="done", ok=True, final=cur,
               reason="槽 1/2 已就位、清单外槽位已清空（只带必需的两件）")
    return out


def read_slots(img, items=None, scan=None):
    """读购买页右侧「道具背包」6 个格子。返回 `{anchor, slots, n_occupied}`。

    `slots` = `[{"n":1..6, "cx","cy", "colored", "occupied", "name"}]`
      · `occupied` = **多信号投票**（见下）—— 单靠"有色%"会漏掉**灰色道具**；
      · `name` 从 OCR 里补（落在该格矩形内的文字）。

    ⚠️⚠️ **判据为什么要投票（2026-09-29 真机踩到的真坑）**：
      「**被遗忘的信仰**」的图标是**灰色法杖**（低饱和）——它的"有色%"只有 **4.1**，
      低于彩色道具的阈值（嗅盒 37.6）⇒ 单看有色% 会把它判成**空格子**。
      真机后果：程序以为没买上、停手不结算（其实购物车里已经有它了，总计 44000）。
      ⇒ 现在的判据 = **任一命中即算有道具**：
          ① `colored > COLORED_MIN`（彩色道具，空档 37.23）
          ② `dark > DARK_MIN`（卡片深色底 —— 灰道具也带深色卡片）
          ③ `name` 非空（OCR 读到格子里的名字/耐久数字；空格子是纯纸面，一个字都没有）
      三条都是**便宜的像素/已有 OCR**，不额外花钱。
    """
    if items is None:
        if scan is None:
            from . import hud
            ocr = hud.get_ocr(hud.OCR_FULLSCREEN, log=None)

            def scan(im):
                res, _ = ocr(im)
                out = []
                for r in (res or []):
                    box, txt = r[0], r[1]
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    out.append({"text": txt, "cx": sum(xs) / 4.0, "cy": sum(ys) / 4.0})
                return out
        items = scan(img)

    anchor = None
    for it in items:
        if it["text"] == KEY_ITEMBAG:
            anchor = (it["cx"], it["cy"])
            break
    if anchor is None:                     # 兜底：没有标签就报"认不出"，绝不猜坐标
        return {"anchor": None, "slots": [], "n_occupied": 0,
                "reason": "整屏 OCR 里没有「%s」→ 不在购买页？" % KEY_ITEMBAG}

    slots = []
    for i, (cx, cy) in enumerate(slot_centers(anchor)):
        colored, dark = _cell_stats(img, cx, cy)
        raw_hits = [
            it for it in items
            if abs(it["cx"] - cx) <= SLOT_HALF + 20
            and abs(it["cy"] - cy) <= SLOT_HALF + 40
            and str(it.get("text") or "").strip()
            and it.get("text") != KEY_ITEMBAG
        ]
        name_hits = [it for it in raw_hits
                     if not DUR_RE.match(str(it.get("text") or "").strip())]
        if name_hits:
            # 长道具名跑马灯会被 OCR 切成两框（如「忘的信仰」+「祁」/「信仰」+「被遗」），
            # 按从左到右拼接完整字段，避免后框覆盖前框导致误判缺件。
            name_hits.sort(key=lambda it: (float(it["cx"]), float(it["cy"])))
            name = "".join(str(it["text"]).strip() for it in name_hits)
        elif raw_hits:
            name = str(raw_hits[-1]["text"]).strip()
        else:
            name = None
        occupied = bool(colored > COLORED_MIN or dark > DARK_MIN or name)
        slots.append({"n": i + 1, "cx": cx, "cy": cy, "colored": round(colored, 2),
                      "dark": round(dark, 2), "occupied": occupied, "name": name})
    return {"anchor": anchor, "slots": slots,
            "n_occupied": sum(1 for s in slots if s["occupied"]), "reason": ""}



def check(want=WANT, slots=None, strict=None, clear_extra=None):
    """把实测格子与期望清单比对，返回 `{ok, missing, extra, detail}`。

    ⚠️ **顺序即槽位**：用户的口径是"按顺序放"。所以这里是**逐格比对**，
       不是"背包里有没有这件道具"的集合比对 —— 顺序错了也要报出来。

    ★★★ 2026-10-21 修的**真金白银 bug**（本班亏损 25000 墨迹）：
      原来槽 1~4 只判 `occupied`，**从不看名字** —— 于是"槽 1/2 里都是谎言之眼"
      （上一局遗留、顺序全错）被判成"齐全"，`check` 报 ok ⇒ 不再补、直接开局；
      更糟的是它让**串位永远发现不了**。实测代价：重复买了一份谎言之眼（25000 墨迹）。
      ⇒ 现在槽 1~4 也**按名字**比对（`_name_score` 容错掉字），并且"名字对不上"
      算**缺**（`missing` 里带 `got` 说明实际是什么）。

    `strict` 口径（D006 可回退）：
      · `None` → 取 `config.LOADOUT["strict_slots"]`（默认 True）；
      · `False` → 退回旧行为（**只判占用**），用于"OCR 整页读不出名字"的极端兜底。
    ⚠️ `strict=False` 只是**让步于读数**，不是"不查名字更准" —— 旧行为才是亏钱的那个。
    """
    if strict is None:
        try:
            import config as _cfg
            strict = bool((getattr(_cfg, "LOADOUT", {}) or {}).get("strict_slots", True))
        except Exception:
            strict = True
    slots = slots if slots is not None else []
    by_n = {s["n"]: s for s in slots}
    detail, missing = [], []
    # ① 槽 1~4：**逐格**（顺序有意义，且**必须核身份**）
    for slot_name, item in want[:4]:
        n = int(slot_name)
        s = by_n.get(n)
        have = s["occupied"] if s else False
        got_name = (s or {}).get("name")
        hit = bool(got_name) and _name_score(got_name, item) >= BAG_NAME_HIT
        detail.append({"slot": n, "want": item, "occupied": have, "name": got_name,
                       "match": None if not got_name else hit})
        if not have:
            missing.append({"slot": n, "item": item})
        elif strict and got_name and not hit:
            # 占着，但装的是别的东西（含"上一局遗留串位"）⇒ 算缺，促发重排
            missing.append({"slot": n, "item": item, "got": got_name})
    # ② 槽 5~6：那两件**无顺序要求**（用户原话）→ 有就行。
    # ★★ 关键取舍（2026-09-29 回归抓到的真问题）：**不要**用名字做"缺不缺"的唯一判据 ——
    #   实测 OCR **会掉字**（"提神嗅盒"读成"提神盒"、"被遗忘的信仰"读成"被遗忘的信"），
    #   按名字精确匹配会把"其实有"判成"缺" ⇒ **重复购买、白花墨迹**（还可能把槽位买串）。
    #   ⇒ 两份都读到名字时**严格校验**（顺带能发现"串位"）；只要有一份读不到，
    #     就退化成**只数占用格子数**（购买顺序 = 填充顺序，实测 ⇒ 按 WANT 顺序补不会串）。
    tail_want = [it for _, it in want[4:]]
    n_tail = len(want) - 4
    tail_occupied = [n for n in (5, 6) if by_n.get(n, {}).get("occupied")]
    names_tail = [by_n.get(n, {}).get("name") or "" for n in (5, 6)]
    if all(names_tail) and len(tail_occupied) == n_tail:
        pool = list(names_tail)                     # 都读到了 → 严格比对（含串位）
        for item in tail_want:
            hit = None
            for nm in pool:
                if item in nm or nm in item:        # 容错：OCR 可能只读到一部分
                    hit = nm
                    break
            if hit is not None:
                pool.remove(hit)
            else:
                missing.append({"slot": None, "item": item})
    else:
        for k, item in enumerate(tail_want):
            if k >= len(tail_occupied):
                missing.append({"slot": None, "item": item})
    # ③ **多余**：清单只占前 `len(want)` 格，更靠后的格子里有东西就是纯浪费。
    #    ★★ 用户 2026-10-21 拍板（原话）：
    #      「你槽位都带满了，你只需要带前面两个就行了，其他撤掉，带了也出不来，浪费了」
    #      随后澄清：「我这里的'带了也出不来，浪费了'的意思是，**目前我们脚本还不具备
    #      跑完一局的能力**，你带进去不就浪费了吗」
    #    ⇒ **真实理由不是游戏机制，是当前脚本还跑不完一局**：大概率失败收场，
    #      而**输一局道具全掉** ⇒ 多带一件就是白亏一件。
    #    ⇒ 槽 3~6 的占用**不算达标**，报在 `extra` 里（由 `plan_bag` 收回仓库，免费不销毁）。
    #    ⚠️ 等全链路跑通（完整一局 + 成功结算）后，这条口径可以放开
    #      —— `config.LOADOUT["clear_extra"]` 是那个开关（D006 可回退）。
    extra = [{"slot": n, "name": (by_n.get(n) or {}).get("name")}
             for n in sorted(by_n)
             if n > len(want) and (by_n.get(n) or {}).get("occupied")]
    if clear_extra is None:
        clear_extra = _clear_extra_on()
    if not clear_extra:
        extra = []          # 关掉清理口径时，"多余"不算不达标（D006 回退）
    return {"ok": not missing and not extra, "missing": missing, "extra": extra,
            "detail": detail,
            "n_occupied": sum(1 for s in slots if s["occupied"])}



# ════════════════════════════════════════════════════════════════════
# 补齐（点商品卡片 → 加入购物车 → 点「总计购买」结算）
# ════════════════════════════════════════════════════════════════════
#: 商品网格里 x 的上界 —— 用来把「商品卡片上的名字」与「右侧背包格子里的名字」分开
#: （同一个「提神嗅盒」在两边都会出现，实测商品区 x≈312~1013、背包区 x≈1370~1572）。
SHOP_X_MAX = 1150

# 商店扩容后「全部」首屏仅能展示 12 件，谎言之眼等会被顶出首屏：
# 先按推荐分类页签切换查找（零滚动、秒切），再降级到「全部」拖拽向下滚动补找。
SHOP_ITEM_TABS = {
    "被遗忘的信仰": ("进攻", "全部", "探索", "辅助"),
    "谎言之眼": ("探索", "辅助", "进攻", "全部"),
    "提神嗅盒": ("探索", "辅助", "全部"),
    "祝祷烟炉": ("辅助", "探索", "全部"),
}
DEFAULT_SHOP_BROWSE_TABS = ("探索", "进攻", "辅助", "全部")
SHOP_SCROLL_START = (660, 820)
SHOP_SCROLL_END = (660, 320)
SHOP_SCROLL_MS = 550

STEP_TIMEOUT = 8.0
CLICK_SETTLE = 0.55


class BagArranger:
    """**开局前背包摆位**：把随身背包按清单摆好（**不发一分钱**，全部是免费操作）。

    ═══ 用户 2026-10-21 亲口讲的界面机制（本类的需求源头，逐条对应实现） ═══

      「背包-看左侧槽位和顺序-点击该道具可收回背包-拖动该道具可改变位置-
        右侧界面的仓库有三个分类：全部、道具、辞章。你要选中道具-
        每个道具都有图标+文字可以供你识别，从仓库-道具里可以点击对应道具加入随身背包-
        加入完毕后再按照顺序在随身背包里拖拽物品调整即可（从左到右、从上到下的顺序）
        前四个槽位为物品栏可显示，后两个槽位进入游戏则只会在TAB背包的道具栏显示」

    ① 点随身背包里的道具 = **收回仓库**（不是销毁，免费）；
    ② 拖动道具 = **改变位置**（实测是**两格互换**，不是插入，见 `plan_bag` 的选择排序）；
    ③ 仓库有「全部/道具/辞章」三个分类 ⇒ 必须**先选中「道具」**，否则辞章混进来；
    ④ 点仓库道具 = **加入随身背包**（自动填第一个空槽，免费）；
    ⑤ 顺序 = **从左到右、从上到下**（= 槽 1..6）；
    ⑥ 前 4 格在物品栏可见、后 2 格只在 TAB 物品栏 ⇒ 槽 1~4 语义更硬。

    ═══ 为什么这件事必须做（不是"锦上添花"） ═══
    实测（`logs/_cf.png`，真机局内物品栏）：槽1=谎言之眼、槽2=谎言之眼、
    槽3=被遗忘的信仰、槽4=空 —— 而 `_arm_weapon` 按的是**固定槽 1**
    ⇒ 开局"切武器"实际切到**夜视仪**，遇到怪时左键不是攻击。
    也就是说：**槽位顺序是上一局的遗留状态，不是配置能保证的**；
    只有开局前真的把它摆好（本类），`_arm_weapon` 按固定槽位才有意义。

    ═══ 安全口径（照抄 `LobbyRepair` / `LoadoutFiller` 的铁律） ═══
      · 先 OCR 认出界面才点，认不出立刻停手 + 存帧 + dump，**绝不猜坐标**；
      · 每一步动作后**重新读数**再决策（`plan_bag` 每次只算一类动作，理由见那里）；
      · `dry=True` → 一个输入都不发，只报计划；
      · 循环上限 `MAX_STEPS` 防"读数抖动 → 无限收/放"。
    """

    MAX_STEPS = 24          # 单局最多动作数（实测一次达标只需 2~6 个动作）
    SETTLE = 0.55           # 点击后等界面
    DRAG_MS = 700           # 拖拽总时长：太快会被读成"点击"（= 收回仓库！），太慢会超时
    KEY_TAB_ITEMS = "道具"

    def __init__(self, cap, inp, log=print, dry=False, evid_dir=None, step_timeout=STEP_TIMEOUT):
        from . import lobby as _lobby
        self.cap = cap
        self.inp = inp
        self.log = log
        self.dry = dry
        self.evid_dir = evid_dir
        self.step_timeout = float(step_timeout)
        self.lr = _lobby.LobbyRepair(cap, inp, log=log, dry=dry, evid_dir=evid_dir,
                                     step_timeout=step_timeout)
        #: 是否**真的发过输入**。收尾要用它决定"要不要去点返回箭头"——
        #: 没动过界面却去点一下，会在大厅里把界面点歪（`LoadoutFiller.run` 的 finally 依赖它）。
        self.touched = False

    # ---------- 基础 ----------
    def _scan(self, img=None):
        img = self.lr._grab() if img is None else img
        return img, self.lr._scan(img)

    def _read(self, img, items):
        """读**当前页**的背包 6 格（两页几何不同，必须先判页）。"""
        kind = page_kind(items)
        if kind == "bag":
            return read_bag_slots(img, items=items), kind
        if kind == "purchase":
            return read_slots(img, items=items), kind
        return None, kind

    def _tap(self, x, y, label):
        self.touched = self.touched or not self.dry
        return self.lr._click(x, y, label)

    def _drag(self, src, dst, label):
        """拖拽 `src → dst`（**实测 = 两格互换**）。`dry` 不发输入。"""
        if self.dry:
            self.log("[arrange·dry] 会拖 %s (%d,%d)→(%d,%d)"
                     % (label, src[0], src[1], dst[0], dst[1]))
            return False
        self.log("[arrange] 拖拽 %s (%d,%d)→(%d,%d)" % (label, src[0], src[1], dst[0], dst[1]))
        self.touched = True
        # ⚠️ 参数名是 `total_ms`（不是 `duration`）—— 真机踩过 `TypeError`
        self.inp.drag((src[0], src[1]), (dst[0], dst[1]), total_ms=self.DRAG_MS)
        time.sleep(self.SETTLE + 0.25)
        return True

    # ---------- 导航 ----------
    def _ensure_bag_page(self):
        """进背包页并**选中仓库「道具」分类**。返回 `(ok, img, items, reason)`。

        ★ 三条入场路径（按当前页分流，**每步都重新 OCR 判页**，不猜）：
          ① 已在背包页 → 只补一次「道具」分类点击；
          ② 在购买页   → 点**左侧栏**「背包」标签换页（实测 @(66,258)）；
          ③ 在大厅     → 点**底部导航**「背包」（`cy >= 850`，实测 @(约 640,970) 附近）；
          都认不出 → 停手。
        ⚠️ ②③ 的「背包」是**同一个词在两个位置**：左侧栏那个是页签（`cx <= 200`），
          底部那个是导航按钮（`cy >= 850`）。按位置区分，**不能只看文字**。
        """
        _img, items = self._scan()
        kind = page_kind(items)

        if kind == "purchase":
            tab = next((it for it in items
                        if it["text"] == KEY_BAG_NAV and it["cx"] <= 200), None)
            if tab is None:
                return False, _img, items, "在购买页但左侧栏没读到「%s」→ 不猜坐标" % KEY_BAG_NAV
            if self.dry:
                # ⚠️ dry 模式一个输入都不发 ⇒ 页面不会真的变。别让它报成"认不出界面"，
                #    那会把"零输入"误报成"逻辑有 bug"，浪费下一次真机排查。
                return False, _img, items, ("dry：当前在购买页，真跑时会先点左侧栏「背包」"
                                            "（@%.0f,%.0f）再摆位" % (tab["cx"], tab["cy"]))
            self._tap(tab["cx"], tab["cy"], "左侧栏「背包」（离开购买页）")
            _img, items = self._scan()
            kind = page_kind(items)

        if kind != "bag":
            nav = next((it for it in items
                        if it["text"] == KEY_BAG_NAV and it["cy"] >= 850), None)
            if nav is not None:
                self._tap(nav["cx"], nav["cy"], "底部导航「背包」")
                self.lr._wait(KEY_BAG_OPEN, timeout=self.step_timeout, exact=True)
                _img, items = self._scan()
                kind = page_kind(items)
            if kind != "bag":
                return False, _img, items, ("当前不在大厅/背包/购买页（page=%s）→ 不猜坐标" % kind)

        # ③ 选中仓库「道具」分类（用户原话：三个分类，要选中道具）
        if not self._select_items_tab(items):
            _img, items = self._scan()
            if not self._select_items_tab(items):
                return False, _img, items, "仓库分类没读到「%s」→ 不猜坐标" % self.KEY_TAB_ITEMS
        _img, items = self._scan()
        return True, _img, items, ""

        # ③ 选中仓库「道具」分类（用户原话：三个分类，要选中道具）
        if not self._select_items_tab(items):
            _img, items = self._scan()
            if not self._select_items_tab(items):
                return False, _img, items, "仓库分类没读到「%s」→ 不猜坐标" % self.KEY_TAB_ITEMS
        _img, items = self._scan()
        return True, _img, items, ""

    def _select_items_tab(self, items):
        """点仓库顶部的「道具」分类（已在「道具」上也再点一次，幂等）。"""
        tab = None
        for it in items:
            if it["text"] == self.KEY_TAB_ITEMS and it["cx"] >= 1000:
                tab = it
                break
        if tab is None:
            return False
        self._tap(tab["cx"], tab["cy"], "仓库分类「%s」" % self.KEY_TAB_ITEMS)
        time.sleep(self.SETTLE)
        return True

    # ---------- 主流程 ----------
    def run(self, want=WANT):
        """返回 `{ok, stages, final_slots, armed_slot, reason, dry, steps, touched}`。

        `armed_slot` = **实测**武器所在槽号（`want[0][1]` 那一件）—— 这是方案 A 的产物：
        `Prepare._run_loadout` 把它写进 `ctx.weapon_slot`，`_arm_weapon` 按实测值按键，
        不再信任硬编码的 `config.WEAPON_ON_ENTRY["slot"]`。
        """
        out = {"ok": False, "stages": [], "final_slots": [], "armed_slot": None,
               "reason": "", "dry": self.dry, "steps": 0, "touched": False}
        try:
            ok, img, items, reason = self._ensure_bag_page()
            if not ok:
                out["reason"] = reason
                out["touched"] = self.touched
                self.lr._save("arrange_not_bag")
                self.lr._dump(items)
                return out
            out["stages"].append("① 背包页 ✔（仓库=道具）")

            for step in range(self.MAX_STEPS):
                out["steps"] = step + 1
                read, kind = self._read(img, items)
                if kind != "bag":
                    # 摆位全程只该在背包页。跑着跑着变成别的页（误点/动画）⇒ 停手，
                    # **绝不**拿购买页的几何去读背包页（那样是一屏假读数）。
                    out["reason"] = "第%d拍发现界面已不是背包页（page=%s）→ 停手" % (step + 1, kind)
                    out["touched"] = self.touched
                    self.lr._save("arrange_left_bag_page")
                    self.lr._dump(items)
                    return out
                if read is None or not read.get("slots"):
                    out["reason"] = "读不到背包 6 格（page=%s）→ 停手" % kind
                    out["touched"] = self.touched
                    self.lr._save("arrange_no_slots")
                    self.lr._dump(items)
                    return out
                cards = read_warehouse(items)
                plan = plan_bag(want=want, slots=read["slots"], warehouse=cards)
                out["stages"].append("第%d拍 %s：%s" % (step + 1, plan["stage"], plan["reason"]))
                self.log("[arrange] 第%d拍 %s：%s" % (step + 1, plan["stage"], plan["reason"]))

                if plan["stage"] == "done":
                    out["ok"] = True
                    out["final_slots"] = [{"n": s["n"], "name": s["name"],
                                           "occupied": s["occupied"]} for s in read["slots"]]
                    out["reason"] = plan["reason"]
                    out["touched"] = self.touched
                    return self._fill_armed(out, want)
                if plan["stage"] == "stop":
                    out["reason"] = plan["reason"]
                    out["missing"] = plan["missing"]   # ← 只有"仓库里也没有"才非空
                    out["touched"] = self.touched
                    self.lr._save("arrange_stop")
                    self.lr._dump(items)
                    return out

                if self.dry:
                    out["reason"] = "dry：只报计划，未发输入"
                    out["touched"] = False
                    return out

                by_n = {s["n"]: s for s in read["slots"]}
                if plan["stage"] == "reclaim":
                    for n in plan["reclaims"]:
                        s = by_n[n]
                        self._tap(s["cx"], s["cy"], "收回 槽%d「%s」→ 仓库" % (n, s["name"]))
                elif plan["stage"] == "add":
                    for w in plan["adds"]:
                        self._tap(w["cx"], w["cy"], "从仓库加入「%s」" % w["name"])
                elif plan["stage"] == "move":
                    for src, dst in plan["moves"]:
                        a, b = by_n[src], by_n[dst]
                        self._drag((a["cx"], a["cy"]), (b["cx"], b["cy"]),
                                   "槽%d→槽%d" % (src, dst))
                        break          # ⚠️ 拖一次就重读：互换会同时改两格，不能连拖
                img, items = self._scan()

            out["reason"] = "超过 %d 拍仍未达标 → 停手（读数可能在抖）" % self.MAX_STEPS
            out["touched"] = self.touched
            self.lr._save("arrange_max_steps")
            return out
        except Exception as e:
            out["reason"] = "%s: %s" % (type(e).__name__, e)
            out["touched"] = self.touched
            return out

    def _fill_armed(self, out, want):
        """把**实测**的武器槽号回填（`want[0]` = 武器那一件）。"""
        try:
            weapon = want[0][1]
            for s in out["final_slots"]:
                if s["occupied"] and _name_score(s["name"], weapon) >= BAG_NAME_HIT:
                    out["armed_slot"] = str(s["n"])
                    break
        except Exception:
            pass
        return out


class LoadoutFiller:
    """备战大厅 → 背包 → 购买：**检测 + 按序补齐 + 结算**。

    用法：`LoadoutFiller(cap, inp, log=print).run()`。
    返回 `{ok, steps, missing, bought, spent, reason, dry}`。

    安全口径（照抄 `core/lobby.py::LobbyRepair` 的铁律）：
      · **先 OCR 认出界面才点**；认不出立刻停手 + 存帧 + dump，绝不猜坐标；
      · 点商品卡片之后**复查格子占用数 +1**（"真的进了购物车"的硬判据，不靠想当然）；
      · 结算前**再复查一次**清单，齐了才点「总计购买」；
      · `dry=True` → 一个输入都不发，只报"会点哪里、总共花多少"。
    """

    def __init__(self, cap, inp, log=print, dry=False, evid_dir=None, step_timeout=STEP_TIMEOUT):
        from . import lobby as _lobby
        self.cap = cap
        self.inp = inp
        self.log = log
        self.dry = dry
        self.evid_dir = evid_dir
        self.step_timeout = float(step_timeout)
        # ★ 复用 LobbyRepair 的 OCR / 点击 / 等待口径（同一套引擎与铁律，不另起一套）
        self.lr = _lobby.LobbyRepair(cap, inp, log=log, dry=dry, evid_dir=evid_dir,
                                     step_timeout=step_timeout)
        self.steps = []

    # ---------- 基础 ----------
    def _scan(self, img=None):
        img = self.lr._grab() if img is None else img
        return img, self.lr._scan(img)

    def _find_shop_item(self, items, name):
        """商品网格内完整名字/已确认别名唯一命中，排除背包、侧栏及歧义。"""
        hits = [it for it in items
                if same_item_name(it["text"], name)
                and 200 <= it["cx"] <= SHOP_X_MAX and 200 <= it["cy"] <= 1080]
        return hits[0] if len(hits) == 1 else None

    @staticmethod
    def _shop_browse_cfg():
        """读取商店跨页浏览与滚屏开关（D006 可回退）。"""
        try:
            import config as _cfg
            c = getattr(_cfg, "LOADOUT", {}) or {}
            browse_on = bool(c.get("shop_browse_enabled", True))
            scroll_max = max(0, int(c.get("shop_scroll_max", 2) or 0))
            return browse_on, scroll_max
        except Exception:
            return True, 2

    def _find_shop_tab(self, items, tab_name):
        """找购买页顶部商品分类页签（全部/进攻/探索/辅助），严格排除左侧栏/右侧栏。"""
        hits = [it for it in (items or [])
                if str(it.get("text") or "").strip() == tab_name
                and 200 <= float(it["cx"]) <= SHOP_X_MAX
                and 80 <= float(it["cy"]) <= 220]
        return hits[0] if len(hits) == 1 else None

    def _locate_shop_item(self, items, name):
        """先查当前网格；未命中则按分类切页+滚屏补找（D006 可回退为单屏查找）。"""
        hit = self._find_shop_item(items, name)
        if hit is not None:
            return hit, items
        browse_on, scroll_max = self._shop_browse_cfg()
        if self.dry or not browse_on:
            return None, items

        cur_tab = getattr(self, "_shop_tab", "全部")
        # ① 优先切换顶部商品分类页签（如「探索」直接显示谎言之眼，无需滚屏）
        for tab_name in SHOP_ITEM_TABS.get(name, DEFAULT_SHOP_BROWSE_TABS):
            if tab_name == cur_tab:
                continue
            tab_btn = self._find_shop_tab(items, tab_name)
            if tab_btn is None:
                continue
            self.lr._click_item(tab_btn, "商店分类「%s」" % tab_name)
            self._shop_tab = tab_name
            cur_tab = tab_name
            time.sleep(CLICK_SETTLE)
            _, items = self._scan()
            hit = self._find_shop_item(items, name)
            if hit is not None:
                self.log("[fill] 在商店分类「%s」找到「%s」" % (tab_name, name))
                return hit, items

        # ② 切页仍未找到 → 切回「全部」并在商品网格内向下拖拽滚动
        drag_fn = getattr(getattr(self, "inp", None), "drag", None)
        if scroll_max > 0 and callable(drag_fn):
            if cur_tab != "全部":
                all_tab = self._find_shop_tab(items, "全部")
                if all_tab is not None:
                    self.lr._click_item(all_tab, "商店分类「全部」")
                    self._shop_tab = "全部"
                    cur_tab = "全部"
                    time.sleep(CLICK_SETTLE)
                    _, items = self._scan()
                    hit = self._find_shop_item(items, name)
                    if hit is not None:
                        return hit, items
            for step in range(1, scroll_max + 1):
                self.log("[fill] 商店列表未见「%s」→ 向下滚动（%d/%d）"
                         % (name, step, scroll_max))
                drag_fn(SHOP_SCROLL_START, SHOP_SCROLL_END, total_ms=SHOP_SCROLL_MS)
                time.sleep(CLICK_SETTLE)
                _, items = self._scan()
                hit = self._find_shop_item(items, name)
                if hit is not None:
                    return hit, items
        return None, items

    def _read_shop_price(self, items, item):
        """价格必须在同一商品名字下方；当前实拍嗅盒名(1012,728)、价(1026,776)。"""
        prices = [parse_money_amount(it["text"]) for it in items
                  if abs(it["cx"] - item["cx"]) <= 85
                  and 20 <= it["cy"] - item["cy"] <= 80]
        prices = [price for price in prices if price is not None]
        return prices[0] if len(prices) == 1 else None

    def _read_cart_total(self, items, button=None):
        """只读总计购买同一行的金额；不遍历任意右侧数字作为结算金额。"""
        button = self._find_buy_all(items) if button is None else button
        if button is None:
            return None
        candidates = []
        # OCR 有时把按钮与金额识为同一框；只接受标签后的完整金额。
        suffix = button["text"].split(KEY_BUY_ALL, 1)[-1].strip()
        inline = parse_money_amount(suffix)
        if inline is not None:
            candidates.append(inline)
        for it in items:
            if it is button:
                continue
            if abs(it["cy"] - button["cy"]) <= 40 \
                    and 40 <= it["cx"] - button["cx"] <= 360:
                value = parse_money_amount(it["text"])
                if value is not None:
                    candidates.append(value)
        return candidates[0] if len(candidates) == 1 else None

    def _find_buy_all(self, items):
        """找底部「总计购买」按钮（结算）。"""
        for it in items:
            if KEY_BUY_ALL in it["text"]:
                return it
        return None

    def _wait_slots(self, want_n, timeout=None):
        """等到格子占用数 == `want_n`（加入购物车后的复查）。返回 `(ok, res)`。"""
        t0 = time.time()
        timeout = self.step_timeout if timeout is None else timeout
        res = None
        while True:
            img, items = self._scan()
            res = read_slots(img, items=items)
            if res["slots"] and res["n_occupied"] == want_n:
                return True, res
            if time.time() - t0 >= timeout:
                return False, res
            time.sleep(0.25)

    # ---------- 主流程 ----------
    def run(self, want=WANT):
        """跑完整流程。**无论成功失败，只要界面被我们动过就一定要退回大厅。**

        ⚠️⚠️ 2026-09-30 真机修（本班踩到，会**卡死整局**）：
          原来 `back_to_lobby()` 只在 `res["ok"]` 为真时才调
          （`if res.get("ok") and not self.dry`）。但 `_fill_on_page` 的每一条
          **停手路径**都是 `ok=False`（读出界面对不上、加购后格子数没 +1、
          报价变化、购物车残留……）。⇒ 一旦停手，界面**留在购买页**，
          而 `Prepare` 要点的「开始推演」**不在这个界面上**
          ⇒ `Prepare` 每拍读到的还是 `lobby`（全屏 OCR 在购买页也读得到
          「背包/购买/商店」这些词，且**读不到**「开始推演」→ 其实 `m` 会变），
          实测症状：`[Prepare] 背包=未读…` 每 2 秒一条、**永远不进局**，
          整局时间全耗光。
        ⇒ 修法：把"退回大厅"移到 `finally`（**dry 模式与异常路径也走**），
          并用 `touched` 记"我们动过界面"，避免"本来就在大厅"时白点一下返回箭头。
        """
        out = {"ok": False, "steps": [], "missing": [], "bought": [], "spent": None,
               "reason": "", "dry": self.dry, "arrange": None, "armed_slot": None}
        touched = False          # 是否点过界面（没点过就不该去点"返回"）
        try:
            # ★★★ 2026-10-21（用户拍板"做方案 A + 开局前检查背包物品位置"）：
            #   **先摆位、再花钱**。摆位全是免费操作（收回仓库 / 仓库加回 / 拖拽互换），
            #   购买要花 45000 墨迹 ⇒ 顺序反了就是白花钱。
            #   实测仓库里有谎言之眼×2、上膛的猎枪×2 ⇒ **多数局根本不用买**。
            #
            # ⚠️⚠️ 这里**没有**"已在购买页就跳过摆位"的分支，是刻意去掉的
            #   （2026-10-21 真机 dry-run 实录）：那条捷径会让"包里已经有谎言之眼、
            #   只是落在槽 6"的局**再买一份**（因为它不在清单要的槽 2）——
            #   正是要消灭的重复花钱。摆位必须先跑，当前在哪一页由
            #   `BagArranger._ensure_bag_page` 自己导航（它会先回背包页）。
            #
            # ⚠️ 另：判页**绝不能**用"`read_slots` 读到 6 格"这种判据 ——
            #   用购买页几何读背包页画面**也会读出 6 格**（静默假读数，不报错）。
            #   必须走 `page_kind`（两页各自的**独有文字**）。
            arrange = self._arrange(want)
            out["arrange"] = arrange
            out["armed_slot"] = arrange.get("armed_slot")
            touched = bool(arrange.get("touched")) or touched
            out["steps"].extend(arrange.get("stages") or [])
            need = list(arrange.get("missing") or [])
            if arrange.get("skipped"):
                # 摆位跑不起来（缺通道/离线桩）⇒ **不许阻断**，照旧走原购买链路
                out["steps"].append("⓪a 背包摆位跳过：%s" % (arrange.get("reason") or ""))
            elif arrange.get("ok"):
                out["ok"] = True
                out["reason"] = "背包摆位完成（**零花费**）：%s" % (arrange.get("reason") or "")
                return out
            elif not need:
                # 停手原因不是"仓库缺货"⇒ **不猜、不花钱**，如实上报
                out["reason"] = ("背包摆位没成：%s（未花任何墨迹）"
                                 % (arrange.get("reason") or "原因未明"))
                return out

            # 以下都需要"先到购买页"。摆位跳过时界面可能还在大厅 ⇒ 走完整导航。
            if not arrange.get("skipped"):
                out["steps"].append("⓪a 仓库缺 %s → 转购买（只买这几件）" % need)
                self.log("[fill] 仓库里没有 %s → 只买这几件（其余靠仓库摆位，零花费）" % need)
                self._goto_purchase()
            else:
                # ① 必须在备战大厅
                img, items = self._scan()
                if not self.lr._find(items, KEY_LOBBY, exact=True):
                    out["reason"] = "没读到「%s」→ 不在备战大厅、也不在购买页" % KEY_LOBBY
                    self.lr._dump(items)
                    self.lr._save("fill_not_lobby")
                    return out
                out["steps"].append("① 备战大厅 ✔")

                # ② 点底部导航「背包」
                nav = None
                for it in items:
                    if it["text"] == KEY_BAG_NAV and it["cy"] >= 850:
                        nav = it
                        break
                if not nav:
                    out["reason"] = "底部导航没读到「背包」"
                    self.lr._dump(items)
                    return out
                if self.dry:
                    self.log("[fill·dry] 会点「背包」@ (%.0f,%.0f)" % (nav["cx"], nav["cy"]))
                else:
                    self.lr._click_item(nav, "背包(底部导航)")
                    touched = True
                out["steps"].append("② 点背包")

                # ③ 等背包打开
                if not self.dry:
                    ok, items, _ = self.lr._wait(KEY_BAG_OPEN, timeout=self.step_timeout,
                                                 exact=True)
                    if not ok:
                        out["reason"] = "背包没打开（没等到「%s」）" % KEY_BAG_OPEN
                        self.lr._dump(items)
                        self.lr._save("fill_bag_notopen")
                        return out
                out["steps"].append("③ 背包已打开")

                # ④ 点左侧栏「购买」
                self._goto_purchase()
                out["steps"].append("④ 点购买")

            img, items = self._scan()
            res = self._fill_on_page(out, img, items, want,
                                     only=None if arrange.get("skipped") else need)
            return res
        except Exception as e:
            out["reason"] = "%s: %s" % (type(e).__name__, e)
            return out
        finally:
            # ★★ 收尾**一定**执行（成功/停手/异常/dry 都走）：
            #    把这个流程带出去的界面**退回备战大厅**，否则后续 `Prepare`
            #    点不到「开始推演」⇒ 整局卡死（本班真机踩到）。
            #    ⚠️ `dry` 模式一个输入都不许发；没动过界面也不用退。
            if touched and not self.dry:
                try:
                    out["back_to_lobby"] = self.back_to_lobby()
                except Exception as e:
                    out["back_to_lobby"] = False
                    out["reason"] = (out.get("reason") or "") + \
                        "；退回大厅异常：%s: %s" % (type(e).__name__, e)
            elif not touched:
                out.setdefault("back_to_lobby", None)   # None = 没动过界面，无需退

    # ---------- 摆位（免费） ----------
    def _arrange(self, want):
        """跑一次背包摆位；**把"仓库缺哪几件"放在 `missing` 里**（其余原因一律不放）。

        ⚠️ "缺货"与"停手"必须分开：只有**缺货**才允许转去买（要花钱），
           "认不出界面/读数不对"必须**立刻停手不花钱**（照 LobbyRepair 的铁律）。
        ⚠️ 摆位是**免费增强**，不是付款的前提：实例缺 `cap/inp`（离线桩、`__new__` 构造）
           或模块异常时，一律报 `skipped=True`，**主流程照旧走购买段**。
        """
        cap = getattr(self, "cap", None)
        inp = getattr(self, "inp", None)
        if cap is None or inp is None:
            return {"ok": False, "missing": [], "touched": False, "skipped": True,
                    "reason": "缺采帧/输入通道 → 跳过摆位（不影响购买）"}
        try:
            arr = BagArranger(cap, inp, log=self.log, dry=self.dry,
                              evid_dir=self.evid_dir, step_timeout=self.step_timeout)
            r = arr.run(want=want)
        except Exception as e:
            return {"ok": False, "missing": [], "touched": False, "skipped": True,
                    "reason": "摆位模块异常：%s: %s" % (type(e).__name__, e)}
        r.setdefault("missing", [])
        r["skipped"] = False
        r["touched"] = bool(getattr(arr, "touched", False)) or bool(r.get("touched"))
        self.log("[fill] 背包摆位：ok=%s 槽位=%s ｜ %s"
                 % (r.get("ok"), r.get("armed_slot"), r.get("reason")))
        return r

    def _goto_purchase(self):
        """从**背包页**点左侧栏「购买」进购买页。返回 True = 已到。

        ⚠️ 与旧的"从大厅出发"那段分开：摆位跑完之后界面**已经停在背包页**，
          此时不该再点一次底部导航。
        """
        _, items = self._scan()
        buy = None
        for it in items:
            if it["text"] == KEY_PURCHASE and it["cx"] <= 360:
                buy = it
                break
        if buy is None:
            self.log("[fill] 左侧栏没读到「%s」→ 停手" % KEY_PURCHASE)
            self.lr._dump(items)
            return False
        if self.dry:
            self.log("[fill·dry] 会点「购买」@ (%.0f,%.0f)" % (buy["cx"], buy["cy"]))
            return False
        self.lr._click_item(buy, "购买(左侧栏)")
        time.sleep(0.8)
        return True

    # ---------- 收尾 ----------
    def back_to_lobby(self, tries=3):
        """点左上角返回箭头退回**备战大厅**（购买页 → 大厅）。返回 True = 已在大厅。

        ★ 为什么必须有这一步：买完道具还停在**购买页**上，后面 `Prepare` 要点的
        「开始推演」根本不在这个界面上 —— 不回来就会卡死在购买页。
        （2026-09-29 我第一次跑通时就是**手动**点返回箭头退出来的，那时还没有这一步。）
        """
        from . import lobby as _lobby
        bx, by = _lobby.BACK_ARROW_1920
        for _ in range(max(1, int(tries))):
            _img, items = self._scan()
            if self.lr._find(items, KEY_LOBBY, exact=True):
                return True
            if self.dry:
                self.log("[fill·dry] 会点左上角返回箭头 @ (%d,%d)" % (bx, by))
                return False
            self.lr._click(bx, by, "左上角返回箭头（回大厅）")
            time.sleep(0.8)
        _img, items = self._scan()
        return bool(self.lr._find(items, KEY_LOBBY, exact=True))

    def _fill_on_page(self, out, img, items, want, only=None):

        """⑤~⑨：检测 → 按序加入购物车 → 复查 → 结算 → 复查。

        `only` —— 只买这几件（`None` = 缺什么买什么）。摆位已经摆好了其余道具时用它，
        **避免为了"补齐清单"去买仓库里本来就有、只是没摆上的货**。
        """
        try:
            self._shop_tab = "全部"
            res = read_slots(img, items=items)
            if not res["slots"]:
                out["reason"] = res["reason"]
                self.lr._save("fill_no_slots")
                return out
            chk = check(want=want, slots=res["slots"])
            todo = [m for m in chk["missing"] if only is None or m["item"] in only]
            self.log("[fill] 当前 %d/6 已占用 → 还缺 %d 件：%s%s"
                     % (res["n_occupied"], len(todo),
                        ", ".join("槽%s·%s" % (m["slot"], m["item"]) for m in todo)
                        or "（齐了）",
                        "（本次只买这几件）" if only is not None else ""))
            out["steps"].append("⑤ 检测 %d/6" % res["n_occupied"])
            out["missing"] = chk["missing"]
            out["extra"] = chk["extra"]
            # ⚠️ 购买段的"要不要买"只看 **`missing`**（东西缺不缺），
            #    **不看** `chk["ok"]` —— 后者还含"槽 3~6 有多余道具"那条（`extra`），
            #    而多余是该由**摆位**收回仓库的事，不是"再买一件"的理由
            #    （真机教训：拿 `ok` 当门槛会把"只需清理"误判成"要买"，白花钱）。
            if not chk["missing"]:
                if self._find_buy_all(items) is not None:
                    out["reason"] = "清单齐全但仍有未结算购物车 → 不能报作已拥有道具，停手核对"
                    self.lr._save("fill_full_pending_cart")
                    return out
                out["ok"] = True
                out["reason"] = "清单齐全，不需要买"
                if chk["extra"]:
                    out["reason"] += "（槽 %s 有多余道具，留给摆位收回仓库）" \
                        % [e["slot"] for e in chk["extra"]]
                return out
            if not todo:
                out["reason"] = ("清单缺 %s，但本次只允许买 %s → 停手（不重复花钱）"
                                 % ([m["item"] for m in chk["missing"]], only))
                self.lr._save("fill_only_no_match")
                return out

            prices = {}
            for m in todo:
                hit = self._find_shop_item(items, m["item"])
                prices[m["item"]] = self._read_shop_price(items, hit) if hit else None
            missing_prices = [m["item"] for m in todo if prices[m["item"]] is None]
            known_budget = sum(prices[m["item"]] or 0 for m in todo)
            out["quoted_prices"] = {}
            self.log("[fill] 当前可见单价合计 %d 墨迹%s；底部未读到的价格将在购物车核验"
                     % (known_budget, "（尚缺 %s 的报价）" % ",".join(dict.fromkeys(missing_prices))
                        if missing_prices else ""))
            if self.dry:
                for m in todo:
                    self.log("[fill·dry] 会买「%s」（→ 槽%s）" % (m["item"], m["slot"]))
                out["reason"] = "dry：只报计划，未发输入"
                return out

            # ⑥ 按顺序买（**顺序即槽位**）
            n_now = res["n_occupied"]
            last_total = None
            for m in todo:
                name = m["item"]
                _, items = self._scan()
                hit, items = self._locate_shop_item(items, name)
                if not hit:
                    out["reason"] = "商品网格里没读到「%s」→ 停手（不猜坐标）" % name
                    self.lr._dump(items)
                    self.lr._save("fill_item_notfound_%s" % name)
                    return out
                previous_button = self._find_buy_all(items)
                previous_total = self._read_cart_total(items, previous_button) if previous_button else 0
                if previous_total is None or (last_total is not None and previous_total != last_total):
                    out["reason"] = "加购前总计购买金额未知或发生意外变化 → 停手"
                    self.lr._save("fill_quote_before_unknown")
                    return out
                visible_price = self._read_shop_price(items, hit)
                self.lr._click_item(hit, "买「%s」" % name)
                n_now += 1
                ok, res2 = self._wait_slots(n_now, timeout=4.0)
                if not ok:
                    out["reason"] = ("点了「%s」但格子占用数没到 %d（现在 %d）—— "
                                     "这一下没生效，停手" % (name, n_now,
                                                             res2["n_occupied"] if res2 else -1))
                    self.lr._save("fill_buy_failed_%s" % name)
                    return out
                out["bought"].append(name)
                # 加购物车尚未扣钱；只有同一栏金额增量与卡片报价相符才允许继续。
                _, quote_items = self._scan()
                current_total = self._read_cart_total(quote_items)
                delta = current_total - previous_total if current_total is not None else None
                if delta is None or delta <= 0 or (visible_price is not None and delta != visible_price):
                    out["reason"] = ("「%s」购物车金额增量 %s 与当前卡片单价 %s 不符/未知 → 不结算"
                                     % (name, delta, visible_price))
                    self.lr._save("fill_quote_mismatch_%s" % name)
                    return out
                last_total = current_total
                out["quoted_prices"].setdefault(name, []).append(delta)
                self.log("[fill] 当前报价：%s = %d 墨迹（%s），购物车总额 %d"
                         % (name, delta, "卡片+总额增量" if visible_price is not None else "购物车总额增量",
                            current_total))
                self.log("[fill] ✔ 已加入购物车：%s（%d/6）" % (name, n_now))
            out["steps"].append("⑥ 买入 %d 件" % len(out["bought"]))

            # ⑦ 结算前复查 —— **这里只看"清单要的东西都在背包里"，不看槽位顺序**。
            #    ⚠️ 2026-10-21 修正：原来这里走 `check()`（含槽位），但**购买只是把道具
            #      塞进第一个空槽**，落点由当时的空位决定，不由清单决定
            #      ⇒ 拿槽位当结算门槛会把"钱已经该花"的局拦死。
            #      顺序的正确归属是 `BagArranger`（拖拽重排），所以结算后再排一次。
            img, items = self._scan()
            res3 = read_slots(img, items=items)
            lack3 = missing_items(want=want, slots=res3["slots"])
            if lack3:
                time.sleep(0.6)
                img, items = self._scan()
                res3 = read_slots(img, items=items)
                lack3 = missing_items(want=want, slots=res3["slots"])
            if lack3:
                out["reason"] = "购物车复查仍缺 %s → 不结算" % lack3
                self.lr._save("fill_recheck_failed")
                return out

            # ⑧ 点「总计购买」结算（**钱只有点它才花出去**）
            ba = self._find_buy_all(items)
            if not ba:
                out["reason"] = "没读到「%s」→ 不结算" % KEY_BUY_ALL
                self.lr._dump(items)
                self.lr._save("fill_no_buyall")
                return out
            amt = self._read_cart_total(items, ba)
            if amt is None or amt != last_total:
                out["reason"] = "结算金额未知或与逐件核验的购物车总额不符 → 不结算"
                self.lr._save("fill_checkout_quote_mismatch")
                return out
            self.lr._click_item(ba, "总计购买（结算 %s 墨迹）" % (amt if amt is not None else "?"))
            out["spent"] = amt
            time.sleep(1.2)
            out["steps"].append("⑦ 已点总计购买")

            # ⑨ 复查：结算栏消失 + 清单齐全（仍是**集合**口径，见 ⑦ 的注释）
            img, items = self._scan()
            res4 = read_slots(img, items=items)
            still = self._find_buy_all(items)
            lack4 = missing_items(want=want, slots=res4["slots"])
            if lack4 or still is not None:
                time.sleep(0.6)
                img, items = self._scan()
                res4 = read_slots(img, items=items)
                still = self._find_buy_all(items)
                lack4 = missing_items(want=want, slots=res4["slots"])
            out["ok"] = bool(res4["slots"]) and not lack4 and still is None
            out["reason"] = ("结算完成（花费 %s 墨迹）：清单齐全，结算栏已消失" % amt) if out["ok"] \
                else ("结算后复查不符：缺 %s，结算栏%s"
                      % (lack4 or "无", "还在" if still else "已消失"))
            out["after"] = res4
            self.lr._save("fill_done")

            # ⑩ **买完再摆位**：新买的道具落在第一个空槽，顺序必然不对
            #    （用户要的是"从左到右、从上到下"的固定顺序）⇒ 必须重排一次。
            #    ⚠️ 摆位**跑不起来**（缺通道/离线桩）不算失败：东西已经买到了，
            #      顺序的事留给开局前的下一次摆位（`run()` 开头还会再来一次）。
            if out["ok"]:
                again = self._arrange(want)
                out["arrange2"] = again
                out["armed_slot"] = again.get("armed_slot") or out.get("armed_slot")
                out["steps"].extend(again.get("stages") or [])
                if again.get("skipped"):
                    out["reason"] += "；买后摆位跳过（%s）" % (again.get("reason") or "")
                elif not again.get("ok"):
                    out["ok"] = False
                    out["reason"] = ("买到了但**摆位没成**：%s（道具已在背包，未再花钱）"
                                     % (again.get("reason") or "原因未明"))
            return out
        except Exception as e:
            out["reason"] = "%s: %s" % (type(e).__name__, e)
            return out


