"""Persistent interactive chat sessions stored inside the active workspace."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from mgiaudit.wincompat import secure_fd

SESSION_ID_RE = re.compile(r"^ses_[A-Za-z0-9_]{6,80}$")
_SESSION_INDEX_VERSION = 1
_SESSION_INDEX_LOCK = threading.RLock()
MAX_TITLE_CHARS = 28
MAX_RENAME_TITLE_CHARS = 60
_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:请|麻烦)?(?:你)?(?:只)?(?:回复|回答|输出|告诉我)[：:]?\s*)+"
)
_TITLE_META_RE = re.compile(
    r"[。.!！?？]\s*(?:不要|请勿|无需|不用|禁止|仅|只)[^。.!！?？]*[。.!！?？]?\s*$",
    re.DOTALL,
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005


def new_id(prefix: str = "ses") -> str:
    return f"{prefix}_{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}"  # noqa: DTZ005


def new_message_id() -> str:
    return new_id("msg")


def _desktop_home() -> Path:
    from mgiaudit.desktop import settings as desktop_settings

    return desktop_settings.desktop_home()


def _session_index_path() -> Path:
    return _desktop_home() / "session_index.json"


def _empty_session_index() -> dict[str, Any]:
    return {"version": _SESSION_INDEX_VERSION, "workspaces": {}}


def _read_session_index() -> dict[str, Any]:
    try:
        raw = json.loads(_session_index_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_session_index()
    if not isinstance(raw, dict) or raw.get("version") != _SESSION_INDEX_VERSION:
        return _empty_session_index()
    workspaces = raw.get("workspaces")
    if not isinstance(workspaces, dict):
        return _empty_session_index()
    return {"version": _SESSION_INDEX_VERSION, "workspaces": workspaces}


def _write_session_index(index: dict[str, Any]) -> None:
    path = _session_index_path()
    tmp_name = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".session-index-", dir=str(path.parent))
        secure_fd(fd, tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(index, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_name, path)
        tmp_name = ""
    except OSError:
        pass
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _active_workspace_paths(state: Any) -> tuple[str, Path, Path]:
    root = Path(str(state.layout["root"])).expanduser().resolve()
    data_dir = state.layout.get("data")
    if data_dir is None:
        sessions_dir = state.layout.get("sessions")
        if sessions_dir is not None:
            data_dir = Path(sessions_dir).resolve().parent
        else:
            from mgiaudit.desktop import settings as desktop_settings

            data_dir = desktop_settings.workspace_data_dir(root)
    return str(root), root, Path(data_dir)


def _workspace_root_from_meta(data_dir: Path) -> Path | None:
    try:
        raw = json.loads((data_dir / "workspace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root_text = raw.get("root") if isinstance(raw, dict) else None
    if not isinstance(root_text, str) or not root_text.strip():
        return None
    try:
        return Path(root_text).expanduser().resolve()
    except OSError:
        return None


def _known_workspace_paths(state: Any) -> dict[str, tuple[Path, Path]]:
    """Return ``{root_str: (root, data_dir)}`` for active and known workspaces."""
    from mgiaudit.desktop import settings as desktop_settings

    active_root_key, active_root, active_data = _active_workspace_paths(state)
    known: dict[str, tuple[Path, Path]] = {
        active_root_key: (active_root, active_data)
    }
    base = _desktop_home() / "workspaces"
    try:
        entries = list(base.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_dir():
            continue
        root = _workspace_root_from_meta(entry)
        if root is None:
            continue
        try:
            expected = desktop_settings.workspace_data_dir(root)
        except OSError:
            continue
        if expected != entry:
            continue
        known[str(root)] = (root, entry)
    return known


def _normalise_session_fields(data: dict[str, Any], session_id: str) -> dict[str, Any]:
    data["id"] = session_id
    data.setdefault("title", "新会话")
    data.setdefault("files", [])
    data.setdefault("messages", [])
    data.setdefault("turns", [])
    data.setdefault("harness_override", None)
    data.setdefault("compacted_summary", None)
    data.setdefault("archived_at", None)
    data.setdefault("pinned_at", None)
    data.setdefault("title_manual", False)
    return data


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


def clean_title(value: str, *, max_chars: int = MAX_TITLE_CHARS) -> str:
    """Normalise a session title without creating duplicate whitespace."""
    title = re.sub(r"\s+", " ", str(value or "")).strip()
    if not title:
        return ""
    if len(title) > max_chars:
        title = title[:max_chars].rstrip() + "…"
    return title


def make_title(question: str) -> str:
    """Build a short fallback title from the first user message.

    OpenCode generates the primary title; this local fallback removes common
    chat-only instruction wrappers so the sidebar still gets a useful label
    when the SDK title is unavailable (offline mock / title generation failed).
    """
    title = re.sub(r"\s+", " ", str(question or "")).strip()
    if not title:
        return "新会话"
    title = _TITLE_PREFIX_RE.sub("", title).strip()
    title = _TITLE_META_RE.sub("", title).strip()
    title = title.strip("`\"'“”‘’ ")
    return clean_title(title) or "新会话"


def new_session() -> dict[str, Any]:
    now = _now()
    return {
        "id": new_id("ses"),
        "title": "新会话",
        "created_at": now,
        "updated_at": now,
        "files": [],
        "messages": [],
        "turns": [],
        "harness_override": None,
        "compacted_summary": None,
        "archived_at": None,
        "pinned_at": None,
        "title_manual": False,
    }


def session_path(state: Any, session_id: str) -> Any:
    return _session_path(state, session_id)


def _load_session_file(path: Path, session_id: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("id") != session_id:
        return None
    return _normalise_session_fields(data, session_id)


def _write_session_file(
    path: Path, session: dict[str, Any], *, touch: bool = True
) -> dict[str, Any]:
    session["id"] = str(session.get("id") or new_id("ses"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if touch or not session.get("updated_at"):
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


def _summary_for_workspace(session: dict[str, Any], root: Path) -> dict[str, Any]:
    summary = session_summary(session)
    summary["workspace_dir"] = str(root)
    summary["workspace_name"] = root.name or str(root)
    return summary


def _update_index_session(
    root: Path,
    data_dir: Path,
    session: dict[str, Any],
    path: Path,
) -> None:
    try:
        stat = path.stat()
    except OSError:
        return
    session_id = str(session.get("id") or path.stem)
    if not SESSION_ID_RE.match(session_id):
        return
    with _SESSION_INDEX_LOCK:
        index = _read_session_index()
        workspaces = index.setdefault("workspaces", {})
        if not isinstance(workspaces, dict):
            workspaces = {}
            index["workspaces"] = workspaces
        root_key = str(root)
        entry = workspaces.get(root_key)
        if not isinstance(entry, dict) or entry.get("data_dir") != str(data_dir):
            entry = {"data_dir": str(data_dir), "sessions": {}}
            workspaces[root_key] = entry
        sessions = entry.get("sessions")
        if not isinstance(sessions, dict):
            sessions = {}
            entry["sessions"] = sessions
        sessions[session_id] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "summary": _summary_for_workspace(session, root),
        }
        _write_session_index(index)


def _remove_index_session(root: Path, session_id: str) -> None:
    with _SESSION_INDEX_LOCK:
        index = _read_session_index()
        workspaces = index.get("workspaces")
        if not isinstance(workspaces, dict):
            return
        entry = workspaces.get(str(root))
        if not isinstance(entry, dict):
            return
        sessions = entry.get("sessions")
        if not isinstance(sessions, dict) or session_id not in sessions:
            return
        sessions.pop(session_id, None)
        _write_session_index(index)


def session_location(state: Any, session_id: str) -> dict[str, Any] | None:
    """Locate a session in the active workspace or any known workspace."""
    sid = str(session_id or "").strip()
    if not SESSION_ID_RE.match(sid):
        return None
    active_root_key, active_root, active_data = _active_workspace_paths(state)
    active_sessions = state.layout.get("sessions")
    active_sessions_dir = (
        Path(active_sessions)
        if active_sessions is not None
        else active_data / "sessions"
    )
    active_path = active_sessions_dir / f"{sid}.json"
    if active_path.is_file():
        return {
            "session_id": sid,
            "path": active_path,
            "sessions_dir": active_path.parent,
            "root": active_root,
            "data_dir": active_data,
            "active": True,
        }
    for root_key, (root, data_dir) in _known_workspace_paths(state).items():
        if root_key == active_root_key:
            continue
        path = data_dir / "sessions" / f"{sid}.json"
        if path.is_file():
            return {
                "session_id": sid,
                "path": path,
                "sessions_dir": path.parent,
                "root": root,
                "data_dir": data_dir,
                "active": False,
            }
    return None


def load_session(state: Any, session_id: str) -> dict[str, Any] | None:
    """Load a session from the active workspace."""
    try:
        path = _session_path(state, session_id)
    except ValueError:
        return None
    return _load_session_file(Path(path), session_id)


def load_session_any(state: Any, session_id: str) -> dict[str, Any] | None:
    """Load a session from the active or any known workspace."""
    location = session_location(state, session_id)
    if location is None:
        return None
    return _load_session_file(Path(location["path"]), location["session_id"])


def save_session(
    state: Any, session: dict[str, Any], *, touch: bool = True
) -> dict[str, Any]:
    session["id"] = str(session.get("id") or new_id("ses"))
    path = Path(_session_path(state, session["id"]))
    _write_session_file(path, session, touch=touch)
    try:
        _root_key, root, data_dir = _active_workspace_paths(state)
    except Exception:  # noqa: BLE001 - index is an optimisation / cache
        return session
    _update_index_session(root, data_dir, session, path)
    return session


def _save_session_at_location(
    session: dict[str, Any],
    location: dict[str, Any],
    *,
    touch: bool = True,
) -> dict[str, Any]:
    path = Path(location["path"])
    _write_session_file(path, session, touch=touch)
    _update_index_session(
        Path(location["root"]),
        Path(location["data_dir"]),
        session,
        path,
    )
    return session


def _load_session_with_location(
    state: Any, session_id: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    location = session_location(state, session_id)
    if location is None:
        return None, None
    session = _load_session_file(Path(location["path"]), location["session_id"])
    if session is None:
        return None, None
    return session, location


def session_summary(session: dict[str, Any]) -> dict[str, Any]:
    messages = session.get("messages") or []
    turns = session.get("turns") or []
    last_text = ""
    for message in reversed(messages):
        if isinstance(message, dict) and str(message.get("content") or "").strip():
            last_text = (
                str(message.get("content") or "").strip().replace("\n", " ")[:100]
            )
            break
    if not last_text:
        for turn in reversed(turns):
            if isinstance(turn, dict) and str(turn.get("question") or "").strip():
                last_text = (
                    str(turn.get("question") or "").strip().replace("\n", " ")[:100]
                )
                break
    message_count = len(messages) + 2 * len(
        [turn for turn in turns if isinstance(turn, dict)]
    )
    return {
        "id": str(session.get("id") or ""),
        "title": str(session.get("title") or "新会话"),
        "created_at": str(session.get("created_at") or ""),
        "updated_at": str(session.get("updated_at") or ""),
        "message_count": message_count,
        "preview": last_text,
        "files": list(session.get("files") or []),
        "has_harness_override": isinstance(session.get("harness_override"), dict),
        "archived_at": str(session.get("archived_at") or ""),
        "archived": bool(session.get("archived_at")),
        "pinned_at": str(session.get("pinned_at") or ""),
        "pinned": bool(session.get("pinned_at")),
        "title_manual": bool(session.get("title_manual")),
    }


def _scan_workspace_sessions(
    root: Path,
    data_dir: Path,
    cached_workspace: dict[str, Any] | None,
) -> tuple[dict[str, Any], bool]:
    sessions_dir = data_dir / "sessions"
    cached_sessions = (
        cached_workspace.get("sessions")
        if isinstance(cached_workspace, dict)
        and isinstance(cached_workspace.get("sessions"), dict)
        else {}
    )
    entries: dict[str, Any] = {}
    changed = False
    try:
        paths = list(sessions_dir.glob("ses_*.json")) if sessions_dir.is_dir() else []
    except OSError:
        paths = []
        changed = True
    for path in paths:
        sid = path.stem
        if not SESSION_ID_RE.match(sid):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        cached_entry = cached_sessions.get(sid)
        if (
            isinstance(cached_entry, dict)
            and cached_entry.get("mtime_ns") == stat.st_mtime_ns
            and cached_entry.get("size") == stat.st_size
            and isinstance(cached_entry.get("summary"), dict)
            and cached_entry["summary"].get("workspace_dir") == str(root)
        ):
            entries[sid] = cached_entry
            continue
        data = _load_session_file(path, sid)
        if data is None:
            continue
        entries[sid] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "summary": _summary_for_workspace(data, root),
        }
        changed = True
    if set(cached_sessions) != set(entries):
        changed = True
    return entries, changed


def list_sessions(state: Any) -> list[dict[str, Any]]:
    """List sessions across known workspaces using a lightweight global cache."""
    known = _known_workspace_paths(state)
    with _SESSION_INDEX_LOCK:
        index = _read_session_index()
        old_workspaces = index.get("workspaces")
        if not isinstance(old_workspaces, dict):
            old_workspaces = {}
        new_workspaces: dict[str, Any] = {}
        dirty = set(old_workspaces) != set(known)
        for root_key, (root, data_dir) in known.items():
            cached_workspace = old_workspaces.get(root_key)
            if (
                not isinstance(cached_workspace, dict)
                or cached_workspace.get("data_dir") != str(data_dir)
            ):
                cached_workspace = None
                dirty = True
            entries, changed = _scan_workspace_sessions(
                root, data_dir, cached_workspace
            )
            if changed:
                dirty = True
            new_workspaces[root_key] = {
                "data_dir": str(data_dir),
                "sessions": entries,
            }
        if dirty:
            index["workspaces"] = new_workspaces
            _write_session_index(index)
        summaries = [
            dict(entry["summary"])
            for workspace in new_workspaces.values()
            for entry in workspace["sessions"].values()
            if isinstance(entry, dict) and isinstance(entry.get("summary"), dict)
        ]
    summaries.sort(
        key=lambda item: (
            str(item.get("updated_at") or ""),
            str(item.get("id") or ""),
        ),
        reverse=True,
    )
    return summaries


def delete_session(state: Any, session_id: str) -> bool:
    location = session_location(state, session_id)
    if location is None:
        return False
    try:
        Path(location["path"]).unlink()
    except OSError:
        return False
    _remove_index_session(Path(location["root"]), location["session_id"])
    return True


def rename_session(
    state: Any, session_id: str, title: str
) -> dict[str, Any] | None:
    """Persist a user-authored session title."""
    session, location = _load_session_with_location(state, session_id)
    if session is None or location is None:
        return None
    cleaned = clean_title(title, max_chars=MAX_RENAME_TITLE_CHARS)
    if not cleaned:
        raise ValueError("会话名称不能为空。")
    session["title"] = cleaned
    session["title_manual"] = True
    saved = _save_session_at_location(session, location, touch=False)
    return session_detail(saved)


def pin_session(
    state: Any, session_id: str, pinned: bool = True
) -> dict[str, Any] | None:
    """Pin or unpin a session without changing its recency ordering."""
    session, location = _load_session_with_location(state, session_id)
    if session is None or location is None:
        return None
    if pinned != bool(session.get("pinned_at")):
        session["pinned_at"] = _now() if pinned else None
        session = _save_session_at_location(session, location, touch=False)
    return session_detail(session)


def archive_session(
    state: Any, session_id: str, archived: bool = True
) -> dict[str, Any] | None:
    """Archive or restore a persisted session without deleting its history."""
    session, location = _load_session_with_location(state, session_id)
    if session is None or location is None:
        return None
    if archived != bool(session.get("archived_at")):
        session["archived_at"] = _now() if archived else None
        session = _save_session_at_location(session, location)
    return session_detail(session)


def session_detail(session: dict[str, Any]) -> dict[str, Any]:
    detail = dict(session)
    detail["messages"] = list(session.get("messages") or [])
    detail["files"] = list(session.get("files") or [])
    detail["pinned"] = bool(session.get("pinned_at"))
    detail.pop("turns", None)
    return detail


# ---------------------------------------------------------------------------
# Encrypted per-session attachments: token maps and turn artifacts
# ---------------------------------------------------------------------------


def _session_dir_name(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not SESSION_ID_RE.match(sid):
        raise ValueError("会话 ID 无效。")
    return sid


def session_tokens_path(
    state: Any, opencode_session_id: str, *, sessions_dir: Any = None
) -> Any:
    base = Path(sessions_dir) if sessions_dir is not None else sessions_root(state)
    digest = hashlib.sha256(str(opencode_session_id).encode("utf-8")).hexdigest()[:24]
    return base / "vaults" / f"{digest}.enc"


def artifacts_dir(
    state: Any, session_id: str, *, sessions_dir: Any = None
) -> Any:
    base = Path(sessions_dir) if sessions_dir is not None else sessions_root(state)
    path = base / "artifacts" / _session_dir_name(session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_turn_artifact(
    state: Any, session_id: str, artifact_id: str, payload: dict[str, Any], key: bytes
) -> str:
    """Encrypt one turn's local analysis artifact under the session directory."""
    from mgiaudit.masker import save_vault

    digest = hashlib.sha256(str(artifact_id).encode("utf-8")).hexdigest()[:24]
    target = artifacts_dir(state, session_id) / f"{digest}.enc"
    save_vault(payload, target, key)
    return str(artifact_id)


def load_turn_artifact(
    state: Any, session_id: str, artifact_id: str, key: bytes
) -> dict[str, Any] | None:
    from mgiaudit.masker import load_vault

    digest = hashlib.sha256(str(artifact_id).encode("utf-8")).hexdigest()[:24]
    target = artifacts_dir(state, session_id) / f"{digest}.enc"
    if not target.is_file():
        return None
    try:
        data = load_vault(target, key)
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def clear_session_artifacts(
    state: Any, session_id: str, *, sessions_dir: Any = None
) -> None:
    try:
        target = artifacts_dir(state, session_id, sessions_dir=sessions_dir)
    except ValueError:
        return
    shutil.rmtree(target, ignore_errors=True)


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


def compact_session(
    state: Any, session_id: str, messages: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """Create a local-only compaction checkpoint (user topics, no assistant data)."""
    from mgiaudit.harness import compact_session_summary

    session = load_session(state, session_id)
    if session is None:
        return None
    if messages is None:
        messages = list(session.get("messages") or [])
    summary = compact_session_summary(messages)
    summary["created_at"] = _now()
    session["compacted_summary"] = summary
    saved = save_session(state, session)
    return session_detail(saved)
