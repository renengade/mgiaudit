"""Persistent desktop settings, workspace paths and daemon discovery."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from mgiaudit.harness import DEFAULT_HARNESS, normalise_harness
from mgiaudit.wincompat import secure_fd

APP_DIR_NAME = "mgiaudit-desktop"
DEFAULT_UI = {"font_size": 16, "font_family": "sans"}
DEFAULT_PREFERENCES = {
    "language": "zh",
    "theme": "opencode",
    "zoom": 1.0,
    "send_shortcut": "enter",
    "composer_max_lines": 8,
    "history_enabled": True,
    "queue_enabled": True,
    "restore_failed_draft": True,
    "preview_rows": 6,
    "show_tools": True,
    "show_thinking": True,
    "tools_enabled": True,
    "thinking_enabled": True,
}
DEFAULT_LLM = {
    "base_url": "https://opencode.ai/inference/go/openai/v1",
    "model": "deepseek-v4.1-flash",
    "api_key": "",
    "temperature": 0.2,
    "timeout": 120.0,
    "mode": "code",
    "mock": False,
    "reasoning_effort": "off",
    "context_window": 0,
}

REASONING_EFFORTS = ("off", "low", "high", "max")
_REASONING_EFFORT_ALIASES = {
    "off": "off",
    "none": "off",
    "disabled": "off",
    "low": "low",
    "minimal": "low",
    "high": "high",
    "medium": "high",
    "max": "max",
    "xhigh": "max",
}


def normalise_reasoning_effort(value: object) -> str:
    effort = str(value or "").strip().lower()
    if effort in {"", "default", "auto"}:
        return "off"
    return _REASONING_EFFORT_ALIASES.get(effort, "off")


def _is_windows_native() -> bool:
    return os.name == "nt"


@functools.lru_cache(maxsize=1)
def _proc_version_is_wsl() -> bool:
    try:
        text = Path("/proc/version").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "microsoft" in text.lower()


def _is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    return _proc_version_is_wsl()


def _windows_drive_to_wsl_path(text: str) -> Path | None:
    """Convert ``C:\\Users\\...`` / ``C:/Users/...`` to ``/mnt/c/Users/...``."""
    raw = str(text or "").strip().strip('"')
    if len(raw) >= 3 and raw[0].isalpha() and raw[1] == ":" and raw[2] in "\\/":
        drive = raw[0].lower()
        rest = raw[3:].replace("\\", "/").lstrip("/")
        return Path("/mnt") / drive / rest if rest else Path("/mnt") / drive
    return None


def _windows_users_dirs() -> list[Path]:
    roots: list[Path] = []
    for drive in "cdefghijklmnopqrstuvwxyz":
        users = Path("/mnt") / drive / "Users"
        if users.is_dir():
            roots.append(users)
    return roots


@functools.lru_cache(maxsize=1)
def _detect_windows_user_profile() -> Path | None:
    excluded = {"public", "default", "default user", "all users"}
    linux_user = (
        (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip().casefold()
    )
    candidates: list[Path] = []
    for users in _windows_users_dirs():
        try:
            entries = sorted(users.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            if entry.name.casefold() in excluded:
                continue
            candidates.append(entry)
    if linux_user:
        for candidate in candidates:
            if candidate.name.casefold() == linux_user:
                return candidate
    preferred = [
        candidate
        for candidate in candidates
        if any(
            (candidate / name).is_dir()
            for name in ("AppData", "Downloads", "Desktop", "Documents")
        )
    ]
    if preferred:
        return preferred[0]
    if candidates:
        return candidates[0]
    # Fallback for unusual layouts: ask cmd.exe (cwd on the Windows drive avoids
    # the UNC working-directory warning emitted when launched from a WSL path).
    cmd = None
    for probe in ("cmd.exe", "/mnt/c/Windows/System32/cmd.exe"):
        if probe == "cmd.exe" or Path(probe).is_file():
            cmd = probe
            break
    if cmd:
        try:
            result = subprocess.run(
                [cmd, "/d", "/c", "echo %USERPROFILE%"],
                cwd="/mnt/c" if Path("/mnt/c").is_dir() else "/",
                capture_output=True,
                text=True,
                errors="replace",
                timeout=3,
                check=False,
            )
            for line in result.stdout.splitlines():
                converted = _windows_drive_to_wsl_path(line.strip())
                if converted is not None and converted.is_dir():
                    return converted
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def _windows_user_profile() -> Path | None:
    if _is_windows_native():
        raw = os.environ.get("USERPROFILE") or str(Path.home())
        return Path(raw) if raw else None
    if _is_wsl():
        return _detect_windows_user_profile()
    return None


def _windows_appdata_dir() -> Path | None:
    if _is_windows_native():
        raw = (os.environ.get("APPDATA") or "").strip()
        if raw:
            return Path(raw)
        profile = _windows_user_profile()
        return profile / "AppData" / "Roaming" if profile else None
    if _is_wsl():
        profile = _windows_user_profile()
        return profile / "AppData" / "Roaming" if profile else None
    return None


def _windows_documents_dir() -> Path | None:
    profile = _windows_user_profile()
    if profile is None:
        return None
    documents = profile / "Documents"
    onedrive_docs = profile / "OneDrive" / "Documents"
    if not documents.is_dir() and onedrive_docs.is_dir():
        return onedrive_docs
    return documents


def default_workspace() -> Path:
    """Default workspace: Windows Documents\\mgiaudit (also when backend runs in WSL)."""
    documents = _windows_documents_dir()
    if documents is not None:
        return documents / "mgiaudit"
    return Path.home() / "mgiaudit-workspace"


def _legacy_desktop_home() -> Path:
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / APP_DIR_NAME


def desktop_home() -> Path:
    override = os.environ.get("MGIAUDIT_DESKTOP_HOME", "").strip()
    if override:
        root = Path(override).expanduser()
    else:
        # On Windows, and on WSL (where the desktop is still primarily a
        # Windows application), keep configuration under %APPDATA% so it is
        # stored on the Windows side rather than in the WSL home directory.
        appdata = _windows_appdata_dir()
        root = appdata / APP_DIR_NAME if appdata is not None else _legacy_desktop_home()
    root.mkdir(parents=True, exist_ok=True)
    return root


def settings_path() -> Path:
    return desktop_home() / "settings.json"


def daemon_state_path() -> Path:
    return desktop_home() / "daemon.json"


def daemon_log_path() -> Path:
    return desktop_home() / "daemon.log"


APPROVAL_MODES = ("readonly", "ask", "auto", "full")


def _normalise_approval_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in APPROVAL_MODES else "auto"


def default_settings() -> dict[str, Any]:
    return {
        "version": 1,
        "workspace_dir": str(default_workspace()),
        "close_behavior": "background",  # background | quit
        "approval_mode": "auto",  # readonly | ask | auto | full
        "ui": dict(DEFAULT_UI),
        "preferences": dict(DEFAULT_PREFERENCES),
        "harness": normalise_harness(DEFAULT_HARNESS),
        "llm": dict(DEFAULT_LLM),
    }


def _migrate_legacy_settings() -> None:
    """Copy settings.json from the old WSL/Linux config path when missing."""
    if os.environ.get("MGIAUDIT_DESKTOP_HOME", "").strip():
        # Explicit app-data override (tests / portable setups): never pull in
        # the machine's legacy user configuration.
        return
    target = settings_path()
    if target.exists():
        return
    legacy_home = _legacy_desktop_home()
    try:
        if legacy_home.resolve() == target.parent.resolve():
            return
    except OSError:
        pass
    legacy = legacy_home / "settings.json"
    try:
        if not legacy.is_file():
            return
        data = legacy.read_bytes()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".settings-", dir=str(target.parent))
        try:
            secure_fd(fd, tmp_name, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, target)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    except OSError:
        pass


def load_settings() -> dict[str, Any]:
    _migrate_legacy_settings()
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
    settings["approval_mode"] = _normalise_approval_mode(raw.get("approval_mode"))
    settings["ui"] = _normalise_ui(
        raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    )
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
    web_workspace = os.environ.get("MGIAUDIT_WEB_WORKSPACE", "").strip()
    if web_workspace:
        settings["workspace_dir"] = str(validate_workspace(web_workspace))
    return settings


def _normalise_ui(raw: dict[str, Any]) -> dict[str, Any]:
    default_size = float(DEFAULT_UI["font_size"])
    try:
        size = float(raw.get("font_size", default_size))
    except (TypeError, ValueError):
        size = default_size
    # 13.5 was the old default; treat it as unmigrated unless explicitly changed.
    if size == 13.5:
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
        theme = DEFAULT_PREFERENCES["theme"]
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
        "show_tools": _bool("show_tools"),
        "show_thinking": _bool("show_thinking"),
        "tools_enabled": _bool("tools_enabled"),
        "thinking_enabled": _bool("thinking_enabled"),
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
    llm["reasoning_effort"] = normalise_reasoning_effort(raw.get("reasoning_effort"))
    try:
        context_window = int(raw.get("context_window") or 0)
    except (TypeError, ValueError):
        context_window = 0
    llm["context_window"] = (
        context_window if 1024 <= context_window <= 20_000_000 else 0
    )
    return llm


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cleaned = {
        "version": 1,
        "workspace_dir": str(settings.get("workspace_dir") or default_workspace()),
        "close_behavior": settings.get("close_behavior")
        if settings.get("close_behavior") in {"background", "quit"}
        else "background",
        "approval_mode": _normalise_approval_mode(settings.get("approval_mode")),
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
        "workspace_dir": str(settings.get("workspace_dir") or default_workspace()),
        "close_behavior": settings.get("close_behavior", "background"),
        "approval_mode": _normalise_approval_mode(settings.get("approval_mode")),
        "ui": _normalise_ui(
            settings.get("ui") if isinstance(settings.get("ui"), dict) else {}
        ),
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
    converted = _windows_drive_to_wsl_path(text) if _is_wsl() else None
    path = converted if converted is not None else Path(text).expanduser()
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


LEGACY_WORKSPACE_DIRS = (
    "uploads",
    "downloads",
    "reports",
    "runs",
    "keys",
    "analysis",
    "sessions",
)


def workspace_data_dir(root: Path) -> Path:
    """Per-workspace app state directory kept OUTSIDE the user's workspace.

    Everything the app needs for persistence (encryption key, run vaults,
    sessions, audit log, policy overrides) lives under the desktop app data
    directory rather than cluttering the user's own folder.  The hash keeps
    each workspace's vault/key isolated so switching workspaces does not mix
    unrelated masking history.
    """
    resolved = root.expanduser().resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    safe = (
        "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in resolved.name[:24])
        or "workspace"
    )
    return desktop_home() / "workspaces" / f"{safe}-{digest}"


def _move_if_missing(src: Path, dst: Path) -> None:
    if not src.exists() or dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(src), str(dst))
    except OSError:
        pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _unique_root_target(root: Path, name: str) -> Path:
    base = Path(str(name).replace("\\", "/").rsplit("/", 1)[-1] or "file")
    candidate = root / base.name
    counter = 2
    while candidate.exists():
        candidate = root / f"{base.stem}_{counter}{base.suffix}"
        counter += 1
    return candidate


def _read_json_mapping(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _root_fingerprints(root: Path) -> dict[tuple[int, str], str]:
    index: dict[tuple[int, str], str] = {}
    try:
        entries = list(root.iterdir())
    except OSError:
        return index
    for item in entries:
        if not item.is_file() or item.name.startswith("."):
            continue
        try:
            size = item.stat().st_size
        except OSError:
            continue
        digest = _sha256_file(item)
        if digest:
            index.setdefault((size, digest), item.name)
    return index


def _dedupe_into_root(
    root: Path, source: Path, index: dict[tuple[int, str], str]
) -> None:
    """Move ``source`` into the workspace root unless identical bytes exist."""
    try:
        size = source.stat().st_size
    except OSError:
        return
    digest = _sha256_file(source)
    if digest and (size, digest) in index:
        try:
            source.unlink()
        except OSError:
            pass
        return
    target = _unique_root_target(root, source.name)
    try:
        shutil.move(str(source), str(target))
    except OSError:
        return
    if digest:
        index[(size, digest)] = target.name


def _prune_empty_dirs(folder: Path) -> None:
    try:
        for sub in sorted(
            (item for item in folder.rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            try:
                sub.rmdir()
            except OSError:
                pass
        folder.rmdir()
    except OSError:
        pass


def _migrate_legacy_workspace(root: Path, data_dir: Path) -> None:
    """Move state from the old in-workspace folders into the app data dir.

    Old layouts kept uploads/, downloads/, keys/, runs/, sessions/ and
    analysis/reports folders plus audit.jsonl directly inside the workspace.
    Application state is moved to app data (keeping existing vaults
    restorable); user-facing output files are moved to the workspace root and
    duplicate upload copies are removed.  Empty legacy folders are deleted.
    """
    legacy_markers = (
        "uploads",
        "downloads",
        "runs",
        "keys",
        "sessions",
        "reports",
        "analysis",
        "audit.jsonl",
        "gui_policy.yaml",
    )
    if not any((root / name).exists() for name in legacy_markers):
        return
    _move_if_missing(root / "keys" / "master.key", data_dir / "keys" / "master.key")
    moved_runs: list[Path] = []
    legacy_runs = root / "runs"
    if legacy_runs.is_dir():
        for item in legacy_runs.iterdir():
            _move_if_missing(item, data_dir / "runs" / item.name)
            candidate = data_dir / "runs" / item.name
            if candidate.is_dir():
                moved_runs.append(candidate)
    legacy_sessions = root / "sessions"
    if legacy_sessions.is_dir():
        for item in legacy_sessions.iterdir():
            if item.is_file():
                _move_if_missing(item, data_dir / "sessions" / item.name)
    legacy_audit = root / "audit.jsonl"
    if legacy_audit.is_file():
        try:
            target = data_dir / "audit.jsonl"
            existing = target.read_text(encoding="utf-8") if target.is_file() else ""
            addition = legacy_audit.read_text(encoding="utf-8")
            if addition and addition not in existing:
                with target.open("a", encoding="utf-8") as handle:
                    if existing and not existing.endswith("\n"):
                        handle.write("\n")
                    handle.write(addition)
            legacy_audit.unlink()
        except OSError:
            pass
    _move_if_missing(root / "gui_policy.yaml", data_dir / "gui_policy.yaml")

    # Consolidate old output/upload files into the workspace root.
    index = _root_fingerprints(root)
    legacy_downloads = root / "downloads"
    if legacy_downloads.is_dir():
        for item in sorted(legacy_downloads.rglob("*")):
            if item.is_file():
                _dedupe_into_root(root, item, index)
        _prune_empty_dirs(legacy_downloads)
    legacy_uploads = root / "uploads"
    if legacy_uploads.is_dir():
        for item in sorted(legacy_uploads.rglob("*")):
            if item.is_file():
                _dedupe_into_root(root, item, index)
        _prune_empty_dirs(legacy_uploads)

    # Point migrated runs at the workspace output when possible and drop
    # their duplicated masked copy inside the run directory.
    for run_dir in moved_runs:
        meta_path = run_dir / "meta.json"
        meta = _read_json_mapping(meta_path)
        if not meta:
            continue
        masked_name = str(meta.get("masked_file") or "masked.xlsx")
        legacy_masked = run_dir / masked_name
        if not legacy_masked.is_file():
            continue
        try:
            size = legacy_masked.stat().st_size
        except OSError:
            continue
        digest = _sha256_file(legacy_masked)
        match = index.get((size, digest)) if digest else None
        if not match:
            continue
        meta["masked_rel"] = match
        meta["masked_abs"] = str((root / match).resolve())
        try:
            legacy_masked.unlink()
            meta_path.write_text(
                json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.chmod(meta_path, 0o600)
        except OSError:
            pass

    for name in LEGACY_WORKSPACE_DIRS:
        folder = root / name
        if folder.is_dir():
            _prune_empty_dirs(folder)


def _write_workspace_meta(data_dir: Path, root: Path) -> None:
    """Record the workspace root so global session indexes can recover it."""
    target = data_dir / "workspace.json"
    payload = json.dumps(
        {"version": 1, "root": str(root)}, ensure_ascii=False, indent=2
    )
    try:
        if target.is_file() and target.read_text(encoding="utf-8") == payload:
            return
    except OSError:
        pass
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".workspace-", dir=str(data_dir))
        secure_fd(fd, tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, target)
        tmp_name = ""
    except OSError:
        pass
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def workspace_layout(workspace_dir: str | Path) -> dict[str, Path]:
    root = Path(workspace_dir).expanduser().resolve()
    data_dir = workspace_data_dir(root)
    dirs = {
        "root": root,
        "data": data_dir,
        "keys": data_dir / "keys",
        "runs": data_dir / "runs",
        "sessions": data_dir / "sessions",
        "audit_log": data_dir / "audit.jsonl",
        "policy_file": data_dir / "gui_policy.yaml",
    }
    for key in ("data", "keys", "runs", "sessions"):
        dirs[key].mkdir(parents=True, exist_ok=True)
    for path in (dirs["keys"], dirs["data"]):
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    _write_workspace_meta(data_dir, root)
    _migrate_legacy_workspace(root, data_dir)
    return dirs


def apply_workspace(settings: dict[str, Any]) -> dict[str, Any]:
    """Point the service layer at the configured workspace and return an updated cfg."""
    layout = workspace_layout(settings["workspace_dir"])
    os.environ["MGIAUDIT_GUI_RUNS_DIR"] = str(layout["runs"])
    os.environ["MGIAUDIT_GUI_KEY_PATH"] = str(layout["keys"] / "master.key")
    os.environ["MGIAUDIT_GUI_POLICY_FILE"] = str(layout["policy_file"])
    os.environ["MGIAUDIT_GUI_AUDIT_LOG"] = str(layout["audit_log"])
    os.environ["MGIAUDIT_GUI_WORKSPACE"] = str(layout["root"])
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


def sync_wps_connection(info: dict[str, Any]) -> None:
    """Mirror daemon url/token into an installed WPS add-in if present."""
    url = str(info.get("url") or "").strip()
    token = str(info.get("wps_token") or "").strip()
    if not url or not token:
        return
    appdata = _windows_appdata_dir()
    if appdata is None:
        return
    target = (
        appdata
        / "kingsoft"
        / "wps"
        / "jsaddons"
        / "mgiaudit_0.1.0"
        / "ui"
        / "connection.js"
    )
    if not target.parent.is_dir():
        return
    line = (
        "window.MGI_WPS_CONNECTION = "
        + json.dumps({"url": url, "token": token}, ensure_ascii=False)
        + ";\n"
    )
    try:
        target.write_text(line, encoding="utf-8")
    except OSError:
        pass
