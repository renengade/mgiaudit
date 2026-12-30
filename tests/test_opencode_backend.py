"""Tests for the OpenCode agent sidecar bridge, MCP tools and datasets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mgiaudit import mcp_server
from mgiaudit.desktop import opencode_bridge


def test_build_config_isolates_provider_and_agent_permissions(monkeypatch):
    monkeypatch.setattr(opencode_bridge, "_provider_context_window", lambda *a: 0)
    llm = {
        "base_url": "https://example.test/v1",
        "model": "demo-model",
        "api_key": "sk-secret-value",
        "reasoning_effort": "high",
    }
    config, digest = opencode_bridge.build_config(
        llm, "http://127.0.0.1:12345", python_exe="/venv/python"
    )
    agent = config["agents"]["mgiaudit"]
    assert config["default_agent"] == "mgiaudit"
    # The host model reference is stable; reasoning effort is switched per
    # session so changing it never restarts the shared SDK host.
    assert config["model"] == "mgiaudit/desktop"
    assert agent["model"] == "mgiaudit/desktop"
    variants = config["providers"]["mgiaudit"]["models"]["desktop"]["variants"]
    assert {item["id"] for item in variants} == {"off", "low", "high", "max"}
    assert next(item for item in variants if item["id"] == "off")["settings"] == {
        "reasoningEffort": "none"
    }
    assert next(item for item in variants if item["id"] == "high")["settings"] == {
        "reasoningEffort": "high"
    }
    assert agent["mode"] == "primary"
    assert agent["permissions"][0] == {
        "action": "*",
        "resource": "*",
        "effect": "deny",
    }
    assert agent["permissions"][1] == {
        "action": "mgiaudit_*",
        "resource": "*",
        "effect": "allow",
    }
    provider = config["providers"]["mgiaudit"]
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["settings"]["baseURL"] == "https://example.test/v1"
    assert provider["settings"]["apiKey"] == "{env:MGIAUDIT_PROVIDER_KEY}"
    assert "sk-secret-value" not in json.dumps(config)
    mcp = config["mcp"]["servers"]["mgiaudit"]
    assert mcp["type"] == "local"
    assert mcp["command"] == ["/venv/python", "-m", "mgiaudit.mcp_server"]
    assert mcp["codemode"] is False
    assert mcp["environment"]["MGIAUDIT_DAEMON_URL"] == "http://127.0.0.1:12345"
    assert mcp["environment"]["PYTHONPATH"]

    other, other_digest = opencode_bridge.build_config(
        {**llm, "api_key": "sk-other"},
        "http://127.0.0.1:12345",
        python_exe="/venv/python",
    )
    assert digest != other_digest
    same_build, same_digest = opencode_bridge.build_config(
        {**llm, "reasoning_effort": "none"},
        "http://127.0.0.1:12345",
        python_exe="/venv/python",
    )
    assert same_digest == digest
    assert same_build["model"] == "mgiaudit/desktop"
    assert (
        other["providers"]["mgiaudit"]["settings"]["baseURL"]
        == "https://example.test/v1"
    )


def test_build_config_resolves_subscription_and_api_context_window(monkeypatch):
    config, _digest = opencode_bridge.build_config(
        {
            "base_url": "https://opencode.ai/inference/go/openai/v1",
            "model": "deepseek-v4.1-flash",
            "api_key": "sk-secret-value",
        },
        "http://127.0.0.1:12345",
        python_exe="/venv/python",
    )
    assert (
        config["providers"]["mgiaudit"]["models"]["desktop"]["limit"]["context"]
        == 1_000_000
    )

    override, _digest = opencode_bridge.build_config(
        {
            "base_url": "https://opencode.ai/inference/go/openai/v1",
            "model": "deepseek-v4.1-flash",
            "api_key": "sk-secret-value",
            "context_window": 512000,
        },
        "http://127.0.0.1:12345",
        python_exe="/venv/python",
    )
    assert (
        override["providers"]["mgiaudit"]["models"]["desktop"]["limit"]["context"]
        == 512000
    )

    monkeypatch.setattr(opencode_bridge, "_catalog_context_window", lambda *a: 0)
    monkeypatch.setattr(opencode_bridge, "_provider_context_window", lambda *a: 256000)
    api_config, _digest = opencode_bridge.build_config(
        {
            "base_url": "https://api.example.com/v1",
            "model": "custom-model",
            "api_key": "sk-secret-value",
        },
        "http://127.0.0.1:12345",
        python_exe="/venv/python",
    )
    assert (
        api_config["providers"]["mgiaudit"]["models"]["desktop"]["limit"]["context"]
        == 256000
    )


def test_provider_model_context_window_metadata(monkeypatch):
    from mgiaudit import llm_client

    monkeypatch.setattr(
        llm_client,
        "_fetch_model_items",
        lambda *a, **k: [
            {
                "id": "custom-model",
                "top_provider": {"context_length": 1000000},
            },
            {"id": "other-model", "context_window": 32000},
        ],
    )
    assert (
        llm_client.model_context_window(
            "https://api.example.com/v1", "sk-test", "custom-model"
        )
        == 1000000
    )
    assert (
        llm_client.model_context_window(
            "https://api.example.com/v1", "sk-test", "missing-model"
        )
        == 0
    )


def test_send_prompt_forwards_image_attachments(monkeypatch):
    captured: dict = {}

    def fake_rpc(base, method, params, *, timeout=30.0):
        captured.update(
            {"base": base, "method": method, "params": params, "timeout": timeout}
        )
        return {"id": "msg_image_1"}

    monkeypatch.setattr(opencode_bridge, "_rpc", fake_rpc)
    files = [{"uri": "data:image/png;base64,AA==", "name": "image.png"}]
    mid = opencode_bridge.send_prompt(
        "http://opencode.test", "pw", "ses_1", "看看这张图", files=files
    )
    assert mid == "msg_image_1"
    assert captured["method"] == "send_prompt"
    assert captured["params"]["files"] == files
    assert captured["params"]["text"] == "看看这张图"


def test_mcp_server_exposes_tools_and_forwards_session(monkeypatch):
    init = mcp_server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        }
    )
    assert init and init["result"]["serverInfo"]["name"] == "mgiaudit"
    listed = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [item["name"] for item in listed["result"]["tools"]]
    assert names == [
        "list_datasets",
        "inspect_dataset",
        "run_code",
        "sandbox_list",
        "sandbox_read",
        "sandbox_write",
        "sandbox_export",
        "sandbox_bash",
    ]
    assert "mgiaudit_run_code" not in names
    sandbox_names = {
        "sandbox_list",
        "sandbox_read",
        "sandbox_write",
        "sandbox_export",
        "sandbox_bash",
    }
    for tool in listed["result"]["tools"]:
        if tool["name"] in sandbox_names:
            assert tool["inputSchema"]["additionalProperties"] is False

    calls: list[tuple] = []

    def fake_call(name, arguments, session_id):
        calls.append((name, arguments, session_id))
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    monkeypatch.setattr(mcp_server, "_daemon_call", fake_call)
    response = mcp_server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "inspect_dataset",
                "arguments": {"dataset_id": "ds_1"},
                "_meta": {"ai.opencode/sessionID": "ses_oc_1"},
            },
        }
    )
    assert response["result"]["content"][0]["text"] == "ok"
    assert calls == [("inspect_dataset", {"dataset_id": "ds_1"}, "ses_oc_1")]

    response = mcp_server.handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "sandbox_read",
                "arguments": {"path": "notes/report.md"},
                "_meta": {"ai.opencode/sessionID": "ses_oc_2"},
            },
        }
    )
    assert response["result"]["content"][0]["text"] == "ok"
    assert calls[-1] == ("sandbox_read", {"path": "notes/report.md"}, "ses_oc_2")


def test_opencode_version_gate_and_mcp_revision():
    assert opencode_bridge.MIN_OPENCODE_MAJOR == 2
    assert opencode_bridge.parse_opencode_version("2.6.7") == 2
    assert opencode_bridge.parse_opencode_version("v2.6.7-beta") == 2
    assert opencode_bridge.parse_opencode_version("bad") is None
    assert opencode_bridge.version_supported("2.6.7") is True
    assert opencode_bridge.version_supported("3.0.0") is True
    assert opencode_bridge.version_supported("1.99.0") is False
    assert opencode_bridge.version_supported("") is False

    llm = {
        "base_url": "https://example.test/v1",
        "model": "demo-model",
        "api_key": "sk-test",
    }
    config, _digest = opencode_bridge.build_config(
        llm, "http://127.0.0.1:12345", python_exe="/venv/python"
    )
    env = config["mcp"]["servers"]["mgiaudit"]["environment"]
    assert env["MGIAUDIT_MCP_REVISION"] == opencode_bridge._mcp_revision()
    agent = config["agents"]["mgiaudit"]
    # Native OpenCode read/write/shell tools are denied; only mgiaudit_* tools pass.
    assert agent["permissions"] == [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": "mgiaudit_*", "resource": "*", "effect": "allow"},
    ]
    assert "mgiaudit_sandbox_bash" in opencode_bridge.AGENT_SYSTEM_PROMPT
    assert "/workspace" in opencode_bridge.AGENT_SYSTEM_PROMPT


def test_opencode_sdk_host_runs_session_with_mcp_tools(tmp_path, monkeypatch):
    """End-to-end contract check against the in-process @opencode/sdk host."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    try:
        opencode_bridge._require_sdk_bridge()
        opencode_bridge.find_node_binary()
    except opencode_bridge.OpenCodeError as exc:
        pytest.skip(str(exc))

    seen_tools: list[str] = []
    system_prompts: list[str] = []

    class FakeProvider(BaseHTTPRequestHandler):
        def log_message(self, *args):  # noqa: D401
            return

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                body = {}
            tools = body.get("tools") or []
            names = [
                str((item.get("function") or {}).get("name") or "")
                for item in tools
                if isinstance(item, dict)
            ]
            if names and not seen_tools:
                seen_tools.extend(names)
            for message in body.get("messages") or []:
                if isinstance(message, dict) and message.get("role") == "system":
                    text = str(message.get("content") or "")
                    if "mgiaudit 本地的隐私安全数据分析助手" in text:
                        system_prompts.append(text)
                        break
            content = "已收到测试请求。" if tools else "标题生成"
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def event(payload):
                    self.wfile.write(
                        (
                            "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                        ).encode()
                    )
                    self.wfile.flush()

                event(
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": body.get("model", "demo"),
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": content},
                                "finish_reason": None,
                            }
                        ],
                    }
                )
                event(
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": body.get("model", "demo"),
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "total_tokens": 15,
                        },
                    }
                )
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            payload = json.dumps(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body.get("model", "demo"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "total_tokens": 15,
                    },
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeProvider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(tmp_path / "desktop-home"))
    llm = {
        "base_url": f"http://127.0.0.1:{server.server_address[1]}/v1",
        "model": "demo-model",
        "api_key": "sk-test",
        "reasoning_effort": "low",
        "timeout": 30,
    }
    try:
        opencode_bridge.shutdown()
        runtime = opencode_bridge.ensure_server(llm, "http://127.0.0.1:9")
        assert runtime["version"].startswith("2.")
        assert runtime["sdk_version"] == opencode_bridge._sdk_version()
        base, password = opencode_bridge.client(llm, "http://127.0.0.1:9")
        sid = opencode_bridge.create_session(
            base, password, directory=str(opencode_bridge.work_dir()), effort="low"
        )
        assert opencode_bridge.get_session(base, password, sid)["id"] == sid
        mid = opencode_bridge.send_prompt(base, password, sid, "你好")
        opencode_bridge.wait_session(
            base, password, sid, timeout=30, prompt_message_id=mid
        )
        messages = opencode_bridge.fetch_messages(base, password, sid)
        turn = opencode_bridge.extract_turn(messages, prompt_message_id=mid)
        assert turn["answer"] == "已收到测试请求。"
        assert any("mgiaudit_run_code" == name for name in seen_tools)
        assert "mgiaudit_sandbox_bash" in seen_tools
        assert (
            system_prompts
            and "mgiaudit 本地的隐私安全数据分析助手" in system_prompts[0]
        )
        opencode_bridge.delete_session(base, password, sid)
        assert opencode_bridge.get_session(base, password, sid) is None
    finally:
        opencode_bridge.shutdown()
        server.shutdown()
        server.server_close()


def test_wait_session_reports_live_trace_and_stage(monkeypatch):
    messages = [
        {"id": "u1", "type": "user", "text": "hi"},
        {
            "id": "a1",
            "type": "assistant",
            "content": [
                {
                    "type": "reasoning",
                    "text": "先检查数据结构",
                    "time": {"created": 10, "completed": 20},
                },
                {
                    "type": "tool",
                    "id": "call_live",
                    "name": "mgiaudit_run_code",
                    "state": {
                        "status": "running",
                        "input": {"dataset_id": "ds_1", "code": "print(1)"},
                    },
                },
            ],
        },
        {"id": "idle", "type": "idle", "outcome": "succeeded"},
    ]
    monkeypatch.setattr(opencode_bridge, "fetch_messages", lambda *a, **k: messages)
    monkeypatch.setattr(opencode_bridge, "_rpc", lambda *a, **k: {"idle": True})
    stages: list[str] = []
    traces: list[list[dict]] = []
    opencode_bridge.wait_session(
        "http://127.0.0.1:1",
        "pw",
        "sid",
        timeout=10,
        on_progress=stages.append,
        on_trace=traces.append,
        prompt_message_id="u1",
    )
    assert stages and "执行工具" in stages[-1]
    assert traces and [item["type"] for item in traces[-1]] == ["reasoning", "tool"]
    assert traces[-1][1]["name"] == "mgiaudit_run_code"


def test_extract_turn_handles_tools_text_and_errors():
    messages = [
        {"id": "u1", "type": "user", "text": "hi"},
        {
            "id": "a1",
            "type": "assistant",
            "content": [
                {
                    "type": "reasoning",
                    "text": "先加载数据再计算",
                    "time": {"created": 10, "completed": 20},
                },
                {
                    "type": "tool",
                    "id": "call_1",
                    "name": "mgiaudit_run_code",
                    "state": {
                        "status": "completed",
                        "input": {"dataset_id": "ds_1", "code": "result = df"},
                        "content": [{"type": "text", "text": '{"total": 3}'}],
                    },
                },
                {"type": "text", "text": "结论"},
            ],
        },
        {"id": "idle", "type": "idle", "outcome": "succeeded"},
    ]
    turn = opencode_bridge.extract_turn(messages, prompt_message_id="u1")
    assert turn["answer"] == "结论"
    assert turn["tools"] == [{"name": "mgiaudit_run_code", "status": "completed"}]
    assert [part["type"] for part in turn["trace"]] == ["reasoning", "tool"]
    assert turn["trace"][0]["text"] == "先加载数据再计算"
    tool = turn["trace"][1]
    assert tool["name"] == "mgiaudit_run_code"
    assert tool["state"]["input"]["dataset_id"] == "ds_1"
    assert tool["state"]["content"][0]["text"] == '{"total": 3}'

    thought_only = [
        messages[0],
        {
            "id": "a2",
            "type": "assistant",
            "content": [
                {"type": "reasoning", "text": "先检查一下数据结构"},
            ],
        },
    ]
    assert (
        opencode_bridge.describe_activity(thought_only, prompt_message_id="u1")
        == "思考中：先检查一下数据结构"
    )
    running = [
        messages[0],
        {
            "id": "a3",
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "id": "call_2",
                    "name": "mgiaudit_sandbox_bash",
                    "state": {"status": "running", "input": {"command": "ls -la ."}},
                },
            ],
        },
    ]
    assert (
        opencode_bridge.describe_activity(running, prompt_message_id="u1")
        == "执行工具：mgiaudit_sandbox_bash · ls -la ."
    )
    failed = [
        {"id": "u1", "type": "user", "text": "hi"},
        {
            "id": "a1",
            "type": "assistant",
            "error": {"message": "upstream failed"},
            "content": [],
        },
        {"id": "idle", "type": "idle", "outcome": "failed"},
    ]
    try:
        opencode_bridge.extract_turn(failed, prompt_message_id="u1")
    except opencode_bridge.OpenCodeError as exc:
        assert "upstream failed" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("error turn should raise")


def test_extract_turn_keeps_long_trace_with_bash_and_edit_parts():
    parts = []
    for index in range(70):
        if index % 2 == 0:
            parts.append(
                {
                    "type": "reasoning",
                    "text": f"thought {index}",
                    "time": {"created": 100, "completed": 120},
                }
            )
        elif index % 4 == 1:
            parts.append(
                {
                    "type": "tool",
                    "id": f"bash_{index}",
                    "name": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": f"echo {index}"},
                        "content": [{"type": "text", "text": f"out {index}"}],
                    },
                }
            )
        else:
            parts.append(
                {
                    "type": "tool",
                    "id": f"edit_{index}",
                    "name": "edit",
                    "state": {
                        "status": "completed",
                        "input": {
                            "filePath": f"src/file-{index}.py",
                            "oldString": "a = 1",
                            "newString": "a = 2",
                        },
                        "content": [{"type": "text", "text": "Edited"}],
                    },
                }
            )
    messages = [
        {"id": "u1", "type": "user", "text": "edit files"},
        {
            "id": "a1",
            "type": "assistant",
            "content": [*parts, {"type": "text", "text": "done"}],
        },
    ]
    turn = opencode_bridge.extract_turn(messages, prompt_message_id="u1")
    assert len(turn["trace"]) == 70
    assert turn["trace"][1]["name"] == "bash"
    assert turn["trace"][1]["state"]["input"]["command"] == "echo 1"
    assert turn["trace"][3]["name"] == "edit"
    assert turn["trace"][3]["state"]["input"]["filePath"] == "src/file-3.py"
    running_edit = [
        messages[0],
        {
            "id": "a2",
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "name": "edit",
                    "state": {
                        "status": "running",
                        "input": {"filePath": "src/edit-target.py"},
                    },
                }
            ],
        },
    ]
    assert (
        opencode_bridge.describe_activity(running_edit, prompt_message_id="u1")
        == "执行工具：edit · src/edit-target.py"
    )


def test_extract_turn_attaches_formatted_run_code_display():
    code = (
        "obj = d.groupby('操作对象').agg(记录数=('ts','size'), "
        "操作人数=('操作人','nunique')).reset_index()\n"
        "obj['占比%'] = (obj['记录数']/len(d)*100).round(2)\n"
    )
    messages = [
        {"id": "u1", "type": "user", "text": "统计"},
        {
            "id": "a1",
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "id": "code_1",
                    "name": "mgiaudit_run_code",
                    "state": {
                        "status": "completed",
                        "input": {"code": code, "dataset_id": "ds_1"},
                        "content": [{"type": "text", "text": "{}"}],
                    },
                },
                {"type": "text", "text": "done"},
            ],
        },
    ]
    trace = opencode_bridge.extract_turn(messages, prompt_message_id="u1")["trace"][0]
    assert trace["state"]["input"]["code"] == code
    display = trace["state"]["display_code"]
    if shutil.which("ruff"):
        assert "\n    d.groupby(" in display
        assert (
            '\n    .agg(记录数=("ts", "size"), 操作人数=("操作人", "nunique"))'
            in display
        )
    else:
        assert display == code


def test_fetch_messages_paginates_all_pages(monkeypatch):
    calls = []

    def fake_rpc(base, method, params, *, timeout=30.0):
        calls.append((method, params))
        if "cursor" not in params:
            return {"data": [{"id": "u1"}], "cursor": "page-2"}
        return {"data": [{"id": "a1"}], "cursor": None}

    monkeypatch.setattr(opencode_bridge, "_rpc", fake_rpc)
    messages = opencode_bridge.fetch_messages("sdk://mgiaudit", "", "oc_1")
    assert [item["id"] for item in messages] == ["u1", "a1"]
    assert len(calls) == 2
    assert calls[1][1]["cursor"] == "page-2"


def test_turn_slice_missing_prompt_is_empty():
    messages = [
        {"id": "u2", "type": "user", "text": "later"},
        {"id": "a2", "type": "assistant", "content": [{"type": "text", "text": "x"}]},
    ]
    assert opencode_bridge._turn_slice(messages, prompt_message_id="u1") == []


def test_prepare_dataset_evicts_oldest_when_over_memory_cap(tmp_path, monkeypatch):
    import io

    import pandas as pd

    from mgiaudit import agent_datasets

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame({"a": range(20), "b": ["x"] * 20}).to_excel(
            writer, sheet_name="Sheet1", index=False
        )
    data = buffer.getvalue()
    cfg = {
        "masking": {},
        "rules": {"module": str(Path(__file__).resolve().parents[1] / "rules.py")},
    }
    old = agent_datasets._DEFAULT_MAX_STORE_BYTES
    try:
        monkeypatch.setenv("MGIAUDIT_AGENT_DATASET_MAX_BYTES", "1")
        first = agent_datasets.prepare_dataset(
            session_id="cap_s1", filename="a.xlsx", xlsx_bytes=data, cfg=cfg
        )
        second = agent_datasets.prepare_dataset(
            session_id="cap_s2", filename="b.xlsx", xlsx_bytes=data, cfg=cfg
        )
        assert first["id"] not in agent_datasets._STORE
        assert second["id"] in agent_datasets._STORE
    finally:
        agent_datasets.clear_session("cap_s1")
        agent_datasets.clear_session("cap_s2")
        assert agent_datasets._DEFAULT_MAX_STORE_BYTES == old


def test_prepare_dataset_reuses_preloaded_frames(monkeypatch):
    import io

    import pandas as pd

    from mgiaudit import agent_datasets
    from mgiaudit.agent import read_xlsx_bytes_frames

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame({"a": [1, 2], "b": ["x", "y"]}).to_excel(
            writer, sheet_name="Sheet1", index=False
        )
    frames = read_xlsx_bytes_frames(buffer.getvalue())

    def fail_excel_file(*args, **kwargs):
        raise AssertionError("should not re-read the workbook")

    monkeypatch.setattr(agent_datasets.pd, "ExcelFile", fail_excel_file)
    cfg = {
        "masking": {},
        "rules": {"module": str(Path(__file__).resolve().parents[1] / "rules.py")},
    }
    try:
        dataset = agent_datasets.prepare_dataset(
            session_id="frame_s1",
            filename="a.xlsx",
            xlsx_bytes=b"",
            cfg=cfg,
            frames=frames,
        )
        assert "Sheet1" in dataset["sheets"]
    finally:
        agent_datasets.clear_session("frame_s1")
