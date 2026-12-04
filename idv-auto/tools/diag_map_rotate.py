# -*- coding: utf-8 -*-
"""测地图视图的**旋转与缩放**：决定「屏幕方向 → 按键」能否用固定映射。**只读。**

为什么要它（2026-10-01）：
    已证室内「我的位置」视图**跟随玩家滚动**（内容平移 (47.7,-32.5)→(108.4,-133.6)，
    而玩家标记恒在 (1087,540)）。这解释了 `NavBrain` 室内 5/6 次报 `位移≈0`。

    但"能不能改好"取决于**另一个量**：视图是否随相机**旋转**。
      · 若**不旋转**（世界正北朝上）⇒ 屏幕误差向量 (target−player) 直接就是世界误差，
        按键映射是固定旋转 ⇒ 可闭环导航（甚至免标定）。
      · 若**随相机旋转** ⇒ 同一个键在不同相机朝向下指向不同屏幕方向，
        必须**每段会话重新标定**（项目 run 3 已实测：同键跨局差 43°）。

做法：ECC（OpenCV `findTransformECC`）
    · `MOTION_EUCLIDEAN` → 旋转角 + 平移
    · `MOTION_AFFINE`    → 再加各向异性缩放
    对照组：
      · 室外 `logs/wasd_map_gt/02→03`（已知 ΔP=(143,-4) 有效）
      · 室内 `logs/_f10_frames/00024→00043`（已知玩家钉死）

用法：
    python tools/diag_map_rotate.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402


def panel(img):
    x1, y1, x2, y2 = hud.MAP_PANEL
    return img[y1:y2, x1:x2]


def gray(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0


def mask_of(shape, pad=20):
    m = np.zeros(shape, np.uint8)
    m[pad:-pad, pad:-pad] = 255
    return m


def ecc(a, b, motion):
    ga, gb = gray(a), gray(b)
    warp = np.eye(2, 3, dtype=np.float32)
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 300, 1e-6)
    try:
        cc, warp = cv2.findTransformECC(ga, gb, warp, motion, crit,
                                        mask_of(ga.shape), 5)
    except cv2.error as e:
        return None, None, "ECC 不收敛：%s" % str(e).strip().splitlines()[-1]
    return warp, float(cc), None


def report(title, pa, pb):
    print("\n" + "-" * 74)
    print(title)
    print("-" * 74)

    # 1) 纯平移
    w, cc, err = ecc(pa, pb, cv2.MOTION_TRANSLATION)
    if err:
        print("  平移: ", err)
    else:
        print("  纯平移      : 平移(%+7.2f,%+7.2f)                       ECC=%.4f"
              % (w[0, 2], w[1, 2], cc))

    # 2) 欧氏（旋转 + 平移）
    w, cc, err = ecc(pa, pb, cv2.MOTION_EUCLIDEAN)
    if err:
        print("  欧氏: ", err)
    else:
        ang = np.degrees(np.arctan2(w[1, 0], w[0, 0]))
        print("  旋转+平移   : 角 %+7.2f°  平移(%+7.2f,%+7.2f)          ECC=%.4f"
              % (ang, w[0, 2], w[1, 2], cc))

    # 3) 仿射（再加缩放/切变）
    w, cc, err = ecc(pa, pb, cv2.MOTION_AFFINE)
    if err:
        print("  仿射: ", err)
    else:
        sx = float(np.hypot(w[0, 0], w[1, 0]))
        sy = float(np.hypot(w[0, 1], w[1, 1]))
        ang = np.degrees(np.arctan2(w[1, 0], w[0, 0]))
        print("  仿射        : 角 %+7.2f°  缩放 x%.4f y%.4f           ECC=%.4f"
              % (ang, sx, sy, cc))
    return


def main():
    jobs = [
        ("室外（固定地图，ΔP 有效） 02_after_walk_player → 03_cal_w",
         "logs/wasd_map_gt/02_after_walk_player.png",
         "logs/wasd_map_gt/03_cal_w.png"),
        ("室外（图一直开着） 03_cal_w → 05_cal_a",
         "logs/wasd_map_gt/03_cal_w.png",
         "logs/wasd_map_gt/05_cal_a.png"),
        ("室内（滚动视图，ΔP 恒 0） frame_00024 → frame_00031",
         "logs/_f10_frames/frame_00024.png",
         "logs/_f10_frames/frame_00031.png"),
        ("室内（滚动视图，大位移） frame_00031 → frame_00043",
         "logs/_f10_frames/frame_00031.png",
         "logs/_f10_frames/frame_00043.png"),
        ("第 9 局同局对照 map_room_chests → map_other_room",
         "pngshots/map_f9/map_room_chests.png",
         "pngshots/map_f9/map_other_room.png"),
    ]
    for title, a, b in jobs:
        if not (os.path.exists(a) and os.path.exists(b)):
            print("\n!! 缺文件，跳过:", title)
            continue
        report(title, panel(capture.imread_true(a)), panel(capture.imread_true(b)))

    print("\n" + "=" * 74)
    print("判读口径")
    print("=" * 74)
    print("  · 欧氏角 ≈ 0° 且 ECC(欧氏) 不比 ECC(平移) 明显高")
    print("      ⇒ 视图**不旋转** ⇒ 屏幕方向即世界方向，按键映射可固定/一次性标定")
    print("  · 欧氏角明显 ≠ 0° ⇒ 视图随相机旋转 ⇒ 每次会话必须重新标定按键向量")
    print("  · 仿射缩放 ≠ 1.000 ⇒ 视图有缩放（全览/我的位置比例不同，已知 0.858×）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
