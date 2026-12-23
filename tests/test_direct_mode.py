"""Tests for LLM direct-result mode (masked data -> LLM JSON -> local restore)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from datamask.agent import analyze
from datamask.direct_mode import (
    parse_direct_response,
    restore_direct_result,
)
from datamask.llm_client import MockLLM
from datamask.masker import Masker, load_vault

ROOT = Path(__file__).resolve().parents[1]


def _base_cfg() -> dict:
    return {
        "masking": {
            "k_anonymity": 1,
            "sample_rows": 25,
            "columns": {
                "姓名": {"kind": "token", "type": "person"},
                "部门": {"kind": "token", "type": "category"},
                "金额": {"kind": "affine"},
                "日期": {"kind": "date_shift"},
            },
        },
        "params": {},
        "execution": {
            "timeout": 10,
            "strict_literals": True,
            "sandbox": "none",
        },
        "rules": {"module": str(ROOT / "rules.py")},
        "llm": {
            "mode": "direct",
            "direct_max_rows": 1000,
            "direct_max_retries": 1,
        },
        "report": {"restore_tokens": True},
        "audit": {"enabled": False},
        "policy": {"version": 1},
    }


def _sample_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "姓名": ["张三", "李四", "王五", "赵六", "钱七"],
            "部门": ["销售部", "销售部", "技术部", "技术部", "技术部"],
            "金额": [100.0, 230.5, 50.25, 75.0, 120.0],
            "日期": pd.to_datetime(
                ["2025-01-03", "2025-01-08", "2025-01-05", "2025-01-09", "2025-01-12"]
            ),
        }
    )


def _build_masker(
    cfg: dict, df: pd.DataFrame, *, need_nonzero_b: bool = False
) -> tuple[Masker, pd.DataFrame, pd.DataFrame]:
    for index in range(50):
        rng_salt = f"rng-{index}" if need_nonzero_b else "rng-fixed"
        masker = Masker(cfg, salt="direct-salt", rng_salt=rng_salt)
        preview, exec_df, original = masker.build(df)
        if not need_nonzero_b:
            return masker, preview, exec_df
        if float(masker.policies["金额"].params.get("b", 0.0)) != 0.0:
            return masker, preview, exec_df
    raise AssertionError("未找到 b != 0 的 rng salt")


def test_parse_direct_response_accepts_fences_and_dict_rows() -> None:
    text = """先说明一下，然后给出结果：
```json
{"narrative": "按部门汇总",
 "columns": [
   {"name": "部门", "source": "部门", "agg": "none"},
   {"name": "合计", "source": "金额", "agg": "sum"}
 ],
 "rows": [[10, "x"], [20, "y"]]}
```
"""
    # Row values above are [masked_sum, token] in column order; also test dict rows.
    parsed = parse_direct_response(text)
    assert parsed["narrative"] == "按部门汇总"
    assert [c["agg"] for c in parsed["columns"]] == ["none", "sum"]
    assert parsed["rows"] == [[10, "x"], [20, "y"]]

    dict_rows = (
        '{"narrative":"n","columns":[{"name":"部门","source":"部门","agg":"none"},'
        '{"name":"记录数","source":null,"agg":"count"}],'
        '"rows":[{"部门":"⟦T:abc⟧","记录数":3}]}'
    )
    parsed_dict = parse_direct_response(dict_rows)
    assert parsed_dict["rows"] == [["⟦T:abc⟧", 3]]


def test_parse_direct_response_rejects_mismatched_rows() -> None:
    bad = (
        '{"narrative":"n","columns":[{"name":"a","agg":"none"},'
        '{"name":"b","agg":"none"}],"rows":[[1]]}'
    )
    with pytest.raises(ValueError):
        parse_direct_response(bad)


def test_restore_direct_aggregates_tokens_affine_sum_and_dates() -> None:
    df = _sample_frame()
    cfg = _base_cfg()
    masker, preview, _exec_df = _build_masker(cfg, df, need_nonzero_b=True)
    b = float(masker.policies["金额"].params["b"])
    assert b != 0.0

    masked_rows: list[list[object]] = []
    for token, group in preview.groupby("部门", sort=False):
        masked_rows.append(
            [
                str(token),
                float(group["金额"].astype(float).sum()),
                group["日期"].min().isoformat(),
                int(len(group)),
            ]
        )
    first_token = str(masked_rows[0][0])
    assert first_token.startswith("⟦T:")
    parsed = {
        "narrative": f"首位分组 {first_token} 的金额合计最高。",
        "columns": [
            {"name": "部门", "source": "部门", "agg": "none"},
            {
                "name": "金额合计",
                "source": "金额",
                "agg": "sum",
                "count_column": "记录数",
            },
            {"name": "最早日期", "source": "日期", "agg": "min"},
            {"name": "记录数", "source": None, "agg": "count"},
        ],
        "rows": masked_rows,
    }

    outcome = restore_direct_result(parsed, preview, masker, restore_tokens=True)
    result = outcome.result
    assert "⟦T:" not in "".join(result["部门"].astype(str))
    assert "⟦T:" not in outcome.narrative
    assert "⟦T:" in "".join(outcome.llm_result["部门"].astype(str))

    real_group = df.groupby("部门")
    real_sum = real_group["金额"].sum()
    real_min = real_group["日期"].min()
    got_sum = result.set_index("部门")["金额合计"].astype(float)
    got_min = pd.to_datetime(result.set_index("部门")["最早日期"])
    for dept in real_sum.index:
        assert abs(got_sum[dept] - real_sum[dept]) < 1e-2
        assert got_min[dept].date() == real_min[dept].date()
    assert result.set_index("部门")["记录数"].astype(int).to_dict() == (
        real_group.size().to_dict()
    )
    assert outcome.restored_numbers == len(real_sum)
    assert outcome.restored_dates == len(real_sum)
    assert outcome.replaced_tokens >= len(masked_rows) + 1
    assert outcome.unresolved_tokens == 0
    assert any("近似还原" in warning for warning in outcome.warnings)


def test_affine_sum_without_count_column_is_not_restored() -> None:
    df = _sample_frame()
    cfg = _base_cfg()
    masker, preview, _exec_df = _build_masker(cfg, df, need_nonzero_b=True)
    masked_sum = float(preview["金额"].astype(float).sum())
    parsed = {
        "narrative": "总计",
        "columns": [
            {"name": "金额合计", "source": "金额", "agg": "sum"},
        ],
        "rows": [[masked_sum]],
    }
    outcome = restore_direct_result(parsed, preview, masker)
    # Cannot invert sum(a*x+b) without n when b != 0.
    assert outcome.result.iat[0, 0] == masked_sum
    assert outcome.restored_numbers == 0
    assert any(
        "记录数" in warning or "count_column" in warning for warning in outcome.warnings
    )
    assert outcome.skipped_columns


def test_affine_sum_with_nulls_requires_explicit_count_column() -> None:
    df = _sample_frame()
    df.loc[[0, 1], "金额"] = float("nan")  # 销售部 has no non-null amounts
    cfg = _base_cfg()
    masker, preview, _exec_df = _build_masker(cfg, df, need_nonzero_b=True)

    def _row(groups):
        rows = []
        for token, group in groups:
            values = group["金额"].dropna().astype(float)
            rows.append(
                [
                    str(token),
                    float(values.sum()) if len(values) else None,
                    int(len(values)),
                ]
            )
        return rows

    groups = list(preview.groupby("部门", sort=False))
    parsed_bad = {
        "narrative": "",
        "columns": [
            {"name": "部门", "source": "部门", "agg": "none"},
            {"name": "金额合计", "source": "金额", "agg": "sum"},
            {"name": "记录数", "source": None, "agg": "count"},
        ],
        "rows": _row(groups),
    }
    outcome_bad = restore_direct_result(parsed_bad, preview, masker)
    assert any("空值" in warning for warning in outcome_bad.warnings)
    assert outcome_bad.restored_numbers == 0

    parsed_good = {
        "narrative": "",
        "columns": [
            {"name": "部门", "source": "部门", "agg": "none"},
            {
                "name": "金额合计",
                "source": "金额",
                "agg": "sum",
                "count_column": "记录数",
            },
            {"name": "记录数", "source": None, "agg": "count"},
        ],
        "rows": _row(groups),
    }
    outcome_good = restore_direct_result(parsed_good, preview, masker)
    restored = outcome_good.result.set_index("部门")["金额合计"].astype(float)
    # Row with null amount has no sum value and stays None.
    assert restored.isna().sum() == 1
    assert outcome_good.restored_numbers == len(groups) - 1


def test_restore_skips_irreversible_other_and_month_labels() -> None:
    df = pd.DataFrame(
        {
            "证件号": [
                "110101199001011234",
                "110101199202022345",
                "110101199303033456",
            ],
            "年龄": [23, 31, 45],
            "比率": [0.1, 0.2, 0.3],
            "日期": pd.to_datetime(["2025-01-03", "2025-02-08", "2025-03-15"]),
        }
    )
    cfg = {
        "masking": {
            "columns": {
                "证件号": {"kind": "hash_nonreversible", "type": "id"},
                "年龄": {"kind": "bucket", "params": {"bins": [0, 30, 60, 200]}},
                "比率": {"kind": "scale"},
                "日期": {"kind": "date_shift"},
            }
        }
    }
    masker = Masker(cfg, salt="irreversible-salt")
    preview, _exec_df, _original = masker.build(df)
    bucket_value = preview["年龄"].iloc[0]
    hashed_value = preview["证件号"].iloc[0]
    shifted_date = preview["日期"].iloc[0]
    month_label = f"{shifted_date.year:04d}-{shifted_date.month:02d}"
    parsed = {
        "narrative": "",
        "columns": [
            {"name": "证件号", "source": "证件号", "agg": "none"},
            {"name": "年龄", "source": "年龄", "agg": "none"},
            {"name": "月份", "source": "日期", "agg": "none"},
            {"name": "完整日期", "source": "日期", "agg": "none"},
            {"name": "比率合计", "source": "比率", "agg": "sum"},
            {"name": "占比", "source": "比率", "agg": "other"},
        ],
        "rows": [
            [
                hashed_value,
                bucket_value,
                month_label,
                shifted_date.isoformat(),
                1.5,
                0.33,
            ]
        ],
    }
    outcome = restore_direct_result(parsed, preview, masker)
    result = outcome.result.iloc[0]
    a_ratio = float(masker.policies["比率"].params["a"])
    assert result["证件号"] == hashed_value
    assert result["年龄"] == bucket_value
    assert result["月份"] == month_label  # month label cannot be shifted back
    assert pd.Timestamp(result["完整日期"]).date() == df["日期"].iloc[0].date()
    assert abs(float(result["比率合计"]) - 1.5 / a_ratio) < 1e-6
    assert result["占比"] == 0.33  # derived metric stays as returned
    assert any("不可逆" in warning for warning in outcome.warnings)
    assert any("完整日期" in warning for warning in outcome.warnings)
    assert any("other" in warning for warning in outcome.warnings)
    skipped = {item["column"]: item for item in outcome.skipped_columns}
    assert skipped["证件号"]["kind"] == "hash_nonreversible"
    assert skipped["年龄"]["kind"] == "bucket"


def test_analyze_direct_mode_end_to_end_mock(tmp_path: Path) -> None:
    source = tmp_path / "input.xlsx"
    df = _sample_frame()
    with pd.ExcelWriter(source, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="明细", index=False)

    cfg = _base_cfg()
    out = tmp_path / "report.xlsx"
    vault_path = tmp_path / "vault.enc"
    key_path = tmp_path / "master.key"
    result = analyze(
        excel_path=source,
        question="按部门汇总金额",
        cfg=cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=out,
        vault_path=vault_path,
        key_path=key_path,
    )
    assert result["llm_mode"] == "direct"
    assert result["dry_run"] is False
    info = result["sheets"]["明细"]
    assert info["llm_mode"] == "direct"
    assert info["prompt"] and "masked_rows" in info["prompt"]
    assert "张三" not in info["prompt"]
    assert "销售部" not in info["prompt"]  # tokenized in payload
    assert "⟦T:" in info["prompt"]

    restored = result["result"]
    assert "⟦T:" not in restored.astype(str).to_string()
    assert set(restored["部门"]) == {"销售部", "技术部"}
    real_sum = df.groupby("部门")["金额"].sum()
    got = restored.set_index("部门")["金额_合计"].astype(float)
    for dept in real_sum.index:
        assert abs(got[dept] - real_sum[dept]) < 1e-2
    assert restored.set_index("部门")["记录数"].astype(int).to_dict() == (
        df.groupby("部门").size().to_dict()
    )
    assert "⟦T:" not in info["narrative"]
    assert any(dept in info["narrative"] for dept in ("销售部", "技术部"))
    assert any("近似还原" in warning for warning in info["warnings"])

    # "LLM所见结果" keeps the masked values/tokens returned by the model.
    shared = result["shared"]
    assert shared["部门"].astype(str).str.startswith("⟦T:").any()
    report_result = pd.read_excel(out, sheet_name="结果数据")
    assert "⟦T:" not in report_result.astype(str).to_string()
    report_shared = pd.read_excel(out, sheet_name="LLM所见结果")
    assert report_shared["部门"].astype(str).str.startswith("⟦T:").any()

    # Vault is written with new dtype metadata and contains the original tokens.
    key = key_path.read_bytes()
    vault = load_vault(vault_path, key)
    assert vault["tokens"]
    col_info = vault["sheets"]["明细"]["columns"]["金额"]
    assert "is_integer" in col_info and "dtype" in col_info

    # Masked-report mode keeps tokens in the restored table (numbers still restored).
    result_masked = analyze(
        excel_path=source,
        question="按部门汇总金额",
        cfg=cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=tmp_path / "report_masked.xlsx",
        vault_path=tmp_path / "vault_masked.enc",
        key_path=key_path,
        restore_tokens=False,
    )
    assert result_masked["result"]["部门"].astype(str).str.startswith("⟦T:").any()
    assert result_masked["restore_tokens"] is False


def test_direct_mode_row_limit_raises(tmp_path: Path) -> None:
    source = tmp_path / "input.xlsx"
    _sample_frame().to_excel(source, index=False, sheet_name="Sheet1")
    cfg = _base_cfg()
    cfg["llm"]["direct_max_rows"] = 2
    with pytest.raises(Exception) as excinfo:
        analyze(
            excel_path=source,
            question="q",
            cfg=cfg,
            llm=MockLLM(),
            sheets="all",
            out_path=tmp_path / "report.xlsx",
            vault_path=tmp_path / "vault.enc",
            key_path=tmp_path / "key.bin",
        )
    assert "direct_max_rows" in str(excinfo.value)


def test_cli_llm_mode_flag_overrides_config(tmp_path: Path, monkeypatch) -> None:
    import pandas as pd

    import datamask.main as main_mod

    excel = tmp_path / "in.xlsx"
    pd.DataFrame({"a": [1, 2]}).to_excel(excel, index=False)
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("llm:\n  mode: code\n", encoding="utf-8")

    captured: dict = {}

    def fake_analyze(**kwargs):
        captured["cfg"] = kwargs["cfg"]
        return {
            "report": str(tmp_path / "out.xlsx"),
            "vault": None,
            "dry_run": True,
            "risk_level": "低",
            "result": pd.DataFrame(),
        }

    monkeypatch.setattr(main_mod, "analyze", fake_analyze)
    rc = main_mod.main(
        [
            str(excel),
            "--config",
            str(cfg_path),
            "--dry-run",
            "--llm-mode",
            "direct",
        ]
    )
    assert rc == 0
    assert captured["cfg"]["llm"]["mode"] == "direct"
