"""`datamask web`: start the local Streamlit workbench in the background.

`datamask web` is meant to be typed from any directory:

* if a managed server is already running, it just opens the page again;
* otherwise it starts Streamlit detached (survives closing the terminal), waits
  until the local health endpoint answers, opens the browser and returns to the
  shell prompt;
* `--stop` / `--status` manage the background server, `--foreground` keeps it
  attached for debugging.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from contextlib import suppress
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from datamask.paths import PACKAGE_DIR, REPO_ROOT

PROJECT_ROOT = REPO_ROOT  # config/output/.streamlit 所在的仓库根
APP_FILE = PACKAGE_DIR / "gui_app.py"
DEFAULT_PORT = 8501
PORT_SCAN_LIMIT = 50
HEALTH_PATH = "/_stcore/health"
START_TIMEOUT_SECONDS = 30.0


# ---------------------------------------------------------------------------
# Paths, health checks and process helpers
# ---------------------------------------------------------------------------


def _state_dir() -> Path:
    override = os.environ.get("DATAMASK_WEB_STATE_DIR")
    if override:
        return Path(override).expanduser()
    return PROJECT_ROOT / "output" / "web"


def _state_file() -> Path:
    return _state_dir() / "state.json"


def _log_file() -> Path:
    return _state_dir() / "server.log"


def _url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def _is_healthy(port: int, timeout: float = 0.8) -> bool:
    """Check the local Streamlit health endpoint without using any proxy."""
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("GET", HEALTH_PATH)
        response = connection.getresponse()
        body = response.read().strip()
        return response.status == 200 and body == b"ok"
    except OSError:
        return False
    finally:
        connection.close()


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # Allow rebinding a port with lingering TIME_WAIT connections after a
        # restart, while still failing if another process is listening on it.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _pick_port(preferred: int) -> int:
    for port in range(preferred, preferred + PORT_SCAN_LIMIT):
        if 1 <= port <= 65535 and _port_available(port):
            return port
    raise RuntimeError(
        f"从 {preferred} 开始连续 {PORT_SCAN_LIMIT} 个端口都不可用，请用 --port 指定其他端口。"
    )


def _read_state() -> dict[str, Any] | None:
    path = _state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        data["pid"] = int(data["pid"])
        data["port"] = int(data["port"])
    except (KeyError, TypeError, ValueError):
        return None
    if data["pid"] <= 0 or not (1 <= data["port"] <= 65535):
        return None
    return data


def _write_state(state: dict[str, Any]) -> None:
    directory = _state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / "state.json.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_state_file())


def _clear_state() -> None:
    try:
        _state_file().unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # A zombie still answers kill(pid, 0); treat it as stopped on Linux.
    stat = Path(f"/proc/{pid}/stat")
    try:
        text = stat.read_text(encoding="utf-8", errors="ignore")
        if text.rsplit(")", 1)[1].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def _is_our_server(pid: int) -> bool:
    """Best-effort guard against PID reuse before trusting/killing a PID."""
    if not _pid_alive(pid):
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if not cmdline.exists():
        return True
    try:
        text = cmdline.read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
    except OSError:
        return False
    low = text.lower()
    return "streamlit" in low and "gui_app.py" in low


def _running_state() -> dict[str, Any] | None:
    state = _read_state()
    if not state:
        return None
    if _is_our_server(state["pid"]) and _is_healthy(state["port"]):
        return state
    return None


def _streamlit_installed() -> bool:
    return importlib.util.find_spec("streamlit") is not None


def _install_hint() -> None:
    print("未找到 streamlit 依赖。请先在项目目录执行一次：", file=sys.stderr)
    print(f"  cd {PROJECT_ROOT} && uv sync", file=sys.stderr)


def _bind_address() -> str:
    value = os.environ.get("DATAMASK_WEB_ADDRESS", "").strip()
    return value or "127.0.0.1"


def _streamlit_cmd(port: int, *, headless: bool) -> list[str]:
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(APP_FILE),
        "--server.address",
        _bind_address(),
        "--server.port",
        str(port),
        "--server.headless",
        "true" if headless else "false",
        "--browser.gatherUsageStats",
        "false",
    ]


def _log_tail(path: Path, lines: int = 12) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8").lower()
    except OSError:
        return False


def _open_browser(url: str) -> bool:
    """Open the default browser; in WSL go through Windows' default browser."""
    if _is_wsl():
        cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
        if Path(cmd).exists():
            try:
                subprocess.Popen(
                    [cmd, "/c", "start", "", url],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
            except OSError:
                pass
    with suppress(Exception):  # browser launching must never crash the CLI
        if webbrowser.open(url, new=2):
            return True
    for opener in ("xdg-open", "open"):
        exe = shutil.which(opener)
        if exe:
            try:
                subprocess.Popen(
                    [exe, url],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return True
            except OSError:
                continue
    return False


def _terminate_process(pid: int, *, force: bool = False) -> None:
    sig = signal.SIGKILL if force and hasattr(signal, "SIGKILL") else signal.SIGTERM
    try:
        if os.name != "nt":
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _wait_stopped(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.1)
    return not _pid_alive(pid)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def start_background(port: int | None, *, open_browser: bool) -> int:
    running = _running_state()
    if running:
        if port is not None and port != running["port"]:
            print(
                f"datamask web 已在端口 {running['port']} 运行（{_url(running['port'])}）。"
                f"如需换端口，请先执行：datamask web --stop"
            )
            return 1
        url = _url(running["port"])
        print(f"datamask web 已在运行：{url}")
        if open_browser and not _open_browser(url):
            print(f"未能自动打开浏览器，请手动访问：{url}")
        return 0

    if not _streamlit_installed():
        _install_hint()
        return 1
    if not APP_FILE.exists():
        print(f"找不到界面文件：{APP_FILE}", file=sys.stderr)
        return 1

    # A stale state file must not block a fresh start.
    _clear_state()
    preferred = DEFAULT_PORT if port is None else port
    if not (1 <= preferred <= 65535):
        print(f"端口无效：{preferred}", file=sys.stderr)
        return 1
    try:
        actual_port = _pick_port(preferred)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    state_dir = _state_dir()
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = _log_file()
    with suppress(OSError):
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            old = log_path.with_suffix(".log.1")
            old.unlink(missing_ok=True)
            log_path.replace(old)
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    popen_kwargs: dict[str, Any] = {
        "cwd": str(PROJECT_ROOT),
        "stdin": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        ) | getattr(subprocess, "DETACHED_PROCESS", 0)
    else:
        popen_kwargs["start_new_session"] = True

    with log_path.open("ab") as log:
        try:
            proc = subprocess.Popen(
                _streamlit_cmd(actual_port, headless=True),
                stdout=log,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        except OSError as exc:
            print(f"启动 Streamlit 失败：{exc}", file=sys.stderr)
            return 1

    url = _url(actual_port)
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    healthy = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if _is_healthy(actual_port):
            healthy = True
            break
        time.sleep(0.25)

    if not healthy:
        if proc.poll() is None:
            _terminate_process(proc.pid)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                _terminate_process(proc.pid, force=True)
            reason = "启动超时"
        else:
            reason = f"服务进程提前退出（退出码 {proc.returncode}）"
        print(f"datamask web {reason}。日志：{log_path}", file=sys.stderr)
        tail = _log_tail(log_path)
        if tail:
            print("--- 最近日志 ---", file=sys.stderr)
            print(tail, file=sys.stderr)
        _clear_state()
        return 1

    _write_state(
        {
            "pid": proc.pid,
            "port": actual_port,
            "url": url,
            "log": str(log_path),
            "app": str(APP_FILE),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    )
    # The server intentionally outlives this short-lived CLI process. Tell the
    # Popen object not to warn about an un-waited child when it is collected;
    # this has no effect on the detached OS process.
    proc.returncode = 0
    print(f"datamask web 已启动：{url}")
    if actual_port != preferred:
        print(f"（端口 {preferred} 已被占用，自动改用 {actual_port}）")
    print(f"日志：{log_path}")
    print("后台运行中，关闭终端不会影响网页；停止请执行：datamask web --stop")
    if open_browser and not _open_browser(url):
        print(f"未能自动打开浏览器，请手动访问：{url}")
    return 0


def run_foreground(port: int | None, *, open_browser: bool) -> int:
    if not _streamlit_installed():
        _install_hint()
        return 1
    if not APP_FILE.exists():
        print(f"找不到界面文件：{APP_FILE}", file=sys.stderr)
        return 1
    preferred = DEFAULT_PORT if port is None else port
    try:
        actual_port = _pick_port(preferred)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    url = _url(actual_port)
    print(f"datamask web 前台运行：{url}（按 Ctrl+C 停止）")
    try:
        proc = subprocess.Popen(
            _streamlit_cmd(actual_port, headless=True), cwd=PROJECT_ROOT
        )
    except OSError as exc:
        print(f"启动 Streamlit 失败：{exc}", file=sys.stderr)
        return 1

    opened = False
    terminated = {"flag": False}
    previous_sigterm = None
    if hasattr(signal, "SIGTERM"):
        previous_sigterm = signal.getsignal(signal.SIGTERM)

        def _handle_sigterm(signum: int, frame: object) -> None:
            terminated["flag"] = True
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        while proc.poll() is None:
            if not opened and open_browser and _is_healthy(actual_port):
                opened = True
                if not _open_browser(url):
                    print(f"未能自动打开浏览器，请手动访问：{url}")
            time.sleep(0.25)
    except KeyboardInterrupt:
        _terminate_process(proc.pid)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _terminate_process(proc.pid, force=True)
        print("\n已停止 datamask web。")
        return 0 if terminated["flag"] else 130
    finally:
        if previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)
    return int(proc.returncode or 0)


def stop_background() -> int:
    state = _read_state()
    if not state:
        print("datamask web 没有在运行。")
        return 0
    pid = state["pid"]
    if not _is_our_server(pid):
        _clear_state()
        print("没有发现运行中的 datamask web 服务（已清理过期记录）。")
        return 0
    _terminate_process(pid)
    if not _wait_stopped(pid):
        _terminate_process(pid, force=True)
        _wait_stopped(pid, timeout=2.0)
    _clear_state()
    print("datamask web 已停止。")
    return 0


def show_status() -> int:
    state = _running_state()
    if not state:
        _clear_state()
        print("datamask web 未在运行。启动：datamask web")
        return 1
    print(f"datamask web 正在运行：{_url(state['port'])}")
    print(f"日志：{state.get('log', _log_file())}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="datamask web",
        description="启动本地网页版脱敏工作台并自动打开浏览器（后台运行，关闭终端不影响）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  datamask web                启动并打开页面；已运行则直接打开\n"
            "  datamask web --no-browser   只启动/复用服务，不打开浏览器\n"
            "  datamask web --status       查看状态\n"
            "  datamask web --stop         停止后台服务\n"
            "  datamask web --foreground   前台运行（调试用，Ctrl+C 停止）"
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stop", action="store_true", help="停止后台服务")
    mode.add_argument("--status", action="store_true", help="查看后台服务状态")
    mode.add_argument(
        "--foreground",
        action="store_true",
        help="前台运行，不写入后台状态（终端关闭即停止）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help=f"监听端口（默认 {DEFAULT_PORT}；被占用时自动尝试后续端口）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="不自动打开浏览器，只启动或复用服务",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.stop:
        return stop_background()
    if args.status:
        return show_status()
    open_browser = not args.no_browser
    if args.foreground:
        return run_foreground(args.port, open_browser=open_browser)
    return start_background(args.port, open_browser=open_browser)


if __name__ == "__main__":
    raise SystemExit(main())
