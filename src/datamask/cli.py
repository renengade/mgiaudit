"""Unified `datamask` command line entry point.

Usage:
    datamask analyze data/demo.xlsx --mock
    datamask analyze data/demo.xlsx --llm-mode direct --mock
    datamask dry-run data/demo.xlsx
    datamask inspect data/demo.xlsx
    datamask mask data/demo.xlsx --policy policy.yaml
    datamask interactive data/demo.xlsx
    datamask web                  # 启动网页版工作台并自动打开浏览器（后台运行）
    datamask web --stop
    datamask selftest
    datamask sample
    datamask vault dump --vault output/vault.enc --key .keys/master.key
    datamask vault unmask --vault output/vault.enc --key .keys/master.key in.xlsx out.xlsx
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from datamask import __version__ as VERSION
from datamask.paths import REPO_ROOT

ANALYZE_LIKE = {
    "analyze": "完整分析：脱敏 → LLM 规划/直出 → 本地执行/还原 → 报告",
    "dry-run": "只做脱敏策略/风险/画像预检，不调用 LLM、不写 vault",
    "inspect": "只读表头与自动识别策略",
    "mask": "按配置/策略参数脱敏并另存副本",
    "interactive": "交互式选择策略、确认后脱敏并保存策略",
}
COMMANDS = {
    *ANALYZE_LIKE,
    "web",
    "selftest",
    "test",
    "sample",
    "vault",
    "version",
    "help",
}


def _top_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datamask",
        description="datamask：本地脱敏 + 云端 LLM 规划 + 本地真实数据计算",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "子命令：\n"
            "  analyze      完整分析（可加 --dry-run）\n"
            "  dry-run      只做脱敏策略/风险/画像预检\n"
            "  inspect      只读表头与自动识别策略\n"
            "  mask         按配置/策略参数脱敏并另存副本\n"
            "  interactive  交互式选择策略、确认后脱敏\n"
            "  web          启动本地网页版脱敏工作台并自动打开浏览器（后台运行）\n"
            "  selftest     离线端到端自检\n"
            "  test         脱敏前后分析一致性测试（销售/成本/费用）\n"
            "  sample       生成演示工作簿\n"
            "  vault        vault dump / unmask\n"
            "  version      显示版本\n\n"
            "示例：\n"
            "  datamask analyze data/demo.xlsx --mock\n"
            "  datamask analyze data/demo.xlsx --llm-mode direct --mock\n"
            "  datamask dry-run data/demo.xlsx\n"
            "  datamask inspect data/demo.xlsx\n"
            "  datamask mask data/demo.xlsx --policy policy.yaml\n"
            "  datamask web                启动网页版工作台并打开浏览器\n"
            "  datamask web --stop         停止后台网页服务\n"
            "  datamask vault dump --vault output/vault.enc --key .keys/master.key\n"
            "  datamask selftest\n"
            "\n各子命令的完整参数请运行：datamask <子命令> --help"
        ),
    )
    parser.add_argument("command", nargs="?", help="子命令")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser


def _sample_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datamask sample", description="生成演示工作簿"
    )
    parser.add_argument(
        "--out",
        default=str(REPO_ROOT / "data" / "demo.xlsx"),
        help="输出路径（默认项目根 data/demo.xlsx）",
    )
    parser.add_argument("--n", type=int, default=180, help="每个 sheet 行数")
    parser.add_argument("--seed", type=int, default=42, help="随机种子")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        _top_parser().print_help()
        return 0

    if argv[0] in {"-h", "--help"}:
        _top_parser().print_help()
        return 0

    if argv[0] == "help":
        if len(argv) > 1 and argv[1] in ANALYZE_LIKE:
            from datamask.main import main as legacy_main

            return legacy_main(["--mode", argv[1], "--help"])
        if len(argv) > 1 and argv[1] == "vault":
            from datamask.vault_tool import main as vault_main

            return vault_main(["--help"])
        if len(argv) > 1 and argv[1] == "web":
            from datamask.web_launcher import main as web_main

            return web_main(["--help"])
        _top_parser().print_help()
        return 0

    command = argv[0]
    rest = argv[1:]

    if command in ANALYZE_LIKE:
        from datamask.main import main as legacy_main

        mode = "analyze" if command in {"analyze", "dry-run"} else command
        extra = ["--mode", mode]
        if command == "dry-run":
            extra.append("--dry-run")
        return legacy_main([*extra, *rest])

    if command == "web":
        from datamask.web_launcher import main as web_main

        return web_main(rest)

    if command == "vault":
        from datamask.vault_tool import main as vault_main

        return vault_main(rest)

    if command == "selftest":
        from datamask.selftest import main as selftest_main

        selftest_main()
        return 0

    if command == "test":
        if rest and rest[0] in {"-h", "--help"}:
            print(
                "用法：datamask test\n运行 tests/masking_consistency.py 的三类业务数据一致性测试。"
            )
            return 0
        tests_dir = REPO_ROOT / "tests"
        if not (tests_dir / "masking_consistency.py").exists():
            print(
                "test 子命令需要源码仓库（tests/masking_consistency.py）。",
                file=sys.stderr,
            )
            return 1
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from tests.masking_consistency import run_all  # noqa: E402

        run_all(tests_dir / "output")
        return 0

    if command == "sample":
        ns = _sample_parser().parse_args(rest)
        from datamask.sample_data import main as sample_main

        path = sample_main(out=ns.out, n=ns.n, seed=ns.seed)
        print(f"已生成：{path}")
        return 0

    if command == "version":
        print(f"datamask {VERSION}")
        return 0

    # Backward-friendly shorthand: `datamask file.xlsx --mock` == analyze.
    if not command.startswith("-"):
        from datamask.main import main as legacy_main

        return legacy_main(["--mode", "analyze", *argv])

    parser = _top_parser()
    parser.error(f"未知命令：{command}")


if __name__ == "__main__":
    raise SystemExit(main())
