# 桌面版

Rune 原生 GPU 客户端 + 进程内嵌 `@opencode/sdk` 的 OpenCode Agent 宿主 + 本地 Python 守护进程。启动脚本自动拉起守护进程。

## 界面

桌面壳参考 OpenCode Rune 桌面版（`apps/desktop/src/shell`、`features/settings`）实现，保留 mgiaudit 品牌与核心工作流：

- **顶部栏（OpenCode Rune 布局）**：左侧侧栏开关、应用菜单（九宫格）、命令面板搜索；`MGIAUDIT` 字标；中间标签栏（`新建对话` / `数据脱敏` / `数据还原` / `文件与下载`，打开设置时追加 `设置` 标签）与 `+` 新建对话；右侧 Windows 11 风格最小化 / 最大化还原 / 关闭按钮（F11 全屏）。
- **左侧栏**：`MGIADIT AGENT · LOCAL` 头部；**核心功能**菜单（新建对话 / 数据脱敏 / 数据还原 / 文件与下载）；**会话**列表（新建、切换、归档/已归档、恢复与确认删除）；底部固定 `设置` 入口。侧栏可收起为图标窄栏。
- **命令面板 / 应用菜单**：点击顶部搜索图标或按 `Ctrl/⌘+K` 打开命令面板，可搜索并跳转全部核心功能与设置页，`↑↓` 选择、`Enter` 执行、`Esc` 关闭；应用菜单提供核心功能、设置、主题切换与关于的快捷入口。
- **首页**：3D 点阵 `MGIAUDIT` 字标、输入框、本地工作区行与三个快捷功能卡片（数据脱敏 / 数据还原 / 文件与下载）。
- **对话**：`@` 引用当前目录文件（仅 Windows 下载 / 桌面 / 文档等 Windows 目录，其次当前工作区），`/` 命令面板（`/mask`、`/restore`、`/analyze`、`/files`、`/policy`、`/audit`、`/model`、`/workspace`、`/prefs`、`/skill`、`/compact`、`/context`、`/clear`、`/help`）。
- **会话**：按应用数据目录（`%APPDATA%\mgiaudit-desktop\workspaces\<工作区哈希>\sessions\`）持久化；支持切换与归档（底部“已归档”可恢复或永久删除）；每会话独立草稿。
- **输入**：自动增高（2–16 行）、↑/↓ 历史召回、生成中排队、停止 / 失败恢复草稿、附件去重、`+` 添加附件。
- **模型与审批弹层**：输入框工具条的模型按钮直接弹出模型列表（读取当前 OpenAI 兼容接口的 `/models`，支持关键词筛选）与思考强度（默认/最低/低/中/高），选择后立即保存，不再跳转设置页；旁边“审批”下拉可选择始终询问 / 自动批准（推荐）/ 完全自动（仍受沙盒与受控导出边界约束），需要确认时弹出审批卡片（批准一次 / 拒绝）。
- **分析方式**：始终在本机自动脱敏后再交给模型分析，无需选择模式；不添加文件也可直接提问；不生成 `*_分析报告_*.xlsx`，分析不再额外保存脱敏副本（需要脱敏副本请使用“数据脱敏”页）。
- **脱敏 / 还原**：Excel 逐列策略切换；Word / PDF 字段级脱敏（Token / `▇` 打码，扫描页 OCR）；PDF 自动检测并整块清除红色印章/签章（不可逆），支持手动补充印章框；进度卡片支持暂停 / 继续 / 取消。还原支持历史记录一键还原，或选择其他处理过的 `.xlsx` 自动匹配 vault。
- **文件**：浏览工作区根目录及子目录中的文件（自动隐藏 `.mgiaudit` 等隐藏目录），每行 `...` 支持打开位置、复制路径、重命名、删除（仅限工作区内的非隐藏文件）。工作区只存放用户文件与生成结果（脱敏 / 还原文件直接写入工作区根目录）；密钥、vault、会话与审计日志保存在应用数据目录 `%APPDATA%\mgiaudit-desktop\workspaces\<工作区哈希>\`，旧版工作区内的 `uploads/downloads/keys/runs/sessions/reports/analysis` 会在首次加载时自动迁移并去重。
- **其他**：Windows 风格标题栏、F11 全屏、点击工作区行直接切换目录、后台启动（关闭终端不结束窗口，Linux/WSL 启动日志 `~/.local/state/mgiaudit-desktop/rune-desktop.log`）。
- **应用内文件选择器**：不依赖 XDG desktop portal，仅浏览 Windows 目录；快捷入口按部署机器实际磁盘动态生成（扫描实际挂载的 Windows 盘符，显示对应 `X 盘` 快捷按钮）并提供 Windows 主目录（以及非文件夹选择时的当前工作区与上传缓存），可直接输入 Windows 路径跳转并浏览任意盘符下的文件夹；WSL 构建同样仅保留实际挂载的 Windows 盘符，路径统一显示为 `C:\Users\...` 形式。选择工作区文件夹时，当前目录内的文件（`.xlsx`、`.md`、`.txt` 等）也会与子文件夹一同展示（文件非可选项，仅用于查看目录内容），点击子文件夹进入、点击“选择此文件夹”确认。

## 设置

设置页采用 OpenCode Rune 风格的全屏双栏布局（替换主面板）：左栏为 `← 返回应用`、搜索框与分组导航（**偏好**：外观 / 输入与会话 / Agent Harness；**Agent 与服务**：LLM API 连接 / 本地工作区 / 脱敏与还原日志；**关于**：关于 MGIAdit），右栏为当前页面标题、说明与卡片，支持设置项搜索过滤。

- **本地工作区**：文件夹选择器修改（仅浏览 Windows 目录，支持直接输入 `C:\Users\...`）；默认工作区 `%USERPROFILE%\Documents\mgiaudit`（WSL 映射为 `/mnt/c/Users/<用户>/Documents/mgiaudit`）。
- **配置目录**：`%APPDATA%\mgiaudit-desktop\`（WSL 下写到 Windows 侧 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/`），旧版 `~/.config/mgiaudit-desktop/settings.json` 在新路径无配置时自动迁移。
- **LLM API 连接**：Base URL / 模型 / API Key / 思考强度（默认 / 关闭思考 / 最低 / 低 / 中 / 高 / 极高 → `reasoning_effort`）；默认 OpenCode Go 预设，内置 DeepSeek / GLM / Kimi / Qwen；先“测试连接”再保存。
- **外观**：中文 / English、OpenCode Dark（默认，中性暗色 OpenCode Rune 风格 + mgiaudit 绿强调）/ Light（浅色）/ Everforest Dark、界面缩放 80%–150%、字号 11–20 pt、Inter / IBM Plex Mono。
- **输入与会话**：发送键（Enter / Ctrl+Enter）、自动增高上限、历史召回、排队、失败恢复草稿、结果预览行数。
- **Agent Harness**：预设与字段见 [agent.md](agent.md)。
- **脱敏与还原日志**：仅展示事件元数据（文件名、时间、统计），不含原始值。
- **关于 MGIAdit**：MGIADIT 字标、版本、Agent 核心、隐私边界、核心能力、沙盒隔离、当前工作区与项目仓库。

所有设置保存到 `settings.json`（0600）并立即生效；旧版本已保存的主题/字号/缩放保持不变，可在“外观 → 恢复默认”切回 OpenCode Dark 默认外观。

## 构建与运行

见 [rune-desktop/README.md](../rune-desktop/README.md)。
