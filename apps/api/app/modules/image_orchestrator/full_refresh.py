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


# Only the obsolete cohort, not newly generated packs, is auto-refreshed.
AUTO_REFRESH_CUTOFF_UTC = "2026-12-11T07:23:25+00:00"
AUTO_SCAN_LIMIT = 500


def enabled():
    return os.getenv("CAM_MUSE_IMAGE_FULL_REFRESH_ENABLED", "true").strip().lower() == "true"


def auto_enabled():
    return enabled() and os.getenv("CAM_MUSE_IMAGE_AUTO_FULL_REFRESH_ENABLED",
                                   "true").strip().lower() == "true"


def auto_skill_allowed(skill):
    expected = os.getenv("CAM_MUSE_IMAGE_FULL_REFRESH_EXPECTED_SKILL_SHA256", "").strip()
    return isinstance(skill, str) and p.valid_sha(skill) and (
        not expected or (p.valid_sha(expected) and skill == expected))


def canary_clear(db, tenant):
    """Do not start another generation while any prior refresh awaits purge."""
    from . import worker_driven as wd
    rows = list(db.scalars(wd.jobs(tenant).where(
        wd.Job.payload_json[KEY]["protocol"].as_string().is_not(None)
    ).limit(AUTO_SCAN_LIMIT + 1)))
    if len(rows) > AUTO_SCAN_LIMIT:
        return False
    for job in rows:
        meta = job.payload_json.get(KEY) or {}
        old = meta.get("oldRows") or []
        pending = meta.get("purgePending") or {}
        if (job.status != "completed" or not closed(job)
                or meta.get("protocol") != PROTOCOL
                or meta.get("replacedRoles") != sorted(wd.ROLE_IDS)
                or set(pending) != {str(row["slot"]) for row in old}
                or any(entry.get("state") != "purged" for entry in pending.values())):
            return False
        try:
            wd.source(db, job)
            saved, retired, tombstones = wd.receipt_state(db, job)
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            return False
        if retired or tombstones or set(map(int, saved)) != wd.ROLE_IDS:
            return False
    return True


def auto_enqueue(db, who, body, snapshot, *, retired=()):
    """Lowest-priority direct claim. Existing tenant lock and claim gates apply."""
    from . import worker_driven as wd
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import project
    if (not auto_enabled() or body.fullRefreshProtocol != PROTOCOL
            or not auto_skill_allowed(body.fullRefreshSkillSha256)
            or body.colorPlanProtocol != wd.colors_v3.PLAN or not body.claimRequestId
            or body.gatewayOfferId or not canary_clear(db, who.tenant)):
        return None
    cutoff = wd.parse_stamp(os.getenv("CAM_MUSE_IMAGE_AUTO_FULL_REFRESH_CUTOFF_UTC",
                                      AUTO_REFRESH_CUTOFF_UTC))
    if cutoff is None or cutoff > wd.utc():
        return None
    jobs = list(db.scalars(wd.jobs(who.tenant).where(
        wd.Job.status == "completed", wd.Job.created_at < cutoff,
        wd.Job.cancellation_requested.is_(False), wd.Job.lease_expires_at.is_(None),
        wd.Job.id.notin_(retired),
        wd.Job.payload_json[KEY]["protocol"].as_string().is_(None),
        wd.Job.payload_json[SUPERSEDED].as_string().is_(None)
    ).order_by(wd.Job.entity_id, wd.Job.id).limit(AUTO_SCAN_LIMIT)))
    # Local absence of SMS links is only a conservative canary-selection
    # filter, not authoritative evidence that old bytes can be deleted.
    linked = project(db, who.tenant, [job.entity_id for job in jobs])
    for old in jobs:
        if linked.get(old.entity_id) or not closed(old):
            continue
        if old.payload_json.get(wd.AUTO_MISSING_KEY) or old.payload_json.get("historicalDeletionSnapshot"):
            continue
        plan = inspect(db, who.tenant, old.entity_id)
        if (plan.get("reason") != "READY_CLOSED_WD" or plan.get("oldJobId") != old.id
                or plan.get("oldSlotCount") != 13 or plan.get("oldImageCount") != 13):
            continue
        job = enqueue(db, who.tenant, old.entity_id, str(uuid4()),
                      body.fullRefreshSkillSha256, snapshot, "auto_worker_claim")
        meta = job.payload_json[KEY]
        wd.set_data(job, **{KEY: {**meta, "autoCanary": True,
            "skillAttestationAuthority": "authenticated_worker_report",
            "reportedByWorker": who.worker, "cohortCutoffUtc": cutoff.isoformat()}})
        return job
    return None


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
        # Distinguish safe ordinary regeneration of an empty legacy gallery
        # from historical deletion conflicts requiring a dedicated review.
        if (not rows and item.get("historicalDeletionSnapshot") is not None
                and item.get("reason") == "NEW_PACK_AWAITING_SOURCE_PLAN_AND_FENCE"):
            return {**out, "reason": "FRESH_NORMAL_QUEUE"}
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
    # Only the exact old slot identities durably purged by this generation
    # may become foreign tombstones. Arbitrary historical deletions still
    # fail closed.
    observed = {(row.pack_id, row.slot, row.output_sha256) for row in
        db.scalars(select(wd.Deleted).where(wd.Deleted.tenant_id == job.tenant_id,
        wd.Deleted.listing_key == job.entity_id,
        wd.Deleted.pack_id != job.payload_json["packId"]))}
    expected = {(entry["old"]["pack_id"], entry["old"]["slot"],
                 entry["old"]["output_sha256"])
                for entry in meta["purgePending"].values()
                if entry.get("state") == "purged"}
    wd.check(observed == expected, "image_refresh_foreign_deletion_changed")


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


async def purge_replaced_slot(db, tenant, job_id, role, *, verify_sms_references):
    """Purge one obsolete original/thumbnail after a completed generation.

    Internal operator/storage primitive. The injected verifier must perform
    an authoritative live SMS reference scan, not trust a historical receipt
    or a local absence of SMS links. No default verifier or unattended
    executor is provided. Caller commits only on a successful return.
    """
    from sqlalchemy import or_
    from app.modules.etsy_spy import imagegen_drive
    from . import worker_driven as wd

    wd.check(os.getenv("CAM_MUSE_IMAGE_FULL_REFRESH_PURGE_ENABLED", "false").strip().lower() == "true",
             "image_refresh_purge_disabled")
    wd.check(type(role) is int and role in wd.ROLE_IDS,
             "image_refresh_purge_invalid_role", 422)
    wd.lock_tenant(db, tenant)
    job = db.scalar(wd.jobs(tenant).where(wd.Job.id == job_id)
        .with_for_update().execution_options(populate_existing=True))
    wd.check(job is not None, "image_refresh_purge_job_not_found", 404)
    d = job.payload_json
    meta = d.get(KEY)
    wd.check(meta and job.status == "completed" and closed(job)
             and sorted(meta["replacedRoles"]) == sorted(wd.ROLE_IDS),
             "image_refresh_purge_generation_not_closed")
    wd.source(db, job)
    saved, retired, tombstones = wd.receipt_state(db, job)
    wd.check(set(map(int, saved)) == wd.ROLE_IDS and not retired and not tombstones
             and all(r.get("storageVerified") is True
                     and r.get("workerQa") == "pass"
                     and r.get("fullRefreshSkillSha256") == meta["skillSha256"]
                     for r in saved.values()), "image_refresh_purge_receipts_unverified")
    key = str(role)
    entry = meta["purgePending"].get(key)
    wd.check(isinstance(entry, dict), "image_refresh_purge_no_old_slot", 404)
    old = entry["old"]
    wd.check(old in meta["oldRows"] and old["slot"] == role
             and old["pack_id"] != d["packId"], "image_refresh_purge_old_identity_changed")
    if entry["state"] == "purged":
        return {"status": "already_purged", "role": role}
    wd.check(entry["state"] == "awaiting_reference_verification",
             "image_refresh_purge_invalid_state")
    old_job = db.scalar(wd.jobs(tenant).where(wd.Job.id == meta["oldJobId"]))
    wd.check(old_job is not None and old_job.entity_id == job.entity_id
             and old_job.payload_json.get(SUPERSEDED) == job.id
             and old_job.payload_json.get("packId") == old["pack_id"]
             and closed(old_job), "image_refresh_purge_old_job_changed")
    row = db.get(wd.Gallery, (tenant, job.entity_id, d["packId"], role))
    wd.check(row is not None and row.output_sha256 == entry["replacementSha256"]
             == saved[key]["imageSha256"] and row.output_sha256 != old["output_sha256"]
             and row.source_job_id == "cam-image-wd-" + job.id,
             "image_refresh_purge_replacement_changed")
    ids = sorted([old["drive_file_id"], old["drive_thumbnail_id"]])
    wd.check(len(set(ids)) == 2 and all(ids) and not set(ids).intersection(
             (row.drive_file_id, row.drive_thumbnail_id)), "image_refresh_purge_identity_conflict")
    wd.check(db.scalar(select(wd.Gallery.pack_id).where(or_(
        wd.Gallery.drive_file_id.in_(ids), wd.Gallery.drive_thumbnail_id.in_(ids)
        )).limit(1)) is None, "image_refresh_purge_shared_gallery_reference")
    wd.check(not render_blocked(db, tenant, job.entity_id),
             "image_refresh_purge_sms_discarded")
    # Revalidate the replacement itself before destroying any old bytes.
    for label, remote_id, sha, limit in (
        ("original", row.drive_file_id, row.output_sha256, wd.MAX_BYTES),
        ("thumbnail", row.drive_thumbnail_id, row.thumbnail_sha256, 2 * 1024 * 1024 + 1),
    ):
        raw = await imagegen_drive.read_design_from_drive(tenant_id=tenant,
            asset_id=f"{d['packId']}:listing-{role:02d}:{label}",
            remote_id=remote_id, sha256=sha, max_bytes=limit)
        wd.check(wd.digest(raw) == sha, "image_refresh_purge_replacement_readback_failed", 503)

    identity = {"tenantId": tenant, "listingId": job.entity_id,
                "oldPackId": old["pack_id"], "role": role,
                "oldDriveFileIds": ids, "replacementSha256": row.output_sha256}
    wd.check(callable(verify_sms_references), "image_refresh_purge_live_sms_verifier_required")
    proof = await verify_sms_references(identity)
    now = wd.utc()
    checked = wd.parse_stamp(proof.get("checkedAt")) if isinstance(proof, dict) else None
    wd.check(isinstance(proof, dict) and proof.get("identity") == identity
             and proof.get("source") == "sms_live_readback"
             and proof.get("scope") == "all_team_sms_references"
             and proof.get("complete") is True and proof.get("references") == []
             and checked is not None and 0 <= (now - checked).total_seconds() <= 60,
             "image_refresh_purge_sms_references_unverified")
    remote = await imagegen_drive.delete_listing_output_files_from_drive(
        tenant_id=tenant, pack_id=old["pack_id"], slot=role,
        **{k: old[k] for k in ("drive_file_id", "drive_thumbnail_id",
            "drive_folder_id", "drive_thumbnail_folder_id",
            "output_sha256", "thumbnail_sha256")})
    wd.check(isinstance(remote, dict) and remote.get("original_deleted") is True
             and remote.get("thumbnail_deleted") is True,
             "image_refresh_purge_drive_deletion_unconfirmed", 503)
    db.add(wd.Deleted(tenant_id=tenant, listing_key=job.entity_id,
        pack_id=old["pack_id"], slot=role, output_sha256=old["output_sha256"]))
    pending = dict(meta["purgePending"])
    pending[key] = {**entry, "state": "purged", "purgedAt": wd.utc().isoformat(),
                    "smsReferenceCheckedAt": checked.isoformat()}
    wd.set_data(job, **{KEY: {**meta, "purgePending": pending}})
    db.flush()
    check_remaining(db, job)
    return {"status": "purged", "role": role}
