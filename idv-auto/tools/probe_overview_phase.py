"""全览图「跨局同相位」验证 + 固定槽位坐标系标定。

要回答的两个问题：
    ① 19 张全览图的**地图布局是否同相位**（同一像素坐标 = 同一世界位置）？
       若成立，「固定刷新点」才能写成**全览面板坐标常量**。
    ② 若同相位，把 4 张「固定刷X点N-全览图」里的**玩家金盘坐标**读出来，
       就是该槽位的坐标（前提：主人是站在该刷箱点上开的地图）。

做法：裁 `MAP_PANEL` → 暖棕房间掩码（`MAP_ROOM_BAND`）→ 与**参照图**
      （`全览图-各个固定刷新点参照标记.png`）做 `cv2.phaseCorrelate` 求 (dx, dy)。

只读，不改生产代码。输出 JSON + 二值掩码联系表供目视。

用法：
    python tools/probe_overview_phase.py
"""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                        # noqa: E402
import core.hud as hud                               # noqa: E402
import core.vision as vision                         # noqa: E402

SAMPLES = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots"
FIXED_DIR = os.path.join(SAMPLES, "多次试验总结出的固定刷新点")
RAND_DIR = os.path.join(SAMPLES, "随机箱子位置样本&总路线指引样本")
OUT = os.path.join(config.LOG_DIR, "route_guide")

REF = ("fixed", "全览图-各个固定刷新点参照标记.png")
SAMPLE_LIST = [
    ("fixed", "全览图-各个固定刷新点参照标记.png"),
    ("fixed", "全览图-各个固定刷新点详细标注.png"),
    ("fixed", "固定刷木箱点1-全览图（没有全开只能看到这一些）.png"),
    ("fixed", "固定刷木箱点2-全览.png"),
    ("fixed", "固定刷木箱&瓷瓶点1-全览.png"),
    ("fixed", "固定刷木箱&瓷瓶点2-全览图.png"),
    ("random", "路线指引.png"),
    ("random", "路线指引V2.png"),
    ("random", "随机箱子样本2（新手局只会刷两个大箱子）.png"),
    ("random", "随机箱子样本3.png"),
    ("random", "随机箱子样本4（无宝藏房版本）.png"),
    ("random", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png"),
    ("random", "随机箱子样本5.png"),
    ("random", "随机箱子样本6.png"),
    ("random", "随机箱子样本7.png"),
    ("random", "随机箱子样本8.png"),
    ("random", "随机箱子样本9.png"),
    ("random", "随机箱子样本10.png"),
    ("random", "随机箱子样本11.png"),
    ("random", "附加：特殊区域雕像交互位置(全览模式）.png"),
]


def imread_true(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def path_of(group, name):
    return os.path.join(FIXED_DIR if group == "fixed" else RAND_DIR, name)


def room_mask(img):
    """暖棕房间掩码（面板内），uint8 0/255。"""
    hsv = cv2.cvtColor(vision.roi(img, hud.MAP_PANEL), cv2.COLOR_BGR2HSV)
    band = hud.MAP_ROOM_BAND
    m = ((hsv[..., 0] >= band["hue"][0]) & (hsv[..., 0] <= band["hue"][1]) &
         (hsv[..., 1] >= band["sat_min"]) & (hsv[..., 1] <= band["sat_max"]) &
         (hsv[..., 2] >= band["val_min"]) & (hsv[..., 2] <= band["val_max"])
         ).astype(np.uint8) * 255
    # 形态学去噪，让结构主导相关峰
    k = np.ones((5, 5), np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k, iterations=2)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k, iterations=1)
    return m


def phase(ref_m, m):
    a = np.float32(ref_m) / 255.0
    b = np.float32(m) / 255.0
    # ⚠️ OpenCV 4.13 的 `phaseCorrelate` **只接受最多 3 个参数**（源码+窗，不能两边各给窗）
    h, w = a.shape
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(a, b, win)
    return float(dx), float(dy), float(resp)


def main():
    os.makedirs(OUT, exist_ok=True)
    ref_img = imread_true(path_of(*REF))
    ref_m = room_mask(ref_img)
    print(f"参照图: {REF[1]}  暖棕像素 {int((ref_m > 0).sum())}")

    rows, tiles = [], []
    for group, name in SAMPLE_LIST:
        p = path_of(group, name)
        if not os.path.exists(p):
            print(f"[skip] 不存在: {name}")
            continue
        img = imread_true(p)
        if img is None:
            print(f"[skip] 读不了: {name}")
            continue
        m = room_mask(img)
        dx, dy, resp = phase(ref_m, m)
        r = hud.MapReader()
        d_ = r.read(img)
        pl = d_.get("player")
        px1, py1 = hud.MAP_PANEL[0], hud.MAP_PANEL[1]
        rows.append(dict(group=group, name=name,
                         dx=round(dx, 2), dy=round(dy, 2), resp=round(resp, 4),
                         view=d_.get("view"),
                         player=None if pl is None else list(pl["center"]),
                         player_panel=None if pl is None else
                         [pl["center"][0] - px1, pl["center"][1] - py1],
                         n_chest=len(d_.get("chests", []))))
        print(f"  dx={dx:7.2f} dy={dy:7.2f} resp={resp:.4f}  view={d_.get('view'):8s} "
              f"player={None if pl is None else pl['center']}  {name}")
        tiles.append((name, m))

    outp = os.path.join(OUT, "overview_phase.json")
    with open(outp, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    print(f"\nJSON: {outp}")

    # 掩码联系表（4 列），便于目视比对布局
    if tiles:
        tw, th = 420, 376
        cols = 4
        rows_n = (len(tiles) + cols - 1) // cols
        sheet = np.full((rows_n * (th + 18), cols * tw), 30, np.uint8)
        for k, (name, m) in enumerate(tiles):
            t = cv2.resize(m, (tw, th), interpolation=cv2.INTER_AREA)
            ry, rx = divmod(k, cols)
            y0, x0 = ry * (th + 18), rx * tw
            sheet[y0:y0 + th, x0:x0 + tw] = t
            cv2.putText(sheet, f"{k:02d}", (x0 + 4, y0 + th + 14),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, 230, 1, cv2.LINE_AA)
        sp = os.path.join(OUT, "overview_room_sheet.png")
        cv2.imencode(".png", sheet)[1].tofile(sp)
        print(f"掩码联系表: {sp}  （序号顺序同上面打印顺序）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
