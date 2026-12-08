"""Persist SMS Listing Ideas lifecycle independently from Picked."""
from alembic import op
import sqlalchemy as sa

revision = "0226_etsy_listing_idea_status"
down_revision = "0225_deferred_error_lookup"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "etsy_spy_listing_idea_lifecycle",
        sa.Column("tenant_id", sa.String(255), nullable=False),
        sa.Column("listing_key", sa.String(150), nullable=False),
        sa.Column("idea_id", sa.String(36), nullable=False),
        sa.Column("idea_code", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("workflow", sa.String(16), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evidence", sa.String(40), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "listing_key", "idea_id"),
    )


def downgrade():
    op.drop_table("etsy_spy_listing_idea_lifecycle")
