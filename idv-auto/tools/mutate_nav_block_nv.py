# -*- coding: utf-8 -*-
"""变异测试：证明 P1（不可达靶拉黑）/ P3（夜视仪）两批断言**真的会红**。

铁律（本项目 `STATE.md` 七条实锤里三条是"全绿却在骗人"）：
  断言必须①会被跑到 ②真的抓得住 ⇒ 每条新机制都要配变异测试。
⚠️ **变异必须真的改变行为**：`mutate_escape_revisit.py` 的 M5 曾只删注释
   ⇒ 等价变异，套件当然全绿，却被误读成"断言是摆设"。下面每条都在动逻辑。

用法：
    $PY tools/mutate_nav_block_nv.py            # 全部变异
    $PY tools/mutate_nav_block_nv.py --keep     # 不还原（调试用）
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SUITE_BLOCK = "tools/test_nav_block.py"
SUITE_NV = "tools/test_night_vision.py"

# 每条 = (名字, 相对路径, 原文, 变异后, 用哪个套件验)
MUTATIONS = [
    # ══════════════ P1：不可达靶拉黑 ══════════════
    ("P1-M1 拉黑退化成「只写不查」（`is_blocked` 恒 False ⇒ 永远选回同一个靶）",
     "core/nav.py",
     """        if self.fail_block_after <= 0 or pt is None or not self._blocked:
            return False""",
     """        if True:
            return False""",
     SUITE_BLOCK),

    ("P1-M2 兜底重选绕过拉黑（= 真机那 100 秒的原形：`fresh=False` 把卡住的选回来）",
     "core/nav.py",
     """            pool = [c for c in items
                    if usable(c) and (fresh is False or far_from_done(c))]""",
     """            pool = [c for c in items if (fresh is False or far_from_done(c))]""",
     SUITE_BLOCK),

    ("P1-M3 拉黑不设有效期（`is_blocked` 无视 until ⇒ 一片区域被永久废弃）",
     "core/nav.py",
     """        for (bx, by, until) in self._blocked:
            if until <= self.now:
                continue                      # 已过期（惰性清理，不主动删）
            if math.hypot(bx - x, by - y) <= self.fail_block_px:
                return True""",
     """        for (bx, by, until) in self._blocked:
            if math.hypot(bx - x, by - y) <= self.fail_block_px:
                return True""",
     SUITE_BLOCK),

    ("P1-M4 `reset()` 里清拉黑（看门狗 L3 一自救就忘 ⇒ 死循环原样复现）",
     "core/nav.py",
     """        self._fail_streak = 0
        self._fail_pts = []

    # ---------------- 对外入口 ----------------""",
     """        self._fail_streak = 0
        self._fail_pts = []
        self._blocked = []

    # ---------------- 对外入口 ----------------""",
     SUITE_BLOCK),

    ("P1-M5 READ1 只拉黑「最后那一个坐标」（不遍历连败期间出现过的靶 ⇒ 游走靶漏网）",
     "core/nav.py",
     """                    n = 0
                    for pt in self._fail_pts:
                        if self.block(pt):
                            n += 1""",
     """                    n = 1 if self.block(tgt["center"]) else 0""",
     SUITE_BLOCK),

    ("P1-M6 拉黑阈值改回 0（功能关闭 ⇒ 等于没修这个病）",
     "config.py",
     """    fail_block_after=2,""",
     """    fail_block_after=0,""",
     SUITE_BLOCK),

    ("P1-M7 连续判据不断开（走路成功也不清零 ⇒ 远处偶发卡顿也能凑数拉黑）",
     "core/nav.py",
     """            # 真的走动了 → 连败清零（"这一片走不到"的判定必须是**连续**的）
            self._fail_streak = 0
            self._fail_pts = []""",
     """            # 变异：不清零（「连续」变成「累计」）""",
     SUITE_BLOCK),

    ("P1-M8 跨局不复位（`Prepare.enter` 不调 `new_round` ⇒ 下一局被上一局拉黑挡住）",
     "tasks/states.py",
     """            from core import nav as _navmod2
            _navmod2.brain(log=getattr(ctx, "log", None)).new_round()""",
     """            pass  # 变异：不复位""",
     SUITE_BLOCK),

    ("P1-M9 `_done` 也吃掉拉黑（把拉黑并进 `_done` ⇒ 到期再也不能恢复）",
     "core/nav.py",
     """    def test""",           # 占位，下面会替换（见 _fixup）
     """    def test""",
     SUITE_BLOCK),

    # ══════════════ P3：夜视仪 ══════════════
    ("P3-M1 归因保护失效（嗅盒状态变了也照判 ⇒ 开嗅盒被误判成开夜视仪）",
     "core/nightvision.py",
     """    if bool(sniff_before) != bool(sniff_after):
        return False, ("采样窗口里嗅盒 buff 变了（%s → %s）→ **归因不清，不下结论**"
                       "；下一拍重试" % (bool(sniff_before), bool(sniff_after)))""",
     """    pass  # 变异：去掉归因保护""",
     SUITE_NV),

    ("P3-M2 读数不可信当成成功（`ratio=None` 也放行 ⇒ 按下就算开了）",
     "core/nightvision.py",
     """    if ratio is None:
        return False, "亮度读数不可信（采样帧抓不到 / 分母为 0）→ 不下结论\"""",
     """    if ratio is None:
        return True, "变异：读数不可信也当成开了\"""",
     SUITE_NV),

    ("P3-M3 阈值放宽到 0（任何亮度变化都算打开 ⇒ 判据失效）",
     "core/nightvision.py",
     """    if ratio >= _h.NV_RATIO_ON:""",
     """    if ratio >= 0.0:""",
     SUITE_NV),

    ("P3-M4 已开过还允许再按（alt 是 toggle ⇒ 第二下会把夜视仪关掉）",
     "core/nightvision.py",
     """    if done:
        return False, "本局已经开过了 → 不再动（用户指定：开一次就够）\"""",
     """    pass  # 变异：已开过也放行""",
     SUITE_NV),

    ("P3-M5 室外也开（没有进楼判定 ⇒ 进局即开，污染室外亮度读数）",
     "core/nightvision.py",
     """    if not indoor:
        return False, "还没确认进楼（indoor 判定未成立）→ 不在室外白开夜视仪\"""",
     """    pass  # 变异：不看 indoor""",
     SUITE_NV),

    ("P3-M6 总闸失效（`enabled=False` 照样发按键 ⇒ D006 回退开关是假的）",
     "core/nightvision.py",
     """    if not enabled:
        return False, "总闸关着（config.NIGHT_VISION['enabled']=False）→ 不碰\"""",
     """    pass  # 变异：总闸失效""",
     SUITE_NV),

    ("P3-M7 tick 里不看 `indoor`（`plan_enable` 判了但调用点绕开 ⇒ 接线白做）",
     "core/nightvision.py",
     """        if not indoor:
            return False, ""
        if self.tries >= self.max_try:""",
     """        if self.tries >= self.max_try:""",
     SUITE_NV),

    ("P3-M8 跨局不复位（`Prepare.enter` 不调 `reset_raid` ⇒ 第二局永远不开）",
     "tasks/states.py",
     """            from core import nightvision as _nvm
            _nvm.policy(log=getattr(ctx, "log", None)).reset_raid()""",
     """            pass  # 变异：不复位""",
     SUITE_NV),

    ("P3-M9 `Explore.update` 不调夜视仪（模块写好但没接上 ⇒ 用户仍然看到「没打开」）",
     "tasks/states.py",
     """            if _nv_tick(ctx, now, self.act, _nv_indoor):
                return None         # 这一拍已被夜视仪占用（采样/按键），让出""",
     """            pass  # 变异：不接""",
     SUITE_NV),

    ("P3-M10 有界重试失效（`max_try` 忽略 ⇒ 无限按 alt，来回 toggle）",
     "core/nightvision.py",
     """    if tries >= max_try:
        return False, ("已经试了 %d 次都没验到夜视仪真的打开 → **停用本链**"
                       "（诚实认输，不假装它开了）" % tries)""",
     """    pass  # 变异：无界""",
     SUITE_NV),

    ("P3-M11 键位改错（alt → 别的键 ⇒ 按下去没有任何反应）",
     "config.py",
     """    key="alt",          # 键位三处一致：`core/input.py:104` torch="alt"、""",
     """    key="ctrl",         # 变异：键位改错""",
     SUITE_NV),

    ("P3-M12 `indoor` 判据不再复用 `entry_node_done`（另造判据 ⇒ 与进楼语义脱钩）",
     "tasks/states.py",
     """                _nv_indoor = bool(getattr(ctx, "entry_node_done", False))""",
     """                _nv_indoor = True  # 变异：不看进楼信号""",
     SUITE_NV),
]

# P1-M9 的原文占位在 `MUTATIONS` 里不方便写（它不是源码串），就地替换成一条真变异：
_M9_OLD = """    def new_round(self):
        \"\"\"**新一局**：清空拉黑名单（回大厅时调，见 `tasks/states.py::Prepare.enter`）。

        ⚠️ 与 `reset()` **刻意分开**：`reset()` 被看门狗 L3 重感知调用（就在死循环里），
           在这里清拉黑会把刚学到的"这一片走不到"忘掉。见 `__init__` 的注释。
        \"\"\"
        self._blocked = []
        self._fail_hits = 0
        self.zero_hits = 0
        self.zero_cool_until = 0.0"""
_M9_NEW = """    def new_round(self):
        \"\"\"变异：新一局也不清（拉黑跨局残留 ⇒ 下一局地图上有房间却永远没靶子）。\"\"\"
        self._fail_streak = 0
        self._fail_pts = []"""
MUTATIONS[8] = ("P1-M9 跨局不清理（拉黑记录残留到下一局 ⇒ 下一局永远没靶子）",
                "core/nav.py", _M9_OLD, _M9_NEW, SUITE_BLOCK)


def _read(path):
    """读文本，**保留原始行尾**（本项目 `tasks/states.py` 是 CRLF、其余是 LF）。"""
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def _write(path, text):
    """按 UTF-8 无 BOM + **原样行尾**写回。

    ⚠️⚠️ 必须二进制写：`open(..., "w")` 在 Windows 上会把每个 `\\n` 变成 `\\r\\n`，
       而本项目源码在 git 里是 **LF** ⇒ 整个文件在 diff 里变成"全改"
       （本班在 `mutate_escape_revisit.py` 那次踩过）。
    """
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def _norm(text, path):
    """把 LF 写法的匹配串按**目标文件的实际行尾**归一。

    ⚠️ `tasks/states.py` 在工作区是 **CRLF**、`config.py`/`core/*.py` 是 **LF**
       ⇒ 不归一的话 `count(old)` 会是 0，工具会报"注入失败"（看着像断言问题，
          其实是行尾问题 —— 而且**这个 0 次匹配本身不会让套件变红**，最容易被误读）。
    """
    nl = "\r\n" if "\r\n" in _read(path) else "\n"
    return text.replace("\n", nl)


def run_suite(path):
    p = subprocess.run([PY, path], cwd=ROOT, capture_output=True,
                       text=True, errors="replace")
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def main():
    ap = argparse.ArgumentParser(description="P1 拉黑 / P3 夜视仪 的变异测试")
    ap.add_argument("--keep", action="store_true", help="不还原（调试用）")
    args = ap.parse_args()

    for suite in (SUITE_BLOCK, SUITE_NV):
        ok, out = run_suite(suite)
        if not ok:
            print("!! 基线 %s 就是红的，先修好再跑变异\n%s" % (suite, out[-1500:]))
            return 2

    caught, escaped = [], []
    for name, rel, old, new, suite in MUTATIONS:
        path = os.path.join(ROOT, rel)
        src = _read(path)
        o, n_new = _norm(old, path), _norm(new, path)
        cnt = src.count(o)
        if cnt != 1:
            print("!! [%s] 原文匹配 %d 次（应为 1）—— 变异没注入，结果不可信"
                  % (name, cnt))
            escaped.append(name + "（注入失败）")
            continue
        try:
            _write(path, src.replace(o, n_new, 1))
            passed, out = run_suite(suite)
        finally:
            if not args.keep:
                _write(path, src)
        if passed:
            print("✘ [%s] 变异后套件**仍然全绿** ⇒ 断言抓不住它！" % name)
            escaped.append(name)
        else:
            first = [ln for ln in out.splitlines()
                     if "FAIL:" in ln or "ERROR:" in ln][:1]
            print("✔ [%s] 被抓（%s）" % (name, first[0].strip() if first else "红"))

    print("\n" + "=" * 62)
    print("变异共 %d 项：抓住 %d，逃逸 %d"
          % (len(MUTATIONS), len(MUTATIONS) - len(escaped), len(escaped)))
    if escaped:
        print("逃逸项（断言是摆设，必须补）：")
        for e in escaped:
            print("   · " + e)
    print("=" * 62)
    return 1 if escaped else 0


if __name__ == "__main__":
    sys.exit(main())
