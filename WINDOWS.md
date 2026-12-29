# Windows 原生桌面版

发布包提供 `mgiaudit-rune-desktop.exe`（x64）：Rune / OpenCode Rune `session-view` 原生客户端，直接使用 Windows 中文输入法。界面只负责交互；脱敏、vault、OCR、还原与会话仍由 Python 守护进程负责，真实模型对话由进程内嵌官方 `@opencode/sdk` 的 OpenCode Agent 宿主执行。

## 方式 1：连接 WSL 后端（推荐）

1. 在 WSL 项目目录启动后端并查看地址：

   ```bash
   ./mgiaudit-desktop --no-window
   ./mgiaudit-desktop --status   # 或查看 %APPDATA%\mgiaudit-desktop\daemon.json 的 url
   # WSL 下配置文件位于 /mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/daemon.json
   ```

2. 在 Windows PowerShell 设置地址并启动客户端：

   ```powershell
   $env:MGIAUDIT_DESKTOP_URL = "http://127.0.0.1:<端口>"
   .\mgiaudit-rune-desktop.exe
   ```

   WSL2 默认启用 localhost 转发；无法连接时检查端口转发 / 防火墙。

3. 需要 Node.js ≥ 22 与 `sdk-bridge` 依赖（首次 `cd sdk-bridge && npm install`）。WSL 后端安装 bubblewrap（`sudo apt install bubblewrap`）以支持 `sandbox_bash`；缺失时沙盒命令会 fail-closed 拒绝执行。

## 方式 2：Windows 本地 Python 后端

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\mgiaudit-rune-desktop.exe
```

客户端会自动查找当前目录 / 可执行文件上层的 `pyproject.toml` 与 `.venv\Scripts\python.exe`，启动 `mgiaudit.desktop --no-window`。

- Windows 原生 `run_code` 使用 **AppContainer + Job Object**（无网络 capability、仅临时目录可写、内存/进程数/超时受限）；AppContainer 不可用时拒绝执行，不回退宿主进程。
- Windows 原生不提供 `sandbox_bash`（fail-closed）；文件读写仍使用跨平台的 `sandbox_list/read/write/export`，路径校验拒绝 `..`、ADS（`:`）、保留设备名、非法字符与符号链接逃逸。

## 默认目录（Windows 优先）

- **配置目录**：`%APPDATA%\mgiaudit-desktop\`（`C:\Users\<用户>\AppData\Roaming\mgiaudit-desktop\`），保存 `settings.json`、`daemon.json`、OpenCode sidecar 配置（`opencode/`）与沙盒工作区（`sandbox/`）。即使后端运行在 WSL 中也会写到 Windows 侧 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/`；旧版 `~/.config/mgiaudit-desktop/settings.json` 在新路径无配置时自动迁移。
- **默认工作区**：`%USERPROFILE%\Documents\mgiaudit`（WSL 映射为 `/mnt/c/Users/<用户>/Documents/mgiaudit`），上传、下载、脱敏副本、还原文件、vault、会话与日志都在这里。

## 环境变量

| 变量 | 说明 |
|---|---|
| `MGIAUDIT_DESKTOP_URL` | 连接已运行的 Python 后端（如 WSL daemon） |
| `MGIAUDIT_PROJECT_ROOT` | Windows 本地项目根目录 |
| `MGIAUDIT_PYTHON` | Windows 本地 Python 解释器 |
| `MGIAUDIT_DESKTOP_HOME` | 显式覆盖设置 / daemon 元数据目录（默认 `%APPDATA%\mgiaudit-desktop`） |
| `MGIAUDIT_NODE_BIN` | Node.js（≥22）路径（后端 SDK 宿主使用） |

## 文件选择

文件 / 文件夹选择器**只浏览 Windows 目录**：快捷入口根据部署电脑实际磁盘动态生成（Windows 原生构建扫描可访问的盘符；WSL 后端解析 `/proc/mounts` 中实际挂载的 Windows 盘符，不会把仅存在空目录的 `/mnt/x` 误判为磁盘），显示为 `C 盘`、`D 盘` 等实际盘符按钮以及 Windows 主目录（非文件夹选择时还包含工作区 / 上传缓存）；不显示 Linux 主目录或 `/` 根目录，也不再提供 Win 下载 / Win 文档快捷入口。点击盘符即可浏览该盘下任意文件夹，路径栏显示并接受 `C:\Users\...`、`D:`、`D:\folder` 等 Windows 路径。选择工作区文件夹时，当前目录下的文件（xlsx / md / txt 等）也会与子目录一起显示（文件仅展示、不可选，点击子目录进入，点击“选择此文件夹”确定）。文件内容通过本地 HTTP 上传后端处理。
