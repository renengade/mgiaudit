"""Cloud LLM clients.

Only an OpenAI-compatible chat-completions endpoint is required, so this works
with OpenAI, DeepSeek, Moonshot, Qwen/DashScope compatible mode, vLLM, Ollama,
etc.  `MockLLM` lets the whole pipeline run offline.
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


class BaseLLM:
    def chat(
        self, messages: list[dict[str, str]], temperature: float | None = None
    ) -> str:
        raise NotImplementedError

    def plan(self, system: str, user: str) -> str:
        return self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        )

    def interpret(self, system: str, user: str) -> str:
        return self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        )

    def direct(self, system: str, user: str) -> str:
        """Direct-result mode: the model returns JSON computed on masked data."""
        return self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}]
        )


class OpenAICompatLLM(BaseLLM):
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        temperature: float = 0.2,
        timeout: float = 120.0,
    ):
        if not api_key:
            raise LLMError("缺少 API key")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout

    def chat(
        self, messages: list[dict[str, str]], temperature: float | None = None
    ) -> str:
        url = self.base_url
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "datamask/0.3",
        }

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    url, data=body, headers=headers, method="POST"
                )
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.loads(response.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:1000]
                last_error = LLMError(f"HTTP {exc.code}: {detail}")
                if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise last_error from exc
            except Exception as exc:
                last_error = LLMError(f"调用失败：{exc}")
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise last_error from exc

        raise last_error or LLMError("未知错误")


MOCK_CODE = """\
text_cols = [
    c for c in df.columns
    if not pd.api.types.is_numeric_dtype(df[c])
    and not pd.api.types.is_datetime64_any_dtype(df[c])
]
num_cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
if text_cols and num_cols:
    text_cols = sorted(text_cols, key=lambda c: df[c].nunique())
    key = text_cols[0]
    val = num_cols[0]
    result = (
        df.groupby(key, as_index=False)
          .agg(记录数=(key, "count"), 合计=(val, "sum"))
          .sort_values("合计", ascending=False)
          .head(int(params.get("top_n", 10)))
    )
else:
    result = (
        df.describe(include="all").T.reset_index()
          .rename(columns={"index": "字段"})
    )
"""

MOCK_NARRATIVE = """\
1. 已按低基数分类维度和数值维度完成汇总，结果表按合计值降序排列。
2. 各类别之间的规模差异和长尾分布可以直接从结果表观察。
3. 建议对头部类别和尾部类别分别下钻，并检查缺失值与异常值。
（注：以上结论基于本地计算后按比例缩放的结果；精确数值见“结果数据”工作表。）\
"""

_DIRECT_PAYLOAD_RE = re.compile(
    r'<DATA_[0-9a-f]+ label="masked_rows">\s*(\{.*?\})\s*</DATA_[0-9a-f]+>',
    re.DOTALL,
)


def _direct_number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _mock_direct_json(user: str) -> str:
    """Build a deterministic direct-mode JSON result from the masked payload."""
    match = _DIRECT_PAYLOAD_RE.search(user or "")
    payload: dict | None = None
    if match:
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = None
    if not payload:
        return json.dumps(
            {
                "narrative": "未收到可解析的脱敏行数据，无法直接汇总。",
                "columns": [],
                "rows": [],
            },
            ensure_ascii=False,
        )

    raw_columns = payload.get("columns") or []
    raw_rows = payload.get("rows") or []
    names: list[str] = []
    kinds: list[str] = []
    for item in raw_columns:
        if isinstance(item, dict):
            names.append(str(item.get("name", "")))
            kinds.append(str(item.get("kind", "")))
    rows = [list(row) for row in raw_rows if isinstance(row, (list, tuple))]
    if not names or not rows:
        return json.dumps(
            {
                "narrative": "工作表没有可用行数据。",
                "columns": [],
                "rows": [],
            },
            ensure_ascii=False,
        )

    def _col_values(index: int) -> list[object]:
        return [row[index] if index < len(row) else None for row in rows]

    def _unique_count(values: list[object]) -> int:
        return len(
            {
                json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
                for value in values
            }
        )

    # Prefer low-cardinality token/category columns as the group key.
    group_index: int | None = None
    candidates: list[tuple[int, int]] = []
    for index, (name, kind) in enumerate(zip(names, kinds)):
        if kind in {"token", "bucket"}:
            count = _unique_count(_col_values(index))
            if 1 <= count <= 60:
                candidates.append((count, index))
    if not candidates:
        for index, (name, kind) in enumerate(zip(names, kinds)):
            if kind in {"keep", "text_redact", "date_shift"}:
                count = _unique_count(_col_values(index))
                if 1 <= count <= 60:
                    candidates.append((count, index))
    if candidates:
        candidates.sort()
        group_index = candidates[0][1]

    # First masked numeric column is the sum metric.
    value_index: int | None = None
    for index, kind in enumerate(kinds):
        if kind not in {"affine", "scale"}:
            continue
        if any(_direct_number(value) is not None for value in _col_values(index)):
            value_index = index
            break

    grouped: dict[str, dict[str, object]] = {}
    for row in rows:
        key_value = (
            row[group_index]
            if group_index is not None and group_index < len(row)
            else "全部"
        )
        key_id = json.dumps(key_value, ensure_ascii=False, sort_keys=True, default=str)
        entry = grouped.get(key_id)
        if entry is None:
            entry = {"key": key_value, "sum": 0.0, "has_sum": False, "count": 0}
            grouped[key_id] = entry
        if value_index is not None:
            number = _direct_number(
                row[value_index] if value_index < len(row) else None
            )
            if number is not None:
                entry["sum"] = float(entry["sum"]) + number  # type: ignore[arg-type]
                entry["has_sum"] = True
                entry["count"] = int(entry["count"]) + 1
        else:
            entry["count"] = int(entry["count"]) + 1

    grouped_rows = list(grouped.values())
    if value_index is not None:
        grouped_rows.sort(
            key=lambda item: (
                -(float(item["sum"]) if item["has_sum"] else float("-inf")),
                str(item["key"]),
            )
        )
    else:
        grouped_rows.sort(key=lambda item: str(item["key"]))
    grouped_rows = grouped_rows[:20]

    group_name = names[group_index] if group_index is not None else "分组"
    meta_columns: list[dict[str, object]] = [
        {
            "name": group_name,
            "source": names[group_index] if group_index is not None else None,
            "agg": "none",
        }
    ]
    result_rows: list[list[object]] = []
    if value_index is not None:
        value_name = names[value_index]
        meta_columns.append(
            {
                "name": f"{value_name}_合计",
                "source": value_name,
                "agg": "sum",
                "count_column": "记录数",
            }
        )
    meta_columns.append({"name": "记录数", "source": None, "agg": "count"})
    for item in grouped_rows:
        row_values: list[object] = [item["key"]]
        if value_index is not None:
            row_values.append(round(float(item["sum"]), 6) if item["has_sum"] else None)
        row_values.append(int(item["count"]))
        result_rows.append(row_values)

    top_key = result_rows[0][0] if result_rows else None
    top_note = f"首位分组 {top_key} 的汇总最高。" if isinstance(top_key, str) else ""
    metric_text = f" {names[value_index]}_合计" if value_index is not None else ""
    narrative = (
        f"已基于全部脱敏行数据直接汇总 {len(result_rows)} 组：按 {group_name} 统计"
        f"{metric_text} 与记录数。{top_note}"
        "数值为脱敏域直接计算结果，将由本地按 vault 规则还原，精确值请以“结果数据”表为准。"
    )
    return json.dumps(
        {"narrative": narrative, "columns": meta_columns, "rows": result_rows},
        ensure_ascii=False,
    )


class MockLLM(BaseLLM):
    """Deterministic offline model used for demos and tests."""

    def plan(self, system: str, user: str) -> str:
        return "先做通用分组汇总，并在本地执行。\n\n```python\n" + MOCK_CODE + "```\n"

    def interpret(self, system: str, user: str) -> str:
        return MOCK_NARRATIVE

    def direct(self, system: str, user: str) -> str:
        return _mock_direct_json(user)


def build_llm(cfg: dict, mock: bool = False) -> BaseLLM:
    llm_cfg = cfg.get("llm", {}) or {}
    if mock:
        return MockLLM()

    import os

    key_env = llm_cfg.get("api_key_env", "OPENAI_API_KEY")
    api_key = os.environ.get(key_env, "")
    if not api_key:
        if bool(llm_cfg.get("allow_mock_fallback", False)):
            print(f"[warn] 未找到环境变量 {key_env}，回退到离线 MockLLM。")
            return MockLLM()
        raise LLMError(
            f"未找到环境变量 {key_env}。请设置 API key，或使用 --mock 显式离线运行；"
            "如果确实需要自动回退，请在 config.yaml 设置 llm.allow_mock_fallback: true。"
        )

    return OpenAICompatLLM(
        base_url=llm_cfg.get("base_url", "https://api.openai.com/v1"),
        api_key=api_key,
        model=llm_cfg.get("model", "gpt-4o-mini"),
        temperature=float(llm_cfg.get("temperature", 0.2)),
        timeout=float(llm_cfg.get("timeout", 120)),
    )
