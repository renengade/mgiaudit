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

## 快速开始

```bash
datamask sample                              # 生成 data/demo.xlsx
datamask analyze data/demo.xlsx --mock       # 离线完整闭环（MockLLM）
datamask dry-run data/demo.xlsx              # 只预检策略与风险，不调 LLM
OPENAI_API_KEY=sk-... datamask analyze data/demo.xlsx --question "分析关键规律"
datamask web                                 # 本地网页工作台（Streamlit）
```

## 命令

| 命令 | 作用 |
|---|---|
| `datamask analyze <xlsx>` | 完整分析：脱敏 → LLM 规划 → 本地执行 → 报告 |
| `datamask dry-run <xlsx>` | 只输出策略建议/风险提示/数据画像 |
| `datamask inspect <xlsx>` | 只读表头与自动识别策略 |
| `datamask mask <xlsx> --policy p.yaml` | 按策略脱敏另存副本 |
| `datamask interactive <xlsx>` | 交互逐列选策略，确认后脱敏 |
| `datamask web` | 网页工作台（`--stop` / `--status` / `--no-browser`） |
| `datamask vault dump/unmask` | 解密导出 vault / 还原报告 Token |
| `datamask selftest` / `test` / `sample` | 离线自检 / 一致性测试 / 生成演示数据 |

网页工作台为左侧导航的桌面式布局：默认浅色主题、仅对识别出的敏感列脱敏（日期/数值/分类等数据类型默认保留原值），支持浅色/深色主题（可在右上角 ⋮ 菜单切换），策略表只展示真实原值示例、不显示行号。

常用参数：`--sheets "A,B"`（多表）、`--question`、`--mock`、`--salt <值>`（跨运行
Token 一致）、`--masked-report`（报告保留 Token）、`--sandbox bwrap|none`、
`--show-prompt`（审计发给云端的 payload）。详见 `datamask <命令> --help`。

## 脱敏策略

`config.yaml` → `masking.columns` 配默认列策略，`masking.sheets.<sheet名>.columns` 按表覆盖。

| 策略 | 说明 |
|---|---|
| `token` | 一致性 HMAC Token（可逆，写 vault），保分组/计数/跨表对齐 |
| `hash_nonreversible` | 同上但不可逆，不写 vault |
| `format_token` | 保留前后缀的格式 Token，不可逆 |
| `affine` / `scale` | 数值 a·x+b / a·x（仅脱敏预览；本地执行用真值） |
| `date_shift` | 日期统一平移 δ 天（仅预览；本地执行用真值） |
| `bucket` | 分桶泛化（bins / step / quantiles） |
| `text_redact` | 自由文本中的 PII 替换为 Token |
| `redact` / `drop` | 整列打码 / 整列移除 |

未配置的列会自动识别（值正则 > 表头语义 > dtype > 文本基数），`kind: auto` 可显式启用。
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
