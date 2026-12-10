"""Negotiated single-slot worker-driven transport.

Only a runner explicitly opting into CAM_MUSE_IMAGE_SLOT_RERUN_V1 may claim
these requests. Existing thirteen-role workers retain their own protocol.
Old gallery bytes remain active until staged new bytes are SHA-verified and
the authenticated worker completes the exact role with an idle renderer.
"""
from __future__ import annotations

import asyncio
import hmac
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request, Response
from sqlalchemy import select, update

from . import slot_rerun as sr, worker_driven as wd
from app.modules.muse_bridge import adult_subject
from .model import ImagePack
from app.modules.etsy_spy.model import EtsySpyListingImageDeletion as Deleted
from app.modules.etsy_spy.sms_mockup_sync import metadata
from app.modules.processing.model import ProcessingJobModel as Job

router = APIRouter(prefix="/slot-reruns", tags=["muse-image-slot-rerun"], route_class=wd.WorkerRequestRoute)
SOURCE_PREFIX = "cam-image-rerun-"


def job_view(job):
    d = job.payload_json
    spec = d["renderSpec"]
    base = f"{wd.PREFIX}/slot-reruns/{job.id}"
    return {
        **sr.request_view(job), "jobType": "regenerate_listing_image",
        "listingId": job.entity_id, "garmentSku": spec["garmentSku"],
        "garment": spec["garmentSku"], "placement": spec["placement"],
        "artworkSha256": spec["artworkSha256"], "sourceSha256": spec["sourceSha256"],
        "garmentColor": spec["colorName"], "role": spec["role"],
        "requiredImages": 1, "requiredRoles": [d["slot"]],
        "completedRoles": [d["slot"]] if d.get("stagedReceipt") else [],
        "missingRoles": [] if d.get("stagedReceipt") else [d["slot"]],
        "sharedImagePolicy": d.get("sharedImagePolicy"),
        **({"subjectAgePolicy":adult_subject.contract(d["sharedImagePolicy"])} if adult_subject.enabled(d.get("sharedImagePolicy")) else {}),
        "requirements": {"aspectRatio": "1:1", "minimumPixels": 1600,
                         "maximumPixels": 4000, "roleContract": spec["roleContract"],
                         "visualQaAuthority": "muse_worker",
                         **((d.get("sharedImagePolicy") or {}).get("settings") or {})},
        "artworkUrl": base + "/artwork",
        "uploadPath": base + "/image", "heartbeatPath": base + "/heartbeat",
        "completePath": base + "/complete", "statusPath": base + "/status",
        "workerId": job.claimed_by, "epoch": d.get("epoch", 0),
        "leaseExpiresAt": wd.aware(job.lease_expires_at),
        "pendingUploads": ({str(d["slot"]): {
            "imageSha256": d["intent"]["imageSha256"],
            "color": spec["colorName"]}} if d.get("intent") and not d.get("stagedReceipt") else {}),
        "receipt": d.get("stagedReceipt"),
        "lastErrorCode": job.last_error_code,
    }


def owned(db, who):
    return list(db.scalars(sr.query(who.tenant).where(
        Job.claimed_by == who.worker, Job.status.in_(("processing", "retry")))
        .order_by(Job.created_at, Job.id).with_for_update()))


def get_job(db, who, jid, *, lock=True):
    try:
        valid = str(UUID(jid)) == jid
    except (TypeError, ValueError):
        valid = False
    wd.check(valid and jid not in wd.retired_job_ids(who), "image_rerun_not_found", 404)
    q = sr.query(who.tenant).where(Job.id == jid, Job.claimed_by == who.worker)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    job = db.scalar(q)
    wd.check(job is not None and job.payload_json.get("protocol") == sr.PROTOCOL,
             "image_rerun_not_found", 404)
    return job


def current_target(db, job, *, lock=True):
    d = job.payload_json
    row = sr.target(db, job.tenant_id, job.entity_id, d["packId"], d["slot"],
                    d["previousSha256"], lock=lock)
    wd.check(sr.exact_render_spec(db, row) == d["renderSpec"],
             "image_rerun_source_or_color_changed")
    wd.check(row.source_job_id == d.get("previousSourceJobId"),
             "image_rerun_source_or_color_changed")
    return row


def closed_pack_reconciled(job):
    """Allow saved roles of a genuinely closed pack, not a new pack grant."""
    d = job.payload_json or {}
    if (job.lease_expires_at is not None or job.cancellation_requested
            or d.get("providerHold") or d.get("providerCooldown") is True
            or (d.get("camReceiptCompletion") or {}).get("localReconciliationPending")):
        return False
    if job.status == "completed":
        return True
    mark = d.get("poolClosedReconciled") or {}
    receipts = d.get("receipts") or {}
    intents = d.get("intents") or {}
    return bool(job.status == "failed" and job.last_error_code == "image_job_attempt_limit"
                and job.attempt_count >= wd.MAX_CLAIMS
                and job.completed_at is not None and d.get("leaseHash") is None
                and d.get("activeClaimRequest") is None and d.get("progress") == "quarantined"
                and receipts and set(intents) == set(receipts)
                and all(v.get("busyUntil") == 0 and
                        v.get("imageSha256") == receipts[k].get("imageSha256")
                        and receipts[k].get("storageVerified") is True for k, v in intents.items())
                and isinstance(mark, dict) and wd.parse_stamp(mark.get("at"))
                and mark.get("workerId") == job.claimed_by and mark.get("epoch") == d.get("epoch")
                and mark.get("completedRoles") == sorted(map(int, receipts)))


def conflicting_pack(db, job):
    # Never touch an active/uncertain old job or a central/Lite pack. Those
    # transports require their own explicit replacement contract.
    normal = list(db.scalars(wd.jobs(job.tenant_id).where(Job.entity_id == job.entity_id)))
    if any(not closed_pack_reconciled(j) for j in normal):
        return True
    for old in normal:
        try:
            wd.receipt_state(db, old)
        except HTTPException as exc:
            if exc.status_code == 409:
                return True
            raise
        # A foreign legacy preview can be part of a pinned pack snapshot.
        # Do not silently change that historical identity.
        if old.payload_json.get("packId") != job.payload_json.get("packId"):
            return True
    if db.scalar(select(Job.id).where(
        Job.tenant_id == job.tenant_id, Job.entity_id == job.entity_id,
        Job.job_type == wd.LITE_TYPE).limit(1)):
        return True
    if db.scalar(select(ImagePack.pack_id).where(
        ImagePack.tenant_id == job.tenant_id,
        ImagePack.listing_key == job.entity_id).limit(1)):
        return True
    other = db.scalar(sr.query(job.tenant_id).where(
        Job.entity_id == job.entity_id, Job.id != job.id,
        Job.status.in_(("processing", "retry")), Job.claimed_by.is_not(None)).limit(1))
    return other is not None


def bind(db, job, who, request, state):
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked, RENDER_HOLD_REASON
    wd.check(not render_blocked(db, who.tenant, job.entity_id), RENDER_HOLD_REASON)
    wd.check(request is not None, "image_rerun_claim_replay_required", 422)
    wd.check(job.attempt_count < job.max_attempts, "image_rerun_attempt_limit")
    d = job.payload_json
    epoch = d.get("epoch", 0) + 1
    history = dict(d.get("claimRequests", {}))
    wd.check(request[0] not in history, "image_claim_request_consumed")
    history[request[0]] = request[1]
    token = wd.request_lease(who, job, epoch, request)
    now = wd.utc()
    account_pin = wd.reserve_gateway_claim(db, job, who, now)
    job.claimed_by = who.worker
    job.status = "processing"
    job.claimed_at = now
    job.lease_expires_at = now + timedelta(seconds=wd.LEASE_SECONDS)
    job.attempt_count += 1
    job.last_error_code = None
    wd.set_data(job, epoch=epoch, leaseHash=wd.digest(token), activeClaimRequest=request[0],
        claimRequests=history, workerAcceptedAt=d.get("workerAcceptedAt") or now.isoformat(),
        sharedImagePolicy=d.get("sharedImagePolicy") or state["active"],
        dispatchState="claimed", progressSeq=0, lastHeartbeatAt=None,
        lastProgressAt=now.isoformat(),
        **({wd.account_resources.ACCOUNT_LEASE_KEY: account_pin} if account_pin else {}))
    db.flush()
    result = job_view(job)
    db.commit()
    return {"status": "claimed", "job": result, "lease": token}


def replay(db, who, request, protocol):
    if request is None:
        return None
    rows = list(db.scalars(sr.query(who.tenant).where(
        Job.payload_json["claimRequests"][request[0]].as_string().is_not(None))
        .limit(2).with_for_update()))
    if not rows:
        return None
    wd.check(protocol == sr.PROTOCOL and len(rows) == 1, "image_claim_request_consumed")
    job = rows[0]
    d = job.payload_json
    wd.check(hmac.compare_digest(d["claimRequests"][request[0]], request[1])
             and d.get("activeClaimRequest") == request[0], "image_claim_request_changed")
    token = wd.request_lease(who, job, d["epoch"], request)
    wd.own(job, who, d["epoch"], token)
    wd.check_gateway_claim(db, job, who)
    return {"status": "claimed", "job": job_view(job), "lease": token, "replayed": True}


def existing(db, who, body, request):
    rows = owned(db, who)
    if not rows:
        return None
    wd.check(len(rows) == 1 and body.slotRerunProtocol == sr.PROTOCOL,
             "image_rerun_worker_reconciliation_required")
    job = rows[0]
    d = job.payload_json
    now = wd.utc()
    if job.status == "processing" and wd.aware(job.lease_expires_at) and wd.aware(job.lease_expires_at) > now:
        return {"status": "active_job", "job": job_view(job)}
    if job.status == "retry" and wd.aware(job.next_attempt_at) > now:
        return {"status": "cooldown", "retryAt": wd.aware(job.next_attempt_at)}
    if body.resumeJobId != job.id or not body.priorWorkReconciled:
        return {"status": "resume_required", "job": job_view(job)}
    wd.check(not job.cancellation_requested and not conflicting_pack(db, job),
             "image_rerun_reconciliation_required")
    wd.check((d.get("intent") or {}).get("busyUntil",0) <= int(now.timestamp()), "image_rerun_upload_busy")
    current_target(db, job)
    state, _ = wd.policy_state(who)
    # Preserve the prior immutable policy on resume, never pin a new one.
    return bind(db, job, who, request, state)


def claim_due(db, who, body, request, state, now, *, only=None):
    if body.slotRerunProtocol != sr.PROTOCOL:
        return None
    wd.check(request is not None, "image_rerun_claim_replay_required", 422)
    for job in sr.ordered_pending(db, who.tenant, now, only=only):
        if only is not None and (job.id in wd.retired_job_ids(who) or
                job.payload_json.get(wd.account_resources.ACCOUNT_LEASE_KEY) is not None):continue
        if conflicting_pack(db, job):
            continue
        try:
            current_target(db, job)
        except HTTPException as exc:
            if exc.status_code not in (404, 409):
                raise
            if only is not None:raise HTTPException(409,"image_gateway_offer_stale") from None
            job.status = "failed"
            job.completed_at = now
            job.last_error_code = "image_rerun_source_or_color_changed"
            continue
        return bind(db, job, who, request, state)
    return None


def private(response):
    wd.private(response)


@router.get("/{jid}/status")
def status(jid: str, response: Response, who: wd.Identity, db: wd.Db):
    private(response)
    wd.lock_tenant(db, who.tenant)
    return job_view(get_job(db, who, jid))


@router.get("/{jid}/artwork")
async def artwork(jid: str, who: wd.Identity, db: wd.Db,
                  epoch: Annotated[int, Header(alias="X-CAM-Epoch", ge=1)],
                  lease: Annotated[str, Header(alias="X-CAM-Image-Lease")]):
    from .candidate_discovery import load_original
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, epoch, lease)
    wd.check_gateway_claim(db, job, who)
    current_target(db, job)
    listing, sha = job.entity_id, job.payload_json["renderSpec"]["artworkSha256"]
    db.rollback()
    result, _ = await load_original(db, who.tenant, listing, sha, allow_reviewed_unknown=True)
    db.rollback()
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, epoch, lease)
    wd.check_gateway_claim(db, job, who)
    current_target(db, job)
    private(result)
    return result


@router.post("/{jid}/heartbeat")
def heartbeat(jid: str, body: wd.Heartbeat, response: Response, who: wd.Identity, db: wd.Db):
    private(response)
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, body.epoch, body.token())
    now = wd.utc()
    # A heartbeat without progress must not keep an uncertain renderer alive
    # indefinitely. Only genuine monotonic progress renews this separate lease.
    if body.progressSeq > job.payload_json.get("progressSeq", 0):
        wd.check_gateway_claim(db, job, who, renew=True)
        wd.set_data(job, progressSeq=body.progressSeq, dispatchState=body.state,
                    lastProgressAt=now.isoformat())
        job.lease_expires_at = now + timedelta(seconds=wd.LEASE_SECONDS)
    wd.set_data(job,lastHeartbeatAt=now.isoformat())
    db.commit()
    return {"status": "active", "leaseExpiresAt": wd.aware(job.lease_expires_at)}


async def store(job_data, sha, png):
    from app.modules.etsy_spy.imagegen_drive import store_listing_output_to_drive, read_design_from_drive
    d = job_data
    spec = d["renderSpec"]
    remote = await store_listing_output_to_drive(
        tenant_id=d["tenant"], pack_id=d["packId"], slot=d["slot"], digest=sha,
        png=png, listing_id=d["listingId"], design_sha256=spec["artworkSha256"],
        placement=spec["placement"], garment_code=spec["garmentSku"],
        expected_slots=13, role_contract=spec["roleContract"], replacement_revision_id=d["revisionId"])
    for label, key, expected, maximum in (
        ("original", "drive_file_id", sha, wd.MAX_BYTES),
        ("thumbnail", "drive_thumbnail_id", remote["thumbnail_sha256"], 2*1024*1024),
    ):
        raw = await read_design_from_drive(tenant_id=d["tenant"],
            asset_id=f"{d['packId']}:listing-{d['slot']:02d}:{label}:rerun-{d['revisionId']}",
            remote_id=remote[key], sha256=expected, max_bytes=maximum)
        wd.check(wd.digest(raw) == expected, "image_rerun_storage_readback_failed", 503)
    return remote


@router.put("/{jid}/image")
async def upload(jid: str, request: Request, response: Response, who: wd.Identity, db: wd.Db,
    epoch: Annotated[int, Header(alias="X-CAM-Epoch", ge=1)],
    lease: Annotated[str, Header(alias="X-CAM-Image-Lease")],
    sha: Annotated[str, Header(alias="X-CAM-Image-Sha256", pattern=wd.SHA)],
    art_sha: Annotated[str, Header(alias="X-CAM-Artwork-Sha256", pattern=wd.SHA)],
    role: Annotated[int, Header(alias="X-CAM-Image-Role", ge=1, le=13)],
    qa: Annotated[Literal["pass", "warn"], Header(alias="X-CAM-Image-QA")],
    policy_revision: Annotated[int, Header(alias="X-CAM-Policy-Revision", ge=1)],
    policy_sha: Annotated[str, Header(alias="X-CAM-Policy-Sha256", pattern=wd.SHA)],
    color: Annotated[str | None, Header(alias="X-CAM-Color", max_length=80)] = None,
    subject_age_qa: Annotated[adult_subject.AgeQa | None, Header(alias=adult_subject.HEADER)] = None):
    private(response)
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, epoch, lease, completed=True)
    d = job.payload_json
    pinned = wd.sp.validate_snapshot(who.tenant, d["sharedImagePolicy"])
    wd.check(role == d["slot"] and art_sha == d["renderSpec"]["artworkSha256"]
        and color == d["renderSpec"]["colorName"] and sha != d["previousSha256"]
        and policy_revision == pinned["revision"] and policy_sha == pinned["sha256"],
        "image_rerun_output_scope_mismatch", 422)
    existing_receipt = d.get("stagedReceipt")
    if existing_receipt:
        wd.check(existing_receipt["imageSha256"] == sha, "image_rerun_upload_immutable")
        if d.get(wd.account_resources.ACCOUNT_LEASE_KEY) is not None:
            wd.gateway_direct_image_import(db,job,who,epoch,role,sha,confirm=True)
            db.commit()
        return existing_receipt
    current_target(db, job)
    wd.check(request.headers.get("content-type", "").split(";")[0].strip() == "image/png",
             "image_png_required", 415)
    db.rollback()
    data = bytearray()
    async for chunk in request.stream():
        wd.check(len(data) + len(chunk) <= wd.MAX_BYTES, "image_png_too_large", 413)
        data.extend(chunk)
    png = bytes(data)
    width, height = wd.inspect_png(png, sha)
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, epoch, lease)
    current_target(db, job)
    d = job.payload_json
    if d.get("stagedReceipt"):
        wd.check(d["stagedReceipt"]["imageSha256"] == sha, "image_rerun_upload_immutable")
        saved=d["stagedReceipt"]
        if d.get(wd.account_resources.ACCOUNT_LEASE_KEY) is not None:
            wd.gateway_direct_image_import(db,job,who,epoch,role,sha,confirm=True)
            db.commit()
        return saved
    wd.gateway_direct_image_import(db,job,who,epoch,role,sha)
    age_evidence=adult_subject.check_upload(pinned,subject_age_qa,person_required=adult_subject.image_person_required(pinned,role))
    wd.check(db.get(Deleted, (who.tenant, job.entity_id, d["packId"], role, sha)) is None,
             "image_deleted_sha_requires_new_render")
    prior = d.get("intent")
    now = wd.utc()
    if prior:
        wd.check(prior["imageSha256"] == sha and prior["busyUntil"] <= int(now.timestamp()),
                 "image_rerun_upload_immutable_or_busy")
        if adult_subject.enabled(pinned):
            wd.check(prior.get("subjectAgeQa")==age_evidence,"image_subject_age_qa_intent_immutable")
    op = uuid4().hex
    revision_id = UUID(job.id).hex
    intent = {"imageSha256": sha, "operationId": op, "busyUntil": int(now.timestamp())+wd.UPLOAD_FENCE_SECONDS,
              **({"subjectAgeQa":age_evidence} if age_evidence else {})}
    wd.set_data(job, intent=intent, dispatchState="uploading")
    job.lease_expires_at = now + timedelta(seconds=wd.LEASE_SECONDS)
    job_data = {**d, "tenant": who.tenant, "listingId": job.entity_id, "revisionId": revision_id}
    db.commit()
    try:
        remote = await asyncio.wait_for(store(job_data, sha, png), wd.UPLOAD_SECONDS)
        wd.check((remote["native_width"], remote["native_height"]) == (width, height),
                 "image_storage_dimensions_mismatch", 503)
        from .storage import DriveEvidence
        DriveEvidence(**{k: remote[k] for k in DriveEvidence.__dataclass_fields__})
    except (HTTPException, asyncio.TimeoutError, wd.p.Conflict):
        raise HTTPException(503, "image_rerun_upload_retry_same_sha") from None
    from app.modules.etsy_spy.garment_color_observation import safe_observe
    observation = await asyncio.to_thread(safe_observe, png, sku="C1717", slot=role, image_sha=sha)
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, epoch, lease)
    current_target(db, job)
    d = job.payload_json
    wd.check(d.get("intent", {}).get("operationId") == op, "image_rerun_upload_fence_changed")
    wd.gateway_direct_image_import(db,job,who,epoch,role,sha)
    receipt = {"role": role, "imageSha256": sha, "width": width, "height": height,
               "color": color, "workerId": who.worker, "workerQa": qa,
               "storageVerified": True, "policyRevision": pinned["revision"],
               "policySha256": pinned["sha256"], "published": False,
               **({"subjectAgeQa":age_evidence} if age_evidence else {})}
    fields = ("drive_file_id", "drive_thumbnail_id", "drive_folder_id",
              "drive_thumbnail_folder_id", "thumbnail_sha256")
    wd.set_data(job, intent={**intent, "busyUntil": 0}, stagedReceipt=receipt,
                stagedStorage={k: remote[k] for k in fields},
                stagedObservation=observation, dispatchState="awaiting_completion")
    wd.gateway_direct_image_import(db,job,who,epoch,role,sha,confirm=True)
    db.commit()
    return receipt


@router.post("/{jid}/complete")
def complete(jid: str, body: wd.Finish, response: Response, who: wd.Identity, db: wd.Db):
    private(response)
    wd.lock_tenant(db, who.tenant)
    job = get_job(db, who, jid)
    wd.own(job, who, body.epoch, body.token(), completed=True)
    d = job.payload_json
    if job.status == "completed":
        wd.check(body.outcome == "success", "image_job_already_completed")
        return job_view(job)
    wd.check(body.rendererIdle and body.outboxResolved, "image_outbox_reconciliation_required")
    now = wd.utc()
    if body.outcome != "success":
        wd.check(not d.get("intent") and not d.get("stagedReceipt"),
                 "image_rerun_outbox_requires_same_sha")
        if body.providerCooldown and body.errorCode not in wd.HOLD_ERRORS and job.attempt_count < job.max_attempts:
            job.status = "retry"
            job.next_attempt_at = now + timedelta(seconds=body.retryAfterSeconds)
        elif body.outcome in ("retry", "deferred") and body.errorCode not in wd.HOLD_ERRORS and job.attempt_count < job.max_attempts:
            job.status = "retry"
            job.claimed_by = None
            job.next_attempt_at = now + timedelta(seconds=body.retryAfterSeconds)
        else:
            job.status = "failed"
            job.completed_at = now
        job.last_error_code = body.errorCode
        job.lease_expires_at = None
        wd.set_data(job, leaseHash=None, activeClaimRequest=None, dispatchState=job.status)
        db.commit()
        return job_view(job)
    row = current_target(db, job)
    wd.check(not conflicting_pack(db, job), "image_rerun_reconciliation_required")
    rec = d.get("stagedReceipt")
    remote = d.get("stagedStorage")
    wd.check(rec and remote and rec.get("storageVerified") is True and
             rec["role"] == row.slot and rec["color"] == d["renderSpec"]["colorName"],
             "image_rerun_verified_output_required")
    wd.check(db.get(Deleted, (who.tenant, job.entity_id, row.pack_id, row.slot, rec["imageSha256"])) is None,
             "image_deleted_sha_requires_new_render")
    # Preserve the complete previous Drive identity and color metadata in the
    # durable request. No physical delete and no fake deletion tombstone.
    prior = {k: getattr(row, k) for k in (
        "output_sha256", "thumbnail_sha256", "drive_file_id", "drive_thumbnail_id",
        "drive_folder_id", "drive_thumbnail_folder_id", "source_job_id",
        "native_width", "native_height", "sms_color_metadata", "garment_color_observation")}
    row.output_sha256 = rec["imageSha256"]
    for k, v in remote.items():
        setattr(row, k, v)
    row.native_width, row.native_height = rec["width"], rec["height"]
    row.source_job_id = SOURCE_PREFIX + job.id
    row.sms_color_metadata = metadata(sku=row.garment_code, slot=row.slot,
        design_sha=row.design_sha256, image_sha=row.output_sha256,
        color_name=rec["color"], source="muse_worker_reported")
    row.garment_color_observation = d.get("stagedObservation")
    row.created_at = now
    db.flush()
    # Only the pack manifest pointer is invalidated. Other slot files and
    # their metadata remain untouched.
    db.execute(update(sr.Gallery).where(sr.Gallery.tenant_id == who.tenant,
        sr.Gallery.listing_key == job.entity_id, sr.Gallery.pack_id == row.pack_id)
        .values(drive_manifest_id=None))
    job.status = "completed"
    job.completed_at = now
    job.lease_expires_at = None
    wd.set_data(job, priorImage=prior, stagedReceipt={**rec, "published": True},
                dispatchState="completed", publishedAt=now.isoformat())
    db.commit()
    return job_view(job)


def supersedes(db, old_job, row, old_receipt):
    """Recognize historical normal Muse receipts only through a committed
    replacement chain. Never mark old files deleted or rewrite old receipts."""
    if not closed_pack_reconciled(old_job) or not old_receipt:
        return False
    source_id, sha = row.source_job_id, row.output_sha256
    width,height = row.native_width,row.native_height
    for _ in range(32):
        if not (source_id or "").startswith(SOURCE_PREFIX):
            return (source_id == "cam-image-wd-" + old_job.id and sha == old_receipt.get("imageSha256")
                    and width==old_receipt.get("width") and height==old_receipt.get("height"))
        j = db.scalar(sr.query(row.tenant_id).where(Job.id == source_id[len(SOURCE_PREFIX):],
            Job.entity_id == row.listing_key, Job.status == "completed"))
        if not j:
            return False
        d = j.payload_json
        rec = d.get("stagedReceipt") or {}
        prior = d.get("priorImage") or {}
        spec = d.get("renderSpec") or {}
        if (d.get("packId") != row.pack_id or d.get("slot") != row.slot or
                spec.get("artworkSha256") != row.design_sha256 or spec.get("sourceSha256") != row.source_sha256 or
                rec.get("imageSha256") != sha or rec.get("role") != row.slot
                or rec.get("width") != width or rec.get("height") != height or rec.get("storageVerified") is not True or
                rec.get("published") is not True or prior.get("output_sha256") != d.get("previousSha256")):
            return False
        source_id, sha = prior.get("source_job_id"), prior.get("output_sha256")
        width,height = prior.get("native_width"),prior.get("native_height")
    return False
