"""Persistent interactive chat sessions stored inside the active workspace."""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from datetime import datetime
from typing import Any

from mgiaudit.wincompat import secure_fd

SESSION_ID_RE = re.compile(r"^ses_[A-Za-z0-9_]{6,80}$")
MAX_TITLE_CHARS = 28


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005


def new_id(prefix: str = "ses") -> str:
    return f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}"  # noqa: DTZ005


def new_message_id() -> str:
    return new_id("msg")


def sessions_root(state: Any) -> Any:
    root = state.layout.get("sessions")
    if root is None:
        root = state.layout["root"].resolve() / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _session_path(state: Any, session_id: str) -> Any:
    sid = str(session_id or "").strip()
    if not SESSION_ID_RE.match(sid):
        raise ValueError("会话 ID 无效。")
    return sessions_root(state) / f"{sid}.json"


def make_title(question: str) -> str:
    title = re.sub(r"\s+", " ", str(question or "")).strip()
    if not title:
        return "新会话"
    if len(title) > MAX_TITLE_CHARS:
        return title[:MAX_TITLE_CHARS] + "…"
    return title


def new_session() -> dict[str, Any]:
    now = _now()
    return {
        "id": new_id("ses"),
        "title": "新会话",
        "created_at": now,
        "updated_at": now,
        "files": [],
        "messages": [],
        "harness_override": None,
        "compacted_summary": None,
        "archived_at": None,
    }


def session_path(state: Any, session_id: str) -> Any:
    return _session_path(state, session_id)


def load_session(state: Any, session_id: str) -> dict[str, Any] | None:
    try:
        path = _session_path(state, session_id)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("id") != session_id:
        return None
    data.setdefault("title", "新会话")
    data.setdefault("files", [])
    data.setdefault("messages", [])
    data.setdefault("harness_override", None)
    data.setdefault("compacted_summary", None)
    data.setdefault("archived_at", None)
    return data


def save_session(state: Any, session: dict[str, Any]) -> dict[str, Any]:
    session["id"] = str(session.get("id") or new_id("ses"))
    path = _session_path(state, session["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    session["updated_at"] = _now()
    payload = json.dumps(session, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".session-", dir=str(path.parent))
    try:
        secure_fd(fd, tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return session


def session_summary(session: dict[str, Any]) -> dict[str, Any]:
    messages = session.get("messages") or []
    last_text = ""
    for message in reversed(messages):
        if isinstance(message, dict) and str(message.get("content") or "").strip():
            last_text = (
                str(message.get("content") or "").strip().replace("\n", " ")[:100]
            )
            break
    return {
        "id": str(session.get("id") or ""),
        "title": str(session.get("title") or "新会话"),
        "created_at": str(session.get("created_at") or ""),
        "updated_at": str(session.get("updated_at") or ""),
        "message_count": len(messages),
        "preview": last_text,
        "files": list(session.get("files") or []),
        "has_harness_override": isinstance(session.get("harness_override"), dict),
        "archived_at": str(session.get("archived_at") or ""),
        "archived": bool(session.get("archived_at")),
    }


def list_sessions(state: Any) -> list[dict[str, Any]]:
    root = sessions_root(state)
    items: list[dict[str, Any]] = []
    try:
        paths = list(root.glob("ses_*.json"))
    except OSError:
        return []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        sid = str(data.get("id") or path.stem)
        if sid != path.stem:
            continue
        data["id"] = sid
        data.setdefault("title", "新会话")
        data.setdefault("files", [])
        data.setdefault("messages", [])
        data.setdefault("archived_at", None)
        items.append(data)
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return [session_summary(item) for item in items]


def delete_session(state: Any, session_id: str) -> bool:
    try:
        path = _session_path(state, session_id)
    except ValueError:
        return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


def archive_session(
    state: Any, session_id: str, archived: bool = True
) -> dict[str, Any] | None:
    """Archive or restore a persisted session without deleting its history."""
    session = load_session(state, session_id)
    if session is None:
        return None
    if archived:
        if not session.get("archived_at"):
            session["archived_at"] = _now()
            session = save_session(state, session)
    else:
        if session.get("archived_at"):
            session["archived_at"] = None
            session = save_session(state, session)
    return session_detail(session)


def session_detail(session: dict[str, Any]) -> dict[str, Any]:
    detail = dict(session)
    detail["messages"] = list(session.get("messages") or [])
    detail["files"] = list(session.get("files") or [])
    return detail


def set_session_harness(
    state: Any, session_id: str, override: Any
) -> dict[str, Any] | None:
    """Persist or clear a session-level harness override."""
    from mgiaudit.harness import normalise_harness_override

    session = load_session(state, session_id)
    if session is None:
        return None
    cleaned = normalise_harness_override(override) if override else {}
    session["harness_override"] = cleaned or None
    saved = save_session(state, session)
    return session_detail(saved)


def compact_session(state: Any, session_id: str) -> dict[str, Any] | None:
    """Create a local-only compaction checkpoint (user topics, no assistant data)."""
    from mgiaudit.harness import compact_session_summary

    session = load_session(state, session_id)
    if session is None:
        return None
    messages = list(session.get("messages") or [])
    summary = compact_session_summary(messages)
    summary["created_at"] = _now()
    session["compacted_summary"] = summary
    saved = save_session(state, session)
    return session_detail(saved)
