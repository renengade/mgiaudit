"""Inspect a datamask vault or unmask a report workbook.

Usage:
    python vault_tool.py dump --vault output/vault.enc --key .keys/master.key
    python vault_tool.py unmask --vault output/vault.enc --key .keys/master.key \
        --dry-run input.xlsx
    python vault_tool.py unmask --vault output/vault.enc --key .keys/master.key \
        --columns 姓名,手机号 input.xlsx output.xlsx

The vault is AES-256-GCM encrypted; decrypted output is sensitive.  Output
files are written with mode 0600.  Restore actions append an audit event.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from datamask.masker import TOKEN_RE, load_vault


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _append_audit(log_path: str | Path | None, event: dict[str, Any]) -> None:
    if not log_path:
        return
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, default=str) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def token_entries(vault: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Collect token -> {original, field, sheet} from either vault layout."""
    entries: dict[str, dict[str, Any]] = {}
    top = vault.get("tokens")
    if isinstance(top, dict):
        for token, info in top.items():
            if isinstance(info, dict) and info.get("original") is not None:
                entries[token] = {
                    "original": str(info["original"]),
                    "field": str(info.get("field", "")),
                    "sheet": "",
                }
    for sheet_name, sheet in (vault.get("sheets") or {}).items():
        if not isinstance(sheet, dict):
            continue
        for token, info in (sheet.get("tokens") or {}).items():
            if isinstance(info, dict) and info.get("original") is not None:
                entries[token] = {
                    "original": str(info["original"]),
                    "field": str(info.get("field", "")),
                    "sheet": str(sheet_name),
                }
    return entries


def token_map(vault: dict[str, Any]) -> dict[str, str]:
    return {tok: info["original"] for tok, info in token_entries(vault).items()}


def unmask_workbook(
    input_path: str | Path,
    output_path: str | Path | None,
    key_path: str | Path,
    vault_path: str | Path,
    columns: list[str] | set[str] | None = None,
    dry_run: bool = False,
    expected_sha256: str | None = None,
    audit_log: str | Path | None = None,
) -> dict[str, Any]:
    input_path = Path(input_path)
    input_hash = _sha256_file(input_path)
    if expected_sha256 and input_hash.lower() != expected_sha256.lower():
        raise ValueError(
            f"输入文件 SHA-256 不匹配：实际 {input_hash}，期望 {expected_sha256}"
        )

    key = Path(key_path).read_bytes()
    vault = load_vault(vault_path, key)
    entries = token_entries(vault)
    column_filter = {str(c) for c in columns} if columns else None
    if column_filter:
        entries = {
            tok: info
            for tok, info in entries.items()
            if info.get("field") in column_filter
        }
    mapping = {tok: info["original"] for tok, info in entries.items()}
    pattern = TOKEN_RE
    replaced = 0

    wb = load_workbook(input_path)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and "⟦T:" in cell.value:

                    def repl(match: Any) -> str:
                        nonlocal replaced
                        token = match.group(0)
                        if token in mapping:
                            replaced += 1
                            return mapping[token]
                        return token

                    cell.value = pattern.sub(repl, cell.value)

    output_hash = ""
    if not dry_run:
        if output_path is None:
            raise ValueError("非 dry-run 模式必须指定输出路径")
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(output_path)
        try:
            os.chmod(output_path, 0o600)
        except OSError:
            pass
        output_hash = _sha256_file(output_path)

    event = {
        "event": "restore_dry_run" if dry_run else "restore",
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "user": os.environ.get("USER") or os.environ.get("USERNAME", ""),
        "dataset_id": vault.get("dataset_id", ""),
        "policy_version": vault.get("policy_version", ""),
        "vault_source_sha256": vault.get("source_sha256", ""),
        "input": str(input_path),
        "input_sha256": input_hash,
        "output": str(output_path) if output_path else None,
        "output_sha256": output_hash,
        "columns": sorted(column_filter) if column_filter else None,
        "mapped_tokens": len(mapping),
        "replaced_tokens": replaced,
        "dry_run": bool(dry_run),
    }
    _append_audit(audit_log, event)
    return {
        "mapped_tokens": len(mapping),
        "replaced_tokens": replaced,
        "dry_run": bool(dry_run),
        "output": str(output_path) if output_path and not dry_run else None,
        "output_sha256": output_hash,
        "columns": sorted(column_filter) if column_filter else None,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="datamask vault", description="datamask vault 工具")
    sub = parser.add_subparsers(dest="command", required=True)

    dump = sub.add_parser("dump", help="解密 vault 为 JSON")
    dump.add_argument("--vault", required=True)
    dump.add_argument("--key", required=True)
    dump.add_argument("--out", default=None)
    dump.add_argument("--audit-log", default=None)

    unmask = sub.add_parser("unmask", help="把报告中的 Token 还原为原值")
    unmask.add_argument("--vault", required=True)
    unmask.add_argument("--key", required=True)
    unmask.add_argument("--columns", default=None, help="只还原指定列，逗号分隔")
    unmask.add_argument("--dry-run", action="store_true", help="只统计，不写输出")
    unmask.add_argument("--expected-sha256", default=None, help="校验输入文件哈希")
    unmask.add_argument("--audit-log", default=None)
    unmask.add_argument("input")
    unmask.add_argument("output", nargs="?")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "dump":
            key = Path(args.key).read_bytes()
            vault = load_vault(args.vault, key)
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
            _append_audit(
                args.audit_log,
                {
                    "event": "vault_dump",
                    "timestamp": datetime.now().isoformat(timespec="seconds"),
                    "user": os.environ.get("USER") or os.environ.get("USERNAME", ""),
                    "vault": str(args.vault),
                    "dataset_id": vault.get("dataset_id", ""),
                    "policy_version": vault.get("policy_version", ""),
                },
            )
            return 0

        columns = (
            [c.strip() for c in args.columns.split(",") if c.strip()]
            if args.columns
            else None
        )
        stats = unmask_workbook(
            args.input,
            args.output,
            args.key,
            args.vault,
            columns=columns,
            dry_run=args.dry_run,
            expected_sha256=args.expected_sha256,
            audit_log=args.audit_log,
        )
        if args.dry_run:
            print(
                f"[ok] dry-run：将还原 {stats['replaced_tokens']} 处 Token"
                f"（映射 {stats['mapped_tokens']} 个，未写输出）"
            )
        else:
            print(
                f"[ok] 已还原 {stats['replaced_tokens']} 处 Token"
                f"（映射 {stats['mapped_tokens']} 个）到 {stats['output']}"
            )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
