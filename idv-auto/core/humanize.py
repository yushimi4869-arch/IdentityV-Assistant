"""降险层：把「机器式的完美」变成「像人的不完美」。

依据（网易易盾官方口径）：
  - 行为检测判据：点击频率 / 点击位置分布的规律性 / 轨迹均匀性 / 行为基线偏离
  - 社区总结的脚本签名：走最短直线、QTE 永远完美校准、交互延迟固定毫秒数
因此本模块要治的不是「间隔是 1.0 秒」，而是「零方差 + 零失误 + 永远最优」。
"""
import math
import random
import time


# ---------------- 时间抖动 ----------------
def human_delay(base, spread=0.25, lo=0.02):
    """在 base 附近取正态延迟，且带长尾（真人偶尔会走神）。"""
    d = random.gauss(base, base * spread)
    if random.random() < 0.03:            # 3% 概率走神，明显变慢
        d *= random.uniform(1.6, 3.0)
    return max(lo, d)


def jitter_point(x, y, radius=3):
    """点按落点抖动。半径别设大，超过 ~8px 在 UI 上会点歪。"""
    a = random.uniform(0, 2 * math.pi)
    r = radius * math.sqrt(random.random())
    return int(round(x + r * math.cos(a))), int(round(y + r * math.sin(a)))


# ---------------- 轨迹 ----------------
def bezier_path(p0, p1, steps=None, bow=0.18, jitter=1.2):
    """三次贝塞尔 + 垂直弓形 + 微抖。

    真人拖拽不是直线：起手快、中途稳、接近目标减速并轻微过冲。
    bow 控制弧度（相对距离的比例），jitter 是每点像素级噪声。
    """
    x0, y0 = p0
    x1, y1 = p1
    dist = math.hypot(x1 - x0, y1 - y0)
    if steps is None:
        steps = max(6, min(28, int(dist / 28)))
    # 控制点：沿法线偏移，模拟手部自然弧线
    nx, ny = -(y1 - y0), (x1 - x0)
    norm = math.hypot(nx, ny) or 1.0
    off = dist * bow * random.choice((-1, 1))
    cx1 = x0 + (x1 - x0) * 0.3 + nx / norm * off
    cy1 = y0 + (y1 - y0) * 0.3 + ny / norm * off
    cx2 = x0 + (x1 - x0) * 0.7 + nx / norm * off * 0.6
    cy2 = y0 + (y1 - y0) * 0.7 + ny / norm * off * 0.6

    pts = []
    for i in range(steps + 1):
        t = ease(i / steps)
        mt = 1 - t
        x = (mt ** 3 * x0 + 3 * mt ** 2 * t * cx1
             + 3 * mt * t ** 2 * cx2 + t ** 3 * x1)
        y = (mt ** 3 * y0 + 3 * mt ** 2 * t * cy1
             + 3 * mt * t ** 2 * cy2 + t ** 3 * y1)
        if 0 < i < steps:
            x += random.gauss(0, jitter)
            y += random.gauss(0, jitter)
        pts.append((int(round(x)), int(round(y))))
    return pts


def ease(t):
    """先加速后减速（ease-in-out），对应真人手指的加/减速。"""
    return t * t * (3 - 2 * t)


def drag_timeline(pts, total_ms=None, min_dt=8):
    """给轨迹点分配时间戳，速度不均匀（两端慢中间快）。"""
    n = len(pts)
    if n < 2:
        return [0.0]
    if total_ms is None:
        total_ms = random.uniform(260, 620)
    ts, acc = [0.0], 0.0
    for i in range(1, n):
        w = 1.0 - 0.75 * math.sin(math.pi * ease(i / (n - 1)))   # 中间快
        acc += w
        ts.append(acc)
    k = total_ms / acc if acc else 0
    out = [t * k for t in ts]
    for i in range(1, len(out)):
        if out[i] - out[i - 1] < min_dt:
            out[i] = out[i - 1] + min_dt
    return out


# ---------------- 疲劳与失误 ----------------
class Fatigue:
    """疲劳曲线：跑得越久，反应越慢、失误越多。

    这是随机化治不了、但灰度上线必须有的东西 —— 真人不会连续三小时零衰退。
    """

    def __init__(self, half_life_min=55.0, max_slowdown=1.6):
        self.t0 = time.time()
        self.half_life = half_life_min * 60
        self.max_slowdown = max_slowdown

    @property
    def elapsed_min(self):
        return (time.time() - self.t0) / 60.0

    @property
    def speed_factor(self):
        """>1 表示变慢。"""
        r = 1 - math.exp(-self.elapsed_min * 60 / self.half_life)
        return 1.0 + r * (self.max_slowdown - 1.0)

    def mistake_rate(self, base=0.03, gain=3.0):
        r = 1 - math.exp(-self.elapsed_min * 60 / self.half_life)
        return min(0.30, base * (1 + r * gain))

    def should_rest(self, limit_min=100):
        return self.elapsed_min >= limit_min


def maybe(rate):
    return random.random() < rate


def session_quota(daily_max=40):
    """每日硬上限：不设上限的自动化本身就是最强的异常信号。"""
    return {"daily_max": daily_max}


# ---------------- 供 UI/日志使用 ----------------
def describe():
    f = Fatigue()
    return {
        "human_delay(0.5)": round(human_delay(0.5), 3),
        "bezier(lens)": len(bezier_path((0, 0), (300, 200))),
        "fatigue_now": round(f.speed_factor, 3),
        "mistake_rate_now": round(f.mistake_rate(), 4),
    }


# ==================== 新手感（降险核心） ====================
# 依据「小橘」调查结论：它抓不到不是因为"随机化"，而是因为**没有可拟合的算法结构**。
# 我们不能照抄"撞墙"（要完成任务），但可以在"做得好"里注入"新手的不完美"。
# 目标：让行为分布看起来像「一个操作一般的人」，而不是「一个永远最优的程序」。
#
# 三个要消除的机器签名：
#   1. 噪声是**均匀分布**（真人不是：越危险反应越快）
#   2. 决策**永远最优**（真人会走过头、会犹豫、会走错）
#   3. **零失误**（真人会手滑）
class NoviceBehavior:
    def __init__(self, cfg=None):
        c = dict(cfg or {})
        self.cfg = c
        self.enabled = c.get("enabled", True)
        self.overshoot_p = c.get("line_overshoot_prob", 0.06)
        self.overshoot_px = c.get("line_overshoot_px", (25, 70))
        self.pause_p = c.get("line_pause_prob", 0.03)
        self.pause_sec = c.get("line_pause_sec", (0.25, 0.9))
        self.look_p = c.get("look_around_prob", 0.05)
        self.look_px = c.get("look_around_px", (40, 140))
        self.misclick_p = c.get("misclick_prob", 0.02)

    # --- 跟线时的"修正不及时"：返回一个额外的横向偏移（像素，带符号）---
    def overshoot_offset(self):
        if not self.enabled or random.random() >= self.overshoot_p:
            return 0.0
        lo, hi = self.overshoot_px
        return random.uniform(lo, hi) * random.choice((-1, 1))

    # --- 偶尔停下来"看方向" ---
    def pause_seconds(self):
        if not self.enabled or random.random() >= self.pause_p:
            return 0.0
        return random.uniform(*self.pause_sec)

    # --- 真人会左右扫视，不会死盯正前方 ---
    def look_around_dx(self):
        if not self.enabled or random.random() >= self.look_p:
            return 0
        lo, hi = self.look_px
        return int(random.uniform(lo, hi) * random.choice((-1, 1)))

    # --- 交互手滑 ---
    def misclick(self, rate=None):
        if not self.enabled:
            return False
        return random.random() < (self.misclick_p if rate is None else rate)


def reactive_delay(threat, base_fast=0.12, base_slow=0.45, fatigue=None):
    """与**刺激强度相关**的反应延迟 —— 这是最重要的非机器特征。

    threat ∈ [0,1]：怪越近/越危险越接近 1。真人越危险反应越快；
    脚本用固定延迟，因此"延迟与刺激无关"本身就是可被拟合的签名。
    """
    t = max(0.0, min(1.0, float(threat)))
    mean = base_slow + (base_fast - base_slow) * t
    d = random.gauss(mean, mean * 0.18)
    if fatigue is not None:
        d *= fatigue.speed_factor
    return max(0.05, d)


def just_enough(current, threshold, tolerance=0.12):
    """「只求过线」判据：够用就停，不追求最优。

    小橘的目标函数是"刷到不被判消极的分数就行"，从不追求最优 —— 这一点必须抄。
    返回 True 表示已达阈值（含容差），可以收手。
    """
    return current >= threshold * (1 - tolerance)

