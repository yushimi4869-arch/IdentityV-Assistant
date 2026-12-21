# -*- coding: utf-8 -*-
"""嗅盒探针：**手动开一次嗅盒，然后连抓帧读判据** —— 定位"读数抖动"的根因。

背景（2026-09-29 下午真机日志）：
    `[10:33:31] ✔ 已启用（槽2 黄条亮）` → 1 拍后 `[10:33:32] ★ buff 在 → 没了`
    → 状态机又去"换上嗅盒（按 2）" → `[10:33:33] ✘ 点了左键但没读到黄条`。
    ⚠️ 危险点：**按槽位键会切手持**，而用户说「切武器会把嗅盒 buff 顶掉」
    ⇒ 读数一翻就"开 → 被自己顶掉 → 再开"。

本探针回答的问题（纯观察，不改代码）：
    ① 按槽位键 2 之后，`ItemSlotReader` 读到的手持/条**怎么变**？
    ② 点左键启用后，`sniff["active"]` 是**稳定 True**，还是在 True/False 间**抖**？
    ③ 如果抖，**抖的幅度**是多少？（`yellow_px` 离 `ITEM_BAR_MIN_PX=40` 有多远）

⚠️ 代价：**消耗 1 个嗅盒**（切手持 + 点左键启用；用户已授权本次实测）。
⚠️ 只做三个动作：按槽位键、点屏幕中央、读帧。**不移动 / 不开箱 / 不关门 / 不再点第二次左键**
   （第二次点 = toggle 取消，会把开着的关掉）。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

import config
from core import capture
from core import hud
from core import input as idv_input


SLOTS = ("1", "2", "3", "4", "alt", "e")


def _dump(reader, img, tag):
    d = reader.read(img)
    bars = d.get("bars") or {}
    line = []
    for k in SLOTS:
        b = bars.get(k) or {}
        line.append("%s:%s(蓝%d/黄%d)" % (k, (b.get("state") or "?")[:6],
                                        b.get("blue_px", 0), b.get("yellow_px", 0)))
    sn = d.get("sniff") or {}
    print("  %-8s active=%-5s slot=%-4s usable=%-12s depleted=%s" %
          (tag, sn.get("active"), sn.get("slot"), sn.get("usable"), sn.get("depleted")))
    print("           " + "  ".join(line))
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", default="2", help="按哪个槽位键（用户语义：123=嗅盒、4=武器）")
    ap.add_argument("--n", type=int, default=12, help="启用后连抓几帧")
    ap.add_argument("--gap", type=float, default=0.25, help="帧间隔秒")
    ap.add_argument("--settle", type=float, default=0.45, help="按键/点击后等界面反应的秒数")
    ap.add_argument("--save", action="store_true", help="把每帧存成 PNG（人工复核）")
    ap.add_argument("--point", default="960:500", help="点左键的落点 x:y（默认屏幕中央）")
    ap.add_argument("--instance", type=int, default=None)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    px, py = (int(v) for v in args.point.split(":"))
    outdir = os.path.join(config.LOG_DIR, "sniff_probe")
    if args.save:
        os.makedirs(outdir, exist_ok=True)

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    print("通道: %s %dx%d ｜ 输入: %s" % (type(cap).__name__, cap.width, cap.height, inp.name))
    print("槽位=%r  点左键落点=(%d,%d)  settle=%.2fs  连抓 %d 帧 间隔 %.2fs"
          % (args.slot, px, py, args.settle, args.n, args.gap))
    print("⚠️ 本次会**消耗 1 个嗅盒**（切手持 + 点左键启用）；不会点第二次（那是取消）。\n")

    reader = hud.ItemSlotReader()

    def shot(tag, i=None):
        f = cap.grab()
        if args.save:
            fn = os.path.join(outdir, "%s%s.png" % (tag, "" if i is None else "_%02d" % i))
            cv2.imencode(".png", f)[1].tofile(fn)
        return _dump(reader, f, tag)

    rows = []
    print("--- ① 基线（还没动任何键）---")
    for i in range(3):
        rows.append(shot("base", i))
        time.sleep(0.15)

    print("\n--- ② 按槽位键 %r（切手持）---" % args.slot)
    inp.key_tap(args.slot)
    time.sleep(args.settle)
    rows.append(shot("after_slot"))

    print("\n--- ③ 点左键 @(%d,%d)（启用嗅盒）---" % (px, py))
    inp.tap(px, py)
    time.sleep(args.settle)
    rows.append(shot("after_tap0"))

    print("\n--- ④ 连抓 %d 帧（看 active 稳不稳）---" % args.n)
    seq = []
    for i in range(args.n):
        d = shot("t", i)
        seq.append(bool((d.get("sniff") or {}).get("active")))
        time.sleep(args.gap)

    print("\n================ 结论 ================")
    on = sum(seq)
    print("启用后 %d 帧：active=True %d 帧 / False %d 帧" % (len(seq), on, len(seq) - on))
    if on == len(seq):
        print("⇒ **稳定 True**：判据没问题，抖动来自别处（多半是 Nav 开图帧的污染）。")
    elif on == 0:
        print("⇒ **稳定 False**：点左键**根本没生效** —— 检查手持物 / 落点 / 是否已被顶掉。")
    else:
        # 统计翻转次数
        flips = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
        print("⇒ **在抖**：翻转 %d 次 / %d 帧。看下面每帧的 yellow_px 离阈值 40 有多远："
              % (flips, len(seq)))
        for r in ["base_0", "base_1", "base_2", "after_slot", "after_tap0"]:
            pass
    print("（每帧明细见上面的 active= 与 蓝/黄 像素数）")
    if args.save:
        print("帧已落盘：%s" % outdir)

    try:
        cap.close()
    except Exception:
        pass


if __name__ == "__main__":
    main()
