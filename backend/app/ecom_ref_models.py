"""对标做同款：对标视频的结构化拆解（爆款复刻、参考同款重拍、反推提示词共用）。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import TimestampMixin, json_type


class EcomRefAnalysisRecord(TimestampMixin, Base):
    """One uploaded reference video and its breakdown.

    Files (the video, key frames, first frames) live in
    ``<video_media_dir>/ecom-ref/<id>/``. ``result`` follows the agreed
    breakdown shape (duration, aspect, shots, speech, music, summary, hooks);
    ``prompts`` is the editable 反推提示词 written from it.
    """

    __tablename__ = "ecom_ref_analyses"
    __table_args__ = (
        Index(
            "ix_ecom_ref_analysis_owner", "workspace_id", "owner_user_id", "updated_at"
        ),
        Index("ix_ecom_ref_analysis_status", "status", "started_at"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT")
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(String(120))
    video_file: Mapped[str] = mapped_column(String(120))
    # queued | running | ready | failed
    status: Mapped[str] = mapped_column(String(16), default="queued")
    # running 时：cutting | transcribing | describing | summarizing
    stage: Mapped[str | None] = mapped_column(String(24))
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict] = mapped_column(json_type(), default=dict)
    # 反推提示词：{"overall": str, "shots": [str], "status": idle|running|ready|failed}
    prompts: Mapped[dict] = mapped_column(json_type(), default=dict)
    # 用户勾选「我确认有权参考该视频…」的时间
    consent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
