# -*- coding: utf-8 -*-
"""验证新落地的 `MapReader.view()` / `player()` / `heading()` 在真样本上的表现。

监督标签（用户给的 16 张）：
  全览     = 路线指引 / 路线指引V2 / 样本1~5 / 附加(全览模式)  + 真机 N1/N2
  我的位置 = 附加(我的位置)
  非地图   = 01~05 解锁步骤 6 张
"""
import cv2
import numpy as np
import os
import sys
import json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
sys.path.insert(0, ROOT)
from core import hud                                    # noqa: E402

LAB = {
    "路线指引.png": "fullview", "路线指引V2.png": "fullview",
    "路线指引原图&随机箱子样本1.png": "fullview",
    "随机箱子样本2（新手局只会刷两个大箱子）.png": "fullview",
    "随机箱子样本3.png": "fullview",
    "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png": "fullview",
    "随机箱子样本5.png": "fullview",
    "附加：特殊区域雕像交互位置(全览模式）.png": "fullview",
    "附加：特殊区域雕像交互位置.png": "myloc",
    "MuMu-20261001-191358-359.png": "fullview",
    "MuMu-20261001-191811-731.png": "fullview",
    "01特殊区域解锁步骤-到雕像旁按下交互键.png": None,
    "02特殊区域解锁步骤-如果识别到背包已满的情况.png": None,
    "03特殊区域解锁步骤-背包已满分支-按下TAB键查看仓库价值最低物品-长按对应物品拖出仓库即可丢弃-做完这步记得按一次Esc退出多余弹窗.png": None,
    "03特殊区域解锁步骤-背包已满分支-按下TAB键查看仓库价值最低物品.png": None,
    "04特殊区域解锁步骤-共通步骤-F交互等外圈转一圈.png": None,
    "05特殊区域解锁步骤-成功解锁-往前走几步后打开G-如果没刷宝箱就走-刷了宝箱就去开.png": None,
}
EXPECT_HEAD = {"N1": -41, "N2": -52, "S1": -45, "S2": -52, "S3": -48,
               "S5": -36, "X4": -15, "附加：特殊区域雕像交互位置.png": -145}
SHORT = {"MuMu-20261001-191358-359.png": "N1", "MuMu-20261001-191811-731.png": "N2",
         "路线指引原图&随机箱子样本1.png": "S1",
         "随机箱子样本2（新手局只会刷两个大箱子）.png": "S2",
         "随机箱子样本3.png": "S3", "随机箱子样本5.png": "S5",
         "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png": "X4",
         "附加：特殊区域雕像交互位置.png": "X2"}


def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


mr = hud.MapReader()
ok = bad = 0
print("=" * 100)
print("%-40s %-9s %-9s %-22s %s" % ("文件", "标签", "view()", "player", "heading"))
head_err = []
for nm in sorted(os.listdir(DIR)):
    if not nm.lower().endswith(".png"):
        continue
    p = os.path.join(DIR, nm)
    img = load(p)
    d = mr.read(img)
    exp = LAB.get(nm, "?")
    v = d["view"]
    if exp is None:
        verdict = "OK" if not d["found"] else "!! 闸误命中 %.3f" % d["score"]
    else:
        verdict = "OK" if v == exp else "!! 期望 %s 得到 %s" % (exp, v)
    if verdict == "OK":
        ok += 1
    else:
        bad += 1
    pl = d["player"]
    print("%-40s %-9s %-9s %-22s %s   %s"
          % (nm[:38], exp, v, (pl["center"], pl["area"]) if pl else None,
             ("%+.1f" % d["heading"]) if d["heading"] is not None else "None", verdict))
    tag = SHORT.get(nm)
    if tag and tag in EXPECT_HEAD and d["heading"] is not None:
        e = EXPECT_HEAD[tag]
        err = abs((d["heading"] - e + 180) % 360 - 180)
        head_err.append((tag, d["heading"], e, err))

print("=" * 100)
print("视图判别: %d OK / %d 错" % (ok, bad))
print("\n朝向复现（与 _v2_polar.py 的独立实现比）:")
for tag, got, exp, err in head_err:
    print("   %-4s read()=%+7.1f  标定=%+7.1f  偏差 %.1f°  %s"
          % (tag, got, exp, err, "OK" if err <= 6 else "!! 差太多"))
