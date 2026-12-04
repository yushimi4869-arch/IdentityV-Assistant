"""道具清单检测 / 补齐探针。

用法::

    $PY tools/loadout_probe.py                 # **只检测**（零输入，默认）
    $PY tools/loadout_probe.py --fill --dry    # 补齐流程**演练**：只报"会点哪、花多少"
    $PY tools/loadout_probe.py --fill          # 补齐：**会真的买**（加入购物车 + 点总计购买结算）
    $PY tools/loadout_probe.py --inst 3        # 换实例

前提：画面停在**备战大厅**或**购买页**（备战大厅 → 背包 → 购买）。
两个都不是时它只报"认不出"，绝不猜坐标（见 `core/loadout.py` 文件头）。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                              # noqa: E402
from core import capture, input as idv_input, loadout       # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inst", type=int, default=None)
    ap.add_argument("--fill", action="store_true",
                    help="补齐（会真的买并结算！）—— 不加则只做零输入检测")
    ap.add_argument("--dry", action="store_true",
                    help="配 --fill：只报计划，一个输入都不发")
    args = ap.parse_args()
    inst = config.EMU_INSTANCE if args.inst is None else args.inst

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = None
    try:
        if args.fill:
            inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                       transform=config.INPUT_TRANSFORM)
            f = loadout.LoadoutFiller(cap, inp, log=print, dry=args.dry,
                                      evid_dir=os.path.join("logs", "loadout"))
            print("=" * 66)
            print("  道具补齐 ｜ 实例 %d ｜ %s" % (inst, "dry（零输入）" if args.dry else "**真买**"))
            print("=" * 66)
            res = f.run()
            print("\n===== 结果 =====")
            for s in res["steps"]:
                print("  " + s)
            print("  ok=%s ｜ 买入 %s ｜ 花费 %s 墨迹" %
                  (res["ok"], res["bought"] or "无", res["spent"]))
            print("  reason: %s" % res["reason"])
            return 0 if res["ok"] else 1

        img = cap.grab()
        r = loadout.read_slots(img)
        print("=" * 66)
        print("  道具背包检测 ｜ 实例 %d" % inst)
        print("=" * 66)
        if not r["slots"]:
            print("[FAIL] %s" % r["reason"])
            return 1
        print("锚点「%s」@ (%.0f,%.0f) ｜ 已占用 %d/6"
              % (loadout.KEY_ITEMBAG, r["anchor"][0], r["anchor"][1], r["n_occupied"]))
        print("\n  %-4s %-12s %8s %-6s %s" % ("槽", "中心", "有色%", "占用", "OCR 名称"))
        for s in r["slots"]:
            print("  %-4d (%4d,%4d) %8.2f %-6s %s"
                  % (s["n"], s["cx"], s["cy"], s["colored"],
                     "✔ 有" if s["occupied"] else "· 空", s["name"] or "-"))

        c = loadout.check(slots=r["slots"])
        print("\n===== 与期望清单比对（3 嗅盒@1/2/3 + 信仰@4 + 烟炉 + 眼）=====")
        for d in c["detail"]:
            print("  槽%d 期望 %-12s → %s"
                  % (d["slot"], d["want"], "已占用" if d["occupied"] else "**缺**"))
        if c["ok"]:
            print("\n  ✅ 齐全 —— 六件都在，可以开跑。")
        else:
            print("\n  ⚠️ 还缺 %d 件：" % len(c["missing"]))
            for m in c["missing"]:
                print("     槽%s → 买「%s」（参考价 %s 墨迹）"
                      % (m["slot"], m["item"], loadout.SHOP_PRICE.get(m["item"], "未标定")))
        return 0
    finally:
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
