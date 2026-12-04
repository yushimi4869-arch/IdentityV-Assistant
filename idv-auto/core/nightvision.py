# -*- coding: utf-8 -*-
"""夜视仪（Alt）：**进楼后自动打开一次**，并独立验证真的开了。

═══ 需求源头（主人 2026-10-01 真机原话）═══
    「这次脚本确实有了很大进步，室内能走动很多距离并且自动拾取也生效了，
      问题在于卡在了一个房间的栅栏处，不能只靠地图雷达，也要靠地图识别才行，
      **而且夜视仪没有打开**」

═══ 离线复核：这不是"没生效"，是**整条链根本不存在** ═══
全仓扫 `.py` 找夜视仪 / `alt`（`logs/_grep_nv.py`），只有三类命中，**没有一个在局内**：
    core/input.py:104        `IDV_KEYS["torch"] = "alt"`      ← 键位表（没人用）
    core/hud.py:1763         `class NightVisionReader`        ← 只读判据
    tools/selftest.py:2541   `test_night_vision`              ← 只跑 `pngshots/` 样本
`logs/_f11.log` 里 `alt` / `夜视` **零命中**；`Explore._arm_weapon` 只按了 `4`（武器）。
⇒ 所以本模块要做的就是"**把已标定好的判据接上一条动作链**"。

═══ 为什么判据必须是"变化量"（`hud.NightVisionReader` 已标定，别自己另发明）═══
`core/hud.py::NV_WORLD` 那段注释记着两件事，本模块**完全依赖**它们：
  ① 夜视仪是**只作用于 3D 世界的全屏色调增益**，不透明 HUD 一个像素都不变
     ⇒ 判据**只能取世界区**，且可以用 HUD 白字（`hud_ref`）当**光度基准**除掉采集增益漂移；
  ② **单帧判定不了**：世界区绝对亮度同时受"场景本身明暗"与"夜视仪"影响 ——
     亮场景关着灯 ≈ 暗场景开着灯，信息论上不可分。
     唯一可靠判据 = **按 Alt 前后的相对变化**（实测 ×1.303，阈值 `NV_RATIO_ON=1.12`）。
⇒ 所以本模块的形状是固定的：**静置采样 → 按 Alt → 再采样 → 比比值**。

═══ 归因保护（为什么要有它）═══
`tools/selftest.py:2577` 已经记过这个坑：**开嗅盒也会让世界区变亮**
（实测 ×1.14 ≥ `NV_RATIO_ON`）⇒ 只凭"变亮"会把嗅盒误判成夜视仪。
本模块的对策是**结构性**的，不是靠调阈值：
  · 采样窗口内**只发一个动作**（alt），前后各采一次；调用方必须让出这一拍；
  · 采样前后各读一次 `ItemSlotReader` 的嗅盒状态，**状态变了就不下结论**（返回失败，
    下一拍重试）—— 那说明画面变亮是嗅盒/别的东西造成的，不是 alt 造成的。
  · 比值不达标 → **不算成功**，按 `max_try` 有界重试；用尽就**诚实停用**（记日志），
    绝不改成"假设它开了"。

═══ 触发时机（主人指定）═══
「**进楼后（首次 indoor 判定成立）立即开一次，之后不再动**」。
判据输入 = `indoor`，由调用方（`tasks/states.py::Explore`）给：
  · `ENTRY_NODE["enabled"]=True` → `indoor = ctx.entry_node_done`
    （= 项目里**唯一**"已独立确认进楼"的信号，它的定义就是"开图已不是室外那张图"，
      有 48 号回归钉着，语义与"indoor 判定成立"完全重合）；
  · `ENTRY_NODE["enabled"]=False` → `indoor = True`（没有更细的信号可用，
    退化成"进局即开"；**这是刻意的、写在注释里的退化**，不是漏判）。

⚠️ 为什么不做"按世界亮度判断暗了才开"：`NV_WORLD` 的注释已经说明单帧亮度**不可分**，
   没有真机样本能定"多暗算暗"⇒ 按 D018（薄样本的空档可能是巧合）先不做。
⚠️ **可回退**（D006）：`config.NIGHT_VISION["enabled"]=False` ⇒ `Explore` 一次都不调它，
   一个字节都不变。
"""

import time

import config

# 夜视仪的按键与落点。★ 键位来源：`core/input.py:104` 的 `IDV_KEYS["torch"]="alt"`
#   + `hud.py:1557` 的槽位注释「alt = 夜视仪」+ `core/sniff.py:48` 同口径三处一致。
NV_KEY = "alt"
# 采样帧数：`hud.NightVisionReader.sample` 默认 5（取中位抗瞬间遮挡/闪白）。
#   ⚠️ 不要调到 1：单帧会被"画面正在淡入/火焰闪烁"污染，而本判据的余量只有 ~2.6×
#     （实测 ×1.303 vs 阈值 1.12）。
SAMPLE_N = 5

_SLOTS = None


def _slots_reader():
    """`hud.ItemSlotReader` 单例 —— 只为"归因保护"读嗅盒状态（见模块头）。"""
    global _SLOTS
    if _SLOTS is None:
        from . import hud
        _SLOTS = hud.ItemSlotReader()
    return _SLOTS


def _nv_reader():
    from . import hud
    return hud.NightVisionReader()


def _gate(name="night_vision", default=True):
    """读 `tasks.states.READY[...]`。读不到用 default（本链另有 `enabled` 总闸兜底）。

    ⚠️ 回读的理由同 `core/sniff.py::_gate`：`tasks.states` import 本模块的**调用方**
       ⇒ 顶层 import 会成环。
    """
    try:
        from tasks.states import READY
        return bool(READY.get(name, default))
    except Exception:
        return bool(default)


def plan_enable(indoor, sniff_before, sniff_after, ratio,
                enabled=True, done=False, tries=0, max_try=3):
    """纯函数（零副作用 → 可离线单测）：这一次按 alt，算不算**成功打开**？

    返回 `(ok, why)`。`ok=True` 才允许调用方把 `done` 置位、不再碰它。

    参数：
      `indoor`      进楼判定（True = 已确认在楼内）—— 不成立时**一个动作都不发**
      `sniff_before`/`sniff_after` 采样窗口前后的嗅盒 `active`（归因保护，见模块头）
      `ratio`       `NightVisionReader.ratio(before, after)`；None = 读数不可信
      `tries`       已经试过几次（有界重试）
    """
    if not enabled:
        return False, "总闸关着（config.NIGHT_VISION['enabled']=False）→ 不碰"
    if done:
        return False, "本局已经开过了 → 不再动（主人指定：开一次就够）"
    if not indoor:
        return False, "还没确认进楼（indoor 判定未成立）→ 不在室外白开夜视仪"
    if tries >= max_try:
        return False, ("已经试了 %d 次都没验到夜视仪真的打开 → **停用本链**"
                       "（诚实认输，不假装它开了）" % tries)
    if ratio is None:
        return False, "亮度读数不可信（采样帧抓不到 / 分母为 0）→ 不下结论"
    # ★ 归因保护：采样窗口里嗅盒状态变了 ⇒ 变亮可能是嗅盒造成的
    #   （`tools/selftest.py:2577` 实测嗅盒也让世界区变亮 ×1.14 ≥ NV_RATIO_ON）
    if bool(sniff_before) != bool(sniff_after):
        return False, ("采样窗口里嗅盒 buff 变了（%s → %s）→ **归因不清，不下结论**"
                       "；下一拍重试" % (bool(sniff_before), bool(sniff_after)))
    from . import hud as _h
    if ratio >= _h.NV_RATIO_ON:
        return True, "✔ 夜视仪已打开（世界区亮度 ×%.3f ≥ %.2f）" % (ratio, _h.NV_RATIO_ON)
    return False, ("按了 alt 但世界区亮度只 ×%.3f（< %.2f）→ **不算打开**"
                   "；第 %d/%d 次" % (ratio, _h.NV_RATIO_ON, tries + 1, max_try))


class NightVisionPolicy:
    """夜视仪策略：进楼后自动开一次 + 独立验证。跨状态复用（模块级单例，见 `policy()`）。"""

    def __init__(self, enabled=True, key=NV_KEY, settle=0.45, sample_n=SAMPLE_N,
                 max_try=3, retry_sec=3.0, log=None):
        self.enabled = bool(enabled)
        self.key = str(key)
        self.settle = float(settle)        # 按完 alt 之后等画面重绘（秒）
        self.sample_n = int(sample_n)
        self.max_try = int(max_try)
        self.retry_sec = float(retry_sec)  # 失败后至少隔这么久再试（别连环按）
        self.log = log

        # ---- 对外读数（写日志/回归用）----
        self.done = False       # 本局是否已确认打开
        self.tries = 0          # 本局试过几次
        self.ratio = None       # 最近一次比值（诊断用）
        self.why = ""           # 最近一次结论

        # ---- 内部状态 ----
        self._at = 0.0          # 节流时间戳
        self._inited = False

    # ---------- 局生命周期（供状态机通知）----------
    def reset_raid(self):
        """**离局**通知（回大厅）：清掉"本局已开"的标记 → 下一局重新开一次。

        ⚠️ 必须在 `Prepare.enter()` 调（回大厅 = 上一局结束）。
           不复位的话**第二局永远不会开夜视仪**（`done` 还是上一局的 True）——
           这与 `ctx.loadout_armed` / `ctx.evacuating` 是同一类坑。
        """
        self.done = False
        self.tries = 0
        self.ratio = None
        self.why = ""
        self._at = 0.0
        self._inited = False

    # ---------- 主循环 ----------
    def tick(self, ctx, now, act, indoor):
        """每帧调用（内部节流）。返回 `(handled, note)`。

        `handled=True` = **这一拍发了动作 / 占用了画面采样**，调用方应让出这一帧
        （与 `core.nav.NavBrain.tick` / `core.sniff.SniffPolicy.tick` 同契约）。

        ⚠️ `indoor` 为假时**直接返回 False**：绝不在室外白开夜视仪
           （室外开夜视仪没意义，还会污染室外帧的亮度读数）。
        """
        if not self.enabled:
            return False, ""
        if self.done:
            return False, ""
        if not indoor:
            return False, ""
        if self.tries >= self.max_try:
            return False, ""
        if now - self._at < self.retry_sec:
            return False, ""
        self._at = now

        nv = _nv_reader()
        cap = getattr(ctx, "cap", None)
        if cap is None:
            return False, ""
        if getattr(cap, "quarantined", False):
            return False, ""

        # ---- ① 采样前：世界亮度 + 嗅盒状态（归因保护的两个基准）----
        before = nv.sample(cap, n=self.sample_n)
        sniff_before = self._sniff_active(ctx)

        # ---- ② 按 alt（**唯一一个动作**）----
        if act is None or not act(ctx, "夜视仪：按 %s 打开" % self.key,
                                  _gate("night_vision"), ctx.inp.key_tap, self.key):
            # 闸拦了 → 一个状态都不写（但 `_at` 已经推过，下一拍再来）
            self.why = "动作闸拦下 / 没有 act 通道 → 没按"
            return False, ""
        time.sleep(self.settle)

        # ---- ③ 采样后：同样两个量 ----
        after = nv.sample(cap, n=self.sample_n)
        sniff_after = self._sniff_active(ctx)
        ratio = nv.ratio(before, after)
        self.ratio = ratio

        # ---- ④ 判 ----
        ok, why = plan_enable(indoor=True, sniff_before=sniff_before,
                              sniff_after=sniff_after, ratio=ratio,
                              enabled=self.enabled, done=False,
                              tries=self.tries, max_try=self.max_try)
        self.tries += 1
        self.why = why
        if ok:
            self.done = True
            if self.log:
                self.log("[夜视仪] %s" % why)
            return True, why
        if self.log:
            # 只在"真的按了 alt 但没验到"时刷日志（归因不清那类由 `why` 说清）
            self.log("[夜视仪] %s" % why)
        if self.tries >= self.max_try and self.log:
            self.log("[夜视仪] ✗ 连续 %d 次没验到 → **停用夜视仪链**（其余动作照常）。"
                     "请主人看一眼 Alt 图标是否高亮 / 局内是否允许开夜视仪" % self.tries)
        return True, why

    # ---------- 读数 ----------
    def _sniff_active(self, ctx):
        """嗅盒此刻在不在生效（归因保护用）。读不出 → None（`plan_enable` 会当"没变"）。"""
        frame = getattr(ctx, "frame", None)
        if frame is None:
            return None
        try:
            st = _slots_reader().read(frame)
        except Exception:
            return None
        return bool(((st.get("sniff") or {}).get("active")))


_POLICY = None


def policy(cfg=None, log=None):
    """模块级单例（跨状态复用）。

    同 `core.sniff.policy` / `core.nav.brain`：状态机在 `Explore.enter()` 里重建实例，
    但"本局已开"与"试了几次"必须**跨状态活着**（FollowLine→Explore 一切回就重来）。
    """
    global _POLICY
    if _POLICY is None:
        c = dict(cfg if cfg is not None else (getattr(config, "NIGHT_VISION", {}) or {}))
        _POLICY = NightVisionPolicy(log=None, **_ctor_kwargs(c))
    if log is not None:
        _POLICY.log = log
    return _POLICY


def _ctor_kwargs(c):
    """从 config 段里挑出构造参数（多出来的键忽略，免得加注释键就崩）。"""
    out = {}
    for k in ("enabled", "key", "settle", "sample_n", "max_try", "retry_sec"):
        if k in c:
            out[k] = c[k]
    return out


def enabled():
    """便捷读法：本链是否开着（给调用方判"要不要每帧调 tick"）。"""
    return bool((getattr(config, "NIGHT_VISION", {}) or {}).get("enabled", False))


def opened():
    """便捷读法：本局夜视仪是否已确认打开（策略还没建 → False）。"""
    return bool(_POLICY.done) if _POLICY is not None else False
