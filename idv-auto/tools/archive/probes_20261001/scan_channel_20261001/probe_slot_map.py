"""固定刷新点「槽位」提取：把用户标注的固定刷箱点映射到全览图面板坐标系。

背景（2026-10-01 用户提供）：
    箱子**激活随机**，但**刷新点是固定槽位**（`多次试验总结出的固定刷新点\\`）。
    全览图坐标**跨局固定**（已实测：真机 vs 离线 7 图相位相关 |dx|,|dy| ≤ 0.07px）
    ⇒ 槽位可以写成**全览面板坐标常量**，作为路线规划的靶子先验。

做什么（只读，不改生产代码）：
    1. 裁出 `MAP_PANEL` 区域并 2× 放大，落盘供人工目视（比硬编码像素坐标可靠）；
    2. 顺带统计用户**黄色标注**像素的连通域中心 —— 只作**粗定位线索**，
       ⚠️ 箭头是斜的、文字也是一片黄色，**中心不等于槽位**，必须目视复核。

用法：
    python tools/probe_slot_map.py
"""
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                        # noqa: E402
import core.hud as hud                               # noqa: E402

SAMPLES = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
FIXED_DIR = os.path.join(SAMPLES, "多次试验总结出的固定刷新点")
RAND_DIR = os.path.join(SAMPLES, "随机箱子位置样本&总路线指引样本")
OUT = os.path.join(config.LOG_DIR, "route_guide")

# 需要目视复盘的图：分成「固定刷新点」与「随机箱子」两组
FIXED = [
    "全览图-各个固定刷新点参照标记.png",
    "全览图-各个固定刷新点详细标注.png",
    "固定刷木箱点1-全览图（没有全开只能看到这一些）.png",
    "固定刷木箱点2-全览.png",
    "固定刷木箱&瓷瓶点1-全览.png",
    "固定刷木箱&瓷瓶点2-全览图.png",
]
RANDOM = [
    "路线指引.png",
    "路线指引V2.png",
    "随机箱子样本2（新手局只会刷两个大箱子）.png",
    "随机箱子样本3.png",
    "随机箱子样本4（无宝藏房版本）.png",
    "随机箱子样本5.png",
    "随机箱子样本6.png",
    "随机箱子样本7.png",
    "随机箱子样本8.png",
    "随机箱子样本9.png",
    "随机箱子样本10.png",
    "随机箱子样本11.png",
    "附加：特殊区域雕像交互位置(全览模式）.png",
]


def imread_true(p):
    """真彩读图：中文路径必须走 fromfile+imdecode。"""
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def yellow_blobs(img, f=2):
    """用户标注的黄/橙色像素连通域（面板内）。f = 缩略放大倍数。"""
    x1, y1, x2, y2 = hud.MAP_PANEL
    sub = img[y1:y2, x1:x2]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    # 黄/橙/淡黄：H≈15~40 且高饱和高亮
    m = (((hsv[..., 0] >= 12) & (hsv[..., 0] <= 42) &
          (hsv[..., 1] >= 90) & (hsv[..., 2] >= 150))).astype(np.uint8)
    n, _, st, ce = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for k in range(1, n):
        if st[k, 4] < 6:
            continue
        out.append(dict(area=int(st[k, 4]),
                        box=[int(v) for v in st[k, :4]],
                        center=(int(ce[k][0]), int(ce[k][1]))))
    out.sort(key=lambda r: -r["area"])
    return out, int(m.sum())


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, group in ([(n, "fixed") for n in FIXED] +
                        [(n, "random") for n in RANDOM]):
        path = os.path.join(FIXED_DIR if group == "fixed" else RAND_DIR, name)
        if not os.path.exists(path):
            print(f"[skip] 不存在: {name}")
            continue
        img = imread_true(path)
        if img is None:
            print(f"[skip] 读不了: {name}")
            continue
        x1, y1, x2, y2 = hud.MAP_PANEL
        sub = img[y1:y2, x1:x2]
        big = cv2.resize(sub, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_NEAREST)
        tag = os.path.splitext(name)[0]
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)
        outp = os.path.join(OUT, f"slot_{group}_{safe}.png")
        cv2.imencode(".png", big)[1].tofile(outp)

        blobs, ypx = yellow_blobs(img)
        print(f"\n=== [{group}] {name}")
        print(f"    面板放大图: {outp}  ({big.shape[1]}x{big.shape[0]})")
        print(f"    黄标像素 {ypx}，连通域 {len(blobs)} 个（前 8 大，**面板坐标**）")
        for b in blobs[:8]:
            print(f"      area={b['area']:5d} center={b['center']} box={b['box']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
