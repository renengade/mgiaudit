# 更新日志

本文件记录 datamask 的显著变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [Unreleased]

### Added

- **左侧导航栏（桌面 Agent 布局）**：品牌、脱敏/还原切换与三步流程指示收敛到左侧
  sidebar，移除原顶部卡片式菜单与顶部大标题；侧栏展开/收起时宽度与主内容区平滑过渡
  （300ms）。GitHub 图标固定在右上角菜单（⋮）左侧（与设置保持间距、层级高于 header
  可正常点击跳转），浅色主题为黑色图标，侧栏不再显示“本地运行”徽标。
- **界面中文化**：注入脚本将 Streamlit 内置设置菜单（跟随系统/浅色/深色、重新运行、
  清除缓存、打印、录制屏幕、关于等）及文件上传区文案翻译为中文。
- **深色主题**：`.streamlit/config.toml` 配置独立的 `[theme.light]` / `[theme.dark]`
  配色（含 sidebar），界面按 `st.context.theme` 自动切换整套 CSS 变量；默认使用浅色
  主题（首次访问自动写入浅色偏好），可在右上角 Streamlit 菜单（⋮）中切换
  Light / Dark / System；暗色配色采用中性深灰。
- **默认数据类型不脱敏**：GUI 默认策略仅对识别出的敏感列（Token 类、文本内嵌 PII、
  显式 drop）预选脱敏；日期、数值、分类等数据类型列默认保留原值（`gui_service.
  gui_default_policy`），仍可在策略表中手动改为脱敏。
- **策略表真实数据示例**：每列展示一个真实原值（仅本机页面），不再显示“第 N 行”行号
  与来源行说明。

### Changed

- 移除顶部卡片式菜单与横向步骤条，改为左侧导航；步骤状态随「选择数据 → 配置策略 →
  预览与导出」更新。
- 恢复各板块、卡片与表格行之间的宽松留白，避免内容堆叠；「导入已有策略 YAML」与
  「批量设置所选列」并排展示，减少纵向占用。
- 原「系统建议」列对数据类型列显示为保留原值，修改策略的“已修改”标记以该默认值为基准。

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

- **重构为标准 src 布局**：全部可导入模块移入 `src/datamask/`（`datamask_cli.py` 更名
  `cli.py`，GUI/web/selftest/sample_data/business_eval 同入包）；根目录仅保留用户
  可编辑物（config.yaml / rules.py / config_business.yaml）与生成物目录。
- **正式可安装包**：接入 hatchling 构建后端 + `project.scripts`（`datamask` console
  script），`uv sync` 即完成 editable 安装；根目录启动脚本按
  `.venv/bin/datamask → python -m datamask.cli → uv run` 三级回退。
- **目录解析统一**：新增 `datamask.paths`（`PACKAGE_DIR` / `find_repo_root`），包内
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

- **本地网页脱敏工作台**（Streamlit）：`datamask web` 后台启动并自动打开浏览器，
  `--status` / `--stop` 管理服务；服务层（`gui_service.py`）支持策略校验、YAML 导入导出、
  一次执行同时产出预览与文件，仅绑定 127.0.0.1。
- **统一 CLI 入口** `datamask` / `datamask_cli.py`：analyze / dry-run / inspect / mask /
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
