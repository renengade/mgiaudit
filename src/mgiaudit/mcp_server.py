"""Minimal MCP stdio server exposing mgiaudit privacy-safe local tools.

OpenCode launches this as a local MCP server (``codemode: false``). Every tool
forwards to the mgiaudit desktop daemon so masking/vault/execution state stays in
one process and only masked previews ever return to the model.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

from mgiaudit import __version__

DAEMON_URL = os.environ.get("MGIAUDIT_DAEMON_URL", "").strip().rstrip("/")

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_datasets",
        "description": (
            "List datasets attached to this conversation. Returns dataset_id and masked "
            "sheet names with row/column counts; no raw values or original filenames."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_dataset",
        "description": (
            "Inspect a dataset's masked schema, sample rows and statistics. Call this "
            "before writing analysis code. Optional sheet selects one masked sheet name."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "string"},
                "sheet": {"type": "string"},
                "max_rows": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "required": ["dataset_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "run_code",
        "description": (
            "Execute pandas/numpy code locally against the dataset's masked execution frame "
            "and return a masked/scaled result preview. The code must assign the final "
            "DataFrame/Series/scalar to `result`; use df, pd, np, params, rules, math, json, "
            "re, datetime, timedelta, statistics. No file/network/subprocess access. "
            "Aggregations must include a 记录数 count column. Results are restored locally "
            "for the user; do not ask for raw values."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "string"},
                "sheet": {"type": "string"},
                "code": {"type": "string"},
            },
            "required": ["dataset_id", "code"],
            "additionalProperties": False,
        },
    },
]

INSTRUCTIONS = """\
mgiaudit local data tools. Raw files are managed by the mgiaudit daemon and are never \
directly readable by you. Use mgiaudit_inspect_dataset to see masked schemas/samples and \
mgiaudit_run_code to run pandas code locally; results you receive are masked/scaled and \
are restored locally for the user. Never invent raw values or claim columns that do not exist.
"""


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _daemon_call(
    name: str, arguments: dict[str, Any], session_id: str | None
) -> dict[str, Any]:
    if not DAEMON_URL:
        return {
            "content": [
                {"type": "text", "text": "mgiaudit daemon URL is not configured."}
            ],
            "isError": True,
        }
    body = json.dumps(
        {"name": name, "arguments": arguments or {}, "session_id": session_id or ""},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        DAEMON_URL + "/api/mcp/tool",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            data = json.loads(response.read().decode("utf-8"))
        if isinstance(data, dict) and "content" in data:
            return data
        return {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "isError": False,
        }
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1000]
        return {
            "content": [{"type": "text", "text": f"daemon HTTP {exc.code}: {detail}"}],
            "isError": True,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "content": [{"type": "text", "text": f"daemon error: {exc}"}],
            "isError": True,
        }


def _session_id(params: dict[str, Any]) -> str:
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        meta = params.get("meta") if isinstance(params.get("meta"), dict) else {}
    for key in (
        "ai.opencode/sessionID",
        "ai.opencode/sessionId",
        "opencode/sessionID",
        "sessionID",
    ):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def handle(message: dict[str, Any]) -> dict[str, Any] | None:
    method = str(message.get("method") or "")
    msg_id = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion") or "2025-11-25",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "mgiaudit", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if method in {"notifications/initialized", "initialized"}:
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = (
            params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        )
        result = _daemon_call(name, arguments, _session_id(params))
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}
    if method in {"resources/list", "prompts/list"}:
        key = "resources" if method.startswith("resources") else "prompts"
        return {"jsonrpc": "2.0", "id": msg_id, "result": {key: []}}
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        response = handle(message)
        if response is not None:
            _send(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
