# Agent 架构

桌面版的真实模型请求统一由进程内嵌的官方 `@opencode/sdk` Agent 宿主执行；本地 Python 守护进程负责数据、沙盒、会话与结果还原。

## 运行方式

- 守护进程启动 / 复用隔离的 OpenCode SDK 宿主：`sdk-bridge/host.mjs` 在独立 Node 子进程内调用 `OpenCode.create()`，通过 stdio JSON-RPC 承载会话、prompt、wait、interrupt 与消息历史；独立 HOME / XDG / SQLite 位于 `%APPDATA%\mgiaudit-desktop\opencode\`（WSL 下为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/opencode/`）。无 `opencode serve` CLI 子进程、无回环 HTTP 监听端口。
- 需要 Node.js ≥ 22 与 `sdk-bridge` 依赖（首次 `cd sdk-bridge && npm install`；可用 `MGIAUDIT_NODE_BIN` 指定 node）。
- MCP 工具清单或提示词变化会改变配置指纹，自动重启 SDK 宿主。
- 仅保留显式 `mock` 离线夹具（测试 / 演示，不调用模型），没有其他 Agent 后端或切换开关。

## 专用 Agent 与 MCP 工具

OpenCode 侧使用 primary agent `mgiaudit`（通过 SDK 配置 `agents.mgiaudit`）：权限先 `*` deny，再只允许 `mgiaudit_*`；不开放原生 read / edit / shell / write / webfetch / websearch / subagent。

本地 MCP stdio 服务：`src/mgiaudit/mcp_server.py`（`codemode: false`）。

| 工具 | 作用 |
|---|---|
| `list_datasets` / `inspect_dataset` | 列出数据集、返回脱敏 schema / 样例 / 统计 |
| `run_code` | 在脱敏执行帧上运行 pandas 代码，本地按 vault 还原结果表 |
| `sandbox_list` / `sandbox_read` / `sandbox_write` | 读写当前会话 `/workspace` 内的文件 |
| `sandbox_export` | 受控导出：将 `/workspace` 中单个普通文件复制到用户工作区根目录（纯文件名、禁隐藏/路径穿越/符号链接/目录；默认不覆盖已有文件，支持 `name` / `overwrite=true`，上限 64MB，写入审计日志 `sandbox_export`） |
| `sandbox_bash` | 通过 bubblewrap 在沙盒内执行 bash |

## 沙盒

- 每个 OpenCode 会话独立工作区：`%APPDATA%\mgiaudit-desktop\sandbox\<会话哈希>\workspace\`（WSL 下为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/sandbox/...`；沙盒内为 `/workspace`）。
- 读写仅接受 `/workspace` 内相对路径，拒绝绝对路径、`..` 穿越与符号链接逃逸。
- Linux/WSL：`sandbox_bash` 使用 bubblewrap `--unshare-net/pid/ipc/uts`、最小可写 tmpfs 根 + 只读绑定系统目录（`/usr /etc /var /opt`）、tmpfs 遮蔽 home / 配置 / 项目 / 凭据目录、仅 `/workspace` 与私有 `/tmp` 可写、`--clearenv`、超时默认 60s（最大 300s）、输出上限；用户级 Python `site-packages`（含 `openpyxl` 等）以只读方式暴露给沙盒系统 Python。未找到 `bwrap` 时直接拒绝执行（fail closed）。
- Windows 原生：Agent 生成的代码（`run_code`）在 AppContainer + Job Object 内执行——无网络 capability、仅会话临时目录可写、仅读取 Python 运行时，超时/内存/进程数由 Job Object 约束；AppContainer 不可用时直接拒绝执行（不再回退 `direct`）。`sandbox_bash` 在 Windows 原生保持 fail-closed，文件读写使用跨平台的 `sandbox_list` / `read` / `write` / `export`。
- Web / Docker：`MGIAUDIT_SANDBOX_MODE=runner` 时，`run_code` 与 `sandbox_bash` 通过共享作业卷交给独立 `sandbox` 容器；该容器无网络、无 `/data` 密钥卷、只读根、非 root，并有内存/CPU/PID 限制，代码与 shell 在短生命周期子进程中执行。详见 [web.md](web.md)。
- 所有沙盒操作串行执行，删除会话时清理工作区。

## 审批模式

输入框工具条“审批”下拉（`settings.json.approval_mode`）：

- `auto`（默认，自动批准）：`sandbox_write` / `sandbox_bash` 等沙盒内操作自动批准；`sandbox_export` 仅在 `overwrite=true`（可能覆盖工作区已有文件）时请求确认；
- `ask`（始终询问）：每次 `sandbox_write` / `sandbox_bash` / `sandbox_export` 都请求确认；
- `full`（完全自动）：所有工具调用自动批准，不再询问（仍受沙盒隔离与受控导出边界约束）。

需要确认时：守护进程侧 `desktop/approvals.py` 阻塞等待，桌面端轮询 `GET /api/approvals/pending` 弹出审批卡片，并通过 `POST /api/approvals/resolve`（`approve` / `deny`）答复；150 秒未响应默认拒绝。

## 数据流与隐私

- 上传文件始终留在本地守护进程（`src/mgiaudit/agent_datasets.py`）。
- `inspect_dataset` 只返回脱敏信息；`run_code` 在脱敏帧执行，只把脱敏 / 缩放后的结果预览返回模型。
- 问题文本先经过 `scrub_text` 脱敏；原文件名 / 路径与原始 PII 不进入云端 prompt。
- 最终回答与结果预览在本地还原 Token / 数值后展示。

## 会话

- 对话消息（含正文、工具调用、推理 trace）以 OpenCode SQLite 为唯一来源；mgiaudit 会话 JSON 只保留 `opencode_session_id`、每轮问题/附件/`harness` 快照/产物引用等 SDK 不知道的元数据，不再保存回答正文与 `analysis_payload`。
- 每个 mgiaudit 会话可独立后台运行；不同会话使用各自的 OpenCode 会话并发执行，互不阻塞。Web 输入框支持 `/` 命令与 `@` 工作区文件引用。
- 偏好设置中的 `tools_enabled` / `thinking_enabled` 控制实际执行（会话权限 deny 工具、模型 variant 设为 `none`）；`show_tools` / `show_thinking` 控制消息中折叠轨迹的展示。`reasoning_effort` 通过 OpenCode `switchModel` 在每轮提示前生效。
- 本地还原所需 token 映射保存在会话级加密 vault（工作区主密钥 AES-256-GCM），每轮 `result_preview` 分析结果保存在独立加密 artifact；读取历史时从 OpenCode 拉取原始消息并在本地还原。
- 取消时调用 OpenCode interrupt；OpenCode 会话失效时自动重建并清理旧数据集 / 沙盒。
- 删除会话同步清理 OpenCode 会话、加密 vault/artifact、数据集与沙盒工作区。

## Harness 与上下文

- 配置层级（后端统一解析）：`settings.json.harness` → 工作区 `.mgiaudit/harness.json` → 会话覆盖 → 单次请求 `harness_override`。
- 工作区规则：`.mgiaudit/AGENTS.md` / `HARNESS.md`（≤8 KB）。优先级：隐私安全 > 输出契约 > Harness > 技能 > 工作区规则 > 自定义指令。
- 预设：标准 / 数据分析 / 审计复核 / 简洁 / 自定义；字段包括回复语言、回答风格、文件策略、引用依据、通用知识、历史消息数 / 字符预算、自定义指令、`tool_policy`。
- `citation_mode=required` 校验 `【依据：工作表=…；列=…】`；`file_policy=required` 等策略由后端执行。
- 上下文按消息数与字符预算截断，省略部分仅生成“用户主题”本地摘要；`/compact` 写入本地压缩检查点，`/context` 查看上一轮用量。
- 技能按需加载：内置 `reconcile` / `anomaly` / `audit-review` / `summary-report` / `field-check`，工作区 `.mgiaudit/skills/*.md` 可扩展；输入框 `/skill <id> <问题>` 启用。
- 每条助手消息保存可复现 snapshot（配置哈希、prompt 哈希、生效来源、模型 / 思考强度、技能、上下文统计等，不保存自定义指令正文）。

## API

`GET /api/harness/schema|preview|export`、`POST /api/harness/import`、`GET /api/skills`、`PUT /api/sessions/<id>/harness`、`POST /api/sessions/compact`；`PUT /api/settings` 支持 `preferences` / `harness` 局部更新。
