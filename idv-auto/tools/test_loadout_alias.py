"""补装商品别名、同卡报价和结算金额的离线回归；不会连接游戏或发真实输入。"""
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config
from core import loadout


def item(text, x, y):
    return {"text": text, "cx": x, "cy": y}


def slots(n=6):
    names = [name for _, name in loadout.WANT]
    # ⚠️ 2026-10-21：WANT 改为两件（主人拍板）⇒ 名字表比格子少，
    #   越界的格子一律 None（"占用但名字未读到"）。
    return {"anchor": (1572, 314), "slots": [
        {"n": i + 1, "occupied": i < n,
         "name": names[i] if i < min(n, len(names)) else None}
        for i in range(6)], "n_occupied": n, "reason": ""}


class AliasTests(unittest.TestCase):
    def filler(self):
        f = loadout.LoadoutFiller.__new__(loadout.LoadoutFiller)
        f.log = lambda _: None
        f.dry = False
        self.clicked = []
        f.lr = SimpleNamespace(
            _click_item=lambda hit, label: self.clicked.append((hit["text"], label)),
            _save=lambda _: None, _dump=lambda _: None)
        return f

    def test_only_confirmed_whole_name_alias_matches(self):
        self.assertTrue(loadout.same_item_name("提神嗔盒", "提神嗅盒"))
        self.assertTrue(loadout.same_item_name("提神嗅盒", "提神嗔盒"))
        self.assertTrue(loadout.same_item_name("被遗忘的信仰", "被遗忘的信仰"))
        for wrong in ("嗅盒", "提神盒", "提神嗔", "提神嗔盒说明", "提神嗔盒×3", "提神喷盒"):
            self.assertFalse(loadout.same_item_name(wrong, "提神嗅盒"), wrong)
        self.assertFalse(loadout.same_item_name("祝祷嗔盒", "祝祷嗅盒"))

    def test_alias_is_restricted_to_unique_shop_card(self):
        f = self.filler()
        hit = item("提神嗔盒", 1012, 728)
        self.assertIs(f._find_shop_item([item("提神嗅盒", 1572, 728), hit], "提神嗅盒"), hit)
        for outside in (item("提神嗔盒", 66, 500), item("提神嗔盒", 1012, 140),
                        item("提神嗔盒", 1400, 728)):
            self.assertIsNone(f._find_shop_item([outside], "提神嗅盒"))
        self.assertIsNone(f._find_shop_item([hit, item("提神嗅盒", 780, 728)], "提神嗅盒"))
        self.assertIsNone(f._find_shop_item([item("提神嗔盒说明", 1012, 728)], "提神嗅盒"))

    def test_money_parser_does_not_guess_durability_or_units(self):
        for text, expected in (("8000", 8000), ("8,000", 8000), ("73，000", 73000),
                               ("８０００", 8000), (" 0 ", 0)):
            self.assertEqual(loadout.parse_money_amount(text), expected)
        for text in ("100/100", "24/24", "125.17万", "8O00", "8 000", "8,00", "8000墨迹", "-8000", ""):
            self.assertIsNone(loadout.parse_money_amount(text), text)

    def test_price_is_from_same_card_below_name(self):
        f = self.filler()
        name = item("提神嗔盒", 1012, 728)
        words = [name, item("100/100", 974, 569), item("8000", 1026, 776),
                 item("6000", 794, 776), item("20000", 1028, 460)]
        self.assertEqual(f._read_shop_price(words, name), 8000)
        self.assertIsNone(f._read_shop_price(words + [item("9000", 1020, 777)], name))

    def test_cart_amount_ignores_other_rows_and_requires_unique_quote(self):
        f = self.filler()
        button = item("总计购买", 1570, 950)
        total = item("44000", 1754, 947)
        words = [button, total, item("8000", 1800, 776), item("1251700", 1750, 50),
                 item("100/100", 1755, 951)]
        self.assertEqual(f._read_cart_total(words), 44000)
        self.assertIsNone(f._read_cart_total(words + [item("73000", 1760, 950)]))
        self.assertEqual(f._read_cart_total([item("总计购买 73,000", 1600, 950)]), 73000)

    def test_live1_record_reproduces_alias_and_current_price(self):
        path = Path(__file__).resolve().parents[1] / "logs/takeover_20260930/live1.log"
        self.assertTrue(path.exists(), "本回归需要保留 live1 OCR 记录")
        words = []
        pattern = re.compile(r"\[repair\]\s+\(\s*(\d+),\s*(\d+)\)\s+(.+)$")
        for line in path.read_text(encoding="utf-8").splitlines():
            match = pattern.search(line)
            if match:
                words.append(item(match[3], int(match[1]), int(match[2])))
        f = self.filler()
        hit = f._find_shop_item(words, "提神嗅盒")
        self.assertIsNotNone(hit)
        self.assertEqual((hit["text"], hit["cx"], hit["cy"]), ("提神嗔盒", 1012, 728))
        self.assertEqual(f._read_shop_price(words, hit), 8000)

    def run_fill(self, visible_price, cart_price):
        f = self.filler()
        initial = slots()
        initial["slots"][0].update(occupied=False, name=None)
        initial["n_occupied"] = 5
        complete = slots()
        # ⚠️ 2026-10-21：WANT 改两件（被遗忘的信仰/谎言之眼），商品名必须取自 WANT，
        #   否则 _fill_on_page 在网格里读不到缺件名会直接停手。
        want_name = loadout.WANT[0][1]
        shop = [item(want_name, 1012, 728), item(str(visible_price), 1026, 776)]
        quote = shop + [item("总计购买", 1570, 950), item(str(cart_price), 1754, 947)]
        f._scan = unittest.mock.Mock(side_effect=[("initial", shop), ("quoted", quote),
                                                 ("quoted", quote), ("done", shop)])
        f._wait_slots = lambda *a, **kw: (True, complete)
        out = {"ok": False, "steps": [], "missing": [], "bought": [], "spent": None, "reason": ""}
        with patch.object(loadout, "read_slots", side_effect=lambda image, **_: initial if image == "initial" else complete), \
                patch.object(loadout.time, "sleep"):
            result = f._fill_on_page(out, "initial", shop, loadout.WANT)
        return result, list(self.clicked)

    def test_current_quote_determines_spent_not_historical_budget(self):
        result, clicks = self.run_fill(9000, 9000)
        want_name = loadout.WANT[0][1]
        self.assertTrue(result["ok"], json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["spent"], 9000)
        self.assertEqual(result["quoted_prices"], {want_name: [9000]})
        self.assertEqual([text for text, _ in clicks], [want_name, "总计购买"])

    def test_quote_mismatch_stops_before_checkout_or_more_purchases(self):
        result, clicks = self.run_fill(8000, 16000)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["spent"])
        self.assertIn("不结算", result["reason"])
        self.assertEqual([text for text, _ in clicks], [loadout.WANT[0][1]])

    def test_full_pending_cart_is_not_mistaken_for_owned_items(self):
        f = self.filler()
        out = {"ok": False, "steps": [], "missing": [], "bought": [], "spent": None, "reason": ""}
        with patch.object(loadout, "read_slots", return_value=slots()):
            result = f._fill_on_page(out, "cart", [item("总计购买", 1570, 950),
                                                   item("73000", 1754, 947)], loadout.WANT)
        self.assertFalse(result["ok"])
        self.assertIn("未结算购物车", result["reason"])
        self.assertEqual(self.clicked, [])

    def test_read_slots_merges_marquee_split_name_and_ignores_durability(self):
        """真机 191347/182308 实录：长名字跑马灯被拆成两框（如「忘的信仰」+「祁」），必须横向拼接而非覆盖。"""
        import numpy as np
        blank = np.full((1080, 1920, 3), 220, dtype=np.uint8)
        items_191347 = [
            item("道具背包", 1571.5, 313.5),
            item("忘的信仰", 1381.0, 534.5),
            item("祁", 1458.0, 531.5),
            item("100/100", 1371.0, 397.5),
        ]
        res1 = loadout.read_slots(blank, items=items_191347)
        self.assertEqual(res1["slots"][0]["name"], "忘的信仰祁")
        self.assertEqual(loadout.missing_items(slots=res1["slots"]), ["谎言之眼"])

        items_182308 = [
            item("道具背包", 1571.5, 313.5),
            item("100/100", 1371.0, 397.5),
            item("谎言之眼", 1395.0, 534.0),
            item("信仰", 1539.0, 526.2),
            item("被遗", 1622.0, 522.5),
        ]
        res2 = loadout.read_slots(blank, items=items_182308)
        self.assertEqual(res2["slots"][0]["name"], "谎言之眼")
        self.assertEqual(res2["slots"][1]["name"], "信仰被遗")
        self.assertEqual(loadout.missing_items(slots=res2["slots"]), [])

    def test_locate_shop_item_switches_category_tab_and_scroll_fallback_and_d006(self):
        """首屏「全部」不含谎言之眼 → 切「探索」页签找回并完成 45000 结算；页签无时支持拖拽滚动；D006 False 停用。"""
        f = self.filler()
        f.inp = type("_Inp", (), {"drag": unittest.mock.Mock()})()
        tabs = [item("全部", 291, 139), item("进攻", 477, 140),
                item("探索", 664, 139), item("辅助", 850, 140)]
        shop_all = tabs + [item("被遗忘的信仰", 1013, 413), item("20000", 1028, 460)]
        shop_explore = tabs + [item("谎言之眼", 546, 412), item("25000", 562, 460)]
        checkout_ready = tabs + [item("总计购买", 1565, 951), item("45000", 1754, 945)]

        s_empty = slots(0)
        s_one = slots(1)
        s_one["slots"][1].update(occupied=False, name=None)
        s_two = slots(2)
        s_two["slots"][0].update(occupied=True, name="忘的信仰祁")
        s_two["slots"][1].update(occupied=True, name="谎言之眼")

        f._scan = unittest.mock.Mock(side_effect=[
            ("s1", shop_all),
            ("s1_quote", shop_all + [item("总计购买", 1565, 951), item("20000", 1754, 945)]),
            ("s2", shop_all + [item("总计购买", 1565, 951), item("20000", 1754, 945)]),
            ("s2_tab", shop_explore + [item("总计购买", 1565, 951), item("20000", 1754, 945)]),
            ("s2_quote", shop_explore + [item("总计购买", 1565, 951), item("45000", 1754, 945)]),
            ("recheck", checkout_ready),
            ("done", tabs),
        ])
        f._wait_slots = unittest.mock.Mock(side_effect=[(True, s_one), (True, s_two)])
        f._arrange = lambda want=None: {"ok": True, "skipped": True, "stages": [], "armed_slot": None}
        out = {"ok": False, "steps": [], "missing": [], "bought": [], "spent": None, "reason": ""}

        def _fake_slots(im, **_):
            if im == "init":
                return s_empty
            if im == "recheck":
                return s_two
            return s_two

        with patch.dict(config.LOADOUT, {"shop_browse_enabled": True, "shop_scroll_max": 2}), \
                patch.object(loadout, "read_slots", side_effect=_fake_slots), \
                patch.object(loadout.time, "sleep"):
            res = f._fill_on_page(out, "init", shop_all, loadout.WANT)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["spent"], 45000)
        self.assertEqual([t for t, _ in self.clicked], ["被遗忘的信仰", "探索", "谎言之眼", "总计购买"])

        # 页签切换未命中 → 回「全部」拖拽向下滚动找回
        f2 = self.filler()
        drags = []
        f2.inp = type("_Inp2", (), {"drag": lambda _s, a, b, total_ms=None: drags.append((a, b, total_ms))})()
        scrolled_page = tabs + [item("谎言之眼", 780, 728)]
        f2._scan = unittest.mock.Mock(side_effect=[
            ("t1", tabs), ("t2", tabs), ("t3", tabs),
            ("all", tabs), ("scroll1", scrolled_page),
        ])
        with patch.dict(config.LOADOUT, {"shop_browse_enabled": True, "shop_scroll_max": 2}), \
                patch.object(loadout.time, "sleep"):
            hit, _ = f2._locate_shop_item(shop_all, "谎言之眼")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["text"], "谎言之眼")
        self.assertEqual(len(drags), 1)

        # D006 回退：shop_browse_enabled=False → 只查首屏，不切页也不拖拽
        f3 = self.filler()
        f3.inp = type("_Inp3", (), {"drag": unittest.mock.Mock()})()
        f3._scan = unittest.mock.Mock(side_effect=AssertionError("关闭跨页浏览不应触发重扫"))
        with patch.dict(config.LOADOUT, {"shop_browse_enabled": False}):
            hit_off, _ = f3._locate_shop_item(shop_all, "谎言之眼")
        self.assertIsNone(hit_off)
        self.assertEqual(self.clicked, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
