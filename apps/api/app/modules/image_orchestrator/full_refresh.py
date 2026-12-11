"""CAM full image refresh V2: generation-scoped, fail-closed admission and CAS.

Existing processing_jobs/worker-driven transport only. This initial candidate
admits closed, reconciled worker-driven packs; legacy/central packs, ambiguous
sources, pending uploads and SMS discard remain blocked. Never deletes source
artwork, resets old claims, or treats a policy ACK as proof of the local skill.
"""
from __future__ import annotations

import os
from collections import Counter
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from app.modules.etsy_spy.model import EtsySpyPicked as Picked
from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
from . import policy as p

PROTOCOL = "CAM_MUSE_IMAGE_FULL_REFRESH_V2"
KEY = "fullImageRefreshV2"
SUPERSEDED = "fullImageRefreshSupersededBy"
SOURCE_KEYS = ("artworkSha256", "sourceSha256", "sourceJobId", "sourceAssetId")
ROW_KEYS = ("pack_id", "slot", "garment_code", "placement", "design_sha256",
            "source_sha256", "output_sha256", "thumbnail_sha256", "drive_file_id",
            "drive_thumbnail_id", "drive_folder_id", "drive_thumbnail_folder_id",
            "source_job_id", "drive_manifest_id")


def enabled():
    return os.getenv("CAM_MUSE_IMAGE_FULL_REFRESH_ENABLED", "false").strip().lower() == "true"


def generation_identity(tenant, listing, artwork_sha, generation, skill_sha, policy_sha):
    if (not p._LISTING.fullmatch(listing) or not all(p.valid_sha(x) for x in
            (artwork_sha, skill_sha, policy_sha)) or str(UUID(generation)) != generation):
        raise ValueError("invalid_refresh_identity")
    identity = p.canonical_sha([PROTOCOL, tenant, listing, artwork_sha, "C1717",
                               generation, skill_sha, policy_sha])
    return "sp-" + identity[:40], "cam-image-refresh-v2:" + identity


def row_identity(row):
    return {key: getattr(row, key) for key in ROW_KEYS}


def foreign_rows(db, job):
    from . import worker_driven as wd
    return list(db.scalars(select(wd.Gallery).where(
        wd.Gallery.tenant_id == job.tenant_id,
        wd.Gallery.listing_key == job.entity_id,
        wd.Gallery.pack_id != job.payload_json["packId"]
    ).order_by(wd.Gallery.pack_id, wd.Gallery.slot)))


def closed(job):
    from . import worker_driven as wd
    from .slot_rerun_worker import closed_pack_reconciled
    d = job.payload_json or {}
    # Even completed jobs must have a resolved renderer and no busy intents.
    if (job.lease_expires_at is not None or job.cancellation_requested
            or d.get("providerHold") or d.get("providerCooldown") is True
            or (d.get("camReceiptCompletion") or {}).get("localReconciliationPending")
            or any(v.get("busyUntil") != 0 for v in d.get("intents", {}).values())):
        return False
    if closed_pack_reconciled(job):
        return True
    mark = d.get("poolClosedReconciled") or {}
    return bool(job.status == "failed" and job.completed_at is not None
                and d.get("leaseHash") is None and d.get("activeClaimRequest") is None
                and not d.get("receipts") and not d.get("intents")
                and mark.get("workerId") == job.claimed_by == d.get("lastOwner")
                and mark.get("epoch") == d.get("epoch")
                and mark.get("completedRoles") == [] and wd.parse_stamp(mark.get("at")))


def inspect(db, tenant, listing):
    from . import worker_driven as wd, candidate_discovery as cd, slot_rerun as sr
    if db.get(Picked, (tenant, listing)) is None:
        return {"listingId": listing, "reason": "NOT_PICKED"}
    out = {"listingId": listing, "reason": "SOURCE_UNVERIFIED"}
    rows = list(db.scalars(select(wd.Gallery).where(
        wd.Gallery.tenant_id == tenant, wd.Gallery.listing_key == listing
    ).order_by(wd.Gallery.pack_id, wd.Gallery.slot)))
    out["oldImageCount"] = len(rows)
    out["oldSlotCount"] = len({r.slot for r in rows if r.garment_code == "C1717"})
    if render_blocked(db, tenant, listing):
        return {**out, "reason": "SMS_DISCARDED"}
    item = cd.inspect_worker_listing(db, tenant, listing)
    if not item.get("sourceMetadataVerified"):
        return {**out, "reason": item["reason"]}
    out["source"] = {k: item[k] for k in SOURCE_KEYS}
    if db.scalar(select(wd.ImagePack.pack_id).where(
            wd.ImagePack.tenant_id == tenant, wd.ImagePack.listing_key == listing).limit(1)):
        return {**out, "reason": "CENTRAL_PACK_RECONCILIATION_REQUIRED"}
    if db.scalar(select(wd.Job.id).where(wd.Job.tenant_id == tenant,
            wd.Job.entity_id == listing, wd.Job.job_type == wd.LITE_TYPE).limit(1)):
        return {**out, "reason": "LITE_PACK_RECONCILIATION_REQUIRED"}
    if db.scalar(sr.query(tenant).with_only_columns(wd.Job.id).where(
            wd.Job.entity_id == listing, wd.Job.status.in_(sr.ACTIVE)).limit(1)):
        return {**out, "reason": "SLOT_RERUN_ACTIVE"}
    if db.scalar(select(wd.Deleted.slot).where(wd.Deleted.tenant_id == tenant,
            wd.Deleted.listing_key == listing).limit(1)) is not None:
        return {**out, "reason": "HISTORICAL_DELETION_RECONCILIATION_REQUIRED"}
    jobs = list(db.scalars(wd.jobs(tenant).where(wd.Job.entity_id == listing)))
    if any((j.payload_json or {}).get(KEY) for j in jobs):
        return {**out, "reason": "REFRESH_EXISTS"}
    if len(jobs) > 1:
        return {**out, "reason": "MULTIPLE_PACKS_RECONCILIATION_REQUIRED"}
    if not jobs:
        return {**out, "reason": ("LEGACY_GALLERY_RECONCILIATION_REQUIRED" if rows
                                  else "FRESH_NORMAL_QUEUE")}
    old = jobs[0]
    if not closed(old):
        return {**out, "reason": "OLD_JOB_NOT_RECONCILED"}
    if any(r.pack_id != old.payload_json.get("packId") or r.garment_code != "C1717"
           or r.placement != "front" or r.slot not in wd.ROLE_IDS for r in rows):
        return {**out, "reason": "FOREIGN_GALLERY_RECONCILIATION_REQUIRED"}
    try:
        saved, retired, tombstones = wd.receipt_state(db, old)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return {**out, "reason": "OLD_RECEIPT_CONFLICT"}
    if retired or tombstones or set(map(int, saved)) != {r.slot for r in rows}:
        return {**out, "reason": "OLD_RECEIPT_CONFLICT"}
    # Every old slot needs exact, distinct, SHA-bound storage identity.
    ids = [v for r in rows for v in (r.drive_file_id, r.drive_thumbnail_id)]
    if (len(set(ids)) != len(ids) or any(not v for v in ids)
            or any(not p.valid_sha(r.output_sha256) or not p.valid_sha(r.thumbnail_sha256)
                   for r in rows)):
        return {**out, "reason": "OLD_STORAGE_IDENTITY_UNVERIFIED"}
    return {**out, "reason": "READY_CLOSED_WD", "oldJobId": old.id,
            "oldRows": [row_identity(r) for r in rows]}


def census(db, tenant):
    keys = list(db.scalars(select(Picked.listing_key).where(Picked.tenant_id == tenant)
                           .order_by(Picked.listing_key)))
    rows = [inspect(db, tenant, key) for key in keys]
    reasons = Counter(r["reason"] for r in rows)
    return {"protocol": PROTOCOL, "picked": len(keys), "targetImages": 13 * len(keys),
            "oldImageCount": sum(r.get("oldImageCount", 0) for r in rows),
            "candidateReasons": dict(sorted(reasons.items())),
            "readyListings": [r["listingId"] for r in rows if r["reason"] == "READY_CLOSED_WD"],
            "freshListings": [r["listingId"] for r in rows if r["reason"] == "FRESH_NORMAL_QUEUE"],
            "writes": False}


def enqueue(db, tenant, listing, generation, skill_sha, snapshot, actor):
    """Caller owns existing tenant lock and transaction; no render grant."""
    from . import worker_driven as wd
    wd.check(enabled(), "image_full_refresh_disabled")
    plan = inspect(db, tenant, listing)
    wd.check(plan["reason"] == "READY_CLOSED_WD", "image_refresh_" + plan["reason"].lower())
    pack, key = generation_identity(tenant, listing, plan["source"]["artworkSha256"],
                                    generation, skill_sha, snapshot["sha256"])
    old = db.scalar(wd.jobs(tenant).where(wd.Job.id == plan["oldJobId"])
                    .with_for_update().execution_options(populate_existing=True))
    wd.check(old is not None and closed(old), "image_refresh_old_job_changed")
    title = db.scalar(select(wd.Listing.title).where(wd.Listing.tenant_id == tenant,
        wd.Listing.listing_key == listing).order_by(wd.Listing.observed_at.desc().nullslast()).limit(1))
    wd.check(bool(title), "image_refresh_listing_title_missing")
    jid = str(uuid4())
    source = plan["source"]
    raw = db.get(wd.Job, source["sourceJobId"])
    payload = raw.payload_json if raw is not None and raw.tenant_id == tenant else {}
    assets = payload.get("design_assets", [])
    matches = [a for a in assets if isinstance(a, dict) and a.get("id") == source["sourceAssetId"]
               and a.get("output_sha256") == source["artworkSha256"]] if isinstance(assets, list) else []
    color_match = matches[0].get("color_match") if len(matches) == 1 else None
    d = {"protocol": wd.PROTOCOL, "packId": pack, "title": title, "epoch": 0,
         **source, "sharedImagePolicy": snapshot, "intents": {}, "receipts": {},
         "smsColorPlan": wd.colors_v3.new_plan(source["artworkSha256"], color_match),
         KEY: {"protocol": PROTOCOL, "generation": generation, "skillSha256": skill_sha,
               "oldJobId": old.id, "oldRows": plan["oldRows"], "replacedRoles": [],
               "purgePending": {}, "requestedBy": actor}}
    job = wd.Job(id=jid, tenant_id=tenant, job_type=wd.TYPE, entity_type=wd.ENTITY,
        entity_id=listing, idempotency_key=key, payload_json=d, status="retry",
        next_attempt_at=wd.utc(), provider_key="muse_image_worker_driven",
        provider_scope="external", concurrency_accounted=False, max_attempts=wd.MAX_CLAIMS)
    db.add(job)
    wd.set_data(old, **{SUPERSEDED: jid})
    db.flush()
    return job


def check_remaining(db, job):
    from . import worker_driven as wd
    meta = job.payload_json[KEY]
    remaining = [r for r in meta["oldRows"] if r["slot"] not in meta["replacedRoles"]]
    wd.check([row_identity(r) for r in foreign_rows(db, job)] == remaining,
             "image_refresh_old_gallery_changed")
    # Old tombstones are never fabricated. Until verified purge, no new
    # foreign deletion is accepted by this candidate.
    wd.check(db.scalar(select(wd.Deleted.slot).where(wd.Deleted.tenant_id == job.tenant_id,
        wd.Deleted.listing_key == job.entity_id, wd.Deleted.pack_id != job.payload_json["packId"]
        ).limit(1)) is None, "image_refresh_foreign_deletion_changed")


def validate_claim(job, body):
    from . import worker_driven as wd
    meta = (job.payload_json or {}).get(KEY)
    if meta:
        wd.check(enabled() and body.fullRefreshProtocol == PROTOCOL
                 and body.fullRefreshSkillSha256 == meta["skillSha256"],
                 "image_refresh_skill_attestation_required")


def validate_upload(job, role, sha, skill_sha, qa):
    from . import worker_driven as wd
    meta = (job.payload_json or {}).get(KEY)
    if not meta:
        return
    wd.check(enabled() and skill_sha == meta["skillSha256"],
             "image_refresh_skill_attestation_required")
    wd.check(qa == "pass", "image_refresh_qa_pass_required", 422)
    wd.check(not any(r["output_sha256"] == sha for r in meta["oldRows"]),
             "image_refresh_requires_new_bytes", 422)


def replace_slot(db, job, role, sha):
    """Called only after new bytes/thumbnail storage readback, inside same
    tenant-locked transaction as new Gallery and receipt. No provider delete."""
    from . import worker_driven as wd
    meta = job.payload_json.get(KEY)
    if meta is None:
        return
    check_remaining(db, job)
    wd.check(role not in meta["replacedRoles"], "image_refresh_role_already_replaced")
    old = next((r for r in meta["oldRows"] if r["slot"] == role), None)
    pending = dict(meta["purgePending"])
    if old:
        row = db.get(wd.Gallery, (job.tenant_id, job.entity_id, old["pack_id"], role))
        wd.check(row is not None and row_identity(row) == old and sha != old["output_sha256"],
                 "image_refresh_old_slot_changed")
        pending[str(role)] = {"old": old, "replacementSha256": sha,
                              "state": "awaiting_reference_verification"}
        db.delete(row)
    wd.set_data(job, **{KEY: {**meta, "replacedRoles": sorted([*meta["replacedRoles"], role]),
                              "purgePending": pending}})
