"""OpenCode SDK host bridge for the mgiaudit agent backend.

The desktop daemon runs an embedded ``@opencode/sdk`` host in a small Node
child process (``sdk-bridge/host.mjs``) and talks to it over line-delimited
JSON RPC on stdio.  There is no ``opencode serve`` CLI subprocess, no HTTP
loopback listener and no second agent loop in Python: session creation,
prompting, waiting, interrupts and message history are the official SDK API.

mgiaudit still owns the local data plane in Python: dataset preparation,
masking, vault restoration, sandbox tools and the MCP tool server.  OpenCode is
configured with a dedicated primary agent ``mgiaudit`` whose only allowed tools
are ``mgiaudit_*``; raw files never reach the model or cloud provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from mgiaudit.wincompat import popen_session_kwargs, secure_fd

_LOCK = threading.RLock()
_RUNTIME: dict[str, Any] | None = None

SDK_BRIDGE_DIR = Path(__file__).resolve().parents[3] / "sdk-bridge"
SDK_HOST = SDK_BRIDGE_DIR / "host.mjs"
SDK_VERSION_FALLBACK = "2.6.7"

# mgiaudit agent sessions follow the OpenCode v2 API/config contract.
MIN_OPENCODE_MAJOR = 2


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
    """Fingerprint the local MCP tool catalog so the SDK host restarts when it changes."""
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


REASONING_EFFORTS = ("off", "low", "high", "max")
_REASONING_EFFORT_VALUES = {"off": "none", "low": "low", "high": "high", "max": "max"}
_CONTEXT_CACHE: dict[str, tuple[float, int]] = {}
_DEFAULT_CONTEXT_WINDOW = 128000


def _normalise_effort(value: Any) -> str:
    effort = str(value or "").strip().lower()
    if effort in {"off", "none", "disabled"}:
        return "off"
    if effort in {"low", "minimal"}:
        return "low"
    if effort in {"high", "medium"}:
        return "high"
    if effort in {"max", "xhigh"}:
        return "max"
    return ""


def _catalog_context_window(base_url: str, model: str) -> int:
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if host.endswith("opencode.ai"):
        catalog_file = "opencode.json"
    elif host.endswith("openai.com"):
        catalog_file = "openai.json"
    elif host.endswith("anthropic.com"):
        catalog_file = "anthropic.json"
    else:
        return 0
    path = (
        SDK_BRIDGE_DIR
        / "node_modules"
        / "@opencode"
        / "ai"
        / "dist"
        / "providers"
        / "catalog"
        / catalog_file
    )
    try:
        catalog = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    target = model.strip().lower()
    for section in catalog.values():
        if not isinstance(section, dict):
            continue
        for name, info in section.items():
            if str(name).lower() != target or not isinstance(info, dict):
                continue
            limits = info.get("limits") if isinstance(info.get("limits"), dict) else {}
            try:
                value = int(limits.get("context") or 0)
            except (TypeError, ValueError):
                value = 0
            if 0 < value <= 20_000_000:
                return value
    return 0


def _provider_context_window(base_url: str, api_key: str, model: str) -> int:
    if not api_key:
        return 0
    cache_key = hashlib.sha256(
        f"{base_url}|{model}|{api_key}".encode("utf-8")
    ).hexdigest()
    cached = _CONTEXT_CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] < 300:
        return cached[1]
    value = 0
    try:
        from mgiaudit.llm_client import model_context_window

        value = int(model_context_window(base_url, api_key, model, timeout=4.0) or 0)
    except Exception:  # noqa: BLE001 - provider metadata is best effort
        value = 0
    if 0 < value <= 20_000_000:
        _CONTEXT_CACHE[cache_key] = (time.monotonic(), value)
        return value
    return 0


def _resolve_context_window(
    llm_settings: dict[str, Any], base_url: str, model: str
) -> int:
    for raw in (
        llm_settings.get("context_window"),
        os.environ.get("MGIAUDIT_CONTEXT_WINDOW"),
    ):
        try:
            value = int(raw or 0)
        except (TypeError, ValueError):
            value = 0
        if 0 < value <= 20_000_000:
            return value
    catalog_value = _catalog_context_window(base_url, model)
    if catalog_value:
        return catalog_value
    api_key = str(llm_settings.get("api_key") or "").strip()
    provider_value = _provider_context_window(base_url, api_key, model)
    return provider_value or _DEFAULT_CONTEXT_WINDOW


def _model_variants() -> list[dict[str, Any]]:
    return [
        {
            "id": effort,
            "settings": {"reasoningEffort": _REASONING_EFFORT_VALUES[effort]},
        }
        for effort in REASONING_EFFORTS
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
    if not base_url:
        raise OpenCodeError("请先配置 LLM Base URL。")
    if not model:
        raise OpenCodeError("请先配置模型名称。")
    # Reasoning effort / tools are switched per session, so changing them does
    # not restart the shared SDK host or interrupt other running sessions.
    model_ref = "mgiaudit/desktop"
    context_limit = _resolve_context_window(llm_settings, base_url, model)
    python = python_exe or os.environ.get("MGIAUDIT_MCP_PYTHON") or _python_exe()
    root = str(_project_root())
    mcp_env = {
        "MGIAUDIT_DAEMON_URL": daemon_url,
        "MGIAUDIT_MCP_TOKEN": os.environ.get("MGIAUDIT_MCP_TOKEN", ""),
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
                        "limit": {"context": context_limit},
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


def _sdk_version() -> str:
    try:
        pkg = json.loads((SDK_BRIDGE_DIR / "package.json").read_text(encoding="utf-8"))
        raw = str((pkg.get("dependencies") or {}).get("@opencode/sdk") or "")
        return raw.lstrip("~^") or SDK_VERSION_FALLBACK
    except (OSError, ValueError):
        return SDK_VERSION_FALLBACK


def find_node_binary() -> str:
    """Locate a Node.js >= 22 runtime for the OpenCode SDK bridge process."""
    candidates: list[str] = []
    env = os.environ.get("MGIAUDIT_NODE_BIN", "").strip()
    if env:
        candidates.append(env)
    for name in ("node", "node.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    home = Path.home()
    candidates += [
        str(home / ".opencode" / "bin" / "node"),
        str(home / ".local" / "bin" / "node"),
        str(home / ".bun" / "bin" / "node"),
    ]
    for item in candidates:
        path = Path(item).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise OpenCodeError(
        "未找到 Node.js 运行时（需要 Node >= 22 运行 @opencode/sdk）。"
        "请安装 Node.js，或通过 MGIAUDIT_NODE_BIN 指定 node 路径。"
    )


def _require_sdk_bridge() -> None:
    if not SDK_HOST.is_file():
        raise OpenCodeError(f"缺少 OpenCode SDK bridge：{SDK_HOST}")
    sdk_pkg = SDK_BRIDGE_DIR / "node_modules" / "@opencode" / "sdk" / "package.json"
    if not sdk_pkg.is_file():
        raise OpenCodeError(
            "尚未安装 @opencode/sdk 依赖。请在 sdk-bridge 目录执行 `npm install` 后重试。"
        )


def _is_session_missing(error: Any) -> bool:
    if not isinstance(error, dict):
        return False
    text = f"{error.get('name', '')} {error.get('tag', '')} {error.get('message', '')}"
    return "SessionNotFound" in text or "Session not found" in text


class _SdkProcess:
    """One Node child running sdk-bridge/host.mjs, speaking JSON lines."""

    def __init__(
        self,
        node_binary: str,
        env: dict[str, str],
        cwd: Path,
        log_path: Path,
    ) -> None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(log_path, "ab")  # noqa: SIM115
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
        try:
            self.proc = subprocess.Popen(
                [node_binary, str(SDK_HOST)],
                cwd=str(cwd),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=handle,
                text=True,
                encoding="utf-8",
                bufsize=1,
                **popen_session_kwargs(),
            )
        finally:
            handle.close()
        self.cond = threading.Condition()
        self.write_lock = threading.Lock()
        self.pending: dict[int, dict[str, Any]] = {}
        self.abandoned: set[int] = set()
        self.closed = False
        self.next_id = 1
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    @property
    def pid(self) -> int:
        return int(self.proc.pid)

    def alive(self) -> bool:
        return self.proc.poll() is None and not self.closed

    def _read_loop(self) -> None:
        stdout = self.proc.stdout
        if stdout is None:
            return
        try:
            for line in stdout:
                text = str(line).strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                mid = message.get("id")
                if mid is None:
                    continue
                try:
                    key = int(mid)
                except (TypeError, ValueError):
                    continue
                with self.cond:
                    if key in self.abandoned:
                        self.abandoned.discard(key)
                    else:
                        self.pending[key] = message
                    self.cond.notify_all()
        finally:
            with self.cond:
                self.closed = True
                self.cond.notify_all()

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 30.0,
    ) -> Any:
        with self.cond:
            if self.closed or self.proc.poll() is not None:
                raise OpenCodeError("OpenCode SDK 宿主进程已退出。")
            rid = self.next_id
            self.next_id += 1
        payload = json.dumps(
            {"id": rid, "method": method, "params": params or {}}, ensure_ascii=False
        )
        try:
            assert self.proc.stdin is not None
            with self.write_lock:
                self.proc.stdin.write(payload + "\n")
                self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise OpenCodeError(f"OpenCode SDK 宿主进程写入失败：{exc}") from exc
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self.cond:
            while rid not in self.pending and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.abandoned.add(rid)
                    raise TimeoutError(f"OpenCode SDK {method} timed out")
                self.cond.wait(timeout=remaining)
            if rid not in self.pending:
                raise OpenCodeError("OpenCode SDK 宿主进程已退出。")
            response = self.pending.pop(rid)
        if "error" in response:
            error = response.get("error") or {}
            message = str(error.get("message") or "OpenCode SDK error")
            if _is_session_missing(error):
                raise OpenCodeSessionMissing(message)
            name = str(error.get("name") or "Error")
            raise OpenCodeError(f"OpenCode SDK {method} 失败：{name}: {message}")
        return response.get("result")

    def close(self) -> None:
        if not self.alive():
            self._reap()
            return
        try:
            self.call("close", {}, timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        self._reap()

    def _reap(self) -> None:
        self.closed = True
        try:
            self.proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.proc.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass


def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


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


def ensure_server(llm_settings: dict[str, Any], daemon_url: str) -> dict[str, Any]:
    """Return the live in-process OpenCode SDK host, starting it as needed."""
    global _RUNTIME
    api_key = str(llm_settings.get("api_key") or "").strip()
    if not api_key:
        raise OpenCodeError(
            "请先在设置中配置 LLM API Key（离线 Mock 模式不会使用 OpenCode agent）。"
        )
    if not daemon_url:
        raise OpenCodeError("mgiaudit 本地服务地址不可用，无法启动 OpenCode 工具。")
    _require_sdk_bridge()
    config, config_hash = build_config(llm_settings, daemon_url)
    with _LOCK:
        if (
            _RUNTIME
            and _RUNTIME.get("config_hash") == config_hash
            and isinstance(_RUNTIME.get("process"), _SdkProcess)
            and _RUNTIME["process"].alive()
        ):
            return _RUNTIME
        if _RUNTIME and isinstance(_RUNTIME.get("process"), _SdkProcess):
            _RUNTIME["process"].close()
        _RUNTIME = None

        base_dir = _base_dir()
        state_path = base_dir / "server.json"
        old = _read_state(state_path)
        old_pid = int(old.get("pid") or 0)
        if old_pid and old.get("kind") == "opencode-sdk-bridge":
            if old_pid != os.getpid():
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

        node_binary = find_node_binary()
        env = dict(os.environ)
        env.pop("OPENCODE_SERVER_PASSWORD", None)
        env.pop("OPENCODE_SERVER_URL", None)
        env["HOME"] = str(base_dir / "home")
        env["USERPROFILE"] = str(base_dir / "home")
        env["XDG_CONFIG_HOME"] = str(base_dir / "config")
        env["XDG_DATA_HOME"] = str(base_dir / "data")
        env["XDG_STATE_HOME"] = str(base_dir / "state")
        env["XDG_CACHE_HOME"] = str(base_dir / "cache")
        env["APPDATA"] = str(base_dir / "config")
        env["LOCALAPPDATA"] = str(base_dir / "cache")
        env["MGIAUDIT_PROVIDER_KEY"] = api_key
        env["MGIAUDIT_DAEMON_URL"] = daemon_url
        log_path = base_dir / "sdk-host.log"
        process = _SdkProcess(node_binary, env, base_dir / "work", log_path)
        try:
            init = process.call(
                "init",
                {
                    "config": config,
                    "database_path": str(base_dir / "data" / "opencode.sqlite"),
                },
                timeout=180.0,
            )
        except Exception as exc:  # noqa: BLE001
            process.close()
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError:
                tail = ""
            raise OpenCodeError(
                f"OpenCode SDK 宿主启动失败：{exc}" + (f"\n{tail}" if tail else "")
            ) from exc
        server_version = str(
            (init or {}).get("version")
            or (init or {}).get("sdk_version")
            or _sdk_version()
        )
        if not version_supported(server_version):
            process.close()
            raise OpenCodeError(
                f"OpenCode SDK 版本 v{server_version} 不受支持：mgiaudit 需要 OpenCode v{MIN_OPENCODE_MAJOR}+。"
            )
        _RUNTIME = {
            "process": process,
            "base": "sdk://mgiaudit",
            "password": "",
            "pid": process.pid,
            "config_hash": config_hash,
            "version": server_version,
            "sdk_version": str((init or {}).get("sdk_version") or _sdk_version()),
        }
        _write_private(
            state_path,
            json.dumps(
                {
                    "kind": "opencode-sdk-bridge",
                    "pid": process.pid,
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
        if _RUNTIME and isinstance(_RUNTIME.get("process"), _SdkProcess):
            _RUNTIME["process"].close()
        _RUNTIME = None
        try:
            (_base_dir() / "server.json").unlink()
        except OSError:
            pass


def work_dir() -> Path:
    path = _base_dir() / "work"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _runtime_for(base: str) -> tuple[_SdkProcess, dict[str, Any]]:
    with _LOCK:
        runtime = _RUNTIME
        if runtime and isinstance(runtime.get("process"), _SdkProcess):
            if not base or base == runtime.get("base"):
                if runtime["process"].alive():
                    return runtime["process"], runtime
    raise OpenCodeError("OpenCode SDK 宿主未启动，请配置 API Key 后重试。")


def _rpc(
    base: str, method: str, params: dict[str, Any], *, timeout: float = 30.0
) -> Any:
    process, _runtime = _runtime_for(base)
    return process.call(method, params, timeout=timeout)


def delete_if_running(session_id: str) -> None:
    if not session_id:
        return
    try:
        runtime = _RUNTIME
        if (
            runtime
            and isinstance(runtime.get("process"), _SdkProcess)
            and runtime["process"].alive()
        ):
            delete_session(
                str(runtime.get("base") or ""),
                str(runtime.get("password") or ""),
                session_id,
            )
    except Exception:  # noqa: BLE001
        pass


def client(llm_settings: dict[str, Any], daemon_url: str) -> tuple[str, str]:
    runtime = ensure_server(llm_settings, daemon_url)
    return str(runtime["base"]), str(runtime["password"])


def _model_ref(effort: str = "") -> dict[str, Any]:
    effort = _normalise_effort(effort)
    model: dict[str, Any] = {"id": "desktop", "providerID": "mgiaudit"}
    if effort in REASONING_EFFORTS:
        model["variant"] = effort
    return model


def create_session(
    base: str,
    password: str,
    *,
    directory: str,
    effort: str = "",
) -> str:
    result = _rpc(
        base,
        "create_session",
        {"directory": directory, "agent": "mgiaudit", "model": _model_ref(effort)},
        timeout=30.0,
    )
    sid = str((result or {}).get("id") or "")
    if not sid:
        raise OpenCodeError("OpenCode SDK 未返回会话 ID。")
    return sid


def switch_model(
    base: str, password: str, session_id: str, *, effort: str = ""
) -> None:
    """Switch the OpenCode session's model variant (thinking effort)."""
    _rpc(
        base,
        "switch_model",
        {"session_id": session_id, "model": _model_ref(effort)},
        timeout=15.0,
    )


def update_session(
    base: str,
    password: str,
    session_id: str,
    *,
    permissions: list[dict[str, str]] | None = None,
    title: str | None = None,
) -> None:
    params: dict[str, Any] = {"session_id": session_id}
    if permissions is not None:
        params["permissions"] = permissions
    if title is not None:
        params["title"] = title
    _rpc(base, "update_session", params, timeout=15.0)


def apply_session_options(
    base: str,
    password: str,
    session_id: str,
    *,
    effort: str = "",
    tools_enabled: bool = True,
) -> None:
    """Apply per-run reasoning effort and tool-call permission before prompting."""
    switch_model(base, password, session_id, effort=effort)
    permissions = (
        [] if tools_enabled else [{"action": "*", "resource": "*", "effect": "deny"}]
    )
    update_session(base, password, session_id, permissions=permissions)


def get_session(base: str, password: str, session_id: str) -> dict[str, Any] | None:
    try:
        result = _rpc(base, "get_session", {"session_id": session_id}, timeout=10.0)
    except OpenCodeSessionMissing:
        return None
    session = (result or {}).get("session") if isinstance(result, dict) else None
    return session if isinstance(session, dict) else None


def session_usage(base: str, password: str, session_id: str) -> dict[str, Any] | None:
    """Return native OpenCode session token/context/timing usage."""
    result = _rpc(base, "session_usage", {"session_id": session_id}, timeout=20.0)
    return result if isinstance(result, dict) else None


def delete_session(base: str, password: str, session_id: str) -> None:
    try:
        _rpc(base, "delete_session", {"session_id": session_id}, timeout=10.0)
    except Exception:  # noqa: BLE001
        pass


def send_prompt(
    base: str,
    password: str,
    session_id: str,
    text: str,
    *,
    files: list[dict[str, Any]] | None = None,
) -> str:
    payload: dict[str, Any] = {"session_id": session_id, "text": text}
    if files:
        payload["files"] = files
    result = _rpc(base, "send_prompt", payload, timeout=30.0)
    return str((result or {}).get("id") or "")


def interrupt_session(base: str, password: str, session_id: str) -> None:
    try:
        _rpc(base, "interrupt_session", {"session_id": session_id}, timeout=8.0)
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
    on_trace: Callable[[list[dict[str, Any]]], None] | None = None,
    prompt_message_id: str = "",
) -> None:
    deadline = time.monotonic() + max(5.0, float(timeout))
    last_stage = ""
    last_trace_key = ""
    next_probe = 0.0
    while True:
        if checkpoint is not None:
            checkpoint()
        if (
            on_progress is not None or on_trace is not None
        ) and time.monotonic() >= next_probe:
            next_probe = time.monotonic() + 1.0
            live: list[dict[str, Any]] | None = None
            try:
                live = fetch_messages(base, password, session_id)
            except Exception:  # noqa: BLE001 - progress is best effort
                live = None
            if live is not None:
                stage = ""
                try:
                    stage = describe_activity(live, prompt_message_id=prompt_message_id)
                except Exception:  # noqa: BLE001
                    pass
                if on_progress is not None and stage and stage != last_stage:
                    last_stage = stage
                    try:
                        on_progress(stage)
                    except Exception:  # noqa: BLE001
                        pass
                if on_trace is not None:
                    trace: list[dict[str, Any]] = []
                    try:
                        extracted = extract_turn(
                            live, prompt_message_id=prompt_message_id
                        )
                        trace = list(extracted.get("trace") or [])
                    except Exception:  # noqa: BLE001 - trace is best effort
                        trace = []
                    if trace:
                        key = json.dumps(
                            trace, ensure_ascii=False, sort_keys=True, default=str
                        )
                        if key != last_trace_key:
                            last_trace_key = key
                            try:
                                on_trace(trace)
                            except Exception:  # noqa: BLE001
                                pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            interrupt_session(base, password, session_id)
            raise OpenCodeError("OpenCode agent 执行超时，已停止当前会话。")
        slice_seconds = min(1.2, remaining)
        try:
            result = _rpc(
                base,
                "wait_session",
                {"session_id": session_id, "timeout_ms": int(slice_seconds * 1000)},
                timeout=slice_seconds + 2.0,
            )
        except OpenCodeSessionMissing:
            raise
        except TimeoutError:
            continue
        except OpenCodeError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)
            continue
        if isinstance(result, dict) and result.get("idle"):
            return


def fetch_messages(
    base: str,
    password: str,
    session_id: str,
    *,
    max_pages: int = 100,
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    cursor = ""
    for _page in range(max(1, int(max_pages))):
        params: dict[str, Any] = {"session_id": session_id, "limit": 200}
        if cursor:
            params["cursor"] = cursor
        result = _rpc(base, "fetch_messages", params, timeout=30.0)
        if not isinstance(result, dict):
            break
        page = [item for item in (result.get("data") or []) if isinstance(item, dict)]
        messages.extend(page)
        next_cursor = result.get("cursor") or result.get("next_cursor")
        if not next_cursor or not page or next_cursor == cursor:
            break
        cursor = str(next_cursor)
    return messages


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
_TRACE_INPUT_STRING_LIMIT = 12000
_TRACE_MAX_PARTS = 300
_PYTHON_FORMAT_CACHE: dict[str, str] = {}


def _format_python_code(code: str) -> str:
    """Format Python tool code for display only; execution still uses the original."""
    text = str(code or "")
    if not text.strip():
        return text
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cached = _PYTHON_FORMAT_CACHE.get(key)
    if cached is not None:
        return cached
    executable = shutil.which("ruff") or ""
    if not executable:
        candidate = Path(sys.executable).with_name("ruff")
        if candidate.exists():
            executable = str(candidate)
    formatted = ""
    if executable:
        try:
            proc = subprocess.run(
                [executable, "format", "--stdin-filename", "snippet.py", "-"],
                input=text,
                text=True,
                capture_output=True,
                timeout=15.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                formatted = proc.stdout
        except (OSError, subprocess.SubprocessError):
            formatted = ""
    if not formatted:
        return text
    if len(_PYTHON_FORMAT_CACHE) >= 128:
        _PYTHON_FORMAT_CACHE.clear()
    _PYTHON_FORMAT_CACHE[key] = formatted
    return formatted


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
        found = False
        for index, message in enumerate(messages):
            if message.get("id") == prompt_message_id:
                start = index + 1
                found = True
                break
        if not found:
            return []
    else:
        for index in range(len(messages) - 1, -1, -1):
            if messages[index].get("type") == "user":
                start = index + 1
                break
    sliced: list[dict[str, Any]] = []
    for message in messages[start:]:
        if str(message.get("type") or "") == "user":
            break
        sliced.append(message)
    return sliced


def _tool_input_hint(name: str, value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    lowered = name.lower()
    keys: list[str]
    if "bash" in lowered or "shell" in lowered:
        keys = ["command", "cmd"]
    elif (
        "write" in lowered
        or "read" in lowered
        or "edit" in lowered
        or "patch" in lowered
    ):
        keys = ["filePath", "path", "file"]
    elif "run_code" in lowered:
        keys = ["title", "sheet", "dataset_id", "code"]
    elif "inspect" in lowered or "list" in lowered:
        keys = ["dataset_id", "path", "filePath", "sheet", "pattern"]
    elif "grep" in lowered or "glob" in lowered:
        keys = ["pattern", "path"]
    else:
        keys = [
            "command",
            "filePath",
            "path",
            "query",
            "pattern",
            "url",
            "code",
            "dataset_id",
            "sheet",
        ]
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
    token_counts = {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache_read": 0,
        "cache_write": 0,
    }
    model_ms = 0
    tool_ms = 0
    ttft_sum = 0
    ttft_count = 0

    def _as_number(value: Any) -> float:
        return float(value) if isinstance(value, (int, float)) else 0.0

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
        tokens = (
            message.get("tokens") if isinstance(message.get("tokens"), dict) else {}
        )
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
        token_counts["input"] += int(_as_number(tokens.get("input")))
        token_counts["output"] += int(_as_number(tokens.get("output")))
        token_counts["reasoning"] += int(_as_number(tokens.get("reasoning")))
        token_counts["cache_read"] += int(_as_number(cache.get("read")))
        token_counts["cache_write"] += int(_as_number(cache.get("write")))
        timing_info = (
            message.get("time") if isinstance(message.get("time"), dict) else {}
        )
        created = _as_number(timing_info.get("created"))
        completed = _as_number(timing_info.get("completed"))
        streamed = _as_number(timing_info.get("streamed"))
        first_token = _as_number(timing_info.get("firstToken"))
        model_end = streamed if streamed > 0 else completed
        if created > 0 and model_end > created:
            model_ms += int(model_end - created)
        if created > 0 and first_token >= created:
            ttft_sum += int(first_token - created)
            ttft_count += 1
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "tool":
                    continue
                part_time = (
                    part.get("time") if isinstance(part.get("time"), dict) else {}
                )
                ran = part_time.get("ran")
                start = _as_number(
                    ran if isinstance(ran, (int, float)) else part_time.get("created")
                )
                end = _as_number(part_time.get("completed"))
                if start > 0 and end > start:
                    tool_ms += int(end - start)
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
                    if (
                        "run_code" in name
                        and isinstance(raw_input, dict)
                        and isinstance(raw_input.get("code"), str)
                    ):
                        state_out["display_code"] = _format_python_code(
                            raw_input["code"]
                        )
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
    output_total = token_counts["output"] + token_counts["reasoning"]
    total_tokens = (
        token_counts["input"]
        + output_total
        + token_counts["cache_read"]
        + token_counts["cache_write"]
    )
    cache_denominator = (
        token_counts["input"] + token_counts["cache_read"] + token_counts["cache_write"]
    )
    usage = {
        **token_counts,
        "output_total": output_total,
        "total": total_tokens,
        "cache_hit_percent": (
            token_counts["cache_read"] / cache_denominator * 100
            if cache_denominator > 0
            else 0.0
        ),
    }
    timing = {
        "model_ms": model_ms,
        "tool_ms": tool_ms,
        "ttft_ms": (ttft_sum / ttft_count) if ttft_count > 0 else 0.0,
        "tps": (output_total / (model_ms / 1000)) if model_ms > 0 else 0.0,
    }
    return {
        "answer": answer,
        "tools": tools,
        "trace": trace,
        "errors": errors,
        "outcome": outcome,
        "usage": usage if total_tokens > 0 else None,
        "timing": timing if (model_ms > 0 or tool_ms > 0 or total_tokens > 0) else None,
    }
