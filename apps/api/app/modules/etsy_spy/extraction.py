"""Etsy Picked -> isolated extraction jobs, never claimed by Codex CLI workers.

The Windows Image Agent transport is intentionally separate from normal CAM
processing workers. No existing IMAGE_GENERATE job or provider selection changes.
"""
from __future__ import annotations

from hashlib import sha256
from datetime import datetime, timezone
from uuid import uuid4
import os

from sqlalchemy import select, func, or_, and_, literal, not_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.processing.types import JOB_TYPES
from app.modules.processing.model import ProcessingJobModel
from .model import EtsySpyBlacklist, EtsySpyListing, EtsySpyPicked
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


def _amazon_tables_present(db: Session) -> bool:
    from sqlalchemy import inspect as sa_inspect
    try:
        return bool(sa_inspect(db.connection()).has_table("amazon_spy_listings"))
    except Exception:
        return False


def _amazon_sql_blacklist_exclusion(tenant: str):
    from app.modules.amazon_spy.model import AmazonSpyBlacklist, AmazonSpyListing

    haystack = func.lower(
        func.coalesce(AmazonSpyListing.title, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.design_phrase, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.brand_name, "")
        + literal("\n")
        + func.coalesce(AmazonSpyListing.keyword, "")
    )

    def _matches_table(bl_model):
        pat = literal("%") + func.lower(func.trim(bl_model.phrase)) + literal("%")
        return (
            select(literal(1))
            .select_from(bl_model)
            .where(
                bl_model.tenant_id == tenant,
                func.length(func.trim(func.coalesce(bl_model.phrase, ""))) > 0,
                haystack.like(pat),
            )
            .correlate(AmazonSpyListing)
            .exists()
        )

    return and_(not_(_matches_table(AmazonSpyBlacklist)), not_(_matches_table(EtsySpyBlacklist)))


def amazon_eligible_listing_conditions(tenant: str):
    from app.modules.amazon_spy.eligibility import amazon_eligible_sql_conditions
    from app.modules.amazon_spy.model import AmazonSpyLater, AmazonSpyListing, AmazonSpyPicked

    picked_exists = (
        select(AmazonSpyPicked.listing_key)
        .where(
            AmazonSpyPicked.tenant_id == tenant,
            AmazonSpyPicked.listing_key == AmazonSpyListing.listing_key,
        )
        .correlate(AmazonSpyListing)
        .exists()
    )
    later_exists = (
        select(AmazonSpyLater.listing_key)
        .where(
            AmazonSpyLater.tenant_id == tenant,
            AmazonSpyLater.listing_key == AmazonSpyListing.listing_key,
        )
        .correlate(AmazonSpyListing)
        .exists()
    )
    return (
        AmazonSpyListing.tenant_id == tenant,
        AmazonSpyListing.is_current.is_(True),
        ~AmazonSpyListing.title.ilike("%custom%"),
        not_(picked_exists),
        not_(later_exists),
        _amazon_sql_blacklist_exclusion(tenant),
        *amazon_eligible_sql_conditions(),
    )


def _amazon_payload_fields(listing_key: str, metadata: dict | None = None) -> dict[str, str]:
    meta = metadata if isinstance(metadata, dict) else {}
    if meta.get("marketplace") == "amazon":
        asin_val = meta.get("amazonAsin") or meta.get("amazon_asin")
        if isinstance(asin_val, str) and asin_val:
            return {"marketplace": "amazon", "amazon_asin": asin_val}
    from app.modules.amazon_spy.redesign_bridge import redesign_key_to_asin
    asin = redesign_key_to_asin(listing_key)
    if asin:
        return {"marketplace": "amazon", "amazon_asin": asin}
    return {}


_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _utc_sort_key(dt: datetime | None) -> datetime:
    if dt is None:
        return _MIN_UTC
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def eligible_listing_conditions(
    tenant: str,
    *,
    pg_array: bool = False,
    listing_keys: list[str] | set[str] | None = None,
):
    # Import lazily to avoid the router/extraction module cycle. Keep discovery,
    # season routing, blacklist and demand filters identical to Eligible UI.
    from .router import _listing_state_conditions
    return _listing_state_conditions(
        tenant, "eligible", pg_array=pg_array, listing_keys=listing_keys
    )


def extraction_access_condition(
    tenant: str,
    job=ProcessingJobModel,
    *,
    db: Session | None = None,
    listing_keys: list[str] | set[str] | None = None,
):
    is_pg = db is not None and db.get_bind().dialect.name == "postgresql"
    picked = job.entity_id.in_(
        select(EtsySpyPicked.listing_key).where(EtsySpyPicked.tenant_id == tenant)
    )
    etsy_eligible = job.entity_id.in_(
        select(EtsySpyListing.listing_key).where(
            *eligible_listing_conditions(
                tenant, pg_array=is_pg, listing_keys=listing_keys
            )
        )
    )
    include_amazon = db is None or _amazon_tables_present(db)
    if include_amazon:
        from app.modules.amazon_spy.model import AmazonSpyListing
        amazon_eligible = func.coalesce(
            job.payload_json["amazon_asin"].as_string(), ""
        ).in_(
            select(AmazonSpyListing.listing_key).where(
                *amazon_eligible_listing_conditions(tenant)
            )
        )
        eligible = or_(etsy_eligible, amazon_eligible)
    else:
        eligible = etsy_eligible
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
        extraction_access_condition(tenant, db=db, listing_keys=[job.entity_id]),
    )) is not None


def _v3_visual_block_exists(tenant: str, listing_key_expr):
    from .model import EtsySpyTrademark

    return (
        select(literal(1))
        .where(
            EtsySpyTrademark.tenant_id == tenant,
            EtsySpyTrademark.agent_id == "cam-design-tm-v2",
            EtsySpyTrademark.check_id.in_(
                (literal("lst:") + listing_key_expr, literal("mck:") + listing_key_expr)
            ),
            EtsySpyTrademark.live_count > 0,
        )
        .exists()
    )


def _v3_visual_clean_override_exists(tenant: str, listing_key_expr):
    from .model import EtsySpyTrademark

    return (
        select(literal(1))
        .where(
            EtsySpyTrademark.tenant_id == tenant,
            EtsySpyTrademark.agent_id == "cam-design-tm-v2",
            EtsySpyTrademark.check_id.in_(
                (literal("lst:") + listing_key_expr, literal("mck:") + listing_key_expr)
            ),
            EtsySpyTrademark.status == "complete",
            EtsySpyTrademark.live_count == 0,
            EtsySpyTrademark.risk == "no_match",
        )
        .exists()
    )


def missing_eligible_query(tenant: str, *, pg_array: bool = False):
    from .model import EtsySpyTrademark

    existing_ids = select(ProcessingJobModel.entity_id).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.cancellation_requested.is_(False),
        ProcessingJobModel.entity_id.is_not(None),
    )
    v3_title_block = (
        select(literal(1))
        .where(
            EtsySpyTrademark.tenant_id == EtsySpyListing.tenant_id,
            EtsySpyTrademark.agent_id == EtsySpyListing.agent_id,
            EtsySpyTrademark.check_id == EtsySpyListing.tm_key,
            EtsySpyTrademark.kind == "product",
            EtsySpyTrademark.source.in_(
                ("USPTO · Class 025 Phrase V2", "USPTO · Multi-Class IP V3")
            ),
            EtsySpyTrademark.live_count > 0,
        )
        .correlate(EtsySpyListing)
        .exists()
    )
    visual_block = _v3_visual_block_exists(tenant, EtsySpyListing.listing_key).correlate(EtsySpyListing)
    visual_clean = _v3_visual_clean_override_exists(tenant, EtsySpyListing.listing_key).correlate(EtsySpyListing)
    from .sms_listing_idea_lifecycle import render_allowed
    return select(EtsySpyListing).where(
        *eligible_listing_conditions(tenant, pg_array=pg_array),
        EtsySpyListing.listing_key.not_in(existing_ids),
        ~visual_block,
        or_(~v3_title_block, visual_clean),
        render_allowed(tenant, EtsySpyListing.listing_key),
    )


def missing_amazon_eligible_query(tenant: str):
    from app.modules.amazon_spy.model import AmazonSpyListing
    return select(AmazonSpyListing).where(*amazon_eligible_listing_conditions(tenant))


def amazon_eligible_order():
    from sqlalchemy import case
    from app.modules.amazon_spy.model import AmazonSpyListing
    # Clean / pending Title TM listings extract Design PNGs ahead of confirmed Title TM conflicts.
    tm_penalty = case((AmazonSpyListing.tm_risk == "potential_conflict", 1), else_=0)
    return (
        tm_penalty.asc(),
        AmazonSpyListing.observed_at.desc().nulls_last(),
        AmazonSpyListing.demand_score.desc().nulls_last(),
        AmazonSpyListing.listing_key.asc(),
    )


def verified_amazon_candidates(db: Session, tenant: str, query):
    if not _amazon_tables_present(db):
        return
    from app.modules.amazon_spy.eligibility import is_amazon_row_eligible
    from app.modules.amazon_spy.redesign_bridge import asin_to_redesign_key, virtual_listing_for_amazon
    from .model import EtsySpyListingIdeaLifecycle, EtsySpyTrademark
    from .sms_listing_idea_lifecycle import EVIDENCE

    existing_rkeys = set(
        db.scalars(
            select(ProcessingJobModel.entity_id).where(
                ProcessingJobModel.tenant_id == tenant,
                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                ProcessingJobModel.entity_type == "etsy_listing",
                ProcessingJobModel.entity_id.like("98%"),
                ProcessingJobModel.cancellation_requested.is_(False),
            )
        ).all()
    )
    blocked_visual_rkeys = set()
    clean_visual_rkeys = set()
    for cid, lcnt, rsk in db.execute(
        select(EtsySpyTrademark.check_id, EtsySpyTrademark.live_count, EtsySpyTrademark.risk).where(
            EtsySpyTrademark.tenant_id == tenant,
            EtsySpyTrademark.agent_id == "cam-design-tm-v2",
            or_(EtsySpyTrademark.check_id.like("lst:98%"), EtsySpyTrademark.check_id.like("mck:98%")),
            EtsySpyTrademark.status == "complete",
        )
    ).all():
        rk = str(cid).split(":", 1)[1]
        if int(lcnt or 0) > 0:
            blocked_visual_rkeys.add(rk)
        elif rsk == "no_match":
            clean_visual_rkeys.add(rk)
    discarded_rkeys = set(
        db.scalars(
            select(EtsySpyListingIdeaLifecycle.listing_key).where(
                EtsySpyListingIdeaLifecycle.tenant_id == tenant,
                EtsySpyListingIdeaLifecycle.listing_key.like("98%"),
                EtsySpyListingIdeaLifecycle.status == "discarded",
                EtsySpyListingIdeaLifecycle.evidence == EVIDENCE["discarded"],
            )
        ).all()
    )
    rows = db.scalars(query.execution_options(yield_per=128))
    try:
        for row in rows:
            try:
                rkey = asin_to_redesign_key(row.listing_key)
            except ValueError:
                continue
            if rkey in existing_rkeys or rkey in discarded_rkeys or rkey in blocked_visual_rkeys:
                continue
            if row.tm_risk == "potential_conflict" and (row.tm_key or "").startswith("amz-title-v2:") and rkey not in clean_visual_rkeys:
                continue
            if not is_amazon_row_eligible(row):
                continue
            v_listing = virtual_listing_for_amazon(row, rkey)
            meta = v_listing.metadata_json
            if verified_image_url(meta.get("fullImageUrl")) or verified_image_url(meta.get("thumbnailUrl")):
                yield v_listing, row.observed_at, float(row.demand_score or 0)
    finally:
        rows.close()


def eligible_available_count(db: Session, tenant: str) -> int:
    if not eligible_extraction_enabled():
        return 0
    is_pg = db.get_bind().dialect.name == "postgresql"
    # Count a key once, even when multiple observations refer to it. Don't
    # advertise rows the worker cannot fetch, or cap discovery at 500 rows.
    etsy_keys = {
        x.listing_key
        for x in verified_candidates(db, missing_eligible_query(tenant, pg_array=is_pg))
    }
    amz_keys = (
        {
            v_item.listing_key
            for v_item, _obs, _score in verified_amazon_candidates(
                db, tenant, missing_amazon_eligible_query(tenant)
            )
        }
        if _amazon_tables_present(db)
        else set()
    )
    return len(etsy_keys | amz_keys)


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
    from sqlalchemy import case
    from .model import EtsySpyTrademark
    # Deprioritize listings already confirmed LIVE conflict on Title so clean Eligible rows extract first.
    title_tm_conflict = select(literal(1)).where(
        EtsySpyTrademark.tenant_id == EtsySpyListing.tenant_id,
        EtsySpyTrademark.agent_id == EtsySpyListing.agent_id,
        EtsySpyTrademark.check_id == EtsySpyListing.tm_key,
        EtsySpyTrademark.kind == "product",
        EtsySpyTrademark.live_count > 0,
    ).correlate(EtsySpyListing).exists()
    # Same clock as the UI. Re-observed listings retain their immutable source.
    return (case((title_tm_conflict, 1), else_=0).asc(),
            EtsySpyListing.observed_at.desc().nulls_last(),
            EtsySpyListing.demand_score.desc().nulls_last(),
            EtsySpyListing.listing_key, EtsySpyListing.agent_id,
            EtsySpyListing.source_session_id, EtsySpyListing.keyword, EtsySpyListing.source_kind)


def newest_eligible_job(
    db: Session,
    tenant: str,
    candidates,
    *,
    listing_keys: list[str] | set[str] | None = None,
):
    """Choose one job under the existing claim lock, including new discoveries.

    Keep all the caller's lease, executor, attempt, retry and access filters.
    Recovery of an existing lease and explicit high-priority work stay first.
    """
    is_pg = db.get_bind().dialect.name == "postgresql"
    job, listing = ProcessingJobModel, EtsySpyListing
    etsy_query = (candidates.order_by(None).add_columns(listing.observed_at)
             .join(listing, and_(listing.tenant_id == job.tenant_id,
                                 listing.listing_key == job.entity_id))
             .where(
                 job.tenant_id == tenant,
                 *eligible_listing_conditions(
                     tenant, pg_array=is_pg, listing_keys=listing_keys
                 ),
             )
             .order_by((job.status == "processing").desc(), (job.priority > 10).desc(),
                       *eligible_order(), job.priority.desc(), job.created_at, job.id)
             .with_for_update(of=job, skip_locked=True))
    etsy_row = db.execute(etsy_query).first()

    amz_row = None
    if _amazon_tables_present(db):
        from app.modules.amazon_spy.model import AmazonSpyListing
        amz_query = (
            candidates.order_by(None)
            .add_columns(AmazonSpyListing.observed_at)
            .join(
                AmazonSpyListing,
                and_(
                    AmazonSpyListing.tenant_id == job.tenant_id,
                    AmazonSpyListing.listing_key == job.payload_json["amazon_asin"].as_string(),
                ),
            )
            .where(job.tenant_id == tenant, *amazon_eligible_listing_conditions(tenant))
            .order_by(
                (job.status == "processing").desc(),
                (job.priority > 10).desc(),
                *amazon_eligible_order(),
                job.priority.desc(),
                job.created_at,
                job.id,
            )
            .with_for_update(of=job, skip_locked=True)
        )
        amz_row = db.execute(amz_query).first()

    if not etsy_row and not amz_row:
        return enqueue_next_eligible(db, tenant)

    if etsy_row and amz_row:
        eq, e_obs = etsy_row
        aq, a_obs = amz_row
        e_key = (eq.status == "processing", eq.priority > 10, _utc_sort_key(e_obs), eq.priority, -_utc_sort_key(eq.created_at).timestamp())
        a_key = (aq.status == "processing", aq.priority > 10, _utc_sort_key(a_obs), aq.priority, -_utc_sort_key(aq.created_at).timestamp())
        queued, observed = (aq, a_obs) if a_key > e_key else (eq, e_obs)
    elif amz_row:
        queued, observed = amz_row
    else:
        queued, observed = etsy_row

    if queued.status == "processing" or queued.priority > 10:
        return queued
    # An equally recent queued job wins. Never enqueue the rest of the pool.
    return enqueue_next_eligible(db, tenant, newer_than=observed) or queued


_EMPTY_ELIGIBLE_WATERMARK: dict[str, tuple[tuple, float]] = {}


def _eligible_discovery_watermark(
    db: Session, tenant: str, *, include_amazon: bool
) -> tuple:
    from .model import (
        EtsySpyKeyword,
        EtsySpyLaterMatch,
        EtsySpyListingIdeaLifecycle,
        EtsySpyTrademark,
    )

    cols = [
        select(func.count()).select_from(EtsySpyListing).where(
            EtsySpyListing.tenant_id == tenant, EtsySpyListing.is_current.is_(True)
        ).scalar_subquery(),
        select(func.max(EtsySpyListing.updated_at)).where(
            EtsySpyListing.tenant_id == tenant, EtsySpyListing.is_current.is_(True)
        ).scalar_subquery(),
        select(func.max(EtsySpyListing.observed_at)).where(
            EtsySpyListing.tenant_id == tenant, EtsySpyListing.is_current.is_(True)
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyKeyword).where(
            EtsySpyKeyword.tenant_id == tenant
        ).scalar_subquery(),
        select(func.max(EtsySpyKeyword.updated_at)).where(
            EtsySpyKeyword.tenant_id == tenant
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyPicked).where(
            EtsySpyPicked.tenant_id == tenant
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyLaterMatch).where(
            EtsySpyLaterMatch.tenant_id == tenant,
            EtsySpyLaterMatch.state == "matched",
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyBlacklist).where(
            EtsySpyBlacklist.tenant_id == tenant
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyTrademark).where(
            EtsySpyTrademark.tenant_id == tenant
        ).scalar_subquery(),
        select(func.max(EtsySpyTrademark.checked_at)).where(
            EtsySpyTrademark.tenant_id == tenant
        ).scalar_subquery(),
        select(func.count()).select_from(EtsySpyListingIdeaLifecycle).where(
            EtsySpyListingIdeaLifecycle.tenant_id == tenant,
            EtsySpyListingIdeaLifecycle.status == "discarded",
        ).scalar_subquery(),
        select(func.count()).select_from(ProcessingJobModel).where(
            ProcessingJobModel.tenant_id == tenant,
            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
            ProcessingJobModel.entity_type == "etsy_listing",
            ProcessingJobModel.cancellation_requested.is_(False),
        ).scalar_subquery(),
    ]
    if include_amazon:
        from app.modules.amazon_spy.model import (
            AmazonSpyBlacklist,
            AmazonSpyLater,
            AmazonSpyListing,
            AmazonSpyPicked,
        )

        cols.extend((
            select(func.count()).select_from(AmazonSpyListing).where(
                AmazonSpyListing.tenant_id == tenant,
                AmazonSpyListing.is_current.is_(True),
            ).scalar_subquery(),
            select(func.max(AmazonSpyListing.updated_at)).where(
                AmazonSpyListing.tenant_id == tenant,
                AmazonSpyListing.is_current.is_(True),
            ).scalar_subquery(),
            select(func.count()).select_from(AmazonSpyPicked).where(
                AmazonSpyPicked.tenant_id == tenant
            ).scalar_subquery(),
            select(func.count()).select_from(AmazonSpyLater).where(
                AmazonSpyLater.tenant_id == tenant
            ).scalar_subquery(),
            select(func.count()).select_from(AmazonSpyBlacklist).where(
                AmazonSpyBlacklist.tenant_id == tenant
            ).scalar_subquery(),
        ))
    return tuple(db.execute(select(*cols)).one())


def enqueue_next_eligible(db: Session, tenant: str, *, newer_than: datetime | None = None) -> ProcessingJobModel | None:
    """Refill one Eligible slot on demand without changing Picked membership."""
    if not eligible_extraction_enabled():
        return None
    import time
    lock_extraction_queue(db, tenant)
    from contextlib import closing

    is_pg = db.get_bind().dialect.name == "postgresql"
    has_amazon = _amazon_tables_present(db)
    watermark = None
    if is_pg and newer_than is None:
        watermark = _eligible_discovery_watermark(db, tenant, include_amazon=has_amazon)
        cached = _EMPTY_ELIGIBLE_WATERMARK.get(tenant)
        if cached is not None and time.monotonic() < cached[1] and cached[0] == watermark:
            return None

    etsy_query = missing_eligible_query(tenant, pg_array=is_pg)
    if newer_than is not None:
        etsy_query = etsy_query.where(EtsySpyListing.observed_at > newer_than)
    with closing(verified_candidates(db, etsy_query.order_by(*eligible_order()))) as candidates:
        etsy_listing = next(candidates, None)

    amz_pair = None
    if has_amazon:
        from app.modules.amazon_spy.model import AmazonSpyListing
        amz_query = missing_amazon_eligible_query(tenant)
        if newer_than is not None:
            amz_query = amz_query.where(AmazonSpyListing.observed_at > newer_than)
        with closing(
            verified_amazon_candidates(db, tenant, amz_query.order_by(*amazon_eligible_order()))
        ) as amz_candidates:
            amz_pair = next(amz_candidates, None)

    chosen = None
    if etsy_listing is not None and amz_pair is not None:
        amz_virtual, amz_obs, amz_score = amz_pair
        e_rank = (_utc_sort_key(getattr(etsy_listing, "observed_at", None)), float(getattr(etsy_listing, "demand_score", 0) or 0))
        a_rank = (_utc_sort_key(amz_obs), amz_score)
        chosen = amz_virtual if a_rank > e_rank else etsy_listing
    elif amz_pair is not None:
        chosen = amz_pair[0]
    else:
        chosen = etsy_listing

    if chosen is None:
        if is_pg and newer_than is None and watermark is not None:
            _EMPTY_ELIGIBLE_WATERMARK[tenant] = (watermark, time.monotonic() + 5.0)
        return None
    _EMPTY_ELIGIBLE_WATERMARK.pop(tenant, None)
    return create_extraction_on_pick(db, tenant, chosen, datetime.now(timezone.utc), source_scope=ELIGIBLE_SOURCE)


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
            **_amazon_payload_fields(
                listing.listing_key,
                listing.metadata_json if isinstance(getattr(listing, "metadata_json", None), dict) else None,
            ),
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
        **_amazon_payload_fields(listing.listing_key, metadata),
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
    """Queue a new immutable generation through the SAME current Image Agent.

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
        **_amazon_payload_fields(
            listing_key,
            source_job.payload_json if isinstance(source_job.payload_json, dict) else None,
        ),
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
