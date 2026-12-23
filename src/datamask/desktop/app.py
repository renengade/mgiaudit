"""datamask desktop daemon: local service for the Rune-style desktop workbench.

The daemon is a standard-library HTTP server that wraps the tested service
layer (``gui_service``, ``agent``, ``vault``).  It can run in the background
(``--serve``) and be reused by later window launches, so the terminal does not
have to stay open.

Modules exposed over ``/api/*``:
  settings / workspace dir / close behavior / LLM API config
  workspace upload, files, previews, downloads
  xlsx inspect + mask, docx/pdf inspect + mask
  run restore, processed-workbook restore
  policy get/save/import/export/reset, audit list/download
  agent run (mask first, then analyze on masked data, restore locally)
"""

from __future__ import annotations

import argparse
import copy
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
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pandas as pd

from datamask import __version__
from datamask import gui_service as svc
from datamask.desktop import settings as desktop_settings

STATIC_DIR = Path(__file__).resolve().parent / "static"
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
    return {
        "id": record.run_id,
        "created_at": record.created_at,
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
    run_dir: Path, masked_file: str
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    path = (run_dir / (masked_file or "masked.xlsx")).resolve()
    previews: dict[str, dict[str, Any]] = {}
    policy_rows: list[dict[str, str]] = []
    if path.parent != run_dir.resolve() or not path.is_file():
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


def _load_state_config(state: DesktopState) -> dict[str, Any]:
    cfg = svc.load_app_config(state.config_path)
    cfg.setdefault("audit", {})["log_file"] = str(state.layout["root"] / "audit.jsonl")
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
    data = desktop_settings.public_settings(state.settings)
    data["workspace"] = {
        "root": str(state.layout["root"]),
        "uploads": str(state.layout["uploads"]),
        "downloads": str(state.layout["downloads"]),
        "runs": str(state.layout["runs"]),
    }
    data["daemon"] = dict(state.daemon_info)
    return data


def bootstrap_payload(state: DesktopState) -> dict[str, Any]:
    return {
        "app": {
            "name": "datamask",
            "version": __version__,
            "tagline": "本地优先的 Excel / 文档脱敏与还原工作台",
            "supported": [".xlsx", ".xls", ".docx", ".pdf"],
        },
        "kind_options": _KIND_OPTIONS,
        "runs": [_run_payload(record) for record in svc.list_runs()],
        "settings": _settings_payload(state),
        "commands": [
            {"name": "mask", "desc": "打开工作簿脱敏", "usage": "/mask [文件]"},
            {"name": "restore", "desc": "打开还原中心", "usage": "/restore"},
            {
                "name": "analyze",
                "desc": "脱敏后用 LLM 分析需求",
                "usage": "/analyze <需求>",
            },
            {"name": "files", "desc": "查看已生成/下载文件", "usage": "/files"},
            {"name": "policy", "desc": "配置默认脱敏策略", "usage": "/policy"},
            {"name": "audit", "desc": "查看本机审计日志", "usage": "/audit"},
            {"name": "model", "desc": "配置 LLM API 连接", "usage": "/model"},
            {
                "name": "workspace",
                "desc": "切换本地工作区目录",
                "usage": "/workspace [目录]",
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


def _save_upload_copy(state: DesktopState, data: bytes, filename: str) -> str:
    target = _unique_path(state.layout["uploads"], filename)
    _write_private(target, data)
    return target.relative_to(state.layout["root"]).as_posix()


def _write_download(state: DesktopState, filename: str, data: bytes) -> tuple[str, str]:
    target = _unique_path(state.layout["downloads"], filename)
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


def workspace_files(state: DesktopState, query: str = "") -> list[dict[str, Any]]:
    root = state.layout["root"].resolve()
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    q = str(query or "").strip().lower()
    for sub, _kind, _label in (
        (state.layout["uploads"], "upload", "上传文件"),
        (state.layout["downloads"], None, None),
    ):
        if not sub.is_dir():
            continue
        for path in sorted(sub.rglob("*")):
            if not path.is_file():
                continue
            try:
                rel = path.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            if rel in seen:
                continue
            seen.add(rel)
            kind, label = _classify_download(path.name)
            if sub == state.layout["uploads"]:
                kind, label = "upload", "上传文件"
            if q and q not in path.name.lower() and q not in rel.lower():
                continue
            stat = path.stat()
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
    upload_path = _save_upload_copy(state, data, base)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "xlsx",
            "data": data,
            "filename": base,
            "infos": infos,
            "upload_path": upload_path,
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
        "upload_path": upload_path,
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
    saved_name, saved_rel = _write_download(
        state, artifact.output_name, artifact.content
    )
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
    masked_file = str(meta.get("masked_file") or "masked.xlsx")
    previews, policy_rows = _read_saved_workbook(run_dir, masked_file)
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
    masked_file = str(meta.get("masked_file") or "masked.xlsx")
    path = (run_dir / masked_file).resolve()
    base = run_dir.resolve()
    if path.parent != base or not path.is_file():
        raise svc.GuiError("脱敏副本不存在或已被移除。")
    filename = str(meta.get("masked_filename") or f"{run_id}.xlsx")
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
    upload_path = _save_upload_copy(state, data, base)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "doc",
            "file_kind": kind,
            "data": data,
            "filename": base,
            "info": info,
            "upload_path": upload_path,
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
        "upload_path": upload_path,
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
    artifact = svc.generate_masked_document(
        upload["data"], filename, state.config, fields, output_name
    )
    saved_name, saved_rel = _write_download(
        state, artifact.output_name, artifact.content
    )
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
        "token_count": int(artifact.token_count),
        "restore_available": bool(artifact.restore_available),
        "run": _run_payload(run_record) if run_record is not None else None,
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
    saved_name, saved_rel = _write_download(state, output_name, artifact.content)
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
    upload_path = _save_upload_copy(state, data, base)
    _remember_upload(
        state,
        file_id,
        {
            "kind": "processed",
            "data": data,
            "filename": base,
            "upload_path": upload_path,
        },
    )
    return {
        "file_id": file_id,
        "filename": base,
        "upload_path": upload_path,
        "tokens_found": len(tokens),
        "runs": runs,
        "output_name": svc.default_restore_name(base),
    }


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
    saved_name, saved_rel = _write_download(state, output_name, result.content)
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


def audit_payload(state: DesktopState, limit: int = 500) -> dict[str, Any]:
    return {
        "events": _jsonable(svc.load_audit_events(state.config, limit=limit)),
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
    llm_patch = payload.get("llm")
    if isinstance(llm_patch, dict):
        llm = dict(settings.get("llm") or {})
        for key in ("base_url", "model", "temperature", "timeout", "mode", "mock"):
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


# ---------------------------------------------------------------------------
# Agent: mask first, then analyze masked data, restore locally
# ---------------------------------------------------------------------------


def _agent_cfg(state: DesktopState, mode: str) -> dict[str, Any]:
    cfg = copy.deepcopy(state.config)
    cfg.setdefault("llm", {})["mode"] = mode
    cfg["audit"] = dict(cfg.get("audit") or {})
    cfg["audit"]["log_file"] = str(state.layout["root"] / "audit.jsonl")
    return cfg


def _build_agent_llm(
    state: DesktopState, payload: dict[str, Any]
) -> tuple[Any, str, str]:
    from datamask.llm_client import MockLLM, OpenAICompatLLM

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
        base_url=str(llm.get("base_url") or "https://api.openai.com/v1"),
        api_key=api_key,
        model=str(llm.get("model") or "gpt-4o-mini"),
        temperature=float(llm.get("temperature", 0.2)),
        timeout=float(llm.get("timeout", 120)),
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


def agent_run(state: DesktopState, payload: dict[str, Any]) -> dict[str, Any]:
    from datamask.agent import analyze as agent_analyze
    from datamask.llm_client import LLMError

    question = str(payload.get("question") or "").strip()
    if not question:
        raise svc.GuiError("请输入你的分析需求。")
    raw_paths = payload.get("paths")
    if isinstance(raw_paths, str):
        raw_paths = [raw_paths]
    if not isinstance(raw_paths, list) or not raw_paths:
        raise svc.GuiError("请先用 @ 引用或上传数据文件。")
    rel = str(raw_paths[0])
    upload = workspace_file_payload(state, rel)
    xlsx_bytes, filename, _unused = _to_xlsx_for_agent(state, upload)
    stem = Path(filename).stem
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    cfg = _agent_cfg(state, "code")
    llm, mode, provider = _build_agent_llm(state, payload)
    cfg["llm"]["mode"] = mode

    import tempfile

    with tempfile.TemporaryDirectory(prefix="datamask-agent-") as tmp:
        tmp_dir = Path(tmp)
        work_path = tmp_dir / filename
        work_path.write_bytes(xlsx_bytes)
        # Step 1: mask first (default / workspace policy), saving masked copy + vault.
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
        masked_name, masked_rel = _write_download(
            state, masked_artifact.output_name, masked_artifact.content
        )
        # Step 2: analysis using masked data (agent masks internally before any LLM call).
        report_name = f"{stem}_分析报告_{stamp}.xlsx"
        report_path = state.layout["downloads"] / report_name
        vault_path = (
            state.layout["analysis"] / f"vault_{stamp}_{secrets.token_hex(2)}.enc"
        )
        key_path = state.layout["keys"] / "master.key"
        try:
            result = agent_analyze(
                excel_path=work_path,
                question=question,
                cfg=cfg,
                llm=llm,
                sheets=payload.get("sheets") or "all",
                out_path=report_path,
                vault_path=vault_path,
                key_path=key_path,
                audit_log=cfg.get("audit", {}).get("log_file"),
            )
        except (LLMError, RuntimeError, ValueError) as exc:
            raise svc.GuiError(f"分析失败：{exc}") from exc
        report_rel = report_path.relative_to(state.layout["root"]).as_posix()
        result_df = result.get("result")
        preview = (
            frame_preview(result_df, limit=20)
            if isinstance(result_df, pd.DataFrame) and not result_df.empty
            else None
        )
        return {
            "masked": {
                "run_id": masked_artifact.run_id,
                "output_name": masked_name,
                "saved_path": masked_rel,
                "download_url": _workspace_file_url(masked_rel, download=True),
                "summary": masked_artifact.summary,
            },
            "analysis": {
                "mode": mode,
                "provider": provider,
                "model": str(
                    (state.settings.get("llm") or {}).get("model") or "MockLLM"
                ),
                "report_name": report_name,
                "report_path": report_rel,
                "download_url": _workspace_file_url(report_rel, download=True),
                "narratives": result.get("narratives") or {},
                "sheets": {
                    name: {
                        "warnings": info.get("warnings", []),
                        "llm_mode": info.get("llm_mode", "code"),
                    }
                    for name, info in (result.get("sheets") or {}).items()
                },
                "result_preview": preview,
                "errors": result.get("errors") or [],
            },
            "file_url": _workspace_file_url(report_rel, download=True),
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
    server_version = f"datamask-desktop/{__version__}"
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

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if os.environ.get("DATAMASK_DESKTOP_DEBUG"):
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

    # -- GET --------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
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
                    },
                )
                return
            if path == "/api/bootstrap":
                self._json(200, bootstrap_payload(state))
                return
            if path == "/api/settings":
                self._json(200, {"settings": _settings_payload(state)})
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
                    self._attachment("datamask_policy.yaml", "application/x-yaml"),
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
                    self._attachment("datamask_audit.jsonl", "application/x-ndjson"),
                )
                return

            if path in {"/", "/index.html"}:
                static_name = "index.html"
            elif path == "/favicon.ico":
                static_name = "favicon.svg"
            elif path.startswith("/assets/"):
                static_name = path[len("/assets/") :]
            else:
                static_name = ""
            if static_name:
                safe_name = Path(static_name).name
                if safe_name != static_name:
                    self._error(404, "资源不存在。")
                    return
                file_path = STATIC_DIR / safe_name
                if file_path.is_file():
                    ctype = {
                        ".html": "text/html; charset=utf-8",
                        ".css": "text/css; charset=utf-8",
                        ".js": "application/javascript; charset=utf-8",
                        ".svg": "image/svg+xml",
                        ".png": "image/png",
                    }.get(file_path.suffix.lower(), "application/octet-stream")
                    self._send_bytes(200, file_path.read_bytes(), ctype)
                    return
            self._error(404, "未找到该资源。")
        except svc.GuiError as exc:
            self._error(404, str(exc))
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"服务内部错误：{type(exc).__name__}: {exc}")

    # -- PUT --------------------------------------------------------------
    def do_PUT(self) -> None:  # noqa: N802
        try:
            path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
            state = self.server.desktop_state
            if path == "/api/settings":
                self._json(200, {"settings": update_settings(state, self._read_json())})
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

    # -- POST -------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(parsed.path)
            state = self.server.desktop_state

            if path == "/api/inspect":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(200, inspect_upload(state, data, filename))
                return
            if path == "/api/mask":
                self._json(200, mask_upload(state, self._read_json()))
                return
            if path == "/api/doc/inspect":
                data = self._read_body(MAX_UPLOAD_BYTES)
                filename = self.headers.get("X-Filename", "")
                if not filename:
                    raise svc.GuiError("缺少文件名。")
                self._json(200, doc_inspect_upload(state, data, filename))
                return
            if path == "/api/doc/mask":
                self._json(200, doc_mask_upload(state, self._read_json()))
                return
            if path == "/api/restore/run":
                self._json(200, restore_run_action(state, self._read_json()))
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
            if path == "/api/settings":
                self._json(200, {"settings": update_settings(state, self._read_json())})
                return
            if path == "/api/agent/run":
                self._json(200, agent_run(state, self._read_json()))
                return
            if path == "/api/shutdown":
                self._json(200, {"ok": True, "pid": os.getpid()})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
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
                rel = _save_upload_copy(state, data, base)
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
    server = DesktopHTTPServer((host, int(port)), state)
    return server, state


# ---------------------------------------------------------------------------
# Daemon + window launcher
# ---------------------------------------------------------------------------


def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def browser_candidates() -> list[str]:
    candidates: list[str] = []
    if sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        ]
        rels = [
            "Google/Chrome/Application/chrome.exe",
            "Chromium/Application/chrome.exe",
            "Microsoft/Edge/Application/msedge.exe",
        ]
        for root in roots:
            if not root:
                continue
            for rel in rels:
                path = Path(root) / rel
                if path.is_file():
                    candidates.append(str(path))
    elif _is_wsl():
        for base in (
            "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
            "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe",
            "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe",
        ):
            if Path(base).is_file():
                candidates.append(base)
    else:
        for name in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "brave-browser",
            "microsoft-edge",
            "microsoft-edge-stable",
        ):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    return list(dict.fromkeys(candidates))


def browser_command(executable: str, url: str) -> list[str]:
    return [
        executable,
        f"--app={url}",
        "--window-size=1500,950",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
    ]


def open_desktop_window(url: str, *, prefer_default: bool = False) -> bool:
    if prefer_default:
        return bool(webbrowser.open(url))
    for executable in browser_candidates():
        try:
            subprocess.Popen(
                browser_command(executable, url),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            continue
    return bool(webbrowser.open(url))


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
    env["DATAMASK_DESKTOP_HOME"] = str(desktop_settings.desktop_home())
    cmd = [sys.executable, "-m", "datamask.desktop.app", "--serve"]
    if config_path:
        cmd += ["--config", str(config_path)]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_fd,
        stderr=log_fd,
        start_new_session=True,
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
    }
    state.daemon_info = daemon_info
    desktop_settings.write_daemon_state(daemon_info)
    print(f"[datamask desktop] 本地服务：{url}", flush=True)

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
        server.server_close()
        current = desktop_settings.read_daemon_state()
        if current and int(current.get("pid") or 0) == os.getpid():
            desktop_settings.clear_daemon_state()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datamask-desktop",
        description="datamask 桌面版：本地 XLSX / 文档脱敏、还原与分析工作台",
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
    parser.add_argument(
        "--default-browser",
        action="store_true",
        help="使用系统默认浏览器而不是 Chrome/Edge 应用窗口",
    )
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
            "[datamask desktop] 后台守护进程已停止。"
            if stopped
            else "[datamask desktop] 后台守护进程未运行。"
        )
        return 0
    try:
        info = ensure_daemon(config_path=args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    url = str(info["url"])
    print(
        f"[datamask desktop] 后台服务：{url}（守护进程 PID {info.get('pid', '?')}）",
        flush=True,
    )
    if args.no_window:
        return 0
    opened = open_desktop_window(url, prefer_default=args.default_browser)
    if not opened:
        print(f"[datamask desktop] 请手动在浏览器打开：{url}", flush=True)
    else:
        print(
            "[datamask desktop] 已打开桌面窗口；关闭终端不影响后台服务（./datamask-desktop --quit 可停止）。",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
