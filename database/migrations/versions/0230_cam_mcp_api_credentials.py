"""Add scoped MCP API credentials, fixed-window rate limits, and idempotency records.

Additive, non-destructive schema addition for the Stateless Streamable HTTP CAM MCP server.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0230_cam_mcp_api_credentials"
down_revision = "0229_etsy_occasion_rank_v4"
branch_labels = None
depends_on = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")

    op.create_table(
        "mcp_api_credentials",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("membership_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("key_prefix", sa.String(length=32), nullable=False),
        sa.Column("secret_hash", sa.String(length=64), nullable=False),
        sa.Column("allowed_permissions", JSON_DOCUMENT, nullable=False),
        sa.Column("allow_mutations", sa.Boolean(), nullable=False),
        sa.Column("rate_limit_per_minute", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active','revoked')", name="ck_mcp_api_credentials_status"),
        sa.CheckConstraint(
            "rate_limit_per_minute >= 1 AND rate_limit_per_minute <= 1200",
            name="ck_mcp_api_credentials_rate_limit",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
            name="fk_mcp_api_credentials_tenant_membership",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("secret_hash", name="uq_mcp_api_credentials_secret_hash"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_mcp_api_credentials_tenant_id"),
    )
    op.create_index(
        "ix_mcp_api_credentials_tenant_status",
        "mcp_api_credentials",
        ["tenant_id", "status"],
    )
    op.create_index(
        "ix_mcp_api_credentials_user_status",
        "mcp_api_credentials",
        ["user_id", "status"],
    )

    op.create_table(
        "mcp_rate_limit_windows",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("credential_id", sa.String(length=36), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["credential_id"], ["mcp_api_credentials.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "credential_id",
            "window_start",
            name="uq_mcp_rate_limit_windows_cred_window",
        ),
    )
    op.create_index(
        "ix_mcp_rate_limit_windows_window_start",
        "mcp_rate_limit_windows",
        ["window_start"],
    )

    op.create_table(
        "mcp_idempotency_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=255), nullable=False),
        sa.Column("credential_id", sa.String(length=36), nullable=False),
        sa.Column("tool_name", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("response_json", JSON_DOCUMENT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "credential_id"],
            ["mcp_api_credentials.tenant_id", "mcp_api_credentials.id"],
            ondelete="CASCADE",
            name="fk_mcp_idempotency_tenant_credential",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "credential_id",
            "tool_name",
            "idempotency_key",
            name="uq_mcp_idempotency_scope_key",
        ),
    )
    op.create_index(
        "ix_mcp_idempotency_created_at",
        "mcp_idempotency_records",
        ["created_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '30s'")

    op.drop_index("ix_mcp_idempotency_created_at", table_name="mcp_idempotency_records")
    op.drop_table("mcp_idempotency_records")

    op.drop_index("ix_mcp_rate_limit_windows_window_start", table_name="mcp_rate_limit_windows")
    op.drop_table("mcp_rate_limit_windows")

    op.drop_index("ix_mcp_api_credentials_user_status", table_name="mcp_api_credentials")
    op.drop_index("ix_mcp_api_credentials_tenant_status", table_name="mcp_api_credentials")
    op.drop_table("mcp_api_credentials")
