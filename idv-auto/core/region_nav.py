# -*- coding: utf-8 -*-
"""区域级导航：**并存**在 `EntryNode` 的全局锚点之后作兜底。

━━ 为什么（2026-10-04 用户拍板"并存"）━━
`EntryNode` 靠**全局锚点**（右墙双门形 + 喷泉上弧）定位，真机 `logs/_q2.stdout.log`：
    「右墙双门形 响应 0.468 < 0.900」→ 节点失败
⇒ 中途接管/角色不在锚点附近就崩。用户的区域编号图给了第二条路：
    **先认出"我在哪个区域"，再用该区域的知识**。
⚠️ 但区域识别精度是 **85.7%**（`core/region_id.py`），不是 100% ⇒
   **不能直接替换锚点**，而是**并存**：
     ① 锚点成功 ⇒ 用锚点（精确、已验证）
     ② 锚点失败 ⇒ **用区域识别兜底**（认出区域 → 查知识 → 给走向）
   风险低、可回退（`region_fallback=False` 一键关掉）。

━━ 能力链 ━━
    关图 3D ─► 区域识别(85.7%) ─► 区域知识表 ─► "我在绿4，雕像在此，按 F 拿缪斯盒子"
                                              └► "逆时针下一个是红5"
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.region_id import RegionRecognizer  # noqa: E402
from core.region_knowledge import REGION_KNOWLEDGE, ROUTE_ORDER  # noqa: E402

#: 相似度低于它就判「不确定」（走错区比不走更糟，用户 2026-10-04 认可此原则）
MIN_CONFIDENCE = 0.70


class RegionNav:
    """区域级导航：识别 → 知识 → 走向。供 `EntryNode` 兜底用。

    ⚠️ 构造成本低（直方图原型，几十毫秒），可跨局复用单例。
    """

    def __init__(self, recognizer=None, min_confidence=MIN_CONFIDENCE):
        self.recognizer = recognizer or RegionRecognizer()
        self.min_confidence = float(min_confidence)

    # ---------------- 识别 ----------------
    def locate(self, img):
        """识别一帧 → `(区域ID, 相似度, 是否可信)`。

        相似度 < `min_confidence` ⇒ `可信=False`、区域给 `None`（**不硬认**）。
        """
        rid, d = self.recognizer.identify(img)
        if rid is None or d < self.min_confidence:
            return (None, d, False)
        return (rid, d, True)

    # ---------------- 知识 ----------------
    def knowledge(self, region_id):
        """该区域的知识（产出/走向/特殊动作）。认不出给 `{}`。"""
        return dict(REGION_KNOWLEDGE.get(region_id) or {})

    def guidance(self, region_id):
        """一句话行动指引（给日志/决策用）。"""
        k = self.knowledge(region_id)
        if not k:
            return "区域未知"
        parts = [f"在{k.get('kind','?')}【{region_id}】"]
        if k.get("special"):
            parts.append(f"动作：{k['special']}")
        loot = k.get("loot") or []
        if loot:
            parts.append("产出：" + "；".join(loot))
        if k.get("next"):
            parts.append(f"下一站：{k['next']}")
        return " ｜ ".join(parts)

    def next_region(self, region_id):
        """逆时针一圈的下一个区域（闭环）。认不出给 `None`。"""
        k = self.knowledge(region_id)
        return k.get("next")

    # ---------------- 兜底决策 ----------------
    def fallback_plan(self, img, current=None):
        """锚点失败时的兜底：识别区域 → 给出行动。

        返回 `{region, conf, ok, guidance, next, action}`：
          · `ok=False` ⇒ 识别不确定（调用方**别乱走**，宁可停住）
          · `action` ∈ {"interact", "proceed", "unstick", "hold"}
        """
        rid, d, ok = self.locate(img)
        out = {"region": rid, "conf": d, "ok": ok, "guidance": None,
               "next": None, "action": "hold"}
        if not ok:
            out["guidance"] = "区域不确定（%.2f < %.2f）⇒ 停住不乱走" % (
                d, self.min_confidence)
            return out
        out["guidance"] = self.guidance(rid)
        out["next"] = self.next_region(rid)
        k = self.knowledge(rid)
        if k.get("special") and "雕像" in str(k.get("special")):
            out["action"] = "interact"        # 绿4：按 F 拿缪斯盒子
        elif k.get("special") and "台阶" in str(k.get("special")):
            out["action"] = "unstick"         # 绿7：走+跳过台阶
        else:
            out["action"] = "proceed"
        return out
