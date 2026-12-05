"""Add independent video replica drafts and batches."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261204_0068"
down_revision = "20261202_0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "video_replica_projects",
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
        sa.Column(
            "analysis_id",
            sa.String(40),
            sa.ForeignKey("ecom_ref_analyses.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("requirement", sa.Text, nullable=False),
        sa.Column("audio", sa.String(16), nullable=False),
        sa.Column(
            "materials",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("batch_id", sa.String(40)),
        sa.Column("batch_name", sa.String(120)),
        *[
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ],
    )
    op.create_index(
        "ix_video_replica_owner",
        "video_replica_projects",
        ["workspace_id", "owner_user_id", "updated_at"],
    )
    op.create_index(
        "ix_video_replica_batch",
        "video_replica_projects",
        ["workspace_id", "owner_user_id", "batch_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_video_replica_batch", table_name="video_replica_projects")
    op.drop_index("ix_video_replica_owner", table_name="video_replica_projects")
    op.drop_table("video_replica_projects")
