"""Generate deterministic synthetic workbooks used by the consistency tests.

Usage:
    python tests/generate_test_data.py [--out-dir tests/data]
    datamask sample  # unrelated: demo workbook
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"


def generate_data(out_dir: str | Path = DATA_DIR) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(20261218)
    paths: dict[str, Path] = {}

    # 1) 销售订单
    n = 320
    names = [f"客户{i:02d}" for i in range(1, 61)]
    regions = ["华东", "华北", "华南", "西南", "华中"]
    categories = ["手机", "电脑", "配件", "家电"]
    start = pd.Timestamp("2026-01-01")
    dates = start + pd.to_timedelta(rng.integers(0, 365, size=n), unit="D")
    qty = rng.integers(1, 21, size=n)
    price = np.round(rng.uniform(80, 4500, size=n), 2)
    sales = np.round(qty * price, 2)
    cost = np.round(sales * rng.uniform(0.52, 0.82, size=n), 2)
    notes = [
        f"请联系 1380013{i % 10000:04d} 或 user{i % 7}@example.com"
        if i % 17 == 0
        else "正常"
        for i in range(n)
    ]
    sales_df = pd.DataFrame(
        {
            "订单号": [f"SO2026{i:05d}" for i in range(1, n + 1)],
            "客户姓名": rng.choice(names, size=n),
            "手机号": [f"138{i:08d}" for i in rng.integers(0, 10**8, size=n)],
            "地区": rng.choice(regions, size=n, p=[0.32, 0.22, 0.2, 0.14, 0.12]),
            "下单日期": dates,
            "产品类别": rng.choice(categories, size=n, p=[0.3, 0.25, 0.25, 0.2]),
            "销售数量": qty,
            "单价": price,
            "销售额": sales,
            "成本": cost,
            "备注": notes,
        }
    )
    sales_path = out / "销售订单.xlsx"
    with pd.ExcelWriter(sales_path, engine="openpyxl") as writer:
        sales_df.to_excel(writer, sheet_name="销售订单", index=False)
    paths["销售订单"] = sales_path

    # 2) 成本分析表
    n2 = 240
    products = [f"产品{i:02d}" for i in range(1, 21)]
    suppliers = ["供应商A", "供应商B", "供应商C", "供应商D", "供应商E"]
    months = pd.date_range("2026-01-01", periods=12, freq="MS")
    rows2 = []
    for i in range(n2):
        m = months[i % 12]
        prod = products[i % 20]
        qty2 = int(rng.integers(50, 800))
        material = round(qty2 * rng.uniform(20, 120), 2)
        labor = round(qty2 * rng.uniform(5, 35), 2)
        overhead = round(qty2 * rng.uniform(3, 20), 2)
        total = round(material + labor + overhead, 2)
        rows2.append(
            {
                "月份": m,
                "产品编码": f"P{i % 20 + 1:03d}",
                "产品名称": prod,
                "供应商": suppliers[i % len(suppliers)],
                "产量": qty2,
                "材料成本": material,
                "人工成本": labor,
                "制造费用": overhead,
                "总成本": total,
                "单位成本": round(total / qty2, 4),
                "备注": "月度成本核算" if i % 19 else "复核：联系 cost@example.com",
            }
        )
    cost_df = pd.DataFrame(rows2)
    cost_path = out / "成本分析表.xlsx"
    with pd.ExcelWriter(cost_path, engine="openpyxl") as writer:
        cost_df.to_excel(writer, sheet_name="成本分析", index=False)
    paths["成本分析表"] = cost_path

    # 3) 费用报销表
    n3 = 280
    depts = ["销售部", "研发部", "财务部", "行政部", "市场部"]
    types = ["差旅费", "招待费", "办公费", "交通费", "培训费"]
    statuses = ["已通过", "待审批", "已驳回"]
    dates3 = start + pd.to_timedelta(rng.integers(0, 365, size=n3), unit="D")
    amounts = np.round(rng.lognormal(mean=7.2, sigma=0.65, size=n3), 2)
    rows3 = []
    for i in range(n3):
        rows3.append(
            {
                "报销单号": f"BX2026{i:05d}",
                "员工姓名": f"员工{i % 45 + 1:02d}",
                "手机号": f"139{i:08d}",
                "部门": rng.choice(depts, p=[0.28, 0.25, 0.15, 0.17, 0.15]),
                "提交日期": dates3[i],
                "费用类型": rng.choice(types, p=[0.3, 0.2, 0.18, 0.2, 0.12]),
                "报销金额": amounts[i],
                "发票号": f"FP{i:08d}",
                "审批状态": rng.choice(statuses, p=[0.72, 0.18, 0.10]),
                "审批人": f"经理{i % 9 + 1}",
                "备注": "正常" if i % 23 else "发票邮箱 invoice@example.com",
            }
        )
    expense_df = pd.DataFrame(rows3)
    expense_path = out / "费用报销表.xlsx"
    with pd.ExcelWriter(expense_path, engine="openpyxl") as writer:
        expense_df.to_excel(writer, sheet_name="费用报销", index=False)
    paths["费用报销表"] = expense_path

    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 datamask 一致性测试数据")
    parser.add_argument("--out-dir", default=str(DATA_DIR))
    args = parser.parse_args(argv)
    paths = generate_data(args.out_dir)
    for name, path in paths.items():
        print(f"[ok] {name}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
