"""A deliberately restricted local executor for LLM-generated pandas code.

Security model
--------------
The LLM is untrusted: its output can be influenced by prompt injection from cell
values.  The executor therefore runs generated code in a **separate process**
with, when available, a bubblewrap sandbox:

* no network namespace (``--unshare-net``);
* the project directory / workbook / vault / keys are masked;
* a read-only root filesystem and an empty writable ``/tmp``;
* resource limits (CPU, address space, file size, file descriptors);
* the Python process runs with ``-I`` (isolated mode).

AST validation and literal linting still run in the parent as defence in depth.
If ``bubblewrap`` is unavailable the executor fails closed for ``auto`` and
``bwrap``; use ``sandbox="none"`` only for explicit local debugging.

Performance note: every run pickles the full dataframe over a pipe (protocol 5).
For very large frames, pickle's out-of-band buffers (``buffer_callback`` +
``pickle.loads(buf, buffers=...)``) can avoid intermediate copies; the pipe
transport is kept simple here because the sandbox has no shared filesystem.

This is still not a formally secure sandbox.  For regulated data, also use a
container/VM with seccomp, read-only mounts and no network.
"""

from __future__ import annotations

import ast
import base64
import builtins
import json
import math
import os
import pickle
import re
import shutil
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mgiaudit import sandbox_client
from mgiaudit.wincompat import kill_process_tree, popen_session_kwargs

RESULT_MAGIC = b"DMKRES2\n"


class CodeRejected(RuntimeError):
    pass


ALLOWED_IMPORTS = {"pandas", "numpy", "math", "json", "datetime", "statistics", "re"}

BANNED_NAMES = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "input",
    "globals",
    "locals",
    "vars",
    "dir",
    "help",
    "breakpoint",
    "memoryview",
    "getattr",
    "setattr",
    "delattr",
    "hasattr",
    "super",
    "object",
    "type",
    # modules that are never needed by analysis code
    "os",
    "sys",
    "subprocess",
    "socket",
    "ctypes",
    "cffi",
    "pickle",
    "marshal",
    "shelve",
    "importlib",
    "inspect",
    "pathlib",
    "shutil",
    "tempfile",
    "builtins",
}

BANNED_ATTRS = {
    # filesystem / process / network
    "system",
    "popen",
    "spawn",
    "spawnl",
    "spawnv",
    "fork",
    "kill",
    "remove",
    "unlink",
    "rmdir",
    "mkdir",
    "makedirs",
    "chmod",
    "chown",
    "connect",
    "urlopen",
    "request",
    "socket",
    "send",
    "sendall",
    "read_text",
    "write_text",
    "read_bytes",
    "write_bytes",
    # numpy ctypes / raw memory escape hatches
    "ctypeslib",
    "ctypes",
    "cffi",
    "load_library",
    "dlsym",
    "dlopen",
    "dump",
    "tofile",
    "fromfile",
    "frombuffer",
    "fromregex",
    "genfromtxt",
    "memmap",
    "open_memmap",
    "read_array",
    "write_array",
    "npyio",
    "DataSource",
    "getbuffer",
    "buffer_info",
    "distutils",
    # module objects accidentally reachable through library namespaces
    "os",
    "sys",
    "subprocess",
    "shutil",
    "pathlib",
    "importlib",
    "builtins",
    "open",
    "read",
    "write",
    "listdir",
    "scandir",
    "walk",
    "environ",
    "getenv",
    "readlink",
    "symlink",
    # pandas / numpy IO
    "to_csv",
    "to_excel",
    "to_pickle",
    "to_json",
    "to_sql",
    "to_parquet",
    "to_feather",
    "to_hdf",
    "to_stata",
    "to_clipboard",
    "to_html",
    "read_csv",
    "read_excel",
    "read_pickle",
    "read_json",
    "read_sql",
    "read_parquet",
    "read_feather",
    "read_hdf",
    "read_html",
    "save",
    "savez",
    "savez_compressed",
    "savetxt",
    "load",
    "loadtxt",
    "ExcelWriter",
    "ExcelFile",
    "HDFStore",
    "io",
    "to_xml",
    "to_orc",
    "to_gbq",
    "to_latex",
    "to_markdown",
    "read_xml",
    "read_orc",
    "read_clipboard",
    "read_fwf",
    "read_table",
    "read_sas",
    "read_spss",
    "read_stata",
    "read_gbq",
}

# Methods that only transform in memory and are safe to call.
SAFE_TO_METHODS = {
    "to_dict",
    "to_numpy",
    "to_list",
    "to_datetime",
    "to_numeric",
    "to_timedelta",
    "to_period",
    "to_timestamp",
    "to_frame",
    "to_string",
    "to_series",
    "to_records",
    "to_pydatetime",
    "to_flat_index",
}

# Numeric literals that are structural/metadata rather than business rules.
ALLOWED_LITERALS = {
    0,
    1,
    2,
    3,
    4,
    5,
    10,
    100,
    -1,
    # common structural quantiles / rounding arguments
    0.25,
    0.75,
    0.9,
    0.95,
    0.99,
}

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

SAFE_BUILTINS = {
    n: getattr(builtins, n) for n in _SAFE_BUILTIN_NAMES if hasattr(builtins, n)
}


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    """Allow only whitelisted modules for normal `import x` statements."""
    root = (name or "").split(".")[0]
    if level or root not in ALLOWED_IMPORTS:
        raise ImportError(f"禁止导入模块：{name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


SAFE_BUILTINS["__import__"] = _safe_import


class _Validator(ast.NodeVisitor):
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".")[0]
            if root not in ALLOWED_IMPORTS:
                raise CodeRejected(f"禁止导入模块：{alias.name}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not node.module:
            raise CodeRejected("禁止相对导入")
        root = node.module.split(".")[0]
        if root not in ALLOWED_IMPORTS:
            raise CodeRejected(f"禁止导入模块：{node.module}")
        if any(alias.name == "*" for alias in node.names):
            raise CodeRejected("禁止 import *")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id.startswith("__") or node.id in BANNED_NAMES:
            raise CodeRejected(f"禁止使用名称：{node.id}")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        attr = node.attr
        if attr.startswith("__") or attr in BANNED_ATTRS:
            raise CodeRejected(f"禁止访问属性：{attr}")
        if attr.startswith("read_"):
            raise CodeRejected(f"禁止读取外部数据：{attr}")
        if attr.startswith("to_") and attr not in SAFE_TO_METHODS:
            raise CodeRejected(f"禁止写出数据：{attr}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        # Calling an object fetched by subscript (e.g. libc["system"](...)) is a
        # classic way around attribute denylists.  The only subscript-call the
        # analysis API needs is rules["function"](...).
        if isinstance(node.func, ast.Subscript):
            base = node.func.value
            if not (isinstance(base, ast.Name) and base.id == "rules"):
                raise CodeRejected("禁止调用下标取得的可调用对象")
        self.generic_visit(node)


STRUCTURAL_CALLS = {
    "head",
    "tail",
    "nlargest",
    "nsmallest",
    "quantile",
    "qcut",
    "cut",
    "round",
    "sample",
    "timedelta",
    "Timedelta",
    "Timestamp",
    "date_range",
    "sort_values",
    "rank",
    "clip",
    "fillna",
    "dropna",
    "reindex",
    "resample",
    "rolling",
    "shift",
    "diff",
    "pct_change",
}

DATE_STRING_RE = re.compile(
    r"^\d{4}(?:[-/]\d{1,2}){0,2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$"
)
BIG_NUM_STRING_RE = re.compile(r"^\d{4,}(?:\.\d+)?$")
EXPR_NUM_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
EXPR_DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}(?:[-/]\d{1,2})?")


def _looks_like_business_string(value: str) -> bool:
    text = value.strip()
    return bool(DATE_STRING_RE.fullmatch(text) or BIG_NUM_STRING_RE.fullmatch(text))


class _LiteralLinter(ast.NodeVisitor):
    def __init__(self) -> None:
        self.warnings: list[str] = []

    @staticmethod
    def _call_name(node: ast.Call) -> str:
        if isinstance(node.func, ast.Attribute):
            return node.func.attr
        if isinstance(node.func, ast.Name):
            return node.func.id
        return ""

    def visit_Call(self, node: ast.Call) -> None:
        name = self._call_name(node)
        structural = name in STRUCTURAL_CALLS
        if name in {"eval", "query"}:
            # pandas eval/query put thresholds and dates in string arguments;
            # lint those too, otherwise strict_literals can be bypassed.
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    self._lint_expression(arg.value, getattr(arg, "lineno", "?"))
        if not structural:
            self.generic_visit(node)
            return
        # Structural calls may take literal arguments (head(20), qcut(..., 12),
        # Timedelta(days=7)) — but only the *direct* constant arguments are
        # exempt; business literals nested inside expressions must still be
        # reported (quantile(0.9 * x) is not a structural constant).
        for arg in (*node.args, *(kw.value for kw in node.keywords)):
            if isinstance(arg, ast.Constant):
                continue
            self.visit(arg)

    def _lint_expression(self, expression: str, lineno: object) -> None:
        if EXPR_DATE_RE.search(expression):
            self.warnings.append(
                f"第 {lineno} 行 query/eval 表达式含日期常量；请改用 params[...]"
            )
        for match in EXPR_NUM_RE.finditer(expression):
            value = float(match.group(1))
            if value not in ALLOWED_LITERALS:
                self.warnings.append(
                    f"第 {lineno} 行 query/eval 表达式含数值 {match.group(1)}；"
                    "请改用 params[...] 或相对表达"
                )

    def visit_Subscript(self, node: ast.Subscript) -> None:
        # A bare string key such as df["2024"] is a column name, not a
        # business threshold; still lint strings inside comparisons/slices.
        self.visit(node.value)
        if isinstance(node.slice, ast.Constant):
            # Bare string keys are column names and bare numeric keys are row
            # positions; neither is a business threshold.
            return
        self.visit(node.slice)

    def visit_Constant(self, node: ast.Constant) -> None:
        value = node.value
        if isinstance(value, bool):
            return
        lineno = getattr(node, "lineno", "?")
        if isinstance(value, (int, float)):
            if value not in ALLOWED_LITERALS:
                self.warnings.append(
                    f"第 {lineno} 行硬编码数值 {value!r}；"
                    "业务阈值/费率请改用 params[...]"
                )
        elif isinstance(value, str) and _looks_like_business_string(value):
            self.warnings.append(
                f"第 {lineno} 行检测到字符串日期/大数常量 {value!r}；"
                "请改用 params[...] 或列内相对表达"
            )


def lint_literals(tree: ast.AST) -> list[str]:
    linter = _LiteralLinter()
    linter.visit(tree)
    return linter.warnings


# ---------------------------------------------------------------------------
# Payload / worker
# ---------------------------------------------------------------------------


def _module_sources(rules: dict[str, Any], rules_source: str | None) -> dict[str, str]:
    """Return source code for the modules that own the rule functions.

    Passing source (rather than letting the sandbox read the project directory)
    keeps proprietary rules out of the sandbox filesystem while still making
    the functions importable for unpickling.
    """
    if not rules:
        return {}

    if rules_source:
        try:
            source = Path(rules_source).read_text(encoding="utf-8")
        except OSError:
            source = ""
        if source:
            return {
                getattr(fn, "__module__", "biz_rules"): source for fn in rules.values()
            }

    sources: dict[str, str] = {}
    for fn in rules.values():
        modname = getattr(fn, "__module__", None)
        if not modname or modname in sources:
            continue
        mod = sys.modules.get(modname)
        path = getattr(mod, "__file__", None)
        if path and Path(path).exists():
            try:
                sources[modname] = Path(path).read_text(encoding="utf-8")
            except OSError:
                continue
    return sources


def _build_payload(
    code: str,
    df: pd.DataFrame,
    params: dict[str, Any],
    rules: dict[str, Any],
    timeout: float,
    max_memory_mb: int,
    rules_source: str | None,
) -> dict[str, Any]:
    sources = _module_sources(rules, rules_source)
    try:
        rules_pickle = pickle.dumps(rules, protocol=5)
    except Exception as exc:
        raise CodeRejected(
            "业务规则函数无法序列化到沙箱进程。请让 rules.py 中的函数保持模块级定义，"
            "或使用 sandbox='none' 仅做本地调试。"
            f"原始错误：{type(exc).__name__}: {exc}"
        ) from exc

    return {
        "code": code,
        "df": df,
        "params": params,
        "rules_pickle": rules_pickle,
        "rules_sources": sources,
        "timeout": float(timeout),
        "max_memory_mb": int(max_memory_mb),
    }


def _mask_args(path: Path) -> list[str]:
    """bwrap flags that hide a file or directory."""
    try:
        path = path.resolve()
    except OSError:
        return []
    if not path.exists():
        return []
    if path.is_dir():
        return ["--tmpfs", str(path)]
    return ["--ro-bind", "/dev/null", str(path)]


def _venv_command() -> tuple[list[str], list[str]]:
    """Return (bwrap binds, command prefix) for the current interpreter."""
    prefix = Path(sys.prefix)
    if (prefix / "pyvenv.cfg").exists():
        return (
            ["--ro-bind", str(prefix), "/mnt"],
            ["/mnt/bin/python", "-I"],
        )
    return ([], [sys.executable, "-I"])


def _bwrap_command(worker: Path, hide_paths: list[Path]) -> list[str] | None:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return None

    # Remove paths nested inside an already-hidden directory: the nested
    # destination would not exist inside the tmpfs mount.
    resolved: list[Path] = []
    for path in hide_paths:
        try:
            p = Path(path).resolve()
        except OSError:
            continue
        if p.exists() and p not in resolved:
            resolved.append(p)
    dirs = [p for p in resolved if p.is_dir()]
    filtered = [p for p in resolved if not any(p != d and d in p.parents for d in dirs)]

    args = [
        bwrap,
        "--unshare-net",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/",
        "/",
        "--tmpfs",
        "/tmp",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
    ]

    # Hide the project directory, workbook, vault and anything else the caller
    # considers sensitive.
    for path in filtered:
        args += _mask_args(path)

    # Common credential locations under the current user's home.
    home = Path.home()
    for rel in (
        ".ssh",
        ".aws",
        ".gnupg",
        ".config",
        ".docker",
        ".kube",
        ".netrc",
        ".bash_history",
        ".zsh_history",
        ".gitconfig",
        ".npmrc",
        ".pypirc",
        ".local/share/keyrings",
    ):
        args += _mask_args(home / rel)

    if Path("/root").exists():
        args += ["--tmpfs", "/root"]
    for rel in ("/media", "/srv", "/var/tmp", "/run/user"):
        path = Path(rel)
        if path.exists():
            args += ["--tmpfs", str(path)]

    binds, py = _venv_command()
    args += binds
    # The worker script is bound after /tmp is mounted; the source is opened in
    # the host filesystem by bwrap, so masking the project directory is fine.
    args += ["--ro-bind", str(worker), "/tmp/mgiaudit_worker.py"]
    args += [
        "--chdir",
        "/tmp",
        "--clearenv",
        "--setenv",
        "PATH",
        f"{py[0].rsplit('/', 1)[0]}:/usr/local/bin:/usr/bin:/bin",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--setenv",
        "PYTHONNOUSERSITE",
        "1",
        "--setenv",
        "PYTHONDONTWRITEBYTECODE",
        "1",
        "--setenv",
        "OPENBLAS_NUM_THREADS",
        "1",
        "--setenv",
        "OMP_NUM_THREADS",
        "1",
        "--setenv",
        "MKL_NUM_THREADS",
        "1",
        "--setenv",
        "MPLBACKEND",
        "Agg",
        "--setenv",
        "TZ",
        "UTC",
    ]
    args += py + ["/tmp/mgiaudit_worker.py"]
    return args


def _run_process(
    cmd: list[str], payload: bytes, timeout: float
) -> tuple[bytes, bytes, int]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not any(
            marker in key.upper()
            for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD", "SALT")
        )
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        **popen_session_kwargs(),
    )
    try:
        out, err = proc.communicate(input=payload, timeout=max(1.0, timeout + 5))
    except subprocess.TimeoutExpired as exc:
        kill_process_tree(proc)
        proc.wait(timeout=5)
        raise CodeRejected(f"执行超过 {timeout:.0f} 秒，已终止沙箱进程") from exc
    return out, err, proc.returncode


def _decode_value(value: Any) -> Any:
    if isinstance(value, dict):
        tag = value.get("__type__")
        if tag == "dataframe":
            columns = [_decode_value(col) for col in value.get("columns", [])]
            rows = [
                [_decode_value(cell) for cell in row] for row in value.get("data", [])
            ]
            frame = pd.DataFrame(rows, columns=columns)
            for col, dtype in zip(columns, value.get("dtypes") or []):
                if not dtype or str(dtype).startswith("object"):
                    continue
                try:
                    frame[col] = frame[col].astype(dtype)
                except Exception:  # noqa: BLE001 - keep inferred type
                    pass
            return frame
        if tag == "series":
            series = pd.Series(
                [_decode_value(cell) for cell in value.get("data", [])],
                name=_decode_value(value.get("name")),
            )
            dtype = value.get("dtype")
            if dtype and not str(dtype).startswith("object"):
                try:
                    series = series.astype(dtype)
                except Exception:  # noqa: BLE001
                    pass
            return series
        if tag == "datetime":
            return pd.Timestamp(str(value.get("value") or ""))
        if tag == "date":
            return date.fromisoformat(str(value.get("value") or ""))
        if tag == "float":
            return float(str(value.get("value") or "nan"))
        if tag == "bytes":
            return base64.b64decode(str(value.get("value") or ""))
        if tag == "tuple":
            return tuple(_decode_value(item) for item in value.get("items", []))
        if tag == "list":
            return [_decode_value(item) for item in value.get("items", [])]
        if tag == "dict":
            return {
                _decode_value(key): _decode_value(item)
                for key, item in value.get("items", [])
            }
        if tag == "ndarray":
            return np.array(_decode_value(value.get("data")), dtype=value.get("dtype"))
        return {str(key): _decode_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    return value


def _decode_response(out: bytes) -> dict[str, Any]:
    if not out.startswith(RESULT_MAGIC):
        raise ValueError("沙箱进程没有返回有效结果")
    try:
        payload = json.loads(out[len(RESULT_MAGIC) :].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("沙箱结果不是有效的 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("沙箱结果格式不正确")
    decoded = _decode_value(payload)
    return decoded if isinstance(decoded, dict) else {}


def run_code(
    code: str,
    df: pd.DataFrame,
    params: dict[str, Any],
    rules: dict[str, Any],
    timeout: float = 30.0,
    strict_literals: bool = False,
    sandbox: str = "auto",
    max_memory_mb: int = 4096,
    hide_paths: list[str | Path] | None = None,
    rules_source: str | Path | None = None,
) -> tuple[Any, list[str], str]:
    """Validate and execute LLM-generated code, returning (result, warnings, logs)."""
    code = (code or "").strip()
    if not code:
        raise CodeRejected("模型没有返回代码")

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise CodeRejected(f"代码语法错误：{exc}") from exc

    _Validator().visit(tree)
    warnings = lint_literals(tree)
    if strict_literals and warnings:
        raise CodeRejected(
            "检测到硬编码数值/字符串日期。所有业务阈值/费率/日期边界必须从 params 读取，"
            "或用列内相对比较（median/quantile/rank/nlargest）表达：\n"
            + "\n".join(warnings)
        )

    payload = _build_payload(
        code=code,
        df=df,
        params=params,
        rules=rules,
        timeout=timeout,
        max_memory_mb=max_memory_mb,
        rules_source=str(rules_source) if rules_source else None,
    )
    raw = pickle.dumps(payload, protocol=5)
    worker = Path(__file__).with_name("executor_worker.py")
    # Hide the package directory and, when running from a source checkout
    # (editable install), the repository root that holds rules.py, config.yaml,
    # data/, output/ and .keys/ — generated code must not read them from disk.
    hide = [Path(__file__).resolve().parent]
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / "pyproject.toml").exists():
        hide.append(repo_root)
    hide += [Path(p) for p in (hide_paths or [])]

    mode = sandbox.lower().strip()
    if mode not in {"auto", "bwrap", "appcontainer", "runner", "none"}:
        raise ValueError("sandbox 只能是 auto / bwrap / appcontainer / runner / none")
    if mode == "auto" and sandbox_client.runner_enabled():
        mode = "runner"
    if mode == "runner":
        return _run_code_runner(raw, warnings=warnings, timeout=timeout)

    if os.name == "nt":
        return _run_code_windows(
            worker,
            raw,
            warnings,
            mode=mode,
            timeout=timeout,
            max_memory_mb=max_memory_mb,
        )
    if mode == "appcontainer":
        raise CodeRejected("appcontainer 沙箱仅在 Windows 原生环境可用")

    attempts: list[tuple[str, list[str] | None]] = []
    if mode in {"auto", "bwrap"}:
        bwrap_cmd = _bwrap_command(worker, hide)
        if bwrap_cmd is None:
            raise CodeRejected(
                "沙箱不可用：未找到 bubblewrap（bwrap）。"
                "请安装 bubblewrap，或仅在调试时显式设置 execution.sandbox: none。"
            )
        attempts.append(("bwrap", bwrap_cmd))
    if mode == "none":
        attempts.append(("direct", [sys.executable, "-I", str(worker)]))

    last_error = ""
    for name, cmd in attempts:
        if cmd is None:
            last_error = "bubblewrap 不可用"
            continue
        try:
            out, err, returncode = _run_process(cmd, raw, timeout)
        except CodeRejected:
            raise
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if mode == "bwrap":
                raise CodeRejected(f"沙箱启动失败：{last_error}") from exc
            continue

        if out.startswith(RESULT_MAGIC):
            response = _decode_response(out)
            if response.get("ok"):
                logs = response.get("logs") or ""
                prefix = (
                    "[sandbox] bwrap"
                    if name == "bwrap"
                    else "[sandbox] direct（未隔离，仅调试）"
                )
                logs = prefix + ("\n" + logs if logs else "")
                return response.get("result"), warnings, logs
            raise CodeRejected(response.get("error") or "沙箱执行失败")

        if returncode < 0 or returncode in {124, 137, 152}:
            raise CodeRejected(
                f"沙箱进程被系统终止（超时或资源限制，退出码 {returncode}）"
            )

        detail = (err or b"").decode("utf-8", "replace").strip()[:2000]
        last_error = f"{name} 进程退出码 {returncode}: {detail or '无输出'}"
        if mode == "bwrap":
            raise CodeRejected(last_error)
        if name == "bwrap" and b"bwrap:" not in (err or b""):
            # The sandbox started but the worker failed (bad code, OOM, timeout,
            # missing module).  Do not silently re-run it without isolation.
            raise CodeRejected(last_error)

    raise CodeRejected("沙箱执行失败：" + (last_error or "未知错误"))


def _run_code_runner(
    raw: bytes, *, warnings: list[str], timeout: float
) -> tuple[Any, list[str], str]:
    try:
        response = sandbox_client.submit("code", raw, timeout=timeout, wait_grace=20.0)
    except TimeoutError as exc:
        raise CodeRejected(str(exc)) from exc
    except sandbox_client.SandboxRunnerError as exc:
        raise CodeRejected(f"容器沙箱不可用：{exc}") from exc
    if not response.get("ok"):
        raise CodeRejected(str(response.get("error") or "容器沙箱执行失败"))
    return _worker_response(
        response.get("out") if isinstance(response.get("out"), bytes) else b"",
        response.get("err") if isinstance(response.get("err"), bytes) else b"",
        int(response.get("returncode") or 0),
        warnings,
        label="[sandbox] container runner",
        timed_out=bool(response.get("timed_out")),
    )


def _worker_response(
    out: bytes,
    err: bytes,
    returncode: int,
    warnings: list[str],
    *,
    label: str,
    timed_out: bool = False,
    truncated: bool = False,
) -> tuple[Any, list[str], str]:
    if truncated:
        raise CodeRejected("沙箱输出超过上限，已终止执行")
    if out.startswith(RESULT_MAGIC):
        response = _decode_response(out)
        if response.get("ok"):
            logs = response.get("logs") or ""
            logs = label + ("\n" + logs if logs else "")
            return response.get("result"), warnings, logs
        raise CodeRejected(response.get("error") or "沙箱执行失败")
    if timed_out or returncode < 0 or returncode in {124, 137, 152}:
        raise CodeRejected(
            f"执行超过时限或被系统终止（沙箱超时或资源限制，退出码 {returncode}）"
        )
    detail = (err or b"").decode("utf-8", "replace").strip()[:2000]
    raise CodeRejected(f"{label} 进程退出码 {returncode}: {detail or '无输出'}")


def _run_code_windows(
    worker: Path,
    raw: bytes,
    warnings: list[str],
    *,
    mode: str,
    timeout: float,
    max_memory_mb: int,
) -> tuple[Any, list[str], str]:
    if mode == "bwrap":
        raise CodeRejected(
            "bwrap 沙箱仅支持 Linux/WSL；Windows 原生请使用 sandbox: auto 或 appcontainer"
        )
    if mode == "none":
        try:
            out, err, returncode = _run_process(
                [sys.executable, "-I", str(worker)], raw, timeout
            )
        except Exception as exc:  # noqa: BLE001
            raise CodeRejected(f"沙箱启动失败：{type(exc).__name__}: {exc}") from exc
        return _worker_response(
            out,
            err,
            returncode,
            warnings,
            label="[sandbox] direct（未隔离，仅调试）",
        )

    import tempfile

    from mgiaudit import win_appcontainer

    workdir = Path(tempfile.mkdtemp(prefix="mgiaudit-exec-"))
    try:
        worker_copy = workdir / "executor_worker.py"
        shutil.copyfile(worker, worker_copy)
        python = Path(sys.executable)
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        env = {
            "SystemRoot": system_root,
            "WINDIR": system_root,
            "PATH": (f"{python.parent};{system_root}\\System32;{system_root}"),
            "TEMP": str(workdir),
            "TMP": str(workdir),
            "TMPDIR": str(workdir),
            "HOME": str(workdir),
            "USERPROFILE": str(workdir),
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "MPLBACKEND": "Agg",
            "TZ": "UTC",
        }
        read_paths = [python, Path(sys.prefix)]
        base_prefix = Path(sys.base_prefix)
        if base_prefix != Path(sys.prefix):
            read_paths.append(base_prefix)
        out, err, returncode, timed_out, truncated = win_appcontainer.run_worker(
            [str(python), "-I", str(worker_copy)],
            payload=raw,
            cwd=workdir,
            read_paths=read_paths,
            env=env,
            timeout=timeout,
            max_memory_mb=max_memory_mb,
        )
    except win_appcontainer.AppContainerUnavailable as exc:
        raise CodeRejected(
            f"Windows AppContainer 沙箱不可用，已拒绝在宿主环境执行代码：{exc}"
        ) from exc
    except win_appcontainer.AppContainerError as exc:
        raise CodeRejected(
            f"Windows AppContainer 沙箱启动失败，已拒绝在宿主环境执行代码：{exc}"
        ) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return _worker_response(
        out,
        err,
        returncode,
        warnings,
        label="[sandbox] appcontainer",
        timed_out=timed_out,
        truncated=truncated,
    )


def normalize_result(result: Any) -> pd.DataFrame:
    if isinstance(result, pd.DataFrame):
        return result.copy()
    if isinstance(result, pd.Series):
        name = result.name if result.name is not None else "值"
        return result.to_frame(name=name)
    if isinstance(result, np.generic):
        result = result.item()
    if isinstance(result, dict):
        try:
            return pd.DataFrame([result])
        except Exception:
            return pd.DataFrame({"值": [str(result)]})
    if isinstance(result, (list, tuple)):
        try:
            return pd.DataFrame(result)
        except Exception:
            return pd.DataFrame({"值": [str(result)]})
    if isinstance(result, (int, float, bool, str)):
        return pd.DataFrame({"值": [result]})
    return pd.DataFrame({"值": [str(result)]})
