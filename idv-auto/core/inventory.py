# -*- coding: utf-8 -*-
"""局内底部 1~4 道具槽语义识别（嗅盒 / 武器 / 夜视仪）。

为什么需要它：
  · `_arm_weapon` 以前只信大厅 OCR 的槽号；局内物品栏顺序可能被上一局遗留状态
    改写（真机 `logs/_cf.png`：槽1=谎言之眼、槽2=谎言之眼、槽3=被遗忘的信仰）。
  · 遇怪时必须按**武器真正所在的槽**（主键盘 1/2/3/4，不是小键盘），不能盲按 1。
  · 嗅盒启用会把武器切走；识别出嗅盒槽后，才不会被“嗅盒开/关”状态骗。

识别方式：固定 UI 的**图标模板匹配**（游戏内 1920×1080 截屏取样）：
  `templates/item_weapon.png`  被遗忘的信仰（法杖/短杖）
  `templates/item_sniff.png`   提神嗅盒（打开/关闭外观一致，耐久条在下方）
  `templates/item_nv.png`      谎言之眼（绿色镜片）
  ⚠️ 图标背景是半透明世界画面，所以模板取图标本体 + 小背景；用 search ROI 而不是
     逐像素相等。离线实测：正样本最高 0.645~1.000，空格/异类最高 0.257。
  ⚠️ 阈值 0.58 是正负样本中点；新增武器/道具模板时必须重跑
     `tools/test_item_slots.py` 的两张真机样本，不能只看一张。
"""
from __future__ import annotations

import os

import cv2

from . import hud

# 槽心（与 hud.ITEM_SLOT_CX 同一套；y 是图标中心，不是数字标签中心）
SLOT_ICON_CY = 990
SLOT_SEARCH_HALF = (78, 55)       # (dx, dy) 搜索窗半径
TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "templates")
ITEM_TEMPLATES = {
    "weapon": "item_weapon.png",
    "sniff": "item_sniff.png",
    "nv": "item_nv.png",
}
MIN_SCORE = 0.58
# 未见过的武器（如上膛的猎枪）没有局内底部图标模板；空槽实测最高只有 0.257。
# 若整排 1~4 里**只有一个**「unknown 但分数 ≥0.35」的槽，它是武器的概率最高，
# 作为兜底武器槽；多个 unknown 时不猜（宁可回退旧默认，避免把道具当武器按）。
UNKNOWN_MIN_SCORE = 0.35


class SlotItemReader:
    """读底部 1~4 槽的图标，返回槽位语义与置信度。"""

    def __init__(self, template_dir=None, min_score=MIN_SCORE, log=None):
        self.template_dir = template_dir or TEMPLATE_DIR
        self.min_score = float(min_score)
        self.log = log or (lambda _m: None)
        self._templates = {}
        self._load_failed = False
        self._load()

    def _load(self):
        for kind, name in ITEM_TEMPLATES.items():
            path = os.path.join(self.template_dir, name)
            tpl = cv2.imread(path, cv2.IMREAD_COLOR)
            if tpl is None or tpl.size == 0:
                self._load_failed = True
                self.log("[道具槽] 模板读不到：%s" % path)
                continue
            self._templates[kind] = tpl

    def _slot_score(self, img, slot):
        cx = int(hud.ITEM_SLOT_CX[str(slot)])
        cy = int(SLOT_ICON_CY)
        hx, hy = SLOT_SEARCH_HALF
        x0, x1 = max(0, cx - hx), min(img.shape[1], cx + hx)
        y0, y1 = max(0, cy - hy), min(img.shape[0], cy + hy)
        roi = img[y0:y1, x0:x1]
        best = ("unknown", 0.0)
        for kind, tpl in self._templates.items():
            if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
                continue
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            score = float(res.max()) if res.size else 0.0
            if score > best[1]:
                best = (kind, score)
        return best

    def is_sniff_active(self, img, result=None):
        """按**识别出的嗅盒槽**读耐久条是否处于启用态。

        旧 `hud.ItemSlotReader` 把 1/2/3 写死成嗅盒；真机 loadout 里槽1=武器、
        槽2/3=夜视时，武器/夜视的耐久条会被误报成“嗅盒启用”，Q 扫描于是整局跳过。
        这里先按图标模板找出真正的嗅盒槽，再去读那几槽的条；找不到嗅盒一律 False。
        """
        r = result or self.read(img)
        slots = tuple((r or {}).get("sniff_slots") or ())
        if not slots or img is None or getattr(img, "shape", None) is None:
            return False
        try:
            bars = hud.ItemSlotReader(log=self.log).read(img, slots=slots).get("bars") or {}
        except Exception as e:                       # noqa: BLE001
            self.log("[道具槽] 嗅盒条读取异常，按未启用处理：%r" % (e,))
            return False
        return any((bars.get(s) or {}).get("state") == "active" for s in slots)

    def read(self, img):
        """返回 `{ok, slots: {1..4: {kind, score}}, weapon_slot, weapon_guess,
        weapon_confident, sniff_slots, nv_slots}`。

        `kind` ∈ weapon/sniff/nv/unknown；`weapon_slot` 仅当最高武器分 ≥ 阈值时给出，
        多个槽都像武器时取分数最高的一个（避免把两个相似图标都当成武器）。
        `weapon_confident`：True = 来自真实武器模板匹配；False = unknown 兜底猜测
        （`weapon_guess=True`）或没识别到武器。**`weapon_slot` 取值语义不变**。
        """
        out = {"ok": False, "slots": {}, "weapon_slot": None,
               "weapon_guess": False, "weapon_confident": False,
               "sniff_slots": [], "nv_slots": [], "reason": ""}
        if img is None or getattr(img, "shape", None) is None or self._load_failed:
            out["reason"] = "no_frame_or_template"
            return out
        if img.shape[0] < 1080 or img.shape[1] < 1920:
            out["reason"] = "frame_not_1920x1080"
            return out
        for slot in ("1", "2", "3", "4"):
            kind, score = self._slot_score(img, slot)
            if score < self.min_score:
                kind = "unknown"
            out["slots"][slot] = {"kind": kind, "score": round(float(score), 3)}
            if kind == "sniff":
                out["sniff_slots"].append(slot)
            elif kind == "nv":
                out["nv_slots"].append(slot)
        weapons = [(s, d["score"]) for s, d in out["slots"].items() if d["kind"] == "weapon"]
        if weapons:
            out["weapon_slot"] = max(weapons, key=lambda kv: kv[1])[0]
            # ★ 2026-12-05 idv_b13_stability：真实武器模板匹配才算 confident；
            #   unknown 兜底只是猜测（weapon_guess=True），不得当可靠武器槽。
            out["weapon_confident"] = True
        else:
            # 未见过的武器兜底：只有一个“高分 unknown”才认，空槽 0.257 不认。
            guesses = [(s, d["score"]) for s, d in out["slots"].items()
                       if d["kind"] == "unknown" and float(d["score"]) >= UNKNOWN_MIN_SCORE]
            if len(guesses) == 1:
                out["weapon_slot"] = guesses[0][0]
                out["weapon_guess"] = True
        out["ok"] = True
        return out

    def describe(self, result):
        """日志用的一行摘要（不打印整张模板分数）。"""
        if not result or not result.get("ok"):
            return "道具槽=未识别"
        parts = []
        for s in ("1", "2", "3", "4"):
            d = (result.get("slots") or {}).get(s) or {}
            k = d.get("kind") or "unknown"
            zh = {"weapon": "武器", "sniff": "嗅盒", "nv": "夜视", "unknown": "空/未知"}.get(k, k)
            parts.append("%s:%s(%.2f)" % (s, zh, float(d.get("score") or 0.0)))
        return "道具槽=" + " ".join(parts) + " 武器槽=%s" % (result.get("weapon_slot") or "-")
