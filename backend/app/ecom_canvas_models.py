"""无限画布（合同 4）：画布背后的存储，按「工作区 + 用户」隔离。

画布工程沿用开源项目 infinite-canvas 的文档格式，后端不解析内容，只按
``collection / key`` 存 JSON；二进制原件走生成底座的资产（合同 2），这里只存键。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base
from .models import json_type, utc_now


class EcomCanvasRecord(Base):
    __tablename__ = "ecom_canvas_records"
    __table_args__ = (
        Index(
            "ix_ecom_canvas_record_list",
            "workspace_id",
            "owner_user_id",
            "collection",
            "updated_at",
        ),
    )
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT"), primary_key=True
    )
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    collection: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    # 软删后为 None
    value: Mapped[object | None] = mapped_column(json_type(), nullable=True)
    # 内容摘要：写入时带上次读到的摘要，不一致说明别处改过（409）
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
