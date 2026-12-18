# tests

## 目录

```text
tests/
├── data/                         # 固定测试数据（xlsx）
│   ├── 销售订单.xlsx
│   ├── 成本分析表.xlsx
│   └── 费用报销表.xlsx
├── generate_test_data.py         # 重新生成测试数据（确定性 seed）
├── masking_consistency.py        # 一致性对比逻辑与独立运行入口
├── test_masking_consistency.py   # pytest 测试用例
├── report.md                     # 最近一次模拟测试报告
└── (根目录)
    ├── business_sample.py        # 企业业务场景（连锁零售）测试数据生成
    ├── config_business.yaml      # 企业业务场景脱敏/参数配置
    ├── business_eval.py          # 业务场景脱敏测试与原始/执行帧/脱敏预览对比
    └── BUSINESS_TEST_REPORT.md   # 业务场景测试与准确性对比报告
```

## 运行

```bash
# 不需要 pytest 的直接运行方式（会输出结果到临时目录）
datamask test

# 或者直接运行脚本
python tests/masking_consistency.py

# 企业业务场景脱敏测试与原始/脱敏分析准确性对比
uv run python business_eval.py

# 安装 dev 依赖后用 pytest
uv sync --extra dev
uv run pytest -q
```

## 重新生成数据

```bash
python tests/generate_test_data.py
# 默认写到 tests/data/
```

## 测试内容

- `datamask` 完整闭环（脱敏 preview → LLM 规划 → 本地真实数值/日期执行）与原数据直接分析对比，要求完全一致。
- 仅 PII Token 脱敏（数值/日期保留）后直接分析，要求完全一致。
- 全量脱敏（Token + affine/scale + date_shift + text_redact）后直接分析，验证：
  - 分组记录数一致；
  - 绝对数值、排名、月份标签发生变化（说明不能把全量脱敏文件直接当原始数据精确分析）。
