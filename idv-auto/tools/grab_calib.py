# -*- coding: utf-8 -*-
"""**配准标定抓帧**：被动连拍 + 逐帧量化，验证"探明度 → lift"的推论。

═══ 要验证什么（2026-10-02 C 班）═══
推论：室内地图**只画已探索区域**（未走的是黑的），而
`indoormap.walkable` 只用暖棕∪冷蓝判可走 ⇒ **黑区被判成墙** ⇒
路点被大面积判"死胡同" ⇒ 走位混乱。
预期：随着探索推进，`可走面占比` 上升，`lift` 从 ≈+3 升到 ≈+85。

═══ 本脚本做什么 ═══
① 每 `--every` 秒抓一帧，**不发任何输入**（纯只读，零风险）；
② 每帧都算：闸分 / view / player 坐标 / `walkable` 可走面占比 / **lift**；
③ 结果逐行写 `timeline.jsonl`（**每帧一行，含非地图帧**，便于看时间上下文）；
④ 是地图帧才存 PNG（省盘），文件名带时间戳；
⑤ 跑完直接打印「可走面 vs lift」的演化摘要，**不用等事后分析**。

`lift = 路点落可走面% − 同帧随机基线%`（随机点集**预生成一次**、
在所有帧上复用 ⇒ 基线可比；种子固定 ⇒ 可复现）。
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import cv2
import numpy as np

from core import capture, hud, indoormap as im, indoor_route as ir

WPS = ir.load_waypoints()
N_RANDOM = 50          # 每帧重采样次数（预生成的随机点集，跨帧复用）
SEED = 0


def make_rand_pts(shape, k=N_RANDOM):
    """预生成 k 组随机点（面板坐标系），跨帧复用 ⇒ 基线可比且可复现。"""
    h, w = shape
    rng = np.random.default_rng(SEED)
    return [rng.integers([0, 0], [w, h], size=(len(WPS), 2)) for _ in range(k)]


def analyze(img, mr, rand_batches):
    """返回 (is_map, score, view, player, avail%, hit%, base%, lift)。"""
    out = dict(is_map=False, score=None, view=None, player=None,
               avail=None, hit=None, base=None, lift=None)
    try:
        s, _ = mr.bank.best_score(img, hud.MAP_OPEN_GATE["tpl"],
                                  roi=hud.MAP_OPEN_GATE["roi"])
        out["score"] = round(float(s), 3)
        out["is_map"] = bool(s >= hud.MAP_OPEN_GATE["threshold"])
    except Exception:
        return out
    d = mr.read(img)
    out["view"] = d.get("view")
    pl = d.get("player")
    out["player"] = [int(pl["center"][0]), int(pl["center"][1])] if pl else None
    if not out["is_map"]:
        return out
    try:
        mask, origin = im.walkable(img)
    except Exception:
        return out
    if mask is None:
        return out
    m = np.asarray(mask)
    ox, oy = origin
    avail = float(m.mean() * 100)
    inside = sum(1 for x, y in WPS
                 if 0 <= int(y - oy) < m.shape[0] and 0 <= int(x - ox) < m.shape[1]
                 and m[int(y - oy), int(x - ox)])
    hit = inside / len(WPS) * 100
    base = float(np.mean([np.mean([m[q[1], q[0]] for q in pts]) * 100
                          for pts in rand_batches]))
    out.update(avail=round(avail, 2), hit=round(hit, 1), base=round(base, 2),
               lift=round(hit - base, 2))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--sec", type=float, default=300.0, help="采集时长（秒）")
    ap.add_argument("--every", type=float, default=0.4, help="采样间隔（秒）")
    ap.add_argument("--inst", type=int, default=2)
    ap.add_argument("--emu", default=capture.DEFAULT_EMU_ROOT)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    tl = os.path.join(args.out, "timeline.jsonl")
    mr = hud.MapReader()
    cap = None
    n = n_map = 0
    t_end = time.time() + args.sec
    rows = []
    print(f"★ 采集 {args.sec:.0f}s（间隔 {args.every}s）→ {args.out}")
    print("★ 本脚本**不发任何输入**，请随意操作游戏\n")
    try:
        cap = capture.IpcCapture(args.emu, args.inst).connect()
        img0 = cap.grab()
        rand = make_rand_pts(img0[hud.MAP_PANEL[1]:hud.MAP_PANEL[3],
                                  hud.MAP_PANEL[0]:hud.MAP_PANEL[2]].shape[:2])
        with open(tl, "w", encoding="utf-8") as f:
            while time.time() < t_end:
                t0 = time.time()
                img = cap.grab()
                n += 1
                rec = analyze(img, mr, rand)
                rec["t"] = round(t0 - (t_end - args.sec), 2)     # 相对起始秒
                rec["wall"] = time.strftime("%H:%M:%S", time.localtime(t0))
                if rec["is_map"]:
                    n_map += 1
                    fn = time.strftime("%H%M%S", time.localtime(t0)) + f"_{int(t0*1000)%1000:03d}.png"
                    rec["file"] = fn
                    cv2.imencode(".png", img)[1].tofile(os.path.join(args.out, fn))
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                rows.append(rec)
                if n % 5 == 0:
                    lv = rec["lift"]
                    print(f"\r  {n:4d} 帧 | 地图帧 {n_map:3d} | "
                          f"可走面 {rec['avail'] if rec['avail'] is not None else '-':>6}% | "
                          f"lift {lv if lv is not None else '-':>7} | "
                          f"剩 {max(0, t_end - time.time()):4.0f}s",
                          end="", flush=True)
                dt = t0 + args.every - time.time()
                if dt > 0:
                    time.sleep(dt)
        print()
    except KeyboardInterrupt:
        print("\n（手动中止）")
    except Exception as e:
        print(f"\n[FAIL] {type(e).__name__}: {e}")
    finally:
        if cap:
            cap.close()

    # ---- 摘要：按"可走面"分桶看 lift（本轮结论的可视化）----
    mrows = [r for r in rows if r.get("avail") is not None]
    print(f"\n共 {n} 帧，其中地图帧 {n_map} 张 → {os.path.abspath(args.out)}")
    if mrows:
        print("\n★ 可走面占比 vs lift（按可走面排序，每 10% 一桶）")
        print(f"  {'可走面':>8}  {'帧数':>5}  {'lift 中位':>9}")
        buckets = {}
        for r in mrows:
            buckets.setdefault(int(r["avail"] // 10) * 10, []).append(r["lift"])
        for k in sorted(buckets):
            v = sorted(buckets[k])
            print(f"  {k:>6}~{k+10:<3} {len(v):>5}  {v[len(v)//2]:>9.1f}")
        lifts = sorted(r["lift"] for r in mrows)
        avail = sorted(r["avail"] for r in mrows)
        print(f"\n  lift  范围 [{lifts[0]:+.1f}, {lifts[-1]:+.1f}]  中位 {lifts[len(lifts)//2]:+.1f}")
        print(f"  可走面 范围 [{avail[0]:.1f}%, {avail[-1]:.1f}%]  中位 {avail[len(avail)//2]:.1f}%")
        print("\n  预期：可走面低的帧 lift 低（≈+3），可走面高的帧 lift 高（≈+85）")
        print(f"  时间线：{tl}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
