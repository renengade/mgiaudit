"""Small shared helpers (no project imports, to keep the dependency graph acyclic)."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd


def checkpoint() -> None:
    """Let the desktop job runner pause/cancel long local work when present."""
    try:
        from mgiaudit.desktop import jobs as desktop_jobs
    except Exception:  # noqa: BLE001 - CLI/tests do not need the desktop jobs layer
        return
    desktop_jobs.checkpoint()


def is_text_series(s: pd.Series) -> bool:
    if pd.api.types.is_numeric_dtype(s):
        return False
    if pd.api.types.is_datetime64_any_dtype(s):
        return False
    return not pd.api.types.is_bool_dtype(s)


def short(value: Any, n: int = 48) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).replace("\n", " ").replace("|", "\\|")
    return text if len(text) <= n else text[: n - 1] + "…"


def df_to_markdown(df: pd.DataFrame, max_rows: int = 40, max_cols: int = 20) -> str:
    """Render a (already masked) DataFrame as a compact markdown table."""
    d = df.head(max_rows).iloc[:, :max_cols]
    cols = [short(str(c), 80) for c in d.columns]
    if not cols:
        return "_（空表）_"
    lines = [
        "| " + " | ".join(cols) + " |",
        "| " + " | ".join(["---"] * len(cols)) + " |",
    ]
    for _, row in d.iterrows():
        cells: list[str] = []
        for c in d.columns:
            v = row[c]
            if isinstance(v, (pd.Timestamp, datetime, date)) and not pd.isna(v):
                cells.append(v.strftime("%Y-%m-%d"))
            elif isinstance(v, float) and not math.isnan(v):
                cells.append(f"{v:.6g}")
            else:
                cells.append(short(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
