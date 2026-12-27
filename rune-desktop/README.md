# rune-desktop

mgiaudit 的原生桌面端，基于 [Rune](https://github.com/anomalyco/rune) GPU UI 框架（Rust），内嵌 OpenCode Rune `session-view` 时间线组件。

- Rune 依赖固定在 `d1bc8097`（与 OpenCode Rune 对齐）；OpenCode Rune crates 固定 rev `015fd913`。
- 界面：OpenCode Rune 风格桌面壳（顶部应用菜单 / 命令面板 `Ctrl+K` / 标签栏 + 左侧核心功能菜单与会话列表 + 全屏分组设置页 + 关于页）、OpenCode Dark（默认）/ Light / Everforest 主题、Windows 风格标题栏、会话时间线、`@` / `/` 联想、进度卡片、3D 点阵字标。
- 功能与设置见 [docs/desktop.md](../docs/desktop.md)；Agent 架构见 [docs/agent.md](../docs/agent.md)。

## 运行

```bash
./mgiaudit-rune-desktop          # 首次自动构建 release 并后台启动
cargo build --release --manifest-path rune-desktop/Cargo.toml
MGIAUDIT_RUNE_FOREGROUND=1 ./mgiaudit-rune-desktop   # 前台调试
MGIAUDIT_RUNE_DEBUG=1 ./mgiaudit-rune-desktop        # 使用 debug 构建（含 --snap 等工具）
```

- 默认以 `setsid` + `nohup` 后台启动并立即返回，日志在 `~/.local/state/mgiaudit-desktop/rune-desktop.log`。
- 无头截图需 debug 构建：`./rune-desktop/target/debug/mgiaudit-rune-desktop --snap /tmp/mgiaudit-rune.png`。
- Linux / WSL 需要 `libxkbcommon0`、`libwayland-client0` 与中文字体（如 `noto-fonts-cjk`）。无 root 环境可把 `libxkbcommon.so*` 与 xkeyboard-config 放到 `~/.local/share/mgiaudit-desktop/runtime/{lib,xkb}`，启动脚本会自动注入 `LD_LIBRARY_PATH` 与 `XKB_CONFIG_ROOT`。

## 环境变量

| 变量 | 说明 |
|---|---|
| `MGIAUDIT_PROJECT_ROOT` | 项目根目录（默认从 cwd / 可执行文件自动探测） |
| `MGIAUDIT_PYTHON` | 启动守护进程使用的 Python |
| `MGIAUDIT_DESKTOP_URL` | 连接已运行的守护进程 |
| `MGIAUDIT_PICKER_DIR` | 应用内文件选择器初始目录 |
| `MGIAUDIT_RUNE_FOREGROUND=1` | 前台运行，不后台脱离 |
| `MGIAUDIT_RUNE_DEBUG=1` | 使用 / 构建 debug 二进制 |
| `MGIAUDIT_NODE_BIN` | Node.js（≥22）路径（后端 SDK 宿主使用） |

Windows 原生构建见 [WINDOWS.md](../WINDOWS.md)（GitHub Actions 在 `v*` tag 时构建并发布 `mgiaudit-rune-desktop-windows-x64.zip`）。
