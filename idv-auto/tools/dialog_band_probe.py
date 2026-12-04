# -*- coding: utf-8 -*-
"""弹窗「按钮带」裁剪区间标定 —— 扫出**能稳定读出按钮文字**的 dx1/dx2（离线，零输入）。

为什么要有这个工具（2026-09-29 真事）：
    `core/lobby.py::DIALOG_BAND_DXDY` 的**右边界 260 不够宽**，把「确定」的「定」字
    裁掉了 ⇒ `OCR_PANEL` 只回 **「确」** ⇒ `_find(..., exact=True)` 匹配不上。
    而这条"按钮带"本来是**稳的那条路**（全屏 det 是概率性的），被切字后它反而恒失败
    ⇒ 整个「确定」定位退化成"赌全屏运气"。
    ⚠️ 这类 bug **静默**：没有异常、没有日志，只是偶尔卡在弹窗上。

机制（为什么 520 宽反而比 560 宽差）：
    `OCR_PANEL = dict(det_limit_type="max", det_limit_side_len=736, ...)`
    ⇒ 裁剪图会被**放大/缩小到最长边 736** 再送 det。
    520 宽的带被 **放大 ×1.415** → 右边缘那个字被放大后**越界** → det 框被裁 → rec 少字。

跑法：
    python tools/dialog_band_probe.py                 # 扫默认网格
    python tools/dialog_band_probe.py --dx2 240 260 280 300 320
    python tools/dialog_band_probe.py --dy 50 230     # 同时扫上下边界

输出：一张 dx1 × dx2 的命中表（`O` = 该档下**所有**含弹窗的样本帧都读到了按钮文字）。
      取**空档之后**的档位，并留 20px 余量（弹窗文字框中心实测会在 949~951 之间抖）。
"""
import argparse
import os
import sys

import cv2
import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core import capture, hud, lobby as L     # noqa: E402

SAMPLE_DIRS = ("pngshots/lobby_repair", "pngshots/lobby")
NAME_KEYS = (".png", ".jpg", ".jpeg")


def imread_true(path):
    """中文路径安全 + 历史互换帧换回（同 selftest.imread_true）。"""
    img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    return capture.legacy_swap(img) if capture.stamp_color_space(img) == "swapped" else img


class _Cap:
    pass


class _Inp:
    pass


def collect_frames():
    """找出所有**含弹窗**的实拍帧 → [(名字, 图, 弹窗文字框cx, cy)]。"""
    ocr = hud.get_ocr(hud.OCR_PANEL)
    r = L.LobbyRepair(_Cap(), _Inp(), log=lambda *_: None, dry=False, evid_dir=None)
    r.ocr = ocr
    r.ocr_band = ocr
    out = []
    for d in SAMPLE_DIRS:
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.lower().endswith(NAME_KEYS):
                continue
            img = imread_true(os.path.join(d, name))
            if img is None:
                continue
            items = r._scan(img)
            dlg = r._find(items, L.KEY_DIALOG)
            print("  %-42s 全屏%-3d条 弹窗=%s"
                  % (name, len(items),
                     "(%d,%d)" % (dlg["cx"], dlg["cy"]) if dlg else "无"))
            if dlg is not None:
                out.append((name, img, float(dlg["cx"]), float(dlg["cy"])))
    return out, ocr


def main():
    ap = argparse.ArgumentParser(description="弹窗按钮带裁剪区间标定（离线）")
    ap.add_argument("--dx1", type=int, nargs="+",
                    default=[-420, -380, -340, -300, -260, -240], help="左边界（相对弹窗框中心）")
    ap.add_argument("--dx2", type=int, nargs="+",
                    default=[240, 260, 280, 300, 320, 360, 400, 440], help="右边界")
    ap.add_argument("--dy1", type=int, default=50, help="上边界（cy+?）")
    ap.add_argument("--dy2", type=int, default=230, help="下边界（cy+?）")
    ap.add_argument("--keys", nargs="+", default=[L.KEY_CONFIRM, L.KEY_CANCEL],
                    help="必须全部读到的按钮文字")
    args = ap.parse_args()

    os.chdir(_ROOT)
    print("=" * 74)
    print("弹窗按钮带裁剪区间标定　要求全部命中：%s" % (" ".join(args.keys)))
    print("=" * 74)
    frames, ocr = collect_frames()
    if not frames:
        print("\n❌ 没有找到含弹窗的样本帧 → 无法标定（先补 pngshots/lobby_repair/）")
        return 2

    print("\n==== 扫描：dx1（行） × dx2（列）　O = 该档下所有帧都命中 ====")
    hdr = "  dx1\\dx2 " + "".join("%6d" % d for d in args.dx2)
    print(hdr)
    good = []
    for dx1 in args.dx1:
        cells = []
        for dx2 in args.dx2:
            allok = True
            for (_n, img, cx, cy) in frames:
                x1 = max(0, int(round(cx + dx1)))
                y1 = max(0, int(round(cy + args.dy1)))
                x2 = min(img.shape[1], int(round(cx + dx2)))
                y2 = min(img.shape[0], int(round(cy + args.dy2)))
                if x2 - x1 < 32 or y2 - y1 < 32:
                    allok = False
                    break
                res, _ = ocr(np.ascontiguousarray(img[y1:y2, x1:x2]))
                txt = [r[1] for r in (res or [])]
                if not all(any(k == t for t in txt) for k in args.keys):
                    allok = False
                    break
            cells.append("O" if allok else "x")
            if allok:
                good.append((dx1, dx2))
        print("  %6d " % dx1 + "".join("%6s" % c for c in cells))

    # 报告：每个 dx1 下**最小**的可行 dx2（并给带宽）
    print("\n==== 每个左边界下可行的最小右边界 ====")
    for dx1 in args.dx1:
        cand = [d for (a, d) in good if a == dx1]
        if cand:
            print("  dx1=%-6d 最小可行 dx2=%-5d ⇒ 带宽 %d"
                  % (dx1, min(cand), min(cand) - dx1))
        else:
            print("  dx1=%-6d 该行**全档不可行** ✘" % dx1)
    if good:
        print("\n⚠️ 取**空档之后**再留 ≥20px 余量（弹窗文字框中心实测在 949~951 抖动），"
              "写进 core/lobby.py::DIALOG_BAND_DXDY。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
