"""Tenant-scoped read projection of the independent Windows Etsy Spy databases."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, FetchedValue, Float, Index, Integer, JSON, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class EtsySpyAgent(Base):
    __tablename__ = "etsy_spy_agents"
    __table_args__ = (Index("ix_etsy_spy_agents_tenant_seen", "tenant_id", "last_seen_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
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


class EtsySpyColorFeedback(Base):
    """Explicit user selections/rejections only; no inferred behavior or image."""
    __tablename__ = "etsy_spy_color_feedback"
    __table_args__ = (
        Index("ix_etsy_spy_color_feedback_sha",
              "tenant_id", "output_sha256", "created_at"),
        Index("ix_etsy_spy_color_feedback_listing", "tenant_id", "listing_key"),
    )
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False)
    listing_key: Mapped[str] = mapped_column(String(150), nullable=False)
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    asset_id: Mapped[str] = mapped_column(String(24), nullable=False)
    output_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    color_id: Mapped[str] = mapped_column(String(40), nullable=False)
    action: Mapped[str] = mapped_column(String(12), nullable=False)
    scope: Mapped[str] = mapped_column(String(12), nullable=False)
    print_method: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpyBlacklist(Base):
    """Tenant-owned phrases for listing visibility and future Windows Scout exclusion."""
    __tablename__ = "etsy_spy_blacklist"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    phrase: Mapped[str] = mapped_column(String(120), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpyWinKeyword(Base):
    """Passive, tenant-owned keyword notes; never used by filtering or Scout."""
    __tablename__ = "etsy_spy_win_keywords"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    keyword_key: Mapped[str] = mapped_column(String(220), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(220), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpyParentKeyword(Base):
    """Tenant-owned root Scout priorities; source records remain unchanged."""
    __tablename__ = "etsy_spy_parent_keywords"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    keyword_key: Mapped[str] = mapped_column(String(180), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(180), nullable=False)
    priority: Mapped[int] = mapped_column(Integer(), nullable=False, default=50)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpyPicked(Base):
    """User-picked Etsy listings, stable across sync sessions and source agents."""
    __tablename__ = "etsy_spy_picked"
    __table_args__ = (
        Index("ix_etsy_spy_picked_tenant_at", "tenant_id", "picked_at"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    picked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )
    target_garments: Mapped[list[str]] = mapped_column(
        JSON(), nullable=False, default=lambda: ["C1717"],
    )
    listing_idea_draft: Mapped[dict | None] = mapped_column(JSON(), nullable=True)




class EtsySpyListingImage(Base):
    """Immutable PNG outputs copied from the ImageGen Skill pack ledger.

    Only saved, SHA-verified output slots create rows. Every read and write
    also checks that the Etsy listing is Picked by the same tenant.
    """
    __tablename__ = "etsy_spy_listing_images"
    __table_args__ = (
        Index("ix_etsy_spy_listing_image_counts", "tenant_id", "listing_key", "garment_code"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    pack_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    slot: Mapped[int] = mapped_column(Integer(), primary_key=True)
    garment_code: Mapped[str] = mapped_column(String(10), nullable=False)
    design_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    placement: Mapped[str] = mapped_column(String(48), nullable=False)
    drive_folder_id: Mapped[str] = mapped_column(String(128), nullable=False)
    drive_thumbnail_folder_id: Mapped[str] = mapped_column(String(128), nullable=False)
    drive_manifest_id: Mapped[str | None] = mapped_column(String(128))
    output_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    thumbnail_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    drive_file_id: Mapped[str] = mapped_column(String(128), nullable=False)
    drive_thumbnail_id: Mapped[str] = mapped_column(String(128), nullable=False)
    native_width: Mapped[int | None] = mapped_column(Integer())
    native_height: Mapped[int | None] = mapped_column(Integer())
    source_job_id: Mapped[str | None] = mapped_column(String(128))
    sms_color_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    garment_color_observation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpyListingImageDeletion(Base):
    """Permanent, SHA-bound deletion receipt for one ImageGen output.

    The slot remains available for a *different* newly generated PNG.
    Previously saved PNG receipts cannot repopulate the gallery after
    the user explicitly deleted the original and its Drive thumbnail.
    """
    __tablename__ = "etsy_spy_listing_image_deletions"

    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    pack_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    slot: Mapped[int] = mapped_column(Integer(), primary_key=True)
    output_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class EtsySpySmsStatus(Base):
    """Windows SMS Idea Inbox receipt projection, distinct from Keyword SMS suggestions."""
    __tablename__ = "etsy_spy_sms_statuses"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    sms_code: Mapped[str | None] = mapped_column(String(80))
    sms_id: Mapped[str | None] = mapped_column(String(80))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

class EtsySpyListingIdeaLifecycle(Base):
    """Tenant-scoped last observed SMS state, independent of Picked."""
    __tablename__ = "etsy_spy_listing_idea_lifecycle"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    idea_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idea_code: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    workflow: Mapped[str | None] = mapped_column(String(16))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evidence: Mapped[str] = mapped_column(String(40), nullable=False)


class EtsySpyLaterSeed(Base):
    """Manual Later examples: one topic seed per tenant and Etsy Listing ID."""
    __tablename__ = "etsy_spy_later_seeds"
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    title: Mapped[str] = mapped_column(String(700), nullable=False)
    analysis_json: Mapped[object | None] = mapped_column(JSON())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class EtsySpyLaterMatch(Base):
    """Materialized, reversible Later queue; dismissed suggestions remain suppressed."""
    __tablename__ = "etsy_spy_later_matches"
    __table_args__ = (
        Index("ix_etsy_spy_later_tenant_state", "tenant_id", "state"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    seed_listing_key: Mapped[str | None] = mapped_column(String(150))
    score: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    reason: Mapped[str | None] = mapped_column(String(180))
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="matched")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False,
    )


class EtsySpyReviewReceipt(Base):
    """Agent-scoped, tenant-scoped confirmed Pick/Later/Win receipt.

    Inserted in the same PostgreSQL transaction as the actual decision.
    Retained to make replay after an HTTP timeout provably idempotent.
    """
    __tablename__ = "etsy_spy_review_receipts"
    __table_args__ = (
        Index("ix_etsy_spy_review_receipts_listing", "tenant_id", "listing_key"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    listing_key: Mapped[str] = mapped_column(String(150), nullable=False)
    action: Mapped[str] = mapped_column(String(20), nullable=False)
    keyword: Mapped[str] = mapped_column(String(220), nullable=False)
    evidence_hash: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow,
    )


class EtsySpyBatch(Base):
    __tablename__ = "etsy_spy_sync_batches"
    __table_args__ = (UniqueConstraint("tenant_id", "agent_id", "batch_id", name="uq_etsy_spy_batch"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(36), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(96), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    cursor: Mapped[str | None] = mapped_column(String(180))
    row_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class EtsySpySession(Base):
    __tablename__ = "etsy_spy_sessions"
    __table_args__ = (Index("ix_etsy_spy_sessions_tenant_updated", "tenant_id", "updated_at"),)
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_session_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    mode: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str | None] = mapped_column(String(50))
    phase: Mapped[str | None] = mapped_column(String(80))
    keyword: Mapped[str | None] = mapped_column(String(220))
    revision: Mapped[int] = mapped_column(Integer(), default=0, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EtsySpyKeyword(Base):
    __tablename__ = "etsy_spy_keywords"
    __table_args__ = (Index("ix_etsy_spy_keywords_tenant_keyword", "tenant_id", "keyword"),)
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_session_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(220), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String(150))
    depth: Mapped[int | None] = mapped_column(Integer())
    priority: Mapped[float | None] = mapped_column(Float())
    status: Mapped[str | None] = mapped_column(String(50))
    reason: Mapped[str | None] = mapped_column(Text())
    evidence_json: Mapped[object | None] = mapped_column(JSON())
    source_url: Mapped[str | None] = mapped_column(Text())
    matched_count: Mapped[int | None] = mapped_column(Integer())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EtsySpyListing(Base):
    __tablename__ = "etsy_spy_listings"
    __table_args__ = (
        Index("ix_etsy_spy_listings_tenant_observed", "tenant_id", "observed_at"),
        Index("ix_etsy_spy_listings_tenant_keyword", "tenant_id", "keyword"),
        Index("ix_etsy_spy_listings_tenant_tm_key", "tenant_id", "agent_id", "tm_key"),
        Index("ix_etsy_spy_listings_active", "tenant_id", "agent_id", "is_current"),
        Index("ix_etsy_spy_listings_tenant_key_occasion", "tenant_id", "listing_key", "occasion_rank_v2"),
        Index("ix_etsy_spy_listings_tenant_key_occasion_v3", "tenant_id", "listing_key", "occasion_rank_v3"),
        Index("ix_etsy_spy_listings_tenant_key_occasion_v4", "tenant_id", "listing_key", "occasion_rank_v4"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_session_id: Mapped[str] = mapped_column(String(150), primary_key=True)
    keyword: Mapped[str] = mapped_column(String(220), primary_key=True)
    source_kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    has_search: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_shop: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    listing_key: Mapped[str] = mapped_column(String(150), primary_key=True)
    title: Mapped[str] = mapped_column(String(700), nullable=False)
    # PostgreSQL STORED generated column (migration 0227); never write it from
    # a Scout payload. SQLite tests use the portable classifier instead.
    occasion_rank_v2: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True,
        server_default=FetchedValue(), server_onupdate=FetchedValue())
    # Versioned generated projection (0228). V2 remains available for rollback.
    occasion_rank_v3: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True,
        server_default=FetchedValue(), server_onupdate=FetchedValue())
    # V4 adds Bootleg; prior projections are immutable.
    occasion_rank_v4: Mapped[int | None] = mapped_column(SmallInteger(), nullable=True,
        server_default=FetchedValue(), server_onupdate=FetchedValue())
    url: Mapped[str | None] = mapped_column(Text())
    badge: Mapped[str | None] = mapped_column(String(70))
    search_badge: Mapped[str | None] = mapped_column(String(70))
    source_shop_url: Mapped[str | None] = mapped_column(Text())
    shop_position: Mapped[int | None] = mapped_column(Integer())
    search_position: Mapped[int | None] = mapped_column(Integer())
    bought24h: Mapped[int | None] = mapped_column(Integer())
    views24h: Mapped[int | None] = mapped_column(Integer())
    in_carts: Mapped[int | None] = mapped_column(Integer())
    # Strict source-owned Shop fallback requires the literal 'In 20+ carts'
    # proof and listing-specific reviews, never shop-wide review totals.
    cart_lower_bound: Mapped[bool | None] = mapped_column(Boolean())
    item_reviews: Mapped[int | None] = mapped_column(Integer())
    bestseller: Mapped[bool | None] = mapped_column(Boolean())
    demand_score: Mapped[float | None] = mapped_column(Float())
    tm_key: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[object | None] = mapped_column(JSON())
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EtsySpyTrademark(Base):
    __tablename__ = "etsy_spy_trademark_checks"
    __table_args__ = (
        Index("ix_etsy_spy_tm_tenant_title", "tenant_id", "agent_id", "check_id"),
        Index("ix_etsy_spy_tm_tenant_checked", "tenant_id", "checked_at"),
    )
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    check_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    keyword: Mapped[str | None] = mapped_column(String(220))
    title: Mapped[str | None] = mapped_column(String(700))
    status: Mapped[str | None] = mapped_column(String(35))
    risk: Mapped[str | None] = mapped_column(String(55))
    live_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    dead_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    unknown_count: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    matched_json: Mapped[object] = mapped_column(JSON(), nullable=False, default=list)
    source: Mapped[str | None] = mapped_column(String(80))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EtsySpyLog(Base):
    __tablename__ = "etsy_spy_system_logs"
    __table_args__ = (Index("ix_etsy_spy_logs_tenant_at", "tenant_id", "event_at"),)
    tenant_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(180), primary_key=True)
    source_session_id: Mapped[str | None] = mapped_column(String(150))
    event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    level: Mapped[str | None] = mapped_column(String(25))
    source: Mapped[str | None] = mapped_column(String(80))
    category: Mapped[str | None] = mapped_column(String(80))
    action: Mapped[str | None] = mapped_column(String(100))
    phase: Mapped[str | None] = mapped_column(String(100))
    keyword: Mapped[str | None] = mapped_column(String(220))
    message: Mapped[str | None] = mapped_column(Text())
    stack: Mapped[str | None] = mapped_column(Text())