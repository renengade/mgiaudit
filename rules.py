"""本地业务规则示例。

云端 LLM 只能看到这里的函数签名和文档字符串，真实实现与参数值都留在本地。
如果规则本身也是商业机密，请把文档字符串写得模糊一些，或把阈值放进
config.yaml 的 params 里，由本地执行时注入。
"""

from __future__ import annotations

import pandas as pd


def weighted_sum(a, b, weight: float):
    """按权重合并两个数值列：weight*a + (1-weight)*b。"""
    return a * weight + b * (1 - weight)


def add_flag(
    df: pd.DataFrame,
    column: str,
    threshold: float,
    out_col: str = "标记",
) -> pd.DataFrame:
    """返回新增 0/1 标记列的 DataFrame：column >= threshold 记为 1。"""
    out = df.copy()
    out[out_col] = (out[column] >= threshold).astype(int)
    return out


def bucketize(series: pd.Series, bins: list[float], labels: list[str] | None = None):
    """按给定分箱把数值列转换为区间标签。"""
    return pd.cut(series, bins=bins, labels=labels, right=False)
