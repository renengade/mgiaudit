"""CLI entry point (single entry for inspect / mask / interactive / analyze).

Usage:
    uv run python main.py data/demo.xlsx --mock
    uv run python main.py data/demo.xlsx --sheets "明细A" --mock
    uv run python main.py data/demo.xlsx --mode inspect
    uv run python main.py data/demo.xlsx --mode mask --policy policy.yaml
    uv run python main.py data/demo.xlsx --mode interactive
    OPENAI_API_KEY=... uv run python main.py data/demo.xlsx \
        --question "分析当前工作表的关键规律和异常"
"""

from __future__ import annotations

import argparse
import datetime as _dt
import sys
import tempfile
from pathlib import Path

import yaml

from mgiaudit.agent import analyze
from mgiaudit.llm_client import LLMError, build_llm
from mgiaudit.paths import REPO_ROOT
from mgiaudit.mask_flow import (
    confirm_execution,
    convert_xls_to_xlsx,
    inspect_headers,
    load_policy_yaml,
    mask_workbook,
    merge_config,
    print_header_tables,
    save_policy_yaml,
    select_policies_interactive,
)


def _mask_output_path(excel_path: Path, out: str | None) -> Path:
    return Path(out) if out else excel_path.with_name(f"{excel_path.stem}_masked.xlsx")


def _run_mask(
    excel_path: Path,
    cfg: dict,
    states: dict | None,
    args: argparse.Namespace,
) -> int:
    mask_out = _mask_output_path(excel_path, args.out)
    try:
        result = mask_workbook(excel_path, cfg, states, mask_out, sheets=args.sheets)
    except Exception as exc:  # noqa: BLE001
        print(
            f"[error] 脱敏执行失败：{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    print(f"\n[ok] 已生成脱敏副本：{result['out']}")
    for sheet_name, (rows, cols) in result["sheets"].items():
        print(f"  - {sheet_name}：{rows} 行 × {cols} 列")
    print("说明：原文件未被修改；Token/日期平移为本次随机生成，未保存 vault。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mgiaudit",
        description="mgiaudit：Excel 本地脱敏 + 云端 LLM 规划 + 本地真实数据计算",
    )
    parser.add_argument("excel", help="输入 Excel 文件路径")
    parser.add_argument("--config", default="config.yaml", help="配置文件")
    parser.add_argument(
        "--sheets",
        default="all",
        help='要分析的工作表：all、名称或索引，逗号分隔（如 "明细A,明细B" 或 "0,1"）',
    )
    parser.add_argument(
        "--question",
        default="请分析当前工作表的数据：找出关键规律、异常和风险点，并给出可执行建议。",
    )
    parser.add_argument("--out", default=None, help="报告/脱敏副本路径（见 --mode）")
    parser.add_argument("--vault", default=None, help="加密 vault 路径")
    parser.add_argument("--key-file", default=None, help="AES 主密钥路径")
    parser.add_argument(
        "--mock", action="store_true", help="使用离线 MockLLM（不调用云 API）"
    )
    parser.add_argument(
        "--llm-mode",
        choices=["code", "direct"],
        default=None,
        help="LLM 交互模式：code=LLM 写分析代码、本地在真实数据上执行（默认，精确）；"
        "direct=LLM 直接基于全部脱敏行数据给出结果，本地按 vault 规则还原（数值近似）",
    )
    parser.add_argument(
        "--write-back",
        action="store_true",
        help="复制原 Excel 并把结果作为新工作表追加进去",
    )
    parser.add_argument(
        "--show-prompt",
        action="store_true",
        help="打印每个工作表实际发送给云端的 plan/interpret 两段 prompt，便于审计",
    )
    parser.add_argument(
        "--no-strict",
        action="store_true",
        help="关闭硬编码数值检查（不推荐；仅在确实需要时使用）",
    )
    parser.add_argument(
        "--sandbox",
        choices=["auto", "bwrap", "none"],
        default=None,
        help="代码执行沙箱：auto（默认，优先 bubblewrap）/ bwrap（强制）/ none（仅调试）",
    )
    parser.add_argument(
        "--masked-report",
        action="store_true",
        help="报告中保留 Token，不还原姓名/手机号等原值（推荐在报告需外发时使用）",
    )
    parser.add_argument(
        "--mode",
        choices=["analyze", "inspect", "mask", "interactive"],
        default="analyze",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--policy",
        default=None,
        help="脱敏策略覆盖 YAML（改参数即可非交互执行；interactive 会自动生成）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只做脱敏策略/风险/画像预检，不调用 LLM、不写 vault",
    )
    parser.add_argument(
        "--include-hidden",
        action="store_true",
        help="包含隐藏工作表（默认跳过隐藏 sheet）",
    )
    parser.add_argument(
        "--sanitize",
        action="store_true",
        help="write-back 时清理副本中的批注/超链接/外部链接/隐藏表",
    )
    parser.add_argument(
        "--audit-log",
        default=None,
        help="追加审计 JSONL 路径（默认使用 config.yaml 的 audit.log_file）",
    )
    parser.add_argument(
        "--salt",
        default=None,
        help="复用指定 salt：同 salt 的多次运行 Token/日期平移一致，便于跨报告 join"
        "（默认每次运行随机；也可用环境变量 MASK_SALT）",
    )
    args = parser.parse_args(argv)

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        # CLI 安装在 PATH（如 ~/.local/bin/mgiaudit）后应可在任意目录运行：
        # 未显式指定 --config 且当前目录没有 config.yaml 时，回退到程序自带配置。
        bundled = REPO_ROOT / "config.yaml"
        if args.config == "config.yaml" and bundled.exists():
            cfg_path = bundled
        else:
            parser.error(f"配置文件不存在：{cfg_path}")
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if args.policy:
        policy_path = Path(args.policy)
        if not policy_path.exists():
            parser.error(f"策略文件不存在：{policy_path}")
        if args.mode == "interactive":
            parser.error(
                "--policy 用于非交互的 mask/analyze/inspect，不能与 interactive 同用"
            )
        try:
            cfg = merge_config(cfg, load_policy_yaml(policy_path))
        except Exception as exc:  # noqa: BLE001
            parser.error(f"策略文件读取失败：{type(exc).__name__}: {exc}")
    if args.no_strict:
        cfg.setdefault("execution", {})["strict_literals"] = False
    if args.llm_mode:
        cfg.setdefault("llm", {})["mode"] = args.llm_mode
    if args.sandbox:
        cfg.setdefault("execution", {})["sandbox"] = args.sandbox
    if args.masked_report:
        cfg.setdefault("report", {})["restore_tokens"] = False
    base_dir = cfg_path.resolve().parent

    audit_cfg = cfg.setdefault("audit", {})
    if args.audit_log:
        audit_cfg["log_file"] = str(Path(args.audit_log).resolve())
    elif audit_cfg.get("log_file") and not Path(audit_cfg["log_file"]).is_absolute():
        audit_cfg["log_file"] = str(base_dir / audit_cfg["log_file"])

    rules_cfg = cfg.get("rules") or {}
    module = rules_cfg.get("module")
    if module and not Path(module).is_absolute():
        rules_cfg["module"] = str(base_dir / module)
        cfg["rules"] = rules_cfg

    excel_path = Path(args.excel)
    if not excel_path.exists():
        parser.error(f"输入文件不存在：{excel_path}")

    if args.mode != "analyze" and args.dry_run:
        parser.error("--dry-run 仅用于 --mode analyze")

    if args.mode == "inspect":
        try:
            sheet_infos = inspect_headers(
                excel_path, cfg, args.sheets, include_hidden=args.include_hidden
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[error] 读取表头失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print("已读取表头：")
        for info in sheet_infos:
            print(f"  - {info['sheet']}：{info['rows']} 行 × {info['cols']} 列")
        print()
        print_header_tables(sheet_infos)
        return 0

    if args.mode == "mask":
        mask_input = excel_path
        suffix = mask_input.suffix.lower()
        if suffix in {".docx", ".doc", ".pdf"}:
            print(
                "[error] mask 命令暂不支持 Word/PDF；"
                "请在桌面版（./mgiaudit-desktop）中使用文档脱敏。",
                file=sys.stderr,
            )
            return 1
        if suffix == ".xls":
            try:
                converted = convert_xls_to_xlsx(mask_input.read_bytes())
            except Exception as exc:  # noqa: BLE001
                print(f"[error] 读取 .xls 失败：{exc}", file=sys.stderr)
                return 1
            tmp = Path(
                tempfile.NamedTemporaryFile(  # noqa: DTZ050 - 进程内短期使用
                    prefix="mgiaudit-xls-", suffix=".xlsx", delete=False
                ).name
            )
            tmp.write_bytes(converted)
            # 输出文件名仍按原 .xls 文件名推导，而不是临时文件名。
            if args.out is None:
                args.out = str(mask_input.with_name(f"{mask_input.stem}_masked.xlsx"))
            print(
                "[ok] 已将 .xls 转换为 .xlsx 处理（公式与部分格式不会保留）；"
                "输出为 .xlsx。"
            )
            try:
                return _run_mask(tmp, cfg, None, args)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        return _run_mask(mask_input, cfg, None, args)

    non_excel = excel_path.suffix.lower() in {".xls", ".doc", ".docx", ".pdf"}
    if non_excel and args.mode in {"interactive", "inspect"}:
        if excel_path.suffix.lower() in {".docx", ".doc", ".pdf"}:
            hint = "Word/PDF 请在桌面版（./mgiaudit-desktop）中使用文档脱敏。"
        else:
            hint = "请先另存为 .xlsx，或使用 mask / 桌面版。"
        print(
            f"[error] {args.mode} 暂不支持该文件类型；{hint}",
            file=sys.stderr,
        )
        return 1

    if args.mode == "interactive":
        try:
            sheet_infos = inspect_headers(
                excel_path, cfg, args.sheets, include_hidden=args.include_hidden
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[error] 读取表头失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print("已读取表头：")
        for info in sheet_infos:
            print(f"  - {info['sheet']}：{info['rows']} 行 × {info['cols']} 列")
        states = select_policies_interactive(sheet_infos)
        if states is None:
            return 0
        if not confirm_execution(sheet_infos, states):
            return 0
        mask_out = _mask_output_path(excel_path, args.out)
        policy_path = mask_out.with_name(f"{mask_out.stem}_policy.yaml")
        saved = save_policy_yaml(policy_path, states)
        print(f"[ok] 已保存策略：{saved}（可编辑后用 --policy 复用）")
        return _run_mask(excel_path, cfg, states, args)

    default_suffix = (
        "_dryrun.xlsx"
        if args.dry_run
        else ("_分析版.xlsx" if args.write_back else "_分析报告.xlsx")
    )
    out_path = (
        Path(args.out)
        if args.out
        else (base_dir / "output" / f"{excel_path.stem}{default_suffix}")
    )
    vault_path = (
        Path(args.vault)
        if args.vault
        else (base_dir / "output" / f"vault_{_dt.datetime.now():%Y%m%d_%H%M%S}.enc")
    )
    key_path = (
        Path(args.key_file) if args.key_file else base_dir / ".keys" / "master.key"
    )

    try:
        llm = None if args.dry_run else build_llm(cfg, mock=args.mock)
        result = analyze(
            excel_path=excel_path,
            question=args.question,
            cfg=cfg,
            llm=llm,
            sheets=args.sheets,
            out_path=out_path,
            vault_path=vault_path,
            key_path=key_path,
            write_back=args.write_back,
            dry_run=args.dry_run,
            include_hidden=args.include_hidden,
            sanitize=True if args.sanitize else None,
            reuse_salt=args.salt,
        )
    except (RuntimeError, ValueError, LLMError) as exc:
        print(f"\n[error] {exc}", file=sys.stderr)
        return 1

    print(f"\n[ok] 报告：{result['report']}")
    if result.get("vault"):
        print(f"[ok] 加密 vault：{result['vault']}")
    else:
        print("[ok] dry-run：未写 vault")
    if result.get("dry_run"):
        print(f"[ok] 风险等级：{result.get('risk_level', '')}")
    else:
        print(f"[ok] 已完成工作表：{', '.join(result['sheets'].keys())}")
    if result.get("skipped_hidden"):
        print(
            "[warn] 已跳过隐藏工作表："
            + ", ".join(result["skipped_hidden"])
            + "（如需分析请加 --include-hidden）"
        )
    if result.get("llm_mode") == "direct" and not result.get("dry_run"):
        print("[ok] 分析模式：LLM 直出（本地已按 vault 规则还原 Token/数值/日期）")
    if result.get("write_back_warning"):
        print(f"[warn] {result['write_back_warning']}")
    for error in result.get("errors", []):
        print(f"[warn] {error['工作表']} 分析失败：{error['错误']}")

    if args.show_prompt and not result.get("dry_run"):
        for sheet_name, info in result["sheets"].items():
            print(f"\n===== 发送给云端的 plan prompt：{sheet_name} =====")
            print(info["prompt"])
            print(f"\n===== 发送给云端的 interpret prompt：{sheet_name} =====")
            print(info.get("interp_prompt", ""))

    print("\n[结果预览]")
    if result["result"].empty:
        print("（无结果）")
    else:
        print(result["result"].head(10).to_string(index=False))

    if not result.get("dry_run"):
        print("\n[分析结论]")
        for sheet_name, narrative in result["narratives"].items():
            print(f"\n--- {sheet_name} ---")
            print(narrative)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
