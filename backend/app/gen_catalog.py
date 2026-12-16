"""模型登记表（合同 3）：每个模型的能力、可选项、单价和内部通道。

* 登记表是唯一来源：所有功能（底座任务、项目/镜头、对标）只按这里的 caps、时长档、
  画幅判断能不能用，不按模型名分支。新增一个模型 = 在 ``MODELS`` 加一条 + 通道适配
  （``gen_provider`` / ``ecom_video_provider``），不改业务代码。
* 启用哪些视频模型由配置决定（``POLARIS_GEN_ENABLED_VIDEO_MODELS``，逗号分隔的 id；
  不配置时见 ``DEFAULT_ENABLED_VIDEO``：Muse + 主通道实测可用的型号），启动时
  ``configure()``。
  图片/文本/音频仍按条目上的 ``enabled``。
* 启用的型号还有「上线状态」（``availability``）：``coming_soon`` 的照常列出、页面
  灰掉写「即将上线」，提交一律拒绝。代码默认值 ``DEFAULT_COMING_SOON``，运行时可用
  数据目录里的 ``model_status.json`` 覆盖（不发版切换），见下面「上线状态」一节。
* ``/catalog`` 只吐公开字段；通道、上游模型名、参考素材传法（``channel`` /
  ``upstream`` / ``reference`` / ``wire``）和待实测项（``checks``）留在后端。
* 积分单价全部集中在 ``credits`` 里，目前是占位值，上线前由用户定价。
* ``quote()`` 是唯一的算价函数：``/quote`` 和创建任务时的预扣都用它。
* caps 只写**实测过或通道自己标注过**的能力；拿不准的按保守值登记，写进 ``checks``，
  实测后再放开（实测清单见交接文档）。
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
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
    "608p": {"label": "608P"},
    "720p": {"label": "720P"},
    "768p": {"label": "768P"},
    "1080p": {"label": "1080P"},
    "2K": {"label": "2K"},
    "4K": {"label": "4K"},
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
    # 首帧/尾帧能不能和参考图在同一次生成里一起用（Seedance 2.x：二选一）
    refs_with_frames: bool = True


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
    # 通常多久出片（秒，取实测的上沿；没实测过为 None）。前端拿它判断「线路繁忙」，
    # 为空时自己兜底
    typical_seconds: int | None = None
    # 实测最慢的一次（秒；没有就是 None）。过了 typical 是「比平时慢，还在生成」，
    # 过了它才算「线路繁忙」：出片时间波动大的型号只靠一个阈值会早早报繁忙
    slow_seconds: int | None = None
    # ---- 以下只在后端用 ----
    # main = ecom_video_base_url（new-api /v1/videos：seconds / aspect_ratio /
    # input_reference）；wuye = 无夜（duration / ratio / referenceImages）；
    # llm = 文本模型；mock = 只有模拟通道
    channel: str = "main"
    upstream: str = ""
    # 图片类参考素材（首帧、尾帧、参考图）怎么传：
    # data = data URI（也收公网地址）；url = 只收公网地址（没有就要先托管/重新构图）；
    # url_or_file = 有公网地址用地址，没有就以表单文件提交
    reference: str = "data"
    # 首帧以外的参考位在通道里的字段名（没写的参考位即使 caps 允许也发不出去）。
    # metadata.content = 放进 metadata.content，每张图一项并标明 role（主通道 Seedance）
    wire: dict[str, str] = field(default_factory=dict)
    # 参考图（reference_image）怎么传，和首帧不同时才写（取值同 reference）；
    # 空 = 和 reference 一样
    ref_reference: str = ""
    # 还没实测、按保守值登记的项（只给人看，不影响逻辑）
    checks: tuple[str, ...] = ()
    mock_only: bool = False
    # 主通道上画幅怎么传（实测，各型号校验不同）：aspect_ratio = 顶层字段；
    # metadata.ratio = 放进 metadata（顶层的 aspect_ratio / size / ratio 会被拒）；
    # prompt = 通道不收任何画幅字段，只能在提示词开头写明竖屏 / 横屏
    aspect_wire: str = "aspect_ratio"
    # 主通道上首帧放哪个字段（images = 数组，其余是单个字符串）
    frame_wire: str = "input_reference"
    # 主通道上是否总带 resolution（否则只有多档清晰度的型号才带）
    send_resolution: bool = False
    # 带首帧时提示词开头要补的引用（jm 直连系列：图片必须在提示词里用 @image1 点名，
    # 不写会被拒）；空 = 不补
    frame_mention: str = ""
    # 不让用户选模型的功能（手持讲解等，pick_for）能不能自动选到它。False = 只在用户
    # 自己选模型的地方出现（12-13 的 jm 直连系列：电商三功能默认仍用 Muse）
    auto_pick: bool = True
    # 禁用：用户明确不让用。配置里写了也不启用，任何可选清单里都不出现
    banned: bool = False
    # 同一个模型在别的通道上的登记 id（通道轮换的备用线路，按时长从短到长）。
    # 本通道没受理时由 ``ecom_video_provider.submit_rotating`` 按配置的通道顺序换过去；
    # 备用型号不用进启用清单，用户看到的型号和计价都不变
    backups: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def needs_hosted_frames(self) -> bool:
        """Image inputs must be public URLs (no data URI, no file upload)."""
        return self.reference == "url"


VIDEO_ASPECTS = ("9:16", "16:9", "1:1")
MUSE_CAPS = Caps(text_only=True, first_frame=True, audio_out=True)
FIRST_FRAME_ONLY = Caps(text_only=True, first_frame=True)
IMAGE_ASPECTS = ("9:16", "16:9", "1:1", "3:4", "4:3")
# 不配置 POLARIS_GEN_ENABLED_VIDEO_MODELS 时启用的视频模型：Muse（第一个是默认模型，
# 电商视频三个功能的规则都是在它上面验证的）+ 主通道上 12-03 实测能稳定出片的全部型号。
# 无夜通道的型号（Muse-15秒 / 30秒 / 60秒 等）都不默认启用：这次上线没有验收它们，
# 正式环境也不配无夜的密钥。要用时在 POLARIS_GEN_ENABLED_VIDEO_MODELS 里显式写上。
# 12-13 接入的主通道 jm 直连系列（Seedance 2.0 / 2.5 分辨率线路 + HappyWan），用户要求
# 主通道视频模型全部上架
MAIN_JM_VIDEO = (
    "sd2.0-gw-jm-mini-480p-lj-sc",
    "sd2.0-gw-jm-mini-720p-lj-sc",
    "sd2.0-gw-jm-fast-480p-lj-sc",
    "sd2.0-gw-jm-fast-720p-lj-sc",
    "sd2.0-gw-jm-480p-lj-sc",
    "sd2.0-gw-jm-720p-lj-sc",
    "sd2.5-gw-jm-flash-480p-lj-sc",
    "sd2.5-gw-jm-flash-720p-lj-sc",
    "sd2.5-gw-jm-flash-720p-call-lj-sc",
    "sd2.5-gw-jm-480p-lj-sc",
    "sd2.5-gw-jm-720p-lj-sc",
    "sd2.5-gw-jm-1080p-lj-sc",
    "sd2.5-gw-jm-4k-lj-sc",
    "sd2.5-gw-jm-full-480p-lj-sc",
    "sd2.5-gw-jm-full-720p-lj-sc",
    "happywan-480-nv-sc",
    "happywan-720-nv-sc",
    "happywan-1080-nv-sc",
    "happywan-480-sc",
    "happywan-720-sc",
    "happywan-1080-sc",
)
DEFAULT_ENABLED_VIDEO = (
    "muse-video",
    "minimax-h3",
    "seedance-2.0-mini",
    "seedance-2.0-fast",
    "seedance-2.0",
    "seedance-2.5-flash",
    "seedance-2.5",
    "veo-3.1-lite",  # 12-13 复测出片，随 jm 系列一起上架
    *MAIN_JM_VIDEO,
)

MODELS: tuple[ModelSpec, ...] = (
    # ------------------------------------------------------------ 视频
    # enabled 一律 False：视频是否启用只看配置（configure）
    ModelSpec(
        "muse-video",
        "Muse",
        "video",
        "按秒计价最便宜，自带声音",
        False,
        MUSE_CAPS,
        Credits(per_second=5),  # 定价 v2：¥0.3/秒（成本 ¥0.02/秒）
        seconds=(3, 4, 5, 6, 8, 10),
        default_seconds=5,
        # 12-02 小样 12 条：单镜 1.5–17 分钟。原来登记的 210 偏乐观
        typical_seconds=600,
        slow_seconds=1020,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="main",
        upstream="muse-video",
        reference="data",
        # 12-07 yy 报「muse-video 没有可用渠道」10 个镜头失败：没受理时换无夜 Muse。
        # 无夜只有 15/30/60 秒整段：取不短于所需的最短一档，下载后裁回所选时长
        backups=("Muse-15秒", "Muse-30秒", "Muse-60秒"),
        checks=(
            "1:1 画幅出片尺寸",
            "首帧传公网地址（目前只实测过 data URI）",
            "参考视频：12-02 单条样本可提交（data URI），但与首帧共用唯一参考位，"
            "登记为 0",
        ),
    ),
    *(
        ModelSpec(
            f"Muse-{length}秒",
            f"Muse {length} 秒",
            "video",
            "一次直出整段，自带声音",
            False,
            MUSE_CAPS,
            Credits(per_second=5),  # 定价 v2：同主通道 Muse（无夜 ¥1.4/2.8/5.8）
            seconds=(length,),
            default_seconds=length,
            # 15 秒约 3 分钟；30 秒 12-02 实测 5–11 分钟；60 秒没实测
            typical_seconds={15: 180, 30: 660}.get(length),
            aspects=("9:16", "16:9"),
            resolutions=("720p",),
            channel="wuye",
            upstream=f"Muse-{length}秒",
            reference="url_or_file",
            checks=("首帧以表单文件提交（没有公网地址时）",),
        )
        for length in (15, 30, 60)
    ),
    ModelSpec(
        "seedance-2.0-fast-alt",
        "Seedance 2.0 极速版",
        "video",
        "出片快，参考图还原好，带环境音",
        False,
        Caps(text_only=True, first_frame=True, audio_out=True),
        Credits(per_second=3),
        seconds=(4, 5, 6, 8, 10, 12, 15),
        default_seconds=5,
        typical_seconds=240,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="wuye",
        upstream="seedance-2.0fast极速版",
        reference="url_or_file",
        checks=(
            "参考视频：无夜更新记录 v6.36 写可带 1 段，但 12-02 文档模型表写「不支持」"
            "（传了会被拒），登记为 0",
            "尾帧、多参考图（referenceImages 第 2 张起）：登记为不支持",
            "1:1 画幅",
            "首帧以表单文件提交",
        ),
    ),
    ModelSpec(
        "seedance-2.0-alt",
        "Seedance 2.0 标准版",
        "video",
        "画面更细，适合特写和质感镜头，带环境音",
        False,
        Caps(text_only=True, first_frame=True, audio_out=True),
        Credits(per_second=4),
        seconds=(5, 6, 8, 10, 12, 15),
        default_seconds=5,
        aspects=VIDEO_ASPECTS,
        resolutions=("720p",),
        channel="wuye",
        upstream="seedance-2.0-720p",
        reference="url_or_file",
        checks=(
            "参考视频、尾帧、多参考图：登记为不支持",
            "1:1 画幅",
            "首帧以表单文件提交",
        ),
    ),
    # ---- 主通道 Seedance 五个型号（12-03 实测，记录见交接「模型-主通道全开.md」）：
    # 通道校验五个型号相同：只收 model / prompt / seconds / resolution /
    # input_reference / image / images / metadata，画幅放 metadata.ratio（顶层的
    # aspect_ratio、size、ratio 都被拒），seconds 是 4–30 的整数。
    # 首帧：只有 images（数组）带公网图片地址生效（mini 实测首帧保住了）；
    # input_reference（data URI）和 image（公网地址）能提交但出片和图无关；images 传
    # data URI 直接被拒。所以登记为 reference="url"、frame_wire="images"：只收线上图片
    # （生图线路托管的图），上传的本机图用不了，由调用方先按描述出一张首帧。
    # 计费按视频 Token：mini 4 秒 720p 实扣 ¥0.198（≈ ¥0.0495/秒），其余按价格接口的
    # 倍率折算；积分按 muse-video 的「2 积分 ↔ ¥0.02」比例向上取整，是占位。
    *(
        ModelSpec(
            model_id,
            label,
            "video",
            note,
            False,
            Caps(text_only=True, first_frame=True, audio_out=True),
            Credits(per_second=per_second),
            seconds=(4, 5, 6, 8, 10),
            default_seconds=5,
            typical_seconds=typical,
            aspects=("9:16", "16:9"),
            resolutions=("720p",),
            channel="main",
            upstream=model_id,
            reference="url",
            aspect_wire="metadata.ratio",
            frame_wire="images",
            send_resolution=True,
            checks=(
                "首帧只收公网图片地址（images 数组）；data URI 被拒",
                "尾帧、多参考图（images 第 2 张起）没测，登记为不支持",
                "时长：通道校验 4–30 秒，实测过的档见交接文档；1:1 画幅、1080p 没测",
                "成本是折算值（只有 mini 有实扣记录），上线后要对账",
            ),
        )
        for model_id, label, note, per_second, typical in (
            (
                "seedance-2.0-mini",
                "Seedance 2.0 Mini",
                "带环境音，Seedance 里单价最低；首帧只收线上图片",
                3,  # 定价 v2：成本 ≈ ¥0.0495/秒（实扣）+ 一两毛
                360,
            ),
            (
                "seedance-2.0-fast",
                "Seedance 2.0 Fast",
                "带环境音，快速档；首帧只收线上图片",
                4,  # 定价 v2：成本 ≈ ¥0.080/秒（折算）
                None,
            ),
            (
                "seedance-2.0",
                "Seedance 2.0",
                "带环境音，标准档；首帧只收线上图片",
                5,  # 定价 v2：成本 ≈ ¥0.099/秒（折算）
                None,
            ),
            (
                "seedance-2.5-flash",
                "Seedance 2.5 Flash",
                "带环境音，新一代快速档；首帧只收线上图片",
                5,  # 定价 v2：成本 ≈ ¥0.099/秒（折算）
                None,
            ),
            (
                "seedance-2.5",
                "Seedance 2.5",
                "带环境音，新一代标准档，单价最高；首帧只收线上图片",
                6,  # 定价 v2：成本 ≈ ¥0.151/秒（折算）
                None,
            ),
        )
    ),
    # ---- 主通道 MiniMax-H3（12-03 实测）：只收 model / prompt / seconds /
    # resolution，不收任何图片和画幅字段。实测只出竖屏 768×1344：提示词写「竖屏 9:16」
    # 和写「横屏 16:9」各一条，出来都是竖屏，所以只登记 9:16（提示词开头仍写明竖屏）。
    # 价格接口每秒 ¥0.0356，实扣一致。
    ModelSpec(
        "minimax-h3",
        "MiniMax H3",
        "video",
        "只按文字出片，带声音，出片快",
        False,
        Caps(text_only=True, first_frame=False, audio_out=True),
        Credits(per_second=10),  # 定价 v2：¥0.6/秒（成本 ¥0.0356/秒）
        seconds=(4, 5, 6, 8, 10),
        default_seconds=5,
        typical_seconds=120,
        aspects=("9:16",),
        resolutions=("768p",),
        channel="main",
        upstream="MiniMax-H3",
        reference="url",
        aspect_wire="prompt",
        checks=(
            "通道没有画幅字段，实测 2 条都是竖屏 768×1344；横屏出不了",
            "时长：通道校验 4–30 秒，实测过的档见交接文档",
            "resolution 字段通道接受但没测过效果，不传",
        ),
    ),
    ModelSpec(
        "veo-3.1-lite",
        "Veo 3.1 Lite",
        "video",
        "画质稳、带环境音，适合产品特写与场景镜头",
        False,
        Caps(text_only=True, first_frame=True, audio_out=True),
        Credits(per_second=4),
        seconds=(4, 6, 8),
        default_seconds=6,
        aspects=("9:16", "16:9"),
        resolutions=("720p", "1080p"),
        channel="main",
        upstream="firefly-veo31-lite",
        reference="url",  # 实测 data URI 报 invalid_request，只收公网图片地址
        checks=(
            "尾帧、参考图：登记为不支持",
            "12-03 实测：带公网首帧提交成功后 50 多分钟一直 in_progress、"
            "进度 0，没出片",
            "12-13 复测：首帧（公网地址放 input_reference）4 秒 720×1280 带声音出片，"
            "首帧跟图；按这一条放进默认启用清单，稳定性还要看线上",
            "价格接口按次 ¥0.3（和时长无关），积分按每秒 4 收，最短 4 秒也有 3 倍以上",
        ),
        auto_pick=False,  # 比 Muse 便宜，但电商三功能默认仍用 Muse
    ),
    ModelSpec(
        "omni-flash",
        "Omni Flash",
        "video",
        "出片快，时长可选范围大",
        False,
        FIRST_FRAME_ONLY,
        Credits(per_second=3),
        seconds=(3, 4, 5, 6, 8, 10),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("720p",),
        channel="main",
        upstream="firefly-omniflash",
        reference="url",
        checks=(
            "是否带声音（登记为不带）",
            "首帧传 data URI 是否可行（登记为只收地址）",
            "12-03 实测：通道返回「无可用渠道」（503），用不了，不进启用清单",
        ),
    ),
    # ---- 主通道 jm 直连系列（12-13 接入，按秒计费）：Seedance 2.0 / 2.5 按分辨率拆开的
    # 线路（sd2.x-gw-jm-*）和 HappyWan。一个上游型号一条登记（价格按分辨率不同）。
    # 12-13 实测（sd2.0 mini 480p 两条、校验类请求若干）：请求体 model / prompt /
    # seconds（字符串整数）/ aspect_ratio（顶层，支持 16:9 9:16 1:1 4:3 3:4）/
    # resolution（必须和型号一致）/ images（公网图片地址数组）；带图时提示词必须写
    # @image1，否则直接被拒（不扣费）。size / seed / watermark / negative_prompt /
    # generate_audio 一律被拒。480p 竖屏出片 496×864，带音轨，约 4 分钟。
    # 成本 = 价格接口 model_price（元/秒；flash-720p-call 是元/条），实扣核对过
    # mini 480p（4 秒 ¥0.312）。积分 = ceil(成本 × 2.5 ÷ 0.06)，即按 1 积分 ¥0.06
    # 不低于成本 2.5 倍（定价 v2 主通道 Seedance 的最低倍数约 2.4），是占位价，
    # 上线前由用户确认。
    *(
        ModelSpec(
            model_id,
            label,
            "video",
            note,
            False,
            Caps(text_only=True, first_frame=True, audio_out=True),
            credits,
            seconds=seconds,
            default_seconds=5,
            typical_seconds=typical,
            aspects=("9:16", "16:9", "1:1", "3:4", "4:3"),
            resolutions=(resolution,),
            channel="main",
            upstream=model_id,
            reference="url",
            aspect_wire="aspect_ratio",
            frame_wire="images",
            send_resolution=True,
            frame_mention="以 @image1 作为视频首帧。",
            auto_pick=False,
            checks=(
                "首帧只收公网图片地址（images 数组），提示词开头自动补 @image1",
                "通道写明可带多张参考图、参考视频、参考音频（@image2 / @video1 /"
                " @audio1），网站这次没接，登记为不支持",
                "实测只跑过 9:16；其余画幅按通道说明登记",
                *extra_checks,
            ),
        )
        for (
            model_id,
            label,
            note,
            credits,
            seconds,
            resolution,
            typical,
            extra_checks,
        ) in (
            (
                "sd2.0-gw-jm-mini-480p-lj-sc",
                "Seedance 2.0 Mini 直连 480P",
                "直连线路里单价最低，带声音",
                Credits(per_second=4),  # ¥0.078/秒（实扣核对）
                (4, 5, 6, 8, 10, 12, 15),
                "480p",
                300,
                (),
            ),
            (
                "sd2.0-gw-jm-mini-720p-lj-sc",
                "Seedance 2.0 Mini 直连 720P",
                "Mini 高清档，带声音",
                Credits(per_second=6),  # ¥0.13/秒
                (4, 5, 6, 8, 10, 12, 15),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.0-gw-jm-fast-480p-lj-sc",
                "Seedance 2.0 Fast 直连 480P",
                "快速档，带声音",
                Credits(per_second=5),  # ¥0.104/秒
                (4, 5, 6, 8, 10, 12, 15),
                "480p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.0-gw-jm-fast-720p-lj-sc",
                "Seedance 2.0 Fast 直连 720P",
                "快速档高清，带声音",
                Credits(per_second=8),  # ¥0.182/秒
                (4, 5, 6, 8, 10, 12, 15),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.0-gw-jm-480p-lj-sc",
                "Seedance 2.0 直连 480P",
                "标准档，带声音",
                Credits(per_second=8),  # ¥0.182/秒
                (4, 5, 6, 8, 10, 12, 15),
                "480p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.0-gw-jm-720p-lj-sc",
                "Seedance 2.0 直连 720P",
                "标准档高清，带声音",
                Credits(per_second=14),  # ¥0.325/秒
                (4, 5, 6, 8, 10, 12, 15),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-flash-480p-lj-sc",
                "Seedance 2.5 Flash 直连 480P",
                "新一代快速档，带声音",
                Credits(per_second=8),  # ¥0.182/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "480p",
                None,
                ("没实测出片（12-13 提交时因提示词没写 @image1 被拒，已补）",),
            ),
            (
                "sd2.5-gw-jm-flash-720p-lj-sc",
                "Seedance 2.5 Flash 直连 720P",
                "新一代快速档高清，带声音",
                Credits(per_second=14),  # ¥0.325/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-flash-720p-call-lj-sc",
                "Seedance 2.5 Flash 直连 720P 按条",
                "按条计价、不论时长，长镜头划算，带声音",
                Credits(per_item=217),  # ¥5.2/条
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "720p",
                None,
                ("没实测出片；按条计费，和时长无关",),
            ),
            (
                "sd2.5-gw-jm-480p-lj-sc",
                "Seedance 2.5 直连 480P",
                "新一代标准档，带声音",
                Credits(per_second=12),  # ¥0.286/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "480p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-720p-lj-sc",
                "Seedance 2.5 直连 720P",
                "新一代标准档高清，带声音",
                Credits(per_second=19),  # ¥0.455/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-1080p-lj-sc",
                "Seedance 2.5 直连 1080P",
                "新一代标准档全高清，带声音",
                Credits(per_second=65),  # ¥1.56/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "1080p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-4k-lj-sc",
                "Seedance 2.5 直连 4K",
                "新一代标准档 4K，单价最高，带声音",
                Credits(per_second=95),  # ¥2.275/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "4K",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-full-480p-lj-sc",
                "Seedance 2.5 满参 直连 480P",
                "满参线路（可带参考视频，网站暂未接），带声音",
                Credits(per_second=17),  # ¥0.39/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "480p",
                None,
                ("没实测出片",),
            ),
            (
                "sd2.5-gw-jm-full-720p-lj-sc",
                "Seedance 2.5 满参 直连 720P",
                "满参线路高清（可带参考视频，网站暂未接），带声音",
                Credits(per_second=28),  # ¥0.65/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 25, 30),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "happywan-480-nv-sc",
                "HappyWan 480P",
                "带声音",
                Credits(per_second=10),  # ¥0.234/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "480p",
                None,
                ("没实测出片（12-13 提交时因提示词没写 @image1 被拒，已补）",),
            ),
            (
                "happywan-720-nv-sc",
                "HappyWan 720P",
                "带声音",
                Credits(per_second=18),  # ¥0.429/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "happywan-1080-nv-sc",
                "HappyWan 1080P",
                "带声音",
                Credits(per_second=36),  # ¥0.858/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "1080p",
                None,
                ("没实测出片",),
            ),
            (
                "happywan-480-sc",
                "HappyWan 满参 480P",
                "满参线路（可带参考视频，网站暂未接），带声音",
                Credits(per_second=13),  # ¥0.299/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "480p",
                None,
                ("没实测出片",),
            ),
            (
                "happywan-720-sc",
                "HappyWan 满参 720P",
                "满参线路高清（可带参考视频，网站暂未接），带声音",
                Credits(per_second=24),  # ¥0.559/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "720p",
                None,
                ("没实测出片",),
            ),
            (
                "happywan-1080-sc",
                "HappyWan 满参 1080P",
                "满参线路全高清（可带参考视频，网站暂未接），带声音",
                Credits(per_second=48),  # ¥1.144/秒
                (4, 5, 6, 8, 10, 12, 15, 20, 30, 45),
                "1080p",
                None,
                ("没实测出片",),
            ),
        )
    ),
    # ---- MiniMax H3（无夜）。来源：无夜公开文档 https://www.wuyeai.cn/docs/ 模型表
    # 与更新记录（12-02 读取）。无夜按次计费、与时长无关；参考图上限含首帧和尾帧
    # （无夜把它们都放进 referenceImages），所以 max_ref_images = 上限 − 2。
    # 积分是占位（约按 ¥ × 10 向上取整），定价由总控定。
    ModelSpec(
        "minimax-h3-720p",
        "MiniMax H3 基础版",
        "video",
        "最便宜的一档，可带参考视频和参考音频",
        False,
        # 12-03 实测 6 次都不保留首帧：首帧登记为不可用（图只能当参考图）
        Caps(
            text_only=False,
            first_frame=False,
            last_frame=True,
            max_ref_images=5,
            max_ref_videos=3,
            max_ref_audios=3,
        ),
        Credits(per_second=10),  # 定价 v2：和主通道 H3 同价（无夜 ¥0.3/次）
        seconds=(4, 6, 8, 15, 20, 30),
        default_seconds=6,
        aspects=("9:16", "16:9"),
        resolutions=("768p",),
        channel="wuye",
        upstream="Minimax-H3-720p",
        reference="url",
        wire={
            "reference_video": "referenceVideos",
            "reference_audio": "referenceAudios",
        },
        checks=(
            "时长：文档模型表写 15/20/30，错误说明写 4/6/8/15/20/30；登记后者",
            "参考图上限随时长：4/6/8 秒 ≤8 张，15 秒 ≤7 张，20/30 秒 ≤9 张；"
            "按最紧的 7 登记",
            "15/20/30 秒为模板档，画幅锁定 1344×768 / 768×1344，20/30 秒 1184×672",
            "分辨率字段传 768p 还是 720p（模型表写 768p）",
            "纯文字出片、尾帧是否生效、是否带声音、表单文件直传",
        ),
    ),
    ModelSpec(
        "minimax-h3-608p",
        "MiniMax H3 极速版",
        "video",
        "出片快、单价低，只收图片参考",
        False,
        Caps(text_only=False, first_frame=True, last_frame=True, max_ref_images=7),
        Credits(per_second=10),  # 定价 v2（无夜 ¥0.6/次；默认不启用）
        seconds=(3, 5, 10, 15),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("608p",),
        channel="wuye",
        upstream="Minimax-H3-608p-极速版",
        reference="url",
        checks=(
            "分辨率字段值（608p / 608P）",
            "纯文字出片、尾帧是否生效、是否带声音、表单文件直传",
        ),
    ),
    ModelSpec(
        "minimax-h3-933",
        "MiniMax H3 多素材版",
        "video",
        "时长逐秒可选，可带参考视频和参考音频",
        False,
        Caps(
            text_only=False,
            first_frame=True,
            last_frame=True,
            max_ref_images=7,
            max_ref_videos=3,
            max_ref_audios=3,
        ),
        Credits(per_item=10),  # 无夜 ¥0.9/次
        seconds=tuple(range(5, 16)),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("768p",),
        channel="wuye",
        upstream="Minimax-H3-768p-933",
        reference="url",
        wire={
            "reference_video": "referenceVideos",
            "reference_audio": "referenceAudios",
        },
        banned=True,  # 用户 12-03 明确禁止使用
        checks=(
            "已禁用（用户 12-03 明确禁止使用）",
            "画幅（文档未写，按 H3 系列的 16:9 / 9:16 登记）",
            "纯文字出片、尾帧是否生效、是否带声音、表单文件直传",
        ),
    ),
    ModelSpec(
        "minimax-h3-803",
        "MiniMax H3 图生版",
        "video",
        "图生视频，时长逐秒可选，可带参考音频",
        False,
        Caps(
            text_only=False,
            first_frame=True,
            last_frame=True,
            max_ref_images=7,
            max_ref_audios=3,
        ),
        Credits(per_item=30, per_second=10),  # 定价 v2：起步 30 保底（无夜 ¥1.2/次）
        seconds=tuple(range(1, 16)),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("768p",),
        channel="wuye",
        upstream="Minimax-H3-768p-803",
        reference="url",
        wire={"reference_audio": "referenceAudios"},
        checks=("尾帧是否生效、是否带声音、表单文件直传",),
    ),
    ModelSpec(
        "minimax-h3-913",
        "MiniMax H3 长镜头",
        "video",
        "固定长度一整段，可带 1 段参考视频",
        False,
        Caps(
            text_only=False,
            first_frame=True,
            last_frame=True,
            max_ref_images=7,
            max_ref_videos=1,
            max_ref_audios=3,
        ),
        Credits(per_second=10),  # 定价 v2：15 秒 = 150（无夜 ¥1.2/次）
        seconds=(15,),
        default_seconds=15,
        aspects=("9:16", "16:9"),
        resolutions=("768p",),
        channel="wuye",
        upstream="Minimax-H3-768p-913",
        reference="url",
        wire={
            "reference_video": "referenceVideos",
            "reference_audio": "referenceAudios",
        },
        checks=(
            "旧数字人流程实际用的是 803（Minimax-H3-768p-803），不是这个型号",
            "纯文字出片、尾帧是否生效、是否带声音、表单文件直传",
        ),
    ),
    ModelSpec(
        "minimax-h3-2k",
        "MiniMax H3 2K",
        "video",
        "2K 高清，必须带参考图，可带参考视频和参考音频",
        False,
        Caps(
            text_only=False,
            first_frame=True,
            last_frame=True,
            max_ref_images=7,
            max_ref_videos=3,
            max_ref_audios=3,
        ),
        Credits(per_item=30, per_second=10),  # 定价 v2：起步 30 保底（无夜 ¥2.4/次）
        seconds=tuple(range(5, 29)),
        default_seconds=5,
        aspects=("9:16", "16:9"),
        resolutions=("2K",),
        channel="wuye",
        upstream="minimax-h3-2K-28秒",
        reference="url",
        wire={
            "reference_video": "referenceVideos",
            "reference_audio": "referenceAudios",
        },
        checks=(
            "分辨率字段值（2K / 2k）",
            "尾帧是否生效、是否带声音、表单文件直传",
        ),
    ),
    # ------------------------------------------------------------ 图片
    ModelSpec(
        "gpt-image-2",
        "GPT Image 2",
        "image",
        "参考图还原最稳，最多 4 张参考图",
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
        Credits(per_item=5),  # 定价 v2：生图统一 ¥0.3/张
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
        Credits(base=2),  # 定价 v2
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

logger = logging.getLogger(__name__)
_enabled_video: tuple[str, ...] = DEFAULT_ENABLED_VIDEO

# ------------------------------------------------------------ 上线状态
# 启用（configure）决定一个型号在不在清单里；上线状态决定清单里的它能不能选：
# available = 照常可用；coming_soon = 清单里照常显示，页面灰掉写「即将上线」，
# 提交一律拒绝（不预扣积分）。代码默认值见 DEFAULT_COMING_SOON；不发版切换用数据目录
# （ecom_library_dir，即数据卷 ecom-ruler/runtime/）里的 model_status.json 覆盖：
#   {"models": {"seedance-2.0-mini": "available",
#               "seedance-2.5": {"availability": "coming_soon", "note": "…"}}}
# 文件里没写的型号用代码默认值；文件不存在或读不出来时全部用代码默认值。
Availability = Literal["available", "coming_soon"]
AVAILABILITY: tuple[Availability, ...] = ("available", "coming_soon")
STATUS_FILE = "model_status.json"
COMING_SOON_NOTE = "即将上线，暂不可用"
COMING_SOON_MESSAGE = "该模型即将上线，暂不可用，请换一个模型。"
# 12-04 03:35 起主通道所有 Seedance 型号都回 503「no available channel」，价格也没确认
DEFAULT_COMING_SOON: frozenset[str] = frozenset(
    {
        "seedance-2.0-mini",
        "seedance-2.0-fast",
        "seedance-2.0",
        "seedance-2.5-flash",
        "seedance-2.5",
        # 12-15 艺源那边这一型号「无可用渠道」（同系列其他型号正常）；恢复后用
        # model_status.json 放开，不用发版
        "sd2.0-gw-jm-mini-480p-lj-sc",
    }
)
# 覆盖文件最多隔这么久看一次修改时间（秒）；修改时间没变就不重读
STATUS_RECHECK_SECONDS = 10.0


@dataclass
class _StatusFile:
    directory: str = ""
    checked_at: float | None = None
    stamp: tuple[int, int] | None = None
    overrides: dict[str, tuple[Availability, str]] = field(default_factory=dict)


_status = _StatusFile()


def configure_status(directory: str | Path | None) -> None:
    """Where ``model_status.json`` lives (the runtime data directory); "" = none."""
    global _status
    _status = _StatusFile(directory=str(directory or ""))


def reload_status() -> None:
    """Look at the override file on the next call (tests; right after editing it)."""
    _status.checked_at = None


def _parse_status(raw: Any) -> dict[str, tuple[Availability, str]]:
    models = raw.get("models") if isinstance(raw, dict) else None
    if not isinstance(models, dict):
        raise ValueError("顶层要有 models 对象")
    out: dict[str, tuple[Availability, str]] = {}
    for key, value in models.items():
        entry = value if isinstance(value, dict) else {"availability": value}
        state = entry.get("availability")
        note = entry.get("note") or ""
        if state not in AVAILABILITY or not isinstance(note, str):
            logger.warning("%s: %s 的写法不对，已忽略：%r", STATUS_FILE, key, value)
            continue
        spec = MODEL_IDS.get(str(key)) or for_upstream("video", str(key))
        if spec is None:
            logger.warning("%s: %s 不在模型登记表里，已忽略", STATUS_FILE, key)
            continue
        out[spec.id] = (state, note.strip())
    return out


def _overrides() -> dict[str, tuple[Availability, str]]:
    state = _status
    if not state.directory:
        return {}
    now = time.monotonic()
    if state.checked_at is not None and now - state.checked_at < STATUS_RECHECK_SECONDS:
        return state.overrides
    state.checked_at = now
    path = Path(state.directory) / STATUS_FILE
    try:
        info = path.stat()
    except OSError:
        if state.stamp is not None:
            logger.info("%s 已删除，模型上线状态改回代码默认值", path)
        state.stamp, state.overrides = None, {}
        return state.overrides
    stamp = (info.st_mtime_ns, info.st_size)
    if stamp == state.stamp:
        return state.overrides
    state.stamp = stamp
    try:
        state.overrides = _parse_status(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        logger.warning("%s 读不出来（%s），模型上线状态用代码默认值", path, exc)
        state.overrides = {}
    else:
        logger.info(
            "模型上线状态覆盖：%s",
            ", ".join(f"{key}={value[0]}" for key, value in state.overrides.items())
            or "(空)",
        )
    return state.overrides


def availability(spec: ModelSpec) -> tuple[Availability, str]:
    """(state, note shown under it) for this model: override file, else code."""
    found = _overrides().get(spec.id)
    if found is not None:
        state, note = found
        return state, note or (COMING_SOON_NOTE if state == "coming_soon" else "")
    if spec.id in DEFAULT_COMING_SOON:
        return "coming_soon", COMING_SOON_NOTE
    return "available", ""


def is_available(spec: ModelSpec) -> bool:
    return availability(spec)[0] == "available"


def configure(raw: str | None) -> tuple[str, ...]:
    """Set the enabled video models from ``POLARIS_GEN_ENABLED_VIDEO_MODELS``.

    Comma separated ids (the older provider ids such as
    ``seedance-2.0fast极速版`` also work). Blank = ``DEFAULT_ENABLED_VIDEO``.
    An id the table does not know is logged and skipped; it never stops the
    app. The order is kept: the first one is the default model.
    """
    global _enabled_video
    wanted = [item.strip() for item in (raw or "").split(",") if item.strip()]
    if not wanted:
        _enabled_video = DEFAULT_ENABLED_VIDEO
        return _enabled_video
    found: list[str] = []
    for item in wanted:
        spec = for_upstream("video", item)
        if spec is None:
            logger.warning(
                "POLARIS_GEN_ENABLED_VIDEO_MODELS: %s 不在模型登记表里，已忽略", item
            )
            continue
        if spec.banned:
            logger.warning(
                "POLARIS_GEN_ENABLED_VIDEO_MODELS: %s 已禁用，不会启用", item
            )
            continue
        if spec.id not in found:
            found.append(spec.id)
    if not found:
        logger.warning(
            "POLARIS_GEN_ENABLED_VIDEO_MODELS 里没有可用的模型，一个视频模型都不会启用"
        )
    _enabled_video = tuple(found)
    logger.info("enabled video models: %s", ", ".join(_enabled_video) or "(none)")
    return _enabled_video


def enabled_video_ids() -> tuple[str, ...]:
    return _enabled_video


def default_video() -> ModelSpec | None:
    """The first enabled video model that is not 「即将上线」 (configuration order)."""
    for model_id in _enabled_video:
        if is_available(MODEL_IDS[model_id]):
            return MODEL_IDS[model_id]
    return None


def default_for(kind: str, mock: bool = False) -> ModelSpec | None:
    """The default model of this kind: video = ``default_video``; the others =
    the first enabled one in table order. Never a 「即将上线」 one."""
    if kind == "video":
        return default_video()
    for spec in MODELS:
        if spec.kind == kind and is_enabled(spec, mock) and is_available(spec):
            return spec
    return None


class CatalogError(Exception):
    """A request the chosen model cannot serve; becomes a 400 at the route."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_enabled(spec: ModelSpec, mock: bool = False) -> bool:
    if spec.banned:
        return False
    if spec.kind == "video":
        return spec.id in _enabled_video
    # 只有模拟通道的模型：开模拟时可用，方便其他线联调
    return spec.enabled or (spec.mock_only and mock)


def public(spec: ModelSpec, mock: bool = False) -> dict[str, Any]:
    caps = spec.caps
    state, note = availability(spec)
    return {
        "id": spec.id,
        "label": spec.label,
        "kind": spec.kind,
        "note": spec.note,
        "enabled": is_enabled(spec, mock),
        # 启用了但还不能选的型号：清单里照常有，页面灰掉写「即将上线」
        "availability": state,
        "availability_note": note,
        "caps": {
            "text_only": caps.text_only,
            "first_frame": caps.first_frame,
            "last_frame": caps.last_frame,
            "max_ref_images": caps.max_ref_images,
            "max_ref_videos": caps.max_ref_videos,
            "max_ref_audios": caps.max_ref_audios,
            "audio_out": caps.audio_out,
            "refs_with_frames": caps.refs_with_frames,
        },
        "seconds": list(spec.seconds),
        "aspects": list(spec.aspects),
        "resolutions": list(spec.resolutions),
        "max_count": spec.max_count,
        "typical_seconds": spec.typical_seconds,
        "slow_seconds": spec.slow_seconds,
        "credits": {
            "base": spec.credits.base,
            "per_second": spec.credits.per_second,
            "per_item": spec.credits.per_item,
        },
    }


def catalog(mock: bool = False) -> dict[str, Any]:
    return {
        # 禁用的型号连清单里都不出现
        "models": [public(spec, mock) for spec in MODELS if not spec.banned],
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
    if not is_available(spec):
        raise CatalogError("GEN_MODEL_COMING_SOON", COMING_SOON_MESSAGE)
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
    if (
        spec.kind == "video"
        and not caps.refs_with_frames
        and counts["reference_image"]
        and (counts["first_frame"] or counts["last_frame"])
    ):
        raise CatalogError(
            "GEN_INPUT_UNSUPPORTED",
            f"{spec.label} 的首尾帧和参考图不能同时用：要参考人物或物体的长相就全部"
            "按参考图用（全能参考模式），要固定开头画面就只连一张图作首帧。",
        )
    if counts["text"] > MAX_TEXT_INPUTS:
        raise CatalogError(
            "GEN_INPUT_UNSUPPORTED", f"上游文本最多 {MAX_TEXT_INPUTS} 段。"
        )
    if spec.kind == "video" and not caps.text_only:
        # 不能纯文字出片：收首帧的要首帧，不收首帧的至少要一张参考图
        if caps.first_frame and not counts["first_frame"]:
            raise CatalogError("GEN_INPUT_REQUIRED", f"{spec.label} 需要一张首帧图。")
        if not caps.first_frame and not counts["reference_image"]:
            raise CatalogError(
                "GEN_INPUT_REQUIRED", f"{spec.label} 需要至少一张参考图。"
            )


def quote(spec: ModelSpec, params: dict[str, Any]) -> int:
    """The one price function: base + per_second × seconds + per_item × count."""
    price = spec.credits
    seconds = int(params.get("seconds") or 0)
    count = int(params.get("count") or 1)
    return price.base + price.per_second * seconds * count + price.per_item * count


def nearest_seconds(spec: ModelSpec, wanted: float) -> int:
    """The length the model makes that is closest to ``wanted`` (may be shorter).

    On a tie the shorter one, as the project flow always did.
    """
    if not spec.seconds:
        return int(wanted)
    return min(spec.seconds, key=lambda value: (abs(value - wanted), value))


def seconds_at_least(spec: ModelSpec, needed: float) -> int | None:
    """The shortest length the model makes that is not shorter than ``needed``.

    For shots cut to a voice-over: a clip shorter than its line cannot be
    fixed afterwards. None when even the longest is too short (split the shot).
    """
    fits = [value for value in spec.seconds if value >= needed]
    return min(fits) if fits else None


def pick_for(
    *, first_frame: bool = True, seconds: tuple[int, ...] = (6, 8, 10)
) -> ModelSpec | None:
    """The cheapest enabled video model that can make these shots.

    For flows where the user does not choose a model (手持讲解): judged only by
    caps and lengths, never by name. It must take a first frame (when asked)
    and make every length in ``seconds``; among those the lowest credits per
    second wins, ties go to the configuration order. None when nothing fits.
    「即将上线」的型号不参与。
    """
    fits = [
        MODEL_IDS[model_id]
        for model_id in _enabled_video
        if is_available(MODEL_IDS[model_id])
        and MODEL_IDS[model_id].auto_pick
        and (MODEL_IDS[model_id].caps.first_frame or not first_frame)
        and all(length in MODEL_IDS[model_id].seconds for length in seconds)
    ]
    if not fits:
        return None
    lengths = seconds or (1,)

    def per_second(spec: ModelSpec) -> float:
        return sum(quote(spec, {"seconds": n}) for n in lengths) / sum(lengths)

    return min(fits, key=per_second)  # min 保留先出现的：平价时按配置顺序


def for_upstream(kind: str, model: str) -> ModelSpec | None:
    """The entry behind a model id used by the older project flow.

    That flow stores provider ids (``seedance-2.0fast极速版``) or the plain image
    ids (``gpt-image-2``); both resolve here so its prices come from this table.
    """
    for spec in MODELS:
        if spec.kind == kind and model in {spec.id, spec.upstream}:
            return spec
    return None
