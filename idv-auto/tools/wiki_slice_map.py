# -*- coding: utf-8 -*-
"""从 BWIKI 的《厄运之女地图介绍》长图里裁出「楼层布局图」与展示图（只读素材加工）。

背景：`docs/wiki/img/加页手记_厄运之女地图介绍.jpg` 是官方宣传长图（1242×7060），
里面同时含**一楼/二楼布局示意**（`docs/route/一楼路线.md` §5.5 要的那份）和若干场景截图。

用法：
    python tools/wiki_slice_map.py                # 按内置框位裁剪到 docs/wiki/map/
    python tools/wiki_slice_map.py --scale 3      # 放大倍数（默认 2）

注意：OpenCV 的 `imread/imwrite` **不支持中文路径**（Windows 上直接返回 None）
⇒ 本脚本统一用 `np.fromfile + cv2.imdecode` / `cv2.imencode + tofile`。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "wiki" / "img" / "加页手记_厄运之女地图介绍.jpg"
OUT = ROOT / "docs" / "wiki" / "map"

# 框位是**原图像素**，由 `tools/wiki_locate_map.py` 的连通域实测 + 裁剪目视复核得到，
# 不是肉眼从缩略图估的（第一版估错过一次：把 y≈950 的**技能说明面板**当成了一楼）。
# 依据：深灰黑底连通域 fill 高、宽 ~814 的两个大块
#   · 一楼布局 (211, 2374, 814, 680)
#   · 二楼布局 (212, 3185, 813, 679)
# 裁切时四周各外扩 ~25px，收进纸张边框与图钉。
BOXES = [
    # 名字,              x1,  y1,   x2,   y2
    ("厄运之女_一楼布局", 195, 2350, 1040, 3070),
    ("厄运之女_二楼布局", 195, 3160, 1040, 3885),
    ("厄运之女_布局图对", 195, 2350, 1040, 3885),
]


def imread_u(path: Path) -> np.ndarray:
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"读不了：{path}")
    return img


def imwrite_u(path: Path, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(path.suffix, img)
    if not ok:
        raise SystemExit(f"编码失败：{path}")
    buf.tofile(str(path))


def main() -> int:
    ap = argparse.ArgumentParser(description="裁《厄运之女地图介绍》长图")
    ap.add_argument("--scale", type=float, default=1.0, help="裁剪后放大倍数")
    a = ap.parse_args()

    img = imread_u(SRC)
    h, w = img.shape[:2]
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"源图 {w}x{h}")

    for name, x1, y1, x2, y2 in BOXES:
        crop = img[y1:y2, x1:x2]
        if a.scale != 1.0:
            crop = cv2.resize(crop, None, fx=a.scale, fy=a.scale,
                              interpolation=cv2.INTER_CUBIC)
        p = OUT / f"{name}.jpg"
        imwrite_u(p, crop)
        print(f"  {p.name}  {crop.shape[1]}x{crop.shape[0]}")

    print(f"\n输出目录：{OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
