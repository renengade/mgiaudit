"""Tests for the local (non-Docker) web launcher and self-update command."""

from __future__ import annotations

from pathlib import Path


def test_web_command_starts_daemon_and_prints_url(monkeypatch, capsys):
    from mgiaudit import cli
    from mgiaudit.desktop import app as desktop_app

    captured = {}

    def fake_ensure_daemon(*, config_path=None, host=None, port=None, timeout=25.0):
        captured.update({"config_path": config_path, "host": host, "port": port})
        return {
            "url": "http://127.0.0.1:12345/",
            "pid": 123,
            "host": "127.0.0.1",
            "port": 12345,
        }

    monkeypatch.setattr(desktop_app, "ensure_daemon", fake_ensure_daemon)
    monkeypatch.setattr(cli, "_can_open_browser", lambda: False)
    rc = cli.main(["web", "--no-browser", "--port", "8080"])
    assert rc == 0
    assert captured["port"] == 8080
    out = capsys.readouterr().out
    assert "http://127.0.0.1:12345/" in out
    assert "mgiaudit web --quit" in out


def test_web_quit_stops_daemon(monkeypatch, capsys):
    from mgiaudit import cli
    from mgiaudit.desktop import app as desktop_app

    monkeypatch.setattr(desktop_app, "request_shutdown", lambda: True)
    assert cli.main(["web", "--quit"]) == 0
    assert "已停止" in capsys.readouterr().out


def test_update_repo_runs_git_uv_npm_and_restart(tmp_path, monkeypatch, capsys):
    from mgiaudit import update

    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    sdk = root / "sdk-bridge"
    sdk.mkdir()
    (sdk / "package.json").write_text("{}", encoding="utf-8")
    (sdk / "package-lock.json").write_text("{}", encoding="utf-8")
    calls: list[tuple] = []

    def fake_quiet(cmd, cwd=None):
        calls.append(("quiet", list(cmd), str(cwd) if cwd else None))
        if "status" in cmd:
            return 0, ""
        if "rev-parse" in cmd:
            return 0, "abc123\n"
        return 0, ""

    def fake_run(cmd, cwd=None):
        calls.append(("run", list(cmd), str(cwd) if cwd else None))
        return 0

    restarted: list[bool] = []
    monkeypatch.setattr(update.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(update, "_quiet", fake_quiet)
    monkeypatch.setattr(update, "_run", fake_run)
    monkeypatch.setattr(
        update, "_restart_daemon_if_running", lambda: restarted.append(True)
    )

    assert update.update_repo(root) == 0
    run_cmds = [item[1] for item in calls if item[0] == "run"]
    assert any("pull" in cmd and "--ff-only" in cmd for cmd in run_cmds)
    assert any(cmd[:2] == ["/bin/uv", "sync"] for cmd in run_cmds)
    assert any(cmd[:3] == ["/bin/npm", "ci", "--omit=dev"] for cmd in run_cmds)
    assert restarted == [True]


def test_update_repo_rejects_dirty_worktree(tmp_path, monkeypatch, capsys):
    from mgiaudit import update

    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_quiet(cmd, cwd=None):
        calls.append(list(cmd))
        if "status" in cmd:
            return 0, " M src/mgiaudit/cli.py\n"
        return 0, ""

    monkeypatch.setattr(update.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(update, "_quiet", fake_quiet)
    monkeypatch.setattr(
        update,
        "_run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not run")),
    )
    assert update.update_repo(root) == 1
    assert any("status" in cmd for cmd in calls)
    assert "未提交" in capsys.readouterr().err


def test_update_command_dispatches(monkeypatch):
    from mgiaudit import cli
    from mgiaudit import update

    called: list[bool] = []
    monkeypatch.setattr(update, "update_repo", lambda: called.append(True) or 0)
    assert cli.main(["update"]) == 0
    assert called == [True]
