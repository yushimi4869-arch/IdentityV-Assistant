import type { JournalHistoryRow } from "./types";

export type JournalRange = "today" | "7d" | "30d" | "all";

export interface JournalSummary {
  total: number;
  success: number;
  fail: number;
  rate: number;
  avgDurationSec: number | null;
  totalDurationSec: number;
  totalValue: number;
  avgValue: number;
  maxValue: number;
  avgPurple: number;
  museDone: number;
  todayCount: number;
  currentStreak: number;
  longestStreak: number;
}

export interface ValueParts {
  main: string;
  unit: string;
}

export interface JournalChartBar {
  index: number;
  startedAt: string;
  outcome: "success" | "fail" | "unknown";
  value: number;
  durationSec: number | null;
}

export interface JournalCalendarCell {
  dateKey: string;
  runs: number;
  wins: number;
  totalValue: number;
  level: 0 | 1 | 2 | 3 | 4;
  isToday: boolean;
  isFuture: boolean;
}

export interface JournalCalendar {
  weeks: JournalCalendarCell[][];
}

type Language = "zh-CN" | "en-US";

export function durationOf(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function localDateKey(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function isoDateKey(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : localDateKey(d);
}

export function clockOfIso(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace("T", " ");
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatCompactValue(value: number, language: Language): string {
  const n = Number.isFinite(value) ? Math.max(0, Math.round(value)) : 0;
  if (language === "zh-CN") {
    if (n >= 1e4) {
      const r = n / 1e4;
      return `${r >= 100 ? r.toFixed(0) : r.toFixed(1).replace(/\.0$/, "")}万`;
    }
    return n.toLocaleString("zh-CN");
  }
  if (n >= 1e6) return `${(n / 1e6).toFixed(2).replace(/\.?0+$/, "")}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1).replace(/\.0$/, "")}k`;
  return n.toLocaleString("en-US");
}

export function formatCompactValueParts(value: number, language: Language): ValueParts {
  const n = Number.isFinite(value) ? Math.max(0, Math.round(value)) : 0;
  if (language === "zh-CN") {
    if (n >= 1e4) {
      const r = n / 1e4;
      return { main: r >= 100 ? r.toFixed(0) : r.toFixed(1).replace(/\.0$/, ""), unit: "万" };
    }
    return { main: n.toLocaleString("zh-CN"), unit: "" };
  }
  if (n >= 1e6) return { main: (n / 1e6).toFixed(2).replace(/\.?0+$/, ""), unit: "M" };
  if (n >= 1e3) return { main: (n / 1e3).toFixed(1).replace(/\.0$/, ""), unit: "k" };
  return { main: n.toLocaleString("en-US"), unit: "" };
}

export function formatAvgDurationParts(seconds: number | null, language: Language): ValueParts {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return { main: "—", unit: "" };
  const zh = language === "zh-CN";
  if (seconds < 60) return { main: String(Math.round(seconds)), unit: zh ? "秒" : "s" };
  const mins = seconds / 60;
  return { main: mins >= 100 ? mins.toFixed(0) : mins.toFixed(1), unit: zh ? "分钟" : "m" };
}

export function formatTotalHoursParts(seconds: number | null, language: Language): ValueParts {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return { main: "—", unit: "" };
  const zh = language === "zh-CN";
  if (seconds >= 3600) {
    const hrs = seconds / 3600;
    return { main: hrs >= 100 ? hrs.toFixed(0) : hrs.toFixed(1), unit: "h" };
  }
  if (seconds >= 60) return { main: String(Math.round(seconds / 60)), unit: zh ? "分钟" : "m" };
  return { main: String(Math.round(seconds)), unit: zh ? "秒" : "s" };
}

export function difficultyLabel(difficulty: string | undefined, language: Language): string {
  const norm = (difficulty ?? "").trim().toUpperCase();
  if (!norm || norm === "S0" || norm === "NOVICE") {
    return language === "zh-CN" ? "厄运之女 · 新手" : "Doom's Daughter · Novice";
  }
  if (norm === "S1") {
    return language === "zh-CN" ? "磷光症" : "Phosphorescence";
  }
  return (difficulty ?? "").trim();
}

export function filterRowsByRange(rows: JournalHistoryRow[], range: JournalRange, nowMs = Date.now()): JournalHistoryRow[] {
  if (range === "all") return rows;
  if (range === "today") {
    const today = localDateKey(new Date(nowMs));
    return rows.filter((row) => isoDateKey(row.started_at) === today);
  }
  const cutoff = nowMs - (range === "7d" ? 7 : 30) * 24 * 60 * 60 * 1000;
  return rows.filter((row) => {
    const ts = Date.parse(row.started_at ?? "");
    return Number.isFinite(ts) && ts >= cutoff;
  });
}

export function computeStreaks(rows: JournalHistoryRow[]): {
  currentStreak: number;
  longestStreak: number;
  streakAtIndex: Map<number, number>;
} {
  let longestStreak = 0;
  let running = 0;
  const streakAtIndex = new Map<number, number>();
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    if (rows[i]?.outcome === "success") {
      running += 1;
      if (running > longestStreak) longestStreak = running;
      streakAtIndex.set(i, running);
    } else {
      running = 0;
    }
  }
  let currentStreak = 0;
  for (let i = 0; i < rows.length && rows[i]?.outcome === "success"; i += 1) {
    currentStreak += 1;
  }
  return { currentStreak, longestStreak, streakAtIndex };
}

export function summarizeJournalHistory(rows: JournalHistoryRow[], nowMs = Date.now()): JournalSummary {
  const total = rows.length;
  const success = rows.filter((r) => r.outcome === "success").length;
  const fail = rows.filter((r) => r.outcome === "fail").length;
  const durations = rows.map((r) => durationOf(r.duration_sec)).filter((d): d is number => d !== null);
  const totalDurationSec = durations.reduce((sum, d) => sum + d, 0);
  const values = rows.map((r) => (typeof r.value === "number" && Number.isFinite(r.value) ? Math.max(0, r.value) : 0));
  const totalValue = values.reduce((sum, v) => sum + v, 0);
  const maxValue = values.reduce((mx, v) => Math.max(mx, v), 0);
  const purples = rows.map((r) => (typeof r.purple_confirmed === "number" ? r.purple_confirmed : 0));
  const museDone = rows.filter((r) => Boolean(r.muse_done)).length;
  const today = localDateKey(new Date(nowMs));
  const todayCount = rows.filter((r) => isoDateKey(r.started_at) === today).length;
  const { currentStreak, longestStreak } = computeStreaks(rows);
  return {
    total,
    success,
    fail,
    rate: total ? Math.round((success / total) * 1000) / 10 : 0,
    avgDurationSec: durations.length ? totalDurationSec / durations.length : null,
    totalDurationSec,
    totalValue,
    avgValue: total ? Math.round(totalValue / total) : 0,
    maxValue,
    avgPurple: total ? purples.reduce((sum, p) => sum + p, 0) / total : 0,
    museDone,
    todayCount,
    currentStreak,
    longestStreak,
  };
}

export function buildChartBars(rows: JournalHistoryRow[], limit = 16): JournalChartBar[] {
  return rows
    .slice(0, limit)
    .reverse()
    .map((row, index) => ({
      index,
      startedAt: row.started_at ?? "",
      outcome: row.outcome === "success" || row.outcome === "fail" ? row.outcome : "unknown",
      value: typeof row.value === "number" && Number.isFinite(row.value) ? Math.max(0, row.value) : 0,
      durationSec: durationOf(row.duration_sec),
    }));
}

export function buildJournalCalendar(
  rows: JournalHistoryRow[],
  weeks = 8,
  nowMs = Date.now(),
  _language: Language = "zh-CN",
): JournalCalendar {
  const byDay = new Map<string, { runs: number; wins: number; totalValue: number }>();
  for (const row of rows) {
    const key = isoDateKey(row.started_at);
    if (!key) continue;
    const entry = byDay.get(key) ?? { runs: 0, wins: 0, totalValue: 0 };
    entry.runs += 1;
    if (row.outcome === "success") entry.wins += 1;
    if (typeof row.value === "number" && Number.isFinite(row.value)) {
      entry.totalValue += Math.max(0, row.value);
    }
    byDay.set(key, entry);
  }
  const nowDate = new Date(nowMs);
  const todayStart = new Date(nowDate.getFullYear(), nowDate.getMonth(), nowDate.getDate());
  const todayKey = localDateKey(todayStart);
  const mondayOffset = (todayStart.getDay() + 6) % 7;
  const currentWeekMonday = new Date(todayStart);
  currentWeekMonday.setDate(todayStart.getDate() - mondayOffset);
  const firstMonday = new Date(currentWeekMonday);
  firstMonday.setDate(currentWeekMonday.getDate() - (Math.max(1, weeks) - 1) * 7);

  const grid: JournalCalendarCell[][] = [];
  for (let w = 0; w < weeks; w += 1) {
    const week: JournalCalendarCell[] = [];
    for (let d = 0; d < 7; d += 1) {
      const cellDate = new Date(firstMonday);
      cellDate.setDate(firstMonday.getDate() + w * 7 + d);
      const dateKey = localDateKey(cellDate);
      const agg = byDay.get(dateKey) ?? { runs: 0, wins: 0, totalValue: 0 };
      const level: 0 | 1 | 2 | 3 | 4 =
        agg.runs === 0 ? 0 : agg.runs === 1 ? 1 : agg.runs === 2 ? 2 : agg.runs <= 4 ? 3 : 4;
      week.push({
        dateKey,
        runs: agg.runs,
        wins: agg.wins,
        totalValue: agg.totalValue,
        level,
        isToday: dateKey === todayKey,
        isFuture: cellDate.getTime() > todayStart.getTime(),
      });
    }
    grid.push(week);
  }
  return { weeks: grid };
}
