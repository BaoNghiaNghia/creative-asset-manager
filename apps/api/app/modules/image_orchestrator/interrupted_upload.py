"""Bounded CAM-only readback of a stalled, interrupted image upload.

Storage proof is not renderer-idle evidence. Never issue a grant, transfer
ownership, retry a provider, mark unknown QA PASS, or clear missing bytes.
Existing pool isolation and authenticated worker reconciliation remain in
charge of the next lease. Network I/O is outside tenant/row locks.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from app.core.database import SessionLocal
from . import worker_driven as wd
from .storage import DriveEvidence
from app.modules.etsy_spy import imagegen_drive
from app.modules.etsy_spy.garment_color_observation import safe_observe

LOGGER = logging.getLogger("uvicorn.error")
INTERVAL = 60
MAX_SCAN = 40
MAX_READBACKS = 2
PROBE_TIMEOUT = 45
BACKOFF_SECONDS = 300
_ATTEMPTED = OrderedDict()


@dataclass(frozen=True)
class Snapshot:
    job_id: str
    listing: str
    pack: str
    worker: str
    epoch: int
    expiry: object
    role: int
    intent: dict
    saved_shas: tuple
    artwork_sha: str
    source_sha: str
    policy_revision: int
    policy_sha: str
    folder: str | None
    thumb_folder: str | None


def enabled():
    return wd.pool_enabled() and os.getenv(
        "CAM_MUSE_INTERRUPTED_UPLOAD_READBACK_ENABLED", "true"
    ).strip().lower() == "true"


def snapshot(db, job, now=None):
    """Fail closed on stale identity, unresolved other intents, or tombstones."""
    now = now or wd.utc()
    d = job.payload_json
    expiry = wd.aware(job.lease_expires_at)
    progress = wd.parse_stamp(d.get("lastProgressAt"))
    expired = expiry and expiry <= now - timedelta(seconds=wd.POOL_EXPIRED_ISOLATION_SECONDS)
    stalled_live = expiry and expiry > now and progress and (
        now - progress).total_seconds() >= wd.PROGRESS_TIMEOUT_SECONDS
    if (job.status != "processing" or job.cancellation_requested
            or d.get("protocol") != wd.PROTOCOL or d.get("leaseUseObserved") is not True
            or not (expired or stalled_live)
            or d.get("providerHold") or d.get("providerCooldown") is True
            or job.claimed_by != d.get("lastOwner")
            or not isinstance(job.claimed_by, str) or not wd.WORKER.fullmatch(job.claimed_by)
            or type(d.get("epoch")) is not int):
        return None
    saved, retired, tombstones = wd.receipt_state(db, job)
    intents = d.get("intents", {})
    pending = set(intents) - set(saved)
    if (retired or tombstones or len(pending) != 1
            or not set(saved) <= set(intents)
            or any(intents[k].get("busyUntil") != 0 for k in saved)):
        return None
    key = next(iter(pending))
    if key not in {str(x) for x in wd.ROLE_IDS}:
        return None
    intent = intents[key]
    # Empty galleries may recover only slot 1 with current authenticated intent.
    if not saved and (key != "1" or intent.get("workerQa") not in ("pass", "warn")
                      or intent.get("workerId") != job.claimed_by or intent.get("epoch") != d["epoch"]):
        return None
    sha = intent.get("imageSha256")
    busy = intent.get("busyUntil")
    if (not isinstance(sha, str) or not re.fullmatch(wd.SHA, sha)
            or type(busy) is not int or busy > int(now.timestamp())
            or not re.fullmatch(r"[a-f0-9]{32}", str(intent.get("operationId", "")))
            or any(rec.get("imageSha256") == sha for rec in saved.values())):
        return None
    # New intents retain the actual validated upload-header attestation.
    # Legacy interrupted intents may recover storage with explicit unknown QA.
    pin = wd.job_policy(job)
    from app.modules.muse_bridge import adult_subject
    if adult_subject.enabled(pin):
        evidence=intent.get("subjectAgeQa")
        try:
            if not isinstance(evidence,dict) or evidence!=adult_subject.check_upload(
                    pin,evidence.get("verdict"),person_required=adult_subject.image_person_required(pin,int(key))):
                return None
        except HTTPException:
            return None
    if any(k in intent for k in ("workerQa", "workerId", "epoch", "policySha256")):
        if (intent.get("workerQa") not in ("pass", "warn")
                or intent.get("workerId") != job.claimed_by
                or intent.get("epoch") != d["epoch"]
                or (d.get("sharedImagePolicy") is not None and
                    (intent.get("policyRevision") != pin["revision"] or
                     intent.get("policySha256") != pin["sha256"]))):
            return None
    from . import full_refresh as fr
    if d.get(fr.KEY):
        # A recovered upload must satisfy the exact same skill and QA gate
        # as the original authenticated PUT. Never synthesize attestation.
        try:
            fr.validate_upload(job, int(key), sha, intent.get("fullRefreshSkillSha256"),
                               intent.get("workerQa"))
        except HTTPException:
            return None
    wd.source(db, job)
    meta = wd.color_metadata(job, int(key), sha, intent.get("color"))
    wd.check_palette(job, int(key), meta["color_name"])
    if meta["color_name"] != intent.get("color"):
        return None
    rows = list(db.scalars(select(wd.Gallery).where(
        wd.Gallery.tenant_id == job.tenant_id, wd.Gallery.listing_key == job.entity_id,
        wd.Gallery.pack_id == d["packId"])))
    folders = {r.drive_folder_id for r in rows}
    thumbs = {r.drive_thumbnail_folder_id for r in rows}
    if (saved and (len(folders) != 1 or len(thumbs) != 1)) or (not saved and rows):
        return None
    return Snapshot(job.id, job.entity_id, d["packId"], job.claimed_by,
        d["epoch"], expiry, int(key), dict(intent),
        tuple(sorted((k, v["imageSha256"]) for k, v in saved.items())),
        d["artworkSha256"], d["sourceSha256"], pin["revision"], pin["sha256"],
        next(iter(folders), None), next(iter(thumbs), None))


def apply_readback(db, tenant, snap, proof, now=None):
    """CAS + gallery/receipt in one transaction. Caller owns commit."""
    if proof is None:
        return False
    now = now or wd.utc()
    sha = snap.intent["imageSha256"]
    raw = proof["png"]
    width, height = wd.inspect_png(raw, sha)
    evidence = DriveEvidence(**{k: proof[k] for k in DriveEvidence.__dataclass_fields__})
    if snap.folder is None:
        if (snap.role != 1 or snap.saved_shas or proof.get("discovered_listing_id") != snap.listing
                or proof.get("discovered_design_sha256") != snap.artwork_sha
                or evidence.drive_folder_id == evidence.drive_thumbnail_folder_id):
            return False
    elif (evidence.drive_folder_id, evidence.drive_thumbnail_folder_id) != (snap.folder, snap.thumb_folder):
        return False
    if (width, height) != (proof["native_width"], proof["native_height"]):
        return False
    generated, dimensions = imagegen_drive._listing_output_thumbnail(raw)
    if dimensions != (width, height) or hashlib.sha256(generated).hexdigest() != evidence.thumbnail_sha256:
        return False
    observation = safe_observe(raw, sku="C1717", slot=snap.role, image_sha=sha)
    wd.lock_tenant(db, tenant)
    job = db.scalar(wd.jobs(tenant).where(wd.Job.id == snap.job_id)
        .with_for_update().execution_options(populate_existing=True))
    if job is None or snapshot(db, job, now) != snap:
        return False
    d = job.payload_json
    key = str(snap.role)
    wd.reject_deleted_sha(db, job, snap.role, sha)
    saved = wd.receipts(db, job)
    meta = wd.color_metadata(job, snap.role, sha, snap.intent["color"])
    from . import full_refresh as fr
    fr.validate_upload(job, snap.role, sha, snap.intent.get("fullRefreshSkillSha256"),
                       snap.intent.get("workerQa"))
    fr.replace_slot(db, job, snap.role, sha)
    db.add(wd.Gallery(tenant_id=tenant, listing_key=job.entity_id, pack_id=snap.pack,
        slot=snap.role, garment_code="C1717", placement="front",
        design_sha256=snap.artwork_sha, source_sha256=snap.source_sha,
        output_sha256=sha, thumbnail_sha256=evidence.thumbnail_sha256,
        drive_file_id=evidence.drive_file_id, drive_thumbnail_id=evidence.drive_thumbnail_id,
        drive_folder_id=evidence.drive_folder_id, drive_thumbnail_folder_id=evidence.drive_thumbnail_folder_id,
        native_width=width, native_height=height, source_job_id="cam-image-wd-"+job.id,
        sms_color_metadata=meta, garment_color_observation=observation))
    record = {"role": snap.role, "imageSha256": sha, "width": width, "height": height,
        "color": meta["color_name"], "workerId": snap.worker,
        "workerQa": snap.intent.get("workerQa"), "independentCamVisualQa": False,
        "storageVerified": True, "runnerVersion": snap.intent.get("runnerVersion"),
        "savedAt": now.isoformat(),
        **({"fullRefreshSkillSha256": snap.intent["fullRefreshSkillSha256"]}
           if d.get(fr.KEY) else {}),
        **({"subjectAgeQa":snap.intent["subjectAgeQa"]} if snap.intent.get("subjectAgeQa") else {}),
        **({"policyRevision": snap.policy_revision, "policySha256": snap.policy_sha,
            "policyApplicationAuthority": "worker_reported"}
           if d.get("sharedImagePolicy") is not None else {}),
        "recoveryEvidence": {"protocol": "CAM_INTERRUPTED_UPLOAD_READBACK_V1",
            "originalIntentSha256": sha, "originalOperationId": snap.intent["operationId"],
            "thumbnailSha256": evidence.thumbnail_sha256, "bothDriveBytesVerified": True,
            "thumbnailDerivationVerified": True,
            "originalWorkerQaVerdictUnavailable": snap.intent.get("workerQa") is None,
            "noNewRender": True}}
    intents = dict(d["intents"])
    intents[key] = {**snap.intent, "busyUntil": 0}
    wd.set_data(job, receipts={**saved, key: record}, intents=intents,
        lastProgressAt=now.isoformat(), progress="uploading")
    db.flush()
    wd.check(set(wd.receipts(db, job)) == set(saved) | {key}, "image_readback_receipt_mismatch")
    return True


def _due(key):
    now = time.monotonic()
    if _ATTEMPTED.get(key, -BACKOFF_SECONDS) + BACKOFF_SECONDS > now:
        return False
    _ATTEMPTED[key] = now
    _ATTEMPTED.move_to_end(key)
    while len(_ATTEMPTED) > 128:
        _ATTEMPTED.popitem(last=False)
    return True


def run_configured():
    if not enabled():
        return
    tenant = os.getenv("CAM_MUSE_TENANT_ID", "")
    roster = wd.read_roster()
    if not tenant or not roster or roster["tenantId"] != tenant or not roster["enabled"]:
        return
    now = wd.utc()
    candidates = []
    with SessionLocal() as db:
        rows = list(db.scalars(wd.jobs(tenant).where(
            wd.Job.status == "processing", wd.Job.cancellation_requested.is_(False),
            wd.Job.lease_expires_at.is_not(None),
            wd.Job.payload_json["leaseUseObserved"].as_boolean().is_(True))
            .order_by(wd.Job.lease_expires_at, wd.Job.id).limit(MAX_SCAN)))
        for job in rows:
            try:
                snap = snapshot(db, job, now)
            except HTTPException:
                continue
            if snap and snap.worker in roster["workers"] and _due(
                    (tenant, snap.job_id, snap.epoch, snap.intent["operationId"])):
                candidates.append(snap)
                if len(candidates) >= MAX_READBACKS:
                    break
    for snap in candidates:
        async def read():
            return await asyncio.wait_for(imagegen_drive.readback_interrupted_listing_output(
                tenant_id=tenant, pack_id=snap.pack, slot=snap.role,
                digest=snap.intent["imageSha256"], garment_folder_id=snap.folder,
                thumbnail_folder_id=snap.thumb_folder, max_bytes=wd.MAX_BYTES,
                **({"listing_id": snap.listing, "design_sha256": snap.artwork_sha}
                   if snap.folder is None else {})),
                timeout=PROBE_TIMEOUT)
        try:
            proof = asyncio.run(read())
            if proof is None:
                continue
            with SessionLocal() as db:
                if apply_readback(db, tenant, snap, proof):
                    db.commit()
                    LOGGER.info("Muse interrupted image readback recovered listing=%s role=%s",
                        snap.listing, snap.role)
        except Exception:
            # No credential, Drive ID, exception text, or URL in logs.
            LOGGER.warning("Muse interrupted image readback deferred listing=%s role=%s",
                snap.listing, snap.role)