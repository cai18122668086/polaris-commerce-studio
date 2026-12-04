"""出镜人物从形象库里选（口播带货）：「我的形象」和「固定形象」。

选中的形象只取它的封面照，建项目时存成这个项目的人物照（``person-1.*``），之后和
用户直接上传的人物照走同一条路（``ecom_talk_refs``）。公共数字人不接（12-03 总控定）：
「我的形象」只列用户自己上传的形象，「固定形象」里搭的是公共数字人的不列。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import WorkspaceContext
from .errors import ApiError
from .video_avatar_access import avatar_scope
from .video_generation_models import VideoAvatarRecord
from .video_persona_models import VideoPersonaRecord

AVATAR, PERSONA = "avatar", "persona"
OWN_PREFIX = "own-avatar-"  # 用户自己上传的形象（形象库里标「我的形象」）
PUBLIC = "quanyu_public"
SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def _cover(row: VideoAvatarRecord | None) -> Path | None:
    """能当人物照的封面：形象还在、不是公共数字人、封面文件在。"""
    if row is None or not row.active or row.source == PUBLIC or not row.cover_path:
        return None
    path = Path(row.cover_path)
    return path if path.suffix.lower() in SUFFIXES and path.is_file() else None


def _avatars(
    session: Session, workspace: WorkspaceContext, ids: set[str] | None = None
) -> dict[str, VideoAvatarRecord]:
    query = select(VideoAvatarRecord).where(avatar_scope(workspace))
    if ids is not None:
        query = query.where(VideoAvatarRecord.id.in_(ids))
    return {row.id: row for row in session.scalars(query).all()}


def _root(workspace: WorkspaceContext, avatar_id: str) -> str:
    return (
        f"/api/v1/video-studio/workspaces/{workspace.workspace_id}"
        f"/avatars/{avatar_id}/cover"
    )


def sources(session: Session, workspace: WorkspaceContext) -> list[dict[str, Any]]:
    """创建页「出镜人物」能选的：我的形象、固定形象（各按名字排）。"""
    personas = list(
        session.scalars(
            select(VideoPersonaRecord)
            .where(
                VideoPersonaRecord.workspace_id == workspace.workspace_id,
                VideoPersonaRecord.owner_user_id == workspace.principal.user_id,
            )
            .order_by(VideoPersonaRecord.name)
        ).all()
    )
    avatars = _avatars(session, workspace)
    result: list[dict[str, Any]] = [
        {
            "kind": AVATAR,
            "id": row.id,
            "name": row.name,
            "cover_url": _root(workspace, row.id),
            "voice": None,
        }
        for row in sorted(avatars.values(), key=lambda item: item.name)
        if row.id.startswith(OWN_PREFIX) and _cover(row) is not None
    ]
    result += [
        {
            "kind": PERSONA,
            "id": row.id,
            "name": row.name,
            "cover_url": _root(workspace, row.avatar_id),
            "voice": row.voice_id,
        }
        for row in personas
        if _cover(avatars.get(row.avatar_id)) is not None
    ]
    return result


def parse(value: str) -> tuple[str, str] | None:
    """建项目表单里的 ``person_from``：``avatar:<id>`` 或 ``persona:<id>``；
    空串是没选。"""
    text = value.strip()
    if not text:
        return None
    kind, _, key = text.partition(":")
    if kind not in (AVATAR, PERSONA) or not key.strip():
        raise ApiError(
            422, "ECOM_TALK_PERSON_SOURCE", "出镜人物没有选对，请重新选一次。"
        )
    return kind, key.strip()


def cover_of(
    session: Session, workspace: WorkspaceContext, kind: str, key: str
) -> Path:
    """选中的形象的封面照；不在、不是自己的、是公共数字人都按没找到。"""
    if kind == PERSONA:
        persona = session.scalar(
            select(VideoPersonaRecord).where(
                VideoPersonaRecord.id == key,
                VideoPersonaRecord.workspace_id == workspace.workspace_id,
                VideoPersonaRecord.owner_user_id == workspace.principal.user_id,
            )
        )
        avatar_id = persona.avatar_id if persona is not None else ""
    else:
        avatar_id = key if key.startswith(OWN_PREFIX) else ""
    cover = _cover(_avatars(session, workspace, {avatar_id}).get(avatar_id))
    if cover is None:
        raise ApiError(
            404,
            "ECOM_TALK_PERSON_NOT_FOUND",
            "没找到这个形象，可能已经删掉了；请重新选，或直接上传人物照。",
        )
    return cover


def store(cover: Path, directory: Path) -> str:
    """封面照存成项目的人物照，返回文件名。"""
    target = directory / f"person-1{cover.suffix.lower()}"
    shutil.copyfile(cover, target)
    return target.name
