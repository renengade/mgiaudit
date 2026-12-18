"""Cloud LLM clients.

Only an OpenAI-compatible chat-completions endpoint is required, so this works
with OpenAI, DeepSeek, Moonshot, Qwen/DashScope compatible mode, vLLM, Ollama,
etc.  `MockLLM` lets the whole pipeline run offline.
"""

from __future__ import annotations

import json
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


class MockLLM(BaseLLM):
    """Deterministic offline model used for demos and tests."""

    def plan(self, system: str, user: str) -> str:
        return "先做通用分组汇总，并在本地执行。\n\n```python\n" + MOCK_CODE + "```\n"

    def interpret(self, system: str, user: str) -> str:
        return MOCK_NARRATIVE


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
