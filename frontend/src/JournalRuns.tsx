import { useCallback, useEffect, useMemo, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { bridge } from "./bridge";
import {
  journalDurationLabel,
  journalRunCommand,
  journalRunMetrics,
  journalStageLabel,
  type JournalRunAction,
} from "./JournalRun";
import {
  clockOfIso,
  computeStreaks,
  difficultyLabel,
  durationOf,
  filterRowsByRange,
  formatAvgDurationParts,
  formatCompactValue,
  formatCompactValueParts,
  summarizeJournalHistory,
  type JournalRange,
} from "./journalStats";
import type { JournalHistoryRow, JournalTaskProgress, Settings, TaskItem } from "./types";

type Language = Settings["app"]["language"];
type Status = TaskItem["status"];

const copy = {
  "zh-CN": {
    overview: "探索概览",
    ranges: { today: "今日", "7d": "近 7 天", "30d": "近 30 天", all: "全部" },
    streakTag: (n: number) => `${n} 连胜`,
    metrics: { stage: "阶段", bag: "背包价值", purple: "紫箱", muse: "缪斯", evac: "撤离倒计时", elapsed: "已运行" },
    status: { idle: "空闲", queued: "等待中", running: "执行中", paused: "已暂停" },
    actions: { start: "开始", pause: "暂停", resume: "恢复", stop: "停止" },
    round: (cycle: number, loop: number) => (loop <= 0 ? `第 ${cycle} 轮 · 不限` : `第 ${cycle} / ${loop} 轮`),
    table: "最近对局",
    rangeCount: (label: string, n: number) => `${label} · ${n} 局`,
    all: "全部",
    ok: "成功",
    bad: "失败",
    export: "导出 CSV",
    clear: "清空记录",
    confirm: "确认清空",
    empty: "还没有对局记录，跑完第一局后自动出现在这里。",
    rangeEmpty: "所选时间范围内暂无对局记录。",
    switchAll: "查看全部记录",
    filterEmpty: "当前筛选条件下没有匹配的对局。",
    result: { success: "成功撤离", fail: "撤离失败", unknown: "未知" },
    peakHint: (v: string) => `峰值 ${v}`,
    done: "完成",
    undone: "未完成",
    footer: (shown: number, total: number) => `显示 ${shown} / ${total} 局 · 保留 30 天 · 数据只在本机`,
    more: "查看全部",
    less: "收起",
    loading: "正在读取跑局记录…",
    failed: "跑局记录读取失败",
    last7d: "最近 7 天",
    sumRuns: "对局",
    sumEvac: "撤离",
    sumAvgTime: "均时",
    sumAvgValue: "均值",
    sumPurple: "紫箱",
    sumMuse: "缪斯",
    col: { time: "时间", mode: "模式", duration: "时长", purple: "紫箱", muse: "缪斯", value: "撤离价值", result: "结果" },
  },
  "en-US": {
    overview: "Exploration overview",
    ranges: { today: "Today", "7d": "7d", "30d": "30d", all: "All" },
    streakTag: (n: number) => `${n} streak`,
    metrics: { stage: "Stage", bag: "Bag value", purple: "Purple chests", muse: "Muse", evac: "Evac countdown", elapsed: "Elapsed" },
    status: { idle: "Idle", queued: "Queued", running: "Running", paused: "Paused" },
    actions: { start: "Start", pause: "Pause", resume: "Resume", stop: "Stop" },
    round: (cycle: number, loop: number) => (loop <= 0 ? `Round ${cycle} · ∞` : `Round ${cycle} / ${loop}`),
    table: "Recent runs",
    rangeCount: (label: string, n: number) => `${label} · ${n} runs`,
    all: "All",
    ok: "Success",
    bad: "Failed",
    export: "Export CSV",
    clear: "Clear",
    confirm: "Confirm clear",
    empty: "No runs yet. The first finished round will appear here.",
    rangeEmpty: "No runs in this time range.",
    switchAll: "View all runs",
    filterEmpty: "No runs match the selected filter.",
    result: { success: "Evacuated", fail: "Failed", unknown: "Unknown" },
    peakHint: (v: string) => `Peak ${v}`,
    done: "Done",
    undone: "Not done",
    footer: (shown: number, total: number) => `Showing ${shown} of ${total} · kept 30 days · local only`,
    more: "Show all",
    less: "Collapse",
    loading: "Loading run history…",
    failed: "Could not read run history",
    last7d: "Last 7 days",
    sumRuns: "Runs",
    sumEvac: "Evacuated",
    sumAvgTime: "Avg time",
    sumAvgValue: "Avg value",
    sumPurple: "Purple",
    sumMuse: "Muse",
    col: { time: "Time", mode: "Mode", duration: "Duration", purple: "Purple", muse: "Muse", value: "Value", result: "Result" },
  },
} as const;

const dash = "—";
const RANGE_ORDER: readonly JournalRange[] = ["today", "7d", "30d", "all"];

export default function JournalRuns({
  language,
  event,
  status,
  onCommand,
  onNotice,
  initialRows,
  nowMs,
}: {
  language: Language;
  event: JournalTaskProgress | null;
  status: Status;
  onCommand: (label: string, command: Record<string, unknown>) => Promise<boolean>;
  onNotice: (message: string, error?: boolean) => void;
  initialRows?: JournalHistoryRow[];
  nowMs?: number;
}) {
  const t = copy[language];
  const metrics = journalRunMetrics(event);
  const [rows, setRows] = useState<JournalHistoryRow[]>(() => initialRows ?? []);
  const [loading, setLoading] = useState(() => initialRows === undefined);
  const [loadError, setLoadError] = useState("");
  const [range, setRange] = useState<JournalRange>("30d");
  const [filter, setFilter] = useState<"all" | "ok" | "bad">("all");
  const [showAll, setShowAll] = useState(false);
  const [pending, setPending] = useState<JournalRunAction | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const active = status !== "idle";
  const clockNow = nowMs ?? Date.now();

  const load = useCallback(async (quiet = false) => {
    if (!isTauri()) {
      if (initialRows === undefined) setRows([]);
      setLoading(false);
      return;
    }
    if (!quiet) setLoading(true);
    try {
      const data = await bridge.journalHistory();
      setRows(Array.isArray(data) ? data : []);
      setLoadError("");
    } catch (reason) {
      setLoadError(String(reason));
    } finally {
      setLoading(false);
    }
  }, [initialRows]);

  useEffect(() => {
    if (initialRows === undefined) void load();
  }, [initialRows, load]);
  useEffect(() => {
    if (event?.final) void load(true);
  }, [event?.final, load]);
  useEffect(() => {
    if (!active && initialRows === undefined) void load(true);
  }, [active, initialRows, load]);
  useEffect(() => {
    if (!confirmClear) return;
    const timer = window.setTimeout(() => setConfirmClear(false), 4000);
    return () => window.clearTimeout(timer);
  }, [confirmClear]);

  const send = (action: JournalRunAction) => {
    if (pending) return;
    setPending(action);
    void Promise.resolve(onCommand(t.actions[action], journalRunCommand(action)))
      .catch(() => false)
      .finally(() => setPending(null));
  };

  const rangeRows = useMemo(() => filterRowsByRange(rows, range, clockNow), [rows, range, clockNow]);
  const stats = useMemo(() => summarizeJournalHistory(rangeRows, clockNow), [rangeRows, clockNow]);
  const streakByRow = useMemo(() => {
    const { streakAtIndex } = computeStreaks(rows);
    const map = new Map<JournalHistoryRow, number>();
    streakAtIndex.forEach((streak, idx) => {
      if (rows[idx]) map.set(rows[idx], streak);
    });
    return map;
  }, [rows]);
  const weekRows = useMemo(() => filterRowsByRange(rows, "7d", clockNow), [rows, clockNow]);
  const weekStats = useMemo(() => summarizeJournalHistory(weekRows, clockNow), [weekRows, clockNow]);
  const filteredRows = useMemo(() => {
    if (filter === "all") return rangeRows;
    return rangeRows.filter((row) => (filter === "ok" ? row.outcome === "success" : row.outcome === "fail"));
  }, [rangeRows, filter]);
  const visible = useMemo(() => (showAll ? filteredRows : filteredRows.slice(0, 8)), [filteredRows, showAll]);

  const enabled = {
    start: !active,
    pause: status === "running",
    resume: status === "paused",
    stop: active,
  } as const;

  const clearHistory = async () => {
    if (!isTauri()) return;
    try {
      await bridge.journalClearHistory();
      setRows([]);
      setConfirmClear(false);
      onNotice(language === "zh-CN" ? "跑局记录已清空。" : "Run history cleared.");
    } catch (reason) {
      onNotice(String(reason), true);
    }
  };

  const exportHistory = async () => {
    if (!isTauri()) return;
    try {
      const path = await bridge.journalExportHistory();
      onNotice(language === "zh-CN" ? `已导出到 ${path}` : `Exported to ${path}`);
    } catch (reason) {
      onNotice(String(reason), true);
    }
  };

  const stageText = journalStageLabel(event, language);
  const avgDurParts = formatAvgDurationParts(weekStats.avgDurationSec, language);
  const avgValParts = formatCompactValueParts(weekStats.avgValue, language);

  return (
    <div className="journal-runs">
      <section className="jr-card jr-run-block" aria-label={t.overview}>
        <div className="jr-run-head">
          <div className="jr-run-state">
            <span className={`jr-dot ${status}`} />
            <b>{t.status[status]}</b>
            <span className="jr-sep">·</span>
            <span>{stageText}</span>
            <span className="jr-sep">·</span>
            <span>{t.round(event?.completed_cycles ?? 0, event?.loop ?? 1)}</span>
          </div>
          <div className="jr-actions">
            {(["start", "pause", "resume", "stop"] as const).map((action) => (
              <button
                key={action}
                type="button"
                className={action === "start" ? "primary" : action === "stop" ? "journal-link" : undefined}
                disabled={pending !== null || !enabled[action]}
                onClick={() => send(action)}
              >
                {pending === action ? "…" : t.actions[action]}
              </button>
            ))}
          </div>
        </div>

        <div className="jr-metrics">
          <LiveMetric label={t.metrics.stage} value={stageText} />
          <LiveMetric
            label={t.metrics.bag}
            value={metrics.bagValue === null ? dash : metrics.bagValue.toLocaleString(language)}
          />
          <LiveMetric label={t.metrics.purple} value={`${metrics.purpleConfirmed} / ${metrics.purpleMax}`} />
          <LiveMetric
            label={t.metrics.muse}
            value={metrics.museDone === null ? dash : metrics.museDone ? t.done : t.undone}
          />
          <LiveMetric label={t.metrics.evac} value={journalDurationLabel(metrics.evacRemainSec, language)} />
          <LiveMetric label={t.metrics.elapsed} value={journalDurationLabel(durationOf(event?.active_seconds), language)} />
        </div>

        <div className="jr-summary">
          <span className="jr-summary-k">{t.last7d}</span>
          <div className="jr-figures">
            <span className="jr-fig">{t.sumRuns} <b>{weekStats.total}</b></span>
            <span className="jr-fig">
              {t.sumEvac} <b>{weekStats.success}</b>
              {weekStats.total > 0 && <small>{Math.round(weekStats.rate)}%</small>}
            </span>
            <span className="jr-fig">{t.sumAvgTime} <b>{avgDurParts.main}{avgDurParts.unit}</b></span>
            <span className="jr-fig">{t.sumAvgValue} <b>{avgValParts.main}{avgValParts.unit}</b></span>
            <span className="jr-fig">{t.sumPurple} <b>{weekStats.avgPurple.toFixed(1)} / 2</b></span>
            <span className="jr-fig">{t.sumMuse} <b>{weekStats.museDone} / {weekStats.total}</b></span>
          </div>
        </div>
      </section>

      <section className="jr-card jr-history" aria-label={t.table}>
        <div className="jr-history-head">
          <div className="jr-title-cluster">
            <h2>{t.table}</h2>
            <span className="jr-count-pill">{t.rangeCount(t.ranges[range], stats.total)}</span>
          </div>
          <div className="jr-history-controls">
            <div className="jr-segmented" role="group" aria-label={t.table}>
              {RANGE_ORDER.map((r) => (
                <button
                  key={r}
                  type="button"
                  aria-pressed={range === r}
                  className={range === r ? "is-on" : ""}
                  onClick={() => { setRange(r); setShowAll(false); }}
                >
                  {t.ranges[r]}
                </button>
              ))}
            </div>
            <div className="jr-segmented" role="group" aria-label={t.table}>
              <button
                type="button"
                aria-pressed={filter === "all"}
                className={filter === "all" ? "is-on" : ""}
                onClick={() => { setFilter("all"); setShowAll(false); }}
              >
                {t.all} {stats.total}
              </button>
              <button
                type="button"
                aria-pressed={filter === "ok"}
                className={filter === "ok" ? "is-on" : ""}
                onClick={() => { setFilter("ok"); setShowAll(false); }}
              >
                {t.ok} {stats.success}
              </button>
              <button
                type="button"
                aria-pressed={filter === "bad"}
                className={filter === "bad" ? "is-on" : ""}
                onClick={() => { setFilter("bad"); setShowAll(false); }}
              >
                {t.bad} {stats.fail}
              </button>
            </div>
            <button type="button" className="jr-export-btn" disabled={!rows.length} onClick={() => void exportHistory()}>
              {t.export}
            </button>
          </div>
        </div>

        {loading ? (
          <p className="jr-note" role="status">{t.loading}</p>
        ) : loadError ? (
          <p className="jr-note jr-error" role="alert">{t.failed}：{loadError}</p>
        ) : rows.length === 0 ? (
          <p className="jr-empty">{t.empty}</p>
        ) : rangeRows.length === 0 ? (
          <div className="jr-empty jr-empty-inline">
            <span>{t.rangeEmpty}</span>
            <button type="button" className="jr-inline-btn" onClick={() => { setRange("all"); setFilter("all"); }}>
              {t.switchAll}
            </button>
          </div>
        ) : filteredRows.length === 0 ? (
          <p className="jr-empty">{t.filterEmpty}</p>
        ) : (
          <div className="jr-table-wrap">
            <table className="jr-table">
              <thead>
                <tr>
                  <th scope="col">{t.col.time}</th>
                  <th scope="col">{t.col.mode}</th>
                  <th scope="col" className="num">{t.col.duration}</th>
                  <th scope="col" className="num">{t.col.purple}</th>
                  <th scope="col" className="num">{t.col.muse}</th>
                  <th scope="col" className="num">{t.col.value}</th>
                  <th scope="col">{t.col.result}</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((row, index) => {
                  const outcome = row.outcome === "success" || row.outcome === "fail" ? row.outcome : "unknown";
                  const val = typeof row.value === "number" && Number.isFinite(row.value) ? Math.max(0, row.value) : 0;
                  const peak = typeof row.bag_peak === "number" && Number.isFinite(row.bag_peak) ? Math.max(0, row.bag_peak) : 0;
                  const streak = streakByRow.get(row) ?? 0;
                  const pConfirmed = Math.max(0, row.purple_confirmed ?? 0);
                  const pMax = Math.max(1, row.purple_max ?? 2);
                  return (
                    <tr key={`${row.started_at ?? ""}:${index}`} className={`is-${outcome}`}>
                      <td className="time"><time>{clockOfIso(row.started_at)}</time></td>
                      <td className="mode">{difficultyLabel(row.difficulty, language)}</td>
                      <td className="num">{journalDurationLabel(durationOf(row.duration_sec), language)}</td>
                      <td className="num">{pConfirmed} / {pMax}</td>
                      <td className={`num${row.muse_done ? " is-done" : " is-dim"}`}>
                        {row.muse_done ? t.done : t.undone}
                      </td>
                      <td className={`num${val > 0 ? " is-gold" : ""}`} title={val.toLocaleString(language)}>
                        {formatCompactValue(val, language)}
                        {outcome === "fail" && val === 0 && peak > 0 && (
                          <small className="jr-peak-hint">{t.peakHint(formatCompactValue(peak, language))}</small>
                        )}
                      </td>
                      <td className="result">
                        <span className={`jr-outcome-text is-${outcome}`}>{t.result[outcome]}</span>
                        {streak >= 2 && <span className="jr-streak-badge">{t.streakTag(streak)}</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {rows.length > 0 && (
          <div className="jr-foot">
            <span>{t.footer(visible.length, filteredRows.length)}</span>
            <div className="jr-foot-actions">
              {filteredRows.length > 8 && (
                <button type="button" onClick={() => setShowAll(!showAll)}>
                  {showAll ? t.less : t.more}
                </button>
              )}
              <button
                type="button"
                className={confirmClear ? "is-danger" : ""}
                onClick={() => { if (confirmClear) void clearHistory(); else setConfirmClear(true); }}
              >
                {confirmClear ? t.confirm : t.clear}
              </button>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

function LiveMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="jr-live-metric">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}
