# -*- coding: utf-8 -*-
"""端到端验证：真因 B 修复（**地图重开 ⇒ 无条件重切全览**）。

════════════════════════════════════════════════════════════════
为什么光有单元测试不够
════════════════════════════════════════════════════════════════
单元测试用**假 reader**（`view` 直接给定）。真机帧才能证明：
  ① 真机那张假阳帧（`viewfix4/03`）喂进 `view()` **确实**返回 `fullview`
     —— 即"假阳"是可复现的事实，不是我读日志读错了；
  ② 修复后的 `tick` 在这张假阳帧上**仍会点**（旧逻辑在这里一次都不点）。

════════════════════════════════════════════════════════════════
真机事实（`tools/probe_viewfix4.py --tap`，同地点零移动）
════════════════════════════════════════════════════════════════
    帧                         view()      金盘 area   盘心
    01_initial                 myloc       502        (1086,539)
    02_tap_fullview            fullview    81         (1066,799)
    03_tap_mylocation          fullview ❌ 87         (1086,539)   ← 假阳
    04_tap_fullview_again      fullview    81         (1066,799)   （与 02 逐像素同）

  03 的盘心 `(1086,539)` 与 01 **逐点相同**（myloc 钉死点），角色**没动过**
  ⇒ 若真是全览，盘心必然还在 `(1066,799)` ⇒ **03 真身是 myloc**。

用法：python tools/verify_reopen_reswitch.py
"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

import config
from core import hud, indoor_route as ir
from core import nav as _nav

D = os.path.join(config.LOG_DIR, "viewfix4")
BTN = tuple(config.MAP_UI["fullview"])
FAILS = []


def check(name, cond, detail=""):
    print("  [%s] %s%s" % ("PASS" if cond else "FAIL", name,
                           ("  -- %s" % detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def load(tag):
    p = os.path.join(D, "%s.png" % tag)
    if not os.path.exists(p):
        return None
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def main():
    print("=" * 62)
    print("真因 B 端到端验证：地图重开 ⇒ 无条件重切全览")
    print("=" * 62)

    f01 = load("01_initial")
    f03 = load("03_tap_mylocation")
    if f01 is None or f03 is None:
        print("!! 缺真机帧 —— 先跑 tools/probe_viewfix4.py --tap")
        return 1

    # ---------- ① 假阳是可复现的事实（用真帧，不用假 reader）----------
    print()
    print("① 先证「假阳」是真事实（真机帧喂真实 view()）")
    mr = hud.MapReader()
    v01, v03 = mr.view(f01), mr.view(f03)
    c01 = c03 = None
    for img, slot in ((f01, "a"), (f03, "b")):
        for rec in mr._gold_blobs(img):
            if any(mr._in_band(rec, b) for b in hud.MAP_PLAYER_BANDS.values()):
                if slot == "a":
                    c01 = (rec["area"], rec["center"])
                else:
                    c03 = (rec["area"], rec["center"])
                break
    check("真机帧 01（真身 myloc）→ view()=myloc", v01 == "myloc", f"v={v01} {c01}")
    check("真机帧 03（真身 myloc）→ view()=**fullview**（假阳复现）",
          v03 == "fullview", f"v={v03} {c03}（面积 {c03[0] if c03 else '?'}）")
    check("两帧的**盘心相同** ⇒ 角色没动、视图却'变'了 ⇒ 只能是视图口径不同",
          c01 and c03 and c01[1] == c03[1],
          f"01={c01[1] if c01 else None} 03={c03[1] if c03 else None}")

    # ---------- ② 修复后：假阳帧上仍会点 ----------
    print()
    print("② 修复后：**用真机假阳帧**驱动真实 tick，必须仍发出点击")

    class _RealReader:
        """真 `MapReader`，但固定返回给定帧（让 tick 拿到真读数）。"""

        def __init__(self, img):
            self.img = img
            self._r = hud.MapReader()

        def read(self, img=None):
            return self._r.read(self.img)

    def run(frames, *, dirty, max_try=3, switch=True, ticks=3):
        logs, taps = [], []
        r = ir.IndoorRoute(cfg={"enabled": True, "expect_view": "fullview",
                                "view_switch": switch, "view_switch_wait": 0.0,
                                "view_switch_max_try": max_try, "calib": False},
                           log=logs.append)
        r._map_open = True
        cur = {"f": frames[0]}
        ctx = types.SimpleNamespace(
            motion=types.SimpleNamespace(move=lambda **k: None),
            frame=frames[0],
            inp=types.SimpleNamespace(tap=lambda x, y: taps.append((x, y))),
            grab=lambda: None,
            perceive=lambda: {"guide": None, "radar": {}},
            log=logs.append,
        )
        fake = _RealReader(frames[0])
        old = getattr(_nav, "_READER", None)
        _nav._READER = fake
        if dirty:
            r._note_map_reopened()
        try:
            for i in range(ticks):
                r.tick(ctx, now=float(i), act=lambda c, l, rd, fn, *a: fn(*a))
        finally:
            if old is None:
                del _nav._READER
            else:
                _nav._READER = old
        return taps, logs, r

    taps_new, logs_new, r_new = run([f03], dirty=True)
    check("★ 修复后：假阳帧 + 「地图刚重开」⇒ **仍点了「全览」**（旧逻辑在这里一次都不点）",
          taps_new == [BTN], f"taps={taps_new}")
    check("★ 点击后脏标记已清（不会每拍都点、烧光预算）",
          r_new._view_dirty is False, f"_view_dirty={r_new._view_dirty}")

    # 对照：不置脏标记（= 旧逻辑的输入条件）⇒ 假阳下**不点**
    taps_old, _, _ = run([f03], dirty=False, ticks=1)
    check("对照（旧逻辑）：不置脏标记时，假阳帧**一次都不点** ⇒ 静默失效",
          taps_old == [], f"taps={taps_old}")

    # ---------- ③ 脏标记是"一次性事件"，不是"重试状态" ----------
    print()
    print("③ 脏标记语义：**处理一次就清**（不是「没生效就每拍重试」）")
    print("   —— 否则会每拍点一次，把 max_try 瞬间烧光。有界兜底由 `_view_try` 把守。")
    taps_t, logs_t, r_t = run([f03], dirty=True, max_try=2, ticks=6)
    check("单次重开：**恰好点 1 次**（脏标记清后不再点 —— 这是设计，不是漏判）",
          len(taps_t) == 1, f"n={len(taps_t)}")
    check("确实走的是 `_view_dirty` 那条分支（日志里有「已点「全览」」）",
          any("已点「全览」" in s for s in logs_t), f"logs={logs_t[:2]}")
    check("脏标记已清、预算未烧完（`_view_try` 只用了 1）",
          r_t._view_try == 1, f"_view_try={r_t._view_try}")

    # ---------- ④ 正常帧不该被误伤 ----------
    print()
    print("④ 真机**全览帧**（02）上点一下也应无害（幂等前提）")
    f02 = load("02_tap_fullview")
    if f02 is not None:
        check("02 帧 view()=fullview（真全览）", mr.view(f02) == "fullview",
              f"v={mr.view(f02)}")

    print()
    print("=" * 62)
    if FAILS:
        print("失败 %d 项：%s" % (len(FAILS), FAILS))
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
