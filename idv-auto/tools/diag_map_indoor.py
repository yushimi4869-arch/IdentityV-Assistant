# -*- coding: utf-8 -*-
"""室内地图读数诊断：**只读、只存图**，不改任何生产逻辑。

背景（2026-10-01）：
    `_f10` 那局进楼后 NavBrain 连续报「宝箱图标 0、暖棕房间 0（地图读数正常）」，
    但同一局的 `frame_00031.png` 肉眼看就是**「我的位置」放大视图 + 灰房间 + 玩家黄盘**。
    而 `pngshots/map_f9/map_room_chests.png` 是**同一种视图**却读出 `chests=3, rooms=1`。

    两者的差别只在**玩家站在哪个房间**：
      · `map_room_chests` 站在**暖棕八边形房**（有箱）
      · `frame_00031`     站在**灰色房间**（走廊/大厅，无箱）

    推论（待本脚本证实/证伪）：**箱子只在暖棕房间里**，而暖棕房间的判据在
    「我的位置」放大视图下的**面积会随缩放变化** → `MAP_ROOM_BAND["min_area"]=1500`
    可能只在某一种缩放档位下成立。

本脚本对给定帧：
    1. 打 MapReader 完整读数（player / chests / rooms 明细）
    2. 扫不同 `min_area` 下的暖棕连通域，看面积分布（判断阈值是否卡边）
    3. 输出暖棕掩膜可视化 + 每个连通域 bbox 叠在原图上
    4. 打印面板内**灰蓝地板**色段的面积分布（对照暖棕，确认「灰=走廊」）
    5. 打印「全览」/「我的位置」图标带亮斑质心（校准 `mypos_icon`）

用法：
    python tools/diag_map_indoor.py pngshots/map_f9/*.png logs/_f10_frames/frame_00031.png
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402
import config             # noqa: E402

OUTDIR = os.path.join("logs", "diag_indoor")


def save(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)


def band_mask(hsv, band):
    lo = np.array([band["hue"][0], band["sat_min"], band["val_min"]])
    hi = np.array([band["hue"][1], band["sat_max"], band["val_max"]])
    return cv2.inRange(hsv, lo, hi)


def comps(mask, min_area=1):
    n, _, st, ce = cv2.connectedComponentsWithStats(mask, 8)
    out = []
    for i in range(1, n):
        if st[i, 4] < min_area:
            continue
        out.append({"area": int(st[i, 4]),
                    "box": (int(st[i, 0]), int(st[i, 1]), int(st[i, 2]), int(st[i, 3])),
                    "center": (round(float(ce[i][0]), 1), round(float(ce[i][1]), 1))})
    out.sort(key=lambda d: -d["area"])
    return out


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    srcs = sys.argv[1:]
    if not srcs:
        print("用法: python tools/diag_map_indoor.py <帧...>")
        return 1

    px, py, pw, ph = hud.MAP_PANEL
    print("MAP_PANEL =", hud.MAP_PANEL)
    print("MAP_ROOM_BAND =", hud.MAP_ROOM_BAND)
    print("mypos_icon(当前配置) =", config.NAV.get("mypos_icon"))

    reader = hud.MapReader()
    for src in srcs:
        if not os.path.exists(src):
            print("\n!! 缺文件:", src)
            continue
        img = capture.imread_true(src)
        print("\n" + "=" * 78)
        print("帧:", src, img.shape)

        d = reader.read(img)
        print("  found=%s score=%.3f player=%s" % (d["found"], d["score"],
                                                  d["player"] and d["player"]["center"]))
        print("  chests(%d):" % len(d["chests"]),
              [(c["center"], round(c["score"], 3)) for c in d["chests"]])
        print("  rooms(%d):" % len(d["rooms"]),
              [(r["box"], r["area"]) for r in d["rooms"]])

        panel = img[py:py + ph, px:px + pw]
        hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
        MINA = hud.MAP_ROOM_BAND["min_area"]

        # ---- 暖棕房间：面积分布（看 min_area=1500 卡得多死）----
        m_room = band_mask(hsv, hud.MAP_ROOM_BAND)
        cs = comps(m_room, 1)
        print("  暖棕连通域（全部，面积降序，取前 12）:")
        for c in cs[:12]:
            flag = "≥min_area" if c["area"] >= MINA else "<min_area"
            print("      area=%6d %s box(面板系)=%s" % (c["area"], flag, c["box"]))
        print("      合计连通域 %d 个，其中 ≥min_area 的 %d 个"
              % (len(cs), sum(1 for c in cs if c["area"] >= MINA)))

        # ---- 灰蓝地板（走廊/大厅）：对照暖棕，确认「灰 ≠ 房间」----
        #     灰 = 低饱和 + 中高亮度（地图底色/通行区）
        m_gray = cv2.inRange(hsv, np.array([0, 0, 90]), np.array([180, 60, 190]))
        gs = comps(m_gray, 2000)
        print("  灰蓝地板连通域（≥2000px，前 6）:")
        for c in gs[:6]:
            print("      area=%6d center(面板系)=%s" % (c["area"], c["center"]))

        # ---- 可视化 ----
        vis = img.copy()
        cv2.rectangle(vis, (px, py), (px + pw, py + ph), (0, 255, 0), 2)
        mm = cv2.cvtColor(m_room, cv2.COLOR_GRAY2BGR)
        mm[:, :, 0] = 0
        mm[:, :, 1] = 0
        ov = vis.copy()
        ov[py:py + ph, px:px + pw] = cv2.addWeighted(panel, 0.45, mm, 0.55, 0)
        for c in cs[:12]:
            x, y, w, h = c["box"]
            col = (0, 0, 255) if c["area"] >= MINA else (255, 255, 0)
            cv2.rectangle(ov, (px + x, py + y), (px + x + w, py + y + h), col, 2)
            cv2.putText(ov, str(c["area"]), (px + x, max(py + y - 6, 20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, col, 2)
        if d["player"]:
            cx, cy = d["player"]["center"]
            cv2.circle(ov, (int(cx), int(cy)), 14, (0, 255, 255), 3)
        for c in d["chests"]:
            cx, cy = c["center"]
            cv2.drawMarker(ov, (int(cx), int(cy)), (255, 0, 255), cv2.MARKER_CROSS, 26, 3)
        name = os.path.splitext(os.path.basename(src))[0]
        save(os.path.join(OUTDIR, name + "_rooms.png"), ov)
        save(os.path.join(OUTDIR, name + "_roommask.png"), m_room)
        print("  已存:", os.path.join(OUTDIR, name + "_rooms.png"))

        # ---- 右下图标签：校准「我的位置」图标中心 ----
        band = img[930:1080, 1600:1920]
        g = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
        mb = cv2.inRange(g, 150, 255)
        mb = cv2.morphologyEx(mb, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        bs = comps(mb, 300)
        print("  右下按钮带(1600..1920, 930..1080)亮斑:")
        for c in bs[:8]:
            print("      area=%6d center(全图)=%s" % (c["area"],
                  (c["center"][0] + 1600, c["center"][1] + 930)))

    return 0


if __name__ == "__main__":
    sys.exit(main())
