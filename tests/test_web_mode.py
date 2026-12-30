"""Tests for browser web mode: static SPA, auth, CORS, and deployment guards."""

from __future__ import annotations

import http.client
import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import openpyxl
import pytest

from mgiaudit.desktop import app as desktop_app


def _request(base, path, *, method="GET", data=None, headers=None):
    request = urllib.request.Request(
        base + path, data=data, method=method, headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


@pytest.fixture()
def web_server(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    (home / "settings.json").write_text(
        json.dumps(
            {
                "workspace_dir": str(tmp_path / "old-workspace"),
                "llm": {"mock": True},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    monkeypatch.setenv("MGIAUDIT_WEB_MODE", "1")
    monkeypatch.setenv("MGIAUDIT_WEB_WORKSPACE", str(workspace))
    monkeypatch.setenv("MGIAUDIT_WEB_AUTH", "1")
    monkeypatch.setenv("MGIAUDIT_WEB_PASSWORD", "test-password")
    monkeypatch.setenv("MGIAUDIT_WEB_SECRET", "unit-test-web-secret")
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


def _login(base, password="test-password"):
    status, headers, raw = _request(
        base,
        "/api/auth/login",
        method="POST",
        data=json.dumps({"password": password}).encode(),
        headers={"Content-Type": "application/json"},
    )
    cookie = ""
    for key, value in headers.items():
        if key.lower() == "set-cookie":
            cookie = value.split(";", 1)[0]
            break
    return status, cookie, raw


def test_web_static_assets_and_auth_gate(web_server):
    base, state, workspace = web_server
    assert state.web_mode is True
    assert state.layout["root"] == workspace.resolve()

    status, headers, raw = _request(base, "/")
    assert status == 200
    assert b"<title>MGI Audit" in raw
    assert "login-screen" not in raw.decode()
    assert "job-bar" not in raw.decode()
    assert "/app.js" in raw.decode()
    assert "text/html" in headers.get("Content-Type", "")
    assert headers.get("X-Frame-Options") == "DENY"
    assert "script-src 'self'" in headers.get("Content-Security-Policy", "")

    status, _headers, raw = _request(base, "/app.js")
    assert status == 200 and b"sendChat" in raw
    status, _headers, raw = _request(base, "/styles.css")
    assert status == 200 and b"--bg:" in raw
    status, _headers, raw = _request(base, "/wordmark.js")
    assert status == 200 and b"MGIWordmark" in raw
    status, _headers, raw = _request(base, "/favicon.svg")
    assert status == 200 and raw.startswith(b"<svg")
    status, logo_headers, raw = _request(base, "/brand-logo.png")
    assert status == 200 and raw.startswith(b"\x89PNG\r\n\x1a\n")
    assert "image/png" in logo_headers.get("Content-Type", "")

    status, _headers, raw = _request(base, "/api/auth/status")
    assert status == 200
    status_payload = json.loads(raw)
    assert status_payload["auth_required"] is True
    assert status_payload["authenticated"] is False
    assert status_payload["web_mode"] is True

    # Health is public; all data APIs require the session cookie.
    status, _headers, _raw = _request(base, "/api/health")
    assert status == 200
    status, _headers, _raw = _request(base, "/api/bootstrap")
    assert status == 401
    status, _headers, _raw = _request(base, "/api/settings")
    assert status == 401
    status, _headers, _raw = _request(
        base, "/api/workspace/upload", method="POST", data=b"abc"
    )
    assert status == 401

    # Wrong password and tampered cookie are rejected.
    status, cookie, _raw = _login(base, "wrong")
    assert status == 401 and cookie == ""

    status, headers, raw = _request(
        base,
        "/api/auth/login",
        method="POST",
        data=json.dumps({"password": "test-password"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 200 and raw
    set_cookie = headers.get("Set-Cookie", "")
    assert set_cookie.startswith("mgiaudit_session=")
    assert "HttpOnly" in set_cookie and "SameSite=Lax" in set_cookie
    cookie = set_cookie.split(";", 1)[0]

    headers = {"Cookie": cookie}
    status, _headers, raw = _request(base, "/api/auth/status", headers=headers)
    assert status == 200 and json.loads(raw)["authenticated"] is True
    status, _headers, raw = _request(base, "/api/bootstrap", headers=headers)
    assert status == 200
    boot = json.loads(raw)
    assert boot["settings"]["web_mode"] is True
    assert boot["settings"]["workspace"]["root"] == str(workspace.resolve())

    tampered = cookie[:-2] + ("00" if cookie[-2:] != "00" else "11")
    status, _headers, _raw = _request(
        base, "/api/bootstrap", headers={"Cookie": tampered}
    )
    assert status == 401

    # Internal MCP callback token bypasses browser auth only on /api/mcp/tool.
    status, _headers, _raw = _request(
        base,
        "/api/mcp/tool",
        method="POST",
        data=json.dumps({"name": "list_datasets", "arguments": {}}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert status == 401
    status, _headers, raw = _request(
        base,
        "/api/mcp/tool",
        method="POST",
        data=json.dumps({"name": "list_datasets", "arguments": {}}).encode(),
        headers={
            "Content-Type": "application/json",
            "X-MGI-MCP-Token": state.internal_token,
        },
    )
    assert status == 200
    status, _headers, _raw = _request(
        base,
        "/api/bootstrap",
        headers={"X-MGI-MCP-Token": state.internal_token},
    )
    assert status == 401

    # Authenticated browser calls can run the agent in mock mode and use the
    # persisted session flow.
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {"question": "介绍一下 mgiaudit", "paths": [], "mock": True}
        ).encode(),
        headers={"Cookie": cookie, "Origin": base, "Content-Type": "application/json"},
    )
    assert status == 200, raw.decode()
    assert json.loads(raw)["kind"] == "qa"

    # Logout clears the cookie and subsequent access is rejected.
    status, headers, _raw = _request(
        base,
        "/api/auth/logout",
        method="POST",
        data=b"{}",
        headers={"Content-Type": "application/json"},
    )
    assert status == 200
    assert "Max-Age=0" in headers.get("Set-Cookie", "")


def test_web_cors_csrf_and_desktop_endpoint_guards(web_server):
    base, _state, workspace = web_server
    status, cookie, _raw = _login(base)
    assert status == 200
    headers = {"Cookie": cookie, "Content-Type": "application/json"}

    # Same-origin browser POST succeeds.
    status, _headers, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=b"hello",
        headers={
            "Cookie": cookie,
            "Origin": base,
            "Content-Type": "application/octet-stream",
            "X-Filename": "web-note.txt",
        },
    )
    assert status == 200, raw.decode()
    assert (workspace / "web-note.txt").read_text(encoding="utf-8") == "hello"

    # Cross-origin POST from an unrelated site is rejected.
    status, _headers, _raw = _request(
        base,
        "/api/workspace/delete",
        method="POST",
        data=json.dumps({"path": "web-note.txt"}).encode(),
        headers={**headers, "Origin": "https://evil.example"},
    )
    assert status == 403

    # Desktop-only endpoints are disabled in web mode.
    status, _headers, raw = _request(
        base, "/api/shutdown", method="POST", data=b"{}", headers=headers
    )
    assert status == 403 and "Web" in json.loads(raw)["error"]
    status, _headers, raw = _request(
        base,
        "/api/workspace/reveal",
        method="POST",
        data=json.dumps({"path": "web-note.txt"}).encode(),
        headers=headers,
    )
    assert status == 403

    # The workspace directory can be changed from the web UI.
    other = workspace / "other"
    status, _headers, raw = _request(
        base,
        "/api/settings",
        method="PUT",
        data=json.dumps({"workspace_dir": str(other)}).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    assert json.loads(raw)["settings"]["workspace"]["root"] == str(other.resolve())

    sub = other / "sub"
    sub.mkdir()
    status, _headers, raw = _request(
        base,
        "/api/workspace/browse?path=" + urllib.parse.quote(str(other)),
        headers={"Cookie": cookie},
    )
    assert status == 200, raw.decode()
    browse = json.loads(raw)
    assert browse["path"] == str(other.resolve())
    assert any(item["name"] == "sub" for item in browse["dirs"])
    assert any(item["label"] == "主目录" for item in browse["shortcuts"])

    # Static assets stay readable without a session; unknown paths do not
    # expose the repository.
    status, _headers, _raw = _request(base, "/../pyproject.toml")
    assert status == 404


def test_web_mode_defaults_to_personal_no_login(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    (home / "settings.json").write_text(
        json.dumps({"workspace_dir": str(workspace), "llm": {"mock": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    monkeypatch.setenv("MGIAUDIT_WEB_MODE", "1")
    monkeypatch.setenv("MGIAUDIT_WEB_WORKSPACE", str(workspace))
    # Even a leftover password does not turn on a login page unless auth is
    # explicitly enabled for a shared deployment.
    monkeypatch.setenv("MGIAUDIT_WEB_PASSWORD", "leftover-password")
    monkeypatch.delenv("MGIAUDIT_WEB_AUTH", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_TOKEN", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_AUTH_DISABLED", raising=False)
    server, _state = desktop_app.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, _headers, raw = _request(base, "/api/auth/status")
        assert status == 200
        assert json.loads(raw)["auth_required"] is False
        status, _headers, _raw = _request(base, "/api/bootstrap")
        assert status == 200
        status, _headers, raw = _request(
            base, "/api/sessions/new", method="POST", data=b"{}"
        )
        assert status == 200
        assert json.loads(raw)["session"]["id"].startswith("ses_")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _web_docx_bytes() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("A公司与张三签订合作协议，联系电话 13800138000。")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _web_pdf_bytes() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "ACorp signed 13800138000",
        fontname="helv",
        fontsize=12,
    )
    data = doc.tobytes()
    doc.close()
    return data


def _web_docx_text(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    return "\n".join(paragraph.text for paragraph in doc.paragraphs)


def _web_xlsx_bytes() -> bytes:
    workbook = openpyxl.Workbook()
    detail = workbook.active
    detail.title = "明细"
    detail.append(["姓名", "部门", "金额", "日期"])
    detail.append(["张三", "销售部", 100.0, "2025-01-03"])
    detail.append(["李四", "技术部", 250.5, "2025-01-08"])
    notes = workbook.create_sheet("备注")
    notes.append(["备注"])
    notes.append(["仅内部可见"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_web_agent_requires_and_honors_explicit_attachment_masking(web_server):
    base, _state, workspace = web_server
    status, cookie, _raw = _login(base)
    assert status == 200
    headers = {"Cookie": cookie, "Content-Type": "application/json"}
    status, _headers, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=_web_xlsx_bytes(),
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote("配置测试.xlsx"),
        },
    )
    assert status == 200, raw.decode()
    uploaded = json.loads(raw.decode())

    # Web mode must not silently apply a default policy when the UI did not
    # collect the user's sheet/field/method choices.
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "按部门汇总金额",
                "mock": True,
            },
            ensure_ascii=False,
        ).encode(),
        headers=headers,
    )
    assert status == 400
    assert "确认脱敏范围" in json.loads(raw.decode())["error"]

    masking = {
        uploaded["path"]: {
            "selected_sheets": ["明细"],
            "states": {
                "明细": {
                    "姓名": {"kind": "keep"},
                    "部门": {"kind": "token"},
                    "金额": {"kind": "scale"},
                    "日期": {"kind": "keep"},
                }
            },
        }
    }
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "按部门汇总金额",
                "mock": True,
                "mask_first": True,
                "masking": masking,
            },
            ensure_ascii=False,
        ).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    result = json.loads(raw.decode())
    assert result["masked"]["run_id"]
    receipt = result["session"]["messages"][0]["files"][0]["masking"]
    assert receipt["selected_sheets"] == ["明细"]
    assert receipt["states"]["明细"]["姓名"]["kind"] == "keep"
    assert receipt["states"]["明细"]["部门"]["kind"] == "token"
    status, _headers, raw = _request(
        base,
        f"/api/sessions/{result['session_id']}",
        headers={"Cookie": cookie},
    )
    assert status == 200, raw.decode()
    persisted = json.loads(raw.decode())["session"]
    assert persisted["messages"][0]["files"][0]["masking"] == receipt
    saved = workspace / result["masked"]["saved_path"]
    assert saved.is_file()
    workbook = openpyxl.load_workbook(saved, data_only=True)
    try:
        # Only the explicitly selected sheet is included.
        assert workbook.sheetnames == ["明细"]
        rows = list(workbook["明细"].iter_rows(values_only=True))
        header = list(rows[0])
        first = dict(zip(header, rows[1]))
        # Explicit keep leaves the name untouched; token hides the department.
        assert first["姓名"] == "张三"
        assert str(first["部门"]).startswith("⟦T:")
        assert first["部门"] != "销售部"
        assert first["日期"] == "2025-01-03"
    finally:
        workbook.close()


def _upload_web_file(base, headers, data: bytes, filename: str) -> dict:
    status, _headers, raw = _request(
        base,
        "/api/workspace/upload",
        method="POST",
        data=data,
        headers={
            **headers,
            "Content-Type": "application/octet-stream",
            "X-Filename": urllib.parse.quote(filename),
        },
    )
    assert status == 200, raw.decode()
    return json.loads(raw.decode())


def test_image_attachment_data_uri(tmp_path):
    png = tmp_path / "pasted.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    attachment = desktop_app._image_data_attachment(png)
    assert attachment["name"] == "pasted.png"
    assert attachment["uri"].startswith("data:image/png;base64,")


def test_workspace_inspect_reads_document_in_place(web_server):
    base, _state, workspace = web_server
    status, cookie, _raw = _login(base)
    assert status == 200
    (workspace / "协议.docx").write_bytes(_web_docx_bytes())
    headers = {"Cookie": cookie, "Content-Type": "application/json"}
    payload = json.dumps({"path": "协议.docx"}, ensure_ascii=False).encode()
    status, _headers, raw = _request(
        base,
        "/api/workspace/inspect",
        method="POST",
        data=payload,
        headers=headers,
    )
    assert status == 200, raw.decode()
    data = json.loads(raw.decode())
    assert data["file_kind"] == "word"
    assert data["filename"] == "协议.docx"
    assert data["info"].get("candidates")
    status, _headers, raw = _request(
        base,
        "/api/workspace/inspect",
        method="POST",
        data=payload,
        headers=headers,
    )
    assert status == 200, raw.decode()
    assert json.loads(raw.decode())["file_id"] == data["file_id"]
    status, _headers, raw = _request(
        base,
        "/api/workspace/inspect",
        method="POST",
        data=json.dumps({"path": "../outside.docx"}).encode(),
        headers=headers,
    )
    assert status == 400


def test_web_agent_docx_attachment_requires_and_honors_explicit_masking(web_server):
    base, _state, workspace = web_server
    status, cookie, _raw = _login(base)
    assert status == 200
    headers = {"Cookie": cookie, "Content-Type": "application/json"}
    uploaded = _upload_web_file(base, headers, _web_docx_bytes(), "协议.docx")
    payload = {
        "paths": [uploaded["path"]],
        "question": "这份协议涉及哪些联系信息？",
        "mock": True,
    }
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers=headers,
    )
    assert status == 400
    assert "确认脱敏范围" in json.loads(raw.decode())["error"]

    masking = {
        uploaded["path"]: {
            "kind": "doc",
            "file_kind": "word",
            "fields": [
                {"value": "张三", "kind": "token", "checked": True},
                {"value": "13800138000", "kind": "mask", "checked": True},
                {"value": "A公司", "kind": "token", "checked": False},
            ],
            "redact_seals": False,
        }
    }
    payload.update({"mask_first": True, "masking": masking})
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    result = json.loads(raw.decode())
    assert result["masked"]["run_id"]
    receipt = result["session"]["messages"][0]["files"][0]["masking"]
    assert receipt["kind"] == "doc"
    assert receipt["file_kind"] == "word"
    assert receipt["masked_fields"] == 2
    assert receipt["kept_fields"] == 1
    assert receipt["redact_seals"] is False
    assert receipt["run_id"] == result["masked"]["run_id"]
    status, _headers, raw = _request(
        base,
        f"/api/sessions/{result['session_id']}",
        headers={"Cookie": cookie},
    )
    assert status == 200, raw.decode()
    persisted = json.loads(raw.decode())["session"]
    assert persisted["messages"][0]["files"][0]["masking"] == receipt
    saved = workspace / result["masked"]["saved_path"]
    assert saved.is_file()
    text = _web_docx_text(saved.read_bytes())
    assert "13800138000" not in text
    assert "张三" not in text
    assert "⟦T:" in text
    assert "A公司" in text


def test_web_agent_pdf_attachment_masks_selected_fields(web_server):
    base, _state, workspace = web_server
    status, cookie, _raw = _login(base)
    assert status == 200
    headers = {"Cookie": cookie, "Content-Type": "application/json"}
    uploaded = _upload_web_file(base, headers, _web_pdf_bytes(), "扫描合同.pdf")
    masking = {
        uploaded["path"]: {
            "kind": "doc",
            "file_kind": "pdf",
            "fields": [
                {"value": "13800138000", "kind": "mask", "checked": True},
            ],
            "redact_seals": False,
        }
    }
    status, _headers, raw = _request(
        base,
        "/api/agent/run",
        method="POST",
        data=json.dumps(
            {
                "paths": [uploaded["path"]],
                "question": "文档中有电话号码吗？",
                "mock": True,
                "mask_first": True,
                "masking": masking,
            },
            ensure_ascii=False,
        ).encode(),
        headers=headers,
    )
    assert status == 200, raw.decode()
    result = json.loads(raw.decode())
    receipt = result["session"]["messages"][0]["files"][0]["masking"]
    assert receipt["kind"] == "doc"
    assert receipt["file_kind"] == "pdf"
    assert receipt["masked_fields"] == 1
    saved = workspace / result["masked"]["saved_path"]
    assert saved.is_file()
    import pymupdf

    doc = pymupdf.open(saved)
    try:
        text = "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()
    assert "13800138000" not in text


def test_web_auth_requested_without_credentials_fails_closed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    (home / "settings.json").write_text(
        json.dumps({"workspace_dir": str(workspace), "llm": {"mock": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    monkeypatch.setenv("MGIAUDIT_WEB_MODE", "1")
    monkeypatch.setenv("MGIAUDIT_WEB_WORKSPACE", str(workspace))
    monkeypatch.setenv("MGIAUDIT_WEB_AUTH", "1")
    monkeypatch.delenv("MGIAUDIT_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_TOKEN", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_AUTH_DISABLED", raising=False)
    server, _state = desktop_app.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, _headers, raw = _request(base, "/api/auth/status")
        assert status == 200
        payload = json.loads(raw.decode())
        assert payload["auth_required"] is True
        assert payload["authenticated"] is False
        status, _headers, _raw = _request(base, "/api/bootstrap")
        assert status == 401
        status, _headers, _raw = _request(
            base,
            "/api/auth/login",
            method="POST",
            data=json.dumps({"password": "anything"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_host_header_validation_blocks_dns_rebinding(web_server):
    from mgiaudit.desktop.web import host_allowed

    assert host_allowed("localhost:8080", web_mode=False)
    assert host_allowed("127.0.0.1:8080", web_mode=False)
    assert not host_allowed("evil.example:8080", web_mode=False)
    assert not host_allowed("evil.example:8080", web_mode=True)
    assert host_allowed("192.168.1.5:8080", web_mode=True)
    assert host_allowed(
        "evil.example:8443",
        web_mode=True,
        public_origin="https://evil.example",
    )
    assert host_allowed(
        "panel.internal:8080",
        web_mode=True,
        allowed_hosts="panel.internal",
    )

    base, _state, _workspace = web_server
    parsed = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    try:
        conn.request("GET", "/api/health", headers={"Host": "evil.example:8080"})
        response = conn.getresponse()
        response.read()
        assert response.status == 403
    finally:
        conn.close()


def test_web_frontend_exposes_password_login_screen():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = (root / "src/mgiaudit/desktop/web/app.js").read_text(encoding="utf-8")
    assert "/api/auth/login" in text
    assert "showLoginScreen" in text


def test_web_mode_allows_dev_without_password(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    (home / "settings.json").write_text(
        json.dumps({"workspace_dir": str(workspace), "llm": {"mock": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    monkeypatch.setenv("MGIAUDIT_WEB_MODE", "1")
    monkeypatch.delenv("MGIAUDIT_WEB_AUTH", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_PASSWORD", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_TOKEN", raising=False)
    monkeypatch.delenv("MGIAUDIT_WEB_AUTH_DISABLED", raising=False)
    server, _state = desktop_app.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        status, _headers, raw = _request(base, "/api/auth/status")
        assert status == 200
        assert json.loads(raw)["auth_required"] is False
        status, _headers, _raw = _request(base, "/api/bootstrap")
        assert status == 200
        status, _headers, raw = _request(
            base,
            "/api/auth/login",
            method="POST",
            data=json.dumps({"password": ""}).encode(),
            headers={"Content-Type": "application/json"},
        )
        assert status == 200 and json.loads(raw)["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
