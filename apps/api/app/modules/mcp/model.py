from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


def new_id() -> str:
    return str(uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class McpApiCredentialModel(Base):
    __tablename__ = "mcp_api_credentials"
    __table_args__ = (
        UniqueConstraint("secret_hash", name="uq_mcp_api_credentials_secret_hash"),
        UniqueConstraint("tenant_id", "id", name="uq_mcp_api_credentials_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.id"],
            ondelete="CASCADE",
            name="fk_mcp_api_credentials_tenant_membership",
        ),
        CheckConstraint(
            "status IN ('active','revoked')",
            name="ck_mcp_api_credentials_status",
        ),
        CheckConstraint(
            "rate_limit_per_minute >= 1 AND rate_limit_per_minute <= 1200",
            name="ck_mcp_api_credentials_rate_limit",
        ),
        Index("ix_mcp_api_credentials_tenant_status", "tenant_id", "status"),
        Index("ix_mcp_api_credentials_user_status", "user_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    membership_id: Mapped[str] = mapped_column(String(36), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    allowed_permissions: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT, nullable=False, default=list
    )
    allow_mutations: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class McpRateLimitWindowModel(Base):
    __tablename__ = "mcp_rate_limit_windows"
    __table_args__ = (
        UniqueConstraint(
            "credential_id",
            "window_start",
            name="uq_mcp_rate_limit_windows_cred_window",
        ),
        Index("ix_mcp_rate_limit_windows_window_start", "window_start"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    credential_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("mcp_api_credentials.id", ondelete="CASCADE"),
        nullable=False,
    )
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class McpIdempotencyRecordModel(Base):
    __tablename__ = "mcp_idempotency_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "credential_id"],
            ["mcp_api_credentials.tenant_id", "mcp_api_credentials.id"],
            ondelete="CASCADE",
            name="fk_mcp_idempotency_tenant_credential",
        ),
        UniqueConstraint(
            "tenant_id",
            "credential_id",
            "tool_name",
            "idempotency_key",
            name="uq_mcp_idempotency_scope_key",
        ),
        Index("ix_mcp_idempotency_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False)
    credential_id: Mapped[str] = mapped_column(String(36), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
