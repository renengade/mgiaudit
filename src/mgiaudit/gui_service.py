"""UI-independent helpers for the mgiaudit Streamlit workbench.

The GUI intentionally keeps all masking rules in :mod:`masker` and
:mod:`mask_flow`.  This module only adds the pieces a GUI needs:

* loading the project config without depending on the current directory;
* validation and friendly Chinese labels for policy states;
* importing/exporting policy YAML;
* staging one masking run so the preview and the downloadable workbook come
  from the *same* execution (same salt / tokens).

Nothing here imports Streamlit, so the whole module can be unit tested without
starting a server.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from openpyxl import load_workbook

from mgiaudit import doc_mask, doc_ocr
from mgiaudit.agent import append_audit_log, list_sheets
from mgiaudit.gui_restore import (
    RestoreError,
    _is_integer_dtype,
    _restore_date,
    _restore_number,
    restore_workbook,
)
from mgiaudit.mask_flow import (
    KIND_ALIASES,
    VALID_KINDS,
    convert_xls_to_xlsx,
    inspect_headers,
    mask_workbook,
    policy_overlay,
)
from mgiaudit.masker import (
    TOKEN_RE,
    load_or_create_key,
    load_vault,
    residual_token_count,
    save_vault,
)
from mgiaudit.vault_tool import token_map

from mgiaudit.paths import REPO_ROOT

PROJECT_ROOT = REPO_ROOT
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
PREVIEW_SAMPLE_LIMIT = 50
SAMPLE_TEXT_LIMIT = 60
MAX_OUTPUT_STEM_CHARS = 160
DEFAULT_KEEP_RUNS = 30
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

RESTORABLE_KINDS = {"token", "text_redact", "affine", "scale", "date_shift"}

# Order used by select boxes: masked strategies first, "keep" last.
GUI_KIND_ORDER = (
    "token",
    "text_redact",
    "affine",
    "scale",
    "date_shift",
    "keep",
)

GUI_KIND_LABELS: dict[str, str] = {
    "token": "一致性 Token",
    "text_redact": "文本内嵌替换",
    "affine": "数值仿射 a·x+b",
    "scale": "比例缩放 a·x",
    "date_shift": "日期平移",
    "keep": "不脱敏（保留原值）",
}

GUI_SHORT_KIND_LABELS: dict[str, str] = {
    "token": "Token",
    "text_redact": "文本替换",
    "affine": "数值仿射",
    "scale": "比例缩放",
    "date_shift": "日期平移",
    "keep": "保留原值",
}

GUI_KIND_HELP: dict[str, str] = {
    "token": "同值映射为同一 Token，保留分组与计数",
    "text_redact": "只替换文本中的手机号、邮箱、证件号等",
    "affine": "a·x+b，保留顺序、和与差值关系",
    "scale": "a·x，保留比率、占比与乘积关系",
    "date_shift": "整体平移日期，保留先后与间隔",
    "keep": "原样写入输出，请确认不含敏感信息",
}

DEFAULT_DTYPE_POLICIES: dict[str, str] = {
    "datetime": "date_shift",
    "numeric": "keep",
    "text": "token",
}

DTYPE_ALLOWED_KINDS: dict[str, tuple[str, ...]] = {
    "datetime": ("date_shift", "token", "keep"),
    "numeric": ("keep", "affine", "scale", "token"),
    "text": ("token", "text_redact", "keep"),
}


def policy_store_path(cfg: dict[str, Any] | None = None) -> Path:
    """Where the GUI's default policy configuration is persisted."""
    override = os.environ.get("MGIAUDIT_GUI_POLICY_FILE")
    if override:
        return Path(override).expanduser()
    if cfg:
        raw = (cfg.get("gui") or {}).get("policy_file")
        if raw:
            path = Path(str(raw)).expanduser()
            return path if path.is_absolute() else PROJECT_ROOT / path
    return PROJECT_ROOT / "output" / "gui_policy.yaml"


def default_gui_policy() -> dict[str, Any]:
    return {
        "version": 1,
        "dtype_defaults": dict(DEFAULT_DTYPE_POLICIES),
        "columns": {},
        "sheets": {},
    }


def _validate_policy_kind(kind: Any, where: str) -> str:
    value = str(kind or "").strip()
    if value not in VALID_KINDS:
        raise GuiError(f"{where}使用了不支持的策略：{value or '空'}。")
    return value


def _normalise_policy_columns(raw: Any, where: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GuiError(f"{where}必须是“列名: 策略”的映射。")
    result: dict[str, str] = {}
    for name, spec in raw.items():
        col = str(name).strip()
        if not col:
            raise GuiError(f"{where}存在空列名。")
        if isinstance(spec, dict):
            spec = spec.get("kind")
        result[col] = _validate_policy_kind(spec, f"{where}的列「{col}」")
    return result


def load_gui_policy(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load the GUI default-policy file, falling back to dtype defaults."""
    path = policy_store_path(cfg)
    policy = default_gui_policy()
    if not path.exists():
        return policy
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        raise GuiError(f"策略配置文件读取失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise GuiError("策略配置文件顶层必须是 YAML 映射。")

    defaults = raw.get("dtype_defaults")
    if defaults is not None:
        if not isinstance(defaults, dict):
            raise GuiError("策略配置中的 dtype_defaults 必须是映射。")
        for family, allowed in DTYPE_ALLOWED_KINDS.items():
            if family not in defaults:
                continue
            kind = _validate_policy_kind(defaults[family], f"数据类型「{family}」")
            if kind not in allowed:
                raise GuiError(
                    f"数据类型「{family}」不支持策略：{kind}（可选：{', '.join(allowed)}）。"
                )
            policy["dtype_defaults"][family] = kind

    policy["columns"] = _normalise_policy_columns(
        raw.get("columns"), "策略配置 columns "
    )
    sheets = raw.get("sheets")
    if sheets is not None:
        if not isinstance(sheets, dict):
            raise GuiError("策略配置中的 sheets 必须是映射。")
        for sheet_name, columns in sheets.items():
            sheet = str(sheet_name).strip()
            if not sheet:
                raise GuiError("策略配置 sheets 中存在空工作表名。")
            policy["sheets"][sheet] = _normalise_policy_columns(
                columns, f"策略配置 sheets.{sheet} "
            )
    return policy


def save_gui_policy(
    policy: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    path: str | Path | None = None,
) -> Path:
    """Validate and atomically persist the GUI default-policy file."""
    defaults_raw = policy.get("dtype_defaults") or {}
    if not isinstance(defaults_raw, dict):
        raise GuiError("dtype_defaults 必须是映射。")
    defaults = dict(DEFAULT_DTYPE_POLICIES)
    for family, allowed in DTYPE_ALLOWED_KINDS.items():
        if family not in defaults_raw:
            continue
        kind = _validate_policy_kind(defaults_raw[family], f"数据类型「{family}」")
        if kind not in allowed:
            raise GuiError(
                f"数据类型「{family}」不支持策略：{kind}（可选：{', '.join(allowed)}）。"
            )
        defaults[family] = kind

    columns = _normalise_policy_columns(policy.get("columns"), "columns ")
    sheets_raw = policy.get("sheets") or {}
    if not isinstance(sheets_raw, dict):
        raise GuiError("sheets 必须是映射。")
    sheets: dict[str, dict[str, str]] = {}
    for sheet_name, cols in sheets_raw.items():
        sheet = str(sheet_name).strip()
        if not sheet:
            raise GuiError("sheets 中存在空工作表名。")
        normalised = _normalise_policy_columns(cols, f"sheets.{sheet} ")
        if normalised:
            sheets[sheet] = normalised

    target = Path(path).expanduser() if path is not None else policy_store_path(cfg)
    data = {
        "version": 1,
        "dtype_defaults": defaults,
        "columns": columns,
        "sheets": sheets,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(target)
    except OSError as exc:
        raise GuiError(f"策略配置保存失败：{exc}") from exc
    return target


def export_gui_policy_yaml(policy: dict[str, Any]) -> bytes:
    """Serialise the current GUI default-policy configuration."""
    data = {
        "version": 1,
        "dtype_defaults": dict(policy.get("dtype_defaults") or DEFAULT_DTYPE_POLICIES),
        "columns": dict(policy.get("columns") or {}),
        "sheets": {
            str(sheet): dict(cols)
            for sheet, cols in (policy.get("sheets") or {}).items()
            if isinstance(cols, dict)
        },
    }
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8")


def import_gui_policy_yaml(
    content: bytes | str, cfg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Validate and persist an uploaded GUI policy YAML."""
    try:
        text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
        raw = yaml.safe_load(text) or {}
    except UnicodeDecodeError as exc:
        raise GuiError("策略配置文件不是 UTF-8 编码的 YAML。") from exc
    except yaml.YAMLError as exc:
        raise GuiError(f"策略配置文件不是有效的 YAML：{exc}") from exc
    if not isinstance(raw, dict):
        raise GuiError("策略配置文件顶层必须是 YAML 映射。")
    save_gui_policy(raw, cfg)
    return load_gui_policy(cfg)


def gui_default_policy(
    col_info: dict[str, Any],
    policy: dict[str, Any] | None = None,
    sheet: str | None = None,
) -> str:
    """系统建议按数据类型生成，并支持策略模块中的列名/工作表覆盖。"""
    data = policy if isinstance(policy, dict) else default_gui_policy()
    family = _dtype_family(col_info.get("dtype", ""))
    base_family = "text" if family not in DEFAULT_DTYPE_POLICIES else family
    name = str(col_info.get("name") or "")
    if name:
        sheet_columns = (data.get("sheets") or {}).get(str(sheet or ""))
        if isinstance(sheet_columns, dict) and name in sheet_columns:
            return str(sheet_columns[name])
        columns = data.get("columns") or {}
        if isinstance(columns, dict) and name in columns:
            return str(columns[name])
    defaults = data.get("dtype_defaults") or DEFAULT_DTYPE_POLICIES
    return str(defaults.get(base_family) or DEFAULT_DTYPE_POLICIES[base_family])


def audit_log_path(cfg: dict[str, Any] | None = None) -> Path:
    override = os.environ.get("MGIAUDIT_GUI_AUDIT_LOG")
    if override:
        return Path(override).expanduser()
    if cfg:
        audit_cfg = cfg.get("audit") or {}
        raw = audit_cfg.get("log_file")
        if raw:
            path = Path(str(raw)).expanduser()
            return path if path.is_absolute() else PROJECT_ROOT / path
    return PROJECT_ROOT / "output" / "audit.jsonl"


def record_gui_audit(cfg: dict[str, Any] | None, action: str, **fields: Any) -> None:
    """Append one metadata-only GUI event to the local audit JSONL."""
    if cfg is not None and not bool((cfg.get("audit") or {}).get("enabled", True)):
        return
    event: dict[str, Any] = {
        "event": action,
        "source": "gui",
        "timestamp": datetime.now().isoformat(timespec="seconds"),  # noqa: DTZ005
        "user": os.environ.get("USER") or os.environ.get("USERNAME", ""),
    }
    event.update(fields)
    try:
        append_audit_log(audit_log_path(cfg), event)
    except OSError:
        pass


def load_audit_events(
    cfg: dict[str, Any] | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    """Read the newest audit JSONL events (corrupt lines are skipped)."""
    path = audit_log_path(cfg)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    events: list[dict[str, Any]] = []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
        if len(events) >= max(1, int(limit)):
            break
    return events


def read_audit_log(cfg: dict[str, Any] | None = None) -> bytes:
    try:
        return audit_log_path(cfg).read_bytes()
    except OSError:
        return b""


GUI_KIND_CHOICES = tuple(GUI_KIND_LABELS[k] for k in GUI_KIND_ORDER)


class GuiError(Exception):
    """An error with a message that is safe and useful to show in the UI."""


class PolicyValidationError(GuiError):
    """One or more columns have an unusable policy."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass
class PolicyImportResult:
    states: dict[str, dict[str, dict]]
    applied: int
    skipped: list[str] = field(default_factory=list)


@dataclass
class MaskArtifact:
    """A single masking run: output bytes plus preview data from the same run."""

    source_filename: str
    output_name: str
    content: bytes
    preview_samples: dict[str, pd.DataFrame]
    originals_samples: dict[str, pd.DataFrame]
    column_stats: dict[str, list[dict[str, Any]]]
    summary: dict[str, int]
    kept_columns: list[tuple[str, str]]
    sheet_rows: dict[str, int]
    preview_row_counts: dict[str, int]
    policy_rows: list[dict[str, Any]]
    run_id: str | None = None
    restore_available: bool = False


@dataclass
class RunRecord:
    """A saved masking run listed on the restore page."""

    run_id: str
    created_at: str
    source_filename: str
    masked_filename: str
    sheets: list[str]
    rows: int
    columns: int
    restorable_count: int


@dataclass
class RestoredArtifact:
    """Bytes and summary of a restored workbook (not written to disk by the app)."""

    run_id: str
    source_filename: str
    masked_filename: str
    suggested_output_name: str
    content: bytes
    restored_columns: list[dict[str, Any]]
    unresolved_tokens: int
    failed_cells: list[dict[str, str]]
    total_restored_cells: int
    restored_numbers: int
    restored_dates: int
    replaced_tokens: int


@dataclass
class ProcessedRestoreResult:
    """Result of token-map restoring an arbitrary processed workbook."""

    result_id: str
    run_id: str
    run_created_at: str
    run_source_filename: str
    input_filename: str
    suggested_output_name: str
    content: bytes
    replaced_tokens: int
    unresolved_tokens: int
    changed_cells: int
    sheets: list[str]
    restored_numbers: int = 0
    restored_dates: int = 0
    restored_columns: list[dict[str, Any]] = field(default_factory=list)
    ambiguous_columns: list[str] = field(default_factory=list)


@dataclass
class DocumentField:
    """One user-specified masking field for Word/PDF documents."""

    value: str
    kind: str = "token"  # "token" (reversible) or "mask" (irreversible)


@dataclass
class DocumentArtifact:
    """A Word/PDF masking run: output bytes plus per-field statistics."""

    source_filename: str
    output_name: str
    file_type: str
    content: bytes
    field_stats: list[dict[str, Any]]
    total_replacements: int
    token_count: int
    run_id: str | None = None
    restore_available: bool = False
    seals_removed: int = 0


# ---------------------------------------------------------------------------
# Labels and policies
# ---------------------------------------------------------------------------


def kind_label(kind: str) -> str:
    return GUI_KIND_LABELS.get(kind, kind)


def kind_short_label(kind: str) -> str:
    return GUI_SHORT_KIND_LABELS.get(kind, kind)


def policy_label(kind: str) -> str:
    """Short human-readable policy label (Token types are not distinguished)."""
    if kind == "token":
        return "一致性 Token"
    return kind_short_label(kind)


def sample_text(value: Any, limit: int = SAMPLE_TEXT_LIMIT) -> str:
    """Format one real cell value for on-screen display (local page only)."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):
        text = value.isoformat(sep=" ", timespec="seconds")
        if text.endswith(" 00:00:00"):
            text = text[: -len(" 00:00:00")]
    elif isinstance(value, date):
        text = value.isoformat()
    else:
        text = str(value)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def column_sample(col_info: dict[str, Any]) -> tuple[str, int]:
    """Return ``(display text, 1-based data row)`` for a column's real sample.

    ``("", 0)`` means the column has no value to show (empty column, or the
    workbook was inspected without samples).
    """
    if "sample" not in col_info:
        return "", 0
    try:
        row = int(col_info.get("sample_row") or 0)
    except (TypeError, ValueError):
        row = 0
    return sample_text(col_info.get("sample")), row


def _clean_basename(raw: str) -> str:
    text = str(raw or "").replace("\\", "/").strip()
    base = text.rsplit("/", 1)[-1]
    return "".join(ch for ch in base if ord(ch) >= 32 and ord(ch) != 127).strip()


UPLOAD_SUFFIXES = (".xlsx", ".xls", ".docx", ".pdf")


def source_kind(filename: str) -> str:
    """Classify an upload by suffix: ``excel`` / ``word`` / ``pdf`` / ``other``."""
    suffix = Path(str(filename)).suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        return "excel"
    if suffix == ".docx":
        return "word"
    if suffix == ".pdf":
        return "pdf"
    return "other"


def validate_source_filename(filename: str) -> str:
    base = _clean_basename(filename)
    if not base:
        raise GuiError("请选择一个文件。")
    low = base.lower()
    if low.endswith(".doc"):
        raise GuiError("暂不支持 .doc 旧格式：请先用 Word 打开并另存为 .docx。")
    if low.endswith(".xlsm"):
        raise GuiError(".xlsm 可能包含宏且兼容性差：请先另存为 .xlsx。")
    if not low.endswith(UPLOAD_SUFFIXES):
        raise GuiError(
            "仅支持 .xlsx / .xls / .docx / .pdf 文件；其他格式请先转换后再上传。"
        )
    if not Path(base).stem.strip():
        raise GuiError("文件名不能为空。")
    return base


def expected_output_suffix(source_filename: str) -> str:
    """The output suffix for a source: ``.xls`` input is processed as ``.xlsx``."""
    suffix = Path(str(source_filename)).suffix.lower()
    return ".xlsx" if suffix == ".xls" else suffix


def default_output_name(source_filename: str) -> str:
    base = validate_source_filename(source_filename)
    stem = Path(base).stem.strip() or "data"
    return f"{stem}_masked{expected_output_suffix(base)}"


def validate_output_name(output_name: str, source_filename: str) -> str:
    text = str(output_name or "").strip()
    if not text:
        raise GuiError("请填写输出文件名。")
    if "/" in text or "\\" in text or "\x00" in text:
        raise GuiError("输出文件名不能包含路径分隔符。")
    base = _clean_basename(text)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise GuiError("输出文件名包含不可见控制字符。")
    expected = expected_output_suffix(source_filename)
    if not base.lower().endswith(expected) or base.lower() == expected:
        raise GuiError(f"输出文件名必须以 {expected} 结尾，且不能为空。")
    stem = Path(base).stem.strip()
    if not stem:
        raise GuiError("输出文件名不能为空。")
    if stem.lower() in {"con", "prn", "aux", "nul"} or stem.lower().startswith(
        ("con.", "prn.", "aux.", "nul.")
    ):
        raise GuiError("输出文件名是系统保留名称，请换一个名称。")
    if len(stem) > MAX_OUTPUT_STEM_CHARS:
        raise GuiError(f"输出文件名过长，请控制在 {MAX_OUTPUT_STEM_CHARS} 个字符以内。")
    source_base = validate_source_filename(source_filename)
    if base.casefold() == source_base.casefold():
        raise GuiError("输出文件名不能与原文件名相同，以免覆盖原文件。")
    return base


def default_policy_name(output_name: str) -> str:
    stem = Path(output_name).stem.strip() or "data_masked"
    return f"{stem}_policy.yaml"


def default_restore_name(source_filename: str) -> str:
    base = validate_source_filename(source_filename)
    stem = Path(base).stem.strip() or "data"
    for suffix in ("_脱敏后", "_masked"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)] or "data"
            break
    return f"{stem}_restored{expected_output_suffix(base)}"


def runs_dir() -> Path:
    """Directory holding saved GUI runs (masked copy + encrypted vault + meta)."""
    override = os.environ.get("MGIAUDIT_GUI_RUNS_DIR")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / "output" / "gui_runs"


def master_key_path() -> Path:
    override = os.environ.get("MGIAUDIT_GUI_KEY_PATH")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / ".keys" / "master.key"


def _keep_runs_count() -> int:
    raw = os.environ.get("MGIAUDIT_GUI_KEEP_RUNS", "")
    try:
        value = int(raw) if raw else DEFAULT_KEEP_RUNS
    except ValueError:
        value = DEFAULT_KEEP_RUNS
    return max(1, value)


def _new_run_id() -> str:
    base_dir = runs_dir()
    for _ in range(20):
        candidate = f"{datetime.now():%Y%m%d_%H%M%S_%f}_{secrets.token_hex(2)}"  # noqa: DTZ005
        if not (base_dir / candidate).exists():
            return candidate
    raise GuiError("无法生成新的脱敏记录编号。")


def initial_states(sheet_infos: list[dict[str, Any]]) -> dict[str, dict[str, dict]]:
    """Per-column policy state seeded with the auto-suggested policy."""
    states: dict[str, dict[str, dict]] = {}
    for info in sheet_infos:
        per_column: dict[str, dict] = {}
        for col in info["columns"]:
            per_column[col["name"]] = {
                "kind": col["kind"],
                "type": col["type"],
                "note": col.get("note", ""),
            }
        states[info["sheet"]] = per_column
    return states


def _dtype_family(dtype: str) -> str:
    low = str(dtype).lower()
    if "datetime" in low or low.startswith("period"):
        return "datetime"
    if any(k in low for k in ("int", "float", "uint", "decimal")) or low.startswith(
        "bool"
    ):
        return "numeric"
    return "other"


def column_policy_problem(
    col_info: dict[str, Any], policy: dict[str, Any]
) -> str | None:
    """Return a friendly problem for one column, or ``None`` when usable."""
    kind = str(policy.get("kind", "")).strip()
    if kind not in VALID_KINDS:
        return f"不支持的脱敏策略：{kind or '空'}"
    family = _dtype_family(col_info.get("dtype", ""))
    if kind in {"affine", "scale"}:
        if family == "datetime":
            return f"{kind_label(kind)} 不适用于日期列"
        if family != "numeric":
            return f"{kind_label(kind)} 仅适用于数值列，当前列不是数值类型"
    if kind == "date_shift" and family == "numeric":
        return "日期平移不适用于数值列"
    return None


def is_policy_modified(col_info: dict[str, Any], policy: dict[str, Any]) -> bool:
    """Whether the current choice differs from the auto suggestion."""
    return policy.get("kind") != col_info.get("kind")


def validate_states(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> None:
    """Validate the selected sheets' policies and raise one combined error."""
    if not selected_infos:
        raise PolicyValidationError(["请至少选择一个工作表。"])
    problems: list[str] = []
    for info in selected_infos:
        sheet = info["sheet"]
        per_column = states.get(sheet)
        if not isinstance(per_column, dict):
            problems.append(f"工作表「{sheet}」缺少策略配置。")
            continue
        for col in info["columns"]:
            name = col["name"]
            policy = per_column.get(name)
            if not isinstance(policy, dict):
                problems.append(f"[{sheet}] {name}：缺少策略配置。")
                continue
            problem = column_policy_problem(col, policy)
            if problem:
                problems.append(f"[{sheet}] {name}：{problem}。")
    if problems:
        raise PolicyValidationError(problems)


def count_policies(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> dict[str, int]:
    counts: Counter[str] = Counter({kind: 0 for kind in GUI_KIND_ORDER})
    for info in selected_infos:
        per_column = states.get(info["sheet"], {})
        for col in info["columns"]:
            kind = (per_column.get(col["name"]) or {}).get("kind")
            if kind in counts:
                counts[kind] += 1
    return {kind: int(counts[kind]) for kind in GUI_KIND_ORDER}


def kept_columns(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> list[tuple[str, str]]:
    kept: list[tuple[str, str]] = []
    for info in selected_infos:
        sheet = info["sheet"]
        per_column = states.get(sheet, {})
        for col in info["columns"]:
            kind = (per_column.get(col["name"]) or {}).get("kind")
            if kind == "keep":
                kept.append((sheet, col["name"]))
    return kept


# ---------------------------------------------------------------------------
# Config, staging and inspection
# ---------------------------------------------------------------------------


def load_app_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = (
        Path(path).expanduser().resolve() if path is not None else DEFAULT_CONFIG_PATH
    )
    if not cfg_path.exists():
        raise GuiError(f"配置文件不存在：{cfg_path}")
    try:
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        raise GuiError(f"配置文件读取失败：{exc}") from exc
    if not isinstance(cfg, dict):
        raise GuiError("配置文件顶层必须是 YAML 映射。")
    sandbox_override = os.environ.get("MGIAUDIT_SANDBOX_MODE", "").strip().lower()
    if sandbox_override:
        execution = cfg.setdefault("execution", {})
        if not isinstance(execution, dict):
            raise GuiError("配置文件 execution 配置必须是 YAML 映射。")
        execution["sandbox"] = sandbox_override
    rules_cfg = cfg.get("rules") or {}
    module = rules_cfg.get("module")
    if module and not Path(module).is_absolute():
        rules_cfg["module"] = str(cfg_path.parent / module)
        cfg["rules"] = rules_cfg
    audit_cfg = cfg.get("audit") or {}
    log_file = audit_cfg.get("log_file") if isinstance(audit_cfg, dict) else None
    if log_file and not Path(str(log_file)).is_absolute():
        audit_cfg["log_file"] = str(cfg_path.parent / str(log_file))
    return cfg


@contextmanager
def _staged_source(data: bytes) -> Iterator[Path]:
    """Write upload bytes to a private temp file and always clean it up."""
    if not data:
        raise GuiError("文件内容为空。")
    with tempfile.TemporaryDirectory(prefix="mgiaudit-gui-") as tmp:
        src = Path(tmp) / "source.xlsx"
        src.write_bytes(data)
        try:
            os.chmod(src, 0o600)
        except OSError:
            pass
        yield src


def inspect_workbook(
    data: bytes,
    filename: str,
    cfg: dict[str, Any],
    sheets: Any = None,
    include_samples: bool = True,
    *,
    frames: dict[str, pd.DataFrame] | None = None,
) -> list[dict[str, Any]]:
    """Read workbook headers and suggested policies.

    With ``include_samples`` (default) every column also carries one real cell
    value so the user can judge the suggested policy.  Samples stay inside the
    local page: they are never written to the masked workbook or the policy
    YAML.
    """
    validate_source_filename(filename)
    try:
        if frames is not None:
            infos = inspect_headers(
                Path(filename),
                cfg,
                sheets if sheets is not None else "all",
                include_samples=include_samples,
                frames=frames,
            )
        else:
            with _staged_source(data) as src:
                infos = inspect_headers(
                    src,
                    cfg,
                    sheets if sheets is not None else "all",
                    include_samples=include_samples,
                )
    except GuiError:
        raise
    except Exception as exc:
        raise GuiError(
            "无法读取该工作簿。请确认它是有效的 .xlsx 文件（未加密、未损坏）。"
        ) from exc
    if not infos:
        raise GuiError("该工作簿中没有可用的工作表。")
    # GUI 系统建议：默认按数据类型（日期→日期平移，文本→一致性 Token，数值→保留原值），
    # 并允许“策略”模块保存的列名/工作表规则覆盖默认建议。
    policy = load_gui_policy(cfg)
    for info in infos:
        for col in info.get("columns", []):
            col["kind"] = gui_default_policy(col, policy, info["sheet"])
    return infos


def convert_xls_bytes(data: bytes, source_filename: str) -> tuple[bytes, str]:
    """Convert an uploaded ``.xls`` to ``.xlsx`` bytes; return ``(data, name)``."""
    try:
        return convert_xls_to_xlsx(data), Path(source_filename).stem + ".xlsx"
    except Exception as exc:
        raise GuiError(f"无法读取 .xls 工作簿：{exc}") from exc


def inspect_document(
    data: bytes, filename: str, cfg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Parse a Word/PDF upload into preview segments, full text and candidates."""
    base = validate_source_filename(filename)
    kind = source_kind(base)
    try:
        info = doc_mask.inspect_document(
            data,
            kind,
            include_page_texts=(kind == "pdf"),
            include_seals=(kind == "pdf"),
        )
    except RuntimeError as exc:
        raise GuiError(str(exc)) from exc
    except Exception as exc:
        raise GuiError(f"无法读取该文档：{exc}") from exc
    if kind == "pdf":
        page_texts = info.pop("_page_texts", None)
        missing_pages = (
            [
                page
                for page, text in page_texts
                if not str(text).strip() or doc_ocr.page_text_is_garbled(str(text))
            ]
            if page_texts is not None
            else doc_ocr.pdf_pages_requiring_ocr(data)
        )
        # 混合/扫描版 PDF：文本页直接解析，没有文本层或文本层乱码（字体编码损坏）
        # 的页面都渲染并 OCR。
        if missing_pages:
            if doc_ocr.ocr_available():
                preview_limit = 4
                use_preview = len(missing_pages) > preview_limit
                try:
                    from mgiaudit.desktop import jobs as desktop_jobs

                    desktop_jobs.set_stage(
                        (
                            "正在识别 PDF 文本层示例页（PP-OCRv6）…"
                            if use_preview
                            else f"正在识别 PDF 页面文字（{len(missing_pages)} 页，PP-OCRv6）…"
                        )
                    )
                except Exception:  # noqa: BLE001
                    desktop_jobs = None
                try:
                    if use_preview:
                        ocr_result = doc_ocr.ocr_pdf_preview(data, limit=preview_limit)
                    else:
                        ocr_result = doc_ocr.ocr_pdf_cached(data)
                    info = doc_ocr.merge_pdf_info(
                        info,
                        ocr_result,
                        page_texts=page_texts,
                    )
                    if use_preview:
                        total_needed = len(doc_ocr.pdf_pages_needing_ocr(data))
                        info["ocr_partial"] = True
                        info["ocr_preview_pages"] = len(ocr_result.get("pages") or [])
                        info["ocr_total_pages"] = total_needed
                    page_errors = info.get("ocr_page_errors") or []
                    if page_errors and not info.get("ocr_applied"):
                        info["ocr_error"] = (
                            "PP-OCRv6 自动 OCR 未识别到文字："
                            + "；".join(str(item) for item in page_errors[:3])
                        )
                except Exception as exc:  # noqa: BLE001 - 已尝试 OCR，错误回显给页面
                    if desktop_jobs is not None and isinstance(
                        exc, desktop_jobs.JobCancelled
                    ):
                        raise
                    info["ocr_error"] = str(exc)
            else:
                info["ocr_error"] = (
                    "未找到 OCR worker（.ocr-venv）。"
                    "请按 README 安装 RapidOCR PP-OCRv6 后重试。"
                )
    return info


# ---------------------------------------------------------------------------
# Policy YAML import / export
# ---------------------------------------------------------------------------


def _normalise_imported_policy(spec: Any) -> str:
    if isinstance(spec, str):
        spec = {"kind": spec}
    if not isinstance(spec, dict):
        raise GuiError("策略条目必须是映射（mapping）或策略名。")
    raw_kind = str(spec.get("kind", "")).strip()
    kind = KIND_ALIASES.get(raw_kind.lower(), raw_kind)
    if kind == "auto" or kind not in VALID_KINDS:
        if kind == "auto":
            raise GuiError(
                "策略文件中的 auto 是自动识别，不是可执行策略；请改为具体策略。"
            )
        raise GuiError(f"策略文件中使用了不支持的策略：{raw_kind or '空'}。")
    return kind


def import_policy_yaml(
    content: bytes | str,
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> PolicyImportResult:
    """Apply matching entries from a policy YAML to a copy of ``states``.

    Unmatched sheet/column entries are reported and left untouched.  A
    malformed or unsupported entry fails the whole import (nothing is applied).
    """
    if isinstance(content, bytes):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise GuiError("策略文件不是 UTF-8 编码的 YAML。") from exc
    else:
        text = content.lstrip("\ufeff")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise GuiError(f"策略文件不是有效的 YAML：{exc}") from exc
    if not isinstance(data, dict):
        raise GuiError("策略文件顶层必须是 YAML 映射（mapping）。")
    masking = data.get("masking")
    if not isinstance(masking, dict):
        raise GuiError("策略文件缺少 masking 配置。")
    sheets_cfg = masking.get("sheets")
    if not isinstance(sheets_cfg, dict):
        raise GuiError("策略文件缺少 masking.sheets 配置。")

    allowed: dict[str, set[str]] = {
        info["sheet"]: {col["name"] for col in info["columns"]}
        for info in selected_infos
    }
    result_states = copy.deepcopy(states)
    applied = 0
    skipped: list[str] = []

    for sheet_name, sheet_cfg in sheets_cfg.items():
        if sheet_cfg is None:
            continue
        if not isinstance(sheet_cfg, dict):
            raise GuiError(f"策略文件中的工作表「{sheet_name}」配置格式不正确。")
        columns = sheet_cfg.get("columns") or {}
        if not isinstance(columns, dict):
            raise GuiError(f"策略文件中的工作表「{sheet_name}」columns 格式不正确。")
        for col_name, spec in columns.items():
            col = str(col_name)
            if sheet_name not in allowed or col not in allowed[sheet_name]:
                skipped.append(f"{sheet_name}.{col}")
                continue
            try:
                kind = _normalise_imported_policy(spec)
            except GuiError as exc:
                raise GuiError(f"策略文件中的 {sheet_name}.{col}：{exc}") from exc
            result_states.setdefault(sheet_name, {})[col] = {
                "kind": kind,
                "type": "generic",
                "note": "",
            }
            applied += 1

    return PolicyImportResult(states=result_states, applied=applied, skipped=skipped)


def export_policy_yaml(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> bytes:
    """Serialise the selected columns' current policies in the CLI-compatible format."""
    validate_states(selected_infos, states)
    selected_states: dict[str, dict[str, dict]] = {}
    for info in selected_infos:
        sheet = info["sheet"]
        names = [col["name"] for col in info["columns"]]
        selected_states[sheet] = {
            name: states[sheet][name] for name in names if name in states.get(sheet, {})
        }
    text = yaml.safe_dump(
        policy_overlay(selected_states), allow_unicode=True, sort_keys=False
    )
    return text.encode("utf-8")


# ---------------------------------------------------------------------------
# One-run masking + preview
# ---------------------------------------------------------------------------


def _build_run_meta(
    run_id: str,
    source_base: str,
    output_base: str,
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    sheet_map: dict[str, str],
    content: bytes,
) -> dict[str, Any]:
    restorable: list[dict[str, str]] = []
    column_dtypes: dict[str, dict[str, str]] = {}
    for info in selected_infos:
        sheet = info["sheet"]
        per_sheet_dtypes: dict[str, str] = {}
        per_column = states.get(sheet, {})
        for col in info["columns"]:
            name = col["name"]
            per_sheet_dtypes[name] = str(col.get("dtype", ""))
            kind = str((per_column.get(name) or {}).get("kind", "keep"))
            if kind in RESTORABLE_KINDS:
                restorable.append({"sheet": sheet, "column": name, "kind": kind})
        column_dtypes[sheet] = per_sheet_dtypes
    return {
        "version": 1,
        "run_id": run_id,
        "created_at": datetime.now().isoformat(timespec="seconds"),  # noqa: DTZ005
        "source_filename": source_base,
        "masked_filename": output_base,
        "sheets": [info["sheet"] for info in selected_infos],
        "sheet_map": sheet_map,
        "rows": sum(int(info["rows"]) for info in selected_infos),
        "columns": sum(len(info["columns"]) for info in selected_infos),
        "restorable": restorable,
        "column_dtypes": column_dtypes,
        "masked_file": "masked.xlsx",
        "vault_file": "vault.enc",
        "masked_size": len(content),
    }


def _write_private(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _prune_runs(keep: int, keep_id: str | None = None) -> None:
    try:
        base = runs_dir()
        directories = [
            item
            for item in base.iterdir()
            if item.is_dir() and RUN_ID_RE.match(item.name)
        ]
    except OSError:
        return
    directories.sort(key=lambda item: item.name, reverse=True)
    for old in directories[keep:]:
        if old.name == keep_id:
            continue
        shutil.rmtree(old, ignore_errors=True)


def generate_masked_workbook(
    data: bytes,
    source_filename: str,
    cfg: dict[str, Any],
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    output_name: str,
    *,
    frames: dict[str, pd.DataFrame] | None = None,
) -> MaskArtifact:
    """Run masking once and return both the workbook bytes and its preview.

    The caller downloads exactly the bytes built here, so the preview and the
    downloaded file always contain the same tokens and shifted dates.  The
    same run also saves a local copy plus an encrypted vault (and its key) so
    the result can be restored from the "还原" page.
    """
    source_base = validate_source_filename(source_filename)
    output_base = validate_output_name(output_name, source_base)
    validate_states(selected_infos, states)

    run_id = _new_run_id()
    run_path = runs_dir() / run_id
    key_path = master_key_path()
    masked_path = run_path / "masked.xlsx"
    vault_path = run_path / "vault.enc"
    meta_path = run_path / "meta.json"

    try:
        try:
            from mgiaudit.desktop import jobs as desktop_jobs

            desktop_jobs.set_stage("正在应用脱敏策略并生成脱敏副本…")
            desktop_jobs.checkpoint()
        except ImportError:  # pragma: no cover
            desktop_jobs = None
        run_path.mkdir(parents=True, exist_ok=False)
        with suppress(OSError):
            os.chmod(run_path, 0o700)

        with _staged_source(data) as src:
            all_sheets = list_sheets(src)
            missing = [
                i["sheet"] for i in selected_infos if i["sheet"] not in all_sheets
            ]
            if missing:
                raise GuiError(f"工作簿中找不到工作表：{', '.join(missing)}。")
            sheet_spec = ",".join(
                str(all_sheets.index(info["sheet"])) for info in selected_infos
            )
            with tempfile.TemporaryDirectory(prefix="mgiaudit-gui-out-") as out_dir:
                out_file = Path(out_dir) / "masked.xlsx"
                result = mask_workbook(
                    src,
                    cfg,
                    states,
                    out_file,
                    sheets=sheet_spec,
                    vault_path=vault_path,
                    key_path=key_path,
                    frames=frames,
                )
                content = out_file.read_bytes()
        if desktop_jobs is not None:
            desktop_jobs.checkpoint()

        previews: dict[str, pd.DataFrame] = result.get("previews", {}) or {}
        originals: dict[str, pd.DataFrame] = result.get("originals", {}) or {}
        preview_samples: dict[str, pd.DataFrame] = {}
        original_samples: dict[str, pd.DataFrame] = {}
        column_stats: dict[str, list[dict[str, Any]]] = {}
        sheet_rows: dict[str, int] = {}
        preview_row_counts: dict[str, int] = {}

        for info in selected_infos:
            sheet = info["sheet"]
            original = originals.get(sheet)
            preview = previews.get(sheet)
            if original is None or preview is None:
                raise GuiError(f"无法读取工作表「{sheet}」的脱敏结果。")
            sheet_rows[sheet] = len(original)
            preview_row_counts[sheet] = len(preview)
            original_samples[sheet] = original.head(PREVIEW_SAMPLE_LIMIT).copy()
            preview_samples[sheet] = preview.head(PREVIEW_SAMPLE_LIMIT).copy()

            per_column = states.get(sheet, {})
            stats: list[dict[str, Any]] = []
            for col in info["columns"]:
                name = col["name"]
                policy = per_column.get(name, {})
                kind = policy.get("kind", "keep")
                original_series = original[name]
                masked_series = preview[name]
                stats.append(
                    {
                        "name": name,
                        "policy": policy_label(kind),
                        "original_non_null": int(original_series.notna().sum()),
                        "original_unique": int(original_series.nunique(dropna=True)),
                        "masked_non_null": int(masked_series.notna().sum()),
                        "masked_unique": int(masked_series.nunique(dropna=True)),
                    }
                )
            column_stats[sheet] = stats

        kept = kept_columns(selected_infos, states)
        sheet_map = result.get("sheet_map") or {
            info["sheet"]: info["sheet"] for info in selected_infos
        }
        meta = _build_run_meta(
            run_id,
            source_base,
            output_base,
            selected_infos,
            states,
            sheet_map,
            content,
        )
        # Auxiliary policy/schema sheets are no longer written into masked
        # workbooks; keep them in run metadata for the run-detail UI.
        meta["policy_rows"] = list(result.get("policies", []) or [])
        _write_private(masked_path, content)
        _write_private(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        _prune_runs(_keep_runs_count(), keep_id=run_id)
    except GuiError:
        shutil.rmtree(run_path, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(run_path, ignore_errors=True)
        if desktop_jobs is not None and isinstance(exc, desktop_jobs.JobCancelled):
            raise
        raise GuiError(f"生成脱敏文件失败：{exc}") from exc

    artifact = MaskArtifact(
        source_filename=source_base,
        output_name=output_base,
        content=content,
        preview_samples=preview_samples,
        originals_samples=original_samples,
        column_stats=column_stats,
        summary=count_policies(selected_infos, states),
        kept_columns=kept,
        sheet_rows=sheet_rows,
        preview_row_counts=preview_row_counts,
        policy_rows=list(result.get("policies", []) or []),
        run_id=run_id,
        restore_available=True,
    )
    record_gui_audit(
        cfg,
        "gui_mask",
        run_id=run_id,
        source_filename=source_base,
        masked_filename=output_base,
        sheets=[info["sheet"] for info in selected_infos],
        rows=sum(sheet_rows.values()),
        columns=sum(len(info["columns"]) for info in selected_infos),
        restorable_columns=len(meta.get("restorable") or []),
        kept_columns=len(kept),
        policy_version=int((cfg.get("policy") or {}).get("version", 1)),
        output_sha256=hashlib.sha256(content).hexdigest(),
    )
    return artifact


def build_example_workbook() -> bytes:
    """Generate the synthetic two-sheet demo workbook in memory."""
    from mgiaudit.sample_data import main as build_demo

    with tempfile.TemporaryDirectory(prefix="mgiaudit-gui-demo-") as tmp:
        path = build_demo(Path(tmp) / "示例数据.xlsx")
        return Path(path).read_bytes()


def generate_masked_document(
    data: bytes,
    source_filename: str,
    cfg: dict[str, Any],
    fields: list[dict[str, Any]],
    output_name: str,
    redact_seals: bool = False,
    seal_boxes: list[dict[str, Any]] | None = None,
) -> DocumentArtifact:
    """Mask user-specified fields and optional PDF seals.

    ``token`` fields get consistent ``⟦T:…``/``[T:…]`` tokens written to the
    local encrypted vault; ``mask`` fields and detected PDF seals are
    irreversibly cleared.  The original upload is never modified.
    """
    source_base = validate_source_filename(source_filename)
    output_base = validate_output_name(output_name, source_base)
    kind = source_kind(source_base)
    if kind not in {"word", "pdf"}:
        raise GuiError("该文件不是 Word/PDF 文档，请使用表格脱敏流程。")
    clean_fields: list[dict[str, str]] = []
    seen: set[str] = set()
    for field in fields or []:
        value = str(field.get("value", "")).strip()
        if not value:
            continue
        field_kind = str(field.get("kind", "token"))
        if field_kind not in doc_mask.FIELD_KINDS:
            raise GuiError(f"不支持的字段处理方式：{field_kind}。")
        if value in seen:
            raise GuiError(f"字段重复：{value}。请删除重复项后再生成。")
        seen.add(value)
        clean_fields.append({"value": value, "kind": field_kind})
    seal_requested = kind == "pdf" and (redact_seals or bool(seal_boxes))
    if not clean_fields and not seal_requested:
        raise GuiError("请至少添加一个要脱敏的字段（PDF 也可开启自动清除印章）。")

    ocr_result: dict[str, Any] | None = None
    ocr_used = False
    desktop_jobs = None
    missing_pages = (
        doc_ocr.pdf_pages_requiring_ocr(data) if kind == "pdf" and clean_fields else []
    )
    if missing_pages:
        if not doc_ocr.ocr_available():
            raise GuiError(
                "该 PDF 包含没有文本层的扫描页或文本层编码异常的页面，需要先用 OCR 识别。"
                + doc_ocr.SETUP_HINT
            )
        try:
            from mgiaudit.desktop import jobs as desktop_jobs

            desktop_jobs.set_stage(
                f"正在识别 PDF 页面文字（{len(missing_pages)} 页，PP-OCRv6）…"
            )
            desktop_jobs.checkpoint()
        except ImportError:  # pragma: no cover
            desktop_jobs = None
        try:
            ocr_result = doc_ocr.ocr_pdf_cached(data)
            ocr_used = bool(ocr_result.get("pages"))
        except Exception as exc:  # noqa: BLE001
            if desktop_jobs is not None and isinstance(exc, desktop_jobs.JobCancelled):
                raise
            raise GuiError(f"PDF 自动 OCR 失败：{exc}") from exc
    if desktop_jobs is not None:
        desktop_jobs.checkpoint()

    run_id = _new_run_id()
    run_path = runs_dir() / run_id
    key_path = master_key_path()
    masked_path = run_path / ("masked.docx" if kind == "word" else "masked.pdf")
    vault_path = run_path / "vault.enc"
    meta_path = run_path / "meta.json"

    try:
        run_path.mkdir(parents=True, exist_ok=False)
        with suppress(OSError):
            os.chmod(run_path, 0o700)
        salt = secrets.token_hex(32)
        try:
            result = doc_mask.mask_document(
                data,
                kind,
                clean_fields,
                salt,
                ocr_result=ocr_result,
                redact_seals=bool(redact_seals),
                seal_boxes=seal_boxes,
            )
        except RuntimeError as exc:
            if desktop_jobs is not None and isinstance(exc, desktop_jobs.JobCancelled):
                raise
            raise GuiError(str(exc)) from exc
        field_total = int(result["total"])
        seals_removed = int(result.get("seals_removed") or 0)
        if field_total <= 0 and seals_removed <= 0:
            raise GuiError(
                "未在文档中匹配到任何已添加字段，也未检测到可清除的印章；"
                "请确认字段内容与原文完全一致（区分大小写）。若为扫描版 PDF，"
                "请核对 OCR 识别出的文字是否准确。"
            )
        seal_residual = int(result.get("seal_residual") or 0)
        if seal_residual > 0:
            raise GuiError(
                f"检测到 {seal_residual} 页印章区域清除后仍有残留，请重试或关闭自动印章检测。"
            )
        residual = [str(v) for v in (result.get("residual") or [])]
        if residual:
            raise GuiError(
                "仍有字段可能未被完全脱敏："
                + "、".join(residual[:8])
                + "。请检查 PDF 中换行/拆分的同一字段，或改用扫描版 OCR 后重试。"
            )
        content = result["content"]
        tokens = result["tokens"]
        vault: dict[str, Any] = {
            "version": 2,
            "created_at": datetime.now().isoformat(timespec="seconds"),  # noqa: DTZ005
            "tool": "mgiaudit",
            "file_type": kind,
            "tokens": tokens,
        }
        save_vault(vault, vault_path, load_or_create_key(key_path))
        meta = {
            "version": 1,
            "run_id": run_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),  # noqa: DTZ005
            "file_type": kind,
            "source_filename": source_base,
            "masked_filename": output_base,
            "sheets": [],
            "sheet_map": {},
            "rows": 0,
            "columns": len(clean_fields),
            "restorable": [],
            "token_count": len(tokens),
            "column_dtypes": {},
            "masked_file": masked_path.name,
            "vault_file": "vault.enc",
            "masked_size": len(content),
            "fields": [dict(item) for item in clean_fields],
            "seals_removed": seals_removed,
            "seal_boxes": list(result.get("seal_boxes") or []),
            "ocr_used": ocr_used,
            "ocr_engine": doc_ocr.OCR_ENGINE_LABEL if ocr_used else None,
        }
        _write_private(masked_path, content)
        _write_private(
            meta_path,
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        _prune_runs(_keep_runs_count(), keep_id=run_id)
    except GuiError:
        shutil.rmtree(run_path, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(run_path, ignore_errors=True)
        if desktop_jobs is not None and isinstance(exc, desktop_jobs.JobCancelled):
            raise
        raise GuiError(f"生成脱敏文档失败：{exc}") from exc

    artifact = DocumentArtifact(
        source_filename=source_base,
        output_name=output_base,
        file_type=kind,
        content=content,
        field_stats=list(result["stats"]),
        total_replacements=int(result["total"]),
        token_count=len(tokens),
        run_id=run_id,
        restore_available=True,
        seals_removed=seals_removed,
    )
    record_gui_audit(
        cfg,
        "gui_mask",
        run_id=run_id,
        file_type=kind,
        source_filename=source_base,
        masked_filename=output_base,
        fields=len(clean_fields),
        replacements=artifact.total_replacements,
        seals_removed=seals_removed,
        token_count=artifact.token_count,
        ocr_used=ocr_used,
        ocr_engine=doc_ocr.OCR_ENGINE_LABEL if ocr_used else None,
        output_sha256=hashlib.sha256(content).hexdigest(),
    )
    return artifact


# ---------------------------------------------------------------------------
# Saved runs: list, delete and restore
# ---------------------------------------------------------------------------


def _run_dir(run_id: str) -> Path:
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
        raise GuiError("无效的脱敏记录编号。")
    base = runs_dir()
    target = base / run_id
    if target.resolve().parent != base.resolve():
        raise GuiError("无效的脱敏记录编号。")
    return target


def _load_run_meta(run_dir: Path) -> dict[str, Any] | None:
    try:
        meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def workspace_root() -> Path | None:
    raw = os.environ.get("MGIAUDIT_GUI_WORKSPACE", "").strip()
    return Path(raw).expanduser() if raw else None


def _resolve_run_masked_path(run_dir: Path, meta: dict[str, Any]) -> Path | None:
    """Locate the masked output for a run.

    New runs keep the only copy of the masked file in the user's workspace
    (``masked_rel`` relative to the workspace root); legacy runs kept a copy
    inside the run directory itself.
    """
    rel = str(meta.get("masked_rel") or "").strip()
    candidates: list[Path] = []
    if rel:
        root = workspace_root()
        if root is not None:
            candidates.append(root / rel)
        abs_raw = str(meta.get("masked_abs") or "").strip()
        if abs_raw:
            candidates.append(Path(abs_raw))
    masked_name = str(meta.get("masked_file") or "masked.xlsx")
    candidates.append(run_dir / masked_name)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def resolve_run_masked_path(run_id: str) -> Path:
    """Public: absolute path of a run's masked output file."""
    run_dir = _run_dir(run_id)
    meta = _load_run_meta(run_dir)
    if not meta:
        raise GuiError("该脱敏记录的元数据损坏。")
    path = _resolve_run_masked_path(run_dir, meta)
    if path is None:
        raise GuiError(
            "该脱敏记录的脱敏副本文件已不在原位置（可能被移动或删除），无法读取。"
        )
    return path


def bind_run_output(
    run_id: str, output_rel: str, workspace_root_dir: str | Path
) -> None:
    """Record the workspace output path for a run and drop the duplicate copy.

    The generated masked/restored file lives only in the user's workspace;
    the run directory under app data keeps just ``vault.enc`` + ``meta.json``.
    """
    run_dir = _run_dir(run_id)
    meta = _load_run_meta(run_dir)
    if not meta:
        return
    meta["masked_rel"] = str(output_rel)
    meta["masked_abs"] = str(
        (Path(workspace_root_dir).expanduser() / str(output_rel)).resolve()
    )
    legacy_name = str(meta.get("masked_file") or "")
    if legacy_name:
        legacy = run_dir / legacy_name
        try:
            if legacy.is_file():
                legacy.unlink()
        except OSError:
            pass
    try:
        _write_private(
            run_dir / "meta.json",
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
    except OSError:
        pass


def list_runs() -> list[RunRecord]:
    """List complete saved runs, newest first."""
    base = runs_dir()
    if not base.is_dir():
        return []
    records: list[RunRecord] = []
    try:
        entries = list(base.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.is_dir() or not RUN_ID_RE.match(entry.name):
            continue
        meta = _load_run_meta(entry)
        if not meta:
            continue
        if (
            _resolve_run_masked_path(entry, meta) is None
            or not (entry / "vault.enc").is_file()
        ):
            continue
        restorable = meta.get("restorable")
        if isinstance(restorable, list) and restorable:
            restorable_count = len(restorable)
        else:
            restorable_count = int(meta.get("token_count") or 0)
        try:
            records.append(
                RunRecord(
                    run_id=entry.name,
                    created_at=str(meta.get("created_at") or ""),
                    source_filename=str(meta.get("source_filename") or "脱敏数据.xlsx"),
                    masked_filename=str(
                        meta.get("masked_filename") or "data_masked.xlsx"
                    ),
                    sheets=[str(s) for s in (meta.get("sheets") or [])],
                    rows=int(meta.get("rows") or 0),
                    columns=int(meta.get("columns") or 0),
                    restorable_count=restorable_count,
                )
            )
        except (TypeError, ValueError):
            continue
    records.sort(key=lambda record: (record.created_at, record.run_id), reverse=True)
    return records


def delete_run(run_id: str, cfg: dict[str, Any] | None = None) -> None:
    """Delete a saved run (masked copy, vault and metadata)."""
    target = _run_dir(run_id)
    if not target.is_dir():
        raise GuiError("该脱敏记录已不存在。")
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise GuiError(f"删除记录失败：{exc}") from exc
    record_gui_audit(cfg, "gui_run_delete", run_id=run_id)


def restore_run(
    run_id: str,
    output_name: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> RestoredArtifact:
    """Restore one saved run using its local vault and master key."""
    run_dir = _run_dir(run_id)
    meta = _load_run_meta(run_dir)
    if not meta:
        raise GuiError("该脱敏记录的元数据损坏，无法还原。")
    masked_path = _resolve_run_masked_path(run_dir, meta)
    vault_path = run_dir / "vault.enc"
    if masked_path is None or not vault_path.is_file():
        raise GuiError("该脱敏记录缺少脱敏副本或 vault 文件，无法还原。")

    source_filename = str(meta.get("source_filename") or "脱敏数据.xlsx")
    masked_filename = str(meta.get("masked_filename") or "data_masked.xlsx")
    suggested = default_restore_name(source_filename)
    output_base = validate_output_name(output_name or suggested, source_filename)
    if output_base.casefold() == masked_filename.casefold():
        raise GuiError("还原文件名不能与脱敏副本文件名相同。")

    sheet_map = meta.get("sheet_map")
    if not isinstance(sheet_map, dict):
        sheet_map = None
    column_dtypes = meta.get("column_dtypes")
    if not isinstance(column_dtypes, dict):
        column_dtypes = None

    file_type = str(meta.get("file_type") or "excel")
    if file_type in {"word", "pdf"}:
        _meta, vault = _load_run_vault(run_id)
        mapping = token_map(vault)
        try:
            outcome = doc_mask.restore_document(
                masked_path.read_bytes(), file_type, mapping
            )
        except RuntimeError as exc:
            raise GuiError(str(exc)) from exc
        except Exception as exc:
            raise GuiError(f"还原该文档失败：{exc}") from exc
        artifact = RestoredArtifact(
            run_id=run_id,
            source_filename=source_filename,
            masked_filename=masked_filename,
            suggested_output_name=suggested,
            content=outcome["content"],
            restored_columns=[],
            unresolved_tokens=int(outcome["unresolved"]),
            failed_cells=[],
            total_restored_cells=int(outcome["replaced"]),
            restored_numbers=0,
            restored_dates=0,
            replaced_tokens=int(outcome["replaced"]),
        )
        record_gui_audit(
            cfg,
            "gui_restore",
            run_id=run_id,
            file_type=file_type,
            source_filename=source_filename,
            masked_filename=masked_filename,
            output_name=output_base,
            replaced_tokens=artifact.replaced_tokens,
            unresolved_tokens=artifact.unresolved_tokens,
            restored_columns=0,
            restored_numbers=0,
            restored_dates=0,
            changed_cells=artifact.total_restored_cells,
        )
        return artifact

    try:
        outcome = restore_workbook(
            masked_path,
            vault_path,
            master_key_path(),
            sheet_map=sheet_map,
            column_dtypes=column_dtypes,
        )
    except RestoreError as exc:
        raise GuiError(str(exc)) from exc

    artifact = RestoredArtifact(
        run_id=run_id,
        source_filename=source_filename,
        masked_filename=masked_filename,
        suggested_output_name=suggested,
        content=outcome.content,
        restored_columns=outcome.restored_columns,
        unresolved_tokens=outcome.unresolved_tokens,
        failed_cells=outcome.failed_cells,
        total_restored_cells=outcome.total_restored_cells,
        restored_numbers=outcome.restored_numbers,
        restored_dates=outcome.restored_dates,
        replaced_tokens=outcome.replaced_tokens,
    )
    record_gui_audit(
        cfg,
        "gui_restore",
        run_id=run_id,
        file_type="excel",
        source_filename=source_filename,
        masked_filename=masked_filename,
        output_name=output_base,
        replaced_tokens=outcome.replaced_tokens,
        unresolved_tokens=outcome.unresolved_tokens,
        restored_columns=len(outcome.restored_columns),
        restored_numbers=outcome.restored_numbers,
        restored_dates=outcome.restored_dates,
        changed_cells=outcome.total_restored_cells,
    )
    return artifact


# ---------------------------------------------------------------------------
# Token-map restore for arbitrary processed workbooks
# ---------------------------------------------------------------------------


def _scan_processed_workbook(data: bytes) -> tuple[set[str], set[str]]:
    """Return ``(tokens, header_strings)`` from an uploaded workbook.

    ``header_strings`` are distinct non-empty strings found in the first 10
    rows of every sheet, used only to rank candidate saved runs by matching
    transformable column names.
    """
    if not data:
        raise GuiError("上传文件为空。")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception as exc:
        raise GuiError(
            "无法读取上传的处理后表格，请确认它是有效的 .xlsx 文件（未加密、未损坏）。"
        ) from exc
    tokens: set[str] = set()
    headers: set[str] = set()
    try:
        for ws in wb.worksheets:
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                for value in row:
                    if not isinstance(value, str):
                        continue
                    if "⟦T:" in value:
                        tokens.update(TOKEN_RE.findall(value))
                    if row_idx <= 10:
                        text = value.strip()
                        if text and len(text) <= 120:
                            headers.add(text)
    except Exception as exc:
        raise GuiError(f"读取上传的处理后表格失败：{exc}") from exc
    finally:
        wb.close()
    return tokens, headers


def scan_processed_workbook(data: bytes, filename: str) -> set[str]:
    """Return distinct ``⟦T:...⟧`` tokens found in an uploaded workbook."""
    validate_source_filename(filename)
    tokens, _headers = _scan_processed_workbook(data)
    return tokens


def _load_run_vault(run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    run_dir = _run_dir(run_id)
    meta = _load_run_meta(run_dir)
    if not meta:
        raise GuiError("该脱敏记录的元数据损坏，无法还原。")
    vault_path = run_dir / "vault.enc"
    if not vault_path.is_file():
        raise GuiError("该脱敏记录缺少 vault 文件，无法还原。")
    key_path = master_key_path()
    try:
        key = key_path.read_bytes()
    except OSError as exc:
        raise GuiError("无法读取还原密钥文件。") from exc
    if len(key) != 32:
        raise GuiError("还原密钥长度不正确（应为 32 字节）。")
    try:
        vault = load_vault(vault_path, key)
    except Exception as exc:
        raise GuiError("vault 解密失败：密钥不匹配或文件损坏。") from exc
    if not isinstance(vault, dict):
        raise GuiError("vault 内容不完整，无法还原。")
    return meta, vault


def persistent_token_map() -> dict[str, str]:
    """Merge token→original maps from every saved run vault."""
    mapping: dict[str, str] = {}
    for record in list_runs():
        try:
            _meta, vault = _load_run_vault(record.run_id)
        except GuiError:
            continue
        for token, original in token_map(vault).items():
            mapping.setdefault(token, original)
    return mapping


def restore_text_with_runs(text: str, mapping: dict[str, str] | None = None) -> str:
    """Restore ``⟦T:...⟧`` tokens using saved run vaults (locally)."""
    value = str(text or "")
    if "⟦T:" not in value:
        return value
    token_map_all = mapping if mapping is not None else persistent_token_map()
    if not token_map_all:
        return value
    return TOKEN_RE.sub(
        lambda match: token_map_all.get(match.group(0), match.group(0)), value
    )


def match_runs_for_tokens(tokens: set[str]) -> dict[str, int]:
    """Return ``{run_id: matched_token_count}`` for all saved runs."""
    matches: dict[str, int] = {}
    if not tokens:
        return {run.run_id: 0 for run in list_runs()}
    for run in list_runs():
        try:
            _meta, vault = _load_run_vault(run.run_id)
            mapping = token_map(vault)
        except GuiError:
            matches[run.run_id] = 0
            continue
        matches[run.run_id] = len(tokens & set(mapping))
    return matches


_TRANSFORM_KINDS = {"affine", "scale", "date_shift"}


def _same_transform(policy_a: dict[str, Any], policy_b: dict[str, Any]) -> bool:
    kind_a = str(policy_a.get("kind") or "")
    kind_b = str(policy_b.get("kind") or "")
    if kind_a != kind_b or kind_a not in _TRANSFORM_KINDS:
        return False
    params_a = policy_a.get("params") or {}
    params_b = policy_b.get("params") or {}
    if not isinstance(params_a, dict) or not isinstance(params_b, dict):
        return False
    try:
        if kind_a == "affine":
            return float(params_a.get("a")) == float(params_b.get("a")) and float(
                params_a.get("b", 0.0) or 0.0
            ) == float(params_b.get("b", 0.0) or 0.0)
        if kind_a == "scale":
            return float(params_a.get("a")) == float(params_b.get("a"))
        if kind_a == "date_shift":
            return int(params_a.get("delta_days")) == int(params_b.get("delta_days"))
    except (TypeError, ValueError):
        return False
    return False


def _column_restore_plan(
    ws: Any,
    vault: dict[str, Any],
    meta: dict[str, Any],
) -> tuple[list[tuple[int, str, str, dict[str, Any], bool]], set[int], list[str]]:
    """Resolve numeric/date columns in a processed worksheet via vault metadata.

    Matching rules (in order):
    1. Worksheet title equals an original/written sheet name from the run, and
       the header exists in that sheet's vault columns -> use that sheet's
       column policy (unambiguous even when sheets share a column name);
    2. Otherwise (a renamed/summary sheet, or a new column name not present on
       a known sheet) match the header across all sheets of the run; use it
       only when all candidate sheets carry the same transform parameters,
       e.g. the run-wide ``date_shift`` delta. Differing candidates are
       reported as ambiguous and left untouched.
    """
    sheets = vault.get("sheets")
    if not isinstance(sheets, dict):
        return [], None, []
    all_columns: dict[str, dict[str, Any]] = {}
    for sheet_name, sheet_info in sheets.items():
        if isinstance(sheet_info, dict) and isinstance(sheet_info.get("columns"), dict):
            all_columns[str(sheet_name)] = sheet_info["columns"]

    sheet_map = meta.get("sheet_map")
    if not isinstance(sheet_map, dict):
        sheet_map = {}
    dtypes_all = meta.get("column_dtypes")
    if not isinstance(dtypes_all, dict):
        dtypes_all = {}

    global_candidates: dict[str, list[tuple[str, dict[str, Any], str]]] = {}
    for sheet_name, columns in all_columns.items():
        sheet_dtypes = dtypes_all.get(sheet_name) or {}
        for name, policy in columns.items():
            if not isinstance(policy, dict):
                continue
            if str(policy.get("kind") or "") not in _TRANSFORM_KINDS:
                continue
            global_candidates.setdefault(str(name), []).append(
                (sheet_name, policy, str(sheet_dtypes.get(name, "")))
            )

    orig_sheet = ws.title if ws.title in all_columns else sheet_map.get(ws.title)
    if orig_sheet not in all_columns:
        orig_sheet = None

    if orig_sheet is not None:
        candidate_names = {
            name
            for name, pol in all_columns[orig_sheet].items()
            if isinstance(pol, dict) and str(pol.get("kind") or "") in _TRANSFORM_KINDS
        }
    else:
        candidate_names = set(global_candidates)
    if not candidate_names:
        return [], None, []

    header_row: int | None = None
    header_cells: list[tuple[int, str]] = []
    max_scan = min(int(getattr(ws, "max_row", 0) or 0), 10)
    for row_idx in range(1, max_scan + 1):
        found: list[tuple[int, str]] = []
        for cell in ws[row_idx]:
            value = cell.value
            if isinstance(value, str) and value.strip() in candidate_names:
                found.append((int(cell.column), value.strip()))
        if len(found) > len(header_cells):
            header_cells = found
            header_row = row_idx
    if header_row is None or not header_cells:
        return [], None, []

    specs: list[tuple[int, str, str, dict[str, Any], bool]] = []
    ambiguous: list[str] = []
    for col_idx, header in header_cells:
        policy: dict[str, Any] | None = None
        dtype = ""
        if orig_sheet is not None:
            candidate = all_columns[orig_sheet].get(header)
            if (
                isinstance(candidate, dict)
                and str(candidate.get("kind") or "") in _TRANSFORM_KINDS
            ):
                policy = candidate
                dtype = str((dtypes_all.get(orig_sheet) or {}).get(header, ""))
        else:
            candidates = global_candidates.get(header, [])
            if candidates and all(
                _same_transform(candidates[0][1], item[1]) for item in candidates[1:]
            ):
                policy = candidates[0][1]
                integer_flags = [_is_integer_dtype(item[2]) for item in candidates]
                dtype = "int" if all(integer_flags) else ""
            elif candidates:
                ambiguous.append(f"{ws.title}.{header}")
        if policy is None:
            continue
        kind = str(policy.get("kind") or "")
        params = policy.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if kind == "affine":
            # An affine sum with b != 0 cannot be inverted without the group
            # row count: (sum_y - b*n)/a.  Processed workbooks carry no such
            # provenance, so only restore affine when b == 0.
            try:
                b = float(params.get("b", 0.0) or 0.0)
            except (TypeError, ValueError):
                ambiguous.append(f"{ws.title}.{header}（affine 参数无效，未还原）")
                continue
            if b != 0.0:
                ambiguous.append(
                    f"{ws.title}.{header}（affine 含截距，加工后可能为聚合值，未还原）"
                )
                continue
        specs.append((col_idx, header, kind, params, _is_integer_dtype(dtype)))
    return specs, header_row, ambiguous


def match_runs_for_workbook(data: bytes, filename: str) -> dict[str, dict[str, int]]:
    """Rank saved runs for a processed workbook by token and column hits."""
    validate_source_filename(filename)
    tokens, headers = _scan_processed_workbook(data)
    result: dict[str, dict[str, int]] = {}
    for run in list_runs():
        try:
            _meta, vault = _load_run_vault(run.run_id)
        except GuiError:
            result[run.run_id] = {"tokens": 0, "columns": 0}
            continue
        token_hits = len(tokens & set(token_map(vault))) if tokens else 0
        column_hits = 0
        sheets = vault.get("sheets")
        if isinstance(sheets, dict):
            for sheet_info in sheets.values():
                if not isinstance(sheet_info, dict):
                    continue
                columns = sheet_info.get("columns")
                if not isinstance(columns, dict):
                    continue
                for name, policy in columns.items():
                    if (
                        isinstance(policy, dict)
                        and str(policy.get("kind") or "") in _TRANSFORM_KINDS
                        and str(name) in headers
                    ):
                        column_hits += 1
        result[run.run_id] = {"tokens": token_hits, "columns": column_hits}
    return result


def restore_processed_workbook(
    data: bytes,
    filename: str,
    run_id: str,
    output_name: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> ProcessedRestoreResult:
    """Restore masked tokens and reversible numeric/date columns in a processed workbook.

    * ``token`` / ``text_redact``: replace ``⟦T:...⟧`` tokens anywhere via the
      vault token map (works after filtering, pivoting, aggregation, copying);
    * ``affine`` / ``scale`` / ``date_shift``: detect matching header columns
      and invert each cell using the vault parameters.  Renamed worksheets
      match columns by header across the run when parameters are identical;
      conflicting candidates are skipped and reported as ambiguous.

    Irreversible strategies do not exist in current versions; unmatched
    tokens remain untouched.  The uploaded workbook structure is preserved.
    """
    source_base = validate_source_filename(filename)
    meta, vault = _load_run_vault(run_id)
    mapping = token_map(vault)

    suggested = default_restore_name(source_base)
    output_base = validate_output_name(output_name or suggested, source_base)

    if not data:
        raise GuiError("上传文件为空。")
    try:
        wb = load_workbook(io.BytesIO(data))
    except Exception as exc:
        raise GuiError(
            "无法读取上传的处理后表格，请确认它是有效的 .xlsx 文件（未加密、未损坏）。"
        ) from exc

    replaced = 0
    unresolved = 0
    changed_cells = 0
    restored_numbers = 0
    restored_dates = 0
    changed_sheets: list[str] = []
    restored_counts: dict[tuple[str, str, str], int] = {}
    ambiguous_columns: list[str] = []
    try:
        for ws in wb.worksheets:
            from mgiaudit.utils import checkpoint

            checkpoint()
            sheet_changed = False

            # 1) Token replacement anywhere in the sheet (including text cells).
            for row in ws.iter_rows():
                for cell in row:
                    value = cell.value
                    if not isinstance(value, str) or "⟦T:" not in value:
                        continue

                    def repl(match: re.Match[str]) -> str:
                        nonlocal replaced
                        token = match.group(0)
                        original = mapping.get(token)
                        if original is None:
                            return token
                        replaced += 1
                        return original

                    new_value = TOKEN_RE.sub(repl, value)
                    unresolved += residual_token_count(new_value)
                    if new_value != value:
                        cell.value = new_value
                        changed_cells += 1
                        sheet_changed = True

            # 2) Numeric/date column inversion using vault parameters.
            specs, header_row, ambiguous = _column_restore_plan(ws, vault, meta)
            ambiguous_columns.extend(ambiguous)
            if specs and header_row:
                for row in ws.iter_rows(min_row=header_row + 1):
                    for col_idx, header, kind, params, is_integer in specs:
                        if col_idx - 1 >= len(row):
                            continue
                        cell = row[col_idx - 1]
                        value = cell.value
                        if value is None:
                            continue
                        if kind in {"affine", "scale"}:
                            restored, error = _restore_number(
                                value, kind, params, is_integer
                            )
                            if error is not None:
                                continue
                            restored_numbers += 1
                            if restored != value:
                                cell.value = restored
                                changed_cells += 1
                                sheet_changed = True
                            key = (ws.title, header, kind)
                            restored_counts[key] = restored_counts.get(key, 0) + 1
                        elif kind == "date_shift":
                            restored_date, error = _restore_date(value, params)
                            if error is not None:
                                continue
                            restored_dates += 1
                            if restored_date != value:
                                cell.value = restored_date
                                changed_cells += 1
                                sheet_changed = True
                            key = (ws.title, header, kind)
                            restored_counts[key] = restored_counts.get(key, 0) + 1

            if sheet_changed:
                changed_sheets.append(ws.title)
        buffer = io.BytesIO()
        wb.save(buffer)
        content = buffer.getvalue()
    except Exception as exc:
        try:
            from mgiaudit.desktop import jobs as desktop_jobs
        except Exception:  # noqa: BLE001
            desktop_jobs = None
        if desktop_jobs is not None and isinstance(exc, desktop_jobs.JobCancelled):
            raise
        raise GuiError(f"还原处理后表格失败：{exc}") from exc
    finally:
        wb.close()

    digest = hashlib.sha256(data).hexdigest()[:12]
    result = ProcessedRestoreResult(
        result_id=f"{run_id}_{digest}",
        run_id=run_id,
        run_created_at=str(meta.get("created_at") or ""),
        run_source_filename=str(meta.get("source_filename") or ""),
        input_filename=source_base,
        suggested_output_name=output_base,
        content=content,
        replaced_tokens=replaced,
        unresolved_tokens=unresolved,
        changed_cells=changed_cells,
        sheets=changed_sheets,
        restored_numbers=restored_numbers,
        restored_dates=restored_dates,
        restored_columns=[
            {"sheet": sheet, "column": col, "kind": kind, "cells": count}
            for (sheet, col, kind), count in restored_counts.items()
        ],
        ambiguous_columns=sorted(set(ambiguous_columns)),
    )
    record_gui_audit(
        cfg,
        "gui_restore_processed",
        run_id=run_id,
        input_filename=source_base,
        output_name=output_base,
        sheets=changed_sheets,
        replaced_tokens=replaced,
        unresolved_tokens=unresolved,
        changed_cells=changed_cells,
        restored_numbers=restored_numbers,
        restored_dates=restored_dates,
        ambiguous_columns=len(set(ambiguous_columns)),
    )
    return result
