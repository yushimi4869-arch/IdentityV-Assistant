"""minitouch 通道（evdev 直写）—— **转向专用**，补上 IPC 缺的那一环。

★★★ 为什么必须有它（2026-09-29 夜场 C 班真机诊断，完整依据见 `docs/context/DECISIONS.md`）：

  MuMu 的 `external_renderer_ipc.dll` **只导出 4 个输入函数**
  （`nemu_input_event_touch_down` / `touch_up` / `key_down` / `key_up`）——
  **没有 `touch_move`、没有任何 `mouse_*`**（本班用 ctypes 逐个 getattr 探过）。
  而项目原来靠 `IpcInput.drag()`「**反复 touch_down 到新坐标**」冒充滑动 ⇒
  游戏把它读成**点击 = 左键 = 挥刀**，**视角根本不转**。

  真机后果（300s 一局）：`寻路扫描` 88 次 / `寻路前进` 0 次 / 背包峰值 **60**、
  看门狗 L3 连续 7 次「掉头 180°」而**帧差恒 0.01（零位移）**、角色贴墙卡死。
  ⇒ **能走直线、不能转向** ⇒ 撞墙即永久卡死 ⇒ **产出永远 0** ⇒ 撤离链永远走不到。

  minitouch 把事件**直接写进 `/dev/input/event*`**（绕开 Android InputManager），
  协议里有 **`m`（move）** —— 正是 IPC 缺的那一环。
  **真机 POC 实测（同一局）**：右拖 400px → 视角转到全新区域；再连转 ≈184° +
  键盘前进 1.6s → **角色从贴墙卡死走进开阔森林**（`logs/_mt_after.png` / `logs/_turn_after.png`）。

协议（socket，LF 分隔；`c` = commit，**每条都要跟**）：
    d <contact> <x> <y> <pressure>   # 按下
    m <contact> <x> <y> <pressure>   # 移动  ← ★ IPC 没有这个
    u <contact>                      # 抬起
    c                                # 提交（不发等于没做）
握手（连上后立刻会收到）：
    v <version>
    ^ <max-contacts> <max-x> <max-y> <max-pressure>
    $ <max-pressure>

坐标映射（设备**竖屏** 1080x1920 ← 游戏**横屏** 1920x1080；与 NOTES.md 同式、
也与 `IpcInput._xy(transform="rotate")` 同式，只是那条路本来就不通）：
    evdev_x = dev_max_x - game_y
    evdev_y = game_x
⚠️ `dev_max_x/dev_max_y` **从握手读**（不写死），换分辨率/换实例自动适配。

⚠️ 本模块只负责**发事件**。它**不**参与决策，也不碰键盘（键盘仍走 IPC，已实测有效）。
⚠️ 一切都是**可回退**的：`config.TOUCH["backend"]="ipc"` ⇒ 一个字节都不走本模块（D006）。
"""
import glob as _glob
import os
import socket
import subprocess
import sys
import time

from .input import _release_on_exit

# MuMu 自带 adb 的常见位置（版本号目录会变，所以用 glob）。
_ADB_GLOBS = [
    r"C:\Program Files\Netease\MuMu\nx_device\*\shell\adb.exe",
    r"C:\Program Files\Netease\MuMu*\nx_device\*\shell\adb.exe",
]
# adb 端口规律：实测 `--inst 2` ⇒ `127.0.0.1:16448`（= 16384 + 32×2，与 MuMu 12 的
# `127.0.0.1:16384` 同一套 +32 步进）。连不上就失败，绝不能改控另一个实例。
_ADB_PORT_BASE = 16384
_ADB_PORT_STEP = 32

_DEV_BIN = "/data/local/tmp/minitouch"


class MiniTouchError(RuntimeError):
    pass


def find_adb(explicit=None):
    """找一个可用的 adb：显式配置 → MuMu 自带 → PATH。"""
    if explicit and os.path.isfile(explicit):
        return explicit
    for pat in _ADB_GLOBS:
        hits = sorted(_glob.glob(pat))
        if hits:
            return hits[-1]                     # 版本号最大的那个
    for name in ("adb", "adb.exe"):
        for d in (os.environ.get("PATH") or "").split(os.pathsep):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def find_binary(explicit=None):
    """找 minitouch 二进制：显式配置 → **项目自带** `bin/minitouch_x86_64` → Maa 的常见位置。

    项目自带的那份是 2026-09-29 从 MaaFramework 的 `MaaAgentBinary/minitouch/x86_64`
    拷进来的（39016 字节，SHA256 `31AA8EB22F78F3EE4CE47AC7315847009F0E8EEFA0F694C6A96D9BCCED219013`）
    —— 拷进来是为了**项目自包含**，不必依赖外部那串很长的 runtime 路径。
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cands = [explicit] if explicit else []
    cands.append(os.path.join(root, "bin", "minitouch_x86_64"))
    cands += sorted(_glob.glob(
        r"D:\IDV-auto\**\MaaAgentBinary\minitouch\x86_64\minitouch", recursive=True))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


class MiniTouch:
    """minitouch 客户端（幂等启动 + 持久 socket + 坐标映射）。

    典型用法（`core/motion.py` 只用到 `swipe`）::

        mt = MiniTouch(inst=2, log=print)
        if mt.ensure_started():
            mt.swipe((1400, 540), (1370, 540), ms=200)
    """

    def __init__(self, adb=None, serial=None, binary=None, inst=2, port=1111,
                 log=None, pressure=50):
        self.adb = adb
        self.serial = serial
        self.binary = binary
        self.inst = int(inst)
        self.port = int(port)
        self.log = log or (lambda m: None)
        self.pressure = int(pressure)
        self._sock = None
        self._dev_max = None          # (max_x, max_y) —— 从握手读
        self._max_contacts = None
        self.last_error = None
        self.swipes = 0               # 统计（日志/回归用）
        self._contact_pending = False  # 只有成功提交 u 才认为触点已释放

    # ---------------------------------------------------------------- 发现
    def _resolve_serial(self):
        """只选显式序列号或指定实例；连接失败不能退到其他 adb device。"""
        if self.serial:
            return self.serial
        return "127.0.0.1:%d" % (_ADB_PORT_BASE + _ADB_PORT_STEP * self.inst)

    def _ensure_device(self):
        """缺少指定 device 时有界 connect，再独立核实状态，绝不盲信 stdout。"""
        if self.serial in self._adb_devices():
            return True
        try:
            result = subprocess.run([self.adb, "connect", self.serial],
                                    capture_output=True, text=True, timeout=10)
        except Exception as error:
            self.last_error = "adb connect %s 失败: %s: %s" % (
                self.serial, type(error).__name__, error)
            return False
        if self.serial not in self._adb_devices():
            detail = ((result.stdout or "") + (result.stderr or "")).strip()[:200]
            self.last_error = "目标实例 %s 未就绪（adb connect rc=%s: %s）；禁止切换实例" % (
                self.serial, result.returncode, detail or "无输出")
            return False
        return True

    def _adb_devices(self):
        if not self.adb:
            return []
        try:
            out = subprocess.run([self.adb, "devices"], capture_output=True,
                                 text=True, timeout=10).stdout
        except Exception:
            return []
        devs = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                devs.append(parts[0])
        return devs

    def _sh(self, *args, timeout=15):
        """跑一条 `adb -s <serial> ...`，返回 (rc, stdout+stderr)。"""
        if not self.adb:
            return 1, "没有 adb"
        cmd = [self.adb, "-s", self.serial] + list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except Exception as e:
            return 1, "%s: %s" % (type(e).__name__, e)

    # ---------------------------------------------------------------- 启动
    def ensure_started(self):
        """幂等：已经能用就直接返回 True；否则 push/启动/forward/握手。

        返回 False 时**不抛异常**，原因在 `self.last_error`；调用方应停止转向。
        """
        if self._sock is not None:
            return True
        if not self.adb:
            self.adb = find_adb(self.adb)
        if not self.adb:
            self.last_error = "找不到 adb"
            return False
        self.serial = self._resolve_serial()
        if not self._ensure_device():
            return False
        if not self.binary:
            self.binary = find_binary(self.binary)
        if not self.binary:
            self.last_error = "找不到 minitouch 二进制"
            return False

        # ① 设备上有没有？（推送过的会一直在，除非模拟器重置）
        rc, out = self._sh("shell", "ls", "-l", _DEV_BIN)
        need_push = (rc != 0) or ("No such file" in out)
        if not need_push:
            try:
                if int(out.split()[4]) != os.path.getsize(self.binary):
                    need_push = True          # 大小不符（版本换了）→ 重推
            except Exception:
                need_push = True
        if need_push:
            rc, out = self._sh("push", self.binary, _DEV_BIN, timeout=60)
            if rc != 0:
                self.last_error = "push 失败: %s" % out.strip()[:200]
                return False
            self._sh("shell", "chmod", "755", _DEV_BIN)

        # ② 起进程（先杀掉旧的，避免"端口被占"；killall 不存在时忽略）
        self._sh("shell", "pkill -f %s" % _DEV_BIN)
        self._sh("shell", "nohup %s >/data/local/tmp/mt.log 2>&1 &" % _DEV_BIN)
        time.sleep(0.8)

        # ③ 转发 + 连接
        rc, out = self._sh("forward", "tcp:%d" % self.port, "localabstract:minitouch")
        if rc != 0:
            self.last_error = "adb forward 失败: %s" % out.strip()[:200]
            return False
        for attempt in range(3):
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                s.settimeout(5)
                self._sock = s
                if self._handshake():
                    return True
                self.close()
            except Exception as e:
                self.last_error = "连接失败: %s: %s" % (type(e).__name__, e)
            time.sleep(0.5)
        rc, out = self._sh("shell", "cat", "/data/local/tmp/mt.log")
        self.last_error = "握手失败；设备日志: %s" % out.strip()[-300:]
        return False

    def _handshake(self):
        """读握手，解析 `^ <max-contacts> <max-x> <max-y> <max-pressure>`。"""
        buf = b""
        t0 = time.time()
        while time.time() - t0 < 3.0:
            try:
                chunk = self._sock.recv(4096)
            except Exception:
                break
            if not chunk:
                break
            buf += chunk
            if b"^" in buf and (b"$" in buf or buf.count(b"\n") >= 3):
                break
        text = buf.decode(errors="replace")
        for line in text.splitlines():
            if line.startswith("^"):
                parts = line.split()
                if len(parts) >= 4:
                    try:
                        self._max_contacts = int(parts[1])
                        self._dev_max = (int(parts[2]), int(parts[3]))
                    except Exception:
                        pass
        if self._dev_max is None:
            self.last_error = "握手里没读到设备分辨率: %r" % text[:200]
            return False
        self.log("[minitouch] 已连接 %s（设备 %dx%d，最多 %s 点）"
                 % (self.serial, self._dev_max[0], self._dev_max[1], self._max_contacts))
        return True

    # ---------------------------------------------------------------- 坐标
    def game_to_evdev(self, x, y):
        """游戏(横屏 1920x1080) → evdev(设备竖屏)。

        `evdev_x = dev_max_x - game_y` / `evdev_y = game_x`
        （就是 NOTES.md 里的换轴公式；`dev_max_x` 从握手来，不写死。）
        """
        if self._dev_max is None:
            raise MiniTouchError("还没握手，拿不到设备分辨率")
        return int(self._dev_max[0] - int(y)), int(x)

    # ---------------------------------------------------------------- 发送
    def _send(self, lines, step_ms=0.0):
        if self._sock is None:
            raise MiniTouchError("minitouch 没启动")
        payload = "".join(l + "\n" for l in lines).encode()
        try:
            self._sock.sendall(payload)
        except Exception as e:
            # 发送失败的结果未知：保留触点记录，不能把断线当作已抬手。
            self._drop_socket()
            raise MiniTouchError("发送失败（连接已断）: %s: %s" % (type(e).__name__, e))
        if step_ms > 0:
            time.sleep(step_ms / 1000.0)

    def swipe(self, p1, p2, ms=250, steps=4):
        """从游戏坐标 `p1` 拖到 `p2`（**真正的拖动**：d → m… → u）。

        `steps` = 中间插几个 `m` 点：**点越多越像真人滑动**（IPC 那条路只能反复 down
        ⇒ 被读成点击；这里是真的 move）。
        ⚠️ 总时长 `ms` 会平摊到各步之间（每步至少 8ms，太快可能被当成瞬移）。
        """
        if not self.ensure_started():
            return False
        (x0, y0), (x1, y1) = p1, p2
        n = max(1, int(steps))
        pts = [(x0 + (x1 - x0) * i / float(n), y0 + (y1 - y0) * i / float(n))
               for i in range(n + 1)]
        step_ms = max(8.0, float(ms) / float(n + 1))
        ex, ey = self.game_to_evdev(*pts[0])
        self._contact_pending = True
        with _release_on_exit(self.release_all):
            self._send(["d 0 %d %d %d" % (ex, ey, self.pressure), "c"], step_ms)
            for pt in pts[1:]:
                ex, ey = self.game_to_evdev(*pt)
                self._send(["m 0 %d %d %d" % (ex, ey, self.pressure), "c"], step_ms)
        self.swipes += 1
        return True

    def tap(self, x, y, ms=60):
        """点一下（游戏坐标）。⚠️ 无鼠标模式下这也是"左键"，会挥刀 —— 慎用。"""
        if not self.ensure_started():
            return False
        ex, ey = self.game_to_evdev(x, y)
        self._contact_pending = True
        with _release_on_exit(self.release_all):
            self._send(["d 0 %d %d %d" % (ex, ey, self.pressure), "c"], ms)
        return True

    # ---------------------------------------------------------------- 收尾
    @property
    def touch_pending(self):
        return self._contact_pending

    def release_all(self):
        """提交抬手；失败保留待释放状态，交由退出路径报告/重试。"""
        if not self._contact_pending:
            return
        if self._sock is None:
            raise MiniTouchError("触点可能仍按住，但 minitouch 已断线，未确认抬手")
        self._send(["u 0", "c"])
        self._contact_pending = False

    def _drop_socket(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None

    def close(self):
        try:
            self.release_all()
        finally:
            self._drop_socket()

    def stop_device_process(self):
        """把设备里的 minitouch 进程停掉（清理用；下回 `ensure_started` 会再起）。"""
        self.close()
        if self.adb:
            self._sh("shell", "pkill -f %s" % _DEV_BIN)
