"""全局配置。所有魔数集中在这里，改这里不用动 core。

⚠️ 带 TODO(L1)/TODO(L2) 标记的值必须等游戏里实测后才能定，现在填的是占位值。
"""

# ---------- 环境 ----------
EMU_ROOT = r"C:\Program Files\Netease\MuMu"
# ✅ 实测（2026-09-27）：第五人格装在 **实例 2**（Android 15 / 1920x1080），端口 16448。
#    5559 与 16448 是同一设备的两个端口。
#    实例 0（16384）是旧的 Android 12 / 720x1280，**没装游戏** —— 早期默认值写错了。
#    MuMu 每个大版本各带一份 external_renderer_ipc.dll，不通用；
#    core/capture.py 会按实例号从 vms/MuMuPlayer-<ver>-<idx> 反推版本自动选 DLL。
EMU_INSTANCE = 2
ADB = r"D:/TOOL/PTL/platform-tools/adb.exe"
ADB_SERIAL = "127.0.0.1:16448"

# ---------- 通道 ----------
# 首选 ipc（单指、无 adb root、设备内零程序、环境指纹最小）。
# 实测（2026-09-26）：加页手记手游端**没有摇杆长按式自动奔跑**，而是**点按 toggle**
#   （点一下就跑，再点取消）→ 移动变成离散点击 → **单指 IPC 完全够用**。
#   → 当前不需要多指，minitouch（需 adb root + 端口转发 + 设备内二进制）暂不启用。
# 仅当后续发现必须"双指同时"（例如边跑边点技能）时，才考虑降级 minitouch。
INPUT_BACKEND = "ipc"               # ipc | minitouch
INPUT_TRANSFORM = "direct"          # direct | rotate  ← 初步验证可用，精确定位待 L1 复核
IPC_DISPLAY_ID = 0

# ---------- PC 对齐基线（2026-11-23） ----------
# 默认迁到 PC；需要回旧模拟器链路时显式改为 "mumu"。当前只完成离线适配，
# PC 分辨率、UI 坐标与鼠标增益尚未实机标定，不能据此宣称可实机通关。
PLATFORM = "pc"                  # pc | mumu
PC_WINDOW_TITLES = ("第五人格", "Identity V")
PC_CAPTURE_BACKEND = "auto"     # auto = WGC → DXCAM → MSS；也可单独指定
PC_CAPTURE_TIMEOUT = 3.0
PC_CLIENT_SIZE = (1920, 1080)    # 尺寸不符直接失败，禁止拉伸坐标
# ★ 2026-11-27：后台 PostMessage 输入（默认关，D006 可回退）。
#   仅在上层启动器显式置 True 时启用；需要管理员权限，否则 UIPI err5。
#   实测 1920×1080 截图对应 1280×720 客户区，消息坐标必须缩放。
PC_INPUT_BACKGROUND = False
# ★ 2026-11-28：正常模式的前台守护（用户要求“自动维护第五人格前台，
#   不在前台就暂停并定点恢复”）。只在 `WindowsInput`（SendInput）生效；
#   后台 PostMessage 通道不需要，也不会抢前台。
#   `SwitchToThisWindow` 在本机实测可从非管理员进程把 IDV 切回前台。
PC_FOREGROUND_GUARD = dict(
    enabled=True,
    attempts=4,          # 每次发现失焦后的尝试次数
    wait_sec=0.35,       # 每次尝试之间的等待；期间不向游戏发任何键
    restore_window=True, # ShowWindow(SW_RESTORE) + SwitchToThisWindow + SetForegroundWindow
)
# ---------- PC 采集防静默降级（Step 3-A.5，D006 可回退） ----------
# 旧行为：主后端（WGC）单次失败就永久降到桌面级 dxcam/mss，且不再探测恢复；
# PC 实测 WGC 会话在窗口失焦/切换后会偶发关闭，静默降级会把整局画质降到桌面合成。
PC_CAPTURE_WGC_RETRIES = 1          # 0 = 旧行为：主后端单次失败即降级
PC_CAPTURE_RECOVER_INTERVAL_S = 5.0  # 0.0 = 禁止降级后自动恢复 WGC
PC_CAPTURE_ALLOW_DESKTOP_FALLBACK = True  # False = auto 模式拒绝降级到桌面级 dxcam/mss

# ---------- 移动 / 转向（★ 2026-09-27 重写：键盘版）----------
# 移动 = **键盘长按 WASD**（`core/motion.py::KeyMotion`）。为什么不是屏幕坐标：
#   MuMu 的第五人格键位与 PC 一样，`core/input.py` 的 IPC 键盘通道传的是 **PC 扫描码**，
#   经 MuMu 键位映射 → 等价真人按键 → **移动完全不需要标定任何屏幕坐标**。
#   实测：按住 `w` 1.2s → 场景整体向前推进（`tools/key_probe.py --key w --hold 1.0`）。
# ⚠️ 此前这里是一套「点按 toggle 奔跑 + run_pt」的坐标，属于**触摸时代**的结论，已作废。
#
# 转向 = **触摸拖动**（IPC 没有 mouse 事件 → 只能在无鼠标模式下拖屏幕）。
#   这不是猜测：`tools/assist.py::_calibrate_turn`（F4）在真机上量过
#   「右拖 200px ⇒ 视角顺时针转约 18.4°」→ `AIM_GAIN = 0.092 °/px`，
#   之后 `aim_at_threat` 用它闭环转向打怪，**用户实战确认可用**。
#   ★ 真源是 `tools/assist.py`；这里是与它对**字面一致**的副本（改了要两边一起改）。
MOTION = dict(
    keys_ready=True,                # 键盘移动：`w` 已实测；`a/s/d` 默认键位、未单独验
    turn_ready=True,                # 转向：锚点与增益都真机标定过
    turn_anchor=(1400, 540),        # ✅ 同 tools/assist.py::TURN_ANCHOR
    deg_per_px=0.092,               # ✅ 同 tools/assist.py::AIM_GAIN（右拖为正=顺时针）
    dead_zone_px=8,                 # 小于此像素的转向量忽略
    max_step_px=350,                # 单段拖动上限（同 assist.AIM_CHUNK：拖太远会出屏）
    # ★★★ 2026-09-30 真机（第 4 局"转向僵硬"）后新增：**锚点抖动**。
    #   实测（`logs/_mapref/exp_turn_dedup.py`，同一局、同一场景）：
    #     命令 +6°（同锚点，第 1 次） → Δ = **-325**（动了）
    #     命令 +6°（同锚点，紧接第 2 次） → Δ = **0**    ← **完全无效**
    #     命令 -6°（换方向） → Δ = **+327**（又动了）
    #     命令 +6°（**等 1.5s** 后仍同锚点） → Δ = **0**  ← 等也没用
    #     命令 +6°（**换锚点**） → Δ = **+82**           ← **立刻恢复！**
    #   ⇒ 不是"等得不够久"，也不是"游戏限位"，而是
    #     **同一个起点的重复 swipe 被游戏去重**。
    #   为什么这条特别致命：`EnterGate.ALIGN` 的偏差**经常需要连续同向修正**
    #   （门一直在准心同一侧）⇒ 第 2、3 条命令**静默失效、偏差纹丝不动**，
    #   而循环还在转 ⇒ 真机表现就是"**越转越僵、转到超时**"（32 条命令未收敛）。
    #   修法：每次转向在基准锚点左右轮换一个偏移（不用随机，便于复现）。
    #   ⚠️ `turn_anchor_jitter_px=0` ⇒ 永远用基准锚点（旧行为，D006 可回退）。
    turn_anchor_jitter_px=60,       # 锚点左右轮换幅度（px）；0 = 关掉抖动
)

# ---------- 触摸通道：**转向**走哪条路（2026-09-29 夜场 C 班新增）----------
# ★★★ 为什么要有这一块（真机实锤，完整依据见 `docs/context/DECISIONS.md`）：
#   MuMu 的 `external_renderer_ipc.dll` **只导出 touch_down / touch_up**
#   （没有 `touch_move`、没有任何 `mouse_*` —— ctypes 逐个 getattr 探过）。
#   项目原来靠 `IpcInput.drag()`「反复 touch_down 到新坐标」冒充滑动 ⇒
#   游戏读成**点击 = 左键 = 挥刀**，**视角根本不转**。
#   真机后果（300s 一局）：`寻路扫描` 88 次 / `寻路前进` 0 次 / 背包峰值 **60**、
#   看门狗 L3 连续 7 次「掉头 180°」而**帧差恒 0.01（零位移）** ⇒ 撞墙即永久卡死
#   ⇒ **产出永远 0** ⇒ 撤离链永远走不到（先修撤离链也白修）。
#   ⇒ 改走 **minitouch**（evdev 直写，协议里有 `m` move）。
#     **真机 POC 已实测**：右拖 400px 视角真的转了；再转 ≈184° + 键盘前进 1.6s
#     ⇒ 角色从贴墙卡死**走进开阔森林**（`logs/_mt_after.png` / `logs/_turn_after.png`）。
#   ⚠️ **可回退**：`backend="ipc"` ⇒ 一个字节都不走 minitouch（旧行为，D006）。
#   ⚠️ 键盘移动（w/a/s/d/shift）**仍走 IPC**（已实测有效），本块只管转向。
TOUCH = dict(
    backend="minitouch",   # "minitouch" | "ipc"（回退开关）
    inst=2,                # MuMu 实例号 → adb serial 按 16384+32×inst 推算（实测 2→16448）
    port=1111,             # adb forward 的本地端口
    adb=None,              # None = 自动发现（MuMu 自带 → PATH）
    serial=None,           # None = 自动（先按实例号推算，连不上再退回 `adb devices`）
    binary=None,           # None = 项目自带 `bin/minitouch_x86_64`
    swipe_ms=250,          # 一次拖动的总时长（ms）
    swipe_steps=4,         # 中间插几个 `m` 点（越多越像真人滑动；IPC 那条路一个都没有）
    # ★「最小转向位移」：小于这个值时**抬到该值再发**（方向不变）。
    #   为什么要它：Android 的 click/drag 判定有 touchSlop（距离阈值），
    #   位移太小的拖动**仍会被读成点击**（= 挥刀）——跟线伺服每拍只有 13px（见 D029）。
    #   ⚠️ **默认 0 = 不抬升**（先保持原样）。真机上要用 `tools/mtouch_probe.py`
    #     标定出"多小的位移还能被认成拖动"之后再定，**别凭空猜**（铁律：拿到样本前不许猜）。
    min_step_px=0,
)

# PC 不复用 Android 的转向锚点/增益；相对鼠标增益已在 2026-11-24 真机标定收口。
# 工作点：**固定 20px 小步**。实测（管理员三轮真机）：
#   · turn_step20 单圈 360° 闭环 peak_step=77（抛物线亚步 77.060）×20 px
#     ⇒ 1541.2 px/360° ⇒ deg_per_px=0.2336（peak_similarity=0.8977）；
#   · 40px 单步增益高 17%~22%（0.2737°/px）、80px 首圈周期 0.2856°/px —— 步长越大增益越高，
#     只有同一 20px 工作点才能让小角度微调与大角度转向共享一条线性曲线；
#   · 单次 SendInput(dx>=80~160) 会被引擎尖峰滤波 100% 吞掉，拆 <=20~40px + 20ms 间隔后 0 丢包。
PC_TOUCH = dict(backend="windows")
PC_MOTION = dict(MOTION)
PC_MOTION.update(
    turn_ready=True,              # 2026-11-24 已获用户正式授权解锁（D006 回退：改回 False 即恢复安全闸拦截）
    turn_anchor_jitter_px=0,      # PC 相对鼠标没有 MuMu 同锚点去重问题
    deg_per_px=0.2336,            # 2026-11-24 真机 turn_step20 单圈 360° 闭环：77.060×20=1541.2px/360°（peak_similarity=0.8977）
    max_step_px=20,               # 固定 20px 小步：对齐 0.2336°/px 工作点，彻底避开 >=80~160px 单发尖峰丢包
    step_sleep_s=0.02,            # 拆段帧间间隔 20ms（防同帧合并丢包；D006 回退：0.0=旧紧循环无等待）
    # ★★★ 2026-12-24（b55，D006 可回退）：**光标居中复位（防无输入镜头漂移）** ★★★
    #   真机 b54f 19:05~19:11：准备房内脚本未发任何转向，镜头却持续自转
    #   （prep_diag 190617→190619 从俯视地板转到书架）；live_snaps/latest.jpg 里
    #   游戏光标停在屏幕右侧边缘 (≈1862,617)，而不是中心 (960,540)。
    #   根因：桌面分身子会话里游戏未能把光标锁在中心，镜头按「光标相对屏幕中心
    #   的偏移」持续偏转；UI 点击后光标停在按钮处/相对转向累积位移后越偏越远，
    #   于是出现「无输入漂移」「轻微动鼠标就大幅转向」。
    #   修法：用 SetCursorPos 静默把光标移回客户区中心 (960,540)（不产生原始鼠标
    #   位移，不会反向带动镜头）：
    #     ① 每次 UI tap / 带坐标 mouse_click / drag 之后；
    #     ② 每次相对转向小步 move_relative 之后（防止累积到屏幕边缘）；
    #     ③ 镜头漂移复位时（`tasks/states.py::_reset_camera_inputs`）。
    #   `cursor_park_enabled=False` ⇒ 一个字节都不做（逐字节恢复旧行为）。
    #   ⚠️ 2026-12-24 b55 真机实测：桌面分身子会话里 `SetCursorPos` 被系统拒绝
#      （[转向] ⚠️ 光标居中复位未生效），本开关保持 **False**；代码保留，
#      本地桌面/有权限环境可改 True 启用（D006 可回退）。
    cursor_park_enabled=False,
    cursor_park_x=960,
    cursor_park_y=540,
    # ★★★ 2026-12-25（b59，D006 可回退）：**分身子会话光标回中（ClipCursor 静默回中 + UI 后兜底）** ★★★
    #   b58 第二轮真机（journal_20261225_110612.log）11:09:11 开局光标在屏幕右下
    #   (1665,1007)，EnterGate 还没发任何转向，镜头每帧 corr 0.5~0.83 持续漂移
    #   12.3s 被 camera_guard abort → 角色整局没出准备房。
    #   分身子会话 `SetCursorPos` 被拒（b55 实测），但 UI tap 用的 SendInput 绝对移动
    #   可用；另外 Windows `ClipCursor` 临时夹住光标再发 ±2px 相对位移，可让光标被
    #   系统夹回中心且只产生 4px 原始位移（远小于转向步长，不会反向带偏镜头）。
    #   `cursor_recenter_enabled=True`：每次 UI tap/drag/click 后与漂移复位时回中；
    #   `cursor_recenter_after_turn_enabled=True`：每条 turn_deg/pitch_deg 结束后再
    #   静默回中一次（仅 ClipCursor/SetCursorPos，不用 SendInput 绝对兜底，避免抵消转向）；
    #   `cursor_recenter_allow_sendinput_fallback=True`：仅在 UI 点击后/漂移复位时允许
    #   SendInput 绝对移动兜底（地图/大厅中安全，3D 内只在漂移复位时最后手段）。
    #   全 False + cursor_park_enabled=False ⇒ 逐字节恢复 b58 行为。
    cursor_recenter_enabled=True,
    cursor_recenter_after_turn_enabled=True,
    cursor_recenter_allow_sendinput_fallback=True,
)

# ---------- 分辨率 ----------
# 必须在 MuMu 模拟器设置（VM 层）里改；guest 内 `adb shell wm size` 对 IPC 无效。
# 更高分辨率 → 模板/OCR 更准，但推理更慢。建议 1600x900 或 1920x1080 折中。
SCREEN = (1920, 1080)               # (宽, 高)  ✅ 实测确认（实例 2 IPC 抓帧）

# ---------- 节奏 ----------
LOOP_TICK = 0.04                    # 主循环间隔（闭环约 25Hz）
GRAB_HZ_TARGET = 20                 # 闭环采样上限，别跑满 215FPS 空烧 CPU
OCR_ONLY_WHEN_NEEDED = True         # 全屏 OCR 一帧 100ms+，只做局部

# OCR 加速：走 onnxruntime 的 CUDA provider（rec 段是瓶颈，占 ~80%）。
# ⚠️ 2026-09-27 实测本机**用不了**：onnxruntime-gpu 1.26 要 CUDA 12 ABI
#    （cublasLt64_12.dll / cudnn64_9.dll），而机器上装的是 CUDA **13.2**（DLL 名 *_13）。
#    开了也只会**静默退回 CPU** —— 所以这里默认 False，并且 `hud.get_ocr()` 会实建一次
#    session 去核验，不靠"provider 列表里有 CUDA"这种假信号。
# ★★ 2026-10-01 已修通并**开启**（用户拍板换 onnxruntime-gpu）。修了三处：
#    ① `onnxruntime`（CPU 版）→ **`onnxruntime-gpu` 1.21.0**（同名冲突不能共存，必须换包）；
#    ② **CUDA 依赖 DLL 的搜索路径**：`onnxruntime_providers_cuda.dll` 加载时要的
#       `cudart64_12/cublasLt64_12/cudnn64_9` 全在 `site-packages/torch/lib/`（torch-cu128
#       自带），但**不在 Windows DLL 搜索路径** ⇒ `LoadLibrary error 126` ⇒ 静默退 CPU。
#       修法 = `hud._prime_cuda_dll_dirs()` 在 import onnxruntime **之前**把目录前置进 PATH
#       （实测 `os.add_dll_directory()` **不够**）；
#    ③ `hud.ocr_model_path()` **硬编码了 PP-OCRv3 模型名**，而 rapidocr 1.4.4 自带的是
#       **v4** ⇒ 探针把不存在的路径喂给 session，`NoSuchFile` 被 `except` 吞成
#       "CUDA 不可用"（假信号，卡了好几天）。已改为自动探测包内实际模型。
#    实测（全屏 OCR）：CPU 档 1326ms / CPU 时间 9266ms（占满 ~7 核）；
#    GPU 档 463ms / CPU 时间 **453ms** ⇒ **CPU 占用降到 1/20**，墙钟快 2.9×。
#    真实 EP 三个模型全为 CUDAExecutionProvider（det/rec/cls）。
# 回退：改回 False 即回 CPU 档（行为与旧版完全一致，已验证）。
OCR_USE_GPU = True
# ★ 2026-12-07 b30（D006 可回退）：**GPU provider 后端选择**（仅在 OCR_USE_GPU=True 时生效）。
#   "auto" = CUDA 优先 → DirectML 兜底 → 都不可用退 CPU；
#   "cuda" = 只用 CUDA（不可用即 CPU）；"dml" = 只用 DirectML；"cpu" = 纯 CPU。
#   `hud.gpu_provider_available()` 按本键实测选择，`get_ocr()` 只把对应 provider 的开关
#   （det/cls/rec_use_cuda 或 det/cls/rec_use_dml）传给 RapidOCR。
#   D006 回退：`OCR_GPU_PROVIDER="cpu"` 或 `OCR_USE_GPU=False` ⇒ 逐字节旧 CPU 行为。
OCR_GPU_PROVIDER = "auto"
# ★ 2026-12-07 b30（D006 可回退）：**单帧共享全屏 OCR**。
#   事故（journal_20261207_001354.log L1344-1365，IVA CPU-ORT）：EXIT_SUBMIT_WAIT 每拍
#   4~5 次全屏 OCR（poll_settle / backpack_value / prep / _exit_prompts / _step_prep_safebox）
#   串行跑 7~9s。True = `core.percept.Perception` 对**同一帧**只跑一次 `OCR_FULLSCREEN`，
#   `settle / submit / ui_mode / fullscreen_ocr_items`（准备房封缄柜复用）共享同一次结果。
#   False = 每个 reader 各跑各的（逐字节旧行为）。
OCR_SHARE_FULLSCREEN_PER_FRAME = True

# ---------- 主图定位 / 干净地板掩码（D006 可回退） ----------
MAP_ALIGN = dict(
    # False = 旧固定色段 floor_mask（含背景渐晕泄漏），仅用于离线对照回退。
    fog_suppress=True,
    # Step 2：完整 MAP_PANEL 大平移搜索；False = 旧紧裁窗定位（仅 D006 对照）。
    panel_search=True,
    strict_single_frame=True,
    search_radius_px=150,
    min_input_mask_px=800,
    panel_min_score=0.03,
    min_containment=0.80,
    # Step 3-A.5 收紧：PC 早局 1 房圆形迷雾 seq_049 曾以 0.0082 峰差/0.270 边缘一致度假阳放行
    # （偏差 125.5 px）。Step 2 全部 52 帧真值最小峰差 0.0492、最小边缘一致性 0.6667；
    # PC 早局 2 房 seq_054 为 0.0978/0.568，故取 0.025/0.45。回退到 0.005/0.02 即旧行为。
    min_peak_margin=0.025,
    min_peak_ratio=1.005,
    min_edge_consistency=0.45,
    panel_mask_scale=0.5,          # 1.0 = 全尺寸掩码（D006 对照）
    panel_content_precrop=True,    # False = 全面板抑雾后再清 UI（D006 对照）
    ecc_downscale=1.0,             # 0.5 曾试但 resize 开销抵消收益；1.0 为已验证默认
)

# ---------- Step 4（P3）：主图干净掩码 A* 与全局动态轴向导航（D006 可回退） ----------
GLOBAL_ROUTE = dict(
    enabled=False,               # D006 总闸：Step 4 离线验证阶段保持 False，Step 5 接线后再按需开启
    grid_px=4,                   # A* 网格步长（px）：4px 保持 17/17 节点单连通且单次规划 <10ms
    min_clearance_px=3.0,        # 最小贴墙净空（px）：保留 door_mid_w(6.0px)/exit(6.2px) 等窄门通行
    smooth_clearance_px=8.0,     # 字符串拉直净空门槛（px）：保留走廊居中转弯；D006 回退：0.0=退回 min_clearance_px
    preferred_clearance_px=14.0, # 走廊居中偏好半径（px）：软惩罚引导路径走走廊中心
    clearance_weight=1.5,        # 走廊居中软惩罚权重（0.0 = 纯最短路，D006 回退）
    max_waypoint_spacing_px=36.0,# 路径重采样最大间距（px）
    snap_radius_px=24.0,         # 起点/终点落墙时的最大就近吸附半径（px），超限诚实失败不穿墙
    arrive_px=18.0,              # 中间路点到达半径（主图全局坐标 px）
    # ★ 2026-11-29 Step5/P4：旧 55.0 太粗 —— 真机 3 个箱点在 45~52px 外就判 arrived，
    #   扫 3 整圈 0 命中。收紧到 24.0（精确目标）。
    #   D006 回退：把本键改回 55.0 即恢复旧行为。
    goal_arrive_px=24.0,         # 最终精确目标点到达半径（px）
    # 普通「路过房间」锚点保留宽松半径：room_loop 只负责走位，不需要压点。
    goal_arrive_room_px=45.0,
    # 撤离出口门严格半径：必须在门前真正贴住才按 F，不再 55px 外提前交移动端。
    exit_arrive_px=20.0,
    # 最终到达必须同时通过 line_of_sight（防隔墙/隔楼梯栏杆提前误判 arrived）。
    # D006 回退：False = 只看欧氏距离（旧行为）。
    goal_los_required=True,
    # 近距自适应步长：距路点/终点 < step_slowdown_px 时按比例缩短按键时长，防冲过目标。
    # D006 回退：False = 固定用 step_sec（旧行为）。
    adaptive_step_enabled=True,
    step_min_sec=0.28,
    step_slowdown_px=48.0,
    # ★ 2026-12-04 Step6 提速②（logs/.../233036.log 量化：直道上一步只跨 1 个路点就
    #   重新决策，且每拍都按 48px 缩距，长直道被碎成 0.3~0.6s 小步）。
    #   直道共线净空前瞻：从当前点经 wps[idx] 向后续路点累加直线距离，转角 ≤ turn_deg
    #   且 line_of_sight 净空通过才跨中间路点，直道用 straight_step_sec 一次走远。
    #   D006 回退：straight_lookahead_enabled=False 即恢复旧「只看单路点」计算。
    adaptive_step_straight_lookahead_enabled=True,
    adaptive_step_turn_deg=28.0,      # 前瞻判定直道共线的最大允许转角（度）
    straight_step_sec=1.35,           # 跨中间路点的长直道巡航步长（秒；D006 0.0=恒不超 step_sec）
    straight_step_min_dist_px=75.0,   # 触发 straight_step_sec 所需最小前方直道距离（px）
    calib_min_px=10.0,           # 开图动态标定最小有效位移（px）
    probe_clearance_px=6.0,      # 3D 角色胶囊前探与跳点净空要求（px）；D006 回退：0.0=仅查 walkable
    osc_window=6,                # 往复震荡/原地兜圈滑窗步数；D006 回退：0=关闭震荡检测
    osc_span_px=16.0,            # 兜圈包络直径阈值（px）
    reverse_angle_enabled=True,  # D006：夹角反向检测开关（False = 仅用 walk_regress_dist）
    reverse_angle_deg=120.0,     # HANDOFF ⑰ 544 段实测 97% 精度夹角阈值
    reverse_min_moved_px=25.0,   # 判定反向所需的最小实测位移（px）
    reverse_confirm_steps=2,     # 连续反向多少拍触发自愈（防单帧抖动）
    # ★ 2026-11-29 真机缺陷 C①（logs/local_normal_route_20261129_162443.log）：
    #   绿1 入口仅 1 步贴墙标定就把 W 解成 ~45° 系统旋转，(300,513)⇄(305,556)
    #   乒乓 60s；实测夹角 65~85° 永远小于 reverse_angle_deg=120 不触发重标定。
    #   新增「系统性角度漂移」连击判据：连续 N 步实测方向与预测夹角 ≥ 55°（未到 120°）
    #   就就地重反解。D006 回退：angle_drift_deg=0.0 关闭本判据；steps=0 亦关闭。
    angle_drift_deg=55.0,
    angle_drift_steps=3,
    walk_regress_dist=90.0,      # 并列距离回退阈值（px）：偏离本路点历史最近距离超限时触发自愈
    stuck_px=4.0,                # 单拍卡死位移容差（px）
    stuck_steps=3,               # 连续不动拍数阈值：触发绕障/重规划
    max_self_heals=6,            # 单段导航最大自愈次数上限（防止无限反向/重标定循环）
    max_steps=180,               # 单段导航硬步数上限
    time_budget_sec=570.0,       # 整局导航时间预算（秒）；D006 回退：改回 420.0
    # ---------- Step 5 / P4 运行时（D006 回退：enabled=False 时全部不生效） ----------
    open_wait_sec=0.25,          # 按 G 后等地图闸的额外观察窗口（b78: 0.60→0.25；D006 回退 0.60）
    view_retry_gap_sec=2.50,     # 全览 toggle 被误切回我的位置后的补切冷却
    fullview_wait_sec=0.25,      # 点「全览」后等地图稳定的窗口（b78: 0.50→0.25，实测 283/283 首拍即中；D006 回退 0.50）
    step_sec=1.05,               # 一次 WASD 闭环步的按键保持时长
    settle_sec=0.25,             # 一次动作后的最小稳定等待
    cursor_safe_xy=(960, 120),   # 开图/点全览后的安全光标位（脱离右下禁区）
    # 2026-11-30 120625.log：全览覆盖层偶发只画 UI/玩家盘、不画楼层纹理，
    # read_location 仍放行 → green1 常图 WASD 乒乓。纹理二次闸命中后关图重开刷新。
    # D006：fullview_refresh_guard_enabled=False 逐字节回退旧行为。
    fullview_refresh_guard_enabled=True,
    fullview_min_room_sum=1000.0,   # 暖棕房间连通域面积总和下限（异常 0；正常 32091+）
    fullview_min_floor_ratio=0.02,  # 地板掩码占比下限（异常 0.003；正常 0.056+）
    fullview_guard_max_retries=2,   # 单局最多「关图→重开」次数，防止无限刷图
    # ★ 2026-12-07 b34（D006 可回退）：NAV_WALK 里 `_locate()` 报
    #   `view_not_fullview` 且 `view=="unknown"` 的有界重试上限。
    #   旧行为对 `unknown` 无限「关图→NAV_OPEN→重开图」，全览纹理一直读不出
    #   （遮挡/雾）时会在开图循环里原地烧时间。True 语义见 core/global_route.py：
    #   1..N 次只关图重开、不记定位失败；第 N+1 次起关图并计 1 次定位失败
    #   （3 次即 FALLBACK_COOLDOWN 交 Explore 兜底）。`myloc/myloc_pin` 不走本闸。
    #   <=0 = 逐字节旧行为（unknown 也无限重开，不计数）。
    fullview_unknown_max_retries=2,
    # ★ 2026-12-03 fix_210532（D006 可回退）：刚进楼首开绿0 灰厅迷雾极小
    #   （room_sum=0、floor≈0.0076），旧阈值误判空图白等 9s 重开；
    #   >=该值视作正常初始雾不再空重开。0.0 = 沿用旧阈值。
    fullview_initial_min_floor_ratio=0.0045,
    # ★ 进楼首次开图前先沿红毯直走并右转面东再开图（D006 False=旧行为）：
    #   W 1.15s 出南门洞点亮大厅迷雾，+90° 右转正对绿1 门口。
    indoor_entry_advance_enabled=True,
    indoor_entry_forward_sec=1.15,   # 进楼绿0前出南门洞点亮大厅迷雾的 W 时长（秒）
    indoor_entry_turn_deg=90.0,      # 进楼绿0预转朝向角（+90°=右转面东，直指绿1 门口）
    # 2026-11-25 用户拍板：紫箱（全览淡紫小箱图标）优先；一局最多抓 2 个紫箱，
    # 再加绿4雕像的缪斯盒 10000。地图每次重开都重扫，不把首帧没揭示的图标判死。
    purple_chest_priority=True,
    purple_chest_max=2,
    # ★ 2026-11-29 周期性全览扫紫箱间隔（秒）：开图行进点亮迷雾时及时截获新显露的紫箱，
    #   避免玩家圆标停在箱子上遮挡图标。D006 回退：0.0 = 仅每次开图首帧扫一次（旧行为）。
    chest_scan_interval_sec=1.5,
    # ★ 2026-11-29 用户红线：忽略红6下方概率宝藏房（及红1下方稀有宝藏房），不纳入紫箱开启范围。
    #   每项为 f1_master 画布屏蔽矩形 (x1, y1, x2, y2)；D006 回退：() = 不屏蔽。
    purple_chest_exclude_rects=(
        (235.0, 175.0, 325.0, 300.0),   # 红6下方概率宝藏房延伸区
        (295.0, 540.0, 410.0, 650.0),   # 红1下方稀有4箱宝藏房
    ),
    muse_priority=True,
    # 2026-11-25 真机 run9：用户路线为进楼后**先右、逆时针绕一圈**
    # （底部门 → 右侧绿1/wood/mixed → 顶绿3 → 雕像 → 左侧绿5/绿7 → 出口）。
    # 雕像放绿3之后，避免 A* 一开局就选左圈、把人卡在左房（statue 单点仍会到达）。
    loot_targets=("random_chest_green1", "wood_1", "wood_2", "mixed_1", "mixed_2",
                  "random_chest_green3", "statue", "hidden_room_south",
                  ("room_green5", (175.0, 200.0)),
                  ("room_green7", (185.0, 440.0)), "no_chest_green0"),
    # ★ 2026-11-25 轻量闭环原型（默认关，D006 一键回退）：
    #   按 loot_targets 的房间锚点逆时针走，到锚点才扫一次紫箱；普通房间不关图不 Q，
    #   只把扫描命中的紫箱插队；固定槽位（wood/mixed/green7）仍做 Q 收口。
    room_loop_enabled=False,
    # 普通锚点只负责“过房间”，15s 到不了就跳；Q 锚点/紫箱才值得多等。
    room_loop_anchor_timeout_sec=15.0,
    room_loop_first_anchor_timeout_sec=135.0, # 紫箱巡检进楼首个锚点（穿过两扇门走长走廊）超时保护；0=沿用 anchor 超时（D006）
    room_loop_q_timeout_sec=90.0,
    room_loop_chest_timeout_sec=90.0,   # 紫箱插队目标的硬超时
    room_loop_max_target_retries=2,     # 锚点失败重试上限（门卡死另有主动开门链）
    room_loop_q_targets=("random_chest_green1", "wood_1", "wood_2",
                         "mixed_1", "mixed_2", "random_chest_green3"),
    # ★ 2026-11-27 MVP：先只跑 3 个已知箱子锚点，不再追求完整逆时针一圈。
    #   这是 D006 可回退开关；False 时仍走上面的完整 loot_targets。
    simple_route_enabled=False,
    simple_loot_targets=("random_chest_green1", "wood_1", "wood_2"),
    # ★ 2026-11-29 用户权威紫箱全路线（以「修改后区域标注图（正确版本）」+ 11 份紫箱样本对齐 f1_master）：
    #   绿1（3紫箱点）→ 红3/绿2/红4 → 绿3（2紫箱点）→ 绿4（外围+雕像缪斯盒+房内北侧）
    #   → 过绿4后直接撤离，A* 严格沿 红6→绿5→红7→绿7→红8→红0大门 出楼回准备房「封缄柜」提交。
    #   默认关（D006），由 work/local_normal_route.py 显式开启。
    purple_patrol_route_enabled=False,
    purple_patrol_targets=(
        ("green1_chest_sw", (341.0, 350.0)),
        ("green1_chest_nw", (369.0, 277.0)),
        ("green1_chest_ne", (399.0, 283.0)),
        ("green2_pass",     (555.0, 225.0)),
        ("green3_chest_se", (526.0, 170.0)),
        ("green3_chest_nw", (492.0, 128.0)),
        ("green4_se",       (370.0, 113.0)),
        "statue",
        ("green4_sw",       (318.0, 88.0)),
        ("green4_north",    (350.0, 48.0)),
    ),
    # 位置长时间不变就侧移脱困并重规划；都不动才放弃当前锚点。
    stuck_replan_sec=4.5,
    stuck_replan_px=5.0,
    # ★ 2026-12-01 lead（143153 高烛台/右墙卡死 · D006）：入口右侧竖障碍被
    #   f1_walkable.png 误判可走，A* 贴右墙钻牛角尖；卡死且受阻偏右时改为
    #   「往左 a + 往前 w」从中间通道绕行。False=旧 4 象限轮换退避。
    stuck_prefer_left_forward_enabled=True,
    stuck_prefer_left_rect=(290, 480, 360, 570),
    # ★ 2026-12-01 lead（143153 B1 方向感知 · D006）：core/hud.py:803 已判负的
    #   视野扇形 OCR 不落地；改用 A* 首段相对标定探针 vec_d（角色右方）的侧偏量。
    # ★ 2026-12-01 202410 真机回退：开局 vec_w/vec_d 多次为 None，且高烛台宽封带
    #   把 A* 首段变成左外绕；继续默认预转向会强化错误方向。保留机制但默认关闭。
    pre_turn_on_right_enabled=False,
    pre_turn_right_deg=20.0,
    pre_turn_min_side_px=12.0,
    # ★ 2026-11-29 真机缺陷 C②：0.45s 侧移仅 ~10px，滑不出绿1 房间 y≈334 的
    #   未建图家具边沿（3 次重规划直撞同一张桌子）。加到 0.85s（约 15~20px）。
    #   D006 回退：改回 0.45 即恢复旧侧移距离。
    stuck_side_step_sec=0.85,
    # 卡死重规划时向 GlobalNavigator 注入的临时家具阻塞圆半径（px）。
    # D006 回退：0.0 = 不注入（旧行为：set_goal 清空 dynamic_blocked）。
    stuck_obstacle_radius_px=14.0,
    # 窄走廊防堵死保护：若注入临时障碍圆后 A* 失败，逐级减半/弹出回退（D006 False=旧行为）。
    stuck_obstacle_guard_enabled=True,
    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：绕路暴涨守卫。家具圆恰好落在
    #   已被关门扇封死的窄门洞上时 A* 不失败、但绕整圈（真机 70 路点暴涨）；此时按
    #   「绝对增量 ≥ min_delta 且相对倍率 ≥ max_ratio」判暴涨，逐级减半/弹出/清空临时圆。
    #   False = 逐字节旧 narrow_guard 行为（只处理 A* 失败）。
    stuck_obstacle_detour_guard_enabled=True,
    stuck_obstacle_detour_min_delta_px=180.0,   # 绕路暴涨绝对下限（px；<=0 关闭）
    stuck_obstacle_detour_max_ratio=1.8,        # 绕路暴涨倍率下限（plan/base；<=1.0 关闭）
    # ★ 2026-12-01 lead（115857 死路退避防循环 · D006）：窄道保护弹出的临时障碍圆若堵的是
    #   永久死路（深橙斜纹楼梯/虚空），升级为 persistent_blocked 逼 A* 真正绕路（仅当仍有
    #   可行绕路时保留，否则回退旧清空）。False=完全旧行为（弹出即丢弃、恢复原路）。
    stuck_deadend_persist_enabled=True,
    stuck_replan_max=3,
    # ★ 2026-11-29 真机缺陷（201403.log 20:17:33）：门口脱困 3 次后走出 180px，
    #   旧代码不清零 _stuck_replans，打完怪恢复导航首拍就误跳过当前房间目标。
    #   离开本轮卡死原点 >= 该距离（px）即清零 _stuck_replans（避开 10~15px 局部震荡误清）。
    #   D006 回退：0.0 = 永不按位移清零（旧行为）。
    stuck_reset_move_px=25.0,
    # ★ 2026-11-30 真机缺陷（144732.log exit 家具震荡 2.5min）：脱困后退+侧移本身位移
    #   ≥25px 就把 _stuck_replans 误清零，A* 重规划又撞同一家具，永远到不了 3/3 升级。
    #   新增「目标进展闸」：位移达标且确实更接近目标（dist 缩短 ≥ progress_px）才算真脱困；
    #   否则保留计数并续保家具阻塞圆，逼 A* 绕开（橙色 detour）。
    #   D006 回退：stuck_reset_requires_progress=False 恢复旧版纯位移清零。
    stuck_reset_requires_progress=True,
    stuck_reset_progress_px=8.0,
    # ★ 2026-12-05 fix012126（绿3 东南边缘箱漏箱 · D006 可回退）：
    #   追 `map_chest_*` 插队/补猎紫箱时，进展闸「位移但未更接近目标」累计
    #   ≥ chest_pocket_clear_min_gate 次 ⇒ 清除/收缩**圆心落在箱目标点**
    #   chest_pocket_clear_radius_px 内的动态家具阻塞圆（只动动态注入圆，
    #   墙/静态障碍/persistent_blocked 不动），允许末米直逼近；清圆后进展闸
    #   计数清零一次且同一箱点只清一次。非箱目标逐字节不变；False = 旧行为
    #   （续保家具圆，A* 继续绕圈直至 90s 硬超时 skip）。
    chest_pocket_clear_enabled=True,
    chest_pocket_clear_radius_px=45.0,   # 箱点口袋半径（px）
    chest_pocket_clear_min_gate=2,       # 进展闸续保累计次数门槛（≥该值才清圆）
    # ★ 2026-11-29 真机缺陷（225453.log 22:59:46–23:01:52）：14×11px 家具区来回乒乓 125s，
    #   单步回弹 10–12px > stuck_replan_px(5.0) 反复把 _stuck_since 清零。
    #   新增滑动窗口包围盒判据：连续 >= stuck_box_sec 秒跨度 <= stuck_box_px 即判卡死。
    #   D006 回退：stuck_box_sec=0.0 关闭包围盒判据。
    stuck_box_sec=10.0,
    stuck_box_px=20.0,
    # ★ 2026-12-05 idv_b14_mapview_alignment（撤离段绕墙角 · D006 可回退）：
    #   同一路点连续 N 拍「位移≥8px 但到该路点距离不降」且已贴到路点
    #   ≤wp_advance_near_px：允许把 wp_idx 前进 1（不动 A*、不注入阻塞圆），
    #   每 goal 最多前进 wp_advance_max_per_goal 次；终点路点不适用。
    #   D006 回退：wp_advance_when_blocked=False ⇒ 旧行为（只走 stuck_replan 脱困链）。
    wp_advance_when_blocked=True,
    wp_advance_max_per_goal=3,
    wp_advance_stall_ticks=2,
    wp_advance_near_px=16.0,
    # ★ 2026-12-05 idv_b16_probe_approx（真机 2008 局 · D006 可回退）：
    #   ① `calib_probe_sec`：`set_goal(reset_vectors=True)` 后首拍是**单键探针**，
    #      旧口径吃满 `step_sec`（1.05s）⇒ 20:12:01 探针「w 1.05s」从 entry 房
    #      (1067,771) 一头撞进南墙（漂 41px，且方向与目标相反）。探针只需
    #      `calib_min_px=10px` 位移即可单拍反解，0.35s≈19px 足够。
    #   ★ 2026-12-06（b23）：0.35 → 0.60。奔跑实测 20~24px/s × 0.35s = 7~9px
    #      < `calib_min_px=10.0` ⇒ 四拍连探、±20° 方位角误差；0.60s 稳走 14~18px，
    #      又不至于像 1.05s 那样冲墙 41px。
    #      0.0 = 旧完整步长（逐字节回退）。
    calib_probe_sec=0.60,
    # ★ 2026-12-06（b23，D006 可回退）：**标定期暂停卡死计时**。
    #   标定=按固定探针原地/慢速试键，单拍位移天然 < `stuck_replan_px`；旧版会在
    #   第 1 拍就把标定跳过锚点判成卡死、弃点/侧移打断标定。True = `navigator.status
    #   == "calibrating"` 时只刷新锚点与计时基线、直接不判卡死（死锁仍由
    #   `calib_deadlock_breakout_enabled` 兜底）。False = 逐字节旧行为。
    stuck_pause_during_calib_enabled=True,
    # ★★★ 2026-12-06（b25 · D006 可回退）：**零步禁判卡死（set_goal 后未真正迈步前不判）** ★★★
    #   事故（`journal_20261206_155415.log` 16:06:04→07 / 16:06:11→14）：
    #   单步 ≥3~4s（CPU 全屏 OCR 占用主循环）叠加 `set_goal` 首拍 `navigator.step()`
    #   返回 `keys=[]`（标定/等地图稳定），零步 WASD 就被 `_maybe_replan_stuck` 判
    #   「位置 2.5s 未变」→ 连续弃锚点，整局目标被白白跳过。
    #   契约：只在 `NAV_WALK` 的 `if self._need_goal:` 成功 `_set_goal(obs)` 之后置位
    #   `_stuck_awaiting_first_step=True`；实际经 `act(...)` 成功发出一次 WASD 步进后清零。
    #   期间 `_maybe_replan_stuck` 只刷新锚点/计时/包围盒基线并 `return False`。
    #   直调 `_set_goal() + _maybe_replan_stuck()` 的既有单测不受影响（置位只在 NAV_WALK）。
    #   True = 新行为；False = 逐字节旧行为（未迈步也照样判卡死/弃锚点）。
    stuck_require_step_since_anchor_enabled=True,
    # ★★★ 2026-12-06（b18，D006 可回退）：**标定死锁强脱离** ★★★
    #   事故（`journal_20261206_002557.log` 00:38:39~00:39:59，撤离段距 exit 280px）：
    #   角色被顶在同一位置，四探针各 0.35s 位移仅 4~9px < `calib_min_px=6` ⇒
    #   `calibration_failed`；`_target_failed` 只在原地 `_need_goal=True` 重试，
    #   00:38:49 / 00:39:01 连续两次同点仍不动，6 轮 `_handle_evac_stuck` 也无效 →
    #   00:39:58「已满 6 轮」→ 收工（未撤离）。
    #   结论：**探针失败后没有"先强行脱离再标定"的出口**。
    #   修法：同一目标、同一位置（≤ `calib_deadlock_px`）连续 2 次 calibration_failed
    #   → 奇数轮长后退 `s`、偶数轮转 ±90° 再前移，`mark_camera_turned` 作废旧标定并
    #   复位 goal/phase；**不递增该目标 `_retry`**，每目标最多 `calib_breakout_max` 次，
    #   超限落回原失败链（仍由 `evac_pc_stuck_max_rounds` 兜底）。
    #   ⚠️ `calib_deadlock_breakout_enabled=False` ⇒ 逐字节旧行为（D006）。
    calib_deadlock_breakout_enabled=True,
    calib_deadlock_px=12.0,
    calib_breakout_sec=1.2,
    calib_breakout_max=3,
    # ★ 2026-12-13 P1（D006 可回退）：标定死锁脱困**手段扩展**（r 为第几次强脱离）。
    #   既有手段保持不变（r=1 长后退 s / r=2 转身 ±90° + 前移 w），新增两手：
    #     r=3 斜向滑墙（s+a / s+d 交替）—— 墙角贴死时直线动不了，斜向能顺墙滑开；
    #     r=4 起 180° 掉头长走 w —— 死点是被塞在死角时，只有掉头才能离开。
    #   ⚠️ r>=5 起在「斜向 / 掉头」之间循环（轮数用尽仍失败则由 `calib_breakout_max`
    #      落回原失败链，行为不变）。三个开关全 False ⇒ 逐字节旧行为（D006）。
    calib_breakout_diag_enabled=True,
    calib_breakout_uturn_enabled=True,
    # ★ 2026-12-13 P1（D006 可回退）：**累积位移反解** —— 慢速滑墙时单拍位移恒 <
    #   `calib_min_px`(6px)，四探针连败即 calibration_failed。允许探针多跑
    #   `calib_cum_rounds` 轮，并按「同一按键」把多拍位移**矢量累加**，累计
    #   ≥ `calib_cum_min_px` 且拍数 ≥ `calib_cum_steps` 时据此反解。
    #   False ⇒ 逐字节旧行为（只探 `PROBE_SEQUENCE` 一轮，不足即失败）。
    calib_cum_min_enabled=True,
    calib_cum_min_px=10.0,
    calib_cum_steps=3,
    calib_cum_rounds=3,
    #   ② 粗定位（全览屏幕先验，MapAlign 失配兜底）**不参与**卡死链的两个危险动作：
    #      `stuck_approx_skip_inject`  —— approx 拍不注入临时家具阻塞圆
    #        （20:12:14 据误差 40px 的粗坐标在 (311,511) 落圆 r14，真身在 (351,508)，
    #         A* 从此绕不存在的家具 → 连刷「位移但未更接近」）。
    #      `stuck_approx_skip_abandon` —— approx 拍不「连续 N 次脱困仍不动 → 弃锚点」
    #        （20:12:42 因此弃 green1_chest_sw/nw，绿1 三箱全丢）。
    #      命中时改为强制重开图重新精定位，仍由 `target_timeout_sec` 兜底防死循环。
    #      False = 逐字节旧行为。
    stuck_approx_skip_inject=True,
    stuck_approx_skip_abandon=True,
    # ---------- 2026-12-02 201209 三层避障升级（Batch 2 · D006 可回退） ----------
    # 绿1→红2 敞开门扇后方口袋软避让代价区 `(x, y, r, weight)`：只参与 A* 软惩罚与
    # `_string_pull` 防拉直回穿，**绝不**传给 goal 吸附 / verify_path_clear / 精确端点段，
    # 让正常通行优先走 `y≈254..262` 门洞中线，同时不破坏 `wood_1 (442,284)` 可达性。
    # D006 回退：`()` = 无软代价区（旧路径逐字节等价）。
    door_back_hazard_zones=((444.0, 279.0, 14.0, 12.0),),
    # 三层避障 `STUCK_3D_ESCAPE`（关图调视角 + 3D 地板/障碍物脱困）总开关；
    # False = 完全回退旧开图盲退。
    stuck_3d_escape_enabled=True,
    # 第 N 次卡死重规划升级进入 `STUCK_3D_ESCAPE`（默认 2：第 1 次保留快退侧移，
    # 第 2 次关图调视角）。
    stuck_3d_trigger_replan=2,
    # 窄道障碍保护清空临时障碍圆时立刻升级 `STUCK_3D_ESCAPE`；False = 旧行为。
    stuck_3d_narrow_escalate=True,
    # 跨目标同点防连环空转半径：上一目标因卡死跳过后，下一目标在同点 <= N px 再次
    # 卡死时第 1 次即升级深度 3D 脱困；0.0 = 关闭。
    stuck_3d_same_spot_px=24.0,
    # 单次 `STUCK_3D_ESCAPE` 最多执行 N 次 3D 转向 + 步进探测。
    stuck_3d_max_probes=3,
    # 3D 脱困向前步进 `W` 时长（秒）。
    stuck_3d_step_sec=0.65,
    # 3D 脱困正前方贴脸遮挡时先按 `S` 后退脱离碰撞盒时长（秒）。
    stuck_3d_backoff_sec=0.35,
    # `STUCK_3D_ESCAPE` 单次硬超时（秒）。
    stuck_3d_timeout_sec=10.0,
    # 光流步进验证最小位移阈值（160×90 下采样像素）。
    stuck_3d_min_flow_px=1.2,
    # 3D 正前扇区低于该通畅分即判贴脸遮挡并自动转向最优扇区。
    stuck_3d_center_blocked_th=0.34,
    # 3D 脱困关图后若发现室内门 `[F]` 气泡则顺手开门；False = 不查门。
    stuck_3d_door_check_enabled=True,
    # ★ 2026-12-06 b27（18:56 局 39k 撤离卡 `door_south_w` · D006 可回退）：
    #   `STUCK_3D_ESCAPE` 转向/前探重抓帧后、重开图收尾前，再补查一次最新帧的
    #   `DoorPromptReader`；命中「室内门·未开」且本轮未 door_tried 时当场按 F，
    #   前探已贴门则直接 `door_opened` 收尾回 NAV_OPEN（不把角色再盲转走歪）。
    #   事故 19:09:38：左转 -14° 后前探 W 0.65s 刚好贴门弹出 `indoor_shut 0.981`，
    #   旧版只在进函数顶部查过一次门提示，迈步后 moved=True 直接重开图错失开门。
    #   False = 逐字节旧行为（只在进入 `_tick_stuck_3d_escape` 顶部查一次）。
    stuck_3d_door_check_after_step_enabled=True,
    # ★ 2026-12-20 b49（D006 可回退）：**盲扫脱困（地图实测位移）**。
    #   事故（`journal_20261220_200632.log` 第 3 局）：20:29:16 卡在室内 (384,279) 斜纹块
    #   右下角小口袋（可达集仅 15×11px：x∈[370,385],y∈[269,280]）；`STUCK_3D_ESCAPE`
    #   前探只靠光流判 moved（假阳性）→ 回 NAV 后地图坐标没变 → 再卡 → `same_spot_turn`
    #   ±90° 交替 13 次仍同点 → 锚点被逐个跳过、0 开箱、10 分钟后倒计时耗尽判「迷失」。
    #   同批旧日志 `journal_20261220_001318.log` 已证明该口袋可脱出（先向西/南绕到
    #   y≈293 走廊再向东）。修：`replan_level / same_spot* / narrow_guard / escape_forced`
    #   触发升级时，不再直接进 `STUCK_3D_ESCAPE`（光流判 moved），改为**按住单方向
    #   hold_sec（地图保持开着）→ 下一拍用 `_locate` 读到的地图坐标实测位移，
    #   位移 ≥ min_px 才算脱困**，8 向依次扫（s→a→d→s+a→s+d→w→w+a→w+d，后退/左右
    #   横移优先）。脱困成功后清卡死计数 + `_last_stuck_skip_xy` 并重规划原目标；
    #   8 向全失败 → 冷却 cooldown_sec 后交回原 `STUCK_3D_ESCAPE` 链路。
    #   `stuck_blind_sweep_enabled=False` = 逐字节旧行为。
    stuck_blind_sweep_enabled=True,
    # 每个方向的按住时长（秒）；0.9s × 走速 10px/s ≈ 9px、跑速 25px/s ≈ 22px。
    stuck_blind_sweep_hold_sec=0.9,
    # 判「真脱困」的最小地图位移（px，相对盲扫 origin 的直线距离）。
    stuck_blind_sweep_min_px=8.0,
    # 一次盲扫结束（成功或 8 向全失败）后，再次允许盲扫的冷却（秒）。
    stuck_blind_sweep_cooldown_sec=25.0,
    # ★ 2026-12-30 b82 Fix F（D006 可回退）：盲扫脱困成功后在原点注入临时家具阻塞圆，
    #   防 A* 立刻重规划走回同一死角（R04 (385,280) 连续 3 目标浪费 ~150s，R10 (399,269) 34s）。
    stuck_blind_sweep_inject_origin_enabled=True,
    # ★ 2026-12-31 b87（D006 可回退）：盲扫 8 向全 <1.0px（疑似 UI/交互锁冻结）时
    #   立即关图按一次 ESC 解冻（并复检设置页防误开），不等 STUCK_3D_ESCAPE + 3 轮标定失败。
    stuck_blind_sweep_zero_move_esc_enabled=True,
    # 入口厅的等待房间门也共用 gate 提示；只在入口区域允许按 F，
    # 深处遇到 gate 仍视为大门，不误按离场。
    door_gate_press_entry=True,
    door_entry_gate_y_min=460.0,
    map_chest_intercept=True,    # 全览大宝箱图标反投影插队
    map_chest_dedup_px=35.0,     # 全览宝箱与已访问/队列坐标去重半径
    # ★ 2026-11-30 lead（bug② 紫箱识别到却略过 · D006 可回退，根因见 chest-fix 定界）：
    #   全览模板把「玩家圆点自身」误匹配成紫箱 → 假箱坐标落玩家身上(距2px) → 24px 粗到达
    #   零走位判到达 → Q 错误站位空读 → 假坐标写 visited + 35px 去重把真箱永久压掉。
    map_chest_dot_guard_enabled=True,   # 候选屏幕中心距玩家圆点过近=假阳，跳过（False=旧）
    map_chest_dot_exclude_px=14.0,      # 圆点排除半径（圆点r≈6+模板半宽）
    map_chest_min_dist_px=6.0,          # 反投影后距玩家<该值不立即switch，留待下轮复扫
    # ★ 2026-12-03 002711 修复（D006 可回退）：绿4北真箱 (367.6,39.5) 被 25px 宽吸附拉偏 19.5px
    #   到隔墙另一侧巡检点 (350.0,48.0)，导致连扫 10 次空 Q；默认 False（改回 True 恢复旧吸附）。
    map_chest_anchor_snap_enabled=False, # 反投影坐标落巡检锚点附近→吸附到真刷新点（False=关；True=D006 恢复）
    map_chest_anchor_snap_px=25.0,      # 锚点吸附半径
    map_chest_arrive_px=8.0,            # 紫箱紧到达半径（0=回退 goal_arrive_px；保证最后2m真走过去）
    chest_unlooted_retry_enabled=True,  # Q扫视耗尽但未交Loot→不记visited，重插队首一次（False=旧立即丢）
    chest_q_fail_retry_max=1,           # 未开箱重试上限（0=旧行为）
    q_sweep_step_back_enabled=True,     # 扫视每段转yaw同时退半步，破贴脸/沙发遮挡（False=纯转）
    q_sweep_backoff_sec=0.25,           # 扫视退半步按键时长
    patrol_anchor_q_fallback_enabled=True,  # patrol到*_chest_*锚点且有未looted插队记录→关图Q（False=旧advance）
    q_empty_snap_enabled=True,          # Q段首次空读强制抓帧 q_empty（补视觉证据；False=不抓）
    # ★ 2026-11-30 lead（绿3.5 房中房子路线 · D006 可回退，用户 m02796 拍板）：
    #   181057.log 紫箱 (486.8,114.3) 落在绿3内「地图未标注」的房中房里，静态掩码把
    #   (518,152)->(492,128) 判 LOS 直通，A* 直接顶到未标注外墙前关图 Q 空扫；
    #   未开箱重试又在关图态设 NAV_WALK → align:map_not_open 连 3 次退避 6s。
    #   用户口径：内房编号绿3.5（权威编号图里绿3 只有外轮廓）、**没有可交互门/不按 F**、
    #   进出只有唯一一个门洞，必须有序进出并防困退出。
    #   D006：green35_subroute_enabled=False = 旧单目标直达；
    #         chest_unlooted_reopen_map_enabled=False = 重试仍 NAV_WALK；
    #         pickup_while_map_open_enabled=False = 地图开着不进 Loot 的旧闸。
    green35_subroute_enabled=True,
    # ★ 2026-12-03 fix_210532：绿3.5 参数更新为 210532 真机实测值（南侧玻璃墙 y=120、
    #   东南门柱 y=111..123 后，房内矩形收至南墙内侧；东门航点对齐游戏原生箭头
    #   (513.6,105.5) 的偏北真门洞 y=95..110）。
    #   D006 回退：恢复旧 (454.0,94.0,516.0,126.0)、(522.0,114.0)、14.0。
    green35_rect=(454.0, 94.0, 514.0, 120.0),  # 判据：反投影箱坐标落此矩形=房中房内（南墙 y=120 内侧）
    green35_gate_xy=(522.0, 105.0),            # 唯一出入口（东墙竖线真门洞 y=95..110，仅作航点，不触发门交互）
    green35_gate_arrive_px=10.0,               # 到门航点判到半径（贴住原生箭头再转向，防南墙外提前判到）
    green35_stuck_sec=45.0,                    # 绿3.5 单航点硬超时（0=沿用 target_timeout_sec）
    chest_unlooted_reopen_map_enabled=True,    # 未开箱重试若地图已关 → NAV_OPEN 先重开全览
    pickup_while_map_open_enabled=True,        # 「可拾取」面板开着时即使全览开着也允许进 Loot
    # ★★★ 2026-12-06（b25 · D006 可回退）：**开全览地图跳过被遮挡的冗余 OCR** ★★★
    #   事故（`journal_20261206_155415.log`，IVA CPU-ORT）：`Explore.update()` 在全览地图
    #   覆盖 HUD 期间每 5s 仍调 `p.backpack_value`（CPU OCR 516ms，必返 None）与 `p.prep`
    #   （20ms，读的是被地图盖住的顶部准备栏）⇒ 纯浪费且挤占单步预算。
    #   只跳这两处**开图时 100% 被遮挡且无意义**的 OCR；`pol.poll_pickup`（绿3.5 拾取面板）
    #   与 `settings_page`（误开设置页 ESC 保护）100% 不跳过；`_try_extract` 仍用既有 `_peak`。
    #   True = 开图跳过；False = 逐字节旧行为（照旧读 prep / backpack_value）。
    explore_skip_map_ocr_enabled=True,
    # ★ 2026-12-06（b29 P0-3 · D006 可回退）：**迎战锁期间跳过冗余 OCR**。
    #   现象（`journal_20261206_200921` 三修局）：关图迎战后 `Explore.update()` 每 5s 仍读
    #   `p.backpack_value`（CPU OCR 516ms，战斗期背包被 HUD 遮挡必返 None）与 `p.prep`；
    #   出刀回合本身阻塞 2~6s，这些 OCR 直接挤占下一次出刀预算。
    #   True = 控制器 `_fight_pending` 时跳这两处（与开图跳过同一批，不跳拾取/设置页）；
    #   False = 逐字节旧行为（战斗期照旧读 prep / backpack_value）。
    explore_skip_fight_ocr_enabled=True,
    # ★ 2026-12-07 b30（P0-2 · D006 可回退）：**准备房间（EXIT_SUBMIT_WAIT）跳过冗余 OCR**。
    #   事故（journal_20261207_001354.log L1344-1365）：每拍 4~5 次全屏 OCR 串行 7~9s，
    #   其中 `Explore.update()` 的 `backpack_value` / `prep` 在准备房间被 UI 遮挡、必返空值。
    #   True = `Explore.update()` 在 `_global_route_exit_submit_wait(ctx)` 为真时跳过这两处
    #   （`settings_page` 与 `pol.poll_pickup` 100% 不跳）；False = 逐字节旧行为。
    explore_skip_exit_submit_ocr_enabled=True,
    # True = `GlobalRoute._step_prep_safebox` 优先复用 `Percept.fullscreen_ocr_items()`
    #   （同帧共享 OCR，省掉一次 `_grab_frame` + 一次全屏 OCR）；False = 旧行为
    #   （每次重新抓帧 + 独立 `OCR_FULLSCREEN`）。按 F 之后的新帧复查 Submit 不受影响。
    safebox_share_fullscreen_ocr_enabled=True,
    # ★ 2026-12-01 lead（210342 三问题 · D006）：门逼近无进展中断 + 门附近禁动态落圆。
    #   门闭环复核每轮重读距门不变仍再逼近、卡死又往门口落临时家具阻塞圆自堵窄通道。
    #   no_progress_break=True=复核无进展(<door_verify_progress_px)不再重复逼近直接进扫视；
    #   door_stuck_inject_enabled=False=门相位/近门节点禁落圆。关闭逐项回退旧行为。
    door_approach_verify_no_progress_break=True,
    door_verify_progress_px=3.0,
    # ★ 2026-12-31 b87（D006 可回退）：闭环复核改按「距离是否变近」判定进展，
    #   防止背门走远（8.1→13.9→25.2px）被 abs() 当成“有进展”；False = 旧 abs() 语义。
    door_verify_reject_worse_enabled=True,
    # ★ 2026-12-31 b87（D006 可回退）：门框角侧滑「预算 +1」成功时同步顺延硬超时秒数
    #   （防 1s 后仍被原 _door_t0+timeout 掐断）；0.0 = 旧行为（不顺延）。
    door_slide_extra_budget_sec=8.0,
    door_stuck_inject_enabled=False,
    door_stuck_near_px=120.0,
    # ★ 2026-12-01 lead（210342 问题② · D006）：Q 交 Loot 后不立刻把紫箱标 looted=True。
    #   False=交接 looted=None（不记 visited_chests，留给 Loot 开箱链/巡检重检）；True=旧行为。
    q_loot_mark_looted_enabled=False,
    # ★ 2026-12-02 184617（D006 可回退）：Q 交 Loot 后背包价值增量确认紫箱已开 + 去重配额。
    #   chest_bag_looted_confirm_enabled=False / chest_distinct_quota_enabled=False = 旧行为。
    chest_bag_looted_confirm_enabled=True,
    chest_bag_looted_min_delta=1000,
    # ★ 2026-12-04 215651（D006 可回退）：绿3.5 困房级联修复 + 紫箱增量下限。
    #   chest_confirm_min_purple_delta：交接增量低于该值不占紫箱配额（防绿3.5 内
    #   木箱/秘言箱 +1940 串记成紫箱；真紫箱实测 7000~20000）。0.0 = 旧行为
    #   （只认旧键 chest_bag_looted_min_delta=1000，旧键不动）。
    chest_confirm_min_purple_delta=5000.0,
    #   green35_exit_recovery_enabled：green35_exit 卡死先强制重试退出（清动态阻塞圆+
    #   走唯一出入口），重试耗尽且人仍在房内才放弃；False = 旧直接放弃。
    green35_exit_recovery_enabled=True,
    green35_exit_recovery_max=3,     # 强制重试上限
    #   same_spot_cascade_break_enabled：同点连续跳过 ≥3 个锚点熔断——不再跳过，先清
    #   动态阻塞圆+强制带转角 3D 逃生一次；False = 旧连环跳过。
    same_spot_cascade_break_enabled=True,
    chest_distinct_quota_enabled=True,
    # ★ 2026-12-05 fix012126（绿3 边缘箱漏箱 · D006 可回退）：
    #   插队名额（上限仍 purple_chest_max=2/局，不新增上限键）改按「背包确认
    #   已开箱」消耗：插队目标最终失败（target_timeout / 未开箱重试耗尽 /
    #   卡死放弃）时归还名额，同箱 184617 补插队不耗名额的旧逻辑保留；
    #   日志保留「本局 x/2」口径但 x=已确认数。False = 旧按插队次数消耗逐字节。
    chest_intercept_quota_counts_confirmed=True,
    door_check_radius_px=35.0,   # 室内门卡死检查半径
    door_check_cd_sec=15.0,      # 室内门检查冷却
    # ---------- P4 主动开门（2026-11-24 用户真机指正） ----------
    # 用户原话：全览图能看出路线，但「不知道这里有门得关掉地图交互」。
    # 旧实现只在 navigator 明确 status=failed 且距图节点 door 35px 时才关图，
    # run5 实际是先被门挡住、导航仍报 navigating，于是永远走不到检查。
    # 新链路：全览门图标 / 图节点门 / 连续两拍不动，任一命中就把门当「前置条件」，
    # 关图 → 朝门短步逼近 → 只在 DoorPromptReader 认出「室内门·未开」时按 F
    # （绝不按已开/大门）→ 重开全览继续原目标。D006：door_scan_enabled=False 回退。
    door_scan_enabled=True,
    door_map_trigger_px=72.0,    # 全览门图标距玩家 ≤ 该画布 px 即提前开（不是撞上才开）
    door_on_route_px=30.0,       # 门到「玩家→下一路点」线段的垂距 ≤ 它才算挡路（防乱开侧门）
    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：前向路点前瞻。wp[0] 几乎压在
    #   玩家身上时旧判据退化成「任意方向都算前方」，会把身后的门当挡路；改为跳过距
    #   玩家 < door_route_lookahead_px 的首路点，取更前方路点判门。<=0 = 逐字节旧行为。
    door_route_lookahead_px=12.0,
    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：全览门扫描只认大地图面板 ROI，
    #   排除小地图/左背景黄条假门；同时放开 PC 全览小尺度低饱和细黄线门阈值。
    #   False = 旧全屏扫 / 旧阈值（逐字节旧行为）。
    door_scan_map_roi_enabled=True,
    door_scan_small_scale_relax_enabled=True,
    door_near_px=120.0,          # 停滞兜底：距 MapGraph 门节点 ≤ 该 px 才尝试
    door_stall_px=5.0,           # 单拍位移小于它记一次「没动」
    door_stall_ticks=2,          # 连续两拍没动即触发开门检查（run5 就卡在这里）
    door_stall_max_dist_px=28.0,  # 停滞兜底找门最大距离 px（防顶花瓶柱被 40px 外远门拉进开门相位；D006 0.0=退回 door_near_px）
    # ★ 2026-12-05 idv_b15_stall_door_icon（D006 可回退）：卡在「地图有门图标、图节点没登记」
    #   的门上时的第二兜底。真机 20261205 2008 局撤离段：20:22:13 结算「迷失」（exit 仍差
    #   225px），快照 `202135_060_stuck_replan.jpg` 里 center 房南墙东南角 (1140,597) 有
    #   白色双扇门图标（全览、area≈104、`_scan_map_doors` 识别窗内），但 `f1_nodes.json`
    #   没有 `center_south` door 节点 ⇒ `_nearest_graph_door` 永远找不到；图标又被
    #   `_door_on_route` 垂距筛掉（下一路点在墙后）⇒ stall 兜底整段不成立，20 次开门额度
    #   一次没用，卡 2.5min 到局终。本分支：`_stall_count` 已达 ticks 时按「门不在背后」
    #   的宽方向闸取最近关门图标直接开门（只在已确认卡死时扫，不新增盲按 F）。
    #   False 或 door_stall_icon_px=0 ⇒ 逐字节旧行为（483 条旧用例全绿）。
    door_stall_icon_enabled=True,
    door_stall_icon_px=28.0,      # 卡死点旁全览关门图标最大画布距离 px（0=关闭该分支）
    door_max_count=20,           # 单局最多开 20 次（与 IndoorRoute 上限一致）
    # ★ 2026-12-06 b27（18:56 局 39k 撤离卡 `door_south_w` · D006 可回退）：
    #   P0-1 核心死锁修复——旧版 `_door_open_count >= _eff_stuck_params()[2]`
    #   （stuck_tuning=2 / 撤离时间压 1）是**整局全局**计数：探索期 19:01:39、
    #   19:04:29 开过 2 扇门后 `_door_open_count==2`，撤离时间压 `2 >= 1` 使
    #   `_maybe_begin_door()` 第一行永久返回 False，最后一扇 `door_south_w`
    #   (246.0, 530.1) 倒计时剩 2:15 也推不开直至超时。
    #   True = 整局硬上限仍为 `door_max_count (20)`；`_eff_stuck_params()[2]`
    #   改为按「门位空间聚簇」（半径 `door_skip_radius_px=28px`）计数，只限制
    #   同一门位的重复尝试（100% 兼容 194501 单测：同一扇门按 1 次后仍拦，
    #   换到 >28px 的另一扇门即放行）。
    #   False = 逐字节旧行为（`_door_open_count >= _eff_stuck_params()[2]` 全局锁）。
    door_max_per_spot_enabled=True,
    door_cooldown_sec=8.0,       # 两次主动开门之间的冷却
    door_skip_cd_sec=20.0,       # 同一扇门试过却没提示 → 20s 内不再试
    door_retry_after_press_sec=6.0,  # 按过 F 但门仍是竖线 → 6s 后允许重试（不再等 20s）
    door_skip_radius_px=28.0,    # 同门判定半径（画布 px）
    inventory_enabled=True,      # 局内底部 1~4 道具槽语义识别（武器/嗅盒/夜视）
    inventory_read_cd_sec=0.6,   # 道具槽模板匹配最小间隔（地图关闭时）
    door_approach_steps=3,       # 最少补走步数（门在 1~2px 内也不少于 3 小步）
    door_approach_step_sec=0.18, # 每小步按住时长：奔跑约 4~5px、走路约 2px，防冲过门
    door_approach_step_px=4.0,   # 按全览门距动态加步：步数≈ceil(距离/4px)
    door_approach_max_steps=24,  # 动态步数上限（18s 相位超时内可完成）
    door_prompt_wait_sec=0.18,   # 每小步后重抓帧读门气泡的间隔
    # ★ 2026-11-27：盲 F 只允许 **全览图标明确是关门（source=map）** 的门。
    #   stall 来源只说明“附近有门节点”，全览没图标时门可能本来就开着；再按 F
    #   会把门关回去，21:40 真机已复现卡死。stall 默认禁盲按，先扫视找提示。
    door_blind_f_enabled=True,
    door_blind_f_stall_enabled=False,
    door_blind_f_wait_sec=0.80,
    # 无提示时原地扫视 8×45°=360°；门在背面/侧向时提示才会出现。D006 可关。
    door_sweep_enabled=True,
    door_sweep_views=8,
    door_sweep_deg=45.0,
    door_sweep_settle_sec=0.20,
    # ★ 2026-11-30 lead（bug① · D006）：门逼近闭环复核 + 扫视转后计时。
    #   旧逼近是开环（_door_from_xy 固定、步长按走路估），奔跑态/步长偏差会把人
    #   送过交互窗，扫视 8/8 读不到气泡（seen=None）。door_approach_verify=True：
    #   小步走完仍无提示 → 重开图重读玩家坐标，重算到门距离，仍 > door_interact_px
    #   且未超 door_approach_rounds 轮 → 用新起点再逼近一轮；过冲则反向退一步。
    #   False=步尽直接扫视（旧行为）。door_sweep_settle_after_turn=True：扫视每段
    #   转向**完成后**再计 settle（旧版用转向前 tick 起点，settle 被转向耗时吃掉≈0）。
    door_approach_verify=True,
    door_interact_px=24.0,       # 门交互窗半径：重读后距门 ≤ 该值才算落进窗
    # ★ 2026-12-30 b82（D006 可回退）：门闭环复核更紧逼近半径（0.0 = 回退 door_interact_px）。
    #   实测 journal_20261230_203954.log：12/25 次开门 no_prompt（dist=5.2~14.2px ≤ 24 直接进 8×45° 扫视）。
    door_tight_approach_px=10.0,
    # ★ 2026-12-30 b82（D006 可回退）：门前无提示时复用 gate_visual.measure_brown_gate 侧偏面向修正。
    door_visual_face_enabled=True,
    door_visual_min_ratio=0.18,
    door_visual_ratio_gain=1.35,
    door_visual_turn_deg=22.0,
    door_visual_max_turns=2,
    # ★ 2026-12-06（b23，D006 可回退）：**未标定态不抢跑关图逼近门**。
    #   `set_goal(reset_vectors=True)` 后首拍在标定探针期，`vec_w=None` 时开门相位
    #   会按默认键背向真门走 15s；True = 全览门图标命中但 `navigator.status ==
    #   "calibrating"` 且门距 > `door_interact_px` 时，本拍不进门相位，先让
    #   `NAV_WALK` 跑完 `calib_probe_sec=0.60` 探针标出真实 `vec_w`。贴门
    #   （≤ `door_interact_px`）仍立即进门相位按 F。False = 逐字节旧行为。
    door_defer_until_calibrated_enabled=True,
    door_approach_rounds=2,      # 闭环复核再逼近的最大轮数（受 door_phase_timeout_sec 约束）
    door_sweep_settle_after_turn=True,
    # ★ 2026-12-07 b34（D006 可回退）：**逼近门前先原地转向面对门**。
    #   真机 1080p 全览：门在身后/侧后时 `_door_keys(dx,dy)` 会按旧 vec_w 选 s/a/d
    #   背向门走，逼近 10~20 步也进不了交互窗，最后扫视 8×45° 才碰运气读气泡。
    #   True = `_begin_door` 用 `yaw_delta_deg(vec_w, 门-玩家)` 算出需转角度；
    #   第一拍逼近前 `turn_deg` 一次（≥ door_face_min_deg 才转），成功则后续逼近
    #   固定发 `w` 正面走进门；False = 逐字节旧行为（旧 vec_w 选键）。
    door_face_before_approach_enabled=True,
    door_face_min_deg=35.0,      # 触发转向的最小夹角（度）；小于它视为已大致面向门
    # ★ 2026-12-04 223804（D006 可回退）：门框角侧滑脱角 + 交互窗外禁盲 F
    #   + same_spot 改带转角逃生。真机 223804：直线瞄准门图标中心被门框角/门柱
    #   物理挡住，复核距门恒 36.8px 无进展，扫视 8×45° 也读不到气泡（人仍 > 交互窗），
    #   盲按 F 必空按，随后 same_spot 默认深退＝用户所见「往回走」。
    #   door_corner_slide_enabled=False / steps=0 / rounds=0 = 旧行为（无进展直接扫视）。
    door_corner_slide_enabled=True,
    door_corner_slide_steps=3,    # 每侧小步数（复用 door_approach_step_sec 与 act/_hold_keys 口径）
    door_corner_slide_rounds=2,   # 单门侧滑总轮数上限（每轮按侧别翻转先后试两侧，防死循环）
    #   盲 F 收敛：已有复核距门 `_door_verify_last_dist` 且 > door_interact_px 时禁盲按
    #   （窗外按 F 必空按，白耗 door_blind_f_wait_sec 并拖到相位超时）。
    #   无复核距离信息（None）时保持旧盲按行为逐字节不变；False = 旧行为。
    door_blind_f_require_window=True,
    #   same_spot 卡死旧默认「深退」在窄房等于往回走；True = 改带固定 ±90° 交替
    #   转角（非深进），与 215651 强制转角同路径但每次同点卡死都生效；False = 旧深退。
    same_spot_turn_escape_enabled=True,
    door_f_wait_sec=0.80,        # 按 F 后等门推开动画
    door_f_cooldown_sec=1.20,    # 两扇门/两次按 F 的最小间隔（InteractPolicy）
    door_phase_timeout_sec=18.0, # 单次开门相位硬超时（含 360° 扫视），超时重开图继续
    # ★ 2026-12-05 idv_b13_stability（D006 可回退）：门扫视独立预算。
    #   真机 174437：18s 硬超时把逼近全程也算进去——10 步 w+d 吃掉 14s，扫视只剩 ~4s
    #   跑了 2/8 就被掐断，门永远打不开 → 顶门 3 分钟连弃绿1 三箱。
    #   >0 = 从 `approach` 切到 `sweep` 的那一刻起独立给 N 秒（超时取两者较大）；
    #   0 = 关闭（仍只按 door_phase_timeout_sec 硬超时，逐字节旧行为）。
    door_sweep_budget_sec=12.0,
    # ★ 2026-12-07 b34（D006 可回退）：扫视预算用**新鲜时钟**起算。
    #   旧版 tick 入口 `now` 是拍起点：同拍内同步 `door_verify`（重开图+定位+关图）
    #   + `door_corner_slide` 可能连跑 ~9s，切到 sweep 时 `now` 已过期，
    #   12s 预算只剩 ~3s，8×45° 扫视被预算掐断 → 门永远读不到气泡。
    #   True = `approach→sweep` 与预算剩日志都用 `self.clock()` 现读；
    #   False = 用 tick 入口 `now`（逐字节旧行为，测试桩/旧时钟域等价）。
    door_sweep_clock_fresh_enabled=True,
    #   同一扇门（canvas 坐标 round 0.1px）连续 timeout 达到 count 次 → 长冷却 ttl 秒，
    #   防逐个锚点反复撞同一扇打不开的门。ttl=0 或 count=0 = 关闭（仍用旧 20s TTL）。
    door_timeout_block_count=2,
    door_timeout_block_ttl_sec=180.0,
    # ★ 2026-12-30 b82 Fix E（D006 可回退）：stall 来源开门扫完无提示（no_prompt）后的长冷却，
    #   今晚 (542,108) 连续 7/7 no_prompt 耗 82s、(367,528) 2/2 耗 21s；0.0 = 回退 door_skip_cd_sec。
    door_stall_no_prompt_skip_sec=90.0,
    q_scan_enabled=True,         # 关图 Q 扫描 3D 搜刮开关
    q_scan_cd_sec=1.2,           # 两次 Q 扫描最小间隔
    q_scan_settle_sec=0.65,      # Q 扫描后的稳定等待
    q_scan_check_sniff=True,     # 嗅盒开启时 Q 无效，先跳过
    # ★ 2026-11-29 真机：开局按 1 可本局槽 1/2 是嗅盒、真实武器在槽 4。Q 前若检到嗅盒，
    #   先点一次**已知武器槽**把嗅盒 buff 顶掉，再重检 → 不废掉整房 Q 扫描。
    #   D006 回退：False = 保持旧行为（遇嗅盒直接跳过本房）。
    q_unarm_sniff_via_weapon=True,
    q_skip_vase=True,            # 纯瓷瓶标签不追
    q_align_dead_px=60.0,        # Q 目标横向对准死区（px）★ 110 时 Q 交接仍太远，F 够不着
    # ★ 2026-11-28 真机（logs/local_normal_route_20261128_002308.log）：6 次有效转角
    #   实测 PC 1920×1080 屏幕投影 10.9~17.1 px/deg（中位 15.4）；旧值 35.0 欠调约 2.3×，
    #   Q_AIM 每拍只转一半角度 ⇒ 相邻帧 dx 几乎不动（178→176 / -159→-159）。
    #   D006 回退：改回 35.0 即恢复旧比例。
    q_px_per_deg=15.0,           # 拖动像素/度（2026-11-28 真机标定中位 15.4 px/deg）
    q_max_turn_deg=35.0,         # Q 单次修正最大转角
    q_aim_settle_sec=0.25,       # Q_AIM/Q_APPROACH 动作后等画面稳定的重读时间
                                 # （D006 回退：改 0.65 与旧 q_scan_settle_sec 同行为）
    q_refresh_sec=3.0,           # Q_APPROACH 推进期间距上次按 Q ≥ 该秒数就重按一次保高亮
                                 # （D006 回退：0.0 = 不刷新，保持旧行为）
    # ★ 2026-11-29 真机缺陷 2（logs/local_normal_route_20261129_153647.log L452-458）：
    #   Q_APPROACH 迈出 step 1/8 后回 Q_WAIT，恰逢 Q 高亮 3s 消退；旧代码直接丢目标切
    #   Q_SWEEP（90° 转头看走）。新逻辑先查 F 徽章（已贴近可直接交 Loot），否则原地
    #   保持朝向重按 Q 刷新标签，最多 N 次。
    #   D006 回退：0 = 高亮消退直接切 Q_SWEEP（旧行为）。
    q_reacquire_max=1,           # Q 瞄准/接近期间高亮消退后的原地重按 Q 次数上限
    # ★ 2026-12-06 b28 P0-2（Q 已对准高亮消退直行接近 · D006 可回退）：
    #   200921.log 绿1 紫箱 Q_AIM 已小幅对准（dx=+65px），下一拍高亮消退、
    #   q_reacquire 撞冷却空读，旧行为直接丢目标切 Q_SWEEP 一步不迈。True =
    #   已对准时高亮消退继续直行接近（最多 q_aligned_fade_max_steps 步）；
    #   False = 旧行为直接清目标切 Q_SWEEP。
    q_aligned_approach_on_fade_enabled=True,
    q_aligned_approach_dx_px=120,  # Q_AIM 小幅对准阈值：|dx|≤此值记「已正对」
    q_aligned_fade_max_steps=3,    # 高亮消退后盲直行最大步数（0=关闭直行）
    # ★ 2026-11-29 真机缺陷（225453.log 22:58:51–54）：Q_WAIT/Q_AIM 期间 F 徽章已清晰可见
    #   （score=0.812..0.835），旧代码仅在 Q_APPROACH 才查徽章，转视角时法杖遮住 F 致弃箱。
    #   True = Q_WAIT/Q_AIM 一见有效 F 徽章立即交 Loot；D006 回退：False = 仅 Q_APPROACH 查。
    q_badge_early_loot=True,
    # ★ 2026-12-04 150928（Q 紫箱文字优先级 · D006 可回退）：GlobalRoute 追 map_chest_*
    #   全览紫箱时，Q 扫描/徽章交接只认 priority>=3 的 big_chest 紫字；priority=2
    #   普通容器（「有些陈旧的木箱」等）不得截胡、不得占紫箱配额（第 3 局曾因此
    #   把木箱误确认成紫箱、转身丢掉左后方真紫箱）。
    #   D006 回退：q_map_chest_require_big_chest=False = 恢复旧 pri>=2 放行；
    #   q_chest_handoff_require_big_chest=False = 恢复旧副目标/交接判定与早交。
    q_map_chest_require_big_chest=True,   # 追 map_chest_* 时 Q 锁目标须 pri>=3（紫字）
    q_chest_handoff_require_big_chest=True,  # 纵深防御：pri<3 按副目标交接，不占紫箱配额
    # ★ 2026-12-03 批次1A：Q 搜刮价值/侧房件数闸（D006 回退：q_loot_item_min_value=0
    #   或 q_side_item_max_per_room=0 = 关闭顺手捡，仅追 priority>=2 容器/大箱）。
    q_loot_item_min_value=5000,        # 单件价值严格 > 此值才追（2026-12-04 用户拍板 5000+；D006：0=关闭 / 2000=旧阈值）
    q_side_item_max_per_room=2,        # 单房散落物交接/放弃上限（0=关闭）
    q_side_item_approach_max_steps=3,  # 散落物最大接近步数（防隔墙死磕）
    q_approach_sec=0.80,         # Q 目标前进一步按住时长
    q_approach_max_steps=8,      # Q 目标接近最大步数（110px 死区时要更多步才进交互距离）
    q_sweep_deg=90.0,            # 房内扫视单段角度
    q_sweep_views=4,             # 房内 360° 扫视段数
    # ★ 2026-12-03 175228（Q 俯仰视角瞄准/扫视 · D006 可回退；下一批由
    #   core/global_route.py 消费）：Q_APPROACH/Q_AIM 用 PC 3D 锁鼠纵向拖拽
    #   压低/抬高视角，让 110px 外的目标从画面底部进入准心；Q_SWEEP 每段
    #   交替俯仰扫视补扫地面/高处。关闭 = 只做水平转向（旧行为）。
    q_pitch_aim_enabled=True,       # Q 瞄准时允许纵向拖拽调俯仰
    q_pitch_dead_px=110.0,          # 目标纵向偏差 ≤ 此值视为已对准，不再调俯仰
    q_pitch_px_per_deg=15.0,        # 纵向拖拽 px ↔ 俯仰角度换算系数
    q_max_pitch_deg=18.0,           # 单次俯仰修正幅度上限（度，防过冲）
    q_pitch_aim_max_steps=3,        # 单个目标俯仰修正最大步数
    q_sweep_pitch_enabled=True,     # Q_SWEEP 每段交替俯仰（补扫地面/高处）
    q_sweep_pitch_down_deg=22.0,    # 扫视下压角度（度）
    q_sweep_pitch_up_deg=14.0,      # 扫视上抬角度（度）
    # ★ 2026-11-28 真机：旧的交替摇头（+90/-90/+90/-90）实际只覆盖左右各 90°，
    #   完全没扫左侧与背后的 180°。True = 始终同向连转，4 段正好覆盖真 360°。
    #   D006 回退：False 即恢复旧的交替摇头行为。
    q_sweep_unidirectional=True,
    room_loot_budget_sec=45.0,   # 单房搜刮预算；25s 只够 Q 对准，走不到目标就切房
    # 2026-11-25 真机：绿色随机箱目标中心常停在 50~76px 外（旧 goal_arrive_px=20 永不 arrived，
    # 每局目标全被 target_timeout 拖死）。Step5/P4（2026-11-29）已收紧到 24px 并加视线校验；
    # 若真机仍出现「进不了 24px」，D006 可把上面 goal_arrive_px 改回 55.0。
    max_target_retries=3,        # 单目标失败上限
    target_timeout_sec=180.0,    # 单目标导航超时（秒）；0=关闭（D006）；真机首目标需约 176s
    # ★★★ 2026-12-07 b31 P0-1（D006 可回退）：**迎战锁期间暂停目标超时计时** ★★★
    #   事故：`_target_t0` 从该目标首个 NAV_WALK 帧起算，绿3.5 硬超时 45s；目标箱旁
    #   遇怪迎战锁 ~42s 时 `_end_fight_pending()` 既不暂停也不顺延 `_target_t0`，
    #   迎战结束首次重开图即 `now - _target_t0 ≥ 45s` → 立刻 `target_timeout` 弃目标。
    #   True = 迎战锁结束时按实际时长顺延本目标 `_target_t0`（累计上限见下键）；
    #   False = 逐字节旧行为（不暂停、不顺延）。
    target_timeout_pause_on_fight_enabled=True,
    # 单目标累计顺延上限（秒）：超出部分不再顺延，防「反复打怪」把超时无限推迟。
    # <=0 = 不设上限（每次迎战按实际时长全额顺延）。
    target_timeout_fight_pause_max_sec=120.0,
    locate_fallback_sec=6.0,     # 连续定位失败退回安全兜底的冷却
    locate_prior_enabled=True,   # 早局迷雾只揭示 1~4 间房时，用已知起点/上一拍位置消歧
    locate_prior_radius_px=100.0,# 先验信任半径；室内一步约 20~40px，100 覆盖一步且不吞远峰
    # 2026-11-25：早局黑雾下 MapAlign 只报 prior_mismatch/low_score 时，用全览盘心
    # + 固定平移量做 5~10px 粗定位；只连续兜底 N 次，成功后立即回精确坐标。
    screen_prior_fallback_enabled=True,
    screen_prior_fallback_max=5,
    screen_prior_cache_sec=3.0,
    # ★ 2026-12-05 idv_b14_mapview_alignment（真机 20:12 局 · D006 可回退）：
    #   20:12:01 快照曾被判为「我的位置」（myloc）单房间视图；**2026-12-05 复核更正**：
    #   该帧 `read_location` 实测 view=fullview/area=88，与 20:20:39 全览帧同口径，
    #   只是迷雾只揭示了一间房 ⇒ 本闸当时**未触发**，20:12 事故真因见
    #   `calib_probe_sec` / `stuck_approx_skip_*`。本闸保留作防御：非全览（myloc/
    #   未知）一律拒绝定位、拒用屏幕先验、拒扫门，下一拍走既有开图/点全览流程。
    #   False = 逐字节旧行为。
    locate_require_fullview=True,
    # ★ 同上（治标）：屏幕先验粗定位成功时把本拍/下一拍行走步长压到该值（秒），
    #   并（reopen_next=True）下一拍关图→重开→切全览→重新 align；连续兜底超过
    #   max_consecutive 次即停走交脱困（宁停不走）。
    #   D006 回退：approx_prior_max_step_sec=0 ⇒ 不 clamp、不强制重开、不限次数。
    approx_prior_max_step_sec=0.35,
    approx_prior_reopen_next=True,
    approx_prior_max_consecutive=2,
    # ---------- 走动/奔跑状态识别（2026-11-24 用户补充机制） ----------
    # 用户原话：走路不耗体力；跑动/跳跃耗体力；体力 0 后不能跑/跳，只能走；
    # 人物旁有黄色体力弧，满时自动隐藏。速度差可作为主判据，体力弧作旁证。
    move_state_enabled=True,     # False = 不计算、不打印（D006 回退）
    walk_max_px_s=14.0,          # ≤ 该画布 px/s 判「走路」（跑5 run5 实测约 11 px/1.05s）
    run_min_px_s=16.0,           # ≥ 该画布 px/s 判「奔跑」；中间带记 unknown
    run_retry_enabled=True,      # 走路稳定时补点一次右键切奔跑（run6 室内全程走路）
    run_retry_after_walk_sec=2.5,# 连续判走路多久才补右键（防地图标记抖动误点）
    run_retry_cd_sec=5.0,        # 两次补右键的最小间隔
    # ★ 2026-11-30 lead（bug① · D006）：门相位禁切奔跑。逼近门时若中途补右键切奔跑，
    #   走→跑速度突变叠加进开环步长 → 落点偏离交互窗。True=DOOR_OPEN/门逼近/扫视
    #   相位一律不补右键（False=旧行为）。
    run_retry_phase_guard=True,
    run_state_window=3,          # 最近 N 拍速度中位数才用于「走路稳定」判据
    # ★ 2026-12-04 Step6 提速①（logs/.../233036.log 量化：同一次按键的墙钟 dt 里含
    #   OCR/决策耗时，把 24~28 px/s 的奔跑稀释成 9~11 px/s 判成走路，run_retry 反复补右键
    #   反切；0.28s 碎步更算出 3~5 px/s 假低速）。
    #   改用「实际 WASD 按键时长」算速，并给速度窗口加按键时长下限与新鲜度上限。
    #   D006 回退：move_state_use_hold_sec=False 即恢复旧墙钟 dt 口径。
    move_state_use_hold_sec=True,
    move_state_min_hold_sec=0.45,        # 纳入速度窗口的最小按键时长（秒，滤 0.28s 碎步）
    move_state_hold_walk_max_px_s=16.5,  # 按键时速走路判定上限（233036 实测走路中位 13.2~14.0 px/s）
    move_state_hold_run_min_px_s=20.0,   # 按键时速奔跑判定下限（233036 实测奔跑中位 24.4~28.7 px/s）
    run_retry_max_stale_sec=6.0,         # 补右键前走路证据最大新鲜度（秒；D006 0.0=不检查过期）
    # ★ 2026-12-05 fix_b8（journal_20261205_144828 真机 · D006 可回退）：
    #   开图期稳定走路自愈：全局路线导航全程开图走路，地图覆盖层又吞鼠标 →
    #   原 `_map_open` 早退把补右键机会全掐掉，整局 ~12-17px/s 走路（大门 57s 走不进）。
    #   True = 开图期稳定走路 ≥N 秒时执行「关图(g)→补右键(中心)→再开图(g)」；
    #   D006 回退：run_refresh_map_close_enabled=False = 逐字节旧行为（开图直接 return）。
    run_refresh_map_close_enabled=True,
    run_refresh_walk_sec=6.0,            # 开图期连续稳定走路多久才触发（秒）
    run_refresh_cooldown_sec=20.0,       # 两次「关图补右键」的最小间隔（秒）
    run_refresh_min_dist_px=40.0,        # 距当前目标 ≤ 该值时不关图补右键（b78；D006 0.0=旧行为）
    # ★ 2026-12-05 fix_b8v2（用户真机确认 · D006 可回退）：
    #   关图闭环后、点右键前重抓新帧读左下角跑步图标（暖黄=奔跑中／灰蓝=走路中）。
    #   奔跑中被家具顶住 ≥6s 时速度中位数≈0 也会触发补右键序列 → 点右键会把奔跑
    #   反切回走路（20s 后再反切，振荡）。True=图标权威：暖黄跳过右键只重开图；
    #   D006 回退：run_refresh_icon_check_enabled=False = fix_b8 行为（不读图标直接点）。
    run_refresh_icon_check_enabled=True,
    # ★ 2026-12-04 Step6 P0（104517.log 实证）：金盘 0 候选时视图判别丢失 + 墙钟速度被
    #   OCR/决策耗时稀释成假低速，run_retry 反复补右键把奔跑反切回走路，叠加定位失败
    #   形成 18 轮原地死循环。以下 5 键均为 D006 可回退开关，False/0 即恢复旧行为。
    run_icon_guard_enabled=True,      # 关图读左下角跑步图标（暖黄=奔跑/灰蓝=走路）作权威门禁防反切（D006 False=仅速度判）
    map_player_debridge_enabled=True, # MapReader 金盘 0 候选落带时 3x3 开运算剥离 1~2px 黄色门线桥接（D006 False=旧行为）
    # ★ 2026-12-07 b34（D006 可回退）：金盘去桥接先试 2x2 再退 3x3。
    #   真机 1080p 全览：1px 竖直黄关门线贴住 12x13 空心“1”金盘，`long` 拉到
    #   23~24px（>22）落带外；3x3 MORPH_OPEN 把空心环腐蚀到 58+21（<60）面积
    #   也落带外。2x2 只切断 1px 桥接、保面积 ~91（11x13）成功落带；2px 厚桥
    #   2x2 切不断仍回落 3x3。True = 2x2 先试（命中即返回），都不中再按 3x3
    #   非空即返回；False = 逐字节旧 3x3 单次行为。
    map_player_debridge_2x2_first_enabled=True,
    locate_fail_nudge_enabled=True,   # 连续定位退避后原地不动时关图小步脱盲，防 18 轮原地死循环（D006 False=旧行为）
    locate_fail_nudge_after=2,        # 连续进入 FALLBACK_COOLDOWN 多少轮后发脱盲小步
    locate_fail_nudge_sec=0.45,       # 脱盲小步按住单键时长（秒，轮换 w/d/s/a）
    # ★★★ 2026-12-13 P0（D006 可回退）：`open_map_failed` **专用恢复链** ★★★
    #   事故（`2026-12-13.jsonl` 11:12:43~45，63 局里 6 败全走同一条链）：
    #     `STUCK_3D_ESCAPE` 收尾 → NAV_OPEN 连按 3 次 G 全部「0.8s 内没等到地图闸」→
    #     `定位失败 #1/#2/#3：open_map_failed` → 只按次数退避 6s → 醒来**同一姿势**
    #     再开图 ⇒ 再失败，整局在 40px 带内打转，背包 0，判「迷失」。
    #   根因：`_after_locate_failure` 对所有 reason 一视同仁，只退避不清 UI、不换开图
    #   方式、不降级 —— 而「按 G 无效」的典型成因是**残留界面吞了 G**（设置页/背包/
    #   结算弹窗/死亡镜头）或**地图其实开着只是闸读不出**，这两种都不是「等一会儿」能好的。
    #   修法（按连续失败次数分级，互不替代，各级各有开关）：
    #     第 1 次 → 清 UI：图开着先闭环关图（关不掉就按 esc_key），再点一次屏幕空白；
    #     第 2 次 → 等 `open_map_recovery_guard_sec` 窗口后**换一种开图方式**
    #               （先小幅转镜头再按，且改**长按**而非点按）；
    #     第 3 次 → 降级为**不依赖开图**的盲走 + 小步试探（日志明写「已降级」），
    #               绝不原地打转；盲走前必须确认地图已关（关不掉则跳过，绝不在图上拖动）。
    #   `open_map_recovery_enabled=False` ⇒ 逐字节旧行为（只走通用退避）。
    open_map_recovery_enabled=True,
    open_map_recovery_clear_ui_enabled=True,
    open_map_recovery_alt_method_enabled=True,
    open_map_recovery_blind_walk_enabled=True,
    open_map_recovery_guard_sec=0.60,     # 第 2 次重试前等地图闸的窗口（秒）
    open_map_recovery_alt_turn_deg=25.0,  # 第 2 次换法时先转的镜头角度（度）
    open_map_recovery_alt_hold_ms=180,    # 第 2 次换法时改为长按 G 的时长（毫秒）
    open_map_recovery_blind_sec=0.85,     # 第 3 次降级盲走单键时长（秒）
    open_map_recovery_blind_steps=3,      # 第 3 次降级盲走最多试探几步
    stamina_reader_enabled=True, # 读体力弧（满时隐藏 ⇒ present=False 视为满）
    stamina_low_ratio=0.15,      # 弧像素 / full_px 低于它记「体力低」，仅告警不改动作
    # ★ 2026-11-28 真机缺陷 1（logs/local_normal_route_20261128_002308.log L340/L503-517）：
    #   Q 对准/扫视/门相位里画面本来就几乎不动（徽章高亮 4s 帧差 < th_frac），
    #   Explore 的 4.0s 画面僵死看门狗会把正确的 Q/门动作打断成 L1/L2 转向。
    #   True = 这些 P4 交互相位豁免旧画面僵死看门狗（只清窗口，不发动作）。
    #   D006 回退：False = 旧行为（看门狗照常打断）。
    stall_exempt_interactive=True,
    # ★ 2026-11-28 真机缺陷 4：`_attach_entry_walker` 曾把室外 EntryNode 向量
    #   (36.0,-9.0) 带进室内，与室内真实朝向差 >90°，进楼后 70s 连撞 3 次卡死。
    #   严守红线 4（`INDOOR_ROUTE.calib_reuse_entry_vector=False`）：默认禁止继承。
    #   D006 回退：True = 恢复继承（旧行为）。
    reuse_entry_walker=False,
    evac_via_astar=True,         # 达标后先 A* 到 exit
    evac_on_timeout=True,        # 时间预算到期自动转撤离
    # ★ 2026-12-02 184617（D006 可回退）：阈值撤离须先确认开满两只紫箱；剩余预算不足才放行。
    #   evac_require_two_chests_enabled=False = 旧行为（阈值到即撤）。
    evac_require_two_chests_enabled=True,
    # ★ 2026-12-03 批次1A：阈值撤离须缪斯确认 + 环检确认紫箱（D006 回退：两项均置 False）。
    evac_require_muse_enabled=True,
    room_loop_evac_require_confirmed_chests=True,
    evac_defer_min_remaining_budget_sec=90.0,
    # ★ 2026-12-03 批次1A（D006 回退：raid_countdown_evac_enabled=False 整键闸关闭=旧预算判据）：
    #   真实对局倒计时撤离闸（顶部「倒计时 mm:ss」→ 剩余秒，比本地预算计时权威）。
    #   ≤5:30（330s）且背包达标立即撤离；≤5:00（300s）硬保底撤离。
    # ★★★ 2026-12-25（b58，D006 回退：改回 210/165 即旧行为）：
    #   真机 `journal_20261224_202647.log` 实测三局成功撤离耗时：
    #   第 1 局 20:33:42→20:36:59 = 3m17s；第 2 局 20:44:01→20:47:34 = 3m33s；
    #   第 5 局 21:25:10→21:28:37 = 3m27s（含 A*→exit、按 F、圣诞树 b47 绕行、Submit）。
    #   第 4 局 21:13:40 带 3:52 剩余切撤离，21:16:35 倒计时耗尽失败 ⇒ 旧 210/165 根本
    #   小于完整撤离所需 ~3:30，硬保底触发时已必输。新值留出 ~1.5 分钟安全余量，
    #   倒计时 ≤5:00 无论背包是否达标立即撤离，保证达标局完整跑完提交。
    # ★ 2026-12-30 b82（D006 回退：改回 330/300 即旧 b58 行为）：
    #   实测 `journal_20261230_203954.log` 10/10 通关：9 局非异常撤离总耗时 115–229s
    #   （中位 162s），旧 330s 提前放走 R01/R08/R09/R10（剩 2~3 分钟）。
    #   调整为 4m30s（270s）阈值撤离 / 4m00s（240s）硬保底撤离，保留安全余量。
    raid_countdown_evac_enabled=True,
    raid_countdown_poll_sec=15.0,
    raid_countdown_threshold_evac_sec=270.0,
    raid_countdown_hard_evac_sec=240.0,
    # ★ 2026-12-29 b75（夜莺 Y 键应急保底提交 · D006 可回退）：
    #   撤离剩余 ≤60s 仍未回准备房提交时，按 Y 打开「提交辞章」选中第 1 格
    #   （固定按价值降序）并确认，保底带出最高价值紫词章；使用后左侧 Y 图标消失。
    nightingale_emergency_enabled=True,
    nightingale_emergency_remain_sec=60.0,
    nightingale_emergency_icon_threshold=0.78,
    nightingale_emergency_max_tries=1,
    # ★ 2026-12-31 b87（D006 可回退）：EXIT_OUTDOOR_WALK 期间夜莺关图按 Y 提交后
    #   立即重开室外图并清 _exit_outdoor_lost（防次拍 4 连丢图误进 Submit 等待白等 13~24s）。
    nightingale_reopen_map_enabled=True,
    # ★ 2026-12-04 174549 第2局漏紫箱（配额补猎 · D006 可回退）：锚点队列耗尽且紫箱配额
    #   未满时，按紫箱巡检锚点补猎 ≤N 房 Q 扫（复用 map_chest_* 到点→Q 与配额确认），
    #   不在检测器上猜「半遮图标」阈值。False = 逐字节回退旧 loot_done 直撤。
    chest_quota_hunt_enabled=True,          # 锚点尽且紫箱配额未满 → 按巡检锚点补猎 Q 扫；False=逐字节回退旧 loot_done 直撤
    chest_quota_hunt_min_remain_sec=240.0,  # 对局倒计时剩余低于此值不补猎（保撤离）
    chest_quota_hunt_budget_sec=90.0,       # 单次补猎总预算（自启动起），到期清剩余补猎目标转撤离
    chest_quota_hunt_max_rooms=4,           # 单次补猎最多房数
    # ★ 2026-12-05 fix012126（绿3 边缘箱漏箱 · D006 可回退）：
    #   补猎候选改为「图标优先」：现有「已插队但未开箱」账本
    #   （_pending_unlooted_chests）里仍可见/有记录的箱坐标先注入 map_chest_h*，
    #   剩余名额再按巡检锚点兜底；曾被 skip(stuck) 一次的锚点不因该次跳过被排除
    #   （已确认开箱 looted 的坐标与 visited 锚点排除保留）。max_rooms/budget/
    #   min_remain 键不变。False = 旧纯锚点候选逐字节。
    chest_hunt_icon_first=True,
    # ★★★ 2026-12-07 b31 P0-2（D006 可回退）：**配额补猎智能候选过滤** ★★★
    #   事故：`_maybe_start_chest_hunt` 遍历全部 `purple_patrol_targets`，把非容器
    #   锚点 `statue`/`green2_pass` 也当补猎点；去重只用 35px，绿4 房间跨度 ~75px，
    #   在 (367.1,38.6) 开过箱后 `statue(349.5,80.2)`/`green4_sw(318,88)` 仍是最近
    #   补猎点 ⇒ 已清空房间再空转 90s。另：未确认锚点补猎（`hunt=True` 且无图标来源）
    #   还吃 `chest_q_fail_retry_max=1` 重试，把空扫时间翻倍到 ~88s。
    #   True = 智能过滤（排除非容器 ID / 已开箱房间降序 / 锚点补猎不重试）；
    #   False = 逐字节旧 `_maybe_start_chest_hunt` 行为。
    chest_hunt_filter_smart_enabled=True,
    # 非容器航点 ID（不参与锚点补猎；`chest_hunt_filter_smart_enabled=True` 时生效）。
    chest_hunt_exclude_ids=("statue", "green2_pass"),
    # True = 已有「确认开箱」的房间里，锚点补猎候选排到无箱房间之后。
    chest_hunt_looted_room_deprioritize_enabled=True,
    # True = 无图标来源的锚点补猎目标（`hunt=True` 且 `hunt_from_icon=False`）不享受
    #   `chest_q_fail_retry_max` 重试（从未见过地图图标，重试只是再空扫 ~44s）；
    #   图标来源补猎与常规 `map_chest_*` 目标仍保留 1 次重试。
    chest_hunt_no_retry_enabled=True,
    # ★ 2026-12-04 194501 复盘双修复＋同区提速闸（D006 可回退；三开关 False 逐字节旧行为）：
    #   ① 紫箱交接同坐标去重：Q 交 Loot 后邻箱徽章与已确认箱同坐标（≤map_chest_dedup_px）
    #      不记配额（防 Loot 链邻木箱 +2000 串记 3/2）；不影响 Loot 开箱本身。
    #   ② 撤离期倒计时时间压：剩余 < evac_time_pressure_remain_sec 时卡死「未变窗」缩短、
    #      重规划/开门尝试上限收紧，防 R3 雕像房区振荡吃光时间窗。
    #   ③ 全局温和提速：非撤离期也把「未变窗 ≤3.0s / 重规划 ≤2 / 开门 ≤2」。
    chest_handoff_dedup_enabled=True,      # 交接确认同坐标去重：与 _visited_chests 任一点距≤map_chest_dedup_px 不记配额（防 Loot 链邻木箱串记）；False=旧行为
    evac_time_pressure_enabled=True,       # 撤离期倒计时剩余<evac_time_pressure_remain_sec 时卡死/开门升级提速；False=旧节奏
    evac_time_pressure_remain_sec=240.0,   # 进入撤离时间压的剩余秒阈值
    evac_pressure_stuck_sec=2.5,           # 时间压下「位置未变」判定窗（旧 4.5）
    # 时间压下重规划上限（旧 3）；超限经 `_skip_target` → 撤离期 `_handle_evac_stuck`
    #   （清动态阻塞圆 + 多向脱困/N 轮重标定），并非直接 STUCK_3D_ESCAPE。
    evac_pressure_replan_max=1,
    evac_pressure_door_max=1,              # 时间压下开门相位尝试上限（旧 door_max_count）
    stuck_tuning_enabled=True,             # 全局温和提速：未变窗 min(stuck_replan_sec,3.0)、重规划上限 min(stuck_replan_max,2)、开门上限 min(door_max_count,2)；False=旧值
    # ★ 2026-12-04 210844 单局提速批（D006 可回退；False 逐字节恢复旧行为）：
    #   ① 室外返程 90s 全程走路态（vec_w=(-17,0)/0.6s≈28px/s）：EXIT_OUTDOOR_WALK 起点
    #      重断言奔跑态（复用入局「补右键切奔跑」核心＝按右键一次＋日志；室外无左下角
    #      跑步图标，跳过图标 ROI 判定，直接断言一次）。
    #   ② 撤离乒乓 75s+：wp11/26 处 (182,356)↔(206,348) s/w 交替，dist 恒 225~235px，
    #      位置看门狗「有位移」不触发、box_span(≤20px) 因跨度 24~30px 不触发。
    #      净进展看门狗：窗内净接近 < 下限且累计相邻位移 > 40px → 视同卡死走重规划/升级链。
    #   ③ stall 开门空转 ×2（各约 9s）：stall 只是「附近有门节点」纯假设，进门相位前要求
    #      全览最近读数有路线前方「关门」图标（复用 map 分支同一 helper/读数源）。
    outdoor_run_reassert_enabled=True,      # EXIT_OUTDOOR_WALK 起点重断言奔跑态（复用入局补右键 helper）；False=旧走路返程
    stuck_net_progress_enabled=True,        # 净进展乒乓看门狗：窗口内净接近<阈值且累计位移>门槛 → 视同卡死走重规划/升级链；False=旧仅位置/box 判定
    stuck_net_progress_sec=12.0,           # 净进展观察窗
    stuck_net_progress_px=15.0,            # 窗内净接近下限（小于即判乒乓）
    door_stall_require_icon_enabled=True,   # stall 分支进门相位前要求最近全览读数有路线前方关门图标（复用 map 分支图标判定）；False=旧纯假设
    # ★ 2026-12-06 b27（18:56 局 39k 撤离卡 `door_south_w` · D006 可回退）：
    #   P0-2 玩家黄盘物理遮挡豁免——`f1_nodes.json` 已有 `door_south_w (246.0,530.1)`，
    #   玩家贴门卡在 (239,530) 时黄色圆点（area≈100）物理叠在门图标上，连续 5 帧
    #   全览回放 `door_state.read_doors()` 全返回 0 扇；`door_stall_require_icon_enabled`
    #   拒绝无图标时从图节点 stall 分支进 DOOR_OPEN，门永远打不开。
    #   全览未检出关门图标时：玩家距路线前方 `kind="door"` 图节点 <= 本值即豁免图标
    #   门槛，放行进 `DOOR_OPEN` 由 3D `DoorPromptReader` 实检（只对 indoor_shut
    #   按 F，绝不误关已开门；无提示仍走 `_door_skips` 正常放弃）。
    #   0.0 = 关闭豁免（逐字节旧行为）。既有 210844 单测 dist=24.0 > 16.0 不受影响。
    door_stall_occluded_px=16.0,
    evac_open_gate=True,         # 撤离期允许开大门
    # ---------- PC 出口门→室外返程→Submit 闭环（2026-11-29 Step5/P4） ----------
    # 用户确认的真机流程：走到 exit 门处按 F 出楼 → 开图确认已到室外（无「导航至出口」按钮
    # 且地图上有玩家圆形标记）→ 沿 y=508 直线走到最左侧准备房间（x 1270→660）→
    # 玩家圆形标记消失（player=None）后关图 → 交 Submit（一键提交 + 按 L）。
    # ⚠️ 准备房间打开地图时**同样是室外图**，唯一区别是「玩家圆形标记消失」；
    #    所以必须用 player 标记做判据，绝不能只凭「无导航按钮」就盲走。
    # D006 总回退：False = 完全恢复旧版 NAV_CLOSE → MapNav / Extract 交接。
    pc_exit_return_enabled=True,
    # ★ 2026-11-29 真机缺陷（201403.log 20:19:39）：PC 撤离在 wood_2 家具卡死第 2 轮交旧移动端
    #   MapNav→Evacuate，结果跟雷达箭头(bearing=-129°)撞窗角空转 83s 且无视身后红怪。
    #   PC 模式下撤离卡死改为有界多轮强脱困（清动态障碍 + 多向位移/关图转身重标定）继续 A* 走 exit，
    #   绝不回退旧移动端雷达链。D006 回退：evac_pc_no_legacy_handoff=False 恢复旧版第 2 轮交 MapNav/Extract。
    evac_pc_no_legacy_handoff=True,
    evac_pc_stuck_max_rounds=6,
    # ★ 2026-11-30 用户真机指正（144732.log + 手画路线图）：exit 段自研 A* 贪短路直撞
    #   中央家具口袋（红线），正确走法是绕西侧走廊（橙线）。游戏「导航至出口」按钮
    #   (1820,222) 室内即可点（run4#308 实测），点完地上出脚印 + 雷达箭头/眼睛指引，
    #   游戏自算碰撞-free 路径。新增 EVAC_NATIVE 相位：撤离开图检出按钮→点击→关图→
    #   跟雷达箭头/眼睛伺服走到门口→交既有 EXIT_DOOR 链；超时/信号丢失回退 A*（Fix A 保底）。
    #   D006 回退：evac_native_nav_enabled=False 恢复纯 A* 走 exit（旧行为）。
    # ★ 2026-12-02 220447 真机复盘：原生「导航至出口」把角色带进右侧死路卡死，
    #   **默认关闭**改回纯 A* 走 exit；改回 True 即恢复原生导航（D006 可回退）。
    evac_native_nav_enabled=False,
    evac_native_turn_deg=28.0,      # 伺服每拍最大转角（度），cmd∈[-1,1]×该值
    evac_native_step_sec=0.45,      # 伺服每拍 W 前移时长（秒）
    evac_native_timeout_sec=30.0,   # 原生导航硬超时→回退 A*
    evac_native_signal_grace_sec=3.0,  # 箭头/眼睛双丢失宽限（秒）→判到达或回退
    evac_native_arrive_door_px=40.0,   # 距 exit 节点 ≤ 该值且信号丢失→判到门口交 EXIT_DOOR
    # ★ 2026-12-03 批次1A（D006 回退：chest_native_nav_enabled=False = 旧 A* 追锚点）：
    #   「点击宝箱原生导航」兜底：追 `map_chest_*` 卡死重规划达 N 次 → 点图导航走游戏自算路径。
    chest_native_nav_enabled=True,
    chest_native_trigger_replans=2,
    chest_native_turn_deg=28.0,
    chest_native_step_sec=0.45,
    chest_native_timeout_sec=22.0,
    chest_native_signal_grace_sec=2.0,
    # ★ 2026-12-03 fix_210532（D006 回退：chest_native_footprint_enabled=False = 旧眼/箭头伺服）：
    #   CHEST_NATIVE 进入后低头 +26° 俯视地板，检测游戏原生白色脚印串慢步跟随
    #   （窄门洞不冲过头）；视野无脚印时原地水平扫链，扫满 360° 无链转信号丢失宽限。
    chest_native_footprint_enabled=True,      # 启用低头俯视+地板脚印慢步视觉伺服（False=旧眼/箭头模式）
    chest_native_pitch_down_deg=26.0,         # 进入 CHEST_NATIVE 低头俯角（度，退出所有路径强制抬头回正；0.0=不低头）
    chest_native_footprint_step_sec=0.28,     # 跟脚印慢步单步 W 时长（秒，窄门洞不冲过头）
    chest_native_footprint_turn_deg=22.0,     # 跟脚印水平纠偏最大单拍转角（度）
    chest_native_footprint_scan_deg=40.0,     # 视野暂无脚印时低头原地水平寻链单拍转角（度）
    chest_native_footprint_max_scans=9,       # 原地寻链最大拍数（9×40°=360° 扫完无链后转入信号丢失宽限）
    # ★ 2026-12-30 b82（D006 可回退）：CHEST_NATIVE 四修（A1 退出刷 Q 预算 / A2 防 eye 闪断重置 /
    #   A3 脚印分支接入雷达箭头 / A4 低矮障碍跳越与高屏风侧移绕行）。
    chest_native_refresh_q_budget_enabled=True,
    chest_native_eye_flicker_max_resets=3,
    chest_native_max_total_scans=12,          # 0 = 无总上限（旧行为）
    chest_native_arrow_align_enabled=True,
    chest_native_obstacle_avoid_enabled=True,
    chest_native_stall_ticks=3,
    chest_native_jump_max=2,
    chest_native_orbit_hold_sec=0.55,
    chest_native_orbit_max=4,
    # ★ 2026-11-30 lead（bug④ 自堵通道 · D006 可回退）：撤离段卡死重规划是否落临时家具阻塞圆。
    #   现象：旧逻辑往「朝向 exit 前方」落圆，圆(247,482)堵死东侧唯一通道、圆(170,510)堵死
    #   西侧窄条，进展闸又续保这些圆 → 脚本自己把橙线两条绕路全堵死 → 永久震荡。
    #   exit 几何已知静态（死路口袋已由 deadend_block_rects 封），撤离段无需动态落圆；
    #   卡死仍做后退+侧移脱困，只是不再落圆自堵。False=撤离段落圆禁用（新行为）；
    #   True=恢复旧落圆（D006 回退）。非撤离段不受影响。
    evac_stuck_inject_enabled=False,
    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：撤离期只有**宽房**内允许注临时家具圆
    #   （弧形大厅沙发 116~150px 跨度）；走廊/门口 18~59px 仍禁注，防自堵唯一通道。
    #   False = 仅受 evac_stuck_inject_enabled 控制（旧口径）。
    evac_wide_room_inject_enabled=True,
    evac_wide_room_min_span_px=70.0,   # 宽房判据：min(x_span, y_span) >= 该值（px）
    # ★ 2026-12-06 b22（12:49 局真机 · D006 可回退）：撤离 exit 卡死偶数轮改走
    #   STUCK_3D_ESCAPE（有真定位 + 开图时）；False = 退回旧盲转 ±90° + w。
    evac_stuck_3d_escape_enabled=True,
    exit_door_timeout_sec=25.0,   # 出口门相位硬超时（含小步逼近 + 8×45° 扫视）
    exit_door_wait_sec=2.0,       # 按 F 后等门进度环出现/消失的最长时间
    exit_door_max_retries=2,      # 超时后重开室内图重走 exit 的次数上限
    # ★ 2026-11-29 真机缺陷 1（logs/local_normal_route_20261129_153647.log）：
    #   `f1_walkable.png` 出口凹槽南墙在 y≈574~576，但 `f1_nodes.json` 的 exit 节点被
    #   吸附在 (296,562)；旧逻辑朝节点逼近，人已在 y=568 时 dy<0 反而往北走回 y=547。
    #   改为朝南墙固定点做「硬保证 dy≥12px 严格向南」的贴门小步序列（±10px 贴墙微调）。
    # ★ 2026-12-04 fix_140751（真机 logs/local_normal_route_20261204_140751.log）：
    #   旧 (292,575) 偏东 7px，角色被 exit_arrive_px=20 带到右侧墙角 x=297..306 提前判到达，
    #   贴南墙顶住门柱/侧墙重试 5 轮耗时 1m50s；真正棕色大门中心在 f1_nodes.json
    #   raw_canvas_xy=(285.0,561.5)，角色站 (289,571) 正对棕门 1 秒即出 F 提示。
    #   D006 回退：(292.0, 575.0) 即旧贴门点。
    exit_door_wall_xy=(285.0, 574.0),  # 室内红 0 南墙撤离大门贴门目标点（画布坐标）
    exit_door_approach_steps=8,   # 南向贴门逼近最大小步数
    exit_door_approach_sec=0.35,  # 每小步按键时长（秒）
    # ★ 2026-12-04 fix_140751（D006 可回退 · 出口门中心对齐）：
    #   ① `f1_walkable.png` 把红0 出口深色图标 (275..291, 553..573) 误判不可走 `#`，
    #      exit 节点被挤到偏东 (296,562)，A* 终点/到达半径都落在门柱右侧墙角。
    #   本段清带仅在生产 `GlobalRouteController.graph` 内存掩码恢复红0 出口红毯
    #   （不改 maps/emo_novice/* 资产）；`()` = 回退旧掩码（D006）。
    exit_door_clear_rects=((274, 552, 293, 573),),
    exit_door_center_align_enabled=True,   # False = 逐字节回退旧 exit 节点与 exit_arrive_px=20
    exit_door_center_xy=(285.0, 560.0),    # 正对棕色大门红毯正中目标点（画布坐标）
    exit_door_center_arrive_px=10.0,       # 收紧到达半径防门两侧墙角提前判到达；0.0 退回 exit_arrive_px
    # ★ 真机 25s 超时内只走了几步：旧 `_exit_prompts` 每拍无条件访问 p.submit/p.settle
    #   （惰性全屏 OCR，CPU 上共 ~2.3s/拍）。未按 F 前每拍只读毫秒级 p.door。
    #   D006 回退：False = 恢复每拍完整 `_exit_prompts` 全屏 OCR（旧行为）。
    exit_door_fast_door_read=True,
    exit_door_ocr_interval_sec=6.0,  # 快读模式下每隔该秒数复查一次 submit/settle 兜底
                                     # （按 F 后每拍照常查）
    # ★ 2026-12-04 Step6 提速③（logs/.../233036.log 量化：8×45° 扫视耗尽后旧逻辑仍
    #   干等到 exit_door_timeout_sec=25s 才重试，单次白等 10~16s；按 F 等进度环期间
    #   每拍全量 _exit_prompts 又拖慢节流）。
    #   D006 回退：retry_after_sweep_enabled=False / fast_ring_poll_enabled=False 即旧行为。
    exit_door_retry_after_sweep_enabled=True,  # 逼近+8次扫视耗尽后短宽限即重试，不干等 25s
    exit_door_post_sweep_grace_sec=0.5,        # 第8次扫视完毕后复读末帧的最短宽限（秒）
    exit_door_fast_ring_poll_enabled=True,     # 按F等进度环期间仍按 ocr_interval 节流只快读 p.door
    exit_outdoor_waypoints_base=((1270, 508), (1130, 508), (1050, 508),
                                 (940, 508), (740, 508), (660, 508)),
    exit_outdoor_arrive_px=28.0,  # 室外返程单点到达半径（base 画布 px）
    exit_outdoor_max_steps=80,    # 室外返程硬步数上限
    exit_outdoor_max_sec=90.0,    # 室外返程硬超时（秒）
    exit_outdoor_room_x_max=900.0,  # base x ≤ 该值 = 已进入左侧准备房间接近区
    exit_outdoor_gone_confirm=2,  # 玩家圆形标记连续消失多少帧才确认已进房间
    exit_submit_wait_sec=12.0,    # 关图后等 Submit 按钮出现的最长时间
    # ★ 2026-12-04 Step6 提速③（logs/.../233036.log 量化：室外左长廊旧逻辑恒用 0.6s
    #   碎步，每 0.6s 一次全图决策，~1000px 直道白耗 15s+）。
    #   室外开阔直道用 1.2s 巡航，近门区/大幅 y 纠偏仍回 0.6s 精细步长。
    #   D006 回退：exit_outdoor_step_sec=0.6 即恢复旧碎步。
    exit_outdoor_step_sec=1.2,        # 室外开阔直道巡航步长（秒；D006 0.6=旧碎步）
    exit_outdoor_near_step_sec=0.6,   # 室外左侧近门区/大幅y纠偏时的精细步长（秒）
    # ★ 2026-12-04 fix_140751（D006 可回退）：本局 x=686 刚过传送门边沿即 blobs=0
    #   「已进准备房间」关图，角色离「封缄柜/修缮箱」浮标触发半径还差 ~1 步。
    #   EXIT_OUTDOOR_WALK 确认进准备房间关图后，顺门内朝向补走 w 该时长，进入浮标
    #   触发区并远离身后蓝门（防 L3 +180°+长距前进把人反推出室外草丛）。
    #   `0.0` = 关闭（旧行为）。
    exit_outdoor_enter_extra_sec=0.45,
    # ★ 2026-11-29 真机缺陷 A（logs/local_normal_route_20261129_162443.log 16:30:41）：
    #   刚出楼第一拍室外图读到 found=True/panel=False/player=None，旧逻辑直接判
    #   “已在准备房间”跳过室外返程。先扩宽 ROI 覆盖右墙大门（x≈1538 超 MAP_PANEL 右界 1520）
    #   补扫玩家标记，再点一次右下「我的位置」复读。
    #   D006 回退：exit_outdoor_wide_roi_enabled=False 走原 _read_map_frame；
    #              exit_outdoor_myloc_retry=False 不点「我的位置」。
    exit_outdoor_wide_roi_enabled=True,
    exit_outdoor_map_roi=(470, 60, 1660, 900),
    exit_outdoor_sat_min=95,
    exit_outdoor_val_min=130,
    exit_outdoor_myloc_retry=True,
    # ---------- 准备房间识别（开图无玩家圆点）与「封缄柜」交互（D006 可回退） ----------
    exit_prep_safebox_enabled=True,
    exit_safebox_sweep_max=8,
    exit_safebox_align_px=120.0,
    exit_safebox_approach_steps=8,
    exit_safebox_f_retries=2,
    # ★ 2026-12-04 fix_140751（D006 可回退）：本局 `_step_prep_safebox` 原地转 8×45°
    #   不移步即永久放弃，第 1 轮复核又未复位 `_prep_safebox_done` 白等 12s。
    #   48s 给「扫视 → 右前移步重试 → 再扫视」留足余量；`35.0` = 旧超时。
    exit_safebox_timeout_sec=48.0,
    # 8 拍扫视未见「封缄柜」时的最大重试轮数；`0` = 回退单轮（旧行为）。
    exit_safebox_retry_max=2,
    # 重试前朝右前封缄柜方向 `w+d` / 室内正前 `w` 移步时长（绝不按 `s` 退向蓝门）。
    exit_safebox_retry_nudge_sec=0.55,
    # 第 1 次重试若 `motion` 支持 `pitch_deg` 则轻抬镜头防低头截断浮标；`0.0` = 关闭。
    exit_safebox_retry_pitch_deg=-10.0,
    # ★ 2026-12-08 b38（D006 可回退）：20:34 失败局实拍 204609 的「封缄柜」浮标被屏幕
    #   左缘裁掉，OCR 只剩单个「箱」(cx=18, cy=530)，原关键字全不命中 → 扫两轮后停手，
    #   倒计时耗尽「迷失」。这里只接受**贴左缘的单字**「箱/柜」，且仍需紧邻右侧 F 徽章
    #   确认；`0.0` = 关闭（逐字节旧行为，绝不接受单字）。
    exit_safebox_partial_label_cx_px=80.0,
    # ---------- 开图大地图红色异象监测（D006 可回退） ----------
    map_threat_enabled=True,
    map_threat_roi=(600, 120, 1520, 900),
    map_threat_dist_px=95.0,
    map_threat_false_cd_sec=8.0,  # 关图后小雷达无威胁（隔墙红标）时抑制复触（秒；0=关闭）
    # ★ 2026-12-01 lead（210342 问题③ · D006）：大地图红标假阳闸。align:map_not_open 的
    #   3D 帧/读不到玩家时旧逻辑把最大红 blob 当 best_dist=0.0 → 无怪却反复强出刀。
    #   require_map_open=须真实地图闸开；require_player=须 found+fullview+player.center；
    #   min_dist_px=过滤距玩家≤该值的红 UI/自身红标。关闭（False/False/0.0）逐项回退。
    map_threat_require_map_open=True,
    map_threat_require_player=True,
    map_threat_min_dist_px=4.0,
    # ★ 2026-12-05 idv_b13_stability（D006 可回退）：威胁解除滞回 + 贴身红标禁解除。
    #   真机 174437：小雷达一拍无怪就宣布「威胁解除」，但大地图红标 dist=8 仍贴脸，
    #   1~3s 反复「检出 → 解除 → 又检出」。>1 = 连续 N 拍小雷达无威胁才解除；
    #   贴身红标(dist≤p4_map_red_close_px)存在时无论小雷达都不解除，保持 pending
    #   走既有 emergency 强出刀路径。1 = 逐字节旧行为。
    fight_clear_confirm_ticks=2,
    # ---------- 绿7 栏杆静态不可走带（2026-11-30 agent-6 改动A · D006 可回退） ----------
    # 现象：A* 反复把路点落在 y≈357/358，玩家在 x≈150–188 直顶物理栏杆过不去；
    #   f1_walkable.png 把该带判可走（「场景栏杆地图不画」），掩码未表达栏杆/楼层高差。
    # 语义：在 MapGraph.distanceTransform 之前把矩形内像素置 0（净空同步生效）。
    #   元素=(x1,y1,x2,y2) 画布像素闭区间；() 或键缺失=不叠加任何带（旧行为一字节不变）。
    # 初值标定：用户原意「封 y359–362 横带、留 x122–141 台阶缺口」经离线 plan() 实测，
    #   缺口处净空 1–2px < min_clearance_px(3.0) 不可穿越，整段封死会逼出 1465px 绕路；
    #   故按任务兜底收敛为「只封玩家实际卡死的一小段」(150,359,210,362)（覆盖 x150–188），
    #   plan() 绿7侧→exit 仍可行（len≈297px、0 穿墙）。真机一局后只需调本键、不改码。
    # ★ 2026-12-03（201113 红7/绿7/红8 真墙校正 · D006 回退 `()`）：按 f1_master.png
    #   逐像素对齐的真实墙体 5 条；保留绿7 北真门洞 x=193..203 与南真门洞 x=163..173，
    #   彻底封死红7/绿7 与红8 之间的实心竖墙（f1_walkable 漏判、零门洞）。
    rail_block_rects=(
        (150, 359, 192, 364),  # 绿7 北墙西段（红7/绿7 隔墙；留出唯一真门洞 x=193..203）
        (204, 353, 214, 364),  # 绿7 北墙东段 + 拐角花瓶柱
        (210, 332, 214, 433),  # 红7/绿7 与红8 之间实心竖墙（零门洞；留 y=434..444 真门洞保 17 节点可达）
        (150, 480, 162, 484),  # 绿7 南墙西段（留出真出口门洞 x=163..173）
        (174, 480, 214, 484),  # 绿7 南墙东段
    ),
    # ★ 2026-11-30 lead（bug④ 路线对不上 · D006 可回退）：中央「死路」口袋静态不可走带。
    #   现象：f1_walkable.png 把出口北侧中央口袋（x≈184–244, y≈430–480）判可走，但其南缘
    #   接 y484–514 墙带（x184–240 墙）=死路；A* 贪短路插进口袋（用户图中红线），到南缘
    #   (237,469) 撞墙卡死。用户权威橙线=绕西侧窄走廊（x156–180）南下过墙带再东折到 exit。
    #   这里把死路口袋在内存掩码置 0（不改资产），逼 A* 从任意起点走西侧橙线。
    #   离线 plan() 实测：green4_north→exit 由 east(x258) 改 west(x173)、0 穿墙、len≈853px。
    #   元素=(x1,y1,x2,y2) 画布闭区间；() 或键缺失=不叠加（旧行为，D006 回退）。
    # ★ 2026-12-01 lead（115857 紫箱死路 · D006）：绿3 中央房顶左侧深橙斜纹梯形死路
    #   （楼梯/虚空过渡，f1_walkable.png 误判可走）。玩家 (383,276) 往 green3_chest_nw
    #   东北向擦过斜纹右下角 (395,272) 物理卡死、退避注入圆被窄道保护弹出循环。封带
    #   (328,242,400,276) 后离线 plan() 实测路径南折 y286 绕过、0 穿墙、仍可达紫箱。
    # ★ 2026-12-01 lead（143153 高烛台 · D006，202410 真机回退）：入口右侧深灰竖矩形
    #   障碍曾被离线 (300,545)→exit 验证为左折绕行；但 202410 真机开局
    #   (284,503)/(299.7,491) 被宽封带逼成全图左外绕、路线跑反，因此默认不再封该区域，
    #   只保留入口受阻偏右时的局部 a+w 退避。
    # ★ 2026-12-02 lead（180138 左下棕房家具绕行 · D006 可回退）：180138 实测竖棕房 x=153..212、
    #   东墙白线 x=210..213 紧接东死路口袋 x=214..244。旧 (184,430,244,480) 西伸 30px 堵死房内
    #   东走廊 x=188..209；改为 (210,430,244,484)：x1 贴东墙并封住 y=481..482 漏口，走廊归还。
    #   西半物理家具 x=158..187/y=449..452（180138 卡 227 tick；202410 须东移 x=189..194 才过）
    #   由 (153,446,187,456) 封住，A* 干净绕行 x≈194..202，经西南门洞 x≈170/y=482 出。
    #   D006 回退：恢复 ((184,430,244,480),(328,242,400,276))，或整键置 ()。
    # ★ 2026-12-03（201113 红8 死路口袋下移 15px · D006）：首条改 (210,445,244,484)，
    #   只封红8 真死路口袋，留出绿7↔红8 唯一真门洞 y=434..444 保 door_mid_w 17 节点双向可达。
    deadend_block_rects=((210, 445, 244, 484), (153, 446, 187, 456), (328, 242, 400, 276)),
    # ★ 2026-12-03 批次1A（D006 回退：整键置 ()）：隐藏房墙体不可走带，
    #   由 MapGraph.load() 与 rail_block_rects/deadend_block_rects 同掩码叠加。
    hidden_room_wall_rects=(
        (336, 28, 338, 66),
        (304, 62, 338, 66),
        (359, 28, 361, 66),
        (359, 62, 393, 66),
        # ★ 2026-12-03 fix_210532：按 210532 真机实测重配绿3.5 南侧玻璃墙与东南实心门柱
        #   （前 4 条绿4 倒 U 墙完全不动）：(484,124) 仍在玻璃窗外，真门洞放开 y=95..110。
        (455, 120, 516, 123),   # 绿3.5 南侧玻璃墙（210532 实测 (484,124) 仍在玻璃窗外）
        (512, 111, 516, 123),   # 绿3.5 东南侧实心门柱（放开偏北真门洞 y=95..110，对齐原生箭头 (513.6,105.5)）
    ),
    # ★ 2026-12-01 lead（143153 高烛台 · D006 作用域纠偏）：封带不并入全局
    #   deadend_block_rects：默认 MapGraph.load() 被离线仿真/性能/PC 导航验证套件
    #   共用，挂进去会改变旧 47 条钉子的几何基线（全量 selftest 3 失败）。改由
    #   GlobalRouteController.graph 显式合并 high_candelabra_block_rects，只作用生产。
    # ★ 2026-12-01 202410 真机回退：生产开局同样被宽封带逼成左外绕，默认空元组；
    #   显式填回 ((318,488,348,560),) 可恢复旧实验封带（D006 可回退）。
    high_candelabra_block_rects=(),
    # ---------- PC 紫箱模板 + 雕像精靠与环检 + 门/巡检细节（2026-11-30 D006 可回退） ----------
    map_bigchest_pc_enabled=True, # fullview 加扫 PC `[|O|]` 大箱模板（False=仅旧模板）
    map_bigchest_pc_lit_enabled=True, # fullview 并行加扫亮区高对比 [|O|] 模板，救完全点亮房漏检（False=仅暗雾边单模板）
    map_bigchest_pc_lit_threshold=0.56, # 亮区模板阈值（5 局实测半蒙雾真箱 0.603、背景最高假阳 0.491；0.72=回退严阈值）
    # ★ 2026-12-06 b28 P0-3（全览半迷雾紫箱 7×7 局部高通去雾边检测 · D006 可回退）：
    #   395 张实拍全览验证：对 MAP_PANEL 灰度做 7×7 高斯高通残差后与模板同口径
    #   匹配，阈值 0.56 时 0/395 误报、100% 检出 202014/202029 (1171,279) 与
    #   190535 (1272,354)；局部高通标准差 <4.0 的纯暗雾底噪直接滤除。
    #   False = 禁用本路检测（逐字节回退旧双模板行为）。
    map_bigchest_pc_fog_hp_enabled=True,
    map_bigchest_pc_fog_hp_threshold=0.56,
    statue_arrive_px=8.0,         # statue 雕像精靠到达半径（2026-11-30 agent-6 改动C：16→8；改回 16.0 即回退；0=沿用 goal_arrive_px）
    statue_pc_ring_enabled=True,  # PC 雕像启用 [F] 浮标上方金色进度环判据（False=仅旧门环）
    statue_sweep_enabled=True,    # 雕像未见浮标时先按 45° 扫寻（False=直接盲按 F）
    # 改动C：statue 精靠点从节点中心 N=(349.5,80.2) 平移到权威正确停位 R=(347.5,76.9)。
    #   offset=(-2.0,-3.3) 即 R-N；False=完全沿用节点中心（旧行为，D006 回退）。
    statue_approach_offset=(-2.0, -3.3),
    statue_approach_offset_enabled=True,
    # 改动C：按 F 诊断（纯观测，不新增任何 act/key_tap/turn_deg）。True=打 [F] 打分日志
    #   + 按 F 前后各抓一帧 + wait_ring 金环最大占比汇总；False=零新增日志/抓帧/读取，
    #   逐字节等同现状（D006 回退键）。
    statue_f_diag_enabled=True,
    # ★ 2026-12-02 184617：雕像 [F] 浮标 ROI 左移到左中区域（实拍 185149 浮标 @(214,381)）。
    #   D006 回退：statue_badge_roi=(0.22, 0.22, 0.78, 0.75)；
    #   statue_bag_delta_confirm_enabled=False = 仅看外圈（旧行为）。
    statue_badge_roi=(0.08, 0.18, 0.80, 0.76),
    statue_bag_delta_confirm_enabled=True,
    statue_bag_delta_min=5000,
    # ★ 2026-12-06 b28 P0-4（雕像按 F 前清「可拾取」面板 · D006 可回退）：
    #   雕像旁击杀怪掉落「破裂木板(2000)」弹出「可拾取 · H 拾取全部」面板会压在
    #   雕像 [F] 上，PC 端按 F 被面板抢去拾取木板，白等 6s 并消耗 1/2 重试配额。
    #   True = 按 F 前先按 H 拾取全部（必要时再按 ESC 关面板）清场；
    #   False = 不做前置清面板（旧行为）。
    statue_clear_pickup_before_f_enabled=True,
    statue_clear_pickup_max_presses=2,
    door_blind_skip_sec=20.0,     # 无门提示盲按 F 后的跳过冷却（0=沿用 door_retry_after_press_sec）
    purple_patrol_arrive_px=22.0, # 紫箱巡检普通航点到点半径（0=沿用 goal_arrive_room_px）
    # ---------- ★ 2026-12-07 b35 实战寻路速度优化包（四项 · 全部 D006 可回退） ----------
    #   2026-12-07 五局通关日志量化（125207/131430/160805#R1..R3 平均 502s）四大瓶颈：
    #   ① 室内 NAV_WALK 每局 251~307 步全为停走脉冲（步间 0.26~0.34s，白扔 66~94s/局）；
    #   ② 远距（dist_goal>35px）每局 32~116 次 0.28s 碎步（160805#R1 连发 26 次卡 12s）：
    #      根因是近距偏心 seg_first 提前 break + 中间路点与终局共用 step_min_sec=0.28，
    #      且 _advance_waypoints 在玩家已略偏越过当前路点并直视下一点时仍拉回旧点；
    #   ③ 室外返程每局 36~63s：8<|dy|<24 下发 1.2s 斜键剧烈 Z 字、无地标用欧氏路程把
    #      Z 字算进进门距离（x=1041 过早降速、x=784 提前关图干等 12s）、全程停走脉冲；
    #   ④ 进楼迷雾命中 approx_prior_limit 退避时漏清 _approx_prior_count，醒来连炸 3 次再睡 6s。
    #   ⚠️ 以下每键置回「回退值」即逐项恢复旧行为（既有红线默认值一概不动）。
    nav_walk_continuous_enabled=True,          # 室内 NAV_WALK 行进间持续按住 WASD（False=旧停走脉冲）
    nav_walk_continuous_slice_sec=0.22,        # 持续按住时的单拍闭环切片时长（秒；b36 由 0.50→0.22 消走廊 S 弯；0.0=不启用持续）
    # ★ 2026-12-08 b38（D006 可回退）：纯单键、远距直道放宽到 0.30s，少约 1/4 次抓帧/读图闭环；
    #   `0.0` = 关闭，逐字节回退 0.22s 切片。
    nav_walk_continuous_straight_slice_sec=0.30,
    nav_walk_continuous_near_goal_px=42.0,     # 距最终目标 ≤ 该值退回精确停走脉冲防冲过头
    adaptive_step_lead_stub_px=20.0,           # 玩家距当前中间路点 < 该值且直视下一点时免受偏心 stub 夹角误杀（0.0=旧行为）
    adaptive_step_mid_min_sec=0.50,            # 远距（dist_goal > step_slowdown_px）非末路点自适应步长下限（0.0=旧 step_min_sec）
    wp_los_pass_advance_enabled=True,          # 略偏越过中间路点且直视下一点时平滑推进路点（False=旧只认 arrive_px）
    exit_outdoor_net_x_progress_enabled=True,  # 室外返程无地标时按净向西位移计进度（False=旧欧氏累计）
    exit_outdoor_dy_dead_px=18.0,              # 室外返程横向纠偏死区，≤该值纯西直走、>该值缩精细步防 Z 字（0.0=旧 8px/24px）
    exit_outdoor_continuous_enabled=True,      # 室外返程开阔直道行进间持续按住（False=旧停走脉冲）
    approx_prior_reset_on_cooldown_enabled=True,  # 定位退避清零 _approx_prior_count 防连吃 2 轮 6s 死等（False=旧行为）
    # ---------- ★ 2026-12-07 b36 跳跃避障 + 贴脸紫箱脚印 + 走路态标定 + 室外防早关（全部 D006 可回退） ----------
    stuck_jump_escape_enabled=True,            # STUCK_3D_ESCAPE 识别低矮障碍时沿全局路线方向+Space 跳跃越障（False=旧纯走/转）
    stuck_jump_max_attempts=3,                 # 单轮 3D 脱困最多连跳次数（防原地空跳死循环）
    stuck_jump_hold_sec=0.55,                  # 跳跃越障时方向键保持时长（秒，内含 Space 触发）
    door_stuck_jump_enabled=True,              # 门逼近遇门前低矮家具阻挡（侧滑无改善）时朝门跳越障碍（False=旧直接落扫视）
    chest_q_fail_native_nav_enabled=True,      # 图上紫箱贴脸 Q 扫未见箱（如隔屏风）→ 直接开图点紫箱图标+低头跟脚印（False=旧原地重走）
    calib_walk_fallback_min_px=5.5,            # 走路态探针位移 5.5~10px 时用两枚正交探针联合反解防 5 连败（0.0=旧严格 calib_min_px）
    outdoor_run_icon_check_enabled=True,       # 室外返程关图前先读跑步图标再切奔跑，防开图吞右键或反切走路（False=旧盲点右键）
    exit_outdoor_extra_max_steps=14,           # 室外返程抵左侧门区后玩家圆点仍在时的最大补步数（6=旧早关图干等 12s）
    # ---------- ★ 2026-12-20 b47 室外返程「圣诞树卡死」直角三角形绕行（全部 D006 可回退） ----------
    #   实测 journal_20261220_184330.log 18:53:25~18:54:55：出楼后屏幕坐标 1368→1189 被圣诞树 +
    #   礼物堆挡住，w 62 拍零位移（旧 stuck 纠偏只在 is_base=地标 生效，无地标保底模式无任何绕障）
    #   → 90s 超时 → Submit 等待超时 → 回 EXIT_OUTDOOR_WALK 死循环。
    #   机制：无地标分支连续 stuck_n 拍位移<5px → 「直角三角形」绕行：向上抬升 lift_px →
    #   向左横穿 span_px → 回落 start_y 中线；抬升被挡翻向下，横穿被挡继续抬 80px。
    exit_outdoor_detour_enabled=True,          # False=旧行为（一直 w 到超时循环）
    exit_outdoor_detour_stuck_n=2,             # 连续零位移拍数（<5px）→ 触发绕行
    exit_outdoor_detour_lift_px=170.0,         # 垂直抬升高度（屏幕 px；先向上）
    exit_outdoor_detour_span_px=280.0,         # 横向跨越宽度（相对卡点 x；1189→909 越过树区）
    exit_outdoor_detour_tol_px=20.0,           # 回落中线到位容差（px）
    exit_outdoor_detour_max_ticks=36,          # 单轮绕行拍数上限（耗尽停绕回原逻辑）
    exit_outdoor_detour_step_sec=0.6,          # 绕行单拍步长（秒）
    # ---------- ★ 2026-12-20 b48 绕行「横穿被挡」改直接回落 + 抬升上限（全部 D006 可回退） ----------
    #   b47 第 3 局实测（journal_20261220_192121.log 19:47:45~19:52）：横穿在 x≈1006 被左侧围墙挡住后
    #   仍「继续抬升 80px」→ 抬到 y≈194、再横穿、(拍数耗尽)→ 原逻辑又把人带到 y≈160（地图上沿把
    #   玩家圆点裁掉 → 读不到 player → Submit 复核误判「已在准备房间」）；b47 第 1/2 局则是「横穿被挡 →
    #   抬升被挡 → 翻向下 → 回落」才成功。改为：横穿被挡时若已向西跨过 bypass_px（撞到的已是左墙、
    #   树已绕过去）→ 不再往上抬，直接转「回落」回中线；抬升目标另设屏幕 y 下限 min_y 防再被带到上沿。
    exit_outdoor_detour_bypass_px=120.0,       # 横穿被挡时已西移≥该值 → 直接回落（0.0=旧：继续抬 80）
    exit_outdoor_detour_min_y=230.0,           # 绕行抬升的屏幕 y 下限（0.0=不限制）
    # ---------- ★ 2026-12-25 b60 室外返程绕行防乒乓死循环 + 南向封顶（D006 可回退） ----------
    #   实测 12-23 R2（2/2 紫 34000 败）：drop 被挡切 cross，但 ox-x>=bypass_px 仍成立
    #   → cross↔drop 无限乒乓；12-23 R1（2/2 紫 25000 败）：翻向南后无 max_y 封顶一路走到 y≈882。
    exit_outdoor_detour_max_y=720.0,           # 南向绕行抬升的屏幕 y 上限（0.0=不限制，旧行为）
    exit_outdoor_detour_drop_clear_px=40.0,    # drop 被挡切 cross 后须再向西跨该值才允许短路回 drop（0.0=旧）
    exit_outdoor_detour_drop_max_retries=3,    # 单轮绕行 drop 被挡重试上限（超限停绕回原直走）
    # ---------- ★ 2026-12-29 b78 室外返程主动北绕（防撞圣诞树后翻南困死 · D006 可回退） ----------
    #   实测 journal_20261229_175527.log：15/15 局全撞 (1189,525)，3/3 败全因贴树后北抬受阻
    #   翻南陷入 (985,631)/(1004,609) 至 762-769s 超时；提前在 x∈[1205,1275] 北抬可绕开。
    exit_outdoor_prelift_enabled=True,         # False=旧 b47（撞停后再绕）
    exit_outdoor_prelift_x_min=1205.0,
    exit_outdoor_prelift_x_max=1275.0,
    exit_outdoor_prelift_min_y=420.0,
    # ★ 2026-12-30 b82（D006 可回退）：b78/b47 抬升过冲防乒乓（False=旧 abs(dy)<=12.0）。
    exit_outdoor_detour_lift_overshoot_enabled=True,
    # ---------- 实时诊断抓帧（桌面真机跑时供 Agent 侧 read_file 看画面） ----------
    # 默认关（D006）；由 work/local_normal_route.py 显式打开并按时间戳建目录。
    live_snap_enabled=False,
    live_snap_dir="",
    live_snap_interval_sec=10.0,
    live_snap_max_files=120,
    # ---------- ★ 2026-12-16 b39 99%稳定与满目标六修（全部 D006 可回退） ----------
    calib_deadlock_esc_enabled=True,                    # 标定死锁检测到拾取取消态(ESC)或连续死锁按 ESC 解冻（False=旧）
    calib_deadlock_esc_max=2,                           # 单次标定死锁最多点按 ESC 次数
    exit_safebox_loot_keep_trying_enabled=True,         # 准备房且背包有产出时从 EVAC_HANDOFF 微移重寻封缄柜（False=旧）
    exit_safebox_loot_min_bag=1000,                     # 触发有产出重寻封缄柜的最低背包价值（<=0 不设下限）
    exit_safebox_loot_rearm_sec=10.0,                   # EVAC_HANDOFF 停留超过该秒数且仍在准备房有货时重寻一次
    evac_stuck_keep_obstacles_first_round_enabled=True, # _handle_evac_stuck 首轮保留最近动态阻塞圆（False=首轮即全清）
    west_room_wall_rects=((89, 320, 92, 360),),         # 撤离西侧死房玻璃隔墙矩形（()=旧穿墙假设）
    chest_confirm_bag_glitch_tol=100.0,                 # 开箱前基线 < 该误读阈值且开箱后 >= 紫箱门槛视为水滴0->误读（0=旧）
    chest_low_delta_keep_hunt_eligible_enabled=True,    # 开箱增量 < 5000 时不将箱坐标写入已确认排除集，保留补猎（False=旧）
    # ---------- ★ 2026-12-17 Wave 2C 加页手记 99% 满目标四修（全部 D006 可回退） ----------
    exit_safebox_pitch_cap_enabled=True,                # 封缄柜重试轻抬镜头封顶 [-10°, 0°]，禁跨 cycle 叠加仰望天花板（False=旧）
    exit_safebox_aim_recheck_max=2,                     # 对准封缄柜转向后保留稳帧/同向微调窗口，不下一帧立刻 +45° 转走（0=旧）
    chest_quota_hunt_abundant_extend_sec=90.0,          # 对局剩余 ≥ min_remain_sec 时为补猎追加 90s（总量 180s；0.0=固定 90s）
    view_unknown_loop_recovery_enabled=True,            # view_unknown_loop 同步走 _open_map_recovery 清 UI/点重连（False=仅通用退避）
)

# ---------- 干净主图 / 路线证据重建（离线，D006 可回退） ----------
MASTER_MAP = dict(
    include_right_half=True,       # False = 旧残缺 153 点左半路线
    snap_to_walkable=True,         # False = 不做净空吸附（仅对照，不能过节点验收）
    min_clearance_px=6.0,
    route_step_px=30.0,
)

# ---------- 室内路线导航（2026-10-02 新增，用户画的路线上线）----------
# ★ 需求源头（用户真机原话）：「现在卡在大厅一直在这绕路，**完全没有一点路线规划**」
#   +「我之前给过你我亲手画的路线图，**照那个走**，要既能识别地图又能识别建筑死胡同」
#
# 实现：`core/indoor_route.py` 把三个现成资产拼起来 ——
#   · 路线 = `logs/route_guide/v2_waypoints.json`（用户手绘 153 点闭环）
#   · 可走面 = `core/indoormap.py`（死胡同/墙/栅栏识别，路点非法就吸附或跳过）
#   · 闭环走位 = `core/node_nav.MapWalker`（开图读玩家纠偏，已真机跑通）
#
# 灰度纪律（D006）：
#   · `enabled=False` ⇒ `IndoorRoute.tick` 立刻返回 False，落到原来的 NavBrain/盲扫
#     （**行为一字不变**，这是回退口子）。
#   · `loop=True`（默认）⇒ 绕完一圈从头再来（用户："先跑通绕整圈"）。
#   · `arrive_px=55` 比 NODE_NAV 的 40 宽松：153 点不需每个都精确压中。
INDOOR_ROUTE = dict(    # ⚠️⚠️ **2026-10-02 04:0x 降级为默认关** —— 原因见 HANDOFF「A6 / 室内路线」：
    #   逻辑层已验证正确（离线验算 `plan_keys` 给的键方向对：目标在左下 → `['s','d']`），
    #   但**执行层方向反了**：真机实测角色朝**远离目标**的方向走
    #   （玩家 x `1098→1177→1248`，而目标 x=1028）⇒ 余距**越来越大**、
    #   每点判卡死跳过（40 次/局）、走不完一圈。
    #   怀疑：`EntryNode` 的标定向量是**室外地图**坐标系，室内复用同一向量但
    #   视图朝向/坐标系不同 ⇒ **需用户配合做"室内按 W 看玩家往哪走"的定标**。
    #   ✅ **改回 True 即可重新启用**（判据/前瞻/卡死/死胡同都已就位，只差方向定标）。
    # ⚠️ **默认关**：方向问题未定标（见 HANDOFF「A6」/ 本班总结）。
    #   改回 True 即启用（判据/前瞻/卡死/死胡同/**室内标定**都已就位）。
    #   ★ 2026-10-02 D 班**临时开**（真机验证"自动切全览"，HANDOFF D 班⑥）：
    #     验证完按 D006 处置（确认保留或改回 False）。
    enabled=True,
    loop=True,
    arrive_px=55.0,
    max_miss=4,
    open_wait=0.55,
    # ★★ 2026-10-02（真机实锤：走完整圈但 `Loot` **0 次**、背包 0）：
    #   每 N 个路点**关图一拍看一眼世界** —— 地图是不透明覆盖层，开着图时
    #   `ctx.badge()`（世界锚定 F 徽章）检测不到 ⇒ `should_engage → Loot` 永不成立。
    #   代价：每 6 点多一次开关图（~1s）。`0` = 从不关图（旧行为，D006 回退）。
    # ★ 前瞻点数（pure pursuit）：目标 = 前方第 lookahead 个路点。
    #   离线推演（tools/simulate_indoor_route.py）：点距中位 21px、
    #   每步脉冲 ~39px ⇒ **一步跨过 2.2 个点** ⇒ lookahead 必须 >2.2，取 4。
    #   1 = 退化成逐个点（旧行为，D006 可回退）。
    # ⚠️ 离线推演（标定向量下）显示 lookahead=1 反而反转最少（34 次 vs 298）
    #   —— 密集点距下逐个点已是合理设计；先回 1，等真机诊断再定。
    lookahead=1,
    # ★★ 2026-10-02（方向反了的正解）：**进室内后重新标定一次方向**
    #   （EntryNode 的标定在室外做，室内地图坐标系可能不同）。
    #   全自动三拍（读P0→按W→读P1→按D→读P2），失败则沿用旧向量。
    #   False = 跳过标定（旧行为，D006）。
    calib=True,
    calib_min_px=6.0,
    calib_angle_tol_deg=25.0,
    # ★★★★ 2026-10-03 凌晨（Q 班·**执行层真因**）：室内标定的**向量幅值下限**。
    #   真机实锤（`logs/_p1b.stdout.log` 01:26:33~35）：室内标定跑在 **view=myloc**
    #   （相机跟随）里 —— 玩家标记钉死在屏幕中心（D 班 205 帧实锤），角色在走标记也不动
    #   ⇒ 标定量到的"位移"是**重绘抖动**：W=(6,-8)（幅值 **10**），
    #     而健康值 ≈**39**（同局 EntryNode 室外标定 (39,-8)；历史 (38,-4)/(36,8)）。
    #   垃圾向量进 planner ⇒ 选键全错 ⇒ 角色朝**反方向**走
    #   （点 17：目标在左上 (885,497)、角色向 +x 走 53px，余距 255→291 越走越远；
    #     点 15/18/19 干脆零位移）⇒ 路线卡死在 29/153。
    #   修法（两道防线，都在 `core/indoor_route.py::_calib_tick`）：
    #     ① **先切视图再标定**：读图发现 view ≠ expect_view ⇒ 先点「全览」再标
    #        （myloc 下标定无意义）；切换预算用尽 ⇒ 放弃标定沿用 EntryNode 向量；
    #     ② **幅值下限**（本键）：两键任一幅值 < 15px ⇒ 判污染，有界重标一次，
    #        再失败就放弃 —— `resolve_vectors` 自带的 min_px=6 挡不住"抖动 10"，
    #        且它"只有 D 够长 ⇒ 用 left_of(D) 造 W"的兜底会把半个垃圾也当真。
    #   取 15：健康值 (~38) 的 40%、抖动值 (10) 的 1.5 倍，两侧都留余量。
    # ★★★★★ 2026-10-04（本班**死结真因**）：**标定探针按住时长** ★★★★★
    #   室内标定 **141 次全部失败（0 成功）**，而室外 EntryNode 标定健康（中位 37px）。
    #   离线审计（`logs/*.log` 141 个）实测位移分布：
    #     室外（`walker.pulse(..., calib_probe_sec=0.60)` **阻塞按住 0.6s**）：
    #       W 中位 **37px**，98% 达 15px 门槛  ✅
    #     室内（`_calib_tick` 只 `motion.move()` 后**立刻 return**）：
    #       W 中位 **0px**，**100% 低于 15px**，成功 **0/141**  ❌
    #   ⇒ 真因：`_calib_tick` 的按 W 时长 = **一个主循环 tick**（`LOOP_TICK=0.04`
    #     + 一帧处理 ≈ 0.05~0.1s），只有室外探针的 **1/6~1/12** ⇒ 位移 0~2px
    #     ⇒ **永远过不了 `calib_min_vec_px=15`** ⇒ 5 次全废 ⇒ 室内路线走不起来。
    #   ⚠️ 这是「**配置加了但没读**」坑的**第 4 例**：本键在 `ENTRY_NODE` 段早有，
    #     但 `INDOOR_ROUTE` 段**没有**、`IndoorRoute.__init__` 也**没读** ⇒ 静默失效。
    #   ⚠️ 日志里「疑似玩家标记未跟手（视图/重绘滞后）」是**误诊** —— 真因是探针太短。
    #   ⇒ 前两班在**幅值**上打转（`min/max(W,D)` 改来改去）注定无解：
    #      位移 0px 不是"阈值定错"，是"压根没按够时间"。**量纲错了，阈值怎么调都错。**
    # ★★★★★ 2026-10-04 晚班·续（真机四方向 + 时长-位移曲线实锤）：**室内比室外慢 6 倍** ★★★★★
    #   探针时长接对线后，真机仍量不到位移 ⇒ 再查发现 `0.60` 是按**室外**速度定的
    #   （室外 38px/0.6s = 63px/s）⇒ 室内照抄必然不够。真机实测（同位置按 W，fullview）：
    #     · 四方向诊断：W/A/S/D 各按 0.6s **都能走、方向正交**，但**等距 8px**
    #       ⇒ **不是撞墙**（撞墙会有方向走不动）；
    #     · 时长-位移曲线：0.30s→6px ｜ 0.60s→7px ｜ **1.20s→16px** ｜ **2.40s→25px**
    #       ⇒ 室内速度 ≈ **10.4 px/s**（室外 63px/s 的 **1/6**），且**不是量化饱和**
    #         （位移能涨到 25px）⇒ **加长探针即解**，不必改判据。
    #   取 2.0s：线性外推 ≈ **22px**，稳过 `calib_min_vec_px=15`。1.2s 的 16px 太临界
    #   （数据点 0.30→0.60s 只涨 1px，说明有抖动/量化，得留余量）。
    #   ⚠️ `ENTRY_NODE.calib_probe_sec` **保持 0.60**（室外快、0.6s 已量 38px）——
    #      这正是 config **分段独立**的价值：室内外速度差 6 倍，**不许共用一个值**。
    # ★ 真机复验再校（2026-10-04 20:2x）：2.0s 实测位移 **14~16px**，卡在 15px 门槛边缘
    #   ⇒ 重试 4 次才成功 1 次（`W=14px D=14px` 连续三次不达标，第 5 次 16.2px 才过），
    #   且 D 夹角 154° 被判污染、只能靠正交推导 ⇒ **向量质量不高**。
    #   ⇒ 再加长到 **3.0s**（实测速度 7px/s ⇒ 预期 ≈21px，一次过 + 向量更准）。
    #   ⚠️ **不动 `calib_min_vec_px`（门槛）** —— 量纲问题就修量纲，别重蹈前两班
    #      在幅值阈值上打转的覆辙。
    calib_probe_sec=3.00,     # ★ 室内探针按住时长（秒）；室内慢 6 倍 ⇒ 比室外(0.60)长
    calib_min_vec_px=15.0,
    # ★★★ 2026-10-03（依 `_p14` 真机数据，用户"专心破死结"）：**污染判据改成"两键都太小"** ★★★
    #   实测：脱困候选 s→a→d→s，其中**按 d 之后** W=11px（**真位移**）、D=3px。
    #   旧判据 `min(W,D) < 15` 把它**整批判污染** ⇒ 丢掉可用的单边向量，
    #   之后按 s 又退回 W=1px ⇒ 5 次全废、IndoorRoute 走不起来（死结没解开）。
    #   `resolve_vectors` **本来就有**「只测到 W ⇒ D=right_of(W)」的正交兜底（③④），
    #   只是 `min_px` 传 15 把 8~15 这段可用区间挡掉了。
    #   ⚠️⚠️ **默认值保持 15（=旧行为），别调低**（2026-10-03 实测教训）：
    #      原依据写着「抖动值 ≈10px」，而 `_p14` 的**真位移只有 11px**（按 d 脱困后）
    #      ⇒ **抖动 10 与真位移 11 几乎重叠，单靠幅值分不开**。我一度想设成 8，
    #      钉子当场红 5 条（幅值 10 的抖动被当真向量）⇒ 已改回。
    #      要破"标定过不了"的死结，别在幅值上做文章，去用**重复性/脱困键序**。
    calib_min_accept_px=15.0,
    # ★★★ 2026-10-03（用户拍板"要修，按你的建议来"）：**绝不沿用室外向量** ★★★
    #   真因（`logs/_p9.stdout.log` 17:31:4x）：进楼后室内标定失败 ⇒ 旧行为**沿用
    #   EntryNode 的室外向量** ⇒ `vec_d=(-10,+36)` 说按 d 走**下偏左**、实测位移却是
    #   **(+22,+16) 右下** ⇒ 走反 ⇒ 点 1~14 全部"卡住→跳过"。
    #   `core/node_nav.py:170` 早记着「W = 相机前方，不是地图固定轴」—— 进楼后相机
    #   朝向已变，室外向量**结构性**不适用，不是偶发误差。
    #   修法（两层）：
    #     ① **给足重试 + 等待**（主要收益）：`calib_retry_max` 次、每次间隔
    #        `calib_retry_wait_sec`，给地图重绘/玩家标记跟手留时间
    #        （`_p9` 就是 4 秒内连试 2 次都撞在重绘滞后上，2 次就放弃太急）；
    #        2026-10-03 `_p12` 又把默认调到 **5**：脱困候选 s/a/d 三个，3 次重试
    #        **轮不到 d**，而实测 W 随脱困 0→1→11px 在涨 ⇒ 多给几轮很可能就过阈值。
    #     ② **用尽后不沿用**（兜底）：`calib_reuse_entry_vector=False` ⇒ 判"方向不明"，
    #        **停住不乱走**、交还上层重新定位（乱走比不走更糟）。
    #   ⚠️ **可回退**（D006）：`calib_reuse_entry_vector=True` ⇒ 逐字节旧行为
    #      （失败就沿用 EntryNode 向量）。
    calib_retry_max=5,
    calib_retry_wait_sec=1.5,
    calib_reuse_entry_vector=False,
    # ★★★ 2026-10-03（用户"做脱困试步"）：**标定前先脱困** ★★★
    #   真因（`logs/_p11.stdout.log` 19:20:1x）：进楼后三次标定 **W=0px**、D=2~9px
    #   ⇒ 按键生效但 **W 方向前方被挡**（现场帧 `_p11_frames/frame_00052.png`：
    #   角色在走廊、**前方一片黑暗**）。⇒ 死结「标定需要位移 → 位移需要脱困
    #   → 脱困需要方向 → 方向需要标定」。
    #   修法：重试**不是干等**，先按 S/A/D 挪开（脱困试步）再标；标定一旦成功就
    #   证明脱困了；全试过仍不行才走"不沿用+停住"的兜底。
    #   ⚠️ **可回退**（D006）：`calib_unstick_enabled=False` ⇒ 回到"干等 1.5s"旧行为。
    calib_unstick_enabled=True,
    #   ★ 键序：**侧移优先**（2026-10-03 `_p14` 实测）—— 贴墙时**侧移最能滑开**：
    #     按 `d`（侧移）之后 W=11px（最好）｜按 `s`（后退）之后 W=1px（最差）。
    #     旧序 (s,a,d) 把最有效的 d 排在第 3，轮到它之前就耗尽了重试次数。
    calib_unstick_keys=("d", "a", "s"),
    #   保持时长：脱困要**真的挪开**，只发一拍常常不够
    #   （`logs/_p12` 实测：W 从 0 只涨到 11px，仍低于 15px 阈值）。
    calib_unstick_hold_sec=0.35,
    # ★★★★★ 2026-10-04 晚班·续：**按自由行程定走位时长**（脱困只走 15% 的修法）★★★★★
    #   真机实锤（`logs/_q5` / `_x1`）：`free_rays` 量到**自由行程 140px**，但脱困只按
    #   固定 0.35s ⇒ 实走 21.6px（**15%**）⇒ 挪不出死角 ⇒ 点 84~92「坐标冻结」
    #   （`走位=动` 但玩家坐标 (1044,708) 不动 = **局部撞墙**）。
    #   ⇒ `find_open_direction` 现在**把 `dist` 带回**，走位时长 = `dist / 速度`（封顶）。
    #   ⚠️ `calib_unstick_speed_px_s` 是 **dist→时长**的换算速度（**不是**标定探针速度）：
    #      取行走速度的保守估计 60px/s（室外实测 63px/s）。140px ⇒ 2.33s，被上限截到 2.0s。
    #   ⚠️ **可回退**（D006）：`calib_unstick_dist_sec=False` ⇒ 用固定 `calib_unstick_hold_sec`
    #      （0.35s 旧行为，只走 15%）。
    calib_unstick_dist_sec=True,       # ★ 按自由行程 dist 定走位时长（False=固定 hold_sec 旧行为）
    calib_unstick_speed_px_s=60.0,     # ★ dist→时长 的换算速度（px/s，行走速度保守估计）
    calib_unstick_hold_cap_sec=2.0,    # ★ 走位时长**上限**（秒）—— 别为一条窄道走十几秒
    #   ★★★ 脱困**要含转身**（2026-10-03 依 `_p15` 真机帧 `frame_00018`）★★★
    #   画面实锤：角色**正面贴着一面墙**（面前全是护墙板、看不到房间）⇒ 按 W 直接撞墙、
    #   位移 0（`W=0px` 的真根源）。旧脱困**只平移（WASD）** —— 贴着墙平移当然脱不开。
    #   ⇒ 先**转身面向开阔**再挪。交替左右转（免得转进另一个死角）。
    #   ⚠️ **可回退**：设 0 ⇒ 不转身（回到只平移的旧行为）。
    calib_unstick_turn_deg=180.0,
    #   ★★★★ 主脱困 = **边走边跳（w + space）**（2026-10-03 用户拍板）★★★★
    #   用户原话：「你可以加跳跃，边走边跳（w+space）这样脱困概率大很多」。
    #   为什么比平移强：**跳跃能越过低矮障碍/台阶/门槛** —— 贴墙时平移被挡死，
    #   跳一下往往就过去了（正是"卡在刚进室内的那个房间"的形态）。
    #   ⚠️ **可回退**：`calib_unstick_jump=False` ⇒ 退回"平移脱困"（D006）。
    calib_unstick_jump=True,
    calib_unstick_jump_key="space",
    #   ★★★ 2026-10-04（用户拍板）：**脱困加「地图定位找开阔方向」** ★★★
    #   真因（logs/_q3 frame_00017）：角色进楼后落在**死角**（四周被墙包住），
    #   盲试脱困全废：平移 ❌ ｜+转身60° ❌ ｜+转身180° ❌ ｜+w+space 走+跳 ❌（跳不过墙）
    #   ⇒ 盲试出不去，得**用地图判断哪边开阔**，朝那边走。
    #   ⚠️ 用户红线「打开地图时不能移动视角」⇒ 地图定位**开图只看不动**、看完关图再走。
    #   ⚠️ 失败/出错 ⇒ 落回**盲试**（原行为），不硬走。
    #   ⚠️ **可回退**（D006）：calib_unstick_maplocate=False ⇒ 回到纯盲试。
    calib_unstick_maplocate=True,
    #   ★ 脱困后**缓冲**（2026-10-04 真机 `_q5`）：让地图重绘/玩家标记跟上再标定。
    #   实测：地图定位脱困**成功了**（找到最开阔方向 210°、自由行程 140px，按 a+跳），
    #   但下一步标定报「连续读不到玩家」—— 关图/移动后立刻标定，地图还没渲染好。
    calib_unstick_settle_sec=1.0,
    # ★★★ 2026-10-03（用户："先把路线优化到位"）：**从最近路点接上** ★★★
    #   真因（`logs/_p9.stdout.log` 的 `余 155px` 反推 + `logs/route_guide/v2_waypoints.json`）：
    #     进楼落点 base≈(1120,664)，而**路点 1=(1071,811) 在落点下方 147px**；
    #     落点 y=664 其实对应**路点 10=(951,661)** 的高度。固定从路点 1 起步
    #     ⇒ 被要求"回头往下走"，方向矛盾 ⇒ 在第一个区域来回跳点
    #     （用户观察：「开局还是在室内第一个区域窜来窜去」）。
    #   153 点是**闭环**（`core/indoor_route.py` 文件头），从哪进都通
    #     ⇒ 首次定位就从**离落点最近的路点**接上，跳过已在身后的点。
    #   ⚠️ **可回退**（D006）：`auto_start_nearest=False` ⇒ 逐字节旧行为（固定从路点 1）。
    auto_start_nearest=True,
    # ★★★ 2026-10-03 凌晨（Q 班）：**卡住先绕障，别急着跳点**。
    #   真机实锤（`logs/_p2.stdout.log` 76 次卡住）：**每个路点卡 1 次**（点 1~72 各一次、
    #   无集中热点）⇒ 不是某处有物理障碍，而是**系统性每点一卡**（角色贴墙/贴栅栏就停）。
    #   而旧"卡住→跳点"的代价链 = `release()`（松键+**关图**）→ 重开图 → 切全览
    #   ≈ **5~8s/点** ⇒ 72 个点把一局的大半时间耗在跳点开销上（余距中位 304px）。
    #   ⇒ 卡住时先用 `indoormap.detour_point`（**早已实现却从未接线**）挑一个
    #      "朝目标一侧自由行程最大"的绕行点，在 `detour_sec` 内**替代**路点作为走位目标：
    #      · 绕成了 → 原路点继续去（**不跳点**）；
    #      · 绕障期间再卡 → 不叠绕（防套娃），走跳点老路；
    #      · 挑不出绕行点（三面堵）→ 走跳点老路。
    #   ⚠️ 绕障期间到达判定**不生效**（绕行点不是路点，到了不许推进 idx）。
    #   ⚠️ `detour_on=False` ⇒ 旧行为（直接跳点，D006 回退）。
    #   ★★ 2026-10-03 03:1x **实测证伪，默认改为 False**（代码保留）：
    #     对照（同地图同向量，`logs/_p3.stdout.log` vs `_p2.stdout.log`）：
    #       detour_on=True  ⇒ 绕障 39~59 次/局、卡住跳过 13~22、最大路点 **21~22**
    #       detour_on=False ⇒ 卡住跳过 84 次、        最大路点 **73**
    #     ⇒ 绕障**更差**。原因：绕行点由 `detour_point(mask,…)` 挑选，而 mask 在
    #       relative 口径下把**未探明区当可走** ⇒ `free_rays` 量出的"自由行程"
    #       包含大量物理上走不通的未探明区 ⇒ 绕行点常落在**走不到的地方**
    #       ⇒ 2.5s 绕障 + 走回 + 再卡，比直接跳点**更慢**。
    #     ⇒ 要让绕障生效，先得让 mask 分得开"未探明走廊"与"未探明墙"
    #       （与 `WALK_V_CEIL_REL` 段的同族色问题同源）。在那之前保持 False。
    detour_on=False,
    detour_sec=2.5,          # 一次绕障最多走多久（秒）；到期回正常路点
    # ★★★★ 2026-10-03 凌晨（Q 班·**第二道修法**）：**试步解卡**（优先于一切 mask 推理）。
    #   证据链：卡住归因（`tools/diag_stuck_attribution.py`，76 次事件）——
    #     贴路点(<30px) **64%** ｜ mask 可走但物理被挡 **36%** ｜ 误判不可走 **0%**
    #   ⇒ 判据修复后卡住全是**物理贴墙**，而 mask 分不开"未探明走廊/墙"（同族色已证，
    #      mask 绕障已证伪见上）⇒ 唯一可靠的信号是**实测位移**。
    #   机制：卡住时按 `node_nav.escape_candidates`（EntryNode 已真机验证的序列：
    #     原方向→目标侧切→反侧→**沿来路后退**）逐个**试步 0.6s**，每步**复读玩家标记**
    #     量真实位移，动了 ≥8px ⇒ 解卡（键停在该组合，下拍重规划）；全不动 ⇒ 跳点老路。
    #   真机先例：`_p3` 02:46:59 `绕障奏效：d 移动 38px → 回到走位`。
    #   ⚠️ 有界：最多 `unstick_max_try` 个候选 × `unstick_step_sec`；试步阻塞主循环（可接受）。
    #   ⚠️ `unstick_on=False` ⇒ 旧行为（直接跳点，D006 回退）。
    unstick_on=True,
    # ★★★★★ 2026-10-04 晚班·续二：**试步时长也要按室内速度**（同 `calib_probe_sec` 的坑）★★★★★
    #   真机实锤（`logs/_y1.log`）：点 107~140 一路「试步 3 个候选均未动（**最大 6px**）→ 跳点」，
    #   但 6px **不是没动**，是**不够 8px 门槛**：
    #     `unstick_step_sec=0.6s` × 室内速度 7~10.4 px/s = **4.2~6.2px** < `unstick_moved_px=8`
    #   ⇒ **永远判「未动」** ⇒ 逐点跳，跳 13 个点才走完一圈（点 107~140 整段废掉）。
    #   ⚠️ 这是**第 4 处量纲**，与 `calib_probe_sec` 完全同型（探针 0.6s→7px 卡 15px 门槛）。
    #   ⚠️ 原注释写「与 EntryNode `escape_step_sec` 同量级」—— **错**：那是**室外**（63px/s），
    #      室内只有它的 1/6~1/9，**不许共用一个值**（同 `calib_probe_sec` 的教训）。
    #   取 2.0s：室内 7~10.4 px/s ⇒ 试步 14~20px，稳过 8px 门槛（1.14s 只是临界）。
    #   有界不变：3 候选 × 2.0s = 6.0s，仍在可接受范围。
    #   ⚠️ **不动 `unstick_moved_px`（门槛）** —— 量纲问题就修量纲，别重蹈幅值覆辙。
    unstick_step_sec=2.0,    # ★ 每个候选的试步时长（秒）；室内慢 6~9 倍 ⇒ 比室外(0.6)长
    unstick_moved_px=8.0,    # 试步后位移 ≥ 它才算"动了"（EntryNode escape_moved_px 同值）
    unstick_max_try=3,       # 最多试几个候选
    # ★★★★★ 2026-10-04 晚班·续四：**真死角要转身**（平移出不去）★★★★★
    #   真机实锤（`logs/_w2.log` 点 98~105）：试步「均未动（**最大 0px**）」——
    #   与「6px 卡门槛」不同，是**物理围死**：`escape_candidates` 全是**平移键**，
    #   角色**面向墙**时平移全被挡 ⇒ 怎么试都 0px ⇒ 只能跳点。
    #   ⇒ 平移耗尽后**转身再走**（面向墙时转身才走得动）。
    #   ⚠️ 安全：脱困时**地图已关** ⇒ 不违反「打开地图时不能移动视角」红线。
    #   ⚠️ **可回退**（D006）：`unstick_turn_deg=0` ⇒ 不转身（只平移旧行为）。
    unstick_turn_deg=180.0,  # ★ 真死角脱困的转身角度（0=不转身）
    # ★★★★★ 2026-10-05 凌晨：**连续卡住 ⇒ 批量跳点**（省逐点开销）★★★★★
    #   真机实锤（`logs/_w4.log` 点 99~105）：一段**物理障碍**（8 个点走不过去），
    #   逐点跳 = 8 次 × ~15s（卡住判据 + release + 重开图 + 切全览）≈ **2 分钟**耗在跳点上。
    #   ⇒ 连续跳过 `skip_batch_streak` 次后，一次跳 `1 + skip_batch_extra` 个点。
    #   ⚠️ **可回退**（D006）：`skip_batch_extra=0` ⇒ 逐点跳（旧行为）。
    #   ⚠️ 只对**连续卡住**生效（`_skip_streak` 达标才批量），偶发单点卡仍逐点跳。
    skip_batch_streak=3,     # 连续跳过多少次后开始批量跳
    skip_batch_extra=2,      # 批量跳时额外跳过几个点（共跳 1+extra 个）
    peek_every=6,
    # ★★ 2026-10-02（route3 实锤：卡在点 42 二十多秒、倒计时耗尽「迷失」）：
    #   **单点停留上限**（秒）—— 超时即跳过该点 + 交还控制权。
    #   ⚠️ **调参踩过**：先试 12s ⇒ 太短！正常走一个点本就要 3~12s
    #     （含开关图/纠偏/僵死自救），结果**正常的点也被跳过**（route4 实测
    #     32 次超时、点推进反而变慢）。⇒ 放宽到 **30s 只做兜底**；
    #     主判据仍是"连续零位移"（`max_stuck`）。
    #   `0` = 关掉（旧行为，D006）。
    wp_timeout=30.0,
    #   ★★★★ 2026-10-21 凌晨（Bug D，_s38 实锤）：**余距发散检测**。_s38 标定向量
    #     语义颠倒（垃圾读数过了 76°±25 正交容差），玩家按 d+w 余距 191→382px 翻倍，
    #     位移一直在发生 ⇒ 零位移/冻结/推进确认全盲，一路跳点 12 个直到迷失。
    #     dwell ≥ walk_regress_dwell(6s) 且余距比进点基准涨超 walk_regress_dist(120px)
    #     ⇒ 判走位系统性反向 ⇒ 清向量强制三拍重标定 + 并入卡住管线（跳点照常）。
    #     ⚠️ **可回退**（D006）：`walk_regress_dist=0` ⇒ 关闭检测（旧行为）。
    walk_regress_dist=120.0,
    walk_regress_dwell=6.0,
    #   ★★★★★ 2026-10-22 夜班：**夹角反向观察**（**只记日志、不触发动作**）。
    #     背景：`HANDOFF ⑰` 用 544 段实测出「夹角 ≥120° 且 moved≥25px」精度 **97%**，
    #     但**漏检 20 段真实存在**，且 `⑱` 证明「干净样本组 = 0 段」（每局都带视图
    #     假阳污染）⇒ 结论**不足以直接上线**。
    #     ⇒ 本班只把「若启用会触发几次、什么形态」记进日志，
    #       让下一班/用户用真机数据决定是否上线（避开"没取证就改阈值"的老坑）。
    #     纪律：只用**已有**的 `_pos_hist` 算方向（不新增读图/阻塞），
    #       绝不改 `_regressed`/`_calib_done`/`_wp_dist0`/`idx`，同点最多记一次。
    #     ⚠️ **可回退**（D006）：`angle_observe=False` ⇒ 连算都不算。
    angle_observe=True,
    angle_observe_deg=120.0,        # 触发阈值（⑰ 的最优折中，精度 97%）
    angle_observe_min_px=25.0,      # 位移门槛（低于此夹角是噪声，⑰ 已验证）
    angle_observe_min_dwell=6.0,    # 只在 dwell≥此值时才算（不每拍算）
    #   ★★★★ 2026-10-21（方案 B，用户拍板）：**不可达路点拉黑**——卡住跳点时
    #     拉黑吸附目标；进点时同片 ±wp_block_px 的点在窗口内直接跳过（不进
    #     绕障/门F/试步管线）。栏杆/楼层高差地图不可见（P2 判定），只能拉黑兜底。
    #     跨局保留（地图固有障碍）。语义照抄 nav.py 的拉黑（90s/惰性过期/上限淘汰）。
    #     ⚠️ **可回退**（D006）：`wp_block_sec=0` ⇒ 关闭（旧行为：冷却 8s 回头再撞）。
    wp_block_sec=90.0,
    wp_block_px=40.0,
    wp_block_max=8,
    #   ★★★★★ 2026-10-22 夜班（_s46/_s48 两局 22 次事件实锤·**拉黑变自证预言**）：
    #     旧代码把「目标在拉黑区」写进 `_stuck_now`，即**黑名单本身当成卡住的证据**
    #     —— 一拍都不用走就判卡，且因 `wp_block_px=40` 而 153 点相邻间距
    #     **中位 21.2px / 最大 30.0px（152/152 段 ≤ 40px，`v2_waypoints.json` 实测）**，
    #     拉黑一个点 ⇒ **邻居全在同一圆内** ⇒ 跳过去立刻又"卡住" ⇒ 再拉黑下一片。
    #     铁证（零例外）：
    #       · _s48：20 次「卡住」中 **14 次 `dwell=0s / 零位移=0 拍`**（刚进点、
    #         一步没走），这 14 次与「拉黑区命中」点号 **14/14 完全一致**；
    #       · _s46：12 次中 8 次立即判卡，与拉黑命中 **8/8 完全一致**；
    #       · 5 分 20 秒连跳 20 点（16s/点）→ `迷失` 结算。
    #     ⇒ `wp_block_triggers_stuck=False`（默认）：拉黑**只短路**绕障/试步的昂贵
    #       开销，**不再单独构成卡住判据** —— 该走的路仍然要走，真卡住才跳。
    #     ⚠️ **可回退**（D006）：`True` ⇒ 旧行为（在黑名单就立即判卡）。
    wp_block_triggers_stuck=False,
    #   ★ 同上：**连续跳过兜底触发时，黑名单一并作废**。那条兜底的语义是
    #     「连跳这么多 = 判据/定位系统性坏了」，而黑名单正是**由那些判据产出的**
    #     ——带着它冷却 8s 再继续，等于用坏判据的下游产物继续判（_s48 实测：
    #     18:44:35 触发过一次，之后仍从点 61 连跳到 76 直到迷失）。
    #     ⚠️ **可回退**（D006）：`False` ⇒ 旧行为（保留黑名单）。
    wp_block_chain_reset=True,
    # ★★★★★ 2026-10-16（_s4/_s5 两局实锤）：**同一点「跨事件累计停留」上限**（秒）★★★★★
    #   真机实锤：点 128 磨 **8+ 分钟**到局末 —— `wp_timeout` 的 dwell（`_wp_t0` 起算）
    #   被 Loot/试步/绕障/开图事件**反复重置**（日志 dwell 在 5~9s 循环），
    #   而每秒 1~3px 的微动又让「零位移 5 拍」判据不断清零 ⇒ **两个判据都够不着，
    #   卡点无出口**。绿4 就在点 128 之后的紧邻区段（红4→绿4），这个卡点
    #   = 产出主力（缪斯盒子）的**唯一阻塞点**。
    #   ⇒ 按路点 idx **跨事件累计**停留秒，超限**强制跳过**该点（有界出口）。
    #   ⚠️ 与 `wp_timeout`（单次挂点计时）语义不同：本项**不被事件重置**。
    #   ⚠️ **可回退**（D006）：`wp_dwell_max=0` ⇒ 恒不触发（旧行为）。
    wp_dwell_max=60.0,
    # ★★★★★ 2026-10-19（_s19 实锤·「迷失」整局报废的根因）：**卡门 → F 开门** ★★★★★
    #   现场：点 20~26 一带被「黄色竖线」门挡死（素材实锤：直=未开启、斜=已开启；
    #   **推开一次永久保持开启**），零位移/dwell 两个判据轮番触发、试步全废，
    #   720s 倒计时耗完 → 「迷失」结算，带出价值 0。
    #   ⚠️ 门交互**必须关掉地图**才可交互（用户 21:06 实锤）；且进对局是
    #      「无鼠标模式」，UI tap 全被吞，但**键盘事件不受影响**（用户 21:27
    #      点破 ~ 键同理）⇒ F 用 `ctx.inp.key_tap("f")`，与雕像/跳跃同型。
    #   ⚠️ 同一路点只试一次（`_door_tried` 防死循环）；F 后仍卡 ⇒ 落回
    #      试步/跳点老路。误按风险低：面前是门→开门，是箱子→拾取，是雕像→
    #      交互（T3 本来就要），什么都没有→F 无效一拍。
    #   ⚠️ **可回退**（D006）：`door_f_on=False` ⇒ 旧行为（直接试步/跳点）。
    door_f_on=True,
    #   按 F 后留多少秒给推门动画（角色开门后下一拍重评，门开了自然走过去）。
    door_f_wait=1.2,
    # ★★★★ 2026-10-19 深夜（③主动开门·用户拍板"提前主动开门"）：**门状态扫描**。
    #   全览图读「黄色竖线」：直(轴对齐)=未开启、斜(≈45°)=已开启，判据链见
    #   `core/door_state.py`（面积窗+细长度+主轴角度，实测两样本零虚警）。
    #   本阶段**只扫描+日志**（情报层，不改走位）：日志报「门@坐标Δ(相对玩家偏移)」，
    #   为下一步「路线接近关门 → 先绕去开门」取真机数据。
    #   ⚠️ 全览图随玩家平移（同门跨帧坐标差 ~106px）⇒ 跨帧可比的是相对偏移。
    #   ⚠️ **可回退**（D006）：`door_scan_on=False` ⇒ 完全不扫（零开销）。
    door_scan_on=True,
    #   ★ 2026-10-20 凌晨（_s24 实锤·节流错配）：语义改为**日志节流**——
    #   read_doors ~2ms ⇒ 每拍都扫（缓存必须新鲜喂主动开门），同门集合
    #   超过本秒数才再打日志；门集合变化（新门/开门翻转）立即报。
    door_scan_every=3.0,
    # ★★★★ 2026-10-20 凌晨（③第二步）：**接近关门 → 主动 F**。
    #   _s22/_s23 实锤：点 133~151 门阵两局共 14 次卡门 F，每门多耗 ~10s
    #   卡住判据，两局都 720s 超时迷失在 151/153。门标记地图上远距可见
    #   （_s23：900px 外检出关门）⇒ 扫描缓存关门 Δ（平移不变量），
    #   玩家进入 `door_open_px` 带内直接「关图+F」，不等卡死。
    #   ⚠️ 误触发无害：门推开永久开（用户实锤）；已开门被 open 滤掉。
    #   ⚠️ 防抖：6s 冷却 + 每局 20 次上限；F 失败冷却后再试，卡住分支兜底。
    #   ⚠️ **可回退**（D006）：`door_open_on=False` ⇒ 完全不触发（纯扫描日志）。
    door_open_on=True,
    #   触发带（地图 px，门-玩家距离）：取 60 ≈ arrive_px(55) 同级——
    #   走位进入到达带但被门挡住的时刻，正是 F 的有效距离（_s22 卡门实锤）。
    door_open_px=60.0,
    #   主动开门冷却秒（F 后等推门动画+重开图，6s ≈ 4 拍）。
    door_open_cooldown=6.0,
    #   每局主动开门次数上限（真实门阵 ≈10 扇/圈，20 留双倍裕量）。
    door_open_max_count=20,
    # ★★★★ 2026-10-20 傍晚（T3 用户知识·_s32「4 按全废」破案）：**气泡门控 + 朝向走位**。
    #   用户明确：F 开门要「**面朝门的方向**，能交互时会出现一个**开门提示气泡**」。
    #   _s32 实锤完全吻合：4 次主动开门 dist 49~53px（与 _s25 有效案例 48px 几乎
    #   相同）却 0 开 —— 当时玩家朝北走位、门在正东（Δ(48..52,0)），裸按 F 时
    #   **背对门** ⇒ 没有气泡 ⇒ F 无效一拍。
    #   ⇒ 主动开门改为：关图 → 等 HUD 稳定 → 读 `DoorPromptReader`（固定屏位
    #     手形/门形三模板，hud.py 现成资产）→ **气泡在且可按（gate/indoor_shut）
    #     才按 F**；无气泡就**朝门 Δ 方向走一小步**（`walker.plan(dx,dy)` 选键，
    #     把角色转向门）再读，有界重试；
    #   ⚠️ `indoor_opened`（已开门字形）**绝不按**（会把门关回去，2026-09-28 实锤）。
    #   ⚠️ 到步数上限仍无气泡 ⇒ 诚实放弃本轮（冷却挡重试风暴），**绝不裸按 F**
    #     （那是 _s32 已证伪的行为）。
    #   ⚠️ **可回退**（D006）：`door_bubble_gate=False` ⇒ 恢复裸按 F 旧行为。
    door_bubble_gate=True,
    #   关图后先等 HUD 稳定的秒数（门F稳定帧同款教训：0.35s 仍 hud_present=False）。
    door_bubble_settle_sec=0.6,
    #   「无气泡 → 朝门走一小步再读」的最大步数（有界；6 步 ≈ 2~3s）。
    door_bubble_tries=6,
    #   每步朝门走位的时长（目的只是**把角色转向门**，不求走到位——距离已在带内）。
    door_face_step_sec=0.35,
    #   ★ 2026-10-20 深夜（门卡点取证·frame_00110/118 离线重放实锤）：六步循环
    #     的读取前提 hud_present 在关图动画/地图层残留期间恒 False（hud_ref 掉到
    #     27~34，局内 185+）⇒ s36 两次 giveup **一次气泡都没读过**。hud 未就绪的
    #     步不盲走，等此秒数重抓（每步另加取证日志 hud/ref/气泡）。
    #     ⚠️ **可回退**（D006）：`door_bubble_hud_wait_sec=0` ⇒ 旧行为（照走步、无日志）。
    door_bubble_hud_wait_sec=0.35,
    #   ★ 2026-10-21 凌晨（_s37 取证日志上线即破案）：等待步**不消耗读数预算**——
    #     点 43 的六步里 5 步耗在关图动画上（hud_ref 116→90→114 渐变）只剩 1 次真读。
    #     本键 = 等待步独立上限（×hud_wait ≈ 3.5s），防关图动画异常时死等。
    #     ⚠️ **可回退**（D006）：`door_bubble_wait_tries=0` ⇒ 等待即放弃（近似旧行为）。
    door_bubble_wait_tries=10,
    #   ★★★★ 2026-10-21 凌晨（Bug D 根因闭环，_s38/s39/s41 三局同型）：标定 view 闸
    #     的钉位复核——p0 读图若 view 报 fullview 但盘心钉死 myloc 特征位 (1086,539)
    #     ±8px ⇒ 判 myloc 假阳，先切全览再探针。堵住"脱困关图后重标轮在 myloc 软
    #     跟随坐标系探针 ⇒ 镜像垃圾向量（W≈(-32,20) 三胞胎）⇒ 走位系统性反向"的洞。
    #     ⚠️ **可回退**（D006）：`calib_pin_check=False` ⇒ 信裸 view()（旧行为）。
    calib_pin_check=True,
    #   ★★★★ 2026-10-21（方案③，用户拍板）：**标定后闭环验证**——resolve 通过后
    #     按 w 一拍读实际位移，与 vec_w 夹角 >60° ⇒ 语义颠倒（_s38 形态）⇒ 作废重标；
    #     位移 <6px（验证点被挡/读数无效）也重标。上限走 calib_retry_max。
    #     ⚠️ **可回退**（D006）：`calib_verify=False` ⇒ 直接收向量（旧行为）。
    calib_verify=True,
    #   ★★★★★ 2026-10-22 夜班（真机 4 局 4/4 实锤·**标定被"没开成图"误判失败**）：
    #     现场（`_n1`/`_n4`/`_n5`/`_n6` **四局完全同型**）：
    #       `执行: 导航：开地图(g)` → 1~2s 后 `室内标定未通过（连续读不到玩家）`
    #       → 紧跟 `[Nav] 开图后 0.8s 内没等到地图闸 → 本拍作废`
    #     ⇒ 那一拍读到的是**关图状态的画面**（地图还没开出来），却被计进
    #       `max_miss_calib`；`max_miss=4` 很快触顶 ⇒ 判标定失败
    #       ⇒ `_calib_blocked=True` ⇒ **整局室内路线永久停摆**（HANDOFF ⑮）。
    #     代价量化：4 局都在开局 2.5~4 分钟失败，之后 8~10 分钟**路点读数为 0**，
    #       最大点号卡在 32~34（本班 6 局全部止步于此）。
    #     ⇒ True = 读图 `found=False`（地图层不在）时**不计 miss、不判失败**，
    #       等下一拍 —— 语义上"还没开始读" ≠ "读到了但没有盘心"。
    #     ⚠️ **可回退**（D006）：False ⇒ 旧行为（把"没开成图"算成"读不到玩家"）。
    calib_miss_skip_map_closed=True,
    # ★★★★ 2026-10-20 下午（_s31 实锤·策略反转）：切视图**默认先 ~ 呼鼠标**。
    #   无鼠标模式下「点全览」裸 tap 恒被吞（结算页/全览按钮/每局切图 4 处实锤）
    #   ⇒ 视图永远停在缩小态 ⇒ 门标记（20px²）/雕像识别/走位坐标全废——
    #   _s31 frame_00097：玩家就站在雕像旁（左下露出暖色世界画面），
    #   但地图缩到最小、一切判据失效。
    #   ~ 是 toggle：鼠标已呼出时按 ~ 会收起 ⇒ tap 失败 ⇒ 下拍再 ~ 呼出，
    #   最坏两拍收敛，好过「从不 ~」的永不收敛。
    #   ⚠️ **可回退**（D006）：`view_switch_tilde=False` ⇒ 恢复裸 tap 旧行为。
    view_switch_tilde=True,
    # ★★★★ 2026-10-20 晚班（_s33 双 bug·视图假阳复核）：view() 面积带判的是
    #   「缩放」不是「视图模式」（hud.MAP_PLAYER_BANDS 2026-10-02 记账）——
    #   myloc 继承全览缩小倍率时 view() **假阳报 fullview** ⇒ myloc 读数喂全览
    #   路点（_s33：玩家读数钉 (1086,539/540)、门扫描 7 次判读 Δ 全错且全在
    #   x≤185 的左缘 3D 误报、盲 F 7 次 0 开）。单帧 UI 锚已证伪（两视图 UI 外壳
    #   同布局）⇒ 用「钉死 vs 游走」跨帧语义复核（hud.ViewPinGate + VIEW_PIN）：
    #   myloc 盘心钉死 (1086,539)±8px / 小盘拍间位移 ≤10px 连续 ≥3 拍 ⇒ 判 myloc，
    #   触发既有切全览路径 + 门扫描 gate 拒绝（垃圾坐标不如没坐标）。
    #   误伤面：真 fullview 静止在钉位投影点 ⇒ 幂等重切一次图，无实质代价。
    #   ⚠️ **可回退**（D006）：`view_pin_gate=False` ⇒ 不复核（假阳旧行为）。
    view_pin_gate=True,
    #   钉死特征位与半径（205 帧实证 myloc 盘心恒 (1086,540)；10-02 B 态 87px @(1086,539)）。
    view_pin_xy=(1086, 539),
    view_pin_radius_px=8.0,
    #   层2 静止窗阈值：拍间位移 ≤ 此值算"没动"（_s33 myloc 平滑漂移帧 4~9px）。
    view_pin_drift_px=10.0,
    #   ★ 2026-10-20 晚（_s34 实锤补丁）：层2 钉位带——段内每个盘心必须在钉位
    #     邻域 band_px 内。全览缩放下角色 1 拍位移仅 1~5px（≤drift）但盘心距
    #     钉位 100~200px ⇒ 没有此带，真 fullview 跑图会被层2 误判成 myloc
    #     （_s34 21:32:55 假警告 → 乱重切把视图 toggle 乱）。
    #     ⚠️ **可回退**（D006）：调大即近似关闭此约束。
    view_pin_band_px=24.0,
    #   ★★★★★ 2026-10-22 夜班（**只记账不改行为**的观察计数器）：
    #     `⑰/⑱` 量化出「视图假阳污染无处不在」，但**从来没有过一句直接计数**：
    #     到底每局有多少拍是「盘心落在钉位、却仍被当合法坐标用于走位」？
    #     没有这个数，既无法评估「视图假阳修法」值多少精力，也无法验证修完后
    #     是否真的降下来。
    #     ⇒ True = 每拍检查盘心是否落钉位 ±radius 并计数（**纯诊断，零行为变化**：
    #       不改判定、不 return、不动 view），每 20 次记一行日志、
    #       计数留在 `IndoorRoute._pin_observe_n`。
    #     ⚠️ **可回退**（D006）：False ⇒ 连计数都不做。
    view_pin_observe=True,
    #   ★★★★★ 2026-11-23（_s46/_s48 盲区修复）：切图/开图后的首拍常没有位移指令，
    #     旧 ViewPinGate 因 moving=False 不表态，钉死位会被当合法 fullview 坐标。
    #     新增第三层「静帧确认」：盘心连续 N 帧仍在 myloc 特征钉 ±radius 内才纠正
    #     为 myloc；前两帧仍是歧义态，不做单帧硬拒绝。离开钉位/丢盘心即重新计数。
    #     ⚠️ 可回退（D006）：0 ⇒ 关闭静帧确认，恢复旧行为。
    view_pin_static_min_run=3,
    # ★★ 2026-10-20 晚（_s34 复盘·冷却假说）：全览按钮疑似有 ~2s 点击冷却——
    #   生效案例（21:32:02/21:32:54）前都有 ≥2s 无点击窗口；密集重试
    #   （v1 矩阵阵步间 1~1.5s、_s33 十九连败每 1~1.5s）全被吞。切全览重试
    #   距上次点击不足此秒数先补等再点。
    #   ⚠️ **可回退**（D006）：`view_switch_gap=0` ⇒ 恢复密集重试旧行为。
    view_switch_gap=2.5,
    # ★★ 2026-10-20 晚（Bug A 真机取证轮 v1+v2·**已回 False**）：
    #   v1（_s34）8 步全零；v2（_s35）冷却假说**证伪**（距上次 tap 41.2s 的干净
    #   单击仍 btn=0.00，而同轮生产路径 2/2 生效）⇒ 矩阵环境与生产环境的生效
    #   条件差异未定谳，矩阵不再跑。生产侧修复以 view_switch_gap 保留。
    #   ⚠️ D006：默认关；真机复验时可临时开（帧落 logs/_s35_diag/）。
    viewbtn_diag_on=False,
    # ★★★★ 2026-10-16 深夜（绿4 可达性实验）：**起步点覆盖**（1-based 点号；0=关闭）。
    #   _s12 实验结论：start_at=135 首局即推进 135→147（落点距点 135 仅 60px）
    #   —— 实验成功且**顺带破案**：auto_start_nearest 原来用 mask 坐标对全览
    #   路点算距离（坐标系错配）→ 8 局被错拨到点 84。已修正为全览口径。
    # ★★★★ 2026-10-19（叠图定案）：绿4 = 点 31~51（雕像房，21 点全在 bbox 内）。
    #   _s14 实验（start_at=35）：落点距 35 实际 542px（非直线估的 380），路上有
    #   **未探开区** ⇒ 全览读不到玩家标记（疑似全览分页「1|2」页签：角色所在页
    #   未显示）⇒ IndoorRoute 4 拍放弃 → 与 Nav 零靶冷却打架死循环开关图。
    #   ⇒ start_at 回 0 走正常路径（接 133 自然北上）；直达雕像房需先解决
    #     「跨未探开区走位 + 全览分页」两个前提，另立实验。
    #   ⚠️ 需要直达某区段时开（0=关闭走 auto_start_nearest，D006）。
    #   ★★ 2026-10-20 下午（T3 直达实验·重试）：start_at=31（雕像房起点）。
    #     _s14 撞的墙（跨未探开区全览读不到玩家 → 4拍放弃死循环）在之后已修了
    #     5 层：强切全览（_miss_view_fix）、~ 呼鼠标升级、自愈复位、门F稳定帧
    #     识别挂起。⇒ 重试直达雕像房验证 T3（绿4 识别 + 流程 01+04）。
    #     ⚠️ 实验值：失败（4拍放弃仍死循环/进不了雕像交互）就回 0。
    #   ★★ 2026-10-20 傍晚（T3 用户知识落图·配准定案）：用户标注图（倒的蓝色凹=
    #     隐藏房间范围、蓝圆=雕像范围、「要进入房间就是往雕像北部走」）经
    #     .tmp_t3_measure3.py 双补丁互证配准（score 0.983/0.994，平移差 0.3px）
    #     进 v2 路点坐标系：**雕像圆心 v2=(1132.5,317.2) 半径≈13**；隐藏房范围
    #     **(1086,236)-(1180,333)**；入口在**南侧 x≈1119-1146**（y≈333 一线）。
    #     路点 35/36/42 本就贴到雕像（距 8~33px）⇒ **31~51 段的 NE 爬升就是
    #     「往雕像北部走」本尊** —— _s32 进不了房的真因不是路点错，是**入口
    #     门没开**（裸 F 背对门无气泡）⇒ 由 door_bubble_gate 修复，路点不动。
    start_at=31,
    # ★★★ 2026-10-02（下午班，**离线复核得出**）：**路线口径 = 全览视图**
    #   依据：153 点抠自 `路线指引V2.png`，该帧经 `hud.MapReader.view()` 判为
    #     **fullview**（本班探针 `logs/_night_probe_player_const.txt`：fullview 21 张
    #     散布 523×532px；myloc 仅 1 张、恒 (1086,540)）。
    #   ⚠️ 而真机 route5/route6 的室内逐拍读数**大量钉在 (1086,539)/(1086,540)**
    #     —— 与那个 myloc 样本中心**逐像素相同** ⇒ 怀疑那几局**口径混用**，
    #     这才是"走位方向反了"的真候选（而不是"室外标定向量拿到室内"）。
    #   本项只驱动**告警与日志**，**不改走位行为**（原因见 `core/indoor_route.py`
    #     `__init__` 的注释：未知视图下的正确处置尚未证实，贸然停摆比现状更差）。
    #   `expect_view=None` ⇒ 关掉告警（D006 回退口，行为一字不变）。
    expect_view="fullview",
    # ★★★★ 2026-10-02 C 班（真机抓帧 `logs/calib_20261002` 实锤）：**视图不一致时自动切全览**
    #   本班用户配合抓了 205 张室内地图帧，把"B 班只告警不纠正"升级成"纠正"：
    #     · 205 帧 **100% 是 myloc**（一次都没切过全览）；
    #     · 玩家标记**钉死** (1086,540)（115 帧就这一个值，角色明明在走）⇒
    #       「我的位置」= **相机跟随滚动视图**，屏幕坐标 ≠ 全览绝对坐标
    #       （对照：全览帧玩家坐标 1071,761 / 1204,849 / 1225,533 各不相同）；
    #     · 且 myloc 帧的地图内容**会滚动**（相位相关 −183.6px，resp 0.564），
    #       全览帧**不滚**（部分揭示 vs 完整全览的平移恒 (0,0)，resp 0.17~0.22）。
    #   ⇒ 结论：路点（全览口径）喂给 myloc 读数 = **跨坐标系**，走位必然乱。
    #     **修法 = 开图后点「全览」按钮**（`MAP_UI["fullview"]`，
    #     该坐标项目早已标定，只是从没人把它接进室内路线）。
    #     ⚠️ 2026-10-02 真机双向实测：落点必须是**图标** (1656,975)，文字中心点不动。
    #   行为：进路线首拍发现 view≠fullview ⇒ 告警一次 + 点「全览」→ 本拍作废
    #     （return True 占用）→ 下拍重读；**有界** `view_switch_max_try` 次，
    #     用尽仍不是全览 ⇒ 诚实记日志、沿用当前读数走（绝不死循环点按钮）。
    #   ⚠️ **可回退**（D006）：`view_switch=False` ⇒ 逐字节回到"只告警不点击"。
    view_switch=True,
    view_switch_max_try=3,     # 切视图最多点几次（有界，防把按钮点成死循环）
    view_switch_wait=0.6,      # 点完等画面重绘（秒；与 nav.py 的 view_wait 同量级）
    # ★★★★ 2026-10-21（用户拍板）：**遇怪直接打**（怪不会自己走，规避死等无意义
    #   ——_s48 点 76 停滞自救首触发即此教训）。打怪自动化提取自 assist.py（项目
    #   最初完成的打怪自动化）→ `core/fight.py`：切武器（槽 1）→ 视场锥闭环对准
    #   → 技能 R 贴近闸 → 出刀，一回合阻塞 ~2-6s，下一拍重评 threats。
    #   保底道具：被遗忘的信仰（武器，槽 1）+ 谎言之眼（夜视仪，Alt 独立键）。
    #   ⚠️ 开关在 `FIGHT["on"]`（见下节）；这里只留语义锚点，避免两处重复定义。
    #   ⚠️ **可回退**（D006）：`FIGHT["on"]=False` ⇒ 回到规避+停滞兜底旧行为。
    # ★★★★ 2026-10-02 P0-2 真机复跑（`logs/_p0_live1.stdout.log` 22:33:53 / 22:35:47）实锤：
    #   **「路点计数器到 153」≠「真的走完一圈」** —— 存在一条"站着吞点"路径，
    #   与真因 C（判据冻结）**同型**：卡死保护被到达事件不断清零。
    #
    #   证据（量化脚本 `tools/diag_route_lap_quality.py`，可复现）：
    #     · 60 次 `✔ 点到` 里，按"两次推进之间的玩家位移"分档 —— **0 次**真实移动过；
    #     · 玩家坐标只覆盖 **7 个 20px 网格**（x 跨度 28px、y 跨度 70px）；
    #     · 最长"坐标冻结" **6.9s** 而 `零位移` 计数恒 1（被每拍清零）；
    #     · `点 21 → 64` 一次跳 43 个点。
    #   机制（两条叠加，任一单独都不致命）：
    #     ① 153 点**相邻间距中位 21.2px、100% < `arrive_px`(55)**
    #        ⇒ "到点"判定半径大于点距 ⇒ 到达事件**极廉价**；
    #     ② 吸附/不可达分支把目标挪到**玩家附近**（实拍"点 64 不可走 → 吸附"
    #        后 `余 29px`）⇒ 从此每拍 `dist ≤ arrive_px` ⇒ 每拍吞 4 个点（`lookahead=1`
    #        时也吞 1 个）⇒ 7 秒吞掉 43 个点，而角色一步没走。
    #     ⇒ 叠加后：`✔ 点到` → `_no_move=0` / `_wp_t0=now` ⇒ **卡死计数永远涨不上去**
    #        ⇒ 下一拍又"到点" ⇒ 与真因 C 一模一样：**判据被自己重置**。
    #   修法（**推进确认**，与 `EnterGate` 的"先确认再交还"同一思路）：
    #     到达一个路点必须满足：**自上次确认推进以来，坐标真的移动过**
    #     （位移 ≥ `arrive_px × advance_confirm_min_ratio`）。
    #     · 不满足 ⇒ 判为"站着吞点"：**不推进**（什么都不重置）。此时既有判据会自动兜住 ——
    #       `_wp_t0` 不动 ⇒ `dwell` 按墙钟继续走 ⇒ `wp_timeout` 会到；
    #       `_no_move` 交给卡死段（只在 `冻结 ≥ redraw_sec` 时累加）⇒ `max_stuck` 会到。
    #     · 保留 `arrive_px` 不动（改它会影响真实走位的收敛判定）。
    #   ⚠️ 刻意**不**给"停留够久就放行"的口子：那是卡死时的泄漏口（每 1.5s 放行一次
    #      ⇒ 153 点 ≈4 分钟照样被"站着吞完"），而真走不到的点本来就由
    #      `max_stuck`/`wp_timeout` 跳过（有界 + 有日志）。少一条放行 = 少一条泄漏。
    #   ⚠️ **可回退**（D006）：`advance_confirm=False` ⇒ 旧行为（只要 dist ≤ arrive_px 就推进）。
    advance_confirm=True,
    advance_confirm_min_ratio=0.5,   # 位移 ≥ `arrive_px`×它 才算"真的动过"（默认 27.5px）
    #   为什么 0.5：路点相邻间距中位 21.2px（必须明显大于它，否则正常走路被判"没动"；
    #   正常一步 ≈39px）而 `arrive_px`=55（必须明显小于它，否则"到达带内绕小圈"也算数）。
    # ★★★★ 2026-10-02 P0-2 第二条（**独立防护**）：**连续跳过必须有界**。
    #   为什么"推进确认"不够：推进 idx 还有**第二条路** ——
    #     `不可达（死胡同/全被挡）→ 跳过`（真机 22:35:42~47 连跳 19 个点：
    #     点 45→63 全部"不可达"）。那条路径**不经过"到达"判据**，
    #     所以推进确认管不住它；而它同样能把 153 点"刷完"（制造又一圈假象）。
    #   修法：**连续**跳过（含卡住跳过）累计到 `max_skip_streak` ⇒ 认定"地图判据/定位
    #     出了系统性问题" ⇒ 停止接管、交还控制权给上层（`_skip_cooldown_sec` 冷却后
    #     再从**当前点**继续，不重置进展）。真实推进过的点会把计数清零。
    #   ⚠️ `max_skip_streak=0` ⇒ 关掉（旧行为，D006 可回退）。
    max_skip_streak=12,
    skip_cooldown_sec=8.0,   # 连续跳过超限后冷却多久再接管（秒）——留给上层重新定位
)

# ---------- 打怪自动化参数（`core/fight.py`，与 tools/assist.py 同源常量）----------
# ★ 2026-10-21（用户拍板）：**遇怪直接打**——打怪自动化提取自
#   `tools/assist.py::AssistedRunner`（项目最初完成的打怪自动化，F4 独立工具未接
#   状态机）→ `core/fight.py`。常量与 assist.py **字面一致**（改要两边），标定数据
#   见其注释。开关 = `FIGHT["on"]`（`Explore.enter` 读它）。
FIGHT = dict(
    on=True,               # 2026-11-25 用户要求：怪物会追着打，P4 遇怪必须迎战；--fight off 可回退
    attack_pt=(960, 500),  # 出刀落点（assist.ATTACK_PT 同款：屏幕中央避 UI）
    aim_tol_deg=12.0,      # 对准容差（assist.AIM_TOL_DEG）
    aim_max_steps=4,       # 闭环最多段数（assist.AIM_MAX_STEPS）
    skill_r=60.0,          # 技能 R 贴近闸（assist 实测"开太早=对空气放格挡"）
    skill_cd=12.0,         # 技能冷却（真机标定不足，先保守）
    attack_r_px=60.0,      # 2026-11-25 run7：雷达半径 74/75/89 出刀全空，25/23/16 才中
                           # → 半径 > 此值只瞄准/等待怪物贴近，不出刀。回退=改回 120
    p4_trigger_px=120.0,   # 雷达威胁距圆盘 ≤ 此值，P4 暂停走路迎战
    p4_cooldown_sec=1.0,   # 两次打怪回合之间的最小间隔（b29：3.0→1.0，出刀回合本已阻塞 2~6s）
    p4_force_attack=True,   # 瞄准信号失败但怪已贴近 → 朝屏幕中央强制出刀（先保命，再重试）
    p4_interrupt_map=True,  # 全览开着时检测到近身威胁 → 先关图再迎战（False 回退为不打断导航）
    # ★ 2026-11-30 agent-6（改动B · D006 可回退）：大地图贴身红标保命出刀。
    #   现象：开图检出贴身红标 dist=6.7px，关图后小雷达不报 → _end_fight_pending 误清
    #   + 写 8s 抑制 → 从未出刀，怪贴身持续掉血。根因：map_red 与小雷达是两套独立源。
    #   True=小雷达空但 map_red 贴身(dist≤阈)时不误清，构造兜底威胁直接强出刀；
    #   False=完全恢复旧行为（pending 分支只重读小雷达、丢弃 map-red 命中）。
    p4_force_on_map_red=True,
    p4_map_red_close_px=22.0,  # 贴身阈（与 _detect_map_threat 既有 best_dist>22 抑制阈一致）
    # ★ 2026-12-01 lead（210342 问题③ · D006）：关图后小雷达无威胁时大地图贴身红标兜底
    #   强出刀是否须小雷达二次复证。★ 2026-12-03 164903 实锤后**默认翻为 False**：
    #   `_detect_map_threat` 已有 require_map_open + require_player + min_dist_px=4.0 三道
    #   硬闸封死 210342 的 dist=0.0 3D 假阳；再强制复证反而让 164903 雕像房「红标被金色
    #   玩家圆盘盖住半边 → 小雷达返 None」的贴身怪（dist=15.8/7.1）一刀不出、原地重开图
    #   被秒杀。D006 回退：置 True 恢复「必须小雷达二次复证」。
    p4_force_on_map_red_require_radar=False,
    # ★ 2026-11-30 lead（bug③ · D006 可回退）：怪徘徊不冲脸时主动接近，不再无限罚站。
    #   现象（155010 真机）：怪稳定 r≈74~79>attack_r(60) 在出刀半径外徘徊，fight_threat
    #   wait 分支直接 return 不动，FSM 又无 pending 超时 → 干等 1.5 分钟不掉血也不出刀。
    #   True=等待超过 approach_idle_sec 后朝怪方位主动前移有界步数（怪逃跑/超步数/超时则停）；
    #   False=完全恢复旧行为（r>attack_r 只等不接近）。fight_giveup_sec 为迎战锁总超时，
    #   超限交还导航（_end_fight_pending），避免怪永远徘徊导致整局卡死。
    approach_when_idle_enabled=True,
    approach_idle_sec=6.0,     # 干等多少秒后开始主动接近
    approach_step_sec=0.4,     # 每次接近前移时长
    approach_max_steps=10,     # 接近步数上限（有界，防追出地图）
    approach_max_r=160.0,      # 怪半径超过此值视为太远/逃跑，不接近
    fight_giveup_sec=25.0,     # 迎战锁总超时 → 交还导航（0=关闭超时回退旧行为）
    # ★ 2026-12-03 164903（门后/隔墙怪防无限空挥 · D006 可回退）：
    #   连续 N 刀 hit 雷达半径均 >= fight_blocked_min_r 且极差 <= fight_blocked_r_span
    #   ⇒ 判隔门/隔墙空挥提前退出（0=关闭）；迎战因超时/空挥放弃后抑制重进打怪
    #   fight_giveup_suppress_sec 秒（0=旧行为零冷却），但怪真贴脸 <= emergency_r 仍立刻反击。
    fight_blocked_giveup_hits=4,
    fight_blocked_min_r=38.0,
    fight_blocked_r_span=8.0,
    fight_giveup_suppress_sec=12.0,
    fight_giveup_emergency_r_px=28.0,
    # ★ 2026-12-03 175228（PC 原地左键出刀防视角上抬 · D006 可回退）：
    #   3D 锁鼠态下旧 `inp.tap(*attack_pt)` 会把光标从当前锁定位置绝对移到
    #   attack_pt(960,500)，相对屏幕中心 y=540 每次抬视角 40px。True=改用
    #   PcInput.left_click() 原地左键（不移动光标）；False=回退旧 inp.tap 行为
    #   （MuMu/后台 PostMessage 无 left_click 时亦自动回退 tap）。
    pc_inplace_attack_click=True,
    # ★ 2026-12-03 175228（大地图贴身红标盲挥封顶 · D006 可回退）：
    #   关图后小雷达无怪、仅大地图贴身红标兜底强出刀时，每轮迎战最多盲挥次数，
    #   防怪已死/是道具红标时无限空挥到 fight_giveup_sec=25s 超时。0=不封顶（旧行为）。
    map_red_blind_max_hits=2,
    # ★ 2026-12-06 b29 P0-1（小雷达 PC 降亮补检 · D006 可回退）：
    #   真机 223318 局：PC 端怪物红标被场景光压暗（S≥80/V≥200 主判据 0 px），
    #   但金盘尚在（V≥115/S≥95 有 242px 红块）⇒ 主判据空时用低亮段补一次。
    #   True = 主判据空且本帧有**新鲜金盘**时跑降亮补检；False = 逐字节旧行为（直接 None）。
    radar_threat_pc_fallback_enabled=True,
    radar_threat_pc_val_min=115,   # 降亮补检最低明度（主判据 200；实测 223318 红标 V≈120~180）
    radar_threat_pc_sat_min=95,    # 降亮补检最低饱和度（主判据 80；降亮后需更严防灰场景误报）
    # ★ 2026-12-06 b29 P0-2（视场锥不可信 → 角扇区兜底 · D006 可回退）：
    #   暗场/贴脸时 `cone_angle` 圆均值集中度 R<0.60 → 旧逻辑判 unreliable 不出刀；
    #   True = 主视场锥不可信时再试一次「角扇区亮区中位差」兜底朝向；False = 旧行为。
    fight_cone_sector_fallback_enabled=True,
    # ★ 2026-12-06 b29 P0-2（map_red 出刀前按大地图方位转向 · D006 可回退）：
    #   旧 map_red 兜底只认 bearing=None 盲挥；b29 让 `_detect_map_threat` 带方位角，
    #   出刀前按 bearing 与视场锥差转向（≤pc_aim_max_step_deg/步，最多 2 步）；
    #   无锥可读且非首刀（blind_hit_idx≥1）时每刀右转 90° 扫射。False = 旧盲挥行为。
    map_red_turn_before_attack_enabled=True,
    # PC 单步最大转向（度）；b29 由 45° 放宽到 90°（瞄准回合最多 4 段仍 ≤360°）。
    pc_aim_max_step_deg=90.0,
    # ★ 2026-12-06 b28 P0-1（击杀后清过期大地图贴身红标 · D006 可回退）：
    #   关图迎战后小雷达真实命中过（_fight_radar_hits>0），下一拍小雷达已空时，
    #   清除关图前记录的大地图红标，避免 b13 滞回保护继续拒绝解除、对空地盲挥
    #   6 刀直到 fight_giveup_sec=25s。False=恢复旧 b13 行为（红标永不清）。
    map_red_clear_after_radar_hit_enabled=True,
    # ★ 2026-12-05 idv_b13_stability（D006 可回退）：猜测武器槽不采纳。
    #   真机 174437：道具槽只有一个高分 unknown（4:0.44）就被兜底当武器，接战按 4
    #   （空槽）丢刀。False = 无真实武器模板证据不写 ctx.weapon_slot、接战不切槽；
    #   True = 旧行为（猜测槽照按，逐字节回退）。
    weapon_guess_switch_enabled=False,
    # ★ 2026-12-03（201113 打怪前开门 · D006 可回退）：遇怪且同时识别到未开启室内门
    #   `indoor_shut` 时先按 F 开门再迎战（严禁碰 `indoor_opened`）；False 回退旧行为。
    open_shut_door_before_fight_enabled=True,
    #   打怪前开门的最小冷却秒数（防连按 F）。
    fight_open_door_cd_sec=4.0,
    #   按 F 推开门后的短暂等待秒数（留给室内门基础推开动画）。
    fight_open_door_settle_sec=0.45,
    # ★ 2026-12-16 b39（D006 可回退）：打怪放弃贴脸硬抑制 + 大地图红标零命中抑制
    fight_giveup_block_close_enabled=True,     # 连续放弃或同半径空挥放弃后，血量未降前禁止贴脸/大地图红标击穿抑制
    fight_giveup_close_suppress_sec=18.0,     # 上述硬抑制持续秒数（<=0 关闭）
    map_threat_nohit_suppress_enabled=True,   # 因大地图红标触发战斗但全程零雷达+零红标命中 → 对该红标坐标冷却抑制
    map_threat_nohit_cd_sec=15.0,             # 零命中大地图红标抑制冷却秒数（<=0 关闭）
)

# ---------- 降险参数 ----------
# 依据「小橘」调查结论：它活得久的一大原因是**产出极低**（只刷骰子，不直接变现）。
# 加页手记产出墨迹（可换外观/时装→可变现）→ 收益密度越高越像打金工作室 → 上限压低。
# ★ 2026-10-03 15:2x：**用户拍板放宽 12 → 24 局/天**（原话：「为了测试更多样本，
#   我放宽限制，配额放宽到24局/天」）。回退 = 改回 12（D006）。
#   ⚠️ 注意 `SESSION_REST_MIN=95`（连续 95 分钟强制休息）**未动** —— 用户只放开了局数。
DAILY_ROUND_LIMIT = 30              # 每日硬上限（2026-10-03 用户二次拍板 24→30，为今晚真机验证留样本）
SESSION_REST_MIN = 95               # 连续运行多少分钟强制休息
MISTAKE_RATE_BASE = 0.03            # 基础失误率（QTE 故意失手等）
FATIGUE_HALF_LIFE_MIN = 55          # 疲劳半衰期
MAX_SPEED_SLOWDOWN = 1.6            # 疲劳后最多变慢到 1.6 倍
POINT_JITTER_PX = 3                 # 点按落点抖动（>8px 会点歪 UI）
ROUTE_ROTATE_ROUNDS = 3             # 每 N 局换一次路线

# ---------- 新手感（关键：降低"行为自相似性"）----------
# 小橘的启示：它抓不到，不是因为随机化，而是因为**没有可拟合的算法结构**。
# 我们要完成任务，无法照抄"撞墙"，但可以在"做得好"里注入"新手的不完美"。
# 目标：让行为分布看起来像"一个操作一般的人"，而不是"一个永远最优的程序"。
NOVICE = dict(
    enabled=True,
    # 跟线时偶尔偏离/走过头（概率, 偏离幅度 px, 持续帧数）
    line_overshoot_prob=0.06,       # 每 ~1.7 秒有一次"修正不及时"
    line_overshoot_px=(25, 70),
    line_pause_prob=0.03,           # 偶尔停下来"看方向"
    line_pause_sec=(0.25, 0.9),
    # 视野扫描：真人会左右看，不会一直死盯正前方
    look_around_prob=0.05,
    look_around_px=(40, 140),
    # 拾取/交互的"手滑"
    misclick_prob=0.02,             # 点偏，需要补一次
    # 反应延迟与刺激强度的相关性（越危险越快）——均匀分布本身是机器特征
    reactive_scale=(0.5, 1.4),
)

# ---------- 视觉阈值 ----------
# ✅ 指引线判据（2026-09-27 实测，用 F9 无损 PNG 标定）
#    有**两条**线，都是「智者技能」产生的，对应不同箱子：
#      gold（大宝箱）：H∈[12,32]  & S≥110  & V≥170     实测色相 ≈17
#      blue（小木箱）：H∈[80,135] & S∈[60,110] & V≥150 实测色相 ≈94~95（淡青，不是高饱和）
#    统一几何：细度 = 面积/最长边 ≤ 20（角色人形 ~50+）｜最长边 ≥80
#    ⚠️ 金色线包围盒是**横宽**的（如 147x69）→ 不能用"纵向为主"筛，必须用细度。
#    ⚠️ 线会贴屏幕**最底部**（实测 y 983–1046）→ ROI 下界必须放到 0.97。
#    ⚠️ 右侧有一条**位置固定的 UI**（`(1763,180,18,80)`，占 route_0928 blue 检出 89.7%）
#       → ROI 右界收到 0.88w（cx 空档 0.85–0.90，真线最高边缘 0.797w）。见 vision.GUIDE_ROI_X。
#    ⚠️ 早期"S≤100 & V≥210"判据已**废弃**：run3 全帧命中 54.3%（角色白帽白衣撞判据，
#       且蓝线 V 只有 157~212 被门槛挡在门外）。保留教训，勿复用。
#    实现见 core/vision.py::trace_guide_line(kind="gold"|"blue")
GUIDE_LINE = dict(
    gold=dict(hue=(12, 32), sat_min=110, val_min=170),
    blue=dict(hue=(80, 135), sat_min=60, sat_max=110, val_min=150),
    roi_y=(0.05, 0.97), roi_x=(0.03, 0.88), open_k=13, max_thick=20.0, min_long=80,
)
GUIDE_SERVO = dict(dead_zone=0.03, gain=1.0, pid=(0.9, 0.12, 0.22))
# 指引线信号的**计数式去抖**（见 core/vision.py::Debounce 的完整依据）。
# ⚠️ 窗口的单位是**帧** ⇒ 必须钉住主循环频率：`LOOP_TICK=0.04` 只是下限，
#    实测 in-match 每 tick ≈ 44–45ms（`tools/probe_tick_rate.py`，`guides` 检测占大头）
#    ⇒ **≈22.5Hz，1 帧 ≈ 44ms**。以后若大幅改了每 tick 的感知成本，帧数要按秒重算。
#   · on_k=2  → 滤掉"单帧闪现"（2026-09-27 那段 300 帧样本里 19/33 个"有线段"只有 1 帧）。
#   · off_k=40 → 闪断时"还在跟"的宽限期 ≈ **1.8s**。2026-09-27 的旧值 5（≈0.2s）
#                 在真机上**仍横跳** → 走路一顿一顿，故重标。
#
#   ★ 2026-09-28 重标的实测依据（`tools/probe_guide_gaps.py` 扫整局录制帧
#     `shots/route_0928`，2094 帧 ×≈0.5s，有线 57%）：
#       「无线」间隙 = 34 个 ≤0.75s ｜ 3 个 ≤1.0s ｜ 7 个 1.0–1.5s ｜ 7 个 1.5–3.0s
#                     ｜ 2 个 3.0–5.0s ｜ 3 个 5–10s ｜ 12 个 >10s（真消失，最长 76.5s）
#     ⇒ 累计：≤1.0s 占 54% ｜≤1.5s 占 64% ｜≤3.0s 占 74% ｜>10s 占 17%。
#     ⇒ **分布连续、没有干净空档**（最浅的谷在 3–5s 档，只有 2 个样本撑着）
#       → 宽度是**取舍**，已上报用户拍板：取 40 帧（≈1.8s），跨掉 ≤1.5s 那档，
#         又把闭眼直走的距离压在 ≈1m（步速 ~0.6m/s）。
#     ⚠️ 代价：闪断期间 `FollowLine` 走"保持按键"分支 → 沿最后朝向继续直走
#        （`motion.turn()` 是一次性拖动脉冲，不是持续键 ⇒ 不会原地打转）。
#        **别随手往大调** —— 调到 3–5s 那种值就变成"线没了还闷头走 2m"，撞墙/过目标。
GUIDE_DEBOUNCE = dict(on_k=2, off_k=40)

# 体力弧（角色旁，黄色/灰蓝色细弧；2026-09-27 用户确认为体力条，不是生命条）
# 实测 ROI 来自 `core/hud.py` 顶部：x[1018..1033] y[711..789] 附近，形心 (1027,753)。
# 这里放宽成 1000..1060 / 690..812 兜住跑动时弧的上下端；白色/灰蓝均低饱和高亮。
# 判据：V>=v_min 且 S<=s_max 的像素数。满体力时弧自动隐藏 ⇒ present=False 视为满。
# `full_px` 由 4 张 `pngshots/p1_door` 跑动帧实测 623~692 px 取 700。
BAR_STAMINA = dict(box=(1000, 690, 1060, 812), v_min=170, s_max=80,
                   full_px=700, present_px=80, ref_size=(1920, 1080))
BAR_LOAD = dict(box=(0, 0, 1, 1), hue_lo=0, hue_hi=1)

# ---------- HUD 读数（实测标定，见 core/hud.py）----------
# Q 扫描底部价值窄带：MuMu 实测最窄档 (830,825,1000,880)（54.4 ms，27/27 命中）。
# PC 实测 '总价值：' 标签盒 (843,832,952,874)，数字 '5000' 盒 (1008,832,1080,870)；
# 旧 x2=1000 会把 PC 数字截断（只读到前半段）。故 PC 放宽到 1150。
# D006 回退：改回 (830, 825, 1000, 880) 即旧 MuMu 窄带行为。
Q_SCAN_VALUE_BAND = (830, 825, 1150, 880)
BACKPACK_VALUE_BOX = (498, 970, 662, 1050)   # 背包价值 💧 数字区（中心 ≈549,1010）
# PC 背包键标 'Tab' 实测盒 (543,1042,590,1072)：仅记录，暂不改框坐标（避免影响 MuMu 既有基线）。
BACKPACK_VALUE_CENTER = (549, 1010)
# ✅ 用户确认：「TAB 背包的价值会变，用这个判断」——这是撤离判据的正解。
#    实测取值序列(run3)：0 → 5000 → 15000 → 32000 → 47000
#    ⚠️ 顶部「探索目标 💧 x/15000」是**已提交量**（没提交就不变），不能当实时判据。
#    ⚠️ 数值为 0 时 OCR 读不稳 → 用 hud.BackpackReader.read_value_stable() 多帧取 max。
# 背包价值达到即撤离。
# ★★ 2026-09-29 用户指定：「**保证产出大于对局要求（没记错是大于 15000）**」。
#   对局要求 = 顶部「探索目标 x/**15000**」的分母（提交清单上也写「还需 💧0」）。
#   取 **16000**：比 15000 高 1000（约一件低价值辞章），保证「**大于**」而不是"刚好卡线"。
#   ⚠️ 30000 是更早的保守值（当时撤离链还完全没验过）；现在按用户的对局要求下调。
#   ⚠️ **判据只看背包**（`hud.BackpackReader`）—— 顶部那个计数是**队伍已提交量**（含队友），
#      用它当判据会让队友的进度冒充自己的产出（用户 2026-09-29 当面纠正）。
EXTRACT_VALUE_THRESHOLD = 16000

# ---------- 地图界面（撤离链路的入口）----------
# ✅ 2026-09-27 实测（run4#308 OCR + evac2 的 s01/s03 两次独立采集，坐标吻合到 1px）
#    撤离流程：
#      ① G 开地图
#      ② 若地图不是全览状态，点「全览」**图标**(1656,975)
#      ③ **检测「导航至出口」图标是否存在** → 存在则点 (1820,222) → 地上出现**脚印**
#         （不存在 = 当前不该导航，例如人已在建筑外；**不要盲点**）
#      ④ 跟随脚印 / 雷达箭头走到撤离点 → 提交
#    ⚠️⚠️ **两个按钮的「存在性」是变化的，绝不能硬编码点击顺序** —— 必须运行时检测：
#       ・用户实测（ground truth）：**人在建筑物外面时，地图上没有「导航至出口」**
#         （evac2/s01 就是在外面临时开的，因为已经在外面了，不需要"导航至出口"）
#       ・run4 帧 #308（室内探索）：**「导航至出口」与「全览」同时存在**
#         → 所以上一轮我写的"两者互斥"是**错的**，我自己的数据早就否证了它。
#       ・evac2/s03 有「导航至出口」但没读到「全览」→ 疑与地图缩放状态有关（**未验证，不猜**）
#       → 自动化做法：G 开地图后**先检测目标按钮是否存在**（图标模板 / OCR），存在才点；
#         不存在就说明当前状态不对（例如已在外面 / 未进入可导航区域），不要盲点。
#    ✅ 已确认可用：「导航至出口」坐标本身稳定 —— run4#308 (1820,162) 与 evac2/s03
#       (1820,163) 两次独立采集吻合到 1px。**点图标，不点文字。**
MAP_UI = dict(
    open_key="G",
    # ★★ 2026-10-02 真机**双向实测**改值（`tools/probe_view_btn.py --cycle 2`，证据见该脚本）：
    #   · 旧值落在**文字**上 ⇒ 连点 3 次不生效（`logs/run_viewfix3.log:254-260`）；
    #   · 实测几何：全览 图标 y950-1001(中心 **975**)、文字 y1019-1048(中心 1033)，x 中心 1656；
    #     我的位置 图标 y950-1011(中心 **980**)、文字 y1020-1049(中心 1034)，x 中心 1820；
    #   · 点**图标** (1657,975) ⇒ 一次切到全览；两图标交替点 2 轮，A/B 两态
    #     **逐像素幂等可复现**（点全览→A、点我的位置→B，互不串扰）⇒ **两图标都在热区上**。
    #   ⇒ 规律同「导航至出口」：**点图标，不点文字**。
    fullview=(1656, 975),           # ★「全览」**图标**中心（局部视图下才有）
    nav_to_exit=(1820, 163),        # 「导航至出口」**文字**中心（框 1763,151-1877,175）
    nav_to_exit_btn=(1820, 222),    # ★★同一按钮的**门形圆形图标**中心 —— **点这个**
    my_location=(1820, 980),        # ★「我的位置」**图标**中心（实测 y950-1011 中心 980）
    # ★ 2026-12-24（b54e）：右侧缩放滑杆顶部「+」图标中心（真机 18:27 截图像素实测 1818,379）；
    #   点一下只放大一档，b54d 进楼确认时「我的位置」缩到最小档（玩家盘 area=80）靠它逐级放大。
    zoom_in=(1818, 379),
    esc=(1814, 127),                # 右上 ESC（框 1791,112-1838,142）
    nav_hint=(1148, 1010),          # 「点击地图并导航」提示文字（非按钮）
    # 左侧图例（仅用于校验"地图已打开"）
    legend=dict(饮料桶=(460, 712), 秘言箱=(460, 775), 容器=(446, 839),
                异象=(446, 904), 出口=(444, 968)),
)

# ---------- 「导航至出口」按钮存在性检测 ----------
# ✅ 2026-09-27 落地。实现在 core/hud.py::MapPanelReader（含完整阈值证据链与已知边界）。
#    模板 templates/nav_to_exit.png（86x68，从 evac2/s03 裁）。
#    全量 2876 帧分数分布：正样本最低 0.758、负样本最高 0.474、**0.50~0.75 完全空档**
#    → 阈值 0.60。**改阈值前先回看 hud.MAP_NAV_BUTTON 的注释。**
#    ⚠️ 与 MAP_UI.nav_to_exit_btn 的分工：前者决定「能不能点」，后者是「点在哪儿」。
MAP_NAV_BUTTON_BOX = (1764, 174, 1882, 274)   # 搜索区（模板框 ±16px）
MAP_NAV_BUTTON_THRESHOLD = 0.60

# ---------- 地图读数 MapReader（2026-09-28 18:0x 落地）----------
# ⚠️ **阈值不在这里** —— 全在 `core/hud.py::MapReader` 那几个常量上（带完整证据链）：
#    MAP_OPEN_GATE（空档 0.675 → 0.60）/ MAP_BIGCHEST（空档 0.35 → 0.70）/
#    MAP_PLAYER_BAND / MAP_ROOM_BAND。**改阈值前先回看那里的注释，别凭感觉调。**
#    ⚠️ 朝向（视野扇形）**没落地**（两条候选路都验证失败）—— 见 `hud.MapReader` docstring。

# ---------- 打开地图的**屏幕按钮** ----------
# ✅ 2026-09-27 定位（**用户指认 + 实测复算，两次吻合到 1px**）：
#    用户原话：「打开地图按钮不是在左上角雷达图下面吗？」
#    → 就在那里。实测白色小图标质心：
#         pngshots/evac1/s03_011911.png → (46, 315)
#         pngshots/evac2/s05_013043.png → (46, 316)
#      外观：圆角方块 + 白色「G」字母（键位提示图标）。
#      `core/hud.py::RadarArrowReader` 的排除框 (18,285,72,342) 正是为它留的。
#
# ⚠️⚠️ **仍有一个未验证点，别当成已经能用**：
#      图标在屏幕上 ≠ 点它能开地图。两种可能：
#        ① 游戏自带的按钮（可点）→ 点 (46,315) 就能开地图 ✅
#        ② MuMu 的**键位提示浮层**（纯提示，不可点）→ 得找 MuMu 键位方案里 G 的映射落点
#      从外观（半透明圆角块 + 字母）看**更像 ②**，但游戏自带"按键提示"也很常见。
#      **必须实测一次**：开一局后点 (46,315)，看地图是否打开。
#      验证入口：`tools/input_probe.py`（或 main.py run --stage dry_run 后观察）。
#    → 实测通过后才把 tasks/states.py 的 READY["open_map"] 置 True。
MAP_OPEN_BTN = (46, 315)

# 转向指令映射：servo 输出 [-1,1] → 拖动像素。
# 120px × `MOTION["deg_per_px"]`(0.092) ≈ **11°/tick** —— 跟线时的每拍修正量。
# ⚠️ 这是**手感值**，不是标定值：真正标定过的是"像素↔角度"那个增益（见上），
#    这一个是"一拍最多修多少度"的策略参数，偏大偏小只会影响跟线的收敛速度/抖动。
TURN_PX_PER_CMD = 120

# 结算界面「继续」的**兜底**落点（只在 OCR 没给出文字框时用）。
# ★ 首选是**按 OCR 框点击**：`hud.SettleReader.read()["anchors"]` ——
#   「点击继续」的按钮中心实测**恒为 (965,954)**（now/f2/settle_b 三帧同坐标，成败两式一致），
#   「点击任意区域继续」在 (962,1028)。见 `tasks/states.py::Settle._continue_pt`。
# ⚠️ 本值取屏幕中央：**只对「点击任意区域继续」那种"点哪都算"的页有效**，
#   对「点击继续」（具体按钮）**点不动** —— 2026-09-29 实证。
SETTLE_CONTINUE_PT = (960, 540)

# ★ 2026-10-16（真机 _s4/_s5 实锤）：结算后「获得新记忆」弹窗的「确认记录」按钮
#   **兜底**落点（OCR 没给出文字框时用；实测两帧按钮中心 ≈ (958,963)）。
#   首选是按 OCR 框点击：`hud.SettleReader.read()["memory_anchor"]`。
#   ⚠️ 同屏还有「今日不再显示」勾选框（≈(620,884)）—— 不点它（真机点过一次
#      没勾上，坐标未经二次验证），每局多花 3 秒点一次确认，可靠性优先。
SETTLE_MEMORY_CONFIRM_PT = (958, 963)

# ---------- 主动寻路参数 ----------
# Explore._do_search 用：线丢了就扫描→前进→重试
# 帧率基准：≈22.5Hz, 1帧≈44ms
EXPLORE_SEARCH = dict(
    turn_px=180,         # 每次转向的像素（≈16.6°，够扫一大片）
    turn_hold=5,         # 每步转向之间的等待帧数（≈0.22s）
    max_turns=10,        # 扫满 ≈165° 后仍无线 → 前进
    move_ticks=45,       # 前进时长（≈2s，约1.2m）
    max_cycles=3,        # 扫→走→扫→走 循环次数
    rest_ticks=112,      # 三圈都找不到线→休息≈5s
    # ★ 2026-09-29 真机加：卡住脱离后的**冷却帧数**。
    #   踩过的坑：`_stuck_check` 原本没有冷却 —— 画面**完全静止**时（帧差 0.1~0.2，
    #   例如刚好卡在加载/结算/贴死墙角），会变成"每 2 帧判一次卡住 → 转 90° → 还是卡
    #   → 再转"，**1 秒内转两次、无限刷**（真机日志实锤），把主循环和 IPC 都拖死。
    stuck_cd=40,         # 转完等 ≈1.8s 再允许下一次判定
)

# ---------- Explore：**刚出准备房间时先直走**（2026-09-30 用户 ground truth）----------
# ★★★ 用户原话：
#   「其实**进建筑物的路很好走，直接一路按 W 直走就能到**，不过**地图是从左到右的**」
#   真机反证（本班 00:16~00:19 那局）：`寻路扫描` **44 次** vs `寻路前进` **3 次** ——
#   脚本绝大部分时间在**原地转圈**（`turn_px=180` ≈ 16.6°/次），把"刚出准备房间时
#   本来正确的朝向"**转没了** ⇒ 一路都走不到建筑物。**是它自己转坏的。**
#   ⇒ 刚进 `Explore` 先**直走**这个秒数（这一段**不扫描、不转向**）。
#   ⚠️ 只在"没线没怪"时直走：有指引线交给 `FollowLine`（线指向箱子/门）、有怪先规避。
#   ⚠️ **可回退**：`initial_walk_sec=0` → 旧行为一个字节不变（D006）。
# ★★ 2026-10-01（A2 裁决，用户真机反馈"室外的路走得一顿一顿"）：
#    `initial_walk_once=True` ⇒ **一局只直走一次**（标记挂 `ctx.initial_walk_done`，
#    `Prepare.enter()` 复位）。旧行为 = 每次 `Explore.enter()` 都重开 6 秒窗口，
#    真机实测一局被执行 **132 次**（`logs/run_gpu_test.log`）——每次从 FollowLine/Loot
#    切回都把角色拽回"按 W"，这就是"一顿一顿"的直接来源。
#    ⚠️ **可回退**：`initial_walk_once=False` → 旧行为一字不变（D006）。
EXPLORE = dict(
    initial_walk_sec=6.0,   # 进 Explore 后先按 W 直走这么久（≈能穿过整备房间到建筑物）
    initial_walk_once=True, # 一局只直走一次（A2，2026-10-01）
    # ★★★★ 2026-10-20 深夜（Bug C，_s35 实锤）：规避停滞兜底。旧规避只有原地转
    #   （无位移），威胁时室内路线让位 ⇒ 没人发 WASD；turn 又被开着的地图界面吞掉
    #   ⇒ r/bearing 恒定 7.8 分钟（22:17:35~22:25:18 恒 -104°/104px），僵死看门狗
    #   被「地图开着」豁免 ⇒ 死循环到怪自己走散、随后迷失。
    #   规避持续 ≥ stall_sec 且窗首尾 radius 差 ≤ stall_r_px（= 相对距离没变过）
    #   ⇒ 发远离怪方向的 WASD 位移脉冲（1.2s，必松键）。
    #   ⚠️ **可回退**（D006）：`threat_evade_stall_sec=0` ⇒ 旧行为（只转身，无兜底）。
    threat_evade_stall_sec=8.0,
    threat_evade_stall_r_px=8.0,
    # ★★★ 2026-12-07 b31 P0-3（D006 可回退）：**背包价值单帧 OCR 毛刺闸** ★★★
    #   事故：单帧 OCR 把 17000 误读成 617000，`Explore.update()` 立刻
    #   `_peak = 617000` 且写 `ctx.backpack_peak`，早局直接污染阈值撤离与开箱确认。
    #   True = 单帧跳变 > `bag_value_max_single_jump` 时先挂起（不拉峰值），
    #   下一拍读数与挂起值相差 ≤ 阈值才复核确认；False = 逐字节旧行为（立即 max）。
    bag_value_spike_guard_enabled=True,
    # 单帧允许的最大跳变（价值单位）；<=0 = 关闭本闸（D006）。
    bag_value_max_single_jump=80000,
    # ★★★ 2026-12-07 b37 P0-5（D006 可回退）：**未确认出准备房间时禁直走** ★★★
    #   事故（`journal_20261207_221931.log` 22:50:30–36）：`Explore` 在准备房间里
    #   执行「开局直走 W」+ `FollowLine` 沿蓝线 3s，把角色带离门口；22:50:49 重返
    #   `EnterGate` 时门面积只剩 **6299**（正常 62074 / 140705 / 109985 / 122306）。
    #   指纹 = 只读探图 `map=True + player=None + panel=False`（还在准备房间）；
    #   指纹新鲜期内不发 W、不切 FollowLine，改走 b26 `explore_prep_reentry` 通道
    #   同拍重返 `EnterGate`（计入其既有配额/冷却）。
    #   `explore_block_walk_in_prep_enabled=False` ⇒ 逐字节旧行为（D006）。
    explore_block_walk_in_prep_enabled=True,
    explore_block_walk_ttl_sec=20.0,
    # ★ 2026-12-16 b39（D006 可回退）：水滴图标反光误读过滤（< bag_value_min_valid 视为 0；0=旧）
    bag_value_min_valid=100,
)

# ---------- 结算页（`tasks.states.Settle`）----------
# ★★ 2026-09-30 真机实锤（两次，代价都是**整局时间**）：
#   结算页会**自己超时回到备战大厅**，而 `Settle.update` 在"读不到结算判据"时只有
#   `return None` ⇒ **永久停留**（本班 23:53 卡 5 分钟、00:58 那局零转移）。
#   ⇒ 加出口判据：连续 N 次读不到结算 + 读到大厅「开始推演」→ 交还 `Prepare`。
#   ⚠️ **不能只凭"读不到结算"就走**：结算动画/加载期也会读不到，那时跳走会错过点「继续」。
#   ⚠️ **可回退**：`exit_to_lobby=False` → 旧行为一个字节不变（D006）。
SETTLE = dict(
    exit_to_lobby=True,
    # ★★★ 2026-12-06（b25 · D006 可回退）：**开图态毫秒级预筛，跳过全屏结算 OCR** ★★★
    #   事故（`journal_20261206_155415.log`，IVA 纯 CPU onnxruntime 1.30.0）：
    #   开全览地图时 `p.hud_alive=False`（地图覆盖 HUD）⇒ `Context.poll_settle` 每 3.0s
    #   强跑 `p.settle`（1920×1080 全屏 CPU OCR，实测 1.70~4.63s/次）；与单步 WASD
    #   形成「≥3.8s > 3.0s」正反馈死循环，每走 1 步必吃 1 次全屏 OCR（中位 4s/步）。
    #   实测：`MapReader().is_open(frame)` 仅 1.79ms，全仓 7/7 真实结算图全返 False，
    #   本局 46/46 开图帧全返 True ⇒ 开图时先跑它即可安全短路。
    #   True = `hud_alive` 不亮时先判地图开（开图 → 直接 return False，不跑 `p.settle`）；
    #   False = 逐字节旧行为（不预筛，照旧全屏 OCR）。
    poll_skip_map_open=True,
    # ★★★ 2026-12-06（b29 P0-3 · D006 可回退）：**小雷达金盘毫秒级预筛** ★★★
    #   同一次事故的第二步：全览地图/3D 帧里 `hud_alive=False` 时，若小雷达金黄圆盘还在，
    #   说明只是 HUD 被挡（局内），不可能是结算页 ⇒ 先跑 `RadarReader.disc_center`
    #   （单次 HSV+连通域，毫秒级），见盘直接 `return False`，不跑 1.7s 全屏 OCR。
    #   每拍都强制清 `_last_disc` 缓存（绝不用上一帧陈旧盘心放行/误跳）。
    #   True = 见盘短路；False = 逐字节旧行为（不预筛，照旧全屏 OCR）。
    poll_skip_radar_disc=True,
    # ★★ 2026-09-30 **误判兜底**（`Settle` 既读不到结算、也不在大厅时怎么脱身）。
    #   ⚠️⚠️ **诚实标注：这条兜底暂无真机证据**（本班如实纠正）——
    #     上一班留下的注释称"真机实锤 01:0x（HUD 亮点 378 / 倒计时 6:33）"，
    #     但**全项目找不到任何 `01:0x` 的日志**（`logs/run.log` 末条时间戳是 00:47:27），
    #     故那三行证据**不成立**，已按"预防性兜底"重新定性。
    #   有真证据的是**出口判据**本身（`exit_to_lobby`，23:53~23:58 实测困死 300s）：
    #     游戏自己超时回了备战大厅，脚本仍停在 `Settle`（`settle.found=False` 恒成立）
    #     ⇒ `exit_to_lobby` 那条"连续 2 拍读不到结算 + 读到大厅 → 交还 Prepare"已能兜住。
    #   本条只补**更刁的残余情形**：既不是结算、**又不**在大厅（加载/未知界面）⇒ 不能走
    #     `Prepare`（不在大厅时点「开始推演」等于乱点）⇒ 交还 `Explore` 自行重判。
    #   ⚠️ `0` = 关闭兜底（旧行为，D006）。
    #   ⚠️ 首次真机触发时必须回来补证据，或按实测调整；**别把"预防性"写成"已实证"**。
    max_sec=30.0,
    # ★ 2026-12-16 b39（D006 可回退）：Submit 态按 L 被动画吞键时周期重试按 L
    submit_l_retry_enabled=True,
    submit_l_retry_sec=8.0,
    submit_l_retry_max=6,
    # ★ 2026-12-25 b62（D006 可回退）：Submit 已按过 1 次 L 后若探索目标未达标（如 12000/15000），
    #   停止盲重试并明确日志告警（揭示真相 L 被游戏锁定）
    submit_l_goal_check_enabled=True,
    # ★ 2026-12-26 b67（D006 可回退）：本会话已结算过对局（ctx.rounds > 0）回到 Prepare 后，
    #   尚未点「开始推演」前若单帧 OCR 未定论（如退出背包/出售淡入帧），禁止盲信大厅易误阳性的
    #   in_match() 直接交棒 Explore；False 回退旧行为。
    post_round_skip_unknown_in_match_enabled=True,
)

# ---------- 画面「僵死」看门狗（`core/watchdog.StallWatchdog`）----------
# ★ 2026-09-29 用户 ground truth 加：「进入等待房间开始的时候卡在门的边缘，
#   在那个角度进不去。加一个卡死检测，如果当前画面**超过 N 秒没有变化**，
#   就进入下一步或者说**重新感知画面进行调整**。」
# ⚠️ 与 `EXPLORE_SEARCH.stuck_cd` / `Explore._stuck_check` 的区别（**互补**）：
#   那个是**帧间**差（相邻两帧 < 2.5）→ 灵但脆，一点点抖动就失效；
#   这个是**时间窗**（对窗口起点那帧比，连续 dead_sec 秒没变才算）→ 钝但稳，
#   专治「顶着门框按 W：画面几乎不动、但正好抖过 2.5」这种死角。
# 帧率基准 ≈22.5Hz（1 帧 ≈44ms）。
STALL = dict(
    enabled=True,
    dead_sec=4.0,        # 画面连续这么久"没变" → 判僵死（按用户"超过 N 秒"的说法取 4s）
    # ★★ 2026-09-29 真机标定后**换了度规**（原 `th=2.2` 灰度均值差 —— **实测失效**）：
    #   真机跑 420s、角色贴墙/植被 6 分钟，看门狗**一次都没触发**。离线复算：
    #   脚本已退出、**一根键都没按**（画面真的静止）时，灰度均值差仍有 **3.98~6.19**
    #   （树叶摆动 + 待机动画 + 镜头微晃）⇒ 2.2 这个阈值**恒判"在动"**，判据等于没接线。
    #   实采对照（`tools/stall_baseline_probe.py`，同一机位）：
    #     · 灰度均值差     ：静止 3.98~6.19 ｜ 前进 4.45~10.37 → **重叠，分不开**
    #     · 像素差>40 占比 ：分得开（见下表）
    #   ⚠️ 量的时候必须按**看门狗的真协议** —— 参照帧不是"上一帧"，而是
    #     **"最后一帧有变化"的那一帧**，会在 `dead_sec` 内**老化**（噪声随时间累积）。
    #     按相邻帧量会**高估**空档（第一版就是这么栽的：`th_frac=0.040` 在相邻帧上看着很宽松，
    #     真协议回放却正好卡在 0.041 → 依旧不触发）。
    #     老化实测（第 0 帧为参照，0.7s/帧）：
    #       滞后(s)    0.7    1.4    2.1    2.8    3.5    4.2    4.9
    #       静止       .0205  .0088  .0267  .0244  .0374  .0365  .0407
    #       前进       .0889  .0856  .1090  .1051  .1097  .0954  .1110
    #     ⇒ 死区内静止 ≤ **0.0365**、前进 ≥ **0.0856** ⇒ **空档 (0.0365, 0.0856]**
    #   ⇒ 判据 = 「**像素差 > diff_px 的占比 ≥ th_frac** = 画面在动」。
    #     取 `diff_px=40 / th_frac=0.060`（空档中部：比静止上限高 64%、比前进下限低 30%）。
    th_frac=0.060,       # 「大变化像素」占比阈值（0~1）—— 越小越敏感（越易判"在动"）
    diff_px=40.0,        # 多大的灰度差算一个"大变化像素"（0~255）
    #   ⚠️ **已知盲区**：「顶着墙/门框原地蹭」抓不到 —— 那时镜头照样晃、画面照样在动
    #      （实测按住 W 顶着墙也有 0.047~0.089）⇒ 本度规判"在动"。
    #      要抓"按着 W 却没位移"得用**位移/进展判据**（地图玩家标记坐标 / 背包价值长时间不涨）。
    cool_sec=2.5,        # 两级自救之间的冷却（防疯狂刷）
    clear_sec=5.0,       # 连续动这么久 → 阶梯清零（说明真脱困了，下次从 L1 重来）
    max_level=3,         # 阶梯上限：L1 退开 / L2 掉头 / L3 重感知
    # ★★ 2026-09-29 新增「推进锁」（卡死记忆）—— 修"救出来→立刻撞回去"的死循环。
    #   真机实锤（`logs/run.log` 17:56:53~17:57:10）：看门狗 L1/L2/L3 **全触发了**，
    #   可 `FollowLine` 每次一拿回控制权就朝**同一根指引线**继续按 W → 又顶回同一堵墙；
    #   那段帧差**恒 0.05**（角色零位移）⇒ 分级自救被下一次"前进"立刻抵消。
    #   ⇒ 阶梯到这一级就认定"真卡住"（不是误判）→ **禁止一切"前进"**，直到
    #     "真的走起来"（阶梯被 `clear_sec` 或 `reset()` 清零）为止。
    #     生效点：`FollowLine`（不跟线，交还 Explore 重决策）+ `Explore` 的寻路
    #     MOVE 相位（不发前进，回到 SCAN/开图重选方向）。
    #   ⚠️ **可回退开关**：`lock_level=0` → 恒不锁 = **旧行为，一个字节都不变**（D006）。
    #   ⚠️ 为什么是 2 而不是 1：L1 只是"退开半步"，很可能是**误判**（画面恰好静止 4s）；
    #     到 L2 才是"转 90° 换角度也救不回来"＝真卡住。
    lock_level=2,
    # ★★ 2026-09-29 夜场 C 班真机实锤：**锁必须有时长上限，否则会自锁死**。
    #   证据（`logs/run.log` 23:29~23:31，`--from Explore` 那一局）：
    #     `寻路前进` **0 次** / `寻路扫描` 32 次 / `僵死` 16 次 —— 前进被本锁**全程拦死**；
    #     而**转向与前进的通道都是好的**（同局受控实验：minitouch 拖动 400px →
    #     边缘带变化 55~63%；**按住 W + 拖动** → 62.76%）。
    #   ⇒ 病根是**语义自相矛盾**：解锁条件写着"阶梯清零 = 真的走起来"，
    #     可它自己**禁止前进** ⇒ 走不起来 ⇒ 阶梯永不清零 ⇒ **永久锁死**（自锁）。
    #   ⇒ 加**最长锁定时长**：锁满这么久仍在锁 → **强制放行一次**（清阶梯、重新观察）。
    #     20s 的依据：L1→L2→L3 三级自救 + 冷却全跑完约 10s；20s 还没脱困，
    #     说明"光靠转向（退开/转90°/掉头180°）已经救不出来了"，再锁只会把整局耗死。
    #   ⚠️ **可回退**：`lock_max_sec=0` → 永不超时 = **旧行为一个字节不变**（D006）。
    lock_max_sec=20.0,
    # ★★ 2026-09-29 夜场 C 班（**用户指定的修法**）：L3 的转角**单调同向累积**。
    #   真机实锤（`--from Explore` 150s）：僵死 **17 次**、产出 0 ——
    #   原来**每次 L3 都掉头 180°**，连续触发时**互相抵消**：
    #     掉头 180° → 前进 2.5s → 松键 → 静止 4s → 又判僵死 → **再掉头 180°**（转回原朝向）
    #     ⇒ **净位移 ≈ 0**（原地打转）。这正是前任在 `Explore._stuck_turn_dir` 注释里
    #     记过的**乒乓球**老毛病（当时修了 Explore 的卡住脱离；**看门狗 L3 是同一形态**）。
    #   ⇒ `(180.0, 90.0)` = **首次掉头 180°，之后每次固定同向 90°**
    #     （3 次 = 270°、4 次 = 360° ⇒ 净旋转真的累积，一定扫得出死角）。
    #   ⚠️ `l3_turn_seq=()` → 恒 180°（**旧行为一个字节不变**，D006 可回退）。
    l3_turn_seq=(180.0, 90.0),
    l3_turn_dir=1.0,       # 固定**同向**（+1=右转）；别设成交替，那正是要修的乒乓球
    # ★★★★ 2026-10-02（真机实锤 `logs/run_viewfix4.log` 第 7 局）：**地图开着时豁免本看门狗**。
    #
    #   为什么必须加（这是本判据的**结构性盲区**，不是偶发误判）：
    #     本判据量**全屏帧差**，隐含前提"角色移动 ⇒ 画面大幅变化"。而：
    #       · **地图界面是全覆盖层**；室内路线又**跨拍保持地图开着**（设计如此，
    #         否则 153 个点光开关图就把整局耗光）；
    #       · 全览视图下地图**固定不滚**，角色走动时**只有玩家标记动几个像素**
    #         ⇒ 帧差实测 **0.00~0.05** < `th_frac=0.060` ⇒ **必然**判"僵死"。
    #     真机后果（该局 **16 次触发全是这个**）：
    #       19:40:07~09 玩家 (1091,701)→(1071,713) 正常推进（余距 84→62px）
    #       19:40:09    [僵死] 帧差 0.01 → L2 **转 90° + 后退一大步**
    #       19:40:12    玩家 (1355,748)（余距 **327px**，跳变 270px）
    #       ⇒ 自救把角色**带偏**，反过来毁掉室内路线正在走的位；随后室内路线判"卡住"
    #         →`release()` 关图→重开→`view()` 假阳不报 ⇒ **自我维持的死循环**。
    #     对照：本局 `Explore._stuck_check`（**帧间**差判据）触发 **0 次**
    #       ⇒ 看门狗是**唯一**误判源。
    #
    #   实现：`_Base.stall_step` 在"本来就要触发自救"那一拍才查地图闸
    #     （`nav.map_is_open()`，模板匹配 4.4ms/次）⇒ 正常走路那 200+ 拍**一分钱不花**；
    #     只在闸**明确读到 True** 时豁免（`None`=读不出来 ⇒ **照旧自救**，宁可误判也别漏真卡死）。
    #     豁免用 `wd.exempt()`：清窗口**与阶梯**（假阳堆出的阶梯会把前进锁死），
    #     但**保留** `fires`/`l3_count`/`pushes_blocked` 这些复盘要用的累计量。
    #
    #   ⚠️ **可回退**（D006）：`False` ⇒ 一个字节都不变（照旧在地图开着时触发自救）。
    exempt_when_map_open=True,
)

# ---------- 撤离链（Extract → MapNav → Evacuate）----------
# ★★ 2026-09-29 夜场 B 班之后**新修**（真机实锤 `logs/run.log` 17:26:49~17:27:41）。
#
# 症状（用户原话）：「**撤离链会打圈，永远走不到提交**」—— 五轮都是：
#     Explore(背包 20000 ≥ 16000) → Extract(开图) → MapNav(点导航) → Evacuate
#     → **1~2 拍后**「眼睛与箭头都消失了」→ Explore → 立刻又被达标判据弹回 Extract …
#
# 两份硬证据（同一局）：
#   ① `17:26:59 → 17:27:01`：Evacuate 只活了 **2 拍**（日志 `t=2`）就判"信号全没了"；
#      `17:27:35 → 17:27:38` 又一次 **`t=1`**。
#   ② 可同一局的 `17:27:05~17:27:29`（≈24s）里，**同样两个信号连续稳定存在**、
#      箭头 bearing 一路 -140°→-1° 平滑收敛 ⇒ 说明 ①那两次不是"到终点"，
#      而是**短暂丢失**（转向/遮挡/HUD 读数抖动）。
#   ⇒ 真正的错不在"丢失就停"，而在**丢了 1 拍就交还 Explore**（`Evacuate` 原来无条件
#     `return "Explore"`），而 `Explore` 的达标判据**每拍都在**、立刻弹回 Extract ⇒
#     白开合一圈地图（实测 5~7s/圈），**永远走不到 Submit**。
#
# 修法 = 两条互补、都挂在本块总闸后面：
#   · `signal_grace_sec`：信号消失要**连续**这么久才认（期间留在 Evacuate 里停住等它回来）；
#   · `remember`：`MapNav` **点成过**导航按钮 = 本局"正在撤离"（记在 `ctx.evacuating`）⇒
#     `Explore` 不再重开地图（否则回来就被弹回 Extract）；信号一回来**直接回 Evacuate**。
#   ⚠️ **可回退**：`enabled=False` → 两条都不生效 = **旧行为，一个字节都不变**（D006）。
#   ⚠️ 兜底：撤离记忆会让 Explore 一直不重开图，若导航其实失效（人走岔了）会**卡死**，
#      所以有 `remember_retry_sec` —— 超过这么久没走到提交 → 清记忆、重开图重试一次。
EVAC = dict(
    enabled=True,             # 总闸（False → 旧行为：信号一丢就走、达标就重开图）
    # 信号（眼睛/箭头）消失后**连续**多久无信号才交还 Explore（秒）。
    # ★ 为什么不是 0：真机 t=1/t=2 那种**短暂丢失**占多数（同局另有 24s 连续稳定段）。
    # ★ 为什么不是几十秒：真到终点时全局 `poll_settle`（结算界面）与本状态的
    #   settle/submit 判据会接手，宽限太久只会白等；4s ≈ 主循环 90 拍，够跨过一次转向。
    signal_grace_sec=4.0,
    # Explore 记住"导航按钮点成过" → 不重开地图（掐掉「达标 → Extract」弹回环）。
    remember=True,
    # 撤离记忆兜底：点成导航后超过这么久还没走到 Submit → 清记忆、允许重开图重试。
    # ★ 90s：正常撤离链（开图+走过去+提交）远小于它，但"人走岔/导航失效"能被它救回来。
    remember_retry_sec=90.0,
)

# ---------- 可交互物（门 / 箱子）：按 F 开箱开门 ----------
# 判据实现在 core/interact.py（含完整依据链），这里只放**时序参数**。
# ★ 两类触发方式**故意不同**（最容易改错的一处）：
#     门  = **边沿**：按一次 → 提示不消失就不再按（电平会把门反复开/关）
#     箱  = **电平**：徽章还在就按（开箱靠连续点按推进度）
# ⚠️ 帧率基准 ≈22.5Hz（1 帧 ≈44ms）；下面全是**秒**，改完记得回看 core/interact.py。
INTERACT = dict(
    door_cd=1.2,          # 门的两次按 F 冷却（开门有"环转一圈"的动画，别连点）
    chest_cd=0.6,         # 箱子的两次按 F 冷却（开箱动画多快能吃掉一次按键·未标定）
    chest_stale=1.5,      # 徽章结论超过这么久没刷新 → 当"没有徽章"（别用旧结论）
    # ★★★★★ 2026-10-05 凌晨：**开箱空间去重**（产出链真因）★★★★★
    #   真机实锤（HANDOFF ⑤b）：`_p10` **Loot 29 次**却与 `_p9`（4 次）同为背包 **1200**
    #   ⇒ **重复按 F 是空转**；对照 `run_gpu_test`（Loot 13 次 → **18000**，开箱位置
    #   各不相同）⇒ **开箱位置去重**是产出主线的关键。
    #   ⇒ 同一位置（±`chest_dedup_px`）、近 `chest_dedup_sec` 秒内已按过 ⇒ 跳过。
    #   ⚠️ **可回退**（D006）：`chest_dedup_px<=0` ⇒ 关闭去重（旧行为）。
    #   ⚠️⚠️ **默认关闭**（2026-10-05 教训）：开一个箱子要**连续按 F 推进度**，
    #      去重会把这些正常连按也判成"重复"⇒ **箱子开不完**（比空转更严重），
    #      且打挂 `Loot 连按 6 次 → 收手` 的既有钉子。真正的空转是"**离开后回来**"
    #      再按同一箱子，需要**位置变化检测**才分得开，现有实现分不开 ⇒ **默认关**，
    #      保留代码供精确方案用。
    chest_dedup_px=0.0,    # 箱子位置去重的像素阈值（**0=关闭**，见上）
    #   ⚠️ **时间窗别设太大**（2026-10-05 教训）：开一个箱子要**连续按 F 推进度**，
    #      窗口太大（如 30s）会把这些正常连按也判成"重复"⇒ 开箱开不完、
    #      还打挂 `Loot 连按 6 次 → 收手` 的既有钉子。5s 足以隔开"离开后回来"的空转。
    chest_dedup_sec=5.0,   # 去重时间窗（秒）：期内同位置不重复按（>5s 才算"回来空转"）
    chest_poll=0.5,       # 徽章匹配的采样间隔（21.4ms/次 → 占空比 ~4%，后台线程跑）
    pickup_poll=2.0,      # 「可拾取」面板 OCR 的节流间隔（127ms/次 → 占空比 ~6%）
    # ---------- ★★ 「可拾取」面板 → 按 F 拾取（2026-10-01 新增，室内产出通路）----------
    # 为什么必需（真机第 10 局实锤，`logs/_f10_frames/frame_00034~00047`）：
    #   面板连续开 **9 帧（≈45 秒）**，内容一直是「旧衣架 x1｜价值 **1200**」，
    #   而角色**一步都没做** —— 旧代码只把这个面板当"护栏"（`should_engage` 直接
    #   return False），**没有任何人按 F** ⇒ 室内产出恒为 0、最终迷失。
    # 语义：`hud.PickupReader` 命中 = **面板已弹出** = 我正站在可拾取物前，
    #   此时 `F` 才是"拾取当前项"（否则 F 是别的交互）。
    # 触发方式 = **电平**（同箱子；与门的边沿触发相对）：面板还在就继续按。
    # ⚠️ **可回退**（D006）：`pickup_enabled=False` ⇒ 逐字节回到"只当护栏"的旧行为。
    pickup_enabled=True,
    pickup_cd=1.0,        # 两次"拾取按 F"的冷却（秒）—— 拾取没有开箱那种长动画
    pickup_give_up=6,     # 连按这么多次面板仍在 → 判定"这一下没用"并收手（防死循环）
    # ★ 2026-11-29 真机缺陷（201403.log 20:18:05-06）：开箱按 F 两次后徽章立刻消失，
    #   但箱盖动画与「可拾取」面板弹出需要 ~1~2.5s，且 pickup_poll=2.0s 来不及重查，
    #   旧 Loot 1s 就退回 Explore → GlobalRoute 直接切撤离，产出归 0。
    # ★ 2026-12-03 154123 真机实测：上锁古董柜要 ~5.5s（约 23 下 F）才弹「可拾取」面板，
    #   3.0s 仍偏短 → 第 1 箱开完未捡就退回全局路线。放宽到 6.5s 覆盖 5.5s 开箱 + 连续拾取。
    #   D006 回退：chest_post_pickup_wait_sec=0.0 关闭留等；=3.0 恢复 154123 之前的旧窗口。
    chest_post_pickup_wait_sec=6.5,   # 开箱徽章消失后留在 Loot 等「可拾取」面板的最大秒数（0=关闭；3.0=旧窗口）
    chest_post_pickup_poll_sec=0.4,   # 开箱后等待/连续拾取期间的加速 OCR 间隔（秒；<=0 用 pickup_poll）
    loot_max_ticks=320,   # 在 Loot 里最多待 320 拍（@25Hz 约 13~14s，含 5.5s 开箱 + 连续拾取）→ 交还 Explore，防卡死
    # ★★★ 2026-12-06 102836 真机（P0-1 · D006 全部可回退）：Loot 假阳性连按 166s + 1s 重入卡死。
    #   10:28 局在假阳性 F 徽章 @1255,652（score 0.80~0.86）上连按 F：原 loot_max_ticks=320
    #   按 25Hz 估算 ~13s，但实机 Loot.update 拍率仅 ~1.9Hz ⇒ 320 拍耗 **166 秒**；且
    #   chest_progress_no_giveup_enabled=True 绕过 GIVE_UP 后，拍数上限退出既没 pol.give_up(now)
    #   也无坐标冷却 ⇒ 退出后 **1 秒即重入同一箱**，最终被监管者击杀「迷失」。
    #   三重有界闸（<=0 / False 即 D006 逐字节回退旧行为）：
    loot_max_sec=25.0,              # 单次进入 Loot 的墙钟总时长上限（秒），与 loot_max_ticks 取先到者；<=0 关闭
    chest_stale_badge_sec=14.0,     # 非面板箱子徽章静止该秒数（且已按箱子 F>=2 次）无进度 → 判假阳性收手；<=0 关闭
    chest_stale_badge_px=12.0,      # 判定「同一静止徽章」的欧氏像素容差半径
    chest_blacklist_sec=75.0,       # 假阳性/超时异常退出 Loot 后，对该箱徽章坐标的短期黑名单时长（秒）；<=0 关闭
    chest_blacklist_px=45.0,        # 黑名单屏蔽的欧氏像素半径（仅屏蔽该坐标附近箱子徽章，绝不影响门/可拾取面板或其它位置箱子）
    loot_give_up_on_timeout_enabled=True,  # 撞墙钟/拍数/静止假阳性上限退出 Loot 时是否调 pol.give_up(now)；False=旧行为（D006 回退）
    chest_give_up=6,      # 连按这么多次箱子仍在 → 放弃并抑制一段时间（防假阳性连按）
    # ★ 2026-12-01 lead（210342 问题② · D006）：开箱链。首次接近按 F 触发开箱后会出现
    #   「开启箱子的新交互/拾取列表」F 徽章或右侧面板；旧逻辑把新交互当第二个箱子/假阳，
    #   连按 6 次即 give_up 退回全局路线 → 卡死。True=新徽章位移>chest_chain_new_badge_px
    #   视为链推进重置计数，徽章消失后仍按 chest_post_pickup_wait_sec 留等面板；
    #   是否按固定次数收手由 chest_progress_no_giveup_enabled 控制（见下）。False=旧 6 次收手。
    chest_chain_enabled=True,
    chest_chain_max_acts=12,
    chest_chain_new_badge_px=120.0,
    # ★ 2026-12-01 lead（122816 问题 · D006）：开箱不是点击，是键盘连续按 F 把进度条推满。
    #   True=开箱链只要箱徽章还在就不按固定 12 次 give_up，保留 chest_cd / loot_max_ticks /
    #   徽章消失留等面板作为有界闸；False=旧 chest_chain_max_acts 次数收手。
    chest_progress_no_giveup_enabled=True,
    # True=Loot 异常交还 Explore 且本状态按过箱子 F 时，先按 ESC 取消仍激活的交互，
    #   防右上「取消 ESC」还挂着导致角色被锁死、WASD 全失效；False=旧行为（不按 ESC）。
    chest_cancel_esc_on_exit_enabled=True,
    # ★ 2026-12-01 lead（143153 F 连按提速 · D006）：主循环 LOOP_TICK=0.04（25Hz），
    #   chest_cd=0.6/pickup_cd=1.0 要等 15~25 拍才按一次 F，进度条推得太慢。
    #   开箱链启用时 _policy 构造即用 0.18/0.30；False=逐字节回退旧冷却（不引入点击）。
    chest_progress_fast_enabled=True,
    chest_progress_cd_sec=0.18,
    pickup_fast_cd_sec=0.30,
    # ★ 2026-12-02 220447 真机复盘（开箱徽章抖动）：徽章消失后的 post_wait 留等窗口里，
    #   箱盖动画/「可拾取」面板常晚 1~2s 才弹出；留等期间**按 chest_cd 继续点按 F**
    #   推箱盖进度（面板一弹出立即转拾取，仍严格在 post_wait 后退出）。
    #   D006 回退：False = 徽章消失后静默留等、不再按 F（逐字节回退旧行为）。
    chest_keep_pressing_on_badge_gap=True,
    # ★ 2026-12-03 154123 真机（D006 可回退）：「可拾取」面板 `[F] @(1582,373)` 弹出后
    #   仍要按 F 才真正拾取；旧逻辑只等 OCR 门、不认面板 → 6.5s 空等，退出 Loot 时按 ESC
    #   还误弹游戏设置页。True=命中面板 [F] 徽章区立即触发 poll_pickup 并标记已拾取。
    #   D006 回退：False = 恢复旧行为（只等 OCR 面板文本，不识别 [F] 徽章）。
    chest_panel_badge_confirm_enabled=True,
    # 1920×1080 实拍「可拾取」面板 [F] 按钮区（中心 (1582,373)）—— 命中即可拾取。
    chest_panel_badge_box=(1530, 330, 1625, 420),
    # ★ 2026-12-31 b87（D006 可回退）：仅在已发生前置世界开箱 F 或 OCR 确认为拾取面板时，
    #   才允许面板区 [F] 徽章置 `_pickup_seen_after_chest=True`；防首按落在面板区的真宝箱
    #   跳过 post_wait/min_total 1s 提前退回 Explore（journal_20261231_133134.log 13:35:44）。
    chest_panel_badge_require_prior_chest_enabled=True,
    # ★ 2026-12-03 154123 真机（D006 可回退）：Loot 退出前若背包价值较进状态时已上涨，
    #   直接确认已拾取、免按 ESC（ESC 会弹游戏设置页）。False = 旧行为（照旧按 ESC 取消交互）。
    chest_bag_delta_confirm_enabled=True,
    # ★★★ 2026-12-07 b30 P0-1（D006 全部可回退）：第 2 箱 6.5s 早按 ESC 把刚弹出的
    #   「拾取列表」折叠成表头 `拾取列表H`（journal_20261207_001354.log L806-833；
    #   实拍 shots/run4/f_00284..287 即该折叠态，`PickupReader` 的 found 仍为 False）。
    #   ① **开箱总保底**：进 Loot 后至少等该秒数才允许因「徽章消失 + 无面板」退出
    #      （与 chest_post_pickup_wait_sec 取「或」）。防上锁柜 6.5s 才开完、Loot 恰好
    #      超时把 ESC 压在开箱完成的瞬间。`0.0` = 旧行为（只等 post_wait）。
    #      ⚠️ `can_wait_pickup` 仍要求 `post_wait > 0.0` ⇒ post_wait=0.0 的 D006
    #      「徽章消失即退出」语义 100% 不变。
    chest_min_open_total_sec=10.0,
    #   ② **折叠「拾取列表」→ 按 H 展开**（`PickupReader.read()["folded"]`）。
    #      False = 旧行为（完全忽略折叠表头）。max = 单次 Loot 访问最多按 H 次数。
    chest_unfold_pickup_h_enabled=True,
    chest_unfold_pickup_h_max=2,
    #   ③ **退出 Loot 按 ESC 之前先查拾取面板/折叠表头**：命中「可拾取」或折叠
    #      「拾取列表」→ 不按 ESC（ESC 会把面板折叠/弹设置页）。
    #      False = 旧行为（不检查拾取面板，照旧按 ESC）。
    chest_esc_skip_if_pickup_panel_enabled=True,
    give_up_sec=8.0,      # 放弃后的抑制时长（秒）：这段时间不再进交互状态
    # ★★★ 2026-10-03（用户："进室内后就别出门了"）：**大门只在撤离时开** ★★★
    #   真机观察：脚本把角色从大门又跑出室外，前面走的路全白走。
    #   用户澄清（2026-10-03）：大门 = **进出各开一次**、室内部分空间的门要**手动交互开**
    #   ⇒ 门本身不是"重复空转"，但**非撤离时不许开大门**（开了就出楼）。
    #   地图上**有大门图标** ⇒ 由 `kind == "gate"` 识别（`core/interact.py` 的门分类）。
    #   撤离时由 `tasks.states._policy()` 同步 `ctx.evacuating` 恢复开门。
    #   ⚠️ **可回退**（D006）：`gate_only_when_evac=False` ⇒ 旧行为（大门随时可开）。
    gate_only_when_evac=True,
    # ★★★ 2026-12-07 b32 P0-1（D006 全部可回退）：**准备房间未进楼前跳过非门 F 徽章** ★★★
    #   现场（`journal_20261207_115303.log` L346-1034）：`entry_node_done=False` 时
    #   Explore 把准备房间 Safebox/Recall 的 `[F]` 徽章 @(1022,393) 当箱子进 Loot →
    #   按 F 打开非容器 UI → 徽章消失 → 留等 ~9.5s 无面板 → `_leave_explore` 按 ESC
    #   关 UI（既不拉黑坐标也不 give_up）→ 0.5s 后徽章重现 → **无限循环**。
    #   开启后：仅当 `GLOBAL_ROUTE.enabled` + `ENTRY_NODE.enabled` 且尚未确认进楼时，
    #   `Explore` 给 `should_engage` 传 `badge=None` —— 门（`kind="gate"` 等）与
    #   `_pickup_open` 面板照常触发 Loot（b21 P0-A 的 gate_f 恢复不受影响），
    #   但准备房间/庭院里的一切非门箱子徽章在本拍被严格忽略。
    #   ⚠️ D006 回退：False = 旧行为（把准备房间徽章也当箱子）。
    explore_skip_chest_before_entry_enabled=True,
    # ★★★ 2026-12-07 b32 P0-1（D006 全部可回退）：**post_wait 空等超时 → 拉黑徽章坐标** ★★★
    #   同上 L346-1034：留等窗口耗尽（徽章消失 + 无「可拾取」面板 + 背包未涨）后
    #   仅按 ESC 交还 Explore，没有 `blacklist_chest`/`give_up` ⇒ 退出 0.5s 即重入。
    #   开启后：该出口先 `_leave_explore`（ESC/拾取确认/折叠展开全部照旧生效），
    #   只有**确实无拾取**（未见证面板、背包未涨、未按 H 展开留 Loot）时才拉黑坐标 +
    #   按 `loot_give_up_on_timeout_enabled` 决定是否 `give_up(now)`。
    #   ⚠️ D006 回退：False = 旧行为（超时退出只按 ESC，不拉黑、不 give_up）。
    chest_post_wait_timeout_blacklist_enabled=True,
    # ★★★ 2026-12-12 TODO-1212（D006 可回退）：贴身紫箱无 [F]/可拾取 → 后撤/侧移重试。
    #   实战缺陷：角色紧贴紫箱时开箱按钮消失（地图已扫到箱、HUD 却无 [F] 徽章也无
    #   「可拾取」面板），旧 Loot 一拍即交还 Explore，等于直接放弃该箱。
    #   开启后：进 Loot 后若无门/面板/徽章任何提示，先沿当前朝向后撤一小步
    #   （S chest_reposition_retreat_sec），再按贴箱侧 A/D 微调（side_sec）；
    #   每步移动后下一拍重抓帧重检，最多 chest_reposition_max_steps 步；仍无提示 →
    #   记 `chest_no_prompt` 诊断、转下一目标（禁止原地长按 F / 空按后不记诊断）。
    #   ⚠️ D006 回退：chest_reposition_enabled=False ⇒ 逐字节旧行为（无后撤/侧移，
    #   无提示即按原逻辑一拍交还 Explore）。默认值=True = 新机制开启；
    #   旧行为 = 无重试、无后撤、无侧移。
    chest_reposition_enabled=True,
    chest_reposition_max_steps=3,       # 后撤+侧移最多移动步数（后撤 1 步 + 两侧各 1 步）；<=0 关闭
    chest_reposition_retreat_sec=0.35,  # 后撤（S）按住秒数
    chest_reposition_side_sec=0.2,      # 侧移（A/D）按住秒数
    # ★ 2026-12-16 b39（D006 可回退）：退出 Loot 时若真帧直接出现「取消 ESC」且无拾取项则强制按 ESC
    chest_cancel_esc_prompt_override_enabled=True,
)

# ---------- 游戏设置页误触识别与 ESC 退出（220447，D006 可回退） ----------
# 220447 真机复盘：Explore 中偶发误开游戏设置页（「退出战斗 / 退出游戏 / 脱离卡点」），
# 角色被锁在设置页里空转。`core.hud.SettingsPageReader` 双锚识别后补按一次 ESC。
# D006 回退：esc_on_detect=False ⇒ 不识别、不按 ESC（逐字节回到旧行为）。
SETTINGS = dict(
    esc_on_detect=True,   # False = 关闭设置页自动补按 ESC（旧行为）
    poll_sec=2.0,         # Explore 中检测最小节流间隔（秒）
)

# ---------- 槽1 上方血量识别与 E 技能回血（220447，D006 可回退） ----------
# 220447 真机复盘：槽1 上方血量数字（`core.hud.HpReader`）≤ 阈值时点按一次 E 回血；
# 冷却防连按；开全览地图（画面被遮挡）时跳过检测。
# ★ 2026-12-03 154123 真机：开图期间旧逻辑完全跳过检测，左上角血量 40→15→4→1 全程失明，
#   撤离途中阵亡。用户要求血量 <= 50 及时按 E；开图态用 `core.hud.MapHpReader` 读左上角
#   血量，命中后先关图再按 E（见 map_hp_* 键）。
# D006 回退：enabled=False ⇒ 不识别血量、不按 E（逐字节回到旧行为）。
HEAL = dict(
    enabled=True,         # False = 关闭血量识别与自动按 E 回血
    hp_threshold=50,      # 血量 <= 该值触发点按一次 E 回血（154123 用户口径：50 就要回）
    poll_sec=1.5,         # Explore 中检测最小节流间隔（秒）
    cooldown_sec=15.0,    # 两次按 E 回血之间的冷却（秒，防连按）
    # ★ 2026-12-03 154123（D006 可回退）：开全览图期间用 MapHpReader 读左上角血量；
    #   False = 关闭开图左上角监测，退回仅关图检测（逐字节旧行为）。
    map_hp_enabled=True,
    map_hp_poll_sec=2.5,              # 开图 NAV_WALK 期间左上角血量 OCR 节流间隔（秒）
    map_hp_heal_wait_sec=0.6,         # 关图按 E 后等待技能生效的短停时长（秒）
    map_hp_heal_cd_confirmed_sec=75.0,  # 按 E 后血量上升采用的冷却秒数（匹配游戏 ~90s 技能 CD，防反复开关图）
    map_hp_heal_cd_retry_sec=20.0,    # 按 E 后血量未上升/读不出时的重试冷却秒数（防单次被吞后永久不重试）
    e_cd_reader_enabled=True,          # 识别右下角 E 技能冷却数字，冷却中不再反复关图/按 E（D006 False=旧行为）
    e_cd_box=(1688, 956, 1764, 1028),  # 1920×1080 右下角 E 按钮冷却数字框
)

# ---------- 开局维修物品（`core.lobby.LobbyRepair`）----------
# 用户 2026-09-27 15:47 的原话流程：「点击背包 - 维修全部 - 确认 - 点左上角返回」。
# 全链**先 OCR 认出界面才点**，认不出一个点击都不发（D008 不盲点）。
# ⚠️ 维修是**阻塞**流程（全屏 OCR 1.7s × 多步，实测约 10~30s）—— 大厅阶段没有实时性
#    要求，所以放在 `Prepare.update()` 里同步跑是安全的；跑完那一拍不点按钮，下一拍再点。
# ⚠️ 金额每局不同 → `max_spend=None`（不设限，用户 2026-09-27 18:0x 明确要求）。
REPAIR = dict(
    enabled=True,         # 关掉 = 跳过维修，直接点「开始推演」
    max_spend=None,       # 墨迹花费上限；None = 不设限（弹窗上是多少就修多少）
    timeout=90.0,         # 整条链的兜底超时（秒）—— 超了就放弃（返回大厅由下一拍接手）
    # 失败证据帧落盘目录（相对 IDV-auto 根）；None = 不存
    evid_dir="logs/lobby_repair",
)

# ---------- 导航决策层（`core.nav.NavBrain`）----------
# ★ 取代 `Explore._do_search` 的**盲扫**（转圈+乱走）：改成"开地图 → 看我在哪/箱子在哪
#   → 决定往哪走"。核心是**自校准**：不依赖（尚未落地的）朝向判据，而是
#   "走一小步 → 再开图看玩家标记往哪动了" → 直接测出"前进键在地图上的方向"。
# ⚠️ 地图读数（`hud.MapReader`）是**新机制**，首次真机使用前必须先跑 `tools/nav_probe.py`
#    标定（每次开图是否稳定读到 player/chests）—— 见项目铁律"拿到样本前不许凭猜写判据"。
#
# ★★★ 2026-10-01 **`MAP_VIEW_MYPOS_GATE`：视图门总开关（D006 灰度，当前 False）** ★★★
#   背景：`MapReader.read()` 曾有个回归让 `out["player"]` **恒为 None**
#     （`blobs = self._gold_blobs(img)` 顶掉了赋值；HEAD 里该行是**在**的）。
#     修好之后，"能读到 player"的分支**首次**会在真机上被走到，而下游
#     `entry_node` / `node_nav` / `nav` 三条链路**从未跑过那些分支**。
#   同时实测确认：**全览视图也画玩家标记**（只是约 0.4×，area 60~340 vs 我的位置 400~1400），
#     旧注释"全览不画玩家"是错的。但全览那段面积带的**假阳率尚未标定**
#     （手头没有"全览且人不在关卡"的帧）⇒ 拿全览盘心去寻路/判进楼**有假阳风险**。
#   本开关 = "是否只认 `view == 'myloc'` 的盘心"：
#     False（**当前默认**）→ 修 bug 但**不新增约束**，三条链路按老样子跑；
#     True              → 只认「我的位置」视图（更严，**待真机灰度后再开**）。
#   ⚠️ 打开前必须做：真机跑一局，确认 `player` 读数稳定可靠（`tools/nav_probe.py`）。
#   ⚠️ 改这一处即可，三个模块都读它（避免各写一份而漏改）。
MAP_VIEW_MYPOS_GATE = False

NAV = dict(
    # ★ 2026-09-29 **开闸**（D006 灰度纪律：数据源已真机验证通过）。
    #   本局实拍 `logs/nav_probe_20260929-095336.json`（关在卡片内、人已在关卡里）：
    #     闸 found 1/1 ｜ **player=[1079,487]** ｜ **宝箱 1 个 [[1453,748]]** ｜ 暖棕房 4
    #   人工复核存帧 `logs/nav_probe/nav_01_found1.png`：金色光晕=玩家、淡紫小箱=大宝箱，
    #   与读数逐像素吻合 ⇒ `MapReader` 的输出**可直接驱动决策**。
    #   ⚠️ 可回退开关：改回 False 即恢复纯盲扫（一个字节都不变）。
    enabled=True,
    open_key="g",         # 开/关地图的键（实测：G 是**开关**，开图时人物照样能走）
    open_wait=0.8,        # 按 G 后等地图画完的时长（秒）—— 动画/淡入
    sample_min_gap=4.0,   # 两次采样之间至少隔这么久（秒）—— 开图会遮视野，别太频繁
    # ★★ 2026-09-30 **零靶自适应冷却**（真机实锤，`logs/run.log` 00:46:52~00:47:26）：
    #   34 秒里开了 **8 次图**（每 4 秒一次、每次开+关 2~3 秒），**每次都是「宝箱图标 0」**
    #   ⇒ 全白开；更糟的是**开图把 `_do_search` 的拍数切成碎片** ⇒ 那一局
    #     `寻路扫描` **44 次** : `寻路前进` **3 次**，角色**原地转圈、钻进死角（用户："被石头卡住"）**。
    #   根因：地图上的宝箱图标**要先探索到才显示**（鸡生蛋），未探索区域必然读到 0。
    #   ⇒ 连续 `zero_cool_after` 次零靶 → **冷却 `zero_cool_sec` 秒完全不开图**，时间全给走路。
    #   ⚠️ **可回退**：`zero_cool_after=0` → 永不冷却（旧行为一个字节不变，D006）。
    zero_cool_after=3,    # 连续几次"零靶"开始冷却
    zero_cool_sec=45.0,   # 冷却时长（秒·基准）
    # ★★ 2026-10-01（用户反馈"室外那段路还是一顿一顿"）：
    #   零靶冷却**指数退避**：45 → 90 → 180 → 360s 封顶；**读到靶复位回 45s**。
    #   为什么：室外未探索区域必然空读数，固定 45s 会永远循环「开3次→冷却→再开」，
    #   5 秒一次开关图，每轮都打断 W 长按 ⇒ 顿挫感换了个形式还在。
    #   ⚠️ **可回退**：`zero_cool_backoff=False` → 固定 45s（旧行为，D006）。
    zero_cool_backoff=True,
    calib_move_ticks=12,  # 自校准"走一小步"的时长（帧 @22.5Hz ≈0.53s）
    walk_ticks=45,        # 朝目标前进一段的时长（帧 ≈2.0s）
    arrive_px=45,         # 地图上离目标这么近就算到了（像素）—— 地图缩放下的经验值，待标
    max_steps=8,          # 单次导航最多迭代几步，超了交还 Explore（防卡死）
    turn_gain=0.35,       # 依据"走一步看位移"算出的转角 → 转过去（1.0 = 一次转到位）
    # ---------- 「我的位置」按钮：★ 2026-09-29 **再次推翻**，这次**打开**它 ----------
    # ⚠️ 这段注释被推翻过两次，别再只凭一次实验就下结论（项目教训 #13：**负结果先看有没有被污染**）。
    #   ① 第一次误判："必须点它才读得到 player，且只认图标、点文字无效"
    #      —— **污染源**：那次点击时**角色还没进关卡**，地图上根本没玩家标记，
    #        点哪颗按钮都不会有变化 ⇒ 无效实验。
    #   ② 第二次误判（反过来）："G 打开的视图本来就是「我的位置」，不需要切换"
    #      —— 只在**一次**进关卡后测过（player 2/2），样本太少。
    #   ③ ★ 本次真机（2026-09-29 下午，`tools/evac_probe.py`）拿到**同一个活局里
    #      「两种视图都出现过」**的成对证据：
    #        `logs/evac_probe/map_00.png` = **「我的位置」**：金黄像素 **585**、
    #            玩家圆盘面积 518 @(1081,469) → `MapReader.player` 读得到；
    #        `logs/evac_probe/tl_02.png` = **「全览」**：金黄像素 **0**
    #            → **地图上真的不画玩家**（不是被 `min_area=400` 滤掉，是像素为 0）。
    #      而 `MAP_OPEN_GATE`（右下按钮组模板）对**两种视图都给 1.000**，分不出视图。
    #      ⇒ 地图一旦停在「全览」，`NavBrain` 就**永远**读不到 player → 误判"人没进关卡"
    #        → `BREAKOUT` 瞎走 → 撞进死角（用户："卡在门的边缘，在那个角度进不去"）。
    #   ④ 本次修的**主因**其实是"开图/关图没闭环"（见 `core/nav.py::_wait_map`），
    #      但视图这条是**独立的第二刀**，所以一并打开。
    #   ⚠️ 落点来源（**2026-10-02 已修正**）：原值 (1819,1035) 是对这帧做 OCR（`OCR_PANEL`）
    #      取「我的位置」**文字框**（x 1754..1885 / y 1018..1052）中心得的 ——
    #      **和「全览」一样踩了"点文字不生效"的坑**。真机双向实测（`tools/probe_view_btn.py
    #      --cycle 2`）证明：点**图标** (1820,980) 才真的切到「我的位置」（帧变为 B 态，
    #      与初始帧差 18205px，且两次点击**逐像素完全相同**＝可复现）；文字中心不生效。
    #      ⇒ 改为图标中心 (1820,980)，与 `MAP_UI["my_location"]` 同源同值。
    #   ⚠️ **失效代价有界**：点不动 → `player` 仍为 None → 走的是**和以前一样的**
    #      「miss → BREAKOUT」老路径，不会更坏。所以这一刀是**只赚不赔**。
    #   ⚠️ **仍需一次活局复核"点了到底切没切"**（真机在关卡里、地图停在「全览」时测）。
    mypos_icon=(1820, 980),
    view_wait=0.6,        # 切视图后等重绘（秒）
    # ---------- 穿门（出不了出生/准备房间时的主动脱离）----------
    # ★ 背景（2026-09-29 两局真机）：`LobbyWait` 靠 OCR `in_raid` 判"已进局"，
    #   但**出生/准备房间也有局内 HUD** → 误判 → 角色其实还在封闭小房间里，
    #   Explore 盲扫只能在里面打转（300s 卡住 9~20 次、探索目标 0/15000、Loot 0 次）。
    #   判据：**地图上有没有玩家标记**（准备/等候房间没有地图坐标，不画玩家）。
    breakout_ticks=55,    # 每轮直走几拍（≈2.4s @22.5Hz）；撞墙会提前转
    breakout_rounds=6,    # 最多走几轮（每轮走完回 IDLE 重开图确认）
    stuck_th=2.5,         # 撞墙判据：64x48 灰度帧差低于此值 ⇒ 判定撞墙（同 Explore）
    stuck_after=20,       # 起步宽限拍数（≈0.9s）：刚走 1 拍画面还没变化，别当撞墙
    stuck_cd=30,          # "撞墙转向"后的冷却拍数（≈1.3s）—— 画面静止时帧差也≈0，
                          #   不加冷却会在加载/卡死时**疯狂转圈**
    close_wait=0.35,      # 关图后等画面恢复（秒）—— **关了必须重抓帧**，否则 HUD 判据读到地图
    # 关图的**兜底键**：连按两次 G 仍关不掉 → 改按 ESC。
    # ★ 依据：地图界面**右上角那个 X 旁边就写着 ESC**（`logs/evac_probe/map_00.png`），
    #   且 `IDV_KEYS["cancel"]="esc"`、`SCANCODE["esc"]=1` 都在表里。
    #   为什么要兜底：G 一旦被吞（动画期/焦点），"地图开着 + 我们在拖动"就是
    #   用户看到的「一直划到地图最左边」。宁可多一条通道，也不要永久卡在地图上。
    close_key_fallback="esc",
    # ---------- ★★ 位移测量来源（2026-10-01 修「室内零产出」的根因）----------
    # 病（真机第 10 局 `logs/_f10.log` 实锤）：`NavBrain` 一直用**玩家标记的屏幕位移 ΔP**
    #   当"我走了多远"，而**室内「我的位置」地图是「相机跟随玩家」的滚动视图** ——
    #   玩家标记被钉在屏幕固定处（同局三帧恒为 (1087,540)），ΔP **恒为 0**
    #   ⇒ 6 次采样里 5 次误判「位移≈0（卡住或贴墙）」→ 退回随机盲扫 → 室内产出 0、结果迷失。
    # 证据（三重独立测量，原始数字见 `logs/_diag_indoor_root_cause.json`）：
    #   ① **相位相关**测同局三帧的内容平移 = (+47.7,-32.5) → (+108.4,-133.6)，
    #      与**暖棕房间框**位移 (+47,-34) → (+109,-134) **逐像素吻合**；
    #      0→2 帧累积一致性 **0.0px**；平移对齐后残差 1.73 vs 不对齐 3.68（对齐确实更优）。
    #   ② **ECC** 给欧氏旋转 **-0.19°**、仿射缩放 x1.0031/y0.9966
    #      ⇒ 室内视图**不旋转、不缩放** ⇒ 纯平移模型成立，相位相关是正确的估计器。
    #   ③ **室外对照**（`logs/wasd_map_gt/03_cal_w→05_cal_a`）：内容平移 **(0,0)**
    #      而 ΔP = **(-64,-91)** ⇒ 室外**视窗固定、ΔP 有效**。
    #   ⇒ 结论：**室内外是两种不同视图语义**，两个信号**互补**：
    #        · 相机跟随（未顶到地图边界）→ 内容位移有效、ΔP≈0
    #        · 视窗固定（室外 / 顶到地图边界）→ ΔP 有效、内容位移≈0
    #      「取模长较大者」这条融合规则在两种情形下都自动选中对的那个，
    #      且**两个都≈0 时**正确地判成"真的没走动"（真卡住仍能抓到，不伪报）。
    # ⚠️ **可回退**（D006）：`shift_source="delta_p"` ⇒ 逐字节回到改动前的行为。
    #   "auto"（默认）/ "delta_p"（只用玩家标记）/ "content"（只用内容位移，诊断用）。
    shift_source="auto",
    # 相位相关的**置信下限**：低于它认为这一对面板不足以估位移 → 退回 ΔP。
    #   ⚠️ 实测有效样本的 resp 落在 **0.44~0.59**（含"内容完全不动"的 0.587），
    #     所以这个门槛只能滤掉彻底退化的情形（纯黑/无纹理），**不要**当成强判据 ——
    #     真正的判据是"两个来源谁模长大"（见 `core/nav.py::fuse_shift`）。
    content_min_resp=0.20,
    # 单次位移的**物理上限**（像素）：超过它认为是相位相关的假峰，丢弃。
    #   实测室内三帧最大 172px；给到 500 留足余量，同时挡住乱跳的假峰。
    content_max_px=500.0,
    # ---------- ★★★ 不可达靶拉黑（2026-10-01）----------
    # 病（`logs/_f11.log` 12:04:44~12:06:25，≈100 秒同一个死循环）：
    #   开图 → `目标(1136,537)·room 距离 50px` → 朝目标前进 → `位移≈0（卡住或贴墙）`
    #   → 退回盲扫 → 盲扫走回同一处 → 看门狗 L1/L2/L3（**32 次**）→ 再开图 → **同一个靶**
    #   关键读数：这 100 秒里 `寻路前进` **2 次** vs `跟线` **180 次**、`僵死触发` **32 次**；
    #   靶中心在 (1081,607)~(1136,537) 之间游走（同一个暖棕房间块的 bbox 中心随块形状变），
    #   距离恒在 50~76px，**从未进入 `arrive_px=45`**。
    #
    # ⚠️ 为什么"只靠地图识别"救不了这个卡点（离线实测，见 `docs/p2_map_recognition_verdict.md`）：
    #   ① frame_00170 面板 y=481 行逐像素：房间地板 x546~687 / 亮描边 x687~696 /
    #      走廊 x700~800 —— 玩家与靶**同在这个暖棕块内**，直线穿越的非可走像素 **= 0**；
    #   ② 扫 (V上限 × 闭运算核) 80 组参数 × 32 帧，`blocked` **恒为 0**
    #      ⇒ 不是阈值/核没调好，是**游戏地图根本没画那根栅栏**；
    #   ③ 世界帧 frame_00174 显示角色站在**二楼木栏杆平台**上 ⇒ 真障碍 =
    #      ①场景栏杆（地图不画）+ ②楼层高差（2D 俯视投影表达不了）。
    #   ⇒ 唯一有效判据是**行为证据**（不依赖障碍是否在地图上可见）。
    #
    # 回退口径（D006）：`fail_block_after=0` ⇒ `is_blocked` 恒 False、一条都不拉黑，
    #   `_pick_target` 行为与改动前**逐字节相同**。
    fail_block_after=2,       # 连续几次"位移≈0"（走一段却没动）就把这一带的靶拉黑
                              #   ⚠️ 不第 1 次就拉黑：单次可能是淡入/被挡/无纹理的偶发，
                              #      拉太快会把**能走到的靶**误拉黑（退化成只剩盲扫）
    fail_block_px=90.0,       # "同一处"的距离容差（px）—— 靶中心在同一块内游走 ±40px，
                              #   容差必须大于它，否则一个都拉不掉
    fail_block_sec=90.0,      # 拉黑有效期（秒）；到期自动重新可选（别永久废弃一片区域）
    fail_block_max=12,        # 名单上限；满了丢最早过期的那条（防无限增长）
)


# ---------- ★★★ 夜视仪（Alt）：进楼后自动开一次（`core/nightvision.py`）----------
# 需求源头（用户 2026-10-01 真机原话）：
#   「……问题在于卡在了一个房间的栅栏处，不能只靠地图雷达，也要靠地图识别才行，
#     **而且夜视仪没有打开**」
#
# 离线复核：**不是"没生效"，是整条链根本不存在**。全仓扫 `.py`（`logs/_grep_nv.py`）
#   找夜视仪 / `alt`，只有三类命中，**没有一个在局内**：
#     core/input.py:104   `IDV_KEYS["torch"] = "alt"`   ← 键位表（没人用）
#     core/hud.py:1763    `class NightVisionReader`     ← 只读判据
#     tools/selftest.py   `test_night_vision`           ← 只跑 `pngshots/` 样本
#   `logs/_f11.log` 里 `alt` / `夜视` **零命中**；`Explore._arm_weapon` 只按了 `4`。
#
# 判据沿用 `hud.NightVisionReader`（已标定，**别自己另发明阈值**）：
#   ① 夜视仪是**只作用于 3D 世界**的全屏色调增益，不透明 HUD 一个像素都不变
#      ⇒ 判据只能取世界区，且能用 HUD 白字当光度基准除掉采集增益漂移；
#   ② **单帧判定不了**（亮场景关灯 ≈ 暗场景开灯，信息论上不可分）
#      ⇒ 唯一可靠判据 = **按 Alt 前后的相对变化**（实测 ×1.303，阈值 `NV_RATIO_ON=1.12`）。
#   ⚠️ 归因保护（`tools/selftest.py:2577` 记过这个坑）：**开嗅盒也让世界区变亮**
#      （实测 ×1.14 ≥ 阈值）⇒ 采样窗口内嗅盒状态一变就不下结论。见 `plan_enable`。
#
# 触发时机（用户指定）：「**进楼后（首次 indoor 判定成立）立即开一次，之后不再动**」。
#   `indoor` 由 `tasks/states.py::Explore` 给：`ENTRY_NODE["enabled"]=True` 时用
#   `ctx.entry_node_done`（= 项目里唯一"已独立确认进楼"的信号，定义就是"开图已经不是
#   室外那张图"，语义与 indoor 判定完全重合）；关掉时退化成"进局即开"（刻意，
#   注释里写明，不是漏判）。
#   ⚠️ **不做**"按世界亮度判暗了才开"：单帧亮度已证不可分，且没有真机样本能定
#      "多暗算暗"⇒ 按 D018（薄样本的空档可能是巧合）先不做。
# ⚠️ **可回退**（D006）：`enabled=False` ⇒ `Explore` 一次都不调它，一个字节都不变。
NIGHT_VISION = dict(
    enabled=True,
    key="alt",          # 键位三处一致：`core/input.py:104` torch="alt"、
                        #   `hud.py:1557` 槽位注释「alt = 夜视仪」、`core/sniff.py:48`
    settle=0.45,        # 按完 alt 之后等画面重绘（秒）—— 全屏色调曲线要几帧才铺满
    sample_n=5,         # 每次采样抓几帧取中位（`NightVisionReader.sample` 口径）
                        #   ⚠️ 别调到 1：本判据余量只有 ~2.6×（×1.303 vs 阈值 1.12），
                        #      单帧会被淡入/火焰闪烁污染
    max_try=3,          # 有界重试；用尽**诚实停用**（绝不改成"假设它开了"）
    retry_sec=3.0,      # 两次尝试之间至少隔这么久（别连环按 alt —— 它是 toggle）
)


# ---------- 节点式地图导航（`core/node_nav.MapWalker`）----------
# ★★★ 2026-09-30 用户指定的**新架构方向**（需求源头，原话）：
#   「我明白了，这样，我们做**节点式的程序**，现在这段**从准备房间（无雷达）走到室外，
#     再走到建筑物内**的**单独做一个节点**，这样就不会受什么指引线、什么宝箱影响，
#     而且**室外是没有怪物的**，不用担心」
#   「不能纯靠盲走，**就用地图走**，**可以开着地图操纵 WASD 移动角色**
#     （只是**打开地图时不能移动视角**），也就是说只要**雷达没有卡死**，
#     理论上来说**一次就能走到门**」
#
# ── 为什么它比旧的"开图→关图→盲走→再开图"强（真机实锤）──────────────
# `Explore._do_search` 的旧模型是**盲扫**：原地转 120px ×N → 走一段，
# **不看位置**、只靠画面帧差判"动了没"。真机后果（`logs/run.log` 00:16~00:19）：
# `寻路扫描` **44 次** vs `寻路前进` **3 次**、`僵死` 7 次、背包峰值 0 ——
# 角色**原地打转、钻进死角**（用户："卡在室外的石头旁"，帧 `logs/_now5.png`）。
# ⇒ 新模型换成**绝对位置闭环**：地图上读得到"我在哪"，误差每拍可测、可缩小。
#
# ── 本班真机验证（证据目录 `logs/wasd_map_gt/`，含 README）────────────
# ① **地图开着按 WASD 角色真的会移动** ✔（准备房间 `player=None` → 开图连按 W 12s
#    → `player=(908,557)` 出现，真的走出了准备房间；推翻了我"按键会被 UI 吃掉"的担心）
# ② **WASD → 地图位移 = 世界轴固定映射**（不是相对视角）：
#      W→x+ / S→x− / A→y− / D→y+   （地图 y 向下为正）
#    ⚠️ 与用户原话「**地图是从左到右的，一路按 W 直走就能到**」完全吻合。
# ③ **闭环可行**：184px → 7px，**6 步收敛**（`logs/nav_probe/node_poc_end.png`）。
# ④ **地图布局固定**：三帧两两 NCC = 0.936~0.990 ⇒ 地标可当绝对参考。
#
# ⚠️ **可回退**：`enabled=False` → 本模块不被调用，旧盲扫路径一个字节不变（D006）。
NODE_NAV = dict(
    enabled=True,
    # ★★ 2026-10-01（用户真机反馈"室外走一步停一步"）：**行进间复读**。
    #   旧行为（False）= 每步「按住 0.8s → 松 → 等 0.35s → 读图 → 再按」，
    #   W 占空比仅 ~45% ⇒ 一顿一顿。True = **按住不松**，每拍复读地图、
    #   方向不变就继续按，方向变了才换键（精度不降，按键不中断）。
    #   ⚠️ **可回退**：`continuous=False` → 旧行为一字不变（D006）。
    continuous=True,
    # 到位判据：地图上离目标这么近就算到了（像素）。
    #   实测依据：每步位移 ≈39px（2.5s），取 40 ≈ "一步之内"；POC 实测收敛到 7px。
    arrive_px=40.0,
    # 死区：**单轴**误差小于它就**不按键**（避免在目标附近左右横跳）。
    #   25 是实测收敛值（与 arrive_px=40 配合：对角线时由 arrive_px 兜住）。
    dead_px=25.0,
    step_sec=1.2,          # 每拍按住方向键的时长（秒）—— 实测 1.2s 约走 39px
    settle_sec=0.35,       # 松键后等画面稳定再复读（防读到"上一帧的玩家位置"）
    max_steps=24,          # 单次走位最多几拍（超了交还调用方，防卡死）
    max_miss=3,            # 连续几次读不到玩家标记就放弃（"雷达没画出来"）
    # ---- 卡死判据（用户前提是"**雷达没有卡死**"，所以要能发现它卡了）----
    stuck_steps=4,         # 连续几拍位置没变 → 判"被挡住 / 雷达卡死"
    stuck_px=3.0,          # "位置没变"的像素容差
    sidestep_sec=1.0,      # 走不动时**垂直方向侧移一步**绕障的时长（秒）
    max_sec=90.0,          # 整段兜底超时（秒）—— 任何情况都不会无限走
    # WASD → 地图轴 的映射（**标定值，别乱改**；换分辨率/改键位才需重标）
    key_map=dict(x_pos="w", x_neg="s", y_neg="a", y_pos="d"),
)

# 节点 1：用户已确认 ASK2 的 4（右上方墙角入口）。黄色框中心不是可走点。
# 以下点取自 01_prep_no_player 真彩原图，实际目标每拍经双锚平移校正。
# 路线和末段控制参数是待真机验收方案，不是已完成的标定结论。
#
# ⚠️⚠️ **2026-09-30 昼（E 班）先关过一次闸，同日补完出口边后又开回来**。
#   关的原因**不是我猜的**，是用可执行实验跑出来的**硬死锁**
#   （`logs/_mapref/verify_entry_exit.py`；那条记录留在下面，别删 —— 它是本次修复的成因）：
#     `ctx.entry_node_done` 当时**没有任何地方写 True** ——
#       `Prepare.enter` 只写 False、`Explore.update` / `EntryNodeState.update` **只读**；
#       本该置位的 `core.entry_verify.EntryVerifier` 自称"不写 entry_node_done"，
#       且**没有任何实例化点**（孤儿模块）。
#     而 `EntryNodeState.update` 当时末尾是**无条件 `return None`**，
#       唯一出边 = "下一拍 entry_node_done 为真" ⇒ **环路无出口**。
#     实测：门交互完成（await_confirmation）与节点失败（failed）两条路径，
#       各跑 25 拍，轨迹都是 `EntryNode` 一条直线，`abort` **零次**。
#   ⇒ 当时开闸（True）会让出准备房间后**永久停在 EntryNode**：Explore 的探索/开箱/跟线
#     一次都不跑、背包恒为 0、撤离链不可达 ⇒ **产出归零**，正好打穿主线。所以先关回 False。
#
#   ★★ 同日**补完出口边后重新开闸**（用户：「先补完首入楼节点再跑」）。补的三件事：
#     ① `EntryNodeState._verify_tick` —— 门交互完成后**真的写** `ctx.entry_node_done=True`：
#        自己开图 → `EntryVerifier` 两帧独立确认（本人玩家标记 + 导航至出口按钮）→ 关图复读；
#     ② `EntryNodeState._fail_or_retry` —— **失败出边**：有界重试（`MAX_FAIL=2`）→
#        超限**交还 Explore**（绝不永久停在节点）；
#     ③ 回归：`tools/selftest.py::[48]` 的动态钉子 + `tools/test_entry_fsm.py` 的
#        `test_entry_node_failure_*` / `test_entry_node_verifies_and_completes`。
#   ⚠️ **进楼判据（用户 2026-09-30 原话，这是验收标准）**：
#     「**按下交互键转一圈即可认为进入建筑物，并且打开地图已经不是室外地图。**」
#     ⇒ 两条**都要**成立：① 门进度环完成；② 开图后**不再是室外那张图**。
#   ⚠️ **真机跑之前请记住回退开关**：`main.py run --entry-node off` 一行回退到关闸行为，
#     不必改代码、不必重跑回归。节点在真机上**一次都没跑过**，现场随时可能要退
#     （`--stop-after-entry` 可以只跑这一段就收工，省局）。
ENTRY_NODE = dict(
    enabled=True,
    landmark_roi=(590, 130, 1660, 940),  # 右墙会移出 MAP_PANEL，单独扩大地标区
    #   ★★★ 2026-09-30 真机（第 6 局）后新增：**允许"唯一性达标"的锚单独定位**。
    #     事故形状（`logs/_f7_frames/`，**同一次开图**连续 19 帧，双锚 offset 恒定）：
    #       帧 43 player x=1414 → 右墙 0.977 ✅ 喷泉 0.951 ✅
    #       帧 44 player x=1454 → 右墙 0.949 ✅
    #       帧 45 player x=**1490** → 右墙 **0.548 ❌**（喷泉仍 0.951 ✅）
    #     截图证实：玩家黄盘 + 视野扇形**正压在右墙双门形上** —— 锚被自己挡住。
    #     而门外点就在那个方向上 ⇒ **越靠近门，右墙锚必然被遮挡**（结构性，不是偶发）。
    #     ⚠️ 但 `read()` 在第一个不达标锚处短路 ⇒ **活着的喷泉锚根本没人问**
    #        ⇒ 逼近 3 次全部 `steps=0`「同帧地标无法定位目标（零移动）」。
    #     ⚠️ 也别用 pin 兜：`_close()` 关图时必须清 pin（视窗平移发生在两次开图之间），
    #        而逼近必须"关图读提示 → 开图定位"来回切 ⇒ 每次都是新开图，pin 用不上。
    #
    #   ⇒ 修法 = **不短路 + 单锚唯一性闸**：判据取 `margin = 峰值 − 次峰`（次峰屏蔽
    #     峰邻域 ±12px）。为什么是它而不是"分数高"：帧 45 右墙锚**分低但峰位对**
    #     （argmax 仍是 (104,34)，与活锚一致）—— "分低"与"位置错"是两件事。
    #     实测（`logs/_mapref/diag_anchor_margin.py`，正样本 19 帧 + 负样本 40 帧）：
    #       喷泉上弧   正 [0.477,0.477]（跨帧恒定） ｜ 负 [0.000,0.028] ⇒ **完全不重叠**
    #       右墙双门形 正 [0.046,0.315]            ｜ 负 [0.000,0.052] ⇒ **重叠，禁用**
    #     ⇒ `solo_margin` **逐个锚**授权，只给余量足够的喷泉锚；右墙锚**明确不给**
    #       （它一旦被遮挡，既没分数也没唯一性 ⇒ 本帧就是不可信，只能靠活锚）。
    #     ⚠️ 单锚定位仍是**本帧算出来的**（不是沿用旧值）⇒ 不违反"不得按单个锚猜目标"
    #        的原意，只是把"证据"从"分数"换成了更强的"峰的唯一性"。
    #     ⚠️ `solo_anchor_enabled=False` ⇒ 逐字节恢复"第一个不达标锚处短路"（D006）。
    anchors=(
        dict(name="右墙双门形", template="templates/map_outdoor_rightwall_pair.png",
             base_xy=(1385, 410), threshold=0.90),
        # 只取右上弧，避开 POC 中玩家扇形遮住圆环左侧的已知样本。
        # `solo_margin`：被别的锚拖累时，允许它**单独**定位所需的最小"峰−次峰"。
        dict(name="喷泉上弧定位锚", template="templates/map_outdoor_fountain.png",
             base_xy=(1130, 370), threshold=0.87, solo_margin=0.30),
        # ★ 2026-11-27 用户确认：真机入口帧喷泉锚响应 0.884，旧 0.90 会误判
        #   “同帧入口定位失败”并让 EntryNode 两连败、GlobalRoute 不接管。
        #   0.87 仍高于该帧负样本（<0.70），先按此放宽；若要回退改回 0.90。
    ),
    anchor_agree_px=3.0,
    solo_anchor_enabled=True,
    # ★★★ 2026-12-19（b42，D006 可回退）：室外改「**以地图为参考**」的相对定位 ★★★
    #   背景（用户拍板）：圣诞版本更新后室外**地图**换成雪天特供版，喷泉/右墙这些
    #   **地图装饰**全变了 ⇒ 模板锚整局读不到（12-19 真机 `journal_20261219_120319.log`
    #   50 次锚读数 0.463/0.468/0.482/0.837，**全部** < 喷泉锚阈值 0.870；
    #   `右墙双门形` 一次都没进失败原因，但它没有 `solo_margin` 授权、
    #   证据链不允许单锚定位 ⇒ 整局 `同帧入口定位失败`）。
    #   ⇒ 室外**不再以场景（地图装饰）为参考**，改以**地图本身**为参考：
    #     地图上的**玩家标记**（`MapReader` 读出的黄盘）是唯一与装饰无关的稳定读数，
    #     而室外航线本来就是**一条直线**（y≈508 一路向东）⇒ 只要知道"我在哪、
    #     朝哪走"，就不需要任何地标锚。
    #
    #   做法（`core/entry_node.py::_read_offset`）：
    #     · 每次**开图后的首个有效读数**：offset = 玩家屏坐标 −「上一次已知的 base 位置」
    #       （首局 = `map_relative_start_base`；重试/重入沿用上一拍可信 base）；
    #     · **同一次开图内 offset 恒定**（视窗平移只发生在两次开图之间，见
    #       `core/map_landmark.py` 顶部实测）⇒ `base = 屏坐标 − offset` 与既有
    #       航点 / 开口安全带 / 卡死绕障 / 门外逼近 / 门提示**完全同构**，
    #       其余逻辑一行不用改;
    #     · **关图即作废**（`_close` 与逼近段 `walk_to` 结束处清 `_rel_offset`）。
    #   ⚠️ 这不是"盲走"：仍然每拍读地图、仍然闭环、仍然有到位/卡死/绕障/逼近/门提示
    #      全套判据；只是**定位基准**从装饰锚换成了玩家标记。
    #   ⚠️ 已知代价：起点基准是**假定值**（`map_relative_start_base`），真实出门点
    #      偏多少，整套 base 坐标就等量偏多少 —— 每次开图都会把「首读屏坐标 + 基准」
    #      打进日志，真机跑一轮即可用实测值校准。
    #   ⚠️ D006：`map_relative_nav_enabled=False` ⇒ **逐字节**回退到地标锚定位
    #      （`MapLandmarkReader` + pin/solo 证据链原样）。
    map_relative_nav_enabled=True,
    # 节点开始（EnterGate 确认室外后第一次开图）时**假定**的玩家 base 位置。
    #   来由（12-19 真机**三局**各自的首读，反算结果**逐像素一致**）：
    #     第 1 局 12:05:29 首读屏 (777,568)、offset (103,39) ⇒ base (674,529)；
    #              扣标定探针 W(+39,-8)+D(+7,+36) ⇒ 标定起点 P0 = **(628, 501)**；
    #     第 2 局 12:19:03 首读屏 (776,568)、offset (103,39) ⇒ base (673,529)；
    #              扣 W(+37,-8)+D(+8,+36) ⇒ P0 = **(628, 501)**；
    #     第 3 局 12:32:36 首读屏 (775,566)、offset (103.5,40) ⇒ base (671.5,526)；
    #              扣 W(+37,-8)+D(+7,+34) ⇒ P0 = **(627.5, 500)**。
    #   ⇒ 出门点是**确定的**（EnterGate 走位固定），三局 P0 屏坐标全是 (731,540)、
    #     首次开图 offset 全是 (103,39) —— 相对模式首读反推出的平移量与地标锚
    #     当年给的**完全一致**（同一开图内行为不变，只是不再依赖装饰锚）。
    #   ⚠️ 仍属"假定值"：若 EnterGate 走位以后变了，这里要跟着改（每次开图都会把
    #      「首读屏坐标 + 基准」打进日志，真机一轮即可校准）。
    map_relative_start_base=(628.0, 501.0),
    # ★★★ 2026-12-20（b43）：相对定位的「**绝对再对齐**」★★★
    #   病根（app-20261220 真机两局都 fail「迷失」）：b42 的 base 会在**关图期间**过期
    #   （角色被 Explore/FollowLine 兜底带走、门外逼近时关图读门提示），而 `begin()` 在
    #   新实例上又把 base 重置成出门点 (628,501) ⇒ 首读反推出的 offset 整体偏 100px 以上
    #   （真机出现过 (369,137)/(520,39)/(-65,67)/(233,39)…）⇒ 航点与开口安全带全错
    #   ⇒ 角色一路贴墙卡死（绕障 177 次/卡住 44 次/节点失败 9 次）。
    #   改法：每次开图**首读**先问**结构锚**「右墙双门形」。雪天版地图换掉的是喷泉这类
    #   **装饰**，右墙双门这个**结构**仍达标 —— 12-19 与 12-20 的失败原因**永远只报喷泉**，
    #   而 `MapLandmarkReader.read()` 的 `first_fail` 取**配置顺序第一个**不达标的锚
    #   （顺序＝右墙 → 喷泉）⇒ 右墙从未掉过阈值。锚可用 ⇒ offset **绝对**；不可用才回退。
    #   ⚠️ D006：`map_absolute_anchor_enabled=False` ⇒ 相对模式**一个锚都不读**，
    #      逐字节回到 b42（`_read_offset` 日志也是 b42 原句）。
    map_absolute_anchor_enabled=True,
    #   绝对参考用哪个锚（`MapLandmarkReader.probe_anchor(name=...)` 按名字取）。
    map_absolute_anchor_name="右墙双门形",
    #   峰−次峰下限：右墙锚历史上**不给 solo 授权**（实测正样本峰−次峰 [0.046,0.315]、
    #   负样本 [0.000,0.052] 有重叠）⇒ 这里只把它当"视图平移量的**绝对候选**"，而不是
    #   单锚定目标；下限取 0.04（**低于最弱正样本 0.046**，宁可不误杀真峰）。真正的闸是
    #   「响应 ≥ 自己的阈值 0.90」+「反推玩家 base 不越界」。
    map_absolute_anchor_min_margin=0.04,
    #   按绝对锚 offset 反推出来的**玩家 base** 必须落在这个范围内（室外地图 base 坐标），
    #   越界即判假峰（假峰会把玩家推到地图外面去）—— 第二道闸。
    map_player_base_bounds=(300.0, 150.0, 1700.0, 950.0),
    #   视图平移先验：12-19 三局首读**逐像素一致**的 (103,39)；12-20 第 2 局 10 次首读也
    #   全部落在 base y≈501 ⇒ 视窗在同一次开图内固定。base 反推值与它相差超过
    #   `map_view_offset_tol_px` ⇒ 判 base 已漂移、改用先验（锚不可用时的兜底）。
    #   ⚠️ 09-30 实测过"重开图位移 (+103,-18)"，所以先验**只做兜底**、不做唯一依据；
    #      容差取 60px：真机首读与先验的正常差是 18~39px（(121,38)/(142,39)）。
    map_view_offset=(103.0, 39.0),
    map_view_offset_tol_px=60.0,
    # ★★★ 2026-12-25（b58，D006 回退：False 恢复旧「锚不可用+差>tol 就强行套先验」）★★★
    #   事故（真机 journal_20261225_102932.log 10:31:18→10:31:23，第一局）：
    #     走到门外点前 base(1374,504)、屏(1477,543)；开图量视觉后立刻重开图，视图
    #     整体西移 154px，首读屏(1323,540) 反推 offset(-51,36) 本来完全正确；
    #     但「绝对锚不可用（右墙双门形 0.501<0.900）」把它与**首开图**先验 (103,39)
    #     对比差 154>60 ⇒ 误判"基准漂移"、强套先验 ⇒ 玩家 base 被算成 (1220,501)，
    #     离门外点从 21px 变成 191px ⇒ 反复按 w 顶门框/绕障 90s 进不去。
    #   事实上角色关图期间不动，base 反推就是本次开图的真实视窗平移；先验只在
    #   **首开图**（相对 start_base）有效，不能拿来否定后续开图的平移。⇒ True 时
    #   锚不可用就恒用「上次可信 base 反推」；False 回到 b43 旧兜底。
    map_view_offset_prefer_base_inversion=True,
    # ★ 2026-12-20（b43）：绕障「贴开口边缘」时，判据由「动了 ≥`escape_moved_px`」改为
    #   「**朝开口中心推进 ≥`escape_pull_progress_px`**」。真机 12-20：候选沿墙滑动
    #   20~40px 每次都判奏效 → 回走位又撞同一处 → 同点连卡 5 次才 abort。
    #   ⚠️ D006：`escape_pull_progress_enabled=False` ⇒ 逐字节回到 b42。
    escape_pull_progress_enabled=True,
    escape_pull_progress_px=15.0,
    # ★★ 2026-09-30 真机纠正（用户现场原话，别再改回去）：
    #   「哎呀，你跑错门了，跑到右上角那里了，**是右边中间的门才对**！」
    #   「没错，就是那个位置，**中间那个凹进去的就是大门**」
    #   旧值 `(1250,182)` 的 **y=182 在地图上方**（地图 y 向下为正）——
    #   那指的是**右上角外墙上的缺口**，不是建筑物入口。真机实测（14:36）：
    #   节点老老实实走到了那里，然后"等门提示"等不到（**那一带根本没有门**），
    #   两次重试后按有界失败交还 Explore（没伪报进楼 —— 这条判据是对的）。
    #
    # 新值的来由（**量出来的，不是猜的**，`logs/_mapref/analyze_door_area.py`）：
    #   · 右墙厚带 abs x≈1406~1443；门形就在这条带上；
    #   · `x=1435` 列剖面：亮段 y **459~466 / 471~545 / 550~557**
    #     ⇒ 上下两个凸起之间那段**凹陷 = 门本体**，中心 **y≈508**
    #     （用户说的"中间那个凹进去的"正是这里）；
    #   · `x=1360` 列剖面只剩顶墙 `(252,252)` ⇒ 门外西侧那一片是**通的**，
    #     `y=508` 从 x≈1000 一路到墙根都没有遮挡。
    #   ⇒ 门外点取门正西侧 40px：**(1395, 508)**（给 `gate_arrive_px=8` 留余量）。
    gate_outside_base=(1395, 508),
    # 航点：先对齐到门所在的那条横带（y=508），再一路向东到门外点。
    #   ⚠️ 中间点 (1270,508) 是**纠偏用**的：`x≈1273` 处有两条**断开**的竖墙
    #     （y 165~258 与 y 760~910，`struct_map.py` 实测），y=508 这段是通的；
    #     留一个中间点便于"走歪了下一拍就拽回来"。
    #
    # ★★★ 2026-10-01 新增首点 (940,508) —— 修「墙角死循环」（跨帧实测，非推演）★★★
    #   事故形状（`logs/_speed.log` 00:16:03~00:21:37，**同一局重复约 20 轮**）：
    #     卡住4拍 → 绕障 a(0px，被墙) → 绕障 d(+18px 沿墙滑动，被判"奏效")
    #     → 回走位 → 又用**同一个误差向量**朝东撞同一堵墙角 → 净位移≈0 → 再卡4拍 …
    #     最终 `abort 地图行走步数达到上限（步100）`。位置锁死在 base(948,565)。
    #   根因不是"绕障力度不够"，而是**路径在斜插墙角**：
    #     `tools/diag_waypoint_clear.py`（99 帧室外图计数聚合，`MIN_WALL_PX=60`
    #     长核过滤掉喷泉虚线圆环）量出三条硬事实：
    #       · 内墙 base x=966~971，其**开口 y=(458,559)，中心≈509**；
    #       · 旧路径包络 x∈[640,1055] y∈[495,585] **有墙**：x905~909 y561~584
    #         —— 卡死点 (948,565) 正落在这段墙的延长线上，**斜穿必撞**；
    #       · 新路径四段包络（635→905→1055→1270→1400，y 495~520）**全程无墙**。
    #   ⇒ 把"斜穿墙角"换成"**先在墙西侧对齐开口高度，再向东平穿开口**"：
    #       起点 → (940,508) → (1050,508) → (1270,508) → (1395,508)
    #     `(940,508)` 的 6px 邻域在 99 帧里**命中 0 帧**（完全开阔）。
    #   ⚠️ **只新增、不改动**后面三点：(1050,508)/(1270,508)/(1395,508) 是第 7 局
    #      （`cd8d838`）真机跑通过的路径，一个数都不动。
    #   ⚠️ 新点的 y 与 `gate_outside_base[1]`、开口中心 509 **三者同源**（都是 508 一带）
    #      —— 这正是"航线与开口轴线重合"的依据，别单独调其中任何一个。
    #
    # ★★ 2026-10-01（用户）：检查点**两版并存**，A/B 验证后择优。
    #   · `waypoints_base` = **稳定版**（4 点，第 7 局跑通过 + 防墙角死循环，一个数不动）
    #   · `waypoints_slim` = **精简版**（3 检查点，用户指定：铁门中 / 喷泉 / 门口）
    #       —— 去掉 (1270,508) 纯纠偏点、补喷泉点 (1130,508)（喷泉锚 x=1130、开口轴 y=508）；
    #       **保留 (940,508) 首点**（防"墙角死循环"，见上面的跨帧实测）。
    #   · `waypoint_set` = 用哪版："stable"（默认，现行为）｜"slim"（精简版）。
    #   ⚠️ 精简版**尚未真机验证**；若更快且不掉死循环陷阱就转正。
    waypoints_base=((940, 508), (1050, 508), (1270, 508), (1395, 508)),
    waypoints_slim=((940, 508), (1050, 508), (1130, 508), (1395, 508)),
    # ★★★ 2026-12-20（b45，D006 可回退）：**圣诞树绕行 —— 直角三角形路线** ★★★
    #   事故（`journal_20261220_155326.log` 15:55~16:24，用户亲自分身实测）：
    #     雪天版本把喷泉换成了**更大的圣诞树**（连带礼物盒/雪人/马车/路灯），
    #     旧 `waypoints_slim` 第 3 点 **(1130,508) 就在树里** ⇒ 永远到不了
    #     ⇒ 步数烧满 100 / 绕障试满 6 次 → 交还 Explore。
    #   实测（同一份日志的 base 读数，视窗平移已扣）：
    #     · **可走带**：y≈443~494、x 1084~1198 一路向东畅通（15:56:10~15:56:19）；
    #     · **堵点**：(1085,508)→(1130,508) 只走 1.4px；(1198,460)→(1130,508) 绕障 6 次全灭；
    #     · **拟合障碍圆**：圆心 (1150,545)、半径 ≈85 —— 上述可走/堵点全部吻合
    #       （12-11 旧喷泉路线 (1131,513)→(1217,526) 正好穿过圆心：喷泉本来能穿，
    #         换成树才堵）。
    #   ⇒ 路线改成**直角三角形**：
    #       A(1010,508) —(垂直向北)→ B(1010,380) —(斜边)→ 门外点 (1395,508)，直角在 A。
    #     斜边离圆心最近 112.4px（净空 ≈27px），全程走在可走带北侧。
    #   ⚠️ D006 回退：`waypoint_set="slim"`（或 `"stable"`）⇒ 逐字节回到旧路线。
    waypoints_tree=((940, 508), (1010, 508), (1010, 380), (1395, 508)),
    # ★ 树区（障碍圆）声明 —— 只给「到门外点直线无遮挡就跳段」用，不参与走位。
    tree_zone_enabled=True,
    tree_zone_center=(1150.0, 545.0),
    tree_zone_radius=95.0,
    # ★ 「玩家→门外点」连线**不穿过树区** ⇒ 直接跳到最后一个航点。
    #   修的是 15:56:45 那种「节点重入 → 目标跳回起点 → 倒着走回树里」。
    #   `tree_skip_min_x`：人还在内墙西侧（x<1000）时不跳，否则会斜穿内墙。
    tree_zone_skip_enabled=True,
    tree_skip_min_x=1000.0,
    # ★★ 2026-10-02 **slim 转正**（A/B 真机对照，用户定的流程）：
    #   · stable（4 点）：室外段 **70s**（`logs/run_stable.log`）
    #   · slim（喷泉 3 检查点 + 奔跑）：室外段 **51s**（`logs/run_slim.log`）—— **快 27%**
    #     且 0 abort、仅 2 次绕障、4 检查点全中、没掉进 (940,508) 防的那个墙角死循环。
    #   ⇒ `waypoint_set="slim"` 转正；stable 版保留（`waypoints_base` 一数未动），
    #     `waypoint_set="stable"` 一行可回退（D006）。
    #   ★ 2026-12-20（b45）：雪天圣诞树堵死喷泉点 ⇒ 改走 `waypoints_tree` 直角三角形
    #     绕行（见上方 b45 注释）。**回退 = 把这一行改回 `"slim"`**（D006）。
    waypoint_set="tree",
    # ★★ 2026-12-05（b12b，D006 可回退）：**重试/重入航点续跑** —— 修「失败重试把
    #   航点归零 ⇒ 目标跳回走廊起点 ⇒ 白走 400~600px 回头路」。
    #   事故现场（`journal_20261205_174437.log` 17:47:11~17:47:28）：玩家 (1454,578)
    #   连续读不到标记 → 节点失败（第 1/2 次）→ 重开图后点0 目标变成 (837,560)
    #   （= 走廊起点，玩家身后一大截）→ 连按 s / a+s 走了 10 拍再回头，17:48:05
    #   才到门口；17:47:32 起还在 (850,510) 连做 2 次绕障。
    #   根因：`tasks/states.py:3788 _fail_or_retry` 重试时 `controller.begin(
    #   waypoint=ctx.entry_start_waypoint)`（`main.py:242` 一次性 CLI 值，默认 0），
    #   而 `core/entry_node.py:77 begin` 直接 `self.waypoint = int(waypoint)` ⇒ 归零。
    #   开启后：begin 记住上次停下的航点；重开图后的首个有效读帧按**玩家当前地图
    #   坐标（去视窗平移后的 base）**在 `waypoints_base/slim` 上选**最近的前向航点**
    #   （只在「上次航点及之后」里选，不许跳回已走过的段；且要求比回到 0 号航点更近，
    #   当前位置离更后面的航点明显更近时允许跳段）⇒ 不再回头重走。
    #   读不到玩家坐标 ⇒ 用「上次失败前的航点序号」；再拿不到才 0。
    #   ⚠️ 关掉 ⇒ 逐字节回退今天的行为（从 0 重走）。
    resume_nearest_waypoint_on_retry=True,
    arrive_px=25.0,
    # ★★★ 2026-10-03（C+A）修「贴墙角卡死」—— 用户拍板方案 C+A ★★★
    #   事故形状（`logs/_p8.stdout.log` 15:28:2x~15:28:44）：EntryNode 点 1 连续 5 次
    #   卡死在 `base(952,458)`、绕障离不开，节点 2/2 失败 ⇒ 掉进室外盲扫 **13 分钟**。
    #   真因**已 ground truth 直量**（`tools/diag_entry_stuck.py`，`frame_00023`）：
    #     · 屏幕 x=1070 一条**竖直连续 334px** 的实墙（y 204~538）→ base `x≈967, y∈[123,457]`；
    #     · 玩家 `base(952,458)` **贴在墙的下端点**（墙底 457）；
    #     · 与下方「内墙 x=966~971、开口 y=(458,559)、中心≈509」完全吻合，
    #       也与 2026-09-30 的 `base(953,458)`（`core/node_nav.py:167`）是**同一世界点**。
    #   ⇒ 不是"选键错"（本局标定正交 91°、健康），是**向北漂出了开口**：
    #     走到点0 时 base y=491（在开口内）→ 走向点1 途中 y 掉到 424~458 → 撞墙。
    #
    # 【C】首点"到位"还要 **y 落在开口安全带内**，否则不推进点 1（防"没对齐就冲"）。
    #   安全带取开口 (458,559) 的**中段** (470,545)：离两侧边界各留 12~14px 余量，
    #   足以吸收走位漂移（实测漂移可达 30px+，但起点已在中段时不会再滑出去）。
    #   ⚠️ **可回退**（D006）：`gate_align_enabled=False` ⇒ 逐字节旧行为（只看 dist）。
    gate_align_enabled=True,
    gate_align_y=(470.0, 545.0),
    # 【A】卡住绕障时**先朝开口中心拉**，别原地蹭墙。
    #   `escape_pull_y` = 开口中心（= 上方 GAP_MID，两者同源，别单独调）。
    #   `escape_pull_min_px`：偏离超过它才触发"拉"（= 不干扰正常绕障，只管"偏出开口"）。
    #   ⚠️ **可回退**（D006）：`escape_pull_enabled=False` ⇒ 候选顺序回到旧序列。
    escape_pull_enabled=True,
    escape_pull_y=508.5,
    escape_pull_min_px=25.0,
    # ★★ 2026-12-20（b45，D006 可回退）：**开口约束只在开口那一条生效** ★★
    #   事故（`journal_20261220_155326.log` 15:56:20）：角色已经绕到树东北侧
    #   base(1198,460)，`escape_pull` 却判「偏离开口中心 48px」⇒ 候选优先朝 y=508 拉
    #   ⇒ **把角色往圣诞树里拽**，6 个候选全灭。
    #   同理 `gate_align_y` 的「走位过程中 y 软约束」也会把斜边那一段拉回 y≈508
    #   ⇒ 直接横穿树区。
    #   ⇒ 两条约束都加 **x 作用域**：只在**内墙开口那一条**（base x 900~1015）生效。
    #   ⚠️ D006：`escape_pull_zone_enabled=False` / `gate_align_zone_enabled=False`
    #      ⇒ 逐字节回到 b44（不限制作用域）。
    escape_pull_zone_enabled=True,
    escape_pull_zone_x=(900.0, 1015.0),
    gate_align_zone_enabled=True,
    gate_align_zone_x=(900.0, 1015.0),
    # ★★ 2026-10-02（用户判据）：**角色雷达贴着门 = 已到门口，直接交互**。
    #   旧值 8px 要求"雷达几乎压在门外点上"⇒ 永远差一点 ⇒ 触发"等提示→逼近"
    #   循环 3 轮（每轮开图 6 步），全是多余动作。
    #   30px ≈ 雷达圆盘直径量级 —— 贴着门就算到位，交给门提示/F 交互收尾。
    #   ⚠️ **可回退**：改回 8.0 → 旧行为（D006）。
    gate_arrive_px=30.0,
    # ★★★ 2026-12-06（b18，D006 可回退）：**门口视觉判定** ★★★
    #   事故（`journal_20261206_002557.log` 00:29:05~00:29:47）：
    #   点3 到位（玩家 (1476,558) 距目标 25px ≤ gate_arrive_px=30），门提示 4s 不弹 →
    #   旧逻辑连做 3 轮「对点逼近」：目标 base+16n、`door_approach_arrive_px=4`、
    #   `door_approach_sec=0.5`；0.5s 脉冲在门口来回过冲 54px，**永远落不进 4px**
    #   （三轮末端距目标 31.1/28.6/21.6px，日志「走满 6 步仍未到位」×3），
    #   白跑 40 秒，最后按 F 时其实已经贴门。
    #   用户判据（2026-12-06 原话）：「**角色光标紧贴着门中心位置就行，没必要一直
    #   对着门奔跑；打开地图贴着门时检查一遍，关掉地图检查一遍棕色大门的颜色面积
    #   判断远近即可**」。
    #   ⇒ 到位后只做**双检**：① 地图距门外点（已有读数，日志留痕）；
    #     ② 关图后量**棕色大门面积占比**（`core/gate_visual.py`，阈值实测见该文件）：
    #        近 → 最多等 `gate_visual_wait_sec` 就按 F，不再奔跑；
    #        远/中 → 只做 **1 次** 10~16px 的小步，再量一次，仍远才诚实失败。
    #   ⚠️ `gate_visual_enabled=False` ⇒ 逐字节回退旧「3 轮对点逼近」（D006）。
    gate_visual_enabled=True,
    # 样本实测（`pngshots/p1_door2`，中心 ROI 360,180,1560,900）：
    #   s01 进入大门（交互气泡）88.4% ｜ s10 出门（气泡）64.0% ｜
    #   s03 进楼后（门在身后）8.3% ｜ s12 已出楼 1.2% ⇒ 45% / 20% 间隔充足。
    gate_visual_near_ratio=0.45,
    gate_visual_far_ratio=0.20,
    gate_visual_roi=(360, 180, 1560, 900),
    gate_visual_hue=(5, 22),
    gate_visual_sat_min=70.0,
    gate_visual_val_min=35.0,
    gate_visual_val_max=210.0,
    gate_visual_wait_sec=1.2,   # 视觉判近后最多等这么久门提示，然后直接按 F
    # ★ 2026-12-06（b23，D006 可回退）：**贴门反转报错**——旧版 `_door_tick` 在
    #   `_gate_visual_last` 仍报「近（如 58% ≥ 45%）」时也会落进「棕色门面积不足
    #   近阈」的 abort（读数判近却按不近报原因）。True = 近判据命中但门提示仍不弹
    #   时补按一次 F 再等确认；仍失败则按「视觉已贴门…仍缺进楼证据」准确报因。
    #   False = 旧行为（近读数也报「不足近阈」）。
    gate_visual_near_retry_enabled=True,
    # ★★★ 2026-12-25（b58，D006 可回退）：**门口视觉贴门无进展 → 立即交还 Explore** ★★★
    #   真机 `journal_20261224_202647.log` 第 3 局（20:51:00~20:52:50）：
    #   EntryNode 在门口棕色面积 49% 判贴门、按 F / 逼近 / 漏环探图都没拿到进楼证据，
    #   随后仍 `_fail_or_retry` 重置节点去追「点3 (1498,538)」→ 被挡在 (1335,527)
    #   连续 5 次同点卡死约 90s 才交还 Explore；Explore 接管后仅 2s 就靠门提示按 F
    #   成功进楼。⇒ True = 失败原因命中「视觉已贴门…仍缺进楼证据」时跳过节点重试、
    #   立即交还 Explore（带 `_entry_failed_at` 冷却，由 Explore 门提示/F 兜底）；
    #   False = 旧行为（节点内重试，最多 MAX_FAIL 次）。
    gate_visual_fail_fast_handoff=True,
    # ★★★ 2026-12-25（b62，D006 可回退）：贴门且逼近已卡死 → 立即交还 Explore ★★★
    #   真机 journal_20261225_205308.log：棕色面积 45.3% 贴右门柱，3 轮 d+w 逼近全撞柱
    #   (1330,539) 零位移白烧 ~28s；交还 Explore 后直走 W 1s 即滑开按 F 进楼。
    gate_visual_near_abort_on_stuck_approach_enabled=True,
    gate_visual_probe_sec=0.5,  # 两次量面积的最小间隔（防每拍都跑 HSV）
    # ★ 2026-12-06（b21，D006 可回退）：**1 → 3**。11:53 局（`journal_20261206_115329.log`）
    #   第 2 次重试标定 `W=(+5,-14)`（侧身面北，看墙），关图量正前方棕色面积仅 0.5%；
    #   `_visual_approach_step` 只走 2 步棕色面积已 0.5%→19.4%、距门 101→53px
    #   （方向是对的，只是步数不够），旧 `retry_max=1` 直接一锤判死 abort。
    #   ⚠️ D006 回退：改回 1 即旧行为。
    gate_visual_retry_max=3,    # 判远后最多再走几次小步（0=不补步）
    gate_visual_step_px=16.0,   # 每次小步朝门（+x）走多少地图像素
    gate_visual_step_sec=0.22,  # 小步脉冲时长（≈10px，不冲过门框）
    # ---------- ★★★ 2026-12-06（b21）三项根因修复的 D006 开关 ----------
    # P0-B：11:56:27 行进间保持按住 `d+w` 冲门口，离门外点 9px 时单拍位置跳变
    #   124px（> `pos_jump_px=40`）触发"只重读不决策"，可旧代码**没松键** ⇒ 角色
    #   继续按住冲过头、丢标记，导致第 1/2 次失败。
    #   True = 跳变那一拍先松开持续按住的 WASD（再重读）；False = b17 旧行为（不松）。
    pos_jump_release_keys=True,
    # P0-C②：11:53 局第 2 次重试标定 `W=(+5,-14)`（角 -70°）—— 侧身面北看墙，
    #   正前方棕色面积只有 0.5%；而大门在正东（地图 +x）。先单次转镜头面向大门再量，
    #   比"判定远→原地小步"可靠得多。每节点最多转 1 次（`_gate_visual_faced` 闸死）。
    #   True = 门口视觉判远/中且朝向偏离正东超阈时先转镜头；False = b18 旧行为。
    gate_visual_face_east_enabled=True,
    # 触发"侧视转向"的最小偏角（度）：`vec_w` 偏离正东超过它才转（30° 内算基本朝东）。
    gate_visual_face_east_min_deg=35.0,
    # P0-C③：`_visual_approach_step` 每次开图小步的最大步数（原硬编码 2）。
    #   11:53 局 2 步就从 0.5% 走到 19.4%，需要 4 步才能到近阈。
    #   ⚠️ D006 回退：改回 2 即旧行为。
    gate_visual_step_max_steps=4,
    # P0-C③：视觉小步次数（`gate_visual_retry_max`）耗尽且仍判远时，若旧逼近链
    #   （`_approach_step`）尚有配额，就回落它，而不是直接 abort 判死。
    #   False = b18 旧行为（一锤 abort）。
    gate_visual_fallback_approach_enabled=True,
    # P0-A：11:53 局 EntryNode 失败交还 Explore 仅 29 秒后，Explore→Loot 已按 F
    #   开了大门实际进楼，可 `ctx.entry_node_done` 永远是 False ⇒ `GlobalRoute`
    #   整局 1 拍未启，退回旧 Explore 盲走 10 分钟。
    #   True = Explore 兜底态下检测到"已实际进楼"（Loot 按完 gate 的 F / 定期只读
    #   探图确认室内）→ 自动置 `ctx.entry_node_done=True` 激活 GlobalRoute。
    #   False = 旧行为（永不兜底）。
    explore_indoor_recover_enabled=True,
    # Explore 兜底态下 Loot 按完 `kind="gate"` 后，等这么多秒再探图（给进楼加载留时间）。
    explore_indoor_recover_delay_sec=2.0,
    # 未见门按 F 时，定期只读探图的最小冷却秒数（防每拍开图）。
    explore_indoor_recover_interval_sec=15.0,
    # 单局兜底只读探图的最大次数上限（有界，绝不无限开图）。
    explore_indoor_recover_max_probes=6,
    # ★★ 2026-12-06（b24，D006 可回退）：**误出室外后有界自动重拉 `EntryNode` 进楼**。
    #   事故（`journal_20261206_144543.log`）：`EnterGate` 放弃时人还在准备房间，
    #   `EntryNode` 在准备房间 4s 就耗尽 `MAX_FAIL` 两次并永久清掉请求；3 分钟后
    #   角色误沿蓝光出到室外，`NavBrain` 正常读到 `player`（宝箱图标 0、暖棕房间 0，
    #   即"地图读数正常"），可 b21 兜底只认室内、且 6 次探图额度已在准备房间用光
    #   ⇒ **永不重启 `EntryNode`**，室外迷路 8 分钟。
    #   True = Explore 借「NavBrain 刚读到玩家标记」或定期兜底探图确认为**室外**后，
    #   有界重启 `EntryNode` 进楼（独立配额，不受准备房间耗尽的计数阻断）。
    #   False = 旧行为（不自动重拉，一个字节都不变）。
    explore_outdoor_reentry_enabled=True,
    # 单局最多重拉 `EntryNode` 的次数（有界，防室外原地抖动死循环）。
    explore_outdoor_reentry_max=2,
    # 距上次 `EntryNode` 失败交还的最短冷却秒数（防刚从节点失败出来就立刻重拉、原地抖）。
    explore_outdoor_reentry_cooldown_sec=8.0,
    # ★★ 2026-12-05（b12b，D006 可回退）：**目标在身后 → 先转镜头，不按 s**。
    #   事故（同 `journal_20261205_174437.log` 17:47:16~17:47:28）：标定
    #   `W=(+37,-0) D=(+0,+37)`（相机朝东），目标 (837,560) 在**正后方** ⇒
    #   `core/node_nav.py::plan_keys`（L322-346）在 8 个组合里只按点积挑，必然选到
    #   含 s 的组合（`combos_for` L198-220 本就含反向组合）⇒ 游戏里就是**倒退走**
    #   （慢、易卡；随后在 (850,510) 连做 2 次绕障）。
    #   开启后：行走拍若 `plan_keys` 给出含 s 的组合，且「目标方向 vs 当前 vec_w」
    #   夹角 > `backward_turn_deg_threshold`：**先关图**（地图开着时拖动 = 平移地图，
    #   见 `core/nav.py::_close_map` 注释里的「划到最左边」）→ 用
    #   `ctx.motion.turn_deg` 转向目标方向（角度 = 夹角×符号，绝对值封顶
    #   `backward_turn_max_deg`）→ `walker.invalidate_vectors("entry_backward_turn")`
    #   作废旧标定 → 本拍**不发 s**，下拍重开图重标定、重定位。
    #   每节点最多转 `backward_turn_max_per_node` 次；超限或转向原语不可用
    #   （`ctx.motion.turn_deg` 缺失 / `turn_ready=False`）⇒ 回退旧行为（按 s），
    #   并写日志说明。
    #   ⚠️ 关掉 ⇒ 逐字节回退（仍按 s）。
    backward_turn_enabled=True,
    backward_turn_deg_threshold=120.0,
    # ★ 2026-12-20（b44）：2 → 4。转身一次要作废双轴标定并重开图重标定，
    #   一次转不到位（相机残留/过冲）时需要第二次机会；12-11 成功局里角色
    #   出门即朝东所以从没触发过，而 b43 真机里朝向随机 ⇒ 给到 4 次。
    backward_turn_max_per_node=4,
    backward_turn_max_deg=180.0,
    # ★★★ 2026-12-05 夜（23:09 局复盘，D006）：**身后不许转镜头** ★★★
    #   事故链（`journal_20261205_230916.log`）：相机残留 −19° → 锯齿 + 单拍过冲
    #   56px → 判「目标在身后 128°」→ 关图硬转 128°、把刚测出的双轴标定作废 →
    #   重开图喷泉锚 0.463×4 → 节点两连败 → Explore 盲扫顶墙 90s。
    #   ⇒ "stuck_only"（默认）：身后**只准后退/横移**（按 s），转镜头只由**真实卡死**
    #   路径（绕障 `_enter_escape` / 僵死 L2 90° / L3 180°）触发 —— 那里是"关图后
    #   仍不动"的硬证据，不是单拍跳变。后退连续 6 拍不靠近 ⇒ 直接进绕障。
    #   "always" = b12b 旧行为（保留可回退；测试桩不传此键 ⇒ 也按 always）。
    #
    # ★★ 2026-12-20（b44，D006 可回退）：**恢复"身后关图转身"** ★★
    #   为什么可以推翻 12-05 的结论：那个事故的**致命环节**是"转身作废标定后
    #   重开图 → 喷泉锚 0.463×4 → 节点两连败"。b43 的**绝对锚**（右墙双门形，
    #   真机 0.974/0.967/0.981、峰−次峰 0.30+）与喷泉/天气无关 ⇒ 转身重开图
    #   不再丢定位，事故链已断。
    #   为什么必须改：`journal_20261220_020651.log`（b43 真机）里准备房
    #   「对准大门」当天失败 → 角色被 Explore 兜底带出时**朝向随机** →
    #   EntryNode 反复「目标在身后 131~178° 但 mode=stuck_only → 按 s+d
    #   后退/横移」⇒ 在喷泉航点 (1130,508) 附近**振荡烧满 100 步** ×3 ⇒
    #   交还 Explore ⇒ 靠兜底约 10 分钟才进楼，只剩 11 秒搜刮。
    #   而 12-11 成功局（`journal_20261211_011358.log`）角色出门即朝东，
    #   27 步直达门口 ⇒ 朝向是唯一的差别。
    #   ⇒ 改回 "always"；改回 "stuck_only" 即逐字节回退。
    backward_turn_mode="always",
    # ★ 23:09 局：单帧锚读失败就 abort（`同帧入口定位失败`×4）。相机刚转过/走了大步
    #   时同一帧锚可能是暂态 ⇒ 连续 miss 达此值才失败，中间按 settle 重读（有界）。
    landmark_miss_max=3,
    # ★ 位置可信度：单拍跳变 > 此值 = 视图平移/粗定位（不可信）⇒ 当拍不计卡死、
    #   不转身、不判失败，只回调重读（连续 3 拍都跳 ⇒ 接受新基准）。
    pos_jump_px=40.0,
    # ★ 2026-12-06（b23，D006 可回退）：**跳变阈值按真实 dt 自适应**。
    #   b17 固定 40px 只覆盖常规快拍（0.2~0.3s）；偶发慢帧（OCR/重规划卡 2s+）时
    #   真走位 100px 会被误判为视图平移而本拍不决策。>0 时仅当实测
    #   dt > 0.8s 才把上限放宽到 max(40, dt × 本值)，且硬顶 220px；常规快拍
    #   仍严格 40px。0.0 = 逐字节 b17 固定 `pos_jump_px` 行为。
    pos_jump_dt_px_per_sec=65.0,
    # ★ 量化残差限幅：目标方向落在 8 向键位中间（残差 > 15°）时单拍 ×0.6 并退出
    #   "连续按住"，直接压住"过冲 56px"这一类（23:09 局 2s a+w 冲过 y=508 56px）。
    skew_step_shrink=True,
    skew_step_shrink_deg=15.0,
    skew_step_shrink_factor=0.6,
    skew_step_shrink_max_dist_px=90.0,         # 仅近目标 ≤90px 时退脉冲防过冲（b78；D006 0.0=全程退脉冲）
    # ★★★ 2026-10-04（用户拍板「并存」）：**区域识别兜底** ★★★
    #   真因（logs/_q2.stdout.log）：全局锚点「右墙双门形 响应 0.468 < 0.900」
    #   ⇒ 硬件级定位失败 ⇒ 交还 Explore，角色一直进不了楼。
    #   用户的区域编号图给了第二条路：**认出「我在哪个区域」就能确认已在室内**。
    #   ⚠️ **并存**（不是替换）：锚点成功仍走锚点（精确、已验证）；
    #      区域识别精度 85.7%（core/region_id.py）不是 100% ⇒ 只在锚点**失败**时兜底。
    #   ⚠️ **可回退**（D006）：`region_fallback=False` ⇒ 逐字节旧行为（失败就交还）。
    region_fallback=True,
    # ★ 2026-12-24（b54c，D006 可回退）：进楼确认开图若停在「全览」视图
    #   （`EntryVerifier` 要求 view=myloc，否则连续 8 拍 unknown → 超时重试/浪费 2~3 分钟），
    #   自动点一次「我的位置」(1820,980) 再继续读票。`False` = 逐字节旧行为。
    verify_switch_myloc=True,
    # ★ 2026-12-24（b54e，D006 可回退）：真机 18:26 实证——点「我的位置」只把视图切回
    #   跟随态（玩家标记钉在 (1086,539)），但**缩放倍率继承「全览」缩小档**，盘面积仅 80
    #   （myloc 判据要 400~1400）⇒ `MapReader.view()` 仍假阳报 fullview，8 拍又超时。
    #   点地图右侧「+」逐级放大（每拍点一次、看 view 是否回到 myloc，最多 verify_zoom_taps 次）。
    #   `verify_zoom_in=False` = 只切「我的位置」不放大（逐字节 b54d 行为）。
    verify_zoom_in=True,
    verify_zoom_taps=8,
    verify_zoom_wait=0.35,
    # ★ 2026-12-24 晚（b57，D006 可回退）：b56 真机 20:02 实证——门开后迈进 1.4s 人已真正
    #   进屋（20:04 截图在室内楼梯/走廊），但开图默认停在全览：`MapReader` 读出
    #   view=fullview + 玩家金盘（area≈100），`EntryVerifier` 仍只认 myloc ⇒ 连续 unknown；
    #   随后点「我的位置」/「+」在桌面分身里视图没变、还把金盘放大到带外变 None ⇒ 超时交还。
    #   室内地图独有「导航至出口」按钮（室外没有）+ 室外锚（喷泉等）不出现 ⇒ 全览也能
    #   等价确认「已不是室外那张图」。`True`：全览 + 玩家 + 出口按钮 + 无室外锚 两帧也收票；
    #   `False`：退回只认 myloc 的旧行为。
    verify_accept_fullview=True,
    # ★ 2026-12-24（b56，D006 可回退）：真机 19:45 实证——按 F 把大门打开后，
    #   EntryNode 立刻停在门口开图确认；此时人还在门外/门框图标正下方，室外图
    #   仍占主导（view=fullview）、金盘被门图标挡住读不到 player ⇒ 8 拍超时
    #   ⇒ 交还 Explore 盲目“穿门直走”，来回进出浪费整局。
    #   修法：门交互完成后先等门开动画一小会儿、再按 W 迈进屋内（默认 1.4s），
    #   停步等地图切到室内后再开图验证。`verify_step_inside=False` = 逐字节旧行为。
    verify_step_inside=True,
    verify_step_inside_delay_sec=0.40,
    verify_step_inside_sec=1.40,
    verify_step_inside_settle_sec=0.45,
    # ★ 2026-12-25 b60（D006 可回退）：门外逼近/视觉小步连续偏离门方向 ≥N 步立即止步，
    #   防镜头漂移后沿错误朝向狂走 300px（12-25 R7 58→98→149→201→253→305px）。0=关闭。
    gate_approach_max_diverge_steps=2,
    dead_px=9.0,
    step_sec=0.80,
    min_step_sec=0.15,
    gate_max_step_sec=0.40,
    control_px_per_sec=32.0,  # 仅用于有界缩短脉冲，下一拍仍以实测位置纠偏
    settle_sec=0.25,
    max_sec=180.0,
    max_steps=100,
    max_player_miss=3,
    max_stuck_steps=4,
    stuck_px=3.0,
    # ★★ 2026-09-30 真机（第 6 局）后改：`door_wait_sec` 10 → 4。
    #   为什么能砍：气泡是**状态型 HUD**，不是定时弹出 —— 在范围内就一直在，
    #   所以 `_door_tick` 读到 `present&kind=gate` 就**立刻按 F**（不经过这个等待）；
    #   这个等待只决定"没读到提示时，盯多久才认定它不来"。
    #   实测正面样本（`pngshots/p1_door2/s01_183004__进入建筑大门（交互气泡）.png`）：
    #     `present=True kind=gate kind_score=1.0 icon_bright=0.313` ⇒ 判据没问题，
    #     差的只是"没贴近"。既然马上要靠逼近**改变位置**，长等就是纯浪费。
    #   ⚠️ 这条与 `max_sec` 是一套的：上一局 79s 预算里有 30s 花在空等上。
    door_wait_sec=4.0,
    door_gone_need=2,
    # ★★ 2026-11-29 真机实证（17:29 进楼按 F 未起进度环 → `_door_sent` 锁死）修法：
    #   大门前曾发 1 次 F 但游戏未起进度环（可能轻微未停稳/弹窗刚出现未吃完输入），
    #   只要后续帧仍见 `present=True & kind="gate" & active=False` 且尚未起过环
    #   （`not _saw_active`），允许按间隔有界补按 F（不解除室内门/已起环门的边沿护栏）。
    #   D006 可回退：`door_retry_max=0` 逐字节恢复旧单发行为。
    door_retry_max=3,
    door_retry_interval_sec=1.5,
    # ★ 2026-12-04 修 `logs/local_normal_route_20261204_133111.log`（13:32:57~13:33:20）：
    #   PC 端进楼大门进度环只闪 ~0.1~0.25s（`121553.log` 五局均只采到 1 拍），
    #   主循环可能整拍漏采 `active=True` ⇒ `_saw_active` 恒 False ⇒ 13:32:59 重试
    #   按 F 后角色已瞬移进楼（`133309_fsm_013_EntryNode.jpg` 站在绿0红毯上），
    #   节点却拒转 `await_confirmation`，在室内连开 4 次图匹配室外锚失败
    #   （`右墙双门形 0.375 < 0.900`）→ `entry_node_done=False` 退回 Explore 盲扫。
    #   ⇒ 开启后允许兜底：已按 F + 门提示连续消失满 `door_gone_need` 拍 + 距最近
    #   按 F 满 `door_missed_ring_probe_delay_sec` 秒时，开图一次**只读**探
    #   「室内出口按钮」（仍需 EntryVerifier 两帧独立确认，绝不伪报进楼）。
    #   D006 可回退：`door_missed_ring_probe_enabled=False` ⇒ 逐字节恢复旧行为。
    door_missed_ring_probe_enabled=True,
    door_missed_ring_probe_delay_sec=1.0,
    # ★★★ 2026-09-30 真机（第 3 局）后新增：**到门外点后提示不出现 → 有界逼近**。
    #   真机事实（`logs/_f3.log` 19:30，**第一次走到门外点**）：
    #     · 34 步走到"门外点"，`gate_arrive_px=8` 判到位；
    #     · 随后 `at_gate` **等了 10 秒**（`door_wait_sec`）全程 `present=False` → 判失败；
    #     · 但同一时刻的局内画面里**大门就在正前方**
    #       （`logs/_mapref/frame44_judge_drawn.png`：画面左侧双开木门）；
    #     · 判据区 (1441,631)-(1497,708) 最大亮度只有 76~120（阈值 200），
    #       放大后是**右侧石柱底座**；全帧匹配手形图标最高 0.685 且落在画面顶部
    #       ⇒ **门提示压根没出现**（不是判据位置算错）。
    #   ⇒ 两种可能，都不许猜：① 还不够近；② 这个门的提示位置/形式与判据不符。
    #   改法：等满 `door_wait_sec` 后**不要立刻失败**，而是**有界地再逼近几步**
    #        （每步 = 开图走位一小段 → 关图 → **复查提示**）；用完全部次数才诚实失败，
    #        并把每步读数写进日志 —— 下一局就能拿到"多近才出提示"的样本。
    #   ⚠️ **有界**是硬要求（同绕障）：绝不无限逼近。
    door_approach_max=3,      # 最多再逼近几次（0 = 关掉，恢复"等满就失败"）
    door_approach_px=16.0,    # 每次再朝门的方向前进多少**地图像素**
    door_approach_sec=0.5,    # 每次逼近脉冲的时长上限（秒）
    # ★★ 2026-09-30 真机（第 6 局）后新增：**逼近必须用自己的到位阈值与步数上限**。
    #   为什么：`NODE_NAV.arrive_px=40` 比 `door_approach_px=16` **还大** ⇒ 目标一设好
    #   就判"已到达"，`steps=0` 一步不走（形状：第 6 局日志 22:12:51 `steps=0`）。
    #   ⚠️ 这是**第二道**拦路的坎：第一道是地标定位（单锚唯一性闸已修）。
    #   取 4px：比 `gate_arrive_px=8` 更严 —— 逼近就是要真的挪过去，不是原地判达标。
    door_approach_arrive_px=4.0,
    #   步数上限：16px 的路按每拍最多 ~13px（`control_px_per_sec=32` × 0.4s）算，
    #   4 拍够走 50px 有余；留 6 拍容忍绕障/复读消耗。
    door_approach_max_steps=6,
    # ---------- 每局方向自校准（`core/entry_node.EntryNode._calib_tick`）----------
    # ★★ 2026-09-30 16:24 真机（run 3）事故后的修法，**成因别删**：
    #   固定映射 `KEY_AXIS`（W→东）**只在一局的相机朝向恰好对齐地图轴时成立** ——
    #   按 W 的位移方向 = **相机前方**，而相机在开图前刚被 `EnterGate` 转过
    #   （run 3 日志 16:23:56~58 净 +21°）。实测两局同一个键差 43°：
    #     POC（凌晨）w=(+77,+13) 东偏南 9.6° ｜ run 3 w 角 ≈ −34° 东偏北 34°。
    #   后果：脚本以为一路向东，其实斜向东北 ⇒ **两次撞死在同一世界点**
    #   （base(953,458) / 重试后 base(953,501)，地图视窗平移已扣除 ⇒ 不是偶发）。
    #   ⇒ 开图后**就地量两拍**（按 W、按 D 各一段短脉冲，读玩家位移方向），
    #     由 `node_nav.resolve_vectors` 用正交模型裁决，再交给 `plan_keys` 选键。
    # ⚠️ 量不出来**照样往下走**：回退 `keys_for`，行为与引入前逐字节相同（D006）。
    # ⚠️ 探针**只发 WASD**（用户：「打开地图时不能移动视角」）。
    calib_enabled=True,
    calib_probe_sec=0.60,     # 每拍探针时长（秒）；太短量不准，太长浪费时间
    calib_min_px=6.0,         # 探针位移小于它就算"没量到"（贴墙/被挡）
    # ★ 2026-12-06（b23，D006 可回退）：**单键短向量在线纠偏**。
    #   标定只测到单键（note 含"只测到"）或双键夹角异常（含"夹角"）时，正交基是
    #   按单段短位移推的，方向误差会在连续走位中放大。>0 时：若该短向量长度 < 本值，
    #   下一次单键实走 ≥ 本值就按实测位移反推 `vec_w/vec_d` 重建正交基并纠正。
    #   0.0 = 关闭（逐字节旧行为）。
    calib_short_vec_heal_px=20.0,
    calib_angle_tol_deg=25.0,  # 实测 W 与 D 的夹角偏离 90° 超过它 ⇒ 信 W、D 取正交推导
    # ★★ 2026-09-30 真机后新增：**标定量不到就换个位置再来一次**（有界）。
    #   为什么必须（已确证，两个独立证据）：
    #     · 真机第 2 轮 `W 位移 3.0px 不足 6` —— 角色**正贴着墙**，按 W 被挡住；
    #     · 受控四方向实验 `w` 走 7px、`a` 走 16.5px（`s`/`d` 都是 39px）⇒ 也被挡了一半。
    #   探针现在是在**原地直接开跑**的 ⇒ 起步位置可能正好贴着障碍。
    #   挪一步换个位置再来，成本很低（一次 0.6s 脉冲）。
    # ⚠️ 只对"两拍都量不到"重试；读不到玩家 / 没有锚**不重试**（换位置也白搭）。
    calib_retry_on_fail=True,
    calib_max_retry=1,       # 换位置重试几次（0 = 不重试，直接回退固定映射）
    # ---------- 卡死绕障（`EntryNode._escape_tick`，2026-09-30 真机后新增）----------
    # ★★★ 第一轮真机（18:37）在 base(1051,593) **连续 4 拍零位移** → 原设计直接 abort
    #   （"停止，不盲目侧移穿墙"）⇒ 本局白跑。但同一次真机的**受控四方向实验**
    #   （`logs/_mapref/f2_calib.json`）推翻了"这是方向错"的猜测：
    #     · 斜走合成模型成立：w+d 实测 +53.4° vs 预测 +53.0°（差 0.4°）；
    #     · 斜走速度惩罚仅 0.95~0.98（横向挪一步**很便宜**）。
    #   ⇒ 方向本来就对，卡死是**障碍** ⇒ 改成"先有界地绕，绕不动才放弃"。
    # ⚠️ **有界**是硬要求：当年 `Explore` 的盲扫就是"原地打转 5 分钟"（44 次扫描 / 0 产出）。
    # ⚠️ 每试一步**必须复读位置**验证真的动了（D008 不盲点），不是按完就算绕过去。
    escape_enabled=True,
    escape_max_try=6,        # 总共试几步；试满仍不动 → abort（绝不无限乱走）
    escape_step_sec=0.6,     # 每次试探的脉冲时长（秒）
    escape_moved_px=8.0,     # 位置变化 ≥ 它才算"这一步真的动了"

    # ★★★ 2026-10-01 新增：**同一位置反复卡死**判据（修 20 轮死循环）★★★
    #   事故形状（`logs/_speed.log` 00:16:03~00:21:37，**同一局重复约 20 轮**）：
    #     卡住4拍 → 绕障 a(0px 被墙) → 绕障 d(**+18px 沿墙滑动**) → 判"奏效"
    #     → 回走位 → 又用**同一误差向量**朝东撞同一墙角 → 净位移≈0 → 再卡 4 拍 …
    #   每一轮绕障**都"成功"了**（真的动了 18px），可**一步都没离开墙角**；
    #   位置在 base(948,565) 与 (1037,559) 之间摆动，最终耗尽 `max_steps=100`。
    #
    #   ⚠️ 为什么**不用**"到目标距离必须缩短"当判据（我先想错的那个，记下来）：
    #      正当绕障的本质就是"先横向离开障碍再绕过去"，过程中到目标的**直线距离
    #      本来就会先增大**。加那条会**误杀正常绕障**，把能过的坎判成过不去。
    #   ✅ 判据改成「**同一地点反复卡死**」：本次卡死点落在上次卡死点的
    #      `escape_revisit_px` 内 ⇒ 计数 +1。它能杀死本死循环（真机卡了约 20 次），
    #      又**完全不误杀单次正常绕障**（第 1 次行为不变）。
    #   ⚠️ 这三条是**递进**的：第 1 次照旧 → 第 `escape_revisit_max` 次起**加"后退"**
    #      （用户原话：「**但凡后退多一点再对准朝向就绕障成功了**」）→
    #      到 `escape_revisit_abort` 次**诚实 abort 交还**（有界，绝不死磕）。
    escape_revisit_px=40.0,      # 判定"还是同一处"的距离容差（px）
    escape_revisit_max=2,        # 同点第几次起，候选里加「沿来路后退」
    escape_revisit_abort=5,      # 同点连续几次仍没离开 ⇒ abort 交还
    escape_revisit_abort_enabled=True,   # False ⇒ 关掉该兜底线（回退到现状）
    # ★ 2026-12-19 b41（D006 可回退）：abort 前的一次翻盘——关图转身 90° + 作废标定
    #   + 重开图重标定（每节点 1 次）。12-18 夜四连败现场是标定退化后同点连卡 5 次，
    #   旧逻辑直接 abort ⇒ 整局 0 收益。False ⇒ 逐字节回旧 abort 行为。
    escape_revisit_recalib_enabled=True,
    escape_back_step_sec=1.2,    # 「后退」那一拍的脉冲时长（**比普通试探长**=退多一点）
)


# ---------- 开局「对准大门再走」（`tasks.states.EnterGate`）----------
# ★★ 2026-09-29 用户 ground truth（需求源头，原话）：
#   「开局的应对方式我认为还是**等倒计时结束了再走**，然后走之前**以准心为基准
#     对准大门再走**，不然老是撞角落。」
#   「等倒计时结束再走」= `LobbyWait` + `Explore._prep_hold` 那两重闸（都已落地）；
#   「对准大门再走」= 本状态：**先转视角把传送门挪到准心，再按 W 直走过去**。
#   为什么必须这么做（真机实证 `logs/run.log` 10:32 段）：门确实开了、`LobbyWait`
#   也正确放行了，可 `Explore` 的盲扫一上来就乱转 → 面朝墙角时每拍都"撞墙"→ 转 90°
#   → 再撞 …… 人卡死在**封闭的整备房间角落**（样本 `now2.png`）。
#
# 判据 = `hud.PortalReader`（真彩蓝色最大连通域）。标定证据与**适用范围**全写在
#   `core/hud.py::PORTAL_BAND` 那段注释里 —— 改阈值/ROI 之前先回看那里。
# ⚠️ **可回退开关**：`enabled=False` → `LobbyWait` 直接转 `Explore`（回到旧行为，
#    一个字节都不变）。这是 D006 灰度纪律要求的形状。
ENTER_GATE = dict(
    enabled=True,
    look_step_deg=35.0,     # SEEK：找不到门时每步转多少度（正=右转/顺时针）
    look_max_steps=11,      # SEEK 最多几步（11×35°≈385°，保证扫满一圈）
    # ★★ 2026-12-06（b24，D006 可回退）：**扫视一步后等画面稳定再重抓帧**。
    #   常驻 WGC 把取帧延迟从 ~600ms 压到 <5ms 后暴露：SEEK 发出 +35° 只置
    #   `_just_turned`，没有等待 ⇒ 1 秒内连发 5~6 步、11 步扫空才放弃
    #   （真机 `journal_20261206_144543.log`）。0.25s ≈ 一次转向阻塞耗时的量级；
    #   等待后重抓帧重读，若门已进视野就直接切 ALIGN，不再盲转下一步。
    #   0.0 = 旧行为（不等待、不重抓）。
    seek_settle_sec=0.25,
    align_dead_px=20,       # |门中心x − 准心x| ≤ 此值 = 准心已对上大门
    # ★★★ 2026-12-06（b19）：**70 → 30 → 20**。真机 `journal_20261206_102836.log`
    #   10:30:14：偏差 +50px（旧死区内）就进了 WALK，贴到门边时 +50px 已经在门框外
    #   ⇒ 从左侧擦过去、门滑出视野、地图确认仍在准备房间。30px ≈ 门洞中线容差，
    #   多花半拍对准，换「一次走进门」。
    #   2026-12-11 b38：过夜失败局起步 +29/+31px 落在旧 30px 死区边缘，贴边穿门后
    #   蓝门残留被反向追回；收至 20px（PC 通道有效死区约 17px），先补一小步再走。
    #   ⚠️ D006 回退：改回 30/70 即旧行为。
    # ★ 2026-12-06（b19）：**转向比例自标定**。本局实测 ≈16.4px/°（配置 35），
    #   ALIGN/WALK 都只转到位所需的一半 ⇒ 贴门时越修越偏。开 = 用
    #   「上一条命令角 vs 实测门偏变化」估本局比例；关 = 永远用 `px_per_deg`（旧行为）。
    align_auto_calib=True,
    # ★★ 2026-12-06（b26，D006 可回退）：**丢弃 ROI 裁边/面积突变的假标定样本**。
    #   事故：出生时巨大蓝门（面积 190358、x=1224）右缘贴在 `PORTAL_ROI` 右边界
    #   x2=1700 ⇒ 前两拍 +8°/+6° 只移 -42/-43px（<8.0 被丢弃），第三拍 +5° 解除裁切
    #   瞬间跳 -164px ⇒ `_ppd_est` 被毒化为 32.2 px/°（PC 实测 11~16），ALIGN/WALK
    #   全按错比例换算。开启后：前后任一帧外接框贴近 ROI 左右边界（≤4px）或面积
    #   突变 >1.8× 的样本一律丢弃；`False` = 旧行为（D006）。
    align_calib_filter_clipped_enabled=True,
    # ★★★ 2026-12-07 b37 P0-2（D006 可回退）：**丢弃检测跳变的 px/° 标定样本** ★★★
    #   事故（`journal_20261207_221931.log` 22:50:08~18）：+5° → Δoff=-221px
    #   （44.2px/°）、+4° → Δoff=-218px（54.5px/°）全通过旧闸，`_ppd_est` 被毒化
    #   到 **46–48**（真实 18.3）⇒ 转角只剩 38%、`eff_dead` 放宽到 47px。
    #   开启后额外拦三类：① 中心跨准心（prev_off 与 off 异号）；② 单拍位移
    #   > ratio×当前偏差；③ 样本偏离已收敛估计 > ratio 倍（首个样本不受 ③ 约束）。
    #   `align_calib_reject_jump_enabled=False` ⇒ 逐字节旧行为（D006）。
    align_calib_reject_jump_enabled=True,
    align_calib_jump_ratio=2.0,
    # ★★★ 2026-12-20 b46 P0-1（D006 可回退）：**确定性放行 —— 门在宽容差内一律不转、直接走** ★★★
    #   用户红线：「加页手记蓝门为**固定位置**，需**确定性对准**，不得依赖蓝检测/自标定
    #   随机发挥」。真机（`journal_20261220_165321.log` 17:22:29，第 3 局）：
    #     `看到大门了（面积 45357、屏幕 x=950；准心 x=960）` —— 出生朝向**本来就正对门**
    #     （偏差仅 −10px），下一拍 ALIGN 复读却拿到 **−100px** ⇒ 按 px/° 换算发 −6°
    #     ⇒ 下一拍 **−366px** ⇒ 再发 −15° ⇒ **−524px** ⇒ 门被转出视野 ⇒ 11 步扫空
    #     ⇒ 交还 Explore ⇒ EntryNode 读不到玩家标记 ⇒ 落进 FollowLine「跟blue线转向
    #     ±0.04~0.11」死循环（**用户肉眼看到的「视角一直在缓慢转、角色卡在准备房」**）。
    #   根因＝**读数反馈不可信时还在按反馈转**。蓝门实测宽 ≈213px（面积 45357），
    #   150px 偏差仍在门洞内 ⇒ 宽容差内**一步都不转**，直接按 W 走。
    #   `align_walk_off_enabled=False` ⇒ 逐字节旧行为（只认 `align_dead_px`）。
    align_walk_off_enabled=True,
    align_walk_off_px=150.0,
    # ★★★ 2026-12-20 b46 P0-2（D006 可回退）：**越转越远守卫** ★★★
    #   上一条 ALIGN 转向命令发出后，|off| 反而比发令时涨了 > `align_worsen_px`
    #   ⇒ 反馈方向与命令不符（视角漂移 / 读数跳变 / 检测换了块），继续转只会把门
    #   彻底转出视野（真机 −100 → −366 → −524 就是这条链）⇒ **立刻停转、直接走**。
    #   `align_worsen_guard_enabled=False` ⇒ 逐字节旧行为。
    align_worsen_guard_enabled=True,
    align_worsen_px=120.0,
    # ★★★ 2026-12-20 b46 P0-3（D006 可回退）：**准备房对准诊断落盘** ★★★
    #   每拍存一帧 JPG + PortalReader 原始读数（found/center/box/area/n），
    #   专供真机排查「越转越远」——`live_snaps` 只在 GlobalRoute 里写，准备房**一张都没有**，
    #   没有现场帧就只能猜。绝不抛异常、绝不阻塞主循环；`prep_diag_max_files` 封顶。
    #   `prep_diag_enabled=False` ⇒ 一张都不写（逐字节旧行为）。
    prep_diag_enabled=True,
    prep_diag_dir="",          # 空 = 默认 `logs/prep_diag`
    prep_diag_max_files=160,
    walk_rebreak_off_px=260.0,  # WALK 中 |门偏| 超过它 → 停步回 ALIGN（0=关闭）
    align_max_step_deg=15.0,  # ALIGN 单拍最大转角（b38：门口近距投影非线性，30° 会从 +338 一次转过头到 -172；15° 留可收敛余量）
    # ★★ 2026-09-29 夜场 C 班：**对准量纲修正**（真机实锤，`logs/run.log` 23:26:37~23:26:42）
    #   旧算法（`tasks/states.py` 原文）：`deg = off * motion.deg_per_px`
    #     —— 把「**屏幕像素**偏差」乘上了「**拖动像素**→度」的系数：
    #        off=489 ⇒ 489×0.092 = 45°（再被 clamp 到 30°），可它实际只需要 **489/35 ≈ 14°**
    #        ⇒ **2~3.4× 过冲** ⇒ 转过去 → 偏差反向 → 再转回来 → **无限震荡**
    #          （真机症状：5 秒内转 16 次、偏差在 +489 ↔ -598 之间来回跳、**从未收敛**）
    #   ⚠️ 这个 bug 一直被"IPC 转向根本不生效"掩盖着（前任记为「量纲未标定·3.4× 过冲」）；
    #      换上 minitouch 让转向**真的生效**之后，它立刻变成了挡在进关卡路上的硬故障。
    #   实测标定（同一段日志，四组独立一致）：**≈35 屏幕像素 / 度**（1920×1080 下）
    #     +489 → -598 = 1087px / 30° = 36.2 ｜ +492 → -584 = 1076/30 = 35.9
    #     +715 → -340 = 1055/30 = 35.2 ｜ +670 → -377 = 1047/30 = 34.9
    #     （前任的独立数据也吻合：`转 -8°` 实测移 295px ⇒ 295/8 = 36.9）
    #   ⚠️ 它是**投影关系**不是常量：换分辨率 / 改 FOV 都要重标。
    px_per_deg=35.0,
    # ★★ 2026-12-06（b26，D006 可回退）：**PC 相对鼠标通道的初始投影比例**。
    #   事故（`journal_20261206_170910.log` 17:11:16~17:11:41）：PC 真机实测约
    #   11~16 px/°，而 `px_per_deg=35.0` 是 MuMu 标定值（偏高 2~3×）⇒ ALIGN 每拍
    #   只转到位所需角度的 ~1/3，WALK 贴着门时门偏 +83/+87px 只给 +2.6°/+2.7°
    #   ⇒ 从门框擦过去、跑偏 +378px，4 次穿门全败。
    #   只在 `motion.touch_backend`（或 `touch_cfg["backend"]`）∈ {windows, pc, relative}
    #   时生效；`0.0` = 回退沿用 `px_per_deg=35.0`（旧行为，D006）。
    #   ⚠️ 绝不改既有 `px_per_deg`：MuMu 与全部既有单测基准都钉在 35.0 上。
    pc_px_per_deg=16.0,
    # ★★★ 2026-12-07 b37 P0-1（D006 可回退）：**PortalReader 分裂块并集中心** ★★★
    #   事故（`journal_20261207_221931.log` 第 4 局）：角色走近门时身体把蓝带切成
    #   左右两块，旧逻辑只取最大连通域 ⇒ 最大块在两块之间切换、`center x` 跳 ±400px
    #   （WALK 门偏 +41 → -457），误触 `walk_rebreak_off_px`。
    #   开启后：同一扇门被遮挡切开的几块按「垂直重叠 + 水平间隙」并成一框，中心取
    #   并集框中心；参数见 `core/hud.py::PortalReader`。
    #   `union_center_enabled=False` ⇒ 逐字节退回旧「最大连通域」行为（D006）。
    union_center_enabled=True,
    union_min_area=600,        # 单块参与合并的面积下限（滤零散噪点）
    union_gap_px=320,          # 两块水平最大间距（外接框间隙，重叠记 0）
    union_v_overlap=0.5,       # 两块垂直重叠 / 两者较小高度 的下限
    union_max_parts=6,         # 单帧最多参与合并的块数（按面积降序取）
    align_gain=1.0,         # 换算后再乘一个增益（<1 更保守，防过冲；1.0 = 精确换算）
    align_mode="px",        # "px" = 新算法（off/px_per_deg）｜"legacy" = 旧算法（可回退，D006）
    # ★★ 2026-12-06（b24，D006 可回退）：**ALIGN 硬件死区守卫**。
    #   事故（`journal_20261206_144543.log`）：`ENTER_GATE["align_dead_px"]=30`，但 PC
    #   运动通道 `PC_MOTION["dead_zone_px"]=8`、`deg_per_px=0.2336` ⇒ 最小可执行转角
    #   `8×0.2336=1.87°`（屏上约 38~65px）。偏差 +33px 时按 px_per_deg 算出 +1.62°
    #   （`dx=7<8`）被 `KeyMotion.turn_deg()` **静默丢弃**，`_Base.act()` 却照打
    #   「执行: 对准大门：转 +2°」⇒ 连空转 30 拍、9 秒。
    #   开启后：按硬件死区抬升有效对准死区（近距直接进 WALK，不振荡），并把小于
    #   死区、会被丢弃的转角抬到最小可执行角；`legacy` 模式或本开关 False = 旧行为。
    align_deadband_guard_enabled=True,
    align_max_ticks=40,     # ALIGN 最多几拍（≈1.8s @22.5Hz）→ 超了直接进 WALK
    # ★★ 2026-12-06（b26，D006 可回退）：**ALIGN 成功切 WALK 时重置 SEEK 步数**。
    #   事故：`self._steps`（上限 `look_max_steps=11`）在 `SEEK→ALIGN→WALK` 找到门后
    #   从未清零，前 3 次穿门已累计耗满 11/11 ⇒ 第 4 次刚闪丢 1 帧回 SEEK，未转 1 步
    #   就直接放弃交还 Explore（连一次 `confirm_player()` 都没做）。
    #   开启后：两处 ALIGN→WALK 出口（对准达标 + `align_max_ticks` 兜底）都执行
    #   `self._steps = 0`；总耗时仍由 `max_sec` 与 `verify_max_rounds` 封顶。
    #   `False` = 旧行为（D006）。
    reset_seek_steps_on_walk_enabled=True,
    # ★★★ 2026-09-30 真机（第 4 局）后新增：**发完一条转向命令要等画面稳定**。
    #   真机事故（`logs/_f4.log` 21:23:45~56）：`ALIGN` 在 **11.5 秒**里发了 **32 条**
    #   命令，偏差始终在 **−85 ~ −292px** 之间振荡，**从未进入 `align_dead_px=70`**，
    #   最后兜底超时、交还 `Explore` ⇒ **整局没走出准备房间**。
    #   证据（`logs/_mapref/diag_align_osc.py`）：
    #     · 相邻命令的间隔里 **20 次是 0 秒**，而一次转向要阻塞 0.25s
    #       ⇒ 主循环在转向**还没走完**时就发了下一条；
    #     · 命令符号与偏差变化方向 **17 次一致 / 14 次反向** ⇒ 反馈读到的是**旧帧**，
    #       命令基于过期偏差 ⇒ 转过头 → 下一条又转回来 ⇒ **教科书式振荡**。
    #   受控 A/B 实验（`logs/_mapref/exp_align_ab.py`，都从"故意转偏"的起点出发）：
    #     · 连发：4 条命令、终点 −78px **未收敛**（轨迹 581→−146→180→−42）
    #     · 等稳定：**2 条命令、0.59s 收敛**（轨迹 713→−56）
    #   ⇒ 修正：ALIGN 发完一条命令后，**等到读数稳定**（或超时）再读/再发。
    #   ⚠️ `align_settle_sec=0` ⇒ 恢复旧行为（逐拍连发，D006 灰度可回退）。
    align_settle_sec=0.45,   # 发完一条转向后，最多等它稳定几秒（0 = 关掉，恢复连发）
    align_settle_tol=4.0,    # 连续两次读数相差 ≤ 它就算"稳定"（像素）
    align_settle_poll=0.10,  # 等稳定时的轮询间隔（秒）
    # ★★★ 2026-12-07 b37 P0-3（D006 可回退）：**转向零变化守卫** ★★★
    #   事故（`journal_20261207_221931.log` 22:50:14–18）：连续 5 拍发 -9°，
    #   偏差 -438/-439/-439/-440/-427 纹丝不动 —— 转向被吞/延迟时画面本来就不动，
    #   `_settle_align` 误判"稳定"后用同一读数再发同角指令。
    #   开启后：settle 窗口首末读数零变化 ⇒ 计一拍；下一拍增益 ×
    #   `align_zero_change_gain ** 拍数`（仍受 `align_max_step_deg` 封顶）；
    #   连续 `align_zero_change_max_ticks` 拍仍零变化 ⇒ 回 SEEK 换向重扫
    #   （绝不直接交还 Explore，避免丢失出门路径）。
    #   `align_zero_change_guard_enabled=False` ⇒ 完全不启用（逐字节旧行为，D006）。
    align_zero_change_guard_enabled=True,
    align_zero_change_gain=1.6,
    align_zero_change_max_ticks=3,
    # ★★★ 2026-12-11 b38 P0（D006 可回退）：**穿门单向锁** ★★★
    #   过夜 21 局实测：穿门后蓝门从反侧重新出现（`+31→-245`、`+338→-172`），
    #   `walk_rebreak_off_px=260` 刚好拦不住 245 ⇒ WALK 伺服把“门在身后”当成
    #   “还没对准”，反向转回去又走回准备房。门的位置固定，错的是穿门后还允许
    #   PortalReader 反向纠偏。开启后：WALK 已前进 ≥ `walk_commit_min_forward_sec`
    #   且至少看过 `walk_commit_min_frames` 帧门，出现以下任一情况即锁 `_walk_commit`：
    #     ① 门偏符号翻转且跨度 ≥ `walk_commit_flip_px`；
    #     ② 门面积从 ≥ `walk_commit_min_area` 跌到 ≤ 原面积 × `walk_commit_area_drop_ratio`。
    #   锁定后不再读门/转向，保持 W 按 `walk_commit_hold_sec` 秒，再走 `_finish_walk`
    #   的开图三态确认；地图说还在准备房就回 SEEK，绝不反向追门。
    #   `walk_commit_enabled=False` ⇒ 逐字节旧行为（D006）。
    walk_commit_enabled=True,
    walk_commit_min_forward_sec=0.45,
    walk_commit_min_frames=1,
    walk_commit_flip_px=120.0,
    walk_commit_area_drop_ratio=0.5,
    walk_commit_min_area=20000.0,
    walk_commit_hold_sec=0.9,
    walk_sec=3.0,           # WALK：按 W 直走的时长（≈能穿过整备房间的门）
    walk_servo=True,        # WALK 期间**边走边微调**朝向（门还在视野里才修）
    # ★★★ 2026-10-02 P0-1：**WALK 伺服的量纲修正**（与 ALIGN 同型 bug，此前漏在 WALK）。
    #   真机实锤（`logs/run_viewfix6.log` 21:45:44~46，第 8 局）：WALK 3.2s 发了 10 条
    #   微调，值在 **-1.00 / +1.00** 之间满幅来回跳，而门的面积 16813→16017 **几乎不变**
    #   （角色净位移≈0，人一直在原地转）⇒ 3s 兜底没穿门 ⇒ 交还 Explore ⇒ `EntryNode`
    #   在**准备房间**开图读到 `player=None` ⇒ 两连败 ⇒ 整局报废。
    #   根因（量纲）：旧式 `cmd = 门的屏幕偏差px / TURN_PX_PER_CMD(120)`，然后 `_drive`
    #   又把它乘回 120 ⇒ 等价于 `motion.turn(屏幕偏差px)` —— **把「屏幕像素」当成了
    #   「拖动像素」**。两个系数的真实关系是：
    #       屏幕 35 px/度（`px_per_deg` 实测） ｜ 拖动 0.092 度/px（`deg_per_px`）
    #     ⇒ 拖动 1px 的视角效果 = 屏幕 0.092×35 = **3.22px**
    #     ⇒ 旧式命令 **过冲 3.22 倍**：off=-35 → 命令让门移 +386px → 偏差反向 → 再转回来
    #       ⇒ 教科书式振荡（真机微调值正是在 ±1 之间跳）。
    #   ⚠️ 这与 ALIGN 段 2026-09-29 修的 `align_mode="px"` 是**同一个 bug**，
    #      当时只修了 ALIGN、**漏了 WALK**（WALK 藏在 `_drive` 的乘法里，不易看见）。
    #   修法：WALK 的修正也走**度** —— `deg = off / px_per_deg`，再由 `turn_deg` 换算成
    #      拖动像素。`walk_servo_mode="legacy"` ⇒ 旧行为一个字节不变（D006 可回退）。
    walk_servo_mode="px",   # "px"=新（off/px_per_deg 转成度）｜"legacy"=旧（off/TURN_PX_PER_CMD）
    walk_gain=1.0,          # 新量纲下的伺服增益（<1 更保守，防过冲）
    walk_servo_every=0.5,   # WALK 期间两次转向修正的最小间隔（秒）—— 0 = 每拍都发（旧行为）
    # ★ 0.5s 的依据：一次 minitouch swipe 阻塞 ~0.25s，主循环 tick 40ms
    #   ⇒ 每拍都发时"命令间隔≈0.29s"，反馈读到的仍可能是**上一拍那条命令之前**的帧。
    #   取 0.5s = 单条命令耗时的 2 倍，留够"转向到位 + 重绘"的时间。
    #   ⚠️ 它只影响**修正频率**，不影响按 W 前进（W 是**有状态**的键，按住就一直走）。
    lost_need=2,            # 蓝带连续归 0 这么多次 → 判定"已穿过门、进了关卡"
    # ★★ 2026-12-06（b24，D006 可回退）：**WALK 蓝带消失最小保持时间**。
    #   常驻 WGC 下帧间隔从 ~600ms 降到 <5ms，`lost_need=2` 按帧数计只相当于
    #   ~80ms（旧慢 WGC 约 1.2s）⇒ 角色还没跨过门框就停步开图确认
    #   （真机 `journal_20261206_144543.log`）。>0 时，蓝带消失达 `lost_need` 后
    #   仍保持 W 按住、轮询补等满这么多秒；中途门重新出现则取消收口继续走。
    #   0.0 = 旧行为（只按 `lost_need` 拍）。
    lost_hold_sec=0.75,
    # ★★ 2026-12-06（b26，D006 可回退）：**`lost_hold` 里忽略极边缘蓝光残片**。
    #   事故（同 17:09 局 17:11:25/35/40 与 `155415` 15:57:11）：角色走近门洞、蓝带
    #   已归 0（0/31）进入 `lost_hold_sec` 轮询；期间 `PORTAL_ROI` 左边界 x1=300
    #   扫到门侧残片蓝光（面积 7866~7902、x=333、off=-614~-634px）⇒ 旧逻辑误判
    #   「门重新出现」取消收口，紧接着 `abs(off)>walk_rebreak_off_px` 急刹停步、
    #   左转 -30° 追墙角蓝光。开启后：`abs(center_x - 准心x) > walk_rebreak_off_px`
    #   的闪现蓝块不取消收口（继续走完 hold 后正常 `_finish_walk`）。
    #   `False` = 旧行为（D006）。
    lost_hold_ignore_edge_enabled=True,
    # ★★ 2026-12-06（b24，D006 可回退）：**`_finish_walk` 开图确认前先松 W**。
    #   穿门后按住 W 进 `_finish_walk` 调 `confirm_player()`（开图期间不许移动/拖动），
    #   以及确认失败回 SEEK / 交还 Explore 时，旧代码全程不松手
    #   ⇒ 角色一边按着 W 撞墙前冲、一边被 SEEK/ALIGN 对准大门，彻底跑偏。
    #   False = 旧行为（不松手，一个字节都不变）。
    stop_walk_before_confirm_enabled=True,
    # ★★ 2026-09-30 凌晨 **用户 ground truth**（推翻了"蓝带归 0 = 已穿门"这条）：
    #   「没有玩家标记是因为你**还在准备房间（有倒计时那个）**，
    #     只有**出了那个房间**才有**黄色角色雷达**」
    #   ⇒ 出房间的**唯一可靠判据 = 地图上有黄色玩家标记** ⇒ 蓝带归 0 之后要**开图确认一次**。
    #   真机代价（不确认的后果）：角色被交给 `Explore` 后在**准备房间里乱走** ——
    #   `寻路扫描` 88 次 / `寻路前进` 0 次 / 背包峰值 60 / 地图 `player` 0/5。
    #   ⚠️ 三态：读到=True（出去了）/ 开图成但没标记=False（**还在房间 → 回 SEEK 重来**）/
    #      开图失败=None（**不下结论**，按旧逻辑交还 Explore）。
    #   ⚠️ **可回退**：`verify_player=False` → 旧行为一个字节不变（D006）。
    verify_player=True,
    verify_max_rounds=3,    # 最多"走一轮→确认→没出去→重来"几次（别把整局耗在门口）
    # ★★★ 2026-10-02 P0-1 续：**一轮直走走完不再无脑交还 —— 先做一次独立出门确认。**
    #   真机问题（v6 第 8 局）：`walk_sec=3.0` 到点时门**仍在视野**（面积 16017）⇒
    #   走的是「已直走 3.2s → 交还 Explore」这条**兜底边**，**一次确认都没做过** ⇒
    #   角色还在准备房间就被交出去 ⇒ `EntryNode` 开图读不到玩家标记 ⇒ 两连败 ⇒ 整局报废。
    #   ⚠️ 根因不是"确认没做"，是"**确认只在蓝带归 0 那一刻做**"：蓝带没归 0
    #      ⇒ 这条唯一能证明"人真的出了房间"的判据一次都不跑 ⇒ 唯一的出边是兜底。
    #   修法：一轮走满时开图确认一次（`nav.confirm_player` 三态）——
    #      · True  → 真的出去了 ⇒ 交还 Explore（**成功**，哪怕是兜底边发现的）；
    #      · False → **还在房间里** ⇒ 再走一轮（最多 `walk_extend_max` 轮，有界）；
    #      · None  → 读不出（不下结论）⇒ 交还 Explore（**旧行为，一个字节不变**）。
    #   ⚠️ 确认由 `nav.confirm_player` 做，它**自己开关图**（幂等只读）。开图期间用户明令
    #      「不能移动视角」⇒ 本相位在开图前**先松手**，确认后强制重发一次前进键
    #      （键盘有状态，松过就必须重按）。
    #   ⚠️ **可回退**：`verify_on_walk_timeout=False` ⇒ 到点直接交还（旧行为，D006）；
    #      `walk_extend_max=0` ⇒ 确认到"还在房间"也交还（只保留"提前确认成功"这一条好处）。
    verify_on_walk_timeout=True,   # 一轮走满时先开图确认再决定（False = 旧行为）
    walk_extend_max=2,      # 确认"还在房间"时最多再走几轮（0 = 不延长）
    # ★ 2026-12-05 夜（b17）：**交接双确认**（默认开）。
    #   23:09 局只用了 10 秒就交棒（`已确认出了准备房间（开图读到玩家标记）`），
    #   而相机还残留 −19° ⇒ EntryNode 一开局就锯齿+过冲。单帧"读到玩家标记"只能
    #   证明"人在关卡里"，不能证明"已离开门口、姿态可控"。⇒ 连续两次独立开图都
    #   读到标记才交还，中间再走一段（顺带多离开门口一点）。
    #   ⚠️ `handoff_double_confirm=False` ⇒ 逐字节旧行为（D006）。
    handoff_double_confirm=True,
    # ★★★ 2026-10-02 P0-1：兜底超时 **12 → 20s**（唯一的"绝不无限走"保证，仍是有界的）。
    #   为什么要抬（算术，不是拍脑袋）：本状态现在**合法**的耗时上限 =
    #     SEEK 扫视（v6 实测 ~4s；最坏 11×35°）+ ALIGN（~1s）
    #     + WALK `walk_sec`×3 轮（3×3=9s，v6 只走 1 轮）
    #     + 每轮一次开图确认 ×3（每次 ≈1.7s：open_wait 0.8 + 读 + close_wait 0.35）
    #     ≈ 4 + 1 + 9 + 5 = **19s**。
    #   ⇒ 12s 会在第三轮走路中间就把状态砍掉（等于白走），所以抬到 20s。
    #   ⚠️ 它**仍然是有界的兜底**（"任何情况都不会无限走"这条性质不变）；
    #      真要在门口耗更久的，说明门这条路本身不通，交还 `Explore` 让上游重判才对。
    max_sec=28.0,           # 整段兜底超时（秒）→ 无论如何交还 `Explore`
    # ★★★ 2026-12-07 b37 P0-4（D006 可回退）：**轮次 + 墙钟双闸** ★★★
    #   事故（同 22:19 局）：`max_sec=28` 按墙钟一刀切，本局 4 次对准+WALK 已烧 25s，
    #   第 1/3 轮重试刚开头就被切走（`_seek_rounds=0`）。
    #   现在：`verify_min_rounds` 内不因 `max_sec` 交还（继续完成下一轮）；
    #   `max_sec_abs` 是绝对墙钟上限（防死循环），到点无条件交还。
    #   `verify_min_rounds=0` ⇒ 逐字节旧纯墙钟行为；`max_sec_abs=0.0` ⇒ 不设绝对上限。
    verify_min_rounds=2,
    max_sec_abs=75.0,
    # ★ 2026-12-06（b19）：20 → 28。本局实际用时 18s 就被 SEEK 用尽：首走 3s + 两次
    #   开图确认 ~4s + 回 SEEK 重扫 7s + 对准 1s ⇒ 还没走第二轮就只剩 2s。
    #   抬到 28s 只影响"门口这条路本来就不通"的失败局；`enabled=False` 仍可整体回退。
    # 进关卡后要做的收尾（走完门的下一拍）：什么都不做 —— 交给 `Explore`。
    # ⚠️ 不要在这里开地图/读背包：那一拍 `Explore` 自己会做（且它有 `_prep_hold` 兜底）。
    # ★★ 2026-12-06（b26，D006 可回退）：**Explore 确认仍在准备房间 → 有界重返穿门**。
    #   事故：17:12:02–17:13:20 `Explore` 连续 6 次探出准备房间指纹
    #   （`map=True, player=None, panel=False`），但 b21 兜底只认室内、失败后无路径
    #   回到 `EnterGate` ⇒ 整局 11 分半钟困在准备房间对着书架空转。
    #   开启后：定期只读探图明确命中准备房间指纹、且非准备倒计时/未达撤离阈值时，
    #   有界重返 `EnterGate` 穿门。`False` = 旧行为（D006）。
    explore_prep_reentry_enabled=True,
    # 单局最多通过 `Explore` 重返 `EnterGate` 的次数上限（有界；`<=0` 等价关闭）。
    explore_prep_reentry_max=2,
    # 距上次重返 `EnterGate` 或上次 `EntryNode` 失败的最短冷却秒数（防原地抖动）。
    explore_prep_reentry_cooldown_sec=12.0,
    # ★★★ 2026-12-07 b32 P0-2（D006 全部可回退）：**ALIGN 丢门前先等转向稳定** ★★★
    #   现场（`journal_20261207_115303.log` L278-314）：WGC 取帧 <5ms，发完 `turn_deg(-30)`
    #   立刻读到 unsettled 瞬时帧（found=False）⇒ 旧逻辑在 `_settle_align` **之前**
    #   就 `if not found: SEEK` ⇒ 转向还没走完就掉回盲扫。
    #   开启后：ALIGN 首帧 not found 且 `_just_turned` 时，先 `_settle_align` 等稳定并
    #   重抓重读；稳定后门回到视野 ⇒ 留在 ALIGN。
    #   ⚠️ D006 回退：False = 旧行为（not found 直接回 SEEK，不等稳定）。
    align_settle_before_lost_enabled=True,
    # ALIGN 里连续 not found 的宽限拍数：不足该拍数先留 ALIGN（补抓一帧），满了才回 SEEK。
    #   单帧遮挡/闪光抖动（角色身体挡住门中心、1 帧 shimmer）不再 1 拍就放弃对准。
    #   ⚠️ D006 回退：<=1 = 旧行为（1 拍 not found 立即回 SEEK）。
    align_lost_grace_ticks=2,
    # ★★★ 2026-12-07 b32 P0-2（D006 全部可回退）：**SEEK 跟随最近一次 ALIGN 转向方向** ★★★
    #   现场（同上 L278-314）：ALIGN 刚向**左**转 -30°（门在 off=-426px）就丢门掉 SEEK，
    #   而 SEEK 旧逻辑**永远 +35°（顺时针）** ⇒ 立刻把刚才的左转抹掉，左右 ping-pong
    #   7 次直到 `look_max_steps=11` 耗尽。
    #   开启后：丢门时按 `_last_align_deg` 的符号定 SEEK 方向（-30° → 继续 -35°）。
    #   ⚠️ D006 回退：False = 旧行为（SEEK 永远 +look_step_deg）。
    seek_follow_last_turn_dir_enabled=True,
    # ★★★ 2026-12-20 b50 P0-2/P0-3（D006 可回退）：**准备房「同拍读数跳变 → 重读」+ 转向实测遥测** ★★★
    #   b49 真机 `journal_20261220_220822.log` 22:09:57~59 + prep_diag 108 帧/局实录：
    #   同一拍里拍首读门 x=1117（off +157），`_settle_align` 复读却是 x=724（off −236，
    #   0.45s 内跳 393px≈41°）⇒ ALIGN 拿复读直接发转向 ⇒ 命令建在"镜头还在动"的
    #   读数上 ⇒ b46「越转越远守卫」立刻判失效 → 停转直接走 → WALK 0.45s 又 rebreak
    #   → 死循环，直到 11 步扫视（同拍 prep_diag 帧间相关实测 |dx|≤10px：几乎零位移）。
    #   开启后：复读与拍首读数差 > `align_read_jump_px` ⇒ sleep(`align_read_jump_wait_sec`)
    #   + grab + 重读，最多 `align_read_jump_tries` 次；仍跳变也照常往下走（有界）。
    #   同时 `align_turn_telemetry_enabled` 每条转向命令后补一行「转向实测：命令 X° ·
    #   off A → B（Δpx，预期 px）」——下次真机可直接判读转向通道到底给了多少位移。
    #   False ⇒ 逐字节旧行为（D006）。
    align_read_jump_reread_enabled=True,
    align_read_jump_px=160.0,
    align_read_jump_tries=2,
    align_read_jump_wait_sec=0.25,
    align_turn_telemetry_enabled=True,
    # ★★★ 2026-12-21 b53 P0-1/P0-2（D006 全部可回退）：**开场镜头稳定闸 + 扫视帧差核验** ★★★
    #   事故（b52 `journal_20261221_094237.log` + prep_diag 44 帧逐帧相关回放）：
    #   进局后 ~3.5s 游戏自己在放开场镜头滑入（大门 x 1528→1465→1412→671→176→
    #   125→110→消失；命令正负都同向大幅移动）⇒ 此间读门/发扫视都建在"运动中的
    #   画面"上：首读 46098/1528 → +15° 后跳 -254 → -15° 后跳 -784 → 越转越远 →
    #   丢门；随后第 1 轮 11 步 -35° 扫视**画面零变化**（corr 0.92~0.998，转向被
    #   开场锁输入吞掉）却白烧 11 步交还 Explore → 角色一直在准备房。
    #   修：① 画面还在动（相隔 `entry_stable_gap_sec` 两帧缩略图相关 < `entry_stable_corr`）
    #          ⇒ 一令不发，等稳重读（有界 `entry_stable_max_wait_sec`，超时照常开始）；
    #       ② 扫视每步发令前存缩略图，settle 后重抓比对：相关 ≥ `seek_turn_verify_corr`
    #          ⇒ 判「转向没生效」计一步；连续 `seek_dead_steps` 步 ⇒ 换向 + 等
    #          `seek_dead_wait_sec` + 步数清零重扫（最多 `seek_dead_max_retries` 次），
    #          仍零变化 ⇒ 提前交还 Explore（不再白烧 11 步）。
    #   ⚠️ D006 回退：`entry_stable_enabled=False` ⇒ 不等稳；`seek_turn_verify_enabled=False`
    #      ⇒ 不做帧差核验/死通道处置（均逐字节旧行为）。
    entry_stable_enabled=True,
    entry_stable_gap_sec=0.20,
    entry_stable_corr=0.90,
    entry_stable_max_wait_sec=5.0,
    seek_turn_verify_enabled=True,
    seek_turn_verify_corr=0.90,
    seek_dead_steps=2,
    seek_dead_wait_sec=1.5,
    seek_dead_max_retries=2,
    # ★★★ 2026-12-24 b54 P0（D006 全部可回退）：**无输入镜头漂移守卫 + 门读数一致性** ★★★
    #   b53 真机四连败：准备房期间脚本未发任何转向，镜头却连续整圈自转（prep_diag
    #   门 x=1118→...→45 消失）。旧逻辑先 `if found` 切 ALIGN、后等稳，且 ALIGN
    #   等稳超时一次即永久 `_align_stable_skip=True`；扫视到纯色墙面 corr≥0.90 又
    #   被当成「转向没生效」换向/提前退出。现在：
    #     ① SEEK/ALIGN 在「接受门/发转向」之前先过 `_gate_scene_stable`：画面还在动
    #        ⇒ 一令不发，按 `camera_guard_reset_interval_sec` 反复释放输入并关闭
    #        相对鼠标；超过 `entry_stable_max_wait_sec` 判漂移继续复位，超过
    #        `camera_drift_timeout_sec` 放弃本轮返回 Explore（不进入对准）。
    #     ② 不永久 skip；`seek_accept_min_area` 过滤小面积蓝色反光（真实斜视角
    #        门 40k~70k 仍接受）；等稳前后两帧门位差 > `seek_confirm_dx_px` 或
    #        面积变化比 > `seek_confirm_area_ratio` 暂不接受。
    #     ③ `seek_dead_keep_direction_enabled=True`：帧差核验偏低只记日志，保持
    #        原方向扫满 `look_max_steps`（不反向、不提前交还）。
    #   ⚠️ D006 回退：`camera_guard_enabled=False` 走 b53 旧等稳语义；
    #      `seek_dead_keep_direction_enabled=False` 退回 b53 换向/提前退出。
    camera_guard_enabled=True,
    camera_guard_reset_interval_sec=1.0,
    camera_drift_timeout_sec=12.0,
    seek_accept_min_area=15000,
    seek_confirm_dx_px=24.0,
    seek_confirm_area_ratio=0.35,
    seek_dead_keep_direction_enabled=True,
)


# ---------- 开局补齐道具（`core/loadout.py`）----------
# ★★ 2026-09-30 凌晨 **用户 ground truth**：
#   「购买的六件套肯定是正常的，肯定是因为你**输了一局又清空背包了**，
#     **你每次输掉一局都得补**」
#   ⇒ 补道具**不是一次性动作，而是每局开跑前的例行步骤**（和 `REPAIR` 维修同一个位置、
#     同一个道理：`Prepare` 里"确认在大厅"之后、点「开始推演」之前跑一次）。
#   缺了它：输一局 → 道具全掉 → 下一局没有嗅盒/信仰/烟炉/眼（**嗅盒是负重加速件**）。
#   ⚠️ **可回退**：`enabled=False` → 一个字节都不走（D006）。
#   ⚠️ **失败不阻断进局**：补不齐就记日志继续（和维修同一条口径）——
#      卡在大厅比"少一件道具"更糟。
#
# ★★ 2026-09-30 用户第二次修正（原话）：
#   「**你测室外的话就别买道具了**，要不然每次到时间都损失六个道具。
#     **没有道具消耗就放心测吧**，等室内我们再买道具」
#   ⇒ 理由是真的：**输一局道具全掉**，而室外段（准备房间→室外→门外）用不到
#     任何一件道具（嗅盒是负载加速件、武器/信仰是局内用），所以每局买六件
#     **纯属白亏墨迹**。⇒ 默认改成 **False**，等测室内/产出段再 `--loadout on`。
#   ⚠️ 关掉**只影响"进局前买不买"**，**不影响**这两条（都已单独查过）：
#      · 开局切武器 `_Base._arm_weapon` —— 独立通路，只按槽位键，空背包也无害；
#      · 空背包模态框 `Prepare._confirm_empty_bag` —— 照常自动点掉，
#        所以"背包为空 → 每局弹窗"不会让状态机卡在大厅。
LOADOUT = dict(
    # ★★ 2026-10-21（用户拍板）：**默认改 True**——项目已进入室内产出段
    #   （start_at=31 绿4 路线 + 夜视仪需要道具），原"室外段别买"的前提已过；
    #   输一局道具全掉（用户 2026-09-30 第一条 ground truth）⇒ 每局必须补。
    #   六件套 = 73000 墨迹/局（3×8000 嗅盒 + 20000 信仰 + 4000 烟炉 + 25000 谎言之眼）。
    #   ⚠️ **可回退**：`--loadout off` 显式关（室外纯导航实验时省墨迹，D006）。
    enabled=True,
    evid_dir="logs/loadout",   # 证据帧落盘目录（每一步失败都存帧，便于复盘）
    # ★★★ 2026-10-21（用户拍板"开局前检查背包物品位置"）：
    #   在**购买之前**先做一次**背包摆位**（`core/loadout.py::BagArranger`）——
    #   收回仓库 / 从仓库加回 / 拖拽互换，**全部免费**（一分墨迹都不花）。
    #   为什么必须摆在购买前面：实测（`logs/_m8.png`）**仓库里就有**谎言之眼×2、
    #     上膛的猎枪×2 ⇒ 多数局**根本不用买**，先买就是白烧 45000 墨迹。
    #   `arrange=False` → 一步都不走，退回"只购买"的旧链路（D006 可回退）。
    arrange=True,
    # ★★ 槽位**身份**校验收紧（`loadout.check(strict=...)`）：
    #   原来槽 1~4 只判"占用"、**从不看名字** ⇒ 上一局遗留的串位永远发现不了，
    #   实测代价：重复买了一份谎言之眼（25000 墨迹）。默认 True = 按名字比对。
    #   `False` → 退回"只数占用"的旧口径（OCR 整页读不出名字时的应急让步）。
    strict_slots=True,
    # ★★★ 2026-10-21 用户拍板（原话）：
    #   「你槽位都带满了，你只需要带前面两个就行了，其他撤掉，带了也出不来，浪费了」
    #   随后澄清：「我这里的'带了也出不来，浪费了'的意思是，**目前我们脚本还不具备
    #   跑完一局的能力**，你带进去不就浪费了吗」
    #   ⇒ **真实理由**：脚本现在还跑不完一局（大概率失败收场），而**输一局道具全掉**
    #     ⇒ 多带一件就是白亏一件。清单本来就只要槽 1/2 两件，槽 3~6 空着最省。
    #   ⇒ True = 摆位时把清单外（槽 3~6）的道具**收回仓库**（免费、不销毁）。
    #   ⚠️ **等全链路跑通（完整一局 + 成功结算）后应改回 False** —— 那时多带才有意义。
    #   `False` → 保留槽 3~6 原样（D006 可回退）。
    clear_extra=True,
    # ---------- 商店跨页浏览与强制买齐门禁（2026-11-29，D006 可回退） ----------
    # 商店商品扩容后，谎言之眼等被顶出「全部」首屏；按分类切页+滚屏补找，
    # 并在 Prepare 强制校验买齐两件套（失败自动重试，耗尽拦截「开始推演」防空背包进局）。
    shop_browse_enabled=True,
    shop_scroll_max=2,
    require_success=True,
    max_retries=2,
    retry_interval_sec=3.0,
    # ★ 2026-12-16 b39（D006 可回退）：Prepare 采购拦截节流与超时自愈重购
    fail_block_log_interval_sec=15.0,
    fail_recover_retry_sec=30.0,
    fail_recover_max_rounds=3,
    # ⚠️ 没有"整条链超时"这个参数：每一步（开图/OCR/点击/结算）都有自己的超时与停手口径，
    # 期望清单 = 用户指定（**顺序即槽位**：3 嗅盒落在槽 1/2/3、信仰落槽 4；
    # 最后两件无顺序要求）。单一真源在 `core/loadout.py::WANT`，这里不再抄一份。
)


# ---------- 嗅盒（提神嗅盒）：**自动开 + 开了就跑**（`core/sniff.py`）----------
# ★ 2026-09-29 用户指定「全自动：自动开 + 开了就跑」。依据是用户自己的四句原话：
#   ① 「123 都是提神嗅盒，4 是武器」（槽位语义，每局固定）
#   ② 「手持嗅盒时点左键 = 启用/取消嗅盒，**不是攻击**」
#   ③ 「切武器会把嗅盒 buff 顶掉（**加速/免体力**消失）」
#   ④ 「负重（大）时体力消耗越快、移速越慢 → 用提神嗅盒抵消体力消耗」
#   ⑤ 「**开启嗅盒时应该要跑动才对，不然浪费了**」（看到真机后的反馈）
# ⚠️ 动作链 = 按槽位键（幂等）→ 点左键（**toggle**）→ **复读校验**；
#    「已开着 → 绝不碰」是结构性封堵（`core/sniff.py::plan_load_sniff`，有离线断言）。
SNIFF = dict(
    # ★★ 2026-09-29 用户第三次修正嗅盒策略（原话）：
    #   「**嗅盒还是别开局开，只有负重的时候再开**，开局默认检测道具选择 4 号位的武器，
    #     嗅盒只是**加速**，我们先测**无嗅盒的稳定路线**，再把加入嗅盒功能做成**可打开关闭的开关**。」
    #   ⇒ ① **总闸默认关**：先跑"无嗅盒"的稳定路线，把探索/撤离链跑绿了再谈加速；
    #      ② 开局手持 = **4 号位武器**（见 `WEAPON_ON_ENTRY`），不是嗅盒；
    #      ③ 嗅盒永远只是"负重时的加速件"，不是开局必需品。
    #   想开：把这里改成 True（或在 launch 脚本里覆盖），嗅盒链立刻生效（其余代码不用动）。
    enabled=False,     # 总闸：关掉 → `Explore` 一次都不调（纯 cv2 读数也不读）
    poll=0.6,          # 读数节流（`ItemSlotReader` 纯 cv2，单次实测 1.9ms）
    settle=0.35,       # 按槽位键 / 点左键之后等界面反应的秒数
    nochange_limit=2,  # 连续这么多次「点了左键却没读到黄条」→ 停用本链（不连按）
    # ★★ 2026-09-29 真机实测后新增的两道「别把 buff 自己顶掉」的闸：
    #   现象（`logs/live/run_breakout.log` 10:32:46 / 10:16:06 两处，一模一样）：
    #     `✔ 已启用（槽1 黄条亮）` → **1 秒后** `★ buff 在 → 没了`
    #     → 立刻又 `负重=medium → 换上嗅盒（按 1）` —— **按槽位键会切手持**
    #     → 用户 ground truth：「**切武器会把嗅盒 buff 顶掉**」⇒ 开→被自己顶掉→再开，**白烧嗅盒**。
    #   根因（离线实测）：`ItemSlotReader` 判据本身是**准的**（四条独立验证），
    #     但**条会随耐久变短**（`bars_1.png` 实测槽1 只剩 **12 蓝像素** < `ITEM_BAR_MIN_PX=40`
    #     ⇒ 判 `none`）。条长在阈值附近 → `active` 就地在 True/False 间抖
    #     （10:32:20~42 **全程没有任何按键**，`active` 自己翻了 12 次）。
    #     ⇒ 单看一拍就动手 = 拿噪声当信号。
    #   修法：① `off_confirm` —— 必须**连续**这么多次读到"没开"才允许动手；
    #        ② `hold_sec`  —— 刚开成功后的冷却期内**绝不重复按**（切手持就是自杀）。
    off_confirm=3,     # `active` 连续报 False 这么多次才算"真的没了"（杀阈值抖动）
    hold_sec=6.0,      # 成功开起来之后的冷却秒数（期内不重复按槽位键 / 不点左键）
    # 触发档：负重达这两档才主动开。**想更激进**（几乎一直开）可加 "light"。
    tiers=("heavy", "medium"),
    weapon_slot="4",   # 武器槽 —— **绝不误按**（换上去也没用，还占着武器位）
    # ★★ 2026-09-29 「别开局开」的两道新闸（真机 + 离线双证据，见下）：
    #   现象：10:32:11 开局基线读数 **light**（正确、没开）；**34 秒后**读到 `medium`
    #         → `换上嗅盒（按 1）`。可那一整局角色**卡在出生房间**（300s 连走 5 轮
    #         都读不到地图玩家标记）⇒ 那个 medium 大概率是**场景暖色的误报**。
    #   离线复扫（`LoadReader` 跑遍 `logs/**` 全部真机帧，2026-09-29 13:3x）：
    #     · 出生/局内帧 `z_now.png` → **light**（对）
    #     · 但**非局内画面**（大厅「开始推演」`session_probe/now.png`、
    #       整备房间 `wait_5.png`/`wait_10.png`/`ready0.png`/`pre_run.png`/`z3.png`）
    #       → 一律误报 **medium**（黄 1800~4840 px，`:1841`/`:1819`/`:4841`…）
    #     ⇒ ROI(934,706,1014,788) 在**没有负重剪影**的界面上盖到了暖色 UI/立绘。
    #   ⚠️ 注意 `plan_load_sniff` 只挡得住 `load is None`（画面尺寸异常），
    #      挡不住"非局内的假 medium" —— 出生房间恰好**有**局内 HUD，
    #      `LobbyWait` 那道「准备」闸也放行了 ⇒ 只能在本层加闸。
    #   两道闸各挡一头：
    #     `load_confirm`  —— 杀**零星误报**（转身扫到暖色 → 单拍 medium）；必须连续同档。
    #     `min_enter_sec` —— 杀**开局整段窗口**（出生房间/门刚开，怎么读都不算数）。
    load_confirm=3,      # 负重档必须**连续** N 次读到同一档，才算数（单拍不算）
    min_enter_sec=20.0,  # 进局后这么久内 **绝不**开（把开局误读窗口整段封掉）
    #   ⏳ 打开总闸前的**待办**：本层的两道闸只是"降低误报"，不是"判准局内"。
    #      更硬的判据应是「**地图上有没有玩家标记**」（＝真在关卡里，已有成对铁证）——
    #      但那要开图（G）+ 读图，代价 1~2s，不适合挂在嗅盒的 0.6s 轮询上。
    #      本轮先按上面的去抖实现；等无嗅盒路线稳了再统一处理（见工程笔记待办）。
)


# ---------- 开局手持：**默认切到 4 号位武器**（`tasks/states.py::Explore`）----------
# ★ 2026-09-29 用户指定：「**开局默认检测道具选择 4 号位的武器**」。
#   槽位语义（用户 ground truth，每局固定）：`1/2/3 = 提神嗅盒`、`4 = 武器`。
#   为什么开局必须先把手持切到武器：
#     · 手持**嗅盒**时点**左键 = 嗅盒开关**、**不是攻击** ⇒ 拿嗅盒出门＝遇到怪没法打；
#     · 手持武器时左键才是攻击。
#   ⇒ 门一开（`Explore` 第一拍）就按 `slot`。按槽位键是**幂等**的（只是"选槽"），
#     无论当前手持什么都安全；且此刻**还没开嗅盒**（嗅盒触发档是 medium/heavy，
#     开局是 light + `min_enter_sec` 冷却）⇒ 不存在"把嗅盒 buff 自己顶掉"的问题。
#   `enabled=False` 或 `slot=None` → 这一步整个不做（灰度可回退）。
WEAPON_ON_ENTRY = dict(
    enabled=True,
    slot="1",          # ★ 2026-10-21 用户拍板：武器挪 **1 号位**（打怪手持，见 core/fight.py）
)

# ---------- 奔跑态（2026-11-24 用户真机纠正：PC 是点一次鼠标右键）----------
# ★ 用户原话：「开局点一次鼠标右键进入到奔跑状态」；加页手记的奔跑是**状态切换**，
#   点一次进入后保持，再点一次会切回走路 ⇒ 一局只做一次（同 `_arm_weapon`）。
#   ⚠️ 旧实现按 `shift`，`docs/操作手册.md` 标注「未验证」；本轮改为 PC 右键，
#      并保留 `method="shift"` 作为 D006 回退（MuMu/IPC 没有右键时自动回落）。
#   ⚠️ **可回退**：`enabled=False` → 一个键都不发。
RUN_ON_ENTRY = dict(
    enabled=True,
    method="right_click",          # right_click | shift
    right_click_xy=(960, 540),     # 点右键前把光标放到游戏画面中央，避开 UI 按钮
    right_click_hold_ms=70,
    # ★ 2026-12-04 Step6 P0（104517.log 实证）：开局右键前先查左下角跑步图标，
    #   已亮黄(奔跑)再点一次会反切回走路。D006 回退：False = 旧无条件右键。
    check_icon_enabled=True,
    # ★ 2026-12-05 fix_b8（journal_20261205_144828 真机 · D006 可回退）：
    #   开局「先开图确认是否出了准备房间」还没关图就发右键 (960,540) → 落在地图 UI
    #   上被吞；act 仍返回 True → run_armed 置位 → 整局不再重试。
    #   True = 发右键前先用地图闸确认，真开着就闭环关图再点右键。
    #   D006 回退：False = 旧行为（不判图、不关图，直接右键）。
    run_arm_close_map_first_enabled=True,
    # ★ 2026-12-07 b33（统一可配置奔跑切换键 · D006 可回退）：
    #   四处「切奔跑态」共用同一套解析（core/motion.py::trigger_run_toggle）：
    #   `_arm_run` / 室外返程重断言 / 稳定走路补切 / 开图期关图补切。
    #   True = 按 `key` 解析（键盘键或鼠标键）；False = 逐字节旧行为
    #   （只有 `_arm_run` 看 `method`，global_route 三处硬编码 right_click）。
    run_key_unified_enabled=True,
    # 可选覆盖令牌（shell/CLI 注入）：shift | capslock | c | mouse_right |
    # mouse_middle | mouse_x1 | mouse_x2 ...；None/"" → 回退 `method`。
    key=None,
)

# ---------- 停止终闸（2026-12-11 · D006 可回退）----------
# 跨进程生命周期的第二道防线（第一道在 engine 输入层，由另一子代理实现）：
# 主侧停任务后，子会话 engine 仍可能在发相对鼠标转向；本闸在状态机层兜底——
# 停止信号 `ctx.task_stop_requested`（无参可调用、返回 bool；缺省按未停止处理）
# 置位后：① `_Base.act()` 拒绝本次动作，先 `motion.stop()` + `inp.release_all()`；
# ② `EnterGate` 进 SEEK/ALIGN 前与每拍开头复查同一信号，停止后不再扫视/对准。
# ⚠️ D006 回退：`enabled=False` ⇒ 整段关闭，行为与旧版逐字节等价。
STOP_GATE = dict(
    enabled=True,
    # EnterGate 相位终闸：停止后不进 SEEK/ALIGN、不发 `motion.turn_deg`。
    # False = 只保留 act() 总闸；旧版 EnterGate 行为不变。
    entry_gate_stop_guard_enabled=True,
    # ★ C. 准备房三连采样（2026-12-11）：EnterGate 第一次允许转向前，要求连续
    #   n 次采样 `prep=False`；任何一次 `prep=True` 立即清零计数并原地等待。
    #   `0/1` = 回退旧行为（单帧 False 即放行），与旧版逐字节等价（D006）。
    #   生产默认 3（防单帧 OCR 丢字误放行）；回归钉子：selftest 断言本值 == 3。
    entry_prep_confirm_n=3,
    # ★ A5b 转向/位移速率上限（防相对鼠标灵敏度被放大）：关闭 = 旧行为。
    turn_rate_cap_enabled=True,
    # `turn_deg` 每秒累计角度上限（°/s）；超限截断并记 `turn_cap`。
    turn_deg_per_sec_cap=720.0,
    # `move_relative` 单次 |dx|,|dy| 上限（px/tick）；超限截断并记 `turn_cap`。
    move_delta_tick_cap=120.0,
)


# ---------- 全局模态弹窗处理（2026-12-24 · D006 可回退）----------
# 真机 b54 首局实锤：进局后左下弹出「检测到您当前帧率过低，是否要降低画面精度？」
# 模态提示。它会吞掉 G/移动等输入，导致地图读不到玩家、角色原地僵死直到倒计时耗尽。
# 全局每 poll_sec 秒扫一次左侧弹窗带；只有同时读到标题关键词与「确定」才点击，
# 点「确定」降低画质，随后重置僵死看门狗继续原状态。
# D006：enabled=False 或 low_fps_enabled=False ⇒ 完全不做这一步（旧行为）。
GAME_DIALOG = dict(
    enabled=True,
    low_fps_enabled=True,
    poll_sec=1.0,
    low_fps_band=(0, 250, 650, 650),
    low_fps_title_keys=("帧率过低", "降低画面精度"),
    confirm_text="确定",
)

# ---------- 状态机 ----------
INITIAL_STATE = "Prepare"

# ---------- 目录 ----------
LOG_DIR = "logs"
TEMPLATE_DIR = "templates"
SHOT_DIR = "shots"
