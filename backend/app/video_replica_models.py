"""The video workbench owns drafts; each approved plan uses a generation project."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import TimestampMixin, json_type

VIDEO_REPLICA_MODE = "video_replica"
VIDEO_REPLICA_ANALYSIS_PREFIX = "vrep_"
REPLICA_VIDEO_MODEL = "Minimax-H3-768p-913"


class VideoReplicaRecord(TimestampMixin, Base):
    __tablename__ = "video_replica_projects"
    __table_args__ = (
        Index("ix_video_replica_owner", "workspace_id", "owner_user_id", "updated_at"),
        Index("ix_video_replica_batch", "workspace_id", "owner_user_id", "batch_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT")
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    analysis_id: Mapped[str] = mapped_column(
        ForeignKey("ecom_ref_analyses.id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(String(120))
    requirement: Mapped[str] = mapped_column(Text, default="")
    audio: Mapped[str] = mapped_column(String(16), default="clips")
    materials: Mapped[dict[str, str]] = mapped_column(json_type(), default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=0)
    batch_id: Mapped[str | None] = mapped_column(String(40))
    batch_name: Mapped[str | None] = mapped_column(String(120))


class VideoReplicaUpscaleRecord(TimestampMixin, Base):
    __tablename__ = "video_replica_upscales"
    __table_args__ = (Index("ix_replica_upscale_due", "status", "next_check_at"),)

    version_id: Mapped[str] = mapped_column(
        ForeignKey("ecom_video_projects.id", ondelete="CASCADE"), primary_key=True
    )
    resolution: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16))
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_id: Mapped[str | None] = mapped_column(String(100))
    source_file: Mapped[str | None] = mapped_column(String(120))
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    file: Mapped[str | None] = mapped_column(String(120))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
