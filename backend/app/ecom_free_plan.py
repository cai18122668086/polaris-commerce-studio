"""自由创作：按用户要的总时长拆段。

自由创作是通用的视频模型能力（剧情、人物、风景、动画……都行），不是电商功能。
一个视频模型一次只能出有限的秒数（登记表里这个型号最长的一档），用户要的更长时，
这里把它拆成几段，每段各出一条，最后用现有的成片合成拼起来。

* 每段都按这个型号的单段上限出，段数取最少
  （muse-video 上限 10 秒：28 秒 = 10 + 10 + 8）。
* 提示词里写了时间线（「0-5s：…」「5-10秒：…」「00:10-00:15 …」），
  相邻节拍合并进同一段，只在节拍边界切；一段里保留这几拍的原文和各自的秒数。单个节拍比上限还长的再切开。
  时间线外的文字（写在第一个节拍前面的画风、人物描述等）是全局设定，每段都带上。
* 没写时间线、但选了更长的总时长：前面每段取上限，剩下的给最后一段，每段都用整段描述。
* 只要一段（总时长不超过模型上限）：和原来一样，提示词原样交给模型。

拆段只看登记表（``gen_catalog``）里这个型号的可选时长，不写死任何秒数。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import gen_catalog
from .gen_catalog import ModelSpec

MAX_SEGMENTS = 10  # 和项目流程的镜头上限一致（pipeline.MAX_SHOTS）
MAX_TOTAL_SECONDS = 60

_SEP = r"\s*(?:-|~|～|—|–|－|至|到)\s*"
_NUM = r"(\d{1,3}(?:\.\d+)?)"
# 「0-5s」「0s-5s」「0～5秒」「第0-5秒」；结尾必须带单位，免得把「1-2 人」当成时间
_PLAIN = re.compile(
    rf"(?:第\s*)?{_NUM}\s*(?:s|S|秒)?{_SEP}{_NUM}\s*(?:s|S|秒)(?![a-zA-Z])"
)
# 「00:00-00:05」「0:05~0:10」
_CLOCK = re.compile(r"(\d{1,2}):(\d{2})" + _SEP + r"(\d{1,2}):(\d{2})")
# 节拍标记前后的括号、冒号等
_LEAD = "　 \t\r\n:：,，.。;；、)）]】>》-—|"
_TAIL = "　 \t\r\n,，;；、(（[【<《|"


@dataclass(frozen=True)
class Beat:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Segment:
    index: int
    start: float
    end: float
    seconds: int  # 实际提交给模型的秒数（登记表里的一档）
    action: str  # 这一段的画面（用户原文）
    part: tuple[int, int] = (1, 1)  # 一个节拍被拆成几部分时：第几部分 / 共几部分
    first: str = ""  # 这一段开头那个节拍的画面（出首帧用）；没有时间线时为空


@dataclass(frozen=True)
class FreePlan:
    segments: list[Segment]
    global_text: str
    source: str  # timeline = 按时间线；total = 按总时长均分；single = 一段
    wanted: float  # 用户想要的总时长（秒）
    max_clip: int  # 这个模型一段最长几秒
    notes: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(item.seconds for item in self.segments)

    @property
    def split(self) -> bool:
        return len(self.segments) > 1


def _markers(text: str) -> list[tuple[int, int, float, float]]:
    found: list[tuple[int, int, float, float]] = []
    for match in _CLOCK.finditer(text):
        a = int(match.group(1)) * 60 + int(match.group(2))
        b = int(match.group(3)) * 60 + int(match.group(4))
        found.append((match.start(), match.end(), float(a), float(b)))
    taken = [(start, end) for start, end, _, _ in found]
    for match in _PLAIN.finditer(text):
        if any(s <= match.start() < e for s, e in taken):
            continue
        found.append(
            (match.start(), match.end(), float(match.group(1)), float(match.group(2)))
        )
    return sorted(found)


def parse_timeline(text: str) -> tuple[str, list[Beat]]:
    """(全局设定, 节拍)；没有可用的时间线时节拍为空。

    至少两个节拍、每个节拍结束晚于开始、后一个不早于前一个结束（允许 1 秒内的重叠）
    才算时间线；否则当普通描述处理，不猜。
    """
    marks = _markers(text)
    if len(marks) < 2:
        return text.strip(), []
    beats: list[Beat] = []
    previous_end = 0.0
    for index, (_start, end, a, b) in enumerate(marks):
        if b <= a or a < previous_end - 1:
            return text.strip(), []
        stop = marks[index + 1][0] if index + 1 < len(marks) else len(text)
        body = text[end:stop].strip(_LEAD).rstrip(_TAIL).strip()
        beats.append(Beat(a, b, body))
        previous_end = b
    lead = text[: marks[0][0]].strip().rstrip(_TAIL).strip()
    return lead, beats


def refs_from_files(spec: ModelSpec) -> bool:
    """Uploaded pictures (no public URL) can go to this model as reference images."""
    how = spec.ref_reference or spec.reference
    return how in {"data", "url_or_file"} and bool(spec.wire.get("reference_image"))


def inputs_for(spec: ModelSpec, images: int, first_frame: str = "upload") -> str:
    """自由创作怎么用上传的图（按登记表的能力，不认型号名）。

    text = 不用图；refs = 全部图作参考图直接交给视频模型（型号收参考图、张数不超、
    本机图能传过去）；frame = 用图出首帧（或只有一张图时直接作首帧）。
    只有一张图、选了「直接用这张图」、型号收本机首帧时按首帧用，尊重用户的选择。
    """
    if images <= 0:
        return "text"
    caps = spec.caps
    single_upload = images == 1 and first_frame == "upload" and spec.reference == "data"
    if (
        not (single_upload and caps.first_frame)
        and 0 < images <= caps.max_ref_images
        and refs_from_files(spec)
    ):
        return "refs"
    return "frame" if caps.first_frame else "text"


def max_clip(spec: ModelSpec) -> int:
    return max(spec.seconds) if spec.seconds else int(spec.default_seconds or 5)


def _fit(spec: ModelSpec, length: float) -> int:
    """一段的秒数：不短于想要的那一档（没有就取最长档），保证总时长不缩水。"""
    if not spec.seconds:
        return int(spec.default_seconds or 5)
    found = gen_catalog.seconds_at_least(spec, length)
    return found if found is not None else max(spec.seconds)


def split_seconds(spec: ModelSpec, length: float) -> list[float]:
    """把一段长度切成最少的几段：前面每段都取这个模型的单段上限，剩下的给最后一段。

    最后一段比登记表最短的一档还短时，从前一段匀一点过来（28 秒 → 10 + 10 + 8，
    21 秒 → 10 + 8 + 3 而不是 10 + 10 + 1）。返回的是每段想要的长度，提交时再取档。
    """
    limit = max_clip(spec)
    count = max(1, math.ceil(length / limit - 1e-9))
    pieces = [float(limit)] * (count - 1) + [length - limit * (count - 1)]
    low = min(spec.seconds) if spec.seconds else 1
    if count > 1 and pieces[-1] < low:
        lack = low - pieces[-1]
        pieces[-2] -= lack
        pieces[-1] = float(low)
    return pieces


def _groups(beats: list[Beat], limit: int) -> list[tuple[list[Beat], tuple[int, int]]]:
    """相邻节拍合并进同一段（一段不超过模型上限），段数最少；只在节拍边界切。

    单个节拍就比上限还长的，自己切成几部分（前面每部分取上限），最后剩下的那部分
    还能和后面的节拍合进同一段。
    """
    groups: list[tuple[list[Beat], tuple[int, int]]] = []
    current: list[Beat] = []
    part = (1, 1)

    def flush() -> None:
        nonlocal current
        if current:
            groups.append((current, part))
            current = []

    for beat in beats:
        length = beat.end - beat.start
        if length > limit + 1e-9:
            flush()
            pieces = [float(limit)] * (math.ceil(length / limit - 1e-9) - 1)
            pieces.append(length - sum(pieces))
            start = beat.start
            for index, piece in enumerate(pieces):
                part = (index + 1, len(pieces))
                current = [Beat(start, start + piece, beat.text)]
                start += piece
                if index < len(pieces) - 1:
                    flush()
            continue
        if current and beat.end - current[0].start > limit + 1e-9:
            flush()
        if not current:
            part = (1, 1)
        current.append(beat)
    flush()
    return groups


def _action(beats: list[Beat], start: float) -> str:
    """一段的画面：一个节拍就是原文；几个节拍按段内秒数逐条列出，各自保留原文。"""
    if len(beats) == 1:
        return beats[0].text
    return "\n".join(
        f"{_clock(beat.start - start)}–{_clock(beat.end - start)} 秒：{beat.text}"
        for beat in beats
    )


def plan(
    spec: ModelSpec, text: str, total_seconds: int = 0, clip_seconds: int = 0
) -> FreePlan:
    """把一段描述按模型单段上限拆成最少的几段。

    ``total_seconds``：页面上选的总时长（0 = 没选，按时间线或单段）。
    ``clip_seconds``：老调用方的单段时长（只要一段时用它，行为和原来一样）。
    时间线优先于选的总时长：用户在提示词里写清了每一秒做什么。
    """
    limit = max_clip(spec)
    lead, beats = parse_timeline(text)
    notes: list[str] = []
    if beats:
        wanted = beats[-1].end - min(beats[0].start, 0.0)
        if wanted <= limit:
            seconds = _fit(spec, wanted)
            return FreePlan(
                [Segment(0, 0, wanted, seconds, text.strip(), first=beats[0].text)],
                "",
                "single",
                wanted,
                limit,
            )
        segments: list[Segment] = []
        for group, part in _groups(beats, limit):
            start, stop = group[0].start, group[-1].end
            segments.append(
                Segment(
                    len(segments),
                    start,
                    stop,
                    _fit(spec, stop - start),
                    _action(group, start),
                    part,
                    first=group[0].text,
                )
            )
        if len(segments) > MAX_SEGMENTS:
            raise ValueError(
                f"时间线拆出来有 {len(segments)} 段，超过 {MAX_SEGMENTS} 段的上限；"
                "请合并几个节拍，或换一个单段更长的模型。"
            )
        if sum(item.seconds for item in segments) > wanted + 0.5:
            notes.append(
                f"{spec.label} 只能出 {'、'.join(str(s) for s in spec.seconds)} 秒，"
                "有的段按最接近且不短于它的一档出。"
            )
        return FreePlan(segments, lead, "timeline", wanted, limit, notes)
    wanted = float(total_seconds or clip_seconds or spec.default_seconds or 5)
    if wanted > MAX_TOTAL_SECONDS:
        raise ValueError(f"总时长最长 {MAX_TOTAL_SECONDS} 秒。")
    if wanted <= limit:
        seconds = gen_catalog.nearest_seconds(spec, wanted)
        return FreePlan(
            [Segment(0, 0, seconds, seconds, text.strip())],
            "",
            "single",
            wanted,
            limit,
        )
    segments = []
    start = 0.0
    for index, piece in enumerate(split_seconds(spec, wanted)):
        seconds = _fit(spec, piece)
        segments.append(Segment(index, start, start + piece, seconds, text.strip()))
        start += piece
    if len(segments) > MAX_SEGMENTS:
        raise ValueError(f"最多拆成 {MAX_SEGMENTS} 段，请缩短总时长。")
    if sum(item.seconds for item in segments) > wanted + 0.5:
        notes.append(
            f"{spec.label} 只能出 {'、'.join(str(s) for s in spec.seconds)} 秒，"
            "最后一段按最接近且不短于它的一档出。"
        )
    return FreePlan(segments, "", "total", wanted, limit, notes)


def _clock(value: float) -> str:
    return f"{round(value, 2):g}"


def video_prompt(plan_: FreePlan, segment: Segment) -> str:
    """这一段交给视频模型的提示词：全局设定 + 本段画面，加一句段落位置的技术说明。

    只要一段时原样返回用户的描述。不加任何内容倾向（不写商品、卖点之类）。
    """
    if not plan_.split:
        return segment.action
    count = len(plan_.segments)
    where = (
        f"这是一条 {plan_.total} 秒视频的第 {segment.index + 1}/{count} 段"
        f"（原时间线 {_clock(segment.start)}–{_clock(segment.end)} 秒），"
        f"本段时长 {segment.seconds} 秒。"
    )
    if segment.part[1] > 1:
        where += (
            f"本段是同一个节拍的第 {segment.part[0]}/{segment.part[1]} 部分，"
            "动作接着往下做。"
        )
    several = "\n" in segment.action
    body = (
        f"本段画面（秒数从本段开头算）：\n{segment.action}"
        if several
        else f"本段画面：{segment.action}"
        if segment.action
        else ""
    )
    head = f"整体设定：{plan_.global_text}\n" if plan_.global_text else ""
    return f"{head}{where}\n{body}".strip()


def frame_prompt(plan_: FreePlan, segment: Segment) -> str:
    """出这一段首帧图的提示词（用户原文 + 「这是第一帧」的技术说明）。

    一段里有几个节拍时，首帧只画第一个节拍开头的样子。
    """
    opening = segment.first or segment.action
    if not plan_.split:
        return f"画面是这条视频的第一帧：{segment.action}"
    head = f"整体设定：{plan_.global_text}\n" if plan_.global_text else ""
    return (
        f"{head}画面是这条视频第 {segment.index + 1}/{len(plan_.segments)} 段的第一帧，"
        f"本段开头的画面：{opening}"
    )
