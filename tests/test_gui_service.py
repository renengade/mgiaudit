"""Service-layer tests for the Streamlit masking workbench (no server needed)."""

from __future__ import annotations

import copy
import io
import os
import tempfile
import unittest
from pathlib import Path

import openpyxl
import pandas as pd
import yaml

import datamask.gui_service as svc
from datamask.mask_flow import TOKEN_TYPES

ROOT = Path(__file__).resolve().parents[1]


class GuiServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cfg = svc.load_app_config(ROOT / "config.yaml")
        cls.demo = svc.build_example_workbook()
        cls.infos = svc.inspect_workbook(cls.demo, "示例数据.xlsx", cls.cfg)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="datamask-gui-service-test-")
        self._old_env = {
            key: os.environ.get(key)
            for key in ("DATAMASK_GUI_RUNS_DIR", "DATAMASK_GUI_KEY_PATH")
        }
        os.environ["DATAMASK_GUI_RUNS_DIR"] = str(Path(self._tmp.name) / "runs")
        os.environ["DATAMASK_GUI_KEY_PATH"] = str(
            Path(self._tmp.name) / "keys" / "master.key"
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
        self.assertEqual(
            (
                self._find_col("明细A", "姓名")["kind"],
                self._find_col("明细A", "姓名")["type"],
            ),
            ("token", "person"),
        )
        # GUI default: data-type columns stay unmasked (keep), PII stays masked.
        self.assertEqual(self._find_col("明细A", "日期")["kind"], "keep")
        self.assertEqual(self._find_col("明细A", "数值A")["kind"], "keep")
        self.assertEqual(self._find_col("明细A", "类别")["kind"], "keep")
        self.assertEqual(self._find_col("明细B", "证件号")["kind"], "drop")
        self.assertEqual(self._find_col("明细A", "备注")["kind"], "text_redact")
        self.assertEqual(self.states["明细A"]["姓名"]["kind"], "token")
        self.assertEqual(self.states["明细A"]["日期"]["kind"], "keep")
        self.assertEqual(self.states["明细B"]["证件号"]["kind"], "drop")
        self.assertEqual(
            svc.gui_default_policy({"kind": "date_shift", "type": "generic"}),
            ("keep", "generic"),
        )
        self.assertEqual(
            svc.gui_default_policy({"kind": "token", "type": "category"}),
            ("keep", "generic"),
        )
        self.assertEqual(
            svc.gui_default_policy({"kind": "token", "type": "phone"}),
            ("token", "phone"),
        )
        self.assertEqual(svc.kind_label("token"), "一致性 Token")
        self.assertEqual(svc.token_type_label("phone"), "手机号")
        self.assertEqual(svc.token_type_from_label("手机号"), "phone")
        self.assertEqual(svc.policy_label("token", "person"), "Token · 姓名")
        self.assertEqual(svc.policy_label("drop"), "整列移除")
        self.assertEqual(svc.GUI_KIND_ORDER[-1], "keep")
        self.assertEqual(len(svc.GUI_KIND_CHOICES), len(svc.GUI_KIND_ORDER))
        self.assertEqual(set(svc.GUI_TOKEN_TYPES), set(TOKEN_TYPES))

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
        changed = {"kind": "token", "type": "generic", "note": ""}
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
            svc.default_output_name("员工名册.xlsx"), "员工名册_脱敏后.xlsx"
        )
        self.assertEqual(
            svc.validate_output_name("员工名册_脱敏后.xlsx", "员工名册.xlsx"),
            "员工名册_脱敏后.xlsx",
        )
        self.assertEqual(
            svc.default_policy_name("员工名册_脱敏后.xlsx"),
            "员工名册_脱敏后_策略.yaml",
        )
        for bad in ("a.xls", "a.xlsm", "a.csv", "a.xlsx.exe", ""):
            with self.assertRaises(svc.GuiError):
                svc.validate_source_filename(bad)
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
        self.assertEqual(counts["token"], 7)
        self.assertEqual(counts["drop"], 1)
        self.assertEqual(counts["text_redact"], 2)
        self.assertEqual(counts["keep"], 12)
        self.assertEqual(sum(counts.values()), 22)

    def test_validation_blocks_bad_kinds_types_and_dtypes(self) -> None:
        states = copy.deepcopy(self.states)
        states["明细A"]["姓名"]["kind"] = "encrypt"
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(any("不支持的脱敏策略" in p for p in ctx.exception.problems))

        states = copy.deepcopy(self.states)
        states["明细A"]["姓名"]["type"] = "unknown"
        with self.assertRaises(svc.PolicyValidationError):
            svc.validate_states(self.selected_infos, states)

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

    def test_validation_blocks_dropping_every_column(self) -> None:
        states = copy.deepcopy(self.states)
        for name in states["明细B"]:
            states["明细B"][name] = {"kind": "drop", "type": "generic", "note": ""}
        with self.assertRaises(svc.PolicyValidationError) as ctx:
            svc.validate_states(self.selected_infos, states)
        self.assertTrue(
            any("所有列都被设为整列移除" in p for p in ctx.exception.problems)
        )
        # Only the broken sheet is blocked; validating it alone still fails.
        only_b = [i for i in self.selected_infos if i["sheet"] == "明细B"]
        with self.assertRaises(svc.PolicyValidationError):
            svc.validate_states(only_b, states)

    def test_validation_requires_a_sheet(self) -> None:
        with self.assertRaises(svc.PolicyValidationError):
            svc.validate_states([], self.states)

    # -- generation -----------------------------------------------------------

    def test_generate_returns_consistent_workbook_and_preview(self) -> None:
        artifact = self._generate()
        self.assertEqual(artifact.output_name, "示例数据_脱敏后.xlsx")
        self.assertEqual(artifact.preview_row_counts, {"明细A": 180, "明细B": 150})
        self.assertEqual(artifact.sheet_rows, {"明细A": 180, "明细B": 150})
        self.assertIn(("明细B", "证件号"), artifact.dropped_columns)
        self.assertEqual(
            set(artifact.kept_columns),
            {
                ("明细A", "类别"),
                ("明细A", "日期"),
                ("明细A", "数值A"),
                ("明细A", "数值B"),
                ("明细A", "数量"),
                ("明细A", "比率"),
                ("明细B", "类别"),
                ("明细B", "日期"),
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

        # Dropped columns are absent from the preview but still visible in the
        # explicit original-comparison sample.
        sample_b = artifact.preview_samples["明细B"]
        self.assertNotIn("证件号", sample_b.columns)
        self.assertIn("证件号", artifact.originals_samples["明细B"].columns)
        stats_b = {row["name"]: row for row in artifact.column_stats["明细B"]}
        self.assertTrue(stats_b["证件号"]["removed"])
        self.assertIsNone(stats_b["证件号"]["masked_non_null"])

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
            bad["明细A"][name] = {"kind": "drop", "type": "generic", "note": ""}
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
        self.assertIn(("明细B", "证件号", "drop"), artifact.irreversible_columns)

        run_dir = Path(os.environ["DATAMASK_GUI_RUNS_DIR"]) / artifact.run_id
        self.assertTrue((run_dir / "masked.xlsx").is_file())
        self.assertTrue((run_dir / "vault.enc").is_file())
        self.assertTrue((run_dir / "meta.json").is_file())
        self.assertTrue(Path(os.environ["DATAMASK_GUI_KEY_PATH"]).is_file())
        self.assertEqual((run_dir / "masked.xlsx").read_bytes(), artifact.content)

        runs = svc.list_runs()
        self.assertEqual([r.run_id for r in runs], [artifact.run_id])
        record = runs[0]
        self.assertEqual(record.source_filename, "示例数据.xlsx")
        self.assertEqual(record.masked_filename, "示例数据_脱敏后.xlsx")
        self.assertEqual(record.sheets, ["明细A", "明细B"])
        self.assertEqual(record.rows, 330)
        self.assertEqual(record.columns, 22)
        self.assertEqual(record.restorable_count, 9)
        self.assertEqual(record.irreversible, [("明细B", "证件号", "drop")])

        result = svc.restore_run(artifact.run_id)
        self.assertEqual(result.run_id, artifact.run_id)
        self.assertEqual(result.suggested_output_name, "示例数据_还原后.xlsx")
        self.assertEqual(result.unresolved_tokens, 0)
        self.assertFalse(result.failed_cells)
        self.assertIn(("明细B", "证件号", "drop"), result.irreversible)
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
        for col in ("姓名", "手机号", "地址", "类别", "备注"):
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
        self.assertNotIn("证件号", restored_b.columns)
        self.assertNotIn("证件号", list(restored_b.columns))

    def test_bucket_columns_are_reported_as_irreversible(self) -> None:
        self.states["明细A"]["数量"] = {
            "kind": "bucket",
            "type": "generic",
            "note": "",
        }
        artifact = self._generate(["明细A"])
        self.assertIn(("明细A", "数量", "bucket"), artifact.irreversible_columns)
        result = svc.restore_run(artifact.run_id)
        self.assertIn(("明细A", "数量", "bucket"), result.irreversible)
        restored_cols = {(c["sheet"], c["column"]) for c in result.restored_columns}
        self.assertNotIn(("明细A", "数量"), restored_cols)
        self.assertIn(("明细A", "姓名"), restored_cols)
        # The bucket column keeps the masked bucket labels, not original counts.
        original = pd.read_excel(io.BytesIO(self.demo), sheet_name="明细A")
        restored = pd.read_excel(io.BytesIO(result.content), sheet_name="明细A")
        self.assertNotEqual(
            list(original["数量"].astype(str)), list(restored["数量"].astype(str))
        )

    def test_restore_rejects_bad_names_wrong_key_and_missing_run(self) -> None:
        artifact = self._generate(["明细A"])
        with self.assertRaises(svc.GuiError):
            svc.restore_run(artifact.run_id, "示例数据.xlsx")
        with self.assertRaises(svc.GuiError):
            svc.restore_run(artifact.run_id, "子目录/还原.xlsx")
        with self.assertRaises(svc.GuiError):
            svc.restore_run("../escape")

        key_path = Path(os.environ["DATAMASK_GUI_KEY_PATH"])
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
        run_dir = Path(os.environ["DATAMASK_GUI_RUNS_DIR"]) / artifact.run_id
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
        old_keep = os.environ.get("DATAMASK_GUI_KEEP_RUNS")
        os.environ["DATAMASK_GUI_KEEP_RUNS"] = "1"
        try:
            first = self._generate(["明细A"])
            second = self._generate(["明细A"])
            self.assertNotEqual(first.run_id, second.run_id)
            runs = svc.list_runs()
            self.assertEqual([r.run_id for r in runs], [second.run_id])
            first_dir = Path(os.environ["DATAMASK_GUI_RUNS_DIR"]) / first.run_id
            self.assertFalse(first_dir.exists())
            self.assertTrue(svc.restore_run(second.run_id).content)
        finally:
            if old_keep is None:
                os.environ.pop("DATAMASK_GUI_KEEP_RUNS", None)
            else:
                os.environ["DATAMASK_GUI_KEEP_RUNS"] = old_keep

    # -- policy YAML import / export ------------------------------------------

    def test_export_then_import_round_trip(self) -> None:
        self.states["明细A"]["姓名"] = {"kind": "keep", "type": "generic", "note": ""}
        self.states["明细A"]["日期"] = {"kind": "token", "type": "category", "note": ""}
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
        self.assertEqual(result.states["明细A"]["日期"]["type"], "category")
        svc.validate_states(self.selected_infos, result.states)

    def test_import_matches_existing_columns_and_reports_skips(self) -> None:
        overlay = {
            "masking": {
                "sheets": {
                    "明细A": {
                        "columns": {
                            "姓名": {"kind": "keep"},
                            "手机号": "drop",
                            "不存在的列": {"kind": "drop"},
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
        self.assertEqual(result.states["明细A"]["手机号"]["kind"], "drop")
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
            {
                "masking": {
                    "sheets": {
                        "明细A": {
                            "columns": {"姓名": {"kind": "token", "type": "nope"}}
                        }
                    }
                }
            },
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

    # -- misc -----------------------------------------------------------------

    def test_inspect_errors_are_friendly(self) -> None:
        with self.assertRaises(svc.GuiError) as ctx:
            svc.inspect_workbook(b"not a zip", "坏文件.xlsx", self.cfg)
        self.assertIn("无法读取", str(ctx.exception))
        with self.assertRaises(svc.GuiError):
            svc.inspect_workbook(self.demo, "旧格式.xls", self.cfg)
        with self.assertRaises(svc.GuiError):
            svc.inspect_workbook(b"", "空.xlsx", self.cfg)

    def test_load_config_resolves_rules_and_errors(self) -> None:
        cfg = svc.load_app_config(ROOT / "config.yaml")
        self.assertTrue(Path(cfg["rules"]["module"]).is_absolute())
        with self.assertRaises(svc.GuiError):
            svc.load_app_config(ROOT / "不存在的配置.yaml")


if __name__ == "__main__":
    unittest.main()
