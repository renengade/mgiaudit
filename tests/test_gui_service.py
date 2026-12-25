"""Service-layer tests for the Streamlit masking workbench (no server needed)."""

from __future__ import annotations

import copy
import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path

import openpyxl
import pandas as pd
import yaml

import mgiaudit.gui_service as svc
from mgiaudit.masker import load_vault

ROOT = Path(__file__).resolve().parents[1]


class GuiServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = svc.load_app_config(ROOT / "config.yaml")
        cls.demo = svc.build_example_workbook()
        cls.infos = svc.inspect_workbook(cls.demo, "示例数据.xlsx", cls.cfg)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="mgiaudit-gui-service-test-")
        self._old_env = {
            key: os.environ.get(key)
            for key in (
                "MGIAUDIT_GUI_RUNS_DIR",
                "MGIAUDIT_GUI_KEY_PATH",
                "MGIAUDIT_GUI_AUDIT_LOG",
                "MGIAUDIT_GUI_POLICY_FILE",
            )
        }
        os.environ["MGIAUDIT_GUI_RUNS_DIR"] = str(Path(self._tmp.name) / "runs")
        os.environ["MGIAUDIT_GUI_KEY_PATH"] = str(
            Path(self._tmp.name) / "keys" / "master.key"
        )
        os.environ["MGIAUDIT_GUI_AUDIT_LOG"] = str(Path(self._tmp.name) / "audit.jsonl")
        os.environ["MGIAUDIT_GUI_POLICY_FILE"] = str(
            Path(self._tmp.name) / "gui_policy.yaml"
        )
        self.selected_infos = copy.deepcopy(self.infos)
        self.states = svc.initial_states(self.selected_infos)

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _find_col(self, sheet: str, name: str) -> dict:
        info = next(i for i in self.infos if i["sheet"] == sheet)
        return next(c for c in info["columns"] if c["name"] == name)

    def _generate(self, sheet_names: list[str] | None = None) -> svc.MaskArtifact:
        names = sheet_names or [i["sheet"] for i in self.selected_infos]
        selected = [i for i in self.selected_infos if i["sheet"] in names]
        return svc.generate_masked_workbook(
            self.demo,
            "示例数据.xlsx",
            self.cfg,
            selected,
            self.states,
            svc.default_output_name("示例数据.xlsx"),
        )

    # -- inspection and labels ------------------------------------------------

    def test_inspect_suggestions_and_labels(self) -> None:
        self.assertEqual([i["sheet"] for i in self.infos], ["明细A", "明细B"])
        # 系统建议按数据类型：文本→一致性 Token；类型用于问题/备注脱敏。
        expected_types = {
            "姓名": "person",
            "手机号": "phone",
            "证件号": "id",
            "地址": "address",
            "类别": "category",
            "备注": "text",
        }
        for name, ptype in expected_types.items():
            col = self._find_col("明细A", name)
            self.assertEqual((col["kind"], col["type"]), ("token", ptype), name)
            self.assertEqual(self._find_col("明细B", name)["kind"], "token")
            self.assertEqual(self._find_col("明细B", name)["type"], ptype)
        # 日期→日期平移，数值→保留原值。
        self.assertEqual(self._find_col("明细A", "日期")["kind"], "date_shift")
        for name in ("数值A", "数值B", "数量", "比率"):
            self.assertEqual(self._find_col("明细A", name)["kind"], "keep", name)
            self.assertEqual(self._find_col("明细B", name)["kind"], "keep", name)
        self.assertEqual(self.states["明细A"]["姓名"]["kind"], "token")
        self.assertEqual(self.states["明细A"]["日期"]["kind"], "date_shift")
        self.assertEqual(self.states["明细B"]["证件号"]["kind"], "token")
        self.assertEqual(
            svc.gui_default_policy({"dtype": "datetime64[ns]"}),
            "date_shift",
        )
        self.assertEqual(svc.gui_default_policy({"dtype": "object"}), "token")
        self.assertEqual(svc.gui_default_policy({"dtype": "float64"}), "keep")
        self.assertEqual(svc.kind_label("token"), "一致性 Token")
        self.assertEqual(svc.policy_label("token"), "一致性 Token")
        self.assertEqual(svc.policy_label("keep"), "保留原值")
        self.assertEqual(svc.GUI_KIND_ORDER[-1], "keep")
        self.assertEqual(len(svc.GUI_KIND_CHOICES), len(svc.GUI_KIND_ORDER))

    def test_inspect_returns_one_real_sample_row(self) -> None:
        info = next(i for i in self.infos if i["sheet"] == "明细A")
        self.assertGreaterEqual(int(info["sample_row"]), 1)
        text, row = svc.column_sample(self._find_col("明细A", "姓名"))
        self.assertTrue(text)
        self.assertEqual(row, int(info["sample_row"]))
        # Samples are optional: without them the policy table shows no values.
        plain = svc.inspect_workbook(
            self.demo, "示例数据.xlsx", self.cfg, include_samples=False
        )
        self.assertNotIn("sample", plain[0]["columns"][0])
        self.assertEqual(svc.column_sample(plain[0]["columns"][0]), ("", 0))

    def test_sample_row_prefers_fullest_row_and_falls_back(self) -> None:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "样例"
        ws.append(["姓名", "备注"])
        ws.append([None, None])
        ws.append(["张三", None])
        ws.append(["李四", "有备注"])
        buf = io.BytesIO()
        wb.save(buf)

        infos = svc.inspect_workbook(buf.getvalue(), "样例.xlsx", self.cfg)
        info = infos[0]
        # Blank rows are dropped while reading, and the fullest row wins.
        self.assertEqual(int(info["sample_row"]), 2)
        self.assertEqual(svc.column_sample(info["columns"][0]), ("李四", 2))

        wb2 = openpyxl.Workbook()
        ws2 = wb2.active
        ws2.title = "样例"
        ws2.append(["姓名", "备注"])
        ws2.append(["张三", None])
        ws2.append([None, "稍后才有"])
        buf2 = io.BytesIO()
        wb2.save(buf2)
        info2 = svc.inspect_workbook(buf2.getvalue(), "样例.xlsx", self.cfg)[0]
        self.assertEqual(int(info2["sample_row"]), 1)
        # An empty cell in the sample row falls back to the first non-empty value.
        self.assertEqual(svc.column_sample(info2["columns"][1]), ("稍后才有", 2))

    def test_sample_text_formats_and_truncates(self) -> None:
        self.assertEqual(svc.sample_text(None), "")
        self.assertEqual(svc.sample_text(float("nan")), "")
        self.assertEqual(svc.sample_text("  多  空格\n值 "), "多 空格 值")
        self.assertEqual(svc.sample_text(pd.Timestamp("2024-04-26")), "2024-04-26")
        self.assertEqual(svc.sample_text(15332181960), "15332181960")
        self.assertEqual(svc.sample_text("x" * 80).endswith("…"), True)
        self.assertEqual(len(svc.sample_text("x" * 80)), svc.SAMPLE_TEXT_LIMIT)

    def test_modified_flags_follow_suggestions(self) -> None:
        col = self._find_col("明细A", "手机号")
        self.assertFalse(svc.is_policy_modified(col, self.states["明细A"]["手机号"]))
        changed = {"kind": "keep", "type": "generic", "note": ""}
        self.assertTrue(svc.is_policy_modified(col, changed))
        self.assertFalse(
            svc.is_policy_modified(
                self._find_col("明细A", "数值A"),
                {"kind": "keep", "type": "generic", "note": ""},
            )
        )
        self.assertTrue(
            svc.is_policy_modified(
                self._find_col("明细A", "数值A"),
                {"kind": "affine", "type": "generic", "note": ""},
            )
        )

    # -- filenames ------------------------------------------------------------

    def test_filename_rules(self) -> None:
        self.assertEqual(
            svc.validate_source_filename("C:\\fakepath\\员工名册.XLSX"),
            "员工名册.XLSX",
        )
        self.assertEqual(
            svc.default_output_name("员工名册.xlsx"), "员工名册_masked.xlsx"
        )
        self.assertEqual(
            svc.validate_output_name("员工名册_masked.xlsx", "员工名册.xlsx"),
            "员工名册_masked.xlsx",
        )
        self.assertEqual(
            svc.default_policy_name("员工名册_masked.xlsx"),
            "员工名册_masked_policy.yaml",
        )
        for bad in ("a.xlsm", "a.csv", "a.xlsx.exe", "", "a.doc"):
            with self.assertRaises(svc.GuiError):
                svc.validate_source_filename(bad)
        # Word/PDF/xls 现在是合法上传类型；.xls 输出统一为 .xlsx。
        self.assertEqual(svc.validate_source_filename("合同.docx"), "合同.docx")
        self.assertEqual(svc.validate_source_filename("报告.PDF"), "报告.PDF")
        self.assertEqual(svc.source_kind("a.xlsx"), "excel")
        self.assertEqual(svc.source_kind("a.xls"), "excel")
        self.assertEqual(svc.source_kind("a.docx"), "word")
        self.assertEqual(svc.source_kind("a.pdf"), "pdf")
        self.assertEqual(svc.default_output_name("合同.docx"), "合同_masked.docx")
        self.assertEqual(svc.default_output_name("报告.pdf"), "报告_masked.pdf")
        self.assertEqual(svc.default_output_name("旧表.xls"), "旧表_masked.xlsx")
        self.assertEqual(svc.default_restore_name("合同.docx"), "合同_restored.docx")
        with self.assertRaises(svc.GuiError):
            svc.validate_output_name("旧表_masked.xls", "旧表.xls")
        for bad in (
            "员工名册.xlsx",  # same as source, case-insensitively
            "员工名册.XLSX",
            "子目录/输出.xlsx",
            "子目录\\输出.xlsx",
            "输出.xls",
            "",
            ".xlsx",
            "CON.xlsx",
        ):
            with self.assertRaises(svc.GuiError):
                svc.validate_output_name(bad, "员工名册.xlsx")

    # -- policy validation ----------------------------------------------------

    def test_validation_accepts_default_suggestions(self) -> None:
        svc.validate_states(self.selected_infos, self.states)
        counts = svc.count_policies(self.selected_infos, self.states)
        self.assertEqual(counts["token"], 12)
        self.assertEqual(counts["date_shift"], 2)
        self.assertEqual(counts["keep"], 8)
        self.assertEqual(sum(counts.values()), 22)

    def test_validation_blocks_bad_kinds_and_dtypes(self) -> None:
        states = copy.deepcopy(self.states)
        states["明细A"]["姓名"]["kind"] = "encrypt"
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(any("不支持的脱敏策略" in p for p in ctx.exception.problems))

        states = copy.deepcopy(self.states)
        states["明细A"]["日期"] = {"kind": "affine", "type": "generic", "note": ""}
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(any("不适用于日期列" in p for p in ctx.exception.problems))

        states = copy.deepcopy(self.states)
        states["明细A"]["数值A"] = {"kind": "date_shift", "type": "generic", "note": ""}
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(any("不适用于数值列" in p for p in ctx.exception.problems))

        # Numeric-only strategies are rejected on text columns instead of
        # silently turning every value into NaN.
        states = copy.deepcopy(self.states)
        states["明细A"]["姓名"] = {"kind": "affine", "type": "generic", "note": ""}
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(any("仅适用于数值列" in p for p in ctx.exception.problems))

        # Text dates are allowed to use date_shift even when read as strings,
        # because value-based auto detection can suggest it.
        info = copy.deepcopy(self.selected_infos)
        for item in info:
            if item["sheet"] == "明细A":
                for col in item["columns"]:
                    if col["name"] == "日期":
                        col["dtype"] = "str"
        states = copy.deepcopy(self.states)
        svc.validate_states(info, states)

    def test_validation_rejects_removed_irreversible_kinds(self) -> None:
        for kind in ("drop", "bucket", "redact", "hash_nonreversible", "format_token"):
            states = copy.deepcopy(self.states)
            states["明细A"]["姓名"] = {"kind": kind, "type": "generic", "note": ""}
            with self.assertRaises(svc.PolicyValidationError) as ctx:
                svc.validate_states(self.selected_infos, states)
            self.assertTrue(
                any("不支持的脱敏策略" in p for p in ctx.exception.problems)
            )

    def test_validation_requires_a_sheet(self) -> None:
        with self.assertRaises(svc.PolicyValidationError):
            svc.validate_states([], self.states)

    # -- generation -----------------------------------------------------------

    def test_generate_returns_consistent_workbook_and_preview(self) -> None:
        artifact = self._generate()
        self.assertEqual(artifact.output_name, "示例数据_masked.xlsx")
        self.assertEqual(artifact.preview_row_counts, {"明细A": 180, "明细B": 150})
        self.assertEqual(artifact.sheet_rows, {"明细A": 180, "明细B": 150})
        self.assertEqual(
            set(artifact.kept_columns),
            {
                ("明细A", "数值A"),
                ("明细A", "数值B"),
                ("明细A", "数量"),
                ("明细A", "比率"),
                ("明细B", "数值A"),
                ("明细B", "数值B"),
                ("明细B", "数量"),
                ("明细B", "比率"),
            },
        )

        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        self.assertEqual(wb.sheetnames, ["明细A", "明细B", "脱敏策略", "脱敏后结构"])
        wb.close()

        # The preview sample comes from the bytes we hand to the browser.
        out_a = pd.read_excel(io.BytesIO(artifact.content), sheet_name="明细A")
        sample = artifact.preview_samples["明细A"]
        self.assertEqual(len(sample), svc.PREVIEW_SAMPLE_LIMIT)
        self.assertEqual(len(out_a), 180)
        for column in ("姓名", "手机号", "备注"):
            self.assertEqual(
                list(out_a[column].head(len(sample)).astype(str)),
                list(sample[column].astype(str)),
            )
        self.assertNotEqual(
            str(out_a["姓名"].iloc[0]),
            str(artifact.originals_samples["明细A"]["姓名"].iloc[0]),
        )

        # ID columns are tokenized everywhere (no irreversible drop strategy).
        sample_b = artifact.preview_samples["明细B"]
        self.assertIn("证件号", sample_b.columns)
        self.assertTrue(sample_b["证件号"].astype(str).str.startswith("⟦T:").all())
        stats_b = {row["name"]: row for row in artifact.column_stats["明细B"]}
        self.assertNotIn("removed", stats_b["证件号"])
        self.assertEqual(
            stats_b["证件号"]["masked_non_null"], stats_b["证件号"]["original_non_null"]
        )

    def test_generate_keeps_token_consistency_across_sheets(self) -> None:
        artifact = self._generate()
        a0 = artifact.preview_samples["明细A"]
        b0 = artifact.preview_samples["明细B"]
        # Demo rows start from the same entity pool in both sheets.
        self.assertEqual(
            str(artifact.originals_samples["明细A"]["姓名"].iloc[0]),
            str(artifact.originals_samples["明细B"]["姓名"].iloc[0]),
        )
        self.assertEqual(str(a0["姓名"].iloc[0]), str(b0["姓名"].iloc[0]))

        # Same original value -> same token, and distinct values stay distinct.
        out_a = pd.read_excel(io.BytesIO(artifact.content), sheet_name="明细A")
        raw_a = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")
        pairs = pd.DataFrame(
            {"raw": raw_a["手机号"].astype(str), "tok": out_a["手机号"].astype(str)}
        )
        self.assertEqual(pairs["raw"].nunique(), pairs["tok"].nunique())
        self.assertEqual(int(pairs.groupby("raw")["tok"].nunique().max()), 1)

    def test_generate_only_writes_selected_sheets(self) -> None:
        artifact = self._generate(["明细B"])
        self.assertEqual(list(artifact.preview_samples), ["明细B"])
        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        self.assertEqual(wb.sheetnames, ["明细B", "脱敏策略", "脱敏后结构"])
        wb.close()
        self.assertEqual(artifact.sheet_rows, {"明细B": 150})

    def test_separate_runs_use_fresh_random_tokens(self) -> None:
        first = self._generate(["明细A"])
        second = self._generate(["明细A"])
        self.assertNotEqual(
            str(first.preview_samples["明细A"]["姓名"].iloc[0]),
            str(second.preview_samples["明细A"]["姓名"].iloc[0]),
        )

    def test_generate_rejects_bad_output_name_and_bad_policies(self) -> None:
        selected = self.selected_infos
        with self.assertRaises(svc.GuiError):
            svc.generate_masked_workbook(
                self.demo,
                "示例数据.xlsx",
                self.cfg,
                selected,
                self.states,
                "示例数据.xlsx",
            )
        bad = copy.deepcopy(self.states)
        for name in bad["明细A"]:
            bad["明细A"][name] = {"kind": "encrypt", "type": "generic", "note": ""}
        with self.assertRaises(svc.PolicyValidationError):
            svc.generate_masked_workbook(
                self.demo,
                "示例数据.xlsx",
                self.cfg,
                selected,
                bad,
                "输出.xlsx",
            )

    # -- saved runs and restore ----------------------------------------------

    def test_generate_saves_run_and_restores_reversible_columns(self) -> None:
        artifact = self._generate()
        self.assertIsNotNone(artifact.run_id)
        self.assertTrue(artifact.restore_available)

        run_dir = Path(os.environ["MGIAUDIT_GUI_RUNS_DIR"]) / artifact.run_id
        self.assertTrue((run_dir / "masked.xlsx").is_file())
        self.assertTrue((run_dir / "vault.enc").is_file())
        self.assertTrue((run_dir / "meta.json").is_file())
        self.assertTrue(Path(os.environ["MGIAUDIT_GUI_KEY_PATH"]).is_file())
        self.assertEqual((run_dir / "masked.xlsx").read_bytes(), artifact.content)

        runs = svc.list_runs()
        self.assertEqual([r.run_id for r in runs], [artifact.run_id])
        record = runs[0]
        self.assertEqual(record.source_filename, "示例数据.xlsx")
        self.assertEqual(record.masked_filename, "示例数据_masked.xlsx")
        self.assertEqual(record.sheets, ["明细A", "明细B"])
        self.assertEqual(record.rows, 330)
        self.assertEqual(record.columns, 22)
        self.assertEqual(record.restorable_count, 14)

        result = svc.restore_run(artifact.run_id)
        self.assertEqual(result.run_id, artifact.run_id)
        self.assertEqual(result.suggested_output_name, "示例数据_restored.xlsx")
        self.assertEqual(result.unresolved_tokens, 0)
        self.assertFalse(result.failed_cells)
        self.assertTrue(result.total_restored_cells > 0)

        # Compare every restored cell with the original synthetic workbook.
        original_a = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")
        original_b = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细B")
        restored_a = pd.read_excel(io.BytesIO(result.content), sheet_name="明细A")
        restored_b = pd.read_excel(io.BytesIO(result.content), sheet_name="明细B")
        self.assertEqual(len(restored_a), len(original_a))
        self.assertEqual(len(restored_b), len(original_b))
        for col in ("姓名", "手机号", "证件号", "地址", "类别", "备注"):
            self.assertEqual(
                list(original_a[col].astype(str)),
                list(restored_a[col].astype(str)),
                msg=f"明细A.{col} did not restore exactly",
            )
        for col in ("姓名", "手机号", "证件号", "地址", "类别", "备注"):
            self.assertEqual(
                list(original_b[col].astype(str)),
                list(restored_b[col].astype(str)),
                msg=f"明细B.{col} did not restore exactly",
            )
        for frame in ("明细A", "明细B"):
            orig = original_a if frame == "明细A" else original_b
            rest = restored_a if frame == "明细A" else restored_b
            date_diff = (
                (pd.to_datetime(orig["日期"]) - pd.to_datetime(rest["日期"]))
                .abs()
                .max()
            )
            self.assertEqual(date_diff, pd.Timedelta(0))
            # Affine/scale values were rounded in the masked preview, so allow
            # a tiny rounding tolerance for float columns; counts must match.
            for col in ("数值A", "数值B", "比率"):
                diff = (orig[col].astype(float) - rest[col].astype(float)).abs().max()
                self.assertLess(diff, 1e-3, msg=f"{frame}.{col}")
            self.assertEqual(
                list(orig["数量"].astype(int)), list(rest["数量"].astype(int))
            )
        self.assertIn("证件号", restored_b.columns)
        self.assertEqual(
            list(original_b["证件号"].astype(str)),
            list(restored_b["证件号"].astype(str)),
        )

    def test_restore_processed_workbook_by_token_map(self) -> None:
        import openpyxl

        artifact = self._generate()
        # Take three masked name tokens from the saved masked copy.
        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        ws = wb["明细A"]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        header = list(rows[0])
        name_idx = header.index("姓名")
        tokens = [str(r[name_idx]) for r in rows[1:4]]
        self.assertTrue(all(t.startswith("⟦T:") for t in tokens))
        originals = list(
            pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")["姓名"]
            .astype(str)
            .iloc[:3]
        )

        summary = openpyxl.Workbook()
        sheet = summary.active
        sheet.title = "业务汇总"
        sheet.append(["分组", "合计", "说明"])
        sheet.append([tokens[0], 3, f"引用 {tokens[1]}"])
        sheet.append([tokens[2], 5, "普通说明"])
        sheet.append(["⟦T:deadbeefcafebabe⟧", 1, "未知 Token"])
        buf = io.BytesIO()
        summary.save(buf)
        processed = buf.getvalue()

        found = svc.scan_processed_workbook(processed, "业务汇总.xlsx")
        self.assertEqual(found, set(tokens) | {"⟦T:deadbeefcafebabe⟧"})
        matches = svc.match_runs_for_tokens(found)
        self.assertEqual(matches[artifact.run_id], 3)
        self.assertEqual(
            matches,
            {run.run_id: 3 for run in svc.list_runs()},
        )

        result = svc.restore_processed_workbook(
            processed, "业务汇总.xlsx", artifact.run_id
        )
        self.assertEqual(result.replaced_tokens, 3)
        self.assertEqual(result.unresolved_tokens, 1)
        self.assertEqual(result.changed_cells, 3)
        self.assertEqual(result.sheets, ["业务汇总"])
        self.assertEqual(result.run_id, artifact.run_id)
        self.assertEqual(result.input_filename, "业务汇总.xlsx")
        self.assertEqual(result.suggested_output_name, "业务汇总_restored.xlsx")

        out_wb = openpyxl.load_workbook(io.BytesIO(result.content))
        out = out_wb["业务汇总"]
        self.assertEqual(out["A2"].value, originals[0])
        self.assertEqual(out["B2"].value, 3)
        self.assertEqual(out["C2"].value, f"引用 {originals[1]}")
        self.assertEqual(out["A3"].value, originals[2])
        self.assertEqual(out["C4"].value, "未知 Token")
        out_wb.close()

        # All tokens already restored -> second pass has nothing to replace.
        second = svc.restore_processed_workbook(
            result.content, "业务汇总.xlsx", artifact.run_id
        )
        self.assertEqual(second.replaced_tokens, 0)
        self.assertEqual(second.unresolved_tokens, 1)
        self.assertEqual(second.changed_cells, 0)

    def test_restore_processed_workbook_reverses_numeric_and_date_columns(self) -> None:
        import openpyxl

        self.states["明细A"]["日期"] = {
            "kind": "date_shift",
            "type": "generic",
            "note": "",
        }
        self.states["明细A"]["数值A"] = {"kind": "scale", "type": "generic", "note": ""}
        self.states["明细A"]["数值B"] = {
            "kind": "affine",
            "type": "generic",
            "note": "",
        }
        self.states["明细B"]["日期"] = {
            "kind": "date_shift",
            "type": "generic",
            "note": "",
        }
        self.states["明细B"]["数值A"] = {"kind": "scale", "type": "generic", "note": ""}
        self.states["明细B"]["数值B"] = {
            "kind": "affine",
            "type": "generic",
            "note": "",
        }
        artifact = self._generate(["明细A"])
        run_dir = Path(os.environ["MGIAUDIT_GUI_RUNS_DIR"]) / artifact.run_id
        vault = load_vault(
            run_dir / "vault.enc",
            Path(os.environ["MGIAUDIT_GUI_KEY_PATH"]).read_bytes(),
        )
        affine_b = float(
            vault["sheets"]["明细A"]["columns"]["数值B"]["params"].get("b", 0.0)
        )
        affine_restorable = affine_b == 0.0
        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        rows = list(wb["明细A"].iter_rows(values_only=True))
        wb.close()
        header = [str(h) for h in rows[0]]
        idx = {name: header.index(name) for name in ("姓名", "日期", "数值A", "数值B")}
        masked_rows = [
            [r[idx["姓名"]], r[idx["日期"]], r[idx["数值A"]], r[idx["数值B"]]]
            for r in rows[1:4]
        ]
        original_a = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")

        # 1) Same-sheet-name processed workbook + a renamed summary sheet.
        book = openpyxl.Workbook()
        ws = book.active
        ws.title = "明细A"
        ws.append(["姓名", "日期", "数值A", "数值B"])
        for row in masked_rows:
            ws.append(row)
        summary = book.create_sheet("汇总")
        summary.append(["日期", "数值A"])
        summary.append([masked_rows[0][1], masked_rows[0][2]])
        summary.append([masked_rows[1][1], masked_rows[1][2]])
        buf = io.BytesIO()
        book.save(buf)

        result = svc.restore_processed_workbook(
            buf.getvalue(), "加工结果.xlsx", artifact.run_id
        )
        self.assertEqual(result.replaced_tokens, 3)  # 明细A name column tokens
        self.assertEqual(result.unresolved_tokens, 0)
        # 明细A: 3 dates + 3 数值A; 汇总: 2 dates + 2 数值A
        # 数值B 是带截距 affine，加工表无法判断是否已聚合，只有 b=0 时才还原。
        self.assertEqual(
            result.ambiguous_columns,
            []
            if affine_restorable
            else ["明细A.数值B（affine 含截距，加工后可能为聚合值，未还原）"],
        )
        self.assertEqual(result.restored_dates, 5)
        self.assertEqual(result.restored_numbers, 5 + (3 if affine_restorable else 0))
        kinds = {(c["sheet"], c["column"]): c["kind"] for c in result.restored_columns}
        self.assertEqual(kinds[("明细A", "日期")], "date_shift")
        self.assertEqual(kinds[("明细A", "数值A")], "scale")
        if affine_restorable:
            self.assertEqual(kinds[("明细A", "数值B")], "affine")
        else:
            self.assertNotIn(("明细A", "数值B"), kinds)
        self.assertEqual(kinds[("汇总", "日期")], "date_shift")
        self.assertEqual(kinds[("汇总", "数值A")], "scale")

        out_wb = openpyxl.load_workbook(io.BytesIO(result.content))
        out_ws = out_wb["明细A"]
        for row_idx in range(2, 5):
            orig_idx = row_idx - 2
            self.assertEqual(
                out_ws.cell(row=row_idx, column=1).value,
                original_a["姓名"].iloc[orig_idx],
            )
            self.assertEqual(
                pd.Timestamp(out_ws.cell(row=row_idx, column=2).value),
                pd.Timestamp(original_a["日期"].iloc[orig_idx]),
            )
            self.assertAlmostEqual(
                float(out_ws.cell(row=row_idx, column=3).value),
                float(original_a["数值A"].iloc[orig_idx]),
                places=3,
            )
            self.assertAlmostEqual(
                float(out_ws.cell(row=row_idx, column=4).value),
                float(
                    original_a["数值B"].iloc[orig_idx]
                    if affine_restorable
                    else masked_rows[orig_idx][3]
                ),
                places=3,
            )
        out_summary = out_wb["汇总"]
        self.assertEqual(
            pd.Timestamp(out_summary["A2"].value),
            pd.Timestamp(original_a["日期"].iloc[0]),
        )
        self.assertAlmostEqual(
            float(out_summary["B3"].value),
            float(original_a["数值A"].iloc[1]),
            places=3,
        )
        out_wb.close()

        # 2) Token-free processed table restores numeric/date columns via header matching.
        no_token_book = openpyxl.Workbook()
        nts = no_token_book.active
        nts.title = "汇总"
        nts.append(["日期", "数值A", "数值B"])
        for row in masked_rows:
            nts.append([row[1], row[2], row[3]])
        buf3 = io.BytesIO()
        no_token_book.save(buf3)
        no_token_data = buf3.getvalue()
        col_matches = svc.match_runs_for_workbook(no_token_data, "无Token汇总.xlsx")
        self.assertEqual(col_matches[artifact.run_id]["tokens"], 0)
        self.assertEqual(col_matches[artifact.run_id]["columns"], 3)
        no_token_result = svc.restore_processed_workbook(
            no_token_data, "无Token汇总.xlsx", artifact.run_id
        )
        self.assertEqual(no_token_result.replaced_tokens, 0)
        self.assertEqual(no_token_result.restored_dates, 3)
        self.assertEqual(
            no_token_result.restored_numbers, 3 + (3 if affine_restorable else 0)
        )

        # 3) Ambiguous shared numeric column on a renamed sheet is skipped.
        both = self._generate()
        both_rows = []
        wb = openpyxl.load_workbook(io.BytesIO(both.content), read_only=True)
        b_header = list(next(wb["明细B"].iter_rows(values_only=True)))
        b_row = list(
            next(wb["明细B"].iter_rows(min_row=2, max_row=2, values_only=True))
        )
        wb.close()
        b_val = b_row[b_header.index("数值B")]
        ambiguous_book = openpyxl.Workbook()
        s = ambiguous_book.active
        s.title = "汇总"
        s.append(["数值B"])
        s.append([b_val])
        buf2 = io.BytesIO()
        ambiguous_book.save(buf2)
        ambiguous = svc.restore_processed_workbook(
            buf2.getvalue(), "汇总.xlsx", both.run_id
        )
        self.assertEqual(ambiguous.restored_numbers, 0)
        self.assertEqual(ambiguous.ambiguous_columns, ["汇总.数值B"])

    def test_restore_processed_workbook_rejects_bad_input_and_wrong_run(self) -> None:
        import openpyxl

        first = self._generate(["明细A"])
        second = self._generate(["明细A"])
        wb = openpyxl.load_workbook(io.BytesIO(first.content), read_only=True)
        ws = wb["明细A"]
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
        token = str(rows[1][0])
        out = openpyxl.Workbook()
        s = out.active
        s.append(["值"])
        s.append([token])
        buf = io.BytesIO()
        out.save(buf)
        processed = buf.getvalue()

        # Wrong run: token remains and is reported unresolved.
        wrong = svc.restore_processed_workbook(processed, "处理.xlsx", second.run_id)
        self.assertEqual(wrong.replaced_tokens, 0)
        self.assertEqual(wrong.unresolved_tokens, 1)
        self.assertEqual(svc.match_runs_for_tokens({token})[first.run_id], 1)
        self.assertEqual(svc.match_runs_for_tokens({token})[second.run_id], 0)

        with self.assertRaises(svc.GuiError):
            svc.restore_processed_workbook(
                processed, "处理.xlsx", first.run_id, "处理.xlsx"
            )
        with self.assertRaises(svc.GuiError):
            svc.scan_processed_workbook(b"not an xlsx", "处理.xlsx")
        with self.assertRaises(svc.GuiError):
            svc.scan_processed_workbook(processed, "处理.xlsm")
        with self.assertRaises(svc.GuiError):
            svc.restore_processed_workbook(b"not an xlsx", "处理.xlsx", first.run_id)

    def test_restore_rejects_bad_names_wrong_key_and_missing_run(self) -> None:
        artifact = self._generate(["明细A"])
        with self.assertRaises(svc.GuiError):
            svc.restore_run(artifact.run_id, "示例数据.xlsx")
        with self.assertRaises(svc.GuiError):
            svc.restore_run(artifact.run_id, "子目录/还原.xlsx")
        with self.assertRaises(svc.GuiError):
            svc.restore_run("../escape")

        key_path = Path(os.environ["MGIAUDIT_GUI_KEY_PATH"])
        key_path.write_bytes(b"\x00" * 32)
        with self.assertRaises(svc.GuiError) as ctx:
            svc.restore_run(artifact.run_id)
        self.assertIn("vault 解密失败", str(ctx.exception))

        key_path.unlink()
        with self.assertRaises(svc.GuiError) as ctx:
            svc.restore_run(artifact.run_id)
        self.assertIn("密钥", str(ctx.exception))

    def test_metadata_has_no_raw_values_and_delete_removes_run(self) -> None:
        artifact = self._generate(["明细A"])
        run_dir = Path(os.environ["MGIAUDIT_GUI_RUNS_DIR"]) / artifact.run_id
        meta_text = (run_dir / "meta.json").read_text(encoding="utf-8")
        original = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")
        self.assertNotIn(str(original["姓名"].iloc[0]), meta_text)
        self.assertNotIn(str(original["手机号"].iloc[0]), meta_text)

        svc.delete_run(artifact.run_id)
        self.assertFalse(run_dir.exists())
        self.assertEqual(svc.list_runs(), [])
        with self.assertRaises(svc.GuiError):
            svc.delete_run(artifact.run_id)
        with self.assertRaises(svc.GuiError):
            svc.delete_run("../escape")

    def test_retention_keeps_only_latest_runs(self) -> None:
        old_keep = os.environ.get("MGIAUDIT_GUI_KEEP_RUNS")
        os.environ["MGIAUDIT_GUI_KEEP_RUNS"] = "1"
        try:
            first = self._generate(["明细A"])
            second = self._generate(["明细A"])
            self.assertNotEqual(first.run_id, second.run_id)
            runs = svc.list_runs()
            self.assertEqual([r.run_id for r in runs], [second.run_id])
            first_dir = Path(os.environ["MGIAUDIT_GUI_RUNS_DIR"]) / first.run_id
            self.assertFalse(first_dir.exists())
            self.assertTrue(svc.restore_run(second.run_id).content)
        finally:
            if old_keep is None:
                os.environ.pop("MGIAUDIT_GUI_KEEP_RUNS", None)
            else:
                os.environ["MGIAUDIT_GUI_KEEP_RUNS"] = old_keep

    # -- policy YAML import / export ------------------------------------------

    def test_export_then_import_round_trip(self) -> None:
        self.states["明细A"]["姓名"] = {"kind": "keep", "type": "generic", "note": ""}
        self.states["明细A"]["日期"] = {"kind": "token", "type": "generic", "note": ""}
        raw = svc.export_policy_yaml(self.selected_infos, self.states)
        parsed = yaml.safe_load(raw.decode("utf-8"))
        self.assertIn("masking", parsed)
        self.assertIn("明细A", parsed["masking"]["sheets"])

        fresh = svc.initial_states(self.infos)
        result = svc.import_policy_yaml(raw, self.selected_infos, fresh)
        self.assertEqual(result.skipped, [])
        self.assertEqual(result.applied, 22)
        self.assertEqual(result.states["明细A"]["姓名"]["kind"], "keep")
        self.assertEqual(result.states["明细A"]["日期"]["kind"], "token")
        self.assertEqual(result.states["明细A"]["日期"]["type"], "generic")
        svc.validate_states(self.selected_infos, result.states)

    def test_import_matches_existing_columns_and_reports_skips(self) -> None:
        overlay = {
            "masking": {
                "sheets": {
                    "明细A": {
                        "columns": {
                            "姓名": {"kind": "keep"},
                            "手机号": "token",
                            "不存在的列": {"kind": "keep"},
                        }
                    },
                    "不存在的工作表": {"columns": {"姓名": {"kind": "keep"}}},
                }
            }
        }
        raw = yaml.safe_dump(overlay, allow_unicode=True).encode("utf-8")
        before = copy.deepcopy(self.states)
        result = svc.import_policy_yaml(raw, self.selected_infos, self.states)
        self.assertEqual(result.applied, 2)
        self.assertEqual(
            set(result.skipped), {"明细A.不存在的列", "不存在的工作表.姓名"}
        )
        self.assertEqual(result.states["明细A"]["姓名"]["kind"], "keep")
        self.assertEqual(result.states["明细A"]["手机号"]["kind"], "token")
        self.assertEqual(result.states["明细A"]["证件号"], before["明细A"]["证件号"])
        # Never mutates the caller's state in place.
        self.assertEqual(self.states, before)

    def test_import_rejects_bad_policies_atomically(self) -> None:
        bad_kind = {
            "masking": {
                "sheets": {
                    "明细A": {
                        "columns": {
                            "姓名": {"kind": "keep"},
                            "手机号": {"kind": "encrypt"},
                        }
                    }
                }
            }
        }
        before = copy.deepcopy(self.states)
        with self.assertRaises(svc.GuiError):
            svc.import_policy_yaml(
                yaml.safe_dump(bad_kind, allow_unicode=True),
                self.selected_infos,
                self.states,
            )
        self.assertEqual(self.states, before)

        cases = [
            {"masking": {"sheets": {"明细A": {"columns": {"姓名": {"kind": "auto"}}}}}},
            {"masking": {}},
            {"something": {}},
            [1, 2, 3],
        ]
        for payload in cases:
            with self.assertRaises(svc.GuiError):
                svc.import_policy_yaml(
                    yaml.safe_dump(payload, allow_unicode=True),
                    self.selected_infos,
                    self.states,
                )
        with self.assertRaises(svc.GuiError):
            svc.import_policy_yaml(
                "masking: [unclosed", self.selected_infos, self.states
            )
        with self.assertRaises(svc.GuiError):
            svc.import_policy_yaml(b"\xff\xfe\x00", self.selected_infos, self.states)

    # -- policy module and audit log -----------------------------------------

    def test_policy_store_roundtrip_and_inspection_overrides(self) -> None:
        default = svc.load_gui_policy(self.cfg)
        self.assertEqual(
            default["dtype_defaults"],
            {"datetime": "date_shift", "numeric": "keep", "text": "token"},
        )
        self.assertEqual(default["columns"], {})
        self.assertEqual(default["sheets"], {})

        custom = {
            "dtype_defaults": {
                "datetime": "date_shift",
                "numeric": "affine",
                "text": "token",
            },
            "columns": {"手机号": "keep"},
            "sheets": {"明细A": {"备注": "text_redact"}},
        }
        path = svc.save_gui_policy(custom, self.cfg)
        self.assertTrue(path.is_file())
        loaded = svc.load_gui_policy(self.cfg)
        self.assertEqual(loaded["columns"], {"手机号": "keep"})
        self.assertEqual(loaded["sheets"], {"明细A": {"备注": "text_redact"}})

        infos = svc.inspect_workbook(self.demo, "示例数据.xlsx", self.cfg)
        info_a = next(i for i in infos if i["sheet"] == "明细A")
        cols_a = {c["name"]: c for c in info_a["columns"]}
        self.assertEqual(cols_a["手机号"]["kind"], "keep")  # global column override
        self.assertEqual(cols_a["备注"]["kind"], "text_redact")  # sheet override
        self.assertEqual(cols_a["数值A"]["kind"], "affine")  # dtype default
        self.assertEqual(cols_a["日期"]["kind"], "date_shift")
        info_b = next(i for i in infos if i["sheet"] == "明细B")
        cols_b = {c["name"]: c for c in info_b["columns"]}
        self.assertEqual(cols_b["手机号"]["kind"], "keep")
        self.assertEqual(cols_b["备注"]["kind"], "token")

        raw = svc.export_gui_policy_yaml(loaded)
        imported = svc.import_gui_policy_yaml(raw, self.cfg)
        self.assertEqual(imported["columns"], {"手机号": "keep"})
        self.assertEqual(imported["sheets"], {"明细A": {"备注": "text_redact"}})

        with self.assertRaises(svc.GuiError):
            svc.save_gui_policy({"columns": {"姓名": "encrypt"}}, self.cfg)
        with self.assertRaises(svc.GuiError):
            svc.import_gui_policy_yaml("columns: [broken", self.cfg)
        with self.assertRaises(svc.GuiError):
            svc.save_gui_policy({"dtype_defaults": {"datetime": "affine"}}, self.cfg)

    def test_gui_audit_events_record_metadata_without_raw_values(self) -> None:
        artifact = self._generate(["明细A"])
        restored = svc.restore_run(artifact.run_id, cfg=self.cfg)
        self.assertGreater(restored.replaced_tokens, 0)
        events = svc.load_audit_events(self.cfg)
        actions = [e.get("event") for e in events]
        self.assertIn("gui_mask", actions)
        self.assertIn("gui_restore", actions)
        mask_event = next(e for e in events if e.get("event") == "gui_mask")
        self.assertEqual(mask_event["run_id"], artifact.run_id)
        self.assertEqual(mask_event["rows"], 180)
        self.assertEqual(
            mask_event["output_sha256"], hashlib.sha256(artifact.content).hexdigest()
        )
        restore_event = next(e for e in events if e.get("event") == "gui_restore")
        self.assertEqual(restore_event["replaced_tokens"], restored.replaced_tokens)

        raw_log = svc.read_audit_log(self.cfg).decode("utf-8")
        original = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")
        for col in ("姓名", "手机号", "证件号"):
            self.assertNotIn(str(original[col].iloc[0]), raw_log)
        self.assertNotIn("王英", raw_log)
        svc.delete_run(artifact.run_id, cfg=self.cfg)
        events = svc.load_audit_events(self.cfg)
        self.assertIn("gui_run_delete", [e.get("event") for e in events])
        self.assertEqual(svc.load_audit_events(self.cfg, limit=1).__len__(), 1)

    # -- document (Word/PDF) masking runs -------------------------------------

    def test_document_run_generation_restore_and_audit(self) -> None:
        from docx import Document

        buffer = io.BytesIO()
        doc = Document()
        doc.add_paragraph("A公司与张三签订合作协议。")
        doc.save(buffer)
        data = buffer.getvalue()

        artifact = svc.generate_masked_document(
            data,
            "合同.docx",
            self.cfg,
            [{"value": "A公司", "kind": "token"}],
            svc.default_output_name("合同.docx"),
        )
        self.assertEqual(artifact.output_name, "合同_masked.docx")
        self.assertEqual(artifact.total_replacements, 1)
        self.assertEqual(artifact.token_count, 1)
        self.assertTrue(artifact.restore_available)

        runs = svc.list_runs()
        self.assertEqual([r.run_id for r in runs], [artifact.run_id])
        self.assertEqual(runs[0].masked_filename, "合同_masked.docx")
        self.assertEqual(runs[0].restorable_count, 1)

        restored = svc.restore_run(artifact.run_id, cfg=self.cfg)
        self.assertEqual(restored.replaced_tokens, 1)
        self.assertEqual(restored.unresolved_tokens, 0)
        self.assertEqual(restored.suggested_output_name, "合同_restored.docx")
        text = "\n".join(
            p.text for p in Document(io.BytesIO(restored.content)).paragraphs
        )
        self.assertIn("A公司与张三签订合作协议。", text)

        events = svc.load_audit_events(self.cfg)
        mask_events = [e for e in events if e.get("event") == "gui_mask"]
        self.assertTrue(any(e.get("file_type") == "word" for e in mask_events))
        restore_events = [e for e in events if e.get("event") == "gui_restore"]
        self.assertTrue(any(e.get("file_type") == "word" for e in restore_events))

        # mask 字段不可还原，不注册 Token。
        mask_artifact = svc.generate_masked_document(
            data,
            "合同.docx",
            self.cfg,
            [{"value": "A公司", "kind": "mask"}],
            "合同2_masked.docx",
        )
        self.assertEqual(mask_artifact.token_count, 0)
        self.assertEqual(mask_artifact.total_replacements, 1)

        # 参数校验：空字段 / 重复字段。
        with self.assertRaises(svc.GuiError):
            svc.generate_masked_document(
                data, "合同.docx", self.cfg, [], "合同3_masked.docx"
            )
        with self.assertRaises(svc.GuiError):
            svc.generate_masked_document(
                data,
                "合同.docx",
                self.cfg,
                [
                    {"value": "A公司", "kind": "token"},
                    {"value": "A公司", "kind": "mask"},
                ],
                "合同4_masked.docx",
            )
        with self.assertRaises(svc.GuiError):
            svc.generate_masked_document(
                data, "合同.docx", self.cfg, [{"value": "A公司"}], "合同.xlsx"
            )
        # 字段在文档中完全未命中（0 处）时拒绝生成，不留空记录。
        before_runs = len(svc.list_runs())
        with self.assertRaises(svc.GuiError) as ctx:
            svc.generate_masked_document(
                data,
                "合同.docx",
                self.cfg,
                [{"value": "不存在的字段"}],
                "合同5_masked.docx",
            )
        self.assertIn("未在文档中匹配到", str(ctx.exception))
        self.assertEqual(len(svc.list_runs()), before_runs)

    def test_text_pdf_document_run_skips_ocr(self) -> None:
        import pymupdf
        from unittest import mock

        from mgiaudit import doc_ocr

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 100), "ACorp 13800138000", fontname="helv", fontsize=14)
        data = doc.tobytes()
        doc.close()
        self.assertEqual(doc_ocr.pdf_pages_without_text(data), [])
        with (
            mock.patch.object(doc_ocr, "ocr_available", return_value=False),
            mock.patch.object(
                doc_ocr,
                "ocr_pdf_cached",
                side_effect=AssertionError("text PDF must not invoke OCR"),
            ),
        ):
            artifact = svc.generate_masked_document(
                data,
                "文本.pdf",
                self.cfg,
                [{"value": "ACorp", "kind": "token"}],
                "文本_masked.pdf",
            )
        self.assertEqual(artifact.total_replacements, 1)
        self.assertEqual(artifact.token_count, 1)
        check = pymupdf.open(stream=artifact.content, filetype="pdf")
        try:
            self.assertNotIn("ACorp", check[0].get_text())
        finally:
            check.close()

    def test_mixed_pdf_document_run_ocrs_only_missing_pages(self) -> None:
        import pymupdf
        from unittest import mock

        from mgiaudit import doc_ocr

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 100), "ACorp 13800138000", fontname="helv", fontsize=14)
        doc.new_page(width=595, height=842)  # image-only page (blank text layer)
        data = doc.tobytes()
        doc.close()
        self.assertEqual(doc_ocr.pdf_pages_without_text(data), [2])
        fake_ocr = {
            "engine": "mock",
            "pages": [
                {
                    "page": 2,
                    "width": 595.0,
                    "height": 842.0,
                    "lines": [
                        {
                            "text": "联系人：张三",
                            "score": 0.9,
                            "bbox": [50.0, 80.0, 200.0, 110.0],
                            "quad": [
                                [50.0, 80.0],
                                [200.0, 80.0],
                                [200.0, 110.0],
                                [50.0, 110.0],
                            ],
                        }
                    ],
                }
            ],
        }
        with (
            mock.patch.object(doc_ocr, "ocr_available", return_value=True),
            mock.patch.object(doc_ocr, "ocr_pdf_cached", return_value=fake_ocr) as ocr,
        ):
            artifact = svc.generate_masked_document(
                data,
                "混合.pdf",
                self.cfg,
                [
                    {"value": "ACorp", "kind": "token"},
                    {"value": "张三", "kind": "token"},
                ],
                "混合_masked.pdf",
            )
        ocr.assert_called_once_with(data)
        self.assertEqual(artifact.total_replacements, 2)
        self.assertEqual(artifact.token_count, 2)
        check = pymupdf.open(stream=artifact.content, filetype="pdf")
        try:
            page1 = check[0].get_text()
            page2 = check[1].get_text()
        finally:
            check.close()
        self.assertNotIn("ACorp", page1)
        self.assertIn("[T:", page1)
        self.assertNotIn("张三", page2)
        self.assertIn("[T:", page2)

    # -- misc -----------------------------------------------------------------

    def test_inspect_errors_are_friendly(self) -> None:
        with self.assertRaises(svc.GuiError) as ctx:
            svc.inspect_workbook(b"not a zip", "坏文件.xlsx", self.cfg)
        self.assertIn("无法读取", str(ctx.exception))
        with self.assertRaises(svc.GuiError):
            svc.inspect_workbook(self.demo, "旧格式.xlsm", self.cfg)
        with self.assertRaises(svc.GuiError):
            svc.inspect_workbook(b"", "空.xlsx", self.cfg)

    def test_load_config_resolves_rules_and_errors(self) -> None:
        cfg = svc.load_app_config(ROOT / "config.yaml")
        self.assertTrue(Path(cfg["rules"]["module"]).is_absolute())
        with self.assertRaises(svc.GuiError):
            svc.load_app_config(ROOT / "不存在的配置.yaml")


if __name__ == "__main__":
    unittest.main()
