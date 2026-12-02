"""模型登记表（合同 3）：每个模型的能力、可选项、单价和内部通道。

* 新增/下线模型只改 ``MODELS``；``/catalog`` 只吐公开字段，通道、上游模型名和
  传参方式（``channel`` / ``upstream`` / ``reference``）留在后端。
* 积分单价全部集中在 ``MODELS`` 的 ``credits`` 里，目前是占位值，上线前由用户定价。
* ``quote()`` 是唯一的算价函数：``/quote`` 和创建任务时的预扣都用它。
* 视频只启用 Muse（用户 12-02 决定）；Seedance / Veo / Omni 登记但不启用。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

Kind = Literal["text", "image", "video", "audio"]
KINDS: tuple[Kind, ...] = ("text", "image", "video", "audio")
ROLES = (
    "first_frame",
    "last_frame",
    "reference_image",
    "reference_video",
    "reference_audio",
    "text",
)
# 每种参考位要的资产类型
ROLE_ASSET_KIND = {
    "first_frame": "image",
    "last_frame": "image",
    "reference_image": "image",
    "reference_video": "video",
    "reference_audio": "audio",
}
ROLE_LABELS = {
    "first_frame": "首帧图",
    "last_frame": "尾帧图",
    "reference_image": "参考图",
    "reference_video": "参考视频",
    "reference_audio": "参考音频",
    "text": "上游文本",
}
MAX_TEXT_INPUTS = 10

ASPECTS: dict[str, dict[str, Any]] = {
    "9:16": {"label": "竖屏 9:16", "width": 720, "height": 1280},
    "16:9": {"label": "横屏 16:9", "width": 1280, "height": 720},
    "1:1": {"label": "方图 1:1", "width": 960, "height": 960},
    "3:4": {"label": "竖图 3:4", "width": 960, "height": 1280},
    "4:3": {"label": "横图 4:3", "width": 1280, "height": 960},
}
RESOLUTIONS: dict[str, dict[str, Any]] = {
    "480p": {"label": "480P"},
    "720p": {"label": "720P"},
    "1080p": {"label": "1080P"},
}
# 每种任务接受的 params 字段（其余字段带了就 400）
KIND_PARAMS: dict[str, frozenset[str]] = {
    "text": frozenset({"prompt", "system"}),
    "image": frozenset({"prompt", "aspect", "count"}),
    "video": frozenset({"prompt", "aspect", "seconds", "resolution", "count", "audio"}),
    "audio": frozenset({"prompt", "seconds", "voice"}),
}


@dataclass(frozen=True)
class Caps:
    text_only: bool = True  # 不给任何图也能生成
    first_frame: bool = False
    last_frame: bool = False
    max_ref_images: int = 0
    max_ref_videos: int = 0
    max_ref_audios: int = 0
    audio_out: bool = False


@dataclass(frozen=True)
class Credits:
    base: int = 0
    per_second: int = 0
    per_item: int = 0


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    kind: Kind
    note: str
    enabled: bool
    caps: Caps
    credits: Credits
    seconds: tuple[int, ...] = ()
    default_seconds: int | None = None
    aspects: tuple[str, ...] = ()
    resolutions: tuple[str, ...] = ()
    max_count: int = 1
    # ---- 以下只在后端用 ----
    # main = ecom_video_base_url（new-api）；wuye = 无夜；llm = 文本模型；
    # mock = 只有模拟通道
    channel: str = "main"
    upstream: str = ""
    # 首帧怎么传：data = data URI；url = 公网地址；multipart = 表单文件
    reference: str = "data"
    mock_only: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


VIDEO_ASPECTS = ("9:16", "16:9", "1:1")
MUSE_CAPS = Caps(text_only=True, first_frame=True, audio_out=True)
IMAGE_ASPECTS = ("9:16", "16:9", "1:1", "3:4", "4:3")

MODELS: tuple[ModelSpec, ...] = (
    # ------------------------------------------------------------ 视频（启用）
    ModelSpec(
        "muse-video",
        "Muse",
        "video",
        "约 2–3 分钟/条，1–10 秒，自带声音",
        True,
        MUSE_CAPS,
        Credits(per_second=2),
        seconds=tuple(range(1, 11)),
        default_seconds=5,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="main",
        upstream="muse-video",
        reference="data",
    ),
    *(
        ModelSpec(
            f"Muse-{length}秒",
            f"Muse {length} 秒",
            "video",
            f"一次直出 {length} 秒整段，自带声音",
            True,
            MUSE_CAPS,
            Credits(per_second=1),
            seconds=(length,),
            default_seconds=length,
            aspects=("9:16", "16:9"),
            resolutions=("720p",),
            channel="wuye",
            upstream=f"Muse-{length}秒",
            reference="url",  # 没有公网地址时改走 multipart
        )
        for length in (15, 30, 60)
    ),
    # ------------------------------------------------------------ 视频（登记，未启用）
    ModelSpec(
        "seedance-2.0-fast",
        "Seedance 2.0 极速版",
        "video",
        "出片快，商品还原好，带环境音；可带 1 段参考视频",
        False,
        Caps(
            first_frame=True,
            last_frame=True,
            max_ref_images=4,
            max_ref_videos=1,
            audio_out=True,
        ),
        Credits(per_second=3),
        seconds=(4, 5, 6, 8, 10, 12, 15),
        default_seconds=5,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="wuye",
        upstream="seedance-2.0fast极速版",
        reference="url",
    ),
    ModelSpec(
        "seedance-2.0",
        "Seedance 2.0",
        "video",
        "画面更细，适合特写和质感镜头",
        False,
        Caps(first_frame=True, last_frame=True, max_ref_images=4, audio_out=True),
        Credits(per_second=4),
        seconds=(5, 6, 8, 10, 12, 15),
        default_seconds=5,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="wuye",
        upstream="seedance-2.0-720p",
        reference="url",
    ),
    ModelSpec(
        "seedance-2.5",
        "Seedance 2.5",
        "video",
        "可带多段参考视频（未实测）",
        False,
        Caps(
            first_frame=True,
            last_frame=True,
            max_ref_images=9,
            max_ref_videos=10,
            max_ref_audios=1,
            audio_out=True,
        ),
        Credits(per_second=5),
        seconds=(5, 10, 15),
        default_seconds=5,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="main",
        upstream="seedance-2.5",
    ),
    ModelSpec(
        "veo-3.1-lite",
        "Veo 3.1 Lite",
        "video",
        "画质稳、带环境音",
        False,
        Caps(first_frame=True, audio_out=True),
        Credits(per_second=4),
        seconds=(4, 6, 8),
        default_seconds=6,
        aspects=("9:16", "16:9"),
        resolutions=("720p", "1080p"),
        channel="main",
        upstream="firefly-veo31-lite",
        reference="url",
    ),
    ModelSpec(
        "omni-flash",
        "Omni Flash",
        "video",
        "出片快，时长可选范围大",
        False,
        Caps(first_frame=True),
        Credits(per_second=3),
        seconds=(3, 4, 5, 6, 8, 10),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("720p",),
        channel="main",
        upstream="firefly-omniflash",
        reference="url",
    ),
    # ------------------------------------------------------------ 图片
    ModelSpec(
        "gpt-image-2",
        "GPT Image 2",
        "image",
        "商品还原最稳，最多 4 张参考图",
        True,
        Caps(max_ref_images=4),
        Credits(per_item=5),
        aspects=IMAGE_ASPECTS,
        max_count=4,
        channel="main",
        upstream="gpt-image-2-r2",
    ),
    ModelSpec(
        "gpt-image-2.5",
        "GPT Image 2.5",
        "image",
        "细节更好，最多 4 张参考图",
        True,
        Caps(max_ref_images=4),
        Credits(per_item=8),
        aspects=IMAGE_ASPECTS,
        max_count=4,
        channel="main",
        upstream="gpt-image-2.5-r2",
    ),
    # 旧分镜流程里还能选的两个生图模型：登记定价，不在新功能里开放
    ModelSpec(
        "nano-banana-2.1",
        "Nano Banana 2.1",
        "image",
        "分镜流程可选",
        False,
        Caps(max_ref_images=4),
        Credits(per_item=5),
        aspects=IMAGE_ASPECTS,
        max_count=4,
        channel="main",
        upstream="nano-banana-2.1-adx3",
    ),
    ModelSpec(
        "seedream-5.5",
        "Seedream 5.5",
        "image",
        "分镜流程可选",
        False,
        Caps(max_ref_images=4),
        Credits(per_item=5),
        aspects=IMAGE_ASPECTS,
        max_count=4,
        channel="main",
        upstream="bytedance-seedream-v5.5-adx3",
    ),
    # ------------------------------------------------------------ 文本
    ModelSpec(
        "text-default",
        "文本助手",
        "text",
        "写提示词、改文案、看图说话",
        True,
        Caps(max_ref_images=4),
        Credits(base=1),
        channel="llm",
    ),
    # ------------------------------------------------------------ 音频（先只留接口）
    ModelSpec(
        "voice-basic",
        "配音",
        "audio",
        "即将上线（目前只有模拟通道）",
        False,
        Caps(),
        Credits(base=2),
        seconds=tuple(range(1, 61)),
        default_seconds=5,
        channel="mock",
        mock_only=True,
    ),
)
MODEL_IDS: dict[str, ModelSpec] = {spec.id: spec for spec in MODELS}


class CatalogError(Exception):
    """A request the chosen model cannot serve; becomes a 400 at the route."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_enabled(spec: ModelSpec, mock: bool) -> bool:
    # 只有模拟通道的模型：开模拟时可用，方便其他线联调
    return spec.enabled or (spec.mock_only and mock)


def public(spec: ModelSpec, mock: bool = False) -> dict[str, Any]:
    caps = spec.caps
    return {
        "id": spec.id,
        "label": spec.label,
        "kind": spec.kind,
        "note": spec.note,
        "enabled": is_enabled(spec, mock),
        "caps": {
            "text_only": caps.text_only,
            "first_frame": caps.first_frame,
            "last_frame": caps.last_frame,
            "max_ref_images": caps.max_ref_images,
            "max_ref_videos": caps.max_ref_videos,
            "max_ref_audios": caps.max_ref_audios,
            "audio_out": caps.audio_out,
        },
        "seconds": list(spec.seconds),
        "aspects": list(spec.aspects),
        "resolutions": list(spec.resolutions),
        "max_count": spec.max_count,
        "credits": {
            "base": spec.credits.base,
            "per_second": spec.credits.per_second,
            "per_item": spec.credits.per_item,
        },
    }


def catalog(mock: bool = False) -> dict[str, Any]:
    return {
        "models": [public(spec, mock) for spec in MODELS],
        "aspects": [{"id": key, **value} for key, value in ASPECTS.items()],
        "resolutions": [{"id": key, **value} for key, value in RESOLUTIONS.items()],
    }


def resolve(kind: str, model: str, mock: bool) -> ModelSpec:
    spec = MODEL_IDS.get(model)
    if spec is None or spec.kind != kind:
        raise CatalogError("GEN_MODEL_UNKNOWN", "没有这个模型，请换一个。")
    if not is_enabled(spec, mock):
        raise CatalogError(
            "GEN_MODEL_DISABLED", f"{spec.label} 暂未开放，请换一个模型。"
        )
    return spec


def normalize(
    spec: ModelSpec, params: dict[str, Any], given: set[str]
) -> dict[str, Any]:
    """Check ``params`` against the model and fill its defaults.

    ``given`` are the fields the caller actually sent: a field this kind of
    task does not take is refused instead of silently ignored.
    """
    extra = sorted(given - KIND_PARAMS[spec.kind])
    if extra:
        raise CatalogError(
            "GEN_PARAM_UNSUPPORTED",
            f"{_KIND_LABEL[spec.kind]}任务不接受这些参数：{'、'.join(extra)}。",
        )
    out: dict[str, Any] = {"prompt": str(params.get("prompt") or "").strip()}
    if spec.kind == "text":
        if params.get("system"):
            out["system"] = str(params["system"]).strip()
        return out
    if spec.aspects:
        aspect = params.get("aspect") or spec.aspects[0]
        if aspect not in spec.aspects:
            raise CatalogError(
                "GEN_PARAM_UNSUPPORTED",
                f"{spec.label} 不支持 {aspect} 画幅，可选：{'、'.join(spec.aspects)}。",
            )
        out["aspect"] = aspect
    if spec.seconds:
        seconds = params.get("seconds") or spec.default_seconds or spec.seconds[0]
        if seconds not in spec.seconds:
            choices = (
                f"{spec.seconds[0]}–{spec.seconds[-1]} 秒"
                if len(spec.seconds) > 3
                else "、".join(f"{s} 秒" for s in spec.seconds)
            )
            raise CatalogError(
                "GEN_PARAM_UNSUPPORTED",
                f"{spec.label} 不支持 {seconds} 秒，可选：{choices}。",
            )
        out["seconds"] = int(seconds)
    if spec.resolutions:
        resolution = params.get("resolution") or spec.resolutions[0]
        if resolution not in spec.resolutions:
            raise CatalogError(
                "GEN_PARAM_UNSUPPORTED",
                f"{spec.label} 不支持 {resolution}，可选："
                f"{'、'.join(spec.resolutions)}。",
            )
        out["resolution"] = resolution
    if spec.kind in {"image", "video"}:
        count = int(params.get("count") or 1)
        if not 1 <= count <= spec.max_count:
            raise CatalogError(
                "GEN_PARAM_UNSUPPORTED",
                f"{spec.label} 一次最多生成 {spec.max_count} 个。",
            )
        out["count"] = count
    if spec.kind == "video":
        audio = params.get("audio")
        if audio is True and not spec.caps.audio_out:
            raise CatalogError("GEN_PARAM_UNSUPPORTED", f"{spec.label} 不能生成声音。")
        out["audio"] = spec.caps.audio_out if audio is None else bool(audio)
    if spec.kind == "audio" and params.get("voice"):
        out["voice"] = str(params["voice"])
    return out


_KIND_LABEL = {"text": "文本", "image": "图片", "video": "视频", "audio": "音频"}


def check_inputs(spec: ModelSpec, inputs: list[dict[str, Any]]) -> None:
    """Refuse an input the model cannot take, naming it in Chinese."""
    counts = Counter(str(item.get("role")) for item in inputs)
    caps = spec.caps
    if spec.kind == "video":
        limits = {
            "first_frame": 1 if caps.first_frame else 0,
            "last_frame": 1 if caps.last_frame else 0,
            "reference_image": caps.max_ref_images,
            "reference_video": caps.max_ref_videos,
            "reference_audio": caps.max_ref_audios,
        }
    elif spec.kind in {"image", "text"}:
        limits = {
            "first_frame": 0,
            "last_frame": 0,
            "reference_image": caps.max_ref_images,
            "reference_video": 0,
            "reference_audio": 0,
        }
    else:  # audio
        limits = dict.fromkeys(ROLE_ASSET_KIND, 0)
        limits["reference_audio"] = caps.max_ref_audios
    for role, limit in limits.items():
        if counts[role] > limit:
            label = ROLE_LABELS[role]
            raise CatalogError(
                "GEN_INPUT_UNSUPPORTED",
                f"{spec.label} 不支持{label}，请去掉后再试。"
                if limit == 0
                else f"{spec.label} 最多 {limit} 个{label}，现在有 {counts[role]} 个。",
            )
    if counts["text"] > MAX_TEXT_INPUTS:
        raise CatalogError(
            "GEN_INPUT_UNSUPPORTED", f"上游文本最多 {MAX_TEXT_INPUTS} 段。"
        )
    if spec.kind == "video" and not caps.text_only and not counts["first_frame"]:
        raise CatalogError("GEN_INPUT_REQUIRED", f"{spec.label} 需要一张首帧图。")


def quote(spec: ModelSpec, params: dict[str, Any]) -> int:
    """The one price function: base + per_second × seconds + per_item × count."""
    price = spec.credits
    seconds = int(params.get("seconds") or 0)
    count = int(params.get("count") or 1)
    return price.base + price.per_second * seconds * count + price.per_item * count


def for_upstream(kind: str, model: str) -> ModelSpec | None:
    """The entry behind a model id used by the older project flow.

    That flow stores provider ids (``seedance-2.0fast极速版``) or the plain image
    ids (``gpt-image-2``); both resolve here so its prices come from this table.
    """
    for spec in MODELS:
        if spec.kind == kind and model in {spec.id, spec.upstream}:
            return spec
    return None
