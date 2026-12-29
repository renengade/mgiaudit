# 更新日志

本文件记录 mgiaudit 的显著变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [Unreleased]

### Added

- **Web 会话用量与统计**：聊天输入框下方新增会话统计、Token 用量与上下文占用三个圆角卡片弹层，数据来自 OpenCode SDK 原生 session/contextUsage/message API；每条助手回复底部显示该次回复的 Token 用量与时间；设置 → 工作台与工具支持修改工作区目录，`/workspace <目录>` 与顶部工作区标签同步支持切换。
- **Web 工作台与 Docker Compose 轻量部署**：新增浏览器 SPA（`src/mgiaudit/desktop/web/`，由守护进程同源提供）、密码/Bearer 登录与同源 CSRF 校验、`/api/auth/*` 端点；Web 模式下禁用 `/api/shutdown` 与 `/api/workspace/reveal`，工作区默认由 `MGIAUDIT_WEB_WORKSPACE` 指定并可在设置页修改。新增 `sandbox` 独立容器 runner（无网络、无密钥、只读根、资源限制），通过共享作业卷执行 LLM 代码与 shell。新增 `Dockerfile`、`docker-compose.yml`、`deploy/Caddyfile`、`.env.example` 与 [docs/web.md](docs/web.md)。
- **MCP 内部回调令牌**：OpenCode SDK 子进程通过 `X-MGI-MCP-Token` 回调守护进程 `/api/mcp/tool`，Web 登录认证启用时 Agent 工具仍可正常工作，且该令牌不能访问其他 API。
- **Web 工作台视觉重做**：参考 Codex / Antigravity 的现代 AI 工作台风格，默认深色、中性石墨表面、单一强调色、无衬线排版与圆角面板；侧边栏只保留「脱敏」「还原」两个核心工具菜单，同时以 Agent 会话为主界面：新建会话、会话列表（归档/恢复/删除）、欢迎页与对话页切换、附件/工作区文件、流式等待态、停止按钮、复制回答、结果表与工具轨迹。首页保留 Rune 桌面版 78×14 像素粒子字标（`web/wordmark.js` Canvas 实现：3D 像素块、指针倾斜/悬停下沉、点击拖拽打散、落地堆叠与自动归位、D 字母眨眼彩蛋），去掉了营销提示徽章和说明文案，支持深/浅主题与移动端适配。
- **Web Agent 实机功能补齐**：真实模型输出按 Markdown 渲染（标题、列表、粗体、行内代码、代码块、表格）；从 `sandbox_export` 工具轨迹提取导出文件并在回答内直接提供下载；设置中不再单独暴露 Harness 导航，Agent 响应偏好折叠进「偏好设置 → 高级选项」，并接入发送快捷键（Enter / Ctrl+Enter）与输入框最大行数偏好。本机 WSL 预览补充 `sdk-bridge` 依赖安装后真实 OpenCode SDK/模型链路可用，实测生成并下载还原后的 Excel 文件。

### Changed

- **Agent 会话以 OpenCode SDK 为消息真相**：桌面会话 JSON 只保存 `opencode_session_id`、每轮问题/附件/Harness 快照与产物引用，不再重复保存回答正文、工具 trace 与 `analysis_payload`；读取历史时从 OpenCode SQLite 拉取原始消息，并用会话级加密 token vault 与加密 artifact 在本地还原结果。删除会话同步清理 vault / artifact / 数据集 / 沙盒。
- **Windows 原生代码执行沙盒**：`run_code` 在 Windows 原生改用 AppContainer + Job Object（无网络 capability、仅临时目录可写、内存/超时/进程数受限），AppContainer 不可用时 fail-closed，不再回退 `direct`；新增 `appcontainer` sandbox 模式。`sandbox_bash` 在 Windows 原生保持 fail-closed；沙盒路径校验新增 ADS、保留设备名、非法字符与尾随点/空格拒绝；`kill_process_tree` 在 Windows 使用 `taskkill /T /F`。

### Fixed

- **Web 输入框 `@` / `/` 联想菜单**：`@` 即使工作区暂无文件也会弹出菜单并给出提示，读取失败时显示错误；打开 `@` 时强制刷新工作区文件列表，上传/删除/重命名/切换工作区后自动失效缓存；`/` 与 `@` 菜单上下键切换时保持高亮项滚动可见。
- **选择工作区文件夹时未显示文件**：文件夹选择器不再过滤非目录项，当前目录下的 `.xlsx` / `.md` / `.txt` 等所有可见文件会与子文件夹一起展示（目录优先排序，文件呈灰显不可点击，仅用于查看目录内容；点击子目录进入，点击“选择此文件夹”确认）；非文件夹选择器仍按各自扩展名过滤。
- **脱敏 / 还原完成卡片路径溢出**：完成卡片中的文件名与保存路径改为图标右侧纵向两行并各自截断（`col().grow(1.0).min_w(0.0)` + `truncate()`），长文件名/长路径不再撑出卡片边框。
- **移除操作提示横幅**：桌面端不再在页面顶部显示 `s.notice` 成功/信息提示条（如切换“直接分析/先脱敏 · 再回答”、保存设置、保存工作区、脱敏/还原完成等操作提示），仅保留错误提示；操作结果通过页面状态与列表直接体现。
- **WSL/无 root 环境客户端启动缺少 `libxkbcommon`**：`mgiaudit-rune-desktop` 支持用户级运行时目录
  `~/.local/share/mgiaudit-desktop/runtime/{lib,xkb}`，系统缺少 `libxkbcommon` 时自动注入
  `LD_LIBRARY_PATH`/`XKB_CONFIG_ROOT`（并提示系统安装命令）；README 补充缺库、xkeyboard-config 与
  中文字体（`~/.local/share/fonts` + `fc-cache -f`）说明，避免 Wayland 后端 `XKBNotFound` panic。
- **`@` / `/` 联想列表键盘选择与滚动**：修复联想弹窗输入框的 `on_edit` 访问回调在方向键同步光标时也会重置高亮索引、导致上下键只能停在首个选项的问题；现在仅在输入文本实际变化时重置索引。联想列表增加固定最大高度（约 6 行）、可见滚动条，并在上下键切换选项时通过 `Tx::scroll_into_view_in` 自动滚动到当前高亮项。
- **文件选择器列表完整显示与滚动**：修复选择器列表子容器设置 `grow(1.0)` 导致内容高度被压缩、只能看到前 6 行且无法滚动的问题；现在列表按内容高度布局，可正常滚轮/触控板滚动，并显示 `rune-kit` 滚动条。选择器弹窗高度调整为 540pt，常见工作区目录（含 `uploads`）无需滚动即可完整看到。

### Added

- **Agent 核心迁到官方 `@opencode/sdk`**：新增 `sdk-bridge/`（`@opencode/sdk 2.6.7` 进程内宿主），
  `src/mgiaudit/desktop/opencode_bridge.py` 通过 stdio JSON-RPC 调用官方 SDK 的会话 / prompt / wait /
  interrupt / message API，不再启动 `opencode serve` CLI 子进程或回环 HTTP 服务；本地 Python 仍负责
  脱敏数据集、vault 还原、沙盒与 MCP 工具（`mgiaudit_*`）。真实模型请求统一走此宿主，配置或工具指纹
  变化自动重启；离线 `mock` 仅作为显式测试夹具保留。
- **安装 `frontend-design` skill**：`.opencode/skills/frontend-design/SKILL.md`（含 LICENSE），
  可供后续 UI 设计优化任务按需加载。
- **OpenCode Rune 风格桌面壳**：参考 `opencode-rune/apps/desktop`（`shell/`、`features/settings`）重做桌面端布局与菜单，保留 mgiaudit 字标、配色与全部核心功能：
  - 顶部栏：侧栏开关、应用菜单、命令面板搜索、MGIAUDIT 字标、标签栏（新建对话 / 数据脱敏 / 数据还原 / 文件与下载，设置页追加标签）与 `+` 新建对话、Windows 11 风格窗口按钮。
  - 左侧栏：`MGIADIT AGENT · LOCAL` 头部、核心功能菜单（新建对话 / 数据脱敏 / 数据还原 / 文件与下载）、会话列表与归档管理、底部设置入口。
  - 应用菜单弹出层与命令面板（`Ctrl/⌘+K`）：搜索过滤全部核心功能与设置页，支持 `↑↓` 选择、`Enter` 执行、`Esc` 关闭；首页增加 3 个快捷功能卡片。
  - 全屏双栏设置页（`← 返回应用` + 设置搜索 + 分组导航 + 右侧页面卡片）：偏好（外观 / 输入与会话 / Agent Harness）、Agent 与服务（LLM API 连接 / 本地工作区 / 脱敏与还原日志）、关于（关于 MGIAdit：字标、版本、Agent 核心、隐私边界、核心能力、沙盒隔离与项目仓库）。
  - 默认主题改为 OpenCode Dark（中性暗色 OpenCode Rune 风格 + mgiaudit 绿强调），保留 Light / Everforest 主题；`settings.py` 默认偏好同步改为 `opencode`。
- **OpenCode 沙盒读写与 bash 工具**：新增 `src/mgiaudit/agent_sandbox.py`，通过本地 MCP 暴露
  `mgiaudit_sandbox_list` / `mgiaudit_sandbox_read` / `mgiaudit_sandbox_write` / `mgiaudit_sandbox_bash`
  （`mcp_server.py`、`/api/mcp/tool` 分发）。每个 OpenCode 会话拥有独立工作区
  `~/.config/mgiaudit-desktop/sandbox/<会话哈希>/workspace/`（沙盒内 `/workspace`），读写仅允许工作区内
  相对路径，拒绝绝对路径、`..`、符号链接与大小超限；`sandbox_bash` 在 bubblewrap 沙盒中运行
  `/bin/bash -c`（`--unshare-net/pid/ipc/uts`、只读宿主根 + tmpfs 遮蔽 home/桌面配置/项目/凭据目录、
  仅 `/workspace` 与私有 `/tmp` 可写、`--clearenv` 最小环境、超时与输出上限、进程组终止），缺少
  `bwrap` 时 fail-closed 不回退宿主 shell；所有沙盒操作串行执行，删除会话时同步清理工作区。
- **OpenCode 版本校验与 sidecar 自动更新**：`opencode_bridge` 启动/复用 sidecar 时检查 `/api/info`
  版本（要求 OpenCode v2+，v1 返回明确的升级错误），把 MCP 工具清单/说明纳入配置指纹与
  `MGIAUDIT_MCP_REVISION`，工具或提示词变化时自动重启 sidecar；配置与提示词补充沙盒工具约束
  （OpenCode 原生 read/write/shell 工具保持 deny）。
- **页面返回与命令跳转返回**：通过 `/` 命令跳转到脱敏、还原、下载或设置页后，主区域标题栏左侧显示
  “返回”按钮，点击或按 `Esc` 会回到原来的对话/输入页，保留当前会话、草稿与输入内容；其他非新建页
  同样可通过返回按钮或 `Esc` 回到新建/对话页。
- **会话归档与确认永久删除**：侧栏会话行默认操作由直接删除改为归档（`POST /api/sessions/archive`，
  会话数据增加 `archived_at` / `archived` 摘要字段）；归档会话收进侧栏“已归档”折叠区，可恢复或点击
  垃圾桶打开确认弹窗后永久删除，删除前仍保留聊天记录。继续向已归档会话发送消息时自动恢复为活动会话。
- **下载页文件操作菜单**：每个文件行末新增 `...` 菜单，支持“打开文件位置、复制路径、重命名、删除文件”。
  删除前弹出确认弹窗；重命名弹窗校验空名、路径分隔符与重名；后端新增受控接口
  `/api/workspace/reveal|rename|delete`，仅允许操作 `uploads/` 与 `downloads/` 目录内文件
  （WSL 下优先调用 `explorer.exe /select,`，Linux 回退到 `xdg-open` 等文件管理器）。
- **API 测试连接与 OpenCode Go 默认地址**：设置页 API 预设默认改为 OpenCode Go
  （`https://opencode.ai/inference/go/openai/v1` / `deepseek-v4.1-flash`），新增“测试连接”
  按钮（`POST /api/llm/test`，支持未保存配置与 Mock 模式），测试通过后才允许保存 API 设置；
  OpenAI 兼容客户端补充 `User-Agent` 与 OpenCode Go 的稳定 `x-opencode-session` 请求头。
- **项目更名 mgiaudit**：GitHub 仓库、本地项目目录、git remote、包名、CLI（`mgiaudit`）、
  桌面启动脚本（`mgiaudit-desktop` / `mgiaudit-rune-desktop`）、Rust crate、环境变量
  （`MGIAUDIT_*`）、配置/日志/默认工作区路径、界面文案、测试与全部文档统一更名为 mgiaudit。
- **首页 MGIAUDIT 3D 点阵字标与点击动画**：抛弃旧的 5×7 小写简略点阵，改为 78×14 大写
  `MGIAUDIT` 立体方块针脚（498 个 pin、前四字母与后四字母双色、凹槽针脚；`M` 单独用 8×10 单元像素绘制对角笔画以保证辨识度），按 OpenCode Rune
  `features/egg` 的 pin board 移植：指针倾斜/靠近下压、点击 24 半径 560 冲量敲飞、按住拖拽连续
  敲击（16 半径 260 冲量）、2400 重力与左右墙/合成器边缘/面板底部的弹跳堆叠、6 秒/静置 2 秒后
  按列波次抛弧线回归原位的重组动画；悬停时 `D` 凹槽探出眼睛；`Enter`/空格也可触发敲击。

### Changed

- **Windows 优先的默认目录与文件选择器**：
  - 配置/状态目录改为 Windows 规范位置 `%APPDATA%\mgiaudit-desktop\`（`settings.json`、`daemon.json`、
    `daemon.log`、`opencode/`、`sandbox/`）；WSL 后端自动定位 `/mnt/c/Users/<用户>/AppData/Roaming/...`，
    不再使用 WSL 的 `~/.config/mgiaudit-desktop`；首次加载时会把旧 WSL 路径下已有的 `settings.json`
    自动复制迁移（新路径已有配置时不覆盖），`MGIAUDIT_DESKTOP_HOME` 仍可显式覆盖。
  - 默认工作区改为 `%USERPROFILE%\Documents\mgiaudit`（WSL 下为
    `/mnt/c/Users/<用户>/Documents/mgiaudit`），上传/下载/会话/vault/日志统一落在 Windows 文档目录；
    工作区输入框/路径栏显示 `C:\Users\...` 形式，WSL 后端自动转换 Windows 路径与 `/mnt/<drive>` 路径。
  - 应用内文件选择器只浏览 Windows 目录：移除“Linux 主目录”“根目录 /”快捷入口，WSL 构建中同样限制在
    `/mnt/<drive>` 并禁止向上越过 Windows 盘符根；快捷入口按部署电脑实际磁盘动态生成：Windows 原生扫描
    可访问盘符，WSL 解析 `/proc/mounts` 中实际挂载的 drvfs/9p Windows 盘符（不会把空目录 `/mnt/e` 误当磁盘），
    显示对应 `X 盘` 按钮与 Windows 主目录（移除 Win 下载 / Win 文档等特殊文件夹快捷方式），支持输入
    `D:` / `D:\...` 直接跳转并浏览任意实际盘内文件夹；非文件夹选择时仍保留工作区与上传缓存；`@` 文件联想
    同样不展示非 Windows 目录。
  - Rust 客户端 `ensure_backend` 查找 `daemon.json` 的默认位置同步改为 Windows AppData，使原生 Windows
    客户端与 WSL 后端共享同一份配置。
- **Agent 核心统一为 OpenCode**：移除 `MGIAUDIT_AGENT_BACKEND=legacy` 开关，桌面端所有真实模型请求一律走
  OpenCode agent 核心（MCP 工具循环、会话、上下文压缩、权限均由 OpenCode 驱动）；原 Python 单轮流水线仅
  保留为显式 `mock` 离线测试夹具，不调用模型、不再作为可选后端。会话失效重建与删除时同步清理本地数据集与
  沙盒工作区；Harness `tool_policy` 说明更新为沙盒工具状态。
- **Windows 原生桌面构建与标签发布**：新增 `.github/workflows/windows-release.yml`，在
  `windows-latest` 上用 Rust stable 构建 `mgiaudit-rune-desktop.exe`，打包
  `mgiaudit-rune-desktop-windows-x64.zip`（含 `WINDOWS.md`）并在 `v*` tag 时创建 GitHub Release；
  支持 workflow_dispatch 手动验证。桌面端适配 Windows 原生运行：`USERPROFILE`/Windows 路径处理、
  `.venv\Scripts\python.exe` 后端探测、无控制台窗口启动、Windows 原生文件选择路径；
  Python 后端补充 `src/mgiaudit/wincompat.py`（`secure_fd`/进程组/Windows Popen 兼容），
  `executor_worker.py` 在无 `resource` 模块的 Windows 上跳过 POSIX rlimit，文件/会话/设置临时文件
  写入兼容无 `os.fchmod` 平台；新增 `WINDOWS.md` 说明 WSL 后端（`MGIAUDIT_DESKTOP_URL`）与
  Windows 本地 Python 后端两种用法。Windows 原生 exe 直接使用 Windows 中文输入法。
- **方案 A：接入 OpenCode Agent 后端（专用 agent + MCP 工具隔离）**：
  - 新增 `src/mgiaudit/desktop/opencode_bridge.py`：按 mgiaudit LLM 配置在
    `~/.config/mgiaudit-desktop/opencode/` 生成隔离的 `opencode.jsonc`（自定义 OpenAI-compatible
    provider、`mgiaudit/desktop` 模型/思考强度 variants、专用 primary agent `mgiaudit`），启动/复用
    `opencode serve` sidecar（独立 HOME/XDG/SQLite/随机端口/Basic 密码，配置或密钥变化自动重启，
    daemon 退出时清理）；agent 权限 `* deny` 后只允许 `mgiaudit_*` 工具，禁用通用 read/edit/shell/
    web/subagent 工具。
  - 新增 `src/mgiaudit/mcp_server.py`（MCP stdio，`codemode: false` / legacy protocol）与
    `src/mgiaudit/agent_datasets.py`：暴露 `list_datasets` / `inspect_dataset` / `run_code`；原始文件
    只留在 Python 守护进程，inspect 返回脱敏 schema/样例/统计，run_code 复用现有 AST 校验/沙箱在脱敏
    执行帧运行 pandas 并本地 vault 还原，只向模型返回脱敏/缩放后的结果预览；最终回答与结果预览在本地
    还原；问题文本先脱敏、原始文件名/路径不进入云端 prompt。
  - `agent_run` 真实模型路径改走 OpenCode（原 Python 流水线后续仅保留为显式 `mock` 离线测试夹具，
    `MGIAUDIT_AGENT_BACKEND` 开关已移除）：支持多附件数据集、OpenCode 会话 ID 持久化与多轮复用、取消 interrupt、删除
    会话同步清理；Harness v2 约束/技能/工作区规则作为本地约束块注入；新增 `/api/mcp/tool` 内部端点；
    时间线显示工具调用摘要。新增 `tests/test_opencode_backend.py` 与桥接集成测试。
- **文件选择器修复（扫描遗漏与路径定位）**：
  - 移除目录列表 `truncate(400)` 截断，改为保留全部目录项并在弹窗内新增文件名筛选框（空格分隔多个
    关键词、不区分大小写，显示匹配/总数），界面最多渲染前 600 项并提示用筛选定位其余文件，解决大目录中
    个别文件“扫不到”的问题；
  - 目录扫描改用 `metadata()` 跟随符号链接，使符号链接指向的文件和文件夹也可被浏览；
  - “上传缓存”快捷入口改用当前工作区配置中的 `workspace.uploads`（不再由当前浏览目录的父目录推断），
    会话附件选择器补充后端已支持的 `.txt`；
  - 选择器按入口过滤扩展名（Excel：`.xlsx/.xls`；Word/PDF：`.docx/.pdf`；还原：`.xlsx`），
    混合目录中其他类型文件不会出现在对应入口，属于预期过滤。
- **路线 B：内嵌 OpenCode Rune 会话时间线与 Agent Harness**：
  - 将 `rune-desktop` 的 Rune 依赖升级/对齐到 `d1bc8097`（附 `wgpu-hal` / `winit` / `sctk-adwaita` /
    `parley_engine` / `naga` patch 与 `rustls` ring provider），引入 `anomalyco/opencode-rune`
    （rev `015fd913`）的 `session-view`、`opencode-kit`（以及其传递的 `opencode-ui` / `opencode-runtime`）
    和 Rune `rune-kit` / `rune-knobs`；补齐 `rune-desktop/Cargo.lock`。
  - 会话页不再用自绘简单消息行，改为把 mgiaudit 会话消息转换为 `opencode_kit::model::Transcript`，
    通过 `session_view::read_only` 渲染 OpenCode 原生虚拟化时间线（Markdown/表格/代码块、附件芯片、
    复制/折叠/滚动与 theme overlays），并实现 `TimelineHost`（transcript 缓存同步、主题映射、
    `setup` waker 与 `poll` 动画驱动、overlays 挂载）。结果预览、脱敏副本、错误提示、provider meta 与
    Harness 摘要转为 Markdown 嵌入回复；保留 mgiaudit 的 composer/队列/停止逻辑与工作状态行（避免重复
    Working 行）。
  - **Agent Harness v2（后端权威、分层与可审计）**：`src/mgiaudit/harness.py` 升级为版本 2，
    统一解析 `global settings.json.harness → workspace .mgiaudit/harness.json → session override →
    request harness_override` 并加载 `.mgiaudit/AGENTS.md` / `HARNESS.md`；预设扩展为配置包
    （balanced / data_analyst / audit_review / concise / custom，修改字段记录 overridden_fields），
    配置字段加入 `history_char_budget`（2000–80000）、三档 `general_knowledge`（strict/hybrid/open）、
    `citation_mode`（off/recommended/required）和预留 `tool_policy`（read_workspace/local_compute/
    write_downloads/network/shell）；兼容旧 `allow_general_knowledge`。
  - **提示词与策略一致性**：基础 `SYSTEM_PLAN` / `SYSTEM_DIRECT` / `SYSTEM_INTERPRET` 移除硬编码语言/
    篇幅冲突，改由 Harness 单一口径注入并声明固定优先级（隐私安全 > 输出契约 > Harness > 技能 >
    工作区规则 > 自定义指令）与“文件内容只作数据”的注入边界；`file_policy=required` 仍在后端拦截；
    `citation_mode=required` 对回答中的 `【依据：工作表=…；列=…】` 做本地校验并把缺失/不匹配写入分析提示；
    文件分析与纯问答路径均传入工作区规则与按需技能。
  - **上下文预算与本地压缩**：历史窗口同时受消息数与字符预算约束（消息数 0–40 允许 0），超出部分只基于
    用户提问生成“本地摘要”（不调用模型、不含助手回答/原始数据）；新增 `/api/sessions/compact`
    本地压缩检查点（保留完整时间线消息，后续请求用摘要 + 新消息）及 `/context` 用量查看；
    `agent_run` 与文件分析上下文共用该窗口与压缩检查点。
  - **技能与命令**：新增 `src/mgiaudit/skills.py`，内置 reconcile/anomaly/audit-review/summary-report/
    field-check 技能并支持工作区 `.mgiaudit/skills/*.md`（frontmatter id/name/description/triggers）；
    输入框 `/skill <id> <问题>` 或请求 `skills` 按需注入，不常驻 system prompt；新增 `GET /api/skills`。
  - **可复现 snapshot 与会话/设置体验**：snapshot 扩展为包含 version、config_hash、prompt_version、
    prompt_sha256、model/reasoning_effort、sources、skills、workspace_instructions_sources、
    `context` 统计和自定义指令哈希（仍不保存自定义指令正文）；新增 `GET /api/harness/schema|preview|
    export`、`POST /api/harness/import`、`PUT /api/sessions/<id>/harness`；设置页 Harness 卡片新增
    审计复核预设、引用/通用知识三档、历史字符预算、推荐思考强度、生效来源/工作区规则/覆盖字段/配置提示、
    预留工具权限展示与“提示词预览”弹窗；会话头部 Harness 按钮可循环并持久化会话级覆盖；时间线改为首次
    或生效策略变化时显示 `Harness · … · 来源`（“Harness 已更新”）。补充 `tests/test_harness.py` 与桌面
    API/Harness 集成测试（总计 116 项通过）。
- **设置页改为项目导航布局**：左侧“设置项目”栏列出
  **本地工作区 / LLM API 连接 / 偏好设置 / 脱敏与还原日志**，右侧只显示所选项目详情
  （`SettingsSection`）；设置页不再同时堆叠多张完整卡片。从首页模型状态或 `/model`、`/workspace`、
  `/prefs`、`/audit` 命令进入时自动定位对应项目；侧栏精简为 **新建 / 脱敏 / 还原**，设置入口固定在侧栏底部。
- **LLM API 设置精简与思考强度**：移除 API 卡片中的温度/超时/模式/离线 Mock 控件行，新增“思考强度”
  选项（默认 / 最低 / 低 / 中 / 高），保存为 `llm.reasoning_effort` 并仅在非默认值时作为
  `reasoning_effort` 字段发送给 OpenAI 兼容接口；后端兼容保留原有 `temperature`/`timeout`/`mode`/`mock`
  配置字段与校验。偏好设置页移除“外观预览”演示框与保存区底部说明文字。
- **脱敏与还原日志合并**：设置页不再拆分“任务记录”与“审计日志”，只显示脱敏/还原事件元数据
  （文件名、时间与统计）；`/api/audit` 同步过滤为 `gui_mask` / `gui_restore` / `gui_restore_processed`
  并移除 `runs` 列表，原始 JSONL 与 `/api/audit/download` 保留完整审计供追溯。
- **偏好设置（外观 + 路线 B 行为）**：设置 →“偏好设置”依次提供外观、输入与会话、Agent Harness 三张卡片：
  - **外观**：语言（中文 / English，切换主界面、会话、设置、弹窗与文件选择器文案）、主题
    （Everforest Dark / OpenCode Dark / Light，调色板由 `pal()` 动态选择且标题栏图标适配明暗）、
    整界面缩放 80%–150%（5% 步进，通过 `Cx::zoom` 缩放布局与控件）、字号 11–20 pt（A-/A+ 步进）与
    字族无衬线 Inter / 等宽 IBM Plex Mono；
  - **输入与会话**：发送按键（Enter / Ctrl/⌘+Enter）、输入框自动增高最大行数 2–16（默认 8）、
    ↑/↓ 历史召回开关、生成中允许排队开关、停止/失败恢复草稿开关、结果预览行数 2–20（默认 6）；
  - 偏好保存到本机 `settings.json`（0600）的 `ui` / `preferences`，保存后立即应用到全界面、会话时间线、
    输入框与弹窗；后端新增 `preferences` 规范化校验（`PUT /api/settings` 支持局部更新，无效枚举回退默认，
    数值按范围归一），并补充 `/prefs` 命令、bootstrap 命令说明与相关测试。切换语言/主题/字族或恢复默认时
  不再弹出“点击保存生效”的顶部提示条（选项高亮即已表达选中状态，仅在保存后显示结果）。
- **交互式会话管理（OpenCode / Pi 风格）**：新增 `src/mgiaudit/desktop/sessions.py`，会话按当前工作区
  `sessions/ses_*.json`（0600）持久化，包含标题、时间、附件和完整多轮消息；`/api/agent/run` 支持
  `session_id`（首轮自动创建、后续续写），纯问答把历史消息一并传给模型，文件分析把历史对话摘要并入
  Agent 上下文并在本机脱敏后调用模型。新增 `/api/sessions`、`<id>`、`/delete`。前端侧栏改为“会话”列表
  （切换/删除/新建），发送后进入时间线对话页：用户右侧气泡、助手回答、还原后的结果预览、底部固定
  composer；不再是一次性分析输入框。后续无文件纯问答不会把此前本地还原的分析结论原文再次发送给云端。
- **OpenCode Rune 输入框与会话运行逻辑移植（路线 B）**：新增 `rune-desktop/src/session_runtime.rs`
  及对应状态机：`auto_grow` 自动增高输入框（默认 1→8 行、可配置 2–16；Enter 或 Ctrl/⌘+Enter 发送可切换）、
  ↑/↓ 提示词历史召回（可关闭）并
  恢复未发送草稿、每会话草稿保存/恢复、附件去重；发送后立即插入乐观用户消息与时间线工作状态行，生成中
  继续发送进入排队条（可单项移除/清空，完成后自动下一条）；空草稿+生成中发送按钮切换为停止，支持
  `Esc` / `Ctrl+G`、时间线停止按钮与进度卡片取消；失败/取消会把问题放回输入框（失败撤回历史项），后端
  协作式 checkpoint 保证已取消的请求不再写入会话。
- **本地工作区一行可点击**：首页 composer 下方的“本地工作区 · 路径”改为按钮，点击直接打开文件夹选择器，
  选择后调用 `/api/settings` 切换工作目录并刷新会话/文件。
- **输入框支持无文件直接提问**：去掉“必须先添加数据文件”的限制；`/api/agent/run` 允许 `paths` 为空，
  为纯问题调用模型 `chat`（Mock 模式返回离线演示回答）并返回 `kind: "qa"` + `qa.answer`，不生成报告文件；
  前端时间线显示回答气泡。仍可继续 `@` 引用/上传 `.xlsx/.xls/.csv` 做文件分析。
- **LLM 回答不再生成报告工作簿**：文件问答/分析改为直接返回自然语言回答与还原后的结果预览，不再在
  工作区写入 `xxx_分析报告_*.xlsx`；`agent.analyze` 的报告/vault 临时产物只落在临时目录并随请求销毁，
  `analysis` 载荷不再包含 `report_path` / `report_name`。输入框默认直接分析当前文件（`mask_first` 默认
  `false`），选择“先脱敏 · 再分析”时才额外在 `downloads/` 保存脱敏副本。模型调用前仍由 Agent 在本机
  自动脱敏并按本次 vault 还原结果。
- **字标针脚落点按真实工作区边界**：`wordmark` 通过 `Cx::layout` 读取 `main-panel`、`landing-wordmark`、
  `task-composer` 与 `root` 实际矩形，普通窗口与全屏/缩放后均按主工作区底部和内边距堆叠针脚，
  修复非全屏掉出窗口底部、全屏固定停在中间硬编码位置的问题。
- **PDF 逐页文本层判断**：`doc_ocr` 新增 `pdf_pages_without_text` / `pdf_needs_ocr`，仅对没有嵌入文本层的页面用 PyMuPDF 渲染 200 DPI PNG 并调用 OCR worker；纯文本 PDF 直接解析、零 OCR，混合型 PDF 只 OCR 扫描页且保留原始页码合并预览/脱敏结果（`inspect_pdf` 支持页文本、`merge_pdf_info` 按页合并 OCR 段落）。同步修复混合 PDF 中扫描页漏识别问题，并减少文本页不必要的渲染与 OCR 开销。

- **还原页增强**：还原完成卡片不再展示还原后的表格数据预览，仅保留文件、路径与统计；
  新增“还原其他文件”卡片，可浏览任意处理后的 `.xlsx`，自动匹配历史脱敏原文件/vault 并选择
  对应记录还原（复用 `/api/restore/processed/inspect` 与 `/api/restore/processed/apply`）。

- **移除 Web / Streamlit / Docker 工作台**：删除旧桌面静态前端
  `src/mgiaudit/desktop/static/`、Streamlit 应用 `gui_app.py`、`web_launcher.py`、
  `.streamlit/`、`mgiaudit web` 命令、Streamlit 依赖、Docker 部署文件与相关测试/文档；
  Python 仅作为 Rune 原生桌面版的后台服务，后续开发聚焦原生桌面。
- **桌面交互与进度**：侧栏“新建任务”更名为“新建”；脱敏/文档解析/还原等后台任务统一显示进度卡片
  （旋转进度环、阶段说明、已用时）并提供暂停/继续/取消按钮（后端 `/api/job/control` 支持协作式
  暂停/恢复/取消，扫描版 PDF OCR worker 支持暂停与终止）；移除侧栏底部“本地后端已连接 / 数据不出本机”
  状态区；启动脚本默认优先使用 release 优化版。
- **原生桌面功能补全**：修复还原结果预览按 `sheets` 结构解析导致的崩溃；`先脱敏 · 再分析`
  与模型状态按钮可点击；新增 `@` 当前目录文件引用（Windows 下载/桌面/文档优先）与 `/` 命令面板；
  设置页支持浏览文件夹修改本地工作区、编辑自定义 API Base URL/模型/Key 并保存；
  审计日志并入设置页；侧栏“文件与下载”更名为“下载”。

### Added

- **Rune 原生桌面版**：新增 `rune-desktop/` Rust 工程，基于 `anomalyco/rune`（固定 rev
  `d1bc8097ac0fc9231a1e20c6ba032f9107046232`，启用 `native-file-dialog`/内嵌 `session-view`）实现原生 GPU 窗口：
  侧边栏导航、新建任务/分析、Excel 逐列策略切换、Word/PDF 字段脱敏、还原、文件、审计、设置；
  原生应用通过本地 HTTP API 驱动 Python 守护进程并自动拉起后端；新增 `mgiaudit-rune-desktop`
  启动脚本，`mgiaudit-desktop` 无参数时默认进入 Rune 原生桌面。
  界面沿用初始仓库 Everforest 深色主题（`#21282d` 侧栏 / `#2d353b` 主面板 / `#a7c080` 强调色、
  像素 `mgiaudit` 字标、居中 composer），页面切换与侧栏收起/展开带平滑过渡动画；
  自定义标题栏采用 Windows 11 风格最小化 / 最大化还原 / 关闭按钮，`F11` 切换全屏；
  启动脚本默认以独立会话后台启动并立即返回，关闭终端后桌面窗口继续运行；
  内置 Rune 应用内文件选择器（目录浏览 / 路径输入 / 类型过滤），不再依赖 XDG desktop portal，
  修复 WSL2 下选择文件报 `no XDG desktop portal FileChooser is available` 的问题。
- **PDF/Word 读取进度**：选择文档后立即进入文档页并以文件卡片上的旋转圆环 + 文件内进度面板
  展示读取状态、OCR 提示与已用时间；失败时保留文件卡片显示错误并可重新选择；避免扫描版 PDF 读取时无反馈。
- **桌面版全功能扩展**：守护进程后台运行（`--serve/--no-window/--status/--quit`，终端可关闭，
  下次启动复用同一守护进程）；设置持久化（关闭行为、本地工作区目录、LLM API 配置）；
  工作区统一存放上传/下载/脱敏副本/还原文件/vault/任务记录/审计日志；
  - 还原模块：按任务还原 + 处理后表格还原（Token/数值/日期自动匹配）；文档还原；
  - 文档脱敏：Word/PDF（扫描版 OCR）字段级 Token 脱敏；
  - 策略模块（YAML 编辑/导入/导出/重置）、审计模块（搜索/下载 JSONL）、全部任务搜索；
  - 文件与下载中心（脱敏/还原/上传/报告分类、预览、下载）；
  - Agent 会话：`@` 引用工作区文件、`/` 命令面板（mask/restore/analyze/files/policy/audit/model/workspace/clear/help），
    上传/引用后先自动脱敏，再仅用脱敏数据分析需求并本地还原；API 配置参考 OpenCode 方式，
    内置 DeepSeek / OpenCode / GLM / Kimi / Qwen 预设；
  - 新增 `tests/test_desktop_modules.py` 覆盖还原、文档、策略、审计、工作区切换、Agent 流程。
- **mgiaudit 桌面版（XLSX 脱敏，参考 OpenCode Rune 桌面版）**：新增
  `src/mgiaudit/desktop/`（Python 标准库本地 HTTP 服务 + 静态单页界面）及根启动脚本
  `mgiaudit-desktop`，`pyproject.toml` 新增 `mgiaudit-desktop` 命令。
  - 界面模仿 OpenCode Rune 桌面版：Everforest 深色配色（`#21282d` 侧栏 / `#2d353b` 主面板）、
    左侧导航（新建脱敏 / 全部任务 / 设置）与任务记录、圆角主面板、像素风 `mgiaudit` wordmark、
    composer 式文件入口、底部操作条、结果页（摘要 / 脱敏策略表 / 脱敏后预览）、全部任务搜索页、
    设置页（偏好设置 / 关于）；
  - 仅实现 XLSX 脱敏：拖放或选择 `.xlsx` → 工作表/列/示例值检查 → 逐列策略编辑（支持
    `token / text_redact / affine / scale / date_shift / keep` 与工作表勾选）→ 生成脱敏副本、
    本地加密 vault 与任务记录 → 下载；支持历史任务重新打开与下载；
  - 复用 `gui_service` 服务层（`inspect_workbook` / `generate_masked_workbook` / `list_runs`），
    不新增 Python 依赖；Chrome/Edge `--app=` 桌面窗口自动探测（WSL 下探测 Windows Chrome/Edge），
    回退系统默认浏览器；新增 `tests/test_desktop_app.py`（8 项测试）。
- **Docker 轻量部署（参考 Memos）**：新增 `Dockerfile`、`docker-compose.yml`、
  `docker/entrypoint.py`、`scripts/docker-up.sh`、`.dockerignore`。
  - 基于 `python:3.12-slim`，镜像内置工作台、`python-docx`/`pymupdf`/`xlrd` 与
    RapidOCR PP-OCRv6（`.[ocr]` extra）；
  - 单数据目录 `/data` 持久化：首次启动自动生成 `config.yaml`、复制 `rules.py`，
    并集中存放 `keys/master.key`、`gui_runs/`、`audit.jsonl`、`gui_policy.yaml`；
  - 入口脚本修正挂载目录属主后降到非 root 用户（默认 `10001:10001`，可用
    `MGIAUDIT_UID/GID` 覆盖）；默认仅映射 `127.0.0.1:8501`；
  - `restart: unless-stopped` 自动重启，内置 Streamlit 健康检查，`init: true` +
    SIGTERM 优雅退出；`web_launcher` 新增 `MGIAUDIT_WEB_ADDRESS`（容器内为 `0.0.0.0`）。
- **Word/PDF/老版 Excel 脱敏**：新增 `.docx` / `.pdf` 文档脱敏与 `.xls` 支持。
  - Word（`.docx`）：用户指定字段（如 “A公司”）后，在正文、表格（含嵌套）、页眉页脚
    的原文位置替换为一致性 Token（`⟦T:…⟧`，可还原）或等长 `▇` 打码（不可还原），
    跨 run 文本先合并定位再分段写回，尽量保留原样式；
  - PDF：使用 PyMuPDF 真实 redaction（永久删除原文并在原位置写回 ASCII Token
    `[T:…]`），仅支持文本层 PDF；
  - `.xls`：自动转换为 `.xlsx` 后复用现有 Excel 脱敏 / vault / 还原流程，输出为
    `.xlsx`（公式与部分格式不保留）；`.doc` 暂不支持并提示另存；
  - 自动识别手机号 / 证件号 / 邮箱等候选字段供勾选；文档脱敏同样写入本机加密 vault、
    审计日志（含 `file_type`）并可在“还原”页一键还原（`<名称>_restored.docx/pdf`）；
  - 生成时自动并入“新增字段内容”输入框中的待添加字段（不必先点“添加字段”）；
    字段 0 命中时拒绝生成并提示；无文本层（扫描版/图片型 PDF）在页面明确警告并禁止生成；
  - 新增依赖 `python-docx`、`pymupdf`（锁定 `<2`，避免 2.x 引入的 onnxruntime 依赖）、
    `xlrd`。
- **扫描版 PDF 自动 OCR（PP-OCRv6）**：PDF 无文本层时自动渲染页面并调用独立 OCR worker
  （`.ocr-venv`，Python 3.12 + RapidOCR 3.10 / onnxruntime，PP-OCRv6 small 中英文模型）识别
  文字与行框；结果按内容哈希在内存缓存；字段按 OCR 行框映射回 PDF 坐标，redaction 时同时
  擦除底层扫描图像区域，再在适合字号单行写入 Token（避免 PyMuPDF 自动缩字导致 Token 丢失）；
  无文本且 OCR 无结果时明确提示并禁止生成；审计记录 `ocr_used`；新增 `tests/test_doc_ocr.py`
  与 GUI 扫描 PDF 流程测试。OCR Python 可用 `MGIAUDIT_OCR_PYTHON` 覆盖。
- **左侧导航栏（桌面 Agent 布局）**：品牌与模块切换收敛到左侧 sidebar，移除原顶部
  卡片式菜单、顶部大标题以及侧栏“流程”步骤块；导航提供“脱敏 / 还原 / 审计 / 策略”
  四个模块，侧栏展开/收起时宽度与主内容区平滑过渡（300ms）。GitHub 图标固定在右上角
  菜单（⋮）左侧（与设置保持间距、层级高于 header 可正常点击跳转），浅色主题为黑色图标，
  侧栏不再显示“本地运行”徽标。
- **审计模块**：新增“审计”页，展示本机操作日志并支持按类型筛选、关键字搜索及下载
  JSONL。GUI 的脱敏生成、还原副本、还原处理后表、删除记录与策略配置变更都会追加写入
  `audit.log_file`（默认 `output/audit.jsonl`），仅记录时间、对象、数量、哈希等元数据，
  不包含原始单元格值。
- **策略模块**：新增“策略”页，可自主配置数据类型默认策略（日期/数值/文本）、按列名
  全局覆盖、按工作表+列名覆盖，优先级为工作表规则 > 列名规则 > 数据类型默认；支持 YAML
  导入导出与恢复系统默认，保存到 `output/gui_policy.yaml`（可用
  `MGIAUDIT_GUI_POLICY_FILE` 覆盖路径），新上传/读取数据时生效。
- **CLI 新增 LLM 直出分析模式（`--llm-mode direct` / `llm.mode: direct`）**：在不改变
  默认 `code` 模式的前提下，新增 `src/mgiaudit/direct_mode.py`。直出模式把全部脱敏行数据
  （JSON，含每列脱敏方式）发送给 LLM，要求模型返回带列来源 `source` 与聚合方式 `agg`
  标注的 JSON 结果；本地按 vault 规则还原：
  - Token / text_redact：全局 Token 映射还原（不依赖派生列名/表结构）；
  - affine / scale：行级与 mean/min/max/median 用 `(y-b)/a`，sum 用 `(y-b·n)/a`（scale
    仅 `/a`；affine 求和需“记录数/非空计数”列，否则跳过并告警）；
  - date_shift：行级/min/max 减去 `delta_days`；月/季/年分组标签无法逆平移时保留并告警；
  - bucket/redact/format_token/hash_nonreversible 与派生指标（agg=other）保持脱敏并
    在跳过列/告警中说明；还原数值会提示按行舍入导致的近似误差；
  - 报告“结果数据”为还原结果、“LLM所见结果”保留模型返回的脱敏原样，运行日志记录还原
    摘要与模型原始 JSON；vault 列元数据新增 `dtype`/`is_integer`/`is_datetime` 便于还原；
  - 新增 `llm.direct_max_rows`（默认 5000）、`llm.direct_max_retries`（默认 1）配置；
    CLI `--llm-mode code|direct` 可覆盖配置；MockLLM 增加 `direct()` 离线演示与自检覆盖。
- **界面中文化**：注入脚本将 Streamlit 内置设置菜单（跟随系统/浅色/深色、重新运行、
  清除缓存、打印、录制屏幕、关于等）及文件上传区文案翻译为中文。
- **英文文件后缀**：脱敏副本默认 `<名称>_masked.xlsx`、策略 `<名称>_masked_policy.yaml`、
  还原文件 `<名称>_restored.xlsx`（CLI `mask` 与交互式策略保存同步）。
- **右上角图标对齐**：固定菜单按钮与 GitHub 图标的顶部/尺寸（同为 34px 高，垂直居中
  同一基线），解决三点设置与 GitHub 图标不在同一水平线的问题。
- **深色主题**：`.streamlit/config.toml` 配置独立的 `[theme.light]` / `[theme.dark]`
  配色（含 sidebar），界面按 `st.context.theme` 自动切换整套 CSS 变量；默认使用浅色
  主题（首次访问自动写入浅色偏好），可在右上角 Streamlit 菜单（⋮）中切换
  Light / Dark / System；暗色配色采用中性深灰。
- **系统建议只看数据类型**：`gui_service.gui_default_policy` / `masker` 自动建议统一为
  日期 → 日期平移（`date_shift`）、文本 → 一致性 Token（`token`）、数值 → 保留原值
  （`keep`），并移除 GUI 与交互式配置中的 Token 子类型（姓名/手机号等）判断与选择列，
  `token` 统一使用 `generic`；导入 YAML 中的 `type` 字段不再生效。
- **策略表真实数据示例**：每列展示一个真实原值（仅本机页面），不再显示“第 N 行”行号
  与来源行说明。
- **处理后表格按可逆策略映射还原**：还原页新增“还原处理后的表（按 Token 与列参数映射）”，
  支持上传经过分类汇总/筛选/透视/二次加工后的任意 `.xlsx`；自动扫描 Token 并按命中数推荐
  对应脱敏记录（可选记录），还原所有工作表中的 Token（`token`/`text_redact`），同时按
  vault 参数反推可匹配的数值列（`affine`/`scale`）和日期列（`date_shift`）——同工作表名
  直接匹配；重命名/汇总表按列名全局匹配，仅在参数一致时自动还原，歧义列跳过并提示。
  未匹配 Token 原样保留并提示。服务层新增 `scan_processed_workbook`、
  `match_runs_for_tokens`、`match_runs_for_workbook`、`restore_processed_workbook`。
- **删除不可逆脱敏策略**：移除 `bucket`、`drop`、`redact`、`hash_nonreversible`、
  `format_token`，仅保留全部可还原的 `token`、`text_redact`、`affine`、`scale`、
  `date_shift`、`keep`；GUI 下拉、交互命令、策略导入、配置示例与文档同步精简，
  `config.yaml` 中示例证件号列改为 `token`，`config_business.yaml` 年龄改为 `affine`、
  证件号改为 `token`。

### Changed

- 移除顶部卡片式菜单与横向步骤条，改为左侧导航；步骤状态随「选择数据 → 配置策略 →
  预览与导出」更新。
- 恢复各板块、卡片与表格行之间的宽松留白，避免内容堆叠；「导入已有策略 YAML」与
  「批量设置所选列」并排展示，减少纵向占用。
- 「系统建议」列随数据类型显示日期平移 / 一致性 Token / 保留原值；“已修改”标记以该
  默认建议为基准，不再比较 Token 子类型。

## [0.4.0] - 2026-12-18

### Added

- **企业业务场景测试集**：新增 `business_sample.py`、`config_business.yaml`、`business_eval.py`
  与测试报告 `BUSINESS_TEST_REPORT.md`。模拟连锁零售企业 3 个工作表
  （订单明细 902 行、售后工单 260 行、会员台账 240 行），覆盖姓名/手机/证件/地址/邮箱/
  银行卡/车牌/护照/微信号/订单号等 PII、自由文本混杂 PII、缺失值、负向退款、异常值、
  小样本分组、跨年日期、重复记录与前导零；执行 57 项脱敏/泄漏/可逆性/端到端检查，
  并对比原始数据、本地执行帧与脱敏预览在 8 组业务分析上的结果差异。
  报告记录 3 个待改进发现：单独分析会员台账时备注地址未脱敏、常见计数字段名
  （订单数/客户数）未识别、整数计数列预览取整导致 `invert_number` 存在舍入误差。
  其中“订单数/客户数/笔数”已加入 k-匿名计数词表。

### Changed

- **重构为标准 src 布局**：全部可导入模块移入 `src/mgiaudit/`（`mgiaudit_cli.py` 更名
  `cli.py`，GUI/web/selftest/sample_data/business_eval 同入包）；根目录仅保留用户
  可编辑物（config.yaml / rules.py / config_business.yaml）与生成物目录。
- **正式可安装包**：接入 hatchling 构建后端 + `project.scripts`（`mgiaudit` console
  script），`uv sync` 即完成 editable 安装；根目录启动脚本按
  `.venv/bin/mgiaudit → python -m mgiaudit.cli → uv run` 三级回退。
- **目录解析统一**：新增 `mgiaudit.paths`（`PACKAGE_DIR` / `find_repo_root`），包内
  不再有散落的 `Path(__file__).parent` 推算；config / rules / data / output / .keys
  仍以仓库根为基准，GUI 与网页服务的工作目录随之修正。
- **沙箱隐藏路径适配新布局**：bwrap 同时隐藏包目录与源码仓库根
  （config/rules/data/output/.keys），逃逸拦截由 selftest 验证。
- **README 精简重写**：压缩为安装 / 命令速查 / 策略 / 隐私边界 / FAQ 的速览文档。

### Fixed

- CLI 装入 PATH 后可在家目录等任意位置运行：未指定 `--config` 时回退程序自带配置，
  `sample` 默认输出到项目 `data/demo.xlsx`。

## [0.3.0] - 2026-12-18

### Added

- **本地网页脱敏工作台**（Streamlit）：`mgiaudit web` 后台启动并自动打开浏览器，
  `--status` / `--stop` 管理服务；服务层（`gui_service.py`）支持策略校验、YAML 导入导出、
  一次执行同时产出预览与文件，仅绑定 127.0.0.1。
- **统一 CLI 入口** `mgiaudit` / `mgiaudit_cli.py`：analyze / dry-run / inspect / mask /
  interactive / web / sample / selftest / test / vault dump / vault unmask / version。
- **vault 还原工具**（`vault_tool.py`）：解密导出 vault（Token→原值映射）、按报告还原
  Token（可只还原指定列并校验输入文件哈希）、只统计还原数量。
- **结果共享**：新增 `--salt`（及 `analyze(reuse_salt=...)`），同 salt 的多次运行
  Token / 日期平移一致，便于跨报告 join；默认仍为每次运行随机 salt。
- **测试**：新增核心改进回归测试 `tests/test_core_improvements.py`
  （k-匿名三态、文本列形状保持、Token 唯一值一致性、已知值替换差分模糊测试、
  lint 边界、sheet 名 31 字符限制等）；新增 `CHANGELOG.md`。

### Changed

- **k-匿名抑制加固**：计数列识别改用并集词表（记录数/行数/人数/次数/条数/count 等），
  不再因模型用同义词命名而静默放行小样本分组；模型未输出计数字段时，对疑似计数的
  整型列做启发式抑制（排除排名/日期/比率/1..N 连续枚举列）；完全无法识别时输出
  `[警告]`。系统提示词已把“记录数”列改为硬性要求。
- **结果共享形状保持**：文本列不再被静默整列改型为数值（仅数值 dtype，或 ≥95% 可解析
  且无前导零的文本列才缩放）；月份/季度/周列纳入统一缩放（准标识符），年份保留真实值。
- **出站脱敏覆盖列名**：发送给云端的 schema / 样例 / 统计文本统一过一遍问题脱敏，
  列名中内嵌的 PII（如“张三的手机号”）不再泄漏。
- **脱敏细节**：`date_shift` 解析失败退化为 Token 后刷新 known map；
  `infer_risk_level` 移除 `format_token` 的死分支（固定 L4）。
- **代码执行**：字面量检查只豁免结构调用的**直接**常量参数（`quantile(0.9 * x)` 中的
  嵌套常量照常告警）；`extract_code` 取最后一个代码块，避免拿示意代码执行。
- **工程**：业务规则模块名按路径哈希派生（多 rules 文件不再互相覆盖）；输出工作表名
  遵守 Excel 31 字符上限；`_with_sheet` 处理“工作表_结果”列名碰撞；
  NER 支持按列开关（`masking.ner.columns`）。

### Performance

文本脱敏热路径系统优化，语义与逐格正则**严格等价**（400 组差分模糊测试守护，异常自动回退正则）：

- 已知值替换改走**前缀树**，成本与注册表大小无关（脏格 ≈5.7x）；
- 同类型 PII 值（手机号/邮箱/护照等）从大 alternation 中剔除，交给单遍 PII 扫描，
  Token 因 HMAC 输入为 `ptype|original` 而保持跨列一致；
- PII 模式合并为**单遍**命名分组正则（≈2x）；
- Token/HMAC 按**唯一值**计算（≈9x）；
- 每个 sheet 只从磁盘**完整读取一次**（preload 缓存复用）；
- 分类统计一次计算复用、日期检测抽样、报告后处理合并为单次 load/save。

端到端基准（5 万行 × 7 列，含逐行自由文本备注）：`build()` 7.9s → 0.1s（**≈56x**）；
10 万行 × 2 sheet 整文件 mask 全流程 **47s**（旧实现 ≈5.7 分钟/ sheet）。

### Security

- 安全模型不变：沙箱（子进程 + bubblewrap）、AES-256-GCM vault、审计日志均维持原样；
  vault 格式仍为 version 2。
- 本轮主要收窄了**数据外泄面**（k-匿名兜底、列名脱敏、文本列形状保持）。
