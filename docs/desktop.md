# 桌面版

Rune 原生 GPU 客户端 + 本地 Python 守护进程 + OpenCode Agent sidecar。启动脚本自动拉起守护进程。

## 界面

- **侧栏**：新建 / 脱敏 / 还原；设置固定在底部。
- **对话**：`@` 引用当前目录文件（仅 Windows 下载 / 桌面 / 文档等 Windows 目录，其次当前工作区），`/` 命令面板（`/mask`、`/restore`、`/analyze`、`/files`、`/policy`、`/audit`、`/model`、`/workspace`、`/prefs`、`/skill`、`/compact`、`/context`、`/clear`、`/help`）。
- **会话**：按工作区 `sessions/` 持久化；支持切换与归档（底部“已归档”可恢复或永久删除）；每会话独立草稿。
- **输入**：自动增高（2–16 行）、↑/↓ 历史召回、生成中排队、停止 / 失败恢复草稿、附件去重、`+` 添加附件。
- **分析方式**：默认“直接分析”（适合已脱敏文件，不额外保存脱敏副本）；可切换“先脱敏 · 再分析”（额外保存脱敏副本到 `downloads/`）。不添加文件也可直接提问；不生成 `*_分析报告_*.xlsx`。
- **脱敏 / 还原**：Excel 逐列策略切换；Word / PDF 字段级脱敏（Token / `▇` 打码，扫描页 OCR）；进度卡片支持暂停 / 继续 / 取消。还原支持历史记录一键还原，或选择其他处理过的 `.xlsx` 自动匹配 vault。
- **下载**：浏览工作区文件，每行 `...` 支持打开位置、复制路径、重命名、删除（仅限 `uploads/` 与 `downloads/`）。
- **其他**：Windows 风格标题栏、F11 全屏、点击工作区行直接切换目录、后台启动（关闭终端不结束窗口，Linux/WSL 启动日志 `~/.local/state/mgiaudit-desktop/rune-desktop.log`）。
- **应用内文件选择器**：不依赖 XDG desktop portal，仅浏览 Windows 目录；快捷入口按部署机器实际磁盘动态生成（扫描实际挂载的 Windows 盘符，显示对应 `X 盘` 快捷按钮）并提供 Windows 主目录（以及非文件夹选择时的当前工作区与上传缓存），可直接输入 Windows 路径跳转并浏览任意盘符下的文件夹；WSL 构建同样仅保留实际挂载的 Windows 盘符，路径统一显示为 `C:\Users\...` 形式。选择工作区文件夹时，当前目录内的文件（`.xlsx`、`.md`、`.txt` 等）也会与子文件夹一同展示（文件非可选项，仅用于查看目录内容），点击子文件夹进入、点击“选择此文件夹”确认。

## 设置

- **本地工作区**：文件夹选择器修改（仅浏览 Windows 目录，支持直接输入 `C:\Users\...`）；默认工作区 `%USERPROFILE%\Documents\mgiaudit`（WSL 映射为 `/mnt/c/Users/<用户>/Documents/mgiaudit`）。
- **配置目录**：`%APPDATA%\mgiaudit-desktop\`（WSL 下写到 Windows 侧 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/`），旧版 `~/.config/mgiaudit-desktop/settings.json` 在新路径无配置时自动迁移。
- **LLM API 连接**：Base URL / 模型 / API Key / 思考强度（默认 / 最低 / 低 / 中 / 高 → `reasoning_effort`）；默认 OpenCode Go 预设，内置 DeepSeek / GLM / Kimi / Qwen；先“测试连接”再保存。
- **偏好设置**：
  - 外观：中文 / English、Everforest Dark / OpenCode Dark / Light、界面缩放 80%–150%、字号 11–20 pt、Inter / IBM Plex Mono。
  - 输入与会话：发送键（Enter / Ctrl+Enter）、自动增高上限、历史召回、排队、失败恢复草稿、结果预览行数。
  - Agent Harness：预设与字段见 [agent.md](agent.md)。
- **脱敏与还原日志**：仅展示事件元数据（文件名、时间、统计），不含原始值。

所有设置保存到 `settings.json`（0600）并立即生效。

## 构建与运行

见 [rune-desktop/README.md](../rune-desktop/README.md)。
