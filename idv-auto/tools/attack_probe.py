# -*- coding: utf-8 -*-
"""攻击等效性探针：验证「绑到鼠标左键的动作，能不能用 IPC 触摸手势等效触发」。

为什么必须做 A/B 对照：
    单看"点击后的画面"没有意义 —— 场景本身一直在动（风、树叶、怪、粒子）。
    必须和不点击的那一段比，才能说"这一下点击产生了额外的东西"。
    A 段 = 不点击，连抓 N 帧 → 自然变化的基线
    B 段 = 点一下，立刻连抓 N 帧 → 若攻击触发，会出现明显高于基线的峰值

⚠️ 会发出真实输入（触摸点击 / 拖动）。
用法：
    $PY tools/attack_probe.py --x 960 --y 450
    $PY tools/attack_probe.py --x 1500 --y 700 --n 40

★★ 2026-09-29 新增 `--mode drag`（用户真机反馈「**角色真的在挥武器**」）：
    症状：`FollowLine` 的伺服微调走 `core/motion.KeyMotion.turn(dx)`，
          `TURN_PX_PER_CMD=120` × servo `cmd≈-0.11` ⇒ **dx≈-13px**；
          `IpcInput.drag` 把这 13px 拆成 7 点、耗时 260~620ms
          ⇒ 在触屏判定里**低于 click/drag 的 slop** ⇒ 游戏读成"点一下"
          ⇒ **无鼠标模式下 = 鼠标左键 = 挥刀**（`IDV_KEYS["attack"]="mouse_left"`）。
    要证/证伪的就是这条：**小幅慢拖 = 会不会挥刀**，大幅快拖 = 会不会挥刀。
        $PY tools/attack_probe.py --mode drag --x 1400 --y 540 --dx 13     # 复刻跟线微调
        $PY tools/attack_probe.py --mode drag --x 1400 --y 540 --dx 350    # 大扫描（turn_px=180×2）
    判定口径与 `--mode tap` 完全一致（B 峰值 ≥3% 且 B/A ≥2.5 → 会触发攻击）。
"""
import argparse
import os
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config                                                  # noqa: E402
from core import capture, input as idv_input, percept          # noqa: E402


def burst(cap, n, tmax, out_dir=None, tag=""):
    """连抓 n 帧（最多 tmax 秒）。**必须 copy** —— IPC 复用同一块 buffer，
    不复制的话 list 里全是最后一帧的引用。"""
    frames = []
    t0 = time.perf_counter()
    while len(frames) < n and (time.perf_counter() - t0) < tmax:
        f = cap.grab()
        frames.append(f.copy() if f is not None else None)
    frames = [f for f in frames if f is not None]
    el = time.perf_counter() - t0
    if out_dir and frames:
        import core.vision as vision
        for i in (0, len(frames) // 2, len(frames) - 1):
            vision.save_png(os.path.join(out_dir, f"{tag}_{i:03d}.png"), frames[i])
    return frames, el


def diff_curve(frames, base):
    """每帧相对基线的变化像素占比。"""
    out = []
    for f in frames:
        d = cv2.absdiff(f, base).max(axis=2)
        out.append(float((d > 30).mean()))
    return np.array(out)


def main():
    ap = argparse.ArgumentParser(description="攻击等效性探针（A/B 对照）")
    ap.add_argument("--x", type=int, default=960)
    ap.add_argument("--y", type=int, default=450)
    ap.add_argument("--mode", choices=("tap", "drag"), default="tap",
                    help="tap = 触摸点击（旧行为，默认）；drag = 触摸拖动（验转向会不会挥刀）")
    ap.add_argument("--dx", type=int, default=13,
                    help="drag 模式的水平位移（px）。13=复刻跟线伺服；350=复刻大扫描")
    ap.add_argument("--ms", type=int, default=None,
                    help="drag 模式的总时长（ms）。None=走 humanize 的 260~620ms")
    ap.add_argument("--n", type=int, default=30, help="每段抓多少帧")
    ap.add_argument("--inst", type=int, default=config.EMU_INSTANCE)
    ap.add_argument("--emu", default=config.EMU_ROOT)
    ap.add_argument("--out", default="logs/attackprobe")
    a = ap.parse_args()

    out = os.path.join(ROOT, a.out)
    os.makedirs(out, exist_ok=True)
    cap = inp = None
    try:
        cap = capture.IpcCapture(a.emu, a.inst).connect()
        f0 = cap.grab()
        pp = percept.Perception(f0)
        print(f"实例 {a.inst} {cap.width}x{cap.height} | "
              f"HUD亮点={pp.hud_bright} (局内应 >50) | 感知: {pp.summary()}")

        base = median_of([cap.grab().copy() for _ in range(5)])
        import core.vision as vision
        vision.save_png(os.path.join(out, "base.png"), base)

        # ---- A 段：不点击 ----
        fa, ta = burst(cap, a.n, 3.0)
        ca = diff_curve(fa, base)
        print(f"\n[A 段 不点击] {len(fa)} 帧 / {ta * 1000:.0f}ms "
              f"({len(fa) / max(ta, 1e-6):.0f} FPS)")
        print(f"   变化占比: 中位 {np.median(ca) * 100:.2f}%  最大 {ca.max() * 100:.2f}%")

        # ★ 重建基线：用 A 段**末尾**几帧做 B 段的基线。
        #   否则 B 段因为"离初始基线更远"而天然数字更大 —— 那是时间流逝，不是攻击。
        base = median_of(fa[-5:]) if len(fa) >= 5 else base

        # ---- 发手势（tap = 旧行为；drag = 与 motion.turn 一字不差地复刻）----
        inp = idv_input.IpcInput(cap)
        if a.mode == "tap":
            print(f"\n[手势] tap ({a.x},{a.y})")
            inp.tap(a.x, a.y, human=False)
        else:
            # ★ 复刻 `core/motion.py::KeyMotion.turn(dx)`：`human=False` ⇒ 仅 2 个点；
            #   `total_ms = min(450, 150 + |dx|)` —— 与真机转向的收发完全一致
            #   （不然测的是"贝塞尔 7 点慢拖"，不等于线上真正发的那一下）。
            ms = a.ms if a.ms is not None else min(450, 150 + abs(a.dx))
            print(f"\n[手势] drag ({a.x},{a.y}) → ({a.x + a.dx},{a.y})"
                  f"  dx={a.dx}px  {ms}ms")
            inp.drag((a.x, a.y), (a.x + a.dx, a.y), total_ms=ms, human=False)

        # ---- B 段：手势之后立刻连抓 ----
        fb, tb = burst(cap, a.n, 3.0, out, "b")
        cb = diff_curve(fb, base)
        print(f"[B 段 手势后] {len(fb)} 帧 / {tb * 1000:.0f}ms "
              f"({len(fb) / max(tb, 1e-6):.0f} FPS)")
        print(f"   变化占比: 中位 {np.median(cb) * 100:.2f}%  最大 {cb.max() * 100:.2f}%")

        # ---- 判定：tap 模式同时就是「鼠标模式探测器」；drag 模式判「这一下拖动会不会挥刀」----
        # 实测分野（2026-09-27，同一台机同一场景）：
        #   无鼠标模式：点击触发攻击 → B 峰值 8.07~9.19%，A 峰值 0.88%  → B/A = 10.4
        #   有鼠标模式：点击无效       → B 峰值 0.98~1.25%，A 峰值 0.75~0.88% → B/A = 1.2~1.6
        # → 阈值取 **B 峰值 ≥3% 且 B/A ≥2.5** 判为"触发了攻击"；空档两侧余量都很大。
        # 为什么只能"试"：鼠标指针是 **Windows 窗口光标，不渲染进 IPC 画面** ——
        #   拿"无鼠标/有鼠标"两张样本做全屏白色结构比对，候选数为 0，画面里根本没有它。
        print("\n===== 判定 =====")
        print(f"  模式 {a.mode}" + (f"  dx={a.dx}px" if a.mode == "drag" else "")
              + f"   A 最大 {ca.max() * 100:6.2f}%   B 最大 {cb.max() * 100:6.2f}%")
        ratio = cb.max() / max(ca.max(), 1e-9)
        print(f"  B/A 峰值比 = {ratio:.2f}")
        ok = (cb.max() >= 0.03 and ratio >= 2.5)
        if a.mode == "tap":
            if ok:
                print("  => 【无鼠标模式】点击触发了攻击 ✔ —— 自动化可以正常工作。")
            else:
                print("  => 【有鼠标模式（或点击无效）】没有检测到攻击反馈 ✗")
                print("     若你确信位置/时机没问题，那就是模拟器处在**有鼠标模式**：")
                print("     请到 MuMu 窗口上按 * ` / ~ 键 * 切到无鼠标模式。")
                print("     ⚠️ 这个切换 **IPC 做不到** —— IPC 的键只能进游戏键位映射引擎，")
                print("        碰不到 MuMu 客户端窗口的宿主热键（已实测发 ~ 无任何切换迹象）。")
        else:
            # ★ 这就是「跟线微调 dx≈13px 会不会挥刀」的正面回答。
            if ok:
                print(f"  => 【这一下 dx={a.dx}px 拖动**会挥刀**】")
                print("     ⇒ 与「角色真的在挥武器」吻合：小位移慢拖被触屏判定当成 click。")
                print("     修法方向：把转向手势做成**明确的 swipe**（拉大位移/提速），"
                      "或改走键盘映射的视角键（不吃触摸就碰不到左键）。")
            else:
                print(f"  => 【这一下 dx={a.dx}px 拖动**不会挥刀**】（被正确识别成 swipe）")
                print("     ⇒ 那挥刀就来自别的通道：再看 --mode tap（启动探测/嗅盒/UI 点击）。")
        print("  （代价说明：无鼠标模式下这次探测会真的挥一刀，无害。）")

        # 峰值帧对比图
        if len(fb):
            bi = int(np.argmax(cb))
            import core.vision as vision
            vision.save_png(os.path.join(out, "peak.png"), fb[bi])
            print(f"\n  B 段峰值帧 -> {a.out}/peak.png（idx={bi}, "
                  f"变化 {cb[bi] * 100:.2f}%）")
        print(f"  曲线：A={np.round(ca * 100, 2).tolist()}")
        print(f"        B={np.round(cb * 100, 2).tolist()}")
        return 0
    except Exception as e:
        print(f"[FAIL] {type(e).__name__}: {e}")
        return 1
    finally:
        if inp:
            inp.close()
        if cap:
            cap.close()


def median_of(frames):
    st = np.stack([f.astype(np.float32) for f in frames])
    return np.median(st, axis=0).astype(np.uint8)


if __name__ == "__main__":
    sys.exit(main())
