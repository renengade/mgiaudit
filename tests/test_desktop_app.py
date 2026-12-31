"""Tests for the mgiaudit desktop/web app (stdlib server + XLSX masking)."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from mgiaudit.desktop import app as desktop_app


def _xlsx_bytes() -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame(
            {
                "姓名": ["张三", "李四", "王五"],
                "手机号": ["13800138000", "13900139000", "13700137000"],
                "部门": ["销售部", "技术部", "销售部"],
                "金额": [100.0, 250.5, 300.0],
                "日期": pd.to_datetime(["2025-01-03", "2025-01-08", "2025-01-12"]),
                "备注": ["联系 13800138000", "正常", "跟进"],
            }
        ).to_excel(writer, sheet_name="明细", index=False)
        pd.DataFrame(
            {
                "姓名": ["赵六", "钱七"],
                "金额": [10.0, 20.0],
            }
        ).to_excel(writer, sheet_name="第二表", index=False)
    return buffer.getvalue()


def _request(base, path, *, method="GET", data=None, headers=None):
    request = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers=headers or {},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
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
                "llm": {"mock": True},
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
        yield base, state, workspace
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _inspect(base, filename="sample.xlsx", data=None):
    body = _xlsx_bytes() if data is None else data
    status, _headers, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=body,
        headers={
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote(filename),
        },
    )
    return status, json.loads(raw.decode("utf-8"))


def test_wps_cors_token_and_end_to_end_upload(desktop_server):
    base, state, _tmp = desktop_server
    token = state.wps_token
    assert token

    # Preflight from a file:// origin (WPS add-in page) succeeds.
    status, headers, _raw = _request(
        base,
        "/api/health",
        method="OPTIONS",
        headers={
            "Origin": "null",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-mgi-wps-token",
        },
    )
    assert status == 204
    assert headers.get("Access-Control-Allow-Origin") == "null"
    assert "X-MGI-WPS-Token" in headers.get("Access-Control-Allow-Headers", "")

    # Cross-origin call without the token is rejected and not readable.
    status, headers, _raw = _request(base, "/api/health", headers={"Origin": "null"})
    assert status == 403
    assert "Access-Control-Allow-Origin" not in headers

    wps_headers = {"Origin": "null", "X-MGI-WPS-Token": token}
    status, headers, raw = _request(base, "/api/health", headers=wps_headers)
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") == "null"
    assert json.loads(raw)["ok"] is True

    status, headers, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=_xlsx_bytes(),
        headers={
            **wps_headers,
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("WPS样本.xlsx"),
        },
    )
    assert status == 200
    inspected = json.loads(raw)
    assert inspected["filename"] == "WPS样本.xlsx"

    status, _headers, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=json.dumps(
            {"file_id": inspected["file_id"], "states": inspected["states"]}
        ).encode("utf-8"),
        headers={**wps_headers, "Content-Type": "application/json"},
    )
    assert status == 200
    masked = json.loads(raw)
    assert masked["run_id"]
    status, _headers, masked_bytes = _request(
        base, masked["download_url"], headers=wps_headers
    )
    assert status == 200 and masked_bytes[:2] == b"PK"

    status, _headers, raw = _request(
        base,
        "/api/restore/processed/resolve-masked",
        method="POST",
        data=masked_bytes,
        headers={
            **wps_headers,
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("WPS样本_masked.xlsx"),
        },
    )
    assert status == 200
    resolved = json.loads(raw)
    assert resolved["run_id"] == masked["run_id"]
    assert resolved["source_filename"] == "WPS样本.xlsx"

    status, _headers, raw = _request(
        base,
        "/api/restore/run",
        method="POST",
        data=json.dumps({"run_id": masked["run_id"]}).encode("utf-8"),
        headers={**wps_headers, "Content-Type": "application/json"},
    )
    assert status == 200
    restored = json.loads(raw)
    status, _headers, raw = _request(
        base, restored["download_url"], headers=wps_headers
    )
    assert status == 200 and raw[:2] == b"PK"


def test_bootstrap_api_and_web_assets(desktop_server):
    base, _state, workspace = desktop_server
    status, _headers, body = _request(base, "/")
    assert status == 200 and b"<title>MGI Audit" in body
    for path in ("/assets/app.css", "/assets/app.js", "/favicon.ico"):
        status, _headers, _body = _request(base, path)
        assert status == 404

    status, _headers, raw = _request(base, "/api/bootstrap")
    assert status == 200
    boot = json.loads(raw.decode("utf-8"))
    assert boot["app"]["name"] == "mgiaudit"
    assert boot["app"]["supported"] == [".xlsx", ".xls", ".docx", ".pdf"]
    assert boot["settings"]["workspace_dir"] == str(workspace)
    assert boot["settings"]["workspace"]["root"] == str(workspace.resolve())
    assert "downloads" not in boot["settings"]["workspace"]
    assert "uploads" not in boot["settings"]["workspace"]
    assert Path(boot["settings"]["workspace"]["data"]).is_dir()
    assert not (workspace / "downloads").exists()
    assert not (workspace / "uploads").exists()
    assert boot["settings"]["llm"]["mock"] is True
    assert len(boot["commands"]) >= 8
    assert [item["value"] for item in boot["kind_options"]] == [
        "token",
        "text_redact",
        "affine",
        "scale",
        "date_shift",
        "keep",
    ]
    assert boot["runs"] == []


def test_inspect_rejects_non_xlsx_and_invalid_files(desktop_server):
    base, _state, _tmp = desktop_server
    status, payload = _inspect(base, filename="notes.txt", data=b"hello")
    assert status == 400
    assert ".xlsx" in payload["error"]

    status, payload = _inspect(base, filename="broken.xlsx", data=b"not-an-excel")
    assert status == 400
    assert "无法读取" in payload["error"]

    status, payload = _inspect(base, filename="empty.xlsx", data=b"")
    assert status == 400
    assert "为空" in payload["error"]


def test_inspect_returns_sheets_columns_samples_and_states(desktop_server):
    base, _state, _tmp = desktop_server
    status, payload = _inspect(base, filename="员工数据.xlsx")
    assert status == 200
    assert payload["filename"] == "员工数据.xlsx"
    assert payload["output_name"] == "员工数据_masked.xlsx"
    assert payload["file_id"]
    assert [s["sheet"] for s in payload["sheets"]] == ["明细", "第二表"]
    first = payload["sheets"][0]
    assert first["rows"] == 3 and first["cols"] == 6
    cols = {c["name"]: c for c in first["columns"]}
    assert cols["姓名"]["sample"] == "张三"
    assert cols["姓名"]["family"] == "text"
    assert cols["姓名"]["masked_samples"]["keep"] == "张三"
    assert cols["姓名"]["masked_samples"]["token"].startswith("⟦T:")
    assert cols["姓名"]["masked_samples"]["text_redact"] == "张三"
    assert cols["备注"]["masked_samples"]["text_redact"].startswith("联系 ⟦T:")
    assert cols["金额"]["family"] == "numeric"
    assert cols["日期"]["family"] == "datetime"
    assert cols["金额"]["allowed"] == ["keep", "affine", "scale", "token"]
    assert cols["金额"]["masked_samples"]["keep"] == "100.0"
    assert cols["金额"]["masked_samples"]["scale"] != "100.0"
    assert cols["金额"]["masked_samples"]["affine"] != "100.0"
    assert cols["日期"]["masked_samples"]["date_shift"] != cols["日期"]["sample"]
    assert payload["states"]["明细"]["姓名"]["kind"] == "token"
    assert payload["states"]["明细"]["日期"]["kind"] == "date_shift"
    assert payload["states"]["明细"]["金额"]["kind"] == "keep"
    assert payload["counts"]["token"] >= 3


def test_mask_generates_masked_workbook_download_and_history(desktop_server):
    base, _state, tmp_path = desktop_server
    status, inspected = _inspect(base, filename="员工数据.xlsx")
    assert status == 200
    states = inspected["states"]
    states["明细"]["金额"]["kind"] = "scale"
    body = json.dumps(
        {
            "file_id": inspected["file_id"],
            "selected_sheets": ["明细"],
            "states": states,
            "output_name": "员工数据_脱敏.xlsx",
        },
        ensure_ascii=False,
    ).encode("utf-8")
    status, _headers, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    payload = json.loads(raw.decode("utf-8"))
    assert status == 200, payload
    assert payload["output_name"] == "员工数据_脱敏.xlsx"
    assert payload["run_id"]
    assert payload["restore_available"] is True
    assert payload["summary"]["token"] >= 3
    assert payload["summary"]["scale"] == 1
    assert [row["column"] for row in payload["policy_rows"]] == [
        "姓名",
        "手机号",
        "部门",
        "金额",
        "日期",
        "备注",
    ]
    assert "明细" in payload["previews"]
    assert payload["previews"]["明细"]["columns"][0] == "姓名"
    assert payload["download_url"] == f"/api/runs/{payload['run_id']}/download"

    status, headers, downloaded = _request(base, payload["download_url"])
    assert status == 200
    assert headers["Content-Type"].startswith(desktop_app.XLSX_MIME)
    assert "filename*=UTF-8''" in headers["Content-Disposition"]
    workbook = openpyxl.load_workbook(io.BytesIO(downloaded), read_only=True)
    assert workbook.sheetnames == ["明细"]
    values = list(workbook["明细"].iter_rows(values_only=True))
    workbook.close()
    assert values[0] == ("姓名", "手机号", "部门", "金额", "日期", "备注")
    flat = [str(cell) for row in values[1:] for cell in row]
    assert "张三" not in flat and "13800138000" not in flat
    assert any("⟦T:" in cell for cell in flat)
    assert 100.0 not in [cell for cell in values[1]], (
        "scale-masked amount should differ"
    )
    # Saved run keeps only vault + metadata in app-data runs dir; the single
    # masked output lives directly in the workspace root.
    run_dir = _state.layout["runs"] / payload["run_id"]
    assert not (run_dir / "masked.xlsx").exists()
    assert (run_dir / "vault.enc").is_file()
    assert (run_dir / "meta.json").is_file()
    assert (tmp_path / "员工数据_脱敏.xlsx").is_file()
    assert payload["saved_path"] == "员工数据_脱敏.xlsx"
    assert not (tmp_path / "downloads").exists()

    # History listing + detail + download.
    status, _headers, raw = _request(base, "/api/runs")
    runs = json.loads(raw.decode("utf-8"))["runs"]
    assert [run["id"] for run in runs] == [payload["run_id"]]
    assert runs[0]["masked_filename"] == "员工数据_脱敏.xlsx"

    status, _headers, raw = _request(base, f"/api/runs/{payload['run_id']}")
    detail = json.loads(raw.decode("utf-8"))
    assert status == 200
    assert detail["run"]["id"] == payload["run_id"]
    assert detail["previews"]["明细"]["columns"][0] == "姓名"
    assert len(detail["policy_rows"]) == 6
    assert "meta" in detail and detail["meta"]["sheet_map"] == {"明细": "明细"}

    status, _headers, again = _request(base, f"/api/runs/{payload['run_id']}/download")
    assert status == 200 and again == downloaded


def test_mask_validates_inputs_and_blocks_bad_requests(desktop_server):
    base, _state, _tmp = desktop_server
    status, inspected = _inspect(base)
    assert status == 200
    file_id = inspected["file_id"]
    states = inspected["states"]

    def post_mask(payload):
        raw = _request(
            base,
            "/api/mask",
            method="POST",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        return raw[0], json.loads(raw[2].decode("utf-8"))

    status, payload = post_mask(
        {
            "file_id": "missing",
            "selected_sheets": ["明细"],
            "states": states,
            "output_name": "x_masked.xlsx",
        }
    )
    assert status == 400 and "过期" in payload["error"]

    status, payload = post_mask(
        {
            "file_id": file_id,
            "selected_sheets": [],
            "states": states,
            "output_name": "x_masked.xlsx",
        }
    )
    assert status == 400 and "至少选择一个工作表" in payload["error"]

    status, payload = post_mask(
        {
            "file_id": file_id,
            "selected_sheets": ["明细"],
            "states": states,
            "output_name": "../escape.xlsx",
        }
    )
    assert status == 400 and "路径分隔符" in payload["error"]

    bad_states = json.loads(json.dumps(states))
    bad_states["明细"]["姓名"]["kind"] = "not-a-kind"
    status, payload = post_mask(
        {
            "file_id": file_id,
            "selected_sheets": ["明细"],
            "states": bad_states,
            "output_name": "x_masked.xlsx",
        }
    )
    assert status == 400 and "不支持的脱敏策略" in payload["error"]

    bad_states2 = json.loads(json.dumps(states))
    bad_states2["明细"]["姓名"]["kind"] = "affine"
    status, payload = post_mask(
        {
            "file_id": file_id,
            "selected_sheets": ["明细"],
            "states": bad_states2,
            "output_name": "x_masked.xlsx",
        }
    )
    assert status == 400 and "仅适用于数值列" in payload["error"]


def test_mask_supports_selected_sheets_and_custom_output_name(desktop_server):
    base, _state, _tmp = desktop_server
    status, inspected = _inspect(base, filename="多表.xlsx")
    assert status == 200
    payload = {
        "file_id": inspected["file_id"],
        "selected_sheets": ["第二表"],
        "states": inspected["states"],
        "output_name": "只脱敏第二表.xlsx",
    }
    status, _headers, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    result = json.loads(raw.decode("utf-8"))
    assert status == 200, result
    assert result["output_name"] == "只脱敏第二表.xlsx"
    assert {row["sheet"] for row in result["policy_rows"]} == {"第二表"}
    status, _headers, downloaded = _request(base, result["download_url"])
    workbook = openpyxl.load_workbook(io.BytesIO(downloaded), read_only=True)
    assert workbook.sheetnames == ["第二表"]
    workbook.close()


def test_run_routes_handle_traversal_and_missing_runs(desktop_server):
    base, _state, _tmp = desktop_server
    status, _headers, raw = _request(base, "/api/runs/does-not-exist")
    assert status == 404 and "不存在" in json.loads(raw.decode("utf-8"))["error"]
    status, _headers, raw = _request(base, "/api/runs/does-not-exist/download")
    assert status == 404
    status, _headers, raw = _request(base, "/api/runs/..%2F..%2Fetc/download")
    assert status == 404
    status, _headers, raw = _request(base, "/api/nope")
    assert status == 404
    status, _headers, raw = _request(
        base,
        "/api/mask",
        method="POST",
        data=b"not json",
        headers={"Content-Type": "application/json"},
    )
    assert status == 400
    status, _headers, raw = _request(
        base,
        "/api/inspect",
        method="POST",
        data=_xlsx_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert status == 400 and "文件名" in json.loads(raw.decode("utf-8"))["error"]


def test_desktop_parser_has_no_web_launcher_options():
    parser = desktop_app.build_parser()
    args = parser.parse_args(
        ["--no-window", "--port", "9123", "--config", "config.yaml"]
    )
    assert args.no_window is True and args.port == 9123 and args.config == "config.yaml"
    option_strings = {
        opt for action in parser._actions for opt in action.option_strings
    }
    assert "--default-browser" not in option_strings


def test_job_pause_resume_cancel_and_control_api(desktop_server):
    import threading
    import time

    from mgiaudit.desktop import jobs as desktop_jobs

    base, _state, _workspace = desktop_server
    entered = threading.Event()
    outcome: dict[str, str] = {}

    def worker():
        with desktop_jobs.job_scope("job-test", "测试任务"):
            entered.set()
            try:
                for _ in range(100):
                    desktop_jobs.checkpoint()
                    time.sleep(0.01)
                outcome["result"] = "done"
            except desktop_jobs.JobCancelled:
                outcome["result"] = "cancelled"

    thread = threading.Thread(target=worker)
    thread.start()
    assert entered.wait(2)

    def control(action):
        body = json.dumps({"job_id": "job-test", "action": action}).encode("utf-8")
        status, _headers, raw = _request(
            base,
            "/api/job/control",
            method="POST",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        return status, json.loads(raw.decode("utf-8"))

    status, payload = control("pause")
    assert status == 200 and payload["ok"] is True and payload["paused"] is True
    time.sleep(0.15)
    assert "result" not in outcome
    status, payload = control("resume")
    assert status == 200 and payload["paused"] is False
    status, payload = control("cancel")
    assert status == 200 and payload["cancelled"] is True
    thread.join(timeout=3)
    assert outcome.get("result") == "cancelled"
    status, _headers, raw = _request(base, "/api/health")
    assert status == 200 and json.loads(raw.decode("utf-8")).get("jobs") is True


def test_upload_cache_respects_total_byte_cap(desktop_server, monkeypatch):
    _base, state, _workspace = desktop_server
    monkeypatch.setattr(desktop_app, "MAX_UPLOAD_CACHE_BYTES", 10)
    with state.lock:
        state.uploads.clear()
        state.upload_order.clear()
        state.upload_bytes = 0
    desktop_app._remember_upload(state, "a", {"data": b"123456"})
    desktop_app._remember_upload(state, "b", {"data": b"abcdef"})
    assert "a" not in state.uploads
    assert "b" in state.uploads
    assert state.upload_bytes == 6
    with state.lock:
        state.uploads.clear()
        state.upload_order.clear()
        state.upload_bytes = 0


def test_workspace_upload_same_name_concurrently_keeps_both(desktop_server):
    _base, state, workspace = desktop_server
    results: list[str] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(2)

    def upload(data: bytes) -> None:
        try:
            barrier.wait(timeout=5)
            results.append(desktop_app._import_workspace_file(state, data, "same.txt"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=upload, args=(b"first",)),
        threading.Thread(target=upload, args=(b"second",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert len(set(results)) == 2
    contents = {(workspace / name).read_bytes() for name in results}
    assert contents == {b"first", b"second"}


def test_cancel_is_honored_inside_mask_workbook(desktop_server, tmp_path):
    from mgiaudit import mask_flow
    from mgiaudit.desktop import jobs as desktop_jobs

    _base, _state, _workspace = desktop_server
    source = tmp_path / "sheet.xlsx"
    source.write_bytes(_xlsx_bytes())
    out = tmp_path / "out.xlsx"
    cfg = {"masking": {"columns": {}}}
    with pytest.raises(desktop_jobs.JobCancelled):
        with desktop_jobs.job_scope("cancel-checkpoint-test", "test") as job:
            job.cancel()
            mask_flow.mask_workbook(source, cfg, None, out)
    assert not out.exists()


def test_native_windows_folder_picker_protocol(monkeypatch):
    from mgiaudit.desktop import app as desktop_app

    class Proc:
        def __init__(self, returncode=0, stdout=b""):
            self.returncode = returncode
            self.stdout = stdout

    monkeypatch.setattr(desktop_app, "_windows_powershell", lambda: "powershell.exe")
    selected = "C:\\Users\\测试\\Documents\\mgiaudit"
    monkeypatch.setattr(
        desktop_app.subprocess,
        "run",
        lambda *args, **kwargs: Proc(stdout=selected.encode("utf-8")),
    )
    result = desktop_app._pick_windows_directory("")
    assert result["native"] is True
    assert result["cancelled"] is False
    assert result["path"] == selected

    monkeypatch.setattr(
        desktop_app.subprocess,
        "run",
        lambda *args, **kwargs: Proc(stdout=b""),
    )
    cancelled = desktop_app._pick_windows_directory("")
    assert cancelled["native"] is True and cancelled["cancelled"] is True

    monkeypatch.setattr(
        desktop_app.subprocess,
        "run",
        lambda *args, **kwargs: Proc(returncode=1),
    )
    failed = desktop_app._pick_windows_directory("")
    assert failed["native"] is False and failed["available"] is False

    monkeypatch.setenv("MGIAUDIT_DISABLE_NATIVE_FOLDER_PICKER", "1")
    fallback = desktop_app.pick_workspace_directory(None)
    assert fallback["native"] is False and fallback["available"] is False
