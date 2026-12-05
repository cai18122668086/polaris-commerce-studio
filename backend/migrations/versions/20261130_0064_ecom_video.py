"""电商视频生成：项目表与分镜表（新增两张表，不动现有表）。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261130_0064"
down_revision = "20261129_0063"
branch_labels = None
depends_on = None


def _json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _stamps() -> list[sa.Column]:
    return [
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        )
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.create_table(
        "ecom_video_projects",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column(
            "workspace_id",
            sa.String(40),
            sa.ForeignKey("workspaces.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "owner_user_id",
            sa.String(40),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("product", _json(), nullable=False),
        sa.Column("settings", _json(), nullable=False),
        sa.Column("files", _json(), nullable=False),
        sa.Column("plan_status", sa.String(16), nullable=False),
        sa.Column("plan_error", sa.Text(), nullable=True),
        sa.Column("plan_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("analysis", _json(), nullable=False),
        sa.Column("final_status", sa.String(16), nullable=False),
        sa.Column("final_file", sa.String(120), nullable=True),
        sa.Column("final_error", sa.Text(), nullable=True),
        sa.Column("final_started_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
    )
    op.create_index(
        "ix_ecom_video_project_owner",
        "ecom_video_projects",
        ["workspace_id", "owner_user_id", "updated_at"],
    )
    op.create_table(
        "ecom_video_shots",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(40),
            sa.ForeignKey("ecom_video_projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("seconds", sa.Integer(), nullable=False),
        sa.Column("reference_note", sa.Text(), nullable=False),
        sa.Column("image_prompt", sa.Text(), nullable=False),
        sa.Column("video_prompt", sa.Text(), nullable=False),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("image_status", sa.String(16), nullable=False),
        sa.Column("image_file", sa.String(120), nullable=True),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("image_error", sa.Text(), nullable=True),
        sa.Column("image_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("video_model", sa.String(60), nullable=False),
        sa.Column("video_status", sa.String(16), nullable=False),
        sa.Column("video_task_id", sa.String(120), nullable=True),
        sa.Column("video_file", sa.String(120), nullable=True),
        sa.Column("video_error", sa.Text(), nullable=True),
        sa.Column("video_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("video_lease_until", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
    )
    op.create_index(
        "ix_ecom_video_shot_project", "ecom_video_shots", ["project_id", "position"]
    )
    op.create_index(
        "ix_ecom_video_shot_video_status",
        "ecom_video_shots",
        ["video_status", "video_started_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_ecom_video_shot_video_status", table_name="ecom_video_shots")
    op.drop_index("ix_ecom_video_shot_project", table_name="ecom_video_shots")
    op.drop_table("ecom_video_shots")
    op.drop_index("ix_ecom_video_project_owner", table_name="ecom_video_projects")
    op.drop_table("ecom_video_projects")
