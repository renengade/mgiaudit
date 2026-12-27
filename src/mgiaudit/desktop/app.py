"""mgiaudit native desktop backend daemon.

The daemon is a standard-library HTTP server that wraps the tested service
layer (``gui_service``, ``agent``, ``vault``) for the Rune native desktop app.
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
from mgiaudit.wincompat import popen_session_kwargs, secure_fd

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_UPLOADS_KEPT = 24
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
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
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
    lock: threading.Lock = field(default_factory=threading.Lock)
    daemon_info: dict[str, Any] = field(default_factory=dict)
    wps_token: str = ""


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
            {"name": "help", "desc": "查看可用命令与 @ 文件用法", "usage": "/help"},
        ],
    }


def _remember_upload(state: DesktopState, file_id: str, entry: dict[str, Any]) -> None:
    with state.lock:
        state.uploads[file_id] = entry
        state.upload_order.append(file_id)
        while len(state.upload_order) > MAX_UPLOADS_KEPT:
            old = state.upload_order.pop(0)
            state.uploads.pop(old, None)


def _import_workspace_file(state: DesktopState, data: bytes, filename: str) -> str:
    """Return a workspace-relative name for ``data`` without duplicating files.

    If the workspace already contains an identical file (same name and bytes,
    or same bytes under another top-level name) that existing file is reused.
    Otherwise the file is written once into the workspace root.
    """
    root = state.layout["root"].resolve()
    base = Path(str(filename).replace("\\", "/").rsplit("/", 1)[-1] or "file").name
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
    target = _unique_path(state.layout["root"], filename)
    _write_private(target, data)
    rel = target.relative_to(state.layout["root"]).as_posix()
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
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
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
            text = path.read_text(encoding="utf-8", errors="replace")[:4000]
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


# ---------------------------------------------------------------------------
# Workbook inspect + mask (XLSX)
# ---------------------------------------------------------------------------


def inspect_upload(state: DesktopState, data: bytes, filename: str) -> dict[str, Any]:
    if not data:
        raise svc.GuiError("文件内容为空。")
    if len(data) > MAX_UPLOAD_BYTES:
        raise svc.GuiError("文件过大（上限 200 MB）。")
    raw_base = _clean_filename_header(filename)
    if raw_base.lower().endswith(".xls"):
        data, raw_base = svc.convert_xls_bytes(data, raw_base)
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
    sheets: list[dict[str, Any]] = []
    for info in infos:
        columns: list[dict[str, Any]] = []
        for col in info["columns"]:
            sample_text, sample_row = svc.column_sample(col)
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
                    "allowed": _allowed_kinds(col.get("dtype", "")),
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
    """Identify the saved document vault for a user-selected masked copy B."""
    del state
    base = svc.validate_source_filename(filename)
    kind = _doc_kind_from_name(base)
    if not data:
        raise svc.GuiError("所选脱敏副本内容为空。")
    tokens = doc_mask.scan_tokens(data, kind)
    if not tokens:
        raise svc.GuiError(
            "所选脱敏副本 B 中没有可还原的 Token；请确认选择的是本机生成的脱敏文档。"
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
        raise svc.GuiError("所选脱敏副本 B 未找到对应的本机脱敏记录。")
    return best[1]


def restore_doc_upload(
    state: DesktopState, data: bytes, filename: str, run_id: str
) -> dict[str, Any]:
    """Restore tokens in an uploaded modified Word/PDF using a run vault."""
    base = svc.validate_source_filename(filename)
    kind = _doc_kind_from_name(base)
    if not data:
        raise svc.GuiError("修改后的文档内容为空。")
    if not run_id or not svc.RUN_ID_RE.fullmatch(run_id):
        raise svc.GuiError("缺少有效的脱敏记录编号。")
    meta = _read_json_file(_run_dir_checked(run_id) / "meta.json")
    run_kind = str(meta.get("file_type") or "")
    if run_kind and run_kind != kind:
        raise svc.GuiError("所选脱敏副本与修改文档的格式不一致，请选择同一格式的 Word / PDF。")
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
    output_name = svc.default_restore_name(base)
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
            "所选脱敏文件 B 未在本机找到对应的脱敏记录；请确认它是由本机 mgiaudit 生成的脱敏副本。"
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
        try:
            settings["workspace_dir"] = str(
                desktop_settings.validate_workspace(payload["workspace_dir"])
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


def _to_xlsx_for_agent(
    state: DesktopState, path: Path
) -> tuple[bytes, str, tempfile_path : Path | None]:
    """Return xlsx bytes + filename + optional temp file for an uploaded dataset."""
    suffix = path.suffix.lower()
    filename = path.name
    if suffix == ".xlsx":
        return path.read_bytes(), filename, None
    if suffix == ".xls":
        data, new_name = svc.convert_xls_bytes(path.read_bytes(), filename)
        return data, new_name, None
    if suffix in {".csv", ".txt"}:
        try:
            frame = pd.read_csv(path)
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"无法读取表格文件：{exc}") from exc
        buffer = io.BytesIO()
        sheet = "Sheet1"
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            frame.to_excel(writer, sheet_name=sheet, index=False)
        return buffer.getvalue(), Path(filename).stem + ".xlsx", None
    raise svc.GuiError(
        "Agent 分析支持 .xlsx / .xls / .csv 文件；Word/PDF 请使用文档脱敏。"
    )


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

    file_entries: list[dict[str, str]] = []
    upload: Path | None = None
    for rel in paths:
        target = workspace_file_payload(state, rel)
        if upload is None:
            upload = target
        file_entries.append({"path": rel, "name": target.name})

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

    if not paths:
        # Pure question answering: no input file is required.
        cfg = _agent_cfg(state, "code")
        llm, mode, provider = _build_agent_llm(state, payload)
        cfg["llm"]["mode"] = mode
        model_name = str(
            llm_settings.get("model") or ("MockLLM" if provider == "mock" else "")
        )
        selected_messages, history_stats = select_history(
            active_history,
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
            system_parts.append("压缩前会话摘要（本地生成）：\n" + compacted_text)
        auto_summary = ""
        if history_stats.get("truncated") and history_stats.get("used_messages", 0) > 0:
            auto_summary = summarise_omitted_topics(
                active_history,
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
        desktop_jobs.set_stage("正在生成回答…")
        desktop_jobs.checkpoint()
        chat_messages: list[dict[str, str]] = [
            {"role": "system", "content": system_content}
        ]
        for msg in selected_messages:
            chat_messages.append({"role": msg["role"], "content": msg["content"]})
        chat_messages.append({"role": "user", "content": question})
        try:
            answer = llm.chat(chat_messages)
        except LLMError as exc:
            raise svc.GuiError(f"回答失败：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"回答失败：{exc}") from exc
        desktop_jobs.checkpoint()
        answer = str(answer or "").strip()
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
    xlsx_bytes, filename, _unused = _to_xlsx_for_agent(state, upload)
    masked_payload: dict[str, Any] | None = None
    if bool(payload.get("mask_first")):
        infos = svc.inspect_workbook(
            xlsx_bytes, filename, state.config, include_samples=False
        )
        states = svc.initial_states(infos)
        masked_artifact = svc.generate_masked_workbook(
            xlsx_bytes,
            filename,
            state.config,
            infos,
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
    cfg = _agent_cfg(state, "code")
    cfg["audit"] = {**(cfg.get("audit") or {}), "enabled": False}
    cfg["harness"] = harness
    cfg["harness_extra"] = {
        "workspace_instructions": workspace_instructions,
        "skills": selected_skills,
    }
    llm, mode, provider = _build_agent_llm(state, payload)
    cfg["llm"]["mode"] = mode
    model_name = str(llm_settings.get("model") or "MockLLM")
    context, history_stats = _conversation_context(
        active_history,
        limit=int(harness["history_messages"]),
        char_budget=int(harness["history_char_budget"]),
        compacted_text=compacted_text,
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
                sheets=payload.get("sheets") or "all",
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

    file_entries: list[dict[str, str]] = []
    uploads: list[Path] = []
    for rel in paths:
        target = workspace_file_payload(state, rel)
        uploads.append(target)
        file_entries.append({"path": rel, "name": target.name})

    llm_settings = state.settings.get("llm") or {}
    daemon_url = str(state.daemon_info.get("url") or "").strip().rstrip("/")
    if not daemon_url:
        daemon_url = (
            str(
                os.environ.get("MGIAUDIT_DESKTOP_URL")
                or os.environ.get("MGIAUDIT_DAEMON_URL")
                or ""
            )
            .strip()
            .rstrip("/")
        )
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
    effort = str(llm_settings.get("reasoning_effort") or "").strip().lower()

    def _new_oc_session() -> str:
        try:
            return bridge.create_session(
                base,
                password,
                directory=str(bridge.work_dir()),
                effort=effort,
            )
        except bridge.OpenCodeError as exc:
            raise svc.GuiError(f"创建 OpenCode 会话失败：{exc}") from exc

    if not oc_sid:
        oc_sid = _new_oc_session()

    cfg = _agent_cfg(state, "code")
    cfg["harness"] = harness
    cfg["harness_extra"] = {
        "workspace_instructions": workspace_instructions,
        "skills": selected_skills,
    }
    datasets: list[dict[str, Any]] = []
    first_xlsx: tuple[bytes, str] | None = None
    if uploads:
        desktop_jobs.set_stage("正在准备本地脱敏数据集…")
        desktop_jobs.checkpoint()
    for target in uploads:
        try:
            xlsx_bytes, filename, _unused = _to_xlsx_for_agent(state, target)
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(str(exc)) from exc
        if first_xlsx is None:
            first_xlsx = (xlsx_bytes, filename)
        try:
            datasets.append(
                agent_datasets.prepare_dataset(
                    session_id=oc_sid,
                    filename=filename,
                    xlsx_bytes=xlsx_bytes,
                    cfg=cfg,
                    sheet_spec=payload.get("sheets") or None,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise svc.GuiError(f"本地脱敏数据集准备失败：{exc}") from exc
        desktop_jobs.checkpoint()
    dataset_ids = [str(dataset["id"]) for dataset in datasets]

    safe_question = agent_datasets.scrub_text(dataset_ids, question)
    harness_prompt = build_agent_harness_prompt(
        harness,
        has_files=bool(datasets),
        workspace_instructions=workspace_instructions,
        skills=selected_skills,
    )
    prompt_parts = [harness_prompt]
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
    if not reused_oc and history:
        summary = compact_session_summary(history, max_items=8, max_chars=1200)
        if summary.get("text"):
            prompt_parts.append("【历史会话主题（本地摘要）】\n" + str(summary["text"]))
    prompt_parts.append("【用户问题】\n" + safe_question)
    prompt_text = "\n\n".join(prompt_parts)

    model_name = str(llm_settings.get("model") or "opencode")
    timeout = max(
        120.0,
        float(llm_settings.get("timeout") or 120.0) * 4.0,
    )
    desktop_jobs.set_stage(
        "正在由 OpenCode agent 分析…" if datasets else "正在由 OpenCode agent 生成回答…"
    )
    desktop_jobs.checkpoint()
    prompt_id = ""
    turn: dict[str, Any] | None = None
    for attempt in range(2):
        try:
            prompt_id = bridge.send_prompt(base, password, oc_sid, prompt_text)
            bridge.wait_session(
                base,
                password,
                oc_sid,
                timeout=timeout,
                checkpoint=desktop_jobs.checkpoint,
                on_progress=desktop_jobs.set_stage,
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

    answer = agent_datasets.restore_text(dataset_ids, str(turn.get("answer") or ""))
    persistent_map: dict[str, str] | None = None
    if "⟦T:" in answer:
        persistent_map = svc.persistent_token_map()
        answer = svc.restore_text_with_runs(answer, persistent_map)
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
    if "⟦T:" in json.dumps(analysis_payload, ensure_ascii=False, default=str):
        if persistent_map is None:
            persistent_map = svc.persistent_token_map()
        analysis_payload = _restore_json_tokens(analysis_payload, persistent_map)

    masked_payload: dict[str, Any] | None = None
    if bool(payload.get("mask_first")) and first_xlsx is not None:
        xlsx_bytes, filename = first_xlsx
        infos = svc.inspect_workbook(
            xlsx_bytes, filename, state.config, include_samples=False
        )
        states = svc.initial_states(infos)
        masked_artifact = svc.generate_masked_workbook(
            xlsx_bytes,
            filename,
            state.config,
            infos,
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

    skill_ids = [str(skill.get("id") or "") for skill in selected_skills]
    layers = resolved.get("layers") or []
    sources = [
        str(layer.get("name") or "")
        for layer in layers
        if isinstance(layer, dict) and layer.get("name")
    ]
    selected_hist, hist_stats = select_history(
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
    with state.lock:
        current = (
            desktop_sessions.load_session(state, session["id"]) if session_id else None
        )
        if current is None:
            current = session
        current["archived_at"] = None
        current["opencode_session_id"] = oc_sid
        current["files"] = file_entries
        if not current.get("messages"):
            current["title"] = desktop_sessions.make_title(question)
        current.setdefault("messages", []).extend([user_message, assistant_message])
        saved = desktop_sessions.save_session(state, current)
    detail = desktop_sessions.session_detail(saved)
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
    if mode == "full":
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
        return svc.restore_text_with_runs(value, mapping)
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
        approval_mode = str((settings or {}).get("approval_mode") or "auto")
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
        if origin and self._wps_token_ok():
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

    def _reject_cross_origin(self) -> bool:
        # Native desktop clients send no Origin; WPS add-in pages are file://
        # origins and must carry the daemon's per-run token on every request.
        origin = self.headers.get("Origin", "").strip()
        if origin and not self._wps_token_ok():
            self._error(403, "跨域请求被拒绝：缺少有效的 WPS 访问令牌。")
            return True
        return False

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
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, X-Filename, X-MGI-WPS-Token, X-Job-Id",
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

            if path == "/api/health":
                self._json(
                    200,
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "version": __version__,
                        "workspace_dir": str(state.layout["root"]),
                        "jobs": True,
                    },
                )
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
            session_match = re.fullmatch(r"/api/sessions/([^/]+)", path)
            if session_match:
                sid = urllib.parse.unquote(session_match.group(1))
                session = desktop_sessions.load_session(state, sid)
                if session is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
                self._json(200, {"session": desktop_sessions.session_detail(session)})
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
                query = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(self.path).query
                )
                run_id = str((query.get("run_id") or [""])[0])
                self._json(
                    200,
                    self._run_job(
                        "正在还原修改后的文档…",
                        restore_doc_upload,
                        state,
                        data,
                        filename,
                        run_id,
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
            if path == "/api/sessions/compact":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                detail = desktop_sessions.compact_session(state, sid)
                if detail is None:
                    self._error(404, "会话不存在或已被删除。")
                    return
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
            if path == "/api/sessions/delete":
                payload = self._read_json()
                sid = str(payload.get("id") or "").strip()
                existing = desktop_sessions.load_session(state, sid)
                if not desktop_sessions.delete_session(state, sid):
                    raise svc.GuiError("会话不存在或已被删除。")
                if isinstance(existing, dict):
                    oc_sid = str(existing.get("opencode_session_id") or "").strip()
                    if oc_sid:
                        from mgiaudit import agent_datasets, agent_sandbox
                        from mgiaudit.desktop import opencode_bridge as bridge

                        agent_datasets.clear_session(oc_sid)
                        agent_sandbox.clear_session(oc_sid)
                        bridge.delete_if_running(oc_sid)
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
                self._json(200, {"ok": True, "pid": os.getpid()})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if path == "/api/workspace/reveal":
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
    *, config_path: str | None = None, timeout: float = 25.0
) -> dict[str, Any]:
    info = alive_daemon()
    if info:
        return info
    desktop_settings.clear_daemon_state()
    log_path = desktop_settings.daemon_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fd = open(log_path, "ab", buffering=0)
    env = os.environ.copy()
    env["MGIAUDIT_DESKTOP_HOME"] = str(desktop_settings.desktop_home())
    cmd = [sys.executable, "-m", "mgiaudit.desktop.app", "--serve"]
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
        "[mgiaudit desktop] 后台守护进程已就绪；桌面界面请运行 ./mgiaudit-desktop 或 ./mgiaudit-rune-desktop。",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
