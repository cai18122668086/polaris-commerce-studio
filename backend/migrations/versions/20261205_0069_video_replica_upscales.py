"""Store optional Renderful derivatives separately from replica films."""

import sqlalchemy as sa
from alembic import op

revision = "20261205_0069"
down_revision = "20261204_0068"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "video_replica_upscales",
        sa.Column(
            "version_id",
            sa.String(40),
            sa.ForeignKey("ecom_video_projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("resolution", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("provider_id", sa.String(100)),
        sa.Column("source_file", sa.String(120)),
        sa.Column("source_sha256", sa.String(64)),
        sa.Column("file", sa.String(120)),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("error", sa.Text()),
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
        "ix_replica_upscale_due", "video_replica_upscales", ["status", "next_check_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_replica_upscale_due", table_name="video_replica_upscales")
    op.drop_table("video_replica_upscales")
