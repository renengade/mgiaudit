"""Trusted worker that executes LLM code inside a separate sandbox process.

It is started by :mod:`executor` and receives exactly one pickle payload on
stdin.  The payload contains the dataframe, business parameters, rule functions
and the generated code.  Only a framed JSON response is written to stdout;
anything the generated code prints is captured into the response logs.

This file intentionally imports only the standard library plus pandas/numpy so
it can run with ``python -I`` from a read-only mount.
"""

from __future__ import annotations

import base64
import builtins
import json
import math
import os
import pickle
import re

try:
    import resource
except ImportError:  # Windows
    resource = None  # type: ignore[assignment]
import statistics
import sys
import tempfile
import traceback
import types
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

RESULT_MAGIC = b"DMKRES2\n"
ALLOWED_IMPORTS = {"pandas", "numpy", "math", "json", "datetime", "statistics", "re"}

_SAFE_BUILTIN_NAMES = [
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "int",
    "isinstance",
    "issubclass",
    "len",
    "list",
    "map",
    "max",
    "min",
    "pow",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
    "Exception",
    "ValueError",
    "TypeError",
    "KeyError",
    "IndexError",
    "ZeroDivisionError",
    "ArithmeticError",
    "RuntimeError",
    "StopIteration",
    "AttributeError",
    "OSError",
]


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = (name or "").split(".")[0]
    if level or root not in ALLOWED_IMPORTS:
        raise ImportError(f"禁止导入模块：{name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


SAFE_BUILTINS = {
    n: getattr(builtins, n) for n in _SAFE_BUILTIN_NAMES if hasattr(builtins, n)
}
SAFE_BUILTINS["__import__"] = _safe_import


def _set_limit(kind: int, soft: int, hard: int | None = None) -> None:
    if resource is None:
        return
    try:
        resource.setrlimit(kind, (soft, soft if hard is None else hard))
    except (OSError, ValueError):
        pass


def _apply_limits(timeout: float, max_memory_mb: int) -> None:
    if resource is None:
        return
    cpu = max(1, int(timeout))
    _set_limit(resource.RLIMIT_CPU, cpu, cpu + 2)
    memory = max(256, int(max_memory_mb)) * 1024 * 1024
    _set_limit(resource.RLIMIT_AS, memory)
    # No regular-file writes from generated code; stdout is a pipe.
    _set_limit(resource.RLIMIT_FSIZE, 0)
    _set_limit(resource.RLIMIT_CORE, 0)
    _set_limit(resource.RLIMIT_NOFILE, 64)
    _set_limit(resource.RLIMIT_NPROC, 64)


def _unshare_network() -> bool:
    """Best-effort network namespace when bwrap is not available."""
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        # CLONE_NEWNET = 0x40000000
        return libc.unshare(0x40000000) == 0
    except Exception:  # noqa: BLE001
        return False


def _load_rules(payload: dict[str, Any]) -> dict[str, Any]:
    for name, source in (payload.get("rules_sources") or {}).items():
        if name in {"__main__", "executor_worker"}:
            continue
        module = types.ModuleType(name)
        module.__file__ = f"<{name}>"
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return pickle.loads(payload["rules_pickle"])


def _coerce_result(result: Any) -> Any:
    if isinstance(result, np.generic):
        result = result.item()
    if (
        isinstance(
            result,
            (pd.DataFrame, pd.Series, dict, list, tuple, int, float, bool, str),
        )
        or result is None
    ):
        return result
    return str(result)


def _encode_value(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, pd.DataFrame):
        return {
            "__type__": "dataframe",
            "columns": [_encode_value(col) for col in value.columns],
            "dtypes": [str(dtype) for dtype in value.dtypes],
            "data": [
                [_encode_value(cell) for cell in row]
                for row in value.itertuples(index=False, name=None)
            ],
        }
    if isinstance(value, pd.Series):
        return {
            "__type__": "series",
            "name": _encode_value(value.name),
            "dtype": str(value.dtype),
            "data": [_encode_value(cell) for cell in value.tolist()],
        }
    if isinstance(value, pd.Timestamp):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, datetime):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"__type__": "date", "value": value.isoformat()}
    if isinstance(value, np.generic):
        return _encode_value(value.item())
    if isinstance(value, np.ndarray):
        return {
            "__type__": "ndarray",
            "dtype": str(value.dtype),
            "data": _encode_value(value.tolist()),
        }
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return {"__type__": "float", "value": "nan"}
        if math.isinf(value):
            return {"__type__": "float", "value": "inf" if value > 0 else "-inf"}
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return {"__type__": "bytes", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return {
            "__type__": "tuple" if isinstance(value, tuple) else "list",
            "items": [_encode_value(item) for item in value],
        }
    if isinstance(value, dict):
        return {
            "__type__": "dict",
            "items": [
                [_encode_value(key), _encode_value(item)] for key, item in value.items()
            ],
        }
    return str(value)


def _emit(response: dict[str, Any], stream: int) -> None:
    try:
        payload = _encode_value(response)
        blob = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except Exception:  # noqa: BLE001 - result may not be serialisable
        fallback = {
            "ok": response.get("ok", False),
            "error": response.get("error", "结果无法序列化"),
            "result": str(response.get("result")),
            "logs": response.get("logs", ""),
        }
        blob = json.dumps(_encode_value(fallback), ensure_ascii=False).encode("utf-8")
    os.write(stream, RESULT_MAGIC + blob)


def main() -> int:
    real_stdout = os.dup(1)
    # Anything that somehow writes to stdout must not corrupt the result frame.
    os.dup2(2, 1)
    scratch = (
        os.environ.get("TMPDIR")
        or os.environ.get("TEMP")
        or os.environ.get("TMP")
        or tempfile.gettempdir()
    )
    try:
        os.chdir(scratch)
    except OSError:
        pass

    try:
        payload = pickle.loads(sys.stdin.buffer.read())
        rules = _load_rules(payload)
    except BaseException as exc:  # noqa: BLE001
        _emit(
            {
                "ok": False,
                "error": f"沙箱初始化失败：{type(exc).__name__}: {exc}",
                "logs": "",
            },
            real_stdout,
        )
        return 1

    _apply_limits(float(payload["timeout"]), int(payload["max_memory_mb"]))
    _unshare_network()

    logs: list[str] = []

    def _print(*args, **kwargs):
        logs.append(" ".join(str(a) for a in args))

    namespace: dict[str, Any] = {
        "__builtins__": dict(SAFE_BUILTINS),
        "df": payload["df"],
        "pd": pd,
        "np": np,
        "params": dict(payload["params"]),
        "rules": dict(rules),
        "math": math,
        "json": json,
        "re": re,
        "statistics": statistics,
        "datetime": datetime,
        "timedelta": timedelta,
        "print": _print,
        "result": None,
    }

    try:
        exec(compile(payload["code"], "<llm-code>", "exec"), namespace)  # noqa: S102
    except BaseException as exc:  # noqa: BLE001 - report all failures
        tb = traceback.format_exc(limit=4)
        _emit(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}\n{tb}",
                "logs": "\n".join(logs),
            },
            real_stdout,
        )
        return 1

    result = namespace.get("result")
    if result is None:
        _emit(
            {
                "ok": False,
                "error": "代码没有把最终结果赋给变量 result",
                "logs": "\n".join(logs),
            },
            real_stdout,
        )
        return 1

    _emit(
        {
            "ok": True,
            "result": _coerce_result(result),
            "logs": "\n".join(logs),
        },
        real_stdout,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
