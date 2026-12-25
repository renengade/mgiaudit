# mgiaudit

**本地脱敏 · 云端推理 · 本地计算** —— 用云端 LLM 分析敏感 Excel / Word / PDF，原始数据不出本机。

mgiaudit 是一个隐私优先的数据分析 Agent：LLM 只看到脱敏样例、Token 与缩放值，负责理解问题和编写代码；真正的计算在本地原始数据上执行，结果在本机还原。

## 特性

- **隐私边界**：PII 使用一致性 Token，数值 / 日期仅以脱敏形式供模型预览。
- **本地计算**：`code` 模式下模型只写 pandas 代码，本地在真实数据上执行，结果精确可还原。
- **Agent 桌面版**：Rune 原生 GPU 客户端 + 隔离的 OpenCode Agent sidecar，支持多轮会话、MCP 工具与沙盒工作区。
- **多格式**：Excel / CSV、Word、PDF 字段级脱敏；扫描版 PDF 自动 OCR。
- **可审计**：每次运行生成独立加密 vault，可离线还原 Token / 数值 / 日期。

## 安装

需要 Python ≥ 3.12 与 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync --extra dev
ln -sf "$(pwd)/mgiaudit" ~/.local/bin/mgiaudit
mgiaudit version
```

## 快速开始

```bash
mgiaudit sample                              # 生成 data/demo.xlsx
mgiaudit analyze data/demo.xlsx --mock       # 离线完整闭环
OPENAI_API_KEY=sk-... mgiaudit analyze data/demo.xlsx --question "分析关键规律"
./mgiaudit-desktop                           # 启动 Rune 原生桌面版
```

### 桌面版

首次运行自动构建 Rune 原生客户端（需 Rust 工具链；Linux / WSL 需 `libxkbcommon0`、`libwayland-client0`）。

- 桌面壳参考 OpenCode Rune 桌面版布局：顶部应用菜单 / 命令面板 / 标签栏，左侧核心功能菜单与会话列表，全屏分组设置页（外观、输入与会话、Agent Harness、LLM API、工作区、日志、关于），保留 mgiaudit 字标与全部脱敏 / 还原功能；默认 OpenCode Dark 主题。
- 真实 Agent 对话需要 OpenCode v2+ CLI（`opencode`，可用 `MGIAUDIT_OPENCODE_BIN` 指定路径）。
- Agent 的文件读写与 bash 走会话级沙盒，`sandbox_bash` 依赖 bubblewrap（`sudo apt install bubblewrap`），缺失时拒绝执行。
- Windows 原生客户端见 [WINDOWS.md](WINDOWS.md)；桌面功能与设置见 [docs/desktop.md](docs/desktop.md)。
- 配置目录默认 Windows `%APPDATA%\mgiaudit-desktop`（WSL 后端为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop`），默认工作区 `%USERPROFILE%\Documents\mgiaudit`。
- 后台守护进程：`./mgiaudit-desktop --no-window | --status | --quit`。

## 两种分析模式

| 模式 | 流程 | 适用 |
|---|---|---|
| `code`（默认） | LLM 看脱敏样例/统计并写代码 → 本地在真实数据上计算 → 结果 Token 本地还原 | 数值精确，生产推荐 |
| `direct` | 全部脱敏行数据发给 LLM → 返回带来源/聚合标注的 JSON → 本地按 vault 还原 | 小表直接问答；数值为近似还原，超过 `llm.direct_max_rows`（默认 5000 行）拒绝执行 |

## 命令

| 命令 | 作用 |
|---|---|
| `mgiaudit analyze <xlsx>` | 完整分析：脱敏 → LLM 规划/直出 → 本地执行/还原 → 报告（`--llm-mode code\|direct`） |
| `mgiaudit dry-run <xlsx>` | 只输出策略建议 / 风险提示 / 数据画像 |
| `mgiaudit inspect <xlsx>` | 只读表头与自动识别策略 |
| `mgiaudit mask <xlsx> --policy p.yaml` | 按策略脱敏另存副本（Word/PDF 请用桌面版） |
| `mgiaudit interactive <xlsx>` | 交互逐列选策略，确认后脱敏 |
| `mgiaudit vault dump\|unmask` | 解密导出 vault / 还原报告 Token |
| `mgiaudit selftest\|test\|sample` | 离线自检 / 一致性测试 / 生成演示数据 |

支持 `.xlsx` / `.xls` / `.csv` / `.docx` / `.pdf`；`.xls` 自动转为 `.xlsx`，`.doc` 请先另存为 `.docx`。Word / PDF 按字段替换为一致性 Token 或 `▇` 打码；PDF 有文本层的页面直接解析，扫描页才走 OCR（`MGIAUDIT_OCR_PYTHON` 指定 OCR 环境）。

常用参数：`--sheets "A,B"`、`--question`、`--mock`、`--salt <值>`、`--masked-report`、`--sandbox bwrap|none`、`--show-prompt`。详见 `mgiaudit <命令> --help`。

## 脱敏策略

`config.yaml` → `masking.columns` 配默认策略，`masking.sheets.<sheet>.columns` 按表覆盖。

| 策略 | 说明 |
|---|---|
| `token` | 一致性 HMAC Token（可逆，写 vault），保留分组 / 计数 / 跨表对齐 |
| `affine` / `scale` | 数值 `a·x+b` / `a·x`（仅脱敏预览；本地执行用真值） |
| `date_shift` | 日期统一平移 δ 天（仅预览；本地执行用真值） |
| `text_redact` | 自由文本中的 PII 替换为 Token（可逆） |
| `keep` | 不脱敏 |

所有策略均可还原；未配置列按类型自动建议（日期 → `date_shift`，文本 → `token`，数值 → `keep`），`kind: auto` 可显式启用。

关键开关（完整说明见 `config.yaml`）：

| 配置 | 默认 | 说明 |
|---|---|---|
| `cross_sheet_tokens` | true | 多 sheet 共享 Token；分发不同接收方时设 false |
| `stats_mode` | shape | `shape` 只发分布形态，`full` 发脱敏域 min/mean 等 |
| `result_sharing` | scaled | 发给 LLM 的数值统一随机缩放；`real` 需确认合规 |
| `k_anonymity` | 5 | 计数 < k 的分组不外发 |
| `execution.strict_literals` | true | 拒绝 LLM 代码中的业务阈值/日期字面量，强制走 `params` |

业务参数写在 `params:`，业务公式写在 `rules.py`（LLM 只见签名与文档串）。

## 隐私边界

**这是伪匿名化，不是形式化匿名化。**

- 云端只见：列名、脱敏样例/统计、缩放后的聚合结果、脱敏后的问题、参数与规则签名。批注/宏/隐藏表/外部链接不进入 prompt。
- `direct` 模式例外：会发送全部脱敏行数据，行级组合与 Token 频次可见性显著增加。
- Token 泄漏相等关系与频次；仿射/比例/日期平移非密码学安全。每次运行随机 salt，`--salt` / `MASK_SALT` 可固定。
- 报告默认还原原值（0600），外发请用 `--masked-report`；vault（AES-256-GCM）+ 密钥可还原一切，请妥善保管。
- LLM 生成代码在独立子进程 + bubblewrap 沙箱执行（无网络、隐藏敏感目录），`strict_literals` 为第二道防线；生产建议叠加容器 / seccomp。
- 单元格与列名可能含提示注入，已用随机 `<DATA_xxx>` 标签包裹，但无法 100% 防御。

## 文档

- [docs/agent.md](docs/agent.md) — OpenCode Agent 核心、MCP 工具、沙盒与 Harness
- [docs/desktop.md](docs/desktop.md) — 桌面端功能、交互与设置
- [rune-desktop/README.md](rune-desktop/README.md) — 原生端构建与环境变量
- [WINDOWS.md](WINDOWS.md) — Windows 原生客户端
- [tests/README.md](tests/README.md) — 测试与业务夹具
- [CHANGELOG.md](CHANGELOG.md) — 变更记录

## 开发与测试

```bash
uv run --extra dev pytest -q   # 单元与回归测试
mgiaudit selftest              # 端到端离线自检（含沙箱逃逸拦截）
mgiaudit test                  # 三类业务数据的脱敏前后一致性测试
```

## 目录结构

```text
mgiaudit/
├── rune-desktop/        # Rune 原生桌面（Rust）
├── src/mgiaudit/        # Python 包：cli / agent / masker / executor / mcp_server / harness / desktop ...
├── rules.py             # 业务规则（用户编辑，LLM 只见签名）
├── config.yaml          # 脱敏 / 参数 / 执行配置
├── docs/                # Agent 与桌面端详细文档
├── tests/               # 单元 / 一致性 / 桌面后端测试
└── data/ output/ .keys/ # 生成物（已 gitignore，勿外发）
```
