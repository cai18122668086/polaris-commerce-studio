"""通用生成底座：gen_jobs 与 gen_assets（新增两张表，不动现有表）。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261202_0065"
down_revision = "20261130_0064"
branch_labels = None
depends_on = None


def _json() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _owner() -> list[sa.Column]:
    return [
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
    ]


def _created() -> sa.Column:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "gen_jobs",
        sa.Column("id", sa.String(40), primary_key=True),
        *_owner(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("model", sa.String(60), nullable=False),
        sa.Column("params", _json(), nullable=False),
        sa.Column("inputs", _json(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=True),
        sa.Column("provider_task_id", sa.String(160), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("credits_reserved", sa.Integer(), server_default="0", nullable=False),
        sa.Column("credits_charged", sa.Integer(), server_default="0", nullable=False),
        sa.Column("outputs", _json(), nullable=False),
        sa.Column("source", _json(), nullable=True),
        sa.Column("source_kind", sa.String(16), nullable=True),
        sa.Column("source_id", sa.String(80), nullable=True),
        _created(),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_gen_jobs_owner", "gen_jobs", ["workspace_id", "owner_user_id", "created_at"]
    )
    op.create_index("ix_gen_jobs_status", "gen_jobs", ["status", "created_at"])
    op.create_index(
        "ix_gen_jobs_source", "gen_jobs", ["workspace_id", "source_kind", "source_id"]
    )
    op.create_table(
        "gen_assets",
        sa.Column("id", sa.String(40), primary_key=True),
        *_owner(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("file", sa.String(120), nullable=True),
        sa.Column("public_url", sa.Text(), nullable=True),
        sa.Column("meta", _json(), nullable=False),
        sa.Column("job_id", sa.String(40), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        _created(),
    )
    op.create_index(
        "ix_gen_assets_owner",
        "gen_assets",
        ["workspace_id", "owner_user_id", "created_at"],
    )
    op.create_index("ix_gen_assets_job", "gen_assets", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_gen_assets_job", table_name="gen_assets")
    op.drop_index("ix_gen_assets_owner", table_name="gen_assets")
    op.drop_table("gen_assets")
    op.drop_index("ix_gen_jobs_source", table_name="gen_jobs")
    op.drop_index("ix_gen_jobs_status", table_name="gen_jobs")
    op.drop_index("ix_gen_jobs_owner", table_name="gen_jobs")
    op.drop_table("gen_jobs")
