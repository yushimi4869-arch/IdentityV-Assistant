import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let SettingsPage, engineSettingsPayload;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const module = await server.ssrLoadModule("/src/App.tsx");
  SettingsPage = module.SettingsPage;
  engineSettingsPayload = module.engineSettingsPayload;
});
after(async () => { await server?.close(); });

function settings(borderless, alwaysOnTop = true) {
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
      executable_path: "", resolution: "1600x900", position: "top_right", borderless_layout: borderless,
      always_on_top: alwaysOnTop,
      process_names: ["dwrg.exe", "IdentityV.exe"], title_contains: ["第五人格", "Identity V"],
      class_names: [],
    },
    capture: { backend: "wgc", idle_fps: 3, active_fps: 10 },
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

const render = (language, borderless, alwaysOnTop) => renderToStaticMarkup(createElement(SettingsPage, {
  language, settings: settings(borderless, alwaysOnTop), setSettings: () => {}, support: null, onNotice: () => {},
}));

function switchRow(markup, label) {
  const labelAt = markup.indexOf(`>${label}<`);
  assert.notEqual(labelAt, -1, `missing setting label: ${label}`);
  const start = markup.lastIndexOf('<div class="setting-row">', labelAt);
  const end = markup.indexOf('<div class="setting-row">', start + 1);
  return markup.slice(start, end === -1 ? undefined : end);
}

test("borderless layout switch renders with its saved value and hint", () => {
  const off = switchRow(render("zh-CN", false), "无边框布局");
  assert.match(off, /role="switch"/);
  assert.match(off, /默认保留游戏原窗口样式/);
  assert.match(off, /role="switch"[^>]*aria-checked="false"/, "default keeps the native game window style");

  const on = switchRow(render("zh-CN", true), "无边框布局");
  assert.match(on, /role="switch"[^>]*aria-checked="true"/);
});

test("borderless layout text is translated in English", () => {
  const row = switchRow(render("en-US", false), "Borderless layout");
  assert.match(row, /role="switch"/);
  assert.match(row, /Keep the game&#x27;s original window style by default/);
});

test("engine settings payload carries borderless_layout through game_window", () => {
  const on = engineSettingsPayload(settings(true));
  const off = engineSettingsPayload(settings(false));
  assert.equal(on.game_window.borderless_layout, true);
  assert.equal(off.game_window.borderless_layout, false);
  assert.equal("journal_view" in on, false);
});

test("always-on-top switch renders with its saved value and warning", () => {
  const on = switchRow(render("zh-CN", false, true), "游戏窗口置顶");
  assert.match(on, /role="switch"[^>]*aria-checked="true"/);
  assert.match(on, /关闭后不再强制置顶/);

  const off = switchRow(render("zh-CN", false, false), "游戏窗口置顶");
  assert.match(off, /role="switch"/);
  assert.match(off, /role="switch"[^>]*aria-checked="false"/, "the opt-out stays unchecked");
});

test("always-on-top label and payload are translated and carried to the engine", () => {
  const row = switchRow(render("en-US", false, false), "Keep game window on top");
  assert.match(row, /no longer forced on top/);
  assert.equal(engineSettingsPayload(settings(false, true)).game_window.always_on_top, true);
  assert.equal(engineSettingsPayload(settings(false, false)).game_window.always_on_top, false);
});

test("overlay state line explains every runtime reason", () => {
  const page = (state) => renderToStaticMarkup(createElement(SettingsPage, {
    language: "zh-CN", settings: settings(false), setSettings: () => {}, support: null, onNotice: () => {},
    overlayState: state,
  }));
  assert.match(page({ visible: true, reason: "task_active", mode: "sidebar" }), /当前状态：侧边栏已显示/);
  assert.match(page({ visible: true, reason: "manual_on", mode: "sidebar" }), /侧边栏已显示（手动预览）/);
  assert.match(page({ visible: false, reason: "task_inactive", mode: "sidebar" }), /已隐藏：任务未运行/);
  assert.match(page({ visible: false, reason: "manual_off", mode: "sidebar" }), /已隐藏：手动关闭/);
  assert.match(page({ visible: false, reason: "mode_off", mode: "off" }), /已隐藏：模式 off/);
  assert.match(page(null), /状态未知/);
});

test("manual preview copy explains that no running task is required", () => {
  assert.match(render("zh-CN", false), /任务未运行时也可手动预览/);
  assert.match(render("en-US", false), /Manual preview works even while no task is running/);
});
