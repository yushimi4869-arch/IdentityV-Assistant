# -*- coding: utf-8 -*-
"""Bug D 诊断：标定向量语义 vs 真机实际位移的离线对照（2026-10-21 凌晨）。

输入：s37/s38 两局的 EntryNode 标定向量 + 日志里的 (按键组合, 实际位移) 样本。
判定：每个样本算「标定预测方向 vs 实际位移方向」的夹角；再看 x 镜像后是否更贴合
（_s38 假说：标定读数在 x 轴上整体镜像 ⇒ 按左走成右）。
只读数据不改核心（node_nav 是进楼关键路径，夜间纪律：量化先行）。
"""
import math

SAMPLES = [
    # (局, vec_w, vec_d, 按键, 位移Δ)  —— 位移从日志玩家标记差提取
    ("s37", (31.0, 24.0), (-22.0, 31.0), "a+s", (12.0, -59.0)),   # 00:26:11→16
    ("s37", (31.0, 24.0), (-22.0, 31.0), "w",   (20.0, -6.0)),    # 00:31 附近按 w 段
    ("s38", (-32.0, 20.0), (-21.0, -20.0), "d+s", (54.0, 0.0)),   # 00:49:18→25
    ("s38", (-32.0, 20.0), (-21.0, -20.0), "d",   (35.0, 3.0)),   # 00:59:48→51
    ("s38", (-32.0, 20.0), (-21.0, -20.0), "d+w", (179.0, 154.0)),  # 点91 全程(混合,粗)
    ("s39", (-31.0, 20.0), (-22.0, -20.0), "d+s", (54.0, 0.0)),   # 01:28:41→46
    ("s40", (9.0, -20.0), (20.0, 9.0), "a+w", (-13.0, -9.0)),     # 01:45:03→08（本局初标定）
    ("s41", (-34.0, 15.0), (-19.0, -28.0), "d+s", (54.0, 0.0)),   # 01:54:58→01:55:03
]

# ★ W-x 符号统计（2026-10-21 凌晨 5 局收敛观察）：正常局 W.x>0（31/38/33），
#   反向局 W.x<0（-32/-31/-34）——出生朝向随机假说下的 4:0 反差。
#   若入口朝向固定，W 方向应固定 ⇒ 反差指向「标定读数链在某些条件下 x 翻转」。
WX_SIGN = [
    ("s35", (33.0, 23.0), "正常"), ("s37", (31.0, 24.0), "正常"),
    ("s38", (-32.0, 20.0), "反向"), ("s39", (-31.0, 20.0), "反向"),
    ("s40", (9.0, -20.0), "反向"), ("s41", (-34.0, 15.0), "反向"),
]


def norm(v):
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 0 else (0.0, 0.0)


def ang(a, b):
    na, nb = norm(a), norm(b)
    c = max(-1.0, min(1.0, na[0] * nb[0] + na[1] * nb[1]))
    return math.degrees(math.acos(c))


def combo_dir(w, d, keys):
    fx = 1 if "w" in keys else (-1 if "s" in keys else 0)
    sx = 1 if "d" in keys else (-1 if "a" in keys else 0)
    return (fx * w[0] + sx * d[0], fx * w[1] + sx * d[1])


def mirror_x(v):
    return (-v[0], v[1])


for rnd, w, d, keys, actual in SAMPLES:
    pred = combo_dir(w, d, keys)
    if math.hypot(*pred) < 1e-6:
        print("%s %s: 组合方向为 0（跳过）" % (rnd, keys))
        continue
    a_direct = ang(pred, actual)
    a_mirror = ang(mirror_x(pred), actual)
    verdict = "镜像贴合" if a_mirror < a_direct - 15 else ("正常" if a_direct < 30 else "可疑")
    print("%s %-3s 标定预测%s 实际%s 直接夹角 %5.1f° | x镜像后 %5.1f° ⇒ %s"
          % (rnd, keys, tuple(round(x) for x in pred),
             tuple(round(x) for x in actual), a_direct, a_mirror, verdict))

print("\n── W.x 符号统计（6 局）──")
for rnd, w, tag in WX_SIGN:
    print("%s W=%s x%+.0f ⇒ %s" % (rnd, w, w[0], tag))
nx_pos = sum(1 for _, w, t in WX_SIGN if w[0] > 0)
nx_neg = sum(1 for _, w, t in WX_SIGN if w[0] < 0)
print("x>0 %d 局（s35/s37/s40）｜ x<0 %d 局（s38/s39/s41）" % (nx_pos, nx_neg))
print("⚠️ 符号判据被 s40 打破（x=+9 仍反向）⇒ 不是简单符号位。")
print("⚠️ 真线索：s38/s39/s41 的反向向量三胞胎 W≈(-32,20)/(-31,20)/(-34,15)——")
print("   与正常局 W≈(32,23)/(31,24) 呈 **x 精确镜像、y 同向**（非 P0/P1 交换，那只换顺序不镜像）。")
print("   嫌疑收敛：标定探针的两次开图读数落在**不同视图坐标系**（myloc 跟随朝向 vs fullview 世界系）")
print("   ⇒ x 分量在两坐标系间的镜像差。待用户在线验证（标定时锁定视图/或标定后闭环验证）。")
