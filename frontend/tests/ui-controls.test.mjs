import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server;
let optionValue, SettingSelect, Switch;

before(async () => {
  server = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    configFile: false,
    appType: "custom",
    logLevel: "silent",
    esbuild: { jsx: "automatic" },
    server: { middlewareMode: true },
  });
  const select = await server.ssrLoadModule("/src/components/ui/select.tsx");
  optionValue = select.optionValue;
  SettingSelect = select.SettingSelect;
  const switchModule = await server.ssrLoadModule("/src/components/ui/switch.tsx");
  Switch = switchModule.Switch;
});
after(async () => { await server?.close(); });

test("option values keep native select semantics when value is omitted", () => {
  assert.equal(optionValue({ props: { value: "en-US" } }), "en-US");
  assert.equal(optionValue({ props: { value: 100 } }), "100");
  // 设置页的快捷键下拉没写 value，浏览器用文本当值；漏掉这条会退化成 "undefined"。
  assert.equal(optionValue({ props: { children: "F3" } }), "F3");
  assert.equal(optionValue({ props: { children: ["F", 3] } }), "F3");
});

test("SettingSelect renders an accessible combobox trigger wired to the setting row", () => {
  const markup = renderToStaticMarkup(createElement(SettingSelect, {
    value: "sidebar",
    onValueChange: () => {},
    "aria-labelledby": "row-title",
    "aria-describedby": "row-description",
  },
  createElement("option", { value: "off" }, "关闭"),
  createElement("option", { value: "sidebar" }, "侧边栏")));
  assert.match(markup, /role="combobox"/);
  assert.match(markup, /class="ui-select-trigger"/);
  assert.match(markup, /aria-labelledby="row-title"/);
  assert.match(markup, /aria-describedby="row-description"/);
  // 选项本身只在打开后的弹层里渲染，SSR 不应残留原生 <option>。
  assert.ok(!markup.includes("<option"), "options stay inside the popup");
});

test("Switch renders the Radix switch contract with its checked state", () => {
  const off = renderToStaticMarkup(createElement(Switch, { checked: false, "aria-labelledby": "row-title" }));
  assert.match(off, /role="switch"[^>]*aria-checked="false"/);
  assert.match(off, /data-state="unchecked"/);
  assert.match(off, /class="ui-switch"/);

  const on = renderToStaticMarkup(createElement(Switch, { checked: true }));
  assert.match(on, /role="switch"[^>]*aria-checked="true"/);
  assert.match(on, /data-state="checked"/);
});
