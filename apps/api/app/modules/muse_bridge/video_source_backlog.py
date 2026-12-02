"""Feed missing Picked video sources to the existing extraction queue.

No new renderer, no duplicate extraction, no media writes, no QA pass or lease transfer.
Prepare first extraction for never-extracted Picked listings using the existing queue. Keep
non-front and refused sources out of this front-only repair lane.
"""
from hashlib import sha256
import os

from sqlalchemy import select, text

from app.modules.etsy_spy import extraction
from app.modules.etsy_spy.model import EtsySpyPicked as Picked, EtsySpyListing as Listing
from app.modules.processing.model import ProcessingJobModel as P
from .model import CamMuseJob, CamMuseCommand
from . import latest_artwork as latest, production_recovery as continuity, skip_reconciliation as skips

POLICY = "CAM_VIDEO_SOURCE_BACKLOG_V1"
PRIORITY = 80
MAX_SCAN = 3000
MAX_NEW_EXTRACTIONS = 20


def enabled():
    return os.getenv("CAM_MUSE_VIDEO_SOURCE_BACKLOG_ENABLED", "true").strip().lower() == "true"


def _lock(db, tenant):
    if db.get_bind().dialect.name != "postgresql":
        return True
    # Same lock as ordinary Image Agent claim and operator retry; never wait
    # for a concurrently claimed extraction. This runs in its own transaction.
    digest = sha256(("cam:image-claim:v1:" + tenant).encode()).digest()
    return bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"),
                          {"k": int.from_bytes(digest[:8], "big", signed=True)}))


def _rows(db,tenant,key):
    return list(db.scalars(select(P).where(
        P.tenant_id == tenant, P.job_type == extraction.EXTRACTION_JOB_TYPE,
        P.entity_type == "etsy_listing", P.entity_id == key,
    ).order_by(P.created_at.desc(),P.id.desc()).limit(50)))


def _hard_source(job, rows, history, now):
    r=job.output_receipts or {}
    review=r.get("visual_qa") or {}
    placement=(review.get("placement_review") or {}).get("observedPlacement")
    if placement not in (None,"front_center","unknown"):
        return True
    if (skips.active(job,now) or r.get("videoCapabilityHold")
            or continuity.hard_history(history)
            or continuity.hard_failure(review.get("notes"))):
        return True
    for old in rows:
        p=old.payload_json or {}
        result=p.get("result") or {}
        if any(continuity.hard_failure(s) for s in
               (old.last_error_code,old.last_error_message,result.get("reason"))):
            return True
    return False


def _detached_placeholder(rows):
    """A queue receipt is not proof that the local renderer/outbox is idle."""
    if not rows:
        return False
    old=rows[0]
    p=old.payload_json or {}
    result=p.get("result") or {}
    return bool(old.status=="completed" and not old.cancellation_requested
        and not p.get("design_assets") and not result.get("output_sha256")
        and result.get("status")=="needs_ai"
        and result.get("reason") in ("imagegen_extension_queued",
            "imagegen_extension_completed_for_drive_review",
            "published_placements_reused"))


def refill(db,tenant,now,verified_ratios):
    stats={"videoSourcePrioritized":0,"videoSourceNeedsReconciliation":0,
           "videoSourceExtractionPending":0,"videoSourcePlacementBlocked":0,
           "videoSourceFirstExtractionQueued":0}
    if not enabled() or not extraction.extraction_enabled() or not _lock(db,tenant):
        return stats
    jobs=list(db.scalars(select(CamMuseJob).join(Picked,
        (Picked.tenant_id==CamMuseJob.tenant_id)&(Picked.listing_key==CamMuseJob.listing_key))
        .where(CamMuseJob.tenant_id==tenant,
               CamMuseJob.status.in_(("pending","qa_hold","missing_source")))
        .order_by(CamMuseJob.picked_at,CamMuseJob.listing_key).limit(MAX_SCAN)))
    selected=latest.load(db,tenant,[j.listing_key for j in jobs])
    for job in jobs:
        if verified_ratios(job)=={"9:16","16:9"}:
            continue
        current=selected.get(job.listing_key)
        if current and current.state=="saved":
            continue
        if current and current.state=="unsupported_placement_or_master":
            stats["videoSourcePlacementBlocked"]+=1
            continue
        if not current and job.status!="missing_source":
            continue
        rows=_rows(db,tenant,job.listing_key)
        history=list(db.scalars(select(CamMuseCommand).where(
            CamMuseCommand.tenant_id==tenant,CamMuseCommand.listing_key==job.listing_key,
            CamMuseCommand.status=="failed").order_by(CamMuseCommand.created_at.desc()).limit(100)))
        if _hard_source(job,rows,history,now):
            continue
        active=[r for r in rows if not r.cancellation_requested and
                r.status in ("pending","retry","processing")]
        if active:
            stats["videoSourceExtractionPending"]+=1
            for r in active:
                if r.status in ("pending","retry") and r.attempt_count<r.max_attempts and r.priority<PRIORITY:
                    locked=db.scalar(select(P).where(P.id==r.id,P.tenant_id==tenant,
                        P.status.in_(("pending","retry")),P.cancellation_requested.is_(False),
                        P.attempt_count<P.max_attempts).with_for_update(skip_locked=True))
                    if locked is not None:
                        locked.priority=PRIORITY
                        stats["videoSourcePrioritized"]+=1
            continue
        if _detached_placeholder(rows):
            stats["videoSourceNeedsReconciliation"]+=1
            continue
        # A Picked video listing can be enrolled before its first extraction.
        # Recover only a genuinely absent source job, never restart an old
        # failed, cancelled, detached or already attempted generation.
        if (rows or job.status!="missing_source" or job.source_state!="missing_source"
                or job.attempts!=0 or job.lease_hash is not None
                or job.lease_expires_at is not None or job.artwork_sha256
                or job.artwork_asset_path or job.output_receipts
                or stats["videoSourceFirstExtractionQueued"]>=MAX_NEW_EXTRACTIONS):
            continue
        pick=db.scalar(select(Picked).where(Picked.tenant_id==tenant,
                                            Picked.listing_key==job.listing_key))
        listing=db.scalar(select(Listing).where(Listing.tenant_id==tenant,
                    Listing.listing_key==job.listing_key).order_by(
                    Listing.observed_at.desc().nullslast(),Listing.updated_at.desc().nullslast(),
                    Listing.agent_id,Listing.source_session_id,Listing.keyword).limit(1))
        if pick is None or listing is None:
            continue
        # The existing helper owns URL validation, immutable idempotency
        # keys and the standard external-agent extraction contract.
        created=extraction.create_extraction_on_pick(db,tenant,listing,pick.picked_at)
        if created is not None and created.status=="pending" and not created.cancellation_requested:
            created.priority=max(created.priority,PRIORITY)
            stats["videoSourceFirstExtractionQueued"]+=1
    db.commit()
    return stats


def run(tenant,now,verified_ratios):
    from app.core.database import SessionLocal
    if not enabled() or not extraction.extraction_enabled():
        return {}
    with SessionLocal() as db:
        return refill(db,tenant,now,verified_ratios)
