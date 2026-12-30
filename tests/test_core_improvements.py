"""Regression tests for the core improvements round:

* k-anonymity suppression with the unified count-hint word list and the
  heuristic / warning fallbacks;
* result sharing no longer silently reshapes text columns and no longer
  keeps month/quarter columns real;
* tokenization by unique values (consistency + NaN preservation);
* text_redact column probe skips clean rows;
* prompt scrubbing of column names; extract_code takes the last block;
* unique sheet names honour Excel's 31-character limit; _with_sheet
  collision handling; rules module naming; structural literal linting.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pandas as pd
import pytest

from mgiaudit.agent import (
    _heuristic_count_cols,
    _with_sheet,
    extract_code,
    load_rules,
    share_result,
)
from mgiaudit.executor import lint_literals
from mgiaudit.mask_flow import _unique_sheet_name
from mgiaudit.masker import Masker


@pytest.fixture()
def masker() -> Masker:
    return Masker({"masking": {}})


# ---------------------------------------------------------------------------
# share_result: k-anonymity
# ---------------------------------------------------------------------------


def test_k_anonymity_matches_synonym_count_columns(masker: Masker) -> None:
    # "人数" 不在旧的 COUNT_AGG_HINTS 里，但在并集词表中，必须参与抑制。
    result = pd.DataFrame({"类别": list("abcde"), "人数": [1, 2, 3, 10, 10]})
    shared, meta = share_result(result, masker)
    assert len(shared) == 2
    assert any("已抑制 3" in n for n in meta["notes"])


def test_k_anonymity_source_measure_not_suppressed(masker: Masker) -> None:
    # 数值 ≥ k 的“数量”列只是源度量，不应误删行。
    result = pd.DataFrame({"销售数量": [10, 11, 12], "记录数": [10, 11, 12]})
    _shared, meta = share_result(result, masker)
    assert not any("已抑制" in n for n in meta["notes"])
    assert "销售数量" in meta["scaled_columns"]


def test_k_anonymity_heuristic_fallback(masker: Masker) -> None:
    # 无显式计数字段时，疑似计数的整型列兜底抑制。
    result = pd.DataFrame(
        {
            "类别": [f"c{i % 3}" for i in range(10)],
            "合计": [1, 1, 2, 2, 3, 3, 10, 10, 12, 12],
        }
    )
    assert _heuristic_count_cols(result) == ["合计"]
    shared, meta = share_result(result, masker)
    assert len(shared) == 4
    assert any("启发式" in n for n in meta["notes"])


def test_k_anonymity_warning_without_count_column(masker: Masker) -> None:
    result = pd.DataFrame(
        {
            "类别": [f"c{i}" for i in range(20)],
            "金额": [float(i) * 100 for i in range(20)],
        }
    )
    shared, meta = share_result(result, masker)
    assert len(shared) == 20
    assert any("[警告]" in n for n in meta["notes"])


def test_single_row_result_needs_no_suppression(masker: Masker) -> None:
    shared, meta = share_result(pd.DataFrame({"合计": [100]}), masker)
    assert any("单行" in n for n in meta["notes"])
    assert len(shared) == 1


# ---------------------------------------------------------------------------
# share_result: text columns keep their shape; months are scaled
# ---------------------------------------------------------------------------


def test_text_id_column_is_not_reshaped(masker: Masker) -> None:
    result = pd.DataFrame({"编号": ["A100", "B200", "C300"], "记录数": [10, 11, 12]})
    shared, meta = share_result(result, masker)
    assert list(shared["编号"]) == ["A100", "B200", "C300"]
    assert "编号" in meta["kept_columns"]


def test_mixed_text_column_is_not_reshaped(masker: Masker) -> None:
    # 80% 像数字但没有前导零，旧逻辑（0.8 阈值）会整列改型；新逻辑保留。
    result = pd.DataFrame(
        {
            "单号": ["1001", "1002", "1003", "1004", "X005"],
            "记录数": [10, 11, 12, 13, 14],
        }
    )
    shared, meta = share_result(result, masker)
    assert list(shared["单号"]) == ["1001", "1002", "1003", "1004", "X005"]
    assert "单号" in meta["kept_columns"]


def test_month_quarter_columns_are_scaled(masker: Masker) -> None:
    result = pd.DataFrame(
        {
            "月份": [1, 2, 3],
            "季度": [1, 2, 3],
            "年份": [2023, 2024, 2025],
            "记录数": [9, 9, 9],
        }
    )
    shared, meta = share_result(result, masker)
    assert "月份" in meta["scaled_columns"]
    assert "季度" in meta["scaled_columns"]
    assert "年份" in meta["kept_columns"]
    # 缩放后的月份不再等于真实月份。
    assert shared["月份"].tolist() != [1.0, 2.0, 3.0]


# ---------------------------------------------------------------------------
# masker: tokenization / redaction
# ---------------------------------------------------------------------------


def test_token_series_consistent_and_nan_safe() -> None:
    m = Masker(
        {"masking": {"columns": {"姓名": {"kind": "token", "type": "person"}}}},
        salt="token-uniq",
    )
    df = pd.DataFrame({"姓名": ["张三", None, "张三", "李四"]})
    preview, _exec_df, _ = m.build(df)
    vals = preview["姓名"].tolist()
    assert vals[0] == vals[2]  # 同值同 Token
    assert pd.isna(vals[1])  # 缺失保持缺失
    assert str(vals[0]).startswith("⟦T:")
    assert m.unmask_text(str(vals[0])) == "张三"
    assert set(m.tokens) == {vals[0], vals[3]}


def test_text_redact_leaves_clean_cells_untouched() -> None:
    m = Masker(
        {"masking": {"columns": {"备注": {"kind": "text_redact", "type": "text"}}}},
        salt="probe",
    )
    df = pd.DataFrame({"备注": ["普通备注一", "联系 13800138000", "普通备注二"]})
    preview, _exec_df, _ = m.build(df)
    assert preview["备注"].iloc[0] == "普通备注一"
    assert "13800138000" not in str(preview["备注"].iloc[1])
    assert preview["备注"].iloc[2] == "普通备注二"


# ---------------------------------------------------------------------------
# prompts / code extraction
# ---------------------------------------------------------------------------


def test_extract_code_prefers_last_block() -> None:
    text = "示意：\n```python\nwrong = 1\n```\n正式：\n```python\nresult = 2\n```\n"
    assert extract_code(text) == "result = 2"
    assert extract_code("没有代码块") == "没有代码块"


def test_build_plan_prompt_scrubs_column_names() -> None:
    cfg = {"masking": {"columns": {"备注": {"kind": "text_redact", "type": "text"}}}}
    m = Masker(cfg, salt="prompt")
    df = pd.DataFrame(
        {
            "13800138000的客户": ["a", "b"],
            "备注": ["x1", "x2"],
        }
    )
    from mgiaudit.agent import build_plan_prompt

    prompt = build_plan_prompt(cfg, m, df, m.build(df)[0], "问题", "工作表", "", "")
    assert "13800138000" not in prompt


# ---------------------------------------------------------------------------
# workbook plumbing
# ---------------------------------------------------------------------------


def test_unique_sheet_name_respects_31_char_limit() -> None:
    reserved = {"脱敏策略"}
    name = "S" * 31
    used: set[str] = set()
    assert _unique_sheet_name(name, used, reserved) == name

    used2 = {"S" * 29}
    prior = set(used2)
    first = _unique_sheet_name("S" * 29, used2, reserved)
    assert len(first) <= 31 and first not in prior

    used3 = {"S" * 29, first}
    prior3 = set(used3)
    second = _unique_sheet_name("S" * 29, used3, reserved)
    assert len(second) <= 31 and second not in prior3


def test_unique_sheet_name_reserved_conflict() -> None:
    used: set[str] = set()
    reserved = {"脱敏策略", "脱敏后结构"}
    assert _unique_sheet_name("明细A", used, reserved) == "明细A"
    assert _unique_sheet_name("脱敏策略", used, reserved) == "脱敏策略_脱敏"
    assert _unique_sheet_name("脱敏策略", used, reserved) == "脱敏策略_1"


def test_with_sheet_renames_collision() -> None:
    df = pd.DataFrame({"工作表": ["x"], "工作表_结果": [1]})
    out = _with_sheet(df, "明细A")
    assert out.columns[0] == "工作表"
    assert out.columns.tolist().count("工作表_结果") == 1
    assert "工作表_结果_2" in out.columns


def test_rules_module_name_is_path_derived() -> None:
    funcs, _ = load_rules(str(Path(__file__).resolve().parents[1] / "rules.py"))
    assert funcs
    assert all(fn.__module__.startswith("biz_rules_") for fn in funcs.values())


# ---------------------------------------------------------------------------
# literal linting: structural calls only exempt direct constants
# ---------------------------------------------------------------------------


def _lits(code: str) -> list[str]:
    return lint_literals(ast.parse(code))


def test_structural_calls_still_exempt_direct_constants() -> None:
    assert _lits("result = df['x'].quantile(0.9)") == []
    assert _lits("result = df.head(20)") == []
    assert _lits("result = df['d'] + pd.Timedelta(days=7)") == []


def test_structural_nested_expressions_are_linted() -> None:
    warnings = _lits("result = df['x'].quantile(df['y'].max() - 50)")
    assert any("50" in w for w in warnings)
    assert _lits("result = df['x'].quantile(df['y'].max())") == []


# ---------------------------------------------------------------------------
# known-value replacement: fast path must equal the regex reference
# ---------------------------------------------------------------------------


def test_known_value_fast_path_matches_regex_reference() -> None:
    import random

    from mgiaudit.masker import Masker

    rng = random.Random(20261218)

    def build_registry(values: list[str]) -> Masker:
        m = Masker({"masking": {}}, salt="diff")
        for v in values:
            ptype = "person" if any("\u4e00" <= c <= "\u9fff" for c in v) else "id"
            m._token(v, ptype, "c")
        m._refresh_known_values()
        return m

    def random_value() -> str:
        if rng.random() < 0.55:
            return "".join(
                chr(rng.randint(0x4E00, 0x9FA5)) for _ in range(rng.randint(2, 4))
            )
        return "".join(
            rng.choice("ABCDEFGHab_0123456789") for _ in range(rng.randint(2, 6))
        )

    def random_text(pool: list[str]) -> str:
        parts: list[str] = []
        for _ in range(rng.randint(1, 6)):
            r = rng.random()
            if r < 0.3 and pool:
                parts.append(rng.choice(pool))
            elif r < 0.45:
                parts.append(
                    "⟦T:"
                    + "".join(rng.choice("0123456789abcdef") for _ in range(12))
                    + "⟧"
                )
            else:
                parts.append(
                    "".join(
                        rng.choice("甲乙丙丁张王李xyz_0123456789ABC")
                        for _ in range(rng.randint(1, 8))
                    )
                )
        return "".join(parts)

    for _trial in range(400):
        values = [random_value() for _ in range(rng.randint(1, 40))]
        m = build_registry(values)
        pool = list(m._known_map)
        for _ in range(6):
            text = random_text(pool)
            fast = m._replace_known_values_fast(text)
            ref = m._replace_known_values_re(text)
            assert fast == ref, (text, values, fast, ref)


def test_phone_in_remark_gets_same_token_as_phone_column() -> None:
    cfg = {
        "masking": {
            "columns": {
                "手机号": {"kind": "token", "type": "phone"},
                "备注": {"kind": "text_redact", "type": "text"},
            }
        }
    }
    m = Masker(cfg, salt="phone-consistency")
    df = pd.DataFrame({"手机号": ["13800138000"], "备注": ["来电 13800138000 已登记"]})
    preview, _exec_df, _ = m.build(df)
    phone_token = str(preview["手机号"].iloc[0])
    remark = str(preview["备注"].iloc[0])
    assert "13800138000" not in remark
    assert phone_token in remark  # 跨列同一 Token，join 语义保持


def test_passport_email_vehicle_wxid_also_delegate_to_pii_pass() -> None:
    cfg = {
        "masking": {
            "columns": {
                "证件": {"kind": "token", "type": "passport"},
                "备注": {"kind": "text_redact", "type": "text"},
            }
        }
    }
    m = Masker(cfg, salt="delegate")
    df = pd.DataFrame({"证件": ["E12345678"], "备注": ["证件 E12345678 已核验"]})
    preview, _exec_df, _ = m.build(df)
    token = str(preview["证件"].iloc[0])
    remark = str(preview["备注"].iloc[0])
    assert "E12345678" not in remark
    assert token in remark
    assert token not in m._known_map  # 由 PII 单遍处理，缩小大正则


def test_analyze_rejects_output_path_equal_to_source(tmp_path) -> None:
    from mgiaudit.agent import analyze

    source = tmp_path / "input.xlsx"
    source.write_bytes(b"original workbook bytes")
    with pytest.raises(ValueError, match="输入文件"):
        analyze(
            source,
            "q",
            {},
            dry_run=True,
            out_path=source,
            vault_path=tmp_path / "vault.enc",
            key_path=tmp_path / "master.key",
        )
    with pytest.raises(ValueError, match="输入文件"):
        analyze(
            source,
            "q",
            {},
            dry_run=True,
            out_path=tmp_path / "report.xlsx",
            vault_path=source,
            key_path=tmp_path / "master.key",
        )
    assert source.read_bytes() == b"original workbook bytes"


def test_executor_auto_fails_closed_without_bubblewrap(monkeypatch) -> None:
    import os

    from mgiaudit import executor

    if os.name != "posix":
        pytest.skip("Linux-only bubblewrap check")
    monkeypatch.setattr(executor, "_bwrap_command", lambda *args, **kwargs: None)
    with pytest.raises(executor.CodeRejected, match="bubblewrap"):
        executor.run_code(
            "result = 1",
            pd.DataFrame({"a": [1]}),
            {},
            {},
            sandbox="auto",
        )


def test_xls_mask_removes_temporary_converted_file(tmp_path, monkeypatch) -> None:
    from mgiaudit import main as main_mod

    source = tmp_path / "legacy.xls"
    source.write_bytes(b"fake xls bytes")
    captured = []

    monkeypatch.setattr(main_mod, "convert_xls_to_xlsx", lambda data: b"fake xlsx")
    monkeypatch.setattr(
        main_mod,
        "_run_mask",
        lambda path, cfg, states, args: captured.append(path) or 0,
    )
    rc = main_mod.main([str(source), "--mode", "mask", "--config", "config.yaml"])
    assert rc == 0
    assert captured and captured[0].name.startswith("mgiaudit-xls-")
    assert not captured[0].exists()


def test_save_vault_concurrent_writes_stay_valid(tmp_path) -> None:
    import threading

    from mgiaudit.masker import load_vault, save_vault

    path = tmp_path / "vault.enc"
    key = b"k" * 32
    start = threading.Barrier(2)
    errors = []

    def writer(index: int) -> None:
        try:
            start.wait(timeout=5)
            for _ in range(20):
                save_vault({"writer": index}, path, key)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert load_vault(path, key)["writer"] in {0, 1}


def test_scrub_agent_text_masks_without_dataset() -> None:
    from mgiaudit.desktop import app as desktop_app

    state = desktop_app.DesktopState(config={"masking": {}})
    cleaned, masker = desktop_app._scrub_agent_text(
        state, [], "请联系 13800138000 或 test@example.com"
    )
    assert "13800138000" not in cleaned
    assert "test@example.com" not in cleaned
    assert masker is not None
    restored = masker.unmask_text(cleaned)
    assert "13800138000" in restored
    assert "test@example.com" in restored
