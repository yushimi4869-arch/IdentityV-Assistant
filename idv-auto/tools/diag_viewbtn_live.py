# -*- coding: utf-8 -*-
"""Bug A 真机取证：「点全览」20 连败的多通道对照诊断（2026-10-20 晚班立项）。

━━ 已知的离线证据 ━━
· s33 全程 19 次「~呼鼠标 + tap (1656,975)」**画面零变化**（frame_00036 == frame_00037
  逐像素相同），且日志宣称的"myloc→fullview"是 view() 假阳（帧上一直是 myloc 缩小态）
  ⇒ **20 连败**（含 17:37:24 那次假"成功"）。
· 10-02 `probe_view_btn.py --cycle` 在**局内地图**上 tap 同一坐标**生效**（A/B 两态
  逐像素幂等复现）⇒ 坐标与触摸通道本身没问题，差异在**当时的鼠标呼出态**。
· 取证盲区：`IpcCapture` 抓游戏帧缓冲，**系统指针不进帧** ⇒ 不能靠"帧上找指针"
  判定 ~ 是否呼出；只能靠**帧差**（呼出/收起若引起游戏侧任何重绘，diff 会说话）。

━━ 本脚本回答的问题（每步落帧 + 分区 diff 到 logs/viewbtn_diag/）━━
  ① 基线帧（连抓 3 张，量噪声底）。
  ② key_tap("~") → 全屏 diff（~ 是否引起任何重绘）。
  ③ key_tap("~") 再翻回去 → 全屏 diff（toggle 对称性）。
  ④ tap(1656,975)（隐藏态对照）→ 全屏 diff + view()。
  ⑤ key_tap("~") → tap(1656,975)（呼出态，= 生产路径）→ 全屏 diff + view()。
  ⑥ 呼出态长按 tap（hold_ms=300）→ diff。
  ⑦ 呼出态先点地图空白 (960,540) 再 tap(1656,975)（probe docstring 提示的排查方向）→ diff。
  ⑧ 呼出态点**文字中心** (1656,1033)（热区备选）→ diff。

用法（**必须先在对局内的地图界面**，脚本不替你开关地图/进局）：
    python tools/diag_viewbtn_live.py            # 全矩阵
    python tools/diag_viewbtn_live.py --only 2,5 # 只跑指定步

判读：哪一步首次让帧差 > 噪声底且 view()/画面变化，哪一步就是**生效通道**；
全部无效 ⇒ tap 触摸注入在指针隐藏态被游戏 UI 层系统性忽略 ⇒ 转换输入后端
（如 minitouch / win32 鼠标事件）再测。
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

OUT = os.path.join(config.LOG_DIR, "viewbtn_diag")
FULLVIEW_BTN = (1656, 975)     # 图标中心（probe_view_btn 实测）
FULLVIEW_TEXT = (1656, 1033)   # 文字中心（备选热区）
MAP_BLANK = (960, 540)         # 地图空白处（先点一下再点按钮的对照）


def _diff(a, b, roi=None):
    """三档 diff：全屏 mean(0-255) / 按钮区(±60px) mean / 变化像素数(>12)。"""
    if a is None or b is None:
        return None
    af = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.int16)
    bf = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.int16)
    d = np.abs(af - bf)
    x, y = FULLVIEW_BTN
    btn = d[y - 60:y + 60, x - 60:x + 60]
    return dict(full=round(float(d.mean()), 3),
                btn=round(float(btn.mean()), 3),
                px=int((d > 12).sum()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=str, default="",
                    help="只跑指定步（逗号分隔，如 2,5）")
    ap.add_argument("--wait", type=float, default=1.2,
                    help="每步后等重绘秒数")
    args = ap.parse_args()
    only = {int(s) for s in args.only.split(",") if s.strip()} or None

    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    inp = None
    try:
        print("采集: %s %dx%d" % (type(cap).__name__, cap.width, cap.height))
        reader = hud.MapReader()
        os.makedirs(OUT, exist_ok=True)

        def grab(tag):
            img = cap.grab()
            if img is not None:
                cv2.imencode(".png", img)[1].tofile(
                    os.path.join(OUT, "%s.png" % tag))
            return img

        def report(tag, prev, cur):
            d = _diff(prev, cur)
            v = None
            try:
                v = reader.view(cur) if cur is not None else None
            except Exception as e:                            # noqa: BLE001
                print("  view() 异常: %s" % e)
            print("  [%s] diff=%s view=%s" % (tag, d, v))
            return d

        def run(step, tag, fn):
            if only and step not in only:
                return None
            print("== ①%d %s ==" % (step, tag))
            pre = grab("s%02d_pre" % step)
            fn()
            time.sleep(args.wait)
            post = grab("s%02d_post" % step)
            return report(tag, pre, post)

        from core import input as idv_input
        inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                                   transform=config.INPUT_TRANSFORM)

        # ① 基线：连抓 3 张量噪声底（IpcCapture 同帧重采可能 0 差，属预期）
        base = [grab("s01_base%d" % i) for i in range(3)]
        print("== ① 基线噪声 ==")
        for i in range(1, 3):
            print("  base%d vs base0 diff=%s" % (i, _diff(base[0], base[i])))
        last = base[-1]

        results = {}
        # ② ~ 呼出（toggle 第 1 击）
        results[2] = run(2, "~ 第1击", lambda: inp.key_tap("~"))
        last = grab("s02_last")
        # ③ ~ 再翻回（toggle 第 2 击）
        results[3] = run(3, "~ 第2击(翻回)", lambda: inp.key_tap("~"))
        last = grab("s03_last")
        # ④ 隐藏态 tap 图标（对照：预期无效）
        results[4] = run(4, "tap 图标(隐藏态)", lambda: inp.tap(*FULLVIEW_BTN))
        last = grab("s04_last")
        # ⑤ 呼出态 tap 图标（= 生产路径）
        results[5] = run(5, "~+tap 图标(生产路径)",
                         lambda: (inp.key_tap("~"), inp.tap(*FULLVIEW_BTN)))
        last = grab("s05_last")
        # ⑥ 呼出态长按
        results[6] = run(6, "~+长按图标300ms",
                         lambda: (inp.key_tap("~"), inp.tap(*FULLVIEW_BTN,
                                                            hold_ms=300)))
        last = grab("s06_last")
        # ⑦ 先点地图空白再点按钮
        results[7] = run(7, "~+先点空白+tap 图标",
                         lambda: (inp.key_tap("~"), inp.tap(*MAP_BLANK),
                                  time.sleep(0.6), inp.tap(*FULLVIEW_BTN)))
        last = grab("s07_last")
        # ⑧ 点文字中心（备选热区）
        results[8] = run(8, "~+tap 文字中心",
                         lambda: (inp.key_tap("~"), inp.tap(*FULLVIEW_TEXT)))
        last = grab("s08_last")

        print()
        print("=== 汇总（full=全屏均差 / btn=按钮区均差 / px=变化像素数）===")
        for step, d in results.items():
            print("  ①%d %s" % (step, d))
        print()
        print("判读：任何一步 btn/full 显著 > 基线噪声 ⇒ 该通道有效；")
        print("      全部 ≈ 基线 ⇒ 触摸注入在指针隐藏态被系统性吞掉 ⇒ 换输入后端再测。")
        print("帧与数据已落 %s" % OUT)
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
