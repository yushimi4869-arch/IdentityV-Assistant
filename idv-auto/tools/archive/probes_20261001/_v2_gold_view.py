# -*- coding: utf-8 -*-
"""真金盘检测器候选：形状约束 + 白竖条。并对 16 个样本出带十字的联络表供人眼核对。
另外做「全览 / 我的位置」判别实验：右下角两个按钮区 patch 统计。
监督标签：
  =全览= 路线指引.png / 路线指引V2.png / 路线指引原图&随机箱子样本1.png
        / 随机箱子样本2/3/4/5.png / 附加：特殊区域雕像交互位置(全览模式）.png
  =我的位置= 附加：特殊区域雕像交互位置.png
  =非地图= 01/02/03a/03b/04/05
"""
import cv2, numpy as np, os, sys, json, glob

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = r"C:\Users\user\Documents\MuMu共享文件夹\Screenshots\随机箱子位置&路线指引样本"
OUT = os.path.join(ROOT, "logs", "route_guide")
sys.path.insert(0, ROOT)
from core import hud
from config import MAP_UI

def load(p):
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

def gold_shaped(img, wmin=5, wmax=30):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    b = hud.MAP_PLAYER_BAND
    m = ((H >= b["hue"][0]) & (H <= b["hue"][1]) & (S >= b["sat_min"]) & (V >= b["val_min"])).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, lab, st, ce = cv2.connectedComponentsWithStats(m, 8)
    res = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        ar = w / float(h)
        if not (0.5 <= ar <= 2.0):
            continue
        if not (wmin <= w <= wmax and wmin <= h <= wmax):
            continue
        # 白竖条：该 bbox 内 S<70 & V>170
        sub_s = S[y:y + h, x:x + w]
        sub_v = V[y:y + h, x:x + w]
        white = int(((sub_s < 70) & (sub_v > 170)).sum())
        res.append(dict(area=int(a), bbox=[int(x), int(y), int(w), int(h)],
                        ar=round(ar, 2), fill=round(a / float(w * h), 2),
                        white=white, cx=float(ce[i][0]), cy=float(ce[i][1])))
    res.sort(key=lambda d: (-d["white"], -d["area"]))
    return res

def patch(img, pt, r=16):
    x, y = pt
    p = img[max(0, y - r):y + r, max(0, x - r):x + r]
    if p.size == 0:
        return None
    hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
    return dict(mean_v=round(float(p.mean()), 1),
                max_v=int(p.max()), mean_s=round(float(hsv[..., 1].mean()), 1),
                p90_v=int(np.percentile(p, 90)))

FULLVIEW = tuple(MAP_UI["fullview"])
MYLOC = tuple(MAP_UI["my_location"])
print("fullview btn =", FULLVIEW, " my_location btn =", MYLOC)

LAB = {
    "路线指引.png": "全览", "路线指引V2.png": "全览",
    "路线指引原图&随机箱子样本1.png": "全览",
    "随机箱子样本2（新手局只会刷两个大箱子）.png": "全览",
    "随机箱子样本3.png": "全览", "随机箱子样本4-概率刷新宝藏房4个箱子-但是概率很低不用考虑.png": "全览",
    "随机箱子样本5.png": "全览",
    "附加：特殊区域雕像交互位置(全览模式）.png": "全览",
    "附加：特殊区域雕像交互位置.png": "我的位置",
}

rep, tiles = {}, []
for f in sorted(glob.glob(os.path.join(DIR, "*.png"))):
    nm = os.path.basename(f)
    img = load(f)
    g = gold_shaped(img)
    pf, pm = patch(img, FULLVIEW), patch(img, MYLOC)
    rep[nm] = dict(label=LAB.get(nm, "非地图"), gold=g, fv_btn=pf, ml_btn=pm)
    print("=" * 80)
    print("%-46s [%s]" % (nm[:46], LAB.get(nm, "非地图")))
    print("   全览按钮 patch:", pf, "| 我的位置按钮 patch:", pm)
    if g:
        for c in g[:5]:
            print("   gold area=%4d bbox=%-20s fill=%.2f white=%3d @(%.0f,%.0f)"
                  % (c["area"], str(c["bbox"]), c["fill"], c["white"], c["cx"], c["cy"]))
    else:
        print("   gold: none")
    # 联络表：以最可能金盘为中心裁 120px
    if g:
        cx, cy = int(g[0]["cx"]), int(g[0]["cy"])
        x1, y1 = max(0, cx - 60), max(0, cy - 60)
        t = img[y1:y1 + 120, x1:x1 + 120].copy()
        cv2.drawMarker(t, (cx - x1, cy - y1), (0, 0, 255), cv2.MARKER_CROSS, 23, 1)
        cv2.putText(t, "%d/%d w%d" % (g[0]["area"], g[0]["white"], g[0]["bbox"][2]),
                    (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 0, 255), 1)
        t = cv2.resize(t, (240, 240), interpolation=cv2.INTER_NEAREST)
        cv2.putText(t, nm[:16], (2, 236), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
        tiles.append(t)

json.dump(rep, open(os.path.join(OUT, "v2_gold_view.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)

# 联络表
cols = 5
rows = (len(tiles) + cols - 1) // cols
sheet = np.zeros((rows * 240, cols * 240, 3), np.uint8)
for i, t in enumerate(tiles):
    r, c = divmod(i, cols)
    sheet[r * 240:(r + 1) * 240, c * 240:(c + 1) * 240] = t
cv2.imwrite(os.path.join(OUT, "v2_gold_view_sheet.png"), sheet)
print("\nsaved v2_gold_view.json / v2_gold_view_sheet.png  tiles=%d" % len(tiles))
