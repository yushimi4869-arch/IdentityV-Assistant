"""上线守护层：灰度阶段 · 每日配额 · 强制休息 · 对局台账。

依据「小橘」调查结论：
  **决定处罚档位的不是"有没有被抓"，而是"行为被归到哪一档"。**
  官方分档：外挂/辅助脚本 → 永久封禁；消极战斗/刷骰子 → 限时封停 + 扣人品值。
  我们要把行为稳定压在「操作一般的普通玩家」档 —— 既不完美到进脚本档，
  也不摆烂到吃消极处罚。

另外一条结论：小橘活得久的一大原因是**产出极低**（只刷骰子，不直接变现）。
加页手记产出墨迹（可变现）→ 收益密度越高越像打金工作室 → 每日上限必须压低。

本模块只做"守门"，不碰游戏。任何操作前先问一句 can_act()。
"""
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, date

# 灰度阶段（严格按顺序放开，每级观察后再晋级）
STAGES = [
    ("observe", "只截图只识别，不发任何输入"),      # 风险最低，用来探环境检测
    ("dry_run", "发输入但不进对局（点大厅就退）"),   # 探输入通道是否被关注
    ("short", "少量完整对局（每日 3 局）"),
    ("limited", "限额完整对局"),
    ("normal", "常规限额"),
]


@dataclass
class Quota:
    """每日配额 + 阶段控制 + 强制休息。"""

    daily_max: int = 12
    stage: str = "observe"
    rest_min: float = 95.0
    rounds_today: int = 0
    started_at: float = field(default_factory=time.time)
    day: str = field(default_factory=lambda: date.today().isoformat())
    log_path: str = "logs/rounds.jsonl"
    _active_round: dict | None = field(default=None, init=False, repr=False)
    _ledger_error: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self):
        self._restore_today()

    def _restore_today(self):
        """重启后继续使用当天台账；旧台账没有 round_id 时每行是一局。"""
        count, highest, seen = 0, 0, set()
        self._ledger_error = None
        try:
            with open(self.log_path, encoding="utf-8-sig") as f:
                for line_no, line in enumerate(f, 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except (TypeError, json.JSONDecodeError):
                        self._ledger_error = f"台账第 {line_no} 行损坏，无法可靠恢复每日计数"
                        continue
                    if not isinstance(row, dict):
                        self._ledger_error = f"台账第 {line_no} 行不是对局记录"
                        continue
                    if str(row.get("t", ""))[:10] != self.day:
                        continue
                    rid = row.get("round_id")
                    if rid and str(rid) in seen:
                        continue
                    if rid:
                        seen.add(str(rid))
                    count += 1
                    index = row.get("index")
                    if isinstance(index, int) and not isinstance(index, bool):
                        highest = max(highest, index)
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError) as e:
            self._ledger_error = f"台账读取失败：{e}"
        self.rounds_today = max(self.rounds_today, count, highest)

    @property
    def round_active(self):
        return self._active_round is not None

    # ---------- 阶段 ----------
    def stage_rank(self):
        names = [s[0] for s in STAGES]
        return names.index(self.stage) if self.stage in names else 0

    def stage_desc(self):
        for name, desc in STAGES:
            if name == self.stage:
                return desc
        return "未知阶段"

    def allows_input(self):
        """observe 阶段严禁发出任何输入。"""
        return self.stage_rank() >= 1

    def effective_max(self):
        if self.stage == "observe":
            return 0
        if self.stage == "dry_run":
            return 0
        if self.stage == "short":
            return 3
        return self.daily_max

    # ---------- 配额 ----------
    def _rollover(self):
        today = date.today().isoformat()
        if today != self.day:
            self.day = today
            self.rounds_today = 0
            self.started_at = time.time()
            self._restore_today()

    def session_minutes(self):
        return (time.time() - self.started_at) / 60.0

    def needs_rest(self):
        return self.session_minutes() >= self.rest_min

    def can_act(self):
        """任何操作前的唯一入口。返回 (bool, 原因)。"""
        self._rollover()
        if self._ledger_error:
            return False, self._ledger_error
        if self.needs_rest():
            return False, (f"已连续运行 {self.session_minutes():.0f} 分钟，"
                           f"达到强制休息阈值 {self.rest_min:.0f} 分钟")
        if self.rounds_today >= self.effective_max():
            return False, (f"今日已完成 {self.rounds_today}/{self.effective_max()} 局"
                           f"（阶段 {self.stage}）")
        return True, "ok"

    def start_round(self, *, observed=False, origin=None):
        """同局重复进入 Explore 不另开账。observed 只用于收纳已经进入的对局。

        收纳已存在的对局不豁免 can_act；额度已满时仍不能发新输入。
        """
        if self._active_round is not None:
            return dict(self._active_round)
        self._rollover()
        if not observed:
            ok, why = self.can_act()
            if not ok:
                raise RuntimeError(f"配额拦截：{why}")
        self._active_round = {"t": datetime.now().isoformat(timespec="seconds"),
                              "stage": self.stage, "n": self.rounds_today + 1,
                              "round_id": uuid.uuid4().hex, "origin": origin}
        return dict(self._active_round)

    def cancel_round(self):
        """匹配/准备房间退回大厅还未开局，不计为完成一局。"""
        self._active_round = None

    def end_round(self, **rec):
        """一局结束记账。**务必把当次人品值/异常提示也记进去** —— 这是唯一的观测窗口。"""
        if self._active_round is None:
            return None
        self._rollover()
        next_index = self.rounds_today + 1
        row = {"t": datetime.now().isoformat(timespec="seconds"),
               "stage": self.stage, "index": next_index,
               "session_min": round(self.session_minutes(), 2)}
        row.update(rec)
        row["round_id"] = self._active_round["round_id"]
        row["started_at"] = self._active_round["t"]
        row["origin"] = self._active_round.get("origin")
        os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        # 先把账写成，再推进内存；写失败可重试，不丢失待记的这一局。
        self.rounds_today = next_index
        self._active_round = None
        return row

    def rest(self):
        """强制休息：**重置会话计时**，但不动当日计数（当日上限跨会话累计）。"""
        self.started_at = time.time()

    def status(self):
        self._rollover()
        return {
            "stage": self.stage, "stage_desc": self.stage_desc(),
            "rounds_today": self.rounds_today, "max_today": self.effective_max(),
            "session_min": round(self.session_minutes(), 1),
            "needs_rest": self.needs_rest(),
            "round_active": self.round_active,
            "ledger_error": self._ledger_error,
        }


def summarize(log_path="logs/rounds.jsonl"):
    """台账汇总 —— 灰度上线期间每天跑一次，看有没有异常苗头。"""
    if not os.path.exists(log_path):
        return {"rounds": 0}
    rows = []
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    if not rows:
        return {"rounds": 0}
    days = {}
    for r in rows:
        d = r.get("t", "")[:10]
        days.setdefault(d, 0)
        days[d] += 1
    return {
        "rounds": len(rows),
        "days": len(days),
        "per_day": days,
        "first": rows[0].get("t"),
        "last": rows[-1].get("t"),
    }
