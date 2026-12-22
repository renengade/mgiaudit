"""Browser-flow smoke tests for the Streamlit app using ``AppTest``."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path

import openpyxl
from streamlit.testing.v1 import AppTest

import datamask.gui_service as svc

ROOT = Path(__file__).resolve().parents[1]
APP = str(ROOT / "src" / "datamask" / "gui_app.py")


def _load_example(at: AppTest) -> AppTest:
    at.run()
    at.button(key="w_use_example").click().run(timeout=90)
    return at


def _exceptions(at: AppTest) -> list[str]:
    return [str(item.value) for item in at.exception]


class GuiAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="datamask-gui-app-test-")
        self._old_env = {
            key: os.environ.get(key)
            for key in (
                "DATAMASK_GUI_RUNS_DIR",
                "DATAMASK_GUI_KEY_PATH",
                "DATAMASK_GUI_AUDIT_LOG",
                "DATAMASK_GUI_POLICY_FILE",
            )
        }
        os.environ["DATAMASK_GUI_RUNS_DIR"] = str(Path(self._tmp.name) / "runs")
        os.environ["DATAMASK_GUI_KEY_PATH"] = str(
            Path(self._tmp.name) / "keys" / "master.key"
        )
        os.environ["DATAMASK_GUI_AUDIT_LOG"] = str(
            Path(self._tmp.name) / "audit.jsonl"
        )
        os.environ["DATAMASK_GUI_POLICY_FILE"] = str(
            Path(self._tmp.name) / "gui_policy.yaml"
        )

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _assert_clean(self, at: AppTest) -> None:
        self.assertEqual(_exceptions(at), [])

    def test_landing_and_change_file_confirmation(self) -> None:
        at = AppTest.from_file(APP, default_timeout=60).run()
        self._assert_clean(at)
        self.assertEqual(len(at.file_uploader), 1)
        self.assertTrue(at.button(key="w_use_example").value is False)

        _load_example(at)
        self._assert_clean(at)
        self.assertEqual(
            [c.label for c in at.checkbox],
            ["选择工作表 明细A", "选择工作表 明细B"],
        )
        self.assertEqual(at.session_state["selected"], ["明细A", "明细B"])

        at.button(key="w_change_file_1").click().run(timeout=30)
        self._assert_clean(at)
        self.assertTrue(at.session_state["confirm_change"])
        at.button(key="w_cancel_change_1").click().run(timeout=30)
        self.assertFalse(at.session_state["confirm_change"])
        self.assertIsNotNone(at.session_state["source"])

        at.button(key="w_change_file_1").click().run(timeout=30)
        at.button(key="w_confirm_change_1").click().run(timeout=30)
        self._assert_clean(at)
        self.assertIsNone(at.session_state["source"])
        self.assertEqual(at.session_state["step"], 1)
        self.assertEqual(len(at.file_uploader), 1)

    def test_real_file_upload_and_friendly_errors(self) -> None:
        demo = svc.build_example_workbook()
        at = AppTest.from_file(APP, default_timeout=60).run()
        at.file_uploader[0].upload(
            "员工名册.xlsx",
            demo,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ).run(timeout=90)
        self._assert_clean(at)
        self.assertEqual(at.session_state["source"]["name"], "员工名册.xlsx")
        self.assertEqual(
            [c.label for c in at.checkbox],
            ["选择工作表 明细A", "选择工作表 明细B"],
        )

        bad = AppTest.from_file(APP, default_timeout=60).run()
        bad.file_uploader[0].upload("坏文件.xlsx", b"not a workbook").run(timeout=30)
        self._assert_clean(bad)
        self.assertIsNone(bad.session_state["source"])
        self.assertTrue(any("无法读取" in str(m.value) for m in bad.markdown))
        # The uploader is reset after an error so another file can be chosen.
        self.assertEqual(len(bad.file_uploader), 1)
        # The uploader accepts every supported type; content/format checks are
        # enforced by the service layer (see service tests).
        self.assertEqual(
            list(bad.file_uploader[0].allowed_type), [".xlsx", ".xls", ".docx", ".pdf"]
        )

    def test_import_policy_yaml_from_sidebar_expander(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        raw = (
            "masking:\n"
            "  sheets:\n"
            "    明细A:\n"
            "      columns:\n"
            "        姓名: {kind: keep}\n"
            "        备注: {kind: token, type: company}\n"
        ).encode()
        uploader = next(
            u for u in at.file_uploader if u.key.startswith("w_policy_upload_")
        )
        uploader.upload("已有策略.yaml", raw, "application/x-yaml").run(timeout=30)
        self._assert_clean(at)
        button = next(b for b in at.button if b.key.startswith("w_apply_import_"))
        self.assertFalse(button.disabled)
        button.click().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.session_state["editor_rev"], 1)
        self.assertEqual(
            at.session_state["states"]["明细A"]["姓名"],
            {"kind": "keep", "type": "generic", "note": ""},
        )
        self.assertEqual(
            at.session_state["states"]["明细A"]["备注"],
            {"kind": "token", "type": "generic", "note": ""},
        )
        self.assertEqual(at.session_state["states"]["明细A"]["手机号"]["kind"], "token")
        self.assertTrue(any("已应用 2 列策略" in str(m.value) for m in at.success))
        # Programmatic import forces fresh widgets that show the imported values.
        self.assertEqual(at.selectbox(key="w_pol_1_1_0_0").value, "不脱敏（保留原值）")

    def test_sidebar_navigation_and_dark_theme_support(self) -> None:
        at = AppTest.from_file(APP, default_timeout=60).run()
        self._assert_clean(at)
        # Navigation lives in the left sidebar.
        self.assertEqual(len(at.sidebar.radio), 1)
        self.assertEqual(at.radio(key="w_app_mode").value, "脱敏")
        side_html = " ".join(str(m.value) for m in at.sidebar.markdown)
        self.assertIn("dm-side-brand", side_html)
        self.assertNotIn("dm-side-steps", side_html)
        self.assertNotIn("流程", side_html)
        self.assertEqual(
            list(at.radio(key="w_app_mode").options),
            ["脱敏", "还原", "审计", "策略"],
        )
        self.assertNotIn("dm-github", side_html)
        self.assertNotIn("dm-local-badge", side_html)
        self.assertNotIn("本地运行", side_html)
        rendered_all = " ".join(str(m.value) for m in at.markdown)
        self.assertIn('class="dm-github"', rendered_all)

        # Light and dark custom themes are configured and styled.
        theme_cfg = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
        self.assertIn("[theme.light]", theme_cfg)
        self.assertIn("[theme.dark]", theme_cfg)
        source = (ROOT / "src" / "datamask" / "gui_app.py").read_text(encoding="utf-8")
        self.assertIn("DARK_CSS", source)
        self.assertIn("--dm-bg: #0f1115", source)
        self.assertIn("a.dm-github", source)
        self.assertIn("--dm-icon: #111827", source)
        self.assertIn("DEFAULT_THEME_SCRIPT", source)
        self.assertIn("unsafe_allow_javascript=True", source)
        self.assertIn('data-collapsed="true"', source)
        self.assertIn("width 300ms ease", source)
        self.assertIn("right: 62px", source)
        self.assertIn("z-index: 1000040", source)
        self.assertIn('"跟随系统"', source)
        self.assertNotIn("dm-local-badge", source)
        self.assertNotIn("dm-side-foot", source)

    def test_policy_table_shows_real_sample_and_github_link(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        self._assert_clean(at)

        info = next(i for i in at.session_state["infos"] if i["sheet"] == "明细A")
        name_col = next(c for c in info["columns"] if c["name"] == "姓名")
        expected, _row = svc.column_sample(name_col)
        self.assertTrue(expected)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn(f'<div class="dm-sample">{expected}</div>', rendered)
        # The sample row number is no longer shown, only the source value.
        self.assertNotIn("第 1 行", rendered)
        self.assertNotIn("dm-sample-row", rendered)

        # 系统建议只看数据类型：日期→日期平移，文本→一致性 Token，数值→保留原值。
        self.assertEqual(at.selectbox(key="w_pol_1_0_0_5").value, "日期平移")
        self.assertEqual(at.selectbox(key="w_pol_1_0_0_0").value, "一致性 Token")
        self.assertEqual(at.selectbox(key="w_pol_1_0_0_6").value, "不脱敏（保留原值）")
        self.assertNotIn("Token 类型", [s.label for s in at.selectbox])

        # Left sidebar navigation and black GitHub icon replace the top menu.
        self.assertIn("dm-side-brand", rendered)
        self.assertNotIn("dm-side-steps", rendered)
        self.assertIn("stAppDeployButton", rendered)
        self.assertIn('<a class="dm-github" href="https://github.com/', rendered)
        self.assertIn('target="_blank"', rendered)
        self.assertIn("a.dm-github", rendered)
        self.assertIn("--dm-icon: #111827", rendered)

    def test_unchecking_sheets_updates_selection_and_blocks_empty(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.checkbox(key="w_sheet_1_1").uncheck().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.session_state["selected"], ["明细A"])
        self.assertGreaterEqual(at.session_state["selection_rev"], 1)

        at.checkbox(key="w_sheet_1_0").uncheck().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.session_state["selected"], [])
        self.assertTrue(at.button(key="w_step1_next").disabled)

        at.checkbox(key="w_sheet_1_0").check().run(timeout=30)
        self.assertEqual(at.session_state["selected"], ["明细A"])
        self.assertFalse(at.button(key="w_step1_next").disabled)

    def test_policy_editing_validation_and_bulk_apply(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        self._assert_clean(at)

        # Sheet tabs render sheet-specific column policies.
        tabs = at.get("segmented_control")
        self.assertEqual(len(tabs), 1)
        self.assertEqual(tabs[0].value, "明细A")
        tabs[0].set_value("明细B").run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.get("segmented_control")[0].value, "明细B")
        self.assertEqual(at.selectbox(key="w_pol_1_0_1_2").value, "一致性 Token")

        # Back on sheet A: a numeric-only strategy on the date column blocks next.
        at.get("segmented_control")[0].set_value("明细A").run(timeout=30)
        at.selectbox(key="w_pol_1_0_0_5").set_value("数值仿射 a·x+b").run(timeout=30)
        self._assert_clean(at)
        self.assertTrue(at.button(key="w_step2_next").disabled)
        self.assertTrue(any("不适用于日期列" in str(m.value) for m in at.markdown))

        # Reset restores suggestions and fresh widget keys.
        at.button(key="w_reset_sheet_1_明细A").click().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.session_state["editor_rev"], 1)
        self.assertFalse(at.button(key="w_step2_next").disabled)
        self.assertEqual(at.selectbox(key="w_pol_1_1_0_5").value, "日期平移")

        # Token subtype selection is gone; choosing Token always stores generic.
        at.selectbox(key="w_pol_1_1_0_5").set_value("一致性 Token").run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(
            at.session_state["states"]["明细A"]["日期"],
            {"kind": "token", "type": "generic", "note": ""},
        )
        at.selectbox(key="w_pol_1_1_0_5").set_value("日期平移").run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(
            at.session_state["states"]["明细A"]["日期"]["kind"], "date_shift"
        )

        # Bulk apply two columns to keep -> revision bump, fresh keys, warning.
        ms = at.multiselect(key="w_bulk_cols_1_1_0")
        ms.select("姓名").select("备注").run(timeout=30)
        at.selectbox(key="w_bulk_kind_1_1_0").set_value("不脱敏（保留原值）").run(
            timeout=30
        )
        at.button(key="w_bulk_apply_1_1_0").click().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(at.session_state["states"]["明细A"]["姓名"]["kind"], "keep")
        self.assertEqual(at.session_state["states"]["明细A"]["备注"]["kind"], "keep")
        self.assertEqual(at.session_state["editor_rev"], 2)
        self.assertEqual(at.session_state["states"]["明细A"]["姓名"]["kind"], "keep")
        self.assertEqual(at.selectbox(key="w_pol_1_2_0_0").value, "不脱敏（保留原值）")
        self.assertTrue(any("保留原值" in str(m.value) for m in at.markdown))

    def test_preview_download_filename_and_invalidation(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        # Deselect sheet B so generated workbooks stay small and focused.
        at.checkbox(key="w_sheet_1_1").uncheck().run(timeout=30)
        at.button(key="w_step1_next").click().run(timeout=60)
        at.selectbox(key="w_pol_1_0_0_0").set_value("不脱敏（保留原值）").run(
            timeout=30
        )
        self._assert_clean(at)

        at.button(key="w_step2_next").click().run(timeout=120)
        self._assert_clean(at)
        self.assertEqual(at.session_state["step"], 3)
        artifact = at.session_state["artifact"]
        self.assertIsNotNone(artifact)
        self.assertEqual(
            at.session_state["artifact_rev"], at.session_state["policy_revision"]
        )
        self.assertEqual(list(artifact.preview_samples), ["明细A"])
        self.assertIn("姓名", artifact.preview_samples["明细A"].columns)
        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        self.assertEqual(wb.sheetnames, ["明细A", "脱敏策略", "脱敏后结构"])
        wb.close()

        downloads = {d.key: d for d in at.get("download_button")}
        self.assertFalse(downloads["w_download_xlsx_1"].disabled)
        self.assertFalse(downloads["w_download_policy_1"].disabled)
        self.assertEqual(
            at.text_input(key="w_output_name_1").value, "示例数据_masked.xlsx"
        )

        # Original comparison toggle only adds a local preview table.
        frames_before = len(at.dataframe)
        at.toggle(key="w_preview_original_1").set_value(True).run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(len(at.dataframe), frames_before + 1)

        # Invalid output names disable the download button and show a reason.
        at.text_input(key="w_output_name_1").set_value("示例数据.xlsx").run(timeout=30)
        self._assert_clean(at)
        downloads = {d.key: d for d in at.get("download_button")}
        self.assertTrue(downloads["w_download_xlsx_1"].disabled)
        self.assertTrue(any("不能与原文件名相同" in str(m.value) for m in at.markdown))

        at.text_input(key="w_output_name_1").set_value("员工名册_masked.xlsx").run(
            timeout=30
        )
        downloads = {d.key: d for d in at.get("download_button")}
        self.assertFalse(downloads["w_download_xlsx_1"].disabled)

        # Going back and editing a policy invalidates the preview artifact.
        first_artifact = at.session_state["artifact"]
        first_token = str(first_artifact.preview_samples["明细A"]["证件号"].iloc[0])
        at.button(key="w_step3_back").click().run(timeout=30)
        self._assert_clean(at)
        rev = at.session_state["editor_rev"]
        self.assertEqual(at.session_state["editor_rev"], 0)
        at.selectbox(key=f"w_pol_1_{rev}_0_1").set_value("不脱敏（保留原值）").run(
            timeout=30
        )
        self._assert_clean(at)
        self.assertIsNone(at.session_state["artifact"])
        self.assertEqual(at.session_state["artifact_rev"], -1)

        at.button(key="w_step2_next").click().run(timeout=120)
        self._assert_clean(at)
        second_artifact = at.session_state["artifact"]
        self.assertIsNot(second_artifact, first_artifact)
        second_token = str(second_artifact.preview_samples["明细A"]["证件号"].iloc[0])
        self.assertNotEqual(first_token, second_token)
        self.assertEqual(
            at.session_state["artifact_rev"], at.session_state["policy_revision"]
        )

    def test_restore_processed_workbook_upload(self) -> None:
        import openpyxl

        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        at.button(key="w_step2_next").click().run(timeout=120)
        self._assert_clean(at)
        artifact = at.session_state["artifact"]
        self.assertIsNotNone(artifact)
        wb = openpyxl.load_workbook(io.BytesIO(artifact.content), read_only=True)
        rows = list(wb["明细A"].iter_rows(values_only=True))
        wb.close()
        name_idx = list(rows[0]).index("姓名")
        token = str(rows[1][name_idx])
        original = str(artifact.originals_samples["明细A"]["姓名"].iloc[0])

        summary = openpyxl.Workbook()
        sheet = summary.active
        sheet.title = "处理结果"
        sheet.append(["分组", "记录数"])
        sheet.append([token, 3])
        buf = io.BytesIO()
        summary.save(buf)
        processed = buf.getvalue()

        at.radio(key="w_app_mode").set_value("还原").run(timeout=30)
        self._assert_clean(at)
        uploader = next(u for u in at.file_uploader if u.key == "w_processed_upload")
        uploader.upload("业务汇总.xlsx", processed, "application/vnd.ms-excel").run(
            timeout=60
        )
        self._assert_clean(at)
        captions = " ".join(str(c.value) for c in at.caption)
        self.assertIn("全部命中所选脱敏记录", captions)
        run_selector = next(
            s for s in at.selectbox if s.key.startswith("w_processed_run_")
        )
        self.assertEqual(run_selector.value, artifact.run_id)
        at.button(key="w_processed_restore").click().run(timeout=60)
        self._assert_clean(at)
        result = at.session_state["processed_result"]
        self.assertIsNotNone(result)
        self.assertEqual(result.run_id, artifact.run_id)
        self.assertEqual(result.replaced_tokens, 1)
        self.assertEqual(result.unresolved_tokens, 0)
        downloads = {d.key: d for d in at.get("download_button")}
        self.assertFalse(downloads[f"w_processed_download_{result.result_id}"].disabled)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("处理后表还原结果", rendered)

    def test_restore_page_roundtrip_and_delete(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        at.button(key="w_step2_next").click().run(timeout=120)
        self._assert_clean(at)
        artifact = at.session_state["artifact"]
        self.assertIsNotNone(artifact)
        run_id = artifact.run_id
        self.assertTrue(run_id)
        self.assertEqual(len(svc.list_runs()), 1)

        # Step 3 now discloses that the run can be restored from this machine.
        self.assertTrue(
            any("已在本机保存加密 vault" in str(m.value) for m in at.markdown)
        )

        at.radio(key="w_app_mode").set_value("还原").run(timeout=30)
        self._assert_clean(at)
        self.assertTrue(at.button(key=f"w_run_restore_{run_id}").value is False)
        self.assertTrue(any("本机可还原记录" in str(m.value) for m in at.markdown))
        self.assertTrue(any("可还原 14 列" in str(m.value) for m in at.markdown))
        self.assertNotIn("不可逆", " ".join(str(m.value) for m in at.markdown))

        at.button(key=f"w_run_restore_{run_id}").click().run(timeout=60)
        self._assert_clean(at)
        result = at.session_state["restore_result"]
        self.assertIsNotNone(result)
        self.assertEqual(result.run_id, run_id)
        self.assertGreater(result.total_restored_cells, 0)

        downloads = {d.key: d for d in at.get("download_button")}
        self.assertFalse(downloads[f"w_restore_download_{run_id}"].disabled)
        self.assertNotIn("以下列无法还原", " ".join(str(m.value) for m in at.markdown))

        # Restored output name is validated like the masked output name.
        out_key = f"w_restored_output_{run_id}"
        self.assertEqual(at.text_input(key=out_key).value, "示例数据_restored.xlsx")
        at.text_input(key=out_key).set_value("示例数据.xlsx").run(timeout=30)
        self._assert_clean(at)
        downloads = {d.key: d for d in at.get("download_button")}
        self.assertTrue(downloads[f"w_restore_download_{run_id}"].disabled)
        self.assertTrue(any("不能与原文件名相同" in str(m.value) for m in at.markdown))
        at.text_input(key=out_key).set_value("员工名册_restored.xlsx").run(timeout=30)
        downloads = {d.key: d for d in at.get("download_button")}
        self.assertFalse(downloads[f"w_restore_download_{run_id}"].disabled)

        # Delete requires an inline confirmation and clears the restore result.
        at.button(key=f"w_run_delete_{run_id}").click().run(timeout=30)
        self.assertEqual(at.session_state["confirm_delete_run"], run_id)
        at.button(key=f"w_run_delete_no_{run_id}").click().run(timeout=30)
        self.assertIsNone(at.session_state["confirm_delete_run"])
        self.assertEqual(len(svc.list_runs()), 1)

        at.button(key=f"w_run_delete_{run_id}").click().run(timeout=30)
        at.button(key=f"w_run_delete_yes_{run_id}").click().run(timeout=30)
        self._assert_clean(at)
        self.assertEqual(svc.list_runs(), [])
        self.assertIsNone(at.session_state["restore_result"])
        self.assertTrue(any("还没有可还原的记录" in str(m.value) for m in at.markdown))

        # Switching back to masking keeps the already generated artifact.
        at.radio(key="w_app_mode").set_value("脱敏").run(timeout=30)
        self._assert_clean(at)
        self.assertIs(at.session_state["artifact"], artifact)

    def test_audit_module_lists_events_and_filters(self) -> None:
        at = _load_example(AppTest.from_file(APP, default_timeout=60))
        at.button(key="w_step1_next").click().run(timeout=60)
        at.button(key="w_step2_next").click().run(timeout=120)
        self._assert_clean(at)
        at.radio(key="w_app_mode").set_value("审计").run(timeout=30)
        self._assert_clean(at)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("操作审计日志", rendered)
        self.assertGreaterEqual(len(at.dataframe), 1)
        frame = at.dataframe[0].value
        self.assertIn("操作", list(frame.columns))
        self.assertIn("脱敏生成", list(frame["操作"]))
        self.assertNotIn("王英", frame.to_string())
        # Download control is present and events are persisted as JSONL.
        self.assertTrue(
            any(d.key == "w_audit_download" for d in at.get("download_button"))
        )
        events = svc.load_audit_events(svc.load_app_config())
        self.assertTrue(any(e.get("event") == "gui_mask" for e in events))

    def test_policy_module_edits_and_persists_defaults(self) -> None:
        at = AppTest.from_file(APP, default_timeout=60).run()
        self._assert_clean(at)
        at.radio(key="w_app_mode").set_value("策略").run(timeout=30)
        self._assert_clean(at)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("默认脱敏策略配置", rendered)

        # Change dtype default: text -> keep.
        at.selectbox(key="w_policy_dtype_text").set_value("不脱敏（保留原值）").run(
            timeout=30
        )
        at.button(key="w_policy_save_dtypes").click().run(timeout=30)
        self._assert_clean(at)
        policy = svc.load_gui_policy(svc.load_app_config())
        self.assertEqual(policy["dtype_defaults"]["text"], "keep")

        # Add a global column override for 手机号 -> date_shift? Use a valid choice.
        at.text_input(key="w_policy_new_col_name").set_value("手机号").run(timeout=30)
        at.selectbox(key="w_policy_new_col_kind").set_value("日期平移").run(timeout=30)
        at.button(key="w_policy_add_col").click().run(timeout=30)
        self._assert_clean(at)
        policy = svc.load_gui_policy(svc.load_app_config())
        self.assertEqual(policy["columns"].get("手机号"), "date_shift")
        self.assertIn("已保存", " ".join(str(s.value) for s in at.success))

        # Switch to masking and upload sample; configured column rule is applied.
        at.radio(key="w_app_mode").set_value("脱敏").run(timeout=30)
        at.button(key="w_use_example").click().run(timeout=90)
        self._assert_clean(at)
        info = next(i for i in at.session_state["infos"] if i["sheet"] == "明细A")
        phone = next(c for c in info["columns"] if c["name"] == "手机号")
        self.assertEqual(phone["kind"], "date_shift")
        # Text default override (keep) applies to non-overridden text columns.
        name_col = next(c for c in info["columns"] if c["name"] == "姓名")
        self.assertEqual(name_col["kind"], "keep")

    def test_policy_module_import_export_and_reset(self) -> None:
        at = AppTest.from_file(APP, default_timeout=60).run()
        at.radio(key="w_app_mode").set_value("策略").run(timeout=30)
        self._assert_clean(at)
        self.assertTrue(
            any(d.key == "w_policy_download" for d in at.get("download_button"))
        )
        raw = (
            "version: 1\n"
            "dtype_defaults: {datetime: date_shift, numeric: keep, text: token}\n"
            "columns: {地址: keep}\n"
            "sheets: {明细A: {备注: text_redact}}\n"
        ).encode()
        uploader = next(
            u for u in at.file_uploader if u.key == "w_policy_import_file"
        )
        uploader.upload("policy.yaml", raw, "application/x-yaml").run(timeout=30)
        at.button(key="w_policy_import_apply").click().run(timeout=30)
        self._assert_clean(at)
        policy = svc.load_gui_policy(svc.load_app_config())
        self.assertEqual(policy["columns"].get("地址"), "keep")
        self.assertEqual(policy["sheets"]["明细A"]["备注"], "text_redact")
        at.button(key="w_policy_reset").click().run(timeout=30)
        self._assert_clean(at)
        reset = svc.load_gui_policy(svc.load_app_config())
        self.assertEqual(reset["columns"], {})
        self.assertEqual(reset["sheets"], {})
        self.assertEqual(
            reset["dtype_defaults"],
            {"datetime": "date_shift", "numeric": "keep", "text": "token"},
        )

    def test_document_masking_flow_docx(self) -> None:
        from docx import Document

        buffer = io.BytesIO()
        doc = Document()
        doc.add_paragraph("A公司与张三签订合作协议。")
        doc.save(buffer)

        at = AppTest.from_file(APP, default_timeout=60).run()
        at.file_uploader[0].upload(
            "合同.docx",
            buffer.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ).run(timeout=90)
        self._assert_clean(at)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("文档脱敏", rendered)
        self.assertIsNone(at.session_state["source"])

        at.text_input(key="w_doc_new_value_0").set_value("A公司").run(timeout=30)
        at.button(key="w_doc_add_field").click().run(timeout=30)
        self._assert_clean(at)

        at.button(key="w_doc_generate").click().run(timeout=120)
        self._assert_clean(at)
        result = at.session_state["doc_result"]
        self.assertIsNotNone(result)
        self.assertEqual(result.total_replacements, 1)
        self.assertEqual(result.output_name, "合同_masked.docx")
        self.assertTrue(
            any(d.key == "w_doc_download" for d in at.get("download_button"))
        )

        run_id = result.run_id
        at.radio(key="w_app_mode").set_value("还原").run(timeout=30)
        self._assert_clean(at)
        at.button(key=f"w_run_restore_{run_id}").click().run(timeout=60)
        self._assert_clean(at)
        restored = at.session_state["restore_result"]
        self.assertIsNotNone(restored)
        self.assertEqual(restored.replaced_tokens, 1)
        self.assertEqual(restored.suggested_output_name, "合同_restored.docx")
        text = "\n".join(
            p.text for p in Document(io.BytesIO(restored.content)).paragraphs
        )
        self.assertIn("A公司与张三签订合作协议。", text)

    def test_document_generate_auto_adds_pending_field(self) -> None:
        from docx import Document

        buffer = io.BytesIO()
        doc = Document()
        doc.add_paragraph("A公司与张三签订合作协议。")
        doc.save(buffer)
        at = AppTest.from_file(APP, default_timeout=60).run()
        at.file_uploader[0].upload(
            "合同.docx",
            buffer.getvalue(),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ).run(timeout=90)
        self._assert_clean(at)
        # 只填输入框、不点“添加字段”，直接点生成也应自动加入并成功。
        at.text_input(key="w_doc_new_value_0").set_value("A公司").run(timeout=30)
        at.button(key="w_doc_generate").click().run(timeout=120)
        self._assert_clean(at)
        result = at.session_state["doc_result"]
        self.assertIsNotNone(result)
        self.assertEqual(result.total_replacements, 1)
        fields = at.session_state["doc_fields"]
        self.assertEqual([f["value"] for f in fields], ["A公司"])

    def test_pdf_without_text_layer_is_blocked_with_warning(self) -> None:
        import pymupdf

        doc = pymupdf.open()
        doc.new_page()
        data = doc.tobytes()
        doc.close()
        at = AppTest.from_file(APP, default_timeout=60).run()
        at.file_uploader[0].upload("扫描件.pdf", data, "application/pdf").run(
            timeout=90
        )
        self._assert_clean(at)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("没有可用的文本层", rendered)
        self.assertIn("OCR", rendered)
        self.assertTrue(at.button(key="w_doc_generate").disabled)

    @unittest.skipUnless(
        svc.doc_ocr.ocr_available(), "OCR worker (.ocr-venv) not installed"
    )
    def test_scanned_pdf_auto_ocr_and_generate(self) -> None:
        import pymupdf

        src = pymupdf.open()
        page = src.new_page(width=595, height=842)
        page.insert_text(
            (60, 100), "武汉华大智造科技有限公司", fontname="china-s", fontsize=18
        )
        page.insert_text((60, 140), "联系人：张三", fontname="china-s", fontsize=14)
        pix = page.get_pixmap(dpi=150)
        out = pymupdf.open()
        scan_page = out.new_page(width=595, height=842)
        scan_page.insert_image(scan_page.rect, stream=pix.tobytes("png"))
        data = out.tobytes()
        out.close()
        src.close()

        at = AppTest.from_file(APP, default_timeout=60).run()
        at.file_uploader[0].upload("扫描合同.pdf", data, "application/pdf").run(
            timeout=120
        )
        self._assert_clean(at)
        rendered = " ".join(str(m.value) for m in at.markdown)
        self.assertIn("已自动使用", rendered)
        self.assertIn("PP-OCRv6", rendered)
        self.assertIn("已自动 OCR", rendered)
        self.assertFalse(at.button(key="w_doc_generate").disabled)
        info = at.session_state["doc_source"]["info"]
        self.assertTrue(info.get("ocr_applied"))
        self.assertIn("武汉华大智造科技有限公司", info["text"])

        at.text_input(key="w_doc_new_value_0").set_value("武汉华大智造科技有限公司").run(
            timeout=30
        )
        at.button(key="w_doc_generate").click().run(timeout=120)
        self._assert_clean(at)
        result = at.session_state["doc_result"]
        self.assertIsNotNone(result)
        self.assertEqual(result.total_replacements, 1)
        self.assertEqual(result.token_count, 1)
        self.assertTrue(
            any(e.key == "w_doc_download" for e in at.get("download_button"))
        )


if __name__ == "__main__":
    unittest.main()
