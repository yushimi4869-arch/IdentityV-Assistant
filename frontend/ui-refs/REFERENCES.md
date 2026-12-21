# 第三轮视觉精修 · 参考样本与配色对照

> 2026-12-05 采集。截图均为真实浏览器实拍，原图见本目录 PNG。
> 结论：**主参考选 Lokta**；「浅」的根因不是底色不够深，而是全站只有一层纸色。
> **2026-12-05 用户现场修正：不再加深。** 改为「减淡米白、拉开纸墨对比」，见 §5.1 的 C / D 两档。

---

## 1. 主参考：Lokta · editorial UI system

- 站点 https://msradam.github.io/lokta/
- 应用样张 https://msradam.github.io/lokta/dashboard.html
- 组件样张 https://msradam.github.io/lokta/patterns.html

选它的理由：它不是营销页，自带一套完整的 **app shell**（侧栏 + 顶栏 + stat 卡 + 数据表 + toast + 空状态），正好是我们的页面形态；而且全部设计参数公开、标注了 WCAG。

### 1.1 可直接搬的纸阶（5 级，全局只此一套）

| 层级 | 色值 | 用途 |
|---|---|---|
| paper.00 | `#FAF8EA` | 卡片 / 浮起面（**比页面更亮**） |
| paper.01 | `#F4F1DF` | 页面主底 |
| paper.02 | `#EAE6D2` | 侧栏 / 下沉面 |
| paper.03 | `#DBD3BB` | 内嵌块 / 表格斑马纹 |
| paper.04 | `#C2B89C` | 分隔线 / 版口 |

关键点：**卡片比页面亮、侧栏比页面暗**。深度靠纸色本身分级，不靠阴影。实测 paper.00 与 paper.01 只差 1.06:1——很轻，但读起来就是两张纸。

### 1.2 墨阶（每级都标了对比度）

| Token | 色值 | 对比度（对 paper.01） | 用途 |
|---|---|---|---|
| ink.20 | `#B8B0A1` | 1.9 | 只做细线/填充 |
| ink.40 | `#8E867A` | 3.1 | 边框、大号字、禁用 |
| ink.50 | `#615A4C` | 4.9 | 弱化正文（AA） |
| ink.60 | `#5C564B` | 6.3 | 次级文字（AA） |
| ink.80 | `#2A2620` | 13.1 | 正文 |
| ink.90 | `#1F1C13` | 13.9 | 标题 |

我们现状的正文只有 8.47:1、弱化文字 3.9:1（不达 AA）——参考这套能直接把对比度拉起来。

### 1.3 其他硬参数

- 圆角：**clamp 0–3px，方角是默认**。
- grain：off / subtle / fibrous 三档，定位是「纹理，永远不是深度」。
- 排版：Display 72/1.05/800，Label 11/1.2/500/`0.12em` 字距（mono、大写）。
- 间距：8px 栅格 + 4px 半步（4/8/12/16/24/32/48/64/96）。
- 动效：`cubic-bezier(0.2, 0, 0.1, 1)`，120 / 200 / 320ms，无弹跳。
- 阴影：全系统只有一处——模态框的**单层硬偏移、零模糊**。
- 语义色用低饱和旧颜料：成功 `#4F6B50`（5.2:1）、危险 `#C23A26`（4.7:1）、信息 `#2E3E5C`。

---

## 2. 纸纹实现：Nodlume · Paper & Grain

- https://nodlume.dev/textures/paper-and-grain

配方（本轮已实测可用）：

```
feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="4" stitchTiles="stitch"
→ feColorMatrix type="saturate" values="0"（去色）
→ rect opacity 0.07
→ 铺在底色上，background-blend-mode: multiply
```

- 透明度守住 **<12%**，超过就显脏。
- 放在**背景层**（body / 容器的 background-image），不要盖在文字上。
- dark 主题要反相成白噪点；`print` 与 `forced-colors` 下关掉。

## 3. 压印语言：Deckle · letterpress

- https://uiverse.io/design/systems/deckle

「压印而非投影」：文字/控件像压进纸里（盲凹 blind-deboss：上边 1px 暗、下边 1px 亮），层级靠撕纸边与材质切换，不 cast shadow。这条正好对上用户「去阴影、去圆角」的偏好。

---

## 4. 现状诊断（对照 `04-iva-current.png`）

| 问题 | 证据 | 后果 |
|---|---|---|
| 卡片与页面同色 | `.stat/.panel/.task-card` 的 `background` 和 `body` 都是 `#F0E5CC` | 卡片只剩一圈 1px 棕线 + 32px 大投影，读成「浮动的色块」 |
| 首屏是渐变 | `.hero-card` `linear-gradient(110deg, #C7B58A, #F0E5CC 68%)` | 整屏最重的「AI 味」来源 |
| 纸色只有一层 | bg / surface / subtle / input 四个变量同值 | 没有纸阶，加深哪个都只是整体变浑 |
| 弱化文字不达 AA | `--muted #6E7365` 对 `#F0E5CC` = **3.9:1** | 小字发虚，是「浅」的主观来源之一 |
| 点缀色擦线 | `--accent #526B83` 对底 = **4.43:1** | 蓝字压不住纸 |
| 圆角偏大 | `--r-card: 16px` / `--r-panel: 20px` | 软，不像印刷 |
| 无字距/字重对比 | 标签与正文同级同重 | 没有版面层级 |

> 一句话：不是「纸不够深」，是「只有一张纸，而且卡片是从纸上浮起来的」。把纸阶建起来、阴影去掉，观感会立刻沉下去。

---

## 5. 三档配色对照（已算 WCAG）

| 方案 | 主底 | 卡片 | 侧栏 | 正文比 | 弱化比 | 点缀比 |
|---|---|---|---|---|---|---|
| 现状 | `#F0E5CC` | `#F0E5CC` | `#F0E5CC` | 8.47 | **3.90** | 4.43 |
| **A 深一档（推荐）** | `#E9DABA` | `#F7EFDC` | `#DFCDA8` | 8.90 | **4.77** | 5.51 |
| B 深两档 | `#E1D0AC` | `#F2E7CF` | `#D5C29B` | 8.58 | **4.84** | 6.13 |

A 档完整取值：

```
--bg:#E9DABA  --surface:#F7EFDC  --surface-subtle:#DFCDA8  --input:#FBF4E4
--border:#CDBB96  --border-strong:#A8926A
--title:#2A2D25  --text:#33362E  --muted:#5A5F50  --muted-strong:#474C40
--accent:#3E566E  --accent-hover:#33495E  --accent-ink:#F7EFDC
--safe:#41603E(5.12)  --warning:#7C5B24(4.50)  --danger:#8E3F31(5.23)
```

B 档观感偏「牛皮纸/纸板」，卡片发闷；A 档仍读作纸，且明显比现状深一档。

---

## 5.1 方向修正：提亮米白（C / D）

不再往下压底色，改为**把纸提亮、把墨压深**，用纸墨落差换对比。结构沿用 A（纸阶、2px 圆角、零阴影、7% grain）。
