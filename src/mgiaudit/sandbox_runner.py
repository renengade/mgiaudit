"""Isolated sandbox runner process for the Docker Compose deployment.

Runs in its own container with no network and without the application's data
volume.  It watches ``MGIAUDIT_SANDBOX_JOBS/requests`` for small job files,
executes untrusted worker code or bash commands in short-lived subprocesses with
resource limits, and writes responses to ``MGIAUDIT_SANDBOX_JOBS/responses``.
"""

from __future__ import annotations

import concurrent.futures
import os
import pickle
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from mgiaudit.wincompat import kill_process_tree

MAX_WORKERS = 4
MAX_OUTPUT_BYTES = 64 * 1024 * 1024
_WORKSPACE_KEY_RE = re.compile(r"^[0-9a-f]{8,64}$")


def _minimal_env(home: str, scratch: str) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "USERPROFILE": home,
        "TMPDIR": scratch,
        "TEMP": scratch,
        "TMP": scratch,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "MPLBACKEND": "Agg",
        "TZ": "UTC",
    }


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    try:
        kill_process_tree(proc)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except OSError:
            pass


def _communicate(
    proc: subprocess.Popen[bytes], payload: bytes | None, timeout: float
) -> tuple[bytes, bytes, int, bool]:
    try:
        out, err = proc.communicate(input=payload, timeout=max(1.0, timeout))
        return out, err, int(proc.returncode or 0), False
    except subprocess.TimeoutExpired:
        _terminate(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            out, err = b"", b""
        return out or b"", err or b"", 124, True


def _run_code_job(job: dict[str, Any]) -> dict[str, Any]:
    payload = job.get("payload")
    if not isinstance(payload, (bytes, bytearray)):
        return {"ok": False, "error": "无效的代码执行负载。"}
    timeout = float(job.get("timeout") or 30.0)
    scratch = tempfile.mkdtemp(prefix="mgiaudit-code-")
    worker = Path(__file__).with_name("executor_worker.py")
    try:
        env = _minimal_env(scratch, scratch)
        proc = subprocess.Popen(
            [sys.executable, "-I", str(worker)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=scratch,
            env=env,
            start_new_session=True,
        )
        out, err, returncode, timed_out = _communicate(
            proc, bytes(payload), timeout + 5.0
        )
        return {
            "ok": True,
            "out": out,
            "err": err,
            "returncode": returncode,
            "timed_out": timed_out,
        }
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _workspace_root() -> Path:
    raw = os.environ.get("MGIAUDIT_SANDBOX_WORKSPACE_DIR", "").strip()
    root = Path(raw or "/sandbox/workspaces").expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _run_bash_job(job: dict[str, Any]) -> dict[str, Any]:
    key = str(job.get("workspace_key") or "").strip()
    if not _WORKSPACE_KEY_RE.fullmatch(key):
        return {"ok": False, "error": "无效的沙盒工作区标识。"}
    payload = job.get("payload")
    if not isinstance(payload, dict):
        return {"ok": False, "error": "无效的 bash 请求负载。"}
    command = str(payload.get("command") or "")
    if not command.strip():
        return {"ok": False, "error": "command 不能为空。"}
    timeout = float(job.get("timeout") or 60.0)
    workspace = _workspace_root() / key / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    scratch = workspace / ".tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    env = _minimal_env(str(workspace), str(scratch))
    proc = subprocess.Popen(
        ["/bin/bash", "-c", command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(workspace),
        env=env,
        start_new_session=True,
    )
    out, err, returncode, timed_out = _communicate(proc, None, timeout)
    truncated = len(out) > MAX_OUTPUT_BYTES or len(err) > MAX_OUTPUT_BYTES
    if truncated:
        out = out[:MAX_OUTPUT_BYTES]
        err = err[:MAX_OUTPUT_BYTES]
        returncode = 137
    return {
        "ok": True,
        "stdout": out.decode("utf-8", "replace"),
        "stderr": err.decode("utf-8", "replace"),
        "returncode": returncode,
        "timed_out": timed_out,
        "truncated": truncated,
    }


def _process_job(job: dict[str, Any]) -> dict[str, Any]:
    kind = str(job.get("kind") or "")
    if kind == "code":
        return _run_code_job(job)
    if kind == "bash":
        return _run_bash_job(job)
    return {"ok": False, "error": f"未知的沙箱任务类型：{kind}"}


def _write_response(path: Path, response: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as handle:
            pickle.dump(response, handle, protocol=5)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _run_claimed(claimed: Path, response_path: Path) -> None:
    try:
        with open(claimed, "rb") as handle:
            job = pickle.load(handle)  # noqa: S301 - trusted app process
        if not isinstance(job, dict):
            response: dict[str, Any] = {"ok": False, "error": "沙箱请求格式错误。"}
        else:
            response = _process_job(job)
    except Exception as exc:  # noqa: BLE001 - always answer the caller
        response = {"ok": False, "error": f"沙箱执行失败：{exc}"}
    finally:
        try:
            claimed.unlink()
        except OSError:
            pass

    _write_response(response_path, response)


def serve() -> int:
    root = Path(
        os.environ.get("MGIAUDIT_SANDBOX_JOBS", "/sandbox/jobs")
    ).expanduser().resolve()
    requests_dir = root / "requests"
    responses_dir = root / "responses"
    claimed_dir = root / "claimed"
    for path in (requests_dir, responses_dir, claimed_dir):
        path.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()

    def _stop(*_args: Any) -> None:
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS)
    futures: list[concurrent.futures.Future[Any]] = []
    print(f"[mgiaudit sandbox] watching {requests_dir}", flush=True)
    try:
        while not stop.is_set():
            try:
                entries = sorted(requests_dir.glob("*.req"), key=lambda p: p.name)
            except OSError:
                entries = []
            if not entries:
                time.sleep(0.05)
                continue
            for request_path in entries:
                job_id = request_path.name[: -len(".req")]
                claimed = claimed_dir / f"{job_id}.job"
                try:
                    os.replace(request_path, claimed)
                except OSError:
                    continue
                response_path = responses_dir / f"{job_id}.res"
                future = executor.submit(_run_claimed, claimed, response_path)
                futures.append(future)
            futures = [item for item in futures if not item.done()]
    finally:
        for future in futures:
            try:
                future.result(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        executor.shutdown(wait=True, cancel_futures=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
