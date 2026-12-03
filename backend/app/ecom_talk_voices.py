"""电商视频的音色来源：和数字人口播同一套——系统音色库 + 当前用户的克隆音色。

* 系统音色：``video_voice_catalog.VOICES`` 里的普通话音色（口播稿是中文，配音按
  普通话合成），id 是 ``mm-voice-…``；走 MiniMax 语音（``video_tts``）。
* 克隆音色：``video_cloned_voices`` 表里属于这个工作区、这个用户、已经就绪的行，
  id 是 ``cv-voice-…``；走克隆时用的声音通道（``video_cosyvoice``）。
* 原来固定的 4 个音色（``VOICE_IDS``）都在系统音色库里，id 不变，第一个是默认。

选择器直接用口播的 ``GET /video-studio/…/voices``；这里只管校验和解析。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import video_cosyvoice
from .config import Settings
from .errors import ApiError
from .gen_voice import CLONE_CHANNEL
from .video_voice_catalog import VOICES
from .video_voice_models import VideoClonedVoiceRecord

# 第一期固定给的 4 个音色（音色目录的 key；第一个是默认）。老项目存的就是这些 id
VOICE_IDS = (
    "mm-voice-8e7f274efe1d9ae2babb",  # 温暖女声 · 日常种草（小样用的）
    "mm-voice-922f064b150dcfbd898f",  # 亲切女声 · 生活分享
    "mm-voice-8b222c735591f6a2c10c",  # 温和男声 · 好物分享
    "mm-voice-bc013a6bdbebeee55def",  # 直爽少年男声 · 开箱测评
)
CLONE_PREFIX = "cv-voice-"
LANGUAGE = "中文 (普通话)"


def system_voice(key: str) -> dict[str, Any] | None:
    """系统音色库里能给电商视频用的一个音色；不是就返回 None。"""
    voice = VOICES.get(key)
    if voice is None:
        return None
    return voice if key in VOICE_IDS or voice.get("language") == LANGUAGE else None


def _clone(
    session: Session, workspace_id: str, user_id: str, key: str
) -> VideoClonedVoiceRecord | None:
    return session.scalar(
        select(VideoClonedVoiceRecord).where(
            VideoClonedVoiceRecord.id == key,
            VideoClonedVoiceRecord.workspace_id == workspace_id,
            VideoClonedVoiceRecord.owner_user_id == user_id,
        )
    )


def usable_clone(
    settings: Settings, session: Session, workspace_id: str, user_id: str, key: str
) -> VideoClonedVoiceRecord:
    """这个用户自己的、能拿来配音的克隆音色；否则抛中文原因。

    别人的克隆音色和不存在的一样回「没有找到」，不透露它存在。
    """
    row = _clone(session, workspace_id, user_id, key)
    if row is None:
        raise ApiError(
            404, "ECOM_TALK_VOICE_NOT_FOUND", "没有找到这个克隆音色，请重新选择。"
        )
    if row.status != "ready" or not row.provider_voice_id:
        raise ApiError(
            409,
            "ECOM_TALK_VOICE_NOT_READY",
            "这个克隆音色还没有就绪，请先到声音库确认克隆完成。",
        )
    # 模拟通道不调真实配音，不要求声音服务已配置
    if not settings.ecom_video_mock and (
        not video_cosyvoice.ready(settings)
        or row.model != video_cosyvoice.MODEL
        or row.provider_workspace != video_cosyvoice.account_scope(settings)
    ):
        raise ApiError(
            409,
            "ECOM_TALK_VOICE_UNAVAILABLE",
            "克隆音色暂时不能用于配音，请先换一个系统音色。",
        )
    return row


def check(
    settings: Settings, session: Session, workspace_id: str, user_id: str, key: str
) -> None:
    """建项目、换音色时的校验：系统音色库里的，或者自己的克隆音色。"""
    if system_voice(key) is not None:
        return
    if key.startswith(CLONE_PREFIX):
        usable_clone(settings, session, workspace_id, user_id, key)
        return
    raise ApiError(422, "ECOM_TALK_VOICE_UNKNOWN", "没有这个音色。")


def channel(
    settings: Settings, session: Session, workspace_id: str, user_id: str, key: str
) -> str:
    """音色 id → ``speak_lines`` 要的通道音色。

    系统音色是 MiniMax 的 voice_id；克隆音色是 ``cosyvoice:<通道里的音色 id>``
    （归属和状态在这里再核一遍：选完之后可能被删掉）。认不出的原样返回。
    """
    if key.startswith(CLONE_PREFIX):
        row = usable_clone(settings, session, workspace_id, user_id, key)
        return CLONE_CHANNEL + str(row.provider_voice_id)
    voice = VOICES.get(key)
    return str(voice["voice_id"]) if voice else key
