# `tools/archive/` —— 归档的临时探针脚本

这里的东西**不是生产代码，也不参与任何测试**（`selftest.py` / `test_*.py` 都不依赖它们）。

## 为什么保留而不是删除

它们**不被 git 跟踪**（`.gitignore` 忽略 `logs/`，探针脚本也一直是未跟踪文件）——
**删掉就永久没了**。而其中相当一部分是**仍在被文档引用的证据的产生者**。
例：`probes_20261001/_v2_full.py` 生成 `logs/route_guide/v2_full_scan.json`，
后者是 `core/hud.py` 的 `MAP_BIGCHEST` 双尺度标定、`docs/路线规划计划.md` §2.15、
`docs/context/DECISIONS.md` 三处引用的**唯一**证据。
⇒ 只留 json 不留脚本 = 复现链断掉，后人想重标定双尺度就得从零重写。

## 目录

| 目录 | 内容 | 说明 |
|---|---|---|
| `probes_20261001/` | 67 个 `_*.py` 探针 | 2026-10-01 及更早的一次性标定/诊断脚本，一次性打包 |
| `probes_20261001/scan_channel_20261001/` | 25 个 `probe_scan_*` 等 | Q 扫描通道与固定刷新点的**探索期**脚本（走过的弯路，见下） |
| `v2_full_scan.py` | 双尺度宝箱全量扫描 | **仍活跃**：重标定双尺度宝箱时用它（见文件头 docstring） |

### 关于 `scan_channel_20261001/`

这一批里**大部分是死路**，但**故意保留**——它们记录了"哪条路走不通、为什么"，
比结论本身更省后人的时间：

| 脚本 | 结局 |
|---|---|
| `probe_scan_gate_tune.py` | ✗ 网格开错维度（只扫 `EXCL_Y`，把 `WORLD` 下界钉死）⇒ 全组无效 |
| `probe_scan_gate_sweep.py` | ✗ 拿"闸开数"当假阳 ⇒ 12 个"假阳"实际全被词表否决 |
| `probe_scan_camera_icon.py` / `probe_icon_sheet.py` / `probe_scan_icon2.py` | ✗ 相机图标模板匹配不可靠（同一位置在不同样本里是不同 sprite） |
| `probe_scan_mode.py` | ✗ 扫描去饱和只持续一瞬，不能当持久门 |
| `probe_scan_end2end.py` / `probe_scan_final.py` | △ 口径纠正过程（真阳集合一开始划错） |
| 其余 `probe_scan_*` / `probe_label_*` / `probe_cyan_*` | 中间量测（标签色/形状/位置分布），结论已进 DECISIONS |

**仍留在 `tools/` 的活跃入口**（结论复现链，别归档）：
`probe_scan_final_cfg.py`（**定稿**：闸→OCR→词表端到端）、`probe_scan_strategy.py`、
`probe_scan_blob_why.py`（打印"被哪一条滤掉"）、`probe_scan_pipeline.py`、
`verify_slot_dots.py`、`verify_slot_match_chests.py`、`verify_slot_vs_chest.py`、
`probe_overview_phase.py`、`probe_scan_pad_tune.py`、`probe_scan_ocr.py`、`probe_scan_gate_ocr.py`。

## 使用注意

- 这些脚本**多数依赖绝对路径**（`D:\IDV-auto\...`）和当时的样本目录，
  主人后来重组过 `Screenshots/` 结构 ⇒ **直接跑多半会报文件找不到**，
  按需改路径即可。它们保留的价值是**做法**（判据怎么写、图画怎么出），不是"开箱即用"。
- 想重新标定某个判据时：**先看有没有对应的归档脚本**，在它基础上改比从零写快得多。
- 归档脚本如果又被启用（成为某个活跃结论的复现入口），**应当移回 `tools/` 下**，
  并在对应文档里注明入口路径。
