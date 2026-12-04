# -*- coding: utf-8 -*-
"""真机复测：**开图 → 点「全览」→ 读数** 这条链路，修好的坐标是否真的生效。

════════════════════════════════════════════════════════════════
本脚本要回答的**唯一**问题（2026-10-02 D 班修复上线后的验收）
════════════════════════════════════════════════════════════════
`config.MAP_UI["fullview"]` 已从**文字中心** (1656,1034) 改为**图标中心** (1656,975)
（上轮 `probe_view_btn.py --cycle 2` 真机双向实测确认，A/B 二态逐像素幂等）。

那个改动解决了「**按钮点不动**」。但上线前本班又发现第二个问题：

  ⚠️ `hud.MapReader.view()` 的**面积带判的是「地图缩放」，不是「视图模式」**
     —— 点「我的位置」得到的 B 态盘 area=87，落进 `fullview` 带 ⇒ **假阳报 fullview**。

而 `core/indoor_route.py::tick` 的切视图逻辑是：

      if self.expect_view and _view is not None and _view != self.expect_view:
          ... 点「全览」...

  ⇒ **若开图首拍 `view()` 假阳报 `fullview`，它根本不会点按钮**，
    于是沿用 myloc 读数喂全览口径的路点 ⇒ 走位乱，**且不报错**。

所以本次复测的验收标准**不是**"点了能切"，而是：

  ★ **开图后（默认「我的位置」）首拍 `view()` 到底报什么？**
      报 `myloc`  ⇒ 修复会正常触发点击 ✅（D 班修复有效）
      报 `fullview` ⇒ 假阳，修复**被跳过** ❌（必须改判据，坐标改了也白改）

════════════════════════════════════════════════════════════════
怎么判读（脚本会自动打这三行，但你要看懂它们）
════════════════════════════════════════════════════════════════
`view()` 是**单帧单判据**，可能假阳 ⇒ 每一步都同时算**与上一帧的逐像素差**：

   · `diff≈0` 且 `view` 不变  ⇒ 点击**没生效**（或本来就在该视图）
   · `diff>>0` 且 `view` 变了  ⇒ 点击生效 + 判据也认出来了（**最理想**）
   · `diff>>0` 但 `view` 没变  ⇒ **点击生效了，但判据没认出来**（= 本班发现的缺陷）

用法（**必须先手动进对局 + 进楼 + 按 G 开地图**，脚本不会替你走路/开图）：

    python tools/probe_viewfix4.py            # 只读：报当前 view + 帧指纹
    python tools/probe_viewfix4.py --tap      # 真点：全览图标 → 我的位置图标 → 全览图标

⚠️ `--tap` 只点**地图上的视图按钮**（纯 UI、不产生任何游戏内行为）。
   每步存帧到 `logs/viewfix4/`，可事后肉眼复核。
"""
import argparse
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

import config
from core import capture, hud

OUT = os.path.join(config.LOG_DIR, "viewfix4")

# 面板内区域（排除 HUD / 按钮区，避免把动态元素算进 diff）
DIFF_ROI = hud.MAP_PANEL


def load(path):
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def fingerprint(img):
    """帧指纹：整帧 + 地图面板区的 md5（用于确认"帧真的变了"）。"""
    full = hashlib.md5(img.tobytes()).hexdigest()[:12]
    x1, y1, x2, y2 = DIFF_ROI
    panel = img[y1:y2, x1:x2]
    return full, hashlib.md5(panel.tobytes()).hexdigest()[:12]


def panel_diff(a, b):
    """地图面板区的变化量：返回 (**变化像素数**, 平均绝对差)。

    ⚠️ **别只用平均差当"画面变没变"的判据**（本班踩过）：面板区 1050×940=98.7 万像素，
       而「全览 ⇄ 我的位置」的差异只集中在玩家盘附近几百到两万像素
       ⇒ 平均差只有 **0.37**（阈值定 1.0 就会把真实切换误报成"画面没变"）。
       用**变化像素数**（`|Δ| > 10` 的个数）才敏感：实测真实切换有 1.8 万+ 像素。
    """
    if a is None or b is None:
        return None, None
    x1, y1, x2, y2 = DIFF_ROI
    d = np.abs(a[y1:y2, x1:x2].astype(np.int16) - b[y1:y2, x1:x2].astype(np.int16))
    return int((d.max(axis=2) > 10).sum()), float(d.mean())


# 「画面真的变了」的像素数阈值。实测真实切换 ≥1.8 万，噪声（HUD 淡入淡出）≤ 数百。
CHANGED_PX = 2000


def view_of(reader, img):
    if img is None:
        return None
    try:
        return reader.view(img)
    except Exception as e:                                      # noqa: BLE001
        print("      view() 异常: %s" % e)
        return None


def report_gold(reader, img):
    """把 `view()` 的中间量摊开 —— 只有候选盘的面积/短边才能真正判读。"""
    try:
        blobs = reader._gold_blobs(img)
    except Exception as e:                                      # noqa: BLE001
        print("      (_gold_blobs 异常: %s)" % e)
        return
    for rec in blobs:
        bands = [n for n, b in hud.MAP_PLAYER_BANDS.items()
                 if reader._in_band(rec, b)]
        if not bands:
            continue
        print("      候选 area=%-5d short=%-3d long=%-3d center=(%d,%d) → 落带 %s"
              % (rec["area"], rec["short"], rec["long"],
                 rec["center"][0], rec["center"][1], bands))


def shot(cap, tag):
    cap.grab()                       # ⚠️ 丢一帧，等 IPC 缓冲刷新（首帧可能是旧的）
    img = cap.grab()
    if img is not None:
        os.makedirs(OUT, exist_ok=True)
        cv2.imencode(".png", img)[1].tofile(os.path.join(OUT, "%s.png" % tag))
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tap", action="store_true",
                    help="真点视图按钮（默认只读）")
    ap.add_argument("--wait", type=float, default=0.9,
                    help="点击后等重绘的秒数（默认 0.9）")
    args = ap.parse_args()

    expect = config.INDOOR_ROUTE.get("expect_view")
    btn_full = tuple(config.MAP_UI["fullview"])
    btn_my = tuple(config.MAP_UI["my_location"])

    print("=" * 64)
    print("室内路线·视图切换 真机复测")
    print("  期望口径 expect_view = %s" % expect)
    print("  全览   按钮 = %s   ← 已从文字中心 (1656,1034) 改为图标中心" % (btn_full,))
    print("  我的位置按钮 = %s   ← 已从文字中心 (1819,1034) 改为图标中心" % (btn_my,))
    print("=" * 64)

    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    inp = None
    try:
        reader = hud.MapReader()
        img0 = shot(cap, "01_initial")
        if img0 is None:
            print("!! 取不到帧 —— 检查 MuMu 实例 %s 是否在跑" % config.EMU_INSTANCE)
            return 1
        fp0 = fingerprint(img0)
        v0 = view_of(reader, img0)
        print()
        print("【步骤 1】开图后首拍")
        print("      view() = %s" % v0)
        print("      帧指纹 full=%s panel=%s" % fp0)
        report_gold(reader, img0)

        # ★★★ 本脚本的核心判读 ★★★
        print()
        print("  ┌─ 验收判读（D 班修复能否生效）")
        if v0 is None:
            print("  │ view()=None ⇒ 判据判不出。indoor_route 不会触发切视图"
                  "（它要求 `_view is not None`）")
            print("  │ ⇒ ⚠️ 修复**不生效**：会沿用 myloc 读数走全览口径路点")
        elif v0 == expect:
            print("  │ view()=%s == expect_view ⇒ indoor_route **不会点击**" % v0)
            if v0 == "fullview":
                print("  │ ⇒ ⚠️ **可能是假阳**（开图默认「我的位置」）—— "
                      "需看下面 --tap 的 diff 交叉验证")
            else:
                print("  │ ⇒ ✅ 正常（口径本来就对）")
        else:
            print("  │ view()=%s != %s ⇒ indoor_route **会点「全览」%s** ⇒ ✅ 修复会触发"
                  % (v0, expect, btn_full))
        print("  └─")

        if not args.tap:
            print()
            print("（只读模式：未发任何输入。）")
            return 0

        from core import input as idv_input
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)

        prev_img, prev_v = img0, v0
        print()
        print("=" * 64)
        print("依次点**修好的两个坐标**，每步同时给 view() 读数与逐像素 diff")
        print("=" * 64)
        for n, (tag, pt, who) in enumerate(
                [("02_tap_fullview", btn_full, "全览"),
                 ("03_tap_mylocation", btn_my, "我的位置"),
                 ("04_tap_fullview_again", btn_full, "全览")], 1):
            print()
            print("【步骤 %d】点「%s」图标 %s" % (n + 1, who, pt))
            inp.tap(int(pt[0]), int(pt[1]))
            time.sleep(args.wait)
            img = shot(cap, tag)
            if img is None:
                print("      !! 取帧失败")
                continue
            v = view_of(reader, img)
            npx, d = panel_diff(prev_img, img)
            fp = fingerprint(img)
            print("      view() = %-9s (上一拍 %s)" % (v, prev_v))
            print("      面板区变化 = %s px（平均差 %.2f）"
                  % ("n/a" if npx is None else "{:,}".format(npx),
                     -1.0 if d is None else d))
            print("      帧指纹 full=%s panel=%s" % fp)
            report_gold(reader, img)

            changed = npx is not None and npx > CHANGED_PX
            if not changed:
                print("      ⇒ 画面**没变**（本来就在「%s」，或点击无效）" % who)
            elif v != prev_v:
                print("      ⇒ ✅ 画面变了 **且 view() 认出来了** → %s" % v)
            else:
                print("      ⇒ ⚠️ 画面变了（%s px）**但 view() 没认出来**"
                      "（仍报 %s）＝ **判据缺陷复现**" % ("{:,}".format(npx), v))
            prev_img, prev_v = img, v

        print()
        print("=" * 64)
        print("复测结论请回填 `docs/context/HANDOFF.md`；"
              "若见「判据缺陷复现」，说明要动 `hud.MapReader.view()`（本班未改）。")
        print("=" * 64)
        return 0
    finally:
        try:
            if inp is not None:
                inp.close()
        except Exception:                                     # noqa: BLE001
            pass
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
