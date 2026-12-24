"""Etsy Picked -> isolated extraction jobs, never claimed by Codex CLI workers.

The Windows Image Agent transport is intentionally separate from normal CAM
processing workers. No existing IMAGE_GENERATE job or provider selection changes.
"""
from __future__ import annotations

from hashlib import sha256
from datetime import datetime, timezone
from uuid import uuid4
import os

from sqlalchemy import select, func, or_, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.processing.types import JOB_TYPES
from app.modules.processing.model import ProcessingJobModel
from .model import EtsySpyListing, EtsySpyPicked
from .service import verified_image_url

EXTRACTION_JOB_TYPE = "etsy_design_extract"
EXTRACTION_ENGINE = "windows_image_agent"
EXTRACTION_VERSION = "fast-cpu-v1"
assert EXTRACTION_JOB_TYPE not in JOB_TYPES, "External-only jobs must not be claimed by CAM/Codex workers"


def extraction_enabled() -> bool:
    # Do not build a production backlog until transport, storage and the paired
    # Windows agent have passed the isolated one-slot live pilot.
    from pathlib import Path
    storage = os.getenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", "").strip()
    return (
        os.getenv("CAM_ETSY_EXTRACTION_WORKER_ENABLED", "0") == "1"
        and bool(storage) and Path(storage).is_absolute()
    )


ELIGIBLE_SOURCE = "eligible"


def eligible_extraction_enabled() -> bool:
    """Independent rollout flag; existing Picked processing remains intact."""
    return extraction_enabled() and os.getenv("CAM_ETSY_ELIGIBLE_EXTRACTION_ENABLED", "1") == "1"


def lock_extraction_queue(db: Session, tenant: str) -> None:
    """Use the SAME transaction lock as Image Agent claims and Pick creation."""
    if db.get_bind().dialect.name == "postgresql":
        digest = sha256(("cam:image-claim:v1:" + tenant).encode()).digest()
        db.scalar(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))


def eligible_listing_conditions(tenant: str):
    # Import lazily to avoid the router/extraction module cycle. Keep discovery,
    # season routing, blacklist and demand filters identical to Eligible UI.
    from .router import _listing_state_conditions
    return _listing_state_conditions(tenant, "eligible")


def extraction_access_condition(tenant: str, job=ProcessingJobModel):
    picked = select(EtsySpyPicked.listing_key).where(
        EtsySpyPicked.tenant_id == tenant, EtsySpyPicked.listing_key == job.entity_id
    ).correlate(job).exists()
    eligible = select(EtsySpyListing.listing_key).where(
        *eligible_listing_conditions(tenant), EtsySpyListing.listing_key == job.entity_id
    ).correlate(job).exists()
    return or_(picked, and_(
        or_(eligible_extraction_enabled(), job.payload_json["source_scope"].as_string() == ELIGIBLE_SOURCE),
        eligible,
    ))


def extraction_job_allowed(db: Session, tenant: str, job: ProcessingJobModel) -> bool:
    if job.tenant_id != tenant or job.job_type != EXTRACTION_JOB_TYPE:
        return False
    return db.scalar(select(ProcessingJobModel.id).where(
        ProcessingJobModel.id == job.id,
        ProcessingJobModel.tenant_id == tenant,
        extraction_access_condition(tenant),
    )) is not None


def missing_eligible_query(tenant: str):
    existing = select(ProcessingJobModel.id).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == EtsySpyListing.listing_key,
        ProcessingJobModel.cancellation_requested.is_(False),
    ).correlate(EtsySpyListing).exists()
    from .sms_listing_idea_lifecycle import render_allowed
    return select(EtsySpyListing).where(*eligible_listing_conditions(tenant), ~existing,
        render_allowed(tenant, EtsySpyListing.listing_key))


def eligible_available_count(db: Session, tenant: str) -> int:
    if not eligible_extraction_enabled():
        return 0
    # Count a key once, even when multiple observations refer to it. Don't
    # advertise rows the worker cannot fetch, or cap discovery at 500 rows.
    return len({x.listing_key for x in verified_candidates(db, missing_eligible_query(tenant))})


def verified_candidates(db, query):
    from sqlalchemy.orm import load_only
    listing = EtsySpyListing
    rows = db.scalars(query.options(load_only(
        listing.listing_key, listing.metadata_json, listing.title
    )).execution_options(yield_per=128))
    try:
        for row in rows:
            meta = row.metadata_json if isinstance(row.metadata_json, dict) else {}
            if verified_image_url(meta.get("fullImageUrl")) or verified_image_url(meta.get("thumbnailUrl")):
                yield row
    finally:
        rows.close()


def eligible_order():
    # Same clock as the UI. Re-observed listings retain their immutable source.
    return (EtsySpyListing.observed_at.desc().nulls_last(),
            EtsySpyListing.demand_score.desc().nulls_last(),
            EtsySpyListing.listing_key, EtsySpyListing.agent_id,
            EtsySpyListing.source_session_id, EtsySpyListing.keyword, EtsySpyListing.source_kind)


def newest_eligible_job(db: Session, tenant: str, candidates):
    """Choose one job under the existing claim lock, including new discoveries.

    Keep all the caller's lease, executor, attempt, retry and access filters.
    Recovery of an existing lease and explicit high-priority work stay first.
    """
    job, listing = ProcessingJobModel, EtsySpyListing
    query = (candidates.order_by(None).add_columns(listing.observed_at)
             .join(listing, and_(listing.tenant_id == job.tenant_id,
                                 listing.listing_key == job.entity_id))
             .where(job.tenant_id == tenant, *eligible_listing_conditions(tenant))
             .order_by((job.status == "processing").desc(), (job.priority > 10).desc(),
                       *eligible_order(), job.priority.desc(), job.created_at, job.id)
             .with_for_update(of=job, skip_locked=True))
    row = db.execute(query).first()
    if not row:
        return enqueue_next_eligible(db, tenant)
    queued, observed = row
    if queued.status == "processing" or queued.priority > 10:
        return queued
    # An equally recent queued job wins. Never enqueue the rest of the pool.
    return enqueue_next_eligible(db, tenant, newer_than=observed) or queued


def enqueue_next_eligible(db: Session, tenant: str, *, newer_than: datetime | None = None) -> ProcessingJobModel | None:
    """Refill one Eligible slot on demand without changing Picked membership."""
    if not eligible_extraction_enabled():
        return None
    lock_extraction_queue(db, tenant)
    query = missing_eligible_query(tenant)
    if newer_than is not None:
        query = query.where(EtsySpyListing.observed_at > newer_than)
    from contextlib import closing
    with closing(verified_candidates(db, query.order_by(*eligible_order()))) as candidates:
        listing = next(candidates, None)
    if listing is None:
        return None
    return create_extraction_on_pick(db, tenant, listing, datetime.now(timezone.utc), source_scope=ELIGIBLE_SOURCE)


def thumbnail_override_url(job: ProcessingJobModel) -> str | None:
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    return verified_image_url(payload.get("thumbnail_override_url"))


def latest_thumbnail_override(db: Session, tenant: str, listing_key: str) -> str | None:
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.payload_json["thumbnail_override_url"].as_string().is_not(None),
    ).order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc()).limit(1))
    return thumbnail_override_url(job) if job else None


def create_thumbnail_reextraction(
    db: Session, tenant: str, listing: EtsySpyListing, source_url: str,
    source_scope: str,
) -> ProcessingJobModel:
    """Caller owns the tenant extraction lock; no Skill/SMS side effects."""
    source_hash = sha256(source_url.encode("utf-8")).hexdigest()
    generation = uuid4().hex
    job = ProcessingJobModel(
        tenant_id=tenant, job_type=EXTRACTION_JOB_TYPE, entity_type="etsy_listing",
        entity_id=listing.listing_key,
        idempotency_key=f"etsy-extract:{EXTRACTION_VERSION}:thumbnail:{listing.listing_key}:{generation}",
        payload_json={
            "schema": "cam-etsy-extraction-v1", "listing_key": listing.listing_key,
            "listing_title": listing.title[:500],
            "source": {"type": "etsy_cdn", "url": source_url},
            "source_url_sha256": source_hash, "thumbnail_override_url": source_url,
            "pick_generation": generation[:24], "source_scope": source_scope,
            "engine": "auto", "fallback": "ai_review", "rights_status": "unverified",
            "print_ready": False, "manual_qa_required": True,
            "retry": {"kind": "thumbnail_override"},
        },
        provider_key=EXTRACTION_ENGINE, provider_scope="external",
        priority=30, max_attempts=3, status="pending",
    )
    db.add(job)
    db.flush()
    return job


def create_extraction_on_pick(
    db: Session, tenant_id: str, listing: EtsySpyListing, picked_at: datetime,
    *, source_scope: str = "picked",
) -> ProcessingJobModel | None:
    """Create one immutable source-version task in the caller's Pick transaction.

    Source URLs are metadata only; this code does not fetch Etsy or render assets.
    Every result needs manual QA and rights review before any commercial use.
    """
    if not extraction_enabled():
        return None
    lock_extraction_queue(db, tenant_id)
    metadata = listing.metadata_json if isinstance(listing.metadata_json, dict) else {}
    override = latest_thumbnail_override(db, tenant_id, listing.listing_key)
    source_url = override or verified_image_url(metadata.get("fullImageUrl")) or verified_image_url(
        metadata.get("thumbnailUrl"))
    if not source_url:
        return None
    source_revision = sha256(source_url.encode("utf-8")).hexdigest()
    # A design already queued/saved from Eligible survives Pick. An in-flight
    # job cannot be duplicated even if a newer Scout observation arrives.
    existing = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_id == listing.listing_key,
        ProcessingJobModel.cancellation_requested.is_(False),
        or_(ProcessingJobModel.payload_json["source_scope"].as_string() == ELIGIBLE_SOURCE,
            ProcessingJobModel.payload_json["thumbnail_override_url"].as_string().is_not(None)),
        or_(ProcessingJobModel.status.in_(("pending", "retry", "processing")),
            ProcessingJobModel.payload_json["source_url_sha256"].as_string() == source_revision),
    ).order_by(ProcessingJobModel.created_at.desc()).limit(1))
    if existing is not None:
        if source_scope == "picked" and existing.status in ("pending", "retry"):
            existing.priority = max(existing.priority, 20)
        return existing
    # Pick after Unpick starts a *new* generation. Reusing a cancelled
    # processing row would otherwise make the old worker's lease valid again.
    # Canonicalize SQLite-naive picked_at and PostgreSQL-aware picked_at to UTC.
    pick_utc = (picked_at.replace(tzinfo=timezone.utc) if picked_at.tzinfo is None
                else picked_at.astimezone(timezone.utc))
    generation = sha256(pick_utc.isoformat(timespec="microseconds").encode()).hexdigest()[:24]
    key = f"etsy-extract:{EXTRACTION_VERSION}:{listing.listing_key}:{source_revision}:{generation}"
    previous = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.idempotency_key == key,
    ))
    if previous is not None:
        # Never revive a cancelled generation: its lease might still exist
        # on an offline worker, and revival would accept a stale PNG.
        return previous
    payload = {
        "schema": "cam-etsy-extraction-v1",
        "listing_key": listing.listing_key,
        "listing_title": listing.title[:500],
        "source": {"type": "etsy_cdn", "url": source_url},
        "source_url_sha256": source_revision,
        "pick_generation": generation,
        "source_scope": source_scope,
        "engine": "auto",
        "fallback": "ai_review",
        "rights_status": "unverified",
        "print_ready": False,
        "manual_qa_required": True,
    }
    job = ProcessingJobModel(
        tenant_id=tenant_id,
        job_type=EXTRACTION_JOB_TYPE,
        entity_type="etsy_listing",
        entity_id=listing.listing_key,
        idempotency_key=key,
        payload_json=payload,
        provider_key=EXTRACTION_ENGINE,
        provider_scope="external",
        priority=10 if source_scope == ELIGIBLE_SOURCE else 20,
        max_attempts=3,
        status="pending",
    )
    # Savepoint preserves the outer Pick transaction even during a duplicate
    # request raced by another web process.
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError:
        prior = db.scalar(select(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant_id,
            ProcessingJobModel.idempotency_key == key,
        ))
        if prior is None:
            raise
        return prior
    return job


def create_extraction_retry(
    db: Session, tenant_id: str, listing_key: str,
    source_job: ProcessingJobModel, selected_asset: dict,
    source_url: str,
) -> ProcessingJobModel:
    """Queue a new immutable generation for a different paired Image Agent profile.

    No old output, worker lease, or commercial QA status is overwritten.
    The selected asset is provenance for this listing-level re-extraction;
    the active Orchestrator decides how many positions the source contains.
    The caller locks the Picked row and checks active jobs before calling.
    """
    source_hash = sha256(source_url.encode("utf-8")).hexdigest()
    key = (f"etsy-extract:{EXTRACTION_VERSION}:manual-retry:"
           f"{listing_key}:{uuid4().hex}")
    payload = {
        "schema": "cam-etsy-extraction-v1",
        "listing_key": listing_key,
        "listing_title": str(source_job.payload_json.get("listing_title") or "")[:500],
        "source": {"type": "etsy_cdn", "url": source_url},
        "source_url_sha256": source_hash,
        "pick_generation": uuid4().hex[:24],
        "source_scope": source_job.payload_json.get("source_scope", "picked"),
        "engine": "auto",
        "fallback": "ai_review",
        "rights_status": "unverified",
        "print_ready": False,
        "manual_qa_required": True,
        "retry": {
            "source_job_id": source_job.id,
            "asset_id": selected_asset["id"],
            "output_sha256": selected_asset["output_sha256"],
            "position": selected_asset["position"],
            "variant": selected_asset["variant"],
        },
    }
    job = ProcessingJobModel(
        tenant_id=tenant_id, job_type=EXTRACTION_JOB_TYPE,
        entity_type="etsy_listing", entity_id=listing_key,
        idempotency_key=key, payload_json=payload,
        provider_key=EXTRACTION_ENGINE, provider_scope="external",
        priority=30, max_attempts=3, status="pending",
    )
    db.add(job)
    db.flush()
    return job


def latest_extraction_job(db: Session, tenant_id: str, listing_key: str) -> ProcessingJobModel | None:
    return db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
    ).order_by(ProcessingJobModel.created_at.desc(), ProcessingJobModel.id.desc()).limit(1))


def cancel_pending_extractions(db: Session, tenant_id: str, listing_key: str) -> None:
    for job in db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_id == listing_key,
        ProcessingJobModel.status.in_(("pending", "retry", "processing")),
    )):
        # Eligible-origin jobs remain useful if the user simply unpicks them.
        if (eligible_extraction_enabled() and
            (job.payload_json or {}).get("source_scope") == ELIGIBLE_SOURCE and
            extraction_job_allowed(db, tenant_id, job)):
            continue
        job.cancellation_requested = True
