"""Interactive masking flow: read headers, let the user pick policies, then mask.

Steps:
1. Read the workbook headers and show a per-column suggestion table.
2. Let the user choose, per column, whether to mask it and which strategy to use.
3. Ask for confirmation, then write the masked workbook.

CLI entry point: ``main.py --mode inspect|mask|interactive|analyze``.
"""

from __future__ import annotations

import copy
import io
import os
import secrets
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from mgiaudit.agent import read_excel_smart, resolve_sheets
from mgiaudit.masker import (
    KIND_DESC,
    Masker,
    load_or_create_key,
    make_date_delta,
    save_vault,
)
from mgiaudit.utils import checkpoint

VALID_KINDS = (
    "keep",
    "token",
    "affine",
    "scale",
    "date_shift",
    "text_redact",
)

KIND_ALIASES = {
    "keep": "keep",
    "none": "keep",
    "unmask": "keep",
    "不脱敏": "keep",
    "保留": "keep",
    "token": "token",
    "affine": "affine",
    "scale": "scale",
    "ratio": "scale",
    "date": "date_shift",
    "date_shift": "date_shift",
    "date-shift": "date_shift",
    "日期": "date_shift",
    "text": "text_redact",
    "text_redact": "text_redact",
    "text-redact": "text_redact",
    "auto": "auto",
    "自动": "auto",
}

HELP_TEXT = """\
命令（当前工作表生效；列序号见上方表格）：
  keep <列>             不脱敏（保留原样）
  token <列>            一致性 Token
  affine <列>           数值仿射 a*x+b（仅预览脱敏，本地执行用真值）
  scale <列>            数值比例 a*x（仅预览脱敏，本地执行用真值）
  date <列>             日期整体平移（仅预览脱敏，本地执行用真值）
  text <列>             文本内嵌 PII 替换
  auto <列>             恢复按数据类型的系统建议
  reset [all]           撤销修改，恢复初始建议
  sheet <名称或序号>    切换当前工作表
  show                  显示当前策略
  done（或直接回车）   进入确认并执行脱敏
  quit                  取消退出，不生成文件

<列> 支持：序号、区间（如 1,3-5）、列名，或 all。例如：
  keep 1,3-5
  token 16
  text 备注
"""


# ---------------------------------------------------------------------------
# Step 1: read headers
# ---------------------------------------------------------------------------


def _sample_row_position(df: pd.DataFrame, scan: int = 200) -> int | None:
    """Pick one real data row to show as an example.

    The row with the most filled cells wins (earliest on ties), so the sample
    is a usable record rather than a mostly empty first row.
    """
    if df.empty:
        return None
    counts = df.head(scan).notna().sum(axis=1).to_numpy()
    if counts.size == 0:
        return None
    return int(counts.argmax())


def _column_sample(series: pd.Series, position: int | None) -> tuple[Any, int]:
    """Return ``(value, 1-based data row number)`` for one column's real value.

    The sample row is preferred; when that cell is empty the first non-empty
    value of the column is used instead.  ``(None, 0)`` means the column has
    no data at all.
    """
    if position is not None and 0 <= position < len(series):
        value = series.iloc[position]
        if pd.notna(value):
            return value, position + 1
    filled = series.notna().to_numpy()
    if not filled.any():
        return None, 0
    pos = int(filled.argmax())
    return series.iloc[pos], pos + 1


def inspect_headers(
    excel_path: str | Path,
    cfg: dict[str, Any],
    sheets: Any = None,
    include_hidden: bool = False,
    include_samples: bool = False,
    *,
    frames: dict[str, pd.DataFrame] | None = None,
) -> list[dict[str, Any]]:
    """Read selected sheets and return their headers plus suggested policies.

    With ``include_samples=True`` every column also carries one real cell value
    (``sample``) and its 1-based data row number (``sample_row``), and each
    sheet carries the row number the samples were taken from.  Samples are raw
    original values, so callers must keep them local.
    """
    result: list[dict[str, Any]] = []
    if frames is not None:
        all_names = list(frames)
        spec = sheets
        if spec is None or str(spec).strip().lower() in {"", "all", "*"}:
            sheet_names = all_names
        else:
            sheet_names = []
            for part in str(spec).split(","):
                token = part.strip()
                if not token:
                    continue
                if token in all_names:
                    sheet_names.append(token)
                elif token.isdigit() and 0 <= int(token) < len(all_names):
                    sheet_names.append(all_names[int(token)])
                else:
                    raise ValueError(
                        f"找不到工作表：{token}（可选：{', '.join(all_names)}）"
                    )
    else:
        sheet_names = resolve_sheets(excel_path, sheets, include_hidden=include_hidden)
    for sheet_name in sheet_names:
        df = (
            frames[sheet_name]
            if frames is not None
            else read_excel_smart(excel_path, sheet_name)
        )
        masker = Masker(cfg, sheet_name=sheet_name)
        policies = masker.classify(df)
        col_stats = masker._col_stats
        sample_position = _sample_row_position(df) if include_samples else None
        columns: list[dict[str, Any]] = []
        for idx, col in enumerate(df.columns, start=1):
            policy = policies[col]
            cached = col_stats.get(str(col), {})
            non_null = cached.get("non_null")
            unique = cached.get("nunique")
            if non_null is None:
                non_null = int(df[col].notna().sum())
            if unique is None:
                unique = int(df[col].nunique(dropna=True))
            entry: dict[str, Any] = {
                "index": idx,
                "name": str(col),
                "dtype": str(df[col].dtype),
                "non_null": int(non_null),
                "unique": int(unique),
                "kind": policy.kind,
                "type": policy.ptype,
                "note": policy.note,
            }
            if include_samples:
                value, row_no = _column_sample(df[col], sample_position)
                entry["sample"] = value
                entry["sample_row"] = row_no
            columns.append(entry)
        result.append(
            {
                "sheet": sheet_name,
                "rows": len(df),
                "cols": len(df.columns),
                "columns": columns,
                "sample_row": (sample_position + 1)
                if sample_position is not None
                else 0,
            }
        )
    return result


def _format_policy(kind: str) -> str:
    return kind


def _display_table(sheet_info: dict[str, Any], policies: dict[str, dict]) -> str:
    rows = []
    for col in sheet_info["columns"]:
        name = col["name"]
        policy = policies[name]
        kind = policy["kind"]
        rows.append(
            {
                "#": col["index"],
                "列名": name,
                "类型": col["dtype"],
                "非空": col["non_null"],
                "唯一值": col["unique"],
                "策略": _format_policy(kind),
                "说明": KIND_DESC.get(kind, kind),
            }
        )
    df = pd.DataFrame(rows)
    return df.to_string(index=False)


def _display_sheets(
    sheet_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    active: int,
) -> str:
    info = sheet_infos[active]
    lines = [
        (
            f"工作表：{info['sheet']}（{info['rows']} 行 × {info['cols']} 列）"
            f"  [{active + 1}/{len(sheet_infos)}]"
        ),
        _display_table(info, states[info["sheet"]]),
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Step 2: interactive policy selection
# ---------------------------------------------------------------------------


def _initial_state(
    sheet_infos: list[dict[str, Any]],
) -> dict[str, dict[str, dict]]:
    state: dict[str, dict[str, dict]] = {}
    for info in sheet_infos:
        per_col: dict[str, dict] = {}
        for col in info["columns"]:
            per_col[col["name"]] = {
                "kind": col["kind"],
                "type": col["type"],
                "note": col["note"],
            }
        state[info["sheet"]] = per_col
    return state


def print_header_tables(
    sheet_infos: list[dict[str, Any]],
    output_fn: Callable[[str], None] = print,
) -> None:
    """Print every sheet's header table with the suggested policies."""
    states = _initial_state(sheet_infos)
    for idx, info in enumerate(sheet_infos):
        if idx:
            output_fn("")
        output_fn(_display_sheets(sheet_infos, states, idx))


def _parse_selector(
    args: list[str],
    columns: list[dict[str, Any]],
) -> list[str]:
    if not args:
        raise ValueError("缺少列序号或列名")
    raw = " ".join(args).strip()
    names = [c["name"] for c in columns]
    by_lower = {n.lower(): n for n in names}
    if raw.lower() in {"all", "*"}:
        return names

    selected: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if token.lower() in {"all", "*"}:
            selected.extend(names)
            continue
        if "-" in token and token.replace("-", "").isdigit():
            left, right = token.split("-", 1)
            a, b = int(left), int(right)
            if a > b:
                a, b = b, a
            if a < 1 or b > len(columns):
                raise ValueError(f"列序号越界：{token}（共 {len(columns)} 列）")
            selected.extend(names[i - 1] for i in range(a, b + 1))
            continue
        if token.isdigit():
            idx = int(token)
            if idx < 1 or idx > len(columns):
                raise ValueError(f"列序号越界：{token}（共 {len(columns)} 列）")
            selected.append(names[idx - 1])
            continue
        matched = by_lower.get(token.lower())
        if matched is None:
            raise ValueError(f"找不到列：{token}")
        selected.append(matched)
    if not selected:
        raise ValueError("没有选中任何列")
    # Preserve column order and remove duplicates.
    chosen = set(selected)
    return [n for n in names if n in chosen]


def _apply_command(
    command: str,
    args: list[str],
    sheet_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    active: int,
) -> tuple[int, bool, bool]:
    """Handle one editing command.

    Returns (new_active, should_exit_loop, cancelled).
    """
    info = sheet_infos[active]
    sheet_name = info["sheet"]
    columns = info["columns"]
    state = states[sheet_name]

    def parse_kind(raw: str) -> str:
        key = raw.strip().lower()
        if key not in KIND_ALIASES:
            raise ValueError(
                f"未知策略：{raw}（可选：{', '.join(VALID_KINDS)} / auto）"
            )
        return KIND_ALIASES[key]

    if command in {"done", "confirm"}:
        return active, True, False
    if command in {"quit", "q", "exit", "cancel"}:
        return active, True, True
    if command in {"show", "ls"}:
        return active, False, False
    if command == "sheets":
        for i, item in enumerate(sheet_infos, start=1):
            mark = "*" if i - 1 == active else " "
            print(
                f"  {mark}{i}. {item['sheet']}（{item['rows']} 行 × {item['cols']} 列）"
            )
        return active, False, False
    if command == "sheet":
        if not args:
            raise ValueError("用法：sheet <工作表名称或序号>")
        ref = " ".join(args).strip()
        target = None
        if ref.isdigit():
            idx = int(ref)
            if 1 <= idx <= len(sheet_infos):
                target = idx - 1
        else:
            for i, item in enumerate(sheet_infos):
                if item["sheet"] == ref:
                    target = i
                    break
        if target is None:
            raise ValueError(f"找不到工作表：{ref}")
        return target, False, False
    if command == "reset":
        scope = states if (args and args[0].lower() == "all") else {sheet_name: state}
        for target_sheet, target_state in scope.items():
            info_for_sheet = next(s for s in sheet_infos if s["sheet"] == target_sheet)
            for col in info_for_sheet["columns"]:
                target_state[col["name"]] = {
                    "kind": col["kind"],
                    "type": col["type"],
                    "note": col["note"],
                }
        return active, False, False

    # Editing commands: <kind> <selector>
    kind = parse_kind(command)
    if not args:
        raise ValueError(f"用法：{command} <列>")
    targets = _parse_selector(args, columns)
    for name in targets:
        origin = next(c for c in columns if c["name"] == name)
        if kind == "auto":
            # Restore the auto-suggested policy for that column.
            state[name] = {
                "kind": origin["kind"],
                "type": origin["type"],
                "note": origin["note"],
            }
        else:
            state[name] = {
                "kind": kind,
                "type": state.get(name, {}).get("type") or origin["type"],
                "note": "",
            }
    return active, False, False


def select_policies_interactive(
    sheet_infos: list[dict[str, Any]],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> dict[str, dict[str, dict]] | None:
    """Let the user edit per-column policies. Returns states or None on cancel."""
    states = _initial_state(sheet_infos)
    active = 0

    output_fn("")
    output_fn(_display_sheets(sheet_infos, states, active))
    output_fn("")
    output_fn(
        "可输入命令修改策略；直接回车或输入 done 进入确认执行。输入 help 查看命令。"
    )

    while True:
        prefix = f"[{sheet_infos[active]['sheet']}]> "
        try:
            raw = input_fn(prefix)
        except EOFError:
            output_fn("\n未确认，已取消。")
            return None
        line = raw.strip()
        if not line:
            return states
        parts = line.split()
        command = parts[0].lower()
        args = parts[1:]
        if command in {"help", "?", "h"}:
            output_fn(HELP_TEXT)
            continue
        if command in {"ok", "apply"}:
            return states
        try:
            active, stop, cancelled = _apply_command(
                command, args, sheet_infos, states, active
            )
        except ValueError as exc:
            output_fn(f"[错误] {exc}")
            continue
        if stop:
            if cancelled:
                output_fn("已取消，未生成脱敏文件。")
                return None
            return states
        if command not in {"show", "ls", "sheets"}:
            output_fn("")
            output_fn(_display_sheets(sheet_infos, states, active))


def confirm_execution(
    sheet_infos: list[dict[str, Any]],
    states: dict[str, dict[str, dict]],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> bool:
    """Show the complete policy summary and ask for explicit confirmation."""
    lines = ["", "====== 脱敏策略确认 ======"]
    for info in sheet_infos:
        sheet_name = info["sheet"]
        lines.append(f"[{sheet_name}] {info['rows']} 行 × {info['cols']} 列")
        for col in info["columns"]:
            policy = states[sheet_name][col["name"]]
            kind = policy["kind"]
            lines.append(
                f"  {col['index']:>3}. {col['name']}: "
                f"{_format_policy(kind)} — {KIND_DESC.get(kind, kind)}"
            )
    output_fn("\n".join(lines))
    try:
        answer = input_fn("确认执行脱敏？[y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer in {"y", "yes", "是"}:
        return True
    output_fn("已取消，未生成脱敏文件。")
    return False


# ---------------------------------------------------------------------------
# Step 3: execute masking
# ---------------------------------------------------------------------------


def _policy_columns(
    states: dict[str, dict[str, dict]],
) -> dict[str, dict[str, dict[str, Any]]]:
    nested: dict[str, dict[str, dict[str, Any]]] = {}
    for sheet_name, per_col in states.items():
        columns: dict[str, dict[str, Any]] = {}
        for col_name, policy in per_col.items():
            entry: dict[str, Any] = {"kind": policy.get("kind", "keep")}
            ptype = policy.get("type")
            if ptype:
                entry["type"] = ptype
            columns[col_name] = entry
        nested[sheet_name] = columns
    return nested


def policy_overlay(
    states: dict[str, dict[str, dict]],
) -> dict[str, Any]:
    """Build a YAML-serialisable masking overlay for the chosen policies."""
    return {
        "masking": {
            "sheets": {
                sheet_name: {"columns": columns}
                for sheet_name, columns in _policy_columns(states).items()
            }
        }
    }


def merge_config(cfg: dict[str, Any], overlay: dict[str, Any] | None) -> dict[str, Any]:
    """Deep-merge an overlay (e.g. loaded from --policy) into cfg."""
    result = copy.deepcopy(cfg or {})

    def _merge(dst: dict[str, Any], src: dict[str, Any]) -> None:
        for key, value in src.items():
            if isinstance(value, dict) and isinstance(dst.get(key), dict):
                _merge(dst[key], value)
            else:
                dst[key] = copy.deepcopy(value)

    _merge(result, overlay or {})
    return result


def save_policy_yaml(
    path: str | Path,
    states: dict[str, dict[str, dict]],
) -> Path:
    """Persist chosen policies so they can be reused with --policy."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(policy_overlay(states), allow_unicode=True, sort_keys=False)
    out.write_text(text, encoding="utf-8")
    return out


def load_policy_yaml(path: str | Path) -> dict[str, Any]:
    with Path(path).open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise TypeError("策略文件顶层必须是 YAML 映射（mapping）")
    return data


def cfg_with_policies(
    cfg: dict[str, Any],
    states: dict[str, dict[str, dict]],
) -> dict[str, Any]:
    """Return a deep copy of cfg with per-sheet column policy overrides."""
    new_cfg = copy.deepcopy(cfg or {})
    masking = new_cfg.setdefault("masking", {})
    sheets_cfg = masking.setdefault("sheets", {})
    for sheet_name, per_col in states.items():
        sheet_cfg = sheets_cfg.setdefault(sheet_name, {})
        existing_raw = sheet_cfg.get("columns")
        existing: dict[str, Any] = (
            copy.deepcopy(existing_raw) if isinstance(existing_raw, dict) else {}
        )
        for col_name, policy in _policy_columns({sheet_name: per_col})[
            sheet_name
        ].items():
            base = existing.get(col_name)
            merged = dict(base) if isinstance(base, dict) else {}
            merged.update(policy)
            existing[col_name] = merged
        sheet_cfg["columns"] = existing
    return new_cfg


EXCEL_SHEET_NAME_LIMIT = 31


def _unique_sheet_name(name: str, used: set[str], reserved: set[str]) -> str:
    """Return a sheet name unique in ``used`` and outside ``reserved``.

    Excel limits sheet names to 31 characters, so the base name is truncated
    before appending a suffix; the suffix loop re-checks the limit each time.
    """

    def fit(base: str, suffix: str) -> str:
        if len(base) + len(suffix) > EXCEL_SHEET_NAME_LIMIT:
            base = base[: EXCEL_SHEET_NAME_LIMIT - len(suffix)]
        return base + suffix

    candidate = name
    if candidate in reserved or candidate in used:
        candidate = fit(name, "_脱敏")
    n = 0
    while candidate in reserved or candidate in used:
        n += 1
        candidate = fit(name, f"_{n}")
    used.add(candidate)
    return candidate


def convert_xls_to_xlsx(data: bytes) -> bytes:
    """把旧版 .xls 工作簿转换为 .xlsx（内存内完成，保留全部工作表）。

    说明：.xls 的公式与部分格式不会保留；输出统一为 .xlsx 后复用现有
    Excel 脱敏 / vault / 还原流程。
    """
    if not data:
        raise ValueError("文件内容为空。")
    buf_in = io.BytesIO(data)
    try:
        frames = pd.read_excel(buf_in, sheet_name=None, engine="xlrd")
    except Exception as exc:
        raise ValueError(f"无法读取 .xls 工作簿：{exc}") from exc
    buf_out = io.BytesIO()
    with pd.ExcelWriter(buf_out, engine="openpyxl") as writer:
        for name, frame in frames.items():
            sheet_name = str(name)[:31] or "Sheet1"
            frame.to_excel(writer, sheet_name=sheet_name, index=False)
    return buf_out.getvalue()


def mask_workbook(
    excel_path: str | Path,
    cfg: dict[str, Any],
    states: dict[str, dict[str, dict]] | None,
    out_path: str | Path,
    sheets: Any = None,
    include_hidden: bool = False,
    vault_path: str | Path | None = None,
    key_path: str | Path | None = None,
    *,
    frames: dict[str, pd.DataFrame] | None = None,
) -> dict[str, Any]:
    """Apply the chosen policies and write the masked workbook.

    The source workbook is never opened for writing; the result always goes to
    ``out_path`` and ``out_path == excel_path`` is rejected.

    When ``vault_path`` and ``key_path`` are given, the run's token registry and
    reversible transform parameters are also written to an AES-256-GCM vault so
    the masked workbook can be restored later.  The returned mapping then
    includes ``vault`` (path) and always includes ``sheet_map`` (written sheet
    name -> source sheet name).
    """
    src = Path(excel_path)
    out = Path(out_path)
    if out.resolve() == src.resolve():
        raise ValueError("输出路径不能与输入文件相同（不会修改原文件）")
    sheet_names = resolve_sheets(src, sheets, include_hidden=include_hidden)
    effective_cfg = (
        cfg_with_policies(cfg, states)
        if states is not None
        else copy.deepcopy(cfg or {})
    )
    masking_cfg = effective_cfg.get("masking", {}) or {}
    cross_sheet = bool(masking_cfg.get("cross_sheet_tokens", True))

    salt = os.environ.get("MASK_SALT") or secrets.token_hex(32)
    date_delta = make_date_delta(effective_cfg, salt)
    shared_registry: dict[str, dict] = {}

    previews: dict[str, pd.DataFrame] = {}
    originals: dict[str, pd.DataFrame] = {}
    sheet_vaults: dict[str, dict[str, Any]] = {}
    sheet_salts: dict[str, str] = {}
    policies_rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}

    for sheet_name in sheet_names:
        checkpoint()
        df = (
            frames[sheet_name]
            if frames is not None and sheet_name in frames
            else read_excel_smart(src, sheet_name)
        )
        if cross_sheet:
            sheet_salt = salt
            registry = shared_registry
        else:
            sheet_salt = f"{salt}|sheet:{sheet_name}"
            registry = {}
        rng_salt = f"{salt}|rng|sheet:{sheet_name}"
        masker = Masker(
            effective_cfg,
            salt=sheet_salt,
            sheet_name=sheet_name,
            token_registry=registry,
            date_delta=date_delta,
            rng_salt=rng_salt,
        )
        preview, _exec_df, original = masker.build(df)
        previews[sheet_name] = preview
        originals[sheet_name] = original
        sheet_vaults[sheet_name] = masker.vault
        sheet_salts[sheet_name] = sheet_salt

        for _, row in masker.policy_summary().iterrows():
            policies_rows.append(
                {
                    "工作表": sheet_name,
                    "列名": row["列名"],
                    "脱敏方式": row["脱敏方式"],
                    "语义": row["语义"],
                    "说明": row["说明"],
                }
            )
        meta[sheet_name] = {
            "rows": len(original),
            "cols": len(preview.columns),
            "preview": preview,
        }

    out.parent.mkdir(parents=True, exist_ok=True)
    reserved = {"脱敏策略", "脱敏后结构"}
    used: set[str] = set()
    sheet_map: dict[str, str] = {}

    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        for sheet_name in sheet_names:
            checkpoint()
            written_name = _unique_sheet_name(sheet_name, used, reserved)
            sheet_map[written_name] = sheet_name
            previews[sheet_name].to_excel(
                writer,
                sheet_name=written_name,
                index=False,
            )

    saved_vault: Path | None = None
    if vault_path is not None:
        if key_path is None:
            raise ValueError("保存 vault 时必须同时提供 key_path")
        saved_vault = Path(vault_path)
        created_at = datetime.now().isoformat(timespec="seconds")
        if cross_sheet:
            combined_vault: dict[str, Any] = {
                "version": 2,
                "created_at": created_at,
                "tool": "mgiaudit",
                "cross_sheet_tokens": True,
                "salt": salt,
                "tokens": shared_registry,
                "sheets": {
                    name: {"columns": sheet_vaults[name]["columns"]}
                    for name in sheet_names
                },
            }
        else:
            combined_vault = {
                "version": 2,
                "created_at": created_at,
                "tool": "mgiaudit",
                "cross_sheet_tokens": False,
                "sheets": {
                    name: {
                        "salt": sheet_salts[name],
                        "tokens": sheet_vaults[name]["tokens"],
                        "columns": sheet_vaults[name]["columns"],
                    }
                    for name in sheet_names
                },
            }
        key = load_or_create_key(key_path)
        save_vault(combined_vault, saved_vault, key)

    return {
        "out": out,
        "sheets": {name: (len(m["preview"]), m["cols"]) for name, m in meta.items()},
        "policies": policies_rows,
        "previews": previews,
        "originals": originals,
        "sheet_map": sheet_map,
        "vault": str(saved_vault) if saved_vault is not None else None,
    }
