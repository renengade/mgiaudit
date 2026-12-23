"""Offline end-to-end smoke test (no cloud API needed)."""

from __future__ import annotations

import ast
from pathlib import Path

import pandas as pd
import yaml

from datamask.agent import (
    analyze,
    list_sheets,
    load_params,
    load_rules,
    read_excel_smart,
    resolve_sheets,
    share_result,
)
from datamask.executor import CodeRejected, lint_literals, normalize_result, run_code
from datamask.llm_client import MOCK_CODE, MockLLM
from datamask.masker import Masker, load_vault
from datamask.sample_data import main as make_sample
from datamask.paths import REPO_ROOT


def main() -> None:
    root = REPO_ROOT
    sample = root / "data" / "demo.xlsx"
    make_sample(sample)

    cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    cfg["rules"]["module"] = str(root / "rules.py")
    audit_path = root / "output" / "datamask_selftest_audit.jsonl"
    if audit_path.exists():
        audit_path.unlink()
    cfg.setdefault("audit", {})["log_file"] = str(audit_path)

    sheets = list_sheets(sample)
    assert sheets == ["明细A", "明细B"], sheets
    assert resolve_sheets(sample, "all") == sheets
    assert resolve_sheets(sample, "1") == ["明细B"]
    assert resolve_sheets(sample, "明细A") == ["明细A"]

    # Hidden sheets are skipped by default and included only when requested.
    hidden_path = root / "output" / "datamask_selftest_hidden.xlsx"
    with pd.ExcelWriter(hidden_path, engine="openpyxl") as writer:
        pd.DataFrame({"a": [1]}).to_excel(writer, sheet_name="可见", index=False)
        pd.DataFrame({"a": [2]}).to_excel(writer, sheet_name="隐藏", index=False)
    from openpyxl import load_workbook as _load_wb

    _wb = _load_wb(hidden_path)
    _wb["隐藏"].sheet_state = "hidden"
    _wb.save(hidden_path)
    assert resolve_sheets(hidden_path, "all") == ["可见"]
    assert resolve_sheets(hidden_path, "all", include_hidden=True) == ["可见", "隐藏"]

    df_a = read_excel_smart(sample, "明细A")
    df_b = read_excel_smart(sample, "明细B")
    assert df_a.shape == (180, 11), df_a.shape
    assert df_b.shape == (150, 11), df_b.shape

    # Shared salt + token registry: tokens stay consistent across sheets.
    registry: dict = {}
    masker_a = Masker(
        cfg, salt="test-salt", sheet_name="明细A", token_registry=registry
    )
    preview_a, exec_a, _ = masker_a.build(df_a)
    masker_b = Masker(
        cfg, salt="test-salt", sheet_name="明细B", token_registry=registry
    )
    preview_b, _exec_b, _ = masker_b.build(df_b)

    # Per-sheet column policies
    assert masker_a.policies["数值A"].kind == "scale"
    assert masker_b.policies["数值A"].kind == "affine"
    assert masker_b.policies["证件号"].kind == "token"
    assert "证件号" in preview_b.columns
    assert str(preview_b["证件号"].iloc[0]).startswith("⟦T:")
    assert masker_b.policies["地址"].kind == "token"
    assert masker_a.settings["sample_rows"] == 25
    assert masker_b.settings["sample_rows"] == 30
    assert masker_a.date_delta == masker_b.date_delta

    # Numeric transforms are seeded per sheet: same token salt must not produce
    # identical affine parameters for structurally identical sheets.
    rng_a = Masker(cfg, salt="same-token-salt", sheet_name="明细A", rng_salt="rng-A")
    rng_b = Masker(cfg, salt="same-token-salt", sheet_name="明细A", rng_salt="rng-B")
    rng_a.build(df_a)
    rng_b.build(df_a)
    assert rng_a.policies["数值B"].params != rng_b.policies["数值B"].params

    # Affine previews must not invent a fake 0 when the real minimum is > 0.
    assert float(preview_a["数量"].min()) >= 1
    assert float(preview_b["数量"].min()) >= 1
    assert float(preview_b["数值A"].min()) > 0
    assert float(preview_b["数值B"].min()) > 0

    # PII must not survive in the preview
    phone = str(df_a["手机号"].iloc[0])
    idno = str(df_a["证件号"].iloc[0])
    preview_text = preview_a.to_string()
    assert phone not in preview_text, "手机号泄漏"
    assert idno not in preview_text, "证件号泄漏"
    assert str(preview_a["手机号"].iloc[0]).startswith("⟦T:")

    # The same original value gets the same token in both sheets
    common = sorted(set(df_a["姓名"]) & set(df_b["姓名"]))
    assert common, "两个工作表没有可测试的公共姓名"
    name = common[0]
    tok_a = preview_a.loc[df_a["姓名"] == name, "姓名"].iloc[0]
    tok_b = preview_b.loc[df_b["姓名"] == name, "姓名"].iloc[0]
    assert tok_a == tok_b, (tok_a, tok_b)

    # Preloading sheet B's values lets sheet A scrub them from the question
    preload_cfg = {
        "masking": {"columns": {"姓名": {"kind": "token", "type": "person"}}}
    }
    pre_registry: dict = {}
    pre_b = Masker(
        preload_cfg, salt="preload-salt", sheet_name="B", token_registry=pre_registry
    )
    pre_b.preload_tokens(pd.DataFrame({"姓名": ["仅B出现的姓名"]}))
    pre_a = Masker(
        preload_cfg, salt="preload-salt", sheet_name="A", token_registry=pre_registry
    )
    scrubbed = pre_a.scrub_text("查询 仅B出现的姓名 的记录")
    assert "仅B出现的姓名" not in scrubbed
    assert "⟦T:" in scrubbed

    # Affine transform is invertible
    raw_value = float(df_b["数值B"].iloc[0])
    masked_value = float(preview_b["数值B"].iloc[0])
    assert abs(masker_b.invert_number("数值B", masked_value) - raw_value) < 1e-3

    # Token is reversible
    token = str(preview_a["姓名"].iloc[0])
    assert masker_a.unmask_text(token) == str(df_a["姓名"].iloc[0])

    # Names known from tokenized columns must also be redacted inside remarks
    mini_cfg = {
        "masking": {
            "columns": {
                "姓名": {"kind": "token", "type": "person"},
                "备注": {"kind": "text_redact", "type": "text"},
            }
        }
    }
    mini = pd.DataFrame(
        {"姓名": ["张伟", "李娜"], "备注": ["张伟要更新信息", "李娜提交了申请"]}
    )
    mini_masker = Masker(mini_cfg)
    mini_preview, _, _ = mini_masker.build(mini)
    assert "张伟" not in mini_preview["备注"].iloc[0], mini_preview
    assert "李娜" not in mini_preview["备注"].iloc[1], mini_preview
    assert "⟦T:" in mini_preview["备注"].iloc[0]

    # Question scrubbing replaces direct identifiers, but not ordinary category
    # values or ambiguous short numeric values (e.g. a year).
    q_cfg = {
        "masking": {
            "columns": {
                "姓名": {"kind": "token", "type": "person"},
                "类别": {"kind": "token", "type": "category"},
                "编号": {"kind": "token", "type": "id"},
            }
        }
    }
    q_masker = Masker(q_cfg, salt="question-salt")
    q_masker.preload_tokens(
        pd.DataFrame({"姓名": ["张三"], "类别": ["正常"], "编号": ["2024"]})
    )
    scrubbed_q = q_masker.scrub_text("查询 张三 的正常记录，编号 2024")
    assert "张三" not in scrubbed_q
    assert "正常" in scrubbed_q
    assert "2024" in scrubbed_q

    # Source measures such as 销售数量 are value columns, not record counts.
    measure_result = pd.DataFrame({"销售数量": [10, 11, 12], "记录数": [10, 11, 12]})
    _measure_shared, measure_meta = share_result(measure_result, masker_a)
    assert "销售数量" in measure_meta["scaled_columns"]
    assert "记录数" in measure_meta["kept_columns"]

    zip_result = pd.DataFrame({"邮编": ["00123", "00456"], "记录数": [10, 11]})
    zip_shared, zip_meta = share_result(zip_result, masker_a)
    assert "邮编" in zip_meta["kept_columns"]
    assert list(zip_shared["邮编"]) == ["00123", "00456"]

    # A date_shift column whose values cannot be parsed falls back to tokens,
    # and the policy reported to the model is updated to match execution.
    bad_date = pd.DataFrame({"日期": ["not-a-date", "still-bad"]})
    bad_date_masker = Masker({"masking": {"columns": {"日期": {"kind": "date_shift"}}}})
    bad_date_masker.build(bad_date)
    assert bad_date_masker.policies["日期"].kind == "token"
    assert "退化为 Token" in bad_date_masker.policies["日期"].note

    # Result sharing must scale small aggregates too (no magnitude heuristic),
    # while counts/ranks stay exact and explicit exceptions stay real.
    small_result = pd.DataFrame(
        {
            "客单价": [500, 520, 480, 510, 505],
            "记录数": [10, 11, 12, 13, 14],
            "比率": [0.5, 0.6, 0.7, 0.8, 0.9],
        }
    )
    shared_small, small_meta = share_result(small_result, masker_a)
    assert float(shared_small["客单价"].iloc[0]) != 500.0
    assert "客单价" in small_meta["scaled_columns"]
    assert "记录数" in small_meta["kept_columns"]
    assert float(shared_small["记录数"].iloc[0]) == 10.0

    real_cfg = {
        "masking": {
            "result_sharing": "scaled",
            "result_real_columns": ["客单价"],
            "k_anonymity": 1,
        }
    }
    real_masker = Masker(real_cfg)
    shared_real, real_meta = share_result(small_result, real_masker)
    assert float(shared_real["客单价"].iloc[0]) == 500.0
    assert "客单价" in real_meta["kept_columns"]

    # Negative columns must preserve sign exactly (b=0 -> pure positive scale).
    neg_df = pd.DataFrame({"数值B": [-5.0, -0.4, 0.3, 4.0, 7.0]})
    neg_cfg = {"masking": {"columns": {"数值B": {"kind": "affine"}}}}
    for salt in ("s1", "s2", "s3", "s4", "s5"):
        neg_masker = Masker(neg_cfg, salt=salt)
        neg_preview, _, _ = neg_masker.build(neg_df)
        expected = (neg_df["数值B"] > 0).tolist()
        actual = (neg_preview["数值B"] > 0).tolist()
        assert actual == expected, (salt, actual, expected)

    # Local execution uses real numbers and tokenized categories
    params, _ = load_params(cfg)
    rules, _ = load_rules(cfg["rules"]["module"])
    raw_result, warnings, _ = run_code(MOCK_CODE, exec_a, params, rules)
    result_df = normalize_result(raw_result)
    assert "记录数" in result_df.columns
    assert "合计" in result_df.columns
    assert len(result_df) <= int(params["top_n"])
    assert warnings == [], warnings

    # Literal linting: structural numbers inside head/qcut/round/timedelta are
    # allowed; business thresholds and date strings are caught; column-name
    # string keys are not treated as thresholds.
    def _lits(code: str) -> list[str]:
        return lint_literals(ast.parse(code))

    assert _lits("result = df.head(20)") == []
    assert _lits("result = pd.qcut(df['x'], 12)") == []
    assert _lits("result = df.round(2)") == []
    assert _lits("result = df['date'] + pd.Timedelta(days=7)") == []
    assert _lits("result = df[df['x'] > params['threshold']]") == []
    assert _lits("result = df[df['x'] > 10000]")
    assert _lits("result = df[df['date'] > '2024-01-01']")
    assert _lits("result = df[df['code'] == '10000']")
    assert _lits("result = df.query('x > 10000')")
    assert _lits("result = df.query(\"date > '2024-01-01'\")")
    assert _lits("result = df.query('x > @threshold')") == []

    # Sandbox: generated code runs in a separate process; known escape hatches
    # are rejected before execution.
    _, _, sandbox_log = run_code(MOCK_CODE, exec_a, params, rules, sandbox="auto")
    assert "[sandbox]" in sandbox_log, sandbox_log
    for bad_code in (
        "np.ctypeslib.load_library('libc.so.6', '/lib')\nresult = df",
        "df['数量'].to_numpy().dump('/tmp/x.pkl')\nresult = df",
        "x = open('/etc/hostname')\nresult = df",
        "import socket\nresult = df",
        "lib = {}\nlib['system'](b'id')\nresult = df",
    ):
        try:
            run_code(bad_code, exec_a, params, rules)
        except CodeRejected:
            pass
        else:
            raise AssertionError(f"沙箱未拦截危险代码：{bad_code}")

    # Full multi-sheet pipeline
    out = root / "output" / "datamask_selftest_report.xlsx"
    vault = root / "output" / "datamask_selftest_vault.enc"
    if out.exists():
        out.unlink()
    if vault.exists():
        vault.unlink()
    result = analyze(
        excel_path=sample,
        question="请分析当前工作表的数据：找出关键规律和异常。",
        cfg=cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=out,
        vault_path=vault,
        key_path=root / ".keys" / "selftest.key",
    )
    assert Path(result["report"]).exists()
    assert set(result["sheets"].keys()) == {"明细A", "明细B"}
    assert result["sandbox"] in {"auto", "bwrap", "none"}
    assert result["restore_tokens"] is True

    # Default shape-mode stats must not expose absolute min/mean/max values.
    prompt_a = result["sheets"]["明细A"]["prompt"]
    assert "形态" in prompt_a
    assert "mean=" not in prompt_a and "min=" not in prompt_a
    # All model-visible data is wrapped in an unguessable delimiter.
    assert "<DATA_" in prompt_a and "</DATA_" in prompt_a
    # ID columns are tokenized in every sheet (all supported strategies are reversible).
    assert str(df_b["证件号"].iloc[0]) not in result["sheets"]["明细B"]["prompt"]
    # Numeric sharing is explicit, not magnitude-based.
    share_meta_a = result["sheets"]["明细A"]["share_meta"]
    assert "合计" in share_meta_a["scaled_columns"]
    assert "记录数" in share_meta_a["kept_columns"]
    # The scale factor must not leak into LLM prompts, report notes or the API.
    assert "scale" not in share_meta_a
    assert "g=" not in "\n".join(share_meta_a["notes"])
    assert "g=" not in result["sheets"]["明细A"]["interp_prompt"]

    combined = result["result"]
    assert set(combined["工作表"].astype(str)) == {"明细A", "明细B"}
    assert (
        not combined.astype(str).apply(lambda col: col.str.contains("⟦T:").any()).any()
    ), "结果表仍有未还原的 Token"

    shared = pd.read_excel(out, sheet_name="LLM所见结果")
    assert "工作表" in shared.columns
    assert shared["类别"].astype(str).str.startswith("⟦T:").any()

    policies = pd.read_excel(out, sheet_name="脱敏策略")
    assert set(policies["工作表"].astype(str)) == {"明细A", "明细B"}
    b_policy = policies[
        (policies["工作表"].astype(str) == "明细B")
        & (policies["列名"].astype(str) == "证件号")
    ]
    assert len(b_policy) == 1 and b_policy.iloc[0]["脱敏方式"] == "token"

    summary = pd.read_excel(out, sheet_name="分析结论")
    assert set(summary["工作表"].astype(str)) == {"明细A", "明细B"}
    assert summary["隐私说明"].astype(str).str.contains("缩放").any()
    logs = pd.read_excel(out, sheet_name="运行日志")
    assert set(logs["工作表"].astype(str)) == {"明细A", "明细B"}
    assert logs["执行输出"].astype(str).str.contains("sandbox").any()

    key = (root / ".keys" / "selftest.key").read_bytes()
    vault_data = load_vault(vault, key)
    assert set(vault_data["sheets"].keys()) == {"明细A", "明细B"}
    assert vault_data["tokens"]
    assert phone.encode() not in Path(vault).read_bytes()
    # Vault files are owner-only and atomically written.
    assert oct(Path(vault).stat().st_mode & 0o777) == "0o600"
    assert Path(vault).read_bytes().startswith(b"DMK1")

    # Masked report mode: keep tokens in the local report for external sharing.
    masked_report = root / "output" / "datamask_selftest_masked.xlsx"
    masked_result = analyze(
        excel_path=sample,
        question="请分析当前工作表的数据。",
        cfg=cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=masked_report,
        vault_path=root / "output" / "datamask_selftest_masked.enc",
        key_path=root / ".keys" / "selftest.key",
        restore_tokens=False,
    )
    assert masked_result["restore_tokens"] is False
    assert (
        masked_result["result"]
        .astype(str)
        .apply(lambda c: c.str.contains("⟦T:").any())
        .any()
    ), "未还原模式仍把 Token 还原成了原值"

    # Vault restore CLI: unmask the masked report using the encrypted vault.
    from datamask.vault_tool import unmask_workbook

    restored_report = root / "output" / "datamask_selftest_restored.xlsx"
    unmask_workbook(
        masked_report,
        restored_report,
        root / ".keys" / "selftest.key",
        root / "output" / "datamask_selftest_masked.enc",
    )
    restored_df = pd.read_excel(restored_report, sheet_name="结果数据")
    assert not (
        restored_df.astype(str).apply(lambda c: c.str.contains("⟦T:").any()).any()
    ), "vault 还原后仍有 Token"

    # Risk/profile sheets, audit log and traceability metadata.
    report_book = pd.ExcelFile(out)
    assert {"风险提示", "数据画像"}.issubset(set(report_book.sheet_names))
    assert result["source_sha256"]
    assert result["dataset_id"].startswith("ds_")
    assert result["policy_version"] == 1
    assert result["risk_level"] in {"低", "中", "高"}
    assert not result["risk"].empty
    assert audit_path.exists()
    audit_text = audit_path.read_text(encoding="utf-8")
    assert result["dataset_id"] in audit_text
    assert phone not in audit_text

    # Dry-run: no LLM, no vault, writes policy/risk/profile report.
    dry_out = root / "output" / "datamask_selftest_dryrun.xlsx"
    dry_result = analyze(
        excel_path=sample,
        question="q",
        cfg=cfg,
        llm=None,
        sheets="all",
        out_path=dry_out,
        dry_run=True,
    )
    assert dry_result["dry_run"] is True
    assert dry_result["vault"] is None
    assert {"脱敏策略", "风险提示", "数据画像"}.issubset(
        set(pd.ExcelFile(dry_out).sheet_names)
    )

    # CSV input support (single logical sheet).
    csv_path = root / "output" / "datamask_selftest_input.csv"
    pd.DataFrame(
        {
            "姓名": ["张三", "李四"],
            "手机号": ["13800138000", "13900139000"],
            "金额": [1, 2],
        }
    ).to_csv(csv_path, index=False)
    csv_dry = analyze(
        excel_path=csv_path,
        question="q",
        cfg=cfg,
        llm=None,
        out_path=root / "output" / "datamask_selftest_csv.xlsx",
        dry_run=True,
    )
    assert list(csv_dry["sheets"].keys()) == ["Sheet1"]

    # Vault restore supports dry-run and column allowlist.
    restore_stats = unmask_workbook(
        masked_report,
        None,
        root / ".keys" / "selftest.key",
        root / "output" / "datamask_selftest_masked.enc",
        columns=["类别"],
        dry_run=True,
    )
    assert restore_stats["dry_run"] is True
    assert restore_stats["replaced_tokens"] > 0

    # A value that exists only in sheet B must still be scrubbed from sheet A's
    # prompt (this is why analyze() preloads tokens across all sheets).
    cross_path = Path("/tmp/opencode/cross_sheet.xlsx")
    cross_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(cross_path, engine="openpyxl") as writer:
        pd.DataFrame(
            {"姓名": ["张三", "李四", "共同姓名"], "数值A": [1, 2, 3]}
        ).to_excel(writer, sheet_name="A", index=False)
        pd.DataFrame(
            {"姓名": ["王五", "赵六", "共同姓名"], "数值A": [4, 5, 6]}
        ).to_excel(writer, sheet_name="B", index=False)
    cross_cfg = {
        "masking": {
            "k_anonymity": 1,
            "preload_tokens": True,
            "columns": {
                "姓名": {"kind": "token", "type": "person"},
                "数值A": {"kind": "affine"},
            },
        },
        "params": {"top_n": 5},
        "execution": {"timeout": 30, "strict_literals": True},
        "rules": {"module": str(root / "rules.py")},
    }
    cross_result = analyze(
        excel_path=cross_path,
        question="查询 王五 的数值A",
        cfg=cross_cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=root / "output" / "datamask_selftest_cross_report.xlsx",
        vault_path=root / "output" / "datamask_selftest_cross_vault.enc",
        key_path=root / ".keys" / "selftest.key",
    )
    for sheet_name, info in cross_result["sheets"].items():
        assert "王五" not in info["prompt"], sheet_name

    def _find_token(vault_data, sheet, original):
        tokens = vault_data.get("tokens") or vault_data["sheets"].get(sheet, {}).get(
            "tokens", {}
        )
        for tok, info in tokens.items():
            if info.get("original") == original and info.get("type") == "person":
                return tok
        return None

    cross_key = (root / ".keys" / "selftest.key").read_bytes()
    cross_vault_data = load_vault(
        root / "output" / "datamask_selftest_cross_vault.enc", cross_key
    )
    assert _find_token(cross_vault_data, "A", "共同姓名") == _find_token(
        cross_vault_data, "B", "共同姓名"
    )

    # cross_sheet_tokens: false -> same value must get different tokens.
    iso_cfg = dict(cross_cfg)
    iso_cfg["masking"] = dict(cross_cfg["masking"])
    iso_cfg["masking"]["cross_sheet_tokens"] = False
    analyze(
        excel_path=cross_path,
        question="查询 共同姓名 的数值A",
        cfg=iso_cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=root / "output" / "datamask_selftest_iso_report.xlsx",
        vault_path=root / "output" / "datamask_selftest_iso_vault.enc",
        key_path=root / ".keys" / "selftest.key",
    )
    iso_vault = load_vault(
        root / "output" / "datamask_selftest_iso_vault.enc", cross_key
    )
    assert iso_vault["cross_sheet_tokens"] is False
    tok_a = _find_token(iso_vault, "A", "共同姓名")
    tok_b = _find_token(iso_vault, "B", "共同姓名")
    assert tok_a and tok_b and tok_a != tok_b

    # Direct LLM mode: full masked rows -> mocked JSON result -> local restore.
    direct_cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    direct_cfg["rules"]["module"] = str(root / "rules.py")
    direct_cfg.setdefault("llm", {})["mode"] = "direct"
    direct_cfg.setdefault("audit", {})["log_file"] = str(audit_path)
    direct_out = root / "output" / "datamask_selftest_direct_report.xlsx"
    direct_vault = root / "output" / "datamask_selftest_direct_vault.enc"
    direct_result = analyze(
        excel_path=sample,
        question="按类别汇总数值A",
        cfg=direct_cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=direct_out,
        vault_path=direct_vault,
        key_path=root / ".keys" / "selftest.key",
    )
    assert direct_result["llm_mode"] == "direct"
    direct_res = direct_result["result"]
    assert set(direct_res["工作表"].astype(str)) == {"明细A", "明细B"}
    assert (
        not direct_res.astype(str).apply(lambda c: c.str.contains("⟦T:").any()).any()
    ), "直出模式还原后仍有 Token"
    direct_shared = pd.read_excel(direct_out, sheet_name="LLM所见结果")
    assert direct_shared["类别"].astype(str).str.startswith("⟦T:").any()
    direct_summary = pd.read_excel(direct_out, sheet_name="分析结论")
    assert direct_summary["隐私说明"].astype(str).str.contains("直出模式").all()
    assert (root / "output" / "datamask_selftest_direct_vault.enc").exists()

    # Legacy vaults created before the rename remain readable.
    legacy_vault = root / "output" / "vault_20261026_162700.enc"
    legacy_key = root / ".keys" / "master.key"
    if legacy_vault.exists() and legacy_key.exists():
        legacy = load_vault(legacy_vault, legacy_key.read_bytes())
        assert "sheets" in legacy

    print("PASS")
    print(f"report: {result['report']}")
    print(f"vault : {result['vault']}")


if __name__ == "__main__":
    main()
