import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const overlayCss = readFileSync(fileURLToPath(new URL("../src/overlay.css", import.meta.url)), "utf8");

let server;
let OverlayView, tailLogLines, overlayLogLine, isOverlayWindow, SettingsPage, engineSettingsPayload;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const overlay = await server.ssrLoadModule("/src/OverlayView.tsx");
  OverlayView = overlay.default;
  tailLogLines = overlay.tailLogLines;
  overlayLogLine = overlay.overlayLogLine;
  isOverlayWindow = overlay.isOverlayWindow;
  const app = await server.ssrLoadModule("/src/App.tsx");
  SettingsPage = app.SettingsPage;
  engineSettingsPayload = app.engineSettingsPayload;
});
after(async () => { await server?.close(); });

const render = (props = {}) => renderToStaticMarkup(createElement(OverlayView, props));

function lines(count) {
  return Array.from({ length: count }, (_, index) => ({
    id: `line-${index}`,
    time: "12:34:56",
    level: "info",
    message: `line-${String(index + 1).padStart(2, "0")}`,
  }));
}

function lineElement(markup, message) {
  const at = markup.indexOf(message);
  assert.notEqual(at, -1, `missing log message: ${message}`);
  const start = markup.lastIndexOf('<div class="overlay-log-line', at);
  return markup.slice(start, markup.indexOf("</div>", at));
}

test("info log lines render neutral and never carry the red error class", () => {
  const markup = render({
    initialEvents: [{ id: "i", time: "12:00:00", level: "info", message: "routine fsm line" }],
  });
  const element = lineElement(markup, "routine fsm line");
  assert.match(element, /class="overlay-log-line info"/);
  assert.ok(!element.includes("error"), "info lines must not be colored as errors");
  assert.match(overlayCss, /\.overlay-log-line \{[\s\S]*?color: #eeeae1;/);
});

test("error log lines keep the red error class", () => {
  const markup = render({
    initialEvents: [{ id: "e", time: "12:00:00", level: "error", message: "engine crashed" }],
  });
  assert.match(lineElement(markup, "engine crashed"), /class="overlay-log-line error"/);
  assert.match(overlayCss, /\.overlay-log-line\.error span \{ color: #ff9a8a; \}/);
});

test("warning log lines render amber in both sidebar and corner modes", () => {
  const warning = { id: "w", time: "12:00:00", level: "warning", message: "template cache cold" };
  const sidebar = render({ initialEvents: [warning] });
  assert.match(lineElement(sidebar, "template cache cold"), /class="overlay-log-line warning"/);
  const corner = render({ mode: "corner", initialEvents: [warning] });
  assert.match(corner, /class="overlay-corner-log warning"/);
  assert.match(overlayCss, /\.overlay-log-line\.warning span \{ color: #ffd27a; \}/);
  assert.match(overlayCss, /\.overlay-corner-log\.warning \{ color: #ffd27a; \}/);
});

test("sidebar renders only the last 14 log lines and keeps the tail", () => {
  const all = lines(20);
  assert.deepEqual(tailLogLines(all).map((line) => line.message), all.slice(-14).map((line) => line.message));
  const markup = render({ language: "zh-CN", initialEvents: all });
  assert.equal((markup.match(/class="overlay-log-line/g) || []).length, 14);
  assert.match(markup, /line-20/);
  assert.ok(!markup.includes("line-06"), "older lines are dropped from the visible tail");
});

test("journal metrics reuse the task_progress parsing", () => {
  const journal = {
    task_id: "journal", stage: "evacuating", bag_value: 1234, purple_confirmed: 1,
    purple_max: 2, muse_done: true, evac_remain_sec: 95,
  };
  const markup = render({ language: "zh-CN", initialJournal: journal });
  assert.match(markup, /阶段 撤离/);
  assert.match(markup, /背包 1,234/);
  assert.match(markup, /紫箱 1\/2/);
  assert.match(markup, /缪斯 已完成/);
  assert.match(markup, /撤离 1:35/);
});

test("corner mode is a compact two-row mask with the latest log line", () => {
  const journal = { task_id: "journal", stage: "playing", bag_value: 88, purple_max: 2 };
  const markup = render({
    language: "en-US", mode: "corner", initialJournal: journal,
    initialEvents: [{ id: "only", time: "12:00:00", level: "info", message: "latest event" }],
  });
  assert.match(markup, /overlay-corner/);
  assert.match(markup, /Stage In match/);
  assert.match(markup, /Bag 88/);
  assert.match(markup, /Purple 0\/2/);
  assert.match(markup, /12:00:00 latest event/);
  assert.equal((markup.match(/overlay-corner-log/g) || []).length, 1);
  assert.ok(!markup.includes("overlay-logs"), "corner mode has no full log list");
});

test("Chinese and English overlay labels are both complete", () => {
  const zh = render({ language: "zh-CN" });
  const en = render({ language: "en-US" });
  assert.match(zh, /实时运行日志/);
  assert.match(zh, /阶段/);
  assert.match(zh, /背包/);
  assert.match(zh, /等待运行日志/);
  assert.match(en, /Live run log/);
  assert.match(en, /Evac/);
  assert.match(en, /Waiting for run logs/);
  assert.ok(!en.includes("实时运行日志"));
  assert.equal(isOverlayWindow("overlay"), true);
  assert.equal(isOverlayWindow("main"), false);
});

test("overlay log lines skip heartbeats and synthesize task events", () => {
  assert.equal(overlayLogLine({ type: "heartbeat" }, "zh-CN", 1), null);
  assert.equal(overlayLogLine({ type: "metrics" }, "zh-CN", 2), null);
  const line = overlayLogLine({ type: "task_started", task_id: "journal", timestamp: "2026-12-05T04:30:00Z" }, "zh-CN", 3);
  assert.equal(line.message, "任务开始：journal");
  assert.match(line.time, /\d{2}:\d{2}:\d{2}/);
  assert.equal(overlayLogLine({ type: "task_started", task_id: "journal" }, "en-US", 4).message, "Task started: journal");
});

function settings(mode = "sidebar") {
  return {
    tasks: { enabled: ["login_lobby"] },
    app: {
      language: "zh-CN", theme: "light", launch_engine_on_start: false, launch_on_login: false,
      minimize_to_tray: false, ui_scale_percent: 100, engine_hotkey: "F3", recognition_hotkey: "P",
      floor_hotkey: "F6", diagnostic_images: false, developer_mode: false, prevent_system_sleep: false,
      prevent_display_sleep: false, check_updates_on_start: true, update_prereleases: false,
      update_source: "direct",
    },
    engine: { memory_protection: false, heartbeat_interval_seconds: 2 },
    game_window: {
      executable_path: "", resolution: "1600x900", position: "top_right", borderless_layout: false,
      process_names: ["dwrg.exe", "IdentityV.exe"], title_contains: ["第五人格", "Identity V"],
      class_names: [],
    },
    capture: { backend: "wgc", idle_fps: 3, active_fps: 10 },
    overlay: { mode },
    vision: { template_threshold: 0.85, state_confirmation_count: 2 },
    automation: {
      login_platform: "android", login_timeout_seconds: 300, screenshot_after_click_ms: 500,
      click_after_detection_ms: 500, click_position_jitter_px: 14, click_interval_jitter_ms: 120,
      click_duration_jitter_ms: 15, blackjack_infinite_loop: false, hunter_match_infinite_loop: false,
      hunter_rank_infinite_loop: false, hide_seek_infinite_loop: false, camera_turn_scale_percent: 100,
    },
    debug: { save_debug_screenshots: false, save_failure_screenshots: true, verbose_logs: false },
  };
}

const renderSettings = (mode, language = "zh-CN") => renderToStaticMarkup(createElement(SettingsPage, {
  language, settings: settings(mode), setSettings: () => {}, support: null, onNotice: () => {},
}));

function settingRow(markup, label) {
  const labelAt = markup.indexOf(`>${label}<`);
  assert.notEqual(labelAt, -1, `missing setting label: ${label}`);
  const start = markup.lastIndexOf('<div class="setting-row">', labelAt);
  const end = markup.indexOf('<div class="setting-row">', start + 1);
  return markup.slice(start, end === -1 ? undefined : end);
}

test("settings offer off, sidebar and corner with sidebar selected by default", () => {
  const row = settingRow(renderSettings("sidebar"), "依附模式");
  assert.match(row, /<option value="off">关闭<\/option>/);
  assert.match(row, /<option value="sidebar" selected="">侧边栏<\/option>/);
  assert.match(row, /<option value="corner">左下角遮罩<\/option>/);
  assert.match(row, /WGC 窗口捕捉/);

  const corner = settingRow(renderSettings("corner"), "依附模式");
  assert.match(corner, /<option value="corner" selected="">左下角遮罩<\/option>/);
  const off = settingRow(renderSettings("off"), "依附模式");
  assert.match(off, /<option value="off" selected="">关闭<\/option>/);
});

test("settings overlay option is translated and carried to the engine payload", () => {
  const row = settingRow(renderSettings("sidebar", "en-US"), "Overlay mode");
  assert.match(row, /<option value="sidebar" selected="">Sidebar<\/option>/);
  assert.match(row, /Bottom-left corner/);
  assert.match(row, /WGC window capture/);
  assert.equal(engineSettingsPayload(settings("corner")).overlay.mode, "corner");
  assert.equal(engineSettingsPayload(settings("off")).overlay.mode, "off");
  assert.equal("journal_view" in engineSettingsPayload(settings()), false);
});
