"""Windows AppContainer + Job Object sandbox for untrusted LLM code.

The Python package stays importable on Linux/WSL; all Win32 bindings are loaded
lazily inside :func:`available` / :func:`run_worker`.  The sandbox launch path is
fail-closed: if AppContainer profile creation, ACL setup, or process creation
fails, callers must reject execution instead of falling back to the host user.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_CREATE_NO_WINDOW = 0x08000000
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_FLAG_INHERIT = 0x00000001
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_STILL_ACTIVE = 259
_ALL_APPLICATION_PACKAGES_SID = "S-1-15-2-1"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_DEFAULT_MAX_MEMORY_MB = 4096
_DEFAULT_MAX_OUTPUT = 256 * 1024 * 1024


class AppContainerError(RuntimeError):
    """Base error for AppContainer sandbox setup or execution failures."""


class AppContainerUnavailable(AppContainerError):
    """AppContainer APIs are unavailable on this host."""


def available() -> bool:
    """Return True when the Win32 AppContainer sandbox can be attempted."""
    if os.name != "nt":
        return False
    try:
        _load_apis()
    except AppContainerUnavailable:
        return False
    return True


# ---------------------------------------------------------------------------
# Win32 bindings (loaded only on Windows)
# ---------------------------------------------------------------------------


class _APIs:
    pass


_API_CACHE: _APIs | None = None


def _load_apis() -> _APIs:
    global _API_CACHE
    if os.name != "nt":
        raise AppContainerUnavailable("AppContainer 仅在 Windows 原生环境可用。")
    if _API_CACHE is not None:
        return _API_CACHE

    from ctypes import wintypes

    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    class SECURITY_CAPABILITIES(ctypes.Structure):
        _fields_ = [
            ("AppContainerSid", ctypes.c_void_p),
            ("Capabilities", ctypes.POINTER(SID_AND_ATTRIBUTES)),
            ("CapabilityCount", wintypes.DWORD),
            ("Reserved", wintypes.DWORD),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.CreateAppContainerProfile.restype = ctypes.c_long
    userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    userenv.DeleteAppContainerProfile.restype = ctypes.c_long

    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi32.FreeSid.argtypes = [ctypes.c_void_p]
    advapi32.FreeSid.restype = ctypes.c_void_p
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None

    kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(SECURITY_ATTRIBUTES),
        wintypes.DWORD,
    ]
    kernel32.CreatePipe.restype = wintypes.BOOL
    kernel32.SetHandleInformation.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.SetHandleInformation.restype = wintypes.BOOL
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    apis = _APIs()
    apis.userenv = userenv
    apis.kernel32 = kernel32
    apis.advapi32 = advapi32
    apis.wintypes = wintypes
    apis.SECURITY_ATTRIBUTES = SECURITY_ATTRIBUTES
    apis.SECURITY_CAPABILITIES = SECURITY_CAPABILITIES
    apis.STARTUPINFOEXW = STARTUPINFOEXW
    apis.PROCESS_INFORMATION = PROCESS_INFORMATION
    apis.JOBOBJECT_EXTENDED_LIMIT_INFORMATION = JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _API_CACHE = apis
    return apis


# ---------------------------------------------------------------------------
# ACL helpers
# ---------------------------------------------------------------------------


def _icacls(*args: str) -> None:
    proc = subprocess.run(
        ["icacls", *args],
        capture_output=True,
        text=True,
        creationflags=_CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:500]
        raise AppContainerError(f"icacls 失败：{detail or '未知错误'}")


def _grant_runtime_read(path: Path) -> None:
    """Allow AppContainers to read the isolated Python runtime (cached)."""
    if not path.exists():
        return
    marker_path = (
        Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
        / "mgiaudit"
        / "appcontainer-runtime-acl.json"
    )
    target = str(path.resolve())
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        if not isinstance(marker, dict):
            marker = {}
    except (OSError, ValueError):
        marker = {}
    granted = set(str(item) for item in marker.get("paths") or [])
    if target not in granted:
        if path.is_dir():
            _icacls(
                target,
                "/grant",
                f"*{_ALL_APPLICATION_PACKAGES_SID}:(OI)(CI)(RX)",
                "/T",
                "/C",
                "/Q",
            )
        else:
            _icacls(
                target,
                "/grant",
                f"*{_ALL_APPLICATION_PACKAGES_SID}:(RX)",
                "/Q",
            )
        granted.add(target)
        try:
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text(
                json.dumps({"paths": sorted(granted)}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass


def _grant_profile_path(sid: str, path: Path, rights: str, *, recursive: bool) -> None:
    if not path.exists():
        return
    args = [str(path), "/grant", f"*{sid}:{rights}", "/Q"]
    if recursive and path.is_dir():
        args += ["/T", "/C"]
    _icacls(*args)


def _grant_traverse_ancestors(sid: str, path: Path) -> list[Path]:
    granted: list[Path] = []
    try:
        resolved = path.resolve()
    except OSError:
        return granted
    ancestors = list(resolved.parents)
    drive = resolved.anchor
    for ancestor in reversed(ancestors):
        if str(ancestor) in {drive, "/"} or ancestor == ancestor.parent:
            continue
        try:
            _icacls(str(ancestor), "/grant", f"*{sid}:(NP)(X)", "/Q")
            granted.append(ancestor)
        except AppContainerError:
            continue
    return granted


def _remove_grants(sid: str, paths: list[Path]) -> None:
    for path in paths:
        try:
            subprocess.run(
                ["icacls", str(path), "/remove:g", f"*{sid}", "/Q"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception:  # noqa: BLE001 - cleanup is best effort
            pass


# ---------------------------------------------------------------------------
# Process launch
# ---------------------------------------------------------------------------


def _make_env_block(env: dict[str, str]) -> ctypes.Array[Any]:
    entries = [
        f"{key}={value}"
        for key, value in sorted(env.items(), key=lambda item: item[0].casefold())
    ]
    text = "\0".join(entries) + "\0\0"
    return ctypes.create_unicode_buffer(text)


def _pipe(apis: _APIs) -> tuple[int, int]:
    read_handle = apis.wintypes.HANDLE()
    write_handle = apis.wintypes.HANDLE()
    sa = apis.SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(sa)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = True
    if not apis.kernel32.CreatePipe(
        ctypes.byref(read_handle), ctypes.byref(write_handle), ctypes.byref(sa), 0
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(read_handle.value), int(write_handle.value)


def _handle_to_file(handle: int, mode: str):
    import msvcrt

    flags = (os.O_WRONLY if "w" in mode else os.O_RDONLY) | getattr(
        os, "O_BINARY", 0
    )
    fd = msvcrt.open_osfhandle(handle, flags)
    return os.fdopen(fd, mode, buffering=0)


def _create_profile(apis: _APIs) -> tuple[str, ctypes.c_void_p, str]:
    name = f"mgiaudit.sandbox.{secrets.token_hex(6)}"
    sid_ptr = ctypes.c_void_p()
    hr = apis.userenv.CreateAppContainerProfile(
        name, "mgiaudit sandbox", "mgiaudit untrusted code sandbox", None, 0, ctypes.byref(sid_ptr)
    )
    if hr < 0:
        raise AppContainerUnavailable(
            f"无法创建 AppContainer 配置（HRESULT 0x{hr & 0xFFFFFFFF:08X}）。"
        )
    sid_string = ctypes.c_void_p()
    if not apis.advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_string)):
        apis.userenv.DeleteAppContainerProfile(name)
        raise AppContainerUnavailable("无法转换 AppContainer SID。")
    try:
        text = ctypes.wstring_at(sid_string.value)
    finally:
        apis.kernel32.LocalFree(sid_string)
    return name, sid_ptr, text


def run_worker(
    argv: list[str],
    *,
    payload: bytes,
    cwd: Path,
    read_paths: list[Path] | None = None,
    env: dict[str, str] | None = None,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    max_memory_mb: int = _DEFAULT_MAX_MEMORY_MB,
    max_output: int = _DEFAULT_MAX_OUTPUT,
) -> tuple[bytes, bytes, int, bool, bool]:
    """Run one untrusted command inside an AppContainer + Job Object.

    Returns ``(stdout, stderr, returncode, timed_out, truncated)``.  Raises
    :class:`AppContainerError` if any isolation step fails; callers must not
    fall back to a host subprocess.
    """
    if os.name != "nt":
        raise AppContainerUnavailable("AppContainer 仅在 Windows 原生环境可用。")
    apis = _load_apis()
    workdir = cwd.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    read_candidates = [Path(item).resolve() for item in (read_paths or [])]
    read_candidates.append(Path(argv[0]).resolve())
    present_read_paths = [p for p in read_candidates if p.exists()]
    for runtime_path in present_read_paths:
        directory = runtime_path.parent if runtime_path.is_file() else runtime_path
        try:
            _grant_runtime_read(directory)
        except AppContainerError:
            pass

    profile_name = ""
    sid_ptr: ctypes.c_void_p | None = None
    sid_string = ""
    job = None
    process_info = apis.PROCESS_INFORMATION()
    created = False
    attribute_buffer = None
    attribute_initialized = False
    child_handles: list[int] = []
    parent_handles: list[int] = []
    parent_files: dict[str, Any] = {}
    granted_ancestors: list[Path] = []
    workdir_created = False
    old_process_handle = None
    old_thread_handle = None
    reader_threads: list[threading.Thread] = []
    writer_thread: threading.Thread | None = None
    try:
        profile_name, sid_ptr, sid_string = _create_profile(apis)
        # Temp directory must be writable by this exact AppContainer profile.
        if not workdir.exists():
            workdir.mkdir(parents=True, exist_ok=True)
            workdir_created = True
        granted_ancestors = _grant_traverse_ancestors(sid_string, workdir)
        _grant_profile_path(sid_string, workdir, "(OI)(CI)M", recursive=True)

        job = apis.kernel32.CreateJobObjectW(None, None)
        if not job:
            raise AppContainerError(f"CreateJobObjectW 失败：{ctypes.WinError(ctypes.get_last_error())}")
        job_info = apis.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limit_bytes = max(256, int(max_memory_mb)) * 1024 * 1024
        job_info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            | _JOB_OBJECT_LIMIT_JOB_MEMORY
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        )
        job_info.BasicLimitInformation.ActiveProcessLimit = 32
        job_info.JobMemoryLimit = limit_bytes
        job_info.ProcessMemoryLimit = limit_bytes
        if not apis.kernel32.SetInformationJobObject(
            job,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(job_info),
            ctypes.sizeof(job_info),
        ):
            raise AppContainerError(
                f"SetInformationJobObject 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )

        stdin_r, stdin_w = _pipe(apis)
        stdout_r, stdout_w = _pipe(apis)
        stderr_r, stderr_w = _pipe(apis)
        child_handles = [stdin_r, stdout_w, stderr_w]
        parent_handles = [stdin_w, stdout_r, stderr_r]
        for handle in parent_handles:
            apis.kernel32.SetHandleInformation(handle, _HANDLE_FLAG_INHERIT, 0)

        capabilities = apis.SECURITY_CAPABILITIES()
        capabilities.AppContainerSid = ctypes.c_void_p(sid_ptr.value)
        capabilities.Capabilities = None
        capabilities.CapabilityCount = 0
        capabilities.Reserved = 0

        attr_size = ctypes.c_size_t(0)
        apis.kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
        attribute_buffer = ctypes.create_string_buffer(attr_size.value)
        attr_ptr = ctypes.cast(attribute_buffer, ctypes.c_void_p)
        if not apis.kernel32.InitializeProcThreadAttributeList(
            attr_ptr, 2, 0, ctypes.byref(attr_size)
        ):
            raise AppContainerError(
                f"InitializeProcThreadAttributeList 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )
        attribute_initialized = True
        if not apis.kernel32.UpdateProcThreadAttribute(
            attr_ptr,
            0,
            _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
            ctypes.byref(capabilities),
            ctypes.sizeof(capabilities),
            None,
            None,
        ):
            raise AppContainerError(
                f"UpdateProcThreadAttribute(SECURITY_CAPABILITIES) 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )
        handle_array = (apis.wintypes.HANDLE * len(child_handles))(*child_handles)
        if not apis.kernel32.UpdateProcThreadAttribute(
            attr_ptr,
            0,
            _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            ctypes.cast(handle_array, ctypes.c_void_p),
            ctypes.sizeof(handle_array),
            None,
            None,
        ):
            raise AppContainerError(
                f"UpdateProcThreadAttribute(HANDLE_LIST) 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )

        startup = apis.STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(apis.STARTUPINFOEXW)
        startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
        startup.StartupInfo.hStdInput = stdin_r
        startup.StartupInfo.hStdOutput = stdout_w
        startup.StartupInfo.hStdError = stderr_w
        startup.lpAttributeList = ctypes.cast(attribute_buffer, ctypes.c_void_p)

        cmdline = subprocess.list2cmdline([str(item) for item in argv])
        cmdline_buf = ctypes.create_unicode_buffer(cmdline)
        env = dict(env or {})
        env.setdefault("SystemRoot", os.environ.get("SystemRoot", r"C:\Windows"))
        env.setdefault("WINDIR", env["SystemRoot"])
        env.setdefault("TEMP", str(workdir))
        env.setdefault("TMP", str(workdir))
        env.setdefault("TMPDIR", str(workdir))
        env.setdefault("HOME", str(workdir))
        env.setdefault("USERPROFILE", str(workdir))
        env_block = _make_env_block(env)

        flags = (
            _EXTENDED_STARTUPINFO_PRESENT
            | _CREATE_UNICODE_ENVIRONMENT
            | _CREATE_NO_WINDOW
            | _CREATE_SUSPENDED
        )
        ok = apis.kernel32.CreateProcessW(
            str(Path(argv[0])),
            cmdline_buf,
            None,
            None,
            True,
            flags,
            ctypes.cast(env_block, ctypes.c_void_p),
            str(workdir),
            ctypes.byref(startup),
            ctypes.byref(process_info),
        )
        if not ok:
            raise AppContainerError(
                f"CreateProcessW 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )
        created = True
        old_process_handle = process_info.hProcess
        old_thread_handle = process_info.hThread
        for handle in child_handles:
            apis.kernel32.CloseHandle(handle)
        child_handles = []
        if not apis.kernel32.AssignProcessToJobObject(job, process_info.hProcess):
            raise AppContainerError(
                f"AssignProcessToJobObject 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )

        stdin_file = _handle_to_file(parent_handles[0], "wb")
        stdout_file = _handle_to_file(parent_handles[1], "rb")
        stderr_file = _handle_to_file(parent_handles[2], "rb")
        parent_files = {
            "stdin": stdin_file,
            "stdout": stdout_file,
            "stderr": stderr_file,
        }
        # msvcrt.open_osfhandle takes ownership of these handles.
        parent_handles = []

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        totals = {"out": 0, "err": 0}
        state = {"truncated": False}

        def _reader(stream, key: str, target: list[bytes]) -> None:
            try:
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    total = totals["out"] + totals["err"]
                    if total < max_output:
                        allowed = max_output - total
                        data = chunk[:allowed]
                        if data:
                            target.append(data)
                        totals[key] += len(data)
                    if total + len(chunk) > max_output:
                        state["truncated"] = True
                        if job:
                            apis.kernel32.TerminateJobObject(job, 137)
            except Exception:  # noqa: BLE001
                pass
            finally:
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass

        def _writer() -> None:
            try:
                stdin_file.write(payload)
            except Exception:  # noqa: BLE001 - child may exit early
                pass
            finally:
                try:
                    stdin_file.close()
                except Exception:  # noqa: BLE001
                    pass

        reader_threads = [
            threading.Thread(target=_reader, args=(stdout_file, "out", out_chunks), daemon=True),
            threading.Thread(target=_reader, args=(stderr_file, "err", err_chunks), daemon=True),
        ]
        for thread in reader_threads:
            thread.start()
        writer_thread = threading.Thread(target=_writer, daemon=True)
        writer_thread.start()

        if apis.kernel32.ResumeThread(process_info.hThread) == 0xFFFFFFFF:
            raise AppContainerError(
                f"ResumeThread 失败：{ctypes.WinError(ctypes.get_last_error())}"
            )
        deadline = time.monotonic() + max(1.0, float(timeout))
        timed_out = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                apis.kernel32.TerminateJobObject(job, 124)
                break
            result = apis.kernel32.WaitForSingleObject(
                process_info.hProcess, int(min(0.2, remaining) * 1000) or 1
            )
            if result == _WAIT_OBJECT_0:
                break
            if result != _WAIT_TIMEOUT:
                break
        terminate_wait = time.monotonic() + 5.0
        while time.monotonic() < terminate_wait:
            result = apis.kernel32.WaitForSingleObject(process_info.hProcess, 100)
            if result == _WAIT_OBJECT_0:
                break
        if writer_thread is not None:
            writer_thread.join(timeout=5)
        for thread in reader_threads:
            thread.join(timeout=5)
        exit_code = apis.wintypes.DWORD(0)
        apis.kernel32.GetExitCodeProcess(
            process_info.hProcess, ctypes.byref(exit_code)
        )
        returncode = int(exit_code.value)
        if timed_out:
            returncode = 124
        return (
            b"".join(out_chunks),
            b"".join(err_chunks),
            returncode,
            timed_out,
            bool(state["truncated"]),
        )
    finally:
        if created and job:
            apis.kernel32.TerminateJobObject(job, 1)
        if writer_thread is not None:
            writer_thread.join(timeout=5)
        for thread in reader_threads:
            thread.join(timeout=5)
        if attribute_initialized and attribute_buffer is not None:
            apis.kernel32.DeleteProcThreadAttributeList(
                ctypes.cast(attribute_buffer, ctypes.c_void_p)
            )
        for handle in child_handles:
            apis.kernel32.CloseHandle(handle)
        for handle in parent_handles:
            apis.kernel32.CloseHandle(handle)
        for stream in parent_files.values():
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass
        if created:
            if old_process_handle:
                apis.kernel32.CloseHandle(old_process_handle)
            if old_thread_handle:
                apis.kernel32.CloseHandle(old_thread_handle)
        elif old_process_handle:
            apis.kernel32.CloseHandle(old_process_handle)
        if job:
            apis.kernel32.CloseHandle(job)
        if profile_name:
            if sid_string:
                _remove_grants(sid_string, granted_ancestors + [workdir])
            try:
                apis.userenv.DeleteAppContainerProfile(profile_name)
            except Exception:  # noqa: BLE001
                pass
        if sid_ptr is not None:
            try:
                apis.advapi32.FreeSid(sid_ptr)
            except Exception:  # noqa: BLE001
                pass
        if workdir_created:
            shutil.rmtree(workdir, ignore_errors=True)
