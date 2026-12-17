"""Interactive masking flow: read headers, let the user pick policies, then mask.

Steps:
1. Read the workbook headers and show a per-column suggestion table.
2. Let the user choose, per column, whether to mask it and which strategy to use.
3. Ask for confirmation, then write the masked workbook.

Usage:
    uv run python mask_flow.py data/demo.xlsx
    uv run python mask_flow.py data/demo.xlsx --sheets "明细A" --out output/masked.xlsx
"""

from __future__ import annotations

import argparse
import copy
import os
import secrets
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from agent import read_excel_smart, resolve_sheets
from masker import KIND_DESC, Masker, make_date_delta

VALID_KINDS = (
    "keep",
    "token",
    "affine",
    "scale",
    "date_shift",
    "bucket",
    "text_redact",
    "drop",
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
    "bucket": "bucket",
    "分桶": "bucket",
    "text": "text_redact",
    "text_redact": "text_redact",
    "text-redact": "text_redact",
    "redact": "text_redact",
    "drop": "drop",
    "删除": "drop",
    "移除": "drop",
    "auto": "auto",
    "自动": "auto",
}

TOKEN_TYPES = (
    "person",
    "phone",
    "email",
    "id",
    "address",
    "company",
    "category",
    "vehicle_plate",
    "passport",
    "wxid",
    "generic",
)

HELP_TEXT = """\
命令（当前工作表生效；列序号见上方表格）：
  keep <列>             不脱敏（保留原样）
  token <列> [类型]     一致性 Token；类型: person/phone/email/id/address/
                        company/category/vehicle_plate/passport/wxid/generic
  affine <列>           数值仿射 a*x+b（仅预览脱敏，本地执行用真值）
  scale <列>            数值比例 a*x（仅预览脱敏，本地执行用真值）
  date <列>             日期整体平移（仅预览脱敏，本地执行用真值）
  bucket <列>           分桶泛化
  text <列>             文本内嵌 PII 替换
  drop <列>             整列移除
  auto <列>             恢复自动识别
  reset [all]           撤销修改，恢复初始建议
  sheet <名称或序号>    切换当前工作表
  show                  显示当前策略
  done（或直接回车）   进入确认并执行脱敏
  quit                  取消退出，不生成文件

<列> 支持：序号、区间（如 1,3-5）、列名，或 all。例如：
  keep 1,3-5
  token 16 person
  drop 备注
"""


# ---------------------------------------------------------------------------
# Step 1: read headers
# ---------------------------------------------------------------------------


def inspect_headers(
    excel_path: str | Path,
    cfg: dict[str, Any],
    sheets: Any = None,
) -> list[dict[str, Any]]:
    """Read selected sheets and return their headers plus suggested policies."""
    result: list[dict[str, Any]] = []
    for sheet_name in resolve_sheets(excel_path, sheets):
        df = read_excel_smart(excel_path, sheet_name)
        masker = Masker(cfg, sheet_name=sheet_name)
        policies = masker.classify(df)
        columns: list[dict[str, Any]] = []
        for idx, col in enumerate(df.columns, start=1):
            policy = policies[col]
            columns.append(
                {
                    "index": idx,
                    "name": str(col),
                    "dtype": str(df[col].dtype),
                    "non_null": int(df[col].notna().sum()),
                    "unique": int(df[col].nunique(dropna=True)),
                    "kind": policy.kind,
                    "type": policy.ptype,
                    "note": policy.note,
                }
            )
        result.append(
            {
                "sheet": sheet_name,
                "rows": len(df),
                "cols": len(df.columns),
                "columns": columns,
            }
        )
    return result


def _format_policy(kind: str, ptype: str) -> str:
    if kind == "token":
        return f"token/{ptype}"
    return kind


def _display_table(sheet_info: dict[str, Any], policies: dict[str, dict]) -> str:
    rows = []
    for col in sheet_info["columns"]:
        name = col["name"]
        policy = policies[name]
        kind = policy["kind"]
        ptype = policy.get("type", "generic")
        rows.append(
            {
                "#": col["index"],
                "列名": name,
                "类型": col["dtype"],
                "非空": col["non_null"],
                "唯一值": col["unique"],
                "策略": _format_policy(kind, ptype),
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
            print(f"  {mark}{i}. {item['sheet']}（{item['rows']} 行 × {item['cols']} 列）")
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
            info_for_sheet = next(
                s for s in sheet_infos if s["sheet"] == target_sheet
            )
            for col in info_for_sheet["columns"]:
                target_state[col["name"]] = {
                    "kind": col["kind"],
                    "type": col["type"],
                    "note": col["note"],
                }
        return active, False, False

    # Editing commands: <kind> <selector> [token_type]
    kind = parse_kind(command)
    if not args:
        raise ValueError(f"用法：{command} <列> [token 类型]")
    if kind == "token":
        # token <selector> [type]: a trailing token-type word is optional.
        if len(args) >= 2 and args[-1].lower() in TOKEN_TYPES:
            token_type = args[-1].lower()
            selector_args = args[:-1]
        else:
            token_type = None
            selector_args = args
    else:
        token_type = None
        selector_args = args
    targets = _parse_selector(selector_args, columns)
    for name in targets:
        previous = state[name]
        if kind == "token":
            ptype = token_type or (
                previous.get("type")
                if previous.get("kind") == "token"
                else "generic"
            )
            state[name] = {"kind": "token", "type": ptype, "note": ""}
        elif kind == "auto":
            # Restore the auto-suggested policy for that column.
            origin = next(c for c in columns if c["name"] == name)
            state[name] = {
                "kind": origin["kind"],
                "type": origin["type"],
                "note": origin["note"],
            }
        else:
            ptype = "text" if kind == "text_redact" else "generic"
            state[name] = {"kind": kind, "type": ptype, "note": ""}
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
    output_fn("可输入命令修改策略；直接回车或输入 done 进入确认执行。输入 help 查看命令。")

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
            ptype = policy.get("type", "generic")
            lines.append(
                f"  {col['index']:>3}. {col['name']}: "
                f"{_format_policy(kind, ptype)} — {KIND_DESC.get(kind, kind)}"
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
            kind = policy.get("kind", "keep")
            entry: dict[str, Any] = {"kind": kind}
            if kind in {"token", "text_redact", "auto"}:
                entry["type"] = policy.get("type", "generic")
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


def merge_config(
    cfg: dict[str, Any], overlay: dict[str, Any] | None
) -> dict[str, Any]:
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
    text = yaml.safe_dump(
        policy_overlay(states), allow_unicode=True, sort_keys=False
    )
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
        sheet_cfg["columns"] = _policy_columns({sheet_name: per_col})[sheet_name]
    return new_cfg


def mask_workbook(
    excel_path: str | Path,
    cfg: dict[str, Any],
    states: dict[str, dict[str, dict]] | None,
    out_path: str | Path,
    sheets: Any = None,
) -> dict[str, Any]:
    """Apply the chosen policies and write the masked workbook.

    The source workbook is never opened for writing; the result always goes to
    ``out_path`` and ``out_path == excel_path`` is rejected.
    """
    src = Path(excel_path)
    out = Path(out_path)
    if out.resolve() == src.resolve():
        raise ValueError("输出路径不能与输入文件相同（不会修改原文件）")
    sheet_names = resolve_sheets(src, sheets)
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
    policies_rows: list[dict[str, Any]] = []
    schema_rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}

    for sheet_name in sheet_names:
        df = read_excel_smart(src, sheet_name)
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
        for _, row in masker.schema_table(original).iterrows():
            schema_rows.append(
                {
                    "工作表": sheet_name,
                    "列名": row["列名"],
                    "原始类型": row["原始类型"],
                    "脱敏方式": row["脱敏方式"],
                    "语义": row["语义"],
                    "备注": row["备注"],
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

    def unique_sheet_name(name: str) -> str:
        candidate = name if name not in reserved and name not in used else f"{name}_脱敏"
        while candidate in used or candidate in reserved:
            candidate += "_1"
        used.add(candidate)
        return candidate

    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        for sheet_name in sheet_names:
            previews[sheet_name].to_excel(
                writer, sheet_name=unique_sheet_name(sheet_name), index=False
            )
        pd.DataFrame(policies_rows).to_excel(
            writer, sheet_name="脱敏策略", index=False
        )
        pd.DataFrame(schema_rows).to_excel(
            writer, sheet_name="脱敏后结构", index=False
        )

    return {
        "out": out,
        "sheets": {name: (len(m["preview"]), m["cols"]) for name, m in meta.items()},
        "policies": policies_rows,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_cfg(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在：{path}")
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="读取表头 → 自定义脱敏策略 → 确认后执行脱敏"
    )
    parser.add_argument("excel", help="输入 Excel 文件路径")
    parser.add_argument("--config", default="config.yaml", help="配置文件")
    parser.add_argument(
        "--sheets",
        default="all",
        help='要读取的工作表：all、名称或索引，逗号分隔（如 "明细A,明细B" 或 "0,1"）',
    )
    parser.add_argument(
        "--out",
        default=None,
        help="脱敏结果输出路径（默认：原文件同目录的 <文件名>_脱敏后.xlsx）",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="只读取并返回表头/列信息，不进入策略选择也不执行脱敏",
    )
    parser.add_argument(
        "--policy",
        default=None,
        help="加载脱敏策略覆盖 YAML（结构同 masking 配置）；可用于非交互复跑",
    )
    parser.add_argument(
        "--save-policy",
        default=None,
        help="交互选择并确认后，把所选策略另存为 YAML，供 --policy 复用",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    excel_path = Path(args.excel).expanduser()
    if not excel_path.exists():
        parser.error(f"Excel 不存在：{excel_path}")
    cfg_path = Path(args.config).expanduser()
    try:
        cfg = _load_cfg(cfg_path)
    except FileNotFoundError as exc:
        parser.error(str(exc))
    if args.policy:
        try:
            cfg = merge_config(cfg, load_policy_yaml(args.policy))
        except Exception as exc:  # noqa: BLE001
            parser.error(f"策略文件读取失败：{type(exc).__name__}: {exc}")

    try:
        sheet_infos = inspect_headers(excel_path, cfg, args.sheets)
    except Exception as exc:  # noqa: BLE001
        print(f"[error] 读取表头失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if not sheet_infos:
        print("[error] 没有读取到任何工作表", file=sys.stderr)
        return 1

    print("已读取表头：")
    for info in sheet_infos:
        print(f"  - {info['sheet']}：{info['rows']} 行 × {info['cols']} 列")

    if args.inspect:
        print()
        print_header_tables(sheet_infos)
        return 0

    states = select_policies_interactive(sheet_infos)
    if states is None:
        return 0
    if not confirm_execution(sheet_infos, states):
        return 0
    if args.save_policy:
        saved = save_policy_yaml(args.save_policy, states)
        print(f"[ok] 已保存策略：{saved}")

    out_path = (
        Path(args.out).expanduser()
        if args.out
        else excel_path.with_name(f"{excel_path.stem}_脱敏后.xlsx")
    )
    if out_path.resolve() == excel_path.resolve():
        print("[error] 输出路径不能与输入文件相同（不会修改原文件）", file=sys.stderr)
        return 1
    try:
        result = mask_workbook(
            excel_path, cfg, states, out_path, sheets=args.sheets
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[error] 脱敏执行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"\n[ok] 已生成脱敏文件：{result['out']}")
    for sheet_name, (rows, cols) in result["sheets"].items():
        print(f"  - {sheet_name}：{rows} 行 × {cols} 列")
    print("     另含两个工作表：脱敏策略、脱敏后结构")
    print("说明：本次仅本地脱敏预览，Token/日期平移为本次随机生成，未保存 vault。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
