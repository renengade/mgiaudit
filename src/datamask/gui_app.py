"""datamask 脱敏工作台：本地 Streamlit 图形界面。

启动：
    uv run streamlit run gui_app.py

界面只负责收集选择、展示结果和提供下载；真正的脱敏逻辑全部在
``masker.py`` / ``mask_flow.py`` 中，服务层见 ``gui_service.py``。
"""

from __future__ import annotations

import hashlib
import html
import os
from typing import Any

import pandas as pd
import streamlit as st

import datamask.gui_service as svc

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MIME = "application/pdf"
YAML_MIME = "application/x-yaml"
DOC_KIND_LABELS = {"token": "一致性 Token（可还原）", "mask": "打码 ▇（不可还原）"}
KIND_TO_DOC = {label: kind for kind, label in DOC_KIND_LABELS.items()}
REPO_URL = os.environ.get("DATAMASK_REPO_URL", "https://github.com/renengade/datamask")
GITHUB_ICON = (
    '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">'
    '<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38'
    " 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53"
    ".63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95"
    " 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09"
    " 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65"
    " 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z"
    '"/></svg>'
)
KIND_TO_CHOICE = {label: kind for kind, label in svc.GUI_KIND_LABELS.items()}

# Default the workbench to the light theme on a fresh browser profile while
# still allowing Streamlit's ⋮ menu (System / Light / Dark) to change it.
# Also localize Streamlit's built-in menu / uploader strings to Chinese, since
# Streamlit hard-codes those labels in English and derives widget locales from
# the browser language only.
DEFAULT_THEME_SCRIPT = """
<script>
(function () {
  try {
    var key = "stActiveTheme-" + window.location.pathname + "-v2";
    if (!window.localStorage.getItem(key)) {
      window.localStorage.setItem(key, JSON.stringify("Light"));
      window.location.reload();
      return;
    }
  } catch (e) {}

  var I18N = {
    "System": "跟随系统",
    "Light": "浅色",
    "Dark": "深色",
    "Rerun": "重新运行",
    "Auto rerun": "自动重新运行",
    "Clear cache": "清除缓存",
    "Print": "打印",
    "Record screen": "录制屏幕",
    "Cancel recording": "取消录制",
    "Stop recording": "停止录制",
    "About": "关于",
    "Report a bug": "报告问题",
    "Get help": "获取帮助",
    "Browse files": "浏览文件",
    "Drag and drop file here": "将文件拖到此处",
    "Upload": "上传",
    "Clear file": "移除文件",
    "Remove": "移除",
    "No options to select.": "没有可选项",
    "Choose an option": "请选择",
    "Press Enter to apply": "按回车应用",
    "Drag and drop files here": "将文件拖到此处",
    "Clear all": "全部清除"
  };
  var PATTERNS = [
    [/^(?:Limit\\s+)?([\\d.]+\\s*[KMGT]?B) per file\\s*[·•]\\s*(.+)$/i, "单个文件不超过 $1 · $2"],
    [/^Made with Streamlit v(.+)$/i, "由 Streamlit 构建 v$1"]
  ];
  function translateText(node) {
    if (!node || node.nodeType !== 3) return;
    var raw = node.nodeValue;
    if (!raw || !/[\\x20-\\x7E]/.test(raw)) return;
    var text = raw.trim();
    if (!text) return;
    var out = I18N[text];
    if (!out) {
      for (var i = 0; i < PATTERNS.length; i++) {
        if (PATTERNS[i][0].test(text)) {
          out = text.replace(PATTERNS[i][0], PATTERNS[i][1]);
          break;
        }
      }
    }
    if (out && out !== text) node.nodeValue = raw.replace(text, out);
  }
  function scan(root) {
    if (!root) return;
    if (root.nodeType === 3) { translateText(root); return; }
    if (root.nodeType !== 1) return;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = walker.nextNode())) translateText(n);
  }
  scan(document.body);
  if (!window.__dmI18nObserver) {
    window.__dmI18nObserver = new MutationObserver(function (mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === "characterData") translateText(m.target);
        else if (m.addedNodes) {
          for (var j = 0; j < m.addedNodes.length; j++) scan(m.addedNodes[j]);
        }
      }
    });
    window.__dmI18nObserver.observe(document.body, {
      childList: true, subtree: true, characterData: true
    });
  }
})();
</script>
"""
KIND_CHIP_CLASS = {
    "token": "dm-chip-blue",
    "text_redact": "dm-chip-teal",
    "affine": "dm-chip-teal",
    "scale": "dm-chip-teal",
    "date_shift": "dm-chip-purple",
    "keep": "dm-chip-warn",
}

st.set_page_config(
    page_title="datamask 脱敏工作台",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

CSS = """
<style>
:root {
  --dm-ink: #101828;
  --dm-muted: #667085;
  --dm-faint: #98a2b3;
  --dm-border: #e4e7ec;
  --dm-border-soft: #f2f4f7;
  --dm-bg: #f6f7f9;
  --dm-card: #ffffff;
  --dm-side: #ffffff;
  --dm-hover: #f3f5f8;
  --dm-side-active: #eff6ff;
  --dm-side-active-border: rgba(37, 99, 235, 0.28);
  --dm-blue: #2563eb;
  --dm-blue-soft: #eff6ff;
  --dm-on-primary: #ffffff;
  --dm-green: #067647;
  --dm-green-bg: #ecfdf3;
  --dm-green-border: #abefc6;
  --dm-amber: #b54708;
  --dm-amber-bg: #fffaeb;
  --dm-amber-border: #fedf89;
  --dm-red: #b42318;
  --dm-red-bg: #fef3f2;
  --dm-red-border: #fecdca;
  --dm-info-bg: #f5f8ff;
  --dm-info-border: #d1e0ff;
  --dm-info-text: #1d3f8f;
  --dm-warn-text: #93370d;
  --dm-danger-text: #912018;
  --dm-icon: #111827;
  --dm-shadow-sm: 0 1px 2px rgba(16, 24, 40, 0.04);
  --dm-shadow-md: 0 1px 2px rgba(16, 24, 40, 0.04), 0 10px 26px rgba(16, 24, 40, 0.06);
  --dm-upload-border: #b7c8f4;
  --dm-upload-bg: #f8faff;
  --dm-upload-hover: #f3f7ff;
  --dm-chip-blue-bg: #eff8ff;
  --dm-chip-blue-fg: #175cd3;
  --dm-chip-teal-bg: #f0fdf9;
  --dm-chip-teal-fg: #107569;
  --dm-chip-purple-bg: #f4f3ff;
  --dm-chip-purple-fg: #5925dc;
  --dm-chip-orange-bg: #fff6ed;
  --dm-chip-orange-fg: #c4320a;
  --dm-chip-gray-bg: #f2f4f7;
  --dm-chip-gray-fg: #475467;
  --dm-chip-warn-bg: #fffaeb;
  --dm-chip-warn-fg: #b54708;
  --dm-chip-warn-border: #fedf89;
  --dm-chip-ok-bg: #ecfdf3;
  --dm-chip-ok-fg: #067647;
}
html, body, [class*="css"] {
  font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", "Source Han Sans SC",
               system-ui, -apple-system, "Segoe UI", sans-serif;
}
.stApp { background: var(--dm-bg); color: var(--dm-ink); }
.block-container {
  max-width: 1320px;
  padding-top: 1.1rem;
  padding-bottom: 3rem;
  padding-left: 2rem;
  padding-right: 2rem;
}
footer { visibility: hidden; }
header[data-testid="stHeader"] { background: transparent; height: 2.2rem; }
/* Streamlit's own "Deploy" button is replaced by the GitHub link in the sidebar. */
[data-testid="stAppDeployButton"], .stAppDeployButton, .stDeployButton {
  display: none !important;
}
[data-testid="stMainMenu"] button, [data-testid="stMainMenu"] span {
  color: var(--dm-muted) !important;
}
/* Keep the Streamlit menu button and our GitHub icon on the same baseline. */
header[data-testid="stHeader"] [data-testid="stMainMenu"] {
  position: fixed !important;
  top: 7px !important;
  right: 14px !important;
  width: 34px !important;
  height: 34px !important;
  margin: 0 !important;
  padding: 0 !important;
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
}
header[data-testid="stHeader"] [data-testid="stMainMenuButton"] {
  width: 34px !important;
  height: 34px !important;
  margin: 0 !important;
  padding: 0 !important;
  display: inline-flex !important;
  align-items: center !important;
  justify-content: center !important;
  border-radius: 9px;
}
header[data-testid="stHeader"] [data-testid="stToolbar"] { padding-right: 8px; }
div[data-testid="stHorizontalBlock"] { gap: 0.9rem; }
div[data-testid="stVerticalBlockBorderWrapper"] {
  border-radius: 14px; border-color: var(--dm-border) !important;
}
.stButton > button, .stDownloadButton > button { border-radius: 9px; font-weight: 600; }

/* Left sidebar — desktop-agent layout */
section[data-testid="stSidebar"] {
  background: var(--dm-side) !important;
  border-right: 1px solid var(--dm-border);
  width: 240px !important;
  min-width: 240px !important;
  max-width: 240px !important;
  transition: width 300ms ease, min-width 300ms ease, max-width 300ms ease,
              transform 300ms ease, border-color 300ms ease !important;
  will-change: width;
}
section[data-testid="stSidebar"][data-collapsed="true"] {
  width: 0 !important;
  min-width: 0 !important;
  max-width: 0 !important;
  border-right-color: transparent !important;
}
section[data-testid="stSidebar"] [data-testid="stSidebarContent"] { padding: 0 !important; }
section[data-testid="stSidebar"] [data-testid="stSidebarHeader"] {
  height: 2.5rem !important;
  min-height: 0 !important;
  padding: 0.35rem 0.5rem 0 !important;
}
section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
  padding: 0.6rem 0.8rem 1rem !important;
}
section[data-testid="stSidebar"] [data-testid="stMarkdownContainer"] { margin: 0; }
.dm-side-brand {
  display: flex; align-items: center; gap: 10px; padding: 4px 6px 14px;
}
.dm-side-logo {
  width: 36px; height: 36px; border-radius: 10px; background: var(--dm-blue-soft);
  color: var(--dm-blue); display: flex; align-items: center; justify-content: center;
  font-size: 1.1rem; flex: none;
}
.dm-side-name {
  font-size: 1.02rem; font-weight: 800; color: var(--dm-ink);
  letter-spacing: -0.01em; line-height: 1.25;
}
.dm-side-sub { font-size: 0.72rem; color: var(--dm-muted); margin-top: 2px; }
.dm-side-label {
  color: var(--dm-faint); font-size: 0.68rem; font-weight: 700;
  letter-spacing: 0.08em; padding: 8px 8px 6px;
}
.st-key-w_app_mode [data-testid="stRadioGroup"] {
  display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0;
}
.st-key-w_app_mode [data-testid="stRadioGroup"] > div {
  width: 100%; margin: 0; padding: 10px 12px; border-radius: 10px;
  border: 1px solid transparent; background: transparent; box-shadow: none;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:hover { background: var(--dm-hover); }
.st-key-w_app_mode [data-testid="stRadioGroup"] > div[data-selected],
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:has([data-testid="stRadioOption"][data-selected]) {
  background: var(--dm-side-active); border-color: var(--dm-side-active-border);
}
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:has(input:focus-visible) {
  outline: 2px solid var(--dm-blue); outline-offset: 2px;
}
.st-key-w_app_mode [data-testid="stRadioOption"] { padding: 0; margin: 0; width: 100%; }
.st-key-w_app_mode [data-testid="stRadioOption"] > div > div:first-child { display: none; }
.st-key-w_app_mode [data-testid="stRadioOption"] [data-testid="stMarkdownContainer"] p {
  margin: 0; font-size: 0.9rem; font-weight: 650; color: var(--dm-ink); line-height: 1.35;
}
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:nth-child(1)
  [data-testid="stMarkdownContainer"] p::before { content: "🛡️"; margin-right: 8px; }
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:nth-child(2)
  [data-testid="stMarkdownContainer"] p::before { content: "🔑"; margin-right: 8px; }
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:nth-child(3)
  [data-testid="stMarkdownContainer"] p::before { content: "🧾"; margin-right: 8px; }
.st-key-w_app_mode [data-testid="stRadioGroup"] > div:nth-child(4)
  [data-testid="stMarkdownContainer"] p::before { content: "⚙️"; margin-right: 8px; }
a.dm-github, a.dm-github:visited {
  position: fixed; top: 7px; right: 62px; z-index: 1000040;
  display: inline-flex; align-items: center; justify-content: center;
  width: 34px; height: 34px; border-radius: 9px;
  color: var(--dm-icon) !important;
  background: var(--dm-card) !important;
  border: 1px solid var(--dm-border);
  box-shadow: var(--dm-shadow-sm);
  text-decoration: none;
  cursor: pointer; pointer-events: auto;
  transition: background-color 0.15s ease, transform 0.15s ease;
}
a.dm-github:hover {
  color: var(--dm-icon) !important; background: var(--dm-hover) !important;
  transform: translateY(-1px);
}
a.dm-github:focus-visible { outline: 2px solid var(--dm-blue); outline-offset: 2px; }
a.dm-github svg { width: 18px; height: 18px; fill: currentColor !important; }

.dm-page-head { margin-bottom: 18px; }
.dm-kicker {
  color: var(--dm-blue); font-size: 0.72rem; font-weight: 750;
  letter-spacing: 0.08em; margin-bottom: 4px;
}
.dm-h1 {
  color: var(--dm-ink); font-size: 1.55rem; font-weight: 780;
  letter-spacing: -0.015em; margin: 0;
}
.dm-lead { color: var(--dm-muted); font-size: 0.9rem; margin-top: 6px; max-width: 900px; line-height: 1.5; }
.dm-section-title { color: var(--dm-ink); font-size: 1rem; font-weight: 720; margin-bottom: 2px; }
.dm-muted { color: var(--dm-muted); font-size: 0.84rem; line-height: 1.5; }
.dm-row-head {
  color: var(--dm-muted); font-size: 0.74rem; font-weight: 700;
  letter-spacing: 0.02em; padding-bottom: 2px;
}
.dm-row-name {
  color: var(--dm-ink); font-size: 0.92rem; font-weight: 650;
  line-height: 1.35; word-break: break-word;
}
.dm-row-error { color: var(--dm-red); font-size: 0.82rem; font-weight: 600; line-height: 1.4; }
.dm-row-warn { color: var(--dm-amber); font-size: 0.82rem; line-height: 1.4; }
.dm-sample {
  color: var(--dm-ink); font-size: 0.84rem; line-height: 1.4;
  word-break: break-word; font-variant-numeric: tabular-nums;
}
.dm-sample-empty { color: var(--dm-faint); }
.dm-modified {
  display: inline-block; font-size: 0.66rem; font-weight: 700;
  color: var(--dm-amber); background: var(--dm-amber-bg);
  border: 1px solid var(--dm-amber-border);
  border-radius: 999px; padding: 1px 6px; margin-left: 4px; vertical-align: 1px;
}
.dm-rule { height: 1px; background: var(--dm-border-soft); margin: 9px 0; }
.dm-rule-strong { height: 1px; background: var(--dm-border); margin: 6px 0 10px; }

.dm-chip {
  display: inline-block; border-radius: 999px; padding: 3px 10px;
  font-size: 0.76rem; font-weight: 650; margin: 0 6px 5px 0; line-height: 1.55;
  white-space: nowrap;
}
.dm-chip-blue { background: var(--dm-chip-blue-bg); color: var(--dm-chip-blue-fg); }
.dm-chip-teal { background: var(--dm-chip-teal-bg); color: var(--dm-chip-teal-fg); }
.dm-chip-purple { background: var(--dm-chip-purple-bg); color: var(--dm-chip-purple-fg); }
.dm-chip-orange { background: var(--dm-chip-orange-bg); color: var(--dm-chip-orange-fg); }
.dm-chip-gray { background: var(--dm-chip-gray-bg); color: var(--dm-chip-gray-fg); }
.dm-chip-warn {
  background: var(--dm-chip-warn-bg); color: var(--dm-chip-warn-fg);
  border: 1px solid var(--dm-chip-warn-border);
}
.dm-chip-ok { background: var(--dm-chip-ok-bg); color: var(--dm-chip-ok-fg); }

.dm-file-card { display: flex; align-items: center; gap: 13px; }
.dm-file-icon {
  width: 44px; height: 44px; border-radius: 11px; background: var(--dm-green-bg);
  color: var(--dm-green); font-size: 0.68rem; font-weight: 800; display: flex;
  align-items: center; justify-content: center; flex: none;
}
.dm-file-name { font-size: 0.98rem; font-weight: 700; color: var(--dm-ink); word-break: break-all; }
.dm-file-meta { font-size: 0.8rem; color: var(--dm-muted); margin-top: 2px; }

.dm-callout {
  border-radius: 12px; padding: 12px 15px; font-size: 0.88rem;
  line-height: 1.6; border: 1px solid transparent; margin: 8px 0 14px;
}
.dm-callout-info {
  background: var(--dm-info-bg); border-color: var(--dm-info-border); color: var(--dm-info-text);
}
.dm-callout-warn {
  background: var(--dm-amber-bg); border-color: var(--dm-amber-border); color: var(--dm-warn-text);
}
.dm-callout-danger {
  background: var(--dm-red-bg); border-color: var(--dm-red-border); color: var(--dm-danger-text);
}
.dm-callout strong { font-weight: 750; }

.dm-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin: 8px 0 14px; }
.dm-stat {
  background: var(--dm-card); border: 1px solid var(--dm-border);
  border-radius: 14px; padding: 14px 16px;
}
.dm-stat-label { font-size: 0.78rem; color: var(--dm-muted); }
.dm-stat-value { font-size: 1.4rem; font-weight: 780; color: var(--dm-ink); line-height: 1.35; }
.dm-stat-sub { font-size: 0.74rem; color: var(--dm-faint); margin-top: 2px; }

.dm-feature-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-top: 10px; }
.dm-feature {
  background: var(--dm-card); border: 1px solid var(--dm-border);
  border-radius: 14px; padding: 14px 16px;
}
.dm-feature-num {
  width: 24px; height: 24px; border-radius: 8px; background: var(--dm-blue-soft);
  color: var(--dm-blue); font-size: 0.76rem; font-weight: 750;
  display: inline-flex; align-items: center; justify-content: center; margin-bottom: 8px;
}
.dm-feature-title { color: var(--dm-ink); font-weight: 680; font-size: 0.92rem; }
.dm-feature-text { color: var(--dm-muted); font-size: 0.84rem; line-height: 1.55; margin-top: 4px; }

.dm-sheet-name { font-weight: 650; color: var(--dm-ink); font-size: 0.92rem; word-break: break-word; }
.dm-mono { font-variant-numeric: tabular-nums; }
.dm-arrow { color: var(--dm-faint); padding: 0 4px; }

div[data-testid="stFileUploaderDropzone"] {
  border: 1.5px dashed var(--dm-upload-border); border-radius: 12px;
  background: var(--dm-upload-bg); padding: 24px 22px;
}
div[data-testid="stFileUploaderDropzone"]:hover {
  border-color: var(--dm-blue); background: var(--dm-upload-hover);
}
.stTabs [data-baseweb="tab-list"] { gap: 4px; }
.stExpander { border-radius: 10px; }

@media (max-width: 900px) {
  .dm-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dm-feature-grid { grid-template-columns: 1fr; }
  a.dm-github { top: 5px; right: 56px; width: 30px; height: 30px; }
  header[data-testid="stHeader"] [data-testid="stMainMenu"] {
    top: 5px !important; right: 12px !important;
    width: 30px !important; height: 30px !important;
  }
  header[data-testid="stHeader"] [data-testid="stMainMenuButton"] {
    width: 30px !important; height: 30px !important;
  }
}
</style>
"""

DARK_CSS = """
<style>
:root {
  --dm-ink: #eceef2;
  --dm-muted: #9aa3b2;
  --dm-faint: #6c7686;
  --dm-border: #262b33;
  --dm-border-soft: #1e232a;
  --dm-bg: #0f1115;
  --dm-card: #171a20;
  --dm-side: #0b0d11;
  --dm-hover: #1e232b;
  --dm-side-active: rgba(96, 165, 250, 0.14);
  --dm-side-active-border: rgba(96, 165, 250, 0.32);
  --dm-blue: #60a5fa;
  --dm-blue-soft: rgba(96, 165, 250, 0.16);
  --dm-on-primary: #0b1220;
  --dm-green: #4ade80;
  --dm-green-bg: rgba(74, 222, 128, 0.12);
  --dm-green-border: rgba(74, 222, 128, 0.30);
  --dm-amber: #fbbf24;
  --dm-amber-bg: rgba(251, 191, 36, 0.12);
  --dm-amber-border: rgba(251, 191, 36, 0.30);
  --dm-red: #f87171;
  --dm-red-bg: rgba(248, 113, 113, 0.12);
  --dm-red-border: rgba(248, 113, 113, 0.30);
  --dm-info-bg: rgba(96, 165, 250, 0.10);
  --dm-info-border: rgba(96, 165, 250, 0.30);
  --dm-info-text: #bfdbfe;
  --dm-warn-text: #fde68a;
  --dm-danger-text: #fca5a5;
  --dm-icon: #f2f4f7;
  --dm-shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.35);
  --dm-shadow-md: 0 1px 2px rgba(0, 0, 0, 0.35), 0 12px 28px rgba(0, 0, 0, 0.35);
  --dm-upload-border: #33507f;
  --dm-upload-bg: rgba(96, 165, 250, 0.06);
  --dm-upload-hover: rgba(96, 165, 250, 0.12);
  --dm-chip-blue-bg: rgba(96, 165, 250, 0.15);
  --dm-chip-blue-fg: #93c5fd;
  --dm-chip-teal-bg: rgba(45, 212, 191, 0.14);
  --dm-chip-teal-fg: #5eead4;
  --dm-chip-purple-bg: rgba(167, 139, 250, 0.15);
  --dm-chip-purple-fg: #c4b5fd;
  --dm-chip-orange-bg: rgba(251, 146, 60, 0.15);
  --dm-chip-orange-fg: #fdba74;
  --dm-chip-gray-bg: rgba(148, 163, 184, 0.15);
  --dm-chip-gray-fg: #cbd5e1;
  --dm-chip-warn-bg: rgba(251, 191, 36, 0.14);
  --dm-chip-warn-fg: #fcd34d;
  --dm-chip-warn-border: rgba(251, 191, 36, 0.32);
  --dm-chip-ok-bg: rgba(74, 222, 128, 0.14);
  --dm-chip-ok-fg: #86efac;
}
</style>
"""

# Fallback used while st.context.theme.type is still unknown on first render.
DARK_CSS_MEDIA = DARK_CSS.replace(
    "<style>", "<style>@media (prefers-color-scheme: dark) {"
).replace("</style>", "}</style>")

# ---------------------------------------------------------------------------
# Small HTML helpers
# ---------------------------------------------------------------------------


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _theme_css() -> str:
    """Return light CSS, dark CSS, or a system-preference fallback.

    Streamlit reports the active theme via ``st.context.theme.type``.  On the
    very first render it may still be unknown; in that case the dark palette is
    applied through ``prefers-color-scheme`` so OS dark mode is honoured before
    the next rerun reports the concrete theme.
    """
    try:
        theme = st.context.theme
        theme_type = (
            theme.get("type") if hasattr(theme, "get") else getattr(theme, "type", None)
        )
    except Exception:  # noqa: BLE001 - context is unavailable in bare previews
        theme_type = None
    kind = str(theme_type or "").lower()
    if kind == "dark":
        return CSS + DARK_CSS
    if kind == "light":
        return CSS
    return CSS + DARK_CSS_MEDIA


def _render_github_link() -> None:
    """GitHub project link fixed at the top-right, next to Streamlit's menu."""
    st.markdown(
        f'<a class="dm-github" href="{_e(REPO_URL)}" target="_blank" '
        'rel="noopener noreferrer" title="查看 GitHub 项目仓库" '
        f'aria-label="查看 GitHub 项目仓库">{GITHUB_ICON}</a>',
        unsafe_allow_html=True,
    )


def _render_sidebar() -> str:
    """Left navigation rail (desktop-agent layout) with module switch."""
    with st.sidebar:
        st.markdown(
            '<div class="dm-side-brand">'
            '<div class="dm-side-logo">🛡️</div>'
            '<div><div class="dm-side-name">datamask</div>'
            '<div class="dm-side-sub">脱敏工作台</div></div></div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-side-label">工作台</div>', unsafe_allow_html=True)
        mode = st.radio(
            "功能模块",
            ["脱敏", "还原", "审计", "策略"],
            horizontal=False,
            key="w_app_mode",
            label_visibility="collapsed",
        )
    return mode


def _page_head(kicker: str, title: str, lead: str) -> None:
    st.markdown(
        f'<div class="dm-page-head"><div class="dm-kicker">{_e(kicker)}</div>'
        f'<div class="dm-h1">{_e(title)}</div>'
        f'<div class="dm-lead">{_e(lead)}</div></div>',
        unsafe_allow_html=True,
    )


def _counts_chips(counts: dict[str, int]) -> str:
    chips: list[str] = []
    for kind in svc.GUI_KIND_ORDER:
        count = int(counts.get(kind, 0) or 0)
        if count <= 0:
            continue
        cls = KIND_CHIP_CLASS.get(kind, "dm-chip-gray")
        label = svc.kind_short_label(kind)
        chips.append(f'<span class="dm-chip {cls}">{_e(label)} {count}</span>')
    return "".join(chips) or '<span class="dm-muted">尚未选择工作表</span>'


def _callout(text_html: str, tone: str = "info") -> None:
    st.markdown(
        f'<div class="dm-callout dm-callout-{tone}">{text_html}</div>',
        unsafe_allow_html=True,
    )


def _column_list_text(items: list[tuple[str, str]], limit: int = 6) -> str:
    shown = [f"{sheet}.{col}" for sheet, col in items[:limit]]
    text = "、".join(_e(x) for x in shown)
    if len(items) > limit:
        text += f" 等 {len(items)} 列"
    return text


def _sample_cell(col: dict[str, Any]) -> str:
    """One real cell value of a column, shown next to its policy (local only)."""
    text, _row = svc.column_sample(col)
    if not text:
        return '<div class="dm-sample dm-sample-empty">（无数据）</div>'
    return f'<div class="dm-sample">{_e(text)}</div>'


# ---------------------------------------------------------------------------
# Session state and callbacks
# ---------------------------------------------------------------------------


def _init_state() -> None:
    defaults: dict[str, Any] = {
        "source_id": 0,
        "source": None,
        "infos": [],
        "states": {},
        "selected": [],
        "selection_rev": 0,
        "step": 1,
        "policy_revision": 0,
        "editor_rev": 0,
        "artifact": None,
        "artifact_rev": -1,
        "artifact_error": None,
        "uploader_nonce": 0,
        "error": None,
        "import_notice": None,
        "confirm_change": False,
        "restore_result": None,
        "restore_notice": None,
        "restore_error": None,
        "processed_result": None,
        "processed_error": None,
        "processed_upload_sig": None,
        "confirm_delete_run": None,
        "policy_notice": None,
        "policy_error": None,
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def _invalidate_preview() -> None:
    st.session_state.artifact = None
    st.session_state.artifact_rev = -1
    st.session_state.artifact_error = None
    st.session_state.policy_revision = int(st.session_state.policy_revision) + 1


def _reset_source() -> None:
    st.session_state.source = None
    st.session_state.infos = []
    st.session_state.states = {}
    st.session_state.selected = []
    st.session_state.selection_rev = 0
    st.session_state.step = 1
    st.session_state.source_id = int(st.session_state.source_id) + 1
    st.session_state.policy_revision = 0
    st.session_state.editor_rev = 0
    st.session_state.artifact = None
    st.session_state.artifact_rev = -1
    st.session_state.artifact_error = None
    st.session_state.error = None
    st.session_state.import_notice = None
    st.session_state.confirm_change = False


def _reset_document() -> None:
    for key in ("doc_source", "doc_fields", "doc_result", "doc_error", "doc_rev"):
        st.session_state.pop(key, None)


def _load_source(data: bytes, filename: str, cfg: dict[str, Any]) -> bool:
    _reset_source()
    _reset_document()
    try:
        safe_name = svc.validate_source_filename(filename)
        kind = svc.source_kind(safe_name)
        if kind == "excel" and safe_name.lower().endswith(".xls"):
            data, safe_name = svc.convert_xls_bytes(data, safe_name)
            st.session_state.import_notice = (
                "已将 .xls 转换为 .xlsx 处理（公式与部分格式不会保留），输出文件为 .xlsx。"
            )
        if kind in {"word", "pdf"}:
            info = svc.inspect_document(data, safe_name, cfg)
            st.session_state.doc_source = {
                "name": safe_name,
                "data": data,
                "type": kind,
                "info": info,
            }
            st.session_state.doc_fields = []
            st.session_state.doc_rev = 0
            st.session_state.doc_result = None
            st.session_state.doc_error = None
            st.session_state.error = None
            return True
        infos = svc.inspect_workbook(data, safe_name, cfg)
    except svc.GuiError as exc:
        st.session_state.error = str(exc)
        return False
    st.session_state.source = {"name": safe_name, "data": data, "size": len(data)}
    st.session_state.infos = infos
    st.session_state.states = svc.initial_states(infos)
    st.session_state.selected = [info["sheet"] for info in infos]
    st.session_state.error = None
    return True


def _selected_infos() -> list[dict[str, Any]]:
    selected = set(st.session_state.selected)
    return [info for info in st.session_state.infos if info["sheet"] in selected]


def _on_kind_change(sheet: str, col_name: str, policy_key: str) -> None:
    label = st.session_state.get(policy_key)
    kind = KIND_TO_CHOICE.get(label, "keep")
    ptype = "text" if kind == "text_redact" else "generic"
    st.session_state.states[sheet][col_name] = {
        "kind": kind,
        "type": ptype,
        "note": "",
    }
    st.session_state.import_notice = None
    _invalidate_preview()


# ---------------------------------------------------------------------------
# Document (Word/PDF) masking
# ---------------------------------------------------------------------------


def _on_doc_kind_change(index: int, key: str) -> None:
    fields = st.session_state.get("doc_fields") or []
    if 0 <= index < len(fields):
        fields[index]["kind"] = KIND_TO_DOC.get(st.session_state.get(key), "token")
    st.session_state.doc_result = None


def _on_doc_field_change() -> None:
    st.session_state.doc_result = None


def _document_occurrences(info: dict[str, Any], value: str) -> int:
    return str(info.get("text") or "").count(value)


def _render_document_page(cfg: dict[str, Any]) -> None:
    doc = st.session_state.get("doc_source") or {}
    if not doc:
        return
    info: dict[str, Any] = doc.get("info") or {}
    fields: list[dict[str, str]] = st.session_state.get("doc_fields") or []
    doc_type = str(doc.get("type"))
    type_name = {"word": "Word (.docx)", "pdf": "PDF (.pdf)"}.get(doc_type, doc_type)
    _page_head(
        "脱敏 · DOCUMENT",
        "文档脱敏",
        "为 Word / PDF 指定要脱敏的字段（例如公司名、姓名、手机号），系统在原文位置替换为一致性 Token 或打码；输出保持原格式，Token 映射写入本机加密 vault，可在还原页还原。",
    )
    if st.session_state.get("doc_error"):
        _callout(_e(st.session_state.doc_error), "danger")
        st.session_state.doc_error = None

    has_text = bool(str(info.get("text") or "").strip())
    if info.get("ocr_applied"):
        _callout(
            f"该 PDF 未检测到原始文本层，已自动使用 <strong>{_e(str(info.get('ocr_engine') or 'PP-OCRv6'))}</strong> "
            f"识别 {int(info.get('ocr_pages') or 0)} 页文字。请核对下方预览；生成时将在原位置覆盖并写入 Token。",
            "info",
        )
    if not has_text:
        if info.get("ocr_error"):
            _callout(
                "该 PDF 没有可用的文本层，自动 OCR 未成功："
                f"{_e(str(info.get('ocr_error')))}",
                "danger",
            )
        else:
            _callout(
                "该文件未读取到可选择的文本层（0 个文本区域），无法匹配字段。"
                "若为扫描版 / 图片型 PDF，请确认 OCR 识别结果。",
                "warn",
            )

    head = st.columns([4.4, 1.2], vertical_alignment="center")
    ocr_badge = " · 已自动 OCR" if info.get("ocr_applied") else ""
    head[0].markdown(
        f'<div class="dm-file-name">{_e(doc.get("name", ""))}</div>'
        f'<div class="dm-file-meta">{_e(type_name)} · '
        f'{int(info.get("segment_count") or 0)} 个文本区域{ocr_badge} · 原文件不会被修改</div>',
        unsafe_allow_html=True,
    )
    if head[1].button("更换文件", key="w_doc_change", width="stretch"):
        _reset_document()
        st.session_state.uploader_nonce += 1
        st.rerun()

    # Field list ------------------------------------------------------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">脱敏字段</div>'
            '<div class="dm-muted">命中的文本将按所选方式处理；“一致性 Token”可在本机还原，“打码”不可还原。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        rev = int(st.session_state.get("doc_rev") or 0)
        if not fields:
            st.markdown(
                '<div class="dm-muted" style="padding:4px 0 10px">还没有添加字段。可以在下方手动输入（例如“A公司”），或勾选自动识别的候选值。</div>',
                unsafe_allow_html=True,
            )
        else:
            head_cols = st.columns([3.4, 2.4, 1.2, 0.9], vertical_alignment="center")
            for col, label in zip(
                head_cols, ["字段内容", "处理方式", "出现次数", "操作"], strict=True
            ):
                col.markdown(
                    f'<div class="dm-row-head">{_e(label)}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)
            for idx, field in enumerate(fields):
                value = str(field.get("value", ""))
                cols = st.columns([3.4, 2.4, 1.2, 0.9], vertical_alignment="center")
                cols[0].markdown(
                    f'<div class="dm-row-name">{_e(value)}</div>',
                    unsafe_allow_html=True,
                )
                kind_label = DOC_KIND_LABELS.get(field.get("kind", "token"), DOC_KIND_LABELS["token"])
                selected = cols[1].selectbox(
                    f"{value} 处理方式",
                    list(DOC_KIND_LABELS.values()),
                    index=list(DOC_KIND_LABELS.values()).index(kind_label),
                    key=f"w_doc_kind_{rev}_{idx}",
                    on_change=_on_doc_kind_change,
                    args=(idx, f"w_doc_kind_{rev}_{idx}"),
                    label_visibility="collapsed",
                )
                field["kind"] = KIND_TO_DOC.get(selected, field.get("kind", "token"))
                count = _document_occurrences(info, value)
                cols[2].markdown(
                    f'<div class="dm-muted dm-mono">{count} 处</div>',
                    unsafe_allow_html=True,
                )
                if cols[3].button("删除", key=f"w_doc_del_{rev}_{idx}", width="stretch"):
                    st.session_state.doc_fields = [
                        f for i, f in enumerate(fields) if i != idx
                    ]
                    st.session_state.doc_rev = rev + 1
                    st.session_state.doc_result = None
                    st.rerun()
                if idx != len(fields) - 1:
                    st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

        add_cols = st.columns([3.4, 2.4, 1.4], vertical_alignment="bottom")
        new_value = add_cols[0].text_input(
            "新增字段内容",
            key=f"w_doc_new_value_{rev}",
            placeholder="例如：A公司",
        )
        new_kind = add_cols[1].selectbox(
            "新增字段处理方式",
            list(DOC_KIND_LABELS.values()),
            key="w_doc_new_kind",
        )
        if add_cols[2].button("添加字段", key="w_doc_add_field", width="stretch"):
            value = str(new_value or "").strip()
            if not value:
                st.session_state.doc_error = "请填写要脱敏的字段内容。"
                st.rerun()
            if any(f.get("value") == value for f in fields):
                st.session_state.doc_error = f"字段已存在：{value}"
                st.rerun()
            st.session_state.doc_fields = [
                *fields,
                {"value": value, "kind": KIND_TO_DOC.get(new_kind, "token")},
            ]
            st.session_state.doc_rev = rev + 1
            st.session_state.doc_result = None
            st.session_state.doc_error = None
            st.rerun()

        candidates = info.get("candidates") or []
        if candidates:
            st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
            cand_labels = [
                f"{item['value']}（{int(item['count'])} 处）" for item in candidates
            ]
            picked = st.multiselect(
                "自动识别的候选（手机号 / 证件号 / 邮箱等）",
                cand_labels,
                key=f"w_doc_cand_{rev}",
                placeholder="勾选后点击“加入字段列表”",
            )
            if st.button("加入字段列表", key="w_doc_apply_candidates"):
                by_label = dict(zip(cand_labels, candidates, strict=True))
                added = 0
                merged = list(fields)
                for label in picked:
                    item = by_label.get(label)
                    if not item:
                        continue
                    value = str(item["value"])
                    if any(f.get("value") == value for f in merged):
                        continue
                    merged.append({"value": value, "kind": "token"})
                    added += 1
                if added:
                    st.session_state.doc_fields = merged
                    st.session_state.doc_rev = rev + 1
                    st.session_state.doc_result = None
                    st.rerun()

    # Preview ---------------------------------------------------------------
    segments = info.get("segments") or []
    with st.expander(
        f"文档内容预览（前 {min(len(segments), 60)} 个区域）", expanded=False
    ):
        parts: list[str] = []
        for segment in segments[:60]:
            label = str(segment.get("label") or "")
            text = str(segment.get("text") or "")
            if str(segment.get("kind")) == "page":
                parts.append(f"【{label}】" + chr(10) + text)
            else:
                parts.append(f"[{label}] {text}")
        st.text((chr(10) * 2).join(parts) or "（未读取到文本内容）")

    # Generate --------------------------------------------------------------
    with st.container(border=True):
        gcols = st.columns([3.4, 2.0], vertical_alignment="bottom")
        output_name = gcols[0].text_input(
            "输出文件名",
            value=svc.default_output_name(str(doc.get("name", ""))),
            key=f"w_doc_output_{st.session_state.source_id}",
        )
        if gcols[1].button(
            "生成脱敏文档",
            key="w_doc_generate",
            type="primary",
            width="stretch",
            disabled=not has_text,
        ):
            # 输入框里有待添加字段时自动并入字段列表，避免“填了但没点添加”。
            effective_fields = list(fields)
            pending_value = str(new_value or "").strip()
            if pending_value and not any(
                f.get("value") == pending_value for f in effective_fields
            ):
                effective_fields.append(
                    {"value": pending_value, "kind": KIND_TO_DOC.get(new_kind, "token")}
                )
                st.session_state.doc_fields = effective_fields
                st.session_state.doc_rev = rev + 1
            if not effective_fields:
                st.session_state.doc_error = "请至少添加一个要脱敏的字段。"
                st.rerun()
            try:
                artifact = svc.generate_masked_document(
                    doc.get("data") or b"",
                    str(doc.get("name", "")),
                    cfg,
                    effective_fields,
                    output_name,
                )
            except svc.GuiError as exc:
                st.session_state.doc_error = str(exc)
                st.rerun()
            st.session_state.doc_result = artifact
            st.session_state.doc_error = None
            st.rerun()

    result = st.session_state.get("doc_result")
    if result is not None:
        stat_parts = " · ".join(
            f"{_e(item['value'])}→{int(item['replacements'])} 处"
            for item in result.field_stats
            if int(item.get("replacements") or 0) > 0
        )
        _callout(
            f"<strong>脱敏文档已生成</strong>：共替换 {result.total_replacements} 处，"
            f"注册 Token {result.token_count} 个，已在本机保存加密 vault（可在左侧“还原”页还原）。"
            + (f"<br>{stat_parts}" if stat_parts else ""),
            "success",
        )
        st.download_button(
            "下载脱敏文档",
            data=result.content,
            file_name=result.output_name,
            mime=DOCX_MIME if result.file_type == "word" else PDF_MIME,
            key="w_doc_download",
            width="stretch",
        )


# ---------------------------------------------------------------------------
# Change-file confirmation
# ---------------------------------------------------------------------------


def _render_change_confirm() -> None:
    if not st.session_state.get("confirm_change"):
        return
    with st.container(border=True):
        cols = st.columns([5.6, 1.2, 1.0], vertical_alignment="center")
        cols[0].markdown(
            '<div class="dm-row-name">更换文件？</div>'
            '<div class="dm-muted">当前工作表的策略配置和已生成的脱敏副本会被清空，原文件不会被修改。</div>',
            unsafe_allow_html=True,
        )
        if cols[1].button(
            "确认更换",
            key=f"w_confirm_change_{st.session_state.source_id}",
            type="primary",
            width="stretch",
        ):
            _reset_source()
            st.session_state.uploader_nonce += 1
            st.rerun()
        if cols[2].button(
            "取消",
            key=f"w_cancel_change_{st.session_state.source_id}",
            width="stretch",
        ):
            st.session_state.confirm_change = False
            st.rerun()


# ---------------------------------------------------------------------------
# Step 1: choose data
# ---------------------------------------------------------------------------


def _render_landing(cfg: dict[str, Any]) -> None:
    _page_head(
        "STEP 01 · 选择数据",
        "从一个 Excel 工作簿开始",
        "上传后读取表头、列统计和一行真实数据，并自动给出每列的建议策略；此时不会写出任何文件。",
    )
    if st.session_state.get("error"):
        _callout(_e(st.session_state.error), "danger")

    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">上传文件</div>'
            '<div class="dm-muted">支持 .xlsx / .xls / .docx / .pdf（.doc 请先另存为 .docx；.xls 自动转换为 .xlsx 处理）。文件只在本机内存和临时目录中处理。</div>',
            unsafe_allow_html=True,
        )
        upload_key = f"w_upload_{st.session_state.uploader_nonce}"
        uploaded = st.file_uploader(
            "选择文件",
            type=["xlsx", "xls", "docx", "pdf"],
            key=upload_key,
            label_visibility="collapsed",
        )
        if uploaded is not None:
            _load_source(uploaded.getvalue(), uploaded.name, cfg)
            st.session_state.uploader_nonce += 1
            st.rerun()
        st.caption("上传、解析和后续脱敏都在本机完成，不会调用任何云端接口。")

    st.write("")
    cols = st.columns([1.8, 4.2], vertical_alignment="center")
    if cols[0].button(
        "载入示例数据体验",
        key="w_use_example",
        icon=":material/science:",
        width="stretch",
    ):
        try:
            with st.spinner("正在生成示例工作簿…"):
                demo = svc.build_example_workbook()
            _load_source(demo, "示例数据.xlsx", cfg)
            st.session_state.uploader_nonce += 1
            st.rerun()
        except Exception as exc:  # noqa: BLE001
            st.session_state.error = f"示例数据生成失败：{exc}"
            st.session_state.uploader_nonce += 1
            st.rerun()

    st.markdown(
        """
        <div class="dm-feature-grid">
          <div class="dm-feature">
            <div class="dm-feature-num">1</div>
            <div class="dm-feature-title">表格与文档都支持</div>
            <div class="dm-feature-text">Excel（.xlsx/.xls）按列给出策略建议；Word（.docx）/PDF 支持指定字段脱敏，均可一键还原。</div>
          </div>
          <div class="dm-feature">
            <div class="dm-feature-num">2</div>
            <div class="dm-feature-title">逐列确认，批量调整</div>
            <div class="dm-feature-text">每列都能单独选择 Token、平移、缩放或保留原值；也可导入已有策略 YAML。</div>
          </div>
          <div class="dm-feature">
            <div class="dm-feature-num">3</div>
            <div class="dm-feature-title">可下载，也可本机还原</div>
            <div class="dm-feature-text">预览与下载文件来自同一次脱敏；加密 vault 保存在本机，可在“还原”页还原 Token、数值与日期，原文件始终不会被修改。</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_step1(cfg: dict[str, Any]) -> None:
    source = st.session_state.source
    infos: list[dict[str, Any]] = st.session_state.infos
    states: dict[str, dict[str, dict]] = st.session_state.states
    sid = st.session_state.source_id

    _page_head(
        "STEP 01 · 选择数据",
        "确认工作簿和工作表",
        "勾选需要脱敏的工作表。未勾选的工作表不会进入脱敏副本，也不会参与后续生成。",
    )
    if st.session_state.get("error"):
        _callout(_e(st.session_state.error), "danger")

    total_rows = sum(int(info["rows"]) for info in infos)
    with st.container(border=True):
        top = st.columns([6.2, 1.3, 1.0], vertical_alignment="center")
        top[0].markdown(
            f'<div class="dm-file-card"><div class="dm-file-icon">XLSX</div>'
            f'<div><div class="dm-file-name">{_e(source["name"])}</div>'
            f'<div class="dm-file-meta">{_format_size(int(source["size"]))}'
            f'<span class="dm-arrow">·</span>{len(infos)} 个工作表'
            f'<span class="dm-arrow">·</span>{total_rows} 行</div></div></div>',
            unsafe_allow_html=True,
        )
        top[1].markdown(
            '<div style="text-align:right"><span class="dm-chip dm-chip-ok">已读取表头</span></div>',
            unsafe_allow_html=True,
        )
        if top[2].button(
            "更换文件",
            key=f"w_change_file_{sid}",
            width="stretch",
        ):
            st.session_state.confirm_change = True
            st.rerun()

    st.write("")
    selected_before = list(st.session_state.selected)
    selected_now: list[str] = []
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">选择工作表</div>'
            '<div class="dm-muted">默认全部选中；每个工作表会单独应用列策略，Token 在选中的工作表之间保持一致。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        head = st.columns([0.45, 2.6, 0.9, 0.9, 3.6], vertical_alignment="center")
        for col, text in zip(
            head,
            ["", "工作表", "行数", "列数", "当前策略概览"],
            strict=True,
        ):
            if text:
                col.markdown(
                    f'<div class="dm-row-head">{_e(text)}</div>',
                    unsafe_allow_html=True,
                )
        st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

        for idx, info in enumerate(infos):
            sheet = info["sheet"]
            cols = st.columns([0.45, 2.6, 0.9, 0.9, 3.6], vertical_alignment="center")
            checked = cols[0].checkbox(
                f"选择工作表 {sheet}",
                value=True,
                key=f"w_sheet_{sid}_{idx}",
                label_visibility="collapsed",
            )
            if checked:
                selected_now.append(sheet)
            cols[1].markdown(
                f'<div class="dm-sheet-name">{_e(sheet)}</div>',
                unsafe_allow_html=True,
            )
            cols[2].markdown(
                f'<div class="dm-muted dm-mono">{int(info["rows"])}</div>',
                unsafe_allow_html=True,
            )
            cols[3].markdown(
                f'<div class="dm-muted dm-mono">{int(info["cols"])}</div>',
                unsafe_allow_html=True,
            )
            counts = svc.count_policies([info], states)
            cols[4].markdown(
                f"<div>{_counts_chips(counts)}</div>",
                unsafe_allow_html=True,
            )
            if idx != len(infos) - 1:
                st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

    if selected_now != selected_before:
        st.session_state.selected = selected_now
        st.session_state.selection_rev = int(st.session_state.selection_rev) + 1
        _invalidate_preview()

    selected_infos = [info for info in infos if info["sheet"] in set(selected_now)]
    sel_rows = sum(int(info["rows"]) for info in selected_infos)
    counts = svc.count_policies(selected_infos, states)
    with st.container(border=True):
        foot = st.columns([6.4, 2.1], vertical_alignment="center")
        foot[0].markdown(
            f'<div class="dm-row-name">已选择 {len(selected_infos)} / {len(infos)} 个工作表'
            f'<span class="dm-muted" style="font-weight:400"> · {sel_rows} 行</span></div>'
            f'<div style="margin-top:4px">{_counts_chips(counts)}</div>',
            unsafe_allow_html=True,
        )
        if foot[1].button(
            "下一步：配置策略 →",
            key="w_step1_next",
            type="primary",
            disabled=not selected_infos,
            width="stretch",
        ):
            st.session_state.step = 2
            st.rerun()
    if not selected_infos:
        _callout("请至少勾选一个工作表后再继续。", "warn")


# ---------------------------------------------------------------------------
# Step 2: configure policies
# ---------------------------------------------------------------------------


def _render_step2(cfg: dict[str, Any]) -> None:
    source = st.session_state.source
    states: dict[str, dict[str, dict]] = st.session_state.states
    selected_infos = _selected_infos()
    sid = st.session_state.source_id
    srev = st.session_state.selection_rev

    if not selected_infos:
        _callout("当前没有选中的工作表，请返回上一步勾选工作表。", "warn")
        if st.button("← 返回选择工作表", key="w_step2_empty_back"):
            st.session_state.step = 1
            st.rerun()
        return

    _page_head(
        "STEP 02 · 配置策略",
        "逐列确认脱敏策略",
        "系统按数据类型给出默认建议：日期 → 日期平移，文本 → 一致性 Token，数值 → 保留原值；并附一行真实数据方便核对。改动过的列会标记“已修改”；带红色提示的列需要先处理，才能生成预览。",
    )
    if st.session_state.get("import_notice"):
        st.success(st.session_state.import_notice)
        st.session_state.import_notice = None

    sheet_names = [info["sheet"] for info in selected_infos]
    tab_key = f"w_sheet_tab_{sid}_{srev}"
    ncols = st.columns([5.6, 1.4], vertical_alignment="center")
    active_sheet = ncols[0].segmented_control(
        "当前工作表",
        sheet_names,
        selection_mode="single",
        default=sheet_names[0],
        required=True,
        key=tab_key,
        label_visibility="collapsed",
    )
    if active_sheet not in sheet_names:
        active_sheet = sheet_names[0]
    active_info = next(info for info in selected_infos if info["sheet"] == active_sheet)

    sheet_modified = any(
        svc.is_policy_modified(col, states[active_sheet].get(col["name"], {}))
        for col in active_info["columns"]
    )
    if ncols[1].button(
        "恢复本表建议",
        key=f"w_reset_sheet_{sid}_{active_sheet}",
        icon=":material/restart_alt:",
        disabled=not sheet_modified,
        width="stretch",
        help="撤销当前工作表的修改，恢复自动建议",
    ):
        st.session_state.states[active_sheet] = svc.initial_states([active_info])[
            active_sheet
        ]
        _invalidate_preview()
        st.session_state.editor_rev += 1
        st.session_state.import_notice = "已恢复当前工作表的自动建议。"
        st.rerun()

    sheet_counts = svc.count_policies([active_info], states)
    st.markdown(
        f'<div style="margin:2px 0 10px"><span class="dm-muted">'
        f"{_e(active_sheet)} · {int(active_info['rows'])} 行 × {int(active_info['cols'])} 列"
        f'</span><span class="dm-arrow">·</span>{_counts_chips(sheet_counts)}</div>',
        unsafe_allow_html=True,
    )

    tool_left, tool_right = st.columns(2, gap="small")
    with tool_left:
        # Import an existing policy YAML.
        import_error: str | None = None
        with st.expander("导入已有策略 YAML", expanded=False):
            st.caption(
                "按同名工作表和列匹配当前文件；找不到的列会被忽略，其他列沿用当前设置。"
            )
            imp_cols = st.columns([4.2, 1.4], vertical_alignment="bottom")
            upload_key = f"w_policy_upload_{sid}_{st.session_state.editor_rev}"
            policy_file = imp_cols[0].file_uploader(
                "策略 YAML 文件",
                type=["yaml", "yml"],
                key=upload_key,
                label_visibility="collapsed",
            )
            if imp_cols[1].button(
                "应用导入策略",
                key=f"w_apply_import_{sid}_{st.session_state.editor_rev}",
                disabled=policy_file is None,
                width="stretch",
            ):
                try:
                    result = svc.import_policy_yaml(
                        policy_file.getvalue(), selected_infos, states
                    )
                except svc.GuiError as exc:
                    import_error = str(exc)
                else:
                    if result.applied == 0:
                        extra = ""
                        if result.skipped:
                            extra = f" 未匹配：{_column_list_text([tuple(x.split('.', 1)) for x in result.skipped[:6]])}"
                        import_error = (
                            "没有找到与当前工作表/列匹配的策略，未做修改。" + extra
                        )
                    else:
                        st.session_state.states = result.states
                        _invalidate_preview()
                        st.session_state.editor_rev += 1
                        message = f"已应用 {result.applied} 列策略。"
                        if result.skipped:
                            message += f" 已忽略 {len(result.skipped)} 个未匹配项。"
                        st.session_state.import_notice = message
                        st.rerun()
            if import_error:
                _callout(_e(import_error), "danger")
    with tool_right:
        # Bulk edit.
        col_names = [col["name"] for col in active_info["columns"]]
        with st.expander("批量设置所选列", expanded=False):
            bcols = st.columns([3.1, 2.1, 1.3], vertical_alignment="bottom")
            bulk_rev = st.session_state.editor_rev
            sheet_idx = sheet_names.index(active_sheet)
            chosen_cols = bcols[0].multiselect(
                "选择列",
                col_names,
                key=f"w_bulk_cols_{sid}_{bulk_rev}_{sheet_idx}",
                placeholder="选择一列或多列",
            )
            target_choice = bcols[1].selectbox(
                "批量设为",
                svc.GUI_KIND_CHOICES,
                key=f"w_bulk_kind_{sid}_{bulk_rev}_{sheet_idx}",
            )
            target_kind = KIND_TO_CHOICE.get(target_choice, "token")
            if bcols[2].button(
                "应用到所选",
                key=f"w_bulk_apply_{sid}_{bulk_rev}_{sheet_idx}",
                disabled=not chosen_cols,
                width="stretch",
            ):
                target_type = "text" if target_kind == "text_redact" else "generic"
                for name in chosen_cols:
                    st.session_state.states[active_sheet][name] = {
                        "kind": target_kind,
                        "type": target_type,
                        "note": "",
                    }
                _invalidate_preview()
                st.session_state.editor_rev += 1
                st.session_state.import_notice = (
                    f"已把 {len(chosen_cols)} 列设为「{svc.kind_label(target_kind)}」。"
                )
                st.rerun()

    # Policy table.
    sid = st.session_state.source_id
    rev = st.session_state.editor_rev
    sheet_idx = sheet_names.index(active_sheet)
    widths = [1.5, 1.9, 0.95, 1.1, 1.6, 2.3]
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">逐列确认策略</div>'
            '<div class="dm-muted">“真实数据示例”展示该列一个真实原值，方便判断策略是否合适；'
            "原值只在本机页面显示，不会写入下载的脱敏副本或策略文件。</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        header = st.columns(widths, vertical_alignment="center")
        for col, label in zip(
            header,
            [
                "列名",
                "真实数据示例",
                "数据概况",
                "系统建议",
                "脱敏策略",
                "说明",
            ],
            strict=True,
        ):
            col.markdown(
                f'<div class="dm-row-head">{_e(label)}</div>',
                unsafe_allow_html=True,
            )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)

        columns = active_info["columns"]
        if not columns:
            st.info("这个工作表没有可配置的列。")
        for col_idx, col in enumerate(columns):
            name = col["name"]
            policy = states[active_sheet].get(
                name, {"kind": "keep", "type": "generic", "note": ""}
            )
            policy_kind = policy.get("kind", "keep")
            if policy_kind not in svc.GUI_KIND_ORDER:
                policy_kind = "keep"
            policy_key = f"w_pol_{sid}_{rev}_{sheet_idx}_{col_idx}"
            row = st.columns(widths, vertical_alignment="center")

            modified = svc.is_policy_modified(col, policy)
            badge = '<span class="dm-modified">已修改</span>' if modified else ""
            row[0].markdown(
                f'<div class="dm-row-name">{_e(name)}{badge}</div>',
                unsafe_allow_html=True,
            )
            row[1].markdown(_sample_cell(col), unsafe_allow_html=True)
            row[2].markdown(
                f'<div class="dm-muted dm-mono">{int(col["non_null"])} 非空<br>'
                f"{int(col['unique'])} 唯一</div>",
                unsafe_allow_html=True,
            )
            row[3].markdown(
                f'<div class="dm-muted">{_e(svc.policy_label(col["kind"]))}</div>',
                unsafe_allow_html=True,
            )

            current_choice = svc.kind_label(policy_kind)
            kind_index = (
                svc.GUI_KIND_CHOICES.index(current_choice)
                if current_choice in svc.GUI_KIND_CHOICES
                else len(svc.GUI_KIND_CHOICES) - 1
            )
            row[4].selectbox(
                "脱敏策略",
                svc.GUI_KIND_CHOICES,
                index=kind_index,
                key=policy_key,
                on_change=_on_kind_change,
                args=(active_sheet, name, policy_key),
                label_visibility="collapsed",
            )

            problem = svc.column_policy_problem(col, policy)
            if problem:
                row[5].markdown(
                    f'<div class="dm-row-error">⚠ {_e(problem)}</div>',
                    unsafe_allow_html=True,
                )
            else:
                cls = "dm-row-warn" if policy_kind == "keep" else "dm-muted"
                row[5].markdown(
                    f'<div class="{cls}">{_e(svc.kind_help(policy_kind))}</div>',
                    unsafe_allow_html=True,
                )
            if col_idx != len(columns) - 1:
                st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

    # Validation across all selected sheets.
    problems: list[str] = []
    try:
        svc.validate_states(selected_infos, states)
    except svc.PolicyValidationError as exc:
        problems = exc.problems
    if problems:
        items = "".join(f"<div>• {_e(p)}</div>" for p in problems[:8])
        if len(problems) > 8:
            items += f"<div>… 另有 {len(problems) - 8} 项</div>"
        _callout(
            f"<strong>还有 {len(problems)} 个问题需要先处理</strong>{items}", "danger"
        )

    policy_bytes: bytes | None = None
    if not problems:
        try:
            policy_bytes = svc.export_policy_yaml(selected_infos, states)
        except svc.GuiError:
            policy_bytes = None

    total_counts = svc.count_policies(selected_infos, states)
    total_cols = sum(len(info["columns"]) for info in selected_infos)
    keep_count = total_counts.get("keep", 0)
    summary_parts = [f"{len(selected_infos)} 个工作表", f"{total_cols} 列"]
    if keep_count:
        summary_parts.append(f"⚠ {keep_count} 列保留原值")
    with st.container(border=True):
        foot = st.columns([1.15, 4.3, 1.65, 1.55], vertical_alignment="center")
        if foot[0].button("← 上一步", key="w_step2_back", width="stretch"):
            st.session_state.step = 1
            st.rerun()
        foot[1].markdown(
            '<div class="dm-row-name">' + _e(" · ".join(summary_parts)) + "</div>"
            '<div class="dm-muted">生成后仍可返回修改；修改策略会使旧预览失效。</div>',
            unsafe_allow_html=True,
        )
        foot[2].download_button(
            "下载策略 YAML",
            data=policy_bytes if policy_bytes is not None else b"",
            file_name=svc.default_policy_name(svc.default_output_name(source["name"])),
            mime=YAML_MIME,
            disabled=policy_bytes is None,
            width="stretch",
            key=f"w_dl_policy_step2_{sid}",
        )
        if foot[3].button(
            "生成预览 →",
            key="w_step2_next",
            type="primary",
            disabled=bool(problems),
            width="stretch",
        ):
            st.session_state.step = 3
            st.rerun()


# ---------------------------------------------------------------------------
# Step 3: preview and export
# ---------------------------------------------------------------------------


def _generate_artifact(cfg: dict[str, Any]) -> svc.MaskArtifact | None:
    source = st.session_state.source
    selected_infos = _selected_infos()
    states = st.session_state.states
    if source is None or not selected_infos:
        st.session_state.artifact_error = (
            "当前没有可脱敏的数据，请返回选择文件和工作表。"
        )
        return None
    try:
        with st.status("正在生成脱敏副本…", expanded=True) as status:
            st.write("读取选中的工作表，逐列应用脱敏策略")
            artifact = svc.generate_masked_workbook(
                source["data"],
                source["name"],
                cfg,
                selected_infos,
                states,
                svc.default_output_name(source["name"]),
            )
            st.write("生成脱敏副本，并提取同一次运行的预览样本")
            status.update(label="脱敏副本已生成", state="complete", expanded=False)
        return artifact
    except svc.PolicyValidationError as exc:
        st.session_state.artifact_error = "策略校验未通过：\n" + "\n".join(
            f"• {p}" for p in exc.problems
        )
    except svc.GuiError as exc:
        st.session_state.artifact_error = str(exc)
    except Exception as exc:  # noqa: BLE001
        st.session_state.artifact_error = f"生成脱敏文件失败：{exc}"
    return None


def _render_step3(cfg: dict[str, Any]) -> None:
    source = st.session_state.source
    selected_infos = _selected_infos()
    sid = st.session_state.source_id
    srev = st.session_state.selection_rev

    _page_head(
        "STEP 03 · 预览与导出",
        "核对脱敏效果，然后下载副本",
        "预览与下载文件来自同一次脱敏执行，Token、日期平移和数值变换完全一致。原文件不会被修改。",
    )

    artifact: svc.MaskArtifact | None = st.session_state.artifact
    revision = int(st.session_state.policy_revision)
    stale = artifact is None or int(st.session_state.artifact_rev) != revision
    if stale and st.session_state.artifact_error is None:
        artifact = _generate_artifact(cfg)
        if artifact is not None:
            st.session_state.artifact = artifact
            st.session_state.artifact_rev = revision

    if st.session_state.artifact_error:
        _callout(
            "<strong>暂时无法生成脱敏副本</strong><br>"
            + _e(st.session_state.artifact_error).replace("\n", "<br>"),
            "danger",
        )
        ecols = st.columns([1.4, 1.2, 4.4])
        if ecols[0].button("← 返回修改策略", key="w_error_back", type="primary"):
            st.session_state.step = 2
            st.session_state.artifact_error = None
            st.rerun()
        if ecols[1].button("重试生成", key="w_error_retry"):
            st.session_state.artifact_error = None
            st.rerun()
        return

    artifact = st.session_state.artifact
    if artifact is None:
        return
    assert source is not None

    sheet_names = [info["sheet"] for info in selected_infos]
    total_rows = sum(artifact.sheet_rows.get(name, 0) for name in sheet_names)
    total_cols = sum(len(info["columns"]) for info in selected_infos)
    keep_count = len(artifact.kept_columns)
    masked_cols = total_cols - keep_count
    removed_note = f"另有 {keep_count} 列原样保留" if keep_count else "全部列已脱敏"

    st.markdown(
        f"""
        <div class="dm-stats">
          <div class="dm-stat"><div class="dm-stat-label">工作表</div>
            <div class="dm-stat-value">{len(sheet_names)}</div>
            <div class="dm-stat-sub">已选中并写入副本</div></div>
          <div class="dm-stat"><div class="dm-stat-label">数据行</div>
            <div class="dm-stat-value">{total_rows}</div>
            <div class="dm-stat-sub">每个工作表分别保留原行数</div></div>
          <div class="dm-stat"><div class="dm-stat-label">已脱敏列</div>
            <div class="dm-stat-value">{masked_cols}</div>
            <div class="dm-stat-sub">{removed_note}</div></div>
          <div class="dm-stat"><div class="dm-stat-label">保留原值列</div>
            <div class="dm-stat-value">{keep_count}</div>
            <div class="dm-stat-sub">请确认这些列不含敏感信息</div></div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if keep_count:
        _callout(
            f"<strong>有 {keep_count} 列将保持原样：</strong>"
            f"{_column_list_text(artifact.kept_columns, 6)}。请确认这些列不包含敏感信息。",
            "warn",
        )
    _callout(
        "<strong>本次脱敏已在本机保存加密 vault 和还原密钥。</strong>"
        "可切换到左侧“还原”页还原本次脱敏副本，或上传处理后的表格按 Token/列参数映射还原；"
        "vault 与密钥只保存在本机，不会随下载的 Excel 一起外发。",
        "info",
    )

    # Preview area.
    preview_rev_key = f"w_preview_sheet_{sid}_{srev}"
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">效果预览</div>'
            '<div class="dm-muted">默认只显示脱敏结果；打开对照后原值仅在本机页面中显示，不会写入缓存或导出文件。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        ctrl = st.columns([3.6, 1.1, 1.9], vertical_alignment="bottom")
        preview_sheet = ctrl[0].radio(
            "预览工作表",
            sheet_names,
            horizontal=True,
            key=preview_rev_key,
            label_visibility="collapsed",
        )
        if preview_sheet not in sheet_names:
            preview_sheet = sheet_names[0]
        row_options = [10, 20, 50]
        n_rows = ctrl[1].selectbox(
            "预览行数",
            row_options,
            index=1,
            key=f"w_preview_rows_{sid}",
        )
        show_original = ctrl[2].toggle(
            "显示原值对照（仅本地）",
            value=False,
            key=f"w_preview_original_{sid}",
        )

        masked_sample = artifact.preview_samples.get(preview_sheet, pd.DataFrame())
        original_sample = artifact.originals_samples.get(preview_sheet, pd.DataFrame())
        n_show = min(int(n_rows), len(masked_sample), len(original_sample))
        masked_view = masked_sample.head(n_show)
        original_view = original_sample.head(n_show)
        total_sheet_rows = artifact.sheet_rows.get(preview_sheet, len(original_sample))
        info_line = f"显示前 {n_show} 行，共 {total_sheet_rows} 行"
        st.caption(info_line)

        grid_height = min(560, max(150, 38 * n_show + 44))
        if show_original:
            left, right = st.columns(2, gap="medium")
            with left:
                st.markdown("**脱敏后（将写入副本）**")
                st.dataframe(
                    masked_view,
                    hide_index=True,
                    width="stretch",
                    height=grid_height,
                )
            with right:
                st.markdown("**原值对照（仅本机查看）**")
                st.dataframe(
                    original_view,
                    hide_index=True,
                    width="stretch",
                    height=grid_height,
                )
        else:
            st.markdown("**脱敏后（将写入副本）**")
            st.dataframe(
                masked_view,
                hide_index=True,
                width="stretch",
                height=grid_height,
            )

        with st.expander("逐列核对：非空数与唯一值变化", expanded=False):
            stats_rows: list[dict[str, Any]] = []
            for entry in artifact.column_stats.get(preview_sheet, []):
                stats_rows.append(
                    {
                        "列名": entry["name"],
                        "策略": entry["policy"],
                        "原非空": str(entry["original_non_null"]),
                        "脱敏后非空": str(entry["masked_non_null"]),
                        "原唯一值": str(entry["original_unique"]),
                        "脱敏后唯一值": str(entry["masked_unique"]),
                    }
                )
            st.dataframe(
                pd.DataFrame(stats_rows),
                hide_index=True,
                width="stretch",
            )

    # Export area.
    out_key = f"w_output_name_{sid}"
    default_out = svc.default_output_name(source["name"])
    out_cols = st.columns([3.4, 1.3, 1.3], vertical_alignment="bottom")
    with out_cols[0]:
        current_name = st.text_input(
            "输出文件名",
            value=st.session_state.get(out_key, default_out),
            key=out_key,
            max_chars=200,
            help="下载时使用这个文件名；不会写入或覆盖原文件。",
        )
    name_error: str | None = None
    valid_name: str | None = None
    try:
        valid_name = svc.validate_output_name(current_name or "", source["name"])
    except svc.GuiError as exc:
        name_error = str(exc)

    download_name = valid_name or default_out
    download_ready = artifact is not None and name_error is None
    out_cols[1].download_button(
        "下载脱敏副本 .xlsx",
        data=artifact.content if artifact is not None else b"",
        file_name=download_name,
        mime=XLSX_MIME,
        type="primary",
        disabled=not download_ready,
        width="stretch",
        key=f"w_download_xlsx_{sid}",
    )

    policy_bytes: bytes | None = None
    try:
        policy_bytes = svc.export_policy_yaml(selected_infos, st.session_state.states)
    except svc.GuiError:
        policy_bytes = None
    out_cols[2].download_button(
        "下载策略 YAML",
        data=policy_bytes if policy_bytes is not None else b"",
        file_name=svc.default_policy_name(download_name),
        mime=YAML_MIME,
        disabled=policy_bytes is None,
        width="stretch",
        key=f"w_download_policy_{sid}",
    )
    if name_error:
        _callout(_e(name_error), "danger")
    else:
        st.caption(
            "下载文件包含脱敏后的数据工作表，以及「脱敏策略」「脱敏后结构」两个说明工作表。"
            "如需复用本次配置，可同时下载策略 YAML。"
        )

    st.write("")
    with st.container(border=True):
        foot = st.columns([1.6, 5.2, 1.2], vertical_alignment="center")
        if foot[0].button("← 返回修改策略", key="w_step3_back", width="stretch"):
            st.session_state.step = 2
            st.rerun()
        foot[1].markdown(
            '<div class="dm-muted">修改任意策略都会使当前预览和下载文件失效，需要重新生成。</div>',
            unsafe_allow_html=True,
        )
        if foot[2].button(
            "更换文件",
            key=f"w_change_file_{sid}_preview",
            width="stretch",
        ):
            st.session_state.confirm_change = True
            st.rerun()


# ---------------------------------------------------------------------------
# Restore page
# ---------------------------------------------------------------------------


def _render_restore_result(result: svc.RestoredArtifact) -> None:
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">还原结果</div>'
            '<div class="dm-muted">还原文件只保存在当前页面内存中，不会写入磁盘；下载后请妥善保管。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        st.markdown(
            f"""
            <div class="dm-stats">
              <div class="dm-stat"><div class="dm-stat-label">已还原列</div>
                <div class="dm-stat-value">{len(result.restored_columns)}</div>
                <div class="dm-stat-sub">Token / 文本 / 数值 / 日期</div></div>
              <div class="dm-stat"><div class="dm-stat-label">还原单元格</div>
                <div class="dm-stat-value">{result.total_restored_cells}</div>
                <div class="dm-stat-sub">Token {result.replaced_tokens} 处</div></div>
              <div class="dm-stat"><div class="dm-stat-label">数值 / 日期</div>
                <div class="dm-stat-value">{result.restored_numbers + result.restored_dates}</div>
                <div class="dm-stat-sub">数值 {result.restored_numbers} 个 · 日期 {result.restored_dates} 个</div></div>
              <div class="dm-stat"><div class="dm-stat-label">未匹配 Token</div>
                <div class="dm-stat-value">{result.unresolved_tokens}</div>
                <div class="dm-stat-sub">vault 中找不到原值的 Token</div></div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if result.failed_cells:
            details = "；".join(
                f"{item.get('sheet', '')}.{item.get('column', '')} {item.get('cell', '')}：{item.get('reason', '')}"
                for item in result.failed_cells[:6]
            )
            _callout(
                f"<strong>部分单元格未能还原（{len(result.failed_cells)} 项）：</strong>{_e(details)}"
                + (" 等" if len(result.failed_cells) > 6 else ""),
                "warn",
            )
        if result.unresolved_tokens:
            _callout(
                f"有 {result.unresolved_tokens} 处 Token 未在当前 vault 中找到原值，已按原样保留。"
                "请确认使用的 vault 与脱敏副本来自同一次脱敏。",
                "warn",
            )

        out_key = f"w_restored_output_{result.run_id}"
        rcols = st.columns([3.4, 1.5, 1.2], vertical_alignment="bottom")
        with rcols[0]:
            current_name = st.text_input(
                "还原文件名",
                value=st.session_state.get(out_key, result.suggested_output_name),
                key=out_key,
                max_chars=200,
                help="下载时使用这个文件名；不能与原文件（来源文件）同名。",
            )
        name_error: str | None = None
        valid_name: str | None = None
        try:
            valid_name = svc.validate_output_name(
                current_name or "", result.source_filename
            )
        except svc.GuiError as exc:
            name_error = str(exc)
        rcols[1].download_button(
            "下载还原文件 .xlsx",
            data=result.content,
            file_name=valid_name or result.suggested_output_name,
            mime=XLSX_MIME,
            type="primary",
            disabled=valid_name is None,
            width="stretch",
            key=f"w_restore_download_{result.run_id}",
        )
        if rcols[2].button(
            "清除结果",
            key=f"w_restore_clear_{result.run_id}",
            width="stretch",
        ):
            st.session_state.restore_result = None
            st.rerun()
        if name_error:
            _callout(_e(name_error), "danger")
        else:
            st.caption(
                "还原文件包含原始敏感数据，请只保存到可信位置；使用完毕后可点击“清除结果”移除页面中的还原副本。"
            )


def _render_processed_restore_result(result: svc.ProcessedRestoreResult) -> None:
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">处理后表还原结果</div>'
            '<div class="dm-muted">已按所选脱敏记录替换单元格中的 <code>⟦T:...⟧</code> Token，'
            "并按 vault 参数反推匹配到的数值/日期列；表格结构、行列和其它值保持不变。"
            "还原文件只保存在当前页面内存中，不会写入磁盘。</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        st.markdown(
            f"""
            <div class="dm-stats">
              <div class="dm-stat"><div class="dm-stat-label">已替换 Token</div>
                <div class="dm-stat-value">{result.replaced_tokens}</div>
                <div class="dm-stat-sub">数值 {result.restored_numbers} 个 · 日期 {result.restored_dates} 个</div></div>
              <div class="dm-stat"><div class="dm-stat-label">修改单元格</div>
                <div class="dm-stat-value">{result.changed_cells}</div>
                <div class="dm-stat-sub">涉及 {len(result.sheets)} 个工作表</div></div>
              <div class="dm-stat"><div class="dm-stat-label">未匹配 Token</div>
                <div class="dm-stat-value">{result.unresolved_tokens}</div>
                <div class="dm-stat-sub">当前记录中找不到原值</div></div>
              <div class="dm-stat"><div class="dm-stat-label">使用脱敏记录</div>
                <div class="dm-stat-value" style="font-size:0.92rem">{_e(result.run_id)}</div>
                <div class="dm-stat-sub">来源：{_e(result.run_source_filename or "—")}</div></div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if result.restored_columns:
            shown = "、".join(
                f"{item.get('sheet', '')}.{item.get('column', '')}（"
                f"{svc.kind_label(str(item.get('kind', '')))}，{item.get('cells', 0)} 格）"
                for item in result.restored_columns[:8]
            )
            if len(result.restored_columns) > 8:
                shown += f" 等 {len(result.restored_columns)} 列"
            st.caption("已按 vault 参数反推数值/日期列：" + shown)
        if result.ambiguous_columns:
            _callout(
                "<strong>以下列在多个工作表中参数不同，无法自动确定来源，已跳过：</strong>"
                + _e("、".join(result.ambiguous_columns[:8]))
                + (" 等" if len(result.ambiguous_columns) > 8 else "")
                + "。请让工作表名与脱敏时一致后再上传。",
                "warn",
            )
        if result.unresolved_tokens:
            _callout(
                f"有 {result.unresolved_tokens} 处 Token 未在当前脱敏记录中找到原值，已按原样保留。"
                "请确认选择的脱敏记录与生成该表时使用的是同一次脱敏。",
                "warn",
            )
        out_key = f"w_processed_output_{result.result_id}"
        pcols = st.columns([3.4, 1.5, 1.2], vertical_alignment="bottom")
        with pcols[0]:
            current_name = st.text_input(
                "还原文件名",
                value=st.session_state.get(out_key, result.suggested_output_name),
                key=out_key,
                max_chars=200,
                help="下载时使用这个文件名；不会覆盖或修改你上传的文件。",
            )
        name_error: str | None = None
        valid_name: str | None = None
        try:
            valid_name = svc.validate_output_name(
                current_name or "", result.input_filename
            )
        except svc.GuiError as exc:
            name_error = str(exc)
        pcols[1].download_button(
            "下载还原文件 .xlsx",
            data=result.content,
            file_name=valid_name or result.suggested_output_name,
            mime=XLSX_MIME,
            type="primary",
            disabled=valid_name is None,
            width="stretch",
            key=f"w_processed_download_{result.result_id}",
        )
        if pcols[2].button(
            "清除结果",
            key=f"w_processed_clear_{result.result_id}",
            width="stretch",
        ):
            st.session_state.processed_result = None
            st.rerun()
        if name_error:
            _callout(_e(name_error), "danger")
        else:
            st.caption(
                "还原结果包含原值，请只保存到可信位置；使用完毕后可点击“清除结果”移除页面中的还原副本。"
            )


def _render_restore_page(cfg: dict[str, Any]) -> None:
    _page_head(
        "还原 · RESTORE",
        "还原脱敏文件",
        "使用本机保存的加密 vault 与密钥，还原本工作台生成的脱敏副本，或还原经过筛选、汇总、二次加工后仍保留脱敏 Token 的表格。还原在本机内存中完成，不调用云端接口。",
    )
    if st.session_state.get("restore_notice"):
        st.success(st.session_state.restore_notice)
        st.session_state.restore_notice = None
    _callout(
        "<strong>可还原：</strong>一致性 Token、文本内嵌 Token（包括分类汇总/加工后仍保留 Token 的表格）、"
        "数值仿射/比例、日期平移；处理后的表格会按 Token 与列参数映射还原，同时保持表格结构和其它单元格不变。<br>"
        "<strong>还原结果包含原值</strong>，请仅保存到可信位置。",
        "warn",
    )

    try:
        runs = svc.list_runs()
    except svc.GuiError as exc:
        runs = []
        _callout(_e(exc), "danger")

    # Arbitrary processed workbook restore: token map lookup only -------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">还原处理后的表（按 Token 与列参数映射）</div>'
            '<div class="dm-muted">上传经过分类汇总、筛选、透视、合并等处理的 .xlsx 文件；'
            "程序会还原单元格中的脱敏 Token（<code>⟦T:...⟧</code>），并按 vault 参数反推可匹配的"
            "数值（affine/scale）和日期（date_shift）列。程序会自动按 Token 命中情况推荐脱敏记录；"
            "含透视表或公式缓存的表建议先复制为值再还原。目前处理后上传还原仅支持 .xlsx 表格；"
            "Word/PDF 脱敏副本请在下方“本机可还原记录”中一键还原。</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        uploaded = st.file_uploader(
            "上传处理后的表格",
            type=["xlsx"],
            key="w_processed_upload",
            label_visibility="collapsed",
        )
        uploaded_data = uploaded.getvalue() if uploaded is not None else b""
        sig = hashlib.sha256(uploaded_data).hexdigest() if uploaded_data else None
        if sig != st.session_state.get("processed_upload_sig"):
            st.session_state.processed_upload_sig = sig
            st.session_state.processed_result = None
            st.session_state.processed_error = None

        tokens: set[str] = set()
        matches: dict[str, dict[str, int]] = {}
        scan_error: str | None = None
        if uploaded is not None:
            try:
                tokens = svc.scan_processed_workbook(uploaded_data, uploaded.name)
                matches = svc.match_runs_for_workbook(uploaded_data, uploaded.name)
            except svc.GuiError as exc:
                scan_error = str(exc)

        if scan_error:
            _callout(_e(scan_error), "danger")
        elif uploaded is None:
            st.caption("尚未上传处理后的表格。")
        elif not runs:
            _callout(
                "本机没有可用于映射的脱敏记录。请先到“脱敏”页完成一次脱敏生成 vault。",
                "warn",
            )
        else:
            run_ids = [r.run_id for r in runs]
            run_by_id = {r.run_id: r for r in runs}

            def _hits(run_id: str) -> tuple[int, int]:
                item = matches.get(run_id) or {}
                return int(item.get("tokens", 0)), int(item.get("columns", 0))

            best_idx = max(
                range(len(run_ids)),
                key=lambda i: (
                    *_hits(run_ids[i]),
                    runs[i].created_at or "",
                    run_ids[i],
                ),
            )

            def _run_label(run_id: str) -> str:
                rec = run_by_id[run_id]
                created = (rec.created_at or "").replace("T", " ")[:16]
                tok_hits, col_hits = _hits(run_id)
                token_part = (
                    f"命中 {tok_hits}/{len(tokens)} Token" if tokens else "无 Token"
                )
                return (
                    f"{created} · {rec.masked_filename} · {token_part}"
                    f" · 匹配 {col_hits} 列"
                )

            selected_run = st.selectbox(
                "对应脱敏记录",
                run_ids,
                index=best_idx,
                format_func=_run_label,
                key=f"w_processed_run_{sig[:10] if sig else 'none'}",
            )
            tok_hits, col_hits = _hits(selected_run)
            if not tokens and col_hits == 0:
                _callout(
                    "未检测到脱敏 Token，所选记录也没有匹配到可还原的数值/日期列。"
                    "请确认上传的是在本次脱敏副本基础上处理的表格。",
                    "warn",
                )
            elif tokens and tok_hits == 0 and col_hits == 0:
                _callout(
                    "所选脱敏记录未命中任何 Token 或数值/日期列。"
                    "请确认该表是在哪一次脱敏副本基础上处理的。",
                    "warn",
                )
            elif tokens and tok_hits == len(tokens):
                suffix = f"；匹配 {col_hits} 个数值/日期列" if col_hits else ""
                st.caption(
                    f"检测到 {len(tokens)} 个不同 Token，全部命中所选脱敏记录{suffix}。"
                )
            else:
                parts: list[str] = []
                if not tokens:
                    parts.append(
                        f"未检测到脱敏 Token；匹配 {col_hits} 个数值/日期列，将按 vault 参数还原"
                    )
                elif tok_hits > 0:
                    parts.append(
                        f"检测到 {len(tokens)} 个不同 Token，所选记录命中 {tok_hits} 个；"
                        "未命中的 Token 在还原时会原样保留"
                    )
                else:
                    parts.append("所选脱敏记录未命中 Token")
                if tokens and col_hits:
                    parts.append(f"匹配 {col_hits} 个数值/日期列")
                _callout(
                    "；".join(parts), "info" if tok_hits > 0 or not tokens else "warn"
                )

            can_restore = bool(tokens) or col_hits > 0
            if st.button(
                "按 Token / 列参数还原",
                key="w_processed_restore",
                type="primary",
                disabled=not uploaded_data or not can_restore,
            ):
                try:
                    with st.spinner("正在还原处理后的表格…"):
                        result = svc.restore_processed_workbook(
                            uploaded_data, uploaded.name, selected_run, cfg=cfg
                        )
                except svc.GuiError as exc:
                    st.session_state.processed_error = str(exc)
                    st.session_state.processed_result = None
                else:
                    st.session_state.processed_result = result
                    st.session_state.processed_error = None
                st.rerun()

    if st.session_state.get("processed_error"):
        _callout(_e(st.session_state.processed_error), "danger")
        st.session_state.processed_error = None

    processed_result = st.session_state.get("processed_result")
    if processed_result is not None:
        _render_processed_restore_result(processed_result)

    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">本机可还原记录</div>'
            '<div class="dm-muted">只列出本工作台生成并保存在本机的脱敏记录（含加密 vault 与密钥）。'
            "记录按时间倒序展示，最早记录会自动清理；点击“还原”按原始脱敏副本结构还原（含数值/日期反推），"
            "处理后的表格请使用上方上传还原。</div>",
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        if not runs:
            st.markdown(
                '<div class="dm-muted" style="padding:8px 0">还没有可还原的记录。请先切换到“脱敏”完成一次脱敏副本生成。</div>',
                unsafe_allow_html=True,
            )
        else:
            head = st.columns([3.0, 1.25, 1.5, 1.5, 1.7], vertical_alignment="center")
            for col, label in zip(
                head,
                ["脱敏副本", "生成时间", "工作表 / 数据量", "还原范围", "操作"],
                strict=True,
            ):
                col.markdown(
                    f'<div class="dm-row-head">{_e(label)}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

            for idx, run in enumerate(runs):
                cols = st.columns(
                    [3.0, 1.25, 1.5, 1.5, 1.7], vertical_alignment="center"
                )
                created = (
                    run.created_at.replace("T", " ")[:16] if run.created_at else "—"
                )
                cols[0].markdown(
                    f'<div class="dm-row-name">{_e(run.masked_filename)}</div>'
                    f'<div class="dm-muted">来源：{_e(run.source_filename)}<br>'
                    f"记录号：{_e(run.run_id)}</div>",
                    unsafe_allow_html=True,
                )
                cols[1].markdown(
                    f'<div class="dm-muted dm-mono">{_e(created)}</div>',
                    unsafe_allow_html=True,
                )
                if run.sheets:
                    if len(run.sheets) > 3:
                        sheet_text = (
                            "、".join(run.sheets[:3]) + f" 等 {len(run.sheets)} 个"
                        )
                    else:
                        sheet_text = "、".join(run.sheets)
                    size_text = f"{run.rows} 行 · {run.columns} 列"
                elif run.columns:
                    sheet_text = "文档字段"
                    size_text = f"{run.columns} 个字段 · Token {run.restorable_count} 个"
                else:
                    sheet_text = "—"
                    size_text = f"{run.rows} 行 · {run.columns} 列"
                cols[2].markdown(
                    f'<div class="dm-muted">{_e(sheet_text)}<br>'
                    f"{_e(size_text)}</div>",
                    unsafe_allow_html=True,
                )
                chips = f'<span class="dm-chip dm-chip-ok">可还原 {run.restorable_count} 列</span>'
                cols[3].markdown(f"<div>{chips}</div>", unsafe_allow_html=True)

                if st.session_state.get("confirm_delete_run") == run.run_id:
                    bcols = cols[4].columns(2)
                    if bcols[0].button(
                        "确认删除",
                        key=f"w_run_delete_yes_{run.run_id}",
                        type="primary",
                        width="stretch",
                    ):
                        try:
                            svc.delete_run(run.run_id, cfg=cfg)
                        except svc.GuiError as exc:
                            st.session_state.restore_error = str(exc)
                        else:
                            result = st.session_state.get("restore_result")
                            if result is not None and result.run_id == run.run_id:
                                st.session_state.restore_result = None
                            processed = st.session_state.get("processed_result")
                            if processed is not None and processed.run_id == run.run_id:
                                st.session_state.processed_result = None
                            st.session_state.restore_notice = (
                                "已删除该脱敏记录（已下载到别处的文件不受影响）。"
                            )
                        st.session_state.confirm_delete_run = None
                        st.rerun()
                    if bcols[1].button(
                        "取消",
                        key=f"w_run_delete_no_{run.run_id}",
                        width="stretch",
                    ):
                        st.session_state.confirm_delete_run = None
                        st.rerun()
                else:
                    bcols = cols[4].columns(2)
                    if bcols[0].button(
                        "还原",
                        key=f"w_run_restore_{run.run_id}",
                        type="primary",
                        width="stretch",
                    ):
                        try:
                            with st.spinner("正在还原…"):
                                result = svc.restore_run(run.run_id, cfg=cfg)
                        except svc.GuiError as exc:
                            st.session_state.restore_result = None
                            st.session_state.restore_error = str(exc)
                        else:
                            st.session_state.restore_result = result
                            st.session_state.restore_error = None
                        st.session_state.confirm_delete_run = None
                        st.rerun()
                    if bcols[1].button(
                        "删除",
                        key=f"w_run_delete_{run.run_id}",
                        width="stretch",
                    ):
                        st.session_state.confirm_delete_run = run.run_id
                        st.rerun()
                if idx != len(runs) - 1:
                    st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)

    if st.session_state.get("restore_error"):
        _callout(_e(st.session_state.restore_error), "danger")
        st.session_state.restore_error = None

    result = st.session_state.get("restore_result")
    if result is not None:
        _render_restore_result(result)


# ---------------------------------------------------------------------------
# Audit module
# ---------------------------------------------------------------------------

AUDIT_ACTION_LABELS = {
    "gui_mask": "脱敏生成",
    "gui_restore": "还原脱敏副本",
    "gui_restore_processed": "还原处理后表",
    "gui_run_delete": "删除脱敏记录",
    "gui_policy_update": "更新策略配置",
    "mask": "CLI 脱敏报告",
    "dry_run": "CLI 策略预检",
}


def _audit_action(event: dict[str, Any]) -> str:
    return str(event.get("event") or event.get("action") or "unknown")


def _audit_action_label(action: str) -> str:
    return AUDIT_ACTION_LABELS.get(action, action)


def _audit_object(event: dict[str, Any]) -> str:
    for key in (
        "source_filename",
        "input_filename",
        "masked_filename",
        "source_file",
        "dataset_id",
        "run_id",
    ):
        value = event.get(key)
        if value:
            return str(value)
    return "—"


def _audit_detail(event: dict[str, Any]) -> str:
    action = _audit_action(event)
    if action == "gui_mask":
        if event.get("file_type") in {"word", "pdf"}:
            text = (
                f"{event.get('file_type')} · 字段 {int(event.get('fields') or 0)} 个 · "
                f"替换 {int(event.get('replacements') or 0)} 处 · Token "
                f"{int(event.get('token_count') or 0)} 个"
            )
            if event.get("ocr_used"):
                text += " · 已 OCR"
            return text
        sheets = event.get("sheets") or []
        return (
            f"{len(sheets)} 个工作表 · {int(event.get('rows') or 0)} 行 × "
            f"{int(event.get('columns') or 0)} 列 · 可还原 "
            f"{int(event.get('restorable_columns') or 0)} 列"
        )
    if action == "gui_restore":
        prefix = f"{event.get('file_type')} · " if event.get("file_type") in {"word", "pdf", "excel"} else ""
        return (
            f"{prefix}替换 Token {int(event.get('replaced_tokens') or 0)} 处 · "
            f"未匹配 {int(event.get('unresolved_tokens') or 0)} 处 · "
            f"还原列 {int(event.get('restored_columns') or 0)}"
        )
    if action == "gui_restore_processed":
        return (
            f"替换 Token {int(event.get('replaced_tokens') or 0)} 处 · "
            f"数值 {int(event.get('restored_numbers') or 0)} 个 · "
            f"日期 {int(event.get('restored_dates') or 0)} 个 · "
            f"未匹配 {int(event.get('unresolved_tokens') or 0)} 处"
        )
    if action == "gui_run_delete":
        return "已删除本机保存的脱敏副本与加密 vault"
    if action == "gui_policy_update":
        changed = str(event.get("change") or "保存")
        return (
            f"{changed} · 列规则 {int(event.get('columns') or 0)} 条 · "
            f"工作表规则 {int(event.get('sheets') or 0)} 条"
        )
    if action == "mask":
        sheets = event.get("sheets") or []
        return f"工作表 {len(sheets)} 个 · Token {int(event.get('token_count') or 0)} 个"
    if action == "dry_run":
        return "仅做策略预检，未写 vault"
    return "—"


def _audit_category(action: str) -> str:
    if action in {"gui_mask", "mask", "dry_run"}:
        return "脱敏"
    if action in {"gui_restore", "gui_restore_processed"}:
        return "还原"
    if action == "gui_run_delete":
        return "删除记录"
    if action == "gui_policy_update":
        return "策略配置"
    return "其他"


def _render_audit_page(cfg: dict[str, Any]) -> None:
    _page_head(
        "审计 · AUDIT",
        "操作审计日志",
        "记录脱敏、还原、删除与策略变更等本机操作元数据（时间、对象、数量、哈希与用户），不记录原始单元格值；日志追加写入本地 JSONL 文件。",
    )
    events = svc.load_audit_events(cfg)
    log_path = svc.audit_log_path(cfg)

    mask_count = sum(
        1 for e in events if _audit_category(_audit_action(e)) == "脱敏"
    )
    restore_count = sum(
        1 for e in events if _audit_category(_audit_action(e)) == "还原"
    )
    policy_count = sum(
        1 for e in events if _audit_category(_audit_action(e)) == "策略配置"
    )
    mcols = st.columns(4)
    mcols[0].metric("审计事件", len(events))
    mcols[1].metric("脱敏操作", mask_count)
    mcols[2].metric("还原操作", restore_count)
    mcols[3].metric("策略变更", policy_count)

    with st.container(border=True):
        fcols = st.columns([1.6, 3.2, 1.0], vertical_alignment="bottom")
        category = fcols[0].selectbox(
            "操作类型",
            ["全部", "脱敏", "还原", "删除记录", "策略配置", "其他"],
            key="w_audit_filter",
        )
        keyword = fcols[1].text_input(
            "搜索事件",
            key="w_audit_search",
            placeholder="文件名、记录号、操作类型…",
        )
        if fcols[2].button("刷新", key="w_audit_refresh", width="stretch"):
            st.rerun()

        rows: list[dict[str, str]] = []
        needle = keyword.strip().lower()
        for event in events:
            action = _audit_action(event)
            if category != "全部" and _audit_category(action) != category:
                continue
            row = {
                "时间": str(
                    event.get("timestamp") or event.get("created_at") or "—"
                ).replace("T", " ")[:19],
                "操作": _audit_action_label(action),
                "对象": _audit_object(event),
                "详情": _audit_detail(event),
                "用户": str(event.get("user") or "—"),
            }
            if needle and not any(needle in value.lower() for value in row.values()):
                continue
            rows.append(row)

        if not events:
            st.markdown(
                '<div class="dm-muted" style="padding:8px 0">暂无审计记录。完成一次脱敏、还原或策略保存后会自动记录。</div>',
                unsafe_allow_html=True,
            )
        elif not rows:
            st.markdown(
                '<div class="dm-muted" style="padding:8px 0">没有符合筛选条件的审计事件。</div>',
                unsafe_allow_html=True,
            )
        else:
            st.dataframe(
                pd.DataFrame(rows),
                width="stretch",
                hide_index=True,
                height=min(560, 46 + 35 * len(rows)),
            )

    actions = st.columns([1.4, 3.5], vertical_alignment="center")
    actions[0].download_button(
        "下载审计日志 JSONL",
        data=svc.read_audit_log(cfg),
        file_name="datamask_audit.jsonl",
        mime="application/x-ndjson",
        key="w_audit_download",
        disabled=not log_path.exists(),
        width="stretch",
    )
    actions[1].caption(f"审计日志文件：{log_path}")


# ---------------------------------------------------------------------------
# Policy module
# ---------------------------------------------------------------------------


def _new_policy_dict(
    policy: dict[str, Any] | None = None,
    *,
    dtype_defaults: dict[str, str] | None = None,
    columns: dict[str, str] | None = None,
    sheets: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    base = policy or svc.default_gui_policy()
    return {
        "version": 1,
        "dtype_defaults": dict(
            dtype_defaults
            if dtype_defaults is not None
            else (base.get("dtype_defaults") or svc.DEFAULT_DTYPE_POLICIES)
        ),
        "columns": dict(
            columns if columns is not None else (base.get("columns") or {})
        ),
        "sheets": {
            str(name): dict(cols)
            for name, cols in (
                sheets if sheets is not None else (base.get("sheets") or {})
            ).items()
            if isinstance(cols, dict)
        },
    }


def _persist_policy_page(
    cfg: dict[str, Any], policy: dict[str, Any], change: str
) -> None:
    try:
        path = svc.save_gui_policy(policy, cfg)
    except svc.GuiError as exc:
        st.session_state.policy_error = str(exc)
        st.rerun()
        return
    svc.record_gui_audit(
        cfg,
        "gui_policy_update",
        change=change,
        path=str(path),
        dtype_defaults=dict(policy.get("dtype_defaults") or {}),
        columns=len(policy.get("columns") or {}),
        sheets=len(policy.get("sheets") or {}),
    )
    st.session_state.policy_notice = f"策略配置已保存（{change}）。"
    st.session_state.policy_error = None
    st.rerun()


def _render_policy_page(cfg: dict[str, Any]) -> None:
    _page_head(
        "策略 · POLICY",
        "默认脱敏策略配置",
        "自主配置系统建议：按数据类型设置默认策略，也可按列名或工作表覆盖。保存后对新读取/上传的数据生效，仍可在逐列确认策略时临时调整。",
    )
    if st.session_state.get("policy_notice"):
        st.success(st.session_state.policy_notice)
        st.session_state.policy_notice = None
    if st.session_state.get("policy_error"):
        _callout(_e(st.session_state.policy_error), "danger")
        st.session_state.policy_error = None

    try:
        policy = svc.load_gui_policy(cfg)
    except svc.GuiError as exc:
        _callout(_e(exc), "danger")
        policy = svc.default_gui_policy()

    st.caption(f"策略配置文件：{svc.policy_store_path(cfg)}")

    # 1) dtype defaults ------------------------------------------------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">按数据类型默认策略</div>'
            '<div class="dm-muted">未命中列名/工作表规则时使用；策略文件仍会在生成前校验每一列的数据类型是否匹配。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        family_meta = [
            ("datetime", "日期类型", "默认日期平移，保留先后与间隔"),
            ("numeric", "数值类型", "默认保留原值，可改为仿射/缩放"),
            ("text", "文本类型", "默认一致性 Token，可改为文本内嵌替换"),
        ]
        fcols = st.columns(3)
        selected_defaults: dict[str, str] = {}
        for idx, (family, title, desc) in enumerate(family_meta):
            allowed = svc.DTYPE_ALLOWED_KINDS[family]
            choices = [svc.GUI_KIND_LABELS[k] for k in allowed]
            current_kind = str(
                policy.get("dtype_defaults", {}).get(
                    family, svc.DEFAULT_DTYPE_POLICIES[family]
                )
            )
            current_label = svc.GUI_KIND_LABELS.get(current_kind, choices[0])
            current_idx = (
                choices.index(current_label) if current_label in choices else 0
            )
            with fcols[idx]:
                st.markdown(
                    f'<div class="dm-row-name">{_e(title)}</div>'
                    f'<div class="dm-muted" style="margin-bottom:6px">{_e(desc)}</div>',
                    unsafe_allow_html=True,
                )
                choice = st.selectbox(
                    title,
                    choices,
                    index=current_idx,
                    key=f"w_policy_dtype_{family}",
                    label_visibility="collapsed",
                )
            selected_defaults[family] = KIND_TO_CHOICE.get(choice, allowed[0])
        if st.button(
            "保存数据类型默认策略",
            key="w_policy_save_dtypes",
            type="primary",
        ):
            _persist_policy_page(
                cfg,
                _new_policy_dict(policy, dtype_defaults=selected_defaults),
                "数据类型默认策略",
            )

    # 2) global column overrides --------------------------------------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">按列名覆盖（全局）</div>'
            '<div class="dm-muted">匹配任意工作表中的同名列；优先级高于数据类型默认策略。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        column_rules = sorted((policy.get("columns") or {}).items())
        updated_columns: dict[str, str] = {}
        if not column_rules:
            st.markdown(
                '<div class="dm-muted" style="padding:4px 0 10px">暂无全局列名规则，当前全部按数据类型默认策略生成建议。</div>',
                unsafe_allow_html=True,
            )
        else:
            head = st.columns([3.0, 2.2, 0.9], vertical_alignment="center")
            for col, label in zip(head, ["列名", "策略", "操作"], strict=True):
                col.markdown(
                    f'<div class="dm-row-head">{_e(label)}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)
            for idx, (name, kind) in enumerate(column_rules):
                cols = st.columns([3.0, 2.2, 0.9], vertical_alignment="center")
                cols[0].markdown(
                    f'<div class="dm-row-name">{_e(name)}</div>',
                    unsafe_allow_html=True,
                )
                choices = list(svc.GUI_KIND_CHOICES)
                cur_label = svc.kind_label(kind)
                cur_idx = (
                    choices.index(cur_label) if cur_label in choices else len(choices) - 1
                )
                selected = cols[1].selectbox(
                    f"{name} 策略",
                    choices,
                    index=cur_idx,
                    key=f"w_policy_col_{idx}",
                    label_visibility="collapsed",
                )
                updated_columns[name] = KIND_TO_CHOICE.get(selected, kind)
                if cols[2].button(
                    "删除", key=f"w_policy_col_del_{idx}", width="stretch"
                ):
                    cols_copy = dict(policy.get("columns") or {})
                    cols_copy.pop(name, None)
                    _persist_policy_page(
                        cfg,
                        _new_policy_dict(policy, columns=cols_copy),
                        f"删除列规则：{name}",
                    )
                if idx != len(column_rules) - 1:
                    st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)
            if st.button("保存列名策略修改", key="w_policy_save_columns"):
                _persist_policy_page(
                    cfg,
                    _new_policy_dict(policy, columns=updated_columns),
                    "更新列名策略",
                )

        add_cols = st.columns([3.0, 2.2, 1.4], vertical_alignment="bottom")
        new_col_name = add_cols[0].text_input(
            "新增列名",
            key="w_policy_new_col_name",
            placeholder="例如：手机号",
        )
        new_col_choice = add_cols[1].selectbox(
            "新增列策略",
            svc.GUI_KIND_CHOICES,
            key="w_policy_new_col_kind",
        )
        if add_cols[2].button(
            "添加列规则", key="w_policy_add_col", width="stretch"
        ):
            name = new_col_name.strip()
            if not name:
                st.session_state.policy_error = "请填写要新增的列名。"
                st.rerun()
            cols_copy = dict(policy.get("columns") or {})
            cols_copy[name] = KIND_TO_CHOICE.get(new_col_choice, "keep")
            _persist_policy_page(
                cfg,
                _new_policy_dict(policy, columns=cols_copy),
                f"新增列规则：{name}",
            )

    # 3) per-sheet overrides ------------------------------------------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">按工作表覆盖</div>'
            '<div class="dm-muted">匹配指定工作表 + 列名；优先级最高，适合“明细B.地址”等特殊列。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        sheet_rules: list[tuple[str, str, str]] = []
        for sheet, cols in sorted((policy.get("sheets") or {}).items()):
            if not isinstance(cols, dict):
                continue
            for col, kind in sorted(cols.items()):
                sheet_rules.append((str(sheet), str(col), str(kind)))
        updated_sheets: dict[str, dict[str, str]] = {
            sheet: dict(cols)
            for sheet, cols in (policy.get("sheets") or {}).items()
            if isinstance(cols, dict)
        }
        if not sheet_rules:
            st.markdown(
                '<div class="dm-muted" style="padding:4px 0 10px">暂无工作表级规则。</div>',
                unsafe_allow_html=True,
            )
        else:
            head = st.columns([2.4, 2.4, 2.0, 0.9], vertical_alignment="center")
            for col, label in zip(
                head, ["工作表", "列名", "策略", "操作"], strict=True
            ):
                col.markdown(
                    f'<div class="dm-row-head">{_e(label)}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)
            for idx, (sheet, col, kind) in enumerate(sheet_rules):
                cols = st.columns([2.4, 2.4, 2.0, 0.9], vertical_alignment="center")
                cols[0].markdown(
                    f'<div class="dm-row-name">{_e(sheet)}</div>',
                    unsafe_allow_html=True,
                )
                cols[1].markdown(
                    f'<div class="dm-muted">{_e(col)}</div>',
                    unsafe_allow_html=True,
                )
                choices = list(svc.GUI_KIND_CHOICES)
                cur_label = svc.kind_label(kind)
                cur_idx = (
                    choices.index(cur_label) if cur_label in choices else len(choices) - 1
                )
                selected = cols[2].selectbox(
                    f"{sheet}.{col} 策略",
                    choices,
                    index=cur_idx,
                    key=f"w_policy_sheet_{idx}",
                    label_visibility="collapsed",
                )
                updated_sheets.setdefault(sheet, {})[col] = KIND_TO_CHOICE.get(
                    selected, kind
                )
                if cols[3].button(
                    "删除", key=f"w_policy_sheet_del_{idx}", width="stretch"
                ):
                    copy = {
                        s: dict(cs)
                        for s, cs in (policy.get("sheets") or {}).items()
                        if isinstance(cs, dict)
                    }
                    if sheet in copy:
                        copy[sheet].pop(col, None)
                        if not copy[sheet]:
                            copy.pop(sheet, None)
                    _persist_policy_page(
                        cfg,
                        _new_policy_dict(policy, sheets=copy),
                        f"删除工作表规则：{sheet}.{col}",
                    )
                if idx != len(sheet_rules) - 1:
                    st.markdown('<div class="dm-rule"></div>', unsafe_allow_html=True)
            if st.button("保存工作表策略修改", key="w_policy_save_sheets"):
                _persist_policy_page(
                    cfg,
                    _new_policy_dict(policy, sheets=updated_sheets),
                    "更新工作表策略",
                )

        add_sheet_cols = st.columns(
            [2.4, 2.4, 2.0, 1.4], vertical_alignment="bottom"
        )
        new_sheet = add_sheet_cols[0].text_input(
            "新增工作表", key="w_policy_new_sheet_name", placeholder="例如：明细B"
        )
        new_sheet_col = add_sheet_cols[1].text_input(
            "新增列", key="w_policy_new_sheet_col", placeholder="例如：地址"
        )
        new_sheet_choice = add_sheet_cols[2].selectbox(
            "新增策略", svc.GUI_KIND_CHOICES, key="w_policy_new_sheet_kind"
        )
        if add_sheet_cols[3].button(
            "添加工作表规则", key="w_policy_add_sheet", width="stretch"
        ):
            sheet_name = new_sheet.strip()
            col_name = new_sheet_col.strip()
            if not sheet_name or not col_name:
                st.session_state.policy_error = "请填写工作表名和列名。"
                st.rerun()
            copy = {
                str(s): dict(cs)
                for s, cs in (policy.get("sheets") or {}).items()
                if isinstance(cs, dict)
            }
            copy.setdefault(sheet_name, {})[col_name] = KIND_TO_CHOICE.get(
                new_sheet_choice, "keep"
            )
            _persist_policy_page(
                cfg,
                _new_policy_dict(policy, sheets=copy),
                f"新增工作表规则：{sheet_name}.{col_name}",
            )

    # 4) import / export / reset -------------------------------------------
    with st.container(border=True):
        st.markdown(
            '<div class="dm-section-title">导入 / 导出 / 重置</div>'
            '<div class="dm-muted">导出当前默认策略配置留存；导入合法 YAML 后会立即保存并生效。</div>',
            unsafe_allow_html=True,
        )
        st.markdown('<div class="dm-rule-strong"></div>', unsafe_allow_html=True)
        ecols = st.columns([1.5, 2.2, 1.2, 1.0], vertical_alignment="bottom")
        ecols[0].download_button(
            "下载策略配置 YAML",
            data=svc.export_gui_policy_yaml(policy),
            file_name="datamask_gui_policy.yaml",
            mime=YAML_MIME,
            key="w_policy_download",
            width="stretch",
        )
        uploaded = ecols[1].file_uploader(
            "导入策略配置 YAML",
            type=["yaml", "yml"],
            key="w_policy_import_file",
            label_visibility="collapsed",
        )
        if ecols[2].button(
            "导入并保存",
            key="w_policy_import_apply",
            disabled=uploaded is None,
            width="stretch",
        ):
            try:
                new_policy = svc.import_gui_policy_yaml(uploaded.getvalue(), cfg)
            except svc.GuiError as exc:
                st.session_state.policy_error = str(exc)
                st.rerun()
            else:
                svc.record_gui_audit(
                    cfg,
                    "gui_policy_update",
                    change="导入策略配置 YAML",
                    path=str(svc.policy_store_path(cfg)),
                    dtype_defaults=dict(new_policy.get("dtype_defaults") or {}),
                    columns=len(new_policy.get("columns") or {}),
                    sheets=len(new_policy.get("sheets") or {}),
                )
                st.session_state.policy_notice = "已导入并保存策略配置。"
                st.session_state.policy_error = None
                st.rerun()
        if ecols[3].button(
            "恢复系统默认",
            key="w_policy_reset",
            width="stretch",
        ):
            _persist_policy_page(
                cfg, svc.default_gui_policy(), "恢复系统默认策略"
            )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    _init_state()
    # 首次打开的浏览器默认使用浅色主题（已有显式主题偏好时不干预）。
    st.html(DEFAULT_THEME_SCRIPT, unsafe_allow_javascript=True)

    theme_css = _theme_css()
    try:
        cfg = svc.load_app_config(os.environ.get("DATAMASK_GUI_CONFIG"))
    except svc.GuiError as exc:
        st.markdown(theme_css, unsafe_allow_html=True)
        st.error(str(exc))
        st.stop()

    st.markdown(theme_css, unsafe_allow_html=True)
    _render_github_link()

    source = st.session_state.source
    step = int(st.session_state.step)
    if source is None:
        step = 1
        st.session_state.step = 1

    mode = _render_sidebar()
    if mode == "还原":
        _render_restore_page(cfg)
        return
    if mode == "审计":
        _render_audit_page(cfg)
        return
    if mode == "策略":
        _render_policy_page(cfg)
        return

    if st.session_state.get("doc_source"):
        _render_document_page(cfg)
        return

    _render_change_confirm()

    if source is None:
        _render_landing(cfg)
        return

    if step == 1:
        _render_step1(cfg)
    elif step == 2:
        _render_step2(cfg)
    elif step == 3:
        _render_step3(cfg)
    else:
        st.session_state.step = 1
        st.rerun()


main()
