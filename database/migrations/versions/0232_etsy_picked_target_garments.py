"""Add target_garments JSON list to etsy_spy_picked for sequential multi-garment bundles.

Additive, non-destructive schema addition. Existing Picked rows default to ["C1717"].
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0232_etsy_picked_target_garments"
down_revision = "0231_amazon_spy_workspace"
branch_labels = None
depends_on = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")
        default_expr = sa.text("'[\"C1717\"]'::jsonb")
    else:
        default_expr = sa.text("'[\"C1717\"]'")

    op.add_column(
        "etsy_spy_picked",
        sa.Column(
            "target_garments",
            JSON_DOCUMENT,
            nullable=False,
            server_default=default_expr,
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")

    op.drop_column("etsy_spy_picked", "target_garments")
