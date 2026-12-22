#!/usr/bin/env python3
"""Docker entrypoint for datamask.

Mirrors Memos' single-container deployment: initialize a persistent data
directory (config, rules, key, runs, audit log, policy file), fix ownership,
drop root privileges and exec the foreground web server.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_ROOT = Path("/app")
DEFAULT_UID = "10001"
DEFAULT_GID = "10001"


def _ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    if not path.exists():
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass
    if not path.is_dir() or path.is_symlink():
        return
    for root, dirs, files in os.walk(path):
        for name in dirs:
            try:
                os.chown(os.path.join(root, name), uid, gid)
            except OSError:
                pass
        for name in files:
            try:
                os.lchown(os.path.join(root, name), uid, gid)
            except OSError:
                pass


def _prepare() -> Path:
    data_dir = Path(os.environ.get("DATAMASK_DATA_DIR") or "/data").expanduser()
    os.environ["DATAMASK_DATA_DIR"] = str(data_dir)

    defaults = {
        "DATAMASK_GUI_CONFIG": str(data_dir / "config.yaml"),
        "DATAMASK_GUI_RUNS_DIR": str(data_dir / "gui_runs"),
        "DATAMASK_GUI_KEY_PATH": str(data_dir / "keys" / "master.key"),
        "DATAMASK_GUI_AUDIT_LOG": str(data_dir / "audit.jsonl"),
        "DATAMASK_GUI_POLICY_FILE": str(data_dir / "gui_policy.yaml"),
        "DATAMASK_WEB_STATE_DIR": str(data_dir / "web"),
        "DATAMASK_WEB_ADDRESS": "0.0.0.0",
        "DATAMASK_OCR_PYTHON": sys.executable,
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)

    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = Path(os.environ["DATAMASK_GUI_CONFIG"])
    _ensure_parent(config_path)
    if not config_path.exists() and (APP_ROOT / "config.yaml").exists():
        shutil.copyfile(APP_ROOT / "config.yaml", config_path)
        try:
            os.chmod(config_path, 0o600)
        except OSError:
            pass
    rules_dst = config_path.parent / "rules.py"
    if not rules_dst.exists() and (APP_ROOT / "rules.py").exists():
        shutil.copyfile(APP_ROOT / "rules.py", rules_dst)

    for key in ("DATAMASK_GUI_RUNS_DIR", "DATAMASK_WEB_STATE_DIR"):
        Path(os.environ[key]).mkdir(parents=True, exist_ok=True)
    for key in (
        "DATAMASK_GUI_KEY_PATH",
        "DATAMASK_GUI_AUDIT_LOG",
        "DATAMASK_GUI_POLICY_FILE",
    ):
        _ensure_parent(Path(os.environ[key]))
    return data_dir


def main() -> int:
    data_dir = _prepare()
    os.environ.setdefault("USER", "datamask")
    os.environ.setdefault("LOGNAME", "datamask")
    uid = int(os.environ.get("DATAMASK_UID") or DEFAULT_UID)
    gid = int(os.environ.get("DATAMASK_GID") or DEFAULT_GID)

    if os.geteuid() == 0:
        # Make the bind-mounted/named volume usable by the non-root runtime user.
        _chown_tree(data_dir, uid, gid)
        for key in ("DATAMASK_GUI_CONFIG",):
            _chown_tree(Path(os.environ[key]), uid, gid)
            rules = Path(os.environ[key]).parent / "rules.py"
            _chown_tree(rules, uid, gid)
        try:
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
        except OSError as exc:
            print(f"无法切换到运行用户 {uid}:{gid}：{exc}", file=sys.stderr)
            return 1

    cmd = sys.argv[1:] or ["datamask", "web", "--foreground", "--no-browser"]
    try:
        os.execvp(cmd[0], cmd)
    except OSError as exc:
        print(f"启动命令失败：{' '.join(cmd)}：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
