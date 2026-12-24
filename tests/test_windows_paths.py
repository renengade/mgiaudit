"""Tests for Windows-first default paths (settings, workspace, WSL mapping)."""

from __future__ import annotations

import json
from pathlib import Path

from mgiaudit.desktop import settings


def test_wsl_defaults_use_windows_profile(tmp_path, monkeypatch):
    profile = tmp_path / "win" / "Derrick"
    (profile / "AppData" / "Roaming").mkdir(parents=True)
    (profile / "Documents").mkdir()
    monkeypatch.delenv("MGIAUDIT_DESKTOP_HOME", raising=False)
    monkeypatch.setattr(settings, "_is_windows_native", lambda: False)
    monkeypatch.setattr(settings, "_is_wsl", lambda: True)
    monkeypatch.setattr(settings, "_windows_user_profile", lambda: profile)

    home = settings.desktop_home()
    assert home == profile / "AppData" / "Roaming" / "mgiaudit-desktop"
    assert home.is_dir()
    assert settings.settings_path() == home / "settings.json"
    assert settings.daemon_state_path() == home / "daemon.json"
    assert settings.default_workspace() == profile / "Documents" / "mgiaudit"
    assert settings.default_settings()["workspace_dir"] == str(
        profile / "Documents" / "mgiaudit"
    )
    # opencode/sandbox live under the same Windows AppData directory.
    assert (home / "opencode").parent == home


def test_native_windows_defaults(tmp_path, monkeypatch):
    profile = tmp_path / "Users" / "Alice"
    appdata = tmp_path / "AppData" / "Roaming"
    (profile / "Documents").mkdir(parents=True)
    appdata.mkdir(parents=True)
    monkeypatch.delenv("MGIAUDIT_DESKTOP_HOME", raising=False)
    monkeypatch.setattr(settings, "_is_windows_native", lambda: True)
    monkeypatch.setattr(settings, "_is_wsl", lambda: False)
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("APPDATA", str(appdata))

    assert settings.desktop_home() == appdata / "mgiaudit-desktop"
    assert settings.default_workspace() == profile / "Documents" / "mgiaudit"


def test_override_still_wins_on_wsl(tmp_path, monkeypatch):
    override = tmp_path / "custom-home"
    monkeypatch.setenv("MGIAUDIT_DESKTOP_HOME", str(override))
    monkeypatch.setattr(settings, "_is_wsl", lambda: True)
    monkeypatch.setattr(settings, "_windows_user_profile", lambda: tmp_path / "win")
    assert settings.desktop_home() == override
    assert override.is_dir()


def test_windows_drive_path_conversion_and_validation(tmp_path, monkeypatch):
    assert settings._windows_drive_to_wsl_path(
        r"C:\Users\Alice\Documents\mgiaudit"
    ) == Path("/mnt/c/Users/Alice/Documents/mgiaudit")
    assert settings._windows_drive_to_wsl_path("D:/Data/box") == Path("/mnt/d/Data/box")
    assert settings._windows_drive_to_wsl_path("/mnt/c/Users/Alice") is None
    assert settings._windows_drive_to_wsl_path("relative/path") is None

    target = tmp_path / "converted-workspace"
    monkeypatch.setattr(settings, "_is_wsl", lambda: True)
    monkeypatch.setattr(
        settings,
        "_windows_drive_to_wsl_path",
        lambda text: target if str(text).upper().startswith("C:") else None,
    )
    resolved = settings.validate_workspace(r"C:\Users\Alice\Documents\mgiaudit")
    assert resolved == target.resolve()
    assert target.is_dir()


def test_legacy_wsl_settings_migrate_to_windows_appdata(tmp_path, monkeypatch):
    wsl_home = tmp_path / "wsl-home"
    legacy_home = wsl_home / ".config" / "mgiaudit-desktop"
    legacy_home.mkdir(parents=True)
    legacy = {
        "workspace_dir": str(tmp_path / "old-workspace"),
        "llm": {"model": "legacy-model", "api_key": "sk-legacy"},
    }
    (legacy_home / "settings.json").write_text(json.dumps(legacy), encoding="utf-8")
    profile = tmp_path / "win" / "Derrick"
    (profile / "AppData" / "Roaming").mkdir(parents=True)
    (profile / "Documents").mkdir()

    monkeypatch.setenv("HOME", str(wsl_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("MGIAUDIT_DESKTOP_HOME", raising=False)
    monkeypatch.setattr(settings, "_is_windows_native", lambda: False)
    monkeypatch.setattr(settings, "_is_wsl", lambda: True)
    monkeypatch.setattr(settings, "_windows_user_profile", lambda: profile)

    loaded = settings.load_settings()
    migrated = profile / "AppData" / "Roaming" / "mgiaudit-desktop" / "settings.json"
    assert migrated.is_file()
    assert loaded["llm"]["model"] == "legacy-model"
    assert loaded["llm"]["api_key"] == "sk-legacy"
    assert loaded["workspace_dir"] == str(tmp_path / "old-workspace")

    # A newer Windows-side settings file is never overwritten by the legacy copy.
    newer = {**legacy, "llm": {"model": "windows-model", "api_key": "sk-new"}}
    migrated.write_text(json.dumps(newer), encoding="utf-8")
    loaded2 = settings.load_settings()
    assert loaded2["llm"]["model"] == "windows-model"
    assert loaded2["llm"]["api_key"] == "sk-new"
