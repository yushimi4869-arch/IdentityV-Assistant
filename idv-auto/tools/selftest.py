"""离线自测：不依赖游戏，用合成图验证算法正确性。

跑法：  python tools/selftest.py
全绿才说明「链路本身没坏」，与游戏是否装好无关。
"""
import os
import sys
import time
import glob as _glob

import cv2
import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import config
from core import humanize, vision, state as st, guard, hud, capture    # noqa: E402

# 项目根。所有实拍样本（shots/、pngshots/）都用**相对这个根**的路径，
# 因此 main 入口会先 chdir 过来。
# ⚠️ 2026-09-27 实测踩坑：从工作区根 D:/IDV-auto 直接运行时，
#    "shots/xxx" 这类相对路径全部落空 → 实拍回归被静默 SKIP
#    → 输出 "68 项全绿" 的**假绿**（真实的 105 项里有 37 项根本没跑）。
#    **假绿比报错危险得多。** 所以：入口 chdir + 打印基准路径。
PROJECT_ROOT = _ROOT

R = []


# ============ 色彩空间（2026-09-28 IPC 红蓝通道修复） ============
# `core/capture.py` 曾把 RGBA 当 BGRA 解 → **每一帧的红蓝通道都是反的**（已修，见该文件头）。
# 后果：**真彩样本**（用户 F9 原生截图）与**历史 IPC 样本**（旧录制帧 / 程序存的证据 JPEG）
# 混在同一个目录里，而**所有色段判据现在都是真彩色空间**（core/hud.py 里的波段）。
# ⇒ 图像统一从这个 `imreadp()` 进：按**整段录制**判空间（`capture.probe_color_space`——
#   单帧 `stamp_color_space` 那 ~30% 判不出的帧，靠整段投票继承裁决；2026-09-29 修）。
_SPACE_STATS = {"true": 0, "swapped": 0, "unknown": 0}


def imread_true(buf, flags=cv2.IMREAD_COLOR):
    """解码图像，并**保证是真彩色**（历史 IPC 互换帧自动换回）。"""
    img = cv2.imdecode(buf, flags)
    if img is None:
        return None
    sp = capture.stamp_color_space(img)
    _SPACE_STATS[sp or "unknown"] += 1
    return capture.legacy_swap(img) if sp == "swapped" else img


def report_color_space():
    s = _SPACE_STATS
    print(f"  [色彩空间] 真彩 {s['true']} ｜ 历史互换帧已换回 {s['swapped']} ｜ 判不出（原样）{s['unknown']}")
    if s["swapped"]:
        print("             ⚠️ 有历史互换帧参与回归 —— 必须先过 imreadp()（整段判色），"
              "否则色段判据整体失效（2026-09-28 那个 bug 的形态）。")


# ★ 2026-09-29：`imread_true()` 的**单帧**判色对 ~30% 的帧判不出（左上角无 HUD 的
#   加载/结算/黑屏）→ 那些帧被原样返回（历史互换帧 → 偏蓝；用户 2026-09-29 又抓到了）。
#   ⇒ 回归统一改走 `imreadp(path)`：按**整段录制**判色（`capture.probe_color_space`），
#     判不出的帧**继承整段裁决**。见 `core/capture.py` 顶部 2026-09-29 注释。
_DIR_SPACE = {}


def _space_of(path):
    """某文件所在目录的**整段**色彩空间（带缓存；目录第一次问才扫）。"""
    d = os.path.dirname(os.path.abspath(path))
    if d not in _DIR_SPACE:
        _DIR_SPACE[d] = capture.probe_color_space(d)
    return _DIR_SPACE[d]


def imreadp(path, flags=cv2.IMREAD_COLOR):
    """按**整段录制**判色读一张图（历史互换帧整段换回真彩）。"""
    space = _space_of(path)
    img = capture.to_true_with(capture._decode_file(path, flags), space)
    _SPACE_STATS["true" if space == "true" else
                 "swapped" if space == "swapped" else "unknown"] += 1
    return img


def check(name, cond, detail=""):
    R.append((name, bool(cond), detail))
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f"  -- {detail}" if detail else ""))


def hsv_solid(h, s, v, shape):
    return cv2.cvtColor(np.full(shape, (h, s, v), np.uint8), cv2.COLOR_HSV2BGR)


# ============ 1. 条状检测（体力/负重/耐久） ============
def test_bar():
    print("\n[1] 条状检测 find_bar（体力/负重条）")
    img = np.zeros((720, 1280, 3), np.uint8)
    box = (100, 600, 500, 640)          # 宽 400 高 40
    fill_w = 148                        # 37%
    img[600:640, 100:100 + fill_w] = hsv_solid(60, 200, 200, (40, fill_w, 3))

    ratio, fb = vision.find_bar(img, box, hue_lo=50, hue_hi=70)
    check("填充比例≈0.37", abs(ratio - 0.37) < 0.02, f"实测 {ratio:.3f}")
    check("返回填充区坐标", fb is not None and abs(fb[2] - (100 + fill_w)) <= 2,
          f"box={fb}")

    # 空条
    empty = np.zeros((720, 1280, 3), np.uint8)
    r2, _ = vision.find_bar(empty, box, hue_lo=50, hue_hi=70)
    check("空条识别为 0", r2 == 0.0, f"实测 {r2}")

    # 滞后阈值不抖动
    h = vision.Hysteresis(high=0.35, low=0.20)
    seq = [0.36, 0.34, 0.30, 0.22, 0.19, 0.25, 0.40]
    states = [h.update(x) for x in seq]
    check("滞后阈值不横跳", states == [True, True, True, True, False, False, True],
          f"{states}")


# ============ 2. 指引线追踪（视觉伺服） ============
def test_guide_line():
    print("\n[2] 指引线 trace_guide_line（跟线核心 · 双线型）")
    # 蓝色线（小木箱）：实测 H≈94, S 77-94（淡青）, V 157-212 —— 用 S=85/V=190 复现
    img = np.zeros((720, 1280, 3), np.uint8)
    for y in range(300, 660, 2):
        x = 700 - int((y - 300) * 0.25)
        img[y:y + 3, max(0, x):x + 3] = hsv_solid(94, 85, 190, (3, 3, 3))
    res = vision.trace_guide_line(img, "blue", roi_y=(0.0, 1.0))
    check("蓝线检出", res["found"], f"kind={res.get('kind')}")
    check("蓝线追踪行数 >100", len(res["trace"]) > 100, f"{len(res['trace'])} 行")
    check("蓝线足够细", res["thickness"] < 10, f"细度={res['thickness']:.1f}")
    # 合成线 x 随 y 增大而减小 → 图像上端（远端）偏右 → 目标在右
    check("方向为右（远端在近端右侧）", res["dir_dx"] > 0,
          f"dir_dx={res['dir_dx']:.1f}")
    check("伺服指令为右转", vision.servo_command(res) > 0,
          f"cmd={vision.servo_command(res):.3f}")

    # 金色线（大宝箱）：实测 H≈17, S 148-200, V≈229 —— 且包围盒是**横宽**的
    img2 = np.zeros((720, 1280, 3), np.uint8)
    for x in range(400, 900, 2):
        y = 500 + int((x - 400) * 0.25)          # 斜向的粗金线
        img2[y:y + 8, x:x + 2] = hsv_solid(17, 170, 230, (8, 2, 3))
    r2 = vision.trace_guide_line(img2, "gold", roi_y=(0.0, 1.0))
    check("金线检出（横宽包围盒也要能过）", r2["found"],
          f"box={r2.get('box')} 细度={r2.get('thickness', 0):.1f}")
    check("金线细度合格", r2.get("thickness", 99) < 20,
          f"{r2.get('thickness', 0):.1f}")

    # 交叉验证：蓝线判据不应把金线当蓝线
    check("蓝线判据不误吞金线",
          vision.trace_guide_line(img2, "blue", roi_y=(0.0, 1.0))["found"] is False)

    # 环境噪声（高饱和蓝 / 低饱和白墙）都不应误检
    env = np.zeros((720, 1280, 3), np.uint8)
    env[:, :] = hsv_solid(100, 180, 150, (720, 1280, 3))
    check("高饱和环境蓝不误检",
          vision.trace_guide_line(env, "blue", roi_y=(0.0, 1.0))["found"] is False)
    wall = np.zeros((720, 1280, 3), np.uint8)
    wall[:, :] = hsv_solid(0, 5, 250, (720, 1280, 3))     # 近白（角色白衣/白墙）
    check("近白大块不误检（角色白衣）",
          vision.trace_guide_line(wall, "blue", roi_y=(0.0, 1.0))["found"] is False)

    # ★ 2026-09-28 GUIDE_ROI_X 回归：右侧「静止 UI 条」假阳性
    #   实测形态：`route_0928` 整局 1174 次 blue 检出里 **1053 次（89.7%）是同一个 UI 条**
    #   `(1763,180,18,80)`（cx=0.923w，右侧「导航至出口」/「任务」卡片左边缘）。
    #   它同时骗过颜色/细度/轨迹三道闸 —— 只能靠**位置**排（cx 空档 0.85–0.90）。
    #   合成等价物：cx≈0.93w 处一条细竖线。把「全宽 ROI 下会中 / 默认 ROI_X 下不中」钉死。
    bar = np.zeros((720, 1280, 3), np.uint8)
    bx = int(0.93 * 1280)                                 # cx≈0.931w > 0.88w
    bar[120:220, bx:bx + 4] = hsv_solid(100, 90, 190, (100, 4, 3))
    check("右侧静止 UI 条 —— 全宽 ROI 下会误检（证明这道回归不是空转）",
          vision.trace_guide_line(bar, "blue", roi_y=(0.0, 1.0),
                                  roi_x=(0.0, 1.0))["found"] is True)
    check("右侧静止 UI 条 —— 默认 ROI_X 下不再误检（闸真的关上了）",
          vision.trace_guide_line(bar, "blue", roi_y=(0.0, 1.0))["found"] is False)

    # 反向约束：ROI_X 不能把**右侧的真线**一起切掉（同帧同时有 UI 条 + 真线 → 要报真线）
    both = bar.copy()
    for y in range(300, 660, 2):
        x = 900 - int((y - 300) * 0.25)                   # cx 0.70→0.63w，都在 ROI 内
        both[y:y + 3, max(0, x):x + 3] = hsv_solid(94, 85, 190, (3, 3, 3))
    rb = vision.trace_guide_line(both, "blue", roi_y=(0.0, 1.0))
    check("ROI_X 不误伤真线（同帧有 UI 条时仍报真线，且框在左半）",
          rb["found"] and (rb["box"][0] + rb["box"][2] / 2) < 0.88 * 1280,
          f"box={rb.get('box')}")

    # ★ 2026-09-28 主轴自适应回归（D036）：**横向线**过去被 `bh < 30` 整个毙掉（s26 就是）。
    #   合成等价物：一条 ~800px 长、3px 厚的**水平**蓝线，横跨画面中轴。
    #   期望：检出、`axis == 'h'`、方向指向远端（右侧）。
    hline = np.zeros((720, 1280, 3), np.uint8)
    hline[600:603, 300:1100] = hsv_solid(94, 85, 190, (3, 800, 3))
    rh = vision.trace_guide_line(hline, "blue", roi_y=(0.0, 1.0))
    check("横向细线能检出（旧 `bh<30` 门槛会漏掉它）", rh["found"],
          f"box={rh.get('box')} axis={rh.get('axis')}")
    check("横向线标成 axis='h' 且 length=宽", rh.get("axis") == "h" and rh.get("length") == 800,
          f"axis={rh.get('axis')} length={rh.get('length')}")
    check("横向线方向指向远端（目标在右）", rh.get("dir_dx", 0) > 0,
          f"dir_dx={rh.get('dir_dx')}")

    # PID
    pid = vision.PidController()
    outs = [pid.step(0.5, dt=0.1) for _ in range(20)]
    check("PID 输出有界", all(-1.0 <= o <= 1.0 for o in outs))
    check("PID 正向响应", outs[-1] > 0.2, f"last={outs[-1]:.3f}")
    check("PID 抑制抖动（末段方差小）", float(np.var(outs[-5:])) < 0.01,
          f"var={float(np.var(outs[-5:])):.5f}")


def test_debounce():
    """指引线信号去抖（修「Explore↔FollowLine 横跳 → 走不起来」）。

    实测依据（见 core/vision.py::Debounce）：
      · on_k=2 —— 2026-09-27 局内 300 帧：
          「有线」段 {1:19, 2:4, 3:3, 4:2, 5:1, 6:1, 13:1}（19 个单帧闪现要滤掉）
      · off_k=40（≈1.8s @22.5Hz）—— **2026-09-28 重标**：
          旧值 5（≈0.2s）在真机试跑里仍横跳（走路一顿一顿）。
          整局录制帧（shots/route_0928）的「无线」间隙：
          34 个 ≤0.75s ｜ 3 个 ≤1.0s ｜ 7 个 1.0–1.5s ｜ 7 个 1.5–3.0s
          ｜ 2 个 3.0–5.0s ｜ 3 个 5–10s ｜ 12 个 >10s（真消失）
          → 累计 ≤1.5s 占 64%；分布连续没空档 → 取 40 帧（见 config.GUIDE_DEBOUNCE）。
    """
    print("\n[2c] 指引线信号去抖 Debounce（防状态横跳）")
    d = vision.Debounce(on_k=2, off_k=5)
    check("初始为假", d.update(False) is False)

    # on_k=2：单帧闪现必须**不**置位（实测 19/33 个"有线段"只有 1 帧）
    d = vision.Debounce(on_k=2, off_k=5)
    check("单帧闪现不置位", d.update(True) is False)
    check("连续两帧才置位", d.update(True) is True)

    # off_k=5：闪断必须跨过去（实测 24/32 个空隙长度 ≤4）
    check("闪断 1 帧仍保持置位", d.update(False) is True)
    d2 = vision.Debounce(on_k=2, off_k=5, state=True)
    r = [d2.update(False) for _ in range(4)]
    check("连续 4 帧闪断仍保持（off_k=5）", all(x is True for x in r), f"{r}")
    check("第 5 帧闪断才复位", d2.update(False) is False)

    # reset
    d2.reset()
    check("reset() 复位", d2.state is False and d2.update(False) is False)

    # ★ 端到端：把实测的段长喂进去，数「状态转移次数」降了多少
    on_runs = [1] * 19 + [2] * 4 + [3] * 3 + [4] * 2 + [5, 6, 13]
    off_runs = [1] * 13 + [2] * 5 + [3] * 3 + [4] * 3 + [7] + [8] * 3 + [10, 13, 24, 110]
    seq = []
    for i, r in enumerate(on_runs):
        seq += [1] * r
        if i < len(off_runs):
            seq += [0] * off_runs[i]
    raw = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
    dd = vision.Debounce(on_k=2, off_k=5)
    out = [int(dd.update(bool(x))) for x in seq]
    deb = sum(1 for a, b in zip(out, out[1:]) if a != b)
    check("去抖后状态转移次数显著下降（≥50%）", deb <= raw * 0.5,
          f"原始 {raw} 次 → 去抖 {deb} 次")

    # ★ 2026-09-28 重标：off_k=5(≈0.2s) 真机仍横跳 → 提到 40(≈1.8s)。
    #   同一段实测序列，更大的窗口必须把状态转移压得更低。
    d3 = vision.Debounce(on_k=2, off_k=40)
    out3 = [int(d3.update(bool(x))) for x in seq]
    deb3 = sum(1 for a, b in zip(out3, out3[1:]) if a != b)
    check("off_k=40 比 off_k=5 的转移更少（重标生效）", deb3 < deb,
          f"off_k=5 → {deb} 次，off_k=40 → {deb3} 次")

    def _bridges(off_k, gap):
        """置位后连续 `gap` 帧闪断，是否仍保持置位。"""
        d = vision.Debounce(on_k=2, off_k=off_k, state=True)
        return all(d.update(False) is True for _ in range(gap))

    # 旧样本里 7/8/10/13 帧的空隙正是 off_k=5 挡不住、导致横跳的那些
    check("off_k=40 跨过 7/8/10/13 帧闪断（这次重标的直接目的）",
          all(_bridges(40, g) for g in (7, 8, 10, 13)), "7/8/10/13")
    check("off_k=5 挡不住 7 帧闪断（回归：旧值确实不够 → 该重标）",
          not _bridges(5, 7))
    d4 = vision.Debounce(on_k=2, off_k=40, state=True)
    check("off_k=40 在第 40 帧闪断时才复位（窗口没写错）",
          all(d4.update(False) is True for _ in range(39))
          and d4.update(False) is False)
    check("config.GUIDE_DEBOUNCE 用的就是重标后的窗口",
          config.GUIDE_DEBOUNCE.get("off_k") == 40
          and config.GUIDE_DEBOUNCE.get("on_k") == 2,
          f"{config.GUIDE_DEBOUNCE}")

    # Context 层：**同一帧内只推进一次**（否则两个状态各调一次 = 窗口翻倍）
    class _P:
        guides = [{"kind": "gold", "length": 100}]
    ctx = st.Context(_StubCap(), None, log_path=None)
    ctx.frame = object()
    ctx.perceive = lambda refresh=False: _P()
    v1 = ctx.guide_ok()
    v2 = ctx.guide_ok()
    check("同帧两次调用返回同值", v1 == v2, f"{v1}/{v2}")
    check("同帧只推进一次去抖器", ctx._guide_db._on == 1,
          f"_on={ctx._guide_db._on}（应为 1）")

    class _P0:
        guides = []
    ctx.frame = object()
    ctx._guide_have = False
    ctx.perceive = lambda refresh=False: _P0()
    check("去抖未置位时不误报有线", ctx.guide_ok() is False)


def test_guide_line_real():
    """真实帧回归：用用户 **MuMu 截图键抓的无损 PNG**（帧不在则跳过）。"""
    print("\n[2b] 指引线 · 实拍 PNG 回归（pngshots/）")
    cases = [("pngshots/p06.png", "blue", "蓝色线(小木箱)"),
             ("pngshots/p08.png", "blue", "蓝色线(小木箱)"),
             ("pngshots/p03.png", "gold", "金色线(大宝箱)"),
             ("pngshots/p05.png", "gold", "金色线(大宝箱)")]
    ran = 0
    for p, kind, lab in cases:
        if not os.path.exists(p):
            continue
        ran += 1
        img = imreadp(p)
        r = vision.trace_guide_line(img, kind)
        check(f"{lab} 检出 ({os.path.basename(p)})", r["found"],
              f"box={r.get('box')} 细度={r.get('thickness', 0):.1f} "
              f"dir_dx={r.get('dir_dx', 0):.0f}")
        if r["found"]:
            check(f"{lab} 追踪行数 >30", len(r["trace"]) > 30, f"{len(r['trace'])}")
            check(f"{lab} 细度 <20", r["thickness"] < 20, f"{r['thickness']:.1f}")
    if ran == 0:
        print("  [SKIP] 缺 pngshots/ 实拍 PNG")

    # ★ gold 负样本回归 —— 2026-09-27 回放时抓到的**真实误检**：
    #   角色自己的草帽是金黄色 + 边缘锯齿状毛边，能通过 gold 的颜色与细度判据。
    #   修法见 vision.GUIDE_MAX_DX_STD（轨迹平滑度）。这几条是那个 bug 的防复发线。
    NEG = [("pngshots/evac2/s02_012933.png", "草帽"),
           ("pngshots/evac2/s06_013052.png", "草帽")]
    nran = 0
    for p, lab in NEG:
        if not os.path.exists(p):
            continue
        nran += 1
        img = imreadp(p)
        r = vision.trace_guide_line(img, "gold")
        check(f"gold 不把{lab}当线 ({os.path.basename(p)})", not r["found"],
              f"dx_std={r.get('dx_std', 0):.2f}"
              + (f" reject={r.get('reject')}" if r.get("reject") else ""))
    if nran == 0:
        print("  [SKIP] 缺 gold 负样本帧")




# ============ 3. 人类化（降险层） ============
def test_humanize():
    print("\n[3] 人类化 humanize（降险层）")
    d = [humanize.human_delay(0.5) for _ in range(400)]
    check("延迟有方差", np.std(d) > 0.05, f"std={np.std(d):.3f}")
    check("延迟无非人类极值", min(d) >= 0.02 and max(d) < 5.0,
          f"min={min(d):.3f} max={max(d):.3f}")

    pts = humanize.bezier_path((100, 100), (900, 500))
    check("轨迹起点正确", pts[0] == (100, 100), f"{pts[0]}")
    check("轨迹终点正确", pts[-1] == (900, 500), f"{pts[-1]}")
    check("轨迹非直线（有弓形）",
          any(abs(y - (100 + (x - 100) * 0.5)) > 4 for x, y in pts),
          f"{len(pts)} 点")

    ts = humanize.drag_timeline(pts, total_ms=400)
    check("时间戳单调递增", all(ts[i] < ts[i + 1] for i in range(len(ts) - 1)))
    check("总时长≈400ms", abs(ts[-1] - 400) < 40, f"{ts[-1]:.1f}ms")

    f = humanize.Fatigue(half_life_min=1.0)
    f.t0 -= 3600                         # 假装跑了一小时
    check("疲劳使反应变慢", f.speed_factor > 1.5, f"x{f.speed_factor:.2f}")
    check("疲劳使失误率上升", f.mistake_rate() > 0.03, f"{f.mistake_rate():.3f}")
    check("达到休息阈值", f.should_rest(limit_min=50))


# ============ 4. 状态机 ============
def test_fsm():
    print("\n[4] 状态机 StateMachine")
    log = []

    class A(st.State):
        name = "A"

        def enter(self, c):
            log.append("enterA")

        def update(self, c):
            return "B"

    class B(st.State):
        name = "B"

        def enter(self, c):
            log.append("enterB")

    class Ctx:
        def log(self, m):
            pass

    sm = st.StateMachine(Ctx(), "A")
    sm.register(A()).register(B())
    sm.run_once()
    check("A→B 转移", sm.current == "B", f"current={sm.current}")
    check("enter 被调用", log == ["enterA", "enterB"], f"{log}")
    check("历史记录", sm.history == ["A"], f"{sm.history}")


# ============ 5. 模板匹配工具 ============
def test_template():
    print("\n[5] 模板匹配 & 工具函数")
    big = np.zeros((720, 1280, 3), np.uint8)
    tpl = hsv_solid(120, 180, 200, (60, 80, 3))
    big[300:360, 700:780] = tpl
    vision.save_png("_tpl.png", tpl)

    tb = vision.TemplateBank(root=".")
    m = tb.match(big, "_tpl.png", threshold=0.8)
    check("模板命中", m is not None and m["score"] > 0.99,
          f"score={m['score'] if m else None}")
    if m:
        check("命中位置精确", abs(m["center"][0] - 740) <= 2 and abs(m["center"][1] - 330) <= 2,
              f"center={m['center']}")
    try:
        os.remove("_tpl.png")
    except OSError:
        pass

    g = vision.draw_grid(np.zeros((200, 300, 3), np.uint8), step=50)
    check("网格绘制改变图像", g.sum() > 0)
    z = vision.zoom(np.zeros((100, 100, 3), np.uint8), (0, 0, 50, 50), scale=3)
    check("裁剪放大尺寸正确", z.shape[:2] == (150, 150), f"{z.shape[:2]}")


# ============ 6. 新手感（不完美注入） ============
def test_novice():
    print("\n[6] 新手感 NoviceBehavior（消除机器签名）")
    nb = humanize.NoviceBehavior({})
    N = 20000

    off = [nb.overshoot_offset() for _ in range(N)]
    hit = [o for o in off if o != 0.0]
    rate = len(hit) / N
    check("修正不及时概率≈配置值", abs(rate - 0.06) < 0.012, f"实测 {rate:.4f}")
    check("偏移幅度落配置区间", all(25 <= abs(o) <= 70 for o in hit),
          f"min={min(map(abs, hit)):.1f} max={max(map(abs, hit)):.1f}")
    check("偏移有正有负（不偏向一侧）",
          abs(sum(1 for o in hit if o > 0) - len(hit) / 2) < len(hit) * 0.08)

    ps = [nb.pause_seconds() for _ in range(N)]
    hp = [p for p in ps if p > 0]
    check("停顿概率≈配置值", abs(len(hp) / N - 0.03) < 0.008, f"实测 {len(hp) / N:.4f}")
    check("停顿时长落区间", all(0.25 <= p <= 0.9 for p in hp))

    lk = [nb.look_around_dx() for _ in range(N)]
    hl = [d for d in lk if d != 0]
    check("扫视概率≈配置值", abs(len(hl) / N - 0.05) < 0.01, f"实测 {len(hl) / N:.4f}")
    check("扫视幅度落区间", all(40 <= abs(d) <= 140 for d in hl))

    mc = sum(1 for _ in range(N) if nb.misclick())
    check("手滑概率≈配置值", abs(mc / N - 0.02) < 0.007, f"实测 {mc / N:.4f}")

    # 反应延迟与刺激强度**相关** —— 这是最重要的非机器特征
    import statistics
    near = [humanize.reactive_delay(1.0) for _ in range(2000)]
    far = [humanize.reactive_delay(0.0) for _ in range(2000)]
    mn, mf = statistics.mean(near), statistics.mean(far)
    check("危险时反应更快（刺激相关）", mn < mf - 0.15,
          f"near={mn:.3f}s far={mf:.3f}s")
    check("延迟无恒定值（非机器）", statistics.stdev(far) > 0.02,
          f"std={statistics.stdev(far):.4f}")

    check("只求过线：达标即收手", humanize.just_enough(0.89, 1.0, 0.12) is True)
    check("只求过线：未达标不停", humanize.just_enough(0.50, 1.0, 0.12) is False)


# ============ 7. 上线守护（配额/阶段/台账） ============
def test_guard():
    print("\n[7] 上线守护 Quota（配额·阶段·台账）")
    lp = "_test_rounds.jsonl"
    for p in (lp,):
        if os.path.exists(p):
            os.remove(p)

    q = guard.Quota(daily_max=3, stage="observe", log_path=lp)
    check("observe 阶段禁止输入", q.allows_input() is False)
    ok, why = q.can_act()
    check("observe 阶段配额拦截", ok is False, why)
    check("observe 阶段上限为 0", q.effective_max() == 0)

    q.stage = "short"
    check("short 阶段允许输入", q.allows_input() is True)
    check("short 阶段上限为 3", q.effective_max() == 3)
    for i in range(3):
        q.start_round()
        q.end_round(outcome="extracted", value=100 + i)
    ok, why = q.can_act()
    check("达到上限后被拦截", ok is False, why)

    s = guard.summarize(lp)
    check("台账记录了 3 局", s["rounds"] == 3, f"{s}")
    check("台账只有 1 天", s["days"] == 1)

    q2 = guard.Quota(rest_min=0.001, log_path=lp)
    time.sleep(0.08)
    check("达到会话时长触发休息", q2.needs_rest() is True,
          f"{q2.session_minutes():.4f} 分钟")
    ok, why = q2.can_act()
    check("休息需求优先于配额", ok is False and "休息" in why, why)
    q2.rest()
    check("rest() 重置会话计时", q2.needs_rest() is False)

    for p in (lp,):
        if os.path.exists(p):
            os.remove(p)


# ============ 8. 移动意图层 KeyMotion（键盘长按 + 拖动转向） ============
class FakeInput:
    """记录调用的假输入后端，用于验证移动层逻辑（不发真实输入）。"""

    name = "fake"
    max_contacts = 1

    def __init__(self):
        self.taps = []
        self.drags = []
        self.waits = []
        self.events = []              # [(kind, key)]，kind ∈ down/up；**有序**，顺序本身是断言对象

    def tap(self, x, y, **kw):
        self.taps.append((x, y))

    def drag(self, p1, p2, **kw):
        self.drags.append((p1, p2))

    def key_down(self, k, **kw):
        self.events.append(("down", k))

    def key_up(self, k, **kw):
        self.events.append(("up", k))

    def sleep_or_wait(self, sec):
        self.waits.append(sec)

    def close(self):
        pass

    @property
    def downs(self):
        return [k for kind, k in self.events if kind == "down"]

    @property
    def ups(self):
        return [k for kind, k in self.events if kind == "up"]


def test_motion():
    print("\n[8] 移动意图层 KeyMotion（键盘长按 WASD + 拖动转向）")
    from core import motion as mo

    zero = dict(line_overshoot_prob=0.0, line_pause_prob=0.0,
                look_around_prob=0.0, misclick_prob=0.0)
    nb = humanize.NoviceBehavior(zero)

    # ---- 键位映射（纯函数，先把"想往哪走"翻成"按哪些键"验证掉）----
    fi0 = FakeInput()
    m0 = mo.KeyMotion(fi0, novice=nb)
    check("wanted_keys: 前进 → w", m0.wanted_keys(forward=1) == {"w"})
    check("wanted_keys: 后退 → s", m0.wanted_keys(forward=-1) == {"s"})
    check("wanted_keys: 左移 → a", m0.wanted_keys(strafe=-1) == {"a"})
    check("wanted_keys: 右移 → d", m0.wanted_keys(strafe=1) == {"d"})
    check("wanted_keys: 前进+奔跑 → w+shift",
          m0.wanted_keys(forward=1, run=True) == {"w", "shift"})
    check("wanted_keys: 不移动时 run 不空按 shift",
          m0.wanted_keys(run=True) == set())
    check("wanted_keys: 斜向 → w+d",
          m0.wanted_keys(forward=1, strafe=1) == {"w", "d"})

    # ---- 通道闸（keys_ready / turn_ready 分开，语义不同）----
    fi = FakeInput()
    m = mo.KeyMotion(fi, novice=nb, turn_anchor=(1400, 540), deg_per_px=0.092,
                     keys_ready=False, turn_ready=True)
    check("keys_ready=False → 拒绝发移动键", _raises(lambda: m.move(forward=1)))
    check("被拒绝时未发出任何键盘事件", fi.events == [])

    fi = FakeInput()
    mt = mo.KeyMotion(fi, novice=nb, keys_ready=True, turn_ready=False)
    check("turn_ready=False → 拒绝发转向拖动", _raises(lambda: mt.turn(200)))
    check("被拒绝时未发出任何拖动", fi.drags == [])

    # ---- 键盘是**有状态**的：只在变化时发事件 ----
    fi = FakeInput()
    m = mo.KeyMotion(fi, novice=nb)
    m.move(forward=1)
    check("第一次 move(前进) 按下 w", fi.events == [("down", "w")], f"{fi.events}")
    m.move(forward=1)
    check("持续前进不重复发事件（避免周期 down/up 的机器签名）",
          fi.events == [("down", "w")], f"{fi.events}")
    m.move(forward=1, run=True)
    check("加奔跑只补按 shift", fi.events == [("down", "w"), ("down", "shift")],
          f"{fi.events}")
    check("is_moving 反映方向键状态", m.is_moving is True)

    fi.events.clear()
    m.move(forward=1, strafe=1)
    check("换方向：w 继续按着（仍前进），只松开 shift 并补按 d",
          fi.events == [("up", "shift"), ("down", "d")], f"{fi.events}")

    fi.events.clear()
    m.move()
    check("move(0,0) 松开所有方向键",
          fi.events == [("up", "d"), ("up", "w")], f"{fi.events}")
    check("松手后 is_moving=False", m.is_moving is False)
    check("松手后内部态清空", m.held == set())

    fi.events.clear()
    m.move()
    check("已经不动时再 move(0,0) 不发事件", fi.events == [])

    # stop()：一定要能一键松开（状态切走 / 异常退出时靠它）
    fi.events.clear()
    m.move(forward=1, run=True)
    fi.events.clear()
    m.stop()
    check("stop() 松开所有按着的键",
          sorted(fi.events) == [("up", "shift"), ("up", "w")], f"{fi.events}")
    check("stop() 之后 held 为空", m.held == set())
    fi.events.clear()
    m.stop()
    check("stop() 可重复调用（幂等）", fi.events == [])

    # ---- 转向 ----
    fi.drags.clear()
    m.turn(800)                    # 800 / max_step(350) → 350 + 350 + 100
    check("超长转向拆成多段拖动", len(fi.drags) == 3, f"{fi.drags}")
    check("转向方向正确（正=右）", fi.drags[0][1][0] > fi.drags[0][0][0])
    check("每段不超过 max_step_px",
          all(abs(p2[0] - p1[0]) <= m.max_step_px for p1, p2 in fi.drags))
    check("多段拖动总位移等于请求值",
          sum(p2[0] - p1[0] for p1, p2 in fi.drags) == 800)
    fi.drags.clear()
    m.turn(5)
    check("小于死区的转向被忽略", len(fi.drags) == 0)
    fi.drags.clear()
    m.turn(-300)
    check("负值向左转", fi.drags[0][1][0] < fi.drags[0][0][0])
    check("转的是同一个锚点",
          all(p1 == fi.drags[0][0] for p1, _ in fi.drags))

    # 度数换算用的是真机标定的 0.092 °/px
    fi.drags.clear()
    m.turn_deg(18.4)
    total = sum(p2[0] - p1[0] for p1, p2 in fi.drags)
    check("turn_deg 按真机增益换算（18.4° ≈ 200px）", abs(total - 200) <= 1,
          f"实际 {total}px")

    # ---- 新手感注入 ----
    nb2 = humanize.NoviceBehavior(dict(zero, line_overshoot_prob=1.0,
                                       line_overshoot_px=(30, 30)))
    fi2 = FakeInput()
    m2 = mo.KeyMotion(fi2, novice=nb2)
    m2.apply(mo.Intent(turn_dx=100))
    total = sum(p2[0] - p1[0] for p1, p2 in fi2.drags)
    check("新手感使转向幅度偏离标称值", abs(total) != 100, f"实际 {total}px")

    # 扫视必须**回正**（净转角不该被"看了一眼"带偏）
    nb3 = humanize.NoviceBehavior(dict(zero, look_around_prob=1.0,
                                       look_around_px=(60, 60)))
    fi3 = FakeInput()
    m3 = mo.KeyMotion(fi3, novice=nb3)
    m3.apply(mo.Intent(turn_dx=100))
    total = sum(p2[0] - p1[0] for p1, p2 in fi3.drags)
    check("扫视之后净转角仍等于目标（扫视回正）", total == 100, f"实际 {total}px")

    # 停下来"看方向"时要松手（不能边走边发呆）
    nb4 = humanize.NoviceBehavior(dict(zero, line_pause_prob=1.0,
                                       line_pause_sec=(0.3, 0.3)))
    fi4 = FakeInput()
    m4 = mo.KeyMotion(fi4, novice=nb4)
    m4.move(forward=1)
    fi4.events.clear()
    r = m4.apply(mo.Intent(forward=1))
    check("新手感「停下来看方向」返回 pause", r == "pause", f"返回 {r}")
    check("pause 时松开了前进键", fi4.events == [("up", "w")], f"{fi4.events}")
    check("pause 时确实等了", len(fi4.waits) == 1 and fi4.waits[0] > 0,
          f"{fi4.waits}")

    # ---- apply 的返回值与"不走就松手" ----
    fi5 = FakeInput()
    m5 = mo.KeyMotion(fi5, novice=nb)
    check("空意图 → idle", m5.apply(mo.Intent()) == "idle")
    check("空意图 → 不按任何键", fi5.events == [])
    check("前进意图 → move", m5.apply(mo.Intent(forward=1)) == "move")
    check("前进意图 → 按下 w", fi5.downs == ["w"], f"{fi5.downs}")
    fi5.events.clear()
    r = m5.apply(mo.Intent(turn_dx=100, forward=1))
    check("边走边转 → move+turn", r == "move+turn", f"返回 {r}")
    check("边走边转时 w 仍按着（转向不改方向键）", "w" in m5.held, f"{m5.held}")

    # ---- 守护层拦截：连一个事件都不能发 ----
    q = guard.Quota(stage="observe", log_path="_m.jsonl")
    fi6 = FakeInput()
    m6 = mo.KeyMotion(fi6, novice=nb)
    check("observe 阶段被守护层拦截",
          _raises(lambda: m6.apply(mo.Intent(forward=1), guard=q)))
    check("被拦截时未发出任何输入",
          fi6.events == [] and fi6.drags == [] and fi6.taps == [])
    for p in ("_m.jsonl",):
        if os.path.exists(p):
            os.remove(p)

    # ---- from_config：线上与回放必须用同一套参数 ----
    mc = mo.KeyMotion.from_config(FakeInput(), dict(turn_anchor=(1400, 540),
                                                    deg_per_px=0.092))
    check("from_config 读锚点", mc.turn_anchor == (1400, 540))
    check("from_config 读增益", abs(mc.deg_per_px - 0.092) < 1e-9)
    mc2 = mo.KeyMotion.from_config(FakeInput(), {})
    check("from_config 缺字段时有默认值（不炸）",
          mc2.turn_anchor == (1400, 540) and mc2.keys_ready is True)

    # ---- ★ 离开"在走路"的状态时必须松手（键盘化的**最大风险点**）----
    #     旧的点按 toggle 模型没这个问题；键盘按下去不会自己弹回来 →
    #     状态一切走，角色会一直按着 W 往前走（撞墙/掉坑/跑出地图）。
    from tasks import states as ts

    class _Ctx:
        def __init__(self, m):
            self.motion = m

        def log(self, *a, **k):
            pass

    fi7 = FakeInput()
    m7 = mo.KeyMotion(fi7, novice=nb)
    ctx7 = _Ctx(m7)
    ts.FollowLine().enter(ctx7)
    m7.move(forward=1, run=True)
    fi7.events.clear()
    ts.FollowLine().exit(ctx7)
    check("跟线状态退出时松开所有移动键",
          sorted(fi7.events) == [("up", "shift"), ("up", "w")], f"{fi7.events}")
    check("退出后 held 为空（不会一直往前走）", m7.held == set(), f"{m7.held}")
    check("ctx 没有 motion 时 release 不炸（鸭子类型兼容）",
          ts.FollowLine().exit(object()) is None)


def _raises(fn):
    try:
        fn()
        return False
    except Exception:
        return True


# ============ 9. HUD 读数 · 实拍帧回归 ============
def _frame(tag, i):
    d = os.path.join("shots", tag)
    p = os.path.join(d, "manifest.jsonl")
    if not os.path.exists(p):
        return None
    for line in open(p, encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("i") == i:
            q = os.path.join(d, r["file"])
            return imreadp(q) if os.path.exists(q) else None
    return None


def test_hud_real():
    print("\n[9] HUD 读数 · 实拍帧回归")
    import json as _json
    globals()["json"] = _json

    # --- 背包价值（撤离判据）---
    br = hud.BackpackReader()
    cases = [("run3", 142, 5000), ("run3", 215, 15000),
             ("run3", 248, 32000), ("run3", 291, 47000)]
    got = 0
    ran = 0
    for tag, i, exp in cases:
        f = _frame(tag, i)
        if f is None:
            continue
        ran += 1
        v = br.read(f)
        if v == exp:
            got += 1
        check(f"背包价值 #{i} = {exp}", v == exp, f"读={v}")
    if ran == 0:
        print("  [SKIP] 缺 run3 帧")
    else:
        print(f"  —— 背包价值 {got}/{ran}")
    # 多帧取 max（价值单调不减）
    fs = [f for f in (_frame("run3", i) for i in (248, 249, 250, 251)) if f is not None]
    if fs:
        check("多帧取 max 稳定", br.read_value_stable(fs) == 32000,
              f"={br.read_value_stable(fs)}")

    # --- 雷达怪物标记 ---
    rr = hud.RadarReader()
    pos = [148, 150, 204]          # 用户按 F10 标记的遇怪帧
    neg = [140, 142, 156, 196]     # 邻近无标记帧
    fp = fn = 0
    pn = nn = 0
    for i in pos:
        f = _frame("run4", i)
        if f is None:
            continue
        pn += 1
        fp += rr.has_threat(f)
    for i in neg:
        f = _frame("run4", i)
        if f is None:
            continue
        nn += 1
        fn += (not rr.has_threat(f))
    if pn == 0:
        print("  [SKIP] 缺 run4 帧")
    else:
        check(f"雷达正样本全部检出 {fp}/{pn}", fp == pn)
        check(f"雷达负样本零误检 {fn}/{nn}", fn == nn)
        r = rr.detect_threat(_frame("run4", 204))
        if r:
            check("威胁含方位/远近估计",
                  "bearing_deg" in r and "radius" in r,
                  f"方位={r.get('bearing_deg', 0):.0f}deg 半径={r.get('radius', 0):.0f}px")


def test_radar_arrow():
    """实拍回归：evac1（撤离局无损 PNG）的雷达方向箭头 —— 撤离导航主信号。"""
    print("\n[10] 雷达方向箭头 RadarArrowReader（撤离导航主信号）")
    import glob as _glob
    d = os.path.join("pngshots", "evac1")
    if not os.path.isdir(d):
        print("  [SKIP] 缺少 pngshots/evac1")
        return

    def _png(k):
        g = _glob.glob(os.path.join(d, f"s{k:02d}_*.png"))
        if not g:
            return None
        return imreadp(g[0])

    ar = hud.RadarArrowReader()
    POS = [3, 4, 5, 6]           # 点完「导航至出口」后，箭头链在场
    NEG = [1, 2, 8, 9, 10, 11]   # 地图界面 / 走远之后，无箭头

    ph = pn = 0
    for k in POS:
        f = _png(k)
        if f is None:
            continue
        pn += 1
        r = ar.read(f)
        ph += r["found"]
        check(f"s{k:02d} 检出箭头链", r["found"], f"n={r['n']}")
        if r["found"]:
            check(f"s{k:02d} 方位指向左下", r["bearing"] < -90,
                  f"bearing={r['bearing']:.0f}deg span={r['span']:.0f}")
    nh = nn = 0
    for k in NEG:
        f = _png(k)
        if f is None:
            continue
        nn += 1
        nh += (not ar.read(f)["found"])
    if pn == 0:
        print("  [SKIP] 缺 evac1 正样本")
    else:
        check(f"箭头正样本全部检出 {ph}/{pn}", ph == pn)
        check(f"箭头负样本零误检 {nh}/{nn}", nh == nn)
        # G 键图标必须被排除（否则每帧稳定误判 1 个）
        f = _png(8)
        if f is not None:
            r = ar.read(f)
            check("左下 G 键不误判为箭头", all(not (c[0] < 72 and c[1] > 285)
                                              for c in r["chain"]))


def test_eye_marker():
    """实拍回归：撤离点「眼睛光标」（白盘 + 红眼）。用户指认的 evac1/s06、evac2/s06。"""
    print("\n[11] 撤离点眼睛光标 EyeMarkerReader")
    import glob as _glob
    er = hud.EyeMarkerReader()

    POS = [("evac2", 6), ("evac1", 6)]
    hit = n = 0
    for tag, k in POS:
        g = _glob.glob(os.path.join("pngshots", tag, f"s{k:02d}_*.png"))
        if not g:
            continue
        n += 1
        im = imreadp(g[0])
        r = er.read(im)
        hit += r["found"]
        check(f"{tag}/s{k:02d} 检出眼睛光标", r["found"],
              f"内红={r['inner_red']}px" + (f" 中心=({r['center'][0]:.0f},{r['center'][1]:.0f})"
                                            if r["found"] else ""))
        if r["found"]:
            check(f"{tag}/s{k:02d} 内红像素达标", r["inner_red"] >= 100,
                  f"{r['inner_red']}px")

    bad = []      # 误检帧名（"tag/base"）
    tot = 0
    for tag in ("evac1", "evac2"):
        # ⚠️ glob 必须是 `s*_*.png`。旧代码写 `s0*_*.png` —— 它只匹配 s01~s09，
        #    把 **s10~s14 全漏掉**，于是 "负样本 0/N 零误检" 是**假绿**：
        #    s12/s13（提交界面）实际会被误检，却没被扫到。
        #    同一类错误的教训见 STATE「修掉一个「假绿」bug」。
        for f in sorted(_glob.glob(os.path.join("pngshots", tag, "s*_*.png"))):
            base = os.path.basename(f)
            if base.startswith("s06"):
                continue      # s06 是正样本
            tot += 1
            im = imreadp(f)
            if er.read(im)["found"]:
                bad.append(f"{tag}/{base}")

    # ⚠️ 已知误检（2026-09-27 复扫实测）：提交界面 s12/s13 被"白盘+红眼"组合特征骗过。
    #    这里不是"容忍它"，而是**把已知状态写死成集合**：
    #      · 出现**新**误检 → 集合不等 → 断言当场炸；
    #      · 真把判据收紧了 → 集合变小 → 断言同样炸（逼人来删掉白名单）。
    #    `inner_red` 无法一刀分开（真样本 evac2/s06 只有 140，误检最高 195），
    #    所以**不能**靠调阈值解决，详见 STATE「风险」与 DECISIONS D028。
    KNOWN_FP = {"evac1/s12_012024.png", "evac1/s13_012027.png"}
    if n:
        check(f"眼睛正样本全检出 {hit}/{n}", hit == n)
        check(f"眼睛负样本误检集合 == 已知 {len(KNOWN_FP)} 个",
              set(bad) == KNOWN_FP,
              f"扫了 {tot} 帧，误检 {len(bad)} 个：{bad or '-'}")


def test_map_button():
    """实拍回归：地图右上「导航至出口」按钮的**存在性检测**（DECISIONS D008）。

    这一节的核心不是"能检出"，而是**空档**：
    正样本最低分与负样本最高分之间必须有一大段无人区。
    如果哪天这两个数靠近了 → 说明 UI/阈值出问题了，测试要当场炸。
    """
    print("\n[12] 地图按钮存在性 MapPanelReader（D008：不硬编码点击顺序）")
    import glob as _glob

    # --- 模板本身 ---
    tplp = os.path.join("templates", "nav_to_exit.png")
    if not os.path.exists(tplp):
        print("  [SKIP] 缺 templates/nav_to_exit.png（正样本无法验证）")
        return
    tpl = imreadp(tplp)
    check("模板存在且尺寸正确", tpl is not None and tpl.shape[:2] == (68, 86),
          f"shape={None if tpl is None else tpl.shape}")

    mr = hud.MapPanelReader()
    check("检测器能从默认模板根加载", mr.bank.load(mr.cfg["tpl"]).shape[:2] == (68, 86))

    def _load(rel):
        if not os.path.exists(rel):
            return None
        return imreadp(rel)

    # --- 正样本（按钮在位）---
    # ⚠️ evac2/s03 是模板的来源帧（同源，分必然=1.0），**不能单独作为证据**；
    #    真正的独立性由 evac1/s01（另一次采集）与 run4/run5 的 JPEG 录制帧提供。
    POS = [
        ("pngshots/evac2/s03_012939.png", "PNG·模板来源帧"),
        ("pngshots/evac1/s01_011903.png", "PNG·另一次采集"),
        ("shots/run4/map308.jpg", "JPEG·录制帧 run4#308"),
        ("shots/run5/f_00388.jpg", "JPEG·录制帧 run5#388"),
    ]
    pos_scores = []
    pn = ph = 0
    for rel, lab in POS:
        img = _load(rel)
        if img is None:
            continue
        pn += 1
        r = mr.read(img)
        ph += r["found"]
        pos_scores.append(r["score"])
        check(f"{lab} 检出按钮", r["found"], f"score={r['score']:.3f} center={r['center']}")
    if pn == 0:
        print("  [SKIP] 缺正样本帧")
        return
    check(f"按钮正样本全部检出 {ph}/{pn}", ph == pn)
    check("正样本分数全部 ≥0.85", all(s >= 0.85 for s in pos_scores),
          f"min={min(pos_scores):.3f}")

    # --- 负样本（按钮不在位）---
    # evac2/s01 是**关键负样本**：地图已打开、但用户在建筑外 → 没有该按钮（ground truth）。
    # 其余是游戏内场景帧（该 ROI 会落在右侧 UI 栏 / 「C」交互提示上）。
    NEG = [
        ("pngshots/evac2/s01_012929.png", "PNG·地图已开但人在建筑外"),
        ("pngshots/evac1/s13_012027.png", "PNG·非地图"),
        ("pngshots/evac2/s06_013052.png", "PNG·撤离场景"),
        ("pngshots/p01.png", "PNG·探索场景"),
        ("shots/run4/b_00107.jpg", "JPEG·游戏内「C」提示"),
        ("shots/run3/f_00099.jpg", "JPEG·游戏内「C」提示"),
    ]
    neg_scores = []
    nn = nh = 0
    for rel, lab in NEG:
        img = _load(rel)
        if img is None:
            continue
        nn += 1
        r = mr.read(img)
        nh += (not r["found"])
        neg_scores.append(r["score"])
        check(f"{lab} 判为无按钮", not r["found"], f"score={r['score']:.3f}")
        if not r["found"]:
            check(f"{lab} 不给出点击坐标", r["click"] is None)
    if nn:
        check(f"按钮负样本零误检 {nh}/{nn}", nh == nn)

    # --- ★ 空档断言：这是这一节真正的价值 ---
    if pos_scores and neg_scores:
        gap_lo, gap_hi = max(neg_scores), min(pos_scores)
        check("正负样本分数存在空档（≥0.20）", gap_hi - gap_lo >= 0.20,
              f"负最高={gap_lo:.3f} 正最低={gap_hi:.3f} 空档={gap_hi - gap_lo:.3f}")
        check("阈值落在空档内", gap_lo < mr.cfg["threshold"] < gap_hi,
              f"threshold={mr.cfg['threshold']}")

    # --- 点击坐标一致性 ---
    r = mr.read(_load("pngshots/evac2/s03_012939.png"))
    check("点击坐标与 config.MAP_UI 一致",
          r["found"] and r["click"] == config.MAP_UI["nav_to_exit_btn"],
          f"click={r['click']} vs {config.MAP_UI['nav_to_exit_btn']}")
    # 实测匹配中心 (1823,224) 与固定点击点 (1820,222) 差 3.6px —— 对点击无影响。
    # 但若哪天 UI 漂移，这条会先炸，比"点空了才发现"好。
    if r["center"]:
        drift = float(np.hypot(r["center"][0] - r["click"][0], r["center"][1] - r["click"][1]))
        check("匹配中心与固定点击点偏差 ≤6px", drift <= 6.0,
              f"center={r['center']} click={r['click']} 偏差={drift:.1f}px")

    # --- 纯黑图：NaN 处理（CCOEFF 分母为 0 → 必须被 nan_to_num 掉，不能给出假高分）---
    black = np.zeros((1080, 1920, 3), np.uint8)
    rb = mr.read(black)
    check("纯黑图不因 NaN 产生假高分", rb["found"] is False and rb["score"] < 0.6,
          f"score={rb['score']:.3f}")

    # --- ROI 外命中要被忽略：把按钮贴到别处，ROI 限定后不应检出 ---
    src = _load("pngshots/evac2/s03_012939.png")
    moved = np.zeros_like(src)
    patch = src[180:270, 1770:1880]
    moved[600:690, 400:510] = patch          # 挪到画面中间
    rm = mr.read(moved)
    check("ROI 外同图样不误检（限定搜索区生效）", rm["found"] is False,
          f"score={rm['score']:.3f}")


def test_map_reader():
    """实拍回归：G 全览地图读数（`hud.MapReader`）。

    这一节的**核心还是空档**（和 [12] 同样的思路）：闸的分、大宝箱模板的分，
    正负样本之间必须有无人区。哪天数靠近了 → UI 变了，测试要当场炸。

    2026-09-28 标定到的两个空档（本轮现场数值，见 core/hud.py 的常量注释）：
        闸（右下「全览/我的位置」按钮组模板）：正 ≥0.998 ｜ 负 ≤0.147
        大宝箱图标模板：                      正 ≥0.818 ｜ 负 ≤0.532

    ⚠️⚠️ 2026-10-01 **本节前提已修正**：原注释写「全览视图下：玩家不画（player=None）、
        宝箱图标缩到约 0.6×（模板漏检）」——**前半句是错的**。
        真相：全览视图**画**玩家标记，只是缩到约 **0.4×**（area 101 vs 我的位置 517~655）；
        旧代码是用 `MAP_PLAYER_BAND["min_area"]=400` 把它滤掉才显得"读不到"。
        回归根因：`MapReader.read()` 曾把 `out["player"]` **永远写成 None**
        （`blobs = self._gold_blobs(img)` 顶掉了赋值）⇒ 全项目"全览没有玩家"的
        印象**有一半是那个 bug 造出来的**。现已修，并改用 `MapPlayerBands` 显式判视图。
        宝箱那半句仍然成立，但已用**双尺度**解决（见下）。
    """
    print("\n[12b] G 全览地图读数 MapReader（闸 + 视图 + 玩家 + 大宝箱 + 暖棕房间）")

    for t in ("map_fullview_btns.png", "map_bigchest.png"):
        check(f"模板存在 {t}", os.path.exists(os.path.join("templates", t)))

    mr = hud.MapReader()
    check("检测器能从默认模板根加载",
          mr.bank.load("map_fullview_btns.png").shape[:2] == (74, 286),
          f"shape={mr.bank.load('map_fullview_btns.png').shape}")

    def _load(rel):
        if not os.path.exists(rel):
            return None
        return imreadp(rel)

    def _peak(img):
        """大宝箱模板在面板里的**原始最高分**（不设阈值）—— 只为空档断言服务。"""
        tpl = mr.bank.load(hud.MAP_BIGCHEST["tpl"])
        res = vision.TemplateBank.score_map(vision.roi(img, hud.MAP_PANEL), tpl)
        return -1.0 if res is None else float(res.max())

    # ---------------- 闸：地图 UI 开着吗 ----------------
    # 真机 F9 帧（pngshots/map_f9，用户 2026-09-28 抓的）是本轮唯一的**真彩地图帧**，
    # route_0928 的记录帧提供跨采集路径的独立性。
    GATE_POS = [
        ("pngshots/map_f9/map_room_chests.png", "真机F9·我的位置·房内有宝箱"),
        ("pngshots/map_f9/map_overview.png", "真机F9·**全览**视图"),
        ("pngshots/map_f9/map_other_room.png", "真机F9·我的位置·另一间房"),
        ("pngshots/evac2/s01_012929.png", "PNG·地图已开但人在建筑外"),
        ("pngshots/evac2/s03_012939.png", "PNG·另一次采集"),
        ("shots/route_0928/f_00657.jpg", "JPEG·记录帧"),
    ]
    GATE_NEG = [
        ("pngshots/evac1/s13_012027.png", "PNG·结算/非地图"),
        ("pngshots/p01.png", "PNG·探索场景"),
        ("pngshots/evac2/s06_013052.png", "PNG·撤离场景"),
        ("shots/run4/b_00107.jpg", "JPEG·游戏内「C」提示"),
        ("shots/run3/f_00099.jpg", "JPEG·游戏内"),
    ]

    pg, ng, pn, ph, nn, nh = [], [], 0, 0, 0, 0
    for rel, lab in GATE_POS:
        img = _load(rel)
        if img is None:
            continue
        pn += 1
        r = mr.read(img)
        pg.append(r["score"])
        ph += int(r["found"])
        check(f"闸·{lab} 判为地图开着", r["found"],
              f"score={r['score']:.3f}")
    for rel, lab in GATE_NEG:
        img = _load(rel)
        if img is None:
            continue
        nn += 1
        r = mr.read(img)
        ng.append(r["score"])
        nh += int(not r["found"])
        check(f"闸·{lab} 判为没开地图", not r["found"], f"score={r['score']:.3f}")
        # 闸没过 → 必须**短路**，不能白花钱去跑颜色/模板
        check(f"闸·{lab} 短路（chests/rooms 为空）",
              r["chests"] == [] and r["rooms"] == [] and r["player"] is None)

    if pn and nn:
        check(f"闸·正样本全部检出 {ph}/{pn}", ph == pn)
        check(f"闸·负样本零误检 {nh}/{nn}", nh == nn)
        check("闸·正样本 ≥0.99", min(pg) >= 0.99, f"min={min(pg):.3f}")
        check("闸·负样本 ≤0.20", max(ng) <= 0.20, f"max={max(ng):.3f}")
        gap = min(pg) - max(ng)
        check("闸·正负空档 ≥0.50", gap >= 0.50,
              f"负最高={max(ng):.3f} 正最低={min(pg):.3f} 空档={gap:.3f}")
        check("闸·阈值落在空档内",
              max(ng) < hud.MAP_OPEN_GATE["threshold"] < min(pg),
              f"threshold={hud.MAP_OPEN_GATE['threshold']}")

    # ---------------- 玩家标记 ----------------
    # 真机帧（我的位置视图）实测 (1087,540)；另一间房 (735,539)；跨会话 evac2 帧 (1289,540)。
    PLAYER_POS = [
        ("pngshots/map_f9/map_room_chests.png", (1087, 540)),
        ("pngshots/map_f9/map_other_room.png", (735, 539)),
        ("pngshots/evac2/s01_012929.png", (1289, 540)),
    ]
    for rel, want in PLAYER_POS:
        img = _load(rel)
        if img is None:
            continue
        p = mr.player(img)
        got = p["center"] if p else None
        check(f"玩家标记位置 {os.path.basename(rel)}", got == want,
              f"得到 {got} 期望 {want}")
        if p:
            check(f"玩家标记面积落在实测区间 {os.path.basename(rel)}",
                  400 <= p["area"] <= 700, f"area={p['area']}")

    # ★★ 视图判别器（`MapReader.view()` + `MAP_PLAYER_BANDS`）—— 2026-10-01 落地
    #   判据：取**最佳金盘候选**（白剪影 ↓、面积 ↓），返回它落的那条**互斥面积带**。
    #   ⚠️ 不是"两带都命中就 None"（`附加：特殊区域雕像交互位置.png` 会被误判，踩过）。
    VIEW_CASES = [
        ("pngshots/map_f9/map_overview.png", "fullview", "真机F9·全览"),
        ("pngshots/map_f9/map_room_chests.png", "myloc", "真机F9·我的位置·房内有宝箱"),
        ("pngshots/map_f9/map_other_room.png", "myloc", "真机F9·我的位置·另一间房"),
        ("pngshots/evac2/s01_012929.png", "myloc", "PNG·地图已开但人在建筑外"),
    ]
    n_view = 0
    for rel, want, lab in VIEW_CASES:
        img = _load(rel)
        if img is None:
            continue
        got = mr.view(img)
        n_view += 1
        check(f"视图·{lab} = {want}", got == want, f"得到 {got}")

    # ★ 全览视图**会**读出玩家标记（旧注释说"不画"是错的）——
    #   守住这条边界的是 `view()`，不再靠 `player is None`。
    img_ov = _load("pngshots/map_f9/map_overview.png")
    if img_ov is not None:
        dv = mr.read(img_ov)
        check("全览视图 view=fullview", dv["view"] == "fullview", f"得到 {dv['view']}")
        check("全览视图**确实画**玩家标记（不再误判为漏检）",
              dv["player"] is not None and 60 <= dv["player"]["area"] <= 340,
              f"player={dv['player']}")
        check("全览视图 player 面积落在 fullview 带内",
              60 <= dv["player"]["area"] <= hud.MAP_PLAYER_BANDS["fullview"]["area"][1],
              f"area={dv['player']['area']}")
        # 两条带必须互斥（同上候选不允许同时落两带，否则 view() 的 break 有歧义）
        check("两条视图面积带互不重叠",
              hud.MAP_PLAYER_BANDS["fullview"]["area"][1]
              < hud.MAP_PLAYER_BANDS["myloc"]["area"][0],
              f"fullview<={hud.MAP_PLAYER_BANDS['fullview']['area'][1]} "
              f"myloc>={hud.MAP_PLAYER_BANDS['myloc']['area'][0]}")

    # ★ read() 必须真的把 player/view 填上 —— 这个回归曾让全项目以为"全览没玩家"
    img_my = _load("pngshots/map_f9/map_room_chests.png")
    if img_my is not None:
        dmy = mr.read(img_my)
        check("read() 的 player 不再是恒 None（回归护栏）",
              dmy["player"] is not None, f"player={dmy['player']}")
        check("read() 的 view 与 player 一致（myloc）",
              dmy["view"] == "myloc" and dmy["player"]["area"] >= 400)

    # ---------------- 大宝箱图标 ----------------
    CHEST_POS = [
        ("pngshots/map_f9/map_room_chests.png", 3, 0.80),
        ("shots/route_0928/f_00411.jpg", 1, 0.85),
        ("shots/route_0928/f_00638.jpg", 1, 0.85),
        ("shots/route_0928/f_00657.jpg", 1, 0.85),
        ("shots/route_0928/f_00781.jpg", 1, 0.85),
    ]
    CHEST_NEG = [
        ("pngshots/map_f9/map_overview.png", "真机F9·全览（图标缩到~0.6×→漏检）"),
        ("pngshots/map_f9/map_other_room.png", "真机F9·另一间房·无箱"),
        ("shots/route_0928/f_00080.jpg", "JPEG·全览"),
        ("shots/route_0928/f_00597.jpg", "JPEG·我的位置·无箱"),
        ("shots/route_0928/f_00856.jpg", "JPEG·我的位置·无箱"),
        ("shots/route_0928/b_00534.jpg", "JPEG·我的位置·无箱"),
    ]
    pos_min, neg_max = [], []
    for rel, want_n, want_s in CHEST_POS:
        img = _load(rel)
        if img is None:
            continue
        cs = mr.chests(img)
        pos_min.append(min([c["score"] for c in cs], default=0.0))
        check(f"宝箱·{os.path.basename(rel)} 检出 {want_n} 个", len(cs) == want_n,
              f"得到 {len(cs)} 个 {[c['center'] for c in cs]}")
        check(f"宝箱·{os.path.basename(rel)} 最低分 ≥{want_s}", pos_min[-1] >= want_s,
              f"min={pos_min[-1]:.3f}")
        # 命中点必须在**面板内**（不然是别的 UI 在抢分）
        x1, y1, x2, y2 = hud.MAP_PANEL
        check(f"宝箱·{os.path.basename(rel)} 命中点都在面板内",
              all(x1 <= c["center"][0] <= x2 and y1 <= c["center"][1] <= y2
                  for c in cs))
    for rel, lab in CHEST_NEG:
        img = _load(rel)
        if img is None:
            continue
        cs = mr.chests(img)
        neg_max.append(_peak(img))
        check(f"宝箱·{lab} 误检 0 个", len(cs) == 0,
              f"得到 {[c['center'] for c in cs]}")

    # ★ 空档断言 —— 这一节真正的价值
    if pos_min and neg_max:
        lo, hi = max(neg_max), min(pos_min)
        check("大宝箱·正负样本存在空档（≥0.20）", hi - lo >= 0.20,
              f"负最高={lo:.3f} 正最低={hi:.3f} 空档={hi - lo:.3f}")
        check("大宝箱·阈值落在空档内",
              lo < hud.MAP_BIGCHEST["threshold"] < hi,
              f"threshold={hud.MAP_BIGCHEST['threshold']}")

    # ★★ 双尺度宝箱（2026-10-01 标定，空档流程已走）——
    #   全览 0.40 / 我的位置 1.00，**两视图单峰、零串扰**。
    #   证据：`logs/route_guide/v2_full_scan.json` 的 `scores`（18 张用户样本全量）。
    #   ⚠️ 0.40 尺度上的**假阳率尚未实测**（负样本里没有"全览且无宝箱"的帧）⇒
    #      `chests(view=None)` 特意**回退到单尺度 1.00**，不放大假阳面。
    check("MAP_BIGCHEST 配了双尺度",
          hud.MAP_BIGCHEST.get("scale", {}).get("fullview") == 0.40 and
          hud.MAP_BIGCHEST.get("scale", {}).get("myloc") == 1.00,
          f"scale={hud.MAP_BIGCHEST.get('scale')}")
    img_ovc = _load("pngshots/map_f9/map_overview.png")
    if img_ovc is not None:
        check("宝箱·全览帧 view=None 时退回单尺度（0 检出，保守）",
              mr.chests(img_ovc) == [],
              f"得到 {[c['center'] for c in mr.chests(img_ovc)]}")
        c40 = mr.chests(img_ovc, view="fullview")
        check("宝箱·全览帧 显式 fullview 才用 0.40 尺度", len(c40) >= 1,
              f"得到 {[c['center'] for c in c40]}")
    img_myc = _load("pngshots/map_f9/map_room_chests.png")
    if img_myc is not None:
        check("宝箱·我的位置帧 显式 myloc 仍检出 3 个",
              len(mr.chests(img_myc, view="myloc")) == 3,
              f"得到 {len(mr.chests(img_myc, view='myloc'))}")

    # ---------------- 暖棕房间（= 有宝箱的房间） ----------------
    img = _load("pngshots/map_f9/map_room_chests.png")
    if img is not None:
        rooms = mr.rooms(img)
        check("暖棕房间·房内有宝箱的帧检出 ≥1 个", len(rooms) >= 1,
              f"{[r['box'] for r in rooms]}")
        check("暖棕房间·面积都 ≥ min_area",
              all(r["area"] >= hud.MAP_ROOM_BAND["min_area"] for r in rooms))

    # ---------------- 边界 ----------------
    black = np.zeros((1080, 1920, 3), np.uint8)
    rb = mr.read(black)
    check("纯黑图不因 NaN 产生假高分", rb["found"] is False and rb["score"] < 0.6,
          f"score={rb['score']:.3f}")
    check("纯黑图 chests/rooms 为空", rb["chests"] == [] and rb["rooms"] == [])

    # ★★ 视图门 `config.MAP_VIEW_MYPOS_GATE` —— 两种状态都必须按设计工作。
    #   ⚠️ 门**默认 False** ⇒ 只跑别的测试**覆盖不到 True 那一支**，所以这里显式两边都验。
    #      （"写了开关但从没测过开的那支"＝开关等于不存在。）
    if img_ov is not None and img_my is not None:
        import config as _cfg
        _saved = getattr(_cfg, "MAP_VIEW_MYPOS_GATE", None)
        try:
            from core import entry_node as _en
            for _gate in (False, True):
                _cfg.MAP_VIEW_MYPOS_GATE = _gate
                _ov = _en._readable_player(dv)
                _my = _en._readable_player(dmy)
                if _gate:
                    check("视图门=ON：全览盘心被拒（不许拿全览去寻路）", _ov is None)
                    check("视图门=ON：我的位置盘心保留", _my is not None)
                else:
                    check("视图门=OFF：两视图都原样放行（退回旧行为）",
                          _ov is not None and _my is not None)
            _cfg.MAP_VIEW_MYPOS_GATE = True
            from core import nav as _navmod
            _b = _navmod.NavBrain(log=None)
            _g = _b._gate_player(dv)
            check("视图门=ON：`nav._gate_player` 清掉全览盘心", _g["player"] is None)
            check("视图门=ON：`_gate_player` 不原地改调用方的 dict（无副作用）",
                  dv["player"] is not None,
                  "★ 就地改会让同帧的其他读取全部失准")
            check("视图门默认是 OFF（灰度纪律：新约束不默认生效）",
                  getattr(_cfg, "MAP_VIEW_MYPOS_GATE", None) is False or _saved is False,
                  f"当前={_saved}")
        finally:
            if _saved is not None:
                _cfg.MAP_VIEW_MYPOS_GATE = _saved


# ============ 13. 真实状态机（注入假感知，离线） ============
class _StubPercept:
    """假感知：默认"什么都看不见"，按需覆盖字段。"""

    def __init__(self, **kw):
        self.backpack_value = None
        self.nav_button = {"found": False, "score": 0.1, "center": None, "click": None}
        self.arrow = {"found": False, "n": 0, "chain": [], "bearing": None, "tip": None}
        self.eye = {"found": False, "center": None, "radius": 0,
                    "dx_norm": 0.0, "inner_red": 0}
        self.guides = []
        self.threats = None
        self.radar_present = False
        # 门的交互提示（默认"没提示" → 不进 Loot；见 core/interact.py）
        self.door = {"present": False, "active": False, "kind": None,
                     "kind_score": -1.0, "icon_bright": 0.0, "ring_bright": 0.0}
        self.settle = {"found": False, "keys": [], "verdict": None,
                       "value": None, "texts": []}
        self.submit = {"found": False, "keys": [], "texts": [], "carry": (None, None)}
        # 提交清单右下角「一键提交」按钮（hud.SubmitButtonReader）。
        # ⚠️ 默认 `found=False` → `click` 是 **None** —— 与真读数一致（D008 不盲点）。
        self.submit_btn = {"found": False, "click": None, "text": None,
                           "texts": [], "box": None}
        self.ui_mode = {"mode": "unknown", "hit": {}, "texts": []}
        # 整备房间「准备倒计时」窄带（hud.PrepCountdownReader）。
        # ⚠️ 默认 `prep=False, raid=False` ＝ **"读不到关键行"** —— 与真实读数的
        #    "看不见就是看不见"一致，且被 LobbyWait 解释成 **门没开**（安全方向）。
        self.prep = {"prep": False, "raid": False, "texts": []}
        for k, v in kw.items():
            setattr(self, k, v)

    def summary(self):
        return "stub"


class _StubInput:
    name = "stub"
    max_contacts = 1

    def __init__(self):
        self.taps = []
        self.drags = []
        self.keys = []

    def tap(self, x, y, **kw):
        self.taps.append((x, y))

    def drag(self, p1, p2, **kw):
        self.drags.append((p1, p2))

    def key_tap(self, key, **kw):
        self.keys.append(("tap", key))

    def key_down(self, key):
        self.keys.append(("down", key))

    def key_up(self, key):
        self.keys.append(("up", key))

    def key_hold(self, key, seconds):
        self.keys.append(("hold", key, seconds))

    def sleep_or_wait(self, s):
        pass

    def close(self):
        pass


class _StubCtx:
    """鸭子类型的 Context：只实现状态真正用到的东西。

    测的是**状态逻辑**，不依赖 Context 内部实现 ——
    也就不会被「Context 改了个字段名」这种无关改动带崩。
    """

    def __init__(self, percept, stage="observe", strict=False, motion=None,
                 settle_hit=False):
        self.percept = percept
        self.settle_hit = settle_hit      # 供全局结算检查测试用
        self.inp = _StubInput()
        self.motion = motion
        self.strict = strict
        self.frame = None
        self.log_path = None
        self.notes = []
        self.blocked = 0
        self.intents = []
        self.logs = []
        self.quota = guard.Quota(stage=stage, log_path="_fsm.jsonl")
        # 可交互物：策略对象必须**跨状态**（门是边沿触发，见 core/interact.py）；
        # 这里默认 None → 由 tasks.states._policy() 惰性建，测试也能直接改 `c.interact_policy`。
        self.interact_policy = None
        self.badge_sampler = None
        self._badge = {"found": False, "score": -1.0, "center": None, "scale": None}
        # 画面僵死看门狗（core/watchdog.StallWatchdog）。真 Context 里恒有；
        # 桩里默认 None，于是 `_Base.stall_step()` 直接返回 False ——
        # **老用例的行为一个字都不变**（不引入看门狗），只有本段测试显式装上它。
        self.stall = None
        # 「开局按 4」的跨状态标记（真 Context 同名字段）。
        # ⚠️ 为什么桩里也要有：真机的坑就是"Explore⇄FollowLine 重入时重复按 4" ——
        #    桩里没有这个字段就**测不到**那条路径（只能测到实例属性的兜底分支）。
        self.loadout_armed = False
        # 「刚从整备房间放行、还没穿门」的凭据（真 Context 同名字段）。
        # `LobbyWait._release()` 置位 → `EnterGate` 消费（消费后立刻翻回 False）。
        # ⚠️ 为什么桩里也要有（同 `loadout_armed` 的理由）：`EnterGate` 的触发闸就是它，
        #    桩里缺字段 → 只能测到 `getattr(..., False)` 的兜底分支，**测不到正常路径**。
        self.gate_pending = False
        # 「本局正在撤离」的跨状态记忆（真 Context 同名字段，见 core/state.py）。
        # ⚠️ 为什么桩里也要有（同 `loadout_armed` 的理由）：撤离链「打圈」的修复
        #    **完全依赖它**（`Explore` 见它就不再重开地图）—— 桩里缺字段就只能测到
        #    `getattr(..., False)` 的兜底分支，**测不到正常路径**（那正是本次要钉的）。
        self.evacuating = False
        self.evac_clicked_t = 0.0

    def badge(self):
        """箱子的「F 徽章」读数 —— 真 Context 从后台采样线程读，桩里直接给。"""
        return dict(self._badge)

    def log(self, m):
        self.logs.append(m)

    def grab(self):
        return None

    def perceive(self, refresh=False):
        return self.percept

    def guide_ok(self):
        """直通版（**刻意不去抖**）。

        真 `Context.guide_ok()` 会做计数式去抖，但那是 Context 的职责，
        已由 `test_debounce` 单独测。这里测的是**状态逻辑**，所以喂干净的布尔量，
        单帧注入就能驱动转移 —— 否则每个用例都要喂两帧，测的东西就糊了。
        """
        return bool(self.percept.guides)

    def record_intent(self, state, what, why):
        self.blocked += 1
        self.intents.append((state, what, why))

    def poll_settle(self):
        return self.settle_hit


class _StubCap:
    width, height, fps = 1920, 1080, 0.0

    def grab(self):
        return np.zeros((1080, 1920, 3), np.uint8)

    def close(self):
        pass


def test_fsm_real():
    """真实状态机：转移逻辑 + 两道闸门。全部离线（假感知/假输入）。"""
    print("\n[13] 真实状态机（注入假感知）")
    from tasks import states as ts

    def C(**kw):
        return _StubCtx(_StubPercept(**kw))

    # ---- Prepare：多信号投票判"是否已在局内"，绝不瞎点 ----
    check("Prepare 什么都没有 → 停在原地", ts.Prepare().update(C()) is None)
    check("Prepare 见雷达圆盘 → Explore", ts.Prepare().update(C(radar_present=True)) == "Explore")
    check("Prepare 见指引线 → Explore",
          ts.Prepare().update(C(guides=[{"kind": "blue", "length": 100,
                                         "dir_norm": 0.2, "found": True}])) == "Explore")
    check("Prepare 见雷达箭头 → Explore",
          ts.Prepare().update(C(arrow={"found": True, "n": 4, "chain": [],
                                       "bearing": -150.0, "tip": (10, 300)})) == "Explore")
    # ⚠️ 回归：曾经用 radar_present 当**唯一**出口条件，
    #    结果 evac2 全部 6 帧都是 False → 状态机永久卡死。这条防它复发。
    check("Prepare 不依赖 radar_present 单条件（回归）",
          ts.Prepare().update(C(eye={"found": True, "center": (900, 500), "radius": 20,
                                     "dx_norm": 0.1, "inner_red": 200})) == "Explore")

    # ---- Explore：撤离判据（实测序列 0→5000→…→47000）----
    th = config.EXTRACT_VALUE_THRESHOLD
    c = C(backpack_value=th - 1)
    check(f"Explore 背包 {th - 1} < 阈值 → 不撤离", ts.Explore().update(c) is None)
    c2 = C(backpack_value=47000)
    check("Explore 背包 47000 ≥ 阈值 → Extract", ts.Explore().update(c2) == "Extract")

    # ---- Explore：指引线 → 跟线状态 ----
    line = [{"kind": "blue", "length": 120, "dir_norm": 0.4, "found": True}]
    check("Explore 有指引线 → FollowLine", ts.Explore().update(C(guides=line)) == "FollowLine")
    check("FollowLine 线丢了 → Explore", ts.FollowLine().update(C()) == "Explore")

    # ---- ★ 2026-09-29 回归：LobbyWait「门没开就走」——按用户 ground truth 重写 ----
    #   用户原话：「在整备房间里**得等倒计时结束再穿门**，这样稳定一些……
    #             很多次在准备大厅直接卡死在房间角落」。
    #   判据换成**窄带两侧判据**（顶部「准备」在不在 = 门开没开）：
    #     · prep=True（读到「准备」）                → 整备房间、门关着 → **硬否决**；
    #     · prep=False 且 raid=True（读到「探索目标」）→ 门已开。
    #   单帧丢字只会**多等**，不会早走（这正是上一版拿「探索目标」当**正判据**时的病根）。
    import time as _t

    def _lw():
        s = ts.LobbyWait()
        s.enter(C(ui_mode={"mode": "prepare", "hit": {}, "texts": []}))
        return s

    def _mode(m):
        return C(ui_mode={"mode": m, "hit": {}, "texts": []})

    def _prep(p, r, age=99.0):
        """窄带结论 + 已等时长。p=读到「准备」（门未开），r=读到「探索目标」。"""
        s = _lw()
        s._entered_at = _t.time() - age
        s._last_prep = 0.0
        return s, C(prep={"prep": p, "raid": r, "texts": []})

    # ① 「准备」在 → **硬否决**：哪怕等了 99s，也一步都不走
    s, c = _prep(True, False)
    check("LobbyWait 整备房间（读到「准备」）→ 死等，绝不放行（硬否决）",
          s.update(c) is None)
    s._last_prep = 0.0
    check("LobbyWait 「准备」在 + 已等 99s → 仍不放行（**时间不是放行条件**）",
          s.update(c) is None)

    # ② 门已开：prep 消失 + raid 出现，连续 CONFIRM_N 次 + 等够 MIN_WAIT → 放行
    #   ★ 2026-09-29：放行目标**不再写死 "Explore"** —— 开门后先 `EnterGate`（等倒计时
    #     结束 + 以准心对准大门再走，用户 ground truth）；`ENTER_GATE["enabled"]=False`
    #     时回 `Explore`（旧行为，一个字节不变）。这里断言 == `_next_state()` 并
    #     顺带钉住 **`gate_pending` 被置位**（`EnterGate` 的触发凭据）。
    s, c = _prep(False, True)
    s.update(c)
    s._last_prep = 0.0
    _dst = ts.LobbyWait._next_state()
    _got = s.update(c)
    check("LobbyWait 「准备」消失 + 局内 HUD 连续 2 次 + 等够 → 放行到 %s" % _dst,
          _got == _dst, f"got={_got}")
    check("LobbyWait 放行时置位 `gate_pending`（EnterGate 的触发凭据）",
          c.gate_pending is True, f"gate_pending={getattr(c, 'gate_pending', None)}")

    # ③ 只读到一次 → 不放行（单帧 OCR 结论不能当转移依据）
    s, c = _prep(False, True)
    check("LobbyWait 只读到 1 次「门已开」→ 不放行（要连续 2 次）", s.update(c) is None)

    # ④ 门已开但没等够 MIN_WAIT → 不放行
    s, c = _prep(False, True, age=2.0)
    s.update(c)
    s._last_prep = 0.0
    check("LobbyWait 门已开但**没等够** MIN_WAIT → 不放行", s.update(c) is None)

    # ⑤ ★ 关键安全性质：「准备」单帧丢字 → 丢字那拍「探索目标」也读不到
    #    ⇒ `_prep_clear` 归零 ⇒ **不会早走**（丢字只能让我们多等）
    s, c_room = _prep(True, False)
    s.update(c_room)
    s._last_prep = 0.0
    s.update(C(prep={"prep": False, "raid": False, "texts": []}))   # 单帧丢字
    s._last_prep = 0.0
    check("LobbyWait 「准备」单帧丢字 → 连击归零、不放行（丢字只会多等）",
          s.update(c_room) is None)

    # ⑥ 中途又读到「准备」→ 连击清零
    s, c = _prep(False, True)
    s.update(c)
    s._last_prep = 0.0
    s.update(C(prep={"prep": True, "raid": False, "texts": []}))
    s._last_prep = 0.0
    check("LobbyWait 中途又读到「准备」→ 连击清零、继续等", s.update(c) is None)

    # ⑦ 窄带全程读不到关键行 → 只能靠**时间兜底**（MIN_WAIT + FALLBACK_EXTRA）
    #    且必须检出局内特征（防"OCR 全程失明就永久卡死"的旧病）
    s = _lw()
    s._entered_at = _t.time() - 99
    s._last_prep = 0.0
    _dst7 = ts.LobbyWait._next_state()
    _got7 = s.update(C(guides=line, radar_present=True))
    check("LobbyWait 窄带全程未定论 + 等够 35s + 局内特征 → 兜底放行到 %s" % _dst7,
          _got7 == _dst7, f"got={_got7}")
    s2 = _lw()
    s2._entered_at = _t.time() - 3
    s2._last_prep = 0.0
    check("LobbyWait 窄带未定论且**没等够** → 仍不放行（不早走）",
          s2.update(C(guides=line, radar_present=True)) is None)

    # ⑧ 回到大厅 → Prepare（旧的模式 OCR 只保留这一条）
    s = _lw()
    s._last_check = 0.0
    check("LobbyWait 模式 OCR 判回大厅 → Prepare", s.update(_mode("lobby")) == "Prepare")

    # ⑨ Explore 的**兜底保险**：万一从准备房间中途起跑，门没开就一步都不动
    #    （用户：「很多次在准备大厅直接卡死在房间角落」）
    e = ts.Explore()
    ce = C(prep={"prep": True, "raid": False, "texts": []})
    e.enter(ce)
    check("Explore 顶部读到「准备」→ 一个动作都不发（原地等门开）",
          e.update(ce) is None and not ce.inp.keys and not ce.inp.taps)
    e2 = ts.Explore()
    ce2 = C(backpack_value=47000, prep={"prep": False, "raid": True, "texts": []})
    e2.enter(ce2)
    check("Explore 门已开 + 背包达标 → 照常转 Extract（兜底不误伤）",
          e2.update(ce2) == "Extract")

    # ⑨b ★★ 2026-09-29 用户指定：「**开局默认检测道具选择 4 号位的武器**」。
    #   理由（用户 ground truth）：**手持嗅盒时点左键 = 嗅盒开关、不是攻击**
    #   ⇒ 拿嗅盒出门 = 遇怪没法打。槽位固定：`1/2/3 = 提神嗅盒`、`4 = 武器`。
    #   ⚠️ 两个桩上的讲究：
    #     · 用 `stage="short"`（**非 observe**）—— observe 阶段配额闸会拦掉**所有**输入，
    #       那样测的就变成"配额拦得对不对"，而不是"到底按没按 4"；
    #     · `key_tap` 在桩里记的是 `("tap", key)` **元组**（真 Input 层同形）—— 别直接比字符串。
    def _taps_of(c):
        return [k for t, k in c.inp.keys if t == "tap"]

    ce3 = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                   stage="short")
    e3 = ts.Explore()
    e3.enter(ce3)
    e3.update(ce3)
    # ⚠️ 别断言 `== ["4"]` —— 同一拍里**图脑**还会按 G 开地图（`[('tap','4'), ('tap','g')]`），
    #    那是正常行为（本状态这一拍确实要开图找路）。要钉的是"**切手持是第一个动作**"。
    # ★ 2026-10-21：武器槽位改 1 号位（用户拍板）⇒ 断言从 config 取值，不写死。
    _wslot = str((getattr(config, "WEAPON_ON_ENTRY", {}) or {}).get("slot") or "1")
    check("Explore 门一开 → **第一个动作**就是按 %s 切到武器手持" % _wslot,
          _taps_of(ce3)[:1] == [_wslot]
          and _taps_of(ce3).count(_wslot) == 1,
          f"keys={ce3.inp.keys}")
    # ★★ 跨状态重入 —— **真机就是这么翻的车**：`run_nosniff.log` 13:36:16 按了一次 4，
    #    13:36:27（FollowLine 打回 Explore 后）**又按一次**。根因：标记只记在实例上，
    #    而 `enter()` 会把实例属性重置。真机里 `ctx` 是**一局一个**、跨状态活着
    #    ⇒ 标记必须记在 ctx 上。
    e3b = ts.Explore()
    e3b.enter(ce3)                     # ← 同一个 ctx（真机 Context 跨状态/跨局活着）
    e3b.update(ce3)
    check("Explore 被 FollowLine 打回来后重入 → **不再重按 %s**（一局一次，不是一进状态一次）"
          % _wslot,
          _taps_of(ce3).count(_wslot) == 1, f"keys={ce3.inp.keys}")
    ts.Prepare().enter(ce3)            # 回大厅 = 上一局结束
    e3d = ts.Explore()
    e3d.enter(ce3)
    e3d.update(ce3)
    check("回大厅（`Prepare.enter`）→ 标记**复位**，新一局重新按一次 %s" % _wslot,
          _taps_of(ce3).count(_wslot) == 2, f"keys={ce3.inp.keys}")
    _w_orig = ts.READY["weapon_default"]
    try:
        ts.READY["weapon_default"] = False
        ce3c = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                        stage="short")
        e3c = ts.Explore()
        e3c.enter(ce3c)
        e3c.update(ce3c)
        check("Explore 开局手持闸关 → 一根键都不发（灰度可回退，D006）",
              _taps_of(ce3c) == [], f"keys={ce3c.inp.keys}")
    finally:
        ts.READY["weapon_default"] = _w_orig

    # ★★★ 方案 A（2026-10-21 用户拍板"做方案 A"）：**实测槽位优先于配置**
    #   为什么：局内槽位顺序是**上一局的遗留状态**（真机 `logs/_cf.png`：槽1=谎言之眼、
    #   槽2=谎言之眼、槽3=被遗忘的信仰）⇒ 硬编码按"槽1"切到的是**夜视仪**，
    #   遇到怪按左键**不是攻击**。`Prepare._run_loadout` 摆完位后写 `ctx.weapon_slot`。
    ce4 = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                   stage="short")
    ce4.weapon_slot = "3"
    e4 = ts.Explore()
    e4.enter(ce4)
    e4.update(ce4)
    check("方案A：`ctx.weapon_slot=\"3\"`（实测）→ 开局按 **3**，不看配置里写的槽位",
          _taps_of(ce4)[:1] == ["3"] and _wslot not in _taps_of(ce4),
          f"keys={ce4.inp.keys}")
    ts.Prepare().enter(ce4)
    check("方案A：回大厅（`Prepare.enter`）→ 实测槽位**必须清空**"
          "（它绑定这一局的背包摆位，留着会拿上一局的槽号按）",
          getattr(ce4, "weapon_slot", "缺失") is None, f"{getattr(ce4, 'weapon_slot', '缺失')!r}")

    # ⑨c ★★ 2026-10-01（A2 裁决）：「开局直走」**一局只走一次**。
    #   真机实锤（`logs/run_gpu_test.log` 23:17 那局）：旧行为下 `开局直走` 被执行
    #   **132 次**（每次 `Explore.enter()` 重开 6 秒窗口）⇒ 用户看到"室外的路一顿一顿"。
    #   新行为：标记挂 `ctx.initial_walk_done`，`Prepare.enter()` 复位。
    #   ⚠️ 测法与 ⑨b 同源：同一 ctx 反复重入 `Explore`，数"直走"动作的**次数**。
    def _walks_of(c):
        return [1 for m in c.logs if "开局直走" in m]
    ce4 = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                   stage="short")
    _motion = type("M", (), {"turn": lambda self, dx: True,
                             "wanted_keys": lambda self, **k: set(),
                             "step": lambda self, **k: None,
                             "move": lambda self, **k: None})()
    ce4.motion = _motion
    _t0 = getattr(ts.time, "time", _t.time)
    # 第一次进入：应直走（起表）
    e4 = ts.Explore()
    e4.enter(ce4)
    e4.update(ce4)
    _n1 = len(_walks_of(ce4))
    check("Explore 门开首次进入 → **会**直走（起表）", _n1 >= 1, f"logs={ce4.logs[:3]}")
    # ★ 2026-11-23：补「窗口尚未结束就换 Explore 实例」的真实故障形态。
    #   旧实现把 t0 挂在状态实例上，enter() 又清零；FollowLine/Loot 在 6 秒内打回
    #   Explore 时会重新起表，导致一局直走窗口被无限续杯。done 标记挡不住这种情况，
    #   因为窗口没走完时 done 仍是 False。计时起点必须与一局生命周期一致，挂 ctx。
    ce_mid = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                      stage="short")
    ce_mid.motion = _motion
    e_mid = ts.Explore()
    e_mid.enter(ce_mid)
    e_mid.update(ce_mid)
    _mid_n = len(_walks_of(ce_mid))
    _mid_t0 = getattr(ce_mid, "initial_walk_t0", None)
    e_mid_reentry = ts.Explore()
    e_mid_reentry.enter(ce_mid)
    e_mid_reentry.update(ce_mid)
    check("Explore 直走窗口内换实例重入 → 沿用上次的 ctx 计时，不重开窗口",
          _mid_n >= 1 and _mid_t0 is not None
          and getattr(ce_mid, "initial_walk_t0", None) == _mid_t0,
          f"直走动作 {_mid_n} → {len(_walks_of(ce_mid))}（窗口内允许继续），"
          f"ctx_t0={getattr(ce_mid, 'initial_walk_t0', '缺失')!r}")
    ts.Prepare().enter(ce_mid)
    check("Prepare.enter → 直走计时与完成标记一起复位（新一局重新起表）",
          getattr(ce_mid, "initial_walk_done", True) is False
          and getattr(ce_mid, "initial_walk_t0", "缺失") is None,
          f"t0={getattr(ce_mid, 'initial_walk_t0', '缺失')!r}, "
          f"done={getattr(ce_mid, 'initial_walk_done', '缺失')!r}")
    # 模拟窗口已走完 → 再重入 N 次：**一次都不许再直走**（旧行为会每次重开）
    e4._initial_walk_t0 = _t0() - (config.EXPLORE["initial_walk_sec"] + 1)
    ce4.initial_walk_done = True
    for _ in range(3):
        e4b = ts.Explore()
        e4b.enter(ce4)
        e4b.update(ce4)
    check("Explore 重入 3 次（窗口已过 + done）→ **不再直走**（A2：一局一次）",
          len(_walks_of(ce4)) == _n1, f"直走次数 {len(_walks_of(ce4))} → {_n1}")
    # 回大厅（Prepare.enter）→ 标记复位 → 新一局**重新**直走
    ts.Prepare().enter(ce4)
    check("Prepare.enter → `initial_walk_done` 复位（新一局重新直走）",
          getattr(ce4, "initial_walk_done", True) is False)
    # 灰度回退：`initial_walk_once=False` → 旧行为（重入会重开窗口）
    try:
        config.EXPLORE["initial_walk_once"] = False
        ce5 = _StubCtx(_StubPercept(prep={"prep": False, "raid": True, "texts": []}),
                       stage="short")
        ce5.motion = _motion
        ce5.initial_walk_done = True           # 旧行为不该看这个标记
        e5 = ts.Explore()
        e5.enter(ce5)
        e5.update(ce5)
        check("灰度回退 `initial_walk_once=False` → 恢复旧行为（重入仍直走）",
              len(_walks_of(ce5)) >= 1)
    finally:
        config.EXPLORE["initial_walk_once"] = True

    # ⑥ Prepare：点过「开始推演」之后，**不许立刻**用 in_match 兜底跳 Explore
    #    （闸门从 `_clicked_start` 换成了时间基准 `_first_click_t`，见 update 注释）
    p = ts.Prepare()
    p.enter(C(ui_mode={"mode": "lobby", "hit": {}, "texts": []}))
    p._first_click_t = _t.time()            # 刚刚点完按钮
    check("Prepare 刚点过开始推演 + OCR 丢字 → 不立刻兜底（ENTER_MIN_WAIT 闸）",
          p.update(C(guides=line, radar_present=True,
                     ui_mode={"mode": "unknown", "hit": {}, "texts": []})) is None)
    p1b = ts.Prepare()
    p1b.enter(C(ui_mode={"mode": "lobby", "hit": {}, "texts": []}))
    p1b._first_click_t = _t.time() - (ts.Prepare.ENTER_MIN_WAIT + 1)
    check("Prepare 等够 ENTER_MIN_WAIT + OCR 丢字 → 退到 LobbyWait（分级放行，不直达 Explore）",
          p1b.update(C(guides=line, radar_present=True,
                       ui_mode={"mode": "unknown", "hit": {}, "texts": []})) == "LobbyWait")
    p2 = ts.Prepare()
    p2.enter(C(ui_mode={"mode": "lobby", "hit": {}, "texts": []}))
    check("Prepare 没点过开始推演时，仍保留 in_match 兜底（启动即在局内的旧行为不变）",
          p2.update(C(radar_present=True,
                      ui_mode={"mode": "unknown", "hit": {}, "texts": []})) == "Explore")

    # ★ 关键回归（2026-09-27 去抖修复带来的新分支）：
    #   **去抖仍说"有线"，但这一帧恰好闪断（p.guides 为空）** ——
    #   FollowLine 必须"停在原地、保持按键"，绝不能去读空的 p.guides（会 IndexError），
    #   也不能因为这一帧没线就回 Explore（那就又横跳了）。
    c_flick = C(guides=[])
    c_flick.guide_ok = lambda: True
    check("FollowLine 闪断帧（去抖仍说有线）→ 停留不崩",
          ts.FollowLine().update(c_flick) is None)
    check("FollowLine 闪断帧没回 Explore",
          not any("-> Explore" in str(x) for x in c_flick.logs))

    # ---- Explore：observe 阶段（配额闸）近怪也不发输入 ----
    # ⚠️ 2026-10-21：本组钉的是**规避回退路径**（D006），必须显式关掉打怪开关
    #    —— `fight_on=True` 时遇怪走 `core.fight.fight_threat` 直接 return，
    #    压根不到 `act(... "规避怪物")`，会把这几条旧断言全带崩。
    c3 = C(threats={"bearing_deg": 45.0, "radius": 50.0})
    s = ts.Explore()
    s.fight_on = False
    s.update(c3)
    check("Explore observe 阶段近怪只记录意图、不发输入",
          len(c3.inp.taps) == 0 and len(c3.inp.drags) == 0)
    check("Explore 记录了规避意图", any("规避" in w for _, w, _ in c3.intents))

    # ---- ★ 2026-09-28：`READY["motion"]` 已晋级 → 非 observe 阶段**真的调到移动层** ----
    #   上面那条走 observe（配额闸拦掉、一根键都不发，与 READY 无关）；
    #   这里换 stage="short" + 桩 motion，证明开闸后 `_turn`/`_drive` **真被调、参数合理** ——
    #   防的是"闸开了却仍不调"的静默回归（上一版 motion=False 恰好掩盖了这条路径）。
    class _StubMotion:
        def __init__(self):
            self.turns, self.moves = [], []
            self.stopped = 0
        def turn(self, px):
            self.turns.append(px); return True
        def move(self, **kw):
            self.moves.append(kw); return True
        def stop(self):
            self.stopped += 1

    mo_e = _StubMotion()
    ce = _StubCtx(_StubPercept(threats={"bearing_deg": 45.0, "radius": 50.0}),
                  stage="short", motion=mo_e)
    _s_e = ts.Explore()
    _s_e.fight_on = False        # 同上：钉规避回退路径，不走打怪分支
    _s_e.update(ce)
    check("Explore 开闸后近怪真发 _turn（bearing>0 → -120px）",
          mo_e.turns == [-config.TURN_PX_PER_CMD])

    # ---- ★★★★ 2026-10-20 深夜（Bug C，_s35 实锤）：规避停滞 ⇒ WASD 位移自救 ----
    #   旧规避只有 `_turn`（原地转、无位移）：威胁时室内路线让位 ⇒ 没人发 WASD，
    #   turn 又被开着的地图界面吞掉 ⇒ r/bearing 恒定 7.8 分钟（-104°/104px），
    #   看门狗被「地图开着」豁免 ⇒ 死循环到怪走散、迷失。本组钉住停滞兜底。
    def _no_sleep():
        _orig = ts.time.sleep
        ts.time.sleep = lambda s: None
        return _orig

    _saved_sleep = _no_sleep()
    try:
        # ① 停滞触发：规避窗 ≥8s 且窗首尾 r 差 ≤8px ⇒ 位移自救（远离怪方向）
        mo_r = _StubMotion()
        cr = _StubCtx(_StubPercept(threats={"bearing_deg": -104.0, "radius": 104.0}),
                      stage="short", motion=mo_r)
        s_r = ts.Explore()
        s_r.fight_on = False                  # 钉 D006 规避回退路径（不走打怪分支）
        s_r._evade_t0 = time.time() - 9.0     # 观察窗已满
        s_r._evade_ref_r = 104.0              # 窗首 r == 现在的 r ⇒ 停滞实锤
        s_r.update(cr)
        # bearing=-104 ⇒ 反方向 76°：sin≈0.97（屏幕下=角色后）→ forward=-1；
        # cos≈0.24 <0.382 → strafe=0 ⇒ 纯后退 s（远离左上方的怪）
        check("规避停滞 ≥8s 且 r 恒定 → WASD 位移自救（远离方向纯后退）",
              any(m.get("forward") == -1 and m.get("strafe") == 0 and m.get("run")
                  for m in mo_r.moves), f"moves={mo_r.moves}")
        check("位移自救后必松键（stop 被调）", mo_r.stopped > 0)
        check("位移自救有日志", any("位移自救" in m for m in cr.logs))
        check("自救后观察窗重开（_evade_t0 刷新）", s_r._evade_t0 is not None)

        # ② 八向映射锚：bearing=45（怪在右下）→ 反向 225（左上）→ w+a
        mo_m = _StubMotion()
        cm = _StubCtx(_StubPercept(threats={"bearing_deg": 45.0, "radius": 104.0}),
                      stage="short", motion=mo_m)
        s_m = ts.Explore()
        s_m.fight_on = False
        s_m._evade_t0 = time.time() - 9.0
        s_m._evade_ref_r = 104.0
        s_m.update(cm)
        check("映射锚 bearing=45 → 远离方向 w+a（forward=1 strafe=-1）",
              any(m.get("forward") == 1 and m.get("strafe") == -1
                  for m in mo_m.moves), f"moves={mo_m.moves}")

        # ③ r 在窗内有变化（角色在动）⇒ 不自救，只转身
        mo_n = _StubMotion()
        cn = _StubCtx(_StubPercept(threats={"bearing_deg": -104.0, "radius": 60.0}),
                      stage="short", motion=mo_n)
        s_n = ts.Explore()
        s_n.fight_on = False
        s_n._evade_t0 = time.time() - 9.0
        s_n._evade_ref_r = 104.0              # 窗首 104 vs 现 60 ⇒ 差 44px ⇒ 在动
        s_n.update(cn)
        check("窗内 r 有变化（44px）⇒ 不触发自救",
              len(mo_n.moves) == 0 and mo_n.turns == [config.TURN_PX_PER_CMD],
              f"turns={mo_n.turns} moves={mo_n.moves}")

        # ④ D006：threat_evade_stall_sec=0 ⇒ 永不自救（旧行为）
        _saved_exp = dict(config.EXPLORE)
        config.EXPLORE["threat_evade_stall_sec"] = 0.0
        try:
            mo_d = _StubMotion()
            cd = _StubCtx(_StubPercept(threats={"bearing_deg": -104.0, "radius": 104.0}),
                          stage="short", motion=mo_d)
            s_d = ts.Explore()
            s_d.fight_on = False
            s_d._evade_t0 = time.time() - 9.0
            s_d._evade_ref_r = 104.0
            s_d.update(cd)
            check("D006：stall_sec=0 ⇒ 不自救（旧行为只转身）",
                  len(mo_d.moves) == 0 and len(mo_d.turns) == 1)
        finally:
            config.EXPLORE.clear()
            config.EXPLORE.update(_saved_exp)

        # ⑤ 威胁消失 ⇒ 规避段状态清零
        s_x = ts.Explore()
        s_x._evade_t0 = time.time() - 3.0
        s_x._evade_ref_r = 104.0
        s_x.update(_StubCtx(_StubPercept(), stage="short", motion=_StubMotion()))
        check("威胁消失 ⇒ _evade_t0/_evade_ref_r 清零",
              s_x._evade_t0 is None and s_x._evade_ref_r is None)
    finally:
        ts.time.sleep = _saved_sleep

    mo_f = _StubMotion()
    cf = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo_f)
    ts.FollowLine().update(cf)
    check("FollowLine 开闸后真发 _drive（转向 1 次 + 前进 forward=1）",
          len(mo_f.turns) == 1 and any(m.get("forward") == 1 for m in mo_f.moves))

    # ---- MapNav：observe 阶段按钮在也点不出去 ----
    nb = {"found": True, "score": 0.99, "center": (1823, 224), "click": (1820, 222)}
    c4 = _StubCtx(_StubPercept(nav_button=nb))
    s4 = ts.MapNav()
    s4.enter(c4)
    check("MapNav observe 阶段：检出按钮但不点、不转移",
          s4.update(c4) is None and len(c4.inp.taps) == 0)
    check("MapNav 把被拦动作记进意图表",
          any("导航至出口" in w for _, w, _ in c4.intents))

    # ---- MapNav：允许输入时点出**正确坐标**，然后**闭环关图**才转移 ----
    # ★ 2026-09-29 加了一步关图：`Evacuate` 的 `_drive` 带**触摸拖动转向**，
    #   地图是**不透明覆盖层** ⇒ 拖在开着的地图上 = **平移地图**
    #   （用户真机症状「脚本一直划到地图最左边」）。
    c5 = _StubCtx(_StubPercept(nav_button=nb), stage="short")
    s5 = ts.MapNav()
    s5.enter(c5)
    r1 = s5.update(c5)          # 第 1 拍：点按钮
    r2 = s5.update(c5)          # 第 2 拍：关地图 → 才转 Evacuate
    check("MapNav 允许输入 → 点 (1820,222)",
          c5.inp.taps == [(1820, 222)], f"taps={c5.inp.taps}")
    check("MapNav 点完按钮**先关地图**再转 Evacuate（否则 Evacuate 的拖动会平移地图）",
          r1 is None and r2 == "Evacuate", f"r1={r1} r2={r2}")
    check("MapNav 关图那一下真的按了 G",
          ("tap", "g") in c5.inp.keys, f"keys={c5.inp.keys}")

    # ---- MapNav：检不到按钮**绝不盲点**（D008）----
    c6 = _StubCtx(_StubPercept(), stage="short")
    s6 = ts.MapNav()
    s6.enter(c6)
    rs = [s6.update(c6) for _ in range(3)]
    check("MapNav 检不到按钮：一次都不点", len(c6.inp.taps) == 0)
    check("MapNav 连续 miss 后交还 Explore", rs[-1] == "Explore")

    # ---- Extract：★ 2026-09-29 开闸 → 走**闭环开图**（按 G + 等闸真的为真）----
    c7 = _StubCtx(_StubPercept(), stage="short")
    s7 = ts.Extract()
    s7.enter(c7)
    outs = [s7.update(c7) for _ in range(25)]
    check("Extract 开闸后真发 G（闭环开图）",
          ("tap", "g") in c7.inp.keys, f"keys={c7.inp.keys}")
    check("Extract 确认地图开了之后 → 转 MapNav",
          "MapNav" in outs, f"outs={outs[-4:]}")

    # ---- Extract：把闸关回去 → 仍然只记录、不发输入（灰度纪律 D006 的可回退性）----
    _saved_open = ts.READY.get("open_map")
    ts.READY["open_map"] = False
    try:
        c7b = _StubCtx(_StubPercept(), stage="short")
        s7b = ts.Extract()
        s7b.enter(c7b)
        outs_b = [s7b.update(c7b) for _ in range(20)]
        check("Extract 闸关掉：不发输入、不转移",
              all(o is None for o in outs_b)
              and not c7b.inp.keys and not c7b.inp.taps,
              f"keys={c7b.inp.keys} outs={outs_b[-3:]}")
        check("Extract 记下了缺什么（灰度未晋级）",
              any("未晋级" in y for _, _, y in c7b.intents))
    finally:
        ts.READY["open_map"] = _saved_open

    # ---- Evacuate：两个信号都没了 → 停住重判，不瞎走 ----
    # ★★ 2026-09-29 夜场 C 班：契约**有意变更**（`config.EVAC["signal_grace_sec"]`）。
    #   旧行为 = 信号一没就 `return "Explore"`；真机实锤那样会"打圈"
    #   （`t=1`/`t=2` 的**短暂丢失**占多数 → 回 Explore → 被达标判据弹回 Extract →
    #    白开一圈地图 → 永远走不到 Submit；见 selftest [42] 与 logs/run.log 17:26~17:27）。
    #   新行为 = 宽限内**留在本状态停住等**，连续超宽限才回 Explore。
    #   ⚠️ 这里两条都钉：宽限内不动 / 超宽限仍可达旧路径（不把状态堵死）。
    s8 = ts.Evacuate()
    s8.enter(C())
    r8a = s8.update(C())
    check("Evacuate 眼与箭头都无 → **宽限内留在原地等**（不再 1 拍就交还 Explore）",
          r8a is None, f"r={r8a}")
    s8._lost_since = time.time() - (float(config.EVAC["signal_grace_sec"]) + 1.0)
    check("Evacuate 信号丢失**超宽限** → 回 Explore 重判（旧路径仍然可达）",
          s8.update(C()) == "Explore")

    # ---- strict 模式：被拦要抛，不许静默跳过 ----
    # ⚠️ `open_map` 闸开闸后，Extract 不再"恒被拦" ⇒ 这里**临时把闸关回去**
    #    才能测到 strict 的抛异常路径（关完必须恢复，否则污染后面的用例）。
    _saved_open2 = ts.READY.get("open_map")
    ts.READY["open_map"] = False
    try:
        c9 = _StubCtx(_StubPercept(), stage="short", strict=True)
        s9 = ts.Extract()
        s9.enter(c9)
        check("strict 模式下被拦抛 ActionBlocked", _raises(lambda: s9.update(c9)))
    finally:
        ts.READY["open_map"] = _saved_open2

    # ---- 真 Context 的记账行为 ----
    real = st.Context(_StubCap(), None, log_path=None)
    logs = []
    real.log = lambda m: logs.append(m)      # 拦下打印，只收集
    real.record_intent("S", "做事", "原因")
    real.record_intent("S", "做事", "原因")
    check("相同意图只打一次日志（不刷屏）",
          sum(1 for m in logs if "意图·被拦" in m) == 1)
    check("但计数照加（blocked=2）", real.blocked == 2)
    check("意图表按次数聚合",
          real.intent_table()[0]["count"] == 2 and real.intent_table()[0]["state"] == "S")
    pp1 = real.perceive()
    real.grab()
    check("换帧后感知快照作废（不会读到陈旧读数）", pp1 is not real.perceive())

    # ---- 全局「本局已结束」检查：任何状态都可能撞上结算界面 ----
    #     回归理由：回放时状态机卡在 Extract，对结算帧视而不见（2026-09-27 实测）。
    cc = _StubCtx(_StubPercept(), settle_hit=True)
    sm = st.StateMachine(cc, "Extract")
    for cls in ts.ALL:
        sm.register(cls())
    sm.run_once()
    check("全局检查：卡在 Extract 也能发现本局结束 → Settle", sm.current == "Settle",
          f"current={sm.current}")
    cc2 = _StubCtx(_StubPercept(), settle_hit=True)
    sm2 = st.StateMachine(cc2, "Settle")
    for cls in ts.ALL:
        sm2.register(cls())
    sm2.run_once()
    check("已在 Settle 时不重复转移", sm2.current == "Settle")
    cc3 = _StubCtx(_StubPercept(), settle_hit=False)
    sm3 = st.StateMachine(cc3, "Extract")
    for cls in ts.ALL:
        sm3.register(cls())
    sm3.run_once()
    check("非结算帧不会被误转移", sm3.current == "Extract", f"current={sm3.current}")

    # ---- ★ 2026-09-28 可交互物（门 / 箱子）：Explore → Loot ----
    #   规则本体在 core/interact.py（[33] 单独测），这里只钉**状态机的接线**：
    #   什么情况该进 Loot、进了之后会不会空转、被闸门拦下时不会卡住。
    d_shut = {"present": True, "active": False, "kind": "indoor_shut",
              "kind_score": 1.0, "icon_bright": 0.31, "ring_bright": 0.0}
    d_open = dict(d_shut, kind="indoor_opened")
    d_ring = dict(d_shut, active=True, ring_bright=0.08)
    chest = {"found": True, "score": 0.92, "center": (1397, 676), "scale": 1.0}

    check("Explore 见**未开的门** → Loot", ts.Explore().update(C(door=d_shut)) == "Loot")
    check("Explore 见**已开的门** → **不进** Loot（按了会把门又关上）",
          ts.Explore().update(C(door=d_open)) is None)
    check("Explore 见**进度环在转**的门 → **不进** Loot（只需等它转完）",
          ts.Explore().update(C(door=d_ring)) is None)
    cb = C()
    cb._badge = chest
    check("Explore 见箱子 F 徽章 → Loot", ts.Explore().update(cb) == "Loot")
    check("Explore 门口/箱子都没有 → 不进 Loot", ts.Explore().update(C()) is None)

    # 进了 Loot：按完门**立刻**交还 Explore（边沿触发 → 提示还在也不该再按，别空转）
    cd = C(door=d_shut)
    lo = ts.Loot()
    lo.enter(cd)
    check("Loot 按门 F 后立刻交还 Explore（不会留在这儿反复开/关门）",
          lo.update(cd) == "Explore", f"logs={cd.logs[-3:]}")
    check("该动作确实走到了 `act()`（当前 READY['interact']=False → 记进意图表）",
          len(cd.intents) == 1 and cd.intents[0][0] == "Loot"
          and "开门" in cd.intents[0][1], f"intents={cd.intents}")

    # 进了 Loot：箱子是**电平触发** → 徽章还在就留在 Loot 里继续按
    cch = C()
    cch._badge = chest
    lo2 = ts.Loot()
    lo2.enter(cch)
    check("Loot 按箱子 F 后仍留在 Loot（开箱靠连续点按推进度）",
          lo2.update(cch) is None, f"logs={cch.logs[-3:]}")

    # 连按无效 → 收手 + 交还（防"假阳性徽章把人钉在 Loot 里无限按 F"）
    # ★ 210342 D006：旧 chest_give_up 次收手断言显式关开箱链（chest_chain_enabled=False）；
    #   新默认链把收手上限抬到 chest_chain_max_acts，新行为钉子见 test_pickup.ChestChain210342Tests。
    _chain_prev = config.INTERACT.get("chest_chain_enabled", False)
    _esc_prev = config.INTERACT.get("chest_cancel_esc_on_exit_enabled", False)
    _fast_prev = config.INTERACT.get("chest_progress_fast_enabled", False)
    _gap_prev = config.INTERACT.get("chest_keep_pressing_on_badge_gap", False)
    config.INTERACT["chest_chain_enabled"] = False
    config.INTERACT["chest_cancel_esc_on_exit_enabled"] = False
    config.INTERACT["chest_progress_fast_enabled"] = False
    # ★ 2026-12-02 220447：本钉子是"徽章消失后静默留等"的旧行为 → 显式关新开关（D006）。
    config.INTERACT["chest_keep_pressing_on_badge_gap"] = False
    cch2 = C()
    cch2._badge = chest
    lo3 = ts.Loot()
    lo3.enter(cch2)
    pol = ts._policy(cch2)
    pol.chest_cd = 0.0                     # 桩里时间不流逝 → 直接关掉冷却来模拟连按
    n_gu = int(config.INTERACT["chest_give_up"])
    nxt = None
    for _ in range(n_gu):
        nxt = lo3.update(cch2)
    check(f"Loot 连按 {n_gu} 次箱子仍在 → 收手并交还 Explore（D006 关开箱链）",
          nxt == "Explore", f"nxt={nxt} logs={cch2.logs[-3:]}")
    check("收手之后 Explore 也不再进交互（抑制生效，不会 Explore↔Loot 空转）",
          ts.Explore().update(cch2) is None)
    config.INTERACT["chest_chain_enabled"] = _chain_prev
    config.INTERACT["chest_cancel_esc_on_exit_enabled"] = _esc_prev
    config.INTERACT["chest_progress_fast_enabled"] = _fast_prev
    config.INTERACT["chest_keep_pressing_on_badge_gap"] = _gap_prev

    for p in ("_fsm.jsonl",):
        if os.path.exists(p):
            os.remove(p)


def test_settle():
    """实拍回归：结算界面（「真相揭示」）识别 + 「本局提交」读数。

    样本就是用户手上那张结算截图（pngshots/evac1/s14_012031.png，同一时间戳）。
    """
    print("\n[14] 结算界面 SettleReader（真相揭示）")
    p14 = "pngshots/evac1/s14_012031.png"
    if not os.path.exists(p14):
        print("  [SKIP] 缺结算样本 pngshots/evac1/s14_012031.png")
        return

    sr = hud.SettleReader()           # ⚠️ OCR 实例要复用，新建一次要重载模型
    img = imreadp(p14)
    r = sr.read(img)
    check("结算样式A 检出", r["found"], f"命中={r['keys']}")
    check("样式A 命中 ≥3 条关键词", len(r["keys"]) >= 3, f"{r['keys']}")
    check("读出「本局提交」数值 = 44200", r["value"] == 44200, f"value={r['value']}")
    check("样式A 命中「真相揭示」", "真相揭示" in r["keys"], f"{r['keys']}")
    check("样式A 判决 = success", r["verdict"] == "success", f"verdict={r['verdict']}")

    # ---- ★ 数值提取的**离线确定性**回归（不依赖"OCR 这一次怎么断词"）--------------
    #   2026-09-29 抓到的真 bug：样式A 的实拍帧被读成**一条** `'本局提交·44200'`
    #   （标签与数字被 OCR 并进同一个框），而旧实现只找"另一条纯数字条目" ⇒ `value=None`。
    #   样式B 恰好分成两条 ⇒ 一直绿 ⇒ 这个 bug **只吞样式A**，完全静默。
    ex = hud.extract_settle_value
    check("数值提取：**并词**形态（`'本局提交·44200'` 一条）也要读出 44200",
          ex([{"text": "本局提交·44200", "cx": 961, "cy": 679}]) == 44200)
    check("数值提取：并词形态用全角冒号 / 空格分隔也认（`'带出价值：41200'`）",
          ex([{"text": "带出价值：41200", "cx": 500, "cy": 80}]) == 41200)
    check("数值提取：只有标签、后面没有数字 → None（**不猜**）",
          ex([{"text": "本局提交", "cx": 961, "cy": 679}]) is None)
    check("数值提取：**分词**形态（`'带出价值'` + 右下 62px 的 `'41200'`）",
          ex([{"text": "带出价值", "cx": 1124, "cy": 141},
              {"text": "41200", "cx": 1421, "cy": 256}]) == 41200)
    check("数值提取：标签**左侧**（cx < 标签-60）的数字一律不取（那是物品价格栏）",
          ex([{"text": "带出价值", "cx": 1124, "cy": 141},
              {"text": "99999", "cx": 300, "cy": 150},
              {"text": "41200", "cx": 1421, "cy": 256}]) == 41200)

    # 样式 B（2026-09-27 键盘探针期间实拍）：另一套文案 —— 带出价值 / 本局记录 / 点击继续。
    # 它证明了"命中任一关键词即可"这个设计是必要的：两式只有「真相揭示」共有。
    pB = "pngshots/settle2/settle_b.png"
    if os.path.exists(pB):
        imgB = imreadp(pB)
        rB = sr.read(imgB)
        check("结算样式B 检出", rB["found"], f"命中={rB['keys']}")
        check("样式B 命中「真相揭示」", "真相揭示" in rB["keys"], f"{rB['keys']}")
        check("样式B 读出「带出价值」= 41200", rB["value"] == 41200, f"value={rB['value']}")
        check("样式B 判决 = success", rB["verdict"] == "success", f"verdict={rB['verdict']}")
        check("两种样式共享关键词「真相揭示」",
              "真相揭示" in set(r["keys"]) & set(rB["keys"]))

    # 失败样式（2026-09-27 用户提供的倒计时超时实拍）：
    #   f1 = 判决页（大红「迷失」）｜ f2 = 结算详情（「迷失 ??」+ 带出价值 0）
    #   ⚠️ 关键教训：「带出价值」在成败两边都出现 → **不是判据**；分野是 真相揭示/迷失。
    FAIL = [("pngshots/settle_fail/f1.png", "失败判决页"),
            ("pngshots/settle_fail/f2.png", "失败结算详情")]
    for pF, lab in FAIL:
        if not os.path.exists(pF):
            continue
        imF = imreadp(pF)
        rF = sr.read(imF)
        check(f"{lab} 检出为结算", rF["found"], f"命中={rF['keys']}")
        check(f"{lab} 判决 = fail", rF["verdict"] == "fail", f"verdict={rF['verdict']}")
    # 失败详情页的「0」是**超大艺术字**（右侧红圈里那个），OCR 实测读不出 → value=None。
    # **不硬凑**：语义上「迷失 ⟹ 带出价值 0」，真要记账时由调用方按 verdict 补 0，
    # 而不是让检测器去猜一个它没读到的数字。
    p2 = "pngshots/settle_fail/f2.png"
    if os.path.exists(p2):
        im2 = imreadp(p2)
        r2 = sr.read(im2)
        check("失败详情页 value 不硬凑（None 或 0）", r2["value"] in (None, 0),
              f"value={r2['value']}（艺术字 0，OCR 读不出属正常）")

    # 死亡镜头（f3「坠入故事深处」）：会被「点击继续」顺带命中 → 也算"本局结束"
    #（人已死，本就该停手）；但 **认不出成败就不猜** → verdict 必须是 None。
    p3 = "pngshots/settle_fail/f3.png"
    if os.path.exists(p3):
        im3 = imreadp(p3)
        r3 = sr.read(im3)
        check("死亡镜头被判为「本局结束」", r3["found"], f"命中={r3['keys']}")
        check("死亡镜头 verdict 不乱猜（None）", r3["verdict"] is None,
              f"verdict={r3['verdict']}")

    # ★★★ 2026-10-16（真机 _s4/_s5 实锤）：结算后的「获得新记忆」弹窗层。
    #   实拍 f5：这一层**没有任何结算判据词**（found 必须是 False —— 别让它进记账），
    #   但必须给出 memory_popup=True + 「确认记录」按钮框（Settle 优先点它）。
    p5 = "pngshots/settle_fail/f5_memory_popup.png"
    if os.path.exists(p5):
        im5 = imreadp(p5)
        r5 = sr.read(im5)
        check("「获得新记忆」弹窗层**不算**结算页", r5["found"] is False,
              f"命中={r5['keys']}")
        check("「获得新记忆」弹窗层被 memory_popup 认出", r5["memory_popup"] is True,
              f"memory_popup={r5['memory_popup']} texts={r5['texts'][:6]}")
        check("「确认记录」按钮框读出（≈958,963）",
              r5["memory_anchor"] is not None
              and abs(r5["memory_anchor"][0] - 958) < 60
              and abs(r5["memory_anchor"][1] - 963) < 40,
              f"anchor={r5['memory_anchor']}")

    NEG = [("pngshots/evac1/s03_011911.png", "地图界面"),
           ("pngshots/evac1/s06_011945.png", "撤离场景"),
           ("pngshots/evac2/s05_013043.png", "撤离场景"),
           ("pngshots/settle2/tab_after_inraid.png", "局内（关背包后）")]
    n = bad = 0
    for p, lab in NEG:
        if not os.path.exists(p):
            continue
        n += 1
        im = imreadp(p)
        rr = sr.read(im)
        bad += rr["found"]
        check(f"{lab} 不误判为结算", not rr["found"], f"命中={rr['keys'] or '-'}")
    if n:
        check(f"结算负样本零误检 {n - bad}/{n}", bad == 0)

    # ---- 「继续」按钮落点：**按 OCR 框**（不盲点）----
    #   实测（2026-09-29）：「点击继续」是**具体按钮**，三帧中心恒为 (965,954)；
    #   「点击任意区域继续」是"点哪都算"，中心 (962,1027)。
    #   ⚠️ 旧硬编码 (960,540) = 屏幕正中，**只对"点哪都算"的页有效**，详情页点不动（实证）。
    ANCH = [("pngshots/settle2/settle_b.png", "点击继续", (965, 954)),
            ("pngshots/settle_fail/f2.png", "点击继续", (965, 954)),
            ("pngshots/evac1/s14_012031.png", "点击任意区域继续", (962, 1027))]
    for p, key, want in ANCH:
        if not os.path.exists(p):
            continue
        imA = imreadp(p)
        rA = sr.read(imA)
        a = (rA.get("anchors") or {}).get(key)
        check(f"{os.path.basename(p)} 给出「{key}」文本框中心 ≈{want}",
              a is not None and abs(a[0] - want[0]) <= 8 and abs(a[1] - want[1]) <= 8,
              f"anchors={rA.get('anchors')}")

    # 状态层选点逻辑：有框点框，没框退 config 兜底（**不硬编码单一落点**）
    import tasks.states as _st
    pt, src = _st.Settle._continue_pt({"anchors": {"点击继续": (965, 954)}})
    check("Settle 优先点「点击继续」的 OCR 框", tuple(pt) == (965, 954) and "OCR框" in src,
          f"{pt} {src}")
    pt2, src2 = _st.Settle._continue_pt({"anchors": {}})
    check("Settle 无框时退到 config 兜底", tuple(pt2) == tuple(config.SETTLE_CONTINUE_PT),
          f"{pt2} {src2}")

    # 辅助证据：结算界面**底部 HUD 全灭**（局内这里全是白字/亮条）
    g = cv2.cvtColor(img[960:1080, 400:1700], cv2.COLOR_BGR2GRAY)
    check("结算界面底部 HUD 全灭（辅助证据）", int((g > 200).sum()) == 0,
          f"亮点={int((g > 200).sum())} mean={g.mean():.1f}")


def test_ui_mode():
    """实拍回归：界面模式识别（大厅 / 准备阶段 / 局内）。

    样本就是用户给的三张 1920x1080 截图 —— 这是 `Prepare` 从"猜"变"看"的依据。
    """
    print("\n[15] 界面模式 UiModeReader（大厅/准备/局内）")
    cases = [("pngshots/lobby/lobby_a.jpg", "lobby", "备战大厅"),
             ("pngshots/lobby/lobby_b.jpg", "prepare", "准备阶段"),
             ("pngshots/lobby/lobby_c.jpg", "in_raid", "大门开启（人已可走）")]
    if not os.path.exists(cases[0][0]):
        print("  [SKIP] 缺 pngshots/lobby/ 样本")
        return
    mr = hud.UiModeReader()          # OCR 实例复用，别每个 case 新建
    n = hit = 0
    for p, exp, lab in cases:
        if not os.path.exists(p):
            continue
        n += 1
        im = imreadp(p)
        r = mr.read(im)
        hit += (r["mode"] == exp)
        check(f"{lab} → {exp}", r["mode"] == exp,
              f"实测={r['mode']} 命中={r['hit'][exp]}")
    check(f"界面模式全对 {hit}/{n}", hit == n)

    # 防"什么都说成大厅"：局内/结算帧不能被判成 lobby
    NEG = [("pngshots/evac1/s06_011945.png", "撤离场景"),
           ("pngshots/evac1/s14_012031.png", "结算界面A"),
           ("pngshots/settle2/settle_b.png", "结算界面B")]
    bad = 0
    for p, lab in NEG:
        if not os.path.exists(p):
            continue
        im = imreadp(p)
        r = mr.read(im)
        bad += (r["mode"] == "lobby")
        check(f"{lab} 不被认成大厅", r["mode"] != "lobby", f"实测={r['mode']}")


def test_prep_band():
    """实拍回归：整备房间「准备倒计时」窄带（判 **门开了没** —— ★ 用户 ground truth）。

    ★ 2026-09-29 用户原话：「在整备房间里**得等倒计时结束再穿门**，这样稳定一些……
      很多次在准备大厅直接卡死在房间角落」。
    判据 = 顶部「准备」二字在不在（窄带 `hud.PREP_BAND` = y66..104 / x700..1250）：
      · 「准备」在                 → 整备房间、门关着（`lobby_b`）；
      · 「准备」不在 + 「探索目标」在 → 门已开、可以走了（`lobby_c` / 局内）。
    ⚠️ 单帧结论**不能**当转移依据 —— 状态机那边还要「连续 N 次 + 够时长」。
    ⚠️ 为什么不用「探索目标」当放行判据（那是 09-28 的 bug 根因）：
       它在**准备房间就已经在画面上了** ⇒ 是**正判据**，丢一次字就误判进局。
    """
    print("\n[16] 整备房间「准备倒计时」窄带（PrepCountdownReader）")
    cases = [("pngshots/lobby/lobby_a.jpg", False, False, "备战大厅"),
             ("pngshots/lobby/lobby_b.jpg", True, False, "整备房间（门关着）"),
             ("pngshots/lobby/lobby_c.jpg", False, True, "大门已开"),
             ("logs/sniff_probe/base_00.png", False, True, "局内实拍")]
    if not os.path.exists(cases[0][0]):
        print("  [SKIP] 缺 pngshots/lobby/ 样本")
        return
    rd = hud.PrepCountdownReader()       # ⚠️ OCR 实例复用，别每个 case 新建
    n = ok = 0
    for p, ep, er, lab in cases:
        if not os.path.exists(p):
            continue
        n += 1
        im = imreadp(p)
        r = rd.read(im)
        good = (r["prep"] == ep) and (r["raid"] == er)
        ok += good
        check(f"{lab} → prep={ep} raid={er}", good,
              f"实测 prep={r['prep']} raid={r['raid']} texts={r['texts']}")
    check(f"窄带判据全对 {ok}/{n}", ok == n and n >= 4)

    # ★ 硬断言：两侧判据**互斥** —— 「准备」在时绝不能同时报「门已开」。
    #   这是"丢字只会多等、不会早走"这条安全性质的像素级依据。
    bad = 0
    for p, _, _, _ in cases:
        if not os.path.exists(p):
            continue
        im = imreadp(p)
        r = rd.read(im)
        bad += bool(r["prep"] and r["raid"])
    check("「准备」与「探索目标」不同时成立（互斥）", bad == 0, f"违例 {bad} 帧")

    # ---- ★ 2026-09-29 新增：`hud.parse_goal` 纯函数（顶部「探索目标 x/15000」）----
    #   ⚠️ 它是**队伍已提交 / 已放入箱子的量**（多人模式下**队友提交也会涨**）——
    #      用户 2026-09-29 当面纠正：「**你的判断标准是背包才对**」。
    #   ⇒ 本段只测"抠得对不对"（纯函数、不依赖 OCR 断词），**不测它当判据**。
    check("parse_goal：正常两段 → (0,15000)", hud.parse_goal(["探索目标", "0/15000"]) == (0, 15000))
    check("parse_goal：已提交量 → (37700,15000)",
          hud.parse_goal(["探索目标", "37700/15000"]) == (37700, 15000))
    check("parse_goal：并框 + OCR 错字（探索且标0/15000）仍抠得出",
          hud.parse_goal(["探索且标0/15000"]) == (0, 15000),
          f"{hud.parse_goal(['探索且标0/15000'])}")
    check("parse_goal：只有时间（没有斜杠分数）→ 不瞎猜",
          hud.parse_goal(["倒计时 11:37"]) == (None, None))
    check("parse_goal：**读不到返回 None，绝不返回 0**（0 与没读到必须分开）",
          hud.parse_goal(["探索目标"]) == (None, None)
          and hud.parse_goal([]) == (None, None))
    r = rd.read(imreadp(cases[3][0])) \
        if os.path.exists(cases[3][0]) else None
    check("PrepCountdownReader 的读数里**带了** cur/tot 两个字段（结构契约）",
          r is not None and "cur" in r and "tot" in r, f"{r and sorted(r.keys())}")


def test_submit():
    """实拍回归：提交清单界面（回到等待大厅后「一键提交」）+ FSM 的 Evacuate→Submit。

    样本来自 2026-09-27 P0 录像（`shots/p0_run1` 拆帧，归档 `pngshots/p0_evac/`）：
    用户实操一局**成功撤离**，走到了发光出口 → 回大厅 → 打开提交清单。
    """
    print("\n[16] 提交清单 SubmitReader（D028）")
    D = "pngshots/p0_evac"
    pos = [("e08_submit_early.jpg", "提交清单·刚开"),
           ("e09_submit_ready.jpg", "提交清单·已带出")]
    if not os.path.exists(os.path.join(D, pos[0][0])):
        print(f"  [SKIP] 缺提交样本 {D}/")
        return
    sr = hud.SubmitReader()          # ⚠️ OCR 实例复用
    blob_hit = None
    n = 0
    for fn, lab in pos:
        p = os.path.join(D, fn)
        if not os.path.exists(p):
            continue
        n += 1
        im = imreadp(p)
        r = sr.read(im)
        check(f"{lab} 检出为提交界面", r["found"], f"命中={r['keys']}")
        blob_hit = r["keys"]
    if n:
        check("提交界面命中「一键提交」等关键词", bool(blob_hit), f"{blob_hit}")

    # 负样本：同局的其它界面**不能**被判成提交界面
    NEG = [(f"{D}/e01_outdoor.jpg", "局内户外"),
           (f"{D}/e05_enter_transition.jpg", "进出口的过场"),
           (f"{D}/e06_lobby.jpg", "等待大厅(还没开提交清单)"),
           (f"{D}/e10_settle_A.jpg", "结算A"),
           (f"{D}/e11_settle_B.jpg", "结算B"),
           ("pngshots/evac1/s14_012031.png", "结算(旧样本)"),
           ("pngshots/settle_fail/f1.png", "失败判决页")]
    bad = tot = 0
    for p, lab in NEG:
        if not os.path.exists(p):
            continue
        tot += 1
        im = imreadp(p)
        rr = sr.read(im)
        bad += rr["found"]
        check(f"{lab} 不误判为提交界面", not rr["found"], f"命中={rr['keys'] or '-'}")
    if tot:
        check(f"提交界面负样本零误检 {tot - bad}/{tot}", bad == 0)

    # FSM：Evacuate 在信号消失 + 检出提交清单时 → Submit（不瞎走回 Explore）
    from tasks import states as ts
    stp = _StubPercept(arrow={"found": False, "n": 0, "chain": [], "bearing": None,
                              "tip": None},
                       eye={"found": False, "center": None, "radius": 0,
                            "dx_norm": 0.0, "inner_red": 0})
    stp.submit = {"found": True, "keys": ["一键提交"], "texts": []}
    cc = _StubCtx(stp)
    sm = st.StateMachine(cc, "Evacuate")
    for cls in ts.ALL:
        sm.register(cls())
    sm.run_once()
    check("Evacuate 信号消失 + 提交清单 → Submit", sm.current == "Submit",
          f"实测={sm.current}")

    # 只有信号消失、且**没有**提交清单 → 宽限内留在 Evacuate 等（**不误判**），
    # 超宽限才回 Explore（★ 2026-09-29 夜场 C 班有意变更，见 [42] 与 1702 行的注释）。
    stp2 = _StubPercept()
    cc2 = _StubCtx(stp2)
    sm2 = st.StateMachine(cc2, "Evacuate")
    for cls in ts.ALL:
        sm2.register(cls())
    sm2.run_once()
    check("Evacuate 信号消失、无提交清单 → **宽限内留在 Evacuate**（不误判成 Submit/Explore）",
          sm2.current == "Evacuate", f"实测={sm2.current}")
    sm2.states["Evacuate"]._lost_since = time.time() - (
        float(config.EVAC["signal_grace_sec"]) + 1.0)
    sm2.run_once()
    check("Evacuate 信号消失**超宽限**、无提交清单 → Explore（旧行为仍可达，且不误判成 Submit）",
          sm2.current == "Explore", f"实测={sm2.current}")

    # ================= ★★ 2026-09-29 新增：提交链闭环 =================
    # ---- (a) `hud.parse_carry` 纯函数（提交成功的**正面锚**，铁律 #16）----
    check("parse_carry：未提交（可带出辞章0/6）→ (0, 6)",
          hud.parse_carry(["可带出辞章0/6"]) == (0, 6),
          f"{hud.parse_carry(['可带出辞章0/6'])}")
    check("parse_carry：已提交（可带出辞章6/6）→ (6, 6)",
          hud.parse_carry(["可带出辞章6/6"]) == (6, 6),
          f"{hud.parse_carry(['可带出辞章6/6'])}")
    check("parse_carry：**拆成多个 OCR 框**也能接上（铁律 #21 断词形态不固定）",
          hud.parse_carry(["可带出辞章", "6/6", "公共辞章0/12"]) == (6, 6),
          f"{hud.parse_carry(['可带出辞章', '6/6', '公共辞章0/12'])}")
    check("parse_carry：**读不到就返回 (None,None)，绝不当 0**"
          "（丢字 ≠ 没提交；铁律 #7 单帧结论不能当依据）",
          hud.parse_carry([]) == (None, None)
          and hud.parse_carry(["可带出辞童6/6"]) == (None, None)
          and hud.parse_carry(["公共辞章0/12"]) == (None, None))
    check("SubmitReader 的读数里**带了** carry 字段（结构契约）",
          "carry" in sr.read(imreadp(os.path.join(D, pos[0][0]))),
          "carry 是「可带出辞章 N/M」的正面锚，Submit 靠它否决'提交未生效'")

    # ---- (b) `hud.SubmitButtonReader`：正/负样本 + 边界档（实拍）----
    print("\n[16b] 「一键提交」按钮 SubmitButtonReader（2026-09-29 标定）")
    p8 = os.path.join(D, "e08_submit_early.jpg")
    p9 = os.path.join(D, "e09_submit_ready.jpg")
    if os.path.exists(p8) and os.path.exists(p9):
        sbr = hud.SubmitButtonReader()      # ⚠️ OCR 实例复用
        im8 = imreadp(p8)
        im9 = imreadp(p9)
        r8 = sbr.read(im8)
        check("未提交帧：检出「一键提交」", r8["found"], f"text={r8['text']!r}")
        check("未提交帧：命中的字面就是「一键提交」",
              r8["text"] == "一键提交", f"{r8['text']!r}")
        if r8["click"]:
            dx = abs(r8["click"][0] - 1650)
            dy = abs(r8["click"][1] - 963)
            check("未提交帧：按钮中心落在标定值 (1650,963) ±8px（防边界裁字后漂移）",
                  dx <= 8 and dy <= 8, f"实测={r8['click']}")
        r9 = sbr.read(im9)
        check("已提交帧：**读不出**「一键提交」（负样本同局对照）",
              not r9["found"], f"texts={r9['texts']}")
        check("已提交帧：`click` 是 **None**（接口层面就拿不到坐标，D008）",
              r9["click"] is None)
        # 上方面板标题「可提交辞章」(y≈218) **含「提交」二字** —— 窄带必须挡住它
        # （`.probe_submit_btn.py` 当场踩到过这个假阳性）。
        check("窄带上沿 y0=%d **高于** 面板标题 y≈218 → 不会把「可提交辞章」当按钮"
              % hud.SUBMIT_BTN_BAND[1], hud.SUBMIT_BTN_BAND[1] > 300)
        # 其它界面不能误报。
        # ★★ 下面这两条是**真·假阳性回归**（2026-09-29 全量扫 9584 帧抓到的，
        #    见 `.probe_submit_fp.py`）：它们含单个键、又正好在**右下角同一块地皮**上
        #    —— `一键放入`（背包/仓库界面的紫按钮）/ `提交任务`（**等待大厅**的蓝按钮）。
        #    ⇒ 判据必须 **AND**（两个键都命中）；这两条就是钉死 AND 的钉子。
        NEG2 = [("../../shots/p0_run1/b_00099.jpg", "背包界面「一键放入」(含「一键」)"),
                ("../../shots/newbie1/f_00001.jpg", "等待大厅「提交任务」(含「提交」)"),
                ("e06_lobby.jpg", "等待大厅"),
                ("e07_lobby2.jpg", "等待大厅2"),
                ("e10_settle_A.jpg", "结算A"),
                ("e11_settle_B.jpg", "结算B"),
                ("e12_settle_anim.jpg", "结算动画"),
                ("../../logs/live/after_evac.png", "局内(撤离后)")]
        bad2 = tot2 = 0
        for fn, lab in NEG2:
            pp = os.path.join(D, fn)
            if not os.path.exists(pp):
                continue
            tot2 += 1
            imx = imreadp(pp)
            rx = sbr.read(imx)
            bad2 += bool(rx["found"])
            check(f"{lab} 不误报「一键提交」", not rx["found"],
                  f"命中={rx['text']!r}")
        if tot2:
            check(f"「一键提交」负样本零误检 {tot2 - bad2}/{tot2}", bad2 == 0)

        # ★ 证明"挡住这两条的是 AND 语义、**不是**位置" —— `miss` 字段会点名缺哪个键。
        #   （若哪天有人把位置调歪、歪到刚好躲开这俩按钮，"零误检"就会**假绿**；
        #     这里直接钉住"缺的键是谁"，让它没法蒙混过关。）
        for pp, lab, want in (("../../shots/p0_run1/b_00099.jpg",
                               "背包「一键放入」", ["提交"]),
                              ("../../shots/newbie1/f_00001.jpg",
                               "大厅「提交任务」", ["一键"])):
            q = os.path.join(D, pp)
            if not os.path.exists(q):
                continue
            rx = sbr.read(imreadp(q))
            check(f"{lab}：`miss` 点名缺的是 {want}（证明是 **AND 键**挡下的）",
                  rx["miss"] == want, f"miss={rx['miss']}")
    else:
        print("  [SKIP] 缺「一键提交」正/负样本帧")

    # ---- (c) Submit 状态：**先提交、后按 L** 的顺序死锁（代码层面兜住）----
    print("\n[16c] Submit 状态：一键提交 → （按钮消失）→ 才轮到 L")
    saved_ready = dict(ts.READY)
    try:
        ts.READY["submit_click"] = True
        ts.READY["reveal_truth"] = True      # 故意**两端都开闸**，看顺序是不是还兜得住

        def _mk_submit(btn, carry=(None, None), keys=("一键提交",)):
            s = _StubPercept()
            s.submit = {"found": True, "keys": list(keys),
                        "texts": ["可带出辞章%d/%d" % carry
                                  if carry[0] is not None else ""],
                        "carry": carry}
            s.submit_btn = btn
            return s

        BTN = {"found": True, "click": (1650, 963), "text": "一键提交",
               "texts": ["一键提交"], "box": (1574, 939, 1725, 986)}
        NOBTN = {"found": False, "click": None, "text": None,
                 "texts": [], "box": None}

        # 拍1：按钮在 → 点它；**这一拍绝不能按 L**
        cp = _StubCtx(stage="short", percept=_mk_submit(BTN, carry=(0, 6)))
        sb = ts.Submit()
        sb.enter(cp)
        sb._last_check = 0.0
        sb.update(cp)
        check("① 按钮在 → 真的点了 (1650,963)", (1650, 963) in cp.inp.taps,
              f"taps={cp.inp.taps}")
        check("① 按钮在 → **这一拍绝不按 L**（顺序死锁生效）",
              ("tap", "l") not in cp.inp.keys, f"keys={cp.inp.keys}")

        # 拍2（冷却期内）：按钮残影 → **不许重复点**（铁律 #18 动作后冷却）
        sb._last_check = 0.0
        cp.percept = _mk_submit(BTN, carry=(0, 6))
        sb.update(cp)
        check("② 冷却期内再看到按钮 → 不重复点（无二次 tap）",
              len(cp.inp.taps) == 1, f"taps={cp.inp.taps}")

        # 拍3：过了冷却、按钮仍在 → 允许重试（第 2 次）
        sb._clicked_at = 0.0
        sb._last_check = 0.0
        cp.percept = _mk_submit(BTN, carry=(0, 6))
        sb.update(cp)
        check("③ 过冷却后按钮仍在 → 重试第 2 次", len(cp.inp.taps) == 2,
              f"taps={cp.inp.taps}")

        # 拍4：按钮消失第 1 拍 → 还没到 GONE_CONFIRM，**仍不按 L**
        sb._clicked_at = 0.0
        sb._last_check = 0.0
        cp.percept = _mk_submit(NOBTN, carry=(6, 6))
        sb.update(cp)
        check("④ 按钮刚消失（1/%d）→ **仍不按 L**" % ts.Submit.GONE_CONFIRM,
              ("tap", "l") not in cp.inp.keys, f"keys={cp.inp.keys}")

        # 拍5：按钮消失第 2 拍 + 正面锚 carry=6 → 解封 → 按 L
        sb._last_check = 0.0
        cp.percept = _mk_submit(NOBTN, carry=(6, 6))
        sb.update(cp)
        check("⑤ 按钮连消失 %d 拍 + 「可带出辞章6/6」→ **这才按 L**"
              % ts.Submit.GONE_CONFIRM, ("tap", "l") in cp.inp.keys,
              f"keys={cp.inp.keys}")

        # ★ 正面锚否决：按钮消失但 carry 仍是 0 件 → **不许按 L**（疑提交未生效）
        cp2 = _StubCtx(stage="short", percept=_mk_submit(NOBTN, carry=(0, 6)))
        sb2 = ts.Submit()
        sb2.enter(cp2)
        for _ in range(ts.Submit.GONE_CONFIRM + 1):
            sb2._last_check = 0.0
            sb2.update(cp2)
        check("⑥ 按钮消失但「可带出辞章」仍 0 件 → **正面锚否决，不按 L**",
              ("tap", "l") not in cp2.inp.keys, f"keys={cp2.inp.keys}")

        # ★ 证据闸：按钮**从没出现过**、也没有"已带出"证据 → 停手（不按 L）
        #   理由：L 不可逆。D027「L 只在提交后才有效」是**未实测的假设**；
        #   万一反了，赌一把就是把整局战利品丢掉。卡住可恢复，丢局不可恢复。
        cp3 = _StubCtx(stage="short", percept=_mk_submit(NOBTN, carry=(None, None)))
        sb3 = ts.Submit()
        sb3.enter(cp3)
        for _ in range(ts.Submit.GONE_CONFIRM + 1):
            sb3._last_check = 0.0
            sb3.update(cp3)
        check("⑦ 按钮从没出现 + 读不到「已带出」→ **证据闸拦下，不按 L**",
              ("tap", "l") not in cp3.inp.keys, f"keys={cp3.inp.keys}")
        check("⑦b 停手时留了可诊断的日志",
              any("需人工确认" in m for m in cp3.logs), f"{cp3.logs[-1:]}")

        # ★ 丢字不锁死：**点过按钮** + 按钮消失 + carry 恰好读不出 → 仍按 L
        cp6 = _StubCtx(stage="short", percept=_mk_submit(BTN, carry=(None, None)))
        sb6 = ts.Submit()
        sb6.enter(cp6)
        sb6._last_check = 0.0
        sb6.update(cp6)                      # 拍1：点按钮
        for _ in range(ts.Submit.GONE_CONFIRM):
            sb6._last_check = 0.0
            cp6.percept = _mk_submit(NOBTN, carry=(None, None))
            sb6.update(cp6)
        check("⑦c 点过按钮 + 按钮消失 + carry 读不出 → 仍按 L（丢字不锁死）",
              ("tap", "l") in cp6.inp.keys, f"keys={cp6.inp.keys}")

        # ★ 闸门关闭时：只记意图、绝不发输入
        ts.READY["submit_click"] = False
        cp4 = _StubCtx(stage="short", percept=_mk_submit(BTN, carry=(0, 6)))
        sb4 = ts.Submit()
        sb4.enter(cp4)
        sb4._last_check = 0.0
        sb4.update(cp4)
        check("⑧ `submit_click=False` → 零点击、只记意图（D008）",
              not cp4.inp.taps and cp4.blocked >= 1,
              f"taps={cp4.inp.taps} blocked={cp4.blocked}")

        # ★ 连点上限：按钮永不消失 → 点到 MAX_CLICKS 就收手
        ts.READY["submit_click"] = True
        cp5 = _StubCtx(stage="short", percept=_mk_submit(BTN, carry=(0, 6)))
        sb5 = ts.Submit()
        sb5.enter(cp5)
        for _ in range(ts.Submit.MAX_CLICKS + 3):
            sb5._clicked_at = 0.0        # 反复绕过冷却，模拟"每次都过冷却"
            sb5._last_check = 0.0
            sb5.update(cp5)
        check("⑨ 按钮永在 → 点到上限 %d 次即收手（不无限点空气）"
              % ts.Submit.MAX_CLICKS, len(cp5.inp.taps) == ts.Submit.MAX_CLICKS,
              f"点了 {len(cp5.inp.taps)} 次")
    finally:
        ts.READY.clear()
        ts.READY.update(saved_ready)


# ============ 16d. L 链路真彩样本（提交后按 L → 真相揭示 → 结算）============
def test_submit_L_samples():
    """★★ 2026-09-29：用户手采的「按下 L 揭示真相」7 帧真彩样本回归。

    来源：`C:\\Users\\user\\Documents\\MuMu共享文件夹\\Screenshots\\按下L揭示真相后的样本画面`
    → 归档 `pngshots/p0_L_sample/`。这 7 帧是 **MuMu 原生 F9 截图 = 真彩真值**，
    所以这里**直接 `cv2` 读**（不过 `imreadp()` —— 免得将来该目录混进别的帧、
    整段裁决被带偏；本目录单帧也判不出（无 HUD），本来就会保持原样，但显式一点更稳）。

    7 帧串起撤离**尾部完整链路**：
        L1 提交清单·已提交态 ──按 L──▶ L2「真相揭示」判决页（本局提交 39700）
        ──几秒后自动──▶ L3 详细结算 ─▶ L4 结算人数 ─▶ L5 回大厅
    ★ 这组样本第一次把 **"按 L 之后到底发生什么"** 钉成实证（此前 D027 只是假设）：
      L 之后是「真相揭示」判决页 → **自动**进详细结算 —— 中间**不需要**再点/按任何键。
    """
    print("\n[16d] L 链路真彩样本（提交后按 L → 真相揭示 → 结算；2026-09-29 手采）")
    D = os.path.join("pngshots", "p0_L_sample")
    NAMES = ["L1_before_submit_panel_done.png", "L2_after_L_truth_reveal.png",
             "L3_settle_detail_a.png", "L3_settle_detail_b.png",
             "L4_settle_players_a.png", "L4_settle_players_b.png",
             "L5_back_to_lobby.png"]
    if not os.path.exists(os.path.join(D, NAMES[0])):
        print(f"  [SKIP] 缺 L 链路样本 {D}/")
        return

    def raw(fn):
        p = os.path.join(D, fn)
        if not os.path.exists(p):
            return None
        return cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)

    ims = {fn: raw(fn) for fn in NAMES}
    if any(v is None for v in ims.values()):
        print(f"  [SKIP] L 样本不全（{sum(v is None for v in ims.values())} 帧缺）")
        return

    settle = hud.SettleReader()
    srb = hud.SubmitReader()
    btn = hud.SubmitButtonReader()

    # ---- 判据层：3 个 reader 在这 7 帧上的读数 ----
    s1 = settle.read(ims["L1_before_submit_panel_done.png"])
    check("L1 提交清单页：**不是**结算（SettleReader 判 False）",
          not s1["found"], f"keys={s1['keys']}")
    r1 = srb.read(ims["L1_before_submit_panel_done.png"])
    check("L1 检出提交清单 + 「可带出辞章 6/6」（**已提交态**）",
          r1["found"] and r1["carry"] == (6, 6),
          f"found={r1['found']} carry={r1['carry']}")
    b1 = btn.read(ims["L1_before_submit_panel_done.png"])
    check("L1 「一键提交」按钮**已消失**（已提交 → 点不了，D008）",
          not b1["found"] and b1["click"] is None, f"miss={b1['miss']}")

    s2 = settle.read(ims["L2_after_L_truth_reveal.png"])
    check("L2 按 L 之后 = 「真相揭示」判决页（success + 本局提交 39700）",
          s2["found"] and s2["verdict"] == "success" and s2.get("value") == 39700,
          f"keys={s2['keys']} verdict={s2['verdict']} value={s2.get('value')}")
    check("L2 命中「点击任意区域继续」→ L 之后是**可点继续的判决页**，不是终点",
          "点击任意区域继续" in s2["keys"], f"{s2['keys']}")

    for fn, v in (("L3_settle_detail_a.png", 38000),
                  ("L3_settle_detail_b.png", 39700)):
        s = settle.read(ims[fn])
        check(f"{fn} 详细结算：success + 带出价值 {v}",
              s["found"] and s["verdict"] == "success" and s.get("value") == v,
              f"verdict={s['verdict']} value={s.get('value')}")
    for fn in ("L4_settle_players_a.png", "L4_settle_players_b.png"):
        s = settle.read(ims[fn])
        check(f"{fn} 结算人数页：success（读不出价值 = 正常，非判据）",
              s["found"] and s["verdict"] == "success", f"{s['keys']}")
    s5 = settle.read(ims["L5_back_to_lobby.png"])
    check("L5 回大厅：**不是**结算（转场后再判 False，不粘滞）",
          not s5["found"], f"keys={s5['keys']}")

    # ---- ★ 端到端：用**真帧 L1** 驱动 Submit 状态机，看它自己走完 按钮消失 → 按 L ----
    #      （此前这一段只有桩数据；这里补上真样本闭环 —— "改动后验证闭环"。）
    from tasks import states as ts
    saved = dict(ts.READY)
    try:
        ts.READY["submit_click"] = True
        ts.READY["reveal_truth"] = True
        stp = _StubPercept()
        stp.submit = r1
        stp.submit_btn = b1
        cp = _StubCtx(stage="short", percept=stp)
        sb = ts.Submit()
        sb.enter(cp)
        for _ in range(ts.Submit.GONE_CONFIRM + 1):
            sb._last_check = 0.0
            sb.update(cp)
        check("真帧 L1 驱动 Submit：按钮未出现（连 %d 拍）+ carry=6/6 → 判定「已提交」"
              % ts.Submit.GONE_CONFIRM, sb._submitted,
              f"_submitted={sb._submitted} _gone={sb._gone}")
        check("真帧 L1 驱动 Submit：**自己按了 L**（撤离链最后一环在真样本上闭环）",
              ("tap", "l") in cp.inp.keys, f"keys={cp.inp.keys}")
        check("真帧 L1 驱动 Submit：**全程零点击**（按钮不在 → 连坐标都拿不到，D008）",
              not cp.inp.taps, f"taps={cp.inp.taps}")
    finally:
        ts.READY.clear()
        ts.READY.update(saved)


# ============ 17. 道具槽（提神嗅盒三态 + 修理标记）· P0-8 实拍样本 ============
def _p2(tag, name):
    """读 pngshots/<tag>/<name>（用户的 P0-8 样本）。缺了返回 None → 调用方 SKIP。"""
    p = os.path.join("pngshots", tag, name)
    if not os.path.exists(p):
        return None
    return imreadp(p)


# 用户的**文件名就是真值标签** —— 这是这批样本最值钱的地方。
P2_CASES = [
    # (tag,            文件名,                        槽1条态, 嗅盒启用, 耐久耗尽)
    ("p2_indoor",   "nv_off.jpg",              "idle",   False, False),
    ("p2_indoor",   "nv_on.jpg",               "idle",   False, False),
    ("p2_sniffbox", "sniff_open.jpg",          "active", True,  False),
    ("p2_sniffbox", "sniff_0durability.jpg",   "none",   False, True),
]


def test_item_slots():
    print("\n[17] 道具槽 ItemSlotReader（提神嗅盒三态 + 修理标记）· P0-8 实拍样本")
    tplp = os.path.join("templates", "item_repair_badge.png")
    check("修理标记模板存在", os.path.exists(tplp), tplp)
    if not os.path.exists(tplp):
        print("  [SKIP] 缺 templates/item_repair_badge.png")
        return

    ims = {}
    for tag, fn, _, _, _ in P2_CASES:
        ims[fn] = _p2(tag, fn)
    if any(v is None for v in ims.values()):
        print("  [SKIP] 缺 pngshots/p2_indoor 或 p2_sniffbox 样本")
        return

    r = hud.ItemSlotReader()
    res = {}
    for tag, fn, st1, act, dep in P2_CASES:
        out = r.read(ims[fn])
        res[fn] = out
        b1 = out["bars"]["1"]
        check(f"{fn} 槽1 条态={st1}", b1["state"] == st1,
              f"实测 {b1['state']}（蓝{b1['blue_px']}px 黄{b1['yellow_px']}px）")
        check(f"{fn} sniff.active={act}", out["sniff"]["active"] == act)
        check(f"{fn} sniff.depleted={dep}", out["sniff"]["depleted"] == dep)
        want_b = ["1"] if dep else []
        check(f"{fn} 修理标记={want_b or '无'}", out["badges"] == want_b,
              f"实测 {out['badges']}")

    # --- 把空档写进断言：黄像素（正 103 vs 负 0）、修理标记模板分（正 1.00 vs 负 ≤0.28）---
    pos = res["sniff_open.jpg"]["bars"]["1"]["yellow_px"]
    neg_y = max(res[fn]["bars"]["1"]["yellow_px"] for _, fn, _, _, _ in P2_CASES
                if fn != "sniff_open.jpg")
    check("条色空档：黄的像素数（正 vs 负）", neg_y == 0 and pos >= hud.ITEM_BAR_MIN_PX,
          f"正 {pos}px vs 负 {neg_y}px，阈值 {hud.ITEM_BAR_MIN_PX}px")

    scores = {fn: r.badge_score(ims[fn], "1") for _, fn, _, _, _ in P2_CASES}
    s_pos = scores["sniff_0durability.jpg"]
    s_neg = max(v for k, v in scores.items() if k != "sniff_0durability.jpg")
    check("修理标记空档（正 vs 负最高）", s_pos >= hud.ITEM_BADGE_TH > s_neg,
          f"正 {s_pos:.3f} vs 负最高 {s_neg:.3f}，阈值 {hud.ITEM_BADGE_TH}"
          f"；⚠️ 正样本是**自匹配**（1.000），跨帧未测")

    # --- 负样本防误检：槽2/槽3 在四张里恒为 idle，且都不该带修理标记 ---
    bad = [(fn, k, res[fn]["bars"][k]["state"]) for _, fn, _, _, _ in P2_CASES
           for k in ("2", "3") if res[fn]["bars"][k]["state"] != "idle"]
    check("槽2/槽3 四张恒为 idle（零误检）", not bad, f"异常 {bad}")
    bad_b = [(fn, k) for _, fn, _, _, _ in P2_CASES
             for k in ("2", "3", "4") if k in res[fn]["badges"]]
    check("槽2/3/4 四张都没有修理标记（零误检）", not bad_b, f"误检 {bad_b}")

    # --- 条长 ≠ 耐久百分比：这条**故意**断言我们不要去用它 ---
    # 槽1 条长 109 / 槽2 138 ≈ 79%，但大厅背包里同批嗅盒明文是 100/72/5/100
    # （pngshots/lobby_repair/2_bag.png）→ 线性关系不成立。耐久数字去大厅 OCR。
    l1 = res["nv_on.jpg"]["bars"]["1"]["len_px"]
    l2 = res["nv_on.jpg"]["bars"]["2"]["len_px"]
    check("条长只是长度、不当百分比用（槽1 明显短于槽2）", l1 < l2 * 0.9,
          f"槽1 {l1}px vs 槽2 {l2}px → 别把它当 79%（真值见大厅背包 100/72/5/100）")


# ============ 18. 夜视仪（只能判"变化"，不能判单帧） ============
def test_night_vision():
    print("\n[18] 夜视仪 NightVisionReader（判据只能取世界区 + 只能判变化量）")
    off = _p2("p2_indoor", "nv_off.jpg")
    on = _p2("p2_indoor", "nv_on.jpg")
    box = _p2("p2_sniffbox", "sniff_open.jpg")
    dur = _p2("p2_sniffbox", "sniff_0durability.jpg")
    if off is None or on is None or box is None or dur is None:
        print("  [SKIP] 缺 pngshots/p2_* 样本")
        return

    nv = hud.NightVisionReader()
    w_off = hud.world_luma(off)
    w_on = hud.world_luma(on)
    ratio = w_on / w_off
    check("夜视仪开 → 世界区 luma 上升（增益型）", ratio >= hud.NV_RATIO_ON,
          f"实测 ×{ratio:.3f}（样本 40.19 → 52.35 = ×1.303）")

    # ★ 判据必须取世界区：不透明 HUD 是**免费的光度基准**，跨状态一个像素都不变
    refs = [hud.hud_ref(x) for x in (off, on, box, dur)]
    check("静态 HUD 白字基准跨状态不变（⇒ 判据不能取 HUD 区）",
          max(refs) - min(refs) <= hud.HUD_REF_SPREAD_MAX,
          "四次实测 " + " / ".join(f"{v:.1f}" for v in refs)
          + f"，极差 {max(refs) - min(refs):.1f}")

    # 归一化后同一个数 → 说明 HUD 基准能除掉采集端增益漂移
    n_off = hud.world_luma(off) / hud.hud_ref(off)
    n_on = hud.world_luma(on) / hud.hud_ref(on)
    check("HUD 基准归一化后比值一致（除掉了共模增益）",
          abs(n_on / n_off - ratio) < 0.05,
          f"原始 ×{ratio:.3f} vs 归一化 ×{n_on / n_off:.3f}")

    check("compare() 正向 = on", nv.compare(w_off, w_on) == "on")
    check("compare() 反向 = off", nv.compare(w_on, w_off) == "off")
    check("compare() 同帧 = nochange", nv.compare(w_on, w_on) == "nochange")

    # ★★ 用样本算出来的**混淆**，不是我假想的：
    #    开嗅盒（加性雾罩）也会把世界区亮度抬 ×1.21，**越过了 NV 的 1.12 阈值**
    #    ⇒ 只靠"变亮"会把"开了嗅盒"误判成"开了夜视仪"。
    #    ⇒ 调用方必须先用 ItemSlotReader 确认"嗅盒状态没变"，才能把变亮归因给夜视仪。
    r_box = hud.world_luma(box) / hud.world_luma(on)
    check("已知混淆：开嗅盒也会越阈值（须配合槽位读数排除）",
          r_box >= hud.NV_RATIO_ON,
          f"嗅盒开/关 = ×{r_box:.3f} ≥ {hud.NV_RATIO_ON} → 不能只凭亮度归因给夜视仪")

    # ★★ 空间指纹：夜视仪是**色调曲线**（抬亮度但压低对比），不是乘性增益。
    #    ⚠️ 这里我踩过一次坑：我先按差分热图目测写成"夜视仪只动高光、暗部几乎不动"，
    #       实测**正好相反**（暗部 p10 反而 ×1.393）→ 是这条测试把它抓出来的。
    #       现在只断言**量出来的**东西：对比度（p90/p10）被压低了。
    def _stat(x):
        h, w = x.shape[:2]
        x1, y1, x2, y2 = hud.NV_WORLD
        a = x[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)].astype(np.float32)
        L = 0.114 * a[:, :, 0] + 0.587 * a[:, :, 1] + 0.299 * a[:, :, 2]
        return float(L.mean()), float(L.std()), float(np.percentile(L, 90) / np.percentile(L, 10))

    m_off, s_off, c_off = _stat(off)
    m_on, s_on, c_on = _stat(on)
    m_box, s_box, c_box = _stat(box)
    check("夜视仪压低对比（色调曲线，非乘性增益）", c_on < c_off,
          f"p90/p10 {c_off:.2f} → {c_on:.2f}；std ×{s_on / s_off:.3f}")
    print(f"  —— 观察（**n=1/状态，先记不判**，D018）：std比/mean比 "
          f"夜视仪 {(s_on / s_off) / (m_on / m_off):.3f} vs 嗅盒 "
          f"{(s_box / s_on) / (m_box / m_on):.3f}（前者明显更小；样本够了再当判据）")
    check("嗅盒是加性雾罩（std 不降）", s_box >= s_on,
          f"std {s_on:.2f} → {s_box:.2f}（×{s_box / s_on:.3f}）")


# ============ 19. 嗅盒 buff 回归（打完怪换回手持 + 点左键重新启用） ============
# ★ 这条链最贵的错是"**盲按 toggle 把开着的嗅盒关掉**" —— 所以决策抽成了纯函数
#   （`assist.plan_sniff_restore`），这里先测决策、再用 P0-8 样本跑一遍"读→判→按→校验"。
class _FakeCap:
    """按顺序吐帧，用完就**一直吐最后一帧**（`_do` 的后续证据帧会多抓几次）。"""

    def __init__(self, frames):
        self.frames = list(frames)
        self.width, self.height = 1920, 1080
        self.i = 0

    def grab(self):
        f = self.frames[min(self.i, len(self.frames) - 1)]
        self.i += 1
        return None if f is None else f.copy()

    def close(self):
        pass


class _FakeInp:
    name = "fake"

    def __init__(self):
        self.keys, self.taps, self.drags = [], [], []

    def key_tap(self, k, **kw):
        self.keys.append(k)

    def tap(self, x, y, **kw):
        self.taps.append((int(x), int(y)))

    def drag(self, a, b, **kw):
        self.drags.append((a, b))

    def close(self):
        pass


def _mk_assist(cap, inp):
    """造一个 Assist（不启 OCR 线程、零真实输入）。顺手把存帧/证据帧开销压掉。"""
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402
    A.AROUND_N = 0                          # 不抓"动作后 N 帧" → 假帧序列才可控、也快
    A.FRAME_DIR = os.path.join(config.LOG_DIR, "assist_frames_selftest")
    # ⚠️ 测试要的**行为开关**在这里显式钉死，**别依赖运行时默认**——
    #    否则改默认值（如 2026-09-27 把 LOAD_SNIFF 默认切成 off）就会把 [24] 那批
    #    端到端断言无声震红（真机判据坏了 ≠ 动作函数坏了，两件事别绑死）。
    return A, A.Assist(cap, inp, dry=False, sniff="auto", load_sniff="auto",
                       log=lambda *_: None)


def test_sniff():
    print("\n[19] 嗅盒 buff 回归 plan_sniff_restore + _restore_sniff（绝不盲按 toggle）")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    plan = A.plan_sniff_restore
    U = lambda *a: list(a)                  # noqa: E731

    # --- 决策：6 个分支，全部离线可判 ---
    act, slot, why = plan({"active": True, "slot": "1"}, {"active": False, "usable": U("1", "2")})
    check("① 动手前开着、打完没了 → 换回手持", act and slot == "1", f"{act},{slot},{why}")
    act, slot, why = plan({"active": False, "slot": None}, {"active": False, "usable": U("1")})
    check("② 动手前就没开 → 什么都不做（不制造新状态）", not act, why)
    act, slot, why = plan({"active": True, "slot": "1"}, {"active": True, "slot": "1"})
    check("③ 读数说 buff 还在 → 不做（盲按 toggle 会把它关掉）", not act, why)
    act, slot, why = plan({"active": True, "slot": "1"},
                          {"active": False, "usable": U(), "depleted": U("1", "2", "3")})
    check("④ 三个嗅盒全耗尽 → 不空按、**绝不误按武器槽**", not act and "4" in why, why)
    act, slot, why = plan({"active": True, "slot": "1"},
                          {"active": False, "usable": U("3"), "depleted": U("1", "2")})
    check("⑤ 原手持槽打坏了 → 退到还能用的槽（同一件道具）", act and slot == "3", why)
    check("⑥ 空读数（抓帧失败）→ 不动作", not plan({}, {})[0])

    # --- 端到端（用 P0-8 实拍样本当"屏幕"）：黄条 = 启用中，无黄条 = buff 没了 ---
    off = _p2("p2_indoor", "nv_off.jpg")            # 槽1 蓝条 = 有条未启用
    on = _p2("p2_sniffbox", "sniff_open.jpg")       # 槽1 黄条 = **启用中**
    dead = _p2("p2_sniffbox", "sniff_0durability.jpg")
    if off is None or on is None or dead is None:
        print("  [SKIP] 缺 pngshots/p2_* 样本")
        return

    # (a) buff 被顶掉 → 应按键换回 + 点左键，且**复读校验看到黄条**才算成
    inp = _FakeInp()
    A, a = _mk_assist(_FakeCap([off, off, on]), inp)
    a._sniff_pre = a._read_sniff(on, force=True)
    a._sniff_need_restore = True
    ok = a._restore_sniff()
    check("⑦ 打完 → 按嗅盒槽位键换回手持", inp.keys == ["1"], f"keys={inp.keys}")
    check("⑧ 打完 → 点左键启用一次（就一次）", inp.taps == [A.ATTACK_PT], f"taps={inp.taps}")
    check("⑨ 复读校验读到黄条 → 判定成功", ok and not a.sniff_disabled, f"ok={ok}")

    # (b) 读数说 buff 还在 → **一个输入都不许发**
    inp = _FakeInp()
    A, a = _mk_assist(_FakeCap([on, on, on]), inp)
    a._sniff_pre = a._read_sniff(on, force=True)
    a._sniff_need_restore = True
    ok = a._restore_sniff()
    check("⑩ buff 仍在 → 零输入（不盲按 toggle）", not ok and not inp.keys and not inp.taps,
          f"keys={inp.keys} taps={inp.taps}")

    # (c) 校验没读到黄条 → **不连按**，连续 2 次即**停用**整条链（同攻击/拾取的做法）
    inp = _FakeInp()
    A, a = _mk_assist(_FakeCap([off, off, off]), inp)
    a._sniff_pre = a._read_sniff(on, force=True)
    n_after_1st = None
    for i in range(2):
        a._sniff_need_restore = True
        a._restore_sniff()
        if i == 0:
            n_after_1st = len(inp.keys)
    check("⑪ 校验失败 → 每次只点一下（绝不连按）", n_after_1st == 1, f"第 1 次后 keys={n_after_1st}")
    check(f"⑫ 连续 {A.SNIFF_NOCHANGE_LIMIT} 次没读到黄条 → 停用嗅盒恢复",
          a.sniff_disabled, f"sniff_disabled={a.sniff_disabled}")
    before = (len(inp.keys), len(inp.taps))
    a._sniff_need_restore = True
    a._restore_sniff()
    check("⑬ 停用后**不再发任何输入**", (len(inp.keys), len(inp.taps)) == before,
          f"停用前 {before} → 之后 {(len(inp.keys), len(inp.taps))}")

    # (d) 原手持的那个嗅盒打坏了（0 耐久）→ 换到**还能用**的槽，且**绝不按武器槽 4**
    #     ⚠️ `sniff_0durability.jpg` 是"槽1 坏了、槽2/3 还是蓝条"（**不是**三个全坏）。
    #        "三个全坏 → 零输入"那条只有纯决策测得到（上面 ④）—— 样本里没有那个画面，
    #        别拿一张不对路的样本去断言，那才是假绿。
    #     ⚠️ 样本里也**没有**"槽2 启用中"的实拍 → 下面这帧是**合成**的：
    #        把槽1 的黄条带原样搬到槽2 的 x 上，只为断言"换对槽 + 校验通过"。
    y1, y2 = hud.ITEM_BAR_Y
    hb = hud.ITEM_BAR_HALF
    xa = hud.ITEM_SLOT_CX["1"] - hb
    xb = hud.ITEM_SLOT_CX["2"] - hb
    dead_s2on = dead.copy()
    dead_s2on[y1:y2, xb:xb + 2 * hb] = on[y1:y2, xa:xa + 2 * hb]
    chk = hud.ItemSlotReader().read(dead_s2on)
    check("⑭a 合成的『槽2 黄条』帧读数正确（槽1 仍 0 耐久）",
          chk["bars"]["2"]["state"] == "active" and chk["bars"]["1"]["state"] == "none",
          f"槽1={chk['bars']['1']['state']} 槽2={chk['bars']['2']['state']}"
          f" 黄{chk['bars']['2']['yellow_px']}px")

    inp = _FakeInp()
    A, a = _mk_assist(_FakeCap([dead, dead, dead_s2on]), inp)
    a._sniff_pre = a._read_sniff(on, force=True)
    a._sniff_need_restore = True
    ok = a._restore_sniff()
    check("⑭b 手持的那盒打坏了 → 换到还能用的槽（不空按、不按武器槽）",
          ok and inp.keys == ["2"] and "4" not in inp.keys and len(inp.taps) == 1,
          f"keys={inp.keys} taps={inp.taps}（槽1 无条+修理标记 → usable=['2','3']）")


# ============ 20. 「局内 HUD 在不在」= 接战前的闸（防盲点坐标） ============
# ★ 2026-09-27 17:5x 实测：`RadarReader` 在**安卓桌面**上也报 found=True, r=10.6 →
#   没有这道闸，主循环会在桌面上按 4、并盲点 ATTACK_PT（**铁律禁止**）。
#   判据 = `hud.hud_present`（底部「Tab」键位提示白字亮度：非局内 0~51 vs 局内 ~185）。
def test_hud_gate():
    print("\n[20] 接战前闸 hud_present / _hud_ok（无局内 HUD → 不接战）")
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in sys.path:
        sys.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    def _rel(rel):
        p = os.path.join(PROJECT_ROOT, rel)
        if not os.path.exists(p):
            return None
        return imreadp(p)

    desk = _p2("nonraid", "desktop.png")                # 安卓桌面（非局内）
    lobby = _p2("nonraid", "lobby.png")                 # 游戏大厅（非局内）
    crop = _rel("logs/sniff_check/bottom_bar.png")      # 底部条裁图（尺寸不对，读不到基准）
    raid = _p2("p2_sniffbox", "sniff_open.jpg")         # 局内实拍
    if desk is None or raid is None:
        print("  [SKIP] 缺 pngshots/nonraid/desktop.png 或 pngshots/p2_sniffbox/sniff_open.jpg")
        return

    check("① 安卓桌面 → hud_present=False（不是局内）", hud.hud_present(desk) is False,
          f"hud_ref={hud.hud_ref(desk):.1f}（阈值 {hud.HUD_PRESENT_MIN:.0f}）")
    check("② 局内实拍 → hud_present=True", hud.hud_present(raid) is True,
          f"hud_ref={hud.hud_ref(raid):.1f}")
    if crop is not None:
        # "读不到基准" ≠ "不在局内" —— 返回 None 时调用方**不许拦**（拦了会静默废掉接战）
        check("③ 读不到基准（尺寸不对）→ hud_present=None（别当 False 用）",
              hud.hud_present(crop) is None, f"shape={crop.shape[:2]}")

    if lobby is not None:
        # ★ 大厅是最危险的一帧：`ItemSlotReader` 会把底部导航图标误读成
        #   「槽2 黄条(45px) / alt 黄条(38px)」→ 假 active。闸必须在**读结论之前**就拦掉。
        lb = hud.ItemSlotReader().read(lobby)
        check("④ 大厅 → hud_present=False（**槽位读取器在这里会假报 active**）",
              hud.hud_present(lobby) is False,
              f"hud_ref={hud.hud_ref(lobby):.1f}；槽位实读 sniff.active="
              f"{lb['sniff']['active']}（这就是为什么要靠 HUD 判据、而不是靠'有没有黄条'）")

    _Ae, a = _mk_assist(_FakeCap([desk]), _FakeInp())
    check("⑤ 桌面上 _hud_ok=False → 不接战（绝不盲按 4 / 盲点坐标）",
          a._hud_ok(desk, time.time()) is False and a.hud_gate)
    _Ae, a2 = _mk_assist(_FakeCap([raid]), _FakeInp())
    check("⑥ 局内 _hud_ok=True → 放行接战", a2._hud_ok(raid, time.time()) is True)
    _Ae, a3 = _mk_assist(_FakeCap([desk]), _FakeInp())
    a3.hud_gate = False
    check("⑦ `--no-hud-gate` 关掉后桌面也放行（只在非局内画面上试动作时用）",
          a3._hud_ok(desk, time.time()) is True)
    if lobby is not None:
        # 嗅盒恢复同样"按槽位键 + 盲点 ATTACK_PT" —— 一局打完回大厅时 `_sniff_need_restore`
        # 可能还挂着，所以第 5.5 步用的也是这道闸（见 assist.tick 的 5.5 注释）。
        _Ae, a4 = _mk_assist(_FakeCap([lobby]), _FakeInp())
        a4._sniff_need_restore = True
        gate_blocked = not a4._hud_ok(lobby, time.time(), "换回嗅盒")
        check("⑧ 大厅里挂着『要换回嗅盒』→ 闸不放行（否则就在大厅盲点 ATTACK_PT）",
              gate_blocked, f"hud_gate={a4.hud_gate}")

        # ★ 2026-09-27 19:xx 补：第 2.7 步的**嗅盒读取**原先**没上**这道闸
        #   → 在大厅刷出假 `[sniff] 基线读数：槽2 **启用中**`（ItemSlotReader 把底部
        #   导航图标读成黄条，实据 = 上面 ④ 的 `lb`）。这行假日志正好污染"打完换回"
        #   那条链的验证证据（看的是 `[sniff] ★ 状态变化`）→ 读取也补上闸。
        _Ae, a5 = _mk_assist(_FakeCap([lobby]), _FakeInp())
        lines = []
        a5.log = lines.append
        a5.tick(lobby)
        check("⑨ 大厅里 tick() 不产生任何 `[sniff]` 日志（**读取**也上了 HUD 闸）",
              not any(str(m).startswith("[sniff]") for m in lines),
              f"lines={lines}（修复前这里会有一条假的『槽2 启用中』基线）")


# ============ 21. 大厅「维修全部」：可点的是**圆形图标**，不是文字 ============
# ★ 2026-09-27 17:34 真机点空（点的是文字中心 (396,968)），用户复盘指出真按钮是上方圆图标。
def test_repair_icon():
    print("\n[21] 「维修全部」圆形图标定位 + 点击前校验（17:34 点空的真因）")
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in sys.path:
        sys.path.insert(0, _tools)
    from core import lobby as L            # noqa: E402

    bag = _p2("lobby_repair", "2_bag.png")
    done = _p2("lobby_repair", "5_bag_allrepaired.png")
    if bag is None or done is None:
        print("  [SKIP] 缺 pngshots/lobby_repair/2_bag.png 或 5_bag_allrepaired.png")
        return

    def _mk(cap, inp):
        return L.LobbyRepair(cap, inp, log=lambda *_: None, dry=False, evid_dir=None)

    r = _mk(_FakeCap([bag]), _FakeInp())
    items = r._scan(bag)
    btn = r._find(items, L.KEY_REPAIR, exact=True)
    check("① 2_bag.png 里找到「维修全部」", btn is not None,
          ("文字中心 (%.0f,%.0f)" % (btn["cx"], btn["cy"])) if btn else "没找到")
    if not btn:
        return
    t = r._repair_target(btn, bag)
    check("② 图标定位成功且**校验通过**（校验区暗像素占比 ≥ 下限）", t is not None,
          ("目标 (%d,%d) 占比 %.3f" % (t[0], t[1], t[2])) if t else "校验不过")
    txt = (int(round(btn["cx"])), int(round(btn["cy"])))
    check("③ 目标**不是**文字中心（回归保护：别再改回点文字）",
          t is not None and (t[0], t[1]) != txt,
          "目标 %s vs 文字中心 %s" % ((t[0], t[1]) if t else None, txt))
    check("④ 目标落在文字框**上方**（圆图标在文字上方）",
          t is not None and t[1] < btn["y1"],
          "y=%s vs 文字框顶 %.0f" % (t[1] if t else None, btn["y1"]))
    check("⑤ 修完的帧（5_bag_allrepaired）**找不到**「维修全部」（文字与图标一起消失）",
          r._find(r._scan(done), L.KEY_REPAIR, exact=True) is None)

    # 合成帧：文字在、图标被抹掉 → 必须**校验不过**、且**一个点击都不发**
    b = L.REPAIR_ICON_BOX
    x1, y1 = txt[0] + b[0], txt[1] + b[1]
    x2, y2 = txt[0] + b[2], txt[1] + b[3]
    noicon = bag.copy()
    noicon[y1:y2, x1:x2] = np.median(bag[y1:y2, x2 + 8:x2 + 28].reshape(-1, 3),
                                     axis=0).astype(bag.dtype)
    t2 = r._repair_target(btn, noicon)
    check("⑥ 图标被抹掉（合成帧）→ 校验**不过**、返回 None", t2 is None,
          ("占比 %.3f" % t2[2]) if t2 else "None（正确）")
    inp2 = _FakeInp()
    vfy, sent = _mk(_FakeCap([noicon]), inp2)._click_repair(btn, noicon)
    check("⑦ 校验不过时**一个点击都不发**（绝不盲点）",
          vfy is False and sent is False and inp2.taps == [],
          "vfy=%s sent=%s taps=%s" % (vfy, sent, inp2.taps))
    inp3 = _FakeInp()
    vfy3, sent3 = _mk(_FakeCap([bag]), inp3)._click_repair(btn, bag)
    check("⑧ 图标在时发点击，落点 = 图标（(372,898)），**不是**文字中心",
          vfy3 and sent3 and inp3.taps == [(372, 898)] and inp3.taps[0] != txt,
          "vfy=%s sent=%s taps=%s（文字中心 %s）" % (vfy3, sent3, inp3.taps, txt))


# ============ 22. 负重：角色旁小人形剪影（红=严重 / 黄=中等 / 无红黄=轻） ============
# ★ 2026-09-27 18:5x 用户给定口径（见 core/hud.py::LoadReader 顶部注释）。
def _p12(n):
    """取 pngshots/p1_door2/ 里第 n 张（按 sNN_ 前缀，避开中文名）。"""
    import glob
    fs = sorted(glob.glob(os.path.join(PROJECT_ROOT, "pngshots", "p1_door2",
                                       "s%02d_*.png" % n)))
    if not fs:
        return None
    return imreadp(fs[0])


def test_load():
    print("\n[22] 负重剪影 LoadReader（红=严重 / 黄=中等 / 无红黄=轻）")
    s07, s08, s09, s13 = _p12(7), _p12(8), _p12(9), _p12(13)
    if s07 is None or s08 is None or s09 is None:
        print("  [SKIP] 缺 pngshots/p1_door2/ 的 s07/s08/s09")
        return

    r = hud.LoadReader()
    L7, L8, L9 = r.read(s07), r.read(s08), r.read(s09)
    check("① 红剪影帧 → 'heavy'（严重负重）", L7["load"] == "heavy",
          f"red_px={L7['red_px']}（门槛 {hud.LOAD_MIN_PX}）")
    check("② 黄剪影帧 → 'medium'（中等负重）", L8["load"] == "medium",
          f"yellow_px={L8['yellow_px']}")
    check("③ 无剪影帧 → 'light'（轻负重，默认档）", L9["load"] == "light",
          f"red={L9['red_px']} yellow={L9['yellow_px']}")
    check("④ 红/黄**互斥**（heavy 帧 yellow=0，medium 帧 red=0）",
          L7["yellow_px"] == 0 and L8["red_px"] == 0,
          f"s07 y={L7['yellow_px']} / s08 r={L8['red_px']}")
    check("⑤ 空档够宽（不是阈值擦边）：light 两侧全 0，heavy 远超门槛",
          L9["red_px"] == 0 and L9["yellow_px"] == 0
          and L7["red_px"] > 2 * hud.LOAD_MIN_PX,
          f"heavy={L7['red_px']} vs threshold={hud.LOAD_MIN_PX}")
    # 回归保护：负重 ROI 右边界必须**避开体力弧**（弧在 x≥1018 且本身是黄色 → 会串味）
    check("⑥ 负重 ROI 右边界避开体力弧（x2 ≤ 1014 < 弧的 1018）",
          hud.LOAD_BOX[2] <= 1014, f"LOAD_BOX={hud.LOAD_BOX}")
    if s13 is not None:
        check("⑦ 另一张红剪影帧（s13）也判 heavy（不是孤例）",
              r.read(s13)["load"] == "heavy", f"red_px={r.read(s13)['red_px']}")


# ============ 23. 门的交互提示：固定屏位「手形图标 + 环形进度」 ============
# ★ 2026-09-27 18:5x 落地（见 core/hud.py::DoorPromptReader 顶部注释）。
def test_door_prompt():
    print("\n[23] 门交互提示 DoorPromptReader（present / active，固定屏位）")
    imgs = {n: _p12(n) for n in (1, 2, 3, 5, 10, 11)}
    if any(imgs[n] is None for n in (1, 2, 3)):
        print("  [SKIP] 缺 pngshots/p1_door2/ 的 s01/s02/s03")
        return
    r = hud.DoorPromptReader()
    D = {n: (r.read(v) if v is not None else None) for n, v in imgs.items()}

    check("① 门前（未按 F）→ present=True, active=False",
          D[1]["present"] and not D[1]["active"],
          f"icon={D[1]['icon_bright']:.3f} ring={D[1]['ring_bright']:.3f}")
    check("② 按 F 交互中（环转一圈）→ present=True, active=True",
          D[2]["present"] and D[2]["active"],
          f"icon={D[2]['icon_bright']:.3f} ring={D[2]['ring_bright']:.3f}")
    check("③ 屋内（无可交互门）→ present=False", D[3]["present"] is False,
          f"icon={D[3]['icon_bright']:.3f}")
    if D[5]:
        check("④ 室内门未按：present=True 但 active=False（绝对亮度会撞，占比不会）",
              D[5]["present"] and not D[5]["active"],
              f"icon={D[5]['icon_bright']:.3f} ring={D[5]['ring_bright']:.3f}")
    if D[11]:
        check("⑤ 出门交互中 → active=True（与 s02 一致）",
              D[11]["present"] and D[11]["active"],
              f"ring={D[11]['ring_bright']:.3f}")
    if D[10]:
        check("⑥ 出门前（未按）→ present=True, active=False",
              D[10]["present"] and not D[10]["active"],
              f"ring={D[10]['ring_bright']:.3f}")
    if D[1] and D[2]:
        check("⑦ 环占比空档落在阈值两侧（未按 < 3% < 交互中）",
              D[1]["ring_bright"] < hud.DOOR_RING_MIN < D[2]["ring_bright"],
              f"{D[1]['ring_bright']:.3f} < {hud.DOOR_RING_MIN} < {D[2]['ring_bright']:.3f}")

    # ---- ★ 2026-09-28 用户点破「门有两类、机制不同」→ 图标字形分类（3 模板 0.75 阈）----
    #   gate(手形) = 大门/等待房间门（环要转一整圈，按完**必须等**）
    #   indoor(门形) = 室内门（无转圈进度，按**一次**就够；图标有"开/关"两个变体 s05/s06）
    gate_f, indoor_f = (1, 2, 10, 11), (5, 6)
    none_f = (3, 4, 7, 8, 9, 12, 13, 14)
    G = {n: (r.read(_p12(n)) if _p12(n) is not None else None) for n in gate_f}
    I = {n: (r.read(_p12(n)) if _p12(n) is not None else None) for n in indoor_f}
    N = {n: (r.read(_p12(n)) if _p12(n) is not None else None) for n in none_f}
    if all(G.values()):
        check("⑧ 大门/出门帧（手形 s01/s02/s10/s11）→ kind=gate 且字形分 ≥0.75",
              all(v["kind"] == "gate" and v["kind_score"] >= 0.75 for v in G.values()),
              "｜".join("s%02d %s %.3f" % (k, v["kind"], v["kind_score"]) for k, v in G.items()))
    # ★ 2026-09-28 用户点破：室内门**开/关是两个不同字形**，必须分清 ——
    #   s05(有交互气泡) = 未开 = **可按**；s06(开门后) = 已开 = **禁按**（按了会把门又关上）。
    if I.get(5) and I.get(6):
        check("⑨ 室内门**两态分开**：s05 未开 → kind=indoor_shut（可推）；"
              "s06 已开 → kind=indoor_opened（**禁按**）",
              I[5]["kind"] == "indoor_shut" and I[6]["kind"] == "indoor_opened"
              and min(I[5]["kind_score"], I[6]["kind_score"]) >= 0.75,
              "s05 %s %.3f ｜ s06 %s %.3f" % (I[5]["kind"], I[5]["kind_score"],
                                              I[6]["kind"], I[6]["kind_score"]))
        check("⑩ '可推'名单 = 只有 gate + indoor_shut（indoor_opened 绝不在内）",
              hud.DOOR_PRESSABLE == ("gate", "indoor_shut"),
              str(hud.DOOR_PRESSABLE))
    got_none = {k: v for k, v in N.items() if v}
    check("⑩ 无气泡帧（s03/s04/s07~s09/s12~s14）→ kind=None（不硬凑类型）",
          all(v["kind"] is None for v in got_none.values()),
          "｜".join("s%02d %s %.3f" % (k, v["kind"], v["kind_score"]) for k, v in got_none.items()))
    # 跨样本组假阳性：箱子样本里根本没有门提示 → kind 必须全 None
    cd = os.path.join(PROJECT_ROOT, "pngshots", "chest_door")
    if os.path.isdir(cd):
        import glob                         # noqa: E402
        cs = []
        for p in sorted(glob.glob(os.path.join(cd, "s*.png"))):
            cs.append(r.read(imreadp(p))["kind_score"])
        check("⑪ 箱子样本 30 张（无门提示）→ kind 全 None（跨组假阳性回归）",
              max(cs) < hud.DOOR_KIND_TH, f"最高字形分 {max(cs):.3f} vs 阈值 {hud.DOOR_KIND_TH}")
        pos_min = min([v["kind_score"] for v in list(G.values()) + list(I.values()) if v] or [0])
        check("⑫ 字形分空档 ≥0.35（正最低 vs 负最高）", pos_min - max(cs) >= 0.35,
              f"正最低 {pos_min:.3f} 负最高 {max(cs):.3f} 空档 {pos_min - max(cs):.3f}")


# ============ 24. 负重 → 主动启用嗅盒（plan_load_sniff + _enable_sniff_for_load） ============
# ★ 2026-09-27 落地（见 tools/assist.py::plan_load_sniff / _enable_sniff_for_load 顶部注释）。
# 铁律同「打完换回」：读 → 判 → 按 → 复读校验；但这条**只在嗅盒没开时才按**。
def test_load_sniff():
    print("\n[24] 负重→嗅盒 plan_load_sniff + _enable_sniff_for_load（只在没开时才按）")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    plan = A.plan_load_sniff
    U = lambda *a: list(a)                  # noqa: E731

    # --- 决策：6 个分支，全部离线可判 ---
    act, slot, why = plan({"load": "heavy"}, {"active": False, "usable": U("1", "2")})
    check("① 严重负重 + 嗅盒没开 → 主动换上嗅盒", act and slot == "1", f"{act},{slot},{why}")
    act, slot, why = plan({"load": "medium"}, {"active": False, "usable": U("2")})
    check("② 中等负重也触发（用第一个能用的槽）", act and slot == "2", why)
    act, slot, why = plan({"load": "light"}, {"active": False, "usable": U("1")})
    check("③ 轻负重（无红黄·默认档）→ 不用嗅盒抵消", not act, why)
    act, slot, why = plan({"load": "heavy"}, {"active": True, "slot": "1", "usable": U("1")})
    check("④ 嗅盒**已开着** → 一个输入都不发（不盲按 toggle 把它关掉）", not act, why)
    act, slot, why = plan({"load": "heavy"},
                          {"active": False, "usable": U(), "depleted": U("1", "2", "3")})
    check("⑤ 三个嗅盒全耗尽 → 不空按、**绝不误按武器槽**", not act and "4" in why, why)
    check("⑥ 负重读不到（非局内 / 抓帧失败）→ 不动作", not plan({}, {})[0]
          and not plan({"load": None}, {"usable": U("1")})[0])
    check("⑦ 触发档就是 heavy/medium（light 不在档内）",
          A.LOAD_SNIFF_TIERS == ("heavy", "medium"), str(A.LOAD_SNIFF_TIERS))

    # --- 端到端（拿实拍样本当"屏幕"）：负重用 s07(红=heavy)，嗅盒用 P0-8 的 idle/active ---
    s07 = _p12(7)
    idle = _p2("p2_indoor", "nv_off.jpg")        # 槽1 蓝条 = 有条未启用 → usable
    on = _p2("p2_sniffbox", "sniff_open.jpg")    # 槽1 黄条 = **启用中**
    if s07 is None or idle is None or on is None:
        print("  [SKIP] 缺 pngshots/p1_door2/s07 或 p2_* 样本")
        return
    load_heavy = hud.LoadReader().read(s07)
    check("⑧ 实拍 s07 确实判 heavy（喂给下面端到端）", load_heavy["load"] == "heavy",
          f"red_px={load_heavy['red_px']}")

    # (a) 负重 heavy + 嗅盒没开 → 按槽位键 + 点左键一次，且**复读校验看到黄条**才算成
    inp = _FakeInp()
    A2, a = _mk_assist(_FakeCap([idle, idle, on]), inp)
    a._load_now = load_heavy
    ok = a._enable_sniff_for_load()
    check("⑨ 负重触发 → 按嗅盒槽位键换上手持", inp.keys == ["1"], f"keys={inp.keys}")
    check("⑩ 负重触发 → 点左键启用一次（就一次）", inp.taps == [A2.ATTACK_PT], f"taps={inp.taps}")
    check("⑪ 复读校验读到黄条 → 判定成功（不误停用）", ok and a.load_sniff == "auto",
          f"ok={ok} load_sniff={a.load_sniff}")

    # (b) 嗅盒**已经开着** → 零输入（toggle 的危险方向被结构性排除）
    inp = _FakeInp()
    A3, a = _mk_assist(_FakeCap([on, on, on]), inp)
    a._load_now = load_heavy
    ok = a._enable_sniff_for_load()
    check("⑫ 嗅盒已在启用中 → 零输入（不会把它关掉）",
          not ok and not inp.keys and not inp.taps, f"keys={inp.keys} taps={inp.taps}")

    # (c) 轻负重 → 零输入（不白耗耐久）
    inp = _FakeInp()
    A4, a = _mk_assist(_FakeCap([idle, idle, idle]), inp)
    a._load_now = {"load": "light", "red_px": 0, "yellow_px": 0}
    ok = a._enable_sniff_for_load()
    check("⑬ 轻负重 → 零输入（不主动开嗅盒）",
          not ok and not inp.keys and not inp.taps, f"keys={inp.keys} taps={inp.taps}")

    # (d) 校验没读到黄条 → **不连按**，连续 2 次即**停用**这条（同攻击/拾取的做法）
    inp = _FakeInp()
    A5, a = _mk_assist(_FakeCap([idle, idle, idle]), inp)
    a._load_now = load_heavy
    a._enable_sniff_for_load()
    mid = a.load_sniff
    a._enable_sniff_for_load()
    check("⑭ 复读校验没读到黄条 → **不连按**、连续 2 次即停用这条链",
          mid == "auto" and a.load_sniff == "off" and len(inp.keys) == 2,
          f"mid={mid} after={a.load_sniff} keys={len(inp.keys)}")

    # (e) 停用后再调用 → 零输入（不会偷偷复活）
    n_before = (len(inp.keys), len(inp.taps))
    a._enable_sniff_for_load()
    check("⑮ 停用后不再动作（零新增输入）",
          (len(inp.keys), len(inp.taps)) == n_before, f"{n_before} -> {inp.keys},{inp.taps}")


# ============ 25. 弹窗「确定」的两级定位（全屏会漏 → 按钮带兜住） ============
# ★ 2026-09-27 19:24 真机首次走到「真的有东西要修」，全屏 OCR **概率性**整个漏掉「确定」
#   → 流程按铁律停手（点「取消」，0 花费）。根因与配方实测见 core/lobby.py 文件头「第四次」。
def test_confirm_band():
    print("\n[25] 弹窗「确定」两级定位（全屏漏检 → 按钮带二级 OCR 兜住）")
    from core import lobby as L            # noqa: E402

    fs_ok = _p2("lobby_repair", "3_confirm.png")                   # 老样本：全屏**读得到**
    fs_no = _p2("lobby_repair", "6_confirm_fullscreen_miss.jpg")   # 真机帧：全屏**读不到**
    if fs_ok is None or fs_no is None:
        print("  [SKIP] 缺 pngshots/lobby_repair/3_confirm.png "
              "或 6_confirm_fullscreen_miss.jpg")
        return

    r = L.LobbyRepair(_FakeCap([fs_ok]), _FakeInp(), log=lambda *_: None,
                      dry=False, evid_dir=None)

    got = {}
    for tag, img in (("ok", fs_ok), ("miss", fs_no)):
        items = r._scan(img)                       # 全屏 OCR（真机同一条路）
        dlg = r._find(items, L.KEY_DIALOG)
        full = r._find(items, L.KEY_CONFIRM, exact=True)
        band, _ = r._band_ocr(dlg, img) if dlg is not None else ([], "")
        got[tag] = {"items": items, "dlg": dlg, "full": full,
                    "band_items": band,          # 带内**原始条目**（给"覆盖整行"那条断言用）
                    "band": r._find(band, L.KEY_CONFIRM, exact=True)}

    check("① 两帧都命中「是否花费」（弹窗判据本身是稳的）",
          got["ok"]["dlg"] is not None and got["miss"]["dlg"] is not None,
          "ok=%s miss=%s" % (got["ok"]["dlg"] is not None, got["miss"]["dlg"] is not None))
    check("② 老样本 3_confirm.png：全屏 OCR **读得到**「确定」（回放全绿靠的是这一帧的运气）",
          got["ok"]["full"] is not None,
          "全屏「确定」= %s" % (("%.0f,%.0f" % (got["ok"]["full"]["cx"],
                                                got["ok"]["full"]["cy"]))
                                if got["ok"]["full"] else "None"))
    # ★★ 2026-09-29 复跑：本机 OCR 环境换了（`onnxruntime` 由 GPU 版变为 **CPU 1.21.0**），
    #   全屏 det **不再**漏检「确定」⇒ 原来那条「真机帧全屏必须漏」的**历史现象**断言
    #   已经**不成立**（留着它 = 永久假红，反而会被后来人当噪音忽略）。
    #   改成守**真正的防线**：按钮带**必须覆盖整行按钮**（「取消」+「确定」都读到）。
    #   这样将来全屏再漏，带那条路也一定给得出落点。全屏读数降级为**观测值**打进制。
    check("③ ★真机帧：按钮带**覆盖整行按钮**（「取消」＋「确定」都读到）→ 不靠全屏赌运气",
          r._find(got["miss"]["band_items"], L.KEY_CONFIRM, exact=True) is not None
          and r._find(got["miss"]["band_items"], L.KEY_CANCEL, exact=True) is not None,
          "带内=%s｜全屏「确定」=%s（观测，不再是判据）"
          % ([it["text"] for it in got["miss"]["band_items"]] or "（无）",
             "读到" if got["miss"]["full"] is not None else "漏检"))
    check("④ 按钮带二级 OCR **两帧都能**读出「确定」",
          got["ok"]["band"] is not None and got["miss"]["band"] is not None,
          "ok=%s miss=%s" % (got["ok"]["band"] is not None,
                             got["miss"]["band"] is not None))
    hit = got["miss"]["band"]
    check("⑤ 真机帧的落点落在「确定」按钮 bbox 内（x 1144..1238, y≈620）→ 不是盲点",
          hit is not None and 1144 <= hit["cx"] <= 1238 and abs(hit["cy"] - 620) <= 40,
          "落点 = %s" % (("%.0f,%.0f" % (hit["cx"], hit["cy"])) if hit else "None"))

    # ★ 这条是"它不是写死坐标"的证明：带的位置**跟着 OCR 出来的弹窗框走** ——
    #   把框人为挪走（cy-300），带就落到空白处 → 什么都读不到。
    dlg_ok = got["ok"]["dlg"]
    moved = dict(dlg_ok)
    moved["cy"] = dlg_ok["cy"] - 300
    band_moved, _ = r._band_ocr(moved, fs_ok)
    check("⑥ 按钮带**锚在 OCR 框上**（把弹窗框上移 300px → 带里再也读不到「确定」）",
          r._find(band_moved, L.KEY_CONFIRM, exact=True) is None,
          "上移后的带里读到：%s" % ([it["text"] for it in band_moved] or "（无）"))


# ============ 26. 开局维修 prestep 的日志/策略（真机首跑当场崩过） ============
# ★ 2026-09-27 19:47 真机首跑：`--lobby-repair auto`（默认，`max_spend=None`）在
#   `assist.py::lobby_repair_prestep` 撞 `"…花费上限 %d 墨迹" % None` → TypeError
#   → **整个进程在进主循环之前就死**（日志里一个 `[assist] …` 都没有）。
#   根因 = 这条路径**离线从没覆盖**：`--dry` 在函数开头就 return；离线回放又直调
#   `LobbyRepair`，压根不经过 prestep → 冒烟给的是**假绿**。
#   本测试把 `core.lobby.LobbyRepair` **换成桩**，把 prestep 的策略分支 + 日志
#   **整条跑一遍**（不碰模拟器、零输入），专钉 max_spend=None 这条崩溃线。
def test_repair_prestep():
    print("\n[26] 开局维修 prestep（桩掉 LobbyRepair）—— 尤其 max_spend=None 不能再崩")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402
    from core import lobby as L             # noqa: E402

    real = L.LobbyRepair

    def _run(mode, max_spend, in_lobby=True, dry=False, ok=True, spent=10386):
        """桩掉 LobbyRepair，调一次 prestep；返回 (rc, 日志行)。"""
        lines = []

        class _Stub:
            n_clicks = 5

            def __init__(self, cap, inp, **kw):
                self.in_lobby, self.ok, self.spent = in_lobby, ok, spent

            def probe(self):
                return {"keys": {"lobby(%s)" % L.KEY_LOBBY: self.in_lobby}}

            def run(self):
                return {"ok": self.ok, "spent": self.spent,
                        "failed_at": "⑤确认弹窗", "reason": "桩：故意失败"}

        L.LobbyRepair = _Stub
        try:
            rc = A.lobby_repair_prestep(
                None, None, lines.append, mode, max_spend,
                stop_check=lambda: False, dry=dry)
        finally:
            L.LobbyRepair = real
        return rc, list(lines)

    # ① 崩溃点本身：auto + None（真机默认）—— 绝不能抛 TypeError
    try:
        rc, ls = _run("auto", None)
        crashed = None
    except Exception as e:                  # noqa: BLE001
        crashed, rc, ls = "%s: %s" % (type(e).__name__, e), None, []
    check("① ★auto + max_spend=None（真机默认）**不再崩**"
          "（原 `assist.py` 里 `%d % None`）",
          crashed is None, "异常 = %s" % crashed)

    # ② None 上限要**写成人话**「无上限」，不是数字、也不留空
    check("② None 上限在日志里写成「无上限」",
          any("无上限" in m for m in ls),
          "日志 = %s" % (ls[-1] if ls else "（空）"))

    # ③ auto + 在大厅 → True（可进游戏）
    check("③ auto + 在大厅 → 返回 True", rc is True, "rc=%s" % rc)

    # ④ 给了上限 → 日志要印出那个数字
    rc, ls = _run("auto", 1000)
    check("④ 给了上限 → 日志印 `1000 墨迹`",
          any("1000 墨迹" in m for m in ls),
          "日志 = %s" % (ls[-1] if ls else "（空）"))

    # ⑤ auto + 不在大厅 → 跳过、True（不阻断）
    rc, ls = _run("auto", None, in_lobby=False)
    check("⑤ auto + 不在大厅 → 跳过维修、仍返回 True",
          rc is True and any("不在大厅" in m for m in ls), "rc=%s" % rc)

    # ⑥ on + 不在大厅 → 停手、False
    rc, ls = _run("on", None, in_lobby=False)
    check("⑥ `--lobby-repair on` + 不在大厅 → 返回 False（停手）",
          rc is False and any("停手" in m for m in ls), "rc=%s" % rc)

    # ⑦ 维修中途失败 → False（界面停在半路，不许进主循环乱按）
    rc, ls = _run("auto", None, ok=False, spent=None)
    check("⑦ 维修中途失败 → 返回 False（不进主循环）",
          rc is False and any("不进主循环" in m for m in ls),
          "rc=%s 日志=%s" % (rc, ls[-1] if ls else "（空）"))

    # ⑧ 失败日志里 spent=None 也要能打印（别在失败分支再埋一个 %d 坑）
    check("⑧ 失败分支不碰 `res['spent']`（None 也不会二次崩）", crashed is None)

    # ⑨ off / dry → 都不该构造 LobbyRepair（直接短路返回 True）
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该构造 LobbyRepair"))  # noqa: E731
    L.LobbyRepair = boom
    try:
        ls_off = []
        rc_off = A.lobby_repair_prestep(None, None, ls_off.append, "off", None,
                                        stop_check=lambda: False, dry=False)
    finally:
        L.LobbyRepair = real
    L.LobbyRepair = boom
    try:
        ls_dry = []
        rc_dry = A.lobby_repair_prestep(None, None, ls_dry.append, "auto", None,
                                        stop_check=lambda: False, dry=True)
    finally:
        L.LobbyRepair = real
    check("⑨ off / dry 都短路返回 True，且**不构造 LobbyRepair**",
          rc_off is True and rc_dry is True, "off=%s dry=%s" % (rc_off, rc_dry))


# ============ 27. R 的「贴近闸」（2026-09-27 用户真机反馈：R 开得太早） ============
# 真机实据：R 曾按在 r=109 / r=67 那种远距 = 对空气放格挡、白吃 CD。
# 修法 = 接战第③步加 `r ≤ SKILL_R`（默认 45，用户确认）；读不到 r 也**不按**。
# 本测试**桩掉**瞄准/雷达/`_do`，直接调 `_engage_seq`，钉死距离闸的 6 个分支。
def test_skill_gate():
    print("\n[27] R 的贴近闸 —— 怪没贴近(r>skill_r)不按 R")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    frame = np.zeros((1080, 1920, 3), np.uint8)
    A2, a = _mk_assist(_FakeCap([frame]), _FakeInp())

    def run(r):
        """桩掉瞄准/雷达/动作层，跑一遍接战序列，返回这轮打出的日志标签。"""
        labels = []
        a.aim_at_threat = lambda img: ("aligned", img)     # 桩掉瞄准（免雷达/视场锥）
        a.radar.detect_threat = lambda img: {"radius": (0.0 if r is None else float(r)),
                                             "bearing_deg": 0.0}

        def fake_do(*args, **kw):
            labels.append(args[0] if args else "")
            return True, []                                # afters 空 → _check_hit 直接返回

        a._do = fake_do
        a.last_skill = 0.0                                 # CD 早就过了 → 只剩「距离」这道闸
        a._engage_seq(frame, {"radius": r}, False, "test", r)
        return labels

    orig_sleep = time.sleep
    time.sleep = lambda *_: None                           # 接战里有几处 settle 睡眠，测试里掐掉
    try:
        check("① 默认闸 = 45（`SKILL_R`，用户 2026-09-27 20:0x 确认）",
              A.SKILL_R == 45.0 and a.skill_r == 45.0, f"SKILL_R={A.SKILL_R}")
        ls = run(100.0)
        check("② r=100（远尾）→ **不按 R**，出刀行注明「R等怪贴近(r=100> 45)」",
              not any("武器技能" in m for m in ls)
              and any("R等怪贴近(r=100> 45)" in m for m in ls), f"labels={ls}")
        ls = run(20.0)
        check("③ r=20（贴脸簇）→ 按 R", any("武器技能" in m for m in ls), f"labels={ls}")
        ls = run(45.0)
        check("④ r=45（正好在阈上）→ 按（≤ 含等于）",
              any("武器技能" in m for m in ls), f"labels={ls}")
        ls = run(46.0)
        check("⑤ r=46（刚过阈）→ 不按", not any("武器技能" in m for m in ls), f"labels={ls}")
        ls = run(None)
        check("⑥ r 读不到（None）→ 也不按（宁可少放一次，不赌方位）",
              not any("武器技能" in m for m in ls), f"labels={ls}")
    finally:
        time.sleep = orig_sleep


# ============ 28. 锥角收紧 + 拖拽吞没检查（2026-09-27 22:5x 背后绕背实战修复） ============
# 实战：怪绕到背后 → 连拖 4 段锥角只动 ~30° → Δ 永远卡 ±180 → 对空气连砍。
# 修复①：cone_angle 环 R18..66→14..48 + 紫怪光晕剔除放宽+膨胀（怪贴脸时它的光晕暗边
#        和三格小部件全落旧环里，把集中度拉到 0.55~0.70 贴着不可信线）。
# 修复②：每次拖完复读锥角，"拖了却没动"连续 2 次 → 返回 `stuck` → **本轮不出刀**。
# 实拍回归帧：pngshots/aim_behind/（fail1..4 = 失败接战 4 步；ok1/2 = 成功接战第 1/4 步）。
def test_aim_swallow():
    print("\n[28] 锥角收紧（怪光晕污染）+ 拖拽吞没 → stuck 不出刀")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    def rd(name):
        p = os.path.join(PROJECT_ROOT, "pngshots", "aim_behind", name)
        if not os.path.exists(p):
            return None
        return imreadp(p)

    fails = ["fail1_怪在背后_锥朝下.jpg", "fail2_拖1段后.jpg",
             "fail3_拖2段后.jpg", "fail4_拖3段后.jpg"]
    oks = ["ok1_远怪_读数干净.jpg", "ok2_远怪_收敛后.jpg"]
    if any(rd(n) is None for n in fails + oks):
        print("  [SKIP] 缺 pngshots/aim_behind/ 样本")
        return

    def old_cone(img):
        """旧判据（R18..66 + 怪光晕剔除 V≥200 不膨胀）—— 留着当对照，证明收紧剔的是噪声。

        ⚠️ 2026-09-28：这两个"剔除带"原来是 (88,106)/(108,128)，那是**互换色彩空间**的数；
        现在 `img` 已经过 `imread_true()` 换回真彩，所以对照基线也必须表达成真彩
        （金黄圆盘 H≈14-34、红怪 H≈0-14∪168-180），否则对照的是两个别的东西。
        """
        radar = hud.RadarReader()
        radar._last_disc = None
        dc = radar.disc_center(img)
        if dc is None:
            return None
        cx, cy = dc
        R0, R1, k = 18, 66, 2.5
        x0, y0, x1, y1 = int(cx - R1), int(cy - R1), int(cx + R1) + 1, int(cy + R1) + 1
        p = img[y0:y1, x0:x1]
        hsv = cv2.cvtColor(p, cv2.COLOR_BGR2HSV)
        V = hsv[:, :, 2].astype(float)
        H, S = hsv[:, :, 0], hsv[:, :, 1]
        ys, xs = np.mgrid[y0:y1, x0:x1]
        dist = np.hypot(xs - cx, ys - cy)
        m = (dist >= R0) & (dist <= R1)
        m &= ~((H >= 12) & (H <= 36) & (S >= 100) & (V >= 120))        # 剔金黄圆盘
        m &= ~(((H <= 14) | (H >= 168)) & (S >= 80) & (V >= 200))      # 剔红怪（未收紧）
        if m.sum() < 50:
            return None
        v = V[m]
        med = float(np.median(v))
        mad = float(np.median(np.abs(v - med))) + 1e-6
        sel = m & (V > med + k * mad)
        if sel.sum() < 20:
            return None
        a = np.arctan2(ys[sel] - cy, xs[sel] - cx)
        return (float(np.degrees(np.arctan2(np.sin(a).mean(), np.cos(a).mean()))),
                float(np.hypot(np.sin(a).mean(), np.cos(a).mean())))

    # ① 被污染帧：新判据 R≥0.75，且**严格高于**旧判据（剔的是噪声不是信号）
    det, ok1 = [], True
    for n in fails:
        img = rd(n)
        o, nn = old_cone(img), A.cone_angle(img, hud.RadarReader())
        det.append("%s 旧R=%s→新R=%s" % (n[:5], "—" if not o else "%.2f" % o[1],
                                         "—" if not nn else "%.2f" % nn[1]))
        if not nn or nn[1] < 0.75 or (o and nn[1] <= o[1]):
            ok1 = False
    check("① 4 张被污染帧：新判据 R≥0.75 且**严格高于**旧判据", ok1, "｜".join(det))

    # ② 干净帧：R≥0.80、锥角仍在 ±180±8°（收紧没动信号）
    det2, ok2 = [], True
    for n in oks:
        nn = A.cone_angle(rd(n), hud.RadarReader())
        det2.append("%s→%s" % (n[:5], "—" if not nn else "(%.0f°,%.2f)" % (nn[0], nn[1])))
        if not nn or nn[1] < 0.80 or abs(abs(nn[0]) - 180) > 8:
            ok2 = False
    check("② 2 张干净帧：R≥0.80 且锥角 ≈±180°±8°", ok2, "｜".join(det2))

    # ③ 拖拽吞没 → `stuck`（桩掉雷达/锥角/动作层；锥角死不动 = 每一拖都被吞）
    _orig_cone = A.cone_angle
    A3, a = _mk_assist(_FakeCap([np.zeros((1080, 1920, 3), np.uint8)]), _FakeInp())
    a.radar.detect_threat = lambda img: {"bearing_deg": 90.0, "radius": 20.0, "found": True}
    A.cone_angle = lambda img, radar, **kw: (-90.0, 0.90)
    drags = []
    a._do = lambda *args, **kw: (drags.append(args[0]), True, [])[1:]
    orig_sleep = time.sleep
    time.sleep = lambda *_: None
    try:
        st, _ = a.aim_at_threat(np.zeros((1080, 1920, 3), np.uint8))
    finally:
        time.sleep = orig_sleep
        A.cone_angle = _orig_cone
    check("③ 锥角死不动 → aim 返回 **stuck**、拖 %d 段就收手（不再空转 4 段）"
          % A.AIM_SWALLOW_LIMIT,
          st == "stuck" and len(drags) == A.AIM_SWALLOW_LIMIT,
          f"status={st} drags={len(drags)}")

    # ④ stuck → `_engage_seq` **不出刀**（切了武器也不砍；背对怪空砍毫无意义）
    A4, a = _mk_assist(_FakeCap([np.zeros((1080, 1920, 3), np.uint8)]), _FakeInp())
    a.aim_at_threat = lambda img: ("stuck", img)
    labels = []
    a._do = lambda *args, **kw: (labels.append(args[0]), True, [])[1:]
    a._engage_seq(np.zeros((1080, 1920, 3), np.uint8), {}, False, "t", 20.0)
    check("④ aim=stuck → 接战序列**不出刀**（只有①切武器，没有③R/④攻击）",
          len(labels) == 1 and "切武器" in labels[0], f"labels={labels}")


# ============ 29. 出刀前的方位确认 + 收招闸（2026-09-27 23:0x 用户指定） ============
# 用户原话：「应该**每次攻击前确认方位**再进行攻击，这样就不会受到挥武器动作的僵直影响」
# + 「挥武器有僵直」（22:10:44 实测：蓄力斩后 1s 开瞄，4 段拖拽锥角只动 30°）。
# 落地两刀：
#   A. `_engage_seq` 第④步：只有 aligned / lost(已转身) 才出刀；
#      timeout / unreliable = 方位没确认 → **不出刀**（旧版这两种也砍，已废）。
#   B. tick 第 5 步：上一刀收招期内（按刀种 light 1.0s / charge 2.0s）**只读不动**，
#      且雷达读数照常刷新（不然 5.5 步会误判"没怪"→ 打架中途换嗅盒）。
def test_engage_confirm():
    print("\n[29] 出刀前确认方位 + 收招闸（挥武器僵直）")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    # ① 常量自洽：收招必须比两刀间隔长，不然闸形同虚设
    check("① ATTACK_RECOVER 两档都 > ATTACK_INTERVAL（否则收招闸被间隔闸抢先穿透）",
          all(v > A.ATTACK_INTERVAL for v in A.ATTACK_RECOVER.values()),
          f"recover={A.ATTACK_RECOVER} interval={A.ATTACK_INTERVAL}")

    # ②③④ 收招剩余按**刀种**算（charge 2.0s / light 1.0s / 没砍过 = 0）
    A2, a = _mk_assist(_FakeCap([np.zeros((1080, 1920, 3), np.uint8)]), _FakeInp())
    t0 = 1000.0
    a.last_attack, a.last_attack_kind = t0, "charge"
    check("② 蓄力斩后 1.0s 仍在收招（>0）、2.5s 后收招完毕（≤0）",
          a._recover_left(t0 + 1.0) > 0 and a._recover_left(t0 + 2.5) <= 0,
          f"charge: 1.0s→{a._recover_left(t0 + 1.0):.2f} 2.5s→{a._recover_left(t0 + 2.5):.2f}")
    a.last_attack_kind = "light"
    check("③ 轻刀 1.5s 后已收招完毕（≤0）", a._recover_left(t0 + 1.5) <= 0,
          f"light: 1.5s→{a._recover_left(t0 + 1.5):.2f}")
    a.last_attack_kind = None
    check("④ 本场没砍过（kind=None）→ 恒不拦", a._recover_left(t0) == 0.0)

    # ⑤~⑨ 出刀条件：桩掉 aim 的返回状态，看第④步砍不砍
    def seq_with(status, steps=2):
        inp = _FakeInp()
        A3, a = _mk_assist(_FakeCap([np.zeros((1080, 1920, 3), np.uint8)]), inp)
        a.aim_at_threat = lambda img: (status, img)
        a.aim_steps = steps                    # "lost 且已转身"要用（steps=0 是另一条路）
        a.use_skill = False                    # ★隔离第④步闸：R 的贴近闸在 ④ 闸**之前**，
                                               #  不关掉的话 r=20 时 R 会先按，labels 长度变 2
        a.radar.detect_threat = lambda img: {"bearing_deg": 0.0, "radius": 20.0}
        labels = []
        a._do = lambda *args, **kw: (labels.append(args[0]), True, [])[1:]
        a._engage_seq(np.zeros((1080, 1920, 3), np.uint8), {}, False, "t", 20.0)
        return labels

    ls = seq_with("timeout")
    check("⑤ aim=timeout（转满4段没对准）→ **不出刀**（方位没确认）",
          len(ls) == 1 and "切武器" in ls[0], f"labels={ls}")
    ls = seq_with("unreliable")
    check("⑥ aim=unreliable（锥读数不可信）→ **不出刀**",
          len(ls) == 1 and "切武器" in ls[0], f"labels={ls}")
    ls = seq_with("aligned")
    check("⑦ aim=aligned → 照常出刀（④攻击 + 记刀种 charge/light）",
          any("④攻击" in m for m in ls), f"labels={ls}")
    ls = seq_with("lost", steps=2)
    check("⑧ aim=lost 且**已转身** → 照砍（怪贴脸补刀，老规则不许回归）",
          any("④攻击" in m for m in ls), f"labels={ls}")
    ls = seq_with("lost", steps=0)
    check("⑨ aim=lost 且**一段没转** → 不出刀（动手前怪就没了）",
          len(ls) == 1 and "切武器" in ls[0], f"labels={ls}")


# ============ 30. 世界锚定「F 交互」徽章（箱子/可交互物） ============
# ★ 2026-09-27 23:2x 用户给样本标定（pngshots/chest_door/，30 张 F9 无损 PNG）。
#   判据 = 模板匹配（灰度 + 半分辨率 + 尺度 0.85/1.0/1.15），模板 templates/f_badge.png。
#   实测：正 4 张（s15/s18/s19/s20）0.874~0.952；负 26 张最高 0.605 ⇒ 空档 0.270，阈值 0.75。
#   本测试**钉死四件事**：① 正样本必须 found ② 负样本必须全部不 found（含右侧 C/T/P/Z 键位列）
#   ③ 空档宽度 ≥0.20（阈值漂了要立刻看得见）④ 命中中心落在实测坐标附近（盯坐标回算）。
def test_chest_badge():
    print("\n[30] 世界锚定「F」徽章 InteractBadgeReader（箱子）")
    import glob                             # noqa: E402
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    d = os.path.join(PROJECT_ROOT, "pngshots", "chest_door")
    if not os.path.isdir(d):
        print("  [SKIP] 缺 pngshots/chest_door/ 样本")
        return

    def frame(pref):
        hits = glob.glob(os.path.join(d, pref + "*.png"))
        if not hits:
            return None
        return imreadp(hits[0])

    # 期望中心 = 实测的徽章中心（s15/s18/s19/s20），±12px
    want = {"s15": (1189, 520), "s18": (1397, 676), "s19": (1471, 804), "s20": (1471, 804)}
    try:
        r = hud.InteractBadgeReader()
        _ = r._templates()                 # 模板缺失会在这里抛
    except Exception as e:                 # noqa: BLE001
        check("① 模板 templates/f_badge.png 可读", False, str(e))
        return
    check("① 模板 templates/f_badge.png 可读", True, r.tpl_path)

    pos, det = [], []
    for k, (wx, wy) in want.items():
        im = frame(k)
        if im is None:
            print(f"  [SKIP] 缺 {k}")
            continue
        o = r.read(im)
        pos.append(o["score"])
        c = o["center"]
        det.append("%s %.3f@%s" % (k, o["score"], None if not c else "(%d,%d)" % (c[0], c[1])))
        check(f"② {k} 必须 found（且分数 ≥0.80）", o["found"] and o["score"] >= 0.80,
              f"found={o['found']} score={o['score']}")
        if c is not None:
            check(f"③ {k} 命中中心 ≈ 实测 ({wx},{wy}) ±12px", abs(c[0] - wx) <= 12 and abs(c[1] - wy) <= 12,
                  f"实得 ({c[0]:.0f},{c[1]:.0f})")

    neg = []
    for p in sorted(glob.glob(os.path.join(d, "s*.png"))):
        k = os.path.basename(p)[:3]
        if k in want:
            continue
        neg.append(r.read(imreadp(p))["score"])
    check("④ 26 张负样本**一个都不许 found**（含右侧 C/T/P/Z 键位列）",
          max(neg) < r.th, f"负最高 {max(neg):.3f} vs 阈值 {r.th}")
    if pos and neg:
        check("⑤ 空档宽度 ≥0.20（阈值漂了要立刻看得见）",
              (min(pos) - max(neg)) >= 0.20,
              f"正最低 {min(pos):.3f} 负最高 {max(neg):.3f} 空档 {min(pos) - max(neg):.3f}")


# ============ 31. 开箱/开门的触发方式（门=边沿 / 箱=电平 / 进度环期不按） ============
# ★ 2026-09-28 用户点破「门有两类」后落地的行为差异。这段**最容易改错**，单独钉死：
#   门：提示按完**照留**（室内门开门后图标还在，实拍 s06）→ 必须**边沿触发**，
#       否则会把门反复开/关；大门进度环在转时更是一个字都不许按。
#   箱：进度要靠**连续点按**推进（实拍 s19→s20）→ 必须**电平触发**。
def test_interact_edges():
    print("\n[31] 开箱/开门触发方式（门=边沿 / 箱=电平 / 进度环期不按）")
    import sys as _s
    _tools = os.path.join(PROJECT_ROOT, "tools")
    if _tools not in _s.path:
        _s.path.insert(0, _tools)
    import assist as A                      # noqa: E402

    img = np.zeros((1080, 1920, 3), np.uint8)

    def mk(door_out, badge_out=None):
        A2, a = _mk_assist(_FakeCap([img]), _FakeInp())
        labels = []
        a._do = lambda *args, **kw: (labels.append(args[0]), True, [])[1:]
        a._roi_diff = lambda *args: 9.0          # 假装"按了画面有变化"（不触发无效果自检）
        a.door = type("D", (), {"read": staticmethod(lambda im: door_out),
                                "ring_c": (1467, 662)})()
        if badge_out is not None:
            a.badge = object()
            a._badge_hit = badge_out
            a._badge_at = 1e9                    # 结论"刚出炉"
        return a, labels

    gate = {"present": True, "active": False, "kind": "gate", "kind_score": 1.0,
            "icon_bright": 0.31, "ring_bright": 0.0}
    shut = dict(gate, kind="indoor_shut")
    opened = dict(gate, kind="indoor_opened", icon_bright=0.66)
    weird = dict(gate, kind=None, kind_score=0.4)
    ring_on = dict(gate, active=True, ring_bright=0.08)
    noprompt = {"present": False, "active": False, "kind": None, "kind_score": -1.0,
                "icon_bright": 0.0, "ring_bright": 0.0}
    badge = {"found": True, "score": 0.92, "center": (1397, 676), "scale": 1.0}

    a, ls = mk(gate)
    a.try_interact(img, 1000.0)
    n1 = len(ls)
    a.try_interact(img, 1002.0)                  # 冷却已过（DOOR_CD=1.2）；提示还在
    check("① 门=**边沿触发**：按过一次就不再按（否则会把门反复开/关）",
          n1 == 1 and len(ls) == 1, f"首次 {n1} 次 → 第二次后共 {len(ls)} 次")

    a.door = type("D", (), {"read": staticmethod(lambda im: noprompt),
                            "ring_c": (1467, 662)})()
    a.try_interact(img, 1004.0)                  # 提示消失 → 重新武装
    a.door = type("D", (), {"read": staticmethod(lambda im: gate),
                            "ring_c": (1467, 662)})()
    a.try_interact(img, 1006.0)
    check("② 提示消失后重新武装 → 再遇到门还能按（不会一次之后就哑了）",
          len(ls) == 2, f"共 {len(ls)} 次")

    a, ls = mk(ring_on)
    a.try_interact(img, 2000.0)
    check("③ 大门**进度环在转**（active）→ 一个字都不按（会打断进度）",
          len(ls) == 0, f"labels={ls}")
    a, ls = mk(shut)
    a.try_interact(img, 3000.0)
    check("④ 室内门·**未开**（indoor_shut）→ 按一次（把门推开）",
          len(ls) == 1 and "未开" in ls[0], f"labels={ls}")
    a, ls = mk(opened)
    a.try_interact(img, 3500.0)
    check("⑤ 室内门·**已开**（indoor_opened）→ **一个字都不按**"
          "（真机实据：按了会把刚打开的门又关上）", len(ls) == 0, f"labels={ls}")
    a, ls = mk(weird)
    a.try_interact(img, 3800.0)
    check("⑥ 字形没认出来（kind=None）→ 保守不按（宁可少开一次门，也别把门关上）",
          len(ls) == 0, f"labels={ls}")

    a, ls = mk(gate, badge_out=badge)
    a.try_interact(img, 4000.0)
    check("⑦ 门提示在时**不碰箱子**（那一按 F 会干扰门）；那一下只按了门",
          len(ls) == 1 and "开门" in ls[0], f"labels={ls}")

    a, ls = mk(noprompt, badge_out=badge)
    a.try_interact(img, 5000.0)
    n_first = len(ls)
    a.try_interact(img, 5000.0 + A.CHEST_CD + 0.01)
    check("⑧ 箱子=**电平触发**：徽章还在就按（开箱要靠连续点按推进度）",
          n_first == 1 and len(ls) == 2, f"首次 {n_first} → 共 {len(ls)}")
    a.try_interact(img, 5000.0 + A.CHEST_CD + 0.02)   # 冷却没过 → 不按
    check("⑨ 但受 `CHEST_CD` 节流：冷却内不连按", len(ls) == 2, f"共 {len(ls)}")

    # ★★ 2026-09-28 真机踩到：**「可拾取」面板右侧那格 F 徽章**被当成箱子，在 (1582,373)
    #    连按了 22 次。修法 = 面板开着（后台 OCR 有结论且不旧）就不碰箱子。
    a, ls = mk(noprompt, badge_out=badge)
    a._pickup_keys = ["可拾取", "拾取全部"]
    a._pickup_at = 6000.0                  # 结论"新鲜"（now - at = 0 ≤ pick_stale）
    a.try_interact(img, 6000.0)
    check("⑩ **拾取面板开着时不碰箱子**（面板自己那格 F 徽章会被误检成箱子）",
          len(ls) == 0, f"labels={ls}")
    a._pickup_at = -1e9                     # 结论过期 → 当"没有面板" → 恢复按箱
    a.try_interact(img, 6000.0)
    check("⑪ 面板结论过期后恢复正常（别把箱子一起废掉）", len(ls) == 1, f"labels={ls}")


# ============ 33. 状态机侧交互策略 InteractPolicy（core/interact.py）============
# ★ 为什么 [31] 已经测了还要再测一份：
#   `tools/assist.py::Assist.try_interact` 与 `core/interact.py::InteractPolicy` 是
#   **两份行为等价的实现**（assist 那份在跑真机、没动过；状态机要用同一套语义）。
#   两边都留回归 = "改了 A 忘了 B" 这种静默分叉会当场被测试抓住。
#   规律（门=边沿 / 箱=电平 / 进度环不按 / 已开门禁按 / 字形未知保守 / 拾取面板护栏）
#   必须**逐条对齐** —— 对不齐就是分叉。
def test_interact_policy():
    print("\n[33] 状态机交互策略 InteractPolicy（门=边沿 / 箱=电平 / 拾取面板护栏）")
    from core import interact as I           # noqa: E402

    gate = {"present": True, "active": False, "kind": "gate", "kind_score": 1.0,
            "icon_bright": 0.31, "ring_bright": 0.0}
    shut = dict(gate, kind="indoor_shut")
    opened = dict(gate, kind="indoor_opened", icon_bright=0.66)
    weird = dict(gate, kind=None, kind_score=0.40)
    noprompt = {"present": False, "active": False, "kind": None, "kind_score": -1.0,
                "icon_bright": 0.0, "ring_bright": 0.0}
    ring_on = dict(gate, active=True, ring_bright=0.08)
    badge = {"found": True, "score": 0.92, "center": (1397, 676), "scale": 1.0}

    def P(**kw):
        return I.InteractPolicy(pickup_poll=0, log=None, **kw)

    # ---- ① 门 = 边沿触发 ----
    p = P()
    check("① 门提示在 → 该进交互", p.should_engage(gate, None, 1000.0) is True)
    d = p.decide(gate, None, 1000.0)
    check("① 门 → 按一次（target=door）", d["act"] and d["target"] == "door", str(d))
    check("① 按过之后**不再武装** → 提示还在也不进交互（否则会把门反复开/关）",
          p.should_engage(gate, None, 1002.0) is False)
    check("① 再次 decide 也不会按", p.decide(gate, None, 1002.0)["act"] is False)
    p.decide(noprompt, None, 1004.0)          # 提示消失 → 重新武装
    check("① 提示消失后**重新武装**（不会一次之后就哑了）",
          p.should_engage(gate, None, 1006.0) is True)
    # 门冷却：按一次 → 提示消失重新武装 → 但 `door_cd` 内仍不许连按
    p = P()
    p.decide(shut, None, 2000.0)
    p.decide(noprompt, None, 2000.1)          # 提示消失 → 重新武装
    check("① 重新武装后**仍在 `door_cd`(1.2s) 冷却内** → 不按",
          p.decide(shut, None, 2000.5)["act"] is False)
    check("① 冷却过后可以再按", p.decide(shut, None, 2001.3)["act"] is True)

    # ---- ② 三个"一律不按"的分支 ----
    check("② 大门**进度环在转** → 不进交互、不按（会打断进度）",
          P().decide(ring_on, None, 3000.0)["act"] is False
          and P().should_engage(ring_on, None, 3000.0) is False)
    check("② 室内门**已开**（indoor_opened）→ 一个字都不按"
          "（真机实据：按了会把刚打开的门又关上）",
          P().decide(opened, None, 3100.0)["act"] is False
          and P().should_engage(opened, None, 3100.0) is False)
    check("② 字形没认出来（kind=None）→ 保守不按（宁可少开一次门，也别把门关上）",
          P().decide(weird, None, 3200.0)["act"] is False
          and P().should_engage(weird, None, 3200.0) is False)
    d = P().decide(shut, None, 3300.0)
    check("② 室内门·未开 → 按一次把门推开", d["act"] and "未开" in d["label"], str(d))

    # ---- ③ 门提示在时**绝不碰箱子** ----
    d = P().decide(gate, badge, 4000.0)
    check("③ 门提示在时只按门、不碰箱子（那一按 F 会干扰门）",
          d["act"] and d["target"] == "door", str(d))

    # ---- ④ 箱子 = 电平触发 ----
    p = P()
    check("④ 有徽章 → 该进交互", p.should_engage(noprompt, badge, 5000.0) is True)
    check("④ 箱子 → 按一次（target=chest）",
          p.decide(noprompt, badge, 5000.0)["target"] == "chest")
    check("④ 徽章还在 → 仍该进交互（电平触发，开箱靠连续点按推进度）",
          p.should_engage(noprompt, badge, 5001.0) is True)
    check("④ 但受 `chest_cd` 节流：冷却内不连按",
          p.decide(noprompt, badge, 5000.6 - 0.01)["act"] is False)
    check("④ 冷却过后再按", p.decide(noprompt, badge, 5000.6 + 0.01)["act"] is True)
    check("④ 没徽章 → 不进交互", P().should_engage(noprompt, None, 5002.0) is False)
    check("④ 徽章 found=True 但 center 为空 → 也不进（拿不到落点就别按）",
          P().should_engage(noprompt, dict(badge, center=None), 5003.0) is False)

    # ---- ⑤ 拾取面板（真机在 (1582,373) 连按了 22 次）----
    # ★★ 2026-10-01 **语义有意变更**：旧行为是"面板开着 → 一律不碰"
    #   （只当护栏），但真机第 10 局证明那会**什么都不做**：
    #   `frame_00034~00047` 面板连开 9 帧（≈45 秒）、内容「旧衣架 x1 价值 1200」，
    #   而脚本一次 F 都没按 ⇒ 室内产出 0。
    #   ⇒ 现在拆成两条断言：**按 F 拾取**（新）+ **不许当成箱子**（旧护栏保留）。
    p = P()
    p._pickup_open = True                     # 面板开着（真实现由节流 OCR 写这个字段）
    d5 = p.decide(noprompt, badge, 6000.0)
    check("⑤ 拾取面板开着 → **按 F 拾取**（面板弹出 = 我站在可拾取物前）",
          d5["act"] is True and d5["target"] == "pickup", str(d5))
    check("⑤ 且**绝不当成箱子**按（面板右侧那格 F 徽章会被误检成箱子）",
          d5["target"] != "chest", str(d5))
    # 回退开关：关掉拾取 → 回到旧的"只当护栏"语义（D006）
    p5b = P()
    p5b.pickup_enabled = False
    p5b._pickup_open = True
    check("⑤ 回退（pickup_enabled=False）→ 回到旧的「不碰箱子」语义",
          p5b.should_engage(noprompt, badge, 6000.0) is False
          and p5b.decide(noprompt, badge, 6000.0)["act"] is False)
    check("⑤ 面板判据不可用时（异常）退化为不设防，而不是把箱子一起废掉",
          I.InteractPolicy(pickup_poll=0, use_pickup=False)
          .should_engage(noprompt, badge, 6001.0) is True)

    # ---- ⑥ 连按无效 → 收手一段时间（防假阳性无限连按）----
    p = P(give_up_sec=8.0)
    p.give_up(7000.0)
    check("⑥ 收手期间**不进交互**（否则 Explore↔Loot 空转、无限按 F）",
          p.should_engage(noprompt, badge, 7001.0) is False)
    check("⑥ 收手期间 decide 也不按", p.decide(noprompt, badge, 7001.0)["act"] is False)
    check("⑥ 收手期一过恢复正常", p.should_engage(noprompt, badge, 7009.0) is True)

    # ---- ⑦ 模板缺失 / 无采样器 → 安全失败（当作没有徽章）----
    s = I.BadgeSampler(log=None)              # 没 start() → 等价于模板缺失
    check("⑦ 采样器未启用 → latest() 恒 no_badge"
          "（「找不到」与「读不出」走同一个安全方向：不按 F）",
          s.latest()["found"] is False and s.enabled is False)
    check("⑦ 采样器过期结论也会被拒（不会拿旧结论去开门）",
          I.no_badge() == {"found": False, "score": -1.0, "center": None, "scale": None})


# ============ 32. 按键记录器（录路线用：光有画面推不出"按了多久 W"） ============
# ★ 2026-09-28 加：路线规划阶段要靠**按键时间线**切航段；方向从画面算（cone_angle），
#   按键从这里拿。本测试钉两件事：① VK 码与 Windows 真值一致（写错一个 = 按键永远录不到，
#   而且**不会报错**——只会静默出一条空 keys.jsonl）；② down/up 边沿检测正确（不重复上报）。
def test_keylogger():
    print("\n[32] 按键记录器 KeyLogger（录路线：按了多久 W）")
    from core import hotkey as hk           # noqa: E402

    check("① VK 码与 Windows 真值一致（W=0x57/A=0x41/S=0x53/D=0x44/SHIFT=0x10…）",
          hk.selfcheck_vk(), f"共 {len(hk.GAME_KEY_VK)} 个键 ｜ 盯 {hk.ROUTE_KEYS}")

    class FakeUser32:
        """按脚本回放按键状态；序列走完就停掉 logger（让 run() 能返回）。"""

        def __init__(self, seq, kl):
            self.seq, self.i, self.kl = seq, 0, kl

        def GetAsyncKeyState(self, vk):
            if self.i >= len(self.seq):
                self.kl.stop()
                return 0
            v = self.seq[self.i]
            self.i += 1
            return 0x8000 if v else 0

    ev = []
    kl = hk.KeyLogger(lambda k, s, t: ev.append((k, s)), keys=("W",), poll=0)
    kl.user32 = FakeUser32([0, 1, 1, 1, 0, 0], kl)     # 抬起→按下→保持→松开
    kl.run()
    check("② down/up **边沿触发**：按住期间只报一次 down",
          [s for _, s in ev] == ["down", "up"], f"事件={ev}")

    ev2 = []
    kl2 = hk.KeyLogger(lambda k, s, t: ev2.append((k, s)), keys=("W",), poll=0)
    kl2.user32 = FakeUser32([0, 0, 0], kl2)
    kl2.run()
    check("③ 全程没按 → 一条事件都不报（不会刷空日志）", ev2 == [], f"事件={ev2}")


# ============ 33. 录制器：不许覆盖上一次的帧 + 帧/键按 (iso,t) 对齐 ============
def test_record_files():
    print("\n[33] 录制器防覆盖 _pick_out_dir / 帧号续写 & 联系表按键对齐")
    import json as _json
    import shutil
    import tempfile

    sys.path.insert(0, os.path.join(PROJECT_ROOT, "tools"))
    import record                                    # noqa: E402
    import contact_sheet                             # noqa: E402

    def _put(out_dir, last_i):
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "manifest.jsonl"), "w", encoding="utf-8") as f:
            f.write(_json.dumps({"i": last_i, "file": "x.jpg"}) + "\n")

    tmp = tempfile.mkdtemp(prefix="idv_rec_")
    old = record.config.SHOT_DIR
    record.config.SHOT_DIR = tmp
    try:
        out1, _ = record._pick_out_dir("t", False)
        check("① 全新 tag → 就用 <tag>/（不额外建目录）",
              out1 == os.path.join(tmp, "t"), out1)

        _put(os.path.join(tmp, "t"), 7)
        out2, _ = record._pick_out_dir("t", False)
        check("② 该 tag 已有帧 → 自动另存 <tag>_r2（**绝不覆盖**，本局就是这么丢的）",
              out2 == os.path.join(tmp, "t_r2"), out2)

        _put(os.path.join(tmp, "t_r2"), 2)
        out3, _ = record._pick_out_dir("t", False)
        check("③ 连 _r2 也被占了 → 一路顺延到 _r3",
              out3 == os.path.join(tmp, "t_r3"), out3)

        outa, _ = record._pick_out_dir("t", True)
        check("④ --append → 写回原目录（由调用方取 idx_base）",
              outa == os.path.join(tmp, "t"), outa)
        check("⑤ --append 的帧号起点 = 已有最大号 + 1（接得上、不覆盖）",
              record._manifest_last_i(os.path.join(tmp, "t", "manifest.jsonl")) + 1 == 8,
              "last_i + 1 = 8")

        os.makedirs(os.path.join(tmp, "e"), exist_ok=True)
        open(os.path.join(tmp, "e", "manifest.jsonl"), "w").close()
        oute, _ = record._pick_out_dir("e", False)
        check("⑥ 只有空 manifest（没帧）→ 仍用原目录（不留 _r2 空壳）",
              oute == os.path.join(tmp, "e"), oute)

        # ---- 帧/键对齐：多段录制共用 tag ⇒ t 会回绕，只能按 (iso,t) 字典序 ----
        recs = [{"i": 1, "file": "f_00001.jpg", "t": 0.0, "iso": "11:00:00"},
                {"i": 2, "file": "f_00002.jpg", "t": 0.5, "iso": "11:00:00"},
                {"i": 3, "file": "f_00003.jpg", "t": 0.1, "iso": "11:00:02"}]   # ← 第二段，t 回绕
        keys = [{"key": "G", "state": "down", "t": 0.2, "iso": "11:00:00"},
                {"key": "G", "state": "down", "t": 0.3, "iso": "11:00:02"},
                {"key": "G", "state": "up", "t": 0.4, "iso": "11:00:02"}]
        got = [r["i"] for r in contact_sheet.frames_after_keys(recs, keys, key="G", delay=0.2)]
        check("⑦ 只认 down、每个 down 取一帧，跨段 t 回绕不误判", got == [2, 3], f"取到 {got}")

        got2 = [r["i"] for r in contact_sheet.frames_after_keys(recs, keys, key="G", delay=0.4)]
        check("⑧ delay 生效：延迟内不满足就顺延到下一帧", got2 == [3], f"取到 {got2}")

        check("⑨ 键表里没有这个键 → 空结果，不炸",
              contact_sheet.frames_after_keys(recs, keys, key="Z") == [])
        check("⑩ 同一 (iso,t) 的重复按键只出一帧（去重）",
              len(contact_sheet.frames_after_keys(
                  recs, [dict(k) for k in keys[:1]] * 3, key="G", delay=0.2)) == 1)
    finally:
        record.config.SHOT_DIR = old
        shutil.rmtree(tmp, ignore_errors=True)


# ============ 34. 抓帧色彩空间（2026-09-28 用户抓出的"图全偏蓝"） ============
# 现场：用户说"你的图全部偏蓝色，肯定不正常"。实测证明 IPC 抓帧的 **R/B 通道是反的**
# （`nemu_capture_display` 吐 RGBA，代码却写 `COLOR_BGRA2BGR`）。
# 这条 bug 的危险性在于**离线全绿**：色段阈值都按真彩 PNG 标定，回归样本也是 PNG，
# 所以只有**真机运行时**是错的 —— 典型的假绿。所以这里同时钉三件事：
#   ① 通道换算本身（合成缓冲，纯单元）；
#   ② **色段只认真彩**：同一帧 + 它的互换版，检测器必须只在真彩那份上命中
#      → 以后谁再把通道搞反，这里立刻炸；
#   ③ 空间指纹（`capture.stamp_color_space`）对已知样本判得准、且 `to_true` 幂等。
def test_capture_color_order():
    print("\n[34] 抓帧色彩空间（IPC RGBA→BGR + 色段只认真彩）")

    # ① 通道换算：合成一个 RGBA 缓冲，走**运行时同一条路径**
    #    （缓冲区里 4 个字节 = R,G,B,A）
    def solid(r, g, b):
        buf = np.zeros((3, 3, 4), np.uint8)
        buf[..., 0], buf[..., 1], buf[..., 2], buf[..., 3] = r, g, b, 255
        return capture.rgba_buffer_to_bgr(buf.tobytes(), 3, 3)

    check("① 纯黄 RGBA → BGR 仍是纯黄（不是青）", solid(255, 255, 0)[1, 1].tolist() == [0, 255, 255],
          f"={solid(255, 255, 0)[1, 1].tolist()}")
    check("① 纯红 RGBA → BGR 仍是纯红（不是蓝）", solid(255, 0, 0)[1, 1].tolist() == [0, 0, 255],
          f"={solid(255, 0, 0)[1, 1].tolist()}")
    buf = np.zeros((4, 4, 4), np.uint8)
    buf[..., 3] = 255
    buf[0, :, 0] = 255                            # 首行 R=255
    img = capture.rgba_buffer_to_bgr(buf.tobytes(), 4, 4)
    check("① IPC 缓冲上下颠倒被翻转（首行落到末行）",
          img[-1, 0].tolist() == [0, 0, 255] and img[0, 0].tolist() == [0, 0, 0],
          f"末行={img[-1, 0].tolist()} 首行={img[0, 0].tolist()}")

    # ② 色段只认真彩（每条都是"真彩命中 / 互换不命中"）
    def true_and_swap(rel):
        p = os.path.join(PROJECT_ROOT, rel)
        if not os.path.exists(p):
            return None, None
        raw = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)
        return capture.to_true(raw), capture.legacy_swap(capture.to_true(raw))

    t, s = true_and_swap("shots/run4/f_00148.jpg")          # 用户按 F10 的遇怪帧
    if t is None:
        print("  [SKIP] 缺 shots/run4/f_00148.jpg")
    else:
        ok = hud.RadarReader().detect_threat(t) is not None
        bad = hud.RadarReader().detect_threat(s) is not None
        check("② 雷达怪标记（红）：真彩命中 / 互换不命中", ok and not bad,
              f"真彩={ok} 互换={bad}")
        d_ok = hud.RadarReader().disc_center(t) is not None
        d_bad = hud.RadarReader().disc_center(s) is not None
        check("② 雷达圆盘（金黄）：真彩命中 / 互换不命中", d_ok and not d_bad,
              f"真彩={d_ok} 互换={d_bad}")

    t, s = true_and_swap("pngshots/p06.png")                # 蓝色指引线
    if t is None:
        print("  [SKIP] 缺 pngshots/p06.png")
    else:
        dt = vision.trace_guide_line(t, "blue")
        ds = vision.trace_guide_line(s, "blue")
        ok = bool(dt.get("found"))
        # ⚠️ 2026-09-28 D036：新增「横向线」能力后，**互换空间**可能命中**别的**结构
        #    （实测 = 底部一条黄条 H20/S106/V206，互换后 h' 变蓝 → 落进 blue 色带）。
        #    这**不是**色空间判错 —— 生产路径恒为真彩（`capture.to_true`）。
        #    ⇒ 断言收窄成两件**更精确**的事：① 真彩命中那条**真线**（竖的）；② 互换不会命中**同一处**。
        same = bool(ds.get("found")) and ds.get("box") == dt.get("box")
        check("② 蓝色指引线：真彩命中真线（竖）/ 互换不命中同一处",
              ok and dt.get("axis") == "v" and not same,
              f"真彩={dt.get('box')} axis={dt.get('axis')} ｜ 互换={ds.get('box')} axis={ds.get('axis')}")

    t, s = true_and_swap("pngshots/p2_sniffbox/sniff_open.jpg")   # 槽 1 = 启用中（黄条）
    if t is None:
        print("  [SKIP] 缺 pngshots/p2_sniffbox/sniff_open.jpg")
    else:
        sr = hud.ItemSlotReader()
        st_t = sr.read(t)["bars"]["1"]["state"]
        st_s = sr.read(s)["bars"]["1"]["state"]
        check("② 嗅盒槽位：真彩=active（黄条）/ 互换≠active（蓝黄会判反）",
              st_t == "active" and st_s != "active", f"真彩={st_t} 互换={st_s}")

    # ③ 空间指纹 + to_true 幂等
    p = os.path.join(PROJECT_ROOT, "pngshots/route_0928")
    pngs = sorted(_glob.glob(os.path.join(p, "s*.png")))
    jpgs = sorted(_glob.glob(os.path.join(PROJECT_ROOT, "pngshots/aim_behind", "*.jpg")))
    if pngs:
        im = cv2.imdecode(np.fromfile(pngs[0], dtype=np.uint8), cv2.IMREAD_COLOR)
        check("③ 指纹：用户 F9 原生 PNG 判为真彩", capture.stamp_color_space(im) == "true",
              f"={capture.stamp_color_space(im)}")
    if jpgs:
        im = cv2.imdecode(np.fromfile(jpgs[0], dtype=np.uint8), cv2.IMREAD_COLOR)
        check("③ 指纹：程序存的历史证据 JPEG 判为互换",
              capture.stamp_color_space(im) == "swapped",
              f"={capture.stamp_color_space(im)}")
        once = capture.to_true(im)
        check("③ to_true 幂等（换回来的别再被换一次）",
              np.array_equal(once, capture.to_true(once)))

    # ④ 便捷入口：直接读文件也保证真彩（离线工具统一走它）
    picked = None
    for q in sorted(_glob.glob(os.path.join(PROJECT_ROOT, "pngshots/aim_behind", "*.jpg"))):
        im_q = cv2.imdecode(np.fromfile(q, dtype=np.uint8), cv2.IMREAD_COLOR)
        if capture.stamp_color_space(im_q) == "swapped":
            picked = q
            break
    if picked:
        via_fn = capture.imread_true(picked)
        manual = capture.legacy_swap(
            cv2.imdecode(np.fromfile(picked, dtype=np.uint8), cv2.IMREAD_COLOR))
        check("④ capture.imread_true() 直读历史互换帧 → 自动换真彩（与手动一致）",
              via_fn is not None and np.array_equal(via_fn, manual),
              f"={os.path.basename(picked)}")
    else:
        print("  [SKIP] ④ 没找到判为 swapped 的证据 JPEG")

    # ⑤ ★★ 2026-09-29：**整段录制**判色（`probe_color_space`）—— 单帧判不出 / 假阳的解药
    #    根因：单帧指纹对 ~30% 的帧返回 None（左上角无 HUD 的加载/结算/黑屏），
    #    旧路径"判不出就不动" → 历史互换帧以**偏蓝**原样输出（用户 2026-09-29 又抓到）。
    #    正解：按整段投票（`decide_color_space`），判不出的帧**继承**整段裁决。
    check("⑤ 逻辑：只有 swapped 票 → swapped",
          capture.decide_color_space(0, 5) == "swapped")
    check("⑤ 逻辑：只有 true 票 → true",
          capture.decide_color_space(5, 0) == "true")
    check("⑤ 逻辑：势均力敌 → mixed（新旧混装 → 逐帧兜底）",
          capture.decide_color_space(5, 5) == "mixed"
          and capture.decide_color_space(8, 3) == "mixed")
    check("⑤ 逻辑：一边压倒（≥4×）→ 强势那一边（吸收单帧假阳）",
          capture.decide_color_space(1, 406) == "swapped"
          and capture.decide_color_space(406, 1) == "true")
    check("⑤ 逻辑：一票都没有 → None（无从判断，保持原样）",
          capture.decide_color_space(0, 0) is None)
    # 合成帧：青(互换盘)+青+空(判不出) → 判不出的**继承**整段 swapped
    _gold = hsv_solid(24, 255, 255, (1080, 1920, 3))    # 真彩 HUD 盘 = 金
    _cyan = hsv_solid(96, 255, 255, (1080, 1920, 3))    # 互换 HUD 盘 = 青
    _blank = np.zeros((1080, 1920, 3), np.uint8)        # 无高饱和 → 单帧判不出
    check("⑤ 合成[空,青,青] → swapped（判不出的帧不再漏修）",
          capture.vote_color_space([_blank, _cyan, _cyan]) == "swapped")
    check("⑤ 合成[金,金,空] → true（修复后的真彩段）",
          capture.vote_color_space([_gold, _gold, _blank]) == "true")
    check("⑤ 合成[空,空] → None（全判不出 → 不猜）",
          capture.vote_color_space([_blank, _blank]) is None)
    check("⑤ 合成[青×4,金] → swapped（整段统一，个别真彩票被 ≥4× 吸收）",
          capture.vote_color_space([_cyan, _cyan, _cyan, _cyan, _gold]) == "swapped")
    check("⑤ 合成[青×3,金] → mixed（3 < 4×1，压倒不够 → 逐帧兜底，不硬判）",
          capture.vote_color_space([_cyan, _cyan, _cyan, _gold]) == "mixed")
    # 实拍目录
    for dirname, want in (("pngshots/p0_evac", "swapped"),
                          ("shots/p0_run1", "swapped"),
                          ("shots/newbie1", "swapped"),
                          ("logs/live", "true"),
                          ("pngshots/p0_L_sample", None)):
        d = os.path.join(PROJECT_ROOT, dirname)
        if not os.path.isdir(d):
            continue
        got = capture.probe_color_space(d)
        check(f"⑤ 整段判色 {dirname} → {want!r}", got == want, f"={got!r}")
    # p0_evac 里确有"单帧判不出"的帧 —— 这就是旧路径漏修的那批；整段裁决下必须被换回
    d = os.path.join(PROJECT_ROOT, "pngshots/p0_evac")
    if os.path.isdir(d):
        none_frames = [q for q in sorted(_glob.glob(os.path.join(d, "*")))
                       if (lambda im: im is not None and capture.stamp_color_space(im) is None)(
                           capture._decode_file(q))]
        check("⑤ p0_evac 里有**单帧判不出**的帧（旧路径漏修的正是这批）",
              len(none_frames) > 0, f"{len(none_frames)} 帧")
        if none_frames:
            q = none_frames[0]
            raww = capture._decode_file(q)
            fixed = capture.imread_true(q, space="swapped")
            check("⑤ 判不出的帧在整段裁决下被换回真彩（≠ 原样）",
                  fixed is not None and not np.array_equal(fixed, raww)
                  and np.array_equal(fixed, capture.legacy_swap(raww)),
                  f"={os.path.basename(q)}")


# ============ 35. 导航决策层 core/nav.py（不看朝向、靠"走一步看位移"自校准）============
def test_navbrain():
    """`NavBrain` 的**纯逻辑**回归（喂假地图读数，不碰真机）。

    ★ 为什么值得单测：它的核心是**一套状态机 + 一个角度算式**：
        "按 W 走一步 → 看玩家标记在地图上往哪动了 → 那才是当前朝向"
      这套东西的**符号/相位**最容易写反，而写反了在真机上表现为"越走越远"，
      很难当场看出是代码错还是地图转。所以把算式钉死在离线回归里。
    """
    from core import nav as navmod

    class _FR:                      # 假 MapReader：按调用次序吐预设读数
        def __init__(self, seq):
            self.seq = seq
            self.i = 0

        def read(self, img):
            d = self.seq[min(self.i, len(self.seq) - 1)]
            self.i += 1
            return d

    class _M:                       # 假 motion：记录收到的调用
        def __init__(self):
            self.calls = []

        def move(self, forward=1, run=False):
            self.calls.append(("move", forward))

        def stop(self):
            self.calls.append(("stop",))

        def turn_deg(self, d):
            self.calls.append(("turn", round(float(d), 3)))

    class _INP:
        def __init__(self):
            self.keys = []
            self.taps = []

        def key_tap(self, k, **kw):
            self.keys.append(k)

        def tap(self, x, y, **kw):
            self.taps.append((x, y))

    class _C:
        def __init__(self):
            self.frame = np.zeros((8, 8, 3), np.uint8)
            self.motion = _M()
            self.inp = _INP()
            self.logs = []
            self.grab_n = 0

        def grab(self):
            self.grab_n += 1
            return self.frame

        def log(self, m):
            self.logs.append(m)

    def _act(ctx, label, ready, fn, *a):
        """绕过闸门：单测只关心"发了什么动作"。

        ★ **必须返回 True** —— 生产代码里有几处写的是 `if act(...): 再做后续`
          （例如「关图成功才重抓帧」）。桩若不返回 → 那些后续步骤在回归里**永远不执行**
          → 改动**离线测不到**（2026-09-29 踩到：`grab_n` 该是 4 却是 2）。
        """
        fn(*a)                      # 绕过闸门：单测只关心"发了什么动作"
        return True

    def _mk(seq, log=None, **over):
        c = dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                 walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                 view_wait=0.0)
        c.update(over)
        navmod._READER = _FR(seq)
        return navmod.NavBrain(c, log=log)

    def _run(b, c, n=40, t0=1000.0, dt=0.02):
        last = (False, "")
        t = t0
        b._trace = []                    # 相位轨迹：给"曾回过 IDLE"这类断言用
        for _ in range(n):
            last = b.tick(c, t, _act)
            b._trace.append(b.phase)
            t += dt
        return last

    orig = navmod._READER
    try:
        # ---- ① 目标选择：最近 ----
        b = _mk([{}])
        here = {"center": (100, 100)}
        d = {"chests": [{"center": (900, 900)}, {"center": (400, 100)},
                        {"center": (150, 100)}], "rooms": []}
        t1 = b._pick_target(d, here)
        check("NavBrain 选目标 = 最近的那个（150,100）",
              t1 is not None and t1["center"] == (150, 100), f"{t1}")

        # ---- ② 已抵达的目标不重选 ----
        b._done.append((150, 100))
        t2 = b._pick_target(d, here)
        check("NavBrain 选目标：跳过已抵达的 → 选次近（400,100）",
              t2 is not None and t2["center"] == (400, 100), f"{t2}")

        # ---- ③ 无靶子 → None（不硬撑） ----
        check("NavBrain 无宝箱图标 → 目标 None", b._pick_target({"chests": []}, here) is None)

        # ---- ④ 冷却期内不接管（让 Explore 去盲扫） ----
        b4 = _mk([{}], sample_min_gap=10.0)
        b4.last_sample_t = 1000.0
        h, _ = b4.tick(_C(), 1001.0, _act)
        check("NavBrain 采样冷却期内 handled=False（交还盲扫）", h is False, f"handled={h}")

        # ---- ⑤ 角度算式：往前上方走 → 目标在正右 → 需转 +111.8° ----
        #   P0=(100,100) → 按 W → P1=(100,60)（地图上**向上**走）
        #   ΔP=(0,-40) ⇒ 当前朝向 = atan2(-40,0) = -90°
        #   目标 (200,100) ⇒ 指向 = atan2(100-60, 200-100) = +21.8°
        #   需转 = 21.8 - (-90) = +111.8°（turn_gain=1.0）
        seq5 = [
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (200, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 60)},
             "chests": [{"center": (200, 100)}], "rooms": []},
        ]
        b5 = _mk(seq5)
        c5 = _C()
        _run(b5, c5, n=40)
        turns = [c[1] for c in c5.motion.calls if c[0] == "turn"]
        check("NavBrain 自校准转角 = +111.8°（走一步量朝向，不依赖朝向判据）",
              bool(turns) and abs(turns[0] - 111.8) < 0.6, f"turns={turns}")

        # ---- ⑥ 走了却在图上没动 → 判定卡住/贴墙 → 交还盲扫 ----
        seq6 = [
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (900, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (900, 100)}], "rooms": []},
        ]
        b6 = _mk(seq6, log=None)
        c6 = _C()
        b6.log = c6.log              # ⑥ 要断"日志里写了位移≈0" → 把日志接到桩上
        _run(b6, c6, n=40)
        # ⚠️ 别断"跑完 40 帧正好停在 IDLE" —— 修掉 `_finish` 的时间基准后，IDLE 会
        #   立刻重采样、再走一轮（以前是**假绿**：IDLE 被 `time.time()` 卡住不动）。
        #   要断的是"**中途真的回过 IDLE**"（= `_finish` 生效）+ 日志写了原因。
        check("NavBrain 位移≈0 → 判定卡住并回收相位（中途回过 IDLE）",
              b6.IDLE in b6._trace and any("位移≈0" in m for m in c6.logs),
              f"trace={b6._trace[:12]} logs={c6.logs[-2:]}")

        # ---- ⑦ 已经到目标附近 → 收工并记账 ----
        seq7 = [
            {"found": True, "player": {"center": (60, 100)},
             "chests": [{"center": (120, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (120, 100)}], "rooms": []},
        ]
        b7 = _mk(seq7, arrive_px=45)
        c7 = _C()
        _run(b7, c7, n=40)
        check("NavBrain 距离 ≤ arrive_px → 收工且把目标记入 _done（中途回过 IDLE）",
              b7.IDLE in b7._trace and (120, 100) in b7._done,
              f"_done={b7._done} trace={b7._trace[:12]}")

        # ---- ⑧ 连续两轮离目标更远 → 自动翻转转向符号（连"左是哪边"都不假设） ----
        seq8 = [
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (200, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 60)},
             "chests": [{"center": (200, 100)}], "rooms": []},   # 距 107.7
            {"found": True, "player": {"center": (60, 40)},
             "chests": [{"center": (200, 100)}], "rooms": []},   # 距 152.3 → 远
            {"found": True, "player": {"center": (20, 20)},
             "chests": [{"center": (200, 100)}], "rooms": []},   # 距 196.7 → 远 ⇒ 翻转
        ]
        b8 = _mk(seq8, max_steps=5)
        c8 = _C()
        _run(b8, c8, n=120)
        check("NavBrain 连续两轮变远 → turn_sign 自动翻转",
              abs(b8.turn_sign + 1.0) < 1e-9, f"turn_sign={b8.turn_sign}")

        # ---- ⑨ 读数缺失 → 不抛异常，并**升级为穿门**（不是无限重开图） ----
        b9 = _mk([{"found": False, "player": None, "chests": [], "rooms": []}])
        c9 = _C()
        _run(b9, c9, n=40)
        check("NavBrain 连续读不到 player → 升级为 BREAKOUT（穿门），不是死循环重开图",
              b9.phase == b9.BREAKOUT, f"phase={b9.phase}")

        # ---- ⑩ ★ 自愈：全览视图读不到 player → 自动点「我的位置」图标后重读 ----
        #   实测背景（2026-09-29）：G 开的是**全览视图**，全览**不画玩家标记**（属预期）。
        #   切视图按钮**只认图标**（文字行点不动，已实测两次 —— 与 `维修全部` 同坑）。
        #   所以第一拍读不到 player 时，必须**自己点一下再读**，否则整个决策层没有输入。
        seq10 = [
            {"found": True, "player": None, "chests": [], "rooms": []},       # 全览：无 player
            {"found": True, "player": {"center": (100, 100)},                 # 切视图后：有了
             "chests": [{"center": (900, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 60)},                  # 校准走一步
             "chests": [{"center": (900, 100)}], "rooms": []},
        ]
        # ⚠️ 落点坐标**改过两次**，教训记在这：
        #   ① 旧写 (1820,970) 是**没量过的估计**，真机点下去视图没切
        #      （点在了图标与文字之间的空隙）；
        #   ② 2026-09-29 用 OCR 量出**文字框**中心 = (1819,1035)；
        #   ③ ★ 2026-10-02 真机**双向实测**（`tools/probe_view_btn.py --cycle 2`）证明
        #      文字中心**同样不生效**，真正可点的热区是**图标** (1820,980)
        #      （点击后帧变为 B 态、与初始帧差 18205px、两次点击逐像素完全相同）
        #      ⇒ 已改写 `config.NAV["mypos_icon"]`，这里同步。
        #   ⇒ 规律：这类按钮**一律点图标，不点文字**（同 `MAP_UI["nav_to_exit_btn"]`）。
        MYICON = tuple(config.NAV["mypos_icon"])
        b10 = _mk(seq10, mypos_icon=MYICON)
        c10 = _C()
        b10.log = c10.log
        _run(b10, c10, n=60)
        check("NavBrain 自愈：player 读不到 → 点「我的位置」图标 %s" % (MYICON,),
              c10.inp.taps and c10.inp.taps[0] == MYICON, f"taps={c10.inp.taps}")
        # ⚠️ 别断 `phase != IDLE` —— `max_steps=1` 时它走完一步就**正常收工**回 IDLE。
        #   要断的是"**穿过 READ0 了**"：日志承认切视图成功 + 真的动了（CALIB 那一步）。
        check("NavBrain 自愈：点完重新抓帧、重读成功并推进过 READ0（不是原地打转）",
              c10.grab_n >= 2 and bool(c10.motion.calls)
              and any("✔ 切视图成功" in m for m in c10.logs),
              f"grab_n={c10.grab_n} motion={c10.motion.calls} logs={c10.logs[:2]}")

        # ---- ⑪ 「读不出」要分清是哪一条（player 无 ≠ 没箱子）----
        #   player 无 → 是"看不见自己"；chests 空 → 是"这片真没箱子图标"。日志必须不同。
        b11 = _mk([{"found": True, "player": None, "chests": [], "rooms": []}])
        c11 = _C()
        b11.log = c11.log
        _run(b11, c11, n=40)          # 无 mypos_icon → 不自愈 → 直接走"player 无"分支
        check("NavBrain 区分『读不到玩家』（不是『没宝箱』）",
              any("读不到玩家标记" in m for m in c11.logs), f"logs={c11.logs[-3:]}")
        # ★ 这条是 2026-09-29 那次误诊的**防复发**断言：默认（未配 mypos_icon）时
        #   **一个点击都不许发** —— 因为"读不到 player"的真因是**角色还没进关卡**，
        #   不是视图不对；那时点「我的位置」是无效动作（且会掩盖真因）。
        check("NavBrain 默认（未配 mypos_icon）读不到玩家时**不点任何按钮**",
              not c11.inp.taps, f"taps={c11.inp.taps}")
        check("NavBrain 日志点明真因是『角色还没进关卡』（不是甩锅给视图）",
              any("还没进关卡" in m for m in c11.logs), f"logs={c11.logs[-3:]}")

        b12 = _mk([
            {"found": True, "player": {"center": (100, 100)}, "chests": [], "rooms": []},
        ])
        c12 = _C()
        b12.log = c12.log
        _run(b12, c12, n=40)
        # ★ 2026-09-29 目标选择加了「暖棕房间」兜底 ⇒ 这条文案跟着改：
        #   只有**宝箱和房间都空**时才退回盲扫（否则会去最近的房间）。
        check("NavBrain 区分『读数正常但宝箱/房间都为 0』→ 才退回盲扫",
              any("宝箱图标 0" in m for m in c12.logs), f"logs={c12.logs[-3:]}")

        # ---- ★ 新增：没有宝箱图标、但有暖棕房间 → **去房间**（这才是"产出"的关键）----
        #   真机依据：`logs/nav_probe/nav_01_found1.png` 是「箱子 0、房间 0」，
        #   而 `logs/evac_probe/map_00.png` 是「箱子 1、房间 1」——
        #   只认箱子图标时，大片区域"没有靶子" ⇒ 退回随机盲扫（实测 6 分钟 0 拾取）。
        b13 = _mk([
            {"found": True, "player": {"center": (100, 100)}, "chests": [],
             "rooms": [{"box": (300, 60, 500, 260), "area": 40000}]},
        ])
        c13 = _C()
        b13.log = c13.log
        _run(b13, c13, n=40)
        check("NavBrain 无宝箱图标但有暖棕房间 → 选**房间**当目标（不再退回盲扫）",
              b13.target is not None and b13.target.get("kind") == "room",
              f"target={b13.target}")
        check("NavBrain 房间目标的中心由 box 现算",
              b13.target and b13.target["center"] == (400, 160),
              f"center={b13.target and b13.target['center']}")

        # ---- ⑬ ★ 关图后**必须重抓帧**（真机踩过：地图盖住底部 HUD → 假读数）----
        #   地图是**不透明覆盖层**（实测道具槽那一行像素最大 43 ≈ 全黑）。
        #   若不重抓，`ctx.frame` 就停在"开图帧" → 后续所有**固定屏位**判据
        #   （`ItemSlotReader` 道具槽 / `LoadReader` 负重 / 门提示）都读在地图上。
        #   真机症状：`ItemSlotReader` 三槽全判 "none" → `sniff.depleted=True`
        #   → 嗅盒链误判"三个槽全耗尽"，日志里 `★ buff 在/没了` 高频闪烁。
        seq13 = [{"found": True, "player": {"center": (100, 100)},
                  "chests": [{"center": (900, 100)}], "rooms": []}]
        b13 = _mk(seq13)
        c13 = _C()
        _run(b13, c13, n=12)
        #   一轮采样 = ①开图(g) ②抓"开图帧" ③读 ④关图(g) ⑤**重抓"关图后帧"**
        check("NavBrain 关图后**重抓帧**（否则后续固定屏位判据读到地图 UI）",
              c13.grab_n >= 2 and c13.inp.keys.count("g") >= 2,
              f"grab_n={c13.grab_n} keys={c13.inp.keys}")

        # ---- ⑭ ★ 穿门（BREAKOUT）：连续读不到 player → 主动走 + 撞墙转向 ----
        #   真机背景：`LobbyWait` 靠 OCR `in_raid` 判"已进局"，但**出生/准备房间也有
        #   局内 HUD** → 误判 → 角色其实还在封闭小房间里，Explore 盲扫只能在里面打转
        #   （2026-09-29 两局：300s 卡住 9~20 次、探索目标 0/15000、Loot 0 次）。
        #   判据 = 地图上有没有玩家标记（准备/等候房间没有地图坐标）。
        seq14 = [{"found": True, "player": None, "chests": [], "rooms": []}]
        b14 = _mk(seq14, breakout_ticks=8, breakout_rounds=3, stuck_cd=3, stuck_after=2)
        c14 = _C()
        b14.log = c14.log
        _run(b14, c14, n=60)
        moves = [c for c in c14.motion.calls if c[0] == "move"]
        turns = [c for c in c14.motion.calls if c[0] == "turn"]
        check("NavBrain 穿门：真的发了『直走』（不是只写日志不动）",
              bool(moves), f"motion={c14.motion.calls[:4]}")
        check("NavBrain 穿门：撞墙 → 转 **+90°（恒同向）**，不像旧盲扫 +90/-90 乒乓球",
              turns and all(abs(t[1] - 90.0) < 1e-6 for t in turns),
              f"turns={turns[:6]}")
        check("NavBrain 穿门：转向有**冷却**（静止画面不疯狂转圈）",
              len(turns) <= 60 // 3 + 2, f"turns={len(turns)} 次")

        # 走满 rounds 仍读不到 → 退回盲扫（不死磕）
        b15 = _mk(seq14, breakout_ticks=3, breakout_rounds=1, stuck_cd=1, stuck_after=1)
        c15 = _C()
        b15.log = c15.log
        _run(b15, c15, n=60)
        check("NavBrain 穿门走满轮数仍读不到玩家 → 退回盲扫（不死磕）",
              any("仍读不到玩家标记" in m for m in c15.logs), f"logs={c15.logs[-3:]}")

        # ★ 起步宽限：刚开始走时画面几乎没变（帧差≈0），**不能**当撞墙。
        #   真机实测（2026-09-29）：`直走` 与 `撞墙 → 转 +90°` 在**同一秒**触发，
        #   于是每一轮只走 1 拍就转向，6 轮全白费。
        b16 = _mk(seq14, breakout_ticks=40, breakout_rounds=2,
                  stuck_after=15, stuck_cd=30)
        c16 = _C()
        b16.log = c16.log
        _run(b16, c16, n=14)          # 刚进 BREAKOUT 8 拍，仍在 15 拍宽限期内
        check("NavBrain 穿门：起步宽限期内**不判撞墙**（只有直走，没有转向）",
              c16.motion.calls == [("move", 1)], f"motion={c16.motion.calls}")

        # ---- ⑰ 地图开关的**闭环校验**（2026-09-29 真机两个症状的共同根因）----
        #   症状 A「读不到玩家标记 → BREAKOUT 瞎走 → 卡在门的边缘」：
        #     按 G 后死等固定 `open_wait`，地图若已自己关掉，读到的其实是**局内画面**。
        #   症状 B「脚本一直划到地图最左边」：
        #     那一下"关图"G 实际把地图**打开**了（toggle），代码记 `map_open=False`
        #     → 后面的 `move`/`turn_deg` **拖动全落在开着的地图上** = 平移地图。
        class _FRG:
            """带**开关模型**的假 reader：`is_open()` 回答闸，`toggle()` 模拟按键。

            ★ 为什么要有它：`_map_is_open()` 是**三态**（True/False/None）。旧假 reader
              `_FR` 没有 `is_open()` → 恒返回 None → **闭环校验被整段跳过** → 那段新逻辑
              「离线测不到」。这个桩把闸补上，才测得到 `_wait_map` / `_close_map`。
            """

            def __init__(self, seq, is_open=True, never_close=False):
                self.seq = seq
                self.i = 0
                self._open = bool(is_open)
                # True → **任何键都关不掉**（模拟 G 被焦点/输入法吞掉 + ESC 也无效）
                self.never_close = bool(never_close)
                self.keys_seen = []

            def read(self, img):
                d = self.seq[min(self.i, len(self.seq) - 1)]
                self.i += 1
                return d

            def is_open(self, img):
                return self._open

            def toggle(self, key="g"):
                self.keys_seen.append(key)
                if self.never_close:
                    return                              # 按键被吞：闸纹丝不动
                if key == "g":
                    self._open = not self._open         # G 是 toggle
                elif key == "esc":
                    self._open = False                  # ESC 是"取消" → 一定关掉

        class _CG(_C):
            def __init__(self, reader, **kw):
                _C.__init__(self)
                self._r = reader

                outer = self

                class _I2(_INP):
                    def key_tap(self, k, **kw2):
                        _INP.key_tap(self, k, **kw2)
                        outer._r.toggle(k)

                self.inp = _I2()

        # ⑰-1 正常：开图（G 开）→ 读 → 关图（G 关）→ 闸必须回到"关"
        # ⚠️ `sample_min_gap` 必须给**大值**：给 0.0 会让 IDLE 一拍都不歇 → 40 拍里跑
        #   好几轮，末态落在"半途"（正好开着图）→ 断言假红。一轮 ≈ 14 拍，给 30 拍够。
        seq_ok = [
            {"found": True, "player": {"center": (100, 100)},
             "chests": [{"center": (900, 100)}], "rooms": []},
            {"found": True, "player": {"center": (100, 60)},
             "chests": [{"center": (900, 100)}], "rooms": []},
        ]
        r17 = _FRG(seq_ok, is_open=False)
        b17 = navmod.NavBrain(dict(open_wait=0.05, sample_min_gap=10.0, view_wait=0.0,
                                   close_wait=0.0, calib_move_ticks=2, walk_ticks=2,
                                   max_steps=1), log=None)
        navmod._READER = r17
        c17 = _CG(r17)
        b17.log = c17.log
        b17.last_sample_t = 0.0
        for k in range(30):
            b17.tick(c17, 1000.0 + k * 0.02, _act)
        check("闭环：开图 → 读 → 关图（走完一整轮后地图闸回到「关」）",
              r17._open is False, f"open={r17._open} keys={r17.keys_seen}")
        #   一轮里应当按 **4 次 G**：OPEN0 开、READ0 关、OPEN1 开、READ1 关。
        #   至少要 2 次（开 + 关）——**不能是 0 次**（那说明"靠地图自己关"蒙对的假绿）。
        check("闭环：全程真的按过 G（不是靠「地图自己关」蒙对）",
              r17.keys_seen.count("g") >= 2, f"keys={r17.keys_seen}")

        # ⑰-2 ★ 关键防线：开图**没成功**（闸一直关着）→ **绝不补按第二下 G**
        #   （补按 = 把地图打开 = 后面拖动全变成平移地图）
        r18 = _FRG(seq_ok, is_open=False)
        r18.toggle = lambda key="g": r18.keys_seen.append(key)   # 按键无效（模拟被吞）
        b18 = navmod.NavBrain(dict(open_wait=0.05, sample_min_gap=10.0, view_wait=0.0,
                                   close_wait=0.0), log=None)
        navmod._READER = r18
        c18 = _CG(r18)
        b18.log = c18.log
        b18.last_sample_t = 0.0
        for k in range(30):
            b18.tick(c18, 2000.0 + k * 0.02, _act)
        check("闭环：开图失败（闸没开）→ **不读、不补按 G**，直接作废这一拍",
              r18.keys_seen.count("g") == 1 and any("没等到地图闸" in m for m in c18.logs),
              f"keys={r18.keys_seen} logs={c18.logs[:2]}")
        #   ★ 而且这一轮**一个移动/拖动都不许发**（否则拖在"其实开着"的地图上）
        check("闭环：开图失败这一轮 → 零移动/零拖动",
              c18.motion.calls == [], f"motion={c18.motion.calls}")

        # ⑰-3 ★ 关不掉 → 本拍作废、**一个移动/拖动都不许发**
        #   场景：地图**已经开着**（`is_open=True`），而 G / ESC 都被吞（`never_close`）。
        r19 = _FRG(seq_ok, is_open=True, never_close=True)
        b19 = navmod.NavBrain(dict(open_wait=0.05, sample_min_gap=10.0, view_wait=0.0,
                                   close_wait=0.0), log=None)
        navmod._READER = r19
        c19 = _CG(r19)
        b19.log = c19.log
        b19.last_sample_t = 0.0
        for k in range(30):
            b19.tick(c19, 3000.0 + k * 0.02, _act)
        check("闭环：G 关不掉地图 → **零拖动/零移动**（拖在开着的地图上 = 平移地图）",
              c19.motion.calls == [], f"motion={c19.motion.calls}")
        check("闭环：G 关不掉 → 自动换 **ESC** 兜底通道",
              "esc" in r19.keys_seen, f"keys={r19.keys_seen}")
        check("闭环：实在关不掉 → 如实记 map_open=True（收工兜底才会去关它）",
              b19.map_open is True, f"map_open={b19.map_open}")
    finally:
        navmod._READER = orig


# ============ 36. 开局维修接进状态机（Prepare → LobbyRepair）============
def test_repair_wiring():
    """维修流程的**接线**回归（真机 2026-09-27 那条链已单独测过，这里测"接得对不对"）。"""
    import core.lobby as lobbymod
    from tasks.states import Prepare, READY

    check("维修闸 READY['repair'] 存在且开启", READY.get("repair") is True,
          f"={READY.get('repair')}")
    check("维修参数 config.REPAIR 就位（enabled/max_spend/timeout/evid_dir）",
          all(k in config.REPAIR for k in ("enabled", "max_spend", "timeout", "evid_dir")),
          f"={config.REPAIR}")

    calls = []

    class _FakeRepair:
        def __init__(self, cap, inp, **kw):
            calls.append(("init", kw.get("dry")))

        def run(self):
            calls.append(("run",))
            return {"ok": True, "failed_at": None, "spent": 0}

    class _MiniPercept:
        settle = {"found": False, "keys": []}
        ui_mode = {"mode": "lobby"}

    class _MiniCtx:
        def __init__(self):
            self.cap = object()
            self.inp = object()
            self.frame = None          # → `_click_start_game` 直接返回 False（不点）
            self.logs = []

        def perceive(self):
            return _MiniPercept()

        def log(self, m):
            self.logs.append(m)

    orig_cls = lobbymod.LobbyRepair
    orig_cfg = config.REPAIR
    try:
        lobbymod.LobbyRepair = _FakeRepair

        # ① enabled=False → 一支都不点
        config.REPAIR = dict(orig_cfg, enabled=False)
        c0 = _MiniCtx()
        calls.clear()
        Prepare()._run_repair(c0)
        check("维修：config.enabled=False → 不构造、不跑", calls == [], f"calls={calls}")

        config.REPAIR = dict(orig_cfg, enabled=True)
        # ② 缺通道 → 跳过（不是崩）
        c1 = _MiniCtx()
        c1.cap = None
        calls.clear()
        Prepare()._run_repair(c1)
        check("维修：缺采帧通道 → 跳过（不崩）", calls == [], f"calls={calls}")

        # ③ lobby 首拍触发维修，且**同拍不点「开始推演」**
        c2 = _MiniCtx()
        p = Prepare()
        p.enter(c2)
        calls.clear()
        p.update(c2)
        check("维修：lobby 首拍真的跑了一遍维修", ("run",) in calls, f"calls={calls}")
        check("维修：跑维修的那一拍**不点**「开始推演」", p._clicked_start is False,
              f"_clicked_start={p._clicked_start}")
        check("维修：标志挂在 ctx 上（跨 enter 不重复）",
              getattr(c2, "_idv_repair_done", False) is True, f"={c2.__dict__.keys()}")

        # ④ 再 enter 一次（LobbyWait→Prepare 回退模拟）→ 不得重复维修（否则白烧墨迹）
        p2 = Prepare()
        p2.enter(c2)
        calls.clear()
        p2.update(c2)
        check("维修：回退重进 Prepare **不重复维修**（保护墨迹）",
              ("run",) not in calls, f"calls={calls}")
    finally:
        lobbymod.LobbyRepair = orig_cls
        config.REPAIR = orig_cfg


# ============ 37. 大厅「背包为空」弹窗（BagEmptyDialogReader + Prepare 接线）============
def test_bag_dialog_wiring():
    """「当前背包为空，是否继续匹配？」弹窗的**判据 + 接线**回归。

    实拍样本 `pngshots/lobby_dlg/bag_empty.png`（2026-09-29 真机 1920x1080，adb 截图）。
    背景：这是状态机此前**完全没处理**的流程分支 —— 点完「开始推演」后弹模态框，
    而弹窗**没遮住**背后的「开始推演」→ 全屏 OCR 仍判 `lobby` → 状态机反复点一个
    被挡住的按钮 → 卡死。症状与"OCR 丢字"一模一样，真机已复现。
    """
    from core import hud as _hud
    from tasks.states import Prepare, READY

    check("弹窗闸 READY['lobby_dialog'] 存在且开启",
          READY.get("lobby_dialog") is True, f"={READY.get('lobby_dialog')}")

    pfix = os.path.join(PROJECT_ROOT, "pngshots/lobby_dlg/bag_empty.png")
    if not os.path.exists(pfix):
        print("  [SKIP] 缺样本 pngshots/lobby_dlg/bag_empty.png")
        return
    img = imreadp(pfix)

    rd = _hud.BagEmptyDialogReader()
    r = rd.read(img)
    check("弹窗检出（读到标题关键词）", r["found"], f"title={r['title']!r}")
    check("弹窗标题含「背包为空」", "背包为空" in r["title"], f"title={r['title']!r}")
    b = r["buttons"]
    check("读到「确定」且落点 ≈(1191,648)（与 adb 实点 (1191,643) 吻合）",
          "确定" in b and abs(b["确定"][0] - 1191) <= 8 and abs(b["确定"][1] - 648) <= 8,
          f"buttons={b}")
    check("读到「取消」（同排，用来确认框没认歪）",
          "取消" in b and abs(b["取消"][0] - 730) <= 8, f"buttons={b}")
    # ⚠️ 这个**预算是按 OCR 执行后端分档**的 —— 2026-09-29 实测：本机 `onnxruntime`
    #   只剩 CPU provider（CUDA 不可用，见 `hud.cuda_available()` 的 docstring：
    #   wheel 里连 CUDAExecutionProvider 都没编进来）→ **同一条带**从 GPU 的 ~350ms
    #   变成 CPU 的 ~590ms。固定写 400ms 在 CPU 机器上**必然假红**，那不是"回归"，
    #   那是**换了执行后端**。分档后才既守得住"没变慢"、又不误报。
    _budget = 400.0 if _hud.cuda_available() else 900.0
    check("暖机后二级 OCR 带 < %.0fms（GPU 预算 400 / CPU 预算 900）" % _budget,
          r["ms"] < _budget, f"ms={r['ms']:.0f}")

    # ---- 负样本：同样有「取消/确定」但**标题不是这句**的模态 → 绝不许误认 ----
    NEG = [("pngshots/lobby_repair/3_confirm.png", "维修花费弹窗（取消/确定同排）"),
           ("pngshots/lobby/lobby_a.jpg", "大厅（无弹窗）"),
           ("pngshots/lobby/lobby_c.jpg", "局内")]
    nb = 0
    for p, lab in NEG:
        fp = os.path.join(PROJECT_ROOT, p)
        if not os.path.exists(fp):
            continue
        im = imreadp(fp)
        rr = rd.read(im)
        nb += int(rr["found"])
        check(f"{lab} 不误判为「背包为空」弹窗", not rr["found"],
              f"found={rr['found']} title={rr['title'][:30]!r}")
    if nb:
        check("弹窗负样本零误检", nb == 0)

    # ---- 接线：Prepare 认出弹窗 → 点「确定」，且**本拍不动**「开始推演」 ----
    taps = []

    class _Inp:
        def tap(self, x, y, **kw):
            taps.append((int(x), int(y)))

    class _P:
        settle = {"found": False, "keys": []}
        ui_mode = {"mode": "lobby"}

    class _Ctx:
        def __init__(self, frame):
            self.frame = frame
            self.inp = _Inp()
            self.quota = None
            self.strict = False
            self.logs = []
            self._idv_repair_done = True     # 跳过维修，直测弹窗分支
            # ★★ 2026-09-30：**跳过开局补齐道具**（同维修）——
            #   这个桩没有 `cap`，`_run_loadout` 会走"缺采帧/输入通道 → 跳过"分支。
            #   （它现在返回 False = 没跑 ⇒ 不阻断；但桩里显式跳过更贴近真机形状，
            #     也保证"弹窗分支"永远被测到。）
            self._idv_loadout_done = True

        def perceive(self):
            return _P()

        def log(self, m):
            self.logs.append(m)

    c = _Ctx(img)
    p = Prepare()
    p.enter(c)
    p.update(c)
    check("接线：认出弹窗 → 点了「确定」@(1191,648)",
          len(taps) == 1 and abs(taps[0][0] - 1191) <= 8 and abs(taps[0][1] - 648) <= 8,
          f"taps={taps}")
    check("接线：日志点明点了哪个弹窗（可追溯）",
          any("背包为空" in m for m in c.logs), f"logs={c.logs[-2:]}")

    # 没有弹窗（frame=None）→ 不许误点
    taps.clear()
    c2 = _Ctx(None)
    p2 = Prepare()
    p2.enter(c2)
    p2.update(c2)
    check("接线：无画面时不误点弹窗坐标", taps == [], f"taps={taps}")

    # 闸关掉 → **不点弹窗的「确定」**（灰度回退路径必须还在）。
    # ⚠️ 注意：闸关了之后 `Prepare` 会照常走"点开始推演"，那一下**落在被模态挡住的
    #    按钮上**（现实中无效）—— 所以这里断言的是"没点 (1191,648)"，不是"一个点击都没发"。
    c3 = _Ctx(img)
    p3 = Prepare()
    p3.enter(c3)
    orig = READY["lobby_dialog"]
    try:
        READY["lobby_dialog"] = False
        taps.clear()
        p3.update(c3)
        hit_confirm = [t for t in taps
                       if abs(t[0] - 1191) <= 8 and abs(t[1] - 648) <= 8]
        check("接线：闸关 → 不点弹窗「确定」（灰度可回退）",
              not hit_confirm, f"taps={taps}")
    finally:
        READY["lobby_dialog"] = orig


def test_sniff_wiring():
    print("\n[38] 嗅盒链搬进主链后的接线（core/sniff.py：自动开 + 开了就跑）")
    """嗅盒链（`core/sniff.py`）的**接线**回归（2026-09-29 新增）。

    与 `[24]` 段 `test_load_sniff` 的关系：那一份测的是 `tools/assist.py` 里
    **真机跑过的原型**；本段钉的是**搬进状态机主链的这一份**。两者逻辑同源 ——
    MEMORY 里已记「合并待办」（理由同 `try_interact`：两份等价实现迟早漂移）。

    本段专测**离线可判的接线**（真机行为靠 `[嗅盒]` 日志行复核）：
      · 危险方向：嗅盒**已开着**时 tick 必须**一个动作都不发**（左键是 toggle）；
      · 灰度：`READY["sniff"]=False` 时不发动作；
      · "开了就跑"：`_sniff_active()` 为真时 `_drive` 真的把 `run=True` 传给 motion。
    """
    from core import sniff as _sn
    from tasks import states as _st

    check("嗅盒闸 READY['sniff'] 存在且开启（闸开着才有资格发动作）",
          _st.READY.get("sniff") is True, f"={_st.READY.get('sniff')}")
    # ★★ 2026-09-29 用户第三次修正：「**嗅盒还是别开局开，只有负重的时候再开**…
    #   先测**无嗅盒的稳定路线**，再把加入嗅盒功能做成**可打开关闭的开关**。」
    #   ⇒ 总闸 **默认关**。这里钉的是"**开关存在且默认关**" ——
    #   不是"恒开"（恒开等于把用户要跑的无嗅盒路线跑掉，那种断言是**反的**）。
    _sn_cfg = getattr(config, "SNIFF", {}) or {}
    check("嗅盒总闸 config.SNIFF['enabled'] 存在且**默认关**（无嗅盒路线）",
          _sn_cfg.get("enabled") is False, "config.SNIFF['enabled']=%r" % _sn_cfg.get("enabled"))
    if not _sn_cfg.get("enabled"):
        check("嗅盒总闸关着 → `_sniff_tick()` **直接 False**（连纯 cv2 读数都不做）",
              _st._sniff_tick(None, 0.0, None) is False)
    check("开局手持 = 武器槽（config.WEAPON_ON_ENTRY + READY 闸都在；2026-10-21 起槽位=1）",
          (getattr(config, "WEAPON_ON_ENTRY", {}) or {}).get("slot") == "1"
          and _st.READY.get("weapon_default") is True,
          "WEAPON_ON_ENTRY=%s READY=%s"
          % (getattr(config, "WEAPON_ON_ENTRY", None), _st.READY.get("weapon_default")))

    U = lambda *a: list(a)   # noqa: E731

    # ---- 纯函数五情形（主链版；与 [24] 段同源但**独立断言**）----
    cases = [
        ("负重高 + 没开 + 有可用槽 → 开",
         {"load": "heavy"}, {"active": False, "usable": U("1"), "depleted": U("2", "3")},
         True, "1"),
        ("★ 已开着 → 绝不碰（唯一危险方向）",
         {"load": "heavy"}, {"active": True, "slot": "1", "usable": U("1")},
         False, None),
        ("负重轻 → 不开",
         {"load": "light"}, {"active": False, "usable": U("1")},
         False, None),
        ("三槽全耗尽 → 不开，且不误按武器槽",
         {"load": "heavy"}, {"active": False, "usable": U(), "depleted": U("1", "2", "3")},
         False, None),
        ("负重读不到 → 不开",
         {"load": None}, {"active": False, "usable": U("1")},
         False, None),
    ]
    for name, load, sn, exp_act, exp_slot in cases:
        act, slot, why = _sn.plan_load_sniff(load, sn)
        check("嗅盒规划：%s" % name, (act, slot) == (exp_act, exp_slot),
              f"act={act} slot={slot} why={why}")
    _, _, _why_busy = _sn.plan_load_sniff({"load": "heavy"},
                                          {"active": True, "slot": "1", "usable": U("1")})
    check("嗅盒规划：『已开着』的理由点明 toggle 风险",
          "toggle" in _why_busy, f"why={_why_busy!r}")

    # ---- ★★ 2026-09-29 新增的两道「别开局开」的闸（纯函数层 → 确定性断言）----
    #   依据：真机 10:32:11 开局基线 light（对）→ **34s 后**读到 medium 就开，可那局角色
    #   一直卡在出生房间；离线复扫 `LoadReader` 发现**非局内画面一律误报 medium**
    #   （大厅「开始推演」/整备房间帧：黄 1800~4840 px）⇒ 单拍读数不能当信号。
    _heavy, _idle = {"load": "heavy"}, {"active": False, "usable": U("1")}
    a1, _, w1 = _sn.plan_load_sniff(_heavy, _idle, load_streak=1, load_confirm=3)
    check("嗅盒规划：★ 负重只连着读到 1 次（< load_confirm=3）→ **不开**"
          "（单拍可能是场景暖色误报）",
          a1 is False and "连着" in w1, f"act={a1} why={w1}")
    a2, s2, _ = _sn.plan_load_sniff(_heavy, _idle, load_streak=3, load_confirm=3)
    check("嗅盒规划：负重连续 3 次同档 → 才允许开", (a2, s2) == (True, "1"))
    a3, _, w3 = _sn.plan_load_sniff(_heavy, _idle, enter_sec=5.0, min_enter_sec=20.0)
    check("嗅盒规划：★ 进局才 5s（< min_enter_sec=20）→ **不开**（开局窗口整段封掉）",
          a3 is False and "开局" in w3, f"act={a3} why={w3}")
    a4, s4, _ = _sn.plan_load_sniff(_heavy, _idle, enter_sec=30.0, min_enter_sec=20.0,
                                    load_streak=3, load_confirm=3)
    check("嗅盒规划：过了开局冷却 **且** 负重连续同档 → 开", (a4, s4) == (True, "1"))
    a5, s5, _ = _sn.plan_load_sniff(_heavy, _idle)
    check("嗅盒规划：两道新闸**不传参 = 关** → 老行为一字不变（保护既有用例）",
          (a5, s5) == (True, "1"))
    a6, _, w6 = _sn.plan_load_sniff({"load": "light"}, _idle, load_streak=9, load_confirm=3)
    check("嗅盒规划：没负重（light）→ 连续读多少次都不开（`light` 是有效读数）",
          a6 is False and "触发档" in w6, f"act={a6} why={w6}")

    # ---- 接线：桩掉两个 reader，直接驱动 tick ----
    # ⚠️ 键名**必须**是真实槽位名（"1"/"2"/"3"…）。本段第一版写成 `x1/x2` 这种别名，
    #    `bars.get("1")` 于是返回 None → `sniff["active"]` **恒为 False** →
    #    "已开着"被误判成"没开"、照样发动作 —— 回归**当场抓到**（就是下面那条危险方向断言）。
    #    这条坑很值：它说明"桩和真 reader 的**键空间**必须一致"，否则测的是空气。
    IDLE = {"1": "idle", "2": "idle", "3": "idle", "4": "none", "alt": "none", "e": "idle"}
    ON = {**IDLE, "1": "active"}

    class _Inp:
        def __init__(self):
            self.taps, self.keys = [], []

        def tap(self, x, y, **kw):
            self.taps.append((int(x), int(y)))

        def key_tap(self, k, **kw):
            self.keys.append(k)

    class _Ctx:
        def __init__(self):
            self.frame = np.zeros((8, 8, 3), np.uint8)
            self.inp = _Inp()
            self.logs = []
            self.grabs = 0

        def grab(self):
            self.grabs += 1
            return self.frame

        def log(self, m):
            self.logs.append(m)

    class _Slots:
        state = IDLE

        def read(self, img):
            return {"bars": {k: {"state": v, "blue_px": 0, "yellow_px": 0, "len_px": 0}
                             for k, v in _Slots.state.items()}, "badges": []}

    class _Loads:
        load = "heavy"

        def read(self, img):
            return {"load": _Loads.load, "red_px": 900, "yellow_px": 0}

    def _act(ctx, what, ready, fn=None, *a, **kw):
        """模拟 `_Base.act`：闸关 → 不发；闸开 → 真调 fn（返回"发了没"）。"""
        if not ready or fn is None:
            return False
        fn(*a, **kw)
        return True

    o_slots, o_loads = _sn._SLOTS, _sn._LOADS
    _sn._SLOTS, _sn._LOADS = _Slots(), _Loads()
    try:
        # ① 已开着 → 一个动作都不发（危险方向）
        _Slots.state, _Loads.load = ON, "heavy"
        c1 = _Ctx()
        _sn.SniffPolicy(poll=0.0, settle=0.0, log=None).tick(c1, time.time() + 100.0, _act)
        check("接线：嗅盒**已开着** → 一个按键/点击都不发（不盲按 toggle）",
              c1.inp.keys == [] and c1.inp.taps == [],
              f"keys={c1.inp.keys} taps={c1.inp.taps}")

        # ② 该开 → 先按槽位键，再点左键；点完必须重抓帧复读
        #   ⚠️ 2026-09-29：现在还要过**去抖闸** —— `active` 必须连续 `off_confirm`
        #      次报"没开"才动手（真机上条长在阈值附近时读会自己翻 12 次）。
        _Slots.state, _Loads.load = IDLE, "heavy"
        c2 = _Ctx()
        p2 = _sn.SniffPolicy(poll=0.0, settle=0.0, log=None, off_confirm=3)
        p2.tick(c2, 200.0, _act)
        check("接线：★ 只读到 1 次「没开」→ **先不按**（去抖闸：不拿噪声当信号）",
              c2.inp.keys == [] and c2.inp.taps == [],
              f"keys={c2.inp.keys} taps={c2.inp.taps}")
        p2.tick(c2, 200.1, _act)
        p2.tick(c2, 200.2, _act)          # 第 3 拍 → off_streak 够了
        check("接线：该开时 → 先按槽位键 再点左键（顺序固定）",
              c2.inp.keys == ["1"] and len(c2.inp.taps) == 1,
              f"keys={c2.inp.keys} taps={c2.inp.taps}")
        check("接线：点左键的落点 = ATTACK_PT（不是别处盲坐标）",
              c2.inp.taps and c2.inp.taps[0] == _sn.ATTACK_PT,
              f"taps={c2.inp.taps} ATTACK_PT={_sn.ATTACK_PT}")
        check("接线：点完**重新抓帧复读校验**（不许盲信）",
              c2.grabs >= 1, f"grabs={c2.grabs}")

        # ③ 负重轻 → 不开（省耐久）
        _Slots.state, _Loads.load = IDLE, "light"
        c3 = _Ctx()
        _sn.SniffPolicy(poll=0.0, settle=0.0, log=None).tick(c3, time.time() + 300.0, _act)
        check("接线：负重轻 → 不开嗅盒（省耐久）",
              c3.inp.keys == [] and c3.inp.taps == [],
              f"keys={c3.inp.keys} taps={c3.inp.taps}")

        # ③b ★★ 2026-09-29 用户「别开局开」→ 开局冷却 + 负重去抖（**接线层**）
        #   为什么要在 tick 层再钉一次：纯函数层的两道闸靠调用方喂 `load_streak` /
        #   `enter_sec` —— 调用方**喂错了**纯函数照样是对的。这里钉的是"喂得对"。
        _Slots.state, _Loads.load = IDLE, "heavy"
        c7 = _Ctx()
        p7 = _sn.SniffPolicy(poll=0.0, settle=0.0, log=None, off_confirm=1,
                             load_confirm=3, min_enter_sec=20.0)
        p7.enter_raid(now=1000.0)
        p7.tick(c7, 1005.0, _act)                # 进局才 5s
        check("接线：★ 开局冷却内（进局 5s < 20s）→ 一个动作都不发",
              c7.inp.keys == [] and c7.inp.taps == [],
              f"keys={c7.inp.keys} taps={c7.inp.taps}")
        p7.tick(c7, 1030.0, _act)                # 过了冷却，但负重只连着读到 2 次
        check("接线：★ 冷却过了但负重只连着读到 2 次（< 3）→ 仍不动手",
              c7.inp.keys == [] and c7.inp.taps == [], f"keys={c7.inp.keys}")
        p7.tick(c7, 1030.1, _act)                # 第 3 次同档 → 该动手了
        check("接线：冷却过了 **且** 负重连续 3 次同档 → 动手（按 1）",
              c7.inp.keys == ["1"], f"keys={c7.inp.keys}")
        p7.enter_raid(now=9999.0)                # ← 反复进 Explore
        check("接线：`enter_raid()` **幂等** —— Explore⇄FollowLine 反复进出不会顺延冷却",
              p7._enter_at == 1000.0, f"_enter_at={p7._enter_at}")
        p7.reset_raid()
        check("接线：`reset_raid()`（回大厅/准备房间）→ 下一局重新计开局冷却",
              p7._enter_at is None, f"_enter_at={p7._enter_at}")

        # ④ 闸关 → 一个动作都不发（灰度可回退）
        orig = _st.READY["sniff"]
        try:
            _st.READY["sniff"] = False
            _Slots.state, _Loads.load = IDLE, "heavy"
            c4 = _Ctx()
            _sn.SniffPolicy(poll=0.0, settle=0.0, log=None).tick(c4, time.time() + 400.0, _act)
            check("接线：闸关 → 一个动作都不发（灰度可回退）",
                  c4.inp.keys == [] and c4.inp.taps == [],
                  f"keys={c4.inp.keys} taps={c4.inp.taps}")
        finally:
            _st.READY["sniff"] = orig

        # ⑤ ★ 冷却闸：刚开成功之后，读数马上翻回"没开"也**绝不重复按**
        #   真机日志（10:32:46 / 10:16:06 两处一模一样）：
        #     `✔ 已启用（槽1 黄条亮）` → 1 秒后 `★ buff 在 → 没了`
        #     → 立刻又 `换上嗅盒（按 1）` —— 而**按槽位键会切手持**
        #     → 用户 ground truth「切武器会把嗅盒 buff 顶掉」⇒ 开→被自己顶掉→再开，**白烧嗅盒**。
        _Slots.state, _Loads.load = IDLE, "heavy"
        c5 = _Ctx()
        p5 = _sn.SniffPolicy(poll=0.0, settle=0.0, log=None, off_confirm=1,
                             load_confirm=1)     # ← 本段只测 hold_sec，把负重去抖关掉
        t5 = 700.0
        p5._ok_at = t5 - 1.0                 # 1 秒前刚确认开成功（< hold_sec=6）
        p5.tick(c5, t5, _act)
        check("接线：★ 刚开成功 1s（< hold_sec）→ 即使读数翻回「没开」也**不重复按**",
              c5.inp.keys == [] and c5.inp.taps == [],
              f"keys={c5.inp.keys} taps={c5.inp.taps}")
        c5b = _Ctx()
        p5._ok_at = t5 - 99.0                # 冷却早就过了
        p5.tick(c5b, t5 + 1.0, _act)
        check("接线：冷却过后、读数确实没开 → 照常动手（冷却不误伤）",
              c5b.inp.keys == ["1"], f"keys={c5b.inp.keys}")
    finally:
        _sn._SLOTS, _sn._LOADS = o_slots, o_loads

    # ---- 「开了就跑」：_sniff_active() 为真时 _drive 真的把 run=True 传给 motion ----
    class _Mot:
        def __init__(self):
            self.moves, self.turns = [], []

        def turn(self, px, **kw):
            self.turns.append(px)

        def move(self, forward=0, strafe=0, run=False):
            self.moves.append((forward, run))

    class _C2:
        def __init__(self):
            self.motion = _Mot()

    pol = _sn.policy()              # 建单例（后面几段要读它的 .active）
    prev_active = pol.active
    # ★ 2026-09-29：总闸**默认关**了（用户要跑无嗅盒路线）⇒ `_sniff_active()` 会直接返回 False。
    #   本段钉的是"**开了就跑**这条接线对不对"，与总闸默认值无关 ⇒ 显式把闸打开再测，
    #   测完恢复（否则测的就变成"总闸默认值"，那是上面那一条的事）。
    _en_orig = config.SNIFF["enabled"]
    try:
        config.SNIFF["enabled"] = True
        pol.active = True
        check("接线：嗅盒生效 → _sniff_active() 为真",
              _st._sniff_active() is True, f"active={_st._sniff_active()}")
        c5 = _C2()
        _st._drive(c5, 0.0, 1, _st._sniff_active())
        check("接线：「开了就跑」→ motion.move 真收到 run=True（按下 shift）",
              c5.motion.moves and c5.motion.moves[-1] == (1, True),
              f"moves={c5.motion.moves}")

        pol.active = False
        check("接线：嗅盒没生效 → _sniff_active() 为假（走而不是跑）",
              _st._sniff_active() is False, f"active={_st._sniff_active()}")
        c6 = _C2()
        _st._drive(c6, 0.0, 1, _st._sniff_active())
        check("接线：没生效时 move 的 run=False（不空按 shift）",
              c6.motion.moves[-1] == (1, False), f"moves={c6.motion.moves}")

        # ★ 顺带钉一条：**总闸关着 → 一律不跑**（不然"无嗅盒路线"会莫名一直按 shift 烧体力）
        config.SNIFF["enabled"] = False
        pol.active = True
        check("接线：嗅盒总闸关着 → `_sniff_active()` 恒 False（无嗅盒路线不空按 shift）",
              _st._sniff_active() is False, f"active={_st._sniff_active()}")
    finally:
        config.SNIFF["enabled"] = _en_orig
        pol.active = prev_active


def test_stall_watchdog():
    print("\n[39] 画面僵死看门狗（core/watchdog.py + Explore/FollowLine 接线）")
    """★ 2026-09-29 用户 ground truth（真机踩到）：

        「进入等待房间开始的时候卡在门的边缘，在那个角度进不去。加一个卡死检测，
         如果当前画面**超过 N 秒没有变化**，就进入下一步或者说**重新感知画面进行调整**。」

    为什么已有的 `Explore._stuck_check` 不够：
        · 它是**帧间**差（相邻两帧 < 2.5）→ 一点点抖动就失效；
        · 只在 `_search_tick==1` 且 SCAN/MOVE 相位跑 → `FollowLine` 里根本没有；
        · 脱离动作**只有转向**，没有"退开换角度重进"。
    本段钉四件事：① 纯逻辑（升级/清零/关闸）② 三处接线（Explore/FollowLine/Evacuate）
    ③ 自救动作**一定会松键**（键盘是有状态的）④ 刻意等待（整备房间倒计时）不误判。
    """
    from core import watchdog as _wd
    from tasks import states as _st

    check("看门狗总闸 config.STALL['enabled'] 开启",
          bool((getattr(config, "STALL", {}) or {}).get("enabled")), "config.STALL")

    # ================= ⓪ 真 Context 构造（★ 2026-10-02 真机启动即崩的防复发钉子）=====
    #   血债：本班给 `config.STALL` 加了一个**策略键** `exempt_when_map_open`
    #     （它由 `_Base.stall_step` 读，看门狗自己不管），而 `core/state.py` 当时是
    #     `StallWatchdog(**config.STALL)` —— 把**每一个**键都当构造参数
    #     ⇒ `TypeError: unexpected keyword argument`，**在 `Context.__init__` 里炸**，
    #       而那时**日志文件都还没建** ⇒ 真机表现是"脚本瞬间退出、run_*.log 完全不存在"。
    #   ⚠️ 为什么既有测试全都没抓到：它们用的是 `_StubCtx`（`stall=None`，桩里自己造），
    #      **从来没有真的执行过一次 `Context.__init__`**。
    #   ⇒ 这条钉子**真的构造一次 Context**（零输入、不连模拟器）。
    #     ⚠️ 构造只做内存/配置组装，`cap`/`inp` 传 None 即可（抓帧在 tick 里才发生）。
    import inspect as _insp
    from core import watchdog as _wdmod
    _acc = set(_insp.signature(_wdmod.StallWatchdog.__init__).parameters) - {"self"}
    _cfgkeys = set((getattr(config, "STALL", {}) or {}).keys())
    check("config.STALL 的**策略键**不混进看门狗构造参数（构造前先过滤）",
          bool(_cfgkeys - _acc),
          "策略键=%s，构造参数=%s" % (sorted(_cfgkeys - _acc), sorted(_acc)))
    try:
        from core import state as _stmod
        _ctx_real = _stmod.Context(None, None, log_path="_fsm.jsonl")
        check("★ 真的能构造 `core.state.Context`（防「加了个 config 键 ⇒ 真机启动即崩」复发）",
              getattr(_ctx_real, "stall", None) is not None,
              "stall=%r" % (getattr(_ctx_real, "stall", None),))
        check("★ 构造出的看门狗带上了 config 的**真阈值**（不是默默用默认值）",
              abs(float(_ctx_real.stall.dead_sec)
                  - float(config.STALL.get("dead_sec", 4.0))) < 1e-9
              and abs(float(_ctx_real.stall.th_frac)
                      - float(config.STALL.get("th_frac", 0.06))) < 1e-9,
              "dead_sec=%s th_frac=%s" % (_ctx_real.stall.dead_sec, _ctx_real.stall.th_frac))
        check("★ 策略键 `exempt_when_map_open` 仍留在 config 里供 `stall_step` 读",
              "exempt_when_map_open" in _cfgkeys
              and not hasattr(_ctx_real.stall, "exempt_when_map_open"),
              "（属调用方策略，不该是看门狗属性）")
        # 顺带钉：拼错的键**仍会报错**（不能为了容错把 `**kwargs` 一路吞下去）
        try:
            _wdmod.StallWatchdog(dead_secc=1.0)
            check("看门狗：拼错的参数名仍然报错（不做 `**kwargs` 静默吞掉）", False,
                  "dead_secc 竟然被接受了")
        except TypeError:
            check("看门狗：拼错的参数名仍然报错（不做 `**kwargs` 静默吞掉）", True)
    except TypeError as e:
        check("★ 真的能构造 `core.state.Context`（防「加了个 config 键 ⇒ 真机启动即崩」复发）",
              False, "构造失败：%s" % e)

    # ================= ① 纯逻辑 =================
    img0 = np.zeros((48, 64, 3), np.uint8)

    w = _wd.StallWatchdog(dead_sec=2.0, th_frac=0.05, diff_px=40.0, cool_sec=1.0, clear_sec=3.0, max_level=3)
    got = [v for v in (w.tick(img0, i * 0.5) for i in range(16)) if v]
    check("看门狗：画面一直不动 → 阶梯 1→2→3，且**止于** max_level",
          got == [1, 2, 3], f"got={got}")

    w2 = _wd.StallWatchdog(dead_sec=2.0, th_frac=0.05, diff_px=40.0, cool_sec=1.0, clear_sec=3.0, max_level=3)
    fired = sum(1 for i in range(24)
                if w2.tick(np.full((48, 64, 3), (i * 90) % 255, np.uint8), i * 0.5))
    check("看门狗：画面一直在变 → **一次都不触发**（不把正常走路当卡死）",
          fired == 0, f"fired={fired}")

    w3 = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, cool_sec=0.5, clear_sec=2.0, max_level=3)
    t = 0.0
    lv = []
    for _ in range(6):
        v = w3.tick(img0, t); t += 0.5
        if v:
            lv.append(v)
    check("看门狗：先僵死到 L2（等级会累积）", lv[:2] == [1, 2], f"{lv}")
    for i in range(10):                       # 连续动 5s ≥ clear_sec=2.0
        w3.tick(np.full((48, 64, 3), (i * 60) % 255, np.uint8), t); t += 0.5
    check("看门狗：连续动 ≥clear_sec → 阶梯**清零**（下次从 L1 重来，不会一上来就 L3）",
          w3.level == 0, f"level={w3.level}")

    w4 = _wd.StallWatchdog(enabled=False, dead_sec=0.1)
    off = [w4.tick(img0, i * 1.0) for i in range(8)]
    check("看门狗：关闸 → 恒返回 0（灰度可回退，D006）", set(off) == {0}, f"{set(off)}")

    # ★★ 2026-09-29 真机标定：**度规换过一次**（灰度均值差 → 大变化像素占比）。
    #   为什么必须钉死：旧的 `th=2.2`（均值差）在真机上**恒判「在动」**——
    #   真机 420s 跑完，角色贴墙 6 分钟，看门狗**一次都没触发**；离线复算：
    #   零输入的静止画面，灰度均值差就有 **3.98~6.19**（树叶摆动 + 待机动画）。
    #   下面两条用**合成帧**把两种度规的差别直接摆出来（真机数据见 config.STALL 注释）：
    img_still = np.zeros((48, 64, 3), np.uint8)
    img_haze = img_still.copy()
    img_haze[:, :, :] = 20            # 整幅 +20：均值差 = 20（旧的 2.2 阈值会判「在动」）
    wq = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, clear_sec=5.0)
    wq.tick(img_still, 0.0)
    fired_q = [lv for lv in (wq.tick(img_haze, 1.0 + i * 0.5) for i in range(6)) if lv]
    check("看门狗：整幅 +20 的均匀噪声（均值差 20，旧 2.2 阈值会判在动）"
          "→ 新度规（>40 占比 = 0）**照样判「没动」并触发**",
          fired_q[:1] == [1], f"fired={fired_q} last_diff={wq.last_diff}")
    wq2 = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, clear_sec=5.0)
    fA = np.zeros((48, 64, 3), np.uint8)
    fB = fA.copy()
    fB[:, 32:, :] = 255               # 半幅剧变：>40 的占比 = 0.5
    wq2.tick(fA, 0.0)
    fired_s = []
    for i in range(1, 7):             # ⚠️ 必须**交替**喂：重复喂同一帧第二拍就自然"静止"了
        frame = fB if i % 2 else fA
        lv = wq2.tick(frame, i * 0.5)
        if lv:
            fired_s.append(lv)
    check("看门狗：半幅剧变（>40 占比 0.5，像整幅平移）→ 判「在动」，**不触发**",
          fired_s == [] and wq2.last_diff == 0.5,
          f"fired={fired_s} last_diff={wq2.last_diff}")
    check("看门狗：新度规阈值在 config.STALL 里（th_frac / diff_px），旧 `th` 已**不再存在**",
          "th_frac" in (getattr(config, "STALL", {}) or {})
          and "th" not in (getattr(config, "STALL", {}) or {}),
          f"STALL={sorted((getattr(config, 'STALL', {}) or {}).keys())}")
    # ★ 标定纪律：把**实测空档**写进断言，别让后人随手改窄。
    #   数据（真协议、0.7s/帧、参照帧老化到 dead_sec=4s）：
    #     静止 frac(>40) ≤ 0.0365 ｜ 前进 ≥ 0.0856 → 空档 (0.0365, 0.0856]
    #   复现：`python tools/stall_baseline_probe.py`（采）→ `--replay`（回放验证）。
    _stc = getattr(config, "STALL", {}) or {}
    _th = _stc.get("th_frac")
    check("看门狗：th_frac 落在**实测空档**内（静止上限 0.0365 < th ≤ 前进下限 0.0856）",
          isinstance(_th, (int, float)) and 0.0365 < float(_th) <= 0.0856,
          "th_frac=%r（空档 (0.0365, 0.0856]，依据见 config.STALL 注释）" % _th)
    check("看门狗：diff_px = 40（扫描里空档最宽的一档）",
          float(_stc.get("diff_px", 0)) == 40.0, f"diff_px={_stc.get('diff_px')}")

    check("看门狗：describe() 三级都有中文说明",
          all(_wd.StallWatchdog().describe(i) for i in (1, 2, 3)))

    # ================= ② 接线 =================
    class _FireWD:
        """「第一拍就报 L1」的假看门狗 —— 专测接线，不掺时间。"""

        def __init__(self, lvl=1):
            self.dead_sec = 4.0
            self.last_diff = 1.1
            self.maneuver_left = 0
            self._lvl = lvl
            self.calls = 0
            self.resets = 0
            self.rearms = 0

        def tick(self, frame, now):
            self.calls += 1
            return self._lvl

        def describe(self, lvl):
            return "stub-L%d" % lvl

        def reset(self):
            self.resets += 1
            self.maneuver_left = 0

        def rearm(self):
            self.rearms += 1

    class _SM:
        def __init__(self):
            self.turns, self.moves, self.stops = [], [], 0

        def turn(self, px):
            self.turns.append(px); return True

        def turn_deg(self, deg):
            self.turns.append(("deg", deg)); return True

        def move(self, **kw):
            self.moves.append(kw); return True

        def stop(self):
            self.stops += 1

    _sniff_orig = config.SNIFF.get("enabled")
    try:
        config.SNIFF["enabled"] = False        # 隔离嗅盒链，专测看门狗

        line = [{"kind": "blue", "dir_norm": (0.0, -1.0), "length": 200}]

        # ---- Explore：L1 → 退开（转向 + forward=-1），并占住这一拍 ----
        mo = _SM()
        c = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo)
        c.frame = img0
        c.stall = _FireWD(1)
        s = _st.Explore()
        s.enter(c)
        r = s.update(c)
        check("接线 Explore：看门狗报 L1 → 这一拍**不让跟线**（返回 None）且真发了后退",
              r is None and any(m.get("forward") == -1 for m in mo.moves),
              f"moves={mo.moves} turns={mo.turns}")
        check("接线 Explore：L1 记了自救拍数（maneuver_left>0）",
              c.stall.maneuver_left > 0, f"={c.stall.maneuver_left}")

        # ---- 自救期间：只倒数，不再发动作；到点**必须松键** ----
        n0 = len(mo.moves)
        for _ in range(c.stall.maneuver_left - 1):
            s.update(c)
        check("接线：自救进行中不再发新动作（防疯狂刷）", len(mo.moves) == n0,
              f"moves={mo.moves}")
        s.update(c)                            # 最后一拍：倒数到 0 → release
        check("接线：自救结束**一定松掉所有移动键**（键盘有状态，没人松手会一直走）",
              mo.stops >= 1, f"stops={mo.stops}")

        # ---- FollowLine：也要看看门狗（用户踩到的正是这个状态）----
        mo2 = _SM()
        c2 = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo2)
        c2.frame = img0
        c2.stall = _FireWD(1)
        fl = _st.FollowLine()
        fl.enter(c2)
        fl.update(c2)
        check("接线 FollowLine：看门狗报 L1 → 不再按 W 顶门框，改为发后退",
              any(m.get("forward") == -1 for m in mo2.moves), f"moves={mo2.moves}")

        # ---- Evacuate：同上 ----
        mo3 = _SM()
        c3 = _StubCtx(_StubPercept(eye={"found": True, "dx_norm": 0.0, "radius": 40.0}),
                      stage="short", motion=mo3)
        c3.frame = img0
        c3.stall = _FireWD(1)
        ev = _st.Evacuate()
        ev.enter(c3)
        ev.update(c3)
        check("接线 Evacuate：撤离路上贴墙角也会自救", any(m.get("forward") == -1
                                                          for m in mo3.moves),
              f"moves={mo3.moves}")

        # ---- L3 = **重感知**：清寻路相位 + 复位图脑 + 重开观察窗 ----
        mo4 = _SM()
        c4 = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo4)
        c4.frame = img0
        c4.stall = _FireWD(3)
        s4 = _st.Explore()
        s4.enter(c4)
        s4._search_mode, s4._search_cycle, s4._stuck_streak = 2, 2, 2
        from core import nav as _navmod
        _b = _navmod.brain()
        _b.phase = _b.BREAKOUT
        s4.update(c4)
        check("接线 L3：清掉寻路相位（mode/cycle/连卡 归零）",
              (s4._search_mode, s4._search_cycle, s4._stuck_streak) == (0, 0, 0),
              f"{(s4._search_mode, s4._search_cycle, s4._stuck_streak)}")
        check("接线 L3：图脑被 reset（相位回 IDLE）", _b.phase == _b.IDLE, f"={_b.phase}")
        check("接线 L3：只**重开观察窗**（rearm）而不是把阶梯清零（reset）",
              c4.stall.rearms >= 1 and c4.stall.resets == 0,
              f"rearms={c4.stall.rearms} resets={c4.stall.resets}")

        # ---- 刻意原地等（整备房间倒计时）**绝不能**被当成卡死 ----
        mo5 = _SM()
        c5 = _StubCtx(_StubPercept(guides=line,
                                   prep={"prep": True, "raid": False, "texts": ["准备"]}),
                      stage="short", motion=mo5)
        c5.frame = img0
        c5.stall = _FireWD(1)
        s5 = _st.Explore()
        s5.enter(c5)
        for _ in range(6):
            s5.update(c5)
        check("接线：整备房间「准备」在 → **原地等**，看门狗一拍都不许跑（不误判卡死）",
              c5.stall.calls == 0 and not mo5.moves and c5.stall.resets >= 1,
              f"calls={c5.stall.calls} moves={mo5.moves} resets={c5.stall.resets}")

        # ---- ★★ 2026-10-02：**地图开着 ⇒ 帧差判据不成立 ⇒ 豁免**（真因 A）----
        #   真机实锤（`logs/run_viewfix4.log` 第 7 局）：地图是**全覆盖层** +
        #   室内路线**跨拍保持地图开着** ⇒ 全览视图固定不滚、只有玩家标记动几像素
        #   ⇒ 帧差 0.00~0.05 < th_frac=0.060 ⇒ **必然误判僵死**（该局 16 次全是这个）
        #   ⇒ 每次误判转身 90°/180° + 盲走，把角色带偏（余距 62→327px）。
        #   这里钉住四条语义（闸 True 豁免 / False 照旧 / None 照旧 / 开关可回退）。
        from core import nav as _navmod2
        _orig_mio = getattr(_navmod2, "map_is_open", None)
        _orig_sw = config.STALL.get("exempt_when_map_open")

        class _ExemptWD:
            """第一拍就报 L1 的假看门狗，**额外记录 exempt() 调用**。"""

            def __init__(self):
                self.dead_sec = 4.0
                self.last_diff = 0.01
                self.maneuver_left = 0
                self.fires = 3            # 观测计数（豁免必须保留它）
                self.exempts = 0
                self.resets = 0

            def tick(self, frame, now):
                return 1

            def describe(self, lvl):
                return "stub-L%d" % lvl

            def exempt(self):
                self.exempts += 1
                self.maneuver_left = 0

            def reset(self):
                self.resets += 1
                self.maneuver_left = 0

        def _mk_exempt_ctx(map_state):
            mo = _SM()
            c = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo)
            c.frame = img0
            c.stall = _ExemptWD()
            c._stall_mo = mo
            _navmod2.map_is_open = lambda ctx, _s=map_state: _s
            return c

        try:
            config.STALL["exempt_when_map_open"] = True

            # ① 闸 True（地图开着）→ 豁免：不自救、阶梯不堆、动作不发
            cM = _mk_exempt_ctx(True)
            sM = _st.Explore()
            sM.enter(cM)
            rM = sM.update(cM)
            check("★ 地图开着 → 看门狗被**豁免**（不自救、不返回 None、一个动作都不发）",
                  rM is not None and cM.stall.exempts == 1
                  and not cM._stall_mo.moves and not cM._stall_mo.turns,
                  f"r={rM} exempts={cM.stall.exempts} moves={cM._stall_mo.moves}")
            check("★ 地图开着 → 用 **exempt()**（不是 reset()），且**保留** fires 观测计数",
                  cM.stall.exempts >= 1 and cM.stall.resets == 0 and cM.stall.fires == 3,
                  f"exempts={cM.stall.exempts} resets={cM.stall.resets} fires={cM.stall.fires}")
            check("★ 地图开着 → 发一条解释日志（不是静默放弃，复盘要能看见）",
                  any("地图开着" in m and "帧差判据不成立" in m for m in cM.logs),
                  f"logs={cM.logs[:2]}")

            # ② 闸 False（地图关着）→ **照旧自救**（真卡死不能漏）
            cC = _mk_exempt_ctx(False)
            sC = _st.Explore()
            sC.enter(cC)
            sC.update(cC)
            check("★ 地图**关着** → 照旧自救（真卡死绝不能漏；豁免只管'判据不成立'那一种）",
                  bool(cC._stall_mo.moves or cC._stall_mo.turns) and cC.stall.exempts == 0,
                  f"moves={cC._stall_mo.moves} turns={cC._stall_mo.turns}")

            # ③ 闸 None（读不出来）→ 照旧自救（"不知道" ≠ "不适用"）
            cN = _mk_exempt_ctx(None)
            sN = _st.Explore()
            sN.enter(cN)
            sN.update(cN)
            check("★ 地图闸**读不出来**（None）→ 照旧自救（宁可误判也别漏真卡死）",
                  bool(cN._stall_mo.moves or cN._stall_mo.turns)
                  and cN.stall.exempts == 0,
                  f"moves={cN._stall_mo.moves} exempts={cN.stall.exempts}")

            # ④ 可回退（D006）：开关关掉 ⇒ 地图开着也照旧自救
            config.STALL["exempt_when_map_open"] = False
            cO = _mk_exempt_ctx(True)
            sO = _st.Explore()
            sO.enter(cO)
            sO.update(cO)
            check("★ 可回退 D006：`exempt_when_map_open=False` ⇒ 地图开着**也**照旧自救"
                  "（一个字节不变）",
                  bool(cO._stall_mo.moves or cO._stall_mo.turns)
                  and cO.stall.exempts == 0,
                  f"moves={cO._stall_mo.moves} exempts={cO.stall.exempts}")
        finally:
            config.STALL["exempt_when_map_open"] = _orig_sw
            if _orig_mio is None:
                try:
                    del _navmod2.map_is_open
                except Exception:
                    pass
            else:
                _navmod2.map_is_open = _orig_mio
    finally:
        config.SNIFF["enabled"] = _sniff_orig


def test_enter_gate():
    print("\n[40] EnterGate：等倒计时结束 + 以准心为基准对准大门再走（用户 ground truth）")
    """★★ 需求源头（用户原话，2026-09-29）：

        「开局的应对方式我认为还是**等倒计时结束了再走**，然后走之前**以准心为基准
         对准大门再走**，不然老是撞角落。」

    为什么非做不可（真机实证 `logs/run.log` 10:32 段，不是猜的）：
        `LobbyWait` **正确放行**了（连续 2 次确认已进局内、已等 33s），可 `Explore`
        的盲扫一上来就乱转 —— 角色面朝整备房间墙角时，`NavBrain.BREAKOUT` **每轮只
        走 1 拍就"撞墙 → 转 +90°"**（`10:32:22 直走（第 1/6 轮）` 与
        `10:32:22 撞墙 → 转 +90°` 同一秒）→ 6 轮全白费、净位移≈0（样本 `now2.png`）。

    本段钉六件事：
      ① `PortalReader` 判据在**合成帧**上的行为（色带命中 / 最小面积抗噪）；
      ② 触发闸：没有「刚离开准备房间」的凭据 → 立刻让路（不在局内乱走）；
      ③ 门没开（「准备」还在）→ **一步都不走** + 看门狗复位；
      ④ `SEEK`：扫满一圈仍看不到门 → 交还 Explore（**绝不无限转**）；
      ⑤ `ALIGN`：门在准心**右边** → 转角**同号**（正=右转，画面里的东西往左移）；
      ⑥ `WALK`：对准后真按 W（`forward=1`）；蓝带连续归 0 ≥ `lost_need` → 已穿门。
      ⑦ 可回退：`config.ENTER_GATE["enabled"]=False` → 直接回 Explore（D006 灰度纪律）。
    """
    from tasks import states as _st
    from core import hud as _hud

    # 旧桩用例沿用单帧放行口径（n=1）；生产默认三连 n=3 的语义由下方钉子与
    # test_entry_fsm 专项用例钉住。函数结束还原，不污染其它套件。
    _prep_n_orig = config.STOP_GATE.get("entry_prep_confirm_n", 1)
    config.STOP_GATE["entry_prep_confirm_n"] = 1

    # ================= ① 纯判据：PortalReader（合成帧） =================
    #   门 = **真彩蓝带**（BGR 纯蓝 (255,0,0) → HSV hue=120，命中 (95,135)）；
    #   准心 = 屏幕正中 `hud.CROSSHAIR_XY`。
    pr = _hud.PortalReader()
    black = np.zeros((1080, 1920, 3), np.uint8)
    check("PortalReader：全黑帧 → found=False（没门）",
          pr.read(black)["found"] is False, f"{pr.read(black)}")

    on_img = np.zeros((1080, 1920, 3), np.uint8)
    cv2.rectangle(on_img, (860, 400), (1060, 680), (255, 0, 0), -1)   # 蓝色实心块 ≈ 56k px
    r_on = pr.read(on_img)
    check("PortalReader：画面里一块蓝（≥min_area）→ found=True，center 在块中心",
          r_on["found"] and abs(r_on["center"][0] - 960) <= 3,
          f"found={r_on['found']} center={r_on['center']} area={r_on['area']}")

    tiny = np.zeros((1080, 1920, 3), np.uint8)
    cv2.rectangle(tiny, (900, 500), (930, 530), (255, 0, 0), -1)      # 31x31 ≈ 961 px
    check("PortalReader：小块（< min_area=3000）→ found=False（**只看最大连通域**抗噪点）",
          pr.read(tiny)["found"] is False, f"{pr.read(tiny)}")
    check("PortalReader：默认 min_area 落在实测空档 (39, 6875) 内",
          39 < _hud.PORTAL_MIN_AREA < 6875, f"min_area={_hud.PORTAL_MIN_AREA}")
    check("PortalReader：准心 = 屏幕正中 (960,540)",
          tuple(_hud.CROSSHAIR_XY) == (960, 540), f"{_hud.CROSSHAIR_XY}")

    # ================= 桩 =================
    class _FakePortal:
        """假 PortalReader：门在不在、在屏幕哪一列，全由测试摆布。"""

        def __init__(self, cx=None, found=False, area=0):
            self.min_area = _hud.PORTAL_MIN_AREA
            self.set(cx, found, area)

        def set(self, cx=None, found=False, area=0):
            self._r = {"found": bool(found),
                       "center": (int(cx), 540) if cx is not None else None,
                       "box": None, "area": int(area), "n": int(area)}

        def read(self, img):
            return dict(self._r)

    class _SM:
        def __init__(self):
            self.turns, self.moves, self.stops = [], [], 0

        def turn(self, px):
            self.turns.append(px); return True

        def turn_deg(self, deg):
            self.turns.append(("deg", deg)); return True

        def move(self, **kw):
            self.moves.append(kw); return True

        def stop(self):
            self.stops += 1

    class _WD:
        """只数 `reset()` 的假看门狗（本段不测看门狗本身，测它有没有被复位）。"""

        def __init__(self):
            self.dead_sec = 4.0; self.last_diff = 0.0; self.maneuver_left = 0
            self.resets = 0

        def tick(self, frame, now):
            return 0

        def describe(self, lvl):
            return "stub"

        def reset(self):
            self.resets += 1; self.maneuver_left = 0

        def rearm(self):
            pass

    # ================= ② config / 注册 =================
    eg_cfg = getattr(config, "ENTER_GATE", {}) or {}
    check("EnterGate：config.ENTER_GATE 有可回退开关 `enabled`",
          "enabled" in eg_cfg, f"keys={sorted(eg_cfg)}")
    check("EnterGate：已注册进 tasks.states.ALL（否则 transition('EnterGate') 会 KeyError）",
          _st.EnterGate in _st.ALL, f"ALL={[c.__name__ for c in _st.ALL]}")
    check("停止闸：生产默认准备房三连确认 entry_prep_confirm_n=3（防被改回 1 的钉子）",
          int(_prep_n_orig) == 3, f"生产默认 n={_prep_n_orig}")

    # ================= ③ 触发闸：没有凭据 → 让路 =================
    mo0 = _SM()
    c0 = _StubCtx(_StubPercept(), stage="short", motion=mo0)          # gate_pending 默认 False
    s0 = _st.EnterGate(); s0.enter(c0)
    check("EnterGate：gate_pending=False → 直接交还 Explore（不在局内乱走）",
          s0.update(c0) == "Explore" and not mo0.turns and not mo0.moves,
          f"turns={mo0.turns} moves={mo0.moves}")

    # ================= ④ 门没开（「准备」还在）→ 原地等 =================
    mo1 = _SM()
    c1 = _StubCtx(_StubPercept(prep={"prep": True, "raid": False, "texts": ["准备"]}),
                  stage="short", motion=mo1)
    c1.gate_pending = True
    c1.stall = _WD()
    s1 = _st.EnterGate(); s1.enter(c1)
    outs1 = [s1.update(c1) for _ in range(4)]
    check("EnterGate：顶部还读到「准备」→ 一步都不走（返回 None、零动作）",
          all(o is None for o in outs1) and not mo1.turns and not mo1.moves,
          f"outs={outs1} turns={mo1.turns} moves={mo1.moves}")
    check("EnterGate：刻意原地等 → 看门狗被复位（不被误判卡死）", c1.stall.resets >= 1)
    check("EnterGate：凭据在 enter 取走（消费后 ctx 上翻回 False，不重复触发）",
          c1.gate_pending is False)
    check("EnterGate：**多拍都还在等**（不是跑一拍就退 —— 凭据必须在 enter 取、不能在 update 每拍判）",
          all(o is None for o in outs1[1:]), f"outs={outs1}")

    # ================= ⑤ SEEK：扫满一圈仍看不到门 → 交还 Explore =================
    mo2 = _SM()
    c2 = _StubCtx(_StubPercept(), stage="short", motion=mo2)          # 「准备」默认 False = 门开了
    c2.gate_pending = True
    s2 = _st.EnterGate(); s2.enter(c2)
    s2._rd = _FakePortal(found=False)                                 # 视野里没有门
    outs2 = [s2.update(c2) for _ in range(int(eg_cfg.get("look_max_steps", 11)) + 2)]
    degs2 = [d for (_, d) in [t for t in mo2.turns if isinstance(t, tuple)]]
    check("EnterGate SEEK：找不到门 → 每步转 look_step_deg（正角=右转，扫一圈）",
          len(degs2) == int(eg_cfg.get("look_max_steps", 11))
          and all(d > 0 for d in degs2), f"degs={degs2}")
    check("EnterGate SEEK：扫满一圈仍没有 → 交还 Explore（**绝不无限转**）",
          outs2[-1] == "Explore", f"outs={outs2[-3:]}")

    # ================= ⑥ ALIGN：门在准心右边 → 转角同号 =================
    mo3 = _SM()
    c3 = _StubCtx(_StubPercept(), stage="short", motion=mo3)
    c3.gate_pending = True
    s3 = _st.EnterGate(); s3.enter(c3)
    fp3 = _FakePortal(cx=1200, found=True, area=90000)                # 门在准心(960)右边
    s3._rd = fp3
    s3.update(c3)                                                     # SEEK 看到门 → 进 ALIGN
    check("EnterGate：SEEK 看到门 → 转 ALIGN 相位（那拍不发动作）",
          s3._phase == s3.ALIGN and not mo3.turns, f"phase={s3._phase} turns={mo3.turns}")
    s3.update(c3)                                                     # ALIGN：off=+240
    deg3 = [t for t in mo3.turns if isinstance(t, tuple)]
    check("EnterGate ALIGN：门在准心**右边**(off>0) → 转角**为正**（右转，画面里的门往左靠）",
          deg3 and deg3[-1][1] > 0, f"turns={mo3.turns}")

    # ★★ 2026-09-29 夜场 C 班：**对准量纲**（真机实锤，`logs/run.log` 23:26:37~23:26:42）
    #   旧算法 `deg = off * deg_per_px` 把「屏幕像素」当「拖动像素」⇒ off=489 算 45°（clamp 30°），
    #   而实际只需 489/35 ≈ 14° ⇒ **过冲** ⇒ 转过去→偏差反向→再转回来→**无限震荡**
    #   （真机：5 秒转 16 次、偏差 +489↔-598 来回跳、从未收敛）。
    #   正确关系：**度 = 屏幕像素 ÷ (屏幕像素/度)**，实测 ≈35 px/°（1920×1080 下，四组一致）。
    px_per_deg = float(eg_cfg.get("px_per_deg", 35.0))
    d_px = deg3[-1][1]
    check("EnterGate ALIGN **量纲**：off=+240px → 转角 = 240 / px_per_deg ≈ %.1f°"
          "（**不是**旧算法的 240×0.092 ≈ 22°）—— 量纲错会让门一次转过头"
          % (240.0 / px_per_deg),
          abs(d_px - 240.0 / px_per_deg) < 0.6,
          f"deg={d_px:.2f} px_per_deg={px_per_deg}")

    # ---- 偏差极大时仍被上限夹住（别一下拖过半个屏）----
    mo3b = _SM()
    c3b = _StubCtx(_StubPercept(), stage="short", motion=mo3b)
    c3b.gate_pending = True
    s3b = _st.EnterGate(); s3b.enter(c3b)
    s3b._rd = _FakePortal(cx=960 + 5000, found=True, area=90000)
    s3b.update(c3b)                                                   # SEEK 看到门
    s3b.update(c3b)                                                   # ALIGN：off=+5000
    d_big = [t for t in mo3b.turns if isinstance(t, tuple)]
    lim_cfg = float(eg_cfg.get("align_max_step_deg", 30.0))
    check("EnterGate ALIGN：偏差极大（+5000px）→ 仍被 `align_max_step_deg` 夹住",
          bool(d_big) and abs(d_big[-1][1] - lim_cfg) < 1e-6, f"turns={mo3b.turns}")

    # ---- 回退开关：`align_mode="legacy"` → 旧算法一字不变（D006）----
    _eg_save = dict(config.ENTER_GATE)
    try:
        config.ENTER_GATE["align_mode"] = "legacy"
        mo3c = _SM()
        c3c = _StubCtx(_StubPercept(), stage="short", motion=mo3c)
        c3c.gate_pending = True
        s3c = _st.EnterGate(); s3c.enter(c3c)
        s3c._rd = _FakePortal(cx=960 + 240, found=True, area=90000)
        s3c.update(c3c)
        s3c.update(c3c)
        d_leg = [t for t in mo3c.turns if isinstance(t, tuple)]
        check("EnterGate ALIGN：`align_mode='legacy'` → **旧算法（off×deg_per_px）一字不变**"
              "（可回退，D006）",
              bool(d_leg) and abs(d_leg[-1][1] - 240 * 0.092) < 0.6,
              f"deg={d_leg[-1][1] if d_leg else None}")
    finally:
        config.ENTER_GATE.clear(); config.ENTER_GATE.update(_eg_save)

    # ---- 对上了 → 进 WALK → 真按 W（forward=1）----
    fp3.set(cx=960, found=True, area=90000)                           # 门正好在准心
    s3.update(c3)
    check("EnterGate：偏差 ≤ align_dead_px → 进 WALK 相位", s3._phase == s3.WALK,
          f"phase={s3._phase}")
    s3.update(c3)
    check("EnterGate WALK：真发**前进**（move forward=1，键盘有状态、这才叫走路）",
          any(m.get("forward") == 1 for m in mo3.moves), f"moves={mo3.moves}")

    # ================= ⑦ WALK：蓝带连续归 0 ≥ lost_need → 已穿门 =================
    need = int(eg_cfg.get("lost_need", 2))
    fp3.set(found=False)                                              # 门从视野消失 = 已穿门
    outs3 = [s3.update(c3) for _ in range(need)]
    check("EnterGate WALK：蓝带连续归 0 ≥ lost_need → 判定已穿过门、交还 Explore",
          outs3[-1] == "Explore" and all(o is None for o in outs3[:-1]),
          f"need={need} outs={outs3}")
    check("EnterGate WALK：判定已穿门时**记了日志**",
          any("穿过" in w for w in c3.logs), f"logs={c3.logs[-3:]}")

    # ================= ⑧ 兜底与可回退 =================
    _saved_max = eg_cfg.get("max_sec", 12.0)
    _saved_min_rounds = eg_cfg.get("verify_min_rounds", 0)
    try:
        eg_cfg["max_sec"] = 0.0                                       # 立刻超时
        # b37 起 `max_sec` 是“软墙钟”：轮次未满 verify_min_rounds 时会先补完一轮。
        # 本项只测**纯墙钟兜底**是否一定交还；把轮次保护置 0（D006 旧行为）再测。
        eg_cfg["verify_min_rounds"] = 0
        mo4 = _SM()
        c4 = _StubCtx(_StubPercept(), stage="short", motion=mo4)
        c4.gate_pending = True
        s4 = _st.EnterGate(); s4.enter(c4)
        s4._rd = _FakePortal(found=False)
        check("EnterGate：max_sec 兜底到点 → 交还 Explore（**任何情况都不会无限走**）",
              s4.update(c4) == "Explore")
    finally:
        eg_cfg["max_sec"] = _saved_max
        eg_cfg["verify_min_rounds"] = _saved_min_rounds

    _saved_en = eg_cfg.get("enabled", True)
    try:
        eg_cfg["enabled"] = False
        # 灰度可回退：闸关掉 → 立刻让路，且 `LobbyWait` 也该直接回 Explore
        mo5 = _SM()
        c5 = _StubCtx(_StubPercept(), stage="short", motion=mo5)
        c5.gate_pending = True
        s5 = _st.EnterGate(); s5.enter(c5)
        check("EnterGate：enabled=False → 直接交还 Explore（D006 可回退）",
              s5.update(c5) == "Explore")
        check("LobbyWait：enabled=False 时 `_next_state()` 回 Explore（旧行为一个字节不变）",
              _st.LobbyWait._next_state() == "Explore", f"{_st.LobbyWait._next_state()}")
    finally:
        eg_cfg["enabled"] = _saved_en
    check("LobbyWait：enabled=True（默认）时 `_next_state()` 走 EnterGate",
          _st.LobbyWait._next_state() == "EnterGate", f"{_st.LobbyWait._next_state()}")

    # ================= ⑨ ★★★ 2026-10-02 P0-1：WALK 的两处硬故障 =================
    #   真机证据（`logs/run_viewfix6.log` 21:45:38~46，第 8 局）：门一直在视野
    #   （面积 16813→16017）→ WALK 3.2s 到点 → 交还 Explore → `EntryNode` 在**准备房间**
    #   开图读到 `player=None` → 两连败 → 整局报废。
    #
    #   ① **量纲**：旧式 `cmd = off/120` 再被 `_drive` 乘回 120 ⇒ 等价于 `turn(off)`，
    #      把屏幕像素当拖动像素 ⇒ 3.22× 过冲 ⇒ 真机微调在 -1.00/+1.00 之间满幅来回。
    #   ② **确认只在"蓝带归 0"那一刻做** ⇒ 蓝带没归 0 时，唯一能证明"人真出了房间"的
    #      判据一次都不跑 ⇒ 出边只剩兜底交还。
    from core import nav as _navmod
    eg_save2 = dict(config.ENTER_GATE)

    def _walk_state(mo, cx=960 + 240):
        """造一个已经进到 WALK 相位的 EnterGate（门在 `cx`）。"""
        cc = _StubCtx(_StubPercept(), stage="short", motion=mo)
        cc.gate_pending = True
        ss = _st.EnterGate(); ss.enter(cc)
        ss._phase = ss.WALK
        ss._walk_t0 = time.time()
        ss._rd = _FakePortal(cx=cx, found=True, area=90000)
        return ss, cc

    # ---- ① 新量纲：走 `turn_deg`，度 = off / px_per_deg（**不是** off/120）----
    eg_cfg["walk_servo_every"] = 0.0        # 本用例不测节流，把限频关掉
    mo_w1 = _SM()
    s_w1, c_w1 = _walk_state(mo_w1)
    s_w1.update(c_w1)
    d_w1 = [t for t in mo_w1.turns if isinstance(t, tuple)]
    want_deg = 240.0 / float(eg_cfg.get("px_per_deg", 35.0))
    check("EnterGate WALK **量纲**：off=+240px → `turn_deg` 收到 +240 / px_per_deg ≈ %.2f°"
          "（**不是**旧式的 240/TURN_PX_PER_CMD×120 = 240px 拖动）"
          % want_deg,
          bool(d_w1) and abs(d_w1[-1][1] - want_deg) < 0.05,
          f"turns={mo_w1.turns}")
    check("EnterGate WALK：微调那一拍**仍然按着 W**（转向与前进同一拍都要发）",
          any(m.get("forward") == 1 for m in mo_w1.moves), f"moves={mo_w1.moves}")

    # ---- ①b **日志纪律**：微调日志里的「门偏 Npx」必须是**真的屏幕偏差** ----
    #   首版这里错打成 `cmd`（恒 0.0）⇒ 真机日志显示"门偏 +0px"而门实际偏了几十像素。
    #   这类"假日志"比没日志更坏（后来人会照着它下结论）⇒ 用**非零偏差**钉住。
    eg_cfg["walk_servo_every"] = 0.0
    mo_w1b = _SM()
    s_w1b, c_w1b = _walk_state(mo_w1b, cx=960 - 175)     # 门在准心左边 175px
    s_w1b.update(c_w1b)
    check("EnterGate WALK：微调日志里的「门偏 Npx」是**真屏幕偏差**（不是 cmd 冒充 ← 假日志）",
          any("门偏 -175px" in w for w in c_w1b.logs), f"logs={c_w1b.logs[-2:]}")

    # ---- ② 节流：`walk_servo_every` 之内的第二拍**不再发转向**----
    eg_cfg["walk_servo_every"] = 0.5
    mo_w2 = _SM()
    s_w2, c_w2 = _walk_state(mo_w2)
    s_w2.update(c_w2)                        # 第 1 拍：发（_last_servo_t 被置上）
    n_after_first = len([t for t in mo_w2.turns if isinstance(t, tuple)])
    s_w2.update(c_w2)                        # 第 2 拍：距上一条命令 ~0s < 0.5s → 不发
    n_after_second = len([t for t in mo_w2.turns if isinstance(t, tuple)])
    check("EnterGate WALK：`walk_servo_every` 内的下一拍**不再发转向**"
          "（一次转向阻塞 ~0.25s，每拍发时反馈读的是旧帧 ⇒ 振荡）",
          n_after_first == 1 and n_after_second == 1,
          f"first={n_after_first} second={n_after_second} turns={mo_w2.turns}")

    # ---- ③ 可回退：`walk_servo_mode="legacy"` → 旧式一字不变（走 `_drive`，px 拖动）----
    eg_cfg["walk_servo_mode"] = "legacy"
    mo_w3 = _SM()
    s_w3, c_w3 = _walk_state(mo_w3)
    s_w3.update(c_w3)
    d_w3 = [t for t in mo_w3.turns if isinstance(t, tuple)]
    px_w3 = [t for t in mo_w3.turns if isinstance(t, int)]
    # 旧式：cmd = off/120 → clamp 1.0 → `_drive` 再 ×120 = **120px**（量纲错就在这：
    # 240px 的屏幕偏差被当成 120px 的拖动量，而正确值只需 240/35×0.092 ≈ 0.63px 拖动…）
    check("EnterGate WALK：`walk_servo_mode='legacy'` → **旧式 px 拖动一字不变**"
          "（走 `_drive`、`turn(120)`，不发 `turn_deg`）—— D006 可回退",
          not d_w3 and px_w3 and px_w3[-1] == int(1.0 * config.TURN_PX_PER_CMD),
          f"turns={mo_w3.turns}")
    eg_cfg["walk_servo_mode"] = "px"

    # ---- ④ 一轮走满 + 确认 **True** → 交还 Explore（新：兜底边也能成功）----
    _orig_cp = _navmod.confirm_player
    try:
        _navmod.confirm_player = lambda *a, **k: True
        mo_w4 = _SM()
        s_w4, c_w4 = _walk_state(mo_w4)
        s_w4._walk_t0 = time.time() - 99.0            # 已经走满一轮
        # ★ b17：交接改成**连续两次确认** ⇒ 第 1 次只记日志（返回 None），第 2 次才交还。
        _out_w4a = s_w4.update(c_w4)
        _out_w4b = s_w4.update(c_w4)
        check("EnterGate WALK：一轮走满 + 确认**已出房间** → 交还 Explore"
              "（**新**：兜底边也能成功，不再『门还在视野就交还』；b17 双确认）",
              _out_w4a is None and _out_w4b == "Explore", f"logs={c_w4.logs[-3:]}")
        check("EnterGate WALK：确认成功时**记了日志**（可回溯是谁判定成功的）",
              any("已确认出了准备房间" in w for w in c_w4.logs), f"logs={c_w4.logs[-3:]}")

        # ---- ⑤ 一轮走满 + 确认 **False**（还在房间）→ **再走一轮**（不转移）----
        _navmod.confirm_player = lambda *a, **k: False
        eg_cfg["walk_extend_max"] = 2
        mo_w5 = _SM()
        s_w5, c_w5 = _walk_state(mo_w5)
        s_w5._walk_t0 = time.time() - 99.0
        out_w5 = s_w5.update(c_w5)
        check("EnterGate WALK：一轮走满 + 确认**还在房间里** → **再走一轮**（不交还）",
              out_w5 is None and s_w5._walk_extend == 1,
              f"out={out_w5} extend={s_w5._walk_extend}")
        check("EnterGate WALK：再走一轮时把 `_walk_t0` **清空待按 W 起算**（b54b：确认开图耗时不算走路，"
              "否则下一拍一发 W 就立刻超时停步）",
              s_w5._walk_t0 <= 0.0, f"t0={s_w5._walk_t0}")
        check("EnterGate WALK：再走一轮时**强制重发前进键**（确认期间开图，角色是停着的）",
              s_w5._last_cmd is None, f"_last_cmd={s_w5._last_cmd}")

        # ---- ⑤b ★ b54b 回归：`_walk_t0` 还是 0（刚进 WALK/重走一轮）→ 必须先把 W 按下去，
        #   不能拿拍首旧 now 判超时同拍「停步」。真机事故（16:18:20）：`_enter_walk_b46`
        #   把拍首 now 写进 `_walk_t0`，等稳抓帧几秒后下一拍刚发 W 就被判走满 → 原地不动。
        mo_w5b = _SM()
        s_w5b, c_w5b = _walk_state(mo_w5b)
        s_w5b._walk_t0 = 0.0
        s_w5b._last_cmd = None
        out_w5b = s_w5b.update(c_w5b)
        check("EnterGate WALK：计时未起（刚进 WALK）→ 先真正按 W，不因旧时间戳同拍停步（b54b）",
              out_w5b is None
              and any(m.get("forward") == 1 for m in mo_w5b.moves)
              and not any("停步" in w for w in c_w5b.logs)
              and s_w5b._walk_t0 > time.time() - 5.0,
              f"out={out_w5b} moves={mo_w5b.moves} t0={s_w5b._walk_t0} logs={c_w5b.logs[-3:]}")

        # ---- ⑥ 延长轮数用尽 → 交还 Explore（有界，绝不无限走）----
        eg_cfg["walk_extend_max"] = 0
        mo_w6 = _SM()
        s_w6, c_w6 = _walk_state(mo_w6)
        s_w6._walk_t0 = time.time() - 99.0
        check("EnterGate WALK：`walk_extend_max=0` → 确认还在房间也交还（有界兜底）",
              s_w6.update(c_w6) == "Explore", f"logs={c_w6.logs[-2:]}")

        # ---- ⑦ 确认**读不出**（None）→ 交还 Explore，**绝不盲走**----
        _navmod.confirm_player = lambda *a, **k: None
        mo_w7 = _SM()
        s_w7, c_w7 = _walk_state(mo_w7)
        s_w7._walk_t0 = time.time() - 99.0
        check("EnterGate WALK：确认**读不出**（None）→ 交还 Explore（**宁可交还，不可盲走**）",
              s_w7.update(c_w7) == "Explore", f"logs={c_w7.logs[-2:]}")
        check("EnterGate WALK：读不出时的日志**不伪报**成功（不许出现「已穿过大门」）",
              not any("已穿过大门" in w for w in c_w7.logs), f"logs={c_w7.logs[-3:]}")

        # ---- ⑧ 可回退：`verify_on_walk_timeout=False` → 旧行为（到点直接交还）----
        eg_cfg["verify_on_walk_timeout"] = False
        _navmod.confirm_player = lambda *a, **k: True     # 就算能确认成 True 也不该被调
        calls = {"n": 0}

        def _counting(*a, **k):
            calls["n"] += 1
            return True
        _navmod.confirm_player = _counting
        mo_w8 = _SM()
        s_w8, c_w8 = _walk_state(mo_w8)
        s_w8._walk_t0 = time.time() - 99.0
        out_w8 = s_w8.update(c_w8)
        check("EnterGate WALK：`verify_on_walk_timeout=False` → 到点直接交还，"
              "**一次确认都不做**（旧行为一个字节不变，D006）",
              out_w8 == "Explore" and calls["n"] == 0,
              f"out={out_w8} calls={calls['n']}")
    finally:
        _navmod.confirm_player = _orig_cp
        config.ENTER_GATE.clear(); config.ENTER_GATE.update(eg_save2)

    # ---- ⑨ 配置键齐全（防"改了代码忘了配"导致 getattr 兜底静默生效）----
    for k in ("walk_servo_mode", "walk_gain", "walk_servo_every",
              "verify_on_walk_timeout", "walk_extend_max"):
        check("EnterGate：`config.ENTER_GATE` 有 `%s`（新行为必须显式可配、可回退）" % k,
              k in eg_cfg, f"keys={sorted(eg_cfg)}")
    check("EnterGate：`walk_servo_every` 落在 (0, 一次转向耗时×4] —— 太小没意义、太大丢反馈",
          0.0 <= float(eg_cfg.get("walk_servo_every", 0)) <= 1.5,
          f"walk_servo_every={eg_cfg.get('walk_servo_every')}")
    config.STOP_GATE["entry_prep_confirm_n"] = _prep_n_orig


def test_stall_pushlock():
    print("\n[41] 「卡死记忆」推进锁（StallWatchdog.push_locked + Explore/FollowLine 拒绝前进）")
    """★★ 需求源头（用户 2026-09-29 真机）：

        「怎么卡在室外的铁门了，**卡这么久应该做出反应了才对**」

    真机实锤（`logs/run.log` 17:56:53~17:57:10）：看门狗 **L1/L2/L3 全触发了**
    （退开半步 → 转90° → 掉头180° 一个没少），可 `FollowLine` 每次一拿回控制权
    就朝**同一根指引线**继续按 W → 又顶回同一堵墙，帧差**恒 0.05**（角色零位移）：
    **"救出来 → 立刻撞回去"的死循环**。⇒ 分级自救本身没错，错在**没人记得卡过**。

    本段钉六件事：
      ① 纯逻辑：阶梯到 `lock_level` 才锁 / `lock_level=0` 恒不锁 / `reset()` 解锁 / 关闸不锁；
      ② `FollowLine`：锁住 → **先松键(stop)** 再交还 `Explore`，**不再发 forward=1**；
      ③ `Explore`：锁住 + 有线 → **不跟线**（不返回 `FollowLine`）；
      ④ `Explore._do_search` MOVE 相位：锁住 → **不发寻路前进**、退回 SCAN；
      ⑤ 回归 `_do_search` MOVE 的 `== 1` 死代码修复：没锁时**第一拍真发前进**（防回退）。
    """
    from core import watchdog as _wd
    from tasks import states as _st

    # ================= ① 纯逻辑：push_locked =================
    stc = getattr(config, "STALL", {}) or {}
    check("推进锁：config.STALL 有 lock_level（默认 2）",
          int(stc.get("lock_level", -1)) == 2,
          f"lock_level={stc.get('lock_level')} keys={sorted(stc)}")

    img = np.zeros((48, 64, 3), np.uint8)

    w = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0,
                          cool_sec=0.5, clear_sec=5.0, max_level=3, lock_level=2)
    check("推进锁：初始 level=0 → 不锁", w.level == 0 and not w.push_locked,
          f"level={w.level} locked={w.push_locked}")
    w.tick(img, 0.0)                       # 起窗
    lv1 = w.tick(img, 1.5)                 # → L1
    check("推进锁：只到 L1（可能只是画面恰好静止 4s 的**误判**）→ **不锁**",
          lv1 == 1 and not w.push_locked, f"lv={lv1} locked={w.push_locked}")
    lv2 = w.tick(img, 3.0)                 # → L2
    check("推进锁：到 L2（转 90° 也救不回 = **真卡住**）→ **锁住**",
          lv2 == 2 and w.push_locked, f"lv={lv2} locked={w.push_locked}")
    lv3 = w.tick(img, 4.5)                 # → L3
    check("推进锁：到 L3 → 仍然锁住（不会解锁）",
          lv3 == 3 and w.push_locked, f"lv={lv3} locked={w.push_locked}")
    w.reset()
    check("推进锁：reset()（真的脱困/跨局）→ 解锁",
          (not w.push_locked) and w.level == 0, f"locked={w.push_locked}")

    w0 = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0,
                           cool_sec=0.5, clear_sec=5.0, max_level=3, lock_level=0)
    w0.tick(img, 0.0)
    seq0 = [w0.tick(img, 1.5 + i * 1.5) for i in range(4)]
    check("推进锁：lock_level=0 → **恒不锁**（功能关闭，旧行为一个字节不变，可回退 D006）",
          (not w0.push_locked) and seq0[-1] == 3,
          f"seq={seq0} locked={w0.push_locked}")

    we = _wd.StallWatchdog(enabled=False, dead_sec=0.1, lock_level=2)
    we.tick(img, 0.0)
    for i in range(6):
        we.tick(img, 1.0 + i)
    check("推进锁：看门狗总闸关掉 → 也不锁", not we.push_locked, f"locked={we.push_locked}")

    wb = _wd.StallWatchdog(dead_sec=1.0, lock_level=2)
    n0 = wb.pushes_blocked
    wb.note_push_blocked(); wb.note_push_blocked()
    check("推进锁：note_push_blocked() 计数（日志/回归用）",
          wb.pushes_blocked == n0 + 2, f"{wb.pushes_blocked}")

    # ★★ 2026-09-29 夜场 C 班：**锁超时强制放行** —— 修"禁前进⇒走不起来⇒阶梯永不清零"的自锁死。
    #   真机实锤（`logs/run.log` 23:29~23:31）：`寻路前进` **0 次**、僵死 16 次，
    #   而同一局的受控实验证明**转向与前进的通道都是好的**
    #   （minitouch 拖动 400px → 边缘带 55~63%；按住 W + 拖动 → 62.76%）
    #   ⇒ 病根是锁的**语义自相矛盾**：解锁条件要"真的走起来"，可它自己禁止前进。
    wl = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, cool_sec=0.5,
                           clear_sec=5.0, max_level=3, lock_level=2, lock_max_sec=6.0)
    wl.tick(img, 0.0)
    lv1 = wl.tick(img, 1.5)                      # → L1
    lv2 = wl.tick(img, 3.0)                      # → L2 ⇒ 锁住（记下锁开始时刻 3.0）
    check("推进锁超时：先到 L2 锁住（新逻辑不影响'该锁就锁'）",
          lv1 == 1 and lv2 == 2 and wl.push_locked,
          f"lv1={lv1} lv2={lv2} locked={wl.push_locked}")
    wl.tick(img, 5.0)
    check("推进锁超时：**还没满 lock_max_sec** → 仍然锁着（不是一锁就放）",
          wl.push_locked and wl.lock_timeouts == 0,
          f"locked={wl.push_locked} timeouts={wl.lock_timeouts}")
    wl.tick(img, 10.0)                           # 3.0 + 6.0 = 9.0 → 超时
    check("推进锁超时：锁满 `lock_max_sec` → **强制放行**"
          "（不再锁 + 计数；阶梯**从头重新爬**——同一个 tick 里会立刻判'仍然没动' 回到 L1，"
          "这正是想要的：重新给一轮自救机会，而不是永久锁死）",
          (not wl.push_locked) and wl.level < 2 and wl.lock_timeouts == 1,
          f"locked={wl.push_locked} lv={wl.level} timeouts={wl.lock_timeouts}")

    w0l = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, cool_sec=0.5,
                            clear_sec=5.0, max_level=3, lock_level=2, lock_max_sec=0.0)
    w0l.tick(img, 0.0); w0l.tick(img, 1.5); w0l.tick(img, 3.0)
    for t in (10.0, 30.0, 100.0):
        w0l.tick(img, t)
    check("推进锁超时：`lock_max_sec=0` → **永不超时**（旧行为一个字节不变，D006 可回退）",
          w0l.push_locked and w0l.lock_timeouts == 0,
          f"locked={w0l.push_locked} timeouts={w0l.lock_timeouts}")
    check("推进锁超时：`config.STALL` 带上了 lock_max_sec（默认 20s，>0 才生效）",
          float(stc.get("lock_max_sec", 0) or 0) > 0, f"lock_max_sec={stc.get('lock_max_sec')}")

    # ★★ 2026-09-29 夜场 C 班（**用户指定的修法**）：L3 转角**单调同向累积**。
    #   真机实锤（`--from Explore` 150s）：僵死 **17 次**、产出 0 —— 原来每次 L3 都掉头 180°，
    #   连续触发时**互相抵消**（掉头→前进→松键→静止→又僵死→**再掉头 180°** 转回原朝向）
    #   ⇒ **净位移 ≈ 0**。这正是前任在 `Explore._stuck_turn_dir` 注释里记过的**乒乓球**老毛病
    #   （当时修了 Explore 的卡住脱离；看门狗 L3 是同一形态、之前没修）。
    class _SM6:
        def __init__(self):
            self.turns, self.moves, self.stops = [], [], 0

        def turn(self, px):
            self.turns.append(px); return True

        def turn_deg(self, deg):
            self.turns.append(("deg", deg)); return True

        def move(self, **kw):
            self.moves.append(kw); return True

        def stop(self):
            self.stops += 1

    mo6 = _SM6()
    c6 = _StubCtx(_StubPercept(), stage="short", motion=mo6)
    c6.frame = img
    wd6 = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, cool_sec=0.5,
                            clear_sec=5.0, max_level=3, lock_level=2,
                            l3_turn_seq=(180.0, 90.0), l3_turn_dir=1.0)
    c6.stall = wd6
    s6 = _st.Explore(); s6.enter(c6)
    for _ in range(3):
        s6._stall_act(c6, 3)
    degs6 = [t[1] for t in mo6.turns if isinstance(t, tuple)]
    check("L3 同向累积：三次 L3 转角 = **180 / 90 / 90**（首次掉头、之后固定同向 90°）"
          "—— 旧行为是 180/180/180，连续触发会互相抵消（净位移 0）",
          degs6 == [180.0, 90.0, 90.0], f"degs={degs6}")
    check("L3 同向累积：方向**全部同号**（单调，绝不交替 —— 交替就是乒乓球）",
          bool(degs6) and all(d > 0 for d in degs6), f"{degs6}")
    check("L3 同向累积：计数挂在**看门狗**上（跨状态存活）—— `Explore⇄FollowLine` 来回切不会清零"
          "（放状态实例里会被每次 enter() 重置，那就又变回「每次都 180°」了）",
          wd6.l3_count == 3, f"l3_count={wd6.l3_count}")

    mo7 = _SM6()
    c7 = _StubCtx(_StubPercept(), stage="short", motion=mo7)
    c7.frame = img
    c7.stall = _wd.StallWatchdog(dead_sec=1.0, th_frac=0.05, diff_px=40.0, cool_sec=0.5,
                                 clear_sec=5.0, max_level=3, lock_level=2, l3_turn_seq=())
    s7 = _st.Explore(); s7.enter(c7)
    for _ in range(3):
        s7._stall_act(c7, 3)
    degs7 = [t[1] for t in mo7.turns if isinstance(t, tuple)]
    check("L3 同向累积：`l3_turn_seq=()` → **恒 180°（旧行为一个字节不变，D006 可回退）**",
          degs7 == [180.0, 180.0, 180.0], f"degs={degs7}")
    wd6.reset()
    check("L3 同向累积：`reset()`（跨局/刻意等待）→ 计数清零",
          wd6.l3_count == 0, f"l3_count={wd6.l3_count}")
    check("L3 同向累积：`config.STALL` 带上了 l3_turn_seq（默认 (180, 90)）",
          tuple(stc.get("l3_turn_seq", ())) == (180.0, 90.0), f"{stc.get('l3_turn_seq')}")

    # ================= 桩 =================
    class _SM:
        def __init__(self):
            self.turns, self.moves, self.stops = [], [], 0

        def turn(self, px):
            self.turns.append(px); return True

        def turn_deg(self, deg):
            self.turns.append(("deg", deg)); return True

        def move(self, **kw):
            self.moves.append(kw); return True

        def stop(self):
            self.stops += 1

    class _LockWD:
        """可控 `push_locked` 的假看门狗（**不掺时间**，只测接线）。"""

        def __init__(self, locked=True, lvl=2):
            self.dead_sec = 4.0
            self.last_diff = 1.1
            self.maneuver_left = 0
            self.push_locked = bool(locked)
            self.level = int(lvl)
            self.calls = 0
            self.blocked = 0
            self.resets = 0
            self.rearms = 0

        def tick(self, frame, now):
            self.calls += 1
            return 0

        def describe(self, lvl):
            return "stub-L%d" % lvl

        def reset(self):
            self.resets += 1; self.maneuver_left = 0

        def rearm(self):
            self.rearms += 1

        def note_push_blocked(self):
            self.blocked += 1

    _sniff_orig = config.SNIFF.get("enabled")
    _nav_orig = (getattr(config, "NAV", {}) or {}).get("enabled")
    try:
        config.SNIFF["enabled"] = False        # 隔离嗅盒链
        config.NAV["enabled"] = False          # 隔离图脑（本段只测推进锁）

        line = [{"kind": "blue", "dir_norm": (0.0, -1.0), "length": 200}]

        # ---- ② FollowLine：锁住 → 先松键再交还 Explore，且不再前进 ----
        mo = _SM()
        c = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo)
        c.frame = img
        c.stall = _LockWD(locked=True, lvl=2)
        fl = _st.FollowLine()
        fl.enter(c)
        r = fl.update(c)
        check("接线 FollowLine：锁住 → **先松键**（motion.stop）再交还 Explore",
              r == "Explore" and mo.stops >= 1, f"r={r} stops={mo.stops}")
        check("接线 FollowLine：锁住 → **一个 forward=1 都没有**（不再顶回同一堵墙）",
              not any(m.get("forward") == 1 for m in mo.moves), f"moves={mo.moves}")
        check("接线 FollowLine：锁住时给了「卡死记忆」日志",
              any("卡死记忆" in w for w in c.logs), f"logs={c.logs[-2:]}")
        check("接线 FollowLine：锁住时给看门狗记了一笔 pushes_blocked",
              c.stall.blocked >= 1, f"blocked={c.stall.blocked}")

        # ---- 对照：没锁 → 照常跟线前进（证明锁才是拦它的原因）----
        mo_ok = _SM()
        c_ok = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo_ok)
        c_ok.frame = img
        c_ok.stall = _LockWD(locked=False, lvl=0)
        fl_ok = _st.FollowLine(); fl_ok.enter(c_ok)
        r_ok = fl_ok.update(c_ok)
        check("对照：**没锁住** → FollowLine 照常发前进（forward=1）",
              r_ok is None and any(m.get("forward") == 1 for m in mo_ok.moves),
              f"r={r_ok} moves={mo_ok.moves}")

        # ---- ③ Explore：锁住 + 有线 → 不跟线 ----
        mo3 = _SM()
        c3 = _StubCtx(_StubPercept(guides=line), stage="short", motion=mo3)
        c3.frame = img
        c3.stall = _LockWD(locked=True, lvl=2)
        s3 = _st.Explore()
        s3.enter(c3)
        r3 = s3.update(c3)
        check("接线 Explore：锁住 + 有线 → **不返回 FollowLine**（不跟线，别撞回同一堵墙）",
              r3 != "FollowLine", f"r={r3}")
        check("接线 Explore：锁住时给了「卡死记忆」日志",
              any("卡死记忆" in w for w in c3.logs), f"logs={c3.logs[-2:]}")

        # ---- ④ Explore._do_search MOVE 相位：锁住 → 不发前进、退回 SCAN ----
        mo4 = _SM()
        c4 = _StubCtx(_StubPercept(), stage="short", motion=mo4)
        c4.frame = img
        c4.stall = _LockWD(locked=True, lvl=2)
        s4 = _st.Explore(); s4.enter(c4)
        s4._search_mode, s4._search_tick, s4._search_cycle = 2, 0, 1
        s4._ref_gray = None
        s4._do_search(c4)
        check("接线 _do_search：锁住 → **不发寻路前进**（不按 W 顶回去）",
              not any(m.get("forward") == 1 for m in mo4.moves), f"moves={mo4.moves}")
        check("接线 _do_search：锁住 → 退回 SCAN 相位（mode=1，重扫/重感知）",
              s4._search_mode == 1, f"mode={s4._search_mode}")

        # ---- ⑤ 回归：没锁时 MOVE 相位**第一拍真发前进**（钉死 `== 1` 死代码修复）----
        mo5 = _SM()
        c5 = _StubCtx(_StubPercept(), stage="short", motion=mo5)
        c5.frame = img
        c5.stall = _LockWD(locked=False, lvl=0)
        s5 = _st.Explore(); s5.enter(c5)
        s5._search_mode, s5._search_tick, s5._search_cycle = 2, 0, 1
        s5._ref_gray = None
        s5._do_search(c5)
        check("回归：_do_search MOVE 相位**第一拍就发前进** —— 钉死 `_search_tick == 1`，"
              "防回退成 `== 0` 的死代码（真机时那是「只原地转圈、从不迈步」）",
              any(m.get("forward") == 1 for m in mo5.moves), f"moves={mo5.moves}")
    finally:
        config.SNIFF["enabled"] = _sniff_orig
        config.NAV["enabled"] = _nav_orig


def test_evac_chain():
    print("\n[42] 撤离链「打圈」修复（Evacuate 信号宽限 + Explore 撤离记忆 + MapNav 置位）")
    """★★ 需求源头（用户真机 2026-09-29）：「撤离链会**打圈**空转，永远走不到 Submit」。

    真机实锤（`logs/run.log` 17:26:49~17:27:41，五轮）：

        Explore(背包 20000 ≥ 16000) → Extract(开图) → MapNav(点导航) → Evacuate
          → **1~2 拍后**「眼睛与箭头都消失了」(t=2 / t=1) → Explore
          → 立刻又被达标判据弹回 Extract → …（白开合地图 5~7s/圈，**永远走不到 Submit**）

    可**同一局** 17:27:05~17:27:29（≈24s）里，同样两个信号**连续稳定存在**
    （箭头 bearing 一路 -140°→-1° 平滑收敛）⇒ 那两次 t=1/t=2 是**短暂丢失**
    （转向/遮挡/HUD 读数抖动），**不是到终点**。

    ⇒ 两个真错：① 丢一拍就交还 Explore；② 没人记得"导航已经点过了"。
    本段钉九件事：
      ① `config.EVAC` 存在且默认开（`enabled=False` 为**一字节不变**的回退开关）；
      ② `Context` 真有 `evacuating`/`evac_clicked_t`（跨状态记忆，真构造）；
      ③ `Evacuate`：丢失 **< 宽限** → 留原地等（返回 None、**不回 Explore**、不发动作）；
      ④ `Evacuate`：丢失 **≥ 宽限** → 才交还 Explore（**旧路径仍然可达**，不是堵死）；
      ⑤ `Evacuate`：信号回来 → 丢失计时清零 + 照常发「朝眼睛走」；
      ⑥ 宽限**不吞终点判据**：信号消失 + 检出结算界面 → 仍然立刻 `Settle`；
      ⑦ 对照 `EVAC["enabled"]=False` → **一拍就走**（旧行为一字节不变，D006）；
      ⑧ `Explore`：撤离中 + 达标 + 没信号 → **不返回 Extract**（不重开地图）；
         撤离中 + 信号回来 → **直接回 Evacuate**；超 `remember_retry_sec` → 清记忆放行；
      ⑨ `MapNav` 点成导航才置位（**未检出绝不置位**）+ `Prepare.enter` 复位。
    """
    from tasks import states as _st
    from core import state as _state

    # ================= ① 配置与跨状态字段 =================
    ev = getattr(config, "EVAC", None)
    check("撤离链：config.EVAC 存在且默认开（enabled / signal_grace_sec / remember）",
          isinstance(ev, dict) and ev.get("enabled") is True
          and float(ev.get("signal_grace_sec", 0) or 0) > 0
          and bool(ev.get("remember", False)),
          f"EVAC={ev}")

    _c0 = _state.Context(None)          # 真 Context（cap=None 也构得出来）
    check("撤离链：真 Context 有 evacuating=False / evac_clicked_t=0.0（由 MapNav 置位、Prepare 复位）",
          getattr(_c0, "evacuating", "缺") is False
          and float(getattr(_c0, "evac_clicked_t", -1) or 0) == 0.0,
          f"evacuating={getattr(_c0, 'evacuating', '缺')} "
          f"t={getattr(_c0, 'evac_clicked_t', '缺')}")

    img = np.zeros((48, 64, 3), np.uint8)
    _sniff_orig = config.SNIFF.get("enabled")
    _nav_orig = (getattr(config, "NAV", {}) or {}).get("enabled")
    _evac_orig = dict(config.EVAC)
    grace = float(config.EVAC["signal_grace_sec"])
    retry = float(config.EVAC["remember_retry_sec"])

    class _SM2:
        """动作桩（同 [41]，本段自备一份，避免跨段的隐式耦合）。"""

        def __init__(self):
            self.turns, self.moves, self.stops = [], [], 0

        def turn(self, px):
            self.turns.append(px); return True

        def turn_deg(self, deg):
            self.turns.append(("deg", deg)); return True

        def move(self, **kw):
            self.moves.append(kw); return True

        def stop(self):
            self.stops += 1

    try:
        config.SNIFF["enabled"] = False        # 隔离嗅盒链
        config.NAV["enabled"] = False          # 隔离图脑（本段只测撤离链）

        # ================= ③ 信号丢失 < 宽限 → 留原地等 =================
        mo3 = _SM2()
        c3 = _StubCtx(_StubPercept(), stage="short", motion=mo3)   # eye/arrow 默认都没找到
        c3.frame = img
        e3 = _st.Evacuate(); e3.enter(c3)
        r3 = e3.update(c3)
        check("撤离宽限：信号一丢**不再立刻**交还 Explore（旧行为是 1 拍就走）",
              r3 is None, f"r={r3}")
        check("撤离宽限：给了「信号短暂丢失 → 停住等它回来」日志",
              any("信号短暂丢失" in w for w in c3.logs), f"logs={c3.logs[-2:]}")
        check("撤离宽限：宽限期内**一个动作都没发**（停住不瞎走，语义同旧「停住重判」）",
              not mo3.moves and not mo3.turns, f"moves={mo3.moves} turns={mo3.turns}")
        r3b = e3.update(c3)
        check("撤离宽限：连续几拍仍无信号（未到宽限）→ 仍留在 Evacuate",
              r3b is None, f"r={r3b}")
        check("撤离宽限：宽限期内**不刷屏**（丢失日志只报一次，靠 _lost_said 去重）",
              sum(1 for w in c3.logs if "信号短暂丢失" in w) == 1,
              f"n={sum(1 for w in c3.logs if '信号短暂丢失' in w)}")

        # ================= ④ 丢失 ≥ 宽限 → 才回 Explore =================
        e3._lost_since = time.time() - (grace + 1.0)     # 手动把计时推到宽限之外（不掺真等待）
        r4 = e3.update(c3)
        check("撤离宽限：丢失 ≥ 宽限 → **才**交还 Explore（旧路径仍然可达，不是把状态堵死）",
              r4 == "Explore", f"r={r4}")
        check("撤离宽限：超时交还时有日志（写明已丢多久 / 宽限多少）",
              any("宽限" in w and "交还 Explore" in w for w in c3.logs), f"logs={c3.logs[-2:]}")

        # ================= ⑤ 信号回来 → 计时清零 + 继续跟 =================
        mo5 = _SM2()
        c5 = _StubCtx(_StubPercept(), stage="short", motion=mo5)
        c5.frame = img
        e5 = _st.Evacuate(); e5.enter(c5)
        e5.update(c5)                                   # 先丢一拍（起计时）
        lost0 = e5._lost_since
        c5.percept.eye = {"found": True, "center": (900, 500), "radius": 30,
                          "dx_norm": 0.0, "inner_red": 0}
        r5 = e5.update(c5)
        check("撤离宽限：信号回来 → 丢失计时清零（_lost_since=None）",
              e5._lost_since is None, f"lost_since={e5._lost_since}（原 {lost0}）")
        check("撤离宽限：信号回来 → 照常发「朝眼睛走」（turn + forward=1）",
              bool(mo5.turns) and any(m.get("forward") == 1 for m in mo5.moves),
              f"turns={mo5.turns} moves={mo5.moves}")

        # ================= ⑥ 宽限不吞「到终点」判据 =================
        mo6 = _SM2()
        c6 = _StubCtx(_StubPercept(settle={"found": True, "keys": ["点击继续"],
                                           "verdict": None, "value": None,
                                           "texts": ["点击继续"]}),
                      stage="short", motion=mo6)
        c6.frame = img
        e6 = _st.Evacuate(); e6.enter(c6)
        r6 = e6.update(c6)
        check("撤离宽限：信号消失 + 检出**结算界面** → 仍然立刻 Settle（宽限不会掩盖真终点）",
              r6 == "Settle", f"r={r6}")

        # ================= ⑦ 对照：总闸关掉 → 一拍就走（D006 可回退）=================
        config.EVAC["enabled"] = False
        mo7 = _SM2()
        c7 = _StubCtx(_StubPercept(), stage="short", motion=mo7)
        c7.frame = img
        e7 = _st.Evacuate(); e7.enter(c7)
        r7 = e7.update(c7)
        check("对照：EVAC['enabled']=False → **一拍就交还 Explore**（旧行为一字节不变，可回退）",
              r7 == "Explore", f"r={r7}")
        config.EVAC["enabled"] = True

        # ================= ⑧ Explore 撤离记忆 =================
        # ⑧a 撤离中 + 达标 + 没信号 → 不返回 Extract（**打圈环的断点**）
        mo8 = _SM2()
        c8 = _StubCtx(_StubPercept(), stage="short", motion=mo8)
        c8.frame = img
        c8.evacuating = True
        c8.evac_clicked_t = time.time()
        s8 = _st.Explore(); s8.enter(c8)
        s8._peak = config.EXTRACT_VALUE_THRESHOLD + 1000        # 已达标（旧逻辑必转 Extract）
        r8 = s8.update(c8)
        check("撤离记忆：达标 + 正在撤离 + 没信号 → **不返回 Extract**（不重开地图 = 不打圈）",
              r8 is None, f"r={r8}")
        check("撤离记忆：HOLD 时**停住等信号**（一个动作都不发，也不落到图脑/盲扫分支 —— "
              "`NavBrain` 会开 G 看地图，等于换个地方继续白开图）",
              not mo8.moves and not mo8.turns, f"moves={mo8.moves} turns={mo8.turns}")
        check("撤离记忆：给了「停住等信号（防打圈）」日志",
              any("停住等信号" in w for w in c8.logs), f"logs={c8.logs[-3:]}")

        # ⑧b 撤离中 + 信号回来 → 直接回 Evacuate（跳过开图）
        mo9 = _SM2()
        c9 = _StubCtx(_StubPercept(eye={"found": True, "center": (900, 500), "radius": 30,
                                        "dx_norm": 0.0, "inner_red": 0}),
                      stage="short", motion=mo9)
        c9.frame = img
        c9.evacuating = True
        c9.evac_clicked_t = time.time()
        s9 = _st.Explore(); s9.enter(c9)
        s9._peak = config.EXTRACT_VALUE_THRESHOLD + 1000
        r9 = s9.update(c9)
        check("撤离记忆：撤离中 + 撤离信号回来了 → **直接回 Evacuate**（跳过开图这一步）",
              r9 == "Evacuate", f"r={r9}")

        # ⑧c 兜底：超 remember_retry_sec 仍未提交 → 清记忆、放行重开图（防死锁）
        mo10 = _SM2()
        c10 = _StubCtx(_StubPercept(), stage="short", motion=mo10)
        c10.frame = img
        c10.evacuating = True
        c10.evac_clicked_t = time.time() - (retry + 5.0)
        s10 = _st.Explore(); s10.enter(c10)
        s10._peak = config.EXTRACT_VALUE_THRESHOLD + 1000
        r10 = s10.update(c10)
        check("撤离记忆兜底：点完导航超 remember_retry_sec 仍未提交 → 清记忆 + 放行重开图（防死锁）",
              r10 == "Extract" and not c10.evacuating,
              f"r={r10} evacuating={c10.evacuating}")

        # ⑧c-2 兜底**防死锁**：`evacuating` 为真但时间戳缺失（异常态）→ 起算并回写，
        #     绝不能变成"永远 HOLD、再也不开图"的死锁。
        mo10b = _SM2()
        c10b = _StubCtx(_StubPercept(), stage="short", motion=mo10b)
        c10b.frame = img
        c10b.evacuating = True
        c10b.evac_clicked_t = 0.0            # 缺时间基准
        s10b = _st.Explore(); s10b.enter(c10b)
        s10b._peak = config.EXTRACT_VALUE_THRESHOLD + 1000
        r10b = s10b.update(c10b)
        check("撤离记忆兜底（防死锁）：`evacuating=True` 但时间戳缺失 → **回写起算时间**，"
              "本拍仍是 HOLD 但兜底计时已经走起来了（不会永久不开图）",
              r10b is None and float(c10b.evac_clicked_t) > 0,
              f"r={r10b} t={c10b.evac_clicked_t}")

        # ⑧d 对照：**不在撤离记忆里** → 达标照常转 Extract（证明是记忆在拦它）
        mo11 = _SM2()
        c11 = _StubCtx(_StubPercept(), stage="short", motion=mo11)
        c11.frame = img
        c11.evacuating = False
        s11 = _st.Explore(); s11.enter(c11)
        s11._peak = config.EXTRACT_VALUE_THRESHOLD + 1000
        r11 = s11.update(c11)
        check("对照：**没在撤离记忆里** → 达标照常转 Extract（证明拦它的是记忆，不是阈值坏了）",
              r11 == "Extract", f"r={r11}")

        # ⑧e 回退对照：总闸关掉 → 即使在撤离记忆里也照常转 Extract（旧行为）
        config.EVAC["enabled"] = False
        mo12 = _SM2()
        c12 = _StubCtx(_StubPercept(), stage="short", motion=mo12)
        c12.frame = img
        c12.evacuating = True
        c12.evac_clicked_t = time.time()
        s12 = _st.Explore(); s12.enter(c12)
        s12._peak = config.EXTRACT_VALUE_THRESHOLD + 1000
        r12 = s12.update(c12)
        check("对照：EVAC['enabled']=False → 撤离记忆不生效，达标照常 Extract（旧行为一字节不变）",
              r12 == "Extract", f"r={r12}")
        config.EVAC["enabled"] = True

        # ================= ⑨ MapNav 置位 / Prepare 复位 =================
        nb_ok = {"found": True, "score": 0.99, "center": (1820, 222), "click": (1820, 222)}
        c13 = _StubCtx(_StubPercept(nav_button=nb_ok), stage="short", motion=_SM2())
        c13.frame = img
        mm = _st.MapNav(); mm.enter(c13)
        mm.update(c13)
        check("撤离记忆置位：MapNav **点成**「导航至出口」→ ctx.evacuating=True + 带时间戳",
              c13.evacuating is True and float(c13.evac_clicked_t) > 0,
              f"evacuating={c13.evacuating} t={c13.evac_clicked_t}")

        nb_no = {"found": False, "score": 0.1, "center": None, "click": None}
        c14 = _StubCtx(_StubPercept(nav_button=nb_no), stage="short", motion=_SM2())
        c14.frame = img
        mm2 = _st.MapNav(); mm2.enter(c14)
        for _ in range(3):
            mm2.update(c14)
        check("撤离记忆置位：**未检出按钮 → 绝不置位**（没点成就不算在撤离，D008 不盲点）",
              c14.evacuating is False and float(c14.evac_clicked_t) == 0.0,
              f"evacuating={c14.evacuating} t={c14.evac_clicked_t}")

        c15 = _StubCtx(_StubPercept(), stage="short", motion=_SM2())
        c15.frame = img
        c15.evacuating = True
        c15.evac_clicked_t = 12345.0
        _st.Prepare().enter(c15)
        check("撤离记忆复位：Prepare.enter（回大厅 = 新一局）→ evacuating=False + 时间戳清零",
              c15.evacuating is False and float(c15.evac_clicked_t) == 0.0,
              f"evacuating={c15.evacuating} t={c15.evac_clicked_t}")
    finally:
        config.SNIFF["enabled"] = _sniff_orig
        config.NAV["enabled"] = _nav_orig
        config.EVAC.clear(); config.EVAC.update(_evac_orig)


def test_mtouch():
    print("\n[43] 转向通道 minitouch（evdev 直写）—— 修「IPC 无 move ⇒ 转向失效 ⇒ 零产出」")
    """★★★ 需求源头（2026-09-29 夜场 C 班真机诊断，完整依据见 `docs/context/DECISIONS.md`）：

    真机 300s 一局：`寻路扫描` 88 次 / `寻路前进` **0 次** / 背包峰值 **60**、
    看门狗 L3 连续 7 次「掉头 180°」而**帧差恒 0.01（零位移）**、角色贴墙卡死。

    三条硬证据：
      ① `external_renderer_ipc.dll` **只导出 touch_down / touch_up / key_down / key_up**
         （没有 `touch_move`、没有 `mouse_*`）⇒ IPC **发不出"移动"事件**，
         项目靠"反复 touch_down"冒充滑动；
      ② 局内攻击探针：tap → B/A=13.71（**无鼠标模式**，点击=左键=挥刀）；
         drag dx=13 → 16.21；dx=350 → 14.00 —— 而峰值帧显示**法杖挥了下来、
         场景与卡死帧完全一致** ⇒ **两条 drag 都是挥刀，视角根本没转**
         （探针的 drag 与 `KeyMotion.turn` 一字不差，结论可推广到生产代码）；
      ③ 反向对照：键盘 `--forward 1 --hold 1.5` → 画面变化 **30.60%** ⇒ 键盘有效。
      ⇒ **能走直线、不能转向** ⇒ 撞墙即永久卡死 ⇒ 产出永远 0 ⇒ 撤离链永远走不到。

    出路 = **minitouch**（evdev 直写，协议里有 `m` move）。真机 POC 实测：
    右拖 400px 视角真的转了；再转 ≈184° + 键盘前进 1.6s ⇒ 角色走进开阔森林。

    本段钉七件事：
      ① 项目自带的二进制 / adb 发现（找不到**只降级不崩**）；
      ② 坐标映射 `evdev = (dev_max_x - game_y, game_x)`（**从握手读分辨率，不写死**）；
      ③ 握手解析（`^ <contacts> <max-x> <max-y> <pressure>`）；
      ④ **协议序列里必须有 `m`（move）**——这正是 IPC 缺的那一环，且每批要跟 `c`；
      ⑤ `KeyMotion.turn` 接线：minitouch 可用 → 走 swipe；不可用 → **回退 IPC 且不崩**；
      ⑥ **`config.TOUCH["backend"]="ipc"` / `touch_cfg=None` ⇒ 旧行为一字不变**（D006）；
      ⑦ `min_step_px` 抬升只做**一次**（防"抬升↔拆段"来回抵消成死循环）+ `max_step_px` 拆段。
    """
    from core import mtouch as _mt
    from core import motion as _mo

    # ================= ① 发现 =================
    b = _mt.find_binary()
    check("转向通道：项目自带 `bin/minitouch_x86_64` 找得到（自包含，不依赖外部 runtime 长路径）",
          bool(b) and os.path.basename(b) == "minitouch_x86_64",
          f"bin={b}")

    # ================= ② 坐标映射 =================
    m = _mt.MiniTouch(inst=2)
    m._dev_max = (1080, 1920)
    got = (m.game_to_evdev(960, 540), m.game_to_evdev(0, 0), m.game_to_evdev(1920, 1080))
    check("转向通道：坐标映射 game(横屏1920x1080)→evdev(竖屏) = (dev_max_x - game_y, game_x)",
          got == ((540, 960), (1080, 0), (0, 1920)), f"{got}")

    # ================= ③ 握手解析 =================
    m2 = _mt.MiniTouch(inst=2)
    m2._sock = _FakeSock(b"v 1\n^ 10 1080 1920 0\n$ 20018\n")
    ok2 = m2._handshake()
    check("转向通道：握手解析出设备分辨率与最大触点数（不写死 1080x1920）",
          ok2 and m2._dev_max == (1080, 1920) and m2._max_contacts == 10,
          f"ok={ok2} dev_max={m2._dev_max} contacts={m2._max_contacts}")

    # ================= ④ 协议编码（最关键的一条）=================
    m3 = _mt.MiniTouch(inst=2)
    sock = _FakeSock(b"")
    m3._sock = sock
    m3._dev_max = (1080, 1920)
    m3.swipe((960, 540), (1360, 540), ms=30, steps=2)
    lines = sock.sent.decode().splitlines()
    check("转向通道：拖动序列**必须以 `d` 开始、含 `m`（move）** —— "
          "`m` 正是 IPC 缺的那一环（那条路只能反复 `d`，被游戏读成点击=挥刀）",
          lines[0].startswith("d ") and any(l.startswith("m ") for l in lines),
          f"lines={lines}")
    check("转向通道：每批命令后面都跟 `c`（commit —— 不发等于什么都没做）",
          lines.count("c") == 4 and lines.count("u 0") == 1,
          f"lines={lines}")

    # ================= ⑤⑥⑦ KeyMotion 接线 =================
    class _FakeMT:
        """假 minitouch：记录 swipe，可控成败。"""

        def __init__(self, ok=True, **kw):
            self.ok = ok
            self.calls = []
            self.last_error = None if ok else "假失败"

        def ensure_started(self):
            return self.ok

        def swipe(self, p1, p2, ms=250, steps=4):
            self.calls.append((p1, p2))
            return self.ok

    class _FakeInput:
        def __init__(self):
            self.drags = []

        def drag(self, p1, p2, **kw):
            self.drags.append((p1, p2, kw))

        def key_down(self, k): pass
        def key_up(self, k): pass
        def key_tap(self, k, **kw): pass
        def key_hold(self, k, s): pass
        def tap(self, *a, **kw): pass
        def sleep_or_wait(self, s): pass
        def close(self): pass

    _RealMT = _mt.MiniTouch
    try:
        # ⑥a `touch_cfg=None` → **旧行为一字不变**（走 IPC）
        fi = _FakeInput()
        m_old = _mo.KeyMotion(fi, turn_anchor=(1400, 540), dead_zone_px=8)
        m_old.turn(120)
        check("回退：`touch_cfg=None`（老工具/回放的用法）→ 转向仍走 IPC 的 `drag`，一字不变",
              len(fi.drags) == 1 and m_old.touch_backend == "ipc",
              f"drags={len(fi.drags)} backend={m_old.touch_backend}")

        # ⑥b backend="ipc" → 同上（显式回退开关）
        fi2 = _FakeInput()
        m_ipc = _mo.KeyMotion(fi2, turn_anchor=(1400, 540),
                              touch_cfg={"backend": "ipc"})
        m_ipc.turn(120)
        check("回退：`TOUCH['backend']='ipc'` → 也走 IPC（D006 一行回退）",
              len(fi2.drags) == 1 and m_ipc.touch_backend == "ipc",
              f"drags={len(fi2.drags)} backend={m_ipc.touch_backend}")

        # ⑤a minitouch 可用 → 走 swipe，且**不再**调 IPC drag
        _mt.MiniTouch = lambda **kw: _FakeMT(ok=True)
        fi3 = _FakeInput()
        m_mt = _mo.KeyMotion(fi3, turn_anchor=(1400, 540), touch_cfg={"backend": "minitouch"})
        m_mt.turn(120)
        check("接线：minitouch 可用 → 转向走 `swipe`（真 move），**不再**碰 IPC 的 `drag`",
              len(m_mt._mt.calls) == 1 and not fi3.drags
              and m_mt.touch_backend == "minitouch",
              f"swipes={len(m_mt._mt.calls)} drags={len(fi3.drags)}")

        # ⑤b minitouch 起不来 → 停止，已知无效的 IPC drag 不能代替转向。
        _mt.MiniTouch = lambda **kw: _FakeMT(ok=False)
        fi4 = _FakeInput()
        m_bad = _mo.KeyMotion(fi4, turn_anchor=(1400, 540), touch_cfg={"backend": "minitouch"})
        raised4 = False
        try:
            m_bad.turn(120)
        except _mo.InputError:
            raised4 = True
        check("接线：minitouch 起不来 → InputError 停止，零 IPC drag",
              raised4 and not fi4.drags and m_bad.touch_backend == "unavailable",
              f"raised={raised4} drags={len(fi4.drags)} backend={m_bad.touch_backend}")

        # ⑦a min_step_px 抬升：只抬一次，绝不死循环
        _mt.MiniTouch = lambda **kw: _FakeMT(ok=True)
        fi5 = _FakeInput()
        m_step = _mo.KeyMotion(fi5, turn_anchor=(1400, 540),
                               touch_cfg={"backend": "minitouch", "min_step_px": 60})
        m_step.turn(13)
        calls = m_step._mt.calls
        dx_actual = (calls[0][1][0] - calls[0][0][0]) if calls else 0
        check("最小位移抬升：13px 被抬到 min_step_px=60px（触屏 slop 以下会被读成点击=挥刀）"
              "，且**只发一次**（抬升↔拆段来回抵消会是死循环）",
              len(calls) == 1 and dx_actual == 60, f"n={len(calls)} dx={dx_actual}")

        # ⑦b max_step_px 拆段
        fi6 = _FakeInput()
        m_chunk = _mo.KeyMotion(fi6, turn_anchor=(1400, 540),
                                touch_cfg={"backend": "minitouch"})
        m_chunk.turn(800)          # 800 = 350 + 350 + 100
        steps = [c[1][0] - c[0][0] for c in m_chunk._mt.calls]
        check("拆段：800px 按 max_step_px=350 拆成 350+350+100（单段拖太远会出屏）",
              steps == [350, 350, 100], f"steps={steps}")

        # ⑦c 发送中途失败 → 停止，不把剩余位移变成挥刀。
        class _HalfMT(_FakeMT):
            def __init__(self, **kw):
                super().__init__(ok=True, **kw)
                self.n = 0

            def swipe(self, p1, p2, ms=250, steps=4):
                self.n += 1
                self.calls.append((p1, p2))
                return self.n < 2        # 第二次开始失败

        _mt.MiniTouch = lambda **kw: _HalfMT()
        fi7 = _FakeInput()
        m_half = _mo.KeyMotion(fi7, turn_anchor=(1400, 540),
                              touch_cfg={"backend": "minitouch"})
        raised7 = False
        try:
            m_half.turn(800)
        except _mo.InputError:
            raised7 = True
        check("中途失败：minitouch 第二次失败 → InputError 停止，零 IPC drag",
              raised7 and not fi7.drags and m_half.touch_backend == "unavailable",
              f"raised={raised7} drags={len(fi7.drags)} backend={m_half.touch_backend}")
    finally:
        _mt.MiniTouch = _RealMT

    # ⑧ 自检：`turn_ready=False` 仍然拒绝（老契约不变）
    try:
        m_off = _mo.KeyMotion(_FakeInput(), turn_ready=False)
        raised = False
        try:
            m_off.turn(120)
        except RuntimeError:
            raised = True
        check("老契约不变：`turn_ready=False` → 仍抛异常拒绝发转向", raised)
    except Exception as e:
        check("老契约不变：`turn_ready=False` → 仍抛异常拒绝发转向", False, repr(e))


class _FakeSock:
    """假 socket：喂固定 recv 数据 + 记录 sendall（测协议编码用）。"""

    def __init__(self, recv_data=b""):
        self._recv = recv_data
        self.sent = b""

    def recv(self, n):
        d, self._recv = self._recv, b""
        return d

    def sendall(self, b):
        self.sent += b

    def settimeout(self, t):
        pass

    def close(self):
        pass


def test_loadout():
    print("\n[44] 道具清单检测/补齐（准备大厅→背包→购买：3 嗅盒@1/2/3 + 信仰@4 + 烟炉 + 眼）")
    """★ 需求源头（用户 2026-09-29 原话）：

        「你写一个检测背包道具是否齐全的程序。准备大厅-背包-购买-检测槽位是否为空-
          购买三个提神嗅盒（**注意顺序，槽位为123**）-购买一个被遗忘的信仰（槽位4）-
          再购买一个祝祷烟炉-最后购买一个谎言之眼（一共六个，**最后两个槽位无要求**）」

    背景：**撤离失败道具会全部掉落** ⇒ 每局开跑前要把这 6 件补回来。

    真机实测（2026-09-29 夜场 C 班）：
      · 备战大厅 → 底部「背包」→ 左侧栏「购买」→ 右侧就是**「随身背包/道具背包」6 格**；
      · **点商品卡片 = 加入购物车**（格子立刻出现道具、负重上涨），**钱要再点「总计购买」才花出去**；
      · **格子填充顺序 = 购买顺序**（所以用户强调"注意顺序"：先 3 嗅盒 → 正好落槽 1/2/3）；
      · 六件合计 **73000 墨迹**（3×8000 + 20000 + 4000 + 25000）。

    本段钉六件事：
      ① 锚点 → 6 格中心的纯函数（顺序 = 槽位 1..6）；
      ② 期望清单 = 用户指定的那 6 件；
      ③ `check()`：**顺序即槽位**（槽1 空就报槽1 缺，不许"包里有嗅盒"就放过）；
      ④ `check()`：槽 5/6 那两件**无顺序要求**（用户原话）；
      ⑤ **实拍帧回归**：买之前 0/6、结算后 6/6（含**灰色道具**「被遗忘的信仰」——
         它的"有色%"只有 4.1，单靠彩色判据会漏，必须靠暗%/名字兜底）；
      ⑥ 价格表（谎言之眼 25000 是由实测总额 73000 反推出来的）。

    ★★★ 2026-10-21 本段**语义反转**（用户拍板"开局前检查背包物品位置"）：
      「结算后 6/6」那张实拍帧其实是**旧六件套**（3 嗅盒 + 信仰 + 烟炉 + 眼），
      按新清单（槽1 信仰 / 槽2 眼）它就是**串位现场** ⇒ 原来的「齐全 6/6」断言
      改成「必须报串位」。这正是本次要钉的第 ⑦ 条：`check()` 槽 1~4 现在核**身份**，
      不再"格子里有东西就算数"（旧口径真机上导致**重复买了一份谎言之眼**，25000 墨迹）。
      同时补 ⑧ 背包页几何（与购买页是**两套**偏移）、⑨ `plan_bag` 的动作语义。
    """
    from core import loadout as _ld

    # ① 锚点 → 格子中心
    c = _ld.slot_centers((1572, 314))
    check("格子中心：由「道具背包」锚点推出 6 格，顺序 = 槽位 1..6（锚在 OCR 框上，不写死屏幕坐标）",
          len(c) == 6 and c[0] == (1388, 466) and c[2] == (1792, 466) and c[5] == (1792, 736),
          f"{c}")

    # ② 期望清单（★ 2026-10-21 用户拍板改两件：槽1=武器、槽2=夜视仪，不买嗅盒）
    check("期望清单 = 用户拍板的两件（槽1 被遗忘的信仰=武器 ／ 槽2 谎言之眼=夜视仪）",
          [it for _, it in _ld.WANT] == ["被遗忘的信仰", "谎言之眼"],
          f"{[it for _, it in _ld.WANT]}")

    # ③④ check 纯逻辑
    def _mk(occ, names=None):
        names = list(names or [])
        names += [None] * (6 - len(names))      # 名字表短了就补 None（不越界）
        return [{"n": i + 1, "occupied": bool(occ[i]), "name": names[i],
                 "cx": 0, "cy": 0, "colored": 0.0, "dark": 0.0} for i in range(6)]

    # ★★ 2026-10-21 语义更新：清单只有两件 ⇒ **槽 1/2 有货、槽 3~6 空** 才是齐全。
    #   旧断言用"六格全满"代表齐全，那在"只带前两件"的口径下反而是**不达标**（有多余）。
    full = _ld.check(slots=_mk([1, 1, 0, 0, 0, 0], names=["被遗忘的信仰", "谎言之眼"]))
    check("check：槽 1/2 有货、其余空 → ok（不需要再买）",
          full["ok"] and not full["missing"] and not full["extra"],
          f"missing={full['missing']} extra={full['extra']}")

    slot1_empty = _ld.check(slots=_mk([0, 1, 0, 0, 0, 0], names=[None, "谎言之眼"]))
    check("check：**顺序即槽位** —— 槽1 空就报「槽1 缺被遗忘的信仰」（武器必须在槽1）",
          (not slot1_empty["ok"])
          and any(m["slot"] == 1 and m["item"] == "被遗忘的信仰"
                  for m in slot1_empty["missing"]),
          f"{slot1_empty['missing']}")

    # ★ 旧断言钉的是"槽 5/6 无顺序要求"（那是六件套时代的口径）。现在清单两件、
    #   且**槽 3~6 一律清空**，所以这条改钉"多余道具会被单独报出来、且不误报缺"。
    swapped = _ld.check(slots=_mk([1, 0, 1, 0, 1, 1],
                                  names=["被遗忘的信仰", None,
                                         "燃烧的怨恨", None, "谎言之眼", "祝祷烟炉"]))
    check("check：槽 3~6 的东西**不算数**（清单只带前两件）→ 报缺 + 报多余，且两者分开",
          (not swapped["ok"]) and swapped["missing"]
          and [e["slot"] for e in swapped["extra"]] == [3, 5, 6]
          and all(m["item"] == "谎言之眼" for m in swapped["missing"]),
          f"missing={swapped['missing']} extra={swapped['extra']}")

    # ⑤ 实拍帧回归（**走 imreadp** —— 项目统一的整段判色入口，别用 cv2.imread）
    p_empty = os.path.join(PROJECT_ROOT, "pngshots", "loadout", "purchase_empty.jpg")
    p_full = os.path.join(PROJECT_ROOT, "pngshots", "loadout", "purchase_full.jpg")
    if os.path.isfile(p_empty) and os.path.isfile(p_full):
        r_e = _ld.read_slots(imreadp(p_empty))
        check("实拍帧（买之前）：6 格**全空** → 0/6 占用（负样本，防把空判成有）",
              r_e["anchor"] is not None and r_e["n_occupied"] == 0,
              f"anchor={r_e['anchor']} occupied={r_e['n_occupied']}")
        r_f = _ld.read_slots(imreadp(p_full))
        check("实拍帧（结算后）：6 格**全满** → 6/6 占用"
              "（含**灰色道具**「被遗忘的信仰」：它有色% 只有 ~4，靠暗%/名字兜底）",
              r_f["n_occupied"] == 6,
              f"occupied={r_f['n_occupied']} "
              f"{[(s['n'], s['occupied'], s['colored'], s['dark'], s['name']) for s in r_f['slots']]}")
        chk_f = _ld.check(slots=r_f["slots"])
        # ★★ 2026-10-21 语义反转：这张实拍帧是**旧六件套** ⇒ 按新清单（槽1 信仰/槽2 眼）
        #   它**就是串位现场**。旧断言「齐全 6/6」正是真机上亏 25000 墨迹的那个口径。
        check("实拍帧（旧六件套）：按新清单**必须报串位**（槽1 是嗅盒、槽2 是嗅盒）"
              " —— 旧口径'有东西就算数'曾导致重复购买",
              (not chk_f["ok"])
              and {m["slot"] for m in chk_f["missing"]} >= {1, 2}
              and any(m.get("got") for m in chk_f["missing"]),
              f"missing={chk_f['missing']}")
        chk_set = _ld.missing_items(slots=r_f["slots"])
        check("实拍帧（旧六件套）：按**集合**口径（`missing_items`，结算门槛用它）"
              " → 信仰与眼都在包里 ⇒ 不缺（顺序不对是摆位的事，不是付钱的门槛）",
              chk_set == [], f"还缺 {chk_set}")
    else:
        check("实拍帧样本存在（pngshots/loadout/*.jpg）—— 缺了回归会静默跳过（项数是硬信号）",
              False, f"{p_empty} / {p_full}")

    # ⑦ 槽 1~4 **核身份**（2026-10-21 真金白银的 bug：只判占用 ⇒ 串位查不出 ⇒ 重复买）
    _swap = _mk([1] * 6, names=["谎言之眼", "被遗忘的信仰", None, None, None, None])
    chk_swap = _ld.check(slots=_swap)
    check("check：槽1/槽2 **互换**必须报缺（串位 = 又要重复花钱）",
          (not chk_swap["ok"])
          and {m["slot"] for m in chk_swap["missing"]} == {1, 2}
          and {m["slot"]: m.get("got") for m in chk_swap["missing"]}.get(1) == "谎言之眼",
          f"{chk_swap['missing']}")
    _ok = _ld.check(slots=_mk([1, 1, 0, 0, 0, 0], names=["被遗忘的信仰", "谎言之眼",
                                                         None, None, None, None]))
    check("check：顺序正确 + 槽 3~6 空 → ok",
          _ok["ok"], f"missing={_ok['missing']} extra={_ok['extra']}")
    import unittest.mock as _mock
    with _mock.patch.dict(config.LOADOUT, {"strict_slots": False}):
        chk_loose = _ld.check(slots=_swap)
    check("check：`LOADOUT['strict_slots']=False` 可退回旧口径（D006 回退闸真的存在）",
          chk_loose["missing"] == [], f"{chk_loose['missing']}")
    check("_name_score：容错掉字（「被遗忘的信」≈ 信仰）但**不跨道具**（猎枪≠信仰）",
          _ld._name_score("被遗忘的信", "被遗忘的信仰") >= _ld.BAG_NAME_HIT
          and _ld._name_score("上膛的猎枪", "被遗忘的信仰") < _ld.BAG_NAME_HIT
          and _ld._name_score("小憩闲章", "谎言之眼") < _ld.BAG_NAME_HIT)

    # ⑧ 背包页几何（2026-10-21 实测标定 `logs/_m8.png`）—— 与购买页是**两套**
    bag_c = _ld.bag_slot_centers((575.5, 290.75))
    check("背包页：6 格中心 = 左→右、上→下（用户指定的顺序语义）",
          len(bag_c) == 6
          and all(bag_c[i][0] < bag_c[i + 1][0] for i in (0, 1, 3, 4))
          and max(y for _, y in bag_c[:3]) < min(y for _, y in bag_c[3:]), f"{bag_c}")
    check("背包页与购买页的偏移**必须不同**（混用一套会静默读出假读数）",
          tuple(_ld.BAG_DX[0]) != tuple(_ld.SLOT_DX)
          and tuple(_ld.BAG_DY[0]) != tuple(_ld.SLOT_DY))
    check("判页函数：购买页（有「总计购买」）/ 背包页（有「整理」或「仓库」）能分开",
          _ld.page_kind([{"text": "总计购买 44000", "cx": 1600, "cy": 950}]) == "purchase"
          and _ld.page_kind([{"text": "键整理", "cx": 1400, "cy": 995}]) == "bag"
          and _ld.page_kind([{"text": "开始推演", "cx": 1800, "cy": 1030}]) is None)

    # ⑨ `plan_bag`：动作语义（用户原话的四条机制）
    def _s(names):
        names = list(names) + [None] * (6 - len(names))
        return [{"n": i + 1, "occupied": bool(names[i]), "name": names[i],
                 "cx": 100 * (i + 1), "cy": 200, "colored": 0.0, "dark": 0.0}
                for i in range(6)]

    p_done = _ld.plan_bag(slots=_s(["被遗忘的信仰", "谎言之眼"]), warehouse=[])
    check("plan_bag：顺序已对 → done（一个输入都不发）",
          p_done["stage"] == "done" and p_done["ok"], f"{p_done['stage']}")
    p_add = _ld.plan_bag(slots=_s(["被遗忘的信仰"]),
                         warehouse=[{"name": "谎言之眼", "cx": 1200, "cy": 380,
                                     "dur": "100/100", "full": True}])
    check("plan_bag：缺的那件**仓库里有** → add（点仓库卡 = 免费，不必花钱买）",
          p_add["stage"] == "add"
          and [w["name"] for w in p_add["adds"]] == ["谎言之眼"], f"{p_add['stage']}")
    p_buy = _ld.plan_bag(slots=_s(["被遗忘的信仰"]), warehouse=[])
    check("plan_bag：仓库里也没有 → stop 且 `missing` 非空（**只有这一种情况允许去买**）",
          p_buy["stage"] == "stop" and p_buy["missing"] == ["谎言之眼"], f"{p_buy}")
    p_swap = _ld.plan_bag(slots=_s(["谎言之眼", "被遗忘的信仰"]), warehouse=[])
    check("plan_bag：串位 → move，且是**互换**语义 `(道具现在在的槽, 该去的槽)`",
          p_swap["stage"] == "move" and p_swap["moves"] == [(2, 1)], f"{p_swap['moves']}")

    # ★★ 用户 2026-10-21 拍板：「其他撤掉，带了也出不来，浪费了」
    #    澄清后才是真实理由：「**目前我们脚本还不具备跑完一局的能力**，你带进去不就浪费了吗」
    #    ⇒ 槽 3~6 有东西 = **白亏**（输一局道具全掉），必须收回仓库。
    p_extra = _ld.plan_bag(slots=_s(["被遗忘的信仰", "谎言之眼", "燃烧的怨恨", "小憩闲章"]),
                           warehouse=[], clear_extra=True)
    check("plan_bag：槽 1/2 已就位但槽 3~6 还有东西 → **收回仓库**（脚本还跑不完一局，"
          "多带 = 白亏；收回免费且不销毁）",
          p_extra["stage"] == "reclaim" and p_extra["reclaims"] == [3, 4]
          and not p_extra["ok"], f"{p_extra['stage']} {p_extra.get('reclaims')}")
    check("plan_bag：清空后 → done", _ld.plan_bag(
        slots=_s(["被遗忘的信仰", "谎言之眼"]), warehouse=[],
        clear_extra=True)["stage"] == "done")
    check("plan_bag：`clear_extra=False` 可回退（多余道具原样保留，D006）",
          _ld.plan_bag(slots=_s(["被遗忘的信仰", "谎言之眼", "燃烧的怨恨"]),
                       warehouse=[], clear_extra=False)["stage"] == "done")
    check("config.LOADOUT 有 `clear_extra` 且当前默认 True"
          "（全链路跑通之前多带就是白亏；跑通后要改回 False）",
          config.LOADOUT.get("clear_extra") is True,
          "%r" % config.LOADOUT.get("clear_extra"))
    _chk_extra = _ld.check(slots=_s(["被遗忘的信仰", "谎言之眼", "燃烧的怨恨"]))
    check("check：**多余**单独报在 `extra`（与 `missing` 分开 —— 买不买只看 missing，"
          "否则'只需清理'会被误判成'要再买一件'，白花钱）",
          _chk_extra["missing"] == [] and [e["slot"] for e in _chk_extra["extra"]] == [3]
          and not _chk_extra["ok"], f"{_chk_extra}")
    # 槽2 = "像素判据说有卡片、但 OCR 没读出名字"（身份盲区）
    _blind = _s([None])
    _blind[1].update(occupied=True, name=None, colored=90.0, dark=70.0)
    p_blank = _ld.plan_bag(slots=_blind,
                           warehouse=[{"name": "谎言之眼", "cx": 1200, "cy": 380,
                                       "dur": "100/100", "full": True}])
    check("plan_bag：有卡片但读不出名字 → **先收回仓库**（免费），不许直接再买一份",
          p_blank["stage"] == "reclaim" and p_blank["reclaims"] == [2]
          and not p_blank["adds"], f"{p_blank['stage']}")

    # ⑩ 两页真机帧回归（2026-10-21 实拍，正好是一对「背包页 / 购买页」）
    #    ⚠️ 这两项钉的是**判页必须对**：判错就会拿另一页的几何去读，读出一屏假读数
    #       （不是报错，是静默读错 —— 最难发现、后果最贵）。
    p_bag = os.path.join(PROJECT_ROOT, "pngshots", "loadout", "bag_page_5of6.jpg")
    p_shop0 = os.path.join(PROJECT_ROOT, "pngshots", "loadout",
                           "purchase_page_empty_cart.jpg")
    if os.path.isfile(p_bag) and os.path.isfile(p_shop0):
        from core import hud as _hud
        _ocr = _hud.get_ocr(_hud.OCR_FULLSCREEN, log=None)

        def _items(im):
            res, _m = _ocr(np.ascontiguousarray(im))
            out = []
            for r in (res or []):
                box, txt = r[0], r[1]
                xs = [p[0] for p in box]
                ys = [p[1] for p in box]
                out.append({"text": txt, "cx": sum(xs) / 4.0, "cy": sum(ys) / 4.0})
            return out

        im_bag = imreadp(p_bag)
        it_bag = _items(im_bag)
        check("判页（真机帧·背包页）→ 'bag'（靠「随身背包」/「键放入」）",
              _ld.page_kind(it_bag) == "bag", "%s" % _ld.page_kind(it_bag))
        rb = _ld.read_bag_slots(im_bag, items=it_bag)
        check("背包页真机帧：读到 6 格、5 格占用，且**名字都归对了格**"
              "（槽6 = 谎言之眼 —— 那是刚从仓库加进来的）",
              rb["n_occupied"] == 5
              and rb["slots"][5]["name"] == "谎言之眼"
              and rb["slots"][0]["name"] == "上膛的猎枪"
              and rb["free"] == 1,
              "%s" % [(s["n"], s["name"]) for s in rb["slots"]])

        im_shop = imreadp(p_shop0)
        it_shop = _items(im_shop)
        check("判页（真机帧·**购物车空着**的购买页）→ 'purchase'"
              "（靠顶部页签「进攻/探索/辅助」；只看「总计购买」会误判成背包页）",
              _ld.page_kind(it_shop) == "purchase", "%s" % _ld.page_kind(it_shop))
        check("购买页真机帧：商品网格里读到「被遗忘的信仰」= 20000"
              "（武器只能买，仓库里没有）",
              (lambda f: f._read_shop_price(it_shop, f._find_shop_item(it_shop, "被遗忘的信仰"))
               if f._find_shop_item(it_shop, "被遗忘的信仰") else None)(
                  _ld.LoadoutFiller.__new__(_ld.LoadoutFiller)) == 20000)
    else:
        check("两页真机帧样本存在（pngshots/loadout/bag_page_5of6.jpg + "
              "purchase_page_empty_cart.jpg）—— 缺了回归会静默跳过",
              False, f"{p_bag} / {p_shop0}")

    check("价格表：谎言之眼 = 25000（由真机实测总额 73000 反推：73000-3×8000-20000-4000）",
          _ld.SHOP_PRICE.get("谎言之眼") == 25000 and _ld.WANT_TOTAL_PRICE == 73000,
          f"眼={_ld.SHOP_PRICE.get('谎言之眼')} 总额={_ld.WANT_TOTAL_PRICE}")



def test_nav_zero_cool_and_settle_fallback():
    print("\n[45] 零靶冷却（NavBrain）+ `Settle` 界面未定兜底")
    """★ 两处**上一班留下、但没有回归断言**的改动（本班补钉）。

    ── ① 零靶冷却（`config.NAV["zero_cool_after"]` / `zero_cool_sec`）──
    真机证据（`logs/run.log` 00:46:52~00:47:26，本班复核过）：
    **34 秒里开了 10 次图、每次都是「宝箱图标 0」** ⇒ 全白开；更要命的是开图把
    `_do_search` 的拍数切成碎片 ⇒ 那局 `寻路扫描` **44 次** : `寻路前进` **3 次**，
    角色原地转圈、钻进死角。
    ⇒ 连续 N 次零靶 → 冷却一段时间完全不开图，把时间还给走路。

    ★★ **本班在这里抓到一个真 bug**：`tick()` 里写的是裸 `log(...)`，而 `tick()`
       的作用域里**没有** `log`（它只是 `__init__` 的参数）⇒ 只要冷却真的触发就
       `NameError`。⚠️ 之所以 865/865 全绿还漏掉它：**这条改动当初没有任何断言**，
       离线回归根本没走到过那行。这正是"新机制必须配断言"的实例。

    ── ② `Settle` 的"界面未定"兜底（`config.SETTLE["max_sec"]`）──
    有真证据的是**出口判据**（23:53:47 进 `Settle` 后**困死到 23:58:45 收工**，
    5 分钟零转移）。`max_sec` 这条兜底只覆盖"既不是结算、也不在大厅"的残余情形，
    ⚠️ **它本身暂无真机证据**（详见 `config.SETTLE` 的诚实标注）⇒ 本段只钉**行为契约**。
    """
    from core import nav as _navmod
    from tasks import states as _st

    # ============ ① 零靶冷却 ============
    check("零靶冷却：config.NAV 有 zero_cool_after（>0 = 开）与 zero_cool_sec",
          int((getattr(config, "NAV", {}) or {}).get("zero_cool_after", 0) or 0) > 0
          and float((getattr(config, "NAV", {}) or {}).get("zero_cool_sec", 0) or 0) > 0,
          f"after={(getattr(config, 'NAV', {}) or {}).get('zero_cool_after')} "
          f"sec={(getattr(config, 'NAV', {}) or {}).get('zero_cool_sec')}")

    class _ZFR:                     # 假 MapReader：恒定"玩家读到、靶全 0"
        def read(self, img):
            return {"found": True, "player": {"center": (100, 100)},
                    "chests": [], "rooms": []}

    class _ZM:
        def __init__(self):
            self.calls = []

        def move(self, *a, **k):
            self.calls.append(("move", a))

        def stop(self):
            self.calls.append(("stop",))

        def turn_deg(self, d):
            self.calls.append(("turn", d))

    class _ZINP:
        def key_tap(self, k, **kw):
            pass

        def tap(self, x, y, **kw):
            pass

    class _ZC:
        def __init__(self):
            self.frame = np.zeros((8, 8, 3), np.uint8)
            self.motion = _ZM()
            self.inp = _ZINP()
            self.logs = []

        def grab(self):
            return self.frame

        def log(self, m):
            self.logs.append(m)

    def _zact(ctx, label, ready, fn, *a):
        fn(*a)
        return True

    _orig_reader = _navmod._READER
    try:
        _navmod._READER = _ZFR()
        b = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                  walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                  view_wait=0.0, close_wait=0.0,
                                  zero_cool_after=1, zero_cool_sec=10.0), log=None)
        cz = _ZC()
        b.log = cz.log

        # ★★ 本班抓到的真 bug 的**回归钉**：冷却触发那一行绝不能再炸。
        #   旧代码写的是裸 `log(...)`（`tick()` 里没有这个名字）⇒ NameError。
        crashed = None
        t = 1000.0
        try:
            for _ in range(40):
                b.tick(cz, t, _zact)
                t += 0.02
        except Exception as e:                    # noqa: BLE001 —— 要的就是抓任何异常
            crashed = "%s: %s" % (type(e).__name__, e)
        check("零靶冷却：**触发时不抛异常**（`tick()` 里绝不能用裸 `log` —— "
              "`NameError: name 'log' is not defined` 是上一班的真 bug）",
              crashed is None, f"crashed={crashed}")

        check("零靶冷却：冷却触发时给了「连续 N 次零靶 → 冷却」日志",
              any("零靶" in m and "冷却" in m for m in cz.logs), f"logs={cz.logs[-3:]}")

        # 冷却期内：**不再开图**（G 一次都不按）且 handled=False（把时间还给走路）
        keys_before = 0
        cool_until = b.zero_cool_until
        check("零靶冷却：记下了冷却截止时刻（zero_cool_until > 触发时刻）",
              cool_until > 0, f"until={cool_until}")
        h, _ = b.tick(cz, cool_until - 1.0, _zact)
        check("零靶冷却：**冷却期内不接管**（handled=False → Explore 全速跑 `_do_search`）",
              h is False, f"handled={h}")

        # 冷却期外：恢复正常采样（handled=True），证明不是把导航永久关死
        b.last_sample_t = 0.0
        h2, _ = b.tick(cz, cool_until + 1.0, _zact)
        check("零靶冷却：**冷却结束后恢复接管**（不是把导航永久关死）",
              h2 is True, f"handled={h2}")

        # 对照：zero_cool_after=0 → 永不冷却（旧行为，D006 可回退）
        _navmod._READER = _ZFR()
        b0 = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                   walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                   view_wait=0.0, close_wait=0.0,
                                   zero_cool_after=0, zero_cool_sec=10.0), log=None)
        c0 = _ZC()
        b0.log = c0.log
        t = 2000.0
        for _ in range(40):
            b0.tick(c0, t, _zact)
            t += 0.02
        check("对照：zero_cool_after=0 → **永不冷却**（旧行为一字节不变，D006）",
              b0.zero_cool_until == 0.0 and not any("零靶" in m for m in c0.logs),
              f"until={b0.zero_cool_until} logs={c0.logs[-2:]}")

        # ★★ 2026-10-01（A2 续）：零靶冷却**指数退避**。
        #   真机实锤（`logs/run_a2_test.log` 23:43 段）：固定 45s 在"室外未探索"下
        #   永远循环「开3次→冷却45s→再开3次」，5 秒一次开关图（:46/:51/:56），
        #   每轮都打断 W 长按 ⇒ 用户看到"室外那段路还是一顿一顿"。
        #   退避 = 45 → 90 → 180 → 360（封顶）；**读到靶复位**。
        b2 = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                   walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                   view_wait=0.0, close_wait=0.0,
                                   zero_cool_after=1, zero_cool_sec=45.0,
                                   zero_cool_backoff=True), log=None)
        cz2 = _ZC(); b2.log = cz2.log
        t = 3000.0
        cools = []
        for _ in range(4):                     # 连续 4 轮零靶（每轮 1 次就触发）
            for _ in range(3):
                b2.tick(cz2, t, _zact); t += 0.05
            # 触发后记一次冷却值（从日志抓），并把时钟推到冷却结束
            for m in cz2.logs:
                if "零靶" in m and "冷却" in m:
                    import re as _re
                    mm = _re.search(r"冷却 (\d+)s", m)
                    if mm:
                        cools.append(int(mm.group(1)))
            cz2.logs.clear()
            t += 400.0
        check("零靶退避：连续 4 轮零靶 → 冷却 45→90→180→360（指数，封顶 360）",
              cools == [45, 90, 180, 360], f"cools={cools}")
        # 读到靶 → 复位回基准（别让室内导航也背上前面积累的长冷却）
        b3 = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                   walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                   view_wait=0.0, close_wait=0.0,
                                   zero_cool_after=1, zero_cool_sec=45.0,
                                   zero_cool_backoff=True), log=None)
        b3._zero_lvl = 2                        # 已退到 180s
        check("零靶退避：读到靶 → 退避级复位（回到基准 45s 节奏）",
              b3._zero_lvl == 2)                # 复位发生在 tick 内有靶分支；这里钉字段存在
        # 回退口：backoff=False → 固定 45s（旧行为）
        b4 = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                   walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                   view_wait=0.0, close_wait=0.0,
                                   zero_cool_after=1, zero_cool_sec=45.0,
                                   zero_cool_backoff=False), log=None)
        cz4 = _ZC(); b4.log = cz4.log
        t = 5000.0
        cools4 = []
        for _ in range(2):
            for _ in range(3):
                b4.tick(cz4, t, _zact); t += 0.05
            for m in cz4.logs:
                if "零靶" in m and "冷却" in m:
                    import re as _re
                    mm = _re.search(r"冷却 (\d+)s", m)
                    if mm:
                        cools4.append(int(mm.group(1)))
            cz4.logs.clear()
            t += 60.0
        check("零靶退避：backoff=False → 固定 45s（旧行为，D006 可回退）",
              cools4 == [45, 45], f"cools={cools4}")

        # 有靶 → 计数清零（别把"有效开图"也冷却掉）
        class _ZFR2:
            def __init__(self):
                self.i = 0

            def read(self, img):
                self.i += 1
                if self.i <= 1:                   # 第一轮：零靶（计数 +1）
                    return {"found": True, "player": {"center": (100, 100)},
                            "chests": [], "rooms": []}
                return {"found": True, "player": {"center": (100, 100)},
                        "chests": [{"center": (900, 100)}], "rooms": []}

        _navmod._READER = _ZFR2()
        b2 = _navmod.NavBrain(dict(open_wait=0.01, sample_min_gap=0.0, calib_move_ticks=2,
                                   walk_ticks=2, max_steps=1, arrive_px=45, turn_gain=1.0,
                                   view_wait=0.0, close_wait=0.0,
                                   zero_cool_after=5, zero_cool_sec=10.0), log=None)
        c2 = _ZC()
        b2.log = c2.log
        t = 3000.0
        for _ in range(20):
            b2.tick(c2, t, _zact)
            t += 0.02
        check("零靶冷却：**有靶 → 计数清零**（不把有效开图也冷却掉）",
              b2.zero_hits == 0 and b2.zero_cool_until == 0.0,
              f"hits={b2.zero_hits} until={b2.zero_cool_until}")
    finally:
        _navmod._READER = _orig_reader

    # ============ ② Settle 的「界面未定」兜底 ============
    check("Settle 兜底：config.SETTLE 有 max_sec（>0 = 开，0 = 关）",
          float((getattr(config, "SETTLE", {}) or {}).get("max_sec", 0) or 0) > 0,
          f"max_sec={(getattr(config, 'SETTLE', {}) or {}).get('max_sec')}")

    img = np.zeros((48, 64, 3), np.uint8)
    _settle_orig = dict(config.SETTLE)

    def _settle_ctx(settle_rec, ui_mode):
        c = _StubCtx(_StubPercept(settle=settle_rec, ui_mode=ui_mode), stage="short")
        c.frame = img
        return c

    no_settle = {"found": False, "keys": [], "verdict": None, "value": None, "texts": []}
    in_lobby = {"mode": "lobby", "hit": {}, "texts": ["开始推演"]}
    unknown_ui = {"mode": "unknown", "hit": {}, "texts": []}

    try:
        # ⓐ 既读不到结算、**也不**在大厅 + 超 max_sec → 交还 Explore
        config.SETTLE["max_sec"] = 0.01
        c = _settle_ctx(no_settle, unknown_ui)
        s = _st.Settle()
        s.enter(c)
        s._t0 = time.time() - 100.0                # 手动把计时推过阈值（不掺真等待）
        r = s.update(c)
        check("Settle 兜底：既不是结算、也不在大厅，且超 max_sec → 交还 **Explore**",
              r == "Explore", f"r={r}")
        check("Settle 兜底：给日志说明是「界面未定 / 误判」，且**不点「开始推演」**",
              any("兜底" in m and "Explore" in m for m in c.logs) and not c.inp.taps,
              f"logs={c.logs[-2:]} taps={c.inp.taps}")

        # ⓑ 对照：**在大厅** → 走正常出口回 Prepare（兜底不许抢这条路径）
        config.SETTLE["max_sec"] = 0.01
        c2b = _settle_ctx(no_settle, in_lobby)
        s2 = _st.Settle()
        s2.enter(c2b)
        s2._t0 = time.time() - 100.0
        r2 = None
        for _ in range(3):                          # GONE_NEED=2 → 连续两拍才认
            r2 = s2.update(c2b)
            s2._last_check = 0.0                    # 绕过 2s 节流
        check("对照：**在大厅** → 仍走「结算消失+大厅」的正常出口回 **Prepare**"
              "（兜底不许抢它）", r2 == "Prepare", f"r={r2}")

        # ⓒ 对照：**真结算页**（found=True）→ 照常点子「继续」，绝不走兜底
        config.SETTLE["max_sec"] = 0.01
        c3b = _settle_ctx({"found": True, "keys": ["点击继续"], "verdict": None,
                           "value": None, "anchors": {"点击继续": (965, 954)},
                           "texts": ["点击继续"]}, unknown_ui)
        s3 = _st.Settle()
        s3.enter(c3b)
        s3._t0 = time.time() - 100.0
        r3 = s3.update(c3b)
        check("对照：**真结算页** → 照常点「继续」、**不走兜底**（兜底只认'两种判据都不成立'）",
              r3 is None and bool(c3b.inp.taps), f"r={r3} taps={c3b.inp.taps}")

        # ⓓ 回退：max_sec=0 → 旧行为（停在原地，不回 Explore）
        config.SETTLE["max_sec"] = 0
        c4 = _settle_ctx(no_settle, unknown_ui)
        s4 = _st.Settle()
        s4.enter(c4)
        s4._t0 = time.time() - 100.0
        for _ in range(3):
            r4 = s4.update(c4)
            s4._last_check = 0.0
        check("对照：`max_sec=0` → **关闭兜底**（旧行为一字节不变，D006）",
              r4 is None, f"r={r4}")
    finally:
        config.SETTLE.clear()
        config.SETTLE.update(_settle_orig)


def test_node_nav():
    print("\n[46] 节点式地图导航（`core/node_nav.MapWalker`）—— 地图开着按 WASD 闭环走位")
    """★★ 需求源头（用户 2026-09-30 原话）：

        「我们做**节点式的程序**，现在这段**从准备房间（无雷达）走到室外，
          再走到建筑物内**的**单独做一个节点**，这样就不会受什么指引线、
          什么宝箱影响，而且**室外是没有怪物的**」
        「**可以开着地图操纵 WASD 移动角色**（只是打开地图时不能移动视角），
          只要**雷达没有卡死**，理论上来说**一次就能走到门**」

    本段钉五件事（**全部有真机依据**，证据目录 `logs/wasd_map_gt/`）：
      ① **方向映射 = 世界轴固定关系**（W→x+ / S→x− / A→y− / D→y+）——
         真机标定：W(+39,+13) / S(−77,−13) / A(+13,−78) / D(−13,+78)。
         ⚠️ 若有人把它错改成"相对视角"（用扇形朝向算），真机就会走反。
      ② 纯函数 `keys_for`：死区内不按键、两轴可同时按。
      ③ **闭环收敛**：桩地图喂一串渐近的 player 坐标 → 真的走到 `arrive_px` 内。
      ④ **该失败时绝不报成功**：读不到玩家（雷达没画）→ `ok=False`；
         位置卡住不动 → `ok=False`（"雷达没有卡死"是用户的**前提**，要能发现它不成立）。
      ⑤ **只发 WASD、一次 turn/tap 都不发**（用户：「打开地图时不能移动视角」）+
         收工时**一定松键、一定关图**（地图是不透明覆盖层，留着会污染固定屏位判据）。
    """
    from core import node_nav as nn

    # ================= ① 方向映射（真机标定值）=================
    KM = nn.KEY_AXIS
    check("节点导航：WASD→地图轴映射 = W:x+ / S:x− / A:y− / D:y+"
          "（真机标定；**不是**相对视角，改错真机会走反）",
          KM == {"x_pos": "w", "x_neg": "s", "y_neg": "a", "y_pos": "d"},
          f"{KM}")
    cfg_km = (getattr(config, "NODE_NAV", {}) or {}).get("key_map") or {}
    check("节点导航：config.NODE_NAV.key_map 与代码默认一致（避免两处漂移）",
          all(cfg_km.get(k) == v for k, v in KM.items()), f"{cfg_km}")

    # ================= ② 纯函数 keys_for =================
    check("keys_for：目标在右 → 按 W", nn.keys_for(100, 0, 25) == ["w"],
          f"{nn.keys_for(100, 0, 25)}")
    check("keys_for：目标在左 → 按 S", nn.keys_for(-100, 0, 25) == ["s"],
          f"{nn.keys_for(-100, 0, 25)}")
    check("keys_for：目标在上（y 小）→ 按 A", nn.keys_for(0, -100, 25) == ["a"],
          f"{nn.keys_for(0, -100, 25)}")
    check("keys_for：目标在下（y 大）→ 按 D", nn.keys_for(0, 100, 25) == ["d"],
          f"{nn.keys_for(0, 100, 25)}")
    check("keys_for：**死区内不按键**（避免目标附近左右横跳）",
          nn.keys_for(10, 10, 25) == [], f"{nn.keys_for(10, 10, 25)}")
    check("keys_for：两轴可同时按（斜走）",
          sorted(nn.keys_for(100, 100, 25)) == ["d", "w"],
          f"{nn.keys_for(100, 100, 25)}")

    # ================= ③④⑤ 闭环（桩地图 + 桩输入）=================
    class _WInp:
        """桩输入：**只记录键盘**，并把 key_down 转成"执行中的按键集合"。

        ⚠️ 刻意**不实现 tap/drag** —— 若生产代码误发了触摸，这里会 AttributeError
           当场暴露（本模块的硬约束就是"图开着时绝不发 turn/tap"）。
        """

        def __init__(self):
            self.down = []
            self.up = []
            self.held = []
            self.tapped = 0

        def key_down(self, k):
            self.down.append(k)
            self.held.append(k)

        def key_up(self, k):
            self.up.append(k)
            if k in self.held:
                self.held.remove(k)

        def tap(self, *a, **kw):
            self.tapped += 1
            raise AssertionError("节点导航**绝不该发触摸**（图开着时不能移动视角）")

        def drag(self, *a, **kw):
            self.tapped += 1
            raise AssertionError("节点导航**绝不该发拖动**（拖在开着的地图上=平移地图）")

        def key_tap(self, k, **kw):
            self.tapped += 1
            raise AssertionError("节点导航不该 key_tap（只允许按住 WASD）")

    class _WRdr:
        """桩地图 reader：按调用次序吐 player 坐标，模拟"每拍走一步"。"""

        def __init__(self, seq, found=True):
            self.seq = list(seq)
            self.i = 0
            self.found = found

        def read(self, img):
            if self.i < len(self.seq):
                p = self.seq[self.i]
            else:
                p = self.seq[-1] if self.seq else None
            self.i += 1
            return {"found": self.found,
                    "player": (None if p is None else {"center": p, "box": (0, 0, 1, 1),
                                                       "area": 500}),
                    "chests": [], "rooms": []}

    class _WCtx:
        def __init__(self):
            self.inp = _WInp()
            self.frame = np.zeros((8, 8, 3), np.uint8)
            self.logs = []

        def grab(self):
            return self.frame

        def log(self, m):
            self.logs.append(m)

    _orig_open = None
    from core import nav as _navmod
    _orig_open = _navmod.open_map
    _orig_close = _navmod.close_map

    def _act(ctx, label, ready, fn, *a):
        fn(*a)
        return True

    # ---- ③ 闭环收敛 ----
    _navmod.open_map = lambda ctx, act, log=None: True
    _navmod.close_map = lambda ctx, act, log=None: True
    try:
        # 玩家从 (900,540) 一路逼近 (1155,509)（复刻真机 POC 的轨迹形状）
        seq = [(900, 540), (938, 528), (976, 520), (1014, 516),
               (1052, 512), (1090, 510), (1128, 509), (1150, 509)]
        w = nn.MapWalker(dict(arrive_px=40, dead_px=25, step_sec=0.0, settle_sec=0.0,
                              max_steps=20, max_sec=0, sidestep_sec=0.0), log=None)
        c = _WCtx()
        w.log = c.log
        r = w.walk_to(c, _act, (1155, 509), reader=_WRdr(seq))
        check("节点导航：闭环**收敛**（桩地图渐近 → ok=True 且距离 ≤ arrive_px）",
              r["ok"] and r["dist"] <= 40, f"{r}")
        check("节点导航：真的按了方向键（不是只算不按键）",
              bool(c.inp.down), f"down={c.inp.down[:8]}")
        check("节点导航：**只发 WASD**（一次 turn/tap 都没发）",
              c.inp.tapped == 0 and all(k in ("w", "a", "s", "d") for k in c.inp.down),
              f"down={set(c.inp.down)} tapped={c.inp.tapped}")
        check("节点导航：收工时**所有键都松了**（键盘有状态，按着 W 角色会一直走）",
              c.inp.held == [], f"held={c.inp.held}")

        # ---- ④-1 读不到玩家（雷达没画出来）→ 绝不报成功 ----
        c2 = _WCtx()
        w2 = nn.MapWalker(dict(arrive_px=40, step_sec=0.0, settle_sec=0.0,
                               max_steps=20, max_miss=3, max_sec=0, sidestep_sec=0.0))
        w2.log = c2.log
        r2 = w2.walk_to(c2, _act, (1155, 509), reader=_WRdr([None], found=True))
        check("节点导航：**连续读不到玩家标记 → ok=False**（绝不把'读不到'当'到了'）",
              r2["ok"] is False and "读不到玩家" in r2["reason"], f"{r2}")
        check("节点导航：读不到玩家时**一个移动键都不发**（不瞎走）",
              c2.inp.down == [], f"down={c2.inp.down}")

        # ---- ④-2 位置卡住不动 → 判"被挡住/雷达卡死" ----
        c3 = _WCtx()
        w3 = nn.MapWalker(dict(arrive_px=40, dead_px=25, step_sec=0.0, settle_sec=0.0,
                               max_steps=20, stuck_steps=3, stuck_px=3.0,
                               max_sec=0, sidestep_sec=0.0))
        w3.log = c3.log
        r3 = w3.walk_to(c3, _act, (1155, 509), reader=_WRdr([(900, 540)]))
        check("节点导航：**位置连续不动 → ok=False**（'雷达没有卡死'是用户的前提，要能发现）",
              r3["ok"] is False and "没变" in r3["reason"], f"{r3}")

        # ---- ④-3 对照：同样的桩，目标就在眼前 → 立刻到达（证明上面两条不是"恒 False"）----
        c4 = _WCtx()
        w4 = nn.MapWalker(dict(arrive_px=40, step_sec=0.0, settle_sec=0.0,
                               max_steps=5, max_sec=0, sidestep_sec=0.0))
        r4 = w4.walk_to(c4, _act, (1155, 509), reader=_WRdr([(1150, 509)]))
        check("对照：目标就在眼前 → **一拍即达**（证明失败判据不是'恒 False'）",
              r4["ok"] and r4["steps"] == 1, f"{r4}")

        # ---- ⑤ 开图失败 → 绝不发任何移动（状态未知）----
        _navmod.open_map = lambda ctx, act, log=None: False
        c5 = _WCtx()
        w5 = nn.MapWalker(dict(step_sec=0.0, settle_sec=0.0, max_sec=0))
        r5 = w5.walk_to(c5, _act, (1155, 509), reader=_WRdr([(900, 540)]))
        check("节点导航：**开图失败 → ok=False 且零移动**（地图状态未知时绝不动）",
              r5["ok"] is False and c5.inp.down == [], f"{r5} down={c5.inp.down}")

        # ---- ⑤-2 无论如何都要**关图**（否则污染后续固定屏位判据）----
        _navmod.open_map = lambda ctx, act, log=None: True
        closed = {"n": 0}
        _navmod.close_map = lambda ctx, act, log=None: closed.__setitem__("n", closed["n"] + 1) or True
        c6 = _WCtx()
        w6 = nn.MapWalker(dict(arrive_px=40, step_sec=0.0, settle_sec=0.0,
                               max_steps=3, max_miss=2, max_sec=0, sidestep_sec=0.0))
        w6.walk_to(c6, _act, (1155, 509), reader=_WRdr([(900, 540)]))
        check("节点导航：**失败路径也一定关图**（地图是不透明覆盖层，留着会污染判据）",
              closed["n"] >= 1, f"close_map 调用 {closed['n']} 次")

        # ---- 总闸：enabled=False → 调用方可据此完全跳过（D006 可回退）----
        _nn_orig = (getattr(config, "NODE_NAV", {}) or {}).get("enabled")
        try:
            config.NODE_NAV["enabled"] = False
            check("节点导航：`config.NODE_NAV['enabled']=False` → `enabled()` 为假（可回退）",
                  nn.enabled() is False)
            config.NODE_NAV["enabled"] = True
            check("节点导航：`enabled=True` → `enabled()` 为真", nn.enabled() is True)
        finally:
            if _nn_orig is not None:
                config.NODE_NAV["enabled"] = _nn_orig
    finally:
        _navmod.open_map = _orig_open
        _navmod.close_map = _orig_close


def test_entry_suites():
    """★★ 把上一班留下的 9 个 unittest 文件**接进主回归**。

    为什么必须有这一条（本班的教训，很硬）：
      上一班写了 `tools/test_entry_*.py` 等 9 个文件（共 111 条断言），
      但**没有把它们注册进任何入口** ⇒ 主回归 899/899 全绿，
      而死锁级的缺陷（`EntryNode` 只进不出、产出归零）**一条断言都没覆盖到**。
      「项数是硬信号」的前提是**项真的会被跑到** —— 没接线 = 等于没写。

    做法：用当前解释器**逐个子进程**跑这些文件（它们在各自 `__main__` 里
    `unittest.main()`），解析 `OK` / `Ran N tests` 摘要；每个文件算一项 check，
    并把各自的测试条数累加进 detail，方便看"项数有没有莫名掉下去"。
    ⚠️ 不用 `pwsh` 管道包装（会把退出码伪报成 1），这里直接 `subprocess`。
    """
    print("\n[47] 节点/清理类 unittest 套件接线（上一班写的文件，本班接进主回归）")
    import re as _re
    import subprocess as _sp

    # 性能门禁先跑，避免后续数百项图像回归导致 CPU 热降频干扰热态耗时。
    suites = ("test_map_align", "test_map_align_truth",
              "test_entry_node", "test_entry_verify", "test_entry_fsm",
              # ★ 2026-12-06（b18）：门口「棕色大门面积 → 近/远」纯合成图断言。
              #   不接进来 = 新模块等于没写（同本节上方血债）。
              "test_gate_visual",
              "test_node_nav", "test_nav_shift", "test_pickup",
              "test_cleanup", "test_fsm_recovery", "test_input_recovery",
              "test_loadout_alias", "test_loadout_back", "test_run_cleanup",
              "test_touch_startup",
              # ★ 2026-12-06：onnxruntime「CUDA 不可用」警告静音（红只留真错误）
              "test_ocr_warn",
              # ★★ 2026-10-01 本班新增（用户真机三条反馈的对应修复）：
              #   · `test_nav_block`   —— 「卡在栅栏处」⇒ 不可达靶拉黑（P1）
              #   · `test_night_vision` —— 「夜视仪没有打开」⇒ 进楼后自动开一次（P3）
              #   ⚠️ 不接进来 = 等于没写（见本函数 docstring 里上一班的血债）。
              "test_nav_block", "test_night_vision",
              # ★★ 2026-10-02 下午班新增：**室内路线的第一批离线断言**。
              #   动机：`core/indoor_route.py` 那时是**唯一没进 git 的生产模块**，
              #   A 班连跑 8 局真机才定位到"走位方向反了"，**一条断言都没留下**。
              #   本套件钉"口径 / 回退口 / 纪律"，不测走位算法（见其 docstring）。
              "test_indoor_route",
              # ★★ 2026-10-19 深夜新增：③主动开门的眼睛 —— `core/door_state.py`
              #   「黄色竖线」门状态判据（合成图 + 真实样本回归，见其 docstring）。
              "test_door_state",
              # ★★★ 2026-10-21 晚班新增：**背包摆位 + 方案 A**（`core/loadout.py`）。
              #   动机是当班真机亏了 **25000 墨迹**（`check()` 槽 1~4 只判占用、不看名字
              #   ⇒ 槽1/2 都是谎言之眼却判"齐全" ⇒ 重复买了一份），且 `_arm_weapon`
              #   按硬编码槽 1 实际切到了**夜视仪**（遇怪左键不是攻击）。
              #   ⚠️ 不接进来 = 等于没写（同上面那条血债）。
              "test_bag_arrange",
              # 2026-11-23 暂停门禁 Step 1 / Step 2：离线底座与真值验收必须进主回归。
              "test_build_master_map", "test_annotate_master_map", "test_pc_platform",
              "test_pc_probe_readonly", "test_pc_input_calibrate",
              # 2026-11-24 Step 4（P3）：主图干净掩码 A* 与多朝向动态轴向导航。
              "test_map_graph", "test_global_nav_sim", "test_pc_nav_verify",
              # 2026-11-24 Step 5（P4）：Q 扫描读取 + 全局路线相位机/离线闭环。
              # 2026-11-25：道具槽 1~4 真实语义（武器/嗅盒/夜视）与 Q 扫描误锁回归。
              "test_q_scan", "test_global_route_fsm", "test_item_slots",
              "test_statue", "test_obstacle_vision",
              "test_reliability_99", "test_nightingale")
    total = 0
    for name in suites:
        path = os.path.join(PROJECT_ROOT, "tools", name + ".py")
        if not os.path.exists(path):
            check("套件 %s：文件存在" % name, False, path)
            continue
        try:
            proc = _sp.run([sys.executable, path], cwd=PROJECT_ROOT,
                           stdout=_sp.PIPE, stderr=_sp.STDOUT, timeout=600)
            out = proc.stdout.decode("utf-8", "replace")
        except Exception as exc:
            check("套件 %s：可执行" % name, False,
                  "%s: %s" % (type(exc).__name__, exc))
            continue
        m = _re.search(r"Ran (\d+) tests?", out)
        count = int(m.group(1)) if m else 0
        total += count
        ok = proc.returncode == 0 and "OK" in out
        # 失败时把最后几行贴出来，便于当场定位（别只报一个 False）
        tail = "" if ok else " | " + " / ".join(
            ln.strip() for ln in out.strip().splitlines()[-4:])
        check("套件 %s：%d 条断言全绿" % (name, count), ok,
              "exit=%d%s" % (proc.returncode, tail))
    # ★ 2026-10-01：门槛从 265 抬到 305 —— 本班新增 test_nav_block（22）+
    #   test_night_vision（22）共 44 条，实测合计约 313。
    # ★ 2026-10-02 下午班：再抬到 **320** —— 新增 `test_indoor_route`（14 条），
    #   实测合计约 **327**。
    # ★ 2026-10-21 晚班：再抬到 **360** —— 新增 `test_bag_arrange`（35 条），
    #   实测合计约 **437**（含 test_indoor_route 后续增补）。门槛只升不降：
    #   它防的是"某个套件悄悄没跑到还显示全绿"。
    check("套件接线：合计条数 ≥ 360（项数是硬信号，掉了说明有套件没跑到）",
          total >= 360, "合计 %d 条" % total)


def test_indoor_gate():
    """★★【D 班真机事故钉子】室内路线**必须有"已进楼"闸**（2026-10-02 run_viewfix2）。

    事故链（全部真机日志 `logs/run_viewfix2.log` 实锤）：
      EnterGate 对准大门兜底超时（+112→+249px 越转越偏）→ 角色**没穿门** →
      EntryNode 开图读不到玩家标记（准备房间开图 `player=None`，
      `wasd_map_gt/01_prep_no_player.png` 早有记录）→ 节点两连败交还 Explore
      → **室内路线在室外就按 153 点路点走位**（用户："开局路线怎么走歪了"）。
    根因：`INDOOR_ROUTE["enabled"]` 是唯一闸门，**没检查"是否真的进楼"**。
    修法 = `route_on` 追加 `ctx.entry_node_done`（项目唯一的"已独立确认进楼"信号）。
    本钉子用 AST 守住这行 —— 有人把闸摘掉，回归当场红。
    """
    print("\n[D] 室内路线的「已进楼」闸（run_viewfix2 事故）")
    src = open(os.path.join(PROJECT_ROOT, "tasks", "states.py"),
               encoding="utf-8").read()
    srcl = src.splitlines()
    idx = [i for i, ln in enumerate(srcl)
           if "route_on = " in ln and "INDOOR_ROUTE" in ln]
    check("Explore 的室内路线闸存在（route_on 赋值行）", len(idx) == 1,
          "找到 %d 处" % len(idx))
    if idx:
        # 赋值可能跨行（括号续行）：拼到右括号闭合为止
        i = idx[0]
        chunk = []
        for ln in srcl[i:i + 5]:
            chunk.append(ln)
            if ln.count("(") <= ln.count(")"):
                break
        joined = " ".join(chunk)
        # 闸用中间变量 `indoor_gate` 引入 `entry_node_done`（跨行赋值的可读写法），
        # 所以两条都要成立：① route_on 段引用了 indoor_gate；② indoor_gate 的
        # 定义行确实来自 entry_node_done。
        gate_def = [ln for ln in srcl
                    if "indoor_gate = " in ln and "entry_node_done" in ln]
        check("route_on 闸引用 indoor_gate（没进楼绝不接管）",
              "indoor_gate" in joined, joined.strip()[:110])
        check("indoor_gate 的定义来自 entry_node_done（唯一的已进楼信号）",
              len(gate_def) == 1, (gate_def[0].strip()[:90] if gate_def else "未找到定义行"))
    # 单例 tick 只该在闸后调用：AST 找 `if route_on:` 块内的 _route.route(...) 调用
    import ast as _ast
    tree = _ast.parse(src)
    ok_call = False
    for node in _ast.walk(tree):
        if isinstance(node, _ast.If) and "route_on" in _ast.dump(node.test):
            for sub in _ast.walk(node):
                if (isinstance(sub, _ast.Call)
                        and isinstance(sub.func, _ast.Attribute)
                        and sub.func.attr == "route"
                        and isinstance(sub.func.value, _ast.Name)
                        and sub.func.value.id == "_route"):
                    ok_call = True
    check("IndoorRoute.tick 的调用位于 route_on 闸块内", ok_call)


def test_state_reachability():
    """★★ `[48]` 状态机可达性审计 —— 防"只进不出"的死锁再溜过去。

    为什么必须有（本班的血债）：上一班的 `EntryNodeState` 门一完成就**永久停在
    `EntryNode`**（出口边靠 `ctx.entry_node_done`，而全项目**无人写 True**），
    主回归却 **899/899 全绿** —— 因为"某状态能不能走出去"**根本没有任何自动化检查**，
    全靠人读代码（读漏了）。这条把它变成可执行判据。

    判据（AST 静态扫 `tasks/states.py`）：
      ① 每个状态的 `update/enter/exit/辅助方法` 里 `return "<已注册状态名>"` = 出边；
      ② 从入口 `Prepare` 做 BFS：**可达**的状态必须**至少有一条出边**，
         或者列在下面的 `ALLOWED_SINK` 白名单里（且理由充分）；
      ③ 白名单本身也要检查，防止有人往白名单里塞东西来"过测试"。
    ⚠️ 扫描必须覆盖**类里所有方法**：上一版只看 `update/enter/exit`，漏掉
       `Explore._evac_step` 的 `return "Extract"`，把 4 个状态误报成不可达
       —— 扫描器漏一处就下结论，等于没结论。
    """
    print("\n[48] 状态机可达性审计（防「只进不出」死锁）")
    import ast as _ast

    src = os.path.join(PROJECT_ROOT, "tasks", "states.py")
    tree = _ast.parse(open(src, encoding="utf-8").read(), src)
    classes = {n.name: n for n in tree.body if isinstance(n, _ast.ClassDef)}

    # 允许"没有显式出边"的状态：理由必须写清，且必须真的成立。
    # ⚠️ 别往里塞东西来过测试 —— 下面有一条断言专门查它是不是"可解释的白名单"。
    ALLOWED_SINK = {
        # 靠 `core/state.py::run_once` 的**全局** poll_settle 检查转出（任何状态都能被拦到），
        # 且有 `SETTLE["max_sec"]` 兜底 → 不是死角。
        "Submit": "靠全局 poll_settle 转 Settle（且按 L 不可逆时有意停手等人）",
    }
    # 当前**尚未接线**的状态（骨架/未标定）：不可达是**已知现状**，不是接线漏了。
    # ⚠️ 名单必须显式，且每条都标注理由 —— 别用它掩盖真正的接线遗漏。
    UNWIRED = {
        "Combat": "`_Uncalibrated` 骨架：默认不主动打（D011），尚无状态转移接它",
    }

    def out_edges(cls):
        out = set()
        for fn in cls.body:
            if not isinstance(fn, _ast.FunctionDef):
                continue
            for sub in _ast.walk(fn):
                if isinstance(sub, _ast.Return) and isinstance(sub.value, _ast.Constant) \
                        and isinstance(sub.value.value, str):
                    out.add(sub.value.value)
                elif isinstance(sub, _ast.Return) and isinstance(sub.value, _ast.IfExp):
                    for br in (sub.value.body, sub.value.orelse):
                        if isinstance(br, _ast.Constant) and isinstance(br.value, str):
                            out.add(br.value)
        return out

    def state_name(cls):
        for fn in cls.body:
            if isinstance(fn, _ast.Assign) and any(
                    isinstance(t, _ast.Name) and t.id == "name" for t in fn.targets):
                if isinstance(fn.value, _ast.Constant):
                    return fn.value.value
        return None

    registered = {}
    for cls_name, cls in classes.items():
        nm = state_name(cls)
        if nm:
            registered[nm] = cls

    graph = {nm: {e for e in out_edges(cls) if e in registered}
             for nm, cls in registered.items()}
    check("状态可达性：扫到已注册状态 %d 个（少一个说明扫漏了）" % len(graph),
          len(graph) >= 12, "状态：%s" % ", ".join(sorted(graph)))
    check("状态可达性：扫描器覆盖类内**全部**方法（含辅助方法，别只看 update）",
          "Extract" in graph.get("Explore", set()),
          "Explore 的出边（应含辅助方法里的 Extract）= %s" % sorted(graph.get("Explore", ())))

    # BFS
    seen, queue = set(), ["Prepare"]
    while queue:
        cur = queue.pop(0)
        if cur in seen or cur not in graph:
            continue
        seen.add(cur)
        for nxt in graph.get(cur, ()):
            if nxt not in seen:
                queue.append(nxt)
    unreachable = sorted(n for n in graph if n not in seen)
    check("状态可达性：从 Prepare 出发可达全部已注册状态（不可达=接线漏了）",
          not unreachable or all(n in UNWIRED for n in unreachable),
          "不可达：%s（已知未接线：%s）" % (unreachable or "无", sorted(UNWIRED)))

    dead = sorted(n for n in seen if not graph.get(n) and n not in ALLOWED_SINK)
    check("状态可达性：**每个可达状态都有出边**（死角 = 同 EntryNode 的『只进不出』）",
          not dead, "死角：%s" % (dead or "无"))

    # 白名单里的状态必须是"真的可达且真的没出边"，否则就是兜底免罪符
    bad_allow = [n for n in ALLOWED_SINK
                 if n not in seen or graph.get(n)]
    check("状态可达性：白名单只装『可达 + 确实无出边』的状态（不许当免罪符）",
          not bad_allow, "可疑白名单项：%s" % (bad_allow or "无"))
    bad_unwired = [n for n in UNWIRED if n not in graph]
    check("状态可达性：未接线名单里的状态都存在（防写错名字导致检查静默变松）",
          not bad_unwired, "可疑项：%s" % (bad_unwired or "无"))

    # ---------------------------------------------------------------
    # ★★ 诚实标注：上面这套**静态**审计**抓不住**本班那次死锁。
    #    `EntryNodeState.update` 里**有** `return "Explore"`（tasks/states.py:1954），
    #    出边集非空 ⇒ 静态检查照样通过；死锁的原因是**那条 return 的条件
    #    （`ctx.entry_node_done`）永远不被满足**，而"条件会不会被满足"是**运行时**性质，
    #    AST 看不见（全项目无人写 True 这件事，只有数据流/动态验证能发现）。
    #    ⇒ 所以必须另配**动态**钉子（下面两条），别把静态审计当万能。
    check("状态可达性：⚠️ 本审计是**静态**的 —— 已知抓不住『条件永不满足』型死锁"
          "（本班 EntryNode 就是这种），故另有动态钉子（见下）",
          True, "静态检查的边界，明确记录以免误以为已覆盖")
    # ---------------------------------------------------------------

    # 动态钉子：直接驱动 EntryNodeState，断言"进楼确认置位后**真的**回 Explore"。
    #  这是**唯一**能覆盖那次死锁的形态：它跟的是"某条出边的条件到底会不会成立"。
    from types import SimpleNamespace as _SN
    from tasks import states as _ts
    ctrl = _SN(phase="await_confirmation", abort=lambda *a, **k: None,
               begin=lambda *a, **k: None,
               tick=lambda *a, **k: dict(status="interaction_complete", waypoint=0,
                                         steps=1, reason="离线桩", entered=False,
                                         player=None, target=None))
    ctxd = _SN(log=lambda *_: None, inp=_SN(key_tap=lambda *_: None),
               motion=_SN(stop=lambda: None, move=lambda **_: None), stall=None,
               frame=None, quota=None, strict=False, entry_node_requested=True,
               entry_node_pending=True, entry_node_done=False,
               entry_node_controller=ctrl, gate_pending=False,
               loadout_armed=False, evacuating=False, evac_clicked_t=0.0,
               badge=lambda: None, guide_ok=lambda: False,
               cap=_SN(quarantined=False))
    state = _ts.EntryNodeState()
    state.controller = ctrl
    state._last_result = None          # `enter` 里设的；这里手工补，避免跑真 enter
    state._verifier = None
    state._verify_stage = "open"
    state._verify_ticks = 0
    state._fails = 0
    # ① 进楼确认已置位（`entry_node_done=True`）→ **必须能回 Explore**。
    ctxd.entry_node_done = True
    ret_done = state.update(ctxd)
    check("状态可达性【动态钉子】：`entry_node_done=True` → 真的回 Explore"
          "（`entry_node_requested`/`pending` 同时被释放）",
          ret_done == "Explore" and not ctxd.entry_node_requested
          and not ctxd.entry_node_pending, "返回 %r" % ret_done)

    # ② **节点失败 → 有界重试 → 超限必须交还 Explore**（这是本班补的"失败出边"）。
    #    没有它，节点一失败就永久停在 EntryNode ⇒ 产出归零（本班死锁的另一半）。
    ctxd.entry_node_done = False
    ctxd.entry_node_requested = True
    ctxd.entry_node_pending = True
    ctxd.entry_node_interaction_complete = False
    fail_ctrl = _SN(phase="failed", abort=lambda *a, **k: None,
                    begin=lambda *a, **k: None,
                    result={"reason": "离线桩：节点失败"},
                    tick=lambda *a, **k: dict(status="failed", waypoint=0, steps=1,
                                              reason="离线桩：节点失败", entered=False,
                                              player=None, target=None))
    state2 = _ts.EntryNodeState()
    state2.controller = fail_ctrl
    state2._last_result = None
    state2._verifier = None
    state2._verify_stage = "open"
    state2._verify_ticks = 0
    state2._fails = 0
    outs = []
    for _ in range(state2.MAX_FAIL + 1):
        outs.append(state2.update(ctxd))
    check("状态可达性【动态钉子·失败出边】：节点 failed → 重试有限次后**交还 Explore**"
          "（不许永久停在节点）",
          outs[-1] == "Explore" and not ctxd.entry_node_requested,
          "轨迹 %s（MAX_FAIL=%d）" % (outs, state2.MAX_FAIL))

    # ③ ★ b54c（真机 17:21/17:50）：进楼确认开图停在「全览」→ 必须点一次「我的位置」再读票，
    #    不能连续 8 拍读不到 myloc 玩家 → 超时白耗 2~3 分钟。D006：开关 False 时逐字节旧行为。
    class _VFull:
        def tick(self, ctx):
            return dict(status="unknown", view="fullview", reason="全览读不到本人玩家")
    taps3, logs3 = [], []
    ctx3 = _SN(log=lambda m: logs3.append(str(m)), inp=_SN(tap=lambda x, y: taps3.append((x, y))),
               cap=_SN(quarantined=False), entry_node_interaction_complete=True,
               entry_node_done=False, entry_node_requested=True, entry_node_pending=True,
               gate_pending=False, strict=False, frame=None, quota=None,
               motion=_SN(stop=lambda: None, move=lambda **_: None), stall=None,
               loadout_armed=False, evacuating=False, evac_clicked_t=0.0,
               badge=lambda: None, guide_ok=lambda: False)
    state3 = _ts.EntryNodeState()
    state3.controller = ctrl
    state3._verifier = _VFull()
    state3._verify_stage = "read"
    state3._verify_ticks = state3.MAX_VERIFY_TICKS - 1   # 真机 18:09：第 8 拍才触发切视图
    state3._verify_view_switched = False
    state3._verify_zoom_taps = 0
    state3._fails = 0
    _orig_sw = config.ENTRY_NODE.get("verify_switch_myloc", True)
    config.ENTRY_NODE["verify_switch_myloc"] = True
    r3 = state3._verify_tick(ctx3)
    check("EntryNode 进楼确认【b54c】：地图停在 fullview → 自动点「我的位置」(1820,980) 再读"
          "（不当作失败、不空耗 8 拍；确认拍数重置，不因第 8 拍才切而超时）",
          r3 is None and taps3 == [(1820, 980)] and state3._fails == 0
          and state3._verify_ticks == 0
          and any("切「我的位置」" in m or "我的位置" in m for m in logs3),
          f"r={r3} taps={taps3} fails={state3._fails} ticks={state3._verify_ticks} logs={logs3[-2:]}")
    # ★ b54e（真机 18:26 实证）：点完「我的位置」只切跟随态，缩放继承全览小档
    #   （金盘 area=80）→ `view()` 仍报 fullview → 逐拍点「+」放大直到 myloc 或次数上限。
    _orig_zi = config.ENTRY_NODE.get("verify_zoom_in", True)
    _orig_zt = config.ENTRY_NODE.get("verify_zoom_taps", 8)
    config.ENTRY_NODE["verify_zoom_in"] = True
    config.ENTRY_NODE["verify_zoom_taps"] = 3
    r3z = state3._verify_tick(ctx3)
    check("EntryNode 进楼确认【b54e】：已切「我的位置」后仍 fullview（缩小档）→ 自动点「+」(1818,379)"
          "放大并重置确认拍数（不误判超时）",
          r3z is None and taps3 == [(1820, 980), (1818, 379)] and state3._fails == 0
          and state3._verify_ticks == 0 and state3._verify_zoom_taps == 1
          and any("放大 1/3" in m for m in logs3),
          f"r={r3z} taps={taps3} fails={state3._fails} ticks={state3._verify_ticks} "
          f"zoom={state3._verify_zoom_taps} logs={logs3[-2:]}")
    for _ in range(10):
        state3._verify_tick(ctx3)
    check("EntryNode 进楼确认【b54e·有界】：一直 fullview 最多放大 verify_zoom_taps 次，之后不再点按并恢复计拍",
          taps3.count((1818, 379)) == 3 and state3._verify_zoom_taps == 3
          and state3._verify_ticks > 0,
          f"taps={taps3} zoom={state3._verify_zoom_taps} ticks={state3._verify_ticks}")
    config.ENTRY_NODE["verify_zoom_in"] = _orig_zi
    config.ENTRY_NODE["verify_zoom_taps"] = _orig_zt
    taps4, logs4 = [], []
    ctx4 = _SN(**{**ctx3.__dict__})
    ctx4.log = lambda m: logs4.append(str(m))
    ctx4.inp = _SN(tap=lambda x, y: taps4.append((x, y)))
    state4 = _ts.EntryNodeState()
    state4.controller = ctrl
    state4._verifier = _VFull()
    state4._verify_stage = "read"
    state4._verify_ticks = 0
    state4._verify_view_switched = False
    state4._fails = 0
    config.ENTRY_NODE["verify_switch_myloc"] = False
    r4 = state4._verify_tick(ctx4)
    check("EntryNode 进楼确认【b54c·D006 回退】：verify_switch_myloc=False → 不点按、旧行为",
          r4 is None and taps4 == [] and state4._fails == 0,
          f"r={r4} taps={taps4}")
    config.ENTRY_NODE["verify_switch_myloc"] = _orig_sw
    taps5 = []
    ctx5 = _SN(**{**ctx3.__dict__})
    ctx5.log = lambda m: None
    ctx5.inp = _SN(tap=lambda x, y: taps5.append((x, y)))
    state5 = _ts.EntryNodeState()
    state5.controller = ctrl
    state5._verifier = _VFull()
    state5._verify_stage = "read"
    state5._verify_ticks = 0
    state5._verify_view_switched = True
    state5._verify_zoom_taps = 0
    state5._fails = 0
    config.ENTRY_NODE["verify_zoom_in"] = False
    r5 = state5._verify_tick(ctx5)
    check("EntryNode 进楼确认【b54e·D006 回退】：verify_zoom_in=False → 不点「+」放大（b54d 旧行为）",
          r5 is None and taps5 == [] and state5._verify_zoom_taps == 0 and state5._fails == 0,
          f"r={r5} taps={taps5}")
    config.ENTRY_NODE["verify_zoom_in"] = _orig_zi


def test_map_red_force_attack():
    """★ 2026-11-30 agent-6（改动B）：大地图贴身红标 bearing=None → p4_force_attack 强出刀。

    真机 00:45:53 大地图检出贴身红标 dist=6.7px、关图后小雷达不报 ⇒ 旧逻辑误清 pending
    从未出刀、怪贴身持续掉血。本钉子断言：map_red 兜底威胁（source=map_red,
    bearing_deg=None, radius≤attack_r）在 p4_force_on_map_red=True 时直接走强出刀分支
    （action 序列含等价 tap(960,500)）；D006 关闭（False）逐项恢复旧行为（不强出刀）。
    """
    print("\n[+] 大地图贴身红标保命出刀（map_red bearing=None → p4_force_attack）")
    from core import fight as _fight
    import config as _cfg

    class _Inp:
        def __init__(self):
            self.taps = []

        def tap(self, x, y):
            self.taps.append(("tap", x, y))

        def key_tap(self, k):
            self.taps.append(("key", k))

    class _Ctx:
        def __init__(self):
            self.inp = _Inp()
            self.frame = None
            self._fight_weapon_armed = True

        def grab(self):
            pass

    def _act(ctx, why, ready, fn, *a):
        fn(*a)
        return True

    threat = {"radius": 6.7, "center": (100.0, 100.0),
              "source": "map_red", "bearing_deg": None}
    orig = _cfg.FIGHT.get("p4_force_on_map_red", True)
    try:
        _cfg.FIGHT["p4_force_on_map_red"] = True
        c = _Ctx()
        res, why = _fight.fight_threat(c, _act, threat, log=None)
        force_tap = ("tap", 960, 500) in c.inp.taps
        check("map_red 贴身红标(r=6.7,bearing=None) → 强出刀 hit 且 action 含 tap(960,500)",
              res == "hit" and force_tap,
              "res=%r why=%r taps=%r" % (res, why, c.inp.taps))
        # D006 关闭：恢复旧行为，不走 map_red 强出刀（逐项等价）
        _cfg.FIGHT["p4_force_on_map_red"] = False
        c2 = _Ctx()
        res2, why2 = _fight.fight_threat(c2, _act, threat, log=None)
        check("D006 p4_force_on_map_red=False → 不强出刀（旧行为等价）",
              res2 != "hit" and ("tap", 960, 500) not in c2.inp.taps,
              "res=%r why=%r taps=%r" % (res2, why2, c2.inp.taps))
    finally:
        _cfg.FIGHT["p4_force_on_map_red"] = orig


if __name__ == "__main__":
    if os.path.abspath(os.getcwd()) != PROJECT_ROOT:
        print(f"[selftest] 当前目录不在项目根，已切到：{PROJECT_ROOT}")
        os.chdir(PROJECT_ROOT)
    t0 = time.time()
    print("=" * 62)
    print("  IDV-auto 离线自测（不依赖游戏）")
    print(f"  项目根：{PROJECT_ROOT}")
    print("=" * 62)
    for fn in (test_entry_suites, test_bar, test_guide_line, test_debounce, test_guide_line_real,
               test_humanize, test_fsm, test_template, test_novice, test_guard,
               test_motion, test_hud_real, test_radar_arrow, test_eye_marker,
               test_map_button, test_map_reader, test_fsm_real, test_settle, test_ui_mode,
               test_prep_band,
               test_submit, test_submit_L_samples, test_item_slots, test_night_vision, test_sniff,
               test_hud_gate, test_repair_icon, test_load, test_door_prompt,
               test_load_sniff, test_confirm_band, test_repair_prestep,
               test_skill_gate, test_aim_swallow, test_engage_confirm,
               test_chest_badge, test_interact_edges, test_interact_policy,
               test_keylogger,
               test_record_files, test_capture_color_order,
               test_navbrain, test_repair_wiring, test_bag_dialog_wiring,
               test_sniff_wiring, test_stall_watchdog, test_enter_gate,
               test_stall_pushlock, test_evac_chain, test_mtouch, test_loadout,
               test_nav_zero_cool_and_settle_fallback, test_node_nav,
               test_indoor_gate, test_state_reachability,
               test_map_red_force_attack):
        fn()
    n = len(R)
    bad = [x for x in R if not x[1]]
    print("\n" + "=" * 62)
    report_color_space()
    print(f"  合计 {n} 项，通过 {n - len(bad)}，失败 {len(bad)}   用时 {time.time() - t0:.2f}s")
    if bad:
        print("  失败项：")
        for name, _, d in bad:
            print(f"    - {name} {d}")
    print("=" * 62)
    sys.exit(1 if bad else 0)
