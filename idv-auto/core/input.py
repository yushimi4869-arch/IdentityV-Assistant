"""控制层：统一输入接口。

两条通道，按场景切换：
  IpcInput        宿主直调 DLL → MuMu 在 VM 层注入。**只支持单指**。
                  不经 guest adbd、不留进程、不开端口 → 环境指纹最小（首选）。
  MinitouchInput  guest 内二进制 → 支持 **最多 10 指**（摇杆 + 按键同时）。
                  ⚠️ 需要 `adb root` + /data/local/tmp 落盘 + 端口转发 → 强环境指纹。

策略：优先把操作设计成「单指可完成」（开自动奔跑让移动与输入解耦），
      只有确实需要双指并按时才降级到 minitouch。

⚠️ 坐标映射未定论：ok-script 里 convert_xy 是被注释掉的，说明它直接传 (x,y)。
   但本机实测必须自行校准 —— 用 tools/input_probe.py 打一次点，看实际落点。
"""
import ctypes
import os
import socket
import subprocess
import time
from contextlib import contextmanager

from . import humanize

ADB = r"D:/TOOL/PTL/platform-tools/adb.exe"
SERIAL = "127.0.0.1:16384"


class InputError(RuntimeError):
    pass


@contextmanager
def _release_on_exit(release):
    """清理失败不能掩盖手势本身的异常；未释放的输入由实例留待重试。"""
    try:
        yield
    except BaseException as original:
        try:
            release()
        except Exception as cleanup:
            original.add_note(f"输入清理失败，需重试 release_all(): {cleanup}")
        raise
    else:
        release()


# ==================== ★ 键盘：PC 扫描码（2026-09-27 新增） ====================
# 缘起：主人指出「MuMu 模拟器的第五人格键位和 PC 一样，按下 G 就能开地图，其他按钮同理」。
#   而我此前只用了 touch_*，把方案做窄了 —— DLL 里**明明还有**：
#       nemu_input_event_key_down / nemu_input_event_key_up / nemu_input_text
#
# ⚑ 为什么这比触摸好（也是本文件最重要的认知）：
#   扫描码是 **PS/2 Set-1 的 PC 键盘扫描码**（esc=1, Q=16, G=34, Shift=42…），
#   **不是 Android keycode** → 说明 MuMu 是把事件当"宿主键盘输入"处理的
#   → 它会走 MuMu 自己的**键位映射**，**等价于真人按键**。
#   好处：① 不必标定任何屏幕坐标（按键就是按键）；② 和 PC 版操作完全一致；
#        ③ 长按就是长按（WASD 移动天然支持），不用再做"点按 toggle"那套。
#
# 证据链：① DLL 导出符号（dumpbin 级别的字符串提取，本机实测）；
#        ② 开源实现 AhabAssistantLimbusCompany 的 `usual_key_code` 表与本表逐项一致。
# ⚠️ 仍未实机验证 —— 见 tools/key_probe.py（发一个键 + 前后帧对比）。
SCANCODE = {
    "esc": 1,
    "`": 41, "~": 41,          # ★ 数字 1 左边那个键（同一个物理键）。MuMu 用它**呼出/收起鼠标**
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "-": 12, "=": 13,
    "backspace": 14,
    "tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "[": 26, "]": 27,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    ";": 39, "'": 40,
    "\\": 43,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    ",": 51, ".": 52, "/": 53,
    "enter": 28, "space": 57,
    "ctrl": 29, "shift": 42, "alt": 56,
    "up": 103, "down": 108, "left": 105, "right": 106,
}
# ==================== 第五人格「加页手记」键位表 ====================
# ★ 权威来源：**游戏内设置界面的键位表**，主人 2026-09-27 11:09 截了 5 张给我
#   （「通用」页 + 「加页手记」页的全部条目）。样本归档在 `pngshots/keymap/`。
#   这比"照抄开源项目的键位表"可靠得多 —— 那是别人游戏的表，版本一变就废。
#
# ✅ = 本轮实机验证过（`tools/key_probe.py`，主人在局内配合）
IDV_KEYS = dict(
    # ---------- 加页手记 · 核心 ----------
    map="g",             # ✅ 打开故事地图（实测：按一次开、再按一次关，是 toggle）
    bag="tab",           # ✅ 打开背包（实测画面变化 28.74%）
    interact="f",        # 交互 / 拾取道具（同一个键，具体哪个看上下文）
    loot_one="f",        # 拾取单个
    loot_all="h",        # 拾取全部 / 展开拾取列表（H 一键两用）
    # ⚠️ **修正（2026-09-27 主人二次确认，推翻此处旧结论）**：
    #   **L = 「揭示真相」，不是撤离，也不是"放弃本局"。**
    #   触发条件很硬：**必须先提交物品；而提交物品必须先回到等待大厅。**
    #   → 所以 L 是**提交之后的收尾动作**，不是"走到出口的捷径"。
    #   旧注释写「L 是撤离…这是撤离链路里最直接的键」是**误记**（当时理解反了），
    #   已作废。见 DECISIONS D027。
    #   ⚠️ 仍未实测按下后的画面 —— 语义已确认，但**前置流程（回大厅→提交）没有样本**。
    reveal_truth="l",
    buy="v",             # 购买道具 / 治疗队友
    switch_job="b",      # 切换角色（等待房间截图里写的是「切换职业」）
    scan="q",            # 扫描
    torch="alt",         # 照明
    mark="t",            # 标记
    talk="c",            # 快捷发言
    photo="p",           # 拍照
    cancel="esc",        # 取消操作
    item1="1", item2="2", item3="3", item4="4",   # 使用道具栏位 1~4

    # ---------- 通用页 ----------
    weapon_skill="r",    # 武器技能
    job_skill="e",       # 职业技能（实测按 E 画面变化 25%，但**效果未识别**）
    jump="space",
    run="shift",         # 奔跑（长按）—— 比旧方案的"点按 toggle"合理得多
    crouch="ctrl",
    mic="f2", listen="f1",
    # ⚠️ 下面两个是**鼠标**，而 IPC **没有 mouse 事件**（导出符号只有 touch / key / text）
    #    → 「武器攻击」「监管者辅助技能」目前**做不了**，只能走触摸模拟（未做）。
    attack="mouse_left",
    assist="mouse_right",

    # ---------- 移动 ----------
    # ⚠️ **不在设置界面的列表里** —— WASD 是 MuMu 的默认映射（"键位和 PC 一样"）。
    forward="w",         # ✅ 实测：按住 1.2s → 场景整体向前推进（树变近、门变大、角色居中）
    back="s", left="a", right="d",   # 未单独验证

    # ---------- 其他 ----------
    recall="0", unmute_pet="i", bell="f3", season_pet="y", invite="u",
)
# 需要"按住"的键（移动 / 奔跑），其余都是"按一下"
HOLD_KEYS = ("w", "a", "s", "d", "shift", "ctrl")


# ==================== IPC 单指 ====================
class IpcInput:
    """复用 IpcCapture 已加载的 lib/handle，避免二次 connect。

    API（来自 MuMu 官方 SDK，ok-script 同源）：
      nemu_input_event_touch_down(handle, display_id, x, y) -> int (>0 = 失败)
      nemu_input_event_touch_up(handle, display_id) -> int
    连续 down 视为拖动。
    """

    name = "ipc"
    max_contacts = 1

    def __init__(self, capture, transform="direct"):
        self.cap = capture
        self.transform = transform      # direct | rotate  （rotate: x,y = H-y, x）
        self.lib = capture.lib
        # 在调用 down 之前记账：异常返回时不能断言事件没有到达模拟器。
        self._pending_keys = set()
        self._touch_pending = False

    def _xy(self, x, y):
        if self.transform == "rotate":
            return int(self.cap.height - y), int(x)
        return int(x), int(y)

    def down(self, x, y):
        cx, cy = self._xy(x, y)
        self._touch_pending = True
        ret = self.lib.nemu_input_event_touch_down(
            self.cap.handle, self.cap.display_id, cx, cy)
        if ret > 0:
            raise InputError(f"touch_down 失败 ret={ret}")

    def up(self):
        ret = self.lib.nemu_input_event_touch_up(self.cap.handle, self.cap.display_id)
        if ret > 0:
            raise InputError(f"touch_up 失败 ret={ret}")
        self._touch_pending = False

    def tap(self, x, y, hold_ms=None, human=True):
        hold_ms = hold_ms if hold_ms is not None else humanize.human_delay(0.055, 0.3) * 1000
        if human:
            x, y = humanize.jitter_point(x, y, 3)
        with _release_on_exit(self.up):
            self.down(x, y)
            time.sleep(hold_ms / 1000.0)

    def drag(self, p1, p2, total_ms=None, human=True):
        pts = humanize.bezier_path(p1, p2) if human else [p1, p2]
        ts = humanize.drag_timeline(pts, total_ms)
        t0 = time.perf_counter()
        with _release_on_exit(self.up):
            for (x, y), target in zip(pts, ts):
                self.down(x, y)
                wait = target - (time.perf_counter() - t0) * 1000.0
                if wait > 0:
                    time.sleep(wait / 1000.0)

    def hold(self, x, y, seconds):
        """按住不放（持续推摇杆）。"""
        with _release_on_exit(self.up):
            self.down(x, y)
            time.sleep(seconds)

    # ---------- ★ 键盘（PC 扫描码，走 MuMu 键位映射）----------
    def _code(self, key):
        if isinstance(key, int):
            return key
        k = str(key).lower()
        if k not in SCANCODE:
            raise InputError(f"未知按键 {key!r}；可用：{sorted(SCANCODE)}")
        return SCANCODE[k]

    def key_down(self, key):
        code = self._code(key)
        self._pending_keys.add(code)
        ret = self.lib.nemu_input_event_key_down(
            self.cap.handle, self.cap.display_id, code)
        if ret > 0:
            raise InputError(f"key_down({key}) 失败 ret={ret}")

    def key_up(self, key):
        code = self._code(key)
        ret = self.lib.nemu_input_event_key_up(
            self.cap.handle, self.cap.display_id, code)
        if ret > 0:
            raise InputError(f"key_up({key}) 失败 ret={ret}")
        self._pending_keys.discard(code)

    def key_tap(self, key, hold_ms=None, human=True):
        """按一下即松开。hold_ms 默认带一点人类抖动（真人按键不是固定 60ms）。"""
        hold_ms = hold_ms if hold_ms is not None else humanize.human_delay(0.05, 0.28) * 1000
        with _release_on_exit(lambda: self.key_up(key)):
            self.key_down(key)
            time.sleep(hold_ms / 1000.0)

    def key_hold(self, key, seconds):
        """按住不放 —— WASD 移动靠它（PC 版就是按住走）。"""
        with _release_on_exit(lambda: self.key_up(key)):
            self.key_down(key)
            time.sleep(seconds)

    def key_combo(self, *keys, hold_ms=90):
        """同时按多个键（如 shift+w 疾跑）。确保任何情况下都会松手。"""
        codes = [self._code(k) for k in keys]
        attempted = []
        with _release_on_exit(lambda: self._release_keys(reversed(attempted))):
            for c in codes:
                attempted.append(c)
                self.key_down(c)
            time.sleep(hold_ms / 1000.0)

    def _release_keys(self, keys):
        errors = []
        for key in keys:
            try:
                self.key_up(key)
            except Exception as error:
                errors.append(error)
        if errors:
            raise InputError("松键失败: " + "; ".join(str(e) for e in errors)) from errors[0]

    @property
    def pending_keys(self):
        """尚未确认释放的 PC 扫描码（包含按下时异常的不确定事件）。"""
        return set(self._pending_keys)

    @property
    def touch_pending(self):
        return self._touch_pending

    def release_all(self):
        """尽力释放所有输入；失败保留记账并抛错，下一次调用会重试。"""
        errors = []
        try:
            self._release_keys(sorted(self._pending_keys))
        except Exception as error:
            errors.append(error)
        if self._touch_pending:
            try:
                self.up()
            except Exception as error:
                errors.append(error)
        if errors:
            raise InputError("输入未全部释放: " + "; ".join(str(e) for e in errors)) from errors[0]

    def _release_modifiers(self, keys):
        for k in keys:
            try:
                self.key_up(k)
            except Exception:
                pass

    def sleep_or_wait(self, seconds):
        """移动层用的统一等待接口。"""
        time.sleep(seconds)

    def close(self):
        self.release_all()


# ==================== minitouch 多指 ====================
class MinitouchInput:
    """多指通道。协议：d/m/u + c 提交 + w 等待（每手势后必须 commit）。

    部署（需 adb root，属强指纹，按需才用）：
        adb root
        adb push <minitouch> /data/local/tmp/minitouch
        adb shell chmod 755 /data/local/tmp/minitouch
        adb shell nohup /data/local/tmp/minitouch -n minitouch &
        adb forward tcp:1111 localabstract:minitouch
    """

    name = "minitouch"
    max_contacts = 10

    def __init__(self, adb=ADB, serial=SERIAL,
                 binary=r"D:/IDV-auto/MAA/resource/minitouch/x86_64/minitouch",
                 port=1111, auto_deploy=False, transform="direct"):
        self.adb, self.serial, self.binary = adb, serial, binary
        self.port = port
        self.transform = transform
        self.sock = None
        self.max_x = self.max_y = 0
        self.contacts = 0
        self._pending_contacts = set()
        if auto_deploy:
            self.deploy()

    # ---- 部署 ----
    def _adb(self, *args, timeout=20):
        return subprocess.run([self.adb, "-s", self.serial, *args],
                              capture_output=True, timeout=timeout)

    def deploy(self):
        self._adb("root")
        time.sleep(1.0)
        self._adb("push", self.binary, "/data/local/tmp/minitouch")
        self._adb("shell", "chmod", "755", "/data/local/tmp/minitouch")
        self._adb("shell",
                  "nohup /data/local/tmp/minitouch -n minitouch "
                  ">/data/local/tmp/mt.log 2>&1 &")
        time.sleep(1.2)
        self._adb("forward", f"tcp:{self.port}", "localabstract:minitouch")

    def connect(self):
        if self.sock:
            return self
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        f = self.sock.makefile("r")
        v = f.readline().strip()          # v 1
        caps = f.readline().strip()       # ^ <contacts> <max_x> <max_y> <pressure>
        f.readline()                      # $ <pid>
        if not caps.startswith("^"):
            raise InputError(f"minitouch 握手异常: {caps!r}")
        _, c, mx, my, _p = caps.split()
        self.contacts, self.max_x, self.max_y = int(c), int(mx), int(my)
        return self

    def close(self):
        if self.sock:
            self.release_all()
            self.sock.close()
            self.sock = None

    def _cmd(self, s):
        self.sock.sendall((s + "\n").encode())

    def _commit(self):
        self._cmd("c")

    def _scale(self, x, y):
        # evdev 轴通常是竖屏；横屏游戏需重推映射（换分辨率/换模拟器后必须重校准）
        if self.transform == "rotate":
            return int(self.max_x - y), int(x)
        return int(x), int(y)

    def down(self, x, y, contact=0, pressure=50):
        sx, sy = self._scale(x, y)
        self._pending_contacts.add(contact)
        self._cmd(f"d {contact} {sx} {sy} {pressure}")
        self._commit()

    def move(self, x, y, contact=0, pressure=50):
        sx, sy = self._scale(x, y)
        self._cmd(f"m {contact} {sx} {sy} {pressure}")
        self._commit()

    def up(self, contact=0):
        self._cmd(f"u {contact}")
        self._commit()
        self._pending_contacts.discard(contact)

    def release_all(self):
        errors = []
        for contact in sorted(self._pending_contacts):
            try:
                self.up(contact)
            except Exception as error:
                errors.append(error)
        if errors:
            raise InputError("触点未全部释放: " + "; ".join(str(e) for e in errors)) from errors[0]

    def tap(self, x, y, hold_ms=60):
        with _release_on_exit(self.up):
            self.down(x, y)
            time.sleep(hold_ms / 1000.0)

    def drag(self, p1, p2, total_ms=None, human=True):
        pts = humanize.bezier_path(p1, p2) if human else [p1, p2]
        ts = humanize.drag_timeline(pts, total_ms)
        t0 = time.perf_counter()
        with _release_on_exit(self.up):
            if pts:
                self.down(*pts[0])
            for (x, y), target in zip(pts[1:], ts[1:]):
                self.move(x, y)
                wait = target - (time.perf_counter() - t0) * 1000.0
                if wait > 0:
                    time.sleep(wait / 1000.0)

    def hold(self, x, y, seconds):
        """按住不放（持续推摇杆）。"""
        with _release_on_exit(self.up):
            self.down(x, y)
            time.sleep(seconds)

    def sleep_or_wait(self, seconds):
        time.sleep(seconds)


def open_input(capture, prefer="ipc", **kw):
    """打开输入通道。要求 capture 已 connect。"""
    if prefer == "ipc":
        if not hasattr(capture.lib, "nemu_input_event_touch_down"):
            raise InputError("该 DLL 没有 IPC 触摸接口，只能走 minitouch")
        return IpcInput(capture, **kw)
    return MinitouchInput(**kw).connect()
