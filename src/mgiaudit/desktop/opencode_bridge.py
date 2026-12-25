"""OpenCode server sidecar bridge for the mgiaudit agent backend.

The desktop daemon launches an isolated ``opencode serve`` process (its own
HOME/XDG dirs, config, SQLite store and password), configured with a dedicated
``mgiaudit`` primary agent whose only allowed tools are the mgiaudit MCP tools.
Requests and responses are proxied through this module so raw files never reach
the OpenCode agent or the cloud model.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from mgiaudit.wincompat import popen_session_kwargs, secure_fd

_LOCK = threading.RLock()
_RUNTIME: dict[str, Any] | None = None
_PASSWORD_RE = re.compile(r"server password\s+(\S+)")


class OpenCodeError(RuntimeError):
    pass


class OpenCodeSessionMissing(OpenCodeError):
    pass


AGENT_SYSTEM_PROMPT = """\
你是 mgiaudit 本地的隐私安全数据分析助手。所有原始文件由 mgiaudit 本地守护进程管理，
你无法直接读取宿主文件系统；你只能调用名称以 mgiaudit_ 开头的工具。

工作约束：
1. 需要查看数据时先调用 mgiaudit_list_datasets / mgiaudit_inspect_dataset，只依据工具返回的脱敏结构、样例与统计。
2. 需要计算、筛选、聚合时调用 mgiaudit_run_code，在本地数据上执行 pandas 代码（最终结果赋给 result；聚合包含“记录数”列）。
2.1 分析效率：简单总览/画像类任务请合并计算，尽量在 3–6 次工具调用内完成；一次 mgiaudit_run_code 尽量算出多个指标并汇总成一个结果表，不要对同一工作表反复 inspect 或为每个小指标单独 run_code。复杂任务再逐步展开。
3. 工具只返回脱敏/缩放后的结果预览；严禁编造原始值、列名或结论，也不要要求工具返回原值。
4. 所有文件读写与 bash 命令只能通过 mgiaudit_sandbox_list / mgiaudit_sandbox_read /
   mgiaudit_sandbox_write / mgiaudit_sandbox_bash 在本次会话的隔离沙盒工作区
   （/workspace）中完成；沙盒无网络、不可见宿主文件系统/密钥/原始上传，仅 /workspace
   与私有 /tmp 可写。不要尝试访问宿主机其他路径，也不要要求用户提供宿主路径。
   当你在沙盒中生成供用户使用的文件（统计结果表、报告、脚本等）时，调用
   mgiaudit_sandbox_export 将其导出到用户的工作区根目录，并在回答中告知导出文件名；
   导出只接受单个普通文件名，默认不覆盖已有文件。
5. 最终回答展示前会在本地按 vault 还原 Token；不要尝试猜测或反推原始值。
6. 必须遵守用户消息中提供的 Harness 约束（语言/风格/文件策略/引用依据/工作区规则/技能）。
"""

# mgiaudit integrates with the OpenCode v2 HTTP API and v2 configuration schema.
# We intentionally do not pin an upper version: upgrades follow `opencode`
# releases, and older v1 servers are rejected with an actionable error.
MIN_OPENCODE_MAJOR = 2


def parse_opencode_version(value: Any) -> int | None:
    """Return the semantic major version from strings like ``2.6.7``/``v2.6.7``."""
    text = str(value or "").strip().lstrip("vV")
    if not text:
        return None
    head = text.split(".", 1)[0].split("-", 1)[0].strip()
    return int(head) if head.isdigit() else None


def version_supported(value: Any, *, min_major: int = MIN_OPENCODE_MAJOR) -> bool:
    major = parse_opencode_version(value)
    return major is not None and major >= min_major


def _mcp_revision() -> str:
    """Fingerprint the local MCP tool catalog so the sidecar restarts when it changes."""
    from mgiaudit import __version__, mcp_server

    payload = json.dumps(
        {
            "version": __version__,
            "tools": mcp_server.TOOLS,
            "instructions": mcp_server.INSTRUCTIONS,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _base_dir() -> Path:
    from mgiaudit.desktop.settings import desktop_home

    path = desktop_home() / "opencode"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def find_opencode_binary() -> str:
    candidates: list[str] = []
    env = os.environ.get("MGIAUDIT_OPENCODE_BIN", "").strip()
    if env:
        candidates.append(env)
    which = shutil.which("opencode")
    if which:
        candidates.append(which)
    home = Path.home()
    candidates.append(str(home / ".opencode" / "bin" / "opencode"))
    candidates.append(str(home / ".opencode" / "bin" / "opencode.exe"))
    candidates.append(str(_project_root() / "opencode"))
    candidates.append(str(_project_root() / "opencode.exe"))
    for item in candidates:
        path = Path(item).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise OpenCodeError(
        "未找到 opencode 可执行文件。请安装 OpenCode CLI 或设置 MGIAUDIT_OPENCODE_BIN。"
    )


def _model_variants() -> list[dict[str, Any]]:
    return [
        {"id": effort, "body": {"reasoning_effort": effort}}
        for effort in ("minimal", "low", "medium", "high")
    ]


def build_config(
    llm_settings: dict[str, Any],
    daemon_url: str,
    *,
    python_exe: str | None = None,
) -> tuple[dict[str, Any], str]:
    base_url = (
        str(
            llm_settings.get("base_url") or "https://opencode.ai/inference/go/openai/v1"
        )
        .strip()
        .rstrip("/")
    )
    model = str(llm_settings.get("model") or "deepseek-v4.1-flash").strip()
    effort = str(llm_settings.get("reasoning_effort") or "").strip().lower()
    if effort not in {"minimal", "low", "medium", "high"}:
        effort = ""
    if not base_url:
        raise OpenCodeError("请先配置 LLM Base URL。")
    if not model:
        raise OpenCodeError("请先配置模型名称。")
    model_ref = f"mgiaudit/desktop#{effort}" if effort else "mgiaudit/desktop"
    python = python_exe or os.environ.get("MGIAUDIT_MCP_PYTHON") or _python_exe()
    root = str(_project_root())
    mcp_env = {
        "MGIAUDIT_DAEMON_URL": daemon_url,
        "MGIAUDIT_MCP_REVISION": _mcp_revision(),
        "PYTHONPATH": root
        + (
            os.pathsep + os.environ["PYTHONPATH"]
            if os.environ.get("PYTHONPATH")
            else ""
        ),
    }
    config: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "model": model_ref,
        "default_agent": "mgiaudit",
        "providers": {
            "mgiaudit": {
                "name": "mgiaudit",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": base_url,
                    "apiKey": "{env:MGIAUDIT_PROVIDER_KEY}",
                },
                "models": {
                    "desktop": {
                        "name": model,
                        "modelID": model,
                        "variants": _model_variants(),
                    }
                },
            }
        },
        "agents": {
            "mgiaudit": {
                "description": "mgiaudit privacy-safe data analyst (local masked tools only)",
                "mode": "primary",
                "model": model_ref,
                "system": AGENT_SYSTEM_PROMPT,
                "steps": 12,
                "permissions": [
                    {"action": "*", "resource": "*", "effect": "deny"},
                    {"action": "mgiaudit_*", "resource": "*", "effect": "allow"},
                ],
            }
        },
        "mcp": {
            "timeout": {
                "startup": 30000,
                "catalog": 30000,
                "execution": 180000,
            },
            "servers": {
                "mgiaudit": {
                    "type": "local",
                    "command": [python, "-m", "mgiaudit.mcp_server"],
                    "cwd": root,
                    "environment": mcp_env,
                    "codemode": False,
                    "protocol": "legacy",
                }
            },
        },
    }
    api_key = str(llm_settings.get("api_key") or "").strip()
    fingerprint = json.dumps(config, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(
        (fingerprint + "|" + hashlib.sha256(api_key.encode()).hexdigest()).encode()
    ).hexdigest()
    return config, digest


def _python_exe() -> str:
    import sys

    return sys.executable


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        secure_fd(fd, tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _auth_header(password: str) -> str:
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    return f"Basic {token}"


def _request(
    base: str,
    password: str,
    method: str,
    path: str,
    body: Any = None,
    *,
    timeout: float = 30.0,
) -> Any:
    url = base.rstrip("/") + path
    data = None
    headers = {"Authorization": _auth_header(password)}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(
            request, timeout=max(0.5, float(timeout))
        ) as response:
            raw = response.read()
            if not raw:
                return None
            text = raw.decode("utf-8", "replace")
            return json.loads(text) if text.strip() else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1200]
        if exc.code == 404:
            raise OpenCodeSessionMissing(f"OpenCode 404: {detail}") from exc
        raise OpenCodeError(f"OpenCode HTTP {exc.code}: {detail}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise TimeoutError("opencode request timed out") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise TimeoutError("opencode request timed out") from exc
        raise OpenCodeError(f"OpenCode 连接失败：{exc.reason}") from exc


def _server_info(base: str, password: str) -> dict[str, Any] | None:
    try:
        info = _request(base, password, "GET", "/api/info", timeout=2.0)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(info, dict) and info.get("version"):
        return info
    return None


def _healthy(base: str, password: str) -> bool:
    info = _server_info(base, password)
    return bool(info and version_supported(info.get("version")))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _terminate_pid(pid: int) -> None:
    if not _pid_alive(pid):
        return
    try:
        os.kill(pid, 15)
    except OSError:
        return
    deadline = time.time() + 4.0
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid):
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def ensure_server(llm_settings: dict[str, Any], daemon_url: str) -> dict[str, Any]:
    """Return a healthy isolated OpenCode server, starting/restarting as needed."""
    global _RUNTIME
    api_key = str(llm_settings.get("api_key") or "").strip()
    if not api_key:
        raise OpenCodeError(
            "请先在设置中配置 LLM API Key（离线 Mock 模式不会使用 OpenCode agent）。"
        )
    if not daemon_url:
        raise OpenCodeError("mgiaudit 本地服务地址不可用，无法启动 OpenCode 工具。")
    config, config_hash = build_config(llm_settings, daemon_url)
    with _LOCK:
        if (
            _RUNTIME
            and _RUNTIME.get("config_hash") == config_hash
            and _pid_alive(int(_RUNTIME.get("pid") or 0))
            and _healthy(
                str(_RUNTIME.get("base") or ""), str(_RUNTIME.get("password") or "")
            )
        ):
            return _RUNTIME
        base_dir = _base_dir()
        state_path = base_dir / "server.json"
        old = _RUNTIME or _read_state(state_path)
        old_pid = int(old.get("pid") or 0)
        if old_pid and not _RUNTIME:
            if old.get("config_hash") == config_hash and _pid_alive(old_pid):
                base = str(old.get("url") or "")
                password = str(old.get("password") or "")
                info = _server_info(base, password) if base and password else None
                if info and version_supported(info.get("version")):
                    _RUNTIME = {
                        "base": base,
                        "password": password,
                        "pid": old_pid,
                        "config_hash": config_hash,
                        "version": str(info.get("version") or ""),
                    }
                    return _RUNTIME
            _terminate_pid(old_pid)
        elif old_pid:
            _terminate_pid(old_pid)

        (base_dir / "config" / "opencode").mkdir(parents=True, exist_ok=True)
        for name in ("home", "data", "state", "cache", "work"):
            (base_dir / name).mkdir(parents=True, exist_ok=True)
        for path in (
            base_dir,
            base_dir / "config",
            base_dir / "config" / "opencode",
            base_dir / "home",
            base_dir / "data",
            base_dir / "state",
            base_dir / "cache",
            base_dir / "work",
        ):
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
        config_path = base_dir / "config" / "opencode" / "opencode.jsonc"
        _write_private(config_path, json.dumps(config, ensure_ascii=False, indent=2))
        binary = find_opencode_binary()
        port = _free_port()
        log_path = base_dir / "server.log"
        env = dict(os.environ)
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        env.pop("OPENCODE_SERVER_URL", None)
        env["HOME"] = str(base_dir / "home")
        env["XDG_CONFIG_HOME"] = str(base_dir / "config")
        env["XDG_DATA_HOME"] = str(base_dir / "data")
        env["XDG_STATE_HOME"] = str(base_dir / "state")
        env["XDG_CACHE_HOME"] = str(base_dir / "cache")
        env["MGIAUDIT_PROVIDER_KEY"] = api_key
        env["MGIAUDIT_DAEMON_URL"] = daemon_url
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(log_path, "ab")  # noqa: SIM115
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        try:
            proc = subprocess.Popen(
                [
                    binary,
                    "serve",
                    "--hostname",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=str(base_dir / "work"),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                **popen_session_kwargs(),
            )
        finally:
            log_handle.close()
        base = f"http://127.0.0.1:{port}"
        password = ""
        server_version = ""
        unsupported_version = ""
        deadline = time.time() + 20.0
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            matches = _PASSWORD_RE.findall(text)
            if matches:
                password = matches[-1]
                info = _server_info(base, password)
                if info is not None:
                    version = str(info.get("version") or "")
                    if version_supported(version):
                        server_version = version
                        break
                    unsupported_version = version or "unknown"
                    break
            time.sleep(0.15)
        if unsupported_version:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            raise OpenCodeError(
                f"OpenCode 版本 v{unsupported_version} 不受支持：mgiaudit 基于 OpenCode "
                f"v{MIN_OPENCODE_MAJOR}+ 的 HTTP/MCP API，请升级 `opencode` 后重试。"
            )
        if not password or not _healthy(base, password):
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError:
                tail = ""
            tail = _PASSWORD_RE.sub("server password [REDACTED]", tail)
            raise OpenCodeError(f"OpenCode server 启动失败：{tail.strip()}")
        _RUNTIME = {
            "base": base,
            "password": password,
            "pid": int(proc.pid),
            "config_hash": config_hash,
            "version": server_version,
        }
        _write_private(
            state_path,
            json.dumps(
                {
                    "pid": int(proc.pid),
                    "url": base,
                    "password": password,
                    "config_hash": config_hash,
                    "version": server_version,
                    "started_at": time.time(),
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        return _RUNTIME


def shutdown() -> None:
    global _RUNTIME
    with _LOCK:
        if _RUNTIME and _RUNTIME.get("pid"):
            _terminate_pid(int(_RUNTIME["pid"]))
        _RUNTIME = None
        state_path = _base_dir() / "server.json"
        try:
            state_path.unlink()
        except OSError:
            pass


def work_dir() -> Path:
    path = _base_dir() / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def delete_if_running(session_id: str) -> None:
    if not session_id:
        return
    runtime = _RUNTIME or _read_state(_base_dir() / "server.json")
    base = str(runtime.get("base") or runtime.get("url") or "")
    password = str(runtime.get("password") or "")
    if base and password and _healthy(base, password):
        delete_session(base, password, session_id)


def client(llm_settings: dict[str, Any], daemon_url: str) -> tuple[str, str]:
    runtime = ensure_server(llm_settings, daemon_url)
    return str(runtime["base"]), str(runtime["password"])


def create_session(
    base: str,
    password: str,
    *,
    directory: str,
    effort: str = "",
) -> str:
    model: dict[str, Any] = {"id": "desktop", "providerID": "mgiaudit"}
    if effort in {"minimal", "low", "medium", "high"}:
        model["variant"] = effort
    body = {
        "location": {"directory": directory},
        "agent": "mgiaudit",
        "model": model,
    }
    data = _request(base, password, "POST", "/api/session", body, timeout=30.0)
    sid = str(((data or {}).get("data") or {}).get("id") or "")
    if not sid:
        raise OpenCodeError("OpenCode 未返回会话 ID。")
    return sid


def get_session(base: str, password: str, session_id: str) -> dict[str, Any] | None:
    try:
        data = _request(
            base, password, "GET", f"/api/session/{session_id}", timeout=10.0
        )
    except OpenCodeSessionMissing:
        return None
    return ((data or {}).get("data") or {}) if isinstance(data, dict) else None


def delete_session(base: str, password: str, session_id: str) -> None:
    try:
        _request(base, password, "DELETE", f"/api/session/{session_id}", timeout=10.0)
    except Exception:  # noqa: BLE001
        pass


def send_prompt(base: str, password: str, session_id: str, text: str) -> str:
    data = _request(
        base,
        password,
        "POST",
        f"/api/session/{session_id}/prompt",
        {"text": text},
        timeout=30.0,
    )
    payload = (data or {}).get("data") if isinstance(data, dict) else None
    return str((payload or {}).get("id") or "")


def interrupt_session(base: str, password: str, session_id: str) -> None:
    try:
        _request(
            base,
            password,
            "POST",
            f"/api/session/{session_id}/interrupt",
            None,
            timeout=5.0,
        )
    except Exception:  # noqa: BLE001
        pass


def wait_session(
    base: str,
    password: str,
    session_id: str,
    *,
    timeout: float = 600.0,
    checkpoint: Callable[[], None] | None = None,
    on_progress: Callable[[str], None] | None = None,
    prompt_message_id: str = "",
) -> None:
    deadline = time.monotonic() + max(5.0, float(timeout))
    last_stage = ""
    next_probe = 0.0
    while True:
        if checkpoint is not None:
            checkpoint()
        if on_progress is not None and time.monotonic() >= next_probe:
            next_probe = time.monotonic() + 1.0
            try:
                live = fetch_messages(base, password, session_id)
                stage = describe_activity(live, prompt_message_id=prompt_message_id)
            except Exception:  # noqa: BLE001 - progress is best effort
                stage = ""
            if stage and stage != last_stage:
                last_stage = stage
                try:
                    on_progress(stage)
                except Exception:  # noqa: BLE001
                    pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            interrupt_session(base, password, session_id)
            raise OpenCodeError("OpenCode agent 执行超时，已停止当前会话。")
        try:
            _request(
                base,
                password,
                "POST",
                f"/api/experimental/session/{session_id}/wait",
                None,
                timeout=min(1.2, remaining),
            )
            return
        except TimeoutError:
            continue
        except OpenCodeError as exc:
            # 503 while idle/starting; retry until deadline, 404 is fatal.
            if "HTTP 404" in str(exc):
                raise OpenCodeSessionMissing(str(exc)) from exc
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def fetch_messages(base: str, password: str, session_id: str) -> list[dict[str, Any]]:
    data = _request(
        base,
        password,
        "GET",
        f"/api/session/{session_id}/message?limit=200&order=asc",
        timeout=30.0,
    )
    items = (data or {}).get("data") if isinstance(data, dict) else None
    return [item for item in items or [] if isinstance(item, dict)]


def _error_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("message", "error", "detail", "name"):
            if isinstance(value.get(key), str) and value[key]:
                return value[key]
        return json.dumps(value, ensure_ascii=False)[:600]
    return str(value or "")


_TRACE_TEXT_LIMIT = 3000
_TRACE_OUTPUT_LIMIT = 1800
_TRACE_INPUT_STRING_LIMIT = 800
_TRACE_MAX_PARTS = 60


def _clip_text(value: Any, limit: int) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _trim_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return _clip_text(value, _TRACE_INPUT_STRING_LIMIT)
    if isinstance(value, dict):
        return {
            str(key): _trim_json_value(item) for key, item in list(value.items())[:40]
        }
    if isinstance(value, list):
        return [_trim_json_value(item) for item in value[:40]]
    return value


def _clean_tool_name(raw: Any) -> str:
    text = str(raw or "")
    return "".join(
        ch for ch in text if ch.isprintable() and ch not in "\u2066\u2069\u200e\u200f"
    ).strip()


def _tool_output_text(state: dict[str, Any]) -> str:
    content = state.get("content")
    if isinstance(content, str):
        return _clip_text(content.strip(), _TRACE_OUTPUT_LIMIT)
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text") or "").strip()
                if text:
                    parts.append(text)
        return _clip_text("\n".join(parts), _TRACE_OUTPUT_LIMIT)
    return ""


def _turn_slice(
    messages: list[dict[str, Any]], prompt_message_id: str = ""
) -> list[dict[str, Any]]:
    start = 0
    if prompt_message_id:
        for index, message in enumerate(messages):
            if message.get("id") == prompt_message_id:
                start = index + 1
                break
    else:
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("type") == "user":
                start = index + 1
                break
    return messages[start:]


def _tool_input_hint(name: str, value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    lowered = name.lower()
    keys: list[str]
    if "bash" in lowered or "shell" in lowered:
        keys = ["command", "cmd"]
    elif "write" in lowered or "read" in lowered or "edit" in lowered:
        keys = ["path", "file"]
    elif "run_code" in lowered:
        keys = ["title", "sheet", "dataset_id", "code"]
    elif "inspect" in lowered or "list" in lowered:
        keys = ["dataset_id", "path", "sheet"]
    else:
        keys = ["command", "path", "query", "code", "dataset_id", "sheet"]
    for key in keys:
        if key not in value:
            continue
        raw = value.get(key)
        if raw is None:
            continue
        text = " ".join(str(raw).split())
        if text:
            return _clip_text(text, 64)
    return ""


def describe_activity(
    messages: list[dict[str, Any]], *, prompt_message_id: str = ""
) -> str:
    """One-line live activity summary for the current OpenCode turn."""
    last_part: dict[str, Any] | None = None
    for message in _turn_slice(messages, prompt_message_id):
        if str(message.get("type") or "") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict):
                last_part = part
    if last_part is None:
        return "OpenCode agent 正在处理请求…"
    ptype = str(last_part.get("type") or "")
    if ptype == "reasoning":
        thought = " ".join(str(last_part.get("text") or "").split())
        if thought:
            return "思考中：" + _clip_text(thought, 56)
        return "思考中…"
    if ptype == "tool":
        name = _clean_tool_name(last_part.get("name")) or "tool"
        state = (
            last_part.get("state") if isinstance(last_part.get("state"), dict) else {}
        )
        status = str(state.get("status") or "")
        hint = _tool_input_hint(name, state.get("input"))
        if status in {"completed"}:
            head = f"工具完成：{name}"
        elif status in {"error", "failed"}:
            head = f"工具失败：{name}"
        else:
            head = f"执行工具：{name}"
        return f"{head} · {hint}" if hint else head
    if ptype == "text":
        return "正在生成回答…"
    return "OpenCode agent 正在处理请求…"


def extract_turn(
    messages: list[dict[str, Any]], *, prompt_message_id: str = ""
) -> dict[str, Any]:
    """Extract text, tool calls, reasoning trace and errors after the prompt."""
    turn = _turn_slice(messages, prompt_message_id)
    texts: list[str] = []
    tools: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    errors: list[str] = []
    outcome = ""
    now_ms = int(time.time() * 1000)
    for message in turn:
        kind = str(message.get("type") or "")
        if kind == "idle":
            outcome = str(message.get("outcome") or "")
            continue
        if kind != "assistant":
            continue
        err = message.get("error")
        if err:
            errors.append(_error_text(err))
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = str(part.get("type") or "")
            if ptype == "text":
                text = str(part.get("text") or "").strip()
                if text:
                    texts.append(text)
            elif ptype == "reasoning":
                thought = str(part.get("text") or "").strip()
                if not thought or len(trace) >= _TRACE_MAX_PARTS:
                    continue
                timing = part.get("time") if isinstance(part.get("time"), dict) else {}
                created = timing.get("created")
                completed = timing.get("completed")
                created = int(created) if isinstance(created, (int, float)) else now_ms
                completed = (
                    int(completed) if isinstance(completed, (int, float)) else created
                )
                trace.append(
                    {
                        "type": "reasoning",
                        "text": _clip_text(thought, _TRACE_TEXT_LIMIT),
                        "time": {"created": created, "completed": completed},
                    }
                )
            elif ptype == "tool":
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                name = _clean_tool_name(part.get("name"))
                status = str(state.get("status") or "")
                tools.append({"name": name, "status": status})
                if len(trace) >= _TRACE_MAX_PARTS:
                    continue
                state_out: dict[str, Any] = {"status": status}
                raw_input = state.get("input")
                if isinstance(raw_input, (dict, list)):
                    state_out["input"] = _trim_json_value(raw_input)
                elif raw_input is not None:
                    state_out["input"] = _clip_text(
                        raw_input, _TRACE_INPUT_STRING_LIMIT
                    )
                output_text = _tool_output_text(state)
                if output_text:
                    state_out["content"] = [{"type": "text", "text": output_text}]
                raw_error = state.get("error")
                if raw_error:
                    if isinstance(raw_error, dict):
                        message_text = str(
                            raw_error.get("message") or raw_error.get("error") or ""
                        )
                    else:
                        message_text = str(raw_error)
                    if message_text.strip():
                        state_out["error"] = _clip_text(message_text, 600)
                timing = part.get("time") if isinstance(part.get("time"), dict) else {}
                time_out = {
                    key: int(value)
                    for key, value in timing.items()
                    if isinstance(value, (int, float))
                }
                trace_part: dict[str, Any] = {
                    "type": "tool",
                    "id": str(part.get("id") or f"call_trace_{len(trace)}"),
                    "name": name,
                    "state": state_out,
                }
                if time_out:
                    trace_part["time"] = time_out
                trace.append(trace_part)
    answer = "\n\n".join(texts).strip()
    if not answer and errors:
        raise OpenCodeError("OpenCode agent 失败：" + "；".join(errors[:3]))
    if not answer:
        if outcome == "failed":
            raise OpenCodeError("OpenCode agent 执行失败，未返回回答。")
        answer = "已完成本地分析，但模型未返回文字回答。"
    return {
        "answer": answer,
        "tools": tools,
        "trace": trace,
        "errors": errors,
        "outcome": outcome,
    }
