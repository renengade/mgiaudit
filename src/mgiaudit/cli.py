"""Unified `mgiaudit` command line entry point.

Usage:
    mgiaudit analyze data/demo.xlsx --mock
    mgiaudit analyze data/demo.xlsx --llm-mode direct --mock
    mgiaudit dry-run data/demo.xlsx
    mgiaudit inspect data/demo.xlsx
    mgiaudit mask data/demo.xlsx --policy policy.yaml
    mgiaudit interactive data/demo.xlsx
    mgiaudit selftest
    mgiaudit sample
    mgiaudit vault dump --vault output/vault.enc --key .keys/master.key
    mgiaudit vault unmask --vault output/vault.enc --key .keys/master.key in.xlsx out.xlsx
"""

from __future__ import annotations

import argparse
import sys

from mgiaudit import __version__ as VERSION
from mgiaudit.paths import REPO_ROOT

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
    "update",
    "selftest",
    "test",
    "sample",
    "vault",
    "version",
    "help",
}


def _top_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mgiaudit",
        description="mgiaudit：本地脱敏 + 云端 LLM 规划 + 本地真实数据计算",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "子命令：\n"
            "  analyze      完整分析（可加 --dry-run）\n"
            "  dry-run      只做脱敏策略/风险/画像预检\n"
            "  inspect      只读表头与自动识别策略\n"
            "  mask         按配置/策略参数脱敏并另存副本\n"
            "  interactive  交互式选择策略、确认后脱敏\n"
            "  web          启动本地 Web 工作台（浏览器访问）\n"
            "  update       更新本地源码与依赖（git pull + uv sync + npm）\n"
            "  selftest     离线端到端自检\n"
            "  test         脱敏前后分析一致性测试（销售/成本/费用）\n"
            "  sample       生成演示工作簿\n"
            "  vault        vault dump / unmask\n"
            "  version      显示版本\n\n"
            "示例：\n"
            "  mgiaudit analyze data/demo.xlsx --mock\n"
            "  mgiaudit analyze data/demo.xlsx --llm-mode direct --mock\n"
            "  mgiaudit dry-run data/demo.xlsx\n"
            "  mgiaudit inspect data/demo.xlsx\n"
            "  mgiaudit mask data/demo.xlsx --policy policy.yaml\n"
            "  mgiaudit web                启动本地 Web 工作台（默认自动打开浏览器）\n"
            "  mgiaudit update             更新本地源码与依赖\n"
            "  ./mgiaudit-desktop          启动本地桌面版（浏览器访问）\n"
            "  mgiaudit vault dump --vault output/vault.enc --key .keys/master.key\n"
            "  mgiaudit selftest\n"
            "\n各子命令的完整参数请运行：mgiaudit <子命令> --help"
        ),
    )
    parser.add_argument("command", nargs="?", help="子命令")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser


def _web_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mgiaudit web",
        description="启动本地 Web 工作台（后台守护进程 + 浏览器访问）",
    )
    parser.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1）")
    parser.add_argument(
        "--port", type=int, default=None, help="监听端口（默认自动选择空闲端口）"
    )
    parser.add_argument(
        "--config", default=None, help="配置文件路径（默认 config.yaml）"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="启动后不自动打开浏览器"
    )
    parser.add_argument(
        "--foreground", action="store_true", help="在前台运行服务（Ctrl+C 退出）"
    )
    parser.add_argument("--quit", action="store_true", help="停止后台 Web 服务")
    return parser


def _can_open_browser() -> bool:
    import os

    return bool(
        os.name == "nt"
        or sys.platform == "darwin"
        or os.environ.get("DISPLAY")
        or os.environ.get("WAYLAND_DISPLAY")
        or os.environ.get("WSL_INTEROP")
        or os.environ.get("WSL_DISTRO_NAME")
    )


def _web_main(argv: list[str]) -> int:
    args = _web_parser().parse_args(argv)
    from mgiaudit.desktop import app as desktop_app

    if args.quit:
        stopped = desktop_app.request_shutdown()
        print(
            "[mgiaudit] 后台 Web 服务已停止。"
            if stopped
            else "[mgiaudit] 后台 Web 服务未运行。"
        )
        return 0
    if args.foreground:
        app_args = ["--foreground"]
        if args.host:
            app_args += ["--host", str(args.host)]
        if args.port is not None:
            app_args += ["--port", str(args.port)]
        if args.config:
            app_args += ["--config", str(args.config)]
        return int(desktop_app.main(app_args) or 0)
    try:
        info = desktop_app.ensure_daemon(
            config_path=args.config,
            host=args.host,
            port=args.port,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    url = str(info.get("url") or "")
    print(f"[mgiaudit] 本地 Web 工作台：{url}", flush=True)
    if not args.no_browser and _can_open_browser():
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass
    print("[mgiaudit] 停止服务：mgiaudit web --quit", flush=True)
    return 0


def _sample_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mgiaudit sample", description="生成演示工作簿"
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
            from mgiaudit.main import main as legacy_main

            return legacy_main(["--mode", argv[1], "--help"])
        if len(argv) > 1 and argv[1] == "vault":
            from mgiaudit.vault_tool import main as vault_main

            return vault_main(["--help"])
        if len(argv) > 1 and argv[1] == "web":
            _web_parser().print_help()
            return 0
        if len(argv) > 1 and argv[1] == "update":
            print(
                "用法：mgiaudit update\n"
                "在本地 git 源码目录执行 git pull --ff-only、uv sync --extra dev 和 sdk-bridge npm 更新，"
                "并自动重启正在运行的本地 Web 服务。"
            )
            return 0
        _top_parser().print_help()
        return 0

    command = argv[0]
    rest = argv[1:]

    if command in ANALYZE_LIKE:
        from mgiaudit.main import main as legacy_main

        mode = "analyze" if command in {"analyze", "dry-run"} else command
        extra = ["--mode", mode]
        if command == "dry-run":
            extra.append("--dry-run")
        return legacy_main([*extra, *rest])

    if command == "vault":
        from mgiaudit.vault_tool import main as vault_main

        return vault_main(rest)

    if command == "web":
        return _web_main(rest)

    if command == "update":
        if rest and rest[0] in {"-h", "--help"}:
            print(
                "用法：mgiaudit update\n"
                "在本地 git 源码目录执行 git pull --ff-only、uv sync --extra dev 和 sdk-bridge npm 更新，"
                "并自动重启正在运行的本地 Web 服务。"
            )
            return 0
        from mgiaudit.update import update_repo

        return update_repo()

    if command == "selftest":
        from mgiaudit.selftest import main as selftest_main

        selftest_main()
        return 0

    if command == "test":
        if rest and rest[0] in {"-h", "--help"}:
            print(
                "用法：mgiaudit test\n运行 tests/masking_consistency.py 的三类业务数据一致性测试。"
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
        from mgiaudit.sample_data import main as sample_main

        path = sample_main(out=ns.out, n=ns.n, seed=ns.seed)
        print(f"已生成：{path}")
        return 0

    if command == "version":
        print(f"mgiaudit {VERSION}")
        return 0

    # Backward-friendly shorthand: `mgiaudit file.xlsx --mock` == analyze.
    if not command.startswith("-"):
        from mgiaudit.main import main as legacy_main

        return legacy_main(["--mode", "analyze", *argv])

    parser = _top_parser()
    parser.error(f"未知命令：{command}")


if __name__ == "__main__":
    raise SystemExit(main())
