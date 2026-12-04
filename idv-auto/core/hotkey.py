"""全局热键监听：对局中按一下键就打一个语义标记。

为什么需要：
    对局是 8-12 分钟、手不离键盘的连续操作，不可能中途切终端去写标记文件。
    但"哪一帧在用智者技能"是整个 L2 阶段最关键的一条信息。
    → 用全局热键（只**读**按键状态，不注入、不钩子）把打标记降到一个按键的成本。

⚠️⚠️ 与 MuMu 模拟器自带快捷键的冲突（2026-09-27 实测踩过）⚠️⚠️
MuMu 12 官方默认快捷键（已查证）：
    截屏 = **F9**        全屏 = **F11**       显示/隐藏按键提示 = **F12**
    老板键 = Alt+Q/Z    迷你模式 = Alt+G     置顶 = Ctrl+T     隐藏工具栏 = Alt+T
    键盘映射 = Alt+1    工具箱 = Alt+2       首页 = Home       返回 = ESC
    音量 = Ctrl+↑/↓     静音 = Ctrl+0/M      切标签 = Ctrl+Tab  切指定标签 = Ctrl+1~9
    缩放屏幕 = Ctrl+滚轮
→ **F9 / F11 / F12 绝对不能用作业务热键**（曾经把"开宝箱"放 F9、"开始撤离"放 F11、
  "一局结束"放 F12，结果 run4 里 7 次 F9 标记全是截图）。
→ 本工具只用 **F3–F8 / F10**，这些不在 MuMu 默认占用表内。
   若仍冲突，可在 MuMu 右上角菜单 → 设置中心 → 快捷键 里改掉，或改本文件的 DEFAULT_MAP。

⚠️ 只用 GetAsyncKeyState 轮询读取，不安装钩子、不注入按键，对游戏是透明的。
"""
import ctypes
import threading
import time

VK_CODES = {
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "PAUSE": 0x13, "SCROLL": 0x91, "INS": 0x2D, "DEL": 0x2E, "HOME": 0x24, "END": 0x23,
}

# MuMu 12 默认占用的键（仅作文档/自检用）
MUMU_RESERVED = {
    "F9": "截屏", "F11": "全屏", "F12": "显示/隐藏按键提示",
}

# 与 MuMu 功能**共用**的键：MuMu 干它的事，我们只 GetAsyncKeyState **读**一下做标记，互不干扰。
# 实测依据（run4）：主人按 F9 截图时系统层**收得到**该键
#   —— 当时它被误映射成"开宝箱"，于是那 7 次 F9 全被记成了开箱，
#      而共享目录恰好同时多出 7 张 PNG，时间戳一一对应。既然收得到，就没必要让出去。
SHARED_KEYS = {
    "F9": "MuMu截屏 + 采样点标记（截图那一刻可与录制帧精确对齐）",
}

# ── 游戏键的 **Windows VK** 码（★ 2026-09-28 加，给"录制路线"用）─────────────────
# ⚠️ 别和 `core/input.py` 的键表搞混：那张表是 **IPC 用的扫描码**（w=17 那种），
#   这里是 `GetAsyncKeyState` 要的 **VK 码**（w=0x57）。两套编码完全不同。
# 为什么需要：录制器原来只录画面，**不录按键** → 事后推不出"按了多久 W"，
#   也就切不出航段。路线规划阶段这条是硬需求（2026-09-28 主人要手动跑一遍路线）。
# 只**读**按键状态，不注入、不钩子（同本文件顶部纪律）。
GAME_KEY_VK = {
    # 移动 / 战斗
    "W": 0x57, "A": 0x41, "S": 0x53, "D": 0x44,
    "SHIFT": 0x10, "SPACE": 0x20, "CTRL": 0x11, "ALT": 0x12,
    # 交互 / 技能 / 道具
    "F": 0x46, "H": 0x48, "L": 0x4C, "R": 0x52, "E": 0x45, "Q": 0x51,
    "V": 0x56, "B": 0x42, "T": 0x54, "C": 0x43, "P": 0x50, "G": 0x47,
    "Z": 0x5A, "I": 0x49, "U": 0x55, "X": 0x58, "Y": 0x59, "M": 0x4D, "N": 0x4E,
    "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34, "0": 0x30,
    "TAB": 0x09, "ESC": 0x1B, "`": 0xC0,
    "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
}
#: 录制路线时**默认盯**这些键（只记这几个的状态变化，日志不刷屏）
ROUTE_KEYS = ("W", "A", "S", "D", "SHIFT", "SPACE", "CTRL", "F", "G", "L", "TAB")

DEFAULT_MAP = {
    # ---- 安全区（不被 MuMu 占用）----
    "F3": "一局结束",
    "F4": "开始撤离（含 G 开地图→选撤离点）",
    "F5": "开宝箱（连点 F）",
    "F6": "拾取辞章/物品",
    "F7": "进大门/开始探索",
    "F8": "智者技能·指引线（金=大宝箱 / 蓝=小木箱）",
    # ---- 与 MuMu 共用（见 SHARED_KEYS）----
    "F9": "★截图采样点（MuMu 截屏 → 共享目录无损 PNG）",
    # ---- 以下为 MuMu 保留键，**不要**用作业务键 ----
    # "F11": MuMu 全屏
    # "F12": MuMu 按键提示
    "F10": "遭遇怪物",
}


def assert_no_conflict(mapping=None):
    """自检：业务热键不得占用 MuMu 保留键（SHARED_KEYS 除外）。"""
    m = mapping or DEFAULT_MAP
    bad = sorted((set(m) & set(MUMU_RESERVED)) - set(SHARED_KEYS))
    if bad:
        raise AssertionError(
            "热键与 MuMu 冲突: " + ", ".join(f"{k}({MUMU_RESERVED[k]})" for k in bad))
    return True



class HotkeyListener(threading.Thread):
    """轮询式全局热键（边沿触发）。daemon 线程，随主进程退出。"""

    def __init__(self, on_hit, mapping=None, poll=0.03):
        super().__init__(daemon=True)
        self.on_hit = on_hit
        self.mapping = dict(mapping or DEFAULT_MAP)
        self.poll = poll
        self._stop = threading.Event()
        self.user32 = ctypes.windll.user32

    def run(self):
        held = {k: False for k in self.mapping}
        while not self._stop.is_set():
            for name, label in self.mapping.items():
                vk = VK_CODES.get(name)
                if vk is None:
                    continue
                down = bool(self.user32.GetAsyncKeyState(vk) & 0x8000)
                if down and not held.get(name):
                    held[name] = True
                    try:
                        self.on_hit(name, label)
                    except Exception:
                        pass
                elif not down:
                    held[name] = False
            time.sleep(self.poll)

    def stop(self):
        self._stop.set()


class KeyLogger(threading.Thread):
    """记录**按键按下/松开**（边沿触发，带时间戳）。给"录制路线"用。

    为什么要有它：录制器原来只录**画面** → 事后只能看到"人走过去了"，
    看不到"按了多久 W、什么时候松手" → **切不出航段时长**。
    配合画面里现成的 `tools/assist.py::cone_angle`（视场锥=朝向），
    两者一合就是完整航段：**「以朝向 θ 按住 W 走了 3.2s」**。

    只轮询 `GetAsyncKeyState` 读取，**不注入、不装钩子**（同本文件纪律）。
    `on_change(key, state, t)`：`state` ∈ {"down","up"}，`t` = 相对启动的秒数。
    """

    def __init__(self, on_change, keys=None, poll=0.02, t0=None):
        super().__init__(daemon=True)
        self.on_change = on_change
        self.keys = tuple(keys or ROUTE_KEYS)
        self.poll = poll
        self.t0 = time.time() if t0 is None else t0
        self._stop = threading.Event()
        self.user32 = ctypes.windll.user32

    def run(self):
        held = {k: False for k in self.keys}
        while not self._stop.is_set():
            for name in self.keys:
                vk = GAME_KEY_VK.get(name)
                if vk is None:
                    continue
                down = bool(self.user32.GetAsyncKeyState(vk) & 0x8000)
                if down != held[name]:
                    held[name] = down
                    try:
                        self.on_change(name, "down" if down else "up", time.time() - self.t0)
                    except Exception:
                        pass
            time.sleep(self.poll)

    def stop(self):
        self._stop.set()


def selfcheck_vk():
    """自检：VK 码是否与 Windows 真值一致（写错一个就是"按键录不进去"的隐患）。"""
    want = {"W": 0x57, "A": 0x41, "S": 0x53, "D": 0x44, "SHIFT": 0x10, "SPACE": 0x20,
            "F": 0x46, "G": 0x47, "L": 0x4C, "TAB": 0x09, "ESC": 0x1B, "1": 0x31, "4": 0x34}
    bad = {k: (GAME_KEY_VK.get(k), v) for k, v in want.items() if GAME_KEY_VK.get(k) != v}
    assert not bad, f"VK 码写错: {bad}"
    assert all(k in GAME_KEY_VK for k in ROUTE_KEYS), "ROUTE_KEYS 里有键不在 GAME_KEY_VK 中"
    return True


if __name__ == "__main__":
    import sys as _sys
    if "--keys" in _sys.argv:          # 只看按键记录器（录路线时用它单独验证）
        print("按键记录器自测（盯 " + "/".join(ROUTE_KEYS) + "，按 Ctrl+C 退出）")
        t0 = time.time()
        kl = KeyLogger(lambda k, s, t: print(f"  {t:7.2f}s  {k:6} {s}"))
        kl.start()
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            kl.stop()
            print("退出")
        raise SystemExit(0)
    print("热键监听自测（按 Ctrl+C 退出）")
    for k, v in DEFAULT_MAP.items():
        print(f"  {k:5} -> {v}")
    lis = HotkeyListener(lambda n, l: print(f"  [HIT] {n} {l}"))
    lis.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        lis.stop()
        print("退出")
