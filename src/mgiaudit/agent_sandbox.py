"""Per-session sandboxed file and bash tools for the OpenCode agent.

OpenCode drives the agent loop, but its native read/write/shell tools operate
with the host user's full filesystem, process and network authority.  The
mgiaudit agent therefore denies those native tools and exposes these equivalent
MCP tools instead:

* ``sandbox_list`` / ``sandbox_read`` / ``sandbox_write`` only touch files below
  a dedicated per-OpenCode-session workspace directory; paths are resolved and
  checked so absolute paths, ``..`` traversal and symlinks cannot escape it.
* ``sandbox_bash`` runs ``/bin/bash -c`` inside a bubblewrap sandbox: read-only
  host root with home / desktop config / project data masked, writable only at
  ``/workspace`` (the session workspace) and a private ``/tmp``, no network, no
  host environment leakage, and a hard timeout / output cap.  If bubblewrap is
  missing the tool fails closed instead of falling back to the host shell.

The sandbox workspace lives under ``<desktop_home>/sandbox/<session-hash>/``
and is removed when the corresponding mgiaudit desktop session is deleted.
"""

from __future__ import annotations

import functools
import hashlib
import os
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from mgiaudit.wincompat import kill_process_tree, popen_session_kwargs

MAX_READ_BYTES = 2 * 1024 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_EXPORT_BYTES = 64 * 1024 * 1024
MAX_EXPORT_NAME_CHARS = 160
MAX_BASH_OUTPUT = 64 * 1024
MAX_LIST_ENTRIES = 200
MAX_BASH_TIMEOUT = 300.0
DEFAULT_BASH_TIMEOUT = 60.0

_SANDBOX_TOP = "/workspace"
# Serialise all sandbox tool calls so a sandboxed bash process cannot race an
# MCP read/write call with symlinks inside the shared workspace directory.
_LOCK = threading.RLock()
_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *{f"COM{i}" for i in range(1, 10)},
    *{f"LPT{i}" for i in range(1, 10)},
}
_INVALID_WINDOWS_CHARS = frozenset('<>:"|?*')


def _serialized(func: Any) -> Any:
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with _LOCK:
            return func(*args, **kwargs)

    return wrapper


class SandboxError(RuntimeError):
    """Raised when a sandboxed operation is rejected or fails."""


class SandboxUnavailable(SandboxError):
    """Raised when the bubblewrap sandbox runtime is not available."""


def _desktop_home() -> Path:
    from mgiaudit.desktop.settings import desktop_home

    return desktop_home()


def sandbox_root() -> Path:
    override = os.environ.get("MGIAUDIT_SANDBOX_WORKSPACE_DIR", "").strip()
    root = (
        Path(override).expanduser()
        if override
        else _desktop_home() / "sandbox"
    )
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def _session_key(session_id: str) -> str:
    value = str(session_id or "").strip()
    if not value:
        raise SandboxError("缺少 OpenCode 会话 ID，无法定位沙盒工作区。")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def session_dir(session_id: str) -> Path:
    return sandbox_root() / _session_key(session_id)


def workspace_dir(session_id: str) -> Path:
    root = session_dir(session_id)
    workspace = root / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    for path in (root, workspace):
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return workspace


@_serialized
def clear_session(session_id: str | None) -> None:
    """Remove the sandbox workspace for one OpenCode session."""
    if not str(session_id or "").strip():
        return
    base = sandbox_root()
    target = base / _session_key(str(session_id))
    try:
        resolved = target.resolve(strict=False)
        if resolved == base.resolve() or base.resolve() not in resolved.parents:
            return
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    except OSError:
        pass


def _normalise_rel(path: str | None) -> str:
    raw = str(path if path is not None else "").strip().replace("\\", "/")
    if "\x00" in raw:
        raise SandboxError("路径包含非法字符。")
    if raw in {".", "./", ""}:
        return ""
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise SandboxError("只能使用沙盒工作区内的相对路径（例如 `notes/report.md`）。")
    parts: list[str] = []
    for part in PurePosixPath(raw).parts:
        if part in {"", "."}:
            continue
        if part == "..":
            raise SandboxError("路径不允许包含 `..` 或跳出沙盒工作区。")
        if any(ord(ch) < 32 for ch in part):
            raise SandboxError("路径包含非法控制字符。")
        # Windows-unsafe names are rejected on every platform so a workspace
        # created on Windows stays inside the same validation boundary.
        if any(ch in _INVALID_WINDOWS_CHARS for ch in part):
            raise SandboxError("路径包含非法字符。")
        if part.endswith((" ", ".")):
            raise SandboxError("路径分段不能以空格或点结尾。")
        if part.split(".")[0].strip().upper() in _RESERVED_WINDOWS_NAMES:
            raise SandboxError("路径使用了 Windows 保留设备名。")
        parts.append(part)
    return "/".join(parts)


def _resolve_path(
    session_id: str, path: str | None, *, allow_root: bool = False
) -> tuple[Path, Path]:
    workspace = workspace_dir(session_id)
    rel = _normalise_rel(path)
    if not rel and not allow_root:
        raise SandboxError("需要提供沙盒工作区内的文件路径。")
    ws_real = workspace.resolve()
    candidate = (ws_real / rel) if rel else ws_real
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise SandboxError(f"无法解析路径：{exc}") from exc
    if resolved != ws_real and ws_real not in resolved.parents:
        raise SandboxError("路径超出沙盒工作区，已拒绝。")
    return workspace, resolved


def _relative_to_workspace(workspace: Path, path: Path) -> str:
    rel = path.resolve().relative_to(workspace.resolve())
    return rel.as_posix() if rel.parts else "."


@_serialized
def list_files(
    session_id: str,
    path: str = "",
    *,
    recursive: bool = False,
) -> dict[str, Any]:
    """List files inside the session workspace."""
    workspace, target = _resolve_path(session_id, path, allow_root=True)
    if not target.exists():
        raise SandboxError(f"路径不存在：{_normalise_rel(path) or '.'}")
    if not target.is_dir():
        raise SandboxError(f"不是目录：{_relative_to_workspace(workspace, target)}")
    entries: list[dict[str, Any]] = []

    def _entry(item: Path) -> dict[str, Any]:
        try:
            is_dir = item.is_dir()
            size = 0 if is_dir else int(item.stat().st_size)
        except OSError:
            is_dir, size = False, 0
        rel = _relative_to_workspace(workspace, item)
        return {"path": rel, "type": "dir" if is_dir else "file", "size": size}

    if recursive:
        for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
            base = Path(dirpath)
            dirnames.sort()
            filenames.sort()
            for name in dirnames:
                if len(entries) >= MAX_LIST_ENTRIES:
                    break
                child = base / name
                try:
                    resolved = child.resolve(strict=False)
                    if workspace.resolve() not in resolved.parents:
                        continue
                except OSError:
                    continue
                entries.append(_entry(child))
            for name in filenames:
                if len(entries) >= MAX_LIST_ENTRIES:
                    break
                child = base / name
                try:
                    resolved = child.resolve(strict=False)
                    if workspace.resolve() not in resolved.parents:
                        continue
                except OSError:
                    continue
                entries.append(_entry(child))
            if len(entries) >= MAX_LIST_ENTRIES:
                break
    else:
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name)):
            if len(entries) >= MAX_LIST_ENTRIES:
                break
            if item.name == "__pycache__":
                continue
            try:
                resolved_item = item.resolve(strict=False)
                ws_real = workspace.resolve()
                if resolved_item != ws_real and ws_real not in resolved_item.parents:
                    continue
            except OSError:
                continue
            entries.append(_entry(item))
    return {
        "path": _relative_to_workspace(workspace, target),
        "entries": entries[:MAX_LIST_ENTRIES],
        "truncated": len(entries) > MAX_LIST_ENTRIES,
    }


@_serialized
def read_file(
    session_id: str,
    path: str,
    *,
    offset: int = 1,
    limit: int = 200,
) -> dict[str, Any]:
    """Read a UTF-8 text file inside the session workspace with line numbering."""
    workspace, target = _resolve_path(session_id, path)
    rel = _relative_to_workspace(workspace, target)
    if not target.exists():
        raise SandboxError(f"文件不存在：{rel}")
    if not target.is_file():
        raise SandboxError(f"不是文件：{rel}")
    try:
        size = int(target.stat().st_size)
    except OSError as exc:
        raise SandboxError(f"无法读取文件信息：{exc}") from exc
    if size > MAX_READ_BYTES:
        raise SandboxError(
            f"文件过大（{size} 字节，上限 {MAX_READ_BYTES} 字节），请用 bash 分段查看。"
        )
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise SandboxError(f"读取失败：{exc}") from exc
    if b"\x00" in data[:8192]:
        raise SandboxError(f"不支持读取二进制文件：{rel}（仅支持文本文件）。")
    text = data.decode("utf-8", "replace")
    lines = text.splitlines()
    total = len(lines)
    try:
        start = max(1, int(offset))
    except (TypeError, ValueError):
        start = 1
    try:
        count = max(1, min(2000, int(limit)))
    except (TypeError, ValueError):
        count = 200
    selected = lines[start - 1 : start - 1 + count]
    width = max(1, len(str(total)))
    numbered = "\n".join(
        f"{str(index).rjust(width)}: {line}"
        for index, line in enumerate(selected, start=start)
    )
    return {
        "path": rel,
        "content": numbered
        + ("\n" if numbered and not numbered.endswith("\n") else ""),
        "offset": start,
        "lines": len(selected),
        "total_lines": total,
        "truncated": start - 1 + len(selected) < total,
        "size": size,
    }


@_serialized
def write_file(
    session_id: str,
    path: str,
    content: str,
    *,
    append: bool = False,
) -> dict[str, Any]:
    """Write a UTF-8 text file inside the session workspace."""
    workspace, target = _resolve_path(session_id, path)
    if target == workspace.resolve():
        raise SandboxError("需要提供沙盒工作区内的文件路径。")
    rel = _relative_to_workspace(workspace, target)
    data = str(content if content is not None else "").encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        raise SandboxError(
            f"写入内容过大（{len(data)} 字节，上限 {MAX_WRITE_BYTES} 字节）。"
        )
    if target.exists() and target.is_dir():
        raise SandboxError(f"目标路径是目录：{rel}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        parent_resolved = target.parent.resolve()
        if (
            parent_resolved != workspace.resolve()
            and workspace.resolve() not in parent_resolved.parents
        ):
            raise SandboxError("路径超出沙盒工作区，已拒绝。")
        if append and target.exists():
            with open(target, "ab") as handle:
                handle.write(data)
        else:
            tmp = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(tmp, flags, 0o600)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp, target)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
        size = int(target.stat().st_size)
    except SandboxError:
        raise
    except OSError as exc:
        raise SandboxError(f"写入失败：{exc}") from exc
    return {
        "path": rel,
        "bytes": len(data),
        "size": size,
        "appended": bool(append),
        "workspace": _SANDBOX_TOP,
    }


def _validate_export_name(raw: Any) -> str:
    name = str(raw if raw is not None else "").strip()
    if not name:
        raise SandboxError("导出文件名不能为空。")
    if name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise SandboxError("导出文件名只能是不含路径分隔符的普通文件名。")
    if name.startswith("."):
        raise SandboxError("导出文件名不能以 `.` 开头（隐藏文件）。")
    if any(ord(ch) < 32 for ch in name):
        raise SandboxError("导出文件名包含控制字符。")
    if any(ch in '<>:"|?*' for ch in name) or name != name.rstrip(" ."):
        raise SandboxError("导出文件名包含 Windows 不允许的字符或以空格/点结尾。")
    if len(name) > MAX_EXPORT_NAME_CHARS:
        raise SandboxError(f"导出文件名过长（上限 {MAX_EXPORT_NAME_CHARS} 字符）。")
    if name.split(".")[0].strip().upper() in _RESERVED_WINDOWS_NAMES:
        raise SandboxError("导出文件名是 Windows 保留设备名。")
    return name


@_serialized
def export_to_workspace(
    session_id: str,
    workspace_root: str | Path,
    path: str,
    *,
    name: str | None = None,
    overwrite: bool = False,
    transform: Any = None,
) -> dict[str, Any]:
    """Copy one sandbox file into the user's workspace root (controlled export).

    The sandbox remains isolated: only an explicitly named regular file inside
    this session's ``/workspace`` can be exported, always as a single plain
    filename directly under the workspace root.  Hidden files, path traversal,
    symlinks and directories are rejected; existing files are never overwritten
    unless ``overwrite=True``.
    """
    workspace, source = _resolve_path(session_id, path)
    rel = _relative_to_workspace(workspace, source)
    if not source.exists():
        raise SandboxError(f"沙盒文件不存在：{rel}")
    if source.is_dir():
        raise SandboxError(f"只能导出文件，不能导出目录：{rel}")
    if not source.is_file():
        raise SandboxError(f"不是普通文件，无法导出：{rel}")
    try:
        source_size = int(source.stat().st_size)
    except OSError as exc:
        raise SandboxError(f"无法读取沙盒文件信息：{exc}") from exc
    if source_size > MAX_EXPORT_BYTES:
        raise SandboxError(
            f"文件过大（{source_size} 字节，导出上限 {MAX_EXPORT_BYTES} 字节）。"
        )
    try:
        payload_bytes = source.read_bytes()
    except OSError as exc:
        raise SandboxError(f"读取沙盒文件失败：{exc}") from exc
    if callable(transform):
        try:
            payload_bytes = transform(payload_bytes)
        except Exception as exc:  # noqa: BLE001 - transform errors abort export
            raise SandboxError(f"导出预处理失败：{exc}") from exc
    if not isinstance(payload_bytes, (bytes, bytearray)):
        raise SandboxError("导出预处理返回了无效内容。")
    payload_bytes = bytes(payload_bytes)
    if len(payload_bytes) > MAX_EXPORT_BYTES:
        raise SandboxError(
            f"文件过大（{len(payload_bytes)} 字节，导出上限 {MAX_EXPORT_BYTES} 字节）。"
        )
    root = Path(workspace_root).expanduser().resolve()
    if not root.is_dir():
        raise SandboxError("本地工作区目录不存在，无法导出。")
    filename = _validate_export_name(name if name is not None else source.name)
    target = root / filename
    if target.is_symlink() or target.is_dir():
        raise SandboxError(
            f"工作区根目录已存在同名非普通文件：{filename}，已拒绝覆盖。"
        )
    existed = target.exists()
    if existed and not bool(overwrite):
        raise SandboxError(
            f"工作区根目录已存在同名文件：{filename}。未覆盖；"
            "请用 name 指定其他文件名，或显式设置 overwrite=true。"
        )
    tmp = root / f".{filename}.{secrets.token_hex(6)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
    except OSError as exc:
        raise SandboxError(f"导出失败：{exc}") from exc
    try:
        with os.fdopen(fd, "wb") as out_handle:
            out_handle.write(payload_bytes)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        # Re-check right before publishing the file.
        if target.is_symlink() or target.is_dir():
            raise SandboxError(
                f"工作区根目录存在同名非普通文件：{filename}，已拒绝覆盖。"
            )
        if target.exists() and not bool(overwrite):
            raise SandboxError(
                f"工作区根目录已存在同名文件：{filename}。未覆盖；"
                "请用 name 指定其他文件名，或显式设置 overwrite=true。"
            )
        os.replace(tmp, target)
    except SandboxError:
        raise
    except OSError as exc:
        raise SandboxError(f"导出失败：{exc}") from exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    try:
        final_size = int(target.stat().st_size)
    except OSError:
        final_size = len(payload_bytes)
    return {
        "path": filename,
        "name": filename,
        "source_path": rel,
        "size": final_size,
        "overwritten": bool(existed),
        "workspace": _SANDBOX_TOP,
    }


def bwrap_binary() -> str | None:
    override = os.environ.get("MGIAUDIT_BWRAP_BIN", "").strip()
    if override:
        path = Path(override).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        return None
    return shutil.which("bwrap")


def _mask_args(path: Path) -> list[str]:
    try:
        resolved = path.resolve()
    except OSError:
        return []
    if not resolved.exists():
        return []
    if resolved.is_dir():
        return ["--tmpfs", str(resolved)]
    return ["--ro-bind", "/dev/null", str(resolved)]


def _masked_paths(workspace: Path) -> list[Path]:
    candidates: list[Path] = [
        Path.home(),
        Path("/home"),
        Path("/root"),
        Path("/mnt"),
        Path("/media"),
        Path("/srv"),
        Path("/var/tmp"),
        Path("/run/user"),
        Path("/etc/ssh"),
        Path("/etc/shadow"),
        Path("/etc/gshadow"),
        Path("/etc/sudoers"),
        Path("/etc/sudoers.d"),
        Path("/etc/ssl/private"),
    ]
    project_root = Path(__file__).resolve().parents[2]
    candidates.append(project_root)
    try:
        candidates.append(_desktop_home())
    except Exception:  # noqa: BLE001
        pass
    resolved_dirs: list[Path] = []
    resolved_files: list[Path] = []
    for item in candidates:
        try:
            path = item.resolve()
        except OSError:
            continue
        if not path.exists() or path == Path("/"):
            continue
        # Never mask paths inside the workspace; ancestors such as the
        # desktop home are masked and the workspace is bind-mounted back at
        # /workspace afterwards.
        ws_real = workspace.resolve()
        if path == ws_real or ws_real in path.parents:
            continue
        if path.is_dir():
            if path not in resolved_dirs:
                resolved_dirs.append(path)
        elif path not in resolved_files:
            resolved_files.append(path)
    # Drop paths nested inside another masked directory: a tmpfs over the
    # ancestor already hides them and nested mounts would fail to resolve.
    result: list[Path] = []
    for path in resolved_dirs + resolved_files:
        if any(other != path and other in path.parents for other in resolved_dirs):
            continue
        result.append(path)
    return result


def _sandbox_root_mount_args() -> list[str]:
    """Build a minimal writable root with read-only system directories.

    ``--ro-bind / /`` makes the whole root read-only, so bubblewrap cannot
    create a new ``/workspace`` mount point (it would fail with ``Can't mkdir
    /workspace: Read-only file system``).  Instead mount a fresh tmpfs as ``/``
    (writable, so ``/workspace`` can be created) and expose only the needed
    system directories read-only.
    """
    args: list[str] = ["--tmpfs", "/"]
    usr = Path("/usr")
    if usr.is_dir():
        args += ["--ro-bind", "/usr", "/usr"]
    for name in ("etc", "var", "opt"):
        path = Path("/") / name
        if path.is_dir() and not path.is_symlink():
            args += ["--ro-bind", str(path), str(path)]
    for name in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
        path = Path("/") / name
        if path.is_symlink():
            try:
                target = os.readlink(path)
            except OSError:
                continue
            args += ["--symlink", target, str(path)]
        elif path.is_dir():
            args += ["--ro-bind", str(path), str(path)]
    return args


@functools.lru_cache(maxsize=1)
def _user_site_mount_args() -> tuple[str, ...]:
    """Expose the user-level Python packages read-only inside the sandbox.

    The host's system ``python3`` keeps ``openpyxl`` / ``xlsxwriter`` etc. in
    the user site-packages directory (under ``$HOME``, which is masked inside
    the sandbox).  Bind that package directory read-only onto the system
    ``purelib`` path so sandboxed scripts can generate real ``.xlsx`` files.
    """
    python = shutil.which("python3", path="/usr/local/bin:/usr/bin:/bin")
    if not python:
        return ()
    try:
        proc = subprocess.run(
            [
                python,
                "-c",
                "import site, sysconfig; print(site.getusersitepackages()); "
                "print(sysconfig.get_paths()['purelib'])",
            ],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if proc.returncode != 0:
        return ()
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return ()
    user_site = Path(lines[0])
    purelib = Path(lines[1])
    try:
        if not user_site.is_dir() or not purelib.is_dir():
            return ()
        if user_site.resolve() == purelib.resolve():
            return ()
    except OSError:
        return ()
    return ("--ro-bind", str(user_site), str(purelib))


def build_bwrap_command(
    workspace: Path,
    command: str,
    *,
    bwrap: str | None = None,
) -> list[str]:
    """Build the bubblewrap invocation for one sandboxed bash command."""
    binary = bwrap or bwrap_binary() or "bwrap"
    args: list[str] = [
        binary,
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        *_sandbox_root_mount_args(),
        *_user_site_mount_args(),
        "--tmpfs",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
    ]
    for path in _masked_paths(workspace):
        args += _mask_args(path)
    args += [
        "--bind",
        str(workspace.resolve()),
        _SANDBOX_TOP,
        "--chdir",
        _SANDBOX_TOP,
        "--clearenv",
        "--setenv",
        "PATH",
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "--setenv",
        "HOME",
        _SANDBOX_TOP,
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "TMP",
        "/tmp",
        "--setenv",
        "TEMP",
        "/tmp",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "LC_ALL",
        "C.UTF-8",
        "--setenv",
        "TERM",
        "dumb",
        "--setenv",
        "PYTHONNOUSERSITE",
        "1",
        "--setenv",
        "PYTHONDONTWRITEBYTECODE",
        "1",
        "--setenv",
        "OPENBLAS_NUM_THREADS",
        "1",
        "--setenv",
        "OMP_NUM_THREADS",
        "1",
        "--setenv",
        "TZ",
        "UTC",
        "/bin/bash",
        "-c",
        command,
    ]
    return args


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _run_sandboxed(
    cmd: list[str], *, timeout: float
) -> tuple[bytes, bytes, int, bool, bool]:
    """Run cmd, returning (stdout, stderr, returncode, timed_out, truncated)."""
    # Deliberately pass a minimal environment; the sandboxed shell gets its
    # environment from bwrap --clearenv / --setenv only.
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
    }
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            **popen_session_kwargs(),
        )
    except OSError as exc:
        raise SandboxUnavailable(f"无法启动 bubblewrap 沙盒：{exc}") from exc

    cap = MAX_BASH_OUTPUT
    lock = threading.Lock()
    chunks: dict[str, list[bytes]] = {"out": [], "err": []}
    totals: dict[str, int] = {"out": 0, "err": 0}
    state = {"truncated": False, "killed": False}

    def _kill() -> None:
        with lock:
            if state["killed"]:
                return
            state["killed"] = True
        kill_process_tree(proc)

    def _reader(stream: Any, key: str) -> None:
        try:
            while True:
                data = stream.read(4096)
                if not data:
                    break
                with lock:
                    total = totals[key]
                    if total < cap:
                        chunks[key].append(data[: cap - total])
                    totals[key] = total + len(data)
                    over = totals["out"] + totals["err"] > cap
                    if over:
                        state["truncated"] = True
                if over:
                    _kill()
                    # Continue draining so the process can exit.
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    threads = [
        threading.Thread(target=_reader, args=(proc.stdout, "out"), daemon=True),
        threading.Thread(target=_reader, args=(proc.stderr, "err"), daemon=True),
    ]
    for thread in threads:
        thread.start()
    timed_out = False
    deadline = time.monotonic() + max(1.0, float(timeout))
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _kill()
                break
            try:
                proc.wait(timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if proc.poll() is None:
            _kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for thread in threads:
            thread.join(timeout=5)
    with lock:
        out = b"".join(chunks["out"])
        err = b"".join(chunks["err"])
        truncated = bool(state["truncated"])
    return (
        out,
        err,
        int(proc.returncode if proc.returncode is not None else -1),
        timed_out,
        truncated,
    )


def _run_bash_runner(session_id: str, command: str, timeout: float) -> dict[str, Any]:
    from mgiaudit import sandbox_client

    start = time.monotonic()
    try:
        response = sandbox_client.submit(
            "bash",
            {"command": command},
            timeout=timeout,
            workspace_key=_session_key(session_id),
        )
    except TimeoutError as exc:
        raise SandboxUnavailable(str(exc)) from exc
    except sandbox_client.SandboxRunnerError as exc:
        raise SandboxUnavailable(f"容器沙箱不可用：{exc}") from exc
    if not response.get("ok"):
        raise SandboxUnavailable(str(response.get("error") or "沙箱执行失败"))
    duration_ms = int((time.monotonic() - start) * 1000)
    return {
        "ok": (not response.get("timed_out"))
        and (not response.get("truncated"))
        and int(response.get("returncode") or 0) == 0,
        "returncode": int(response.get("returncode") or 0),
        "stdout": str(response.get("stdout") or ""),
        "stderr": str(response.get("stderr") or ""),
        "timed_out": bool(response.get("timed_out")),
        "truncated": bool(response.get("truncated")),
        "sandbox": "container-runner",
        "cwd": _SANDBOX_TOP,
        "duration_ms": duration_ms,
    }


@_serialized
def run_bash(
    session_id: str,
    command: str,
    *,
    timeout: float = DEFAULT_BASH_TIMEOUT,
) -> dict[str, Any]:
    """Execute a bash command in bwrap or the configured container runner."""
    text = str(command or "")
    if not text.strip():
        raise SandboxError("command 不能为空。")
    if os.name == "nt":
        raise SandboxUnavailable(
            "Windows 原生环境不提供 shell 沙盒；请使用 sandbox_list / read / write / export 文件工具。"
            "Agent 生成的代码由 AppContainer 沙盒执行。"
        )
    try:
        seconds = float(timeout)
    except (TypeError, ValueError):
        seconds = DEFAULT_BASH_TIMEOUT
    seconds = max(1.0, min(MAX_BASH_TIMEOUT, seconds))
    workspace = workspace_dir(session_id)
    from mgiaudit import sandbox_client

    if sandbox_client.runner_enabled():
        return _run_bash_runner(session_id, text, seconds)
    binary = bwrap_binary()
    if not binary:
        raise SandboxUnavailable(
            "沙盒不可用：未找到 bubblewrap (bwrap)，已拒绝在宿主环境执行 bash。"
            "请在 Linux/WSL 安装 bubblewrap（例如 `sudo apt install bubblewrap`），"
            "或通过 WSL 运行 mgiaudit 后端；Windows 原生后端不提供非沙盒回退。"
        )
    cmd = build_bwrap_command(workspace, text, bwrap=binary)
    start = time.monotonic()
    out, err, returncode, timed_out, truncated = _run_sandboxed(cmd, timeout=seconds)
    duration_ms = int((time.monotonic() - start) * 1000)
    return {
        "ok": (not timed_out) and (not truncated) and returncode == 0,
        "returncode": returncode,
        "stdout": _decode(out),
        "stderr": _decode(err),
        "timed_out": timed_out,
        "truncated": truncated,
        "sandbox": "bwrap",
        "cwd": _SANDBOX_TOP,
        "duration_ms": duration_ms,
    }
