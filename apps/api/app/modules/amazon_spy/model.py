"""Tenant-scoped SQLAlchemy models for the CAM Cloud Amazon Spy workspace."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSON_DOCUMENT = JSON().with_variant(postgresql.JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AmazonSpyAgent(Base):
    __tablename__ = "amazon_spy_agents"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_amazon_spy_agents_token_hash"),
        Index("ix_amazon_spy_agents_tenant_seen", "tenant_id", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    machine_label: Mapped[str | None] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    extension_version: Mapped[str | None] = mapped_column(String(40))
    local_api_version: Mapped[str | None] = mapped_column(String(40))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_inventory_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_inventory_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    last_cursor: Mapped[str | None] = mapped_column(String(180))
    last_error: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpyBatch(Base):
    __tablename__ = "amazon_spy_batches"

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    row_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpySession(Base):
    __tablename__ = "amazon_spy_sessions"

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_session_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    mode: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str | None] = mapped_column(String(50))
    phase: Mapped[str | None] = mapped_column(String(80))
    delivery_zip: Mapped[str | None] = mapped_column(String(24))
    revision: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AmazonSpyKeyword(Base):
    __tablename__ = "amazon_spy_keywords"
    __table_args__ = (Index("ix_amazon_spy_keywords_tenant_kw", "tenant_id", "keyword"),)

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_session_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(220), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String(150))
    depth: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    priority: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    occasion_lane: Mapped[str | None] = mapped_column(String(64))
    source_kind: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str | None] = mapped_column(String(40))
    tm_risk: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpyListing(Base):
    __tablename__ = "amazon_spy_listings"
    __table_args__ = (
        Index("ix_amazon_spy_listings_tenant_current_score", "tenant_id", "is_current", "demand_score"),
        Index("ix_amazon_spy_listings_tenant_occasion", "tenant_id", "occasion_lane"),
        Index("ix_amazon_spy_listings_tenant_fulfillment", "tenant_id", "fulfillment_class"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    listing_key: Mapped[str] = mapped_column(String(16), primary_key=True)
    representative_asin: Mapped[str | None] = mapped_column(String(16))
    agent_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_session_id: Mapped[str] = mapped_column(String(150), nullable=False)
    keyword: Mapped[str] = mapped_column(String(220), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="search")
    title: Mapped[str] = mapped_column(Text(), nullable=False)
    design_phrase: Mapped[str | None] = mapped_column(String(320))
    apparel_type: Mapped[str | None] = mapped_column(String(64))
    fulfillment_class: Mapped[str | None] = mapped_column(String(40))
    brand_name: Mapped[str | None] = mapped_column(String(220))
    seller_name: Mapped[str | None] = mapped_column(String(220))
    merchant_id: Mapped[str | None] = mapped_column(String(80))
    url: Mapped[str | None] = mapped_column(Text())
    source_shop_url: Mapped[str | None] = mapped_column(Text())
    full_image_url: Mapped[str | None] = mapped_column(Text())
    thumbnail_url: Mapped[str | None] = mapped_column(Text())
    search_badge: Mapped[str | None] = mapped_column(String(120))
    bestseller: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    price_usd: Mapped[float | None] = mapped_column(Float())
    bought_past_month: Mapped[int | None] = mapped_column(Integer())
    bsr_clothing: Mapped[int | None] = mapped_column(Integer())
    bsr_sub: Mapped[int | None] = mapped_column(Integer())
    bsr_sub_category: Mapped[str | None] = mapped_column(String(160))
    date_first_available: Mapped[str | None] = mapped_column(String(64))
    days_on_market: Mapped[int | None] = mapped_column(Integer())
    rating: Mapped[float | None] = mapped_column(Float())
    item_reviews: Mapped[int | None] = mapped_column(Integer())
    demand_score: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    qualification_bucket: Mapped[str | None] = mapped_column(String(32))
    eligibility_gate: Mapped[str | None] = mapped_column(String(64))
    eligibility_label: Mapped[str | None] = mapped_column(String(160))
    occasion_lane: Mapped[str | None] = mapped_column(String(64))
    tm_key: Mapped[str | None] = mapped_column(String(180))
    tm_risk: Mapped[str | None] = mapped_column(String(40))
    occurrences: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    keyword_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    variation_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSON_DOCUMENT)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpyTrademark(Base):
    __tablename__ = "amazon_spy_trademarks"

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    check_id: Mapped[str] = mapped_column(String(180), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="product")
    keyword: Mapped[str | None] = mapped_column(String(220))
    title: Mapped[str | None] = mapped_column(Text())
    status: Mapped[str | None] = mapped_column(String(32))
    risk: Mapped[str | None] = mapped_column(String(40))
    live_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    dead_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    unknown_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    matched_json: Mapped[list | None] = mapped_column(JSON_DOCUMENT)
    source: Mapped[str | None] = mapped_column(String(120))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AmazonSpyPicked(Base):
    __tablename__ = "amazon_spy_picked"
    __table_args__ = (
        UniqueConstraint("tenant_id", "redesign_listing_key", name="uq_amazon_spy_picked_tenant_redesign_key"),
        Index("ix_amazon_spy_picked_tenant_at", "tenant_id", "picked_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    listing_key: Mapped[str] = mapped_column(String(16), primary_key=True)
    redesign_listing_key: Mapped[str] = mapped_column(String(24), nullable=False)
    picked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpyLater(Base):
    __tablename__ = "amazon_spy_later"
    __table_args__ = (Index("ix_amazon_spy_later_tenant_at", "tenant_id", "updated_at"),)

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    listing_key: Mapped[str] = mapped_column(String(16), primary_key=True)
    occasion_lane: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AmazonSpyBlacklist(Base):
    __tablename__ = "amazon_spy_blacklist"

    tenant_id: Mapped[str] = mapped_column(
        String(255), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    phrase: Mapped[str] = mapped_column(String(120), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
