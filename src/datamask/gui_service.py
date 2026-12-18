"""UI-independent helpers for the datamask Streamlit workbench.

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

from datamask.agent import list_sheets
from datamask.gui_restore import RestoreError, restore_workbook
from datamask.mask_flow import (
    KIND_ALIASES,
    VALID_KINDS,
    inspect_headers,
    mask_workbook,
    policy_overlay,
)

from datamask.paths import REPO_ROOT

PROJECT_ROOT = REPO_ROOT
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"
PREVIEW_SAMPLE_LIMIT = 50
SAMPLE_TEXT_LIMIT = 60
MAX_OUTPUT_STEM_CHARS = 160
DEFAULT_KEEP_RUNS = 30
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

RESTORABLE_KINDS = {"token", "text_redact", "affine", "scale", "date_shift"}
IRREVERSIBLE_KINDS = {
    "bucket",
    "drop",
    "redact",
    "hash_nonreversible",
    "format_token",
}

# Order used by select boxes: safer strategies first, "keep" last.
GUI_KIND_ORDER = (
    "token",
    "text_redact",
    "bucket",
    "affine",
    "scale",
    "date_shift",
    "drop",
    "keep",
)

GUI_KIND_LABELS: dict[str, str] = {
    "token": "一致性 Token",
    "text_redact": "文本内嵌替换",
    "bucket": "分桶泛化",
    "affine": "数值仿射 a·x+b",
    "scale": "比例缩放 a·x",
    "date_shift": "日期平移",
    "drop": "整列移除",
    "keep": "不脱敏（保留原值）",
}

GUI_SHORT_KIND_LABELS: dict[str, str] = {
    "token": "Token",
    "text_redact": "文本替换",
    "bucket": "分桶",
    "affine": "数值仿射",
    "scale": "比例缩放",
    "date_shift": "日期平移",
    "drop": "整列移除",
    "keep": "保留原值",
}

GUI_KIND_HELP: dict[str, str] = {
    "token": "同值映射为同一 Token，保留分组与计数",
    "text_redact": "只替换文本中的手机号、邮箱、证件号等",
    "bucket": "把数值泛化为区间，适合年龄等准标识符",
    "affine": "a·x+b，保留顺序、和与差值关系",
    "scale": "a·x，保留比率、占比与乘积关系",
    "date_shift": "整体平移日期，保留先后与间隔",
    "drop": "从输出中整列移除，不写入结果",
    "keep": "原样写入输出，请确认不含敏感信息",
}

# GUI 默认策略：数据类型列（日期/数值/分类等）默认不脱敏，只有敏感列才预选脱敏。
GUI_DATA_KEEP_KINDS = {"date_shift", "affine", "scale", "bucket"}
GUI_DATA_KEEP_TOKEN_TYPES = {"category", "generic"}


def gui_default_policy(col_info: dict[str, Any]) -> tuple[str, str]:
    """Return the GUI default ``(kind, type)`` for one column.

    Data-type columns (dates, numbers, category values, buckets) are kept as-is
    by default so business data is not altered unless the user opts in.  PII
    token types, free-text redaction and explicit config overrides remain.
    """
    kind = str(col_info.get("kind") or "keep")
    ptype = str(col_info.get("type") or "generic")
    if kind in GUI_DATA_KEEP_KINDS:
        return "keep", "generic"
    if kind == "token" and ptype in GUI_DATA_KEEP_TOKEN_TYPES:
        return "keep", "generic"
    return kind, ptype


GUI_TOKEN_TYPE_LABELS: dict[str, str] = {
    "person": "姓名",
    "phone": "手机号",
    "email": "邮箱",
    "id": "证件号",
    "address": "地址",
    "company": "公司",
    "category": "类别",
    "vehicle_plate": "车牌",
    "passport": "护照",
    "wxid": "微信",
    "generic": "通用",
}

GUI_TOKEN_TYPES = tuple(GUI_TOKEN_TYPE_LABELS.keys())
GUI_KIND_CHOICES = tuple(GUI_KIND_LABELS[k] for k in GUI_KIND_ORDER)
GUI_TOKEN_TYPE_CHOICES = tuple(GUI_TOKEN_TYPE_LABELS[t] for t in GUI_TOKEN_TYPES)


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
    dropped_columns: list[tuple[str, str]]
    sheet_rows: dict[str, int]
    preview_row_counts: dict[str, int]
    policy_rows: list[dict[str, Any]]
    run_id: str | None = None
    restore_available: bool = False
    irreversible_columns: list[tuple[str, str, str]] = field(default_factory=list)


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
    irreversible: list[tuple[str, str, str]]


@dataclass
class RestoredArtifact:
    """Bytes and summary of a restored workbook (not written to disk by the app)."""

    run_id: str
    source_filename: str
    masked_filename: str
    suggested_output_name: str
    content: bytes
    restored_columns: list[dict[str, Any]]
    irreversible: list[tuple[str, str, str]]
    unresolved_tokens: int
    failed_cells: list[dict[str, str]]
    total_restored_cells: int
    restored_numbers: int
    restored_dates: int
    replaced_tokens: int


# ---------------------------------------------------------------------------
# Labels and policies
# ---------------------------------------------------------------------------


def kind_label(kind: str) -> str:
    return GUI_KIND_LABELS.get(kind, kind)


def kind_short_label(kind: str) -> str:
    return GUI_SHORT_KIND_LABELS.get(kind, kind)


def kind_help(kind: str) -> str:
    return GUI_KIND_HELP.get(kind, "")


def token_type_label(ptype: str) -> str:
    return GUI_TOKEN_TYPE_LABELS.get(ptype, GUI_TOKEN_TYPE_LABELS["generic"])


def token_type_from_label(label: str) -> str:
    for key, text in GUI_TOKEN_TYPE_LABELS.items():
        if text == label:
            return key
    raise GuiError(f"未知的 Token 类型：{label}")


def policy_label(kind: str, ptype: str = "generic") -> str:
    """Short human-readable policy label, e.g. ``Token · 姓名``."""
    if kind == "token":
        return f"Token · {token_type_label(ptype)}"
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


def validate_source_filename(filename: str) -> str:
    base = _clean_basename(filename)
    if not base:
        raise GuiError("请选择一个 Excel 文件。")
    if not base.lower().endswith(".xlsx"):
        raise GuiError(
            "仅支持 .xlsx 格式的 Excel 工作簿；"
            ".xls、.xlsm 可能不兼容或丢失宏，请先另存为 .xlsx。"
        )
    if base.lower() == ".xlsx":
        raise GuiError("文件名不能为空。")
    return base


def default_output_name(source_filename: str) -> str:
    stem = Path(validate_source_filename(source_filename)).stem.strip() or "数据"
    return f"{stem}_脱敏后.xlsx"


def validate_output_name(output_name: str, source_filename: str) -> str:
    text = str(output_name or "").strip()
    if not text:
        raise GuiError("请填写输出文件名。")
    if "/" in text or "\\" in text or "\x00" in text:
        raise GuiError("输出文件名不能包含路径分隔符。")
    base = _clean_basename(text)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise GuiError("输出文件名包含不可见控制字符。")
    if not base.lower().endswith(".xlsx") or base.lower() == ".xlsx":
        raise GuiError("输出文件名必须以 .xlsx 结尾，且不能为空。")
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
    stem = Path(output_name).stem.strip() or "脱敏策略"
    return f"{stem}_策略.yaml"


def default_restore_name(source_filename: str) -> str:
    stem = Path(validate_source_filename(source_filename)).stem.strip() or "数据"
    if stem.endswith("_脱敏后"):
        stem = stem[: -len("_脱敏后")] or "数据"
    return f"{stem}_还原后.xlsx"


def runs_dir() -> Path:
    """Directory holding saved GUI runs (masked copy + encrypted vault + meta)."""
    override = os.environ.get("DATAMASK_GUI_RUNS_DIR")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / "output" / "gui_runs"


def master_key_path() -> Path:
    override = os.environ.get("DATAMASK_GUI_KEY_PATH")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / ".keys" / "master.key"


def _keep_runs_count() -> int:
    raw = os.environ.get("DATAMASK_GUI_KEEP_RUNS", "")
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
    ptype = str(policy.get("type", "generic"))
    if kind == "token" and ptype not in GUI_TOKEN_TYPES:
        return f"未知的 Token 类型：{ptype}"
    family = _dtype_family(col_info.get("dtype", ""))
    if kind in {"affine", "scale", "bucket"}:
        if family == "datetime":
            return f"{kind_label(kind)} 不适用于日期列"
        if family != "numeric":
            return f"{kind_label(kind)} 仅适用于数值列，当前列不是数值类型"
    if kind == "date_shift" and family == "numeric":
        return "日期平移不适用于数值列"
    return None


def is_policy_modified(col_info: dict[str, Any], policy: dict[str, Any]) -> bool:
    """Whether the current choice differs from the auto suggestion."""
    suggested_kind = col_info.get("kind")
    if policy.get("kind") != suggested_kind:
        return True
    if suggested_kind == "token":
        return policy.get("type", "generic") != col_info.get("type", "generic")
    return False


def validate_states(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    *,
    require_non_drop: bool = True,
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
        remaining = 0
        for col in info["columns"]:
            name = col["name"]
            policy = per_column.get(name)
            if not isinstance(policy, dict):
                problems.append(f"[{sheet}] {name}：缺少策略配置。")
                continue
            problem = column_policy_problem(col, policy)
            if problem:
                problems.append(f"[{sheet}] {name}：{problem}。")
                continue
            if policy.get("kind") != "drop":
                remaining += 1
        if require_non_drop and remaining == 0 and info["columns"]:
            problems.append(
                f"工作表「{sheet}」的所有列都被设为整列移除，请至少保留一列。"
            )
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


def kept_and_dropped(
    selected_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    kept: list[tuple[str, str]] = []
    dropped: list[tuple[str, str]] = []
    for info in selected_infos:
        sheet = info["sheet"]
        per_column = states.get(sheet, {})
        for col in info["columns"]:
            kind = (per_column.get(col["name"]) or {}).get("kind")
            if kind == "keep":
                kept.append((sheet, col["name"]))
            elif kind == "drop":
                dropped.append((sheet, col["name"]))
    return kept, dropped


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
    rules_cfg = cfg.get("rules") or {}
    module = rules_cfg.get("module")
    if module and not Path(module).is_absolute():
        rules_cfg["module"] = str(cfg_path.parent / module)
        cfg["rules"] = rules_cfg
    return cfg


@contextmanager
def _staged_source(data: bytes) -> Iterator[Path]:
    """Write upload bytes to a private temp file and always clean it up."""
    if not data:
        raise GuiError("文件内容为空。")
    with tempfile.TemporaryDirectory(prefix="datamask-gui-") as tmp:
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
) -> list[dict[str, Any]]:
    """Read workbook headers and suggested policies.

    With ``include_samples`` (default) every column also carries one real cell
    value so the user can judge the suggested policy.  Samples stay inside the
    local page: they are never written to the masked workbook or the policy
    YAML.
    """
    validate_source_filename(filename)
    try:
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
    # GUI 默认：数据类型列不脱敏（日期/数值/分类等），保留 PII 与文本脱敏建议。
    for info in infos:
        for col in info.get("columns", []):
            kind, ptype = gui_default_policy(col)
            col["kind"], col["type"] = kind, ptype
    return infos


# ---------------------------------------------------------------------------
# Policy YAML import / export
# ---------------------------------------------------------------------------


def _normalise_imported_policy(spec: Any) -> tuple[str, str]:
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
    if kind == "token":
        ptype = str(spec.get("type", "generic")).strip().lower()
        if ptype not in GUI_TOKEN_TYPES:
            raise GuiError(f"策略文件中使用了未知的 Token 类型：{ptype}。")
    elif kind == "text_redact":
        ptype = "text"
    else:
        ptype = "generic"
    return kind, ptype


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
                kind, ptype = _normalise_imported_policy(spec)
            except GuiError as exc:
                raise GuiError(f"策略文件中的 {sheet_name}.{col}：{exc}") from exc
            result_states.setdefault(sheet_name, {})[col] = {
                "kind": kind,
                "type": ptype,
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
    irreversible: list[dict[str, str]] = []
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
            elif kind in IRREVERSIBLE_KINDS:
                irreversible.append({"sheet": sheet, "column": name, "kind": kind})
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
        "irreversible": irreversible,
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
            with tempfile.TemporaryDirectory(prefix="datamask-gui-out-") as out_dir:
                out_file = Path(out_dir) / "masked.xlsx"
                result = mask_workbook(
                    src,
                    cfg,
                    states,
                    out_file,
                    sheets=sheet_spec,
                    vault_path=vault_path,
                    key_path=key_path,
                )
                content = out_file.read_bytes()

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
                removed = kind == "drop"
                original_series = original[name]
                entry: dict[str, Any] = {
                    "name": name,
                    "policy": policy_label(kind, policy.get("type", "generic")),
                    "removed": removed,
                    "original_non_null": int(original_series.notna().sum()),
                    "original_unique": int(original_series.nunique(dropna=True)),
                    "masked_non_null": None,
                    "masked_unique": None,
                }
                if not removed:
                    masked_series = preview[name]
                    entry["masked_non_null"] = int(masked_series.notna().sum())
                    entry["masked_unique"] = int(masked_series.nunique(dropna=True))
                stats.append(entry)
            column_stats[sheet] = stats

        kept, dropped = kept_and_dropped(selected_infos, states)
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
        raise GuiError(f"生成脱敏文件失败：{exc}") from exc

    irreversible = [
        (item["sheet"], item["column"], item["kind"]) for item in meta["irreversible"]
    ]
    return MaskArtifact(
        source_filename=source_base,
        output_name=output_base,
        content=content,
        preview_samples=preview_samples,
        originals_samples=original_samples,
        column_stats=column_stats,
        summary=count_policies(selected_infos, states),
        kept_columns=kept,
        dropped_columns=dropped,
        sheet_rows=sheet_rows,
        preview_row_counts=preview_row_counts,
        policy_rows=list(result.get("policies", []) or []),
        run_id=run_id,
        restore_available=True,
        irreversible_columns=irreversible,
    )


def build_example_workbook() -> bytes:
    """Generate the synthetic two-sheet demo workbook in memory."""
    from datamask.sample_data import main as build_demo

    with tempfile.TemporaryDirectory(prefix="datamask-gui-demo-") as tmp:
        path = build_demo(Path(tmp) / "示例数据.xlsx")
        return Path(path).read_bytes()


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


def _triples(value: Any) -> list[tuple[str, str, str]]:
    result: list[tuple[str, str, str]] = []
    if not isinstance(value, list):
        return result
    for item in value:
        if isinstance(item, dict):
            result.append(
                (
                    str(item.get("sheet", "")),
                    str(item.get("column", "")),
                    str(item.get("kind", "")),
                )
            )
    return result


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
        if not (entry / "masked.xlsx").is_file() or not (entry / "vault.enc").is_file():
            continue
        restorable = meta.get("restorable")
        restorable_count = len(restorable) if isinstance(restorable, list) else 0
        try:
            records.append(
                RunRecord(
                    run_id=entry.name,
                    created_at=str(meta.get("created_at") or ""),
                    source_filename=str(meta.get("source_filename") or "脱敏数据.xlsx"),
                    masked_filename=str(
                        meta.get("masked_filename") or "脱敏数据_脱敏后.xlsx"
                    ),
                    sheets=[str(s) for s in (meta.get("sheets") or [])],
                    rows=int(meta.get("rows") or 0),
                    columns=int(meta.get("columns") or 0),
                    restorable_count=restorable_count,
                    irreversible=_triples(meta.get("irreversible")),
                )
            )
        except (TypeError, ValueError):
            continue
    records.sort(key=lambda record: (record.created_at, record.run_id), reverse=True)
    return records


def delete_run(run_id: str) -> None:
    """Delete a saved run (masked copy, vault and metadata)."""
    target = _run_dir(run_id)
    if not target.is_dir():
        raise GuiError("该脱敏记录已不存在。")
    try:
        shutil.rmtree(target)
    except OSError as exc:
        raise GuiError(f"删除记录失败：{exc}") from exc


def restore_run(run_id: str, output_name: str | None = None) -> RestoredArtifact:
    """Restore one saved run using its local vault and master key."""
    run_dir = _run_dir(run_id)
    meta = _load_run_meta(run_dir)
    if not meta:
        raise GuiError("该脱敏记录的元数据损坏，无法还原。")
    masked_path = run_dir / "masked.xlsx"
    vault_path = run_dir / "vault.enc"
    if not masked_path.is_file() or not vault_path.is_file():
        raise GuiError("该脱敏记录缺少脱敏副本或 vault 文件，无法还原。")

    source_filename = str(meta.get("source_filename") or "脱敏数据.xlsx")
    masked_filename = str(meta.get("masked_filename") or "脱敏数据_脱敏后.xlsx")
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

    return RestoredArtifact(
        run_id=run_id,
        source_filename=source_filename,
        masked_filename=masked_filename,
        suggested_output_name=suggested,
        content=outcome.content,
        restored_columns=outcome.restored_columns,
        irreversible=_triples(meta.get("irreversible")),
        unresolved_tokens=outcome.unresolved_tokens,
        failed_cells=outcome.failed_cells,
        total_restored_cells=outcome.total_restored_cells,
        restored_numbers=outcome.restored_numbers,
        restored_dates=outcome.restored_dates,
        replaced_tokens=outcome.replaced_tokens,
    )
