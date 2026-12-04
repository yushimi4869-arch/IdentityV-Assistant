# -*- coding: utf-8 -*-
"""导航探针：标定「开 G 地图读数可不可靠」——`core/nav.NavBrain` 的**前置**。

为什么必须先跑它（项目铁律：**拿到样本前不许凭猜写判据**）：
    `hud.MapReader` 是在**离线样张**上标定阈值/空档的。但**真机开图**（G 键、淡入动画、
    当下光照、当下视角）从来没验证过读数是否稳定。
    而 `NavBrain` 的全部决策都建立在 `player` / `chests` 这两个读数上 ——
    读不到，整个决策层就是空中楼阁。
    ⇒ 所以开闸之前，先用这个探针把"**每次开图能不能稳定读到**"量出来。

风险等级：**低**。只按 G 键（游戏内**地图开关**：不改位置、不消耗资源、不开箱、不出刀）。
    ⚠️ 但它仍然会发按键 → 请在**局内 / 准备房间**跑，别在结算界面跑。
    ⚠️ 读数与"地图是否画完"有关 → `--gap` 别设太小；`open_wait`（config.NAV）就是等待时长。

用法：
    python tools/nav_probe.py --n 5               # 采样 5 次，每次开图读一遍
    python tools/nav_probe.py --n 5 --save        # 顺带把开图帧存到 logs/nav_probe/
    python tools/nav_probe.py --n 1 --no-close    # 读完**不关图**（自己看画面确认）
    python tools/nav_probe.py --n 5 --gap 2.0     # 每次之间多等一会

输出：
    · 每次采样的 `found / score / player / chests / rooms / 耗时`
    · 汇总：`found` 命中率、`player` 命中率、`chests` 非空率
      + 若多次都读到 player（而人没动）→ 两两间距的**最大/均值**（读数稳定性）
    · JSON 落到 `logs/nav_probe_<时间戳>.json`（可复现）
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import capture, hud                # noqa: E402
from core import input as idv_input          # noqa: E402


def _save_png(path, img):
    """中文路径安全的存图（`cv2.imwrite` 在中文路径下会静默失败）。"""
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def main():
    ap = argparse.ArgumentParser(description="地图读数探针（只按 G，不改位置）")
    ap.add_argument("--n", type=int, default=5, help="采样次数")
    ap.add_argument("--gap", type=float, default=1.0, help="两次采样之间的间隔（秒）")
    ap.add_argument("--save", action="store_true", help="把每次的开图帧存到 logs/nav_probe/")
    ap.add_argument("--no-close", action="store_true", help="读完**不关图**（最后一帧留在屏幕上）")
    ap.add_argument("--instance", type=int, default=None, help="覆盖 MuMu 实例号")
    ap.add_argument("--taps", type=str, default="",
                    help="打开地图后依次点击的候选点 'x:y,x:y,...'（读到 player 就停）")
    ap.add_argument("--keep-tapping", action="store_true",
                    help="即使读到 player 也把候选点全试完（对比用）")
    args = ap.parse_args()

    nav = getattr(config, "NAV", {}) or {}
    key = nav.get("open_key", "g")
    wait = float(nav.get("open_wait", 0.8))
    inst = config.EMU_INSTANCE if args.instance is None else args.instance

    savedir = os.path.join(config.LOG_DIR, "nav_probe")
    if args.save:
        os.makedirs(savedir, exist_ok=True)

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    print("通道: %s %dx%d ~%.1fFPS ｜ 输入: %s" %
          (type(cap).__name__, cap.width, cap.height, cap.fps, inp.name))
    print("开图键=%r  等待=%.2fs  采样 %d 次" % (key, wait, args.n))

    reader = hud.MapReader()
    rows = []

    # 解析候选点击点
    taps = []
    for tok in (args.taps or "").replace("，", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            xs, ys = tok.split(":")
            taps.append((int(float(xs)), int(float(ys))))
        except Exception:
            print("⚠️ 忽略解析不了的候选点 %r（要 'x:y'）" % tok)

    try:
        for i in range(args.n):
            print("\n--- 采样 %d/%d ---" % (i + 1, args.n))
            inp.key_tap(key)                 # ★ 唯一发的按键：G 地图开关
            time.sleep(wait)                 #   等地图画完（淡入动画）
            f = cap.grab()
            t0 = time.perf_counter()
            d = reader.read(f)
            dt = (time.perf_counter() - t0) * 1000.0

            # ---- 候选点探测：点一下 → 重读 → 看 player 出不出来 ----
            tap_log = []
            if taps:
                base_pl = d.get("player")
                print("   基线（未点前）: player=%s" % (base_pl and list(base_pl["center"])))
                for (tx, ty) in taps:
                    inp.tap(tx, ty)
                    time.sleep(max(0.6, wait))
                    f2 = cap.grab()
                    d2 = reader.read(f2)
                    pl2 = d2.get("player")
                    hit = bool(pl2)
                    tap_log.append({"x": tx, "y": ty, "player": (list(pl2["center"]) if pl2 else None),
                                    "chests": len(d2.get("chests") or []),
                                    "rooms": len(d2.get("rooms") or [])})
                    print("   点(%d,%d) → player=%s ｜ 宝箱 %d ｜ 暖棕房 %d"
                          % (tx, ty, pl2 and list(pl2["center"]),
                             len(d2.get("chests") or []), len(d2.get("rooms") or [])))
                    if args.save:
                        _save_png(os.path.join(savedir, "tap_%d_%d.png" % (tx, ty)), f2)
                    if hit and not args.keep_tapping:
                        print("   ✔ 这点读到了 player → 后面候选不再试")
                        # 用这一拍的结果当本次采样
                        f, d = f2, d2
                        break

            if not args.no_close:
                inp.key_tap(key)             #   关图，恢复视野

            pl = d.get("player")
            row = {
                "i": i + 1,
                "found": bool(d.get("found")),
                "score": round(float(d.get("score", 0.0)), 4),
                "player": (list(pl["center"]) if pl else None),
                "n_chests": len(d.get("chests") or []),
                "chests": [list(c["center"]) for c in (d.get("chests") or [])],
                "n_rooms": len(d.get("rooms") or []),
                "ms": round(dt, 2),
            }
            if tap_log:
                row["taps"] = tap_log
            rows.append(row)
            print("  闸 found=%s(score %.3f) ｜ player=%s ｜ 宝箱 %d 个 %s ｜ 暖棕房 %d ｜ %.2fms"
                  % (row["found"], row["score"], row["player"],
                     row["n_chests"], row["chests"], row["n_rooms"], row["ms"]))
            if args.save:
                p = os.path.join(savedir, "nav_%02d_found%d.png" % (i + 1, int(row["found"])))
                _save_png(p, f)
                print("  存帧 %s" % p)
            if i + 1 < args.n:
                time.sleep(args.gap)
    finally:
        try:
            cap.close()
        except Exception:
            pass

    # ---------------- 汇总 ----------------
    n = len(rows)
    n_found = sum(1 for r in rows if r["found"])
    n_player = sum(1 for r in rows if r["player"])
    n_chest = sum(1 for r in rows if r["n_chests"] > 0)
    print("\n================ 汇总 ================")
    print("闸(found)      : %d/%d" % (n_found, n))
    print("player 读到了   : %d/%d" % (n_player, n))
    print("有宝箱图标      : %d/%d" % (n_chest, n))

    # 人没动 → 多次 player 读数应几乎重合；散得大 = 读数不稳 / 地图在自转
    pts = [r["player"] for r in rows if r["player"]]
    if len(pts) >= 2:
        ds = []
        for a in range(len(pts)):
            for b in range(a + 1, len(pts)):
                ds.append(((pts[a][0] - pts[b][0]) ** 2 + (pts[a][1] - pts[b][1]) ** 2) ** 0.5)
        print("player 两两间距 : 均值 %.1fpx ｜ 最大 %.1fpx（人没动 → 这一项应该很小）"
              % (sum(ds) / len(ds), max(ds)))

    if not n_found:
        print("\n⚠️ 闸一次都没过 → 当前画面**不是地图界面**。"
              "① 人在大厅/结算界面？ ② `%r` 键是不是被别的功能占了？" % key)
    elif not n_player:
        print("\n⚠️ 闸过了但读不到 player。★ **第一嫌疑：角色还没进关卡** ——\n"
              "    准备房间 / 等候房间 / 大厅里按 G 也能开图，但**地图上不画玩家**\n"
              "    （角色还没被分配地图坐标）。这在真机上表现和「视图不对」一模一样，\n"
              "    2026-09-29 我已因此误诊两次（去点「我的位置」按钮 → 点了当然没反应）。\n"
              "    ⇒ 先确认角色**已穿门进关卡**（画面是实际场景，不是准备房间），再跑本探针。\n"
              "    进关卡后实测：found 2/2、player 2/2、**不需要点任何按钮**\n"
              "    （证据 `logs/nav_probe_20260929-005315.json`）。")

    out = os.path.join(config.LOG_DIR, "nav_probe_%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(config.LOG_DIR, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fp:
        json.dump({"key": key, "wait": wait, "rows": rows}, fp, ensure_ascii=False, indent=2)
    print("\n结果已落盘：%s" % out)


if __name__ == "__main__":
    main()
