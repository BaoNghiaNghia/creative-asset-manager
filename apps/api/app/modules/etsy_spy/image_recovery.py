"""Read-only reconciliation for the original device. No lease, send or quota changes."""
import re

from fastapi import HTTPException
from sqlalchemy import and_, case, or_, select

from app.modules.processing.model import ProcessingJobModel as Job
from .extraction import EXTRACTION_JOB_TYPE, EXTRACTION_ENGINE, extraction_access_condition
from .extension_observations import FIELD
from .design_artifacts import project_design_assets
from .model import EtsySpyPicked as Picked
from .sms_listing_idea_lifecycle import render_allowed

UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
PAGE = 150


def recovery_page(db, device, after, gemini):
    tenant = device.tenant_id
    picked = select(Picked.listing_key).where(
        Picked.tenant_id == tenant, Picked.listing_key == Job.entity_id,
    ).correlate(Job).exists()
    lane = case((picked, 0), else_=1)
    result = Job.payload_json["result"]
    provider = Job.payload_json["execution_provider"].as_string()
    q = select(Job, lane).where(
        Job.tenant_id == tenant, Job.job_type == EXTRACTION_JOB_TYPE,
        Job.provider_key == EXTRACTION_ENGINE, Job.entity_type == "etsy_listing",
        Job.status == "completed", Job.cancellation_requested.is_(False),
        Job.claimed_by == "etsy-image:" + device.id,
        provider == "gemini_web" if gemini else provider.is_distinct_from("gemini_web"),
        result["status"].as_string() == "needs_ai",
        result["engine"].as_string() == "ai_review",
        result["reason"].as_string().in_((
            "gemini_target_result_timeout", "gemini_inventory_result_timeout",
            "gemini_send_receipt_unverified", "gemini_web_review",
            "gemini_provider_refusal", "gemini_inventory_requires_review",
            "gemini_target_requires_review", "gemini_pre_send_recovery_exhausted",
            "gemini_provider_overload_exhausted",
        ) if gemini else ("imagegen_extension_queued",)),
        extraction_access_condition(tenant, db=db), render_allowed(tenant, Job.entity_id),
    )
    if after:
        cursor = re.fullmatch(r"([pe])/(" + UUID + ")", after)
        if not cursor:
            raise HTTPException(422, "Invalid recovery cursor")
        group = int(cursor[1] == "e")
        q = q.where(or_(lane > group, and_(lane == group, Job.id > cursor[2])))
    # Scan past already-reconciled jobs without letting a sparse queue
    # force an unbounded transaction. Advance only over inspected rows.
    scan_limit = max(400, PAGE)
    page = db.execute(q.order_by(lane, Job.id).limit(scan_limit + 1)).all()
    # Picked includes historical extractions and skipped reuses. The UI
    # keeps previous accepted designs visible while a retry is unresolved.
    # Rank only the current attempt with no listing design, plus proven
    # missing siblings of an existing multi-position result.
    keys = {job.entity_id for job, rank in page if rank == 0}
    latest, covered = {}, set()
    if keys:
        history = select(Job).where(
            Job.tenant_id == tenant, Job.job_type == EXTRACTION_JOB_TYPE,
            Job.entity_type == "etsy_listing", Job.entity_id.in_(keys),
            Job.cancellation_requested.is_(False),
        ).order_by(Job.created_at.desc(), Job.id.desc())
        for attempt in db.scalars(history):
            latest.setdefault(attempt.entity_id, attempt.id)
            if project_design_assets(attempt):
                covered.add(attempt.entity_id)
    entries = []
    next_key = None
    for index, (job, rank) in enumerate(page):
        if index == scan_limit:
            last, last_rank = page[index - 1]
            next_key = ("e/" if last_rank else "p/") + last.id
            break
        data = job.payload_json
        result = data["result"]
        source = result.get("source_sha256")
        if (not re.fullmatch(UUID, job.id) or not re.fullmatch(r"[0-9]{5,20}", job.entity_id)
                or not re.fullmatch("[0-9a-f]{64}", str(source or ""))):
            continue
        observation = data.get(FIELD) or {}
        target = (observation.get("expected") if observation.get("source_sha256") == source
                  and observation.get("job_id") == job.id else None)
        slots = {(x.get("position"), x.get("variant")) for x in data.get("design_assets") or []
                 if isinstance(x, dict) and x.get("source_sha256") == source and x.get("output_sha256")}
        partial = bool(slots and target and len(slots) < target)
        if slots and not partial:
            continue
        if rank == 0 and (latest.get(job.entity_id) != job.id or
                          (job.entity_id in covered and not partial)):
            continue
        # Only advertise another page for a deliverable entry or a bounded
        # scan. Already covered listings after the last entry do not count.
        if len(entries) == PAGE:
            last, last_rank = page[index - 1]
            next_key = ("e/" if last_rank else "p/") + last.id
            break
        hold = data.get("source_review") or {}
        entries.append(dict(id=job.id, listing=job.entity_id, source=source,
                            group="eligible" if rank else "picked", reason=result["reason"],
                            source_hold=bool(hold.get("reason") == "watermark_protected_source"
                                             and hold.get("source_sha256") == source)))
        # This is a no-replay acknowledgement, never a new Send grant.
        # Export only an exact empty timeout observed for this device's parent.
        stamp = observation.get("event_ms")
        if (not gemini and not hold and not slots and not data.get("design_assets")
                and observation.get("state") == "timeout_review"
                and observation.get("listing_key") == job.entity_id
                and type(target) is int and 1 <= target <= 8
                and type(observation.get("captured")) is int and observation["captured"] == 0
                and type(stamp) is int and 0 < stamp <= 4102444800000):
            entries[-1]["empty_timeout_ms"] = stamp
    return {"protocol": "cam-image-recovery-v1", "allow_send": False,
            "entries": entries, "next": next_key}
