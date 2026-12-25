"""Tests for the WPS spreadsheet add-in files and installer."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install_wps_addon.py"
ADDON = ROOT / "wps-addon"


def _xml_root(path: Path) -> ET.Element:
    return ET.parse(path).getroot()


def test_plugin_manifest_and_scripts_present():
    ribbon = _xml_root(ADDON / "ribbon.xml")
    buttons = {
        node.get("id"): node
        for node in ribbon.iter()
        if node.tag.endswith("button") and node.get("id")
    }
    assert set(buttons) == {"btnMask", "btnRestore"}
    assert buttons["btnMask"].get("onAction") == "OnAction"
    assert buttons["btnRestore"].get("onAction") == "OnAction"
    assert (ADDON / "index.html").is_file()
    assert (ADDON / "main.js").is_file()
    assert (ADDON / "ui" / "taskpane.html").is_file()
    assert (ADDON / "ui" / "taskpane.js").is_file()
    main_js = (ADDON / "main.js").read_text(encoding="utf-8")
    assert "OnAddinLoad" in main_js and "OpenTaskPane" in main_js


def test_wps_installer_copies_addon_and_preserves_publish_xml(tmp_path):
    appdata = tmp_path / "Roaming"
    jsaddons = appdata / "kingsoft" / "wps" / "jsaddons"
    jsaddons.mkdir(parents=True)
    existing = """<?xml version="1.0" encoding="UTF-8"?>
<jsplugins>
    <jsplugin name="other" type="et" url="other_1.0.0" version="1.0.0" enable="true"/>
</jsplugins>
"""
    (jsaddons / "publish.xml").write_text(existing, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(INSTALLER), "--appdata", str(appdata)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "已安装" in result.stdout

    installed = jsaddons / "mgiaudit_0.1.0"
    for name in ("ribbon.xml", "index.html", "main.js"):
        assert (installed / name).is_file()
    assert (installed / "ui" / "taskpane.html").is_file()
    assert (installed / "ui" / "taskpane.js").is_file()
    assert (installed / "images" / "mask.svg").is_file()

    root = _xml_root(jsaddons / "publish.xml")
    entries = {
        (node.get("name"), node.get("type")): node for node in root.findall("jsplugin")
    }
    assert ("other", "et") in entries
    ours = entries[("mgiaudit", "et")]
    assert ours.get("url") == "mgiaudit_0.1.0"
    assert ours.get("version") == "0.1.0"
    assert ours.get("enable") == "enable_dev"
