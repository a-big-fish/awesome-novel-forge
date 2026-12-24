"""模型与编排之间的最小结果契约；不是模型自述的完成证明。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


OUTCOMES = ("checkpoint", "needs_author", "blocked", "no_change")
REQUESTED_TRANSITIONS = ("none", "prepare_release_profile", "request_publish")

TASK_ENVELOPE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "PenZhenCodexTaskEnvelope",
    "type": "object",
    "additionalProperties": False,
    "required": ["outcome", "summary", "questions", "requested_transition"],
    "properties": {
        "outcome": {"type": "string", "enum": list(OUTCOMES)},
        "summary": {"type": "string", "minLength": 1, "maxLength": 4000},
        "questions": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "text"],
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 80},
                    "text": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "options": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {"type": "string", "minLength": 1, "maxLength": 300},
                    },
                },
            },
        },
        "requested_transition": {
            "type": "string",
            "enum": list(REQUESTED_TRANSITIONS),
        },
    },
}

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "task_envelope.schema.json"


def write_task_envelope_schema(path: Path | None = None) -> Path:
    target = Path(path) if path else SCHEMA_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(TASK_ENVELOPE_SCHEMA, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def validate_task_envelope(value: Any) -> dict[str, Any]:
    """按与 CLI 输出 schema 相同的字段规则校验；返回规范化浅拷贝。"""

    if not isinstance(value, dict):
        raise ValueError("结果信封必须是 JSON 对象")
    allowed = set(TASK_ENVELOPE_SCHEMA["properties"])
    if set(value) != allowed:
        raise ValueError(f"结果信封字段必须恰为 {sorted(allowed)}")
    outcome = value.get("outcome")
    if outcome not in OUTCOMES:
        raise ValueError("outcome 无效")
    summary = value.get("summary")
    if not isinstance(summary, str) or not (1 <= len(summary.strip()) <= 4000):
        raise ValueError("summary 无效")
    transition = value.get("requested_transition")
    if transition not in REQUESTED_TRANSITIONS:
        raise ValueError("requested_transition 无效")
    questions = value.get("questions")
    if not isinstance(questions, list) or len(questions) > 20:
        raise ValueError("questions 必须是有上限的数组")
    seen: set[str] = set()
    normalized_questions: list[dict[str, Any]] = []
    for question in questions:
        if not isinstance(question, dict) or not set(question).issubset({"id", "text", "options"}):
            raise ValueError("问题条目字段无效")
        qid, text = question.get("id"), question.get("text")
        if not isinstance(qid, str) or not (1 <= len(qid.strip()) <= 80) or qid in seen:
            raise ValueError("问题 id 缺失、重复或过长")
        if not isinstance(text, str) or not (1 <= len(text.strip()) <= 2000):
            raise ValueError("问题 text 无效")
        seen.add(qid)
        item: dict[str, Any] = {"id": qid, "text": text}
        if "options" in question:
            options = question["options"]
            if (
                not isinstance(options, list)
                or len(options) > 12
                or any(not isinstance(option, str) or not (1 <= len(option.strip()) <= 300) for option in options)
            ):
                raise ValueError("问题 options 无效")
            item["options"] = list(options)
        normalized_questions.append(item)
    if outcome == "needs_author" and not normalized_questions:
        raise ValueError("needs_author 必须带至少一个有效问题")
    return {
        "outcome": outcome,
        "summary": summary,
        "questions": normalized_questions,
        "requested_transition": transition,
    }


def parse_task_envelope(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("结果信封不是有效 JSON") from exc
    return validate_task_envelope(value)
