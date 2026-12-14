"""Read-only reconciliation for the original device. No lease, send or quota changes."""
import re

from fastapi import HTTPException
from sqlalchemy import and_, case, or_, select

from app.modules.processing.model import ProcessingJobModel as Job
from .extraction import EXTRACTION_JOB_TYPE, EXTRACTION_ENGINE, extraction_access_condition
from .extension_observations import FIELD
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
        extraction_access_condition(tenant), render_allowed(tenant, Job.entity_id),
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
    entries = []
    next_key = None
    for index, (job, rank) in enumerate(page):
        if len(entries) == PAGE or index == scan_limit:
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
        if slots and ((target and len(slots) >= target) or
                      (not target and not observation and
                       (not gemini or result["reason"] == "gemini_web_review"))):
            continue
        hold = data.get("source_review") or {}
        entries.append(dict(id=job.id, listing=job.entity_id, source=source,
                            group="eligible" if rank else "picked", reason=result["reason"],
                            source_hold=bool(hold.get("reason") == "watermark_protected_source"
                                             and hold.get("source_sha256") == source)))
    return {"protocol": "cam-image-recovery-v1", "allow_send": False,
            "entries": entries, "next": next_key}
