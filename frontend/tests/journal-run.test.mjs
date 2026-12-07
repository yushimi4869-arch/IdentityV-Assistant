import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let JournalRun, journalRunMetrics, journalRunCommand, journalRunEnabled;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const module = await server.ssrLoadModule("/src/JournalRun.tsx");
  JournalRun = module.default;
  journalRunMetrics = module.journalRunMetrics;
  journalRunCommand = module.journalRunCommand;
  journalRunEnabled = module.journalRunEnabled;
});
after(async () => { await server?.close(); });

const render = (props) => renderToStaticMarkup(createElement(JournalRun, props));

test("missing metric keys keep the empty state instead of inventing progress", () => {
  assert.deepEqual(journalRunMetrics(null), {
    bagValue: null, purpleConfirmed: 0, purpleMax: 2, museDone: null, evacRemainSec: null,
  });
  const markup = render({ language: "zh-CN", event: null, status: "idle", onCommand: () => {} });
  assert.equal((markup.match(/—/g) || []).length, 4);
  assert.match(markup, /0\/2/);
  assert.match(markup, /加页手记 · 跑局状态/);
  assert.match(markup, /data-command="start_task"/);
});

test("task_progress payload renders stage, bag value, purple chests, muse and countdown", () => {
  const event = {
    task_id: "journal", stage: "evacuating", bag_value: 1234, purple_confirmed: 1,
    purple_max: 2, muse_done: true, evac_remain_sec: 95, completed_cycles: 1,
    loop: 1, difficulty: "S0", sec_budget: 540, fsm_state: "Evacuate",
  };
  const markup = render({ language: "zh-CN", event, status: "running", onCommand: () => {} });
  assert.match(markup, /撤离/);
  assert.match(markup, /1,234/);
  assert.match(markup, /1\/2/);
  assert.match(markup, /已完成/);
  assert.match(markup, /1:35/);
});

test("buttons reuse the existing task commands and follow the task status", () => {
  assert.deepEqual(journalRunCommand("start"), { type: "start_task", task: "journal" });
  assert.deepEqual(journalRunCommand("pause"), { type: "pause_task" });
  assert.deepEqual(journalRunCommand("resume"), { type: "resume_task" });
  assert.deepEqual(journalRunCommand("stop"), { type: "stop_task" });
  assert.deepEqual(journalRunEnabled("idle"), { start: true, pause: false, resume: false, stop: false });
  assert.deepEqual(journalRunEnabled("running"), { start: false, pause: true, resume: false, stop: true });
  assert.deepEqual(journalRunEnabled("paused"), { start: false, pause: false, resume: true, stop: true });
  const markup = render({ language: "en-US", event: null, status: "paused", onCommand: () => {} });
  for (const command of ["start_task", "pause_task", "resume_task", "stop_task"])
    assert.match(markup, new RegExp(`data-command="${command}"`));
  assert.match(markup, /<button type="button" data-command="resume_task">Resume<\/button>/);
});

test("zero-valued metrics render real values instead of the empty state", () => {
  const event = {
    task_id: "journal", stage: "playing", bag_value: 0, purple_confirmed: 0,
    purple_max: 2, muse_done: false, evac_remain_sec: 0,
  };
  assert.deepEqual(journalRunMetrics(event), {
    bagValue: 0, purpleConfirmed: 0, purpleMax: 2, museDone: false, evacRemainSec: 0,
  });
  const markup = render({ language: "zh-CN", event, status: "running", onCommand: () => {} });
  assert.match(markup, /<strong>0<\/strong>/);
  assert.match(markup, /0\/2/);
  assert.match(markup, /未完成/);
  assert.match(markup, /0 秒/);
  assert.equal((markup.match(/—/g) || []).length, 0);
});

test("partial metrics keep the empty state only for the keys the payload omits", () => {
  const event = { task_id: "journal", stage: "playing", bag_value: 88, purple_max: 3 };
  assert.deepEqual(journalRunMetrics(event), {
    bagValue: 88, purpleConfirmed: 0, purpleMax: 3, museDone: null, evacRemainSec: null,
  });
  const markup = render({ language: "en-US", event, status: "running", onCommand: () => {} });
  assert.match(markup, /<strong>88<\/strong>/);
  assert.match(markup, /0\/3/);
  assert.equal((markup.match(/—/g) || []).length, 2);
});

test("Chinese and English labels are both complete", () => {
  const zh = render({ language: "zh-CN", event: null, status: "idle", onCommand: () => {} });
  const en = render({ language: "en-US", event: null, status: "running", onCommand: () => {} });
  assert.match(zh, /背包价值/);
  assert.match(zh, /紫箱/);
  assert.match(zh, /缪斯/);
  assert.match(zh, /撤离倒计时/);
  assert.match(en, /Bag value/);
  assert.match(en, /Purple chests/);
  assert.match(en, /Muse/);
  assert.match(en, /Evac countdown/);
  assert.match(en, /Round 0 \/ 1/);
  assert.ok(!en.includes("背包价值"));
});
