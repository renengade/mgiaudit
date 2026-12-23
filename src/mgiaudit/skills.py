"""Built-in and workspace skills for the Agent Harness.

Skills are short, on-demand instruction playbooks. They are only injected when
referenced by `/skill <id> <question>` or the request's ``skills`` list, keeping
the base system prompt small (the same on-demand principle as OpenCode skills
and Pi Roam's prompt/instructions split).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

MAX_SKILL_FILE_BYTES = 32 * 1024
MAX_SKILL_BODY_CHARS = 6000
MAX_SELECTED_SKILLS = 3
SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
SKILL_COMMAND_RE = re.compile(
    r"^\s*/skill\b(?:\s+([A-Za-z0-9_-]+))?(?:[ \t]+([\s\S]*))?$",
    re.IGNORECASE,
)

BUILTIN_SKILLS: dict[str, dict[str, Any]] = {
    "reconcile": {
        "name": "对账差异",
        "description": "比较两张表或两组键值，列出匹配、缺失与差异字段，适合对账单/台账核对。",
        "triggers": ["对账", "核对", "差异", "reconcile", "匹配"],
        "content": """\
工作流：对账差异
1. 明确对账主键（订单号/账号/日期等）、比对字段与口径；若用户未给出且无法从列名确定，先在 narrative 中说明假设。
2. 在本机代码/数据上做全量比较（不要抽样猜结论）：区分仅左表、仅右表、双方都有但字段不一致三类差异。
3. 汇总部分给出总数、匹配数、差异数与各差异类型的计数；明细部分给出关键主键与差异字段（避免无必要的整表倾倒）。
4. 检查重复主键、空值、类型/格式不一致（如文本数字与数值、日期格式）造成的假差异，并单列说明。
5. 结论只陈述数据中可核对的事实；无法判断业务原因时写成“需人工复核”，不要臆测。
6. 如果 Harness 开启引用，使用 `【依据：工作表=…；列=…；筛选/范围=…】` 标注计算依据。""",
    },
    "anomaly": {
        "name": "异常值排查",
        "description": "基于相对分布与稳健统计定位异常记录，输出原因假设与复核建议。",
        "triggers": ["异常", "离群", "偏离", "anomaly", "outlier"],
        "content": """\
工作流：异常值排查
1. 先说明用于判定异常的相对统计口径（如分位数、中位数偏离、排名、分组内相对水平），不要把脱敏域的绝对值当业务阈值。
2. 需要业务阈值/费率/日期边界时只使用本地 params/rules 或结果表中的明确字段；不得硬编码臆造阈值。
3. 在本地对原始数据执行计算，列出异常记录的主键、关键指标、与对照组的差异及所在工作表/列。
4. 对每个异常给出可能原因（数据质量问题、口径差异、真实业务波动）与下一步人工复核建议；不要写成审计定性。
5. 注意样本量与小样本分组，避免把随机波动当作异常；必要时提示增加维度或样本。
6. 如果 Harness 开启引用，使用 `【依据：工作表=…；列=…；筛选/范围=…】` 标注依据。""",
    },
    "audit-review": {
        "name": "审计复核",
        "description": "证据优先的复核回答：结论、依据、限制与需人工复核事项分列。",
        "triggers": ["审计", "复核", "审计证据", "audit", "review"],
        "content": """\
工作流：审计复核
1. 输出结构固定为四段：①结论摘要（先结论）；②证据与计算依据（逐条对应工作表/列/筛选/结果字段）；③限制与异常说明（样本范围、口径、未覆盖项）；④建议与需人工复核事项。
2. 每个结论都必须能从给定文件或本地计算结果复核；不能确认的内容明确写“无法从现有数据确认”，不得编造。
3. 不引用脱敏域的绝对数值作为业务事实；数值以本地还原结果或结果表字段为准。
4. 结论用“线索/迹象/需复核”等审慎措辞，不直接下审计定性；区分事实、推断与建议。
5. 如存在小样本、缺失值、口径不一致、重复记录，必须在“限制与异常说明”中提示。
6. 优先使用 `【依据：工作表=…；列=…；筛选/范围=…】` 标注证据。""",
    },
    "summary-report": {
        "name": "汇总汇报",
        "description": "面向汇报的精炼摘要：核心发现、关键数据点与行动建议。",
        "triggers": ["汇报", "总结", "摘要", "汇总", "summary", "report"],
        "content": """\
工作流：汇总汇报
1. 先给出一句话核心结论，再列 3–5 条关键发现；每条发现尽量包含可核对的数据点或范围。
2. 使用结果表中的字段名与口径，避免堆砌原始行；必要时用简洁 Markdown 表格呈现分组汇总。
3. 区分“事实/结果”与“建议/下一步”；没有数据支持的建议要明确是建议而非结论。
4. 保持在 Harness 风格限制内（简洁/标准/详细）；不要寒暄、不要复述完整问题。
5. 若数据存在明显限制或缺口，用一行“限制”提示，不要隐藏。""",
    },
    "field-check": {
        "name": "字段口径确认",
        "description": "检查列类型、缺失、唯一值、样例与脱敏策略，帮助确认识别字段和口径。",
        "triggers": ["字段", "列名", "口径", "缺失", "field", "schema"],
        "content": """\
工作流：字段口径确认
1. 梳理每个字段的名称、类型、非空数量、唯一值数量、示例形态与可能的业务含义；仅依据列名/统计/样例，不要臆造业务定义。
2. 标记疑似主键、日期、金额、比率、分类、自由文本、联系方式/身份证件等敏感字段；说明判断依据。
3. 对疑似口径问题（类型混杂、前导零、重复列名、日期偏移、缺失异常）逐条列出，并给出确认问题清单。
4. 如建议脱敏策略，只给建议（Token/文本脱敏/缩放/日期平移/保留等），实际策略由本地策略配置决定。
5. 不输出未经验证的原值推断；涉及样例时保持脱敏后的形态。""",
    },
}


def _default_meta(skill_id: str) -> dict[str, Any]:
    return {
        "id": skill_id,
        "name": skill_id,
        "description": "",
        "triggers": [],
        "source": "builtin",
        "path": "",
    }


def _builtin_meta(skill_id: str) -> dict[str, Any]:
    item = BUILTIN_SKILLS[skill_id]
    return {
        "id": skill_id,
        "name": str(item.get("name") or skill_id),
        "description": str(item.get("description") or ""),
        "triggers": list(item.get("triggers") or []),
        "source": "builtin",
        "path": "",
    }


def parse_skill_markdown(text: str, fallback_id: str) -> dict[str, Any] | None:
    raw = str(text or "").replace("\r\n", "\n").replace("\x00", "")
    meta: dict[str, str] = {}
    body = raw
    if raw.startswith("---\n"):
        end = raw.find("\n---", 4)
        if end != -1:
            header = raw[4:end]
            body = raw[end + 4 :].lstrip("\n")
            for line in header.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip().lower()
                value = value.strip()
                if key and value:
                    meta[key] = value
    skill_id = (meta.get("id") or fallback_id or "").strip().lower()
    if not SKILL_ID_RE.match(skill_id):
        return None
    body = body.strip()
    if not body:
        return None
    triggers_raw = meta.get("triggers") or meta.get("trigger") or ""
    triggers = [
        part.strip().strip("[]")
        for part in re.split(r"[,，;；]", triggers_raw)
        if part.strip().strip("[]")
    ]
    return {
        "id": skill_id,
        "name": meta.get("name") or skill_id,
        "description": meta.get("description") or "",
        "triggers": [t for t in triggers if t],
        "body": body,
    }


def _workspace_skill_paths(root: Path) -> list[tuple[str, Path]]:
    base = root / ".mgiaudit" / "skills"
    if not base.is_dir():
        return []
    paths: list[tuple[str, Path]] = []
    try:
        direct = sorted(base.glob("*.md"))
    except OSError:
        direct = []
    for path in direct:
        paths.append((path.stem, path))
    try:
        nested = sorted(base.glob("*/SKILL.md"))
    except OSError:
        nested = []
    for path in nested:
        paths.append((path.parent.name, path))
    return paths


def discover_workspace_skills(root: str | Path) -> list[dict[str, Any]]:
    root_path = Path(root)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fallback_id, path in _workspace_skill_paths(root_path):
        if len(found) >= 50:
            break
        try:
            raw = path.read_bytes()[:MAX_SKILL_FILE_BYTES]
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            continue
        parsed = parse_skill_markdown(text, fallback_id)
        if parsed is None or parsed["id"] in seen:
            continue
        seen.add(parsed["id"])
        try:
            rel = str(path.relative_to(root_path))
        except ValueError:
            rel = path.name
        found.append(
            {
                "id": parsed["id"],
                "name": parsed["name"],
                "description": parsed["description"],
                "triggers": parsed["triggers"],
                "source": "workspace",
                "path": rel,
            }
        )
    return found


def list_skills(root: str | Path | None = None) -> list[dict[str, Any]]:
    builtins = [_builtin_meta(skill_id) for skill_id in BUILTIN_SKILLS]
    workspace = discover_workspace_skills(root) if root is not None else []
    return workspace + builtins


def load_skill(root: str | Path | None, skill_id: str) -> dict[str, Any] | None:
    wanted = str(skill_id or "").strip().lower()
    if not SKILL_ID_RE.match(wanted):
        return None
    if root is not None:
        root_path = Path(root)
        for fallback_id, path in _workspace_skill_paths(root_path):
            try:
                raw = path.read_bytes()[:MAX_SKILL_FILE_BYTES]
                text = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            parsed = parse_skill_markdown(text, fallback_id)
            if parsed is None or parsed["id"] != wanted:
                continue
            body = parsed["body"][:MAX_SKILL_BODY_CHARS].rstrip()
            return {
                "id": parsed["id"],
                "name": parsed["name"],
                "description": parsed["description"],
                "content": body,
                "source": "workspace",
            }
    builtin = BUILTIN_SKILLS.get(wanted)
    if builtin is None:
        return None
    return {
        "id": wanted,
        "name": str(builtin.get("name") or wanted),
        "description": str(builtin.get("description") or ""),
        "content": str(builtin.get("content") or "")[:MAX_SKILL_BODY_CHARS],
        "source": "builtin",
    }


def resolve_skills(
    root: str | Path | None,
    requested: Any,
    question: str,
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Parse ``/skill <id> <question>`` and requested skill ids.

    Returns ``(clean_question, selected_skills, warnings)``.
    """
    clean = str(question or "")
    warnings: list[str] = []
    ids: list[str] = []
    match = SKILL_COMMAND_RE.match(clean.strip())
    if match:
        skill_id = (match.group(1) or "").strip().lower()
        rest = (match.group(2) or "").strip()
        if not skill_id:
            raise ValueError("用法：/skill <技能ID> <问题>")
        skill = load_skill(root, skill_id)
        if skill is None:
            available = ", ".join(item["id"] for item in list_skills(root))
            raise ValueError(f"未找到技能 `{skill_id}`。可用技能：{available}")
        if not rest:
            raise ValueError("请在 /skill <技能ID> 后输入问题。")
        ids.append(skill_id)
        clean = rest

    if isinstance(requested, str):
        requested_items = [requested]
    elif isinstance(requested, list):
        requested_items = [str(item) for item in requested]
    else:
        requested_items = []
    for item in requested_items:
        skill_id = item.strip().lower()
        if not skill_id or skill_id in ids:
            continue
        skill = load_skill(root, skill_id)
        if skill is None:
            warnings.append(f"忽略未知技能：{skill_id}")
            continue
        ids.append(skill_id)

    selected: list[dict[str, Any]] = []
    for skill_id in ids[:MAX_SELECTED_SKILLS]:
        skill = load_skill(root, skill_id)
        if skill is not None:
            selected.append(skill)
    if len(ids) > MAX_SELECTED_SKILLS:
        warnings.append(f"一次最多加载 {MAX_SELECTED_SKILLS} 个技能，其余已忽略。")
    return clean, selected, warnings


def build_skill_clause(skills: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for skill in skills:
        content = str(skill.get("content") or "").strip()
        if not content:
            continue
        name = str(skill.get("name") or skill.get("id") or "")
        skill_id = str(skill.get("id") or "")
        source = str(skill.get("source") or "builtin")
        parts.append(
            f"技能 `{skill_id}`（{name}，来源：{source}；优先级低于输出契约与隐私边界）：\n{content}"
        )
    return "\n\n".join(parts)
