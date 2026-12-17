"""Generate a generic, synthetic multi-sheet workbook for demos and tests.

All values are synthetic. The workbook intentionally contains direct
identifiers (names, phone numbers, ID numbers), categories, dates, numeric
columns and free text, so the masking strategies can be exercised end to end.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SURNAMES = list("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜")
GIVEN = list("伟芳娜敏静丽强磊军洋勇艳杰娟涛明超秀兰霞平刚桂英华玉萍红")
CATEGORIES = ["甲", "乙", "丙", "丁"]
ADDRESSES = [
    "北京市朝阳区示例路12号",
    "上海市浦东新区示例路34号",
    "广州市天河区示例路56号",
    "成都市武侯区示例路78号",
    "杭州市西湖区示例路90号",
]

ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
ID_CHECK = "10X98765432"


def _cn_id(rng: random.Random) -> str:
    body = (
        "110101"
        + f"{rng.randint(1965, 2002):04d}"
        + f"{rng.randint(1, 12):02d}"
        + f"{rng.randint(1, 28):02d}"
        + f"{rng.randint(0, 999):03d}"
    )
    total = sum(int(ch) * w for ch, w in zip(body, ID_WEIGHTS))
    return body + ID_CHECK[total % 11]


def _phone(rng: random.Random) -> str:
    return (
        "1"
        + rng.choice("3456789")
        + "".join(rng.choice("0123456789") for _ in range(9))
    )


def _name(rng: random.Random) -> str:
    return rng.choice(SURNAMES) + "".join(
        rng.choice(GIVEN) for _ in range(rng.choice([1, 2]))
    )


def _entity_pool(rng: random.Random, size: int = 60) -> list[dict[str, str]]:
    pool = []
    for _ in range(size):
        pool.append(
            {
                "姓名": _name(rng),
                "手机号": _phone(rng),
                "证件号": _cn_id(rng),
                "地址": rng.choice(ADDRESSES),
            }
        )
    return pool


def _sheet_rows(
    rng: random.Random,
    pool: list[dict[str, str]],
    n: int,
    start: date,
) -> pd.DataFrame:
    rows = []
    for i in range(n):
        # Cycle through the pool so the same entities recur across sheets;
        # this makes cross-sheet token consistency observable.
        entity = pool[i % len(pool)]
        value_a = round(min(rng.lognormvariate(8.6, 0.55), 60_000), 2)
        value_b = round(rng.uniform(100, 20_000), 2)
        note = "无"
        if rng.random() < 0.2:
            note = f"请联系 {_phone(rng)} 或 user{i % 5}@example.com"
        rows.append(
            {
                "姓名": entity["姓名"],
                "手机号": entity["手机号"],
                "证件号": entity["证件号"],
                "地址": entity["地址"],
                "类别": rng.choice(CATEGORIES),
                "日期": start + timedelta(days=rng.randint(0, 364)),
                "数值A": value_a,
                "数值B": value_b,
                "数量": rng.randint(1, 50),
                "比率": round(rng.uniform(0.6, 1.0), 4),
                "备注": note,
            }
        )
    return pd.DataFrame(rows)


def main(out: str | Path = "data/demo.xlsx", n: int = 180, seed: int = 42) -> Path:
    rng = random.Random(seed)
    pool = _entity_pool(rng)
    start = date(2024, 1, 1)

    df_a = _sheet_rows(rng, pool, n, start)
    df_b = _sheet_rows(rng, pool, max(60, n - 30), start)

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        df_a.to_excel(writer, sheet_name="明细A", index=False)
        df_b.to_excel(writer, sheet_name="明细B", index=False)

    wb = load_workbook(out)
    widths = {
        "姓名": 12,
        "手机号": 15,
        "证件号": 21,
        "地址": 28,
        "类别": 9,
        "日期": 13,
        "数值A": 12,
        "数值B": 12,
        "数量": 9,
        "比率": 10,
        "备注": 46,
    }
    header_fill = PatternFill("solid", fgColor="2F5597")
    for sheet_name, df in (("明细A", df_a), ("明细B", df_b)):
        ws = wb[sheet_name]
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.freeze_panes = "A2"
        for idx, col in enumerate(df.columns, start=1):
            ws.column_dimensions[get_column_letter(idx)].width = widths.get(col, 14)
        for idx, col in enumerate(df.columns, start=1):
            if col in {"数值A", "数值B"}:
                for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):
                    for cell in row:
                        cell.number_format = "#,##0.00"
            elif col == "比率":
                for row in ws.iter_rows(min_row=2, min_col=idx, max_col=idx):
                    for cell in row:
                        cell.number_format = "0.00%"
    wb.save(out)
    return out


if __name__ == "__main__":
    path = main()
    print(f"已生成：{path}")
