"""Update a local (non-Docker) mgiaudit source installation."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from mgiaudit.paths import REPO_ROOT


def _run(cmd: list[str], cwd: Path | None = None) -> int:
    print("[mgiaudit] $ " + " ".join(cmd), flush=True)
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            check=False,
        ).returncode
    except OSError as exc:
        print(f"[error] 无法执行 {' '.join(cmd)}：{exc}", file=sys.stderr)
        return 127


def _quiet(cmd: list[str], cwd: Path | None = None) -> tuple[int, str]:
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return 127, str(exc)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def _restart_daemon_if_running() -> None:
    try:
        from mgiaudit.desktop import app as desktop_app
    except Exception:  # noqa: BLE001
        return
    try:
        if desktop_app.alive_daemon() is None:
            return
        print("[mgiaudit] 正在重启本地 Web 服务…", flush=True)
        desktop_app.request_shutdown()
        subprocess.run(
            [sys.executable, "-m", "mgiaudit.desktop.app", "--no-window"],
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 自动重启服务失败：{exc}", file=sys.stderr)


def update_repo(root: str | Path | None = None) -> int:
    root = Path(root or REPO_ROOT).expanduser().resolve()
    if not (root / "pyproject.toml").is_file():
        print(
            "[error] 当前安装不是源码目录，无法自动更新；请从 git 仓库安装。",
            file=sys.stderr,
        )
        return 1

    git = shutil.which("git")
    if not git:
        print("[error] 未找到 git，无法自动更新。", file=sys.stderr)
        return 1
    rc, _out = _quiet([git, "-C", str(root), "rev-parse", "--is-inside-work-tree"])
    if rc != 0:
        print(
            "[error] 当前目录不是 git 仓库，无法自动更新；请重新 git clone 安装。",
            file=sys.stderr,
        )
        return 1
    rc, status = _quiet(
        [git, "-C", str(root), "status", "--porcelain", "--untracked-files=no"]
    )
    if rc != 0:
        print(f"[error] git status 失败：{status.strip()}", file=sys.stderr)
        return 1
    if status.strip():
        print(
            "[error] 当前仓库有未提交的修改，已停止更新以免覆盖：\n" + status.rstrip(),
            file=sys.stderr,
        )
        return 1

    _rc, before = _quiet([git, "-C", str(root), "rev-parse", "--short", "HEAD"])
    if _run([git, "-C", str(root), "pull", "--ff-only"]) != 0:
        print("[error] git pull 失败，未完成更新。", file=sys.stderr)
        return 1
    _rc, after = _quiet([git, "-C", str(root), "rev-parse", "--short", "HEAD"])
    before, after = before.strip(), after.strip()
    if before and after and before == after:
        print(f"[mgiaudit] 代码已是最新（{after}）。")
    else:
        print(f"[mgiaudit] 代码已更新：{before or '?'} -> {after or '?'}。")

    uv = shutil.which("uv")
    if uv:
        if _run([uv, "sync", "--project", str(root), "--extra", "dev"]) != 0:
            print("[error] Python 依赖同步失败。", file=sys.stderr)
            return 1
    else:
        if _run([sys.executable, "-m", "pip", "install", "-e", str(root)]) != 0:
            print("[error] Python 依赖安装失败。", file=sys.stderr)
            return 1

    sdk_dir = root / "sdk-bridge"
    if (sdk_dir / "package.json").is_file():
        npm = shutil.which("npm")
        if not npm:
            print(
                "[error] 未找到 npm（需要 Node.js >= 22）；请先安装 Node.js。",
                file=sys.stderr,
            )
            return 1
        args = (
            [npm, "ci", "--omit=dev"]
            if (sdk_dir / "package-lock.json").is_file()
            else [npm, "install", "--omit=dev"]
        )
        if _run(args, cwd=sdk_dir) != 0:
            print("[error] Agent SDK 依赖更新失败。", file=sys.stderr)
            return 1

    _restart_daemon_if_running()
    print("[mgiaudit] 更新完成。运行 `mgiaudit web` 启动本地 Web 工作台。")
    return 0
