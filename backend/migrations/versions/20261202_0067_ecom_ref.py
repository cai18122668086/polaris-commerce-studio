"""对标做同款：对标视频拆解表（新增一张表，不动现有表）。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261202_0067"
down_revision = "20261130_0064"  # 总控集成时串到 0066 之后
branch_labels = None
depends_on = None


def _json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "ecom_ref_analyses",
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
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("video_file", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(24), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("result", _json(), nullable=False),
        sa.Column("prompts", _json(), nullable=False),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
        "ix_ecom_ref_analysis_owner",
        "ecom_ref_analyses",
        ["workspace_id", "owner_user_id", "updated_at"],
    )
    op.create_index(
        "ix_ecom_ref_analysis_status", "ecom_ref_analyses", ["status", "started_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_ecom_ref_analysis_status", table_name="ecom_ref_analyses")
    op.drop_index("ix_ecom_ref_analysis_owner", table_name="ecom_ref_analyses")
    op.drop_table("ecom_ref_analyses")
