# -*- coding: utf-8 -*-
"""临时探针 A：把用户手绘「路线指引图」与真机室内帧做结构对照。

回答两个问题：
  ① 这张指引图处于哪个视图（我的位置 / 全览）？内容占比多少？
  ② 室内地图是不是**每局同一张**（决定路线能否硬编码）？

只读 `logs/**`，只写 `logs/route_guide/**`。不改任何生产判据。
"""
import glob
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

X1, Y1, X2, Y2 = hud.MAP_PANEL
OUT = r"D:\IDV-auto\logs\route_guide"
REF = os.path.join(OUT, "guide_original.png")


def panel(img):
    return img[Y1:Y2, X1:X2]


def masks(img):
    """返回 (暖棕房间 mask, 冷蓝灰 mask)，均裁在 MAP_PANEL 内。"""
    hsv = cv2.cvtColor(panel(img), cv2.COLOR_BGR2HSV)
    r = hud.MAP_ROOM_BAND
    room = cv2.inRange(hsv,
                       np.array([r["hue"][0], r["sat_min"], r["val_min"]], np.uint8),
                       np.array([r["hue"][1], r["sat_max"], r["val_max"]], np.uint8))
    cool = cv2.inRange(hsv, np.array([90, 0, 80], np.uint8),
                       np.array([135, 90, 200], np.uint8))
    return room, cool


# ---------------------------------------------------------------- 参考图
ref = cv2.imread(REF)
assert ref is not None, REF
room, cool = masks(ref)
print("面板 %dx%d = %d px" % (X2 - X1, Y2 - Y1, (X2 - X1) * (Y2 - Y1)))
print("参考图：暖棕 %d px ｜ 冷蓝灰 %d px"
      % (int(room.sum() // 255), int(cool.sum() // 255)))

union = cv2.bitwise_or(room, cool)
ys, xs = np.where(union > 0)
bx1, bx2, by1, by2 = xs.min(), xs.max(), ys.min(), ys.max()
cw, ch = int(bx2 - bx1 + 1), int(by2 - by1 + 1)
print("参考图内容 bbox(面板系) = (%d,%d)-(%d,%d) → %dx%d ｜ 占面板 %.0f%%×%.0f%%"
      % (bx1, by1, bx2, by2, cw, ch, 100.0 * cw / (X2 - X1), 100.0 * ch / (Y2 - Y1)))

mr = hud.MapReader()
d = mr.read(ref)
print("参考图 rooms=%d 个，面积降序 %s"
      % (len(d["rooms"]), [r["area"] for r in d["rooms"]]))
print("参考图 chests=%d 个 ｜ player=%s ｜ gate=%.3f"
      % (len(d["chests"]), d["player"], d["score"]))

ref_content = panel(ref)[by1:by2 + 1, bx1:bx2 + 1].copy()
cv2.imwrite(os.path.join(OUT, "ref_content.png"), ref_content)
ref_gray = cv2.cvtColor(ref_content, cv2.COLOR_BGR2GRAY)


# ---------------------------------------------------------------- 多尺度匹配
def best_match(frame_gray, tpl_gray, s0=0.20, s1=1.40, step=0.02):
    best = (0.0, 0.0, None)
    s = s0
    while s <= s1 + 1e-9:
        h, w = int(tpl_gray.shape[0] * s), int(tpl_gray.shape[1] * s)
        s += step
        if h < 12 or w < 12:
            continue
        if h >= frame_gray.shape[0] or w >= frame_gray.shape[1]:
            continue
        t = cv2.resize(tpl_gray, (w, h), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(frame_gray, t, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(res)
        if mx > best[0]:
            best = (float(mx), float(s), loc)
    return best


# ---------------------------------------------------------------- 真机帧
for tag in ("_f11_frames", "_f12_frames"):
    files = sorted(glob.glob(os.path.join("logs", tag, "*.png")))
    hits = []
    for f in files:
        img = cv2.imread(f)
        if img is None:
            continue
        try:
            rr = mr.rooms(img)
        except Exception:                                    # noqa: BLE001
            rr = []
        if rr:
            hits.append((f, int(rr[0]["area"]), len(rr)))
    hits.sort(key=lambda t: -t[1])
    print("\n---- %s：%d 帧，rooms 命中 %d 帧" % (tag, len(files), len(hits)))
    for f, a, n in hits[:6]:
        print("     %-46s 最大 %6d px ｜ 共 %d 块" % (os.path.basename(f), a, n))

    if not hits:
        continue
    f0 = hits[0][0]
    img = cv2.imread(f0)
    g = cv2.cvtColor(panel(img), cv2.COLOR_BGR2GRAY)
    m, s, loc = best_match(g, ref_gray)
    print("     ★ 最佳帧 %s 与参考图内容的多尺度 NCC = %.4f @ scale %.2f loc %s"
          % (os.path.basename(f0), m, s, loc))

    rm, cm = masks(img)
    cv2.imwrite(os.path.join(OUT, tag.strip("_") + "_best_room.png"), rm)
    cv2.imwrite(os.path.join(OUT, tag.strip("_") + "_best_cool.png"), cm)

    # 与参考图同尺度拼图（高度统一 420）
    def fit(m_, h=420):
        k = h / float(m_.shape[0])
        return cv2.resize(m_, (max(1, int(m_.shape[1] * k)), h),
                          interpolation=cv2.INTER_NEAREST)

    sheet = np.hstack([fit(room), fit(rm), fit(cm)]) if rm is not None else fit(room)
    sheet = cv2.cvtColor(sheet, cv2.COLOR_GRAY2BGR)
    cv2.putText(sheet, "REF rooms", (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                (0, 255, 0), 2)
    cv2.imwrite(os.path.join(OUT, tag.strip("_") + "_cmp.png"), sheet)

cv2.imwrite(os.path.join(OUT, "ref_room.png"), room)
cv2.imwrite(os.path.join(OUT, "ref_cool.png"), cool)
print("\n输出目录", OUT)
