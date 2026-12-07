import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { bridge } from "./bridge";
import { journalDurationLabel, journalRunMetrics, journalStageLabel } from "./JournalRun";
import type { LogLevel } from "./logs";
import type { EngineEvent, JournalTaskProgress, Settings } from "./types";
import "./overlay.css";

type Language = Settings["app"]["language"];
type OverlayMode = Settings["overlay"]["mode"];

export interface OverlayLogLine {
  id: string;
  time: string;
  level: LogLevel;
  message: string;
}

const LOG_LIMIT = 14;
const STORED_LIMIT = 40;
const dash = "—";

const copy = {
  "zh-CN": {
    title: "实时运行日志",
    waiting: "等待运行日志…",
    labels: { stage: "阶段", bag: "背包", purple: "紫箱", muse: "缪斯", evac: "撤离" },
    museDone: "已完成",
    musePending: "未完成",
    fallback: { start: "任务开始", paused: "任务暂停", resumed: "任务恢复", finished: "任务结束" },
  },
  "en-US": {
    title: "Live run log",
    waiting: "Waiting for run logs…",
    labels: { stage: "Stage", bag: "Bag", purple: "Purple", muse: "Muse", evac: "Evac" },
    museDone: "Done",
    musePending: "Pending",
    fallback: { start: "Task started", paused: "Task paused", resumed: "Task resumed", finished: "Task ended" },
  },
} as const;

export function isOverlayWindow(label?: string): boolean {
  if (label !== undefined) return label === "overlay";
  try {
    return getCurrentWindow().label === "overlay";
  } catch {
    return false;
  }
}

function clockLabel(timestamp: string | undefined): string {
  const value = timestamp ? new Date(timestamp) : null;
  if (!value || Number.isNaN(value.getTime())) return "--:--:--";
  return [value.getHours(), value.getMinutes(), value.getSeconds()]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");
}

function levelOf(event: EngineEvent): LogLevel {
  if (event.type === "error") return "error";
  return event.level && ["debug", "info", "warning", "error"].includes(event.level)
    ? (event.level as LogLevel)
    : "info";
}

/** Turns bridge events into one overlay line; heartbeat/metrics stay out. */
export function overlayLogLine(
  event: EngineEvent,
  language: Language,
  sequence: number,
): OverlayLogLine | null {
  if (event.type === "heartbeat" || event.type === "metrics") return null;
  const fallback = copy[language].fallback;
  const separator = language === "zh-CN" ? "：" : ": ";
  const message =
    typeof event.message === "string" && event.message.trim()
      ? event.message.trim()
      : event.type === "task_started"
        ? `${fallback.start}${separator}${event.task_id ?? "?"}`
        : event.type === "task_paused"
          ? fallback.paused
          : event.type === "task_resumed"
            ? fallback.resumed
            : event.type === "task_finished"
              ? `${fallback.finished}${separator}${event.reason ?? "?"}`
              : null;
  if (!message) return null;
  return {
    id: `${event.timestamp ?? "event"}-${sequence}`,
    time: clockLabel(event.timestamp),
    level: levelOf(event),
    message,
  };
}

export function tailLogLines(lines: OverlayLogLine[], limit = LOG_LIMIT): OverlayLogLine[] {
  return lines.slice(-limit);
}

function formatBag(value: number | null, language: Language): string {
  return value === null ? dash : value.toLocaleString(language);
}

function metricSummary(journal: JournalTaskProgress | null, language: Language): string {
  const t = copy[language];
  const metrics = journalRunMetrics(journal);
  const muse = metrics.museDone === null ? dash : metrics.museDone ? t.museDone : t.musePending;
  return [
    `${t.labels.stage} ${journalStageLabel(journal, language)}`,
    `${t.labels.bag} ${formatBag(metrics.bagValue, language)}`,
    `${t.labels.purple} ${metrics.purpleConfirmed}/${metrics.purpleMax}`,
    `${t.labels.muse} ${muse}`,
    `${t.labels.evac} ${journalDurationLabel(metrics.evacRemainSec, language)}`,
  ].join(" · ");
}

export default function OverlayView({
  language: initialLanguage,
  mode: initialMode,
  initialEvents = [],
  initialJournal = null,
}: {
  language?: Language;
  mode?: OverlayMode;
  initialEvents?: OverlayLogLine[];
  initialJournal?: JournalTaskProgress | null;
} = {}) {
  const [language, setLanguage] = useState<Language>(initialLanguage ?? "zh-CN");
  const [mode, setMode] = useState<OverlayMode>(initialMode ?? "sidebar");
  const [lines, setLines] = useState<OverlayLogLine[]>(initialEvents.slice(-STORED_LIMIT));
  const [journal, setJournal] = useState<JournalTaskProgress | null>(initialJournal);
  const sequence = useRef(initialEvents.length + 1);
  const languageRef = useRef(language);
  const logRef = useRef<HTMLDivElement | null>(null);
  const t = copy[language];

  useEffect(() => {
    languageRef.current = language;
  }, [language]);

  useEffect(() => {
    document.documentElement.dataset.overlay = "1";
    let disposed = false;
    let unlisten: (() => void) | undefined;
    const load = () =>
      bridge
        .loadSettings()
        .then((settings) => {
          if (disposed) return;
          setLanguage(settings.app.language === "en-US" ? "en-US" : "zh-CN");
          setMode(settings.overlay?.mode ?? "sidebar");
        })
        .catch(() => undefined);
    void load();
    void bridge
      .onEngineEvent((event) => {
        if (event.type === "settings_reloaded") {
          void load();
          return;
        }
        const line = overlayLogLine(event, languageRef.current, sequence.current++);
        if (line)
          setLines((current) => [...current.slice(-(STORED_LIMIT - 1)), line]);
        const feedback = event.type === "heartbeat"
          ? (event.task_feedback as JournalTaskProgress | undefined)
          : (event as JournalTaskProgress);
        if (
          (event.type === "task_progress" || event.type === "heartbeat") &&
          feedback?.task_id === "journal"
        )
          setJournal({ ...feedback, task_id: "journal" });
      })
      .then((dispose) => {
        if (disposed) dispose();
        else unlisten = dispose;
      })
      .catch(() => undefined);
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, []);

  useEffect(() => {
    const element = logRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [lines]);

  const visible = tailLogLines(lines);
  const metrics = journalRunMetrics(journal);

  if (mode === "corner") {
    const latest = visible[visible.length - 1];
    return (
      <div className="overlay-root overlay-corner" aria-label={t.title}>
        <div className="overlay-corner-metrics">{metricSummary(journal, language)}</div>
        <div className={`overlay-corner-log ${latest ? latest.level : "info"}`}>
          {latest ? `${latest.time} ${latest.message}` : t.waiting}
        </div>
      </div>
    );
  }

  return (
    <div className="overlay-root overlay-sidebar" aria-label={t.title}>
      <header className="overlay-head">
        <span className="overlay-dot" aria-hidden="true" />
        <strong>{t.title}</strong>
      </header>
      <div className="overlay-metrics">
        <span>{t.labels.stage} {journalStageLabel(journal, language)}</span>
        <span>{t.labels.bag} {formatBag(metrics.bagValue, language)}</span>
        <span>{t.labels.purple} {metrics.purpleConfirmed}/{metrics.purpleMax}</span>
        <span>{t.labels.muse} {metrics.museDone === null ? dash : metrics.museDone ? t.museDone : t.musePending}</span>
        <span>{t.labels.evac} {journalDurationLabel(metrics.evacRemainSec, language)}</span>
      </div>
      <div className="overlay-logs" ref={logRef}>
        {visible.length ? (
          visible.map((line) => (
            <div key={line.id} className={`overlay-log-line ${line.level}`}>
              <time>{line.time}</time>
              <span>{line.message}</span>
            </div>
          ))
        ) : (
          <p className="overlay-empty">{t.waiting}</p>
        )}
      </div>
    </div>
  );
}
