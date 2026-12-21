# -*- coding: utf-8 -*-
"""3D 区域识别：关图（3D 画面）→ 「我在哪个区域」（绿 0~7 / 红 0~8）。

━━ 为什么需要它（2026-10-04 用户提议 + 真机实锤）━━
`EntryNode` 靠**两个全局锚点**（右墙双门形 + 喷泉上弧）定位，真机 `logs/_q2.stdout.log`：
    「同帧入口定位失败：右墙双门形 响应 0.468 < 0.900」→ 节点失败
⇒ 中途接管/角色不在锚点附近时，**全局锚点直接崩**。用户的区域编号图给了新思路：
    **先认出"我在哪个区域"，再用该区域的知识**（路点/走向/产出点）。
而且刚进楼时地图只探开一小块（`pngshots/regions/红色区域0-刚进室内大厅门-全览.png`），
**全图匹配行不通** ⇒ 用**关图 3D 画面**识别（更早、更可靠）。

━━ 方法 ━━
HSV 直方图（H×S 二维 + V 一维）+ 余弦相似度，取最相近的区域原型。
基线精度 **85.7%（24/28，留一法）** —— 见 `tools/verify_region_id.py`。
已知混淆：绿4(已解锁特殊区域) ↔ 绿7；红0(雕像近距离) ↔ 绿0
⇒ 识别绿 4 用「特殊可交互雕像」那张（未解锁状态，识别正确）。

用法：
    python tools/verify_region_id.py          # 看各区域的识别精度
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

#: 样本目录 —— **优先用入库的精简集**（`pngshots/` 被 .gitignore 忽略，
#: 完整样本只在用户本地；入库集每区域 ≤2 张，够钉子跑精度下限）。
SAMPLES_DIR = os.path.join(ROOT, "templates", "region_samples")
_FULL_DIR = os.path.join(ROOT, "pngshots", "regions")

#: 区域 ID（与用户的区域编号图一致）
REGION_IDS = ("绿0", "绿1", "绿2", "绿3", "绿4", "绿5", "绿6", "绿7",
              "红0", "红1", "红2", "红3", "红4", "红5", "红6", "红7", "红8")

#: 文件名前缀 → 区域 ID
_PREFIX = {
    "绿色区域0": "绿0", "绿色区域1": "绿1", "绿色区域2": "绿2", "绿色区域3": "绿3",
    "绿色区域4": "绿4", "绿色区域5": "绿5", "绿色区域6": "绿6", "绿色区域7": "绿7",
    "红色区域0": "红0", "红色区域1": "红1", "红色区域2": "红2", "红色区域3": "红3",
    "红色区域4": "红4", "红色区域5": "红5", "红色区域6": "红6", "红色区域7": "红7",
    "红色区域8": "红8",
}

#: 只取「关图 3D 画面」样本（排除全览图/标注图，那些是开图）
_TAG_OK = ("未开地图", "未开启地图", "关掉地图")


def imreadp(p):
    """按字节读图 —— 中文路径下 `cv2.imread` 会返回 None。"""
    return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)


def feat(img):
    """HSV 直方图特征（H×S 二维 + V 一维），归一化后拼接。

    只取中间 60%（裁掉 HUD/血条/按键提示），否则 UI 会污染特征。
    """
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    h, w = hsv.shape[:2]
    roi = hsv[int(h * 0.15):int(h * 0.85), int(w * 0.15):int(w * 0.85)]
    hs = cv2.calcHist([roi], [0, 1], None, [24, 16], [0, 180, 0, 256])
    v = cv2.calcHist([roi], [2], None, [16], [0, 256])
    hs = cv2.normalize(hs, None).flatten()
    v = cv2.normalize(v, None).flatten()
    return np.concatenate([hs * 0.7, v * 0.3])


def cosine(a, b):
    """余弦相似度（纯函数，钉子测它）。"""
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def pick_best(f, protos):
    """取最相似的区域（纯函数，钉子测它）。

    `protos` = `{区域ID: 特征}`；返回 `(区域ID, 相似度)`，空表时返回 `(None, 0.0)`。
    """
    best, best_d = None, -1.0
    for k, pv in (protos or {}).items():
        d = cosine(f, pv)
        if d > best_d:
            best_d, best = d, k
    return (best, best_d) if best is not None else (None, 0.0)


class RegionRecognizer:
    """3D 区域识别器：加载样本 → 建原型 → 识别新图。

    ⚠️ 构造成本低（只算直方图，几十毫秒），可跨局复用。
    """

    def __init__(self, samples_dir=SAMPLES_DIR):
        self.samples_dir = samples_dir
        self.protos = {}
        self.counts = {}
        self._build()

    def _build(self):
        groups = {}
        for f in sorted(os.listdir(self.samples_dir)):
            if not f.endswith(".png"):
                continue
            if not any(t in f for t in _TAG_OK):
                continue
            rid = None
            for pre, k in _PREFIX.items():
                if f.startswith(pre):
                    rid = k
                    break
            if rid:
                groups.setdefault(rid, []).append(os.path.join(self.samples_dir, f))
        for rid, files in groups.items():
            fs = []
            for p in files:
                img = imreadp(p)
                if img is not None:
                    fs.append(feat(img))
            if fs:
                self.protos[rid] = np.mean(fs, axis=0)
                self.counts[rid] = len(fs)

    def identify(self, img):
        """识别一帧（BGR）→ `(区域ID, 相似度)`。认不出给 `(None, 0.0)`。"""
        if img is None or not self.protos:
            return (None, 0.0)
        return pick_best(feat(img), self.protos)
