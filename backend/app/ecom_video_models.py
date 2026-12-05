"""电商视频生成：项目与分镜（与数字人口播的「视频创作」相互独立）。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import TimestampMixin, json_type


class EcomVideoProjectRecord(TimestampMixin, Base):
    """One e-commerce video: product inputs, the plan state and the final cut.

    ``mode`` is ``benchmark`` (product + 对标视频 → 反推分镜) or ``auto``
    (product images + info → AI 写分镜). Uploaded and generated files live in
    ``<video_media_dir>/ecom-video/<id>/``; ``files`` only stores file names.
    """

    __tablename__ = "ecom_video_projects"
    __table_args__ = (
        Index(
            "ix_ecom_video_project_owner",
            "workspace_id",
            "owner_user_id",
            "updated_at",
        ),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT")
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    mode: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(120))
    product: Mapped[dict] = mapped_column(json_type(), default=dict)
    settings: Mapped[dict] = mapped_column(json_type(), default=dict)
    files: Mapped[dict] = mapped_column(json_type(), default=dict)
    # draft | planning | planned | failed
    plan_status: Mapped[str] = mapped_column(String(16), default="draft")
    plan_error: Mapped[str | None] = mapped_column(Text)
    plan_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    analysis: Mapped[dict] = mapped_column(json_type(), default=dict)
    # idle | running | ready | failed
    final_status: Mapped[str] = mapped_column(String(16), default="idle")
    final_file: Mapped[str | None] = mapped_column(String(120))
    final_error: Mapped[str | None] = mapped_column(Text)
    final_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EcomVideoShotRecord(TimestampMixin, Base):
    """One shot: prompts the user can edit, its storyboard image and its clip."""

    __tablename__ = "ecom_video_shots"
    __table_args__ = (
        Index("ix_ecom_video_shot_project", "project_id", "position"),
        Index("ix_ecom_video_shot_video_status", "video_status", "video_started_at"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("ecom_video_projects.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(40), default="")
    seconds: Mapped[int] = mapped_column(Integer, default=5)
    reference_note: Mapped[str] = mapped_column(Text, default="")
    image_prompt: Mapped[str] = mapped_column(Text, default="")
    video_prompt: Mapped[str] = mapped_column(Text, default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    # idle | running | ready | failed
    image_status: Mapped[str] = mapped_column(String(16), default="idle")
    image_file: Mapped[str | None] = mapped_column(String(120))
    # 通道托管的原图地址：只收公网图片地址的视频模型（Veo）用它做首帧
    image_url: Mapped[str | None] = mapped_column(Text)
    image_error: Mapped[str | None] = mapped_column(Text)
    image_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    video_model: Mapped[str] = mapped_column(String(60), default="")
    video_status: Mapped[str] = mapped_column(String(16), default="idle")
    video_task_id: Mapped[str | None] = mapped_column(String(120))
    video_file: Mapped[str | None] = mapped_column(String(120))
    video_error: Mapped[str | None] = mapped_column(Text)
    video_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 调度租约：到这个时间之前由某个进程在处理/不需要再查
    video_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
