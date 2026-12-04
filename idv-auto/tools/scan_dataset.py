# -*- coding: utf-8 -*-
"""按主人战略决策 S4「**图像模型训练优先训练扫描后的结果**」采集训练集。

════════════════════════════════════════════════════════════════════
为什么这样采（而不是盲采普通帧）
════════════════════════════════════════════════════════════════════
主人 2026-10-01 22:3x 明确：
  ① 「**这个扫描一直开是非常正确的行为**」
  ② 「找东西不需要靠指引线，**直接走到扫描到的高亮结果**进行拾取」
  ③ 「**图像模型训练优先训练扫描后的结果**」

⇒ 训练集必须以 **Q 扫描激活后的帧**为主，且要**每一帧都带可信标签**。
   本工具每次按 Q 存 **3 个时刻**（对应真机实测的三段形态）：

     t≈0.25s  **滤镜瞬间** —— 全屏去饱和（差分测得 27% 像素变化）
     t≈0.70s  **标签稳定** —— 高亮轮廓 + 名称标签 + 总价值读数（判据最可靠）
     t≈1.40s  **持续期**   —— 检验标签存活（实测 ≥3s）

   每帧同时落一条 JSON 标注：是否命中 / 读到的名字 / 总价值读数 / bbox / 瓷瓶疑似。
   这样训练集**自带弱标签**，不需要事后人工逐张标。

⚠️ 本工具**只发 Q 一个键**（不移动、不交互、不攻击），且开跑前有安全闸。
⚠️ 嗅盒启用期间 Q 无效（主人补充）⇒ 检测到嗅盒启用态会**拒绝开跑**（避免采一堆空帧）。

用法：
    # 采 20 轮（= 60 帧），存到 logs/trainset/scan/
    python tools/scan_dataset.py --n 20

    # 优先采瓷瓶（主人说的"特殊轮廓"判据，当前 0 样本）—— 只存扫到瓷瓶的轮次
    python tools/scan_dataset.py --n 40 --only 瓷瓶

    # 带间隔长时间采（边走边按，配固定路线跑图用）
    python tools/scan_dataset.py --n 200 --period 2.0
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "trainset", "scan")

# ── 判据（真机实测定稿，见 docs/context/HANDOFF.md「H 班·续四」②）──────
# 主判据：底部窄带出现「总价值」⇒ 扫描生效。位置精确到 x∈[845,953] y∈[835,870]。
VALUE_ROI = (830, 825, 1000, 880)          # 最窄档，54ms，27/27 命中
VALUE_KEY = "总价值"
NAME_ROI = (300, 150, 1700, 820)           # 世界区（名称标签 + 轮廓都在这里）
# 白蓝名称标签的颜色判据（**只用来定位/读名字，不作判据** —— 单独用有假阳）
LABEL_H = (92, 150)
LABEL_S = (0, 140)
LABEL_V_MIN = 165
LABEL_MIN_AREA = 260
LABEL_MIN_W, LABEL_MIN_H, LABEL_MAX_H = 30, 12, 60
# UI 黑名单：读到这些**不是**物件名
UI_NEG = ("拾取列表", "拾取全部", "本局提交", "已提交", "背包已满", "可拾取",
          "合计金额", "辞章", "剩余数量", "探索目标", "倒计时", "ESC", "取消",
          "背包内道具数量已达上限", "快捷替换")
# 拾取面板特征（面板可见时名字会被污染 ⇒ 标注，供训练时剔除）
PICKUP_KEYS = ("可拾取", "拾取全部", "H拾取", "背包内道具数量已达上限", "快捷替换")

# ── 物件类别：文字色 → 类别（★ 主人 ground truth 2026-10-01 22:4x）──────
#   实测 8/8 = 100% 可靠（`logs/scan/classify/classify.json` ← `tools/scan_classify.py`）
#     紫  H∈[125,155] S∈[35,130] V≥200 ⇒ **大箱子**（上锁的古董柜子这类大柜子）
#     白蓝 H∈[98,118]  S∈[55,130] V≥190 ⇒ 其余物品
#   ⚠️ 描边色（金=箱子/瓷瓶、白蓝=地面物、红=怪物）目前**不可靠（2/7）**，
#      只作为**待验证的标注字段**存进训练集，**不参与运行时决策**。
TEXT_PURPLE = dict(h=(125, 155), s=(35, 130), v=(200, 255))
TEXT_BLUE = dict(h=(98, 118), s=(55, 130), v=(190, 255))
CLASS_BY_TEXT = {"purple": "大箱子", "blue": "普通物品"}


def imwrite_u(path, img):
    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(path)
    return ok


def _mask(hsv, spec):
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lo, hi = spec["h"]
    hm = ((H >= lo) & (H <= hi)) if lo <= hi else ((H >= lo) | (H <= hi))
    return hm & (S >= spec["s"][0]) & (S <= spec["s"][1]) \
        & (V >= spec["v"][0]) & (V <= spec["v"][1])


def text_class(img, box):
    """按文字框判类别（**只判紫/白蓝**，100% 可靠的那条）。返回 (类别, 置信, h中位)。"""
    x0, y0, x1, y1 = box
    pad = 3
    c = img[max(0, y0 + pad):y1 - pad, max(0, x0 + pad):x1 - pad]
    if c.size < 12:
        return None, 0.0, -1
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    V = hsv[..., 2]
    lit = V >= max(150, int(np.percentile(V, 80)))
    n = int(lit.sum())
    if n < 6:
        return None, 0.0, -1
    hmed = int(np.median(hsv[..., 0][lit]))
    pur = float(_mask(hsv, TEXT_PURPLE)[lit].sum()) / n
    blu = float(_mask(hsv, TEXT_BLUE)[lit].sum()) / n
    if pur > 0.5:
        return CLASS_BY_TEXT["purple"], round(pur, 2), hmed
    if blu > 0.5:
        return CLASS_BY_TEXT["blue"], round(blu, 2), hmed
    return None, round(max(pur, blu), 2), hmed


# 三拍采样时刻（秒）—— 对应真机实测的"滤镜瞬间 / 标签稳定 / 持续期"
SHOTS = [0.25, 0.70, 1.40]


def find_labels(img):
    """找白蓝名称标签候选块（颜色 + 形状，**不看内容**）。"""
    x0, y0, x1, y1 = NAME_ROI
    sub = img[y0:y1, x0:x1]
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 0] >= LABEL_H[0]) & (hsv[..., 0] <= LABEL_H[1])
         & (hsv[..., 1] >= LABEL_S[0]) & (hsv[..., 1] <= LABEL_S[1])
         & (hsv[..., 2] >= LABEL_V_MIN)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 21), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < LABEL_MIN_AREA or w < LABEL_MIN_W:
            continue
        if not (LABEL_MIN_H <= h <= LABEL_MAX_H):
            continue
        out.append((int(x + x0), int(y + y0), int(w), int(h), int(a)))
    out.sort(key=lambda t: -t[4])
    return out


def read_roi(ocr, img, box, scale=1):
    x0, y0, x1, y1 = box
    c = np.ascontiguousarray(img[y0:y1, x0:x1])
    if c.size == 0:
        return [], [x0, y0, x1, y1]
    if scale != 1:
        c = cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    res, _ = ocr(c)
    return [z for _, z, _ in (res or [])], [x0, y0, x1, y1]


def main():
    ap = argparse.ArgumentParser(description="Q 扫描训练集采集（S4：优先训扫描后的结果）")
    ap.add_argument("--n", type=int, default=20, help="按 Q 的轮数")
    ap.add_argument("--period", type=float, default=1.6, help="轮间隔秒（≥ Q CD 1s）")
    ap.add_argument("--only", default="", help="只存名字里含该子串的轮（如 瓷瓶）")
    ap.add_argument("--instance", type=int, default=None)
    ap.add_argument("--force", action="store_true", help="跳过「确认在局内」检查")
    ap.add_argument("--wait-entry", type=float, default=0.0)
    args = ap.parse_args()

    inst = config.EMU_INSTANCE if args.instance is None else args.instance
    os.makedirs(OUT, exist_ok=True)
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    if not require_in_raid(cap, force=args.force, wait=args.wait_entry):
        cap.close()
        return 2

    # ★ 嗅盒前置：启用期间 Q 无效（主人 22:1x 补充）⇒ 拒绝开跑，免得白采一堆空帧
    #   API：`hud.ItemSlotReader().read(img)["sniff"]["active"]`（纯 cv2，不建 OCR 引擎）
    sniff_on, sniff_dep = False, False
    try:
        st = hud.ItemSlotReader().read(cap.grab())
        sniff_on = bool(st["sniff"]["active"])
        sniff_dep = bool(st["sniff"]["depleted"])
        print(f"嗅盒状态: active={sniff_on} depleted={sniff_dep}")
    except Exception as e:                       # noqa: BLE001
        print(f"（嗅盒检测不可用，跳过：{e}）")
    if sniff_on:
        print("⛔ 检测到**嗅盒处于启用态** → Q 扫描无效（主人 22:1x）⇒ 拒绝采集。")
        print("   请先关闭嗅盒再跑。")
        cap.close()
        return 3

    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)
    ocr = hud.get_ocr(hud.OCR_PANEL)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    recs, n_hit, n_rej = [], 0, 0
    print(f"实例 {inst} ｜ 采 {args.n} 轮（每轮 {len(SHOTS)} 张）｜ 间隔 {args.period}s")
    print(f"过滤: {'只存含「' + args.only + '」的轮' if args.only else '全存'}")
    print(f"→ {OUT}")
    print("-" * 100)

    for k in range(args.n):
        t_tap = time.perf_counter()
        inp.key_tap("q")
        shots = []
        for si, t_shot in enumerate(SHOTS):
            dt = t_shot - (time.perf_counter() - t_tap)
            if dt > 0:
                time.sleep(dt)
            img = cap.grab()
            # ── 每帧的标注 ──────────────────────────────────────
            vtxt, vcrop = read_roi(ocr, img, VALUE_ROI, 1)      # 主判据（54ms）
            scan_on = any(VALUE_KEY in z for z in vtxt)
            val = None
            for z in vtxt:
                d = "".join(ch for ch in z if ch.isdigit())
                if d and int(d) >= 100:
                    val = int(d)
            blobs = find_labels(img) if scan_on else []
            labels = []
            for b in blobs[:4]:
                x, y, w, h, _ = b
                pad = 40
                bx0, by0 = max(0, x - pad), max(0, y - 16)
                bx1, by1 = min(1920, x + w + pad), min(1080, y + h + 16)
                tx, _ = read_roi(ocr, img, (bx0, by0, bx1, by1), 2)
                # ★ 类别：按文字颜色判（紫=大箱子 / 白蓝=普通物品，100% 可靠那条）
                cls, conf, hmed = text_class(img, (x, y, x + w, y + h))
                labels.append(dict(blob=[x, y, w, h], texts=tx,
                                   cls=cls, cls_conf=conf, hue_med=hmed))
            blob_txt = " ".join(z for L in labels for z in L["texts"])
            pickup = [q for q in PICKUP_KEYS if q in blob_txt]
            names = [z for L in labels for z in L["texts"]
                     if z not in UI_NEG and not any(u in z for u in UI_NEG)
                     and not any(q in z for q in PICKUP_KEYS)]
            classes = sorted({L["cls"] for L in labels if L["cls"]})
            rec = dict(round=k, shot=si, t_shot=t_shot, scan_on=scan_on,
                       value=val, labels=labels, names=names, classes=classes,
                       pickup=pickup, file=None)
            shots.append((img, rec))
        # ── 过滤 + 落盘 ────────────────────────────────────────
        allnames = [z for _, r in shots for z in r["names"]]
        keep = (not args.only) or any(args.only in z for z in allnames)
        if not keep:
            n_rej += 1
        else:
            if any(r["scan_on"] for _, r in shots):
                n_hit += 1
            for img, r in shots:
                fn = f"{stamp}_r{k:04d}_s{r['shot']}_{r['t_shot']:.2f}s.png"
                imwrite_u(os.path.join(OUT, fn), img)
                r["file"] = fn
            recs += [r for _, r in shots]
        tag = "★存" if keep else "  跳"
        print(f"[{k+1:>3}/{args.n}] {tag} 扫描{'✔' if any(r['scan_on'] for _,r in shots) else '✘'}"
              f" 总价值={[r['value'] for _, r in shots]}"
              f" 名字={sorted(set(allnames))}"
              f"{('  ⚠拾取面板' + str(shots[0][1]['pickup'])) if shots[0][1]['pickup'] else ''}")
        dt = args.period - (time.perf_counter() - t_tap)
        if dt > 0:
            time.sleep(dt)

    meta = os.path.join(OUT, f"meta_{stamp}.json")
    json.dump(dict(args=vars(args), n_round=args.n, n_saved_round=n_hit,
                   n_rejected=n_rej, shots=SHOTS, records=recs),
              open(meta, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n" + "=" * 100)
    print(f"轮数 {args.n} ｜ 存盘轮 {args.n - n_rej} ｜ 其中扫描生效 {n_hit}"
          f" ｜ 过滤掉 {n_rej} ｜ 帧数 {len(recs)}")
    print(f"→ 标注 {meta}")
    if n_hit == 0:
        print("⚠️ **一次都没扫到东西** —— 检查：① 嗅盒是否开着（Q 会失效）"
              "② 是不是对着墙/空地 ③ 视角是否需要转一转")
    inp.close()
    cap.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
