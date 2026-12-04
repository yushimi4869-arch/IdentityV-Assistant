# -*- coding: utf-8 -*-
"""Q 扫描通道的**真机**只读探针 —— 落地 `config.SCAN_CHANNEL` 前的最后一步。

════════════════════════════════════════════════════════════════════
这个脚本**只发一个键：`Q`**（外加可选的 `G` 开图，用于顺带看地图）
════════════════════════════════════════════════════════════════════
它**不驱动状态机**、不走 `_Base.act()`、不碰 `READY` 闸，也**不做任何决策**
（不移动、不交互、不切武器、不开箱）。目的只有三个：

  1. **真机命中率**：Q 按下后，离线定稿的三级流水线（青蓝闸 → 局部 OCR → 词表）
     在**真机帧**上能不能稳定检出？对比离线 15/15 的结论。
  2. **闸的成本**：真机 1920x1080 帧上量闸的每帧耗时（离线是 16ms 中位）。
  3. **假阳**：Q 打出去但**附近没东西**时（CD 内连按、空房间），流水线给不给假阳。
     —— 这是离线样本**无法**回答的（离线负样本不带"刚按过 Q"的语义）。

⚠️ 为什么不直接接进状态机再测（原计划的 A3）：
   收口判据在**离线样本**上验证过，但**必须干净负样本 = 0** 这条在真机才作数。
   先跑本探针拿到真机数字，才能决定"只读感知"这一步是否值得接。
   本脚本**本身就是"只读感知"的最小实现** —— 它要是稳，接进 `Explore` 就是搬代码。

用法（**请在局内 / 准备房间跑，别在结算界面跑**）：
    # 最保守：只按 Q，不按 G，跑 40 秒
    python tools/scan_probe.py --sec 40

    # 带 G 开图（每次按 Q 前先开图看一眼，会多花 ~1s/次）
    python tools/scan_probe.py --sec 60 --map

    # 定点连测（每 1.2s 一次，绕过 CD 边界看会不会有假阳）
    python tools/scan_probe.py --sec 30 --period 1.2

    # 把命中帧存下来（供人工复核"名字对不对"）
    python tools/scan_probe.py --sec 40 --save

输出：
    · 每次按 Q 的：`闸开? / 耗时 / OCR 文本 / 判定 / 用了哪一档 pad×scale`
    · 汇总：按 Q 次数、闸开率、命中率、闸中位耗时、OCR 中位耗时、**假阳清单**
    · JSON 落到 `logs/scan/live_probe_<时间戳>.json`；`--save` 时命中帧落 `logs/scan/live/`
"""
from __future__ import annotations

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

# ── 离线定稿的判据（与 `tools/probe_scan_final_cfg.py` 逐字一致）──────────
WX0, WY0, WX1, WY1 = 300, 150, 1700, 1080
EXCL_X = 1300
H_LO, H_HI, S_MIN, V_MIN = 92, 148, 25, 180
MIN_AREA, MIN_H, MAX_H, MIN_FILL, MIN_W = 500, 16, 46, 0.40, 36
CLOSE_KE = (9, 41)
PADS = [(30, 10, 14, 10), (90, 30, 160, 20)]      # (左, 上, 右, 下)
SCALES = [1, 2, 3]                                # 放大倍数
MAX_BLOBS = 3                                     # 最多读前几个块
# 级联顺序 = 按"裁剪面积 × 放大倍数²"从小到大（便宜的档先跑）
_TRIALS = sorted(((pl, pu, pr, pd, sc) for pl, pu, pr, pd in PADS for sc in SCALES),
                 key=lambda t: (t[2] + t[0] + 14) * (t[3] + t[1] + 10) * t[4] ** 2)

ITEM_WORDS = ("木箱", "术箱", "本箱", "瓷瓶", "瓷并", "柜子", "箱子", "宝箱", "容器",
              "梳妆", "汤勺", "花灯", "灯具", "酒桶", "饮料桶", "秘言", "钟", "椅子",
              "银器", "餐具", "烛台", "摆件", "古玩", "藏品", "坛")
ITEM_CHARS = ("箱", "厢", "柜", "瓶", "镜", "桶", "坛")
NEG_WORDS = ("合计", "总价", "价值", "章", "已提交", "背包已满", "可拾取", "道具",
             "辞章", "剩余", "数量", "拾取列表", "拾取全部", "本局提交", "提交")


def imwrite_u(path, img):
    """中文路径安全的存图（`cv2.imwrite` 遇中文路径会静默失败）。"""
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def gate(img):
    """青蓝闸：返回 [(x, y, w, h, area), ...]，按面积降序。"""
    sub = img[WY0:WY1, WX0:WX1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= H_LO) & (hsv[..., 0] <= H_HI)
         & (hsv[..., 1] >= S_MIN) & (hsv[..., 2] >= V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones(CLOSE_KE, np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < MIN_AREA or not (MIN_H <= h <= MAX_H):
            continue
        if a / float(w * h) < MIN_FILL or w < MIN_W:
            continue
        if x + WX0 >= EXCL_X:
            continue
        out.append((int(x + WX0), int(y + WY0), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def verdict(texts):
    """词表判定：否决词优先，然后词组，最后单字兜底。返回 (真假, 理由)。"""
    blob = " ".join(texts)
    if any(k in blob for k in NEG_WORDS):
        return False, "否决词"
    hit = [k for k in ITEM_WORDS if k in blob]
    if hit:
        return True, "词组 " + "/".join(hit)
    hit = [c for c in ITEM_CHARS if c in blob]
    if hit:
        return True, "单字 " + "/".join(hit)
    return False, "未命中"


def pipeline(img, ocr, max_ocr=0):
    """跑一遍完整流水线。返回 (命中?, 理由, 文本, 明细)。

    `max_ocr` > 0 时限制本帧最多跑几次局部 OCR（成本保护；0 = 不限，与离线定稿一致）。
    """
    t0 = time.perf_counter()
    blobs = gate(img)
    gate_ms = (time.perf_counter() - t0) * 1000
    if not blobs:
        return False, "闸关", [], dict(gate_ms=round(gate_ms, 2), n_blobs=0,
                                       ocr_ms=0.0, n_ocr=0, used=None)
    texts_all, ocr_ms, n_ocr, used = [], 0.0, 0, None
    hit, why = False, "未命中"
    for b in blobs[:MAX_BLOBS]:
        if hit:
            break
        bx, by, bw, bh, _ = b
        for pl, pu, pr, pd, sc in _TRIALS:
            if max_ocr and n_ocr >= max_ocr:
                why = "成本截断"
                break
            x0, y0 = max(0, bx - pl), max(0, by - pu)
            x1, y1 = min(1920, bx + bw + pr), min(1080, by + bh + pd)
            base = np.ascontiguousarray(img[y0:y1, x0:x1])
            c = base if sc == 1 else cv2.resize(
                base, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
            t1 = time.perf_counter()
            res, _ = ocr(c)
            ocr_ms += (time.perf_counter() - t1) * 1000
            n_ocr += 1
            t = [z for _, z, _ in (res or [])]
            texts_all += t
            hit, why = verdict(t)
            if hit:
                used = dict(blob=[bx, by, bw, bh], pad=[pl, pu, pr, pd], scale=sc,
                            crop=[x0, y0, x1, y1], texts=t)
                break
            if why == "否决词":
                break
        if why in ("否决词", "成本截断"):
            break
    return hit, why, texts_all, dict(gate_ms=round(gate_ms, 2), n_blobs=len(blobs),
                                     ocr_ms=round(ocr_ms, 1), n_ocr=n_ocr, used=used)


def main():
    ap = argparse.ArgumentParser(description="Q 扫描通道真机只读探针（只发 Q）")
    ap.add_argument("--sec", type=float, default=40, help="总时长（秒）")
    ap.add_argument("--period", type=float, default=1.05,
                    help="两次按 Q 的间隔；默认 1.05s（略大于技能 CD 1s）")
    ap.add_argument("--map", action="store_true",
                    help="每次按 Q 前先按 G 开图（默认不开；开图会拖慢节奏）")
    ap.add_argument("--save", action="store_true", help="命中帧存到 logs/scan/live/")
    ap.add_argument("--instance", type=int, default=None, help="覆盖 MuMu 实例号")
    ap.add_argument("--no-input", action="store_true",
                    help="★ 只读模式：完全不发按键（用来先确认画面与判据，零风险）")
    ap.add_argument("--read-period", type=float, default=1.0,
                    help="只读模式（--no-input）下的采样间隔（秒），默认 1.0")
    ap.add_argument("--force", action="store_true",
                    help="跳过开跑前的「确认在局内」检查（默认检查，不在局内直接退出）")
    ap.add_argument("--wait-entry", type=float, default=0.0,
                    help="★ 先在门外等：轮询界面，一旦判为 in_raid 就自动开跑。"
                         "参数是**最多等多少秒**（0=不等，立即检查一次）。"
                         "用途：你先手动进局，我这边挂着等，省得来回对时。")
    ap.add_argument("--max-ocr", type=int, default=0,
                    help="每帧最多跑几次局部 OCR（0=不限，与离线定稿一致）。"
                         "★ 真机成本保护：加载画面等非局内帧可能闸开且跑满 6 档 ≈550ms。")
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    outdir = os.path.join(config.LOG_DIR, "scan")
    os.makedirs(outdir, exist_ok=True)
    savedir = os.path.join(outdir, "live")
    if args.save:
        os.makedirs(savedir, exist_ok=True)

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = None if args.no_input else idv_input.open_input(
        cap, prefer=config.INPUT_BACKEND, transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_PANEL)

    print(f"通道: {cap.width}x{cap.height} ｜ 输入: "
          f"{'（只读，不按键）' if args.no_input else config.INPUT_BACKEND}"
          f" ｜ 实例 {inst}")

    # ── 安全闸：确认在局内，否则不发 Q ───────────────────────────────
    # 为什么必须拦：Q 在**大厅/结算界面**可能有别的语义（本项目从未在大厅按过 Q）。
    # 用 `UiModeReader` 全屏 OCR 判一次（≈1~4s），不是 `in_raid` 就退出（或继续等）。
    mode = hud.UiModeReader().read(cap.grab())
    if not args.no_input and not args.force:
        if mode["mode"] != "in_raid" and args.wait_entry > 0:
            t_wait = time.perf_counter()
            print(f"界面: {mode['mode']} → 还没进局，最多等 {args.wait_entry:.0f}s…")
            while (time.perf_counter() - t_wait < args.wait_entry
                   and mode["mode"] != "in_raid"):
                time.sleep(2.0)
                mode = hud.UiModeReader().read(cap.grab())
                print(f"  [{time.perf_counter()-t_wait:6.1f}s] 界面: {mode['mode']}"
                      f" ｜ 命中 {[k for k, v in mode['hit'].items() if v]}")
        print(f"界面: {mode['mode']} ｜ 命中 {mode['hit']}")
        if mode["mode"] != "in_raid":
            print("⛔ 当前不在局内 → **一个键都不发**（Q 在大厅/结算界面的语义未知）。")
            print("   请进局后重跑；或确实要在大厅测就加 --force（不推荐）。")
            cap.close()
            return 2
    else:
        print(f"界面: {mode['mode']} ｜ 命中 {mode['hit']}"
              f"{'（只读/--force，不再拦）' if (args.no_input or args.force) else ''}")

    print(f"节奏: 每 {args.period:.2f}s 按一次 Q"
          f"{'（先按 G 开图）' if args.map else ''} ｜ 总时长 {args.sec:.0f}s")
    print("-" * 96)

    rows, t_start = [], time.perf_counter()
    n_tap = 0
    while time.perf_counter() - t_start < args.sec:
        t_tap = time.perf_counter()
        if not args.no_input:
            if args.map:
                inp.key_tap("g")
                time.sleep(0.9)                      # 等开图动画（NAV.open_wait 同量级）
            inp.key_tap("q")
            n_tap += 1
            time.sleep(0.35)                         # 让标记环/名字条画出来
        img = cap.grab()
        hit, why, texts, info = pipeline(img, ocr, args.max_ocr)
        row = dict(t=round(time.perf_counter() - t_start, 2), tap=n_tap, hit=hit,
                   why=why, texts=texts, **info)
        rows.append(row)
        tag = "★命中" if hit else ("闸开" if info["n_blobs"] else "闸关")
        extra = ""
        if hit and info["used"]:
            u = info["used"]
            extra = (f"  ← pad{u['pad']} x{u['scale']}  "
                     f"blob{u['blob']}  {u['texts']}")
        print(f"[{row['t']:7.2f}s] #{n_tap:<3d} {tag:<6s} 闸{info['gate_ms']:>6.1f}ms "
              f"OCR {info['n_ocr']}次/{info['ocr_ms']:>7.1f}ms {why:<10s}{extra}")
        if hit and args.save:
            imwrite_u(os.path.join(savedir, f"hit_{n_tap:03d}_{row['t']:.1f}s.png"), img)
        # 限速：按键模式下按 `--period` 走；只读模式下按 `--read-peroid` 走
        # （否则只读会 30Hz 空转刷屏，把终端冲掉、也白烧 CPU）
        dt = (args.period if not args.no_input else args.read_period) \
            - (time.perf_counter() - t_tap)
        if dt > 0:
            time.sleep(dt)

    # ── 汇总 ────────────────────────────────────────────────────────
    n = len(rows)
    n_open = sum(1 for r in rows if r["n_blobs"])
    n_hit = sum(1 for r in rows if r["hit"])
    g_ms = [r["gate_ms"] for r in rows]
    o_ms = [r["ocr_ms"] for r in rows if r["n_ocr"]]
    names = {}
    for r in rows:
        if r["hit"] and r["used"]:
            for t in r["used"]["texts"]:
                names[t] = names.get(t, 0) + 1

    print("\n" + "=" * 96)
    print(f"按 Q {n_tap} 次 ｜ 采样 {n} 帧 ｜ 时长 {time.perf_counter()-t_start:.1f}s")
    print(f"闸开 {n_open}/{n} = {n_open/max(1,n)*100:.0f}% ｜ 命中 {n_hit}/{n} "
          f"= {n_hit/max(1,n)*100:.0f}%")
    print(f"闸耗时 中位 {np.median(g_ms):.1f}ms 最大 {max(g_ms):.1f}ms")
    if o_ms:
        print(f"OCR {len(o_ms)} 次 中位 {np.median(o_ms):.0f}ms 最大 {max(o_ms):.0f}ms"
              f" ｜ 平均每次按 Q 读 {np.mean([r['n_ocr'] for r in rows]):.1f} 块")
    if names:
        print("读到的名字：")
        for k, v in sorted(names.items(), key=lambda kv: -kv[1]):
            print(f"    ×{v:<3d} {k}")
    else:
        print("⚠️ 一次都没读到物件名 —— 见下面 JSON 里每帧的闸/文本明细")

    path = os.path.join(outdir,
                        f"live_probe_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(dict(args=vars(args), n_tap=n_tap, n_frame=n, n_open=n_open,
                   n_hit=n_hit, rows=rows),
              open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n→ {path}")
    if inp is not None:
        inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
