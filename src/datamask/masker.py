"""Local, reversible masking for Excel tabular data.

Design notes
------------
* PII / categorical columns are replaced by *consistent* tokens.  The same
  original value always maps to the same token inside a session, so the LLM can
  still group, filter, count and join correctly.
* Numeric columns are affine-masked **only for the preview** sent to the LLM
  (x' = a*x + b).  The local execution frame keeps the real numbers, so business
  rules and complex calculations run on exact values.
* Date columns are shifted by a constant number of days for the preview; the
  execution frame keeps the real dates.
* The token table + transform parameters are stored in an AES-256-GCM encrypted
  vault.  The key never leaves the local machine.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from datamask.utils import is_text_series, short

# ---------------------------------------------------------------------------
# Detectors / header hints
# ---------------------------------------------------------------------------

TOKEN_RE = re.compile(r"⟦T:[0-9a-f]{8,32}⟧")
HASH_TOKEN_RE = re.compile(r"⟦H:[0-9a-f]{8,32}⟧")

QUESTION_TOKEN_TYPES = {
    "person",
    "phone",
    "email",
    "id",
    "address",
    "company",
    "vehicle_plate",
    "passport",
    "wxid",
}

NEVER_RE = re.compile(r"(?!)")


def _value_pattern(value: str) -> str | None:
    """Return a boundary-aware regex for a known value.

    Very short numeric values (e.g. "2024") are ambiguous: replacing them in a
    question would also rewrite years and quantities, so they are left alone.
    """
    if value.isdigit() and len(value) <= 4:
        return None
    escaped = re.escape(value)
    left = (
        r"(?<![0-9A-Za-z_])"
        if value[:1].isascii() and (value[:1].isalnum() or value[:1] == "_")
        else ""
    )
    right = (
        r"(?![0-9A-Za-z_])"
        if value[-1:].isascii() and (value[-1:].isalnum() or value[-1:] == "_")
        else ""
    )
    return left + escaped + right


PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("cn_id", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    (
        "vehicle_plate",
        re.compile(
            r"(?<![A-Za-z0-9])"
            r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领]"
            r"[A-Z][A-Z0-9]{5,6}(?![A-Za-z0-9])"
        ),
    ),
    ("passport", re.compile(r"(?<![A-Za-z0-9])[A-Z]\d{8}(?![A-Za-z0-9])")),
    ("wxid", re.compile(r"(?<![A-Za-z0-9])wxid_[A-Za-z0-9_-]{4,}(?![A-Za-z0-9])")),
]

# 一条合并正则：先匹配既有 Token（原样保留），再按命名分组识别 PII。
# 单次扫描替代逐类多轮 sub，文本脱敏路径从 O(7·len) 降为 O(len)。
PII_COMBINED_RE = re.compile(
    TOKEN_RE.pattern
    + "|"
    + HASH_TOKEN_RE.pattern
    + "|"
    + "|".join(f"(?P<{name}>{pattern.pattern})" for name, pattern in PII_PATTERNS)
)

# 仅 Token 前缀（用于已知值替换时定位“保护区”）与按类型索引的 PII 正则。
TOKEN_HASH_RE = re.compile(TOKEN_RE.pattern + "|" + HASH_TOKEN_RE.pattern)
PII_PATTERNS_BY_TYPE = dict(PII_PATTERNS)

# 已知值前缀树的终结哨兵；值本身不应包含该字符（否则整棵树退回正则路径）。
_TRIE_TERM = "\x00"


def _pii_first_match_type(value: str) -> str | None:
    """Return the PII type ``_sub_pii`` would assign to a standalone value.

    Patterns are tried in the same order as the combined regex, so a value
    whose registered type is shadowed by an earlier pattern (e.g. an
    18-digit bank card that also matches ``cn_id``) is detected and must NOT
    be delegated to ``_sub_pii``.
    """
    for name, pattern in PII_PATTERNS:
        if pattern.search(value):
            return name
    return None


PERSON_HINTS = (
    "姓名",
    "名字",
    "联系人",
    "客户",
    "员工",
    "负责人",
    "经理",
    "法人",
    "收件人",
    "用户",
)
ID_HINTS = (
    "身份证",
    "证件",
    "护照",
    "工号",
    "学号",
    "编号",
    "卡号",
    "账号",
    "账户",
    "id",
)
PHONE_HINTS = ("手机", "电话", "联系方式", "座机", "传真")
EMAIL_HINTS = ("邮箱", "email", "e-mail", "邮件")
ADDRESS_HINTS = (
    "地址",
    "住址",
    "所在地",
    "城市",
    "省份",
    "地区",
    "邮编",
    "邮政编码",
)
COMPANY_HINTS = ("公司", "单位", "企业", "品牌")
DATE_HINTS = (
    "日期",
    "时间",
    "年月",
    "生日",
    "创建",
    "更新",
    "入职",
    "离职",
    "签约",
)
RATE_HINTS = ("率", "占比", "百分比", "比例", "%")
VALUE_HINTS = (
    "金额",
    "数值",
    "价格",
    "费用",
    "收入",
    "支出",
    "成本",
    "利润",
    "余额",
    "税额",
    "工资",
    "薪资",
    "预算",
)
COUNT_HINTS = (
    "数量",
    "件数",
    "人数",
    "次数",
    "个数",
    "条数",
    "记录数",
    "样本数",
    "count",
)
RANK_HINTS = ("排名", "序号", "位次", "rank", "名次")
AGE_HINTS = ("年龄",)

KIND_DESC = {
    "token": "一致性 Token（可逆，保留分组/计数）",
    "hash_nonreversible": "一致性 HMAC Token（不可逆，不写 vault）",
    "format_token": "格式保留 Token（不可逆，保留前后缀）",
    "redact": "整列打码（不可逆，保留列结构）",
    "affine": "仿射缩放 a·x+b（仅预览脱敏；本地计算用真值）",
    "scale": "比例缩放 a·x（仅预览脱敏；本地计算用真值）",
    "date_shift": "日期整体平移（仅预览脱敏；本地计算用真值）",
    "bucket": "分桶泛化（不可逆）",
    "text_redact": "自由文本内嵌 PII 替换为 Token",
    "keep": "保持原样",
    "drop": "整列移除",
}


def infer_risk_level(kind: str, ptype: str = "generic") -> str:
    """Map a masking strategy to a coarse data-classification level."""
    # format_token 保留前后缀、泄漏格式信息，固定按 L4 处理。
    if kind in {"redact", "format_token"}:
        return "L4"
    if kind == "token" and ptype in {
        "person",
        "phone",
        "email",
        "id",
        "cn_id",
        "passport",
        "bank_card",
        "vehicle_plate",
        "wxid",
    }:
        return "L4"
    if kind in {"text_redact", "date_shift", "bucket", "hash_nonreversible"}:
        return "L3"
    if kind == "token" and ptype in {"address", "company"}:
        return "L3"
    if kind in {"affine", "scale"}:
        return "L2"
    return "L1"


@dataclass
class Policy:
    kind: str
    ptype: str = "generic"
    params: dict[str, Any] = field(default_factory=dict)
    note: str = ""
    confidence: float = 0.7
    evidence: list[str] = field(default_factory=list)
    risk_level: str = ""

    def __post_init__(self) -> None:
        if not self.risk_level:
            self.risk_level = infer_risk_level(self.kind, self.ptype)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _looks_like_name(s: pd.Series, stats: dict[str, Any]) -> bool:
    """Heuristic: short Chinese strings with high cardinality are person names."""
    vals = s.dropna().astype(str).head(200)
    if vals.empty:
        return False
    avg_len = float(stats.get("avg_len", 0.0) or 0.0)
    chinese_ratio = float(vals.str.contains(r"[\u4e00-\u9fa5]").mean())
    uniq_ratio = float(stats.get("nunique", 0)) / max(
        float(stats.get("non_null", 1)), 1
    )
    return avg_len <= 6 and chinese_ratio > 0.8 and uniq_ratio > 0.7


def _fullmatch_ratio(vals: pd.Series, pattern: re.Pattern[str]) -> float:
    if vals.empty:
        return 0.0
    try:
        return float(vals.map(lambda v: bool(pattern.fullmatch(str(v).strip()))).mean())
    except Exception:
        return 0.0


def _column_stats(s: pd.Series) -> dict[str, Any]:
    """One-pass per-column summary, reused by classify / profile / stats.

    ``nunique`` is the most expensive repeated scan across the pipeline; this
    computes it (and the average text length) once per classification.
    """
    st: dict[str, Any] = {
        "n": int(len(s)),
        "non_null": int(s.notna().sum()),
        "nunique": int(s.nunique(dropna=True)),
    }
    if is_text_series(s):
        nn = s.dropna().astype(str)
        st["avg_len"] = float(nn.str.len().mean()) if len(nn) else 0.0
    return st


def _parse_dates(s: pd.Series, sample: int | None = None) -> pd.Series | None:
    if pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_datetime64_any_dtype(s):
        # A bare integer can be parsed as nanoseconds since epoch; that is not a
        # date column.  Only parse datetime dtypes or text-like values.
        return None
    if sample and len(s) > sample:
        # Date *detection* only needs a sample; the full column is parsed once
        # more (un-sampled) when the date_shift transform actually runs.
        s = s.head(sample)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        parsed = pd.to_datetime(s, errors="coerce")
    if float(parsed.notna().mean()) >= 0.8:
        return parsed
    return None


# ---------------------------------------------------------------------------
# Vault encryption
# ---------------------------------------------------------------------------

VAULT_MAGIC = b"DMK1"
LEGACY_VAULT_MAGIC = b"EMA1"
VAULT_AAD = b"datamask-vault-v2"
LEGACY_VAULT_AAD = b"excel-mask-analyst-v1"


def load_or_create_key(path: str | Path) -> bytes:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name == ".keys":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    if path.exists():
        key = path.read_bytes()
        if len(key) != 32:
            raise ValueError(f"密钥文件长度不对：{path}")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return key
    key = AESGCM.generate_key(bit_length=256)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
        f.flush()
        os.fsync(f.fileno())
    return key


def save_vault(vault: dict, path: str | Path, key: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    nonce = os.urandom(12)
    plaintext = json.dumps(vault, ensure_ascii=False, default=str).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, VAULT_AAD)
    blob = VAULT_MAGIC + nonce + ciphertext
    # Atomic write, owner-only permissions: a crash must not leave a partial
    # vault, and other local users must not be able to read/copy it.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def load_vault(path: str | Path, key: bytes) -> dict:
    raw = Path(path).read_bytes()
    if raw.startswith(VAULT_MAGIC):
        magic, aads = VAULT_MAGIC, (VAULT_AAD, LEGACY_VAULT_AAD)
    elif raw.startswith(LEGACY_VAULT_MAGIC):
        magic, aads = LEGACY_VAULT_MAGIC, (LEGACY_VAULT_AAD, VAULT_AAD)
    else:
        raise ValueError("不是本程序生成的 vault 文件")

    nonce = raw[len(magic) : len(magic) + 12]
    ciphertext = raw[len(magic) + 12 :]
    last_error: Exception | None = None
    for aad in aads:
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, aad)
            return json.loads(plaintext.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - try the legacy AAD
            last_error = exc
    raise ValueError("vault 解密失败（密钥不匹配或文件损坏）") from last_error


# ---------------------------------------------------------------------------
# Masker
# ---------------------------------------------------------------------------


def make_date_delta(cfg: dict, salt: str) -> int:
    """Return one date shift for the whole run (in days, multiple of 7)."""
    masking = cfg.get("masking", {}) or {}
    lo, hi = masking.get("date_shift_days", [28, 400])
    seed = int(hashlib.sha256(salt.encode("utf-8")).hexdigest()[:16], 16)
    rng = random.Random(seed)
    weeks_lo = max(1, int(lo) // 7)
    weeks_hi = max(weeks_lo, int(hi) // 7)
    return rng.choice([-1, 1]) * rng.randint(weeks_lo, weeks_hi) * 7


class Masker:
    def __init__(
        self,
        cfg: dict,
        salt: str | None = None,
        sheet_name: str | None = None,
        token_registry: dict[str, dict] | None = None,
        date_delta: int | None = None,
        rng_salt: str | None = None,
    ):
        self.cfg = cfg or {}
        self.sheet_name = sheet_name
        masking = self.cfg.get("masking", {}) or {}

        sheet_cfg: dict[str, Any] = {}
        if sheet_name is not None:
            sheet_cfg = (masking.get("sheets", {}) or {}).get(sheet_name, {}) or {}

        # Sheet-level settings override global settings; column overrides are
        # merged so a sheet can override just the columns it needs.
        self.settings: dict[str, Any] = dict(masking)
        self.settings.update(sheet_cfg)
        self._column_overrides: dict[str, Any] = dict(masking.get("columns", {}) or {})
        self._column_overrides.update(sheet_cfg.get("columns", {}) or {})

        self.salt = salt or os.environ.get("MASK_SALT") or secrets.token_hex(32)
        # Token salt may be shared across sheets, but numeric transforms get a
        # per-sheet seed so two structurally identical sheets do not receive the
        # same affine parameters (which would allow cross-sheet numeric joining).
        seed_basis = rng_salt or self.salt
        seed = int(hashlib.sha256(seed_basis.encode("utf-8")).hexdigest()[:16], 16)
        self.rng = random.Random(seed)
        self.share_rng = random.SystemRandom()
        self.tokens: dict[str, dict] = (
            token_registry if token_registry is not None else {}
        )
        self.policies: dict[str, Policy] = {}
        self.vault: dict[str, Any] = {}
        self._known_map: dict[str, str] = {}
        self._known_re: re.Pattern[str] | None = None
        self._known_trie: dict[str, Any] = {}
        self._known_max_len: int = 0
        self._known_edges: dict[str, tuple[bool, bool]] = {}
        self._col_stats: dict[str, dict[str, Any]] = {}
        self._ner = None
        self._ner_columns: set[str] | None = None
        ner_cfg = masking.get("ner", {}) or {}
        if ner_cfg.get("enabled"):
            try:
                from presidio_analyzer import AnalyzerEngine  # type: ignore

                self._ner = AnalyzerEngine()
                self._ner_entities = ner_cfg.get(
                    "entities",
                    [
                        "PERSON",
                        "EMAIL_ADDRESS",
                        "PHONE_NUMBER",
                        "CREDIT_CARD",
                        "IBAN_CODE",
                        "LOCATION",
                    ],
                )
                self._ner_language = ner_cfg.get("language", "en")
                # 可选按列启用 NER；未配置时对所有 text_redact 列启用。
                if ner_cfg.get("columns"):
                    self._ner_columns = {str(c) for c in ner_cfg.get("columns") or []}
            except Exception:  # noqa: BLE001 - optional dependency
                self._ner = None

        # One shift for every date column in the workbook, so cross-column
        # intervals remain correct. The orchestrator passes one value for the
        # whole run; standalone use derives it from the salt.
        self.date_delta = (
            int(date_delta)
            if date_delta is not None
            else make_date_delta(cfg, self.salt)
        )

    # ---- classification -------------------------------------------------
    def classify(self, df: pd.DataFrame) -> dict[str, Policy]:
        overrides = self._column_overrides
        policies: dict[str, Policy] = {}
        stats: dict[str, dict[str, Any]] = {}
        for col in df.columns:
            name = str(col)
            st = _column_stats(df[col])
            stats[name] = st
            override = overrides.get(name)
            if override is None:
                override = overrides.get(name.strip())

            if (
                override is None
                or override == "auto"
                or (isinstance(override, dict) and override.get("kind") == "auto")
            ):
                policies[col] = self._auto_policy(name, df[col], st)
                continue

            if isinstance(override, str):
                override = {"kind": override}
            kind = override.get("kind", "keep")
            ptype = override.get("type", "generic")
            policies[col] = Policy(
                kind=kind,
                ptype=ptype,
                params=dict(override.get("params", {}) or {}),
                note=override.get("note", ""),
                confidence=float(override.get("confidence", 1.0)),
                evidence=list(override.get("evidence", ["config"]) or ["config"]),
                risk_level=override.get("risk_level", infer_risk_level(kind, ptype)),
            )
        self._col_stats = stats
        return policies

    def preload_tokens(self, df: pd.DataFrame) -> None:
        """Populate the shared token registry without building a preview.

        Called for every selected sheet before analysis, so a question that
        mentions a value from sheet B is still scrubbed before sheet A's prompt
        is sent to the cloud.
        """
        policies = self.classify(df)
        for col, policy in policies.items():
            if policy.kind == "token":
                self._tokenize_series(df[col], policy.ptype, str(col))

    def _auto_policy(self, name: str, s: pd.Series, stats: dict[str, Any]) -> Policy:
        low = name.lower()
        non_null = s.dropna()
        if non_null.empty:
            return Policy("keep", note="空列", confidence=0.5, evidence=["empty"])

        # 1) value-based PII (strongest signal)
        if is_text_series(s):
            vals = non_null.astype(str).head(300)
            for ptype, pattern in PII_PATTERNS:
                if _fullmatch_ratio(vals, pattern) >= 0.8:
                    return Policy(
                        "token",
                        ptype,
                        confidence=0.95,
                        evidence=["value_regex"],
                    )

        # 2) header hints
        if any(h in name for h in PHONE_HINTS) or "phone" in low or "mobile" in low:
            return Policy("token", "phone", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in EMAIL_HINTS) or "email" in low:
            return Policy("token", "email", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in ID_HINTS) or low in {"id", "uid", "uuid"}:
            return Policy("token", "id", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in ADDRESS_HINTS):
            return Policy("token", "address", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in PERSON_HINTS):
            return Policy("token", "person", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in COMPANY_HINTS):
            return Policy("token", "company", confidence=0.8, evidence=["column_name"])
        if any(h in name for h in DATE_HINTS):
            if pd.api.types.is_datetime64_any_dtype(s) or (
                not pd.api.types.is_numeric_dtype(s)
                and _parse_dates(non_null, sample=5000) is not None
            ):
                return Policy(
                    "date_shift",
                    confidence=0.85,
                    evidence=["column_name", "date_parse"],
                )

        # 3) dtype based
        if pd.api.types.is_datetime64_any_dtype(s):
            return Policy("date_shift", confidence=0.9, evidence=["dtype_datetime"])
        if pd.api.types.is_numeric_dtype(s):
            if any(h in name for h in RATE_HINTS):
                return Policy(
                    "scale",
                    confidence=0.75,
                    evidence=["column_name", "dtype_numeric"],
                )
            if any(h in name for h in AGE_HINTS):
                return Policy(
                    "bucket",
                    "age",
                    {"bins": [0, 18, 25, 35, 45, 55, 65, 200]},
                    confidence=0.8,
                    evidence=["column_name", "dtype_numeric"],
                )
            # long integer-like values are usually phone / ID / card numbers
            try:
                numeric = pd.to_numeric(non_null, errors="coerce").dropna()
                if len(numeric) and float((numeric % 1 == 0).mean()) > 0.95:
                    if int(numeric.abs().max()) >= 10**10:
                        return Policy(
                            "token",
                            "id",
                            confidence=0.75,
                            evidence=["dtype_numeric", "value_range"],
                        )
            except Exception:
                pass
            return Policy("affine", confidence=0.7, evidence=["dtype_numeric"])

        # 4) text based
        if is_text_series(s):
            nunique = int(stats.get("nunique", 0) or s.nunique(dropna=True))
            ratio = nunique / max(len(s), 1)
            avg_len = float(stats.get("avg_len", 0.0) or 0.0)
            # Short, repeated values are categories; long repeated values are
            # free text and should keep their semantics with embedded PII
            # redacted instead of being turned into opaque tokens.
            if nunique <= 60 and ratio < 0.6 and avg_len <= 20:
                return Policy(
                    "token",
                    "category",
                    confidence=0.75,
                    evidence=["value_cardinality"],
                )
            if _looks_like_name(non_null, stats):
                return Policy(
                    "token",
                    "person",
                    confidence=0.7,
                    evidence=["value_pattern"],
                )
            return Policy(
                "text_redact",
                "text",
                confidence=0.6,
                evidence=["text_heuristic"],
            )

        return Policy("keep", confidence=0.5, evidence=["fallback"])

    # ---- token generation ----------------------------------------------
    def _token(self, value: Any, ptype: str, field_name: str) -> str:
        original = str(value)
        key = self.salt.encode("utf-8")
        digest = hmac.new(
            key, (ptype + "|" + original).encode("utf-8"), hashlib.sha256
        ).hexdigest()[:12]
        token = f"⟦T:{digest}⟧"
        counter = 0
        while token in self.tokens and self.tokens[token]["original"] != original:
            counter += 1
            digest = hmac.new(
                key,
                (ptype + "|" + original + "|" + str(counter)).encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:12]
            token = f"⟦T:{digest}⟧"
        if token not in self.tokens:
            self.tokens[token] = {
                "original": original,
                "type": ptype,
                "field": field_name,
            }
        return token

    def _tokenize_series(self, s: pd.Series, ptype: str, field_name: str) -> pd.Series:
        """Tokenize by unique value: HMAC runs once per distinct value."""
        if s.empty:
            return s
        notna = s.notna()
        uniques = s[notna].unique()
        if not len(uniques):
            return s
        mapping = {v: self._token(v, ptype, field_name) for v in uniques}
        out = s.map(mapping)
        if not bool(notna.all()):
            out.loc[~notna] = s[~notna]
        return out

    def _hash_token(self, value: Any, ptype: str, field_name: str) -> str:
        """Consistent, non-reversible HMAC token (never stored in the vault)."""
        original = str(value)
        digest = hmac.new(
            self.salt.encode("utf-8"),
            ("H|" + ptype + "|" + original).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:12]
        return f"⟦H:{digest}⟧"

    def _hash_series(self, s: pd.Series, ptype: str, field_name: str) -> pd.Series:
        if s.empty:
            return s
        notna = s.notna()
        uniques = s[notna].unique()
        if not len(uniques):
            return s
        mapping = {v: self._hash_token(v, ptype, field_name) for v in uniques}
        out = s.map(mapping)
        if not bool(notna.all()):
            out.loc[~notna] = s[~notna]
        return out

    def _format_token(self, value: Any, policy: Policy) -> Any:
        """Format-preserving but irreversible token.

        Keeps the configured prefix/suffix and replaces the middle with stable
        HMAC-derived digits, so grouping still works without storing the value.
        """
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return value
        text = str(value)
        prefix = int(policy.params.get("keep_prefix", 0))
        suffix = int(policy.params.get("keep_suffix", 0))
        if len(text) <= prefix + suffix:
            return "***"
        middle_len = len(text) - prefix - suffix
        digest = hmac.new(
            self.salt.encode("utf-8"),
            ("F|" + policy.ptype + "|" + text).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        digits = "".join(
            str(int(digest[i % len(digest)], 16) % 10) for i in range(middle_len)
        )
        return text[:prefix] + digits + (text[len(text) - suffix :] if suffix else "")

    def _ner_enabled(self, field_name: str) -> bool:
        """NER runs only for columns listed in masking.ner.columns (if set)."""
        if self._ner is None:
            return False
        return self._ner_columns is None or field_name in self._ner_columns

    def _ner_redact(self, text: str, field_name: str) -> str:
        if not self._ner_enabled(field_name) or not text:
            return text
        try:
            spans = self._ner.analyze(
                text=text,
                entities=self._ner_entities,
                language=self._ner_language,
            )
        except Exception:  # noqa: BLE001 - optional NER should never break masking
            return text
        mapping = {
            "PERSON": "person",
            "EMAIL_ADDRESS": "email",
            "PHONE_NUMBER": "phone",
            "CREDIT_CARD": "bank_card",
            "IBAN_CODE": "bank_card",
            "LOCATION": "address",
        }
        for item in sorted(spans, key=lambda x: x.start, reverse=True):
            ptype = mapping.get(getattr(item, "entity_type", ""), "text")
            token = self._token(text[item.start : item.end], ptype, field_name)
            text = text[: item.start] + token + text[item.end :]
        return text

    def _redact_text(self, value: Any, field_name: str) -> Any:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return value
        # Known identifiers first (longest match), then standalone PII patterns;
        # both passes skip existing tokens so tokens are never corrupted.
        text = self._replace_known_values(str(value))
        text = self._sub_pii(text, field_name)
        return self._ner_redact(text, field_name)

    def _refresh_known_values(self) -> None:
        """Build the known-identifier matcher structures.

        Naive ``text.replace`` per known value is O(cells x tokens); for a
        large workbook that becomes unusable.  Three structures are built:

        * ``_known_map`` / ``_known_re``: one alternation (longest first) used
          as the correctness reference and fallback;
        * ``_known_trie``: a prefix tree over the values, so per-cell matching
          walks the text character by character instead of scanning a huge
          alternation — the cost is independent of the registry size;
        * ``_known_edges``: ASCII boundary flags so the fast path reproduces
          the regex lookaround guards exactly.

        Values whose *whole string* is already matched by a PII pattern of the
        same type (e.g. a phone under type ``phone``) are left out of the map:
        ``_sub_pii`` tokenizes them anyway, with the identical token because
        the HMAC input is ``ptype|original``.
        """
        entries: dict[str, tuple[str, str]] = {}
        for token, info in self.tokens.items():
            vtype = str(info.get("type", ""))
            original = str(info.get("original", ""))
            if vtype in QUESTION_TOKEN_TYPES and len(original) >= 2:
                entries[original] = (token, vtype)
        known: dict[str, str] = {}
        patterns: list[str] = []
        trie: dict[str, Any] = {}
        edges: dict[str, tuple[bool, bool]] = {}
        max_len = 0
        trie_ok = True
        for value in sorted(entries, key=len, reverse=True):
            token, vtype = entries[value]
            # 已被同类型 PII 正则整串覆盖的值交给 _sub_pii，缩小大正则。
            # 两个条件都满足才排除：注册类型对应的正则能整串命中，且它也是
            # _sub_pii 组合扫描中“第一个命中”的模式（否则 Token 类型会漂移，
            # 例如 18 位银行卡会被 cn_id 抢先匹配成另一种 Token）。
            pii_pattern = PII_PATTERNS_BY_TYPE.get(vtype)
            if (
                pii_pattern is not None
                and pii_pattern.fullmatch(value)
                and _pii_first_match_type(value) == vtype
            ):
                continue
            pattern = _value_pattern(value)
            if pattern is None:
                continue
            known[value] = token
            patterns.append(pattern)
            if _TRIE_TERM in value:
                trie_ok = False  # 含哨兵字符的值只能靠正则路径处理
            else:
                node = trie
                for ch in value:
                    child = node.get(ch)
                    if child is None:
                        child = {}
                        node[ch] = child
                    node = child
                node[_TRIE_TERM] = value
                max_len = max(max_len, len(value))
            first, last = value[:1], value[-1:]
            edges[value] = (
                first.isascii() and (first.isalnum() or first == "_"),
                last.isascii() and (last.isalnum() or last == "_"),
            )
        self._known_map = known
        self._known_edges = edges
        self._known_trie = trie if trie_ok else {}
        self._known_max_len = max_len
        if patterns:
            self._known_re = re.compile(
                TOKEN_RE.pattern
                + "|"
                + HASH_TOKEN_RE.pattern
                + "|"
                + "|".join(patterns)
            )
        else:
            self._known_re = NEVER_RE

    def _replace_known_values(self, text: str) -> str:
        if self._known_re is None:
            self._refresh_known_values()
        if not self._known_re or self._known_re is NEVER_RE:
            return text
        try:
            replaced = self._replace_known_values_fast(text)
        except Exception:  # noqa: BLE001 - masking must never fail; use regex
            replaced = None
        return replaced if replaced is not None else self._replace_known_values_re(text)

    def _replace_known_values_fast(self, text: str) -> str | None:
        """Trie fast path, provably equivalent to the regex reference.

        A dict-based prefix tree collects every value occurrence (all starts,
        all lengths) in O(len(text) x depth) regardless of registry size; the
        replacement pass then applies the same leftmost-first, longest-first,
        boundary-guarded, token-protected semantics as the compiled
        alternation.
        """
        trie = self._known_trie
        if not trie or len(text) < 2:
            return text
        max_len = self._known_max_len
        term = _TRIE_TERM
        n = len(text)
        matches: dict[int, list[tuple[str, str]]] = {}
        for i in range(n):
            # 首字符快速剪枝：绝大多数起点不命中任何已知值的首字符。
            node = trie.get(text[i])
            if node is None:
                continue
            j = i + 1
            limit = min(i + max_len, n)
            while True:
                value = node.get(term)
                if value is not None:
                    matches.setdefault(i, []).append((value, self._known_map[value]))
                if j >= limit:
                    break
                child = node.get(text[j])
                if child is None:
                    break
                node = child
                j += 1
        if not matches:
            return text
        for starts in matches.values():
            starts.sort(key=lambda item: len(item[0]), reverse=True)

        edges = self._known_edges
        spans = [(m.start(), m.end()) for m in TOKEN_HASH_RE.finditer(text)]
        si = 0
        out: list[str] = []
        pos = 0
        while pos < n:
            while si < len(spans) and spans[si][0] < pos:
                si += 1  # 之前的替换可能已越过该 Token span，跳过过期项
            if si < len(spans) and pos == spans[si][0]:
                out.append(text[pos : spans[si][1]])
                pos = spans[si][1]
                si += 1
                continue
            replaced = False
            for value, token in matches.get(pos, ()):
                length = len(value)
                guard_l, guard_r = edges.get(value, (False, False))
                if guard_l and pos > 0:
                    prev = text[pos - 1]
                    if prev.isascii() and (prev.isalnum() or prev == "_"):
                        continue
                if guard_r and pos + length < n:
                    nxt = text[pos + length]
                    if nxt.isascii() and (nxt.isalnum() or nxt == "_"):
                        continue
                out.append(token)
                pos += length
                replaced = True
                break
            if not replaced:
                out.append(text[pos])
                pos += 1
        return "".join(out)

    def _replace_known_values_re(self, text: str) -> str:
        """Reference implementation: one compiled alternation (longest first)."""
        if not self._known_re or self._known_re is NEVER_RE:
            return text

        def repl(match: re.Match[str]) -> str:
            value = match.group(0)
            if value.startswith("⟦T:") or value.startswith("⟦H:"):
                return value
            return self._known_map.get(value, value)

        return self._known_re.sub(repl, text)

    def _sub_pii(self, text: str, field_name: str) -> str:
        """Replace PII patterns in a single pass, leaving tokens untouched."""
        if not text:
            return text

        def repl(match: re.Match[str]) -> str:
            value = match.group(0)
            if value.startswith("⟦T:") or value.startswith("⟦H:"):
                return value
            return self._token(value, match.lastgroup or "generic", field_name)

        return PII_COMBINED_RE.sub(repl, text)

    def _redact_series(self, s: pd.Series, field_name: str) -> pd.Series:
        """Per-cell redaction of a free-text column.

        Benchmarking showed a vectorized ``str.contains`` prefilter is slower
        than plain per-cell matching (pandas object-dtype dispatch dominates),
        so rows are simply mapped through :meth:`_redact_text`.
        """
        return s.map(lambda v: v if pd.isna(v) else self._redact_text(v, field_name))

    # ---- masking --------------------------------------------------------
    def build(
        self, df: pd.DataFrame
    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Return (masked_preview, execution_frame, original_frame)."""
        self.policies = self.classify(df)
        preview = pd.DataFrame(index=df.index)
        exec_df = pd.DataFrame(index=df.index)

        # First pass: tokenize every token column, so free-text redaction can
        # also catch names / IDs that appear inside remarks.
        precomputed: dict[str, pd.Series] = {}
        for col in df.columns:
            policy = self.policies[col]
            if policy.kind == "token":
                precomputed[str(col)] = self._tokenize_series(
                    df[col], policy.ptype, str(col)
                )
            elif policy.kind == "hash_nonreversible":
                precomputed[str(col)] = self._hash_series(
                    df[col], policy.ptype, str(col)
                )

        # Token registry is now stable for the text-redaction pass.
        self._refresh_known_values()

        for col in df.columns:
            policy = self.policies[col]
            if policy.kind == "drop":
                continue
            if policy.kind in {"token", "hash_nonreversible"}:
                tokenized = precomputed[str(col)]
                preview[col], exec_df[col] = tokenized, tokenized
            else:
                preview[col], exec_df[col] = self._apply(str(col), df[col], policy)

        self.vault = {
            "version": 2,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "salt": self.salt,
            "tokens": self.tokens,
            "columns": {
                str(col): {
                    "kind": p.kind,
                    "type": p.ptype,
                    "params": p.params,
                    "note": p.note,
                    "confidence": p.confidence,
                    "evidence": p.evidence,
                    "risk_level": p.risk_level,
                }
                for col, p in self.policies.items()
            },
        }
        return preview, exec_df, df

    def _apply(
        self, col: str, s: pd.Series, policy: Policy
    ) -> tuple[pd.Series, pd.Series]:
        kind = policy.kind

        if kind == "token":
            tokenized = self._tokenize_series(s, policy.ptype, col)
            return tokenized, tokenized

        if kind == "hash_nonreversible":
            hashed = self._hash_series(s, policy.ptype, col)
            return hashed, hashed

        if kind == "format_token":
            formatted = s.map(lambda v: self._format_token(v, policy))
            return formatted, formatted

        if kind == "redact":
            mask = str(policy.params.get("mask", "***"))
            redacted = s.map(lambda v: None if pd.isna(v) else mask)
            return redacted, redacted

        if kind == "text_redact":
            redacted = self._redact_series(s, col)
            return redacted, redacted

        if kind == "keep":
            return s, s

        if kind == "affine":
            numeric = pd.to_numeric(s, errors="coerce").astype(float)
            std = float(numeric.std(skipna=True)) if numeric.notna().sum() > 1 else 1.0
            std = std if std and std > 0 else 1.0
            a = round(
                self.rng.uniform(*self.settings.get("affine_a_range", [1.5, 6.0])), 4
            )
            b = round(self.rng.uniform(-0.5, 0.5) * std * a, 4)

            is_integer = False
            try:
                vals = numeric.dropna()
                is_integer = bool(len(vals) and (vals % 1 == 0).all())
            except Exception:
                pass
            is_count = any(h in col for h in COUNT_HINTS) and is_integer

            # Non-negative source columns (amounts, quantities) must stay
            # non-negative in the preview.  More importantly, if the real
            # minimum is > 0, do not let the shift turn it into a fake 0:
            # models commonly misread that as "missing values filled with 0".
            #
            # Any column that reaches below zero uses b=0 (pure positive
            # scaling), so the sign of every value is strictly preserved.
            min_val = float(numeric.min(skipna=True)) if numeric.notna().any() else 0.0
            if min_val < 0:
                b = 0.0
            elif min_val == 0:
                # Real zeros are meaningful; preserve them instead of shifting
                # the whole column upward.
                b = 0.0
            else:
                floor = 1.0 if is_count else max(0.0001, 0.01 * abs(a) * std)
                b = max(b, -a * min_val + floor)

            policy.params.update({"a": a, "b": round(b, 4)})
            masked = numeric * a + b
            if is_count:
                masked = masked.round(0)
            else:
                masked = masked.round(4)
            return masked, numeric

        if kind == "scale":
            numeric = pd.to_numeric(s, errors="coerce").astype(float)
            a = round(
                self.rng.uniform(*self.settings.get("scale_a_range", [0.5, 3.0])), 4
            )
            policy.params.update({"a": a})
            return (numeric * a).round(6), numeric

        if kind == "date_shift":
            parsed = s if pd.api.types.is_datetime64_any_dtype(s) else _parse_dates(s)
            if parsed is None:
                # Unexpected non-date values: fall back to tokens and update the
                # policy so the prompt/schema matches what actually executes.
                policy.kind = "token"
                policy.ptype = "category"
                policy.note = "日期解析失败，已退化为 Token"
                tokenized = self._tokenize_series(s, "category", col)
                # 新注册的 Token 需要进入 known map，后续 text_redact 列才能
                # 替换自由文本中出现的同一原值。
                self._refresh_known_values()
                return tokenized, tokenized
            policy.params.update({"delta_days": self.date_delta})
            shifted = parsed + pd.Timedelta(days=self.date_delta)
            return shifted, parsed

        if kind == "bucket":
            numeric = pd.to_numeric(s, errors="coerce")
            bins = policy.params.get("bins")
            quantiles = policy.params.get("quantiles") or policy.params.get("q")
            step = policy.params.get("step")
            if bins is None and quantiles:
                q = int(quantiles)
                bucketed, computed = pd.qcut(
                    numeric, q=q, retbins=True, duplicates="drop"
                )
                policy.params["bins"] = [float(x) for x in computed]
                out = bucketed.astype(object).where(bucketed.notna(), None)
                return out, out
            if bins is None and step:
                step_val = float(step)
                if step_val <= 0:
                    raise ValueError("bucket.step 必须大于 0")
                vals = numeric.dropna()
                if vals.empty:
                    return numeric, numeric
                start = math.floor(float(vals.min()) / step_val) * step_val
                end = math.ceil(float(vals.max()) / step_val) * step_val + step_val
                bins = [
                    start + i * step_val
                    for i in range(int(round((end - start) / step_val)) + 1)
                ]
                policy.params["bins"] = bins
            if bins is None:
                bins = [0, 18, 25, 35, 45, 55, 65, 200]
            labels = [f"{bins[i]}-{bins[i + 1] - 1}" for i in range(len(bins) - 1)]
            bucketed = pd.cut(numeric, bins=bins, labels=labels, right=False)
            out = bucketed.astype(object).where(bucketed.notna(), None)
            return out, out

        return s, s

    # ---- reverse --------------------------------------------------------
    def unmask_text(self, text: str) -> str:
        if not text:
            return text

        def repl(m: re.Match[str]) -> str:
            info = self.tokens.get(m.group(0))
            return info["original"] if info else m.group(0)

        return TOKEN_RE.sub(repl, text)

    def tokenize_text(self, text: str) -> str:
        """Replace known PII values in a user question with their tokens.

        By default only direct identifiers (name/phone/ID/address/...) are
        replaced.  Category values can be opted in with
        ``masking.question_token_types``; replacing common words by default
        makes the question harder for the model to understand.
        """
        if not text:
            return text
        allowed = set(self.settings.get("question_token_types", QUESTION_TOKEN_TYPES))
        mapping: dict[str, str] = {}
        patterns: list[str] = []
        for token, info in self.tokens.items():
            if info.get("type") not in allowed:
                continue
            original = str(info.get("original", ""))
            # Single-character values are too ambiguous for free-text
            # replacement (e.g. "A" in "API"); keep them out.
            if len(original) < 2:
                continue
            pattern = _value_pattern(original)
            if pattern is None:
                continue
            mapping[original] = token
            patterns.append(pattern)
        if not mapping:
            return text
        combined = re.compile(
            TOKEN_RE.pattern + "|" + HASH_TOKEN_RE.pattern + "|" + "|".join(patterns)
        )

        def repl(match: re.Match[str]) -> str:
            value = match.group(0)
            if value.startswith("⟦T:") or value.startswith("⟦H:"):
                return value
            return mapping.get(value, value)

        return combined.sub(repl, text)

    def scrub_text(self, text: str) -> str:
        """Scrub a free-text question before it is sent to the cloud.

        Known values from the workbook are replaced first, then standalone
        phone / email / ID patterns are caught even if they never appeared in
        the data (e.g. the user pastes a phone number into the question).
        """
        if not text:
            return text
        return self._sub_pii(self.tokenize_text(text), "__question__")

    def unmask_dataframe(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        for col in out.columns:
            if is_text_series(out[col]):
                out[col] = out[col].map(
                    lambda v: self.unmask_text(v) if isinstance(v, str) else v
                )
        return out

    def invert_number(self, column: str, value: float) -> float:
        """Invert an affine/scale preview value. Not needed for local execution,
        but useful if the LLM ever echoes a masked number."""
        policy = self.policies.get(column)
        if policy is None:
            raise KeyError(f"未知列：{column}")
        if policy.kind == "affine":
            return (value - policy.params["b"]) / policy.params["a"]
        if policy.kind == "scale":
            return value / policy.params["a"]
        raise ValueError(f"{column} 不是可逆数值变换：{policy.kind}")

    # ---- descriptions for the prompt -----------------------------------
    def schema_table(self, df: pd.DataFrame) -> pd.DataFrame:
        rows = []
        for col in df.columns:
            policy = self.policies.get(col)
            if not policy or policy.kind == "drop":
                # Dropped columns must not leak even their names/metadata.
                continue
            rows.append(
                {
                    "列名": str(col),
                    "原始类型": str(df[col].dtype),
                    "脱敏方式": policy.kind,
                    "语义": policy.ptype,
                    "备注": policy.note,
                }
            )
        return pd.DataFrame(rows)

    def stats_text(
        self,
        preview: pd.DataFrame,
        max_cols: int = 24,
        mode: str | None = None,
    ) -> str:
        mode = (mode or self.settings.get("stats_mode", "shape")).lower()
        if mode not in {"shape", "full"}:
            mode = "shape"

        lines: list[str] = []
        for col in list(preview.columns)[:max_cols]:
            s = preview[col]
            policy = self.policies.get(col)
            kind = policy.kind if policy else ""

            if pd.api.types.is_numeric_dtype(s):
                numeric = pd.to_numeric(s, errors="coerce")
                vals = numeric.dropna()
                if not len(vals):
                    continue

                if mode == "full":
                    lines.append(
                        f"- {col}: min={vals.min():.6g}, p50={vals.median():.6g}, "
                        f"mean={vals.mean():.6g}, max={vals.max():.6g}, std={vals.std():.6g}"
                    )
                    continue

                q1 = float(vals.quantile(0.25))
                q3 = float(vals.quantile(0.75))
                iqr = q3 - q1
                std = float(vals.std()) if len(vals) > 1 else 0.0
                skew = float(vals.skew()) if len(vals) > 2 else 0.0
                if skew > 0.5:
                    shape = "右偏"
                elif skew < -0.5:
                    shape = "左偏"
                else:
                    shape = "近似对称"

                outliers = False
                if iqr > 0:
                    outliers = bool(
                        ((vals < q1 - 1.5 * iqr) | (vals > q3 + 1.5 * iqr)).any()
                    )

                dispersion = f", IQR/std={iqr / std:.3g}" if std > 0 else ""
                extra = ""
                if kind == "scale":
                    p50 = float(vals.median())
                    p95 = float(vals.quantile(0.95))
                    if p50 > 0:
                        extra = f", p95/p50={p95 / p50:.3g}（比例列，比值可比）"

                lines.append(
                    f"- {col}: 非空 {len(vals)}; 唯一值 {int(vals.nunique())}; "
                    f"形态 {shape}{dispersion}; 异常值 {'有' if outliers else '无'}{extra}"
                )
            elif pd.api.types.is_datetime64_any_dtype(s):
                if mode == "full":
                    lines.append(f"- {col}: {s.min()} ~ {s.max()}（已平移）")
                else:
                    span = s.max() - s.min()
                    days = getattr(span, "days", None)
                    span_text = f"{days} 天" if days is not None else str(span)
                    lines.append(
                        f"- {col}: 非空 {int(s.notna().sum())}; "
                        f"唯一值 {int(s.nunique())}; 跨度 {span_text}"
                        "（已平移，绝对日期不可用）"
                    )
            else:
                nunique = int(s.nunique(dropna=True))
                if nunique > 30:
                    lines.append(
                        f"- {col}: 高基数文本/标识（{nunique} 个不同值，已脱敏）"
                    )
                else:
                    vc = s.astype(str).value_counts().head(6)
                    lines.append(
                        "- "
                        + str(col)
                        + ": "
                        + ", ".join(f"{short(k, 24)}({v})" for k, v in vc.items())
                    )
        return "\n".join(lines)

    def policy_summary(self) -> pd.DataFrame:
        rows = []
        for col, p in self.policies.items():
            rows.append(
                {
                    "列名": str(col),
                    "脱敏方式": p.kind,
                    "语义": p.ptype,
                    "风险级别": p.risk_level,
                    "置信度": round(float(p.confidence), 2),
                    "依据": ", ".join(p.evidence),
                    "说明": p.note or KIND_DESC.get(p.kind, ""),
                }
            )
        return pd.DataFrame(rows)
