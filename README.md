# mgiaudit：Excel 本地脱敏 + 云端 LLM 分析

本地脱敏 → 云端 LLM 只看到 Token 与缩放值 → **本地在原始数据上执行** → 本地还原出报告。

> 大模型要做计算就必须看到数据，而隐私数据不能出本地。mgiaudit 的取舍是：
> **LLM 负责理解和写代码，真正的计算在本地跑**——数值/日期在原始值上计算，
> PII 列用一致性 Token 分组计数，文本列按脱敏形态执行。

## 安装

```bash
uv sync --extra dev          # 首次安装（Python ≥ 3.12，uv 自动装依赖并构建包）
ln -sf "$(pwd)/mgiaudit" ~/.local/bin/mgiaudit   # 挂到 PATH（可选）
mgiaudit version             # 任意目录运行
```

## 桌面版（Rune 原生桌面 + 本地 Python 守护进程）

> **Windows 原生构建**：仓库提供 GitHub Actions 工作流
> `.github/workflows/windows-release.yml`，推送 `v*` tag（或手动 workflow_dispatch）会在
> `windows-latest` 上编译 `mgiaudit-rune-desktop.exe` 并发布到 GitHub Release
> （`mgiaudit-rune-desktop-windows-x64.zip`）。Windows 原生 exe 可直接使用 Windows 中文输入法；
> 后端可连接 WSL 中的 daemon（`MGIAUDIT_DESKTOP_URL`）或 Windows 本地 Python 环境，使用说明见
> [`WINDOWS.md`](WINDOWS.md)。

桌面版基于 **Rune 原生 GPU UI 框架**（[anomalyco/rune](https://github.com/anomalyco/rune)，
Rust，`rune` 依赖固定在 `d1bc8097`，与 OpenCode Rune 对齐）构建，并内嵌 OpenCode Rune 的
`session-view` / `opencode-kit` 会话时间线组件（rev `015fd913`）；真实模型对话由隔离的 OpenCode
server sidecar + 专用 `mgiaudit` agent/MCP 工具执行多步分析，本地 Python 守护进程负责脱敏 / vault /
OCR / 审计 / 会话存储与结果还原。首次启动会自动拉起守护进程；真实 Agent 模式还需要系统已安装
OpenCode v2+ CLI（`opencode`，`MGIAUDIT_OPENCODE_BIN` 可指定路径）；Agent 的文件读写与 bash
走会话级沙盒工作区，`sandbox_bash` 需要 bubblewrap（Debian/Ubuntu: `sudo apt install bubblewrap`，
缺失时拒绝执行而不是回退宿主 shell；Windows 原生后端请连接 WSL 中的 daemon 以获得完整沙盒能力）；
构建原生端时需要 cargo 拉取上述 git 依赖。

```bash
# 首次会自动构建原生 Rune 可执行文件（依赖 Rust 工具链；Linux/WSL 需 libxkbcommon0 libwayland-client0）
./mgiaudit-rune-desktop      # 原生 Rune 桌面（等价于无参数 ./mgiaudit-desktop）
# 默认后台启动并立即返回：关闭终端不会结束桌面窗口，日志在 ~/.local/state/mgiaudit-desktop/rune-desktop.log
# 启动脚本默认优先使用 release 优化版（首次运行自动构建 release，界面更流畅）：
cargo build --release --manifest-path rune-desktop/Cargo.toml
# 调试/无头截图（需要 debug 版工具链，release 版不包含 snapshot 工具）：
cargo build --manifest-path rune-desktop/Cargo.toml
./rune-desktop/target/debug/mgiaudit-rune-desktop --snap /tmp/mgiaudit-rune.png
MGIAUDIT_RUNE_FOREGROUND=1 ./mgiaudit-rune-desktop
```

> **WSL / 无 root 环境缺少 `libxkbcommon`**：安装 `libxkbcommon`（Arch: `sudo pacman -S libxkbcommon`；
> Ubuntu/Debian: `sudo apt install libxkbcommon0 libxkbcommon-x11-0`，并确保有 `xkeyboard-config`/`xkb-data`）
> 后窗口才能创建键盘输入；中文字体可安装 `noto-fonts-cjk`，或把字体放入 `~/.local/share/fonts` 后运行
> `fc-cache -f`。若无法使用 root，可把 `libxkbcommon.so*` 解包到
> `~/.local/share/mgiaudit-desktop/runtime/lib/`、把 xkeyboard-config 数据放到同目录 `runtime/xkb/`，
> `mgiaudit-rune-desktop` 会自动注入 `LD_LIBRARY_PATH` 与 `XKB_CONFIG_ROOT`。

原生版功能：
- **新建 / LLM 对话**：侧栏精简为 **新建 / 脱敏 / 还原** 三个模块（设置固定入口在侧栏底部）。
  `@` 列出当前目录文件（仅 Windows 下载 / 桌面 / 文档等 Windows 目录，其次当前工作区）并引用，
  `/` 调出命令面板（`/mask`、`/restore`、`/analyze`、`/files`、`/policy`、`/audit`、`/model`、
  `/workspace`、`/prefs`、`/clear`、`/help`）；通过 `/` 命令跳转到脱敏、还原、下载或设置页后，点击主区域标题栏左侧的“返回”按钮或按 `Esc` 会回到原来的对话/输入页并保留当前会话与草稿。支持点击 `+` 添加附件。**会话按 OpenCode / Pi 方式管理**：
  每次发送自动创建或续写会话（标题取自首条问题），完整保留多轮用户/助手消息与附件并持久化到
  当前工作区的 `sessions/`；侧栏“会话”可切换历史会话、归档会话或新建会话，归档会话在底部“已归档”折叠区中可恢复或确认永久删除（默认操作不再直接删除）
  对话页按时间线展示消息气泡、
  结果预览与底部固定输入框。**不添加文件也可以直接提问**；添加文件时模型基于输入文件与用户问题直接
  输出回答和还原后的结果预览，**不会生成或保存 `xxx_分析报告_*.xlsx`**。输入框默认**直接分析**当前文件
  （适合已经脱敏过的文件，不预先生成新的脱敏副本），需要时可点击方式按钮切换为“先脱敏 · 再分析”；
  无论哪种方式，调用模型前仍会在本机脱敏，结果按 vault 在本机还原。仅“先脱敏 · 再分析”模式会额外把
  脱敏副本保存到设置的工作区 `downloads/`。
- **OpenCode Rune 时间线、输入框与会话运行逻辑（路线 B）**：`rune-desktop` 已将 Rune 升级到
  `d1bc8097` 并内嵌 OpenCode Rune `session-view`（rev `015fd913`）与 `opencode-kit`；会话消息转换为
  `Transcript` 后通过 `session_view::read_only` 渲染 OpenCode 原生虚拟化时间线（Markdown、表格、代码块、
  用户附件芯片、复制/折叠/滚动与主题叠加层）。`rune-desktop/src/session_runtime.rs` 实现提示词历史
  （↑/↓ 召回并恢复未发送草稿）、自动增高输入框（`auto_grow`，2–16 行上限后内部滚动，Enter 或
  Ctrl/⌘+Enter 发送可切换）、`@`/`/` 联想与附件去重；发送后立即插入用户消息、工作状态行与停止按钮，
  生成中继续发送进入排队条（可单项移除或清空，当前完成后自动发送）；支持 `Esc` / `Ctrl+G`、停止按钮与
  进度卡片取消；取消或失败会把问题放回输入框（失败时撤回历史项），切换会话保存/恢复各自的未发送草稿。
  结果预览、脱敏副本、错误提示、provider 元信息、工具调用摘要（`工具：mgiaudit_run_code ×n`）与
  Harness 摘要转为 Markdown 渲染在回复中。
- **OpenCode Agent 核心（唯一 Agent 后端）**：所有真实模型请求均由 Python 守护进程启动/复用隔离的
  `opencode serve` sidecar（独立 `HOME`/XDG/配置/SQLite/随机端口/密码，位于
  `%APPDATA%\mgiaudit-desktop\opencode\`（WSL 后端为 `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop/opencode/`）；
  需要已安装 OpenCode v2+ CLI，或设置 `MGIAUDIT_OPENCODE_BIN`），
  项目不再保留其他 Agent 后端或 `MGIAUDIT_AGENT_BACKEND` 切换开关。启动时通过 `/api/info` 校验
  OpenCode 版本（v2+；v1 会给出明确升级错误），后续升级随 `opencode` 发布跟进；MCP 工具清单或提示词
  变化会改变配置指纹，自动重启 sidecar 以加载新工具。使用专用 primary agent `mgiaudit`：
  - agent 权限先 `*` deny，再只允许 `mgiaudit_*` 工具；不开放 OpenCode 原生 read/edit/shell/write/
    webfetch/websearch/subagent 等工具，所有能力只通过 mgiaudit 的 MCP 工具提供。
  - mgiaudit 以本地 MCP stdio 服务（`src/mgiaudit/mcp_server.py`，`codemode: false`，legacy protocol）暴露：
    - 数据工具：`list_datasets` / `inspect_dataset` / `run_code`（OpenCode 侧为 `mgiaudit_list_datasets` /
      `mgiaudit_inspect_dataset` / `mgiaudit_run_code`）；原始上传文件始终留在 Python 守护进程内。
    - **沙盒工具（唯一的读写与 bash 入口）**：`sandbox_list` / `sandbox_read` / `sandbox_write` /
      `sandbox_bash`（OpenCode 侧为 `mgiaudit_sandbox_*`）。每个 OpenCode 会话拥有独立的沙盒工作区
      `%APPDATA%\mgiaudit-desktop\sandbox\<会话哈希>\workspace\`（WSL 下为 `/mnt/c/Users/<用户>/AppData/Roaming/...`；沙盒内挂载为 `/workspace`）：
      读写工具只接受 `/workspace` 内相对路径，拒绝绝对路径、`..` 穿越与符号链接逃逸；
      `sandbox_bash` 通过 bubblewrap 运行 `/bin/bash -c`：`--unshare-net/pid/ipc/uts`、只读宿主根、
      用 tmpfs 遮蔽 home/桌面配置/项目目录/凭据目录（仅 `/workspace` 与私有 `/tmp` 可写）、
      `--clearenv` 最小环境、超时（默认 60s，最大 300s）与输出上限；**未找到 `bwrap` 时直接拒绝执行
      （fail closed），不会回退到宿主 shell**。所有沙盒操作串行执行并在删除 mgiaudit 会话时清理工作区。
  - 上传文件在本地准备为脱敏数据集（`src/mgiaudit/agent_datasets.py`）：`inspect_dataset` 只返回脱敏
    schema/样例/统计；`run_code` 用现有 AST 校验/沙箱在脱敏执行帧上运行 pandas 代码、按 vault 本地还原结果表，
    只把脱敏/缩放后的结果预览返回给模型；最终回答与结果预览在本地还原 Token/数值后展示，原文件名/路径、
    原始手机号/姓名等不会进入云端 prompt（问题文本也会先经过脱敏 `scrub_text`）。
  - 会话映射：mgiaudit 会话保存 `opencode_session_id` 并复用 OpenCode 多轮上下文；取消时调用 OpenCode
    interrupt；OpenCode 会话失效时自动重建并清理旧数据集/沙盒；删除会话同步清理 OpenCode 会话、数据集与
    沙盒工作区；超时/无 API Key 时会给出明确错误。
  - Harness v2（预设/语言/风格/文件策略/引用/工作区规则/技能/自定义指令）作为每个请求的本地约束块注入
    OpenCode prompt；OpenCode 自身负责多步工具循环、上下文与 compaction。仅在显式 `mock` 离线模式下保留
    不调用模型的 Python 确定性流程作为测试夹具（不是第二种 Agent 后端，真实请求不会走该路径）。
- **脱敏**：Excel 逐列策略循环切换与生成；Word/PDF 字段级脱敏（候选字段、Token/▇ 打码切换、扫描版自动 OCR）。
  选择文件后进入脱敏工作流时显示进度卡片（旋转进度环、当前阶段、已用时），支持**暂停/继续**与**取消**。
- **还原**：历史记录一键还原本机 vault；也可点击“浏览文件…”选择其他经过筛选/汇总/透视处理的
  `.xlsx` 文件，自动匹配对应的历史脱敏原文件与 vault，还原 Token、数值与日期。还原完成后仅显示
  文件名、保存路径与还原统计，不展示还原后的数据预览。
- **下载**：浏览工作区文件、生成文件与还原文件（`/files` 命令进入）；每行末尾的 `...` 菜单支持
  **打开文件位置、复制路径、重命名与删除**（重命名/删除仅作用于 `uploads/` 与 `downloads/`，
  删除前有确认弹窗，重命名会校验非法字符与重名）。
- **设置**：采用左侧“设置项目”导航 + 右侧详情页布局，左侧列出
  **本地工作区 / LLM API 连接 / 偏好设置 / 脱敏与还原日志**，右侧只展示当前选中项
  （也可用 `/prefs` 直达偏好设置）。
  本地工作区支持文件夹选择器修改（选择器仅浏览 Windows 目录、路径栏显示 `C:\Users\...` 并支持直接输入
  Windows 路径）；默认配置目录为 Windows `%APPDATA%\mgiaudit-desktop`（WSL 后端同样写到
  `/mnt/c/Users/<用户>/AppData/Roaming/mgiaudit-desktop`），默认工作区为
  `%USERPROFILE%\Documents\mgiaudit`（详见 [`WINDOWS.md`](WINDOWS.md)）；LLM API 连接支持自定义
  Base URL / 模型 / API Key / **思考强度**（默认 / 最低 / 低 / 中 / 高，对应 `reasoning_effort` 参数，
  默认不发送，仅支持该参数的模型/网关生效），默认 **OpenCode Go**
  （`https://opencode.ai/inference/go/openai/v1`），内置 OpenCode Go / DeepSeek / GLM / Kimi / Qwen 预设，
  先**测试连接**再保存；**脱敏与还原日志**只展示脱敏/还原事件元数据（文件名、时间、统计），不再拆分
  “任务记录”和“审计日志”，`/api/audit` 也仅返回这些事件，不包含原始值。
- **偏好设置**：设置页新增“偏好设置”项目，包含：
  - **外观**：界面语言（中文 / English，切换主导航、会话、设置、弹窗与文件选择器文案）、主题
    （**Everforest Dark** / **OpenCode Dark** / **Light**）、整界面缩放 **80%–150%**（5% 步进，
    通过 `Cx::zoom` 缩放全部布局与控件）、字号 11–20 pt（默认 13.5 pt，A-/A+ 步进）与字族
    （无衬线 Inter / 等宽 IBM Plex Mono）；
  - **输入与会话（路线 B）**：发送按键（`Enter` 发送 / `Ctrl/⌘+Enter` 发送，另一键换行）、输入框自动增高
    最大行数（2–16，默认 8）、↑/↓ 历史召回开关、生成中允许排队开关、停止/失败时恢复输入草稿开关、
    回答中结果预览行数（2–20，默认 6）；
  - **Agent Harness（后端权威 + 分层配置）**：
    - 预设（标准 / 数据分析 / 审计复核 / 简洁 / 自定义）作为配置包，修改其中字段会标记为“已覆盖预设”；
      回复语言（自动 / 中文 / English）、回答风格（简洁 / 标准 / 详细）、文件策略（可选 / 优先使用文件 /
      必须添加文件）、引用依据（关闭 / 建议 / 必须引用）、通用知识（严谨 / 混合 / 开放）、历史消息数
      （0–40，0=不带历史）、历史字符预算（2000–80000，默认 16000）与自定义指令（≤2000 字）；
    - 配置层级由 Python 后端统一解析：`settings.json.harness` → 工作区 `.mgiaudit/harness.json` →
      会话级覆盖（会话头部 `Harness` 按钮循环切换并持久化）→ 单次请求 `harness_override`；工作区还可放
      `.mgiaudit/AGENTS.md` / `HARNESS.md` 作为受信任规则（≤8 KB），优先级固定为：隐私安全 > 输出契约 >
      Harness > 技能 > 工作区规则 > 自定义指令；
    - `src/mgiaudit/harness.py` 统一生成 QA 与 `SYSTEM_PLAN` / `SYSTEM_DIRECT` / `SYSTEM_INTERPRET`
      约束，基础提示词不再硬编码语言/字数/风格；`general_knowledge=strict`、`file_policy=required` 等策略由
      后端执行/校验；`citation_mode=required` 会检查 `【依据：工作表=…；列=…】` 并在缺失或引用不匹配时写入
      分析提示；每条助手消息保存可复现 snapshot（版本、配置哈希、prompt 哈希、生效来源、模型/思考强度、
      技能、上下文统计、自定义指令哈希，不保存自定义指令正文）；
    - 上下文按消息数与字符预算截断，省略部分只生成“用户主题”本地摘要（不调用模型、不含助手数据）；
      `/compact` 写入本地压缩检查点（保留时间线完整消息，后续请求使用摘要 + 新消息），`/context` 查看上一轮
      上下文用量；
    - 技能按需加载：内置 `reconcile`（对账差异）/ `anomaly`（异常值排查）/ `audit-review`（审计复核）/
      `summary-report`（汇总汇报）/ `field-check`（字段口径确认），工作区 `.mgiaudit/skills/*.md`
      （含 frontmatter `id/name/description/triggers`）可扩展；输入框用 `/skill <id> <问题>` 或请求
      `skills` 列表启用，不常驻 system prompt；
    - `tool_policy`（读取工作区/本地计算/下载写入/网络/Shell 的 allow/ask/deny）当前用于展示与提示词约束；
      所有实际文件读写与 bash 已统一收口到受 bubblewrap 隔离的 `mgiaudit_sandbox_*` 工具
      （仅当前会话 `/workspace` 内，无网络、无宿主访问），OpenCode 原生通用工具保持 deny；
      新增 `GET /api/harness/schema|preview|export`、`POST /api/harness/import`、`GET /api/skills`、
      `PUT /api/sessions/<id>/harness`、`POST /api/sessions/compact`；设置页 Harness 卡片显示后端解析的生效
      来源/工作区规则/覆盖字段/配置提示/工具策略与“提示词预览”弹窗（`/api/harness/preview`），并显示预设
      推荐的思考强度（不自动修改用户设置）；
    - 时间线只在首次或生效 Harness 变更时显示 `Harness · … · 来源`（“Harness 已更新”），不再每条助手消息
      重复输出。
  所有偏好与 Harness 保存到本机 `settings.json`（0600）的 `ui` / `preferences` / `harness` 字段，
  保存后立即应用；`PUT /api/settings` 支持 `preferences` / `harness` 局部更新并校验范围/枚举。
- **界面风格**：默认 Everforest 深色主题（`#21282d` 侧栏 / `#2d353b` 主面板 / `#a7c080` 绿色强调），
  可在偏好设置切换 OpenCode Dark（中性深色 + 蓝色强调）与 Light（浅色纸张主题）；点阵字标与居中 composer
  保留，页面切换和侧栏收起/展开均有平滑过渡动画。
- **MGIAUDIT 3D 点阵点击动画**：新建页 `MGIAUDIT` 字标是大写 78×14 的 498 枚立体针脚方块（前四字母灰绿、
  后四字母奶油色，带凹槽针脚），按 OpenCode Rune 的 pin board 移植：悬停时字标随指针倾斜、靠近的针脚下压，
  `D` 凹槽探出眼睛；点击敲飞针脚、按住拖拽连续敲击，方块受重力弹跳并堆到合成器边缘或面板底部，
  静置 2 秒（或最长 6 秒）后按列波次抛弧线返回原位重组。掉落地板与左右边界按窗口主工作区实际布局矩形
  计算，普通窗口、全屏或缩放后都堆叠在工作区范围内。
- **工作区直达**：新建页输入框下方的“本地工作区”一行可点击，直接打开文件夹选择器并切换工作目录（同步更新
  上传/下载/会话/日志与脱敏还原文件目录）；设置页仍保留“浏览…然后保存并切换”的方式。
- **窗口控制**：Windows 11 风格自定义标题栏按钮（最小化、最大化/还原、关闭），`F11` 切换全屏。
- **后台启动**：启动脚本默认以独立会话（`setsid` + `nohup`）拉起桌面进程并立即返回，关闭终端后窗口继续运行。
- **应用内文件选择器**：不依赖 XDG desktop portal，**仅浏览 Windows 目录**：快捷入口为 Windows 下载 /
  桌面 / 文档 / OneDrive / Windows 主目录（以及工作区与上传缓存），在 WSL 构建中同样限制在 Windows 盘符
  （`/mnt/c`、`/mnt/d` 等）并显示为 `C:\Users\...` 路径，输入 Windows 路径可直接跳转；不提供 Linux 主目录 /
  `/` 根目录入口。

后台守护进程辅助命令（通常由桌面版自动管理）：
```bash
./mgiaudit-desktop --no-window              # 只确保后台守护进程运行并打印地址
./mgiaudit-desktop --status                 # 查看守护进程与设置状态
./mgiaudit-desktop --quit                   # 停止后台守护进程
./mgiaudit-desktop --foreground             # 前台运行后台服务（调试用）
```

> 旧 Web/Streamlit/Docker 工作台已全部移除，仅保留 Rune 原生桌面版及其本地 Python 后端。

## 快速开始

```bash
mgiaudit sample                              # 生成 data/demo.xlsx
mgiaudit analyze data/demo.xlsx --mock       # 离线完整闭环（MockLLM）
mgiaudit analyze data/demo.xlsx --llm-mode direct --mock  # LLM 直出结果 → 本地还原
mgiaudit dry-run data/demo.xlsx              # 只预检策略与风险，不调 LLM
OPENAI_API_KEY=sk-... mgiaudit analyze data/demo.xlsx --question "分析关键规律"
./mgiaudit-desktop                           # 启动 Rune 原生桌面版
```

### 两种 LLM 分析模式

| 模式 | 流程 | 适用 |
|---|---|---|
| `code`（默认） | LLM 只看脱敏样例/统计并写代码 → 本地在真实数据 `exec_df` 上计算 → 结果中的 Token 本地还原 | 数值精确、生产推荐 |
| `direct` | 把**全部脱敏行数据**发给 LLM → LLM 直接返回带列来源与聚合方式标注的 JSON 结果 → 本地按 vault 规则还原 Token、可逆数值/日期 | 小数据直接问答、需理解云端按脱敏域直接算出的结果 |

`direct` 还原规则（本地按 vault 自动执行）：

- Token（`token` / `text_redact`）：全局字符串映射还原，与列名/表结构无关（分类汇总维度、筛选名单均可）；
- `affine` / `scale`：行级 `x=(y-b)/a`；`mean/min/max/median` 同式；`sum`：`scale` 为 `y/a`，`affine` 为 `(y-b·n)/a`（需 LLM 结果带“记录数/非空计数”）；
- `date_shift`：行级日期、`min`/`max` 减 `delta_days`；按自然月/季/年截断的分组标签无法逆平移，会保留并告警；
- `bucket` / `redact` / `format_token` / `hash_nonreversible`、派生比率（`agg=other`）：不可逆，保持脱敏并告警；
- 预览数值曾在脱敏时按行舍入，因此直出模式的数值还原为**近似值**（运行日志会告警）；精确结果请用 `code` 模式；
- 分析结论（narrative）中的 Token 会还原，但其中引用的数值仍是脱敏域数值，请以“结果数据”表为准；
- 超过 `llm.direct_max_rows`（默认 5000 行）时直出模式会拒绝执行，请改用 `code` 模式或调高配置。

## 命令

| 命令 | 作用 |
|---|---|
| `mgiaudit analyze <xlsx>` | 完整分析：脱敏 → LLM 规划/直出 → 本地执行/还原 → 报告（`--llm-mode code\|direct`） |
| `mgiaudit dry-run <xlsx>` | 只输出策略建议/风险提示/数据画像 |
| `mgiaudit inspect <xlsx>` | 只读表头与自动识别策略 |
| `mgiaudit mask <xlsx> --policy p.yaml` | 按策略脱敏另存副本（支持 .xlsx/.xls；Word/PDF 请用桌面版） |
| `mgiaudit interactive <xlsx>` | 交互逐列选策略，确认后脱敏 |
| `mgiaudit vault dump/unmask` | 解密导出 vault / 还原报告 Token |
| `mgiaudit selftest` / `test` / `sample` | 离线自检 / 一致性测试 / 生成演示数据 |

支持文件类型：`.xlsx` / `.xls` / `.docx` / `.pdf`。`.xls` 自动转换为 `.xlsx` 处理（公式与部分格式不保留，输出为 `.xlsx`）；`.doc` 暂不支持，请先另存为 `.docx`。Word/PDF 采用“用户指定字段”方式脱敏：输入要脱敏的内容（如 `A公司`）或勾选自动识别的手机号/证件号/邮箱等候选值，系统在原文位置替换为一致性 Token（可在本机还原）或等长 `▇` 打码（不可还原）；输出保持原格式（`<名称>_masked.docx` / `<名称>_masked.pdf`），Token 映射写入本机加密 vault，可在还原页一键还原。Word 覆盖正文、表格（含嵌套）与页眉页脚；PDF 使用真实 redaction（删除原文后原位置写回 Token）。PDF 按页检查文本层：**有文本层的页面直接解析/脱敏，不渲染图片、不调用 OCR**；只有**无文本层的扫描/图片页**才用 PyMuPDF 渲染成 200 DPI PNG 并交给独立 OCR worker（RapidOCR + PP-OCRv6 small）识别文字，按 OCR 坐标覆盖原图区域、写入 Token（跨行断开的字段可能无法匹配）。混合型 PDF（部分文本页 + 部分扫描页）只 OCR 扫描页，并在预览与脱敏时按原页码合并。本地开发环境使用独立 Python 3.12 虚拟环境运行 OCR worker（与主项目 Python 3.15 隔离）：

```bash
uv venv --python 3.12 .ocr-venv
uv pip install --python .ocr-venv/bin/python rapidocr onnxruntime
```

可用 `MGIAUDIT_OCR_PYTHON` 指定 OCR Python 路径，`MGIAUDIT_OCR_DPI`（默认 200）与 `MGIAUDIT_OCR_TIMEOUT`（默认 600 秒）调整渲染与超时。

还原页支持上传经过筛选、分类汇总、透视等处理后的 `.xlsx` 表格：自动按 Token 命中与数值/日期列名匹配推荐对应脱敏记录（也可手动选择），还原 `⟦T:...⟧` Token，并按 vault 参数反推匹配到的数值（`affine`/`scale`）和日期（`date_shift`）列；同工作表名优先直接匹配，重命名/汇总表按列名全局匹配（参数一致才自动还原，歧义列跳过并提示）。表格结构和其它单元格保持不变；透视表/公式缓存建议先复制为值再还原。

常用参数：`--sheets "A,B"`（多表）、`--question`、`--mock`、`--salt <值>`（跨运行
Token 一致）、`--masked-report`（报告保留 Token）、`--sandbox bwrap|none`、
`--show-prompt`（审计发给云端的 payload）。详见 `mgiaudit <命令> --help`。

## 脱敏策略

`config.yaml` → `masking.columns` 配默认列策略，`masking.sheets.<sheet名>.columns` 按表覆盖。

| 策略 | 说明 |
|---|---|
| `token` | 一致性 HMAC Token（可逆，写 vault），保分组/计数/跨表对齐 |
| `affine` / `scale` | 数值 a·x+b / a·x（仅脱敏预览；本地执行用真值） |
| `date_shift` | 日期统一平移 δ 天（仅预览；本地执行用真值） |
| `text_redact` | 自由文本中的 PII 替换为 Token（可逆） |
| `keep` | 不脱敏（保留原值） |

所有提供的脱敏策略均可还原；已删除无法还原的策略（原 `bucket` / `drop` / `redact` / `hash_nonreversible` / `format_token`），导入含旧策略的 YAML 会被校验拒绝。

未配置的列按数据类型自动给出建议（日期 → `date_shift`，文本 → `token`，数值 → `keep`），`kind: auto` 可显式启用。
完整字段说明见 `config.yaml` 内注释。

### 关键开关

| 配置 | 默认 | 说明 |
|---|---|---|
| `cross_sheet_tokens` | true | 多 sheet 共享 Token（便于对齐；分发给不同接收方时设 false） |
| `preload_tokens` | true | 预扫描所有 sheet，问题中提到的敏感值全局替换 |
| `stats_mode` | shape | `shape` 只发分布形态，`full` 发脱敏域 min/mean 等 |
| `result_sharing` | scaled | 发给 LLM 的数值统一随机缩放；`real` 需自行确认合规 |
| `k_anonymity` | 5 | 聚合结果计数 < k 的分组不外发（依赖“记录数”列，缺失时启发式抑制） |
| `result_real_columns` | [] | 显式保留真实值的结果列 |
| `execution.strict_literals` | true | 拒绝 LLM 代码中的业务阈值/日期字面量，强制走 `params` |

业务参数写在 `masking` 之外的 `params:`（LLM 只见名称与说明），业务公式写在根目录
`rules.py`（LLM 只见签名与文档串），真实值只在本地执行时注入。

## 隐私边界（务必阅读）

**这是伪匿名化，不是形式化匿名化。**

- 云端只见：列名、脱敏样例/统计（含列名脱敏）、缩放后的聚合结果、脱敏后的问题、
  参数与规则签名。批注/宏/隐藏表/外部链接不进入 prompt。
- **`direct` 直出模式例外**：为让模型直接计算，会把**全部脱敏行数据**（非仅 25 行样例）
  发送给云端，行级组合与 Token 频次可见性显著增加；且模型算术可能出错、数值还原为近似值。
  仅建议小表/合规允许时使用，默认仍为 `code` 模式。
- 一致性 Token 泄漏"相等关系"与频次；每次运行随机 salt 降低跨运行关联，
  `MASK_SALT` / `--salt` 可固定（会牺牲不可链接性）。
- 仿射/比例/日期平移非密码学安全：已知明文-密文对可解出参数，目标是防云端直读而非强攻击者。
- 报告默认还原原值（权限 0600）；需外发时用 `--masked-report`。
- vault（AES-256-GCM）与密钥以 0600 写入，请妥善保管——vault + 密钥 = 可还原一切。
- 生成代码在独立子进程 + bubblewrap 沙箱执行（无网络、隐藏项目目录/密钥/数据、
  只读根、资源受限）；`strict_literals` 为第二道防线。生产建议再叠加容器/seccomp。
- 单元格与列名可能含提示注入，已用随机 `<DATA_xxx>` 标签包裹，但无法 100% 防御。

## 报告与还原

报告包含：分析结论 / 结果数据（已还原原值）/ LLM所见结果 / 脱敏策略 / 风险提示 /
数据画像 / 运行日志（含 LLM 代码与执行输出）。每次运行生成独立加密 vault
（`output/vault_*.enc`），之后可用 `mgiaudit vault unmask` 离线还原任意报告的 Token，
或 `mgiaudit vault dump` 导出明文映射。

## 测试

```bash
uv run --extra dev pytest -q   # 单元与回归测试
mgiaudit selftest              # 端到端离线自检（含沙箱逃逸拦截）
mgiaudit test                  # 三类业务数据的脱敏前后一致性测试
```

## 目录结构

```text
mgiaudit/
├── rune-desktop/        # Rune 原生桌面（Rust，Everforest 主题 + Windows 风格标题栏）
├── mgiaudit-rune-desktop # 原生桌面启动脚本（后台启动，可关闭终端）
├── src/mgiaudit/        # Python 包：cli / main / agent / masker / mask_flow / risk
│                        #   executor(+worker) / agent_datasets / agent_sandbox / mcp_server /
│                        #   harness / llm_client / vault_tool / desktop(后端守护进程)
├── rules.py             # 业务规则（用户编辑，LLM 只见签名）
├── config.yaml          # 全局 + 按sheet 脱敏/参数/执行配置
├── mgiaudit             # CLI 启动脚本
├── tests/               # 单元 / 一致性 / 桌面后端测试与业务夹具
├── config_business.yaml # business_eval 场景配置
└── data/ output/ .keys/ # 生成物（已 gitignore，勿外发）
```

## 常见问题

**Q：为什么不把整份 Excel 发给 LLM 让它算？**
复杂公式易算错且明文出境。本项目让 LLM 写代码、本地算，准确性和隐私都更好。

**Q：多 sheet 的 Token 能对齐吗？**
同一次运行内一致（共享 salt 与注册表）；跨运行需相同 salt（`--salt` / `MASK_SALT`）。

**Q：模型硬编码了阈值怎么办？**
`strict_literals` 会拒绝并要求重写；连续两次不遵守则拒绝在真实数据上执行。

**Q：结果数值和模型说的小结对不上？**
模型看到的是统一系数缩放后的值，只可比较相对关系；精确数值以"结果数据"为准。

**Q：能处理 Word 吗？**
暂不支持。Token/日期/数值逻辑可复用，Word 侧需新增 python-docx 的 span 级解析回写。

---

变更记录见 [CHANGELOG.md](CHANGELOG.md)；策略字段细节见 `config.yaml` 注释；
沙箱与安全模型细节见 `src/mgiaudit/executor.py` 模块文档。
