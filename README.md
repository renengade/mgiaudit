# datamask：Excel 本地脱敏 + 云端 LLM 分析

本地脱敏 → 云端 LLM 只看到 Token 与缩放值 → **本地在原始数据上执行** → 本地还原出报告。

> 大模型要做计算就必须看到数据，而隐私数据不能出本地。datamask 的取舍是：
> **LLM 负责理解和写代码，真正的计算在本地跑**——数值/日期在原始值上计算，
> PII 列用一致性 Token 分组计数，文本列按脱敏形态执行。

## 安装

```bash
uv sync --extra dev          # 首次安装（Python ≥ 3.12，uv 自动装依赖并构建包）
ln -sf "$(pwd)/datamask" ~/.local/bin/datamask   # 挂到 PATH（可选）
datamask version             # 任意目录运行
```

## 桌面版（Rune 风格工作台 + 后台守护进程）

桌面工作台界面参考 **OpenCode Rune 桌面版**（Everforest 深色配色、左侧导航与任务记录、
圆角主面板、像素风 wordmark、composer 式 Agent 输入）。默认以**后台守护进程**运行，
终端关闭不影响服务；关闭窗口行为（后台继续运行 / 直接退出程序）可在「设置 → 偏好设置」选择。

```bash
./datamask-desktop                          # 拉起后台守护进程并打开桌面窗口
./datamask-desktop --no-window              # 只确保后台守护进程运行并打印地址
./datamask-desktop --status                 # 查看守护进程与设置状态
./datamask-desktop --quit                   # 停止后台守护进程
./datamask-desktop --foreground             # 前台运行服务（调试用）
```

- **Agent 输入框（新建任务）**：`@` 引用工作区文件、`/` 调出命令面板（`/mask`、`/restore`、
  `/analyze`、`/files`、`/policy`、`/audit`、`/model`、`/workspace`、`/clear`、`/help`）；
  支持直接上传/拖入文件。引用或上传表格并输入需求后，**第一步先用当前策略完成脱敏**，
  之后仅把脱敏数据交给 LLM 分析（code / direct 模式），结果在本地按 vault 还原并保存报告。
- **脱敏**：Excel（`.xlsx` / `.xls` 自动转换）逐列策略脱敏；Word（`.docx`）/ PDF（`.pdf`，扫描版
  自动 OCR）字段级 Token 脱敏。
- **还原**：按历史脱敏任务一键还原（Token、可逆数值/日期、文档）；上传筛选/汇总/透视后的
  `.xlsx` 自动匹配历史 vault 还原 Token 与可逆数值/日期列。
- **文件与下载**：查看已生成/下载的脱敏文件、还原文件、上传文件、分析报告与日志，支持预览、
  重新下载。
- **策略 / 审计 / 全部任务**：YAML 策略编辑/导入/导出/重置；审计日志搜索与 JSONL 下载；历史任务搜索。
- **设置**：关闭行为、本地工作区目录（上传/下载/脱敏副本/还原文件/vault/任务记录/审计日志统一存放）、
  API 连接（参考 OpenCode API 方式，内置 **DeepSeek / OpenCode / GLM / Kimi / Qwen** 预设，
  OpenAI 兼容 Base URL / Model / API Key / 温度 / 超时 / code|direct 模式 / 离线 Mock）。
- **桌面窗口**：自动探测 Windows Chrome / Edge 以 `--app=` 应用窗口打开（WSL 下自动探测 Windows
  浏览器），未找到时回退系统默认浏览器。
- 说明：Rune 原生的 Rust + CEF 外壳工程（`anomalyco/rune`）需在 Windows 工具链下构建，当前仓库
  先交付完整 Python 守护进程 + Rune 风格界面与桌面窗口启动；原生 Rune 壳工程化在下一步并入。

## Docker 一键部署（参考 Memos 轻量部署方式）

镜像内置 Python 3.12、Streamlit 工作台与 **PP-OCRv6** OCR 引擎（无需另装 `.ocr-venv`），
所有数据（首启生成的 `config.yaml`、`keys/master.key`、`gui_runs/`、`audit.jsonl`、
`gui_policy.yaml`）都保存在 `/data` 一个持久化目录里；默认只监听 `127.0.0.1`，
容器异常退出/重启后自动拉起。

```bash
./scripts/docker-up.sh          # 等价于 docker compose up -d --build，一键构建并后台启动
# 打开 http://127.0.0.1:8501
```

或使用 `docker compose` / `docker run`：

```bash
docker compose up -d --build    # 默认数据目录 ./docker-data，端口 127.0.0.1:8501
docker compose logs -f datamask
docker compose down             # 停止（数据保留在 ./docker-data）
```

```bash
# 不依赖 compose 的单容器方式（与 Memos 的 docker run 一致）
docker build -t datamask:local .
docker run -d --name datamask --restart unless-stopped \
  -p 127.0.0.1:8501:8501 \
  -e DATAMASK_UID=$(id -u) -e DATAMASK_GID=$(id -g) \
  -v ~/.datamask:/data \
  datamask:local
```

可选环境变量：`DATAMASK_PORT`（宿主端口，默认 `8501`）、`DATAMASK_BIND`（宿主绑定地址，
默认 `127.0.0.1`）、`DATAMASK_HOST_DATA`（compose 数据目录，默认 `./docker-data`）、
`DATAMASK_UID` / `DATAMASK_GID`（容器运行用户，默认 `10001:10001`，入口脚本会自动修正
挂载目录属主）。升级：`docker compose build --pull && docker compose up -d`；备份只需复制
数据目录。

## 快速开始

```bash
datamask sample                              # 生成 data/demo.xlsx
datamask analyze data/demo.xlsx --mock       # 离线完整闭环（MockLLM）
datamask analyze data/demo.xlsx --llm-mode direct --mock  # LLM 直出结果 → 本地还原
datamask dry-run data/demo.xlsx              # 只预检策略与风险，不调 LLM
OPENAI_API_KEY=sk-... datamask analyze data/demo.xlsx --question "分析关键规律"
datamask web                                 # 本地网页工作台（Streamlit）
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
| `datamask analyze <xlsx>` | 完整分析：脱敏 → LLM 规划/直出 → 本地执行/还原 → 报告（`--llm-mode code\|direct`） |
| `datamask dry-run <xlsx>` | 只输出策略建议/风险提示/数据画像 |
| `datamask inspect <xlsx>` | 只读表头与自动识别策略 |
| `datamask mask <xlsx> --policy p.yaml` | 按策略脱敏另存副本（支持 .xlsx/.xls；Word/PDF 请用网页工作台） |
| `datamask interactive <xlsx>` | 交互逐列选策略，确认后脱敏 |
| `datamask web` | 网页工作台（`--stop` / `--status` / `--no-browser`） |
| `datamask vault dump/unmask` | 解密导出 vault / 还原报告 Token |
| `datamask selftest` / `test` / `sample` | 离线自检 / 一致性测试 / 生成演示数据 |

网页工作台为左侧导航的桌面式布局：默认浅色主题，提供脱敏、还原、审计、策略四个模块；系统建议按数据类型生成（日期 → 日期平移、文本 → 一致性 Token、数值 → 保留原值），不再细分 Token 子类型；支持浅色/深色主题（可在右上角 ⋮ 菜单切换），策略表只展示真实原值示例、不显示行号。审计模块展示脱敏/还原/删除/策略变更的操作日志（JSONL 元数据，不含原始单元格值）；策略模块可配置数据类型默认策略、按列名/工作表覆盖规则，并支持 YAML 导入导出与重置（保存到 `output/gui_policy.yaml`）。

支持文件类型：`.xlsx` / `.xls` / `.docx` / `.pdf`。`.xls` 自动转换为 `.xlsx` 处理（公式与部分格式不保留，输出为 `.xlsx`）；`.doc` 暂不支持，请先另存为 `.docx`。Word/PDF 采用“用户指定字段”方式脱敏：输入要脱敏的内容（如 `A公司`）或勾选自动识别的手机号/证件号/邮箱等候选值，系统在原文位置替换为一致性 Token（可在本机还原）或等长 `▇` 打码（不可还原）；输出保持原格式（`<名称>_masked.docx` / `<名称>_masked.pdf`），Token 映射写入本机加密 vault，可在还原页一键还原。Word 覆盖正文、表格（含嵌套）与页眉页脚；PDF 使用真实 redaction（删除原文后原位置写回 Token）。**扫描版/图片型 PDF** 在未检测到文本层时自动调用独立 OCR worker（RapidOCR + PP-OCRv6 small）识别文字并按 OCR 坐标覆盖原图区域、写入 Token（跨行断开的字段可能无法匹配）。本地开发环境使用独立 Python 3.12 虚拟环境运行 OCR worker（与主项目 Python 3.15 隔离；Docker 镜像中已内置，无需执行）：

```bash
uv venv --python 3.12 .ocr-venv
uv pip install --python .ocr-venv/bin/python rapidocr onnxruntime
```

可用 `DATAMASK_OCR_PYTHON` 指定 OCR Python 路径，`DATAMASK_OCR_DPI`（默认 200）与 `DATAMASK_OCR_TIMEOUT`（默认 600 秒）调整渲染与超时。

还原页支持上传经过筛选、分类汇总、透视等处理后的 `.xlsx` 表格：自动按 Token 命中与数值/日期列名匹配推荐对应脱敏记录（也可手动选择），还原 `⟦T:...⟧` Token，并按 vault 参数反推匹配到的数值（`affine`/`scale`）和日期（`date_shift`）列；同工作表名优先直接匹配，重命名/汇总表按列名全局匹配（参数一致才自动还原，歧义列跳过并提示）。表格结构和其它单元格保持不变；透视表/公式缓存建议先复制为值再还原。

常用参数：`--sheets "A,B"`（多表）、`--question`、`--mock`、`--salt <值>`（跨运行
Token 一致）、`--masked-report`（报告保留 Token）、`--sandbox bwrap|none`、
`--show-prompt`（审计发给云端的 payload）。详见 `datamask <命令> --help`。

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
（`output/vault_*.enc`），之后可用 `datamask vault unmask` 离线还原任意报告的 Token，
或 `datamask vault dump` 导出明文映射。

## 测试

```bash
uv run --extra dev pytest -q   # 单元与回归测试
datamask selftest              # 端到端离线自检（含沙箱逃逸拦截）
datamask test                  # 三类业务数据的脱敏前后一致性测试
```

## 目录结构

```text
datamask/
├── src/datamask/        # 包：cli / main / agent / masker / mask_flow / risk
│                        #      executor(+worker) / llm_client / vault_tool
│                        #      web_launcher / gui_* / selftest / sample_data
├── rules.py             # 业务规则（用户编辑，LLM 只见签名）
├── config.yaml          # 全局 + 按sheet 脱敏/参数/执行配置
├── datamask             # 启动脚本（→ .venv/bin/datamask → uv run 三级回退）
├── tests/               # 单元 / 一致性 / GUI 测试与业务夹具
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
沙箱与安全模型细节见 `src/datamask/executor.py` 模块文档。
