#!/usr/bin/env python3
"""Install the MGI Audit WPS spreadsheet add-in into the Windows WPS profile.

Copies ``wps-addon/`` to::

    %APPDATA%\\kingsoft\\wps\\jsaddons\\mgiaudit_0.1.0

and adds one entry to ``publish.xml`` (other entries are preserved).
Run from WSL or Windows; use ``--appdata`` if automatic discovery misses.
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path
from xml.etree import ElementTree as ET

ADDON_NAME = "mgiaudit"
ADDON_VERSION = "0.1.0"
PLUGIN_ITEMS = ("ribbon.xml", "index.html", "main.js", "images", "ui")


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


def _update_publish_xml(path: Path) -> None:
    if path.exists():
        tree = ET.parse(path)
        root = tree.getroot()
        if root.tag != "jsplugins":
            raise RuntimeError(f"{path} 不是 WPS publish.xml（根节点应为 jsplugins）")
    else:
        root = ET.Element("jsplugins")
    for item in list(root):
        if (
            item.tag == "jsplugin"
            and item.get("name") == ADDON_NAME
            and item.get("type") == "et"
        ):
            root.remove(item)
    ET.SubElement(
        root,
        "jsplugin",
        {
            "name": ADDON_NAME,
            "type": "et",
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


def install(appdata: Path) -> tuple[Path, Path]:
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
    publish = jsaddons / "publish.xml"
    _update_publish_xml(publish)
    return target, publish


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appdata", default=None, help="Windows APPDATA 目录")
    args = parser.parse_args(argv)
    appdata = Path(args.appdata) if args.appdata else _windows_appdata()
    target, publish = install(appdata)
    print(f"[ok] WPS 加载项已安装：{target}")
    print(f"[ok] 已更新：{publish}")
    print("请完全退出 WPS 表格后重新打开；在顶部“MGI Audit”选项卡中使用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
