"""Check a delivered upscale and copy the base film's original audio packets."""

import json
import subprocess
from pathlib import Path
from typing import Any, cast

from .config import Settings


def _run(tool: str, *args: str | Path) -> bytes:
    return subprocess.check_output(
        [tool, "-v", "error", *map(str, args)],
        stderr=subprocess.DEVNULL,
        timeout=180,
    )


def _video(settings: Settings, path: Path) -> tuple[dict[str, Any], bool]:
    info = json.loads(
        _run(
            settings.video_editing_ffprobe,
            "-protocol_whitelist",
            "file,pipe",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            path,
        )
    )
    streams = info["streams"]
    videos = [stream for stream in streams if stream["codec_type"] == "video"]
    if len(videos) != 1 or "mp4" not in info["format"]["format_name"].split(","):
        raise ValueError("An MP4 with one video track is required")
    video = cast(dict[str, Any], videos[0])
    if (
        video.get("sample_aspect_ratio") not in (None, "N/A", "1:1")
        or any(entry.get("rotation") for entry in video.get("side_data_list", []))
        or not min(video["width"], video["height"]) >= 2
        or max(video["width"], video["height"]) > 8192
    ):
        raise ValueError("Unexpected video dimensions or orientation")
    return video, any(stream["codec_type"] == "audio" for stream in streams)


def dimensions(settings: Settings, path: Path) -> tuple[int, int]:
    video, _ = _video(settings, path)
    return int(video["width"]), int(video["height"])


def _frame_times(settings: Settings, path: Path) -> list[float]:
    result = json.loads(
        _run(
            settings.video_editing_ffprobe,
            "-protocol_whitelist",
            "file,pipe",
            "-threads",
            "2",
            "-select_streams",
            "v:0",
            "-show_frames",
            "-show_entries",
            "frame=best_effort_timestamp_time",
            "-of",
            "json",
            path,
        )
    )
    return [float(frame["best_effort_timestamp_time"]) for frame in result["frames"]]


def _match_times(before: list[float], after: list[float]) -> None:
    if (
        not before
        or len(before) != len(after)
        or any(abs(a - b) > 0.002 for a, b in zip(before, after, strict=True))
    ):
        raise ValueError("The enhancement changed the video timeline")


def _audio_signature(settings: Settings, path: Path) -> tuple[bytes, bytes]:
    data = _run(
        settings.video_editing_ffmpeg,
        "-nostdin",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        path,
        "-map",
        "0:a",
        "-c:a",
        "copy",
        "-f",
        "streamhash",
        "-hash",
        "sha256",
        "-",
    )
    times = _run(
        settings.video_editing_ffprobe,
        "-protocol_whitelist",
        "file,pipe",
        "-select_streams",
        "a",
        "-show_packets",
        "-show_entries",
        "packet=pts_time,dts_time,duration_time,size",
        "-of",
        "compact",
        path,
    )
    return data, times


def prepare(
    settings: Settings, source: Path, enhanced: Path, output: Path, short_side: int
) -> tuple[int, int]:
    original, has_audio = _video(settings, source)
    width, height = dimensions(settings, enhanced)
    if (
        abs(min(width, height) - short_side) > 2
        or abs(width * original["height"] / (height * original["width"]) - 1) > 0.005
    ):
        raise ValueError("The enhancement has an unexpected size or framing")
    times = _frame_times(settings, source)
    _match_times(times, _frame_times(settings, enhanced))
    _run(
        settings.video_editing_ffmpeg,
        "-nostdin",
        "-xerror",
        "-n",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        enhanced,
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        source,
        "-map",
        "0:v:0",
        "-map",
        "1:a?",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        output,
    )
    final, final_audio = _video(settings, output)
    if (
        abs(float(final["duration"]) - float(original["duration"])) > 0.01
        or final_audio != has_audio
        or (
            has_audio
            and _audio_signature(settings, source) != _audio_signature(settings, output)
        )
    ):
        raise ValueError(
            "The delivered enhancement changed the original duration or audio"
        )
    _match_times(times, _frame_times(settings, output))
    _run(
        settings.video_editing_ffmpeg,
        "-nostdin",
        "-xerror",
        "-protocol_whitelist",
        "file,pipe",
        "-threads",
        "2",
        "-i",
        output,
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-f",
        "null",
        "-",
    )
    return width, height
