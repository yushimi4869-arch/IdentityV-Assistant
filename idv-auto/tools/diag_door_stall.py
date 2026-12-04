# -*- coding: utf-8 -*-
"""门卡点取证：离线重放 s36 帧的 hud_present + DoorPromptReader 读数链。"""
import cv2
import sys

sys.path.insert(0, r"D:\IDV-auto")
from core import hud  # noqa: E402

FRAMES = [
    r"D:\IDV-auto\logs\_s36_frames\frame_00110.png",  # 23:21:57.4 点49卡住前
    r"D:\IDV-auto\logs\_s36_frames\frame_00111.png",  # 23:22:07.5 giveup后7s
    r"D:\IDV-auto\logs\_s36_frames\frame_00118.png",  # 23:22:24.0 点52卡住前
    r"D:\IDV-auto\logs\_s36_frames\frame_00119.png",  # 23:22:33.7 结算前
]

reader = hud.DoorPromptReader()
for path in FRAMES:
    img = cv2.imdecode(
        cv2.imread.__self__.imread(path) if False else None, 1) if False else None
    img = cv2.imread(path)
    if img is None:
        print(path, "READ FAIL")
        continue
    ref = hud.hud_ref(img)
    hp = hud.hud_present(img)
    out = None
    try:
        out = reader.read(img)
    except Exception as e:  # noqa: BLE001
        out = "EXC:%s" % e
    name = path.rsplit("\\", 1)[-1]
    print("%s hud_ref=%.1f hud_present=%s bubble=%s" % (name, ref if ref is not None else -1, hp, out))
