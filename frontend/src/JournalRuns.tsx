import { useCallback, useEffect, useMemo, useState } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { bridge } from "./bridge";
import type { JournalHistoryRow, JournalTaskProgress, Settings, TaskItem } from "./types";
import { journalDurationLabel, journalRunCommand, journalRunMetrics, journalStageLabel, type JournalRunAction } from "./JournalRun";

type Language = Settings["app"]["language"];
type Status = TaskItem["status"];

const copy = {
  "zh-CN": {
    block: "跑局状态",
    hint: "指标随服务事件更新；历史按局保存在本机。",
    metrics: { stage: "阶段", bag: "背包价值", purple: "紫箱", muse: "缪斯", evac: "撤离倒计时", elapsed: "已运行" },
    status: { idle: "空闲", queued: "等待中", running: "执行中", paused: "已暂停" },
    actions: { start: "开始", pause: "暂停", resume: "恢复", stop: "停止" },
    round: (cycle: number, loop: number) => `第 ${cycle} / ${loop} 轮`,
    difficulty: "难度",
    budget: "预算",
    seconds: "秒",
    week: "最近 7 天",
    figures: { rounds: "对局", success: "撤离", avgTime: "均时", avgValue: "均值", purple: "紫箱", muse: "缪斯" },
    table: "最近对局",
    all: "全部",
    ok: "成功",
    bad: "失败",
    export: "导出 CSV",
    clear: "清空记录",
    confirm: "确认清空",
    empty: "还没有对局记录，跑完第一局后自动出现在这里。",
    cols: { time: "时间", duration: "时长", purple: "紫箱", muse: "缪斯", value: "撤离价值", result: "结果" },
    result: { success: "成功撤离", fail: "失败", unknown: "未知" },
    done: "完成",
    undone: "未完成",
    footer: (shown: number, total: number) => `显示最近 ${shown} 局 · 共 ${total} 局 · 保留 30 天 · 数据只在本机`,
    more: "查看全部",
    less: "收起",
    loading: "正在读取跑局记录…",
    failed: "跑局记录读取失败",
  },
  "en-US": {
    block: "Run status",
    hint: "Metrics follow service events; rounds are stored locally.",
    metrics: { stage: "Stage", bag: "Bag value", purple: "Purple chests", muse: "Muse", evac: "Evac countdown", elapsed: "Elapsed" },
    status: { idle: "Idle", queued: "Queued", running: "Running", paused: "Paused" },
    actions: { start: "Start", pause: "Pause", resume: "Resume", stop: "Stop" },
    round: (cycle: number, loop: number) => `Round ${cycle} / ${loop}`,
    difficulty: "Difficulty",
    budget: "Budget",
    seconds: "s",
    week: "Last 7 days",
    figures: { rounds: "Runs", success: "Evacuated", avgTime: "Avg time", avgValue: "Avg value", purple: "Purple", muse: "Muse" },
    table: "Recent runs",
    all: "All",
    ok: "Success",
    bad: "Failed",
    export: "Export CSV",
    clear: "Clear",
    confirm: "Confirm clear",
    empty: "No runs yet. The first finished round will appear here.",
    cols: { time: "Time", duration: "Duration", purple: "Purple", muse: "Muse", value: "Value", result: "Result" },
    result: { success: "Evacuated", fail: "Failed", unknown: "Unknown" },
    done: "Done",
    undone: "Not done",
    footer: (shown: number, total: number) => `Showing ${shown} of ${total} runs · kept 30 days · local only`,
    more: "Show all",
    less: "Collapse",
    loading: "Loading run history…",
    failed: "Could not read run history",
  },
} as const;

const dash = "—";

function durationOf(seconds: number | null | undefined): number | null {
  return typeof seconds === "number" && Number.isFinite(seconds) && seconds >= 0 ? seconds : null;
}

function clockOf(iso: string | undefined): string {
  if (!iso) return dash;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso.slice(5, 16).replace("T", " ");
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function localDay(iso: string | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso.slice(0, 10);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

export default function JournalRuns({
  language,
  event,
  status,
  onCommand,
  onNotice,
}: {
  language: Language;
  event: JournalTaskProgress | null;
  status: Status;
  onCommand: (label: string, command: Record<string, unknown>) => Promise<boolean>;
  onNotice: (message: string, error?: boolean) => void;
}) {
  const t = copy[language];
  const metrics = journalRunMetrics(event);
  const [rows, setRows] = useState<JournalHistoryRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [filter, setFilter] = useState<"all" | "ok" | "bad">("all");
  const [showAll, setShowAll] = useState(false);
  const [pending, setPending] = useState<JournalRunAction | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const active = status !== "idle";

  const load = useCallback(async (quiet = false) => {
    if (!isTauri()) {
      setRows([]);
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
  }, []);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (event?.final) void load(true);
  }, [event?.final, load]);
  useEffect(() => {
    if (!active) void load(true);
  }, [active, load]);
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

  const summary = useMemo(() => {
    const weekAgo = Date.now() - 7 * 24 * 60 * 60 * 1000;
    const recent = rows.filter((row) => {
      const started = Date.parse(row.started_at ?? "");
      return Number.isFinite(started) && started >= weekAgo;
    });
    const total = recent.length;
    const success = recent.filter((row) => row.outcome === "success").length;
    const durations = recent.map((row) => durationOf(row.duration_sec)).filter((value): value is number => value !== null);
    const values = recent.map((row) => (typeof row.value === "number" ? row.value : 0));
    const purples = recent.map((row) => (typeof row.purple_confirmed === "number" ? row.purple_confirmed : 0));
    const muse = recent.filter((row) => row.muse_done).length;
    const today = localDay(new Date().toISOString());
    return {
      total,
      success,
      rate: total ? Math.round((success / total) * 100) : 0,
      avgDuration: durations.length ? durations.reduce((sum, value) => sum + value, 0) / durations.length : null,
      avgValue: total ? Math.round(values.reduce((sum, value) => sum + value, 0) / total) : 0,
      avgPurple: total ? purples.reduce((sum, value) => sum + value, 0) / total : 0,
      muse,
      today: recent.filter((row) => localDay(row.started_at) === today).length,
    };
  }, [rows]);

  const visible = useMemo(() => {
    const filtered = filter === "all" ? rows : rows.filter((row) => (filter === "ok" ? row.outcome === "success" : row.outcome === "fail"));
    return showAll ? filtered : filtered.slice(0, 8);
  }, [rows, filter, showAll]);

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

  return <div className="journal-runs">
    <section className="jr-block" aria-label={t.block}>
      <div className="jr-head">
        <div className="jr-state">
          <span className={`jr-dot ${status}`} />
          <b>{t.status[status]}</b>
          {journalStageLabel(event, language) !== dash && <>
            <span className="jr-sep">·</span>
            {journalStageLabel(event, language)}
          </>}
          <span className="jr-sep">·</span>
          {t.round(event?.completed_cycles ?? 0, event?.loop ?? 1)}
        </div>
        <div className="jr-actions">
          {(["start", "pause", "resume", "stop"] as const).map((action) => (
            <button key={action} type="button"
              className={action === "start" ? "primary" : action === "stop" ? "journal-link" : undefined}
              disabled={pending !== null || !enabled[action]}
              onClick={() => send(action)}>
              {pending === action ? "…" : t.actions[action]}
            </button>
          ))}
        </div>
      </div>

      <div className="jr-metrics">
        <Metric label={t.metrics.stage} value={journalStageLabel(event, language)} />
        <Metric label={t.metrics.bag} value={metrics.bagValue === null ? dash : metrics.bagValue.toLocaleString(language === "zh-CN" ? "zh-CN" : "en-US")} />
        <Metric label={t.metrics.purple} value={`${metrics.purpleConfirmed} / ${metrics.purpleMax}`} />
        <Metric label={t.metrics.muse} value={metrics.museDone === null ? dash : metrics.museDone ? t.done : t.undone} />
        <Metric label={t.metrics.evac} value={journalDurationLabel(metrics.evacRemainSec, language)} />
        <Metric label={t.metrics.elapsed} value={journalDurationLabel(durationOf(event?.active_seconds), language)} />
      </div>

      <div className="jr-summary">
        <span className="jr-k">{t.week}</span>
        <div className="jr-figures">
          <span className="jr-fig">{t.figures.rounds} <b>{summary.total}</b>{summary.today ? <small>{language === "zh-CN" ? `今日 ${summary.today}` : `today ${summary.today}`}</small> : null}</span>
          <span className="jr-fig">{t.figures.success} <b>{summary.success}</b><small>{summary.rate}%</small></span>
          <span className="jr-fig">{t.figures.avgTime} <b>{journalDurationLabel(summary.avgDuration, language)}</b></span>
          <span className="jr-fig">{t.figures.avgValue} <b>{summary.avgValue.toLocaleString(language === "zh-CN" ? "zh-CN" : "en-US")}</b></span>
          <span className="jr-fig">{t.figures.purple} <b>{summary.avgPurple.toFixed(1)} / 2</b></span>
          <span className="jr-fig">{t.figures.muse} <b>{summary.muse} / {summary.total}</b></span>
        </div>
      </div>
    </section>

    <section className="jr-history">
      <div className="jr-history-head">
        <h2>{t.table}</h2>
        <div className="jr-filters">
          <button type="button" className={filter === "all" ? "is-on" : ""} onClick={() => { setFilter("all"); setShowAll(false); }}>{t.all} {summary.total}</button>
          <button type="button" className={filter === "ok" ? "is-on" : ""} onClick={() => { setFilter("ok"); setShowAll(false); }}>{t.ok} {summary.success}</button>
          <button type="button" className={filter === "bad" ? "is-on" : ""} onClick={() => { setFilter("bad"); setShowAll(false); }}>{t.bad} {summary.total - summary.success}</button>
          <button type="button" className="jr-export" disabled={!summary.total} onClick={() => void exportHistory()}>{t.export}</button>
        </div>
      </div>

      {loading ? <p className="jr-note" role="status">{t.loading}</p>
        : loadError ? <p className="jr-note jr-error" role="alert">{t.failed}：{loadError}</p>
        : rows.length === 0 ? <p className="jr-empty">{t.empty}</p>
        : <table className="jr-table">
          <thead>
            <tr>
              <th>{t.cols.time}</th>
              <th className="num">{t.cols.duration}</th>
              <th className="num">{t.cols.purple}</th>
              <th className="num">{t.cols.muse}</th>
              <th className="num">{t.cols.value}</th>
              <th>{t.cols.result}</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row, index) => <tr key={`${row.started_at ?? ""}:${index}`}>
              <td className="time">{clockOf(row.started_at)}</td>
              <td className="num">{journalDurationLabel(durationOf(row.duration_sec), language)}</td>
              <td className="num">{row.purple_confirmed ?? 0} / {row.purple_max ?? 2}</td>
              <td className="num dim">{row.muse_done ? t.done : dash}</td>
              <td className="num">{(row.value ?? 0).toLocaleString(language === "zh-CN" ? "zh-CN" : "en-US")}</td>
              <td><span className={`jr-result ${row.outcome ?? "unknown"}`}>{t.result[row.outcome ?? "unknown"]}</span></td>
            </tr>)}
          </tbody>
        </table>}

      {rows.length > 0 && <div className="jr-foot">
        <span>{t.footer(visible.length, summary.total)}</span>
        <div className="jr-foot-actions">
          {rows.length > 8 && filter === "all" && <button type="button" onClick={() => setShowAll(!showAll)}>{showAll ? t.less : t.more}</button>}
          <button type="button" className={confirmClear ? "is-danger" : ""} onClick={() => { if (confirmClear) void clearHistory(); else setConfirmClear(true); }}>{confirmClear ? t.confirm : t.clear}</button>
        </div>
      </div>}
    </section>
  </div>;
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="jr-metric"><span>{label}</span><strong>{value}</strong></div>;
}
