import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let SettingsPage, engineSettingsPayload, hotkeyCommand, DEFAULT_HOTKEYS, overlayHotkeyConflict;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const app = await server.ssrLoadModule("/src/App.tsx");
  SettingsPage = app.SettingsPage;
  engineSettingsPayload = app.engineSettingsPayload;
  const hotkeys = await server.ssrLoadModule("/src/hotkeys.ts");
  hotkeyCommand = hotkeys.hotkeyCommand;
  DEFAULT_HOTKEYS = hotkeys.DEFAULT_HOTKEYS;
  overlayHotkeyConflict = hotkeys.overlayHotkeyConflict;
});
after(async () => { await server?.close(); });

function settings(hotkeys = { ...DEFAULT_HOTKEYS }) {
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
    hotkeys,
    overlay: { mode: "sidebar" },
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

const render = (language, hotkeys) => renderToStaticMarkup(createElement(SettingsPage, {
  language, settings: settings(hotkeys), setSettings: () => {}, support: null, onNotice: () => {},
}));

function row(markup, label) {
  const labelAt = markup.indexOf(`>${label}<`);
  assert.notEqual(labelAt, -1, `missing setting label: ${label}`);
  const start = markup.lastIndexOf('<div class="setting-row">', labelAt);
  const end = markup.indexOf('<div class="setting-row">', start + 1);
  return markup.slice(start, end === -1 ? undefined : end);
}

test("start hotkey launches the selected task from idle and defaults to journal", () => {
  assert.deepEqual(hotkeyCommand("start", "idle", "blackjack"), {
    type: "start_task", task: "blackjack",
  });
  assert.deepEqual(hotkeyCommand("start", "idle"), { type: "start_task", task: "journal" });
  assert.deepEqual(hotkeyCommand("start", "stopped", "hunter"), {
    type: "start_task", task: "hunter",
  });
});

test("start hotkey resumes when paused and ignores a running task", () => {
  assert.deepEqual(hotkeyCommand("start", "paused", "blackjack"), { type: "resume_task" });
  assert.equal(hotkeyCommand("start", "running", "blackjack"), null);
  assert.equal(hotkeyCommand("start", "starting", "blackjack"), null);
});

test("stop hotkey stops only an active task", () => {
  assert.deepEqual(hotkeyCommand("stop", "running", "blackjack"), { type: "stop_task" });
  assert.deepEqual(hotkeyCommand("stop", "paused", "blackjack"), { type: "stop_task" });
  assert.equal(hotkeyCommand("stop", "idle"), null);
  assert.equal(hotkeyCommand("stop", "stopped"), null);
});

test("global hotkey settings render defaults, saved values and conflict hint", () => {
  const defaults = render("zh-CN");
  assert.match(defaults, /全局快捷键/);
  assert.match(defaults, /全局生效（含游戏前台）/);
  assert.match(defaults, /注册会失败并提示/);
  assert.match(row(defaults, "启动任务"), /value="Ctrl\+Alt\+J"/);
  assert.match(row(defaults, "停止任务"), /value="Ctrl\+Alt\+K"/);
  assert.match(row(defaults, "切换实时日志遮罩"), /value="Ctrl\+Alt\+O"/);
  assert.ok(
    !row(defaults, "切换实时日志遮罩").includes("与启动或停止快捷键重复"),
    "the default overlay shortcut must not warn",
  );

  const custom = render("en-US", { start: "Ctrl+Shift+J", stop: "Alt+F12" });
  assert.match(custom, /Global shortcuts/);
  assert.match(row(custom, "Start task"), /value="Ctrl\+Shift\+J"/);
  assert.match(row(custom, "Stop task"), /value="Alt\+F12"/);
  assert.match(row(custom, "Toggle live log overlay"), /value="Ctrl\+Alt\+O"/);
});

test("duplicate overlay shortcut shows a warning without blocking the render", () => {
  const duplicate = { start: "Ctrl+Alt+J", stop: "Ctrl+Alt+K", overlay_toggle: " ctrl+alt+j " };
  assert.equal(overlayHotkeyConflict(duplicate), true);
  assert.equal(overlayHotkeyConflict({ ...duplicate, overlay_toggle: "Ctrl+Alt+O" }), false);
  assert.equal(overlayHotkeyConflict({ ...duplicate, overlay_toggle: "" }), false);

  const rowMarkup = row(render("zh-CN", duplicate), "切换实时日志遮罩");
  assert.match(rowMarkup, /role="alert"/);
  assert.match(rowMarkup, /与启动或停止快捷键重复：仍可保存/);
  assert.match(rowMarkup, /value=" ctrl\+alt\+j "/);

  const english = row(render("en-US", duplicate), "Toggle live log overlay");
  assert.match(english, /saving is allowed, but the combination may not register/);
});

test("engine settings payload stays free of the shell-only hotkeys section", () => {
  const payload = engineSettingsPayload(settings());
  assert.equal("hotkeys" in payload, false);
  assert.equal(payload.overlay.mode, "sidebar");
});
