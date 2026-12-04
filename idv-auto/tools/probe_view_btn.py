# -*- coding: utf-8 -*-
"""验证「全览 / 我的位置」两个视图按钮：**到底点哪里才生效**。

背景（2026-10-02 D 班）：
  `config.MAP_UI["fullview"]`（当时 =(1656,1034)）接进室内路线后，真机连点 3 次
  **视图没有任何变化**（`logs/run_viewfix3.log:254-260`）。

✅ **结论（2026-10-02 本班真机双向实测，已回写 config）**：
  · 两个按钮的**有效热区都是「图标」**，文字中心点不动；
  · `MAP_UI["fullview"]`    : (1656,1034) → **(1656,975)**（图标中心）
  · `MAP_UI["my_location"]` : (1819,1034) → **(1820,980)**（图标中心）
  · `NAV["mypos_icon"]`     : (1819,1035) → **(1820,980)**（同源）
  证据：`--cycle 2` 两图标交替点，帧呈**逐像素幂等**的 A/B 二态
       （点全览→A、点我的位置→B，各自 2 次完全一致），互不串扰。

⚠️ **但顺带发现 `MapReader.view()` 判据有缺陷（未修，已记账 `hud.MAP_PLAYER_BANDS`）**：
   点「我的位置」得到的 B 态，`view()` 仍报 **fullview**。
   原因：面积带实际判的是**地图缩放**，不是视图模式（B 态盘 area=87 而历史 myloc 是 507）。
   本脚本最后的 `view()` 读数因此**不能单独作为切换成功与否的判据** ——
   必须配合**逐像素 diff**（看帧有没有变）。

本工具要回答的唯一问题：**热区在图标上还是在文字上？**
  · 项目内已有同类先例（`config.MAP_UI` 注释）：「导航至出口」**点图标，不点文字**
    —— `nav_to_exit=(1820,163)` 是文字中心、`nav_to_exit_btn=(1820,222)` 才是可点的图标。
  · 实测本机这两个按钮的几何（真机帧 `logs/_viewfix3_frames/frame_00043.png`）：
        全览    ：图标 y950-1001(中心 975)、文字 y1019-1048(中心 1033)，x 中心 ≈1656
        我的位置：图标 y950-1011(中心 980)、文字 y1020-1049(中心 1034)，x 中心 ≈1820
    而 config 里两个坐标都落在**文字**上。

用法（**必须先在地图界面**，脚本不会替你开关地图）：
    python tools/probe_view_btn.py              # 只读：报当前视图 + 按钮几何
    python tools/probe_view_btn.py --tap        # 真点：图标/文字各试一次，报视图变化
    python tools/probe_view_btn.py --cycle 2    # 双向：两图标交替点，各自统计有效切换

⚠️ `--tap` / `--cycle` 会**真的点按钮**（纯 UI 操作，不产生任何游戏内行为）。
   每步前后各存一帧到 `logs/viewbtn_probe/`，便于事后肉眼复核。

为什么需要 `--cycle`：
  `--tap` 在第一处生效就 return，**「我的位置」图标从没被实测点过**（2026-10-02）。
  而初始视图未知 ⇒ 单点一次"没变化"无法区分「点错地方」与「本来就在这个视图」。
  交替连点则必然产生至少一次真实切换，能同时定位**两个**按钮的热区。
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2
import numpy as np

import config
from core import capture, hud

OUT = os.path.join(config.LOG_DIR, "viewbtn_probe")

# 实测几何（见模块 docstring）。改这里之前先重跑一次量测。
GEOM = {
    "全览": dict(x=(1620, 1694), icon_y=(950, 1001), text_y=(1019, 1048)),
    "我的位置": dict(x=(1756, 1881), icon_y=(950, 1011), text_y=(1020, 1049)),
}


def _load(path):
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def measure(img):
    """量当前帧上两个按钮的图标/文字几何，返回 {名字: (图标中心, 文字中心)}。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    out = {}
    for name, g in GEOM.items():
        x0, x1 = g["x"]
        sub = gray[940:1070, x0:x1]
        if sub.size == 0:
            out[name] = (None, None)
            continue
        m = sub > (sub.mean() + 14)
        res = []
        for key in ("icon_y", "text_y"):
            y0, y1 = g[key]
            seg = m[y0 - 940:y1 - 940 + 1, :]
            cs = np.where(seg.sum(axis=0) > 0)[0]
            rs = np.where(seg.sum(axis=1) > 0)[0]
            if len(cs) == 0 or len(rs) == 0:
                res.append(None)
                continue
            res.append((x0 + int((cs.min() + cs.max()) / 2),
                        y0 + int((rs.min() + rs.max()) / 2)))
        out[name] = tuple(res)
    return out


def view_of(reader, img):
    if img is None:
        return None
    try:
        return reader.view(img)
    except Exception as e:                                    # noqa: BLE001
        print("  view() 异常:", e)
        return None


def shot(cap, tag):
    cap.grab()
    # ⚠️ `IpcCapture` **没有 `frame` 属性**；`grab()` 的返回值就是图像（本班踩过）。
    img = cap.grab()
    if img is not None:
        os.makedirs(OUT, exist_ok=True)
        p = os.path.join(OUT, "%s.png" % tag)
        cv2.imencode(".png", img)[1].tofile(p)
        print("  已存帧 %s" % p)
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tap", action="store_true",
                    help="真的点按钮（默认只读，不发任何输入）")
    ap.add_argument("--cycle", type=int, default=0, metavar="N",
                    help="双向验证：两个图标交替点 N 轮（一轮＝全览图标+我的位置图标）")
    ap.add_argument("--wait", type=float, default=0.9,
                    help="每次点击后等待重绘的秒数（默认 0.9）")
    args = ap.parse_args()

    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    inp = None
    try:
        print("采集: %s %dx%d" % (type(cap).__name__, cap.width, cap.height))
        reader = hud.MapReader()
        img = shot(cap, "00_initial")
        if img is None:
            print("!! 取不到帧，退出")
            return 1
        v0 = view_of(reader, img)
        print("初始 view = %s" % v0)
        geo = measure(img)
        for name, (icon, text) in geo.items():
            print("  %-6s 图标中心=%s  文字中心=%s" % (name, icon, text))
        print("  config: fullview=%s  my_location=%s"
              % (config.MAP_UI.get("fullview"), config.MAP_UI.get("my_location")))

        if not (args.tap or args.cycle):
            print()
            print("（只读模式：未发任何输入。加 --tap 或 --cycle 才真点。）")
            return 0

        from core import input as idv_input
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)

        # 两个"图标中心"候选。--cycle 就用它们交替点。
        icon_full = geo["全览"][0] or config.MAP_UI["fullview"]
        icon_my = geo["我的位置"][0] or config.MAP_UI["my_location"]

        if args.cycle:
            print()
            print("=== 双向验证：两图标交替点 %d 轮 ===" % args.cycle)
            print("    全览图标=%s   我的位置图标=%s" % (icon_full, icon_my))
            stat = {"全览图标": [0, 0], "我的位置图标": [0, 0]}   # [切换成功, 总尝试]
            cur = v0
            n = 0
            for r in range(args.cycle):
                for tag, pt in (("全览图标", icon_full), ("我的位置图标", icon_my)):
                    n += 1
                    print("[轮%d] 点「%s」%s" % (r + 1, tag, pt))
                    inp.tap(int(pt[0]), int(pt[1]))
                    time.sleep(args.wait)
                    img = shot(cap, "cyc_%02d_%s" % (n, tag))
                    v = view_of(reader, img)
                    changed = (v is not None and v != cur)
                    stat[tag][1] += 1
                    if changed:
                        stat[tag][0] += 1
                    print("      → view=%-8s %s" % (v, "★切换成功" if changed else "（未变）"))
                    if v is not None:
                        cur = v
            print()
            print("=== 统计（“切换成功”＝视图读数相对前一拍发生变化）===")
            for tag, (ok, tot) in stat.items():
                print("  %-10s %d/%d" % (tag, ok, tot))
            print()
            print("判读：交替点必然产生真实切换 ⇒ 命中率高的那个是**有效热区**。")
            print("      若某图标 0/N 全不切换，说明它不在热区上（应改用另一个候选）。")
            return 0

        print()
        print("=== 依次试「全览」的两个候选热区（人机抖动照常，与生产路径一致）===")
        for tag, pt in (("icon", icon_full), ("text", geo["全览"][1] or config.MAP_UI["fullview"])):
            print("[%s] 点 %s" % (tag, pt))
            inp.tap(int(pt[0]), int(pt[1]))
            time.sleep(args.wait)
            img = shot(cap, "tap_fullview_%s" % tag)
            v = view_of(reader, img)
            print("      → view=%s   %s" % (v, "★变了！" if v != v0 else "（没变）"))
            if v != v0:
                print("      ★ 结论：热区在「%s」" % tag)
                return 0
        print()
        print("!! 两个候选点都没让视图变化。下一步排查方向：")
        print("   · 地图是否被弹窗/提示遮挡（看 logs/viewbtn_probe/*.png）")
        print("   · 是否需要先点一下地图内部再点按钮")
        print("   · 按钮是否处于禁用态（图标是否比另一侧更暗）")
        print("   · 用 --cycle 2 双向再测（单点无法区分“点错”与“本就在该视图”）")
        return 2
    finally:
        try:
            if inp is not None:
                inp.close()
        except Exception:                                     # noqa: BLE001
            pass
        cap.close()


if __name__ == "__main__":
    sys.exit(main())
