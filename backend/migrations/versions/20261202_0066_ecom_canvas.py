"""无限画布：画布存储表（新增一张表，不动现有表）。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261202_0066"
# 总控集成时与 0065 / 0067 串起来
down_revision = "20261202_0065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ecom_canvas_records",
        sa.Column(
            "workspace_id",
            sa.String(40),
            sa.ForeignKey("workspaces.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column(
            "owner_user_id",
            sa.String(40),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("collection", sa.String(40), primary_key=True),
        sa.Column("key", sa.String(200), primary_key=True),
        sa.Column(
            "value",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ecom_canvas_record_list",
        "ecom_canvas_records",
        ["workspace_id", "owner_user_id", "collection", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_ecom_canvas_record_list", table_name="ecom_canvas_records")
    op.drop_table("ecom_canvas_records")
