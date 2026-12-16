"""The standalone video's fixed Wuye model and its frozen reference media."""

from pathlib import Path
from subprocess import TimeoutExpired
from uuid import uuid4

from pydantic import SecretStr

from . import ecom_ref_analyze as analyze
from . import ecom_video_provider as provider
from . import video_replica_delivery as delivery
from .config import Settings
from .ecom_ref_make import SLOT_LABELS, noref_mark
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .gen_catalog import for_upstream
from .video_replica_models import REPLICA_VIDEO_MODEL

_SPEC = for_upstream("video", REPLICA_VIDEO_MODEL)
assert _SPEC is not None and _SPEC.channel == "wuye"
SPEC = _SPEC
BASE_URL = "https://www.wuyeai.cn"
MAX_REFERENCE_SECONDS = 14.8  # 913 requires timed references to total under 15 s.
REPLAN_MESSAGE = "此方案已失效，请让极光助手重新拟定方案。"


def video_settings(settings: Settings, *, task_id: str | None = None) -> Settings:
    """Keep the replica token and real submissions local to this video lane."""
    if task_id and task_id.startswith(provider.MOCK_PREFIX):
        return settings
    key = provider._secret(
        settings.video_replica_wuye_api_key, settings.video_replica_wuye_api_key_file
    )
    if key:
        return settings.model_copy(
            update={
                "ecom_video_wuye_base_url": BASE_URL,
                "ecom_video_wuye_api_key": SecretStr(key),
                "ecom_video_wuye_api_key_file": None,
                "ecom_video_mock": False,
            }
        )
    if (
        not task_id
        and settings.ecom_video_mock
        and settings.video_replica_wuye_api_key_file is None
    ):
        return settings
    raise provider.EcomVideoError(
        "REPLICA_WUYE_NOT_CONFIGURED", "视频复刻的无夜线路尚未配置。"
    )


def reference_clip(
    settings: Settings, source: Path, target: Path, start: float, seconds: float
) -> None:
    if not source.is_file() or seconds <= 0 or start < 0:
        raise provider.EcomVideoError(
            "REPLICA_REFERENCE_MISSING", "原片片段不可用，请重新拆解。"
        )
    if target.is_file():
        return
    partial = target.with_name(f"{target.stem}-{uuid4().hex}.mp4")
    args = [
        settings.video_editing_ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(source),
        "-t",
        f"{min(seconds, MAX_REFERENCE_SECONDS):.3f}",
        "-map",
        "0:v:0",
        "-an",
        "-vf",
        "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease:"
        "force_divisible_by=2,setsar=1,fps=30",
        "-c:v",
        "libx264",
        "-threads",
        "2",
        "-crf",
        "22",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(partial),
    ]
    try:
        result = analyze._run(args, timeout=60)
        if result.returncode == 0 and partial.is_file() and partial.stat().st_size > 0:
            partial.replace(target)
            return
    except (OSError, TimeoutExpired):
        pass
    finally:
        partial.unlink(missing_ok=True)
    raise provider.EcomVideoError(
        "REPLICA_REFERENCE_UNREADABLE", "原片片段无法转码，请检查原片后重试。"
    )


def prepare_inputs(
    settings: Settings,
    project: EcomVideoProjectRecord,
    shot: EcomVideoShotRecord,
    directory: Path,
    first_frame: Path | None,
    prompt: str,
) -> tuple[str, str | None, dict[str, list[provider.Ref]]]:
    if first_frame is None or not first_frame.is_file():
        raise provider.EcomVideoError(
            "REPLICA_FRAME_MISSING", "镜头首帧缺失，请重试制作。"
        )
    ref = (project.settings or {}).get("ref") or {}
    mapping = next(
        (
            item
            for item in (project.analysis or {}).get("ref_map", [])
            if item["shot_id"] == shot.id
        ),
        None,
    )
    if mapping is None:
        raise provider.EcomVideoError(
            "REPLICA_REFERENCE_MISSING", "原片片段不可用，请重新拆解。"
        )
    start, end = float(mapping["start"]), float(mapping["end"])
    source = analyze.ref_dir(settings, ref["analysis_id"]) / ref["video_file"]
    clip = directory / f"wuye-reference-{shot.id}.mp4"
    # 上一版照着原片把原商品带回来了：这次不给原片参考视频，只按首帧和动作说明拍
    no_reference = noref_mark(directory, shot.id).is_file()
    if not no_reference:
        reference_clip(settings, source, clip, start, end - start)

    def reference(path: Path) -> provider.Ref:
        return path, None if settings.ecom_video_mock else delivery.publish(
            settings, path
        )

    images: list[provider.Ref] = []
    roles = []
    for slot, label in SLOT_LABELS.items():
        name = (project.files or {}).get(f"{slot}_image")
        if not name:
            continue
        image = directory / name
        if not image.is_file():
            raise provider.EcomVideoError(
                "REPLICA_MATERIAL_MISSING", "参考素材缺失，请重新添加。"
            )
        images.append(reference(image))
        roles.append(f"@图{len(images) + 1} 是{label}参考。")
    target_seconds = min(float(mapping.get("target") or end - start), SPEC.seconds[-1])
    motion = (
        (
            f"以@图1开始，按上面的动作说明拍，画面里只出现@图1里的这件商品，"
            f"将本段动作安排在前 {target_seconds:.2f} 秒，剩余时长延续最后的画面。"
        )
        if no_reference
        else (
            f"以@图1开始，参考@视频1的机位、动作轨迹和节奏，"
            f"将本段动作安排在前 {target_seconds:.2f} 秒，剩余时长延续最后的画面。"
        )
    )
    return (
        prompt + "\n" + motion + "".join(roles),
        reference(first_frame)[1],
        {
            "reference_image": images,
            "reference_video": [] if no_reference else [reference(clip)],
        },
    )
