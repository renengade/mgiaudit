"""Persistent desktop settings, workspace paths and daemon discovery."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mgiaudit.harness import DEFAULT_HARNESS, normalise_harness
from mgiaudit.wincompat import secure_fd

DEFAULT_WORKSPACE = Path.home() / "mgiaudit-workspace"
DEFAULT_UI = {"font_size": 13.5, "font_family": "sans"}
DEFAULT_PREFERENCES = {
    "language": "zh",
    "theme": "everforest",
    "zoom": 1.0,
    "send_shortcut": "enter",
    "composer_max_lines": 8,
    "history_enabled": True,
    "queue_enabled": True,
    "restore_failed_draft": True,
    "preview_rows": 6,
}
DEFAULT_LLM = {
    "base_url": "https://opencode.ai/inference/go/openai/v1",
    "model": "deepseek-v4.1-flash",
    "api_key": "",
    "temperature": 0.2,
    "timeout": 120.0,
    "mode": "code",
    "mock": False,
    "reasoning_effort": "",
}


def desktop_home() -> Path:
    override = os.environ.get("MGIAUDIT_DESKTOP_HOME", "").strip()
    root = (
        Path(override).expanduser()
        if override
        else Path.home() / ".config" / "mgiaudit-desktop"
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
        "ui": dict(DEFAULT_UI),
        "preferences": dict(DEFAULT_PREFERENCES),
        "harness": normalise_harness(DEFAULT_HARNESS),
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
    settings["ui"] = _normalise_ui(raw.get("ui") if isinstance(raw.get("ui"), dict) else {})
    settings["preferences"] = _normalise_preferences(
        raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
    )
    settings["harness"] = normalise_harness(raw.get("harness"))
    llm = dict(DEFAULT_LLM)
    if isinstance(raw.get("llm"), dict):
        for key in DEFAULT_LLM:
            if key in raw["llm"]:
                llm[key] = raw["llm"][key]
    settings["llm"] = _normalise_llm(llm)
    return settings


def _normalise_ui(raw: dict[str, Any]) -> dict[str, Any]:
    default_size = float(DEFAULT_UI["font_size"])
    try:
        size = float(raw.get("font_size", default_size))
    except (TypeError, ValueError):
        size = default_size
    if not (11.0 <= size <= 20.0):
        size = default_size
    family = str(raw.get("font_family") or DEFAULT_UI["font_family"]).lower()
    if family not in {"sans", "mono"}:
        family = "sans"
    return {"font_size": round(size, 2), "font_family": family}


def _normalise_preferences(raw: dict[str, Any]) -> dict[str, Any]:
    def _bool(key: str) -> bool:
        value = raw.get(key, DEFAULT_PREFERENCES[key])
        return value if isinstance(value, bool) else bool(DEFAULT_PREFERENCES[key])

    def _clamped_int(key: str, low: int, high: int) -> int:
        try:
            value = int(raw.get(key, DEFAULT_PREFERENCES[key]))
        except (TypeError, ValueError):
            value = int(DEFAULT_PREFERENCES[key])
        return max(low, min(high, value))

    language = str(raw.get("language") or DEFAULT_PREFERENCES["language"]).lower()
    if language not in {"zh", "en"}:
        language = "zh"
    theme = str(raw.get("theme") or DEFAULT_PREFERENCES["theme"]).lower()
    if theme not in {"everforest", "opencode", "light"}:
        theme = "everforest"
    try:
        zoom = float(raw.get("zoom", DEFAULT_PREFERENCES["zoom"]))
    except (TypeError, ValueError):
        zoom = float(DEFAULT_PREFERENCES["zoom"])
    if not (0.8 <= zoom <= 1.5):
        zoom = float(DEFAULT_PREFERENCES["zoom"])
    send_shortcut = str(
        raw.get("send_shortcut") or DEFAULT_PREFERENCES["send_shortcut"]
    ).lower()
    if send_shortcut not in {"enter", "ctrl_enter"}:
        send_shortcut = "enter"
    return {
        "language": language,
        "theme": theme,
        "zoom": round(zoom, 2),
        "send_shortcut": send_shortcut,
        "composer_max_lines": _clamped_int("composer_max_lines", 2, 16),
        "history_enabled": _bool("history_enabled"),
        "queue_enabled": _bool("queue_enabled"),
        "restore_failed_draft": _bool("restore_failed_draft"),
        "preview_rows": _clamped_int("preview_rows", 2, 20),
    }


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
    effort = str(raw.get("reasoning_effort") or "").strip().lower()
    if effort in {"default", "none", "off", "auto"}:
        effort = ""
    if effort not in {"", "minimal", "low", "medium", "high"}:
        effort = ""
    llm["reasoning_effort"] = effort
    return llm


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cleaned = {
        "version": 1,
        "workspace_dir": str(settings.get("workspace_dir") or DEFAULT_WORKSPACE),
        "close_behavior": settings.get("close_behavior")
        if settings.get("close_behavior") in {"background", "quit"}
        else "background",
        "ui": _normalise_ui(settings.get("ui") or {}),
        "preferences": _normalise_preferences(settings.get("preferences") or {}),
        "harness": normalise_harness(settings.get("harness")),
        "llm": _normalise_llm(settings.get("llm") or {}),
    }
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", dir=str(path.parent))
    try:
        secure_fd(fd, tmp_name, 0o600)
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
        "ui": _normalise_ui(settings.get("ui") if isinstance(settings.get("ui"), dict) else {}),
        "preferences": _normalise_preferences(
            settings.get("preferences")
            if isinstance(settings.get("preferences"), dict)
            else {}
        ),
        "harness": normalise_harness(settings.get("harness")),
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
        "sessions": root / "sessions",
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
    os.environ["MGIAUDIT_GUI_RUNS_DIR"] = str(layout["runs"])
    os.environ["MGIAUDIT_GUI_KEY_PATH"] = str(layout["keys"] / "master.key")
    os.environ["MGIAUDIT_GUI_POLICY_FILE"] = str(layout["root"] / "gui_policy.yaml")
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
        secure_fd(fd, tmp_name, 0o600)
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
