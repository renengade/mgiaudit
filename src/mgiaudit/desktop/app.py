"""mgiaudit native desktop backend daemon.

The daemon is a standard-library HTTP server that wraps the tested service
layer (``gui_service``, ``agent``, ``vault``) for the desktop/web workspace.
It can run in the background (``--serve``) and be reused by later launches, so
the terminal does not have to stay open.

Modules exposed over ``/api/*``:
  settings / workspace dir / close behavior / LLM API config
  workspace upload, files, previews, downloads
  xlsx inspect + mask, docx/pdf inspect + mask
  run restore, processed-workbook restore
  policy get/save/import/export/reset, audit list/download
  agent run (QA / file answer with local masking + restore; no report file)
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import io
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd

from mgiaudit import __version__
from mgiaudit import doc_mask
from mgiaudit import gui_service as svc
from mgiaudit.desktop import approvals as desktop_approvals
from mgiaudit.desktop import jobs as desktop_jobs
from mgiaudit.desktop import sessions as desktop_sessions
from mgiaudit.desktop import settings as desktop_settings
from mgiaudit.desktop import web as desktop_web
from mgiaudit.wincompat import popen_session_kwargs

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_UPLOADS_KEPT = 24
MAX_UPLOAD_CACHE_BYTES = 512 * 1024 * 1024
MAX_WORKSPACE_INSPECT_CACHE = 32
AUX_SHEETS = {"脱敏策略", "脱敏后结构"}
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MIME = "application/pdf"

_KIND_OPTIONS = [
    {
        "value": kind,
        "label": svc.GUI_KIND_LABELS[kind],
        "short": svc.GUI_SHORT_KIND_LABELS[kind],
        "help": svc.GUI_KIND_HELP[kind],
    }
    for kind in svc.GUI_KIND_ORDER
]


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:  # noqa: BLE001
            pass
    if isinstance(value, (str, list, dict)):
        return value
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # noqa: BLE001
            pass
    return str(value)


def json_dumps(payload: Any) -> bytes:
    return json.dumps(
        payload, ensure_ascii=False, default=_jsonable, separators=(",", ":")
    ).encode("utf-8")


def _cell(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    return _jsonable(value)


def frame_preview(df: pd.DataFrame, limit: int = 5) -> dict[str, Any]:
    head = df.head(max(1, int(limit)))
    return {
        "columns": [str(col) for col in head.columns],
        "rows": [
            [_cell(value) for value in row]
            for row in head.itertuples(index=False, name=None)
        ],
        "total_rows": int(len(df)),
    }


def _dtype_family(dtype: str) -> str:
    low = str(dtype or "").lower()
    if "datetime" in low or low.startswith("period"):
        return "datetime"
    if any(k in low for k in ("int", "float", "uint", "decimal")) or low.startswith(
        "bool"
    ):
        return "numeric"
    return "text"


def _allowed_kinds(dtype: str) -> list[str]:
    return list(svc.DTYPE_ALLOWED_KINDS.get(_dtype_family(dtype), svc.GUI_KIND_ORDER))


def _masked_sample_previews(
    masker: Any, col: dict[str, Any], allowed: list[str]
) -> dict[str, str]:
    value = col.get("sample")
    if value is None:
        return {kind: "" for kind in allowed}
    try:
        if pd.isna(value):
            return {kind: "" for kind in allowed}
    except (TypeError, ValueError):
        pass
    samples = {"keep": svc.sample_text(value)}
    for kind in allowed:
        if kind == "keep":
            continue
        try:
            masked = masker.preview_value(
                value,
                kind,
                str(col.get("name") or ""),
                str(col.get("type") or "generic"),
            )
            samples[kind] = svc.sample_text(masked)
        except Exception:  # noqa: BLE001 - a preview failure must not break inspection
            samples[kind] = ""
    return {kind: samples.get(kind, "") for kind in allowed}


def _clean_filename_header(raw: str | None) -> str:
    text = urllib.parse.unquote(raw or "").strip()
    text = text.replace("\\", "/").rsplit("/", 1)[-1]
    return svc.validate_source_filename(text)


def _validate_xlsx_name(filename: str) -> str:
    base = _clean_filename_header(filename)
    if not base.lower().endswith(".xlsx"):
        raise svc.GuiError("当前流程仅支持 .xlsx 文件，请先将文件另存为 .xlsx。")
    return base


def _normalise_policy_rows(rows: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        out.append(
            {
                "sheet": str(row.get("工作表", row.get("sheet", "")) or ""),
                "column": str(row.get("列名", row.get("column", "")) or ""),
                "kind": str(row.get("脱敏方式", row.get("kind", "")) or ""),
                "semantic": str(row.get("语义", row.get("semantic", "")) or ""),
                "note": str(row.get("说明", row.get("note", "")) or ""),
            }
        )
    return out


def _run_payload(record: svc.RunRecord) -> dict[str, Any]:
    meta = _read_json_file(_run_dir_checked(record.run_id) / "meta.json")
    return {
        "id": record.run_id,
        "created_at": record.created_at,
        "file_type": str(meta.get("file_type") or "excel"),
        "source_filename": record.source_filename,
        "masked_filename": record.masked_filename,
        "sheets": list(record.sheets),
        "rows": int(record.rows),
        "columns": int(record.columns),
        "restorable_count": int(record.restorable_count),
        "download_url": f"/api/runs/{record.run_id}/download",
    }


def _run_dir_checked(run_id: str) -> Path:
    if not isinstance(run_id, str) or not svc.RUN_ID_RE.fullmatch(run_id):
        raise svc.GuiError("无效的任务编号。")
    base = svc.runs_dir().resolve()
    target = (base / run_id).resolve()
    if target.parent != base or not target.is_dir():
        raise svc.GuiError("该任务记录不存在或已删除。")
    return target


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_saved_workbook(
    path: Path,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    previews: dict[str, dict[str, Any]] = {}
    policy_rows: list[dict[str, str]] = []
    if not path.is_file():
        return previews, policy_rows
    try:
        excel = pd.ExcelFile(path, engine="openpyxl")
    except Exception:  # noqa: BLE001
        return previews, policy_rows
    try:
        for sheet in excel.sheet_names:
            if sheet in AUX_SHEETS:
                continue
            try:
                frame = pd.read_excel(excel, sheet_name=sheet, nrows=5)
            except Exception:  # noqa: BLE001
                continue
            previews[str(sheet)] = frame_preview(frame, limit=5)
        try:
            pol = pd.read_excel(excel, sheet_name="脱敏策略")
            raw_rows = []
            for item in pol.to_dict(orient="records"):
                raw_rows.append(
                    {
                        str(k): ("" if _cell(v) == "" else str(_cell(v)))
                        for k, v in item.items()
                    }
                )
            policy_rows = _normalise_policy_rows(raw_rows)
        except Exception:  # noqa: BLE001
            policy_rows = []
    finally:
        excel.close()
    return previews, policy_rows


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _unique_path(directory: Path, filename: str) -> Path:
    base = Path(str(filename).replace("\\", "/").rsplit("/", 1)[-1] or "file")
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / base.name
    counter = 2
    while candidate.exists():
        candidate = directory / f"{base.stem}_{counter}{base.suffix}"
        counter += 1
    return candidate


def _classify_download(name: str) -> tuple[str, str]:
    low = name.lower()
    if (
        any(token in name for token in ("_restored", "_还原后", "_还原"))
        or "_restored" in low
    ):
        return "restored", "还原文件"
    if any(token in name for token in ("分析报告", "_report", "audit")) or low.endswith(
        ".jsonl"
    ):
        return "report", "报告/日志"
    if any(token in name for token in ("_masked", "_脱敏")) or "_masked" in low:
        return "masked", "脱敏文件"
    return "other", "其他文件"


# ---------------------------------------------------------------------------
# Application state
# ---------------------------------------------------------------------------


@dataclass
class DesktopState:
    config_path: Path | None = None
    config: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    layout: dict[str, Path] = field(default_factory=dict)
    uploads: dict[str, dict[str, Any]] = field(default_factory=dict)
    upload_order: list[str] = field(default_factory=list)
    upload_bytes: int = 0
    workspace_inspect_cache: dict[str, dict[str, Any]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    daemon_info: dict[str, Any] = field(default_factory=dict)
    wps_token: str = ""
    internal_token: str = ""
    web_mode: bool = False
    web_auth: Any = None
    session_approval_modes: dict[str, str] = field(default_factory=dict)


def _load_state_config(state: DesktopState) -> dict[str, Any]:
    cfg = svc.load_app_config(state.config_path)
    cfg.setdefault("audit", {})["log_file"] = str(state.layout["audit_log"])
    return cfg


def load_desktop_state(config_path: str | Path | None = None) -> DesktopState:
    settings = desktop_settings.load_settings()
    layout = desktop_settings.apply_workspace(settings)
    cfg_path = Path(config_path).expanduser().resolve() if config_path else None
    state = DesktopState(
        config_path=cfg_path,
        settings=settings,
        layout=layout,
        web_mode=desktop_web.web_mode_enabled(),
        web_auth=desktop_web.WebAuth(),
    )
    state.config = _load_state_config(state)
    return state


def _settings_payload(state: DesktopState) -> dict[str, Any]:
    from mgiaudit.harness import (
        harness_schema,
        load_workspace_harness,
        resolve_harness,
    )
    from mgiaudit.skills import list_skills

    data = desktop_settings.public_settings(state.settings)
    data["workspace"] = {
        "root": str(state.layout["root"]),
        "data": str(state.layout["data"]),
    }
    root = state.layout["root"]
    workspace_raw, ws_warnings = load_workspace_harness(root)
    resolved = resolve_harness(
        (state.settings or {}).get("harness"),
        workspace_raw,
        None,
        None,
        workspace_root=root,
        warnings=ws_warnings,
    )
    data["harness_effective"] = _resolved_harness_payload(resolved)
    data["harness_schema"] = harness_schema()
    data["skills"] = list_skills(root)
    data["daemon"] = dict(state.daemon_info)
    data["web_mode"] = bool(state.web_mode)
    data["auth_required"] = bool(
        state.web_auth is not None
        and (getattr(state.web_auth, "required", False) or state.web_auth.enabled)
    )
    return data


def _resolved_harness_payload(resolved: dict[str, Any]) -> dict[str, Any]:
    return {
        "harness": resolved.get("harness") or {},
        "layers": resolved.get("layers") or [],
        "sources": [
            str(layer.get("name") or "")
            for layer in (resolved.get("layers") or [])
            if isinstance(layer, dict) and layer.get("name")
        ],
        "overridden_fields": list(resolved.get("overridden_fields") or []),
        "warnings": list(resolved.get("warnings") or []),
        "workspace_instructions_sources": list(
            resolved.get("workspace_instructions_sources") or []
        ),
        "workspace_instructions_loaded": bool(resolved.get("workspace_instructions")),
    }


def resolve_state_harness(
    state: DesktopState,
    *,
    session: dict[str, Any] | None = None,
    request_override: Any = None,
) -> dict[str, Any]:
    """Resolve layered harness for one request (backend authority)."""
    from mgiaudit.harness import load_workspace_harness, resolve_harness

    root = state.layout["root"]
    workspace_raw, ws_warnings = load_workspace_harness(root)
    return resolve_harness(
        (state.settings or {}).get("harness"),
        workspace_raw,
        (session or {}).get("harness_override"),
        request_override if isinstance(request_override, dict) else None,
        workspace_root=root,
        warnings=ws_warnings,
    )


def harness_preview_payload(state: DesktopState) -> dict[str, Any]:
    """Return effective harness layers and the assembled prompts (local view)."""
    from mgiaudit.agent import SYSTEM_DIRECT, SYSTEM_INTERPRET, SYSTEM_PLAN
    from mgiaudit.harness import (
        build_file_harness_instructions,
        build_qa_system_prompt,
        harness_schema,
    )
    from mgiaudit.skills import list_skills

    resolved = resolve_state_harness(state)
    harness = resolved["harness"]
    workspace = resolved["workspace_instructions"]
    return {
        "effective": _resolved_harness_payload(resolved),
        "schema": harness_schema(),
        "skills": list_skills(state.layout["root"]),
        "prompts": {
            "qa": build_qa_system_prompt(harness, workspace_instructions=workspace),
            "plan": SYSTEM_PLAN
            + "\n\n"
            + build_file_harness_instructions(
                harness, "plan", workspace_instructions=workspace
            ),
            "direct": SYSTEM_DIRECT
            + "\n\n"
            + build_file_harness_instructions(
                harness, "direct", workspace_instructions=workspace
            ),
            "interpret": SYSTEM_INTERPRET
            + "\n\n"
            + build_file_harness_instructions(
                harness, "interpret", workspace_instructions=workspace
            ),
        },
    }


def bootstrap_payload(state: DesktopState) -> dict[str, Any]:
    return {
        "app": {
            "name": "mgiaudit",
            "version": __version__,
            "tagline": "本地优先的 Excel / 文档脱敏与还原工作台",
            "supported": [".xlsx", ".xls", ".docx", ".pdf"],
        },
        "kind_options": _KIND_OPTIONS,
        "runs": [_run_payload(record) for record in svc.list_runs()],
        "sessions": desktop_sessions.list_sessions(state),
        "settings": _settings_payload(state),
        "commands": [
            {"name": "new", "desc": "新建会话", "usage": "/new"},
            {"name": "mask", "desc": "打开工作簿脱敏", "usage": "/mask [文件]"},
            {"name": "restore", "desc": "打开还原中心", "usage": "/restore"},
            {
                "name": "analyze",
                "desc": "基于输入文件回答你的问题",
                "usage": "/analyze <问题>",
            },
            {"name": "files", "desc": "查看已生成/下载文件", "usage": "/files"},
            {"name": "policy", "desc": "配置默认脱敏策略", "usage": "/policy"},
            {"name": "audit", "desc": "查看本机脱敏与还原日志", "usage": "/audit"},
            {"name": "model", "desc": "配置 LLM API 连接", "usage": "/model"},
            {
                "name": "workspace",
                "desc": "切换本地工作区目录",
                "usage": "/workspace [目录]",
            },
            {
                "name": "prefs",
                "desc": "打开偏好设置（语言、主题、缩放与会话输入）",
                "usage": "/prefs",
            },
            {"name": "clear", "desc": "清空当前会话", "usage": "/clear"},
            {
                "name": "compact",
                "desc": "压缩当前会话上下文",
                "usage": "/compact",
            },
            {
                "name": "skill",
                "desc": "按技能指令执行（如 /skill reconcile 问题）",
                "usage": "/skill <id> <问题>",
            },
            {"name": "help", "desc": "查看可用命令与 @ 文件用法", "usage": "/help"},
        ],
    }


def _upload_entry_bytes(entry: dict[str, Any]) -> int:
    data = entry.get("data")
    return len(data) if isinstance(data, (bytes, bytearray)) else 0


def _remember_upload(state: DesktopState, file_id: str, entry: dict[str, Any]) -> None:
    size = _upload_entry_bytes(entry)
    with state.lock:
        state.uploads[file_id] = entry
        state.upload_order.append(file_id)
        state.upload_bytes += size
        while len(state.upload_order) > MAX_UPLOADS_KEPT or (
            state.upload_bytes > MAX_UPLOAD_CACHE_BYTES and len(state.upload_order) > 1
        ):
            old = state.upload_order.pop(0)
            old_entry = state.uploads.pop(old, None)
            if old_entry is not None:
                state.upload_bytes -= _upload_entry_bytes(old_entry)
        state.upload_bytes = max(0, state.upload_bytes)


def _import_workspace_file(state: DesktopState, data: bytes, filename: str) -> str:
    """Return a workspace-relative name for ``data`` without duplicating files.

    If the workspace already contains an identical file (same name and bytes,
    or same bytes under another top-level name) that existing file is reused.
    Otherwise the file is written once into the workspace root.
    """
    root = state.layout["root"].resolve()
    base = Path(str(filename).replace("\\", "/").rsplit("/", 1)[-1] or "file").name
    with state.lock:
        exact = root / base
        if exact.is_file():
            try:
                if exact.stat().st_size == len(data) and exact.read_bytes() == data:
                    return base
            except OSError:
                pass
        try:
            for item in root.iterdir():
                if not item.is_file() or item.name.startswith("."):
                    continue
                try:
                    if item.stat().st_size != len(data):
                        continue
                    if item.read_bytes() == data:
                        return item.name
                except OSError:
                    continue
        except OSError:
            pass
        target = _unique_path(root, base)
        _write_private(target, data)
        return target.relative_to(root).as_posix()


def _write_output(state: DesktopState, filename: str, data: bytes) -> tuple[str, str]:
    """Save a generated result directly in the workspace root (single copy)."""
    with state.lock:
        root = state.layout["root"]
        target = _unique_path(root, filename)
        _write_private(target, data)
        rel = target.relative_to(root).as_posix()
        return target.name, rel


def _workspace_file_url(rel: str, download: bool = False) -> str:
    query = urllib.parse.urlencode(
        {"path": rel, **({"download": "1"} if download else {})}
    )
    return f"/api/workspace/file?{query}"


def workspace_file_payload(state: DesktopState, rel: str) -> Path:
    text = str(rel or "").strip()
    if not text:
        raise svc.GuiError("缺少文件路径。")
    root = state.layout["root"].resolve()
    candidate = Path(text)
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if target != root and root not in target.parents:
        raise svc.GuiError("文件路径必须位于当前本地工作区内。")
    if not target.is_file():
        raise svc.GuiError("文件不存在或已被移除。")
    return target


def _is_hidden_workspace_rel(rel: str) -> bool:
    return any(part.startswith(".") for part in Path(rel).parts)


def workspace_files(state: DesktopState, query: str = "") -> list[dict[str, Any]]:
    root = state.layout["root"].resolve()
    entries: list[dict[str, Any]] = []
    q = str(query or "").strip().lower()
    try:
        candidates = root.rglob("*")
    except OSError:
        return []
    scanned = 0
    for path in candidates:
        scanned += 1
        if scanned > 4000:
            break
        if not path.is_file():
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            continue
        if _is_hidden_workspace_rel(rel):
            continue
        if q and q not in path.name.lower() and q not in rel.lower():
            continue
        kind, label = _classify_download(path.name)
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append(
            {
                "path": rel,
                "name": path.name,
                "kind": kind,
                "kind_label": label,
                "size": int(stat.st_size),
                "modified_at": datetime.fromtimestamp(stat.st_mtime).isoformat(
                    timespec="seconds"
                ),
                "download_url": _workspace_file_url(rel, download=True),
                "preview_url": f"/api/workspace/file/preview?{urllib.parse.urlencode({'path': rel})}",
            }
        )
    entries.sort(key=lambda item: item["modified_at"], reverse=True)
    return entries


def _workspace_browse_shortcuts(state: DesktopState) -> list[dict[str, str]]:
    shortcuts: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(label: str, raw_path: Any) -> None:
        try:
            path = Path(raw_path).expanduser().resolve()
        except OSError:
            return
        key = str(path)
        if key in seen or not path.is_dir():
            return
        seen.add(key)
        shortcuts.append({"label": label, "path": key})

    add("当前工作区", state.layout["root"])
    add("主目录", Path.home())
    if desktop_settings._is_wsl():
        for drive in "cdefghijklmnopqrstuvwxyz":
            base = Path("/mnt") / drive
            if (base / "Users").is_dir():
                add(f"{drive.upper()} 盘", base)
    add("根目录", Path("/"))
    return shortcuts


_NATIVE_PICKER_LOCK = threading.Lock()


def _windows_powershell() -> str | None:
    """Return a PowerShell executable for native Windows folder dialogs."""
    if os.name == "nt":
        for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
            found = shutil.which(name)
            if found:
                return found
        return None
    if desktop_settings._is_wsl():
        candidates = [
            shutil.which("powershell.exe"),
            "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
            shutil.which("pwsh.exe"),
        ]
        for candidate in candidates:
            if candidate and Path(candidate).is_file():
                return str(candidate)
    return None


def _picker_initial_windows_path(initial: str) -> str:
    raw = str(initial or "").strip()
    if os.name == "nt":
        return raw
    if not desktop_settings._is_wsl():
        return ""
    if re.match(r"^[A-Za-z]:[\\/]", raw):
        return raw
    if raw:
        try:
            converted = subprocess.run(
                ["wslpath", "-w", raw],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            value = converted.stdout.strip()
            if isinstance(value, bytes):
                value = value.decode("utf-8", errors="replace")
            if converted.returncode == 0 and re.match(r"^[A-Za-z]:[\\/]", value):
                return value
        except OSError:
            pass
    try:
        docs = desktop_settings._windows_documents_dir()
    except Exception:  # noqa: BLE001
        docs = None
    if docs is not None:
        win = _windows_path_for(docs)
        if win and re.match(r"^[A-Za-z]:[\\/]", win):
            return win
    return ""


def _windows_to_wsl_path(value: str) -> str:
    raw = str(value or "").strip().strip('"')
    if not raw or os.name == "nt" or not desktop_settings._is_wsl():
        return raw
    try:
        converted = subprocess.run(
            ["wslpath", "-u", raw],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        value = converted.stdout.strip()
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if converted.returncode == 0 and value:
            return value
    except OSError:
        pass
    converted_path = desktop_settings._windows_drive_to_wsl_path(raw)
    return str(converted_path) if converted_path is not None else raw


_WINDOWS_FOLDER_PICKER_CS = r"""
using System;
using System.Runtime.InteropServices;

public class MgiAuditFolderPicker
{
    [ComImport]
    [Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
    public class FileOpenDialog
    {
    }

    [ComImport]
    [Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IShellItem
    {
        [PreserveSig]
        int BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
        [PreserveSig]
        int GetParent(out IShellItem ppsi);
        [PreserveSig]
        int GetDisplayName(uint sigdnName, out IntPtr ppszName);
        [PreserveSig]
        int GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
        [PreserveSig]
        int Compare(IShellItem psi, uint hint, out int piOrder);
    }

    [ComImport]
    [Guid("d57c7288-d4ad-4768-be02-9d969532d960")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    public interface IFileOpenDialog
    {
        [PreserveSig]
        int Show(IntPtr parent);
        void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
        void SetFileTypeIndex(uint iFileType);
        void GetFileTypeIndex(out uint piFileType);
        void Advise(IntPtr pfde, out uint pdwCookie);
        void Unadvise(uint dwCookie);
        void SetOptions(uint fos);
        void GetOptions(out uint pfos);
        void SetDefaultFolder(IShellItem psi);
        void SetFolder(IShellItem psi);
        void GetFolder(out IShellItem ppsi);
        void GetCurrentSelection(out IShellItem ppsi);
        void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
        void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
        void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
        void GetResult(out IShellItem ppsi);
        void AddPlace(IShellItem psi, int fdap);
        void SetDefaultExtension([MarshalAs(UnmanagedType.LPWStr)] string pszDefaultExtension);
        void Close(int hr);
        void SetClientGuid(ref Guid guid);
        void ClearClientData();
        void SetFilter(IntPtr pFilter);
        void GetResults(out IntPtr ppenum);
        void GetSelectedItems(out IntPtr ppsai);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    private static extern void SHCreateItemFromParsingName(
        [MarshalAs(UnmanagedType.LPWStr)] string pszPath,
        IntPtr pbc,
        ref Guid riid,
        [MarshalAs(UnmanagedType.Interface)] out IShellItem ppv);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [DllImport("user32.dll")]
    private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);

    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    private static void EnableDpiAwareness()
    {
        IntPtr perMonitorV2 = new IntPtr(-4);
        try
        {
            SetProcessDpiAwarenessContext(perMonitorV2);
        }
        catch (EntryPointNotFoundException)
        {
        }
        catch (DllNotFoundException)
        {
        }
        try
        {
            SetThreadDpiAwarenessContext(perMonitorV2);
        }
        catch (EntryPointNotFoundException)
        {
        }
        catch (DllNotFoundException)
        {
        }
        try
        {
            SetProcessDPIAware();
        }
        catch (EntryPointNotFoundException)
        {
        }
        catch (DllNotFoundException)
        {
        }
    }

    public static string Pick(string initial, string title)
    {
        EnableDpiAwareness();
        IFileOpenDialog dialog = (IFileOpenDialog)new FileOpenDialog();
        try
        {
            uint options;
            dialog.GetOptions(out options);
            dialog.SetOptions(options | 0x20u | 0x40u | 0x800u | 0x8u);
            if (!string.IsNullOrEmpty(title))
            {
                dialog.SetTitle(title);
            }
            if (!string.IsNullOrEmpty(initial))
            {
                try
                {
                    Guid iid = new Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe");
                    IShellItem folder;
                    SHCreateItemFromParsingName(initial, IntPtr.Zero, ref iid, out folder);
                    if (folder != null)
                    {
                        dialog.SetFolder(folder);
                        Marshal.ReleaseComObject(folder);
                    }
                }
                catch (Exception)
                {
                }
            }
            int hr = dialog.Show(GetForegroundWindow());
            if (hr == unchecked((int)0x800704C7))
            {
                return "";
            }
            if (hr < 0)
            {
                Marshal.ThrowExceptionForHR(hr);
            }
            IShellItem selected;
            dialog.GetResult(out selected);
            if (selected == null)
            {
                return "";
            }
            try
            {
                IntPtr buffer;
                int nameHr = selected.GetDisplayName(0x80058000u, out buffer);
                if (nameHr < 0 || buffer == IntPtr.Zero)
                {
                    return "";
                }
                try
                {
                    return Marshal.PtrToStringUni(buffer) ?? "";
                }
                finally
                {
                    Marshal.FreeCoTaskMem(buffer);
                }
            }
            finally
            {
                Marshal.ReleaseComObject(selected);
            }
        }
        finally
        {
            Marshal.ReleaseComObject(dialog);
        }
    }
}
"""


def _pick_windows_directory(initial: str = "") -> dict[str, Any]:
    """Open the modern Windows Explorer-style folder picker and return path."""
    powershell = _windows_powershell()
    if not powershell:
        return {"available": False, "native": False, "cancelled": False, "path": ""}
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "Add-Type -TypeDefinition @'\n" + _WINDOWS_FOLDER_PICKER_CS + "\n'@\n"
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
        "$result = [MgiAuditFolderPicker]::Pick("
        "[string]$env:MGIAUDIT_PICKER_INITIAL, "
        "'选择工作区目录 - MGI Audit')\n"
        "if ($result) { [Console]::Out.Write([string]$result) }\n"
    )
    env = dict(os.environ)
    env["MGIAUDIT_PICKER_INITIAL"] = _picker_initial_windows_path(initial)
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-STA",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            env=env,
            capture_output=True,
            timeout=300,
            check=False,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "native": False,
            "cancelled": False,
            "path": "",
            "error": "目录选择超时。",
        }
    except OSError as exc:
        return {
            "available": False,
            "native": False,
            "cancelled": False,
            "path": "",
            "error": f"无法打开目录选择窗口：{exc}",
        }
    if proc.returncode != 0:
        return {
            "available": False,
            "native": False,
            "cancelled": False,
            "path": "",
            "error": "Windows 目录选择窗口打开失败。",
        }
    raw = proc.stdout or b""
    selected = raw.decode("utf-8", errors="replace").strip().strip('"')
    if not selected:
        return {"available": True, "native": True, "cancelled": True, "path": ""}
    return {
        "available": True,
        "native": True,
        "cancelled": False,
        "path": selected,
    }


def pick_workspace_directory(state: DesktopState, initial: str = "") -> dict[str, Any]:
    """Open a native folder dialog on Windows/WSL; other platforms fall back."""
    del state
    if os.environ.get("MGIAUDIT_DISABLE_NATIVE_FOLDER_PICKER", "").strip() == "1":
        return {"available": False, "native": False, "cancelled": False, "path": ""}
    if not _NATIVE_PICKER_LOCK.acquire(blocking=False):
        raise svc.GuiError("目录选择窗口已打开，请先完成选择。")
    try:
        result = _pick_windows_directory(initial)
    finally:
        _NATIVE_PICKER_LOCK.release()
    if result.get("native") and not result.get("cancelled") and result.get("path"):
        result["win_path"] = str(result["path"])
        result["path"] = _windows_to_wsl_path(str(result["path"]))
    return result


def browse_workspace_directories(
    state: DesktopState, raw_path: str = ""
) -> dict[str, Any]:
    """List subdirectories for the workspace folder picker."""
    text = str(raw_path or "").strip().strip('"')
    root = Path(state.layout["root"]).resolve()
    if not text:
        target = root
    else:
        converted = (
            desktop_settings._windows_drive_to_wsl_path(text)
            if desktop_settings._is_wsl()
            else None
        )
        if converted is not None:
            candidate = converted
        else:
            candidate = Path(text).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
        try:
            target = candidate.resolve()
        except OSError as exc:
            raise svc.GuiError(f"无法访问目录：{exc}") from exc
    if not target.exists():
        raise svc.GuiError("目录不存在，请检查路径后重试。")
    if not target.is_dir():
        raise svc.GuiError("该路径不是文件夹。")
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        raise svc.GuiError(f"无法读取目录：{exc}") from exc
    dirs: list[dict[str, str]] = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        dirs.append({"name": entry.name, "path": str(entry)})
    dirs.sort(key=lambda item: item["name"].casefold())
    parent = str(target.parent) if target.parent != target else ""
    return {
        "path": str(target),
        "parent": parent,
        "dirs": dirs[:500],
        "shortcuts": _workspace_browse_shortcuts(state),
    }


def _managed_workspace_path(state: DesktopState, rel: str) -> Path:
    path = workspace_file_payload(state, rel)
    root = state.layout["root"].resolve()
    rel_path = path.relative_to(root).as_posix()
    if _is_hidden_workspace_rel(rel_path):
        raise svc.GuiError("不支持管理隐藏文件。")
    return path


def _windows_path_for(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["wslpath", "-w", str(path)],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        value = result.stdout.strip()
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if result.returncode == 0 and value:
            return value
    except OSError:
        pass
    parts = path.parts
    if len(parts) >= 4 and parts[1] == "mnt" and len(parts[2]) == 1:
        return f"{parts[2].upper()}:\\" + "\\".join(parts[3:])
    return None


def reveal_workspace_file(state: DesktopState, rel: str) -> dict[str, Any]:
    path = _managed_workspace_path(state, rel)
    if os.environ.get("MGIAUDIT_DISABLE_OPEN") == "1":
        return {
            "ok": True,
            "opened": False,
            "path": str(path),
            "message": "已定位文件位置（测试模式未打开文件管理器）。",
        }
    try:
        if sys.platform == "win32":
            subprocess.Popen(
                ["explorer", f"/select,{path}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_session_kwargs(),
            )
            return {"ok": True, "opened": True, "path": str(path)}
        try:
            is_wsl = (
                "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
            )
        except OSError:
            is_wsl = False
        explorer = shutil.which("explorer.exe")
        if is_wsl and explorer:
            win_path = _windows_path_for(path)
            if win_path:
                subprocess.Popen(
                    [explorer, f"/select,{win_path}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **popen_session_kwargs(),
                )
                return {"ok": True, "opened": True, "path": str(path)}
        if sys.platform == "darwin" and shutil.which("open"):
            subprocess.Popen(
                ["open", "-R", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_session_kwargs(),
            )
            return {"ok": True, "opened": True, "path": str(path)}
        for name in ("xdg-open", "nautilus", "dolphin", "thunar", "nemo"):
            executable = shutil.which(name)
            if not executable:
                continue
            args = [executable, str(path.parent)]
            if name == "xdg-open":
                args = [executable, str(path.parent)]
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **popen_session_kwargs(),
            )
            return {"ok": True, "opened": True, "path": str(path)}
        return {
            "ok": False,
            "error": "未找到可用的文件管理器（xdg-open / explorer.exe）。",
        }
    except OSError as exc:
        return {"ok": False, "error": f"打开文件位置失败：{exc}"}


def delete_workspace_file(state: DesktopState, rel: str) -> dict[str, Any]:
    path = _managed_workspace_path(state, rel)
    try:
        path.unlink()
    except OSError as exc:
        raise svc.GuiError(f"删除文件失败：{exc}") from exc
    return {"ok": True, "path": rel, "name": path.name}


def rename_workspace_file(
    state: DesktopState, rel: str, new_name: str
) -> dict[str, Any]:
    path = _managed_workspace_path(state, rel)
    raw = str(new_name or "").strip()
    if not raw:
        raise svc.GuiError("请输入新的文件名。")
    if raw in {".", ".."} or raw.endswith("."):
        raise svc.GuiError("文件名格式无效。")
    if (
        any(ch in raw for ch in ("/", "\\", "\x00"))
        or any(ord(ch) < 32 for ch in raw)
        or any(ch in raw for ch in '<>:"|?*')
    ):
        raise svc.GuiError('文件名包含非法字符（/ \\ : * ? " < > |）。')
    # Keep the original extension when the user only types a new base name.
    if path.suffix and not Path(raw).suffix:
        raw = raw + path.suffix
    if len(raw) > 240:
        raise svc.GuiError("文件名过长。")
    target = path.parent / raw
    if target.exists() and target.resolve() != path:
        raise svc.GuiError("同名文件已存在。")
    try:
        path.rename(target)
    except OSError as exc:
        raise svc.GuiError(f"重命名失败：{exc}") from exc
    root = state.layout["root"].resolve()
    try:
        new_rel = target.resolve().relative_to(root).as_posix()
    except ValueError as exc:
        raise svc.GuiError("重命名后的文件不在工作区内。") from exc
    return {"ok": True, "path": new_rel, "old_path": rel, "name": target.name}


def _preview_xlsx_bytes(data: bytes, limit: int = 5) -> dict[str, Any]:
    try:
        excel = pd.ExcelFile(io.BytesIO(data), engine="openpyxl")
    except Exception:  # noqa: BLE001
        return {"kind": "xlsx", "sheets": []}
    sheets: list[dict[str, Any]] = []
    try:
        for sheet in excel.sheet_names[:6]:
            if sheet in AUX_SHEETS:
                continue
            try:
                frame = pd.read_excel(excel, sheet_name=sheet, nrows=limit)
            except Exception:  # noqa: BLE001
                continue
            item = frame_preview(frame, limit=limit)
            item["sheet"] = str(sheet)
            sheets.append(item)
    finally:
        excel.close()
    return {"kind": "xlsx", "sheets": sheets}


def _preview_workspace_file(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    base = {"name": path.name, "size": int(path.stat().st_size)}
    if suffix == ".xlsx":
        return {**base, **_preview_xlsx_bytes(path.read_bytes(), limit=8)}
    if suffix == ".jsonl" or suffix in {
        ".txt",
        ".csv",
        ".json",
        ".md",
        ".yaml",
        ".yml",
    }:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                text = handle.read(4000)
        except OSError as exc:
            return {**base, "kind": "text", "text": f"无法读取：{exc}"}
        return {**base, "kind": "text", "text": text}
    if suffix == ".docx":
        try:
            import zipfile

            with zipfile.ZipFile(path) as zf:
                xml = zf.read("word/document.xml").decode("utf-8", "replace")
            text = re.sub(r"<[^>]+>", "", xml)[:3000]
        except Exception:  # noqa: BLE001
            text = ""
        return {**base, "kind": "docx", "text": text}
    if suffix == ".pdf":
        return {**base, "kind": "pdf", "note": "PDF 文件，请下载后查看。"}
    return {
        **base,
        "kind": "binary",
        "note": "该文件类型暂不支持页面内预览，请下载查看。",
    }


def _tabular_text_to_xlsx(data: bytes, source_filename: str) -> tuple[bytes, str]:
    """Convert a CSV/TXT table to a one-sheet workbook for local inspection."""
    last_error: Exception | None = None
    frame: pd.DataFrame | None = None
    for encoding in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            frame = pd.read_csv(io.BytesIO(data), encoding=encoding)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    if frame is None:
        raise svc.GuiError(f"无法读取表格文件：{last_error}")
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name="Sheet1", index=False)
    return buffer.getvalue(), Path(source_filename).stem + ".xlsx"


# ---------------------------------------------------------------------------
# Workbook inspect + mask (XLSX)
# ---------------------------------------------------------------------------


def inspect_upload(state: DesktopState, data: bytes, filename: str) -> dict[str, Any]:
    if not data:
        raise svc.GuiError("文件内容为空。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise svc.GuiError("文件过大（上限 200 MB）。")
    raw_base = _clean_filename_header(filename)
    suffix = Path(raw_base).suffix.lower()
    if suffix == ".xls":
        data, raw_base = svc.convert_xls_bytes(data, raw_base)
    elif suffix in {".csv", ".txt"}:
        data, raw_base = _tabular_text_to_xlsx(data, raw_base)
    base = _validate_xlsx_name(raw_base)
    infos = svc.inspect_workbook(data, base, state.config, include_samples=True)
    states = svc.initial_states(infos)
    file_id = secrets.token_urlsafe(12)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "xlsx",
            "data": data,
            "filename": base,
            "infos": infos,
            "created": time.time(),
        },
    )
    from mgiaudit.masker import Masker

    sheets: list[dict[str, Any]] = []
    for info in infos:
        columns: list[dict[str, Any]] = []
        preview_masker = Masker(
            state.config,
            salt="mgiaudit-sample-preview",
            sheet_name=str(info["sheet"]),
        )
        for col in info["columns"]:
            sample_text, sample_row = svc.column_sample(col)
            allowed = _allowed_kinds(col.get("dtype", ""))
            columns.append(
                {
                    "name": str(col["name"]),
                    "index": int(col.get("index", 0)),
                    "dtype": str(col.get("dtype", "")),
                    "family": _dtype_family(col.get("dtype", "")),
                    "non_null": int(col.get("non_null", 0)),
                    "unique": int(col.get("unique", 0)),
                    "kind": str(col.get("kind", "keep")),
                    "sample": sample_text,
                    "sample_row": sample_row,
                    "masked_samples": _masked_sample_previews(
                        preview_masker, col, allowed
                    ),
                    "allowed": allowed,
                }
            )
        sheets.append(
            {
                "sheet": str(info["sheet"]),
                "rows": int(info["rows"]),
                "cols": int(info["cols"]),
                "sample_row": int(info.get("sample_row", 0)),
                "columns": columns,
            }
        )
    return {
        "file_id": file_id,
        "filename": base,
        "output_name": svc.default_output_name(base),
        "sheets": sheets,
        "states": states,
        "counts": svc.count_policies(infos, states),
    }


def _clean_states(raw_states: Any) -> dict[str, dict[str, dict[str, str]]]:
    if not isinstance(raw_states, dict):
        raise svc.GuiError("缺少脱敏策略配置。")
    cleaned: dict[str, dict[str, dict[str, str]]] = {}
    for sheet, per_column in raw_states.items():
        if not isinstance(per_column, dict):
            raise svc.GuiError("脱敏策略格式不正确。")
        sheet_states: dict[str, dict[str, str]] = {}
        for column, policy in per_column.items():
            if not isinstance(policy, dict):
                raise svc.GuiError("脱敏策略格式不正确。")
            sheet_states[str(column)] = {
                "kind": str(policy.get("kind", "")).strip(),
                "type": "generic",
                "note": str(policy.get("note", "") or ""),
            }
        cleaned[str(sheet)] = sheet_states
    return cleaned


def mask_upload(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    file_id = str(payload.get("file_id") or "")
    with state.lock:
        upload = state.uploads.get(file_id)
    if upload is None or upload.get("kind", "xlsx") != "xlsx":
        raise svc.GuiError("上传会话已过期，请重新选择文件。")

    infos = upload["infos"]
    raw_selected = payload.get("selected_sheets")
    if raw_selected is None:
        selected_infos = list(infos)
    else:
        if not isinstance(raw_selected, list):
            raise svc.GuiError("工作表选择格式不正确。")
        selected = {str(name) for name in raw_selected}
        selected_infos = [info for info in infos if str(info["sheet"]) in selected]
    if not selected_infos:
        raise svc.GuiError("请至少选择一个工作表。")

    states = _clean_states(payload.get("states"))
    filename = str(upload["filename"])
    output_name = svc.validate_output_name(
        str(payload.get("output_name") or svc.default_output_name(filename)),
        filename,
    )
    artifact = svc.generate_masked_workbook(
        upload["data"], filename, state.config, selected_infos, states, output_name
    )
    saved_name, saved_rel = _write_output(state, artifact.output_name, artifact.content)
    svc.bind_run_output(artifact.run_id, saved_rel, state.layout["root"])
    run_record = next((r for r in svc.list_runs() if r.run_id == artifact.run_id), None)
    previews = {
        str(sheet): frame_preview(frame, limit=5)
        for sheet, frame in artifact.preview_samples.items()
    }
    return {
        "run_id": artifact.run_id,
        "source_filename": artifact.source_filename,
        "output_name": artifact.output_name,
        "saved_name": saved_name,
        "saved_path": saved_rel,
        "download_url": f"/api/runs/{artifact.run_id}/download",
        "file_url": _workspace_file_url(saved_rel, download=True),
        "summary": artifact.summary,
        "kept_columns": [
            {"sheet": sheet, "column": column}
            for sheet, column in artifact.kept_columns
        ],
        "sheet_rows": {str(k): int(v) for k, v in artifact.sheet_rows.items()},
        "preview_row_counts": {
            str(k): int(v) for k, v in artifact.preview_row_counts.items()
        },
        "policy_rows": _normalise_policy_rows(artifact.policy_rows),
        "previews": previews,
        "restore_available": bool(artifact.restore_available),
        "run": _run_payload(run_record) if run_record is not None else None,
    }


def run_detail(state: DesktopState, run_id: str) -> dict[str, Any]:
    run_dir = _run_dir_checked(run_id)
    records = {record.run_id: record for record in svc.list_runs()}
    record = records.get(run_id)
    if record is None:
        raise svc.GuiError("该任务记录不完整或已损坏。")
    meta = _read_json_file(run_dir / "meta.json")
    previews, policy_rows = _read_saved_workbook(svc.resolve_run_masked_path(run_id))
    if not policy_rows:
        policy_rows = _normalise_policy_rows(meta.get("policy_rows"))
    file_type = str(meta.get("file_type") or "excel")
    fields = meta.get("fields") or []
    return {
        "run": _run_payload(record),
        "meta": {
            "created_at": str(meta.get("created_at") or record.created_at),
            "file_type": file_type,
            "sheet_map": meta.get("sheet_map") or {},
            "restorable": meta.get("restorable") or [],
            "masked_size": int(meta.get("masked_size") or 0),
            "fields": fields,
            "ocr_used": bool(meta.get("ocr_used")),
        },
        "previews": previews,
        "policy_rows": policy_rows,
        "download_url": f"/api/runs/{run_id}/download",
    }


def run_download_path(run_id: str) -> tuple[Path, str]:
    run_dir = _run_dir_checked(run_id)
    meta = _read_json_file(run_dir / "meta.json")
    path = svc.resolve_run_masked_path(run_id)
    filename = str(meta.get("masked_filename") or path.name or f"{run_id}.xlsx")
    return path, filename


# ---------------------------------------------------------------------------
# Document masking (Word / PDF + OCR)
# ---------------------------------------------------------------------------


def doc_inspect_upload(
    state: DesktopState, data: bytes, filename: str
) -> dict[str, Any]:
    base = _clean_filename_header(filename)
    kind = svc.source_kind(base)
    if kind not in {"word", "pdf"}:
        raise svc.GuiError("请选择 .docx 或 .pdf 文档。")
    if not data:
        raise svc.GuiError("文件内容为空。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise svc.GuiError("文件过大（上限 200 MB）。")
    info = svc.inspect_document(data, base, state.config)
    file_id = secrets.token_urlsafe(12)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "doc",
            "file_kind": kind,
            "data": data,
            "filename": base,
            "info": info,
            "created": time.time(),
        },
    )
    safe_info = _jsonable(info)
    if isinstance(safe_info, dict):
        text = str(safe_info.get("text") or "")
        if len(text) > 6000:
            safe_info["text"] = text[:6000] + "\n…（预览已截断）"
    return {
        "file_id": file_id,
        "filename": base,
        "file_kind": kind,
        "output_name": svc.default_output_name(base),
        "info": safe_info,
    }


def inspect_workspace_upload(state: DesktopState, rel_path: str) -> dict[str, Any]:
    """Inspect a workspace file in place without round-tripping its bytes."""
    target = workspace_file_payload(state, rel_path)
    try:
        stat = target.stat()
    except OSError as exc:
        raise svc.GuiError("无法读取工作区文件。") from exc
    if stat.st_size > MAX_UPLOAD_BYTES:
        raise svc.GuiError("文件过大（上限 200 MB）。")
    suffix = target.suffix.lower()
    if suffix not in {".xlsx", ".xls", ".csv", ".txt", ".docx", ".pdf"}:
        raise svc.GuiError("该文件类型不支持在聊天框中解析。")
    cache_key = f"{target}|{stat.st_size}|{stat.st_mtime_ns}"
    with state.lock:
        cached = state.workspace_inspect_cache.get(cache_key)
        if cached and cached.get("file_id") in state.uploads:
            return cached
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise svc.GuiError("无法读取工作区文件。") from exc
    filename = urllib.parse.quote(target.name)
    if suffix in {".docx", ".pdf"}:
        result = doc_inspect_upload(state, data, filename)
    else:
        result = inspect_upload(state, data, filename)
    with state.lock:
        state.workspace_inspect_cache[cache_key] = result
        while len(state.workspace_inspect_cache) > MAX_WORKSPACE_INSPECT_CACHE:
            state.workspace_inspect_cache.pop(next(iter(state.workspace_inspect_cache)))
    return result


def doc_mask_upload(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    file_id = str(payload.get("file_id") or "")
    with state.lock:
        upload = state.uploads.get(file_id)
    if upload is None or upload.get("kind") != "doc":
        raise svc.GuiError("文档上传会话已过期，请重新选择文件。")
    fields = payload.get("fields")
    if not isinstance(fields, list):
        fields = []
    filename = str(upload["filename"])
    output_name = svc.validate_output_name(
        str(payload.get("output_name") or svc.default_output_name(filename)), filename
    )
    redact_seals = bool(payload.get("redact_seals", False))
    seal_boxes = payload.get("seal_boxes")
    if seal_boxes is not None and not isinstance(seal_boxes, list):
        raise svc.GuiError("手动印章区域 seal_boxes 必须是数组。")
    artifact = svc.generate_masked_document(
        upload["data"],
        filename,
        state.config,
        fields,
        output_name,
        redact_seals=redact_seals,
        seal_boxes=seal_boxes,
    )
    saved_name, saved_rel = _write_output(state, artifact.output_name, artifact.content)
    svc.bind_run_output(artifact.run_id, saved_rel, state.layout["root"])
    run_record = next((r for r in svc.list_runs() if r.run_id == artifact.run_id), None)
    return {
        "run_id": artifact.run_id,
        "source_filename": artifact.source_filename,
        "output_name": artifact.output_name,
        "saved_name": saved_name,
        "saved_path": saved_rel,
        "file_type": artifact.file_type,
        "download_url": f"/api/runs/{artifact.run_id}/download",
        "file_url": _workspace_file_url(saved_rel, download=True),
        "field_stats": _jsonable(artifact.field_stats),
        "total_replacements": int(artifact.total_replacements),
        "seals_removed": int(artifact.seals_removed),
        "token_count": int(artifact.token_count),
        "restore_available": bool(artifact.restore_available),
        "run": _run_payload(run_record) if run_record is not None else None,
    }


def _doc_kind_from_name(filename: str) -> str:
    kind = svc.source_kind(filename)
    if kind not in {"word", "pdf"}:
        raise svc.GuiError("请选择 .docx 或 .pdf 文档。")
    return kind


def resolve_masked_doc_file(
    state: DesktopState, data: bytes, filename: str
) -> dict[str, Any]:
    """Identify the saved document vault for a user-selected masked copy."""
    del state
    base = svc.validate_source_filename(filename)
    kind = _doc_kind_from_name(base)
    if not data:
        raise svc.GuiError("所选脱敏副本内容为空。")
    tokens = doc_mask.scan_tokens(data, kind)
    if not tokens:
        raise svc.GuiError(
            "所选脱敏副本中没有可还原的 Token；请确认选择的是本机生成的脱敏文档。"
        )
    digest = hashlib.sha256(data).hexdigest()
    best: tuple[tuple[int, int, str], dict[str, Any]] | None = None
    try:
        entries = list(svc.runs_dir().iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_dir() or not svc.RUN_ID_RE.fullmatch(entry.name):
            continue
        meta = _read_json_file(entry / "meta.json")
        if not meta or not (entry / "vault.enc").is_file():
            continue
        if str(meta.get("file_type") or "") != kind:
            continue
        exact = False
        try:
            masked_path = svc.resolve_run_masked_path(entry.name)
            if masked_path is not None:
                exact = hashlib.sha256(masked_path.read_bytes()).hexdigest() == digest
        except Exception:  # noqa: BLE001
            exact = False
        try:
            _meta, vault = svc._load_run_vault(entry.name)
            token_hits = len(tokens & set(svc.token_map(vault)))
        except Exception:  # noqa: BLE001
            token_hits = 0
        if not exact and token_hits <= 0:
            continue
        created = str(meta.get("created_at") or "")
        rank = (1 if exact else 0, token_hits, created)
        if best is None or rank > best[0]:
            best = (
                rank,
                {
                    "run_id": entry.name,
                    "file_type": kind,
                    "source_filename": str(meta.get("source_filename") or ""),
                    "masked_filename": str(meta.get("masked_filename") or ""),
                    "created_at": created,
                    "token_hits": token_hits,
                    "exact": exact,
                },
            )
    if best is None:
        raise svc.GuiError("所选脱敏副本未找到对应的本机脱敏记录。")
    return best[1]


def restore_doc_upload(
    state: DesktopState,
    data: bytes,
    filename: str,
    run_id: str,
    output_name: str | None = None,
) -> dict[str, Any]:
    """Restore tokens in an uploaded modified Word/PDF using a run vault."""
    base = _clean_filename_header(filename)
    kind = _doc_kind_from_name(base)
    if not data:
        raise svc.GuiError("修改后的文档内容为空。")
    if not run_id or not svc.RUN_ID_RE.fullmatch(run_id):
        raise svc.GuiError("缺少有效的脱敏记录编号。")
    meta = _read_json_file(_run_dir_checked(run_id) / "meta.json")
    run_kind = str(meta.get("file_type") or "")
    if run_kind and run_kind != kind:
        raise svc.GuiError(
            "所选脱敏副本与修改文档的格式不一致，请选择同一格式的 Word / PDF。"
        )
    try:
        _meta, vault = svc._load_run_vault(run_id)
    except svc.GuiError:
        raise
    mapping = svc.token_map(vault)
    try:
        outcome = doc_mask.restore_document(data, kind, mapping)
    except Exception as exc:  # noqa: BLE001
        raise svc.GuiError(f"还原文档失败：{exc}") from exc
    content = outcome["content"]
    raw_output = str(output_name or "").strip()
    output_name = (
        svc.validate_output_name(raw_output, base)
        if raw_output
        else svc.default_restore_name(base)
    )
    saved_name, saved_rel = _write_output(state, output_name, content)
    replaced = int(outcome.get("replaced") or 0)
    unresolved = int(outcome.get("unresolved") or 0)
    svc.record_gui_audit(
        state.config,
        "gui_restore_processed",
        run_id=run_id,
        file_type=kind,
        input_filename=base,
        output_name=saved_name,
        replaced_tokens=replaced,
        unresolved_tokens=unresolved,
        changed_cells=replaced,
        restored_numbers=0,
        restored_dates=0,
        ambiguous_columns=0,
    )
    return {
        "kind": "restored",
        "run_id": run_id,
        "file_type": kind,
        "input_filename": base,
        "source_filename": str(meta.get("source_filename") or ""),
        "masked_filename": str(meta.get("masked_filename") or ""),
        "output_name": saved_name,
        "saved_path": saved_rel,
        "download_url": _workspace_file_url(saved_rel, download=True),
        "replaced_tokens": replaced,
        "unresolved_tokens": unresolved,
    }


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


def restore_run_action(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    run_id = str(payload.get("run_id") or "")
    meta = _read_json_file(_run_dir_checked(run_id) / "meta.json")
    source = str(meta.get("source_filename") or "数据.xlsx")
    raw_output = payload.get("output_name")
    output_name = (
        str(raw_output).strip() if raw_output else svc.default_restore_name(source)
    )
    output_name = svc.validate_output_name(output_name, source)
    artifact = svc.restore_run(run_id, output_name, state.config)
    saved_name, saved_rel = _write_output(state, output_name, artifact.content)
    preview = None
    if str(meta.get("file_type") or "excel") not in {"word", "pdf"}:
        preview = _preview_xlsx_bytes(artifact.content, limit=5)
    return {
        "kind": "restored",
        "run_id": run_id,
        "source_filename": artifact.source_filename,
        "masked_filename": artifact.masked_filename,
        "output_name": saved_name,
        "saved_path": saved_rel,
        "download_url": _workspace_file_url(saved_rel, download=True),
        "restored_columns": _jsonable(artifact.restored_columns),
        "unresolved_tokens": int(artifact.unresolved_tokens),
        "failed_cells": _jsonable(artifact.failed_cells),
        "total_restored_cells": int(artifact.total_restored_cells),
        "restored_numbers": int(artifact.restored_numbers),
        "restored_dates": int(artifact.restored_dates),
        "replaced_tokens": int(artifact.replaced_tokens),
        "preview": preview,
    }


def processed_inspect(
    state: DesktopState, data: bytes, filename: str
) -> dict[str, Any]:
    base = _validate_xlsx_name(filename)
    if not data:
        raise svc.GuiError("文件内容为空。")
    tokens = svc.scan_processed_workbook(data, base)
    matches = svc.match_runs_for_workbook(data, base)
    records = {record.run_id: record for record in svc.list_runs()}
    runs: list[dict[str, Any]] = []
    for run_id, hit in matches.items():
        record = records.get(run_id)
        if record is None:
            continue
        item = _run_payload(record)
        item["token_hits"] = int(hit.get("tokens", 0))
        item["column_hits"] = int(hit.get("columns", 0))
        runs.append(item)
    runs.sort(
        key=lambda item: (item["token_hits"], item["column_hits"], item["created_at"]),
        reverse=True,
    )
    file_id = secrets.token_urlsafe(12)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "processed",
            "data": data,
            "filename": base,
        },
    )
    return {
        "file_id": file_id,
        "filename": base,
        "tokens_found": len(tokens),
        "runs": runs,
        "output_name": svc.default_restore_name(base),
    }


def resolve_masked_file_run(
    state: DesktopState, data: bytes, filename: str
) -> dict[str, Any]:
    """Identify the saved vault for a user-selected masked copy B.

    Unlike auto matching (which ranks every run for display), the WPS plugin
    asks the user to pick B explicitly; only its run_id is returned.
    """
    del state
    base = _validate_xlsx_name(filename)
    if not data:
        raise svc.GuiError("所选脱敏副本内容为空。")
    tokens = svc.scan_processed_workbook(data, base)
    digest = hashlib.sha256(data).hexdigest()
    best: tuple[tuple[int, int, str], dict[str, Any]] | None = None
    try:
        entries = list(svc.runs_dir().iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if not entry.is_dir() or not svc.RUN_ID_RE.fullmatch(entry.name):
            continue
        meta = _read_json_file(entry / "meta.json")
        if not meta or not (entry / "vault.enc").is_file():
            continue
        exact = False
        try:
            masked_path = svc.resolve_run_masked_path(entry.name)
            if masked_path is not None:
                exact = hashlib.sha256(masked_path.read_bytes()).hexdigest() == digest
        except Exception:  # noqa: BLE001 - missing/moved masked copy is fine
            exact = False
        try:
            _meta, vault = svc._load_run_vault(entry.name)
            token_hits = len(tokens & set(svc.token_map(vault))) if tokens else 0
        except Exception:  # noqa: BLE001 - skip corrupt vault
            token_hits = 0
        if not exact and token_hits <= 0:
            continue
        created = str(meta.get("created_at") or "")
        rank = (1 if exact else 0, token_hits, created)
        if best is None or rank > best[0]:
            best = (
                rank,
                {
                    "run_id": entry.name,
                    "source_filename": str(meta.get("source_filename") or ""),
                    "masked_filename": str(meta.get("masked_filename") or ""),
                    "created_at": created,
                    "token_hits": token_hits,
                    "exact": exact,
                },
            )
    if best is None:
        raise svc.GuiError(
            "所选脱敏文件未在本机找到对应的脱敏记录；请确认它是由本机 mgiaudit 生成的脱敏副本。"
        )
    return best[1]


def processed_restore(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    file_id = str(payload.get("file_id") or "")
    with state.lock:
        upload = state.uploads.get(file_id)
    if upload is None or upload.get("kind") != "processed":
        raise svc.GuiError("表格上传会话已过期，请重新选择文件。")
    run_id = str(payload.get("run_id") or "")
    raw_output = payload.get("output_name")
    output_name = (
        str(raw_output).strip()
        if raw_output
        else svc.default_restore_name(str(upload["filename"]))
    )
    result = svc.restore_processed_workbook(
        upload["data"], str(upload["filename"]), run_id, output_name, state.config
    )
    saved_name, saved_rel = _write_output(state, output_name, result.content)
    return {
        "kind": "restored",
        "result_id": result.result_id,
        "run_id": result.run_id,
        "input_filename": result.input_filename,
        "output_name": saved_name,
        "saved_path": saved_rel,
        "download_url": _workspace_file_url(saved_rel, download=True),
        "replaced_tokens": int(result.replaced_tokens),
        "unresolved_tokens": int(result.unresolved_tokens),
        "changed_cells": int(result.changed_cells),
        "sheets": list(result.sheets),
        "restored_numbers": int(result.restored_numbers),
        "restored_dates": int(result.restored_dates),
        "restored_columns": _jsonable(result.restored_columns),
        "ambiguous_columns": list(result.ambiguous_columns),
        "preview": _preview_xlsx_bytes(result.content, limit=5),
    }


# ---------------------------------------------------------------------------
# Policy / audit
# ---------------------------------------------------------------------------


def policy_payload(state: DesktopState) -> dict[str, Any]:
    policy = svc.load_gui_policy(state.config)
    return {
        "policy": policy,
        "yaml": svc.export_gui_policy_yaml(policy).decode("utf-8"),
        "dtype_allowed": {k: list(v) for k, v in svc.DTYPE_ALLOWED_KINDS.items()},
        "dtype_labels": {"datetime": "日期", "numeric": "数值", "text": "文本"},
        "kind_options": _KIND_OPTIONS,
        "saved_path": str(svc.policy_store_path(state.config)),
    }


MASK_RESTORE_EVENTS = (
    "gui_mask",
    "gui_restore",
    "gui_restore_processed",
    "sandbox_export",
)


def audit_payload(state: DesktopState, limit: int = 500) -> dict[str, Any]:
    events = svc.load_audit_events(state.config, limit=max(limit * 4, 2000))
    visible = [
        event
        for event in events
        if str(event.get("event") or "") in MASK_RESTORE_EVENTS
    ][:limit]
    return {
        "events": _jsonable(visible),
        "path": str(svc.audit_log_path(state.config)),
        "download_url": "/api/audit/download",
    }


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def update_settings(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    settings = copy.deepcopy(state.settings)
    old_workspace = str(settings.get("workspace_dir") or "")
    if "workspace_dir" in payload and payload["workspace_dir"] is not None:
        candidate = str(payload["workspace_dir"])
        try:
            settings["workspace_dir"] = str(
                desktop_settings.validate_workspace(candidate)
            )
        except ValueError as exc:
            raise svc.GuiError(str(exc)) from exc
    if payload.get("close_behavior") in {"background", "quit"}:
        settings["close_behavior"] = payload["close_behavior"]
    if "approval_mode" in payload:
        settings["approval_mode"] = desktop_settings._normalise_approval_mode(
            payload.get("approval_mode")
        )
    ui_patch = payload.get("ui")
    if isinstance(ui_patch, dict):
        ui = dict(settings.get("ui") or {})
        if "font_size" in ui_patch:
            ui["font_size"] = ui_patch["font_size"]
        if str(ui_patch.get("font_family") or "") in {"sans", "mono"}:
            ui["font_family"] = ui_patch["font_family"]
        settings["ui"] = desktop_settings._normalise_ui(ui)
    prefs_patch = payload.get("preferences")
    if isinstance(prefs_patch, dict):
        prefs = dict(settings.get("preferences") or {})
        for key in (
            "language",
            "theme",
            "zoom",
            "send_shortcut",
            "composer_max_lines",
            "history_enabled",
            "queue_enabled",
            "restore_failed_draft",
            "preview_rows",
            "show_tools",
            "show_thinking",
            "tools_enabled",
            "thinking_enabled",
        ):
            if key in prefs_patch:
                prefs[key] = prefs_patch[key]
        settings["preferences"] = desktop_settings._normalise_preferences(prefs)
    harness_patch = payload.get("harness")
    if isinstance(harness_patch, dict):
        from mgiaudit.harness import (
            normalise_harness,
            normalise_harness_override,
        )

        harness = dict(settings.get("harness") or {})
        patch = normalise_harness_override(harness_patch)
        if isinstance(patch.get("tool_policy"), dict):
            patch["tool_policy"] = {
                **(harness.get("tool_policy") or {}),
                **patch["tool_policy"],
            }
        harness.update(patch)
        settings["harness"] = normalise_harness(harness)
    llm_patch = payload.get("llm")
    if isinstance(llm_patch, dict):
        llm = dict(settings.get("llm") or {})
        for key in (
            "base_url",
            "model",
            "temperature",
            "timeout",
            "mode",
            "mock",
            "reasoning_effort",
            "context_window",
        ):
            if key in llm_patch:
                llm[key] = llm_patch[key]
        if llm_patch.get("clear_api_key"):
            llm["api_key"] = ""
        elif str(llm_patch.get("api_key") or "").strip():
            llm["api_key"] = str(llm_patch["api_key"]).strip()
        settings["llm"] = llm
    saved = desktop_settings.save_settings(settings)
    if saved["workspace_dir"] != old_workspace:
        state.layout = desktop_settings.apply_workspace(saved)
        state.config = _load_state_config(state)
        with state.lock:
            state.uploads.clear()
            state.upload_order.clear()
            state.upload_bytes = 0
    state.settings = saved
    return _settings_payload(state)


def test_llm_settings(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    """Test an unsaved LLM configuration without modifying the stored settings."""
    from mgiaudit.llm_client import LLMError, test_llm_connection

    llm = dict(state.settings.get("llm") or {})
    base_url = (
        str(
            payload.get("base_url")
            if payload.get("base_url") is not None
            else (llm.get("base_url") or "")
        )
        .strip()
        .rstrip("/")
    )
    model = str(
        payload.get("model")
        if payload.get("model") is not None
        else (llm.get("model") or "")
    ).strip()
    mock = bool(payload.get("mock")) if "mock" in payload else bool(llm.get("mock"))
    if not base_url:
        return {"ok": False, "message": "请填写 Base URL。"}
    if not model:
        return {"ok": False, "message": "请填写模型名称。"}
    if mock:
        return {
            "ok": True,
            "message": "离线 Mock 模式：无需访问外部 API，测试通过。",
            "mock": True,
        }
    api_key = (
        str(payload.get("api_key") or "").strip()
        or str(llm.get("api_key") or "").strip()
    )
    if not api_key:
        return {"ok": False, "message": "请填写 API Key。"}
    try:
        timeout = float(payload.get("timeout") or llm.get("timeout") or 20.0)
    except (TypeError, ValueError):
        timeout = 20.0
    timeout = max(3.0, min(timeout, 30.0))
    try:
        result = test_llm_connection(base_url, api_key, model, timeout=timeout)
    except LLMError as exc:
        return {"ok": False, "message": f"连接测试失败：{exc}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": f"连接测试失败：{exc}"}
    latency_ms = int(result.get("latency_ms") or 0)
    return {
        "ok": True,
        "message": f"连接成功（{latency_ms} ms），测试通过，可以保存 API 设置。",
        "latency_ms": latency_ms,
        "reply": str(result.get("reply") or ""),
        "base_url": base_url,
        "model": model,
    }


# ---------------------------------------------------------------------------
# Agent: answer questions; mask locally, restore inline; never save a report workbook
# ---------------------------------------------------------------------------


def _agent_cfg(state: DesktopState, mode: str) -> dict[str, Any]:
    cfg = copy.deepcopy(state.config)
    cfg.setdefault("llm", {})["mode"] = mode
    cfg["audit"] = dict(cfg.get("audit") or {})
    cfg["audit"]["log_file"] = str(state.layout["audit_log"])
    return cfg


def _build_agent_llm(
    state: DesktopState, payload: dict[str, Any]
) -> tuple[Any, str, str]:
    from mgiaudit.llm_client import MockLLM, OpenAICompatLLM

    llm = dict(state.settings.get("llm") or {})
    mode = str(payload.get("mode") or llm.get("mode") or "code").strip().lower()
    if mode not in {"code", "direct"}:
        mode = "code"
    mock = bool(payload.get("mock")) or bool(llm.get("mock"))
    if mock:
        return MockLLM(), mode, "mock"
    api_key = str(llm.get("api_key") or "").strip()
    if not api_key:
        raise svc.GuiError(
            "尚未配置 LLM API Key：请在“设置 → API 连接”中填写，或启用离线 Mock 模式。"
        )
    client = OpenAICompatLLM(
        base_url=str(
            llm.get("base_url") or "https://opencode.ai/inference/go/openai/v1"
        ),
        api_key=api_key,
        model=str(llm.get("model") or "deepseek-v4.1-flash"),
        temperature=float(llm.get("temperature", 0.2)),
        timeout=float(llm.get("timeout", 120)),
        reasoning_effort=str(llm.get("reasoning_effort") or ""),
    )
    return client, mode, "api"


def _to_xlsx_for_agent(state: DesktopState, path: Path) -> tuple[bytes, str]:
    """Return xlsx bytes and filename for an uploaded dataset."""
    suffix = path.suffix.lower()
    filename = path.name
    if suffix == ".xlsx":
        return path.read_bytes(), filename
    if suffix == ".xls":
        data, new_name = svc.convert_xls_bytes(path.read_bytes(), filename)
        return data, new_name
    if suffix in {".csv", ".txt"}:
        try:
            frame = pd.read_csv(path)
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"无法读取表格文件：{exc}") from exc
        buffer = io.BytesIO()
        sheet = "Sheet1"
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            frame.to_excel(writer, sheet_name=sheet, index=False)
        return buffer.getvalue(), Path(filename).stem + ".xlsx"
    raise svc.GuiError(
        "Agent 分析支持 .xlsx / .xls / .csv 文件；Word/PDF 请使用文档脱敏。"
    )


_DOC_ATTACHMENT_SUFFIXES = {".docx", ".pdf"}
_IMAGE_ATTACHMENT_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_IMAGE_ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024


def _is_doc_attachment(path: Path) -> bool:
    return path.suffix.lower() in _DOC_ATTACHMENT_SUFFIXES


def _is_image_attachment(path: Path) -> bool:
    return path.suffix.lower() in _IMAGE_ATTACHMENT_SUFFIXES


def _image_data_attachment(path: Path) -> dict[str, str]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise svc.GuiError(f"无法读取图片附件：{exc}") from exc
    if size > _IMAGE_ATTACHMENT_MAX_BYTES:
        raise svc.GuiError(f"图片附件「{path.name}」超过 20 MB，无法发送给模型。")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise svc.GuiError(f"无法读取图片附件：{exc}") from exc
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    if mime == "image/jpg":
        mime = "image/jpeg"
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "uri": f"data:{mime};base64,{encoded}",
        "name": path.name,
    }


def _doc_attachment_fields(
    raw_config: dict[str, Any] | None,
    info: dict[str, Any],
    doc_kind: str,
    *,
    require_explicit: bool,
) -> tuple[list[dict[str, str]], bool, int]:
    """Parse the user's document masking choices from the chat payload."""
    if raw_config is None:
        if require_explicit:
            raise svc.GuiError(
                "附件尚未确认脱敏范围：请重新上传或选择文件，"
                "在弹窗中确认文档字段与脱敏方式。"
            )
        fields: list[dict[str, str]] = []
        seen: set[str] = set()
        for candidate in info.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            value = str(candidate.get("value") or "").strip()
            if not value or value in seen:
                continue
            seen.add(value)
            kind = "mask" if str(candidate.get("kind") or "") == "mask" else "token"
            fields.append({"value": value, "kind": kind})
        return fields, False, 0
    if not isinstance(raw_config, dict):
        raise svc.GuiError("文档附件脱敏配置格式无效。")
    config_kind = str(raw_config.get("kind") or "").strip().lower()
    if config_kind not in {"", "doc"}:
        raise svc.GuiError("文档附件脱敏配置格式无效。")
    raw_fields = raw_config.get("fields")
    if raw_fields is None:
        raw_fields = []
    if not isinstance(raw_fields, list):
        raise svc.GuiError("文档附件脱敏字段格式无效。")
    fields = []
    seen = set()
    total_fields = 0
    for item in raw_fields:
        if not isinstance(item, dict):
            raise svc.GuiError("文档附件脱敏字段格式无效。")
        value = str(item.get("value") or "").strip()
        if not value:
            continue
        total_fields += 1
        if item.get("checked") is False:
            continue
        kind = str(item.get("kind") or "token").strip().lower()
        if kind == "keep":
            continue
        if kind not in {"token", "mask"}:
            raise svc.GuiError(f"不支持的字段处理方式：{kind}。")
        if value in seen:
            continue
        seen.add(value)
        fields.append({"value": value, "kind": kind})
    redact_seals = bool(raw_config.get("redact_seals")) and doc_kind == "pdf"
    kept_fields = max(total_fields - len(fields), 0)
    return fields, redact_seals, kept_fields


def _prepare_doc_attachment_for_agent(
    state: DesktopState,
    target: Path,
    raw_config: dict[str, Any] | None,
    *,
    require_explicit: bool,
) -> dict[str, Any]:
    """Mask one Word/PDF chat attachment and return text for the model."""
    filename = target.name
    doc_kind = svc.source_kind(filename)
    if doc_kind not in {"word", "pdf"}:
        raise svc.GuiError("该附件不是 Word/PDF 文档。")
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise svc.GuiError(f"无法读取文档附件：{exc}") from exc
    info = svc.inspect_document(data, filename, state.config)
    fields, redact_seals, kept_fields = _doc_attachment_fields(
        raw_config,
        info,
        doc_kind,
        require_explicit=require_explicit,
    )
    source_text = str(info.get("text") or "")
    artifact: svc.DocumentArtifact | None = None
    masked_text = source_text
    if fields or redact_seals:
        artifact = svc.generate_masked_document(
            data,
            filename,
            state.config,
            fields,
            svc.default_output_name(filename),
            redact_seals=redact_seals,
        )
        try:
            masked_info = svc.inspect_document(
                artifact.content,
                artifact.output_name,
                state.config,
            )
            masked_text = str(masked_info.get("text") or "")
        except Exception:  # noqa: BLE001 - masked text is optional context
            masked_text = ""
        if not masked_text:
            masked_text = "（本地未能从脱敏后的文档中提取文本，已生成脱敏副本。）"
    receipt = {
        "kind": "doc",
        "file_kind": doc_kind,
        "masked_fields": len(fields),
        "kept_fields": kept_fields,
        "redact_seals": redact_seals,
        "run_id": artifact.run_id if artifact is not None else "",
        "masked_filename": artifact.output_name if artifact is not None else "",
    }
    return {
        "filename": filename,
        "file_kind": doc_kind,
        "text": masked_text,
        "receipt": receipt,
        "artifact": artifact,
    }


def _doc_attachment_context(doc_entries: list[dict[str, Any]], footer: str) -> str:
    lines = ["【本次文档附件（已在本地脱敏后提取文本）】"]
    for item in doc_entries:
        text = str(item.get("text") or "").strip()
        if len(text) > 30000:
            text = text[:30000].rstrip() + "\n…（文档内容过长，已截断）"
        lines.append(f"### {item['filename']}\n{text or '（未提取到文本内容）'}")
    lines.append(footer)
    return "\n\n".join(lines)


def _restore_document_text_tokens(
    text: str, mapping: dict[str, str] | None = None
) -> str:
    """Restore both Word (⟦T:…⟧) and PDF ([T:…]) document tokens locally."""
    value = str(text or "")
    if "⟦T:" not in value and "[T:" not in value:
        return value
    token_map = mapping if mapping is not None else svc.persistent_token_map()
    if not token_map:
        return value
    if "⟦T:" in value:
        value = svc.restore_text_with_runs(value, token_map)
    if "[T:" in value:
        value = re.sub(
            r"\[T:[0-9a-fA-F]{8,32}\]",
            lambda match: str(token_map.get(match.group(0), match.group(0))),
            value,
        )
    return value


def _normalise_attachment_masking(
    payload: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    raw = payload.get("masking")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise svc.GuiError("附件脱敏配置格式无效。")
    result: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            raise svc.GuiError("附件脱敏配置格式无效。")
        normalized = str(key).replace("\\", "/").strip()
        while normalized.startswith("./"):
            normalized = normalized[2:]
        if normalized:
            result[normalized] = value
    return result


def _attachment_masking_entry(
    mapping: dict[str, dict[str, Any]],
    rel: str,
    target: Path,
) -> dict[str, Any] | None:
    if not mapping:
        return None
    for key in (rel, target.name):
        normalized = str(key or "").replace("\\", "/").strip()
        while normalized.startswith("./"):
            normalized = normalized[2:]
        if normalized in mapping:
            return mapping[normalized]
    return None


def _clean_attachment_states(
    raw_states: Any,
) -> dict[str, dict[str, dict[str, Any]]]:
    if not isinstance(raw_states, dict):
        raise svc.GuiError("缺少字段脱敏方式配置。")
    cleaned: dict[str, dict[str, dict[str, Any]]] = {}
    for sheet, per_column in raw_states.items():
        if not isinstance(per_column, dict):
            raise svc.GuiError("字段脱敏方式格式不正确。")
        sheet_states: dict[str, dict[str, Any]] = {}
        for column, policy in per_column.items():
            if not isinstance(policy, dict):
                raise svc.GuiError("字段脱敏方式格式不正确。")
            entry: dict[str, Any] = {
                "kind": str(policy.get("kind", "")).strip(),
                "note": str(policy.get("note", "") or ""),
            }
            ptype = str(policy.get("type", "") or "").strip()
            if ptype:
                entry["type"] = ptype
            sheet_states[str(column)] = entry
        cleaned[str(sheet)] = sheet_states
    return cleaned


def _resolve_attachment_masking(
    state: DesktopState,
    xlsx_bytes: bytes,
    filename: str,
    raw_config: dict[str, Any] | None,
    base_cfg: dict[str, Any],
    *,
    require_explicit: bool,
    frames: dict[str, Any] | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, dict[str, Any]]],
    dict[str, Any],
]:
    """Validate the user's sheet/field/method choices for one attachment.

    Returns ``(selected_infos, scoped_states, effective_cfg)``.  The agent
    dataset and the optional saved masked copy must both be built from these
    exact choices, never from an implicit default policy.
    """
    from mgiaudit.mask_flow import cfg_with_policies

    infos = svc.inspect_workbook(
        xlsx_bytes,
        filename,
        state.config,
        include_samples=False,
        frames=frames,
    )
    if raw_config is None:
        if require_explicit:
            raise svc.GuiError(
                "附件尚未确认脱敏范围：请重新上传或选择文件，"
                "在弹窗中确认工作表、字段与脱敏方式。"
            )
        selected_infos = list(infos)
        states = svc.initial_states(infos)
        return selected_infos, states, base_cfg

    raw_sheets = raw_config.get("selected_sheets")
    if not isinstance(raw_sheets, list) or not raw_sheets:
        raise svc.GuiError("请至少选择一个要提供给 Agent 的工作表。")
    requested = [str(item).strip() for item in raw_sheets if str(item).strip()]
    if not requested:
        raise svc.GuiError("请至少选择一个要提供给 Agent 的工作表。")
    available = {str(info["sheet"]) for info in infos}
    unknown = [name for name in requested if name not in available]
    if unknown:
        raise svc.GuiError("工作簿中找不到工作表：" + "、".join(unknown) + "。")
    selected_names = set(requested)
    selected_infos = [info for info in infos if str(info["sheet"]) in selected_names]
    all_states = _clean_attachment_states(raw_config.get("states"))
    scoped_states: dict[str, dict[str, dict[str, Any]]] = {}
    for info in selected_infos:
        sheet = str(info["sheet"])
        if sheet not in all_states:
            raise svc.GuiError(f"工作表「{sheet}」缺少字段脱敏方式配置。")
        scoped_states[sheet] = all_states[sheet]
    svc.validate_states(selected_infos, scoped_states)
    effective_cfg = cfg_with_policies(base_cfg, scoped_states)
    return selected_infos, scoped_states, effective_cfg


def _conversation_context(
    messages: list[dict[str, Any]],
    *,
    limit: int = 8,
    char_budget: int = 8000,
    compacted_text: str = "",
) -> tuple[str, dict[str, Any]]:
    """Compact transcript used as extra context for file analysis."""
    from mgiaudit.harness import select_history, summarise_omitted_topics

    selected, stats = select_history(
        messages,
        max_messages=limit,
        max_chars=char_budget,
        per_message_chars=1200,
    )
    lines: list[str] = []
    for msg in selected:
        label = "用户" if msg["role"] == "user" else "助手"
        lines.append(f"{label}：{msg['content']}")
    parts: list[str] = []
    if compacted_text:
        parts.append("压缩前会话摘要（本地生成）：\n" + compacted_text)
    if stats.get("truncated") and stats.get("used_messages", 0) > 0:
        auto_summary = summarise_omitted_topics(
            messages, selected_count=int(stats["used_messages"])
        )
        if auto_summary:
            parts.append(auto_summary)
            stats["summary_included"] = True
    body = "\n\n".join(lines)
    if body:
        parts.append(body)
    stats["compacted"] = bool(compacted_text)
    return "\n\n".join(parts), stats


def agent_run(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    """Run agent requests on the OpenCode agent core.

    Every real-model request goes through the embedded OpenCode SDK host. The only
    exception is the explicitly offline ``mock`` fixture used by tests/offline
    demos, which never calls a model and is not a second agent backend.
    """
    llm_settings = state.settings.get("llm") or {}
    if bool(payload.get("mock")) or bool(llm_settings.get("mock")):
        return _agent_run_offline_mock(state, payload)
    return _agent_run_opencode(state, payload)


def _agent_run_offline_mock(
    state: DesktopState, payload: dict[str, Any]
) -> dict[str, Any]:
    import hashlib

    from mgiaudit.agent import analyze as agent_analyze
    from mgiaudit.harness import (
        QA_ANALYSIS_PLACEHOLDER,
        build_file_harness_instructions,
        build_qa_system_prompt,
        load_workspace_harness,
        resolve_harness,
        select_history,
        snapshot as harness_snapshot,
        summarise_omitted_topics,
    )
    from mgiaudit.llm_client import LLMError
    from mgiaudit.skills import resolve_skills

    raw_question = str(payload.get("question") or "").strip()
    if not raw_question:
        raise svc.GuiError("请输入你的问题或分析需求。")
    raw_paths = payload.get("paths")
    if raw_paths is None:
        raw_paths = []
    if isinstance(raw_paths, str):
        raw_paths = [raw_paths] if raw_paths.strip() else []
    if not isinstance(raw_paths, list):
        raise svc.GuiError("paths 参数格式无效。")
    paths = [str(item).strip() for item in raw_paths if str(item).strip()]
    masking_map = _normalise_attachment_masking(payload)
    request_override = payload.get("harness_override")
    if request_override is not None and not isinstance(request_override, dict):
        raise svc.GuiError("harness_override 参数格式无效。")
    session_id = str(payload.get("session_id") or "").strip()
    with state.lock:
        if session_id:
            session = desktop_sessions.load_session(state, session_id)
            if session is None:
                raise svc.GuiError("会话不存在或已被删除，请新建会话。")
        else:
            session = desktop_sessions.new_session()
        history = list(session.get("messages") or [])

    root = state.layout["root"]
    workspace_raw, ws_warnings = load_workspace_harness(root)
    resolved = resolve_harness(
        (state.settings or {}).get("harness"),
        workspace_raw,
        session.get("harness_override"),
        request_override,
        workspace_root=root,
        warnings=ws_warnings,
    )
    harness = resolved["harness"]
    workspace_instructions = resolved["workspace_instructions"]
    try:
        question, selected_skills, skill_warnings = resolve_skills(
            root, payload.get("skills"), raw_question
        )
    except ValueError as exc:
        raise svc.GuiError(str(exc)) from exc
    if not question:
        raise svc.GuiError("请输入你的问题或分析需求。")
    harness_warnings = [*resolved["warnings"], *skill_warnings]
    if not paths and harness["file_policy"] == "required":
        raise svc.GuiError(
            "当前 Agent Harness 要求必须添加文件；请通过 + 或 @ 添加文件后再发送，"
            "或在偏好设置中调整 Harness 的文件策略。"
        )

    file_entries: list[dict[str, Any]] = []
    upload: Path | None = None
    first_rel = ""
    for rel in paths:
        target = workspace_file_payload(state, rel)
        if upload is None:
            upload = target
            first_rel = rel
        file_entries.append({"path": rel, "name": target.name})

    question_masker: Any = None

    def _scrub_local(text: str) -> str:
        nonlocal question_masker
        cleaned, question_masker = _scrub_agent_text(state, [], text, question_masker)
        return cleaned

    def _sanitized_history() -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for message in active_history:
            if not isinstance(message, dict):
                continue
            item = dict(message)
            item["content"] = _scrub_local(str(message.get("content") or ""))
            cleaned.append(item)
        return cleaned

    compacted_text = ""
    active_history = history
    compacted = session.get("compacted_summary")
    if isinstance(compacted, dict):
        text = str(compacted.get("text") or "").strip()
        try:
            cut = int(compacted.get("message_count") or 0)
        except (TypeError, ValueError):
            cut = 0
        if text and 0 < cut <= len(history):
            compacted_text = text
            active_history = history[cut:]

    skill_ids = [str(skill.get("id") or "") for skill in selected_skills]
    layers = resolved.get("layers") or []
    sources = [
        str(layer.get("name") or "")
        for layer in layers
        if isinstance(layer, dict) and layer.get("name")
    ]
    llm_settings = state.settings.get("llm") or {}
    effort = str(llm_settings.get("reasoning_effort") or "")
    ws_sources = list(resolved.get("workspace_instructions_sources") or [])
    overridden = list(resolved.get("overridden_fields") or [])

    def _snapshot(
        model_name: str,
        *,
        context: dict[str, Any],
        prompt_sha256: str,
    ) -> dict[str, Any]:
        snap = harness_snapshot(
            harness,
            model=model_name,
            reasoning_effort=effort,
            sources=sources,
            warnings=harness_warnings,
            overridden=overridden,
            skills=skill_ids,
            workspace_instructions_sources=ws_sources,
            context=context,
        )
        snap["prompt_sha256"] = prompt_sha256
        snap["workspace_instructions_sha256"] = (
            hashlib.sha256(workspace_instructions.encode("utf-8")).hexdigest()[:16]
            if workspace_instructions
            else ""
        )
        return snap

    def _save_turn(assistant_message: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005
        user_message = {
            "id": desktop_sessions.new_message_id(),
            "role": "user",
            "content": question,
            "files": file_entries,
            "created_at": now,
        }
        assistant_message["id"] = desktop_sessions.new_message_id()
        assistant_message["role"] = "assistant"
        assistant_message["created_at"] = now
        with state.lock:
            current = (
                desktop_sessions.load_session(state, session["id"])
                if session_id
                else None
            )
            if current is None:
                current = session
            current["archived_at"] = None
            current["files"] = file_entries
            if not current.get("messages"):
                current["title"] = desktop_sessions.make_title(question)
            current.setdefault("messages", []).extend([user_message, assistant_message])
            saved = desktop_sessions.save_session(state, current)
        return desktop_sessions.session_detail(saved)

    def _qa_chat(
        model_name: str, stage: str, user_content: str
    ) -> tuple[list[dict[str, str]], dict[str, Any]]:
        safe_history = _sanitized_history()
        selected_messages, history_stats = select_history(
            safe_history,
            max_messages=int(harness["history_messages"]),
            max_chars=int(harness["history_char_budget"]),
            analysis_placeholder=QA_ANALYSIS_PLACEHOLDER,
        )
        system_parts = [
            build_qa_system_prompt(
                harness,
                workspace_instructions=workspace_instructions,
                skills=selected_skills,
            )
        ]
        if compacted_text:
            system_parts.append(
                "压缩前会话摘要（本地生成）：\n" + _scrub_local(compacted_text)
            )
        auto_summary = ""
        if history_stats.get("truncated") and history_stats.get("used_messages", 0) > 0:
            auto_summary = summarise_omitted_topics(
                safe_history,
                selected_count=int(history_stats["used_messages"]),
            )
            if auto_summary:
                system_parts.append(auto_summary)
        system_content = "\n\n".join(part for part in system_parts if part)
        context_stats = {
            **history_stats,
            "compacted": bool(compacted_text),
            "summary_included": bool(compacted_text or auto_summary),
            "skills": skill_ids,
            "warnings": harness_warnings,
        }
        harness_snap = _snapshot(
            model_name,
            context=context_stats,
            prompt_sha256=hashlib.sha256(system_content.encode("utf-8")).hexdigest()[
                :16
            ],
        )
        desktop_jobs.set_stage(stage)
        desktop_jobs.checkpoint()
        messages = [
            {"role": "system", "content": system_content},
            *(
                {"role": msg["role"], "content": msg["content"]}
                for msg in selected_messages
            ),
            {"role": "user", "content": user_content},
        ]
        return messages, harness_snap

    if not paths:
        # Pure question answering: no input file is required.
        cfg = _agent_cfg(state, "code")
        llm, mode, provider = _build_agent_llm(state, payload)
        cfg["llm"]["mode"] = mode
        model_name = str(
            llm_settings.get("model") or ("MockLLM" if provider == "mock" else "")
        )
        safe_question = _scrub_local(question)
        chat_messages, harness_snap = _qa_chat(
            model_name, "正在生成回答…", safe_question
        )
        try:
            answer = llm.chat(chat_messages)
        except LLMError as exc:
            raise svc.GuiError(f"回答失败：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"回答失败：{exc}") from exc
        desktop_jobs.checkpoint()
        answer = str(answer or "").strip()
        if question_masker is not None:
            answer = question_masker.unmask_text(answer)
        if not answer:
            raise svc.GuiError("模型未返回回答内容。")
        qa_meta = {
            "provider": provider,
            "model": model_name,
            "mode": mode,
        }
        desktop_jobs.checkpoint()
        assistant_message = {
            "kind": "qa",
            "content": answer,
            "qa": qa_meta,
            "analysis": None,
            "masked": None,
            "question": question,
            "harness": harness_snap,
        }
        detail = _save_turn(assistant_message)
        return {
            "kind": "qa",
            "masked": None,
            "qa": {"answer": answer, **qa_meta},
            "analysis": {
                "mode": mode,
                "provider": provider,
                "model": model_name,
                "report_name": "",
                "report_path": "",
                "download_url": "",
                "narratives": {},
                "sheets": {},
                "result_preview": None,
                "errors": [],
            },
            "session_id": detail["id"],
            "session": detail,
            "harness": harness_snap,
        }

    assert upload is not None
    if any(_is_image_attachment(workspace_file_payload(state, rel)) for rel in paths):
        raise svc.GuiError("离线 Mock 模式不支持图片附件，请配置支持视觉的模型后重试。")
    if _is_doc_attachment(upload):
        doc_entries: list[dict[str, Any]] = []
        for index, rel in enumerate(paths):
            target = workspace_file_payload(state, rel)
            if not _is_doc_attachment(target):
                raise svc.GuiError(
                    "离线 Mock 模式暂不支持混合文档与表格附件；请分别发送或使用真实模型。"
                )
            raw_masking = _attachment_masking_entry(masking_map, rel, target)
            try:
                doc_info = _prepare_doc_attachment_for_agent(
                    state,
                    target,
                    raw_masking,
                    require_explicit=bool(state.web_mode),
                )
            except Exception as exc:  # noqa: BLE001
                raise svc.GuiError(str(exc)) from exc
            if index < len(file_entries):
                file_entries[index]["masking"] = doc_info["receipt"]
            doc_entries.append(doc_info)
        cfg = _agent_cfg(state, "code")
        cfg["audit"] = {**(cfg.get("audit") or {}), "enabled": False}
        llm, mode, provider = _build_agent_llm(state, payload)
        cfg["llm"]["mode"] = mode
        model_name = str(
            llm_settings.get("model") or ("MockLLM" if provider == "mock" else "")
        )
        doc_text = _doc_attachment_context(
            doc_entries,
            "文档文本中的 Token（如 ⟦T:…⟧ 或 [T:…]）会在展示前于本地还原。",
        )
        safe_question = _scrub_local(question)
        chat_messages, harness_snap = _qa_chat(
            model_name,
            "正在根据文档回答…",
            doc_text + "\n\n【用户问题】\n" + safe_question,
        )
        try:
            answer = llm.chat(chat_messages)
        except LLMError as exc:
            raise svc.GuiError(f"回答失败：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"回答失败：{exc}") from exc
        desktop_jobs.checkpoint()
        answer = _restore_document_text_tokens(str(answer or "").strip())
        if question_masker is not None:
            answer = question_masker.unmask_text(answer)
        if not answer:
            raise svc.GuiError("模型未返回回答内容。")
        masked_payload: dict[str, Any] | None = None
        if bool(payload.get("mask_first")):
            doc_artifact = next(
                (
                    item["artifact"]
                    for item in doc_entries
                    if isinstance(item.get("artifact"), svc.DocumentArtifact)
                ),
                None,
            )
            if doc_artifact is not None and doc_artifact.run_id:
                masked_name, masked_rel = _write_output(
                    state, doc_artifact.output_name, doc_artifact.content
                )
                svc.bind_run_output(
                    doc_artifact.run_id, masked_rel, state.layout["root"]
                )
                masked_payload = {
                    "run_id": doc_artifact.run_id,
                    "output_name": masked_name,
                    "saved_path": masked_rel,
                    "download_url": _workspace_file_url(masked_rel, download=True),
                    "summary": {
                        "total_replacements": doc_artifact.total_replacements,
                        "seals_removed": doc_artifact.seals_removed,
                    },
                }
        qa_meta = {
            "provider": provider,
            "model": model_name,
            "mode": mode,
        }
        assistant_message = {
            "kind": "qa",
            "content": answer,
            "qa": qa_meta,
            "analysis": None,
            "masked": masked_payload,
            "question": question,
            "harness": harness_snap,
        }
        detail = _save_turn(assistant_message)
        return {
            "kind": "qa",
            "masked": masked_payload,
            "qa": {"answer": answer, **qa_meta},
            "analysis": {
                "mode": mode,
                "provider": provider,
                "model": model_name,
                "report_name": "",
                "report_path": "",
                "download_url": "",
                "narratives": {},
                "sheets": {},
                "result_preview": None,
                "errors": [],
            },
            "session_id": detail["id"],
            "session": detail,
            "harness": harness_snap,
        }
    xlsx_bytes, filename = _to_xlsx_for_agent(state, upload)
    cfg = _agent_cfg(state, "code")
    cfg["audit"] = {**(cfg.get("audit") or {}), "enabled": False}
    cfg["harness"] = harness
    cfg["harness_extra"] = {
        "workspace_instructions": workspace_instructions,
        "skills": selected_skills,
    }
    raw_masking = _attachment_masking_entry(masking_map, first_rel, upload)
    selected_infos, states, effective_cfg = _resolve_attachment_masking(
        state,
        xlsx_bytes,
        filename,
        raw_masking,
        cfg,
        require_explicit=bool(state.web_mode),
    )
    cfg = effective_cfg
    selected_sheet_names = [str(info["sheet"]) for info in selected_infos]
    if file_entries:
        file_entries[0]["masking"] = {
            "selected_sheets": selected_sheet_names,
            "states": states,
        }
    masked_payload: dict[str, Any] | None = None
    if bool(payload.get("mask_first")):
        masked_artifact = svc.generate_masked_workbook(
            xlsx_bytes,
            filename,
            state.config,
            selected_infos,
            states,
            svc.default_output_name(filename),
        )
        masked_name, masked_rel = _write_output(
            state, masked_artifact.output_name, masked_artifact.content
        )
        svc.bind_run_output(masked_artifact.run_id, masked_rel, state.layout["root"])
        masked_payload = {
            "run_id": masked_artifact.run_id,
            "output_name": masked_name,
            "saved_path": masked_rel,
            "download_url": _workspace_file_url(masked_rel, download=True),
            "summary": masked_artifact.summary,
        }
    llm, mode, provider = _build_agent_llm(state, payload)
    cfg["llm"]["mode"] = mode
    model_name = str(llm_settings.get("model") or "MockLLM")
    context, history_stats = _conversation_context(
        _sanitized_history(),
        limit=int(harness["history_messages"]),
        char_budget=int(harness["history_char_budget"]),
        compacted_text=_scrub_local(compacted_text) if compacted_text else "",
    )
    context_stats = {
        **history_stats,
        "skills": skill_ids,
        "warnings": harness_warnings,
    }
    prompt_plan = build_file_harness_instructions(
        harness,
        "plan",
        workspace_instructions=workspace_instructions,
        skills=selected_skills,
    )
    prompt_direct = build_file_harness_instructions(
        harness,
        "direct",
        workspace_instructions=workspace_instructions,
        skills=selected_skills,
    )
    prompt_interpret = build_file_harness_instructions(
        harness,
        "interpret",
        workspace_instructions=workspace_instructions,
        skills=selected_skills,
    )
    prompt_sha = hashlib.sha256(
        "\n\n".join([prompt_plan, prompt_direct, prompt_interpret]).encode("utf-8")
    ).hexdigest()[:16]
    harness_snap = _snapshot(
        model_name,
        context=context_stats,
        prompt_sha256=prompt_sha,
    )
    agent_question = (
        "以下为本会话此前的对话记录（供理解上下文）：\n"
        + context
        + "\n\n当前用户问题："
        + question
        if context
        else question
    )

    import tempfile

    with tempfile.TemporaryDirectory(prefix="mgiaudit-llm-") as tmp:
        tmp_dir = Path(tmp)
        work_path = tmp_dir / filename
        work_path.write_bytes(xlsx_bytes)
        # agent.analyze requires report/vault paths, but the LLM module only
        # returns chat answers. Keep all scratch artifacts inside this temp dir
        # and discard them; never write a *_分析报告_*.xlsx into the workspace.
        scratch_report = tmp_dir / "answer.xlsx"
        scratch_vault = tmp_dir / "vault.enc"
        scratch_key = tmp_dir / "master.key"
        desktop_jobs.set_stage("正在根据文件回答…")
        desktop_jobs.checkpoint()
        try:
            result = agent_analyze(
                excel_path=work_path,
                question=agent_question,
                cfg=cfg,
                llm=llm,
                sheets=",".join(selected_sheet_names),
                out_path=scratch_report,
                vault_path=scratch_vault,
                key_path=scratch_key,
                audit_log=None,
            )
        except (LLMError, RuntimeError, ValueError) as exc:
            raise svc.GuiError(f"回答失败：{exc}") from exc
        desktop_jobs.checkpoint()
        result_df = result.get("result")
        preview = (
            frame_preview(result_df, limit=20)
            if isinstance(result_df, pd.DataFrame) and not result_df.empty
            else None
        )
        narratives = result.get("narratives") or {}
        answer = "\n\n".join(
            str(text).strip() for text in narratives.values() if str(text).strip()
        )
        if not answer and preview:
            columns = preview.get("columns") or []
            lines = ["  |  ".join(str(c) for c in columns)]
            for row_values in (preview.get("rows") or [])[:8]:
                lines.append("  |  ".join(str(cell) for cell in row_values))
            answer = "\n".join(lines).strip()
        if not answer:
            answer = "已根据输入文件完成回答。"
        analysis_payload = {
            "mode": mode,
            "provider": provider,
            "model": model_name,
            "narratives": narratives,
            "sheets": {
                name: {
                    "warnings": info.get("warnings", []),
                    "llm_mode": info.get("llm_mode", "code"),
                }
                for name, info in (result.get("sheets") or {}).items()
            },
            "result_preview": preview,
            "errors": result.get("errors") or [],
        }
        assistant_message = {
            "kind": "analysis",
            "content": answer,
            "analysis": analysis_payload,
            "masked": masked_payload,
            "qa": None,
            "question": question,
            "harness": harness_snap,
        }
        desktop_jobs.checkpoint()
        detail = _save_turn(assistant_message)
        return {
            "kind": "analysis",
            "masked": masked_payload,
            "analysis": analysis_payload,
            "session_id": detail["id"],
            "session": detail,
            "harness": harness_snap,
        }


def _agent_daemon_url(state: DesktopState) -> str:
    url = str(state.daemon_info.get("url") or "").strip().rstrip("/")
    if not url:
        url = (
            str(
                os.environ.get("MGIAUDIT_DESKTOP_URL")
                or os.environ.get("MGIAUDIT_DAEMON_URL")
                or ""
            )
            .strip()
            .rstrip("/")
        )
    return url


def _load_session_token_map(
    state: DesktopState, opencode_session_id: str
) -> dict[str, Any]:
    if not opencode_session_id:
        return {}
    from mgiaudit import agent_datasets
    from mgiaudit.masker import load_or_create_key

    path = desktop_sessions.session_tokens_path(state, opencode_session_id)
    if not path.is_file():
        return {}
    try:
        key = load_or_create_key(svc.master_key_path())
    except Exception:  # noqa: BLE001
        return {}
    return agent_datasets.load_session_tokens(path, key)


def _masker_tokens(masker: Any) -> dict[str, dict[str, str]]:
    tokens = getattr(masker, "tokens", None) if masker is not None else None
    if not isinstance(tokens, dict):
        return {}
    return {
        str(token): {
            "type": str(info.get("type", "")),
            "original": str(info.get("original", "")),
        }
        for token, info in tokens.items()
        if isinstance(info, dict) and info.get("original") is not None
    }


def _scrub_agent_text(
    state: DesktopState,
    dataset_ids: list[str],
    text: str,
    masker: Any = None,
) -> tuple[str, Any]:
    """Scrub user/history text locally; without datasets use a fresh Masker."""
    from mgiaudit import agent_datasets
    from mgiaudit.masker import Masker

    value = str(text or "")
    if dataset_ids:
        return agent_datasets.scrub_text(dataset_ids, value), masker
    if masker is None:
        masker = Masker(state.config)
    return masker.scrub_text(value), masker


def _persist_session_tokens(
    state: DesktopState,
    opencode_session_id: str,
    *,
    extra_tokens: dict[str, dict[str, str]] | None = None,
) -> None:
    if not opencode_session_id:
        return
    from mgiaudit import agent_datasets
    from mgiaudit.masker import load_or_create_key

    dataset_ids = agent_datasets.dataset_ids_for_session(opencode_session_id)
    tokens = agent_datasets.collect_session_tokens(dataset_ids)
    if extra_tokens:
        tokens.update(extra_tokens)
    if not tokens:
        return
    path = desktop_sessions.session_tokens_path(state, opencode_session_id)
    merged = _load_session_token_map(state, opencode_session_id)
    merged.update(tokens)
    try:
        key = load_or_create_key(svc.master_key_path())
    except Exception:  # noqa: BLE001
        return
    try:
        agent_datasets.save_session_tokens(path, merged, key)
    except Exception:  # noqa: BLE001
        pass


def _build_session_detail(
    state: DesktopState,
    session: dict[str, Any],
    *,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return the API session detail with messages sourced from OpenCode SDK.

    mgiaudit's session JSON only stores turn metadata (question, harness snapshot,
    artifact references); message bodies are read from the OpenCode SQLite store
    and restored locally using the encrypted session token map.
    """
    detail = desktop_sessions.session_detail(session)
    turns = [turn for turn in (session.get("turns") or []) if isinstance(turn, dict)]
    if not turns:
        return detail
    from mgiaudit import agent_datasets
    from mgiaudit.desktop import opencode_bridge as bridge
    from mgiaudit.masker import load_or_create_key

    overrides = overrides or {}
    oc_sid = str(session.get("opencode_session_id") or "").strip()
    dataset_ids = agent_datasets.dataset_ids_for_session(oc_sid) if oc_sid else []
    tokens = _load_session_token_map(state, oc_sid) if oc_sid else {}
    pending = [
        turn
        for turn in turns
        if str(turn.get("turn_key") or turn.get("prompt_message_id") or "")
        not in overrides
    ]
    sdk_messages: list[dict[str, Any]] | None = None
    if pending and oc_sid:
        try:
            base, password = bridge.client(
                state.settings.get("llm") or {}, _agent_daemon_url(state)
            )
            sdk_messages = bridge.fetch_messages(base, password, oc_sid)
        except Exception:  # noqa: BLE001 - history falls back to metadata skeleton
            sdk_messages = None
    artifact_key: bytes | None = None
    session_id = str(session.get("id") or "")

    def _artifact_key() -> bytes:
        nonlocal artifact_key
        if artifact_key is None:
            artifact_key = load_or_create_key(svc.master_key_path())
        return artifact_key

    messages = list(session.get("messages") or [])
    for index, turn in enumerate(turns):
        turn_key = str(
            turn.get("turn_key") or turn.get("prompt_message_id") or f"turn_{index}"
        )
        override = overrides.get(turn_key) or {}
        prompt_id = str(turn.get("prompt_message_id") or "")
        created = str(override.get("created_at") or turn.get("created_at") or "")
        question = str(
            override.get("question")
            if "question" in override
            else (turn.get("question") or "")
        )
        files = (
            override.get("files") if "files" in override else (turn.get("files") or [])
        )
        messages.append(
            {
                "id": str(
                    override.get("user_message_id")
                    or turn.get("user_message_id")
                    or prompt_id
                    or f"user_{index}"
                ),
                "role": "user",
                "content": question,
                "files": list(files or []),
                "created_at": created,
            }
        )
        kind = str(
            override.get("kind") if "kind" in override else (turn.get("kind") or "qa")
        )
        harness = (
            override.get("harness") if "harness" in override else turn.get("harness")
        )
        masked = override.get("masked") if "masked" in override else turn.get("masked")
        qa = override.get("qa") if "qa" in override else turn.get("qa")
        tools: list[dict[str, Any]] = []
        trace: list[dict[str, Any]] = []
        analysis: dict[str, Any] | None = None
        turn_usage = override.get("usage") if "usage" in override else turn.get("usage")
        turn_timing = (
            override.get("timing") if "timing" in override else turn.get("timing")
        )
        if override:
            answer = str(override.get("answer") or "")
            tools = list(override.get("tools") or [])
            trace = list(override.get("trace") or [])
            analysis = (
                override.get("analysis")
                if isinstance(override.get("analysis"), dict)
                else None
            )
        else:
            extracted: dict[str, Any] | None = None
            if sdk_messages is not None:
                try:
                    extracted = bridge.extract_turn(
                        sdk_messages, prompt_message_id=prompt_id
                    )
                except Exception:  # noqa: BLE001
                    extracted = None
            if turn_usage is None:
                turn_usage = (extracted or {}).get("usage")
            if turn_timing is None:
                turn_timing = (extracted or {}).get("timing")
            raw_answer = str((extracted or {}).get("answer") or "")
            answer = ""
            if raw_answer:
                answer = agent_datasets.restore_text(dataset_ids, raw_answer, tokens)
                if "⟦T:" in answer:
                    try:
                        answer = svc.restore_text_with_runs(answer, None)
                    except Exception:  # noqa: BLE001
                        pass
            elif sdk_messages is not None:
                answer = "（本轮历史回答为空。）"
            else:
                answer = "（OpenCode 历史消息暂不可用，请检查模型连接后刷新。）"
            tools = list((extracted or {}).get("tools") or [])
            trace = list((extracted or {}).get("trace") or [])
            artifact_id = str(turn.get("artifact") or "")
            if kind == "analysis" and artifact_id:
                try:
                    artifact = desktop_sessions.load_turn_artifact(
                        state, session_id, artifact_id, _artifact_key()
                    )
                except Exception:  # noqa: BLE001
                    artifact = None
                if isinstance(artifact, dict) and isinstance(
                    artifact.get("analysis"), dict
                ):
                    analysis = dict(artifact["analysis"])
                    narrative_key = str(turn.get("narrative_key") or "agent")
                    analysis["narratives"] = {narrative_key: answer}
        messages.append(
            {
                "id": str(
                    override.get("assistant_message_id")
                    or turn.get("assistant_message_id")
                    or f"assistant_{index}"
                ),
                "role": "assistant",
                "kind": kind,
                "content": answer,
                "analysis": analysis if kind == "analysis" else None,
                "masked": masked if kind == "analysis" else None,
                "qa": qa if kind != "analysis" else None,
                "question": question,
                "harness": harness,
                "tools": tools,
                "trace": trace,
                "created_at": created,
                "usage": turn_usage,
                "timing": turn_timing,
            }
        )
    detail["messages"] = messages
    return detail


_REASONING_EFFORTS = {"off", "low", "high", "max"}
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([^\s@]+)")


def _normalise_agent_effort(value: Any) -> str | None:
    effort = str(value or "").strip().lower()
    if effort in {"", "default", "auto"}:
        return "off"
    if effort in {"off", "none", "disabled"}:
        return "off"
    if effort in {"low", "minimal"}:
        return "low"
    if effort in {"high", "medium"}:
        return "high"
    if effort in {"max", "xhigh"}:
        return "max"
    return None


def _resolve_workspace_mentions(state: DesktopState, text: str) -> list[str]:
    """Resolve typed ``@filename`` / ``@relative/path`` mentions in a prompt."""
    if "@" not in str(text or ""):
        return []
    root = state.layout["root"].resolve()
    try:
        entries = workspace_files(state)
    except Exception:  # noqa: BLE001 - mention parsing is best effort
        entries = []
    by_name: dict[str, str] = {}
    by_rel: dict[str, str] = {}
    for item in entries:
        rel = str(item.get("path") or "")
        name = str(item.get("name") or "")
        if rel:
            by_rel[rel.casefold()] = rel
        if name and name.casefold() not in by_name:
            by_name[name.casefold()] = rel
    found: list[str] = []
    for match in _MENTION_RE.finditer(str(text or "")):
        token = match.group(1).strip().rstrip(".,;:!?，。；：！？、）)]}\"'")
        if not token:
            continue
        rel = ""
        candidate = token.replace("\\", "/").lstrip("./")
        if candidate.casefold() in by_rel:
            rel = by_rel[candidate.casefold()]
        elif "/" in candidate:
            try:
                target = workspace_file_payload(state, candidate)
                rel = target.relative_to(root).as_posix()
            except Exception:  # noqa: BLE001
                rel = ""
        else:
            rel = by_name.get(candidate.casefold(), "")
        if rel and rel not in found:
            found.append(rel)
    return found


_OPENCODE_FALLBACK_TITLE_RE = re.compile(
    r"^(?:New|Child) session(?:\s*-\s*\d{4}-\d{2}-\d{2}T.*)?$"
)


def _opencode_generated_title(
    base: str, password: str, oc_sid: str, *, wait_seconds: float = 0.0
) -> str:
    """Read the title generated by the OpenCode SDK, waiting briefly for it."""
    from mgiaudit.desktop import opencode_bridge as bridge

    deadline = time.monotonic() + max(0.0, float(wait_seconds or 0.0))
    while True:
        try:
            info = bridge.get_session(base, password, oc_sid)
        except Exception:  # noqa: BLE001 - title sync is best effort
            return ""
        if not isinstance(info, dict):
            return ""
        raw = str(info.get("title") or "").strip()
        if raw and not _OPENCODE_FALLBACK_TITLE_RE.match(raw):
            return desktop_sessions.clean_title(raw)
        if time.monotonic() >= deadline:
            return ""
        time.sleep(0.2)


def _agent_run_opencode(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    import hashlib
    from datetime import datetime

    from mgiaudit import agent_datasets
    from mgiaudit.desktop import opencode_bridge as bridge
    from mgiaudit.harness import (
        QA_ANALYSIS_PLACEHOLDER,
        build_agent_harness_prompt,
        compact_session_summary,
        load_workspace_harness,
        resolve_harness,
        select_history,
        snapshot as harness_snapshot,
    )
    from mgiaudit.skills import resolve_skills

    raw_question = str(payload.get("question") or "").strip()
    if not raw_question:
        raise svc.GuiError("请输入你的问题或分析需求。")
    raw_paths = payload.get("paths")
    if raw_paths is None:
        raw_paths = []
    if isinstance(raw_paths, str):
        raw_paths = [raw_paths] if raw_paths.strip() else []
    if not isinstance(raw_paths, list):
        raise svc.GuiError("paths 参数格式无效。")
    paths = [str(item).strip() for item in raw_paths if str(item).strip()]
    masking_map = _normalise_attachment_masking(payload)
    request_override = payload.get("harness_override")
    if request_override is not None and not isinstance(request_override, dict):
        raise svc.GuiError("harness_override 参数格式无效。")
    session_id = str(payload.get("session_id") or "").strip()
    with state.lock:
        if session_id:
            session = desktop_sessions.load_session(state, session_id)
            if session is None:
                raise svc.GuiError("会话不存在或已被删除，请新建会话。")
        else:
            session = desktop_sessions.new_session()
        history = list(session.get("messages") or [])

    root = state.layout["root"]
    workspace_raw, ws_warnings = load_workspace_harness(root)
    resolved = resolve_harness(
        (state.settings or {}).get("harness"),
        workspace_raw,
        session.get("harness_override"),
        request_override,
        workspace_root=root,
        warnings=ws_warnings,
    )
    harness = resolved["harness"]
    workspace_instructions = resolved["workspace_instructions"]
    try:
        question, selected_skills, skill_warnings = resolve_skills(
            root, payload.get("skills"), raw_question
        )
    except ValueError as exc:
        raise svc.GuiError(str(exc)) from exc
    if not question:
        raise svc.GuiError("请输入你的问题或分析需求。")
    for mentioned in _resolve_workspace_mentions(state, question):
        if mentioned not in paths:
            paths.append(mentioned)
    preferences = (state.settings or {}).get("preferences") or {}
    tools_enabled = (
        payload.get("tools_enabled")
        if isinstance(payload.get("tools_enabled"), bool)
        else bool(preferences.get("tools_enabled", True))
    )
    thinking_enabled = (
        payload.get("thinking_enabled")
        if isinstance(payload.get("thinking_enabled"), bool)
        else bool(preferences.get("thinking_enabled", True))
    )
    requested_approval = (
        payload.get("approval_mode")
        if payload.get("approval_mode") is not None
        else (state.settings or {}).get("approval_mode")
    )
    approval_mode = desktop_settings._normalise_approval_mode(requested_approval)
    harness_warnings = [*resolved["warnings"], *skill_warnings]
    if not paths and harness["file_policy"] == "required":
        raise svc.GuiError(
            "当前 Agent Harness 要求必须添加文件；请通过 + 或 @ 添加文件后再发送，"
            "或在偏好设置中调整 Harness 的文件策略。"
        )

    file_entries: list[dict[str, Any]] = []
    uploads: list[Path] = []
    for rel in paths:
        target = workspace_file_payload(state, rel)
        uploads.append(target)
        file_entries.append({"path": rel, "name": target.name})

    llm_settings = state.settings.get("llm") or {}
    daemon_url = _agent_daemon_url(state)
    if not daemon_url:
        raise svc.GuiError("无法确定 mgiaudit 本地服务地址，OpenCode agent 不可用。")
    try:
        base, password = bridge.client(llm_settings, daemon_url)
    except bridge.OpenCodeError as exc:
        raise svc.GuiError(f"OpenCode agent 启动失败：{exc}") from exc

    oc_sid = str(session.get("opencode_session_id") or "").strip()
    reused_oc = False
    if oc_sid:
        try:
            existing = bridge.get_session(base, password, oc_sid)
        except bridge.OpenCodeError:
            existing = None
        if existing is None:
            # The OpenCode session expired or was removed: release its local
            # datasets/sandbox workspace and create a fresh OpenCode session.
            from mgiaudit import agent_sandbox

            agent_datasets.clear_session(oc_sid)
            agent_sandbox.clear_session(oc_sid)
            oc_sid = ""
        else:
            reused_oc = True
    effort = _normalise_agent_effort(llm_settings.get("reasoning_effort"))
    if effort is None:
        effort = ""
    if "reasoning_effort" in payload and payload.get("reasoning_effort") is not None:
        requested_effort = _normalise_agent_effort(payload.get("reasoning_effort"))
        if requested_effort is not None:
            effort = requested_effort
    if not thinking_enabled:
        effort = "off"

    def _new_oc_session() -> str:
        try:
            created = bridge.create_session(
                base,
                password,
                directory=str(bridge.work_dir()),
                effort=effort,
            )
            bridge.apply_session_options(
                base,
                password,
                created,
                effort=effort,
                tools_enabled=tools_enabled,
            )
            return created
        except bridge.OpenCodeError as exc:
            raise svc.GuiError(f"创建 OpenCode 会话失败：{exc}") from exc

    if not oc_sid:
        oc_sid = _new_oc_session()
    else:
        try:
            bridge.apply_session_options(
                base,
                password,
                oc_sid,
                effort=effort,
                tools_enabled=tools_enabled,
            )
        except bridge.OpenCodeError as exc:
            raise svc.GuiError(f"应用 OpenCode 会话设置失败：{exc}") from exc

    cfg = _agent_cfg(state, "code")
    cfg["harness"] = harness
    cfg["harness_extra"] = {
        "workspace_instructions": workspace_instructions,
        "skills": selected_skills,
    }
    datasets: list[dict[str, Any]] = []
    doc_attachments: list[dict[str, Any]] = []
    image_attachments: list[dict[str, str]] = []
    first_xlsx: (
        tuple[
            bytes,
            str,
            list[dict[str, Any]],
            dict[str, dict[str, dict[str, Any]]],
            dict[str, Any],
        ]
        | None
    ) = None
    if uploads and tools_enabled:
        desktop_jobs.set_stage("正在准备本地脱敏数据集…")
        desktop_jobs.checkpoint()
    for index, target in enumerate(uploads):
        rel = (
            str(file_entries[index]["path"])
            if index < len(file_entries)
            else target.name
        )
        if not tools_enabled:
            continue
        if _is_image_attachment(target):
            image_attachments.append(_image_data_attachment(target))
            desktop_jobs.checkpoint()
            continue
        raw_masking = _attachment_masking_entry(masking_map, rel, target)
        if _is_doc_attachment(target):
            try:
                doc_info = _prepare_doc_attachment_for_agent(
                    state,
                    target,
                    raw_masking,
                    require_explicit=bool(state.web_mode),
                )
            except Exception as exc:  # noqa: BLE001
                raise svc.GuiError(str(exc)) from exc
            if index < len(file_entries):
                file_entries[index]["masking"] = doc_info["receipt"]
            doc_attachments.append(doc_info)
            desktop_jobs.checkpoint()
            continue
        try:
            from mgiaudit.agent import read_xlsx_bytes_frames

            xlsx_bytes, filename = _to_xlsx_for_agent(state, target)
            frames = read_xlsx_bytes_frames(xlsx_bytes)
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(str(exc)) from exc
        selected_infos, selected_states, dataset_cfg = _resolve_attachment_masking(
            state,
            xlsx_bytes,
            filename,
            raw_masking,
            cfg,
            require_explicit=bool(state.web_mode),
            frames=frames,
        )
        if index < len(file_entries):
            file_entries[index]["masking"] = {
                "selected_sheets": [str(info["sheet"]) for info in selected_infos],
                "states": selected_states,
            }
        if first_xlsx is None:
            first_xlsx = (
                xlsx_bytes,
                filename,
                selected_infos,
                selected_states,
                frames,
            )
        try:
            datasets.append(
                agent_datasets.prepare_dataset(
                    session_id=oc_sid,
                    filename=filename,
                    xlsx_bytes=xlsx_bytes,
                    cfg=dataset_cfg,
                    sheet_spec=[str(info["sheet"]) for info in selected_infos],
                    frames=frames,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"本地脱敏数据集准备失败：{exc}") from exc
        desktop_jobs.checkpoint()
    dataset_ids = [str(dataset["id"]) for dataset in datasets]
    if session.get("turns") and oc_sid:
        try:
            history = list(_build_session_detail(state, session).get("messages") or [])
        except Exception:  # noqa: BLE001 - fall back to legacy local history
            pass

    safe_question, question_masker = _scrub_agent_text(state, dataset_ids, question)
    history_summary = ""
    if not reused_oc and history:
        summary = compact_session_summary(history, max_items=8, max_chars=1200)
        if summary.get("text"):
            history_summary, question_masker = _scrub_agent_text(
                state, dataset_ids, str(summary["text"]), question_masker
            )
    _persist_session_tokens(state, oc_sid, extra_tokens=_masker_tokens(question_masker))
    harness_prompt = build_agent_harness_prompt(
        harness,
        has_files=bool(datasets or doc_attachments or image_attachments),
        workspace_instructions=workspace_instructions,
        skills=selected_skills,
    )
    prompt_parts = [harness_prompt]
    if not tools_enabled:
        prompt_parts.append(
            "【工具调用已关闭】用户设置关闭了工具调用：本次回复禁止调用任何工具，"
            "也不要声称读取了附件或工作区内容；只能基于已有对话作答。"
        )
        if uploads:
            names = "、".join(item["name"] for item in file_entries)
            if names:
                prompt_parts.append(
                    f"【本次附件】{names}；由于工具调用已关闭，无法读取其内容。"
                )
    if datasets:
        lines = ["【本次附件数据集】"]
        for dataset in datasets:
            sheets = "、".join(
                state_item["safe_sheet"] for state_item in dataset["sheets"].values()
            )
            lines.append(f"- dataset_id={dataset['id']}；工作表：{sheets}")
        lines.append(
            "以上数据集只通过 mgiaudit_* 工具访问；先 inspect_dataset，再用 run_code 计算。"
        )
        prompt_parts.append("\n".join(lines))
    if doc_attachments:
        prompt_parts.append(
            _doc_attachment_context(
                doc_attachments,
                "文档文本中的 Token（如 ⟦T:…⟧ 或 [T:…]）会在展示前于本地还原；"
                "请直接依据文档内容回答，勿声称读取了未提供的文件。",
            )
        )
    if image_attachments:
        names = "、".join(item["name"] for item in image_attachments)
        prompt_parts.append(
            f"【本次图片附件】{names}\n图片已随消息提供，请直接查看图片内容回答；"
            "不要声称需要读取宿主文件路径。"
        )
    if history_summary:
        prompt_parts.append("【历史会话主题（本地摘要）】\n" + history_summary)
    prompt_parts.append("【用户问题】\n" + safe_question)
    prompt_text = "\n\n".join(prompt_parts)

    model_name = str(llm_settings.get("model") or "opencode")
    timeout = max(
        120.0,
        float(llm_settings.get("timeout") or 120.0) * 4.0,
    )
    desktop_jobs.set_stage(
        "正在由 OpenCode agent 分析…"
        if datasets or doc_attachments or image_attachments
        else "正在由 OpenCode agent 生成回答…"
    )
    desktop_jobs.checkpoint()
    prompt_id = ""
    turn: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            with state.lock:
                state.session_approval_modes[oc_sid] = approval_mode
            prompt_id = (
                bridge.send_prompt(
                    base, password, oc_sid, prompt_text, files=image_attachments
                )
                if image_attachments
                else bridge.send_prompt(base, password, oc_sid, prompt_text)
            )
            bridge.wait_session(
                base,
                password,
                oc_sid,
                timeout=timeout,
                checkpoint=desktop_jobs.checkpoint,
                on_progress=desktop_jobs.set_stage,
                on_trace=desktop_jobs.set_trace,
                prompt_message_id=prompt_id,
            )
            messages = bridge.fetch_messages(base, password, oc_sid)
            turn = bridge.extract_turn(messages, prompt_message_id=prompt_id)
            break
        except desktop_jobs.JobCancelled:
            bridge.interrupt_session(base, password, oc_sid)
            raise
        except bridge.OpenCodeSessionMissing:
            if attempt == 0 and reused_oc:
                oc_sid = _new_oc_session()
                reused_oc = False
                continue
            raise svc.GuiError("OpenCode 会话不存在或已失效，请重试。")
        except bridge.OpenCodeError as exc:
            raise svc.GuiError(f"OpenCode agent 失败：{exc}") from exc
    if turn is None:
        raise svc.GuiError("OpenCode agent 未返回结果。")
    first_turn = not session.get("messages") and not session.get("turns")
    sdk_title = _opencode_generated_title(
        base,
        password,
        oc_sid,
        wait_seconds=1.5 if first_turn else 0.0,
    )

    answer = agent_datasets.restore_text(dataset_ids, str(turn.get("answer") or ""))
    if question_masker is not None:
        answer = question_masker.unmask_text(answer)
    persistent_map: dict[str, str] | None = None
    if "⟦T:" in answer or "[T:" in answer:
        persistent_map = svc.persistent_token_map()
        answer = _restore_document_text_tokens(answer, persistent_map)
    tools = list(turn.get("tools") or [])
    trace = list(turn.get("trace") or [])
    if datasets:
        analysis_payload = agent_datasets.build_analysis_payload(
            dataset_ids,
            answer=answer,
            model_name=model_name,
            provider="opencode",
            extra_errors=harness_warnings,
        )
    else:
        analysis_payload = {
            "mode": "opencode-agent",
            "provider": "opencode",
            "model": model_name,
            "narratives": {},
            "sheets": {},
            "result_preview": None,
            "errors": list(harness_warnings),
        }
    serialized_payload = json.dumps(analysis_payload, ensure_ascii=False, default=str)
    if "⟦T:" in serialized_payload or "[T:" in serialized_payload:
        if persistent_map is None:
            persistent_map = svc.persistent_token_map()
        analysis_payload = _restore_json_tokens(analysis_payload, persistent_map)

    masked_payload: dict[str, Any] | None = None
    if bool(payload.get("mask_first")) and first_xlsx is not None:
        (
            xlsx_bytes,
            filename,
            first_infos,
            first_states,
            first_frames,
        ) = first_xlsx
        masked_artifact = svc.generate_masked_workbook(
            xlsx_bytes,
            filename,
            state.config,
            first_infos,
            first_states,
            svc.default_output_name(filename),
            frames=first_frames,
        )
        masked_name, masked_rel = _write_output(
            state, masked_artifact.output_name, masked_artifact.content
        )
        svc.bind_run_output(masked_artifact.run_id, masked_rel, state.layout["root"])
        masked_payload = {
            "run_id": masked_artifact.run_id,
            "output_name": masked_name,
            "saved_path": masked_rel,
            "download_url": _workspace_file_url(masked_rel, download=True),
            "summary": masked_artifact.summary,
        }
    if bool(payload.get("mask_first")) and masked_payload is None:
        doc_artifact = next(
            (
                item["artifact"]
                for item in doc_attachments
                if isinstance(item.get("artifact"), svc.DocumentArtifact)
            ),
            None,
        )
        if doc_artifact is not None and doc_artifact.run_id:
            masked_name, masked_rel = _write_output(
                state, doc_artifact.output_name, doc_artifact.content
            )
            svc.bind_run_output(doc_artifact.run_id, masked_rel, state.layout["root"])
            masked_payload = {
                "run_id": doc_artifact.run_id,
                "output_name": masked_name,
                "saved_path": masked_rel,
                "download_url": _workspace_file_url(masked_rel, download=True),
                "summary": {
                    "total_replacements": doc_artifact.total_replacements,
                    "seals_removed": doc_artifact.seals_removed,
                },
            }

    skill_ids = [str(skill.get("id") or "") for skill in selected_skills]
    layers = resolved.get("layers") or []
    sources = [
        str(layer.get("name") or "")
        for layer in layers
        if isinstance(layer, dict) and layer.get("name")
    ]
    _, hist_stats = select_history(
        history,
        max_messages=int(harness["history_messages"]),
        max_chars=int(harness["history_char_budget"]),
        analysis_placeholder=QA_ANALYSIS_PLACEHOLDER,
    )
    context_stats = {
        **hist_stats,
        "compacted": bool(session.get("compacted_summary")),
        "summary_included": bool(not reused_oc and history),
        "skills": skill_ids,
        "warnings": harness_warnings,
        "backend": "opencode",
        "opencode_session_id": oc_sid,
        "datasets": dataset_ids,
        "tools": len(tools),
        "tools_enabled": tools_enabled,
        "thinking_enabled": thinking_enabled,
    }
    harness_snap = harness_snapshot(
        harness,
        model=model_name,
        reasoning_effort=effort,
        sources=sources,
        warnings=harness_warnings,
        overridden=list(resolved.get("overridden_fields") or []),
        skills=skill_ids,
        workspace_instructions_sources=list(
            resolved.get("workspace_instructions_sources") or []
        ),
        context=context_stats,
    )
    harness_snap["prompt_sha256"] = hashlib.sha256(
        harness_prompt.encode("utf-8")
    ).hexdigest()[:16]
    harness_snap["workspace_instructions_sha256"] = (
        hashlib.sha256(workspace_instructions.encode("utf-8")).hexdigest()[:16]
        if workspace_instructions
        else ""
    )
    harness_snap["backend"] = "opencode"

    now = datetime.now().isoformat(timespec="seconds")  # noqa: DTZ005
    user_message = {
        "id": desktop_sessions.new_message_id(),
        "role": "user",
        "content": question,
        "files": file_entries,
        "created_at": now,
    }
    if datasets:
        assistant_message = {
            "kind": "analysis",
            "content": answer,
            "analysis": analysis_payload,
            "masked": masked_payload,
            "qa": None,
            "question": question,
            "harness": harness_snap,
            "tools": tools,
            "trace": trace,
        }
    else:
        assistant_message = {
            "kind": "qa",
            "content": answer,
            "qa": {
                "provider": "opencode",
                "model": model_name,
                "mode": "opencode-agent",
            },
            "analysis": None,
            "masked": None,
            "question": question,
            "harness": harness_snap,
            "tools": tools,
            "trace": trace,
        }
    assistant_message["id"] = desktop_sessions.new_message_id()
    assistant_message["role"] = "assistant"
    assistant_message["created_at"] = now

    # Do not duplicate SDK message bodies in the mgiaudit session JSON.  Keep
    # only the metadata SDK cannot know, plus an encrypted artifact for the
    # locally-restored analysis preview (no answer/narratives copy).
    turn_key = prompt_id or desktop_sessions.new_message_id()
    artifact_id = ""
    narrative_key = ""
    if assistant_message.get("analysis") is not None:
        from mgiaudit.masker import load_or_create_key

        analysis_core = dict(analysis_payload or {})
        narratives = analysis_core.pop("narratives", {}) or {}
        narrative_key = next(iter(narratives), "agent")
        artifact_id = desktop_sessions.save_turn_artifact(
            state,
            str(session["id"]),
            turn_key,
            {"analysis": analysis_core},
            load_or_create_key(svc.master_key_path()),
        )
    turn_meta = {
        "turn_key": turn_key,
        "prompt_message_id": prompt_id,
        "user_message_id": user_message["id"],
        "assistant_message_id": assistant_message["id"],
        "question": question,
        "files": file_entries,
        "created_at": now,
        "kind": assistant_message["kind"],
        "harness": harness_snap,
        "masked": masked_payload,
        "qa": assistant_message.get("qa"),
        "artifact": artifact_id,
        "narrative_key": narrative_key,
        "usage": turn.get("usage"),
        "timing": turn.get("timing"),
    }
    with state.lock:
        current = (
            desktop_sessions.load_session(state, session["id"]) if session_id else None
        )
        if current is None:
            current = session
        current["archived_at"] = None
        current["opencode_session_id"] = oc_sid
        current["files"] = file_entries
        if not current.get("messages") and not current.get("turns"):
            if not current.get("title_manual"):
                current["title"] = sdk_title or desktop_sessions.make_title(question)
                current["title_manual"] = False
        elif sdk_title and not current.get("title_manual"):
            current["title"] = sdk_title
        current.setdefault("turns", []).append(turn_meta)
        current.setdefault("messages", [])
        saved = desktop_sessions.save_session(state, current)
    override = {
        **turn_meta,
        "answer": answer,
        "tools": tools,
        "trace": trace,
        "analysis": assistant_message.get("analysis"),
        "user_message_id": user_message["id"],
        "assistant_message_id": assistant_message["id"],
        "usage": turn.get("usage"),
        "timing": turn.get("timing"),
    }
    detail = _build_session_detail(state, saved, overrides={turn_key: override})
    return {
        "kind": "analysis" if datasets else "qa",
        "masked": masked_payload,
        "qa": assistant_message.get("qa"),
        "analysis": analysis_payload,
        "session_id": detail["id"],
        "session": detail,
        "harness": harness_snap,
    }


def _tool_needs_approval(short: str, arguments: dict[str, Any], mode: str) -> bool:
    """Decide whether an MCP tool call needs explicit user approval."""
    mode = desktop_settings._normalise_approval_mode(mode)
    if mode in {"full", "readonly"}:
        return False
    side_effect_tools = {"sandbox_write", "sandbox_bash", "sandbox_export"}
    if short not in side_effect_tools:
        return False
    if mode == "ask":
        return True
    # auto (recommended): isolated sandbox calls are auto-approved; only a
    # workspace export that may overwrite an existing file needs confirmation.
    if short == "sandbox_export":
        return bool(arguments.get("overwrite"))
    return False


def _approval_preview(short: str, arguments: dict[str, Any]) -> tuple[str, str]:
    if short == "sandbox_bash":
        command = str(arguments.get("command") or "").strip()
        snippet = " ".join(command.split())
        if len(snippet) > 200:
            snippet = snippet[:200] + "…"
        return ("在沙盒中执行 shell 命令", snippet)
    if short == "sandbox_write":
        path = str(arguments.get("path") or "")
        content = str(arguments.get("content") or "")
        return ("写入沙盒工作区文件", f"{path}（{len(content.encode('utf-8'))} 字节）")
    if short == "sandbox_export":
        path = str(arguments.get("path") or "")
        name = str(arguments.get("name") or "")
        target = name or path.rsplit("/", 1)[-1]
        action = "覆盖导出到工作区" if arguments.get("overwrite") else "导出到工作区"
        return (f"{action}：{target}", f"沙盒来源：{path}")
    return (short, "")


def _restore_export_bytes(
    state: DesktopState,
    session_id: str,
    payload: bytes,
    suffix: str,
    stats: dict[str, int],
) -> bytes:
    """Best-effort local restore before exporting sandbox artifacts.

    Agent-generated tables often still contain session-level ``⟦T:...⟧``
    tokens (and those may wrap tokens from an earlier persistent masking run).
    Restore them through the session dataset maskers, then any persistent run
    vaults, so exported files are readable without a manual restore step.
    Numeric scaling is left as-is (derived tables have no reliable inverse
    unless the original schema/aggregation is known).
    """
    from mgiaudit import agent_datasets
    from mgiaudit.masker import TOKEN_RE
    from mgiaudit.vault_tool import token_map

    dataset_ids = agent_datasets.dataset_ids_for_session(session_id)
    persistent_map: dict[str, str] | None = None

    def restore_text(text: str) -> str:
        nonlocal persistent_map
        original = text
        restored = (
            agent_datasets.restore_text(dataset_ids, text) if dataset_ids else text
        )
        if "⟦T:" in restored:
            if persistent_map is None:
                persistent_map = {}
                for record in svc.list_runs():
                    try:
                        _meta, vault = svc._load_run_vault(record.run_id)
                        persistent_map.update(token_map(vault))
                    except Exception:  # noqa: BLE001 - skip damaged runs
                        continue

            def _repl(match: re.Match[str]) -> str:
                token = match.group(0)
                value = persistent_map.get(token)
                if value is None:
                    return token
                stats["tokens"] = stats.get("tokens", 0) + 1
                return value

            restored = TOKEN_RE.sub(_repl, restored)
        if restored != original:
            stats["cells"] = stats.get("cells", 0) + 1
        return restored

    suffix = suffix.lower()
    if suffix == ".xlsx":
        try:
            from openpyxl import load_workbook

            workbook = load_workbook(io.BytesIO(payload))
            changed = False
            try:
                for sheet in workbook.worksheets:
                    for row in sheet.iter_rows():
                        for cell in row:
                            value = cell.value
                            if isinstance(value, str) and "⟦T:" in value:
                                restored = restore_text(value)
                                if restored != value:
                                    cell.value = restored
                                    changed = True
                if not changed:
                    return payload
                out = io.BytesIO()
                workbook.save(out)
                return out.getvalue()
            finally:
                workbook.close()
        except Exception:  # noqa: BLE001 - leave original bytes on failure
            return payload
    if suffix in {
        ".txt",
        ".md",
        ".csv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".py",
        ".tsv",
    }:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            return payload
        return restore_text(text).encode("utf-8")
    return payload


def _restore_json_tokens(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _restore_document_text_tokens(value, mapping)
    if isinstance(value, list):
        return [_restore_json_tokens(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _restore_json_tokens(item, mapping) for key, item in value.items()}
    return value


def mcp_tool_call(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    """Dispatch one MCP tool call from the OpenCode SDK host (local loopback)."""
    from mgiaudit import agent_datasets, agent_sandbox

    name = str(payload.get("name") or "").strip()
    short = name[len("mgiaudit_") :] if name.startswith("mgiaudit_") else name
    arguments = payload.get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}
    session_id = str(payload.get("session_id") or "").strip() or None
    try:
        settings = state.settings if state is not None else {}
        approval_mode = ""
        if state is not None and session_id:
            with state.lock:
                approval_mode = str(state.session_approval_modes.get(session_id) or "")
        if not approval_mode:
            approval_mode = str((settings or {}).get("approval_mode") or "auto")
        approval_mode = desktop_settings._normalise_approval_mode(approval_mode)
        if approval_mode == "readonly" and short in {
            "sandbox_write",
            "sandbox_bash",
            "sandbox_export",
        }:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "当前权限为仅可查看：不能写入文件、执行命令或导出文件。请让用户在输入框切换为「工作区内修改」或「完全权限」后再试。",
                    }
                ],
                "isError": True,
            }
        if _tool_needs_approval(short, arguments, approval_mode):
            summary, detail = _approval_preview(short, arguments)
            decision = desktop_approvals.request(
                session_id or "", short, summary, detail
            )
            if decision != "approve":
                return {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "用户未批准该操作（审批被拒绝或超时），工具调用未执行。"
                                if decision == "deny"
                                else "等待用户审批超时，工具调用未执行。"
                            ),
                        }
                    ],
                    "isError": True,
                }
        if short == "list_datasets":
            result: Any = agent_datasets.list_datasets(session_id)
        elif short == "inspect_dataset":
            result = agent_datasets.inspect_dataset(
                str(arguments.get("dataset_id") or ""),
                session_id=session_id,
                sheet=arguments.get("sheet"),
                max_rows=int(arguments.get("max_rows") or 10),
            )
        elif short == "run_code":
            result = agent_datasets.run_tool_code(
                str(arguments.get("dataset_id") or ""),
                str(arguments.get("code") or ""),
                session_id=session_id,
                sheet=arguments.get("sheet"),
            )
        elif short == "sandbox_list":
            result = agent_sandbox.list_files(
                session_id or "",
                str(arguments.get("path") or ""),
                recursive=bool(arguments.get("recursive")),
            )
        elif short == "sandbox_read":
            result = agent_sandbox.read_file(
                session_id or "",
                str(arguments.get("path") or ""),
                offset=int(arguments.get("offset") or 1),
                limit=int(arguments.get("limit") or 200),
            )
        elif short == "sandbox_write":
            result = agent_sandbox.write_file(
                session_id or "",
                str(arguments.get("path") or ""),
                str(
                    arguments.get("content")
                    if arguments.get("content") is not None
                    else ""
                ),
                append=bool(arguments.get("append")),
            )
        elif short == "sandbox_bash":
            result = agent_sandbox.run_bash(
                session_id or "",
                str(arguments.get("command") or ""),
                timeout=float(
                    arguments.get("timeout") or agent_sandbox.DEFAULT_BASH_TIMEOUT
                ),
            )
        elif short == "sandbox_export":
            raw_name = arguments.get("name")
            source_rel = str(arguments.get("path") or "")
            suffix = Path(source_rel).suffix
            restore_stats: dict[str, int] = {"cells": 0, "tokens": 0}

            def _transform(raw: bytes) -> bytes:
                if state is None:
                    return raw
                return _restore_export_bytes(
                    state, session_id or "", raw, suffix, restore_stats
                )

            result = agent_sandbox.export_to_workspace(
                session_id or "",
                state.layout["root"],
                source_rel,
                name=None if raw_name in (None, "") else str(raw_name),
                overwrite=bool(arguments.get("overwrite")),
                transform=_transform,
            )
            result["restored_cells"] = int(restore_stats.get("cells", 0))
            result["restored_tokens"] = int(restore_stats.get("tokens", 0))
            try:
                svc.record_gui_audit(
                    state.config,
                    "sandbox_export",
                    session=session_id or "",
                    source_path=result.get("source_path"),
                    output_name=result.get("name"),
                    bytes=result.get("size"),
                    overwritten=result.get("overwritten"),
                    restored_cells=result.get("restored_cells"),
                    restored_tokens=result.get("restored_tokens"),
                )
            except Exception:  # noqa: BLE001 - audit failure never blocks export
                pass
        else:
            return {
                "content": [{"type": "text", "text": f"未知 mgiaudit 工具：{name}"}],
                "isError": True,
            }
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, ensure_ascii=False, default=str),
                }
            ],
            "isError": False,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
            "isError": True,
        }


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------


class DesktopHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], state: DesktopState):
        self.desktop_state = state
        super().__init__(address, DesktopRequestHandler)


class DesktopRequestHandler(BaseHTTPRequestHandler):
    server_version = f"mgiaudit-desktop/{__version__}"
    server: DesktopHTTPServer

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        origin = self.headers.get("Origin", "").strip()
        web_auth = self.server.desktop_state.web_auth
        if origin and (
            self._wps_token_ok()
            or (
                web_auth is not None
                and web_auth.same_origin(origin, desktop_web.request_host(self.headers))
            )
        ):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: Any) -> None:
        self._send_bytes(status, json_dumps(payload), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _wps_token_ok(self) -> bool:
        expected = getattr(self.server.desktop_state, "wps_token", "")
        provided = self.headers.get("X-MGI-WPS-Token", "")
        return bool(
            expected and provided and secrets.compare_digest(expected, provided)
        )

    def _host_allowed(self) -> bool:
        state = self.server.desktop_state
        return desktop_web.host_allowed(
            self.headers.get("Host", ""),
            web_mode=bool(state.web_mode),
            public_origin=str(os.environ.get("MGIAUDIT_WEB_PUBLIC_ORIGIN", "") or ""),
            allowed_hosts=os.environ.get("MGIAUDIT_WEB_ALLOWED_HOSTS", ""),
        )

    def _reject_cross_origin(self) -> bool:
        if not self._host_allowed():
            self._error(403, "请求来源主机未授权。")
            return True
        # Native desktop/API clients send no Origin; WPS add-in pages are
        # file:// origins and carry the per-run token; browser pages must be
        # same-origin (or the configured public origin).
        origin = self.headers.get("Origin", "").strip()
        if not origin or self._wps_token_ok():
            return False
        state = self.server.desktop_state
        web_auth = state.web_auth
        host = desktop_web.request_host(self.headers)
        if web_auth is not None and web_auth.same_origin(origin, host):
            return False
        self._error(403, "跨域请求被拒绝：来源未授权。")
        return True

    def _internal_token_ok(self) -> bool:
        expected = getattr(self.server.desktop_state, "internal_token", "")
        provided = self.headers.get("X-MGI-MCP-Token", "")
        return bool(
            expected and provided and secrets.compare_digest(expected, provided)
        )

    def _authenticated(self) -> bool:
        state = self.server.desktop_state
        if self._wps_token_ok():
            return True
        web_auth = state.web_auth
        if web_auth is None:
            return True
        return web_auth.authenticated(self.headers)

    def _require_api_auth(self, *, allow_internal: bool = False) -> bool:
        if self._authenticated():
            return True
        if allow_internal and self._internal_token_ok():
            return True
        self._error(401, "请先登录。")
        return False

    def _send_static(self, asset: tuple[bytes, str]) -> None:
        body, content_type = asset
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _login_secure(self) -> bool:
        return desktop_web.is_secure_request(self.headers)

    def _content_length(self, limit: int) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            raise ValueError("缺少 Content-Length。")
        try:
            length = int(raw)
        except ValueError as exc:
            raise ValueError("Content-Length 无效。") from exc
        if length < 0 or length > limit:
            raise ValueError("请求内容过大或格式错误。")
        return length

    def _read_body(self, limit: int) -> bytes:
        length = self._content_length(limit)
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            raise ValueError("请求内容不完整。")
        return data

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_body(MAX_JSON_BYTES)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求 JSON 格式不正确。") from exc
        if not isinstance(payload, dict):
            raise ValueError("请求 JSON 必须是对象。")
        return payload

    def _job_id(self) -> str:
        return str(self.headers.get("X-Job-Id", "") or "").strip()

    def _run_job(self, label: str, fn: Any, *args: Any) -> Any:
        with desktop_jobs.job_scope(self._job_id(), label) as job:
            if job is not None:
                job.set_stage(label)
            desktop_jobs.checkpoint()
            result = fn(*args)
            desktop_jobs.checkpoint()
            return result

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("MGIAUDIT_DESKTOP_DEBUG"):
            super().log_message(format, *args)

    def _attachment(self, filename: str, content_type: str) -> dict[str, str]:
        ascii_name = filename.encode("ascii", "ignore").decode() or "download"
        quoted = urllib.parse.quote(filename)
        return {
            "Content-Disposition": (
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"
            ),
            "Content-Type": content_type,
        }

    # -- OPTIONS / GET / PUT / POST --------------------------------------
    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._host_allowed():
            self._error(403, "请求来源主机未授权。")
            return
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        state = self.server.desktop_state
        web_auth = state.web_auth
        host = desktop_web.request_host(self.headers)
        allowed = self._wps_token_ok() or (
            web_auth is not None and web_auth.proxy_origin_allowed(origin, host)
        )
        if not allowed:
            self._error(403, "跨域请求被拒绝：来源未授权。")
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-Filename, X-MGI-WPS-Token, X-Job-Id, Authorization",
        )
        self.send_header("Access-Control-Max-Age", "600")
        if self.headers.get("Access-Control-Request-Private-Network") == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if self._reject_cross_origin():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            query = urllib.parse.parse_qs(parsed.query)
            state = self.server.desktop_state

            asset = desktop_web.static_asset(path)
            if asset is not None:
                self._send_static(asset)
                return

            if path == "/api/auth/status":
                web_auth = state.web_auth
                if web_auth is None:
                    self._json(
                        200,
                        {
                            "auth_required": False,
                            "authenticated": True,
                            "web_mode": bool(state.web_mode),
                        },
                    )
                    return
                self._json(
                    200,
                    {
                        "auth_required": bool(
                            getattr(web_auth, "required", False) or web_auth.enabled
                        ),
                        "authenticated": bool(web_auth.authenticated(self.headers)),
                        "web_mode": bool(state.web_mode),
                    },
                )
                return

            if path.startswith("/api/") and path not in {"/api/health"}:
                if not self._require_api_auth():
                    return

            if path == "/api/health":
                payload = {
                    "ok": True,
                    "pid": os.getpid(),
                    "version": __version__,
                    "jobs": True,
                }
                if not state.web_mode:
                    payload["workspace_dir"] = str(state.layout["root"])
                self._json(200, payload)
                return
            if path == "/api/job/status":
                jid = (query.get("job_id") or [""])[0]
                self._json(200, desktop_jobs.status(jid))
                return
            if path == "/api/approvals/pending":
                sid = (query.get("session_id") or [""])[0]
                self._json(200, {"pending": desktop_approvals.pending(sid or None)})
                return
            if path == "/api/llm/models":
                from mgiaudit.llm_client import LLMError, list_models

                llm = dict((state.settings or {}).get("llm") or {})
                if bool(llm.get("mock")):
                    self._json(
                        200,
                        {"ok": False, "models": [], "message": "当前为 Mock 模式。"},
                    )
                    return
                try:
                    models = list_models(
                        str(llm.get("base_url") or ""),
                        str(llm.get("api_key") or ""),
                    )
                except LLMError as exc:
                    self._json(200, {"ok": False, "models": [], "message": str(exc)})
                    return
                self._json(200, {"ok": True, "models": models})
                return
            if path == "/api/bootstrap":
                self._json(200, bootstrap_payload(state))
                return
            if path == "/api/settings":
                self._json(200, {"settings": _settings_payload(state)})
                return
            if path == "/api/harness/schema":
                from mgiaudit.harness import harness_schema

                self._json(200, {"schema": harness_schema()})
                return
            if path == "/api/harness/preview":
                self._json(200, harness_preview_payload(state))
                return
            if path == "/api/harness/export":
                from mgiaudit.harness import HARNESS_VERSION, normalise_harness

                self._json(
                    200,
                    {
                        "version": HARNESS_VERSION,
                        "harness": normalise_harness(
                            (state.settings or {}).get("harness")
                        ),
                    },
                )
                return
            if path == "/api/skills":
                from mgiaudit.skills import list_skills

                self._json(200, {"skills": list_skills(state.layout["root"])})
                return
            if path == "/api/sessions":
                self._json(200, {"sessions": desktop_sessions.list_sessions(state)})
                return
            session_stats_match = re.fullmatch(r"/api/sessions/([^/]+)/stats", path)
            if session_stats_match:
                sid = urllib.parse.unquote(session_stats_match.group(1))
                session = desktop_sessions.load_session(state, sid)
                if session is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                stats: dict[str, Any] = {
                    "available": False,
                    "session_id": sid,
                }
                oc_sid = str(session.get("opencode_session_id") or "").strip()
                llm_settings = (state.settings or {}).get("llm") or {}
                if oc_sid and not bool(llm_settings.get("mock")):
                    try:
                        from mgiaudit.desktop import opencode_bridge as bridge

                        base, password = bridge.client(
                            llm_settings, _agent_daemon_url(state)
                        )
                        usage = bridge.session_usage(base, password, oc_sid)
                        if isinstance(usage, dict):
                            stats = {
                                **usage,
                                "available": True,
                                "session_id": sid,
                            }
                    except Exception as exc:  # noqa: BLE001 - stats are best effort
                        stats["error"] = f"{type(exc).__name__}: {exc}"
                self._json(200, {"stats": stats})
                return
            session_match = re.fullmatch(r"/api/sessions/([^/]+)", path)
            if session_match:
                sid = urllib.parse.unquote(session_match.group(1))
                session = desktop_sessions.load_session(state, sid)
                if session is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                self._json(200, {"session": _build_session_detail(state, session)})
                return
            if path == "/api/runs":
                self._json(200, {"runs": [_run_payload(r) for r in svc.list_runs()]})
                return
            match = re.fullmatch(r"/api/runs/([^/]+)/download", path)
            if match:
                file_path, filename = run_download_path(match.group(1))
                ctype = {
                    ".docx": DOCX_MIME,
                    ".pdf": PDF_MIME,
                    ".xlsx": XLSX_MIME,
                }.get(file_path.suffix.lower(), "application/octet-stream")
                headers = self._attachment(filename, ctype)
                headers.pop("Content-Type", None)
                self._send_bytes(200, file_path.read_bytes(), ctype, headers)
                return
            match = re.fullmatch(r"/api/runs/([^/]+)", path)
            if match:
                self._json(200, run_detail(state, match.group(1)))
                return

            if path == "/api/workspace/files":
                entries = workspace_files(state, (query.get("q") or [""])[0])
                self._json(
                    200,
                    {"workspace_dir": str(state.layout["root"]), "files": entries},
                )
                return
            if path == "/api/workspace/browse":
                self._json(
                    200,
                    browse_workspace_directories(state, (query.get("path") or [""])[0]),
                )
                return
            if path == "/api/workspace/file":
                target = workspace_file_payload(state, (query.get("path") or [""])[0])
                ctype = (
                    mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                )
                if target.suffix.lower() == ".xlsx":
                    ctype = XLSX_MIME
                headers = self._attachment(target.name, ctype)
                headers.pop("Content-Type", None)
                self._send_bytes(200, target.read_bytes(), ctype, headers)
                return
            if path == "/api/workspace/file/preview":
                target = workspace_file_payload(state, (query.get("path") or [""])[0])
                self._json(200, _preview_workspace_file(target))
                return

            if path == "/api/policy":
                self._json(200, policy_payload(state))
                return
            if path == "/api/policy/export":
                self._send_bytes(
                    200,
                    svc.export_gui_policy_yaml(svc.load_gui_policy(state.config)),
                    "application/x-yaml; charset=utf-8",
                    self._attachment("mgiaudit_policy.yaml", "application/x-yaml"),
                )
                return
            if path == "/api/audit":
                try:
                    limit = int((query.get("limit") or ["500"])[0])
                except ValueError:
                    limit = 500
                self._json(200, audit_payload(state, max(1, min(limit, 5000))))
                return
            if path == "/api/audit/download":
                raw = svc.read_audit_log(state.config)
                self._send_bytes(
                    200,
                    raw,
                    "application/x-ndjson; charset=utf-8",
                    self._attachment("mgiaudit_audit.jsonl", "application/x-ndjson"),
                )
                return

            self._error(404, "未找到该接口。")

        except svc.GuiError as exc:
            self._error(404, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"服务内部错误：{type(exc).__name__}: {exc}")

    def do_PUT(self) -> None:  # noqa: N802
        if self._reject_cross_origin():
            return
        try:
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            state = self.server.desktop_state
            if path.startswith("/api/") and not self._require_api_auth():
                return
            if path == "/api/settings":
                self._json(200, {"settings": update_settings(state, self._read_json())})
                return
            session_harness = re.fullmatch(r"/api/sessions/([^/]+)/harness", path)
            if session_harness:
                sid = urllib.parse.unquote(session_harness.group(1))
                payload = self._read_json()
                raw = payload.get("harness_override")
                if raw is not None and not isinstance(raw, dict):
                    raise svc.GuiError("harness_override 参数格式无效。")
                detail = desktop_sessions.set_session_harness(state, sid, raw)
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                reloaded = desktop_sessions.load_session(state, sid)
                if reloaded is not None:
                    detail = _build_session_detail(state, reloaded)
                resolved = resolve_state_harness(state, session=detail)
                self._json(
                    200,
                    {
                        "session": detail,
                        "effective": _resolved_harness_payload(resolved),
                    },
                )
                return
            if path == "/api/policy":
                payload = self._read_json()
                policy = payload.get("policy")
                if not isinstance(policy, dict):
                    raise svc.GuiError("缺少策略配置。")
                svc.save_gui_policy(policy, state.config)
                self._json(200, policy_payload(state))
                return
            self._error(404, "未找到该接口。")
        except (svc.GuiError, ValueError) as exc:
            self._error(400, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"服务内部错误：{type(exc).__name__}: {exc}")

    def do_POST(self) -> None:  # noqa: N802
        if self._reject_cross_origin():
            return
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            state = self.server.desktop_state

            web_auth = state.web_auth
            if path == "/api/auth/login":
                payload = self._read_json()
                if web_auth is None or web_auth.disabled:
                    self._json(
                        200,
                        {"ok": True, "auth_required": False, "authenticated": True},
                    )
                    return
                ip = str(self.client_address[0] if self.client_address else "")
                ok, message = web_auth.login(str(payload.get("password") or ""), ip)
                if not ok:
                    status = 429 if "频繁" in message else 401
                    self._json(status, {"ok": False, "error": message})
                    return
                cookie = web_auth.make_cookie()
                self._send_bytes(
                    200,
                    json_dumps(
                        {"ok": True, "auth_required": True, "authenticated": True}
                    ),
                    "application/json; charset=utf-8",
                    {
                        "Set-Cookie": web_auth.cookie_header(
                            cookie, secure=self._login_secure()
                        )
                    },
                )
                return
            if path == "/api/auth/logout":
                headers = {}
                if web_auth is not None:
                    headers["Set-Cookie"] = web_auth.clear_cookie_header(
                        secure=self._login_secure()
                    )
                self._send_bytes(
                    200,
                    json_dumps({"ok": True}),
                    "application/json; charset=utf-8",
                    headers,
                )
                return
            if not self._require_api_auth(allow_internal=(path == "/api/mcp/tool")):
                return

            if path == "/api/job/control":
                payload = self._read_json()
                self._json(
                    200,
                    desktop_jobs.control(
                        str(payload.get("job_id") or ""),
                        str(payload.get("action") or ""),
                    ),
                )
                return
            if path == "/api/approvals/resolve":
                payload = self._read_json()
                resolved = desktop_approvals.resolve(
                    str(payload.get("id") or ""),
                    str(payload.get("decision") or ""),
                )
                self._json(200, {"ok": resolved})
                return
            if path == "/api/inspect":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(
                    200,
                    self._run_job(
                        "正在读取工作簿（解析工作表与列信息）…",
                        inspect_upload,
                        state,
                        data,
                        filename,
                    ),
                )
                return
            if path == "/api/mask":
                self._json(
                    200,
                    self._run_job(
                        "正在应用脱敏策略并生成副本…",
                        mask_upload,
                        state,
                        self._read_json(),
                    ),
                )
                return
            if path == "/api/doc/inspect":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(
                    200,
                    self._run_job(
                        "正在读取文档（扫描版 PDF 会自动 OCR）…",
                        doc_inspect_upload,
                        state,
                        data,
                        filename,
                    ),
                )
                return
            if path == "/api/workspace/inspect":
                payload = self._read_json()
                self._json(
                    200,
                    self._run_job(
                        "正在读取工作区文件…",
                        inspect_workspace_upload,
                        state,
                        str(payload.get("path") or ""),
                    ),
                )
                return
            if path == "/api/doc/mask":
                self._json(
                    200,
                    self._run_job(
                        "正在生成脱敏文档并写入 vault…",
                        doc_mask_upload,
                        state,
                        self._read_json(),
                    ),
                )
                return
            if path == "/api/doc/resolve-masked":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(
                    200,
                    self._run_job(
                        "正在识别脱敏文档对应的脱敏记录…",
                        resolve_masked_doc_file,
                        state,
                        data,
                        filename,
                    ),
                )
                return
            if path == "/api/doc/restore/apply":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                run_id = str((query.get("run_id") or [""])[0])
                output_name = str((query.get("output_name") or [""])[0])
                self._json(
                    200,
                    self._run_job(
                        "正在还原修改后的文档…",
                        restore_doc_upload,
                        state,
                        data,
                        filename,
                        run_id,
                        output_name,
                    ),
                )
                return
            if path == "/api/restore/run":
                self._json(
                    200,
                    self._run_job(
                        "正在还原数据…",
                        restore_run_action,
                        state,
                        self._read_json(),
                    ),
                )
                return
            if path == "/api/restore/processed/inspect":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(200, processed_inspect(state, data, filename))
                return
            if path == "/api/restore/processed/apply":
                self._json(200, processed_restore(state, self._read_json()))
                return
            if path == "/api/restore/processed/resolve-masked":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(
                    200,
                    self._run_job(
                        "正在识别脱敏副本对应的脱敏记录…",
                        resolve_masked_file_run,
                        state,
                        data,
                        filename,
                    ),
                )
                return
            if path == "/api/policy":
                payload = self._read_json()
                policy = payload.get("policy")
                if not isinstance(policy, dict):
                    raise svc.GuiError("缺少策略配置。")
                svc.save_gui_policy(policy, state.config)
                self._json(200, policy_payload(state))
                return
            if path == "/api/policy/import":
                data = self._read_body(MAX_JSON_BYTES)
                svc.import_gui_policy_yaml(data, state.config)
                self._json(200, policy_payload(state))
                return
            if path == "/api/policy/reset":
                svc.save_gui_policy(svc.default_gui_policy(), state.config)
                self._json(200, policy_payload(state))
                return
            if path == "/api/mcp/tool":
                self._json(200, mcp_tool_call(state, self._read_json()))
                return
            if path == "/api/llm/test":
                self._json(200, test_llm_settings(state, self._read_json()))
                return
            if path == "/api/settings":
                self._json(200, {"settings": update_settings(state, self._read_json())})
                return
            if path == "/api/harness/import":
                payload = self._read_json()
                harness = (
                    payload.get("harness")
                    if isinstance(payload.get("harness"), dict)
                    else payload
                )
                if not isinstance(harness, dict):
                    raise svc.GuiError("缺少 Harness 配置。")
                self._json(
                    200,
                    {"settings": update_settings(state, {"harness": harness})},
                )
                return
            if path == "/api/sessions/new":
                with state.lock:
                    created = desktop_sessions.save_session(
                        state, desktop_sessions.new_session()
                    )
                detail = _build_session_detail(state, created)
                self._json(
                    200,
                    {
                        "session": detail,
                        "sessions": desktop_sessions.list_sessions(state),
                    },
                )
                return
            if path == "/api/sessions/compact":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                existing = desktop_sessions.load_session(state, sid)
                if existing is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                history = list(
                    _build_session_detail(state, existing).get("messages") or []
                )
                detail = desktop_sessions.compact_session(state, sid, history)
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                reloaded = desktop_sessions.load_session(state, sid)
                detail = _build_session_detail(state, reloaded) if reloaded else detail
                self._json(
                    200,
                    {
                        "ok": True,
                        "id": sid,
                        "session": detail,
                        "compacted": detail.get("compacted_summary"),
                    },
                )
                return
            if path == "/api/sessions/archive":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                archived = payload.get("archived", True)
                if not isinstance(archived, bool):
                    raise svc.GuiError("archived 参数必须为布尔值。")
                detail = desktop_sessions.archive_session(state, sid, archived)
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                reloaded = desktop_sessions.load_session(state, sid)
                if reloaded is not None:
                    detail = _build_session_detail(state, reloaded)
                self._json(
                    200,
                    {
                        "ok": True,
                        "id": sid,
                        "archived": bool(detail.get("archived_at")),
                        "session": detail,
                        "sessions": desktop_sessions.list_sessions(state),
                    },
                )
                return
            if path == "/api/sessions/rename":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                title = str(payload.get("title") or "").strip()
                try:
                    detail = desktop_sessions.rename_session(state, sid, title)
                except ValueError as exc:
                    raise svc.GuiError(str(exc)) from exc
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                reloaded = desktop_sessions.load_session(state, sid)
                if reloaded is not None:
                    detail = _build_session_detail(state, reloaded)
                self._json(
                    200,
                    {
                        "ok": True,
                        "id": sid,
                        "session": detail,
                        "sessions": desktop_sessions.list_sessions(state),
                    },
                )
                return
            if path == "/api/sessions/pin":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                pinned = payload.get("pinned", True)
                if not isinstance(pinned, bool):
                    raise svc.GuiError("pinned 参数必须为布尔值。")
                detail = desktop_sessions.pin_session(state, sid, pinned)
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                reloaded = desktop_sessions.load_session(state, sid)
                if reloaded is not None:
                    detail = _build_session_detail(state, reloaded)
                self._json(
                    200,
                    {
                        "ok": True,
                        "id": sid,
                        "pinned": bool(detail.get("pinned_at")),
                        "session": detail,
                        "sessions": desktop_sessions.list_sessions(state),
                    },
                )
                return
            if path == "/api/sessions/delete":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                location = desktop_sessions.session_location(state, sid)
                existing = desktop_sessions.load_session_any(state, sid)
                if not desktop_sessions.delete_session(state, sid):
                    raise svc.GuiError("会话不存在或已被删除。")
                if isinstance(existing, dict):
                    oc_sid = str(existing.get("opencode_session_id") or "").strip()
                    owner_sessions_dir = (
                        location.get("sessions_dir")
                        if isinstance(location, dict)
                        else None
                    )
                    desktop_sessions.clear_session_artifacts(
                        state, sid, sessions_dir=owner_sessions_dir
                    )
                    if oc_sid:
                        from mgiaudit import agent_datasets, agent_sandbox
                        from mgiaudit.desktop import opencode_bridge as bridge

                        agent_datasets.clear_session(oc_sid)
                        agent_datasets.delete_session_tokens(
                            desktop_sessions.session_tokens_path(
                                state, oc_sid, sessions_dir=owner_sessions_dir
                            )
                        )
                        agent_sandbox.clear_session(oc_sid)
                        bridge.delete_if_running(oc_sid)
                        with state.lock:
                            state.session_approval_modes.pop(oc_sid, None)
                self._json(
                    200,
                    {
                        "ok": True,
                        "id": sid,
                        "sessions": desktop_sessions.list_sessions(state),
                    },
                )
                return
            if path == "/api/agent/run":
                self._json(
                    200,
                    self._run_job(
                        "正在处理分析任务…",
                        agent_run,
                        state,
                        self._read_json(),
                    ),
                )
                return
            if path == "/api/shutdown":
                if state.web_mode:
                    self._error(403, "Web 模式不提供停止服务接口。")
                    return
                self._json(200, {"ok": True, "pid": os.getpid()})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path == "/api/workspace/reveal":
                if state.web_mode:
                    self._error(403, "Web 模式请直接下载文件，不支持打开服务器目录。")
                    return
                payload = self._read_json()
                self._json(
                    200,
                    reveal_workspace_file(state, str(payload.get("path") or "")),
                )
                return
            if path == "/api/workspace/delete":
                payload = self._read_json()
                self._json(
                    200,
                    delete_workspace_file(state, str(payload.get("path") or "")),
                )
                return
            if path == "/api/workspace/rename":
                payload = self._read_json()
                self._json(
                    200,
                    rename_workspace_file(
                        state,
                        str(payload.get("path") or ""),
                        str(payload.get("new_name") or ""),
                    ),
                )
                return
            if path == "/api/workspace/pick-directory":
                payload = self._read_json()
                self._json(
                    200,
                    pick_workspace_directory(state, str(payload.get("initial") or "")),
                )
                return
            if path == "/api/workspace/upload":
                data = self._read_body(MAX_UPLOAD_BYTES)
                if not data:
                    raise svc.GuiError("文件内容为空。")
                filename = urllib.parse.unquote(
                    self.headers.get("X-Filename", "")
                ).strip()
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                base = Path(filename.replace("\\", "/")).name
                if not base:
                    raise svc.GuiError("缺少文件名。")
                rel = _import_workspace_file(state, data, base)
                self._json(
                    200,
                    {
                        "path": rel,
                        "name": Path(rel).name,
                        "size": len(data),
                        "download_url": _workspace_file_url(rel, download=True),
                    },
                )
                return
            self._error(404, "未找到该接口。")
        except desktop_jobs.JobCancelled as exc:
            self._error(409, str(exc))
        except (svc.GuiError, ValueError) as exc:
            self._error(400, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"服务内部错误：{type(exc).__name__}: {exc}")


def create_server(
    host: str = "127.0.0.1",
    port: int = 0,
    config_path: str | Path | None = None,
) -> tuple[DesktopHTTPServer, DesktopState]:
    state = load_desktop_state(config_path)
    state.wps_token = secrets.token_urlsafe(32)
    state.internal_token = secrets.token_urlsafe(32)
    # The SDK host launches the MCP stdio server as a child process; it calls
    # back into this daemon with a per-process internal token so web auth does
    # not break agent tool calls.
    os.environ["MGIAUDIT_MCP_TOKEN"] = state.internal_token
    server = DesktopHTTPServer((host, int(port)), state)
    return server, state


# ---------------------------------------------------------------------------
# Daemon + window launcher
# ---------------------------------------------------------------------------


def _http_json(
    url: str, *, method: str = "GET", timeout: float = 3.0, payload: Any = None
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def alive_daemon() -> dict[str, Any] | None:
    info = desktop_settings.read_daemon_state()
    if not info:
        return None
    try:
        health = _http_json(
            str(info.get("url", "")).rstrip("/") + "/api/health", timeout=2.0
        )
        if isinstance(health, dict) and health.get("ok"):
            info = {
                **info,
                "workspace_dir": health.get("workspace_dir"),
                "version": health.get("version"),
            }
            return info
    except Exception:  # noqa: BLE001
        pass
    desktop_settings.clear_daemon_state()
    return None


def ensure_daemon(
    *,
    config_path: str | None = None,
    timeout: float = 25.0,
    host: str | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    info = alive_daemon()
    if info:
        mismatch = (host is not None and str(info.get("host") or "") != str(host)) or (
            port is not None and int(info.get("port") or 0) != int(port)
        )
        if mismatch:
            request_shutdown()
            info = None
    if info:
        return info
    desktop_settings.clear_daemon_state()
    log_path = desktop_settings.daemon_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fd = open(log_path, "ab", buffering=0)
    env = os.environ.copy()
    env["MGIAUDIT_DESKTOP_HOME"] = str(desktop_settings.desktop_home())
    cmd = [sys.executable, "-m", "mgiaudit.desktop.app", "--serve"]
    if host is not None:
        cmd += ["--host", str(host)]
    if port is not None:
        cmd += ["--port", str(int(port))]
    if config_path:
        cmd += ["--config", str(config_path)]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_fd,
        stderr=log_fd,
        **popen_session_kwargs(),
        env=env,
        cwd=str(Path.cwd()),
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        info = alive_daemon()
        if info:
            return info
        time.sleep(0.2)
    tail = ""
    try:
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
    except OSError:
        pass
    raise RuntimeError(f"后台守护进程启动失败。" + (f"\n{tail}" if tail else ""))


def request_shutdown() -> bool:
    info = alive_daemon()
    if not info:
        return False
    try:
        _http_json(
            str(info["url"]).rstrip("/") + "/api/shutdown",
            method="POST",
            timeout=3.0,
            payload={},
        )
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + 8
    while time.time() < deadline:
        if alive_daemon() is None:
            return True
        time.sleep(0.2)
    return False


def run_serve(config_path: str | None, host: str, port: int) -> int:
    server, state = create_server(host, port, config_path)
    actual_host, actual_port = server.server_address[0], server.server_address[1]
    display_host = "127.0.0.1" if actual_host in {"0.0.0.0", "::"} else actual_host
    url = f"http://{display_host}:{actual_port}/"
    daemon_info = {
        "pid": os.getpid(),
        "url": url,
        "host": actual_host,
        "port": actual_port,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "config_path": str(Path(config_path).resolve()) if config_path else None,
        "wps_token": state.wps_token,
    }
    state.daemon_info = daemon_info
    desktop_settings.write_daemon_state(daemon_info)
    desktop_settings.sync_wps_connection(daemon_info)
    print(f"[mgiaudit desktop] 本地服务：{url}", flush=True)

    def _stop(*_args: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        try:
            from mgiaudit.desktop import opencode_bridge as bridge

            bridge.shutdown()
        except Exception:  # noqa: BLE001
            pass
        server.server_close()
        current = desktop_settings.read_daemon_state()
        if current and int(current.get("pid") or 0) == os.getpid():
            desktop_settings.clear_daemon_state()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mgiaudit-desktop",
        description="mgiaudit 桌面版：本地 XLSX / 文档脱敏、还原与分析工作台",
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）"
    )
    parser.add_argument(
        "--port", type=int, default=0, help="监听端口（默认自动选择空闲端口）"
    )
    parser.add_argument(
        "--config", default=None, help="配置文件路径（默认 config.yaml）"
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="作为后台守护进程在当前进程运行服务（内部使用）",
    )
    parser.add_argument(
        "--foreground", action="store_true", help="在前台运行服务（Ctrl+C 退出）"
    )
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="确保后台守护进程已启动并打印地址，不打开窗口",
    )
    parser.add_argument("--quit", action="store_true", help="停止后台守护进程")
    parser.add_argument("--status", action="store_true", help="查看守护进程与设置状态")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.serve or args.foreground:
        return run_serve(args.config, args.host, args.port)
    if args.status:
        active = alive_daemon()
        print(
            json.dumps(
                {
                    "running": bool(active),
                    "daemon": active,
                    "settings": desktop_settings.public_settings(
                        desktop_settings.load_settings()
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.quit:
        stopped = request_shutdown()
        print(
            "[mgiaudit desktop] 后台守护进程已停止。"
            if stopped
            else "[mgiaudit desktop] 后台守护进程未运行。"
        )
        return 0
    try:
        info = ensure_daemon(config_path=args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    url = str(info["url"])
    print(
        f"[mgiaudit desktop] 后台服务：{url}（守护进程 PID {info.get('pid', '?')}）",
        flush=True,
    )
    if args.no_window:
        return 0
    print(
        f"[mgiaudit desktop] 后台守护进程已就绪，请在浏览器打开 {url}。",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
