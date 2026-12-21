import { useState } from "react";
import type { JournalTaskProgress, Settings } from "./types";

type Language = Settings["app"]["language"];
type JournalRunStatus = "idle" | "queued" | "running" | "paused";
export type JournalRunAction = "start" | "pause" | "resume" | "stop";

export interface JournalRunMetrics {
  bagValue: number | null;
  purpleConfirmed: number;
  purpleMax: number;
  museDone: boolean | null;
  evacRemainSec: number | null;
}

const EMPTY_METRICS: JournalRunMetrics = {
  bagValue: null,
  purpleConfirmed: 0,
  purpleMax: 2,
  museDone: null,
  evacRemainSec: null,
};

// The engine will emit these keys later; until then every missing value keeps
// its empty state instead of inventing progress.
function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

export function journalRunMetrics(event: JournalTaskProgress | null): JournalRunMetrics {
  if (!event) return { ...EMPTY_METRICS };
  const purpleMax = Math.max(1, Math.trunc(numberOrNull(event.purple_max) ?? EMPTY_METRICS.purpleMax));
  return {
    bagValue: numberOrNull(event.bag_value),
    purpleConfirmed: Math.min(purpleMax, Math.trunc(numberOrNull(event.purple_confirmed) ?? 0)),
    purpleMax,
    museDone: typeof event.muse_done === "boolean" ? event.muse_done : null,
    evacRemainSec: numberOrNull(event.evac_remain_sec),
  };
}

export function journalRunCommand(action: JournalRunAction): Record<string, unknown> {
  if (action === "start") return { type: "start_task", task: "journal" };
  if (action === "pause") return { type: "pause_task" };
  if (action === "resume") return { type: "resume_task" };
  return { type: "stop_task" };
}

export function journalRunEnabled(status: JournalRunStatus) {
  const active = status !== "idle";
  return {
    start: !active,
    pause: status === "running",
    resume: status === "paused",
    stop: active,
  } as const;
}

const copy = {
  "zh-CN": {
    title: "加页手记 · 跑局状态",
    hint: "指标随服务事件更新；缺失字段显示为空态。",
    metrics: {
      stage: "阶段", bag: "背包价值", purple: "紫箱", muse: "缪斯", evac: "撤离倒计时",
    },
    stage: {
      prepare: "准备", waiting_lobby: "等待进入大厅", entering: "进入对门", playing: "对局中",
      evacuating: "撤离", submitting: "提交", settling: "结算", running: "运行中",
    },
    museDone: "已完成", musePending: "未完成",
    status: { idle: "空闲", queued: "等待中", running: "执行中", paused: "已暂停" },
    actions: { start: "开始", pause: "暂停", resume: "恢复", stop: "停止" },
    running: "第 {cycle} / {loop} 轮", runningUnlimited: "第 {cycle} 轮 · 不限", difficulty: "难度", budget: "预算",
    unlimited: "不限", seconds: "秒",
  },
  "en-US": {
    title: "Journal run",
    hint: "Metrics follow service events; missing fields keep their empty state.",
    metrics: {
      stage: "Stage", bag: "Bag value", purple: "Purple chests", muse: "Muse", evac: "Evac countdown",
    },
    stage: {
      prepare: "Preparing", waiting_lobby: "Waiting for lobby", entering: "Entering", playing: "In match",
      evacuating: "Evacuating", submitting: "Submitting", settling: "Settling", running: "Running",
    },
    museDone: "Done", musePending: "Pending",
    status: { idle: "Idle", queued: "Queued", running: "Running", paused: "Paused" },
    actions: { start: "Start", pause: "Pause", resume: "Resume", stop: "Stop" },
    running: "Round {cycle} / {loop}", runningUnlimited: "Round {cycle} · ∞", difficulty: "Difficulty", budget: "Budget",
    unlimited: "Unlimited", seconds: "s",
  },
} as const;

const dash = "—";

export function journalStageLabel(event: JournalTaskProgress | null, language: Language): string {
  if (!event) return dash;
  const key = (event.stage ?? event.fsm_state ?? "").toLowerCase();
  const labels = copy[language].stage as Record<string, string>;
  return labels[key] ?? (event.stage || event.fsm_state || dash);
}

export function journalDurationLabel(seconds: number | null, language: Language): string {
  if (seconds === null) return dash;
  const value = Math.max(0, Math.round(seconds));
  if (value < 60) return language === "zh-CN" ? `${value} 秒` : `${value}s`;
  const minutes = Math.floor(value / 60);
  const rest = String(value % 60).padStart(2, "0");
  return `${minutes}:${rest}`;
}

export default function JournalRun({
  language,
  event,
  status,
  busy = false,
  onCommand,
}: {
  language: Language;
  event: JournalTaskProgress | null;
  status: JournalRunStatus;
  busy?: boolean;
  onCommand: (label: string, command: Record<string, unknown>) => Promise<boolean> | void;
}) {
  const t = copy[language];
  const [pending, setPending] = useState<JournalRunAction | null>(null);
  const metrics = journalRunMetrics(event);
  const enabled = journalRunEnabled(status);
  const send = (action: JournalRunAction) => {
    if (busy || pending) return;
    setPending(action);
    void Promise.resolve(onCommand(t.actions[action], journalRunCommand(action)))
      .catch(() => false)
      .finally(() => setPending(null));
  };
  return (
    <section className="panel journal-run" aria-label={t.title}>
      <div className="panel-title journal-run-head">
        <div>
          <h3>{t.title}</h3>
          <p>{t.hint}</p>
        </div>
        <span className={`tag task-status ${status}`}>{t.status[status]}</span>
      </div>
      <div className="journal-run-metrics">
        <Metric label={t.metrics.stage} value={journalStageLabel(event, language)} />
        <Metric label={t.metrics.bag}
          value={metrics.bagValue === null ? dash : metrics.bagValue.toLocaleString(language)} />
        <Metric label={t.metrics.purple} value={`${metrics.purpleConfirmed}/${metrics.purpleMax}`} />
        <Metric label={t.metrics.muse}
          value={metrics.museDone === null ? dash : metrics.museDone ? t.museDone : t.musePending} />
        <Metric label={t.metrics.evac} value={journalDurationLabel(metrics.evacRemainSec, language)} />
      </div>
      <div className="journal-run-meta">
        <span>{(event?.loop ?? 1) <= 0
          ? t.runningUnlimited.replace("{cycle}", String(event?.completed_cycles ?? 0))
          : t.running.replace("{cycle}", String(event?.completed_cycles ?? 0)).replace("{loop}", String(event?.loop ?? 1))}</span>
        <span>{t.difficulty}: {event?.difficulty ?? "S0"}</span>
        <span>{t.budget}: {(event?.sec_budget ?? 540) <= 0 ? t.unlimited : `${event?.sec_budget ?? 540} ${t.seconds}`}</span>
        {event?.fsm_state && <span>{event.fsm_state}</span>}
      </div>
      <div className="button-row journal-run-actions">
        {(["start", "pause", "resume", "stop"] as const).map((action) => (
          <button key={action} type="button"
            className={action === "start" ? "primary" : undefined}
            data-command={journalRunCommand(action).type}
            disabled={busy || pending !== null || !enabled[action]}
            onClick={() => send(action)}>
            {pending === action ? "…" : t.actions[action]}
          </button>
        ))}
      </div>
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="journal-run-metric">
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  );
}
