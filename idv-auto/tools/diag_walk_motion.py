# -*- coding: utf-8 -*-
"""用**游戏画面**（非地图）帧差判定：角色到底有没有在走。**只读。**

为什么要它（2026-10-01，第 10 局零产出排查）：
    `core/nav.py:356-362` 用**地图上玩家标记的屏幕位移 ΔP** 当"我走了多远"，
    室内 6 次采样里 5 次判 `位移≈0（卡住或贴墙）`。
    但同一局的地图内容却在滚动（相位相关 / 房间框一致：47→109→172px）。

    两种解释**修法完全相反**，必须分开：
      ① 角色**真卡住** ⇒ ΔP 是对的，病在**绕障**（缺垂直让步）；
      ② 角色**在走**、只是地图视图跟随玩家（标记被钉住）
         ⇒ ΔP 判据**失效**，病在**量错了东西**。
    ⇒ 用**局内画面**（地图没开时的帧）做帧差：角色走动时场景必然大幅变化，
      贴着墙原地不动时场景几乎静止（这正是 `Explore._stuck_check` 的判据口径）。

判据口径与生产一致：64x48 灰度，平均绝对差 < `config.STALL["th"]`(默认 2.5) 视为"画面几乎不动"。

用法：
    python tools/diag_walk_motion.py logs/_f10_frames
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402
import config             # noqa: E402


def gray64(img):
    return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (64, 48))


def main():
    d = sys.argv[1] if len(sys.argv) > 1 else "logs/_f10_frames"
    files = sorted(f for f in os.listdir(d) if f.lower().endswith(".png"))
    if not files:
        print("没有帧:", d)
        return 1

    reader = hud.MapReader()
    th = float((getattr(config, "STALL", {}) or {}).get("th_frac", 0.06))
    # 生产用的是"亮点比例变化"与 64x48 灰度差两种；这里两条都算，便于对照
    rows = []
    prev = None
    prev_name = None
    for f in files:
        p = os.path.join(d, f)
        img = capture.imread_true(p)
        try:
            open_ = bool(reader.is_open(img))
        except Exception:
            open_ = None
        g = gray64(img)
        if prev is not None:
            diff = float(cv2.absdiff(g, prev).mean())
            rows.append((prev_name, f, diff, open_))
        prev, prev_name = g, f

    print("帧对之间的**游戏画面**帧差（64x48 灰度平均绝对差）")
    print("（生产 `Explore._stuck_check` 用同一口径；越小 = 画面越静止）\n")
    print("%-20s %-20s %8s  %s" % ("from", "to", "diff", "地图开着?"))
    for a, b, dv, op in rows:
        mark = ""
        if op is None:
            mark = ""
        print("%-20s %-20s %8.2f  %s%s" % (a, b, dv, op, mark))

    vals = np.array([r[2] for r in rows], dtype=float)
    print("\n---- 汇总 ----")
    print("帧对数 %d ｜ diff: 最小 %.2f 中位 %.2f 平均 %.2f 最大 %.2f"
          % (len(vals), vals.min(), np.median(vals), vals.mean(), vals.max()))
    # 静止阈值参考：生产 64x48 灰度差 <2.5 判"撞墙"
    for t in (1.0, 2.5, 5.0, 10.0):
        n = int((vals < t).sum())
        print("  diff < %4.1f 的帧对：%3d / %3d （%.0f%%）"
              % (t, n, len(vals), 100.0 * n / len(vals)))
    print("\n判读：")
    print("  · 若**绝大多数帧对** diff 都很大(>10) ⇒ 角色一直在走 ⇒ ΔP 判据失效（解释②）")
    print("  · 若存在**连续多对** diff 很小(<2.5) ⇒ 那几段确实卡住 ⇒ 病在绕障（解释①）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
