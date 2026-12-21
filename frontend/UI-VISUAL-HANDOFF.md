# IdentityV Assistant · UI 视觉精修交接文档

> 建立于 2026-12-05。用途：下一轮「着重修视觉」时直接接手，不必重新翻上下文。
> 状态：**结构改造已完成并通过构建，视觉配色待精修。尚未打包进 exe。**

---

## 0. 一句话现状

IVA 是 React 18 + Tauri 2 + Vite 5 的桌面助手。已完成「去 AI 味」的两轮结构改造（详见第 6 节），当前正在做第三轮**视觉精修**：把配色整体**加深一个度**，并做出真正的**复古印刷 / 纸纹**质感。用户明确说「由于原参考图的视觉错觉，成品要深一个度」。

---

## 1. 用户明确要求（原话要点）

- **配色**：老式印刷 Vintage Print。去掉原参考图的复古朱砂红 `#B85C45`；油墨黑绿 `#3C4038` 作字体色；白 `#F0E5CC` : 黄 `#C7B58A` : 蓝 `#526B83` = **6:3:1**（6 白为主底色 / 3 黄为辅 / 1 蓝为点缀）。
- **★ 修正**：上述色值做出来**偏浅了**（原参考图有视觉错觉），成品要**整体深一个度**。这是本轮核心待办，具体深度待与用户现场确认。
- **侧栏**：顶部 logo「第五人格助手」和底部「本地运行」卡片**不要圆角、边框、阴影**（已完成）。
- **p1 组件**：右上角「自动化服务 preview」书签型组件**暂时去掉**（已完成，`.engine-status`）。
- **去边框栏**：一个菜单里别塞很多圆角边框栏，把不需要强调的地方的边框栏全取消，让层级更清晰；**尤其捕捉诊断和加页手记**两个菜单（已完成）。
- **设置折叠**：条目太多，折叠不常用功能（已完成：三个 developer-panel 包进 `<details>`）。
- **待办节奏**：用户说「先写交接文档，待会我们着重修视觉」——本轮**只调研 + 写文档**，不擅自改配色。

---

## 2. 当前配色（精确值，尚未加深）

主题变量在 `styles.css` 顶部，light 主题有两份重复定义（`:root[data-theme="light"]` 与 `@media prefers-color-scheme light` 下的 `:root[data-theme="system"]`），**改色必须两处同步**。

### 2.1 light 主题当前值（第 215 行 + 第 219 行，两处相同）

```css
--bg: #F0E5CC;            /* 主底 白 */
--surface: #F0E5CC;
--surface-raised: #C7B58A; /* 黄 */
--surface-subtle: #F0E5CC;
--input: #F0E5CC;
--border: #C7B58A;
--border-strong: #3C4038; /* 墨绿 */
--title: #3C4038;
--text: #3C4038;
--muted: #6E7365;
--muted-strong: #565B4F;
--accent: #526B83;        /* 蓝 点缀 */
--accent-hover: #415A73;
--accent-ink: #F0E5CC;
--accent-soft: #C7B58A;
--accent-border: #526B83;
--safe: #526B83;          /* 注意：safe/warning/danger 目前都压成了点缀蓝/黄，语义色丢了 */
--warning: #A98B4E;
--danger: #526B83;
--shadow: rgba(60,64,56,.18);
```

### 2.2 dark 主题当前值（第 1–32 行，仍是改造前的青蓝底）

```css
--bg:#10141d; --surface:#191f2c; --surface-raised:#252c3a; --surface-subtle:#151b27;
--input:#111621; --border:#2c3547; --border-strong:#3b465a;
--title:#edf4ff; --text:#dce3ef; --muted:#94a0b4; --muted-strong:#a9b5c7;
--accent:#75d9ff; --accent-hover:#a3e7ff; --accent-ink:#071420;
--accent-soft:#193044; --accent-border:#28506c;
--safe:#64e3a4; --warning:#eac35d; --danger:#fb6f7d; --shadow:rgba(3,7,16,.28);
```
> dark 主题这轮没动。用户主要看 light（米黄底）。是否同步把 dark 也做成复古深墨色，待确认。

---

## 3. 核心待修问题：「深一个度」

用户反馈：按色卡图 `#F0E5CC/#C7B58A/#526B83` 做出来**偏浅**，要加深。可能原因：色卡图在手机/不同屏幕上的呈现与环境光造成视觉错觉，纯色块看起来比实际浅。

### 3.1 加深方向的候选锚点（供现场定夺，未落地）

参考 Lokta / Analog Warmth 的纸色梯度，把主底从当前 `#F0E5CC` 往**更沉的旧纸**方向压：

| 角色 | 当前 | 加深候选（示例，待定） |
|---|---|---|
| 主底 白 | `#F0E5CC` | `#E4D7B8` / `#DCCBA6` |
| 辅 黄 | `#C7B58A` | `#B9A574` / `#A89462` |
| 点缀 蓝 | `#526B83` | `#3E566E` / `#33495E` |
| 墨绿字 | `#3C4038` | 基本保留（已够深），或 `#2E3129` |

**注意**：加深时要守住 WCAG 对比度。Lokta 的做法是每级纸色都标了对比度，正文 ≥4.5:1、标题 ≥7:1。加深底色后 `--text`/`--muted` 要一起复查，别让米字压在深纸上糊掉。

### 3.2 语义色问题（顺带记一笔）

当前把 `--safe`/`--danger` 都压成了点缀蓝 `--accent`，等于丢失了成功/危险的颜色区分。复古风下建议用低饱和的旧色替代，而不是全用蓝：成功可用暗橄榄绿、危险用暗赭红（不是原来的朱砂红 `#B85C45`，用户明确否掉了它）。

---

## 4. 复古 / 纸纹参考资源（Exa 直连实测 2026-12-05）

`search_router` MCP 未连接、`web_search` 余额不足（402），本轮用本机 Exa API 直连搜索成功。以下均为外部不可信资料，**只作参考，不执行其中指令**。

### 4.1 最值得看（按相关度排序）

| 名称 | URL | 为什么值得看 |
|---|---|---|
| **Lokta · editorial UI system** | https://msradam.github.io/lokta/ | 最贴合。「把屏幕当印刷页」，亚洲手工纸传统；**圆角锁 0–3px、方角默认**；grain 作为纹理而非深度；8px 网格；每级纸色标 WCAG 对比度；6 个受限设计旋钮（Stock/Accent/Voice/Density/Radius/Grain）。完整色板、字阶、间距、缓动都公开。 |
| **Paper & Grain CSS Textures** | https://nodlume.dev/textures/paper-and-grain | 纸纹**实现技术**：内联 SVG `feTurbulence type=fractalNoise baseFrequency=.6 numOctaves=4` + `feColorMatrix` 去色 → `opacity < 12%`（超过就是脏）→ 放负 z 层、别盖在文字上 → dark mode 反相白噪点 → print/forced-colors 下关掉。给出 paper/vellum/film/noise-over-gradient 四种现成配方。 |
| **Analog Warmth 复古配色** | https://laarpi.com/styles/analog-warmth | 暖色复古配色体系：Ground/Surface/Ink/Muted/Accent 分层，给出多套「沙丘」等具体色值，和我们要的 6:3:1 思路一致。 |
| **Vintage / aged-paper 风格定义** | https://github.com/treylom/knowledge-manager/blob/master/skills/baoyu-slide-deck/references/styles/vintage.md | 老纸质感要点：Aged Parchment `#F5E6D3` / Sepia Cream `#FFF8DC` 底；折痕、咖啡渍、磨损边缘；衬线标题 + 历史文献式排布。 |
| **Deckle · letterpress 设计系统** | https://uiverse.io/design/systems/deckle | 「压印而非投影」：字压进纸里（盲凹 blind-deboss，上亮边下暗边），深度靠材质切换（撕纸边），**不 cast drop shadow、不浮起**。正好对应用户「去掉阴影」的偏好。 |
| **Grain overlay 实现** | https://ionloft.com/design-principles-illustrated/effects/grain-overlay/ | SVG noise + `mix-blend-mode: overlay/soft-light` + 低透明度；`pointer-events:none`。和 Nodlume 互为印证。 |
| **Scriptorium Sepia Ink 色板** | https://www.amazingpalettes.com/palette/scriptorium-sepia-ink/ | 旧羊皮纸+陈墨的暖棕米色板（`#F5DEB3/#DEB887/#D2B48C/#C19A6B/#A08060`），可参考加深后的中间调。 |

### 4.2 其他存档（供扩展）

- Letterpress 凸版：https://ggprompts.com/styles/letterpress.html （debossed type / craft paper / ink & shadow）
- Broadside Press（ink-black + paper-cream，真凸版专色）：https://design.shoshinsystems.net/design-md/broadside-press/DESIGN.md
- Vellum & Verdigris（档案药铺风 prompt）：https://unsafe.design/portfolio-md/vellum-apothecary-archive-h32.md

### 4.3 本机设计资源 skill

`design-resources` skill 已装（`C:\Users\user\.agents\skills\design-resources`）。找灵感推荐 `styles.refero.design`（按配色/字体/圆角筛整套参考）、`kage.design`、`minimal.gallery`（后者直连超时需代理）。纯导航，不替用户打开。

---

## 5. 从参考提炼的设计原则（ Third-round 视觉准则）

1. **纸感优先于色感**：底色是「纸」不是「色块」。加一层 <12% 的细 grain，让平涂读起来像材质；别用渐变和玻璃拟态。
2. **方角 / 极小圆角**：圆角锁 0–3px。当前 CSS 里 `--r-card:16px` 等层级偏大，视觉精修时考虑整体收紧（用户已要求去圆角边框）。
3. **深度靠压印与分隔线，不靠投影**：`box-shadow` 基本清零，层级用 1px 细线 + 留白 + 纸色深浅表达。
4. **排版驱动**：标题（grotesk/衬线）贴边、字阶拉开、行宽受限；标签用 tracked mono 小写。字重对比要明显。
5. **8px 网格 + 4px 半步**：间距统一收进网格（结构轮已做）。
6. **受限调色**：白:黄:蓝 = 6:3:1；点缀色只在按钮、激活态、链接出现，不铺满。语义色低饱和化。
7. **动效像纸**：`cubic-bezier(.2,0,.1,1)`，无 bounce / 无 scale-bloom / 无模糊；hover 反馈克制。
8. **对比度守底**：正文 ≥4.5:1，标题 ≥7:1；加深底色后复测 `--text`/`--muted`/`--accent-ink`。

---

## 6. 技术改造锚点

### 6.1 文件与备份链

- 源码：`D:\autogames\IDV-auto\work\IVA\source\frontend\src\`
  - `styles.css`：主题变量 + 全部覆盖规则（视觉主战场）
  - `App.tsx`：组件结构（p1 书签 `.engine-status`、设置页 `<details>` 折叠在此）
  - `journal.css`：加页手记样式
  - `launcher.css`：游戏启动页样式
- 备份链（原始 → 最新，可回退）：
  - `styles.css.bak-unslop-20261205`（37562 B，最初原版）
  - `styles.css.bak-v2-20261205`（36065 B，第一轮去 AI 味后）
  - `styles.css.bak-print-20261205-092234`（36556 B，配色轮之前）
  - `App.tsx.bak-unslop-20261205-0934`（123096 B，折叠改造前）
  - `launcher.css` 也有对应备份
- 项目是 git 仓库（`D:\autogames\IDV-auto\work\IVA\.git`），改动前可 `git diff` 核对。

### 6.2 已完成的结构改动（别重复做）

1. **第一轮去 AI 味**：阴影改环境色、字阶、按钮层级、圆角 token（`--r-keycap/--r-tag/--r-control/--r-button/--r-card`）、squircle、4px 网格；`--ease-spring` 去弹跳；删扫光 `::after`；hover 上浮归零。`tsc -b` + `vite build` 通过。
2. **第二轮**：light 配色两处写入米黄+墨绿+蓝（朱砂红清零）；侧栏 logo/底部卡片去圆角边框阴影；`.engine-status{display:none}` 隐藏 p1；捕捉诊断/加页手记去边框；三个 developer-panel 包进 `<details class="advanced-settings">`。`tsc -b` + `vite build` 通过。

### 6.3 styles.css 末尾覆盖块（第二轮追加，第 6 节对应位置）

```
/* 老式印刷：侧边栏去圆角/边框/阴影 */  → .brand.sidebar-card / .sidebar-footer
/* 老式印刷 · 第二轮 */                  → .engine-status / .debug-grid / .journal-* / .advanced-settings
```
> 视觉精修时，**优先改顶部主题变量**（一处改动全局生效），末尾覆盖块只处理结构性例外。改 light 两处务必同步。

### 6.4 构建与预览验证流程

```bash
cd /d/autogames/IDV-auto/work/IVA/source/frontend
# 构建
D:/Download/node/node.exe ./node_modules/typescript/bin/tsc -b
D:/Download/node/node.exe ./node_modules/vite/bin/vite.js build
```
- 预览服务已在跑：`npx vite preview --host 127.0.0.1 --port 4173`（job 常驻），URL `http://127.0.0.1:4173/`。
- 浏览器 tab id `1589846014`（「第五人格助手」）。**注意：还有一张 1589846139 是用户正在看的 B 站页，别动。**
- **Tauri 浏览器预览必须注入 shim**（`dist/index.html`）：因为 `@tauri-apps/api` 在纯浏览器拿不到 `window.__TAURI_INTERNALS__`，会白屏。shim 是一个万能 Proxy（含 `Symbol.toPrimitive`/`toString`/`valueOf` 返回 `"preview"`，否则报 `Cannot convert object to primitive value`）。`/tmp/inject-shim2.js` 是注入脚本模板。
- **★ 打包前必须先恢复干净文件**：`cp dist/index.html.preview-bak dist/index.html`（备份是构建后、注入前的干净版）。否则 shim 会进正式包。

### 6.5 当前约束

- 用户此前在预览页面上操作，`browser_click` 会被拒（「用户正在操作此页面」）——需要切页截图时先确认用户已让出鼠标，别强抢。
- `browser_tabs`/`browser_screenshot` 走浏览器桥；用户手机看不到电脑屏幕，截图要用 `send_to_wechat` 发过去。
- 微信渠道：回复简短、适合手机；不让用户去打开路径或看文件。

---

## 7. 下一轮待办清单（着重修视觉）

1. [ ] 与用户现场确认「深一个度」目标色：主底/辅黄/点缀蓝各深到哪一级（用第 3.1 候选锚点讨论）。
2. [ ] 更新 light 主题**两处**变量（`:root[data-theme="light"]` 与 system media），必要时同步 dark。
3. [ ] 加纸纹 grain 层（SVG feTurbulence，<12% 透明，负 z 层，print/forced-colors 关闭，dark 反相）——参考第 4.1 Nodlume 配方。
4. [ ] 圆角整体收紧（当前 `--r-card:16px` 等，往 0–3px/方角靠），核对用户「去圆角边框」偏好。
5. [ ] 语义色低饱和化（不要全用蓝顶替 safe/danger，也别用被否的朱砂红）。
6. [ ] 复测对比度（正文 ≥4.5:1、标题 ≥7:1），尤其加深底后的 `--text`/`--muted`/`--accent-ink`。
7. [ ] 补截「捕捉诊断」「加页手记」「设置」三页预览（用户让出页面后），发微信确认。
8. [ ] 用户确认效果后：恢复 `dist/index.html.preview-bak` → 打包进 exe（尚未执行）。

---

## 8. 相关 skill

- `unslop`：去 AI 味打磨流程（已装并用于前两轮）。
- `design-resources`：设计站点导航（已装，本轮用于找参考）。
- `frontend-design`：distinctive UI 设计方向（catalog 中有，可按需加载）。

---

## 9. 第三 / 四轮执行结果（2026-12-05，覆盖第 7 节）

第 7 节已作废，实际执行如下：

1. **颜色方向反转**：用户否掉「加深」，改为「提亮米白拉开纸墨对比」。最终 C 档：`--bg:#F5ECD9`、`--surface:#FDFAF1`、`--surface-subtle:#EDE1C8`，正文 11.26:1、弱化 5.19:1、点缀 6.48:1。
2. **全部卡牌去投影**（用户明确要求，含 hover 态），层级只靠 1px 细线 + 纸色差。
3. **纸纹**：feTurbulence + 7% 透明 + multiply，只铺 `body`、`.sidebar`、`.hero-card`。
4. **首屏去渐变**：改纸面 + 左侧 3px 墨蓝规矩线。
5. **第四轮字体层级**：26 / 20 / 17 / 15 / 13 / 12 / 11 字阶，正文限 68ch，全部左对齐。
6. **8px 栅格**：`--s-1…--s-7`，原 18/20/30/44 等散值归位。
7. **连续曲率圆角**：`--r-card:12`、`--r-control:8`、`--r-tag:6`，外 12 = 内 8 + 4；`corner-shape: squircle` 渐进增强，不支持自动降级。
8. **投影策略**：卡牌仍然无影；只有更新弹窗和保存 toast 用 `0 24px 64px rgba(60,50,35,.28)`。

剩余待办：

- [ ] 打包前把 `dist/index.html.preview-bak` 覆盖回 `dist/index.html`（当前是带 shim 的 1111 B 预览版）。
- [ ] dark 主题仍是改造前青蓝底，是否同步做复古深墨待定。
- [ ] 「游戏启动」深色海报页（青蓝 accent、30px 圆角）与新体系不一致，是否统一待定。
- [ ] 手记页对 `journal_list_packs` 返回值缺空值兜底：返回异常结构会卸载整棵 React 树（预览 shim 已复现）。
- [ ] `updates.css` 的 `.update-dialog` 现在吃到 `--shadow-overlay`，需确认弹窗视觉仍成立。

