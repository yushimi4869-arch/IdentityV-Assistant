# -*- coding: utf-8 -*-
"""扫描一批帧：地图开着的那些帧里，玩家标记/暖棕房间分别在哪。**只读。**

用途（2026-10-01）：
    验证「我的位置」视图是否**把玩家钉在固定屏幕位置**。
    若成立 ⇒ 用玩家**屏幕坐标**算 ΔP/朝向**恒为 0**，
    与日志里 5 次 `位移≈0（卡住或贴墙）` 完全吻合。

判据：
    · 同一局、不同时刻、地图开着 → player.center 若**方差≈0** ⇒ 钉死
    · 同时看 rooms 的 box 是否**随移动而平移**（平移 ⇒ 视图在跟随；不动 ⇒ 视图静止）

用法：
    python tools/diag_player_pin.py logs/_f10_frames 2
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "logs/_f10_frames"
    step = int(sys.argv[2]) if len(sys.argv) > 2 else 2

    r = hud.MapReader()
    files = sorted(f for f in os.listdir(d) if f.lower().endswith(".png"))[::step]
    rows = []
    for f in files:
        p = os.path.join(d, f)
        try:
            img = capture.imread_true(p)
        except Exception as e:
            print("!! 读失败", f, e)
            continue
        try:
            dd = r.read(img)
        except Exception as e:
            print("!! 判失败", f, e)
            continue
        pc = dd["player"]["center"] if dd["player"] else None
        rows.append((f, dd["found"], pc, len(dd["chests"]), len(dd["rooms"]),
                     [rr["box"] for rr in dd["rooms"]][:3]))
        print("%-16s open=%-5s player=%-12s chests=%d rooms=%d %s"
              % (f, dd["found"], pc, len(dd["chests"]), len(dd["rooms"]),
                 [rr["box"] for rr in dd["rooms"]][:2]))

    pts = [t[2] for t in rows if t[2]]
    print("\n---- 汇总 ----")
    print("总帧 %d，地图开着 %d，读到 player %d"
          % (len(rows), sum(1 for t in rows if t[1]), len(pts)))
    if len(pts) >= 2:
        a = np.array(pts, dtype=float)
        print("player.center: x min/max/mean/std = %.1f/%.1f/%.1f/%.2f"
              % (a[:, 0].min(), a[:, 0].max(), a[:, 0].mean(), a[:, 0].std()))
        print("player.center: y min/max/mean/std = %.1f/%.1f/%.1f/%.2f"
              % (a[:, 1].min(), a[:, 1].max(), a[:, 1].mean(), a[:, 1].std()))
        uniq = sorted(set(pts))
        print("去重后的 player.center 取值（前 20）:", uniq[:20])

    # 暖棕房间 box 是否平移
    boxes = [t[5] for t in rows if t[5]]
    print("\n暖棕房间 box 出现次数:", len(boxes))
    for b in boxes[:15]:
        print("   ", b)
    return 0


if __name__ == "__main__":
    sys.exit(main())
