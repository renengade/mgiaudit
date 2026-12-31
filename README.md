# mgiaudit

**本地脱敏 · 云端推理 · 本地计算** —— 用云端 LLM 分析敏感 Excel / Word / PDF，原始数据不出本机。

mgiaudit 是一个隐私优先的数据分析 Agent：LLM 只看到脱敏样例、Token 与缩放值，负责理解问题和编写代码；真正的计算在本地原始数据上执行，结果在本机还原。

## 特性

- **隐私边界**：PII 使用一致性 Token，数值 / 日期仅以脱敏形式供模型预览。
- **本地计算**：`code` 模式下模型只写 pandas 代码，本地在真实数据上执行，结果精确可还原。
- **Agent 桌面版 / Web 版**：浏览器 Web 工作台（Docker Compose 部署，无需安装客户端）+ 进程内嵌 `@opencode/sdk` 的 OpenCode Agent 宿主（Node sidecar）+ 本地 Python MCP 数据面，支持多轮会话、MCP 工具与沙盒工作区。
- **多格式**：Excel / CSV、Word、PDF 字段级脱敏；扫描版 PDF 自动 OCR；PDF 红色印章自动整块清除。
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
./mgiaudit-desktop                           # 启动本地桌面版（浏览器访问）
```

### 本地桌面版

`./mgiaudit-desktop` 启动本地后台守护进程并输出访问地址，在浏览器打开即可使用工作台。

#### 本地 CLI 方式（不用 Docker）

首次安装（Linux / WSL / macOS，需要 git、uv、Node.js ≥ 22；Linux/WSL 另需 `bubblewrap`）：

```bash
git clone https://github.com/renengade/mgiaudit.git ~/.mgiaudit
cd ~/.mgiaudit
uv sync --extra dev
(cd sdk-bridge && npm ci --omit=dev)
mkdir -p ~/.local/bin
ln -sf "$(pwd)/mgiaudit" ~/.local/bin/mgiaudit
mgiaudit web
```

- `mgiaudit web` 启动本地 Web 工作台并打印地址，默认尝试打开浏览器；`--no-browser` 不打开浏览器，`--foreground` 前台运行，`--port 8080` 指定端口，`mgiaudit web --quit` 停止后台服务。
- `mgiaudit update` 在本地 git 源码目录执行 `git pull --ff-only`、`uv sync --extra dev`、`sdk-bridge npm ci --omit=dev`，完成后自动重启正在运行的本地 Web 服务；有未提交修改时会拒绝更新以免覆盖。
- 真实 Agent 对话使用官方 `@opencode/sdk` 进程内宿主（`sdk-bridge/`，不再依赖 `opencode` CLI；需要本机 Node.js ≥ 22，首次执行 `cd sdk-bridge && npm install`；可用 `MGIAUDIT_NODE_BIN` 指定 node）。
- Agent 的文件读写与 bash 走会话级沙盒，`sandbox_bash` 依赖 bubblewrap（`sudo apt install bubblewrap`），缺失时拒绝执行。
- 配置目录默认 Windows `%APPDATA%\mgiaudit-desktop`（WSL 后端为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop`），默认工作区 `%USERPROFILE%\Documents\mgiaudit`。
- 后台守护进程：`./mgiaudit-desktop --no-window | --status | --quit`。

### Web 版（Docker Compose，Windows 终端部署）

无需安装 Python 或 Node，Windows 只需要 **Docker Desktop**（Linux 容器模式）。最终部署在 Windows 终端（PowerShell / CMD）完成；WSL 仅用于开发与测试，不需要进入 WSL 操作部署。

#### 一键终端部署（推荐）

前置：本机已安装并启动 Docker Desktop（Windows 使用 Linux 容器模式）或 Docker Engine + Compose v2。脚本无需 Git、Python 或 Node，会下载 `main` 源码到 `~/.mgiaudit-install`（Windows 为 `%USERPROFILE%\.mgiaudit-install`），首次从 `.env.example` 创建 `.env`，随后拉取已发布镜像 `ghcr.io/renengade/mgiaudit:latest` 并启动容器，等待 `/api/health` 就绪后输出访问地址；已有 `.env` 和数据卷不会被覆盖。需要本地修改源码时仍可手动执行 `docker compose up -d --build`。

Windows PowerShell：

```powershell
irm https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.ps1 | iex
```

Linux / macOS：

```bash
curl -fsSL https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.sh | sh
```

脚本不会自动安装 Docker；Docker 不存在或未启动时会输出安装/启动提示。可用环境变量自定义安装目录、仓库或分支/标签：

```powershell
$env:MGIAUDIT_INSTALL_DIR = 'D:\mgiaudit'
$env:MGIAUDIT_REF = 'main'
irm https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.ps1 | iex
```

```bash
export MGIAUDIT_INSTALL_DIR="$HOME/mgiaudit"
export MGIAUDIT_REF=main
curl -fsSL https://cdn.jsdelivr.net/gh/renengade/mgiaudit@83e12b5/scripts/install.sh | sh
```

#### Windows PowerShell 手动部署流程

1. 安装并启动 Docker Desktop（Windows 10/11 x64，启用 Linux 容器 / WSL 2 引擎即可，无需打开 WSL 终端）。确认 Docker 与 Compose 可用：

   ```powershell
   docker version
   docker compose version
   ```

2. 将项目放到 Windows 目录并进入项目根目录（确保 `Dockerfile`、`docker-compose.yml` 在当前目录）：

   ```powershell
   cd D:\mgiaudit   # 替换为实际项目目录，例如 git clone 后的目录
   ```

3. 创建 `.env` 并确认端口，个人本机使用默认值即可：

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   常用配置（可按需修改后保存）：

   ```dotenv
   MGIAUDIT_HTTP_PORT=8080      # 浏览器访问端口，被占用时改成 18080 等
   INSTALL_OCR=true             # 默认包含扫描版 PDF OCR；改为 false 可构建更小的本地镜像
   ```

4. 构建镜像并后台启动三个容器：

   ```powershell
   docker compose up -d --build
   ```

   首次构建会下载 `python` / `node` / `caddy` 基础镜像并安装依赖，保持 Docker Desktop 运行直到完成。

5. 查看状态并打开工作台：

   ```powershell
   docker compose ps
   docker compose logs -f app sandbox   # 查看日志，Ctrl+C 退出日志跟踪
   curl.exe -s http://127.0.0.1:8080/api/health
   Start-Process http://127.0.0.1:8080
   ```

   浏览器访问 `http://127.0.0.1:8080`。局域网其他电脑访问 `http://<本机 IPv4>:8080`（`ipconfig` 查看 IPv4）；如需跨机器访问，在管理员 PowerShell 放行端口：

   ```powershell
   New-NetFirewallRule -DisplayName "MGI Audit 8080" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8080
   ```

   仅在公司可信内网放行；公网/多人使用请加 HTTPS 反向代理与 SSO，见下方安全说明。

6. 数据持久化（不要随意删除卷）：

   - `mgiaudit-data`：配置、密钥、会话、审计、OpenCode SQLite。
   - `mgiaudit-workspace`：上传文件、脱敏副本、还原产物。
   - `docker compose down` 只停止容器并保留卷；`docker compose down -v` 会**删除数据卷**，仅用于彻底重置。
   - Windows 侧日常文件可通过 Web 工作台「文件」页上传/下载；也可以用 `docker compose exec app ls -la /workspace` 查看容器内路径。

7. 日常启停与升级：

   ```powershell
   docker compose stop              # 停止
   docker compose start             # 启动
   docker compose restart app       # 重启应用容器
   docker compose logs --tail=200 app sandbox
   git pull                         # 获取新版本后
   docker compose up -d --build     # 重新构建并热替换
   ```

8. OCR 支持：

   发布镜像 `ghcr.io/renengade/mgiaudit:latest` 和默认本地构建都已启用 OCR，内置 `rapidocr` + `onnxruntime`，扫描版 PDF 可直接自动识别，无需额外配置；`curl` / `irm` 安装使用发布镜像，已包含 OCR。

   如果只需要更小的无 OCR 本地镜像，可在 `.env` 设置 `INSTALL_OCR=false` 后执行 `docker compose up -d --build`。

9. 常见问题：

   - `docker` 无法识别或连接失败：先启动 Docker Desktop，等待右下角鲸鱼图标就绪；不要切到 “Windows containers”，本项目使用 Linux 容器。
   - `port is already allocated`：用 `netstat -ano | findstr :8080` 查找占用进程，或修改 `.env` 的 `MGIAUDIT_HTTP_PORT=18080` 后重新 `docker compose up -d`。
   - 页面打不开：先看 `docker compose ps` 是否三个服务均为 Up，再看 `docker compose logs --tail=200 app proxy sandbox` 与 `/api/health`。
   - 代理/跨机访问：设置 `MGIAUDIT_WEB_PUBLIC_ORIGIN`；HTTPS 场景设置 `MGIAUDIT_WEB_COOKIE_SECURE=1`，并参见 [docs/web.md](docs/web.md)。
   - 资源限制：可在 `.env` 调整 `MGIAUDIT_SANDBOX_MEM`（默认 `2g`）与 `MGIAUDIT_SANDBOX_CPUS`（默认 `2`）。

- 三容器拓扑：`app`（Python 守护进程 + Node SDK）/ `sandbox`（无网络代码与 shell 执行器）/ `proxy`（Caddy）。
- 数据卷：`mgiaudit-data`（配置、密钥、会话、审计、OpenCode SQLite）、`mgiaudit-workspace`（业务文件）、`sandbox-jobs` / `sandbox-workspaces`（受限沙盒通信）。
- 单实例按单用户边界部署；多人使用请每人独立 stack + 反向代理 SSO，或在多用户重构后共享。
- 默认个人模式直接打开无登录页；不要把未加认证的端口暴露到公网。共享/生产部署必须在前置代理终止 HTTPS 并加认证 / SSO，详见 [docs/web.md](docs/web.md)。

#### Linux / macOS（或 WSL 开发环境）

WSL / Linux 仅用于开发与测试；如果要在这些环境临时启动同一套 compose：

```bash
cp .env.example .env
docker compose up -d --build
# 打开 http://<服务器地址>:8080
```

### WPS 插件（Windows：表格 / Word / PDF）

WPS 本地加载项，支持在 WPS 表格 / 文字中打开任务窗格，并按 **表格 / Word / PDF** 三个页签脱敏、还原文件；算法、vault 与还原复用本机 mgiaudit 后台服务，支持随 Windows 登录自动启动，无需先手动打开桌面版。

- 表格：脱敏 `.xlsx` / `.xls`；还原修改后的工作簿需手动选择修改后的文件与对应脱敏副本（均为 `.xlsx`）
- Word：脱敏 `.docx`；支持选择修改后的 `.docx` 与对应脱敏副本还原 Token（`.doc` 需先另存为 `.docx`）
- PDF：脱敏 `.pdf`（扫描页自动 OCR）；支持选择修改后的 `.pdf` 与对应脱敏副本还原 Token（WPS PDF 不支持加载项，PDF 在插件页签中选择文件处理）

**前置条件**

- Windows 10/11 + WPS Office 表格（支持 WPS 加载项，建议 12.1 及以上）
- WSL（Ubuntu）中的本项目目录，且已执行 `uv sync` 安装 `.venv` 依赖
- 若在 Windows 原生项目目录运行，则准备好 Windows `.venv\Scripts\python.exe`

**安装步骤**

1. 保存所有文档并**完全退出 WPS**（包括后台残留的 `et.exe` / `wps.exe`）。
2. 在 WSL 项目根目录执行安装脚本：

   ```bash
   cd /path/to/mgiaudit
   .venv/bin/python scripts/install_wps_addon.py
   ```

   > 若 `.venv` 不存在，先执行 `uv sync`。Windows 原生环境可用 `.\.venv\Scripts\python.exe scripts\install_wps_addon.py`。

3. 脚本会自动：
   - 将插件复制到 `%APPDATA%\kingsoft\wps\jsaddons\mgiaudit_0.1.0\`
   - 生成隐藏启动脚本 `start-backend.vbs` / `start-backend.ps1`（按当前 WSL 发行版与项目路径生成）
   - 在 `%APPDATA%\kingsoft\wps\jsaddons\publish.xml` 中添加 `mgiaudit`（表格）与 `mgiaudit_wps`（文字）条目（保留其它加载项）
   - 写入当前用户登录自启项 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MGIAuditWpsBackend`，登录后自动拉起本地后台服务（无需管理员权限；不需要时可加 `--no-autostart`）
4. 重新打开 WPS 表格 / WPS 文字，顶部出现 **`MGI Audit`** 选项卡，包含 **数据脱敏** 与 **数据还原**；任务窗格顶部可切换 **表格 / Word / PDF** 页签。
5. 首次打开任务窗格若显示未连接，点击“刷新连接”等待登录自启的后台服务就绪；仍失败时查看日志 `%APPDATA%\mgiaudit-desktop\wps-launcher.log`。

Word / PDF / 表格脱敏和还原均为本地文件处理；`.doc` 旧格式不在支持范围。自动启动机制、升级/卸载、排查方法见 [wps-addon/README.md](wps-addon/README.md)。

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
| `mgiaudit mask <xlsx> --policy p.yaml` | 按策略脱敏另存副本（Word/PDF 请用桌面版或 WPS 插件） |
| `mgiaudit interactive <xlsx>` | 交互逐列选策略，确认后脱敏 |
| `mgiaudit vault dump\|unmask` | 解密导出 vault / 还原报告 Token |
| `mgiaudit selftest\|test\|sample` | 离线自检 / 一致性测试 / 生成演示数据 |

支持 `.xlsx` / `.xls` / `.csv` / `.docx` / `.pdf`；`.xls` 自动转为 `.xlsx`，`.doc` 请先另存为 `.docx`。Word / PDF 按字段替换为一致性 Token 或 `▇` 打码；PDF 有文本层的页面直接解析，扫描页才走 OCR（`MGIAUDIT_OCR_PYTHON` 指定 OCR 环境）；PDF 红色印章/签章自动整块擦除（不可逆），蓝/黑章可在桌面端手动补充矩形区域。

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
- LLM 生成代码在独立沙箱执行：Linux/WSL 用 bubblewrap（无网络、隐藏敏感目录），Windows 原生用 AppContainer + Job Object（无网络 capability、仅临时目录可写，不可用时 fail-closed）；`strict_literals` 为第二道防线；生产建议叠加容器 / seccomp。
- 单元格与列名可能含提示注入，已用随机 `<DATA_xxx>` 标签包裹，但无法 100% 防御。

## 文档

- [docs/web.md](docs/web.md) — Web 工作台、Docker Compose 部署、认证与容器沙盒
- [docs/agent.md](docs/agent.md) — OpenCode Agent 核心、MCP 工具、沙盒与 Harness
- [wps-addon/README.md](wps-addon/README.md) — WPS 表格插件安装、自动启动与使用说明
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
├── deploy/              # Web 部署代理配置（Caddyfile）
├── Dockerfile           # Web 部署镜像
├── docker-compose.yml   # app + sandbox + proxy 编排
├── wps-addon/           # WPS 表格加载项（ribbon、任务窗格与启动脚本）
├── scripts/             # 安装脚本（install.sh / install.ps1 / install_wps_addon.py）
├── src/mgiaudit/        # Python 包：cli / agent / masker / executor / mcp_server / harness / desktop（含 web/ SPA）...
├── rules.py             # 业务规则（用户编辑，LLM 只见签名）
├── config.yaml          # 脱敏 / 参数 / 执行配置
├── docs/                # Agent 与桌面端详细文档
├── tests/               # 单元 / 一致性 / 桌面后端测试
└── data/ output/ .keys/ # 生成物（已 gitignore，勿外发）
```
