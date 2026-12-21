import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let statsMod;
let JournalRuns;

// Fixed reference clock: 2026-12-07 19:00 local time.
const NOW_MS = new Date(2026, 11, 7, 19, 0, 0).getTime();

function isoOffset(daysAgo, hour, minute) {
  const d = new Date(2026, 11, 7 - daysAgo, hour, minute, 0);
  return d.toISOString();
}

const SAMPLE_ROWS = [
  // Newest-first, matching journal_history() backend order (6 consecutive wins today, 2 older fails).
  { started_at: isoOffset(0, 18, 10), duration_sec: 450, outcome: "success", value: 27000, purple_confirmed: 2, purple_max: 2, muse_done: true, difficulty: "S0" },
  { started_at: isoOffset(0, 17, 40), duration_sec: 510, outcome: "success", value: 31000, purple_confirmed: 2, purple_max: 2, muse_done: true, difficulty: "S0" },
  { started_at: isoOffset(0, 17, 10), duration_sec: 600, outcome: "success", value: 36000, purple_confirmed: 2, purple_max: 2, muse_done: true, difficulty: "S0" },
  { started_at: isoOffset(0, 16, 35), duration_sec: 540, outcome: "success", value: 26000, purple_confirmed: 1, purple_max: 2, muse_done: true, difficulty: "S0" },
  { started_at: isoOffset(0, 15, 50), duration_sec: 480, outcome: "success", value: 17000, purple_confirmed: 1, purple_max: 2, muse_done: false, difficulty: "S0" },
  { started_at: isoOffset(0, 15, 10), duration_sec: 768, outcome: "success", value: 37000, purple_confirmed: 2, purple_max: 2, muse_done: true, difficulty: "S0" },
  { started_at: isoOffset(1, 22, 15), duration_sec: 420, outcome: "fail", value: 0, bag_peak: 12000, purple_confirmed: 1, purple_max: 2, muse_done: false, difficulty: "S0" },
  { started_at: isoOffset(2, 21, 5), duration_sec: 390, outcome: "fail", value: 0, bag_peak: 0, purple_confirmed: 0, purple_max: 2, muse_done: false, difficulty: "S0" },
];

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  statsMod = await server.ssrLoadModule("/src/journalStats.ts");
  JournalRuns = (await server.ssrLoadModule("/src/JournalRuns.tsx")).default;
});
after(async () => { await server?.close(); });

const renderRuns = (props) => renderToStaticMarkup(createElement(JournalRuns, props));

test("value and duration formatters produce crisp Chinese and English units", () => {
  assert.equal(statsMod.formatCompactValue(37000, "zh-CN"), "3.7万");
  assert.equal(statsMod.formatCompactValue(174000, "zh-CN"), "17.4万");
  assert.equal(statsMod.formatCompactValue(9500, "zh-CN"), "9,500");
  assert.equal(statsMod.formatCompactValue(37000, "en-US"), "37k");
  assert.equal(statsMod.formatCompactValue(37500, "en-US"), "37.5k");
  assert.equal(statsMod.formatCompactValue(1_250_000, "en-US"), "1.25M");

  assert.deepEqual(statsMod.formatCompactValueParts(174000, "zh-CN"), { main: "17.4", unit: "万" });
  assert.deepEqual(statsMod.formatAvgDurationParts(540, "zh-CN"), { main: "9.0", unit: "分钟" });
  assert.deepEqual(statsMod.formatAvgDurationParts(540, "en-US"), { main: "9.0", unit: "m" });
  assert.deepEqual(statsMod.formatAvgDurationParts(null, "zh-CN"), { main: "—", unit: "" });
  assert.deepEqual(statsMod.formatTotalHoursParts(4158, "zh-CN"), { main: "1.2", unit: "h" });
  assert.deepEqual(statsMod.formatTotalHoursParts(1800, "zh-CN"), { main: "30", unit: "分钟" });
  assert.equal(statsMod.difficultyLabel("S0", "zh-CN"), "厄运之女 · 新手");
  assert.equal(statsMod.difficultyLabel("S0", "en-US"), "Doom's Daughter · Novice");
});

test("range filter, streak tracker, summary, chart bars and 8-week calendar are consistent", () => {
  const todayRows = statsMod.filterRowsByRange(SAMPLE_ROWS, "today", NOW_MS);
  assert.equal(todayRows.length, 6);
  assert.equal(statsMod.filterRowsByRange(SAMPLE_ROWS, "7d", NOW_MS).length, 8);
  assert.equal(statsMod.filterRowsByRange(SAMPLE_ROWS, "30d", NOW_MS).length, 8);

  const streaks = statsMod.computeStreaks(SAMPLE_ROWS);
  assert.equal(streaks.currentStreak, 6);
  assert.equal(streaks.longestStreak, 6);
  assert.equal(streaks.streakAtIndex.get(0), 6);
  assert.equal(streaks.streakAtIndex.get(5), 1);
  assert.equal(streaks.streakAtIndex.has(6), false);

  const stats = statsMod.summarizeJournalHistory(SAMPLE_ROWS, NOW_MS);
  assert.equal(stats.total, 8);
  assert.equal(stats.success, 6);
  assert.equal(stats.fail, 2);
  assert.equal(stats.rate, 75);
  assert.equal(stats.totalValue, 174000);
  assert.equal(stats.maxValue, 37000);
  assert.equal(stats.todayCount, 6);
  assert.equal(stats.museDone, 5);

  const bars = statsMod.buildChartBars(SAMPLE_ROWS, 16);
  assert.equal(bars.length, 8);
  // Chronological oldest -> newest: fails first, latest 27000 last.
  assert.equal(bars[0].outcome, "fail");
  assert.equal(bars[bars.length - 1].value, 27000);

  const cal = statsMod.buildJournalCalendar(SAMPLE_ROWS, 8, NOW_MS, "zh-CN");
  assert.equal(cal.weeks.length, 8);
  for (const week of cal.weeks) assert.equal(week.length, 7);
  const allCells = cal.weeks.flat();
  const todayCell = allCells.find((c) => c.isToday);
  assert.ok(todayCell);
  assert.equal(todayCell.runs, 6);
  assert.equal(todayCell.wins, 6);
  assert.equal(todayCell.totalValue, 174000);
  assert.equal(todayCell.level, 4);
  assert.ok(allCells.some((c) => c.isFuture));
});

test("JournalRuns renders one cream ledger block plus a hairline table in zh-CN", () => {
  const html = renderRuns({
    language: "zh-CN",
    event: { stage: "playing", completed_cycles: 3, loop: 0, bag_value: 18500, purple_confirmed: 1, purple_max: 2, muse_done: true },
    status: "running",
    onCommand: async () => true,
    onNotice: () => {},
    initialRows: SAMPLE_ROWS,
    nowMs: NOW_MS,
  });

  // 顶部账线区：状态行 + 六项实时指标 + 最近 7 天汇总，同一块米白框内只用分隔线
  assert.match(html, /class="jr-card jr-run-block"/);
  assert.match(html, /探索概览/);
  assert.match(html, /执行中/);
  assert.match(html, /第 3 轮 · 不限/);
  assert.match(html, /18,500/);
  assert.match(html, /class="jr-metrics"/);
  assert.match(html, /class="jr-summary"/);
  assert.match(html, /最近 7 天/);

  // 米白框内不再层层套框：指标卡与独立汇总卡已移除
  assert.doesNotMatch(html, /jr-kpi-grid/);
  assert.doesNotMatch(html, /jr-live-grid/);
  assert.doesNotMatch(html, /jr-rate-strip/);
  // 走势图与揭示日历按线框稿移除
  assert.doesNotMatch(html, /jr-bar-svg/);
  assert.doesNotMatch(html, /jr-cal-cell/);
  assert.doesNotMatch(html, /jr-match-card/);

  // 底部最近对局：细线表格直读 + 范围/结果过滤 + 导出
  assert.match(html, /class="jr-card jr-history"/);
  assert.match(html, /class="jr-table"/);
  assert.match(html, /<th scope="col">时间<\/th>/);
  assert.match(html, /撤离价值/);
  assert.match(html, /全部 8/);
  assert.match(html, /成功 6/);
  assert.match(html, /失败 2/);
  assert.match(html, /厄运之女 · 新手/);
  assert.match(html, /6 连胜/);
  assert.match(html, /峰值 1\.2万/);
});

test("JournalRuns renders clean empty state and English copy without Chinese leftovers", () => {
  const html = renderRuns({
    language: "en-US",
    event: { completed_cycles: 2, loop: 0 },
    status: "idle",
    onCommand: async () => true,
    onNotice: () => {},
    initialRows: [],
    nowMs: NOW_MS,
  });
  assert.match(html, /Exploration overview/);
  assert.match(html, /Round 2 · ∞/);
  assert.match(html, /Last 7 days/);
  assert.match(html, /Recent runs/);
  assert.match(html, /No runs yet/);
  assert.doesNotMatch(html, /Recent value trend/);
  assert.doesNotMatch(html, /Reveal calendar/);
  assert.equal(/[\u4e00-\u9fff]/.test(html), false);
});

