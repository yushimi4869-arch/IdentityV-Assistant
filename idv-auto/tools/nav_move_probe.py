# -*- coding: utf-8 -*-
"""「我动，谁跟着动」—— 用差分**反推**地图上的玩家标记到底是什么。

为什么要有这个工具（2026-09-29 现场）：
    `hud.MapReader` 的玩家判据是**金黄块**（H∈[14,34]），是在 `pngshots/map_f9/` 那批
    标定帧上扫出来的（那批帧里玩家 = 实心金黄小方块，area≈588 @ (1087,538)）。
    但**真机开图**（G → 淡入 → 当场光照）拿到的帧里，地图面板内**一个金黄像素都没有**，
    取而代之的是一串**同心虚线圆**。到底是"玩家没画"还是"画成了别的样子"？
    目视争论没有意义 —— **让画面自己回答**：

        开图记 A → 关图 → 按住 W 走 N 秒 → 开图记 B
        ⇒ A、B 之差里**位移了的那块**，就是玩家标记（或至少是"跟着我走的东西"）。

    这与 `NavBrain` 的自校准思想是**同一个**：不猜、不查文档，**量**出来。

风险：**中**。会真的按 W 走一段（→ 请在**局内**跑，别在大厅/结算界面）。
      除 W 之外只按 G（纯 UI）。不走位判据、不开箱、不出刀。
      默认走 2.0s；`--walk 0` 可只开两次图做**空白对照**（验证"人不动时差分为 0"）。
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
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def _panel(img):
    """裁出地图面板（`hud.MAP_PANEL`），没定义就退回经验框。"""
    roi = getattr(hud, "MAP_PANEL", None)
    if roi is None:
        return img[145:945, 580:1650]
    x0, y0, x1, y1 = roi
    return img[y0:y1, x0:x1]


def _open_read(cap, inp, reader, key, wait):
    inp.key_tap(key)
    time.sleep(wait)
    f = cap.grab()
    t0 = time.perf_counter()
    d = reader.read(f)
    ms = (time.perf_counter() - t0) * 1000.0
    return f, d, ms


def main():
    ap = argparse.ArgumentParser(description="差分反推地图玩家标记（我动谁动）")
    ap.add_argument("--walk", type=float, default=2.0,
                    help="按住 W 走的秒数（0 = 只开两次图，做空白对照）")
    ap.add_argument("--key", type=str, default=None, help="走路键（默认 config.IDV_KEYS 里的 w）")
    ap.add_argument("--gap", type=float, default=0.8, help="关图后、开下一张前的间隔")
    ap.add_argument("--save", action="store_true", help="存 A/B 帧到 logs/nav_move/")
    ap.add_argument("--instance", type=int, default=None)
    args = ap.parse_args()

    nav = getattr(config, "NAV", {}) or {}
    mapkey = nav.get("open_key", "g")
    wait = float(nav.get("open_wait", 0.8))
    walkkey = args.key or "w"
    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    savedir = os.path.join(config.LOG_DIR, "nav_move")
    if args.save:
        os.makedirs(savedir, exist_ok=True)

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    print("通道 %s %dx%d ｜ 输入 %s ｜ 开图键 %r ｜ 走 %.2fs(键 %r)"
          % (type(cap).__name__, cap.width, cap.height, inp.name, mapkey, args.walk, walkkey))

    reader = hud.MapReader()
    rep = {}
    try:
        # ---- A ----
        A, da, msa = _open_read(cap, inp, reader, mapkey, wait)
        inp.key_tap(mapkey)                     # 关图
        print("\nA：闸=%s player=%s 宝箱=%d ｜ %.1fms"
              % (da.get("found"), da.get("player") and da["player"]["center"],
                 len(da.get("chests") or []), msa))
        time.sleep(args.gap)

        # ---- 走一段 ----
        if args.walk > 0:
            print("按住 %r %.2fs …" % (walkkey, args.walk))
            inp.key_hold(walkkey, args.walk)
        else:
            print("--walk 0：**空白对照**（人不动）")
        time.sleep(args.gap)

        # ---- B ----
        B, db, msb = _open_read(cap, inp, reader, mapkey, wait)
        inp.key_tap(mapkey)
        print("B：闸=%s player=%s 宝箱=%d ｜ %.1fms"
              % (db.get("found"), db.get("player") and db["player"]["center"],
                 len(db.get("chests") or []), msb))

        # ---- 差分：地图面板内"变了的那块" ----
        pa, pb = _panel(A), _panel(B)
        if pa.shape != pb.shape:
            print("⚠️ 两次面板尺寸不同（%s vs %s）— 放弃差分" % (pa.shape, pb.shape))
        else:
            ga = cv2.cvtColor(pa, cv2.COLOR_BGR2GRAY)
            gb = cv2.cvtColor(pb, cv2.COLOR_BGR2GRAY)
            diff = cv2.absdiff(ga, gb)
            # 面板最外圈通常有渐隐边框（开图动画残留）→ 剔掉边缘 12px
            m = diff.copy()
            m[:12, :] = 0
            m[-12:, :] = 0
            m[:, :12] = 0
            m[:, -12:] = 0
            thr = max(18, int(np.percentile(m, 99.5)) // 2)
            binm = (m >= thr).astype(np.uint8) * 255
            binm = cv2.morphologyEx(binm, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
            n, lab, st, ce = cv2.connectedComponentsWithStats(binm, 8)
            blobs = sorted([(int(st[i, 4]), (round(ce[i][0], 1), round(ce[i][1], 1)),
                             (int(st[i, 0]), int(st[i, 1]), int(st[i, 2]), int(st[i, 3])))
                            for i in range(1, n) if st[i, 4] > 40], reverse=True)
            print("\n---- 面板差分（面板内坐标，阈值 %d）----" % thr)
            print("平均差 %.2f ｜ 最大差 %d ｜ 变动像素(>thr) %d"
                  % (float(diff.mean()), int(diff.max()), int((m >= thr).sum())))
            print("移动过的大块（面积, 质心, bbox）:")
            for b in blobs[:8]:
                print("   ", b)
            rep["diff"] = {"thr": thr, "mean": float(diff.mean()),
                           "blobs": [[b[0], list(b[1]), list(b[2])] for b in blobs[:8]]}

            # 把差分图存下来（一眼可见"谁动了"）
            if args.save:
                vis = cv2.applyColorMap(cv2.normalize(diff, None, 0, 255,
                                                      cv2.NORM_MINMAX).astype(np.uint8),
                                        cv2.COLORMAP_JET)
                _save_png(os.path.join(savedir, "diff.png"), vis)
                _save_png(os.path.join(savedir, "A.png"), A)
                _save_png(os.path.join(savedir, "B.png"), B)
                print("已存 logs/nav_move/{A,B,diff}.png")

        rep["A"] = {"found": da.get("found"), "player": da.get("player"),
                    "n_chests": len(da.get("chests") or []), "ms": round(msa, 2)}
        rep["B"] = {"found": db.get("found"), "player": db.get("player"),
                    "n_chests": len(db.get("chests") or []), "ms": round(msb, 2)}
        rep["walk_sec"] = args.walk
    finally:
        try:
            cap.close()
        except Exception:
            pass

    os.makedirs(config.LOG_DIR, exist_ok=True)
    out = os.path.join(config.LOG_DIR, "nav_move_%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(rep, fp, ensure_ascii=False, indent=2)
    print("\n结果已落盘：%s" % out)


if __name__ == "__main__":
    main()
