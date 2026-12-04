# -*- coding: utf-8 -*-
"""判定「我的位置」地图视图的滚动语义：**跟随玩家居中** vs **世界固定平移**。只读。

背景（2026-10-01，第 10 局 `_f10` 的零产出排查）：
    日志 6 次导航采样里 **5 次**报 `位移≈0（卡住或贴墙）`。
    而 `core/nav.py:356-362` 的判据是：
        dx,dy = P1.player - P0.player ； (dx*dx+dy*dy) < 4.0 → 判「卡住」
    也就是**用玩家标记的屏幕位移当"我走了多远"**。

    但 `frame_00024/31/43`（同一局、三次开图）离线读出的
    `player.center` 几乎恒等于 (1087,540)，而**暖棕房间框**却平移了 ~160px。
    两者不可能同时成立（同一张图上，世界若是固定的平移，玩家与房间必须同向同量移动）
    ⇒ 必然有一个在骗人。

本脚本用**相位相关**把"整幅地图内容到底移动了多少"量出来，再与
房间框位移、玩家标记位移对照，三选一定案：

    ① content ≈ room 位移 且 player ≈ 0
       ⇒ 视图**跟随玩家居中**（玩家被钉在固定屏幕位）⇒ ΔP 恒 0，
         `位移≈0` 是**误判**，必须换判据。
    ② content ≈ player 位移 且 room 也随之移动
       ⇒ 视图**世界固定** ⇒ ΔP 有效，`位移≈0` 是真卡住。
    ③ 三者都对不上 ⇒ 视图在**缩放**或**换房间**（rooms 返回的是不同房间），
       则 Delta P 判据同样不可用，需按"相对目标的方位/距离"导航。

用法：
    python tools/diag_map_scroll.py logs/_f10_frames/frame_00024.png logs/_f10_frames/frame_00031.png logs/_f10_frames/frame_00043.png
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

from core import capture  # noqa: E402
from core import hud      # noqa: E402

OUTDIR = os.path.join("logs", "diag_scroll")


def panel_of(img):
    x1, y1, x2, y2 = hud.MAP_PANEL
    return img[y1:y2, x1:x2]


def content_shift(a, b):
    """相位相关求 b 相对 a 的整体平移 (dx, dy)。正数 = 内容向右/下移动。"""
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    # 汉宁窗压边缘（地图面板外圈有渐隐边框，会污染相关峰）
    h, w = ga.shape
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    (dx, dy), resp = cv2.phaseCorrelate(ga * win, gb * win)
    return float(dx), float(dy), float(resp)


def shift_residual(a, b, dx, dy):
    """把 b 按 (dx,dy) **反向**平移回去后与 a 相减的平均绝对差。

    小 ⇒ 两帧是**同一张图的纯刚体平移**（缩放/换房间会留下大残差）。
    """
    M = np.float32([[1, 0, -dx], [0, 1, -dy]])
    h, w = a.shape[:2]
    bw = cv2.warpAffine(b, M, (w, h), flags=cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_REPLICATE)
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(bw, cv2.COLOR_BGR2GRAY).astype(np.float32)
    # 剔掉 16px 边框（平移后边缘是复制出来的假内容）
    ga, gb = ga[16:-16, 16:-16], gb[16:-16, 16:-16]
    return float(np.abs(ga - gb).mean())


def main():
    srcs = sys.argv[1:]
    if len(srcs) < 2:
        print("用法: python tools/diag_map_scroll.py <开图帧A> <开图帧B> [...]")
        return 1
    os.makedirs(OUTDIR, exist_ok=True)

    reader = hud.MapReader()
    recs = []
    for s in srcs:
        if not os.path.exists(s):
            print("!! 缺文件:", s)
            return 1
        img = capture.imread_true(s)
        d = reader.read(img)
        recs.append({
            "src": s, "img": img, "panel": panel_of(img),
            "player": (d["player"] or {}).get("center"),
            "rooms": [r["box"] for r in d["rooms"]],
            "chests": [c["center"] for c in d["chests"]],
        })
        print("载入 %-46s player=%-12s rooms=%d chests=%d"
              % (os.path.basename(s), recs[-1]["player"],
                 len(recs[-1]["rooms"]), len(recs[-1]["chests"])))

    print("\n" + "=" * 78)
    print("两两对照（B 相对 A）")
    print("=" * 78)
    for i in range(len(recs) - 1):
        a, b = recs[i], recs[i + 1]
        dx, dy, resp = content_shift(a["panel"], b["panel"])
        pl_a, pl_b = a["player"], b["player"]
        pl_d = (None if not (pl_a and pl_b)
                else (pl_b[0] - pl_a[0], pl_b[1] - pl_a[1]))
        # 房间：取两边都有且面积最大的那间做对照（未必是同一间，仅供看数量级）
        rm_d = None
        if a["rooms"] and b["rooms"]:
            ba, bb = a["rooms"][0], b["rooms"][0]
            rm_d = (bb[0] - ba[0], bb[1] - ba[1])

        print("\nA=%s\nB=%s" % (os.path.basename(a["src"]), os.path.basename(b["src"])))
        print("  内容整体平移(相位相关)  = (%+7.1f, %+7.1f)  resp=%.3f" % (dx, dy, resp))
        print("  玩家标记屏幕位移 ΔP     = %s" % (pl_d,))
        print("  房间框位移(首个) ΔRoom  = %s" % (rm_d,))
        if pl_d and rm_d:
            # 世界固定 ⇒ ΔRoom 应与 ΔP 同向同量；跟随居中 ⇒ ΔRoom ≈ -内容平移, ΔP ≈ 0
            print("  判读：|ΔP|=%.1f  |ΔRoom|=%.1f  |内容|=%.1f"
                  % (np.hypot(*pl_d), np.hypot(*rm_d), np.hypot(dx, dy)))
            if np.hypot(*pl_d) < 6.0 <= np.hypot(*rm_d):
                print("  ★★ 玩家标记**几乎不走**但房间框在走 ⇒ 视图**跟随玩家居中**"
                      " ⇒ 用 ΔP 判「走了多远」**恒失败**（`位移≈0` 是误判）")
            elif np.hypot(*pl_d) >= 6.0:
                print("  → 玩家标记确有位移 ⇒ 视图**不是**完全跟随居中；ΔP 有信息量")

        # ---- 强验证 ①：平移对齐后的残差（小 ⇒ 纯刚体平移，Δc 可信）----
        res_shift = shift_residual(a["panel"], b["panel"], dx, dy)
        res_raw = shift_residual(a["panel"], b["panel"], 0.0, 0.0)
        print("  ★ 残差：平移对齐后 %.2f  vs 不对齐 %.2f  （对齐后应显著更小）"
              % (res_shift, res_raw))

        # 存对照图：A 的红通道 + B 的绿通道 叠一起，位移一眼可见
        ga = cv2.cvtColor(a["panel"], cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(b["panel"], cv2.COLOR_BGR2GRAY)
        ov = np.zeros_like(a["panel"])
        ov[:, :, 2] = ga
        ov[:, :, 1] = gb
        name = "%s_vs_%s" % (os.path.splitext(os.path.basename(a["src"]))[0],
                             os.path.splitext(os.path.basename(b["src"]))[0])
        ok, buf = cv2.imencode(".png", ov)
        if ok:
            buf.tofile(os.path.join(OUTDIR, name + "_RG.png"))
        print("  已存叠图(红=A 绿=B，位移处会分色): logs/diag_scroll/%s_RG.png" % name)

    # ---- 强验证 ②：累积 vs 直测（不一致 ⇒ 视图有缩放/换图，累积会漂）----
    if len(recs) >= 3:
        print("\n" + "=" * 78)
        print("累积一致性（跨多帧）")
        print("=" * 78)
        acc = np.zeros(2)
        for i in range(len(recs) - 1):
            ddx, ddy, _ = content_shift(recs[i]["panel"], recs[i + 1]["panel"])
            acc += (ddx, ddy)
            sx, sy, sr = content_shift(recs[0]["panel"], recs[i + 1]["panel"])
            print("  0→%d 直测 (%+7.1f,%+7.1f) resp=%.3f ｜ 逐步累积 (%+7.1f,%+7.1f) ｜ 差 %5.1fpx"
                  % (i + 1, sx, sy, sr, acc[0], acc[1], np.hypot(sx - acc[0], sy - acc[1])))

    return 0


if __name__ == "__main__":
    sys.exit(main())
