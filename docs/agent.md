# Agent 架构

桌面版的真实模型请求统一由隔离的 OpenCode Agent 执行；本地 Python 守护进程负责数据、沙盒、会话与结果还原。

## 运行方式

- 守护进程启动 / 复用隔离的 `opencode serve` sidecar（独立 HOME / XDG / 配置 / SQLite / 随机端口与密码，位于 `%APPDATA%\mgiaudit-desktop\opencode\`；WSL 下为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/opencode/`）。
- 需要 OpenCode v2+ CLI（`opencode` 或 `MGIAUDIT_OPENCODE_BIN`）；启动时通过 `/api/info` 校验版本。
- MCP 工具清单或提示词变化会改变配置指纹，自动重启 sidecar。
- 仅保留显式 `mock` 离线夹具（测试 / 演示，不调用模型），没有其他 Agent 后端或切换开关。

## 专用 Agent 与 MCP 工具

OpenCode 侧使用 primary agent `mgiaudit`：权限先 `*` deny，再只允许 `mgiaudit_*`；不开放原生 read / edit / shell / write / webfetch / websearch / subagent。

本地 MCP stdio 服务：`src/mgiaudit/mcp_server.py`（`codemode: false`）。

| 工具 | 作用 |
|---|---|
| `list_datasets` / `inspect_dataset` | 列出数据集、返回脱敏 schema / 样例 / 统计 |
| `run_code` | 在脱敏执行帧上运行 pandas 代码，本地按 vault 还原结果表 |
| `sandbox_list` / `sandbox_read` / `sandbox_write` | 读写当前会话 `/workspace` 内的文件 |
| `sandbox_bash` | 通过 bubblewrap 在沙盒内执行 bash |

## 沙盒

- 每个 OpenCode 会话独立工作区：`%APPDATA%\mgiaudit-desktop\sandbox\<会话哈希>\workspace\`（WSL 下为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/sandbox/...`；沙盒内为 `/workspace`）。
- 读写仅接受 `/workspace` 内相对路径，拒绝绝对路径、`..` 穿越与符号链接逃逸。
- `sandbox_bash`：bubblewrap `--unshare-net/pid/ipc/uts`、只读宿主根、tmpfs 遮蔽 home / 配置 / 项目 / 凭据目录、仅 `/workspace` 与私有 `/tmp` 可写、`--clearenv`、超时默认 60s（最大 300s）、输出上限。
- 未找到 `bwrap` 时直接拒绝执行（fail closed），不回退宿主 shell。所有沙盒操作串行执行，删除会话时清理工作区。

## 数据流与隐私

- 上传文件始终留在本地守护进程（`src/mgiaudit/agent_datasets.py`）。
- `inspect_dataset` 只返回脱敏信息；`run_code` 在脱敏帧执行，只把脱敏 / 缩放后的结果预览返回模型。
- 问题文本先经过 `scrub_text` 脱敏；原文件名 / 路径与原始 PII 不进入云端 prompt。
- 最终回答与结果预览在本地还原 Token / 数值后展示。

## 会话

- mgiaudit 会话保存 `opencode_session_id`，复用 OpenCode 多轮上下文。
- 取消时调用 OpenCode interrupt；OpenCode 会话失效时自动重建并清理旧数据集 / 沙盒。
- 删除会话同步清理 OpenCode 会话、数据集与沙盒工作区。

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
