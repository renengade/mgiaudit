"""Direct LLM result mode: parse the model's JSON result and restore it locally.

In direct mode the cloud model does not write code; it receives the complete
masked preview (tokens, affine/scaled numbers, shifted dates) and returns a
result table with per-column provenance (``source`` + ``agg``).  The local
machine then applies the masking rules stored in the vault:

* ``⟦T:...⟧`` tokens -> original text (global, independent of column names);
* ``affine`` / ``scale`` numeric aggregates -> inverse linear transform;
* ``date_shift`` row values / min / max -> subtract the saved day delta.

Aggregation-aware inversion rules (``y = a*x + b`` per row, ``b = 0`` for
``scale``)::

    row value : x = (y - b) / a
    mean      : x = (mean_y - b) / a
    min/max   : x = (extreme_y - b) / a
    sum       : x = (sum_y - b * n) / a      (n = non-null value count)

The masked preview was rounded per row by ``Masker`` so restored numeric
aggregates are approximations; exact computation belongs to code mode where
the local frame holds real values.  Irreversible strategies (``bucket``,
``redact``, ``format_token``, ``hash_nonreversible``) and derived metrics
(``agg=other``) are reported as not restorable and left in masked form.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from mgiaudit.masker import TOKEN_RE

DIRECT_AGGS = {
    "none",
    "sum",
    "mean",
    "min",
    "max",
    "median",
    "count",
    "count_distinct",
    "other",
}

_AGG_ALIASES = {
    "": "other",
    "none": "none",
    "identity": "none",
    "raw": "none",
    "value": "none",
    "key": "none",
    "group": "none",
    "group_key": "none",
    "groupkey": "none",
    "pass": "none",
    "passthrough": "none",
    "sum": "sum",
    "total": "sum",
    "mean": "mean",
    "avg": "mean",
    "average": "mean",
    "min": "min",
    "minimum": "min",
    "max": "max",
    "maximum": "max",
    "median": "median",
    "count": "count",
    "cnt": "count",
    "n": "count",
    "rows": "count",
    "row_count": "count",
    "count_distinct": "count_distinct",
    "countdistinct": "count_distinct",
    "distinct_count": "count_distinct",
    "nunique": "count_distinct",
    "unique_count": "count_distinct",
    "other": "other",
    "ratio": "other",
    "percentage": "other",
    "percent": "other",
    "share": "other",
    "derived": "other",
    "formula": "other",
}

_IRREVERSIBLE_KINDS = {
    "bucket": "分桶泛化",
    "redact": "整列打码",
    "format_token": "格式保留 Token",
    "hash_nonreversible": "不可逆 HMAC Token",
}

_IRREVERSIBLE_KIND_LABELS = {
    "bucket": "bucket",
    "redact": "redact",
    "format_token": "format_token",
    "hash_nonreversible": "hash_nonreversible",
}

_NUMERIC_AGGS = {"none", "sum", "mean", "min", "max", "median"}
_DATE_AGGS = {"none", "min", "max"}
_COUNT_AGGS = {"count", "count_distinct"}


class DirectResultError(ValueError):
    """The model response is not a usable direct-result JSON payload."""


@dataclass
class DirectRestoreOutcome:
    result: pd.DataFrame
    llm_result: pd.DataFrame
    narrative: str
    columns: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    restored_columns: list[dict[str, Any]] = field(default_factory=list)
    skipped_columns: list[dict[str, Any]] = field(default_factory=list)
    replaced_tokens: int = 0
    unresolved_tokens: int = 0
    restored_numbers: int = 0
    restored_dates: int = 0
    total_restored_cells: int = 0
    restored_narrative_tokens: int = 0

    def summary_lines(self) -> list[str]:
        lines = [
            f"Token 还原：{self.replaced_tokens} 处（其中分析结论 "
            f"{self.restored_narrative_tokens} 处；未还原 {self.unresolved_tokens} 处）",
            f"数值还原：{self.restored_numbers} 格；日期还原：{self.restored_dates} 格；"
            f"合计 {self.total_restored_cells} 格",
        ]
        for item in self.restored_columns:
            lines.append(
                f"  - {item['column']} ← {item['source']} "
                f"[{item['kind']}/{item['agg']}]：{item['cells']} 格"
            )
        for item in self.skipped_columns:
            lines.append(f"  - 未还原：{item['column']}（{item.get('reason', '')}）")
        return lines


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise DirectResultError("LLM 返回为空")
    candidates: list[str] = [raw]
    for match in re.finditer(
        r"```(?:json)?\s*(.*?)```", raw, re.DOTALL | re.IGNORECASE
    ):
        block = match.group(1).strip()
        if block:
            candidates.append(block)
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        for index, char in enumerate(candidate):
            if char != "{":
                continue
            try:
                obj, _end = decoder.raw_decode(candidate[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and any(
                key in obj for key in ("columns", "rows", "narrative", "result")
            ):
                return obj
    raise DirectResultError("未能从 LLM 返回中解析出 JSON 对象")


def _normalize_agg(value: Any) -> str:
    if value is None:
        return "other"
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _AGG_ALIASES.get(text, "other")


def _normalize_source(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none", "-", "—"}:
        return None
    return text


def _unique_column_names(raw_names: list[str]) -> list[str]:
    used: set[str] = set()
    out: list[str] = []
    for index, name in enumerate(raw_names):
        base = str(name).strip() or f"列{index + 1}"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        out.append(candidate)
    return out


def _normalize_columns(raw_columns: Any) -> list[dict[str, Any]]:
    if isinstance(raw_columns, dict):
        items: list[Any] = []
        for name, value in raw_columns.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("name", name)
            else:
                item = {"name": name, "source": name, "agg": value}
            items.append(item)
    elif isinstance(raw_columns, list):
        items = raw_columns
    else:
        raise DirectResultError("JSON 缺少 columns 数组")

    names: list[str] = []
    raw_meta: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise DirectResultError(f"columns[{index}] 必须是对象或字符串")
        name = item.get("name", item.get("column", item.get("col", f"列{index + 1}")))
        names.append(str(name))
        raw_meta.append(item)

    unique_names = _unique_column_names(names)
    metas: list[dict[str, Any]] = []
    for unique_name, item in zip(unique_names, raw_meta):
        agg_raw = item.get("agg", item.get("aggregation"))
        agg = _normalize_agg(agg_raw)
        count_column = item.get("count_column", item.get("count_col"))
        if isinstance(count_column, str):
            count_column = count_column.strip() or None
        else:
            count_column = None
        meta: dict[str, Any] = {
            "name": unique_name,
            "source": _normalize_source(item.get("source")),
            "agg": agg,
        }
        if count_column:
            meta["count_column"] = count_column
        metas.append(meta)
    return metas


def _normalize_rows(raw_rows: Any, metas: list[dict[str, Any]]) -> list[list[Any]]:
    ncols = len(metas)
    names = [meta["name"] for meta in metas]
    if isinstance(raw_rows, dict):
        # Columnar form {"col": [v1, v2, ...]} -> row lists.
        columns: dict[str, list[Any]] = {}
        max_len = 0
        for key, values in raw_rows.items():
            if not isinstance(values, list):
                raise DirectResultError(f"rows[{key!r}] 必须是数组")
            columns[str(key)] = values
            max_len = max(max_len, len(values))
        rows: list[list[Any]] = []
        for row_index in range(max_len):
            row_values: list[Any] = []
            for name in names:
                values = columns.get(name, [])
                row_values.append(
                    values[row_index] if row_index < len(values) else None
                )
            rows.append(row_values)
        return rows
    if not isinstance(raw_rows, list):
        raise DirectResultError("JSON 缺少 rows 数组")
    rows = []
    for row_index, row in enumerate(raw_rows):
        if isinstance(row, dict):
            rows.append([row.get(name) for name in names])
            continue
        if not isinstance(row, (list, tuple)):
            raise DirectResultError(f"rows[{row_index}] 必须是数组或对象")
        values = list(row)
        if len(values) != ncols:
            raise DirectResultError(
                f"rows[{row_index}] 有 {len(values)} 列，与 columns 的 {ncols} 列不一致"
            )
        rows.append(values)
    return rows


def parse_direct_response(text: str) -> dict[str, Any]:
    """Parse and validate the JSON returned by the LLM in direct mode."""
    obj = _extract_json_object(text)
    inner = obj.get("result")
    if isinstance(inner, dict) and (
        "columns" in inner or "rows" in inner or "data" in inner
    ):
        merged = dict(obj)
        merged.setdefault("columns", inner.get("columns"))
        merged.setdefault("rows", inner.get("rows", inner.get("data")))
        merged["narrative"] = obj.get("narrative", inner.get("narrative", ""))
        obj = merged
    narrative = obj.get("narrative")
    if narrative is None:
        narrative = obj.get("conclusion", obj.get("analysis", ""))
    if not isinstance(narrative, str):
        narrative = str(narrative)
    columns_raw = obj.get("columns", obj.get("result_columns"))
    if columns_raw is None:
        raise DirectResultError("JSON 缺少 columns 字段")
    rows_raw = obj.get("rows", obj.get("data"))
    if rows_raw is None:
        raise DirectResultError("JSON 缺少 rows 字段")
    metas = _normalize_columns(columns_raw)
    rows = _normalize_rows(rows_raw, metas)
    return {"narrative": narrative, "columns": metas, "rows": rows}


# ---------------------------------------------------------------------------
# Payload sent to the cloud
# ---------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, bool):
        return value
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return value
    if isinstance(value, int):
        return value
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:  # noqa: BLE001 - fall back to string below
            pass
    return value if isinstance(value, (str, list, dict)) else str(value)


def build_direct_payload(
    preview: pd.DataFrame, masker: Any, sheet_name: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """Build the full masked client payload plus alias->real column names.

    Column names can contain identifiers themselves, so they are scrubbed with
    the same masker used for the preview; ``aliases`` maps a changed safe
    column name back to the real column name for local restoration.
    """
    aliases: dict[str, str] = {}
    used: dict[str, str] = {}
    safe_names: list[str] = []
    columns_meta: list[dict[str, Any]] = []
    for index, col in enumerate(preview.columns):
        real = str(col)
        try:
            safe = str(masker.scrub_text(real)) if real else real
        except Exception:  # noqa: BLE001 - scrubbing must not break payload
            safe = real
        if not safe:
            safe = f"列{index + 1}"
        candidate = safe
        suffix = 2
        while candidate in used and used[candidate] != real:
            candidate = f"{safe}_{suffix}"
            suffix += 1
        used[candidate] = real
        safe_names.append(candidate)
        if candidate != real:
            aliases[candidate] = real
        policy = None
        try:
            policy = masker.policies.get(col)
            if policy is None:
                policy = masker.policies.get(real)
        except Exception:  # noqa: BLE001 - defensive only
            policy = None
        kind = getattr(policy, "kind", "keep") if policy is not None else "keep"
        columns_meta.append({"name": candidate, "kind": str(kind)})

    rows: list[list[Any]] = []
    for row in preview.itertuples(index=False, name=None):
        rows.append([_jsonable(value) for value in row])
    payload = {
        "sheet": sheet_name,
        "row_count": len(preview),
        "columns": columns_meta,
        "rows": rows,
    }
    return payload, aliases


# ---------------------------------------------------------------------------
# Restoration
# ---------------------------------------------------------------------------


def _parse_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _parse_full_date(value: Any) -> tuple[datetime | date | None, bool]:
    """Return (parsed, has_time) for full dates only (no month/quarter labels)."""
    if isinstance(value, datetime):
        return value, True
    if isinstance(value, date):
        return value, False
    if not isinstance(value, str):
        return None, False
    text = value.strip()
    if not text:
        return None, False
    normalized: str | None = None
    match = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(.*)$", text.replace("/", "-"))
    if match:
        year, month, day, tail = match.groups()
        base = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        tail = tail.strip()
        if tail:
            if tail.startswith("T"):
                normalized = base + tail
            elif re.match(r"^\d{1,2}:\d{2}", tail):
                normalized = f"{base}T{tail}"
            else:
                return None, False
        else:
            normalized = base
    else:
        cn = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日(.*)$", text)
        if not cn:
            return None, False
        year, month, day, tail = cn.groups()
        base = f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
        tail = tail.strip()
        normalized = f"{base}T{tail}" if tail else base
    try:
        if "T" in normalized:
            parsed_dt = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
            return parsed_dt, True
        return date.fromisoformat(normalized), False
    except ValueError:
        return None, False


def _invert_date_value(value: Any, delta_days: int) -> tuple[Any | None, bool, bool]:
    """Return (restored, has_time, ok)."""
    parsed, has_time = _parse_full_date(value)
    if parsed is None:
        return None, False, False
    shift = timedelta(days=delta_days)
    return parsed - shift, has_time, True


def _policy_info(masker: Any, source: str | None) -> dict[str, Any] | None:
    if not source:
        return None
    vault = getattr(masker, "vault", None) or {}
    columns = vault.get("columns") if isinstance(vault, dict) else None
    info = columns.get(source) if isinstance(columns, dict) else None
    if isinstance(info, dict):
        return info
    policies = getattr(masker, "policies", None) or {}
    policy = policies.get(source)
    if policy is not None:
        return {
            "kind": getattr(policy, "kind", "keep"),
            "params": getattr(policy, "params", {}) or {},
        }
    return None


def _is_integer_source(info: dict[str, Any]) -> bool:
    if info.get("is_integer") is True:
        return True
    dtype = str(info.get("dtype", "")).lower()
    if "bool" in dtype:
        return False
    return "int" in dtype or "uint" in dtype


def _round_number(value: float, integer: bool, agg: str) -> int | float:
    if integer and agg in {"none", "sum", "min", "max"}:
        return int(round(value))
    return round(value, 6)


def _unmask_text(text: str, token_map: dict[str, str]) -> tuple[str, int, int]:
    replaced = 0
    unresolved = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal replaced, unresolved
        token = match.group(0)
        original = token_map.get(token)
        if original is not None:
            replaced += 1
            return original
        unresolved += 1
        return token

    if "⟦T:" not in text:
        return text, 0, 0
    return TOKEN_RE.sub(repl, text), replaced, unresolved


def _token_map(masker: Any) -> dict[str, str]:
    tokens = getattr(masker, "tokens", None) or {}
    mapping: dict[str, str] = {}
    if isinstance(tokens, dict):
        for token, info in tokens.items():
            if isinstance(info, dict) and info.get("original") is not None:
                mapping[str(token)] = str(info["original"])
            elif isinstance(info, str):
                mapping[str(token)] = info
    return mapping


def restore_direct_result(
    parsed: dict[str, Any],
    preview: pd.DataFrame,
    masker: Any,
    restore_tokens: bool = True,
    column_aliases: dict[str, str] | None = None,
) -> DirectRestoreOutcome:
    """Restore a direct-mode LLM result table using the masker vault rules."""
    aliases = dict(column_aliases or {})
    metas = [dict(item) for item in parsed.get("columns", [])]
    rows = [list(row) for row in parsed.get("rows", [])]
    narrative = str(parsed.get("narrative", "") or "")

    preview_cols = [str(col) for col in preview.columns]
    preview_set = set(preview_cols)
    token_map = _token_map(masker) if restore_tokens else {}

    # Map safe (scrubbed) names back to real column names before restoration.
    for meta in metas:
        name = str(meta.get("name", ""))
        if name in aliases:
            meta["name"] = aliases[name]
        source = meta.get("source")
        if isinstance(source, str):
            if source in aliases:
                meta["source"] = aliases[source]
            elif source not in preview_set:
                unmasked = source
                if "⟦T:" in source:
                    unmasked, _r, _u = _unmask_text(source, _token_map(masker))
                if unmasked in preview_set:
                    meta["source"] = unmasked
        count_col = meta.get("count_column")
        if isinstance(count_col, str) and count_col in aliases:
            meta["count_column"] = aliases[count_col]
    # Re-dedupe after alias mapping so DataFrame columns stay unique.
    unique_names = _unique_column_names([str(m.get("name", "")) for m in metas])
    for meta, name in zip(metas, unique_names):
        meta["name"] = name

    outcome = DirectRestoreOutcome(
        result=pd.DataFrame(),
        llm_result=pd.DataFrame(),
        narrative=narrative,
        columns=metas,
    )

    # Keep the raw LLM-returned (masked) table for the audit report; restore
    # tokens on a separate copy so "LLM所见结果" never contains originals.
    column_names = [m["name"] for m in metas]
    llm_df = pd.DataFrame(rows, columns=column_names, dtype=object)
    result_df = llm_df.copy(deep=True)
    outcome.llm_result = llm_df
    outcome.result = result_df

    # Global token restoration first: tokens can appear in any column/narrative.
    if restore_tokens and token_map:
        restored_narrative, replaced, unresolved = _unmask_text(narrative, token_map)
        outcome.narrative = restored_narrative
        outcome.replaced_tokens += replaced
        outcome.restored_narrative_tokens += replaced
        outcome.unresolved_tokens += unresolved
        for row_index in range(len(result_df)):
            for col_index in range(len(result_df.columns)):
                value = result_df.iat[row_index, col_index]
                if isinstance(value, str) and "⟦T:" in value:
                    new_value, replaced, unresolved = _unmask_text(value, token_map)
                    result_df.iat[row_index, col_index] = new_value
                    outcome.replaced_tokens += replaced
                    outcome.unresolved_tokens += unresolved

    # Helper for locating row-count columns (used for affine `sum`).
    def _find_count_index(preferred_name: str | None) -> int | None:
        if preferred_name:
            for index, meta in enumerate(metas):
                if meta["name"] == preferred_name:
                    return index
        fallback: int | None = None
        for index, meta in enumerate(metas):
            if meta.get("agg") == "count":
                if "记录数" in meta["name"] or "record" in meta["name"].lower():
                    return index
                if fallback is None:
                    fallback = index
        return fallback

    irreversible_seen: list[str] = []
    skipped_names: set[str] = set()

    def _skip(index: int, meta: dict[str, Any], reason: str, warn: bool = True) -> None:
        name = meta["name"]
        outcome.skipped_columns.append(
            {
                "column": name,
                "source": meta.get("source"),
                "kind": meta.get("kind", ""),
                "agg": meta.get("agg", ""),
                "reason": reason,
            }
        )
        if warn and name not in skipped_names:
            skipped_names.add(name)
            outcome.warnings.append(f"列「{name}」未还原：{reason}")

    for cidx, meta in enumerate(metas):
        name = meta["name"]
        source = meta.get("source")
        agg = meta.get("agg", "other")
        src_unknown: str | None = None if source in preview_set else source

        if agg in _COUNT_AGGS:
            # Counts are invariant under tokenization and numeric scaling.
            continue

        if source is None:
            if agg == "none":
                continue
            reason = (
                "派生指标（agg=other）无源列，无法逆变换"
                if agg == "other"
                else f"聚合指标 {agg} 未关联源列，无法还原"
            )
            _skip(cidx, meta, reason, warn=agg != "other")
            if agg == "other":
                outcome.warnings.append(
                    f"列「{name}」是派生指标（agg=other），保持 LLM 返回的脱敏/派生值"
                )
            continue

        if src_unknown is not None or source not in preview_set:
            _skip(
                cidx,
                meta,
                f"引用了未知源列「{src_unknown or source}」，无法还原",
            )
            continue

        info = _policy_info(masker, source)
        if info is None:
            _skip(cidx, meta, f"vault 中没有源列「{source}」的脱敏规则")
            continue
        kind = str(info.get("kind", "keep"))
        params = info.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        meta["kind"] = kind

        if kind in _IRREVERSIBLE_KINDS:
            label = f"{source}（{_IRREVERSIBLE_KIND_LABELS.get(kind, kind)}）"
            if label not in irreversible_seen:
                irreversible_seen.append(label)
            outcome.skipped_columns.append(
                {
                    "column": name,
                    "source": source,
                    "kind": kind,
                    "agg": agg,
                    "reason": f"不可逆脱敏（{kind}）",
                }
            )
            continue

        if kind in {"token", "text_redact"}:
            if agg == "none":
                continue
            _skip(cidx, meta, f"源列为 {kind}，不支持 {agg} 聚合的数值还原")
            continue

        if kind == "keep":
            # Values were never masked; derived metrics on them are already real.
            continue

        if kind in {"affine", "scale"}:
            if agg not in _NUMERIC_AGGS:
                _skip(cidx, meta, f"聚合方式 {agg} 无法按 {kind} 逆变换")
                continue
            a = _parse_number(params.get("a"))
            if a is None or a == 0:
                _skip(cidx, meta, "缺少有效的缩放参数 a，无法还原")
                continue
            b = _parse_number(params.get("b")) if kind == "affine" else 0.0
            if b is None:
                b = 0.0

            n_values: list[float | None] | None = None
            if kind == "affine" and agg == "sum" and b != 0:
                count_column = meta.get("count_column")
                count_index = _find_count_index(count_column)
                if count_index is None:
                    _skip(
                        cidx,
                        meta,
                        "affine 求和需要「记录数」/非空计数（count_column）才能还原",
                    )
                    continue
                if not count_column:
                    try:
                        has_nulls = bool(preview[source].isna().any())
                    except Exception:  # noqa: BLE001 - fallback to trusting count col
                        has_nulls = False
                    if has_nulls:
                        _skip(
                            cidx,
                            meta,
                            "源列含空值，affine 求和需在指标元数据中指定 "
                            "count_column（非空计数）",
                        )
                        continue
                n_values = [
                    _parse_number(result_df.iat[row_index, count_index])
                    for row_index in range(len(result_df))
                ]

            integer_source = _is_integer_source(info)
            restored_cells = 0
            failed_cells = 0
            for row_index in range(len(result_df)):
                raw_value = result_df.iat[row_index, cidx]
                if raw_value is None or raw_value == "":
                    continue
                number = _parse_number(raw_value)
                if number is None:
                    failed_cells += 1
                    continue
                if kind == "affine":
                    if agg == "sum":
                        if b == 0:
                            n = 0.0
                        else:
                            n = n_values[row_index] if n_values is not None else None
                            if n is None:
                                failed_cells += 1
                                continue
                        restored = (number - b * n) / a
                    else:
                        restored = (number - b) / a
                else:
                    restored = number / a
                result_df.iat[row_index, cidx] = _round_number(
                    restored, integer_source, str(agg)
                )
                restored_cells += 1
                outcome.restored_numbers += 1
            if restored_cells:
                outcome.restored_columns.append(
                    {
                        "column": name,
                        "source": source,
                        "kind": kind,
                        "agg": agg,
                        "cells": restored_cells,
                    }
                )
                outcome.total_restored_cells += restored_cells
            if failed_cells:
                outcome.warnings.append(
                    f"列「{name}」有 {failed_cells} 个值不是可还原数值，已保留原样"
                )
            continue

        if kind == "date_shift":
            if agg not in _DATE_AGGS:
                _skip(cidx, meta, f"日期列不支持 {agg} 聚合的逆变换")
                continue
            delta_raw = params.get("delta_days")
            delta = _parse_number(delta_raw)
            if delta is None:
                _skip(cidx, meta, "vault 缺少日期平移参数 delta_days")
                continue
            delta_days = int(delta)
            restored_cells = 0
            failed_samples: list[str] = []
            for row_index in range(len(result_df)):
                raw_value = result_df.iat[row_index, cidx]
                if raw_value is None or raw_value == "":
                    continue
                restored_date, _has_time, ok = _invert_date_value(raw_value, delta_days)
                if not ok:
                    if len(failed_samples) < 3:
                        failed_samples.append(str(raw_value))
                    continue
                result_df.iat[row_index, cidx] = restored_date
                restored_cells += 1
                outcome.restored_dates += 1
            if restored_cells:
                outcome.restored_columns.append(
                    {
                        "column": name,
                        "source": source,
                        "kind": kind,
                        "agg": agg,
                        "cells": restored_cells,
                    }
                )
                outcome.total_restored_cells += restored_cells
            if failed_samples:
                outcome.warnings.append(
                    f"列「{name}」有日期值不是完整日期（如 {', '.join(failed_samples)}），"
                    "无法逆平移（月/季/年分组标签需用代码模式从原始日期重算）"
                )
            continue

        # Unknown policy kind: keep as-is with a note.
        _skip(cidx, meta, f"未知脱敏方式 {kind}，无法还原")

    if irreversible_seen:
        outcome.warnings.append(
            "不可逆脱敏列保持脱敏形态，无法还原原值："
            + "、".join(irreversible_seen[:8])
        )

    if restore_tokens:
        residual_columns: list[str] = []
        residual_count = 0
        for col_index, col_name in enumerate(result_df.columns):
            for row_index in range(len(result_df)):
                value = result_df.iat[row_index, col_index]
                if isinstance(value, str) and "⟦T:" in value:
                    residual_count += len(TOKEN_RE.findall(value))
                    if str(col_name) not in residual_columns:
                        residual_columns.append(str(col_name))
        if "⟦T:" in outcome.narrative:
            narrative_residual = len(TOKEN_RE.findall(outcome.narrative))
            residual_count += narrative_residual
            if narrative_residual:
                residual_columns.append("分析结论")
        if residual_count:
            outcome.unresolved_tokens = max(outcome.unresolved_tokens, residual_count)
            outcome.warnings.append(
                "检测到未还原的 Token（可能被模型改写/截断或不在 vault 中）："
                + "、".join(residual_columns[:8])
            )

    if outcome.restored_numbers:
        outcome.warnings.append(
            "数值由脱敏聚合值逆变换近似还原（脱敏预览曾按行舍入），与原始真值可能有"
            "微小误差；需要精确结果请使用代码模式在本地真实数据上计算"
        )
    return outcome
