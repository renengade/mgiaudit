"""End-to-end tests for the container sandbox runner protocol (Linux)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

from mgiaudit import agent_sandbox, sandbox_client
from mgiaudit.executor import CodeRejected, run_code


@pytest.fixture()
def runner_env(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("container runner is exercised on Linux")
    jobs = tmp_path / "jobs"
    workspaces = tmp_path / "workspaces"
    jobs.mkdir()
    workspaces.mkdir()
    env = {
        **os.environ,
        "MGIAUDIT_SANDBOX_JOBS": str(jobs),
        "MGIAUDIT_SANDBOX_WORKSPACE_DIR": str(workspaces),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "mgiaudit.sandbox_runner"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.time() + 10
    while time.time() < deadline and not (jobs / "requests").is_dir():
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    if proc.poll() is not None:
        out, err = proc.communicate(timeout=5)
        raise AssertionError(f"runner exited early: {out!r} {err!r}")
    monkeypatch.setenv("MGIAUDIT_SANDBOX_JOBS", str(jobs))
    monkeypatch.setenv("MGIAUDIT_SANDBOX_WORKSPACE_DIR", str(workspaces))
    try:
        yield jobs, workspaces
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_runner_executes_code_and_returns_dataframe(runner_env):
    df = pd.DataFrame({"部门": ["A", "A", "B"], "金额": [10.0, 20.0, 5.0]})
    result, warnings, logs = run_code(
        "result = df.groupby('部门', as_index=False)['金额'].sum()",
        df,
        {},
        {},
        timeout=45,
        sandbox="runner",
    )
    assert warnings == []
    assert "[sandbox] container runner" in logs
    assert result.to_dict("records") == [
        {"部门": "A", "金额": 30.0},
        {"部门": "B", "金额": 5.0},
    ]


def test_runner_rejects_disallowed_code(runner_env):
    df = pd.DataFrame({"a": [1]})
    with pytest.raises(CodeRejected):
        run_code(
            "import os\nresult = os.getcwd()",
            df,
            {},
            {},
            timeout=10,
            sandbox="runner",
        )


def test_runner_executes_sandbox_bash_and_shares_workspace(runner_env):
    _jobs, workspaces = runner_env
    session_id = "ses_runner_bash"
    response = agent_sandbox.run_bash(
        session_id, "printf 'hello from runner' > note.txt && cat note.txt", timeout=10
    )
    assert response["ok"] is True
    assert response["stdout"] == "hello from runner"
    assert response["sandbox"] == "container-runner"
    workspace = agent_sandbox.workspace_dir(session_id)
    assert workspace.is_relative_to(workspaces.resolve())
    assert (workspace / "note.txt").read_text(encoding="utf-8") == "hello from runner"


def test_runner_client_reports_timeout(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    monkeypatch.setenv("MGIAUDIT_SANDBOX_JOBS", str(jobs))
    # No runner process: submission must fail closed instead of hanging forever.
    with pytest.raises(TimeoutError):
        sandbox_client.submit("code", b"x", timeout=1, wait_grace=1)


def test_sandbox_job_transport_is_json_not_pickle(tmp_path, monkeypatch):
    import pickle

    from mgiaudit import sandbox_proto

    raw = sandbox_proto.dumps({"ok": True, "out": b"hello"})
    assert raw.startswith(b"{")
    assert sandbox_proto.loads(raw) == {"ok": True, "out": b"hello"}

    jobs = tmp_path / "jobs"
    (jobs / "responses").mkdir(parents=True)
    monkeypatch.setenv("MGIAUDIT_SANDBOX_JOBS", str(jobs))
    monkeypatch.setattr(sandbox_client.secrets, "token_hex", lambda n=24: "abc123")
    (jobs / "responses" / "abc123.res").write_bytes(
        pickle.dumps({"ok": True, "stdout": "forged"})
    )
    with pytest.raises(sandbox_client.SandboxRunnerError):
        sandbox_client.submit("bash", {"command": "echo hi"}, timeout=1, wait_grace=1)
