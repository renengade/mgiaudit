# mgiaudit Windows 原生桌面版

本发布包包含 `mgiaudit-rune-desktop.exe`：基于 Rune / OpenCode Rune `session-view` 的
**Windows 原生桌面客户端**（x64）。与 WSLg 里的 Linux 构建不同，它在 Windows 侧直接运行，
因此使用 Windows 原生中文输入法（微软拼音等）的候选框、preedit 与提交事件可正常工作。

## 后端说明

桌面客户端只负责界面与本地交互；脱敏 / vault / OCR / 还原 / 会话存储仍由 mgiaudit 的
Python 守护进程负责，真实模型对话由隔离的 OpenCode agent sidecar 执行。支持两种后端连接方式：

### 方式 1：连接 WSL 中的 mgiaudit 后端（当前开发机推荐）

1. 在 WSL 中进入项目目录并确保后端已启动：

   ```bash
   cd /home/jianglinlin/projects/mgiaudit
   ./mgiaudit-desktop --no-window
   ./mgiaudit-desktop --status   # 查看 url / port
   ```

   也可以直接查看 `%APPDATA%\mgiaudit-desktop\daemon.json`（WSL 下为
   `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/daemon.json`）中的 `"url"`。
2. 在 Windows PowerShell 中设置后端地址并启动原生客户端：

   ```powershell
   $env:MGIAUDIT_DESKTOP_URL = "http://127.0.0.1:<端口>"
   .\mgiaudit-rune-desktop.exe
   ```

   也可以在“系统环境变量”或快捷方式中设置 `MGIAUDIT_DESKTOP_URL`。
   WSL2 默认启用 localhost 转发；若无法连接，请在 WSL 中确认端口和防火墙/转发设置。
3. 真实模型对话需要 OpenCode CLI（后端所在环境中安装 `opencode` v2+），或在 mgiaudit
   设置中配置好 LLM API Key。离线 Mock 仅用于测试/离线演示。Agent 的读写与 bash 通过会话沙盒
   工作区执行：连接 WSL daemon 时请在 WSL 中安装 `bubblewrap`（`sudo apt install bubblewrap`）；
   若直接使用 Windows 本地 Python 后端，`sandbox_bash` 因缺少 `bwrap` 会 fail-closed 拒绝执行，
   读取/写入仍仅限会话沙盒工作区。

### 方式 2：Windows 本地 Python 后端

如果 Windows 侧也有本项目 checkout 和 Python 环境：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\mgiaudit-rune-desktop.exe
```

客户端会自动查找当前目录/可执行文件上层的 `pyproject.toml` 与 `.venv\Scripts\python.exe`，
启动 `mgiaudit.desktop --no-window`；也可用 `MGIAUDIT_PROJECT_ROOT` / `MGIAUDIT_PYTHON`
指定项目目录与解释器。

## 默认目录（Windows 优先）

- **配置目录**：`%APPDATA%\mgiaudit-desktop\`（即 `C:\Users\<用户>\AppData\Roaming\mgiaudit-desktop\`），
  保存 `settings.json`、`daemon.json`、`daemon.log`、OpenCode sidecar 配置（`opencode/`）与 Agent 沙盒
  工作区（`sandbox/`）。即使后端运行在 WSL 中，也会写到 Windows 侧
  `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/`，而不是 WSL 的 `~/.config`。
  旧版 WSL 路径 `~/.config/mgiaudit-desktop/settings.json` 存在且新路径没有配置时会自动复制迁移。
- **默认工作区**：`%USERPROFILE%\Documents\mgiaudit`（`C:\Users\<用户>\Documents\mgiaudit`），WSL 后端
  映射为 `/mnt/c/Users/<用户>/Documents/mgiaudit`；上传、下载、脱敏副本、还原文件、vault、会话与日志都在
  这里。工作区输入框显示并接受 `C:\Users\...` 路径，WSL 下会自动转换。
- **提示**：WSL 后端下载/写入 Windows 文件系统（`/mnt/c`）后，文件可直接在 Windows 资源管理器中查看；
  如使用原生 Windows Python 后端，则直接使用 `%APPDATA%` / `%USERPROFILE%\Documents`。

## 环境变量

- `MGIAUDIT_DESKTOP_URL`：直接连接已运行的 Python 后端（如 WSL 中的 daemon）。
- `MGIAUDIT_PROJECT_ROOT`：Windows 本地项目根目录。
- `MGIAUDIT_PYTHON`：Windows 本地 Python 解释器路径。
- `MGIAUDIT_DESKTOP_HOME`：显式覆盖设置/daemon 元数据目录（默认 `%APPDATA%\mgiaudit-desktop`）。
- `MGIAUDIT_OPENCODE_BIN`：OpenCode CLI 可执行文件路径（后端启动 OpenCode agent 时使用）。

## 文件选择

桌面客户端的文件/文件夹选择器**只浏览 Windows 目录**：快捷入口为 Windows 下载 / 桌面 / 文档 /
OneDrive / Windows 主目录（以及工作区/上传缓存），不再显示 Linux 主目录或 `/` 根目录；在 WSL 构建中
同样限制在 Windows 盘符（`/mnt/c`、`/mnt/d` 等），路径栏以 `C:\Users\...` 形式显示并接受直接输入
Windows 路径。文件内容通过本地 HTTP 上传给后端处理。脱敏、还原、下载和日志仍保存在后端工作区目录中。
