"""MG time avoidance (``mg-windows/1``, route A decision 8 = option b).

MG cards are only scheduled while the presenter fills the frame and no
template information card is on screen. Both are computed per video, never
from fixed durations:

* **Card windows** come from the compiled render input of this video (the
  saved plan after the timing policy): opening title, materials, points,
  feature phrases, conclusion, chapter entries and comparisons, each widened
  by ``LEAD_MS`` / ``TAIL_MS`` so entry and exit animations are covered. List
  cards (points, features) occupy the screen from their first to last item.
  This also covers templates that paint cards into their background layer,
  which the layer timeline cannot see.
* **Presenter fill** is measured on the finished render: the bihuo layer
  timeline (``layers-timeline.jsonl``) or the apple-minimal frame
  measurements (``frame-measurements.json``). A frame counts as full when the
  presenter's visible box covers at least ``FULL_AREA`` of the frame.

``TEMPLATE_POLICIES`` declares, per template, which plan sections are drawn as
cards and where presenter fill is measured. Templates whose presenter always
sits in a small window are declared ``window``: they never get MG time
(measured on every dev render, 11-29) and the UI says so in advance.

When the free time is short the number of cues is reduced (``budget``); with
no free time nothing is added. Neither case is an error.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

VERSION = "mg-windows/1"
LEAD_MS = 400
TAIL_MS = 600
FULL_AREA = 0.6
MIN_SLOT_MS = 1600
MIN_FIT_MS = 1200
MIN_SPEECH_MS = 600
# Face width / frame width: full-frame presenters measured 0.28-0.50, windowed
# presenters 0.10-0.23 on dev renders of 9 templates (11-29).
FACE_FULL = 0.26
FACE_STEP_S = 0.5
MS_PER_CUE = 6000
APPLE_TEMPLATE = "apple-minimal-v1"
SECTIONS = (
    "opening",
    "materials",
    "points",
    "features",
    "conclusion",
    "chapters",
    "comparisons",
)
PresenterMode = Literal["measured", "window"]
Window = tuple[int, int]

# The presenter never reaches FULL_AREA on these templates (app windows,
# rounded presenter windows); measured on every dev render, 11-29.
PRESENTER_WINDOW_TEMPLATES = frozenset(
    {"bihuo-02-v1", "bihuo-03-v1", "bihuo-04-v1", "bihuo-09-v1", "bihuo-24-v1"}
)
BIHUO_TEMPLATES = (
    "bihuo-02-v1",
    "bihuo-03-v1",
    "bihuo-04-v1",
    "bihuo-08-v1",
    "bihuo-09-v1",
    "bihuo-10-v1",
    "bihuo-11-v1",
    "bihuo-13-v1",
    "bihuo-14-v1",
    "bihuo-15-v1",
    "bihuo-16-v1",
    "bihuo-19-v1",
    "bihuo-23-v1",
    "bihuo-24-v1",
    "bihuo-26-v1",
    "bihuo-27-v1",
    "bihuo-28-v1",
    "bihuo-29-v1",
    "bihuo-32-v1",
    "bihuo-33-v1",
    "bihuo-34-v1",
    "bihuo-36-v1",
    "bihuo-40-v1",
    "bihuo-47-v1",
    "bihuo-48-v1",
)
TEMPLATE_POLICIES: dict[str, dict[str, Any]] = {
    **{
        template_id: {
            "presenter": "window"
            if template_id in PRESENTER_WINDOW_TEMPLATES
            else "measured",
            "measurement": "layers-timeline.jsonl",
            "cards": SECTIONS,
        }
        for template_id in BIHUO_TEMPLATES
    },
    APPLE_TEMPLATE: {
        "presenter": "measured",
        "measurement": "frame-measurements.json",
        "cards": SECTIONS,
    },
}
_PRESENTER_ROLES = ("presenter", "presenter_window")


def policy(template_id: str | None) -> dict[str, Any] | None:
    return TEMPLATE_POLICIES.get(template_id or "")


def _ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value) * 1000)


def _span(row: Any, start: str = "start", end: str = "end") -> Window | None:
    if not isinstance(row, dict):
        return None
    first, last = _ms(row.get(start)), _ms(row.get(end))
    if first is None or last is None or last < first:
        return None
    return first, last


def _group(rows: Any) -> Window | None:
    spans = [span for row in rows or [] if (span := _span(row))]
    return (min(s[0] for s in spans), max(s[1] for s in spans)) if spans else None


CARD_PLAN_KEYS = (
    "opening_end",
    "materials",
    "points",
    "features",
    "conclusion",
    "chapters",
    "comparisons",
)


def card_plan(resolved: dict[str, Any] | None) -> dict[str, Any] | None:
    """The timed plan sections a suite compiler received (seconds).

    Recorded by the worker for every suite template, because most suite
    runtimes compile them into their own config shape and do not keep them.
    """
    if not isinstance(resolved, dict):
        return None
    keep = {key: resolved.get(key) for key in CARD_PLAN_KEYS}
    keep["materials"] = [
        {"start": row.get("start"), "end": row.get("end")}
        for row in resolved.get("materials") or []
        if isinstance(row, dict)
    ]
    for key in ("points", "features"):
        keep[key] = [
            {"start": row.get("start"), "end": row.get("end")}
            for row in resolved.get(key) or []
            if isinstance(row, dict)
        ]
    return keep


def plan_card_windows(
    template_id: str | None,
    config: dict[str, Any],
    recorded: dict[str, Any] | None = None,
) -> list[tuple[int, int, str]]:
    """Raw (unbuffered) card windows of this video, in milliseconds.

    ``recorded`` = :func:`card_plan` saved with the MG request; else the
    compiled config's ``resolved_plan`` (templates that keep it).
    """
    rule = policy(template_id)
    if rule is None:
        return []
    windows: list[tuple[int, int, str]] = []
    if template_id == APPLE_TEMPLATE:
        if opening := _ms(config.get("opening_end")):
            windows.append((0, opening, "opening"))
        for row in config.get("information") or []:
            if span := _span(row):
                windows.append((*span, f"information:{row.get('component')}"))
        for row in config.get("media") or []:
            key = "render_from" if "render_from" in row else "start"
            if span := _span(row, key):
                windows.append((*span, "materials"))
        return windows
    plan = recorded or config.get("resolved_plan") or {}
    cards = rule["cards"]
    if "opening" in cards and (opening := _ms(plan.get("opening_end"))):
        windows.append((0, opening, "opening"))
    if "materials" in cards:
        # The resolved plan holds every material in seconds (the compiled
        # config's own copy uses template-specific units).
        for row in plan.get("materials") or []:
            if span := _span(row):
                windows.append((*span, "materials"))
    for section in ("points", "features"):
        if section in cards and (span := _group(plan.get(section))):
            windows.append((*span, section))
    ending = plan.get("conclusion")
    ending = ending if isinstance(ending, dict) else {}
    if "conclusion" in cards and (
        span := _group([ending.get("first"), ending.get("second")])
    ):
        windows.append((*span, "conclusion"))
    if "chapters" in cards:
        for row in plan.get("chapters") or []:
            row = row if isinstance(row, dict) else {}
            at = _ms(row.get("time", row.get("at")))
            if at is not None:
                windows.append((at, at + MIN_SLOT_MS, "chapters"))
    if "comparisons" in cards:
        for row in plan.get("comparisons") or []:
            row = row if isinstance(row, dict) else {}
            if span := _group([row.get("left"), row.get("right")]):
                windows.append((*span, "comparisons"))
    return windows


def _area(box: Any, size: Any) -> float:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return 0.0
    width, height = (size or (1080, 1920))[:2]
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1]) / (width * height)


def measured_fill(output: Path, template_id: str | None) -> list[bool] | None:
    """Per measured frame: does the presenter fill the frame? None = unknown."""
    rule = policy(template_id)
    if rule is None:
        return None
    path = output / rule["measurement"]
    try:
        if rule["measurement"].endswith(".jsonl"):
            with path.open(encoding="utf-8") as stream:
                rows = [json.loads(line) for line in stream]
            fill, seen = [], False
            for row in rows:
                best = 0.0
                for name, entry in (row.get("roles") or {}).items():
                    if name in _PRESENTER_ROLES and entry.get("peak", 0) >= 0.15:
                        seen = True
                        best = max(best, _area(entry.get("bbox"), entry.get("size")))
                fill.append(best >= FULL_AREA)
            return fill if rows and seen else None
        rows = json.loads(path.read_text("utf-8"))
        fill = [_area(row.get("presenterAlphaBox"), None) >= FULL_AREA for row in rows]
        return fill or None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _merge(windows: list[Window]) -> list[Window]:
    merged: list[list[int]] = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


def _fill_windows(fill: list[bool], duration_ms: int) -> list[Window]:
    if not fill:
        return []
    step = duration_ms / len(fill)
    out: list[Window] = []
    start: int | None = None
    for index, full in enumerate([*fill, False]):
        if full and start is None:
            start = index
        elif not full and start is not None:
            out.append((round(start * step), round(index * step)))
            start = None
    return out


def free_slots(
    duration_ms: int,
    cards: list[tuple[int, int, str]],
    fill: list[bool] | None,
    presenter: PresenterMode,
) -> list[Window]:
    """Time where the presenter fills the frame and no card is on screen."""
    if presenter == "window" or fill is None:
        return []
    busy = _merge(
        [
            (max(0, start - LEAD_MS), min(duration_ms, end + TAIL_MS))
            for start, end, _ in cards
        ]
    )
    slots: list[Window] = []
    for start, end in _fill_windows(fill, duration_ms):
        cursor = start
        for b_start, b_end in busy:
            if b_end <= cursor or b_start >= end:
                continue
            if b_start > cursor:
                slots.append((cursor, b_start))
            cursor = max(cursor, b_end)
        if cursor < end:
            slots.append((cursor, end))
    return [slot for slot in slots if slot[1] - slot[0] >= MIN_SLOT_MS]


def budget(slots: list[Window]) -> int:
    """How many cues the free time can carry (reduce rather than crowd)."""
    free = sum(end - start for start, end in slots)
    return 0 if free < MIN_SLOT_MS else 1 + free // MS_PER_CUE


def fit(window: Window, speech: Window, slots: list[Window]) -> Window | None:
    """Clip a cue window into one free slot; it must still cover its speech."""
    best: Window | None = None
    for start, end in slots:
        lo, hi = max(window[0], start), min(window[1], end)
        if hi - lo < MIN_FIT_MS:
            continue
        if min(hi, speech[1]) - max(lo, speech[0]) < MIN_SPEECH_MS:
            continue
        if best is None or hi - lo > best[1] - best[0]:
            best = (lo, hi)
    return best


def face_fill(widths: list[float]) -> list[bool]:
    """Fallback fill from sampled face widths (fraction of frame width)."""
    return [width >= FACE_FULL for width in widths]


def timing(
    template_id: str | None,
    config: dict[str, Any],
    output: Path,
    duration_ms: int,
    *,
    recorded: dict[str, Any] | None = None,
    fallback: Callable[[], list[bool] | None] | None = None,
) -> dict[str, Any]:
    """The schedule input recorded in the MG receipt.

    ``fallback`` measures presenter fill on the final frames (face size) for
    suite runtimes that do not record a layer timeline.
    """
    rule = policy(template_id)
    if rule is None:
        return {"version": VERSION, "status": "template_not_declared", "slots": []}
    cards = plan_card_windows(template_id, config, recorded)
    windowed = rule["presenter"] == "window"
    fill = None if windowed else measured_fill(output, template_id)
    measurement = None if windowed else rule["measurement"]
    if fill is None and not windowed and fallback is not None:
        fill = fallback()
        measurement = "faces"
    slots = free_slots(duration_ms, cards, fill, rule["presenter"])
    if windowed:
        status = "presenter_windowed"
    elif fill is None:
        status = "presenter_unmeasured"
    elif not slots:
        status = "no_free_time"
    else:
        status = "ok"
    return {
        "version": VERSION,
        "status": status,
        "presenter": rule["presenter"],
        "measurement": measurement if fill is not None else None,
        "cards": [list(row) for row in cards],
        "slots": [list(slot) for slot in slots],
        "free_ms": sum(end - start for start, end in slots),
        "budget": budget(slots),
    }


def note(receipt: dict[str, Any] | None) -> str | None:
    """Merchant-facing explanation of how much MG a finished cut got."""
    if not receipt:
        return None
    applied = len(receipt.get("applied") or [])
    state = (receipt.get("timing") or {}).get("status")
    if receipt.get("status") == "applied":
        if receipt.get("requested", 0) > applied:
            return (
                f"已加 {applied} 处 MG 动效；人物铺满画面的时段有限，其余已自动省略。"
            )
        return f"已加 {applied} 处 MG 动效。"
    if state == "presenter_windowed":
        return "这个模板的人物一直在小窗里、画面始终有信息区，所以没有加 MG 动效。"
    if receipt.get("status") == "failed":
        return "MG 动效这次没有加上，成片不受影响。"
    if receipt.get("status") == "nothing_to_apply" and any(
        str(row).endswith(":no_space") for row in receipt.get("warnings") or []
    ):
        return "可放动效的时段里画面没有不挡人脸和字幕的位置，这条没有加 MG 动效。"
    if receipt.get("status") in ("nothing_to_apply", "no_free_time"):
        return "这条视频人物铺满画面、又没有模板信息卡的时段太短，没有加 MG 动效。"
    return None
