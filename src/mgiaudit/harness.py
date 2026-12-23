"""Agent harness: configurable constraints for desktop chat and file answers.

The harness controls the system prompt, reply language/style, file policy,
history window, grounding policy and optional custom instructions. It is
passed to both the pure-QA path and the file analysis path (``agent.analyze``).
"""

from __future__ import annotations

from typing import Any

DEFAULT_HARNESS: dict[str, Any] = {
    "preset": "balanced",
    "language": "auto",
    "style": "standard",
    "file_policy": "optional",
    "history_messages": 20,
    "allow_general_knowledge": True,
    "custom_instructions": "",
}

PRESETS = ("balanced", "data_analyst", "concise", "custom")


def normalise_harness(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    preset = str(raw.get("preset") or DEFAULT_HARNESS["preset"]).strip().lower()
    if preset not in PRESETS:
        preset = DEFAULT_HARNESS["preset"]
    language = str(raw.get("language") or DEFAULT_HARNESS["language"]).strip().lower()
    if language not in {"auto", "zh", "en"}:
        language = DEFAULT_HARNESS["language"]
    style = str(raw.get("style") or DEFAULT_HARNESS["style"]).strip().lower()
    if style not in {"concise", "standard", "detailed"}:
        style = DEFAULT_HARNESS["style"]
    file_policy = (
        str(raw.get("file_policy") or DEFAULT_HARNESS["file_policy"]).strip().lower()
    )
    if file_policy not in {"optional", "preferred", "required"}:
        file_policy = DEFAULT_HARNESS["file_policy"]
    try:
        history = int(raw.get("history_messages", DEFAULT_HARNESS["history_messages"]))
    except (TypeError, ValueError):
        history = int(DEFAULT_HARNESS["history_messages"])
    history = max(2, min(40, history))
    allow_raw = raw.get(
        "allow_general_knowledge", DEFAULT_HARNESS["allow_general_knowledge"]
    )
    allow_general = (
        allow_raw
        if isinstance(allow_raw, bool)
        else bool(DEFAULT_HARNESS["allow_general_knowledge"])
    )
    custom = str(raw.get("custom_instructions") or "").replace("\r\n", "\n").strip()
    if len(custom) > 2000:
        custom = custom[:2000].rstrip()
    return {
        "preset": preset,
        "language": language,
        "style": style,
        "file_policy": file_policy,
        "history_messages": history,
        "allow_general_knowledge": allow_general,
        "custom_instructions": custom,
    }


def snapshot(raw: Any) -> dict[str, Any]:
    """Persistable/renderable summary stored on assistant turns (no custom text)."""
    harness = normalise_harness(raw)
    return {
        "preset": harness["preset"],
        "language": harness["language"],
        "style": harness["style"],
        "file_policy": harness["file_policy"],
        "history_messages": harness["history_messages"],
        "allow_general_knowledge": harness["allow_general_knowledge"],
        "has_custom_instructions": bool(harness["custom_instructions"]),
    }


def _language_clause(harness: dict[str, Any], *, for_file: bool = False) -> str:
    language = harness["language"]
    if language == "zh":
        if for_file:
            return "说明文字与 narrative 使用简体中文；代码、JSON 字段名和标识符除外。"
        return "请始终使用简体中文回答。"
    if language == "en":
        if for_file:
            return "Write explanations and narratives in English; keep code, JSON field names and identifiers unchanged."
        return "Always respond in English."
    if for_file:
        return (
            "除代码、JSON 字段名与标识符外，说明文字与 narrative 跟随用户提问的语言。"
        )
    return "使用与用户输入相同的语言回答。"


def _style_clause(harness: dict[str, Any], *, for_file: bool = False) -> str:
    style = harness["style"]
    if style == "concise":
        if for_file:
            return "narrative 与说明保持简洁：先结论后要点，避免冗长过程，尽量控制在 300 字以内。"
        return "回答保持简洁：先结论后关键依据/建议，尽量不超过 300 字，不要寒暄或重复问题。"
    if style == "detailed":
        if for_file:
            return "narrative 可以较详细，说明分析依据、结果解读、注意事项与建议。"
        return "回答可以较详细，包含分析思路、依据、注意事项与建议。"
    if for_file:
        return "narrative 条理清晰，先结论后依据/建议，篇幅适中。"
    return "回答条理清晰、先结论后依据/建议，篇幅适中。"


def _file_policy_clause(harness: dict[str, Any]) -> str:
    policy = harness["file_policy"]
    if policy == "required":
        return "必须基于用户提供的文件回答；不得脱离文件自行编造。"
    if policy == "preferred":
        return "若用户已提供文件，请优先依据文件回答；若未提供文件且问题涉及具体数据，请提示用户通过 @ 添加文件。"
    return "如问题需要具体数据文件才能回答，请提示用户通过 @ 添加文件。"


def _grounding_clause(harness: dict[str, Any], *, for_file: bool = False) -> str:
    if harness["allow_general_knowledge"]:
        if for_file:
            return "涉及数据时必须依据给定数据与本地计算结果，不得编造不存在的列、数值或结论。"
        return "可以结合通用知识，但涉及具体数据时必须以提供的文件与本地结果为准，不得编造数据。"
    if for_file:
        return "仅依据给定数据、统计结果与本地计算输出作答；不得引入外部知识或猜测；信息不足时明确说明。"
    return "仅依据已提供的文件、结果预览与会话上下文作答；不得使用外部知识或猜测；信息不足时明确说明无法确认。"


def _preset_clause(
    harness: dict[str, Any], context: str, *, for_file: bool = False
) -> str:
    preset = harness["preset"]
    if preset == "data_analyst":
        if for_file:
            return (
                "数据分析预设：围绕输入文件的工作表、列与用户问题作答，引用工作表/列名/结果字段作为依据；"
                "不要把脱敏域数值当作真实业务值，本地还原值以本地结果为准。"
            )
        return (
            "数据分析预设：回答时尽量引用输入文件的工作表、列名、结果预览字段或会话上下文中的依据；"
            "不要把脱敏域数值当作真实业务值，本地还原值需以本地结果为准。"
        )
    if preset == "concise":
        if for_file:
            return "简洁预设：narrative 只保留核心结论与少量关键依据，不输出无关解释。"
        return "简洁预设：只输出必要内容，不输出与问题无关的解释或客套。"
    if preset == "custom":
        return "自定义预设：优先遵循下方的用户自定义 Harness 指令，同时保持原有输出格式与隐私边界。"
    return "标准预设：回答准确、可执行，并明确区分文件依据与通用建议。"


def build_qa_system_prompt(raw: Any) -> str:
    harness = normalise_harness(raw)
    base = "你是 mgiaudit 本地数据分析助手。"
    if harness["preset"] == "data_analyst":
        base = "你是 mgiaudit 本地数据分析助手，擅长基于用户提供的本地文件准确回答数据问题。"
    elif harness["preset"] == "concise":
        base = "你是 mgiaudit 本地数据分析助手。回答必须简短、直接、要点化。"
    parts = [
        base,
        _language_clause(harness),
        _style_clause(harness),
        _file_policy_clause(harness),
        _grounding_clause(harness),
        _preset_clause(harness, "qa"),
    ]
    custom = harness["custom_instructions"]
    if custom:
        parts.append(
            "用户自定义 Harness 指令（不得违反隐私边界与本地脱敏要求）：\n" + custom
        )
    return "\n".join(part for part in parts if part)


def build_file_harness_instructions(raw: Any, context: str) -> str:
    """Instructions appended to ``SYSTEM_PLAN`` / ``SYSTEM_DIRECT`` / ``SYSTEM_INTERPRET``."""
    harness = normalise_harness(raw)
    context = context if context in {"plan", "direct", "interpret"} else "interpret"
    if context == "plan":
        intro = (
            "以下 Harness 约束只影响代码块外的说明文字与规划原则，"
            "不得改变上方要求的输出格式（只输出一个 ```python 代码块，最终结果赋给 result）。"
        )
    elif context == "direct":
        intro = (
            "以下 Harness 约束不得改变上方要求：只输出一个 JSON 对象，"
            "narrative/columns/rows 结构保持不变；约束主要作用于 narrative 与判断依据。"
        )
    else:
        intro = "以下 Harness 约束作用于 narrative 与说明文字，不改变其他输出结构与本地还原流程。"
    parts = [
        intro,
        _language_clause(harness, for_file=True),
        _style_clause(harness, for_file=True),
        _grounding_clause(harness, for_file=True),
        "本题已提供输入文件：结论必须基于该文件与本地计算结果。",
        _preset_clause(harness, context, for_file=True),
    ]
    custom = harness["custom_instructions"]
    if custom:
        parts.append(
            "用户自定义 Harness 指令（不得违反隐私边界与本地脱敏要求）：\n" + custom
        )
    return "\n".join(part for part in parts if part)
