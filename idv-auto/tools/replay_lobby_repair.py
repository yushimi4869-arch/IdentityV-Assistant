# -*- coding: utf-8 -*-
"""离线回放「维修物品」流程 —— **不连模拟器、不发一个真实点击**。

为什么要它：`core/lobby.py` 跑一次真流程要**花墨迹**（样本里是 6234）。要在改代码后
反复验证"链路对不对"，就必须有个**零成本**的跑法。

做法：把归档样本当"场景"，用假采集 + 假输入演一遍：
    点一下 → 切到下一张样本 → 后面那一步的 OCR 就得在新样本里找到它的判据词。

    lobby(1_lobby.png) --点[背包]--> bag(2_bag.png) --点[维修全部]--> confirm(3_confirm.png)
        --点[确定]--> done(4_done.png，有「修理成功」toast) --toast 消失--> bag(2_bag.png)
        --点[左上返回]--> lobby(1_lobby.png) ✔

    ⚠️ `2_bag.png` 里**有**「维修全部」，是因为拍它的时候物品耐久是 5/100、72/100、61/100。
       现实里"全部满耐久"时**没有**这个按钮 → 用真实帧 `5_bag_allrepaired.png` 演那条分支
       （见 `--all-repaired`）。

★ 2026-09-27 17:4x 新增两条分支（因为真机踩到了它们，见 `core/lobby.py` 文件头）：
    `--two-press`  第 1 次点「维修全部」**不弹窗**（界面不动），第 2 次才弹 → 应成功
    `--no-dialog`  **两次**都不弹窗、按钮也还在 → 必须**停手**，不许再"推测没东西要修"

⚠️ 它能证的：判据词找得到、点击坐标 = 判据词 bbox 中心、步骤顺序、金额解析与上限闸、
   "没有维修全部"走正常分支、**"点了不弹窗"的三种收场**、返回后确实回到大厅。
⚠️ 它**不能**证的：真机上"点背包 → 背包真的打开"（本回放是**假定**点一下就切场）。
   真机首次跑仍建议先 `tools/lobby_repair.py`（探针）再 `--go`。

用法：
    $PY tools/replay_lobby_repair.py                      # 正常：有东西要修
    $PY tools/replay_lobby_repair.py --max-spend 1000     # 金额超限 → 关掉弹窗、在「确定」前停手
    $PY tools/replay_lobby_repair.py --all-repaired       # 全部满耐久：没有「维修全部」
    $PY tools/replay_lobby_repair.py --open-fail          # 点背包没反应 → 停手
    $PY tools/replay_lobby_repair.py --two-press          # 点两次「维修全部」才弹窗 → 成功
    $PY tools/replay_lobby_repair.py --no-dialog          # 两次都不弹窗 → 停手
    $PY tools/replay_lobby_repair.py --no-icon            # 文字在、图标不在 → 零点击停手
    $PY tools/replay_lobby_repair.py --all                # ★一次跑完全部 7 个分支
"""

import argparse
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import lobby as lobby_mod            # noqa: E402

SAMPLES = "pngshots/lobby_repair"
# 场景名 → 样本文件。`done` 是用来看 toast 的，会自动"消失"回到 `bag`。
# ⚠️ `bag2`/`bag3` 与 `bag` 是**同一张图**：用来演"点了一下但界面没变"
#    （= 点击没生效）。回放引擎靠**场景名**区分状态，不靠像素。
SCENES = {
    "lobby": "1_lobby.png",
    "bag": "2_bag.png",
    "bag2": "2_bag.png",
    "bag3": "2_bag.png",
    "bagnoicon": "2_bag.png",             # ★合成：抹掉圆图标、文字留着（见 _erase_icon）
    "confirm": "3_confirm.png",
    # ★★ 2026-09-27 19:24 真机实录：**同一屏、全屏 OCR 读不到「确定」**的那一帧
    #    —— `3_confirm.png` 读得到是**手气好**（score 0.63），这条才是常态。
    #    见 core/lobby.py 文件头「第四次」；`fsmiss` 分支就是为它立的回归。
    "fsmiss": "6_confirm_fullscreen_miss.jpg",
    "done": "4_done.png",
    "bagfull": "5_bag_allrepaired.png",   # ★真实帧：全部 100/100 → **没有**「维修全部」
}


def _erase_icon(img, text_center=(396, 968)):
    """把「维修全部」上方的**圆形图标**抹掉（填成旁边面板底色），**文字保留**。

    用来演"文字在、图标不在" —— 生产代码必须**校验不过就停手**（`repair_icon_unverified`）。
    ⚠️ 这是**合成帧**，不是实拍：实拍没有这种画面，而这条分支又必须测（否则"校验"这道闸
       永远只有正向样本，等于没测）。
    """
    cx, cy = text_center
    b = lobby_mod.REPAIR_ICON_BOX
    x1, y1 = int(cx + b[0]), int(cy + b[1])
    x2, y2 = int(cx + b[2]), int(cy + b[3])
    out = img.copy()
    base = np.median(img[y1:y2, x2 + 8:x2 + 28].reshape(-1, 3), axis=0)   # 同排面板底色
    out[y1:y2, x1:x2] = base.astype(img.dtype)
    return out

# 路由表：在 `scene` 里，点到 approx 附近 → 切到 `to`。
# 坐标 = core/lobby.py 的探针实测值（由 OCR bbox 中心决定，不是写死的）。
# ⚠️ ★ 2026-09-27 18:0x：「维修全部」点的是 **圆形图标 (372,898)**，不是文字中心 (396,968)
#    —— 用户复盘 + 逐像素复核（见 core/lobby.py 文件头「第三次」）。路由也跟着改到图标点，
#    否则本回放会**继续替一个错坐标背书**（那就成了假绿）。
# ⚠️ 返回箭头写在 `bag` 上：`4_done.png` 只是**在背包界面上叠了个 toast**，
#    toast 消失后又回到背包界面，所以返回是**从背包界面**点的。
# ⚠️ `confirm` 有**两个**按钮：确定 @(1191,620)（实测 bbox 1144..1238）和
#    取消 @(730,620)（683..777）—— 上限闸触发时会点「取消」把弹窗关掉。
ROUTES = [
    ("lobby",   (516, 1027),  "bag"),      # 点「背包」
    ("bag",     (372, 898),   "confirm"),  # 点「维修全部」的**圆形图标**
    ("confirm", (1191, 620),  "done"),     # 点「确定」
    ("confirm", (730, 620),   "bag"),      # 点「取消」（上限闸 → 关掉弹窗）
    ("bag",     (62, 58),     "lobby"),    # 点左上角返回箭头（从背包界面）
]
HIT_TOL = 60      # 落点容差（px）
DONE_GRABS = 2    # 「修理成功」toast 在 `done` 场景里活几次 grab 就消失


class FakeCapture:
    """按场景回放样本；`grab()` 就返回当前场景那一张。"""

    def __init__(self, root, log):
        self.root = root
        self.log = log
        self.width, self.height = 1920, 1080
        self.scene = "lobby"
        self.grabs_in_scene = 0
        self._imgs = {}
        for name, fn in SCENES.items():
            p = os.path.join(root, SAMPLES, fn)
            img = cv2.imread(p)
            if img is None:
                raise SystemExit("读不到样本：%s" % p)
            if name == "bagnoicon":
                img = _erase_icon(img)
            self._imgs[name] = img
            if (img.shape[1], img.shape[0]) != (self.width, self.height):
                raise SystemExit("样本 %s 尺寸 %dx%d，与本回放假设的 1920x1080 不符"
                                 % (fn, img.shape[1], img.shape[0]))

    def grab(self):
        # toast 自己消失：`done` 场景待够次数就退回 `bag`（维修完其实还在背包界面）
        if self.scene == "done" and self.grabs_in_scene >= DONE_GRABS:
            self.log("  [fake] 「修理成功」toast 消失 → 场景 done → bag")
            self._goto("bag")
        self.grabs_in_scene += 1
        return self._imgs[self.scene].copy()

    def _goto(self, scene):
        self.scene = scene
        self.grabs_in_scene = 0

    def close(self):
        pass


class FakeInput:
    """记录每次 tap，并**按路由表推进场景** —— 这就是"点一下界面真的变了"。"""

    name = "fake"

    def __init__(self, cap, log, routes=None):
        self.cap = cap
        self.log = log
        self.taps = []
        self.keys = []
        self.routes = ROUTES if routes is None else routes

    def tap(self, x, y, **kw):
        x, y = int(round(x)), int(round(y))
        self.taps.append((x, y))
        self.log("  [fake] tap (%d,%d)" % (x, y))
        for scene, (tx, ty), to in self.routes:
            if scene == self.cap.scene and abs(x - tx) <= HIT_TOL and abs(y - ty) <= HIT_TOL:
                self.log("  [fake] 场景 %s → %s" % (self.cap.scene, to))
                self.cap._goto(to)
                return
        raise AssertionError("在 %s 场景里，(%d,%d) 不在任何路由目标附近 → "
                             "说明点击坐标算错了（不是判据词的 bbox 中心？）"
                             % (self.cap.scene, x, y))

    def key_tap(self, key, **kw):
        """仅用于弹窗的 ESC 退路（`_dismiss_modal` 找不到「取消」时才会走）。"""
        self.keys.append(key)
        self.log("  [fake] key_tap %s" % key)

    def close(self):
        pass


def make_routes(mode):
    """按要演的分支给路由表。

    `mode`：
        "normal"      有东西要修：背包 → 维修全部 **图标** → 确定 → 返回
        "allrepaired" 全部满耐久（**没有「维修全部」按钮**）：背包 → 返回
        "openfail"    点背包**没反应**（背包没打开）→ 应停手
        "twopress"    点第 1 次「维修全部」不弹窗、第 2 次才弹 → 应成功
        "nodialog"    点两次「维修全部」都不弹窗 → 应停手（`repair_no_dialog`）
        "noicon"      文字在但**图标不在** → 图标校验不过 → **一个点击都不发**、停手
        "fsmiss"      ★ 弹窗那一屏**全屏 OCR 读不到「确定」**（真机实录帧）→
                      必须靠**按钮带二级 OCR**兜住 → 仍然走完、金额 10386
    """
    if mode == "allrepaired":
        return [("lobby", (516, 1027), "bagfull"),
                ("bagfull", (62, 58), "lobby")]     # 没有「维修全部」可点，直接返回
    if mode == "openfail":
        return [("lobby", (516, 1027), "lobby")]    # 点了没反应：场景原地不动
    if mode == "noicon":
        # ★ 路由到 `bagnoicon`（= 图标被抹掉的合成帧）。预期生产代码**一个点击都不发**
        #   （图标校验不过 → 停手）→ 也就**不需要**第二条路由。
        #   如果它真的发了点击，FakeInput 会在这个场景找不到路由 → AssertionError → 测试红。
        return [("lobby", (516, 1027), "bagnoicon")]
    if mode == "fsmiss":
        # ★ 「确定」的落点仍应是**按钮带**读出来的 (1191,620) —— 与 `confirm` 场景同一个点，
        #   所以路由照旧；区别只在**那一帧全屏读不到「确定」**。
        return [("lobby", (516, 1027), "bag"),
                ("bag",   (372, 898),  "fsmiss"),
                ("fsmiss", (1191, 620), "done"),
                ("fsmiss", (730, 620),  "bag"),
                ("bag",   (62, 58),    "lobby")]
    if mode == "twopress":
        return [("lobby", (516, 1027), "bag"),
                ("bag",   (372, 898),  "bag2"),     # 第 1 次：不弹窗（界面没变）
                ("bag2",  (372, 898),  "confirm"),  # 第 2 次：弹窗
                ("confirm", (1191, 620), "done"),
                ("confirm", (730, 620),  "bag"),
                ("bag",   (62, 58),    "lobby")]
    if mode == "nodialog":
        return [("lobby", (516, 1027), "bag"),
                ("bag",   (372, 898),  "bag2"),     # 第 1 次：不弹窗
                ("bag2",  (372, 898),  "bag3")]     # 第 2 次：还是不弹窗 → 应停手
    return list(ROUTES)


def run_mode(mode, root, max_spend=None, log=print, step_timeout=0.5, evid_dir=None):
    """跑一个分支，返回 `(res, inp, cap)`。**离线、零真实输入**。

    `step_timeout` 默认 0.5s（真机是 7s）—— 回放没必要真等 7 秒去看超时分支。
    """
    cap = FakeCapture(root, log)
    inp = FakeInput(cap, log, routes=make_routes(mode))
    r = lobby_mod.LobbyRepair(cap, inp, log=log, dry=False,
                              max_spend=(max_spend if max_spend is not None
                                         else lobby_mod.MAX_SPEND_DEFAULT),
                              step_timeout=step_timeout, evid_dir=evid_dir)
    res = r.run()
    return res, inp, cap


def _mode_of(args):
    if args.all_repaired and args.open_fail:
        return None
    if args.all_repaired:
        return "allrepaired"
    if args.open_fail:
        return "openfail"
    if args.two_press:
        return "twopress"
    if args.no_dialog:
        return "nodialog"
    if args.no_icon:
        return "noicon"
    if args.fs_miss:
        return "fsmiss"
    return "normal"


CHAIN = {
    "normal": "lobby →(点背包) bag →(点维修全部) confirm →(点确定) done →(返回) lobby",
    "allrepaired": "lobby →(点背包) bagfull[**无维修全部**] →(返回) lobby",
    "openfail": "lobby →(点背包＝无反应) lobby → 应停手",
    "twopress": ("lobby →(点背包) bag →(点维修全部＝**不弹窗**) bag2 "
                 "→(再点一次) confirm →(点确定) done →(返回) lobby"),
    "nodialog": ("lobby →(点背包) bag →(点维修全部＝不弹窗) bag2 "
                 "→(再点一次＝还是不弹窗) bag3 → 应停手"),
    "noicon": ("lobby →(点背包) bagnoicon(**图标被抹掉的合成帧**：文字在、图标不在) "
               "→ 图标校验不过 → **零点击**、停手"),
    "fsmiss": ("lobby →(点背包) bag →(点维修全部) fsmiss(**全屏 OCR 读不到「确定」的真机帧**) "
               "→ 按钮带二级 OCR 兜住 →(点确定) done →(返回) lobby"),
    "capped": ("lobby →(点背包) bag →(点维修全部) confirm "
               "→(金额超限 → 点「取消」关掉弹窗) bag → 应停手"),
}


def check_mode(mode, root, max_spend=None, log=print, evid_dir=None):
    """跑一个分支并返回 `problems` 列表（空 = 通过）。证据帧的断言也在这里。"""
    res, inp, _cap = run_mode(mode, root, max_spend=max_spend, log=log, evid_dir=evid_dir)
    problems = []
    capped = (max_spend is not None and max_spend < 6234)
    n_evid = len([f for f in os.listdir(evid_dir)]) if (evid_dir and os.path.isdir(evid_dir)) else 0

    if mode == "allrepaired":
        # 全部满耐久：2 次点击（背包/返回），花费记 0，流程算**成功**
        if not res["ok"]:
            problems.append("流程没走完（failed_at=%s）" % res["failed_at"])
        if len(inp.taps) != 2:
            problems.append("点击次数 %d != 2（背包 + 返回）" % len(inp.taps))
        if res["spent"] != 0:
            problems.append("满耐久分支 spent 应为 0，实为 %s" % res["spent"])
        if not any("没有物品需要维修" in s["note"] for s in res["steps"]):
            problems.append("应有'没有物品需要维修'的说明（别把它当故障）")
    elif mode == "openfail":
        # 点背包没反应 → 必须停手，且**只点过 1 次**，且**留下了证据帧**
        if res["ok"]:
            problems.append("背包没打开却放行了")
        if res["failed_at"] != "open_bag":
            problems.append("failed_at 应为 open_bag，实为 %s" % res["failed_at"])
        if len(inp.taps) != 1:
            problems.append("点击应为 1（只点了背包），实为 %d" % len(inp.taps))
        if evid_dir and n_evid < 1:
            problems.append("失败却**没存帧** → 事后无从复盘（_save 没生效？）")
    elif mode == "twopress":
        # 第 1 次不弹窗、第 2 次才弹 → **必须成功**，且点了 2 次维修全部
        if not res["ok"]:
            problems.append("第 2 次点击已弹出弹窗，却没走完（failed_at=%s）" % res["failed_at"])
        if len(inp.taps) != 5:
            problems.append("点击应为 5（背包+维修全部×2+确定+返回），实为 %d" % len(inp.taps))
        if res["spent"] != 6234:
            problems.append("金额应解析出 6234，实为 %s" % res["spent"])
        if inp.taps[1] != inp.taps[2]:
            problems.append("两次「维修全部」的落点应一致，实为 %s / %s"
                            % (inp.taps[1], inp.taps[2]))
    elif mode == "nodialog":
        # 两次都不弹窗 → **绝不许假装成功**（这正是 17:34 的错）
        if res["ok"]:
            problems.append("两次点「维修全部」都没弹窗，却报告成功 → 又回到 17:34 的错")
        if res["failed_at"] != "repair_no_dialog":
            problems.append("failed_at 应为 repair_no_dialog，实为 %s" % res["failed_at"])
        if len(inp.taps) != 3:
            problems.append("点击应为 3（背包 + 维修全部×2），实为 %d" % len(inp.taps))
        if res["spent"] == 0:
            problems.append("不许把『没修成』记成花费 0（那是旧的静默收尾）")
    elif mode == "noicon":
        # ★ 图标校验不过 → **一个点击都不许发**（推出来的点没被验证过 = 盲点坐标）
        if res["ok"]:
            problems.append("图标校验不过却报告成功")
        if res["failed_at"] != "repair_icon_unverified":
            problems.append("failed_at 应为 repair_icon_unverified，实为 %s" % res["failed_at"])
        if len(inp.taps) != 1:
            problems.append("图标校验不过时**只该点过 1 次**（背包），实为 %d → "
                            "说明它在没有图标的位置**盲点**了" % len(inp.taps))
        if inp.taps and inp.taps[0] != (516, 1027):
            problems.append("那唯一一次点击应是「背包」@(516,1027)，实为 %s" % (inp.taps[0],))
    elif mode == "fsmiss":
        # ★ 这一屏**全屏 OCR 读不到「确定」**（真机 19:24 实录）→ 必须靠按钮带兜住。
        #   断言的关键不只是"走完了"，而是**它到底从哪条路拿到的「确定」**
        #   —— 如果哪天有人把 `_find_confirm` 改成"全屏优先且不回退"，
        #     这条会在 `3_confirm.png` 上继续绿、在这里直接红（那才是我们要的）。
        if not res["ok"]:
            problems.append("全屏读不到「确定」那一屏没走完（failed_at=%s）→ 二级 OCR 没兜住"
                            % res["failed_at"])
        if len(inp.taps) != 4:
            problems.append("点击应为 4（背包+维修全部+确定+返回），实为 %d" % len(inp.taps))
        if res["spent"] != 10386:
            problems.append("金额应解析出 10386（这一帧弹窗上写的数），实为 %s" % res["spent"])
        if not any(1144 <= x <= 1238 and abs(y - 620) <= 40 for x, y in inp.taps):
            problems.append("「确定」必须落在它的 bbox 内（x 1144..1238, y≈620），"
                            "实为 taps=%s" % (inp.taps,))
        if not any("定位=按钮带" in s["note"] for s in res["steps"]):
            problems.append("应从**按钮带**拿到「确定」（日志该写『定位=按钮带』），"
                            "否则说明它走的还是那条手气路")
    elif capped:
        # 金额超限分支：必须在「确定」**之前**停手，并且**把弹窗关掉**
        if res["ok"]:
            problems.append("上限 %s < 6234，却还是点下去了" % max_spend)
        if res["failed_at"] != "spend_cap":
            problems.append("failed_at 应为 spend_cap，实为 %s" % res["failed_at"])
        if len(inp.taps) != 3:
            problems.append("超限时应为 3 次点击（背包/维修全部/取消），实为 %d" % len(inp.taps))
        if res["spent"] != 6234:
            problems.append("金额应解析出 6234，实为 %s" % res["spent"])
        # ★ 上限闸的正确收尾 = **把弹窗关掉**（点「取消」，退路是单击 ESC）——
        #   不关的话界面留在模态态，下次启动什么流程都走不了。
        if (730, 620) not in inp.taps and "esc" not in inp.keys:
            problems.append("弹窗没被关掉 → 界面会留在模态态（taps=%s keys=%s）"
                            % (inp.taps, inp.keys))
    else:
        # 正常分支：4 次点击（背包/维修全部/确定/返回），金额 6234
        if not res["ok"]:
            problems.append("流程没走完（failed_at=%s）" % res["failed_at"])
        if len(inp.taps) != 4:
            problems.append("点击次数 %d != 4" % len(inp.taps))
        if res["spent"] != 6234:
            problems.append("金额解析 = %s（样本是 6234）" % res["spent"])
    return problems, res, inp


def _report(mode, tag, problems, res, inp):
    print()
    print("=== 回放结果（%s / %s）===" % (mode, tag))
    print("ok        = %s" % res["ok"])
    print("failed_at = %s" % res["failed_at"])
    print("spent     = %s" % res["spent"])
    print("reason    = %s" % (res["reason"] or "-"))
    print("taps      = %s" % (inp.taps,))
    if inp.keys:
        print("keys      = %s" % (inp.keys,))
    print("步骤：")
    for s in res["steps"]:
        print("  %s %s%s" % ("✔" if s["ok"] else "✘", s["name"],
                             ("｜" + s["note"]) if s["note"] else ""))
    print()
    if problems:
        print("❌ 回放失败：")
        for p in problems:
            print("   - %s" % p)
    else:
        print("✅ 回放通过（%s）" % tag)


def main():
    ap = argparse.ArgumentParser(description="离线回放「维修物品」（零输入、零成本）")
    ap.add_argument("--max-spend", type=int, default=None,
                    help="透传给 LobbyRepair 的花费上限（默认用 lobby.MAX_SPEND_DEFAULT）")
    ap.add_argument("--all-repaired", action="store_true",
                    help="演「全部满耐久 → 界面没有『维修全部』」的正常分支")
    ap.add_argument("--open-fail", action="store_true",
                    help="演「点背包没反应 → 背包没打开」的失败分支")
    ap.add_argument("--two-press", action="store_true",
                    help="演「第 1 次点维修全部不弹窗、第 2 次才弹」→ 应成功")
    ap.add_argument("--no-dialog", action="store_true",
                    help="演「两次点维修全部都不弹窗」→ 应停手（failed_at=repair_no_dialog）")
    ap.add_argument("--no-icon", action="store_true",
                    help="演「文字在、圆形图标不在」→ 图标校验不过 → **零点击**、停手")
    ap.add_argument("--fs-miss", action="store_true",
                    help="★演「弹窗那一屏**全屏 OCR 读不到确定**」（真机 19:24 实录帧）"
                         "→ 必须靠按钮带二级 OCR 兜住")
    ap.add_argument("--all", action="store_true",
                    help="★一次跑完全部 8 个分支（含 --max-spend 1000 那条）")
    ap.add_argument("--step-timeout", type=float, default=0.5,
                    help="单步等待上限（秒，默认 0.5；真机是 7s，回放只验分支不真等）")
    ap.add_argument("--evid-dir", default=os.path.join("logs", "lobby_repair_replay"),
                    help="证据帧落盘目录（与真机 logs/lobby_repair 分开，默认 %(default)s）")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    def log(msg):
        print(msg, flush=True)

    picked = [a for a in (args.all_repaired, args.open_fail, args.two_press,
                          args.no_dialog, args.no_icon, args.fs_miss) if a]
    if len(picked) > 1:
        ap.error("--all-repaired / --open-fail / --two-press / --no-dialog / --no-icon "
                 "/ --fs-miss 只能选一个")

    if args.all:
        plans = [("normal", None, "4 次点击、金额 6234、收尾回到大厅（**点的是圆形图标**）"),
                 ("allrepaired", None, "2 次点击、花费 0、**没有把它当故障**、收尾回到大厅"),
                 ("openfail", None, "只点 1 次、failed_at=open_bag、停手（且存帧）"),
                 ("capped", 1000, "上限 1000 < 6234 → 关掉弹窗、在「确定」前停手"),
                 ("twopress", None, "第 2 次点击才弹窗 → 成功、5 次点击、金额 6234"),
                 ("nodialog", None, "两次都不弹窗 → **停手**，failed_at=repair_no_dialog"),
                 ("noicon", None, "文字在、图标不在 → **零点击**，failed_at=repair_icon_unverified"),
                 ("fsmiss", None, "全屏读不到「确定」的真机帧 → **按钮带兜住**、金额 10386")]
    else:
        mode = _mode_of(args)
        if mode is None:
            ap.error("--all-repaired 与 --open-fail 不能同时用")
        if mode == "normal" and args.max_spend is not None and args.max_spend < 6234:
            plans = [("normal", args.max_spend, "上限 %d → 关掉弹窗、在「确定」前停手"
                      % args.max_spend)]
        else:
            plans = [(mode, args.max_spend, mode)]

    evid = args.evid_dir or None
    if evid:
        os.makedirs(evid, exist_ok=True)

    print("=== 离线回放 维修物品 ===")
    print("项目根：%s" % root)
    print("证据帧：%s" % (evid or "（不存帧）"))
    print()

    failed = []
    for mode, spend, tag in plans:
        print("-" * 62)
        print("▶ %s ｜ %s" % (mode, tag))
        print("  场景链：%s" % CHAIN[mode])
        problems, res, inp = check_mode(mode, root, max_spend=spend, log=log, evid_dir=evid)
        _report(mode, tag, problems, res, inp)
        if problems:
            failed.append(mode)

    print()
    print("=" * 62)
    if failed:
        print("❌ 共 %d 个分支失败：%s" % (len(failed), "、".join(failed)))
        sys.exit(1)
    print("✅ 全部 %d 个分支通过。" % len(plans))
    print("=" * 62)


if __name__ == "__main__":
    main()
