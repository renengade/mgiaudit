"""Tests for the configurable Agent Harness."""

from __future__ import annotations

from mgiaudit.harness import (
    DEFAULT_HARNESS,
    build_file_harness_instructions,
    build_qa_system_prompt,
    normalise_harness,
    snapshot,
)


def test_normalise_harness_defaults_and_validation():
    assert normalise_harness(None) == DEFAULT_HARNESS
    raw = normalise_harness(
        {
            "preset": "unknown",
            "language": "fr",
            "style": "loud",
            "file_policy": "sometimes",
            "history_messages": 999,
            "allow_general_knowledge": "yes",
            "custom_instructions": "x" * 2500,
        }
    )
    assert raw["preset"] == "balanced"
    assert raw["language"] == "auto"
    assert raw["style"] == "standard"
    assert raw["file_policy"] == "optional"
    assert raw["history_messages"] == 40
    assert raw["allow_general_knowledge"] is True
    assert len(raw["custom_instructions"]) == 2000
    assert normalise_harness({"history_messages": 1})["history_messages"] == 2


def test_qa_prompt_reflects_preset_language_style_and_grounding():
    prompt = build_qa_system_prompt(
        {
            "preset": "data_analyst",
            "language": "en",
            "style": "concise",
            "file_policy": "required",
            "allow_general_knowledge": False,
            "custom_instructions": "只用表格总结。",
        }
    )
    assert "English" in prompt
    assert "300" in prompt
    assert "必须基于用户提供的文件" in prompt
    assert "不得使用外部知识" in prompt
    assert "数据分析预设" in prompt
    assert "只用表格总结。" in prompt


def test_file_harness_instructions_preserve_output_format():
    plan = build_file_harness_instructions(
        {"preset": "data_analyst", "style": "detailed", "language": "zh"}, "plan"
    )
    assert "```python" in plan and "result" in plan
    assert "不得改变上方要求的输出格式" in plan
    assert "数据分析预设" in plan
    direct = build_file_harness_instructions({"language": "en"}, "direct")
    assert "JSON" in direct and "English" in direct
    interpret = build_file_harness_instructions(
        {"allow_general_knowledge": False}, "interpret"
    )
    assert "仅依据给定数据" in interpret


def test_snapshot_omits_custom_text():
    snap = snapshot({"preset": "custom", "custom_instructions": "secret rule"})
    assert snap["preset"] == "custom"
    assert snap["has_custom_instructions"] is True
    assert "custom_instructions" not in snap
