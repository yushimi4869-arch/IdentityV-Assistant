import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let ChildSessionPage, DEFAULT_CHILD_SESSION_SETTINGS;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const mod = await server.ssrLoadModule("/src/ChildSessionPage.tsx");
  ChildSessionPage = mod.default;
  DEFAULT_CHILD_SESSION_SETTINGS = mod.DEFAULT_CHILD_SESSION_SETTINGS;
});
after(async () => { await server?.close(); });

function makeSettings(resolution = "1920x1080") {
  return {
    child_session: { ...DEFAULT_CHILD_SESSION_SETTINGS },
    app: { language: "zh-CN" },
    game_window: { resolution },
  };
}

test("child session defaults disable auto launch/journal and start muted", () => {
  assert.deepEqual(DEFAULT_CHILD_SESSION_SETTINGS, {
    auto_launch_game: false,
    auto_start_journal: false,
    auto_start_mode: "off",
    start_muted: true,
    default_input_locked: true,
  });
});

test("primary desktop clone page renders Chinese and English controls", () => {
  const zh = renderToStaticMarkup(createElement(ChildSessionPage, {
    language: "zh-CN",
    settings: makeSettings("1920x1080"),
    onSettingsChange: () => {},
    runtimeSession: { in_child_session: false, session_id: 1, auto_launch_game: false, auto_start_journal: false },
    onNotice: () => {},
    onLog: () => {},
  }));
  assert.match(zh, /IVA 专用远程桌面分身/);
  assert.match(zh, /启动桌面分身/);
  assert.match(zh, /游戏就绪后选择自动开始的任务/);
  assert.match(zh, /仅开始加页手记/);
  assert.match(zh, /自动按顺序开启任务队列/);
  assert.match(zh, /分身启动时默认禁用键鼠/);
  assert.doesNotMatch(zh, /请先在「设置 → 游戏窗口」中调整/);

  const en = renderToStaticMarkup(createElement(ChildSessionPage, {
    language: "en-US",
    settings: makeSettings("1600x900"),
    onSettingsChange: () => {},
    runtimeSession: { in_child_session: false, session_id: 1, auto_launch_game: false, auto_start_journal: false },
    onNotice: () => {},
    onLog: () => {},
  }));
  assert.match(en, /IVA Desktop Clone/);
  assert.match(en, /Settings → Game window/);
});

test("nested child session displays isolation banner instead of clone controls", () => {
  const html = renderToStaticMarkup(createElement(ChildSessionPage, {
    language: "zh-CN",
    settings: makeSettings("1920x1080"),
    onSettingsChange: () => {},
    runtimeSession: { in_child_session: true, session_id: 4, auto_launch_game: true, auto_start_journal: true },
    onNotice: () => {},
    onLog: () => {},
  }));
  assert.match(html, /当前正在桌面分身中运行/);
  assert.match(html, /分身会话 #4/);
  assert.match(html, /子会话不能嵌套/);
});
