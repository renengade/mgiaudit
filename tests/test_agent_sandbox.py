"""Tests for the sandboxed read/write/bash MCP tools used by the OpenCode agent."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from mgiaudit import agent_sandbox
from mgiaudit.desktop import app as desktop_app


@pytest.fixture()
def sandbox_home(tmp_path, monkeypatch):
    home = tmp_path / "desktop-home"
    home.mkdir()
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(home))
    # Force fail-closed tests to be independent of a host bwrap install.
    monkeypatch.setenv("MGIAUDIT_BWRAP_BIN", str(tmp_path / "no-bwrap"))
    return home


def test_sandbox_write_read_list_and_cleanup(sandbox_home):
    workspace = agent_sandbox.workspace_dir("ses_test_1")
    assert workspace.is_dir()
    assert agent_sandbox.session_dir("ses_test_1").parent == sandbox_home / "sandbox"

    written = agent_sandbox.write_file(
        "ses_test_1", "notes/report.md", "first line\nsecond line\nthird line\n"
    )
    assert written["path"] == "notes/report.md"
    assert written["bytes"] > 0
    assert written["workspace"] == "/workspace"
    assert (workspace / "notes" / "report.md").read_text(encoding="utf-8") == (
        "first line\nsecond line\nthird line\n"
    )

    read = agent_sandbox.read_file("ses_test_1", "notes/report.md", offset=2, limit=1)
    assert read["total_lines"] == 3
    assert read["lines"] == 1
    assert read["truncated"] is True
    assert "2: second line" in read["content"]
    assert "third line" not in read["content"]
    assert "first line" not in read["content"]

    appended = agent_sandbox.write_file(
        "ses_test_1", "notes/report.md", "fourth line\n", append=True
    )
    assert appended["appended"] is True
    assert (
        "fourth line"
        in agent_sandbox.read_file("ses_test_1", "notes/report.md")["content"]
    )

    listing = agent_sandbox.list_files("ses_test_1", recursive=True)
    paths = [item["path"] for item in listing["entries"]]
    assert "notes" in paths and "notes/report.md" in paths
    assert listing["entries"][-1]["type"] == "file"

    # Session directories are isolated and created lazily.
    assert agent_sandbox.list_files("ses_test_2")["entries"] == []
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_test_2", "notes/report.md")

    agent_sandbox.clear_session("ses_test_1")
    assert not agent_sandbox.session_dir("ses_test_1").exists()
    # Clearing an unknown session is harmless.
    agent_sandbox.clear_session("ses_missing")
    agent_sandbox.clear_session("")
    assert not agent_sandbox.session_dir("ses_missing").exists()


def test_sandbox_rejects_escapes_and_symlinks(sandbox_home, tmp_path):
    workspace = agent_sandbox.workspace_dir("ses_escape")
    outside = tmp_path / "outside.txt"
    outside.write_text("TOP SECRET", encoding="utf-8")

    for bad in (
        "../outside.txt",
        "/etc/passwd",
        "a/../../outside.txt",
        "..\\outside.txt",
        "file:stream.txt",
        "CON.txt",
        "dir./note.md",
        "trail /note.md",
        "bad?name.txt",
        "C:\\Windows\\win.ini",
    ):
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.write_file("ses_escape", bad, "x")
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.read_file("ses_escape", bad)
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.list_files("ses_escape", bad)

    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.write_file("ses_escape", "", "x")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_escape", "")

    # Symlinks pointing outside the workspace must not work for read or write.
    (workspace / "link.txt").symlink_to(outside)
    assert "link.txt" not in [
        item["path"] for item in agent_sandbox.list_files("ses_escape")["entries"]
    ]
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_escape", "link.txt")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.write_file("ses_escape", "link.txt", "overwrite")
    assert outside.read_text(encoding="utf-8") == "TOP SECRET"

    # Symlink directory escape and NUL bytes are rejected too.
    (workspace / "dirlink").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.write_file("ses_escape", "dirlink/evil.txt", "x")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.write_file("ses_escape", "a\x00b.txt", "x")
    assert not (tmp_path / "evil.txt").exists()

    # Missing session IDs fail closed.
    for call in (
        lambda: agent_sandbox.list_files(""),
        lambda: agent_sandbox.read_file("", "x.txt"),
        lambda: agent_sandbox.write_file("", "x.txt", "x"),
        lambda: agent_sandbox.run_bash("", "echo hi"),
    ):
        with pytest.raises(agent_sandbox.SandboxError):
            call()


def test_sandbox_rejects_binary_and_oversized_reads(sandbox_home):
    workspace = agent_sandbox.workspace_dir("ses_files")
    (workspace / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_files", "bin.dat")
    (workspace / "big.txt").write_text(
        "x" * (agent_sandbox.MAX_READ_BYTES + 1), encoding="utf-8"
    )
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_files", "big.txt")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.write_file(
            "ses_files", "too-big.txt", "y" * (agent_sandbox.MAX_WRITE_BYTES + 1)
        )
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.read_file("ses_files", "missing.txt")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.list_files("ses_files", "missing-dir")


def test_sandbox_bash_fails_closed_without_bubblewrap(sandbox_home):
    workspace = agent_sandbox.workspace_dir("ses_nobwrap")
    with pytest.raises(agent_sandbox.SandboxUnavailable) as excinfo:
        agent_sandbox.run_bash("ses_nobwrap", "touch pwned.txt")
    assert "bubblewrap" in str(excinfo.value)
    assert not (workspace / "pwned.txt").exists()

    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.run_bash("ses_nobwrap", "   ")


def _fake_bwrap(tmp_path: Path, log_path: Path) -> Path:
    script = tmp_path / "fake-bwrap"
    script.write_text(
        f"""#!{sys.executable}
import json, os, subprocess, sys
args = sys.argv[1:]
with open({str(log_path)!r}, "w", encoding="utf-8") as handle:
    json.dump({{"args": args, "env_keys": sorted(os.environ.keys())}}, handle)
try:
    index = args.index("--bind")
    workspace = args[index + 1]
except ValueError:
    workspace = "/tmp"
env = {{"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": workspace, "LANG": "C.UTF-8", "TMPDIR": "/tmp"}}
proc = subprocess.run(["/bin/bash", "-c", args[-1]], cwd=workspace, env=env)
sys.exit(proc.returncode)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_sandbox_bash_uses_isolated_bwrap_command(sandbox_home, tmp_path, monkeypatch):
    log_path = tmp_path / "bwrap-argv.json"
    fake = _fake_bwrap(tmp_path, log_path)
    monkeypatch.setenv("MGIAUDIT_BWRAP_BIN", str(fake))
    monkeypatch.setenv("MGIAUDIT_SECRET_TEST_VALUE", "do-not-leak")
    workspace = agent_sandbox.workspace_dir("ses_bash")

    result = agent_sandbox.run_bash(
        "ses_bash", "printf 'hello sandbox\\n'; echo 'created' > out.txt"
    )
    assert result["ok"] is True, result
    assert result["sandbox"] == "bwrap"
    assert result["returncode"] == 0
    assert result["stdout"] == "hello sandbox\n"
    assert result["timed_out"] is False and result["truncated"] is False
    assert (workspace / "out.txt").read_text(encoding="utf-8") == "created\n"

    logged = json.loads(log_path.read_text(encoding="utf-8"))
    args = logged["args"]
    assert "--unshare-net" in args
    assert "--unshare-pid" in args
    assert "--cap-drop" in args and "ALL" in args
    # Minimal writable tmpfs root with read-only system binds so /workspace
    # can be created inside the sandbox (no read-only-root mkdir failure).
    assert args[:2] == ["--unshare-net", "--unshare-pid"]
    assert args[args.index("--tmpfs") : args.index("--tmpfs") + 2] == [
        "--tmpfs",
        "/",
    ]
    assert "--ro-bind" in args and args[args.index("--ro-bind") + 1 :][:2] == [
        "/usr",
        "/usr",
    ]
    assert not any(args[i : i + 3] == ["--ro-bind", "/", "/"] for i in range(len(args)))
    assert args[args.index("--bind") + 1 : args.index("--bind") + 3] == [
        str(workspace.resolve()),
        "/workspace",
    ]
    assert "--clearenv" in args
    assert "--setenv" in args
    assert "HOME" in args and "/workspace" in args
    # The workspace is masked via its ancestors and then re-bound at /workspace.
    assert str(workspace) not in [
        args[i + 1] for i, item in enumerate(args) if item == "--tmpfs"
    ]
    assert "--tmpfs" in args
    # Command is passed as the final argument to /bin/bash -c.
    assert args[-3:] == [
        "/bin/bash",
        "-c",
        "printf 'hello sandbox\\n'; echo 'created' > out.txt",
    ]
    # The bwrap process itself receives only PATH/LANG; host secrets never leak.
    assert "MGIAUDIT_SECRET_TEST_VALUE" not in logged["env_keys"]
    assert set(logged["env_keys"]) <= {"PATH", "LANG"}
    assert "do-not-leak" not in json.dumps(logged)

    # Non-zero exit codes are reported as structured results rather than exceptions.
    failed = agent_sandbox.run_bash("ses_bash", "echo oops >&2; exit 7")
    assert failed["ok"] is False
    assert failed["returncode"] == 7
    assert failed["stderr"] == "oops\n"


def test_sandbox_bash_timeout_and_output_cap(sandbox_home, tmp_path, monkeypatch):
    log_path = tmp_path / "bwrap-argv.json"
    fake = _fake_bwrap(tmp_path, log_path)
    monkeypatch.setenv("MGIAUDIT_BWRAP_BIN", str(fake))

    started = time.monotonic()
    timed = agent_sandbox.run_bash("ses_limits", "sleep 5", timeout=1)
    elapsed = time.monotonic() - started
    assert timed["timed_out"] is True
    assert timed["ok"] is False
    assert elapsed < 4.0

    capped = agent_sandbox.run_bash(
        "ses_limits",
        f"{sys.executable} -c \"print('x' * 300000)\"",
        timeout=10,
    )
    assert capped["truncated"] is True
    assert capped["ok"] is False
    assert len(capped["stdout"].encode("utf-8")) <= agent_sandbox.MAX_BASH_OUTPUT


def test_mcp_tool_call_dispatches_sandbox_tools(sandbox_home):
    def call(name: str, arguments: dict, session_id: str | None = "ses_mcp_1"):
        payload = {"name": name, "arguments": arguments}
        if session_id is not None:
            payload["session_id"] = session_id
        return desktop_app.mcp_tool_call(None, payload)  # type: ignore[arg-type]

    written = call(
        "mgiaudit_sandbox_write",
        {"path": "docs/summary.md", "content": "# Summary\nok\n"},
    )
    assert written["isError"] is False, written
    parsed = json.loads(written["content"][0]["text"])
    assert parsed["path"] == "docs/summary.md"

    read = call("mgiaudit_sandbox_read", {"path": "docs/summary.md"})
    assert read["isError"] is False
    assert "1: # Summary" in json.loads(read["content"][0]["text"])["content"]

    listed = call("mgiaudit_sandbox_list", {"path": "docs"})
    assert listed["isError"] is False
    assert (
        json.loads(listed["content"][0]["text"])["entries"][0]["path"]
        == "docs/summary.md"
    )

    escape = call("mgiaudit_sandbox_read", {"path": "../../etc/passwd"})
    assert escape["isError"] is True
    assert "SandboxError" in escape["content"][0]["text"]

    # Missing session ID is rejected rather than sharing a default workspace.
    no_session = call("mgiaudit_sandbox_list", {}, session_id=None)
    assert no_session["isError"] is True
    assert "会话 ID" in no_session["content"][0]["text"]

    # bash fails closed when bubblewrap is unavailable.
    bash = call("mgiaudit_sandbox_bash", {"command": "echo hi"})
    assert bash["isError"] is True
    assert "SandboxUnavailable" in bash["content"][0]["text"]
    assert "bubblewrap" in bash["content"][0]["text"]


def test_sandbox_export_to_workspace_is_controlled(sandbox_home, tmp_path, monkeypatch):
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir()
    agent_sandbox.write_file("ses_export", "out/report.md", "hello export\n")

    exported = agent_sandbox.export_to_workspace(
        "ses_export", real_workspace, "out/report.md"
    )
    assert exported["path"] == "report.md"
    assert exported["name"] == "report.md"
    assert exported["source_path"] == "out/report.md"
    assert exported["size"] == len("hello export\n".encode("utf-8"))
    assert exported["overwritten"] is False
    assert (real_workspace / "report.md").read_text(encoding="utf-8") == (
        "hello export\n"
    )

    # Default is no overwrite; explicit name / overwrite works.
    agent_export = agent_sandbox.export_to_workspace(
        "ses_export", real_workspace, "out/report.md", name="导出报告.md"
    )
    assert agent_export["overwritten"] is False
    assert (real_workspace / "导出报告.md").is_file()
    agent_sandbox.write_file("ses_export", "out/report.md", "changed\n")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.export_to_workspace(
            "ses_export", real_workspace, "out/report.md", name="导出报告.md"
        )
    assert (real_workspace / "导出报告.md").read_text(encoding="utf-8") == (
        "hello export\n"
    )
    replaced = agent_sandbox.export_to_workspace(
        "ses_export",
        real_workspace,
        "out/report.md",
        name="导出报告.md",
        overwrite=True,
    )
    assert replaced["overwritten"] is True
    assert (real_workspace / "导出报告.md").read_text(encoding="utf-8") == "changed\n"

    # Bad target names and source paths are rejected.
    for bad_name in (
        "../escape.md",
        "sub/dir.md",
        ".hidden.md",
        "",
        "CON",
        "bad:name.md",
        "trail.",
    ):
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.export_to_workspace(
                "ses_export",
                real_workspace,
                "out/report.md",
                name=bad_name,
            )
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.export_to_workspace("ses_export", real_workspace, "out")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.export_to_workspace("ses_export", real_workspace, "../outside.md")
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.export_to_workspace("ses_export", real_workspace, "missing.md")

    # Symlink sources (escaping the sandbox) and symlink targets are rejected.
    sandbox_ws = agent_sandbox.workspace_dir("ses_export")
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    link = sandbox_ws / "link.md"
    try:
        link.symlink_to(outside)
    except OSError:
        pass
    else:
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.export_to_workspace("ses_export", real_workspace, "link.md")
        assert not (real_workspace / "link.md").exists()
    target_link = real_workspace / "tricky.md"
    keep = tmp_path / "keep.md"
    keep.write_text("keep", encoding="utf-8")
    try:
        target_link.symlink_to(keep)
    except OSError:
        pass
    else:
        with pytest.raises(agent_sandbox.SandboxError):
            agent_sandbox.export_to_workspace(
                "ses_export",
                real_workspace,
                "out/report.md",
                name="tricky.md",
                overwrite=True,
            )
        assert keep.read_text(encoding="utf-8") == "keep"

    # Export size limit and temp-file cleanup.
    big = sandbox_ws / "big.bin"
    big.write_bytes(b"x" * 2048)
    monkeypatch.setattr(agent_sandbox, "MAX_EXPORT_BYTES", 1024)
    with pytest.raises(agent_sandbox.SandboxError):
        agent_sandbox.export_to_workspace("ses_export", real_workspace, "big.bin")
    assert not (real_workspace / "big.bin").exists()
    assert not list(real_workspace.glob(".*.tmp"))

    # Optional transform runs before the file is published (used for local
    # token restoration of exported agent artifacts).
    agent_sandbox.write_file("ses_export", "raw.txt", "hello")
    transformed = agent_sandbox.export_to_workspace(
        "ses_export",
        real_workspace,
        "raw.txt",
        transform=lambda raw: b"X-" + raw,
    )
    assert transformed["size"] == len(b"X-hello")
    assert (real_workspace / "raw.txt").read_bytes() == b"X-hello"
