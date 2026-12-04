# -*- coding: utf-8 -*-
"""看清「背包」界面里到底有什么 —— **抓帧存档 + 整屏 OCR**（供事后复盘）。

════════════════════════════════════════════════════════════════════
为什么要有它（2026-09-27 17:34 真机踩到的洞）
════════════════════════════════════════════════════════════════════
真机跑 `lobby_repair.py --go` 时出现一个**矛盾**：
  · `维修全部` 这个按钮**被 OCR 认出来了**（所以走了"点它"的分支，日志有
    `点击 维修全部「维修全部」 @ (396,968)`）；
  · 但点完 **7 秒没等到「是否花费」弹窗** → 代码按 `推测没有需要维修的物品` 收尾。
两种可能必须用证据分开：
  (a) 按钮**真的在**、但点击没生效（坐标 / 交互 / 时序问题）；
  (b) 按钮**根本不在**（OCR 误检），主人其实已经全部修好。
而 `lobby_repair.py` **失败时不存帧** → 事后无从复盘。本工具就是补这个洞：
**把帧存下来、把整屏 OCR 打出来**，让"按钮到底在不在"变成一件可查的事。

════════════════════════════════════════════════════════════════════
用法
════════════════════════════════════════════════════════════════════
    $PY tools/probe_bag.py                # 点「背包」→ 抓帧存档 + OCR → 点返回（共 2 次点击）
    $PY tools/probe_bag.py --no-touch     # ★0 点击：只抓当前画面（主人自己把背包开着时用）
    $PY tools/probe_bag.py --out-dir pngshots/bag_probe

默认存档到 `logs/bag_probe/<UTC 时间戳>_{lobby,bag}.png`（`logs/` 不入样本库）。
"""
import argparse
import os
import re
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                        # noqa: E402
from core import capture, hud, input as idv_input, lobby   # noqa: E402

# 背包界面里"应该看到什么"的判据词（与 core/lobby.py 保持一致，别各写一份）
WATCH = [
    ("lobby",     lobby.KEY_LOBBY,   "大厅判据"),
    ("bagbtn",    lobby.KEY_BAGBTN,  "大厅的「背包」按钮"),
    ("bagopen",   lobby.KEY_BAGOPEN, "★背包真的打开了"),
    ("repair",    lobby.KEY_REPAIR,  "★「维修全部」= 有东西要修（**只在耐久不满时出现**）"),
    ("putall",    "一键放入",         "背包左下角常驻按钮（对照组：它**总是**在）"),
    ("tidy",      "一键整理",         "仓库右下角"),
    ("dialog",    lobby.KEY_DIALOG,  "维修确认弹窗"),
    ("success",   lobby.KEY_SUCCESS, "维修成功 toast"),
]
# 耐久明文：背包里道具预览上的 `72/100`
DUR_RE = re.compile(r"(\d{1,3})\s*/\s*(\d{1,3})")


def _find(items, key, exact=True):
    for it in items:
        t = it["text"].strip()
        if (t == key) if exact else (key in t):
            return it
    return None


def dump(items, tag):
    print("── %s：整屏 OCR %d 行 ──" % (tag, len(items)))
    for it in items:
        print("   (%5.0f,%5.0f) %5.2f  %s" % (it["cx"], it["cy"], it["score"], it["text"]))
    print("── 判据命中 ──")
    blob = " ".join(it["text"] for it in items)
    for k, key, why in WATCH:
        hit = _find(items, key, exact=(k != "dialog"))
        mark = "✔" if hit else "✘"
        at = "" if not hit else " @ (%.0f,%.0f) bbox=%s" % (
            hit["cx"], hit["cy"], hit.get("box", "?"))
        print("   %s %-9s %-14s %s%s" % (mark, k, key, why, at))
    print("── 耐久明文 `N/M` ──")
    found = [(it, DUR_RE.search(it["text"])) for it in items]
    found = [(it, m) for it, m in found if m]
    if not found:
        print("   （没读到任何 `N/M` —— 注意：道具预览的耐久是**小字**，"
              "整屏 OCR 常常读不到，读不到**不等于**没有）")
    for it, m in found:
        lo, hi = int(m.group(1)), int(m.group(2))
        flag = "  ← 耐久不满" if hi and lo < hi else ""
        print("   %3d/%-3d  @ (%5.0f,%5.0f)%s" % (lo, hi, it["cx"], it["cy"], flag))
    return {k: _find(items, key, exact=(k != "dialog")) is not None for k, key, _ in WATCH}


def main():
    ap = argparse.ArgumentParser(description="看清背包界面（抓帧存档 + 整屏 OCR）")
    ap.add_argument("--no-touch", action="store_true",
                    help="★0 点击：只抓当前画面（主人自己把背包开着时用）")
    ap.add_argument("--out-dir", default=os.path.join("logs", "bag_probe"))
    ap.add_argument("--inst", type=int, default=None, help="MuMu 实例号（默认 config.EMU_INSTANCE）")
    ap.add_argument("--settle", type=float, default=1.6, help="点完「背包」等界面弹出再抓帧的秒数")
    args = ap.parse_args()

    inst = args.inst if args.inst is not None else config.EMU_INSTANCE
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_FULLSCREEN)

    def scan(img):
        """整屏 OCR → 每个文本块给出中心点/bbox/文本/分数（与 hud 的 reader 同口径）。"""
        res, _ = ocr(np.ascontiguousarray(img))
        out = []
        for box, txt, score in (res or []):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            out.append({"cx": (min(xs) + max(xs)) / 2.0, "cy": (min(ys) + max(ys)) / 2.0,
                        "box": (min(xs), min(ys), max(xs), max(ys)),
                        "text": txt, "score": float(score)})
        return out

    stamp = time.strftime("%Y%m%d-%H%M%S")
    outdir = args.out_dir
    os.makedirs(outdir, exist_ok=True)
    print("=== probe_bag === 采集 %dx%d｜输入 %s｜%s"
          % (cap.width, cap.height, inp.name,
             "★0 点击" if args.no_touch else "会点「背包」和返回箭头各 1 次"))

    img0 = cap.grab()
    p0 = os.path.join(outdir, "%s_lobby.png" % stamp)
    cv2.imwrite(p0, img0)
    print("存档：%s" % p0)
    hit0 = dump(scan(img0), "大厅(点背包之前)")
    if not hit0["lobby"]:
        print("\n⚠️ 当前**不在大厅**（没看到「%s」）→ 不做任何点击，退出。" % lobby.KEY_LOBBY)
        cap.close()
        return 2

    if args.no_touch:
        print("\n(0 点击模式：到此为止。要看背包请主人自己点开「背包」后再跑一次 --no-touch)")
        cap.close()
        return 0

    btn = _find(scan(img0), lobby.KEY_BAGBTN, exact=True)
    if not btn:
        print("\n⚠️ 大厅里找不到「背包」按钮 → 不点，退出。")
        cap.close()
        return 2
    print("点击「背包」 @ (%.0f,%.0f)" % (btn["cx"], btn["cy"]))
    inp.tap(btn["cx"], btn["cy"])
    time.sleep(args.settle)

    img1 = cap.grab()
    p1 = os.path.join(outdir, "%s_bag.png" % stamp)
    cv2.imwrite(p1, img1)
    print("存档：%s" % p1)
    hit1 = dump(scan(img1), "背包")

    print("\n=== 判读 ===")
    if hit1["bagopen"] and not hit1["repair"]:
        print("  背包开着、**没有**「维修全部」→ 没有道具耐久不满（正常分支）。")
        print("  ⇒ 若 17:34 那次的日志说『点到了维修全部』，那就是 **OCR 误检**。")
    elif hit1["repair"]:
        r = _find(scan(img1), lobby.KEY_REPAIR, exact=True)
        print("  背包开着、**有**「维修全部」@ (%.0f,%.0f)。" % (r["cx"], r["cy"]))
        print("  ⇒ 那 17:34 那次『点了没弹窗』就是**点击没生效**（坐标/交互/时序），")
        print("    不是 OCR 误检 —— 需要查 `_click_item` 的落点与 `_wait` 的时序。")
    else:
        print("  ⚠️ 背包**没打开**（没有「随身背包」）→ 那 17:34 的『背包已打开』是误判？")

    bx = int(round(lobby.BACK_ARROW_1920[0] * cap.width / float(lobby.REF_W)))
    by = int(round(lobby.BACK_ARROW_1920[1] * cap.height / float(lobby.REF_H)))
    print("\n点击左上角返回 @ (%d,%d)" % (bx, by))
    inp.tap(bx, by)
    time.sleep(args.settle * 0.6)
    hit2 = dump(scan(cap.grab()), "点返回之后")
    print("\n回到大厅：%s" % ("✔" if hit2["lobby"] else "✘ 需主人手动收尾"))
    cap.close()
    return 0 if hit2["lobby"] else 1


if __name__ == "__main__":
    sys.exit(main())
