"""固定刷新点「槽位」坐标提取 v2：用生产 `MapReader` 读每张全览图，取玩家金盘。

假设（本轮要验的）：
    用户给的「固定刷X点N-全览图」是**角色正站在该刷箱点上**开的地图 ⇒
    图里的**玩家金盘坐标** 就等于 该刷箱点的**全览面板坐标**。

同时顺带回答两个待裁决项需要的证据：
    - `view()`（金盘面积带判别）在这些图上的稳定度 → 供 B1/B2；
    - `chests(view='fullview')`（0.40 尺度）在**有箱/无箱**样本上的读数 → 供 B3。

用法：
    python tools/probe_slot_coords.py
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
SCAN_DIR = os.path.join(SAMPLES, "扫描（Q键）样本")

GROUPS = [
    ("fixed", FIXED_DIR, [
        "全览图-各个固定刷新点参照标记.png",
        "全览图-各个固定刷新点详细标注.png",
        "固定刷木箱点1-全览图（没有全开只能看到这一些）.png",
        "固定刷木箱点2-全览.png",
        "固定刷木箱&瓷瓶点1-全览.png",
        "固定刷木箱&瓷瓶点2-全览图.png",
    ]),
    ("random", RAND_DIR, [
        "路线指引.png",
        "路线指引V2.png",
        "随机箱子样本2（新手局只会刷两个大箱子）.png",
        "随机箱子样本3.png",
        "随机箱子样本4（无宝藏房版本）.png",
        "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png",
        "随机箱子样本5.png", "随机箱子样本6.png", "随机箱子样本7.png",
        "随机箱子样本8.png", "随机箱子样本9.png", "随机箱子样本10.png",
        "随机箱子样本11.png",
        "附加：特殊区域雕像交互位置(全览模式）.png",
    ]),
]


def imread_true(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def main():
    r = hud.MapReader()
    rows = []
    for group, d, names in GROUPS:
        for n in names:
            p = os.path.join(d, n)
            if not os.path.exists(p):
                print(f"[skip] 不存在: {n}")
                continue
            img = imread_true(p)
            if img is None:
                print(f"[skip] 读不了: {n}")
                continue
            opened = r.is_open(img)
            d_ = r.read(img) if opened else {"score": 0.0, "view": None,
                                             "player": None, "chests": []}
            v = d_.get("view")
            pl = d_.get("player")
            ch = d_.get("chests", [])
            blobs = r._gold_blobs(img) if opened else []
            print(f"\n=== [{group}] {n}")
            print(f"    is_open={opened} gate={d_.get('score'):.3f}  view={v}"
                  f"  player={None if pl is None else pl['center']}"
                  f"(area={None if pl is None else pl['area']})")
            if ch:
                for c in ch:
                    print(f"      chest score={c['score']:.3f} at {c['center']}")
            else:
                print("      chest: 无")
            big = sorted(blobs, key=lambda b: -b["area"])[:4]
            for b in big:
                print(f"      goldblob area={b['area']:5d} short={b['short']:3d} "
                      f"long={b['long']:3d} ar={b['ar']:.2f} white={b['white']:3d} "
                      f"c={b['center']}")
            rows.append((group, n, v, None if pl is None else pl["center"], len(ch)))
    print("\n\n===== 汇总（group / 文件 / view / 玩家中心 / 宝箱数）=====")
    for row in rows:
        print(" | ".join(str(x) for x in row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
