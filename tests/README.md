# 测试

```bash
uv sync --extra dev
uv run --extra dev pytest -q          # 单元与回归测试
mgiaudit selftest                     # 端到端离线自检（含沙箱逃逸拦截）
mgiaudit test                         # 三类业务数据脱敏前后一致性测试
uv run python -m mgiaudit.business_eval  # 企业业务场景准确性对比
python tests/generate_test_data.py    # 重新生成 tests/data/
```

## 目录

```text
tests/
├── data/                         # 固定测试数据（xlsx）
├── generate_test_data.py         # 确定性生成测试数据
├── masking_consistency.py        # 一致性对比逻辑
├── test_masking_consistency.py   # pytest 用例
├── test_agent_sandbox.py         # Agent 沙盒 / MCP 工具测试
├── test_desktop_*.py / test_windows_paths.py
├── test_harness.py / test_direct_mode.py / test_doc_*.py
└── report.md                     # 最近一次测试报告
```

企业业务场景脚本位于 `src/mgiaudit/business_sample.py` 与 `business_eval.py`。

## 覆盖范围

- 完整闭环（脱敏预览 → LLM 规划 → 本地真实数值 / 日期执行）与原数据直接分析一致。
- 仅 PII Token 脱敏后直接分析一致。
- 全量脱敏（Token + affine/scale + date_shift + text_redact）后分组记录数一致；绝对数值、排名、月份标签变化，验证不能直接对全量脱敏文件做精确分析。
