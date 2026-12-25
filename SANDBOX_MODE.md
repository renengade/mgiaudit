# 方案 C：脱敏工作区沙箱 Agent（设计文档）

> 状态：设计稿（未实施）。与 README 中「方案 A（OpenCode Agent 后端）」并列，作为第二种
> Agent 执行模式并存，不替代方案 A。

## 1. 背景与定位

方案 A 的隐私保证已经做到极致：agent 权限 `*` deny，只有 `mgiaudit_list_datasets` /
`mgiaudit_inspect_dataset` / `mgiaudit_run_code` 三个 MCP 工具，原始文件永远留在
Python 守护进程内，模型只看到脱敏 schema、≤30 行样例与统计。

代价是 agent 成了「盲人写代码」：

- 看不见工作区里的其他文件（多表、多系统导出、说明文档）；
- 没有 shell / 自由检索，跨文件对账只能靠预先挂载的数据集 + pandas；
- 结果预览封顶（`frame_preview` 默认 20 行），大结果集需要多轮切片；
- 复杂任务里模型靠 30 行样例猜 schema，试错轮次多、上限低。

方案 C 的思路：**数据在入口就完成脱敏，agent 直接运行在「只含脱敏副本」的工作区子树里**，
拥有完整 OpenCode 工具链（read / glob / grep / shell 白名单 / 编辑产物），像普通
OpenCode agent 一样自由探索与迭代；产物在出口统一按 vault 还原。数据反正已脱敏，
把「文件工具」还给 agent 并不显著提高泄漏面，却能大幅提高复杂审计任务的分析上限。

| 维度 | 方案 A（窄工具 + 脱敏帧） | 方案 C（脱敏工作区沙箱） |
|---|---|---|
| 模型可见 | 脱敏 schema + ≤30 行样例 + 统计 | 整个沙箱子树的全部脱敏文件 |
| Agent 能力 | 仅 pandas（AST 校验沙箱） | 完整 OpenCode 工具链、多文件、多轮迭代 |
| 隔离强度 | 最强（无文件工具，不依赖路径规则） | 权限规则 + vault 物理隔离 + （可选）容器 |
| 适配场景 | 单表快问快答（快、省、稳） | 多文件对账 / 深度审计（上限高） |
| 成本 | 低（少轮次、少 token） | 高（整文件读入上下文，token 显著增加） |
| 产物还原 | run_code 结果本地还原 | outputs/ 批量按 vault 还原 |

## 2. 目标与非目标

**目标**

1. 同一个守护进程、同一套 vault/脱敏核心，新增「沙箱模式」会话类型；
2. 沙箱 agent 的文件访问被限制在 `<workspace>/sandbox/` 子树内；
3. `keys/master.key` 与 `runs/*/vault.enc` 物理位于 agent 可见树之外；
4. 进入沙箱的每个文件经过「净化管道」（隐藏部件、元数据、文件名）；
5. 会话产物统一还原，还原前做 token 残留扫描，全程进 `audit.jsonl`；
6. 用 `business_eval.py` 对方案 A / 方案 C 做同任务集 A/B 量化。

**非目标**

- 不防「数据主人自己」读原始文件（用户本来就是数据所有者）；
- 不承诺对抗「蓄意高级沙箱逃逸的攻击者」——尽力而为靠权限 + 容器 + 物理隔离；
- 不改变方案 A 的行为与默认体验，沙箱是显式选择的模式。

## 3. 威胁模型与安全边界

攻击面：云端 LLM 供应商与日志被动看到的内容；被脱敏数据中的注入文本
（单元格里的恶意指令）诱导的越界行为；masked 数据本身的准标识符残留。

四层防御（内层兜底外层，外层失效不致命）：

| 层 | 机制 | 防什么 | 失效后果 |
|---|---|---|---|
| L1 物理隔离 | vault/keys 不在 agent Location 子树内 | 任何形式的文件读取逃逸 | 逃逸也只能拿到脱敏数据 |
| L2 进程隔离 | OpenCode sidecar 跑在容器/独立用户（可选，M5） | shell 逃逸读宿主文件 | 降级为 L1+L3 |
| L3 权限规则 | OpenCode permissions：`external_directory` deny + 路径/命令白名单 | 常规越界与误操作 | 防君子防误闯，防不了蓄意 |
| L4 提示与审计 | Harness 规则 + AGENTS.md + audit.jsonl 越界记录 | 引导行为 + 事后追溯 | 无硬保证 |

关键事实（来自 OpenCode V2 文档，设计必须服从）：

- `permissions` 是**有序规则、后匹配优先**的字符串/路径匹配，`shell` 以宿主用户权限
  运行，路径推断是 best effort——**它不是 OS 沙箱**，所以 L1 是真正的安全锚点；
- 路径在 Location 之外时先查 `external_directory`，且**默认放行**——必须显式 deny；
- 无规则匹配时 effect 为 `ask`，headless 客户端无法应答会挂起——沙箱配置必须
  `*` deny 打底 + 显式 allow，做到规则穷尽（与现有方案 A 的写法一致）；
- shell 扫描器无法分析的命令（eval、动态拼接）在有 deny 规则时直接失败；
  因此 shell 只给窄白名单，复杂计算引导走脚本文件或（P2 的）计算工具。

**核心布局决策**：agent 的 Location 指向 `<workspace>/sandbox/` 子树，
`keys/`、`runs/`、`uploads/` 是它的**兄弟目录**——天然在 agent 树外，
vault 保持工作区可移植性（换机器还原不需要挪 key）。

## 4. 工作区布局

```
<workspace>/                       # 现有工作区根（用户可配）
├── sandbox/                       # ★ 新增：agent 的唯一 Location
│   ├── datasets/                  # 脱敏副本（净化后，文件名已脱敏）
│   └── outputs/                   # agent 产物（还原前；agent 可写）
├── keys/                          # master.key（0700，现有逻辑不变）
├── runs/                          # <run_id>/vault.enc + 脱敏副本存档（现有逻辑不变）
├── uploads/                       # 原始文件（agent 不可见）
├── downloads/ reports/ analysis/ sessions/ audit.jsonl
```

实现点：`src/mgiaudit/desktop/settings.py` 的 `workspace_layout()`（252 行）追加
`sandbox`、`sandbox_datasets`、`sandbox_outputs` 三个目录并 `mkdir`；
`apply_workspace()` 追加 `MGIAUDIT_SANDBOX_DIR` 等环境变量供服务层使用。
keys/ 已有 `chmod 0700`，保持。

## 5. 数据流

``用户上传 ──▶ mask_flow/generate_masked_workbook（现有）
        ├──▶ runs/<id>/vault.enc + master.key（现有，agent 树外）
        └──▶ 净化管道（新）──▶ sandbox/datasets/<脱敏文件名>.xlsx
                                     │
沙箱会话 ──▶ opencode_bridge.create_session(directory=<workspace>/sandbox)
             agent：read/glob/grep 允许 sandbox/**；edit 仅 outputs/**；
             shell 白名单；mgiaudit_* 工具按阶段决定（见 §7 P2）
                                     │
             产物 ──▶ sandbox/outputs/*
                                     │
出口 ──▶ /api/sandbox/restore-outputs（新）
             逐文件按 vault 多 run 合并还原 + token 残留扫描
             ──▶ <workspace>/downloads/<还原文件名> + audit 事件
```

### 5.1 净化管道（新模块 `src/mgiaudit/sandbox_hygiene.py`）

脱敏副本写入 `sandbox/datasets/` 前执行：

1. **隐藏部件清理**：用 openpyxl 重存，丢弃 `defined names`、外部链接、
   `docProps` 自定义属性；`core.xml` 的 creator / lastModifiedBy 置空；
   隐藏 sheet 与普通 sheet 一视同仁参与脱敏后**保留**隐藏标志（不丢数据）；
   pivot cache 随重存丢弃（Excel 会重建），如发现引用 pivot cache 的敏感聚合
   在告警日志中提示用户。
2. **文件名脱敏**：脱敏副本改名（如 `订单对账_a7f3.xlsx`），原名→脱敏名映射存入
   vault（还原产物文件名用）。文件名本身可能含客户/项目名，属于敏感面。
3. **放置校验**：写盘前用 `rules.py` 的 PII 正则 + `masker.TOKEN_RE` 反向扫描
   （确认进入的是 token 形态而非原值）；命中即拒绝放置并告警。
4. **格式范围（v1）**：`.xlsx` 与 `.csv`。`.docx/.pdf` 沙箱化列为 P3
   （文档脱敏 `doc_mask.py` 已有字段级能力，差净化与命名）。

### 5.2 沙箱会话

实现点：`src/mgiaudit/desktop/opencode_bridge.py`

- `build_config()`（97 行）在 `agents` 下新增 `mgiaudit_sandbox`（与 `mgiaudit`
  并存，`default_agent` 仍为 `mgiaudit`，按会话选择）：

```jsonc
"mgiaudit_sandbox": {
  "description": "mgiaudit sandbox analyst (masked workspace, file tools)",
  "mode": "primary",
  "model": "mgiaudit/desktop",
  "steps": 40,
  "system": SANDBOX_SYSTEM_PROMPT,
  "permissions": [
    {"action": "*", "resource": "*", "effect": "deny"},
    {"action": "external_directory", "resource": "*", "effect": "deny"},
    {"action": "read",  "resource": "datasets/*", "effect": "allow"},
    {"action": "glob",  "resource": "*", "effect": "allow"},
    {"action": "grep",  "resource": "*", "effect": "allow"},
    {"action": "edit",  "resource": "outputs/*", "effect": "allow"},
    {"action": "shell", "resource": "python *", "effect": "allow"},
    {"action": "shell", "resource": "python3 *", "effect": "allow"},
    {"action": "skill", "resource": "*", "effect": "deny"},
    {"action": "subagent", "resource": "*", "effect": "deny"},
    {"action": "webfetch", "resource": "*", "effect": "deny"},
    {"action": "websearch", "resource": "*", "effect": "deny"}
  ]
}
```

- `create_session()`（490 行）增加 `agent` 参数：沙箱会话传
  `"agent": "mgiaudit_sandbox"`，`location.directory` 传
  `<workspace>/sandbox`（当前传 `work_dir()`）。
- `SANDBOX_SYSTEM_PROMPT`（43 行 `AGENT_SYSTEM_PROMPT` 旁新增）：声明
  「工作区内所有数据均已脱敏；vault 与原始文件在工作区外且不可访问；
  禁止尝试读取上级目录；分析产物一律写入 outputs/；大表用 pandas 脚本处理，
  不要把整个文件读进上下文」。
- 会话记录（`sessions/`）增加 `agent_mode` 字段，时间线摘要显示模式。

### 5.3 出口还原（新端点 `POST /api/sandbox/restore-outputs`）

- 复用 `gui_service.restore_processed_workbook()`（1891 行）的 token 全表替换与
  `affine/scale/date_shift` 按表头反演逻辑，扩展为**多 run 合并还原**：
  token 空间取工作区全部 run 的 `token_map` 并集（token 全局唯一，可直接合并）；
  数值/日期反演按表头在各 run 参数间消歧（复用 `_column_restore_plan` 的
  冲突跳过与 ambiguous 报告）。
- 文本类产物（.md/.csv）：workspace 级 token_map 字符串替换
  （扩展 `agent_datasets.restore_text()`（401 行）为不限 dataset_id 的版本）。
- 文件名还原：脱敏名→原名映射来自 vault。
- **token 残留扫描**：还原后扫描未解析 token（`⟦T:...⟧`），在结果中显式报告
  并写入 audit；残留>0 的文件标记为「部分还原」。
- 还原结果落 `downloads/`（不覆盖同名），预览仅统计不展示内容（与现有还原页一致）。

### 5.4 审计事件（`audit.jsonl`）

新增事件类型：`sandbox.dataset_placed`（净化统计）、`sandbox.session_start`、
`sandbox.tool_summary`（从 `fetch_messages()` 提取 read/edit/shell 调用计数，
复用现有「工具：mgiaudit_run_code ×n」的摘要方式）、`sandbox.boundary_violation`
（OpenCode 返回的 denied 事件）、`sandbox.restore_outputs`（还原统计 + 残留数）。

### 5.5 Harness

沙箱模式走同一套 Harness v2（`harness.resolve_harness`）。工作区
`.mgiaudit/AGENTS.md` / `HARNESS.md`（`load_workspace_instructions`，375 行）
作为受信任规则注入沙箱系统提示之后；优先级顺序不变（隐私安全 > 输出契约 >
Harness > 技能 > 工作区规则 > 自定义指令）。守护进程在会话创建时向
`sandbox/.mgiaudit/` 写入默认沙箱规则（该目录同样对 agent 只读语义）。

## 6. P2 增强（设计预留）

1. **混合计算工具**：沙箱 agent 保留 `mgiaudit_run_code`，新增 `raw` 参数——
   守护进程按注册映射在**原始值帧**上执行 pandas，结果按 vault 脱敏后回预览。
   解决缩放数值/日期 delta 在 agent 直接推理时的量级失真（预算判断、排序、
   阈值筛查）。出口仍是脱敏预览，泄漏面与方案 A 相同。注册映射
   （dataset_id ↔ run_id）存于工作区根 `sandbox-map.json`（agent 树外）。
2. **sidecar 容器化**（Linux：bwrap/docker；Windows：独立本地用户，
   说明文档见 WINDOWS.md 附录）：把 L2 从「可选」变「默认」。
3. **桌面 UI**：对话页方式切换增加「沙箱工作区分析」；下载页展示
   outputs/ 与还原状态；设置页增加沙箱策略开关（shell 白名单编辑）。

## 7. business_eval A/B 评测方案

`src/mgiaudit/business_eval.py` 现有 `check(category, item, passed, detail)` 与
`write_markdown_report()` 骨架直接复用，新增 `--backend a|c|both`：

- **任务集**：≥3 组场景 × 每组 3 个任务，覆盖（a）单表统计（方案 A 优势区）、
  （b）跨两/三个系统导出对账（CRM↔OMS 订单，方案 C 优势区）、
  （c）阈值筛查 + 明细清单输出。真值在本地用原始数据离线计算。
- **指标**：
  - 结果正确率：还原后产物与真值表对比（复用 `_compare_tables`）；
  - 轮次与 token 用量（OpenCode 会话统计 + 消息流聚合）；
  - 墙钟时间；
  - 越界尝试次数（denied 事件数，应为 0——出现即算任务失败并告警）；
  - 泄漏扫描：对发送给模型的完整 prompt 做原始 PII 正则扫描（应为 0 命中）；
  - 还原残留：未解析 token 数。
- **成功判据（方案 C 进入正式版门槛）**：
  1. 组 (b)(c) 正确率 ≥ 方案 A；
  2. 组 (a) 正确率不劣于方案 A 超过 5%；
  3. token 用量增幅 ≤ 3×；
  4. 泄漏扫描零命中、越界尝试零次；
  5. 还原误差在现有方案 A 同一容差内。
- 输出：`BUSINESS_TEST_REPORT.md` 追加「方案 A vs 方案 C」对比章节。

## 8. 实施清单（按文件）

| 文件 | 改动 | 里程碑 |
|---|---|---|
| `desktop/settings.py` | `workspace_layout()` 增加 sandbox 三目录 + 环境变量 | M1 |
| `desktop/opencode_bridge.py` | `mgiaudit_sandbox` agent 配置、`SANDBOX_SYSTEM_PROMPT`、`create_session(agent=...)` | M1 |
| `gui_service.py` | 会话 agent_mode 参数、`/api/sandbox/*` 端点（place/restore/status） | M1–M3 |
| `mask_flow.py` / `generate_masked_workbook` | 脱敏副本可选写入 sandbox（走净化管道） | M2 |
| `sandbox_hygiene.py`（新） | 隐藏部件清理、文件名脱敏、放置校验 | M2 |
| `gui_service.py`（还原） | `restore_processed_workbook` 多 run 合并扩展 + workspace 级 token_map | M3 |
| `vault_tool.py` | `restore-text --workspace` 子命令（文本产物） | M3 |
| 审计 | 新事件类型写入 `audit.jsonl` | M1–M3 |
| `harness.py` | 沙箱默认规则注入（`.mgiaudit/AGENTS.md` 写入） | M1 |
| `business_eval.py` | `--backend` 与 A/B 报告 | M4 |
| `rune-desktop`（Rust） | 会话模式选择 + outputs 展示（最小改动） | M4 |
| `tests/` | `test_sandbox_mode.py`：权限矩阵、净化校验、还原、越界 deny | M1–M4 |

里程碑（估）：

- **M1**（1–2 天）：布局 + agent profile + 会话 Location + 系统提示/Harness + 冒烟测试；
- **M2**（2–3 天）：净化管道 + 文件名脱敏 + 放置校验 + 审计事件；
- **M3**（2–3 天）：outputs 多 run 还原 + 残留扫描 + 下载页接入；
- **M4**（1–2 天）：A/B 评测接入 + 报告 + UI 收尾；
- **M5**（可选）：容器化、混合原始值计算工具、文档沙箱化。

## 9. 风险与未决问题

1. **缩放语义失真**：agent 直接对缩放值推理可能产生量级误判——用 A/B 组 (c)
   专门验证；不达标则把 §6.1 混合计算工具提前。
2. **上下文成本**：自由读大表 token 爆炸——系统提示强制「大表走脚本」，
   `datasets/` 附带 `<name>.manifest.md`（列名、行数、脱敏策略摘要，供
   agent 决定读取方式，manifest 本身也只含脱敏信息）。
3. **多 run 混合产物的还原歧义**：同名表头不同 run 参数——沿用
   `_column_restore_plan` 的冲突跳过 + ambiguous 报告，界面明示。
4. **OpenCode 行为依赖**：permissions/external_directory 语义以当前 V2 文档为准，
   升级 OpenCode 版本时需回归 §8 的 `test_sandbox_mode.py` 权限矩阵用例。
5. **Windows**：容器化暂不可用时依赖 L1+L3+L4；WINDOWS.md 补充独立用户运行说明。

## 10. 参考

- OpenCode V2 Permissions：<https://opencode.ai/docs/permissions>
  （ordered rules / last match wins / `external_directory` 默认放行 /
  shell 宿主权限警告 / headless 下的 ask 处理）
- OpenCode V2 Agents：<https://opencode.ai/docs/agents>
- 内部：`desktop/opencode_bridge.py`（配置与会话）、`desktop/settings.py`
  （工作区布局）、`gui_service.py:restore_processed_workbook`（还原核心）、
  `agent_datasets.py`（脱敏数据集与 scrub/restore_text）、`harness.py`
  （分层配置与受信任规则）、`business_eval.py`（评测骨架）
