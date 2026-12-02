"""电商视频生成的「场景目录」：每个场景是一份分镜规划规则。

A scenario says what the film is for (goal), the beat structure and each beat's
duty, who may appear on screen, how captions / voice-over should sound and a
suggested length. The planner turns it into one block of instructions; the old
four film types (``FILM_TYPES``) are folded into scenarios through ``legacy``
so existing projects and API callers keep working.

Rules live in ``data/ecom_video_scenarios.json`` and are validated on load.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

_FILE = Path(__file__).parent / "data" / "ecom_video_scenarios.json"

# 没指定场景、也没有旧片型时的默认场景（与旧默认片型「抖音演示带货」一致）
DEFAULT_SCENARIO = "demo"


@dataclass(frozen=True)
class Beat:
    role: str
    duty: str


@dataclass(frozen=True)
class Scenario:
    id: str
    group: str
    title: str
    summary: str
    goal: str
    people: str
    voiceover: bool
    tone: str
    seconds: tuple[int, int]
    shots: int
    pace: str
    legacy: str | None
    structure: tuple[Beat, ...]
    placeholder: str

    def public(self, group_title: str) -> dict[str, Any]:
        """What the page needs to render the catalogue entry and the create box."""
        return {
            "id": self.id,
            "group": self.group,
            "group_title": group_title,
            "title": self.title,
            "summary": self.summary,
            "goal": self.goal,
            "voiceover": self.voiceover,
            "seconds": list(self.seconds),
            "shots": self.shots,
            "pace": self.pace,
            "roles": [beat.role for beat in self.structure],
            "placeholder": self.placeholder,
        }


def _text(raw: dict[str, Any], key: str, limit: int) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"scenario {raw.get('id')!r}: bad {key}")
    return value.strip()


def _parse(raw: dict[str, Any], groups: set[str]) -> Scenario:
    seconds = raw.get("seconds")
    if (
        not isinstance(seconds, list)
        or len(seconds) != 2
        or not all(isinstance(s, int) for s in seconds)
        or not 5 <= seconds[0] <= seconds[1] <= 120
    ):
        raise ValueError(f"scenario {raw.get('id')!r}: bad seconds")
    structure = raw.get("structure")
    if not isinstance(structure, list) or not 2 <= len(structure) <= 10:
        raise ValueError(f"scenario {raw.get('id')!r}: bad structure")
    beats = tuple(
        Beat(_text(item, "role", 12), _text(item, "duty", 120)) for item in structure
    )
    shots = raw.get("shots")
    if not isinstance(shots, int) or not 1 <= shots <= 10:
        raise ValueError(f"scenario {raw.get('id')!r}: bad shots")
    if raw.get("group") not in groups:
        raise ValueError(f"scenario {raw.get('id')!r}: unknown group")
    if raw.get("pace") not in {"fast", "normal"}:
        raise ValueError(f"scenario {raw.get('id')!r}: bad pace")
    legacy = raw.get("legacy")
    return Scenario(
        id=_text(raw, "id", 24),
        group=str(raw["group"]),
        title=_text(raw, "title", 12),
        summary=_text(raw, "summary", 40),
        goal=_text(raw, "goal", 120),
        people=_text(raw, "people", 120),
        voiceover=bool(raw.get("voiceover")),
        tone=_text(raw, "tone", 120),
        seconds=(seconds[0], seconds[1]),
        shots=shots,
        pace=str(raw["pace"]),
        legacy=legacy if isinstance(legacy, str) and legacy else None,
        structure=beats,
        placeholder=_text(raw, "placeholder", 80),
    )


@lru_cache(maxsize=1)
def _load() -> tuple[dict[str, str], dict[str, Scenario]]:
    data = json.loads(_FILE.read_text("utf-8"))
    groups = {str(g["id"]): str(g["title"]) for g in data["groups"]}
    scenarios: dict[str, Scenario] = {}
    for raw in data["scenarios"]:
        item = _parse(raw, set(groups))
        if item.id in scenarios:
            raise ValueError(f"duplicate scenario {item.id}")
        scenarios[item.id] = item
    legacy = [s.legacy for s in scenarios.values() if s.legacy]
    if len(legacy) != len(set(legacy)):
        raise ValueError("two scenarios claim the same legacy film type")
    if DEFAULT_SCENARIO not in scenarios:
        raise ValueError("default scenario missing")
    return groups, scenarios


def groups() -> dict[str, str]:
    return dict(_load()[0])


def all_scenarios() -> list[Scenario]:
    return list(_load()[1].values())


def get(scenario_id: str | None) -> Scenario | None:
    return _load()[1].get(str(scenario_id or ""))


def from_legacy(film_type: str | None) -> Scenario | None:
    """The scenario an old film type (``douyin_demo`` …) was folded into."""
    if not film_type:
        return None
    return next((s for s in all_scenarios() if s.legacy == film_type), None)


def resolve(scenario_id: str | None, film_type: str | None = None) -> Scenario:
    """Scenario for a project: explicit id, else the old film type, else default."""
    found = get(scenario_id) or from_legacy(film_type)
    return found or _load()[1][DEFAULT_SCENARIO]


def catalog() -> list[dict[str, Any]]:
    titles = groups()
    return [item.public(titles[item.group]) for item in all_scenarios()]


def suggested_count(scenario: Scenario, segment: int) -> int:
    """How many segments fill the scenario's suggested length at ``segment`` s each."""
    middle = (scenario.seconds[0] + scenario.seconds[1]) / 2
    return max(1, min(10, round(middle / max(1, segment))))


VOICEOVER_RULE = (
    "口播：每个分镜另写 voiceover（这一段主播要说的口播文案，按每秒约 4 个字"
    "控制长度，前后连起来是一段完整的口播稿：开头抛钩子、中间讲卖点、结尾号召"
    "下单）。画面里人物不开口说话、不对口型，video_prompt 写明「人物闭口，无人声，"
    "只有环境音」。"
)


def plan_brief(scenario: Scenario) -> str:
    """The scenario's rules as one block of planner instructions."""
    beats = "\n".join(
        f"  {index}. {beat.role}：{beat.duty}"
        for index, beat in enumerate(scenario.structure, start=1)
    )
    lines = [
        f"场景：{scenario.title}（{dict(groups())[scenario.group]}）",
        f"目标：{scenario.goal}",
        f"结构（共 {len(scenario.structure)} 步，role 优先用这里的名字）：\n{beats}",
        f"人物：{scenario.people}",
        f"字幕文案口吻：{scenario.tone}",
        f"建议成片时长：{scenario.seconds[0]}–{scenario.seconds[1]} 秒。",
    ]
    if scenario.voiceover:
        lines.append(VOICEOVER_RULE)
    return "\n".join(lines)


SILENT_PEOPLE = "如有人物出镜：人物不说话，不对口型，嘴部自然闭合或微笑。"


def video_suffix(scenario: Scenario | None) -> str:
    """Extra words for every clip prompt: people never talk on screen.

    Models that output sound move people's lips when it is on; no product shot
    is meant to be spoken (the 口播带货 lines are dubbed afterwards), so every
    scenario, and free creation / benchmark without one, says so.
    """
    if scenario is not None and scenario.voiceover:
        return "人物闭口不说话，不对口型，无人声，只保留环境音。"
    return SILENT_PEOPLE
