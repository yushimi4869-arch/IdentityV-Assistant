# -*- coding: utf-8 -*-
"""撤离链标定探针：按 G 开地图 → 读地图 ↔ 存帧（**纯观察，不改状态机**）。

背景（用户 ground truth，2026-09-29）：
    「穿过门后按下 G 打开地图，就会有角色标记了。」
    —— 准备/整备房间里**地图上没有玩家标记**（无坐标），进关卡后立刻有。
    撤离链（`Extract → MapNav → Evacuate → Submit`）全空：
    `READY["open_map"]=False` → 背包一到 `EXTRACT_VALUE_THRESHOLD` 就转 `Extract` 然后**空转**。

本探针回答的问题（都是撤离链标定缺的那几块）：
    ① `G` 键当前版本还能不能开图？（toggle：按一次开、再按一次关）
    ② `MapReader` 闸（`map_fullview_btns`）在**真机活局**里读多少分？玩家标记读得到吗？
    ③ `MapPanelReader`（「导航至出口」）在建筑外/建筑内分别是多少分？（决定能不能点）
    ④ 全屏 OCR 能不能读到图例（饮料瓶/秘言箱/容器/异象/出口 + 全览/我的位置）？

⚠️ **只发一个键**（`g`），不移动 / 不点击 / 不开箱。
⚠️ 采集完默认**再按一次 G 关图**，把画面还给局内；`--keep-open` 可保留（留给下一段）。

用法:
    python tools/evac_probe.py                 # 按 G 开图 → 采帧 → 关图
    python tools/evac_probe.py --keep-open     # 采完不关
    python tools/evac_probe.py --no-press      # 不按键，直接读当前画面（图已经开着时用）
    python tools/evac_probe.py --n 4 --gap 0.8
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


OUT_DIR = os.path.join("logs", "evac_probe")


def _save(img, name):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, name)
    cv2.imencode(".png", img)[1].tofile(p)
    return p


def _arrow(d, keys):
    return " ".join("%s=%s" % (k, d.get(k)) for k in keys)


def _dump_map(img, tag, mapr, panelr, ocr):
    """对一帧同时跑三个判据并打印。"""
    m = mapr.read(img)
    p = panelr.read(img)
    print("  [%s]" % tag)
    print("     地图闸 found=%-5s score=%.3f" % (m.get("found"), m.get("score", -1)))
    pl = m.get("player")
    if pl:
        print("     玩家   center=%s area=%s" % (tuple(pl["center"]), pl.get("area")))
    else:
        print("     玩家   None")
    ch = m.get("chests") or []
    print("     箱子   %d 个 %s" % (len(ch), [tuple(c["center"]) for c in ch[:5]]))
    print("     房间   %d 个" % len(m.get("rooms") or []))
    print("     导航键 found=%-5s score=%.3f click=%s"
          % (p.get("found"), p.get("score", -1), p.get("click")))
    if ocr is not None:
        t0 = time.time()
        res, _ = ocr(np.ascontiguousarray(img))
        texts = [r[1] for r in (res or [])]
        print("     全屏OCR %.0fms 命中: %s" % ((time.time() - t0) * 1000, texts))
    return m, p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=3, help="开图后连抓几帧")
    ap.add_argument("--gap", type=float, default=0.8, help="抓帧间隔秒")
    ap.add_argument("--settle", type=float, default=1.2, help="按键后等界面反应的秒数")
    ap.add_argument("--keep-open", action="store_true", help="采完不按 G 关图")
    ap.add_argument("--no-press", action="store_true", help="不按键，直接读当前画面")
    ap.add_argument("--instance", type=int, default=None, help="覆盖 MuMu 实例号")
    ap.add_argument("--no-ocr", action="store_true", help="跳过全屏 OCR（省时间）")
    ap.add_argument("--timeline", type=float, default=0.0,
                    help="时间线模式：按一次 G 后，以该间隔（秒）连续采样地图闸 N 秒，"
                         "看地图是「一直开着」还是「开完自己关」")
    ap.add_argument("--timeline-sec", type=float, default=5.0)
    ap.add_argument("--isolate", action="store_true",
                    help="分离验证：只发 key_down → 观察 → 再发 key_up → 观察。"
                         "用来确定「地图开/关」到底是 down 还是 up 触发的")
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    print("连接 %dx%d 实例=%s" % (cap.width, cap.height, inst))

    inp = None
    if not args.no_press:
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND)

    mapr = hud.MapReader()
    panelr = hud.MapPanelReader()
    ocr = None if args.no_ocr else hud.get_ocr(hud.OCR_FULLSCREEN)

    def _sweep(tag, secs, step=0.3):
        t0 = time.time()
        out = []
        while time.time() - t0 < secs:
            f = cap.grab()
            m = mapr.read(f)
            pl = m.get("player")
            out.append((time.time() - t0, m.get("found"), m.get("score", -1), pl))
            print("   [%s] t=%5.2fs 闸=%-5s 分=%.3f 玩家=%s"
                  % (tag, time.time() - t0, m.get("found"), m.get("score", -1),
                     tuple(pl["center"]) if pl else None))
            time.sleep(step)
        return out

    try:
        # ---- 分离模式：key_down 单独 → key_up 单独 ----
        if args.isolate and inp is not None:
            print("=== ① 只发 key_down('g')，不发 key_up ===")
            inp.key_down("g")
            _sweep("DOWN", 3.0)
            print("=== ② 现在补发 key_up('g') ===")
            inp.key_up("g")
            _sweep("UP", 3.0)
            return

        # ---- 时间线模式：按一次 G，之后只**观察**不发任何输入 ----
        if args.timeline > 0 and inp is not None:
            inp.key_tap("g")
            t0 = time.time()
            print("已按 G → 开始时间线采样（间隔 %.2fs，共 %.1fs）" % (args.timeline, args.timeline_sec))
            i = 0
            while time.time() - t0 < args.timeline_sec:
                f = cap.grab()
                m = mapr.read(f)
                s = m.get("score", -1)
                pl = m.get("player")
                print("   t=%5.2fs  闸=%-5s 分=%.3f  玩家=%s"
                      % (time.time() - t0, m.get("found"), s,
                         tuple(pl["center"]) if pl else None))
                if i < 3 or i % 4 == 0:
                    _save(f, "tl_%02d.png" % i)
                i += 1
                time.sleep(args.timeline)
            print("时间线结束（采了 %d 帧）" % i)
            return

        before = cap.grab()
        _save(before, "before.png")
        print("已存 before.png（按键前）")

        if inp is not None:
            inp.key_tap("g")
            print("已按 G（map=toggle）→ 等 %.1fs" % args.settle)
            time.sleep(args.settle)

        last = None
        for i in range(args.n):
            f = cap.grab()
            _save(f, "map_%02d.png" % i)
            last = _dump_map(f, "map_%02d.png" % i, mapr, panelr, ocr)
            if i < args.n - 1:
                time.sleep(args.gap)

        if inp is not None and not args.keep_open:
            inp.key_tap("g")
            time.sleep(0.6)
            after = cap.grab()
            _save(after, "after.png")
            m2 = mapr.read(after)
            print("已按 G 关图 → 闸 found=%s score=%.3f（应为 False/低分）"
                  % (m2.get("found"), m2.get("score", -1)))
        print("存帧目录: %s" % os.path.abspath(OUT_DIR))
    finally:
        cap.close()


if __name__ == "__main__":
    main()
