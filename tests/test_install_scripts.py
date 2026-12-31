"""Smoke tests for terminal installers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def shell_install_env(tmp_path):
    archive_root = tmp_path / "src" / "mgiaudit-main"
    archive_root.mkdir(parents=True)
    (archive_root / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    (archive_root / ".env.example").write_text(
        "MGIAUDIT_HTTP_PORT=9090\nDEFAULT=keep\n", encoding="utf-8"
    )
    archive = tmp_path / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(archive_root, arcname="mgiaudit-main")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "last=\"\"\n"
        "for arg in \"$@\"; do last=\"$arg\"; done\n"
        "case \"$last\" in\n"
        "  */api/health) exit 0 ;;\n"
        "esac\n"
        "out=\"\"\n"
        "while [ \"$#\" -gt 0 ]; do\n"
        "  if [ \"$1\" = \"-o\" ]; then shift; out=\"$1\"; fi\n"
        "  shift\n"
        "done\n"
        "cp \"$FAKE_ARCHIVE\" \"$out\"\n",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
        "exit 0\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)

    install_dir = tmp_path / "install"
    docker_log = tmp_path / "docker.log"
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
            "MGIAUDIT_INSTALL_DIR": str(install_dir),
            "MGIAUDIT_REPO": "https://example.invalid/mgiaudit",
            "MGIAUDIT_REF": "main",
            "FAKE_ARCHIVE": str(archive),
            "FAKE_DOCKER_LOG": str(docker_log),
        }
    )
    return install_dir, docker_log, env


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None, reason="POSIX shell only")
def test_install_sh_downloads_installs_and_preserves_env(shell_install_env):
    install_dir, docker_log, env = shell_install_env

    first = subprocess.run(
        ["sh", str(ROOT / "scripts" / "install.sh")],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert first.returncode == 0, first.stderr
    assert "http://127.0.0.1:9090" in first.stdout
    assert (install_dir / "docker-compose.yml").is_file()
    assert (install_dir / ".env").read_text(encoding="utf-8") == "MGIAUDIT_HTTP_PORT=9090\nDEFAULT=keep\n"
    assert "compose pull" in docker_log.read_text(encoding="utf-8")
    assert "compose up -d" in docker_log.read_text(encoding="utf-8")

    custom_env = "MGIAUDIT_HTTP_PORT=9091\nCUSTOM=keep\n"
    (install_dir / ".env").write_text(custom_env, encoding="utf-8")
    second = subprocess.run(
        ["sh", str(ROOT / "scripts" / "install.sh")],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert second.returncode == 0, second.stderr
    assert "http://127.0.0.1:9091" in second.stdout
    assert (install_dir / ".env").read_text(encoding="utf-8") == custom_env
    logs = docker_log.read_text(encoding="utf-8")
    assert logs.count("compose pull") == 2
    assert logs.count("compose up -d") == 2
