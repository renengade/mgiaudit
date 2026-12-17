"""CLI entry point.

Usage:
    uv run python main.py data/demo.xlsx --mock
    uv run python main.py data/demo.xlsx --sheets "明细A" --mock
    OPENAI_API_KEY=... uv run python main.py data/demo.xlsx \
        --question "分析当前工作表的关键规律和异常"
"""

from __future__ import annotations

import argparse
import datetime as _dt
import sys
from pathlib import Path

import yaml

from agent import analyze
from llm_client import LLMError, build_llm
from mask_flow import (
    cfg_with_policies,
    confirm_execution,
    inspect_headers,
    load_policy_yaml,
    mask_workbook,
    merge_config,
    print_header_tables,
    save_policy_yaml,
    select_policies_interactive,
)


def _print_masked_result(result: dict) -> None:
    print(f"\n[ok] 已生成脱敏副本：{result['out']}")
    for sheet_name, (rows, cols) in result["sheets"].items():
        print(f"  - {sheet_name}：{rows} 行 × {cols} 列")
    print("     另含两个工作表：脱敏策略、脱敏后结构")
    print("说明：原文件未被修改；Token/日期平移为本次随机生成，未保存 vault。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="datamask：Excel 本地脱敏 + 云端 LLM 规划 + 本地真实数据计算"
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
    parser.add_argument("--out", default=None, help="输出报告路径")
    parser.add_argument("--vault", default=None, help="加密 vault 路径")
    parser.add_argument("--key-file", default=None, help="AES 主密钥路径")
    parser.add_argument(
        "--mock", action="store_true", help="使用离线 MockLLM（不调用云 API）"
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
        "--inspect",
        action="store_true",
        help="只读取并返回表头/列信息，不进入策略选择也不执行脱敏",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="先读取表头并交互选择每列脱敏策略，确认后再执行脱敏/分析",
    )
    parser.add_argument(
        "--mask-only",
        action="store_true",
        help="仅脱敏并另存副本，不调用 LLM；不加 --interactive 时直接按配置/--policy 参数执行",
    )
    parser.add_argument(
        "--policy",
        default=None,
        help="加载脱敏策略覆盖 YAML（结构同 masking 配置）；仅通过修改参数即可非交互执行",
    )
    parser.add_argument(
        "--save-policy",
        default=None,
        help="交互选择并确认后，把所选策略另存为 YAML，供 --policy 复用",
    )
    args = parser.parse_args(argv)
    if args.save_policy and not args.interactive:
        parser.error("--save-policy 需要配合 --interactive 使用")

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        parser.error(f"配置文件不存在：{cfg_path}")
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if args.policy:
        policy_path = Path(args.policy)
        if not policy_path.exists():
            parser.error(f"策略文件不存在：{policy_path}")
        try:
            cfg = merge_config(cfg, load_policy_yaml(policy_path))
        except Exception as exc:  # noqa: BLE001
            parser.error(f"策略文件读取失败：{type(exc).__name__}: {exc}")
    if args.no_strict:
        cfg.setdefault("execution", {})["strict_literals"] = False
    if args.sandbox:
        cfg.setdefault("execution", {})["sandbox"] = args.sandbox
    if args.masked_report:
        cfg.setdefault("report", {})["restore_tokens"] = False
    base_dir = cfg_path.resolve().parent

    rules_cfg = cfg.get("rules") or {}
    module = rules_cfg.get("module")
    if module and not Path(module).is_absolute():
        rules_cfg["module"] = str(base_dir / module)
        cfg["rules"] = rules_cfg

    excel_path = Path(args.excel)
    if not excel_path.exists():
        parser.error(f"Excel 不存在：{excel_path}")

    if args.inspect:
        try:
            sheet_infos = inspect_headers(excel_path, cfg, args.sheets)
        except Exception as exc:  # noqa: BLE001
            print(f"[error] 读取表头失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        print("已读取表头：")
        for info in sheet_infos:
            print(f"  - {info['sheet']}：{info['rows']} 行 × {info['cols']} 列")
        print()
        print_header_tables(sheet_infos)
        return 0

    if args.interactive:
        try:
            sheet_infos = inspect_headers(excel_path, cfg, args.sheets)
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
        if args.save_policy:
            saved = save_policy_yaml(args.save_policy, states)
            print(f"[ok] 已保存策略：{saved}")
        if args.mask_only:
            mask_out = (
                Path(args.out)
                if args.out
                else excel_path.with_name(f"{excel_path.stem}_脱敏后.xlsx")
            )
            try:
                result = mask_workbook(
                    excel_path, cfg, states, mask_out, sheets=args.sheets
                )
            except Exception as exc:  # noqa: BLE001
                print(
                    f"[error] 脱敏执行失败：{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                return 1
            _print_masked_result(result)
            return 0
        cfg = cfg_with_policies(cfg, states)
    elif args.mask_only:
        mask_out = (
            Path(args.out)
            if args.out
            else excel_path.with_name(f"{excel_path.stem}_脱敏后.xlsx")
        )
        try:
            result = mask_workbook(
                excel_path, cfg, None, mask_out, sheets=args.sheets
            )
        except Exception as exc:  # noqa: BLE001
            print(
                f"[error] 脱敏执行失败：{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
        _print_masked_result(result)
        return 0

    out_path = (
        Path(args.out)
        if args.out
        else (
            base_dir
            / "output"
            / (
                f"{excel_path.stem}_分析版.xlsx"
                if args.write_back
                else f"{excel_path.stem}_分析报告.xlsx"
            )
        )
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
        llm = build_llm(cfg, mock=args.mock)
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
        )
    except (RuntimeError, ValueError, LLMError) as exc:
        print(f"\n[error] {exc}", file=sys.stderr)
        return 1

    print(f"\n[ok] 报告：{result['report']}")
    print(f"[ok] 加密 vault：{result['vault']}")
    print(f"[ok] 已完成工作表：{', '.join(result['sheets'].keys())}")
    for error in result.get("errors", []):
        print(f"[warn] {error['工作表']} 分析失败：{error['错误']}")

    if args.show_prompt:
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

    print("\n[分析结论]")
    for sheet_name, narrative in result["narratives"].items():
        print(f"\n--- {sheet_name} ---")
        print(narrative)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
