"""Interactive approval requests for side-effecting agent tool calls.

The MCP tool handler runs in a daemon HTTP worker thread.  When the active
approval mode requires confirmation, it blocks here while the desktop UI polls
``/api/approvals/pending`` and answers through ``/api/approvals/resolve``.
Requests that nobody answers within the timeout are denied (fail closed).
"""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any

_LOCK = threading.RLock()
_PENDING: dict[str, dict[str, Any]] = {}
_EVENTS: dict[str, threading.Event] = {}
_DECISIONS: dict[str, str] = {}


def request(
    session_id: str,
    tool: str,
    summary: str,
    detail: str = "",
    *,
    timeout: float = 150.0,
) -> str:
    """Block until the user approves/denies; return ``approve``/``deny``/``timeout``."""
    approval_id = "apr_" + secrets.token_hex(8)
    event = threading.Event()
    item = {
        "id": approval_id,
        "session_id": str(session_id or ""),
        "tool": str(tool or ""),
        "summary": str(summary or ""),
        "detail": str(detail or ""),
        "created_at": time.time(),
    }
    with _LOCK:
        _PENDING[approval_id] = item
        _EVENTS[approval_id] = event
    signaled = event.wait(max(1.0, float(timeout)))
    with _LOCK:
        decision = _DECISIONS.pop(approval_id, "")
        _PENDING.pop(approval_id, None)
        _EVENTS.pop(approval_id, None)
    if not signaled or not decision:
        return "timeout"
    return decision


def pending(session_id: str | None = None) -> list[dict[str, Any]]:
    with _LOCK:
        items = [dict(item) for item in _PENDING.values()]
    sid = str(session_id or "").strip()
    if sid:
        items = [item for item in items if item.get("session_id") == sid]
    items.sort(key=lambda item: float(item.get("created_at") or 0.0))
    return items


def resolve(approval_id: str, decision: str) -> bool:
    key = str(approval_id or "").strip()
    normalized = (
        "approve"
        if str(decision or "").strip().lower()
        in {
            "approve",
            "approved",
            "allow",
            "yes",
        }
        else "deny"
    )
    with _LOCK:
        event = _EVENTS.get(key)
        if event is None:
            return False
        _DECISIONS[key] = normalized
        event.set()
    return True


def clear() -> None:
    """Wake all waiters as denied (used by tests / shutdown)."""
    with _LOCK:
        for approval_id, event in list(_EVENTS.items()):
            _DECISIONS[approval_id] = "deny"
            event.set()
