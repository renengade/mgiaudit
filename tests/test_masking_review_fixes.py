"""Regression tests for the masking/restore review fixes."""

from __future__ import annotations

import io
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from mgiaudit import doc_mask
from mgiaudit.agent import build_plan_prompt
from mgiaudit.direct_mode import restore_direct_result
from mgiaudit.gui_restore import restore_workbook_bytes
from mgiaudit.gui_service import _column_restore_plan
from mgiaudit.mask_flow import cfg_with_policies
from mgiaudit.masker import Masker, load_or_create_key, save_vault


def test_auto_text_type_enables_question_and_remark_scrubbing() -> None:
    cfg = {"masking": {"columns": {"备注": {"kind": "text_redact", "type": "text"}}}}
    df = pd.DataFrame({"姓名": ["张三", "李四"], "备注": ["张三来电", "普通备注"]})
    masker = Masker(cfg, salt="auto-ptype")
    preview, _exec_df, _original = masker.build(df)
    assert masker.policies["姓名"].ptype == "person"
    assert "张三" not in str(preview["备注"].iloc[0])
    assert "张三" not in masker.scrub_text("张三的电话")


def test_policy_overlay_preserves_type_and_existing_fields() -> None:
    cfg = {
        "masking": {
            "sheets": {"S": {"columns": {"姓名": {"kind": "keep", "note": "keep-me"}}}}
        }
    }
    states = {"S": {"姓名": {"kind": "token", "type": "person"}}}
    merged = cfg_with_policies(cfg, states)
    policy = merged["masking"]["sheets"]["S"]["columns"]["姓名"]
    assert policy["kind"] == "token"
    assert policy["type"] == "person"
    assert policy["note"] == "keep-me"


def test_prompt_scrub_failure_does_not_send_raw_fields() -> None:
    cfg = {"masking": {"question_token_types": None}}
    masker = Masker(cfg, salt="fail-closed")
    df = pd.DataFrame({"13800138000的客户": ["张三"]})
    preview, _exec_df, original = masker.build(df)
    with pytest.raises(RuntimeError, match="脱敏失败") as exc_info:
        build_plan_prompt(
            cfg,
            masker,
            original,
            preview,
            "问题",
            "13800138000的工作表",
            "",
            "",
        )
    assert "13800138000" not in str(exc_info.value)


def test_malformed_token_is_reported_unresolved() -> None:
    masker = Masker({"masking": {}}, salt="bad-token")
    df = pd.DataFrame({"姓名": ["张三"]})
    preview, _exec_df, _original = masker.build(df)
    parsed = {
        "narrative": "结论 ⟦T:xyz⟧",
        "columns": [{"name": "姓名", "source": "姓名", "agg": "none"}],
        "rows": [["⟦T:abc⟧"]],
    }
    outcome = restore_direct_result(parsed, preview, masker)
    assert outcome.unresolved_tokens == 2
    assert any("未还原" in warning for warning in outcome.warnings)


def test_processed_restore_skips_affine_with_intercept() -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "汇总"
    ws.append(["数值B"])
    ws.append([123.4])
    wb.close()
    vault = {
        "sheets": {
            "明细": {
                "columns": {
                    "数值B": {
                        "kind": "affine",
                        "params": {"a": 2.0, "b": 3.0},
                    }
                }
            }
        }
    }
    meta = {"column_dtypes": {"明细": {"数值B": "int64"}}}
    specs, _header_row, ambiguous = _column_restore_plan(ws, vault, meta)
    assert specs == []
    assert any("affine 含截距" in item for item in ambiguous)


def test_pdf_reports_line_wrapped_residual_field() -> None:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "ACorp contact")
    page.insert_text((72, 100), "Visit AC")
    page.insert_text((72, 120), "orp today")
    data = doc.tobytes()
    doc.close()
    result = doc_mask.mask_document(
        data, "pdf", [{"value": "ACorp", "kind": "token"}], "salt-pdf-wrap"
    )
    assert result["total"] >= 1
    assert "ACorp" in result["residual"]


def test_restore_counts_token_cells_once(tmp_path: Path) -> None:
    masker = Masker(
        {"masking": {"columns": {"备注": {"kind": "text_redact", "type": "text"}}}},
        salt="cell-count",
    )
    df = pd.DataFrame({"备注": ["联系 13800138000 和 13900139000"]})
    preview, _exec_df, _original = masker.build(df)
    assert "⟦T:" in str(preview["备注"].iloc[0])
    xlsx = io.BytesIO()
    preview.to_excel(xlsx, index=False, sheet_name="S")
    key = load_or_create_key(tmp_path / "key")
    vault = {
        "version": 2,
        "sheets": {
            "S": {
                "salt": masker.salt,
                "tokens": masker.tokens,
                "columns": masker.vault["columns"],
            }
        },
    }
    save_vault(vault, tmp_path / "vault.enc", key)
    outcome = restore_workbook_bytes(
        xlsx.getvalue(),
        (tmp_path / "vault.enc").read_bytes(),
        key,
        sheet_map={"S": "S"},
        column_dtypes={"S": {"备注": "object"}},
    )
    assert outcome.replaced_tokens == 2
    assert outcome.total_restored_cells == 1
    assert outcome.restored_columns[0]["cells"] == 1


def test_known_value_regex_is_compiled_lazily() -> None:
    masker = Masker(
        {"masking": {"columns": {"姓名": {"kind": "token", "type": "person"}}}},
        salt="lazy-regex",
    )
    masker.build(pd.DataFrame({"姓名": ["张三", "李四"]}))
    assert masker._known_map
    assert masker._known_re is None
    # The trie fast path must not need the fallback regex.
    assert "张三" not in masker.scrub_text("张三的备注")
    assert masker._known_re is None
    # Explicit fallback still compiles on demand.
    assert "张三" not in masker._replace_known_values_re("联系张三")
    assert masker._known_re is not None
