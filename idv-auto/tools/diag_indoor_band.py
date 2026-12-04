# -*- coding: utf-8 -*-
"""室内地图**灰蓝可行走区**色段测量：**只读、只打印**，不改任何生产逻辑。

背景（`docs/真机第12局验证.md` 发现 2，2026-10-01）：
    室内「我的位置」地图**没有暖棕房间、没有淡紫宝箱图标** ⇒ `_pick_target` 的两档
    （`chests` / `rooms`）**全空** ⇒ 全程零靶 ⇒ 退回盲扫。这是主线产出上不去的直接原因之一。
    而室外地图的 `MAP_ROOM_BAND` 是**暖棕**标定的，**室内是另一种配色**（灰蓝可行走区）。

本脚本要回答的唯一问题（「拿到样本前不许凭猜写判据」的项目铁律）：
    室内地图的**灰蓝可行走区**能不能与
      ① **未探明黑区**（V 很低）
      ② **亮描边 / 墙线**（V 偏高）
      ③ **HUD 残留 / 宝箱图标**
    分开？分开的**空档**有多大？—— 只有量出空档，才谈得上把「灰蓝房间」加为第三档靶。

用法：
    python tools/diag_indoor_band.py                       # 默认扫 logs/_f12_frames
    python tools/diag_indoor_band.py logs/_f11_frames      # 指定帧目录
    python tools/diag_indoor_band.py logs/_f12_frames/*.png
"""
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402

OUTDIR = os.path.join("logs", "diag_indoor_band")

# ---- 候选色段（互相独立的假设，本脚本只**测量**，不接线）----
# 灰蓝可行走区：低饱和 + 中等亮度（doc 里给的 H90-135 / S≤90 / V80-200）
COOL_BLUE = dict(hue=(90, 135), sat_max=90, val=(80, 200))
# 未探明黑区：极暗
BLACK = dict(val_max=55)
# 亮描边 / 墙线：高亮
BRIGHT = dict(val_min=200)


def band_mask(hsv, hue=None, sat_max=None, val=None, val_max=None, val_min=None):
    lo = [0, 0, 0]
    hi = [180, 255, 255]
    if hue is not None:
        lo[0], hi[0] = hue
    if sat_max is not None:
        hi[1] = sat_max
    if val is not None:
        lo[2], hi[2] = val
    if val_max is not None:
        hi[2] = val_max
    if val_min is not None:
        lo[2] = val_min
    return cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))


def biggest(mask, min_area=1):
    n, _, st, ce = cv2.connectedComponentsWithStats(mask, 8)
    best = None
    for i in range(1, n):
        if st[i, 4] < min_area:
            continue
        if best is None or st[i, 4] > best["area"]:
            best = dict(area=int(st[i, 4]),
                        box=tuple(int(v) for v in st[i, :4]),
                        center=(round(float(ce[i][0]), 1), round(float(ce[i][1]), 1)))
    return best


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    srcs = sys.argv[1:]
    if not srcs:
        srcs = sorted(glob.glob(os.path.join("logs", "_f12_frames", "*.png")))
    elif len(srcs) == 1 and os.path.isdir(srcs[0]):
        srcs = sorted(glob.glob(os.path.join(srcs[0], "*.png")))
    if not srcs:
        print("没有可测帧")
        return 1

    x1, y1, x2, y2 = hud.MAP_PANEL          # ⚠️ (x1,y1,x2,y2)，**不是** (x,y,w,h)
    pw, ph = x2 - x1, y2 - y1
    panel_px = float(pw * ph)
    print("MAP_PANEL =", hud.MAP_PANEL, " → 面板 %dx%d = %d px" % (pw, ph, int(panel_px)))
    print("候选色段：")
    print("  灰蓝可行走区 H%s S≤%d V%s" % (COOL_BLUE["hue"], COOL_BLUE["sat_max"],
                                          COOL_BLUE["val"]))
    print("  未探明黑区  V≤%d ｜ 亮描边 V≥%d ｜ 暖棕(室外标定) H%s S%d~%d V%d~%d"
          % (BLACK["val_max"], BRIGHT["val_min"],
             hud.MAP_ROOM_BAND["hue"], hud.MAP_ROOM_BAND["sat_min"],
             hud.MAP_ROOM_BAND["sat_max"], hud.MAP_ROOM_BAND["val_min"],
             hud.MAP_ROOM_BAND["val_max"]))
    print("=" * 96)

    reader = hud.MapReader()
    rows = []
    for src in srcs:
        if not os.path.exists(src):
            print("!! 缺文件:", src)
            continue
        img = capture.imread_true(src)
        if img is None:
            continue
        if not reader.is_open(img):
            continue                              # 只看地图帧
        d = reader.read(img)
        panel = img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

        m_cool = band_mask(hsv, **COOL_BLUE)
        m_black = band_mask(hsv, **BLACK)
        m_bright = band_mask(hsv, **BRIGHT)
        m_warm = band_mask(hsv, hue=hud.MAP_ROOM_BAND["hue"],
                           sat_max=hud.MAP_ROOM_BAND["sat_max"],
                           val=(hud.MAP_ROOM_BAND["val_min"],
                                hud.MAP_ROOM_BAND["val_max"]))

        a_cool = int(m_cool.sum() // 255)
        a_black = int(m_black.sum() // 255)
        a_bright = int(m_bright.sum() // 255)
        a_warm = int(m_warm.sum() // 255)
        c_cool = biggest(m_cool, 500)

        name = os.path.basename(src)
        rows.append(dict(name=name, cool=a_cool, black=a_black, bright=a_bright,
                         warm=a_warm, player=bool(d["player"]),
                         chests=len(d["chests"]), rooms=len(d["rooms"]),
                         vmed=float(np.median(V)), vp10=float(np.percentile(V, 10)),
                         vp90=float(np.percentile(V, 90)),
                         s_med_of_cool=(float(np.median(S[m_cool > 0]))
                                        if a_cool else None),
                         v_med_of_cool=(float(np.median(V[m_cool > 0]))
                                        if a_cool else None),
                         cool_bigbox=(c_cool["box"] if c_cool else None)))

        # 存掩膜可视化（抽查几帧就够，全存会很多）
        if len(rows) <= 6:
            mm = np.zeros_like(panel)
            mm[m_cool > 0] = (255, 0, 0)      # 蓝=灰蓝可行走区
            mm[m_black > 0] = (60, 60, 60)    # 灰=黑区
            mm[m_bright > 0] = (0, 0, 255)    # 红=亮描边
            vis = cv2.addWeighted(panel, 0.45, mm, 0.55, 0)
            out = os.path.join(OUTDIR, os.path.splitext(name)[0] + "_band.png")
            ok, buf = cv2.imencode(".png", vis)
            if ok:
                buf.tofile(out)

    if not rows:
        print("没有任何 `MapReader.is_open` 为真的帧 —— 该目录里没有地图帧")
        return 1

    # ---- 汇总 ----
    print("%-22s %8s %8s %7s %6s %5s %4s %5s" %
          ("帧", "灰蓝px", "黑区px", "亮描边", "暖棕", "玩家", "箱", "房"))
    print("-" * 96)
    for r in rows:
        print("%-22s %8d %8d %7d %6d %5s %4d %5d" %
              (r["name"], r["cool"], r["black"], r["bright"], r["warm"],
               "Y" if r["player"] else "-", r["chests"], r["rooms"]))

    def col(k):
        return [r[k] for r in rows]

    def med(k):
        return float(np.median(col(k)))

    print("-" * 96)
    print("地图帧数 =", len(rows))
    print("灰蓝可行走区 px：中位 %8.0f（占面板 %.1f%%）  最大 %8d"
          % (med("cool"), 100.0 * med("cool") / panel_px, max(col("cool"))))
    print("黑区（未探明）px：中位 %8.0f（占面板 %.1f%%）  最小 %8d"
          % (med("black"), 100.0 * med("black") / panel_px, min(col("black"))))
    print("亮描边 px        ：中位 %8.0f（占面板 %.1f%%）  最大 %8d"
          % (med("bright"), 100.0 * med("bright") / panel_px, max(col("bright"))))
    print("暖棕（室外判据）px：中位 %8.0f  最大 %8d" % (med("warm"), max(col("warm"))))
    print("面板 V 中位 = %.1f ｜ P10 = %.1f ｜ P90 = %.1f"
          % (med("vmed"), med("vp10"), med("vp90")))
    sm = [r["s_med_of_cool"] for r in rows if r["s_med_of_cool"] is not None]
    vm = [r["v_med_of_cool"] for r in rows if r["v_med_of_cool"] is not None]
    if sm:
        print("灰蓝区内部：S 中位 = %.1f（范围 %.1f~%.1f）  V 中位 = %.1f（范围 %.1f~%.1f）"
              % (float(np.median(sm)), min(sm), max(sm),
                 float(np.median(vm)), min(vm), max(vm)))
    print("玩家标记出现 %d/%d 帧 ｜ 宝箱图标出现 %d/%d 帧 ｜ 暖棕房间出现 %d/%d 帧"
          % (sum(1 for r in rows if r["player"]), len(rows),
             sum(1 for r in rows if r["chests"]), len(rows),
             sum(1 for r in rows if r["rooms"]), len(rows)))

    # ---- 空档判据：灰蓝 vs 黑区、灰蓝 vs 亮描边 的 V 直方图 ----
    print("-" * 96)
    print("→ 逐帧 V 分位（判断'灰蓝'与'黑区/亮描边'是否真的分开）：")
    print("%-22s %7s %7s %7s %7s %7s" %
          ("帧", "P05", "P25", "P50", "P75", "P95"))
    for r in rows[:12]:
        img = capture.imread_true(
            [s for s in srcs if os.path.basename(s) == r["name"]][0])
        panel = img[y1:y2, x1:x2]
        V = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)[:, :, 2]
        q = [float(np.percentile(V, p)) for p in (5, 25, 50, 75, 95)]
        print("%-22s %7.1f %7.1f %7.1f %7.1f %7.1f" % tuple([r["name"]] + q))

    print("=" * 96)
    print("可视化（前 6 帧）已存:", OUTDIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
