"""Client side of the isolated container sandbox runner.

The web deployment runs LLM-generated code and shell commands in a separate
``sandbox`` container with no network and no access to the app's secrets.  The
two processes exchange job files through a shared volume configured by
``MGIAUDIT_SANDBOX_JOBS``.
"""

from __future__ import annotations

import os
import pickle
import secrets
import time
from pathlib import Path
from typing import Any


class SandboxRunnerError(RuntimeError):
    """The runner job could not be queued, completed, or decoded."""


def jobs_root() -> Path | None:
    raw = os.environ.get("MGIAUDIT_SANDBOX_JOBS", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def runner_enabled() -> bool:
    return jobs_root() is not None


def _atomic_pickle(path: Path, value: Any) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as handle:
            pickle.dump(value, handle, protocol=5)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def submit(
    kind: str,
    payload: Any,
    *,
    timeout: float,
    workspace_key: str = "",
    wait_grace: float = 20.0,
) -> dict[str, Any]:
    """Queue one job for the runner and wait for its response."""
    root = jobs_root()
    if root is None:
        raise SandboxRunnerError("未配置 MGIAUDIT_SANDBOX_JOBS，容器沙箱不可用。")
    requests_dir = root / "requests"
    responses_dir = root / "responses"
    requests_dir.mkdir(parents=True, exist_ok=True)
    responses_dir.mkdir(parents=True, exist_ok=True)
    job_id = secrets.token_hex(12)
    request_path = requests_dir / f"{job_id}.req"
    response_path = responses_dir / f"{job_id}.res"
    _atomic_pickle(
        request_path,
        {
            "job_id": job_id,
            "kind": str(kind),
            "payload": payload,
            "timeout": float(timeout),
            "workspace_key": str(workspace_key or ""),
        },
    )
    deadline = time.monotonic() + max(1.0, float(timeout)) + max(0.5, float(wait_grace))
    try:
        while True:
            if response_path.is_file():
                try:
                    with open(response_path, "rb") as handle:
                        response = pickle.load(handle)  # noqa: S301 - trusted local runner
                except (OSError, EOFError, pickle.UnpicklingError) as exc:
                    raise SandboxRunnerError(f"沙箱返回数据损坏：{exc}") from exc
                if not isinstance(response, dict):
                    raise SandboxRunnerError("沙箱返回格式错误。")
                return response
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"沙箱执行超过 {float(timeout):.0f} 秒，已放弃等待。"
                )
            time.sleep(0.05)
    finally:
        for path in (request_path, response_path):
            try:
                path.unlink()
            except OSError:
                pass
