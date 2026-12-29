"""Small cross-platform helpers for the desktop daemon on Windows and POSIX."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path
from typing import Any


def secure_fd(fd: int, path: str | Path | None = None, mode: int = 0o600) -> None:
    """Best-effort chmod for a just-created temporary file descriptor."""
    try:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(fd, mode)
        elif path is not None:
            os.chmod(path, mode)
    except OSError:
        pass


def popen_session_kwargs() -> dict[str, Any]:
    """Popen kwargs for detaching a child from the current terminal/process group."""
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": flags} if flags else {}
    return {"start_new_session": True}


def kill_process_tree(proc: Any, sig: int | None = None) -> None:
    """Kill a child process (and its process group/tree) without leaking it."""
    if proc is None:
        return
    pid = int(getattr(proc, "pid", 0) or 0)
    if os.name != "nt" and hasattr(os, "killpg"):
        try:
            os.killpg(pid, signal.SIGKILL if sig is None else sig)
            return
        except OSError:
            pass
    if os.name == "nt" and pid:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:  # noqa: BLE001 - fall through to proc.kill
            pass
    try:
        proc.kill()
    except OSError:
        pass
