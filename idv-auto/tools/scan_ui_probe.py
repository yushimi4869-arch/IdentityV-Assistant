# -*- coding: utf-8 -*-
"""真机 Q 扫描的**正确判据**：判「扫描 UI 有没有出现」，而不是判「名字像不像箱子」。

════════════════════════════════════════════════════════════════════
为什么推翻离线方案（2026-10-01 真机实测，证据见 `logs/scan/result_probe/`）
════════════════════════════════════════════════════════════════════
离线我们把 Q 扫描当成"另一种找箱子的手段"，于是拿**已知容器名单**做白名单匹配。
真机第一次跑（`tools/scan_probe.py`，38 次 Q）立刻暴露方向错了：

  读到的是 `['旧衣架' ×6, '总价值：' ×1]` —— **一个真实物件名**，
  而 `ITEM_WORDS` 里没有"衣架"、`ITEM_CHARS` 里没有"架" ⇒ 判"未命中"；
  同时底部 HUD 的「总价值：」命中**否决词**"价值" ⇒ 判"否决"。
  **两条都反了**：扫描明明成功了（画面肉眼可见「旧衣架 1200」）。

受控对照实验（`tools/scan_result_probe.py`，A 组不按键 / B 组按一次 Q）：

  | | 世界区 (y<820) | 底部带 (y 820~900) |
  |---|---|---|
  | **A 不按键** | 空 | 空 |
  | **B 按 Q 后** | `旧衣架`、`1200` | `总价值：`、`1200` |

  · **两个区域都只在按 Q 之后出现** ⇒ 「总价值：N」**不是常驻 HUD**，
    它是**扫描结果读数**（本次扫到的东西值多少）⇒ **它是正面信号，不是干扰源**。
  · 不按键连采 **45s 一次都没读到** ⇒ 扫描提示**有存活期、会自行消失**，
    不是按一次就永久留着。
  · 逐帧差分（`tools/scan_ui_diff.py`）：按 Q 后 ~0.2s 内出现全屏变化
    （27% 像素，含扫描滤镜），~0.6s 后稳定为**局部变化约 1.2%**（标签本体），
    **至少持续 3s**。

⇒ **正确判据 = 「有没有扫描 UI」**，三个正面锚（任一即可）：
    ① 世界区出现**白蓝名称标签**（颜色 + 形状，不看内容）
    ② 底部出现「**总价值**」这四个字（OCR 只认这 4 字）
    ③ 世界区出现**发光描边环**（物件轮廓高亮）

  ⚠️ **不要再做"物件名词表"**：物件全集远超容器名单
     （wiki 63 个辞章/道具/地图组件条目里，旧词表覆盖不到 **55 个**）。
     名字**照单全收**（`ctx` 日志用），只做**黑名单**排除明显非物件的 UI 词。

用法：
    python tools/scan_ui_probe.py --sec 30          # 30 秒，每 1.05s 打一次 Q
    python tools/scan_ui_probe.py --sec 30 --no-neg # 关掉黑名单，看原始读出
    python tools/scan_ui_probe.py --sec 20 --never  # ★ 全程不按 Q（假阳对照）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2          # noqa: E402
import numpy as np  # noqa: E402

import config                                # noqa: E402
from core import capture, hud                # noqa: E402
from core import input as idv_input          # noqa: E402
from scan_guard import require_in_raid       # noqa: E402

OUT = os.path.join(config.LOG_DIR, "scan")

# ── ROI（真机实测）──────────────────────────────────────────────────
WORLD = (300, 150, 1700, 820)          # 世界区；下界 820 把底部 HUD 切出去
HUD = (0, 800, 1920, 900)              # 底部「总价值」带
HUD_KEYS = ("总价值",)                  # ★ 只认这四个字（不再把"价值"当否决词！）

# ── 白蓝名称标签的颜色判据（真机帧上量的）───────────────────────────
# 标签 = 白蓝字 + 深色描边，压在场景上；HSV 上 H≈100~115、V 高、S 中低。
LABEL_H = (92, 150)
LABEL_S = (0, 140)
LABEL_V_MIN = 165
LABEL_MIN_AREA = 260
LABEL_MIN_W, LABEL_MIN_H = 30, 12
LABEL_MAX_H = 60

# 明显的 **非物件** UI 词（黑名单：命中即认为"读到的是 UI"而非物件）
UI_NEG = ("拾取列表", "拾取全部", "本局提交", "已提交", "背包已满", "可拾取",
          "合计金额", "辞章", "剩余数量", "探索目标", "倒计时",
          "背包内道具数量已达上限", "快捷替换", "ESC", "取消")
# 拾取面板特征词（真机实测：按 Q 那轮里出现过 ⇒ 必须标注，否则名字会被污染）
PICKUP_KEYS = ("可拾取", "拾取全部", "H拾取", "背包内道具数量已达上限", "快捷替换")

PAD_L, PAD_U, PAD_R, PAD_D = 40, 16, 40, 16


def imwrite_u(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def label_blobs(img):
    """找「白蓝名称标签」候选块（**不看文字内容**，纯颜色+形状）。"""
    sub = img[WORLD[1]:WORLD[3], WORLD[0]:WORLD[2]]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= LABEL_H[0]) & (hsv[..., 0] <= LABEL_H[1])
         & (hsv[..., 1] >= LABEL_S[0]) & (hsv[..., 1] <= LABEL_S[1])
         & (hsv[..., 2] >= LABEL_V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < LABEL_MIN_AREA or w < LABEL_MIN_W or not (LABEL_MIN_H <= h <= LABEL_MAX_H):
            continue
        out.append((int(x + WORLD[0]), int(y + WORLD[1]), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def read_hud(ocr, img):
    x0, y0, x1, y1 = HUD
    c = np.ascontiguousarray(img[y0:y1, x0:x1])
    c = cv2.resize(c, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    t = time.perf_counter()
    res, _ = ocr(c)
    ms = (time.perf_counter() - t) * 1000
    texts = [z for _, z, _ in (res or [])]
    hit = any(k in " ".join(texts) for k in HUD_KEYS)
    return hit, texts, ms


def read_label(ocr, img, blob, scale=2):
    x, y, w, h, _ = blob
    x0, y0 = max(0, x - PAD_L), max(0, y - PAD_U)
    x1, y1 = min(1920, x + w + PAD_R), min(1080, y + h + PAD_D)
    c = np.ascontiguousarray(img[y0:y1, x0:x1])
    if scale != 1:
        c = cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    t = time.perf_counter()
    res, _ = ocr(c)
    ms = (time.perf_counter() - t) * 1000
    return [z for _, z, _ in (res or [])], ms, [x0, y0, x1, y1]


def main():
    ap = argparse.ArgumentParser(description="Q 扫描 UI 判据真机验证")
    ap.add_argument("--sec", type=float, default=30)
    ap.add_argument("--period", type=float, default=1.05, help="按 Q 间隔（CD 1s）")
    ap.add_argument("--never", action="store_true", help="★ 全程不按 Q（假阳对照）")
    ap.add_argument("--no-neg", action="store_true", help="关掉 UI 黑名单")
    ap.add_argument("--instance", type=int, default=None)
    ap.add_argument("--save", action="store_true", help="存有扫描 UI 的帧")
    ap.add_argument("--force", action="store_true", help="跳过「确认在局内」检查")
    ap.add_argument("--wait-entry", type=float, default=0.0, help="不在局内时最多等多少秒")
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    os.makedirs(OUT, exist_ok=True)
    savedir = os.path.join(OUT, "ui_live")
    if args.save:
        os.makedirs(savedir, exist_ok=True)

    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    # ★ 安全闸：`--never` 不按键，故不需要检查；会按键的必须过
    if not args.never and not require_in_raid(cap, force=args.force,
                                              wait=args.wait_entry):
        cap.close()
        return 2
    inp = None if args.never else idv_input.open_input(
        cap, prefer=config.INPUT_BACKEND, transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_PANEL)

    mode = "对照：**不按 Q**" if args.never else f"每 {args.period:.2f}s 按一次 Q"
    print(f"实例 {inst} ｜ {mode} ｜ 时长 {args.sec:.0f}s ｜ 黑名单 {'关' if args.no_neg else '开'}")
    print("判据：底部出现「总价值」= 扫描生效；世界区白蓝标签 = 有物件")
    print("-" * 100)

    rows, t0, n_tap = [], time.perf_counter(), 0
    while time.perf_counter() - t0 < args.sec:
        t_tap = time.perf_counter()
        if not args.never and inp is not None:
            inp.key_tap("q")
            n_tap += 1
            time.sleep(0.55)                     # 等扫描 UI 画出来（实测 ~0.2s 起）
        img = cap.grab()
        blobs = label_blobs(img)
        hud_hit, hud_texts, hud_ms = read_hud(ocr, img)
        labels, lbl_ms = [], 0.0
        for b in blobs[:4]:
            t, ms, crop = read_label(ocr, img, b)
            lbl_ms += ms
            labels.append(dict(blob=list(b[:4]), texts=t, crop=crop))
        # ── 判定 ────────────────────────────────────────────────
        blob_txt = " ".join(z for L in labels for z in L["texts"])
        ui_neg = [] if args.no_neg else [k for k in UI_NEG if k in blob_txt]
        # ★★ 主判据 = 底部「总价值」出现（真机实测：不按 Q 时 **0/25**、按 Q 时 100%）。
        #    白蓝标签**不能单独当判据** —— 对照实验里被「ESC / 取消 / F」等 UI 骗到过
        #    （20 秒 5 次假阳）⇒ 只用来**读名字**。
        scan_on = hud_hit
        # 拾取面板会污染名字（真机实测那一轮混进来过）⇒ 单独标注，不混入名字清单
        pickup = [k for k in PICKUP_KEYS if k in blob_txt or k in " ".join(hud_texts)]
        names = [z for L in labels for z in L["texts"]
                 if z not in ui_neg and not any(k in z for k in UI_NEG)
                 and not any(k in z for k in PICKUP_KEYS)]
        hit = scan_on and bool(names)
        row = dict(t=round(time.perf_counter() - t0, 2), tap=n_tap,
                   hud_hit=hud_hit, hud_texts=hud_texts, n_label=len(labels),
                   labels=labels, names=names, scan_on=scan_on, hit=hit,
                   ui_neg=ui_neg, pickup=pickup,
                   hud_ms=round(hud_ms, 1), lbl_ms=round(lbl_ms, 1))
        rows.append(row)
        tag = ("★扫到物件" if hit else
               ("扫描生效·无名字" if scan_on else "无扫描UI"))
        print(f"[{row['t']:6.2f}s] #{n_tap:<3d} {tag:<12s} 总价值{'✔' if hud_hit else '✘'}"
              f" 标签{len(labels)} 底部{hud_ms:>5.1f}ms 标签{lbl_ms:>6.1f}ms"
              f" {hud_texts}{(' 名字=' + str(names)) if names else ''}"
              f"{('  ⚠UI' + str(ui_neg)) if ui_neg else ''}"
              f"{('  ⚠拾取面板' + str(pickup)) if pickup else ''}")
        if scan_on and args.save:
            imwrite_u(os.path.join(savedir, f"scan_{n_tap:03d}_{row['t']:.1f}s.png"), img)
        if inp is not None:
            dt = args.period - (time.perf_counter() - t_tap)
            if dt > 0:
                time.sleep(dt)
        else:
            dt = 0.8 - (time.perf_counter() - t_tap)
            if dt > 0:
                time.sleep(dt)

    n = len(rows)
    n_on = sum(1 for r in rows if r["scan_on"])
    n_hit = sum(1 for r in rows if r["hit"])
    hud_n = sum(1 for r in rows if r["hud_hit"])
    n_pick = sum(1 for r in rows if r["pickup"])
    print("\n" + "=" * 100)
    print(f"按 Q {n_tap} 次 ｜ 采样 {n} 帧 ｜ 黑名单 {'关' if args.no_neg else '开'}")
    print(f"★ 主判据「总价值」出现 {hud_n}/{n} = {hud_n/max(1,n)*100:.0f}%")
    print(f"★ 扫到物件（总价值 + 干净名字）{n_hit}/{n} = {n_hit/max(1,n)*100:.0f}%")
    print(f"白蓝标签出现（仅参考，**不作判据**）"
          f"{sum(1 for r in rows if r['n_label'])}/{n}"
          f" ｜ 其中混拾取面板 {n_pick} 帧")
    if args.never:
        print("※ 本轮是**不按 Q 的对照组** ⇒ 上面任何「扫描生效」都是**假阳**。")
    names = {}
    for r in rows:
        for z in r["names"]:
            names[z] = names.get(z, 0) + 1
    if names:
        print("读到的物件名（照单全收，只剔 UI 黑名单）：")
        for k, v in sorted(names.items(), key=lambda kv: -kv[1]):
            print(f"    ×{v:<3d} {k}")
    else:
        print("⚠️ 没读到干净物件名 —— 逐帧明细见 JSON")
    names = {}
    for r in rows:
        for L in r["labels"]:
            for z in L["texts"]:
                names[z] = names.get(z, 0) + 1
    if names:
        print("读到的名字（全收，不做白名单）：")
        for k, v in sorted(names.items(), key=lambda kv: -kv[1]):
            print(f"    ×{v:<3d} {k}")
    if args.never:
        print("\n★ 这是**不按 Q 的对照组**：上面任何『扫描生效』都是**假阳**。")
    path = os.path.join(OUT, f"ui_probe_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(dict(args=vars(args), rows=rows), open(path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"→ {path}")
    if inp is not None:
        inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
