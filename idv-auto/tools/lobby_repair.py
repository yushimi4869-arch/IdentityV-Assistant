# -*- coding: utf-8 -*-
"""大厅「维修物品」例行流程 —— 独立入口（**默认零输入**）。

用户 2026-09-27 15:47 定的流程：
    大厅 → 点击背包 → 维修全部 → 确认 → 点左上角返回

逻辑在 `core/lobby.py`（铁律：**先 OCR 认界面，再点 OCR 认出来的框**，绝不盲点坐标）。
本文件只做两件事：接线 + 决定"到底点不点"。

用法：
    $PY tools/lobby_repair.py                 # ★默认：零输入探针（只 OCR + 报坐标）
    $PY tools/lobby_repair.py --go            # 真的点（会花墨迹！有 --max-spend 硬闸）
    $PY tools/lobby_repair.py --go --max-spend 5000

为什么默认是探针：这一步要**花真资源**（样本里是 6234 墨迹）。先看清楚"它准备点哪里"，
再决定放不放它动手 —— 这比"先点了再说"便宜得多。
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config                                   # noqa: E402
from core import capture, input as idv_input, lobby   # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="大厅「维修物品」流程（默认零输入探针）")
    ap.add_argument("--go", action="store_true",
                    help="★真的发点击（会花墨迹）。不给 = 只 OCR + 打印准备点的坐标")
    ap.add_argument("--max-spend", type=int, default=None,
                    help="本次维修允许花掉的墨迹上限。**默认不设限**（用户 2026-09-27 18:0x："
                         "金额每局都不同，『不用给墨迹增加消耗限制』）。给了才卡：金额超限 → "
                         "点「取消」关掉弹窗、**不点确定**")
    ap.add_argument("--inst", type=int, default=None, help="MuMu 实例号（默认 config.EMU_INSTANCE）")
    ap.add_argument("--probe-limit", type=int, default=60, help="探针最多打印几行 OCR 文本")
    args = ap.parse_args()

    max_spend = args.max_spend          # None = 不设限（默认）

    inst = args.inst if args.inst is not None else config.EMU_INSTANCE
    cap = capture.IpcCapture(config.EMU_ROOT, inst).connect()
    inp = idv_input.open_input(cap, prefer=config.INPUT_BACKEND,
                               transform=config.INPUT_TRANSFORM)

    def log(msg):
        print("%s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)

    r = lobby.LobbyRepair(cap, inp, log=log, dry=False, max_spend=max_spend)

    log("=== lobby_repair 启动 === 采集 %dx%d｜输入 %s｜%s"
        % (cap.width, cap.height, inp.name,
           ("★真实点击（花费上限 %d 墨迹）" % max_spend if args.go and max_spend is not None
            else ("★真实点击（**不设花费上限**）" if args.go else "★零输入探针（不点）"))))

    if not args.go:
        p = r.probe()
        log("[probe] 当前整屏 OCR（%d 行）：" % len(p["items"]))
        for it in p["items"][:args.probe_limit]:
            log("[probe]   (%4.0f,%4.0f) %s" % (it["cx"], it["cy"], it["text"]))
        if len(p["items"]) > args.probe_limit:
            log("[probe]   …（还有 %d 行没打，--probe-limit 可调）"
                % (len(p["items"]) - args.probe_limit))
        log("[probe] 判据命中：" + "｜".join(
            "%s=%s" % (k, "✔" if v else "✘") for k, v in p["keys"].items()))
        ri = p.get("repair_icon")
        if ri:
            log("[probe] ★「维修全部」点的是**圆形图标**：文字中心 (%.0f,%.0f) → 图标 "
                "(%.0f,%.0f)｜图标区暗像素占比 %.3f（这就是上一轮点空的原因，见 core/lobby.py）"
                % (ri["text_x"], ri["text_y"], ri["x"], ri["y"], ri["dark_share"]))
        elif any(k.startswith("repair(") and v for k, v in p["keys"].items()):
            log("[probe] ⚠️ 看到了「维修全部」文字，但**图标校验不过** → 加 --go 也**一个点击都不会发**")
        log("[probe] 左上角返回箭头会点在 %s（唯一写死的坐标，按分辨率缩放）"
            % (p["back_arrow"],))
        if p["plan"]:
            log("[probe] 如果加 --go，会按这个顺序点：")
            for s in p["plan"]:
                log("[probe]   %s @ (%.0f,%.0f)" % (s["what"], s["x"], s["y"]))
        else:
            log("[probe] 当前画面上没有可点的目标（%s）" % (p["reason"] or "判据未命中"))
        log("[probe] 零输入结束：**一个点击都没发**。确认坐标无误后再加 --go。")
        cap.close()
        return

    res = r.run()
    log("[repair] 结果：ok=%s｜failed_at=%s｜花费=%s｜原因=%s"
        % (res["ok"], res["failed_at"], res["spent"], res["reason"] or "-"))
    log("[repair] 步骤：")
    for s in res["steps"]:
        log("[repair]   %s %s%s" % ("✔" if s["ok"] else "✘", s["name"],
                                    ("｜" + s["note"]) if s["note"] else ""))
    cap.close()


if __name__ == "__main__":
    main()
