# -*- coding: utf-8 -*-
"""临时探针 H：路线能否硬编码的三个决定性问题。

Q1 不同局之间，**墙/走廊骨架**是否同构？（若不同 ⇒ 地图每局随机 ⇒ 不能硬编码）
Q2 用户指引图（全览）与真机「我的位置」帧，能否用**缩放+平移**互相映射？
Q3 「全览」帧与「我的位置」帧的**内容范围**关系（谁包含谁）？

方法：多尺度 NCC 求最优缩放 + 相位相关求平移，报对齐后的结构 Dice。

只读 `logs/**` + `pngshots/**`，只写 `logs/route_guide/**`。
"""
import glob
import os
import sys

sys.path.insert(0, r"D:\IDV-auto")

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import hud  # noqa: E402

OUT = r"D:\IDV-auto\logs\route_guide"
X1, Y1, X2, Y2 = hud.MAP_PANEL
mr = hud.MapReader()
PW, PH = X2 - X1, Y2 - Y1


def content_mask(img):
    """地图内容 mask：面板内「比背景亮」的像素（墙+走廊+房间，不含空白）。"""
    hsv = cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2]
    return ((v >= 62) & (v <= 255)).astype(np.uint8)


def warm_mask(img):
    hsv = cv2.cvtColor(img[Y1:Y2, X1:X2], cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, np.array([6, 30, 85], np.uint8),
                       np.array([20, 80, 165], np.uint8))


def dice(a, b):
    a, b = a > 0, b > 0
    s = a.sum() + b.sum()
    return float(2 * (a & b).sum() / s) if s else 0.0


def pad_center(m, k, size=(PH, PW)):
    """把 mask 按比例 k 缩放后居中放进固定画布，返回 (画布, 有效区域bbox)。"""
    h, w = max(1, int(m.shape[0] * k)), max(1, int(m.shape[1] * k))
    mm = cv2.resize(m, (w, h), interpolation=cv2.INTER_NEAREST)
    canvas = np.zeros(size, np.uint8)
    oh, ow = (size[0] - h) // 2, (size[1] - w) // 2
    oh, ow = max(0, oh), max(0, ow)
    h = min(h, size[0] - oh)
    w = min(w, size[1] - ow)
    canvas[oh:oh + h, ow:ow + w] = mm[:h, :w]
    return canvas


def search_scale_translate(src, dst, ks):
    """找 k 与平移，使 src 缩放后与 dst 最像（用内容 mask 的 Dice）。"""
    best = (0.0, None, None)
    for k in ks:
        c = pad_center(src, k)
        if c.sum() == 0:
            continue
        fa = np.float32(c) / 255.0
        fb = np.float32(dst) / 255.0
        try:
            (dx, dy), resp = cv2.phaseCorrelate(fa, fb)
        except Exception:                                    # noqa: BLE001
            continue
        M = np.float32([[1, 0, -dx], [0, 1, -dy]])
        c2 = cv2.warpAffine(c, M, (PW, PH))
        d = dice(dst, c2)
        if d > best[0]:
            best = (d, k, (round(dx, 1), round(dy, 1), round(float(resp), 4)))
        # 也试"不做平移"
        d0 = dice(dst, c)
        if d0 > best[0]:
            best = (d0, k, (0.0, 0.0, 0.0))
    return best


# ---------------- 收集代表帧 ----------------
def load_rep(pattern, want_view):
    out = []
    for f in sorted(glob.glob(pattern)):
        img = cv2.imread(f)
        if img is None or img.shape[0] < Y2 or img.shape[1] < X2:
            continue
        try:
            if not mr.is_open(img):
                continue
        except Exception:                                    # noqa: BLE001
            continue
        d = mr.read(img)
        kind = "全览" if d["player"] is None else "我的位置"
        if kind != want_view:
            continue
        c = content_mask(img)
        out.append(dict(f=f, content=c, warm=warm_mask(img),
                        cover=float((c > 0).sum()) / (PW * PH),
                        player=(d["player"] or {}).get("center"),
                        chests=len(d["chests"])))
    return out


guide = cv2.imread(os.path.join(OUT, "guide_original.png"))
G = dict(f="(用户指引图)", content=content_mask(guide), warm=warm_mask(guide),
         cover=float((content_mask(guide) > 0).sum()) / (PW * PH),
         player=None, chests=0)

sets = {}
for tag, pat in (("f11", "logs/_f11_frames/*.png"),
                 ("f12", "logs/_f12_frames/*.png"),
                 ("f10", "logs/_f10_frames/*.png")):
    sets[tag] = dict(ov=load_rep(pat, "全览"), lo=load_rep(pat, "我的位置"))

print("内容覆盖率（面板 %dx%d）：" % (PW, PH))
print("  用户指引图      %.3f" % G["cover"])
for tag, s in sets.items():
    for k in ("ov", "lo"):
        if s[k]:
            cs = sorted(r["cover"] for r in s[k])
            print("  %-5s %-3s n=%-4d 覆盖率 %.3f ~ %.3f（中位 %.3f）"
                  % (tag, k, len(cs), cs[0], cs[-1], cs[len(cs) // 2]))
        else:
            print("  %-5s %-3s n=0" % (tag, k))

print("\n全览帧清单：")
for tag, s in sets.items():
    for r in s["ov"]:
        print("  %-5s %-46s 覆盖 %.3f 暖棕 %d"
              % (tag, os.path.basename(r["f"]), r["cover"],
                 int((r["warm"] > 0).sum())))

KS = [round(0.10 + 0.05 * i, 2) for i in range(29)]        # 0.10~1.50

print("\n==== Q1 不同局「我的位置」帧的骨架是否同构 ====")
lo_reps = {}
for tag, s in sets.items():
    if s["lo"]:
        lo_reps[tag] = max(s["lo"], key=lambda r: r["cover"])
lo_reps["guide"] = G
names = list(lo_reps)
for a in names:
    if a == "guide":
        print("  %-6s 覆盖率 %.3f（全览）" % (a, lo_reps[a]["cover"]))
    else:
        print("  %-6s 覆盖率 %.3f" % (a, lo_reps[a]["cover"]))
for i, a in enumerate(names):
    for b in names[i + 1:]:
        print("  %-6s → %-6s : 未对齐 %.3f ｜ 最优 %.3f @scale %.2f %s"
              % (a, b, dice(lo_reps[b]["content"], lo_reps[a]["content"]),
                 *search_scale_translate(lo_reps[a]["content"],
                                         lo_reps[b]["content"], KS)))

print("\n==== Q2 用户指引图 → 各局「我的位置」帧 ====")
for a in names:
    if a == "guide":
        continue
    r = search_scale_translate(G["content"], lo_reps[a]["content"], KS)
    print("  指引图 → %-6s : Dice %.3f @scale %.2f offset %s"
          % (a, r[0], r[1] if r[1] else -1, r[2]))

print("\n==== Q3 全览帧 vs 我的位置帧（同局内）====")
for tag, s in sets.items():
    if not (s["ov"] and s["lo"]):
        continue
    ov = max(s["ov"], key=lambda r: r["cover"])
    lo = max(s["lo"], key=lambda r: r["cover"])
    k = float((ov["content"] > 0).sum()) ** 0.5 / max(1.0, float((lo["content"] > 0).sum()) ** 0.5)
    r = search_scale_translate(lo["content"], ov["content"], KS)
    print("  %-5s 全览覆盖 %.3f ｜ 我的位置覆盖 %.3f ｜ 面积比开方 %.3f ｜ "
          "「我的位置」→「全览」Dice %.3f @scale %.2f %s"
          % (tag, ov["cover"], lo["cover"], k, r[0], r[1] if r[1] else -1, r[2]))

# ---------------- 目视：对齐叠加图 ----------------
def overlay(aimg, bimg, k, off, path):
    """a 缩放 k + 平移 off 后与 b 叠加：红=a 蓝=b 白=重合。"""
    c = pad_center(aimg, k)
    M = np.float32([[1, 0, -off[0]], [0, 1, -off[1]]])
    c = cv2.warpAffine(c, M, (PW, PH))
    vis = np.zeros((PH, PW, 3), np.uint8)
    vis[:, :, 2] = c
    vis[:, :, 0] = bimg
    cv2.imwrite(path, vis)


for a in names:
    if a == "guide" or a not in lo_reps:
        continue
    r = search_scale_translate(G["content"], lo_reps[a]["content"], KS)
    if r[1]:
        overlay(G["content"], lo_reps[a]["content"], r[1], r[2][:2],
                os.path.join(OUT, "align_guide_to_%s.png" % a))
print("\n对齐叠加图已写 logs/route_guide/align_guide_to_*.png")
print("（红=用户指引图内容，蓝=真机帧内容，白=重合）")
