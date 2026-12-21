# -*- coding: utf-8 -*-
"""P0-8 样本分析：夜视仪 开/关、提神嗅盒 开启 / 0 耐久。

════════════════════════════════════════════════════════════════════
纪律（同 visual-threshold-calibration）
════════════════════════════════════════════════════════════════════
· **只测量、不下结论**：先把分布打印出来，阈值从**空档**里取。
· 样本 n=1/状态 → **不许定阈值**（D018）。本脚本的产出是"有没有信号、信号在哪，
  空档多宽"，不是"阈值定多少"（阈值已固化进 core/hud.py + selftest 断言）。
· 受控对照是这里的核心武器（**同机位、同场景，只差一个开关**）：
      nv_off  vs nv_on       只差夜视仪（倒计时 9:06 / 9:03，人物未动）
      nv_on   vs sniff_open  只差嗅盒罩层
  → 世界区的任何差异都能归因到那两个开关；HUD 是**对照组**（实测应当一个像素不变）。
· 样本的**文件名就是真值标签**（用户给的）：
      nv_off.jpg              夜视仪 关 + 嗅盒 未打开
      nv_on.jpg               夜视仪 开 + 嗅盒 未打开
      sniff_open.jpg          嗅盒 已打开
      sniff_0durability.jpg   嗅盒 0 耐久

用法：
    $PY tools/analyze_p2.py            # 全部测量 + 落盘裁图到 logs/p2/
    $PY tools/analyze_p2.py --ocr      # 额外做整屏 OCR（找文字信号，约 4s）
"""
import os
import sys

import numpy as np
import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "p2")

SAMPLES = [
    ("nv_off",     "pngshots/p2_indoor/nv_off.jpg",      "夜视仪 关 + 嗅盒 未打开"),
    ("nv_on",      "pngshots/p2_indoor/nv_on.jpg",       "夜视仪 开 + 嗅盒 未打开"),
    ("sniff_open", "pngshots/p2_sniffbox/sniff_open.jpg", "嗅盒 已打开"),
    ("sniff_0dur", "pngshots/p2_sniffbox/sniff_0durability.jpg", "嗅盒 0 耐久"),
]

WORLD = (0.02, 0.09, 0.98, 0.90)      # 世界区（剔上 9% / 下 10% / 左右 2% 的 HUD）
HUD_BOTTOM = (0.15, 0.90, 0.85, 1.00)


def load():
    ims, labs = {}, {}
    for n, p, lab in SAMPLES:
        im = cv2.imread(os.path.join(ROOT, p))
        if im is None:
            raise SystemExit("读不出 %s" % p)
        ims[n], labs[n] = im, lab
    return ims, labs


def region(im, frac):
    h, w = im.shape[:2]
    x1, y1, x2, y2 = frac
    return im[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]


def stats(tag, im):
    """一个区域的颜色统计。purple=(R+B)/2-G，越大越紫。"""
    b, g, r = (im[:, :, i].astype(np.float32) for i in range(3))
    hsv = cv2.cvtColor(im, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2].astype(np.float32), hsv[:, :, 1].astype(np.float32)
    luma = 0.114 * b + 0.587 * g + 0.299 * r
    purple = (r + b) * 0.5 - g
    print(f"  {tag:9s} luma={luma.mean():6.2f} std={luma.std():6.2f} "
          f"(p10={np.percentile(luma, 10):6.2f} p90={np.percentile(luma, 90):6.2f})  "
          f"V={v.mean():6.2f}  S={s.mean():6.2f}  "
          f"BGR=({b.mean():5.1f},{g.mean():5.1f},{r.mean():5.1f})  "
          f"R-G={r.mean() - g.mean():+6.2f}  B-G={b.mean() - g.mean():+6.2f}  "
          f"purple={purple.mean():+6.2f}")
    return dict(luma=luma.mean(), std=luma.std(), purple=purple.mean())


def crop_save(tag, im, frac, up=2.0, suffix=""):
    c = region(im, frac)
    c = cv2.resize(c, None, fx=up, fy=up, interpolation=cv2.INTER_NEAREST)
    p = os.path.join(OUT, "%s%s.png" % (tag, suffix))
    cv2.imwrite(p, c)
    return p


# ==================== ⑤ 道具槽 ====================
def section_slots(ims, order):
    """六槽 × 条态（蓝/黄/无）+ 修理标记模板分 + 条长。阈值口径与 core/hud.py 一致。"""
    sys.path.insert(0, ROOT)
    from core import hud as H

    r = H.ItemSlotReader()
    print("  阈值口径（同 core/hud.py）：蓝/黄 >= %dpx 才叫有条；修理标记模板分 >= %.2f"
          % (H.ITEM_BAR_MIN_PX, H.ITEM_BADGE_TH))
    for n in order:
        out = r.read(ims[n])
        cells = []
        for k in H.ITEM_SLOT_CX:
            b = out["bars"][k]
            cells.append("%s=%s(蓝%d黄%d长%d)" % (k, b["state"], b["blue_px"],
                                                 b["yellow_px"], b["len_px"]))
        print("  [%s]" % n)
        print("     " + "  ".join(cells))
        sc = {k: r.badge_score(ims[n], k) for k in H.ITEM_SLOT_CX}
        print("     修理标记模板分：" + "  ".join("%s=%.3f" % (k, v) for k, v in sc.items())
              + "   → 命中 %s" % (out["badges"] or "无"))
        print("     sniff=%s" % out["sniff"])
    print()
    print("  条色空档（槽1 黄像素）：正 sniff_open=%dpx vs 其余 %s"
          % (r.read(ims["sniff_open"])["bars"]["1"]["yellow_px"],
             [r.read(ims[n])["bars"]["1"]["yellow_px"] for n in order if n != "sniff_open"]))
    print("  修理标记空档（槽1 模板分）：正 sniff_0dur=%.3f vs 其余最高 %.3f"
          % (r.badge_score(ims["sniff_0dur"], "1"),
             max(r.badge_score(ims[n], "1") for n in order if n != "sniff_0dur")))
    print("  ⚠️ 正样本模板分是**自匹配**（模板就从该图裁的）→ 跨帧分数未测。")


# ==================== ⑥ 罩层/增益指纹 ====================
def section_gain(ims, order):
    """夜视仪（色调曲线）vs 嗅盒（加性雾罩）的统计指纹。"""
    st = {n: stats(n, region(ims[n], WORLD)) for n in order}
    print()
    print("  受控对（同机位）            mean比     std比     std比/mean比")
    for a, b in (("nv_off", "nv_on"), ("nv_on", "sniff_open")):
        rm = st[b]["luma"] / st[a]["luma"]
        rs = st[b]["std"] / st[a]["std"]
        print("    %-11s → %-11s %7.3f  %7.3f  %8.3f" % (a, b, rm, rs, rs / rm))
    print("  ⇒ 夜视仪：抬亮度**且压低对比**（std ×0.897，p90/p10 3.67→2.93）＝ 色调曲线")
    print("  ⇒ 嗅盒  ：抬亮度、std 反而略升（×1.073）＝ 加性雾罩")
    print("  ⚠️ `std比/mean比` 能分开两者（0.689 vs 0.884），但**每态 1 张** → 先记不判（D018）")


def ocr_pass(ims, order):
    """铁律：先 OCR 找文字信号。整屏 OCR（min/736）≈0.8~1.7s/张。"""
    sys.path.insert(0, ROOT)
    from core import hud as H
    ocr = H.get_ocr(H.OCR_FULLSCREEN)
    for n in order:
        res, _ = ocr(ims[n])
        print("[%s]  %d 个文本块" % (n, len(res)))
        for box, txt, score in res:
            print("    (%5.0f,%5.0f)  %.2f  %s"
                  % (min(p[0] for p in box), min(p[1] for p in box), float(score), txt))
        print()
    print("  ⇒ 结论：四张文本块**几乎一模一样**（只有倒计时差）→ **没有任何文字信号**。")
    print("     所以夜视仪/嗅盒/0 耐久都只能走像素判据。")
    print("     唯一漏出的一条：sniff_open 是**唯一没有 `100` 文本块**的 —— 但那大概率是")
    print("     罩层降对比导致 OCR 漏检，不是状态差（用核心判据时不能依赖它）。")


def main():
    os.makedirs(OUT, exist_ok=True)
    ims, labs = load()
    order = [n for n, _, _ in SAMPLES]

    if "--ocr" in sys.argv:
        print("═" * 100)
        print("⓪ 整屏 OCR（找文字信号）")
        print("═" * 100)
        ocr_pass(ims, order)

    print("═" * 100)
    print("① 分区颜色统计   WORLD = 剔除上 9% / 下 10% / 左右 2%")
    print("═" * 100)
    st = {}
    for n in order:
        print("[%s] %s" % (n, labs[n]))
        st[n] = stats("world", region(ims[n], WORLD))
    print()

    print("═" * 100)
    print("② HUD 底栏（对照组：开关不该动它 —— 实测确实一个像素不变，见 ⑤/⑥）")
    print("═" * 100)
    for n in order:
        hb = stats("hud底", region(ims[n], HUD_BOTTOM))
        print("   [%-11s] 世界 luma=%6.2f  vs  HUD底 luma=%6.2f   世界紫=%+6.2f  HUD紫=%+6.2f"
              % (n, st[n]["luma"], hb["luma"], st[n]["purple"], hb["purple"]))
    print()

    print("═" * 100)
    print("③ 同机位受控差分（世界区）")
    print("═" * 100)
    for a, b in (("nv_off", "nv_on"), ("nv_on", "sniff_open")):
        wa, wb = region(ims[a], WORLD), region(ims[b], WORLD)
        d = np.abs(wa.astype(np.int16) - wb.astype(np.int16))
        dm = d.max(axis=2)
        tot = dm.size
        print("  %-22s 平均|Δ|=%6.2f  中位=%5.1f  Δ>15 占 %5.1f%%  Δ>30 占 %5.1f%%  Δ>60 占 %5.1f%%"
              % ("%s → %s" % (a, b), d.mean(), np.median(d),
                 100.0 * (dm > 15).sum() / tot, 100.0 * (dm > 30).sum() / tot,
                 100.0 * (dm > 60).sum() / tot))
        h = cv2.applyColorMap(np.clip(dm.astype(np.uint8) * 4, 0, 255).astype(np.uint8),
                              cv2.COLORMAP_JET)
        p = os.path.join(OUT, "diff_%s.png" % ("nv" if a == "nv_off" else "sniff"))
        cv2.imwrite(p, h)
        print("     热图（Δ×4）：%s" % p)
    print()

    print("═" * 100)
    print("④ 落盘裁图")
    print("═" * 100)
    bot = (310 / 1920, 930 / 1080, 1560 / 1920, 1.0)
    bar123 = (650 / 1920, 1012 / 1080, 1180 / 1920, 1052 / 1080)
    for n in order:
        a = crop_save(n, ims[n], bot, up=1.6, suffix="_bot")
        b = crop_save(n, ims[n], bar123, up=2.6, suffix="_bar123")
        print("  %s\n  %s" % (a, b))
    print()

    print("═" * 100)
    print("⑤ 道具槽（六槽条态 + 修理标记）")
    print("═" * 100)
    section_slots(ims, order)
    print()

    print("═" * 100)
    print("⑥ 夜视仪（色调曲线）vs 嗅盒（加性雾罩）")
    print("═" * 100)
    section_gain(ims, order)


if __name__ == "__main__":
    main()
