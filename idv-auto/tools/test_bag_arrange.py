# -*- coding: utf-8 -*-
"""背包**摆位**（`core/loadout.py::BagArranger` / `plan_bag`）与**方案 A** 的离线回归。

═══ 为什么要这个文件（2026-10-21 真机事故，亏了 25000 墨迹） ═══

主人原话（需求源头）：

    「背包-看左侧槽位和顺序-点击该道具可收回背包-拖动该道具可改变位置-
      右侧界面的仓库有三个分类：全部、道具、辞章。你要选中道具-
      每个道具都有图标+文字可以供你识别，从仓库-道具里可以点击对应道具加入随身背包-
      加入完毕后再按照顺序在随身背包里拖拽物品调整即可（从左到右、从上到下的顺序）
      前四个槽位为物品栏可显示，后两个槽位进入游戏则只会在TAB背包的道具栏显示」
    「可以，做方案 A，然后开局前检查背包物品位置」

真机事故链（`docs/context/HANDOFF.md` 同班记录）：
  ① `check()` 槽 1~4 **只判占用、从不看名字** ⇒ 槽1/2 里都是「谎言之眼」
     （上一局遗留、顺序全错）被判成"齐全" ⇒ **重复买了一份谎言之眼**（25000 墨迹，
     69.79万 → 67.29万）；
  ② `_arm_weapon` 按**硬编码槽 1** ⇒ 实际切到**夜视仪**，遇到怪左键**不是攻击**
     （真机 `logs/_cf.png`：槽1=谎言之眼、槽2=谎言之眼、槽3=被遗忘的信仰、槽4=空）。

本文件钉六条：
  A. `check()` 槽 1~4 **按名字**比对（串位必须报缺），且 `strict_slots=False` 能退回旧口径；
  B. `_name_score` 容错掉字、但**不跨道具**（假阳性会重复花钱）；
  C. `plan_bag` 的动作顺序（收名字读不出的 → 收闲置腾位 → 补货 → 拖拽交换 → done），
     且**每次只算一类动作**（一次算完必然与真机对不上）；
  D. `plan_bag` 的拖拽方案是**选择排序**（互换语义），且能算出正确的 swap 序列；
  E. **方案 A**：`ctx.weapon_slot` 实测值优先于 `config.WEAPON_ON_ENTRY["slot"]`，
     回大厅（`Prepare.enter`）必须清空；
  F. 两页**几何不同**：`page_kind` 判页 + 背包页 `BAG_DX/BAG_DY` 与购买页
     `SLOT_DX/SLOT_DY` 是**两套**（用错一套会静默读出假读数）。

运行：工作区 Python -m unittest tools.test_bag_arrange
"""
import os
import pathlib
import sys
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import config                       # noqa: E402
from core import loadout            # noqa: E402


def slot(n, name=None, occupied=None):
    return {"n": n, "cx": 100 * n, "cy": 200, "colored": 90.0 if name else 0.0,
            "dark": 70.0 if name else 0.0,
            "occupied": bool(name) if occupied is None else occupied, "name": name}


def bag(*names):
    """按顺序给出 6 格；`None` = 空格。"""
    names = list(names) + [None] * (6 - len(names))
    return [slot(i + 1, names[i]) for i in range(6)]


W_F = loadout.WANT[0][1]     # 被遗忘的信仰（武器）
W_E = loadout.WANT[1][1]     # 谎言之眼（夜视仪）


def card(name, x=1200, y=380, full=True):
    return {"name": name, "cx": x, "cy": y,
            "dur": "100/100" if full else "47/100", "full": full}


class CheckStrictTests(unittest.TestCase):
    """A/B：`check()` 必须核**身份**，而不只是"格子里有没有东西"。"""

    def test_swapped_slots_are_reported_missing(self):
        """★★ 事故现场：槽1/槽2 互换（上一局遗留）必须报缺，否则**重复花钱**。"""
        slots = bag(W_E, W_F)
        r = loadout.check(want=loadout.WANT, slots=slots)
        self.assertFalse(r["ok"], "串位被判成齐全 = 又要重复买一次")
        self.assertEqual({m["slot"] for m in r["missing"]}, {1, 2})
        got = {m["slot"]: m.get("got") for m in r["missing"]}
        self.assertEqual(got, {1: W_E, 2: W_F}, "必须报出**实际**装的是什么，便于复盘")

    def test_correct_order_passes(self):
        r = loadout.check(want=loadout.WANT, slots=bag(W_F, W_E))
        self.assertTrue(r["ok"], r)

    def test_strict_false_falls_back_to_occupancy(self):
        """D006 回退闸：`strict_slots=False` → 退回旧口径（只数占用）。"""
        slots = bag(W_E, W_F)
        with patch.dict(config.LOADOUT, {"strict_slots": False}):
            r = loadout.check(want=loadout.WANT, slots=slots)
        self.assertTrue(r["ok"], "关掉严格口径后应退回'只判占用'的旧行为")

    def test_explicit_strict_argument_overrides_config(self):
        """显式入参 > 配置：`strict=False` 放宽成"只判占用"，`strict=True` 收紧。"""
        slots = bag(W_E, W_F)               # 串位
        with patch.dict(config.LOADOUT, {"strict_slots": True}):
            self.assertTrue(loadout.check(want=loadout.WANT, slots=slots,
                                          strict=False)["ok"],
                            "显式 strict=False 应放宽成'只判占用'")
        with patch.dict(config.LOADOUT, {"strict_slots": False}):
            self.assertFalse(loadout.check(want=loadout.WANT, slots=slots,
                                           strict=True)["ok"],
                             "显式 strict=True 应收紧，忽略配置的 False")

    def test_empty_slot_still_reported(self):
        r = loadout.check(want=loadout.WANT, slots=bag(W_F))
        self.assertIn(2, {m["slot"] for m in r["missing"]})

    def test_missing_items_ignores_order(self):
        """`missing_items` 是**集合**口径（结算门槛用它，不能用 `check`）。"""
        self.assertEqual(loadout.missing_items(want=loadout.WANT, slots=bag(W_E, W_F)), [])
        self.assertEqual(loadout.missing_items(want=loadout.WANT, slots=bag(W_F)), [W_E])


class NameScoreTests(unittest.TestCase):
    """B：容错掉字，但**绝不跨道具**（假阳性 = 重复花钱）。"""

    def test_ocr_dropped_characters_still_match(self):
        for got in ("被遗忘的信仰", "被遗忘的信", "遗忘的信仰"):
            self.assertGreaterEqual(loadout._name_score(got, W_F), loadout.BAG_NAME_HIT, got)

    def test_different_items_do_not_match(self):
        for got, want in (("上膛的猎枪", W_F), ("小憩闲章", W_E), ("祝祷铃", W_E),
                          ("跃动的嘲弄", W_F), ("", W_F), (None, W_F)):
            self.assertLess(loadout._name_score(got, want), loadout.BAG_NAME_HIT,
                            "%r 被误判成 %r" % (got, want))

    def test_identical_names_score_one(self):
        self.assertEqual(loadout._name_score(W_F, W_F), 1.0)


class PlanBagTests(unittest.TestCase):
    """C/D：`plan_bag` 的动作顺序与拖拽方案。"""

    def test_already_correct_is_done(self):
        p = loadout.plan_bag(want=loadout.WANT, slots=bag(W_F, W_E), warehouse=[])
        self.assertEqual(p["stage"], "done")
        self.assertTrue(p["ok"])
        self.assertEqual(p["armed_slot"] if "armed_slot" in p else None, None)

    def test_unknown_name_is_reclaimed_first_not_rebought(self):
        """★★ 身份盲区必须先收（免费），**不能**直接再买一份。

        "盲区" = 格子里**有卡片**（像素判据说占用），但 OCR **没读出名字**。
        这时不能假设"反正不是要的那件"就再买一份 —— 它可能就是。
        """
        slots = bag(W_F, None)
        slots[1]["occupied"] = True          # 像素判据说"有卡片"，但名字没读到
        p = loadout.plan_bag(want=loadout.WANT, slots=slots,
                             warehouse=[card(W_E), card(W_F)])
        self.assertEqual(p["stage"], "reclaim", p)
        self.assertEqual(p["reclaims"], [2])
        self.assertEqual(p["adds"], [], "先收再补 —— 这一拍绝不下单")

    def test_occupied_but_unnamed_counts_as_unknown(self):
        slots = bag(W_F, None)
        slots[1]["occupied"] = True          # 像素判据说"有卡片"，但名字没读到
        p = loadout.plan_bag(want=loadout.WANT, slots=slots, warehouse=[card(W_E)])
        self.assertEqual(p["stage"], "reclaim")
        self.assertEqual(p["reclaims"], [2])

    def test_missing_item_pulled_from_warehouse_free(self):
        p = loadout.plan_bag(want=loadout.WANT, slots=bag(W_F), warehouse=[card(W_E, x=1300)])
        self.assertEqual(p["stage"], "add", p)
        self.assertEqual([w["name"] for w in p["adds"]], [W_E])

    def test_warehouse_absent_means_purchase_needed(self):
        """仓库里也没有 ⇒ `missing` 非空（**只有这一种情况允许去花钱**）。"""
        p = loadout.plan_bag(want=loadout.WANT, slots=bag(W_F), warehouse=[card("提灯")])
        self.assertEqual(p["stage"], "stop")
        self.assertEqual(p["missing"], [W_E])

    def test_no_free_slot_reclaims_idle_item_first(self):
        slots = bag("提灯", "急救针", "祝祷铃", "旧日回声", "跃动的嘲弄", "上膛的猎枪")
        p = loadout.plan_bag(want=loadout.WANT, slots=slots,
                            warehouse=[card(W_F), card(W_E)])
        self.assertEqual(p["stage"], "reclaim", p)
        self.assertTrue(p["reclaims"], "没有空槽时应先收回闲置道具腾位")

    def test_reorder_uses_swaps_not_rotations(self):
        """真机实测：拖 A→B 是**互换**。选择排序能保证前缀一直正确。

        `moves` 的语义 = `(道具**现在**在的槽, 它**该去**的槽)` ⇒ 这里是 `(2, 1)`：
        武器（信仰）现在在槽 2，要拖到槽 1。方向写反了会把手持切到夜视仪。
        """
        p = loadout.plan_bag(want=loadout.WANT, slots=bag(W_E, W_F), warehouse=[])
        self.assertEqual(p["stage"], "move", p)
        self.assertEqual(p["moves"], [(2, 1)])

    def test_reorder_walks_backward_correctly(self):
        """逆序 6→5→4 的选择排序：每步 swap 后前缀就位，不能出现"拖回原位"。"""
        slots = bag("提灯", "急救针", W_E, "祝祷铃", W_F)
        p = loadout.plan_bag(want=loadout.WANT, slots=slots, warehouse=[])
        self.assertEqual(p["stage"], "move", p)
        # 期望：先把 W_F（槽5）与槽1 交换 → 槽1 就位；再把 W_E（槽3）与槽2 交换
        self.assertEqual(p["moves"], [(5, 1), (3, 2)])

    def test_only_six_slots_accepted(self):
        p = loadout.plan_bag(want=loadout.WANT, slots=bag(W_F), warehouse=[])
        self.assertEqual(p["stage"], "stop")
        p = loadout.plan_bag(want=loadout.WANT, slots=[], warehouse=[])
        self.assertEqual(p["stage"], "stop")
        self.assertIn("6", p["reason"])

    def test_plan_never_returns_two_action_kinds(self):
        """★ 每个非 done/stop 的 plan 只能带**一类**动作（真机每次动作都会改读数）。"""
        cases = [
            dict(slots=bag(W_F), warehouse=[card(W_E)]),
            dict(slots=bag(W_E, W_F), warehouse=[]),
            dict(slots=bag(None, "看不懂"), warehouse=[card(W_F)]),
        ]
        for kw in cases:
            p = loadout.plan_bag(want=loadout.WANT, **kw)
            kinds = [k for k in ("reclaims", "adds", "moves") if p.get(k)]
            self.assertLessEqual(len(kinds), 1, "%s 同时给了多类动作" % p["stage"])


class ClearExtraTests(unittest.TestCase):
    """★★ 主人 2026-10-21 拍板：**只带前两件，其他撤掉**。

    主人原话：「你槽位都带满了，你只需要带前面两个就行了，其他撤掉，带了也出不来，浪费了」
    随后澄清（这句才是**真实理由**）：
      「我这里的'带了也出不来，浪费了'的意思是，**目前我们脚本还不具备跑完一局的能力**，
        你带进去不就浪费了吗」
    ⇒ 不是游戏机制限制，是**当前脚本还跑不完一局** ⇒ 大概率失败、而**输一局道具全掉**
      ⇒ 多带一件就是白亏一件。全链路跑通后应改回 `clear_extra=False`。
    """

    def test_extra_items_are_reclaimed(self):
        """槽 1/2 已就位，但槽 3~6 还有东西 ⇒ 下一拍是**收回仓库**，不是 done。"""
        slots = bag(W_F, W_E, "燃烧的怨恨", "小憩闲章", "上膛的猎枪", "小憩闲章")
        p = loadout.plan_bag(want=loadout.WANT, slots=slots, warehouse=[], clear_extra=True)
        self.assertEqual(p["stage"], "reclaim", p)
        self.assertEqual(p["reclaims"], [3, 4, 5, 6])
        self.assertFalse(p["ok"], "有多余道具时不能报 done")

    def test_clean_bag_is_done(self):
        slots = bag(W_F, W_E)
        p = loadout.plan_bag(want=loadout.WANT, slots=slots, warehouse=[], clear_extra=True)
        self.assertEqual(p["stage"], "done", p)
        self.assertTrue(p["ok"])

    def test_clear_extra_false_keeps_them(self):
        """D006 回退闸：`clear_extra=False` → 多余道具**原样保留**，照样报 done。"""
        slots = bag(W_F, W_E, "燃烧的怨恨", "小憩闲章", "上膛的猎枪", "小憩闲章")
        p = loadout.plan_bag(want=loadout.WANT, slots=slots, warehouse=[], clear_extra=False)
        self.assertEqual(p["stage"], "done", p)
        self.assertTrue(p["ok"])

    def test_config_switch_read_by_default(self):
        """不传参数时按 `config.LOADOUT["clear_extra"]` 走（证明开关真的被读）。"""
        slots = bag(W_F, W_E, "燃烧的怨恨")
        with patch.dict(config.LOADOUT, {"clear_extra": True}):
            self.assertEqual(loadout.plan_bag(want=loadout.WANT, slots=slots,
                                             warehouse=[])["stage"], "reclaim")
        with patch.dict(config.LOADOUT, {"clear_extra": False}):
            self.assertEqual(loadout.plan_bag(want=loadout.WANT, slots=slots,
                                             warehouse=[])["stage"], "done")

    def test_default_config_value_is_true(self):
        """★ 当前阶段默认**必须**是 True（脚本还跑不完一局，多带就是白亏）。"""
        self.assertTrue(config.LOADOUT["clear_extra"],
                        "全链路还没跑通之前，默认应清空多余道具")

    def test_check_reports_extra_separately_from_missing(self):
        """`check()` 把"多余"放在 `extra`，与 `missing` **分开**。

        ⚠️ 为什么必须分开：购买段只看 `missing`（东西缺不缺），
           "槽 3~6 有多余"该由**摆位**收回仓库 —— 混在一起会把"只需清理"
           误判成"要再买一件"，白花钱。
        """
        slots = bag(W_F, W_E, "燃烧的怨恨", "小憩闲章")
        r = loadout.check(want=loadout.WANT, slots=slots, clear_extra=True)
        self.assertEqual(r["missing"], [], "东西齐了，不该报缺")
        self.assertEqual([e["slot"] for e in r["extra"]], [3, 4])
        self.assertFalse(r["ok"], "有多余时不算完全达标")
        self.assertTrue(loadout.check(want=loadout.WANT, slots=slots,
                                      clear_extra=False)["ok"])

    def test_purchase_gate_ignores_extra(self):
        """购买段**不许**因为"有多余道具"就去买 —— 那会白花墨迹。

        真机形态：清单两件都在包里（位置也对），只是槽 3~6 还有旧道具
        ⇒ 应当报"不需要买"，把清理留给摆位。
        """
        f = loadout.LoadoutFiller.__new__(loadout.LoadoutFiller)
        f.log = lambda *_: None
        f.dry = False
        f.lr = type("LR", (), {"_save": lambda *a, **k: None,
                               "_dump": lambda *a, **k: None})()
        clicks = []
        f.lr._click_item = lambda it, label: clicks.append(it["text"])
        res = {"slots": bag(W_F, W_E, "燃烧的怨恨", "小憩闲章"),
               "n_occupied": 4, "reason": ""}
        out = {"ok": False, "steps": [], "missing": [], "bought": [], "spent": None,
               "reason": "", "dry": False}
        with patch.object(loadout, "read_slots", return_value=res):
            r = f._fill_on_page(out, "img", [], loadout.WANT)
        self.assertTrue(r["ok"], r["reason"])
        self.assertEqual(clicks, [], "有多余道具时绝不能去买东西")
        self.assertIn("多余", r["reason"], "要如实说明有多余道具待清理")


class WarehouseTests(unittest.TestCase):
    def test_name_inferred_card_center(self):
        """仓库卡片中心 = 名字中心 **上移 86px**（实测 10 张卡一致）。"""
        items = [{"text": W_E, "cx": 1245.5, "cy": 462.0},
                 {"text": "100/100", "cx": 1236.5, "cy": 323.5}]
        cards = loadout.read_warehouse(items)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], W_E)
        self.assertAlmostEqual(cards[0]["cy"], 462.0 - loadout.BAG_NAME_DY, places=1)
        self.assertTrue(cards[0]["full"])
        self.assertEqual(cards[0]["dur"], "100/100")

    def test_durability_is_not_mistaken_for_another_card(self):
        items = [{"text": W_E, "cx": 1245.5, "cy": 462.0},
                 {"text": "47/100", "cx": 1236.5, "cy": 409.0}]
        cards = loadout.read_warehouse(items)
        self.assertEqual([c["name"] for c in cards], [W_E], "耐久数字不该变成一张卡")
        self.assertFalse(cards[0]["full"])

    def test_durability_belongs_to_the_card_below_it(self):
        """★★ 实机坐标回归（`logs/_c5.png`）：耐久数字属于**它下方**那张卡。

        实测两行仓库卡（间距 ≈215），**上一行的数字相对下一行卡片中心也恰好是
        `dx≈0, dy≈-52`** ⇒ 宽松窗口 + "取最近"必然串行。这条钉住"行内唯一命中"：
          ① 燃烧的怨恨 (1074,508) 的 100/100 在 (1059,456)  ⇒ `full=True`；
          ② 谎言之眼 (1548,534) 的 47/100 在 (1538,481)   ⇒ `full=False`；
          ③ 上膛的猎枪 (1708,542) 的 24/24 在 (1691,489)  ⇒ `full=True`（满耐久）；
          ④ 第一行（TAB 图标行）**没有**耐久数字 ⇒ `dur=None`，不许抢下一行的。
        """
        items = [
            # 第一行（TAB 图标行，**不带**耐久数字）
            {"text": "小憩闲章", "cx": 1091.0, "cy": 379.2},
            {"text": "祝祷铃", "cx": 1249.0, "cy": 387.2},
            # 第二行：名字 + 各自的耐久（数字印在**卡片左上角 = 名字上方**，实拍坐标）
            {"text": "燃烧的怨恨", "cx": 1080.0, "cy": 594.5},
            {"text": "100/100", "cx": 1071.5, "cy": 456.0},
            {"text": "谎言之眼", "cx": 1554.0, "cy": 619.5},
            {"text": "47/100", "cx": 1538.0, "cy": 480.5},
            {"text": "上膛的猎枪", "cx": 1713.5, "cy": 627.5},
            {"text": "24/24", "cx": 1690.0, "cy": 488.5},
        ]
        cards = {c["name"]: c for c in loadout.read_warehouse(items)}
        self.assertEqual(cards["小憩闲章"]["dur"], None,
                         "第一行没有耐久数字，不许抢下一行的 100/100")
        self.assertEqual(cards["祝祷铃"]["dur"], None)
        self.assertEqual(cards["燃烧的怨恨"]["dur"], "100/100")
        self.assertTrue(cards["燃烧的怨恨"]["full"])
        self.assertEqual(cards["谎言之眼"]["dur"], "47/100")
        self.assertFalse(cards["谎言之眼"]["full"], "47/100 不是满耐久")
        self.assertEqual(cards["上膛的猎枪"]["dur"], "24/24")
        self.assertTrue(cards["上膛的猎枪"]["full"])

    def test_ambiguous_durability_is_not_guessed(self):
        """窗口里落进**两个**候选 ⇒ 分不清是谁的，就不下结论（`full=False`）。

        宁可"不知道"，也不要猜错 —— 猜错会让同名多张时挑到半耐久那张。
        """
        items = [{"text": W_E, "cx": 1200, "cy": 400},
                 {"text": "100/100", "cx": 1200, "cy": 348},
                 {"text": "47/100", "cx": 1200, "cy": 356}]
        cards = loadout.read_warehouse(items)
        self.assertIsNone(cards[0]["dur"], "有歧义时必须报'不知道'，不许猜")
        self.assertFalse(cards[0]["full"])

    def test_full_durability_preferred(self):
        half = card(W_E, x=1100, y=300, full=False)
        full = card(W_E, x=1500, y=600, full=True)
        self.assertIs(loadout._prefer_full([half, full]), full,
                      "同名多张应挑满耐久那张")


class PageKindTests(unittest.TestCase):
    """F：两页几何**不能混用** —— 先判页。

    ★★ 这里钉的是一条**真机踩到的缺陷**（2026-10-21）：`page_kind` 第一版只认
      「总计购买」，可那个按钮**只在购物车非空时才出现** ⇒ 购物车空着时，
      购买页被判成背包页，随后拿背包页几何去读购买页的画面（或反之）。
    """

    def test_purchase_page_detected_with_cart(self):
        items = [{"text": "道具背包", "cx": 1572, "cy": 314},
                 {"text": "总计购买 44000", "cx": 1600, "cy": 950}]
        self.assertEqual(loadout.page_kind(items), "purchase")

    def test_purchase_page_detected_with_EMPTY_cart(self):
        """★★ 购物车**空着**的购买页（无「总计购买」）也必须认出来。

        实测判据 = 顶部商品分类页签「进攻/探索/辅助」（两页 OCR 差集验证：背包页没有）。
        """
        items = [{"text": "道具背包", "cx": 1572, "cy": 314},
                 {"text": "全部", "cx": 1110, "cy": 251},
                 {"text": "进攻", "cx": 1247, "cy": 251},
                 {"text": "探索", "cx": 1384, "cy": 251},
                 {"text": "辅助", "cx": 1521, "cy": 251},
                 {"text": "最近出售", "cx": 1658, "cy": 251},
                 {"text": "背包", "cx": 65, "cy": 258}]
        self.assertEqual(loadout.page_kind(items), "purchase",
                         "购物车空着时购买页被误判 ⇒ 用错几何读出一屏假读数")

    def test_bag_page_detected_by_unique_markers(self):
        """背包页的独有标记：`随身背包` / `一键放入`（差集实测：购买页没有）。"""
        self.assertEqual(loadout.page_kind(
            [{"text": "随身背包", "cx": 356, "cy": 157}]), "bag")
        self.assertEqual(loadout.page_kind(
            [{"text": "键放入", "cx": 578, "cy": 944}]), "bag")

    def test_bag_page_legacy_markers_still_work(self):
        items = [{"text": "道具背包", "cx": 575.5, "cy": 290.75},
                 {"text": "键整理", "cx": 1400.0, "cy": 995.0}]
        self.assertEqual(loadout.page_kind(items), "bag")

    def test_anonymous_page_returns_none(self):
        self.assertIsNone(loadout.page_kind([{"text": "开始推演", "cx": 1800, "cy": 1030}]))

    def test_two_pages_have_different_geometry(self):
        """★ 两页的偏移必须是**两套**；合并成一套就会静默读错格子。"""
        self.assertNotEqual(tuple(loadout.SLOT_DX), tuple(loadout.BAG_DX[0]))
        self.assertNotEqual(tuple(loadout.SLOT_DY), tuple(loadout.BAG_DY[0]))

    def test_bag_slot_centers_are_left_to_right_top_to_bottom(self):
        """主人原话：顺序 = **从左到右、从上到下**。"""
        c = loadout.bag_slot_centers((575.5, 290.75))
        self.assertEqual(len(c), 6)
        row0, row1 = c[:3], c[3:]
        self.assertTrue(all(row0[i][0] < row0[i + 1][0] for i in range(2)), row0)
        self.assertTrue(all(row1[i][0] < row1[i + 1][0] for i in range(2)), row1)
        self.assertLess(max(y for _, y in row0), min(y for _, y in row1))


class ArmSlotTests(unittest.TestCase):
    """E：方案 A —— 实测槽位优先，回大厅清空。"""

    def _ctx(self):
        from tools.test_entry_fsm import context  # 复用同一套状态桩，避免另起一套
        ctx = context()
        ctx.inp.key_tap = __import__("unittest.mock", fromlist=["Mock"]).Mock()
        ctx.log = lambda *_: None
        return ctx

    def test_config_slot_used_when_nothing_measured(self):
        from tasks.states import Explore
        ctx = self._ctx()
        with patch.object(config, "WEAPON_ON_ENTRY", {"enabled": True, "slot": "1"}):
            st = Explore()
            st._weapon_armed = False
            st._arm_weapon(ctx)
        self.assertEqual([c.args[0] for c in ctx.inp.key_tap.call_args_list], ["1"])

    def test_measured_slot_overrides_config(self):
        """★★ 核心断言：实测说武器在 3 ⇒ 必须按 3（按 1 会切到夜视仪）。"""
        from tasks.states import Explore
        ctx = self._ctx()
        ctx.weapon_slot = "3"
        with patch.object(config, "WEAPON_ON_ENTRY", {"enabled": True, "slot": "1"}):
            st = Explore()
            st._weapon_armed = False
            st._arm_weapon(ctx)
        self.assertEqual([c.args[0] for c in ctx.inp.key_tap.call_args_list], ["3"],
                         "实测槽位必须覆盖配置值，否则左键不是攻击")

    def test_weapon_slot_reset_on_return_to_lobby(self):
        """回大厅 = 新一局 ⇒ 实测槽位必须清空（否则拿上一局的槽号按）。"""
        from tasks.states import Prepare
        ctx = self._ctx()
        ctx.weapon_slot = "3"
        Prepare().enter(ctx)
        self.assertIsNone(ctx.weapon_slot, "回大厅后必须清空实测槽位")

    def test_armed_slot_written_from_arrange_result(self):
        """`Prepare._run_loadout` 必须把 `arrange["armed_slot"]` 写进 ctx。"""
        from tasks.states import Prepare
        ctx = self._ctx()
        ctx.cap = object()
        ctx.inp = type("I", (), {"key_tap": lambda *a, **k: None})()
        prep = Prepare()
        with patch("core.loadout.LoadoutFiller") as F:
            F.return_value.run.return_value = dict(
                ok=True, bought=[], spent=0, reason="离线桩", armed_slot="3")
            prep._run_loadout(ctx)
        self.assertEqual(ctx.weapon_slot, "3")


class ArrangeLoopTests(unittest.TestCase):
    """`BagArranger.run()` 的循环纪律（**每拍重读**、上限、dry 零输入）。"""

    class _Inp:
        def __init__(self):
            self.taps, self.drags = [], []

        def tap(self, x, y, **kw):
            self.taps.append((x, y))

        def drag(self, p1, p2, total_ms=None, human=True):
            self.drags.append((p1, p2, total_ms))

    def make(self, reads, items=None, dry=False):
        arr = loadout.BagArranger(object(), self._Inp(), log=lambda *_: None, dry=dry)
        arr.lr = type("LR", (), {
            "_grab": lambda self: "img",
            "_scan": lambda self, img: (items or [{"text": "键整理", "cx": 1400, "cy": 995}]),
            "_click": lambda self, x, y, label: self.taps.append((x, y)) if hasattr(self, "taps") else None,
            "_save": lambda self, *a, **k: None,
            "_dump": lambda self, *a, **k: None,
            "_wait": lambda self, *a, **k: (True, [], 0.0),
        })()
        arr._select_items_tab = lambda its: True
        arr._read = lambda img, its: (reads.pop(0), "bag")
        return arr

    def test_dry_sends_no_input(self):
        reads = [dict(slots=bag(W_E, W_F), n_occupied=2, reason="")]
        arr = self.make(reads, dry=True)
        r = arr.run()
        self.assertFalse(r["ok"])
        self.assertIn("dry", r["reason"])
        self.assertEqual(arr.inp.taps, [])
        self.assertEqual(arr.inp.drags, [])

    def test_drag_once_then_reread(self):
        """拖一次就**重读**（互换会同时改两格，连拖必然错）。"""
        reads = [dict(slots=bag(W_E, W_F), n_occupied=2, reason=""),
                 dict(slots=bag(W_F, W_E), n_occupied=2, reason="")]
        arr = self.make(reads)
        with patch.object(loadout, "read_warehouse", return_value=[]):
            r = arr.run()
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(arr.inp.drags), 1, "拖一次就该重读，不能连拖")
        self.assertEqual(r["armed_slot"], "1", "武器（被遗忘的信仰）在槽 1")

    def test_max_steps_stops_instead_of_looping_forever(self):
        reads = [dict(slots=bag(W_E, W_F), n_occupied=2, reason="")] * 40
        arr = self.make(reads)
        arr.MAX_STEPS = 3
        with patch.object(loadout, "read_warehouse", return_value=[]):
            r = arr.run()
        self.assertFalse(r["ok"])
        self.assertIn("3", r["reason"])

    def test_unreadable_page_stops_without_input(self):
        arr = self.make([], items=[{"text": "开始推演", "cx": 1800, "cy": 1030}])
        arr._ensure_bag_page = lambda: (False, None, [], "不在大厅/背包页")
        r = arr.run()
        self.assertFalse(r["ok"])
        self.assertEqual(arr.inp.taps, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
