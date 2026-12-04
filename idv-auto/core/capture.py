"""采集层：MuMu external_renderer_ipc 直读 + adb 降级。

实测（2026-09-26，MuMu 12 实例 0，1280x720，200 帧）：
    IPC 直读   4.65 ms/帧（中位 4.67，P95 5.55）= 215 FPS
    adb screencap  205 ms/帧                    = 4.9 FPS

结论：实时闭环必须用 IPC 通道；adb 只作为连接失败时的兜底。
"""
import ctypes
import os
import re
import subprocess
import time
import queue
import threading
from types import SimpleNamespace
from collections import deque

import cv2
import numpy as np

DEFAULT_EMU_ROOT = r"C:\Program Files\Netease\MuMu"
# MuMu 每个大版本各带一份 SDK DLL，必须用与目标实例匹配的那一份。
MUMU_VERSIONS = ("12.0", "15.0")
DLL_RELATIVE = (
    os.path.join("shell", "sdk", "external_renderer_ipc.dll"),
    os.path.join("nx_device", "12.0", "shell", "sdk", "external_renderer_ipc.dll"),
)
_INSTANCE_RE = re.compile(r"^MuMuPlayer-(\d+\.\d+)-(\d+)$")


class CaptureError(RuntimeError):
    pass


class CaptureTimeout(CaptureError):
    """等待 native capture 超时；句柄已隔离，C 调用并没有被强行取消。"""
    pass


def detect_version(emu_root, instance_id):
    """从 vms/ 目录名反推实例所属的 MuMu 大版本，例如 MuMuPlayer-15.0-2 -> '15.0'。

    实测（2026-09-27）：12.0 实例的串口是 16384，15.0 的实例是 16448；
    两者 SDK 不通用，用错会连不上或抓到错误画面。
    """
    vms = os.path.join(emu_root, "vms")
    if not os.path.isdir(vms):
        return None
    for name in sorted(os.listdir(vms)):
        m = _INSTANCE_RE.match(name)
        if m and int(m.group(2)) == int(instance_id):
            return m.group(1)
    return None


def find_ipc_dll(emu_root=DEFAULT_EMU_ROOT, version=None):
    cands = []
    if version:
        cands.append(os.path.join(emu_root, "nx_device", version, "shell", "sdk",
                                  "external_renderer_ipc.dll"))
    for v in MUMU_VERSIONS:
        cands.append(os.path.join(emu_root, "nx_device", v, "shell", "sdk",
                                  "external_renderer_ipc.dll"))
    cands.append(os.path.join(emu_root, *DLL_RELATIVE[0].split(os.sep)))
    for p in cands:
        p = os.path.abspath(p)
        if os.path.exists(p):
            return p
    return None


# ---------------------------------------------------------------------------
# ★★★ 2026-09-28 12:3x 修复：**IPC 帧的红蓝通道一直是反的**
#
# 现场：主人说"你的图全部偏蓝色，肯定不正常"。实测（同一时刻，同一实例）：
#     adb exec-out screencap -p（真彩）通道均值 B/G/R = 36.8 / 46.1 / 60.0
#     IpcCapture.grab()  原样        通道均值 B/G/R = **59.9 / 46.0 / 36.8**   ← R、B 对调
#     把 grab() 的结果 R↔B 互换后     通道均值 B/G/R = 36.8 / 46.0 / 59.9   ✅ 吻合
#     逐通道 MAE：原样 26.1 / 26.2  →  互换后 **1.07 / 1.28**
# 根因：`nemu_capture_display` 吐出的是 **RGBA**，而这里写的是 `COLOR_BGRA2BGR`。
# 色相后果（OpenCV H，0~179）：**h' = (120 - h) mod 180**
#     —— 黄(≈22) ↔ 青(≈96)、红(≈2) ↔ 蓝(≈118)、金 ↔ 青；绿/白/黑/**品红**是不动点，
#        所以"紫色怪标记"这类 R≈B 的颜色**恰好**没暴露这个 bug。
# 为什么一直没被发现：① 全部视觉阈值都按**无损 PNG（MuMu F9 原生截图）**标定 —— 那一路是对的；
#     ② 模板匹配（门/箱/导航按钮）用的是**近灰度线稿**，通道互换几乎不影响分数；
#     ③ 少数在**录制帧（IPC）**上标定的色段（如 `hud.RADAR_THREAT_BAND`）则被一起带偏了 ——
#        所以主人当时说怪标记是"红色"，代码在 IPC 帧上按红色扫"一个像素都没扫到"，
#        最后把色段定成了"紫罗兰 H≈116"（= 红色的互换产物）。**主人是对的。**
# 回归：`tools/selftest.py::test_capture_color_order`（合成 RGBA 缓冲区走同一条路径）。
# ⚠️ 历史录制帧（`shots/**` 里 2026-09-28 12:3x 之前录的）**仍是互换色**，
#    离线分析/回归要先用 `legacy_swap()` 换回来，别拿它们重新标定色段。
# ---------------------------------------------------------------------------
LEGACY_SWAP_DEADLINE = "2026-09-28 12:35"


def rgba_buffer_to_bgr(buf, width, height, copy=True):
    """把 IPC 原始缓冲区（RGBA，且**上下颠倒**）变成 BGR ndarray。

    单独抽出来是为了能被离线回归测到（合成一个纯黄 RGBA 缓冲，断言出来还是黄）。
    """
    arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 4))[::-1, :, :]
    if copy:
        arr = arr.copy()
    return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)


def legacy_swap(img):
    """把 2026-09-28 12:3x 之前录制的 IPC 帧换回真彩（R↔B）。

    只对**历史遗留文件**用；运行时拿到的帧已经是真彩，不要再套这一层。
    """
    return img[:, :, ::-1]


# 左上角那块固定 HUD（雷达/地图盘 + 「G 任务」图标）的色相是天然的"色彩空间指纹"：
#    真彩 → 金黄 H≈23-26 ｜ 互换 → 青 H≈96
# 用它来**按文件内容**判定历史样本的空间，而不是按目录名猜
# （同目录里既有主人手采的 F9 原生 PNG，也有程序存的 IPC 证据 JPEG）。
COLOR_PROBE_BOX = (30, 60, 300, 300)   # = hud.RADAR_BOX，故意不 import 避免循环依赖
_GOLD_HUE = (14, 34)
_CYAN_HUE = (88, 106)


def stamp_color_space(img):
    """判这一帧是哪套色彩空间。返回 `"true"` / `"swapped"` / `None`（判不出）。

    `None` 只出现在"那一帧根本没有左上角 HUD"时（加载/黑屏/结算/非 1080p），
    这种情况**不做任何猜测**，交给调用方决定。
    """
    if img is None or img.shape[:2] != (1080, 1920):
        return None
    x1, y1, x2, y2 = COLOR_PROBE_BOX
    sub = img[y1:y2, x1:x2]
    if sub.size == 0 or min(sub.shape[:2]) < 8:
        return None
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    sel = (S > 110) & (V > 140)
    n = int(sel.sum())
    if n < 60:
        return None
    val, cnt = np.unique(H[sel], return_counts=True)
    gold = int(cnt[(val >= _GOLD_HUE[0]) & (val <= _GOLD_HUE[1])].sum())
    cyan = int(cnt[(val >= _CYAN_HUE[0]) & (val <= _CYAN_HUE[1])].sum())
    # ⚠️ 门槛不能按"占全部高饱和像素的比例"定：同一块 ROI 里还可能有**怪的红色标记**、
    #    视场锥高光等，实测能占到一半以上（f_00150：金/青 706 px，而高饱和像素共 1486 px）。
    #    ⇒ 只用"金 vs 青谁压倒谁"来判，两边都不占优才认输。
    if gold + cyan < 0.2 * n:
        return None
    if cyan >= 4 * max(gold, 1):
        return "swapped"
    if gold >= 4 * max(cyan, 1):
        return "true"
    return None                      # 两边都成规模 → 不硬判


def to_true(img):
    """把图片**保证**变成真彩色：判到是历史互换帧就换回来，否则原样返回。

    所有色段判据现在都是真彩色空间（`core/hud.py` 顶部），离线分析历史帧要过这一道。
    """
    if img is None:
        return None
    return legacy_swap(img) if stamp_color_space(img) == "swapped" else img


def imread_true(path, flags=cv2.IMREAD_COLOR, space=None):
    """读图片文件并**保证真彩**（中文路径安全：走 imdecode，不用 cv2.imread）。

    离线分析/诊断工具统一走这里 —— 历史录制帧（`shots/**`）会被自动换回真彩，
    免得又拿互换帧去标色段（2026-09-28 那个 bug 的形态）。

    ⚠️⚠️ **默认（`space=None`）是逐帧判色，对单个文件是脆的**：
       通道互换是**整段录制统一**的属性，但单帧指纹在左上角没 HUD 时（加载/结算/黑屏，
       实测 pre-fix 归档里占 ~30%）判不出 → 那一帧会被**原样**返回（历史互换帧 → 偏蓝）。
       ⇒ **分析整个目录/整段录制**时，先 `probe_color_space(dir)` 定整段空间，
         再把它作 `space=` 传进来 —— 判不出的帧会**继承**整段裁决。

    Args:
        space: `None`（逐帧兜底）/ `"true"` / `"swapped"` / `"mixed"`。
    """
    img = _decode_file(path, flags)
    return to_true(img) if space is None else to_true_with(img, space)


# ===========================================================================
# ★★★ 2026-09-29：色彩空间是**整段录制**的属性，不能只看单帧
#
# 现场：主人再次看到我展示的图偏蓝。根因是我的离线脚本这么写：
#     if capture.stamp_color_space(img) == "swapped": img = legacy_swap(img)
# —— 三张展示帧的左上角探针框**没有高饱和像素**（那些帧的 HUD 不在那块 / 是结算页），
#    `stamp_color_space` 返回 `None` → 我**一个修正都没做** → 互换色（偏蓝）原样输出。
#
# 量化（2026-09-29 实测，`stamp_color_space` 单帧判定）：
#     shots/p0_run1   1010 帧   swapped 701 ｜ None 307 ｜ <2 帧解码失败>
#     shots/newbie1    607 帧   swapped 406 ｜ None 194 ｜ true 1
#     pngshots/p0_evac  12 帧   swapped   7 ｜ None   5
#     pngshots/p0_L_sample 7 帧 None 7（**MuMu 原生真彩** —— 无 HUD，所以判不出，本来就不该动）
#     logs/live（修复后）         true 25 ｜ None 16 ｜ 非 1080p 22
#     logs/diag（新旧混装）       true 8 ｜ swapped 1 ｜ None 7
# ⇒ 结论：**"单帧判不出"既不是"真彩"也不是"互换"**。判不出的帧只能**继承整段裁决**。
#     · "判不出就一律换回" 是错的 → 会砸掉 logs/live 里那 16 张本来就是真彩的帧；
#     · "判不出就不动"    是错的 → 会漏掉 pre-fix 归档里那 ~30% 的互换帧（= 偏蓝图）。
# ===========================================================================
_IMG_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".webp")


def _decode_file(path, flags=cv2.IMREAD_COLOR):
    """中文路径安全解码；**空/损坏文件返回 None 而不抛**（imdecode 空 buf 会 raise）。"""
    try:
        buf = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    try:
        return cv2.imdecode(buf, flags)
    except cv2.error:
        return None


def decide_color_space(t, s, min_votes=1, margin=4):
    """纯逻辑：把 `t` 张真彩票 / `s` 张互换票裁成一个整段空间。返回同 `probe_color_space`。

    裁决规则：
      只有 swapped 票            → "swapped"   （pre-fix 归档的常态）
      只有 true 票               → "true"      （修复后的 `logs/live`）
      两边都有但一边压倒（≥margin 倍）→ 强势那一边（吸收个别单帧假阳/假阴）
      两边势均力敌                → "mixed"     （`logs/diag` 那种新旧混装 → 逐帧兜底）
      一票都没有                  → None        （无从判断 → 保持原样，如 MuMu 原生截图）

    ⚠️ `margin` 的存在是为了吸收**单帧假阳**：实测 `shots/newbie1/grid_555.jpg`
       被单帧指纹误判成 `"true"`（那一帧左侧壁纸的暖色像素压过了假象），
       但同目录 406 张判 `"swapped"` → 406 ≥ 4×1 ⇒ 整段仍是 `"swapped"`，假阳被吸收。
    """
    if t + s < min_votes:
        return None
    if s == 0:
        return "true"
    if t == 0:
        return "swapped"
    if s >= margin * t:
        return "swapped"
    if t >= margin * s:
        return "true"
    return "mixed"


def vote_color_space(imgs, min_votes=1, margin=4):
    """对一批**已加载**的帧投票定整段空间（`decide_color_space` 的薄封装，可单测）。"""
    t = s = 0
    for img in imgs:
        st = stamp_color_space(img)
        if st == "true":
            t += 1
        elif st == "swapped":
            s += 1
    return decide_color_space(t, s, min_votes=min_votes, margin=margin)


def probe_color_space(paths, limit=128, min_votes=1, margin=4):
    """扫一批帧，按**整段录制**判色彩空间。返回 `"true"`/`"swapped"`/`"mixed"`/`None`。

    ★ 为什么要整段判、而不是逐帧判：见上方 2026-09-29 的注释 —— 通道互换是整段统一的
      属性，单帧指纹那 ~30% 判不出的帧只能靠"这一批里判得出的那些"来投票。

    Args:
        paths: 目录路径 / 单个文件 / 文件列表。
    """
    if isinstance(paths, str):
        if os.path.isdir(paths):
            paths = sorted(os.path.join(paths, n) for n in os.listdir(paths)
                           if n.lower().endswith(_IMG_EXT))
        else:
            paths = [paths]
    imgs = []
    seen = 0
    for p in paths:
        if limit and seen >= limit:
            break
        img = _decode_file(p)
        if img is None or img.shape[:2] != (1080, 1920):
            continue
        seen += 1
        imgs.append(img)
    return vote_color_space(imgs, min_votes=min_votes, margin=margin)


def to_true_with(img, space):
    """按 `probe_color_space()` 判出的**整段空间**把一帧变真彩。

    `space="swapped"` → 对**每一帧**（含单帧判不出的）都做 R↔B 换回；
    `space="mixed"`   → 病态混装，逐帧兜底（`to_true`）；
    `space` 为 `"true"`/`None` → 原样返回。
    """
    if img is None:
        return None
    if space == "swapped":
        return legacy_swap(img)
    if space == "mixed":
        return to_true(img)
    return img


def load_dir_true(paths, flags=cv2.IMREAD_COLOR, limit=128):
    """读一批帧并**保证整段真彩**（返回 `(imgs, space)`；解码失败的帧为 None）。

    这是离线分析/回归的推荐入口 —— 先 `probe_color_space` 定整段空间，再逐帧套用。
    """
    if isinstance(paths, str):
        if os.path.isdir(paths):
            files = sorted(os.path.join(paths, n) for n in os.listdir(paths)
                           if n.lower().endswith(_IMG_EXT))
        else:
            files = [paths]
    else:
        files = list(paths)
    space = probe_color_space(files, limit=limit)
    imgs = [to_true_with(_decode_file(p, flags), space) for p in files]
    return imgs, space



class IpcCapture:
    """MuMu IPC 直读。grab() 返回 BGR ndarray（已做颠倒校正 + 通道校正）。

    注意：分辨率由 MuMu 模拟器设置（VM 层）决定，guest 内 `wm size` 改它无效。
    """

    def __init__(self, emu_root=DEFAULT_EMU_ROOT, instance_id=0, display_id=0,
                 version=None, timeout=2.0):
        self.emu_root = emu_root
        self.instance_id = instance_id
        self.display_id = display_id
        self.handle = 0
        self.width = 0
        self.height = 0
        self._buf = None
        self._times = deque(maxlen=120)
        if float(timeout) <= 0:
            raise ValueError("capture timeout 必须大于 0 秒")
        self.timeout = float(timeout)
        self._state_lock = threading.RLock()
        self._grab_lock = threading.RLock()
        self._jobs = queue.Queue()
        self._worker = None
        self._pending = None
        self._quarantined = False
        self._closing = False
        self._closed = False
        self._close_error = None

        # 按实例号自动选对应版本的 SDK（12.0 / 15.0 不通用）
        self.version = version or detect_version(emu_root, instance_id)
        dll = find_ipc_dll(emu_root, self.version)
        if not dll:
            raise CaptureError(
                f"未找到 external_renderer_ipc.dll（根目录 {emu_root}，版本 {self.version}）。"
                f"可用版本目录：{MUMU_VERSIONS}")
        self.dll_path = dll
        self.lib = ctypes.CDLL(dll)
        # 路径参数是 wchar_t*：ctypes 对 Python str 默认映射 c_wchar_p
        self.lib.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        self.lib.nemu_connect.restype = ctypes.c_int
        self.lib.nemu_disconnect.argtypes = [ctypes.c_int]
        self.lib.nemu_disconnect.restype = None
        self.lib.nemu_capture_display.argtypes = [
            ctypes.c_int, ctypes.c_uint, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ubyte),
        ]
        self.lib.nemu_capture_display.restype = ctypes.c_int

    # ---------- 生命周期 ----------
    def connect(self):
        with self._grab_lock:
            if self._closing or self._closed or self._quarantined:
                raise CaptureError("IPC 已关闭或因超时被隔离；请新建采集实例")
            if self.handle:
                return self
            h = self.lib.nemu_connect(self.emu_root, self.instance_id)
            if h <= 0:
                raise CaptureError(
                    f"nemu_connect 失败(handle={h})：检查实例号 / 模拟器是否启动 / "
                    f"路径是否为安装根目录（应含 vms/）")
            self.handle = h
            try:
                self._read_resolution()
                n = self.width * self.height * 4
                if n <= 0:
                    raise CaptureError(f"非法 IPC 分辨率 {self.width}x{self.height}")
                self._buf = (ctypes.c_ubyte * n)()
            except BaseException:
                self.close()
                raise
            return self

    def close(self):
        """关闭；native 尚在写 buffer 时只请求延迟关闭，返回 False。

        应先让输入层 release_all，再调用这里。超时后的 worker 是 daemon；
        若 C 调用永久不返回，句柄/buffer 会保留到进程结束，不能安全强制释放。
        """
        with self._state_lock:
            self._closing = True
            self._closed = True
            if self._pending is not None:
                return False
            if self.handle:
                self.lib.nemu_disconnect(self.handle)
                self.handle = 0
            self._jobs.put(None)
            return True

    @property
    def capture_pending(self):
        with self._state_lock:
            return self._pending is not None

    @property
    def quarantined(self):
        return self._quarantined

    def _capture_worker(self):
        """单 worker 串行调用 DLL；request 自身持有 args 中的 buffer。"""
        while True:
            request = self._jobs.get()
            if request is None:
                return
            try:
                request.result = self.lib.nemu_capture_display(*request.args)
            except BaseException as error:
                request.error = error
            with self._state_lock:
                self._pending = None
                request.done.set()
                if self._closing:
                    # 到这里 native 已返回，才允许 disconnect（也保留 buffer 引用）。
                    try:
                        if self.handle:
                            self.lib.nemu_disconnect(self.handle)
                            self.handle = 0
                    except Exception as error:
                        self._close_error = error
                    return

    def _capture_call(self, *args):
        request = SimpleNamespace(args=args, done=threading.Event(), result=None, error=None)
        with self._state_lock:
            if self._quarantined:
                raise CaptureError("IPC capture 已超时隔离；禁止再次调用同一句柄")
            if self._closing or self._closed:
                raise CaptureError("IPC 已关闭")
            if self._pending is not None:
                raise CaptureError("IPC capture 尚未返回；禁止同句柄并发调用")
            if self._worker is None:
                self._worker = threading.Thread(target=self._capture_worker,
                                                name=f"ipc-capture-{self.instance_id}",
                                                daemon=True)
                self._worker.start()
            self._pending = request
            self._jobs.put(request)
        try:
            completed = request.done.wait(self.timeout)
        except BaseException:
            # Ctrl+C 同样不能取消 native；禁止下一次 capture 复用缓冲区。
            with self._state_lock:
                self._quarantined = True
            raise
        if not completed:
            with self._state_lock:
                self._quarantined = True
            raise CaptureTimeout(
                f"IPC capture 超过 {self.timeout:g}s；已隔离句柄，native 调用仍可能运行")
        if request.error is not None:
            raise CaptureError(f"native capture 异常: {request.error}") from request.error
        return request.result

    def __enter__(self):
        return self.connect()

    def __exit__(self, *a):
        self.close()

    def _read_resolution(self):
        w, h = ctypes.c_int(0), ctypes.c_int(0)
        null_px = ctypes.POINTER(ctypes.c_ubyte)()
        # length=0 + nullptr → 只取分辨率
        ret = self._capture_call(
            self.handle, self.display_id, 0,
            ctypes.byref(w), ctypes.byref(h), null_px)
        if ret > 0:
            raise CaptureError(f"取分辨率失败 ret={ret}")
        self.width, self.height = w.value, h.value

    # ---------- 抓帧 ----------
    def grab(self, copy=True):
        """抓一帧 BGR。copy=False 时返回视图（更快，但下一帧会覆盖）。"""
        with self._grab_lock:
            if not self.handle:
                self.connect()
            t0 = time.perf_counter()
            w = ctypes.c_int(self.width)
            h = ctypes.c_int(self.height)
            ret = self._capture_call(
                self.handle, self.display_id, self.width * self.height * 4,
                ctypes.byref(w), ctypes.byref(h), self._buf)
            dt = (time.perf_counter() - t0) * 1000.0
            if ret > 0:
                raise CaptureError(f"抓帧失败 ret={ret}")
            if (w.value, h.value) != (self.width, self.height):
                raise CaptureError("IPC 分辨率在采集期间变化；请重新连接以分配缓冲区")
            self._times.append(dt)

            # 色彩与上下翻转路径保持原样；同一实例下一次 capture 不能抢先覆盖 buffer。
            return rgba_buffer_to_bgr(self._buf, self.width, self.height, copy=copy)

    @property
    def fps(self):
        if not self._times:
            return 0.0
        return 1000.0 / (sum(self._times) / len(self._times))

    def stats(self):
        if not self._times:
            return {}
        t = sorted(self._times)
        return {
            "n": len(t), "avg_ms": sum(t) / len(t), "med_ms": t[len(t) // 2],
            "p95_ms": t[int(len(t) * 0.95)], "min_ms": t[0], "max_ms": t[-1],
            "fps": 1000.0 / (sum(t) / len(t)),
        }


class AdbCapture:
    """adb 兜底通道。慢（~205ms），仅用于 IPC 不可用时诊断。"""

    def __init__(self, adb=r"D:/TOOL/PTL/platform-tools/adb.exe",
                 serial="127.0.0.1:16384"):
        self.adb = adb
        self.serial = serial
        self.width = self.height = 0

    def connect(self):
        subprocess.run([self.adb, "connect", self.serial],
                       capture_output=True, timeout=10)
        return self

    def close(self):
        pass

    def __enter__(self):
        return self.connect()

    def __exit__(self, *a):
        pass

    def grab(self, copy=True):
        p = subprocess.run(
            [self.adb, "-s", self.serial, "exec-out", "screencap"],
            capture_output=True, timeout=20)
        raw = p.stdout
        img = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise CaptureError("adb screencap 解码失败（试试不加 -p，或用 raw 字节流）")
        self.height, self.width = img.shape[:2]
        return img

    @property
    def fps(self):
        return 4.9


def open_capture(prefer="ipc", **kw):
    """按优先级打开采集通道。prefer='ipc'|'adb'。"""
    if prefer == "ipc":
        try:
            return IpcCapture(**kw).connect()
        except Exception as e:
            print(f"[capture] IPC 不可用({e})，降级到 adb")
    return AdbCapture().connect()
