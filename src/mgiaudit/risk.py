"""Basic data profiling and re-identification risk hints.

This is intentionally a *basic* local risk report, not a formal privacy
guarantee.  It highlights high-cardinality identifiers, quasi-identifier
combinations, reversible-column ratio and residual PII in free text.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from mgiaudit.masker import PII_PATTERNS, Masker

REVERSIBLE_KINDS = {"token", "text_redact", "affine", "scale", "date_shift"}


def profile_sheet(df: pd.DataFrame, masker: Masker) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    n = len(df)
    # Reuse the per-column summary computed during classify() when available;
    # this avoids a second full nunique() scan of every column.
    cached_stats: dict[str, dict[str, Any]] = getattr(masker, "_col_stats", None) or {}
    for col in df.columns:
        s = df[col]
        policy = masker.policies.get(col)
        cached = cached_stats.get(str(col), {})
        non_null = int(cached.get("non_null", s.notna().sum()))
        unique = int(cached.get("nunique", s.nunique(dropna=True)))
        rows.append(
            {
                "列名": str(col),
                "原始类型": str(s.dtype),
                "非空数": non_null,
                "空值率": round(1 - non_null / max(n, 1), 4),
                "唯一值数": unique,
                "唯一值率": round(unique / max(non_null, 1), 4),
                "脱敏方式": policy.kind if policy else "",
                "语义": policy.ptype if policy else "",
                "风险级别": policy.risk_level if policy else "",
                "置信度": round(float(policy.confidence), 2) if policy else "",
                "依据": ", ".join(policy.evidence) if policy else "",
            }
        )
    return pd.DataFrame(rows)


def assess_sheet(
    df: pd.DataFrame,
    masker: Masker,
    preview: pd.DataFrame,
    k: int = 5,
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    n = len(df)
    policies = masker.policies
    active = [c for c in df.columns if policies.get(c)]

    def add(item: str, result: str, level: str, advice: str) -> None:
        rows.append({"检查项": item, "结果": result, "风险级别": level, "建议": advice})

    # Reversible columns
    rev = [c for c in active if policies[c].kind in REVERSIBLE_KINDS]
    ratio = len(rev) / max(len(active), 1)
    level = "高" if ratio > 0.6 else ("中" if ratio > 0.3 else "低")
    add(
        "可逆列比例",
        f"{len(rev)}/{len(active)}（{ratio:.0%}）："
        + (", ".join(str(c) for c in rev[:8]) + ("…" if len(rev) > 8 else "")),
        level,
        "请确认 vault 权限最小化；注意本报告与 vault 含可还原原值",
    )

    # Direct identifiers
    l4 = [c for c in active if policies[c].risk_level == "L4"]
    add(
        "L4 直接标识列",
        ", ".join(str(c) for c in l4[:12]) or "无",
        "高" if l4 else "低",
        "确认 vault 权限最小化；报告外发时使用“不还原 Token”模式",
    )

    # High-cardinality identifiers
    high: list[str] = []
    cached_stats: dict[str, dict[str, Any]] = getattr(masker, "_col_stats", None) or {}
    for c in l4:
        if policies[c].kind != "token":
            continue
        cached = cached_stats.get(str(c), {})
        unique = cached.get("nunique")
        if unique is None:
            unique = int(df[c].nunique(dropna=True))
        if int(unique) / max(n, 1) > 0.5:
            high.append(f"{c}({unique} 唯一值)")
    add(
        "高基数标识列",
        ", ".join(high[:12]) or "无",
        "高" if high else "低",
        "避免在报告中还原；不同接收方使用独立 Token 命名空间",
    )

    # Quasi-identifier combinations (exclude direct identifiers)
    qi: list[str] = []
    for c in active:
        p = policies[c]
        if p.kind == "keep":
            continue
        if p.ptype in {"category", "address", "company"} or p.kind in {
            "date_shift",
        }:
            if p.risk_level in {"L1", "L3"}:
                qi.append(c)
    if len(qi) >= 2:
        sample = (
            preview[qi].head(200000)
            if all(c in preview for c in qi)
            else df[qi].head(200000)
        )
        groups = sample.groupby(qi, dropna=False).size()
        total = int(len(groups))
        small = int((groups < k).sum())
        min_size = int(groups.min()) if total else 0
        level = "高" if small > 0 else "中"
        add(
            "准标识符组合",
            f"列: {', '.join(str(c) for c in qi[:8])}; 组合数 {total}; "
            f"小样本组(<{k}) {small}; 最小组合 {min_size}",
            level,
            "对组合字段做 Token 化/缩放或抑制，或提高 k",
        )
    else:
        add("准标识符组合", "准标识符列不足 2 个", "低", "—")

    # Residual PII in free text (scan the masked preview)
    text_cols = [c for c in active if policies[c].kind == "text_redact"]
    residual = 0
    for c in text_cols:
        vals = preview[c].dropna().astype(str).head(5000)
        if vals.empty:
            continue
        for _ptype, pattern in PII_PATTERNS:
            residual += int(vals.str.contains(pattern, regex=True).sum())
    add(
        "自由文本残留 PII",
        f"文本列 {len(text_cols)}; 残留命中 {residual}",
        "高" if residual else "低",
        "抽样复核；可启用可选的 Presidio NER（masking.ner.enabled）",
    )

    # Date granularity
    date_cols = [c for c in active if policies[c].kind == "date_shift"]
    if date_cols:
        spans: list[str] = []
        long_span = False
        for c in date_cols[:6]:
            vals = preview[c].dropna()
            if len(vals):
                span = vals.max() - vals.min()
                days = getattr(span, "days", None)
                if days is not None:
                    spans.append(f"{c}:{days}天")
                    if days >= 365:
                        long_span = True
        add(
            "日期粒度",
            "; ".join(spans) or "—",
            "中" if long_span else "低",
            "高敏场景可将日期泛化到月/季度或年龄段",
        )

    return pd.DataFrame(rows)


def overall_risk(risk_df: pd.DataFrame) -> str:
    if risk_df is None or risk_df.empty:
        return "低"
    levels = set(risk_df["风险级别"].astype(str))
    if "高" in levels:
        return "高"
    if "中" in levels:
        return "中"
    return "低"
