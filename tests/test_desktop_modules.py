"""Tests for desktop modules: restore, documents, policy, audit, agent, settings."""

from __future__ import annotations

import io
import json
import threading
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
    assert restored["saved_path"].startswith("downloads/")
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
    assert info["upload_path"].startswith("uploads/")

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
    assert (workspace / masked["saved_path"]).is_file()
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
    assert (workspace / "gui_policy.yaml").is_file()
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
                "llm": {
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-test-secret",
                    "mode": "direct",
                    "mock": False,
                },
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    updated = json.loads(raw.decode())["settings"]
    assert status == 200, updated
    assert updated["workspace_dir"] == str(workspace2)
    assert updated["close_behavior"] == "quit"
    assert updated["llm"]["has_api_key"] is True
    assert "api_key" not in updated["llm"]
    assert updated["llm"]["model"] == "deepseek-chat"
    saved = json.loads((home / "settings.json").read_text(encoding="utf-8"))
    assert saved["llm"]["api_key"] == "sk-test-secret"
    assert saved["close_behavior"] == "quit"
    assert (workspace2 / "runs").is_dir() and (workspace2 / "downloads").is_dir()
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
        and (workspace2 / "runs" / masked["run_id"] / "vault.enc").is_file()
    )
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
    status, _h, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("上传样本.xlsx"),
        },
    )
    uploaded = json.loads(raw.decode())
    assert status == 200 and uploaded["path"].startswith("uploads/")
    assert (workspace / uploaded["path"]).is_file()

    status, _h, raw = _request(
        base, "/api/workspace/files?" + urllib.parse.urlencode({"q": "样本"})
    )
    listing = json.loads(raw.decode())
    assert status == 200
    assert any(
        item["path"] == uploaded["path"] and item["kind"] == "upload"
        for item in listing["files"]
    )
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
    assert status == 200 and body == _xlsx_bytes()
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
            },
            ensure_ascii=False,
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    result = json.loads(raw.decode())
    assert status == 200, result
    assert result["masked"]["run_id"]
    assert result["masked"]["saved_path"].startswith("downloads/")
    assert (workspace / result["masked"]["saved_path"]).is_file()
    analysis = result["analysis"]
    assert analysis["mode"] == "code" and analysis["provider"] == "mock"
    assert analysis["narratives"]
    assert analysis["result_preview"]["columns"]
    assert analysis["report_path"].startswith("downloads/")
    assert (workspace / analysis["report_path"]).is_file()
    assert not any(
        "⟦T:" in str(cell) for row in analysis["result_preview"]["rows"] for cell in row
    )

    status, _h, raw = _request(base, "/api/workspace/files")
    files = json.loads(raw.decode())["files"]
    assert any(item["kind"] == "masked" for item in files)
    assert any(item["kind"] == "report" for item in files)

    status, _h, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps({"paths": [], "question": "q", "mock": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 400


def test_settings_module_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(tmp_path / "home"))
    settings = desktop_settings.load_settings()
    assert settings["close_behavior"] == "background"
    assert settings["llm"]["mode"] == "code"
    settings["close_behavior"] = "quit"
    settings["llm"]["api_key"] = "sk-secret"
    settings["llm"]["model"] = "deepseek-chat"
    saved = desktop_settings.save_settings(settings)
    loaded = desktop_settings.load_settings()
    assert loaded["close_behavior"] == "quit"
    assert loaded["llm"]["api_key"] == "sk-secret"
    public = desktop_settings.public_settings(saved)
    assert public["llm"]["has_api_key"] is True and "api_key" not in public["llm"]
    assert oct((tmp_path / "home" / "settings.json").stat().st_mode & 0o777) == "0o600"
    workspace = tmp_path / "ws"
    path = desktop_settings.validate_workspace(str(workspace))
    assert path == workspace.resolve()
    layout = desktop_settings.apply_workspace({"workspace_dir": str(workspace)})
    assert layout["downloads"] == workspace.resolve() / "downloads"
    assert layout["uploads"].is_dir() and layout["keys"].is_dir()
