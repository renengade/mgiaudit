"""Tests for the OpenCode agent sidecar bridge, MCP tools and datasets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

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


def test_generated_config_is_accepted_by_opencode_cli(tmp_path):
    """Contract check against the installed OpenCode CLI (skips when absent)."""
    binary = os.environ.get("MGIAUDIT_OPENCODE_BIN") or shutil.which("opencode")
    if not binary or not os.access(binary, os.X_OK):
        pytest.skip("opencode CLI not installed")
    llm = {
        "base_url": "https://example.test/v1",
        "model": "demo-model",
        "api_key": "sk-test",
    }
    config, _digest = opencode_bridge.build_config(
        llm, "http://127.0.0.1:9", python_exe=sys.executable
    )
    home = tmp_path / "home"
    config_dir = tmp_path / "config" / "opencode"
    work = tmp_path / "work"
    for path in (
        home,
        config_dir,
        work,
        tmp_path / "data",
        tmp_path / "state",
        tmp_path / "cache",
    ):
        path.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "opencode.jsonc"
    config_path.write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "XDG_STATE_HOME": str(tmp_path / "state"),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            "MGIAUDIT_PROVIDER_KEY": "sk-test",
        }
    )
    proc = subprocess.run(
        [binary, "debug", "config", "--standalone"],
        cwd=str(work),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr[-1200:]
    docs = json.loads(proc.stdout)
    doc = next(item for item in docs if str(item.get("path") or "") == str(config_path))
    info = doc["info"]
    assert info["default_agent"] == "mgiaudit"
    agent = info["agents"]["mgiaudit"]
    assert agent["mode"] == "primary"
    assert agent["permissions"] == [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": "mgiaudit_*", "resource": "*", "effect": "allow"},
    ]
    assert "mgiaudit_sandbox_bash" in agent["system"]
    mcp = info["mcp"]["servers"]["mgiaudit"]
    assert mcp["codemode"] is False
    assert mcp["protocol"] == "legacy"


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
