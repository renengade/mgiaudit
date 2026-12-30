"""In-memory datasets and local tools for the OpenCode agent backend.

Raw files never leave this module: tools expose masked schemas/samples, execute
model-written pandas code locally on the masked execution frame, restore results
locally through the vault rules, and return only masked/scaled previews to the
cloud model.
"""

from __future__ import annotations

import io
import os
import re
import secrets
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from mgiaudit.agent import (
    _cap_result,
    load_params,
    load_rules,
    normalize_result,
    share_result,
)
from mgiaudit.executor import CodeRejected, run_code
from mgiaudit.harness import normalise_harness, validate_citations
from mgiaudit.masker import Masker, make_date_delta
from mgiaudit.utils import df_to_markdown

_STORE: dict[str, dict[str, Any]] = {}
_LOCK = threading.RLock()
_SEQ = 0
_TOTAL_BYTES = 0
_DEFAULT_MAX_STORE_BYTES = 512 * 1024 * 1024


def _max_store_bytes() -> int:
    raw = os.environ.get("MGIAUDIT_AGENT_DATASET_MAX_BYTES", "").strip()
    try:
        value = int(raw) if raw else _DEFAULT_MAX_STORE_BYTES
    except ValueError:
        value = _DEFAULT_MAX_STORE_BYTES
    return max(1, value)


def _frame_bytes(frame: Any) -> int:
    try:
        if isinstance(frame, pd.DataFrame):
            return int(frame.memory_usage(deep=True).sum())
        if isinstance(frame, pd.Series):
            return int(frame.memory_usage(deep=True))
    except Exception:  # noqa: BLE001 - best effort accounting
        return 0
    return 0


def _dataset_bytes(dataset: dict[str, Any]) -> int:
    total = 0
    for state in (dataset.get("sheets") or {}).values():
        for key in ("preview", "exec_df", "original"):
            total += _frame_bytes(state.get(key))
        tokens = getattr(state.get("masker"), "tokens", None)
        if isinstance(tokens, dict):
            total += sum(len(str(k)) + len(str(v)) for k, v in tokens.items())
    return max(total, 1)


def _drop_dataset_locked(dataset_id: str) -> None:
    global _TOTAL_BYTES
    dataset = _STORE.pop(dataset_id, None)
    if dataset is not None:
        _TOTAL_BYTES = max(0, _TOTAL_BYTES - int(dataset.get("size_bytes") or 0))


def _cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (str, int, bool)):
        return value
    return str(value)


def frame_preview(frame: pd.DataFrame, limit: int = 20) -> dict[str, Any]:
    columns = [str(col) for col in frame.columns]
    rows: list[list[Any]] = []
    for _, row in frame.head(max(1, int(limit))).iterrows():
        rows.append([_cell(row.get(col)) for col in frame.columns])
    return {"columns": columns, "rows": rows}


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _prepare_sheet(
    *,
    cfg: dict[str, Any],
    sheet_name: str,
    df: pd.DataFrame,
    salt: str,
    token_registry: dict[str, dict[str, Any]],
    date_delta: int,
    rng_salt: str,
) -> dict[str, Any]:
    masker = Masker(
        cfg,
        salt=salt,
        sheet_name=sheet_name,
        token_registry=token_registry,
        date_delta=date_delta,
        rng_salt=rng_salt,
    )
    preview, exec_df, original = masker.build(df)
    safe_sheet = masker.scrub_text(sheet_name[:80]) if sheet_name else sheet_name
    return {
        "sheet": sheet_name,
        "safe_sheet": safe_sheet or sheet_name,
        "masker": masker,
        "preview": preview,
        "exec_df": exec_df,
        "original": original,
        "rows": int(len(df)),
        "cols": int(len(preview.columns)),
        "result": None,
        "shared_preview": None,
        "shared_rows": 0,
        "warnings": [],
        "code": "",
        "result_seq": 0,
    }


def prepare_dataset(
    *,
    session_id: str,
    filename: str,
    xlsx_bytes: bytes,
    cfg: dict[str, Any],
    sheet_spec: Any = None,
    frames: dict[str, pd.DataFrame] | None = None,
) -> dict[str, Any]:
    """Read a workbook and build per-sheet masked frames + vault rules."""
    book = None if frames is not None else pd.ExcelFile(io.BytesIO(xlsx_bytes))
    try:
        names = list(frames) if frames is not None else list(book.sheet_names)
        if sheet_spec not in (None, "", "all", "*"):
            if isinstance(sheet_spec, str):
                requested = [
                    part.strip() for part in sheet_spec.split(",") if part.strip()
                ]
            elif isinstance(sheet_spec, list):
                requested = [
                    str(item).strip() for item in sheet_spec if str(item).strip()
                ]
            else:
                requested = []
            selected = [name for name in requested if name in names]
            if selected:
                names = selected
        masking_cfg = cfg.get("masking", {}) or {}
        share_tokens = bool(masking_cfg.get("cross_sheet_tokens", True))
        session_salt = secrets.token_hex(32)
        date_delta = make_date_delta(cfg, session_salt)
        shared_registry: dict[str, dict[str, Any]] = {}
        sheets: dict[str, dict[str, Any]] = {}
        for name in names:
            df = (
                frames[name]
                if frames is not None
                else pd.read_excel(book, sheet_name=name)
            )
            if not isinstance(df, pd.DataFrame) or df.empty:
                continue
            if share_tokens:
                sheet_salt, registry, rng_salt = (
                    session_salt,
                    shared_registry,
                    f"{session_salt}|rng|sheet:{name}",
                )
            else:
                sheet_salt, registry, rng_salt = (
                    f"{session_salt}|sheet:{name}",
                    {},
                    f"{session_salt}|rng|sheet:{name}",
                )
            sheets[name] = _prepare_sheet(
                cfg=cfg,
                sheet_name=name,
                df=df,
                salt=sheet_salt,
                token_registry=registry,
                date_delta=date_delta,
                rng_salt=rng_salt,
            )
        if not sheets:
            raise ValueError("工作簿中没有可分析的非空工作表。")
    finally:
        if book is not None:
            book.close()

    execution_cfg = cfg.get("execution", {}) or {}
    report_cfg = cfg.get("report", {}) or {}
    params_real, params_desc = load_params(cfg)
    rules_module = str((cfg.get("rules") or {}).get("module", "rules.py"))
    rules_funcs, rules_desc = load_rules(rules_module)
    package_dir = Path(__file__).resolve().parent
    repo_root = package_dir.parents[1]
    hide_paths: list[Path] = [package_dir]
    if (repo_root / "pyproject.toml").exists():
        hide_paths.append(repo_root)
    dataset_id = f"ds_{secrets.token_hex(6)}"
    dataset = {
        "id": dataset_id,
        "session_id": str(session_id or ""),
        "filename": filename,
        "created_at": time.time(),
        "sheets": sheets,
        "safe_sheets": {
            state["safe_sheet"].lower(): real_name
            for real_name, state in sheets.items()
        },
        "cfg": cfg,
        "harness": normalise_harness(cfg.get("harness")),
        "params_real": params_real,
        "params_desc": params_desc,
        "rules_funcs": rules_funcs,
        "rules_desc": rules_desc,
        "rules_module": rules_module,
        "hide_paths": hide_paths,
        "restore_tokens": bool(report_cfg.get("restore_tokens", True)),
        "timeout": float(execution_cfg.get("timeout", 30)),
        "strict": bool(execution_cfg.get("strict_literals", True)),
        "sandbox": str(execution_cfg.get("sandbox", "auto")),
        "max_memory_mb": int(execution_cfg.get("max_memory_mb", 4096)),
        "max_result_rows": int(execution_cfg.get("max_result_rows", 200000)),
        "max_result_cols": int(execution_cfg.get("max_result_cols", 200)),
    }
    global _TOTAL_BYTES
    size = _dataset_bytes(dataset)
    dataset["size_bytes"] = size
    dataset["created_at"] = time.time()
    dataset["last_used"] = dataset["created_at"]
    with _LOCK:
        limit = _max_store_bytes()
        while _STORE and _TOTAL_BYTES + size > limit:
            oldest_id = min(
                _STORE,
                key=lambda did: float(_STORE[did].get("last_used") or 0.0),
            )
            _drop_dataset_locked(oldest_id)
        _STORE[dataset_id] = dataset
        _TOTAL_BYTES += size
    return dataset


def _find(dataset_id: str, session_id: str | None = None) -> dict[str, Any]:
    with _LOCK:
        dataset = _STORE.get(str(dataset_id or "").strip())
        if dataset is not None:
            dataset["last_used"] = time.time()
    if dataset is None:
        raise ValueError(f"找不到数据集 `{dataset_id}`。")
    if session_id and dataset.get("session_id") and session_id != dataset["session_id"]:
        raise ValueError("该数据集不属于当前会话。")
    return dataset


def _resolve_sheet(dataset: dict[str, Any], sheet: str | None) -> dict[str, Any]:
    sheets = dataset["sheets"]
    if sheet:
        wanted = str(sheet).strip()
        if wanted in sheets:
            return sheets[wanted]
        mapped = dataset["safe_sheets"].get(wanted.lower())
        if mapped and mapped in sheets:
            return sheets[mapped]
        raise ValueError(
            f"找不到工作表 `{sheet}`。可用工作表："
            + ", ".join(state["safe_sheet"] for state in sheets.values())
        )
    if len(sheets) == 1:
        return next(iter(sheets.values()))
    raise ValueError(
        "该数据集有多个工作表，请指定 sheet。可用工作表："
        + ", ".join(state["safe_sheet"] for state in sheets.values())
    )


def list_datasets(session_id: str | None = None) -> list[dict[str, Any]]:
    with _LOCK:
        items = [
            dataset
            for dataset in _STORE.values()
            if not session_id or dataset.get("session_id") in {"", session_id}
        ]
    result: list[dict[str, Any]] = []
    for dataset in items:
        result.append(
            {
                "dataset_id": dataset["id"],
                "sheets": [
                    {
                        "sheet": state["safe_sheet"],
                        "rows": state["rows"],
                        "cols": state["cols"],
                    }
                    for state in dataset["sheets"].values()
                ],
            }
        )
    return result


def inspect_dataset(
    dataset_id: str,
    *,
    session_id: str | None = None,
    sheet: str | None = None,
    max_rows: int = 10,
) -> dict[str, Any]:
    dataset = _find(dataset_id, session_id)
    sheets = dataset["sheets"]
    targets = [_resolve_sheet(dataset, sheet)] if sheet else list(sheets.values())[:6]
    max_rows = max(1, min(30, int(max_rows or 10)))
    out_sheets: list[dict[str, Any]] = []
    for state in targets:
        masker: Masker = state["masker"]
        try:
            schema_df = masker.schema_table(state["original"])
            schema = masker.scrub_text(df_to_markdown(schema_df, max_rows=100))
        except Exception:  # noqa: BLE001
            schema = ""
        try:
            sample = masker.scrub_text(
                df_to_markdown(state["preview"].head(max_rows), max_rows=max_rows)
            )
        except Exception:  # noqa: BLE001
            sample = ""
        try:
            stats = masker.scrub_text(masker.stats_text(state["preview"]))
        except Exception:  # noqa: BLE001
            stats = ""
        out_sheets.append(
            {
                "sheet": state["safe_sheet"],
                "rows": state["rows"],
                "cols": state["cols"],
                "schema_markdown": schema[:6000],
                "sample_markdown": sample[:6000],
                "stats": stats[:4000],
                "has_result": state["result"] is not None,
            }
        )
    return {
        "dataset_id": dataset["id"],
        "sheets": out_sheets,
        "note": "以上均为脱敏后的结构、样例与统计；需要计算时调用 mgiaudit_run_code。",
    }


def run_tool_code(
    dataset_id: str,
    code: str,
    *,
    session_id: str | None = None,
    sheet: str | None = None,
) -> dict[str, Any]:
    global _SEQ
    dataset = _find(dataset_id, session_id)
    state = _resolve_sheet(dataset, sheet)
    code = str(code or "").strip()
    if not code:
        raise ValueError("code 不能为空。")
    try:
        raw_result, warnings, _exec_logs = run_code(
            code,
            state["exec_df"],
            dataset["params_real"],
            dataset["rules_funcs"],
            timeout=dataset["timeout"],
            strict_literals=dataset["strict"],
            sandbox=dataset["sandbox"],
            max_memory_mb=dataset["max_memory_mb"],
            hide_paths=dataset["hide_paths"],
            rules_source=dataset["rules_module"],
        )
    except CodeRejected as exc:
        raise ValueError(f"代码未通过校验：{exc}") from exc
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"代码执行失败：{type(exc).__name__}: {exc}") from exc

    result_df = normalize_result(raw_result)
    result_df, cap_warnings = _cap_result(
        result_df, dataset["max_result_rows"], dataset["max_result_cols"]
    )
    masker: Masker = state["masker"]
    restored = (
        masker.unmask_dataframe(result_df)
        if dataset["restore_tokens"]
        else result_df.copy()
    )
    shared_df, share_meta = share_result(result_df, masker)
    preview = frame_preview(shared_df, limit=30)
    with _LOCK:
        _SEQ += 1
        state["result"] = restored
        state["shared_preview"] = frame_preview(shared_df, limit=50)
        state["shared_rows"] = len(shared_df)
        state["warnings"] = [*warnings, *cap_warnings]
        state["code"] = code
        state["result_seq"] = _SEQ
        state["share_meta"] = share_meta
    return {
        "ok": True,
        "dataset_id": dataset["id"],
        "sheet": state["safe_sheet"],
        "columns": preview["columns"],
        "rows": preview["rows"],
        "row_count": len(shared_df),
        "truncated": len(shared_df) > len(preview["rows"]),
        "warnings": [*warnings, *cap_warnings],
        "notes": list(share_meta.get("notes") or []),
        "note": "预览为脱敏/缩放后的结果，最终展示会在本地自动还原。",
    }


def dataset_ids_for_session(session_id: str | None) -> list[str]:
    """Return in-memory dataset ids belonging to one OpenCode session."""
    sid = str(session_id or "").strip()
    if not sid:
        return []
    with _LOCK:
        return [
            dataset_id
            for dataset_id, dataset in _STORE.items()
            if str(dataset.get("session_id") or "") == sid
        ]


def scrub_text(dataset_ids: list[str], text: str) -> str:
    value = str(text or "")
    seen: set[int] = set()
    with _LOCK:
        datasets = [_STORE[did] for did in dataset_ids if did in _STORE]
    for dataset in datasets:
        for state in dataset["sheets"].values():
            masker = state["masker"]
            marker = id(getattr(masker, "tokens", None))
            if marker in seen:
                continue
            seen.add(marker)
            try:
                value = masker.scrub_text(value)
            except Exception:  # noqa: BLE001
                continue
    return value


def restore_text(
    dataset_ids: list[str],
    text: str,
    token_map: dict[str, Any] | None = None,
) -> str:
    value = str(text or "")
    seen: set[int] = set()
    with _LOCK:
        datasets = [_STORE[did] for did in dataset_ids if did in _STORE]
    for dataset in datasets:
        for state in dataset["sheets"].values():
            masker = state["masker"]
            marker = id(getattr(masker, "tokens", None))
            if marker in seen:
                continue
            seen.add(marker)
            try:
                value = masker.unmask_text(value)
            except Exception:  # noqa: BLE001
                continue
    if token_map:
        value = unmask_text_with_tokens(value, token_map)
    return value


def unmask_text_with_tokens(text: str, token_map: dict[str, Any]) -> str:
    """Restore session tokens using a persisted token map."""
    if not text or not token_map:
        return str(text or "")
    from mgiaudit.masker import TOKEN_RE

    def repl(match: re.Match[str]) -> str:
        info = token_map.get(match.group(0))
        if isinstance(info, dict):
            original = info.get("original")
            return str(original) if original is not None else match.group(0)
        return str(info) if info is not None else match.group(0)

    return TOKEN_RE.sub(repl, str(text))


def collect_session_tokens(dataset_ids: list[str]) -> dict[str, Any]:
    """Collect token -> original mappings for one session's in-memory datasets."""
    tokens: dict[str, Any] = {}
    with _LOCK:
        datasets = [_STORE[did] for did in dataset_ids if did in _STORE]
    for dataset in datasets:
        for state in dataset["sheets"].values():
            masker = state["masker"]
            for token, info in getattr(masker, "tokens", {}).items():
                tokens.setdefault(
                    token,
                    {
                        "type": info.get("type", ""),
                        "original": info.get("original", ""),
                    },
                )
    return tokens


def save_session_tokens(path: str | Path, tokens: dict[str, Any], key: bytes) -> None:
    """Persist a session token map encrypted with the workspace master key."""
    if not tokens:
        return
    from mgiaudit.masker import save_vault

    save_vault({"version": 1, "tokens": tokens}, path, key)


def load_session_tokens(path: str | Path, key: bytes) -> dict[str, Any]:
    from mgiaudit.masker import load_vault

    target = Path(path)
    if not target.is_file():
        return {}
    try:
        vault = load_vault(target, key)
    except Exception:  # noqa: BLE001 - missing/corrupt vault degrades gracefully
        return {}
    tokens = vault.get("tokens") if isinstance(vault, dict) else None
    return tokens if isinstance(tokens, dict) else {}


def delete_session_tokens(path: str | Path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


def build_analysis_payload(
    dataset_ids: list[str],
    *,
    answer: str,
    model_name: str,
    provider: str,
    extra_errors: list[str] | None = None,
) -> dict[str, Any]:
    latest: dict[str, Any] | None = None
    latest_sheet_state: dict[str, Any] | None = None
    sheets_payload: dict[str, dict[str, Any]] = {}
    errors: list[str] = list(extra_errors or [])
    with _LOCK:
        datasets = [_STORE[did] for did in dataset_ids if did in _STORE]
    for dataset in datasets:
        harness = dataset.get("harness") or normalise_harness(None)
        for sheet_name, state in dataset["sheets"].items():
            warnings = list(state.get("warnings") or [])
            if state.get("result") is not None:
                columns = [str(c) for c in state["result"].columns]
                citation_warnings = validate_citations(
                    answer,
                    harness,
                    sheet_name=sheet_name,
                    columns=columns,
                )
                if citation_warnings:
                    warnings = [*warnings, *citation_warnings]
                if latest is None or state.get("result_seq", 0) >= latest.get("seq", 0):
                    preview = frame_preview(state["result"], limit=20)
                    latest = {
                        "seq": state.get("result_seq", 0),
                        "preview": preview,
                    }
                    latest_sheet_state = {
                        "sheet": sheet_name,
                        "state": state,
                    }
            sheets_payload[sheet_name] = {
                "warnings": warnings,
                "llm_mode": "opencode-agent",
            }
            errors.extend(
                f"{state['safe_sheet']}: {warning}"
                for warning in warnings
                if warning not in errors
            )
    result_preview = latest["preview"] if latest else None
    narratives = {"agent": answer}
    if latest_sheet_state is not None:
        narratives = {latest_sheet_state["sheet"]: answer}
    return {
        "mode": "opencode-agent",
        "provider": provider or "opencode",
        "model": model_name,
        "narratives": narratives,
        "sheets": sheets_payload,
        "result_preview": result_preview,
        "errors": errors,
    }


def clear_session(session_id: str | None = None) -> None:
    if not session_id:
        return
    with _LOCK:
        for did in [
            did
            for did, dataset in _STORE.items()
            if dataset.get("session_id") == session_id
        ]:
            _drop_dataset_locked(did)
