#!/usr/bin/env python3
"""Install the MGI Audit WPS spreadsheet add-in into the Windows WPS profile.

Copies ``wps-addon/`` to::

    %APPDATA%\\kingsoft\\wps\\jsaddons\\mgiaudit_0.1.0

adds one entry to ``publish.xml`` (other entries are preserved), and generates
a hidden Windows launcher (``start-backend.ps1`` / ``start-backend.vbs``) that
starts the local mgiaudit daemon when WPS starts (WSL or native Python).
Run from WSL or Windows; use ``--appdata`` if automatic discovery misses.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree as ET

ADDON_NAME = "mgiaudit"
ADDON_VERSION = "0.1.0"
PLUGIN_ITEMS = (
    "ribbon.xml",
    "index.html",
    "main.js",
    "start-backend.vbs",
    "images",
    "ui",
)

PS_TEMPLATE = r"""$ErrorActionPreference = "Stop"
$UseWsl = __USE_WSL__
$Distro = __DISTRO__
$Target = __TARGET__
$PythonExe = __PYTHON__
$ProjectDir = __PROJECT_DIR__

$pluginRoot = $PSScriptRoot
$daemonJson = Join-Path $env:APPDATA "mgiaudit-desktop\daemon.json"
$connJs = Join-Path $pluginRoot "ui\connection.js"
$logPath = Join-Path $env:APPDATA "mgiaudit-desktop\wps-launcher.log"

function Write-Log([string]$Message) {
    try {
        $dir = Split-Path -Parent $logPath
        if (-not (Test-Path -LiteralPath $dir)) {
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
        }
        Add-Content -LiteralPath $logPath -Value ((Get-Date).ToString("s") + " " + $Message) -Encoding ASCII
    } catch {}
}

function Read-DaemonConfig {
    try {
        if (-not (Test-Path -LiteralPath $daemonJson)) { return $null }
        $raw = [System.IO.File]::ReadAllText($daemonJson, [System.Text.Encoding]::UTF8)
        if (-not $raw) { return $null }
        return ($raw | ConvertFrom-Json)
    } catch { return $null }
}

function Test-DaemonConfig($cfg) {
    if ($null -eq $cfg -or -not $cfg.url -or -not $cfg.wps_token) { return $false }
    $resp = $null
    try {
        $uri = ([string]$cfg.url).TrimEnd('/') + '/api/health'
        $req = [System.Net.HttpWebRequest]::Create($uri)
        $req.Proxy = $null
        $req.Timeout = 2000
        $req.ReadWriteTimeout = 2000
        $req.Headers.Add('X-MGI-WPS-Token', [string]$cfg.wps_token)
        $resp = $req.GetResponse()
        return ([int]$resp.StatusCode -eq 200)
    } catch {
        return $false
    } finally {
        if ($null -ne $resp) {
            try { $resp.Close() } catch {}
        }
    }
}

function Write-Connection($cfg) {
    if ($null -eq $cfg -or -not $cfg.url -or -not $cfg.wps_token) { return $false }
    $obj = [ordered]@{ url = [string]$cfg.url; token = [string]$cfg.wps_token }
    $json = $obj | ConvertTo-Json -Compress
    $line = 'window.MGI_WPS_CONNECTION = ' + $json + ';' + "`r`n"
    $dir = Split-Path -Parent $connJs
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($connJs, $line, $enc)
    return $true
}

$cfg = Read-DaemonConfig
if (Test-DaemonConfig $cfg) {
    if (Write-Connection $cfg) { exit 0 }
}
Write-Log "daemon not reachable; starting backend"
$code = 1
try {
    if ($UseWsl) {
        $wsl = Join-Path $env:SystemRoot "System32\wsl.exe"
        $wslArgs = @()
        if ($Distro) { $wslArgs += @("-d", $Distro) }
        $wslArgs += @("--", $Target, "--no-window")
        $out = & $wsl @wslArgs 2>&1
        $code = $LASTEXITCODE
    } else {
        Push-Location -LiteralPath $ProjectDir
        try {
            $out = & $PythonExe -m mgiaudit.desktop --no-window 2>&1
            $code = $LASTEXITCODE
        } finally {
            Pop-Location
        }
    }
    Write-Log ("start command exit=" + $code)
} catch {
    Write-Log ("start command error: " + $_.Exception.Message)
    exit 1
}
if ($code -ne 0) {
    exit 1
}
for ($i = 0; $i -lt 40; $i++) {
    $cfg = Read-DaemonConfig
    if ($null -ne $cfg -and $cfg.url -and $cfg.wps_token) {
        if (Test-DaemonConfig $cfg) {
            if (Write-Connection $cfg) {
                Write-Log "backend connected"
                exit 0
            }
        }
    }
    Start-Sleep -Milliseconds 500
}
Write-Log "backend did not become reachable"
exit 1
"""


def _windows_appdata() -> Path:
    """Locate the Windows ``%APPDATA%`` directory from Windows or WSL."""
    explicit = (os.environ.get("APPDATA") or "").strip()
    if explicit:
        return Path(explicit)
    user = (os.environ.get("USER") or os.environ.get("USERNAME") or "").strip()
    for drive in sorted(Path("/mnt").glob("*")):
        if drive.name in {"wsl", "wslg"} or not drive.is_dir():
            continue
        users = drive / "Users"
        if not users.is_dir():
            continue
        if user:
            candidate = users / user / "AppData" / "Roaming"
            if candidate.is_dir():
                return candidate
        for profile in sorted(users.iterdir()):
            if profile.name.lower() in {
                "public",
                "default",
                "default user",
                "all users",
            }:
                continue
            candidate = profile / "AppData" / "Roaming"
            if candidate.is_dir():
                return candidate
    raise RuntimeError(
        "找不到 Windows %APPDATA% 目录；请通过 --appdata 指定，例如 "
        r"C:\Users\<用户>\AppData\Roaming"
    )


def _is_wsl() -> bool:
    try:
        version = Path("/proc/version").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "microsoft" in version.lower()


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _start_script() -> str:
    """Build the hidden PowerShell starter for this checkout."""
    project = Path(__file__).resolve().parent.parent
    if _is_wsl():
        distro = (os.environ.get("WSL_DISTRO_NAME") or "").strip()
        values = {
            "__USE_WSL__": "$true",
            "__DISTRO__": _ps_quote(distro),
            "__TARGET__": _ps_quote(str(project / "mgiaudit-desktop")),
            "__PYTHON__": "''",
            "__PROJECT_DIR__": "''",
        }
    else:
        python = project / ".venv" / "Scripts" / "python.exe"
        if os.name != "nt":
            python = project / ".venv" / "bin" / "python"
        values = {
            "__USE_WSL__": "$false",
            "__DISTRO__": "''",
            "__TARGET__": "''",
            "__PYTHON__": _ps_quote(str(python if python.exists() else "python")),
            "__PROJECT_DIR__": _ps_quote(str(project)),
        }
    script = PS_TEMPLATE
    for key, value in values.items():
        script = script.replace(key, value)
    return script


def _windows_path(path: Path) -> str:
    """Render a WSL-mounted Windows path in ``C:\\...`` form for scripts."""
    text = str(path)
    if os.name == "nt":
        return text
    match = re.match(r"^/mnt/([A-Za-z])/(.*)$", text)
    if match:
        return f"{match.group(1).upper()}:\\" + match.group(2).replace("/", "\\")
    return text


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "MGIAuditWpsBackend"


def _autostart_command(target: Path) -> str:
    vbs = _windows_path(target / "start-backend.vbs")
    return f'"C:\\Windows\\System32\\wscript.exe" //B "{vbs}"'


def _install_autostart(appdata: Path, target: Path) -> str:
    """Register a per-user logon Run entry (no admin required)."""
    command = _autostart_command(target)
    if os.name == "nt":
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command)
        return command
    if _is_wsl():
        powershell = shutil.which("powershell.exe") or (
            "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        script = (
            'New-ItemProperty -Path "HKCU:\\Software\\Microsoft\\Windows\\'
            'CurrentVersion\\Run" -Name "MGIAuditWpsBackend" -Value '
            + _ps_quote(command)
            + " -PropertyType String -Force | Out-Null"
        )
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        completed = subprocess.run(
            [powershell, "-NoProfile", "-EncodedCommand", encoded],
            cwd="/mnt/c" if Path("/mnt/c").is_dir() else None,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"").decode(
                "utf-8", errors="replace"
            )
            raise RuntimeError(
                "写入 Windows 登录自启失败：" + (message or "powershell.exe 返回错误")
            )
        return command
    return ""


def _copy_current_connection(appdata: Path, target: Path) -> None:
    """If the daemon is already running, seed connection.js immediately."""
    try:
        info = json.loads(
            (appdata / "mgiaudit-desktop" / "daemon.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return
    url = str(info.get("url") or "").strip()
    token = str(info.get("wps_token") or "").strip()
    if not url or not token:
        return
    line = (
        "window.MGI_WPS_CONNECTION = "
        + json.dumps({"url": url, "token": token}, ensure_ascii=False)
        + ";\n"
    )
    try:
        (target / "ui" / "connection.js").write_text(line, encoding="utf-8")
    except OSError:
        pass


def _update_publish_xml(path: Path) -> None:
    if path.exists():
        tree = ET.parse(path)
        root = tree.getroot()
        if root.tag != "jsplugins":
            raise RuntimeError(f"{path} 不是 WPS publish.xml（根节点应为 jsplugins）")
    else:
        root = ET.Element("jsplugins")
    entries = (
        (ADDON_NAME, "et"),
        (f"{ADDON_NAME}_wps", "wps"),
    )
    for item in list(root):
        if item.tag == "jsplugin" and item.get("name") in {
            name for name, _kind in entries
        }:
            root.remove(item)
    for name, kind in entries:
        ET.SubElement(
            root,
            "jsplugin",
            {
                "name": name,
                "type": kind,
                "url": f"{ADDON_NAME}_{ADDON_VERSION}",
                "version": ADDON_VERSION,
                "enable": "enable_dev",
                "install": "null",
                "customDomain": "",
            },
        )
    ET.indent(root, space="    ")
    body = ET.tostring(root, encoding="unicode")
    data = '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


def install(appdata: Path, install_autostart: bool = True) -> tuple[Path, Path, str]:
    plugin_root = Path(__file__).resolve().parent.parent / "wps-addon"
    jsaddons = appdata / "kingsoft" / "wps" / "jsaddons"
    target = jsaddons / f"{ADDON_NAME}_{ADDON_VERSION}"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for name in PLUGIN_ITEMS:
        source = plugin_root / name
        if not source.exists():
            raise RuntimeError(f"缺少插件文件：{source}")
        if source.is_dir():
            shutil.copytree(source, target / name)
        else:
            shutil.copy2(source, target / name)
    (target / "start-backend.ps1").write_text(_start_script(), encoding="utf-8-sig")
    _copy_current_connection(appdata, target)
    autostart = _install_autostart(appdata, target) if install_autostart else ""
    publish = jsaddons / "publish.xml"
    _update_publish_xml(publish)
    return target, publish, autostart


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appdata", default=None, help="Windows APPDATA 目录")
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="不写入当前用户登录自启项（测试/手工管理时使用）",
    )
    args = parser.parse_args(argv)
    appdata = Path(args.appdata) if args.appdata else _windows_appdata()
    target, publish, autostart = install(
        appdata, install_autostart=not args.no_autostart
    )
    print(f"[ok] WPS 加载项已安装：{target}")
    print(f"[ok] 已更新：{publish}")
    print("已生成 WPS 启动自启脚本：start-backend.vbs / start-backend.ps1")
    if autostart:
        print(
            "已写入当前用户登录自启（HKCU\\Software\\Microsoft\\Windows\\"
            "CurrentVersion\\Run\\"
            f"{RUN_VALUE}）：{autostart}"
        )
    print("请完全退出 WPS 表格/文字后重新打开；在顶部“MGI Audit”选项卡中使用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
