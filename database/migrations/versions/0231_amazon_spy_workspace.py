"""Add tenant-scoped Amazon Spy Scout sync, Eligible/Picked/Later tables, and Picked redesign bridge.

Additive, non-destructive schema addition for the isolated Amazon Spy workspace.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0231_amazon_spy_workspace"
down_revision = "0230_cam_mcp_api_credentials"
branch_labels = None
depends_on = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")

    op.create_table(
        "amazon_spy_agents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("machine_label", sa.String(length=100), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("extension_version", sa.String(length=40), nullable=True),
        sa.Column("local_api_version", sa.String(length=40), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_inventory_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_inventory_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_cursor", sa.String(length=180), nullable=True),
        sa.Column("last_error", sa.String(length=160), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_amazon_spy_agents_token_hash"),
    )
    op.create_index("ix_amazon_spy_agents_tenant_seen", "amazon_spy_agents", ["tenant_id", "last_seen_at"])

    op.create_table(
        "amazon_spy_batches",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("batch_id", sa.String(length=80), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "agent_id", "batch_id"),
    )

    op.create_table(
        "amazon_spy_sessions",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("source_session_id", sa.String(length=150), nullable=False),
        sa.Column("mode", sa.String(length=40), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=True),
        sa.Column("phase", sa.String(length=80), nullable=True),
        sa.Column("delivery_zip", sa.String(length=24), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "agent_id", "source_session_id"),
    )

    op.create_table(
        "amazon_spy_keywords",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("source_session_id", sa.String(length=150), nullable=False),
        sa.Column("node_id", sa.String(length=150), nullable=False),
        sa.Column("keyword", sa.String(length=220), nullable=False),
        sa.Column("parent_id", sa.String(length=150), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("occasion_lane", sa.String(length=64), nullable=True),
        sa.Column("source_kind", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=True),
        sa.Column("tm_risk", sa.String(length=40), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "agent_id", "source_session_id", "node_id"),
    )
    op.create_index("ix_amazon_spy_keywords_tenant_kw", "amazon_spy_keywords", ["tenant_id", "keyword"])

    op.create_table(
        "amazon_spy_listings",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("listing_key", sa.String(length=16), nullable=False),
        sa.Column("representative_asin", sa.String(length=16), nullable=True),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("source_session_id", sa.String(length=150), nullable=False),
        sa.Column("keyword", sa.String(length=220), nullable=False),
        sa.Column("source_kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("design_phrase", sa.String(length=320), nullable=True),
        sa.Column("apparel_type", sa.String(length=64), nullable=True),
        sa.Column("fulfillment_class", sa.String(length=40), nullable=True),
        sa.Column("brand_name", sa.String(length=220), nullable=True),
        sa.Column("seller_name", sa.String(length=220), nullable=True),
        sa.Column("merchant_id", sa.String(length=80), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("source_shop_url", sa.Text(), nullable=True),
        sa.Column("full_image_url", sa.Text(), nullable=True),
        sa.Column("thumbnail_url", sa.Text(), nullable=True),
        sa.Column("search_badge", sa.String(length=120), nullable=True),
        sa.Column("bestseller", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("price_usd", sa.Float(), nullable=True),
        sa.Column("bought_past_month", sa.Integer(), nullable=True),
        sa.Column("bsr_clothing", sa.Integer(), nullable=True),
        sa.Column("bsr_sub", sa.Integer(), nullable=True),
        sa.Column("bsr_sub_category", sa.String(length=160), nullable=True),
        sa.Column("date_first_available", sa.String(length=64), nullable=True),
        sa.Column("days_on_market", sa.Integer(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=True),
        sa.Column("item_reviews", sa.Integer(), nullable=True),
        sa.Column("demand_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("qualification_bucket", sa.String(length=32), nullable=True),
        sa.Column("eligibility_gate", sa.String(length=64), nullable=True),
        sa.Column("eligibility_label", sa.String(length=160), nullable=True),
        sa.Column("occasion_lane", sa.String(length=64), nullable=True),
        sa.Column("tm_key", sa.String(length=180), nullable=True),
        sa.Column("tm_risk", sa.String(length=40), nullable=True),
        sa.Column("occurrences", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("keyword_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("variation_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("metadata_json", JSON_DOCUMENT, nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "listing_key"),
    )
    op.create_index(
        "ix_amazon_spy_listings_tenant_current_score",
        "amazon_spy_listings",
        ["tenant_id", "is_current", "demand_score"],
    )
    op.create_index(
        "ix_amazon_spy_listings_tenant_occasion",
        "amazon_spy_listings",
        ["tenant_id", "occasion_lane"],
    )
    op.create_index(
        "ix_amazon_spy_listings_tenant_fulfillment",
        "amazon_spy_listings",
        ["tenant_id", "fulfillment_class"],
    )

    op.create_table(
        "amazon_spy_trademarks",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("agent_id", sa.String(length=36), nullable=False),
        sa.Column("check_id", sa.String(length=180), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("keyword", sa.String(length=220), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("risk", sa.String(length=40), nullable=True),
        sa.Column("live_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dead_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unknown_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matched_json", JSON_DOCUMENT, nullable=True),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "agent_id", "check_id"),
    )

    op.create_table(
        "amazon_spy_picked",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("listing_key", sa.String(length=16), nullable=False),
        sa.Column("redesign_listing_key", sa.String(length=24), nullable=False),
        sa.Column("picked_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "listing_key"),
        sa.UniqueConstraint(
            "tenant_id",
            "redesign_listing_key",
            name="uq_amazon_spy_picked_tenant_redesign_key",
        ),
    )
    op.create_index("ix_amazon_spy_picked_tenant_at", "amazon_spy_picked", ["tenant_id", "picked_at"])

    op.create_table(
        "amazon_spy_later",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("listing_key", sa.String(length=16), nullable=False),
        sa.Column("occasion_lane", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "listing_key"),
    )
    op.create_index("ix_amazon_spy_later_tenant_at", "amazon_spy_later", ["tenant_id", "updated_at"])

    op.create_table(
        "amazon_spy_blacklist",
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("phrase", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "phrase"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")

    op.drop_table("amazon_spy_blacklist")
    op.drop_index("ix_amazon_spy_later_tenant_at", table_name="amazon_spy_later")
    op.drop_table("amazon_spy_later")
    op.drop_index("ix_amazon_spy_picked_tenant_at", table_name="amazon_spy_picked")
    op.drop_table("amazon_spy_picked")
    op.drop_table("amazon_spy_trademarks")
    op.drop_index("ix_amazon_spy_listings_tenant_fulfillment", table_name="amazon_spy_listings")
    op.drop_index("ix_amazon_spy_listings_tenant_occasion", table_name="amazon_spy_listings")
    op.drop_index("ix_amazon_spy_listings_tenant_current_score", table_name="amazon_spy_listings")
    op.drop_table("amazon_spy_listings")
    op.drop_index("ix_amazon_spy_keywords_tenant_kw", table_name="amazon_spy_keywords")
    op.drop_table("amazon_spy_keywords")
    op.drop_table("amazon_spy_sessions")
    op.drop_table("amazon_spy_batches")
    op.drop_index("ix_amazon_spy_agents_tenant_seen", table_name="amazon_spy_agents")
    op.drop_table("amazon_spy_agents")
