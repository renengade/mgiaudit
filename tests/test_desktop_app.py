"""Tests for the Rune-style datamask desktop app (stdlib server + XLSX masking)."""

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

from datamask.desktop import app as desktop_app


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
    monkeypatch.setenv("DATAMASK_DESKTOP_HOME", str(home))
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


def test_static_assets_and_bootstrap(desktop_server):
    base, _state, workspace = desktop_server
    status, headers, html = _request(base, "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    text = html.decode("utf-8")
    assert "datamask" in text
    assert "新建任务" in text
    assert "文件与下载" in text
    assert "/assets/app.css" in text and "/assets/app.js" in text

    status, _headers, css = _request(base, "/assets/app.css")
    assert status == 200
    assert b"--bg-dim: #21282d" in css and b"--bg0: #2d353b" in css
    status, _headers, js = _request(base, "/assets/app.js")
    assert status == 200 and b"/api/inspect" in js
    status, _headers, _body = _request(base, "/assets/../app.py")
    assert status == 404

    status, _headers, raw = _request(base, "/api/bootstrap")
    assert status == 200
    boot = json.loads(raw.decode("utf-8"))
    assert boot["app"]["name"] == "datamask"
    assert boot["app"]["supported"] == [".xlsx", ".xls", ".docx", ".pdf"]
    assert boot["settings"]["workspace_dir"] == str(workspace)
    assert boot["settings"]["workspace"]["downloads"] == str(workspace / "downloads")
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
    assert cols["金额"]["family"] == "numeric"
    assert cols["日期"]["family"] == "datetime"
    assert cols["金额"]["allowed"] == ["keep", "affine", "scale", "token"]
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
    assert workbook.sheetnames == ["明细", "脱敏策略", "脱敏后结构"]
    values = list(workbook["明细"].iter_rows(values_only=True))
    workbook.close()
    assert values[0] == ("姓名", "手机号", "部门", "金额", "日期", "备注")
    flat = [str(cell) for row in values[1:] for cell in row]
    assert "张三" not in flat and "13800138000" not in flat
    assert any("⟦T:" in cell for cell in flat)
    assert 100.0 not in [cell for cell in values[1]], (
        "scale-masked amount should differ"
    )
    # Saved run lives in the isolated workspace runs dir with vault + metadata.
    run_dir = tmp_path / "runs" / payload["run_id"]
    assert (run_dir / "masked.xlsx").is_file()
    assert (run_dir / "vault.enc").is_file()
    assert (run_dir / "meta.json").is_file()
    assert (tmp_path / "downloads" / "员工数据_脱敏.xlsx").is_file()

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
    assert workbook.sheetnames == ["第二表", "脱敏策略", "脱敏后结构"]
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


def test_browser_launch_helpers(monkeypatch):
    command = desktop_app.browser_command("/opt/chrome", "http://127.0.0.1:9000/")
    assert command[0] == "/opt/chrome"
    assert "--app=http://127.0.0.1:9000/" in command
    assert "--disable-sync" in command
    assert any(arg.startswith("--window-size=") for arg in command)

    calls = {}

    class Dummy:
        pass

    def fake_popen(cmd, **kwargs):
        calls["cmd"] = cmd
        calls["kwargs"] = kwargs
        return Dummy()

    monkeypatch.setattr(desktop_app, "browser_candidates", lambda: ["/fake/chrome"])
    monkeypatch.setattr(desktop_app.subprocess, "Popen", fake_popen)
    assert desktop_app.open_desktop_window("http://127.0.0.1:9000/") is True
    assert calls["cmd"][0] == "/fake/chrome"
    assert "--app=http://127.0.0.1:9000/" in calls["cmd"]

    # Fallback to the system browser when no Chromium app window can start.
    fallback = {}

    def failing_popen(cmd, **kwargs):
        raise OSError("not available")

    monkeypatch.setattr(desktop_app.subprocess, "Popen", failing_popen)
    monkeypatch.setattr(
        desktop_app.webbrowser,
        "open",
        lambda url: fallback.setdefault("url", url) is not None,
    )
    assert desktop_app.open_desktop_window("http://127.0.0.1:9000/") is True
    assert fallback["url"] == "http://127.0.0.1:9000/"

    parser = desktop_app.build_parser()
    args = parser.parse_args(
        ["--no-window", "--port", "9123", "--config", "config.yaml"]
    )
    assert args.no_window is True and args.port == 9123 and args.config == "config.yaml"
