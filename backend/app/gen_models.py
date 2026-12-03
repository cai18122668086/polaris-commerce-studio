"""通用生成底座：生成任务与资产两张表（合同 1、2）。

``gen_jobs`` 是一个队列：文本/图片/视频/音频任务都在这里排队、调度、扣积分；
产物统一落成 ``gen_assets``。文件放 ``<video_media_dir>/gen-assets/<workspace_id>/``，
表里只存文件名。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import json_type, utc_now


class GenJobRecord(Base):
    """One generation request and its whole lifecycle.

    ``status``: queued | running | ready | failed | canceled.
    ``stage`` (running only): submitting | generating | downloading; ``queued``
    while queued; null once finished.
    ``lease_until`` is the scheduler lease (see ``gen_engine``): until then a
    process owns the row, or the next status query is not due yet.
    """

    __tablename__ = "gen_jobs"
    __table_args__ = (
        Index("ix_gen_jobs_owner", "workspace_id", "owner_user_id", "created_at"),
        Index("ix_gen_jobs_status", "status", "created_at"),
        Index("ix_gen_jobs_source", "workspace_id", "source_kind", "source_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT")
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    kind: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(60))
    params: Mapped[dict] = mapped_column(json_type(), default=dict)
    inputs: Mapped[list] = mapped_column(json_type(), default=list)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    stage: Mapped[str | None] = mapped_column(String(16), default="queued")
    provider_task_id: Mapped[str | None] = mapped_column(String(160))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 下载失败后的重试次数（通道下载偶发 504）
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(60))
    error: Mapped[str | None] = mapped_column(Text)
    credits_reserved: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    credits_charged: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    outputs: Mapped[list] = mapped_column(json_type(), default=list)
    source: Mapped[dict | None] = mapped_column(json_type())
    # source.kind / source.id 冗余一份，批量查询按来源过滤用
    source_kind: Mapped[str | None] = mapped_column(String(16))
    source_id: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=sql_text("CURRENT_TIMESTAMP"),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GenAssetRecord(Base):
    """An uploaded, generated or parsed file (or text) a generation can use."""

    __tablename__ = "gen_assets"
    __table_args__ = (
        Index("ix_gen_assets_owner", "workspace_id", "owner_user_id", "created_at"),
        Index("ix_gen_assets_job", "job_id"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT")
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    kind: Mapped[str] = mapped_column(String(16))  # image | video | audio | text
    origin: Mapped[str] = mapped_column(String(16))  # upload | generated | parsed
    name: Mapped[str] = mapped_column(String(200), default="")
    file: Mapped[str | None] = mapped_column(String(120))
    # 通道托管的公网地址（只收公网地址的模型可直接用），可空
    public_url: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(json_type(), default=dict)
    job_id: Mapped[str | None] = mapped_column(String(40))
    text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        server_default=sql_text("CURRENT_TIMESTAMP"),
    )
