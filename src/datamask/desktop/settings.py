"""Persistent desktop settings, workspace paths and daemon discovery."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_WORKSPACE = Path.home() / "datamask-workspace"
DEFAULT_LLM = {
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "api_key": "",
    "temperature": 0.2,
    "timeout": 120.0,
    "mode": "code",
    "mock": False,
}


def desktop_home() -> Path:
    override = os.environ.get("DATAMASK_DESKTOP_HOME", "").strip()
    root = (
        Path(override).expanduser()
        if override
        else Path.home() / ".config" / "datamask-desktop"
    )
    root.mkdir(parents=True, exist_ok=True)
    return root


def settings_path() -> Path:
    return desktop_home() / "settings.json"


def daemon_state_path() -> Path:
    return desktop_home() / "daemon.json"


def daemon_log_path() -> Path:
    return desktop_home() / "daemon.log"


def default_settings() -> dict[str, Any]:
    return {
        "version": 1,
        "workspace_dir": str(DEFAULT_WORKSPACE),
        "close_behavior": "background",  # background | quit
        "llm": dict(DEFAULT_LLM),
    }


def load_settings() -> dict[str, Any]:
    defaults = default_settings()
    path = settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    settings = dict(defaults)
    if isinstance(raw.get("workspace_dir"), str) and raw["workspace_dir"].strip():
        settings["workspace_dir"] = raw["workspace_dir"].strip()
    if raw.get("close_behavior") in {"background", "quit"}:
        settings["close_behavior"] = raw["close_behavior"]
    llm = dict(DEFAULT_LLM)
    if isinstance(raw.get("llm"), dict):
        for key in DEFAULT_LLM:
            if key in raw["llm"]:
                llm[key] = raw["llm"][key]
    settings["llm"] = _normalise_llm(llm)
    return settings


def _normalise_llm(raw: dict[str, Any]) -> dict[str, Any]:
    llm = dict(DEFAULT_LLM)
    llm["base_url"] = str(raw.get("base_url") or DEFAULT_LLM["base_url"]).strip()
    llm["model"] = str(raw.get("model") or DEFAULT_LLM["model"]).strip()
    llm["api_key"] = str(raw.get("api_key") or "").strip()
    try:
        llm["temperature"] = float(raw.get("temperature", DEFAULT_LLM["temperature"]))
    except (TypeError, ValueError):
        llm["temperature"] = DEFAULT_LLM["temperature"]
    try:
        llm["timeout"] = float(raw.get("timeout", DEFAULT_LLM["timeout"]))
    except (TypeError, ValueError):
        llm["timeout"] = DEFAULT_LLM["timeout"]
    llm["mode"] = (
        "direct" if str(raw.get("mode") or "code").lower() == "direct" else "code"
    )
    llm["mock"] = bool(raw.get("mock", False))
    return llm


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cleaned = {
        "version": 1,
        "workspace_dir": str(settings.get("workspace_dir") or DEFAULT_WORKSPACE),
        "close_behavior": settings.get("close_behavior")
        if settings.get("close_behavior") in {"background", "quit"}
        else "background",
        "llm": _normalise_llm(settings.get("llm") or {}),
    }
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(cleaned, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return cleaned


def public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Settings safe to send to the UI (API key is never echoed back)."""
    llm = dict(settings.get("llm") or {})
    api_key = str(llm.pop("api_key", "") or "")
    llm["has_api_key"] = bool(api_key)
    return {
        "workspace_dir": str(settings.get("workspace_dir") or DEFAULT_WORKSPACE),
        "close_behavior": settings.get("close_behavior", "background"),
        "llm": llm,
    }


def validate_workspace(raw: Any) -> Path:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("工作区目录不能为空。")
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = (Path.home() / path).resolve()
    if path.exists() and not path.is_dir():
        raise ValueError("工作区路径不是目录。")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise ValueError(f"工作区目录不可写：{exc}") from exc
    return path.resolve()


def workspace_layout(workspace_dir: str | Path) -> dict[str, Path]:
    root = Path(workspace_dir).expanduser().resolve()
    dirs = {
        "root": root,
        "uploads": root / "uploads",
        "downloads": root / "downloads",
        "reports": root / "reports",
        "runs": root / "runs",
        "keys": root / "keys",
        "analysis": root / "analysis",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
        if path is dirs["keys"]:
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
    return dirs


def apply_workspace(settings: dict[str, Any]) -> dict[str, Any]:
    """Point the service layer at the configured workspace and return an updated cfg."""
    layout = workspace_layout(settings["workspace_dir"])
    os.environ["DATAMASK_GUI_RUNS_DIR"] = str(layout["runs"])
    os.environ["DATAMASK_GUI_KEY_PATH"] = str(layout["keys"] / "master.key")
    os.environ["DATAMASK_GUI_POLICY_FILE"] = str(layout["root"] / "gui_policy.yaml")
    return layout


def read_daemon_state() -> dict[str, Any] | None:
    try:
        raw = json.loads(daemon_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or not raw.get("url"):
        return None
    return raw


def write_daemon_state(state: dict[str, Any]) -> None:
    path = daemon_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".daemon-", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def clear_daemon_state() -> None:
    try:
        daemon_state_path().unlink()
    except OSError:
        pass
