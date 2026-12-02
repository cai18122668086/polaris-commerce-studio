"""One-response English captions bound to the verified Chinese caption spans."""

import json
from copy import deepcopy
from typing import Any

from .fonts import style_number


def bilingual(template_id: str | None) -> bool:
    return template_id is not None and style_number(template_id) in (1, 2)


def augment_request(body: dict[str, Any]) -> dict[str, Any]:
    messages = deepcopy(body["messages"])
    messages[0]["content"] += (
        "\n此模板为中英双语。请在现有JSON顶层另加 kaipai_translations 数组，"
        "为 captions 中每条字幕使用同一 first_token_id 和 last_token_id，"
        "并给出简洁自然的英文翻译 text。"
        "完全沿用字幕分段和词点。翻译单行不超过120字符。请对语义完整的相邻分句分条保留。"
    )
    return {**body, "messages": messages}


def accept(raw: dict[str, Any], plan: dict[str, Any]) -> list[dict[str, str]]:
    expected = {
        (row["first_token_id"], row["last_token_id"])
        for row in plan.get("captions") or []
    }
    records = raw.get("kaipai_translations")
    if not expected or not isinstance(records, list) or len(records) != len(expected):
        raise ValueError(
            "Bilingual captions require a translation for every spoken span"
        )
    translations = {}
    for row in records:
        if not isinstance(row, dict) or row.keys() != {
            "first_token_id",
            "last_token_id",
            "text",
        }:
            raise ValueError("Invalid English caption fields")
        if not all(isinstance(value, str) for value in row.values()):
            raise ValueError("Invalid English caption text or span")
        key = row["first_token_id"], row["last_token_id"]
        text = row["text"].strip()
        if (
            key not in expected
            or key in translations
            or not 0 < len(text) <= 120
            or any(ord(character) < 32 for character in text)
        ):
            raise ValueError("English caption does not match a unique spoken span")
        translations[key] = text
    return [
        {
            "first_token_id": first,
            "last_token_id": last,
            "text": translations[first, last],
        }
        for first, last in expected_order(plan)
    ]


def expected_order(plan: dict[str, Any]) -> list[tuple[str, str]]:
    return [(row["first_token_id"], row["last_token_id"]) for row in plan["captions"]]


def from_saved_response(
    response: dict[str, Any], plan: dict[str, Any]
) -> list[dict[str, str]]:
    return accept(json.loads(response["content"]), plan)
