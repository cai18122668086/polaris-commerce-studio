"""Allow quarterly (3-month) membership periods (pricing v2, 2026-12-07)."""

import sqlalchemy as sa
from alembic import op

revision = "20261207_0070"
down_revision = "20261205_0069"
branch_labels = None
depends_on = None

OLD = "months IN (1, 12) AND monthly_credits > 0 AND ends_at > starts_at"
NEW = "months IN (1, 3, 12) AND monthly_credits > 0 AND ends_at > starts_at"


def upgrade() -> None:
    with op.batch_alter_table("credit_memberships") as batch:
        batch.drop_constraint("ck_credit_membership_terms", type_="check")
        batch.create_check_constraint("ck_credit_membership_terms", NEW)


def downgrade() -> None:
    # Only reversible while no quarterly membership exists.
    if not op.get_context().as_sql:
        quarterly = op.get_bind().scalar(
            sa.text("SELECT COUNT(*) FROM credit_memberships WHERE months = 3")
        )
        if quarterly:
            raise RuntimeError("quarterly memberships exist; cannot downgrade")
    with op.batch_alter_table("credit_memberships") as batch:
        batch.drop_constraint("ck_credit_membership_terms", type_="check")
        batch.create_check_constraint("ck_credit_membership_terms", OLD)
