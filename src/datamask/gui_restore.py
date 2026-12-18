"""Restore masked workbooks using a datamask vault and key.

Unlike :func:`vault_tool.unmask_workbook`, which only replaces ``⟦T:...⟧``
tokens in reports, this module also inverts the reversible column transforms
saved in the vault:

* ``token`` / ``text_redact`` -> replace tokens with original text;
* ``affine`` / ``scale`` -> ``(v - b) / a`` or ``v / a``;
* ``date_shift`` -> subtract the saved day delta.

Irreversible strategies (``bucket``, ``drop``, ``redact``,
``hash_nonreversible``, ``format_token``) are left untouched and reported by
the caller from the run metadata.
"""

from __future__ import annotations

import io
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from datamask.masker import TOKEN_RE, load_vault

AUX_SHEETS = {"脱敏策略", "脱敏后结构"}
REVERSIBLE_KINDS = {"token", "text_redact", "affine", "scale", "date_shift"}


class RestoreError(Exception):
    """A restore failure with a message suitable for the UI."""


@dataclass
class RestoreOutcome:
    content: bytes
    restored_columns: list[dict[str, Any]] = field(default_factory=list)
    unresolved_tokens: int = 0
    failed_cells: list[dict[str, str]] = field(default_factory=list)
    total_restored_cells: int = 0
    restored_numbers: int = 0
    restored_dates: int = 0
    replaced_tokens: int = 0


def _token_mapping(
    vault: dict[str, Any], sheet_vault: dict[str, Any]
) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for container in (vault.get("tokens"), sheet_vault.get("tokens")):
        if not isinstance(container, dict):
            continue
        for token, info in container.items():
            if isinstance(info, dict) and info.get("original") is not None:
                mapping[str(token)] = str(info["original"])
    return mapping


def _is_integer_dtype(dtype: Any) -> bool:
    low = str(dtype or "").lower()
    if "bool" in low:
        return False
    return "int" in low or "uint" in low


def _restore_number(
    value: Any,
    kind: str,
    params: dict[str, Any],
    integer_column: bool,
) -> tuple[float | int | None, str | None]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "不是数值"
    try:
        number = float(value)
        a = float(params.get("a"))
        if not a:
            return None, "缺少有效的变换参数 a"
        if kind == "affine":
            b = float(params.get("b", 0.0) or 0.0)
            restored = (number - b) / a
        else:  # scale
            restored = number / a
    except (TypeError, ValueError):
        return None, "变换参数无效"
    if integer_column:
        return round(restored), None
    return round(restored, 6), None


def _restore_date(
    value: Any, params: dict[str, Any]
) -> tuple[datetime | date | str | None, str | None]:
    raw_delta = params.get("delta_days")
    if raw_delta is None:
        return None, "缺少日期平移参数"
    try:
        delta = int(raw_delta)
    except (TypeError, ValueError):
        return None, "日期平移参数无效"
    shift = timedelta(days=delta)
    if isinstance(value, datetime):
        return value - shift, None
    if isinstance(value, date):
        return value - shift, None
    if isinstance(value, str):
        text = value.strip()
        for parser in (datetime.fromisoformat, date.fromisoformat):
            try:
                parsed = parser(text)
            except ValueError:
                continue
            return parsed - shift, None
    return None, "不是日期"


def _restore_sheet(
    ws: Any,
    original_sheet: str,
    vault: dict[str, Any],
    sheet_vault: dict[str, Any],
    column_dtypes: dict[str, str],
    outcome: RestoreOutcome,
) -> None:
    columns = sheet_vault.get("columns")
    if not isinstance(columns, dict):
        return
    mapping = _token_mapping(vault, sheet_vault)
    header_cells = next(ws.iter_rows(min_row=1, max_row=1), ())
    specs: list[tuple[int, str, dict[str, Any], str]] = []
    for cell in header_cells:
        header = "" if cell.value is None else str(cell.value)
        policy = columns.get(header)
        if isinstance(policy, dict):
            specs.append(
                (int(cell.column), header, policy, column_dtypes.get(header, ""))
            )
    if not specs:
        return

    changed: dict[str, int] = {header: 0 for _, header, _, _ in specs}
    kinds: dict[str, str] = {}
    failed_seen: set[tuple[str, str]] = set()

    for row in ws.iter_rows(min_row=2):
        for column_index, header, policy, dtype in specs:
            if column_index - 1 >= len(row):
                continue
            cell = row[column_index - 1]
            value = cell.value
            if value is None:
                continue
            kind = str(policy.get("kind", ""))
            kinds[header] = kind
            params = policy.get("params") or {}
            if not isinstance(params, dict):
                params = {}

            if kind in {"token", "text_redact"}:
                if not isinstance(value, str) or "⟦T:" not in value:
                    continue

                def repl(match: Any, header: str = header) -> str:
                    token = match.group(0)
                    if token in mapping:
                        outcome.replaced_tokens += 1
                        changed[header] += 1
                        return mapping[token]
                    outcome.unresolved_tokens += 1
                    return token

                new_value = TOKEN_RE.sub(repl, value)
                if new_value != value:
                    cell.value = new_value
                continue

            if kind in {"affine", "scale"}:
                restored, error = _restore_number(
                    value, kind, params, _is_integer_dtype(dtype)
                )
                if error:
                    key = (header, error)
                    if key not in failed_seen:
                        failed_seen.add(key)
                        outcome.failed_cells.append(
                            {
                                "sheet": original_sheet,
                                "column": header,
                                "cell": str(cell.coordinate),
                                "reason": error,
                            }
                        )
                    continue
                cell.value = restored
                changed[header] += 1
                outcome.restored_numbers += 1
                continue

            if kind == "date_shift":
                restored_date, error = _restore_date(value, params)
                if error:
                    key = (header, error)
                    if key not in failed_seen:
                        failed_seen.add(key)
                        outcome.failed_cells.append(
                            {
                                "sheet": original_sheet,
                                "column": header,
                                "cell": str(cell.coordinate),
                                "reason": error,
                            }
                        )
                    continue
                cell.value = restored_date
                changed[header] += 1
                outcome.restored_dates += 1
                continue

    for _, header, _, _ in specs:
        if changed.get(header, 0) > 0:
            outcome.restored_columns.append(
                {
                    "sheet": original_sheet,
                    "column": header,
                    "kind": kinds.get(header, ""),
                    "cells": changed[header],
                }
            )
            outcome.total_restored_cells += changed[header]


def restore_workbook(
    input_path: str | Path,
    vault_path: str | Path,
    key_path: str | Path,
    sheet_map: dict[str, str] | None = None,
    column_dtypes: dict[str, dict[str, str]] | None = None,
) -> RestoreOutcome:
    """Restore a masked workbook and return the new bytes plus a summary."""
    try:
        key = Path(key_path).read_bytes()
    except OSError as exc:
        raise RestoreError("无法读取还原密钥文件。") from exc
    if len(key) != 32:
        raise RestoreError("还原密钥长度不正确（应为 32 字节）。")
    try:
        vault = load_vault(vault_path, key)
    except Exception as exc:  # surface any decrypt/format error plainly
        raise RestoreError(
            "vault 解密失败：密钥不匹配、文件损坏或格式不正确。"
        ) from exc
    if not isinstance(vault, dict) or not isinstance(vault.get("sheets"), dict):
        raise RestoreError("vault 内容不完整，无法还原。")

    try:
        wb = load_workbook(input_path)
    except Exception as exc:
        raise RestoreError("无法读取脱敏工作簿，请确认它是有效的 .xlsx 文件。") from exc

    outcome = RestoreOutcome(content=b"")
    dtypes_all = column_dtypes or {}
    try:
        for ws in wb.worksheets:
            if sheet_map is not None:
                original_sheet = sheet_map.get(ws.title)
                if original_sheet is None:
                    continue  # auxiliary sheet or unknown sheet
            else:
                if ws.title in AUX_SHEETS:
                    continue
                original_sheet = ws.title
            sheet_vault = vault["sheets"].get(original_sheet)
            if not isinstance(sheet_vault, dict):
                continue
            _restore_sheet(
                ws,
                original_sheet,
                vault,
                sheet_vault,
                dtypes_all.get(original_sheet, {}) or {},
                outcome,
            )
        buffer = io.BytesIO()
        wb.save(buffer)
        outcome.content = buffer.getvalue()
    except RestoreError:
        raise
    except Exception as exc:
        raise RestoreError(f"还原工作簿时出错：{exc}") from exc
    finally:
        wb.close()
    return outcome


def restore_workbook_bytes(
    masked_data: bytes,
    vault_data: bytes,
    key_data: bytes,
    sheet_map: dict[str, str] | None = None,
    column_dtypes: dict[str, dict[str, str]] | None = None,
) -> RestoreOutcome:
    """Bytes-in/bytes-out wrapper used by upload restore and tests."""
    if not masked_data:
        raise RestoreError("脱敏文件内容为空。")
    if len(key_data) != 32:
        raise RestoreError("还原密钥长度不正确（应为 32 字节）。")
    with tempfile.TemporaryDirectory(prefix="datamask-restore-") as tmp:
        base = Path(tmp)
        input_path = base / "masked.xlsx"
        vault_path = base / "vault.enc"
        key_path = base / "key.bin"
        for path, data in (
            (input_path, masked_data),
            (vault_path, vault_data),
            (key_path, key_data),
        ):
            path.write_bytes(data)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return restore_workbook(
            input_path, vault_path, key_path, sheet_map, column_dtypes
        )
