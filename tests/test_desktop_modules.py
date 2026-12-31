"""Tests for desktop modules: restore, documents, policy, audit, agent, settings."""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import docx
import openpyxl
import pandas as pd
import pytest

from mgiaudit.desktop import app as desktop_app
from mgiaudit.desktop import settings as desktop_settings


def _xlsx_bytes() -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(
            {
                "姓名": ["张三", "李四", "王五"],
                "部门": ["销售部", "技术部", "销售部"],
                "金额": [100.0, 250.5, 300.0],
                "日期": pd.to_datetime(["2025-01-03", "2025-01-08", "2025-01-12"]),
            }
        ).to_excel(writer, sheet_name="明细", index=False)
    return buffer.getvalue()


def _docx_bytes() -> bytes:
    doc = docx.Document()
    doc.add_paragraph("甲方：A公司")
    doc.add_paragraph("联系人手机：13800138000")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _request(base, path, *, method="GET", data=None, headers=None):
    request = urllib.request.Request(
        base + path, data=data, method=method, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


@pytest.fixture()
def desktop_server(tmp_path, monkeypatch):
    home = tmp_path / "desktop_home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    (home / "settings.json").write_text(
        json.dumps(
            {
                "workspace_dir": str(workspace),
                "close_behavior": "background",
                "llm": {"mock": True, "mode": "code"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    server, state = desktop_app.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, state, workspace, home
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _inspect_and_mask(base, *, amount_kind="scale"):
    status, _h, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("数据.xlsx"),
        },
    )
    inspected = json.loads(raw.decode())
    assert status == 200
    states = inspected["states"]
    states["明细"]["金额"]["kind"] = amount_kind
    status, _h, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=json.dumps(
            {
                "file_id": inspected["file_id"],
                "selected_sheets": ["明细"],
                "states": states,
                "output_name": "数据_masked.xlsx",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    masked = json.loads(raw.decode())
    assert status == 200, masked
    return inspected, masked


def test_restore_run_and_processed_workbook(desktop_server):
    base, _state, workspace, _home = desktop_server
    _inspected, masked = _inspect_and_mask(base)
    run_id = masked["run_id"]

    status, _h, raw = _request(
        base,
        "/api/restore/run",
        method="POST",
        data=json.dumps(
            {"run_id": run_id, "output_name": "数据_restored.xlsx"}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    restored = json.loads(raw.decode())
    assert status == 200, restored
    assert restored["output_name"] == "数据_restored.xlsx"
    assert restored["saved_path"] == "数据_restored.xlsx"
    assert restored["replaced_tokens"] > 0 and restored["restored_numbers"] > 0
    assert restored["restored_dates"] > 0
    assert (workspace / restored["saved_path"]).is_file()
    status, _h, restored_bytes = _request(base, restored["download_url"])
    assert status == 200
    wb = openpyxl.load_workbook(io.BytesIO(restored_bytes), read_only=True)
    rows = list(wb["明细"].iter_rows(values_only=True))
    wb.close()
    assert (
        rows[1][0] == "张三"
        and rows[1][2] == 100.0
        and str(rows[1][3]).startswith("2025-01-03")
    )

    # Build a "processed/filtered" workbook from the masked copy (first two rows).
    status, _h, masked_bytes = _request(base, masked["download_url"])
    masked_df = pd.read_excel(io.BytesIO(masked_bytes), sheet_name="明细")
    processed = masked_df.head(2).copy()
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        processed.to_excel(writer, sheet_name="筛选结果", index=False)
    processed_bytes = buf.getvalue()

    status, _h, raw = _request(
        base,
        "/api/restore/processed/inspect",
        method="POST",
        data=processed_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": "processed.xlsx",
        },
    )
    inspection = json.loads(raw.decode())
    assert status == 200, inspection
    assert inspection["tokens_found"] > 0
    assert inspection["runs"][0]["id"] == run_id
    assert inspection["runs"][0]["token_hits"] > 0

    status, _h, raw = _request(
        base,
        "/api/restore/processed/apply",
        method="POST",
        data=json.dumps(
            {
                "file_id": inspection["file_id"],
                "run_id": run_id,
                "output_name": "筛选结果_restored.xlsx",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    applied = json.loads(raw.decode())
    assert status == 200, applied
    assert applied["replaced_tokens"] > 0 and applied["restored_numbers"] > 0
    openpyxl_wb = openpyxl.load_workbook(
        workspace / applied["saved_path"], read_only=True
    )
    processed_rows = list(openpyxl_wb["筛选结果"].iter_rows(values_only=True))
    openpyxl_wb.close()
    assert processed_rows[1][0] == "张三" and processed_rows[2][0] == "李四"
    assert abs(float(processed_rows[1][2]) - 100.0) < 0.01


def _seal_pdf_bytes() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=420, height=300)
    page.insert_text((20, 30), "供方（盖章）：", fontname="china-s", fontsize=12)
    page.draw_oval(pymupdf.Rect(120, 60, 260, 200), color=(0.85, 0.1, 0.2), width=4)
    page.insert_text(
        (148, 120),
        "合同专用章",
        fontname="china-s",
        fontsize=16,
        color=(0.85, 0.1, 0.2),
    )
    data = doc.tobytes()
    doc.close()
    return data


def test_doc_inspect_mask_and_restore(desktop_server):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/doc/inspect",
        method="POST",
        data=_docx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("合同.docx"),
        },
    )
    info = json.loads(raw.decode())
    assert status == 200, info
    assert info["file_kind"] == "word"
    assert info["output_name"] == "合同_masked.docx"
    assert "upload_path" not in info
    assert not (workspace / "uploads").exists()

    status, _h, raw = _request(
        base,
        "/api/doc/mask",
        method="POST",
        data=json.dumps(
            {
                "file_id": info["file_id"],
                "fields": [
                    {"value": "A公司", "kind": "token"},
                    {"value": "13800138000", "kind": "token"},
                ],
                "output_name": "合同_masked.docx",
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    masked = json.loads(raw.decode())
    assert status == 200, masked
    assert masked["total_replacements"] >= 2
    assert masked["token_count"] >= 2
    assert masked["saved_path"] == "合同_masked.docx"
    assert (workspace / masked["saved_path"]).is_file()
    assert not (workspace / "downloads").exists()
    import zipfile

    with zipfile.ZipFile(
        io.BytesIO((workspace / masked["saved_path"]).read_bytes())
    ) as zf:
        masked_xml = zf.read("word/document.xml").decode("utf-8")
    assert "A公司" not in masked_xml and "13800138000" not in masked_xml
    assert "⟦T:" in masked_xml

    status, _h, raw = _request(
        base,
        "/api/restore/run",
        method="POST",
        data=json.dumps(
            {"run_id": masked["run_id"], "output_name": "合同_restored.docx"}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    restored = json.loads(raw.decode())
    assert status == 200, restored
    assert restored["replaced_tokens"] >= 2
    assert (workspace / restored["saved_path"]).is_file()
    with zipfile.ZipFile(workspace / restored["saved_path"]) as zf:
        restored_xml = zf.read("word/document.xml").decode("utf-8")
    assert "A公司" in restored_xml and "13800138000" in restored_xml

    # Manual masked-copy resolver + restore-modified-document endpoint used by
    # the WPS add-in (user selects C and masked copy B).
    masked_bytes = (workspace / masked["saved_path"]).read_bytes()
    status, _h, raw = _request(
        base,
        "/api/doc/resolve-masked",
        method="POST",
        data=masked_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("合同_masked.docx"),
        },
    )
    resolved = json.loads(raw.decode())
    assert status == 200, resolved
    assert resolved["run_id"] == masked["run_id"]
    assert resolved["file_type"] == "word"
    assert resolved["token_hits"] >= 2

    status, _h, raw = _request(
        base,
        "/api/doc/restore/apply?run_id=" + masked["run_id"],
        method="POST",
        data=masked_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("合同_修改后.docx"),
        },
    )
    modified = json.loads(raw.decode())
    assert status == 200, modified
    assert modified["replaced_tokens"] >= 2
    assert modified["unresolved_tokens"] == 0
    assert modified["output_name"] == "合同_修改后_restored.docx"
    assert (workspace / modified["saved_path"]).is_file()

    status, _h, raw = _request(
        base,
        "/api/doc/restore/apply?run_id="
        + masked["run_id"]
        + "&output_name="
        + urllib.parse.quote("合同_自定义还原.docx"),
        method="POST",
        data=masked_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("合同_修改后.docx"),
        },
    )
    custom = json.loads(raw.decode())
    assert status == 200, custom
    assert custom["output_name"] == "合同_自定义还原.docx"
    assert (workspace / custom["saved_path"]).is_file()


def test_pdf_seal_inspect_and_mask_only(desktop_server):
    import pymupdf

    base, _state, workspace, _home = desktop_server
    data = _seal_pdf_bytes()
    status, _h, raw = _request(
        base,
        "/api/doc/inspect",
        method="POST",
        data=data,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("盖章合同.pdf"),
        },
    )
    info = json.loads(raw.decode())
    assert status == 200, info
    assert info["file_kind"] == "pdf"
    assert info["info"]["seal_count"] >= 1
    assert 1 in info["info"]["seal_pages"]

    status, _h, raw = _request(
        base,
        "/api/doc/mask",
        method="POST",
        data=json.dumps(
            {
                "file_id": info["file_id"],
                "fields": [],
                "redact_seals": True,
                "output_name": "盖章合同_masked.pdf",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    masked = json.loads(raw.decode())
    assert status == 200, masked
    assert masked["total_replacements"] == 0
    assert masked["seals_removed"] >= 1
    assert masked["saved_path"] == "盖章合同_masked.pdf"
    out_path = workspace / masked["saved_path"]
    assert out_path.is_file()
    out = pymupdf.open(out_path)
    try:
        red = _red_mask_count(out[0])
        assert red == 0
        assert "合同专用章" not in out[0].get_text("text")
    finally:
        out.close()


def _red_mask_count(page) -> int:
    from mgiaudit.doc_mask import _render_red_mask

    red = _render_red_mask(page, 100)
    return int(red.sum()) if red is not None else 0


def test_policy_audit_and_workspace_settings(desktop_server):
    base, _state, workspace, home = desktop_server
    status, _h, raw = _request(base, "/api/policy")
    policy_data = json.loads(raw.decode())
    assert status == 200
    policy = policy_data["policy"]
    assert policy["dtype_defaults"]["numeric"] == "keep"
    policy["dtype_defaults"]["numeric"] = "affine"
    status, _h, raw = _request(
        base,
        "/api/policy",
        method="PUT",
        data=json.dumps({"policy": policy}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    assert json.loads(raw.decode())["policy"]["dtype_defaults"]["numeric"] == "affine"
    assert _state.layout["policy_file"].is_file()
    assert not (workspace / "gui_policy.yaml").exists()
    # New inspect picks up the updated default numeric policy.
    status, _h, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=_xlsx_bytes(),
        headers={"Content-Type": "application/octet-stream", "X-Filename": "p.xlsx"},
    )
    inspected = json.loads(raw.decode())
    states = inspected["states"]
    assert states["明细"]["金额"]["kind"] == "affine"
    # Reset back to defaults and import YAML.
    status, _h, raw = _request(
        base,
        "/api/policy/reset",
        method="POST",
        data=b"{}",
        headers={"Content-Type": "application/json"},
    )
    assert (
        status == 200
        and json.loads(raw.decode())["policy"]["dtype_defaults"]["numeric"] == "keep"
    )
    yaml_text = "version: 1\ndtype_defaults:\n  numeric: scale\n  text: token\n  datetime: date_shift\ncolumns: {}\nsheets: {}\n"
    status, _h, raw = _request(
        base,
        "/api/policy/import",
        method="POST",
        data=yaml_text.encode(),
        headers={"Content-Type": "application/x-yaml"},
    )
    assert (
        status == 200
        and json.loads(raw.decode())["policy"]["dtype_defaults"]["numeric"] == "scale"
    )
    status, _h, exported = _request(base, "/api/policy/export")
    assert status == 200 and b"numeric: scale" in exported

    # Audit after a mask run.
    _inspected, _masked = _inspect_and_mask(base)
    status, _h, raw = _request(base, "/api/audit?limit=50")
    audit = json.loads(raw.decode())
    assert status == 200 and any(e.get("event") == "gui_mask" for e in audit["events"])
    assert "runs" not in audit
    assert all(
        e.get("event") in {"gui_mask", "gui_restore", "gui_restore_processed"}
        for e in audit["events"]
    )
    # Non mask/restore events stay in the raw log but are not shown in the settings page.
    desktop_app.svc.record_gui_audit(_state.config, "gui_run_delete", run_id="hidden")
    status, _h, raw = _request(base, "/api/audit?limit=50")
    filtered = json.loads(raw.decode())["events"]
    assert all(e.get("event") != "gui_run_delete" for e in filtered)
    status, _h, audit_bytes = _request(base, "/api/audit/download")
    assert status == 200 and b"gui_mask" in audit_bytes

    # Settings: change workspace + close behavior + API config.
    workspace2 = workspace.parent / "workspace2"
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps(
            {
                "workspace_dir": str(workspace2),
                "close_behavior": "quit",
                "ui": {"font_size": 15.5, "font_family": "mono"},
                "preferences": {
                    "language": "en",
                    "theme": "opencode",
                    "zoom": 1.15,
                    "send_shortcut": "ctrl_enter",
                    "composer_max_lines": 12,
                    "history_enabled": False,
                    "queue_enabled": False,
                    "restore_failed_draft": False,
                    "preview_rows": 9,
                },
                "llm": {
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-test-secret",
                    "mode": "direct",
                    "mock": False,
                    "reasoning_effort": "medium",
                },
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    updated = json.loads(raw.decode())["settings"]
    assert status == 200, updated
    assert updated["workspace_dir"] == str(workspace2)
    assert updated["close_behavior"] == "quit"
    assert updated["ui"] == {"font_size": 15.5, "font_family": "mono"}
    assert updated["preferences"] == {
        "language": "en",
        "theme": "opencode",
        "zoom": 1.15,
        "send_shortcut": "ctrl_enter",
        "composer_max_lines": 12,
        "history_enabled": False,
        "queue_enabled": False,
        "restore_failed_draft": False,
        "preview_rows": 9,
        "show_tools": True,
        "show_thinking": True,
        "tools_enabled": True,
        "thinking_enabled": True,
    }
    assert updated["llm"]["has_api_key"] is True
    assert "api_key" not in updated["llm"]
    assert updated["llm"]["model"] == "deepseek-chat"
    assert updated["llm"]["reasoning_effort"] == "high"
    saved = json.loads((home / "settings.json").read_text(encoding="utf-8"))
    assert saved["llm"]["api_key"] == "sk-test-secret"
    assert saved["llm"]["reasoning_effort"] == "high"
    assert saved["close_behavior"] == "quit"
    assert saved["ui"] == {"font_size": 15.5, "font_family": "mono"}
    assert saved["preferences"]["theme"] == "opencode"
    assert saved["preferences"]["zoom"] == 1.15
    assert not (workspace2 / "runs").exists()
    assert not (workspace2 / "downloads").exists()
    assert _state.layout["runs"].is_dir()
    # New runs go to the new workspace; old workspace runs are no longer listed.
    status, _h, raw = _request(base, "/api/runs")
    assert json.loads(raw.decode())["runs"] == []
    status, _h, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=_xlsx_bytes(),
        headers={"Content-Type": "application/octet-stream", "X-Filename": "n.xlsx"},
    )
    inspected = json.loads(raw.decode())
    status, _h, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=json.dumps(
            {
                "file_id": inspected["file_id"],
                "selected_sheets": ["明细"],
                "states": inspected["states"],
                "output_name": "n_masked.xlsx",
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    masked = json.loads(raw.decode())
    assert (
        status == 200
        and (_state.layout["runs"] / masked["run_id"] / "vault.enc").is_file()
    )
    assert (workspace2 / masked["saved_path"]).is_file()
    assert not (_state.layout["runs"] / masked["run_id"] / "masked.xlsx").exists()
    status, _h, raw = _request(base, "/api/runs")
    assert len(json.loads(raw.decode())["runs"]) == 1

    # Invalid workspace path is rejected.
    bad_file = workspace / "not-a-dir.txt"
    bad_file.write_text("x", encoding="utf-8")
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps({"workspace_dir": str(bad_file)}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 400 and "不是目录" in json.loads(raw.decode())["error"]


def test_workspace_upload_files_preview_and_safety(desktop_server):
    base, _state, workspace, _home = desktop_server
    upload_bytes = _xlsx_bytes()
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=upload_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("上传样本.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    assert status == 200 and uploaded["path"] == "上传样本.xlsx"
    assert (workspace / uploaded["path"]).is_file()
    assert not (workspace / "uploads").exists()

    status, _h, raw = _request(
        base, "/api/workspace/files?" + urllib.parse.urlencode({"q": "样本"})
    )
    listing = json.loads(raw.decode())
    assert status == 200
    assert any(item["path"] == uploaded["path"] for item in listing["files"])
    status, _h, raw = _request(base, "/api/workspace/files?q=nomatch")
    assert json.loads(raw.decode())["files"] == []

    status, _h, raw = _request(
        base,
        "/api/workspace/file/preview?"
        + urllib.parse.urlencode({"path": uploaded["path"]}),
    )
    preview = json.loads(raw.decode())
    assert (
        status == 200
        and preview["kind"] == "xlsx"
        and preview["sheets"][0]["rows"][0][0] == "张三"
    )
    status, headers, body = _request(base, uploaded["download_url"])
    assert status == 200 and body == upload_bytes
    assert "attachment" in headers["Content-Disposition"]

    for bad in ("../settings.json", "/etc/passwd", "uploads/../../settings.json"):
        status, _h, raw = _request(
            base, "/api/workspace/file?" + urllib.parse.urlencode({"path": bad})
        )
        assert status == 404


def test_agent_masks_first_then_analyzes_with_mock(desktop_server):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("业务数据.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "按部门汇总金额",
                "mock": True,
                "mode": "code",
                "mask_first": True,
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    result = json.loads(raw.decode())
    assert status == 200, result
    assert result["masked"]["run_id"]
    assert result["masked"]["saved_path"] == "业务数据_masked.xlsx"
    assert (workspace / result["masked"]["saved_path"]).is_file()
    assert not (workspace / "downloads").exists()
    analysis = result["analysis"]
    assert analysis["mode"] == "code" and analysis["provider"] == "mock"
    assert analysis["narratives"]
    assert analysis["result_preview"]["columns"]
    assert not analysis.get("report_path")
    assert not analysis.get("report_name")
    assert not list(workspace.rglob("*分析报告*"))
    assert not any(
        "⟦T:" in str(cell) for row in analysis["result_preview"]["rows"] for cell in row
    )

    status, _h, raw = _request(base, "/api/workspace/files")
    files = json.loads(raw.decode())["files"]
    assert any(item["kind"] == "masked" for item in files)
    assert not any(item["kind"] == "report" for item in files)

    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"paths": [], "question": "请介绍一下 mgiaudit", "mock": True}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    qa = json.loads(raw.decode())
    assert qa["kind"] == "qa" and qa["masked"] is None
    assert qa["qa"]["provider"] == "mock"
    assert qa["qa"]["answer"]
    assert qa["analysis"]["report_path"] == ""
    assert qa["session"]["messages"][-1]["kind"] == "qa"
    assert qa["session"]["messages"][-1]["analysis"] is None


def test_agent_direct_analysis_skips_premask_by_default(desktop_server):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("已脱敏数据_masked.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "按部门汇总金额",
                "mock": True,
                "mode": "code",
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    result = json.loads(raw.decode())
    assert status == 200, result
    # Default mode analyses the current (possibly already masked) file directly
    # without generating another masked workbook copy.
    assert result["masked"] is None
    analysis = result["analysis"]
    assert not analysis.get("report_path")
    assert not analysis.get("report_name")
    assert not list(workspace.rglob("*分析报告*"))
    assert analysis["narratives"]
    assert analysis["result_preview"]["columns"]
    status, _h, raw = _request(base, "/api/workspace/files")
    files = json.loads(raw.decode())["files"]
    # The pre-masked attachment itself is named *_masked; no new masked copy is generated.
    assert sorted(
        item["path"] for item in files if item["kind"] in {"masked", "report"}
    ) == ["已脱敏数据_masked.xlsx"]


def test_legacy_workspace_layout_migrates_and_dedupes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "原始.xlsx").write_bytes(b"same-bytes")
    (workspace / "uploads").mkdir()
    (workspace / "uploads" / "原始.xlsx").write_bytes(b"same-bytes")
    (workspace / "uploads" / "外部导入.txt").write_text("imported", encoding="utf-8")
    (workspace / "downloads").mkdir()
    (workspace / "downloads" / "输出_masked.txt").write_text("result", encoding="utf-8")
    (workspace / "downloads" / "输出_masked.xlsx").write_bytes(b"same-output-bytes")
    (workspace / "reports").mkdir()
    (workspace / "analysis").mkdir()
    (workspace / "keys").mkdir()
    (workspace / "keys" / "master.key").write_bytes(b"k" * 32)
    run_id = "20261225_144849_444772_8ea1"
    run_dir = workspace / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "masked.xlsx").write_bytes(b"same-output-bytes")
    (run_dir / "vault.enc").write_bytes(b"vault")
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "masked_file": "masked.xlsx",
                "masked_filename": "输出_masked.xlsx",
                "source_filename": "原始.xlsx",
                "created_at": "2026-12-25T14:48:49",
                "restorable": ["a"],
                "sheets": [],
                "rows": 1,
                "columns": 1,
            }
        ),
        encoding="utf-8",
    )
    (workspace / "sessions").mkdir()
    (workspace / "sessions" / "ses_test.json").write_text("{}", encoding="utf-8")
    (workspace / "audit.jsonl").write_text('{"event":"gui_mask"}\n', encoding="utf-8")

    env_keys = (
        "MGIAUDIT_GUI_RUNS_DIR",
        "MGIAUDIT_GUI_KEY_PATH",
        "MGIAUDIT_GUI_POLICY_FILE",
        "MGIAUDIT_GUI_AUDIT_LOG",
        "MGIAUDIT_GUI_WORKSPACE",
    )
    old_env = {key: __import__("os").environ.get(key) for key in env_keys}
    try:
        layout = desktop_settings.apply_workspace({"workspace_dir": str(workspace)})
        assert layout["root"] == workspace.resolve()
        for legacy in (
            "uploads",
            "downloads",
            "reports",
            "analysis",
            "keys",
            "runs",
            "sessions",
        ):
            assert not (workspace / legacy).exists()
        assert not (workspace / "audit.jsonl").exists()
        assert (workspace / "原始.xlsx").read_bytes() == b"same-bytes"
        assert (workspace / "外部导入.txt").read_text(encoding="utf-8") == "imported"
        assert (workspace / "输出_masked.txt").read_text(encoding="utf-8") == "result"
        assert (workspace / "输出_masked.xlsx").read_bytes() == b"same-output-bytes"
        assert list(workspace.rglob("原始.xlsx")) == [workspace / "原始.xlsx"]
        assert (layout["keys"] / "master.key").read_bytes() == b"k" * 32
        assert (layout["sessions"] / "ses_test.json").is_file()
        assert layout["audit_log"].is_file()
        migrated_run = layout["runs"] / run_id
        assert (migrated_run / "vault.enc").is_file()
        meta = json.loads((migrated_run / "meta.json").read_text(encoding="utf-8"))
        assert meta["masked_rel"] == "输出_masked.xlsx"
        assert not (migrated_run / "masked.xlsx").exists()
        runs = desktop_app.svc.list_runs()
        assert any(record.run_id == run_id for record in runs)
    finally:
        import os

        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_settings_module_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(tmp_path / "home"))
    settings = desktop_settings.load_settings()
    assert settings["close_behavior"] == "background"
    assert settings["llm"]["mode"] == "code"
    assert settings["llm"]["reasoning_effort"] == "off"
    assert settings["ui"] == {"font_size": 16, "font_family": "sans"}
    assert settings["preferences"] == {
        "language": "zh",
        "theme": "opencode",
        "zoom": 1.0,
        "send_shortcut": "enter",
        "composer_max_lines": 8,
        "history_enabled": True,
        "queue_enabled": True,
        "restore_failed_draft": True,
        "preview_rows": 6,
        "show_tools": True,
        "show_thinking": True,
        "tools_enabled": True,
        "thinking_enabled": True,
    }
    assert settings["harness"] == {
        "preset": "balanced",
        "language": "auto",
        "style": "standard",
        "file_policy": "optional",
        "history_messages": 20,
        "history_char_budget": 16000,
        "general_knowledge": "hybrid",
        "citation_mode": "off",
        "tool_policy": {
            "read_workspace": "allow",
            "local_compute": "allow",
            "write_downloads": "ask",
            "network": "deny",
            "shell": "deny",
        },
        "custom_instructions": "",
    }
    settings["close_behavior"] = "quit"
    settings["ui"]["font_size"] = 16.0
    settings["ui"]["font_family"] = "mono"
    settings["preferences"]["language"] = "en"
    settings["preferences"]["theme"] = "light"
    settings["preferences"]["zoom"] = 1.25
    settings["preferences"]["send_shortcut"] = "ctrl_enter"
    settings["preferences"]["composer_max_lines"] = 10
    settings["preferences"]["history_enabled"] = False
    settings["preferences"]["queue_enabled"] = False
    settings["preferences"]["restore_failed_draft"] = False
    settings["preferences"]["preview_rows"] = 10
    settings["harness"].update(
        {
            "preset": "data_analyst",
            "language": "zh",
            "style": "detailed",
            "file_policy": "required",
            "history_messages": 12,
            "history_char_budget": 12000,
            "general_knowledge": "strict",
            "citation_mode": "required",
            "custom_instructions": "引用工作表与列名。",
        }
    )
    settings["llm"]["api_key"] = "sk-secret"
    settings["llm"]["model"] = "deepseek-chat"
    settings["llm"]["reasoning_effort"] = "high"
    saved = desktop_settings.save_settings(settings)
    loaded = desktop_settings.load_settings()
    assert loaded["close_behavior"] == "quit"
    assert loaded["ui"] == {"font_size": 16.0, "font_family": "mono"}
    assert loaded["preferences"] == {
        "language": "en",
        "theme": "light",
        "zoom": 1.25,
        "send_shortcut": "ctrl_enter",
        "composer_max_lines": 10,
        "history_enabled": False,
        "queue_enabled": False,
        "restore_failed_draft": False,
        "preview_rows": 10,
        "show_tools": True,
        "show_thinking": True,
        "tools_enabled": True,
        "thinking_enabled": True,
    }
    assert loaded["llm"]["api_key"] == "sk-secret"
    assert loaded["llm"]["reasoning_effort"] == "high"
    assert loaded["harness"] == {
        "preset": "data_analyst",
        "language": "zh",
        "style": "detailed",
        "file_policy": "required",
        "history_messages": 12,
        "history_char_budget": 12000,
        "general_knowledge": "strict",
        "citation_mode": "required",
        "tool_policy": {
            "read_workspace": "allow",
            "local_compute": "allow",
            "write_downloads": "ask",
            "network": "deny",
            "shell": "deny",
        },
        "custom_instructions": "引用工作表与列名。",
    }
    normalized = desktop_settings.save_settings(
        {
            **loaded,
            "ui": {"font_size": 999, "font_family": "serif"},
            "llm": {**loaded["llm"], "reasoning_effort": "extreme"},
            "harness": {
                "preset": "bad",
                "language": "xx",
                "style": "bad",
                "file_policy": "bad",
                "history_messages": 1,
                "allow_general_knowledge": "no",
                "custom_instructions": "y" * 3000,
            },
            "preferences": {
                "language": "xx",
                "theme": "neon",
                "zoom": 9.0,
                "send_shortcut": "space",
                "composer_max_lines": 99,
                "history_enabled": "not-bool",
                "queue_enabled": None,
                "restore_failed_draft": 0,
                "preview_rows": 0,
            },
        }
    )
    assert normalized["ui"] == {"font_size": 16, "font_family": "sans"}
    assert normalized["llm"]["reasoning_effort"] == "off"
    assert normalized["harness"]["preset"] == "balanced"
    assert normalized["harness"]["history_messages"] == 1
    assert normalized["harness"]["general_knowledge"] == "hybrid"
    assert normalized["harness"]["citation_mode"] == "off"
    assert normalized["harness"]["history_char_budget"] == 16000
    assert len(normalized["harness"]["custom_instructions"]) == 2000
    assert normalized["preferences"] == {
        "language": "zh",
        "theme": "opencode",
        "zoom": 1.0,
        "send_shortcut": "enter",
        "composer_max_lines": 16,
        "history_enabled": True,
        "queue_enabled": True,
        "restore_failed_draft": True,
        "preview_rows": 2,
        "show_tools": True,
        "show_thinking": True,
        "tools_enabled": True,
        "thinking_enabled": True,
    }
    public = desktop_settings.public_settings(saved)
    assert public["ui"] == {"font_size": 16.0, "font_family": "mono"}
    assert public["preferences"]["language"] == "en"
    assert public["preferences"]["theme"] == "light"
    assert public["llm"]["has_api_key"] is True and "api_key" not in public["llm"]
    assert public["llm"]["reasoning_effort"] == "high"
    assert public["harness"]["preset"] == "data_analyst"
    assert public["harness"]["file_policy"] == "required"
    assert oct((tmp_path / "home" / "settings.json").stat().st_mode & 0o777) == "0o600"
    workspace = tmp_path / "ws"
    path = desktop_settings.validate_workspace(str(workspace))
    assert path == workspace.resolve()
    layout = desktop_settings.apply_workspace({"workspace_dir": str(workspace)})
    assert layout["root"] == workspace.resolve()
    assert layout["data"].is_dir() and layout["data"] != workspace.resolve()
    assert layout["sessions"].is_dir()
    assert layout["keys"].is_dir() and layout["runs"].is_dir()
    for legacy in (
        "uploads",
        "downloads",
        "reports",
        "runs",
        "keys",
        "analysis",
        "sessions",
    ):
        assert not (workspace / legacy).exists()


def test_agent_harness_settings_policy_and_snapshot(desktop_server):
    base, _state, _workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps(
            {
                "harness": {
                    "preset": "data_analyst",
                    "language": "zh",
                    "style": "concise",
                    "file_policy": "required",
                    "history_messages": 6,
                    "allow_general_knowledge": False,
                    "custom_instructions": "先给结论，再列依据。",
                }
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    settings = json.loads(raw.decode())["settings"]
    assert status == 200
    assert settings["harness"]["preset"] == "data_analyst"
    assert settings["harness"]["file_policy"] == "required"

    # Harness file policy blocks file-less questions before calling the model.
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"paths": [], "question": "你好", "mock": True}, ensure_ascii=False
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    blocked = json.loads(raw.decode())
    assert status == 400 and "必须添加文件" in blocked["error"]

    # With a file, the harness snapshot is persisted on the assistant message.
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": ["uploads/缺失.xlsx"],
                "question": "分析一下",
                "mock": True,
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 400

    # Allow file-less questions again (keep custom snapshot via QA) to verify metadata.
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps({"harness": {"file_policy": "optional"}}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"paths": [], "question": "你好", "mock": True}, ensure_ascii=False
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    result = json.loads(raw.decode())
    assert status == 200
    assert result["harness"]["preset"] == "data_analyst"
    assert result["harness"]["file_policy"] == "optional"
    assert result["session"]["messages"][-1]["harness"]["preset"] == "data_analyst"
    assert (
        result["session"]["messages"][-1]["harness"]["has_custom_instructions"] is True
    )


def test_harness_layers_session_override_compact_skills_and_preview(desktop_server):
    base, _state, workspace, _home = desktop_server
    meta_dir = workspace / ".mgiaudit"
    skill_dir = meta_dir / "skills"
    skill_dir.mkdir(parents=True)
    (meta_dir / "harness.json").write_text(
        json.dumps({"preset": "audit_review", "language": "zh"}),
        encoding="utf-8",
    )
    (meta_dir / "AGENTS.md").write_text(
        "审计口径：先列证据，再列限制。", encoding="utf-8"
    )
    (skill_dir / "custom-check.md").write_text(
        "---\nid: custom-check\nname: 自定义检查\ndescription: 检查字段\n---\n先列字段。",
        encoding="utf-8",
    )

    status, _h, raw = _request(base, "/api/settings")
    assert status == 200
    settings = json.loads(raw.decode())["settings"]
    effective = settings["harness_effective"]
    assert effective["harness"]["preset"] == "audit_review"
    assert effective["harness"]["citation_mode"] == "required"
    assert effective["sources"] == ["global", "workspace"]
    assert effective["workspace_instructions_sources"] == [".mgiaudit/AGENTS.md"]
    assert settings["harness_schema"]["version"] == 2
    skill_ids = {item["id"] for item in settings["skills"]}
    assert {"custom-check", "reconcile", "audit-review"} <= skill_ids

    status, _h, raw = _request(base, "/api/harness/preview")
    assert status == 200
    preview = json.loads(raw.decode())
    assert "审计复核预设" in preview["prompts"]["qa"]
    assert "先列证据，再列限制。" in preview["prompts"]["qa"]
    assert "【依据：" in preview["prompts"]["interpret"]

    status, _h, raw = _request(base, "/api/harness/export")
    assert status == 200
    assert json.loads(raw.decode())["harness"]["preset"] == "balanced"

    # Layered request override is enforced by the backend before the model call.
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [],
                "question": "你好",
                "mock": True,
                "harness_override": {"file_policy": "required"},
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 400 and "必须添加文件" in json.loads(raw.decode())["error"]

    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [],
                "question": "/skill reconcile 请核对差异",
                "mock": True,
                "harness_override": {"language": "en"},
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    result = json.loads(raw.decode())
    snap = result["harness"]
    assert snap["preset"] == "audit_review"
    assert snap["language"] == "en"
    assert snap["sources"] == ["global", "workspace", "request"]
    assert snap["skills"] == ["reconcile"]
    assert snap["workspace_instructions_sources"] == [".mgiaudit/AGENTS.md"]
    assert snap["citation_mode"] == "required"
    assert snap["version"] == 2 and snap["prompt_sha256"]
    assert snap["context"]["used_messages"] == 0
    sid = result["session_id"]
    assert result["session"]["messages"][-2]["content"] == "请核对差异"
    assert result["session"]["messages"][-1]["harness"]["skills"] == ["reconcile"]

    # Session-level override persists in the session file and feeds later turns.
    status, _h, raw = _request(
        base,
        f"/api/sessions/{sid}/harness",
        method="PUT",
        data=json.dumps(
            {"harness_override": {"preset": "concise", "language": "en"}}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    override = json.loads(raw.decode())
    assert override["session"]["harness_override"]["preset"] == "concise"
    assert override["effective"]["harness"]["style"] == "concise"
    assert override["effective"]["harness"]["language"] == "en"

    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"session_id": sid, "paths": [], "question": "继续总结", "mock": True},
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    result2 = json.loads(raw.decode())
    assert result2["harness"]["preset"] == "concise"
    assert result2["harness"]["style"] == "concise"
    assert result2["harness"]["sources"] == ["global", "workspace", "session"]
    assert result2["harness"]["context"]["used_messages"] >= 1

    # Local compaction stores user topics only and is applied to later requests.
    status, _h, raw = _request(
        base,
        "/api/sessions/compact",
        method="POST",
        data=json.dumps({"id": sid}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    compacted = json.loads(raw.decode())
    summary_text = compacted["compacted"]["text"]
    assert "请核对差异" in summary_text and "继续总结" in summary_text
    assert len(compacted["session"]["messages"]) == 4

    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"session_id": sid, "paths": [], "question": "第三问", "mock": True},
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    result3 = json.loads(raw.decode())
    ctx = result3["harness"]["context"]
    assert ctx["compacted"] is True and ctx["summary_included"] is True
    assert ctx["used_messages"] <= 1

    status, _h, raw = _request(
        base,
        "/api/harness/import",
        method="POST",
        data=json.dumps(
            {"harness": {"preset": "concise", "style": "standard"}}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    imported = json.loads(raw.decode())["settings"]["harness"]
    assert imported["preset"] == "concise" and imported["style"] == "standard"


def test_session_token_store_roundtrip_and_wrong_key(tmp_path):
    from mgiaudit import agent_datasets
    from mgiaudit.masker import load_or_create_key

    key = load_or_create_key(tmp_path / "master.key")
    path = tmp_path / "vault.enc"
    tokens = {"⟦T:deadbeef⟧": {"type": "person", "original": "张三"}}
    agent_datasets.save_session_tokens(path, tokens, key)
    loaded = agent_datasets.load_session_tokens(path, key)
    assert loaded == tokens
    assert (
        agent_datasets.unmask_text_with_tokens("姓名：⟦T:deadbeef⟧", loaded)
        == "姓名：张三"
    )
    wrong = load_or_create_key(tmp_path / "other.key")
    assert agent_datasets.load_session_tokens(path, wrong) == {}


def test_opencode_agent_backend_datasets_and_session_bridge(
    desktop_server, monkeypatch
):
    import re

    from mgiaudit import agent_datasets, agent_sandbox
    from mgiaudit.desktop import opencode_bridge as bridge

    base, state, workspace, _home = desktop_server
    state.daemon_info = {"url": base}
    # Real-model requests always use OpenCode; the old legacy override is gone.
    monkeypatch.setenv("MGIAUDIT_AGENT_BACKEND", "legacy")
    # Real-model path uses the OpenCode sidecar; the fixture default is mock mode.
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps(
            {
                "llm": {
                    "mock": False,
                    "base_url": "https://example.test/v1",
                    "model": "demo-model",
                    "api_key": "sk-test",
                }
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    meta = workspace / ".mgiaudit"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "harness.json").write_text(
        json.dumps({"preset": "audit_review", "language": "zh"}),
        encoding="utf-8",
    )

    buffer = io.BytesIO()
    pd.DataFrame(
        {
            "姓名": ["张三", "李四"],
            "手机号": ["13800138000", "13900139000"],
            "部门": ["销售部", "技术部"],
            "金额": [100.0, 250.5],
        }
    ).to_excel(buffer, sheet_name="Sheet1", index=False)
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=buffer.getvalue(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("敏感名单.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    assert status == 200 and uploaded["path"] == "敏感名单.xlsx"
    assert (workspace / uploaded["path"]).is_file()
    assert not (workspace / "uploads").exists()

    created: list[str] = []
    prompts: list[str] = []
    prompt_ids: dict[str, str] = {}
    existing: set[str] = set()
    answers: dict[str, str] = {}
    sdk_history: dict[str, list[dict]] = {}

    def fake_client(llm_settings, daemon_url):
        return "http://opencode.fake", "pw"

    def fake_get_session(base_url, password, sid):
        return {"id": sid} if sid in existing else None

    def fake_create_session(base_url, password, *, directory, effort=""):
        sid = "ses_oc_fake_1"
        existing.add(sid)
        created.append(sid)
        return sid

    def fake_send_prompt(base_url, password, sid, text):
        prompts.append(text)
        mid = f"msg_u_{len(prompts)}"
        prompt_ids[sid] = mid
        if "dataset_id=" in text:
            listed = desktop_app.mcp_tool_call(
                state,
                {"name": "mgiaudit_list_datasets", "arguments": {}, "session_id": sid},
            )
            datasets = json.loads(listed["content"][0]["text"])
            assert datasets
            dataset_id = datasets[0]["dataset_id"]
            sheet = datasets[0]["sheets"][0]["sheet"]
            inspected = desktop_app.mcp_tool_call(
                state,
                {
                    "name": "mgiaudit_inspect_dataset",
                    "arguments": {"dataset_id": dataset_id, "sheet": sheet},
                    "session_id": sid,
                },
            )
            inspect_text = inspected["content"][0]["text"]
            assert "13800138000" not in inspect_text
            assert "张三" not in inspect_text
            ran = desktop_app.mcp_tool_call(
                state,
                {
                    "name": "mgiaudit_run_code",
                    "arguments": {
                        "dataset_id": dataset_id,
                        "sheet": sheet,
                        "code": (
                            'result = df.groupby("部门", as_index=False)'
                            '.agg(记录数=("部门", "count"), 合计=("金额", "sum"))'
                        ),
                    },
                    "session_id": sid,
                },
            )
            assert ran["isError"] is False, ran
            run_payload = json.loads(ran["content"][0]["text"])
            assert run_payload["ok"] is True
            assert [c for c in run_payload["columns"]] == ["部门", "记录数", "合计"]
            assert "13800138000" not in ran["content"][0]["text"]
            answers[mid] = "结论：销售部合计较高。【依据：工作表=Sheet1；列=合计】"
        else:
            answers[mid] = "继续结论。"
        return mid

    def fake_fetch_messages(base_url, password, sid):
        mid = prompt_ids[sid]
        content = []
        if mid == "msg_u_1":
            content.append(
                {
                    "type": "tool",
                    "name": "mgiaudit_run_code",
                    "state": {"status": "completed"},
                }
            )
        content.append({"type": "text", "text": answers[mid]})
        turn_messages = [
            {"id": mid, "type": "user", "text": "..."},
            {"id": "msg_a_" + mid, "type": "assistant", "content": content},
            {"id": "msg_idle_" + mid, "type": "idle", "outcome": "succeeded"},
        ]
        history = sdk_history.setdefault(sid, [])
        if not history or history[-1].get("id") != "msg_idle_" + mid:
            history.extend(turn_messages)
        return list(history)

    deleted: list[str] = []
    session_options: list[tuple[str, str, bool]] = []

    def fake_apply_session_options(
        base_url, password, sid, *, effort="", tools_enabled=True
    ):
        session_options.append((sid, effort, tools_enabled))

    monkeypatch.setattr(bridge, "client", fake_client)
    monkeypatch.setattr(bridge, "work_dir", lambda: workspace)
    monkeypatch.setattr(bridge, "get_session", fake_get_session)
    monkeypatch.setattr(bridge, "create_session", fake_create_session)
    monkeypatch.setattr(bridge, "apply_session_options", fake_apply_session_options)
    monkeypatch.setattr(bridge, "send_prompt", fake_send_prompt)
    monkeypatch.setattr(bridge, "wait_session", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "fetch_messages", fake_fetch_messages)
    monkeypatch.setattr(bridge, "delete_if_running", lambda sid: deleted.append(sid))

    question = "张三 13800138000 按部门汇总金额"
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": question,
                "masking": {
                    uploaded["path"]: {
                        "selected_sheets": ["Sheet1"],
                        "states": {
                            "Sheet1": {
                                "姓名": {"kind": "token"},
                                "手机号": {"kind": "token"},
                                "部门": {"kind": "keep"},
                                "金额": {"kind": "keep"},
                            }
                        },
                    }
                },
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    result = json.loads(raw.decode())
    assert result["kind"] == "analysis"
    assert result["session"]["opencode_session_id"] == "ses_oc_fake_1"
    assistant = result["session"]["messages"][-1]
    assert assistant["content"].startswith("结论：销售部合计较高")
    assert assistant["tools"] == [{"name": "mgiaudit_run_code", "status": "completed"}]
    assert result["harness"]["backend"] == "opencode"
    assert result["harness"]["preset"] == "audit_review"
    assert result["analysis"]["result_preview"]["columns"] == [
        "部门",
        "记录数",
        "合计",
    ]
    assert result["analysis"]["errors"] == []
    receipt = result["session"]["messages"][0]["files"][0]["masking"]
    assert receipt["selected_sheets"] == ["Sheet1"]
    assert receipt["states"]["Sheet1"]["姓名"]["kind"] == "token"
    assert receipt["states"]["Sheet1"]["部门"]["kind"] == "keep"
    # The mgiaudit sidecar stores only turn metadata: no restored answer,
    # message bodies or analysis payload duplicated from OpenCode.
    sidecar = json.loads(
        (state.layout["sessions"] / f"{result['session_id']}.json").read_text(
            encoding="utf-8"
        )
    )
    sidecar_text = json.dumps(sidecar, ensure_ascii=False)
    assert "结论：销售部合计较高" not in sidecar_text
    assert "result_preview" not in sidecar_text
    assert sidecar["messages"] == []
    assert len(sidecar["turns"]) == 1
    # Cloud-facing prompt is scrubbed: no raw phone/name/filename/path.
    first_prompt = prompts[0]
    assert "13800138000" not in first_prompt
    assert "张三" not in first_prompt
    assert "敏感名单.xlsx" not in first_prompt
    assert "dataset_id=ds_" in first_prompt
    assert "审计复核预设" in first_prompt
    assert created == ["ses_oc_fake_1"]

    sid = result["session_id"]
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"session_id": sid, "paths": [], "question": "继续总结"},
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    second = json.loads(raw.decode())
    assert second["kind"] == "qa"
    assert second["session"]["opencode_session_id"] == "ses_oc_fake_1"
    assert len(second["session"]["messages"]) == 4
    assert created == ["ses_oc_fake_1"]  # reused existing OpenCode session
    assert session_options == [
        ("ses_oc_fake_1", "off", True),
        ("ses_oc_fake_1", "off", True),
    ]
    assert "继续总结" in prompts[1]
    agent_datasets.clear_session("ses_oc_fake_1")
    status, _h, raw = _request(base, f"/api/sessions/{sid}")
    detail = json.loads(raw.decode())["session"]
    assert status == 200
    assert len(detail["messages"]) == 4
    assert detail["messages"][-1]["content"] == "继续结论。"
    assert detail["messages"][1]["analysis"]["result_preview"]["columns"] == [
        "部门",
        "记录数",
        "合计",
    ]
    sidecar2 = json.loads(
        (state.layout["sessions"] / f"{sid}.json").read_text(encoding="utf-8")
    )
    assert "继续结论。" not in json.dumps(sidecar2, ensure_ascii=False)
    assert len(sidecar2["turns"]) == 2

    agent_sandbox.write_file("ses_oc_fake_1", "out/report.md", "sandbox output")
    assert agent_sandbox.session_dir("ses_oc_fake_1").exists()
    status, _h, raw = _request(
        base,
        "/api/sessions/delete",
        method="POST",
        data=json.dumps({"id": sid}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    assert deleted == ["ses_oc_fake_1"]
    # Deleting the desktop session also removes its OpenCode sandbox workspace.
    assert not agent_sandbox.session_dir("ses_oc_fake_1").exists()
    agent_datasets.clear_session("ses_oc_fake_1")


def test_workspace_file_actions_and_llm_connection_test(desktop_server, monkeypatch):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=b"abc",
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("待整理.txt"),
        },
    )
    uploaded = json.loads(raw.decode())
    rel = uploaded["path"]
    assert status == 200 and rel == "待整理.txt"

    monkeypatch.setenv("MGIAUDIT_DISABLE_OPEN", "1")
    status, _h, raw = _request(
        base,
        "/api/workspace/reveal",
        method="POST",
        data=json.dumps({"path": rel}).encode(),
        headers={"Content-Type": "application/json"},
    )
    revealed = json.loads(raw.decode())
    assert status == 200 and revealed["ok"] is True and revealed["opened"] is False

    status, _h, raw = _request(
        base,
        "/api/workspace/rename",
        method="POST",
        data=json.dumps({"path": rel, "new_name": "已整理.txt"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    renamed = json.loads(raw.decode())
    assert status == 200 and renamed["name"] == "已整理.txt"
    assert (workspace / renamed["path"]).is_file()
    assert not (workspace / rel).exists()

    for bad_name in ("../逃逸.txt", "a/b.txt", "", "bad:name.txt", "trail."):
        status, _h, raw = _request(
            base,
            "/api/workspace/rename",
            method="POST",
            data=json.dumps({"path": renamed["path"], "new_name": bad_name}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 400

    # Omitting the extension keeps the original suffix.
    status, _h, raw = _request(
        base,
        "/api/workspace/rename",
        method="POST",
        data=json.dumps({"path": renamed["path"], "new_name": "纯文件名"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    renamed = json.loads(raw.decode())
    assert status == 200 and renamed["name"] == "纯文件名.txt"
    assert (workspace / renamed["path"]).is_file()

    status, _h, raw = _request(
        base,
        "/api/workspace/delete",
        method="POST",
        data=json.dumps({"path": renamed["path"]}).encode(),
        headers={"Content-Type": "application/json"},
    )
    deleted = json.loads(raw.decode())
    assert status == 200 and deleted["ok"] is True
    assert not (workspace / renamed["path"]).exists()

    # Hidden paths (e.g. .mgiaudit) cannot be mutated through the file menu API.
    (workspace / ".mgiaudit").mkdir(parents=True, exist_ok=True)
    (workspace / ".mgiaudit" / "keep.txt").write_text("protected", encoding="utf-8")
    status, _h, raw = _request(
        base,
        "/api/workspace/delete",
        method="POST",
        data=json.dumps({"path": ".mgiaudit/keep.txt"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 400 and (workspace / ".mgiaudit" / "keep.txt").is_file()

    # LLM connection test: mock mode passes without network.
    status, _h, raw = _request(
        base,
        "/api/llm/test",
        method="POST",
        data=json.dumps(
            {"base_url": "https://example.invalid/v1", "model": "m", "mock": True}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    mock_result = json.loads(raw.decode())
    assert status == 200 and mock_result["ok"] is True

    # Non-mock without a key reports a friendly failure instead of saving.
    status, _h, raw = _request(
        base,
        "/api/llm/test",
        method="POST",
        data=json.dumps(
            {"base_url": "https://example.invalid/v1", "model": "m", "mock": False}
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    no_key = json.loads(raw.decode())
    assert status == 200 and no_key["ok"] is False and "API Key" in no_key["message"]

    import mgiaudit.llm_client as llm_client

    calls = {}

    def fake_test(base_url, api_key, model, timeout=20.0):
        calls.update(base_url=base_url, api_key=api_key, model=model, timeout=timeout)
        return {"latency_ms": 12, "reply": "OK"}

    monkeypatch.setattr(llm_client, "test_llm_connection", fake_test)
    status, _h, raw = _request(
        base,
        "/api/llm/test",
        method="POST",
        data=json.dumps(
            {
                "base_url": "https://opencode.ai/inference/go/openai/v1",
                "model": "deepseek-v4.1-flash",
                "api_key": "sk-test",
                "timeout": 15,
                "mock": False,
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    passed = json.loads(raw.decode())
    assert status == 200 and passed["ok"] is True and "12 ms" in passed["message"]
    assert calls == {
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "api_key": "sk-test",
        "model": "deepseek-v4.1-flash",
        "timeout": 15.0,
    }


def test_opencode_connection_headers_and_probe(monkeypatch):
    from mgiaudit import llm_client

    headers = llm_client._connection_headers(
        "https://opencode.ai/inference/go/openai/v1", "sk-test"
    )
    assert headers["Authorization"] == "Bearer sk-test"
    assert headers["User-Agent"].startswith("mgiaudit/")
    assert headers["x-opencode-session"]
    again = llm_client._connection_headers(
        "https://opencode.ai/inference/go/openai/v1", "sk-test"
    )
    assert again["x-opencode-session"] == headers["x-opencode-session"]

    other = llm_client._connection_headers("https://example.com/v1", "sk-test")
    assert "x-opencode-session" not in other

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode(
                "utf-8"
            )

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse()

    monkeypatch.setattr(llm_client.urllib.request, "urlopen", fake_urlopen)
    result = llm_client.test_llm_connection(
        "https://opencode.ai/inference/go/openai/v1", "sk-test", "deepseek-v4.1-flash"
    )
    assert result["reply"] == "OK"
    assert isinstance(result["latency_ms"], int)
    assert captured["url"].endswith("/chat/completions")
    assert captured["payload"]["model"] == "deepseek-v4.1-flash"
    assert any(k.lower() == "x-opencode-session" for k in captured["headers"])


def test_openai_compat_reasoning_effort_payload(monkeypatch):
    from mgiaudit import llm_client

    captured = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode(
                "utf-8"
            )

    def fake_urlopen(request, timeout):
        captured.append(
            {
                "payload": json.loads(request.data.decode("utf-8")),
            }
        )
        return FakeResponse()

    monkeypatch.setattr(llm_client.urllib.request, "urlopen", fake_urlopen)
    client = llm_client.OpenAICompatLLM(
        "https://example.com/v1",
        "sk-test",
        "reasoning-model",
        reasoning_effort="HIGH",
    )
    assert client.chat([{"role": "user", "content": "hi"}]) == "OK"
    assert captured[-1]["payload"]["reasoning_effort"] == "high"

    default_client = llm_client.OpenAICompatLLM(
        "https://example.com/v1", "sk-test", "plain-model"
    )
    assert default_client.chat([{"role": "user", "content": "hi"}]) == "OK"
    assert "reasoning_effort" not in captured[-1]["payload"]

    invalid_client = llm_client.OpenAICompatLLM(
        "https://example.com/v1", "sk-test", "plain-model", reasoning_effort="extreme"
    )
    assert invalid_client.chat([{"role": "user", "content": "hi"}]) == "OK"
    assert "reasoning_effort" not in captured[-1]["payload"]


def test_agent_sessions_persist_multi_turn_and_delete(desktop_server):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("会话数据.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "按部门汇总金额",
                "mock": True,
                "mode": "code",
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    first = json.loads(raw.decode())
    assert status == 200, first
    session_id = first["session_id"]
    assert session_id.startswith("ses_")
    assert first["session"]["title"] == "按部门汇总金额"
    assert len(first["session"]["messages"]) == 2
    assert first["session"]["messages"][0]["role"] == "user"
    assert first["session"]["messages"][0]["files"][0]["path"].endswith("会话数据.xlsx")
    assert first["session"]["messages"][1]["kind"] == "analysis"
    assert not first["session"]["messages"][1]["analysis"].get("report_path")
    assert not list(workspace.rglob("*分析报告*"))
    session_file = _state.layout["sessions"] / f"{session_id}.json"
    assert session_file.is_file()
    assert not (workspace / "sessions").exists()

    # Follow-up turn in the same interactive session keeps the full transcript.
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [],
                "question": "再解释一下上面的结论",
                "mock": True,
                "mode": "code",
                "session_id": session_id,
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    second = json.loads(raw.decode())
    assert status == 200, second
    assert second["session_id"] == session_id
    assert second["kind"] == "qa"
    assert len(second["session"]["messages"]) == 4
    assert second["session"]["title"] == "按部门汇总金额"
    assert second["session"]["files"] == []

    status, _h, raw = _request(base, "/api/sessions")
    listed = json.loads(raw.decode())["sessions"]
    assert [item["id"] for item in listed] == [session_id]
    assert listed[0]["message_count"] == 4

    status, _h, raw = _request(base, f"/api/sessions/{session_id}")
    detail = json.loads(raw.decode())["session"]
    assert status == 200 and len(detail["messages"]) == 4

    status, _h, raw = _request(
        base,
        "/api/sessions/delete",
        method="POST",
        data=json.dumps({"id": session_id}).encode(),
        headers={"Content-Type": "application/json"},
    )
    deleted = json.loads(raw.decode())
    assert status == 200 and deleted["sessions"] == []
    assert not session_file.exists()
    status, _h, raw = _request(base, f"/api/sessions/{session_id}")
    assert status == 404


def test_session_archive_restore_and_permanent_delete(desktop_server):
    base, _state, workspace, _home = desktop_server
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [],
                "question": "待归档会话问题",
                "mock": True,
                "mode": "code",
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    created = json.loads(raw.decode())
    assert status == 200, created
    session_id = created["session_id"]
    session_file = _state.layout["sessions"] / f"{session_id}.json"
    assert session_file.is_file()
    assert not (workspace / "sessions").exists()

    status, _h, raw = _request(
        base,
        "/api/sessions/archive",
        method="POST",
        data=json.dumps({"id": session_id, "archived": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    archived = json.loads(raw.decode())
    assert status == 200, archived
    assert archived["archived"] is True
    assert archived["session"]["archived_at"]
    assert len(archived["session"]["messages"]) == 2
    summary = archived["sessions"][0]
    assert summary["archived"] is True and summary["archived_at"]
    assert summary["message_count"] == 2
    assert session_file.is_file()

    status, _h, raw = _request(
        base,
        "/api/sessions/archive",
        method="POST",
        data=json.dumps({"id": session_id, "archived": False}).encode(),
        headers={"Content-Type": "application/json"},
    )
    restored = json.loads(raw.decode())
    assert status == 200, restored
    assert restored["archived"] is False
    assert restored["session"]["archived_at"] is None
    assert restored["sessions"][0]["archived"] is False

    # New activity on an archived session moves it back to the active list.
    _request(
        base,
        "/api/sessions/archive",
        method="POST",
        data=json.dumps({"id": session_id, "archived": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "session_id": session_id,
                "paths": [],
                "question": "继续归档会话",
                "mock": True,
                "mode": "code",
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    continued = json.loads(raw.decode())
    assert status == 200, continued
    assert continued["session"]["archived_at"] is None
    assert len(continued["session"]["messages"]) == 4

    status, _h, raw = _request(
        base,
        "/api/sessions/delete",
        method="POST",
        data=json.dumps({"id": session_id}).encode(),
        headers={"Content-Type": "application/json"},
    )
    deleted = json.loads(raw.decode())
    assert status == 200, deleted
    assert deleted["sessions"] == []
    assert not session_file.exists()


def test_sessions_listed_and_managed_across_workspaces(desktop_server, monkeypatch):
    from mgiaudit.desktop import sessions as desktop_sessions

    base, _state, workspace, home = desktop_server
    headers = {"Content-Type": "application/json"}

    status, _h, raw = _request(
        base, "/api/sessions/new", method="POST", data=b"{}", headers=headers
    )
    assert status == 200, raw.decode()
    first = json.loads(raw.decode())["session"]
    sid1 = first["id"]

    workspace2 = workspace.parent / "workspace2"
    status, _h, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps({"workspace_dir": str(workspace2)}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()

    status, _h, raw = _request(
        base, "/api/sessions/new", method="POST", data=b"{}", headers=headers
    )
    assert status == 200, raw.decode()
    sid2 = json.loads(raw.decode())["session"]["id"]

    status, _h, raw = _request(base, "/api/sessions")
    assert status == 200, raw.decode()
    listed = json.loads(raw.decode())["sessions"]
    by_id = {item["id"]: item for item in listed}
    assert set(by_id) == {sid1, sid2}
    assert by_id[sid1]["workspace_dir"] == str(workspace.resolve())
    assert by_id[sid2]["workspace_dir"] == str(workspace2.resolve())
    assert by_id[sid1]["workspace_name"] == workspace.resolve().name
    assert by_id[sid2]["workspace_name"] == workspace2.resolve().name

    meta1 = desktop_settings.workspace_data_dir(workspace.resolve()) / "workspace.json"
    meta2 = desktop_settings.workspace_data_dir(workspace2.resolve()) / "workspace.json"
    assert meta1.is_file() and meta2.is_file()
    assert json.loads(meta1.read_text(encoding="utf-8"))["root"] == str(
        workspace.resolve()
    )

    # Index cache: unchanged files are served from session_index.json without
    # re-reading/parsing every session file.
    parsed: list[str] = []
    original_loader = desktop_sessions._load_session_file

    def counting_loader(path, session_id):
        parsed.append(session_id)
        return original_loader(path, session_id)

    monkeypatch.setattr(desktop_sessions, "_load_session_file", counting_loader)
    status, _h, raw = _request(base, "/api/sessions")
    assert status == 200
    assert parsed == []

    # A modified session file is reparsed once; its cached summary is refreshed.
    first_file = (
        desktop_settings.workspace_data_dir(workspace.resolve())
        / "sessions"
        / f"{sid1}.json"
    )
    payload = json.loads(first_file.read_text(encoding="utf-8"))
    payload["title"] = "跨目录会话标题更新"
    first_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    parsed.clear()
    status, _h, raw = _request(base, "/api/sessions")
    assert status == 200
    assert parsed == [sid1]
    refreshed = {item["id"]: item for item in json.loads(raw.decode())["sessions"]}
    assert refreshed[sid1]["title"] == "跨目录会话标题更新"

    # Deleting the cache rebuilds from workspace metadata without losing sessions.
    index_file = home / "session_index.json"
    assert index_file.is_file()
    index_file.unlink()
    parsed.clear()
    status, _h, raw = _request(base, "/api/sessions")
    assert status == 200
    assert {item["id"] for item in json.loads(raw.decode())["sessions"]} == {sid1, sid2}
    assert set(parsed) == {sid1, sid2}

    # Non-active workspace sessions can be renamed, pinned, archived and deleted
    # without changing the active workspace.
    status, _h, raw = _request(
        base,
        "/api/sessions/rename",
        method="POST",
        data=json.dumps({"id": sid1, "title": "另一目录会话"}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    renamed = json.loads(raw.decode())
    assert renamed["session"]["title"] == "另一目录会话"
    assert json.loads(first_file.read_text(encoding="utf-8"))["title"] == "另一目录会话"

    status, _h, raw = _request(
        base,
        "/api/sessions/pin",
        method="POST",
        data=json.dumps({"id": sid1, "pinned": True}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    assert json.loads(raw.decode())["session"]["pinned"] is True

    status, _h, raw = _request(
        base,
        "/api/sessions/archive",
        method="POST",
        data=json.dumps({"id": sid1, "archived": True}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    assert json.loads(raw.decode())["session"]["archived_at"]
    status, _h, raw = _request(base, "/api/sessions")
    archived_summary = next(
        item for item in json.loads(raw.decode())["sessions"] if item["id"] == sid1
    )
    assert archived_summary["archived"] is True

    artifact_dir = (
        desktop_settings.workspace_data_dir(workspace.resolve())
        / "sessions"
        / "artifacts"
        / sid1
    )
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "dummy.enc").write_bytes(b"x")

    status, _h, raw = _request(
        base,
        "/api/sessions/delete",
        method="POST",
        data=json.dumps({"id": sid1}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    assert {item["id"] for item in json.loads(raw.decode())["sessions"]} == {sid2}
    assert not first_file.exists()
    assert not artifact_dir.exists()

    status, _h, raw = _request(base, "/api/settings")
    assert status == 200
    assert json.loads(raw.decode())["settings"]["workspace"]["root"] == str(
        workspace2.resolve()
    )


def test_export_restore_tokens_for_xlsx_and_text(monkeypatch):
    from openpyxl import Workbook, load_workbook

    from mgiaudit import agent_datasets

    monkeypatch.setattr(
        agent_datasets, "dataset_ids_for_session", lambda session_id: ["ds_test"]
    )
    monkeypatch.setattr(
        agent_datasets,
        "restore_text",
        lambda ids, text: text.replace("⟦T:aaaabbbb⟧", "张三"),
    )
    workbook = Workbook()
    workbook.active["A1"] = "采购单位 ⟦T:aaaabbbb⟧"
    buffer = io.BytesIO()
    workbook.save(buffer)
    stats: dict[str, int] = {}
    restored = desktop_app._restore_export_bytes(
        None,  # type: ignore[arg-type]
        "ses_export_restore",
        buffer.getvalue(),
        ".xlsx",
        stats,
    )
    check = load_workbook(io.BytesIO(restored), read_only=True)
    try:
        assert check.active["A1"].value == "采购单位 张三"
    finally:
        check.close()
    assert stats["cells"] == 1

    text_stats: dict[str, int] = {}
    text = desktop_app._restore_export_bytes(
        None,  # type: ignore[arg-type]
        "ses_export_restore",
        "负责人：⟦T:aaaabbbb⟧\n".encode("utf-8"),
        ".md",
        text_stats,
    )
    assert text.decode("utf-8") == "负责人：张三\n"
    assert text_stats["cells"] == 1


def test_approval_modes_and_model_list_endpoints(desktop_server, monkeypatch):
    import mgiaudit.llm_client as llm_client
    from mgiaudit import agent_sandbox
    from mgiaudit.desktop import app as desktop_app_module

    base, state, _workspace, _home = desktop_server
    session_id = "ses_approval_mode_test"

    # Default mode is auto; helper-level risk matrix.
    status, _h, raw = _request(base, "/api/bootstrap")
    boot = json.loads(raw.decode())
    assert status == 200 and boot["settings"]["approval_mode"] == "auto"
    assert desktop_app_module._tool_needs_approval("sandbox_write", {}, "ask") is True
    assert desktop_app_module._tool_needs_approval("sandbox_read", {}, "ask") is False
    assert (
        desktop_app_module._tool_needs_approval(
            "sandbox_export", {"overwrite": True}, "auto"
        )
        is True
    )
    assert (
        desktop_app_module._tool_needs_approval(
            "sandbox_export", {"overwrite": False}, "auto"
        )
        is False
    )
    assert (
        desktop_app_module._tool_needs_approval(
            "sandbox_export", {"overwrite": True}, "full"
        )
        is False
    )
    assert (
        desktop_app_module._tool_needs_approval("sandbox_write", {}, "readonly")
        is False
    )

    def put_settings(payload: dict) -> dict:
        status, _h, raw = _request(
            base,
            "/api/settings",
            method="PUT",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200, raw.decode()
        return json.loads(raw.decode())["settings"]

    def tool_call(name: str, arguments: dict) -> dict:
        status, _h, raw = _request(
            base,
            "/api/mcp/tool",
            method="POST",
            data=json.dumps(
                {"name": name, "arguments": arguments, "session_id": session_id}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200, raw.decode()
        return json.loads(raw.decode())

    try:
        # ask mode: sandbox_write blocks until approved.
        assert put_settings({"approval_mode": "ask"})["approval_mode"] == "ask"
        result_holder: dict = {}

        def run_write() -> None:
            result_holder["response"] = tool_call(
                "mgiaudit_sandbox_write",
                {"path": "approved.txt", "content": "ok"},
            )

        worker = threading.Thread(target=run_write)
        worker.start()
        pending = []
        for _ in range(100):
            time.sleep(0.05)
            raw_pending = _request(base, "/api/approvals/pending")[2]
            pending = json.loads(raw_pending.decode())["pending"]
            if pending:
                break
        assert pending, "expected a pending approval request"
        assert pending[0]["tool"] == "sandbox_write"
        status, _h, raw = _request(
            base,
            "/api/approvals/resolve",
            method="POST",
            data=json.dumps({"id": pending[0]["id"], "decision": "approve"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200 and json.loads(raw.decode())["ok"] is True
        worker.join(timeout=5)
        assert not worker.is_alive()
        assert result_holder["response"]["isError"] is False
        sandbox_ws = agent_sandbox.workspace_dir(session_id)
        assert (sandbox_ws / "approved.txt").read_text(encoding="utf-8") == "ok"

        # Deny mode: the tool is not executed and returns a structured error.
        def run_bash() -> None:
            result_holder["denied"] = tool_call(
                "mgiaudit_sandbox_bash", {"command": "touch denied.txt"}
            )

        worker = threading.Thread(target=run_bash)
        worker.start()
        pending = []
        for _ in range(100):
            time.sleep(0.05)
            raw_pending = _request(base, "/api/approvals/pending")[2]
            pending = json.loads(raw_pending.decode())["pending"]
            if pending:
                break
        assert pending and pending[0]["tool"] == "sandbox_bash"
        _request(
            base,
            "/api/approvals/resolve",
            method="POST",
            data=json.dumps({"id": pending[0]["id"], "decision": "deny"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        worker.join(timeout=5)
        assert not worker.is_alive()
        denied = result_holder["denied"]
        assert denied["isError"] is True
        assert "未执行" in denied["content"][0]["text"]
        assert not (sandbox_ws / "denied.txt").exists()

        # full mode: no approval prompt even for ask-gated tools.
        assert put_settings({"approval_mode": "full"})["approval_mode"] == "full"
        written = tool_call(
            "mgiaudit_sandbox_write", {"path": "full.txt", "content": "auto"}
        )
        assert written["isError"] is False
        assert (sandbox_ws / "full.txt").read_text(encoding="utf-8") == "auto"

        # Per-session permission overrides the global mode and readonly blocks
        # side-effecting tools before any approval prompt is created.
        with state.lock:
            state.session_approval_modes[session_id] = "readonly"
        readonly = tool_call(
            "mgiaudit_sandbox_write", {"path": "readonly.txt", "content": "no"}
        )
        assert readonly["isError"] is True
        assert "仅可查看" in readonly["content"][0]["text"]
        assert not (sandbox_ws / "readonly.txt").exists()
        put_settings({"approval_mode": "ask"})
        with state.lock:
            state.session_approval_modes[session_id] = "full"
        allowed = tool_call(
            "mgiaudit_sandbox_write", {"path": "session-full.txt", "content": "ok"}
        )
        assert allowed["isError"] is False
        assert (sandbox_ws / "session-full.txt").read_text(encoding="utf-8") == "ok"
        with state.lock:
            state.session_approval_modes.pop(session_id, None)
        put_settings({"approval_mode": "full"})

        # Model list endpoint: mock mode reports unavailable; configured mode
        # proxies /models using saved base URL and key.
        status, _h, raw = _request(base, "/api/llm/models")
        mock_answer = json.loads(raw.decode())
        assert status == 200 and mock_answer["ok"] is False
        put_settings(
            {
                "llm": {
                    "mock": False,
                    "base_url": "https://example.test/v1",
                    "model": "demo-model",
                    "api_key": "sk-test",
                }
            }
        )
        calls: list[tuple[str, str]] = []

        def fake_list(base_url: str, api_key: str, **_kwargs):
            calls.append((base_url, api_key))
            return ["demo-model", "demo-model-2"]

        monkeypatch.setattr(llm_client, "list_models", fake_list)
        status, _h, raw = _request(base, "/api/llm/models")
        models = json.loads(raw.decode())
        assert status == 200 and models["ok"] is True
        assert models["models"] == ["demo-model", "demo-model-2"]
        assert calls == [("https://example.test/v1", "sk-test")]
    finally:
        from mgiaudit.desktop import approvals as desktop_approvals

        desktop_approvals.clear()
        agent_sandbox.clear_session(session_id)


def test_mcp_sandbox_export_is_controlled_and_audited(desktop_server):
    from mgiaudit import agent_sandbox

    base, _state, workspace, _home = desktop_server
    workspace.mkdir(parents=True, exist_ok=True)
    session_id = "ses_desktop_export_test"

    def call(name: str, arguments: dict) -> dict:
        status, _h, raw = _request(
            base,
            "/api/mcp/tool",
            method="POST",
            data=json.dumps(
                {
                    "name": name,
                    "arguments": arguments,
                    "session_id": session_id,
                },
                ensure_ascii=False,
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200, raw.decode()
        return json.loads(raw.decode())

    try:
        written = call(
            "mgiaudit_sandbox_write",
            {"path": "out/统计.md", "content": "# 统计结果\n"},
        )
        assert written["isError"] is False, written

        exported = call(
            "mgiaudit_sandbox_export",
            {"path": "out/统计.md", "name": "统计结果.md"},
        )
        assert exported["isError"] is False, exported
        parsed = json.loads(exported["content"][0]["text"])
        assert parsed["name"] == "统计结果.md"
        assert parsed["overwritten"] is False
        assert (workspace / "统计结果.md").read_text(encoding="utf-8") == (
            "# 统计结果\n"
        )

        # Existing workspace files are not overwritten by default.
        call(
            "mgiaudit_sandbox_write",
            {"path": "out/统计.md", "content": "# changed\n"},
        )
        conflict = call(
            "mgiaudit_sandbox_export",
            {"path": "out/统计.md", "name": "统计结果.md"},
        )
        assert conflict["isError"] is True
        assert (workspace / "统计结果.md").read_text(encoding="utf-8") == (
            "# 统计结果\n"
        )

        # Path traversal target names and source paths are rejected.
        for bad_args in (
            {"path": "out/统计.md", "name": "../逃逸.md"},
            {"path": "out/统计.md", "name": ".hidden.md"},
            {"path": "../../etc/passwd", "name": "passwd.txt"},
        ):
            rejected = call("mgiaudit_sandbox_export", bad_args)
            assert rejected["isError"] is True, rejected
        assert not (workspace.parent / "逃逸.md").exists()

        # Export events are visible in the audit API.
        status, _h, raw = _request(base, "/api/audit?limit=100")
        events = json.loads(raw.decode())["events"]
        assert status == 200
        assert any(
            event.get("event") == "sandbox_export"
            and event.get("output_name") == "统计结果.md"
            for event in events
        )
    finally:
        agent_sandbox.clear_session(session_id)


def test_tools_disabled_does_not_send_image_attachments(desktop_server, monkeypatch):
    from mgiaudit.desktop import opencode_bridge as bridge

    base, state, workspace, _home = desktop_server
    state.daemon_info = {"url": base}
    state.settings["llm"].update({"mock": False, "model": "demo"})
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    sent: list[dict] = []

    monkeypatch.setattr(bridge, "client", lambda *a, **k: ("sdk://fake", "pw"))
    monkeypatch.setattr(
        bridge, "get_session", lambda *a, **k: {"id": "ses_img", "title": "图片"}
    )
    monkeypatch.setattr(bridge, "create_session", lambda *a, **k: "ses_img")
    monkeypatch.setattr(bridge, "apply_session_options", lambda *a, **k: None)

    def fake_send(base_url, password, sid, text, **kwargs):
        sent.append({"text": text, "files": kwargs.get("files") or []})
        return "msg_u1"

    monkeypatch.setattr(bridge, "send_prompt", fake_send)
    monkeypatch.setattr(bridge, "wait_session", lambda *a, **k: None)
    monkeypatch.setattr(
        bridge,
        "fetch_messages",
        lambda *a, **k: [
            {"id": "msg_u1", "type": "user", "text": "..."},
            {
                "id": "msg_a1",
                "type": "assistant",
                "content": [{"type": "text", "text": "done"}],
            },
        ],
    )
    monkeypatch.setattr(
        bridge,
        "extract_turn",
        lambda messages, prompt_message_id="": {
            "answer": "done",
            "tools": [],
            "trace": [],
        },
    )
    monkeypatch.setattr(bridge, "interrupt_session", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "delete_if_running", lambda *a, **k: None)

    result = desktop_app.agent_run(
        state,
        {
            "paths": ["pic.png"],
            "question": "看一下这张图",
            "tools_enabled": False,
        },
    )
    assert result["kind"] == "qa"
    assert sent and sent[0]["files"] == []
    assert "pic.png" in sent[0]["text"]
