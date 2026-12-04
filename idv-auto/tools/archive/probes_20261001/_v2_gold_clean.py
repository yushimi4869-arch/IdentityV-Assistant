# -*- coding: utf-8 -*-
"""金盘检测加入形状约束后，重跑 16 个样本，得到干净的「金色小目标」清单。
形状约束依据 (1261,588) 反例：用户标注黄线 bbox=(1201,586,120,5) w/h=24，fill=0.99。
真金盘 (1072,772)：约 11x14，w/h≈0.8。
另需排除金色文字（"大概率刷新"/"新手难度"等），它们 bbox 多为 w>=40,h<=16 的扁条。
"""
import cv2, numpy as np, os, sys, json, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def gold_candidates(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    band = hud.MAP_PLAYER_BAND
    m = ((H >= band["hue"][0]) & (H <= band["hue"][1]) &
         (S >= band["sat_min"]) & (V >= band["val_min"])).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        ar = w / float(h)
        out.append(dict(area=int(a), bbox=[int(x), int(y), int(w), int(h)],
                        ar=round(ar, 2), fill=round(a / float(w * h), 2),
                        cx=round(float(cent[i][0]), 1), cy=round(float(cent[i][1]), 1),
                        # 形状门槛：近方形 + 短边 <=20（真金盘 11~15）
                        shaped=bool(0.5 <= ar <= 2.0 and 6 <= min(w, h) <= 22 and max(w, h) <= 26)))
    out.sort(key=lambda d: -d["area"])
    return out

files = sorted(glob.glob(os.path.join(DIR, "*.png")))
rep = {}
for f in files:
    img = load(f)
    cands = gold_candidates(img)
    shaped = [c for c in cands if c["shaped"]]
    rep[os.path.basename(f)] = dict(shape=img.shape, n_cand=len(cands),
                                    shaped=shaped, top=cands[:6])
    print("=" * 78)
    print(os.path.basename(f), img.shape, " 候选=%d 形状合格=%d" % (len(cands), len(shaped)))
    for c in shaped:
        print("   [真金盘候选] area=%4d bbox=%s ar=%.2f fill=%.2f @(%.0f,%.0f)"
              % (c["area"], c["bbox"], c["ar"], c["fill"], c["cx"], c["cy"]))
    for c in cands[:6]:
        tag = "OK " if c["shaped"] else "剔除"
        print("   %s area=%5d bbox=%-22s ar=%5.2f fill=%.2f @(%.0f,%.0f)"
              % (tag, c["area"], str(c["bbox"]), c["ar"], c["fill"], c["cx"], c["cy"]))

json.dump(rep, open(os.path.join(OUT, "v2_gold_clean.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("\nsaved v2_gold_clean.json")
