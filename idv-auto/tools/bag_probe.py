"""背包 / 购买界面探针 —— 打开「备战大厅 → 背包 → 购买」并抓帧存档。

★ 为什么要有它：用户 2026-09-29 要求做「准备大厅 → 背包 → 购买 → 检测槽位 →
按顺序买 6 件道具（3 提神嗅盒在槽1/2/3 + 被遗忘的信仰在槽4 + 祝祷烟炉 + 谎言之眼）」。
项目里已有「备战大厅 → 背包」的链路（`core/lobby.py::LobbyRepair` 走这条去维修），
但**购买界面一张样本都没有** —— 按项目铁律「**拿到样本前不许凭猜写判据**」，
先用这个探针把界面拿回来（存帧 + 整屏 OCR 全文），再谈写检测/购买代码。

⚠️ **本探针只打开界面，不买任何东西**：购买页里**一个"确认/购买"都不点**。
   全程每步都用 OCR 校验（认得界面才往下走，认不出**立刻停手**并 dump 现场）。

用法::

    $PY tools/bag_probe.py            # dry（默认）：**零输入**，只 OCR + 报"会点哪里"
    $PY tools/bag_probe.py --go       # 真点：打开背包 → 购买 → 抓帧 ×N → ESC 返回

存帧目录：`logs/bag_probe/`（`.jpg`，带时间戳 tag）。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                              # noqa: E402
from core import capture, input as idv_input, lobby         # noqa: E402

EVID_DIR = os.path.join("logs", "bag_probe")
KEY_LOBBY = "开始推演"       # 只在大厅出现（`hud.MODE_KEYS["lobby"]` 同源）
KEY_BAG_NAV = "背包"         # 底部导航（进入背包界面后**左侧栏也有**一个，所以按 y 区分）
KEY_BAG_OPEN = "随身背包"    # 背包真的打开了的判据
KEY_BUY = "购买"             # 左侧栏；同排还有「出售」「套装管理」
KEY_SELL = "出售"


def _pick_bottom(items, key, y_min=850):
    """在**底部导航带**里找 `key`（排除背包界面左侧栏那个同名的）。"""
    for it in items:
        if it["text"] == key and it["cy"] >= y_min:
            return it
    return None


def _pick_left(items, key, x_max=360):
    """在**左侧栏**里找 `key`（"购买"只在左侧栏；"购买道具(V)"那种在别处）。"""
    for it in items:
        if it["text"] == key and it["cx"] <= x_max:
            return it
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--go", action="store_true", help="真点（默认 dry：零输入，只看会点哪）")
    ap.add_argument("--frames", type=int, default=3, help="购买界面上连抓几帧（等动画）")
    ap.add_argument("--inst", type=int, default=None)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.inst is None else args.inst
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    lr = lobby.LobbyRepair(cap, inp, log=print, dry=not args.go, evid_dir=EVID_DIR)
    try:
        print("=" * 64)
        print("  背包/购买界面探针 ｜ 实例 %d ｜ %s" % (inst, "**真点**" if args.go else "dry（零输入）"))
        print("=" * 64)

        # ---------- ① 必须先在备战大厅 ----------
        img = lr._grab()
        if img is None:
            print("[FAIL] 抓不到画面（模拟器没开 / 实例号不对）")
            return 1
        items = lr._scan(img)
        lobby_it = lr._find(items, KEY_LOBBY, exact=True)
        if not lobby_it:
            print("[FAIL] 没读到「%s」→ 当前**不在备战大厅**，停手（不猜着往下走）" % KEY_LOBBY)
            lr._dump(items)
            lr._save("not_lobby")
            return 1
        print("[①] 在备战大厅 ✔（「%s」@ (%.0f,%.0f)）"
              % (KEY_LOBBY, lobby_it["cx"], lobby_it["cy"]))

        # ---------- ② 点底部导航「背包」 ----------
        bag_nav = _pick_bottom(items, KEY_BAG_NAV)
        if not bag_nav:
            print("[FAIL] 底部导航没读到「%s」→ 停手（绝不用写死坐标盲点）" % KEY_BAG_NAV)
            lr._dump(items)
            lr._save("no_bag_nav")
            return 1
        print("[②] 点「%s」(底部导航) @ (%.0f,%.0f)" % (KEY_BAG_NAV, bag_nav["cx"], bag_nav["cy"]))
        if not args.go:
            print("     （dry：不点。加 --go 才真点）")
            return 0
        lr._click_item(bag_nav, "背包(底部导航)")

        # ---------- ③ 等背包界面（「随身背包」） ----------
        ok, items, waited = lr._wait(KEY_BAG_OPEN, timeout=8.0, exact=True)
        if not ok:
            print("[FAIL] %.1fs 没等到「%s」→ 背包没打开，停手" % (waited, KEY_BAG_OPEN))
            lr._dump(items)
            lr._save("bag_not_open")
            return 1
        lr._save("1_bag_open")
        print("[③] 背包已打开 ✔（%.1fs）→ 存帧 1_bag_open" % waited)
        print("     —— 当前整屏 OCR（用于人工核对界面）——")
        lr._dump(items, limit=60)

        # ---------- ④ 点左侧栏「购买」 ----------
        buy = _pick_left(items, KEY_BUY)
        if not buy:
            print("[FAIL] 左侧栏没读到「%s」→ 停手" % KEY_BUY)
            lr._save("no_buy_btn")
            return 1
        print("[④] 点「%s」(左侧栏) @ (%.0f,%.0f)" % (KEY_BUY, buy["cx"], buy["cy"]))
        lr._click_item(buy, "购买(左侧栏)")

        # ---------- ⑤ 抓购买界面（多帧等动画） ----------
        for k in range(max(1, args.frames)):
            time.sleep(0.6)
            f = lr._grab()
            if f is not None:
                lr._save("2_purchase_%d" % (k + 1), f)
        img2 = lr._grab()
        if img2 is not None:
            items2 = lr._scan(img2)
            print("[⑤] 购买界面整屏 OCR（**这是写判据的依据**）：")
            lr._dump(items2, limit=60)
            print("     ⚠️ 本探针**不点购买页里的任何按钮**（一个确认都不点）。")

        # ---------- ⑥ 退回（ESC）并确认回到大厅 ----------
        for k in range(3):
            inp.key_tap("esc")
            time.sleep(0.8)
            f = lr._grab()
            if f is None:
                continue
            its = lr._scan(f)
            if lr._find(its, KEY_LOBBY, exact=True):
                print("[⑥] ESC ×%d → 已回到备战大厅 ✔" % (k + 1))
                return 0
        print("[⑥] ⚠️ ESC ×3 后**没读到「%s」** → 可能还停在某个界面里（存帧待查）" % KEY_LOBBY)
        lr._save("3_after_esc")
        return 2
    finally:
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
