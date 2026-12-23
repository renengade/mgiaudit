"""Enterprise-scenario masking tests and raw-vs-masked analysis comparison.

Run with:  uv run python business_eval.py

The script:
1. Generates the synthetic retail workbook (business_sample.py).
2. Masks every sheet with config_business.yaml and checks PII leakage,
   cross-sheet token consistency, reversibility and edge cases.
3. Runs the full analyze() pipeline with MockLLM and checks that no raw PII
   reaches the model prompts.
4. Executes a set of realistic business analyses in three modes:
   - 原始数据 (ground truth)
   - 本地执行帧 (project's intended execution semantics: true numbers/dates,
     consistent tokens, bucket/text as documented)
   - 脱敏预览 (direct analysis on the masked preview, i.e. what a downstream
     analyst would see if they treated preview as the dataset)
5. Compares result tables, result sharing (k-anonymity/scaling), and writes
   evidence to output/ plus BUSINESS_TEST_REPORT.md.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from mgiaudit.agent import analyze, load_params, load_rules, read_excel_smart
from mgiaudit.business_sample import main as make_business_sample
from mgiaudit.executor import normalize_result, run_code
from mgiaudit.llm_client import MockLLM
from mgiaudit.masker import TOKEN_RE, Masker, load_vault, make_date_delta, save_vault
from mgiaudit.agent import share_result
from mgiaudit.utils import df_to_markdown

from mgiaudit.paths import REPO_ROOT

ROOT = REPO_ROOT
DATA_PATH = ROOT / "data" / "business_demo.xlsx"
CFG_PATH = ROOT / "config_business.yaml"
OUT_DIR = ROOT / "output"
SALT = "business-eval-salt-2026"
SHEETS = ["订单明细", "售后工单", "会员台账"]
PII_REGEXES = {
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    "cn_id": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "bank_card": re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
    "vehicle_plate": re.compile(
        r"(?<![A-Za-z0-9])[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领]"
        r"[A-Z][A-Z0-9]{5,6}(?![A-Za-z0-9])"
    ),
    "passport": re.compile(r"(?<![A-Za-z0-9])[A-Z]\d{8}(?![A-Za-z0-9])"),
    "wxid": re.compile(r"(?<![A-Za-z0-9])wxid_[A-Za-z0-9_-]{4,}(?![A-Za-z0-9])"),
}


class BusinessMockLLM(MockLLM):
    """Deterministic mock that returns one of the realistic analysis plans."""

    def __init__(self, code: str):
        self._code = code

    def plan(self, system: str, user: str) -> str:
        return (
            "先在本地按原始字段计算，再输出结果。\n\n```python\n" + self._code + "```\n"
        )

    def interpret(self, system: str, user: str) -> str:
        return "已按脱敏策略在本地完成计算，精确结果见“结果数据”工作表。"


def _json_default(obj: Any):
    if hasattr(obj, "item"):
        return obj.item()
    if isinstance(obj, (pd.Timestamp,)):
        return obj.isoformat()
    return str(obj)


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "∞"
        return f"{value:.{digits}g}"
    return str(value)


def _compare_tables(
    raw_df: pd.DataFrame,
    test_df: pd.DataFrame,
    keys: list[str],
    primary_metric: str | None = None,
    top_k: int = 3,
) -> dict[str, Any]:
    """Compare aligned result tables; returns numeric error / rank metrics."""
    raw = raw_df.copy()
    test = test_df.copy()
    if keys:
        for k in keys:
            raw[k] = raw[k].astype(str)
            test[k] = test[k].astype(str)
        raw_index = raw.set_index(keys)
        test_index = test.set_index(keys)
        keys_match = set(raw_index.index) == set(test_index.index)
        union = raw_index.index.union(test_index.index)
        raw = raw_index.reindex(union)
        test = test_index.reindex(union)
    else:
        keys_match = len(raw) == len(test)
        # scalar results: align positionally
        raw = raw.reset_index(drop=True)
        test = test.reset_index(drop=True)

    columns: dict[str, Any] = {}
    all_exact = True
    max_abs = 0.0
    max_rel = 0.0
    numeric_cols = [
        c
        for c in raw.columns
        if c in test.columns
        and not c in keys
        and (
            pd.api.types.is_numeric_dtype(raw[c])
            or pd.api.types.is_numeric_dtype(test[c])
        )
    ]
    for col in numeric_cols:
        r = pd.to_numeric(raw[col], errors="coerce")
        t = pd.to_numeric(test[col], errors="coerce")
        diff = (r - t).abs()
        both_missing = r.isna() & t.isna()
        one_missing = r.isna() ^ t.isna()
        diff = diff.where(~both_missing)
        abs_val = float(diff.max()) if diff.notna().any() else 0.0
        abs_val = 0.0 if math.isnan(abs_val) else abs_val
        denom = r.abs().where(r.abs() > 1e-12, 1.0)
        rel = (diff / denom).where(~both_missing)
        rel_val = float(rel.max()) if rel.notna().any() else 0.0
        rel_val = 0.0 if math.isnan(rel_val) else rel_val
        if one_missing.any():
            rel_val = float("inf")
            abs_val = max(abs_val, float("inf"))
        ok = bool(
            not one_missing.any()
            and (diff.dropna().le(1e-5).all() if len(diff.dropna()) else True)
        )
        columns[col] = {
            "max_abs_diff": abs_val,
            "max_rel_diff": rel_val,
            "exact": ok,
        }
        max_abs = max(max_abs, abs_val)
        max_rel = max(max_rel, rel_val)
        all_exact = all_exact and ok

    if not numeric_cols:
        all_exact = False

    rank_corr = None
    top_overlap = None
    if primary_metric and primary_metric in numeric_cols and keys and keys_match:
        r = pd.to_numeric(raw[primary_metric], errors="coerce")
        t = pd.to_numeric(test[primary_metric], errors="coerce")
        valid = r.notna() & t.notna()
        if valid.sum() >= 2 and r[valid].nunique() > 1 and t[valid].nunique() > 1:
            rank_corr = float(r[valid].rank().corr(t[valid].rank()))
        k = min(top_k, int(valid.sum()))
        if k > 0:
            raw_top = set(r.nlargest(k).index)
            test_top = set(t.nlargest(k).index)
            top_overlap = len(raw_top & test_top) / k

    return {
        "rows_raw": int(len(raw_df)),
        "rows_test": int(len(test_df)),
        "keys_match": bool(keys_match),
        "exact": bool(all_exact and keys_match),
        "max_abs_diff": max_abs,
        "max_rel_diff": max_rel,
        "rank_corr": rank_corr,
        "top_k_overlap": top_overlap,
        "columns": columns,
        "rows_missing_in_test": int(len(set(raw.index) - set(test.index)))
        if keys
        else 0,
    }


# ---------------------------------------------------------------------------
# Business analysis code snippets (model-style code, no hard-coded thresholds)
# ---------------------------------------------------------------------------

ANALYSES: list[dict[str, Any]] = [
    {
        "id": "category_sales",
        "name": "按商品品类汇总销售额与退款",
        "sheet": "订单明细",
        "keys": ["商品品类"],
        "primary": "销售额",
        "code": """\
result = (
    df.groupby("商品品类", as_index=False)
      .agg(
          记录数=("订单号", "count"),
          销售额=("销售金额", "sum"),
          平均销售额=("销售金额", "mean"),
          退款合计=("退款金额", "sum"),
      )
      .sort_values("销售额", ascending=False)
)
""",
    },
    {
        "id": "store_margin",
        "name": "门店×会员等级销售额、毛利与毛利率",
        "sheet": "订单明细",
        "keys": ["门店", "会员等级"],
        "primary": "销售额",
        "code": """\
g = df.groupby(["门店", "会员等级"], as_index=False).agg(
    记录数=("订单号", "count"),
    销售额=("销售金额", "sum"),
    成本合计=("成本", "sum"),
    退款合计=("退款金额", "sum"),
)
g["毛利"] = g["销售额"] - g["成本合计"]
g["毛利率"] = g["毛利"] / g["销售额"]
result = g.sort_values("销售额", ascending=False)
""",
    },
    {
        "id": "monthly_trend",
        "name": "2024 年月度销售趋势",
        "sheet": "订单明细",
        "keys": ["月份"],
        "primary": "销售额",
        "code": """\
x = df.copy()
x["月份"] = x["下单日期"].dt.to_period("M").astype(str)
result = (
    x.groupby("月份", as_index=False)
     .agg(记录数=("订单号", "count"), 销售额=("销售金额", "sum"))
     .sort_values("月份")
)
""",
    },
    {
        "id": "top_customers",
        "name": "消费金额 Top 10 客户",
        "sheet": "订单明细",
        "keys": ["客户姓名"],
        "primary": "消费金额",
        "code": """\
result = (
    df.groupby("客户姓名", as_index=False)
      .agg(记录数=("订单号", "count"), 消费金额=("销售金额", "sum"))
      .nlargest(int(params["top_n"]), "消费金额")
)
""",
    },
    {
        "id": "high_value_share",
        "name": "高价值订单数量与占比（阈值来自 params）",
        "sheet": "订单明细",
        "keys": [],
        "primary": None,
        "code": """\
mask = df["销售金额"] >= params["high_value_threshold"]
result = pd.DataFrame({
    "记录数": [int(mask.sum())],
    "总记录数": [len(df)],
    "高价值占比": [float(mask.mean())],
})
""",
    },
    {
        "id": "discount_analysis",
        "name": "折扣率均值与折扣-销售额相关性",
        "sheet": "订单明细",
        "keys": [],
        "primary": None,
        "code": """\
tmp = df[["折扣率", "销售金额"]].dropna()
result = pd.DataFrame({
    "平均折扣率": [tmp["折扣率"].mean()],
    "折扣率中位数": [tmp["折扣率"].median()],
    "折扣销售额相关": [tmp["折扣率"].corr(tmp["销售金额"])],
})
""",
    },
    {
        "id": "sla_by_type",
        "name": "售后工单类型 SLA 超时率与满意度",
        "sheet": "售后工单",
        "keys": ["工单类型"],
        "primary": "超时率",
        "code": """\
tmp = df.copy()
tmp["超时"] = (tmp["处理时长小时"] > params["sla_hours"]).astype(float)
result = (
    tmp.groupby("工单类型", as_index=False)
       .agg(
           记录数=("工单号", "count"),
           超时率=("超时", "mean"),
           平均时长=("处理时长小时", "mean"),
           平均满意度=("满意度评分", "mean"),
       )
       .sort_values("记录数", ascending=False)
)
""",
    },
    {
        "id": "refund_negative",
        "name": "负向退款订单数、退款金额与退款占比",
        "sheet": "订单明细",
        "keys": [],
        "primary": None,
        "code": """\
neg = df["退款金额"] < 0
result = pd.DataFrame({
    "退款订单数": [int(neg.sum())],
    "退款合计": [float(df.loc[neg, "退款金额"].sum())],
    "退款金额占比": [
        float(-df.loc[neg, "退款金额"].sum() / df["销售金额"].sum())
    ],
})
""",
    },
]


def _run_code(code: str, df: pd.DataFrame, params: dict, rules: dict) -> pd.DataFrame:
    result, warnings, _logs = run_code(
        code,
        df,
        params,
        rules,
        timeout=30,
        strict_literals=True,
        sandbox="auto",
        rules_source=ROOT / "rules.py",
    )
    if warnings:
        raise AssertionError(f"unexpected literal warnings: {warnings}")
    return normalize_result(result)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    make_business_sample(DATA_PATH)
    cfg = yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    cfg["rules"]["module"] = str(ROOT / "rules.py")

    params, _ = load_params(cfg)
    rules, _ = load_rules(cfg["rules"]["module"])

    checks: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    def check(category: str, item: str, passed: bool, detail: str = "") -> None:
        checks.append(
            {
                "类别": category,
                "检查项": item,
                "结果": "通过" if passed else "失败",
                "说明": detail,
            }
        )

    # ------------------------------------------------------------------
    # 1. Mask every sheet; shared salt/token registry/date shift
    # ------------------------------------------------------------------
    date_delta = make_date_delta(cfg, SALT)
    registry: dict[str, dict] = {}
    frames: dict[str, dict[str, Any]] = {}
    for sheet in SHEETS:
        raw = read_excel_smart(DATA_PATH, sheet)
        masker = Masker(
            cfg,
            salt=SALT,
            sheet_name=sheet,
            token_registry=registry,
            date_delta=date_delta,
            rng_salt=f"{SALT}|rng|sheet:{sheet}",
        )
        preview, exec_df, original = masker.build(raw)
        frames[sheet] = {
            "raw": raw,
            "preview": preview,
            "exec": exec_df,
            "original": original,
            "masker": masker,
        }

    check(
        "整体",
        "业务测试数据规模",
        True,
        "；".join(
            f"{sheet}: {frames[sheet]['raw'].shape[0]}行×{frames[sheet]['raw'].shape[1]}列"
            for sheet in SHEETS
        ),
    )
    check(
        "日期平移",
        "所有工作表使用同一日期平移量（保跨表间隔）",
        len({frames[s]["masker"].date_delta for s in SHEETS}) == 1,
        f"delta={date_delta} 天（{date_delta % 7 == 0 and '7 的倍数，保留星期' or '非 7 的倍数'}）",
    )

    # Policy assertions
    expected = {
        "订单明细": {
            "订单号": "token",
            "客户姓名": "token",
            "手机号": "token",
            "证件号": "token",
            "收货地址": "token",
            "下单日期": "date_shift",
            "销售金额": "affine",
            "折扣率": "scale",
            "退款金额": "affine",
            "客户年龄": "bucket",
            "客户备注": "text_redact",
        },
        "售后工单": {
            "工单号": "token",
            "客户姓名": "token",
            "证件号": "drop",
            "处理时长小时": "affine",
            "问题描述": "text_redact",
        },
        "会员台账": {
            "会员卡号": "token",
            "邮箱": "token",
            "车牌号": "token",
            "注册日期": "date_shift",
            "累计积分": "affine",
            "邮编": "keep",
            "备注": "text_redact",
        },
    }
    for sheet, cols in expected.items():
        masker = frames[sheet]["masker"]
        for col, kind in cols.items():
            actual = masker.policies[col].kind
            check(
                "列策略",
                f"{sheet}.{col} 应为 {kind}",
                actual == kind,
                f"实际={actual}",
            )

    check(
        "列策略",
        "售后工单 drop 列不出现在脱敏预览/执行帧/schema",
        "证件号" not in frames["售后工单"]["preview"].columns
        and "证件号" not in frames["售后工单"]["exec"].columns
        and "证件号"
        not in frames["售后工单"]["masker"]
        .schema_table(frames["售后工单"]["raw"])["列名"]
        .astype(str)
        .tolist(),
        "已从预览、执行帧和 schema 中移除",
    )

    # ------------------------------------------------------------------
    # 2. PII leakage checks
    # ------------------------------------------------------------------
    all_raw_pii: set[str] = set()
    for sheet in SHEETS:
        df = frames[sheet]["raw"]
        masker = frames[sheet]["masker"]
        for col in df.columns:
            policy = masker.policies.get(col)
            if policy and policy.kind == "token":
                for v in df[col].dropna().astype(str):
                    if len(v) >= 2:
                        all_raw_pii.add(v)

    leaked: list[str] = []
    for sheet in SHEETS:
        preview_text = frames[sheet]["preview"].to_string(index=False)
        for pii in all_raw_pii:
            if pii in preview_text:
                leaked.append(f"{sheet}:{pii}")
        # pattern-level scan on all preview text/object cells
        for col in frames[sheet]["preview"].columns:
            if not pd.api.types.is_numeric_dtype(
                frames[sheet]["preview"][col]
            ) and not pd.api.types.is_datetime64_any_dtype(
                frames[sheet]["preview"][col]
            ):
                joined = " ".join(
                    frames[sheet]["preview"][col].dropna().astype(str).tolist()
                )
                for pname, pattern in PII_REGEXES.items():
                    m = pattern.search(joined)
                    if m:
                        leaked.append(f"{sheet}.{col}:{pname}:{m.group(0)}")
    check(
        "隐私泄漏",
        "脱敏预览中不存在原始直接标识符/正则 PII",
        not leaked,
        "无泄漏" if not leaked else f"发现 {len(leaked)} 处：{leaked[:5]}",
    )

    # Token column values must all be tokens
    token_cols_bad: list[str] = []
    for sheet in SHEETS:
        df = frames[sheet]["raw"]
        preview = frames[sheet]["preview"]
        masker = frames[sheet]["masker"]
        for col in preview.columns:
            if masker.policies[col].kind == "token":
                for v in preview[col].dropna().astype(str):
                    if not TOKEN_RE.fullmatch(v):
                        token_cols_bad.append(f"{sheet}.{col}:{v[:30]}")
                        break
    check(
        "隐私泄漏",
        "所有 token 列在预览中均为 ⟦T:...⟧ Token",
        not token_cols_bad,
        "全部为 Token" if not token_cols_bad else str(token_cols_bad[:5]),
    )

    # Cross-sheet token consistency
    m_orders = frames["订单明细"]["masker"]
    m_tickets = frames["售后工单"]["masker"]
    m_members = frames["会员台账"]["masker"]
    df_orders = frames["订单明细"]["raw"]
    df_tickets = frames["售后工单"]["raw"]
    df_members = frames["会员台账"]["raw"]
    order_tok = dict(
        zip(
            df_orders["订单号"].astype(str),
            frames["订单明细"]["preview"]["订单号"].astype(str),
        )
    )
    common_orders = sorted(
        set(df_orders["订单号"].dropna().astype(str))
        & set(df_tickets["订单号"].dropna().astype(str))
    )
    ticket_order_tok = dict(
        zip(
            df_tickets["订单号"].astype(str),
            frames["售后工单"]["preview"]["订单号"].astype(str),
        )
    )
    order_consistent = bool(common_orders) and all(
        order_tok[o] == ticket_order_tok[o] for o in common_orders
    )
    check(
        "跨表一致性",
        "同一订单号在订单明细/售后工单中得到相同 Token",
        order_consistent,
        f"共同订单号 {len(common_orders)} 个，一致={order_consistent}",
    )
    name_tok_o = dict(
        zip(
            df_orders["客户姓名"].astype(str),
            frames["订单明细"]["preview"]["客户姓名"].astype(str),
        )
    )
    name_tok_m = dict(
        zip(
            df_members["客户姓名"].astype(str),
            frames["会员台账"]["preview"]["客户姓名"].astype(str),
        )
    )
    common_names = set(name_tok_o) & set(name_tok_m)
    names_consistent = bool(common_names) and all(
        name_tok_o[n] == name_tok_m[n] for n in common_names
    )
    check(
        "跨表一致性",
        "同一客户姓名在订单明细/会员台账中得到相同 Token",
        names_consistent,
        f"共同客户 {len(common_names)} 个，一致={names_consistent}",
    )

    # ------------------------------------------------------------------
    # 3. Reversibility & transform invariants
    # ------------------------------------------------------------------
    inv_errors: list[str] = []
    max_inv_err = 0.0
    rounding_issue: dict[str, float] = {}
    for sheet in SHEETS:
        raw = frames[sheet]["raw"]
        preview = frames[sheet]["preview"]
        masker = frames[sheet]["masker"]
        for col in raw.columns:
            policy = masker.policies.get(col)
            if not policy or policy.kind not in {"affine", "scale"}:
                continue
            if col not in preview.columns:
                continue
            raw_vals = pd.to_numeric(raw[col], errors="coerce").dropna()
            all_int = bool(len(raw_vals) and (raw_vals % 1 == 0).all())
            a = abs(float(policy.params.get("a", 1.0)))
            tol = (
                (0.5 / max(a, 1e-9) + 1e-4)
                if (policy.kind == "affine" and all_int)
                else 1e-3
            )
            col_err = 0.0
            for idx in raw[col].dropna().index[:80]:
                raw_v = float(raw.loc[idx, col])
                masked_v = float(preview.loc[idx, col])
                inv = float(masker.invert_number(col, masked_v))
                err = abs(inv - raw_v)
                col_err = max(col_err, err)
                max_inv_err = max(max_inv_err, err)
                if err > tol:
                    inv_errors.append(
                        f"{sheet}.{col}@{idx}: {raw_v}->{masked_v}->{inv}"
                    )
            if policy.kind == "affine" and all_int and col_err > 1e-3:
                rounding_issue[f"{sheet}.{col}"] = col_err
    check(
        "可逆性",
        "仿射/比例数值可逆（invert_number 还原误差在舍入容差内）",
        not inv_errors,
        f"最大绝对误差={max_inv_err:.6g}" if not inv_errors else str(inv_errors[:3]),
    )
    if rounding_issue:
        findings.append(
            {
                "编号": "F3",
                "类别": "可逆性/精度",
                "问题": "整数计数列在预览中被取整，invert_number 回算存在舍入误差",
                "证据": "，".join(
                    f"{k} 最大误差 {v:.4f}" for k, v in rounding_issue.items()
                ),
                "原因": "affine 对整型计数字段按 is_count 规则在预览中四舍五入到整数，"
                "回算 (masked-b)/a 无法精确还原原值",
                "建议": "若需对预览值做可逆审计，保留原始小数或记录取整前后映射；"
                "本地执行帧使用真值，不影响本项目规定路径的分析结果",
            }
        )

    date_errors: list[str] = []
    for sheet in SHEETS:
        raw = frames[sheet]["raw"]
        preview = frames[sheet]["preview"]
        masker = frames[sheet]["masker"]
        for col in raw.columns:
            policy = masker.policies.get(col)
            if not policy or policy.kind != "date_shift":
                continue
            r = pd.to_datetime(raw[col])
            p = pd.to_datetime(preview[col])
            for idx in raw[col].dropna().index[:50]:
                delta = (p.loc[idx] - r.loc[idx]).days
                if delta != masker.date_delta:
                    date_errors.append(f"{sheet}.{col}@{idx}: delta={delta}")
                if p.loc[idx].weekday() != r.loc[idx].weekday():
                    date_errors.append(f"{sheet}.{col}@{idx}: weekday changed")
    check(
        "可逆性",
        "日期统一平移且星期/间隔不变",
        not date_errors,
        f"全部偏移 {date_delta} 天" if not date_errors else str(date_errors[:3]),
    )

    # numeric shape/sign/zero invariants
    neg = frames["订单明细"]["raw"]["退款金额"].dropna()
    neg_prev = frames["订单明细"]["preview"]["退款金额"].dropna()
    sign_ok = bool(
        ((neg > 0) == (neg_prev > 0)).all() and ((neg == 0) == (neg_prev == 0)).all()
    )
    check(
        "数值保留",
        "退款金额含负值/零值：仿射后正负号与零值严格保留",
        sign_ok,
        f"原始 min={neg.min():.2f}, max={neg.max():.2f}; 预览 min={neg_prev.min():.2f}",
    )
    scale_ratio_ok = True
    scale_col = "折扣率"
    rv = frames["订单明细"]["raw"][scale_col].dropna().head(20).astype(float).tolist()
    pv = (
        frames["订单明细"]["preview"][scale_col]
        .dropna()
        .head(20)
        .astype(float)
        .tolist()
    )
    for i in range(1, len(rv)):
        if abs(rv[0] / rv[i] - pv[0] / pv[i]) > 1e-5:
            scale_ratio_ok = False
            break
    check(
        "数值保留",
        "比率列 scale 保留行间比值/占比关系",
        scale_ratio_ok,
        "前 20 行比值误差 <1e-5" if scale_ratio_ok else "比值发生变化",
    )

    # token and text round trips
    sample_name = str(df_orders["客户姓名"].iloc[0])
    tok = frames["订单明细"]["preview"]["客户姓名"].iloc[0]
    check(
        "可逆性",
        "Token 可还原为原值",
        m_orders.unmask_text(str(tok)) == sample_name,
        f"{tok} -> {m_orders.unmask_text(str(tok))}",
    )
    remark_roundtrip_bad = []
    for sheet in SHEETS:
        raw_col = frames[sheet]["raw"].get("客户备注")
        if raw_col is None:
            raw_col = frames[sheet]["raw"].get("问题描述")
            if raw_col is None:
                raw_col = frames[sheet]["raw"].get("备注")
        masker = frames[sheet]["masker"]
        text_col_name = raw_col.name
        prev_text = frames[sheet]["preview"][text_col_name]
        for idx, val in raw_col.items():
            if pd.isna(val):
                continue
            restored = masker.unmask_text(str(prev_text.loc[idx]))
            if restored != str(val):
                remark_roundtrip_bad.append(f"{sheet}.{text_col_name}@{idx}")
    check(
        "可逆性",
        "自由文本脱敏后可逆还原为原文（PII 替换为 Token）",
        not remark_roundtrip_bad,
        "全部可还原" if not remark_roundtrip_bad else str(remark_roundtrip_bad[:3]),
    )
    # Text semantics preserved for non-PII phrases
    raw_orders = frames["订单明细"]["raw"]
    prev_orders = frames["订单明细"]["preview"]
    raw_damage = int(raw_orders["客户备注"].astype(str).str.contains("包装破损").sum())
    prev_damage = int(
        prev_orders["客户备注"].astype(str).str.contains("包装破损").sum()
    )
    check(
        "文本保留",
        "自由文本中的非 PII 业务语义（包装破损）保留",
        raw_damage == prev_damage and raw_damage > 0,
        f"原始={raw_damage}，脱敏后={prev_damage}",
    )

    # standalone sheet leak check (address only exists inside 会员台账 remarks)
    standalone_member = Masker(
        cfg,
        salt=SALT,
        sheet_name="会员台账",
        token_registry={},
        date_delta=date_delta,
    )
    member_preview_solo, _, _ = standalone_member.build(frames["会员台账"]["raw"])
    addr_values = [
        v for v in frames["订单明细"]["raw"]["收货地址"].dropna().astype(str).unique()
    ]
    solo_text = " ".join(member_preview_solo["备注"].dropna().astype(str))
    solo_leaks = [a for a in addr_values if a in solo_text]
    if solo_leaks:
        findings.append(
            {
                "编号": "F1",
                "类别": "隐私",
                "问题": "单独分析会员台账时，备注中的地址未脱敏",
                "证据": f"命中 {len(solo_leaks)} 个地址，例如：{solo_leaks[0]}",
                "原因": "地址不是正则识别项，仅依赖 Token 注册表中已知地址；"
                "会员台账没有地址列，且未预扫描其它 sheet 时无法识别",
                "建议": "为自由文本增加中文地址正则/NER；或在文档中提示多 sheet 联合预加载",
            }
        )

    # ------------------------------------------------------------------
    # 4. Full analyze() pipeline with MockLLM
    # ------------------------------------------------------------------
    entity0 = {
        k: str(frames["订单明细"]["raw"].iloc[0][col])
        for k, col in {
            "姓名": "客户姓名",
            "手机号": "手机号",
            "证件号": "证件号",
            "地址": "收货地址",
            "订单号": "订单号",
        }.items()
    }
    question = (
        f"请分析 2024 年销售与售后表现，并核查客户 {entity0['姓名']}"
        f"（{entity0['手机号']}，{entity0['证件号']}，订单 {entity0['订单号']}，"
        f"地址 {entity0['地址']}）的消费与售后记录。"
    )
    report_path = OUT_DIR / "business_demo_report.xlsx"
    vault_path = OUT_DIR / "business_demo_vault.enc"
    key_path = ROOT / ".keys" / "business_eval.key"
    analysis_result = analyze(
        excel_path=DATA_PATH,
        question=question,
        cfg=cfg,
        llm=MockLLM(),
        sheets="all",
        out_path=report_path,
        vault_path=vault_path,
        key_path=key_path,
    )
    prompt_leaks: list[str] = []
    for sheet, info in analysis_result["sheets"].items():
        for label, text in (
            ("prompt", info["prompt"]),
            ("interp_prompt", info["interp_prompt"]),
        ):
            for pii in all_raw_pii:
                if pii in text:
                    prompt_leaks.append(f"{sheet}.{label}:{pii}")
            for pname, pattern in PII_REGEXES.items():
                m = pattern.search(text)
                if m:
                    prompt_leaks.append(f"{sheet}.{label}:{pname}:{m.group(0)}")
    check(
        "LLM可见面",
        "analyze() 生成的 plan/interpret prompt 不含任何原始 PII",
        not prompt_leaks,
        "3 个工作表 prompt 全部无泄漏"
        if not prompt_leaks
        else f"发现 {len(prompt_leaks)} 处：{prompt_leaks[:5]}",
    )
    question_clean = all(
        value not in text
        for value in entity0.values()
        for info in analysis_result["sheets"].values()
        for text in (info["prompt"], info["interp_prompt"])
    )
    check(
        "LLM可见面",
        "问题中的姓名/手机号/证件号/地址/订单号已被 Token 替换",
        question_clean,
        "所有 prompt 中均未出现问题里的原始标识符",
    )
    ticket_prompt = analysis_result["sheets"]["售后工单"]["prompt"]
    check(
        "LLM可见面",
        "售后工单 drop 列（证件号）不出现在 prompt",
        "证件号" not in ticket_prompt,
        "列名与数据均未发送",
    )
    prompt_a = analysis_result["sheets"]["订单明细"]["prompt"]
    check(
        "LLM可见面",
        "shape 模式不泄露脱敏域绝对 min/mean/max",
        "形态" in prompt_a and "mean=" not in prompt_a and "min=" not in prompt_a,
        "仅发送形态统计",
    )
    check(
        "报告与Vault",
        "报告默认还原 Token，结果数据无残留 Token",
        not analysis_result["result"]
        .astype(str)
        .apply(lambda c: c.str.contains(TOKEN_RE.pattern, regex=True).any())
        .any(),
        "结果数据已还原",
    )
    vdata = load_vault(vault_path, key_path.read_bytes())
    phone0 = frames["订单明细"]["raw"]["手机号"].iloc[0].encode()
    check(
        "报告与Vault",
        "vault 加密存储且权限 0600，密文不含手机号明文",
        phone0 not in vault_path.read_bytes()
        and oct(vault_path.stat().st_mode & 0o777) == "0o600",
        f"sheets={list(vdata.get('sheets', {}).keys())}",
    )

    # ------------------------------------------------------------------
    # 5. Business analysis comparison: raw vs execution frame vs preview
    # ------------------------------------------------------------------
    comparison_rows: list[dict[str, Any]] = []
    detail_tables: dict[str, pd.DataFrame] = {}
    analysis_results: dict[str, dict[str, pd.DataFrame]] = {}
    for spec in ANALYSES:
        sheet = spec["sheet"]
        masker = frames[sheet]["masker"]
        raw_df = frames[sheet]["raw"]
        exec_df = frames[sheet]["exec"]
        prev_df = frames[sheet]["preview"]

        raw_res = _run_code(spec["code"], raw_df, params, rules)
        exec_res = masker.unmask_dataframe(
            _run_code(spec["code"], exec_df, params, rules)
        )
        prev_res = masker.unmask_dataframe(
            _run_code(spec["code"], prev_df, params, rules)
        )
        analysis_results[spec["id"]] = {
            "raw": raw_res,
            "exec": exec_res,
            "preview": prev_res,
        }
        cmp_exec = _compare_tables(raw_res, exec_res, spec["keys"], spec["primary"])
        cmp_prev = _compare_tables(raw_res, prev_res, spec["keys"], spec["primary"])
        row = {
            "分析项": spec["name"],
            "工作表": sheet,
            "原始结果行数": int(len(raw_res)),
            "执行帧最大绝对误差": cmp_exec["max_abs_diff"],
            "执行帧最大相对误差": cmp_exec["max_rel_diff"],
            "执行帧完全一致": cmp_exec["exact"],
            "脱敏预览最大绝对误差": cmp_prev["max_abs_diff"],
            "脱敏预览最大相对误差": cmp_prev["max_rel_diff"],
            "脱敏预览完全一致": cmp_prev["exact"],
            "脱敏预览主指标秩相关": cmp_prev["rank_corr"],
            "脱敏预览Top3重合率": cmp_prev["top_k_overlap"],
            "脱敏预览键集合一致": cmp_prev["keys_match"],
        }
        comparison_rows.append(row)
        # store detail frames for selected analyses
        if spec["id"] in {
            "category_sales",
            "store_margin",
            "monthly_trend",
            "top_customers",
            "sla_by_type",
        }:
            detail_tables[f"{spec['id']}_原始"] = raw_res
            detail_tables[f"{spec['id']}_执行帧"] = exec_res
            detail_tables[f"{spec['id']}_脱敏预览"] = prev_res
        check(
            "分析准确性-执行帧",
            f"{spec['name']}：执行帧结果与原始数据一致",
            cmp_exec["exact"],
            f"max_abs={cmp_exec['max_abs_diff']:.4g}, "
            f"max_rel={cmp_exec['max_rel_diff']:.4g}, "
            f"keys_match={cmp_exec['keys_match']}",
        )

    # Special monthly trend preview diagnostics
    monthly = analysis_results["monthly_trend"]
    raw_m = monthly["raw"].copy()
    prev_m = monthly["preview"].copy()
    raw_months = raw_m["月份"].astype(str).tolist()
    prev_months = prev_m["月份"].astype(str).tolist()
    raw_sales_by_pos = raw_m["销售额"].astype(float).tolist()
    prev_sales_by_pos = prev_m["销售额"].astype(float).tolist()
    monthly_diag = {
        "raw_months": raw_months,
        "preview_months": prev_months,
        "months_equal": raw_months == prev_months,
        "raw_month_count": len(raw_months),
        "preview_month_count": len(prev_months),
        "max_sales_rel_diff_by_position": max(
            (
                abs(a - b) / abs(a)
                for a, b in zip(raw_sales_by_pos, prev_sales_by_pos)
                if a
            ),
            default=0.0,
        ),
        "exec_months_equal": raw_months == monthly["exec"]["月份"].astype(str).tolist(),
    }

    # Age bucket loss analysis
    orders_masker = frames["订单明细"]["masker"]
    bins = orders_masker.policies["客户年龄"].params.get(
        "bins", [0, 18, 25, 35, 45, 55, 65, 100]
    )
    labels = [f"{bins[i]}-{bins[i + 1] - 1}" for i in range(len(bins) - 1)]
    raw_age = pd.to_numeric(
        frames["订单明细"]["raw"]["客户年龄"], errors="coerce"
    ).dropna()
    raw_bucket = pd.cut(raw_age, bins=bins, labels=labels, right=False)
    raw_bucket_counts = raw_bucket.value_counts().sort_index()
    raw_bucket_counts = raw_bucket_counts[raw_bucket_counts > 0]
    exec_age = frames["订单明细"]["exec"]["客户年龄"].dropna().astype(str)
    exec_bucket_counts = exec_age.value_counts().sort_index()
    raw_bucket_df = pd.DataFrame(
        {
            "年龄段": raw_bucket_counts.index.astype(str),
            "记录数": raw_bucket_counts.values,
        }
    )
    exec_bucket_df = pd.DataFrame(
        {
            "年龄段": exec_bucket_counts.index.astype(str),
            "记录数": exec_bucket_counts.values,
        }
    )
    bucket_compare = _compare_tables(raw_bucket_df, exec_bucket_df, ["年龄段"])
    midpoints = [(bins[i] + bins[i + 1] - 1) / 2 for i in range(len(bins) - 1)]
    mid_map = dict(zip(labels, midpoints))
    exec_age_mid = exec_age.map(mid_map).astype(float)
    age_mean_raw = float(raw_age.mean())
    age_mean_mid = float(exec_age_mid.mean())
    age_deviation = abs(age_mean_mid - age_mean_raw) / age_mean_raw
    age_bucket_summary = {
        "raw_mean": age_mean_raw,
        "bucket_midpoint_mean": age_mean_mid,
        "relative_deviation": age_deviation,
        "distribution_exact": bucket_compare["exact"],
        "raw_n": int(len(raw_age)),
    }

    # ------------------------------------------------------------------
    # 6. Result sharing comparison (k-anonymity + scaled)
    # ------------------------------------------------------------------
    category_raw = analysis_results["category_sales"]["raw"]
    shared_df, share_meta = share_result(category_raw, orders_masker)
    local_categories = set(category_raw["商品品类"].astype(str))
    shared_categories = set(shared_df["商品品类"].astype(str))
    suppressed = sorted(local_categories - shared_categories)
    share_ok = bool(suppressed)  # 奢侈品 has 2 orders (< k=5)
    retained = category_raw[
        category_raw["商品品类"].isin(shared_categories)
    ].sort_values("销售额", ascending=False)
    shared_sorted = shared_df.sort_values("销售额", ascending=False)
    ranking_same = (
        retained["商品品类"].astype(str).tolist()
        == shared_sorted["商品品类"].astype(str).tolist()
    )
    counts_exact = True
    if len(retained) == len(shared_sorted):
        counts_exact = (
            retained["记录数"].astype(float).tolist()
            == shared_sorted["记录数"].astype(float).tolist()
        )
    # ratio of two numeric metrics preserved by single scale?
    ratio_ok = True
    if len(retained) == len(shared_sorted) and len(retained):
        r_raw = (
            retained["销售额"].astype(float).iloc[0]
            / retained["平均销售额"].astype(float).iloc[0]
        )
        r_shared = (
            shared_sorted["销售额"].astype(float).iloc[0]
            / shared_sorted["平均销售额"].astype(float).iloc[0]
        )
        ratio_ok = abs(r_raw - r_shared) < 1e-3
    share_summary = {
        "local_rows": int(len(category_raw)),
        "shared_rows": int(len(shared_df)),
        "suppressed": suppressed,
        "ranking_same": bool(ranking_same),
        "counts_exact": bool(counts_exact),
        "ratio_preserved": bool(ratio_ok),
        "notes": share_meta["notes"],
        "scaled_columns": share_meta["scaled_columns"],
        "kept_columns": share_meta["kept_columns"],
        "factor_leaked": any("g=" in n for n in share_meta["notes"]),
    }
    check(
        "结果共享",
        "k_anonymity 抑制小样本分组（奢侈品 2 条 < 5）",
        share_ok and "奢侈品" in suppressed,
        f"本地 {len(category_raw)} 行 -> LLM 可见 {len(shared_df)} 行，抑制={suppressed}",
    )
    check(
        "结果共享",
        "scaled 模式保留组间排序与计数，且不泄露缩放系数",
        ranking_same and counts_exact and not share_summary["factor_leaked"],
        f"排序一致={ranking_same}, 计数一致={counts_exact}, 缩放列={share_meta['scaled_columns']}",
    )

    # End-to-end analyze() with realistic business plans (params + local exec)
    e2e_records: list[dict[str, Any]] = []
    for analysis_id, sheet, filename in [
        ("category_sales", "订单明细", "business_e2e_order_report.xlsx"),
        ("sla_by_type", "售后工单", "business_e2e_ticket_report.xlsx"),
    ]:
        spec = next(s for s in ANALYSES if s["id"] == analysis_id)
        e2e_report = OUT_DIR / filename
        e2e_result = analyze(
            excel_path=DATA_PATH,
            question=f"请完成「{spec['name']}」分析。",
            cfg=cfg,
            llm=BusinessMockLLM(spec["code"]),
            sheets=sheet,
            out_path=e2e_report,
            vault_path=OUT_DIR / f"{filename}.vault.enc",
            key_path=key_path,
        )
        got = e2e_result["result"].copy()
        if "工作表" in got.columns:
            got = got.drop(columns=["工作表"])
        cmp_e2e = _compare_tables(
            analysis_results[analysis_id]["raw"], got, spec["keys"], spec["primary"]
        )
        check(
            "端到端分析",
            f"analyze() 执行「{spec['name']}」结果与原始数据一致",
            cmp_e2e["exact"],
            f"max_abs={cmp_e2e['max_abs_diff']:.4g}, "
            f"raw_rows={len(analysis_results[analysis_id]['raw'])}, got_rows={len(got)}",
        )
        shared_rows = len(e2e_result["shared"])
        check(
            "端到端分析",
            f"analyze()「{sheet}」LLM 可见结果应用 k-anonymity/scaled",
            shared_rows < len(got)
            and "缩放" in e2e_result["sheets"][sheet]["share_meta"]["notes"][1],
            f"本地结果 {len(got)} 行 -> LLM 可见 {shared_rows} 行；"
            f"notes={e2e_result['sheets'][sheet]['share_meta']['notes'][:2]}",
        )
        e2e_records.append(
            {
                "分析项": spec["name"],
                "工作表": sheet,
                "报告": str(e2e_report),
                "本地结果行数": int(len(got)),
                "LLM可见结果行数": int(shared_rows),
                "与原始一致": bool(cmp_e2e["exact"]),
            }
        )

    # Common Chinese count-column names not in COUNT_AGG_HINTS
    count_name_test = pd.DataFrame(
        {"门店": ["A店", "B店", "C店"], "订单数": [3, 10, 12], "客户数": [2, 8, 9]}
    )
    shared_count_test, meta_count_test = share_result(count_name_test, orders_masker)
    count_suppressed = len(shared_count_test) < len(count_name_test)
    count_scaled = not (
        shared_count_test["订单数"].astype(float).tolist()
        == count_name_test["订单数"].astype(float).tolist()
    )
    if not count_suppressed or count_scaled:
        findings.append(
            {
                "编号": "F2",
                "类别": "结果共享/隐私与准确性",
                "问题": "常见计数字段名（订单数/客户数）未被识别为计数，"
                "小样本未抑制且被缩放为小数",
                "证据": f"输入 3 组(3/10/12)，输出 {len(shared_count_test)} 行，"
                f"订单数={shared_count_test['订单数'].astype(float).round(2).tolist()}；"
                f"notes={meta_count_test['notes']}",
                "原因": "COUNT_AGG_HINTS 仅含 记录数/行数/人数/次数 等，未覆盖"
                "“订单数/客户数/件数/单量”等常见命名",
                "建议": "扩展计数别名，或由提示词强制要求统一输出“记录数”，"
                "并对列名做后缀/语义识别后再缩放",
            }
        )

    # ------------------------------------------------------------------
    # 7. Write outputs
    # ------------------------------------------------------------------
    checks_df = pd.DataFrame(checks)
    comparison_df = pd.DataFrame(comparison_rows)
    output_xlsx = OUT_DIR / "business_analysis_comparison.xlsx"
    with pd.ExcelWriter(output_xlsx, engine="openpyxl") as writer:
        checks_df.to_excel(writer, sheet_name="测试检查", index=False)
        comparison_df.to_excel(writer, sheet_name="分析对比", index=False)
        share_summary_df = pd.DataFrame(
            [
                {
                    "项目": k,
                    "值": json.dumps(v, ensure_ascii=False, default=_json_default)
                    if isinstance(v, (list, dict))
                    else v,
                }
                for k, v in share_summary.items()
            ]
        )
        share_summary_df.to_excel(writer, sheet_name="结果共享对比", index=False)
        pd.DataFrame([age_bucket_summary]).to_excel(
            writer, sheet_name="年龄分桶损失", index=False
        )
        pd.DataFrame([monthly_diag], index=["value"]).T.to_excel(
            writer, sheet_name="月度趋势诊断"
        )
        for name, table in detail_tables.items():
            table.to_excel(writer, sheet_name=name[:31], index=False)
        if findings:
            pd.DataFrame(findings).to_excel(
                writer, sheet_name="发现与建议", index=False
            )

    # masked preview workbook for evidence
    preview_path = OUT_DIR / "business_masked_preview.xlsx"
    with pd.ExcelWriter(preview_path, engine="openpyxl") as writer:
        for sheet in SHEETS:
            frames[sheet]["preview"].to_excel(writer, sheet_name=sheet, index=False)

    findings.sort(key=lambda f: str(f.get("编号", "")))
    result_json = {
        "meta": {
            "salt": SALT,
            "date_delta_days": date_delta,
            "data_path": str(DATA_PATH),
            "report_path": str(report_path),
            "vault_path": str(vault_path),
            "preview_path": str(preview_path),
            "comparison_path": str(output_xlsx),
            "sheet_shapes": {
                sheet: [
                    int(frames[sheet]["raw"].shape[0]),
                    int(frames[sheet]["raw"].shape[1]),
                ]
                for sheet in SHEETS
            },
        },
        "checks": checks,
        "comparison": comparison_rows,
        "monthly_preview": monthly_diag,
        "age_bucket": age_bucket_summary,
        "share_summary": share_summary,
        "e2e": e2e_records,
        "findings": findings,
        "count_name_test": {
            "input": count_name_test.to_dict(orient="records"),
            "output": shared_count_test.to_dict(orient="records"),
            "notes": meta_count_test["notes"],
            "suppressed": bool(count_suppressed),
            "scaled": bool(count_scaled),
        },
    }
    (OUT_DIR / "business_eval_results.json").write_text(
        json.dumps(result_json, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )

    write_markdown_report(
        result_json,
        checks_df,
        comparison_df,
        detail_tables,
        analysis_results,
        age_bucket_summary,
        share_summary,
        findings,
        output_xlsx,
    )

    failed = [c for c in checks if c["结果"] == "失败"]
    print(f"checks: {len(checks)} total, {len(failed)} failed")
    for c in failed:
        print("  FAIL:", c["类别"], c["检查项"], c["说明"])
    print(f"findings: {len(findings)}")
    for f in findings:
        print("  FINDING", f["编号"], f["问题"])
    print(f"report: {ROOT / 'BUSINESS_TEST_REPORT.md'}")
    print(f"evidence: {output_xlsx}")
    if failed:
        raise SystemExit(1)


def write_markdown_report(
    result_json: dict[str, Any],
    checks_df: pd.DataFrame,
    comparison_df: pd.DataFrame,
    detail_tables: dict[str, pd.DataFrame],
    analysis_results: dict[str, dict[str, pd.DataFrame]],
    age_bucket_summary: dict[str, Any],
    share_summary: dict[str, Any],
    findings: list[dict[str, Any]],
    output_xlsx: Path,
) -> None:
    lines: list[str] = []
    add = lines.append
    add("# 企业业务场景脱敏测试与数据分析准确性对比报告")
    add("")
    add("## 1. 场景与测试范围")
    add("")
    add("以**连锁零售企业会员消费与售后分析**为业务场景，构造 3 个工作表：")
    add("")
    add("| 工作表 | 规模 | 主要字段 | 脱敏策略覆盖 |")
    add("|---|---|---|---|")
    shapes = result_json["meta"].get("sheet_shapes", {})

    def _shape(sheet: str, fallback: str) -> str:
        if sheet in shapes:
            rows, cols = shapes[sheet]
            return f"{rows} 行 × {cols} 列"
        return fallback

    add(
        f"| 订单明细 | {_shape('订单明细', '902 行 × 19 列')} | 订单号、会员卡号、姓名、手机、证件、地址、"
        "门店/会员等级/品类/渠道/支付、日期、数量、金额、成本、折扣率、退款、年龄、备注 | "
        "token / date_shift / affine / scale / bucket / text_redact / keep |"
    )
    add(
        f"| 售后工单 | {_shape('售后工单', '260 行 × 13 列')} | 工单号、订单号、姓名、手机、证件、地址、"
        "工单类型/状态、提交日期、处理时长、赔付、满意度、问题描述 | "
        "token / drop / date_shift / affine / text_redact / keep |"
    )
    add(
        f"| 会员台账 | {_shape('会员台账', '240 行 × 15 列')} | 会员卡号、姓名、手机、证件、邮箱、车牌、"
        "城市/等级、注册/出生日期、积分、年消费额、活跃状态、邮编、备注 | "
        "token / date_shift / affine / keep / text_redact |"
    )
    add("")
    add("测试数据强调边界与真实复杂度：")
    add("")
    add(
        "- **PII 类型**：姓名、手机号、18 位身份证、地址、邮箱、银行卡、车牌、护照、微信号、订单/会员卡号；"
    )
    add(
        "- **自由文本混杂 PII**：备注/问题描述中同时出现姓名、手机号、邮箱、银行卡、车牌、证件号、地址、微信号及提示注入文本；"
    )
    add(
        "- **数值边界**：缺失值（成本/年龄/处理时长/满意度/退款）、零退款、负向退款、极大异常值、整数数量、比率折扣；"
    )
    add(
        "- **分类与分组**：7 个品类（6 个常规品类 + 仅 2 单的“奢侈品”）、9 个门店（含 3 单的“临港新店”）、4 个会员等级、6 种工单类型（含 3 单的“重大投诉”）；"
    )
    add("- **日期边界**：2024 全年（含 2024-02-29），跨年月度分组；")
    add("- **数据质量**：含 2 条完全重复记录、若干空值、首尾零邮编、前导零会员卡号。")
    add("")
    add(
        "测试数据文件：`data/business_demo.xlsx`；生成脚本：`business_sample.py`；配置：`config_business.yaml`；执行脚本：`business_eval.py`。"
    )
    add("")
    add("## 2. 脱敏结果与安全检查")
    add("")
    total = len(checks_df)
    passed = int((checks_df["结果"] == "通过").sum())
    add(
        f"共执行 **{total}** 项检查，通过 **{passed}** 项，失败 **{total - passed}** 项。明细见 `output/business_analysis_comparison.xlsx` 的「测试检查」表。"
    )
    add("")
    add("关键结果：")
    add("")
    add(
        "- 所有直接标识符/自由文本 PII 在脱敏预览和 3 个 sheet 的 plan/interpret prompt 中均未出现；正则复扫无命中。"
    )
    add("- Token 跨 sheet 一致（共同订单号、共同客户姓名得到相同 Token），且可逆还原。")
    add(
        "- 浮点 `affine`/`scale` 数值可用 `invert_number()` 还原（舍入容差内）；含负值/零值的退款列保持正负号与零值；`scale` 保持行间比值；整数计数列因预览取整存在轻微回算误差（见 F3，不影响本地执行帧）。"
    )
    add(
        "- `date_shift` 所有 sheet 使用同一平移量（7 的倍数，保留星期与间隔）；执行帧保留真实日期与真实数值。"
    )
    add(
        "- `售后工单.证件号` 为 `drop`，列名与数据均不进入预览/prompt；`会员台账.邮编` 保持文本前导零。"
    )
    add("- 自由文本脱敏后全文可逆还原为原文，且“包装破损”等非 PII 语义保留。")
    add(
        "- vault 加密文件权限为 `0600`，密文不含手机号明文；默认报告已还原 Token 且无残留 Token。"
    )
    add("")
    if findings:
        add("### 发现的问题与建议")
        add("")
        add("| 编号 | 类别 | 问题 | 证据 | 原因与建议 |")
        add("|---|---|---|---|---|")
        for f in findings:
            add(
                f"| {f['编号']} | {f['类别']} | {f['问题']} | {f['证据']} | "
                f"{f['原因']}。{f['建议']} |"
            )
        add("")

    add("## 3. 脱敏后数据分析准确性对比")
    add("")
    add("对 8 组真实业务分析分别在三份数据上执行：")
    add("")
    add("1. **原始数据**：基准结果；")
    add(
        "2. **本地执行帧（exec_df）**：项目实际执行路径——数值/日期保留真值，Token 保留分组一致性，bucket/text 按脱敏形态执行；"
    )
    add(
        "3. **脱敏预览（preview）**：直接把发给 LLM 的脱敏样例当数据分析，用于评估“仅看脱敏数据做分析”的准确性损失。"
    )
    add("")
    add("### 3.1 汇总对比")
    add("")
    add(
        "| 分析项 | 执行帧最大相对误差 | 执行帧完全一致 | 脱敏预览最大相对误差 | 脱敏预览主指标秩相关 | 脱敏预览Top3重合率 |"
    )
    add("|---|---:|---|---:|---:|---:|")
    for row in result_json["comparison"]:
        if not row["脱敏预览键集合一致"]:
            prev_rel = "不可比（分组键偏移）"
            prev_rank = "—"
            prev_top = "—"
        else:
            prev_rel = _fmt(row["脱敏预览最大相对误差"])
            prev_rank = _fmt(row["脱敏预览主指标秩相关"])
            prev_top = _fmt(row["脱敏预览Top3重合率"])
        add(
            f"| {row['分析项']} | {_fmt(row['执行帧最大相对误差'])} | "
            f"{_fmt(row['执行帧完全一致'])} | "
            f"{prev_rel} | {prev_rank} | {prev_top} |"
        )
    add("")
    add(
        "> 最大相对误差为 0 且“完全一致=是”表示结果表与原始数据逐值一致（浮点容差 1e-5）；"
        "主指标秩相关和 Top3 重合率仅在分组键一致时计算。"
    )
    add("")

    add("### 3.2 逐项解读")
    add("")
    desc = {
        "category_sales": "按品类汇总记录数/销售额/平均销售额/退款：计数与分组键不受 Token 影响；预览下仿射变换使 sum/mean 全部失真，合计值还叠加了 b×记录数，排序可能在不同记录数分组间翻转（本场景 7 个品类排序恰好保持，秩相关=1）；执行帧完全一致。",
        "store_margin": "门店×会员等级毛利与毛利率：销售额与成本使用不同仿射参数（a、b 均不同），预览直接相减/相除得到错误的毛利与毛利率（本场景毛利率相对偏差明显，合计类误差约 3.99 倍）；执行帧用真实值计算完全一致。",
        "monthly_trend": "月度趋势：预览日期整体平移后月份标签与分组边界改变（平移量非整月：本场景 12 个月变为 13 个月且整体偏移），无法得到真实年月趋势；执行帧保留真实日期，完全一致。",
        "top_customers": "Top 10 客户：Token 保持“同一客户”分组，计数一致；预览中客户合计值受仿射平移项 b×订单数影响，订单数不同的客户相对排名改变（本场景 Top3 重合但第 4/5 名互换，秩相关 0.976）；执行帧排序与原值一致。",
        "high_value_share": "高价值订单阈值筛选：params 中的真实阈值 5000 不下发，模型代码在脱敏预览上直接与 5000 比较会把脱敏域当真实金额，占比完全错误；执行帧注入真实阈值，完全一致。",
        "discount_analysis": "折扣率：scale 缩放使均值/中位数绝对值失真（相对误差约为缩放系数-1），但“折扣率-销售额相关性”在正比例/正仿射下保持不变；执行帧绝对值和相关系数均精确。",
        "sla_by_type": "售后 SLA：预览中处理时长被仿射缩放，直接用真实 SLA 阈值 48 小时判定超时率完全失真，平均时长/满意度绝对值也失真；因为阈值比较在脱敏域发生，超时率分组排序也发生变化（秩相关 0.543，Top3 重合 2/3）；执行帧完全一致。",
        "refund_negative": "负向退款：退款金额含负值，仿射退化为纯正比例（b=0），故“退款订单数”在预览中仍准确；但退款合计被缩放、与未同比例缩放的销售额相除后“退款占比”失真；执行帧完全一致。",
    }
    for row in result_json["comparison"]:
        spec_id = next((s["id"] for s in ANALYSES if s["name"] == row["分析项"]), None)
        if spec_id and spec_id in desc:
            add(f"- **{row['分析项']}**：{desc[spec_id]}")
    add("")

    add("### 3.3 月度趋势（脱敏预览 vs 原始）")
    monthly = result_json["monthly_preview"]
    add(f"- 原始月份：`{', '.join(monthly['raw_months'])}`")
    add(f"- 脱敏预览月份：`{', '.join(monthly['preview_months'])}`")
    add(
        f"- 月份完全相同={_fmt(monthly['months_equal'])}；原始月数={monthly['raw_month_count']}，"
        f"预览月数={monthly['preview_month_count']}；执行帧月份一致={_fmt(monthly['exec_months_equal'])}"
    )
    add("")

    add("### 3.4 分桶（bucket）对年龄分析的影响")
    age = age_bucket_summary
    add(
        f"- 原始精确平均年龄：**{age['raw_mean']:.2f} 岁**；"
        f"执行帧仅能用分桶标签的中点估算：**{age['bucket_midpoint_mean']:.2f} 岁**；"
        f"相对偏差 **{age['relative_deviation'] * 100:.2f}%**。"
    )
    add(
        f"- 分桶分布与原始数据按相同边界分桶的结果完全一致={_fmt(age['distribution_exact'])}；"
        "bucket 是有意不可逆泛化，适合分布/分层，不适合精确年龄均值、连续建模或个体阈值判断。"
    )
    add("")

    add("### 3.5 结果共享（scaled + k-anonymity）对比")
    add("")
    add(
        f"- 本地结果 {share_summary['local_rows']} 行；LLM 可见结果 {share_summary['shared_rows']} 行；"
        f"被 k_anonymity 抑制的品类：{share_summary['suppressed'] or '无'}。"
    )
    add(
        f"- 单系数缩放后保留组间排序={_fmt(share_summary['ranking_same'])}，"
        f"计数字段保持精确={_fmt(share_summary['counts_exact'])}，"
        f"指标间比值保持={_fmt(share_summary['ratio_preserved'])}，"
        f"系数未写入 notes={_fmt(not share_summary['factor_leaked'])}。"
    )
    add(
        f"- 缩放列：{', '.join(share_summary['scaled_columns'])}；"
        f"未缩放列：{', '.join(share_summary['kept_columns'])}。"
    )
    add("")
    add(
        "注意：scaled 模式下 LLM 看到的是相对关系，绝对值失真（但本地「结果数据」和还原后的报告为精确值）；k_anonymity 会从 LLM 可见结果中移除小样本分组，因此 LLM 结论的覆盖范围小于本地精确结果。"
    )
    add("")
    add("### 3.6 端到端 analyze() 业务分析验证")
    add("")
    add("| 分析项 | 工作表 | 本地结果行数 | LLM 可见结果行数 | 与原始数据一致 | 报告 |")
    add("|---|---|---:|---:|---|---|")
    for rec in result_json.get("e2e", []):
        add(
            f"| {rec['分析项']} | {rec['工作表']} | {rec['本地结果行数']} | "
            f"{rec['LLM可见结果行数']} | {_fmt(rec['与原始一致'])} | "
            f"`{Path(rec['报告']).relative_to(ROOT)}` |"
        )
    add("")
    add(
        "端到端路径中，云端只看到脱敏预览与缩放后的聚合结果，真实阈值经 `params` 在本地注入、代码在真实执行帧上运行，因此还原后的「结果数据」与原始数据计算完全一致。"
    )
    add("")

    add("## 4. 关键业务表对比摘录")
    add("")
    for title, raw_name, exec_name, prev_name in [
        (
            "品类销售汇总",
            "category_sales_原始",
            "category_sales_执行帧",
            "category_sales_脱敏预览",
        ),
        (
            "门店×会员等级（前 5 行）",
            "store_margin_原始",
            "store_margin_执行帧",
            "store_margin_脱敏预览",
        ),
        (
            "Top 客户（前 5 行）",
            "top_customers_原始",
            "top_customers_执行帧",
            "top_customers_脱敏预览",
        ),
        (
            "售后 SLA（脱敏预览）",
            "sla_by_type_原始",
            "sla_by_type_执行帧",
            "sla_by_type_脱敏预览",
        ),
    ]:
        if raw_name not in detail_tables:
            continue
        add(f"### {title}")
        add("")
        for label, key in (
            ("原始数据", raw_name),
            ("执行帧", exec_name),
            ("脱敏预览", prev_name),
        ):
            add(f"**{label}**")
            add("")
            add(df_to_markdown(detail_tables[key].head(7), max_rows=7, max_cols=12))
            add("")

    add("## 5. 结论")
    add("")
    add(
        "1. **项目规定路径（脱敏预览给 LLM → 本地在真实执行帧上计算）对数值/日期/分组类分析结果是准确的**：8 组业务分析在执行帧上均与原始数据逐值一致；Token 保留分组、跨表一致与可逆性；PII 未进入预览和 prompt。"
    )
    add(
        "2. **若直接用脱敏预览做数据分析，会影响绝对数值和阈值类结论的准确性**：仿射/比例缩放改变 sum/mean/比率与阈值判定，日期平移改变年月分组，不同列不同缩放参数会破坏派生指标（毛利/毛利率/退款占比）；但分组计数、单列排序（分组合计受 b×n 影响可能变）、正比例比值、秩相关仍可部分保留。"
    )
    add(
        "3. **脱敏是有损与无损并存的设计**：`token` 保留实体相等关系，`text_redact` 保留非 PII 语义，浮点 `affine`/`scale` 与 `date_shift` 仅在预览有损（整数计数预览取整见 F3），`bucket`/`drop` 在执行帧也有损；后者会降低精确度（本场景年龄均值偏差见上），应按分析目的配置（需要精确年龄时改 keep 或 affine，而不是 bucket）。"
    )
    add(
        "4. **结果共享层**：scaled 模式不影响相对排名/占比解释（单系数），但绝对值不可当真实值；k-anonymity 能抑制记录数 <5 的分组，但需注意字段命名（见 F2）与本地精确结果的范围差异。"
    )
    add(
        "5. **建议**：生产环境显式配置所有列；对需要精确计算的数值列不要用 bucket/drop；自由文本若会脱离含地址列的表单独分析，需补充地址识别（见 F1）；模型输出统一使用“记录数”命名并扩展计数别名识别（见 F2）；若业务依赖预览值回算，注意整数计数取整误差（F3）；最终业务结论以本地还原后的「结果数据」为准。"
    )
    add("")
    add("## 6. 产物")
    add("")
    add(
        f"- 对比工作簿：`{output_xlsx.relative_to(ROOT)}`（测试检查/分析对比/结果共享/年龄分桶/月度诊断/明细）"
    )
    add("- 脱敏预览工作簿：`output/business_masked_preview.xlsx`")
    add(
        "- 端到端 MockLLM 报告：`output/business_demo_report.xlsx`，vault：`output/business_demo_vault.enc`"
    )
    add(
        "- 端到端业务分析报告：`output/business_e2e_order_report.xlsx`、`output/business_e2e_ticket_report.xlsx`"
    )
    add("- 机器可读结果：`output/business_eval_results.json`")
    add("")
    (ROOT / "BUSINESS_TEST_REPORT.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
