import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import test from "node:test";

// Run with the Vite dev server and agent-browser installed. Only the native
// desktop interface is replaced; navigation uses the real rendered app.
const binary = process.env.AGENT_BROWSER_BIN || "agent-browser";
let session;
let sequence = 0;
const origin = process.env.LAUNCHER_TEST_ORIGIN || "http://127.0.0.1:1420";
function browser(...args) {
  if (args[0] === "open") session = `idv-launcher-test-${process.pid}-${++sequence}`;
  const result = spawnSync(binary, ["--session", session, ...args], { encoding: "utf8", timeout: 30000 });
  assert.equal(result.status, 0, result.error?.message || result.stderr || result.stdout);
  return result.stdout.trim();
}

test("journal import completion uses a dismissible top notice", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "加页手记", "--exact");
    browser("wait", "--text", "导入地图包");
    browser("eval", "window.__launcherTest.importSources = ['fixture.zip']");
    browser("find", "role", "button", "click", "--name", "导入地图包", "--exact");
    browser("wait", "--fn", "(() => { const notice = document.querySelector('.notice'); if (!notice?.textContent.includes('已导入 1 个地图包')) return false; notice.dispatchEvent(new MouseEvent('mouseover', {bubbles:true, relatedTarget:document.body})); return true; })()");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.notice')?.textContent.includes('已导入 1 个地图包') ?? false")), true);
    browser("find", "role", "button", "click", "--name", "关闭提示", "--exact");
    browser("eval", "(() => {const notice = document.querySelector('.notice'); notice?.dispatchEvent(new MouseEvent('mouseout', {bubbles:true, relatedTarget:document.body})); notice?.dispatchEvent(new MouseEvent('mouseover', {bubbles:true, relatedTarget:document.body})); notice?.querySelector('button')?.focus();})()");
    browser("wait", "--fn", "!document.querySelector('.notice')");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.notice'))")), false);
  } finally { browser("close"); }
});

test("journal import reports partial and total failures, retains details, and ignores cancellation", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "加页手记", "--exact");
    browser("wait", "--text", "导入地图包");
    browser("eval", "window.__launcherTest.importSources = ['good.zip', 'bad.zip']; window.__launcherTest.importErrors = {'bad.zip':'地图包格式无效'}");
    browser("find", "role", "button", "click", "--name", "导入地图包", "--exact");
    browser("wait", "--text", "已导入 1 个地图包，失败 1 个。");
    const result = JSON.parse(JSON.parse(browser("eval", `(async () => {
      await new Promise(resolve => setTimeout(resolve, 1200));
      const notice = document.querySelector('.notice');
      return JSON.stringify({role:notice?.getAttribute('role'), details:notice?.textContent.includes('bad.zip: 地图包格式无效'), visible:notice && getComputedStyle(notice).opacity === '1', fits:notice && notice.scrollWidth <= notice.clientWidth});
    })()`)));
    assert.deepEqual(result, {role:"alert", details:true, visible:true, fits:true});
    browser("find", "role", "button", "click", "--name", "关闭提示", "--exact");
    browser("wait", "--fn", "!document.querySelector('.notice')");
    browser("eval", "window.__launcherTest.importSources = null; window.__launcherTest.calls = []");
    browser("find", "role", "button", "click", "--name", "导入地图包", "--exact");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'journal_import_pack') || Boolean(document.querySelector('.notice'))")), false);
    browser("eval", "window.__launcherTest.importSources = ['bad.zip']");
    browser("find", "role", "button", "click", "--name", "导入地图包", "--exact");
    browser("wait", "--text", "已导入 0 个地图包，失败 1 个。");
    browser("find", "role", "button", "click", "--name", "运行日志", "--exact");
    browser("wait", "--fn", "document.querySelector('.log-table')?.textContent.includes('bad.zip: 地图包格式无效')");
  } finally { browser("close"); }
});

test("journal import completion remains visible after leaving and scrolling the page", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "加页手记", "--exact");
    browser("wait", "--text", "导入地图包");
    browser("eval", "window.__launcherTest.importSources = ['fixture.zip']; window.__launcherTest.deferImport = true");
    browser("find", "role", "button", "click", "--name", "导入地图包", "--exact");
    browser("wait", "--fn", "Boolean(window.__launcherTest.finishImport)");
    browser("find", "role", "button", "click", "--name", "设置", "--exact");
    browser("wait", "--fn", "!document.querySelector('.journal')");
    const visible = JSON.parse(JSON.parse(browser("eval", `(async () => {
      const workspace = document.querySelector('.workspace');
      workspace.scrollTop = workspace.scrollHeight;
      window.__launcherTest.finishImport();
      await new Promise(resolve => setTimeout(resolve, 150));
      const notice = document.querySelector('.notice');
      return JSON.stringify(!!notice?.textContent.includes('已导入 1 个地图包') && workspace.scrollTop > 0 && notice.getBoundingClientRect().top >= workspace.getBoundingClientRect().top);
    })()`)));
    assert.equal(visible, true);
  } finally { browser("close"); }
});

test("identical notices restart their lifetime and keyboard focus retains them", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("wait", "--text", "游戏启动");
    const result = JSON.parse(JSON.parse(browser("eval", `(async () => {
      const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
      const notify = () => window.__launcherTest.emitLog({type:'error', code:'WINDOW_NOT_FOUND', message:'重复操作结果', recoverable:true});
      await notify(); await delay(800); await notify(); await delay(450);
      const repeated = document.querySelector('.notice')?.classList.contains('notice-leave') === false;
      document.querySelector('.notice button')?.focus(); await delay(1600);
      const focused = document.querySelector('.notice')?.classList.contains('notice-leave') === false;
      document.activeElement.blur(); await delay(2700);
      return JSON.stringify({repeated, focused, removed:!document.querySelector('.notice')});
    })()`)));
    assert.deepEqual(result, {repeated:true, focused:true, removed:true});
  } finally { browser("close"); }
});

test("journal remembers map options silently but resets the temporary floor on reentry", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "加页手记", "--exact");
    browser("wait", "--fn", "Boolean(document.querySelector('#journal-filter-body'))");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('#journal-filter-body').hidden")), false);
    browser("find", "role", "button", "click", "--name", "三开", "--exact");
    browser("wait", "--fn", "window.__launcherTest.calls.some(c => c.command === 'save_settings' && c.args.settings.journal_view?.door === 'triple')");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.settings-saved-toast'))")), false);
    browser("eval", "window.__launcherTest.calls = []");
    browser("find", "role", "button", "click", "--name", "二楼", "--exact");
    browser("wait", "500");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'save_settings')")), false);
    browser("find", "role", "button", "click", "--name", "收起地图筛选", "--exact");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('#journal-filter-body').hidden")), true);
    browser("find", "role", "button", "click", "--name", "任务", "--exact");
    browser("wait", "--fn", "!document.querySelector('.journal')");
    browser("find", "role", "button", "click", "--name", "加页手记", "--exact");
    browser("wait", "--text", "地图筛选");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('#journal-filter-body').hidden")), false);
    assert.equal(JSON.parse(browser("eval", "Array.from(document.querySelectorAll('.journal-options button')).find(b => b.textContent === '一楼').getAttribute('aria-pressed')")), "true");
    assert.equal(JSON.parse(browser("eval", "Array.from(document.querySelectorAll('.journal-options button')).find(b => b.textContent === '三开').getAttribute('aria-pressed')")), "true");
  } finally { browser("close"); }
});

test("developer mode reveals retained component details without losing normal launch results", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "运行日志", "--exact");
    browser("wait", "--fn", "Boolean(document.querySelector('.logs-panel'))");
    browser("eval", "(async () => { await window.__launcherTest.emitLog({source:'idv-login',message:'证书已存在且有效，跳过生成。'}); await window.__launcherTest.emitLog({source:'launcher',message:'登录代理检查通过，已启动游戏'}); })()");
    browser("wait", "--text", "登录代理检查通过，已启动游戏");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.log-table').textContent.includes('证书已存在')")), false);
    browser("find", "role", "button", "click", "--name", "设置", "--exact");
    browser("wait", "--fn", "Array.from(document.querySelectorAll('.setting-row')).some(row => row.textContent.includes('开发者模式'))");
    browser("eval", "Array.from(document.querySelectorAll('.setting-row')).find(row => row.textContent.includes('开发者模式')).querySelector('input').click()");
    browser("find", "role", "button", "click", "--name", "运行日志", "--exact");
    browser("wait", "--text", "证书已存在且有效，跳过生成。");
    browser("wait", "--text", "登录代理检查通过，已启动游戏");
  } finally { browser("close"); }
});

test("normal logs show startup and a concise game launch sequence", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "运行日志", "--exact");
    browser("wait", "--fn", "Boolean(document.querySelector('.log-table'))");
    assert.equal(JSON.parse(browser("eval", "document.querySelectorAll('.log-row').length")), 2);
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "取消启动");
    browser("eval", "window.__launcherTest.emitLog({source:'launcher',message:'登录代理检查通过，已启动游戏'}); window.__launcherTest.finishLaunch()");
    browser("find", "role", "button", "click", "--name", "运行日志", "--exact");
    browser("wait", "--text", "登录代理检查通过，已启动游戏");
    assert.equal(JSON.parse(browser("eval", "document.querySelectorAll('.log-row').length")), 5);
  } finally { browser("close"); }
});

test("notices hold for two seconds, collapse during the half-second fade, and can be rescued", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("wait", "--text", "游戏启动");
    const result = JSON.parse(JSON.parse(browser("eval", `(async () => {
      const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
      await window.__launcherTest.emitLog({type:'error', code:'WINDOW_NOT_FOUND', message:'停止请求已发送', recoverable:true});
      await delay(100);
      const fullTop = document.querySelector('.page-content').getBoundingClientRect().top;
      const fullHeight = document.querySelector('.notice-slot')?.getBoundingClientRect().height;
      await delay(1700);
      const stayed = !!document.querySelector('.notice') && getComputedStyle(document.querySelector('.notice')).opacity === '1';
      await delay(400);
      const notice = document.querySelector('.notice');
      const fading = !!notice && Number(getComputedStyle(notice).opacity) < 1;
      const height = document.querySelector('.notice-slot')?.getBoundingClientRect().height;
      const collapsedPartway = height > 0 && height < fullHeight && document.querySelector('.page-content').getBoundingClientRect().top < fullTop;
      const duration = notice && getComputedStyle(notice).transitionDuration;
      notice?.dispatchEvent(new MouseEvent('mouseover', {bubbles:true, relatedTarget:document.body}));
      await delay(900);
      const held = !!document.querySelector('.notice') && Number(getComputedStyle(notice).opacity) === 1;
      notice?.dispatchEvent(new MouseEvent('mouseout', {bubbles:true, relatedTarget:document.body}));
      await delay(2480);
      const nearEnd = document.querySelector('.page-content').getBoundingClientRect().top;
      await delay(160);
      const noFinalJump = Math.abs(document.querySelector('.page-content').getBoundingClientRect().top - nearEnd) < 2;
      return JSON.stringify({stayed, fading, collapsedPartway, duration, held, noFinalJump, removed:!document.querySelector('.notice')});
    })()`)));
    assert.deepEqual(result, {stayed:true, fading:true, collapsedPartway:true, duration:"0.5s", held:true, noFinalJump:true, removed:true});
  } finally { browser("close"); }
});

test("component updates check at game launch only and share the dialog source choice", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("wait", "--text", "游戏启动");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'check_login_updates')")), false);
    browser("eval", "window.__launcherTest.hasComponentUpdate = true");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'check_login_updates')")), false);
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "测试完整组件更新");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'launch_game')")), false);
    assert.equal(JSON.parse(browser("eval", "document.querySelector('dialog[open]').classList.contains('update-dialog')")), true);
    assert.deepEqual(JSON.parse(browser("eval", "[...document.querySelector('#component-update-source').options].map(o=>o.value)")), ["direct", "proxy", "ghfast", "ghproxy_net"]);
    assert.equal(JSON.parse(browser("eval", "document.querySelector('#component-update-source').selectedOptions[0].textContent")), "GitHub 直连（默认）");
    browser("select", "#component-update-source", "ghfast");
    browser("find", "role", "button", "click", "--name", "更新组件", "--exact");
    browser("wait", "--fn", "window.__launcherTest.calls.some(c => c.command === 'install_login_update' && c.args.source === 'ghfast')");
    browser("wait", "--text", "组件已是最新版本");
    browser("find", "role", "button", "click", "--name", "继续启动游戏", "--exact");
    browser("wait", "--text", "取消启动");
    browser("eval", "window.__launcherTest.finishLaunch()");
    browser("wait", "--text", "登录代理已就绪");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "检查组件更新", "--exact");
    browser("wait", "--text", "组件已是最新版本");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.launcher-setup input[type=checkbox]'))")), false);
    browser("find", "role", "button", "click", "--name", "关闭启动设置", "--exact");
    browser("eval", "window.__launcherTest.calls = []; window.__launcherTest.hasComponentUpdate = true");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "测试完整组件更新");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'check_login_updates')")), true);
  } finally { browser("close"); }
});

test("component update progress shows actual transfer and distinct apply/recovery phases", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.hasComponentUpdate = true; window.__launcherTest.deferComponentUpdate = true");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "测试完整组件更新");
    browser("find", "role", "button", "click", "--name", "更新组件", "--exact");
    browser("wait", "--fn", "Boolean(window.__launcherTest.finishComponentUpdate)");
    browser("eval", "window.__launcherTest.emitComponentProgress({phase:'downloading',file:'fixture',cancellable:true,downloaded:0,total:4096})");
    browser("wait", "--text", "正在下载组件：fixture");
    browser("eval", "new Promise(resolve => setTimeout(resolve, 600)).then(() => window.__launcherTest.emitComponentProgress({phase:'downloading',file:'fixture',cancellable:true,downloaded:2048,total:4096}))");
    browser("wait", "--text", "2.0 KB / 4.0 KB");
    browser("wait", "--fn", "document.querySelector('.update-transfer')?.textContent.includes('/s') && !document.querySelector('.update-transfer')?.textContent.startsWith('0 B/s')");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.update-download progress').value")), 50);
    browser("eval", "window.__launcherTest.emitComponentProgress({phase:'downloading',file:'second',cancellable:true,downloaded:100,total:null})");
    browser("wait", "--text", "100 B");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.update-download progress').hasAttribute('value')")), false);
    browser("eval", "window.__launcherTest.emitComponentProgress({phase:'applying',file:'second',cancellable:false,downloaded:100,total:null})");
    browser("wait", "--text", "正在配置组件");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.update-transfer'))")), false);
    assert.equal(JSON.parse(browser("eval", "Array.from(document.querySelectorAll('.update-dialog button')).some(button => button.textContent === '取消下载')")), false);
    browser("eval", "window.__launcherTest.emitComponentProgress({phase:'restoring',file:'',cancellable:false,downloaded:0,total:null})");
    browser("wait", "--text", "正在恢复登录代理");
    browser("eval", "window.__launcherTest.finishComponentUpdate()");
    browser("wait", "--text", "组件已是最新版本");
  } finally { browser("close"); }
});

test("settings restore previews changes and avoids stale autosave; diagnostics require separate image consent", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "设置", "--exact");
    browser("wait", "--text", "识别与诊断");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.support-panel').closest('section.panel').querySelector('h2').textContent")), "识别与诊断");
    browser("find", "role", "button", "click", "--name", "导入设置并预览", "--exact");
    browser("wait", "--text", "应用导入的设置");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.support-dialog')?.matches(':modal')")), true);
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.support-table tbody th').textContent")), "界面主题");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'restore_settings')")), false);
    browser("find", "role", "button", "click", "--name", "确认应用", "--exact");
    browser("wait", "--text", "设置已应用，原配置备份已保留。");
    browser("eval", "new Promise(resolve => setTimeout(resolve, 700))");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.savedSettings.app.theme")), "dark");
    browser("find", "role", "button", "click", "--name", "导出诊断包", "--exact");
    browser("find", "role", "button", "click", "--name", "预览", "--exact");
    browser("wait", "--text", "session.redacted.jsonl");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.filter(c=>c.command==='preview_diagnostics').at(-1).args.includeImages")), false);
    browser("press", "Escape");
    browser("wait", "--fn", "!document.querySelector('.support-dialog')");
    browser("find", "role", "checkbox", "check", "--name", "诊断包包含截图", "--exact");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.support-dialog'))")), false);
    browser("find", "role", "button", "click", "--name", "导出诊断包", "--exact");
    browser("find", "role", "button", "click", "--name", "预览", "--exact");
    browser("wait", "--text", "images/failure-fixture.png");
    browser("find", "role", "button", "click", "--name", "保存 ZIP", "--exact");
    browser("wait", "--text", "诊断包已保存，未上传。");
    browser("eval", "window.__launcherTest.emitLog({type:'task_started',task_id:'login_lobby'})");
    browser("wait", "--fn", "[...document.querySelectorAll('button')].find(b=>b.textContent==='导入设置并预览')?.disabled");
  } finally { browser("close"); }
});

test("ignored component updates stay manually available and a new commit prompts again", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.hasComponentUpdate = true");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "启动游戏");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "发现组件更新");
    browser("find", "role", "checkbox", "check", "--name", "不再提醒本批组件更新", "--exact");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('dialog[open]')");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--fn", "Boolean(window.__launcherTest.finishLaunch)");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('dialog[open]'))")), false);
    browser("eval", "window.__launcherTest.finishLaunch()");
    browser("wait", "--text", "登录代理已就绪");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("wait", "--text", "检查组件更新");
    browser("find", "role", "button", "click", "--name", "检查组件更新", "--exact");
    browser("wait", "--text", "发现组件更新");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.update-skip input').checked")), true);
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('dialog[open]')");
    browser("eval", "window.__launcherTest.componentVersion = 'v6.3.3-stable'");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "发现组件更新");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.update-skip input').checked")), false);
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.filter(c => c.command === 'launch_game').length")), 1);
  } finally { browser("close"); }
});

test("support previews explain no differences and report failed exports at the top", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "设置", "--exact");
    browser("wait", "--text", "识别与诊断");
    browser("eval", "window.__launcherTest.restoreChanges = []");
    browser("find", "role", "button", "click", "--name", "导入设置并预览", "--exact");
    browser("wait", "--text", "导入的设置与当前一致，无需应用。");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.support-dialog').textContent.includes('确认应用')")), false);
    browser("press", "Escape");
    browser("wait", "--fn", "document.activeElement?.textContent === '导入设置并预览'");
    browser("eval", "window.__launcherTest.restoreChanges = [{field:'settings.game_window.title_contains', before:['light'], after:['dark']}]");
    browser("find", "role", "button", "click", "--name", "导入设置并预览", "--exact");
    browser("wait", "--text", "应用导入的设置");
    assert.deepEqual(JSON.parse(browser("eval", "[...document.querySelectorAll('.support-table td')].map(e => e.textContent)")), ["light", "dark"]);
    browser("press", "Escape");
    browser("wait", "--fn", "!document.querySelector('.support-dialog')");
    browser("eval", "window.__launcherTest.exportSupportFailure = true; new MutationObserver((_, observer) => {const notice = document.querySelector('.notice'); if (notice) {notice.querySelector('summary')?.focus(); observer.disconnect();}}).observe(document.body, {childList:true, subtree:true})");
    browser("find", "role", "button", "click", "--name", "导出设置", "--exact");
    browser("wait", "--text", "操作未完成，请查看详情后重试。");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.notice').getAttribute('role')")), "alert");
    browser("find", "text", "查看详情", "click", "--exact");
    browser("wait", "--text", "无法写入所选位置");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.notice details').open")), true);
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.support-panel > p'))")), false);
  } finally { browser("close"); }
});

test("failed preflight unlocks task controls and exposes diagnostic/recheck actions", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("wait", "--text", "暂无任务记录");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.sidebar .task-progress, .sidebar .progress-card'))")), false);
    browser("eval", "window.__launcherTest.failPreflight = true");
    browser("find", "role", "button", "click", "--name", "任务", "--exact");
    browser("wait", "--text", "启动已启用任务");
    browser("find", "role", "button", "click", "--name", "启动已启用任务", "--exact");
    browser("wait", "--text", "无法获取游戏画面，请检查捕捉设置。");
    browser("wait", "--fn", "document.querySelector('.preflight-dialog')?.matches(':modal')");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.preflight-dialog').parentElement === document.body")), true);
    browser("wait", "--fn", "![...document.querySelectorAll('button')].find(b=>b.textContent==='启动已启用任务')?.disabled");
    browser("find", "role", "button", "click", "--name", "重新检查", "--exact");
    browser("wait", "--text", "检查通过，可以启动任务。");
    browser("press", "Escape");
    browser("wait", "--fn", "!document.querySelector('.preflight-dialog')");
    browser("eval", "window.__launcherTest.emitLog({type:'task_preflight',ok:false,code:'window_missing',for_start:true,warnings:[]})");
    browser("wait", "--text", "未找到游戏窗口，请先启动游戏。");
    browser("find", "role", "button", "click", "--name", "捕捉诊断", "--exact");
    browser("wait", "--fn", "!document.querySelector('.preflight-dialog') && document.querySelector('.topbar h1')?.textContent === '捕捉诊断'");
    browser("eval", "window.__launcherTest.emitLog({type:'task_preflight',ok:true,code:'ready',for_start:false,warnings:['window_size']})");
    browser("wait", "--text", "窗口尺寸或前台状态与期望不同");
    browser("find", "role", "button", "click", "--name", "关闭", "--exact");
    browser("wait", "--fn", "!document.querySelector('.preflight-dialog')");
    browser("eval", "window.__launcherTest.emitLog({type:'task_preflight',ok:true,code:'ready',for_start:true,warnings:['window_size']}).then(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.preflight-dialog'))")), false);
    browser("find", "role", "button", "click", "--name", "概览", "--exact");
    browser("wait", "--text", "暂无任务记录");
    browser("eval", "window.__launcherTest.emitLog({type:'task_started',task_id:'login_lobby'}).then(() => window.__launcherTest.emitLog({type:'heartbeat',engine_status:'running',task_status:'running',task_feedback:{task_id:'login_lobby',stage:'matching',task_elapsed_seconds:12,stage_elapsed_seconds:4,next_action:'wait_for_screen'}}))");
    browser("wait", "--text", "有效用时: 12s");
    browser("wait", "--text", "等待目标画面并确认");
    assert.match(browser("eval", "document.querySelector('.task-progress').textContent"), /有效用时: 12s/);
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.sidebar').textContent.includes('有效用时')")), false);
  } finally { browser("close"); }
});

test("title bar minimize explicitly requests the taskbar", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "最小化", "--exact");
    browser("wait", "--fn", "window.__launcherTest.calls.some(c => c.command === 'minimize_to_taskbar')");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c => c.command === 'plugin:window|minimize')")), false);
  } finally { browser("close"); }
});

test("launcher fits the window with a long error banner and open launch settings", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("set", "viewport", "1000", "680");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("eval", "window.__launcherTest.saveFailure = true");
    browser("eval", "new MutationObserver((_, observer) => { const notice = document.querySelector('.notice'); if (notice) { notice.dispatchEvent(new MouseEvent('mouseover', {bubbles:true, relatedTarget:document.body})); observer.disconnect(); } }).observe(document.body, {childList:true, subtree:true})");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "选择游戏程序", "--exact");
    browser("wait", "--fn", "!!document.querySelector('.notice details')");
    browser("find", "text", "查看详情", "click", "--exact");
    browser("wait", "--text", "Hotkey already registered");
    const layout = JSON.parse(JSON.parse(browser("eval", "JSON.stringify((() => {const w=document.querySelector('.workspace'), p=document.querySelector('.launcher-setup').getBoundingClientRect(), r=w.getBoundingClientRect(), b=document.querySelector('.launcher-start').getBoundingClientRect(); return {overflow:w.scrollHeight-w.clientHeight, top:p.top-r.top, bottom:r.bottom-p.bottom, button:r.bottom-b.bottom};})())")));
    assert.ok(layout.overflow <= 1 && layout.top >= 0 && layout.bottom >= 0 && layout.button >= 0, JSON.stringify(layout));
    assert.match(browser("eval", "getComputedStyle(document.querySelector('.workspace-launcher')).backgroundImage"), /background\.jpg/);
    const panel = JSON.parse(JSON.parse(browser("eval", "JSON.stringify((() => { const p=document.querySelector('.launcher-setup'); return {overflow:p.scrollHeight-p.clientHeight, bottom:p.getBoundingClientRect().bottom, button:document.querySelector('.launcher-start').getBoundingClientRect().top}; })())")));
    assert.ok(panel.overflow <= 1 && panel.bottom < panel.button, JSON.stringify(panel));
  } finally { browser("close"); }
});

test("game launch is placed between tasks and journal", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("wait", "--text", "加页手记");
    const output = browser("eval", "JSON.stringify(Array.from(document.querySelectorAll('.sidebar nav button'), node => node.textContent.trim()))");
    const labels = JSON.parse(JSON.parse(output));
    const tasks = labels.indexOf("任务");
    assert.ok(tasks >= 0);
    assert.deepEqual(labels.slice(tasks, tasks + 3), ["任务", "游戏启动", "加页手记"]);
  } finally {
    browser("close");
  }
});

test("proxy pill uses existing status styling and replaces a stale error during startup", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "Object.assign(window.__launcherTest.launcherStatus, {phase:'error', proxy_phase:'error', message:'旧的代理错误'})");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "旧的代理错误");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "取消启动");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.launcher-game-error'))")), false);
    for (const [phase, label] of [['initializing','代理初始化中'],['updating','检查组件更新'],['restarting','代理重启中'],['checking','正在检查代理'],['ready','登录代理已就绪'],['stopping','代理停止中']]) {
      browser("eval", `Object.assign(window.__launcherTest.launcherStatus, {proxy_phase:'${phase}', message:null})`);
      browser("wait", "--text", label);
      assert.equal(JSON.parse(browser("eval", "document.querySelector('.launcher-proxy-status').classList.contains('engine-status')")), true);
    }
    const rect = JSON.parse(JSON.parse(browser("eval", "JSON.stringify((() => {const p=document.querySelector('.launcher-proxy-status').getBoundingClientRect(), r=document.querySelector('.game-launcher').getBoundingClientRect();return {top:p.top-r.top,right:r.right-p.right};})())")));
    assert.ok(rect.top >= 0 && rect.top < 50 && rect.right >= 0 && rect.right < 50);
    browser("eval", "Object.assign(window.__launcherTest.launcherStatus, {proxy_phase:'checking', message:null})");
    browser("wait", "--text", "正在检查代理");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    const pill = JSON.parse(JSON.parse(browser("eval", "JSON.stringify((() => {const p=document.querySelector('.launcher-proxy-status'), r=p.getBoundingClientRect(), s=document.querySelector('.launcher-setup').getBoundingClientRect();return {gap:s.top-r.bottom, visible:!!document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('.launcher-proxy-status'), pulse:getComputedStyle(p.querySelector('.dot')).animationName, change:getComputedStyle(p.querySelector('.launcher-proxy-label')).animationName};})())")));
    assert.ok(pill.visible && pill.gap >= 8, JSON.stringify(pill));
    assert.equal(pill.pulse, "status-breathe");
    assert.equal(pill.change, "launcher-status-change");
  } finally { browser("close"); }
});

test("long news stays within half the launcher and controls share hover movement", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("set", "viewport", "1000", "680");
    browser("eval", "window.__launcherTest.newsFailure = false; window.__launcherTest.newsTitle = '第五人格超长活动公告'.repeat(25)");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    const layout = JSON.parse(JSON.parse(browser("eval", "JSON.stringify((() => { const panel=document.querySelector('.launcher-news'); const row=panel.querySelector('li'); const button=row.querySelector('button'); return { panel:panel.getBoundingClientRect().width, page:document.querySelector('.game-launcher').getBoundingClientRect().width, right:panel.getBoundingClientRect().right, rowRight:row.getBoundingClientRect().right, clipped:button.scrollWidth>button.clientWidth, height:document.querySelector('.launcher-start').getBoundingClientRect().height }; })())")));
    assert.ok(layout.panel <= layout.page / 2, JSON.stringify(layout));
    assert.ok(layout.rowRight <= layout.right, JSON.stringify(layout));
    assert.equal(layout.clipped, true);
    assert.ok(layout.height <= 48);
    browser("hover", ".launcher-start");
    browser("wait", "--fn", "document.getAnimations().every(a => a.playState !== 'running')");
    const tops = () => JSON.parse(JSON.parse(browser("eval", "JSON.stringify(Array.from(document.querySelectorAll('.launcher-launch-controls > button'), b => b.getBoundingClientRect().top))")));
    assert.ok(Math.abs(tops()[0] - tops()[1]) < 0.5);
    browser("mouse", "down", "left");
    browser("wait", "--fn", "document.getAnimations().every(a => a.playState !== 'running')");
    assert.ok(tops()[0] > tops()[1]);
    browser("mouse", "up", "left");
    browser("eval", "document.querySelector('.launcher-start').focus()");
    assert.equal(JSON.parse(browser("eval", "getComputedStyle(document.querySelector('.launcher-start')).outlineWidth")), "0px");
  } finally { browser("close"); }
});

test("launcher displays the located game and persists a manually selected executable", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    assert.match(browser("eval", "document.querySelector('.launcher-actions').textContent"), /C:.*dwrg\.exe/);
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "选择游戏程序", "--exact");
    browser("wait", "--text", "D:\\Games\\IdentityV\\dwrg.exe");
    browser("wait", "--fn", "window.__launcherTest.calls.some(call => call.command === 'save_settings' && call.args.settings.game_window.executable_path === 'D:\\\\Games\\\\IdentityV\\\\dwrg.exe')");
    browser("eval", "window.__launcherTest.selectedGamePath = 'D:\\\\Games\\\\Fever.exe'");
    browser("find", "role", "button", "click", "--name", "选择游戏程序", "--exact");
    browser("wait", "--text", "不能选择发烧平台");
    browser("eval", "window.__launcherTest.selectedGamePath = 'D:\\\\Games\\\\IdentityV\\\\dwrg.exe'");
    browser("find", "role", "button", "click", "--name", "选择游戏程序", "--exact");
    assert.equal(JSON.parse(browser("eval", "Boolean(document.querySelector('.launcher-game-error'))")), false);
    browser("eval", "window.__launcherTest.locationFailure = true");
    browser("find", "role", "button", "click", "--name", "任务", "--exact");
    browser("wait", "--fn", "!document.querySelector('.game-launcher')");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "未找到第五人格");
    browser("eval", "window.__launcherTest.locationFailure = false");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "选择游戏程序", "--exact");
    assert.match(browser("eval", "document.querySelector('.launcher-game-path').textContent"), /D:.*dwrg\.exe/);
  } finally {
    browser("close");
  }
});

test("announcements show a retry action when loading fails", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    assert.match(browser("eval", "document.querySelector('.launcher-news').textContent"), /公告暂时无法加载/);
    assert.match(browser("snapshot", "-i"), /重试/);
    browser("eval", "window.__launcherTest.newsFailure = false");
    browser("find", "role", "button", "click", "--name", "重试", "--exact");
    browser("wait", "--text", "庄园活动公告");
    browser("find", "role", "button", "click", "--name", "庄园活动公告", "--exact");
    const output = browser("eval", "JSON.stringify(window.__launcherTest.calls.filter(call => call.command === 'open_game_announcement'))");
    assert.deepEqual(JSON.parse(JSON.parse(output)), [{ command: "open_game_announcement", args: { url: "https://id5.163.com/news/official/test.html" } }]);
  } finally {
    browser("close");
  }
});

test("launch waits for the component and exposes success and recoverable failure", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.launcher-start').disabled")), false);
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "正在启动");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.launcher-start').disabled")), false);
    assert.match(browser("eval", "document.querySelector('.launcher-start').textContent"), /取消启动/);
    browser("eval", "window.__launcherTest.finishLaunch()");
    browser("wait", "--text", "登录代理已就绪");
    browser("wait", "--fn", "!document.querySelector('.launcher-start').disabled");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("eval", "window.__launcherTest.finishLaunch('登录组件退出，请重试')");
    browser("wait", "--text", "登录组件退出，请重试");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.launcher-start').disabled")), false);
  } finally { browser("close"); }
});

test("missing login component opens setup and accepts an installed component", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.launcherStatus.component_path = null");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "请先配置官方登录组件");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--text", "首次使用需本人登录");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(call => call.command === 'launch_game')")), false);
    browser("eval", "window.__launcherTest.scanMissing = true");
    browser("find", "role", "button", "click", "--name", "自动配置", "--exact");
    browser("wait", "--text", "未找到官方组件");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
    browser("find", "role", "button", "click", "--name", "官方下载", "--exact");
    browser("wait", "--text", "组件已是最新版本");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
    browser("wait", "--text", "C:\\Assistant\\components\\idv-login\\v6.3.2-stable");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(call => call.command === 'configure_login_component' && call.args.download === true)")), true);
    browser("eval", "window.__launcherTest.scanMissing = false");
    browser("find", "role", "button", "click", "--name", "自动配置", "--exact");
    browser("wait", "--text", "D:\\idv-login");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
    browser("find", "role", "button", "click", "--name", "选择登录组件", "--exact");
    browser("wait", "--text", "D:\\idv-login\\python-embed\\python.exe");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(call => call.command === 'set_login_component' && call.args.executablePath === 'D:\\\\idv-login\\\\python-embed\\\\python.exe')")), true);
    browser("find", "role", "button", "click", "--name", "关闭启动设置", "--exact");
    browser("wait", "--fn", "!document.querySelector('.launcher-setup')");
  } finally { browser("close"); }
});

test("a second click cancels launch and later health failure removes ready status", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("find", "role", "button", "click", "--name", "取消启动", "--exact");
    browser("wait", "--text", "操作已取消");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(call => call.command === 'cancel_game_launch')")), true);
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("eval", "window.__launcherTest.finishLaunch()");
    browser("wait", "--text", "登录代理已就绪");
    browser("eval", "Object.assign(window.__launcherTest.launcherStatus, {phase:'error', proxy_phase:'error', message:'登录代理不可用'})");
    browser("wait", "--text", "登录代理不可用");
    assert.doesNotMatch(browser("eval", "document.querySelector('.launcher-status').textContent"), /已就绪/);
  } finally { browser("close"); }
});

test("component startup check failures continue launching and notices dismiss smoothly", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.checkFailure='GitHub timeout'");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--fn", "!!window.__launcherTest.finishLaunch");
    assert.equal(JSON.parse(browser("eval", "!!document.querySelector('.update-dialog')")), false);
    browser("eval", "document.querySelector('.launcher-game-error button').focus()");
    browser("wait", "2600");
    assert.equal(JSON.parse(browser("eval", "document.querySelector('.launcher-game-error')?.textContent.includes('更新检查失败')")), true);
    browser("find", "role", "button", "click", "--name", "关闭启动提示", "--exact");
    browser("wait", "--fn", "!document.querySelector('.launcher-game-error')");
    browser("eval", "window.__launcherTest.finishLaunch('操作已取消')");
    browser("wait", "--fn", "!!document.querySelector('.launcher-game-error')");
    browser("hover", ".launcher-logo");
    const timing = JSON.parse(JSON.parse(browser("eval", `(async () => {
      const element = document.querySelector('.launcher-notice-slot');
      const initialHeight = element.getBoundingClientRect().height;
      await new Promise(resolve => setTimeout(resolve, 1850));
      const held = !element.classList.contains('is-leaving');
      await new Promise(resolve => setTimeout(resolve, 300));
      const fading = element.isConnected && element.getBoundingClientRect().height < initialHeight && element.getBoundingClientRect().height > 0;
      await new Promise(resolve => setTimeout(resolve, 550));
      return JSON.stringify({held, fading, removed:!element.isConnected});
    })()`)));
    assert.deepEqual(timing, {held:true, fading:true, removed:true});
    browser("eval", "window.__launcherTest.finishLaunch=null");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--fn", "!!window.__launcherTest.finishLaunch");
    browser("eval", "window.__launcherTest.finishLaunch()");
    browser("wait", "--text", "登录代理已就绪");
    browser("eval", "Object.assign(window.__launcherTest.launcherStatus,{phase:'error',proxy_phase:'error',message:'后续代理连接失败'})");
    browser("wait", "--text", "后续代理连接失败");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "检查组件更新", "--exact");
    browser("wait", "--text", "GitHub timeout");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
  } finally { browser("close"); }
});

test("closing a component check suppresses its late result and launch continuation", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.deferComponentCheck=true;window.__launcherTest.hasComponentUpdate=true");
    browser("find", "role", "button", "click", "--name", "游戏启动", "--exact");
    browser("wait", "--text", "活动与公告");
    browser("find", "role", "button", "click", "--name", "启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "检查组件更新", "--exact");
    browser("wait", "--fn", "!!window.__launcherTest.finishComponentCheck");
    browser("find", "role", "button", "click", "--name", "关闭组件更新", "--exact");
    browser("wait", "--fn", "!document.querySelector('.update-dialog')");
    browser("eval", "window.__launcherTest.finishComponentCheck()");
    browser("wait", "300");
    assert.equal(JSON.parse(browser("eval", "!!document.querySelector('.update-dialog') || window.__launcherTest.calls.some(c=>c.command==='launch_game')")), false);
    browser("eval", "window.__launcherTest.deferComponentCheck=false;window.__launcherTest.hasComponentUpdate=false");
    browser("find", "role", "button", "click", "--name", "关闭启动设置", "--exact");
    browser("find", "role", "button", "click", "--name", "启动游戏", "--exact");
    browser("wait", "--fn", "!!window.__launcherTest.finishLaunch");
    assert.equal(JSON.parse(browser("eval", "!!document.querySelector('.update-dialog')")), false);
    browser("eval", "window.__launcherTest.calls=[]");
    browser("find", "role", "button", "click", "--name", "概览", "--exact");
    browser("wait", "400");
    assert.equal(JSON.parse(browser("eval", "window.__launcherTest.calls.some(c=>c.command==='cancel_game_launch')")), false);
  } finally { browser("close"); }
});

test("component download locks its dialog until cancellation finishes and latest releases are offered", () => {
  try {
    browser("open", `${origin}/tests/launcher-harness.html`);
    browser("eval", "window.__launcherTest.hasComponentUpdate=true; window.__launcherTest.deferComponentUpdate=true");
    browser("find","role","button","click","--name","游戏启动","--exact");
    browser("wait","--text","活动与公告");
    browser("find","role","button","click","--name","启动游戏","--exact");
    browser("wait","--text","发现组件更新");
    browser("find","role","button","click","--name","更新组件","--exact");
    browser("wait","--fn","!!window.__launcherTest.finishComponentUpdate");
    browser("eval", "window.__launcherTest.emitComponentProgress({phase:'downloading',file:'release.exe',downloaded:1024,total:4096,cancellable:true})");
    browser("press","Escape");
    assert.equal(JSON.parse(browser("eval","!!document.querySelector('.update-dialog:modal')")),true);
    assert.equal(JSON.parse(browser("eval","document.querySelector('.update-dialog-close').disabled")),true);
    browser("find","role","button","click","--name","取消下载","--exact");
    browser("wait","--text","操作已取消");
    browser("find","role","button","click","--name","关闭组件更新","--exact");
    browser("wait","--fn","!document.querySelector('.update-dialog')");
    browser("eval","window.__launcherTest.componentVersion='v6.3.3-beta';window.__launcherTest.hasComponentUpdate=true");
    browser("find","role","button","click","--name","启动游戏","--exact");
    browser("wait","--text","v6.3.3-beta");
    assert.equal(JSON.parse(browser("eval","Array.from(document.querySelectorAll('.update-dialog button')).some(b=>b.textContent==='更新组件')")),true);
  } finally { browser("close"); }
});
