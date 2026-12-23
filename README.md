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

桌面版基于 **Rune 原生 GPU UI 框架**（[anomalyco/rune](https://github.com/anomalyco/rune)，
Rust，`rune` 依赖固定在 `080b6271`）构建：原生窗口与原生控件由 Rust 渲染，后端复用
本地 Python 守护进程（脱敏 / vault / OCR / 审计）。首次启动会自动拉起守护进程。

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

原生版功能：
- **新建 / Agent**：`@` 列出当前目录文件（Windows 下载 / 桌面 / 文档优先，其次工作区）并引用，
  `/` 调出命令面板（`/mask`、`/restore`、`/analyze`、`/files`、`/policy`、`/audit`、`/model`、
  `/workspace`、`/clear`、`/help`）；支持点击 `+` 或把文件拖入/选择。输入需求后先本机脱敏，
  仅将脱敏数据交给模型分析，结果按 vault 在本机还原并保存报告；`先脱敏 · 再分析` 与模型按钮可点击查看流程/跳转设置。
- **脱敏**：Excel 逐列策略循环切换与生成；Word/PDF 字段级脱敏（候选字段、Token/▇ 打码切换、扫描版自动 OCR）。
  选择文件后进入脱敏工作流时显示进度卡片（旋转进度环、当前阶段、已用时），支持**暂停/继续**与**取消**。
- **还原**：历史记录一键还原本机 vault，安全展示多工作表结果预览。
- **下载**：浏览工作区文件、生成文件、还原文件与报告。
- **设置**：本地工作区可通过文件夹选择器修改（Windows 目录优先，支持 `C:\Users\...` 路径）；
  LLM API 连接支持自定义 Base URL / 模型 / API Key / 温度 / 超时 / code|direct / 离线 Mock，
  内置 DeepSeek / OpenCode / GLM / Kimi / Qwen 预设；审计日志已并入设置页（不再占用侧栏菜单）。
- **界面风格**：沿用初始仓库的 Everforest 深色主题（`#21282d` 侧栏 / `#2d353b` 主面板 / `#a7c080` 绿色强调、
  `mgiaudit` 像素字标与居中 composer），页面切换和侧栏收起/展开均有平滑过渡动画。
- **标志点击动画**：新建页的 `mgiaudit` 像素字标由 5×7 pin 点阵组成，悬停时 `d` 字母孔洞里会探出一双小眼睛；
  点击后整块字标会像 OpenCode Rune 首页的 wordmark Easter egg 一样散开成绿色方块、旋转下落后再弹回重组，
  并带一道横向高亮扫光。
- **窗口控制**：Windows 11 风格自定义标题栏按钮（最小化、最大化/还原、关闭），`F11` 切换全屏。
- **后台启动**：启动脚本默认以独立会话（`setsid` + `nohup`）拉起桌面进程并立即返回，关闭终端后窗口继续运行。
- **应用内文件选择器**：不依赖 XDG desktop portal，可在应用内浏览 Windows 下载/桌面/文档、工作区、
  主目录、根目录或输入 Windows 路径选择 `.xlsx/.xls/.csv/.docx/.pdf`，适配 WSL2 无 portal 环境。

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

支持文件类型：`.xlsx` / `.xls` / `.docx` / `.pdf`。`.xls` 自动转换为 `.xlsx` 处理（公式与部分格式不保留，输出为 `.xlsx`）；`.doc` 暂不支持，请先另存为 `.docx`。Word/PDF 采用“用户指定字段”方式脱敏：输入要脱敏的内容（如 `A公司`）或勾选自动识别的手机号/证件号/邮箱等候选值，系统在原文位置替换为一致性 Token（可在本机还原）或等长 `▇` 打码（不可还原）；输出保持原格式（`<名称>_masked.docx` / `<名称>_masked.pdf`），Token 映射写入本机加密 vault，可在还原页一键还原。Word 覆盖正文、表格（含嵌套）与页眉页脚；PDF 使用真实 redaction（删除原文后原位置写回 Token）。**扫描版/图片型 PDF** 在未检测到文本层时自动调用独立 OCR worker（RapidOCR + PP-OCRv6 small）识别文字并按 OCR 坐标覆盖原图区域、写入 Token（跨行断开的字段可能无法匹配）。本地开发环境使用独立 Python 3.12 虚拟环境运行 OCR worker（与主项目 Python 3.15 隔离）：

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
│                        #   executor(+worker) / llm_client / vault_tool / desktop(后端守护进程)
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
