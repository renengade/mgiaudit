"""Inspect a datamask vault or unmask a report workbook.

Usage:
    python vault_tool.py dump --vault output/vault.enc --key .keys/master.key
    python vault_tool.py unmask --vault output/vault.enc --key .keys/master.key \
        input.xlsx output.xlsx

The vault is AES-256-GCM encrypted; decrypted output is sensitive.  Output
files are written with mode 0600.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from masker import TOKEN_RE, load_vault


def token_map(vault: dict[str, Any]) -> dict[str, str]:
    """Collect token -> original mappings from either vault layout."""
    mapping: dict[str, str] = {}
    top = vault.get("tokens")
    if isinstance(top, dict):
        for token, info in top.items():
            if isinstance(info, dict) and info.get("original") is not None:
                mapping[token] = str(info["original"])
    for sheet in (vault.get("sheets") or {}).values():
        if not isinstance(sheet, dict):
            continue
        for token, info in (sheet.get("tokens") or {}).items():
            if isinstance(info, dict) and info.get("original") is not None:
                mapping[token] = str(info["original"])
    return mapping


def unmask_workbook(
    input_path: str | Path,
    output_path: str | Path,
    key_path: str | Path,
    vault_path: str | Path,
) -> int:
    key = Path(key_path).read_bytes()
    vault = load_vault(vault_path, key)
    mapping = token_map(vault)
    pattern = TOKEN_RE
    wb = load_workbook(input_path)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and "⟦T:" in cell.value:
                    cell.value = pattern.sub(
                        lambda m: mapping.get(m.group(0), m.group(0)),
                        cell.value,
                    )
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    try:
        os.chmod(output_path, 0o600)
    except OSError:
        pass
    return len(mapping)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="datamask vault 工具")
    sub = parser.add_subparsers(dest="command", required=True)

    dump = sub.add_parser("dump", help="解密 vault 为 JSON")
    dump.add_argument("--vault", required=True)
    dump.add_argument("--key", required=True)
    dump.add_argument("--out", default=None)

    unmask = sub.add_parser("unmask", help="把报告中的 Token 还原为原值")
    unmask.add_argument("--vault", required=True)
    unmask.add_argument("--key", required=True)
    unmask.add_argument("input")
    unmask.add_argument("output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        key = Path(args.key).read_bytes()
        vault = load_vault(args.vault, key)
        if args.command == "dump":
            text = json.dumps(vault, ensure_ascii=False, indent=2)
            if args.out:
                out = Path(args.out)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text, encoding="utf-8")
                try:
                    os.chmod(out, 0o600)
                except OSError:
                    pass
                print(f"[ok] 已写出 {out}")
            else:
                print(text)
            return 0

        count = unmask_workbook(args.input, args.output, args.key, args.vault)
        print(f"[ok] 已还原 {count} 个 Token 映射到 {args.output}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
