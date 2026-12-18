"""Masking consistency checks for sales / cost / expense workbooks.

The checks compare:
1. original data analysis;
2. datamask closed loop (LLM plans on masked preview, local execution on real
   numeric/date values);
3. direct analysis of masked data:
   - PII-only tokens (numbers/dates kept);
   - full masking (tokens + affine/scale + date_shift + text_redact).

Can be imported by pytest or run directly:
    python tests/masking_consistency.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

PROJECT = Path(__file__).resolve().parent.parent
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from datamask.agent import analyze, load_params, read_excel_smart  # noqa: E402
from datamask.llm_client import BaseLLM  # noqa: E402
from datamask.masker import Masker  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data"
DATASETS = {
    "销售订单": {"file": "销售订单.xlsx", "sheet": "销售订单"},
    "成本分析表": {"file": "成本分析表.xlsx", "sheet": "成本分析"},
    "费用报销表": {"file": "费用报销表.xlsx", "sheet": "费用报销"},
}
COUNT_METRICS = {"记录数", "订单数", "报销单数"}


def _common_preamble() -> str:
    return """
rows = []
def add(section, group, count, metric, value):
    rows.append({
        "分析项": section,
        "分组": str(group),
        "记录数": int(count),
        "指标": metric,
        "数值": round(float(value), 4),
    })
"""


def sales_code() -> str:
    return (
        _common_preamble()
        + """
g = df.groupby("地区", dropna=False).agg(
    记录数=("订单号", "count"),
    销售数量=("销售数量", "sum"),
    销售额=("销售额", "sum"),
    成本=("成本", "sum"),
)
g["利润"] = g["销售额"] - g["成本"]
for idx, row in g.iterrows():
    for metric in ["销售数量", "销售额", "成本", "利润"]:
        add("按地区", idx, row["记录数"], metric, row[metric])

g = df.groupby("产品类别", dropna=False).agg(
    记录数=("订单号", "count"),
    销售数量=("销售数量", "sum"),
    销售额=("销售额", "sum"),
    成本=("成本", "sum"),
)
g["利润"] = g["销售额"] - g["成本"]
for idx, row in g.iterrows():
    for metric in ["销售数量", "销售额", "成本", "利润"]:
        add("按产品类别", idx, row["记录数"], metric, row[metric])

tmp = df.copy()
tmp["月份"] = pd.to_datetime(tmp["下单日期"]).dt.strftime("%Y-%m")
g = tmp.groupby("月份", dropna=False).agg(
    记录数=("订单号", "count"),
    销售额=("销售额", "sum"),
    成本=("成本", "sum"),
)
g["利润"] = g["销售额"] - g["成本"]
for idx, row in g.iterrows():
    for metric in ["销售额", "成本", "利润"]:
        add("月度趋势", idx, row["记录数"], metric, row[metric])

top = df.groupby("客户姓名", dropna=False).agg(
    记录数=("订单号", "count"),
    销售额=("销售额", "sum"),
).sort_values("销售额", ascending=False).head(int(params["top_n"]))
for idx, row in top.iterrows():
    add("Top客户", idx, row["记录数"], "销售额", row["销售额"])

add("整体", "全部", len(df), "总销售额", df["销售额"].sum())
add("整体", "全部", len(df), "总成本", df["成本"].sum())
add("整体", "全部", len(df), "总利润", df["销售额"].sum() - df["成本"].sum())
add("整体", "全部", len(df), "毛利率", (df["销售额"].sum() - df["成本"].sum()) / df["销售额"].sum())
result = pd.DataFrame(rows)
"""
    )


def cost_code() -> str:
    return (
        _common_preamble()
        + """
g = df.groupby("产品名称", dropna=False).agg(
    记录数=("产品编码", "count"),
    产量=("产量", "sum"),
    总成本=("总成本", "sum"),
)
g["单位成本"] = g["总成本"] / g["产量"].replace(0, float("nan"))
for idx, row in g.iterrows():
    for metric in ["产量", "总成本", "单位成本"]:
        add("按产品", idx, row["记录数"], metric, row[metric])

tmp = df.copy()
tmp["月份"] = pd.to_datetime(tmp["月份"]).dt.strftime("%Y-%m")
g = tmp.groupby("月份", dropna=False).agg(
    记录数=("产品编码", "count"),
    产量=("产量", "sum"),
    总成本=("总成本", "sum"),
)
for idx, row in g.iterrows():
    for metric in ["产量", "总成本"]:
        add("月度趋势", idx, row["记录数"], metric, row[metric])

add("成本结构", "全部", len(df), "材料成本", df["材料成本"].sum())
add("成本结构", "全部", len(df), "人工成本", df["人工成本"].sum())
add("成本结构", "全部", len(df), "制造费用", df["制造费用"].sum())
add("整体", "全部", len(df), "总成本", df["总成本"].sum())
add("整体", "全部", len(df), "总产量", df["产量"].sum())
result = pd.DataFrame(rows)
"""
    )


def expense_code() -> str:
    return (
        _common_preamble()
        + """
g = df.groupby("部门", dropna=False).agg(
    记录数=("报销单号", "count"),
    报销金额合计=("报销金额", "sum"),
    报销金额均值=("报销金额", "mean"),
)
for idx, row in g.iterrows():
    for metric in ["报销金额合计", "报销金额均值"]:
        add("按部门", idx, row["记录数"], metric, row[metric])

g = df.groupby("费用类型", dropna=False).agg(
    记录数=("报销单号", "count"),
    报销金额合计=("报销金额", "sum"),
)
for idx, row in g.iterrows():
    add("按费用类型", idx, row["记录数"], "报销金额合计", row["报销金额合计"])

tmp = df.copy()
tmp["月份"] = pd.to_datetime(tmp["提交日期"]).dt.strftime("%Y-%m")
g = tmp.groupby("月份", dropna=False).agg(
    记录数=("报销单号", "count"),
    报销金额合计=("报销金额", "sum"),
)
for idx, row in g.iterrows():
    add("月度趋势", idx, row["记录数"], "报销金额合计", row["报销金额合计"])

g = df.groupby("审批状态", dropna=False).agg(
    记录数=("报销单号", "count"),
    报销金额合计=("报销金额", "sum"),
)
for idx, row in g.iterrows():
    add("审批状态", idx, row["记录数"], "报销金额合计", row["报销金额合计"])

add("整体", "全部", len(df), "总报销金额", df["报销金额"].sum())
add("整体", "全部", len(df), "平均报销金额", df["报销金额"].mean())
result = pd.DataFrame(rows)
"""
    )


CODES = {
    "销售订单": sales_code(),
    "成本分析表": cost_code(),
    "费用报销表": expense_code(),
}

SALES_COLS = {
    "订单号": {"kind": "token", "type": "id"},
    "客户姓名": {"kind": "token", "type": "person"},
    "手机号": {"kind": "token", "type": "phone"},
    "地区": {"kind": "token", "type": "category"},
    "下单日期": {"kind": "date_shift"},
    "产品类别": {"kind": "token", "type": "category"},
    "销售数量": {"kind": "affine"},
    "单价": {"kind": "affine"},
    "销售额": {"kind": "affine"},
    "成本": {"kind": "affine"},
    "备注": {"kind": "text_redact", "type": "text"},
}
COST_COLS = {
    "月份": {"kind": "date_shift"},
    "产品编码": {"kind": "token", "type": "id"},
    "产品名称": {"kind": "token", "type": "category"},
    "供应商": {"kind": "token", "type": "company"},
    "产量": {"kind": "affine"},
    "材料成本": {"kind": "affine"},
    "人工成本": {"kind": "affine"},
    "制造费用": {"kind": "affine"},
    "总成本": {"kind": "affine"},
    "单位成本": {"kind": "affine"},
    "备注": {"kind": "text_redact", "type": "text"},
}
EXPENSE_COLS = {
    "报销单号": {"kind": "token", "type": "id"},
    "员工姓名": {"kind": "token", "type": "person"},
    "手机号": {"kind": "token", "type": "phone"},
    "部门": {"kind": "token", "type": "category"},
    "提交日期": {"kind": "date_shift"},
    "费用类型": {"kind": "token", "type": "category"},
    "报销金额": {"kind": "affine"},
    "发票号": {"kind": "token", "type": "id"},
    "审批状态": {"kind": "token", "type": "category"},
    "审批人": {"kind": "token", "type": "person"},
    "备注": {"kind": "text_redact", "type": "text"},
}
MASK_COLS = {
    "销售订单": SALES_COLS,
    "成本分析表": COST_COLS,
    "费用报销表": EXPENSE_COLS,
}
PII_ONLY_COLS = {
    "销售订单": {
        **{
            k: v
            for k, v in SALES_COLS.items()
            if k not in {"销售数量", "单价", "销售额", "成本", "下单日期"}
        },
        "下单日期": {"kind": "keep"},
        "销售数量": {"kind": "keep"},
        "单价": {"kind": "keep"},
        "销售额": {"kind": "keep"},
        "成本": {"kind": "keep"},
    },
    "成本分析表": {
        **{
            k: v
            for k, v in COST_COLS.items()
            if k
            not in {
                "产量",
                "材料成本",
                "人工成本",
                "制造费用",
                "总成本",
                "单位成本",
                "月份",
            }
        },
        "月份": {"kind": "keep"},
        "产量": {"kind": "keep"},
        "材料成本": {"kind": "keep"},
        "人工成本": {"kind": "keep"},
        "制造费用": {"kind": "keep"},
        "总成本": {"kind": "keep"},
        "单位成本": {"kind": "keep"},
    },
    "费用报销表": {
        **{k: v for k, v in EXPENSE_COLS.items() if k not in {"报销金额", "提交日期"}},
        "提交日期": {"kind": "keep"},
        "报销金额": {"kind": "keep"},
    },
}


def run_code(code: str, df: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    ns: dict[str, Any] = {"df": df.copy(), "pd": pd, "params": params}
    exec(compile(code, "<consistency-code>", "exec"), ns)
    return ns["result"]


class ScriptedLLM(BaseLLM):
    def __init__(self, code: str):
        self.code = code

    def plan(self, system: str, user: str) -> str:
        return "按预定义分析模板在本地执行。\n\n```python\n" + self.code + "```\n"

    def interpret(self, system: str, user: str) -> str:
        return "模拟分析完成。"


def canonical(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if "工作表" in out.columns:
        out = out.drop(columns=["工作表"])
    out["分组"] = out["分组"].astype(str)
    out["分析项"] = out["分析项"].astype(str)
    out["指标"] = out["指标"].astype(str)
    out["记录数"] = pd.to_numeric(out["记录数"], errors="coerce")
    out["数值"] = pd.to_numeric(out["数值"], errors="coerce")
    return out.sort_values(["分析项", "分组", "指标"]).reset_index(drop=True)


def compare_exact(a: pd.DataFrame, b: pd.DataFrame) -> dict[str, Any]:
    a = canonical(a)
    b = canonical(b)
    keys = ["分析项", "分组", "指标"]
    merged = a.merge(
        b, on=keys, suffixes=("_orig", "_new"), how="outer", indicator=True
    )
    only = int((merged["_merge"] != "both").sum())
    diff = (merged["数值_orig"] - merged["数值_new"]).abs()
    count_diff = (merged["记录数_orig"] - merged["记录数_new"]).abs()
    max_diff = max(
        float(diff.max()) if len(diff) else 0.0,
        float(count_diff.max()) if len(count_diff) else 0.0,
    )
    return {
        "rows_a": len(a),
        "rows_b": len(b),
        "key_mismatch": only,
        "max_abs_diff": max_diff,
        "exact": only == 0 and max_diff <= 1e-6,
    }


def analyze_masked(
    df: pd.DataFrame, code: str, params: dict[str, Any], cfg_cols: dict, salt: str
):
    masker = Masker(
        {"masking": {"columns": cfg_cols, "k_anonymity": 5}},
        salt=salt,
    )
    preview, _exec_df, _original = masker.build(df)
    result = run_code(code, preview, params)
    token_to_orig = {tok: info["original"] for tok, info in masker.tokens.items()}
    result = result.copy()
    result["分组"] = result["分组"].astype(str).map(lambda v: token_to_orig.get(v, v))
    return result, masker, preview


def compare_full_mask(orig: pd.DataFrame, masked: pd.DataFrame) -> dict[str, Any]:
    a = canonical(orig)
    b = canonical(masked)
    keys = ["分析项", "分组", "指标"]
    merged = a.merge(b, on=keys, suffixes=("_orig", "_new"), how="inner")
    month_keys = merged[merged["分析项"] == "月度趋势"]
    matched = merged[merged["分析项"] != "月度趋势"]
    count_diff = (matched["记录数_orig"] - matched["记录数_new"]).abs()
    count_exact = bool(len(count_diff) == 0 or count_diff.max() <= 1e-6)
    value_rows = matched[~matched["指标"].isin(COUNT_METRICS)]
    rel = (value_rows["数值_new"] - value_rows["数值_orig"]).abs() / value_rows[
        "数值_orig"
    ].abs().replace(0, np.nan)
    corrs: list[float] = []
    for (_section, _metric), g in matched.groupby(["分析项", "指标"]):
        if len(g) >= 2 and g["数值_orig"].nunique() > 1 and g["数值_new"].nunique() > 1:
            corr = g["数值_orig"].rank().corr(g["数值_new"].rank())
            if pd.notna(corr):
                corrs.append(float(corr))
    orig_months = set(a[a["分析项"] == "月度趋势"]["分组"].astype(str))
    new_months = set(b[b["分析项"] == "月度趋势"]["分组"].astype(str))
    return {
        "matched_rows": int(len(matched)),
        "record_count_exact": count_exact,
        "value_rows": int(len(value_rows)),
        "value_mean_rel_diff": float(rel.mean()) if len(rel) else 0.0,
        "value_max_rel_diff": float(rel.max()) if len(rel) else 0.0,
        "rank_corr_mean": float(np.mean(corrs)) if corrs else None,
        "month_rows": int(len(month_keys)),
        "month_labels_orig": len(orig_months),
        "month_labels_masked": len(new_months),
        "month_labels_overlap": len(orig_months & new_months),
    }


def run_all(output_dir: str | Path | None = None) -> dict[str, Any]:
    """Run all three consistency scenarios and return the summary."""
    out = (
        Path(output_dir)
        if output_dir
        else Path(tempfile.mkdtemp(prefix="datamask-consistency-"))
    )
    out.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    cfg["rules"]["module"] = str(PROJECT / "rules.py")
    cfg.setdefault("audit", {})["enabled"] = False
    params, _ = load_params(cfg)

    summary: dict[str, Any] = {}
    for name, meta in DATASETS.items():
        path = DATA_DIR / meta["file"]
        if not path.exists():
            raise FileNotFoundError(
                f"测试数据缺失：{path}（请先运行 tests/generate_test_data.py）"
            )
        df = read_excel_smart(path, meta["sheet"])
        code = CODES[name]
        orig = run_code(code, df, params)

        res = analyze(
            excel_path=path,
            question="按模板分析",
            cfg=cfg,
            llm=ScriptedLLM(code),
            sheets=meta["sheet"],
            out_path=out / f"{name}_datamask_report.xlsx",
            vault_path=out / f"{name}_datamask_vault.enc",
            key_path=out / "sim.key",
            restore_tokens=True,
        )
        closed = compare_exact(orig, res["result"])

        pii_result, _pii_masker, _ = analyze_masked(
            df, code, params, PII_ONLY_COLS[name], salt=f"{name}-pii"
        )
        pii_cmp = compare_exact(orig, pii_result)

        full_result, full_masker, _preview = analyze_masked(
            df, code, params, MASK_COLS[name], salt=f"{name}-full"
        )
        full_cmp = compare_full_mask(orig, full_result)

        summary[name] = {
            "rows": len(df),
            "original_analysis_rows": len(orig),
            "datamask_closed_loop": closed,
            "pii_only_masked": pii_cmp,
            "full_masked": full_cmp,
            "full_masked_policies": {
                col: p.kind for col, p in full_masker.policies.items()
            },
        }
        print(f"=== {name} ===")
        print("  datamask closed-loop:", closed)
        print("  PII-only masked:", pii_cmp)
        print("  full masked:", full_cmp)

    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\nSummary written to", out / "summary.json")
    return summary


if __name__ == "__main__":
    run_all()
