"""Tests for the OpenCode agent sidecar bridge, MCP tools and datasets."""

from __future__ import annotations

import json

from mgiaudit import mcp_server
from mgiaudit.desktop import opencode_bridge


def test_build_config_isolates_provider_and_agent_permissions():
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
    assert config["model"] == "mgiaudit/desktop#high"
    assert agent["model"] == "mgiaudit/desktop#high"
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
    assert (
        other["providers"]["mgiaudit"]["settings"]["baseURL"]
        == "https://example.test/v1"
    )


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
    assert names == ["list_datasets", "inspect_dataset", "run_code"]
    assert "mgiaudit_run_code" not in names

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


def test_extract_turn_handles_tools_text_and_errors():
    messages = [
        {"id": "u1", "type": "user", "text": "hi"},
        {
            "id": "a1",
            "type": "assistant",
            "content": [
                {
                    "type": "tool",
                    "name": "mgiaudit_run_code",
                    "state": {"status": "completed"},
                },
                {"type": "text", "text": "结论"},
            ],
        },
        {"id": "idle", "type": "idle", "outcome": "succeeded"},
    ]
    turn = opencode_bridge.extract_turn(messages, prompt_message_id="u1")
    assert turn["answer"] == "结论"
    assert turn["tools"] == [{"name": "mgiaudit_run_code", "status": "completed"}]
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
