# -*- coding: utf-8 -*-
"""离线验证 `core/indoor_route.py`：路线加载 + 死胡同识别 + 配置接线（不发任何输入）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import config
from core import indoor_route as ir

print("== ① 路线加载 ==")
wps = ir.load_waypoints()
print(f"  路点数 = {len(wps)}（期望 153）")
print(f"  首点 = {wps[0] if wps else None}  末点 = {wps[-1] if wps else None}")

print("\n== ② 配置接线 ==")
print("  INDOOR_ROUTE =", config.INDOOR_ROUTE)

print("\n== ③ 单例与复位 ==")
r = ir.route()
print("  单例 wps =", len(r.wps), "| idx =", r.idx, "| enabled =", r.enabled)
r.idx = 42
r.reset()
print("  reset 后 idx =", r.idx, "（期望 0）")

print("\n== ④ 死胡同识别（legal_target 在真实室内帧上）==")
from core import capture, indoormap as im
try:
    cap = capture.IpcCapture(config.EMU_ROOT, config.EMU_INSTANCE).connect()
    img = cap.grab()
    cap.close()
    mask, origin = im.walkable(img)
    print(f"  walkable 返回 origin={origin} mask.shape={getattr(mask,'shape',None)}")
    import numpy as np
    print(f"  可走像素占比 = {float(np.asarray(mask).mean())*100:.1f}%")
    # 取路线首点当"想要的靶"，看会不会被吸附或判不可达
    want = (wps[0][0] - origin[0], wps[0][1] - origin[1])
    snap = im.legal_target(mask, want, min_clear=12.0)
    print(f"  路线首点 want={want} → legal_target = {snap}")
    if snap is None:
        print("  ⇒ 判**不可达**（会跳过该点，符合'识别死胡同'设计）")
    elif tuple(snap) == tuple(want):
        print("  ⇒ 可直接走（无需吸附）")
    else:
        import math
        print(f"  ⇒ **吸附**（挪了 {math.dist(snap, want):.0f}px）")
except Exception as e:
    print("  跳过（真机不可用）：", e)
