"""指引线「闪断时长」分析器 —— 标定 `config.GUIDE_DEBOUNCE` 的依据（L2 关键工具）。

要回答的问题：**指引线掉了之后，应该"还在跟"多久？**
  · 太短 → `Explore ↔ FollowLine` 在一两帧的闪断上横跳，每次转移都 `release()` 松键
           → 角色走路一顿一顿（2026-09-28 真机试跑实测）。
  · 太长 → 线真的没了还在走 = 闭眼撞墙 / 走过目标。

做法：把一整局的录制帧按时间顺序过一遍检测器，输出「有线/无线」的**时间游程分布**。
      **不预设答案，先看分布** —— 这正是项目纪律「先扫分布看空档」。

⚠️ 录制帧（`shots/**`，12:35 之前）是**互换色**（见 core/capture.py 的历史坑），
   所以对 raw 与 R↔B 互换各跑一次两个色带，四个检测器任一命中即算「有线」。
   这里只关心"线在不在"的**时间模式**，不关心是哪条线、也不依赖阈值精度。

⚠️ 录制帧不是等距的：`t` 字段才是真时间（`b_/f_` 是按键前后插的帧）。
   本工具一律用 `t` 算时长，不用帧号。

用法：
    PY="C:/Users/user/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
    $PY tools/probe_guide_gaps.py --tag route_0928
    $PY tools/probe_guide_gaps.py --tag route_0928 --stride 4     # 抽样，快 4 倍
    $PY tools/probe_guide_gaps.py --tag route_0928 --stride 3 --with-map   # 另加"线 vs 地图"交叉表
"""
import argparse
import collections
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                    # noqa: E402
from core import hud, vision                      # noqa: E402


def frame_has_guide(img):
    """raw 与互换各试两个色带，任一命中即「有线」。返回命中的检出名列表。"""
    hits = [k for k in vision.GUIDE_BANDS
            if vision.trace_guide_line(img, k).get("found")]
    sw = img[:, :, ::-1].copy()
    hits += ["swap:" + k for k in vision.GUIDE_BANDS
             if vision.trace_guide_line(sw, k).get("found")]
    return hits


def crosstab_with_map(rows):
    """★ 「有线 × 地图开着」交叉表 —— 回答一个**具体假设**（2026-09-28 提出并否决）：

        「蓝色指引线是不是其实被检在**地图覆盖层**上？」
        （地图盘的冷蓝灰 H≈105–114 正好落在 blue 色带 H[80,135] 里，是要警惕的。）

    裁决（`route_0928`，stride 3，681 帧）：**地图开着时 0/84 帧有线** ⇒ **否决**。
    蓝线是**真实世界里的线**，与开图无关。⇒ 记录成可复现工具，免得下次再猜一遍。
    """
    mr = hud.MapReader()
    tab = collections.Counter()
    for t, _s, img in rows:
        g = bool(frame_has_guide(img))
        m = bool(mr.is_open(img)) or bool(mr.is_open(img[:, :, ::-1].copy()))
        tab[(g, m)] += 1
    tot = sum(tab.values())
    if not tot:
        return
    print(f"\n★ 「有线 × 地图开着」交叉表（{tot} 帧）：")
    print(f"    {'':10s}{'地图开':>10s}{'地图关':>10s}")
    for g in (True, False):
        print(f"    线={'有' if g else '无':<8s}{tab[(g, True)]:>10d}{tab[(g, False)]:>10d}")
    gy = tab[(True, True)] + tab[(True, False)]
    mo = tab[(True, True)] + tab[(False, True)]
    print(f"    有线 {gy/tot*100:.1f}% ｜ 地图开 {mo/tot*100:.1f}% ｜ "
          f"**地图开着时有线 {tab[(True, True)]/max(mo,1)*100:.1f}%** ｜ "
          f"地图关着时有线 {tab[(True, False)]/max(tot-mo,1)*100:.1f}%")
    if tab[(True, True)] == 0:
        print("    ⇒ 地图开着时**一帧都没线** ⇒ 蓝线是**真实世界的线**，不是地图覆盖层误检（假设已否决）。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--stride", type=int, default=1, help="每 N 帧取 1（抽样提速）")
    ap.add_argument("--top", type=int, default=15, help="打印最长/最短各几段")
    ap.add_argument("--with-map", action="store_true",
                    help="另出「有线 × 地图开着」交叉表（裁决'线是不是地图覆盖层误检'）")
    a = ap.parse_args()

    out = os.path.join(config.SHOT_DIR, a.tag)
    mpath = os.path.join(out, "manifest.jsonl")
    if not os.path.exists(mpath):
        print(f"缺少 {mpath}")
        return 1
    recs = [json.loads(l) for l in open(mpath, encoding="utf-8") if l.strip()]
    if not recs:
        print("manifest 是空的")
        return 1

    # ★★ `t` 回绕 = **多段拼接**（同 tag 追加 / 进程重启，见 MEMORY.md 的录制坑：
    #    "有 ⇒ 是多段拼接，只能按 (iso,t) 字典序对齐，不能拿 t 比大小"）。
    #    段与段之间的**真实间隔未知** ⇒ 必须**切段**，**绝不跨段算时长**
    #    （跨段会造出负时长或假的长间隙 —— 早期版本吃过这个亏，输出过 -21.13s）。
    segs_raw, cur = [], [recs[0]]
    for r in recs[1:]:
        if float(r.get("t", 0.0)) < float(cur[-1].get("t", 0.0)):
            segs_raw.append(cur)
            cur = [r]
        else:
            cur.append(r)
    segs_raw.append(cur)

    # 采样间隔用**原始相邻帧**的 t 差中位数 —— 不能用抽样后的间隔（stride>1 会放大 N 倍）
    dts = []
    for s in segs_raw:
        for x, y in zip(s, s[1:]):
            d = float(y["t"]) - float(x["t"])
            if d > 0:
                dts.append(d)
    dts.sort()
    dt_raw = dts[len(dts) // 2] if dts else 0.0

    print(f"={a.tag} ｜ manifest {len(recs)} 帧 ｜ 真实帧间隔 t≈{dt_raw:.3f}s "
          f"｜ 分 {len(segs_raw)} 段")
    if len(segs_raw) > 1:
        print(f"  ⚠️ `t` 回绕 {len(segs_raw)-1} 次 ＝ **多段拼接**；段间隔未知 "
              f"⇒ 只在**段内**算时长（不跨段，故不会有负值/假长间隙）。")

    seg_rows = []                                 # 每段 [(t, 有线?, img)]
    for s in segs_raw:
        rr = []
        for r in s[::a.stride]:
            p = os.path.join(out, r["file"])
            img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            rr.append((float(r.get("t", 0.0)), bool(frame_has_guide(img)), img))
        if rr:
            seg_rows.append(rr)
    rows = [x for rr in seg_rows for x in rr]
    if not rows:
        print("没读到帧")
        return 1

    n = len(rows)
    on = sum(1 for _, s, _ in rows if s)
    print(f"  抽样 {n} 帧（stride {a.stride}）｜ 有线 {on} ({on/n*100:.1f}%)")

    if a.with_map:
        crosstab_with_map(rows)

    # ---- 时间游程（★ 段内各算各的，绝不跨段）----
    on_dur, off_dur = [], []
    for rr in seg_rows:
        segs, cur_s, t0 = [], rr[0][1], rr[0][0]
        for t, s, _ in rr[1:]:
            if s != cur_s:
                segs.append((cur_s, t0, t))
                cur_s, t0 = s, t
        segs.append((cur_s, t0, rr[-1][0]))
        on_dur += [round(b - x, 2) for s, x, b in segs if s]
        off_dur += [round(b - x, 2) for s, x, b in segs if not s]
    off_dur.sort()
    print(f"「有线」段 {len(on_dur)} 个 ｜「无线」段 {len(off_dur)} 个")

    print(f"\n★「无线」间隙（= 该跨过去的闪断）时长分布，共 {len(off_dur)} 个：")
    if not off_dur:
        print("  （整局没有断过）")
        return 0
    # 按时长分桶；首档 = 1 个**原始采样点**（用 dt_raw，不是抽样后的间隔）
    e0 = dt_raw * 1.5
    edges = [0.0, e0, 1.0, 1.5, 3.0, 5.0, 10.0, 1e9]
    labels = [f"≤{e0:.2f}s（1 个采样点）", "≤1.0s", "1.0–1.5s", "1.5–3.0s",
              "3.0–5.0s", "5–10s", ">10s"]
    cum = 0
    for i in range(len(edges) - 1):
        c = sum(1 for d in off_dur if edges[i] <= d < edges[i + 1])
        cum += c
        print(f"  {labels[i]:<22} {c:3d} 个  ({c/len(off_dur)*100:4.1f}%)"
              f"   累计 {cum/len(off_dur)*100:4.1f}%")

    print(f"\n  最短 {a.top} 个: {off_dur[:a.top]}")
    print(f"  最长 {a.top} 个: {off_dur[-a.top:]}")
    print(f"  「无线」中位 {off_dur[len(off_dur)//2]}s ｜ 最大 {off_dur[-1]}s")

    print("\n  解读：把 `off_k` 定在『覆盖到哪一档之前』——")
    print(f"    目标 hold ≈ {e0:.2f}s×k；★ 主循环实测 **≈22.5Hz（1 帧 ≈ 44ms）**"
          f"→ 帧数 = 秒 / 0.044 ≈ 秒×22.5。")
    print("      ⚠️ 别再用 25Hz 换算（那是按 `LOOP_TICK=0.04` 想当然的旧值，"
          "真机实测 44–45ms/tick，见 tools/probe_tick_rate.py）。")
    print("    覆盖越多 → 走路越顺，但『线真没了』时闭眼直走的时间也越长。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
